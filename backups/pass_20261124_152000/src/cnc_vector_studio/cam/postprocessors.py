"""Postprocessor engine translating CAM toolpaths into controller-specific G-code dialects.

Supported Dialects:
- GRBL v1.1 (.nc / .gcode)
- LinuxCNC (.ngc)
- Masso G3 (.cnc)
- Mach4 (.tap)
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Callable

from cnc_vector_studio.cam.toolpath import CAMJob, OperationToolpath, ToolpathMove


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


POSTPROCESSORS: dict[str, PostprocessorDialect] = {
    "grbl": PostprocessorDialect(
        dialect_id="grbl",
        name="GRBL v1.1 / Candle / gSender",
        extension=".nc",
        requires_tool_change_macro=False,
    ),
    "linuxcnc": PostprocessorDialect(
        dialect_id="linuxcnc",
        name="LinuxCNC (Enhanced Machine Controller)",
        extension=".ngc",
        requires_tool_change_macro=True,
    ),
    "masso": PostprocessorDialect(
        dialect_id="masso",
        name="Masso G3 Dedicated Controller",
        extension=".cnc",
        requires_tool_change_macro=True,
    ),
    "mach4": PostprocessorDialect(
        dialect_id="mach4",
        name="Mach4 CNC Controller",
        extension=".tap",
        requires_tool_change_macro=True,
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
        tool_num = op_idx + 1
        if dialect.requires_tool_change_macro:
            lines.append(f"T{tool_num} M6       " + _format_comment(f"Change to {op.tool.name}", dialect))
            if dialect.dialect_id == "linuxcnc":
                lines.append(f"G43 H{tool_num}      " + _format_comment(f"Apply tool length offset", dialect))
        else:
            lines.append(_format_comment(f"MANUAL TOOL CHANGE: Insert {op.tool.name} and re-zero Z", dialect))
            lines.append("M0           " + _format_comment("Pause for manual tool change / Z-probe touch off", dialect))

        # Spindle start
        lines.append(f"S{op.spindle_rpm} M3    " + _format_comment(f"Start spindle clockwise at {op.spindle_rpm} RPM", dialect))
        lines.append("G4 P2.0      " + _format_comment("Dwell 2 seconds for spindle to reach full speed", dialect))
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

