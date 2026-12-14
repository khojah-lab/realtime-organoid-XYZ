"""
access_control.py
────────────────────────────────────────────────────────────────
Access control for the public site:
  - anyone can view (live video, status, logs)
  - one shared password unlocks the captures browser and control
  - only one logged-in browser session at a time holds the control lock

Every route is default-deny: a route needs control unless it is listed
in VIEW_ENDPOINTS or LOGIN_ENDPOINTS below. Add new read-only routes there.
────────────────────────────────────────────────────────────────
"""

import enum
import hmac
import secrets
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from flask import Blueprint, Flask, jsonify, request, session
from flask_socketio import SocketIO

from config import (
    CONTROL_DISCONNECT_GRACE_SEC,
    CONTROL_IDLE_TIMEOUT_SEC,
    CONTROL_PASSWORD,
    PUBLIC_ORIGIN,
)
from services.telemetry import log_event

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Read-only routes anyone may GET.
VIEW_ENDPOINTS = frozenset({
    "static",
    "main.index",
    "main.developers",
    "main.video",
    "main.hardware_status",
    "main.recent_logs",
    "main.get_system_parameters",
    "analysis.scan_status_route",
    "analysis.scan_schedule",
    "motion.nav_state",
    "motion.nav_scan_plan",
    "motion.dc_motor_states",
    "access.state",
    # Stored images, reduced resolution only: listings and mosaics.
    "captures.dates",
    "captures.scans",
    "manual_capture.list_manual_captures",
    "drive_library.calendar",
    "drive_library.listing",
    "drive_library.photo",
    "explorer.explorer_manifest",
    "explorer.explorer_plate_mosaic",
    "explorer.explorer_well_mosaic",
})

# Serve the full-size image by default and a small thumbnail with ?thumb=...
# Anyone may fetch the thumbnail; the full image needs a login.
THUMBNAIL_OR_LOGIN_ENDPOINTS = frozenset({
    "captures.image",
    "manual_capture.manual_capture_image",
})

# Everything else under these is login-only: full-resolution tiles, downloads
# and zips, the analysis plot, the standalone explorer page, and storage details.
LOGIN_ENDPOINTS = frozenset({"drive_storage.status"})
LOGIN_BLUEPRINTS = frozenset({"captures", "explorer", "bead_plot"})

# POSTs that work without a login (to log in) or only need one (to take or release control).
ANONYMOUS_POST_ENDPOINTS = frozenset({"access.login", "access.logout", "drive_library.bundle"})
LOGIN_POST_ENDPOINTS = frozenset({"manual_capture.manual_zip", "access.acquire", "access.release"})


class Access(enum.Enum):
    PUBLIC  = "public"
    LOGIN   = "login"
    CONTROL = "control"


def required_access(endpoint: str | None, method: str, query=None) -> Access:
    """`query` is the request's query-string mapping (request.args)."""
    query = query or {}
    if endpoint is None:
        return Access.PUBLIC  # unmatched URL: let Flask answer 404/405
    if method in SAFE_METHODS:
        if endpoint in THUMBNAIL_OR_LOGIN_ENDPOINTS:
            # Same truthiness checks as the routes: ?download wins over ?thumb in the manual route
            wants_thumbnail = bool(query.get("thumb")) and not query.get("download")
            return Access.PUBLIC if wants_thumbnail else Access.LOGIN
        if endpoint in VIEW_ENDPOINTS:
            return Access.PUBLIC
        if endpoint in LOGIN_ENDPOINTS or endpoint.split(".")[0] in LOGIN_BLUEPRINTS:
            return Access.LOGIN
    else:
        if endpoint in ANONYMOUS_POST_ENDPOINTS:
            return Access.PUBLIC
        if endpoint in LOGIN_POST_ENDPOINTS:
            return Access.LOGIN
    return Access.CONTROL


class ControlLock:
    """Single holder of motor/camera control, identified by browser session id (not account)."""

    def __init__(self, idle_timeout: float, disconnect_grace: float, clock=time.monotonic):
        self._idle_timeout = idle_timeout
        self._disconnect_grace = disconnect_grace
        self._clock = clock
        self._mutex = threading.Lock()
        self._holder: str | None = None
        self._last_present = 0.0          # last control input, or last moment the holder's page closed
        self._sockets: dict[str, str] = {}  # socket id -> session id

    def _holder_has_socket(self) -> bool:
        return self._holder in self._sockets.values()

    def _expire_locked(self) -> bool:
        if self._holder is None:
            return False
        idle = self._clock() - self._last_present
        gone = not self._holder_has_socket() and idle > self._disconnect_grace
        if idle > self._idle_timeout or gone:
            self._holder = None
            return True
        return False

    def expire(self) -> bool:
        """Release a stale lock. Returns True if the lock changed."""
        with self._mutex:
            return self._expire_locked()

    def acquire(self, session_id: str) -> bool:
        with self._mutex:
            self._expire_locked()
            if self._holder not in (None, session_id):
                return False
            self._holder = session_id
            self._last_present = self._clock()
            return True

    def release(self, session_id: str) -> bool:
        with self._mutex:
            if self._holder != session_id:
                return False
            self._holder = None
            return True

    def touch(self, session_id: str) -> bool:
        """Refresh the idle timer. Returns True only if session_id holds the lock."""
        with self._mutex:
            self._expire_locked()
            if self._holder != session_id:
                return False
            self._last_present = self._clock()
            return True

    def socket_connected(self, socket_id: str, session_id: str) -> None:
        with self._mutex:
            self._sockets[socket_id] = session_id

    def socket_disconnected(self, socket_id: str) -> None:
        with self._mutex:
            session_id = self._sockets.pop(socket_id, None)
            if session_id == self._holder and not self._holder_has_socket():
                self._last_present = self._clock()

    def is_held(self) -> bool:
        with self._mutex:
            self._expire_locked()
            return self._holder is not None

    def is_holder(self, session_id: str | None) -> bool:
        with self._mutex:
            self._expire_locked()
            return session_id is not None and self._holder == session_id


class LoginThrottle:
    """Limits failed logins per client and overall.

    The client key comes from X-Forwarded-For, which a direct caller can spoof,
    so the overall limit is what actually bounds a brute-force attempt.
    """

    def __init__(self, client_limit=5, client_window=60.0, global_limit=30, global_window=600.0,
                 clock=time.monotonic):
        self._client_limit, self._client_window = client_limit, client_window
        self._global_limit, self._global_window = global_limit, global_window
        self._clock = clock
        self._mutex = threading.Lock()
        self._client_failures: dict[str, deque] = {}
        self._global_failures: deque = deque()

    @staticmethod
    def _trim(failures: deque, window: float, now: float) -> None:
        while failures and now - failures[0] > window:
            failures.popleft()

    def allowed(self, client: str) -> bool:
        with self._mutex:
            now = self._clock()
            self._trim(self._global_failures, self._global_window, now)
            client_failures = self._client_failures.setdefault(client, deque())
            self._trim(client_failures, self._client_window, now)
            return (len(client_failures) < self._client_limit
                    and len(self._global_failures) < self._global_limit)

    def record_failure(self, client: str) -> None:
        with self._mutex:
            now = self._clock()
            self._client_failures.setdefault(client, deque()).append(now)
            self._global_failures.append(now)


def _origin_allowed() -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return False
    return origin == PUBLIC_ORIGIN or urlsplit(origin).netloc == request.host


def _client_key() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or request.remote_addr or "unknown"


def register_access_control(
    app: Flask,
    socketio: SocketIO,
    *,
    password: str = CONTROL_PASSWORD,
    lock: ControlLock | None = None,
    throttle: LoginThrottle | None = None,
    start_reaper: bool = True,
) -> ControlLock:
    lock = lock or ControlLock(CONTROL_IDLE_TIMEOUT_SEC, CONTROL_DISCONNECT_GRACE_SEC)
    throttle = throttle or LoginThrottle()
    blueprint = Blueprint("access", __name__, url_prefix="/access")

    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=PUBLIC_ORIGIN.startswith("https://"),
    )

    def broadcast_state() -> None:
        socketio.emit("control_state", {"held": lock.is_held()}, namespace="/")

    def current_state() -> dict:
        session_id = session.get("sid")
        return {
            "authed": bool(session.get("authed") and session_id),
            "controlling": lock.is_holder(session_id),
            "held": lock.is_held(),
            "login_available": bool(password),
        }

    @app.before_request
    def enforce_access():
        access = required_access(request.endpoint, request.method, request.args)
        if request.method not in SAFE_METHODS and not _origin_allowed():
            return jsonify(error="Cross-origin request rejected"), 403
        if access is Access.PUBLIC:
            return None
        session_id = session.get("sid")
        if not (session.get("authed") and session_id):
            return jsonify(error="Log in required"), 401
        if access is Access.LOGIN:
            return None
        if request.method in SAFE_METHODS:
            return jsonify(error="State-changing routes must not use GET"), 405
        if not lock.touch(session_id):
            error = "Another user is controlling the system" if lock.is_held() else "Take control first"
            return jsonify(error=error), 403
        return None

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if PUBLIC_ORIGIN.startswith("https://"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @blueprint.get("/state")
    def state():
        response = jsonify(current_state())
        response.headers["Cache-Control"] = "no-store"
        return response

    @blueprint.post("/login")
    def login():
        if not password:
            return jsonify(error="Control login is not configured on this server"), 503
        client = _client_key()
        if not throttle.allowed(client):
            return jsonify(error="Too many failed attempts. Try again later."), 429
        body = request.get_json(silent=True)
        supplied = body.get("password") if isinstance(body, dict) else request.form.get("password")
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), password.encode()):
            throttle.record_failure(client)
            return jsonify(error="Wrong password"), 401
        session.clear()
        session["authed"] = True
        session["sid"] = secrets.token_hex(16)
        return jsonify(current_state())

    @blueprint.post("/logout")
    def logout():
        if lock.release(session.get("sid") or ""):
            log_event("CONTROL_RELEASED  logged out")
            broadcast_state()
        session.clear()
        return jsonify(authed=False, controlling=False, held=lock.is_held(), login_available=bool(password))

    @blueprint.post("/acquire")
    def acquire():
        if not lock.acquire(session["sid"]):
            return jsonify(error="Another user is controlling the system"), 409
        log_event("CONTROL_ACQUIRED")
        broadcast_state()
        return jsonify(current_state())

    @blueprint.post("/release")
    def release():
        if lock.release(session["sid"]):
            log_event("CONTROL_RELEASED")
            broadcast_state()
        return jsonify(current_state())

    app.register_blueprint(blueprint)

    @socketio.on("connect")
    def on_connect():
        session_id = session.get("sid")
        if session_id:
            lock.socket_connected(request.sid, session_id)

    @socketio.on("disconnect")
    def on_disconnect():
        lock.socket_disconnected(request.sid)

    if start_reaper:
        def reap_stale_lock():
            while True:
                time.sleep(2)
                if lock.expire():
                    log_event("CONTROL_RELEASED  idle or disconnected")
                    broadcast_state()

        threading.Thread(target=reap_stale_lock, daemon=True, name="ControlLockReaper").start()

    return lock
