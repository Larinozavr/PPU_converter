"""Read Solid Edge BOM INSERT blocks and extract foam parts without touching other materials.

Version 0.2: understand real BOMs with columns «Кол», «a», «b», and thickness
embedded in «Обозначение»; preserve backwards compatibility with 3-D fields.
"""
import re
from statistics import median
from .model import Cell, TableRow, Part, Issue, Config

PAIR = re.compile(r"(?<![\d])(?P<a>\d+(?:[.,]\d+)?)\s*[xх×*]\s*(?P<b>\d+(?:[.,]\d+)?)(?![\d])", re.I)
TRIPLE = re.compile(r"(?<![\d])(?P<a>\d+(?:[.,]\d+)?)\s*[xх×*]\s*(?P<b>\d+(?:[.,]\d+)?)\s*[xх×*]\s*(?P<c>\d+(?:[.,]\d+)?)(?![\d])", re.I)
EXPLICIT_ID = re.compile(r"(?i)(?<!\w)(?:ID|ИД|КОД)\s*[:№#-]?\s*(\d+)\b")
NUMBER = re.compile(r"^\d+$")
THICKNESS_MM = re.compile(r"(?i)(?<!\d)(\d+(?:[.,]\d+)?)\s*мм\b")
# Require BOTH grade numbers; a bare `ST 25` must not win over `ST 25-37`.
# Also support the manufacturer's hyphen notation, with or without `ST`.
FOAM_GRADE = re.compile(
    r"(?i)(?<![\w])(?:ППУ\s*)?(?P<family>[A-Z]{1,8})\s*"
    r"(?P<first>\d{1,3})\s*[-/–—]\s*(?P<second>\d{1,3})(?!\d)"
)
# Historical shop designation 'ППУ 16-20' means 'ST 16/20'.
FOAM_GRADE_LEGACY = re.compile(
    r"(?i)(?<!\w)ППУ\s*(?P<first>\d{1,3})\s*[-/–—]\s*(?P<second>\d{1,3})(?!\d)"
)
SP_MARKER = re.compile(r"(?i)(?<!\w)СП\s*(?:ID|ИД)\s*\d+\b")


def norm_text(s):
    # AutoCAD DXF can contain escaped unicode sequences (e.g. \\U+041F), but
    # Solid Edge BOM TEXT in the example is already decoded by ezdxf.
    # Older DXF versions escape Cyrillic as literal AutoCAD \U+NNNN tokens.
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    return re.sub(r"\s+", " ", s.replace("\\P", " ").replace("\u00a0", " ")).strip()


def flatten_texts(entities, depth=0):
    if depth > 12:
        raise ValueError("Too many levels of nested blocks")
    for ent in entities:
        typ = ent.dxftype()
        if typ in ("TEXT", "ATTRIB", "ATTDEF", "MTEXT"):
            value = ent.plain_text() if typ == "MTEXT" else ent.dxf.get("text", "")
            value = norm_text(value)
            if value:
                point = ent.dxf.insert
                size = float(ent.dxf.get("char_height", 1.0) if typ == "MTEXT" else ent.dxf.get("height", 1.0))
                yield Cell(value, float(point.x), float(point.y), max(size, 0.1))
        elif typ == "INSERT":
            for a in ent.attribs:
                yield from flatten_texts([a], depth + 1)
            for instance in ent.multi_insert() if ent.mcount > 1 else [ent]:
                yield from flatten_texts(instance.virtual_entities(), depth + 1)


def group_rows(cells, tolerance=0):
    if not cells:
        return []
    tol = tolerance if tolerance > 0 else max(0.05, median(c.height for c in cells) * 0.70)
    grouped = []
    for cell in sorted(cells, key=lambda c: (-c.y, c.x)):
        closest = min((i for i in range(len(grouped)) if abs(grouped[i][0].y - cell.y) <= tol),
                      key=lambda i: abs(grouped[i][0].y - cell.y), default=None)
        if closest is None:
            grouped.append([cell])
        else:
            grouped[closest].append(cell)
    return [sorted(row, key=lambda c: c.x) for row in grouped]


def scan_tables(doc, cfg: Config):
    rows = []
    for i, ins in enumerate(doc.modelspace().query("INSERT"), start=1):
        name = f"{ins.dxf.name}#{i}"
        instances = ins.multi_insert() if ins.mcount > 1 else [ins]
        for instance in instances:
            cells = list(flatten_texts([instance]))
            for row_num, cellrow in enumerate(group_rows(cells, cfg.row_tolerance), start=1):
                rows.append(TableRow(name, i, row_num, cellrow))
    return rows


def _at(cells, idx, field):
    if idx is None:
        return None
    if idx < 0 or idx >= len(cells):
        raise ValueError(f"{field}: column {idx} missing; row has {len(cells)} cells")
    return cells[idx].text


def _num(s):
    try:
        n = float(s.replace(" ", "").replace(",", "."))
    except ValueError as ex:
        raise ValueError(f"not a number: {s!r}") from ex
    if not 0 < n < 1e8:
        raise ValueError(f"invalid dimension: {n}")
    return n


def headers_for_tables(rows):
    """BOM column positions are stored in world units, never positional row indices."""
    columns = {}
    for row in rows:
        candidates = {c.text.strip().casefold(): c.x for c in row.cells}
        if 'a' in candidates and 'b' in candidates and any(x in candidates for x in ('кол', 'кол.','кол-во')):
            columns[row.table_index] = {
                'a': candidates['a'], 'b': candidates['b'],
                'qty': next(candidates[k] for k in ('кол','кол.','кол-во') if k in candidates),
            }
    return columns


def _by_column(cells, anchor, max_distance=13.0):
    """Right/left justified DXF TEXT insert is a few millimeters off header center."""
    if anchor is None:
        return None
    valid = [c for c in cells if abs(c.x-anchor) <= max_distance]
    if not valid:
        return None
    return min(valid, key=lambda c: abs(c.x-anchor)).text


def _designation_dimensions(designation: str):
    """Only finished dimensions from the part designation, never stock material.

    Supports `100x630x1390 ID...` and `20 мм 1390x220 ID...`.
    An ambiguous designation must not produce guessed manufacturing geometry.
    """
    triples = list(TRIPLE.finditer(designation))
    if len(triples) > 1:
        raise ValueError('multiple finished size triples in designation')
    if triples:
        match = triples[0]
        return tuple(_num(match.group(k)) for k in ('a', 'b', 'c'))
    pairs = list(PAIR.finditer(designation))
    thick = THICKNESS_MM.search(designation)
    if len(pairs) > 1:
        raise ValueError('multiple finished size pairs in designation')
    if pairs and thick:
        return (_num(thick.group(1)), _num(pairs[0].group('a')),
                _num(pairs[0].group('b')))
    return None


def _material_variant(cells, designation_text):
    """Do not collapse colored/PG foam into the standard grade by accident."""
    source = next((c.text for c in cells
                   if c.text != designation_text and
                   (FOAM_GRADE.search(c.text) or FOAM_GRADE_LEGACY.search(c.text))), '')
    grade = FOAM_GRADE.search(source) or FOAM_GRADE_LEGACY.search(source)
    if not grade:
        return ''
    after = source[grade.end():]
    after = re.sub(r'^\s*\([^)]*\)', '', after)  # stock billet triple
    note = norm_text(after).strip(' ,;-')
    # 'размер заготовки' and similar instructions are stock annotations,
    # not different material grades / colors.
    if re.match(r'(?i)^(?:размер|габарит|заготовк)\b', note):
        return ''
    return note


def _same_planar_extents(expected: tuple[float, float], actual: tuple[float, float], tol: float):
    """BOM a,b can swap the order of size fields without changing the part."""
    return all(abs(a-b) <= tol for a, b in zip(sorted(expected), sorted(actual)))


def parse_row(row: TableRow, cfg: Config, headers=None):
    cells = row.cells
    full = " ".join(c.text for c in cells)
    if not re.search(cfg.ppu_pattern, full):
        return None
    # "EN 10270-1" is a wire standard, not a new foam brand. When an
    # arbitrary family is used without a ППУ token, require a standalone
    # grade cell; never infer foam merely from a generic letter/number pair.
    if (not re.search(r'(?i)ППУ|\bPU\b', full) and
            not any(FOAM_GRADE.fullmatch(c.text.strip()) for c in cells)):
        return None
    # A material name in a drawing stamp is NOT a part position.
    if (not EXPLICIT_ID.search(full) and not headers and cfg.id_column is None
            and not any(NUMBER.fullmatch(c.text.strip()) for c in cells)):
        return None
    # Prefer the designation (the cell containing ID) over the stock material
    # entry, which can have different numbers for the original foam block.
    designation_cells = [c.text for c in cells if EXPLICIT_ID.search(c.text)]
    # Keep the actual designation apart from material, dimensions and other BOM cells.
    # Layer selection must not react to 'размер' accidentally present in stock notes.
    designation_text = designation_cells[0] if designation_cells else ''
    if cfg.mark_column is not None:
        preferred = [_at(cells, cfg.mark_column, "mark_column")]
    else:
        preferred = designation_cells
    candidates = preferred + [c.text for c in cells if c.text not in preferred] + [full]
    grade = next((match for value in candidates if (match := FOAM_GRADE.search(value))), None)
    if grade:
        mark = f"{grade.group('family').upper()} {grade.group('first')}/{grade.group('second')}"
    else:
        legacy_grade = next((m for value in candidates
                             if (m := FOAM_GRADE_LEGACY.search(value))), None)
        if legacy_grade:
            mark = f"ST {legacy_grade.group('first')}/{legacy_grade.group('second')}"
        else:
            # Preserve explicitly configured legacy patterns. Never silently
            # reinterpret an unknown new letter-grade as ST.
            legacy = next((m for value in candidates
                           if (m := re.search(cfg.mark_pattern, value))), None)
            if legacy:
                mark = re.sub(r"\s+", " ", legacy.group(0)).replace(" / ", "/")
            else:
                if not EXPLICIT_ID.search(full) and not re.search(r'\d+\s*[xх×]\s*\d+', full):
                    return None
                raise ValueError("PPU part has no recognizable material grade")
    is_sp = bool(SP_MARKER.search(full))

    if cfg.id_column is not None:
        id_text = _at(cells, cfg.id_column, "id_column")
        id_match = EXPLICIT_ID.search(id_text)
        part_id = id_match.group(1) if id_match else id_text.strip()
        if not NUMBER.fullmatch(part_id):
            raise ValueError(f"ID must contain digits only: {part_id!r}")
    else:
        matches = EXPLICIT_ID.findall(full)
        if len(matches) == 1:
            part_id = matches[0]
        elif len(matches) > 1:
            raise ValueError("multiple explicit IDs")
        else:
            candidates = [c.text for c in cells if NUMBER.fullmatch(c.text)]
            if len(candidates) != 1:
                raise ValueError("ID ambiguous; configure id_column")
            part_id = candidates[0]

    if cfg.dimension_columns is not None:
        if len(cfg.dimension_columns) != 3:
            raise ValueError("dimension_columns needs 3 zero-based indices")
        dims = tuple(_num(_at(cells, idx, "dimension_columns")) for idx in cfg.dimension_columns)
    else:
        anchors = headers or {}
        part_a = _by_column(cells, anchors.get('a'))
        part_b = _by_column(cells, anchors.get('b'))
        has_ab = part_a is not None and part_b is not None
        if (part_a is None) != (part_b is None):
            raise ValueError('incomplete a/b columns for PPU part')
        finished = _designation_dimensions(designation_text)
        if is_sp:
            if not has_ab:
                raise ValueError('СП needs verified a/b columns and its profile DXF')
            # The third finished dimension comes from two verified projections.
            dims = (0.0, _num(part_a), _num(part_b))
        elif finished is not None:
            # The designation names the FINISHED part. A material triple such
            # as (20x2000x2000) is STOCK and must never supply planar sizes.
            if has_ab:
                actual = (_num(part_a), _num(part_b))
                if not _same_planar_extents(finished[1:], actual, cfg.geometry_tolerance):
                    raise ValueError('designation dimensions disagree with a/b columns: '
                                     f'{finished[1:]} vs {actual}')
                dims = (finished[0], *actual)  # prefer orientation of a/b
            else:
                dims = finished
        elif has_ab:
            # Some BOMs omit the finished sizes from the designation, but
            # provide explicit a,b. Only then may stock provide thickness.
            thickness = THICKNESS_MM.search(designation_text)
            if thickness:
                thick = _num(thickness.group(1))
            else:
                material_triple = next((TRIPLE.search(c.text) for c in cells
                                        if not EXPLICIT_ID.search(c.text) and TRIPLE.search(c.text)), None)
                if material_triple is None:
                    raise ValueError('a/b present but sheet thickness not found')
                thick = _num(material_triple.group('a'))
            dims = (thick, _num(part_a), _num(part_b))
        else:
            # Old legacy tables can store a bare size triple in an independent
            # dimensions cell. A triple embedded in a material description is
            # explicitly NOT a part size; fail closed rather than draw stock.
            standalone = [TRIPLE.fullmatch(c.text.strip()) for c in cells]
            standalone = [m for m in standalone if m is not None]
            if len(standalone) != 1:
                raise ValueError('no finished part dimensions: need designation dimensions '
                                 'or a/b columns (stock sheet size ignored)')
            dims = tuple(_num(standalone[0].group(k)) for k in ('a', 'b', 'c'))

    if cfg.shape_column is not None:
        fig_text = _at(cells, cfg.shape_column, "shape_column")
        figure = bool(re.search(r"(?<!\w)" + re.escape(cfg.figure_marker) + r"(?!\w)", fig_text, re.I))
    else:
        figure = bool(re.search(r"(?<!\w)" + re.escape(cfg.figure_marker) + r"(?!\w)", full, re.I))

    qty_txt = _by_column(cells, (headers or {}).get('qty'))
    qty = 1
    if qty_txt:
        try:
            qty = int(qty_txt)
        except ValueError as exc:
            raise ValueError(f"invalid quantity: {qty_txt!r}") from exc
        if not 1 <= qty <= 1000:
            raise ValueError(f"quantity out of range: {qty}")
    # "СП ID..." is foam machined from a block, not from a flat sheet.
    # The first number in the material's triple describes the stock, NOT a
    # verified finished-part thickness. Keep stock and finished dimensions
    # separate and disable production output until actual profile is checked.
    stock = TRIPLE.search(full) if is_sp else None
    stock_dimensions = tuple(_num(stock.group(n)) for n in ('a', 'b', 'c')) if stock else None
    return Part(part_id, mark, dims, figure or is_sp, row.table, row.table_index, row.number, row.text,
                quantity=qty, kind='block_shape' if is_sp else ('sheet_shape' if figure else 'sheet'),
                stock_dimensions=stock_dimensions, designation=designation_text,
                material_variant=_material_variant(cells, designation_text))


def _view_key(part: Part):
    """A part printed in multiple Solid Edge BOM *views*, not extra quantity.

    Planar a,b axis orientation can differ between views; sheet thickness,
    mark, manufacturing type, and the full designation must still agree.
    """
    return (part.part_id, part.mark, part.dims[0],
            tuple(sorted(part.dims[1:])), part.kind, part.figure, part.quantity,
            norm_text(part.designation).casefold(), part.material_variant.casefold())


def _remove_duplicate_bom_views(parts, headers, issues):
    """Keep all repeated rows in ONE BOM; deduplicate copies across BOMs.

    The BOM with a/b headers is more complete than a presentation-only view.
    Conflicting definitions across BOMs are quarantined, not manufactured.
    """
    by_id = {}
    for part in parts:
        by_id.setdefault(part.part_id, []).append(part)
    rejected = set()
    for part_id, candidates in by_id.items():
        if len({p.table_index for p in candidates}) < 2:
            continue
        if len({_view_key(p) for p in candidates}) > 1:
            # One ID, two incompatible interpretations across separate tables:
            # don't guess which would be safe to send to production.
            rejected.add(part_id)
            first = candidates[0]
            issues.append(Issue(first.table, first.row_number, first.raw,
                                f'ID={part_id}: conflicting dimensions/grade/quantity '
                                'between BOM tables; no block generated'))
    selected = {}
    for part_id, candidates in by_id.items():
        if part_id in rejected:
            continue
        if len({p.table_index for p in candidates}) > 1:
            def rank(p):
                return (int({'a','b'} <= set(headers.get(p.table_index, {}))),
                        p.table_index)
            selected[part_id] = max(candidates, key=rank).table_index
    return [p for p in parts if p.part_id not in rejected and
            (p.part_id not in selected or p.table_index == selected[p.part_id])]


def parse_tables(rows, cfg: Config):
    parts, errors = [], []
    by_table = headers_for_tables(rows)
    for row in rows:
        try:
            part = parse_row(row, cfg, by_table.get(row.table_index))
            if part is not None:
                parts.append(part)
        except ValueError as ex:
            errors.append(Issue(row.table, row.number, row.text, str(ex)))
    parts = _remove_duplicate_bom_views(parts, by_table, errors)
    # A compact Solid Edge BOM prints СП ID, grade and quantity but has no
    # dimensions. Only suppress its "missing a/b" diagnostic if an expanded
    # view supplies the SAME ID with a compatible grade and quantity.
    detailed = {p.part_id: p for p in parts if p.kind == 'block_shape'}
    filtered = []
    for issue in errors:
        if issue.reason != 'СП needs verified a/b columns and its profile DXF':
            filtered.append(issue)
            continue
        ids = EXPLICIT_ID.findall(issue.text)
        if len(ids) != 1 or ids[0] not in detailed:
            filtered.append(issue)
            continue
        verified = detailed[ids[0]]
        material = FOAM_GRADE.search(issue.text) or FOAM_GRADE_LEGACY.search(issue.text)
        family = material.groupdict().get('family') or 'ST' if material else None
        grade_mark = (f"{family.upper()} {material.group('first')}/{material.group('second')}"
                      if material else None)
        cells = [x.strip() for x in issue.text.split(' | ')]
        simple_qty = int(cells[-1]) if cells and NUMBER.fullmatch(cells[-1]) else None
        if grade_mark == verified.mark and simple_qty == verified.quantity:
            continue  # duplicate, lower-detail presentation of the same BOM line
        filtered.append(Issue(issue.table, issue.row, issue.text,
                              'conflicting grade/quantity between collapsed and detailed BOM views'))
    return parts, filtered
