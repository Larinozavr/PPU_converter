"""Royal PPU v0.1 ASM bridge. No binary parsing, UI automation or source writes.

Source assembly -> BOM Inspector (Solid Edge COM) -> strictly checked PPU parts
-> existing PPU Block Manager geometry/layer/layout engine. DXF shapes may be
pre-exported or produced from copies of indexed DFT detail drawings.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Callable
import json
import re
import shutil
import uuid

from ..build import generate_from_parts
from ..contours import load_outlines
from ..model import Config, Part
from ..tables import FOAM_GRADE, FOAM_GRADE_LEGACY, _designation_dimensions
from .bom_core import (is_ppu_leaf, sha256_of, SafetyError)
from .solid_edge_bridge import run_inspection, edge_running, _start_edge

VERSION = '0.1'


def json_write(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('x', encoding='utf-8') as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
    temp.replace(path)


def safe_workspace(workspace: Path, protected_root: Path, *, other_sources=()):
    workspace = Path(workspace).expanduser().resolve()
    protected_root = Path(protected_root).expanduser().resolve()
    if workspace == workspace.parent:
        raise SafetyError('Рабочая папка не должна быть корнем диска')
    if not protected_root.is_dir() or protected_root.name.casefold() != 'чертеж2':
        raise SafetyError('Нужно указать реальный защищённый каталог Чертеж2')
    for src in (protected_root, *[Path(p).expanduser().resolve() for p in other_sources if p]):
        if workspace == src or workspace in src.parents or src in workspace.parents:
            raise SafetyError(f'Рабочая папка пересекается с исходными данными: {src}')
    return workspace, protected_root


def _file_name(node):
    return Path(str(node.get('file') or '').replace('\\', '/')).name or re.sub(
        r':\d+$', '', str(node.get('name') or ''))


def _is_rect_folder(filename: str):
    path = str(filename).replace('/', '\\').casefold()
    return '\\ппу\\прямые\\' in path


def _is_figure_folder(filename: str):
    path = str(filename).replace('/', '\\').casefold()
    return '\\ппу\\фигурные\\' in path or '\\ппу\\фигурная\\' in path


def extract_ppu(payload: dict) -> tuple[list[dict], list[str]]:
    """One PPU per valid tree node; do not guess quantity multipliers.

    Explicit exclude flags are respected; unknown suppression is reported.
    An incomplete tree is a fatal error, not a plausible-looking BOM.
    """
    if payload.get('status') not in ('OBSERVED_NOT_VALIDATED',):
        raise ValueError(f'Неполный/неожиданный отчёт: {payload.get("status")}')
    stats = payload.get('stats', {})
    if payload.get('warnings') or stats.get('unread_subassemblies') or stats.get('unknown_node_types'):
        raise ValueError('Входная сборка исследована не полностью; автоматическая генерация запрещена')
    warnings = []
    groups = {}
    by_path = {str(n['path']): n for n in payload.get('nodes', [])}
    for node in payload.get('nodes', []):
        if node.get('is_subassembly') is not False or node.get('children', 0):
            continue
        if not is_ppu_leaf(node):
            # СП-деталь without an explicit PPU label needs model material data.
            # Never silently omit an unknown potentially PPU production part.
            if re.match(r'^СП\s*ID\d+\.par$', _file_name(node), re.I):
                raise ValueError('Обнаружена СП-деталь без явной марки ППУ. '
                                 'Пока невозможно безопасно классифицировать: ' + _file_name(node))
            continue
        ancestor = str(node.get('path') or '').rsplit('/', 1)[0]
        excluded_by_parent = False
        while ancestor in by_path:
            upper = by_path[ancestor]
            if (upper.get('include_in_bom') is False or upper.get('reference_only') is True
                    or upper.get('suppressed') is True):
                excluded_by_parent = True
                break
            if upper.get('include_in_bom') is not True or upper.get('reference_only') is not False:
                raise ValueError('Не подтверждено участие родительской подсборки в BOM: ' + ancestor)
            if upper.get('quantity_api_raw') != 1:
                raise ValueError('Нестандартное Quantity родительской подсборки: ' + ancestor)
            ancestor = ancestor.rsplit('/', 1)[0]
        if excluded_by_parent:
            warnings.append(f'ППУ исключена родительской подсборкой: {node.get("name")}')
            continue
        ident = str(node.get('id_hint') or '')
        name = _file_name(node)
        if not ident.isdigit() or not re.search(r'(?i)(?<!\w)ID\s*' + re.escape(ident) + r'\b', name):
            raise ValueError(f'Неоднозначный ID ППУ: {name}')
        if node.get('include_in_bom') is False or node.get('reference_only') is True or node.get('suppressed') is True:
            warnings.append(f'Исключено из BOM: ID{ident} — {name}')
            continue
        if node.get('include_in_bom') is not True or node.get('reference_only') is not False:
            raise ValueError(f'Не подтверждён IncludeInBom/ReferenceOnly: {name}')
        if node.get('suppressed') is None:
            warnings.append(f'ID{ident}: Suppressed API недоступно — проверить на контрольной спецификации')
        qty = node.get('quantity_api_raw')
        if qty != 1:  # bool? do not silently multiply / double-count
            raise ValueError(f'ID{ident}: Quantity={qty!r}; нужна отдельная проверка правил количества')
        grade = FOAM_GRADE.search(name) or FOAM_GRADE_LEGACY.search(name)
        dims = _designation_dimensions(name)
        if not grade or not dims or any(v <= 0 for v in dims):
            raise ValueError(f'ППУ без однозначных марки и готовых размеров: {name}')
        family = grade.groupdict().get('family') or 'ST'
        mark = f"{family.upper()} {grade.group('first')}/{grade.group('second')}"
        kind = 'SP' if re.match(r'^СП\s*ID\d+', name, re.I) else 'sheet'
        key = ident
        signature = (mark, tuple(dims), kind)
        if key in groups and groups[key]['signature'] != signature:
            raise ValueError(f'ID{ident}: противоречивые размеры/материалы внутри сборки')
        record = groups.setdefault(key, {
            'id': ident, 'name': name, 'source_file': node.get('file') or '',
            'mark': mark, 'dims': tuple(dims), 'quantity': 0,
            'signature': signature, 'paths': [], 'path_categories': set(),
        })
        record['quantity'] += 1
        record['paths'].append(node['path'])
        if node.get('file'):
            record['path_categories'].add('figure' if _is_figure_folder(node['file']) else
                                          'straight' if _is_rect_folder(node['file']) else 'unknown')
        else:
            record['path_categories'].add('unknown')
    for record in groups.values():
        record.pop('signature')
        record['path_categories'] = sorted(record['path_categories'])
    return sorted(groups.values(), key=lambda r: int(r['id'])), warnings


def details_from_inventory(inventory_json: Path, root: Path):
    """Build strict ID->DFT candidates. Only SE_Детали PPU DXF geometry sources.

    Paths in inventory are Windows relative paths; never treat them as absolute.
    """
    data = json.loads(Path(inventory_json).read_text(encoding='utf-8'))
    found = defaultdict(list)
    root = Path(root).resolve()
    for entry in data.get('files', []):
        if entry.get('kind') != 'detail' or entry.get('group') != 'SE_Детали':
            continue
        ident = str(entry.get('id_hint') or '')
        relative = PureWindowsPath(str(entry.get('relative_path') or ''))
        segments = relative.parts
        if (not ident.isdigit() or len(segments) < 3 or
            segments[0].casefold() != 'se_детали' or segments[1].casefold() != 'ппу' or
            any(x in ('.', '..') for x in segments) or
            not segments[-1].casefold().endswith('.dft')):
            continue
        target = root.joinpath(*segments).resolve(strict=False)
        if root not in target.parents or target.suffix.lower() != '.dft':
            continue
        found[ident].append(target)
    return dict(found)


def find_shape_dxf(directory: Path, ident: str):
    if not directory or not Path(directory).is_dir():
        return None
    matches = [p for p in Path(directory).iterdir() if p.is_file() and p.suffix.lower()=='.dxf'
               and re.search(rf'(?<!\d){re.escape(ident)}(?!\d)', p.stem)]
    if len(matches) > 1:
        exact = [p for p in matches if p.stem == ident]
        if len(exact) == 1: return exact[0]
        raise ValueError(f'ID{ident}: неоднозначная геометрия DXF: {[p.name for p in matches]}')
    return matches[0] if matches else None


def reference_parts_from_dxf(control_dxf: Path, cfg: Config):
    """Optional *validation*, not the BOM source. The DXF is never changed.

    Useful during commissioning and for teaching unknown figure/rectangle flags.
    We only trust it if every PPU ID, grade, size and quantity matches the ASM.
    """
    from ..build import scan
    from ..tables import parse_tables
    rows = scan(Path(control_dxf), cfg)
    parts, problems = parse_tables(rows, cfg)
    if problems:
        raise ValueError('Контрольный DXF содержит ошибки парсера: ' +
                         '; '.join(p.reason for p in problems[:4]))
    mapping = {}
    for part in parts:
        if part.part_id in mapping:
            raise ValueError(f'Контрольный DXF содержит повторные строки ID{part.part_id}')
        mapping[part.part_id] = part
    return mapping


def _polygon_is_rect(poly):
    from shapely.geometry import box
    rect = box(*poly.bounds)
    return (rect.area > 0 and poly.symmetric_difference(rect).area <= max(0.001, rect.area*1e-7))


def _export_detail_sources(requests: dict[str, Path], run_dir: Path, *, log: Callable[[str], None],
                           os_readonly_confirmed: bool, edge_closed_confirmed: bool,
                           app_factory=None, running_check=None):
    if not requests: return {}
    if not os_readonly_confirmed or not edge_closed_confirmed:
        raise SafetyError('COM DFT-экспорт разрешён только с правами Windows read-only и закрытым CAD')
    check = running_check or edge_running
    if check():
        raise SafetyError('Сначала закройте Solid Edge')
    stage_dir = run_dir / 'detail_copies'
    stage_dir.mkdir()
    shapes = run_dir / 'shapes'
    shapes.mkdir(exist_ok=True)
    for ident, src in requests.items():
        if not src.is_file():
            raise FileNotFoundError(f'Не найден исходный DFT для ID{ident}: {src}')
    copied = {}
    for ident, src in requests.items():
        path = stage_dir / f'ID{ident}.dft'
        hash_before = sha256_of(src)
        shutil.copy2(src, path)
        if sha256_of(path) != hash_before:
            raise SafetyError(f'ID{ident}: ошибка сравнения хеша DFT-копии')
        copied[ident] = (src, path, hash_before)
    app = None
    initialized = False
    try:
        if app_factory is None:
            import pythoncom
            pythoncom.CoInitialize()
            initialized = True
            app = _start_edge()
        else:
            app = app_factory()
        exported = {}
        for ident, (src, staged, old_hash) in copied.items():
            doc = None
            try:
                log(f'Экспорт геометрии ID{ident}: открываем только копию {staged.name}')
                doc = app.Documents.Open(str(staged))
                out = shapes / f'ID{ident}.dxf'
                doc.SaveAs(str(out))
                if not out.exists() or out.stat().st_size < 100:
                    raise RuntimeError(f'ID{ident}: Solid Edge не создал полноценный DXF')
                import ezdxf
                ezdxf.readfile(str(out))
                exported[ident] = out
            finally:
                if doc is not None:
                    try: doc.Close(False)
                    except Exception as exc: log(f'ВНИМАНИЕ: Close(False) ID{ident}: {exc}')
        return exported
    finally:
        if app is not None:
            try: app.Quit()
            except Exception as exc: log(f'ВНИМАНИЕ: Solid Edge Quit: {exc}')
        if initialized:
            import pythoncom
            pythoncom.CoUninitialize()
        for ident, (src, _, before) in copied.items():
            try:
                if sha256_of(src) != before:
                    log(f'КРИТИЧНО: исходный DFT ID{ident} изменился (причина неизвестна)!')
            except Exception as exc:
                log(f'Не удалось перепроверить SHA-256 ID{ident}: {exc}')


def produce_from_bom(*, payload: dict, run_dir: Path, protected_root: Path,
                     geometry_dir: Path | None, inventory_json: Path | None,
                     auto_export_dft: bool, allow_unknown_rectangles: bool,
                     control_dxf: Path | None, cfg: Config, log: Callable[[str], None],
                     os_readonly_confirmed=False, edge_closed_confirmed=False,
                     app_factory=None, running_check=None):
    records, warnings = extract_ppu(payload)
    if not records:
        raise ValueError('В ASM не обнаружено ППУ')
    log(f'ППУ: {len(records)} уникальных ID, {sum(x["quantity"] for x in records)} вхождений')
    reference = reference_parts_from_dxf(control_dxf, cfg) if control_dxf else None
    if reference is not None:
        if set(reference) != {r['id'] for r in records}:
            raise ValueError('Контрольная DXF и ASM содержат разные ID ППУ')
        for r in records:
            expected = reference[r['id']]
            if (r['mark'] != expected.mark or
                abs(r['dims'][0] - expected.dims[0]) > cfg.geometry_tolerance or
                sorted(r['dims'][1:]) != sorted(expected.dims[1:]) or
                r['quantity'] != expected.quantity):
                raise ValueError(f'ID{r["id"]}: марка/размеры/количество ASM не совпадают с DXF')
        log('КОНТРОЛЬ: все ID/марки/размеры/количества ППУ совпадают с DXF')
    root = Path(protected_root)
    indexed = details_from_inventory(inventory_json, root) if inventory_json else {}
    shape_staging = run_dir / 'shapes'
    shape_staging.mkdir(exist_ok=True)
    # Geometry folder is READ ONLY; copy needed DXFs into the run, never change originals.
    sources = {}
    need_export = {}
    for rec in records:
        ident = rec['id']
        candidate = find_shape_dxf(geometry_dir, ident) if geometry_dir else None
        if candidate:
            sources[ident] = candidate
            continue
        dfts = indexed.get(ident, [])
        if len(dfts) > 1:
            raise ValueError(f'ID{ident}: несколько DFT в SE_Детали, выберите источник вручную')
        ref_figure = bool(reference[ident].figure) if reference else False
        must_probe_geometry = (rec['path_categories'] != ['straight'] or ref_figure)
        if len(dfts) == 1 and auto_export_dft and must_probe_geometry:
            need_export[ident] = dfts[0]
    exported = _export_detail_sources(need_export, run_dir, log=log,
                                     os_readonly_confirmed=os_readonly_confirmed,
                                     edge_closed_confirmed=edge_closed_confirmed,
                                     app_factory=app_factory, running_check=running_check)
    sources.update(exported)
    parts = []
    for row, rec in enumerate(records, 1):
        ident = rec['id']
        source = sources.get(ident)
        is_figure = 'figure' in rec['path_categories']
        is_straight = rec['path_categories'] == ['straight']
        classification = 'straight_folder' if is_straight else 'figure_folder' if is_figure else 'unknown'
        if reference is not None:
            ref_figure = reference[ident].figure
            if is_straight and ref_figure or is_figure and not ref_figure:
                raise ValueError(f'ID{ident}: классификация папки противоречит контрольной DXF')
            is_figure = ref_figure
            classification = 'CONTROL_DXF_FIGURE' if ref_figure else 'CONTROL_DXF_RECTANGLE'
        if source:
            outlines, polygon = load_outlines(source, cfg, expected_dimensions=rec['dims'][1:])
            actual_figure = not _polygon_is_rect(polygon)
            if reference is not None and reference[ident].figure != actual_figure:
                raise ValueError(f'ID{ident}: контур DXF детали не совпадает с флагом Ш контрольной спецификации')
            is_figure = actual_figure
            classification = 'geometry_verified_shape' if is_figure else 'geometry_verified_rectangle'
            staged_dxf = shape_staging / f'ID{ident}.dxf'
            if source != staged_dxf:
                if not staged_dxf.exists():
                    shutil.copy2(source, staged_dxf)
            # _outline_for() will revalidate this geometry when building blocks.
        elif is_figure:
            raise ValueError(f'ID{ident}: фигурная деталь без DXF контура — запрещена подмена прямоугольником')
        elif not is_straight and reference is None:
            if not allow_unknown_rectangles:
                raise ValueError(f'ID{ident}: тип геометрии неизвестен. Нужен DXF детали, '
                                 'или отдельное тестовое разрешение прямоугольника')
            classification = 'UNVERIFIED_ASSUMED_RECTANGLE'
            warnings.append(f'ID{ident}: прямоугольник допущен БЕЗ геометрической проверки (только тест!)')
        rec['geometry_classification'] = classification
        rec['geometry_dxf'] = str(source) if source else None
        part = Part(ident, rec['mark'], rec['dims'], is_figure, 'ASM', 0, row,
                    rec['name'], quantity=rec['quantity'],
                    kind='sheet_shape' if is_figure else 'sheet',
                    designation=rec['name'])
        parts.append(part)
        log(f'ID{ident} ×{part.quantity} {part.mark} {part.dims} — {classification}')
    title = PureWindowsPath(str(payload.get('metadata', {}).get('source_asm') or 'Сборка')).stem
    target = run_dir / (title + '_PPU.dxf')
    block_count, instances, created = generate_from_parts(parts, cfg, target, shape_staging, title)
    manifest = {
        'version': VERSION, 'status': 'TEST_OUTPUT_UNVERIFIED' if warnings else 'BUILT_REQUIRES_REVIEW',
        'source_asm': payload.get('metadata', {}).get('source_asm'),
        'output_dxf': str(target), 'blocks': block_count, 'instances': instances,
        'parts': [{k:(list(v) if isinstance(v, tuple) else v) for k,v in r.items()} for r in records],
        'control_dxf': str(control_dxf) if control_dxf else None,
        'warnings': warnings,
        'note': 'Не передавать в производство без сверки технологической спецификации.',
    }
    json_write(run_dir / 'ppu_manifest.json', manifest)
    return target, manifest


def run_pipeline(*, workspace: Path, protected_root: Path,
                 source_asm: Path | None = None, inspection_json: Path | None = None,
                 geometry_dir: Path | None = None, inventory_json: Path | None = None,
                 control_dxf: Path | None = None,
                 auto_export_dft=False, allow_unknown_rectangles=False, config=None,
                 os_readonly_confirmed=False, edge_closed_confirmed=False,
                 log: Callable[[str], None] = print,
                 app_factory=None, running_check=None):
    if (source_asm is None) == (inspection_json is None):
        raise ValueError('Укажите либо одну ASM, либо ранее полученный BOM JSON')
    sources = [x for x in (source_asm, inspection_json, geometry_dir, inventory_json, control_dxf) if x]
    workspace, root = safe_workspace(workspace, protected_root, other_sources=sources)
    if not os_readonly_confirmed and (source_asm or auto_export_dft):
        raise SafetyError('Реальные права ОС read-only на ВСЕ связанные модели обязательны')
    if not edge_closed_confirmed and (source_asm or auto_export_dft):
        raise SafetyError('Для COM-обработки сначала закройте Solid Edge')
    if source_asm:
        path, payload = run_inspection(source=source_asm, protected_root=root,
            workspace=workspace, os_readonly_confirmed=os_readonly_confirmed,
            edge_closed_confirmed=edge_closed_confirmed,
            log=log, app_factory=app_factory, running_check=running_check)
        run_dir = Path(path).parent
    else:
        payload = json.loads(Path(inspection_json).read_text(encoding='utf-8'))
        run_dir = workspace / 'runs' / (datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') +
                                      '_' + uuid.uuid4().hex[:8])
        run_dir.mkdir(parents=True, exist_ok=False)
        json_write(run_dir / 'bom_inspection.json', payload)
    try:
        target, manifest = produce_from_bom(payload=payload, run_dir=run_dir,
             protected_root=root, geometry_dir=geometry_dir, inventory_json=inventory_json,
             auto_export_dft=auto_export_dft, allow_unknown_rectangles=allow_unknown_rectangles,
             control_dxf=control_dxf, cfg=config or Config(), log=log,
             os_readonly_confirmed=os_readonly_confirmed,
             edge_closed_confirmed=edge_closed_confirmed,
             app_factory=app_factory, running_check=running_check)
        log(f'РЕЗУЛЬТАТ: {target}')
        return target, manifest
    except Exception as exc:
        json_write(run_dir / 'pipeline_error.json', {
            'status': 'BLOCKED_NO_OUTPUT', 'reason': f'{type(exc).__name__}: {exc}',
            'source_asm': str(source_asm or inspection_json),
        })
        log(f'ОШИБКА: {exc} · журнал {run_dir / "pipeline_error.json"}')
        raise
