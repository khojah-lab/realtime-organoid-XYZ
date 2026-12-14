"""Standalone single-axis homing on the Pi. Stop xyz.service before running this tool."""
import argparse
import json
import os
import sys
import time
from pathlib import Path


class HomingStopped(RuntimeError):
    """The user stopped Home XY; every step taken so far has been counted."""


def home_axis(pressed, step, seek_limit, release_limit, sleep=time.sleep, *, pin, release_origin=False):
    """Return (signed travel to the repeatable switch edge, final machine coordinate)."""
    travel = 0

    def move_until(direction, target, budget, delay, batch_size=1):
        nonlocal travel

        def at_target():
            if pressed() != target:
                return False
            sleep(0.03)
            return pressed() == target

        count = 0
        while count < budget:
            for _ in range(min(batch_size, budget - count)):
                if at_target():
                    return count
                step(direction)
                count += 1
                travel += direction
                sleep(delay)
        if at_target():
            return count
        action = "trigger" if target else "release"
        raise RuntimeError(f"GPIO{pin} did not {action} within {budget} steps")

    if release_origin:
        move_until(-1, True, seek_limit, 0.01, batch_size=10)
        move_until(1, False, release_limit, 0.03)
        return travel, 0

    if pressed():
        move_until(1, False, release_limit, 0.02)
    move_until(-1, True, seek_limit, 0.01)
    move_until(1, False, release_limit, 0.02)
    move_until(-1, True, release_limit, 0.03)
    edge = travel
    final_position = move_until(1, False, release_limit, 0.02)
    return edge, final_position


def motor_direction(axis, sign, stepper):
    if axis == "y":
        return stepper.FORWARD if sign < 0 else stepper.BACKWARD
    return stepper.FORWARD if sign > 0 else stepper.BACKWARD


def home_stage_axis(nav, axis, seek, release, check_stop, *, release_origin=False):
    from contextlib import ExitStack
    from config import LIMIT_SWITCH_LR, LIMIT_SWITCH_UD
    from hardware import gpio_control as pins, stepper_motors as motors
    from services.stage_navigator import LIVE_POSITION_EMIT_INTERVAL_SEC
    from services.telemetry import emit_socket_event

    last_emit = time.monotonic()
    label = axis.upper()
    pin = LIMIT_SWITCH_LR if axis == "x" else LIMIT_SWITCH_UD
    with ExitStack() as stack:
        motor = motors.x_motor if axis == "x" else motors.y_motor
        if not motor or pins.GPIO is None:
            raise RuntimeError(f"{label} motor and GPIO required")
        stack.callback(motor.release)
        def pressed():
            check_stop()
            value = pins.GPIO.input(pin)
            if value not in (0, 1):
                raise RuntimeError(f"Invalid GPIO{pin} reading")
            return value == 0

        def step(sign):
            check_stop()
            direction = motor_direction(axis, sign, motors.stepper)
            motor.onestep(direction=direction, style=motors.stepper.SINGLE)
            nav.pos[axis] += sign
            # Show the move on the map while homing, as ordinary moves do.
            nonlocal last_emit
            now = time.monotonic()
            if now - last_emit >= LIVE_POSITION_EMIT_INTERVAL_SEC:
                emit_socket_event("nav_state", nav.get_public_state())
                last_emit = now

        reference = nav.state_path.with_name(f"home_{axis}.json")
        reference.unlink(missing_ok=True)
        start = nav.pos[axis]
        nav.state["in_motion"] = True
        nav.save_state()
        try:
            edge, final_position = home_axis(pressed, step, seek, release, pin=pin, release_origin=release_origin)
        except HomingStopped:
            # A requested stop loses no steps: the counted position stands.
            raise
        except BaseException:
            nav.state["position_uncertain"] = True
            raise
        finally:
            nav.state["in_motion"] = False
            nav.save_state()
        record = {"gpio": pin, f"stage_{axis}_at_machine_zero": (0 if release_origin else start + edge),
                  f"machine_{axis}_after_release": final_position}
        temp = reference.with_suffix(".tmp")
        temp.write_text(json.dumps(record), encoding="utf8")
        temp.replace(reference)
        return final_position


def load_homing_travel(path):
    """Read the installed stage's measured motion envelope before moving either axis."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        limits = {}
        for axis in ("x", "y"):
            bounds = []
            for field in ("MAX_TO_SWITCH_STEPS", "MAX_OFF_SWITCH_STEPS"):
                key = f"XYZ_STAGE_{axis.upper()}_{field}"
                try:
                    value = int(os.environ[key])
                    if value <= 0:
                        raise ValueError
                except (KeyError, ValueError) as exc:
                    raise ValueError(f"Set {key} to a measured positive step count "
                                     f"or provide {path}.") from exc
                bounds.append(value)
            limits[axis] = tuple(bounds)
        return limits
    except (OSError, ValueError) as exc:
        raise ValueError(f"Home XY needs measured stage travel in {path}: {exc}") from exc
    limits = {}
    for axis in ("x", "y"):
        axis_data = data.get(axis) if isinstance(data, dict) else None
        if not isinstance(axis_data, dict):
            raise ValueError(f"Missing {axis.upper()} travel measurements in {path}")
        for field in ("max_to_switch_steps", "max_off_switch_steps"):
            value = axis_data.get(field)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{path}: {axis}.{field} must be a measured positive integer")
        limits[axis] = (axis_data["max_to_switch_steps"], axis_data["max_off_switch_steps"])
    return limits


def home_xy(nav, cancel, move=home_stage_axis):
    def check_stop():
        if cancel.is_set():
            raise HomingStopped("Home XY stopped.")

    with nav._lock:
        limits = load_homing_travel(nav.state_path.with_name("homing_travel.json"))
        was_uncertain = bool(nav.state.get("position_uncertain"))
        # Uncertain while homing, so a crash or power loss mid-way is noticed.
        nav.state["position_uncertain"] = True
        nav.save_state()
        try:
            for axis in ("x", "y"):
                check_stop()
                max_to_switch, max_off_switch = limits[axis]
                move(nav, axis, max_to_switch, max_off_switch, check_stop, release_origin=True)
                # This axis now rests on its switch's release point: that is 0,
                # whatever happens to the other axis.
                nav.pos[axis] = 0
                nav.state.setdefault("home_offset", {"x": 0, "y": 0})[axis] = 0
                nav.save_state()
            check_stop()
        except HomingStopped:
            # Stopped on request: steps were counted all the way, so the
            # position is as trustworthy as it was before homing began.
            nav.state["position_uncertain"] = was_uncertain
            nav.save_state()
            raise
        nav.state["needs_home_xy"] = False
        nav.state["home_offset"] = {"x": 0, "y": 0}
        nav.state["position_uncertain"] = False
        nav.save_state()


def main(axis):
    if axis not in ('x', 'y'):
        raise ValueError('Unknown homing axis')
    label = axis.upper()
    parser = argparse.ArgumentParser(description=f"Standalone {label} homing on the Pi. Stop xyz.service before running.")
    parser.add_argument("--max-seek-steps", type=int, required=True,
                        help="Measured safe negative travel budget from the starting position")
    parser.add_argument("--max-release-steps", type=int, required=True,
                        help="Measured safe positive travel budget for releasing the switch")
    args = parser.parse_args()
    if min(args.max_seek_steps, args.max_release_steps) < 1:
        parser.error("Both step limits must be positive")

    import fcntl
    import subprocess
    from contextlib import ExitStack

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from config import BASE_DIR
    with ExitStack() as stack:
        lock = stack.enter_context((BASE_DIR / ".home-x.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = subprocess.run(["systemctl", "show", "xyz.service", "-p", "ActiveState",
                                "--value"], check=True, capture_output=True, text=True)
        if state.stdout.strip() != "inactive":
            raise RuntimeError("Stop xyz.service and any other stage controller first")
        from hardware import gpio_control as pins
        from services.stage_navigator import StageNavigator
        nav = StageNavigator()
        pins.init_gpio()
        stack.callback(pins.cleanup_gpio)
        final_position = home_stage_axis(nav, axis, args.max_seek_steps, args.max_release_steps, lambda: None)
        print(f"{label} homed. Switch edge = machine {label} 0; released at machine {label} +{final_position}.")


def run(axis):
    try:
        main(axis)
    except (OSError, RuntimeError, KeyboardInterrupt) as exc:
        sys.exit(f"Home {axis.upper()} stopped: {exc}")
