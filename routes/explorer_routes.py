"""
routes/explorer_routes.py
────────────────────────────────────────────────────────────────
Flask blueprint for the Longitudinal Organoid Image Explorer:
  - GET  /explorer
  - GET  /api/explorer/manifest
  - POST /api/explorer/rebuild
  - GET  /api/explorer/plate/<scan_id>
  - GET  /api/explorer/well/<scan_id>/<well>
  - GET  /api/explorer/tile/<scan_id>/<well>/<x>/<y>
"""

from __future__ import annotations

from io import BytesIO
import os
import re
import tempfile
import zipfile
from flask import Blueprint, abort, after_this_request, jsonify, make_response, render_template, request, send_file

from services.explorer_index import PLATE_LAYOUT_WELLS, get_explorer_index

explorer_bp = Blueprint("explorer", __name__)

_SAFE_SCAN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _validate_scan_id(scan_id: str) -> str:
    if not _SAFE_SCAN_ID_RE.match(scan_id):
        abort(400, description="Invalid scan_id")
    return scan_id


def _validate_well(well: str) -> str:
    if well not in PLATE_LAYOUT_WELLS:
        abort(400, description="Invalid well")
    return well


def _send_cached_image(path):
    if path is None or not path.exists():
        abort(404)
    resp = make_response(send_file(path, mimetype="image/jpeg", conditional=True))
    resp.headers["Cache-Control"] = _IMMUTABLE_CACHE_CONTROL
    return resp


@explorer_bp.route("/explorer")
def explorer_page():
    """Render the Longitudinal Image Explorer interface."""
    return render_template("explorer.html")


@explorer_bp.route("/api/explorer/manifest")
def explorer_manifest():
    """Return the compact longitudinal manifest (geometry, scans, activity scores)."""
    idx = get_explorer_index()
    manifest = idx.build(check_changes=True)
    resp = jsonify(manifest)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@explorer_bp.route("/api/explorer/rebuild", methods=["POST"])
def explorer_rebuild():
    """Rebuild the explorer index and any missing Tier 1 / Tier 2 mosaics."""
    payload = request.get_json(silent=True) or {}
    force = bool(payload.get("force", False))
    idx = get_explorer_index()
    manifest = idx.build(force=force, refresh_sources=True)
    return jsonify({
        "status": "ok",
        "scan_count": manifest["scan_count"],
        "total_images": manifest["total_images"],
        "generated_at": manifest["generated_at"],
    })


@explorer_bp.route("/api/explorer/plate/<scan_id>")
def explorer_plate_mosaic(scan_id: str):
    """Serve Tier 1 6-well plate mosaic for a scan timepoint."""
    _validate_scan_id(scan_id)
    idx = get_explorer_index()
    return _send_cached_image(idx.mosaic(scan_id))


@explorer_bp.route("/api/explorer/well/<scan_id>/<well>")
def explorer_well_mosaic(scan_id: str, well: str):
    """Serve Tier 2 11x11 well mosaic / tile atlas for a scan timepoint."""
    _validate_scan_id(scan_id)
    _validate_well(well)
    idx = get_explorer_index()
    return _send_cached_image(idx.mosaic(scan_id, well))


@explorer_bp.route("/api/explorer/tile/<scan_id>/<well>/<x>/<y>")
def explorer_full_tile(scan_id: str, well: str, x: str, y: str):
    """Serve Tier 3 full-resolution raw tile JPEG on demand (supports negative coords)."""
    _validate_scan_id(scan_id)
    _validate_well(well)
    try:
        xi = int(x)
        yi = int(y)
    except ValueError:
        abort(400, description="Coordinates x and y must be integers")

    idx = get_explorer_index()
    path = idx.resolve_tile_path(scan_id, well, xi, yi)
    if path is not None and not path.exists():
        try:
            payload = idx.read_tile(path)
        except FileNotFoundError:
            abort(404)
        return send_file(BytesIO(payload), mimetype="image/jpeg")
    return _send_cached_image(path)


@explorer_bp.route("/api/explorer/download")
def explorer_download():
    """
    Download raw tiles or stitched mosaics for a date/time window.
    Query params:
      scope  = plate | well | coord
      format = tiles | stitched   (default: tiles)
      well   = bottom_left | ...  (required for well/coord)
      x, y   = int                (required for coord)
      from   = YYYY-MM-DD[THH:MM] (optional)
      to     = YYYY-MM-DD[THH:MM] (optional)
    """
    scope = (request.args.get("scope") or "plate").strip().lower()
    fmt = (request.args.get("format") or "tiles").strip().lower()
    if scope not in ("plate", "well", "coord"):
        return jsonify({"error": "Invalid scope"}), 400
    if fmt not in ("tiles", "stitched"):
        return jsonify({"error": "Invalid format"}), 400
    if fmt == "stitched" and scope == "coord":
        return jsonify({"error": "Stitched export is only supported for plate or well scope"}), 400

    well = None
    xi = yi = None
    if scope in ("well", "coord"):
        well = (request.args.get("well") or "").strip()
        if well not in PLATE_LAYOUT_WELLS:
            return jsonify({"error": "Invalid well"}), 400
    if scope == "coord":
        try:
            xi = int(request.args.get("x", ""))
            yi = int(request.args.get("y", ""))
        except ValueError:
            return jsonify({"error": "Coordinates x and y must be integers"}), 400

    dt_from = request.args.get("from", "").strip() or None
    dt_to = request.args.get("to", "").strip() or None

    idx = get_explorer_index()
    files = idx.collect_download_files(
        scope=scope,
        fmt=fmt,
        well=well,
        x=xi,
        y=yi,
        dt_from=dt_from,
        dt_to=dt_to,
    )
    if not files:
        return jsonify({"error": "No matching images in the selected time range."}), 404

    if len(files) == 1:
        disk_path, arc_name = files[0]
        return send_file(
            disk_path if disk_path.exists() else BytesIO(idx.read_tile(disk_path)),
            mimetype="image/jpeg",
            as_attachment=True,
            download_name=os.path.basename(arc_name),
        )

    fd, tmp_zip = tempfile.mkstemp(prefix="explorer_", suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            for disk_path, arc_name in files:
                if disk_path.exists():
                    zf.write(disk_path, arcname=arc_name)
                else:
                    zf.writestr(arc_name, idx.read_tile(disk_path))
    except Exception:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)
        raise

    @after_this_request
    def _cleanup_zip(response):
        try:
            if os.path.exists(tmp_zip):
                os.remove(tmp_zip)
        except OSError:
            pass
        return response

    tag = scope if scope == "plate" else (well if scope == "well" else f"{well}_{xi}_{yi}")
    dl_name = f"explorer_{tag}_{fmt}.zip"
    return send_file(tmp_zip, mimetype="application/zip", as_attachment=True, download_name=dl_name)
