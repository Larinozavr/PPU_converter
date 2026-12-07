from dataclasses import dataclass, field
from pathlib import Path
import json

@dataclass
class Config:
    mark_pattern: str = r"(?i)\b[A-Z]{1,8}\s*\d+\s*[-/]\s*\d+\b"
    ppu_pattern: str = r"(?i)ППУ|\bPU\b|\b[A-Z]{1,8}\s*\d+\s*[-/]\s*\d+\b"
    row_tolerance: float = 0.0
    id_column: int | None = None
    mark_column: int | None = None
    dimension_columns: list[int] | None = None
    shape_column: int | None = None
    figure_marker: str = "Ш"
    contour_layer: str | None = None
    contour_flatten_tolerance: float = 0.2
    geometry_tolerance: float = 3.0
    allow_shape_size_mismatch: bool = False
    label_height_fraction: float = 0.75
    label_width_per_character: float = 0.85
    parts_per_row_width: float = 12000.0
    part_spacing: float = 150.0  # deprecated; ignored since v0.4
    vertical_gap: float = 20.0    # clear distance between consecutive blocks in mm
    frame_margin: float = 20.0   # margin outside all part contours in mm
    # v0.9 compatibility: legacy gap keys accepted but ignored since v1.0.
    thickness_gap: float = 35.0
    material_gap: float = 50.0
    separator_clearance: float = 10.0  # clear distance separator <-> part, mm
    title_width_fraction: float = 0.90  # true aligned title / exterior frame width
    title_band_height: float = 40.0  # separate title header inside frame
    title_min_height: float = 8.0
    title_max_height: float = 16.0
    title_char_width: float = 0.66
    min_frame_inner_width: float = 250.0
    layer_mode: str = 'material'  # 'material' (default), or 'zero' legacy
    layer_template: str | None = None  # optional reference layout DXF; overrides built-in colors
    sp_layer: str = 'SP'
    sp_mode: str = 'outside_frame'  # 'outside_frame' (new) or 'orthographic' (legacy)
    sp_stack_gap: float = 20.0
    sp_frame_bounds: list[float] | None = None  # explicit frame for unusual templates
    sp_detached_internal_area_ratio: float = 0.01  # tiny detached missing-bridge feature
    sp_reviewed_profiles: dict[str, dict] = field(default_factory=dict)  # explicit technologist-approved 2D views
    size_layer: str = 'Размерный ППУ'  # part designation contains separate word 'размер'
    unknown_layer_color: int = 7  # never invent material colors

    @classmethod
    def load(cls, filename: str | None):
        if not filename:
            return cls()
        source = Path(filename).expanduser().resolve()
        result = cls(**json.loads(source.read_text(encoding="utf-8")))
        if result.layer_template and not Path(result.layer_template).is_absolute():
            result.layer_template = str(source.parent / result.layer_template)
        return result

@dataclass
class Cell:
    text: str
    x: float
    y: float
    height: float

@dataclass
class TableRow:
    table: str
    table_index: int
    number: int
    cells: list[Cell]

    @property
    def text(self):
        return " | ".join(c.text for c in self.cells)

@dataclass
class Part:
    part_id: str
    mark: str
    dims: tuple[float, float, float]
    figure: bool
    table: str
    table_index: int
    row_number: int
    raw: str
    shape_path: Path | None = None
    warning: str = ""
    block_name: str = ""
    quantity: int = 1
    kind: str = "sheet"
    stock_dimensions: tuple[float, float, float] | None = None
    layer_name: str = ''
    designation: str = ''  # actual part name, not the entire BOM row
    material_variant: str = ''  # color/PG/etc. as actually stated in stock material cell

@dataclass
class Issue:
    table: str
    row: int
    text: str
    reason: str
