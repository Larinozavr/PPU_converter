"""v1.0.1 regression: never turn a stock sheet into a manufactured part."""
from pathlib import Path
from xml.etree import ElementTree

import ezdxf
import pytest

from ppu_manager.build import generate
from ppu_manager.model import Config
from ppu_manager.tables import scan_tables, parse_tables


def _txt(block, x, y, value):
    block.add_text(str(value), dxfattribs={'insert': (x, y), 'height': 2.5})


def _bom(doc, name, *, full=False, size='1390х220', material='20х2000х2000', qty=1):
    block = doc.blocks.new(name)
    if full:
        for x, text in [(10, 'Обозначение'), (105, 'Материал'),
                        (195, 'Кол'), (240, 'a'), (280, 'b')]:
            _txt(block, x, 30, text)
    _txt(block, 10, 10, f'ППУ 16-20 20 мм {size} ID56798')
    _txt(block, 105, 10, f'ППУ ST 16/20 ({material})')
    _txt(block, 195, 10, qty)
    if full:
        _txt(block, 240, 10, 1390)
        _txt(block, 280, 10, 220)
    doc.modelspace().add_blockref(name, (0, 0))


def test_56798_designation_not_raw_stock_without_ab():
    doc = ezdxf.new('R2013')
    _bom(doc, 'SE', full=False)
    parts, errors = parse_tables(scan_tables(doc, Config()), Config())
    assert errors == []
    assert len(parts) == 1
    assert parts[0].dims == (20, 1390, 220)


def test_duplicate_views_keep_one_correct_part_and_correct_layer(tmp_path):
    doc = ezdxf.new('R2013')
    _bom(doc, 'SE', full=False)
    _bom(doc, 'SE2', full=True)
    source = tmp_path / 'assembly.dxf'
    doc.saveas(source)
    parts, issues = parse_tables(scan_tables(doc, Config()), Config())
    assert not issues
    assert [(p.part_id, p.dims, p.table) for p in parts] == [
        ('56798', (20, 1390, 220), 'SE2#2')]
    output = tmp_path / 'result.dxf'
    _, found, made, issues = generate(source, Config(), output)
    assert found == 1 and len(made) == 1 and issues == []
    result = ezdxf.readfile(output)
    assert len(result.modelspace().query('INSERT[name=="56798"]')) == 1
    contour = result.blocks['56798'].query('LWPOLYLINE')[0]
    points = list(contour.get_points('xy'))
    assert max(p[0] for p in points) == pytest.approx(1390)
    assert max(p[1] for p in points) == pytest.approx(220)
    assert result.blocks['56798'].query('MTEXT')[0].text == 'ST 16/20\\P20x1390x220\\P56798'
    assert len(result.audit().errors) == 0


def test_designation_triple_overrides_stock_and_uses_ab_orientation():
    doc = ezdxf.new('R2013')
    block = doc.blocks.new('SE1')
    for x, t in [(10, 'Обозначение'), (105, 'Материал'),
                 (195, 'Кол'), (240, 'a'), (280, 'b')]:
        _txt(block, x, 30, t)
    for x, v in [(10, 'ППУ ST 25-37 размер 100x630x1390 ID56439'),
                 (105, 'ППУ ST 25/37 (1260x2000x2000)'),
                 (195, 1), (240, 1390), (280, 630)]:
        _txt(block, x, 10, v)
    doc.modelspace().add_blockref('SE1',(0,0))
    parts, errors = parse_tables(scan_tables(doc, Config()), Config())
    assert not errors
    assert len(parts) == 1
    assert parts[0].dims == (100,1390,630)


def test_dimension_disagreement_is_reported_not_manufactured(tmp_path):
    doc = ezdxf.new('R2013')
    _bom(doc, 'SE2', full=True, size='1500x220')
    source = tmp_path / 'disagree.dxf'; doc.saveas(source)
    parts, issues = parse_tables(scan_tables(doc, Config()), Config())
    assert not parts
    assert len(issues) == 1 and 'disagree' in issues[0].reason
    output = tmp_path / 'result.dxf'
    _, found, done, errors = generate(source, Config(), output)
    assert found == 0 and not done and not output.exists()
    assert errors


def test_stock_triple_alone_does_not_become_finished_dimensions():
    doc = ezdxf.new('R2013')
    b = doc.blocks.new('SE')
    _txt(b, 10, 10, 'ППУ ST 16/20 ID44444')
    _txt(b, 105, 10, 'ППУ ST 16/20 (20х2000х2000)')
    doc.modelspace().add_blockref('SE', (0,0))
    parts, errors = parse_tables(scan_tables(doc, Config()),Config())
    assert not parts
    assert len(errors)==1 and 'stock sheet size ignored' in errors[0].reason


def test_conflicting_cross_table_views_are_quarantined():
    doc = ezdxf.new('R2013')
    _bom(doc, 'SE', full=False, size='1390x220')
    _bom(doc, 'SE_bad', full=False, size='1200x220')
    parts, issues = parse_tables(scan_tables(doc, Config()),Config())
    assert not parts
    assert len(issues)==1 and 'conflicting' in issues[0].reason


def test_gem_assets_are_valid_svg_and_selected_by_checkbox_style():
    base = Path(__file__).resolve().parents[1] / 'ppu_manager'
    emerald = base/'assets'/'emerald.svg'
    ruby = base/'assets'/'ruby.svg'
    for svg in (emerald, ruby):
        root=ElementTree.parse(svg).getroot()
        assert root.tag.endswith('svg')
        assert root.attrib['viewBox']=='0 0 32 32'
    gui=(base/'gui.py').read_text(encoding='utf-8')
    assert 'QCheckBox::indicator:checked' in gui and 'emerald.svg' in gui
    assert 'QCheckBox::indicator:unchecked' in gui and 'ruby.svg' in gui
    assert 'self.recursive.setStyleSheet(gem_checkbox_style())' in gui


def test_different_quantities_across_bom_views_require_review():
    doc=ezdxf.new('R2013')
    _bom(doc,'SE',full=False, qty=1)
    _bom(doc,'SE2',full=True, qty=2)
    parts, issues = parse_tables(scan_tables(doc,Config()),Config())
    assert not parts
    assert len(issues)==1 and 'quantity' in issues[0].reason
