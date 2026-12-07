"""Checks against the user's unmodified Solid Edge СП ID55013 DXF."""
from pathlib import Path
from shutil import copyfile
import ezdxf
import pytest
from ppu_manager.model import Config
from ppu_manager.sp_shapes import load_sp_profile
from ppu_manager.build import generate, batch_generate
from test_materials_v05 import bom_with_photographed_rows

# This bundled test fixture is an exact copy of the user's supplied DXF.
ORIGINAL = Path(__file__).resolve().parents[1]/'examples'/'СП ID55013.dxf'


def test_sp_scaled_thumbnail_ignored_and_orthographic_views_validated():
    loops, poly, h, layer = load_sp_profile(ORIGINAL,'55013',1275,630,Config())
    assert layer=='СП_ID55013'
    assert len(loops)==1
    assert len(loops[0].points)==12
    assert h==pytest.approx(168,abs=.01)
    assert poly.bounds[2]-poly.bounds[0]==pytest.approx(1275,abs=.01)
    assert any(abs(p[2])>.1 for p in loops[0].points)  # arcs preserved


def test_sp_from_actual_dxf_generates_clean_identification_block(tmp_path):
    source=tmp_path/'Assembly.dxf'
    shape=tmp_path/'СП ID55013.dxf'
    copyfile(ORIGINAL,shape)
    bom_with_photographed_rows(source)
    result=tmp_path/'output.dxf'
    _rows, count, made, issues=generate(source,Config(layer_mode='zero'),result)
    assert count==2 and not issues
    assert {p.part_id for p in made} == {'54968','55013'}
    sp=next(p for p in made if p.part_id=='55013')
    assert sp.dims==pytest.approx((168,1275,630),abs=.01)
    assert sp.stock_dimensions==(1250,1380,2000)
    assert '2D' in sp.warning
    d=ezdxf.readfile(result)
    msp=list(d.modelspace())
    assert len(msp)==6  # two INSERTs, frame, title, header and grade separators
    assert {e.dxf.name for e in d.modelspace().query('INSERT')}=={'54968','55013'}
    block=d.blocks['55013']
    assert [e.dxftype() for e in block]==['LWPOLYLINE','MTEXT']
    assert block.query('MTEXT')[0].text=='ST 30/40\\P168x1275x630\\P55013'
    outline=block.query('LWPOLYLINE')[0]
    assert len(outline)==12 and outline.closed
    assert any(abs(p[2])>.1 for p in outline.get_points('xyb'))
    assert all(e.dxf.color==256 for e in [*msp,*block])
    assert all(e.dxf.layer=='0' for e in block)
    assert not d.audit().errors


def test_sp_rejected_without_matching_second_projection(tmp_path):
    altered=tmp_path/'СП ID55013.dxf'
    doc=ezdxf.readfile(ORIGINAL)
    for e in list(doc.modelspace()):
        if (e.dxf.layer=='СП_ID55013' and e.dxftype()=='LINE'
            and e.dxf.start.x>1800 and e.dxf.end.x>1800):
            doc.modelspace().delete_entity(e)
    doc.saveas(altered)
    with pytest.raises(ValueError, match='rectangular side view'):
        load_sp_profile(altered,'55013',1275,630,Config())


def test_sp_mismatched_bom_dimension_fails_closed():
    with pytest.raises(ValueError,match='side view'):
        load_sp_profile(ORIGINAL,'55013',1275,640,Config())
    with pytest.raises(ValueError,match='front profile'):
        load_sp_profile(ORIGINAL,'55013',1300,630,Config())


def test_batch_handles_real_sp_and_does_not_process_its_drawing(tmp_path):
    src=tmp_path/'Assembly.dxf'
    bom_with_photographed_rows(src,include_sheet=False)
    copyfile(ORIGINAL,tmp_path/'СП ID55013.dxf')
    results=batch_generate(tmp_path,Config())
    assert [(r.source.name,r.status) for r in results] == [('Assembly.dxf','CREATED'),('СП ID55013.dxf','SKIPPED')]
    d=ezdxf.readfile(tmp_path/'_PPU_output'/'Assembly_PPU.dxf')
    assert len(d.modelspace().query('INSERT'))==1
    assert d.blocks['55013'].query('MTEXT')[0].text=='ST 30/40\\P168x1275x630\\P55013'
