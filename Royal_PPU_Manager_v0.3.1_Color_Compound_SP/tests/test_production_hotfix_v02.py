"""v0.2 production regressions: user-provided Platform 091 files and future-grade parser."""
from pathlib import Path
from hashlib import sha256
import shutil

import ezdxf
import pytest

from ppu_manager.build import batch_generate
from ppu_manager.contours import load_outlines
from ppu_manager.layers import material_layer
from ppu_manager.model import Config, Part, TableRow, Cell
from ppu_manager.tables import parse_row, parse_tables, scan_tables
from ppu_manager.sp_shapes import load_sp_profile

ROOT = Path(__file__).resolve().parent / 'fixtures_091'


@pytest.mark.parametrize('family,one,two',[('EHR','35','12'),('EL','25','45'),
    ('HR','30','20'),('HS','25','20'),('LR','40','20'),('S','20','12'),
    ('ST','16','20'),('VE','35','08'),('NEWPU','42','17')])
def test_future_and_known_grades_without_a_closed_enum(family,one,two):
    cells=[Cell('ППУ 20 мм 400х200 ID45678',0,0,2),
           Cell(f'ППУ {family} {one}/{two} (20х2000х2000)',100,0,2),
           Cell('1',200,0,2),Cell('400',250,0,2),Cell('200',290,0,2)]
    part=parse_row(TableRow('BOM',1,1,cells),Config(),{'a':250,'b':290,'qty':200})
    assert part.mark==f'{family} {one}/{two}'
    layer,attributes,warning=material_layer(part,Config(),{})
    assert layer==f'{family} {one}_{two} s20'
    assert attributes['aci_color']==7 and warning  # unknown layer => neutral, not guessed color


def test_colored_and_pg_variants_cannot_collide():
    def parse(stock):
        cells=[Cell('ППУ 40 мм 400х200 ID99999',0,0,2),Cell(stock,100,0,2),
               Cell('1',200,0,2),Cell('400',250,0,2),Cell('200',290,0,2)]
        return parse_row(TableRow('SE',1,1,cells),Config(),{'a':250,'b':290,'qty':200})
    plain=parse('ППУ ST 30/40 (1250х2000х2000)')
    blue=parse('ППУ ST 30/40 (1250х1620х2000) голубой Т-6280')
    gray=parse('ППУ LR 40/20 (720х1260х2000) серый')
    pg=parse('ППУ LR 45/09 (700х1240х2000) PG')
    assert [x.material_variant for x in (plain,blue,gray,pg)]==['','голубой Т-6280','серый','PG']
    assert material_layer(plain,Config(),{})[0]!=material_layer(blue,Config(),{})[0]
    assert material_layer(blue,Config(),{})[0].endswith('голубой_Т-6280')


def test_stock_wire_en_standard_is_not_foam():
    cells=[Cell('Змейка пружинная 3,8 мм L=545 мм',10,0,2),
           Cell('Проволока 3,8 мм SH-Z DIN EN 10270-1',100,0,2),Cell('10',200,0,2)]
    assert parse_row(TableRow('SE',1,1,cells),Config()) is None


def test_real_assembly_materials_and_duplicate_compact_bom():
    for assembly,expected in [
        ('091-45.(2)66П ОБ-СБ ID51149.dxf',{'51884':'S 20/12','51887':'S 20/12','51960':'ST 16/20'}),
        ('091-45.Т10.150 ID55319.dxf',{'51889':'S 20/12','55424':'S 30/30','55425':'S 30/30'}),
        ('091-45.Т7.150 ID55455.dxf',{'51889':'S 20/12','55425':'S 30/30','55445':'S 30/30','55442':'ST 16/20'})
    ]:
        doc=ezdxf.readfile(ROOT/assembly)
        parts, issues = parse_tables(scan_tables(doc,Config()),Config())
        assert not issues, [(e.table,e.row,e.reason) for e in issues]
        assert {p.part_id:p.mark for p in parts}==expected


def test_id51960_exact_duplicate_two_layers_is_one_real_arc_shape():
    outlines,poly=load_outlines(ROOT/'ППУ 16-20 30 мм 245х150 ID51960.dxf',
                                Config(),expected_dimensions=(245,150))
    assert len(outlines)==1
    assert len(outlines[0].points)==5
    assert sum(abs(p[2])>1e-4 for p in outlines[0].points)>=2
    assert not poly.is_empty


def test_two_distinct_equal_bbox_shapes_are_still_ambiguous(tmp_path):
    doc=ezdxf.new('R2013')
    doc.modelspace().add_lwpolyline([(0,0),(100,0),(100,100),(0,100)],close=True)
    doc.modelspace().add_lwpolyline([(150,0),(250,0),(250,100),(200,90),(150,100)],close=True)
    path=tmp_path/'shapes.dxf'; doc.saveas(path)
    with pytest.raises(ValueError,match='ambiguous DIFFERENT geometry'):
        load_outlines(path,Config(),expected_dimensions=(100,100))


@pytest.mark.parametrize('part_id,a,b,height,layer',[('51884',1200,978,155.648,'0'),
    ('51887',1155,117,97.199,'основная'),('55445',1425,1010,355.668,'основная')])
def test_auto_sp_respects_real_curved_and_cross_layer_views(part_id,a,b,height,layer):
    outlines,poly,h,got=load_sp_profile(ROOT/f'СП ID{part_id}.dxf',part_id,a,b,Config())
    assert h==pytest.approx(height,abs=1.0)
    assert got==layer and len(outlines)==1 and len(outlines[0].points)>4
    assert abs(poly.bounds[2]-poly.bounds[0]-a)<=3


@pytest.mark.parametrize('part_id,a,b',[('55424',1010,956),('55425',1010,620),('51889',1070,501)])
def test_unreviewed_projections_never_automanufactured(part_id,a,b):
    with pytest.raises(ValueError,match='front profile|side view'):
        load_sp_profile(ROOT/f'СП ID{part_id}.dxf',part_id,a,b,Config())


@pytest.mark.parametrize('part_id,a,b,axis,height,layer',[('55424',1010,956,'b',355.668,'основная'),
    ('55425',1010,620,'b',230.,'основная'),('51889',1070,501,'a',500.734,'*')])
def test_explicit_reviewed_view_requires_source_hash(part_id,a,b,axis,height,layer):
    source=ROOT/f'СП ID{part_id}.dxf'
    data={'approved':True,'source_sha256':sha256(source.read_bytes()).hexdigest(),
          'view_axis':axis,'finished_height_mm':height,'layer':layer}
    cfg=Config(sp_reviewed_profiles={part_id:data})
    outlines,poly,measured,got=load_sp_profile(source,part_id,a,b,cfg)
    assert len(outlines)==1 and abs(measured-height)<=1
    assert '[REVIEWED' in got
    data['source_sha256']='0'*64
    with pytest.raises(ValueError,match='source DXF changed'):
        load_sp_profile(source,part_id,a,b,cfg)
    data['approved']=False
    with pytest.raises(ValueError,match='front profile|side view'):
        load_sp_profile(source,part_id,a,b,cfg)


def _fixture_folder(tmp_path):
    d=tmp_path/'drawings'; d.mkdir()
    for p in ROOT.glob('*.dxf'):
        shutil.copyfile(p,d/p.name)
    return d


def test_real_batch_default_safe_no_partial_production_files(tmp_path):
    source=_fixture_folder(tmp_path)
    dst=tmp_path/'output'
    results=batch_generate(source,Config(),dst)
    by_name={x.source.stem:x for x in results}
    first=by_name['091-45.(2)66П ОБ-СБ ID51149']
    assert first.status=='CREATED' and (first.blocks,first.instances)==(3,4)
    assert by_name['091-45.Т10.150 ID55319'].status=='CREATED'
    assert by_name['091-45.Т7.150 ID55455'].status=='CREATED'
    assert (dst/'091-45.Т10.150 ID55319_PPU.dxf').exists()
    assert (dst/'091-45.Т7.150 ID55455_PPU.dxf').exists()
    ready=ezdxf.readfile(dst/'091-45.(2)66П ОБ-СБ ID51149_PPU.dxf')
    assert not ready.audit().errors
    assert {x.dxf.name for x in ready.modelspace().query('INSERT')}=={'51884','51887','51960'}


def test_after_technologist_review_every_user_fixture_builds(tmp_path):
    source=_fixture_folder(tmp_path)
    manual={}
    for ident,axis,height,layer in [('55424','b',355.668,'основная'),
                                    ('55425','b',230.0,'основная'),
                                    ('51889','a',500.734,'*')]:
        f=source/f'СП ID{ident}.dxf'
        manual[ident]={'approved':True,'source_sha256':sha256(f.read_bytes()).hexdigest(),
                       'view_axis':axis,'finished_height_mm':height,'layer':layer}
    results=batch_generate(source,Config(sp_reviewed_profiles=manual),tmp_path/'approved_output')
    stats={x.source.stem:(x.status,x.blocks,x.instances) for x in results
           if x.source.name.startswith('091-')}
    assert stats=={'091-45.(2)66П ОБ-СБ ID51149':('CREATED',3,4),
                   '091-45.Т10.150 ID55319':('CREATED',3,3),
                   '091-45.Т7.150 ID55455':('CREATED',4,5)}


def test_stale_partial_existing_dxf_is_identified_and_left_untouched(tmp_path):
    source=_fixture_folder(tmp_path)
    dst=tmp_path/'output';dst.mkdir()
    old=ROOT/'_PPU_output'/'091-45.Т7.150 ID55455_PPU.dxf'
    out=dst/old.name
    shutil.copyfile(old,out)
    before=sha256(out.read_bytes()).hexdigest()
    results=batch_generate(source,Config(),dst)
    stale=next(x for x in results if x.source.name=='091-45.Т7.150 ID55455.dxf')
    assert stale.status=='STALE' and (stale.blocks,stale.instances)==(2,3)
    assert any('counts' in e.lower() for e in stale.issues)
    assert sha256(out.read_bytes()).hexdigest()==before
