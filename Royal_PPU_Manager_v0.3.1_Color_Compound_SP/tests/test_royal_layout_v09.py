"""Acceptance tests for sorting, source stamp, frame, separators and safety."""
from pathlib import Path
import shutil
import zipfile

import ezdxf
import pytest

from ppu_manager.build import generate, batch_generate
from ppu_manager.layout import FRAME_LAYER, SEPARATOR_LAYER, assembly_name
from ppu_manager.model import Config
from test_size_layer_v08 import make_spec


def _setup(path):
    make_spec(path, [
        ('ППУ ST 25/37 30 мм 100x100 ID903', 'ППУ ST 25/37 (30x2000x2000)',1,100,100),
        ('ППУ ST 16/20 20 мм 100x100 ID902', 'ППУ ST 16/20 (20x2000x2000)',1,100,100),
        ('ППУ ST 25/37 20 мм 100x100 ID901', 'ППУ ST 25/37 (20x2000x2000)',1,100,100),
        ('ППУ ST 16/20 10 мм 100x100 ID900', 'ППУ ST 16/20 (10x2000x2000)',2,100,100),
        ('ППУ ST 16/20 размер 120x100x100 ID904', 'ППУ ST 16/20 (120x2000x2000)',1,100,100),
    ])
    doc = ezdxf.readfile(path)
    stamp = doc.blocks.new('SEANNOT_GROUP4')
    stamp.add_text('1056-14.Кбм 90х200.120 ID56744',
                   dxfattribs={'insert':(0,0), 'height':2.5})
    doc.modelspace().add_blockref('SEANNOT_GROUP4',(0,0))
    doc.saveas(path)


def _bbox(doc, ins):
    poly = doc.blocks[ins.dxf.name].query('LWPOLYLINE')[0]
    xs=[p[0]+ins.dxf.insert.x for p in poly.get_points('xy')]
    ys=[p[1]+ins.dxf.insert.y for p in poly.get_points('xy')]
    return min(xs), min(ys), max(xs), max(ys)


def test_royal_grouping_stamp_and_layer_contract(tmp_path):
    source=tmp_path/'input.dxf'; _setup(source)
    output=tmp_path/'result.dxf'
    nrows,nparts,made,issues=generate(source,Config(),output)
    assert not issues and nparts==5
    d=ezdxf.readfile(output)
    msp=d.modelspace()
    refs=list(msp.query('INSERT'))
    assert [r.dxf.name for r in refs]==['900','900','902','901','903','904']
    assert [r.dxf.layer for r in refs]==[
        'ST 16_20 s10','ST 16_20 s10','ST 16_20 s20',
        'ST 25_37 s20','ST 25_37 s30','Размерный ППУ']
    assert d.layers.get(FRAME_LAYER).dxf.color==150
    assert d.layers.get(FRAME_LAYER).dxf.linetype.upper()=='DASHED'
    assert d.layers.get(SEPARATOR_LAYER).dxf.color==1
    assert d.layers.get(SEPARATOR_LAYER).dxf.linetype.upper()=='DASHDOT'
    frame=list(msp.query('LWPOLYLINE'))
    assert len(frame)==1 and frame[0].dxf.layer==FRAME_LAYER
    mt=list(msp.query('TEXT'))
    assert len(mt)==1 and mt[0].dxf.layer=='0' and mt[0].dxf.color==256
    assert mt[0].dxf.text=='1056-14.Кбм 90х200.120 ID56744'
    lines=list(msp.query('LINE'))
    assert len(lines)==5  # header + 4 group changes
    assert all(x.dxf.layer==SEPARATOR_LAYER and x.dxf.color==256 for x in lines)
    # same material / same thickness 20 mm, each subsequent boundary larger
    bounds=[_bbox(d,ref) for ref in refs]
    gaps=[a[1]-b[3] for a,b in zip(bounds,bounds[1:])]
    assert gaps==pytest.approx([20,20,20,20,20])
    center=d.modelspace().query('LWPOLYLINE')[0].get_points('xy')
    cx=(max(p[0] for p in center)+min(p[0] for p in center))/2
    assert all((box[0]+box[2])/2==pytest.approx(cx) for box in bounds)
    assert all(e.dxf.layer=='0' and e.dxf.color==256
               for name in ['900','901','902','903','904'] for e in d.blocks[name])
    assert not d.audit().errors


def test_stamp_preferred_over_filename_and_no_source_objects(tmp_path):
    source=tmp_path/'WRONG_FILE_NAME.dxf'; _setup(source)
    output=tmp_path/'out.dxf'
    generate(source,Config(),output)
    doc=ezdxf.readfile(output)
    assert doc.modelspace().query('TEXT')[0].dxf.text.endswith('ID56744')
    assert 'SEANNOT_GROUP4' not in doc.blocks
    assert 'SE1' not in doc.blocks
    assert all(e.dxf.layer in {'ST 16_20 s10','ST 16_20 s20','ST 25_37 s20',
                                'ST 25_37 s30','Размерный ППУ','0',FRAME_LAYER,SEPARATOR_LAYER}
               for e in doc.modelspace())
    assert not list(tmp_path.glob('*.csv'))


def test_fallback_filename_and_warning_when_no_stamp(tmp_path):
    s=tmp_path/'Сборка_без_штампа.dxf'
    make_spec(s,[('ППУ ST 16/20 20 мм 100x100 ID123','ППУ ST 16/20 (20x2000x2000)',1,100,100)])
    out=tmp_path/'out.dxf'
    _,_,made,issues=generate(s,Config(),out)
    assert not issues and len(made)==1
    assert 'имя файла' in made[0].warning
    assert ezdxf.readfile(out).modelspace().query('TEXT')[0].dxf.text=='Сборка_без_штампа'


def test_custom_reference_frame_and_separator_color(tmp_path):
    s=tmp_path/'source.dxf'; _setup(s)
    template=tmp_path/'reference.dxf'
    d=ezdxf.new('R2013',setup=True)
    d.layers.new(FRAME_LAYER,dxfattribs={'color':99,'linetype':'DASHED'})
    d.layers.new(SEPARATOR_LAYER,dxfattribs={'color':35,'linetype':'DASHDOT'})
    d.layers.new('ST 16_20 s10',dxfattribs={'color':56})
    d.saveas(template)
    result=tmp_path/'result.dxf'
    generate(s,Config(layer_template=str(template)),result)
    d=ezdxf.readfile(result)
    assert d.layers.get(FRAME_LAYER).dxf.color==99
    assert d.layers.get(SEPARATOR_LAYER).dxf.color==35
    assert d.layers.get('ST 16_20 s10').dxf.color==56
    assert not d.audit().errors


def test_batch_sorting_title_and_no_reports(tmp_path):
    for sub in ('job1','job2'):
        folder=tmp_path/sub;folder.mkdir()
        _setup(folder/'bom.dxf')
    results=batch_generate(tmp_path,Config())
    assert [r.status for r in results]==['CREATED','CREATED']
    for sub in ('job1','job2'):
        doc=ezdxf.readfile(tmp_path/'_PPU_output'/sub/'bom_PPU.dxf')
        assert doc.modelspace().query('TEXT')[0].dxf.text.endswith('ID56744')
        assert [x.dxf.name for x in doc.modelspace().query('INSERT')]==['900','900','902','901','903','904']
    assert not list(tmp_path.rglob('*.csv'))


