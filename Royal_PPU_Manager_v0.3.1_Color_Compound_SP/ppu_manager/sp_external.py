"""SP drawing out-of-sheet contour layout (v0.3 experimental).

Reads only actual DXF curves. No CAD COM, no invented connecting bridges.
All closed contours completely outside the verified drawing frame survive as
either external outlines or non-machining reference features.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import cos, sin, radians, tan
from pathlib import Path

import ezdxf
from ezdxf import path as dxf_path
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .contours import Outline, _as_outline, _line_arc_outlines, iter_graphics
from .model import Config

SP_REFERENCE_LAYER = 'SP_INTERIOR_REFERENCE_NOT_FOR_CUT'

@dataclass
class ExternalProfile:
    outlines: list[Outline]
    geometry: object
    finished_height: float
    report: dict


def _frame_bounds(graphics, closed, cfg):
    """Identify the actual title-sheet border, not a convenient hardcoded A4 size."""
    if cfg.sp_frame_bounds is not None:
        v = cfg.sp_frame_bounds
        if len(v) != 4 or not all(isinstance(x, (int, float)) for x in v):
            raise ValueError('sp_frame_bounds must be [xmin,ymin,xmax,ymax]')
        a,b,c,d=map(float,v)
        if not (a < c and b < d):
            raise ValueError('sp_frame_bounds are not ordered')
        return Polygon([(a,b),(c,b),(c,d),(a,d)]), 'MANUAL'

    text_points=[]
    for e in graphics:
        if e.dxftype() in ('TEXT','MTEXT'):
            pos=e.dxf.get('insert')
            if pos is not None:
                text_points.append(Point(pos.x,pos.y))

    candidates=[]
    for outline, layer in closed:
        poly=outline.polygon
        x0,y0,x1,y1=poly.bounds
        w,h=x1-x0,y1-y0
        if not (100 < w < 4000 and 90 < h < 4000):
            continue
        # Printed rectangular frame rather than arbitrary part silhouette.
        if poly.area < .997*w*h:
            continue
        if not any(k in layer.casefold() for k in ('стандарт','frame','рамк','border','format')):
            continue
        count=sum(poly.buffer(.5).covers(p) for p in text_points)
        if count >= 4:
            candidates.append((count,poly.area,poly,layer))
    if not candidates:
        raise ValueError('СП: sheet frame not reliably detected; specify sp_frame_bounds; no contours exported')
    candidates.sort(key=lambda item:(item[0],item[1]),reverse=True)
    if len(candidates)>1 and candidates[0][0] == candidates[1][0]:
        raise ValueError('СП: ambiguous drawing frames; set sp_frame_bounds')
    return candidates[0][2],candidates[0][3]


def _outlines_from_doc(graphics,cfg):
    closed=[]
    for e in graphics:
        o=_as_outline(e,cfg.contour_flatten_tolerance)
        if o:
            closed.append((o,e.dxf.get('layer','0')))
    closed.extend(_line_arc_outlines(graphics,cfg.contour_flatten_tolerance,
                                     retain_invalid_preview=True))
    return closed


def _unique_loops(closed, tol):
    """Remove coincident double-exposed rings, NOT translated/nearby copies."""
    result=[]
    for outline, layer in sorted(closed,key=lambda p:-p[0].polygon.area):
        poly=outline.polygon
        if any(abs(poly.area - prior.polygon.area) < .03 and
               max(abs(a-b) for a,b in zip(poly.bounds,prior.polygon.bounds))<.05 and
               poly.hausdorff_distance(prior.polygon)<.05
               for prior,_ in result):
            continue
        result.append((outline,layer))
    return result


def _offset(outline,dx,dy):
    return Outline([(x+dx,y+dy,b) for x,y,b in outline.points],
                   translate(outline.polygon,dx,dy),
                   reference_only=outline.reference_only,closed=outline.closed,
                   review_only=outline.review_only,source_handles=outline.source_handles)


def _entity_open_reference(ent, cfg):
    """As actual open LINE/ARC/curve data, never a generated bridge."""
    kind=ent.dxftype()
    if kind=='LINE':
        s,e=ent.dxf.start,ent.dxf.end
        pts=[(s.x,s.y,0.),(e.x,e.y,0.)]
    elif kind=='ARC':
        c=ent.dxf.center;radius=ent.dxf.radius
        a,b=radians(ent.dxf.start_angle),radians(ent.dxf.end_angle)
        sweep=(ent.dxf.end_angle-ent.dxf.start_angle)%360
        pts=[(c.x+radius*cos(a),c.y+radius*sin(a),tan(radians(sweep)/4)),
             (c.x+radius*cos(b),c.y+radius*sin(b),0.)]
    elif kind=='LWPOLYLINE' and not ent.closed:
        pts=[(float(x),float(y),float(b)) for x,y,b in ent.get_points('xyb')]
    elif kind in ('ELLIPSE','SPLINE'):
        try:
            points=list(dxf_path.make_path(ent).flattening(max(.03,cfg.contour_flatten_tolerance)))
            pts=[(p.x,p.y,0.) for p in points]
        except Exception:
            return None
    else:
        return None
    if len(pts)<2:
        return None
    return pts


def _sample_polyline(pts):
    """Polyline curve in polygon inclusion tests: preserve original DXF on output."""
    scratch=ezdxf.new('R2013')
    ent=scratch.modelspace().add_lwpolyline(pts,format='xyb',close=False)
    try:
        return LineString([(v.x,v.y) for v in dxf_path.make_path(ent).flattening(.15)])
    except Exception:
        return LineString([(x,y) for x,y,_ in pts])


def load_sp_external(path:Path,part_id:str,a:float,b:float,cfg:Config)->ExternalProfile:
    if cfg.sp_stack_gap < 0:
        raise ValueError('sp_stack_gap cannot be negative')
    if not 0 <= cfg.sp_detached_internal_area_ratio <= .05:
        raise ValueError('sp_detached_internal_area_ratio must be 0..0.05')
    doc=ezdxf.readfile(str(path))
    graphics=list(iter_graphics(doc.modelspace()))
    closed=_outlines_from_doc(graphics,cfg)
    frame,frame_layer=_frame_bounds(graphics,closed,cfg)
    eps=max(.01,min(cfg.geometry_tolerance/20,.15))
    external=[]
    for o,layer in closed:
        # Completely outside only. No partial border-crossing silhouettes.
        if o.polygon.distance(frame) > eps:
            external.append((o,layer))
        elif not frame.buffer(eps).covers(o.polygon) and o.polygon.intersects(frame.buffer(eps)):
            raise ValueError(f'СП ID{part_id}: closed contour intersects drawing border; needs review')
    external=_unique_loops(external,cfg.contour_flatten_tolerance)
    if not external:
        raise ValueError(f'СП ID{part_id}: no closed contours outside drawing frame')

    # A parent ring contains its real in-place interior features (holes etc.).
    children={i:[] for i in range(len(external))}
    parents={}
    for i,(o,_) in enumerate(external):
        ancestors=[j for j,(other,_) in enumerate(external)
                   if j!=i and other.polygon.contains(o.polygon)
                   and other.polygon.area > o.polygon.area * 1.0001]
        if ancestors:
            j=min(ancestors,key=lambda j:external[j][0].polygon.area)
            parents[i]=j;children[j].append(i)

    roots=[i for i in range(len(external)) if i not in parents]
    roots.sort(key=lambda i:external[i][0].polygon.area,reverse=True)
    if not roots:
        raise ValueError(f'СП ID{part_id}: no exterior roots')
    primary_area=external[roots[0]][0].polygon.area
    # One remote, very small closed ring can be a missing-bridge interior feature
    # (e.g. ID51889 droplet). It is NOT silently added as a machine cut.
    detached={i for i in roots[1:] if not external[i][0].review_only and
              external[i][0].polygon.area <=
              primary_area*cfg.sp_detached_internal_area_ratio}
    review_roots=[i for i in roots if external[i][0].review_only]
    cut_roots=[i for i in roots if i not in detached and i not in review_roots]
    if not cut_roots:
        raise ValueError(f'СП ID{part_id}: only unsafe self-crossing geometry outside frame; '
                         'no validated cutting profile')
    # Prefer BOM-matching observed width, never invent measured height from stock.
    height_evidence=[]
    for i in cut_roots:
        bounds=external[i][0].polygon.bounds
        w,h=bounds[2]-bounds[0],bounds[3]-bounds[1]
        if min(abs(w-a),abs(w-b)) <= cfg.geometry_tolerance:
            height_evidence.append(h)
    if not height_evidence:
        raise ValueError(f'СП ID{part_id}: no external contour width agrees with BOM a/b; '
                         'cannot label estimated finished height')
    finished_height=min(height_evidence)
    if max(height_evidence)-min(height_evidence)>cfg.geometry_tolerance:
        raise ValueError(f'СП ID{part_id}: conflicting finished-height projections')

    placements={}
    current_top=0.
    # First actual external cutting profiles, then remote detached reference loops.
    for i in cut_roots+review_roots+sorted(detached,key=lambda j:-external[j][0].polygon.area):
        x0,y0,x1,y1=external[i][0].polygon.bounds
        dx=-(x0+x1)/2
        dy=current_top-y1
        placements[i]=(dx,dy)
        current_top=(y0+dy)-cfg.sp_stack_gap

    def root_of(i):
        while i in parents:
            i=parents[i]
        return i

    result=[]
    polygons=[]
    notes=[]
    for i,(original,layer) in enumerate(external):
        root=root_of(i)
        dx,dy=placements[root]
        moved=_offset(original,dx,dy)
        moved.reference_only = (i in parents or root in detached or root in review_roots)
        moved.review_only = (i == root and root in review_roots)
        if not moved.reference_only:
            polygons.append(moved.polygon)
        result.append(moved)
        notes.append({'source_layer':layer,'source_bounds':[round(x,3) for x in original.polygon.bounds],
                      'reference_only':moved.reference_only,'review_only':moved.review_only,'root':root})
    if not polygons:
        raise ValueError(f'СП ID{part_id}: no confirmed cutting contours')

    # Include actually drawn open internal edges of solid profiles; exclude
    # external projections, sheet annotations, and outline-boundary duplicates.
    interior_seen=set()
    closed_component_handles = set().union(
        *(o.source_handles for i,(o,_) in enumerate(external)
          if o.review_only or i in parents)
    )
    open_count=0
    for ent in graphics:
        # Do not reimport 49 original edges of a compound profile as random
        # open dashed strokes: they are already preserved as one exact chain.
        if ent.dxf.get('handle') in closed_component_handles:
            continue
        pts=_entity_open_reference(ent,cfg)
        if pts is None:
            continue
        sample=_sample_polyline(pts)
        if sample.is_empty or sample.length <= .05 or frame.buffer(eps).intersects(sample):
            continue
        for root in cut_roots + review_roots:
            parent_poly=external[root][0].polygon
            if not parent_poly.buffer(eps).covers(sample):
                continue
            # Must contain genuine interior segments rather than duplicates of the boundary.
            if sample.difference(parent_poly.boundary.buffer(eps)).length <= .5:
                continue
            # Closed polygons are handled above; only *open* segments here.
            if ent.dxftype()=='LWPOLYLINE' and ent.closed:
                continue
            sig=(ent.dxftype(), tuple((round(x,3),round(y,3),round(b,4)) for x,y,b in pts))
            if sig in interior_seen:
                break
            interior_seen.add(sig)
            dx,dy=placements[root]
            moved_pts=[(x+dx,y+dy,bulge) for x,y,bulge in pts]
            result.append(Outline(moved_pts,Polygon(),reference_only=True,closed=False))
            open_count+=1
            break

    geometry=unary_union(polygons)
    # Make label placement avoid truly nested reference cutouts, while keeping
    # their DXF layer non-cutting. No bridge or machining geometry is invented.
    for i in parents:
        geometry=geometry.difference(result[i].polygon)
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError(f'СП ID{part_id}: invalid combined exterior geometry')
    report={'mode':'OUTSIDE_SHEET','frame_layer':frame_layer,
            'frame_bounds':list(frame.bounds),'closed_outside':len(external),
            'outer_cut_profiles':len(cut_roots),
            'compound_review_profiles':len(review_roots),
            'nested_reference_loops':len(parents),
            'detached_reference_loops':len(detached),
            'internal_open_segments':open_count,
            'gap_mm':cfg.sp_stack_gap,'geometries':notes,
            'warnings':(['Detached tiny contour classified as reference, not an external cut; verify droplet / missing bridge']
                         if detached else []) +
                        (['Self-crossing compound outline preserved as ORIGINAL LINE/ARC bulges '
                          'on NON-CUT review layer; technologist must approve before cutting.']
                         if review_roots else []) +
                        ['All dashed features are display-only: no machining bridge or cut was created.']}
    return ExternalProfile(result,geometry,finished_height,report)
