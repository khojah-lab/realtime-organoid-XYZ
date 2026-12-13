"""Image-based registration of scan tiles (translation only, in motor steps).

The stage is open loop, so the coordinates in tile filenames are where the
motors were told to go, not where they went.  Neighbouring tiles share a
strip of specimen (frame 220x210 steps, column step 187, row step ~178), so
the true offset between two neighbours can be measured from the pixels.

All work happens at 1 px per motor step.  A tile's frame is resized to
fov_width x fov_height pixels, so a measured shift is directly in steps.

    tiles = {(row, col): image}     # row 0 = top of the well (+Y), col 0 = left (-X)
    result = register_tiles(tiles, step_x=187, step_y=178)
    result.offsets[(r, c)]          # (dx, dy) correction in steps, image axes

Tiles without a usable match keep their motor position (offset pulled to the
mean of their connected group, or zero if isolated).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from itertools import product

import cv2
import numpy as np

log = logging.getLogger(__name__)

MIN_PEAK = 0.70        # normalised cross-correlation needed to accept a match
MIN_MARGIN = 0.05      # best peak must beat the next distinct peak by this much
MIN_TEXTURE = 3.0      # std of the high-passed template, grey levels
ACROSS_SEARCH = 8      # steps searched across the overlap strip (strip is only ~33 wide)
ALONG_FRACTION = 0.70  # fraction of the frame searched along the strip
OUTLIER_STEPS = 4.0    # a link that disagrees with the global fit by more is dropped
CONSENSUS_STEPS = 15.0 # a link this far from its group's median shift is dropped


@dataclass
class Link:
    a: tuple
    b: tuple
    shift: np.ndarray      # measured (B - A) correction in steps
    score: float
    kind: str              # "h" or "v"
    used: bool = True


@dataclass
class Registration:
    offsets: dict = field(default_factory=dict)   # key -> np.array([dx, dy]) steps
    links: list = field(default_factory=list)
    tried: dict = field(default_factory=lambda: {"h": 0, "v": 0})
    orientation: tuple = (False, False, False)    # flip_x, flip_y, transpose
    registered: set = field(default_factory=set)  # tiles placed by at least one used link


def prepare(image, fov_width, fov_height):
    """Resize a raw tile to 1 px per step, grey, with slow shading removed."""
    grey = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    grey = cv2.resize(grey, (fov_width, fov_height), interpolation=cv2.INTER_AREA).astype(np.float32)
    return grey - cv2.GaussianBlur(grey, (0, 0), 8)


def orient(img, orientation):
    flip_x, flip_y, transpose = orientation
    if transpose:
        img = img.T if img.ndim == 2 else img.transpose(1, 0, 2)
    if flip_x:
        img = img[:, ::-1]
    if flip_y:
        img = img[::-1]
    return np.ascontiguousarray(img)


def _match_right(a, b, step):
    """B sits `step` px to the right of A.  Return (shift, score) or None."""
    h, w = a.shape
    overlap = w - step
    rx = min(ACROSS_SEARCH, (overlap - 6) // 2)
    if rx < 1:
        return None
    u0, u1 = rx, overlap - rx
    band = max(24, int(h * (1 - ALONG_FRACTION)))
    best = None
    for v0 in (0, (h - band) // 2, h - band):
        template = b[v0:v0 + band, u0:u1]
        if template.std() < MIN_TEXTURE:
            continue
        search = a[:, step:w]
        scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (lx, ly) = cv2.minMaxLoc(scores)
        if best is not None and peak <= best[1]:
            continue
        masked = scores.copy()
        masked[max(0, ly - 2):ly + 3, max(0, lx - 2):lx + 3] = -1
        margin = peak - masked.max()
        shift = np.array([lx - u0, ly - v0], float)
        # Sub-pixel refinement on the peak.
        for axis, (lo, mid, hi) in enumerate((
                (scores[ly, lx - 1] if lx > 0 else None, peak, scores[ly, lx + 1] if lx + 1 < scores.shape[1] else None),
                (scores[ly - 1, lx] if ly > 0 else None, peak, scores[ly + 1, lx] if ly + 1 < scores.shape[0] else None))):
            if lo is not None and hi is not None and lo + hi - 2 * mid < 0:
                shift[axis] += 0.5 * (lo - hi) / (lo + hi - 2 * mid)
        best = (shift, peak, margin)
    if best is None or best[1] < MIN_PEAK or best[2] < MIN_MARGIN:
        return None
    return best[0], best[1]


def match_pair(a, b, kind, step):
    if kind == "h":
        return _match_right(a, b, step)
    found = _match_right(a.T.copy(), b.T.copy(), step)
    if found is None:
        return None
    return found[0][::-1].copy(), found[1]


def _pairs(keys):
    keys = set(keys)
    for r, c in sorted(keys):
        if (r, c + 1) in keys:
            yield (r, c), (r, c + 1), "h"
        if (r + 1, c) in keys:
            yield (r, c), (r + 1, c), "v"


def detect_orientation(prepared, step_x, step_y, sample=40):
    """Camera axes may be mirrored or swapped relative to the stage grid."""
    pairs = list(_pairs(prepared))
    if not pairs:
        return (False, False, False)
    pick = [pairs[i] for i in np.linspace(0, len(pairs) - 1, min(sample, len(pairs)), dtype=int)]
    votes = {}
    for orientation in product((False, True), repeat=3):
        good = 0
        for a, b, kind in pick:
            step = step_x if kind == "h" else step_y
            if match_pair(orient(prepared[a], orientation), orient(prepared[b], orientation), kind, step):
                good += 1
        votes[orientation] = good
    best = max(votes, key=lambda o: (votes[o], o == (False, False, False)))
    log.info("Tile orientation votes: %s", votes)
    if votes[best] <= votes[(False, False, False)] + 2:
        return (False, False, False)
    return best


def _solve(keys, links, prior=0.01):
    index = {k: i for i, k in enumerate(keys)}
    n = len(keys)
    used = [l for l in links if l.used]
    rows = len(used) + n
    A = np.zeros((rows, n))
    rhs = np.zeros((rows, 2))
    for i, l in enumerate(used):
        A[i, index[l.b]] = 1
        A[i, index[l.a]] = -1
        rhs[i] = l.shift
    A[len(used):, :] = np.eye(n) * prior
    sol, *_ = np.linalg.lstsq(A, rhs, rcond=None)
    return {k: sol[index[k]] for k in keys}


def _consensus(links):
    """Reject matches that disagree with their neighbours' matches.

    Motor errors are systematic: a column is driven in one direction, so every
    left-right pair between the same two columns sees about the same shift
    (backlash), and up-down pairs inside a column see about the same small
    shift.  A strip match far from its group's median is almost always a false
    peak on similar-looking texture.
    """
    groups = {}
    for l in links:
        groups.setdefault(("h", l.a[1]) if l.kind == "h" else ("v", l.a[1]), []).append(l)
    every_v = [l.shift for l in links if l.kind == "v"]
    for (kind, _), members in groups.items():
        pool = [l.shift for l in members]
        if len(pool) < 3 and kind == "v" and len(every_v) >= 3:
            pool = every_v
        if len(pool) < 3:
            continue
        centre = np.median(pool, axis=0)
        for l in members:
            if np.linalg.norm(l.shift - centre) > CONSENSUS_STEPS:
                l.used = False


def register_tiles(tiles, step_x, step_y, fov_width=220, fov_height=210, orientation=None):
    """Register a well's tiles.  `tiles` maps (row, col) to a raw BGR or grey image."""
    prepared = {k: prepare(img, fov_width, fov_height) for k, img in tiles.items()}
    if orientation is None:
        orientation = detect_orientation(prepared, step_x, step_y)
    prepared = {k: orient(v, orientation) for k, v in prepared.items()}
    result = Registration(orientation=orientation)
    for a, b, kind in _pairs(prepared):
        result.tried[kind] += 1
        found = match_pair(prepared[a], prepared[b], kind, step_x if kind == "h" else step_y)
        if found is not None:
            result.links.append(Link(a, b, found[0], found[1], kind))
    _consensus(result.links)
    keys = sorted(prepared)
    offsets = _solve(keys, result.links)
    for _ in range(len(result.links)):
        worst, worst_err = None, OUTLIER_STEPS
        for l in result.links:
            if l.used:
                err = np.linalg.norm(offsets[l.b] - offsets[l.a] - l.shift)
                if err > worst_err:
                    worst, worst_err = l, err
        if worst is None:
            break
        worst.used = False
        offsets = _solve(keys, result.links)
    result.offsets = offsets
    result.registered = {k for l in result.links if l.used for k in (l.a, l.b)}
    return result


def residuals(result):
    return [float(np.linalg.norm(result.offsets[l.b] - result.offsets[l.a] - l.shift))
            for l in result.links if l.used]


def render(tiles, positions, scale, fov_width=220, fov_height=210, orientation=(False, False, False)):
    """Feather-blend full frames.  positions: key -> (x, y) of the frame's top-left, in steps."""
    w, h = round(fov_width * scale), round(fov_height * scale)
    size = (h, w) if orientation[2] else (w, h)   # resize target before a transpose
    xs = [p[0] for p in positions.values()]
    ys = [p[1] for p in positions.values()]
    x0, y0 = min(xs), min(ys)
    W = int(round((max(xs) - x0) * scale)) + w + 1
    H = int(round((max(ys) - y0) * scale)) + h + 1
    acc = np.zeros((H, W, 3), np.float32)
    wsum = np.zeros((H, W), np.float32)
    ramp_x = np.minimum(np.arange(w) + 1, w - np.arange(w)).astype(np.float32)
    ramp_y = np.minimum(np.arange(h) + 1, h - np.arange(h)).astype(np.float32)
    weight = np.outer(ramp_y, ramp_x) ** 2
    for key, (px, py) in positions.items():
        img = orient(cv2.resize(tiles[key], size, interpolation=cv2.INTER_AREA), orientation)
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        ix, iy = int(round((px - x0) * scale)), int(round((py - y0) * scale))
        acc[iy:iy + h, ix:ix + w] += img.astype(np.float32) * weight[:, :, None]
        wsum[iy:iy + h, ix:ix + w] += weight
    out = np.full((H, W, 3), 20, np.uint8)
    filled = wsum > 0
    out[filled] = np.clip(acc[filled] / wsum[filled][:, None], 0, 255).astype(np.uint8)
    return out
