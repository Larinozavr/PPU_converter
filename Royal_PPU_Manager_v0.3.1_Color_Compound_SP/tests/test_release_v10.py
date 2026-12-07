"""V1.0 acceptance: true 90%-width title and border-to-border dividers, 10mm clearances."""
from pathlib import Path

import ezdxf
import pytest
from ezdxf import bbox
from ezdxf.enums import TextEntityAlignment

from ppu_manager.build import generate, batch_generate
from ppu_manager.model import Config
from ppu_manager.layout import FRAME_LAYER, SEPARATOR_LAYER
from test_royal_layout_v09 import _setup, _bbox


def _geometry(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    frame = list(msp.query('LWPOLYLINE'))
    assert len(frame) == 1
    xy = list(frame[0].get_points('xy'))
    fxmin = min(p[0] for p in xy)
    fxmax = max(p[0] for p in xy)
    fymax = max(p[1] for p in xy)
    title = list(msp.query('TEXT'))
    assert len(title) == 1
    separators = list(msp.query('LINE'))
    refs = list(msp.query('INSERT'))
    boxes = [_bbox(doc, ref) for ref in refs]
    return doc, fxmin, fxmax, fymax, title[0], separators, boxes


def test_title_truly_fills_90_percent_of_entire_frame_and_zero_bylayer(tmp_path):
    source = tmp_path / 'test.dxf'
    _setup(source)
    dest = tmp_path / 'out.dxf'
    generate(source, Config(), dest)
    doc, left, right, fymax, title, sep, boxes = _geometry(dest)
    width = right - left
    assert title.dxf.text == '1056-14.Кбм 90х200.120 ID56744'
    assert title.get_align_enum() == TextEntityAlignment.ALIGNED
    assert title.dxf.layer == '0' and title.dxf.color == 256
    assert title.dxf.insert.x == pytest.approx(left + 0.05 * width)
    assert title.dxf.align_point.x == pytest.approx(right - 0.05 * width)
    actual_bbox = bbox.extents([title])
    assert actual_bbox.extmax.x - actual_bbox.extmin.x == pytest.approx(0.9 * width, rel=1e-6)
    assert actual_bbox.extmax.y < fymax
    assert actual_bbox.extmin.y > sep[0].dxf.start.y
    assert not doc.audit().errors


@pytest.mark.parametrize('source_name', [
    'X.dxf',
    'Очень_длинное_название_производственной_сборки_123456789.dxf',
])
def test_fallback_title_fits_exactly_and_never_collides(tmp_path, source_name):
    # Suffix exercises short and long fonts, fallback when Solid Edge stamp missing.
    from test_size_layer_v08 import make_spec
    source = tmp_path / source_name
    make_spec(source, [('ППУ ST 16/20 20 мм 100x100 ID999',
                        'ППУ ST 16/20 (20x2000x2000)', 1, 100, 100)])
    dest = tmp_path / 'out.dxf'
    generate(source, Config(), dest)
    doc, left, right, fymax, title, lines, boxes = _geometry(dest)
    title_box = bbox.extents([title])
    assert title_box.extmax.x - title_box.extmin.x == pytest.approx((right-left)*.9, rel=1e-6)
    assert title_box.extmin.y > max(ln.dxf.start.y for ln in lines)
    assert title_box.extmax.y < fymax
    assert not doc.audit().errors


def test_separators_touch_frame_and_clearance_exact_ten_on_both_sides(tmp_path):
    source = tmp_path / 'spec.dxf'; _setup(source)
    out = tmp_path / 'out.dxf'
    generate(source, Config(), out)
    doc, left, right, fymax, title, lines, bounds = _geometry(out)
    assert len(lines) == 5  # header, thickness, grade, thickness, size group
    assert all(ln.dxf.start.x == pytest.approx(left) and
               ln.dxf.end.x == pytest.approx(right) for ln in lines)
    assert all(ln.dxf.layer == SEPARATOR_LAYER and ln.dxf.color == 256 for ln in lines)
    assert bounds[0][3] + 10 == pytest.approx(lines[0].dxf.start.y)
    # 900 repeated: ordinary gap no divider; other 4 transitions: 10mm each way.
    assert bounds[0][1] - bounds[1][3] == pytest.approx(20)
    for before, after, line in zip(bounds[1:-1], bounds[2:], lines[1:]):
        y = line.dxf.start.y
        assert before[1] - y == pytest.approx(10)
        assert y - after[3] == pytest.approx(10)
    assert not doc.audit().errors


def test_adjustable_gap_and_title_ratio(tmp_path):
    source = tmp_path / 'spec.dxf'; _setup(source)
    out = tmp_path / 'out.dxf'
    c = Config(vertical_gap=25.0, separator_clearance=14.0,
               title_width_fraction=0.9, frame_margin=42.0)
    generate(source, c, out)
    doc, left, right, fymax, title, lines, bounds = _geometry(out)
    assert bounds[0][1] - bounds[1][3] == pytest.approx(25)
    assert bounds[1][1] - bounds[2][3] == pytest.approx(28)
    assert lines[0].dxf.start.y - bounds[0][3] == pytest.approx(14)
    assert bounds[1][1] - lines[1].dxf.start.y == pytest.approx(14)
    assert lines[1].dxf.start.y - bounds[2][3] == pytest.approx(14)
    assert not doc.audit().errors


def test_old_gap_settings_accepted_but_new_clearance_is_authoritative(tmp_path):
    source = tmp_path/'spec.dxf'; _setup(source)
    dest = tmp_path/'out.dxf'
    generate(source, Config(thickness_gap=125, material_gap=230), dest)
    _, _, _, _, _, lines, bounds = _geometry(dest)
    assert all(a[1]-b[3] == pytest.approx(20) for a,b in zip(bounds,bounds[1:]))


def test_batch_preserves_title_layers_and_clearances(tmp_path):
    for child in ('A','B'):
        d = tmp_path / child; d.mkdir()
        _setup(d / 'spec.dxf')
    result = batch_generate(tmp_path, Config())
    assert [r.status for r in result] == ['CREATED', 'CREATED']
    for child in ('A','B'):
        doc, left, right, _, title, sep, bounds = _geometry(
            tmp_path / '_PPU_output' / child / 'spec_PPU.dxf')
        assert title.dxf.layer == '0'
        assert all(ln.dxf.start.x == pytest.approx(left) and
                   ln.dxf.end.x == pytest.approx(right) for ln in sep)
        assert not doc.audit().errors


@pytest.mark.parametrize('kwargs', [{'separator_clearance': -1},
                                    {'title_width_fraction': 0},
                                    {'title_width_fraction': 1.01}])
def test_bad_title_fraction_or_clearance_rejected_before_writing(tmp_path, kwargs):
    source = tmp_path/'spec.dxf'; _setup(source)
    out = tmp_path/'out.dxf'
    with pytest.raises(ValueError):
        generate(source, Config(**kwargs), out)
    assert not out.exists()
