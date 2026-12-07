"""Material layers compatible with the user's Pron.dxf cutting layouts.

Only outer INSERTs use a material layer: entities INSIDE blocks remain 0/ByLayer.
This is essential for AutoCAD layer-0 inheritance and for clean merging.
"""
from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from pathlib import Path
import json
import re

import ezdxf

from .model import Config, Part

MATERIAL_GRADE = re.compile(r"^\s*([A-Za-z]+)\s*(\d+)\s*[-/_]\s*(\d+)\s*$", re.I)
SIZE_WORD = re.compile(r"(?<!\w)размер(?!\w)", re.I)
MATERIAL_LAYER = re.compile(r"^[A-Z]{1,8}\s+\d+_\d+\s+s\d+(?:\.\d+)?$", re.I)


def built_in_palette() -> dict[str, dict]:
    """Names and actual ACI colors of relevant layers in provided Pron.dxf."""
    return json.loads(files('ppu_manager').joinpath('layer_palette.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=8)
def _palette_from_dxf(filename: str) -> dict[str, dict]:
    template = ezdxf.readfile(filename)
    result = {}
    for layer in template.layers:
        if (MATERIAL_LAYER.fullmatch(layer.dxf.name) or layer.dxf.name.upper() == 'SP'
                or layer.dxf.name.casefold() == 'размерный ппу'
                or layer.dxf.name in {'Узел_сборка_комплектация', 'Разделители'}):
            result[layer.dxf.name] = {
                'aci_color': abs(layer.dxf.color),
                'linetype': layer.dxf.linetype,
            }
    if not result:
        raise ValueError('В DXF-шаблоне нет слоёв ST ... s..., SP или Размерный ППУ')
    return result


def get_layer_palette(cfg: Config) -> dict[str, dict]:
    palette = built_in_palette() if not cfg.layer_template else {}
    if cfg.layer_template:
        path = Path(cfg.layer_template).expanduser().resolve()
        if not path.is_file() or path.suffix.lower() != '.dxf':
            raise ValueError(f'Невозможно прочитать DXF-шаблон слоёв: {path}')
        # Custom reference wins if it contains an already known layer.
        palette.update(_palette_from_dxf(str(path)))
    return palette


def material_layer(part: Part, cfg: Config, palette: dict[str, dict]) -> tuple[str, dict, str]:
    """Return layer name, definition and optional warning, never guess a known color."""
    if cfg.layer_mode == 'zero':
        return '0', {'aci_color': 7, 'linetype': 'Continuous'}, ''
    if cfg.layer_mode != 'material':
        raise ValueError(f'Invalid layer_mode: {cfg.layer_mode!r}')
    if SIZE_WORD.search(part.designation):
        # An explicit 'размер' in the part DESIGNATION wins over grade/thickness.
        # Match the source spelling to prevent layer-name duplicates on merge.
        name = next((key for key in palette if key.casefold() == cfg.size_layer.casefold()), cfg.size_layer)
    elif part.kind == 'block_shape':
        name = cfg.sp_layer
    else:
        match = MATERIAL_GRADE.fullmatch(part.mark)
        if not match:
            raise ValueError(f'Материальный слой: непонятная марка {part.mark!r} (ID={part.part_id})')
        prefix, a, b = match.groups()
        thickness = float(part.dims[0])
        if not 0 < thickness < 100000:
            raise ValueError(f'Материальный слой: недопустимая толщина {thickness} (ID={part.part_id})')
        suffix = str(int(thickness)) if thickness.is_integer() else f'{thickness:g}'
        name = f'{prefix.upper()} {a}_{b} s{suffix}'
        if part.material_variant:
            # Material subtypes such as голубой Т-6280, лавандовый or PG
            # must not silently share the standard material layer.
            variant = re.sub(r'[^\wА-Яа-я-]+', '_', part.material_variant).strip('_')[:55]
            if not variant:
                raise ValueError('Unrepresentable material variant')
            name += '_' + variant

    if name in palette:
        return name, palette[name], ''
    # Unseen thickness still gets its own material layer, but never a made-up
    # "equivalent" ACI color. White is a conspicuous neutral fallback.
    return name, {'aci_color': cfg.unknown_layer_color, 'linetype': 'Continuous'}, (
        f'Слой {name!r} отсутствует в раскладках — создан с цветом ACI '
        f'{cfg.unknown_layer_color}; при необходимости задай его цвет в шаблоне.')


def ensure_layer(doc, name: str, definition: dict):
    if name == '0':
        return
    if name not in doc.layers:
        linetype = definition.get('linetype', 'Continuous')
        # ezdxf.new() always has Continuous. Avoid a dangling linetype ref
        # when the source layout has a proprietary custom linetype.
        if linetype not in doc.linetypes:
            linetype = 'Continuous'
        doc.layers.new(name, dxfattribs={
            'color': int(definition.get('aci_color', 7)),
            'linetype': linetype,
        })
