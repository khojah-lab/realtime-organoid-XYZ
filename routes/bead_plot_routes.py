from datetime import date

from flask import Blueprint, jsonify, request

from services.bead_plot import measure_well, planned_tiles, scan_groups

bead_plot_bp = Blueprint("bead_plot", __name__)


@bead_plot_bp.get("/api/bead-plot/dates")
def dates():
    days, _ = scan_groups()
    return jsonify(days)


@bead_plot_bp.get("/api/bead-plot/day/<day>")
def day_data(day):
    try:
        selected = date.fromisoformat(day)
    except ValueError:
        return jsonify(error="Invalid date"), 400
    _, groups = scan_groups(selected)
    scan = request.args.get("scan")
    well = request.args.get("well")
    if scan is None and well is None:
        planned = planned_tiles(selected)
        return jsonify([dict(scan=sid, time=stamp, wells=list(wells), expected=planned.get(sid, {}))
                        for (sid, stamp), wells in groups.items()])
    for (sid, _), wells in groups.items():
        if sid == scan and well in wells:
            return jsonify(measure_well(list(wells[well].values())))
    return jsonify(error="Unknown scan or well"), 404
