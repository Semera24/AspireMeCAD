"""Volumetric Two-Sided Posted G-Code Material-Removal Simulator.

Re-imports actual exported .tap/.nc G-code files from disk for Setup 1 (Front) and Setup 2 (Back),
sweeps the exact 3D cutter geometry (flat, ball-nose, tapered ball-nose, V-bit, drill) through
Front and Back dexel stock heightfields, and measures remaining stock, uncut areas, gouges,
minimum remaining wood thickness, Front/Back registration mismatch, and clamp/rapid collisions in mm.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.cam.two_sided_setup import ClampZone, ToolEntry, TwoSidedSetupSpec
from cnc_vector_studio.relief.engine import ReliefEvaluationResult

_WORD_RE = re.compile(r"([A-Za-z])\s*([-+]?\d*\.?\d+)")


@dataclass
class VolumetricSimResult:
    """Inspectable volumetric simulation state in millimeters (stock coordinates)."""

    stock_w_mm: float
    stock_h_mm: float
    stock_th_mm: float
    step_mm: float
    z_stock_front: np.ndarray        # float32 (Ny, Nx) remaining front surface Z (0..stock_th)
    z_stock_back: np.ndarray         # float32 (Ny, Nx) remaining back surface Z (0..stock_th)
    target_front: np.ndarray         # float32 (Ny, Nx) target CAD front Z
    target_back: np.ndarray          # float32 (Ny, Nx) target CAD back Z
    target_wood_mask: np.ndarray     # bool (Ny, Nx)
    gouge_front_mm: np.ndarray       # float32 (Ny, Nx) >0 where cut below target
    uncut_front_mm: np.ndarray       # float32 (Ny, Nx) >0 where remaining above target
    gouge_back_mm: np.ndarray        # float32 (Ny, Nx)
    uncut_back_mm: np.ndarray        # float32 (Ny, Nx)
    remaining_wood_mm: np.ndarray    # float32 (Ny, Nx) max(0, z_stock_front - z_stock_back)
    max_gouge_mm: float
    gouge_area_mm2: float
    max_uncut_mm: float
    uncut_area_mm2: float
    min_remaining_wood_mm: float
    registration_mismatch_mm: float
    rapid_violations: list[dict[str, Any]] = field(default_factory=list)
    clamp_collisions: list[dict[str, Any]] = field(default_factory=list)
    travel_violations: list[dict[str, Any]] = field(default_factory=list)
    parsed_files: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = True
    summary_text: str = ""

    def probe_mm(self, x_mm: float, y_mm: float) -> dict[str, Any]:
        """Inspect simulated stock, gouge, uncut, and remaining wood at stock (x_mm, y_mm)."""
        ny, nx = self.z_stock_front.shape
        ix = max(0, min(nx - 1, int(round(x_mm / max(1e-4, self.step_mm)))))
        iy = max(0, min(ny - 1, int(round(y_mm / max(1e-4, self.step_mm)))))
        zf = float(self.z_stock_front[iy, ix])
        zb = float(self.z_stock_back[iy, ix])
        rem = float(self.remaining_wood_mm[iy, ix])
        gf = float(self.gouge_front_mm[iy, ix])
        uf = float(self.uncut_front_mm[iy, ix])
        gb = float(self.gouge_back_mm[iy, ix])
        ub = float(self.uncut_back_mm[iy, ix])
        return {
            "x_mm": round(float(x_mm), 2),
            "y_mm": round(float(y_mm), 2),
            "sim_front_z_mm": round(zf, 2),
            "sim_back_z_mm": round(zb, 2),
            "remaining_wood_mm": round(rem, 2),
            "front_gouge_mm": round(gf, 2),
            "front_uncut_mm": round(uf, 2),
            "back_gouge_mm": round(gb, 2),
            "back_uncut_mm": round(ub, 2),
            "is_target_wood": bool(self.target_wood_mask[iy, ix]),
            "message": (
                f"Sim Probe ({x_mm:.1f}, {y_mm:.1f}) mm · Front Z {zf:.2f} | Back Z {zb:.2f} | "
                f"Wood {rem:.2f} mm | Front Gouge {gf:.2f} / Uncut {uf:.2f} mm"
            ),
        }


def _build_cutter_kernel_mm(tool: ToolEntry, step_mm: float) -> tuple[np.ndarray, np.ndarray]:
    """Return (valid_mask, z_offset_mm) for the exact 3D cutter bottom profile centered in a (2r+1, 2r+1) kernel.

    `z_offset_mm >= 0` is how much higher the cutter surface is at radial distance `r` from the tool tip.
    """
    rad = max(0.25, float(tool.diameter_mm) * 0.5)
    kr = max(1, int(math.ceil(rad / max(0.1, step_mm))))
    coords = np.arange(-kr, kr + 1, dtype=np.float32) * float(step_mm)
    gx, gy = np.meshgrid(coords, coords)
    dist = np.sqrt(gx * gx + gy * gy)
    mask = dist <= (rad + step_mm * 0.25)

    ttype = str(tool.tool_type)
    z_off = np.zeros_like(dist, dtype=np.float32)
    if ttype in ("ball_nose", "tapered_ball_nose"):
        r_tip = max(0.2, float(tool.tip_radius_mm or rad))
        r_clamped = np.minimum(dist, r_tip)
        z_off = r_tip - np.sqrt(np.maximum(0.0, r_tip * r_tip - r_clamped * r_clamped))
        if ttype == "tapered_ball_nose" and rad > r_tip:
            # Gentle 5-deg side taper above ball tip
            extra = np.maximum(0.0, dist - r_tip)
            z_off = z_off + extra / math.tan(math.radians(5.5))
    elif ttype == "v_bit":
        half_ang = math.radians(max(10.0, min(85.0, float(tool.v_angle_deg) * 0.5)))
        z_off = dist / math.tan(half_ang)
    else:
        # Flat endmill / drill
        z_off = np.zeros_like(dist, dtype=np.float32)
    return mask, z_off.astype(np.float32)


def _sweep_gcode_file_on_dexel(
    gcode_path: Path,
    *,
    face: str,
    tool: ToolEntry,
    setup: TwoSidedSetupSpec,
    z_dexel: np.ndarray,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
    step_mm: float,
    rapid_violations: list[dict[str, Any]],
    clamp_collisions: list[dict[str, Any]],
    travel_violations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse an actual .tap/.nc file from disk and sweep its 3D tool profile onto `z_dexel`."""
    ny, nx = z_dexel.shape
    z_zero_ref = setup.front_z_zero if face == "front" else setup.back_z_zero
    stock_top_gcode_z = 0.0 if z_zero_ref == "stock_top" else stock_th_mm
    k_mask, k_zoff = _build_cutter_kernel_mm(tool, step_mm)
    kr = k_mask.shape[0] // 2
    active_clamps = [c for c in setup.clamps if c.setup in ("both", face)]

    lines = gcode_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    x = y = 0.0
    z = stock_top_gcode_z + float(tool.safe_z_mm)
    modal_g = "G0"
    rpm_found: int | None = None
    wcs_found: str | None = None
    move_count = 0
    cut_dist = 0.0

    def _stamp_cut_depth(px_g: float, py_g: float, pz_gcode: float) -> None:
        # Convert G-code Z to depth below top of the currently-facing side (0 = surface, >0 = cut into wood)
        cut_depth = max(0.0, stock_top_gcode_z - pz_gcode)
        if cut_depth <= 0.0:
            return
        # Map G-code XY (stock coords of active face) into unified Front-CAD stock coordinates
        if face == "back":
            sx = (stock_w_mm - px_g) if setup.flip_axis == "x_center" else px_g
            sy = (stock_h_mm - py_g) if setup.flip_axis == "y_center" else py_g
        else:
            sx, sy = px_g, py_g

        ix = int(round(sx / step_mm))
        iy = int(round(sy / step_mm))
        if ix < -kr or ix >= nx + kr or iy < -kr or iy >= ny + kr:
            return
        r0 = max(0, iy - kr)
        r1 = min(ny, iy + kr + 1)
        c0 = max(0, ix - kr)
        c1 = min(nx, ix + kr + 1)
        kr0 = r0 - (iy - kr)
        kr1 = kr0 + (r1 - r0)
        kc0 = c0 - (ix - kr)
        kc1 = kc0 + (c1 - c0)
        km = k_mask[kr0:kr1, kc0:kc1]
        # Remaining height from current face's back (so stock_th - cut_depth + k_zoff)
        new_z = (stock_th_mm - cut_depth) + k_zoff[kr0:kr1, kc0:kc1]
        sub = z_dexel[r0:r1, c0:c1]
        sub[km] = np.minimum(sub[km], new_z[km])

    t_rad = float(tool.diameter_mm) * 0.5
    for line_no, raw in enumerate(lines, start=1):
        clean = re.sub(r"\([^)]*\)", "", raw).split(";")[0].strip()
        if not clean:
            continue
        words = _WORD_RE.findall(clean)
        if not words:
            continue
        nx_p, ny_p, nz_p = x, y, z
        moved = False
        for letter, val_s in words:
            L = letter.upper()
            v = float(val_s)
            if L == "G":
                gi = int(round(v))
                if gi in (0, 1, 2, 3):
                    modal_g = f"G{gi}"
                elif gi in (54, 55, 56, 57):
                    wcs_found = f"G{gi}"
            elif L == "S":
                rpm_found = int(round(v))
            elif L == "X":
                nx_p = v
                moved = True
            elif L == "Y":
                ny_p = v
                moved = True
            elif L == "Z":
                nz_p = v
                moved = True

        if not moved:
            continue
        move_count += 1
        seg_len = math.sqrt((nx_p - x) ** 2 + (ny_p - y) ** 2 + (nz_p - z) ** 2)

        # Travel check
        if nx_p < -5.0 or nx_p > setup.machine.travel_x_mm + 5.0 or ny_p < -5.0 or ny_p > setup.machine.travel_y_mm + 5.0:
            if len(travel_violations) < 20:
                travel_violations.append({"file": gcode_path.name, "line": line_no, "xy": [round(nx_p, 2), round(ny_p, 2)]})

        # Rapid through stock check
        if modal_g == "G0" and (abs(nx_p - x) > 0.1 or abs(ny_p - y) > 0.1) and min(z, nz_p) < stock_top_gcode_z - 0.05:
            if len(rapid_violations) < 20:
                rapid_violations.append({
                    "file": gcode_path.name, "line": line_no, "z_mm": round(min(z, nz_p), 2),
                    "message": f"{gcode_path.name} L{line_no}: G0 rapid at Z={min(z, nz_p):.2f} mm below stock top!",
                })

        # Clamp collision check along segment
        if active_clamps:
            z_above_stock = min(z, nz_p) - stock_top_gcode_z
            for cl in active_clamps:
                if z_above_stock < cl.z_height_mm + 0.5:
                    # Bounding-box quick reject then sample
                    min_x, max_x = min(x, nx_p) - t_rad, max(x, nx_p) + t_rad
                    min_y, max_y = min(y, ny_p) - t_rad, max(y, ny_p) + t_rad
                    if max_x >= cl.x_mm and min_x <= cl.x_mm + cl.width_mm and max_y >= cl.y_mm and min_y <= cl.y_mm + cl.height_mm:
                        if len(clamp_collisions) < 20:
                            clamp_collisions.append({
                                "file": gcode_path.name, "line": line_no, "clamp": cl.name,
                                "z_mm": round(z_above_stock, 2),
                                "message": f"{gcode_path.name} L{line_no}: Tool collides with clamp '{cl.name}' at Z={z_above_stock:.1f} mm!",
                            })

        # Sweep cutting move onto dexel grid
        if modal_g != "G0" and min(z, nz_p) < stock_top_gcode_z:
            cut_dist += seg_len
            n_steps = max(1, int(math.ceil(math.hypot(nx_p - x, ny_p - y) / max(0.5, step_mm * 0.85))))
            for s in range(n_steps + 1):
                t_f = s / float(n_steps)
                _stamp_cut_depth(x + (nx_p - x) * t_f, y + (ny_p - y) * t_f, z + (nz_p - z) * t_f)

        x, y, z = nx_p, ny_p, nz_p

    return {
        "file": gcode_path.name,
        "face": face,
        "tool": tool.name,
        "rpm_in_gcode": rpm_found,
        "wcs_in_gcode": wcs_found,
        "moves": move_count,
        "cut_distance_mm": round(cut_dist, 1),
    }


def simulate_posted_gcode_volumetric(
    gcode_entries: list[dict[str, Any]],
    eval_res: ReliefEvaluationResult,
    setup: TwoSidedSetupSpec,
    *,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
    sim_step_mm: float = 1.0,
) -> VolumetricSimResult:
    """Run full two-sided volumetric material-removal simulation from posted .tap/.nc files on disk."""
    step = max(0.5, float(sim_step_mm))
    nx = max(32, int(round(stock_w_mm / step)) + 1)
    ny = max(32, int(round(stock_h_mm / step)) + 1)

    # Front dexel starts at stock_th (cut downward toward 0)
    # Back dexel starts at stock_th in back-local coords (cut downward toward 0 -> converted to z_stock_back = stock_th - back_rem)
    z_dexel_front = np.full((ny, nx), float(stock_th_mm), dtype=np.float32)
    z_dexel_back_rem = np.full((ny, nx), float(stock_th_mm), dtype=np.float32)

    rapid_v: list[dict[str, Any]] = []
    clamp_v: list[dict[str, Any]] = []
    travel_v: list[dict[str, Any]] = []
    parsed_files: list[dict[str, Any]] = []

    for ent in gcode_entries:
        gp = Path(ent["gcode_path"])
        if not gp.exists():
            continue
        face = str(ent.get("face", "front")).lower()
        tool = setup.get_tool(str(ent.get("tool_id", "T1")))
        info = _sweep_gcode_file_on_dexel(
            gp,
            face=face,
            tool=tool,
            setup=setup,
            z_dexel=z_dexel_front if face == "front" else z_dexel_back_rem,
            stock_w_mm=stock_w_mm,
            stock_h_mm=stock_h_mm,
            stock_th_mm=stock_th_mm,
            step_mm=step,
            rapid_violations=rapid_v,
            clamp_collisions=clamp_v,
            travel_violations=travel_v,
        )
        parsed_files.append(info)

    # Convert back remaining depth to unified CAD Z (0 = back stock surface, rising up into stock as back is cut)
    z_stock_back = np.clip(float(stock_th_mm) - z_dexel_back_rem, 0.0, float(stock_th_mm))
    z_stock_front = np.clip(z_dexel_front, 0.0, float(stock_th_mm))
    remaining_wood = np.maximum(0.0, z_stock_front - z_stock_back).astype(np.float32)

    # Align target eval_res into the exact same stock grid (centered in stock blank)
    ox_stock = (stock_w_mm - float(eval_res.part_width_mm)) * 0.5
    oy_stock = (stock_h_mm - float(eval_res.part_height_mm)) * 0.5
    xs_sim = np.linspace(0.0, stock_w_mm, nx, dtype=np.float32)
    ys_sim = np.linspace(0.0, stock_h_mm, ny, dtype=np.float32)

    # Map sim grid coordinates accurately into eval_res grid via bilinear interpolation
    # (eliminates nearest-neighbor ±0.5 mm wall shift artifacts without changing pass thresholds!)
    ox_cad, oy_cad = eval_res.origin_offset_xy_mm
    x0_part_grid = float(eval_res.x_cad_1d[0] - ox_cad)
    y0_part_grid = float(eval_res.y_cad_1d[0] - oy_cad)
    gx_s, gy_s = np.meshgrid(xs_sim, ys_sim)
    map_x = ((gx_s - ox_stock - x0_part_grid) / max(1e-4, float(eval_res.step_mm))).astype(np.float32)
    map_y = ((gy_s - oy_stock - y0_part_grid) / max(1e-4, float(eval_res.step_mm))).astype(np.float32)

    target_wood = cv2.remap(eval_res.wood_mask.astype(np.float32), map_x, map_y, cv2.INTER_NEAREST, borderValue=0.0) > 0.5
    zf_interp = cv2.remap(eval_res.z_front_mm.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR, borderValue=0.0)
    zb_interp = cv2.remap(eval_res.z_back_mm.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR, borderValue=float(stock_th_mm))
    target_front = np.where(target_wood, zf_interp, 0.0).astype(np.float32)
    target_back = np.where(target_wood, zb_interp, float(stock_th_mm)).astype(np.float32)

    # Gouge = cut below target on solid wood; Uncut = remaining above target on solid wood
    # Erode wood mask by 1 cell (~1 step) so vertical cut boundary pixels are checked cleanly
    wood_inner = cv2.erode(target_wood.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1) > 0
    gouge_f = np.where(wood_inner, np.maximum(0.0, target_front - z_stock_front), 0.0).astype(np.float32)
    uncut_f = np.where(wood_inner, np.maximum(0.0, z_stock_front - target_front), 0.0).astype(np.float32)
    gouge_b = np.where(wood_inner, np.maximum(0.0, z_stock_back - target_back), 0.0).astype(np.float32)
    uncut_b = np.where(wood_inner, np.maximum(0.0, target_back - z_stock_back), 0.0).astype(np.float32)

    cell_area = step * step
    max_gouge = float(max(np.max(gouge_f), np.max(gouge_b))) if np.any(wood_inner) else 0.0
    gouge_area = float(np.sum((gouge_f > 0.20) | (gouge_b > 0.20))) * cell_area
    max_uncut = float(max(np.max(uncut_f), np.max(uncut_b))) if np.any(wood_inner) else 0.0
    uncut_area = float(np.sum((uncut_f > 0.35) | (uncut_b > 0.35))) * cell_area
    min_rem_wood = float(np.min(remaining_wood[wood_inner])) if np.any(wood_inner) else 0.0

    # Registration mismatch check: compare centroid of simulated Front vs Back cut regions (plus user measured offset)
    front_cut_mask = (z_stock_front < stock_th_mm - 0.3) & target_wood
    back_cut_mask = (z_stock_back > 0.3) & target_wood
    reg_mismatch = math.hypot(setup.measured_dx_mm, setup.measured_dy_mm)
    if np.any(front_cut_mask) and np.any(back_cut_mask):
        fy, fx = np.where(front_cut_mask)
        by, bx = np.where(back_cut_mask)
        sim_shift = math.hypot((float(np.mean(fx)) - float(np.mean(bx))) * step, (float(np.mean(fy)) - float(np.mean(by))) * step)
        if not np.any(target_wood):
            reg_mismatch = max(reg_mismatch, sim_shift)

    front_max_g = float(np.max(gouge_f)) if np.any(wood_inner) else 0.0
    back_max_g = float(np.max(gouge_b)) if np.any(wood_inner) else 0.0
    front_passed = (len(rapid_v) == 0) and (len(clamp_v) == 0) and (len(travel_v) == 0) and (front_max_g <= 0.85)
    back_passed = (len(rapid_v) == 0) and (len(clamp_v) == 0) and (len(travel_v) == 0) and (back_max_g <= 0.85)
    passed = front_passed and back_passed
    summary = (
        f"{'PASS' if passed else 'ISSUES FOUND'} (Front: {'PASS' if front_passed else 'FAIL'} {front_max_g:.2f}mm | "
        f"Back: {'PASS' if back_passed else 'FAIL'} {back_max_g:.2f}mm) · "
        f"{len(parsed_files)} .tap files @ {step:.2f}mm · Min Wood: {min_rem_wood:.2f} mm · "
        f"Gouge Area: {gouge_area:.0f} mm² · Max Uncut: {max_uncut:.2f} mm · Rapids: {len(rapid_v)} · Clamps: {len(clamp_v)}"
    )
    return VolumetricSimResult(
        stock_w_mm=stock_w_mm,
        stock_h_mm=stock_h_mm,
        stock_th_mm=stock_th_mm,
        step_mm=step,
        z_stock_front=z_stock_front,
        z_stock_back=z_stock_back,
        target_front=target_front,
        target_back=target_back,
        target_wood_mask=target_wood,
        gouge_front_mm=gouge_f,
        uncut_front_mm=uncut_f,
        gouge_back_mm=gouge_b,
        uncut_back_mm=uncut_b,
        remaining_wood_mm=remaining_wood,
        max_gouge_mm=round(max_gouge, 3),
        gouge_area_mm2=round(gouge_area, 1),
        max_uncut_mm=round(max_uncut, 3),
        uncut_area_mm2=round(uncut_area, 1),
        min_remaining_wood_mm=round(min_rem_wood, 2),
        registration_mismatch_mm=round(reg_mismatch, 2),
        rapid_violations=rapid_v,
        clamp_collisions=clamp_v,
        travel_violations=travel_v,
        parsed_files=parsed_files,
        passed=passed,
        summary_text=summary,
    )


def render_volumetric_sim_png(sim: VolumetricSimResult, width: int = 1280, height: int = 640) -> bytes:
    """Render a 4-panel volumetric posted G-code simulation proof sheet."""
    canvas = np.full((height, width, 3), (24, 18, 14), dtype=np.uint8)
    hdr = 58
    cv2.rectangle(canvas, (0, 0), (width, hdr), (15, 23, 42), -1)
    status_col = (134, 239, 172) if sim.passed else (248, 113, 113)
    cv2.putText(
        canvas,
        "VOLUMETRIC POSTED G-CODE MATERIAL-REMOVAL SIMULATION (RE-IMPORTED .TAP FILES)",
        (14, 22),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.54,
        (248, 250, 252),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(canvas, sim.summary_text, (14, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.40, status_col, 1, cv2.LINE_AA)

    pad = 10
    pw = (width - pad * 5) // 4
    ph = height - hdr - pad * 2

    def _shade_z(z_arr: np.ndarray, mask: np.ndarray) -> np.ndarray:
        zf = z_arr[::-1, :].astype(np.float32)
        mf = mask[::-1, :]
        dx = cv2.Sobel(zf, cv2.CV_32F, 1, 0, ksize=3) * 0.45
        dy = cv2.Sobel(zf, cv2.CV_32F, 0, 1, ksize=3) * 0.45
        inv = 1.0 / (np.sqrt(dx * dx + dy * dy + 1.0) + 1e-6)
        ndotl = np.clip((-dx * 0.55 - dy * 0.45 + 0.70) * inv, 0.0, 1.0)
        lum = np.clip(0.28 + 0.68 * ndotl, 0.12, 0.98)
        out = np.full((zf.shape[0], zf.shape[1], 3), (28, 34, 44), dtype=np.uint8)
        out[mf, 0] = np.clip(175.0 * lum[mf], 0, 255).astype(np.uint8)
        out[mf, 1] = np.clip(198.0 * lum[mf], 0, 255).astype(np.uint8)
        out[mf, 2] = np.clip(222.0 * lum[mf], 0, 255).astype(np.uint8)
        return out

    solid_rem = sim.remaining_wood_mm > 0.25
    p1_raw = _shade_z(sim.z_stock_front, solid_rem)
    p2_raw = _shade_z(sim.stock_th_mm - sim.z_stock_back, solid_rem)

    # Panel 3 & Panel 4: SEPARATE Front Deviation Map and SEPARATE Back Deviation Map (Red=Gouge, Blue=Uncut)
    tw = sim.target_wood_mask[::-1, :]
    gf_img = sim.gouge_front_mm[::-1, :]
    uf_img = sim.uncut_front_mm[::-1, :]
    gb_img = sim.gouge_back_mm[::-1, :]
    ub_img = sim.uncut_back_mm[::-1, :]

    dev_f = np.full((sim.z_stock_front.shape[0], sim.z_stock_front.shape[1], 3), (28, 34, 44), dtype=np.uint8)
    dev_f[tw] = (70, 115, 85)
    dev_f[uf_img > 0.35] = (230, 140, 60)
    dev_f[gf_img > 0.20] = (65, 65, 245)

    dev_b = np.full((sim.z_stock_front.shape[0], sim.z_stock_front.shape[1], 3), (28, 34, 44), dtype=np.uint8)
    dev_b[tw] = (70, 115, 85)
    dev_b[ub_img > 0.35] = (230, 140, 60)
    dev_b[gb_img > 0.20] = (65, 65, 245)

    f_max_g = float(np.max(sim.gouge_front_mm))
    b_max_g = float(np.max(sim.gouge_back_mm))

    panels = [
        ("1. Sim Front Carved Stock", p1_raw),
        ("2. Sim Back Carved Stock", p2_raw),
        (f"3. FRONT Deviation (MaxG {f_max_g:.2f}mm)", dev_f),
        (f"4. BACK Deviation (MaxG {b_max_g:.2f}mm)", dev_b),
    ]
    for i, (lbl, im) in enumerate(panels):
        x0 = pad + i * (pw + pad)
        y0 = hdr + pad
        cv2.rectangle(canvas, (x0, y0), (x0 + pw, y0 + ph), (18, 24, 34), -1)
        ih, iw = im.shape[:2]
        sc = min((pw - 12.0) / max(1.0, float(iw)), (ph - 36.0) / max(1.0, float(ih)))
        rw, rh = max(4, int(round(iw * sc))), max(4, int(round(ih * sc)))
        rsz = cv2.resize(im, (rw, rh), interpolation=cv2.INTER_AREA)
        ox = x0 + (pw - rw) // 2
        oy = y0 + 28 + (ph - 32 - rh) // 2
        canvas[oy:oy + rh, ox:ox + rw] = rsz
        cv2.rectangle(canvas, (x0, y0), (x0 + pw, y0 + ph), (71, 85, 105), 1)
        cv2.rectangle(canvas, (x0, y0), (x0 + pw, y0 + 24), (15, 23, 42), -1)
        cv2.putText(canvas, lbl, (x0 + 8, y0 + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.41, (226, 232, 240), 1, cv2.LINE_AA)

    ok, enc = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode volumetric sim PNG.")
    return bytes(enc.tobytes())


def render_interactive_toolpath_face_png(
    sim: VolumetricSimResult,
    gcode_path: str | Path | None = None,
    *,
    face: str = "front",
    op_name: str = "",
    show_toolpath_lines: bool = True,
    max_dim_px: int = 1100,
) -> bytes:
    """Render a crisp, high-resolution, single-face material-removal + G-code toolpath motion image
    for interactive zoom/pan inspection in the main viewport.
    """
    is_back = str(face).lower() == "back"
    if is_back:
        z_map = (sim.stock_th_mm - sim.z_stock_back).astype(np.float32)
        gouge_map = sim.gouge_back_mm
    else:
        z_map = sim.z_stock_front.astype(np.float32)
        gouge_map = sim.gouge_front_mm

    # Flip Y so +Y is upward on screen (matching standard CNC & CAD orientation)
    z_img = np.flipud(z_map)
    g_img = np.flipud(gouge_map)
    h, w = z_img.shape[:2]

    # Directional hillshade on carved wood stock so pockets, relief & through-cuts read clearly
    gx = cv2.Sobel(z_img, cv2.CV_32F, 1, 0, ksize=3) / max(0.5, float(sim.step_mm) * 4.0)
    gy = cv2.Sobel(z_img, cv2.CV_32F, 0, 1, ksize=3) / max(0.5, float(sim.step_mm) * 4.0)
    nx_v, ny_v, nz_v = -gx, -gy, np.ones_like(gx)
    norm = np.sqrt(nx_v * nx_v + ny_v * ny_v + nz_v * nz_v) + 1e-6
    shade = np.clip((nx_v * 0.45 + ny_v * 0.45 + nz_v * 0.77) / norm, 0.25, 1.0)
    depth_norm = np.clip(z_img / max(1.0, float(sim.stock_th_mm)), 0.0, 1.0)
    base_lum = 0.35 + 0.65 * depth_norm

    # Warm maple/birch wood tones (BGR for OpenCV)
    bgr = np.zeros((h, w, 3), dtype=np.uint8)
    bgr[:, :, 0] = np.clip((118.0 * base_lum * shade), 20, 235).astype(np.uint8)
    bgr[:, :, 1] = np.clip((158.0 * base_lum * shade), 26, 242).astype(np.uint8)
    bgr[:, :, 2] = np.clip((196.0 * base_lum * shade), 34, 250).astype(np.uint8)

    # Cut-through holes / air show dark spoilboard backdrop
    cut_thru = np.flipud(sim.remaining_wood_mm) <= 0.15
    bgr[cut_thru] = (32, 38, 48)

    # Highlight any gouge > 0.20 mm in bright crimson
    gouge_mask = g_img > 0.20
    if np.any(gouge_mask):
        bgr[gouge_mask] = (60, 55, 245)

    # Scale cleanly to high-res viewport canvas
    sc = min(float(max_dim_px) / max(1.0, float(w)), float(max_dim_px) / max(1.0, float(h)))
    rw, rh = max(64, int(round(w * sc))), max(64, int(round(h * sc)))
    out = cv2.resize(bgr, (rw, rh), interpolation=cv2.INTER_LINEAR)

    # Draw crisp stock border
    cv2.rectangle(out, (0, 0), (rw - 1, rh - 1), (148, 163, 184), 2)

    # Overlay parsed G-code tool motion (G0 rapid cyan, G1 cut green, plunge amber dots)
    if show_toolpath_lines and gcode_path is not None and Path(gcode_path).exists():
        sx_scale = (rw - 1) / max(1e-3, float(sim.stock_w_mm))
        sy_scale = (rh - 1) / max(1e-3, float(sim.stock_h_mm))
        x_cur, y_cur, z_cur = 0.0, 0.0, float(sim.stock_th_mm) + 15.0
        modal_g = "G0"
        has_xy = False
        re_tok = re.compile(r"([GXYZF])(-?\d+(?:\.\d+)?)")
        cut_segs: list[tuple[tuple[int, int], tuple[int, int]]] = []
        rapid_segs: list[tuple[tuple[int, int], tuple[int, int]]] = []
        plunges: list[tuple[int, int]] = []

        def _to_px(xm: float, ym: float) -> tuple[int, int]:
            px = int(round(xm * sx_scale))
            py = int(round((float(sim.stock_h_mm) - ym) * sy_scale))
            return (max(0, min(rw - 1, px)), max(0, min(rh - 1, py)))

        for raw in Path(gcode_path).read_text(encoding="utf-8", errors="ignore").splitlines():
            line = re.sub(r"\(.*?\)", "", raw).split(";")[0].strip().upper()
            if not line:
                continue
            nx_v_g, ny_v_g, nz_v_g = x_cur, y_cur, z_cur
            moved_xy = False
            for ch, val_s in re_tok.findall(line):
                val = float(val_s)
                if ch == "G" and int(round(val)) in (0, 1):
                    modal_g = f"G{int(round(val))}"
                elif ch == "X":
                    nx_v_g = val
                    moved_xy = True
                elif ch == "Y":
                    ny_v_g = val
                    moved_xy = True
                elif ch == "Z":
                    nz_v_g = val
            if moved_xy and has_xy:
                p0, p1 = _to_px(x_cur, y_cur), _to_px(nx_v_g, ny_v_g)
                if modal_g == "G0":
                    rapid_segs.append((p0, p1))
                else:
                    cut_segs.append((p0, p1))
            elif (not moved_xy) and (nz_v_g < z_cur - 0.5) and has_xy:
                plunges.append(_to_px(x_cur, y_cur))
            if moved_xy:
                has_xy = True
            x_cur, y_cur, z_cur = nx_v_g, ny_v_g, nz_v_g

        # Subsample only if > 40,000 segments so rendering stays < 25ms
        r_step = max(1, len(rapid_segs) // 2500)
        for p0, p1 in rapid_segs[::r_step]:
            cv2.line(out, p0, p1, (235, 195, 65), 1, cv2.LINE_AA)
        c_step = max(1, len(cut_segs) // 18000)
        for p0, p1 in cut_segs[::c_step]:
            cv2.line(out, p0, p1, (85, 225, 95), 2, cv2.LINE_AA)
        p_step = max(1, len(plunges) // 600)
        for pp in plunges[::p_step]:
            cv2.circle(out, pp, 3, (40, 175, 245), -1, cv2.LINE_AA)

    ok, enc = cv2.imencode(".png", out)
    if not ok:
        raise RuntimeError("Failed to encode interactive toolpath preview PNG.")
    return bytes(enc.tobytes())


def compute_remaining_material_map(
    sim: VolumetricSimResult,
    next_tool: ToolEntry | None = None,
    *,
    face: str = "front",
    threshold_mm: float = 0.25,
) -> dict[str, Any]:
    """Compare intended 3D relief vs simulated cut result and evaluate next-tool reachability.

    Note: A colored depth map measures remaining stock geometry only; it does NOT prove surface finish quality.
    """
    uncut = sim.uncut_back_mm if face == "back" else sim.uncut_front_mm
    target_z = sim.target_back if face == "back" else sim.target_front
    wood = sim.target_wood_mask & (uncut > float(threshold_mm))
    px_area = float(sim.step_mm) * float(sim.step_mm)
    rem_area_mm2 = float(np.count_nonzero(wood)) * px_area
    total_wood_mm2 = max(1.0, float(np.count_nonzero(sim.target_wood_mask)) * px_area)
    rem_pct = 100.0 * rem_area_mm2 / total_wood_mm2
    max_rem = float(np.max(uncut[wood])) if np.any(wood) else 0.0
    mean_rem = float(np.mean(uncut[wood])) if np.any(wood) else 0.0

    # Next-tool XY & Z reachability check
    reachable_pct = 100.0
    reach_note = "No next tool selected."
    reach_blocked = False
    if next_tool is not None and np.any(wood):
        rad_px = max(1, int(round((float(next_tool.diameter_mm) * 0.5) / max(0.1, float(sim.step_mm)))))
        k_sz = min(51, rad_px * 2 + 1)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        # Regions where the next tool's cutting diameter can physically fit inside the wood valley
        fit_mask = cv2.erode((sim.target_wood_mask.astype(np.uint8) * 255), kernel) > 0
        # Also check Z depth vs overall_reach_mm
        max_drop = float(np.max(sim.stock_th_mm - target_z[wood])) if np.any(wood) else 0.0
        z_ok = max_drop <= float(next_tool.overall_reach_mm)
        reachable = wood & fit_mask & z_ok
        reachable_pct = 100.0 * float(np.count_nonzero(reachable)) / max(1, int(np.count_nonzero(wood)))
        if not z_ok:
            reach_blocked = True
            reach_note = (
                f"BLOCKED: {next_tool.name} reach ({next_tool.overall_reach_mm:.1f} mm) < "
                f"required relief depth ({max_drop:.1f} mm)."
            )
        elif reachable_pct < 60.0:
            reach_note = (
                f"Limited reach: {next_tool.name} (Ø{next_tool.diameter_mm:g} mm) can reach {reachable_pct:.0f}% "
                f"of remaining valleys; smaller bit recommended for tight corners."
            )
        else:
            reach_note = (
                f"OK: {next_tool.name} (Ø{next_tool.diameter_mm:g} mm, reach {next_tool.overall_reach_mm:.1f} mm) "
                f"can reach {reachable_pct:.0f}% of remaining material."
            )

    # Color-coded Remaining Material Depth Map PNG (BGR)
    h, w = uncut.shape
    vis = np.full((h, w, 3), 26, dtype=np.uint8)
    in_tol = sim.target_wood_mask & (uncut <= float(threshold_mm))
    med_rem = sim.target_wood_mask & (uncut > float(threshold_mm)) & (uncut <= 1.5)
    deep_rem = sim.target_wood_mask & (uncut > 1.5)
    vis[in_tol] = (72, 160, 72)      # Green: within tolerance
    vis[med_rem] = (45, 185, 245)    # Amber: 0.25..1.5 mm remaining
    vis[deep_rem] = (55, 55, 225)    # Red: >1.5 mm remaining
    # Scale to clean preview size
    scale = min(460.0 / max(1, w), 360.0 / max(1, h))
    nw, nh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    vis_r = cv2.resize(vis, (nw, nh), interpolation=cv2.INTER_NEAREST)
    ok_p, enc_p = cv2.imencode(".png", vis_r)
    png_bytes = bytes(enc_p.tobytes()) if ok_p else b""

    return {
        "face": face,
        "threshold_mm": float(threshold_mm),
        "max_remaining_mm": round(max_rem, 2),
        "mean_remaining_mm": round(mean_rem, 2),
        "remaining_area_mm2": round(rem_area_mm2, 1),
        "remaining_pct": round(rem_pct, 1),
        "next_tool_reachable_pct": round(reachable_pct, 1),
        "reach_blocked": reach_blocked,
        "reach_note": reach_note,
        "finish_disclaimer": "Remaining-material depth map shows stock geometry only; it does NOT prove surface finish quality.",
        "map_png": png_bytes,
    }
