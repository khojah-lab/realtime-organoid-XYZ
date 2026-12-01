"""
routes/manual_capture_routes.py
────────────────────────────────────────────────────────────────
Routes for manually snapping individual microscope photos from the
live camera feed and browsing/downloading the most recent manual
captures stored locally under `IMAGE_DIR / "manual"`.
────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

import datetime
import json
import os
import re
import threading
import uuid
from pathlib import Path

import cv2
from flask import Blueprint, jsonify, request, send_file

from config import CAPTURE_JPEG_QUALITY, IMAGE_DIR, LA_TZ
from hardware.camera import capture_fresh_bgr_frame
from services.stage_navigator import get_navigator
from services.telemetry import emit_socket_event, log_event

MANUAL_CAPTURE_NAME = re.compile(r"^manual_(?P<stamp>\d{8}_\d{6})_(?P<ms>\d{3})\.jpg$")
STAMP_FORMAT = "%Y%m%d_%H%M%S"
THUMBNAIL_WIDTH = 320
DEFAULT_LIST_LIMIT = 24
MAX_LIST_LIMIT = 100
MAX_LABEL_LENGTH = 60


def _sanitize_label(raw) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = " ".join(raw.strip().split())
    return cleaned[:MAX_LABEL_LENGTH]


def create_manual_capture_blueprint(
    manual_dir: Path | str | None = None,
    *,
    frame_provider=None,
    navigator_provider=None,
) -> Blueprint:
    """
    Create the manual capture blueprint backed by `manual_dir`.
    Optional `frame_provider` and `navigator_provider` allow clean unit testing.
    """
    blueprint = Blueprint("manual_capture", __name__)
    root_dir = Path(manual_dir) if manual_dir is not None else (Path(IMAGE_DIR) / "manual")
    thumb_dir = root_dir / ".thumbnails"
    meta_path = root_dir / "metadata.json"
    meta_lock = threading.Lock()

    get_frame = frame_provider or capture_fresh_bgr_frame
    get_nav = navigator_provider or get_navigator

    def _read_metadata() -> dict[str, dict]:
        if not meta_path.is_file():
            return {}
        try:
            with meta_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_metadata(data: dict[str, dict]) -> None:
        root_dir.mkdir(parents=True, exist_ok=True)
        temp = meta_path.with_name(f"metadata.{uuid.uuid4().hex}.tmp")
        try:
            with temp.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, meta_path)
        finally:
            if temp.exists():
                temp.unlink()

    def _atomic_write_bytes(path: Path, payload: bytes) -> None:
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

    def _describe(name: str, stat_size: int, meta: dict | None) -> dict:
        match = MANUAL_CAPTURE_NAME.match(name)
        dt = datetime.datetime.strptime(match["stamp"], STAMP_FORMAT)
        info = meta if isinstance(meta, dict) else {}
        pos = info.get("position")
        if not isinstance(pos, dict):
            pos = None
        return {
            "name": name,
            "timestamp": info.get("timestamp") or dt.strftime("%Y-%m-%d %H:%M:%S"),
            "time_display": dt.strftime("%Y-%m-%d %H:%M:%S"),
            "bytes": int(stat_size),
            "label": info.get("label", ""),
            "position": pos,
            "url": f"/manual_captures/image/{name}",
            "thumb_url": f"/manual_captures/image/{name}?thumb=1",
        }

    @blueprint.route("/manual_capture", methods=["POST"])
    def manual_capture():
        """Capture a single fresh frame from the camera and save it to `manual_dir`."""
        body = request.get_json(silent=True) or {}
        label = _sanitize_label(body.get("label"))

        frame = get_frame()
        if frame is None:
            log_event("CAPTURE_MANUAL_ERROR Camera frame unavailable")
            return jsonify({"error": "Camera frame unavailable. Check camera connection."}), 503

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, CAPTURE_JPEG_QUALITY])
        if not ok:
            log_event("CAPTURE_MANUAL_ERROR JPEG encoding failed")
            return jsonify({"error": "Failed to encode captured image."}), 500

        jpeg_bytes = encoded.tobytes()
        now = datetime.datetime.now(LA_TZ)
        ms = now.microsecond // 1000
        name = f"manual_{now.strftime(STAMP_FORMAT)}_{ms:03d}.jpg"
        target_path = root_dir / name

        # Guard against rare same-millisecond collision
        while target_path.exists():
            now += datetime.timedelta(milliseconds=1)
            ms = now.microsecond // 1000
            name = f"manual_{now.strftime(STAMP_FORMAT)}_{ms:03d}.jpg"
            target_path = root_dir / name

        try:
            _atomic_write_bytes(target_path, jpeg_bytes)
        except OSError as exc:
            log_event(f"CAPTURE_MANUAL_ERROR Save failed: {exc}")
            return jsonify({"error": "Could not save captured image to disk."}), 500

        position = None
        try:
            nav = get_nav()
            if nav is not None and isinstance(getattr(nav, "pos", None), dict):
                position = {
                    "x": int(nav.pos.get("x", 0)),
                    "y": int(nav.pos.get("y", 0)),
                    "z": int(nav.pos.get("z", 0)),
                }
        except Exception:
            position = None

        entry_meta = {
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "label": label,
            "position": position,
        }
        with meta_lock:
            all_meta = _read_metadata()
            all_meta[name] = entry_meta
            try:
                _write_metadata(all_meta)
            except OSError:
                pass

        capture_info = _describe(name, len(jpeg_bytes), entry_meta)
        label_suffix = f" ({label})" if label else ""
        log_event(f"CAPTURE_MANUAL       {name}{label_suffix}")
        emit_socket_event("manual_capture_taken", {"capture": capture_info})
        return jsonify({"capture": capture_info}), 201

    @blueprint.route("/manual_captures", methods=["GET"])
    def list_manual_captures():
        """List the most recent manual captures, newest first."""
        try:
            limit = int(request.args.get("limit", DEFAULT_LIST_LIMIT))
        except (TypeError, ValueError):
            limit = DEFAULT_LIST_LIMIT
        limit = max(1, min(limit, MAX_LIST_LIMIT))

        if not root_dir.is_dir():
            return jsonify({"captures": []})

        with meta_lock:
            all_meta = _read_metadata()

        names = [
            entry.name
            for entry in root_dir.iterdir()
            if entry.is_file() and MANUAL_CAPTURE_NAME.match(entry.name)
        ]
        # Filenames encode YYYYMMDD_HHMMSS_mmm so reverse lexicographical order is newest first
        names.sort(reverse=True)

        captures = []
        for name in names[:limit]:
            path = root_dir / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            captures.append(_describe(name, size, all_meta.get(name)))

        return jsonify({"captures": captures})

    @blueprint.route("/manual_captures/image/<name>", methods=["GET"])
    def manual_capture_image(name: str):
        """Serve a manual capture JPEG (full, cached thumbnail, or download)."""
        if not MANUAL_CAPTURE_NAME.match(name):
            return jsonify({"error": "No such manual capture"}), 404

        path = root_dir / name
        if not path.is_file():
            return jsonify({"error": "No such manual capture"}), 404

        if request.args.get("download"):
            return send_file(
                path,
                mimetype="image/jpeg",
                as_attachment=True,
                download_name=name,
            )

        if request.args.get("thumb"):
            thumb_path = thumb_dir / name
            if not thumb_path.is_file():
                frame = cv2.imread(str(path), cv2.IMREAD_COLOR)
                if frame is None:
                    return jsonify({"error": "Unreadable image"}), 500
                height = max(1, int(frame.shape[0] * THUMBNAIL_WIDTH / frame.shape[1]))
                thumb_dir.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(thumb_path), cv2.resize(frame, (THUMBNAIL_WIDTH, height)))
            return send_file(thumb_path, mimetype="image/jpeg", max_age=3600)

        return send_file(path, mimetype="image/jpeg", max_age=3600)

    return blueprint


manual_capture_bp = create_manual_capture_blueprint()
