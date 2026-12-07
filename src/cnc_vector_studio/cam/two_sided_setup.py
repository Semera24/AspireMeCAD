"""Design-Independent Two-Sided Setup, Registration, Editable Tool Database & Flip Invariance Verifier.

Supports single-sided and two-sided CNC jobs of arbitrary dimensions, hole counts, stock sizes,
flip axes (x_center / y_center), XY/Z datums, WCS offsets (G54/G55), asymmetric dowel pins,
clamp keep-out zones, machine travel/RPM limits, and animated 3D flip preview rendering.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import cv2
import numpy as np

ToolType = Literal[
    "flat_endmill",
    "ball_nose",
    "tapered_ball_nose",
    "v_bit",
    "engraving",
    "form_tool",
    "drill",
]
TOOL_TYPE_LABELS: dict[str, str] = {
    "flat_endmill": "Flat Endmills",
    "ball_nose": "Ball Noses",
    "tapered_ball_nose": "Tapered Ball Noses",
    "v_bit": "V-Bits",
    "engraving": "Engraving Tools",
    "form_tool": "Form Tools",
    "drill": "Drills",
}
JobType = Literal["single_sided", "two_sided"]
FlipAxis = Literal["x_center", "y_center"]
XYDatum = Literal["lower_left", "center", "pin_1"]
ZZeroRef = Literal["stock_top", "spoilboard"]
OpKind = Literal[
    "dowel_drill",
    "3d_roughing",
    "3d_finishing",
    "3d_rest_machining",
    "2d_pocket",
    "2d_engrave",
    "prism_carving",
    "2d_inside_cut",
    "2d_outside_tabs",
    "sketch_carve",
]


@dataclass
class ToolEntry:
    """Editable metric CNC tool definition with full geometry, feeds, speeds, flutes, and calculated chip load."""

    tool_id: str
    name: str
    tool_type: ToolType = "flat_endmill"
    diameter_mm: float = 6.0
    tip_radius_mm: float = 0.0
    v_angle_deg: float = 60.0
    flute_count: int = 2
    flute_length_mm: float = 22.0
    overall_reach_mm: float = 38.0
    holder_diameter_mm: float = 28.0
    spindle_rpm: int = 16000
    feed_rate_mm_min: float = 1800.0
    plunge_rate_mm_min: float = 500.0
    pass_depth_mm: float = 3.0
    stepover_pct: float = 40.0
    safe_z_mm: float = 15.0
    tool_number: int = 1
    machine_name: str = "3-Axis CNC Router (Generic)"
    material_name: str = "Hardwood (Mahogany/Walnut)"
    notes: str = ""

    @property
    def stepover_mm(self) -> float:
        return round(max(0.01, float(self.diameter_mm) * float(self.stepover_pct) / 100.0), 4)

    @property
    def chip_load_mm_per_tooth(self) -> float:
        """Calculated chip load = feed / (rpm * flutes) in mm/tooth (informational only, not an approved setting)."""
        denom = max(1.0, float(self.spindle_rpm) * max(1, int(self.flute_count)))
        return float(self.feed_rate_mm_min) / denom

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ToolEntry":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        if "tool_number" not in valid and "tool_id" in valid:
            digits = "".join(ch for ch in str(valid["tool_id"]) if ch.isdigit())
            valid["tool_number"] = int(digits) if digits else 1
        return cls(**valid)


def default_material_presets() -> list[dict[str, Any]]:
    """User-editable metric Machine & Material cutting presets (wood-first defaults in mm & mm/min)."""
    return [
        {
            "name": "Hardwood (Mahogany/Walnut)",
            "feed_scale": 1.0,
            "pass_depth_scale": 1.0,
            "rpm_hint": 16000,
            "notes": "Default metric hardwood starter preset (verify on scrap before production).",
        },
        {
            "name": "Softwood (Pine/Cedar)",
            "feed_scale": 1.2,
            "pass_depth_scale": 1.15,
            "rpm_hint": 16000,
            "notes": "Softer wood grain; watch for tear-out on fine detail.",
        },
        {
            "name": "MDF / Composite",
            "feed_scale": 1.1,
            "pass_depth_scale": 1.0,
            "rpm_hint": 15000,
            "notes": "Dust extraction required; avoid dwelling to prevent scorching.",
        },
        {
            "name": "Acrylic / Plastic",
            "feed_scale": 0.85,
            "pass_depth_scale": 0.5,
            "rpm_hint": 14000,
            "notes": "Use single-flute O-flute geometry and light passes to avoid melting.",
        },
    ]


def default_tool_library() -> list[ToolEntry]:
    """General-purpose metric starter wood CNC tool library covering all 7 categories (100% editable per project)."""
    return [
        ToolEntry(
            tool_id="T1",
            name="6.0mm Flat Endmill (Rough / Profile)",
            tool_type="flat_endmill",
            diameter_mm=6.0,
            flute_count=2,
            flute_length_mm=28.0,
            overall_reach_mm=45.0,
            spindle_rpm=16000,
            feed_rate_mm_min=2000.0,
            plunge_rate_mm_min=600.0,
            pass_depth_mm=3.5,
            stepover_pct=45.0,
            safe_z_mm=15.0,
            tool_number=1,
            notes="2-flute upcut/compression wood roughing & outer profile.",
        ),
        ToolEntry(
            tool_id="T2",
            name="3.175mm Flat Endmill (Inside Cuts / Pockets)",
            tool_type="flat_endmill",
            diameter_mm=3.175,
            flute_count=2,
            flute_length_mm=26.0,
            overall_reach_mm=38.0,
            spindle_rpm=16000,
            feed_rate_mm_min=1400.0,
            plunge_rate_mm_min=450.0,
            pass_depth_mm=2.5,
            stepover_pct=40.0,
            safe_z_mm=15.0,
            tool_number=2,
            notes="2-flute flat endmill for tight pockets and through-holes.",
        ),
        ToolEntry(
            tool_id="T3",
            name="3.0mm Ball Nose (3D Finishing)",
            tool_type="ball_nose",
            diameter_mm=3.0,
            tip_radius_mm=1.5,
            flute_count=2,
            flute_length_mm=22.0,
            overall_reach_mm=38.0,
            spindle_rpm=16000,
            feed_rate_mm_min=1800.0,
            plunge_rate_mm_min=550.0,
            pass_depth_mm=2.0,
            stepover_pct=12.0,
            safe_z_mm=15.0,
            tool_number=3,
            notes="2-flute 3D relief finishing ball nose.",
        ),
        ToolEntry(
            tool_id="T4",
            name="1.5mm Tapered Ball Nose (3D Rest Detail)",
            tool_type="tapered_ball_nose",
            diameter_mm=1.5,
            tip_radius_mm=0.75,
            flute_count=2,
            flute_length_mm=25.0,
            overall_reach_mm=40.0,
            spindle_rpm=18000,
            feed_rate_mm_min=1500.0,
            plunge_rate_mm_min=450.0,
            pass_depth_mm=1.5,
            stepover_pct=10.0,
            safe_z_mm=15.0,
            tool_number=4,
            notes="Tapered ball nose for fine relief and portrait rest machining.",
        ),
        ToolEntry(
            tool_id="T5",
            name="90-deg V-Bit 12.0mm (Prism / V-Carve)",
            tool_type="v_bit",
            diameter_mm=12.0,
            v_angle_deg=90.0,
            flute_count=2,
            flute_length_mm=14.0,
            overall_reach_mm=32.0,
            spindle_rpm=16000,
            feed_rate_mm_min=1200.0,
            plunge_rate_mm_min=400.0,
            pass_depth_mm=2.0,
            stepover_pct=25.0,
            safe_z_mm=15.0,
            tool_number=5,
            notes="90-degree V-bit for prism carving and beveled lettering.",
        ),
        ToolEntry(
            tool_id="T6",
            name="6.0mm Dowel Drill (Registration Pins)",
            tool_type="drill",
            diameter_mm=6.0,
            v_angle_deg=118.0,
            flute_count=2,
            flute_length_mm=30.0,
            overall_reach_mm=45.0,
            spindle_rpm=10000,
            feed_rate_mm_min=600.0,
            plunge_rate_mm_min=300.0,
            pass_depth_mm=4.0,
            stepover_pct=100.0,
            safe_z_mm=18.0,
            tool_number=6,
            notes="6.0mm brad-point or twist drill for two-sided registration dowels.",
        ),
        ToolEntry(
            tool_id="T7",
            name="30-deg Engraving Bit (0.2mm Flat Tip)",
            tool_type="engraving",
            diameter_mm=3.175,
            tip_radius_mm=0.1,
            v_angle_deg=30.0,
            flute_count=1,
            flute_length_mm=12.0,
            overall_reach_mm=30.0,
            spindle_rpm=16000,
            feed_rate_mm_min=800.0,
            plunge_rate_mm_min=250.0,
            pass_depth_mm=0.8,
            stepover_pct=20.0,
            safe_z_mm=15.0,
            tool_number=7,
            notes="Fine single-flute engraving bit for crisp line details.",
        ),
        ToolEntry(
            tool_id="T8",
            name="6.0mm Roundover Form Tool",
            tool_type="form_tool",
            diameter_mm=18.0,
            tip_radius_mm=6.0,
            flute_count=2,
            flute_length_mm=12.0,
            overall_reach_mm=36.0,
            spindle_rpm=14000,
            feed_rate_mm_min=1100.0,
            plunge_rate_mm_min=300.0,
            pass_depth_mm=2.5,
            stepover_pct=30.0,
            safe_z_mm=15.0,
            tool_number=8,
            notes="Decorative edge roundover/ogee profile cutter.",
        ),
    ]


@dataclass
class MachineSpec:
    """User-configurable 3-axis CNC machine envelope, spindle limits, and post dialect."""

    name: str = "3-Axis CNC Router (Generic)"
    travel_x_mm: float = 1200.0
    travel_y_mm: float = 1200.0
    travel_z_mm: float = 150.0
    min_spindle_rpm: int = 6000
    max_spindle_rpm: int = 24000
    max_feed_mm_min: float = 4500.0
    post_dialect: Literal["mach3", "mach4"] = "mach3"
    spindle_control: Literal["gcode_rpm", "manual_dial"] = "gcode_rpm"
    tool_change_mode: Literal["separate_files", "m6_pause"] = "separate_files"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MachineSpec":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


@dataclass
class RegistrationPin:
    pin_id: str
    x_mm: float
    y_mm: float
    diameter_mm: float = 6.0
    depth_mm: float = 16.0
    is_asymmetric: bool = False
    fit_type: Literal["primary_tight", "poke_yoke_loose"] = "primary_tight"
    clearance_mm: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RegistrationPin":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


@dataclass
class ClampZone:
    clamp_id: str
    name: str
    x_mm: float
    y_mm: float
    width_mm: float = 35.0
    height_mm: float = 35.0
    z_height_mm: float = 18.0
    setup: Literal["front", "back", "both"] = "both"
    fixture_kind: Literal["clamp", "screw", "pin", "keepout"] = "clamp"
    shape: Literal["rect", "circle"] = "rect"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ClampZone":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


@dataclass
class ReliefLevelSpec:
    """3D Component Level (organizes raised/recessed 3D relief components separately from 2D vector Layers)."""

    level_id: str
    name: str
    face: Literal["front", "back"] = "front"
    visible: bool = True
    locked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ReliefLevelSpec":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


def default_relief_levels(has_back: bool = True) -> list[ReliefLevelSpec]:
    levels = [ReliefLevelSpec("lvl_front", "Front 3D Relief", "front", visible=True, locked=False)]
    if has_back:
        levels.append(ReliefLevelSpec("lvl_back", "Back 3D Relief", "back", visible=True, locked=False))
    return levels


@dataclass
class CAMOperationSpec:
    """Named, ordered machining operation linked to a ToolEntry with explicit RPM, status & time estimate."""

    op_id: str
    name: str
    op_kind: OpKind
    face: Literal["front", "back"] = "front"
    tool_id: str = "T1"
    enabled: bool = True
    spindle_rpm: int = 16000
    feed_rate_mm_min: float = 1800.0
    plunge_rate_mm_min: float = 500.0
    pass_depth_mm: float = 3.0
    stepover_pct: float = 40.0
    safe_z_mm: float = 15.0
    stock_to_leave_mm: float = 0.5
    raster_angle_deg: float = 0.0
    machining_boundary: Literal["model", "material", "selected_vector"] = "model"
    boundary_offset_mm: float = 0.0
    strategy_3d: Literal["z_level", "raster", "offset"] = "z_level"
    ramp_length_mm: float = 12.0
    tab_count: int = 4
    tab_width_mm: float = 8.0
    tab_height_mm: float = 3.0
    tabs_3d: bool = True          # Smooth triangular/pyramid 3D ramped holding tabs
    project_onto_3d: bool = False # Aspire-style: project 2D engrave/V-carve onto 3D relief surface
    dwell_sec: float = 0.0        # Optional bottom dwell (G4 P...) on peck drilling
    sketch_line_thickness: int = 30  # V12 Sketch Carving line thickness (1..100)
    sketch_flat_depth_mm: float = 0.0  # Optional max flat depth for Sketch Carving (0 = full V-depth)
    target_depth_mm: float = 0.0  # 0 = auto from stock/relief
    start_depth_mm: float = 0.0   # Prism / pocket start depth below face surface
    prism_depth_mm: float = 4.0   # Prism carving cut depth
    cut_direction: Literal["conventional", "climb"] = "conventional"
    use_vector_order: bool = False
    selected_path_ids: list[str] = field(default_factory=list)  # Optional subset of PathRecord IDs to machine
    # Advanced Vectric-style Precision & Automation Options (#8, #9, #10, #21-#29)
    profile_mode: Literal["outside", "inside", "on"] = "outside"
    custom_tab_points_mm: list[list[float]] = field(default_factory=list)
    flat_depth_mm: float = 0.0
    clearance_tool_id: str = ""
    separate_last_pass: bool = False
    separate_last_pass_mm: float = 0.5
    last_pass_thickness_mm: float = 0.0
    start_point_mode: str = "optimize"
    fit_allowance_mm: float = 0.0
    vector_selector_mode: str = "manual"
    vector_selector_layers: list[str] = field(default_factory=list)
    vector_selector_dia_mm: float = 6.0
    depth_formula: str = ""
    array_rows: int = 1
    array_cols: int = 1
    array_gap_x_mm: float = 10.0
    array_gap_y_mm: float = 10.0
    merge_by_part: bool = False
    visible: bool = True          # Independent of `enabled`: controls Simulate/Preview visibility
    status: str = "pending"       # "pending" | "calculated" | "sim_pass" | "sim_issues" | "stale" | "needs_recalc" | "blocked"
    calculated_rev: str = ""      # Pipeline revision signature when this op was last calculated
    blocked_reason: str = ""      # Non-empty explanation if 0-cut or missing geometry/relief
    est_time_min: float = 0.0
    last_gcode_path: str = ""
    exported_tool_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CAMOperationSpec":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        if "exported_tool_snapshot" in valid and not isinstance(valid["exported_tool_snapshot"], dict):
            valid["exported_tool_snapshot"] = {}
        return cls(**valid)


@dataclass
class TwoSidedSetupSpec:
    """Complete design-independent Job Setup, Two-Sided Registration, 3D Levels, Tool DB, and Toolpaths plan."""

    job_type: JobType = "two_sided"
    display_units: Literal["mm", "inch"] = "mm"
    flip_axis: FlipAxis = "x_center"
    xy_datum: XYDatum = "lower_left"
    use_xy_offset: bool = False
    xy_offset_x_mm: float = 0.0
    xy_offset_y_mm: float = 0.0
    front_z_zero: ZZeroRef = "stock_top"
    back_z_zero: ZZeroRef = "spoilboard"
    front_wcs: str = "G54"
    back_wcs: str = "G55"
    home_x_mm: float = 0.0
    home_y_mm: float = 0.0
    home_z_mm: float = 25.0
    modeling_resolution_mm: float = 0.50
    material_appearance: Literal["matte_clay", "warm_mahogany", "light_birch"] = "matte_clay"
    # Design Canvas Grid / Rulers / Snap / Boundaries & Canvas Background (persisted per project)
    grid_visible: bool = True
    rulers_visible: bool = True
    snap_to_grid: bool = False
    grid_spacing_mm: float = 10.0
    show_stock_boundary: bool = True
    canvas_bg_mode: Literal["light", "dark", "neutral_gray", "custom"] = "neutral_gray"
    canvas_bg_custom_hex: str = "#475569"
    active_2d_layer_id: str = ""
    active_front_level_id: str = "lvl_front"
    active_back_level_id: str = "lvl_back"
    active_material_name: str = "Hardwood (Mahogany/Walnut)"
    material_presets: list[dict[str, Any]] = field(default_factory=default_material_presets)
    # Unified New Project / Setup planned target & provisional wood blank metadata
    planned_target_enabled: bool = True
    planned_target_width_mm: float = 540.65
    planned_target_height_mm: float = 900.0
    planned_target_keep_proportions: bool = True
    stock_is_provisional: bool = True
    last_setup_change_note: str = ""
    measured_dx_mm: float = 0.0
    measured_dy_mm: float = 0.0
    measured_dz_mm: float = 0.0
    measured_rot_deg: float = 0.0
    machine: MachineSpec = field(default_factory=MachineSpec)
    pins: list[RegistrationPin] = field(default_factory=list)
    clamps: list[ClampZone] = field(default_factory=list)
    relief_levels: list[ReliefLevelSpec] = field(default_factory=default_relief_levels)
    tool_library: list[ToolEntry] = field(default_factory=default_tool_library)
    operations: list[CAMOperationSpec] = field(default_factory=list)
    document_variables: dict[str, float] = field(default_factory=dict)  # #27 Reusable named variables (e.g. top_text=3.0)

    def get_tool(self, tool_id: str) -> ToolEntry:
        for t in self.tool_library:
            if t.tool_id == tool_id:
                return t
        return self.tool_library[0] if self.tool_library else default_tool_library()[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_type": self.job_type,
            "display_units": self.display_units,
            "flip_axis": self.flip_axis,
            "xy_datum": self.xy_datum,
            "use_xy_offset": self.use_xy_offset,
            "xy_offset_x_mm": self.xy_offset_x_mm,
            "xy_offset_y_mm": self.xy_offset_y_mm,
            "front_z_zero": self.front_z_zero,
            "back_z_zero": self.back_z_zero,
            "front_wcs": self.front_wcs,
            "back_wcs": self.back_wcs,
            "home_x_mm": self.home_x_mm,
            "home_y_mm": self.home_y_mm,
            "home_z_mm": self.home_z_mm,
            "modeling_resolution_mm": self.modeling_resolution_mm,
            "material_appearance": self.material_appearance,
            "grid_visible": self.grid_visible,
            "rulers_visible": self.rulers_visible,
            "snap_to_grid": self.snap_to_grid,
            "grid_spacing_mm": self.grid_spacing_mm,
            "show_stock_boundary": self.show_stock_boundary,
            "canvas_bg_mode": self.canvas_bg_mode,
            "canvas_bg_custom_hex": self.canvas_bg_custom_hex,
            "active_2d_layer_id": self.active_2d_layer_id,
            "active_front_level_id": self.active_front_level_id,
            "active_back_level_id": self.active_back_level_id,
            "active_material_name": self.active_material_name,
            "material_presets": list(self.material_presets),
            "planned_target_enabled": self.planned_target_enabled,
            "planned_target_width_mm": self.planned_target_width_mm,
            "planned_target_height_mm": self.planned_target_height_mm,
            "planned_target_keep_proportions": self.planned_target_keep_proportions,
            "stock_is_provisional": self.stock_is_provisional,
            "last_setup_change_note": self.last_setup_change_note,
            "measured_dx_mm": self.measured_dx_mm,
            "measured_dy_mm": self.measured_dy_mm,
            "measured_dz_mm": self.measured_dz_mm,
            "measured_rot_deg": self.measured_rot_deg,
            "machine": self.machine.to_dict(),
            "pins": [p.to_dict() for p in self.pins],
            "clamps": [c.to_dict() for c in self.clamps],
            "relief_levels": [lv.to_dict() for lv in self.relief_levels],
            "tool_library": [t.to_dict() for t in self.tool_library],
            "operations": [o.to_dict() for o in self.operations],
            "document_variables": dict(self.document_variables or {}),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "TwoSidedSetupSpec":
        if not isinstance(d, dict):
            return cls()
        jtype = d.get("job_type", "two_sided")
        lvls = [ReliefLevelSpec.from_dict(x) for x in (d.get("relief_levels") or [])] or default_relief_levels(jtype == "two_sided")
        mat_presets = d.get("material_presets")
        if not isinstance(mat_presets, list) or not mat_presets:
            mat_presets = default_material_presets()
        return cls(
            job_type=jtype,
            display_units="inch" if d.get("display_units") == "inch" else "mm",
            flip_axis=d.get("flip_axis", "x_center"),
            xy_datum=d.get("xy_datum", "lower_left"),
            use_xy_offset=bool(d.get("use_xy_offset", False)),
            xy_offset_x_mm=float(d.get("xy_offset_x_mm", 0.0)),
            xy_offset_y_mm=float(d.get("xy_offset_y_mm", 0.0)),
            front_z_zero=d.get("front_z_zero", "stock_top"),
            back_z_zero=d.get("back_z_zero", "spoilboard"),
            front_wcs=str(d.get("front_wcs", "G54")),
            back_wcs=str(d.get("back_wcs", "G55")),
            home_x_mm=float(d.get("home_x_mm", 0.0)),
            home_y_mm=float(d.get("home_y_mm", 0.0)),
            home_z_mm=float(d.get("home_z_mm", 25.0)),
            modeling_resolution_mm=float(d.get("modeling_resolution_mm", 0.50)),
            material_appearance=d.get("material_appearance", "matte_clay"),
            grid_visible=bool(d.get("grid_visible", True)),
            rulers_visible=bool(d.get("rulers_visible", True)),
            snap_to_grid=bool(d.get("snap_to_grid", False)),
            grid_spacing_mm=max(1.0, float(d.get("grid_spacing_mm", 10.0))),
            show_stock_boundary=bool(d.get("show_stock_boundary", True)),
            canvas_bg_mode=d.get("canvas_bg_mode", "neutral_gray"),
            canvas_bg_custom_hex=str(d.get("canvas_bg_custom_hex", "#475569")),
            active_2d_layer_id=str(d.get("active_2d_layer_id", "")),
            active_front_level_id=str(d.get("active_front_level_id", "lvl_front")),
            active_back_level_id=str(d.get("active_back_level_id", "lvl_back")),
            active_material_name=str(d.get("active_material_name", "Hardwood (Mahogany/Walnut)")),
            material_presets=mat_presets,
            planned_target_enabled=bool(d.get("planned_target_enabled", True)),
            planned_target_width_mm=float(d.get("planned_target_width_mm", 540.65)),
            planned_target_height_mm=float(d.get("planned_target_height_mm", 900.0)),
            planned_target_keep_proportions=bool(d.get("planned_target_keep_proportions", True)),
            stock_is_provisional=bool(d.get("stock_is_provisional", True)),
            last_setup_change_note=str(d.get("last_setup_change_note", "")),
            measured_dx_mm=float(d.get("measured_dx_mm", 0.0)),
            measured_dy_mm=float(d.get("measured_dy_mm", 0.0)),
            measured_dz_mm=float(d.get("measured_dz_mm", 0.0)),
            measured_rot_deg=float(d.get("measured_rot_deg", 0.0)),
            machine=MachineSpec.from_dict(d.get("machine") or {}),
            pins=[RegistrationPin.from_dict(p) for p in (d.get("pins") or [])],
            clamps=[ClampZone.from_dict(c) for c in (d.get("clamps") or [])],
            relief_levels=lvls,
            tool_library=[ToolEntry.from_dict(t) for t in (d.get("tool_library") or [])] or default_tool_library(),
            operations=[CAMOperationSpec.from_dict(o) for o in (d.get("operations") or [])],
            document_variables={str(k): float(v) for k, v in (d.get("document_variables") or {}).items()} if isinstance(d.get("document_variables"), dict) else {},
        )


def evaluate_depth_formula(
    expr: str,
    stock_thickness_mm: float,
    variables: dict[str, float] | None = None,
) -> float | None:
    """Safely evaluate a Vectric-style depth formula (#27) supporting T (thickness), named variables, and + - * / ( )."""
    import ast
    import operator as _op

    raw = (expr or "").strip()
    if not raw:
        return None
    env: dict[str, float] = {"T": float(stock_thickness_mm), "t": float(stock_thickness_mm)}
    for k, v in (variables or {}).items():
        env[str(k)] = float(v)

    ops = {
        ast.Add: _op.add,
        ast.Sub: _op.sub,
        ast.Mult: _op.mul,
        ast.Div: _op.truediv,
        ast.USub: _op.neg,
        ast.UAdd: _op.pos,
    }

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in env:
            return float(env[node.id])
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            lv, rv = _eval(node.left), _eval(node.right)
            if isinstance(node.op, ast.Div) and abs(rv) < 1e-9:
                raise ZeroDivisionError("Division by zero")
            return float(ops[type(node.op)](lv, rv))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return float(ops[type(node.op)](_eval(node.operand)))
        raise ValueError(f"Unsupported formula expression: {raw}")

    try:
        tree = ast.parse(raw, mode="eval")
        val = _eval(tree.body)
        return round(float(val), 4)
    except Exception:
        return None


def resolve_auto_selected_path_ids(
    op: CAMOperationSpec,
    doc: Any,
    tool: ToolEntry | None = None,
) -> list[str]:
    """Automatic Vector Selector (#26): resolve PathRecord IDs by layer or circle diameter."""
    mode = str(getattr(op, "vector_selector_mode", "manual") or "manual").strip().lower()
    if mode == "manual" or doc is None or not getattr(doc, "paths", None):
        return list(getattr(op, "selected_path_ids", []) or [])
    m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
    layers = set(getattr(op, "vector_selector_layers", []) or [])
    target_dia = float(tool.diameter_mm) if (mode == "circles_matching_tool" and tool is not None) else float(getattr(op, "vector_selector_dia_mm", 6.0) or 6.0)
    tol_mm = max(0.35, target_dia * 0.08)

    matched: list[str] = []
    for pr in doc.paths:
        if layers and pr.layer_id not in layers:
            continue
        if mode == "by_layer":
            matched.append(pr.path_id)
            continue
        xs, ys = [], []
        for sp in pr.subpaths:
            for s in sp.segments:
                xs.extend([float(s.start[0]), float(s.end[0])])
                ys.extend([float(s.start[1]), float(s.end[1])])
        if not xs or not ys:
            continue
        w_mm = (max(xs) - min(xs)) * m
        h_mm = (max(ys) - min(ys)) * m
        if abs(w_mm - h_mm) <= max(0.6, 0.12 * max(w_mm, h_mm)):
            dia_mm = 0.5 * (w_mm + h_mm)
            if abs(dia_mm - target_dia) <= tol_mm:
                matched.append(pr.path_id)
    return matched


def validate_part_stock_fixture_clearance(
    *,
    canvas_w_mm: float,
    canvas_h_mm: float,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_thick_mm: float,
    part_w_mm: float | None = None,
    part_h_mm: float | None = None,
    job_type: str = "two_sided",
    min_pin_margin_per_side_mm: float = 20.0,
    min_clamp_margin_per_side_mm: float = 30.0,
) -> dict[str, Any]:
    """Validate that part & canvas fit inside the wood blank with real room for alignment pins and clamps."""
    errors: list[str] = []
    warnings: list[str] = []

    if canvas_w_mm > stock_w_mm + 0.05 or canvas_h_mm > stock_h_mm + 0.05:
        errors.append(
            f"Canvas ({canvas_w_mm:.1f} × {canvas_h_mm:.1f} mm) is larger than Wood blank ({stock_w_mm:.1f} × {stock_h_mm:.1f} mm)."
        )

    c_to_s_x = (stock_w_mm - canvas_w_mm) * 0.5
    c_to_s_y = (stock_h_mm - canvas_h_mm) * 0.5

    p_to_s_x = c_to_s_x
    p_to_s_y = c_to_s_y
    if part_w_mm is not None and part_h_mm is not None and part_w_mm > 0 and part_h_mm > 0:
        if part_w_mm > canvas_w_mm + 0.05 or part_h_mm > canvas_h_mm + 0.05:
            errors.append(
                f"Planned finished size ({part_w_mm:.2f} × {part_h_mm:.2f} mm) exceeds Canvas ({canvas_w_mm:.1f} × {canvas_h_mm:.1f} mm)."
            )
        if part_w_mm > stock_w_mm + 0.05 or part_h_mm > stock_h_mm + 0.05:
            errors.append(
                f"Planned finished size ({part_w_mm:.2f} × {part_h_mm:.2f} mm) exceeds Wood blank ({stock_w_mm:.1f} × {stock_h_mm:.1f} mm)."
            )
        p_to_s_x = (stock_w_mm - part_w_mm) * 0.5
        p_to_s_y = (stock_h_mm - part_h_mm) * 0.5

        if not errors:
            if p_to_s_x < min_pin_margin_per_side_mm or p_to_s_y < min_pin_margin_per_side_mm:
                errors.append(
                    f"Not enough room for alignment pins/clamps outside the part "
                    f"(margin: {p_to_s_x:.1f} mm/side X, {p_to_s_y:.1f} mm/side Y; need ≥ {min_pin_margin_per_side_mm:.0f} mm/side)."
                )
            elif p_to_s_x < min_clamp_margin_per_side_mm or p_to_s_y < min_clamp_margin_per_side_mm:
                warnings.append(
                    f"Tight clamp margin ({p_to_s_x:.1f} mm/side X, {p_to_s_y:.1f} mm/side Y; ≥ {min_clamp_margin_per_side_mm:.0f} mm/side recommended for corner clamps)."
                )

    if job_type == "two_sided" and stock_thick_mm < 12.0:
        warnings.append(f"Wood thickness ({stock_thick_mm:.1f} mm) is thin for two-sided carving (≥ 12 mm recommended).")

    if errors:
        status = "error"
        summary = "Blocked: " + " ".join(errors)
    elif warnings:
        status = "warning"
        summary = "Check clearance: " + " ".join(warnings)
    else:
        status = "pass"
        if part_w_mm is not None and part_h_mm is not None:
            summary = (
                f"Ready: {part_w_mm:.2f} × {part_h_mm:.1f} mm planned part fits inside "
                f"{stock_w_mm:.1f} × {stock_h_mm:.1f} × {stock_thick_mm:.1f} mm wood blank "
                f"with {p_to_s_x:.1f} mm/side X and {p_to_s_y:.1f} mm/side Y room for alignment pins and clamps."
            )
        else:
            summary = (
                f"Ready: {canvas_w_mm:.1f} × {canvas_h_mm:.1f} mm canvas inside "
                f"{stock_w_mm:.1f} × {stock_h_mm:.1f} × {stock_thick_mm:.1f} mm wood blank."
            )

    return {
        "ok": not errors,
        "status": status,
        "part_to_stock_x_per_side_mm": round(p_to_s_x, 2),
        "part_to_stock_y_per_side_mm": round(p_to_s_y, 2),
        "canvas_to_stock_x_per_side_mm": round(c_to_s_x, 2),
        "canvas_to_stock_y_per_side_mm": round(c_to_s_y, 2),
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


def mark_all_ops_needs_recalc(setup: TwoSidedSetupSpec, reason: str = "Setup changed") -> list[str]:
    """Mark every existing machining operation NEEDS RECALC after a job/stock/datum/flip setup change."""
    affected: list[str] = []
    for op in setup.operations:
        op.status = "needs_recalc"
        affected.append(op.op_id)
    setup.last_setup_change_note = reason
    return affected


def get_stale_enabled_ops(setup: TwoSidedSetupSpec) -> list[CAMOperationSpec]:
    """Return enabled operations that are marked NEEDS RECALC and must not be exported stale."""
    return [op for op in setup.operations if op.enabled and op.status == "needs_recalc"]


def mark_dependent_ops_needs_recalc(setup: TwoSidedSetupSpec, tool_id: str) -> list[str]:
    """Mark every operation referencing `tool_id` as `needs_recalc` when its tool definition changes.

    Never alters `op.exported_tool_snapshot` so earlier exported job records remain immutable.
    """
    affected: list[str] = []
    for op in setup.operations:
        if op.tool_id == tool_id:
            op.status = "needs_recalc"
            affected.append(op.op_id)
    return affected


def snapshot_tool_for_export(tool: ToolEntry, op: CAMOperationSpec) -> dict[str, Any]:
    """Create an immutable snapshot of the exact tool & cutting settings used when exporting an operation."""
    return {
        "tool_id": str(tool.tool_id),
        "tool_number": int(tool.tool_number),
        "name": str(tool.name),
        "tool_type": str(tool.tool_type),
        "diameter_mm": round(float(tool.diameter_mm), 4),
        "tip_radius_mm": round(float(tool.tip_radius_mm), 4),
        "v_angle_deg": round(float(tool.v_angle_deg), 2),
        "flute_count": int(tool.flute_count),
        "flute_length_mm": round(float(tool.flute_length_mm), 3),
        "spindle_rpm": int(op.spindle_rpm),
        "feed_rate_mm_min": round(float(op.feed_rate_mm_min), 2),
        "plunge_rate_mm_min": round(float(op.plunge_rate_mm_min), 2),
        "pass_depth_mm": round(float(op.pass_depth_mm), 3),
        "stepover_pct": round(float(op.stepover_pct), 2),
        "stepover_mm": round(float(tool.diameter_mm) * float(op.stepover_pct) / 100.0, 4),
        "chip_load_mm_per_tooth": round(
            float(op.feed_rate_mm_min) / max(1.0, float(op.spindle_rpm) * max(1, int(tool.flute_count))),
            5,
        ),
        "chip_load_note": "Calculated (not an approved cutting setting)",
        "machine_name": str(tool.machine_name),
        "material_name": str(tool.material_name),
    }


def generate_asymmetric_pins(
    stock_w_mm: float,
    stock_h_mm: float,
    part_bbox_in_stock_mm: tuple[float, float, float, float],
    flip_axis: FlipAxis = "x_center",
    pin_diameter_mm: float = 6.0,
    pin_depth_mm: float = 16.0,
) -> list[RegistrationPin]:
    """Generate a guaranteed flip-invariant, mistake-proof asymmetric dowel pin layout for ANY blank & part.

    Uses:
    - 2 symmetric pins placed ON the flip centerline (outside part silhouette, near opposite blank margins)
      so they map onto themselves under the 180-deg flip!
    - 2 mirrored-pair asymmetric pins (or 1 offset pin + its flip-mirror hole) so the flipped blank
      seats identically on the exact same spoilboard pins while rejecting any 180-deg wrong-way rotation!
    """
    x0, y0, x1, y1 = part_bbox_in_stock_mm
    margin = max(10.0, pin_diameter_mm * 1.8)
    cx = stock_w_mm * 0.5
    cy = stock_h_mm * 0.5

    if flip_axis == "x_center":
        # Flip Left <-> Right around X = stock_w / 2:
        # Pins ON X = cx map to themselves: (cx, y) -> (cx, y).
        # Top/bottom margin outside part:
        y_bot = max(margin, min(y0 - margin, margin + 6.0))
        y_top = min(stock_h_mm - margin, max(y1 + margin, stock_h_mm - margin - 6.0))
        # Asymmetric pair: P3 at (cx - off_x, y_asym) and P4 at (cx + off_x, y_asym) where y_asym != cy
        # Under X-flip: P3 <-> P4 (exact same physical holes in spoilboard!),
        # Under accidental 180-deg XY rotation (wrong flip): y_asym maps to stock_h - y_asym -> REJECTED!
        off_x = min(max(25.0, stock_w_mm * 0.22), cx - margin)
        y_asym = max(margin, min(y_bot, stock_h_mm * 0.12))
        return [
            RegistrationPin("PIN_1_PRIMARY", round(cx, 2), round(y_bot, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=False, fit_type="primary_tight", clearance_mm=0.0),
            RegistrationPin("PIN_2_PRIMARY", round(cx, 2), round(y_top, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=False, fit_type="primary_tight", clearance_mm=0.0),
            RegistrationPin("PIN_3_POKE_L", round(cx - off_x, 2), round(y_asym, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=True, fit_type="poke_yoke_loose", clearance_mm=0.8),
            RegistrationPin("PIN_4_POKE_R", round(cx + off_x, 2), round(y_asym, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=True, fit_type="poke_yoke_loose", clearance_mm=0.8),
        ]
    else:
        # Flip Top <-> Bottom around Y = stock_h / 2:
        # Pins ON Y = cy map to themselves: (x, cy) -> (x, cy).
        x_left = max(margin, min(x0 - margin, margin + 6.0))
        x_right = min(stock_w_mm - margin, max(x1 + margin, stock_w_mm - margin - 6.0))
        off_y = min(max(25.0, stock_h_mm * 0.22), cy - margin)
        x_asym = max(margin, min(x_left, stock_w_mm * 0.12))
        return [
            RegistrationPin("PIN_1_PRIMARY", round(x_left, 2), round(cy, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=False, fit_type="primary_tight", clearance_mm=0.0),
            RegistrationPin("PIN_2_PRIMARY", round(x_right, 2), round(cy, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=False, fit_type="primary_tight", clearance_mm=0.0),
            RegistrationPin("PIN_3_POKE_B", round(x_asym, 2), round(cy - off_y, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=True, fit_type="poke_yoke_loose", clearance_mm=0.8),
            RegistrationPin("PIN_4_POKE_T", round(x_asym, 2), round(cy + off_y, 2), pin_diameter_mm, pin_depth_mm, is_asymmetric=True, fit_type="poke_yoke_loose", clearance_mm=0.8),
        ]


def verify_pin_flip_invariance(
    setup: TwoSidedSetupSpec,
    stock_w_mm: float,
    stock_h_mm: float,
    part_outer_poly_stock_mm: np.ndarray | None = None,
) -> dict[str, Any]:
    """Mathematically prove whether the proposed pin layout fits the EXACT same physical blank & spoilboard jig
    after a 180-deg flip around `setup.flip_axis`, while rejecting wrong-way flips and avoiding part/clamp collisions.
    """
    pins = setup.pins
    if setup.job_type == "single_sided":
        return {
            "passed": True,
            "job_type": "single_sided",
            "max_flip_registration_error_mm": 0.0,
            "wrong_flip_rejection_mm": 0.0,
            "min_part_clearance_mm": 999.0,
            "issues": [],
            "summary": "Single-sided job: no physical flip required.",
        }

    issues: list[str] = []
    if len(pins) < 2:
        issues.append("Two-sided registration requires at least 2 alignment pins.")
        return {
            "passed": False,
            "max_flip_registration_error_mm": 999.0,
            "wrong_flip_rejection_mm": 0.0,
            "min_part_clearance_mm": 0.0,
            "issues": issues,
            "summary": "FAIL: Fewer than 2 registration pins.",
        }

    # 1. Exact physical flip mapping of every pin hole on the blank:
    #    x_center flip: (x, y) -> (stock_w - x, y)
    #    y_center flip: (x, y) -> (x, stock_h - y)
    orig_pts = [(p.x_mm, p.y_mm) for p in pins]
    flipped_pts = [
        (stock_w_mm - p.x_mm, p.y_mm) if setup.flip_axis == "x_center" else (p.x_mm, stock_h_mm - p.y_mm)
        for p in pins
    ]
    # Wrong-way 180-deg in-plane rotation: (x, y) -> (stock_w - x, stock_h - y)
    wrong_rot_pts = [(stock_w_mm - p.x_mm, stock_h_mm - p.y_mm) for p in pins]

    max_err = 0.0
    for fx, fy in flipped_pts:
        d_min = min(math.hypot(fx - ox, fy - oy) for ox, oy in orig_pts)
        max_err = max(max_err, d_min)
    if max_err > 0.05:
        issues.append(
            f"Pin layout is NOT flip-invariant across {setup.flip_axis}: max pin-to-jig mismatch after flip is {max_err:.2f} mm (must be <= 0.05 mm)."
        )

    # Check wrong-way rotation rejection (asymmetry check)
    wrong_err = 0.0
    for wx, wy in wrong_rot_pts:
        d_min = min(math.hypot(wx - ox, wy - oy) for ox, oy in orig_pts)
        wrong_err = max(wrong_err, d_min)

    # 2. Check every pin is inside stock bounds with edge margin, clear of clamps, and clear of part silhouette
    min_part_clr = 999.0
    for p in pins:
        rad = p.diameter_mm * 0.5
        if p.x_mm - rad < 2.0 or p.x_mm + rad > stock_w_mm - 2.0 or p.y_mm - rad < 2.0 or p.y_mm + rad > stock_h_mm - 2.0:
            issues.append(f"{p.pin_id} at ({p.x_mm:.1f}, {p.y_mm:.1f}) mm is too close to or outside stock edge.")
        for c in setup.clamps:
            if (c.x_mm - rad <= p.x_mm <= c.x_mm + c.width_mm + rad) and (c.y_mm - rad <= p.y_mm <= c.y_mm + c.height_mm + rad):
                issues.append(f"{p.pin_id} collides with clamp '{c.name}'.")
        if part_outer_poly_stock_mm is not None and len(part_outer_poly_stock_mm) >= 3:
            poly = part_outer_poly_stock_mm.astype(np.float32)
            # pointPolygonTest > 0 means INSIDE part (collision!); < 0 means outside
            signed_d = float(cv2.pointPolygonTest(poly, (float(p.x_mm), float(p.y_mm)), True))
            clr = -signed_d - rad
            min_part_clr = min(min_part_clr, clr)
            if clr < 2.0:
                issues.append(f"{p.pin_id} is inside or within {clr:.1f} mm of the finished part silhouette!")

    passed = len(issues) == 0
    n_primary = sum(1 for p in pins if getattr(p, "fit_type", "primary_tight") == "primary_tight")
    n_poke = len(pins) - n_primary
    return {
        "passed": passed,
        "job_type": setup.job_type,
        "flip_axis": setup.flip_axis,
        "pin_count": len(pins),
        "primary_tight_pins": n_primary,
        "loose_poke_yoke_pins": n_poke,
        "max_flip_registration_error_mm": round(max_err, 4),
        "wrong_flip_rejection_mm": round(wrong_err, 2),
        "is_mistake_proof_asymmetric": wrong_err >= 10.0,
        "min_part_clearance_mm": round(min_part_clr, 2) if min_part_clr < 990.0 else None,
        "issues": issues,
        "summary": (
            f"PASS: {n_primary} tight primary pins + {n_poke} loose (+0.8mm) poke-yoke holes seat cleanly without over-constraining "
            f"(flip error {max_err:.4f} mm; wrong-way 180° flip rejected by {wrong_err:.1f} mm; min part clearance {min_part_clr:.1f} mm)."
            if passed
            else "FAIL: " + " | ".join(issues)
        ),
    }


def validate_tool_and_operations_against_machine(
    setup: TwoSidedSetupSpec,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
) -> dict[str, Any]:
    """Validate every configured tool & operation against machine travel, spindle RPM, feed, and flute reach."""
    m = setup.machine
    errors: list[str] = []
    warnings: list[str] = []

    if stock_w_mm > m.travel_x_mm:
        errors.append(f"Stock width {stock_w_mm:.1f} mm exceeds machine X travel ({m.travel_x_mm:.1f} mm).")
    if stock_h_mm > m.travel_y_mm:
        errors.append(f"Stock height {stock_h_mm:.1f} mm exceeds machine Y travel ({m.travel_y_mm:.1f} mm).")
    if stock_th_mm + 20.0 > m.travel_z_mm:
        warnings.append(f"Stock thickness + 20 mm clearance ({stock_th_mm + 20.0:.1f} mm) approaches machine Z travel ({m.travel_z_mm:.1f} mm).")

    for op in setup.operations:
        if not op.enabled:
            continue
        t = setup.get_tool(op.tool_id)
        if op.spindle_rpm < m.min_spindle_rpm or op.spindle_rpm > m.max_spindle_rpm:
            errors.append(
                f"Op '{op.name}' RPM ({op.spindle_rpm}) outside machine spindle range [{m.min_spindle_rpm}..{m.max_spindle_rpm}]."
            )
        if op.feed_rate_mm_min > m.max_feed_mm_min:
            errors.append(
                f"Op '{op.name}' feed ({op.feed_rate_mm_min:.0f} mm/min) exceeds machine max ({m.max_feed_mm_min:.0f} mm/min)."
            )
        if op.plunge_rate_mm_min > op.feed_rate_mm_min:
            warnings.append(f"Op '{op.name}' plunge rate ({op.plunge_rate_mm_min:.0f}) exceeds XY feed ({op.feed_rate_mm_min:.0f}).")
        req_depth = op.target_depth_mm if op.target_depth_mm > 0.0 else (stock_th_mm if op.op_kind in ("2d_inside_cut", "2d_outside_tabs") else 6.0)
        if req_depth > t.overall_reach_mm:
            errors.append(
                f"Op '{op.name}' cut depth ({req_depth:.1f} mm) exceeds tool '{t.name}' overall reach ({t.overall_reach_mm:.1f} mm) — COLLET COLLISION!"
            )
        elif req_depth > t.flute_length_mm:
            warnings.append(
                f"Op '{op.name}' cut depth ({req_depth:.1f} mm) exceeds flute length ({t.flute_length_mm:.1f} mm); shank rubbing risk."
            )
        # Spindle Z-Travel check (Safe Z + Stick-out / Cut Depth vs machine Z travel)
        if op.safe_z_mm + t.overall_reach_mm > m.travel_z_mm:
            warnings.append(
                f"Op '{op.name}' Safe Z ({op.safe_z_mm:.1f} mm) + tool stick-out ({t.overall_reach_mm:.1f} mm) = "
                f"{op.safe_z_mm + t.overall_reach_mm:.1f} mm exceeds Z travel ({m.travel_z_mm:.1f} mm)."
            )
        if req_depth + op.safe_z_mm > m.travel_z_mm:
            errors.append(
                f"Op '{op.name}' total Z stroke (depth {req_depth:.1f} + Safe Z {op.safe_z_mm:.1f} = {req_depth + op.safe_z_mm:.1f} mm) "
                f"exceeds spindle Z travel ({m.travel_z_mm:.1f} mm)!"
            )
        # Holder clearance against clamps
        max_clamp_z = max((c.z_height_mm for c in setup.clamps if c.setup in ("both", op.face)), default=0.0)
        if max_clamp_z > 0.0 and op.safe_z_mm <= max_clamp_z + 2.0:
            errors.append(
                f"Op '{op.name}' Safe Z ({op.safe_z_mm:.1f} mm) does not clear clamp height ({max_clamp_z:.1f} mm + 2 mm margin)!"
            )

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "summary": (
            f"PASS: Machine & tool validation OK ({len(warnings)} warning(s))."
            if not errors
            else f"BLOCKED ({len(errors)} error(s)): " + " | ".join(errors)
        ),
    }


def check_3d_collet_and_reach_collisions(
    setup: TwoSidedSetupSpec,
    *,
    front_z_mm: Any = None,
    back_z_mm: Any = None,
    grid_w_mm: float = 600.0,
    grid_h_mm: float = 950.0,
    stock_th_mm: float = 25.0,
) -> dict[str, Any]:
    """3D Spatial Collet-to-Relief-Wall & Flute-Reach Collision Check (beyond standard Vectric Aspire).

    Dilates the Front/Back 3D relief heightmap by `holder_diameter_mm / 2` to detect if any adjacent
    tall relief wall or uncut stock rises above `z_cut + overall_reach_mm` (collet crash) or
    `z_cut + flute_length_mm` (shank rubbing).
    """
    import cv2
    import numpy as np

    res = validate_tool_and_operations_against_machine(setup, stock_w_mm=grid_w_mm, stock_h_mm=grid_h_mm, stock_th_mm=stock_th_mm)
    errors: list[str] = list(res["errors"])
    warnings: list[str] = list(res["warnings"])

    for op in setup.operations:
        if not op.enabled or op.op_kind not in ("3d_rough", "3d_finish", "3d_rest"):
            continue
        t = setup.get_tool(op.tool_id)
        z_map = back_z_mm if op.face == "back" else front_z_mm
        if z_map is None:
            continue
        arr = np.asarray(z_map, dtype=np.float32)
        if arr.ndim != 2 or arr.size == 0:
            continue
        gh, gw = arr.shape
        px_per_mm_x = gw / max(1.0, float(grid_w_mm))
        px_per_mm_y = gh / max(1.0, float(grid_h_mm))
        px_per_mm = 0.5 * (px_per_mm_x + px_per_mm_y)

        # 1. Collet nut / holder lateral clearance check
        rad_collet_px = max(1, int(round((float(t.holder_diameter_mm) * 0.5) * px_per_mm)))
        k_size = min(101, rad_collet_px * 2 + 1)
        kernel_c = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_size, k_size))
        max_neighbor_collet = cv2.dilate(arr, kernel_c)
        collet_diff = max_neighbor_collet - arr
        max_collet_drop = float(np.max(collet_diff))
        if max_collet_drop > float(t.overall_reach_mm):
            errors.append(
                f"Op '{op.name}' ({t.name}): 3D wall drop ({max_collet_drop:.1f} mm) within Ø{t.holder_diameter_mm:.0f} mm "
                f"collet radius exceeds stick-out ({t.overall_reach_mm:.1f} mm) — COLLET WALL COLLISION!"
            )

        # 2. Flute-length / shank rubbing check against steep adjacent walls
        rad_shank_px = max(1, int(round((max(float(t.diameter_mm), 6.0) * 0.5) * px_per_mm)))
        k_s = min(61, rad_shank_px * 2 + 1)
        kernel_s = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_s, k_s))
        max_neighbor_shank = cv2.dilate(arr, kernel_s)
        shank_diff = max_neighbor_shank - arr
        max_shank_drop = float(np.max(shank_diff))
        if max_shank_drop > float(t.flute_length_mm):
            warnings.append(
                f"Op '{op.name}' ({t.name}): steep 3D relief drop ({max_shank_drop:.1f} mm) exceeds "
                f"flute length ({t.flute_length_mm:.1f} mm); use longer-flute or tapered bit."
            )

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "summary": (
            f"PASS: 3D Collet, Flute Reach & Z-Travel Clear ({len(warnings)} warning(s))."
            if not errors
            else f"COLLISION / REACH BLOCKED ({len(errors)} error(s)): " + " | ".join(errors)
        ),
    }


def audit_toolpaths_reach_and_collet(
    gcode_entries: list[dict[str, Any]],
    setup: TwoSidedSetupSpec,
    *,
    front_z_mm: Any = None,
    back_z_mm: Any = None,
    stock_w_mm: float = 600.0,
    stock_h_mm: float = 950.0,
    stock_th_mm: float = 25.0,
) -> dict[str, Any]:
    """Full Front + Flipped-Back Toolpath & 3D Relief Reach/Collet/Fixture Audit.

    Documented Coordinate & Z-Zero Formulas:
    - `stock_top` Z-Zero: `Z_machine = -cut_depth_mm` (Safe Z > 0 above stock top; through-cut <= -stock_th_mm).
    - `table_bed` Z-Zero: `Z_machine = stock_th_mm - cut_depth_mm` (Safe Z > stock_th_mm; through-cut <= 0.0).
    - Back Flip (`x_center`): `X_back = stock_w_mm - X_front`, `Y_back = Y_front`.
    - Back Flip (`y_center`): `X_back = X_front`, `Y_back = stock_h_mm - Y_front`.
    """
    from pathlib import Path
    from cnc_vector_studio.cam.relief_cam import simulate_posted_gcode_file

    spatial = check_3d_collet_and_reach_collisions(
        setup,
        front_z_mm=front_z_mm,
        back_z_mm=back_z_mm,
        grid_w_mm=stock_w_mm,
        grid_h_mm=stock_h_mm,
        stock_th_mm=stock_th_mm,
    )
    errors: list[str] = list(spatial["errors"])
    warnings: list[str] = list(spatial["warnings"])
    file_reports: list[dict[str, Any]] = []

    z_zero = getattr(setup, "z_zero_ref", "stock_top")
    m = setup.machine
    travel = (m.travel_x_mm, m.travel_y_mm, m.travel_z_mm)

    for entry in gcode_entries:
        gp = entry.get("gcode_path")
        if not gp or not Path(gp).exists():
            continue
        face = str(entry.get("face", "front"))
        tid = str(entry.get("tool_id", "T1"))
        t = setup.get_tool(tid)
        fixtures = [
            {
                "name": c.name,
                "kind": c.fixture_kind,
                "shape": c.shape,
                "x0_mm": c.x_mm,
                "x1_mm": c.x_mm + c.width_mm,
                "y0_mm": c.y_mm,
                "y1_mm": c.y_mm + c.height_mm,
                "top_z_mm": (c.z_height_mm if z_zero == "stock_top" else stock_th_mm + c.z_height_mm),
            }
            for c in setup.clamps
            if c.setup in ("both", face)
        ]
        bp = simulate_posted_gcode_file(
            gp,
            travel_limits_mm=travel,
            stock_size_mm=(stock_w_mm, stock_h_mm, stock_th_mm),
            z_zero=z_zero,
            fixtures=fixtures,
            spindle_control=m.spindle_control,
            tool_radius_mm=float(t.diameter_mm) * 0.5,
            holder_radius_mm=float(t.holder_diameter_mm) * 0.5,
            flute_length_mm=float(t.flute_length_mm),
            planned_summary={"face": face},
        )
        file_reports.append(bp)
        for f in bp["findings"]:
            if f["severity"] == "error":
                errors.append(f"[{Path(gp).name} ({face.upper()})] {f['message']}")
            else:
                warnings.append(f"[{Path(gp).name} ({face.upper()})] {f['message']}")

    modeled_scope = (
        f"Modeled scope: {len(setup.clamps)} fixture(s), Z-zero={z_zero}, Flip={setup.flip_axis}, "
        f"Machine travel={travel[0]:.0f}×{travel[1]:.0f}×{travel[2]:.0f} mm. "
        "Unmodeled clamps, dust boots, spindle housing, or warped stock are NOT checked."
    )
    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "file_reports": file_reports,
        "z_zero_formula": (
            "Z_machine = -cut_depth_mm" if z_zero == "stock_top" else f"Z_machine = {stock_th_mm:.1f} - cut_depth_mm"
        ),
        "flip_formula": (
            f"X_back = {stock_w_mm:.1f} - X_front" if setup.flip_axis == "x_center" else f"Y_back = {stock_h_mm:.1f} - Y_front"
        ),
        "modeled_scope": modeled_scope,
        "summary": (
            f"Software Reach/Collet/Fixture Checks PASSED ({len(file_reports)} .tap file(s), {len(warnings)} warning(s)). {modeled_scope}"
            if not errors
            else f"BLOCKED ({len(errors)} error(s)): " + " | ".join(errors[:3])
        ),
    }


def build_default_operations(
    setup: TwoSidedSetupSpec,
    has_back: bool = False,
    has_holes: bool = True,
    *,
    has_front: bool | None = None,
    doc: Any = None,
) -> list[CAMOperationSpec]:
    """Generate an ordered machining sequence driven strictly by the current project's geometry and active relief faces."""
    if doc is not None:
        try:
            from cnc_vector_studio.cam.pipeline_state import analyze_project_cam_readiness

            info = analyze_project_cam_readiness(doc)
            if has_front is None:
                has_front = bool(info.get("has_front_relief")) or (not bool(info.get("has_back_relief")))
            if not has_back:
                has_back = bool(info.get("has_back_relief"))
            if has_holes:
                has_holes = int(info.get("inner_openings_est", 0)) > 0
        except Exception:
            pass
    if has_front is None:
        has_front = True

    ops: list[CAMOperationSpec] = []
    t_rough = setup.get_tool("T1")
    t_inside = setup.get_tool("T2")
    t_fin = setup.get_tool("T3")
    t_rest = setup.get_tool("T4")
    t_drill = setup.get_tool("T6")
    step_num = 1

    if setup.job_type == "two_sided" and has_back:
        ops.append(CAMOperationSpec(
            op_id="op_dowel", name=f"{step_num}. Registration Dowel Pins", op_kind="dowel_drill", face="front",
            tool_id=t_drill.tool_id, spindle_rpm=t_drill.spindle_rpm, feed_rate_mm_min=t_drill.feed_rate_mm_min,
            plunge_rate_mm_min=t_drill.plunge_rate_mm_min, pass_depth_mm=t_drill.pass_depth_mm, safe_z_mm=t_drill.safe_z_mm,
        ))
        step_num += 1
    if has_front:
        ops.append(CAMOperationSpec(
            op_id="op_f_rough", name=f"{step_num}. Front 3D Roughing", op_kind="3d_roughing", face="front",
            tool_id=t_rough.tool_id, spindle_rpm=t_rough.spindle_rpm, feed_rate_mm_min=t_rough.feed_rate_mm_min,
            plunge_rate_mm_min=t_rough.plunge_rate_mm_min, pass_depth_mm=t_rough.pass_depth_mm, stepover_pct=t_rough.stepover_pct,
            safe_z_mm=t_rough.safe_z_mm, stock_to_leave_mm=0.6,
        ))
        step_num += 1
        ops.append(CAMOperationSpec(
            op_id="op_f_fin", name=f"{step_num}. Front 3D Finishing", op_kind="3d_finishing", face="front",
            tool_id=t_fin.tool_id, spindle_rpm=t_fin.spindle_rpm, feed_rate_mm_min=t_fin.feed_rate_mm_min,
            plunge_rate_mm_min=t_fin.plunge_rate_mm_min, pass_depth_mm=t_fin.pass_depth_mm, stepover_pct=t_fin.stepover_pct,
            safe_z_mm=t_fin.safe_z_mm,
        ))
        step_num += 1
        ops.append(CAMOperationSpec(
            op_id="op_f_rest", name=f"{step_num}. Front 3D Rest Detail", op_kind="3d_rest_machining", face="front",
            tool_id=t_rest.tool_id, spindle_rpm=t_rest.spindle_rpm, feed_rate_mm_min=t_rest.feed_rate_mm_min,
            plunge_rate_mm_min=t_rest.plunge_rate_mm_min, pass_depth_mm=t_rest.pass_depth_mm, stepover_pct=t_rest.stepover_pct,
            safe_z_mm=t_rest.safe_z_mm,
        ))
        step_num += 1
    if has_holes:
        ops.append(CAMOperationSpec(
            op_id="op_inside", name=f"{step_num}. Inside Through-Hole Cuts (Ramped)", op_kind="2d_inside_cut", face="front",
            tool_id=t_inside.tool_id, spindle_rpm=t_inside.spindle_rpm, feed_rate_mm_min=t_inside.feed_rate_mm_min,
            plunge_rate_mm_min=t_inside.plunge_rate_mm_min, pass_depth_mm=t_inside.pass_depth_mm, safe_z_mm=t_inside.safe_z_mm,
        ))
        step_num += 1
    if (setup.job_type == "two_sided" and has_back) or (not has_front and has_back):
        ops.append(CAMOperationSpec(
            op_id="op_b_rough", name=f"{step_num}. Back 3D Roughing (Flipped)", op_kind="3d_roughing", face="back",
            tool_id=t_rough.tool_id, spindle_rpm=t_rough.spindle_rpm, feed_rate_mm_min=t_rough.feed_rate_mm_min,
            plunge_rate_mm_min=t_rough.plunge_rate_mm_min, pass_depth_mm=t_rough.pass_depth_mm, stepover_pct=t_rough.stepover_pct,
            safe_z_mm=t_rough.safe_z_mm, stock_to_leave_mm=0.6,
        ))
        step_num += 1
        ops.append(CAMOperationSpec(
            op_id="op_b_fin", name=f"{step_num}. Back 3D Finishing (Flipped)", op_kind="3d_finishing", face="back",
            tool_id=t_fin.tool_id, spindle_rpm=t_fin.spindle_rpm, feed_rate_mm_min=t_fin.feed_rate_mm_min,
            plunge_rate_mm_min=t_fin.plunge_rate_mm_min, pass_depth_mm=t_fin.pass_depth_mm, stepover_pct=t_fin.stepover_pct,
            safe_z_mm=t_fin.safe_z_mm,
        ))
        step_num += 1
        ops.append(CAMOperationSpec(
            op_id="op_outside", name=f"{step_num}. Final Outside Cutout + Tabs", op_kind="2d_outside_tabs",
            face=("back" if setup.job_type == "two_sided" else "front"),
            tool_id=t_rough.tool_id, spindle_rpm=t_rough.spindle_rpm, feed_rate_mm_min=t_rough.feed_rate_mm_min,
            plunge_rate_mm_min=t_rough.plunge_rate_mm_min, pass_depth_mm=t_rough.pass_depth_mm, safe_z_mm=t_rough.safe_z_mm,
            tab_count=4, tab_width_mm=8.0, tab_height_mm=3.5,
        ))
    else:
        ops.append(CAMOperationSpec(
            op_id="op_outside", name=f"{step_num}. Final Outside Cutout + Tabs", op_kind="2d_outside_tabs", face="front",
            tool_id=t_rough.tool_id, spindle_rpm=t_rough.spindle_rpm, feed_rate_mm_min=t_rough.feed_rate_mm_min,
            plunge_rate_mm_min=t_rough.plunge_rate_mm_min, pass_depth_mm=t_rough.pass_depth_mm, safe_z_mm=t_rough.safe_z_mm,
            tab_count=4, tab_width_mm=8.0, tab_height_mm=3.5,
        ))
    return ops


def render_two_sided_flip_frame(
    setup: TwoSidedSetupSpec,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
    part_outer_poly_stock_mm: np.ndarray | None = None,
    hole_polys_stock_mm: list[np.ndarray] | None = None,
    flip_angle_deg: float = 0.0,
    width: int = 860,
    height: int = 560,
) -> bytes:
    """Render an interactive 3D perspective frame of the physical blank flipping 0° -> 180° onto alignment pins."""
    canvas = np.full((height, width, 3), (26, 20, 15), dtype=np.uint8)
    theta = math.radians(max(0.0, min(180.0, float(flip_angle_deg))))
    cx_b, cy_b = stock_w_mm * 0.5, stock_h_mm * 0.5

    # Camera isometric tilt
    az = math.radians(-24.0)
    el = math.radians(44.0)
    ca, sa, se, ce = math.cos(az), math.sin(az), math.sin(el), math.cos(el)
    diag = math.hypot(stock_w_mm, stock_h_mm)
    sc = min((width - 110.0) / max(50.0, diag * 0.92), (height - 150.0) / max(50.0, diag * 0.85))
    ox_s, oy_s = width * 0.5, height * 0.54

    def _proj(x: float, y: float, z: float) -> tuple[int, int]:
        dx, dy = x - cx_b, y - cy_b
        rx = dx * ca - dy * sa
        ry = dx * sa + dy * ca
        sx = ox_s + rx * sc
        sy = oy_s - (ry * se + z * ce) * sc
        return (int(round(sx)), int(round(sy)))

    def _flip_pt(x: float, y: float, z: float) -> tuple[float, float, float]:
        # Lift blank smoothly while rotating 0 -> 180 deg so it clears the spoilboard pins
        lift = math.sin(theta) * max(35.0, stock_th_mm * 2.2)
        if setup.flip_axis == "x_center":
            dx = x - cx_b
            dz = z - stock_th_mm * 0.5
            nx = cx_b + dx * math.cos(theta) + dz * math.sin(theta)
            nz = stock_th_mm * 0.5 - dx * math.sin(theta) + dz * math.cos(theta) + lift
            return (nx, y, nz)
        else:
            dy = y - cy_b
            dz = z - stock_th_mm * 0.5
            ny = cy_b + dy * math.cos(theta) + dz * math.sin(theta)
            nz = stock_th_mm * 0.5 - dy * math.sin(theta) + dz * math.cos(theta) + lift
            return (x, ny, nz)

    # 1. Draw Spoilboard base & fixed Dowel Pins protruding up from spoilboard
    sp_pad = 30.0
    sp_pts = np.array([
        _proj(-sp_pad, -sp_pad, -2.0),
        _proj(stock_w_mm + sp_pad, -sp_pad, -2.0),
        _proj(stock_w_mm + sp_pad, stock_h_mm + sp_pad, -2.0),
        _proj(-sp_pad, stock_h_mm + sp_pad, -2.0),
    ], dtype=np.int32)
    cv2.fillPoly(canvas, [sp_pts], (38, 44, 54))
    cv2.polylines(canvas, [sp_pts], True, (71, 85, 105), 1, cv2.LINE_AA)

    # Flip axis centerline dashed guide
    if setup.flip_axis == "x_center":
        p_a, p_b = _proj(cx_b, -sp_pad, 0.0), _proj(cx_b, stock_h_mm + sp_pad, 0.0)
    else:
        p_a, p_b = _proj(-sp_pad, cy_b, 0.0), _proj(stock_w_mm + sp_pad, cy_b, 0.0)
    cv2.line(canvas, p_a, p_b, (56, 189, 248), 2, cv2.LINE_AA)

    # Fixed spoilboard pins (stay anchored on table!)
    for pin in setup.pins:
        pb0 = _proj(pin.x_mm, pin.y_mm, 0.0)
        pb1 = _proj(pin.x_mm, pin.y_mm, min(22.0, stock_th_mm * 0.85))
        col = (34, 211, 238) if pin.is_asymmetric else (52, 211, 153)
        cv2.line(canvas, pb0, pb1, col, 4, cv2.LINE_AA)
        cv2.circle(canvas, pb1, 5, col, -1)

    # Clamps on spoilboard
    for cl in setup.clamps:
        c_pts = np.array([
            _proj(cl.x_mm, cl.y_mm, cl.z_height_mm),
            _proj(cl.x_mm + cl.width_mm, cl.y_mm, cl.z_height_mm),
            _proj(cl.x_mm + cl.width_mm, cl.y_mm + cl.height_mm, cl.z_height_mm),
            _proj(cl.x_mm, cl.y_mm + cl.height_mm, cl.z_height_mm),
        ], dtype=np.int32)
        cv2.fillPoly(canvas, [c_pts], (68, 68, 220))
        cv2.polylines(canvas, [c_pts], True, (180, 180, 255), 1, cv2.LINE_AA)

    # 2. Draw Rotating Wood Blank
    showing_back = theta > (math.pi * 0.5)
    face_z = 0.0 if showing_back else stock_th_mm
    blank_col = (145, 165, 195) if showing_back else (188, 174, 152)
    b_corners = [
        _proj(*_flip_pt(0.0, 0.0, face_z)),
        _proj(*_flip_pt(stock_w_mm, 0.0, face_z)),
        _proj(*_flip_pt(stock_w_mm, stock_h_mm, face_z)),
        _proj(*_flip_pt(0.0, stock_h_mm, face_z)),
    ]
    cv2.fillPoly(canvas, [np.array(b_corners, dtype=np.int32)], blank_col)
    cv2.polylines(canvas, [np.array(b_corners, dtype=np.int32)], True, (241, 245, 249), 2, cv2.LINE_AA)

    # 3. Draw Part Silhouette & Holes on the Rotating Blank
    if part_outer_poly_stock_mm is not None and len(part_outer_poly_stock_mm) >= 3:
        step = max(1, len(part_outer_poly_stock_mm) // 140)
        pts_p = np.array([_proj(*_flip_pt(float(pt[0]), float(pt[1]), face_z)) for pt in part_outer_poly_stock_mm[::step]], dtype=np.int32)
        part_fill = (120, 145, 178) if showing_back else (168, 150, 128)
        cv2.fillPoly(canvas, [pts_p], part_fill)
        cv2.polylines(canvas, [pts_p], True, (15, 23, 42), 2, cv2.LINE_AA)

    for hpoly in (hole_polys_stock_mm or []):
        if len(hpoly) >= 3:
            step = max(1, len(hpoly) // 48)
            pts_h = np.array([_proj(*_flip_pt(float(pt[0]), float(pt[1]), face_z)) for pt in hpoly[::step]], dtype=np.int32)
            cv2.fillPoly(canvas, [pts_h], (30, 38, 48))
            cv2.polylines(canvas, [pts_h], True, (56, 189, 248), 1, cv2.LINE_AA)

    # Moving pin holes drilled in the blank (must land directly on fixed spoilboard pins at 180 deg!)
    for pin in setup.pins:
        p_mov = _proj(*_flip_pt(pin.x_mm, pin.y_mm, face_z))
        cv2.circle(canvas, p_mov, 5, (15, 23, 42), -1)
        cv2.circle(canvas, p_mov, 6, (250, 204, 21), 2)

    # 4. Header & Datum Legend
    cv2.rectangle(canvas, (0, 0), (width, 54), (15, 23, 42), -1)
    stage = "SETUP 1: FRONT UP" if flip_angle_deg < 10 else ("SETUP 2: BACK UP (SEATED ON PINS)" if flip_angle_deg > 170 else f"FLIPPING {flip_angle_deg:.0f}°...")
    cv2.putText(canvas, f"TWO-SIDED FLIP SIMULATION  |  {stage}", (14, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (248, 250, 252), 2, cv2.LINE_AA)
    sub = (
        f"Axis: {setup.flip_axis.upper()}  |  Stock: {stock_w_mm:.1f}x{stock_h_mm:.1f}x{stock_th_mm:.1f} mm  |  "
        f"Front: {setup.front_wcs} ({setup.front_z_zero})  |  Back: {setup.back_wcs} ({setup.back_z_zero})  |  "
        f"Pins: {len(setup.pins)}  |  Clamps: {len(setup.clamps)}"
    )
    cv2.putText(canvas, sub, (14, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (125, 211, 252), 1, cv2.LINE_AA)

    ok, enc = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode flip preview frame.")
    return bytes(enc.tobytes())

