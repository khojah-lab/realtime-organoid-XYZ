"""Translation-only registration on the BR display atlas, in atlas pixels."""
import logging

import cv2
import numpy as np


def registration_frame(image, geometry):
    pitch = geometry["atlas_tile_px"]
    w = round(pitch * geometry["fov_width"] / geometry["step_x"])
    h = round(pitch * geometry["fov_height"] / geometry["step_y"])
    if not (pitch < w <= 2*pitch and pitch < h <= 2*pitch):
        return None
    return cv2.resize(image, (w, h), interpolation=cv2.INTER_AREA)


def _match(first, second, dx, dy):
    h, w = first.shape
    ow, oh = w - dx, h - dy
    # Search farther along the long dimension of the common strip.
    mx = min(14, (ow - 7) // 2)
    my = min(14, (oh - 7) // 2)
    if min(mx, my) < 1:
        return None
    template = second[my:oh-my, mx:ow-mx]
    if template.std() < 4:
        return None
    scores = cv2.matchTemplate(first[dy:, dx:], template, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    scores[max(0,y-1):y+2, max(0,x-1):x+2] = -1
    if peak < 0.72 or peak - scores.max() < 0.04:
        return None
    return np.array([x-mx, y-my], dtype=float)


def _orient_frames(frames, gray, pitch):
    # A mirrored axis swaps the two strips that actually share the specimen.
    # Reflection perpendicular to the search axis does not change its NCC score.
    chosen = []
    for axis, (dr, dc) in enumerate(((0, 1), (1, 0))):
        pairs = [(key, (key[0]+dr, key[1]+dc)) for key in sorted(gray)
                 if (key[0]+dr, key[1]+dc) in gray]
        if len(pairs) < 4:
            continue
        votes = [0, 0]
        for idx in np.linspace(0, len(pairs)-1, min(48, len(pairs)), dtype=int):
            a, b = (gray[key] for key in pairs[idx])
            for flipped in (0, 1):
                first, second = (np.flip(a, axis=1-axis), np.flip(b, axis=1-axis)) if flipped else (a, b)
                if _match(first, second, dc*pitch, dr*pitch) is not None:
                    votes[flipped] += 1
        if votes[1] >= max(4, 2*votes[0]+2):
            chosen.append(1-axis)
    if chosen:
        axes = tuple(chosen)
        frames = {k: np.flip(v, axes) for k, v in frames.items()}
        gray = {k: np.flip(v, axes) for k, v in gray.items()}
    return frames, gray, chosen


def align_atlas(canvas, frames, pitch):
    if not frames:
        return
    gray = {key: cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) for key, img in frames.items()}
    frames, gray, flipped = _orient_frames(frames, gray, pitch)
    neighbors = {key: [] for key in frames}
    for (r, c), first in gray.items():
        for other, dx, dy in (((r,c+1), pitch, 0), ((r+1,c), 0, pitch)):
            if other not in gray:
                continue
            shift = _match(first, gray[other], dx, dy)
            if shift is not None:
                # Compare identical specimen pixels to estimate exposure mismatch.
                tx, ty = (np.array([dx, dy]) + shift).astype(int)
                h, w = first.shape
                x0, y0 = max(0, tx), max(0, ty)
                x1, y1 = min(w, w+tx), min(h, h+ty)
                a = first[y0:y1, x0:x1].astype(np.int16)
                b = gray[other][y0-ty:y1-ty, x0-tx:x1-tx]
                delta = np.append(shift, np.median(a-b))
                neighbors[r,c].append((other, -delta))
                neighbors[other].append(((r,c), delta))
    # Weak XY priors keep each connected component anchored to its stage grid.
    offsets = {key: np.zeros(3) for key in frames}
    for _ in range(80):
        largest = 0
        for key, links in neighbors.items():
            if links:
                value = sum(offsets[k] + delta for k, delta in links) / (len(links) + 0.02)
                largest = max(largest, np.max(np.abs(value - offsets[key])))
                offsets[key] = value
        if largest < 0.02:
            break
    # Restrict displacement to what the overlap can support around a fixed cell.
    # Matches are integer displacements. Share a rounding phase within a
    # connected component so a half-pixel tie cannot split adjacent tiles.
    visited = set()
    for seed in sorted(frames):
        if seed in visited:
            continue
        phase = offsets[seed][:2] - np.rint(offsets[seed][:2])
        stack = [seed]
        visited.add(seed)
        while stack:
            key = stack.pop()
            offsets[key][:2] = np.rint(offsets[key][:2] - phase)
            for other, _ in neighbors[key]:
                if other not in visited:
                    visited.add(other)
                    stack.append(other)
    origins = {}
    for key, img in frames.items():
        r, c = key
        h, w = img.shape[:2]
        dx, dy = offsets[key][:2]
        x = int(np.clip(round((w-pitch)/2 - dx), 0, w-pitch))
        y = int(np.clip(round((h-pitch)/2 - dy), 0, h-pitch))
        origins[key] = (c*pitch-x, r*pitch-y)

    # Composite cell by cell so unscanned/missing cells keep their placeholders.
    for key, links in neighbors.items():
        if not links and not flipped:
            continue
        r, c = key
        left, top = c*pitch, r*pitch
        acc = np.zeros((pitch, pitch, 3), np.float32)
        weights = np.zeros((pitch, pitch), np.float32)
        sources = [key]
        for other, delta in links:
            # Keep a sharp seam if the global fit disagrees with this local match.
            residual = offsets[other][:2] + delta[:2] - offsets[key][:2]
            if np.linalg.norm(residual) <= 2:
                sources.append(other)
        for source in sources:
            img = frames[source]
            h, w = img.shape[:2]
            ox, oy = origins[source]
            x0, y0 = max(left, ox), max(top, oy)
            x1, y1 = min(left+pitch, ox+w), min(top+pitch, oy+h)
            if x0 >= x1 or y0 >= y1:
                continue
            xs = np.arange(x0-ox, x1-ox)
            ys = np.arange(y0-oy, y1-oy)
            wx = np.minimum(np.minimum(xs+1, w-xs), w-pitch)
            wy = np.minimum(np.minimum(ys+1, h-ys), h-pitch)
            weight = (wy[:, None] * wx[None, :]).astype(np.float32)
            patch = img[y0-oy:y1-oy, x0-ox:x1-ox].astype(np.float32)
            patch += np.clip(offsets[source][2], -24, 24)
            dest = np.s_[y0-top:y1-top, x0-left:x1-left]
            acc[dest] += patch * weight[:, :, None]
            weights[dest] += weight
        canvas[top:top+pitch, left:left+pitch] = np.clip(
            np.rint(acc / weights[:, :, None]), 0, 255).astype(np.uint8)
    logging.getLogger(__name__).info("BR mosaic: %d tiles, %d accepted neighbor matches",
                                     len(frames), sum(map(len, neighbors.values())) // 2)
