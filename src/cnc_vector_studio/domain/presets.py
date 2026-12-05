"""Editable CNC and artistic tracing presets."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from cnc_vector_studio.domain.models import PrepSettings, TraceSettings


@dataclass(frozen=True)
class TracingPreset:
    """Named preset combining preparation and tracing defaults."""

    name: str
    description: str
    prep: PrepSettings
    trace: TraceSettings


PRESETS: dict[str, TracingPreset] = {
    "Ethiopian Cross — Clean": TracingPreset(
        name="Ethiopian Cross — Clean",
        description="CNC-minimalist B&W outline tracing tuned for crosses with interior cutouts and crisp corners.",
        prep=PrepSettings(mode="bw", threshold=128, despeckle_min_area=6),
        trace=TraceSettings(
            colormode="binary", filter_speckle=6, corner_threshold=55, length_threshold=5.0, path_precision=3
        ),
    ),
    "Fine Ornament": TracingPreset(
        name="Fine Ornament",
        description="Preserves delicate filigree and small details with minimal despeckling.",
        prep=PrepSettings(mode="bw", threshold=128, despeckle_min_area=2, sharpen=0.4),
        trace=TraceSettings(
            colormode="binary", filter_speckle=2, corner_threshold=45, length_threshold=2.5, path_precision=4
        ),
    ),
    "V-Carving": TracingPreset(
        name="V-Carving",
        description="Clean closed contours with sharp corner preservation for V-bit toolpaths.",
        prep=PrepSettings(mode="bw", threshold=132, despeckle_min_area=8),
        trace=TraceSettings(
            colormode="binary", filter_speckle=8, corner_threshold=40, path_precision=3
        ),
    ),
    "Profile / Pocket": TracingPreset(
        name="Profile / Pocket",
        description="Aggressive noise removal and smoother curves for cutout/pocket boundaries.",
        prep=PrepSettings(mode="bw", threshold=128, despeckle_min_area=16, denoise=2),
        trace=TraceSettings(
            colormode="binary", filter_speckle=12, corner_threshold=75, path_precision=2
        ),
    ),
    "Color Illustration": TracingPreset(
        name="Color Illustration",
        description="Multi-color vectorization with palette reduction. Inspect overlaps before CNC use.",
        prep=PrepSettings(mode="color", grayscale=False, palette_colors=8, despeckle_min_area=0),
        trace=TraceSettings(
            colormode="color", filter_speckle=6, color_precision=6, layer_difference=16, corner_threshold=60
        ),
    ),
    "Photo / Complex (Warning)": TracingPreset(
        name="Photo / Complex (Warning)",
        description="High-contrast grayscale prep for complex photos. Not directly V-carve ready.",
        prep=PrepSettings(mode="photo", threshold=120, contrast=1.3, denoise=3, despeckle_min_area=12),
        trace=TraceSettings(
            colormode="binary", filter_speckle=10, corner_threshold=65, path_precision=2
        ),
    ),
}


@dataclass(frozen=True)
class ProjectPreset:
    """Preconfigured stock and canvas dimensions for CNC projects."""

    name: str
    description: str
    canvas_width_mm: float
    canvas_height_mm: float
    stock_width_mm: float
    stock_height_mm: float
    stock_thickness_mm: float = 19.0
    orientation: Literal["portrait", "landscape"] = "portrait"


PROJECT_PRESETS: dict[str, ProjectPreset] = {
    "Ethiopian Cross — 900 mm": ProjectPreset(
        name="Ethiopian Cross — 900 mm",
        description="Standard 600 × 950 mm canvas and 600 × 950 × 25 mm planned timber stock for 900 mm Ethiopian Cross.",
        canvas_width_mm=600.0,
        canvas_height_mm=950.0,
        stock_width_mm=600.0,
        stock_height_mm=950.0,
        stock_thickness_mm=25.0,
        orientation="portrait",
    ),
    "Ethiopian Cross: 550 × 900 mm": ProjectPreset(
        name="Ethiopian Cross: 550 × 900 mm",
        description="Standard 550x900 mm envelope with 25 mm thick timber stock.",
        canvas_width_mm=550.0,
        canvas_height_mm=900.0,
        stock_width_mm=600.0,
        stock_height_mm=950.0,
        stock_thickness_mm=25.0,
        orientation="portrait",
    ),
    "CNC Desktop: 600 × 400 mm": ProjectPreset(
        name="CNC Desktop: 600 × 400 mm",
        description="Standard desktop CNC router bed (600x400 mm).",
        canvas_width_mm=600.0,
        canvas_height_mm=400.0,
        stock_width_mm=620.0,
        stock_height_mm=420.0,
        stock_thickness_mm=19.0,
        orientation="landscape",
    ),
    "Carvera / Benchtop: 300 × 200 mm": ProjectPreset(
        name="Carvera / Benchtop: 300 × 200 mm",
        description="Compact benchtop CNC work envelope.",
        canvas_width_mm=300.0,
        canvas_height_mm=200.0,
        stock_width_mm=320.0,
        stock_height_mm=220.0,
        stock_thickness_mm=12.0,
        orientation="landscape",
    ),
    "Half Sheet: 1220 × 1220 mm": ProjectPreset(
        name="Half Sheet: 1220 × 1220 mm",
        description="Standard 4x4 ft plywood / hardwood stock.",
        canvas_width_mm=1220.0,
        canvas_height_mm=1220.0,
        stock_width_mm=1220.0,
        stock_height_mm=1220.0,
        stock_thickness_mm=19.0,
        orientation="portrait",
    ),
    "Full Sheet (4×8 ft): 1220 × 2440 mm": ProjectPreset(
        name="Full Sheet (4×8 ft): 1220 × 2440 mm",
        description="Industrial 4x8 ft panel work envelope.",
        canvas_width_mm=1220.0,
        canvas_height_mm=2440.0,
        stock_width_mm=1220.0,
        stock_height_mm=2440.0,
        stock_thickness_mm=19.0,
        orientation="portrait",
    ),
}

DEFAULT_PRESET_NAME = "Ethiopian Cross — 900 mm"


@dataclass
class UserProjectPreset:
    """User-editable setup preset (dimensions & job settings only — never vectors, photos, or toolpaths)."""

    name: str
    canvas_width_mm: float = 600.0
    canvas_height_mm: float = 950.0
    stock_width_mm: float = 600.0
    stock_height_mm: float = 950.0
    stock_thickness_mm: float = 25.0
    stock_is_provisional: bool = True
    use_target_part: bool = True
    target_part_width_mm: float | None = 532.31
    target_part_height_mm: float | None = 900.0
    keep_proportions: bool = True
    job_type: str = "two_sided"
    display_units: str = "mm"
    flip_axis: str = "x_center"
    keep_in_list: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UserProjectPreset:
        return cls(
            name=str(data.get("name") or "Custom Preset"),
            canvas_width_mm=float(data.get("canvas_width_mm", 600.0)),
            canvas_height_mm=float(data.get("canvas_height_mm", 950.0)),
            stock_width_mm=float(data.get("stock_width_mm", 600.0)),
            stock_height_mm=float(data.get("stock_height_mm", 950.0)),
            stock_thickness_mm=float(data.get("stock_thickness_mm", 25.0)),
            stock_is_provisional=bool(data.get("stock_is_provisional", True)),
            use_target_part=bool(data.get("use_target_part", True)),
            target_part_width_mm=(
                float(data["target_part_width_mm"])
                if data.get("target_part_width_mm") is not None
                else None
            ),
            target_part_height_mm=(
                float(data["target_part_height_mm"])
                if data.get("target_part_height_mm") is not None
                else None
            ),
            keep_proportions=bool(data.get("keep_proportions", True)),
            job_type=str(data.get("job_type", "two_sided")),
            display_units=str(data.get("display_units", "mm")),
            flip_axis=str(data.get("flip_axis", "x_center")),
            keep_in_list=bool(data.get("keep_in_list", True)),
        )


_SESSION_TEMP_PRESETS: dict[str, UserProjectPreset] = {}


def _get_user_presets_file_path() -> Path:
    cfg_dir = Path.home() / ".cnc_vector_studio"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "user_project_presets.json"


def load_user_project_presets() -> dict[str, UserProjectPreset]:
    """Load persisted custom project presets plus any temporary session-only presets."""
    result: dict[str, UserProjectPreset] = {}
    p = _get_user_presets_file_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            items = raw.get("presets", []) if isinstance(raw, dict) else []
            for item in items:
                if isinstance(item, dict):
                    up = UserProjectPreset.from_dict(item)
                    if up.name and up.name not in PROJECT_PRESETS:
                        up.keep_in_list = True
                        result[up.name] = up
        except Exception:
            pass
    for name, up in _SESSION_TEMP_PRESETS.items():
        if name not in PROJECT_PRESETS and name not in result:
            result[name] = up
    return result


def save_user_project_presets(presets: dict[str, UserProjectPreset]) -> None:
    """Persist custom presets with keep_in_list=True to disk; keep unchecked ones in session memory only."""
    _SESSION_TEMP_PRESETS.clear()
    persisted: list[dict[str, Any]] = []
    for name, up in presets.items():
        if name in PROJECT_PRESETS:
            continue
        if up.keep_in_list:
            persisted.append(up.to_dict())
        else:
            _SESSION_TEMP_PRESETS[name] = up
    p = _get_user_presets_file_path()
    try:
        p.write_text(json.dumps({"presets": persisted}, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_defaults_file_path() -> Path:
    cfg_dir = Path.home() / ".cnc_vector_studio"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "project_defaults.json"


def load_project_defaults() -> dict[str, Any]:
    """Load user's preferred project defaults, falling back to Ethiopian Cross."""
    p = _get_defaults_file_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    preset = PROJECT_PRESETS[DEFAULT_PRESET_NAME]
    return {
        "preset_name": preset.name,
        "canvas_width_mm": preset.canvas_width_mm,
        "canvas_height_mm": preset.canvas_height_mm,
        "stock_width_mm": preset.stock_width_mm,
        "stock_height_mm": preset.stock_height_mm,
        "stock_thickness_mm": preset.stock_thickness_mm,
        "orientation": preset.orientation,
    }


def save_project_defaults(defaults: dict[str, Any]) -> None:
    """Save user's preferred project defaults to config directory."""
    p = _get_defaults_file_path()
    try:
        p.write_text(json.dumps(defaults, indent=2), encoding="utf-8")
    except Exception:
        pass


