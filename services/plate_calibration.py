"""Home-release XY frame. Well outlines come from a plate-wide fit of rim readings."""
import math
from typing import NamedTuple

import numpy as np


class WellEllipse(NamedTuple):
    center: tuple[int, int]
    horizontal: tuple[float, float]
    vertical: tuple[float, float]
    # Upper-row sides may have different widths about the measured diameter.
    left_width: float | None = None

BR_UPPER_EDGE_OFFSET = (-100, 1800)  # (8900, 2930) relative to BR (9000, 1130)

FRAME = "home-xy-10500x6700-v1"

# Distances from the supplied centers to the measured centerline endpoints.
# The top row inherits the corresponding column widths. The top-middle
# measurement supplies the upper-row heights.
COLUMN_RADII = {"left": (1520, 1520), "middle": (1730, 1600), "right": (1850, 1850)}
ROW_RADII = {"bottom": (1570, 1570), "top": (1580, 1620)}


PREVIOUS_CENTERS = {
    "bottom_left": (850, 1130), "bottom_middle": (4800, 1130), "bottom_right": (9000, 1130),
    "top_left": (850, 5080), "top_middle": (4800, 5080), "top_right": (9000, 5080),
}
# Camera centers when the rim first entered the indicated side of the image.
FIRST_UPPER_SURVEY = {
    "top_left": {"top": (1150, 6700), "bottom": (1200, 3478), "right": (2706, 5130)},
    "top_middle": {"top": (5280, 6670), "bottom": (5380, 3432),
                   "left": (3506, 5130), "right": (6846, 5050)},
    "top_right": {"top": (9210, 6632), "bottom": (9380, 3382), "left": (7596, 5050)},
}
UPPER_FIRST_VISIBLE = {
    "top_left": {"top": (1415, 6680), "right": (3021, 5119), "bottom": (1455, 3458)},
    "top_middle": {"top": (5223, 6671), "bottom": (5396, 3431),
                   "left": (3563, 5081), "right": (7029, 5051)},
    "top_right": {"top": (9269, 6616), "bottom": (9479, 3396), "left": (7679, 5041)},
}
UPPER_SURVEY_REVISION = 2
SURVEY_FOV = (220, 210)
# Only readings with the inner rim at the camera crosshair are contour points.
CENTERED_RIMS = {
    "bottom_left": {"right": (2960, 1130), "top": (1150, 2900)},
    "bottom_middle": {"left": (3380, 1120), "right": (7030, 1160), "top": (5150, 2890)},
    "bottom_right": {"left": (7430, 1100), "top": (9150, 2810)},
}


def _lower_ellipses():
    mid = CENTERED_RIMS["bottom_middle"]
    lx, ly = mid["left"]
    rx, ry = mid["right"]
    mx, my = (lx + rx) / 2, (ly + ry) / 2
    slope = (ry - ly) / (rx - lx)
    tilt = (mid["top"][0] - mx) / (mid["top"][1] - my)
    models = {}
    for name, points in CENTERED_RIMS.items():
        tx, ty = points["top"]
        if name == "bottom_middle":
            cx, cy = mx, my
        elif name == "bottom_left":
            # Intersect the BM side direction through BL-right with the BM
            # top direction through BL-top. The unseen left rim is inferred.
            rx, ry = points["right"]
            cx = (tx - tilt * (ty - ry + slope * rx)) / (1 - tilt * slope)
            cy = ry + slope * (cx - rx)
        else:
            # BR's far-right rim is estimated one measured FOV beyond travel.
            lx, ly = points["left"]
            cx = (lx + 10450 + 220) / 2
            cy = ly + slope * (cx - lx)
        cx, cy = round(cx), round(cy)
        if "right" in points:
            rx, ry = points["right"]
            u = (rx - cx, ry - cy)
        else:
            lx, ly = points["left"]
            u = (cx - lx, cy - ly)
        models[name] = WellEllipse((cx, cy), u, (tx - cx, ty - cy))
    return models


LOWER_ELLIPSES = _lower_ellipses()


def _first_upper_ellipse(well, readings):
    """Fit a sheared ellipse through the observed edges of the camera field."""
    half_x, half_y = (span / 2 for span in SURVEY_FOV)
    xt, yt = readings["top"]
    xb, yb = readings["bottom"]
    mid_x, mid_y = (xt + xb) / 2, (yt + yb) / 2
    half_span = (yt - yb) / 2 + half_y
    shear = (xt - xb) / (2 * half_span)

    # In these coordinates the two vertical readings become (0, +/-1).
    # The ellipse has equation x*x - 2*h*x = k*(1 - y*y), so two lateral
    # observations determine the horizontal center h and scale k.
    def lateral(point):
        x, y = point
        dy = y - mid_y
        return x - mid_x - shear * dy, 1 - (dy / half_span) ** 2

    if well == "top_right":
        right = (10450 + SURVEY_FOV[0], mid_y)  # previously estimated unseen rim
    else:
        x, y = readings["right"]
        right = (x + half_x, y)
    xr, wr = lateral(right)
    h = 0.0  # TL: infer the unseen left side by symmetry about the top/bottom pair.
    if "left" in readings:
        x, y = readings["left"]
        xl, wl = lateral((x - half_x, y))
        h = (xr*xr/wr - xl*xl/wl) / (2 * (xr/wr - xl/wl))
    k = (xr*xr - 2*h*xr) / wr
    horizontal = math.sqrt(k + h*h)
    vertical = half_span * horizontal / math.sqrt(k)
    return WellEllipse((round(mid_x + h), round(mid_y)), (horizontal, 0), (shear * vertical, vertical))


def _surveyed_upper_ellipse(readings):
    """Join the two side arcs on the measured top-to-bottom diameter."""
    xt, yt = readings["top"]
    xb, yb = readings["bottom"]
    mid_x, mid_y = (xt + xb) / 2, (yt + yb) / 2
    vx, vy = (xt - xb) / 2, (yt - yb + SURVEY_FOV[1]) / 2

    def side_width(side):
        x, y = readings[side]
        rim_x = x + (SURVEY_FOV[0] / 2 if side == "right" else -SURVEY_FOV[0] / 2)
        t = (y - mid_y) / vy
        # At this Y the tilted diameter lies at mid_x + vx*t.
        return abs(rim_x - mid_x - vx*t) / math.sqrt(1 - t*t)

    if "right" in readings:
        right = side_width("right")
    else:
        # TR's unseen X extremum is estimated one FOV beyond travel.
        extent = 10450 + SURVEY_FOV[0] - mid_x
        right = math.sqrt(extent*extent - vx*vx)
    left = side_width("left") if "left" in readings else right
    return WellEllipse((round(mid_x), round(mid_y)), (right, 0), (vx, vy), left)


UPPER_ELLIPSES = {well: _surveyed_upper_ellipse(points) for well, points in UPPER_FIRST_VISIBLE.items()}
# Contours of the scans taken before the plate-wide edge survey (explorer history).
FIRST_VISIBLE_ELLIPSES = {**LOWER_ELLIPSES, **UPPER_ELLIPSES}


# ── Plate-wide edge surveys ─────────────────────────────────────────────
# Camera centers at which the rim shows at that side of the photo. Only the
# coordinate across the rim is precise (y for top/bottom, x for left/right);
# the rim is almost flat at its extreme, so the other coordinate is a rough guide.
class EdgeSurvey(NamedTuple):
    readings: dict
    # Share of the photo that lies beyond the rim at every reading:
    # 0 for a sliver of rim at the frame edge, 0.2 for one fifth of the photo.
    edge_fraction: float
    # (well, side) readings left out of the fit.
    suspect: frozenset = frozenset()
    # Photos of a well's left rim taken away from its extreme: well ->
    # (camera center, rim points in the photo as fractions of the frame from
    # its lower-left corner). They widen the left half of that well only.
    left_sightings: dict = {}
    # A later re-check of a few rims, as (readings, edge_fraction) or
    # (readings, edge_fraction, counter_error). The plate is rigid, so the
    # whole fit is slid by the mean offset these show; use it when the plate
    # or the home position has moved since the full survey. counter_error is
    # how far the position counter read too high when the readings were taken.
    recheck: tuple = ()
    # Rim readings taken after the re-check, as (readings, edge_fraction).
    # The well centers stay put; the shared half-width and half-height grow
    # or shrink by the mean offset, so rims on the far side move the other way.
    resize: tuple = ()
    # (well, camera X, column step): slide the plate in X by less than one
    # step so that a tile column of that well sits at this camera X. The
    # half-width changes by the same amount, so the right rims do not move.
    column_at: tuple = ()
    # (readings, edge_fraction) for single wells, applied last and to those
    # wells only. Left and right readings together set that well's own center
    # X and half-width; one of them, or a top/bottom reading, slides the well
    # along that axis. Use it where a well's vertices are off the rigid plate
    # by more than the motors repeat.
    well_rims: tuple = ()
    # Share of the photo beyond the rim that the top row of tiles should
    # show; None means edge_fraction, the view of the full survey.
    top_row_fraction: float | None = None
    # well -> (camera X, column step, "left" or "right"): slide that well by
    # less than one step so a tile column sits at this camera X, holding the
    # named rim where it is (the well gets narrower or wider by the slide).
    # "both" holds both rims, so the two halves differ in width. A fourth
    # item "center" makes that column the well's center column.
    well_columns: dict = {}
    # well -> tile column step for that well alone, where two of its vertices
    # must both carry a tile and are not a whole number of default steps apart.
    well_col_steps: dict = {}
    # well -> highest camera Y the stage reaches. Where that well's top row of
    # tiles would fall above it and be dropped, the well is made just short
    # enough, holding its bottom rim, for the row to fit. Only for wells whose
    # top rim is out of reach and so cannot be read.
    top_row_within: dict = {}
    # well -> (camera Y of the tile row through its left/right vertices,
    # row step below that row, row step above it). The rows then land on the
    # well's side, bottom and top vertex readings at once; the stage does not
    # cover the same distance per step everywhere, so one step cannot.
    # An optional fourth number is the camera Y a row gains per column to the
    # right, for a well whose left and right vertices were read at different Y
    # (the X motor does not run exactly along the rows).
    well_rows: dict = {}
    # well -> (camera X of one tile column near the well's middle, column
    # step to its left, column step to its right): the same for columns, so
    # that tiles sit on the left, right, top and bottom vertex readings of
    # that well. The outline still comes from the rims; the tile grid of such
    # a well does not have to pass through the outline's center.
    well_cols: dict = {}


EDGE_SURVEYS = {
    # A sliver of rim at the frame edge. Top-middle "left" disagreed with the
    # other 16 readings by about 120 steps and was left out.
    3: EdgeSurvey({
        "top_left": {"top": (1435, 6670), "bottom": (1585, 3458), "right": (3168, 5079)},
        "top_middle": {"top": (5450, 6671), "bottom": (5610, 3431),
                       "left": (3710, 5071), "right": (7221, 5056)},
        "top_right": {"top": (9364, 6617), "bottom": (9564, 3385), "left": (7821, 5026)},
        "bottom_left": {"top": (1516, 2741), "right": (3199, 1111)},
        "bottom_middle": {"top": (5515, 2742), "left": (3882, 1090), "right": (7208, 1140)},
        "bottom_right": {"top": (9407, 2720), "left": (7868, 1070)},
    }, 0.0, frozenset({("top_middle", "left")})),
    # Re-measured with about one fifth of the photo showing the rim.
    # All 16 readings agree with one rigid plate to 12 steps RMS (worst 28).
    4: EdgeSurvey(_FULL_SURVEY := {
        "top_left": {"top": (1471, 6654), "bottom": (1581, 3412), "right": (3154, 5083)},
        "top_middle": {"top": (5360, 6650), "bottom": (5550, 3378),
                       "left": (3727, 5039), "right": (7193, 5048)},
        "top_right": {"top": (9430, 6595), "left": (7797, 5014)},
        "bottom_left": {"top": (1600, 2756), "right": (3263, 1095)},
        "bottom_middle": {"top": (5593, 2731), "left": (3913, 1095), "right": (7322, 1120)},
        "bottom_right": {"top": (9549, 2707), "left": (7916, 1046)},
    }, 0.2, left_sightings={
        # At the home origin most of the photo is inside the bottom-left well;
        # the rim only cuts off the lower-left corner. The plate fit alone puts
        # the origin about 200 steps outside that well (X is the axis that
        # does not repeat), so its left half is widened to pass through the
        # origin photo. Its center, top and right rim keep their readings.
        "bottom_left": ((0, 0), ((0.0, 0.34), (0.40, 0.0))),
    }),
    # 2026-12-13: the bottom-left well was found about 480 steps to the left
    # and 620 steps higher than in revision 4 (photos with the rim about a
    # tenth of the frame in from the right and top edges; its mosaic agrees).
    # Both rims fit the same well size, so the well did not change shape: the
    # plate sits elsewhere in the stage frame. All six wells slide together.
    # The origin photo of revision 4 predates this and is not carried over.
    5: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2773, 1706), "top": (1061, 3352)}}, 0.1)),
    # Revision 5 with its Y readings corrected: at camera (1076, 524) the
    # stage was already at its lowest Y, so the counter read 524 too high
    # during that re-check. With that removed the plate sits about 480 steps
    # left of and 90 steps above revision 4, and the home origin lies just
    # inside the bottom-left well, as the origin photo shows (rim across the
    # lower-left corner only).
    6: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2773, 1706), "top": (1061, 3352)}}, 0.1, (0, 524))),
    # Fine adjustment after homing again: the bottom-left right and top
    # vertices re-read on the revision 6 map (26 steps right, 36 steps down).
    7: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1)),
    # The same two vertices read once more on the revision 7 map: the right
    # rim is 56 steps further out and the top rim 44 steps higher. Sliding the
    # plate that far would push the home origin onto the rim, and the origin
    # was confirmed on revision 7, so the wells are made that much larger
    # about the same centers instead. The tile grid is then slid 70 steps so
    # a column sits at the right-vertex camera position X=2855: that tile is
    # the last one inside the well and shows about a tenth of rim.
    8: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187)),
    # Revision 8 plus the bottom-middle well's own vertices. Its left and top
    # rims agree with the rigid plate to 5 steps, but its right rim is 70
    # steps short, so that well alone becomes 35 steps narrower and moves 35
    # steps left. The bottom-left well and the origin are as in revision 8.
    9: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=(
        {"bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)}}, 0.1)),
    # Revision 9 plus the bottom-right well's own vertices. Its left rim is
    # exactly where the rigid plate put it; its top rim is 26 steps lower, so
    # that well alone moves down 26 steps.
    10: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9188, 2755)},
        }, 0.1)),
    # Revision 10 with the top row of tiles placed where the re-read top
    # vertices were taken (a tenth of the photo beyond the rim) instead of
    # where the full survey was (a fifth). Outlines and centers are unchanged;
    # the row step goes from 186 to 183, and the top rows land within 2 steps
    # of the readings: Y=2834 bottom-left, 2811 bottom-middle, 2753 bottom-right.
    11: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
        }, 0.1), top_row_fraction=0.1),
    # Revision 11 plus the top-right well's top vertex: its top rim is 22
    # steps lower than the rigid plate put it (the bottom-right well was 26
    # lower, so the right column agrees with itself), and that well alone
    # moves down 22 steps. The reading's X, 9042, is where the leaning Y axis
    # puts the top of this well (9047), so its X is unchanged.
    12: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9042, 6660)},
        }, 0.1), top_row_fraction=0.1),
    # Revision 12 with the top-right well's top vertex read again at
    # (9032, 6638), and a tile wanted exactly there. Its top rim moves down
    # another 22 steps, and its tile columns slide 90 steps left to put one
    # at X=9032. The left rim stays at the rigid-plate position; the right
    # rim, which is beyond the travel range, comes in by 180 steps.
    13: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
        }, 0.1), top_row_fraction=0.1, well_columns={"top_right": (9032, 187, "left")}),
    # Revision 13 plus the top-middle well's own vertices. Its left rim is 40
    # steps further right and its top rim 10 steps lower than the rigid plate
    # put them, so that well alone moves by (+40, -10). Its top row of tiles
    # then lands on Y=6698, inside the travel range (it was at 6708 and left
    # out), and its center row starts at the left-vertex reading X=3436.
    14: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
            "top_middle": {"left": (3436, 5121), "top": (4999, 6700)},
        }, 0.1), top_row_fraction=0.1, well_columns={"top_right": (9032, 187, "left")}),
    # Revision 14 with a tile on the top-middle well's top vertex, re-read at
    # (4979, 6698), as well as on its left vertex at X=3436. The two are 1543
    # steps apart, which is nine columns of 171, so this well alone uses a
    # 171-step column: columns at 3440 (4 from the left vertex) and 4979. Its
    # center moves 31 steps right to stay on a column; the left rim is held
    # and the right rim moves out 62 steps.
    15: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
            "top_middle": {"left": (3436, 5121), "top": (4979, 6698)},
        }, 0.1), top_row_fraction=0.1,
        well_columns={"top_right": (9032, 187, "left"), "top_middle": (4979, 171, "left")},
        well_col_steps={"top_middle": 171}),
    # Revision 15 with the top-middle well's left vertex read again at
    # (3320, 5109), 116 steps left of the reading taken ten minutes earlier
    # (the map's left rim had not moved in between, so this is how far the
    # stage repeats). The left rim follows the new reading; the tile on the
    # top vertex stays at X=4979, now the well's center column, and a
    # 184-step column puts a tile at X=3323.
    16: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
            "top_middle": {"left": (3320, 5109), "top": (4979, 6698)},
        }, 0.1), top_row_fraction=0.1,
        well_columns={"top_right": (9032, 187, "left"), "top_middle": (4979, 184, "left")},
        well_col_steps={"top_middle": 184}),
    # Revision 16 plus the top-middle well's bottom vertex at (5150, 3472):
    # its bottom rim is 72 steps higher than a well of the shared height
    # would reach, so this well alone is 36 steps shorter and its center 36
    # steps higher. Its rows become 179 steps apart, which keeps the top row
    # on Y=6696 and puts the bottom row on Y=3474.
    17: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
            "top_middle": {"left": (3320, 5109), "top": (4979, 6698), "bottom": (5150, 3472)},
        }, 0.1), top_row_fraction=0.1,
        well_columns={"top_right": (9032, 187, "left"), "top_middle": (4979, 184, "left")},
        well_col_steps={"top_middle": 184}),
    # Revision 17 plus the top-left well's own vertices: bottom rim 62 steps
    # higher and right rim 119 steps further left than the rigid plate put
    # them. Its top rim is beyond the travel range, so its height is set to
    # bring the top row of tiles inside the range (Y=6692, with the rim in
    # view) instead of leaving a blank row. A 180-step column puts tiles on
    # the right vertex (X=2600) and the bottom vertex (X=1160); the left rim
    # is out of reach.
    18: EdgeSurvey(_FULL_SURVEY, 0.2, recheck=(
        {"bottom_left": {"right": (2799, 1143), "top": (1196, 2792)}}, 0.1), resize=(
        {"bottom_left": {"right": (2855, 1187), "top": (1202, 2836)}}, 0.1),
        column_at=("bottom_left", 2855, 187), well_rims=({
            "bottom_middle": {"top": (5075, 2813), "left": (3532, 1179), "right": (6828, 1209)},
            "bottom_right": {"left": (7575, 1137), "top": (9178, 2755)},
            "top_right": {"top": (9032, 6638)},
            "top_middle": {"left": (3320, 5109), "top": (4979, 6698), "bottom": (5150, 3472)},
            "top_left": {"bottom": (1157, 3502), "right": (2600, 5159)},
        }, 0.1), top_row_fraction=0.1, top_row_within={"top_left": 6700},
        well_columns={"top_right": (9032, 187, "left"), "top_middle": (4979, 184, "left"),
                      "top_left": (2600, 180, "right")},
        well_col_steps={"top_middle": 184, "top_left": 180}),
}
# The survey in use. To re-measure, add an entry and point this at it; scans
# taken with an earlier survey keep their own layout in the explorer.
# Fine-tune of 2026-12-14 with eight new vertex readings (10% of the photo
# beyond the rim). Bottom-left top row; bottom-middle left; bottom-right top
# column; top-left right; top-middle left and right rows; top-right left and
# bottom. Vertices without a new reading keep their tiles.
EDGE_SURVEYS[19] = EDGE_SURVEYS[18]._replace(
    well_rims=({
        "bottom_middle": {"top": (5075, 2813), "left": (3557, 1164), "right": (6828, 1209)},
        "bottom_right": {"left": (7575, 1137), "top": (9168, 2753)},
        "top_right": {"top": (9032, 6638), "left": (7439, 5089), "bottom": (9102, 3442)},
        "top_middle": {"left": (3323, 5135), "right": (6635, 5106), "top": (4979, 6698), "bottom": (5150, 3472)},
        "top_left": {"bottom": (1157, 3502), "right": (2640, 5152)},
    }, 0.1),
    top_row_within={},
    well_columns={"bottom_middle": (3557, 182, "left"), "bottom_right": (9168, 177, "both", "center"),
                  "top_right": (9032, 177, "left", "center"), "top_middle": (4979, 184, "left"),
                  "top_left": (2640, 185, "right")},
    well_col_steps={"bottom_middle": 182, "bottom_right": 177, "top_right": 177,
                    "top_middle": 184, "top_left": 185},
    well_rows={"bottom_left": (1187, 183, 179), "top_left": (5152, 183, 171),
               "top_middle": (5121, 183, 175), "top_right": (5089, 183, 172)})
# Second fine-tune of 2026-12-14: six more vertex readings, and R's rule that
# each well follows its own vertices (centers and agreement between wells do
# not matter; the motors are not square). Every well with own readings now
# has its tile columns and rows set directly from its vertices.
EDGE_SURVEYS[20] = EDGE_SURVEYS[19]._replace(
    well_rims=({
        "bottom_middle": {"top": (5075, 2813), "left": (3557, 1164), "right": (6873, 1164)},
        "bottom_right": {"left": (7575, 1137), "top": (9168, 2753)},
        "top_right": {"top": (9032, 6638), "left": (7379, 5089), "bottom": (9209, 3412)},
        "top_middle": {"left": (3323, 5135), "right": (6785, 5108), "top": (4979, 6698), "bottom": (5150, 3472)},
        "top_left": {"bottom": (1185, 3505), "right": (2720, 5179)},
    }, 0.1),
    well_columns={}, well_col_steps={},
    well_cols={"bottom_middle": (5075, 190, 180),   # 3555 ... 5075 ... 6875
               "bottom_right": (9168, 177, 177),    # 7575 ... 9168
               "top_right": (9032, 184, 177),       # 7376 ... 9032, 9209
               "top_middle": (4979, 184, 181),      # 3323 ... 4979 ... 6789
               "top_left": (992, 192, 192)},        # 1184 ... 2720
    well_rows={"bottom_left": (1187, 183, 179), "top_left": (5179, 186, 168),
               "top_middle": (5122, 183, 175, -1.5), "top_right": (5089, 186, 172)})
EDGE_SURVEY_REVISION = 20
WELL_GRID = {  # (column, row) on the plate; row 0 is the bottom row
    "bottom_left": (0, 0), "bottom_middle": (1, 0), "bottom_right": (2, 0),
    "top_left": (0, 1), "top_middle": (1, 1), "top_right": (2, 1),
}


def rim_offset(axis, edge_fraction, fov=SURVEY_FOV):
    """Distance from a reading's camera center out to the rim, along x (0) or y (1)."""
    return fov[axis] * (0.5 - edge_fraction)


def rim_coordinate(side, reading, edge_fraction, fov=SURVEY_FOV):
    """The surveyed rim position across that side: y for top/bottom, x for left/right."""
    axis = 1 if side in ("top", "bottom") else 0
    sign = 1 if side in ("top", "right") else -1
    return reading[axis] + sign * rim_offset(axis, edge_fraction, fov)


def fit_plate(survey):
    """Fit one rigid plate, seen through skewed stage axes, to the rim readings.

    The plate holds six identical wells on a regular grid. The motors do not
    move exactly horizontally or vertically, so in stage steps
        center(col, row) = origin + col * col_step + row * row_step
    where col_step and row_step are free 2-D vectors (their off-axis parts are
    the motor drift), and every well is the same ellipse with half-width a and
    half-height b. Each reading constrains one rim extreme:
        top/bottom:  center_y +/- b,   left/right:  center_x +/- a
    which is linear in the eight unknowns, so one least-squares solve fits it.
    """
    rows, values = [], []
    for well, readings in survey.readings.items():
        col, row = WELL_GRID[well]
        for side, reading in readings.items():
            if (well, side) in survey.suspect:
                continue
            sign = 1 if side in ("top", "right") else -1
            if side in ("top", "bottom"):
                rows.append([0, 1, 0, col, 0, row, 0, sign])
            else:
                rows.append([1, 0, col, 0, row, 0, sign, 0])
            values.append(rim_coordinate(side, reading, survey.edge_fraction))
    ox, oy, cx, cy, rx, ry, a, b = np.linalg.lstsq(np.array(rows, float), np.array(values), rcond=None)[0]
    # A circle seen through these axes leans by the same shear as the grid.
    shear = (cx * cy + rx * ry) / (math.hypot(cx, rx) * math.hypot(cy, ry))
    # Slide the fit onto the re-checked rims: mean offset along each axis.
    offsets = ([], [])
    if survey.recheck:
        readings, fraction, *counter_error = survey.recheck
        counter_error = counter_error[0] if counter_error else (0, 0)
        for well, sides in readings.items():
            col, row = WELL_GRID[well]
            for side, reading in sides.items():
                axis = 1 if side in ("top", "bottom") else 0
                sign = 1 if side in ("top", "right") else -1
                fitted = (ox, oy)[axis] + col * (cx, cy)[axis] + row * (rx, ry)[axis] + sign * (a, b)[axis]
                offsets[axis].append(rim_coordinate(side, reading, fraction) - counter_error[axis] - fitted)
    shift = tuple(float(sum(v) / len(v)) if v else 0.0 for v in offsets)
    growth = ([], [])
    if survey.resize:
        readings, fraction = survey.resize
        for well, sides in readings.items():
            col, row = WELL_GRID[well]
            for side, reading in sides.items():
                axis = 1 if side in ("top", "bottom") else 0
                sign = 1 if side in ("top", "right") else -1
                center = (ox, oy)[axis] + shift[axis] + col * (cx, cy)[axis] + row * (rx, ry)[axis]
                growth[axis].append(sign * (rim_coordinate(side, reading, fraction) - center) - (a, b)[axis])
    a, b = (size + (sum(v) / len(v) if v else 0.0) for size, v in zip((a, b), growth))
    if survey.column_at:
        well, camera_x, step = survey.column_at
        col, row = WELL_GRID[well]
        center_x = round(ox + shift[0] + col * cx + row * rx)
        slide = (camera_x - center_x + step / 2) % step - step / 2
        shift, a = (shift[0] + slide, shift[1]), a - slide
    return {"origin": (float(ox) + shift[0], float(oy) + shift[1]), "col_step": (float(cx), float(cy)),
            "row_step": (float(rx), float(ry)), "half_width": float(a), "half_height": float(b),
            "shear": float(shear), "shift": shift}


def _plate_ellipse(well, fit):
    col, row = WELL_GRID[well]
    center = tuple(round(fit["origin"][i] + col * fit["col_step"][i] + row * fit["row_step"][i])
                   for i in (0, 1))
    a, b, k = fit["half_width"], fit["half_height"], fit["shear"]
    # Conjugate half-axes: the vertical one ends on the top rim extreme.
    return WellEllipse(center, (a * math.sqrt(1 - k * k), 0.0), (k * a, b))


def _left_width(ellipse, camera, points, fov=SURVEY_FOV):
    """Left half-width that puts the rim through the points seen in a photo."""
    (cx, cy), (vx, vy) = ellipse.center, ellipse.vertical
    widths = []
    for fx, fy in points:
        t = (camera[1] + (fy - 0.5) * fov[1] - cy) / vy
        s_width = cx + t * vx - (camera[0] + (fx - 0.5) * fov[0])
        widths.append(s_width / math.sqrt(1 - t * t))
    return sum(widths) / len(widths)


class PlateModel(NamedTuple):
    survey: EdgeSurvey
    fit: dict
    ellipses: dict

    @property
    def top_row_distance(self):
        """Center to the camera Y that shows the top rim as the survey readings do."""
        fraction = self.survey.top_row_fraction
        return self.fit["half_height"] - rim_offset(1, self.survey.edge_fraction if fraction is None else fraction)


def _own_rims(ellipse, sides, fraction):
    """Move or resize one well so its rims pass through its own readings."""
    (cx, cy), (vx, vy) = ellipse.center, ellipse.vertical
    width = math.hypot(ellipse.horizontal[0], vx)
    lean = vx / width
    rim = {side: rim_coordinate(side, reading, fraction) for side, reading in sides.items()}
    if "left" in rim and "right" in rim:
        cx, width = (rim["left"] + rim["right"]) / 2, (rim["right"] - rim["left"]) / 2
    elif "right" in rim:
        cx = rim["right"] - width
    elif "left" in rim:
        cx = rim["left"] + width
    if "top" in rim and "bottom" in rim:
        cy, vy = (rim["bottom"] + rim["top"]) / 2, (rim["top"] - rim["bottom"]) / 2
    elif "top" in rim:
        cy = rim["top"] - vy
    elif "bottom" in rim:
        cy = rim["bottom"] + vy
    return ellipse._replace(center=(round(cx), round(cy)),
                            horizontal=(width * math.sqrt(1 - lean * lean), 0.0), vertical=(lean * width, vy))


def _slide_columns(ellipse, camera_x, step, held, centered=False):
    """Slide one well in X so a tile column sits at camera_x, holding one rim.

    centered puts the well's center column itself at camera_x (a top or
    bottom vertex), however far that is."""
    (cx, cy), (vx, vy) = ellipse.center, ellipse.vertical
    width = math.hypot(ellipse.horizontal[0], vx)
    lean = vx / width
    slide = camera_x - cx if centered else (camera_x - cx + step / 2) % step - step / 2
    if held == "both":
        # Neither rim moves: the two halves take up the slide between them.
        left, right = width + slide, width - slide
        return ellipse._replace(center=(round(cx + slide), cy),
                                horizontal=(math.sqrt(right * right - vx * vx), 0.0),
                                left_width=math.sqrt(left * left - vx * vx))
    width += slide if held == "left" else -slide
    return ellipse._replace(center=(round(cx + slide), cy),
                            horizontal=(width * math.sqrt(1 - lean * lean), 0.0), vertical=(lean * width, vy))


def _row_reach(height, offset, step_y=178):
    """Center-to-top-row distance and row step for a well of this half-height."""
    distance = height - offset
    rows = round(distance / step_y)
    step = round(distance / rows)
    return rows * step, step


def _fit_top_row(ellipse, limit, offset):
    """Shorten a well from the top until its top row of tiles is within limit."""
    (cx, cy), (vx, vy) = ellipse.center, ellipse.vertical
    bottom = cy - vy
    while bottom + vy + _row_reach(vy, offset)[0] > limit:
        vy -= 1
    return ellipse._replace(center=(cx, round(bottom + vy)), vertical=(vx, vy))


def _plate_model(survey):
    fit = fit_plate(survey)
    ellipses = {well: _plate_ellipse(well, fit) for well in WELL_GRID}
    for well, (camera, points) in survey.left_sightings.items():
        ellipses[well] = ellipses[well]._replace(left_width=_left_width(ellipses[well], camera, points))
    if survey.well_rims:
        readings, fraction = survey.well_rims
        for well, sides in readings.items():
            ellipses[well] = _own_rims(ellipses[well], sides, fraction)
    for well, limit in survey.top_row_within.items():
        ellipses[well] = _fit_top_row(ellipses[well], limit, rim_offset(1, survey.top_row_fraction))
    for well, (camera_x, step, held, *centered) in survey.well_columns.items():
        ellipses[well] = _slide_columns(ellipses[well], camera_x, step, held, bool(centered))
    return PlateModel(survey, fit, ellipses)


PLATE_MODELS = {revision: _plate_model(survey) for revision, survey in EDGE_SURVEYS.items()}
PLATE = PLATE_MODELS[EDGE_SURVEY_REVISION]
WELL_ELLIPSES = PLATE.ellipses
FIRST_SURVEY_ELLIPSES = {
    **LOWER_ELLIPSES,
    **{well: _first_upper_ellipse(well, points) for well, points in FIRST_UPPER_SURVEY.items()},
}


def well_row_step(well, radius, step_y, *, upper_survey=None, plate=PLATE):
    """On the surveyed grid, land a row on the survey's view of the top rim."""
    if radius != 1665 or step_y != 178:
        return step_y
    if upper_survey is None:
        # Fitted plate: wells share one height unless a well has its own rims.
        if well not in plate.ellipses:
            return step_y
        if well in plate.survey.well_rows:
            # The larger of its two steps is the height of a stitched cell.
            return max(plate.survey.well_rows[well][1:3])
        distance = plate.top_row_distance - plate.fit["half_height"] + plate.ellipses[well].vertical[1]
    elif well in upper_survey:
        # Earlier surveys: the center Y is the rounded midpoint of top and bottom.
        points = upper_survey[well]
        distance = points["top"][1] - round((points["top"][1] + points["bottom"][1]) / 2)
    else:
        return step_y
    rows = round(distance / step_y)
    return round(distance / rows)


def well_row_offset(well, k, row_step, center_y, *, plate=PLATE, surveyed=True):
    """Camera Y of tile row k (0 = the row through the side vertices) less center_y."""
    rows = plate.survey.well_rows.get(well) if surveyed else None
    if not rows:
        return k * row_step
    anchor, below, above = rows[:3]
    return anchor - center_y + k * (above if k > 0 else below)


def well_row_tilt(well, *, plate=PLATE, surveyed=True):
    """Camera Y a tile row of this well gains per column to the right."""
    rows = plate.survey.well_rows.get(well, ()) if surveyed else ()
    return rows[3] if len(rows) > 3 else 0


def well_col_step(well, radius, step_x, *, plate=PLATE):
    """On the surveyed grid, a well may carry its own tile column step."""
    if radius != 1665 or step_x != 187:
        return step_x
    if well in plate.survey.well_cols:
        # The larger of its two steps is the width of a stitched cell.
        return max(plate.survey.well_cols[well][1:])
    return plate.survey.well_col_steps.get(well, step_x)


def well_col_offset(well, k, col_step, center_x, *, plate=PLATE, surveyed=True):
    """Camera X of tile column k (0 = the well's named column) less center_x."""
    cols = plate.survey.well_cols.get(well) if surveyed else None
    if not cols:
        return k * col_step
    anchor, left, right = cols
    return anchor - center_x + k * (right if k > 0 else left)


def own_grid(well, *, plate=PLATE, surveyed=True):
    """Whether the well's tile grid is set apart from its outline's center."""
    return bool(surveyed and well in plate.survey.well_cols)


def well_axes(well, radius, *, models=WELL_ELLIPSES):
    if well not in models:
        return None
    model = models[well]
    return tuple(tuple(x * radius / 1665 for x in axis) for axis in (model.horizontal, model.vertical))


def well_radii(well, radius, *, previous=False, models=WELL_ELLIPSES):
    if well in models and not previous:
        (ux, uy), (vx, vy) = well_axes(well, radius, models=models)
        w, h = math.hypot(ux, vx), math.hypot(uy, vy)
        left_width = models[well].left_width
        left_extent = w if left_width is None else math.hypot(left_width * radius / 1665, vx)
        return left_extent, w, h, h
    row, _, column = well.partition("_")
    widths = COLUMN_RADII.get(column, (1665, 1665))
    heights = ROW_RADII.get(row, (1600, 1600))
    if well == "bottom_right":
        dx, dy = BR_UPPER_EDGE_OFFSET
        heights = (heights[0], dy / math.sqrt(1 - (dx / widths[0]) ** 2))
    return tuple(value * radius / 1665 for value in (*widths, *heights))


def inside_well(dx, dy, radii):
    left, right, bottom, top = radii
    return (dx / (left if dx < 0 else right)) ** 2 + (dy / (bottom if dy < 0 else top)) ** 2 <= 1


def tile_intersects_well(dx, dy, radii, step_x, step_y, axes=None):
    """Test the grid cell retained in the stitched mosaic, including edge cells."""
    if axes:
        if radii[0] != radii[1]:
            # Horizontal extent of the two arcs across the tile's Y interval.
            # Each side reaches its X extremum either in the strip or at an end.
            vx, vy = axes[1]
            low = max(-1.0, (dy - step_y/2) / vy)
            high = min(1.0, (dy + step_y/2) / vy)
            if low > high:
                return False

            def outer_x(extent, sign):
                t = min(high, max(low, sign * vx / extent))
                width = math.sqrt(extent*extent - vx*vx)
                return vx*t + sign*width*math.sqrt(max(0, 1 - t*t))

            return dx + step_x/2 >= outer_x(radii[0], -1) and dx - step_x/2 <= outer_x(radii[1], 1)
        # Minimize the ellipse quadratic over the axis-aligned mosaic cell.
        (ux, uy), (vx, vy) = axes
        a, b, c = vy*vy + uy*uy, -(vy*vx + uy*ux), vx*vx + ux*ux
        threshold = (ux*vy - uy*vx) ** 2
        xmin, xmax = dx - step_x/2, dx + step_x/2
        ymin, ymax = dy - step_y/2, dy + step_y/2
        if xmin <= 0 <= xmax and ymin <= 0 <= ymax:
            return True
        candidates = [(x, min(ymax, max(ymin, -b*x/c))) for x in (xmin, xmax)]
        candidates.extend((min(xmax, max(xmin, -b*y/a)), y) for y in (ymin, ymax))
        return any(a*x*x + 2*b*x*y + c*y*y <= threshold for x, y in candidates)
    nearest_x = max(dx - step_x / 2, min(0, dx + step_x / 2))
    nearest_y = max(dy - step_y / 2, min(0, dy + step_y / 2))
    return inside_well(nearest_x, nearest_y, radii)
