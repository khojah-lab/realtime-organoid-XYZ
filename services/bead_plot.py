"""On-demand measurements of colored beads in registered, completed tile scans."""
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
import json
import math
import sqlite3
import time

import cv2
import numpy as np

from config import BASE_DIR, LA_TZ
from services import storage_manager as storage
from services.explorer_index import TILE_FILENAME_RE

# Version the cache when the detector or its diameter definition changes.
VERSION = 1
ANGLES = np.linspace(0, 2 * np.pi, 48, endpoint=False)
DIRECTIONS = np.stack((np.cos(ANGLES), np.sin(ANGLES)), axis=1)


def bead_diameters(image):
    """Fit circular outlines and require a coherent color change across the rim."""
    scale = min(1., 512 / max(image.shape[:2]))
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 1.4)
    circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=20,
                               param1=38, param2=30, minRadius=10, maxRadius=120)
    if circles is None:
        return []
    chroma = cv2.cvtColor(cv2.GaussianBlur(small, (7, 7), 2), cv2.COLOR_BGR2LAB)[:, :, 1:].astype(float)
    h, w = gray.shape
    candidates = []
    for x, y, radius in circles[0]:
        center = np.array([x, y])
        inside = np.rint(center + 0.85 * radius * DIRECTIONS).astype(int)
        outside = np.rint(center + 1.13 * radius * DIRECTIONS).astype(int)
        valid = ((outside >= 0) & (outside < [w, h]) &
                 (inside >= 0) & (inside < [w, h])).all(axis=1)
        if valid.sum() < 20:
            continue
        inner, outer = inside[valid], outside[valid]
        delta = chroma[inner[:, 1], inner[:, 0]] - chroma[outer[:, 1], outer[:, 0]]
        # Dust and bright reflections often have luminance edges but little chromatic contrast.
        direction = np.median(delta, axis=0)
        strength = np.linalg.norm(direction)
        if strength < 5:
            continue
        agreement = np.mean(delta @ (direction / strength) > 3)
        if agreement >= 0.65:
            candidates.append((agreement * strength, x, y, radius))
    accepted = []
    for _, x, y, r in sorted(candidates, reverse=True):
        if all(math.hypot(x-a, y-b) > 0.75 * (r+s) for a, b, s in accepted):
            accepted.append((x, y, r))
    return [float(2*r/scale) for _, _, r in accepted]


def scan_groups(day=None):
    """Use storage session IDs, including sessions spanning midnight."""
    groups = defaultdict(lambda: defaultdict(dict))
    dates = set()
    with storage.connect() as db:
        sql = """SELECT s.id, s.started, o.name, o.digest FROM scans s
                 JOIN originals o ON o.scan=s.id WHERE s.finished IS NOT NULL AND o.ready=1"""
        args = ()
        if day is not None:
            sql += " AND s.started>=? AND s.started<?"
            args = tuple(LA_TZ.localize(datetime.combine(d, datetime.min.time())).timestamp()
                         for d in (day, day + timedelta(days=1)))
        for row in db.execute(sql + " ORDER BY s.started,o.taken", args):
            match = TILE_FILENAME_RE.fullmatch(row["name"])
            if not match:
                continue
            stamp = datetime.fromtimestamp(row["started"], LA_TZ)
            dates.add(stamp.date().isoformat())
            if day is not None:
                coords = (int(match["x"]), int(match["y"]))
                groups[(row["id"], stamp.isoformat())][match["short"]][coords] = (
                    row["name"], row["digest"])
    return sorted(dates, reverse=True), groups


def measure_well(files):
    cache = BASE_DIR / "state" / "bead-plot.sqlite3"
    cache.parent.mkdir(exist_ok=True, parents=True)
    count = analyzed = 0
    diameter_sum = seconds = 0.
    with closing(sqlite3.connect(cache, timeout=20)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS tiles (
            digest TEXT, version INTEGER, n INTEGER, diameter REAL, seconds REAL,
            PRIMARY KEY(digest,version))""")
        for name, digest in files:
            measurement = db.execute("SELECT n,diameter,seconds FROM tiles WHERE digest=? AND version=?",
                                     (digest, VERSION)).fetchone()
            if measurement is None:
                for kind in ("original", "aws", "drive"):
                    path = storage.safe(kind, name)
                    if path.is_file():
                        try:
                            raw = np.fromfile(path, dtype=np.uint8)
                            image = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size else None
                        except (OSError, cv2.error):
                            continue
                        if image is not None:
                            break
                else:
                    continue
                start = time.perf_counter()
                sizes = bead_diameters(image)
                measurement = (len(sizes), sum(sizes), time.perf_counter()-start)
                with db:
                    db.execute("INSERT OR IGNORE INTO tiles VALUES(?,?,?,?,?)",
                               (digest, VERSION, *measurement))
            n, diameter, elapsed = measurement
            count += n
            diameter_sum += diameter
            seconds += elapsed
            analyzed += 1
    complete = analyzed == len(files) and analyzed > 0
    return dict(count=count if complete else None,
                size=diameter_sum/count if complete and count else None,
                seconds=seconds if complete else None, analyzed=analyzed, total=len(files))


def planned_tiles(day: date):
    """Use recorded scan coverage when available, including failed captures."""
    result = {}
    folder = BASE_DIR / "timing_data"
    for path in folder.glob(f"scan_timing_{day:%Y%m%d}_*.json"):
        try:
            report = json.loads(path.read_text(encoding="utf8"))
            result[report["storage_scan_id"]] = {
                well["short_id"]: well["tiles_planned"] for well in report["per_well"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result
