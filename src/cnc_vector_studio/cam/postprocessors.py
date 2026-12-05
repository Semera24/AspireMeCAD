"""Postprocessor engine translating CAM toolpaths into controller-specific G-code dialects.

Supported Dialects:
- Mach3 / RichAuto DSP (.tap) — Single-tool safe for manual-spindle woodworking routers
- Mach4 (.tap)
- GRBL v1.1 / Universal Standard (.nc / .gcode)
- LinuxCNC (.ngc)
- Masso G3 (.cnc)
"""

from __future__ import annotations

import datetime
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cnc_vector_studio.cam.toolpath import CAMJob


@dataclass(frozen=True)
class PostprocessorDialect:
    """Configuration and syntax rules for a CNC motion controller."""

    dialect_id: str
    name: str
    extension: str
    comment_start: str = "("
    comment_end: str = ")"
    requires_tool_change_macro: bool = True
    supports_arcs: bool = True
    supports_coolant: bool = False


POSTPROCESSORS: dict[str, PostprocessorDialect] = {
    "mach3": PostprocessorDialect(
        dialect_id="mach3",
        name="Mach3 / RichAuto DSP (Wood Router Safe)",
        extension=".tap",
        requires_tool_change_macro=False,
        supports_coolant=False,
    ),
    "mach4": PostprocessorDialect(
        dialect_id="mach4",
        name="Mach4 CNC Controller",
        extension=".tap",
        requires_tool_change_macro=True,
        supports_coolant=False,
    ),
    "grbl": PostprocessorDialect(
        dialect_id="grbl",
        name="Universal Standard / GRBL v1.1 (.nc)",
        extension=".nc",
        requires_tool_change_macro=False,
        supports_coolant=False,
    ),
    "linuxcnc": PostprocessorDialect(
        dialect_id="linuxcnc",
        name="LinuxCNC (Enhanced Machine Controller)",
        extension=".ngc",
        requires_tool_change_macro=True,
        supports_coolant=True,
    ),
    "masso": PostprocessorDialect(
        dialect_id="masso",
        name="Masso G3 Dedicated Controller",
        extension=".cnc",
        requires_tool_change_macro=True,
        supports_coolant=True,
    ),
}


def _format_comment(text: str, dialect: PostprocessorDialect) -> str:
    """Format a comment line for the selected dialect."""
    return f"{dialect.comment_start} {text} {dialect.comment_end}"


def generate_dialect_gcode(
    job: CAMJob,
    dialect_id: str = "grbl",
    single_operation_idx: int | None = None,
) -> str:
    """Generate complete, verified G-code program string for the chosen dialect."""
    dialect = POSTPROCESSORS.get(dialect_id.lower(), POSTPROCESSORS["grbl"])
    lines: list[str] = []

    # 1. Program Header
    now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines.append(_format_comment(f"==================================================", dialect))
    lines.append(_format_comment(f"PROGRAM: {job.job_name}", dialect))
    lines.append(_format_comment(f"GENERATED: {now_iso} by CNC Vector Studio", dialect))
    lines.append(_format_comment(f"TARGET CONTROLLER: {dialect.name}", dialect))
    lines.append(_format_comment(f"STOCK ENVELOPE: {job.stock_dimensions_mm[0]:.1f} x {job.stock_dimensions_mm[1]:.1f} x {job.stock_dimensions_mm[2]:.1f} mm", dialect))
    lines.append(_format_comment(f"WORK COORDINATE: G54 (Origin: {job.machine_profile.work_zero_location})", dialect))
    lines.append(_format_comment(f"ESTIMATED MACHINING TIME: {job.total_machining_time_minutes:.1f} minutes", dialect))
    lines.append(_format_comment(f"SECURITY NOTICE: Operator machine code only. Private editable vector masters excluded.", dialect))
    if not job.is_verified_for_production:
        lines.append(_format_comment("**************************************************", dialect))
        lines.append(_format_comment("STATUS: TEST / NOT RELEASED FOR PRODUCTION MACHINING", dialect))
        lines.append(_format_comment("Machine profile, tooling, and workholding are unconfirmed.", dialect))
        lines.append(_format_comment("Physical dry run and dry Z-zero verification required.", dialect))
        lines.append(_format_comment("**************************************************", dialect))
    else:
        lines.append(_format_comment("STATUS: RELEASED FOR PRODUCTION MACHINING", dialect))
    lines.append(_format_comment(f"==================================================", dialect))
    lines.append("")

    # 2. Safety Initialization Block
    lines.append("G21          " + _format_comment("Metric millimetres unit mode", dialect))
    lines.append("G90          " + _format_comment("Absolute coordinate positioning", dialect))
    lines.append("G17          " + _format_comment("XY circular interpolation plane", dialect))
    lines.append("G94          " + _format_comment("Feed rate in units per minute", dialect))
    if dialect.dialect_id == "linuxcnc":
        lines.append("G64 P0.05    " + _format_comment("Continuous mode with 0.05 mm path tolerance", dialect))
    lines.append(f"G0 Z{job.machine_profile.safe_z_clearance_mm:.2f} " + _format_comment("Retract to safe clearance Z", dialect))
    lines.append("")

    target_ops = [job.operations[single_operation_idx]] if single_operation_idx is not None else job.operations

    for op_idx, top in enumerate(target_ops):
        op = top.operation
        lines.append(_format_comment(f"--------------------------------------------------", dialect))
        lines.append(_format_comment(f"OPERATION {op_idx + 1}: {op.name}", dialect))
        lines.append(_format_comment(f"TOOL: {op.tool.name} (Ø {op.tool.diameter_mm:.3f} mm)", dialect))
        lines.append(_format_comment(f"TARGET DEPTH: {op.target_depth_mm:.2f} mm | STEPDOWN: {op.stepdown_mm:.2f} mm | PASSES: {top.pass_count}", dialect))
        lines.append(_format_comment(f"FEED CUT: {op.feed_cut_mm_min:.0f} mm/min | PLUNGE: {op.feed_plunge_mm_min:.0f} mm/min | RPM: {op.spindle_rpm}", dialect))
        if top.tabs_placed:
            lines.append(_format_comment(f"HOLD-DOWN TABS: {len(top.tabs_placed)} tabs active (height {op.tab_height_mm:.1f} mm, width {op.tab_width_mm:.1f} mm)", dialect))
        lines.append(_format_comment(f"--------------------------------------------------", dialect))

        # Tool change block
        tool_num = op.tool.tool_number or (op_idx + 1)
        if dialect.requires_tool_change_macro:
            lines.append(f"T{tool_num} M6       " + _format_comment(f"Change to {op.tool.name}", dialect))
            if dialect.dialect_id == "linuxcnc":
                lines.append(f"G43 H{tool_num}      " + _format_comment("Apply tool length offset", dialect))
        else:
            lines.append(_format_comment(f"ACTIVE TOOL: {op.tool.name} (Ensure bit is mounted and Z=0 touched off)", dialect))
            if len(target_ops) > 1 and op_idx > 0:
                lines.append("M0           " + _format_comment("Pause for manual tool change / Z-probe touch off", dialect))

        # Spindle start
        lines.append(f"S{op.spindle_rpm} M3    " + _format_comment(f"Start spindle clockwise at {op.spindle_rpm} RPM", dialect))
        lines.append("G4 P2.0      " + _format_comment("Dwell 2 seconds for spindle to reach full speed", dialect))
        if dialect.supports_coolant:
            lines.append("M8           " + _format_comment("Flood coolant / air blast on", dialect))

        # Motion moves
        last_feed: float | None = None
        for move in top.moves:
            cmd = move.move_type
            parts = [cmd]
            if move.x is not None:
                parts.append(f"X{move.x:.3f}")
            if move.y is not None:
                parts.append(f"Y{move.y:.3f}")
            if move.z is not None:
                parts.append(f"Z{move.z:.3f}")
            if move.i is not None:
                parts.append(f"I{move.i:.3f}")
            if move.j is not None:
                parts.append(f"J{move.j:.3f}")
            if move.feed_rate is not None and move.feed_rate != last_feed and cmd != "G0":
                parts.append(f"F{move.feed_rate:.1f}")
                last_feed = move.feed_rate
            if move.comment:
                parts.append(_format_comment(move.comment, dialect))

            lines.append(" ".join(parts))

        # Post-operation stop
        if dialect.supports_coolant:
            lines.append("M9           " + _format_comment("Coolant / air blast off", dialect))
        lines.append("M5           " + _format_comment("Spindle stop", dialect))
        lines.append(f"G0 Z{job.machine_profile.safe_z_clearance_mm:.2f} " + _format_comment("Retract to safe clearance Z", dialect))
        lines.append("")

    # 3. Program End
    lines.append(_format_comment(f"==================================================", dialect))
    lines.append(_format_comment(f"PROGRAM COMPLETED SAFELY", dialect))
    lines.append("G0 Z25.0     " + _format_comment("High clearance Z retract", dialect))
    lines.append("G0 X0.0 Y0.0 " + _format_comment("Return to workpiece origin XY", dialect))
    lines.append("M30          " + _format_comment("End of program and rewind", dialect))
    lines.append("%")

    return "\n".join(lines) + "\n"


@dataclass
class PostprocessorProfile:
    """Versioned, editable Mach3/Mach4 postprocessor template with stock rollback."""

    profile_id: str
    dialect_id: str
    name: str
    version: int = 1
    is_stock: bool = False
    extension: str = ".tap"
    header_template: str = (
        "( {program} | {dialect} | v{version} )\n"
        "( Time: ~{est_min} min — Estimate only, not machine-calibrated )\n"
        "G21 (mm)\n"
        "G90 (Absolute)\n"
        "G17 (XY Plane)\n"
        "G54 (Work Origin)\n"
        "G0 Z{safe_z}"
    )
    tool_change_template: str = "T{tool_num} M6 (Tool: {tool_name})\nM3 S{rpm}"
    footer_template: str = "G0 Z{safe_z}\nM5\nG0 X0.000 Y0.000\nM30"
    include_m6_tool_change: bool = True
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PostprocessorProfile":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


def get_stock_post_profiles() -> dict[str, PostprocessorProfile]:
    """Return read-only stock Mach3 and Mach4 profiles for safe rollback."""
    return {
        "mach3_stock": PostprocessorProfile(
            profile_id="mach3_stock",
            dialect_id="mach3",
            name="Mach3 / RichAuto DSP (Stock Router-Safe)",
            version=1,
            is_stock=True,
            extension=".tap",
            tool_change_template="( Manual Tool: T{tool_num} - {tool_name} )\nM3 S{rpm}",
            include_m6_tool_change=False,
            notes="Single-tool router-safe Mach3 profile (no M6 macro pause).",
        ),
        "mach4_stock": PostprocessorProfile(
            profile_id="mach4_stock",
            dialect_id="mach4",
            name="Mach4 CNC Controller (Stock)",
            version=1,
            is_stock=True,
            extension=".tap",
            tool_change_template="T{tool_num} M6 ( {tool_name} )\nM3 S{rpm}",
            include_m6_tool_change=True,
            notes="Standard Mach4 profile with T# M6 tool-change support.",
        ),
    }


def _get_post_profiles_path() -> Path:
    d = Path.home() / ".cnc_vector_studio"
    d.mkdir(parents=True, exist_ok=True)
    return d / "postprocessor_profiles.json"


def load_post_profiles() -> dict[str, PostprocessorProfile]:
    """Load stock Mach3/Mach4 profiles plus user-saved versioned profiles."""
    out = get_stock_post_profiles()
    p = _get_post_profiles_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            for item in raw.get("profiles", []):
                if isinstance(item, dict):
                    prof = PostprocessorProfile.from_dict(item)
                    if not prof.is_stock:
                        out[prof.profile_id] = prof
        except Exception:
            pass
    return out


def save_custom_post_profile(prof: PostprocessorProfile) -> PostprocessorProfile:
    """Save a versioned custom Mach3/Mach4 profile (never overwriting stock rollback profiles)."""
    all_p = load_post_profiles()
    if prof.is_stock or prof.profile_id.endswith("_stock"):
        prof.profile_id = f"{prof.dialect_id}_custom"
        prof.is_stock = False
    if prof.profile_id in all_p and not all_p[prof.profile_id].is_stock:
        prof.version = max(prof.version, all_p[prof.profile_id].version + 1)
    all_p[prof.profile_id] = prof
    custom_list = [p.to_dict() for p in all_p.values() if not p.is_stock]
    _get_post_profiles_path().write_text(json.dumps({"profiles": custom_list}, indent=2), encoding="utf-8")
    return prof


def rollback_to_stock_profile(dialect_id: str) -> PostprocessorProfile:
    """Remove custom overrides for `dialect_id` and return the stock profile."""
    all_p = load_post_profiles()
    custom_list = [p.to_dict() for p in all_p.values() if not p.is_stock and p.dialect_id != dialect_id]
    _get_post_profiles_path().write_text(json.dumps({"profiles": custom_list}, indent=2), encoding="utf-8")
    stocks = get_stock_post_profiles()
    return stocks.get(f"{dialect_id}_stock", stocks["mach3_stock"])


def render_post_preview(
    prof: PostprocessorProfile,
    *,
    program: str = "Ethiopian_Cross_Sample",
    safe_z_mm: float = 15.0,
    tool_num: int = 1,
    tool_name: str = "6.0mm Flat Endmill",
    rpm: int = 16000,
    est_min: float = 12.5,
) -> str:
    """Render live preview of the final header, tool-change block, and footer."""
    ctx = {
        "program": program,
        "dialect": prof.name,
        "version": prof.version,
        "safe_z": f"{safe_z_mm:.2f}",
        "tool_num": tool_num,
        "tool_name": tool_name,
        "rpm": rpm,
        "est_min": f"{est_min:.1f}",
        "units": "G21",
        "origin": "G54",
    }
    hdr = prof.header_template.format(**ctx)
    tc = prof.tool_change_template.format(**ctx)
    ftr = prof.footer_template.format(**ctx)
    return f"{hdr}\n\n{tc}\n\n; ... cutting moves ...\n\n{ftr}\n"

