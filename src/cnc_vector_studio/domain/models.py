"""Core domain data models for documents, settings, layers, paths, and statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class PrepSettings:
    """Deterministic image preparation settings applied in fixed order."""

    mode: Literal["bw", "color", "photo"] = "bw"
    grayscale: bool = True
    threshold: int = 128
    invert: bool = False
    despeckle_min_area: int = 4
    brightness: int = 0          # -100 .. 100
    contrast: float = 1.0        # 0.5 .. 2.5
    gamma: float = 1.0           # 0.3 .. 3.0
    denoise: int = 0             # 0 .. 10
    sharpen: float = 0.0         # 0.0 .. 2.0
    palette_colors: int = 0      # 0 = off; 2..32 = k-means/median-cut reduction


@dataclass(frozen=True)
class TraceSettings:
    """VTracer tracing parameters."""

    colormode: Literal["binary", "color"] = "binary"
    filter_speckle: int = 4
    color_precision: int = 6
    layer_difference: int = 16
    corner_threshold: int = 60
    length_threshold: float = 4.0
    splice_threshold: int = 45
    path_precision: int = 3


@dataclass(frozen=True)
class LayerRecord:
    """User-manageable vector layer."""

    layer_id: str
    name: str
    visible: bool = True
    export_enabled: bool = True
    locked: bool = False
    operation_role: str = "auto"
    color: str = "#64748b"

    def __post_init__(self) -> None:
        if self.operation_role == "auto":
            role = {"layer_cut": "cut", "layer_engrave": "engrave", "layer_reference": "reference"}.get(self.layer_id, "unassigned")
            object.__setattr__(self, "operation_role", role)


ContourClosure = Literal["explicit_closed", "coincident_closed", "open"]


@dataclass(frozen=True)
class PathSegment:
    """Normalized 2D vector segment in canvas pixel coordinates."""

    kind: Literal["line", "quad", "cubic"]
    start: tuple[float, float]
    end: tuple[float, float]
    ctrl1: tuple[float, float] | None = None
    ctrl2: tuple[float, float] | None = None


@dataclass(frozen=True)
class SubpathRecord:
    """A single contour starting at a move command."""

    segments: tuple[PathSegment, ...]
    closure: ContourClosure
    closed_explicitly: bool


@dataclass(frozen=True)
class PathRecord:
    """An SVG path element containing one or more ordered subpaths."""

    path_id: str
    subpaths: tuple[SubpathRecord, ...]
    fill: str | None = "#000000"
    stroke: str | None = None
    fill_rule: str = "nonzero"
    d_normalized: str = ""
    layer_id: str = "layer_main"
    group_id: str | None = None
    rotation_deg: float = 0.0
    geometry_kind: str = "unknown"
    text_meta: dict[str, Any] | None = None


@dataclass(frozen=True)
class VectorStats:
    """Honest geometry statistics computed from the parsed internal model."""

    path_elements: int
    subpath_contours: int
    explicit_closed: int
    coincident_closed: int
    open_contours: int
    segment_count: int
    node_count: int = 0
    control_handle_count: int = 0
    unsupported_dxf_entities: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CncReport:
    """Physical-unit CNC geometry check report (warnings, never guaranteed machinable)."""

    min_feature_mm: float
    tiny_paths: int
    duplicate_paths: int
    open_contours: int
    excessive_node_paths: int
    self_intersections_status: str = "Not checked (verify in Illustrator/Aspire)"
    warnings: tuple[str, ...] = ()


@dataclass
class VectorDocument:
    """Traced vector document with physical scale, layers, and provenance."""

    canvas_width_px: int
    canvas_height_px: int
    physical_width_mm: float
    raw_svg: str
    physical_height_mm_override: float | None = None
    mm_per_px_override: float | None = None
    paths: list[PathRecord] = field(default_factory=list)
    layers: list[LayerRecord] = field(
        default_factory=lambda: [LayerRecord(layer_id="layer_main", name="Main Design")]
    )
    stats: VectorStats = field(
        default_factory=lambda: VectorStats(0, 0, 0, 0, 0, 0)
    )
    engine_name: str = "vtracer"
    engine_version: str = ""
    prep_settings: PrepSettings = field(default_factory=PrepSettings)
    trace_settings: TraceSettings = field(default_factory=TraceSettings)
    project_name: str = "Untitled Project"
    stock_width_mm: float = 0.0
    stock_height_mm: float = 0.0
    stock_thickness_mm: float = 24.0
    is_dirty: bool = False
    groups: list[dict[str, Any]] = field(default_factory=list)
    cumulative_rotation_deg: float = 0.0
    cam_settings: dict[str, Any] = field(default_factory=dict)
    is_toolpath_stale: bool = True
    is_clearance_stale: bool = False
    has_generated_toolpaths: bool = False
    toolpath_revision: int = 1
    release_state: str = "draft"
    scale_decision: dict[str, Any] = field(default_factory=dict)
    source_art_box_norm: tuple[float, float, float, float] | None = None
    relief_model: dict[str, Any] = field(default_factory=dict)
    project_memory: dict[str, Any] = field(
        default_factory=lambda: {
            "design_decisions": [],
            "constraints": {"min_bridge_width_mm": 5.0, "max_deviation_mm": 0.05},
            "pending_questions": [],
            "unconfirmed_measurements": {},
            "ai_history": [],
        }
    )

    @property
    def physical_height_mm(self) -> float:
        """Return aspect-locked physical height in millimetres."""
        if self.physical_height_mm_override is not None:
            return self.physical_height_mm_override
        if self.canvas_width_px <= 0:
            return 0.0
        return self.physical_width_mm * (self.canvas_height_px / self.canvas_width_px)

    @property
    def mm_per_px(self) -> float:
        """Return physical scale factor in mm per canvas coordinate unit."""
        if self.mm_per_px_override is not None:
            return self.mm_per_px_override
        if self.canvas_width_px <= 0:
            return 1.0
        return self.physical_width_mm / self.canvas_width_px


@dataclass(frozen=True)
class ToolDefinition:
    """Detailed CNC tool geometry definition for cutting comparison and CAM planning."""

    tool_id: str
    name: str
    tool_type: Literal["flat_end_mill", "ball_nose", "v_bit", "engraving", "drill"]
    diameter_mm: float
    cutting_length_mm: float  # Length of cut (LOC / flute length)
    shank_diameter_mm: float
    overall_reach_mm: float  # Max stickout / reach before collet
    v_angle_deg: float | None = None  # Included angle for V-bits (e.g. 60.0 or 90.0)
    tip_diameter_mm: float = 0.0  # Flat tip diameter for V-bits (e.g. 0.2 mm)
    tool_number: int = 1
    stickout_mm: float = 30.0
    intended_operation: str = "through_cut"  # "through_cut", "roughing", "finishing", "v_carve", "engraving"
    intended_depth_mm: float = 24.0
    default_feed_rate_mm_min: float = 1200.0
    default_plunge_rate_mm_min: float = 300.0
    default_spindle_rpm: int = 16000
    is_custom: bool = False
    manufacturer_id: str = ""

    def effective_width_at_depth(self, depth_mm: float) -> float:
        """Calculate effective cutting width at a given cutting depth."""
        import math
        if self.tool_type in ("v_bit", "engraving") and self.v_angle_deg:
            half_angle_rad = math.radians(self.v_angle_deg * 0.5)
            # W = tip_diameter + 2 * depth * tan(theta / 2)
            calculated_w = self.tip_diameter_mm + 2.0 * depth_mm * math.tan(half_angle_rad)
            return min(self.diameter_mm, max(self.tip_diameter_mm, calculated_w))
        return self.diameter_mm


@dataclass
class MachineProfile:
    """CNC machine configuration, workholding, and fabrication parameters."""

    controller_type: str = "GRBL v1.1"  # "GRBL", "LinuxCNC", "Masso", "Mach4"
    postprocessor: str = "grbl_mm.cps"
    travel_x_mm: float = 800.0
    travel_y_mm: float = 1200.0
    travel_z_mm: float = 120.0
    stock_material: str = "Solid White Oak"
    stock_thickness_mm: float = 24.0
    stock_width_mm: float = 600.0
    stock_length_mm: float = 950.0
    work_zero_location: str = "Top Surface, Lower-Left Corner"
    z_zero_reference: Literal["stock_top", "spoilboard"] = "stock_top"
    safe_z_clearance_mm: float = 10.0
    clearance_z_mm: float = 5.0
    retract_z_mm: float = 3.0
    spoilboard_allowance_mm: float = 0.5
    through_cut_allowance_mm: float = 0.2
    tool_change_type: str = "Manual with Z-Probe macro"
    workholding_method: str = "Perimeter step clamps & tape/CA glue holddown"
    is_cam_verified: bool = False


@dataclass
class CamOperationConfig:
    """User-editable configuration for an individual machining operation."""

    operation_id: str
    name: str
    enabled: bool = True
    operation_type: Literal["engrave_follow", "engrave_pocket", "engrave_vcarve", "profile_inside", "profile_outside", "finishing_inside", "pocket_clearing"] = "profile_inside"
    tool_id: str = "T05_3175_EM"
    target_depth_mm: float = 24.0
    stepdown_mm: float = 3.0
    stepover_mm: float = 1.5
    finishing_allowance_mm: float = 0.0
    feed_cut_mm_min: float = 1200.0
    feed_plunge_mm_min: float = 300.0
    feed_ramp_mm_min: float = 600.0
    spindle_rpm: int = 16000
    cut_direction: Literal["climb", "conventional"] = "climb"
    lead_in_type: Literal["ramp", "plunge", "spiral"] = "ramp"
    tabs_enabled: bool = False
    tab_count: int = 6
    tab_width_mm: float = 8.0
    tab_height_mm: float = 3.5
    through_cut_allowance_mm: float = 0.2
    spoilboard_allowance_mm: float = 0.5
    layer_ids: tuple[str, ...] = ("layer_cut",)


@dataclass
class FixtureClamp:
    """User-defined physical clamp / fixture obstacle zone."""

    clamp_id: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    comment: str = "Perimeter step clamp"


@dataclass
class CamJobSettings:
    """Complete persistent CAM job setup matching desktop and browser."""

    stock_width_mm: float = 600.0
    stock_height_mm: float = 950.0
    stock_thickness_mm: float = 24.0
    z_zero_reference: Literal["stock_top", "spoilboard"] = "stock_top"
    safe_z_mm: float = 10.0
    clearance_z_mm: float = 5.0
    retract_z_mm: float = 3.0
    machine_profile: MachineProfile = field(default_factory=MachineProfile)
    operations: list[CamOperationConfig] = field(default_factory=list)
    custom_tools: list[ToolDefinition] = field(default_factory=list)
    fixture_clamps: list[FixtureClamp] = field(default_factory=list)
    release_state: str = "draft"
    release_notes: str = ""
    is_toolpath_stale: bool = True
    has_generated_toolpaths: bool = False
    toolpath_revision: int = 1


def get_standard_tool_library() -> list[ToolDefinition]:
    """Complete CNC tool library covering metric 2, 3, 6mm, imperial 3.175, 6.35mm, and V-bits."""
    return [
        ToolDefinition(
            tool_id="T01_60V",
            name="60° V-Bit (0.2 mm tip)",
            tool_type="v_bit",
            diameter_mm=6.0,
            cutting_length_mm=12.0,
            shank_diameter_mm=6.0,
            overall_reach_mm=25.0,
            v_angle_deg=60.0,
            tip_diameter_mm=0.2,
            tool_number=1,
            intended_operation="engraving",
            intended_depth_mm=1.5,
            default_feed_rate_mm_min=1600.0,
            default_plunge_rate_mm_min=400.0,
            default_spindle_rpm=18000,
        ),
        ToolDefinition(
            tool_id="T02_90V",
            name="90° V-Bit (0.2 mm tip)",
            tool_type="v_bit",
            diameter_mm=12.7,
            cutting_length_mm=10.0,
            shank_diameter_mm=6.35,
            overall_reach_mm=25.0,
            v_angle_deg=90.0,
            tip_diameter_mm=0.2,
            tool_number=2,
            intended_operation="engraving",
            intended_depth_mm=1.5,
            default_feed_rate_mm_min=1600.0,
            default_plunge_rate_mm_min=400.0,
            default_spindle_rpm=18000,
        ),
        ToolDefinition(
            tool_id="T03_2MM_EM",
            name="2.0 mm Flat End Mill (Detail / Sharp Corners)",
            tool_type="flat_end_mill",
            diameter_mm=2.0,
            cutting_length_mm=8.0,
            shank_diameter_mm=3.175,
            overall_reach_mm=20.0,
            tool_number=3,
            intended_operation="finishing",
            intended_depth_mm=12.0,
            default_feed_rate_mm_min=800.0,
            default_plunge_rate_mm_min=200.0,
            default_spindle_rpm=18000,
        ),
        ToolDefinition(
            tool_id="T04_3MM_EM",
            name="3.0 mm Metric Flat End Mill",
            tool_type="flat_end_mill",
            diameter_mm=3.0,
            cutting_length_mm=12.0,
            shank_diameter_mm=3.0,
            overall_reach_mm=25.0,
            tool_number=4,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1100.0,
            default_plunge_rate_mm_min=250.0,
            default_spindle_rpm=16000,
        ),
        ToolDefinition(
            tool_id="T05_3175_EM",
            name="1/8\" (3.175 mm) Flat End Mill",
            tool_type="flat_end_mill",
            diameter_mm=3.175,
            cutting_length_mm=12.7,
            shank_diameter_mm=3.175,
            overall_reach_mm=28.0,
            tool_number=5,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1200.0,
            default_plunge_rate_mm_min=300.0,
            default_spindle_rpm=16000,
        ),
        ToolDefinition(
            tool_id="T06_6MM_EM",
            name="6.0 mm Metric Flat End Mill",
            tool_type="flat_end_mill",
            diameter_mm=6.0,
            cutting_length_mm=22.0,
            shank_diameter_mm=6.0,
            overall_reach_mm=35.0,
            tool_number=6,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1800.0,
            default_plunge_rate_mm_min=350.0,
            default_spindle_rpm=16000,
        ),
        ToolDefinition(
            tool_id="T07_635_EM",
            name="1/4\" (6.35 mm) Flat End Mill (Roughing/Perimeter)",
            tool_type="flat_end_mill",
            diameter_mm=6.35,
            cutting_length_mm=25.4,
            shank_diameter_mm=6.35,
            overall_reach_mm=38.0,
            tool_number=7,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1800.0,
            default_plunge_rate_mm_min=350.0,
            default_spindle_rpm=16000,
        ),
        ToolDefinition(
            tool_id="T08_3175_LONG_EM",
            name="1/8\" (3.175 mm) Long-Reach End Mill (25.4 mm Cut)",
            tool_type="flat_end_mill",
            diameter_mm=3.175,
            cutting_length_mm=25.4,
            shank_diameter_mm=6.35,
            overall_reach_mm=38.0,
            tool_number=8,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1100.0,
            default_plunge_rate_mm_min=280.0,
            default_spindle_rpm=16000,
        ),
        ToolDefinition(
            tool_id="T09_635_DOWNCUT_EM",
            name="1/4\" (6.35 mm) Downcut Spiral (Tearout-Free Hardwood)",
            tool_type="flat_end_mill",
            diameter_mm=6.35,
            cutting_length_mm=25.4,
            shank_diameter_mm=6.35,
            overall_reach_mm=38.0,
            tool_number=9,
            intended_operation="through_cut",
            intended_depth_mm=24.0,
            default_feed_rate_mm_min=1800.0,
            default_plunge_rate_mm_min=320.0,
            default_spindle_rpm=16000,
        ),
    ]


def compute_job_cost_estimate(
    cycle_time_minutes: float,
    hourly_router_rate: float = 1500.0,
    timber_cost: float = 4500.0,
    finishing_cost: float = 800.0,
    margin_pct: float = 35.0,
    currency: str = "ETB",
) -> dict[str, Any]:
    """Compute private owner production cost & suggested client price (never included in operator files)."""
    hours = max(0.0, float(cycle_time_minutes)) / 60.0
    machining_cost = hours * max(0.0, float(hourly_router_rate))
    base_cost = machining_cost + max(0.0, float(timber_cost)) + max(0.0, float(finishing_cost))
    m_clamped = max(0.0, min(90.0, float(margin_pct)))
    suggested_price = base_cost / max(0.1, 1.0 - (m_clamped / 100.0)) if m_clamped > 0 else base_cost
    profit = suggested_price - base_cost
    return {
        "currency": str(currency or "ETB"),
        "cycle_time_minutes": round(float(cycle_time_minutes), 1),
        "hourly_router_rate": round(float(hourly_router_rate), 2),
        "machining_cost": round(machining_cost, 2),
        "timber_cost": round(float(timber_cost), 2),
        "finishing_cost": round(float(finishing_cost), 2),
        "total_production_cost": round(base_cost, 2),
        "margin_pct": round(m_clamped, 1),
        "estimated_profit": round(profit, 2),
        "suggested_client_price": round(suggested_price, 2),
    }


def get_default_cross_cam_operations(stock_thickness_mm: float = 24.0) -> list[CamOperationConfig]:
    """Default multi-operation CAM setup specifically calibrated for the Ethiopian Processional Cross."""
    return [
        CamOperationConfig(
            operation_id="OP01_ENGRAVE",
            name="1. Shallow Decorative V-Engraving (Blue Layer)",
            enabled=True,
            operation_type="engrave_follow",
            tool_id="T01_60V",
            target_depth_mm=1.5,
            stepdown_mm=1.5,
            stepover_mm=0.5,
            finishing_allowance_mm=0.0,
            feed_cut_mm_min=1600.0,
            feed_plunge_mm_min=400.0,
            feed_ramp_mm_min=800.0,
            spindle_rpm=18000,
            cut_direction="climb",
            lead_in_type="ramp",
            tabs_enabled=False,
            layer_ids=("layer_engrave", "engrave"),
        ),
        CamOperationConfig(
            operation_id="OP02_CUTOUTS",
            name="2. Internal Openings Through-Cutting (1/8\" Endmill)",
            enabled=True,
            operation_type="profile_inside",
            tool_id="T05_3175_EM",
            target_depth_mm=stock_thickness_mm,
            stepdown_mm=3.0,
            stepover_mm=1.5,
            finishing_allowance_mm=0.0,
            feed_cut_mm_min=1200.0,
            feed_plunge_mm_min=300.0,
            feed_ramp_mm_min=600.0,
            spindle_rpm=16000,
            cut_direction="climb",
            lead_in_type="ramp",
            tabs_enabled=False,
            through_cut_allowance_mm=0.2,
            spoilboard_allowance_mm=0.5,
            layer_ids=("layer_cut", "cut"),
        ),
        CamOperationConfig(
            operation_id="OP03_PERIMETER",
            name="3. Outer Perimeter Profile with Tabs (1/4\" Endmill)",
            enabled=True,
            operation_type="profile_outside",
            tool_id="T07_635_EM",
            target_depth_mm=stock_thickness_mm,
            stepdown_mm=3.5,
            stepover_mm=3.0,
            finishing_allowance_mm=0.0,
            feed_cut_mm_min=1800.0,
            feed_plunge_mm_min=350.0,
            feed_ramp_mm_min=800.0,
            spindle_rpm=16000,
            cut_direction="climb",
            lead_in_type="ramp",
            tabs_enabled=True,
            tab_count=6,
            tab_width_mm=8.0,
            tab_height_mm=3.5,
            through_cut_allowance_mm=0.2,
            spoilboard_allowance_mm=0.5,
            layer_ids=("layer_cut", "cut"),
        ),
        CamOperationConfig(
            operation_id="OP04_DETAIL_FINISH",
            name="4. Optional Internal Corner Detail Finish (2.0 mm Endmill)",
            enabled=False,
            operation_type="finishing_inside",
            tool_id="T03_2MM_EM",
            target_depth_mm=stock_thickness_mm,
            stepdown_mm=2.0,
            stepover_mm=0.8,
            finishing_allowance_mm=0.0,
            feed_cut_mm_min=800.0,
            feed_plunge_mm_min=200.0,
            feed_ramp_mm_min=400.0,
            spindle_rpm=18000,
            cut_direction="climb",
            lead_in_type="ramp",
            tabs_enabled=False,
            through_cut_allowance_mm=0.2,
            spoilboard_allowance_mm=0.5,
            layer_ids=("layer_cut", "cut"),
        ),
    ]
