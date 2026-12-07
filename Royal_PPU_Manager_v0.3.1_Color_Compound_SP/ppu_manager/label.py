"""Fit a three-line MTEXT box fully within the contour material (including cutouts)."""
from shapely.geometry import Point, box
from shapely.ops import polylabel
from .model import Config


def label_placement(polygon, lines, cfg: Config):
    """Return (center_x, center_y, mtext_char_height). Text width is conservative estimate.

    Without AutoCAD font renderer the exact glyph metrics cannot be guaranteed;
    the estimated text frame is constrained inside polygon with a safety margin.
    """
    minx, miny, maxx, maxy = polygon.bounds
    width, height = maxx - minx, maxy - miny
    if width <= 0 or height <= 0:
        raise ValueError("empty outline")
    margin = min(width, height) * 0.018
    interior = polygon.buffer(-margin)
    if interior.is_empty:
        interior = polygon
    cg = polygon.centroid
    bc = Point((minx+maxx)/2, (miny+maxy)/2)
    seeds = [bc, cg, polygon.representative_point(),
             polylabel(polygon, tolerance=max(min(width, height)/70, 0.05))]
    for ix in range(13):
        for iy in range(13):
            p = Point(minx + width*(ix + .5)/13, miny + height*(iy + .5)/13)
            if interior.covers(p):
                seeds.append(p)

    line_width_chars = max(len(line) for line in lines)
    total_height_coef = len(lines) * 1.50
    estimate_width_coef = max(line_width_chars * cfg.label_width_per_character, 1.0)
    target = cfg.label_height_fraction * height / total_height_coef
    best = None
    for p in seeds:
        if not interior.covers(p):
            continue
        lo, hi = 0.0, target
        for _ in range(24):
            size = (lo + hi) / 2
            half_w = size * estimate_width_coef / 2
            half_h = size * total_height_coef / 2
            region = box(p.x-half_w, p.y-half_h, p.x+half_w, p.y+half_h)
            if interior.covers(region):
                lo = size
            else:
                hi = size
        # Favor large lettering, while preferring the geometry center on a near-tie.
        center_distance = p.distance(cg) / max(width, height)
        score = lo * (1 - min(center_distance * .055, .05))
        if best is None or score > best[0]:
            best = (score, p.x, p.y, lo)
    if best is None or best[3] <= 0:
        raise ValueError("could not place text within outline")
    return best[1], best[2], best[3]
