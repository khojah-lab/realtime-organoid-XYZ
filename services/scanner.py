"""
services/scanner.py
────────────────────────────────────────────────────────────────
Automated 6-well plate scanning workflow and hourly scan scheduler.
Coordinates stage movement, LED illumination, image capture, and
real-time UI status updates.
────────────────────────────────────────────────────────────────
"""

import datetime
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
import cv2
import pytz

from config import (
    AUTO_SCAN_ENABLED,
    BASE_DIR,
    LA_TZ,
    CAPTURE_JPEG_QUALITY,
)
from time_plot.analytics import record_field
from hardware.camera import capture_fresh_bgr_frame
from hardware.gpio_control import set_led
from services.stage_navigator import get_navigator
from services import storage_manager
from services.telemetry import Timer, emit_socket_event, log_event

TIMING_DATA_DIR = BASE_DIR / "timing_data"

# ── Scan Status State (shared with UI) ────────────────────────
_scan_record_dir = BASE_DIR / "state"
_scan_record_files = {
    "manual": _scan_record_dir / "last_manual_scan.txt",
    "scheduled": _scan_record_dir / "last_scheduled_scan.txt",
}


def _load_last_scan(path):
    try:
        return path.read_text(encoding="utf8").strip() or "No scan recorded"
    except FileNotFoundError:
        return "No scan recorded"
    except (OSError, UnicodeError) as exc:
        print(f"[SCAN] Could not load last scan: {exc}")
        return "Scan history unavailable"


scan_status = {
    "running":      False,
    "last_scan":    _load_last_scan(_scan_record_dir / "last_scan.txt"),
    "last_manual_scan": _load_last_scan(_scan_record_files["manual"]),
    "last_scheduled_scan": _load_last_scan(_scan_record_files["scheduled"]),
    "next_scan":    "Calculating..." if AUTO_SCAN_ENABLED else "—",
    "current_step": "",
    "scan_progress": None,
}

_active_cancel = None
_scheduler_started = False
_scan_lock = threading.Lock()
autofocus_lock = threading.Lock()


def reserve_scan(mode, *, source="manual"):
    global _active_cancel
    with _scan_lock:
        if _active_cancel is not None or autofocus_lock.locked():
            return None
        _active_cancel = threading.Event()
        scan_status.update(running=True, mode=mode, source=source, stopping=False, current_step="Starting scan...")
        return _active_cancel


def request_scan_stop(source=None):
    with _scan_lock:
        if _active_cancel is not None and (source is None or scan_status["source"] == source):
            _active_cancel.set()
            scan_status["stopping"] = True
        return dict(scan_status)


def finish_scan_status(cancel, stopped_message, result="Failed"):
    global _active_cancel
    with _scan_lock:
        if cancel.is_set():
            scan_status["current_step"] = stopped_message
            result = "Stopped"
        mode = "6-Well Scan"
        timestamp = datetime.datetime.now(LA_TZ).strftime("%Y-%m-%d %H:%M %Z")
        record = f"{timestamp} · {mode} · {result}"
        scan_status["last_scan"] = record
        source = scan_status["source"]
        scan_status[f"last_{source}_scan"] = record
        for path in (_scan_record_files[source], _scan_record_dir / "last_scan.txt"):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix(".tmp")
                temp.write_text(record, encoding="utf8")
                temp.replace(path)
            except OSError as exc:
                print(f"[SCAN] Could not persist {path.name}: {exc}")
        scan_status.update(running=False, mode=None, source=None, stopping=False, scan_progress=None)
        _active_cancel = None
        emit_socket_event("scan_status", get_scan_status())


def get_scan_status() -> dict:
    """Return a copy of the current scan status dictionary."""
    snapshot = dict(scan_status)
    progress = snapshot.get("scan_progress")
    if isinstance(progress, dict):
        snapshot["scan_progress"] = {
            "phase": progress.get("phase"),
            "current_tile_index": progress.get("current_tile_index"),
            "completed_indices": list(progress.get("completed_indices", ())),
            "failed_indices": list(progress.get("failed_indices", ())),
            "total_tiles": progress.get("total_tiles", 0),
        }
    return snapshot


def take_scan_photo(chamber_name: str, drive_session=None, *, analytics_well=None) -> str | None:
    now = datetime.datetime.now(LA_TZ)
    name = f"{chamber_name}_{now.strftime('%Y%m%d_%H%M%S')}.jpg"
    try:
        frame = capture_fresh_bgr_frame()
        if frame is None:
            raise RuntimeError("Camera frame unavailable")
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        path = storage_manager.capture(drive_session, name, now, encoded.tobytes())
        if analytics_well:
            try:
                record_field(frame, analytics_well, drive_session, now, name)
            except Exception as exc:
                print(f"[ANALYTICS] Could not record {name}: {exc!r}", flush=True)
        return path
    except Exception as exc:
        print(f"[SCAN] Capture failed: {exc}")
        return None


def _format_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    mins, rem = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h {mins:02d}m {rem:02d}s"
    if mins:
        return f"{mins}m {rem:02d}s"
    return f"{rem}s"


def _atomic_write_file(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
    try:
        with temp.open("xb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _capture_tile_photo(
    sid: str,
    short_id: str,
    x: int,
    y: int,
    *,
    max_retries: int = 2,
) -> str | None:
    """
    Capture one fresh BGR frame and register it in `storage_manager` as:
      <wellid>_<x>_<y>_<YYYYMMDD_HHMMSS>.jpg
    """
    frame = None
    for attempt in range(max_retries + 1):
        frame = capture_fresh_bgr_frame()
        if frame is not None:
            break
        if attempt < max_retries:
            time.sleep(0.15)

    if frame is None:
        print(f"[SCAN] Capture failed at {short_id} ({x}, {y}): camera frame unavailable")
        return None

    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY])
    if not ok:
        print(f"[SCAN] JPEG encoding failed at {short_id} ({x}, {y})")
        return None

    jpeg_bytes = encoded.tobytes()
    now = datetime.datetime.now(LA_TZ)
    for offset_sec in range(3):
        candidate_time = now + datetime.timedelta(seconds=offset_sec)
        name = f"{short_id}_{int(x)}_{int(y)}_{candidate_time.strftime('%Y%m%d_%H%M%S')}.jpg"
        try:
            return storage_manager.capture(sid, name, candidate_time, jpeg_bytes)
        except ValueError as exc:
            if "already exists" in str(exc) and offset_sec < 2:
                continue
            print(f"[SCAN] Storage capture failed for {name}: {exc}")
            return None
        except Exception as exc:
            print(f"[SCAN] Storage capture failed for {name}: {exc}")
            return None
    return None


def run_scan() -> None:
    cancel = reserve_scan("six_chamber")
    if cancel is None:
        return
    _run_reserved_scan(cancel)


def _run_reserved_scan(cancel):
    result = "Failed"
    sid = None
    try:
        sid = storage_manager.begin_scan()
        result = _run_scan(sid, cancel)
    except Exception as exc:
        scan_status["current_step"] = str(exc)
        emit_socket_event("scan_status", scan_status)
        print(f"[SCAN] {exc}")
    finally:
        try:
            if sid:
                storage_manager.finish_scan(sid)
        except Exception:
            result = "Failed"
            raise
        finally:
            finish_scan_status(cancel, "6-well scan stopped.", result)


def _run_scan(sid: str, cancel, *, timing_dir: Path | None = None) -> str | None:
    """
    Execute the fixed-order 6-well circular scan (default 514 photos),
    starting and ending at (0, 0), registering every JPEG through
    `storage_manager` (for Drive/S3 `<well>/<coord>/<date>/` upload)
    and writing a timing summary JSON under `timing_data/`.
    """
    nav = get_navigator()
    if nav.state.get("position_uncertain"):
        raise ValueError("Stage position uncertain. Align to a known well and Sync before scanning.")

    geom = dict(nav.geometry)
    radius = int(geom["well_radius_steps"])
    step_x = int(geom["step_x"])
    step_y = int(geom["step_y"])
    settle_sec = float(geom.get("move_settle_sec", 0.5))

    initial_pos = {"x": int(nav.pos["x"]), "y": int(nav.pos["y"])}
    start_pos = {"x": 0, "y": 0}
    plan = nav.plan_multi_well_circular_scan(
        radius=radius,
        step_x=step_x,
        step_y=step_y,
    )
    planned_wells = plan["wells"]
    total_tiles = int(plan["total_tiles"])
    if not planned_wells or total_tiles == 0:
        raise ValueError("No tiles fit within circle and soft limits across any well.")

    report_dir = Path(timing_dir) if timing_dir is not None else TIMING_DATA_DIR
    report_dir.mkdir(parents=True, exist_ok=True)

    scan_id = datetime.datetime.now(LA_TZ).strftime("%Y%m%d_%H%M%S")
    well_order_short = [w["short_id"] for w in planned_wells]

    log_event(
        f"SCAN_6WELL_START     order={','.join(well_order_short)} "
        f"(R={radius}, step={step_x}x{step_y}, {total_tiles} tiles)"
    )
    completed_indices: list[int] = []
    failed_indices: list[int] = []
    scan_status["running"] = True
    scan_status["scan_progress"] = {
        "phase": "moving_to_zero" if (int(nav.pos["x"]), int(nav.pos["y"])) != (0, 0) else "scanning",
        "current_tile_index": None,
        "completed_indices": completed_indices,
        "failed_indices": failed_indices,
        "total_tiles": total_tiles,
    }
    scan_status["current_step"] = (
        f"Starting 6-well scan ({total_tiles} tiles, order: {' → '.join(well_order_short)})..."
    )
    emit_socket_event("scan_status", get_scan_status())

    set_led(True)
    emit_socket_event("led_state", {"state": True})
    print(f"  [LED] ON for 6-well circular scan ({total_tiles} tiles)")

    t_scan_start = time.perf_counter()
    captured = 0
    failed = 0
    tiles_done = 0
    total_move_sec = 0.0
    total_settle_sec = 0.0
    total_capture_sec = 0.0
    initial_move_to_zero_sec = 0.0
    return_to_zero_sec = 0.0
    per_well_summary: list[dict] = []
    status_label = "completed"

    with Timer("FULL_SCAN"):
        try:
            if (int(nav.pos["x"]), int(nav.pos["y"])) != (0, 0):
                scan_status["current_step"] = "Moving to (0, 0) start landmark..."
                emit_socket_event("scan_status", scan_status)
                t_init = time.perf_counter()
                nav.move_to(0, 0, cancel=cancel)
                initial_move_to_zero_sec = time.perf_counter() - t_init
                if cancel.is_set():
<<<<<<< HEAD
                    return
                fname = take_scan_photo(chamber, drive_session, analytics_well=chamber)

                if fname:
                    captured_files.append(fname)
                    print(f"  ✓ Chamber {i+1} complete\n")
                else:
                    print(f"  ⚠ Chamber {i+1} photo failed\n")

            elapsed = time.time() - scan_start
            print(f"  Captures done: {len(captured_files)}/{len(CHAMBER_NAMES)} in {elapsed:.0f}s")

            print("\n" + "=" * 45)
            print("  RETURNING TO START POSITION (bottom_right)")
            print("=" * 45)

            scan_status["current_step"] = "Returning to start..."
            emit_socket_event("scan_status", scan_status)

            if move_to_chamber("bottom_right"):
                print("  Returned to bottom_right")
            return f"{len(captured_files)}/{len(CHAMBER_NAMES)} photos saved"

        finally:
            set_led(False)
            emit_socket_event("led_state", {"state": False})
            print("  [LED] OFF after scan\n")

            if not cancel.is_set():
                scan_status["current_step"] = ""


def start_circular_scan(data, *, remember_geometry=False, source="manual"):
    if get_scan_status()["running"]:
        return {"error": "A scan is already running"}, 409

    nav = get_navigator()
    if nav.state.get("position_uncertain"):
        log_event("SCAN_REJECTED        Stage position uncertain; zero or sync required")
        return {
            "error": "Stage position is marked UNCERTAIN after an interrupted move. Zero or Sync first."
        }, 409

    well_name = (data.get("well") or "bottom_middle").strip()
    if well_name not in nav.bookmarks:
        return {"error": f"Unknown bookmark '{well_name}'"}, 400

    geom = dict(nav.geometry)
    try:
        if all(k in data and data[k] not in (None, "") for k in ("radius", "step_x", "step_y")):
            radius, sx, sy = (int(data[k]) for k in ("radius", "step_x", "step_y"))
            if min(radius, sx, sy) < 1:
                raise ValueError("Radius and step sizes must be positive.")
            if remember_geometry:
                nav.set_geometry(radius, sx, sy)
            geom.update(well_radius_steps=radius, step_x=sx, step_y=sy)
    except ValueError as e:
        return {"error": str(e)}, 400

    cx, cy = nav.bookmarks[well_name]
    tiles = nav.generate_circular_grid(
        center_x=cx,
        center_y=cy,
        radius=int(geom["well_radius_steps"]),
        step_x=int(geom["step_x"]),
        step_y=int(geom["step_y"]),
    )
    if not tiles:
        return {"error": "No tiles fit within circle and soft limits"}, 400

    cancel = reserve_scan("circular", source=source)
    if cancel is None:
        return {"error": "A scan is already running"}, 409

    def run_circular_scan(session):
        t_start = time.perf_counter()
        scan_status["running"] = True
        scan_status["current_step"] = f"Starting circular scan on {well_name} ({len(tiles)} tiles)..."
        emit_socket_event("scan_status", scan_status)

        set_led(True)
        emit_socket_event("led_state", {"state": True})

        log_event(
            f"SCAN_WELL_START      {well_name} (R={geom['well_radius_steps']}, "
            f"step={geom['step_x']}x{geom['step_y']}, {len(tiles)} tiles)"
        )

        settle_sec = float(geom.get("move_settle_sec", 0.5))
        captured = 0

        try:
            for idx, tile in enumerate(tiles, 1):
=======
                    status_label = "stopped"
                    return None

            for w_idx, well_plan in enumerate(planned_wells, 1):
>>>>>>> 2991b7ae249b76badeac81b3894f6421b70b4221
                if cancel.is_set():
                    status_label = "stopped"
                    return None

                well_name = well_plan["well"]
                short_id = well_plan["short_id"]
                tiles = well_plan["tiles"]
                t_well_start = time.perf_counter()
                well_captured = 0
                well_failed = 0
                well_move_sec = 0.0
                well_settle_sec = 0.0
                well_capture_sec = 0.0

<<<<<<< HEAD
                tile_label = f"{well_name}_r{r_idx:02d}_c{c_idx:02d}"
                saved = take_scan_photo(tile_label, session, analytics_well=well_name if (tx, ty) == (cx, cy) else None)
                if saved:
                    captured += 1
                tile_us = int((time.perf_counter() - t_tile) * 1_000_000)
                log_event(
                    f"SCAN_TILE [{idx:02d}/{len(tiles):02d}]    {tile_label} @ (X={pos['x']:+d}, Y={pos['y']:+d})",
                    latency_us=tile_us,
                )
=======
                log_event(f"SCAN_WELL_BEGIN      [{w_idx}/{len(planned_wells)}] {well_name} ({short_id}, {len(tiles)} tiles)")
>>>>>>> 2991b7ae249b76badeac81b3894f6421b70b4221

                for tile in tiles:
                    if cancel.is_set():
                        status_label = "stopped"
                        return None

                    tx, ty = tile["x"], tile["y"]
                    elapsed = time.perf_counter() - t_scan_start
                    eta_str = ""
                    if tiles_done > 0:
                        avg = elapsed / tiles_done
                        eta_str = f" · ETA {_format_duration(avg * (total_tiles - tiles_done))}"

                    scan_status["scan_progress"]["phase"] = "scanning"
                    scan_status["scan_progress"]["current_tile_index"] = tiles_done
                    scan_status["current_step"] = (
                        f"Well {w_idx}/{len(planned_wells)} ({short_id}) · "
                        f"Tile {tiles_done + 1}/{total_tiles} @ ({tx:+d}, {ty:+d}) · "
                        f"{_format_duration(elapsed)} elapsed{eta_str}"
                    )
                    emit_socket_event("scan_status", get_scan_status())

                    t0 = time.perf_counter()
                    pos = nav.move_to(tx, ty, cancel=cancel)
                    t_move = time.perf_counter() - t0
                    well_move_sec += t_move
                    total_move_sec += t_move

                    if cancel.is_set():
                        status_label = "stopped"
                        return None

                    t1 = time.perf_counter()
                    if cancel.wait(max(0.0, settle_sec)):
                        status_label = "stopped"
                        return None
                    t_settle = time.perf_counter() - t1
                    well_settle_sec += t_settle
                    total_settle_sec += t_settle

                    t2 = time.perf_counter()
                    saved_path = _capture_tile_photo(sid, short_id, pos["x"], pos["y"])
                    t_cap = time.perf_counter() - t2
                    well_capture_sec += t_cap
                    total_capture_sec += t_cap
                    tile_idx = tiles_done
                    tiles_done += 1

                    if saved_path is not None:
                        captured += 1
                        well_captured += 1
                        completed_indices.append(tile_idx)
                    else:
                        failed += 1
                        well_failed += 1
                        failed_indices.append(tile_idx)

                per_well_summary.append({
                    "well": well_name,
                    "short_id": short_id,
                    "tiles_planned": len(tiles),
                    "tiles_captured": well_captured,
                    "tiles_failed": well_failed,
                    "elapsed_sec": round(time.perf_counter() - t_well_start, 2),
                    "move_sec": round(well_move_sec, 2),
                    "settle_sec": round(well_settle_sec, 2),
                    "capture_sec": round(well_capture_sec, 2),
                })

            scan_status["scan_progress"]["phase"] = "returning_to_zero"
            scan_status["scan_progress"]["current_tile_index"] = None
            scan_status["current_step"] = "Returning to (0, 0) landmark..."
            emit_socket_event("scan_status", get_scan_status())
            t_ret = time.perf_counter()
            pos = nav.move_to(0, 0, cancel=cancel)
            return_to_zero_sec = time.perf_counter() - t_ret
            if cancel.is_set():
                status_label = "stopped"
                return None

            total_elapsed = time.perf_counter() - t_scan_start
            log_event(
                f"SCAN_RETURN_ZERO     Arrived at (X={pos['x']:+d}, Y={pos['y']:+d}) — "
                f"{captured}/{total_tiles} tiles in {_format_duration(total_elapsed)}, awaiting landmark check",
                latency_us=int(total_elapsed * 1_000_000),
            )
            emit_socket_event(
                "scan_verify_prompt",
                {
                    "well": "all_6_wells",
                    "tiles_captured": captured,
                    "tiles_total": total_tiles,
                    "position": pos,
                },
            )
            return f"{captured}/{total_tiles} photos in {_format_duration(total_elapsed)}"

        finally:
            set_led(False)
            emit_socket_event("led_state", {"state": False})
            print("  [LED] OFF after 6-well scan\n")

            total_elapsed = time.perf_counter() - t_scan_start
            timing_report = {
                "scan_id": scan_id,
                "storage_scan_id": sid,
                "status": status_label,
                "initial_position": initial_pos,
                "start_position": start_pos,
                "well_order": well_order_short,
                "geometry": {
                    "radius": radius,
                    "step_x": step_x,
                    "step_y": step_y,
                    "settle_sec": settle_sec,
                },
                "soft_limits": dict(nav.soft_limits),
                "tiles_planned": total_tiles,
                "tiles_captured": captured,
                "tiles_failed": failed,
                "total_elapsed_sec": round(total_elapsed, 2),
                "initial_move_to_zero_sec": round(initial_move_to_zero_sec, 2),
                "total_move_sec": round(total_move_sec, 2),
                "total_settle_sec": round(total_settle_sec, 2),
                "total_capture_sec": round(total_capture_sec, 2),
                "return_to_zero_sec": round(return_to_zero_sec, 2),
                "per_well": per_well_summary,
            }
            report_path = report_dir / f"scan_timing_{scan_id}.json"
            try:
                _atomic_write_file(report_path, json.dumps(timing_report, indent=2).encode("utf-8"))
            except OSError as exc:
                print(f"[SCAN] Could not write timing report: {exc}")

            log_event(
                f"SCAN_6WELL_END       status={status_label} {captured}/{total_tiles} photos "
                f"(failed={failed}) in {_format_duration(total_elapsed)}",
                latency_us=int(total_elapsed * 1_000_000),
            )
            if not cancel.is_set():
                scan_status["current_step"] = ""

<<<<<<< HEAD
    def worker():
        result = "Failed"
        try:
            session = storage_manager.begin_scan()
            try:
                result = run_circular_scan(session)
            finally:
                storage_manager.finish_scan(session)
        finally:
            finish_scan_status(cancel, "Circular scan stopped.", result)

    try:
        threading.Thread(target=worker, daemon=True).start()
    except RuntimeError:
        finish_scan_status(cancel, "Scan could not start.")
        raise
    return {"status": "started", "well": well_name, "tiles": len(tiles)}, 200

=======
>>>>>>> 2991b7ae249b76badeac81b3894f6421b70b4221

_schedule_changed = threading.Condition()
_schedule_file = BASE_DIR / "state" / "scan_schedule.json"
_schedule = dict(enabled=AUTO_SCAN_ENABLED, mode="six_chamber", start="00:00", end="23:59", interval=60)


def validate_schedule(data):
    if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
        raise ValueError("Choose whether the schedule is enabled.")
    interval_only = data.get("timing") == "interval"
    for key in (() if interval_only else ("start", "end")):
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", str(data.get(key))):
            raise ValueError("Enter start and end times in HH:MM format.")
    minutes = data.get("interval")
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise ValueError("Interval must be a whole number from 1 to 1440 minutes.")
    settings = dict(enabled=data["enabled"], interval=minutes)
    if interval_only or "anchor" in data:
        anchor = data.get("anchor")
        if type(anchor) is not int or not 0 <= anchor <= 253402214400:
            raise ValueError("Invalid interval start time.")
        settings["anchor"] = anchor
    if interval_only:
        settings["timing"] = "interval"
    else:
        settings.update(start=data["start"], end=data["end"])
        settings["wait_for_start"] = data.get("wait_for_start", True) is True
    for key in ("start_date", "end_date"):
        value = data.get(key)
        if value not in (None, ""):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                raise ValueError("Choose a valid calendar date.")
            datetime.date.fromisoformat(value)
            settings[key] = value
    if settings.get("end_date") and settings.get("start_date", "") > settings["end_date"]:
        raise ValueError("End date must be on or after the start date.")
    settings["mode"] = "six_chamber"
    return settings


def get_schedule():
    with _schedule_changed:
        return dict(_schedule)


def window_day(settings, local):
    """Identify the daily window containing this local time, including overnight windows."""
    date = local.date()
    clock = local.strftime("%H:%M")
    start, end = settings["start"], settings["end"]
    if not settings.get("start_date", "") <= date.isoformat() <= settings.get("end_date", "9999-12-31"):
        return None
    if start <= clock <= end or (start > end and clock >= start):
        return date
    if start > end and clock <= end:
        previous = date - datetime.timedelta(days=1)
        if previous.isoformat() >= settings.get("start_date", ""):
            return previous
    return None


def launch_scheduled_scan(settings):
    cancel = reserve_scan("six_chamber", source="scheduled")
    if cancel is None:
        raise ValueError("A scan is already running.")
    try:
        threading.Thread(target=_run_reserved_scan, args=(cancel,), daemon=True).start()
    except RuntimeError:
        finish_scan_status(cancel, "Scan could not start.")
        raise


def persist_schedule(settings):
    _schedule_file.parent.mkdir(parents=True, exist_ok=True)
    temp = _schedule_file.with_suffix(".tmp")
    temp.write_text(json.dumps(settings), encoding="utf8")
    temp.replace(_schedule_file)


def save_schedule(data):
    global _schedule
    now = datetime.datetime.now(LA_TZ)
    if isinstance(data, dict):
        data = dict(data, anchor=int(now.timestamp()))
    settings = validate_schedule(data)
    immediate = settings["enabled"] and (
        settings.get("timing") == "interval" or window_day(settings, now) is not None
    )
    if settings["enabled"] and settings.get("wait_for_start"):
        # Find the first eligible occurrence of the selected clock time.
        first_window = dict(settings, end=settings["start"])
        first_window.pop("anchor", None)
        first = next_scan_time(first_window, now)
        if first is None:
            raise ValueError("The selected start time has passed for all selected dates.")
        settings["anchor"] = int(first.timestamp())
        immediate = False
    if settings["enabled"] and not immediate and next_scan_time(settings, now) is None:
        raise ValueError("No scan start remains within the selected dates and times.")
    with _schedule_changed:
        if settings["enabled"] and _schedule["enabled"]:
            raise ValueError("An automatic schedule is already enabled.")
        persist_schedule(settings)
        if immediate:
            try:
                launch_scheduled_scan(settings)
            except Exception:
                persist_schedule(_schedule)
                raise
        elif not settings["enabled"]:
            request_scan_stop(source="scheduled")
        _schedule = settings
        _schedule_changed.notify_all()
        emit_socket_event("scan_schedule", settings)
    return settings


def next_scan_time(settings, now):
    if not settings["enabled"]:
        return None
    if settings.get("wait_for_start") and settings.get("anchor", 0) > now.timestamp():
        return datetime.datetime.fromtimestamp(settings["anchor"], LA_TZ)
    if settings.get("timing") == "interval":
        period = settings["interval"] * 60
        anchor = settings["anchor"]
        slot = max(1, int((now.timestamp() - anchor) // period) + 1)
        return datetime.datetime.fromtimestamp(anchor + slot * period, LA_TZ)

    # On the activation day, space slots from the actual first scan.
    initial_window = None
    if "anchor" in settings:
        anchor = settings["anchor"]
        initial_window = window_day(settings, datetime.datetime.fromtimestamp(anchor, LA_TZ))
        if initial_window:
            period = settings["interval"] * 60
            slot = max(1, int((now.timestamp() - anchor) // period) + 1)
            due = datetime.datetime.fromtimestamp(anchor + slot * period, LA_TZ)
            if window_day(settings, due) == initial_window:
                return due

    def minutes(value):
        hour, minute = map(int, value.split(":"))
        return hour * 60 + minute

    start = minutes(settings["start"])
    span = (minutes(settings["end"]) - start) % 1440
    # Walk real minutes so nonexistent spring-forward times are skipped.
    candidate = now.astimezone(datetime.timezone.utc).replace(second=0, microsecond=0)
    first = datetime.date.fromisoformat(settings["start_date"]) if settings.get("start_date") else None
    last = datetime.date.fromisoformat(settings["end_date"]) if settings.get("end_date") else None
    if first and now.astimezone(LA_TZ).date() < first:
        midnight = LA_TZ.localize(datetime.datetime.combine(first, datetime.time.min))
        candidate = midnight.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=1)
    while True:
        candidate += datetime.timedelta(minutes=1)
        local = candidate.astimezone(LA_TZ)
        if last and local.date() > last:
            return None
        minute = local.hour * 60 + local.minute
        if first and local.date() == first and minute < start:
            continue
        offset = (minute - start) % 1440
        if offset <= span and offset % settings["interval"] == 0:
            if initial_window is None or window_day(settings, local) != initial_window:
                return local


def _scan_scheduler_loop():
    global _schedule
    while True:
        with _schedule_changed:
            now = datetime.datetime.now(LA_TZ)
            due = next_scan_time(_schedule, now)
            scan_status["next_scan"] = due.strftime("%Y-%m-%d %H:%M %Z") if due else "—"
            scan_status["next_scan_iso"] = due.isoformat() if due else None
            emit_socket_event("scan_status", dict(scan_status))
            if due is None:
                if _schedule["enabled"]:
                    # The final eligible slot has passed. Also applies after a restart.
                    _schedule = dict(_schedule, enabled=False)
                    emit_socket_event("scan_schedule", dict(_schedule))
                _schedule_changed.wait()
                continue
            if _schedule_changed.wait(timeout=max(0, due.timestamp() - time.time())):
                continue
            try:
                launch_scheduled_scan(_schedule)
            except Exception as exc:
                log_event(f"Scheduled scan skipped: {exc!r}")



def start_scan_scheduler():
    global _scheduler_started, _schedule
    with _schedule_changed:
        if _scheduler_started:
            return
        try:
            _schedule = validate_schedule(json.loads(_schedule_file.read_text(encoding="utf8")))
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as exc:
            _schedule["enabled"] = False
            print(f"[SCAN] Schedule disabled: {exc}")
        _scheduler_started = True
        threading.Thread(target=_scan_scheduler_loop, daemon=True, name="ScanScheduler").start()
