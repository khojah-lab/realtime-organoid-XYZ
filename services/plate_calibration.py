"""Home-release XY frame. Unmeasured edges use the opposite visible radius."""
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
    return tuple(value * radius / 1665 for value in (*widths, *heights))


def inside_well(dx, dy, radii):
    left, right, bottom, top = radii
    return (dx / (left if dx < 0 else right)) ** 2 + (dy / (bottom if dy < 0 else top)) ** 2 <= 1
