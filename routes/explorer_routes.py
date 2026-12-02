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

import re
from flask import Blueprint, abort, jsonify, make_response, render_template, request, send_file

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
    manifest = idx.get_manifest(auto_build=True)
    resp = jsonify(manifest)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@explorer_bp.route("/api/explorer/rebuild", methods=["POST"])
def explorer_rebuild():
    """Rebuild the explorer index and any missing Tier 1 / Tier 2 mosaics."""
    payload = request.get_json(silent=True) or {}
    force = bool(payload.get("force", False))
    idx = get_explorer_index()
    manifest = idx.build(force=force)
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
    idx.get_manifest(auto_build=True)
    return _send_cached_image(idx.plate_mosaic_path(scan_id))


@explorer_bp.route("/api/explorer/well/<scan_id>/<well>")
def explorer_well_mosaic(scan_id: str, well: str):
    """Serve Tier 2 11x11 well mosaic / tile atlas for a scan timepoint."""
    _validate_scan_id(scan_id)
    _validate_well(well)
    idx = get_explorer_index()
    idx.get_manifest(auto_build=True)
    return _send_cached_image(idx.well_mosaic_path(scan_id, well))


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
    return _send_cached_image(path)
