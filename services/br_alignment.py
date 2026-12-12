"""Translation-only registration on the BR display atlas, in atlas pixels."""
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
    margin = min(6, (min(ow, oh) - 8) // 2)
    if margin < 1:
        return None
    template = second[margin:oh-margin, margin:ow-margin]
    if template.std() < 4:
        return None
    scores = cv2.matchTemplate(first[dy:, dx:], template, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    scores[max(0,y-1):y+2, max(0,x-1):x+2] = -1
    if peak < 0.72 or peak - scores.max() < 0.04:
        return None
    return np.array([x-margin, y-margin], dtype=float)


def align_atlas(canvas, frames, pitch):
    if not frames:
        return
    gray = {key: cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) for key, img in frames.items()}
    neighbors = {key: [] for key in frames}
    for (r, c), first in gray.items():
        for other, dx, dy in (((r,c+1), pitch, 0), ((r+1,c), 0, pitch)):
            if other not in gray:
                continue
            shift = _match(first, gray[other], dx, dy)
            if shift is not None:
                neighbors[r,c].append((other, -shift))
                neighbors[other].append(((r,c), shift))
    # Weak XY priors keep each connected component anchored to its stage grid.
    offsets = {key: np.zeros(2) for key in frames}
    for _ in range(80):
        largest = 0
        for key, links in neighbors.items():
            if links:
                value = sum(offsets[k] + delta for k, delta in links) / (len(links) + 0.08)
                largest = max(largest, np.max(np.abs(value - offsets[key])))
                offsets[key] = value
        if largest < 0.02:
            break
    for (r,c), image in frames.items():
        if not neighbors[r,c]:
            continue
        h, w = image.shape[:2]
        dx, dy = offsets[r,c]
        x = int(np.clip(round((w-pitch)/2 - dx), 0, w-pitch))
        y = int(np.clip(round((h-pitch)/2 - dy), 0, h-pitch))
        canvas[r*pitch:(r+1)*pitch, c*pitch:(c+1)*pitch] = image[y:y+pitch, x:x+pitch]
