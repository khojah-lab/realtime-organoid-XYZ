"""
services/stage_navigator.py
────────────────────────────────────────────────────────────────
Persistent XYZ stage coordinate tracker, soft-limit clamping,
dual coordinate reset (origin zeroing + bookmark force-sync),
and circular boustrophedon (snake) trajectory generator.

Coordinate Convention (matching physical 6-well plate layout):
  Origin (0, 0) : Center of `bottom_left` well (landmark)
  +X (Right)    : stepper.FORWARD  (bottom_left -> bottom_center -> bottom_right)
  -X (Left)     : stepper.BACKWARD (bottom_right -> bottom_left)
  +Y (Up/Top)   : stepper.BACKWARD (bottom row -> top row)
  -Y (Down/Bot) : stepper.FORWARD  (top row -> bottom row)
  +Z (Up)       : stepper.BACKWARD
  -Z (Down)     : stepper.FORWARD
────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

import datetime
import json
import math
import os
import signal
import threading
import time
from pathlib import Path

from config import BASE_DIR, STEP_DELAY
from hardware.gpio_control import StageLimitError, check_negative_limit
from hardware import stepper_motors
from services.telemetry import emit_socket_event, log_event

DEFAULT_STATE_PATH = BASE_DIR / "state" / "stage_position.json"
LIVE_POSITION_EMIT_INTERVAL_SEC = 0.2
WELL_SHORT_IDS: dict[str, str] = {
    "bottom_left": "bl",
    "bottom_middle": "bm",
    "bottom_right": "br",
    "top_left": "tl",
    "top_middle": "tm",
    "top_right": "tr",
}
DEFAULT_WELL_SCAN_ORDER: tuple[str, ...] = (
    "bottom_left",
    "bottom_middle",
    "bottom_right",
    "top_right",
    "top_middle",
    "top_left",
)
# Fixed column-snake orientation per well (x_dir, first_col_start_end)
# Bottom row sweeps left->right; top row sweeps right->left to minimize inter-well travel.
DEFAULT_WELL_SNAKE_CONFIG: dict[str, tuple[str, str]] = {
    "bottom_left": ("right", "bottom"),
    "bottom_middle": ("right", "bottom"),
    "bottom_right": ("right", "top"),
    "top_right": ("left", "bottom"),
    "top_middle": ("left", "bottom"),
    "top_left": ("left", "bottom"),
}
_navigator_instance: "StageNavigator | None" = None
from services.plate_calibration import (
    FRAME, EDGE_SURVEY_REVISION, WELL_ELLIPSES, SURVEY_FOV,
    well_axes, well_col_offset, well_col_step, well_radii, well_row_offset, well_row_step, well_row_tilt, tile_intersects_well,
    own_grid,
)

HOME_TRAVEL_MAX = {"x": 10450, "y": 6700}
# X/Y 0 is where the limit switch releases, and the motors drift by tens of
# steps, so tiles closer than this to the lower limits are left out (shown as
# clipped in Explorer). A BM tile at Y=19 pressed the Y- switch on 2026-12-12
# and stopped a 6-well scan after BL; BL's Y=47 row scanned fine.
LIMIT_SWITCH_MARGIN = 40

_navigator_lock = threading.Lock()


def get_navigator() -> "StageNavigator":
    """Return the shared process-wide StageNavigator singleton."""
    global _navigator_instance
    if _navigator_instance is None:
        with _navigator_lock:
            if _navigator_instance is None:
                _navigator_instance = StageNavigator()
    return _navigator_instance


class StageNavigator:
    """
    Manages stage coordinates with atomic persistence, crash recovery,
    soft-limit clamping, bookmark navigation, and circular well scanning.
    """

    def __init__(
        self,
        state_path: Path | str | None = None,
        step_delay: float = STEP_DELAY,
    ) -> None:
        self.state_path = Path(state_path) if state_path else DEFAULT_STATE_PATH
        self.step_delay = step_delay
        self._lock = threading.RLock()

        self._axis_locks = {axis: threading.Lock() for axis in HOME_TRAVEL_MAX}
        self.state: dict = {
            "coordinate_frame": FRAME,
            "lower_rim_survey": 1,
            "upper_rim_survey": EDGE_SURVEY_REVISION,
            "needs_home_xy": True,
            "updated_at": None,
            "focus_saved": False,
            "saved_height": None,
            "focus_z": 0,
            "focus_score": None,
            "in_motion": False,
            "position_uncertain": False,
            "current_position": {"x": 0, "y": 0, "z": 0},
            "home_offset": {"x": 0, "y": 0},
            "movement_limits_enabled": True,
            "soft_limits": {
                "min_x": 0,
                "max_x": HOME_TRAVEL_MAX["x"],
                "min_y": 0,
                "max_y": 6700,
            },
            "bookmarks": {well: list(model[0]) for well, model in WELL_ELLIPSES.items()},
            "geometry": {
                "well_radius_steps": 1665,
                "step_x": 187,
                "step_y": 178,
                "fov_width": SURVEY_FOV[0],
                "fov_height": SURVEY_FOV[1],
                "move_settle_sec": 0.5,
            },
        }
        self._load_state()

    # ── State Persistence & Crash Detection ───────────────────
    def _load_state(self) -> None:
        os.makedirs(self.state_path.parent, exist_ok=True)
        if not self.state_path.exists():
            self.save_state()
            return

        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict) or loaded.get("coordinate_frame") != FRAME:
                self.state["position_uncertain"] = True
                self.save_state()
                return
            if isinstance(loaded, dict):
                self.state["needs_home_xy"] = loaded.get("needs_home_xy", True)
                self.state["movement_limits_enabled"] = True
                for key in ("current_position", "home_offset", "soft_limits", "bookmarks", "geometry"):
                    if isinstance(loaded.get(key), dict):
                        self.state[key].update(loaded[key])
                if loaded.get("lower_rim_survey") != 1 or loaded.get("upper_rim_survey") != EDGE_SURVEY_REVISION:
                    # The plate-wide fit moves every well center.
                    self.bookmarks.update({w: list(model[0]) for w, model in WELL_ELLIPSES.items()})
                if self.soft_limits["max_x"] > HOME_TRAVEL_MAX["x"]:
                    self.soft_limits["max_x"] = HOME_TRAVEL_MAX["x"]
                    self.soft_limits["min_x"] = min(self.soft_limits["min_x"], HOME_TRAVEL_MAX["x"])
                self.state["in_motion"] = bool(loaded.get("in_motion", False))
                self.state["position_uncertain"] = bool(loaded.get("position_uncertain", False))
                self.state["focus_saved"] = loaded.get("focus_saved") is True
                height = loaded.get("saved_height")
                self.state["saved_height"] = height if type(height) is int else None
                self.state["focus_z"] = loaded.get("focus_z", 0)
                self.state["focus_score"] = loaded.get("focus_score")
                self.state["updated_at"] = loaded.get("updated_at")

            # Detect hard crash / power loss mid-move
            if self.state["in_motion"]:
                self.state["in_motion"] = False
                self.state["focus_saved"] = False
                self.state["position_uncertain"] = True
                self.save_state()
                pos = self.state["current_position"]
                print(
                    f"[NAV WARNING] Unclean shutdown detected during stage motion! "
                    f"Last recorded position (X={pos['x']}, Y={pos['y']}, Z={pos['z']}) is marked UNCERTAIN. "
                    f"Please visually align a landmark and run 'zero' or 'reset-to <bookmark>'."
                )
            elif loaded.get("upper_rim_survey") != EDGE_SURVEY_REVISION:
                self.save_state()
        except Exception as e:
            print(f"[NAV WARNING] Failed to read {self.state_path} ({e}); using defaults.")
            self.save_state()

    def get_public_state(self) -> dict:
        """Return a shallow serializable copy of the current stage state."""
        with self._lock:
            return {
                "needs_home_xy": self.state["needs_home_xy"],
                "well_axes": {w: well_axes(w, self.geometry["well_radius_steps"]) for w in WELL_ELLIPSES},
                "well_left_width_ratio": {w: m.left_width / m.horizontal[0]
                                          for w, m in WELL_ELLIPSES.items() if m.left_width},
                "well_col_steps": {w: well_col_step(w, self.geometry["well_radius_steps"], self.geometry["step_x"])
                                   for w in WELL_ELLIPSES},
                "well_row_steps": {w: well_row_step(w, self.geometry["well_radius_steps"], self.geometry["step_y"])
                                   for w in WELL_ELLIPSES},
                "well_radii": {w: well_radii(w, self.geometry["well_radius_steps"]) for w in self.bookmarks},
                "updated_at": self.state["updated_at"],
                "in_motion": self.state["in_motion"],
                "position_uncertain": self.state["position_uncertain"],
                "focus_saved": self.state["focus_saved"],
                "focus_z": self.state["focus_z"],
                "saved_height": self.state["saved_height"],
                "focus_score": self.state["focus_score"],
                "current_position": dict(self.state["current_position"]),
                "movement_limits_enabled": self.state["movement_limits_enabled"],
                "soft_limits": dict(self.state["soft_limits"]),
                "bookmarks": {k: list(v) for k, v in self.state["bookmarks"].items()},
                "geometry": dict(self.state["geometry"]),
            }

    def save_state(self) -> None:
        """Atomically persist stage state to disk via a temporary file and os.replace."""
        with self._lock:
            os.makedirs(self.state_path.parent, exist_ok=True)
            self.state["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
            tmp_path = self.state_path.with_suffix(".json.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.state_path)
            payload = self.get_public_state()
        emit_socket_event("nav_state", payload)

    # ── Properties & Configuration ────────────────────────────
    @property
    def pos(self) -> dict[str, int]:
        return self.state["current_position"]

    @property
    def soft_limits(self) -> dict[str, int]:
        return self.state["soft_limits"]

    @property
    def bookmarks(self) -> dict[str, list[int]]:
        return self.state["bookmarks"]

    @property
    def geometry(self) -> dict[str, int | float]:
        return self.state["geometry"]

    def set_movement_limits_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("movement_limits_enabled must be a boolean")
        if not enabled:
            raise ValueError("XY movement limits are always enabled")
        with self._lock:
            self.state["movement_limits_enabled"] = enabled
            self.save_state()

    def set_soft_limits(self, min_x: int, max_x: int, min_y: int, max_y: int) -> None:
        if min_x < 0 or min_y < 0 or max_x > HOME_TRAVEL_MAX["x"] or max_y > HOME_TRAVEL_MAX["y"]:
            raise ValueError("Scan limits must fit X 0–10450 and Y 0–6700")
        if min_x > max_x or min_y > max_y:
            raise ValueError("min limit cannot exceed max limit")
        self.state["soft_limits"] = {
            "min_x": int(min_x),
            "max_x": int(max_x),
            "min_y": int(min_y),
            "max_y": int(max_y),
        }
        self.save_state()

    def set_geometry(
        self,
        well_radius_steps: int,
        step_x: int,
        step_y: int,
        move_settle_sec: float | None = None,
    ) -> None:
        if well_radius_steps <= 0 or step_x <= 0 or step_y <= 0:
            raise ValueError("Radius and step sizes must be positive integers")
        self.state["geometry"]["well_radius_steps"] = int(well_radius_steps)
        self.state["geometry"]["step_x"] = int(step_x)
        self.state["geometry"]["step_y"] = int(step_y)
        if move_settle_sec is not None:
            self.state["geometry"]["move_settle_sec"] = float(move_settle_sec)
        self.save_state()

    # ── Dual Coordinate Reset & Bookmarking ───────────────────
    def set_focus_zero(self):
        with self._lock:
            if self.state["saved_height"] is not None:
                self.state["saved_height"] -= self.pos["z"]
            self.pos["z"] = 0
            self.state.update(focus_z=0, focus_score=None)
            self.state["focus_saved"] = True
            self.save_state()

    def save_height(self):
        with self._lock:
            if self.state["position_uncertain"]:
                raise ValueError("Confirm the stage position before saving a height.")
            self.state["saved_height"] = self.pos["z"]
            self.save_state()

    def return_to_saved_height(self):
        with self._lock:
            if self.state["saved_height"] is None:
                raise ValueError("Save a height first.")
            if self.state["position_uncertain"]:
                raise ValueError("Confirm the stage position before returning to the saved height.")
            self._step_axis("z", self.state["saved_height"] - self.pos["z"])

    def save_current_focus(self):
        with self._lock:
            if self.state["position_uncertain"]:
                raise ValueError("Confirm the stage position before saving a height.")
            self.state.update(focus_saved=True, focus_z=self.pos["z"], focus_score=None)
            self.save_state()

    def return_to_focus(self):
        if not self.state["focus_saved"]:
            raise ValueError("Set the current focus height first.")
        self._step_axis("z", self.state["focus_z"] - self.pos["z"])

    def autofocus(self, capture_frame):
        """Measure Laplacian variance at the calibration sweep's Z offsets."""
        import cv2

        if self.state["position_uncertain"]:
            raise ValueError("Confirm the stage position before autofocusing.")
        start = self.pos["z"]
        scores = {}
        for offset in range(-150, 151, 25):
            height = start + offset
            self._step_axis("z", height - self.pos["z"])
            time.sleep(max(0.1, self.geometry["move_settle_sec"]))
            try:
                frame = capture_frame(require_new=True)
                if frame is None or frame.size == 0:
                    raise RuntimeError("No fresh camera frame. Check the camera and retry.")
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                scores[height] = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            except Exception:
                self._step_axis("z", start - self.pos["z"])
                raise

        if max(scores.values()) == min(scores.values()):
            self._step_axis("z", start - self.pos["z"])
            raise ValueError("Sharpness was identical at every height. Check illumination and sample detail.")
        best = max(scores, key=lambda height: (scores[height], -abs(height - start)))
        self._step_axis("z", best - self.pos["z"])
        with self._lock:
            self.state.update(focus_saved=True, focus_z=best, focus_score=scores[best])
            self.save_state()

    def set_origin(self) -> dict[str, int]:
        """
        Reset current XY position as (0, 0) (`bottom_left` landmark)
        and clear any crash uncertainty flag.
        """
        with self._lock:
            self._relabel_xy(0, 0)
            self.state["in_motion"] = False
            self.state["position_uncertain"] = False
            self.save_state()
            return dict(self.pos)

    def set_bookmark(self, name: str, x: int | None = None, y: int | None = None) -> list[int]:
        """Record a named XY bookmark (defaults to current XY position)."""
        with self._lock:
            bx = int(self.pos["x"] if x is None else x)
            by = int(self.pos["y"] if y is None else y)
            self.state["bookmarks"][name] = [bx, by]
            self.save_state()
            return [bx, by]

    def force_sync_to_bookmark(self, name: str) -> dict[str, int]:
        """
        Fast coordinate override: sets software (X, Y) coordinates to `bookmarks[name]`
        WITHOUT moving the motors, and clears `position_uncertain`.
        """
        with self._lock:
            if name not in self.bookmarks:
                raise KeyError(f"Unknown bookmark '{name}'. Available: {list(self.bookmarks.keys())}")
            bx, by = self.bookmarks[name]
            self._relabel_xy(int(bx), int(by))
            self.state["in_motion"] = False
            self.state["position_uncertain"] = False
            self.save_state()
            return dict(self.pos)

    def set_current_position(self, x: int, y: int) -> dict[str, int]:
        """
        Software coordinate override: sets current (X, Y) coordinates to `(x, y)`
        WITHOUT moving the motors, and clears `position_uncertain`.
        """
        with self._lock:
            self._relabel_xy(int(x), int(y))
            self.state["in_motion"] = False
            self.state["position_uncertain"] = False
            self.save_state()
            return dict(self.pos)

    # ── Clamping & Safe Stepper Movement ──────────────────────
    def _relabel_xy(self, x: int, y: int) -> None:
        if not (0 <= x <= HOME_TRAVEL_MAX['x'] and 0 <= y <= HOME_TRAVEL_MAX['y']):
            raise ValueError('XY position must be within X 0–10450 and Y 0–6700')
        for axis, value in (("x", x), ("y", y)):
            self.state["home_offset"][axis] += self.pos[axis] - value
            self.pos[axis] = value

    def clamp_xy(self, target_x: int, target_y: int) -> tuple[int, int, bool]:
        """Clamp (target_x, target_y) to soft_limits. Returns (cx, cy, was_clamped)."""
        if not self.state["movement_limits_enabled"]:
            return int(target_x), int(target_y), False
        lims = self.soft_limits
        cx = max(lims["min_x"], min(lims["max_x"], int(target_x)))
        cy = max(lims["min_y"], min(lims["max_y"], int(target_y)))
        was_clamped = (cx != int(target_x)) or (cy != int(target_y))
        return cx, cy, was_clamped

    def _step_axis(self, axis: str, signed_steps: int, cancel: threading.Event | None = None) -> int:
        axis = axis.lower()
        if axis not in HOME_TRAVEL_MAX:
            return self._run_axis_steps(axis, signed_steps, cancel)
        with self._axis_locks[axis]:
            home_position = self.pos[axis] + self.state["home_offset"][axis]
            if signed_steps > 0:
                signed_steps = min(signed_steps, max(0, HOME_TRAVEL_MAX[axis] - max(home_position, self.pos[axis])))
            else:
                signed_steps = max(signed_steps, -max(0, min(home_position, self.pos[axis])))
            return self._run_axis_steps(axis, signed_steps, cancel)

    def _run_axis_steps(self, axis: str, signed_steps: int, cancel: threading.Event | None = None) -> int:
        """
        Step a single axis ('x', 'y', or 'z') by `signed_steps`, updating
        `current_position` after every step and flushing state in `finally`.
        """
        if signed_steps == 0 or (cancel and cancel.is_set()):
            return 0

        axis = axis.lower()
        steps = abs(int(signed_steps))
        sign = 1 if signed_steps > 0 else -1
        stepper = stepper_motors.stepper

        if axis == "x":
            # +X (right) = FORWARD, -X (left) = BACKWARD
            direction_str = "FORWARD" if sign > 0 else "BACKWARD"
            motors = [stepper_motors.x_motor] if stepper_motors.x_motor else []
        elif axis == "y":
            # +Y (bottom -> top) = BACKWARD, -Y (top -> bottom) = FORWARD
            direction_str = "BACKWARD" if sign > 0 else "FORWARD"
            motors = [stepper_motors.y_motor] if stepper_motors.y_motor else []
        elif axis == "z":
            # +Z (up) = BACKWARD, -Z (down) = FORWARD
            direction_str = "BACKWARD" if sign > 0 else "FORWARD"
            kit1 = stepper_motors.kit1
            motors = [kit1.stepper1, kit1.stepper2] if kit1 else []
        else:
            raise ValueError(f"Unknown axis: {axis}")

        with self._lock:
            self.state["in_motion"] = True
            self.save_state()

        completed = 0
        interrupted = False

        # Catch SIGTERM (e.g. `systemctl restart xyz`) on the main thread so
        # the finally block flushes the exact step reached before exit.
        prev_sigterm = None
        if threading.current_thread() is threading.main_thread():
            def _handle_sigterm(signum, frame):
                nonlocal interrupted
                interrupted = True
                raise KeyboardInterrupt("SIGTERM received during stage movement")

            prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

        try:
            if not motors or stepper is None:
                # Simulated / disconnected HAT mode
                self.pos[axis] += signed_steps
                completed = steps
                return signed_steps

            resolved_dir = stepper_motors.resolve_stepper_direction(direction_str)
            last_emit = time.monotonic()
            for _ in range(steps):
                if interrupted or (cancel and cancel.is_set()):
                    break
                if sign < 0 and axis in ("x", "y"):
                    check_negative_limit(axis)
                for m in motors:
                    m.onestep(direction=resolved_dir, style=stepper.SINGLE)
                completed += 1
                self.pos[axis] += sign
                now = time.monotonic()
                if now - last_emit >= LIVE_POSITION_EMIT_INTERVAL_SEC:
                    emit_socket_event("nav_state", self.get_public_state())
                    last_emit = now
                time.sleep(self.step_delay)
        except StageLimitError as exc:
            log_event(f"NAV_LIMIT {exc}")
            emit_socket_event("nav_limit", {"message": str(exc)})
            raise
        finally:
            for m in motors:
                try:
                    m.release()
                except Exception:
                    pass
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
            with self._lock:
                self.state["in_motion"] = False
                self.save_state()

        return completed * sign

    def move_to(
        self,
        target_x: int,
        target_y: int,
        target_z: int | None = None,
        *, cancel: threading.Event | None = None,
    ) -> dict[str, int]:
        """Move to (target_x, target_y[, target_z]) with soft-limit clamping on XY."""
        cx, cy, clamped = self.clamp_xy(target_x, target_y)
        if clamped:
            print(
                f"  [NAV CLAMP] Requested ({target_x}, {target_y}) clamped to "
                f"soft limits ({cx}, {cy})"
            )
            log_event(f"NAV_CLAMP            Target ({target_x}, {target_y}) clamped -> (X={cx:+d}, Y={cy:+d})")

        dx = cx - self.pos["x"]
        dy = cy - self.pos["y"]
        dz = (int(target_z) - self.pos["z"]) if target_z is not None else 0

        if dx != 0:
            self._step_axis("x", dx, cancel)
        if dy != 0:
            self._step_axis("y", dy, cancel)
        if dz != 0:
            self._step_axis("z", dz, cancel)

        return dict(self.pos)

    def jog_axis(self, axis: str, steps: int, cancel: threading.Event | None = None) -> dict[str, int]:
        """Move only the operator-selected axis, clamped to soft_limits on XY."""
        axis_key = axis.lower()
        req_steps = int(steps)
        clamped_steps = req_steps

        if self.state["movement_limits_enabled"] and axis_key in ("x", "y") and req_steps != 0:
            lims = self.soft_limits
            min_lim = lims[f"min_{axis_key}"]
            max_lim = lims[f"max_{axis_key}"]
            cur = self.pos[axis_key]
            target = cur + req_steps

            if req_steps > 0:
                if cur >= max_lim:
                    clamped_steps = 0
                else:
                    clamped_steps = min(max_lim, target) - cur
            else:
                if cur <= min_lim:
                    clamped_steps = 0
                else:
                    clamped_steps = max(min_lim, target) - cur

            if clamped_steps != req_steps:
                clamped_target = cur + clamped_steps
                print(
                    f"  [NAV CLAMP] Requested {axis_key.upper()} jog {req_steps:+d} from {cur} "
                    f"clamped to {clamped_steps:+d} (target {clamped_target}, limits [{min_lim}, {max_lim}])"
                )
                log_event(
                    f"NAV_CLAMP            Jog {axis_key.upper()}{req_steps:+d} from {cur:+d} clamped -> "
                    f"{axis_key.upper()}={clamped_target:+d}"
                )

        self._step_axis(axis_key, clamped_steps, cancel)
        return dict(self.pos)

    def move_by(self, dx: int = 0, dy: int = 0, dz: int = 0) -> dict[str, int]:
        """Relative move by (dx, dy, dz) steps, clamped to soft limits."""
        return self.move_to(
            self.pos["x"] + int(dx),
            self.pos["y"] + int(dy),
            self.pos["z"] + int(dz) if dz != 0 else None,
        )

    def goto_bookmark(self, name: str) -> dict[str, int]:
        """Move stage to a saved bookmark's XY coordinates."""
        if name not in self.bookmarks:
            raise KeyError(f"Unknown bookmark '{name}'. Available: {list(self.bookmarks.keys())}")
        bx, by = self.bookmarks[name]
        return self.move_to(bx, by)

    # ── Circular Boustrophedon (Snake) Grid Generator ─────────
    def generate_circular_grid(
        self,
        center_x: int,
        center_y: int,
        radius: int | None = None,
        step_x: int | None = None,
        step_y: int | None = None,
    ) -> list[dict[str, int]]:
        """
        Generate a bottom-to-top layer-by-layer boustrophedon (snake) grid of tiles
        strictly inside a circle of `radius` centered at `(center_x, center_y)`.

        Each returned item is:
          {"row": int, "col": int, "x": int, "y": int}
        Tiles outside `soft_limits` are automatically skipped.
        """
        r = int(radius if radius is not None else self.geometry["well_radius_steps"])
        sx = int(step_x if step_x is not None else self.geometry["step_x"])
        sy = int(step_y if step_y is not None else self.geometry["step_y"])

        if r <= 0 or sx <= 0 or sy <= 0:
            raise ValueError("radius, step_x, and step_y must be positive")

        lims = self.soft_limits
        tiles: list[dict[str, int]] = []

        # Symmetric rows from bottom (center_y - max_ky*sy) to top (center_y + max_ky*sy)
        # so (center_x, center_y) is always included as the central tile.
        well = next((w for w, xy in self.bookmarks.items() if tuple(xy) == (center_x, center_y)), "")
        surveyed = r == 1665 and sy == 178
        sy = well_row_step(well, r, sy)
        sx = well_col_step(well, r, sx)
        axes = well_axes(well, r)
        radii = well_radii(well, r)
        radius_y = max(radii[2:])
        # A grid set apart from the center may reach one row or column further.
        pad = 1 if own_grid(well, surveyed=surveyed) else 0
        max_ky = int(math.floor(radius_y / sy + 0.5)) + pad
        y_offsets = [well_row_offset(well, k, sy, center_y, surveyed=surveyed) for k in range(-max_ky, max_ky + 1)]
        tilt = well_row_tilt(well, surveyed=surveyed)

        for row_idx, dy in enumerate(y_offsets):
            y = center_y + dy
            if lims["min_y"] <= y < lims["min_y"] + LIMIT_SWITCH_MARGIN:
                # A bottom row that falls inside the limit-switch margin is
                # taken at the margin instead of being left out; no other row moves.
                y = lims["min_y"] + LIMIT_SWITCH_MARGIN
                dy = y - center_y
            if not (lims["min_y"] + LIMIT_SWITCH_MARGIN <= y <= lims["max_y"]):
                continue

            x_coords = []
            for k in range(-int(radii[0] / sx + 0.5) - pad, int(radii[1] / sx + 0.5) + 1 + pad):
                dx = well_col_offset(well, k, sx, center_x, surveyed=surveyed)
                x = center_x + dx
                if pad and lims["min_x"] <= x < lims["min_x"] + LIMIT_SWITCH_MARGIN:
                    # As for the bottom row: a left column inside the
                    # limit-switch margin is taken at the margin.
                    x = lims["min_x"] + LIMIT_SWITCH_MARGIN
                    dx = x - center_x
                # A tilted row changes its Y a little from column to column.
                rise = round(tilt * k)
                tile_y = min(y + rise, lims["max_y"]) if tilt else y
                if (lims["min_x"] + LIMIT_SWITCH_MARGIN <= x <= lims["max_x"]
                        and tile_y >= lims["min_y"] + LIMIT_SWITCH_MARGIN
                        and tile_intersects_well(dx, tile_y - center_y, radii, sx, sy, axes)):
                    x_coords.append((x, tile_y))

            # Snake / boustrophedon ordering: even rows left->right, odd rows right->left
            if row_idx % 2 == 1:
                x_coords.reverse()

            for col_idx, (x, tile_y) in enumerate(x_coords):
                tiles.append({
                    "row": row_idx,
                    "col": col_idx,
                    "x": int(x),
                    "y": int(tile_y),
                })

        return tiles

    @staticmethod
    def _order_column_snake(
        tiles: list[dict[str, int]],
        *,
        x_dir: str = "right",
        start_end: str = "bottom",
    ) -> list[dict[str, int]]:
        """Order a well's tiles column-by-column in a boustrophedon snake."""
        by_x: dict[int, list[dict[str, int]]] = {}
        for tile in tiles:
            by_x.setdefault(tile["x"], []).append(tile)

        xs = sorted(by_x.keys(), reverse=(x_dir == "left"))
        ordered: list[dict[str, int]] = []
        for col_idx, x in enumerate(xs):
            col = sorted(by_x[x], key=lambda t: t["y"])
            if (col_idx % 2 == 1) ^ (start_end == "top"):
                col.reverse()
            ordered.extend(col)
        return ordered

    def plan_multi_well_circular_scan(
        self,
        wells: list[str] | tuple[str, ...] | None = None,
        radius: int | None = None,
        step_x: int | None = None,
        step_y: int | None = None,
    ) -> dict:
        """
        Build a fixed, deterministic multi-well circular scan plan across `wells`
        (defaulting to `DEFAULT_WELL_SCAN_ORDER`: bl -> bm -> br -> tr -> tm -> tl)
        using column-by-column snakes (L->R on bottom row, R->L on top row) to
        minimize inter-well travel. Every run produces the exact same trajectory.
        """
        target_wells = list(wells) if wells is not None else list(DEFAULT_WELL_SCAN_ORDER)

        planned_wells: list[dict] = []
        total_tiles = 0
        for well_name in target_wells:
            if well_name not in self.bookmarks:
                raise KeyError(f"Unknown bookmark '{well_name}'")
            cx, cy = self.bookmarks[well_name]
            tiles = self.generate_circular_grid(
                center_x=cx,
                center_y=cy,
                radius=radius,
                step_x=step_x,
                step_y=step_y,
            )
            if not tiles:
                continue
            x_dir, start_end = DEFAULT_WELL_SNAKE_CONFIG.get(well_name, ("right", "bottom"))
            tiles = self._order_column_snake(tiles, x_dir=x_dir, start_end=start_end)
            total_tiles += len(tiles)
            planned_wells.append({
                "well": well_name,
                "short_id": WELL_SHORT_IDS.get(well_name, well_name),
                "center": (int(cx), int(cy)),
                "tiles": tiles,
            })

        return {
            "wells": planned_wells,
            "total_tiles": total_tiles,
        }
