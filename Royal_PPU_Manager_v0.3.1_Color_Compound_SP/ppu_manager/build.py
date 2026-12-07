"""Generate stand-alone CAD part sheets; never copy source modelspace into output."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from decimal import Decimal, ROUND_HALF_UP
import tempfile
from collections import Counter
import os

import ezdxf

from .tables import scan_tables, parse_tables
from .contours import load_outlines, rectangle_outline, lookup_shape, shape_size_check
from .label import label_placement
from .model import Config, Part, Issue
from .layers import get_layer_palette, material_layer, ensure_layer, SIZE_WORD
from .layout import draw_sheet, assembly_name


@dataclass
class BatchItem:
    source: Path
    destination: Path | None
    status: str  # CREATED, SKIPPED, EXISTS, STALE, ERROR
    blocks: int = 0
    instances: int = 0
    issues: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # preview warnings; not fatal errors


def dxf_input(path: Path, temp: Path | None = None) -> Path:
    """Require DXF; DWG automation has been intentionally removed."""
    path = Path(path)
    if path.suffix.lower() != '.dxf':
        raise ValueError(f'Only DXF supported: {path.name}')
    return path


def _norm_num(value: float) -> str:
    """Round *printed labels only* to whole millimetres; never move CAD nodes."""
    return str(int(Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)))


def part_label(part: Part) -> list[str]:
    return [part.mark + (' ' + part.material_variant if part.material_variant else ''), 'x'.join(_norm_num(n) for n in part.dims), part.part_id]


def _new_output_doc():
    # A clean file, not a copy of the BOM: no source tables, dimension objects,
    # modelspace geometry, paper-space layouts, images or title frames.
    doc = ezdxf.new('R2013', setup=True)  # include DASHED/DASHDOT as in Pron
    doc.header['$INSUNITS'] = 4  # mm
    doc.layers.get('0').dxf.color = 7
    doc.styles.new('PPU_LABEL', dxfattribs={'font': 'arial.ttf'})
    return doc


def _add_block(doc, part: Part, outlines, polygon, cfg: Config) -> tuple[float, float]:
    if not re.fullmatch(r'\d+', part.part_id):
        raise ValueError(f'ID must be digits only: {part.part_id}')
    if part.part_id in doc.blocks:
        raise ValueError(f'duplicate block name ID={part.part_id}')
    # Layout uses full displayed extent, including detached dashed features.
    # Otherwise a reference droplet below the cut profile can collide with the next block.
    x0, y0, x1, y1 = polygon.bounds
    for outline in outlines:
        if outline.polygon is not None and not outline.polygon.is_empty:
            q0, r0, q1, r1 = outline.polygon.bounds
        elif outline.points:
            q0 = min(v[0] for v in outline.points); q1=max(v[0] for v in outline.points)
            r0 = min(v[1] for v in outline.points); r1=max(v[1] for v in outline.points)
        else:
            continue
        x0,y0,x1,y1 = min(x0,q0),min(y0,r0),max(x1,q1),max(y1,r1)
    label_polygon = max(polygon.geoms, key=lambda p: p.area) if polygon.geom_type == 'MultiPolygon' else polygon
    x, y, height = label_placement(label_polygon, part_label(part), cfg)
    block = doc.blocks.new(name=part.part_id, base_point=(0, 0, 0))
    if any(o.reference_only and not o.review_only for o in outlines) and 'SP_INTERIOR_REFERENCE_NOT_FOR_CUT' not in doc.layers:
        doc.layers.new('SP_INTERIOR_REFERENCE_NOT_FOR_CUT', dxfattribs={
            'color': 8, 'linetype': 'DASHED', 'plot': 0, 'lineweight': 13})
    if any(o.review_only for o in outlines) and 'SP_COMPOUND_REVIEW_NOT_FOR_CUT' not in doc.layers:
        doc.layers.new('SP_COMPOUND_REVIEW_NOT_FOR_CUT', dxfattribs={
            'color': 1, 'linetype': 'CONTINUOUS', 'plot': 0, 'lineweight': 18})
    for outline in outlines:
        points = [(px-x0, py-y0, bulge) for px, py, bulge in outline.points]
        block.add_lwpolyline(points, format='xyb', close=outline.closed,
                             dxfattribs={'layer': ('SP_COMPOUND_REVIEW_NOT_FOR_CUT' if outline.review_only
                                                 else 'SP_INTERIOR_REFERENCE_NOT_FOR_CUT' if outline.reference_only
                                                 else '0'),
                                         'color': 256})
    block.add_mtext('\\P'.join(part_label(part)), dxfattribs={
        'insert': (x-x0, y-y0, 0), 'char_height': height,
        'attachment_point': 5, 'style': 'PPU_LABEL',
        'layer': '0', 'color': 256,
    })
    part.block_name = part.part_id
    return (x1-x0, y1-y0)


def scan(project: Path, cfg: Config):
    """Return table rows for a UI/console preview; do NOT write a CSV file."""
    with tempfile.TemporaryDirectory() as td:
        doc = ezdxf.readfile(str(dxf_input(project, Path(td))))
        return scan_tables(doc, cfg)


def _part_signature(part: Part):
    return (part.mark, part.material_variant, tuple(part.dims), part.figure, part.kind,
            bool(SIZE_WORD.search(part.designation)))


def _outline_for(part: Part, project: Path, shape_dir: Path, tmp: Path, cfg: Config):
    if part.kind == 'block_shape':
        from .sp_shapes import load_sp_profile
        try:
            shape_path = lookup_shape(part.part_id, shape_dir, project)
        except ValueError as exc:
            raise ValueError(f'СП: {exc}') from exc
        if cfg.sp_mode == 'outside_frame':
            from .sp_external import load_sp_external
            profile = load_sp_external(dxf_input(shape_path, tmp), part.part_id,
                                       part.dims[1], part.dims[2], cfg)
            outlines, polygon, finished_height = (profile.outlines,profile.geometry,
                                                  profile.finished_height)
            source_layer = 'OUTSIDE_SHEET'
        elif cfg.sp_mode == 'orthographic':
            outlines, polygon, finished_height, source_layer = load_sp_profile(
                dxf_input(shape_path, tmp), part.part_id,
                part.dims[1], part.dims[2], cfg)
        else:
            raise ValueError(f'Unknown sp_mode {cfg.sp_mode!r}')
        # The stock triple is NOT the finished part size. Format remains
        # finished-height x finished-a x finished-b, like sheet thickness x a x b.
        part.dims = (finished_height, part.dims[1], part.dims[2])
        part.shape_path = shape_path
        if '[REVIEWED ' in source_layer:
            part.warning = (f'СП: РУЧНОЕ ПОДТВЕРЖДЕНИЕ 2D-ПРОЕКЦИИ, слой {source_layer!r}; '
                            f'высота {finished_height:g} мм. '
                            'Две проекции программой НЕ подтверждены. Проверить технологом.')
        elif cfg.sp_mode == 'outside_frame':
            r = profile.report
            part.warning = (f'СП: ВНЕ РАМКИ, {r["outer_cut_profiles"]} внешних контуров, '
                            f'{r["nested_reference_loops"]+r["detached_reference_loops"]} '
                            f'внутренних замкнутых, {r["internal_open_segments"]} открытых; '
                            f'интервал {r["gap_mm"]:g} мм. '
                            + (f'{r["compound_review_profiles"]} составных самопересекающихся '
                               'видов сохранены красным ТОЛЬКО ДЛЯ ПРОСМОТРА, НЕ ДЛЯ РЕЗКИ. '
                               if r['compound_review_profiles'] else '') +
                            'Пунктир на отдельном слое НЕ ДЛЯ РЕЗКИ. '
                            'Только 2D, не 3D. Высота по проекции — предварительно; проверить технологом.')
        else:
            part.warning = (f'СП: профиль из слоя {source_layer!r}; '
                            f'две согласованные проекции, {finished_height:g}x'
                            f'{part.dims[1]:g}x{part.dims[2]:g} мм. '
                            'Только 2D-профиль, не 3D-модель.')
        return outlines, polygon
    if part.figure:
        shape_path = lookup_shape(part.part_id, shape_dir, project)
        part.shape_path = shape_path
        outlines, polygon = load_outlines(
            dxf_input(shape_path, tmp), cfg,
            expected_dimensions=(part.dims[1], part.dims[2]))
        mismatch = shape_size_check(polygon, part.dims[1], part.dims[2], cfg)
        if mismatch > cfg.geometry_tolerance:
            part.warning = f'Contour/table size discrepancy: {mismatch:g}'
        return outlines, polygon
    return rectangle_outline(part.dims[1], part.dims[2])


def _save_new_atomic(doc, out: Path):
    """Commit only a *fully built* DXF, without overwriting existing results.

    A hard-link commit is atomic on NTFS and fails if the final name already
    exists. Temp file is on the destination filesystem and cleaned up.
    """
    out = Path(out)
    if out.exists():
        raise FileExistsError(f'Result already exists: {out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.ppu_pending_', dir=out.parent) as td:
        pending = Path(td) / 'result.dxf'
        doc.saveas(str(pending))
        check = ezdxf.readfile(str(pending))
        if check.audit().errors:
            raise ValueError('Generated DXF failed audit; output not committed')
        os.link(pending, out)  # fails (never replaces!) if out already exists


def generate(project: Path, cfg: Config, out: Path, shape_dir: Path | None = None):
    """Create PPU blocks plus assembly title, separators and exterior frame, return (rows, parts, made, issues).

    Does not produce a report file. Input files are never modified or overwritten.
    Missing geometry is an issue, never silently replaced with a rectangle.
    """
    project = Path(project)
    out = Path(out)
    if not project.is_file():
        raise FileNotFoundError(project)
    if out.suffix.lower() != '.dxf':
        raise ValueError('Output must be DXF')
    dxf_input(project)
    if out.exists():
        raise FileExistsError(f'Output already exists (not overwritten): {out}')
    if out.resolve() == project.resolve():
        raise ValueError('Output must not overwrite input')
    if cfg.layer_mode not in {'zero', 'material'}:
        raise ValueError('layer_mode must be zero/material')
    if not isinstance(cfg.unknown_layer_color, int) or not 1 <= cfg.unknown_layer_color <= 255:
        raise ValueError('unknown_layer_color must be ACI 1..255')
    if any(x < 0 for x in (cfg.vertical_gap, cfg.frame_margin, cfg.separator_clearance)):
        raise ValueError('Gaps and frame margin must be nonnegative')
    if not (0 < cfg.title_min_height <= cfg.title_max_height and cfg.title_char_width > 0
            and cfg.title_band_height > 0 and cfg.min_frame_inner_width > 0
            and 0 < cfg.title_width_fraction <= 1):
        raise ValueError('Invalid title size/layout settings')
    shape_dir = Path(shape_dir) if shape_dir is not None else project.parent

    with tempfile.TemporaryDirectory() as td:
        temp = Path(td)
        source = ezdxf.readfile(str(dxf_input(project, temp)))
        rows = scan_tables(source, cfg)
        title, from_stamp = assembly_name(source, project)
        parts, issues = parse_tables(rows, cfg)
        del source
        result = _new_output_doc()
        palette = get_layer_palette(cfg) if cfg.layer_mode == 'material' else {}
        msp = result.modelspace()
        created = []
        # Two rows can reference the same ID. Reuse its BLOCK only if its
        # specification is identical, otherwise flag the collision.
        specifications = {}
        sizes = {}
        verified_sp_dimensions = {}
        layers_for_id = {}
        planned = []
        for part in parts:
            try:
                signature = _part_signature(part)
                if part.part_id in specifications:
                    if specifications[part.part_id] != signature:
                        raise ValueError(f'ID={part.part_id}: conflicting BOM rows / dimensions')
                    part.block_name = part.part_id
                    if part.kind == 'block_shape':
                        # Repeated BOM rows reuse the already verified dimensions.
                        part.dims = verified_sp_dimensions[part.part_id]
                    part.layer_name = layers_for_id[part.part_id]
                else:
                    outlines, polygon = _outline_for(part, project, shape_dir, temp, cfg)
                    layer, definition, layer_warning = material_layer(part, cfg, palette)
                    ensure_layer(result, layer, definition)
                    part.layer_name = layer
                    layers_for_id[part.part_id] = layer
                    if layer_warning:
                        part.warning = (part.warning + ' ' + layer_warning).strip()
                    sizes[part.part_id] = _add_block(result, part, outlines, polygon, cfg)
                    specifications[part.part_id] = signature
                    if part.kind == 'block_shape':
                        verified_sp_dimensions[part.part_id] = part.dims
                created.append(part)
                planned.extend([(part, *sizes[part.part_id])] * part.quantity)
            except Exception as exc:
                issues.append(Issue(part.table, part.row_number, part.raw,
                                    f'ID={part.part_id}: {type(exc).__name__}: {exc}'))

        # This is the critical fail-closed gate. Never export a BOM with only
        # the successfully processed subset (or mark such a file "ready").
        if issues or not planned:
            return len(rows), len(parts), [], issues

        draw_sheet(result, planned, cfg, title, palette)
        if not from_stamp:
            for part in created[:1]:
                part.warning = (part.warning + ' ' +
                    'Наименование сборки не найдено в штампе; взято имя файла.').strip()

        _save_new_atomic(result, out)
        return len(rows), len(parts), created, issues


def _looks_like_bom(rows) -> bool:
    """Avoid treating separate shape/title drawings as batch BOMs.

    Accept known Solid Edge column headers and legacy ID/MATERIAL/DIMENSION.
    For undocumented formats, single-file Build remains available.
    """
    for row in rows:
        cells = {cell.text.strip().casefold().strip('.') for cell in row.cells}
        if {'a', 'b', 'кол'} <= cells:
            return True
        if 'id' in cells and cells.intersection({'material', 'материал'}) and \
                cells.intersection({'dimension', 'dimensions', 'габариты', 'размер', 'размеры', 'size'}):
            return True
    return False


def batch_generate(folder: Path, cfg: Config, output_dir: Path | None = None,
                   recursive: bool = True, output_format: str = 'same', progress=None) -> list[BatchItem]:
    """Build each BOM from a directory, using shape files next to each BOM.

    Files lacking table headers are skipped (shape drawings are not sources).
    output_format: 'same', 'dxf'. Existing outputs are not replaced.
    """
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    if output_format not in {'same', 'dxf'}:
        raise ValueError('output_format must be same/dxf')
    output_dir = Path(output_dir).resolve() if output_dir else folder / '_PPU_output'
    files = sorted((folder.rglob('*') if recursive else folder.iterdir()),
                   key=lambda p: str(p).casefold())
    candidates = [p for p in files if p.is_file() and p.suffix.lower() == '.dxf'
                  and not p.is_relative_to(output_dir)]
    results = []
    for source in candidates:
        relative = source.relative_to(folder)
        extension = source.suffix if output_format == 'same' else '.' + output_format
        out = output_dir / relative.parent / f'{source.stem}_PPU{extension}'
        try:
            # Parse *even when output exists*, otherwise a stale partial file
            # is misreported as a successful existing result (zero quantities).
            source_doc = ezdxf.readfile(str(source))
            rows = scan_tables(source_doc, cfg)
            if not _looks_like_bom(rows):
                item = BatchItem(source, None, 'SKIPPED')
            elif out.exists():
                expected, parsing_issues = parse_tables(rows, cfg)
                problems = [f'{e.table}, row {e.row}: {e.reason}' for e in parsing_issues]
                existing = ezdxf.readfile(str(out))
                if existing.audit().errors:
                    problems.append('Existing DXF failed audit')
                actual_counts = Counter(e.dxf.name for e in existing.modelspace().query('INSERT'))
                expected_counts = Counter()
                for part in expected:
                    expected_counts[part.part_id] += part.quantity
                if actual_counts != expected_counts:
                    problems.append(f'Existing output counts {dict(actual_counts)} != '
                                    f'source PPU counts {dict(expected_counts)}')
                status = 'STALE' if problems else 'EXISTS'
                item = BatchItem(source, out, status,
                                 len(actual_counts), sum(actual_counts.values()),
                                 problems + ['Existing result was NOT overwritten; '
                                             'matching counts are not proof of correct geometry'])
            else:
                _nrows, _nparts, made, issues = generate(source, cfg, out, source.parent)
                errors = [f'{error.table}, row {error.row}: {error.reason}' for error in issues]
                if made and not errors:
                    item = BatchItem(source, out, 'CREATED',
                                     len({p.part_id for p in made}),
                                     sum(p.quantity for p in made),
                                     notes=[f'ID{p.part_id}: {p.warning}' for p in made
                                            if p.kind == 'block_shape' and p.warning])
                else:
                    item = BatchItem(source, None, 'ERROR' if errors else 'SKIPPED',
                                     issues=errors)
        except Exception as exc:
            item = BatchItem(source, None, 'ERROR', issues=[f'{type(exc).__name__}: {exc}'])
        results.append(item)
        if progress:
            progress(item)
    return results


def generate_from_parts(parts: list[Part], cfg: Config, out: Path,
                        shape_dir: Path, title: str):
    """ASM/BOM adapter: reuse the *same* block, layer and sheet engines as DXF mode.

    Strict integration policy: if ANY required part cannot be built, no output
    is written. This function does not read or alter ASM / source DFT files.
    """
    out, shape_dir = Path(out), Path(shape_dir)
    if out.suffix.lower() != '.dxf' or out.exists():
        raise ValueError('Нужен новый, ещё не существующий выходной .dxf')
    if not parts:
        raise ValueError('Нет подтверждённых ППУ для обработки')
    if len(parts) > 5000 or sum(p.quantity for p in parts) > 25000:
        raise ValueError('Количество деталей превышает безопасный лимит прототипа')
    if cfg.layer_mode not in {'zero', 'material'}:
        raise ValueError('Неверный layer_mode')
    result = _new_output_doc()
    palette = get_layer_palette(cfg) if cfg.layer_mode == 'material' else {}
    specifications, sizes, layers_for_id, verified_sp_dimensions = {}, {}, {}, {}
    planned, created, issues = [], [], []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for part in parts:
            try:
                if not isinstance(part.quantity, int) or not 1 <= part.quantity <= 1000:
                    raise ValueError('Недопустимое количество')
                signature = _part_signature(part)
                if part.part_id in specifications:
                    if specifications[part.part_id] != signature:
                        raise ValueError('Один ID с несовместимыми характеристиками')
                    part.block_name = part.part_id
                    part.layer_name = layers_for_id[part.part_id]
                    if part.kind == 'block_shape':
                        part.dims = verified_sp_dimensions[part.part_id]
                else:
                    # Shape lookup is restricted to a separate staging folder.
                    outlines, polygon = _outline_for(
                        part, out.with_name('_never_an_input_project_.dxf'), shape_dir, tmp, cfg)
                    layer, definition, layer_warning = material_layer(part, cfg, palette)
                    ensure_layer(result, layer, definition)
                    part.layer_name = layers_for_id[part.part_id] = layer
                    if layer_warning:
                        part.warning = (part.warning + ' ' + layer_warning).strip()
                    sizes[part.part_id] = _add_block(result, part, outlines, polygon, cfg)
                    specifications[part.part_id] = signature
                    if part.kind == 'block_shape':
                        verified_sp_dimensions[part.part_id] = part.dims
                created.append(part)
                planned.extend([(part, *sizes[part.part_id])] * part.quantity)
            except Exception as exc:
                issues.append(Issue('ASM', part.row_number, part.raw,
                                    f'ID={part.part_id}: {type(exc).__name__}: {exc}'))
        if issues:
            raise ValueError('Генерация отменена, выходной DXF НЕ создан: ' +
                             ' | '.join(i.reason for i in issues))
        draw_sheet(result, planned, cfg, title, palette)
        _save_new_atomic(result, out)
        return len(specifications), sum(p.quantity for p in created), created
