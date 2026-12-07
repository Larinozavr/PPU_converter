"""Real DXF regression tests for outside-the-sheet SP geometry (v0.3)."""
from __future__ import annotations
from collections import Counter
from hashlib import sha256
from pathlib import Path
import shutil

import ezdxf
import pytest
from ezdxf import bbox

from ppu_manager.build import batch_generate
from ppu_manager.model import Config
from ppu_manager.sp_external import load_sp_external, SP_REFERENCE_LAYER

ROOT=Path(__file__).resolve().parent/'fixtures_091'
INPUTS={
    '51884':(1200,978,3,0,0),
    '51887':(1155,117,2,0,0),
    '51889':(1070,501,1,2,0),
    '55424':(1010,956,1,0,2),
    '55425':(1010,620,1,0,0),
    '55445':(1425,1010,1,0,3),
}

@pytest.mark.parametrize('part_id',INPUTS)
def test_actual_sp_profile_extracted_without_orthographic_heuristics(part_id):
    a,b,cut,dashed_closed,dashed_open=INPUTS[part_id]
    src=ROOT/f'СП ID{part_id}.dxf'
    checksum=sha256(src.read_bytes()).hexdigest()
    p=load_sp_external(src,part_id,a,b,Config())
    cuts=[x for x in p.outlines if not x.reference_only]
    refs=[x for x in p.outlines if x.reference_only]
    assert (len(cuts),sum(o.closed for o in refs),sum(not o.closed for o in refs))==\
           (cut,dashed_closed,dashed_open)
    assert p.report['frame_bounds']==[5.,5.,292.,205.]
    assert p.finished_height>0
    assert sha256(src.read_bytes()).hexdigest()==checksum
    assert p.geometry.is_valid
    assert p.report['gap_mm']==20


def test_all_outer_profiles_stacked_vertically_and_centred_20mm():
    p=load_sp_external(ROOT/'СП ID51884.dxf','51884',1200,978,Config())
    cut=[o for o in p.outlines if not o.reference_only]
    ranges=sorted((o.polygon.bounds for o in cut),key=lambda b:-b[3])
    for upper,lower in zip(ranges,ranges[1:]):
        assert upper[1]-lower[3]==pytest.approx(20.0,abs=.001)
    for bound in ranges:
        assert (bound[0]+bound[2])/2==pytest.approx(0,abs=.001)
    assert any(abs(b)>1e-4 for o in cut for _,_,b in o.points)  # source curves retained


def test_droplet_stays_visible_but_not_on_cutting_layer(tmp_path):
    folder=tmp_path/'source';folder.mkdir()
    for src in ROOT.glob('*.dxf'):
        if src.is_file() and src.parent == ROOT:
            shutil.copyfile(src,folder/src.name)
    out=tmp_path/'output'
    results=batch_generate(folder,Config(),out)
    assert {r.source.stem:(r.blocks,r.instances)
            for r in results if r.status=='CREATED'} == {
        '091-45.(2)66П ОБ-СБ ID51149':(3,4),
        '091-45.Т10.150 ID55319':(3,3),
        '091-45.Т7.150 ID55455':(4,5)}
    d=ezdxf.readfile(out/'091-45.Т10.150 ID55319_PPU.dxf')
    assert not d.audit().errors
    layer=d.layers.get(SP_REFERENCE_LAYER)
    assert layer.dxf.linetype=='DASHED'
    assert layer.dxf.plot == 0
    sp=d.blocks.get('51889')
    cuts=[e for e in sp if e.dxftype()=='LWPOLYLINE' and e.dxf.layer=='0']
    refs=[e for e in sp if e.dxftype()=='LWPOLYLINE' and e.dxf.layer==SP_REFERENCE_LAYER]
    assert len(cuts)==1 and len(refs)==1 and all(r.closed for r in refs)
    # Two distinct non-cut references: the complete red/white 49-edge view
    # and the detached inner droplet, returned to its correct relative position.
    complex_view=[r for r in sp if r.dxftype()=="LWPOLYLINE" and r.dxf.layer=='SP_COMPOUND_REVIEW_NOT_FOR_CUT']
    droplet=[r for r in refs if r.dxf.layer==SP_REFERENCE_LAYER]
    assert len(complex_view)==1 and len(droplet)==1
    assert len(complex_view[0]) == 49
    assert any(abs(p[2])>.001 for p in complex_view[0].get_points('xyb'))
    assert d.layers.get('SP_COMPOUND_REVIEW_NOT_FOR_CUT').dxf.plot == 0
    assert bbox.extents(complex_view).extmin.x < bbox.extents(droplet).extmin.x
    assert bbox.extents(complex_view).extmax.x > bbox.extents(droplet).extmax.x
    assert bbox.extents(complex_view).extmin.y < bbox.extents(droplet).extmin.y
    assert bbox.extents(complex_view).extmax.y > bbox.extents(droplet).extmax.y
    assert bbox.extents(refs).extmax.y <= bbox.extents(cuts).extmin.y - 19.99
    # The droplet must be included in occupied display extents, not clipped away.
    block_refs=[e for e in d.modelspace().query('INSERT') if e.dxf.name=='51889']
    assert len(block_refs)==1
    assert bbox.extents(block_refs).has_data


def test_reference_strokes_do_not_get_baked_into_cut_polylines():
    p=load_sp_external(ROOT/'СП ID55445.dxf','55445',1425,1010,Config())
    assert len([x for x in p.outlines if not x.reference_only])==1
    assert all(x.reference_only and not x.closed for x in p.outlines[1:])


def test_sheet_frame_is_required_and_not_hardcoded(tmp_path):
    d=ezdxf.new('R2013');m=d.modelspace()
    m.add_lwpolyline([(700,300),(900,300),(900,400),(700,400)],close=True)
    fn=tmp_path/'no_frame.dxf';d.saveas(fn)
    with pytest.raises(ValueError,match='frame not reliably detected'):
        load_sp_external(fn,'1',200,100,Config())
    p=load_sp_external(fn,'1',200,100,Config(sp_frame_bounds=[0,0,300,200]))
    assert p.report['frame_layer']=='MANUAL'
    assert p.report['outer_cut_profiles']==1


def test_frame_crossing_is_error_not_cut(tmp_path):
    d=ezdxf.new('R2013');m=d.modelspace()
    for i in range(5):
        m.add_text('TEST'+str(i),dxfattribs={'insert':(15+i*15,15)})
    m.add_lwpolyline([(5,5),(292,5),(292,205),(5,205)],close=True,
                     dxfattribs={'layer':'Стандарт'})
    m.add_lwpolyline([(275,180),(350,180),(350,255),(275,255)],close=True)
    fn=tmp_path/'overlap.dxf';d.saveas(fn)
    with pytest.raises(ValueError,match='intersects drawing border'):
        load_sp_external(fn,'1',75,75,Config())


def test_tolerances_and_legacy_switch():
    with pytest.raises(ValueError,match='cannot be negative'):
        load_sp_external(ROOT/'СП ID55425.dxf','55425',1010,620,
                         Config(sp_stack_gap=-1))
    with pytest.raises(ValueError,match='area_ratio'):
        load_sp_external(ROOT/'СП ID55425.dxf','55425',1010,620,
                         Config(sp_detached_internal_area_ratio=0.5))
