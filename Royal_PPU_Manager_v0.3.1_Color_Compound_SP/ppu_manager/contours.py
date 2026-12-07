"""Import actual closed outlines. Keep original polyline bulges and nested cutouts."""
from dataclasses import dataclass, field
from math import sqrt, pi, sin, cos
from pathlib import Path
import ezdxf
from ezdxf import path as dxf_path
from shapely.geometry import Polygon
from .model import Config

@dataclass
class Outline:
    points: list[tuple[float, float, float]]  # x,y,bulge for vertex starting segment
    polygon: Polygon
    reference_only: bool = False
    closed: bool = True
    # Invalid/self-crossing source loops must remain visible as verified source
    # geometry, but never masquerade as machine-cut-ready contours.
    review_only: bool = False
    source_handles: frozenset[str] = field(default_factory=frozenset)


def iter_graphics(entities, depth=0):
    if depth > 12:
        raise ValueError("Geometry has more than 12 nested INSERT levels")
    for entity in entities:
        if entity.dxftype() == "INSERT":
            for instance in entity.multi_insert() if entity.mcount > 1 else [entity]:
                yield from iter_graphics(instance.virtual_entities(), depth + 1)
        else:
            yield entity


def _as_outline(entity, tolerance):
    kind = entity.dxftype()
    if kind == "LWPOLYLINE" and entity.closed:
        coords = [(float(x), float(y), float(b)) for x, y, b in entity.get_points("xyb")]
    elif kind == "POLYLINE" and entity.is_2d_polyline and entity.is_closed:
        coords = [(float(v.dxf.location.x), float(v.dxf.location.y), float(v.dxf.get("bulge", 0)))
                  for v in entity.vertices]
    elif kind == "CIRCLE":
        center = entity.dxf.center
        r = float(entity.dxf.radius)
        coords = [(center.x + r*cos(i*pi/2), center.y + r*sin(i*pi/2), sqrt(2)-1)
                  for i in range(4)]
    elif kind in {"SPLINE", "ELLIPSE"}:
        # These curves are intentionally approximated by straight polyline segments.
        dpath = dxf_path.make_path(entity)
        if not dpath.is_closed:
            return None
        points = list(dpath.flattening(max(tolerance, .001)))
        coords = [(p.x, p.y, 0.0) for p in points]
    else:
        return None
    if len(coords) < 3:
        return None
    points = [(x, y, b) for x, y, b in coords]
    # Bulge-aware curve approximation only for geometry calculations, not DXF output.
    try:
        xy = [(float(p.x), float(p.y)) for p in dxf_path.make_path(entity).flattening(max(tolerance, .001))]
    except Exception:
        xy = [(x, y) for x, y, _ in points]
    if len(xy) < 3:
        return None
    poly = Polygon(xy)
    if not poly.is_valid or poly.area <= 1e-7:
        return None
    return Outline(points, poly)


def _node(point, snap):
    return (round(point.x / snap), round(point.y / snap))


def _line_arc_outlines(entities, tolerance, *, retain_invalid_preview=False):
    """Join exact/snap-near LINE/ARC endpoints into closed, degree-2 contours.

    Open drawing dimensions, hatching, and title-block fragments cannot form
    closed chains and are ignored. Branched/crossing chains are conservatively
    ignored rather than inventing a contour.
    """
    from collections import defaultdict
    from math import radians, tan
    snap = max(0.001, min(0.05, tolerance / 5))
    edges = []
    adjacency = defaultdict(list)
    for ent in entities:
        kind = ent.dxftype()
        if kind == 'LINE':
            s, e = ent.dxf.start, ent.dxf.end
            bulge = 0.0
        elif kind == 'ARC':
            center, radius = ent.dxf.center, ent.dxf.radius
            a, b = radians(ent.dxf.start_angle), radians(ent.dxf.end_angle)
            s = ezdxf.math.Vec3(center.x+radius*cos(a), center.y+radius*sin(a), 0)
            e = ezdxf.math.Vec3(center.x+radius*cos(b), center.y+radius*sin(b), 0)
            sweep = (ent.dxf.end_angle-ent.dxf.start_angle) % 360
            bulge = tan(radians(sweep) / 4)
        else:
            continue
        start, finish = _node(s, snap), _node(e, snap)
        if start == finish:
            continue
        edge_id = len(edges)
        edges.append((start, finish, (s.x, s.y), (e.x, e.y), bulge,
                      ent.dxf.layer, ent.dxf.get('handle')))
        adjacency[start].append(edge_id)
        adjacency[finish].append(edge_id)

    consumed = set()
    outlines = []
    for index, edge in enumerate(edges):
        if index in consumed:
            continue
        stack = [index]
        component_edges, component_nodes = set(), set()
        while stack:
            edge_id = stack.pop()
            if edge_id in component_edges:
                continue
            component_edges.add(edge_id)
            u,v,*_ = edges[edge_id]
            component_nodes.update([u, v])
            stack.extend(set(adjacency[u] + adjacency[v]) - component_edges)
        consumed.update(component_edges)
        if len(component_edges) < 3 or any(len(adjacency[n]) != 2 for n in component_nodes):
            continue
        # Every vertex has degree 2, therefore component is one simple closed ring.
        first = index
        start_node = edges[first][0]
        current = start_node
        previous_edge = None
        points = []
        for _ in range(len(component_edges)):
            options = [i for i in adjacency[current] if i != previous_edge]
            if previous_edge is None:
                edge_id = first
            elif len(options) == 1:
                edge_id = options[0]
            else:
                points = []
                break
            node_a, node_b, p_a, p_b, bulge, layer, handle = edges[edge_id]
            if current == node_a:
                points.append((*p_a, bulge))
                current = node_b
            else:
                points.append((*p_b, -bulge))
                current = node_a
            previous_edge = edge_id
        if not points or current != start_node or len(points) != len(component_edges):
            continue
        # Reuse the same curve-aware validation as imported LWPolyline.
        scratch = ezdxf.new('R2000')
        entity = scratch.modelspace().add_lwpolyline(points, format='xyb', close=True)
        result = _as_outline(entity, tolerance)
        source_handles = frozenset(
            edges[j][6] for j in component_edges if edges[j][6]
        )
        if result:
            result.source_handles = source_handles
            outlines.append((result, edges[first][5]))
        elif retain_invalid_preview:
            # Some real Solid Edge SP drawings contain a complete compound
            # chain of LINE/ARC entities which crosses itself (ID51889).
            # The raw source bulges stay EXACT and are display-only. A repaired
            # footprint is used strictly for positioning and parent detection,
            # never as a substitute cutting contour.
            from shapely.geometry import Polygon
            from ezdxf import path as dxf_path
            try:
                xy = [(v.x, v.y) for v in dxf_path.make_path(entity).flattening(
                    max(.01, tolerance))]
                raw_polygon = Polygon(xy)
                footprint = raw_polygon.buffer(0)
                if (not raw_polygon.is_valid and footprint.is_valid
                        and not footprint.is_empty and footprint.area > 1.0):
                    preview = Outline(points, footprint, reference_only=True,
                                      review_only=True, source_handles=source_handles)
                    outlines.append((preview, edges[first][5]))
            except Exception:
                pass
    return outlines


def _size_error(poly, length, width):
    x0, y0, x1, y1 = poly.bounds
    w, h = x1-x0, y1-y0
    return min(max(abs(w-length), abs(h-width)),
               max(abs(w-width), abs(h-length)))


def _same_translated_contour(one: Outline, other: Outline, tolerance: float) -> bool:
    """Accept duplicate exported curves only if their *whole shapes* agree.

    Equal bounding boxes alone are not evidence of duplicate geometry.
    Use translation only; rotated / mirrored contours require explicit review.
    """
    from shapely.affinity import translate
    p, q = one.polygon, other.polygon
    p = translate(p, -p.bounds[0], -p.bounds[1])
    q = translate(q, -q.bounds[0], -q.bounds[1])
    snap = max(.005, min(.05, tolerance / 5.))
    return (abs(p.area-q.area) <= max(.05, min(p.area, q.area)*1e-5)
            and p.hausdorff_distance(q) <= snap
            and p.symmetric_difference(q).area <= max(.05, min(p.area, q.area)*1e-5))


def load_outlines(dxf_file: Path, cfg: Config, expected_dimensions=None):
    """Extract shape from detail drawing, selecting by expected BOM dimensions.

    The Solid Edge sample contains a small projected view, a full-size cutting
    contour and an A4 drawing frame in the same modelspace. Never choose merely
    the biggest closed ring without checking dimensions.
    """
    drawing = ezdxf.readfile(str(dxf_file))
    entities = list(iter_graphics(drawing.modelspace()))
    if cfg.contour_layer:
        entities = [e for e in entities if e.dxf.get('layer', '0').casefold() == cfg.contour_layer.casefold()]
    closed = [(result, e.dxf.get('layer', '0')) for e in entities
              if (result := _as_outline(e, cfg.contour_flatten_tolerance)) is not None]
    closed.extend(_line_arc_outlines(entities, cfg.contour_flatten_tolerance))
    if not closed:
        raise ValueError('no closed contour found (polylines or joined LINE/ARC); check layers')

    if expected_dimensions:
        length, width = expected_dimensions
        scored = sorted(closed, key=lambda item: _size_error(item[0].polygon, length, width))
        matching = [(outline, layer) for outline,layer in scored
                    if _size_error(outline.polygon, length, width) <= cfg.geometry_tolerance]
        if len(matching) > 1:
            # Siemens frequently exports the very same contour twice: as a
            # closed polyline on 0 and as LINE/ARC on "основная", translated.
            # Keep the first actual arc-preserving outline only when EVERY
            # candidate is geometrically equivalent after translation.
            if all(_same_translated_contour(matching[0][0], item[0],
                                            cfg.contour_flatten_tolerance)
                   for item in matching[1:]):
                matching = [matching[0]]
            else:
                raise ValueError(f'ambiguous DIFFERENT geometry: {len(matching)} '
                                 f'outlines match {length:g}×{width:g}; '
                                 'set contour_layer after inspection')
        if not matching:
            if cfg.allow_shape_size_mismatch and len(closed) == 1:
                matching = closed
            else:
                examples = ', '.join(f'{o.polygon.bounds[2]-o.polygon.bounds[0]:g}×'
                                     f'{o.polygon.bounds[3]-o.polygon.bounds[1]:g}'
                                     for o, _ in scored[:5])
                raise ValueError(f'no contour matching {length:g}×{width:g}; found: {examples}')
        outer, outer_layer = matching[0]
    else:
        closed.sort(key=lambda pair: pair[0].polygon.area, reverse=True)
        outer, outer_layer = closed[0]
        if len(closed) > 1 and not all(outer.polygon.buffer(1e-7).covers(other.polygon)
                                       for other, _ in closed[1:]):
            raise ValueError('several unrelated contours; supply expected dimensions')

    holes = []
    for candidate, layer in closed:
        if candidate is outer or layer != outer_layer:
            continue
        # Do not mistake full-size projected contours for holes on drawing frames.
        if outer.polygon.contains(candidate.polygon):
            holes.append(candidate)
    body = outer.polygon
    for hole in holes:
        body = body.difference(hole.polygon)
    if body.is_empty or body.geom_type != 'Polygon':
        raise ValueError('invalid body after cutting holes')
    return [outer, *holes], body

def rectangle_outline(length: float, width: float):
    points = [(0., 0., 0.), (length, 0., 0.), (length, width, 0.), (0., width, 0.)]
    return [Outline(points, Polygon([(x, y) for x, y, _ in points]))], Polygon([(x, y) for x, y, _ in points])


def shape_size_check(poly: Polygon, length: float, width: float, cfg: Config):
    x0, y0, x1, y1 = poly.bounds
    w, h = x1 - x0, y1 - y0
    error = min(max(abs(w-length), abs(h-width)), max(abs(w-width), abs(h-length)))
    if error > cfg.geometry_tolerance and not cfg.allow_shape_size_mismatch:
        raise ValueError(f"outline {w:g}×{h:g} differs from table {length:g}×{width:g} "
                         f"by {error:g}; check dimensions / units / layer")
    return error


def lookup_shape(part_id: str, shape_dir: Path, project_file: Path):
    """Strict match: name == ID or token ID bounded by non-digits; never guess."""
    candidates = []
    for f in shape_dir.iterdir():
        if not f.is_file() or f.suffix.lower() != ".dxf":
            continue
        if f.resolve() == project_file.resolve():
            continue
        stem = f.stem
        import re
        if re.search(rf"(?<!\d){re.escape(part_id)}(?!\d)", stem):
            candidates.append(f)
    exact = [f for f in candidates if f.stem == part_id]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"no geometry file found for Ш ID={part_id}")
    raise ValueError(f"multiple geometry files for Ш ID={part_id}: " + ", ".join(f.name for f in candidates))
