"""Home-release XY frame. Unmeasured edges use the opposite visible radius."""
import math

BR_UPPER_EDGE_OFFSET = (-100, 1800)  # (8900, 2930) relative to BR (9000, 1130)

FRAME = "home-xy-10500x6700-v1"

# Distances from the supplied centers to the measured centerline endpoints.
# The top row inherits the corresponding column widths. The top-middle
# measurement supplies the upper-row heights.
COLUMN_RADII = {"left": (1520, 1520), "middle": (1730, 1600), "right": (1850, 1850)}
ROW_RADII = {"bottom": (1570, 1570), "top": (1580, 1620)}


PREVIOUS_CENTERS = {
    "bottom_left": (850, 1130), "bottom_middle": (4800, 1130), "bottom_right": (9000, 1130)
}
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
        models[name] = ((cx, cy), u, (tx - cx, ty - cy))
    return models


LOWER_ELLIPSES = _lower_ellipses()


def well_axes(well, radius):
    if well not in LOWER_ELLIPSES:
        return None
    return tuple(tuple(x * radius / 1665 for x in axis) for axis in LOWER_ELLIPSES[well][1:])


def well_radii(well, radius, *, previous=False):
    if well in LOWER_ELLIPSES and not previous:
        (ux, uy), (vx, vy) = well_axes(well, radius)
        w, h = math.hypot(ux, vx), math.hypot(uy, vy)
        return w, w, h, h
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
