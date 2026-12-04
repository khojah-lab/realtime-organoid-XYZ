"""
dev/seed_longitudinal_demo.py
────────────────────────────────────────────────────────────────
Generate a realistic multi-hour 6-well circular-scan dataset
(exact 493 captured tiles / 113 clipped tiles geometry) with
visibly growing organoids at selected coordinates, and pre-build
the Longitudinal Explorer Tier 1 / Tier 2 mosaics & manifest.

Usage:
  python dev/seed_longitudinal_demo.py --hours 12
  python dev/seed_longitudinal_demo.py --hours 24 --out /tmp/xyz_dev/images
"""

from __future__ import annotations

import argparse
import datetime
import math
import os
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

# Ensure repository root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.explorer_index import ExplorerIndex, PLATE_LAYOUT_WELLS, build_plate_geometry


def _make_base_tile(size: int, rng: np.random.Generator) -> np.ndarray:
    """Create a realistic brightfield microscopy background tile."""
    y_grid, x_grid = np.ogrid[:size, :size]
    cy, cx = size / 2.0, size / 2.0
    dist = np.sqrt((x_grid - cx) ** 2 + (y_grid - cy) ** 2) / (size * 0.72)
    vignette = np.clip(218 - 32 * (dist ** 2), 165, 225).astype(np.float32)
    noise = rng.normal(0.0, 2.5, (size, size)).astype(np.float32)
    gray = np.clip(vignette + noise, 0, 255).astype(np.uint8)
    # Slight warm brightfield tint (BGR)
    return np.stack([
        np.clip(gray.astype(np.int16) - 6, 0, 255).astype(np.uint8),
        gray,
        np.clip(gray.astype(np.int16) + 4, 0, 255).astype(np.uint8),
    ], axis=-1)


def _draw_growing_organoid(
    img: np.ndarray,
    progress: float,
    spec: dict,
) -> np.ndarray:
    """Render a realistic growing, budding organoid onto a copy of the base tile."""
    out = img.copy()
    h, w = out.shape[:2]
    cx = int(w * spec["fx"])
    cy = int(h * spec["fy"])
    r0 = w * spec["r0"]
    r1 = w * spec["r1"]
    radius = max(4, int(r0 + (r1 - r0) * (progress ** 0.85)))

    # Outer translucent halo
    halo_r = int(radius * 1.18)
    overlay = out.copy()
    cv2.circle(overlay, (cx, cy), halo_r, (145, 160, 172), -1, cv2.LINE_AA)
    cv2.addWeighted(overlay, 0.35, out, 0.65, 0, out)

    # Main dense organoid body (darkens slightly as optical density increases)
    body_val = int(125 - 48 * progress)
    body_col = (body_val - 6, body_val, body_val + 10)
    cv2.circle(out, (cx, cy), radius, body_col, -1, cv2.LINE_AA)

    # Budding lobules that emerge as progress advances
    for b_idx in range(spec["buds"]):
        angle = spec["angle0"] + b_idx * (2 * math.pi / spec["buds"]) + 0.2 * progress
        bud_r = max(2, int(radius * (0.28 + 0.16 * progress)))
        dist = int(radius * (0.68 + 0.18 * progress))
        bx = cx + int(math.cos(angle) * dist)
        by = cy + int(math.sin(angle) * dist)
        cv2.circle(out, (bx, by), bud_r, (body_val + 8, body_val + 12, body_val + 18), -1, cv2.LINE_AA)

    # Crisp dark membrane rim
    cv2.circle(out, (cx, cy), radius, (52, 58, 66), max(1, w // 128), cv2.LINE_AA)
    return out


def seed_demo(
    out_dir: Path,
    *,
    hours: int = 12,
    tile_size: int = 256,
    build_cache: bool = True,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    geom = build_plate_geometry()
    rng = np.random.default_rng(42)

    # Pick 3 growing organoid hotspots per well (18 total across the 6-well plate)
    hotspots: dict[str, dict] = {}
    for well in PLATE_LAYOUT_WELLS:
        captured = [c for c in geom["wells"][well]["cells"] if c["status"] == "captured"]
        chosen_indices = rng.choice(len(captured), size=min(3, len(captured)), replace=False)
        for ci in chosen_indices:
            cell = captured[int(ci)]
            key = f"{well}|{cell['coord_key']}"
            hotspots[key] = {
                "fx": float(rng.uniform(0.32, 0.68)),
                "fy": float(rng.uniform(0.32, 0.68)),
                "r0": float(rng.uniform(0.06, 0.10)),
                "r1": float(rng.uniform(0.24, 0.36)),
                "buds": int(rng.integers(3, 6)),
                "angle0": float(rng.uniform(0, 2 * math.pi)),
            }

    # Pre-build a small pool of background tiles for speed
    bg_pool = [_make_base_tile(tile_size, rng) for _ in range(12)]
    start_time = datetime.datetime.now().replace(minute=0, second=0, microsecond=0) - datetime.timedelta(hours=hours - 1)

    total_written = 0
    for h_idx in range(hours):
        scan_start = start_time + datetime.timedelta(hours=h_idx)
        progress = h_idx / max(1, hours - 1)
        sec_offset = 0

        for well in PLATE_LAYOUT_WELLS:
            winfo = geom["wells"][well]
            short_id = winfo["short_id"]
            for cell in winfo["cells"]:
                if cell["status"] != "captured":
                    continue
                base = bg_pool[(cell["gr"] * 11 + cell["gc"]) % len(bg_pool)]
                hkey = f"{well}|{cell['coord_key']}"
                if hkey in hotspots:
                    frame = _draw_growing_organoid(base, progress, hotspots[hkey])
                else:
                    # Subtle background illumination drift
                    drift = int(round(math.sin(h_idx * 0.5 + cell["gc"]) * 2))
                    frame = np.clip(base.astype(np.int16) + drift, 0, 255).astype(np.uint8)

                ts = scan_start + datetime.timedelta(seconds=sec_offset)
                sec_offset += 1
                fname = f"{short_id}_{cell['x']}_{cell['y']}_{ts.strftime('%Y%m%d_%H%M%S')}.jpg"
                cv2.imwrite(str(out_dir / fname), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                total_written += 1

        print(f"  Hour {h_idx + 1}/{hours} ({scan_start.strftime('%Y-%m-%d %H:%M')}): wrote 493 tiles")

    manifest = None
    if build_cache:
        cache_dir = out_dir.parent / "state" / "explorer_cache"
        if os.getenv("XYZ_EXPLORER_DIR"):
            cache_dir = out_dir / ".explorer_cache"
        idx = ExplorerIndex(image_dir=out_dir, cache_dir=cache_dir)
        manifest = idx.build(force=True)
        print(
            f"Built explorer cache: {manifest['scan_count']} scans, "
            f"{manifest['total_images']} images, top active score="
            f"{manifest['top_active'][0]['score'] if manifest['top_active'] else 0}"
        )

    return {"total_written": total_written, "hotspots": len(hotspots), "manifest": manifest}


def main() -> None:
    default_base = os.environ.get("XYZ_BASE_DIR", os.path.join(tempfile.gettempdir(), "xyz_dev"))
    default_out = os.environ.get("XYZ_EXPLORER_DIR", os.path.join(default_base, "images"))

    parser = argparse.ArgumentParser(description="Seed longitudinal circular-scan demo data for Explorer")
    parser.add_argument("--hours", type=int, default=12, help="Number of hourly scans to generate (default: 12)")
    parser.add_argument("--tile-size", type=int, default=256, help="Square pixel size per tile (default: 256; use 1024 for full-res)")
    parser.add_argument("--out", type=Path, default=Path(default_out), help="Target images directory")
    parser.add_argument("--no-cache", action="store_true", help="Skip pre-building explorer mosaics")
    args = parser.parse_args()

    print(f"Seeding {args.hours} hourly circular scans ({args.hours * 493} tiles) into {args.out} ...")
    seed_demo(args.out, hours=args.hours, tile_size=args.tile_size, build_cache=not args.no_cache)
    print("Done! Start dev server with: python dev/run_server.py and open http://localhost:3000/explorer")


if __name__ == "__main__":
    main()
