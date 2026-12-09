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
import io
import tempfile
import zipfile
import numpy as np
from flask import session, current_app
from services import manual_archive as archive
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

MANUAL_CAPTURE_NAME = re.compile(
    r"^manual_(?P<stamp>\d{8}_\d{6})_(?P<ms>\d{3})(?:_x(?P<x>-?\d+)_y(?P<y>-?\d+)_z(?P<z>-?\d+))?\.jpg$"
)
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
            if match["x"] is not None:
                pos = {"x": int(match["x"]), "y": int(match["y"]), "z": int(match["z"])}
            else:
                pos = None
        return {
            "name": name,
            "timestamp": info.get("timestamp") or dt.strftime("%Y-%m-%d %H:%M:%S"),
            "time_display": dt.strftime("%Y-%m-%d %H:%M:%S"),
            "bytes": int(stat_size),
            "label": info.get("label", ""),
            "position": pos,
            "well": None,
            "url": f"/manual_captures/image/{name}",
            "thumb_url": f"/manual_captures/image/{name}?thumb=1",
        }

    def _format_name(dt: datetime.datetime, pos: dict | None) -> str:
        ms = dt.microsecond // 1000
        base = f"manual_{dt.strftime(STAMP_FORMAT)}_{ms:03d}"
        if isinstance(pos, dict) and all(k in pos for k in ("x", "y", "z")):
            try:
                return f"{base}_x{int(pos['x'])}_y{int(pos['y'])}_z{int(pos['z'])}.jpg"
            except (TypeError, ValueError):
                pass
        return f"{base}.jpg"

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

        position = None
        try:
            nav = get_nav()
            if nav is not None:
                pub = nav.get_public_state() if hasattr(nav, "get_public_state") else None
                if isinstance(pub, dict) and isinstance(pub.get("current_position"), dict):
                    position = pub["current_position"]
                elif isinstance(getattr(nav, "pos", None), dict):
                    position = {
                        "x": int(nav.pos.get("x", 0)),
                        "y": int(nav.pos.get("y", 0)),
                        "z": int(nav.pos.get("z", 0)),
                    }
        except Exception:
            position = None

        jpeg_bytes = encoded.tobytes()
        now = datetime.datetime.now(LA_TZ)
        name = _format_name(now, position)
        target_path = root_dir / name

        # Guard against rare same-millisecond collision
        while target_path.exists():
            now += datetime.timedelta(milliseconds=1)
            name = _format_name(now, position)
            target_path = root_dir / name

        try:
            _atomic_write_bytes(target_path, jpeg_bytes)
        except OSError as exc:
            log_event(f"CAPTURE_MANUAL_ERROR Save failed: {exc}")
            return jsonify({"error": "Could not save captured image to disk."}), 500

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
        try:
            capture_info["backup"] = queue_photo(name, drive_settings())
        except Exception:
            current_app.logger.exception("Manual Drive enqueue failed")
            capture_info["backup"] = "Local only: Drive queue unavailable"
        label_suffix = f" ({label})" if label else ""
        log_event(f"CAPTURE_MANUAL       {name}{label_suffix}")
        emit_socket_event("manual_capture_taken", {"capture": capture_info})
        return jsonify({"capture": capture_info}), 201

    def signed_in():
        return bool(session.get("authed") and session.get("sid"))

    def drive_settings():
        from services import storage_manager as manager, drive_backup as drive
        with manager.connect() as db:
            mode = db.execute("SELECT mode FROM settings WHERE id=1").fetchone()[0]
            paused = db.execute("SELECT paused FROM workers WHERE provider='drive'").fetchone()[0]
        return (drive.DRIVE_FOLDER_ID if mode in ("drive", "both") else None, paused)

    def queue_photo(name, settings):
        destination, paused = settings
        if not destination:
            return "Local only: enable Drive or Both in Storage"
        job = dict(destination=destination)
        pending = root_dir / ".drive_pending" / (name + ".json")
        if not pending.exists():
            _atomic_write_bytes(pending, json.dumps(job).encode())
        return ("Drive paused, queued: " if paused else "Drive queued: ") + archive.day_of(name) + "/manual"

    @blueprint.post("/manual_captures/backup")
    def retry_backup():
        # The application's default POST policy requires login and control.
        if not signed_in():
            return jsonify(error="Log in first"), 401
        body = request.get_json(silent=True)
        names = body.get("names") if isinstance(body, dict) else None
        if not isinstance(names, list) or not 1 <= len(names) <= 500:
            return jsonify(error="Select 1–500 local photos"), 400
        if not all(isinstance(n, str) and archive.day_of(n) and
                   (root_dir / n).is_file() and not (root_dir / n).is_symlink() for n in names):
            return jsonify(error="Select local photos only"), 400
        settings = drive_settings()
        if not settings[0]:
            return jsonify(error="Choose Drive or Both in Storage first."), 409
        with meta_lock:
            for name in dict.fromkeys(names):
                queue_photo(name, settings)
        return jsonify(queued=len(set(names)), paused=bool(settings[1]))

    def local_names():
        if not root_dir.is_dir():
            return []
        return sorted((p.name for p in root_dir.glob("manual_*.jpg")
                       if p.is_file() and not p.is_symlink() and archive.day_of(p.name)), reverse=True)

    @blueprint.get("/manual_captures")
    def list_manual_captures():
        names = local_names()
        cloud, warning = {}, None
        day = request.args.get("date")
        if day is None:
            limit = request.args.get("limit", DEFAULT_LIST_LIMIT, type=int)
            names = names[:max(1, min(limit, MAX_LIST_LIMIT))]
        else:
            if day == "latest":
                day = archive.day_of(names[0]) if names else datetime.datetime.now(LA_TZ).date().isoformat()
            try:
                day = datetime.date.fromisoformat(day).isoformat()
            except ValueError:
                return jsonify(error="Invalid date"), 400
            names = [n for n in names if archive.day_of(n) == day]
            if request.args.get("drive") == "1":
                if not signed_in():
                    return jsonify(error="Sign in for Drive"), 401
                try:
                    cloud = archive.remote(day)
                except Exception:
                    current_app.logger.exception("Manual Drive lookup failed")
                    warning = "Drive unavailable. Showing local photos only."
        with meta_lock:
            meta = _read_metadata()
        captures = []
        for name in sorted(set(names).union(cloud), reverse=True):
            try:
                size = (root_dir / name).stat().st_size
                source = "Local"
            except OSError:
                if name not in cloud:
                    continue
                size = int(cloud[name]["size"])
                source = "Drive"
            item = _describe(name, size, meta.get(name))
            if source == "Drive":
                item["url"] += "?drive=1"
                item["thumb_url"] += "&drive=1"
            item["source"] = source
            if source == "Local":
                if (root_dir / ".drive_pending" / (name + ".json")).is_file():
                    item["backup"] = "Drive pending"
                elif (root_dir / ".drive_verified" / (name + ".json")).is_file():
                    item["backup"] = "Drive verified"
                elif name in cloud:
                    item["backup"] = "On Drive"
            captures.append(item)
        return jsonify(captures=captures, date=day, warning=warning)

    @blueprint.post("/manual_captures/zip")
    def manual_zip():
        if not signed_in():
            return jsonify(error="Sign in to download"), 401
        body = request.get_json(silent=True)
        names = body.get("names") if isinstance(body, dict) else None
        if not isinstance(names, list) or not 1 <= len(names) <= 500 or not all(
                isinstance(n, str) and archive.day_of(n) for n in names):
            return jsonify(error="Select 1–500 photos"), 400
        output = tempfile.SpooledTemporaryFile(max_size=4*1024*1024)
        try:
            with zipfile.ZipFile(output, "w") as z:
                for name in dict.fromkeys(names):
                    path = root_dir / name
                    data = path.read_bytes() if path.is_file() and not path.is_symlink() else archive.fetch(name)
                    if output.tell() + len(data) > 256*1024*1024:
                        raise OverflowError
                    z.writestr(name, data)
            output.seek(0)
            return send_file(output, mimetype="application/zip", as_attachment=True, download_name="manual.zip")
        except OverflowError:
            output.close()
            return jsonify(error="Over 256 MB. Select fewer photos."), 413
        except Exception:
            output.close()
            current_app.logger.exception("Manual ZIP unavailable")
            return jsonify(error="Could not retrieve all photos. Refresh and retry."), 502

    @blueprint.route("/manual_captures/image/<name>", methods=["GET"])
    def manual_capture_image(name: str):
        """Serve a manual capture JPEG (full, cached thumbnail, or download)."""
        if not archive.day_of(name):
            return jsonify({"error": "No such manual capture"}), 404

        path = root_dir / name
        if path.is_symlink():
            return jsonify(error="Invalid photo"), 404
        if not path.is_file() and signed_in() and request.args.get("drive") == "1":
            try:
                data = archive.fetch(name)
                if request.args.get("thumb") and not request.args.get("download"):
                    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                    height = max(1, int(frame.shape[0] * THUMBNAIL_WIDTH / frame.shape[1]))
                    data = cv2.imencode(".jpg", cv2.resize(frame, (THUMBNAIL_WIDTH, height)))[1].tobytes()
                return send_file(io.BytesIO(data), mimetype="image/jpeg", download_name=name,
                                 as_attachment=bool(request.args.get("download")))
            except FileNotFoundError:
                return jsonify(error="Photo missing"), 404
            except Exception:
                current_app.logger.exception("Manual Drive image unavailable")
                return jsonify(error="Drive image unavailable"), 502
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
