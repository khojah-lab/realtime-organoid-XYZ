"""
routes/motion_routes.py
────────────────────────────────────────────────────────────────
Routes for 3-axis (XYZ) stepper motor positioning, stage navigation
bookmarks, circular well scanning, DC shaker motor channels, and
camera zoom/focus/autofocus adjustments.
────────────────────────────────────────────────────────────────
"""

from contextlib import ExitStack
import threading
import time
from flask import Blueprint, jsonify, request

from config import DEFAULT_MANUAL_STEPS
from hardware.gpio_control import StageLimitError
from hardware.camera import capture_fresh_bgr_frame
from hardware.dc_motors import (
    get_motor_states,
    set_all_motors,
    set_motor,
    stop_all_motors,
    stop_motor as stop_motor_single,
)
from hardware.stepper_motors import release_all
from routes.main_routes import system_params
from services.scanner import autofocus_lock, get_scan_status, request_scan_stop, reserve_autofocus
from services.stage_navigator import get_navigator
from services.telemetry import log_event

motion_bp = Blueprint("motion", __name__)

# Each request moves one short burst. The UI repeats requests while a button is
# held, so a burst is dropped if the same axis is still moving (otherwise two
# threads would step the same motor at once).
axis_locks = {"x": threading.Lock(), "y": threading.Lock(), "z": threading.Lock()}
jog_cancels = {axis: threading.Event() for axis in axis_locks}
nav_move_lock = threading.Lock()
active_goto = None  # (cancel, finished) events for the current navigation command


def cancel_goto():
    with nav_move_lock:
        if active_goto is not None:
            cancel, finished = active_goto
            cancel.set()
            return finished
    return None

MOVE_DIRECTIONS = {"up", "down", "left", "right", "forward", "backward"}


def _parse_steps() -> int:
    """Use the requested step count for both taps and hold repeats."""
    try:
        val = int(request.values.get("steps", DEFAULT_MANUAL_STEPS))
        return max(1, min(10000, abs(val)))
    except (ValueError, TypeError):
        return DEFAULT_MANUAL_STEPS


def start_move(axis: str, steps: int, event_name: str, delta_label: str):
    """
    Validate scan-running state, acquire the per-axis lock non-blocking,
    and run `StageNavigator.jog_axis` in a background daemon thread.
    """
    if get_scan_status()["running"] and not request.values.get("override"):
        if not request.values.get("repeat"):
            log_event(f"{event_name}_REJECTED  Scan in progress")
        return "SCAN_RUNNING", 409

    is_repeat = bool(request.values.get("repeat"))
    lock = axis_locks[axis]
    if not lock.acquire(blocking=False):
        return "BUSY"
    cancel = jog_cancels[axis]
    cancel.clear()

    def run():
        t0 = time.perf_counter()
        try:
            nav = get_navigator()
            pos = nav.jog_axis(axis, steps, cancel)
            if not is_repeat:
                elapsed_us = int((time.perf_counter() - t0) * 1_000_000)
                log_event(
                    f"{event_name:<20} {delta_label} -> (X={pos['x']:+d}, Y={pos['y']:+d}, Z={pos['z']:+d})",
                    latency_us=elapsed_us,
                )
        except StageLimitError:
            return  # Navigator reported the limit and saved the partial position.
        finally:
            lock.release()

    threading.Thread(target=run, daemon=True).start()
    return "OK"


# ── XYZ Stepper Stage Controls (Tracked via StageNavigator) ───
@motion_bp.route("/up", methods=["POST"])
def up():
    s = _parse_steps()
    return start_move("z", s, "MOVE_UP", f"dz=+{s}")


@motion_bp.route("/down", methods=["POST"])
def down():
    s = _parse_steps()
    return start_move("z", -s, "MOVE_DOWN", f"dz=-{s}")


@motion_bp.route("/left", methods=["POST"])
def left():
    s = _parse_steps()
    return start_move("x", -s, "MOVE_LEFT", f"dx=-{s}")


@motion_bp.route("/right", methods=["POST"])
def right():
    s = _parse_steps()
    return start_move("x", s, "MOVE_RIGHT", f"dx=+{s}")


@motion_bp.route("/forward", methods=["POST"])
def forward():
    # +Y moves from bottom row toward top row (stepper.BACKWARD inside StageNavigator)
    s = _parse_steps()
    return start_move("y", s, "MOVE_FORWARD", f"dy=+{s}")


@motion_bp.route("/backward", methods=["POST"])
def backward():
    # -Y moves from top row toward bottom row (stepper.FORWARD inside StageNavigator)
    s = _parse_steps()
    return start_move("y", -s, "MOVE_BACKWARD", f"dy=-{s}")


@motion_bp.route("/move_hold_end", methods=["POST"])
def move_hold_end():
    """Reported by the UI when an arrow is released after a hold (not for single taps)."""
    direction = request.values.get("direction", "")
    if direction not in MOVE_DIRECTIONS:
        return "Unknown direction", 400
    try:
        seconds = float(request.values.get("seconds", 0))
        bursts  = int(request.values.get("bursts", 0))
    except ValueError:
        return "Bad number", 400
    pos = get_navigator().pos
    log_event(
        f"MOVE_{direction.upper()}_HELD     {bursts} bursts ({seconds:.1f}s) -> "
        f"(X={pos['x']:+d}, Y={pos['y']:+d}, Z={pos['z']:+d})"
    )
    return "OK"


@motion_bp.route("/stop", methods=["POST"])
def stop():
    for cancel in jog_cancels.values():
        cancel.set()
    if cancel_goto() is not None:
        return "OK"
    release_all()
    pos = get_navigator().pos
    log_event(f"STOP_STEPPERS        Coils released @ (X={pos['x']:+d}, Y={pos['y']:+d}, Z={pos['z']:+d})")
    return "OK"


# ── Stage Navigation & Circular Scan UI Endpoints ─────────────
@motion_bp.route("/nav/state", methods=["GET"])
def nav_state():
    """Return current StageNavigator state (position, bookmarks, soft_limits, geometry)."""
    return jsonify(get_navigator().get_public_state())


@motion_bp.route("/nav/scan_plan", methods=["GET"])
def nav_scan_plan():
    """Return the deterministic 6-well circular scan plan within current soft limits."""
    nav = get_navigator()
    plan = nav.plan_multi_well_circular_scan()
    return jsonify({
        "wells": plan["wells"],
        "total_tiles": plan["total_tiles"],
        "geometry": dict(nav.geometry),
        "soft_limits": dict(nav.soft_limits),
    })


@motion_bp.route("/nav/zero", methods=["POST"])
def nav_zero():
    """Set current XY position as (0, 0) (`bottom_left` landmark) and clear uncertainty."""
    nav = get_navigator()
    pos = nav.set_origin()
    log_event(f"NAV_ZERO             Origin set -> (X={pos['x']:+d}, Y={pos['y']:+d}, Z={pos['z']:+d})")
    return jsonify(nav.get_public_state())


@motion_bp.route("/nav/reset_to", methods=["POST"])
def nav_reset_to():
    """Override software (X, Y) coordinates to a bookmark without moving the motors."""
    data = request.get_json(silent=True) or request.form or request.values
    name = (data.get("name") or "").strip()
    nav = get_navigator()
    if name not in nav.bookmarks:
        return jsonify({"error": f"Unknown bookmark '{name}'"}), 400
    try:
        pos = nav.force_sync_to_bookmark(name)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    log_event(
        f"NAV_SYNC             Synced to {name} -> (X={pos['x']:+d}, Y={pos['y']:+d}) [no motion]"
    )
    return jsonify(nav.get_public_state())


@motion_bp.route("/nav/set_position", methods=["POST"])
def nav_set_position():
    """Override software (X, Y) coordinates to explicit values without moving the motors."""
    if get_scan_status()["running"]:
        log_event("NAV_SET_POS_REJECTED Scan in progress")
        return jsonify({"error": "Scan in progress"}), 409
    data = request.get_json(silent=True) or request.form or request.args
    try:
        tx = int(data["x"])
        ty = int(data["y"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Provide integer 'x' and 'y'"}), 400
    nav = get_navigator()
    try:
        pos = nav.set_current_position(tx, ty)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    log_event(
        f"NAV_SET_POS          Set current position -> (X={pos['x']:+d}, Y={pos['y']:+d}) [no motion]"
    )
    return jsonify(nav.get_public_state())


@motion_bp.route("/nav/mark", methods=["POST"])
def nav_mark():
    """Save or overwrite a bookmark with current (X, Y) or explicit coordinates."""
    data = request.get_json(silent=True) or request.form or request.values
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Bookmark name required"}), 400
    nav = get_navigator()
    x = int(data["x"]) if "x" in data and data["x"] not in (None, "") else None
    y = int(data["y"]) if "y" in data and data["y"] not in (None, "") else None
    coords = nav.set_bookmark(name, x=x, y=y)
    log_event(f"NAV_MARK             {name} = (X={coords[0]:+d}, Y={coords[1]:+d})")
    return jsonify(nav.get_public_state())


@motion_bp.route("/nav/config", methods=["POST"])
def nav_config():
    """Update soft limits and/or circular scan geometry."""
    data = request.get_json(silent=True) or request.form or request.values
    nav = get_navigator()
    try:
        if "movement_limits_enabled" in data:
            nav.set_movement_limits_enabled(data["movement_limits_enabled"])
        if all(k in data for k in ("min_x", "max_x", "min_y", "max_y")):
            nav.set_soft_limits(
                int(data["min_x"]),
                int(data["max_x"]),
                int(data["min_y"]),
                int(data["max_y"]),
            )
            lims = nav.soft_limits
            log_event(
                f"NAV_LIMITS           X=[{lims['min_x']}, {lims['max_x']}] Y=[{lims['min_y']}, {lims['max_y']}]"
            )
        if all(k in data for k in ("well_radius_steps", "step_x", "step_y")):
            settle = float(data["move_settle_sec"]) if "move_settle_sec" in data else None
            nav.set_geometry(
                int(data["well_radius_steps"]),
                int(data["step_x"]),
                int(data["step_y"]),
                move_settle_sec=settle,
            )
            g = nav.geometry
            log_event(
                f"NAV_GEOMETRY         R={g['well_radius_steps']}, step=({g['step_x']}, {g['step_y']})"
            )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(nav.get_public_state())


@motion_bp.route("/nav/stop", methods=["POST"])
def nav_stop():
    finished = cancel_goto()
    if finished is None:
        return jsonify(status="idle")
    return jsonify(status="stopped" if finished.wait(timeout=2) else "stopping")


@motion_bp.post("/nav/home_xy")
def nav_home_xy():
    from scripts.home_axis import home_xy

    global active_goto
    cancel, finished = threading.Event(), threading.Event()
    with ExitStack() as held:
        if not reserve_autofocus():
            return jsonify(error="Scan or autofocus in progress."), 409
        held.callback(autofocus_lock.release)
        for lock in axis_locks.values():
            if not lock.acquire(blocking=False):
                return jsonify(error="Stage is busy."), 409
            held.callback(lock.release)
        with nav_move_lock:
            if active_goto is not None:
                return jsonify(error="Stage is moving."), 409
            active_goto = (cancel, finished)
        try:
            home_xy(get_navigator(), cancel)
            return jsonify(status="homed")
        except (RuntimeError, OSError, ValueError) as exc:
            return jsonify(error=str(exc)), 409
        finally:
            with nav_move_lock:
                active_goto = None
                finished.set()


@motion_bp.route("/nav/goto", methods=["POST"])
def nav_goto():
    """Move stage to a named bookmark or explicit (x, y) coordinates in a background thread."""
    if get_scan_status()["running"]:
        log_event("NAV_GOTO_REJECTED    Scan in progress")
        return jsonify({"error": "Scan in progress"}), 409

    data = request.get_json(silent=True) or request.form or request.values
    nav = get_navigator()
    name = (data.get("name") or "").strip()

    if name:
        if name not in nav.bookmarks:
            return jsonify({"error": f"Unknown bookmark '{name}'"}), 400
        tx, ty = nav.bookmarks[name]
        label = name
    else:
        try:
            tx = int(data["x"])
            ty = int(data["y"])
            label = f"({tx}, {ty})"
        except (KeyError, ValueError, TypeError):
            return jsonify({"error": "Provide bookmark 'name' or integer 'x' and 'y'"}), 400

    global active_goto
    cancel = threading.Event()
    finished = threading.Event()
    with nav_move_lock:
        if active_goto is not None:
            return jsonify({"error": "Stage is already moving"}), 409
        active_goto = (cancel, finished)

    def run_goto():
        global active_goto
        t0 = time.perf_counter()
        try:
            pos = nav.move_to(tx, ty, cancel=cancel)
            event = "NAV_GOTO_STOPPED" if cancel.is_set() else "NAV_GOTO"
            elapsed_us = int((time.perf_counter() - t0) * 1_000_000)
            log_event(
                f"{event:<21}{label} -> (X={pos['x']:+d}, Y={pos['y']:+d})",
                latency_us=elapsed_us,
            )
        except StageLimitError:
            return
        finally:
            with nav_move_lock:
                finished.set()
                active_goto = None

    try:
        threading.Thread(target=run_goto, daemon=True).start()
    except RuntimeError:
        with nav_move_lock:
            finished.set()
            active_goto = None
        raise
    return jsonify({"status": "moving", "target": [tx, ty], "label": label})


@motion_bp.route("/scan/stop", methods=["POST"])
def stop_scan():
    status = request_scan_stop()
    return jsonify(status)


@motion_bp.route("/nav/verify_landmark", methods=["POST"])
def nav_verify_landmark():
    """Log operator visual verification of the (0, 0) landmark after a scan."""
    data = request.get_json(silent=True) or request.form or request.values
    centered = str(data.get("centered", "true")).lower() in ("true", "1", "yes")
    pos = get_navigator().pos
    if centered:
        log_event(f"SCAN_VERIFY_OK       Landmark (0, 0) verified centered @ (X={pos['x']:+d}, Y={pos['y']:+d})")
    else:
        log_event(f"SCAN_VERIFY_DRIFT    Drift flagged at (0, 0) — jog onto landmark and click Zero (0,0)")
    return jsonify({"ok": True, "centered": centered})


# ── DC Shaker Motor Controls ──────────────────────────────────
@motion_bp.route("/update_parameters_motor", methods=["POST"])
def update_parameters_motor():
    """Run or stop all 4 DC motor channels simultaneously."""
    try:
        speed    = float(request.values.get("motorspeed", 0))
        duration = float(request.values.get("spin_dur", 0))
        flow_dir = request.values.get("flow_dir", "OFF").upper()

        system_params["motor_speed"]    = speed
        system_params["spin_duration"]  = duration
        system_params["flow_direction"] = flow_dir

        if flow_dir == "OFF":
            threading.Thread(target=stop_all_motors, daemon=True).start()
        else:
            direction = "FORWARD" if flow_dir in ("UP", "RIGHT") else "BACKWARD"
            threading.Thread(
                target=set_all_motors,
                args=(speed, direction, duration),
                daemon=True,
            ).start()

        log_event(f"DC_ALL_{flow_dir:<13} speed={speed} dur={duration}s")
        print(f"[MOTOR ALL] speed={speed} dir={flow_dir} dur={duration}s")
    except Exception as e:
        print(f"[MOTOR ALL] Error: {e}")
    return "OK"


@motion_bp.route("/dc_motor", methods=["POST"])
def dc_motor():
    """Control a single DC motor channel (1–4)."""
    try:
        ch        = int(request.values.get("ch", 1))
        speed     = float(request.values.get("speed", 0))
        direction = request.values.get("direction", "FORWARD").upper()
        duration  = float(request.values.get("duration", 0))

        threading.Thread(
            target=set_motor,
            args=(ch, speed, direction, duration),
            daemon=True,
        ).start()

        log_event(f"DC_CH{ch}_{direction:<13} speed={speed} dur={duration}s")
        print(f"[DC CH{ch}] speed={speed} dir={direction} dur={duration}s")
    except Exception as e:
        print(f"[DC MOTOR] Error: {e}")
        return str(e), 400
    return "OK"


@motion_bp.route("/dc_motor_stop", methods=["POST"])
def dc_motor_stop():
    """Immediately stop a single DC motor channel or all channels."""
    ch = request.values.get("ch")
    log_event(f"DC_CH{ch}_STOP" if ch else "DC_ALL_STOP")
    if ch:
        threading.Thread(target=stop_motor_single, args=(int(ch),), daemon=True).start()
    else:
        threading.Thread(target=stop_all_motors, daemon=True).start()
    return "OK"


@motion_bp.route("/dc_motor_states")
def dc_motor_states():
    """Return live per-channel DC motor throttle values."""
    return get_motor_states()


# ── Camera Zoom / Focus / Autofocus ───────────────────────────
@motion_bp.route("/update_parameters_zoom_focus", methods=["POST"])
def update_zoom_focus():
    system_params["zoom"]  = request.values.get("zoom", 0)
    system_params["focus"] = request.values.get("focus", 0)
    log_event(f"ZOOM_FOCUS           zoom={system_params['zoom']} focus={system_params['focus']}")
    print("ZOOM/FOCUS ->", system_params["zoom"], system_params["focus"])
    return "OK"


@motion_bp.route("/nav/focus/<action>", methods=["POST"])
def stage_focus(action):
    if action not in ("set", "save", "return", "save-height", "return-height"):
        return jsonify(error="Unknown focus action."), 404
    if not reserve_autofocus():
        return jsonify(error="Wait until the scan or autofocus finishes."), 409
    lock = axis_locks["z"]
    if not lock.acquire(blocking=False):
        autofocus_lock.release()
        return jsonify(error="Z axis is moving. Try again after it stops."), 409
    try:
        nav = get_navigator()
        if action == "save-height":
            nav.save_height()
        elif action == "return-height":
            nav.return_to_saved_height()
        elif action == "set":
            nav.set_focus_zero()
        elif action == "save":
            nav.save_current_focus()
        else:
            nav.return_to_focus()
        return jsonify(nav.get_public_state())
    except ValueError as exc:
        return jsonify(error=str(exc)), 409
    finally:
        lock.release()
        autofocus_lock.release()


@motion_bp.post("/nav/focus/auto")
def measure_focus():
    with ExitStack() as held:
        if not reserve_autofocus():
            return jsonify(error="Wait until the current scan or autofocus finishes."), 409
        held.callback(autofocus_lock.release)
        for lock in (nav_move_lock, *axis_locks.values()):
            if not lock.acquire(blocking=False):
                return jsonify(error="Stage is busy. Try again after it stops."), 409
            held.callback(lock.release)
        if active_goto is not None:
            return jsonify(error="Wait until stage motion finishes."), 409
        nav = get_navigator()
        try:
            nav.autofocus(capture_fresh_bgr_frame)
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 503
        return jsonify(nav.get_public_state())


@motion_bp.route("/autofocus", methods=["POST"])
@motion_bp.route("/autofocus_camera_from_html", methods=["POST"])
def autofocus():
    log_event("AUTOFOCUS_REQUEST")
    print("AUTOFOCUS REQUEST")
    return "OK"
