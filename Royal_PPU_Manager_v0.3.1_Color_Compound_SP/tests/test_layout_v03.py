"""Regression tests for layer/colour, text encoding and vertical layout."""
from pathlib import Path

import ezdxf
import pytest

from ppu_manager.build import generate
from ppu_manager.model import Config
from test_solid_edge_realistic import make_bom, make_shape


def _reference_bbox(doc, insert):
    """Absolute XY bounds based on block contour, not approximate text bounds."""
    polys = list(doc.blocks[insert.dxf.name].query('LWPOLYLINE'))
    assert polys
    xs, ys = [], []
    for polygon in polys:
        for x, y in polygon.get_points('xy'):
            xs.append(float(x) + insert.dxf.insert.x)
            ys.append(float(y) + insert.dxf.insert.y)
    return min(xs), min(ys), max(xs), max(ys)


def test_all_new_entities_are_layer_0_bylayer_white_stacked_20mm(tmp_path):
    src = tmp_path / 'solid_edge.dxf'
    make_bom(src)
    make_shape(tmp_path / 'ППУ 16-20 50 мм 1175х1000 ID51744.dxf')
    # Existing source layer 0 was modified in the input. Output should use
    # ACI 7 and no true-colour override while keeping source geometry intact.
    source_doc = ezdxf.readfile(src)
    source_doc.layers.get('0').dxf.color = 2
    source_doc.saveas(src)

    result = tmp_path / 'generated.dxf'
    _rows, _parts, created, issues = generate(src, Config(layer_mode='zero'), result)
    assert not issues
    assert len(created) == 4

    doc = ezdxf.readfile(result)
    assert doc.layers.get('0').dxf.color == 7
    assert not doc.layers.get('0').dxf.hasattr('true_color')
    refs = [ref for ref in doc.modelspace().query('INSERT') if ref.dxf.name.isdigit()]
    assert len(refs) == 6
    assert [ref.dxf.name for ref in refs] == [
        '51572', '51572', '56636',
        '56641', '56641', '51744',
    ]
    bounds = [_reference_bbox(doc, ref) for ref in refs]
    centers = [(b[0]+b[2])/2 for b in bounds]
    assert max(centers)-min(centers) < 1e-5
    for ref in refs:
        assert ref.dxf.layer == '0'
        assert ref.dxf.color == 256
        entities = list(doc.blocks[ref.dxf.name])
        assert [e.dxftype() for e in entities] == ['LWPOLYLINE', 'MTEXT']
        for entity in entities:
            assert entity.dxf.layer == '0'
            assert entity.dxf.color == 256
        content = next(e.text for e in entities if e.dxftype() == 'MTEXT')
        assert '\\P' in content
        assert '×' not in content
        assert '\\x' not in content.lower()
        assert 'xd7' not in content.lower()
    gaps = [a[1]-b[3] for a,b in zip(bounds,bounds[1:])]
    assert gaps == pytest.approx([20.,20.,20.,20.,20.])
    assert not doc.audit().errors


def test_gap_is_configurable_and_independent_of_horizontal_source_offset(tmp_path):
    src = tmp_path / 'bom.dxf'
    make_bom(src)
    make_shape(tmp_path / 'ППУ 16-20 50 мм 1175х1000 ID51744.dxf')
    dest = tmp_path / 'output.dxf'
    config = Config(vertical_gap=32.5, part_spacing=850)
    generate(src, config, dest)
    doc = ezdxf.readfile(dest)
    refs = [r for r in doc.modelspace().query('INSERT') if r.dxf.name.isdigit()]
    bounds = [_reference_bbox(doc, r) for r in refs]
    assert len(refs) == 6
    gaps = [a[1]-b[3] for a,b in zip(bounds,bounds[1:])]
    assert gaps == pytest.approx([32.5,32.5,32.5,32.5,20.])
