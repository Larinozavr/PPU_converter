"""Group/order parts and draw the manufacturing part sheet (DXF-only).

All distances are mm. BLOCK internals live on 0/ByLayer; the INSERT uses its
material layer. The frame, separators, and assembly title are sheet entities.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from ezdxf.enums import TextEntityAlignment

from .model import Config, Part
from .tables import norm_text, EXPLICIT_ID, flatten_texts

FRAME_LAYER = 'Узел_сборка_комплектация'
SEPARATOR_LAYER = 'Разделители'


@dataclass(frozen=True)
class Item:
    part: Part
    width: float
    height: float
    section: str
    grade: str
    thickness: float


def section_for(part: Part, cfg: Config) -> str:
    if cfg.layer_mode == 'material':
        if part.layer_name.casefold() == cfg.sp_layer.casefold():
            return 'SP'
        if part.layer_name.casefold() == cfg.size_layer.casefold():
            return cfg.size_layer
    return 'Листовой ППУ' if part.kind != 'block_shape' else 'SP'


def _mark_sort_key(mark: str) -> tuple:
    numbers = tuple(int(n) for n in re.findall(r'\d+', mark))
    return (re.sub(r'\d+', '', mark).casefold(), numbers, mark.casefold())


def _sorting(item: Item):
    # Grade, then increasing thickness; size and SP are separate, last groups.
    order = {'Листовой ППУ': 0, 'SP': 2}
    rank = order.get(item.section, 1)
    return (rank, _mark_sort_key(item.grade), item.thickness)


def ordered_items(planned, cfg: Config) -> list[Item]:
    items = [Item(part, w, h, section_for(part, cfg),
                  part.mark + (' ' + part.material_variant if part.material_variant else ''),
                  float(part.dims[0]))
             for part, w, h in planned]
    return sorted(items, key=_sorting)


def transition(a: Item, b: Item) -> str | None:
    if a.section != b.section or a.grade != b.grade:
        return 'material'
    if abs(a.thickness - b.thickness) > 1e-6:
        return 'thickness'
    return None


def group_gap(a: Item, b: Item, cfg: Config) -> float:
    """Between blocks: 20 mm ordinary, or 10 mm on EACH side of a separator.

    `thickness_gap`/`material_gap` remain loadable for v0.9 config compatibility,
    but their old values are not used in the v1.0 separator layout.
    """
    return 2.0 * cfg.separator_clearance if transition(a, b) else cfg.vertical_gap


def _title_candidates(source) -> list[str]:
    matches = []
    for ins in source.modelspace().query('INSERT'):
        name = ins.dxf.name.upper()
        if not ('ANNOT' in name or 'STAMP' in name or 'ШТАМП' in name):
            continue
        values = [cell.text.strip() for cell in flatten_texts([ins]) if cell.text.strip()]
        for value in values:
            if not EXPLICIT_ID.search(value) or len(value) < 12:
                continue
            if re.search(r'(?i)\b(?:ППУ|СП)\s*(?:ST|ID|ИД|\d)', value):
                continue
            if re.search(r'(?i)(?:размер|\d+\s*мм)', value):
                continue
            matches.append(value)
    return matches


def _clean_title(text: str) -> str:
    """Normalize only spacing; preserve the actual engineering designation."""
    return ' '.join(norm_text(text).split()).strip()


def assembly_name(source, path) -> tuple[str, bool]:
    """Pick the assembly title, never a longer caption of an unrelated part.

    Solid Edge exports many SEANNOT_GROUP* inserts.  Their text includes
    component captions, and choosing the *longest* one gave unrelated items
    priority over the actual assembly (e.g. a washer instead of ID51149).

    The source basename is the authority when it contains an explicit ID:
    match that exact designation in the annotations, otherwise use the source
    basename as a safe fallback.  Do not guess by approximate names, and do
    not use an annotation with a different ID.

    For generically named files without an explicit ID, retain compatibility
    with the traditional stamp name extraction.
    """
    basename = _clean_title(path.stem)
    source_ids = set(EXPLICIT_ID.findall(basename))

    labelled = []
    for ins in source.modelspace().query('INSERT'):
        for cell in flatten_texts([ins]):
            m = re.search(r'(?i)^(?:наименование\s+сборки|название\s+сборки)\s*[:：]\s*(.+)$', cell.text)
            if m and m.group(1).strip():
                labelled.append(_clean_title(m.group(1)))

    # Once the filename contains a part/assembly ID, never substitute a
    # mismatching annotation; only an exact designation is authoritative.
    if source_ids:
        for candidate in [*labelled, *_title_candidates(source)]:
            if candidate.casefold() == basename.casefold():
                return candidate, True
        return basename, False

    if labelled:
        return labelled[0], True
    candidates = _title_candidates(source)
    if candidates:
        return sorted(candidates, key=lambda s: (len(s), s), reverse=True)[0], True
    return basename, False


def _title_size_hint(doc, title: str, target_width: float, cfg: Config) -> float:
    """Estimate aligned TEXT cap height to reserve a safe header band.

    The actual proportional fit is performed by AutoCAD via TEXT ALIGNED;
    font measurement only determines the *vertical space* to reserve.
    """
    try:
        style = doc.styles.get('PPU_LABEL')
        font = style.make_font(1.0)
        at_unit_height = font.text_width(title)
    except Exception:
        at_unit_height = len(title) * cfg.title_char_width
    # Allow for different substituted Arial metrics in AutoCAD.
    at_unit_height = max(float(at_unit_height), 0.5)
    return target_width / at_unit_height


def draw_sheet(doc, planned, cfg: Config, title: str, palette) -> None:
    from .layers import ensure_layer

    frame_style = palette.get(FRAME_LAYER, {'aci_color': 150, 'linetype': 'DASHED'})
    separator_style = palette.get(SEPARATOR_LAYER, {'aci_color': 1, 'linetype': 'DASHDOT'})
    ensure_layer(doc, FRAME_LAYER, frame_style)
    ensure_layer(doc, SEPARATOR_LAYER, separator_style)

    items = ordered_items(planned, cfg)
    if not items:
        return

    # A title is one AutoCAD TEXT line; line breaks in a rare source title are
    # folded to spaces to preserve its 90%-width requirement.
    title = ' '.join(title.split()) or 'Без названия'
    changes = [transition(a, b) for a, b in zip(items, items[1:])]
    gaps = [group_gap(a, b, cfg) for a, b in zip(items, items[1:])]
    longest = len(title)
    minimum_width_for_legibility = longest * cfg.title_min_height * cfg.title_char_width
    widest = max(item.width for item in items)
    frame_width = max(widest, cfg.min_frame_inner_width, minimum_width_for_legibility) + 2 * cfg.frame_margin
    center_x = frame_width / 2.0
    title_start = frame_width * (1 - cfg.title_width_fraction) / 2.0
    title_end = frame_width - title_start
    target_width = title_end - title_start

    title_size_hint = _title_size_hint(doc, title, target_width, cfg)
    # A separate header rule is exactly 10 mm above the first part.
    # Reserve room for the approximate font cap height (and descenders).
    title_band = max(cfg.title_band_height, 20.0 + 1.7 * title_size_hint)
    body_height = sum(item.height for item in items) + sum(gaps)
    frame_height = cfg.frame_margin * 2 + title_band + body_height
    first_part_top = frame_height - cfg.frame_margin - title_band
    msp = doc.modelspace()

    # TEXT + ALIGNED gives a *true* width of 90% of the exterior frame,
    # proportional scaling done by the CAD application, not a wider MTEXT box.
    # Layer 0 / ByLayer as required for merge-friendly title styling.
    header_separator_y = first_part_top + cfg.separator_clearance
    title_baseline = header_separator_y + 6.0 + 0.35 * title_size_hint
    title_entity = msp.add_text(title, dxfattribs={
        'height': max(title_size_hint, 0.1),
        'style': 'PPU_LABEL',
        'layer': '0', 'color': 256,
    })
    title_entity.set_placement(
        (title_start, title_baseline, 0),
        (title_end, title_baseline, 0),
        align=TextEntityAlignment.ALIGNED,
    )
    # All separator lines run boundary-to-boundary: no shortened ends.
    msp.add_line((0, header_separator_y), (frame_width, header_separator_y),
                 dxfattribs={'layer': SEPARATOR_LAYER, 'color': 256})

    top = first_part_top
    for index, item in enumerate(items):
        bottom = top - item.height
        msp.add_blockref(item.part.block_name, (center_x - item.width / 2, bottom, 0),
                         dxfattribs={'layer': item.part.layer_name, 'color': 256})
        if index < len(items)-1:
            gap = gaps[index]
            kind = changes[index]
            if kind:
                # Gap is exactly 2*separator_clearance. Both clearances equal
                # 10mm by default regardless of material/thickness transition.
                line_y = bottom - cfg.separator_clearance
                msp.add_line((0, line_y), (frame_width, line_y),
                             dxfattribs={'layer': SEPARATOR_LAYER, 'color': 256,
                                         'lineweight': 50 if kind == 'material' else 25})
            top = bottom - gap
    msp.add_lwpolyline([(0, 0), (frame_width, 0),
                        (frame_width, frame_height), (0, frame_height)],
                       close=True, dxfattribs={'layer': FRAME_LAYER, 'color': 256})
