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
    stock_thickness_mm: float = 19.0
    is_dirty: bool = False
    groups: list[dict[str, Any]] = field(default_factory=list)
    cumulative_rotation_deg: float = 0.0

    @property
    def physical_height_mm(self) -> float:
        """Return aspect-locked physical height in millimetres."""
        if self.canvas_width_px <= 0:
            return 0.0
        return self.physical_width_mm * (self.canvas_height_px / self.canvas_width_px)

    @property
    def mm_per_px(self) -> float:
        """Return physical scale factor in mm per canvas coordinate unit."""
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
    cutting_length_mm: float  # Length of cut (LOC)
    shank_diameter_mm: float
    overall_reach_mm: float  # Max stickout / reach before collet
    v_angle_deg: float | None = None  # Included angle for V-bits (e.g. 60.0 or 90.0)
    tip_diameter_mm: float = 0.0  # Flat tip diameter for V-bits (e.g. 0.2 mm)
    intended_operation: str = "through_cut"  # "through_cut", "roughing", "finishing", "v_carve", "engraving"
    intended_depth_mm: float = 19.0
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
    stock_thickness_mm: float = 19.0
    stock_width_mm: float = 600.0
    stock_length_mm: float = 950.0
    work_zero_location: str = "Top Surface, Lower-Left Corner"
    safe_z_clearance_mm: float = 10.0
    tool_change_type: str = "Manual with Z-Probe macro"
    workholding_method: str = "Perimeter step clamps & tape/CA glue holddown"
    is_cam_verified: bool = False
