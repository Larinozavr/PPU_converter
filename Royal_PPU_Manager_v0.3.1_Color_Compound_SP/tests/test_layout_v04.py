"""Acceptance tests for v0.4: ID, framing, centering, clean files, batch."""
from collections import Counter
from hashlib import sha256

import ezdxf
import pytest

from ppu_manager.build import batch_generate, generate
from ppu_manager.model import Config
from test_solid_edge_realistic import make_bom, make_shape, add_text


def contour_bounds(doc, ref):
    verts = [p for c in doc.blocks[ref.dxf.name].query('LWPOLYLINE')
             for p in c.get_points('xy')]
    px = ref.dxf.insert.x
    py = ref.dxf.insert.y
    return min(x+px for x, _ in verts), min(y+py for _,y in verts), \
           max(x+px for x, _ in verts), max(y+py for _,y in verts)


def real_fixture(tmp_path):
    source = tmp_path / 'SE_assembly.dxf'
    make_bom(source)
    make_shape(tmp_path / 'ППУ 50 мм ID51744.dxf')
    return source


def test_only_parts_frame_centered_ID_no_csv_and_original_intact(tmp_path):
    source = real_fixture(tmp_path)
    original_hash = sha256(source.read_bytes()).hexdigest()
    output = tmp_path / 'result.dxf'
    rows, parts, made, errors = generate(source, Config(layer_mode='zero'), output)
    assert rows > 5 and parts == 4 and len(made) == 4 and not errors
    assert sha256(source.read_bytes()).hexdigest() == original_hash
    assert not list(tmp_path.glob('*.csv'))

    doc = ezdxf.readfile(output)
    model = list(doc.modelspace())
    refs = [e for e in model if e.dxftype() == 'INSERT']
    frame = [e for e in model if e.dxftype() == 'LWPOLYLINE']
    assert len(model) == 10  # 6 INSERT + frame + title + 2 separators
    assert len(refs) == 6 and len(frame) == 1
    assert Counter(e.dxf.name for e in refs) == {'51572':2,'51744':1,'56636':1,'56641':2}
    assert frame[0].closed
    assert 'SE1' not in doc.blocks
    assert doc.layers.get('0').dxf.color == 7
    assert all(e.dxf.color == 256 for e in model)
    assert all(e.dxf.layer == '0' for e in refs)
    assert frame[0].dxf.layer == 'Узел_сборка_комплектация'
    for name in ('51572', '51744', '56636', '56641'):
        entities = list(doc.blocks[name])
        assert [e.dxftype() for e in entities] == ['LWPOLYLINE', 'MTEXT']
        assert all(e.dxf.layer == '0' and e.dxf.color == 256 for e in entities)
    assert len(doc.blocks['51744'].query('LWPOLYLINE')[0]) == 8

    fw = [p[0] for p in frame[0].get_points('xy')]
    fh = [p[1] for p in frame[0].get_points('xy')]
    width, height = max(fw), max(fh)
    bounds = [contour_bounds(doc, r) for r in refs]
    assert min(fw) == 0 and min(fh) == 0
    assert max(b[2] for b in bounds) == pytest.approx(width-20)
    assert min(b[0] for b in bounds) == pytest.approx(20)
    assert height-20-bounds[0][3] >= 40  # adaptive heading area
    assert bounds[-1][1] == pytest.approx(20)
    assert all((b[0]+b[2])/2 == pytest.approx(width/2) for b in bounds)
    assert [a[1]-b[3] for a,b in zip(bounds,bounds[1:])] == pytest.approx([20,20,20,20,20])
    assert not doc.audit().errors


def test_nondefault_frame_margin_and_gap(tmp_path):
    source = real_fixture(tmp_path)
    out = tmp_path / 'non_default.dxf'
    generate(source, Config(frame_margin=47.5, vertical_gap=33), out)
    doc = ezdxf.readfile(out)
    frame = list(doc.modelspace().query('LWPOLYLINE'))[0]
    width = max(p[0] for p in frame.get_points('xy'))
    height = max(p[1] for p in frame.get_points('xy'))
    bounds = [contour_bounds(doc,r) for r in doc.modelspace().query('INSERT')]
    assert height-47.5-bounds[0][3] >= 40  # adaptive heading area
    assert bounds[-1][1] == pytest.approx(47.5)
    assert max(b[2] for b in bounds) == pytest.approx(width-47.5)
    assert [a[1]-b[3] for a,b in zip(bounds,bounds[1:])] == pytest.approx([33,33,33,33,20])


def test_duplicate_id_reuses_block_but_conflicts_are_reported(tmp_path):
    source = real_fixture(tmp_path)
    doc = ezdxf.readfile(source)
    block = doc.blocks['SE1']
    # Same 51572 in another BOM line: should create one BLOCK with 3 refs total.
    for x, value in [(253, '17'), (262,'ППУ 16-20 20 мм 295х115 ID51572'),
                     (338,'ППУ ST 16/20 (20х2000х2000)'), (417,'1'), (440,'295'), (465,'115')]:
        add_text(block,x,222,value)
    # Conflicting data for same ID. Should be rejected instead of naming it 51572_02.
    for x, value in [(253,'18'),(262,'ППУ 16-20 20 мм 350х115 ID51572'),
                     (338,'ППУ ST 16/20 (20х2000х2000)'), (417,'1'), (440,'350'), (465,'115')]:
        add_text(block,x,214,value)
    doc.saveas(source)
    out = tmp_path / 'dupes.dxf'
    _nrows, _nparts, created, issues = generate(source, Config(layer_mode='zero'), out)
    assert not created
    assert len(issues) == 1 and 'conflicting' in issues[0].reason
    assert not out.exists()  # fail closed: no partial DXF


def test_batch_nested_project_skips_shape_and_output_reentry_and_no_csv(tmp_path):
    root = tmp_path / 'source'
    nested = root / 'job_2'
    nested.mkdir(parents=True)
    source1 = real_fixture(root)
    source2 = nested / 'another_bom.dxf'
    make_bom(source2)
    make_shape(nested / 'shaped ID51744.dxf')
    output_dir = root / '_PPU_output'
    results = batch_generate(root, Config(layer_mode='zero'), output_dir)
    assert sum(r.status == 'CREATED' for r in results) == 2
    assert sum(r.status == 'SKIPPED' for r in results) == 2
    assert all(r.blocks == 4 and r.instances == 6 for r in results if r.status=='CREATED')
    assert (output_dir / 'SE_assembly_PPU.dxf').exists()
    assert (output_dir / 'job_2' / 'another_bom_PPU.dxf').exists()
    assert not list(root.rglob('*.csv'))
    second = batch_generate(root, Config(layer_mode='zero'), output_dir)
    assert sum(r.status == 'EXISTS' for r in second) == 2
    assert sum(r.status == 'SKIPPED' for r in second) == 2
    assert len(second) == 4  # output files were not processed as new source projects


def test_missing_shape_no_rectangle_and_batch_partial(tmp_path):
    source = tmp_path / 'project.dxf'
    make_bom(source)
    records = batch_generate(tmp_path, Config(layer_mode='zero'))
    assert len(records) == 1 and records[0].status == 'ERROR'
    assert records[0].blocks == 0 and records[0].instances == 0
    assert any('51744' in message for message in records[0].issues)
    assert not (tmp_path/'_PPU_output'/'project_PPU.dxf').exists()


def test_invalid_geometry_no_created_output(tmp_path):
    source = real_fixture(tmp_path)
    doc = ezdxf.readfile(source)
    # Remove valid sheet rows and retain only the figured row.
    block = doc.blocks['SE1']
    for entity in list(block):
        if entity.dxftype() == 'TEXT' and entity.dxf.insert.y in (270,246,238):
            block.delete_entity(entity)
    doc.saveas(source)
    (tmp_path/'ППУ 50 мм ID51744.dxf').unlink()
    out = tmp_path / 'none.dxf'
    _rows, parts, made, issues = generate(source, Config(layer_mode='zero'), out)
    assert parts == 1 and not made and issues
    assert not out.exists()


def test_legacy_bom_batch_headers_russian(tmp_path):
    from pathlib import Path
    example = Path(__file__).resolve().parents[1] / 'examples'
    import shutil
    shutil.copy(example / 'demo_export.dxf', tmp_path / 'demo_export.dxf')
    shutil.copy(example / '00013.dxf', tmp_path / '00013.dxf')
    results = batch_generate(tmp_path, Config(layer_mode='zero'))
    assert sum(r.status == 'CREATED' for r in results) == 1
    doc = ezdxf.readfile(tmp_path / '_PPU_output' / 'demo_export_PPU.dxf')
    assert {e.dxf.name for e in doc.modelspace().query('INSERT')} == {'00012','00013'}
