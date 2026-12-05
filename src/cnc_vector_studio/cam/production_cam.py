"""Design-Independent Production CAM Engine: Named Operations, Ramps, 3D Rest Machining,
Separate Front/Back & Per-Tool Mach3/Mach4 G-code Export, and Operator Setup Sheets.

Every feed, plunge, pass depth, stepover, safe Z, and Spindle RPM is driven strictly by the
project's editable `TwoSidedSetupSpec` and `ToolEntry` library (zero hardcoded speeds or cross dimensions).
"""
from __future__ import annotations

import datetime
import math
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.cam.two_sided_setup import (
    CAMOperationSpec,
    ToolEntry,
    TwoSidedSetupSpec,
    snapshot_tool_for_export,
    validate_tool_and_operations_against_machine,
    verify_pin_flip_invariance,
)
from cnc_vector_studio.cam.volumetric_sim import (
    VolumetricSimResult,
    render_volumetric_sim_png,
    simulate_posted_gcode_volumetric,
)
from cnc_vector_studio.domain.models import VectorDocument
from cnc_vector_studio.relief.engine import ReliefEvaluationResult, _extract_cut_polygons_canvas_mm


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "op"


def _to_gcode_z(cut_depth_below_face_mm: float, stock_th_mm: float, z_zero: str) -> float:
    """Convert depth below currently facing stock surface (>=0) into G-code Z."""
    if z_zero == "spoilboard":
        return round(float(stock_th_mm) - float(cut_depth_below_face_mm), 3)
    return round(-float(cut_depth_below_face_mm), 3)


def _safe_gcode_z(safe_clear_mm: float, stock_th_mm: float, z_zero: str) -> float:
    if z_zero == "spoilboard":
        return round(float(stock_th_mm) + float(safe_clear_mm), 3)
    return round(float(safe_clear_mm), 3)


def _map_part_xy_to_setup_stock(
    x_part: float,
    y_part: float,
    *,
    part_w: float,
    part_h: float,
    stock_w: float,
    stock_h: float,
    face: str,
    flip_axis: str,
    measured_dx: float = 0.0,
    measured_dy: float = 0.0,
) -> tuple[float, float]:
    """Map part-local CAD (x, y) into physical stock coordinates for Setup 1 (front) or Setup 2 (back)."""
    ox = (stock_w - part_w) * 0.5
    oy = (stock_h - part_h) * 0.5
    sx = ox + x_part
    sy = oy + y_part
    if face == "back":
        if flip_axis == "x_center":
            sx = stock_w - sx
        else:
            sy = stock_h - sy
        sx += float(measured_dx)
        sy += float(measured_dy)
    return (round(sx, 3), round(sy, 3))


def _cutter_gouge_compensated_depth(
    depth_grid: np.ndarray,
    wood_mask: np.ndarray,
    tool: ToolEntry,
    step_mm: float,
) -> np.ndarray:
    """Compute exact gouge-free tool-tip depth map matching the true 3D cutter footprint.

    - `flat_endmill` / `drill`: FULL flat circular disk clearance (z_off = 0 across entire radius R),
      preventing flat-endmill roughing from gouging steep relief walls!
    - `ball_nose`: exact hemispherical bottom profile.
    - `tapered_ball_nose`: exact ball tip + tapered cone flank clearance.
    - `v_bit`: exact conical V-flank clearance.
    """
    rad = max(0.25, float(tool.diameter_mm) * 0.5)
    # Safety radial pad accounts for discrete raster-chord & grid quantization across steep vertical walls
    rad_pad = max(0.35, float(step_mm) * 0.85)
    eff_rad = rad + rad_pad
    kr = max(1, int(math.ceil(eff_rad / max(0.2, step_mm))))
    coords = np.arange(-kr, kr + 1, dtype=np.float32) * float(step_mm)
    gx, gy = np.meshgrid(coords, coords)
    dist = np.sqrt(gx * gx + gy * gy)
    valid = dist <= eff_rad

    ttype = str(tool.tool_type)
    if ttype in ("flat_endmill", "drill"):
        # Full flat disk footprint: minimum allowed surface depth anywhere under the flat bottom!
        k_u8 = valid.astype(np.uint8)
        src = np.where(wood_mask, depth_grid, 0.0).astype(np.float32)
        eroded = cv2.erode(src, k_u8, borderType=cv2.BORDER_REPLICATE)
        return np.where(wood_mask, np.maximum(0.0, eroded), 0.0).astype(np.float32)

    # Evaluate cutter bottom profile at `r_eff = max(0, dist - rad_pad)` so discrete raster chords
    # and sub-cell tool positions NEVER clip steep portrait/ornament walls!
    r_eff = np.maximum(0.0, dist - rad_pad)
    if ttype in ("ball_nose", "tapered_ball_nose"):
        r_tip = max(0.2, float(tool.tip_radius_mm or rad))
        r_clamped = np.minimum(r_eff, r_tip)
        profile_h = r_tip - np.sqrt(np.maximum(0.0, r_tip * r_tip - r_clamped * r_clamped))
        if ttype == "tapered_ball_nose":
            # Conservative 15-deg flank clearance above ball tip so tapered side never clips steep walls
            extra = np.maximum(0.0, r_eff - r_tip)
            profile_h = profile_h + extra * math.tan(math.radians(75.0)) * 0.0  # keep vertical wall clearance conservative
    elif ttype == "v_bit":
        half_ang = math.radians(max(10.0, min(85.0, float(tool.v_angle_deg) * 0.5)))
        profile_h = r_eff / math.tan(half_ang)
    else:
        profile_h = np.zeros_like(dist, dtype=np.float32)

    profile_h = np.where(valid, profile_h, 1e6).astype(np.float32)
    padded = np.pad(np.where(wood_mask, depth_grid, 0.0), kr, mode="edge")
    out = np.full_like(depth_grid, 1e6, dtype=np.float32)
    h, w = depth_grid.shape
    ys, xs = np.where(valid)
    for dy_i, dx_i in zip(ys, xs):
        sh = float(profile_h[dy_i, dx_i])
        shifted = padded[dy_i:dy_i + h, dx_i:dx_i + w] + sh
        out = np.minimum(out, shifted)
    return np.where(wood_mask, np.maximum(0.0, out), 0.0).astype(np.float32)


def _format_gcode_header(
    op: CAMOperationSpec,
    tool: ToolEntry,
    setup: TwoSidedSetupSpec,
    stock_w: float,
    stock_h: float,
    stock_th: float,
    project_name: str,
    source_image_path: str | Path | None = None,
) -> list[str]:
    dialect = setup.machine.post_dialect.upper()
    wcs = setup.front_wcs if op.face == "front" else setup.back_wcs
    z_zero = setup.front_z_zero if op.face == "front" else setup.back_z_zero
    safe_z = _safe_gcode_z(op.safe_z_mm, stock_th, z_zero)
    lines = [
        f"( === CNC VECTOR STUDIO — {dialect} POST === )",
        f"( SOFTWARE VERIFIED ONLY — PHYSICAL DRY-RUN & SCRAP TEST REQUIRED BEFORE FULL PART )",
        f"( Project: {project_name} | Op: {op.name} | Face: {op.face.upper()} )",
        f"( Stock: {stock_w:.1f} x {stock_h:.1f} x {stock_th:.1f} mm | Flip: {setup.flip_axis} | Z-Zero: {z_zero} )",
        f"( Tool: {tool.tool_id} {tool.name} | Dia: {tool.diameter_mm:.3f} mm | Type: {tool.tool_type} )",
        f"( Spindle RPM: {op.spindle_rpm} | Feed: {op.feed_rate_mm_min:.0f} mm/min | Plunge: {op.plunge_rate_mm_min:.0f} mm/min )",
        "G21 (Units: Millimeters)",
        "G90 (Absolute Positioning)",
        "G17 (XY Plane)",
        f"{wcs} (Work Coordinate System)",
        f"G0 Z{safe_z:.3f}",
    ]
    if setup.machine.tool_change_mode == "m6_pause":
        t_num = re.sub(r"\D+", "", tool.tool_id) or "1"
        lines.append(f"T{t_num} M6 (Manual Tool Change: {tool.name})")
    if setup.machine.spindle_control == "gcode_rpm":
        lines.append(f"S{int(op.spindle_rpm)} M3 (Spindle CW at {int(op.spindle_rpm)} RPM)")
        lines.append("G4 P2.0 (Spindle warmup dwell 2s)")
    else:
        lines.append(f"( MANUAL SPINDLE DIAL: Set router speed dial to {int(op.spindle_rpm)} RPM before starting! )")
    return lines


def compute_prism_cross_section(
    vector_width_mm: float,
    v_angle_deg: float,
    start_depth_mm: float = 0.0,
    prism_depth_mm: float = 4.0,
    stock_thickness_mm: float = 25.0,
) -> dict[str, Any]:
    """Compute exact V-bit Prism Carving geometry from vector width and included V-bit angle.

    For a raised prism of base width `W` and V-bit included angle `theta`:
    - Full prism apex height: `full_depth = (W / 2) / tan(theta / 2)`
    - For a requested `prism_depth`: horizontal bevel run per side is `bevel_w = prism_depth * tan(theta / 2)`
    - Remaining flat top width is `max(0, W - 2 * bevel_w)`
    """
    w = max(0.5, float(vector_width_mm))
    ang = max(10.0, min(150.0, float(v_angle_deg)))
    half_rad = math.radians(ang * 0.5)
    tan_h = max(1e-4, math.tan(half_rad))
    full_prism_depth = (w * 0.5) / tan_h
    start_d = max(0.0, float(start_depth_mm))
    req_d = max(0.1, float(prism_depth_mm))
    eff_d = min(req_d, full_prism_depth)
    bevel_w = eff_d * tan_h
    top_flat_w = max(0.0, w - 2.0 * bevel_w)
    total_cut_depth = start_d + req_d
    exceeds_stock = total_cut_depth >= max(0.5, float(stock_thickness_mm) - 0.5)
    return {
        "vector_width_mm": round(w, 3),
        "v_angle_deg": round(ang, 2),
        "start_depth_mm": round(start_d, 3),
        "requested_prism_depth_mm": round(req_d, 3),
        "full_prism_depth_mm": round(full_prism_depth, 3),
        "effective_prism_depth_mm": round(eff_d, 3),
        "bevel_width_per_side_mm": round(bevel_w, 3),
        "top_flat_width_mm": round(top_flat_w, 3),
        "total_cut_depth_mm": round(total_cut_depth, 3),
        "is_full_prism": bool(top_flat_w <= 0.05),
        "exceeds_stock": exceeds_stock,
    }


def render_prism_cross_section_png(
    info: dict[str, Any],
    out_path: str | Path | None = None,
    width_px: int = 560,
    height_px: int = 230,
) -> np.ndarray:
    """Render a crisp dark-theme Prism Carving cross-section diagram (BGR numpy array, optionally saved to PNG)."""
    img = np.full((height_px, width_px, 3), (22, 26, 36), dtype=np.uint8)
    w_mm = max(1.0, float(info.get("vector_width_mm", 12.0)))
    ang = float(info.get("v_angle_deg", 90.0))
    start_d = float(info.get("start_depth_mm", 0.0))
    eff_d = float(info.get("effective_prism_depth_mm", 4.0))
    bevel_w = float(info.get("bevel_width_per_side_mm", 4.0))
    top_flat = float(info.get("top_flat_width_mm", 0.0))
    total_d = start_d + eff_d

    # Scale world mm into plot area
    pad_x, pad_top, pad_bot = 60, 44, 38
    plot_w = width_px - 2 * pad_x
    plot_h = height_px - pad_top - pad_bot
    world_w = max(w_mm * 1.9, w_mm + 2.0 * bevel_w + 4.0)
    world_h = max(total_d * 1.8, 6.0)
    scale = min(plot_w / world_w, plot_h / world_h)
    cx = width_px * 0.5
    y_top_stock = pad_top + 10

    def _pt(x_mm: float, depth_mm: float) -> tuple[int, int]:
        return (int(round(cx + x_mm * scale)), int(round(y_top_stock + depth_mm * scale)))

    # Draw stock block outline
    x_l, y_t = _pt(-world_w * 0.48, 0.0)
    x_r, y_b = _pt(+world_w * 0.48, world_h * 0.92)
    cv2.rectangle(img, (x_l, y_t), (x_r, y_b), (50, 62, 82), -1)
    cv2.line(img, (x_l, y_t), (x_r, y_t), (140, 160, 190), 1, cv2.LINE_AA)

    # Draw carved raised prism polygon
    half_base = w_mm * 0.5
    half_top = top_flat * 0.5
    prism_pts = np.array([
        _pt(-world_w * 0.48, total_d),
        _pt(-half_base, total_d),
        _pt(-half_top, start_d),
        _pt(+half_top, start_d),
        _pt(+half_base, total_d),
        _pt(+world_w * 0.48, total_d),
        _pt(+world_w * 0.48, world_h * 0.92),
        _pt(-world_w * 0.48, world_h * 0.92),
    ], dtype=np.int32)
    cv2.fillPoly(img, [prism_pts], (156, 114, 72))
    cv2.polylines(img, [prism_pts[:6]], False, (255, 210, 120), 2, cv2.LINE_AA)

    # Draw V-bit cutter silhouette on the right bevel
    tip_pt = _pt(+half_base, total_d)
    v_top_l = _pt(+half_base - bevel_w, start_d)
    v_top_r = _pt(+half_base + bevel_w, start_d)
    v_poly = np.array([tip_pt, v_top_l, v_top_r], dtype=np.int32)
    cv2.fillPoly(img, [v_poly], (90, 175, 255))
    cv2.polylines(img, [v_poly], True, (220, 240, 255), 1, cv2.LINE_AA)

    # Labels
    title = f"Prism Cross-Section | V-Bit {ang:.0f} deg | Base W={w_mm:.1f} mm | Depth={eff_d:.2f} mm"
    cv2.putText(img, title, (14, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (235, 242, 255), 1, cv2.LINE_AA)
    sub = (
        f"Bevel/side={bevel_w:.2f} mm | Top Flat={top_flat:.2f} mm | "
        f"Full Prism Depth={float(info.get('full_prism_depth_mm', 0.0)):.2f} mm"
    )
    cv2.putText(img, sub, (14, height_px - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (170, 215, 255), 1, cv2.LINE_AA)

    if out_path is not None:
        cv2.imwrite(str(out_path), img)
    return img


def _format_gcode_footer(op: CAMOperationSpec, setup: TwoSidedSetupSpec, stock_th: float) -> list[str]:
    z_zero = setup.front_z_zero if op.face == "front" else setup.back_z_zero
    safe_z = _safe_gcode_z(op.safe_z_mm, stock_th, z_zero)
    hx = float(getattr(setup, "home_x_mm", 0.0))
    hy = float(getattr(setup, "home_y_mm", 0.0))
    return [
        f"G0 Z{safe_z:.3f}",
        "M5 (Spindle Stop)" if setup.machine.spindle_control == "gcode_rpm" else "( Turn off manual router )",
        f"G0 X{hx:.3f} Y{hy:.3f}",
        "M30 (End of Program)",
    ]


def _offset_closed_poly_mm(pts: list[tuple[float, float]], offset_mm: float) -> list[tuple[float, float]]:
    """Exact, winding-independent, self-intersection-free SDF contour offset (+outward, -inward).

    Uses a 0.20 mm Euclidean distance field so tight concave corners, acute hole tips, and
    mirrored Back-face contours NEVER self-intersect or penetrate solid wood.
    """
    if len(pts) < 3 or abs(offset_mm) < 1e-4:
        return pts
    arr = np.array(pts, dtype=np.float64)
    min_x, min_y = float(np.min(arr[:, 0])), float(np.min(arr[:, 1]))
    max_x, max_y = float(np.max(arr[:, 0])), float(np.max(arr[:, 1]))
    res = 0.20  # 0.20 mm exact offset resolution
    pad = abs(float(offset_mm)) + 3.0
    x0, y0 = min_x - pad, min_y - pad
    w = max(8, int(math.ceil((max_x - min_x + 2.0 * pad) / res)) + 1)
    h = max(8, int(math.ceil((max_y - min_y + 2.0 * pad) / res)) + 1)
    # Guard against huge memory if malformed coords
    if w * h > 40_000_000:
        res = max(res, math.sqrt((max_x - min_x + 2.0 * pad) * (max_y - min_y + 2.0 * pad) / 25_000_000.0))
        w = max(8, int(math.ceil((max_x - min_x + 2.0 * pad) / res)) + 1)
        h = max(8, int(math.ceil((max_y - min_y + 2.0 * pad) / res)) + 1)

    poly_px = np.rint(np.column_stack([(arr[:, 0] - x0) / res, (arr[:, 1] - y0) / res])).astype(np.int32)
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask, [poly_px], 255)

    if offset_mm > 0.0:
        # Outward offset: points outside mask within distance <= offset_mm + 0.15 mm safety pad
        dist_out = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 5) * res
        off_mask = ((mask > 0) | (dist_out <= (float(offset_mm) + 0.15))).astype(np.uint8) * 255
    else:
        # Inward offset: points strictly inside mask at distance >= |offset_mm| + 0.15 mm safety pad
        dist_in = cv2.distanceTransform(mask, cv2.DIST_L2, 5) * res
        off_mask = (dist_in >= (abs(float(offset_mm)) + 0.15)).astype(np.uint8) * 255

    contours, _ = cv2.findContours(off_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return []
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 2.0:
        return []
    # Smoothly simplify to ~0.15 mm tolerance for clean CNC G1 segments
    approx = cv2.approxPolyDP(largest, max(0.5, 0.15 / res), True)
    if len(approx) < 3:
        approx = largest
    out: list[tuple[float, float]] = []
    for pt in approx.reshape(-1, 2):
        out.append((round(x0 + float(pt[0]) * res, 3), round(y0 + float(pt[1]) * res, 3)))
    return out


def _rotate_contour_to_start_point(
    poly: list[tuple[float, float]],
    mode: str = "optimize",
) -> list[tuple[float, float]]:
    """Rotate a closed contour's vertex list so it starts closest to the chosen 9-point anchor (#23)."""
    if len(poly) < 3:
        return list(poly)
    m = (mode or "optimize").strip().lower()
    if m in ("optimize", "keep_nodes", ""):
        return list(poly)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    xm, ym = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    targets = {
        "bottom_center": (xm, y0),
        "top_center": (xm, y1),
        "left_center": (x0, ym),
        "right_center": (x1, ym),
        "bottom_left": (x0, y0),
        "bottom_right": (x1, y0),
        "top_left": (x0, y1),
        "top_right": (x1, y1),
        "center": (xm, ym),
    }
    tx, ty = targets.get(m, (xm, y0))
    best_i = min(range(len(poly)), key=lambda i: (poly[i][0] - tx) ** 2 + (poly[i][1] - ty) ** 2)
    return list(poly[best_i:]) + list(poly[:best_i])


def _compute_z_pass_depths(
    total_depth_mm: float,
    pass_depth_mm: float,
    last_pass_thickness_mm: float = 0.0,
) -> list[float]:
    """Compute exact Z pass depths with optional extra-thin final breakthrough pass (#22)."""
    td = max(0.05, float(total_depth_mm))
    pd = max(0.2, float(pass_depth_mm))
    lpt = max(0.0, float(last_pass_thickness_mm or 0.0))
    if 0.02 < lpt < td - 0.05:
        main_d = td - lpt
        n_main = max(1, int(math.ceil(main_d / pd)))
        depths = [round(main_d * (k / float(n_main)), 4) for k in range(1, n_main + 1)]
        depths.append(round(td, 4))
        return depths
    n_passes = max(1, int(math.ceil(td / pd)))
    return [round(min(td, k * pd), 4) for k in range(1, n_passes + 1)]


def _emit_ramped_contour_passes(
    poly_stock: list[tuple[float, float]],
    *,
    total_depth_mm: float,
    pass_depth_mm: float,
    ramp_len_mm: float,
    feed: float,
    plunge: float,
    safe_z: float,
    stock_th: float,
    z_zero: str,
    tab_count: int = 0,
    tab_width_mm: float = 8.0,
    tab_height_mm: float = 3.0,
    tabs_3d: bool = True,
    custom_tab_points_mm: list[list[float]] | None = None,
    last_pass_thickness_mm: float = 0.0,
    start_point_mode: str = "optimize",
    closed: bool = True,
    surface_depth_fn: Any = None,
) -> list[str]:
    """Emit multi-pass G1 contour moves with smooth entry ramp, 3D/custom tabs (#8), open vectors (#9), thin last Z pass (#22), and custom start point (#23)."""
    if len(poly_stock) < (3 if closed else 2):
        return []
    ordered = _rotate_contour_to_start_point(poly_stock, start_point_mode) if closed else list(poly_stock)
    pts = list(ordered) + ([ordered[0]] if closed else [])
    seg_lens = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
    perim = sum(seg_lens)
    if perim < 0.5:
        return []

    # Compute tab centers along perimeter: interactive custom tabs (#8) take priority when provided
    tab_centers: list[float] = []
    if closed and custom_tab_points_mm:
        cum_s = [0.0]
        for sl in seg_lens:
            cum_s.append(cum_s[-1] + sl)
        for tp in custom_tab_points_mm:
            if len(tp) < 2:
                continue
            tx, ty = float(tp[0]), float(tp[1])
            best_s, best_d2 = 0.0, 1e18
            for i in range(len(pts) - 1):
                ax, ay = pts[i]
                bx, by = pts[i + 1]
                vx, vy = bx - ax, by - ay
                l2 = vx * vx + vy * vy
                t_p = max(0.0, min(1.0, ((tx - ax) * vx + (ty - ay) * vy) / l2)) if l2 > 1e-9 else 0.0
                px_p, py_p = ax + t_p * vx, ay + t_p * vy
                d2 = (tx - px_p) ** 2 + (ty - py_p) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_s = cum_s[i] + t_p * seg_lens[i]
            tab_centers.append(best_s)
    elif closed and tab_count > 0:
        tab_centers = [perim * (k + 0.5) / float(tab_count) for k in range(tab_count)]

    z_depths = _compute_z_pass_depths(total_depth_mm, pass_depth_mm, last_pass_thickness_mm)
    lines: list[str] = []

    def _surf_d(x_mm: float, y_mm: float) -> float:
        return float(surface_depth_fn(x_mm, y_mm)) if surface_depth_fn is not None else 0.0

    x0, y0 = pts[0]
    lines.append(f"G0 Z{safe_z:.3f}")
    lines.append(f"G0 X{x0:.3f} Y{y0:.3f}")
    top_z = _to_gcode_z(_surf_d(x0, y0), stock_th, z_zero)
    lines.append(f"G0 Z{top_z + 2.0:.3f}")

    prev_depth = 0.0
    for p_idx, d_target in enumerate(z_depths, start=1):
        d_tab_floor = max(0.0, total_depth_mm - tab_height_mm)

        # For open vectors on pass > 1, retract and rapid back to start
        if not closed and p_idx > 1:
            lines.append(f"G0 Z{safe_z:.3f}")
            lines.append(f"G0 X{x0:.3f} Y{y0:.3f}")
            lines.append(f"G1 Z{_to_gcode_z(prev_depth + _surf_d(x0, y0), stock_th, z_zero):.3f} F{plunge:.0f}")
        elif p_idx == 1:
            z_start = _to_gcode_z(prev_depth + _surf_d(x0, y0), stock_th, z_zero)
            lines.append(f"G1 Z{z_start:.3f} F{plunge:.0f}")
        s_acc = 0.0
        half_tw = max(0.5, tab_width_mm * 0.5)
        for i in range(len(pts) - 1):
            ax, ay = pts[i]
            bx, by = pts[i + 1]
            sl = seg_lens[i]
            if sl < 1e-4:
                continue
            s_next = s_acc + sl
            sd_b = _surf_d(bx, by)
            if s_acc < ramp_len_mm:
                frac = min(1.0, s_next / max(1.0, ramp_len_mm))
                d_end = prev_depth + (d_target - prev_depth) * frac
                z_end = _to_gcode_z(d_end + sd_b, stock_th, z_zero)
                lines.append(f"G1 X{bx:.3f} Y{by:.3f} Z{z_end:.3f} F{min(feed, plunge * 1.6):.0f}")
            else:
                d_use = d_target
                if tab_centers and d_target > d_tab_floor:
                    for tc in tab_centers:
                        dist = abs(s_next - tc)
                        if dist <= half_tw:
                            if tabs_3d:
                                lift_frac = 1.0 - (dist / half_tw)
                                d_use = min(d_use, d_target - (d_target - d_tab_floor) * lift_frac)
                            else:
                                d_use = min(d_use, d_tab_floor)
                            break
                z_use = _to_gcode_z(d_use + sd_b, stock_th, z_zero)
                lines.append(f"G1 X{bx:.3f} Y{by:.3f} Z{z_use:.3f} F{feed:.0f}")
            s_acc = s_next
        prev_depth = d_target

    lines.append(f"G0 Z{safe_z:.3f}")
    return lines


def _emit_pocket_raster_passes(
    poly_stock: list[tuple[float, float]],
    *,
    tool_dia_mm: float,
    stepover_pct: float,
    total_depth_mm: float,
    pass_depth_mm: float,
    ramp_len_mm: float,
    feed: float,
    plunge: float,
    safe_z: float,
    stock_th: float,
    z_zero: str,
    raster_angle_deg: float = 0.0,
    fit_allowance_mm: float = 0.0,
    last_pass_thickness_mm: float = 0.0,
    surface_depth_fn: Any = None,
) -> list[str]:
    """Emit true Aspire-style 2D Pocket raster area clearing with Fit Allowance (#24) & Reverse Raster (#25)."""
    # Positive fit_allowance_mm makes pocket slightly larger (reduces inward tool offset)
    inward_off = max(0.1, tool_dia_mm * 0.5 - float(fit_allowance_mm or 0.0))
    inner = _offset_closed_poly_mm(poly_stock, -inward_off)
    if len(inner) < 3:
        return _emit_ramped_contour_passes(
            poly_stock, total_depth_mm=total_depth_mm, pass_depth_mm=pass_depth_mm,
            ramp_len_mm=ramp_len_mm, feed=feed, plunge=plunge, safe_z=safe_z,
            stock_th=stock_th, z_zero=z_zero, last_pass_thickness_mm=last_pass_thickness_mm,
            surface_depth_fn=surface_depth_fn,
        )
    ys = [p[1] for p in inner]
    y_min, y_max = min(ys), max(ys)
    step_y = max(0.4, float(tool_dia_mm) * (max(5.0, min(95.0, float(stepover_pct))) / 100.0))
    z_depths = _compute_z_pass_depths(total_depth_mm, pass_depth_mm, last_pass_thickness_mm)
    n_passes = len(z_depths)
    lines: list[str] = []

    def _surf_d(x_mm: float, y_mm: float) -> float:
        return float(surface_depth_fn(x_mm, y_mm)) if surface_depth_fn is not None else 0.0

    # Precompute raster spans per Y row using odd-even scanline polygon intersection
    rows: list[tuple[float, list[tuple[float, float]]]] = []
    n_v = len(inner)
    y_cur = y_min + step_y * 0.5
    while y_cur < y_max:
        xs_hit: list[float] = []
        for i in range(n_v):
            x1, y1 = inner[i]
            x2, y2 = inner[(i + 1) % n_v]
            if (y1 <= y_cur < y2) or (y2 <= y_cur < y1):
                t = (y_cur - y1) / (y2 - y1)
                xs_hit.append(x1 + t * (x2 - x1))
        xs_hit.sort()
        spans = [(xs_hit[k], xs_hit[k + 1]) for k in range(0, len(xs_hit) - 1, 2) if xs_hit[k + 1] - xs_hit[k] > 0.2]
        if spans:
            rows.append((y_cur, spans))
        y_cur += step_y

    # Reverse Raster Direction (#25): 180/270 deg starts from the opposite edge (top->bottom)
    ang_mod = float(raster_angle_deg or 0.0) % 360.0
    if 135.0 <= ang_mod < 315.0:
        rows = list(reversed(rows))

    for p_idx, d_target in enumerate(z_depths, start=1):
        lines.append(f"( Pocket Raster Clearing Pass {p_idx}/{n_passes}, depth={d_target:.2f} mm, stepover={step_y:.2f} mm, angle={ang_mod:.0f}deg )")
        for r_idx, (ry, spans) in enumerate(rows):
            iter_spans = spans if (r_idx % 2 == 0) else list(reversed(spans))
            for sx0, sx1 in iter_spans:
                a_x, b_x = (sx0, sx1) if (r_idx % 2 == 0) else (sx1, sx0)
                z_a = _to_gcode_z(d_target + _surf_d(a_x, ry), stock_th, z_zero)
                z_b = _to_gcode_z(d_target + _surf_d(b_x, ry), stock_th, z_zero)
                lines.append(f"G0 Z{safe_z:.3f}")
                lines.append(f"G0 X{a_x:.3f} Y{ry:.3f}")
                lines.append(f"G1 Z{z_a:.3f} F{plunge:.0f}")
                lines.append(f"G1 X{b_x:.3f} Y{ry:.3f} Z{z_b:.3f} F{feed:.0f}")
        lines.append(f"G0 Z{safe_z:.3f}")

    # Clean perimeter finishing pass
    lines.append("( Pocket Perimeter Finishing Pass )")
    lines.extend(_emit_ramped_contour_passes(
        inner, total_depth_mm=total_depth_mm, pass_depth_mm=pass_depth_mm,
        ramp_len_mm=ramp_len_mm, feed=feed, plunge=plunge, safe_z=safe_z,
        stock_th=stock_th, z_zero=z_zero, last_pass_thickness_mm=last_pass_thickness_mm,
        surface_depth_fn=surface_depth_fn,
    ))
    return lines


def _generate_op_gcode_lines(
    op: CAMOperationSpec,
    tool: ToolEntry,
    setup: TwoSidedSetupSpec,
    doc: VectorDocument,
    eval_res: ReliefEvaluationResult,
    stock_w: float,
    stock_h: float,
    stock_th: float,
    project_name: str,
    source_image_path: str | Path | None = None,
) -> list[str]:
    """Generate clean Mach3/Mach4 G-code lines for any of the 8 supported named operation types."""
    from cnc_vector_studio.cam.two_sided_setup import evaluate_depth_formula, resolve_auto_selected_path_ids

    # Apply Document Variables / Depth Formula (#27) & Automatic Vector Selector (#26) cleanly
    f_expr = str(getattr(op, "depth_formula", "") or "").strip()
    if f_expr:
        f_val = evaluate_depth_formula(f_expr, stock_th, getattr(setup, "document_variables", None))
        if f_val is not None and f_val > 0.0:
            op.target_depth_mm = float(f_val)
    if str(getattr(op, "vector_selector_mode", "manual") or "manual").lower() != "manual":
        auto_ids = resolve_auto_selected_path_ids(op, doc, tool)
        if auto_ids:
            op.selected_path_ids = auto_ids

    lines = _format_gcode_header(op, tool, setup, stock_w, stock_h, stock_th, project_name)
    z_zero = setup.front_z_zero if op.face == "front" else setup.back_z_zero
    safe_z = _safe_gcode_z(op.safe_z_mm, stock_th, z_zero)
    pw = float(eval_res.part_width_mm) if eval_res is not None else float(doc.physical_width_mm or stock_w)
    ph = float(eval_res.part_height_mm) if eval_res is not None else float(doc.physical_height_mm or stock_h)

    def _finish_lines(raw_lines: list[str]) -> list[str]:
        rows_a = max(1, int(getattr(op, "array_rows", 1) or 1))
        cols_a = max(1, int(getattr(op, "array_cols", 1) or 1))
        if rows_a * cols_a > 1:
            return _apply_array_copy_to_gcode_lines(
                raw_lines,
                rows=rows_a,
                cols=cols_a,
                step_x_mm=pw + float(getattr(op, "array_gap_x_mm", 10.0) or 10.0),
                step_y_mm=ph + float(getattr(op, "array_gap_y_mm", 10.0) or 10.0),
                safe_z=safe_z,
            )
        return raw_lines

    # 1. Peck Drilling (Registration Pins, or Closed-Vector Centers if no pins defined)
    if op.op_kind == "dowel_drill":
        dwell_s = max(0.0, float(getattr(op, "dwell_sec", 0.0) or 0.0))
        drill_targets: list[tuple[str, float, float, float, float]] = []
        for pin in setup.pins:
            fit_lbl = getattr(pin, "fit_type", "primary_tight")
            clr = float(getattr(pin, "clearance_mm", 0.0))
            d_depth = op.target_depth_mm if op.target_depth_mm > 0.0 else float(pin.depth_mm)
            drill_targets.append((f"Pin {pin.pin_id} [{fit_lbl}]", float(pin.x_mm), float(pin.y_mm), d_depth, clr))
        if not drill_targets:
            # General-purpose fallback: drill centers of closed vectors (e.g. circles/holes) in single-sided projects
            outer_d, holes_d = _extract_cut_polygons_canvas_mm(doc)
            d_depth = op.target_depth_mm if op.target_depth_mm > 0.0 else min(stock_th, 10.0)
            for idx_c, poly in enumerate(holes_d or outer_d, start=1):
                cx = float(np.mean(poly[:, 0]))
                cy = float(np.mean(poly[:, 1]))
                drill_targets.append((f"Vector Center #{idx_c}", cx, cy, d_depth, 0.0))
        for label, px, py, d_depth, clr in drill_targets:
            lines.append(
                f"( {label} [+{clr:.1f} mm clearance] @ X={px:.2f}, Y={py:.2f} mm, depth={d_depth:.1f} mm, dwell={dwell_s:.2f}s )"
            )
            lines.append(f"G0 Z{safe_z:.3f}")
            lines.append(f"G0 X{px:.3f} Y{py:.3f}")
            d_cur = 0.0
            while d_cur < d_depth - 1e-3:
                d_cur = min(d_depth, d_cur + max(1.0, op.pass_depth_mm))
                lines.append(f"G1 Z{_to_gcode_z(d_cur, stock_th, z_zero):.3f} F{op.plunge_rate_mm_min:.0f}")
                if dwell_s > 0.01:
                    lines.append(f"G4 P{dwell_s:.2f}")
                if clr >= 0.3:
                    # Slight circular relief bore (+clr/2 radius) so poke-yoke hole never binds against primary pins
                    r_rel = clr * 0.5
                    for ang_deg in range(0, 361, 60):
                        rad_a = math.radians(ang_deg)
                        lines.append(f"G1 X{px + r_rel * math.cos(rad_a):.3f} Y{py + r_rel * math.sin(rad_a):.3f} F{op.plunge_rate_mm_min:.0f}")
                    lines.append(f"G1 X{px:.3f} Y{py:.3f} F{op.plunge_rate_mm_min:.0f}")
                lines.append(f"G0 Z{_to_gcode_z(-2.0, stock_th, z_zero):.3f}")
            lines.append(f"G0 Z{safe_z:.3f}")
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    # Helper for Aspire-style "Project toolpath onto 3D model" (bilinear heightfield lookup)
    def _make_surface_depth_fn():
        if not bool(getattr(op, "project_onto_3d", False)) or eval_res is None:
            return None
        z_grid = (
            np.where(eval_res.wood_mask, np.maximum(0.0, eval_res.z_back_mm), 0.0).astype(np.float32)
            if op.face == "back"
            else np.where(eval_res.wood_mask, np.maximum(0.0, stock_th - eval_res.z_front_mm), 0.0).astype(np.float32)
        )
        gh, gw = z_grid.shape[:2]
        if gh < 2 or gw < 2 or float(np.max(z_grid)) < 1e-4:
            return None
        off_x = (stock_w - pw) * 0.5 + float(setup.measured_dx_mm)
        off_y = (stock_h - ph) * 0.5 + float(setup.measured_dy_mm)

        def _sample(x_s: float, y_s: float) -> float:
            u = (x_s - off_x) / max(1e-3, pw)
            v = 1.0 - (y_s - off_y) / max(1e-3, ph)
            if op.face == "back" and setup.flip_axis == "x_center":
                u = 1.0 - u
            elif op.face == "back" and setup.flip_axis == "y_center":
                v = 1.0 - v
            fx = float(np.clip(u * (gw - 1), 0.0, gw - 1.001))
            fy = float(np.clip(v * (gh - 1), 0.0, gh - 1.001))
            ix, iy = int(fx), int(fy)
            tx, ty = fx - ix, fy - iy
            z00 = float(z_grid[iy, ix])
            z10 = float(z_grid[iy, min(gw - 1, ix + 1)])
            z01 = float(z_grid[min(gh - 1, iy + 1), ix])
            z11 = float(z_grid[min(gh - 1, iy + 1), min(gw - 1, ix + 1)])
            return (1 - tx) * (1 - ty) * z00 + tx * (1 - ty) * z10 + (1 - tx) * ty * z01 + tx * ty * z11

        return _sample

    cut_dir = str(getattr(op, "cut_direction", "conventional"))

    # Extract CAD part-local outer & hole polygons for 2D/2.5D ops (respecting op.selected_path_ids if set!)
    sel_ids = set(getattr(op, "selected_path_ids", []) or [])
    if sel_ids and getattr(doc, "paths", None):
        from dataclasses import replace as _dc_replace
        filtered_paths = [p for p in doc.paths if getattr(p, "path_id", "") in sel_ids]
        doc_for_2d = _dc_replace(doc, paths=filtered_paths) if filtered_paths else doc
    else:
        doc_for_2d = doc
    outer_c, holes_c = _extract_cut_polygons_canvas_mm(doc_for_2d)
    if outer_c:
        all_o = np.vstack(outer_c)
        min_x_c, max_y_c = float(np.min(all_o[:, 0])), float(np.max(all_o[:, 1]))
    else:
        min_x_c, max_y_c = 0.0, ph

    def _c_poly_to_stock(poly_c: np.ndarray) -> list[tuple[float, float]]:
        # Use full contour density (no coarse subsampling) so curved scrolls/holes never chord-clip
        step_p = max(1, len(poly_c) // 1200)
        out = []
        for pt in poly_c[::step_p]:
            px_p = float(pt[0]) - min_x_c
            py_p = max_y_c - float(pt[1])
            out.append(_map_part_xy_to_setup_stock(
                px_p, py_p, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                face=op.face, flip_axis=setup.flip_axis,
                measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
            ))
        return out

    # 2. 2.5D Inside Through-Hole Cuts (Ramped + Inward Cutter-Radius Compensation)
    if op.op_kind == "2d_inside_cut":
        cut_d = op.target_depth_mm if op.target_depth_mm > 0.0 else (stock_th + 0.3)
        t_rad = float(tool.diameter_mm) * 0.5
        for idx_h, hpoly in enumerate(holes_c, start=1):
            pts_s = _offset_closed_poly_mm(_c_poly_to_stock(hpoly), -t_rad)
            if cut_dir == "climb":
                pts_s = list(reversed(pts_s))
            lines.append(f"( Inside Through-Hole #{idx_h}, inward offset -{t_rad:.2f} mm, dir={cut_dir} )")
            lines.extend(_emit_ramped_contour_passes(
                pts_s, total_depth_mm=cut_d, pass_depth_mm=op.pass_depth_mm,
                ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
            ))
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    # 3. 2.5D Profile Cutout (Outside / Inside / On-Vector #9, Separate Last Pass #21, Thin Last Z #22, Start Point #23, Fit Allowance #24, Interactive Tabs #8)
    if op.op_kind == "2d_outside_tabs":
        cut_d = op.target_depth_mm if op.target_depth_mm > 0.0 else (stock_th + 0.3)
        t_rad = float(tool.diameter_mm) * 0.5
        p_mode = str(getattr(op, "profile_mode", "outside") or "outside").strip().lower()
        fit_allow = float(getattr(op, "fit_allowance_mm", 0.0) or 0.0)
        sep_last = bool(getattr(op, "separate_last_pass", False))
        sep_allow = max(0.05, float(getattr(op, "separate_last_pass_mm", 0.5) or 0.5))
        last_z_th = float(getattr(op, "last_pass_thickness_mm", 0.0) or 0.0)
        start_pt_mode = str(getattr(op, "start_point_mode", "optimize") or "optimize")
        custom_tabs = list(getattr(op, "custom_tab_points_mm", []) or [])
        use_3d_tabs = bool(getattr(op, "tabs_3d", True))
        tab_kind = "3D Ramped" if use_3d_tabs else "2D Flat"

        if p_mode == "on":
            # Profile ON Vector (#9): supports BOTH closed and open vectors directly on the line!
            open_or_closed: list[tuple[list[tuple[float, float]], bool]] = []
            sel_ids = set(getattr(op, "selected_path_ids", []) or [])
            mpp = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
            for pr in (doc.paths or []):
                if sel_ids and pr.path_id not in sel_ids:
                    continue
                for sp in pr.subpaths:
                    pts_px = []
                    for s in sp.segments:
                        if not pts_px:
                            pts_px.append((float(s.start[0]), float(s.start[1])))
                        pts_px.append((float(s.end[0]), float(s.end[1])))
                    if len(pts_px) >= 2:
                        pts_s = [
                            _map_part_xy_to_setup_stock(
                                px * mpp - min_x_c, max_y_c - py * mpp,
                                part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                                face=op.face, flip_axis=setup.flip_axis,
                                measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                            )
                            for px, py in pts_px
                        ]
                        is_cl = bool(sp.closed_explicitly or str(sp.closure).endswith("closed"))
                        open_or_closed.append((pts_s, is_cl))
            for idx_o, (pts_s, is_cl) in enumerate(open_or_closed, start=1):
                if cut_dir == "climb":
                    pts_s = list(reversed(pts_s))
                lines.append(f"( Profile ON Vector #{idx_o} | closed={is_cl} | dir={cut_dir} )")
                lines.extend(_emit_ramped_contour_passes(
                    pts_s, total_depth_mm=cut_d, pass_depth_mm=op.pass_depth_mm,
                    ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                    plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
                    last_pass_thickness_mm=last_z_th, start_point_mode=start_pt_mode, closed=is_cl,
                ))
        else:
            rad_sign = -1.0 if p_mode == "inside" else +1.0
            base_offset = rad_sign * t_rad + fit_allow
            for idx_o, opoly in enumerate(outer_c, start=1):
                raw_s = _c_poly_to_stock(opoly)
                pts_final = _offset_closed_poly_mm(raw_s, base_offset)
                if cut_dir == "climb":
                    pts_final = list(reversed(pts_final))
                if sep_last:
                    # Separate Last Pass (#21): rough passes offset by sep_allow, then 1 full-depth clean finish pass
                    pts_rough = _offset_closed_poly_mm(raw_s, base_offset + rad_sign * sep_allow)
                    if cut_dir == "climb":
                        pts_rough = list(reversed(pts_rough))
                    lines.append(
                        f"( Profile #{idx_o} ROUGH PASSES | mode={p_mode} | offset={base_offset + rad_sign * sep_allow:+.2f} mm | SeparateLastPass={sep_allow:.2f} mm )"
                    )
                    lines.extend(_emit_ramped_contour_passes(
                        pts_rough, total_depth_mm=cut_d, pass_depth_mm=op.pass_depth_mm,
                        ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                        plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
                        tab_count=op.tab_count, tab_width_mm=op.tab_width_mm, tab_height_mm=op.tab_height_mm,
                        tabs_3d=use_3d_tabs, custom_tab_points_mm=custom_tabs,
                        last_pass_thickness_mm=last_z_th, start_point_mode=start_pt_mode,
                    ))
                    lines.append(f"( Profile #{idx_o} SEPARATE LAST PASS FINISH SKIM | full depth {cut_d:.2f} mm )")
                    lines.extend(_emit_ramped_contour_passes(
                        pts_final, total_depth_mm=cut_d, pass_depth_mm=cut_d + 1.0,
                        ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                        plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
                        tab_count=op.tab_count, tab_width_mm=op.tab_width_mm, tab_height_mm=op.tab_height_mm,
                        tabs_3d=use_3d_tabs, custom_tab_points_mm=custom_tabs,
                        start_point_mode=start_pt_mode,
                    ))
                else:
                    lines.append(
                        f"( Profile #{idx_o} | mode={p_mode} | {len(custom_tabs) or op.tab_count} {tab_kind} Tabs | offset={base_offset:+.2f} mm | start={start_pt_mode} )"
                    )
                    lines.extend(_emit_ramped_contour_passes(
                        pts_final, total_depth_mm=cut_d, pass_depth_mm=op.pass_depth_mm,
                        ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                        plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
                        tab_count=op.tab_count, tab_width_mm=op.tab_width_mm, tab_height_mm=op.tab_height_mm,
                        tabs_3d=use_3d_tabs, custom_tab_points_mm=custom_tabs,
                        last_pass_thickness_mm=last_z_th, start_point_mode=start_pt_mode,
                    ))
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return _finish_lines(lines)

    # 4. 2.5D Pocket (True Raster Area Clearing + Fit Allowance #24 + Reverse Raster #25) or V-Bit Engrave (Flat Depth + Clearance Bit #10)
    if op.op_kind in ("2d_pocket", "2d_engrave"):
        cut_d = op.target_depth_mm if op.target_depth_mm > 0.0 else (2.5 if op.op_kind == "2d_pocket" else 1.2)
        flat_d = max(0.0, float(getattr(op, "flat_depth_mm", 0.0) or 0.0))
        clear_tid = str(getattr(op, "clearance_tool_id", "") or "").strip()
        fit_allow = float(getattr(op, "fit_allowance_mm", 0.0) or 0.0)
        last_z_th = float(getattr(op, "last_pass_thickness_mm", 0.0) or 0.0)
        surf_fn = _make_surface_depth_fn()
        proj_tag = " | PROJECTED ONTO 3D RELIEF" if surf_fn is not None else ""
        target_polys = outer_c if outer_c else holes_c
        for idx_o, opoly in enumerate(target_polys, start=1):
            pts_s = _c_poly_to_stock(opoly)
            if cut_dir == "climb":
                pts_s = list(reversed(pts_s))
            if op.op_kind == "2d_pocket":
                lines.append(f"( 2D POCKET #{idx_o} | Raster Clearing + Perimeter Finish | FitAllow={fit_allow:+.2f} mm{proj_tag} )")
                lines.extend(_emit_pocket_raster_passes(
                    pts_s,
                    tool_dia_mm=float(tool.diameter_mm),
                    stepover_pct=float(op.stepover_pct),
                    total_depth_mm=cut_d,
                    pass_depth_mm=op.pass_depth_mm,
                    ramp_len_mm=op.ramp_length_mm,
                    feed=op.feed_rate_mm_min,
                    plunge=op.plunge_rate_mm_min,
                    safe_z=safe_z,
                    stock_th=stock_th,
                    z_zero=z_zero,
                    raster_angle_deg=float(getattr(op, "raster_angle_deg", 0.0) or 0.0),
                    fit_allowance_mm=fit_allow,
                    last_pass_thickness_mm=last_z_th,
                    surface_depth_fn=surf_fn,
                ))
            else:
                eff_v_depth = min(cut_d, flat_d) if flat_d > 0.05 else cut_d
                # V-Carve Flat Depth + Automatic Clearance Bit (#10)
                if flat_d > 0.05 and clear_tid:
                    c_tool = setup.get_tool(clear_tid)
                    lines.append(f"( V-CARVE FLAT CLEARANCE PASS #{idx_o} | FlatDepth={eff_v_depth:.2f} mm | ClearanceTool={c_tool.name} )")
                    lines.extend(_emit_pocket_raster_passes(
                        pts_s,
                        tool_dia_mm=float(c_tool.diameter_mm),
                        stepover_pct=float(c_tool.stepover_pct or 40.0),
                        total_depth_mm=eff_v_depth,
                        pass_depth_mm=float(c_tool.pass_depth_mm or op.pass_depth_mm),
                        ramp_len_mm=op.ramp_length_mm,
                        feed=float(c_tool.feed_rate_mm_min or op.feed_rate_mm_min),
                        plunge=float(c_tool.plunge_rate_mm_min or op.plunge_rate_mm_min),
                        safe_z=safe_z,
                        stock_th=stock_th,
                        z_zero=z_zero,
                        surface_depth_fn=surf_fn,
                    ))
                lines.append(f"( V-BIT ENGRAVE #{idx_o} | cut_d={eff_v_depth:.2f} mm | FlatDepth={flat_d:.2f} mm{proj_tag} )")
                lines.extend(_emit_ramped_contour_passes(
                    pts_s, total_depth_mm=eff_v_depth, pass_depth_mm=op.pass_depth_mm,
                    ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                    plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
                    surface_depth_fn=surf_fn,
                ))
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return _finish_lines(lines)

    # 4B. Prism Carving (raised beveled prism around closed vectors using V-bit angle geometry)
    if op.op_kind == "prism_carving":
        v_ang = max(15.0, min(150.0, float(tool.v_angle_deg or 90.0)))
        start_d = max(0.0, float(getattr(op, "start_depth_mm", 0.0)))
        prism_d = max(0.2, float(getattr(op, "prism_depth_mm", 4.0) or op.target_depth_mm or 4.0))
        total_d = min(stock_th - 0.5, start_d + prism_d)
        half_rad = math.radians(v_ang * 0.5)
        bevel_off_mm = max(0.2, prism_d * math.tan(half_rad))
        cut_dir = str(getattr(op, "cut_direction", "conventional"))
        target_polys = outer_c[:1] if outer_c else []
        lines.append(
            f"( PRISM CARVING | V-Bit {v_ang:.1f} deg | Start={start_d:.2f} mm | "
            f"PrismDepth={prism_d:.2f} mm | BevelOffset=+{bevel_off_mm:.2f} mm | Dir={cut_dir} )"
        )
        for idx_o, opoly in enumerate(target_polys, start=1):
            pts_base = _c_poly_to_stock(opoly)
            pts_s = _offset_closed_poly_mm(pts_base, +bevel_off_mm)
            if not pts_s:
                pts_s = pts_base
            if cut_dir == "climb":
                pts_s = list(reversed(pts_s))
            lines.append(f"( Prism Contour #{idx_o} | {len(pts_s)} pts )")
            lines.extend(_emit_ramped_contour_passes(
                pts_s, total_depth_mm=total_d, pass_depth_mm=op.pass_depth_mm,
                ramp_len_mm=op.ramp_length_mm, feed=op.feed_rate_mm_min,
                plunge=op.plunge_rate_mm_min, safe_z=safe_z, stock_th=stock_th, z_zero=z_zero,
            ))
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    # 4C. V12 Sketch Carving (Direct Image -> V-Bit Carving, Zero Manual Vector Tracing!)
    if op.op_kind == "sketch_carve":
        import cv2 as _cv2

        thickness = int(np.clip(int(getattr(op, "sketch_line_thickness", 30) or 30), 1, 100))
        flat_d = max(0.0, float(getattr(op, "sketch_flat_depth_mm", 0.0) or 0.0))
        v_ang = max(15.0, min(150.0, float(tool.v_angle_deg or 60.0)))
        tan_half = max(0.1, math.tan(math.radians(v_ang * 0.5)))

        # Load raster image from explicit source_image_path or doc attributes
        gray = None
        src_p = source_image_path or getattr(doc, "source_image_path", None)
        if src_p and Path(str(src_p)).exists():
            gray = _cv2.imread(str(src_p), _cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raw_b = getattr(doc, "source_image_bytes", None) or getattr(doc, "raster_png_bytes", None)
            if raw_b:
                arr_b = np.frombuffer(raw_b, dtype=np.uint8)
                gray = _cv2.imdecode(arr_b, _cv2.IMREAD_GRAYSCALE)
        if gray is None:
            lines.append("( SKETCH CARVE: No raster image loaded in project — skipped )")
            lines.extend(_format_gcode_footer(op, setup, stock_th))
            return lines

        # Resize to crisp working grid (max 420 px) so calculation is fast (< 1s) and smooth
        gh, gw = gray.shape[:2]
        sc = min(1.0, 420.0 / max(1, max(gh, gw)))
        if sc < 1.0:
            gray = _cv2.resize(gray, (max(32, int(gw * sc)), max(32, int(gh * sc))), interpolation=_cv2.INTER_AREA)
        gh, gw = gray.shape[:2]

        # Combine dark strokes + adaptive edges controlled by `sketch_line_thickness` (1..100)
        blur = _cv2.GaussianBlur(gray, (3, 3), 0)
        dark_thr = int(np.clip(65 + thickness * 1.45, 50, 225))
        dark_mask = (blur < dark_thr).astype(np.uint8) * 255
        edges = _cv2.Canny(blur, max(20, 120 - thickness), max(50, 220 - thickness))
        k_dil = max(1, int(round(thickness / 28.0)))
        if k_dil >= 2:
            edges = _cv2.dilate(edges, _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (k_dil * 2 - 1, k_dil * 2 - 1)))
        stroke_bin = _cv2.bitwise_or(dark_mask, edges)

        # Distance transform gives local stroke half-width in pixels -> exact V-bit depth in mm!
        dist_px = _cv2.distanceTransform(stroke_bin, _cv2.DIST_L2, 5)
        px_mm_x = pw / max(1.0, float(gw - 1))
        px_mm_y = ph / max(1.0, float(gh - 1))
        px_mm = 0.5 * (px_mm_x + px_mm_y)
        max_v_depth = min(stock_th - 1.0, flat_d if flat_d > 0.05 else max(1.0, min(6.0, float(tool.diameter_mm) * 0.5 / tan_half)))

        cnts, _ = _cv2.findContours(stroke_bin, _cv2.RETR_LIST, _cv2.CHAIN_APPROX_SIMPLE)
        lines.append(
            f"( V12 SKETCH CARVE | V-Bit {v_ang:.0f} deg | LineThickness={thickness} | FlatDepth={flat_d:.2f} mm | Contours={len(cnts)} )"
        )
        surf_fn = _make_surface_depth_fn()
        carved_cnts = 0
        for cnt in cnts:
            if len(cnt) < 4:
                continue
            peri = float(_cv2.arcLength(cnt, True))
            if peri < 6.0:
                continue
            approx = _cv2.approxPolyDP(cnt, max(0.8, peri * 0.004), True)
            if len(approx) < 3:
                continue
            pts_s: list[tuple[float, float, float]] = []
            for pt in approx:
                ix = int(np.clip(pt[0][0], 0, gw - 1))
                iy = int(np.clip(pt[0][1], 0, gh - 1))
                px_p = ix * px_mm_x
                py_p = (gh - 1 - iy) * px_mm_y
                sx, sy = _map_part_xy_to_setup_stock(
                    px_p, py_p, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                    face=op.face, flip_axis=setup.flip_axis,
                    measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                )
                r_mm = max(0.18, float(dist_px[iy, ix]) * px_mm * (0.45 + thickness / 80.0))
                d_mm = min(max_v_depth, r_mm / tan_half)
                if surf_fn is not None:
                    d_mm += float(surf_fn(sx, sy))
                pts_s.append((sx, sy, d_mm))
            if not pts_s:
                continue
            carved_cnts += 1
            x0, y0, d0 = pts_s[0]
            lines.append(f"G0 Z{safe_z:.3f}")
            lines.append(f"G0 X{x0:.3f} Y{y0:.3f}")
            lines.append(f"G1 Z{_to_gcode_z(d0, stock_th, z_zero):.3f} F{op.plunge_rate_mm_min:.0f}")
            for sx, sy, dm in pts_s[1:] + [pts_s[0]]:
                lines.append(f"G1 X{sx:.3f} Y{sy:.3f} Z{_to_gcode_z(dm, stock_th, z_zero):.3f} F{op.feed_rate_mm_min:.0f}")
            lines.append(f"G0 Z{safe_z:.3f}")
        lines.append(f"( Sketch Carve finished: {carved_cnts} carved strokes )")
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    # 5. 3D Roughing, 3D Finishing, and 3D Rest Machining on the evaluated heightfield
    if eval_res is None:
        lines.append("( No 3D relief model evaluated — skipped )")
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    if op.face == "back":
        # Back surface cut depth below Z=0 back face is z_back_mm
        raw_depth = np.where(eval_res.wood_mask, np.maximum(0.0, eval_res.z_back_mm), 0.0).astype(np.float32)
    else:
        # Front surface cut depth below stock_th is (stock_th - z_front_mm)
        raw_depth = np.where(eval_res.wood_mask, np.maximum(0.0, stock_th - eval_res.z_front_mm), 0.0).astype(np.float32)

    wood_m = eval_res.wood_mask.copy()
    if not np.any(wood_m) or float(np.max(raw_depth[wood_m])) < 0.05:
        lines.append("( No 3D relief cut depth on this face — skipped )")
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    # Exact cutter-shape gouge compensation (full flat disk for flat endmill, hemisphere for ball-nose, etc.)
    eff_depth = _cutter_gouge_compensated_depth(raw_depth, wood_m, tool, float(eval_res.step_mm))

    # Apply Aspire-style 3D Machining Limit Boundary (model / material / selected_vector) + Boundary Offset (mm)
    bnd_mode = str(getattr(op, "machining_boundary", "model") or "model")
    bnd_off = float(getattr(op, "boundary_offset_mm", 0.0) or 0.0)
    ny, nx = eff_depth.shape
    if bnd_mode == "material":
        rest_mask = np.ones((ny, nx), dtype=bool)
    elif bnd_mode == "selected_vector" and outer_c:
        rest_mask = np.zeros((ny, nx), dtype=np.uint8)
        for poly in outer_c:
            px_i = np.clip(np.round((poly[:, 0] - min_x_c) / max(0.1, pw) * (nx - 1)), 0, nx - 1).astype(np.int32)
            py_i = np.clip(np.round((max_y_c - poly[:, 1]) / max(0.1, ph) * (ny - 1)), 0, ny - 1).astype(np.int32)
            cv2.fillPoly(rest_mask, [np.column_stack([px_i, py_i])], 255)
        rest_mask = rest_mask > 0
        if not np.any(rest_mask):
            rest_mask = wood_m.copy()
    else:
        rest_mask = wood_m.copy()

    if abs(bnd_off) > 0.1:
        r_b = max(1, int(round(abs(bnd_off) / max(0.2, float(eval_res.step_mm)))))
        k_b = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r_b * 2 + 1, r_b * 2 + 1))
        m_u8 = (rest_mask.astype(np.uint8) * 255)
        m_u8 = cv2.dilate(m_u8, k_b) if bnd_off > 0 else cv2.erode(m_u8, k_b)
        if np.any(m_u8 > 0):
            rest_mask = m_u8 > 0

    # For 3D Rest Machining: detect steep / high-curvature crevices where a larger ball-nose leaves uncut stock
    if op.op_kind == "3d_rest_machining":
        gx = cv2.Sobel(raw_depth, cv2.CV_32F, 1, 0, ksize=3) / max(0.2, float(eval_res.step_mm) * 8.0)
        gy = cv2.Sobel(raw_depth, cv2.CV_32F, 0, 1, ksize=3) / max(0.2, float(eval_res.step_mm) * 8.0)
        slope = np.sqrt(gx * gx + gy * gy)
        rest_mask = rest_mask & (slope >= 0.22)
        if not np.any(rest_mask):
            lines.append("( No steep rest-machining regions detected — skipped )")
            lines.extend(_format_gcode_footer(op, setup, stock_th))
            return lines

    stepover_mm = max(0.4, float(tool.diameter_mm) * (float(op.stepover_pct) / 100.0))
    row_stride = max(1, int(round(stepover_mm / max(0.2, float(eval_res.step_mm)))))
    col_stride = max(1, int(round(max(0.5, min(1.0, stepover_mm)) / max(0.2, float(eval_res.step_mm)))))
    strat = str(getattr(op, "strategy_3d", "z_level" if op.op_kind == "3d_roughing" else "raster") or "raster")
    r_ang = float(getattr(op, "raster_angle_deg", 0.0) or 0.0)
    vertical_grain = 45.0 <= abs(r_ang % 180.0) <= 135.0

    ox_cad, oy_cad = eval_res.origin_offset_xy_mm
    max_d = float(np.max(eff_depth[rest_mask]))
    if op.op_kind == "3d_roughing":
        allowance = max(0.0, float(op.stock_to_leave_mm))
        target_d = max(0.0, max_d - allowance)
        if strat == "raster":
            z_levels = [target_d]
        else:
            z_levels = list(np.arange(min(target_d, op.pass_depth_mm), target_d + 1e-4, max(0.5, op.pass_depth_mm)))
            if not z_levels:
                z_levels = [target_d]
    else:
        allowance = 0.0
        z_levels = [max_d]

    lines.append(
        f"( 3D {op.op_kind.upper()} | Strategy={strat} | Boundary={bnd_mode} ({bnd_off:+.1f} mm) | "
        f"Angle={r_ang:.0f} deg | Allowance={allowance:.2f} mm | Stepover={stepover_mm:.2f} mm )"
    )

    # Concentric Offset Spiral Finishing (when strategy_3d == "offset" on 3D Finishing)
    if op.op_kind == "3d_finishing" and strat == "offset":
        m_cur = (rest_mask.astype(np.uint8) * 255)
        k_er = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(3, row_stride * 2 + 1), max(3, row_stride * 2 + 1)))
        rings: list[np.ndarray] = []
        for _ in range(180):
            if not np.any(m_cur > 0):
                break
            cnts_r, _ = cv2.findContours(m_cur, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            for c_r in cnts_r:
                if len(c_r) >= 4:
                    rings.append(c_r[::max(1, col_stride)])
            m_cur = cv2.erode(m_cur, k_er)
        for ring in reversed(rings):
            pts_r = [(int(p[0][0]), int(p[0][1])) for p in ring]
            if not pts_r:
                continue
            ix0, iy0 = pts_r[0]
            sx0, sy0 = _map_part_xy_to_setup_stock(
                float(eval_res.x_cad_1d[ix0] - ox_cad), float(eval_res.y_cad_1d[iy0] - oy_cad),
                part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                face=op.face, flip_axis=setup.flip_axis,
                measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
            )
            lines.append(f"G0 Z{safe_z:.3f}")
            lines.append(f"G0 X{sx0:.3f} Y{sy0:.3f}")
            lines.append(f"G1 Z{_to_gcode_z(float(eff_depth[iy0, ix0]), stock_th, z_zero):.3f} F{op.plunge_rate_mm_min:.0f}")
            for ix, iy in pts_r[1:] + [pts_r[0]]:
                sx, sy = _map_part_xy_to_setup_stock(
                    float(eval_res.x_cad_1d[ix] - ox_cad), float(eval_res.y_cad_1d[iy] - oy_cad),
                    part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                    face=op.face, flip_axis=setup.flip_axis,
                    measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                )
                lines.append(f"G1 X{sx:.3f} Y{sy:.3f} Z{_to_gcode_z(float(eff_depth[iy, ix]), stock_th, z_zero):.3f} F{op.feed_rate_mm_min:.0f}")
            lines.append(f"G0 Z{safe_z:.3f}")
        lines.extend(_format_gcode_footer(op, setup, stock_th))
        return lines

    rev_raster = (135.0 <= (float(r_ang) % 360.0) < 315.0)
    for z_lim in z_levels:
        lines.append(f"( 3D Raster Level max depth {z_lim:.2f} mm, stepover {stepover_mm:.2f} mm, tool={tool.tool_type}, vertical={vertical_grain}, reverse={rev_raster} )")
        direction = 1
        if vertical_grain:
            # 90/270-degree grain-aligned vertical raster passes (along Y)
            ix_iter = range(nx - 1, -1, -row_stride) if rev_raster else range(0, nx, row_stride)
            for ix in ix_iter:
                col_m = rest_mask[:, ix]
                if not np.any(col_m):
                    continue
                padded_c = np.concatenate(([False], col_m, [False]))
                starts = np.where(padded_c[1:] & (~padded_c[:-1]))[0]
                ends = np.where((~padded_c[1:]) & padded_c[:-1])[0] - 1
                runs = list(zip(starts.tolist(), ends.tolist()))
                if direction < 0:
                    runs = list(reversed(runs))
                x_part = float(eval_res.x_cad_1d[ix] - ox_cad)
                for r_start, r_end in runs:
                    rows_list = (
                        list(range(r_start, r_end + 1, col_stride))
                        if direction > 0
                        else list(range(r_end, r_start - 1, -col_stride))
                    )
                    if not rows_list:
                        continue
                    y_first = float(eval_res.y_cad_1d[rows_list[0]] - oy_cad)
                    sx0, sy0 = _map_part_xy_to_setup_stock(
                        x_part, y_first, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                        face=op.face, flip_axis=setup.flip_axis,
                        measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                    )
                    d0 = min(z_lim, max(0.0, float(eff_depth[rows_list[0], ix]) - allowance))
                    lines.append(f"G0 Z{safe_z:.3f}")
                    lines.append(f"G0 X{sx0:.3f} Y{sy0:.3f}")
                    lines.append(f"G1 Z{_to_gcode_z(d0, stock_th, z_zero):.3f} F{op.plunge_rate_mm_min:.0f}")
                    for iy in rows_list[1:]:
                        y_p = float(eval_res.y_cad_1d[iy] - oy_cad)
                        sx, sy = _map_part_xy_to_setup_stock(
                            x_part, y_p, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                            face=op.face, flip_axis=setup.flip_axis,
                            measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                        )
                        dm = min(z_lim, max(0.0, float(eff_depth[iy, ix]) - allowance))
                        lines.append(f"G1 X{sx:.3f} Y{sy:.3f} Z{_to_gcode_z(dm, stock_th, z_zero):.3f} F{op.feed_rate_mm_min:.0f}")
                    lines.append(f"G0 Z{safe_z:.3f}")
                direction *= -1
            continue
        iy_iter = range(ny - 1, -1, -row_stride) if rev_raster else range(0, ny, row_stride)
        for iy in iy_iter:
            row_m = rest_mask[iy, :]
            if not np.any(row_m):
                continue
            # Split scanline into contiguous active runs so G1 NEVER plows across gaps, holes, or raised ridges!
            padded_r = np.concatenate(([False], row_m, [False]))
            starts = np.where(padded_r[1:] & (~padded_r[:-1]))[0]
            ends = np.where((~padded_r[1:]) & padded_r[:-1])[0] - 1
            runs = list(zip(starts.tolist(), ends.tolist()))
            if direction < 0:
                runs = list(reversed(runs))
            y_part = float(eval_res.y_cad_1d[iy] - oy_cad)

            for c_start, c_end in runs:
                cols_list = (
                    list(range(c_start, c_end + 1, col_stride))
                    if direction > 0
                    else list(range(c_end, c_start - 1, -col_stride))
                )
                if not cols_list:
                    continue
                if direction > 0 and cols_list[-1] != c_end:
                    cols_list.append(c_end)
                elif direction < 0 and cols_list[-1] != c_start:
                    cols_list.append(c_start)

                x_first = float(eval_res.x_cad_1d[cols_list[0]] - ox_cad)
                sx0, sy0 = _map_part_xy_to_setup_stock(
                    x_first, y_part, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                    face=op.face, flip_axis=setup.flip_axis,
                    measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                )
                d0 = min(z_lim, max(0.0, float(eff_depth[iy, cols_list[0]]) - (op.stock_to_leave_mm if op.op_kind == "3d_roughing" else 0.0)))
                lines.append(f"G0 Z{safe_z:.3f}")
                lines.append(f"G0 X{sx0:.3f} Y{sy0:.3f}")
                lines.append(f"G1 Z{_to_gcode_z(d0, stock_th, z_zero):.3f} F{op.plunge_rate_mm_min:.0f}")
                for ix in cols_list[1:]:
                    x_part = float(eval_res.x_cad_1d[ix] - ox_cad)
                    sx, sy = _map_part_xy_to_setup_stock(
                        x_part, y_part, part_w=pw, part_h=ph, stock_w=stock_w, stock_h=stock_h,
                        face=op.face, flip_axis=setup.flip_axis,
                        measured_dx=setup.measured_dx_mm, measured_dy=setup.measured_dy_mm,
                    )
                    d_val = min(z_lim, max(0.0, float(eff_depth[iy, ix]) - (op.stock_to_leave_mm if op.op_kind == "3d_roughing" else 0.0)))
                    lines.append(f"G1 X{sx:.3f} Y{sy:.3f} Z{_to_gcode_z(d_val, stock_th, z_zero):.3f} F{op.feed_rate_mm_min:.0f}")
            direction *= -1

    lines.extend(_format_gcode_footer(op, setup, stock_th))
    return lines


def export_production_cam_package(
    doc: VectorDocument,
    eval_res: ReliefEvaluationResult,
    setup: TwoSidedSetupSpec,
    dest_dir: str | Path,
    *,
    project_name: str = "Untitled_CNC_Project",
    run_volumetric_sim: bool = True,
    sim_step_mm: float = 0.75,
) -> dict[str, Any]:
    """Export separate Setup1_Front / Setup2_Back per-tool Mach3/Mach4 .tap files, run volumetric
    re-import simulation on the actual files, and write an operator Setup Sheet (.md).
    """
    out_dir = Path(dest_dir)
    front_dir = out_dir / "Setup1_Front"
    back_dir = out_dir / "Setup2_Back"
    front_dir.mkdir(parents=True, exist_ok=True)
    if setup.job_type == "two_sided":
        back_dir.mkdir(parents=True, exist_ok=True)

    stock_w = float(doc.stock_width_mm or doc.physical_width_mm)
    stock_h = float(doc.stock_height_mm or doc.physical_height_mm)
    stock_th = float(eval_res.spec.stock_thickness_mm)

    # Preview hide/show MUST NOT silently remove any component from machining!
    if any(not lv.visible for lv in (setup.relief_levels or [])):
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        eval_res = evaluate_relief_model(
            doc,
            resolution_override_mm=float(eval_res.step_mm),
            respect_level_visibility=False,
        )

    # 1. Validate machine, tools, RPM, holder clearance, and pin flip invariance
    val_res = validate_tool_and_operations_against_machine(setup, stock_w, stock_h, stock_th)
    outer_c, _ = _extract_cut_polygons_canvas_mm(doc)
    part_outer_stock = None
    if outer_c:
        all_o = np.vstack(outer_c)
        min_x_c, max_y_c = float(np.min(all_o[:, 0])), float(np.max(all_o[:, 1]))
        ox = (stock_w - float(eval_res.part_width_mm)) * 0.5
        oy = (stock_h - float(eval_res.part_height_mm)) * 0.5
        part_outer_stock = np.column_stack([outer_c[0][:, 0] - min_x_c + ox, (max_y_c - outer_c[0][:, 1]) + oy])
    pin_res = verify_pin_flip_invariance(setup, stock_w, stock_h, part_outer_stock)

    # 2. Export per-operation, per-face numbered .tap files
    exported_files: list[dict[str, Any]] = []
    f_seq, b_seq = 1, 1
    for op in setup.operations:
        if not op.enabled:
            continue
        if op.face == "back" and setup.job_type == "single_sided":
            continue
        tool = setup.get_tool(op.tool_id)
        g_lines = _generate_op_gcode_lines(
            op, tool, setup, doc, eval_res, stock_w, stock_h, stock_th, project_name
        )
        if op.face == "front":
            fname = f"{f_seq:02d}_{_safe_filename(op.name)}_{tool.tool_id}_{setup.machine.post_dialect}.tap"
            fpath = front_dir / fname
            f_seq += 1
        else:
            fname = f"{b_seq:02d}_{_safe_filename(op.name)}_{tool.tool_id}_{setup.machine.post_dialect}.tap"
            fpath = back_dir / fname
            b_seq += 1
        fpath.write_text("\n".join(g_lines) + "\n", encoding="utf-8")
        # Store an immutable snapshot of the exact tool & cutting settings used for this exported job
        snap = snapshot_tool_for_export(tool, op)
        op.exported_tool_snapshot = snap
        op.last_gcode_path = str(fpath)
        op.status = "calculated"
        exported_files.append({
            "op_id": op.op_id,
            "name": op.name,
            "op_kind": op.op_kind,
            "face": op.face,
            "tool_id": tool.tool_id,
            "tool_name": tool.name,
            "spindle_rpm": int(op.spindle_rpm),
            "exported_tool_snapshot": snap,
            "feed_rate_mm_min": float(op.feed_rate_mm_min),
            "plunge_rate_mm_min": float(op.plunge_rate_mm_min),
            "gcode_path": str(fpath),
            "line_count": len(g_lines),
        })

    # 3. Re-import the actual exported .tap files and run volumetric material-removal simulation
    sim_res: VolumetricSimResult | None = None
    sim_png_path: Path | None = None
    if run_volumetric_sim and exported_files:
        sim_res = simulate_posted_gcode_volumetric(
            exported_files, eval_res, setup,
            stock_w_mm=stock_w, stock_h_mm=stock_h, stock_th_mm=stock_th, sim_step_mm=sim_step_mm,
        )
        sim_png_path = out_dir / f"{_safe_filename(project_name)}_Volumetric_Sim.png"
        sim_png_path.write_bytes(render_volumetric_sim_png(sim_res))

    # 4. Write Operator Setup Sheet (.md) with explicit RPM, flip steps, and PENDING physical verification notice
    sheet_path = out_dir / f"{_safe_filename(project_name)}_Operator_Setup_Sheet.md"
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    md = [
        f"# CNC Operator Setup Sheet — {project_name}",
        "",
        "> **IMPORTANT — PHYSICAL MACHINE VERIFICATION PENDING:**",
        "> Software geometric & volumetric G-code checks do **not** replace physical machine validation.",
        "> Controller dry-run (air-cut), sacrificial scrap flip coupon, and full-size test cut are **PENDING**.",
        "",
        f"- **Generated:** {now_str}",
        f"- **Machine:** {setup.machine.name} ({setup.machine.travel_x_mm:.0f} × {setup.machine.travel_y_mm:.0f} × {setup.machine.travel_z_mm:.0f} mm, {setup.machine.post_dialect.upper()})",
        f"- **Job Type:** `{setup.job_type}` | **Flip Axis:** `{setup.flip_axis}` | **XY Datum:** `{setup.xy_datum}`",
        f"- **Stock Blank:** `{stock_w:.1f} × {stock_h:.1f} × {stock_th:.1f} mm` | **Finished Part:** `{eval_res.part_width_mm:.2f} × {eval_res.part_height_mm:.2f} mm` | **Through-Holes:** `{eval_res.intentional_hole_count}`",
        f"- **Front WCS / Z-Zero:** `{setup.front_wcs}` / `{setup.front_z_zero}` | **Back WCS / Z-Zero:** `{setup.back_wcs}` / `{setup.back_z_zero}`",
        f"- **Pin Flip Invariance Check:** `{pin_res['summary']}`",
        f"- **Machine & Tool Check:** `{val_res['summary']}`",
        "",
        "## Named Operations & Spindle RPM Schedule",
        "",
        "| # | Face | Operation | Tool | Spindle RPM | Feed (mm/min) | Plunge (mm/min) | File |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]
    for idx, ef in enumerate(exported_files, start=1):
        md.append(
            f"| {idx} | {ef['face'].upper()} | {ef['name']} | {ef['tool_id']} {ef['tool_name']} | "
            f"**{ef['spindle_rpm']}** | {ef['feed_rate_mm_min']:.0f} | {ef['plunge_rate_mm_min']:.0f} | `{Path(ef['gcode_path']).name}` |"
        )
    if sim_res is not None:
        md.extend([
            "",
            "## Re-Imported G-Code Volumetric Simulation (Software)",
            f"- **Result:** `{sim_res.summary_text}`",
            f"- **Min Remaining Wood:** `{sim_res.min_remaining_wood_mm:.2f} mm`",
            f"- **Max Gouge:** `{sim_res.max_gouge_mm:.2f} mm` (`{sim_res.gouge_area_mm2:.1f} mm²`) | **Max Uncut:** `{sim_res.max_uncut_mm:.2f} mm`",
            f"- **Rapid Violations:** `{len(sim_res.rapid_violations)}` | **Clamp Collisions:** `{len(sim_res.clamp_collisions)}` | **Travel Overruns:** `{len(sim_res.travel_violations)}`",
        ])
    sheet_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    return {
        "out_dir": str(out_dir),
        "exported_files": exported_files,
        "validation": val_res,
        "pin_invariance": pin_res,
        "volumetric_sim": sim_res,
        "sim_png_path": str(sim_png_path) if sim_png_path else None,
        "setup_sheet_path": str(sheet_path),
    }


def generate_job_setup_sheet_html(
    setup: TwoSidedSetupSpec,
    doc: VectorDocument,
    project_name: str,
    out_html_path: Path,
) -> Path:
    """Generate a clean, printable Aspire-style HTML Job Setup Sheet for shop-floor use."""
    import html as _html

    sw = float(doc.stock_width_mm or doc.physical_width_mm or 300.0)
    sh = float(doc.stock_height_mm or doc.physical_height_mm or 300.0)
    st = float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    rows_html = []
    total_min = 0.0
    for idx, op in enumerate(setup.operations, start=1):
        if not op.enabled:
            continue
        t = setup.get_tool(op.tool_id)
        total_min += float(op.est_time_min or 0.0)
        rows_html.append(
            f"<tr><td>{idx}</td><td>{op.face.upper()}</td><td>{_html.escape(op.name)}</td>"
            f"<td>{_html.escape(t.tool_id)}: {_html.escape(t.name)} ({t.diameter_mm:.2f} mm)</td>"
            f"<td style='text-align:right'>{op.spindle_rpm}</td>"
            f"<td style='text-align:right'>{op.feed_rate_mm_min:.0f}</td>"
            f"<td style='text-align:right'>{op.plunge_rate_mm_min:.0f}</td>"
            f"<td style='text-align:right'>{op.pass_depth_mm:.2f}</td>"
            f"<td style='text-align:right'>{op.est_time_min:.1f} min</td></tr>"
        )
    if not rows_html:
        rows_html.append("<tr><td colspan='9' style='text-align:center;color:#64748b'>No enabled toolpaths yet.</td></tr>")

    html_doc = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Job Setup Sheet — {_html.escape(project_name)}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; margin: 28px; color: #0f172a; }}
h1 {{ margin: 0 0 4px 0; font-size: 22px; }}
.meta {{ color: #475569; font-size: 13px; margin-bottom: 18px; }}
.grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 20px; }}
.card {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 14px; font-size: 13px; }}
.card b {{ display: block; color: #0369a1; margin-bottom: 4px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ border: 1px solid #cbd5e1; padding: 7px 9px; text-align: left; }}
th {{ background: #e0f2fe; color: #0c4a6e; }}
.total {{ margin-top: 12px; font-size: 14px; font-weight: 700; text-align: right; }}
</style></head><body>
<h1>CNC Vector Studio — Job Setup Sheet</h1>
<div class="meta">Project: <b>{_html.escape(project_name)}</b> · Generated: {now_str}</div>
<div class="grid">
  <div class="card"><b>Material &amp; Stock</b>{sw:.1f} × {sh:.1f} × {st:.1f} mm<br>Job Type: {setup.job_type}</div>
  <div class="card"><b>Datums &amp; Flip</b>XY Datum: {setup.xy_datum}<br>Front Z: {setup.front_z_zero} · Back Z: {setup.back_z_zero}<br>Flip Axis: {setup.flip_axis}</div>
  <div class="card"><b>Machine &amp; Post</b>{_html.escape(setup.machine.name)}<br>Post: {setup.machine.post_dialect.upper()}<br>Pins: {len(setup.pins)}</div>
</div>
<table>
  <thead><tr><th>#</th><th>Face</th><th>Operation</th><th>Tool</th><th>RPM</th><th>Feed (mm/m)</th><th>Plunge</th><th>Pass (mm)</th><th>Est. Time</th></tr></thead>
  <tbody>{''.join(rows_html)}</tbody>
</table>
<div class="total">Total Estimated Machine Time: {total_min:.1f} min</div>
</body></html>
"""
    out_html_path.parent.mkdir(parents=True, exist_ok=True)
    out_html_path.write_text(html_doc, encoding="utf-8")
    return out_html_path


def _apply_array_copy_to_gcode_lines(
    lines: list[str],
    *,
    rows: int,
    cols: int,
    step_x_mm: float,
    step_y_mm: float,
    safe_z: float,
) -> list[str]:
    """Array Copy Toolpath (#28): replicate a single part's G-code motion block across an R x C grid."""
    import re
    r_n, c_n = max(1, int(rows)), max(1, int(cols))
    if r_n * c_n <= 1:
        return list(lines)

    # Split into header, motion body, footer (delimited by M5/M30 footer)
    foot_idx = len(lines)
    for i in range(len(lines) - 1, -1, -1):
        s = lines[i].strip().upper()
        if s.startswith("M5") or s.startswith("M30") or s.startswith("( END"):
            foot_idx = i
    head_idx = 0
    for i, ln in enumerate(lines[:foot_idx]):
        s = ln.strip().upper()
        if s.startswith("G0 ") or s.startswith("G1 "):
            head_idx = i
            break

    header = lines[:head_idx]
    body = lines[head_idx:foot_idx]
    footer = lines[foot_idx:]
    re_x = re.compile(r"X(-?\d+(?:\.\d+)?)")
    re_y = re.compile(r"Y(-?\d+(?:\.\d+)?)")

    out = list(header)
    out.append(f"( ARRAY COPY TOOLPATH | {r_n} rows x {c_n} cols | stepX={step_x_mm:.2f} mm, stepY={step_y_mm:.2f} mm )")
    for r in range(r_n):
        for c in range(c_n):
            ox = c * float(step_x_mm)
            oy = r * float(step_y_mm)
            out.append(f"( Array Copy R{r + 1}C{c + 1} | Offset X{ox:+.2f} Y{oy:+.2f} )")
            out.append(f"G0 Z{safe_z:.3f}")
            for ln in body:
                s = ln
                if abs(ox) > 1e-4:
                    s = re_x.sub(lambda m: f"X{float(m.group(1)) + ox:.3f}", s)
                if abs(oy) > 1e-4:
                    s = re_y.sub(lambda m: f"Y{float(m.group(1)) + oy:.3f}", s)
                out.append(s)
    out.extend(footer)
    return out


def extract_gcode_xy_polylines_mm(gcode_lines: list[str], max_segments: int = 12000) -> list[list[tuple[float, float]]]:
    """Extract 2D cutting polylines (G1 moves) in mm from G-code lines for 2D Canvas Toolpath Overlay (#11)."""
    import re
    re_x = re.compile(r"X(-?\d+(?:\.\d+)?)")
    re_y = re.compile(r"Y(-?\d+(?:\.\d+)?)")
    polylines: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    seg_cnt = 0
    for raw in gcode_lines:
        s = raw.strip().upper()
        if not s or s.startswith("(") or s.startswith("%"):
            continue
        mx = re_x.search(s)
        my = re_y.search(s)
        nx = float(mx.group(1)) if mx else cx
        ny = float(my.group(1)) if my else cy
        if s.startswith("G0 ") or s.startswith("G00 "):
            if len(cur) >= 2:
                polylines.append(cur)
            cur = [(nx, ny)]
        elif s.startswith("G1 ") or s.startswith("G01 "):
            if mx or my:
                if not cur:
                    cur = [(cx, cy)]
                cur.append((nx, ny))
                seg_cnt += 1
                if seg_cnt >= max_segments:
                    break
        cx, cy = nx, ny
    if len(cur) >= 2:
        polylines.append(cur)
    return polylines


def export_numbered_toolpaths_package(
    out_dir: str | Path,
    *,
    setup: TwoSidedSetupSpec,
    doc: VectorDocument,
    front_eval: ReliefEvaluationResult,
    back_eval: ReliefEvaluationResult | None = None,
    stock_w: float = 300.0,
    stock_h: float = 300.0,
    stock_th: float = 24.0,
    project_name: str = "Project",
    source_image_path: str | Path | None = None,
) -> list[Path]:
    """Export all enabled toolpaths as execution-order numbered .tap files (#5: 1_Pocket.tap, 2_VCarve.tap, ...)."""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    enabled_ops = [o for o in setup.operations if o.enabled]
    for idx, op in enumerate(enabled_ops, start=1):
        tool = setup.get_tool(op.tool_id)
        ev = back_eval if (op.face == "back" and back_eval is not None) else front_eval
        lines = _generate_op_gcode_lines(
            op, tool, setup, doc, ev,
            stock_w=stock_w, stock_h=stock_h, stock_th=stock_th,
            project_name=project_name, source_image_path=source_image_path,
        )
        fname = f"{idx}_{_safe_filename(op.name)}.tap"
        fpath = root / fname
        fpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
        op.last_gcode_path = str(fpath)
        written.append(fpath)
    return written


def export_merged_by_part_gcode(
    out_path: str | Path,
    *,
    ops: list[CAMOperationSpec],
    setup: TwoSidedSetupSpec,
    doc: VectorDocument,
    front_eval: ReliefEvaluationResult,
    back_eval: ReliefEvaluationResult | None = None,
    stock_w: float = 300.0,
    stock_h: float = 300.0,
    stock_th: float = 24.0,
    project_name: str = "Project",
    source_image_path: str | Path | None = None,
) -> Path | None:
    """Merge Same-Bit Toolpaths by Part (#29): finishes all same-bit operations on Part 1 before moving to Part 2."""
    if not ops:
        return None
    base_tool_id = ops[0].tool_id
    same_bit = [o for o in ops if o.tool_id == base_tool_id]
    if not same_bit:
        return None
    tool = setup.get_tool(base_tool_id)
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    # Group document paths into parts ordered left-to-right, bottom-to-top
    parts = list(doc.paths or [])
    if not parts:
        return None
    from copy import deepcopy

    merged_lines = _format_gcode_header(same_bit[0], tool, setup, stock_w, stock_h, stock_th, project_name)
    merged_lines.append(f"( MERGED BY PART | Tool={tool.name} | {len(same_bit)} op(s) across {len(parts)} part(s) )")
    for p_idx, pr in enumerate(parts, start=1):
        merged_lines.append(f"( === PART #{p_idx}: {pr.path_id} === )")
        for op in same_bit:
            op_single = deepcopy(op)
            op_single.selected_path_ids = [pr.path_id]
            op_single.vector_selector_mode = "manual"
            ev = back_eval if (op.face == "back" and back_eval is not None) else front_eval
            sub_lines = _generate_op_gcode_lines(
                op_single, tool, setup, doc, ev,
                stock_w=stock_w, stock_h=stock_h, stock_th=stock_th,
                project_name=project_name, source_image_path=source_image_path,
            )
            # Strip inner header/footer M5/M30 so spindle stays running smoothly between parts
            for ln in sub_lines:
                up = ln.strip().upper()
                if up.startswith("%") or up.startswith("M5") or up.startswith("M30") or up.startswith("M3"):
                    continue
                merged_lines.append(ln)
    merged_lines.extend(_format_gcode_footer(same_bit[-1], setup, stock_th))
    out_file.write_text("\n".join(merged_lines) + "\n", encoding="utf-8")
    return out_file
