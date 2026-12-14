"""
routes/main_routes.py
────────────────────────────────────────────────────────────────
Core UI routes: dashboard HTML, live MJPEG stream, LED toggle,
hardware connectivity status, and system parameter synchronization.
────────────────────────────────────────────────────────────────
"""

import threading

from flask import Blueprint, Response, jsonify, render_template
from config import MAX_VIDEO_VIEWERS
from hardware import get_disconnected_hardware
from hardware.camera import generate_mjpeg_frames, get_camera_status
from services.scanner import get_scan_status
from services.stage_navigator import get_navigator
from services.telemetry import emit_socket_event, get_recent_logs

main_bp = Blueprint("main", __name__)

# Each viewer holds a server thread and uplink bandwidth for as long as the stream is open.
video_slots = threading.BoundedSemaphore(MAX_VIDEO_VIEWERS)

# Shared UI system parameters
system_params = {
    "zoom":           0,
    "focus":          0,
    "motor_speed":    0,
    "flow_direction": "OFF",
    "spin_duration":  0,
}


@main_bp.route("/")
def index():
    """Render the microscopy control dashboard."""
    return render_template("main.html")


# Shown on /developers, in this order. A link with an empty URL is not shown.
DEVELOPERS = (
    {"name": "Ricki Rui Chen", "email": "ruc018@ucsd.edu",
     "links": (("LinkedIn", "https://www.linkedin.com/in/rui-ricki-chen08052006/"),
               ("Google Scholar", "https://scholar.google.com/citations?user=Fqomg7gAAAAJ&hl=en"))},
    {"name": "Eric Gan",       "email": "ergan@ucsd.edu"},
    {"name": "Nicolas Toon",   "email": "nitoon@ucsd.edu"},
    {"name": "Amy Zhao",       "email": "amz004@ucsd.edu"},
)


@main_bp.route("/developers")
def developers():
    """Render the page listing the project's developers."""
    return render_template("developers.html", developers=DEVELOPERS)


@main_bp.route("/video")
def video():
    """Live multipart MJPEG stream from the microscope camera."""
    if not video_slots.acquire(blocking=False):
        return "Too many viewers. Try again shortly.", 503
    resp = Response(
        generate_mjpeg_frames(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )
    # Not a generator `finally`: that never runs if the client leaves before the first frame.
    resp.call_on_close(video_slots.release)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@main_bp.route("/hardware_status")
def hardware_status():
    """Return a JSON list of any disconnected hardware modules and live camera status."""
    return jsonify({
        "disconnected": get_disconnected_hardware(),
        "camera": get_camera_status(),
    })


@main_bp.route("/recent_logs")
def recent_logs():
    """Return the most recent action log entries for UI hydration."""
    return jsonify({"logs": get_recent_logs(50)})


@main_bp.route("/system_parameters")
@main_bp.route("/get_system_parameters_from_html")
def get_system_parameters():
    """Push current system parameters, scan status, stage navigation, and hardware status over Socket.IO."""
    emit_socket_event("system_parameters", {"data": system_params})
    emit_socket_event("system_parameters_to_html", {"data": {"data": system_params}})
    emit_socket_event("scan_status", get_scan_status())
    emit_socket_event("nav_state", get_navigator().get_public_state())
    emit_socket_event(
        "hardware_status",
        {
            "disconnected": get_disconnected_hardware(),
            "camera": get_camera_status(),
        },
    )
    return "OK"
