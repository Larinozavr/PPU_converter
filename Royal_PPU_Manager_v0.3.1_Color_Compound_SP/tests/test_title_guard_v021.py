"""Regression for real P45 source: unrelated SEANNOT_GROUP titles are not BOM names."""
from pathlib import Path
import ezdxf
from ppu_manager.layout import assembly_name
from ppu_manager.build import generate
from ppu_manager.model import Config

FIXTURE_DIR = Path(__file__).resolve().parent / 'fixtures_091'
REAL_NAME = '091-45.(2)66П ОБ-СБ ID51149'


def test_real_dxf_title_does_not_become_washer():
    source = FIXTURE_DIR / (REAL_NAME + '.dxf')
    doc = ezdxf.readfile(source)
    name, trusted = assembly_name(doc, source)
    assert name == REAL_NAME
    assert trusted
    assert 'Шайба' not in name


def test_real_full_dxf_generation_has_correct_title_and_parts(tmp_path):
    source = FIXTURE_DIR / (REAL_NAME + '.dxf')
    dest = tmp_path / 'fixed_PPU.dxf'
    count, n_parts, parts, issues = generate(source, Config(), dest, FIXTURE_DIR)
    assert not issues
    assert dest.exists()
    doc = ezdxf.readfile(dest)
    assert not doc.audit().errors
    assert [e.dxf.text for e in doc.modelspace().query('TEXT')] == [REAL_NAME]
    assert {e.dxf.name for e in doc.modelspace().query('INSERT')} == {'51884', '51887', '51960'}
    assert len(doc.modelspace().query('INSERT')) == 4


def test_annotated_title_cannot_override_named_source_with_different_id(tmp_path):
    source = tmp_path / 'Сборка ID51149.dxf'
    doc = ezdxf.new('R2013')
    block = doc.blocks.new('SEANNOT_GROUP1')
    block.add_text('Наименование сборки: Деталь ID49910', dxfattribs={'insert': (0, 0), 'height': 2})
    doc.modelspace().add_blockref('SEANNOT_GROUP1', (0, 0))
    doc.saveas(source)
    title, from_stamp = assembly_name(doc, source)
    assert title == 'Сборка ID51149'
    assert not from_stamp


def test_generic_filename_still_uses_known_stamp(tmp_path):
    source = tmp_path / 'input.dxf'
    doc = ezdxf.new('R2013')
    block = doc.blocks.new('SEANNOT_GROUP4')
    block.add_text('1056-14.Кбм 90х200.120 ID56744', dxfattribs={'insert': (0,0), 'height': 2})
    doc.modelspace().add_blockref('SEANNOT_GROUP4', (0,0))
    title, found = assembly_name(doc, source)
    assert title == '1056-14.Кбм 90х200.120 ID56744'
    assert found
