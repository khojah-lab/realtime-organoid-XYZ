"""Home-release XY frame. Unmeasured edges use the opposite visible radius."""
import math
from typing import NamedTuple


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
WELL_ELLIPSES = {**LOWER_ELLIPSES, **UPPER_ELLIPSES}
FIRST_SURVEY_ELLIPSES = {
    **LOWER_ELLIPSES,
    **{well: _first_upper_ellipse(well, points) for well, points in FIRST_UPPER_SURVEY.items()},
}


def well_row_step(well, radius, step_y, *, upper_survey=UPPER_FIRST_VISIBLE):
    """On the surveyed grid, land a row at the first-visible upper rim."""
    if well not in upper_survey or radius != 1665 or step_y != 178:
        return step_y
    # The center Y is the rounded midpoint of the surveyed top and bottom.
    points = upper_survey[well]
    distance = points["top"][1] - round((points["top"][1] + points["bottom"][1]) / 2)
    rows = round(distance / step_y)
    return round(distance / rows)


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
