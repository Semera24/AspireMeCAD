"""3D Relief CAM Toolpaths (Roughing & Finishing), Reopened Posted G-Code Simulator, & Two-Sided Mach3/Mach4 Handoff.

Extends existing 2.5D CAM (`toolpath.py`, `postprocessors.py`, `simulation.py`) with:
- 3D Relief Roughing (multi-Z-level raster clearing with finishing stock allowance)
- 3D Relief Finishing (ball-nose surface raster following the exact evaluated Z heightfield)
- Duplicate-machining detector (flags grooves already carved in relief if also assigned a 2D engraving pass)
- Reopened Posted G-Code Simulator (parses written .tap files line-by-line, flags travel violations,
  rapid-through-stock moves, and fixture conflicts with exact G-code line numbers)
- Two-Sided Mach3 / Mach4 Numbered G-Code Handoff Package (separate files per cutter & setup + one-page PDF)
"""
from __future__ import annotations

import datetime
import json
import math
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from cnc_vector_studio.cam.postprocessors import POSTPROCESSORS, generate_dialect_gcode
from cnc_vector_studio.cam.toolpath import (
    CAMJob,
    MachiningOperation,
    OperationToolpath,
    ToolpathMove,
    generate_cam_job,
)
from cnc_vector_studio.domain.models import MachineProfile, ToolDefinition, VectorDocument
from cnc_vector_studio.relief.engine import ReliefEvaluationResult, render_relief_view_png

POST_VERSIONS: dict[str, str] = {
    "mach3": "Mach3 Mill/Router Post v1.4 (Manual Tool-Change Safe, .tap)",
    "mach4": "Mach4 Mill/Router Post v1.4 (G21/G90/M6 Standard, .tap)",
    "grbl": "GRBL v1.1 Universal Post v1.2 (.nc)",
}


def _mirror_grid_for_back(arr: np.ndarray, flip_axis: str) -> np.ndarray:
    """Mirror a 2D heightfield/mask array to match the physically flipped Setup 2 (BACK) blank."""
    if str(flip_axis).lower().strip() == "y_center":
        return np.ascontiguousarray(arr[::-1, :])
    return np.ascontiguousarray(arr[:, ::-1])


def _mirror_operation_toolpath(
    top: OperationToolpath,
    flip_axis: str,
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
) -> OperationToolpath:
    """Mirror every XY move in an OperationToolpath across the active flip centerline for Setup 2 (BACK)."""
    from dataclasses import replace as _dc_replace

    is_y = str(flip_axis).lower().strip() == "y_center"
    mirrored_moves: list[ToolpathMove] = []
    for mv in top.moves:
        nx = mv.x if is_y else (x_min + x_max - mv.x)
        ny = (y_min + y_max - mv.y) if is_y else mv.y
        mirrored_moves.append(_dc_replace(mv, x=round(float(nx), 4), y=round(float(ny), 4)))
    return _dc_replace(top, moves=mirrored_moves)


def _apply_ball_nose_gouge_compensation(
    z_surf_mm: np.ndarray,
    step_mm: float,
    tool_diameter_mm: float,
) -> np.ndarray:
    """Exact spherical ball-nose cutter contact-point height compensation (gouge avoidance).

    For a ball-nose cutter of radius R, at every XY sample the tool tip Z must satisfy:
        Z_tip(x, y) >= max_{d <= R} [ z_surf(x + dx, y + dy) - (R - sqrt(R^2 - d^2)) ]
    so the spherical flank of the cutter never gouges adjacent steep relief walls.
    """
    r_mm = max(0.05, float(tool_diameter_mm) * 0.5)
    rad_px = int(math.ceil(r_mm / max(1e-4, float(step_mm))))
    if rad_px <= 0:
        return z_surf_mm.astype(np.float32)
    h, w = z_surf_mm.shape
    z_pad = np.pad(z_surf_mm.astype(np.float32), rad_px, mode="edge")
    z_out = z_surf_mm.astype(np.float32).copy()
    for dy in range(-rad_px, rad_px + 1):
        for dx in range(-rad_px, rad_px + 1):
            d_mm = math.hypot(dx * step_mm, dy * step_mm)
            if d_mm > r_mm:
                continue
            ball_rise = r_mm - math.sqrt(max(0.0, r_mm * r_mm - d_mm * d_mm))
            shifted = z_pad[rad_px + dy : rad_px + dy + h, rad_px + dx : rad_px + dx + w] - ball_rise
            np.maximum(z_out, shifted, out=z_out)
    return z_out


def generate_registration_dowel_toolpath(
    eval_res: ReliefEvaluationResult,
    *,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
    dowel_diameter_mm: float = 6.0,
    dowel_depth_mm: float = 12.0,
    tool: ToolDefinition | None = None,
    safe_z_mm: float = 15.0,
    z_zero: str = "stock_top",
) -> tuple[OperationToolpath, list[dict[str, float]]]:
    """Generate actual asymmetric registration dowel-pin peck-drilling toolpaths outside the cross silhouette.

    Places 2 symmetric pins along the flip centerline + 1 offset asymmetric pin in the blank margin
    so the flipped blank can only seat in one exact orientation.
    """
    t = tool or ToolDefinition(
        tool_id="dowel_6mm",
        name=f"{dowel_diameter_mm:.1f}mm Flat Endmill / Dowel Drill",
        tool_type="flat_end_mill",
        diameter_mm=dowel_diameter_mm,
        cutting_length_mm=22.0,
        shank_diameter_mm=dowel_diameter_mm,
        overall_reach_mm=38.0,
        tool_number=1,
        intended_operation="drilling",
        default_feed_rate_mm_min=1200.0,
        default_plunge_rate_mm_min=350.0,
        default_spindle_rpm=16000,
    )
    flip_ax = str(eval_res.spec.flip_axis).lower().strip()
    margin = max(10.0, dowel_diameter_mm * 1.8)
    # 2 symmetric pins across flip axis + 1 asymmetric pin (prevents 180-deg flip mistake)
    if flip_ax == "y_center":
        pins = [
            {"id": "PIN_1_SYM_A", "x_mm": round(stock_w_mm * 0.25, 2), "y_mm": round(margin, 2)},
            {"id": "PIN_2_SYM_B", "x_mm": round(stock_w_mm * 0.25, 2), "y_mm": round(stock_h_mm - margin, 2)},
            {"id": "PIN_3_ASYM",  "x_mm": round(stock_w_mm * 0.78, 2), "y_mm": round(margin, 2)},
        ]
    else:
        pins = [
            {"id": "PIN_1_SYM_A", "x_mm": round(margin, 2), "y_mm": round(stock_h_mm * 0.25, 2)},
            {"id": "PIN_2_SYM_B", "x_mm": round(stock_w_mm - margin, 2), "y_mm": round(stock_h_mm * 0.25, 2)},
            {"id": "PIN_3_ASYM",  "x_mm": round(margin, 2), "y_mm": round(stock_h_mm * 0.78, 2)},
        ]

    safe_z_out = (stock_th_mm + safe_z_mm) if z_zero == "machine_bed" else safe_z_mm
    z_top = stock_th_mm if z_zero == "machine_bed" else 0.0
    depth = min(stock_th_mm - 2.0, max(4.0, float(dowel_depth_mm)))
    peck_step = 4.0
    pecks = [z_top - min(depth, (k + 1) * peck_step) for k in range(max(1, int(math.ceil(depth / peck_step))))]

    moves: list[ToolpathMove] = []
    for pin in pins:
        px, py = pin["x_mm"], pin["y_mm"]
        moves.append(ToolpathMove("G0", px, py, safe_z_out, comment=f"Rapid to registration dowel {pin['id']}"))
        for z_p in pecks:
            moves.append(ToolpathMove("G1", px, py, round(z_p, 3), feed_rate=t.default_plunge_rate_mm_min, comment=f"Peck drill {pin['id']}"))
            moves.append(ToolpathMove("G0", px, py, z_top + 2.0, comment="Chip clear retract"))
        moves.append(ToolpathMove("G0", px, py, safe_z_out, comment=f"Retract from {pin['id']}"))

    op = MachiningOperation(
        operation_id="op_reg_dowels",
        name=f"Registration Dowel Pins ({len(pins)}x Ø{dowel_diameter_mm:.1f}mm, {flip_ax})",
        operation_type="pocket_clearing",
        tool=t,
        target_depth_mm=round(depth, 2),
        stepdown_mm=peck_step,
        stepover_mm=dowel_diameter_mm,
        feed_cut_mm_min=float(t.default_feed_rate_mm_min),
        feed_plunge_mm_min=float(t.default_plunge_rate_mm_min),
        spindle_rpm=int(t.default_spindle_rpm),
        safe_z_mm=safe_z_out,
    )
    top = OperationToolpath(
        operation=op,
        moves=moves,
        total_cut_length_mm=round(len(pins) * depth, 1),
        total_rapid_length_mm=round(len(pins) * safe_z_mm * 2.0, 1),
        pass_count=len(pecks),
        estimated_time_minutes=round(max(0.5, len(pins) * 0.4), 2),
        warnings=[],
    )
    return top, pins


def generate_3d_relief_roughing_toolpath(
    eval_res: ReliefEvaluationResult,
    *,
    face: str = "front",
    tool: ToolDefinition | None = None,
    stepover_ratio: float = 0.50,
    stepdown_mm: float = 3.0,
    stock_allowance_mm: float = 0.6,
    safe_z_mm: float = 15.0,
    z_zero: str = "stock_top",
) -> OperationToolpath:
    """Generate multi-Z-level 3D roughing raster clearing over the relief surface (with exact Back flip mirroring)."""
    t = tool or ToolDefinition(
        tool_id="rough_6mm",
        name="6.0mm Flat Endmill (3D Roughing)",
        tool_type="flat_end_mill",
        diameter_mm=6.0,
        cutting_length_mm=22.0,
        shank_diameter_mm=6.0,
        overall_reach_mm=38.0,
        tool_number=1,
        intended_operation="roughing",
        default_feed_rate_mm_min=2200.0,
        default_plunge_rate_mm_min=650.0,
        default_spindle_rpm=18000,
    )
    flip_ax = str(eval_res.spec.flip_axis)
    stock_th = float(eval_res.spec.stock_thickness_mm)
    if face == "back":
        wood = _mirror_grid_for_back(eval_res.wood_mask, flip_ax)
        z_surf = _mirror_grid_for_back(stock_th - eval_res.z_back_mm, flip_ax)
    else:
        wood = eval_res.wood_mask
        z_surf = eval_res.z_front_mm
    # In Z-zero = stock_top convention, stock top = 0.0, deeper cuts are negative Z!
    z_rel_top = z_surf - stock_th  # <= 0.0 mm
    target_z = np.minimum(0.0, z_rel_top + float(stock_allowance_mm))
    if z_zero == "machine_bed":
        target_z = z_surf + float(stock_allowance_mm)
        z_start = stock_th
    else:
        z_start = 0.0

    min_z = float(np.min(target_z[wood])) if np.any(wood) else (z_start - 2.0)
    depth_span = max(0.5, z_start - min_z)
    n_levels = max(1, int(math.ceil(depth_span / max(0.5, float(stepdown_mm)))))
    z_levels = [z_start - (k + 1) * (depth_span / n_levels) for k in range(n_levels)]

    step_y = max(eval_res.step_mm, t.diameter_mm * max(0.2, min(0.8, stepover_ratio)))
    row_stride = max(1, int(round(step_y / eval_res.step_mm)))
    col_stride = max(1, int(round(max(1.0, t.diameter_mm * 0.35) / eval_res.step_mm)))

    moves: list[ToolpathMove] = []
    cut_dist = 0.0
    rapid_dist = 0.0
    safe_z_out = (stock_th + safe_z_mm) if z_zero == "machine_bed" else safe_z_mm
    ny, nx = wood.shape

    prev_z_lvl = z_start
    for z_lvl in z_levels:
        direction = 1
        for r in range(0, ny, row_stride):
            # Find runs where wood needs material removed below the previous Z level
            need = wood[r, :] & (target_z[r, :] < prev_z_lvl - 0.15)
            xs_idx = np.where(need)[0]
            if xs_idx.size < 2:
                continue
            cols = xs_idx[::col_stride]
            if cols[-1] != xs_idx[-1]:
                cols = np.append(cols, xs_idx[-1])
            if direction < 0:
                cols = cols[::-1]
            y_mm = float(eval_res.y_cad_1d[r])
            x_first = float(eval_res.x_cad_1d[cols[0]])
            moves.append(ToolpathMove("G0", x_first, y_mm, safe_z_out, comment="Rapid to roughing row"))
            moves.append(ToolpathMove("G1", x_first, y_mm, float(z_lvl), feed_rate=t.default_plunge_rate_mm_min, comment="Plunge to roughing level"))
            prev_x = x_first
            for c in cols[1:]:
                xc = float(eval_res.x_cad_1d[c])
                zc = max(float(z_lvl), float(target_z[r, c]))
                moves.append(ToolpathMove("G1", xc, y_mm, zc, feed_rate=t.default_feed_rate_mm_min))
                cut_dist += abs(xc - prev_x)
                prev_x = xc
            moves.append(ToolpathMove("G0", prev_x, y_mm, safe_z_out, comment="Retract"))
            rapid_dist += safe_z_mm * 2.0
            direction *= -1
        prev_z_lvl = z_lvl

    op = MachiningOperation(
        operation_id=f"op_3d_rough_{face}",
        name=f"3D Relief Roughing ({face.upper()})",
        operation_type="pocket_clearing",
        tool=t,
        target_depth_mm=round(depth_span, 2),
        stepdown_mm=float(stepdown_mm),
        stepover_mm=round(float(step_y), 2),
        feed_cut_mm_min=float(t.default_feed_rate_mm_min),
        feed_plunge_mm_min=float(t.default_plunge_rate_mm_min),
        spindle_rpm=int(t.default_spindle_rpm),
        layer_ids=("relief",),
    )
    est_min = (cut_dist / max(100.0, t.default_feed_rate_mm_min)) + (rapid_dist / 4500.0)
    return OperationToolpath(
        operation=op,
        moves=moves,
        total_cut_length_mm=round(cut_dist, 1),
        total_rapid_length_mm=round(rapid_dist, 1),
        pass_count=n_levels,
        estimated_time_minutes=round(est_min, 2),
        warnings=[],
    )


def generate_3d_relief_finishing_toolpath(
    eval_res: ReliefEvaluationResult,
    *,
    face: str = "front",
    tool: ToolDefinition | None = None,
    stepover_ratio: float = 0.12,
    safe_z_mm: float = 15.0,
    z_zero: str = "stock_top",
    apply_ball_nose_comp: bool = True,
) -> OperationToolpath:
    """Generate ball-nose / tapered ball-nose 3D relief finishing raster with exact Back flip mirroring and spherical gouge compensation."""
    t = tool or ToolDefinition(
        tool_id="finish_1_5mm_tbn",
        name="1.5mm Tapered Ball-Nose (3D Finishing)",
        tool_type="ball_nose",
        diameter_mm=1.5,
        cutting_length_mm=18.0,
        shank_diameter_mm=6.0,
        overall_reach_mm=36.0,
        tool_number=2,
        intended_operation="finishing",
        default_feed_rate_mm_min=2400.0,
        default_plunge_rate_mm_min=650.0,
        default_spindle_rpm=20000,
    )
    flip_ax = str(eval_res.spec.flip_axis)
    stock_th = float(eval_res.spec.stock_thickness_mm)
    if face == "back":
        wood = _mirror_grid_for_back(eval_res.wood_mask, flip_ax)
        z_surf = _mirror_grid_for_back(stock_th - eval_res.z_back_mm, flip_ax)
    else:
        wood = eval_res.wood_mask
        z_surf = eval_res.z_front_mm
    if apply_ball_nose_comp:
        z_surf = _apply_ball_nose_gouge_compensation(z_surf, float(eval_res.step_mm), float(t.diameter_mm))
    z_out = z_surf if z_zero == "machine_bed" else (z_surf - stock_th)
    safe_z_out = (stock_th + safe_z_mm) if z_zero == "machine_bed" else safe_z_mm

    step_y = max(eval_res.step_mm, t.diameter_mm * max(0.06, min(0.40, stepover_ratio)))
    row_stride = max(1, int(round(step_y / eval_res.step_mm)))
    col_stride = max(1, int(round(max(0.5, t.diameter_mm * 0.25) / eval_res.step_mm)))

    moves: list[ToolpathMove] = []
    cut_dist = 0.0
    rapid_dist = 0.0
    ny, nx = wood.shape
    direction = 1
    first_pt = True

    for r in range(0, ny, row_stride):
        xs_idx = np.where(wood[r, :])[0]
        if xs_idx.size < 2:
            continue
        cols = xs_idx[::col_stride]
        if cols[-1] != xs_idx[-1]:
            cols = np.append(cols, xs_idx[-1])
        if direction < 0:
            cols = cols[::-1]
        y_mm = float(eval_res.y_cad_1d[r])
        x0 = float(eval_res.x_cad_1d[cols[0]])
        z0 = float(z_out[r, cols[0]])
        if first_pt:
            moves.append(ToolpathMove("G0", x0, y_mm, safe_z_out, comment="Rapid to 3D finish start"))
            moves.append(ToolpathMove("G1", x0, y_mm, z0, feed_rate=t.default_plunge_rate_mm_min, comment="Plunge to surface"))
            first_pt = False
        else:
            moves.append(ToolpathMove("G0", x0, y_mm, safe_z_out))
            moves.append(ToolpathMove("G1", x0, y_mm, z0, feed_rate=t.default_plunge_rate_mm_min))
            rapid_dist += safe_z_mm * 2.0
        px, pz = x0, z0
        for c in cols[1:]:
            xc = float(eval_res.x_cad_1d[c])
            zc = float(z_out[r, c])
            moves.append(ToolpathMove("G1", xc, y_mm, zc, feed_rate=t.default_feed_rate_mm_min))
            cut_dist += math.hypot(xc - px, zc - pz)
            px, pz = xc, zc
        moves.append(ToolpathMove("G0", px, y_mm, safe_z_out))
        direction *= -1

    op = MachiningOperation(
        operation_id=f"op_3d_finish_{face}",
        name=f"3D Relief Finishing ({face.upper()})",
        operation_type="finishing_inside",
        tool=t,
        target_depth_mm=round(float(stock_th - np.min(z_surf[wood])) if np.any(wood) else 4.0, 2),
        stepdown_mm=4.0,
        stepover_mm=round(float(step_y), 2),
        feed_cut_mm_min=float(t.default_feed_rate_mm_min),
        feed_plunge_mm_min=float(t.default_plunge_rate_mm_min),
        spindle_rpm=int(t.default_spindle_rpm),
        layer_ids=("relief",),
    )
    est_min = (cut_dist / max(100.0, t.default_feed_rate_mm_min)) + (rapid_dist / 4500.0)
    return OperationToolpath(
        operation=op,
        moves=moves,
        total_cut_length_mm=round(cut_dist, 1),
        total_rapid_length_mm=round(rapid_dist, 1),
        pass_count=1,
        estimated_time_minutes=round(est_min, 2),
        warnings=[],
    )


def check_duplicate_groove_machining(doc: VectorDocument, include_2d_engrave_op: bool) -> list[dict[str, Any]]:
    """Flag grooves already carved into the 3D relief if a separate 2D engraving pass is also enabled."""
    warnings: list[dict[str, Any]] = []
    rm = getattr(doc, "relief_model", None) or {}
    has_carved_grooves = bool(rm.get("engraved_grooves")) or (
        bool(rm.get("carve_centerlines_in_stl", True))
        and any(getattr(p, "geometry_kind", "") == "centerline_engrave" for p in doc.paths)
    )
    if include_2d_engrave_op and has_carved_grooves:
        warnings.append({
            "code": "duplicate_groove_machining",
            "severity": "warning",
            "message": "Grooves are already carved in the 3D relief AND assigned a separate 2D engraving pass — disable one to avoid double-cutting.",
        })
    return warnings


# ---------------------------------------------------------------------------
# Reopened Posted G-Code Simulator (Line-by-Line Verification)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"([A-Za-z])\s*([-+]?\d*\.?\d+)")


_SUPPORTED_GCODES = {0, 1, 2, 3, 4, 17, 20, 21, 28, 40, 49, 53, 54, 80, 90, 94}
_BLOCKED_AMBIGUOUS_GCODES = {91: "G91 incremental mode is not supported for absolute stock backplot", 41: "G41 cutter comp left is ambiguous", 42: "G42 cutter comp right is ambiguous", 55: "G55 multi-WCS unsupported", 56: "G56 multi-WCS unsupported", 57: "G57 multi-WCS unsupported", 58: "G58 multi-WCS unsupported", 59: "G59 multi-WCS unsupported"}
_SUPPORTED_MCODES = {0, 1, 2, 3, 4, 5, 6, 30}


def simulate_posted_gcode_file(
    gcode_path: str | Path,
    *,
    travel_limits_mm: tuple[float, float, float] = (1200.0, 1200.0, 150.0),
    stock_size_mm: tuple[float, float, float] = (600.0, 950.0, 24.0),
    z_zero: str = "stock_top",
    fixtures: list[dict[str, Any]] | None = None,
    spindle_control: str = "gcode_rpm",
    tool_radius_mm: float = 3.0,
    holder_radius_mm: float = 14.0,
    flute_length_mm: float = 22.0,
    planned_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reopen a posted .tap/.nc G-code file from disk, strictly validate every command, and backplot every move."""
    p = Path(gcode_path)
    if not p.exists():
        raise FileNotFoundError(f"G-code file not found: {p}")

    lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    x = y = 0.0
    z = 20.0 if z_zero == "stock_top" else (stock_size_mm[2] + 20.0)
    modal_g = "G0"
    units = "unspecified"
    coord_mode = "unspecified"
    work_origin = "G54 (default)"
    plane = "G17"
    spindle_state = "OFF"
    feed = 1000.0
    spindle_rpm = 0
    active_tool = 1
    tools_used: list[int] = []
    rapid_dist = 0.0
    cut_dist = 0.0
    total_moves = 0
    rapid_moves = 0
    cut_moves = 0
    arc_moves = 0
    tool_changes = 0
    safe_z_seen: float | None = None
    detected_face = "unknown"
    detected_flip = "unknown"
    z_min, z_max = 1e9, -1e9
    x_min, x_max = 1e9, -1e9
    y_min, y_max = 1e9, -1e9
    findings: list[dict[str, Any]] = []
    stock_top_z = 0.0 if z_zero == "stock_top" else float(stock_size_mm[2])

    def _add_finding(line_no: int, severity: str, kind: str, xy: list[float], zv: float, raw: str, msg: str) -> None:
        if len(findings) < 50:
            findings.append({
                "line": line_no,
                "severity": severity,
                "kind": kind,
                "xy_mm": xy,
                "z_mm": round(zv, 2),
                "gcode": raw.strip(),
                "message": msg,
            })

    for line_no, raw_line in enumerate(lines, start=1):
        low_raw = raw_line.lower()
        if "face: back" in low_raw or "face=back" in low_raw or "(back)" in low_raw:
            detected_face = "back"
        elif "face: front" in low_raw or "face=front" in low_raw or "(front)" in low_raw:
            detected_face = "front"
        if "x_center" in low_raw or "left" in low_raw and "right" in low_raw:
            detected_flip = "x_center"
        elif "y_center" in low_raw or "top" in low_raw and "bottom" in low_raw:
            detected_flip = "y_center"

        s_line = raw_line.strip()
        if s_line.startswith("(") and s_line.endswith(")"):
            continue
        clean = re.sub(r"\([^)]*\)", "", s_line).split(";")[0].strip()
        if not clean or clean == "%":
            continue
        words = _WORD_RE.findall(clean)
        if not words:
            _add_finding(line_no, "error", "unsupported_gcode", [round(x, 2), round(y, 2)], z, raw_line,
                         f"Line {line_no}: Unrecognized/unparseable command '{clean}'.")
            continue

        nx, ny, nz = x, y, z
        moved = False
        has_ijr = False
        line_g_motion = None
        for letter, val_s in words:
            L = letter.upper()
            v = float(val_s)
            if L == "G":
                gi = int(round(v))
                if gi in _BLOCKED_AMBIGUOUS_GCODES:
                    _add_finding(line_no, "error", "unsupported_gcode", [round(x, 2), round(y, 2)], z, raw_line,
                                 f"Line {line_no}: {_BLOCKED_AMBIGUOUS_GCODES[gi]}.")
                elif gi not in _SUPPORTED_GCODES:
                    _add_finding(line_no, "error", "unsupported_gcode", [round(x, 2), round(y, 2)], z, raw_line,
                                 f"Line {line_no}: Unsupported G-code G{gi} — blocked rather than silently ignored.")
                if gi in (0, 1, 2, 3):
                    modal_g = f"G{gi}"
                    line_g_motion = gi
                elif gi == 21:
                    units = "mm (G21)"
                elif gi == 20:
                    units = "inch (G20)"
                    _add_finding(line_no, "error", "unit_mismatch", [round(x, 2), round(y, 2)], z, raw_line,
                                 f"Line {line_no}: G20 (inches) detected; CNC Vector Studio stock/machine checks require G21 (mm).")
                elif gi == 90:
                    coord_mode = "absolute (G90)"
                elif gi == 91:
                    coord_mode = "incremental (G91)"
                elif gi == 54:
                    work_origin = "G54"
                elif gi == 17:
                    plane = "G17"
            elif L == "M":
                mi = int(round(v))
                if mi not in _SUPPORTED_MCODES:
                    _add_finding(line_no, "error", "unsupported_gcode", [round(x, 2), round(y, 2)], z, raw_line,
                                 f"Line {line_no}: Unsupported M-code M{mi} — blocked rather than silently ignored.")
                if mi == 6:
                    tool_changes += 1
                elif mi in (3, 4):
                    spindle_state = f"ON (M{mi})"
                elif mi in (5, 2, 30):
                    spindle_state = f"OFF (M{mi})"
            elif L == "T":
                active_tool = int(round(v))
                if active_tool not in tools_used:
                    tools_used.append(active_tool)
            elif L == "F":
                feed = v
            elif L == "S":
                spindle_rpm = int(round(v))
            elif L == "X":
                nx = v; moved = True
            elif L == "Y":
                ny = v; moved = True
            elif L == "Z":
                nz = v; moved = True
            elif L in ("I", "J", "K", "R"):
                has_ijr = True
            elif L not in ("P", "N"):
                _add_finding(line_no, "error", "unsupported_gcode", [round(x, 2), round(y, 2)], z, raw_line,
                             f"Line {line_no}: Unsupported word '{L}{val_s}'.")

        if line_g_motion in (2, 3) and moved and not has_ijr:
            _add_finding(line_no, "error", "malformed_arc", [round(nx, 2), round(ny, 2)], nz, raw_line,
                         f"Line {line_no}: G{line_g_motion} arc move missing I/J/R center/radius.")

        if moved:
            total_moves += 1
            d = math.sqrt((nx - x) ** 2 + (ny - y) ** 2 + (nz - z) ** 2)
            if modal_g == "G0":
                rapid_moves += 1
                rapid_dist += d
                if nz >= stock_top_z:
                    safe_z_seen = nz if safe_z_seen is None else max(safe_z_seen, nz)
                if (abs(nx - x) > 0.1 or abs(ny - y) > 0.1) and min(z, nz) < stock_top_z - 0.05:
                    _add_finding(line_no, "error", "rapid_through_stock", [round(nx, 2), round(ny, 2)], min(z, nz), raw_line,
                                 f"Line {line_no}: G0 rapid move at Z={min(z, nz):.2f} mm below stock top ({stock_top_z:.1f} mm)!")
            else:
                cut_moves += 1
                if modal_g in ("G2", "G3"):
                    arc_moves += 1
                cut_dist += d
                if spindle_control == "gcode_rpm" and spindle_state.startswith("OFF") and nz < stock_top_z - 0.05:
                    _add_finding(line_no, "error", "spindle_off_cut", [round(nx, 2), round(ny, 2)], nz, raw_line,
                                 f"Line {line_no}: Cutting move ({modal_g}) while spindle is OFF ({spindle_state})!")

            if nx < -5.0 or nx > travel_limits_mm[0] + 5.0 or ny < -5.0 or ny > travel_limits_mm[1] + 5.0:
                _add_finding(line_no, "error", "travel_limit_violation", [round(nx, 2), round(ny, 2)], nz, raw_line,
                             f"Line {line_no}: ({nx:.1f}, {ny:.1f}) mm exceeds machine travel ({travel_limits_mm[0]:.0f}x{travel_limits_mm[1]:.0f} mm).")

            # Spatial fixture / clamp clearance check along entire segment (endpoints + interpolated steps <= 5 mm)
            if fixtures:
                seg_xy = math.hypot(nx - x, ny - y)
                n_steps = max(1, int(math.ceil(seg_xy / 5.0)))
                for fx in fixtures:
                    fx0, fx1 = float(fx.get("x0_mm", 0)), float(fx.get("x1_mm", 0))
                    fy0, fy1 = float(fx.get("y0_mm", 0)), float(fx.get("y1_mm", 0))
                    fz_top = float(fx.get("top_z_mm", stock_top_z + 10.0))
                    fshape = str(fx.get("shape", "rect"))
                    for si in range(n_steps + 1):
                        t_s = si / float(n_steps)
                        sx = x + (nx - x) * t_s
                        sy = y + (ny - y) * t_s
                        sz = z + (nz - z) * t_s
                        eff_r = tool_radius_mm if (fz_top - sz) <= flute_length_mm else holder_radius_mm
                        if fshape == "circle":
                            cx_f = 0.5 * (fx0 + fx1)
                            cy_f = 0.5 * (fy0 + fy1)
                            rad_f = 0.5 * max(fx1 - fx0, fy1 - fy0)
                            hit_xy = math.hypot(sx - cx_f, sy - cy_f) <= (rad_f + eff_r)
                        else:
                            hit_xy = (fx0 - eff_r) <= sx <= (fx1 + eff_r) and (fy0 - eff_r) <= sy <= (fy1 + eff_r)
                        if hit_xy and sz <= fz_top:
                            clr = sz - fz_top
                            _add_finding(line_no, "error", "fixture_collision", [round(sx, 2), round(sy, 2)], sz, raw_line,
                                         f"Line {line_no}: Tool/holder (R={eff_r:.1f} mm) enters {fx.get('kind', 'fixture')} '{fx.get('name', 'Clamp')}' at ({sx:.1f}, {sy:.1f}, Z={sz:.2f} mm, clearance {clr:+.2f} mm).")
                            break

            x, y, z = nx, ny, nz
            x_min, x_max = min(x_min, x), max(x_max, x)
            y_min, y_max = min(y_min, y), max(y_max, y)
            z_min, z_max = min(z_min, z), max(z_max, z)

    if units == "unspecified":
        _add_finding(1, "error", "ambiguous_units", [0.0, 0.0], 0.0, "", "No G21 (mm) or G20 (inch) unit command found in file.")
    if coord_mode == "unspecified":
        _add_finding(1, "error", "ambiguous_coord_mode", [0.0, 0.0], 0.0, "", "No G90 (absolute) or G91 (incremental) positioning mode found in file.")
    is_no_cut = (cut_moves == 0)
    if is_no_cut:
        _add_finding(1, "error", "no_cut_placeholder", [0.0, 0.0], z, "",
                     f"NO CUT MOVES: {p.name} has 0 cutting moves (empty placeholder — cannot be treated as a validated cutting program).")

    est_min = (cut_dist / max(100.0, feed)) + (rapid_dist / 4500.0)
    comparison: dict[str, Any] = {}
    if planned_summary:
        p_face = str(planned_summary.get("face", ""))
        comparison = {
            "face_match": (detected_face == "unknown" or not p_face or detected_face == p_face),
            "planned_face": p_face,
            "parsed_face": detected_face,
            "within_stock_x": (x_min >= -10.0 and x_max <= float(stock_size_mm[0]) + 10.0) if total_moves else True,
            "within_stock_y": (y_min >= -10.0 and y_max <= float(stock_size_mm[1]) + 10.0) if total_moves else True,
        }

    err_cnt = sum(1 for f in findings if f.get("severity") == "error")
    return {
        "file": str(p),
        "filename": p.name,
        "lines_parsed": len(lines),
        "units": units,
        "coord_mode": coord_mode,
        "work_origin": work_origin,
        "plane": plane,
        "spindle_state": spindle_state,
        "spindle_rpm": spindle_rpm,
        "tools_used": tools_used or [active_tool],
        "safe_z_mm": round(safe_z_seen, 2) if safe_z_seen is not None else None,
        "detected_face": detected_face,
        "detected_flip": detected_flip,
        "total_moves": total_moves,
        "rapid_moves": rapid_moves,
        "cut_moves": cut_moves,
        "is_no_cut_placeholder": is_no_cut,
        "arc_moves": arc_moves,
        "tool_changes": tool_changes,
        "rapid_distance_mm": round(rapid_dist, 1),
        "cut_distance_mm": round(cut_dist, 1),
        "estimated_time_minutes": round(est_min, 2),
        "estimated_time_label": f"~{est_min:.1f} min (Estimate only — not machine-calibrated)",
        "bounds_x_mm": [round(x_min, 2), round(x_max, 2)] if total_moves else [0.0, 0.0],
        "bounds_y_mm": [round(y_min, 2), round(y_max, 2)] if total_moves else [0.0, 0.0],
        "bounds_z_mm": [round(z_min, 2), round(z_max, 2)] if total_moves else [0.0, 0.0],
        "final_position_mm": [round(x, 2), round(y, 2), round(z, 2)],
        "comparison": comparison,
        "finding_count": len(findings),
        "error_count": err_cnt,
        "findings": findings,
        "passed": err_cnt == 0,
        "summary": (
            f"Backplot PASS ({p.name}): {total_moves:,} moves ({rapid_moves} rapid, {cut_moves} cut, {arc_moves} arc), "
            f"{units}, {coord_mode}, {work_origin}, Z=[{z_min:.2f}..{z_max:.2f}] mm"
            if err_cnt == 0
            else f"Backplot BLOCKED ({p.name}): {err_cnt} blocking error(s)!"
        ),
    }


def export_mach_gcode_handoff(
    doc: VectorDocument,
    eval_res: ReliefEvaluationResult,
    *,
    post_dialect: str = "mach3",
    designation: str = "TEST",
    z_zero: str = "stock_top",
    travel_limits_mm: tuple[float, float, float] = (1200.0, 1200.0, 150.0),
    fixtures: list[dict[str, Any]] | None = None,
    dest_dir: str | Path,
) -> dict[str, Any]:
    """Generate numbered Mach3/Mach4 G-code files per cutter & setup, reopen & simulate each, and write a one-page PDF."""
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dialect_key = "mach4" if str(post_dialect).lower() == "mach4" else "mach3"
    dialect = POSTPROCESSORS[dialect_key]
    post_ver = POST_VERSIONS[dialect_key]
    des = "FINAL" if str(designation).upper() == "FINAL" else "TEST"

    stock_w = float(doc.stock_width_mm or doc.physical_width_mm)
    stock_h = float(doc.stock_height_mm or doc.physical_height_mm)
    stock_th = float(eval_res.spec.stock_thickness_mm)

    # 1. Build 2.5D profile/opening/tab operations from existing CAM engine
    mp_prof = MachineProfile(
        controller_type=dialect_key.upper(),
        postprocessor=post_ver,
        travel_x_mm=float(travel_limits_mm[0]),
        travel_y_mm=float(travel_limits_mm[1]),
        travel_z_mm=float(travel_limits_mm[2]),
        stock_thickness_mm=stock_th,
        stock_width_mm=stock_w,
        stock_length_mm=stock_h,
        z_zero_reference="spoilboard" if z_zero == "machine_bed" else "stock_top",
        safe_z_clearance_mm=15.0,
        work_zero_location=f"Lower-Left XY, Z-Zero={z_zero}",
    )
    cam_25d = generate_cam_job(doc, machine_profile=mp_prof)

    # Clean any previous .tap/.nc files in out_dir so file numbering is strictly single-source-of-truth
    for old_f in list(out_dir.glob("*.tap")) + list(out_dir.glob("*.nc")):
        try:
            old_f.unlink()
        except Exception:
            pass

    # 2. Build unified single-source-of-truth operation order across Setup 1 (FRONT) and Setup 2 (BACK)
    #    - Setup 1 (FRONT): Full rectangular timber blank stays intact & rigid (no outer release cut yet!).
    #    - Flip onto asymmetric registration dowel pins / corner stop along flip_axis.
    #    - Setup 2 (BACK): Back 3D roughing (if depth > 1.5 mm) -> Back 3D finishing -> FINAL outer perimeter release cut with tabs LAST.
    has_back = any(c.visible and c.face == "back" and c.role != "reference" for c in eval_res.spec.components)
    back_depth_mm = float(np.max(eval_res.z_back_mm[eval_res.wood_mask])) if (has_back and np.any(eval_res.wood_mask)) else 0.0
    needs_back_roughing = bool(has_back and back_depth_mm > 1.5)

    front_engrave_ops: list[OperationToolpath] = []
    front_inside_ops: list[OperationToolpath] = []
    final_release_ops: list[OperationToolpath] = []
    for top in cam_25d.operations:
        otype = str(top.operation.operation_type).lower()
        oname = str(top.operation.name).lower()
        if otype in ("profile_outside", "perimeter", "cutout") or "outer" in oname or "perimeter" in oname:
            final_release_ops.append(top)
        elif "engrave" in otype or "v-engrave" in oname:
            front_engrave_ops.append(top)
        else:
            front_inside_ops.append(top)

    op_list: list[tuple[str, str, str, OperationToolpath]] = []
    seq = 1

    # --- SETUP 1: REGISTRATION DOWEL PINS (Asymmetric 3-pin layout outside part silhouette) ---
    dowel_pins: list[dict[str, float]] = []
    if has_back:
        dowel_top, dowel_pins = generate_registration_dowel_toolpath(
            eval_res,
            stock_w_mm=stock_w,
            stock_h_mm=stock_h,
            stock_th_mm=stock_th,
            dowel_diameter_mm=6.0,
            dowel_depth_mm=12.0,
            z_zero=z_zero,
        )
        op_list.append((
            "Setup 1 (FRONT — Registration)",
            f"{seq:02d}_SETUP1_Registration_Dowel_Holes_T1_6mm",
            f"Drills {len(dowel_pins)} asymmetric flip registration holes in blank margin + spoilboard",
            dowel_top,
        ))
        seq += 1

    # --- SETUP 1: FRONT FACE (Full rectangular blank intact) ---
    rough_f = generate_3d_relief_roughing_toolpath(eval_res, face="front", z_zero=z_zero)
    op_list.append((
        "Setup 1 (FRONT)",
        f"{seq:02d}_SETUP1_FRONT_3D_Roughing_T1_6mm_Endmill",
        "Flat uncarved front face -> leaves +0.6 mm finishing allowance",
        rough_f,
    ))
    seq += 1

    finish_f = generate_3d_relief_finishing_toolpath(eval_res, face="front", z_zero=z_zero)
    op_list.append((
        "Setup 1 (FRONT)",
        f"{seq:02d}_SETUP1_FRONT_3D_Finishing_T2_TaperedBallNose",
        "Ball-nose gouge-compensated finishing over +0.6 mm roughing stock",
        finish_f,
    ))
    seq += 1

    for top in front_engrave_ops:
        tag = top.operation.name.replace(" ", "_").replace("/", "_")[:26]
        op_list.append((
            "Setup 1 (FRONT)",
            f"{seq:02d}_SETUP1_FRONT_{tag}",
            "Shallow V-engrave on finished front surface",
            top,
        ))
        seq += 1

    for top in front_inside_ops:
        tag = top.operation.name.replace(" ", "_").replace("/", "_")[:26]
        op_list.append((
            "Setup 1 (FRONT)",
            f"{seq:02d}_SETUP1_FRONT_{tag}",
            "Through-cuts internal openings while outer blank stays 100% rigid",
            top,
        ))
        seq += 1

    # --- SETUP 2: BACK FACE (Flipped along flip_axis onto registration dowels / corner stop) ---
    if has_back:
        if needs_back_roughing:
            rough_b = generate_3d_relief_roughing_toolpath(eval_res, face="back", z_zero=z_zero)
            op_list.append((
                "Setup 2 (BACK — Flipped)",
                f"{seq:02d}_SETUP2_BACK_3D_Roughing_T1_6mm_Endmill",
                f"Mirrored ({eval_res.spec.flip_axis}) roughing on flipped back face ({back_depth_mm:.1f} mm deep)",
                rough_b,
            ))
            seq += 1
        finish_b = generate_3d_relief_finishing_toolpath(eval_res, face="back", z_zero=z_zero)
        back_stock_note = (
            f"Mirrored ({eval_res.spec.flip_axis}) ball-nose gouge-compensated finish over +0.6 mm stock"
            if needs_back_roughing
            else f"Mirrored ({eval_res.spec.flip_axis}) direct finish into shallow ({back_depth_mm:.1f} mm) back face"
        )
        op_list.append((
            "Setup 2 (BACK — Flipped)",
            f"{seq:02d}_SETUP2_BACK_3D_Finishing_T2_TaperedBallNose",
            back_stock_note,
            finish_b,
        ))
        seq += 1

    # --- EXPLICIT FINAL RELEASE CUT LAST (Mirrored to match Setup 2 if two-sided!) ---
    release_setup = "Setup 2 (BACK — FINAL RELEASE LAST)" if has_back else "Setup 1 (FRONT — FINAL RELEASE LAST)"
    x_min_c, x_max_c = float(eval_res.x_cad_1d[0]), float(eval_res.x_cad_1d[-1])
    y_min_c, y_max_c = float(eval_res.y_cad_1d[0]), float(eval_res.y_cad_1d[-1])
    for top in final_release_ops:
        rel_top = (
            _mirror_operation_toolpath(top, str(eval_res.spec.flip_axis), x_min_c, x_max_c, y_min_c, y_max_c)
            if has_back
            else top
        )
        op_list.append((
            release_setup,
            f"{seq:02d}_{'SETUP2_BACK' if has_back else 'SETUP1_FRONT'}_FINAL_Outer_Release_Cut_With_Tabs",
            "FINAL release cut with hold-down tabs (mirrored for Setup 2) AFTER all reliefs & openings are done",
            rel_top,
        ))
        seq += 1

    workholding_plan = {
        "two_sided": has_back,
        "flip_axis": str(eval_res.spec.flip_axis),
        "workholding_through_flip": (
            "Full rectangular timber blank stays UNCUT around perimeter during Setup 1 (FRONT) and through the flip. "
            "Hold outside perimeter with 4 perimeter clamps (outside cut zone) + 2 asymmetric dowel pins / L-corner stop. "
            "After Setup 1 openings, flip blank along flip_axis onto dowels/stop, re-clamp perimeter, re-verify G54 XY & Z-zero, "
            "machine Setup 2 (BACK), and run the outer perimeter release cut with hold-down tabs LAST."
            if has_back
            else "Single-sided blank held with perimeter clamps; outer release cut with hold-down tabs runs LAST."
        ),
        "back_roughing_included": needs_back_roughing,
        "back_relief_depth_mm": round(back_depth_mm, 2),
        "back_finishing_starting_stock": (
            "Assumes +0.6 mm uniform stock allowance remaining after Setup 2 Back 3D Roughing (T1 6.0mm flat endmill)."
            if needs_back_roughing
            else (
                "Direct finishing into flat uncarved back face (back relief <= 1.5 mm)."
                if has_back
                else "Single-sided job (no back machining)."
            )
        ),
        "unconfirmed_operator_settings": [
            "Confirm actual router X/Y/Z travel limits & soft limits in Mach3/Mach4 before running.",
            "Confirm physical clamp positions clear the outer perimeter and toolpaths.",
            "Confirm cutter stickout/reach (>= 26 mm for 24 mm timber blank) and spindle RPM/feed rates for local timber species.",
            f"Confirm Z-zero convention ({z_zero}) and asymmetric flip dowel/stop registration on spoilboard.",
        ],
    }

    # 3. Post each numbered file separately (manual tool-change safe!) and REOPEN + SIMULATE every posted file
    posted_files: list[dict[str, Any]] = []
    all_sim_passed = True
    stem = (doc.project_name or "CNC_Project").replace(" ", "_")
    rev = getattr(doc, "revision_label", "rev1") or "rev1"

    for order_idx, (setup_lbl, base_name, stock_note, top) in enumerate(op_list, start=1):
        single_job = CAMJob(
            job_name=f"{stem}_{rev}_{des}_{base_name}",
            machine_profile=mp_prof,
            stock_dimensions_mm=(stock_w, stock_h, stock_th),
            operations=[top],
            total_machining_time_minutes=top.estimated_time_minutes,
            bounding_box_mm={"min_x": 0.0, "min_y": 0.0, "max_x": stock_w, "max_y": stock_h},
            is_verified_for_production=(des == "FINAL"),
        )
        gcode_txt = generate_dialect_gcode(single_job, dialect_id=dialect_key)
        fpath = out_dir / f"{stem}_{rev}_{des}_{base_name}{dialect.extension}"
        fpath.write_text(gcode_txt, encoding="utf-8")
        sim = simulate_posted_gcode_file(
            fpath,
            travel_limits_mm=travel_limits_mm,
            stock_size_mm=(stock_w, stock_h, stock_th),
            z_zero=z_zero,
            fixtures=fixtures,
        )
        if not sim["passed"]:
            all_sim_passed = False
        posted_files.append({
            "order": order_idx,
            "setup": setup_lbl,
            "filename": fpath.name,
            "path": str(fpath),
            "tool": top.operation.tool.name,
            "stock_assumption": stock_note,
            "moves": sim["total_moves"],
            "time_min": sim["estimated_time_minutes"],
            "sim_passed": sim["passed"],
            "sim_findings": sim["finding_count"],
            "sim_summary": sim["summary"],
        })

    dup_warnings = check_duplicate_groove_machining(doc, include_2d_engrave_op=bool(front_engrave_ops))

    # 4. Generate One-Page G-Code Operator Setup Sheet PDF (strictly from posted_files!)
    pdf_path = out_dir / f"{stem}_{rev}_{des}_{dialect_key.upper()}_Machining_Sheet.pdf"
    W, H = 1240, 1754
    page = np.full((H, W, 3), 255, dtype=np.uint8)
    hdr_col = (24, 110, 60) if des == "FINAL" else (18, 120, 215)
    cv2.rectangle(page, (0, 0), (W, 112), (24, 32, 44), -1)
    cv2.rectangle(page, (W - 250, 18), (W - 36, 94), hdr_col, -1)
    cv2.putText(page, f"CNC MACHINING HANDOFF ({dialect_key.upper()})", (36, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.92, (248, 250, 252), 2, cv2.LINE_AA)
    cv2.putText(page, f"Project: {stem} ({rev})  |  Post: {post_ver}", (36, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (186, 210, 235), 1, cv2.LINE_AA)
    cv2.putText(page, f"STATUS: {des}", (W - 228, 66), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (255, 255, 255), 2, cv2.LINE_AA)

    y = 144
    info_lines = [
        f"Stock: {stock_w:.1f} x {stock_h:.1f} x {stock_th:.1f} mm  |  Finished Part: {eval_res.part_width_mm:.1f} x {eval_res.part_height_mm:.1f} mm  |  Units: mm",
        f"Work Origin (G54): Lower-Left XY, Z-Zero = {z_zero}  |  Flip Axis: {eval_res.spec.flip_axis}  |  Registration: Asymmetric Dowels / Corner Stop",
        f"Workholding: Full blank stays UNCUT around perimeter through Setup 1 & flip; FINAL outer release cut with tabs runs LAST.",
        f"Back Stock Plan: {workholding_plan['back_finishing_starting_stock']}",
        f"Travel Limits (UNCONFIRMED): {travel_limits_mm[0]:.0f}x{travel_limits_mm[1]:.0f}x{travel_limits_mm[2]:.0f} mm  |  Reopened G-Code Sim: {'ALL PASS' if all_sim_passed else 'WARNINGS'}  |  Mach Load & Dry Run: PENDING",
    ]
    for ln in info_lines:
        cv2.putText(page, ln[:124], (36, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (20, 30, 46), 1, cv2.LINE_AA)
        y += 28

    # Front / Back thumbnails
    f_b = render_relief_view_png(eval_res, view_mode="front", width=520, height=560)
    b_b = render_relief_view_png(eval_res, view_mode="back", width=520, height=560)
    for png_b, bx, lbl in ((f_b, 36, "SETUP 1: FRONT (NO OUTER RELEASE)"), (b_b, 640, f"SETUP 2: BACK ({eval_res.spec.flip_axis}) + FINAL RELEASE")):
        cv2.rectangle(page, (bx, y + 8), (bx + 560, y + 490), (24, 30, 38), -1)
        arr = cv2.imdecode(np.frombuffer(png_b, np.uint8), cv2.IMREAD_COLOR)
        if arr is not None:
            sc = min(544 / max(1, arr.shape[1]), 440 / max(1, arr.shape[0]))
            rs = cv2.resize(arr, (int(arr.shape[1] * sc), int(arr.shape[0] * sc)), interpolation=cv2.INTER_AREA)
            page[y + 42 : y + 42 + rs.shape[0], bx + (560 - rs.shape[1]) // 2 : bx + (560 - rs.shape[1]) // 2 + rs.shape[1]] = rs
        cv2.putText(page, lbl, (bx + 14, y + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (240, 245, 250), 1, cv2.LINE_AA)

    y += 522
    cv2.putText(page, "EXACT FILE EXECUTION ORDER & REOPENED G-CODE SIMULATION CHECKS (SINGLE SOURCE OF TRUTH)", (36, y), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (15, 23, 42), 2, cv2.LINE_AA)
    y += 30
    for pf in posted_files[:12]:
        st = "PASS" if pf["sim_passed"] else f"CHECK({pf['sim_findings']})"
        col = (24, 130, 60) if pf["sim_passed"] else (20, 40, 210)
        cv2.putText(page, f"{pf['order']}. {pf['filename']}"[:62], (36, y), cv2.FONT_HERSHEY_SIMPLEX, 0.41, (20, 30, 46), 1, cv2.LINE_AA)
        cv2.putText(page, f"{pf['tool']}"[:26], (650, y), cv2.FONT_HERSHEY_SIMPLEX, 0.41, (51, 65, 85), 1, cv2.LINE_AA)
        cv2.putText(page, f"{pf['moves']:,} mv | {pf['time_min']:.1f}m | {st}", (940, y), cv2.FONT_HERSHEY_SIMPLEX, 0.41, col, 2, cv2.LINE_AA)
        y += 26

    y += 14
    cv2.putText(page, "OPERATOR SIGN-OFF REQUIRED (UNCONFIRMED ROUTER SETTINGS):", (36, y), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (180, 30, 30), 2, cv2.LINE_AA)
    y += 24
    for item in workholding_plan["unconfirmed_operator_settings"]:
        cv2.putText(page, f"[ ] {item}"[:122], (36, y), cv2.FONT_HERSHEY_SIMPLEX, 0.41, (51, 65, 85), 1, cv2.LINE_AA)
        y += 22

    Image.fromarray(cv2.cvtColor(page, cv2.COLOR_BGR2RGB)).save(pdf_path, "PDF", resolution=150.0)

    rep = {
        "success": True,
        "post_dialect": dialect_key,
        "post_version": post_ver,
        "designation": des,
        "handoff_dir": str(out_dir),
        "pdf_path": str(pdf_path),
        "files": posted_files,
        "workholding_and_stock_plan": workholding_plan,
        "duplicate_groove_warnings": dup_warnings,
        "validation_status": {
            "toolpaths_calculated": True,
            "posted_files_simulated": all_sim_passed,
            "loaded_in_mach3_mach4": "Pending operator check on router PC",
            "operator_dry_run_on_router": "Pending physical dry run on router",
        },
        "summary": f"Mach {dialect_key.upper()} Handoff [{des}]: {len(posted_files)} numbered {dialect.extension} file(s) + PDF ({'ALL SIM PASS' if all_sim_passed else 'CHECK FINDINGS'}).",
    }
    (out_dir / f"{stem}_{rev}_{des}_gcode_report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return rep
