"""Production regressions from the two photographed Solid Edge BOM entries."""
from pathlib import Path
import ezdxf
import pytest
from ppu_manager.tables import parse_tables, scan_tables
from ppu_manager.model import Config
from ppu_manager.build import generate, dxf_input, batch_generate


def bom_with_photographed_rows(path: Path, include_sheet=True, include_sp=True):
    doc = ezdxf.new('R2000')
    block = doc.blocks.new('SE1')
    def row(y, items):
        for x, val in items:
            block.add_text(str(val), dxfattribs={'insert': (x, y, 0), 'height': 2.4})
    row(285, [(262, 'Обозначение'), (338, 'Материал'), (415, 'Кол'),
              (442, 'a'), (467, 'b'), (491, 'Оп.')])
    if include_sheet:
        row(270, [(262, 'ППУ ST 25-37 размер 120x600x1330 ID54968'),
                  (338, 'ППУ ST 25/37 (1260x2000x2000)'),
                  (415, 1), (442, 1330), (467, 600)])
    if include_sp:
        row(255, [(262, 'СП ID55013'),
                  (338, 'ППУ ST 30/40 (1250x1380x2000)'),
                  (415, 1), (442, 1275), (467, 630), (491, 'Ш')])
    doc.modelspace().add_blockref('SE1', (0,0))
    doc.saveas(path)


def test_photographed_grade_is_never_truncated(tmp_path):
    src = tmp_path/'example.dxf'
    bom_with_photographed_rows(src)
    parts, issues = parse_tables(scan_tables(ezdxf.readfile(src), Config()), Config())
    assert not issues
    assert [(p.part_id, p.mark, p.kind) for p in parts] == [
        ('54968', 'ST 25/37', 'sheet'),
        ('55013', 'ST 30/40', 'block_shape'),
    ]
    assert parts[0].dims == (120, 1330, 600)
    assert parts[1].stock_dimensions == (1250, 1380, 2000)
    assert parts[1].figure is True
    assert parts[1].quantity == 1


def test_block_shape_skipped_with_clear_issue_but_normal_sheet_preserved(tmp_path):
    src = tmp_path/'example.dxf'
    bom_with_photographed_rows(src)
    out = tmp_path/'result.dxf'
    nrows, nparts, made, issues = generate(src, Config(), out)
    assert nparts == 2
    assert not made
    assert len(issues) == 1 and 'СП' in issues[0].reason
    assert not out.exists()


def test_sp_only_cannot_silently_emit_fake_geometry(tmp_path):
    src = tmp_path/'only_sp.dxf'
    bom_with_photographed_rows(src, include_sheet=False)
    out = tmp_path/'result.dxf'
    rows, nparts, made, issues = generate(src, Config(), out)
    assert nparts == 1 and not made and issues
    assert not out.exists()


def test_dwg_disabled_everywhere(tmp_path):
    dwg = tmp_path/'spec.dwg'
    dwg.write_bytes(b'fake dwg')
    with pytest.raises(ValueError, match='Only DXF'):
        dxf_input(dwg)
    with pytest.raises(ValueError, match='Only DXF'):
        generate(dwg, Config(), tmp_path/'answer.dxf')
    src = tmp_path/'source.dxf'
    bom_with_photographed_rows(src, include_sp=False)
    with pytest.raises(ValueError, match='Output must be DXF'):
        generate(src, Config(), tmp_path/'answer.dwg')
    with pytest.raises(ValueError, match='same/dxf'):
        batch_generate(tmp_path, Config(), output_format='dwg')
