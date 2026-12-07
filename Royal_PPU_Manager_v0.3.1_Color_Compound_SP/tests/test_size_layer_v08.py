"""Regression for the 'размер' override from a true Solid Edge designation.

The name/description cell must be used, never the aggregate BOM text.
"""
from pathlib import Path
import ezdxf
import pytest

from ppu_manager.build import generate, batch_generate
from ppu_manager.layers import built_in_palette, material_layer
from ppu_manager.model import Config, Part
from ppu_manager.tables import parse_tables, scan_tables


def make_spec(path: Path, items):
    doc = ezdxf.new('R2000')
    block = doc.blocks.new('SE1')
    def line(y, cells):
        for x, value in cells:
            block.add_text(str(value), dxfattribs={'insert': (x, y, 0), 'height': 2.4})
    line(300, [(262, 'Обозначение'), (338, 'Материал'), (415, 'Кол'),
               (442, 'a'), (467, 'b'), (491, 'Оп.')])
    for i, (designation, material, qty, a, b) in enumerate(items):
        line(284 - i * 9, [(262, designation), (338, material), (415, qty),
                           (442, a), (467, b)])
    doc.modelspace().add_blockref('SE1', (0, 0))
    doc.saveas(path)


def sample_items():
    return [
        ('ППУ ST 25-37 РАЗМЕР 120x600x1330 ID54968',
         'ППУ ST 25/37 (1260x2000x2000)', 2, 1330, 600),
        ('ППУ ST 16/20 20 мм 1000x330 ID56636',
         'ППУ ST 16/20 (20x2000x2000) размер заготовки', 1, 1000, 330),
    ]


def test_actual_pron_layer_color_and_name():
    palette = built_in_palette()
    assert palette['Размерный ППУ'] == {'aci_color': 181, 'linetype': 'Continuous'}


def test_size_override_only_in_designation_and_not_material_cell(tmp_path):
    src = tmp_path / 'source.dxf'
    make_spec(src, sample_items())
    parsed, problems = parse_tables(scan_tables(ezdxf.readfile(src), Config()), Config())
    assert not problems
    assert parsed[0].designation == sample_items()[0][0]
    assert parsed[1].designation == sample_items()[1][0]
    dst = tmp_path / 'generated.dxf'
    _, _, made, issues = generate(src, Config(), dst)
    assert not issues and len(made) == 2
    out = ezdxf.readfile(dst)
    refs = list(out.modelspace().query('INSERT'))
    assert [(r.dxf.name, r.dxf.layer) for r in refs] == [
        ('56636', 'ST 16_20 s20'),
        ('54968', 'Размерный ППУ'), ('54968', 'Размерный ППУ'),
    ]
    assert 'ST 25_37 s120' not in out.layers
    assert out.layers.get('Размерный ППУ').dxf.color == 181
    assert out.layers.get('ST 16_20 s20').dxf.color == 151
    assert all(r.dxf.color == 256 for r in refs)
    for ref in refs:
        assert all(ent.dxf.layer == '0' and ent.dxf.color == 256
                   for ent in out.blocks[ref.dxf.name])
    assert len(out.modelspace().query('LWPOLYLINE')) == 1  # only the frame
    assert not out.audit().errors


@pytest.mark.parametrize('designation,is_size', [
    ('ППУ ST 16-20 размер 20x100x100 ID1', True),
    ('ППУ ST 16-20 РаЗмЕр: 20x100x100 ID1', True),
    ('ППУ ST 16-20 размер\t20x100x100 ID1', True),
    ('ППУ ST 16-20 размеры 20x100x100 ID1', False),
    ('ППУ ST 16-20 безразмерный 20x100x100 ID1', False),
    ('ППУ ST 16-20 20x100x100 ID1', False),
])
def test_exact_word_boundary_and_case(designation, is_size):
    part = Part('1', 'ST 16/20', (20, 100, 100), False, 'T', 1, 1, designation,
                designation=designation)
    layer, spec, _ = material_layer(part, Config(), built_in_palette())
    assert layer == ('Размерный ППУ' if is_size else 'ST 16_20 s20')


def test_custom_template_size_layer_color_case_preserved(tmp_path):
    template = tmp_path / 'template.dxf'
    d = ezdxf.new()
    d.layers.new('размерный ппу', dxfattribs={'color': 99})
    d.saveas(template)
    src = tmp_path / 'input.dxf'
    make_spec(src, sample_items()[:1])
    output = tmp_path / 'out.dxf'
    _, _, made, issues = generate(src, Config(layer_template=str(template)), output)
    assert len(made) == 1 and not issues
    result = ezdxf.readfile(output)
    assert list(result.modelspace().query('INSERT'))[0].dxf.layer == 'размерный ппу'
    assert result.layers.get('размерный ппу').dxf.color == 99
    assert not result.audit().errors


def test_legacy_zero_switch_still_wins_over_size(tmp_path):
    src = tmp_path / 'source.dxf'
    make_spec(src, sample_items()[:1])
    output = tmp_path / 'out.dxf'
    generate(src, Config(layer_mode='zero'), output)
    doc = ezdxf.readfile(output)
    assert all(x.dxf.layer == '0' for x in doc.modelspace().query('INSERT'))
    assert 'Размерный ППУ' not in doc.layers


def test_batch_uses_size_layer(tmp_path):
    for foldername in ('A', 'B'):
        folder = tmp_path / foldername
        folder.mkdir()
        make_spec(folder / 'spec.dxf', sample_items()[:1])
    entries = batch_generate(tmp_path, Config())
    assert [e.status for e in entries] == ['CREATED', 'CREATED']
    for name in ('A','B'):
        doc = ezdxf.readfile(tmp_path / '_PPU_output' / name / 'spec_PPU.dxf')
        assert all(x.dxf.layer == 'Размерный ППУ' for x in doc.modelspace().query('INSERT'))
        assert not doc.audit().errors


def test_repeated_id_with_conflicting_size_designation_is_rejected(tmp_path):
    src = tmp_path / 'conflict.dxf'
    make_spec(src, [
        ('ППУ ST 25/37 размер 20x100x150 ID123', 'ППУ ST 25/37 (20x2000x2000)', 1, 100, 150),
        ('ППУ ST 25/37 20 мм 100x150 ID123', 'ППУ ST 25/37 (20x2000x2000)', 1, 100, 150),
    ])
    output = tmp_path / 'out.dxf'
    _, _, created, issues = generate(src, Config(), output)
    assert not created and len(issues) == 1
    assert 'conflicting BOM' in issues[0].reason
    assert not output.exists()
