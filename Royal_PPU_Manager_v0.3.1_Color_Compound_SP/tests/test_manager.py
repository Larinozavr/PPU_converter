from pathlib import Path
import csv
import ezdxf
import pytest
from shapely.geometry import Polygon
from ppu_manager.tables import scan_tables, parse_tables
from ppu_manager.model import Config
from ppu_manager.contours import load_outlines
from ppu_manager.label import label_placement
from ppu_manager.build import generate, scan


def table_doc():
    doc = ezdxf.new('R2013')
    t = doc.blocks.new('SOLEDGE_TABLE')
    rows = [
        (['ID', 'MATERIAL', 'DIMENSION', 'TYPE'], 100),
        (['12345', 'ST 16/20 ППУ', '20x1200x500', '-'], 90),
        (['23456', 'ST 16/20 ППУ', '20x400x300', 'Ш'], 80),
        (['33333', 'STEEL', '5x200x100', '-'], 70),
        (['44444', 'ST 16/20 ППУ', '20x250x100', 'Ш'], 60),
    ]
    for values, y in rows:
        for i, value in enumerate(values):
            t.add_text(value, dxfattribs={'height': 2.5, 'insert': (i*180, y, 0)})
    doc.modelspace().add_blockref('SOLEDGE_TABLE', (25,30))
    return doc


def build_shape(path):
    doc = ezdxf.new('R2013')
    doc.modelspace().add_lwpolyline([
        (0,0,0), (400,0,0), (400,150,0), (200,150,0), (200,300,0), (0,300,0)
    ], format='xyb', close=True)
    doc.saveas(path)


def test_parse_rows():
    doc = table_doc()
    rows = scan_tables(doc, Config())
    parts, errors = parse_tables(rows, Config())
    assert len(parts) == 3, errors
    assert len(errors) == 0
    assert [(p.part_id, p.figure) for p in parts] == [('12345', False), ('23456', True), ('44444', True)]
    assert parts[1].dims == (20, 400, 300)
    assert parts[0].mark == 'ST 16/20'


def test_build_with_missing_figures_is_not_faked(tmp_path):
    src = tmp_path / 'project.dxf'
    out = tmp_path / 'output.dxf'
    table_doc().saveas(src)
    build_shape(tmp_path / '23456.dxf')
    nrows, nfound, created, issues = generate(src, Config(), out)
    assert nfound == 3
    assert not created and len(issues) == 1
    assert '44444' in issues[0].reason
    assert not out.exists()  # never commit a partial DXF


def test_column_mapping_and_strict_id():
    doc = ezdxf.new('R2013')
    t = doc.blocks.new('A')
    for i, value in enumerate(['01234', 'ППУ', 'ST 16/20', '20', '800', '300', 'Ш']):
        t.add_text(value, dxfattribs={'insert': (i*30,0,0), 'height': 2})
    doc.modelspace().add_blockref('A', (0,0))
    cfg = Config(id_column=0, mark_column=2, dimension_columns=[3,4,5], shape_column=6)
    found, errors = parse_tables(scan_tables(doc,cfg),cfg)
    assert not errors
    assert len(found) == 1
    assert found[0].part_id == '01234'
    assert found[0].dims == (20,800,300)


def test_concave_text_frame_stays_inside():
    figure = Polygon([(0,0),(400,0),(400,150),(200,150),(200,300),(0,300)])
    cfg = Config()
    x,y,h = label_placement(figure, ['ST 16/20','20×400×300','23456'],cfg)
    from shapely.geometry import box
    assert h > 0
    assert figure.covers(box(x-len('20×400×300')*.85*h/2, y-4.5*h/2,
                             x+len('20×400×300')*.85*h/2, y+4.5*h/2))


def test_scan_csv(tmp_path):
    doc = table_doc()
    path = tmp_path / 'test.dxf'
    doc.saveas(path)
    rows = scan(path, Config())
    assert len(rows) == 5
    assert not (tmp_path/'scan.csv').exists()


def test_bulge_preserved(tmp_path):
    doc = ezdxf.new('R2013')
    doc.modelspace().add_lwpolyline([(0,0,0), (200,0,0.41421356237),
                                      (300,100,0), (0,100,0)], format='xyb', close=True)
    path = tmp_path/'arc.dxf'
    doc.saveas(path)
    parts, poly = load_outlines(path, Config())
    assert len(parts) == 1
    assert parts[0].points[1][2] == pytest.approx(.41421356237)
    assert poly.area > 0


def test_steel_st3_not_misclassified_as_ppu():
    doc = ezdxf.new('R2013')
    tbl = doc.blocks.new('STEEL')
    for i, v in enumerate(['56789','ST3', '20x100x70']):
        tbl.add_text(v,dxfattribs={'insert':(i*120,0), 'height': 2})
    doc.modelspace().add_blockref('STEEL',(0,0))
    rows=scan_tables(doc,Config())
    parts, errors = parse_tables(rows,Config())
    assert not parts and not errors


def test_figure_size_mismatch_fails_without_rectangle(tmp_path):
    doc = table_doc()
    src=tmp_path/'project.dxf'
    doc.saveas(src)
    shape=ezdxf.new('R2013')
    shape.modelspace().add_lwpolyline([(0,0),(40,0),(40,30),(0,30)], close=True)
    shape.saveas(tmp_path/'23456.dxf')
    nrows, nfound, made, errors=generate(src,Config(),tmp_path/'built.dxf')
    assert not made and len(errors) == 2
    assert not (tmp_path/'built.dxf').exists()
    assert 'no contour matching' in errors[0].reason
