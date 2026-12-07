"""Real material layer naming/color and ByLayer merge semantics."""
from collections import Counter
from pathlib import Path
from shutil import copyfile

import ezdxf
import pytest

from ppu_manager.layers import built_in_palette, material_layer
from ppu_manager.build import generate, batch_generate
from ppu_manager.model import Config, Part
from test_solid_edge_realistic import make_bom, make_shape
from test_materials_v05 import bom_with_photographed_rows
from test_sp_real_v06 import ORIGINAL


def full_fixture(tmp_path):
    src = tmp_path / 'assembly.dxf'
    make_bom(src)
    make_shape(tmp_path / 'ППУ 50 мм ID51744.dxf')
    return src


def test_palette_has_actual_colors_from_user_layout():
    reference = built_in_palette()
    assert len(reference) == 19
    assert reference['Размерный ППУ']['aci_color'] == 181
    assert reference['ST 16_20 s20']['aci_color'] == 151
    assert reference['ST 25_37 s20']['aci_color'] == 63
    assert reference['SP']['aci_color'] == 54
    assert reference['S 20_12 s10']['aci_color'] == 120
    assert reference['HR 30_20 s35']['aci_color'] == 76
    assert reference['Узел_сборка_комплектация'] == {'aci_color':150,'linetype':'DASHED'}
    assert reference['Разделители'] == {'aci_color':1,'linetype':'DASHDOT'}
    assert all(d['linetype'] == 'Continuous' for k,d in reference.items() if k not in ('Узел_сборка_комплектация','Разделители'))


def test_default_material_layers_on_realistic_bom(tmp_path):
    src = full_fixture(tmp_path)
    dest = tmp_path / 'output.dxf'
    _, nparts, created, issues = generate(src, Config(), dest)
    assert nparts == 4 and not issues
    assert len(created) == 4
    d = ezdxf.readfile(dest)
    refs = list(d.modelspace().query('INSERT'))
    assert len(refs) == 6
    assert {r.dxf.name for r in refs} == {'51572','51744','56636','56641'}
    by_name = {r.dxf.name: r.dxf.layer for r in refs}
    assert by_name == {
        '51572': 'ST 16_20 s20',
        '51744': 'ST 16_20 s50',
        '56636': 'ST 16_20 s20',
        '56641': 'ST 16_20 s20',
    }
    assert d.layers.get('ST 16_20 s20').dxf.color == 151
    assert d.layers.get('ST 16_20 s50').dxf.color == 7  # absent in layout, neutral
    assert any('s50' in part.warning for part in created)
    assert all(r.dxf.color == 256 for r in refs)
    assert all(r.dxf.layer != '0' for r in refs)
    for r in refs:
        assert all(x.dxf.layer == '0' and x.dxf.color == 256
                   for x in d.blocks[r.dxf.name])
    frame = list(d.modelspace().query('LWPOLYLINE'))
    assert len(frame)==1
    assert frame[0].dxf.layer == 'Узел_сборка_комплектация' and frame[0].dxf.color == 256
    assert not d.audit().errors


def test_sp_always_on_sp_layer_and_sheets_use_grade_thickness(tmp_path):
    src = tmp_path / 'bom.dxf'
    bom_with_photographed_rows(src)
    copyfile(ORIGINAL, tmp_path / 'СП ID55013.dxf')
    result = tmp_path / 'output.dxf'
    _, n, made, issues = generate(src, Config(), result)
    assert n == 2 and not issues
    doc = ezdxf.readfile(result)
    refs = {r.dxf.name: r for r in doc.modelspace().query('INSERT')}
    assert refs['54968'].dxf.layer == 'Размерный ППУ'
    assert refs['55013'].dxf.layer == 'SP'
    assert doc.layers.get('Размерный ППУ').dxf.color == 181
    assert doc.layers.get('SP').dxf.color == 54
    assert not any('s120' in p.warning for p in made)
    assert all(e.dxf.layer == '0' and e.dxf.color == 256 for e in doc.blocks['55013'])
    assert doc.blocks['55013'].query('MTEXT')[0].text == 'ST 30/40\\P168x1275x630\\P55013'
    assert not doc.audit().errors


def test_actual_reference_dxf_overrides_builtin_aci(tmp_path):
    src = full_fixture(tmp_path)
    template = tmp_path / 'colors.dxf'
    d = ezdxf.new()
    d.layers.new('ST 16_20 s20', dxfattribs={'color': 89})
    d.layers.new('SP', dxfattribs={'color': 21})
    d.saveas(template)
    config = Config(layer_template=str(template))
    dest = tmp_path / 'from_template.dxf'
    generate(src, config, dest)
    out = ezdxf.readfile(dest)
    assert out.layers.get('ST 16_20 s20').dxf.color == 89
    # absent in selected template -> neutral fallback
    assert out.layers.get('ST 16_20 s50').dxf.color == 7
    assert not out.audit().errors


def test_unknown_family_can_be_placed_in_material_scheme():
    p = Part('900','HR 30/20',(35,800,600),False,'T',1,2,'')
    name, definition, warning = material_layer(p, Config(), built_in_palette())
    assert name == 'HR 30_20 s35' and definition['aci_color'] == 76 and not warning


def test_bad_grade_not_misrouted_to_sp():
    part = Part('123', 'UNKNOWN', (10,500,500),False, 'T',1,2,'')
    with pytest.raises(ValueError, match='непонятная марка'):
        material_layer(part, Config(), built_in_palette())


def test_batch_creates_correct_layers_for_multiple_projects(tmp_path):
    a = tmp_path / 'job1'; b = tmp_path / 'job2'; a.mkdir(); b.mkdir()
    for folder in (a,b):
        src=folder/'assembly.dxf'
        make_bom(src)
        make_shape(folder/'ППУ 50 мм ID51744.dxf')
    records=batch_generate(tmp_path, Config())
    assert Counter(r.status for r in records) == {'CREATED':2,'SKIPPED':2}
    for folder in ('job1','job2'):
        p=tmp_path/'_PPU_output'/folder/'assembly_PPU.dxf'
        d=ezdxf.readfile(p)
        assert len(d.modelspace().query('INSERT')) == 6
        assert d.layers.get('ST 16_20 s20').dxf.color == 151
        assert not d.audit().errors


def test_legacy_layer_zero_switch(tmp_path):
    src = full_fixture(tmp_path)
    result = tmp_path / 'legacy.dxf'
    generate(src, Config(layer_mode='zero'), result)
    doc = ezdxf.readfile(result)
    assert all(x.dxf.layer == '0' for x in doc.modelspace().query('INSERT'))
    assert all(x.dxf.layer in {'Узел_сборка_комплектация','Разделители','0'} for x in doc.modelspace())
    assert all(x.dxf.layer == '0' for ref in doc.modelspace().query('INSERT') for x in doc.blocks[ref.dxf.name])
    assert not doc.audit().errors
