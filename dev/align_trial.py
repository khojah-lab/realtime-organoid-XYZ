"""Trial: does image registration improve the stitched wells?

Usage:
    python dev/align_trial.py <folder with tiles> [--out dev/align_out] [--scale 0.5]

The folder holds raw scan tiles named like br_9000_1130_20261213_101500.jpg
(any sub-folders are searched).  Tiles are grouped into scans by time like the
Explorer does; the newest scan is used unless --scan picks another (0 = oldest).

For each well it writes <well>.jpg with three panels side by side:
  1. motor coordinates, the way the Explorer draws it now (centre crops, no overlap)
  2. the existing BR-only alignment (services/br_alignment.py), run on every well
  3. the new registration (services/tile_alignment.py), full frames feather-blended
and prints how many neighbour pairs matched and how large the measured motor
errors are.  Nothing in the app is changed.
"""
import argparse
import datetime
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import br_alignment  # noqa: E402
from services import tile_alignment as ta  # noqa: E402

NAME = re.compile(r"^(bl|bm|br|tl|tm|tr)_(-?\d+)_(-?\d+)_(\d{8}_\d{6})\.(?:jpg|jpeg|png|webp)$", re.I)
FOV_W, FOV_H, STEP_X, ATLAS = 220, 210, 187, 128


def load(folder, scan_index, gap_minutes=20):
    rows = []
    for path in Path(folder).rglob("*"):
        m = NAME.match(path.name)
        if m:
            rows.append((datetime.datetime.strptime(m[4], "%Y%m%d_%H%M%S"), m[1].lower(), int(m[2]), int(m[3]), path))
    if not rows:
        sys.exit(f"No tiles named like br_9000_1130_20261213_101500.jpg under {folder}")
    rows.sort()
    scans = [[rows[0]]]
    for row in rows[1:]:
        if row[0] - scans[-1][-1][0] > datetime.timedelta(minutes=gap_minutes):
            scans.append([])
        scans[-1].append(row)
    print(f"{len(rows)} tiles in {len(scans)} scan(s):")
    for i, s in enumerate(scans):
        print(f"  [{i}] {s[0][0]:%Y-%m-%d %H:%M}  {len(s)} tiles")
    scan = scans[scan_index]
    wells = defaultdict(dict)
    for _, well, x, y, path in scan:
        wells[well][x, y] = path   # a re-shot coordinate keeps the latest file
    return scan[0][0], wells


def grid(coords):
    xs, ys = sorted({x for x, _ in coords}), sorted({y for _, y in coords})
    step_x = int(np.median(np.diff(xs))) if len(xs) > 1 else STEP_X
    step_y = int(np.median(np.diff(ys))) if len(ys) > 1 else 178
    cells = {(round((ys[-1] - y) / step_y), round((x - xs[0]) / step_x)): (x, y) for x, y in coords}
    return cells, step_x, step_y


def label(img, text):
    out = cv2.copyMakeBorder(img, 44, 0, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    cv2.putText(out, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2, cv2.LINE_AA)
    return out


def side_by_side(panels):
    h = max(p.shape[0] for p in panels)
    padded = [cv2.copyMakeBorder(p, 0, h - p.shape[0], 0, 12, cv2.BORDER_CONSTANT, value=(255, 255, 255)) for p in panels]
    return np.hstack(padded)


def motor_panel(images, cells, step_x, step_y, scale):
    """What the Explorer draws today: the central step_x x step_y of each frame, edge to edge."""
    tw, th = round(step_x * scale), round(step_y * scale)
    rows = max(r for r, _ in cells) + 1
    cols = max(c for _, c in cells) + 1
    canvas = np.full((rows * th, cols * tw, 3), 20, np.uint8)
    for (r, c), img in images.items():
        h, w = img.shape[:2]
        cw, ch = round(w * step_x / FOV_W), round(h * step_y / FOV_H)
        crop = img[(h - ch) // 2:(h - ch) // 2 + ch, (w - cw) // 2:(w - cw) // 2 + cw]
        canvas[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)
    return canvas


def existing_panel(images, cells, step_x, step_y, scale):
    """services/br_alignment.py as the Explorer runs it for BR, at atlas resolution."""
    rows = max(r for r, _ in cells) + 1
    cols = max(c for _, c in cells) + 1
    geometry = dict(atlas_tile_px=ATLAS, fov_width=FOV_W, fov_height=FOV_H, step_x=step_x, step_y=step_y)
    canvas = np.full((rows * ATLAS, cols * ATLAS, 3), 20, np.uint8)
    frames = {}
    for (r, c), img in images.items():
        h, w = img.shape[:2]
        cw, ch = round(w * step_x / FOV_W), round(h * step_y / FOV_H)
        crop = img[(h - ch) // 2:(h - ch) // 2 + ch, (w - cw) // 2:(w - cw) // 2 + cw]
        canvas[r * ATLAS:(r + 1) * ATLAS, c * ATLAS:(c + 1) * ATLAS] = cv2.resize(crop, (ATLAS, ATLAS), interpolation=cv2.INTER_AREA)
        frame = br_alignment.registration_frame(img, geometry)
        if frame is not None:
            frames[r, c] = frame
    br_alignment.align_atlas(canvas, frames, ATLAS)
    return cv2.resize(canvas, (round(cols * step_x * scale), round(rows * step_y * scale)), interpolation=cv2.INTER_AREA)


def describe(values):
    if not values:
        return "none"
    a = np.abs(np.asarray(values))
    return f"median {np.median(a):.0f}, 90% {np.percentile(a, 90):.0f}, max {a.max():.0f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "align_out"))
    ap.add_argument("--scale", type=float, default=0.5, help="output pixels per motor step")
    ap.add_argument("--scan", type=int, default=-1)
    args = ap.parse_args()

    when, wells = load(args.folder, args.scan)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {"scan": f"{when:%Y-%m-%d %H:%M}", "wells": {}}
    print(f"\nScan {when:%Y-%m-%d %H:%M}\n")
    for well, coords in sorted(wells.items()):
        cells, step_x, step_y = grid(coords)
        images = {}
        for key, xy in cells.items():
            img = cv2.imread(str(coords[xy]), cv2.IMREAD_COLOR)
            if img is not None:
                images[key] = img
        result = ta.register_tiles(images, step_x, step_y, FOV_W, FOV_H)
        used = [l for l in result.links if l.used]
        h_links = [l.shift for l in used if l.kind == "h"]
        v_links = [l.shift for l in used if l.kind == "v"]
        res = ta.residuals(result)
        stats = {
            "tiles": len(images),
            "orientation_flip_x_flip_y_transpose": result.orientation,
            "left_right_pairs": f"{len(h_links)}/{result.tried['h']}",
            "up_down_pairs": f"{len(v_links)}/{result.tried['v']}",
            "rejected_as_inconsistent": sum(not l.used for l in result.links),
            "tiles_placed_by_image": f"{len(result.registered)}/{len(images)}",
            "left_right_error_x_steps": describe([s[0] for s in h_links]),
            "left_right_error_y_steps": describe([s[1] for s in h_links]),
            "up_down_error_x_steps": describe([s[0] for s in v_links]),
            "up_down_error_y_steps": describe([s[1] for s in v_links]),
            "fit_residual_steps": describe(res),
            "left_right_y_errors_signed": [round(float(s[1])) for s in h_links],
        }
        summary["wells"][well] = stats
        print(f"== {well.upper()}")
        for k, v in stats.items():
            if k != "left_right_y_errors_signed":
                print(f"   {k}: {v}")

        positions = {k: (k[1] * step_x + result.offsets[k][0], k[0] * step_y + result.offsets[k][1]) for k in images}
        after = ta.render(images, positions, args.scale, FOV_W, FOV_H, result.orientation)
        before = motor_panel(images, cells, step_x, step_y, args.scale)
        existing = existing_panel(images, cells, step_x, step_y, args.scale)
        cv2.imwrite(str(out / f"{well}.jpg"), side_by_side([
            label(before, "1 motor coordinates (Explorer now)"),
            label(existing, "2 existing BR alignment"),
            label(after, "3 new image registration"),
        ]), [cv2.IMWRITE_JPEG_QUALITY, 88])
    (out / "summary.json").write_text(json.dumps(summary, indent=1))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
