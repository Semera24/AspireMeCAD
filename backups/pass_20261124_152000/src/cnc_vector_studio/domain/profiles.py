"""Operator and Machine Profiles, Machining Operations, and Handoff Data Models."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass
class ToolDefinition:
    """Cutter geometry and operational parameters."""

    tool_id: str
    name: str
    tool_type: Literal["endmill_downcut", "endmill_upcut", "vbit_60", "vbit_90", "ballnose", "straight"]
    diameter_mm: float
    flute_length_mm: float
    total_reach_mm: float
    shank_diameter_mm: float = 6.0
    max_rpm: int = 18000
    recommended_feed_mmpm: float = 1200.0


@dataclass
class MachiningOperation:
    """Setup parameters for a distinct CNC operation."""

    op_id: str
    op_type: Literal["engrave", "through_cut", "outside_profile", "finishing"]
    name: str
    target_layer_id: str
    tool_id: str
    cut_depth_mm: float
    stepdown_mm: float
    feed_rate_mmpm: float = 1200.0
    plunge_rate_mmpm: float = 400.0
    spindle_rpm: int = 16000
    entry_strategy: Literal["ramp", "helix", "plunge"] = "ramp"
    machining_allowance_mm: float = 0.0
    safe_z_mm: float = 15.0
    tabs_enabled: bool = False
    tab_width_mm: float = 6.0
    tab_thickness_mm: float = 2.0
    tab_count: int = 4


@dataclass
class MachineProfile:
    """Detailed specifications of target CNC machine and controller."""

    machine_id: str
    name: str
    controller: str  # e.g., "GRBL", "LinuxCNC", "Mach3", "Mach4", "Masso", "Syntec", "DSP"
    cam_postprocessor: str  # Verified postprocessor identifier
    supported_extensions: list[str] = field(default_factory=lambda: [".nc", ".gcode", ".tap"])
    gcode_flavor: str = "generic_rs274ngc"
    units: Literal["mm", "inch"] = "mm"
    travel_x_mm: float = 0.0
    travel_y_mm: float = 0.0
    travel_z_mm: float = 0.0
    work_zero_convention: str = "bottom_left_stock_top"
    stock_orientation: str = "x_parallel"
    spindle_type: str = "water_cooled_vfd"
    max_spindle_rpm: int = 24000
    tool_change_type: Literal["manual_touchoff", "atc"] = "manual_touchoff"
    requires_stock_flip: bool = False
    is_verified_postprocessor: bool = False
    available_cutters: list[ToolDefinition] = field(default_factory=list)
    notes: str = ""


@dataclass
class OperatorProfile:
    """CNC operator identity and assignment."""

    operator_id: str
    name: str
    assigned_machine_ids: list[str] = field(default_factory=list)
    contact: str = ""
    facility: str = ""


@dataclass
class ProfileValidation:
    """Readiness assessment for production."""

    is_ready: bool
    status: Literal["Ready for Production", "Incomplete - Not Ready for Production"]
    missing_fields: list[str]
    warnings: list[str]


def validate_machine_profile(
    profile: MachineProfile,
    stock_thickness_mm: float | None = None,
    artwork_width_mm: float | None = None,
    artwork_height_mm: float | None = None,
) -> ProfileValidation:
    """Strictly evaluate machine profile completeness and envelope clearance."""
    missing: list[str] = []
    warnings: list[str] = []

    if not profile.machine_id.strip():
        missing.append("Machine ID is required.")
    if not profile.controller.strip() or profile.controller.lower() in ("unknown", "generic"):
        missing.append("Verified CNC controller name is required (e.g. Masso, LinuxCNC, Mach4).")
    if not profile.cam_postprocessor.strip() or not profile.is_verified_postprocessor:
        missing.append("Verified CAM postprocessor is not configured or unverified.")
    if profile.travel_x_mm <= 0:
        missing.append("X-axis travel limit must be specified (> 0 mm).")
    if profile.travel_y_mm <= 0:
        missing.append("Y-axis travel limit must be specified (> 0 mm).")
    if profile.travel_z_mm <= 0:
        missing.append("Z-axis travel limit must be specified (> 0 mm).")
    if not profile.available_cutters:
        missing.append("At least one cutter must be defined in machine tool library.")

    # Envelope validation if artwork bounds provided
    if artwork_width_mm is not None and profile.travel_x_mm > 0:
        if artwork_width_mm > profile.travel_x_mm:
            warnings.append(
                f"Artwork width ({artwork_width_mm:.1f} mm) exceeds X travel ({profile.travel_x_mm:.1f} mm)."
            )
    if artwork_height_mm is not None and profile.travel_y_mm > 0:
        if artwork_height_mm > profile.travel_y_mm:
            warnings.append(
                f"Artwork height ({artwork_height_mm:.1f} mm) exceeds Y travel ({profile.travel_y_mm:.1f} mm)."
            )
    if stock_thickness_mm is not None and profile.travel_z_mm > 0:
        if stock_thickness_mm * 2 > profile.travel_z_mm:
            warnings.append(
                f"Stock thickness ({stock_thickness_mm:.1f} mm) requires > {stock_thickness_mm*2:.1f} mm Z-clearance."
            )

    is_ready = len(missing) == 0 and len(warnings) == 0
    return ProfileValidation(
        is_ready=is_ready,
        status="Ready for Production" if is_ready else "Incomplete - Not Ready for Production",
        missing_fields=missing,
        warnings=warnings,
    )


def default_machine_profiles() -> list[MachineProfile]:
    """Default standard profiles for demonstration & customization."""
    return [
        MachineProfile(
            machine_id="shop_router_01",
            name="Production Heavy Gantry Router",
            controller="Syntec 6MB",
            cam_postprocessor="Syntec_ATC_mm",
            is_verified_postprocessor=False,  # Unverified until test cut
            supported_extensions=[".nc", ".cnc"],
            gcode_flavor="syntec_iso",
            units="mm",
            travel_x_mm=1300.0,
            travel_y_mm=2500.0,
            travel_z_mm=200.0,
            work_zero_convention="bottom_left_stock_top",
            stock_orientation="y_parallel",
            spindle_type="9kW ISO30 ATC",
            max_spindle_rpm=24000,
            tool_change_type="atc",
            available_cutters=[
                ToolDefinition("T01", "6mm 2-Flute Downcut Carbide", "endmill_downcut", 6.0, 22.0, 45.0),
                ToolDefinition("T02", "3.175mm 2-Flute Straight Endmill", "straight", 3.175, 12.0, 30.0),
                ToolDefinition("T03", "60° Solid Carbide V-Bit", "vbit_60", 12.7, 10.0, 35.0),
            ],
            notes="Requires 20mm vacuum spoilboard and composite hold-down tabs.",
        ),
        MachineProfile(
            machine_id="benchtop_router_02",
            name="Benchtop Test Router",
            controller="LinuxCNC",
            cam_postprocessor="LinuxCNC_G54_mm",
            is_verified_postprocessor=False,
            supported_extensions=[".ngc", ".gcode"],
            gcode_flavor="linuxcnc",
            units="mm",
            travel_x_mm=600.0,
            travel_y_mm=950.0,
            travel_z_mm=120.0,
            work_zero_convention="bottom_left_stock_top",
            stock_orientation="y_parallel",
            spindle_type="2.2kW ER20 Water-Cooled",
            max_spindle_rpm=24000,
            tool_change_type="manual_touchoff",
            available_cutters=[
                ToolDefinition("T01", "3.175mm Downcut", "endmill_downcut", 3.175, 12.0, 28.0),
                ToolDefinition("T02", "60° V-Bit", "vbit_60", 6.0, 8.0, 25.0),
            ],
            notes="Manual tool changes using auto-Z touchoff plate.",
        ),
    ]


def default_operator_profiles() -> list[OperatorProfile]:
    """Default operator profiles."""
    return [
        OperatorProfile(
            operator_id="OP_LEAD_01",
            name="Senior CNC Machinist",
            assigned_machine_ids=["shop_router_01"],
            facility="Main Woodworking Facility",
            contact="ext. 402",
        ),
        OperatorProfile(
            operator_id="OP_BENCH_02",
            name="Prototyping Technician",
            assigned_machine_ids=["benchtop_router_02"],
            facility="Prototyping Lab",
            contact="ext. 105",
        ),
    ]

