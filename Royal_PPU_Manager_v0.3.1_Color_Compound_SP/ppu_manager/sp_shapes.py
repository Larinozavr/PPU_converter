"""Strict 2D profile extraction for three-dimensional СП foam parts.

This module produces ONE projected 2D profile and derives its finished XYZ
bounding dimensions using two *consistent* full-scale orthographic views.
It does not create a 3D model, identify pockets, or generate CNC toolpaths.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
from math import cos, sin, radians
from pathlib import Path
import re

import ezdxf
from ezdxf import bbox

from .contours import _line_arc_outlines, load_outlines
from .model import Config


@dataclass
class ViewComponent:
    layer: str
    edges: list
    bounds: tuple[float, float, float, float]

    @property
    def width(self):
        return self.bounds[2] - self.bounds[0]

    @property
    def height(self):
        return self.bounds[3] - self.bounds[1]


def _ends(entity):
    if entity.dxftype() == 'LINE':
        return entity.dxf.start, entity.dxf.end
    if entity.dxftype() == 'ARC':
        c, r = entity.dxf.center, entity.dxf.radius
        a, b = radians(entity.dxf.start_angle), radians(entity.dxf.end_angle)
        return ((c.x+r*cos(a),c.y+r*sin(a)),(c.x+r*cos(b),c.y+r*sin(b)))
    raise ValueError('Unsupported edge type for СП')


def _node(p, snap):
    return round(p[0]/snap), round(p[1]/snap)


def _components(entities, tolerance):
    """Connected LINE/ARC components without requiring degree-2 contour nodes.

    Dimension grids inside side elevations may branch at vertices; that view
    must be recognized as a component, not mistaken for a closed polyline.
    """
    by_layer = defaultdict(list)
    for ent in entities:
        if ent.dxftype() in {'LINE','ARC'}:
            by_layer[ent.dxf.layer].append(ent)
    result = []
    snap = max(.001, min(.05, tolerance / 5))
    for layer, edges in by_layer.items():
        connected = defaultdict(list)
        for i,e in enumerate(edges):
            a,b = _ends(e)
            connected[_node(a,snap)].append(i)
            connected[_node(b,snap)].append(i)
        unseen = set(range(len(edges)))
        while unseen:
            first = unseen.pop()
            indices = {first}
            work = [first]
            while work:
                i = work.pop()
                for end in _ends(edges[i]):
                    for nxt in connected[_node(end,snap)]:
                        if nxt in unseen:
                            unseen.remove(nxt)
                            indices.add(nxt)
                            work.append(nxt)
            group = [edges[i] for i in sorted(indices)]
            bound = bbox.extents(group)
            if bound.has_data:
                result.append(ViewComponent(layer,group,(bound.extmin.x,bound.extmin.y,
                                                         bound.extmax.x,bound.extmax.y)))
    return result


def _has_rectangular_sides(group, tolerance):
    """Ensure a SIDE VIEW is a complete rectangular elevation, not a stray line.

    Outer top/bottom edges must extend across the entire projected BOM b width,
    and the two vertical boundaries must cover the finished height (possibly
    subdivided into multiple LINEs). Interior seam lines are allowed.
    """
    x0,y0,x1,y1=group.bounds
    t=max(.05, tolerance)
    edges=group.edges
    def horizontal(y):
        return any(e.dxftype()=='LINE' and
                   abs(e.dxf.start.y-y)<t and abs(e.dxf.end.y-y)<t and
                   abs(min(e.dxf.start.x,e.dxf.end.x)-x0)<t and
                   abs(max(e.dxf.start.x,e.dxf.end.x)-x1)<t for e in edges)
    def vertical(x):
        spans=[]
        for e in edges:
            if (e.dxftype()=='LINE' and abs(e.dxf.start.x-x)<t and
                abs(e.dxf.end.x-x)<t):
                spans.append(sorted([e.dxf.start.y,e.dxf.end.y]))
        spans.sort()
        coverage=y0
        for lo,hi in spans:
            if lo>coverage+t:
                break
            coverage=max(coverage,hi)
        return coverage>=y1-t
    return horizontal(y0) and horizontal(y1) and vertical(x0) and vertical(x1)


def _outside(primary, bounds, tol):
    x0, y0, x1, y1 = primary
    u0, v0, u1, v1 = bounds
    # Two projections must occupy independent drawing regions.
    return u0 > x1 + tol or u1 < x0 - tol or v0 > y1 + tol or v1 < y0 - tol


def _profile_loops(closed, front, layer):
    """Keep traced DXF arcs and any real holes inside the chosen full-scale view."""
    main = front.polygon
    cutouts = []
    for cand, cand_layer in closed:
        if cand is front or cand_layer.casefold() != layer.casefold():
            continue
        if main.contains(cand.polygon):
            cutouts.append(cand)
    body = main
    for hole in cutouts:
        body = body.difference(hole.polygon)
    if body.is_empty or body.geom_type != 'Polygon':
        raise ValueError('СП: invalid holes or overlapping outlines')
    return [front, *cutouts], body


def _reviewed_sp_profile(path: Path, part_id: str, a: float, b: float,
                         cfg: Config):
    """Manually approved exact source view, NOT an automatic guess.

    Requires one DXF SHA256 and one actual, uniquely sized, closed profile.
    Produces a *single 2D projection*. User must approve the production view.
    """
    from .contours import load_outlines, shape_size_check
    from hashlib import sha256

    params = cfg.sp_reviewed_profiles.get(str(part_id))
    if not isinstance(params, dict) or params.get('approved') is not True:
        return None
    fingerprint = params.get('source_sha256')
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', fingerprint):
        raise ValueError(f'СП ID{part_id}: reviewed profile requires 64-char source_sha256')
    actual_hash = sha256(Path(path).read_bytes()).hexdigest()
    if fingerprint.casefold() != actual_hash:
        raise ValueError(f'СП ID{part_id}: source DXF changed since profile was approved')
    axis = params.get('view_axis')
    if axis not in ('a', 'b'):
        raise ValueError(f'СП ID{part_id}: view_axis must be a or b')
    width = float(a if axis == 'a' else b)
    height = float(params.get('finished_height_mm', 0))
    if not 0 < height < 100000:
        raise ValueError(f'СП ID{part_id}: finished_height_mm must be verified and positive')
    layer = params.get('layer')
    if not isinstance(layer, str) or not layer.strip():
        raise ValueError(f'СП ID{part_id}: exact source layer must be specified')
    restricted = replace(cfg, contour_layer=None if layer == '*' else layer,
                         allow_shape_size_mismatch=False)
    outlines, polygon = load_outlines(path, restricted,
                                      expected_dimensions=(width, height))
    # Guard against a 90-degree rotated projection that happens to have
    # the same unordered dimensions. Manual view_axis is an actual X width.
    left, bottom, right, top = polygon.bounds
    if abs((right-left) - width) > cfg.geometry_tolerance or abs((top-bottom)-height) > cfg.geometry_tolerance:
        raise ValueError(f'СП ID{part_id}: approved projection orientation/dimensions disagree')
    shape_size_check(polygon, width, height, restricted)
    return outlines, polygon, top-bottom, f'{layer} [REVIEWED {axis}]'


def load_sp_profile(path: Path, part_id: str, a: float, b: float, cfg: Config):
    """Read *verified* orthographic views, without assuming both use one layer.

    Primary (width a) must be a real, closed, full-size LINE/ARC/polyline
    outline. Side (width b) must be an independent full-size closed outline
    OR a fully drawn rectangular elevation, height agreeing with primary.
    A curved side is legitimate; it must not be replaced by a rectangle.
    This is still a 2D projection, not a 3D CNC program.
    """
    from .contours import _as_outline, iter_graphics

    doc = ezdxf.readfile(str(path))
    graphics = list(iter_graphics(doc.modelspace()))
    if cfg.contour_layer:
        graphics = [e for e in graphics
                    if e.dxf.get('layer', '0').casefold() == cfg.contour_layer.casefold()]

    closed = [(o, e.dxf.get('layer', '0')) for e in graphics
              if (o := _as_outline(e, cfg.contour_flatten_tolerance)) is not None]
    # Some genuine projection edges cross layers. Join only by *actual shared
    # endpoints* and strictly reject branched/open chains, never by proximity
    # of their bounding boxes. This handles ID51889's mixed-layer silhouette.
    closed.extend(_line_arc_outlines(graphics, cfg.contour_flatten_tolerance))

    tol = cfg.geometry_tolerance
    primary = []
    for o, layer in closed:
        x0, y0, x1, y1 = o.polygon.bounds
        h = y1 - y0
        if abs((x1 - x0) - a) <= tol and tol < h < a - tol:
            primary.append((o, layer))
    if len(primary) != 1:
        reviewed = _reviewed_sp_profile(path, part_id, a, b, cfg)
        if reviewed is not None:
            return reviewed
        sizes = [(round(o.polygon.bounds[2] - o.polygon.bounds[0], 2),
                  round(o.polygon.bounds[3] - o.polygon.bounds[1], 2), lay)
                 for o, lay in closed]
        raise ValueError(f'СП ID{part_id}: expected exactly one full-scale front profile '
                         f'{a:g} mm wide; found {len(primary)}; closed={sizes}')

    front, layer = primary[0]
    h = front.polygon.bounds[3] - front.polygon.bounds[1]
    secondary = []
    for o, secondary_layer in closed:
        if o is front:
            continue
        x0, y0, x1, y1 = o.polygon.bounds
        if (abs((x1-x0)-b) <= tol and abs((y1-y0)-h) <= tol
                and _outside(front.polygon.bounds, o.polygon.bounds, tol)):
            secondary.append(('closed', secondary_layer, o.polygon.bounds))
    # If a genuine complete rectangle has branching seam lines, tracing as a
    # degree-2 ring will fail. For side verification only, check that *every*
    # piece of the actual outer rectangular boundary exists in the source.
    for g in _components(graphics, cfg.contour_flatten_tolerance):
        if (abs(g.width-b) <= tol and abs(g.height-h) <= tol
                and _outside(front.polygon.bounds, g.bounds, tol)
                and _has_rectangular_sides(g, tol)):
            if not any(abs(g.bounds[0]-bounds[0]) < tol and
                       abs(g.bounds[1]-bounds[1]) < tol and
                       abs(g.bounds[2]-bounds[2]) < tol and
                       abs(g.bounds[3]-bounds[3]) < tol for _, _, bounds in secondary):
                secondary.append(('rectangle', g.layer, g.bounds))

    if len(secondary) != 1:
        reviewed = _reviewed_sp_profile(path, part_id, a, b, cfg)
        if reviewed is not None:
            return reviewed
        brief = [(round(g.width, 2), round(g.height, 2), g.layer)
                 for g in _components(graphics, cfg.contour_flatten_tolerance)
                 if g.width > 20]
        raise ValueError(f'СП ID{part_id}: need one compatible side view '
                         f'(including rectangular side view) {b:g}x{h:g} mm; '
                         f'found {len(secondary)}; available={brief}')
    outlines, body = _profile_loops(closed, front, layer)
    return outlines, body, h, layer
