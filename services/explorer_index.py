"""
services/explorer_index.py
────────────────────────────────────────────────────────────────
Longitudinal Image Explorer indexing and 3-tier mosaic pyramid builder.

Architecture:
  - Parses circular-scan captures named:
      <short_id>_<x>_<y>_<YYYYMMDD_HHMMSS>.jpg
    (e.g. bl_0_-1200_20261201_140005.jpg)
  - Maps every coordinate onto the exact 6-well 11x11 circular scan grid
    defined by StageNavigator (R=1700, ΔX=300, ΔY=300, soft limits),
    explicitly tracking the 113 clipped tiles vs. 493 captured tiles.
  - Builds and caches:
      Tier 1: Plate mosaic (2x3 6-well overview per timepoint)
      Tier 2: Well mosaic / tile atlas (11x11 grid at 128px/tile = 1408x1408)
              Powers BOTH Entire-Well scrubbing (1 request vs. 101) and
              zero-latency Multi-Select scrubbing via client-side atlas cropping.
      Tier 3: Full-res 1024x1024 raw JPEGs served lazily on demand.
  - Computes per-coordinate temporal activity scores so the UI can highlight
    growing organoids across all 493 coordinates.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from config import BASE_DIR, IMAGE_DIR
from services.stage_navigator import WELL_SHORT_IDS, get_navigator

# Visual 2x3 plate layout (top row left->right, bottom row left->right)
PLATE_LAYOUT_WELLS: tuple[str, ...] = (
    "top_left",
    "top_middle",
    "top_right",
    "bottom_left",
    "bottom_middle",
    "bottom_right",
)

SHORT_TO_WELL: dict[str, str] = {short: full for full, short in WELL_SHORT_IDS.items()}
WELL_LABELS: dict[str, str] = {
    "top_left": "Top Left",
    "top_middle": "Top Middle",
    "top_right": "Top Right",
    "bottom_left": "Bottom Left",
    "bottom_middle": "Bottom Middle",
    "bottom_right": "Bottom Right",
}

# Matches <short_id>_<x>_<y>_<YYYYMMDD_HHMMSS>.jpg (x and y may be negative)
TILE_FILENAME_RE = re.compile(
    r"^(?P<short>bl|bm|br|tl|tm|tr)_(?P<x>-?\d+)_(?P<y>-?\d+)_(?P<ts>\d{8}_\d{6})\.(?:jpg|jpeg|png|webp)$",
    re.IGNORECASE,
)

# Tier 2 atlas tile size (11 * 128 = 1408px square well mosaic)
ATLAS_TILE_PX = 128
# Tier 1 plate mosaic dimensions (3 cols x 2 rows of 300x300 wells + padding)
PLATE_WELL_PX = 300
PLATE_PAD_PX = 16


def get_explorer_dirs() -> tuple[Path, Path]:
    """Return (image_dir, cache_dir), honoring XYZ_EXPLORER_DIR if set."""
    override = os.getenv("XYZ_EXPLORER_DIR", "").strip()
    if override:
        img_dir = Path(override)
        cache_dir = img_dir / ".explorer_cache"
    else:
        img_dir = Path(IMAGE_DIR)
        cache_dir = Path(BASE_DIR) / "state" / "explorer_cache"
    return img_dir, cache_dir


def build_plate_geometry(
    *,
    bookmarks: dict[str, list[int]] | None = None,
    soft_limits: dict[str, int] | None = None,
    radius: int | None = None,
    step_x: int | None = None,
    step_y: int | None = None,
) -> dict[str, Any]:
    """
    Build the exact 6-well circular grid geometry (rows/cols, captured vs clipped cells).
    Grid row 0 is the TOP of the well (+Y); grid col 0 is the LEFT of the well (-X).
    """
    nav = get_navigator()
    bms = bookmarks or nav.bookmarks
    lims = soft_limits or nav.soft_limits
    r = int(radius if radius is not None else nav.geometry["well_radius_steps"])
    sx = int(step_x if step_x is not None else nav.geometry["step_x"])
    sy = int(step_y if step_y is not None else nav.geometry["step_y"])

    max_kx = int(math.floor(r / sx))
    max_ky = int(math.floor(r / sy))
    grid_cols = 2 * max_kx + 1
    grid_rows = 2 * max_ky + 1

    wells_geom: dict[str, Any] = {}
    total_captured = 0
    total_clipped = 0

    for well in PLATE_LAYOUT_WELLS:
        cx, cy = int(bms[well][0]), int(bms[well][1])
        cells: list[dict[str, Any]] = []
        captured_count = 0
        clipped_count = 0

        for gr in range(grid_rows):
            dy = (max_ky - gr) * sy
            y = cy + dy
            for gc in range(grid_cols):
                dx = (gc - max_kx) * sx
                x = cx + dx
                if dx * dx + dy * dy > r * r:
                    continue
                in_limits = (
                    lims["min_x"] <= x <= lims["max_x"]
                    and lims["min_y"] <= y <= lims["max_y"]
                )
                status = "captured" if in_limits else "clipped"
                if in_limits:
                    captured_count += 1
                else:
                    clipped_count += 1
                cells.append({
                    "gr": gr,
                    "gc": gc,
                    "x": x,
                    "y": y,
                    "coord_key": f"{x},{y}",
                    "status": status,
                })

        total_captured += captured_count
        total_clipped += clipped_count
        wells_geom[well] = {
            "id": well,
            "short_id": WELL_SHORT_IDS[well],
            "label": WELL_LABELS[well],
            "center": [cx, cy],
            "captured_count": captured_count,
            "clipped_count": clipped_count,
            "cells": cells,
        }

    return {
        "radius": r,
        "step_x": sx,
        "step_y": sy,
        "soft_limits": dict(lims),
        "grid_rows": grid_rows,
        "grid_cols": grid_cols,
        "atlas_tile_px": ATLAS_TILE_PX,
        "atlas_width": grid_cols * ATLAS_TILE_PX,
        "atlas_height": grid_rows * ATLAS_TILE_PX,
        "plate_order": list(PLATE_LAYOUT_WELLS),
        "total_captured": total_captured,
        "total_clipped": total_clipped,
        "wells": wells_geom,
    }


def _draw_clipped_cell(canvas: np.ndarray, x0: int, y0: int, size: int) -> None:
    """Draw a subtle dark-red hatched pattern on clipped cells in the well mosaic."""
    canvas[y0:y0 + size, x0:x0 + size] = (24, 20, 34)  # BGR dark muted slate-crimson
    step = max(12, size // 6)
    for offset in range(-size, size, step):
        pt1 = (x0 + max(0, offset), y0 + max(0, -offset))
        pt2 = (x0 + min(size - 1, size + offset), y0 + min(size - 1, size - offset))
        cv2.line(canvas, pt1, pt2, (48, 36, 78), 1, cv2.LINE_AA)
    cv2.rectangle(canvas, (x0, y0), (x0 + size - 1, y0 + size - 1), (55, 42, 92), 1)


def _draw_missing_cell(canvas: np.ndarray, x0: int, y0: int, size: int) -> None:
    """Draw a subtle placeholder for an uncaptured/missing tile in a scan."""
    canvas[y0:y0 + size, x0:x0 + size] = (28, 28, 32)
    cv2.rectangle(canvas, (x0, y0), (x0 + size - 1, y0 + size - 1), (45, 45, 52), 1)


class ExplorerIndex:
    """
    Indexes local scan images into longitudinal timepoints, builds Tier 1/Tier 2
    mosaics, computes per-coordinate activity scores, and serves manifest + assets.
    """

    def __init__(
        self,
        image_dir: Path | str | None = None,
        cache_dir: Path | str | None = None,
        *,
        scan_gap_minutes: int = 15,
    ) -> None:
        default_img, default_cache = get_explorer_dirs()
        self.image_dir = Path(image_dir) if image_dir is not None else default_img
        self.cache_dir = Path(cache_dir) if cache_dir is not None else default_cache
        self.scan_gap_minutes = max(1, int(scan_gap_minutes))
        self._source_revision = None
        self._lock = threading.RLock()
        self._manifest: dict[str, Any] | None = None
        # Lookup: scan_id -> well -> "x,y" -> Path
        self._tile_paths: dict[str, dict[str, dict[str, Path]]] = {}

    @property
    def manifest_path(self) -> Path:
        return self.cache_dir / "manifest.json"

    def plate_mosaic_path(self, scan_id: str) -> Path:
        return self.cache_dir / "plates" / f"{scan_id}.jpg"

    def well_mosaic_path(self, scan_id: str, well: str) -> Path:
        return self.cache_dir / "wells" / scan_id / f"{well}.jpg"

    def _scan_image_files(self) -> list[dict[str, Any]]:
        """Discover all circular-scan tile files in image_dir (recursively)."""
        if not self.image_dir.exists():
            return []

        records: list[dict[str, Any]] = []
        for root, dirs, files in os.walk(self.image_dir):
            # Skip hidden cache directories
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fname in files:
                m = TILE_FILENAME_RE.match(fname)
                if not m:
                    continue
                short = m.group("short").lower()
                well = SHORT_TO_WELL.get(short)
                if not well:
                    continue
                try:
                    ts = datetime.datetime.strptime(m.group("ts"), "%Y%m%d_%H%M%S")
                except ValueError:
                    continue
                path = Path(root) / fname
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                records.append({
                    "well": well,
                    "x": int(m.group("x")),
                    "y": int(m.group("y")),
                    "coord_key": f"{int(m.group('x'))},{int(m.group('y'))}",
                    "ts": ts,
                    "path": path,
                    "mtime_ns": stat.st_mtime_ns,
                    "size": stat.st_size,
                })

        records.sort(key=lambda r: (r["ts"], r["path"]))
        return records

    def _group_into_scans(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Cluster chronologically sorted captures into longitudinal scan timepoints."""
        if not records:
            return []

        gap = datetime.timedelta(minutes=self.scan_gap_minutes)
        groups: list[list[dict[str, Any]]] = [[records[0]]]
        for rec in records[1:]:
            if rec["ts"] - groups[-1][-1]["ts"] > gap:
                groups.append([rec])
            else:
                groups[-1].append(rec)

        scans: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        first_ts = groups[0][0]["ts"]

        for idx, grp in enumerate(groups):
            start_ts = grp[0]["ts"]
            end_ts = grp[-1]["ts"]
            base_id = start_ts.strftime("%Y%m%d_%H%M")
            scan_id = base_id
            suffix = 1
            while scan_id in used_ids:
                scan_id = f"{base_id}_{suffix}"
                suffix += 1
            used_ids.add(scan_id)

            elapsed_hours = round((start_ts - first_ts).total_seconds() / 3600.0, 2)
            scans.append({
                "index": idx,
                "scan_id": scan_id,
                "timestamp": start_ts.isoformat(timespec="seconds"),
                "end_timestamp": end_ts.isoformat(timespec="seconds"),
                "label": start_ts.strftime("%b %d · %H:%M"),
                "elapsed_hours": elapsed_hours,
                "records": grp,
            })

        return scans

    @staticmethod
    def _revision(records):
        digest = hashlib.sha256()
        for record in records:
            entry = [str(record["path"]), record["mtime_ns"], record["size"]]
            digest.update(json.dumps(entry).encode("utf-8"))
        return digest.hexdigest()

    def build(self, *, force: bool = False, check_changes: bool = False) -> dict[str, Any]:
        """Index image_dir, build missing Tier 1/2 mosaics, compute activity scores, save manifest."""
        with self._lock:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / "plates").mkdir(parents=True, exist_ok=True)
            (self.cache_dir / "wells").mkdir(parents=True, exist_ok=True)

            records = self._scan_image_files()
            revision = self._revision(records)
            if check_changes and not force and self._manifest is not None and revision == self._source_revision:
                return self._manifest
            geometry = build_plate_geometry()
            scans = self._group_into_scans(records)

            tile_paths: dict[str, dict[str, dict[str, Path]]] = {}
            # For activity score: coord_id ("well|x,y") -> list of mean-intensity vectors across scans
            coord_fingerprints: dict[str, list[np.ndarray]] = {}
            manifest_scans: list[dict[str, Any]] = []

            grid_rows = geometry["grid_rows"]
            grid_cols = geometry["grid_cols"]
            atlas_w = geometry["atlas_width"]
            atlas_h = geometry["atlas_height"]

            # Precompute quick lookup of cell placement per well
            well_cells: dict[str, dict[str, dict[str, Any]]] = {}
            for well, winfo in geometry["wells"].items():
                well_cells[well] = {c["coord_key"]: c for c in winfo["cells"]}

            for scan in scans:
                scan_id = scan["scan_id"]
                scan_well_dir = self.cache_dir / "wells" / scan_id
                scan_well_dir.mkdir(parents=True, exist_ok=True)

                scan_revision = self._revision(scan["records"])
                marker = scan_well_dir / "source-revision"
                changed = force or not marker.exists() or marker.read_text() != scan_revision
                per_well: dict[str, dict[str, Path]] = {w: {} for w in PLATE_LAYOUT_WELLS}
                for rec in scan["records"]:
                    per_well[rec["well"]][rec["coord_key"]] = rec["path"]
                tile_paths[scan_id] = per_well

                well_counts: dict[str, int] = {}
                well_available_coords: dict[str, list[str]] = {}
                well_imgs_for_plate: dict[str, np.ndarray] = {}

                for well in PLATE_LAYOUT_WELLS:
                    present_map = per_well[well]
                    well_counts[well] = len(present_map)
                    well_available_coords[well] = list(present_map.keys())
                    w_path = self.well_mosaic_path(scan_id, well)
                    need_well_build = changed or not w_path.exists()

                    if need_well_build:
                        canvas = np.full((atlas_h, atlas_w, 3), (14, 15, 20), dtype=np.uint8)
                        for cell in geometry["wells"][well]["cells"]:
                            x0 = cell["gc"] * ATLAS_TILE_PX
                            y0 = cell["gr"] * ATLAS_TILE_PX
                            ckey = cell["coord_key"]

                            if cell["status"] == "clipped":
                                _draw_clipped_cell(canvas, x0, y0, ATLAS_TILE_PX)
                                continue

                            tpath = present_map.get(ckey)
                            if tpath is None or not tpath.exists():
                                _draw_missing_cell(canvas, x0, y0, ATLAS_TILE_PX)
                                continue

                            img = cv2.imread(str(tpath), cv2.IMREAD_COLOR)
                            if img is None:
                                _draw_missing_cell(canvas, x0, y0, ATLAS_TILE_PX)
                                continue

                            thumb = cv2.resize(
                                img, (ATLAS_TILE_PX, ATLAS_TILE_PX), interpolation=cv2.INTER_AREA
                            )
                            canvas[y0:y0 + ATLAS_TILE_PX, x0:x0 + ATLAS_TILE_PX] = thumb

                            # Tiny 8x8 grayscale fingerprint for longitudinal growth/activity score
                            fp = cv2.resize(
                                cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY),
                                (8, 8),
                                interpolation=cv2.INTER_AREA,
                            ).astype(np.float32)
                            coord_fingerprints.setdefault(f"{well}|{ckey}", []).append(fp)

                        cv2.imwrite(str(w_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 84])
                        well_imgs_for_plate[well] = canvas
                    else:
                        # Still read cached well mosaic for plate build or activity fingerprints if needed
                        cached = cv2.imread(str(w_path), cv2.IMREAD_COLOR)
                        if cached is not None:
                            well_imgs_for_plate[well] = cached
                            for cell in geometry["wells"][well]["cells"]:
                                if cell["status"] != "captured":
                                    continue
                                ckey = cell["coord_key"]
                                if ckey not in present_map:
                                    continue
                                x0 = cell["gc"] * ATLAS_TILE_PX
                                y0 = cell["gr"] * ATLAS_TILE_PX
                                patch = cached[y0:y0 + ATLAS_TILE_PX, x0:x0 + ATLAS_TILE_PX]
                                fp = cv2.resize(
                                    cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY),
                                    (8, 8),
                                    interpolation=cv2.INTER_AREA,
                                ).astype(np.float32)
                                coord_fingerprints.setdefault(f"{well}|{ckey}", []).append(fp)

                # Build Tier 1 plate mosaic (2x3)
                p_path = self.plate_mosaic_path(scan_id)
                if changed or not p_path.exists():
                    pw = 3 * PLATE_WELL_PX + 4 * PLATE_PAD_PX
                    ph = 2 * PLATE_WELL_PX + 3 * PLATE_PAD_PX
                    plate_canvas = np.full((ph, pw, 3), (12, 14, 19), dtype=np.uint8)
                    for idx_w, well in enumerate(PLATE_LAYOUT_WELLS):
                        row_i = idx_w // 3
                        col_i = idx_w % 3
                        px0 = PLATE_PAD_PX + col_i * (PLATE_WELL_PX + PLATE_PAD_PX)
                        py0 = PLATE_PAD_PX + row_i * (PLATE_WELL_PX + PLATE_PAD_PX)
                        w_img = well_imgs_for_plate.get(well)
                        if w_img is not None:
                            resized = cv2.resize(
                                w_img, (PLATE_WELL_PX, PLATE_WELL_PX), interpolation=cv2.INTER_AREA
                            )
                            plate_canvas[py0:py0 + PLATE_WELL_PX, px0:px0 + PLATE_WELL_PX] = resized
                        cv2.rectangle(
                            plate_canvas,
                            (px0, py0),
                            (px0 + PLATE_WELL_PX - 1, py0 + PLATE_WELL_PX - 1),
                            (45, 52, 68),
                            1,
                        )
                    cv2.imwrite(str(p_path), plate_canvas, [cv2.IMWRITE_JPEG_QUALITY, 85])

                if changed:
                    marker.write_text(scan_revision)
                manifest_scans.append({
                    "revision": scan_revision,
                    "index": scan["index"],
                    "scan_id": scan_id,
                    "timestamp": scan["timestamp"],
                    "end_timestamp": scan["end_timestamp"],
                    "label": scan["label"],
                    "elapsed_hours": scan["elapsed_hours"],
                    "tile_count": len(scan["records"]),
                    "well_counts": well_counts,
                    "available": well_available_coords,
                })

            # Compute normalized per-coordinate temporal activity scores (0.0 .. 1.0)
            raw_scores: dict[str, float] = {}
            for cid, fps in coord_fingerprints.items():
                if len(fps) >= 2:
                    # Combine total drift (last vs first) and cumulative step-to-step change
                    stack = np.stack(fps, axis=0)
                    drift = float(np.mean(np.abs(stack[-1] - stack[0])))
                    temporal_std = float(np.mean(np.std(stack, axis=0)))
                    raw_scores[cid] = 0.6 * drift + 0.4 * temporal_std
                elif len(fps) == 1:
                    raw_scores[cid] = float(np.std(fps[0])) * 0.25

            max_score = max(raw_scores.values()) if raw_scores else 1.0
            if max_score <= 1e-6:
                max_score = 1.0

            activity_scores: dict[str, float] = {
                cid: round(min(1.0, val / max_score), 3)
                for cid, val in raw_scores.items()
            }

            # Top active coordinates for one-click Multi-Select discovery
            top_active = sorted(
                (
                    {
                        "well": cid.split("|", 1)[0],
                        "coord_key": cid.split("|", 1)[1],
                        "x": int(cid.split("|", 1)[1].split(",")[0]),
                        "y": int(cid.split("|", 1)[1].split(",")[1]),
                        "score": score,
                    }
                    for cid, score in activity_scores.items()
                ),
                key=lambda item: item["score"],
                reverse=True,
            )[:24]

            manifest: dict[str, Any] = {
                "version": 1,
                "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
                "image_dir": str(self.image_dir),
                "total_images": len(records),
                "scan_count": len(manifest_scans),
                "geometry": geometry,
                "scans": manifest_scans,
                "activity_scores": activity_scores,
                "top_active": top_active,
            }

            tmp_path = self.manifest_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(manifest), encoding="utf-8")
            tmp_path.replace(self.manifest_path)

            self._tile_paths = tile_paths
            self._source_revision = revision
            self._manifest = manifest
            return manifest

    def get_manifest(self, *, auto_build: bool = True) -> dict[str, Any]:
        """Return the cached manifest, building it on first access if needed."""
        with self._lock:
            if self._manifest is not None:
                return self._manifest
            if auto_build:
                return self.build(force=False)
            if self.manifest_path.exists():
                self._manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                return self._manifest
            return self.build(force=False)

    def resolve_tile_path(self, scan_id: str, well: str, x: int, y: int) -> Path | None:
        """Resolve the raw full-res Tier 3 tile path for (scan_id, well, x, y)."""
        with self._lock:
            if not self._tile_paths:
                self.build(force=False)
            return self._tile_paths.get(scan_id, {}).get(well, {}).get(f"{int(x)},{int(y)}")

    def collect_download_files(
        self,
        *,
        scope: str,
        fmt: str = "tiles",
        well: str | None = None,
        x: int | None = None,
        y: int | None = None,
        dt_from: str | None = None,
        dt_to: str | None = None,
    ) -> list[tuple[Path, str]]:
        """
        Return a list of (disk_path, archive_name) pairs matching the requested
        explorer scope ('plate' | 'well' | 'coord'), format ('tiles' | 'stitched'),
        and optional ISO date/datetime range [dt_from, dt_to].
        """
        with self._lock:
            manifest = self.get_manifest(auto_build=True)
            if not self._tile_paths:
                self.build(force=False)

            lo = dt_from.strip() if dt_from else ""
            hi = dt_to.strip() if dt_to else ""
            if lo and len(lo) == 10:
                lo += "T00:00"
            if hi and len(hi) == 10:
                hi += "T23:59"

            matched_scans = []
            for scan in manifest.get("scans", []):
                ts = str(scan.get("timestamp", ""))[:16]
                if lo and ts < lo:
                    continue
                if hi and ts > hi:
                    continue
                matched_scans.append(scan)

            items: list[tuple[Path, str]] = []
            for scan in matched_scans:
                scan_id = scan["scan_id"]
                if fmt == "stitched":
                    if scope == "plate":
                        p = self.plate_mosaic_path(scan_id)
                        if p.exists():
                            items.append((p, f"plate_{scan_id}.jpg"))
                    elif scope == "well" and well:
                        p = self.well_mosaic_path(scan_id, well)
                        if p.exists():
                            items.append((p, f"{well}_{scan_id}.jpg"))
                else:
                    scan_wells = self._tile_paths.get(scan_id, {})
                    if scope == "plate":
                        for wname in PLATE_LAYOUT_WELLS:
                            for p in scan_wells.get(wname, {}).values():
                                if p.exists():
                                    items.append((p, f"{scan_id}/{wname}/{p.name}"))
                    elif scope == "well" and well:
                        for p in scan_wells.get(well, {}).values():
                            if p.exists():
                                items.append((p, f"{scan_id}/{p.name}"))
                    elif scope == "coord" and well is not None and x is not None and y is not None:
                        well_tiles = scan_wells.get(well, {})
                        p = well_tiles.get(f"{int(x)},{int(y)}")
                        if p is None and well_tiles:
                            # Fallback to nearest tile within 1 tile step (handles shifted well centers on older scans)
                            geom = manifest.get("geometry") or {}
                            max_dx = int(geom.get("step_x", 300))
                            max_dy = int(geom.get("step_y", 300))
                            best_p = None
                            best_d2 = float("inf")
                            for ckey, cand in well_tiles.items():
                                try:
                                    cx_s, cy_s = ckey.split(",", 1)
                                    dx = abs(int(cx_s) - int(x))
                                    dy = abs(int(cy_s) - int(y))
                                except ValueError:
                                    continue
                                if dx <= max_dx and dy <= max_dy:
                                    d2 = dx * dx + dy * dy
                                    if d2 < best_d2:
                                        best_d2 = d2
                                        best_p = cand
                            p = best_p
                        if p and p.exists():
                            items.append((p, p.name))

            return items


_explorer_instance: ExplorerIndex | None = None
_explorer_lock = threading.Lock()


def get_explorer_index() -> ExplorerIndex:
    """Return the process-wide ExplorerIndex singleton."""
    global _explorer_instance
    with _explorer_lock:
        if _explorer_instance is None:
            _explorer_instance = ExplorerIndex()
        return _explorer_instance


def reset_explorer_index(
    image_dir: Path | str | None = None,
    cache_dir: Path | str | None = None,
) -> ExplorerIndex:
    """Reset the global ExplorerIndex (useful for tests or changing data directories)."""
    global _explorer_instance
    with _explorer_lock:
        _explorer_instance = ExplorerIndex(image_dir=image_dir, cache_dir=cache_dir)
        return _explorer_instance
