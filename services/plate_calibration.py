"""Home-release XY frame. Unmeasured edges use the opposite visible radius."""
import math

BR_UPPER_EDGE_OFFSET = (-100, 1800)  # (8900, 2930) relative to BR (9000, 1130)

FRAME = "home-xy-10500x6700-v1"

# Distances from the supplied centers to the measured centerline endpoints.
# The top row inherits the corresponding column widths. The top-middle
# measurement supplies the upper-row heights.
COLUMN_RADII = {"left": (1520, 1520), "middle": (1730, 1600), "right": (1850, 1850)}
ROW_RADII = {"bottom": (1570, 1570), "top": (1580, 1620)}


def well_radii(well, radius):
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


def tile_intersects_well(dx, dy, radii, step_x, step_y):
    """Test the grid cell retained in the stitched mosaic, including edge cells."""
    nearest_x = max(dx - step_x / 2, min(0, dx + step_x / 2))
    nearest_y = max(dy - step_y / 2, min(0, dy + step_y / 2))
    return inside_well(nearest_x, nearest_y, radii)
