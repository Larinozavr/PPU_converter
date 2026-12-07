"""Regression for mixed red/white Solid Edge SP geometry and label rounding."""
from __future__ import annotations
from decimal import Decimal
from pathlib import Path
import pytest
import ezdxf
from ezdxf import bbox
from shapely.geometry import Polygon
from ppu_manager.build import _norm_num,part_label,generate
from ppu_manager.model import Config,Part
from ppu_manager.sp_external import load_sp_external,SP_REFERENCE_LAYER

FIXTURES=Path(__file__).parent/'fixtures_091'

@pytest.mark.parametrize('number,expected',[(500.734,'501'),(355.668,'356'),(229.981,'230'),
                                      (97.1986,'97'),(0.5,'1'),(15.5,'16'),(30,'30')])
def test_whole_mm_is_display_only(number,expected):
    assert _norm_num(number)==expected


def test_part_labels_rounded_not_geometry_modified():
    p=Part('51889','S 20/12',(500.734,1070.0,501.0),False,'T',1,1,'')
    assert part_label(p)==['S 20/12','501x1070x501','51889']
    assert p.dims==(500.734,1070.0,501.0)


def test_mixed_red_and_white_source_is_preserved_as_exact_bulges():
    src=FIXTURES/'СП ID51889.dxf'
    profile=load_sp_external(src,'51889',1070,501,Config())
    review=[o for o in profile.outlines if o.review_only]
    drop=[o for o in profile.outlines if o.reference_only and not o.review_only]
    assert profile.report['compound_review_profiles']==1
    assert len(review)==len(drop)==1
    assert len(review[0].points)==49
    assert len(review[0].source_handles)==49
    assert sum(abs(p[2])>0.001 for p in review[0].points)>=20
    assert review[0].reference_only
    assert not review[0].polygon.is_empty
    # Droplet is placed *within* the compound profile, not 20mm below it.
    container=Polygon(review[0].polygon.exterior)
    assert container.covers(drop[0].polygon)
    assert 'Self-crossing' in profile.report['warnings'][0]


def test_generated_assembly_has_full_reference_and_rounded_mtext(tmp_path):
    src=FIXTURES/'091-45.Т10.150 ID55319.dxf'
    out=tmp_path/'test_PPU.dxf'
    nrows,nparts,created,issues=generate(src,Config(),out,FIXTURES)
    assert not issues and len(created)==3
    d=ezdxf.readfile(out)
    assert not d.audit().errors
    view=[e for e in d.blocks['51889'] if e.dxftype()=='LWPOLYLINE' and e.dxf.layer=='SP_COMPOUND_REVIEW_NOT_FOR_CUT']
    assert len(view)==1 and len(view[0])==49
    assert all(d.layers.get(l).dxf.plot==0 for l in ['SP_COMPOUND_REVIEW_NOT_FOR_CUT', SP_REFERENCE_LAYER])
    label=[e for e in d.blocks['51889'] if e.dxftype()=='MTEXT']
    assert len(label)==1 and '501x1070x501' in label[0].text
    assert '500.734' not in label[0].text
    # The already observed actual profile height remains precise in memory.
    assert next(p for p in created if p.part_id=='51889').dims[0]==pytest.approx(500.734,abs=.001)
