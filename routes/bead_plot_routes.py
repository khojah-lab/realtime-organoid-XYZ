from datetime import date

from flask import Blueprint, jsonify, request

from services.bead_plot import list_scan_dates, measure_well, planned_tiles, scan_groups, well_files

bead_plot_bp = Blueprint("bead_plot", __name__)


@bead_plot_bp.get("/api/bead-plot/dates")
def dates():
    return jsonify(list_scan_dates())


@bead_plot_bp.get("/api/bead-plot/day/<day>")
def day_data(day):
    try:
        selected = date.fromisoformat(day)
    except ValueError:
        return jsonify(error="Invalid date"), 400
    scan = request.args.get("scan")
    well = request.args.get("well")
    if scan is None and well is None:
        _, groups = scan_groups(selected)
        planned = planned_tiles(selected)
        return jsonify([dict(scan=sid, time=stamp, wells=list(wells), expected=planned.get(sid, {}))
                        for (sid, stamp), wells in groups.items()])
    if scan and well:
        files = well_files(selected, scan, well)
        if files is not None:
            return jsonify(measure_well(files))
    return jsonify(error="Unknown scan or well"), 404
