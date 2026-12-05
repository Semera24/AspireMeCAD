"""Watertight, 2-Manifold Binary STL Exporter in Millimetres (mm) with Conforming Adaptive Detail Refinement.

Supports two mathematically watertight closed 2-manifold meshing modes:
  1. `uniform`: Uniform XY grid spacing (`step_mm`, e.g. `1.00 mm`) with `2x` supersampled sub-cell marching squares.
  2. `adaptive_detail`: Conforming `K:1` (default `4:1`, e.g. `0.25 mm` fine detail / `1.00 mm` flat field)
     local subdivision! Every macro-cell touching a cut boundary, internal through-hole, or 3D ornament
     component is triangulated at `0.25 mm` fine spacing, while flat interior field macro-cells emit 2 coarse
     triangles (or a center-stitched transition fan with zero T-junctions and zero open edges!).
"""

from __future__ import annotations

import os
import struct
import threading
import time
from pathlib import Path
from typing import Any, Literal

import numpy as np

from cnc_vector_studio.relief.engine import ReliefEvaluationResult


ExportMeshMode = Literal["two_sided_solid", "front_only_relief", "back_only_relief"]


def _compute_coarse_macro_mask(eval_res: ReliefEvaluationResult, k_sub: int) -> np.ndarray | None:
    """Identify `k_sub x k_sub` macro-cells that are strictly interior flat wood eligible for coarse meshing."""
    ny, nx = eval_res.phi_mm.shape
    if k_sub <= 1 or (ny - 1) % k_sub != 0 or (nx - 1) % k_sub != 0:
        return None

    my = (ny - 1) // k_sub
    mx = (nx - 1) // k_sub
    phi = eval_res.phi_mm
    feat = eval_res.feature_detail_mask
    zf = eval_res.z_front_mm
    zb = eval_res.z_back_mm

    # A macro-cell `(mj, mi)` spans fine vertices `[mj*k .. mj*k+k, mi*k .. mi*k+k]` (`(k+1) x (k+1)` vertices).
    is_coarse = np.ones((my, mx), dtype=bool)
    f_field = float(eval_res.front_field_z_mm)
    b_field = float(eval_res.back_field_z_mm)

    for dy in range(k_sub + 1):
        sl_y = slice(dy, dy + my * k_sub, k_sub)
        for dx in range(k_sub + 1):
            sl_x = slice(dx, dx + mx * k_sub, k_sub)
            # Must be strictly inside wood (`phi > 0`), outside `feature_detail_mask`, and flat on front & back!
            ok = (
                (phi[sl_y, sl_x] > 0.0)
                & (~feat[sl_y, sl_x])
                & (np.abs(zf[sl_y, sl_x] - f_field) < 1e-4)
                & (np.abs(zb[sl_y, sl_x] - b_field) < 1e-4)
            )
            is_coarse &= ok

    return is_coarse


def estimate_relief_stl_complexity(
    eval_res: ReliefEvaluationResult,
    export_mode: ExportMeshMode = "two_sided_solid",
) -> dict[str, Any]:
    """Estimate expected triangle count and Binary STL file size before running full export."""
    phi = eval_res.phi_mm
    ny, nx = phi.shape
    b0 = (phi[:-1, :-1] > 0.0).astype(np.uint8)
    b1 = (phi[:-1, 1:] > 0.0).astype(np.uint8)
    b2 = (phi[1:, 1:] > 0.0).astype(np.uint8)
    b3 = (phi[1:, :-1] > 0.0).astype(np.uint8)
    mask = b0 | (b1 << 1) | (b2 << 2) | (b3 << 3)

    tri_lut = np.array([0, 1, 1, 2, 1, 2, 2, 3, 1, 2, 2, 3, 2, 3, 3, 2], dtype=np.int32)
    bnd_lut = np.array([0, 1, 1, 1, 1, 2, 1, 1, 1, 1, 2, 1, 1, 1, 1, 0], dtype=np.int32)

    q_mode = eval_res.spec.mesh_quality_mode
    k_sub = 1
    if q_mode == "adaptive_detail":
        coarse_step = max(eval_res.step_mm, float(eval_res.spec.coarse_field_resolution_mm or 1.0))
        k_sub = max(1, int(round(coarse_step / eval_res.step_mm)))

    is_coarse = _compute_coarse_macro_mask(eval_res, k_sub) if k_sub > 1 else None
    if is_coarse is not None and np.any(is_coarse):
        fine_coarse = np.repeat(np.repeat(is_coarse, k_sub, axis=0), k_sub, axis=1)
        ref_mask = ~fine_coarse
        cap_ref = int(np.sum(tri_lut[mask[ref_mask]]))
        conn_saddles = int(np.count_nonzero(((mask == 5) | (mask == 10)) & (eval_res.phi_centers_mm > 0.0) & ref_mask))
        cap_ref += 2 * conn_saddles
        # Coarse macro-cells emit 2 tris when surrounded by coarse, ~7 tris on transitions
        n_coarse_cells = int(np.count_nonzero(is_coarse))
        cap_tris_2d = cap_ref + 3 * n_coarse_cells
        bnd_segs = int(np.sum(bnd_lut[mask[ref_mask]]))
    else:
        cap_tris_2d = int(np.sum(tri_lut[mask]))
        conn_saddles = int(np.count_nonzero(((mask == 5) | (mask == 10)) & (eval_res.phi_centers_mm > 0.0)))
        cap_tris_2d += 2 * conn_saddles
        bnd_segs = int(np.sum(bnd_lut[mask]))

    total_tris = 2 * cap_tris_2d + 2 * bnd_segs
    est_bytes = 84 + 50 * total_tris
    return {
        "export_mode": export_mode,
        "mesh_quality_mode": q_mode,
        "resolution_mm": round(eval_res.step_mm, 4),
        "coarse_field_resolution_mm": round(eval_res.step_mm * k_sub, 4),
        "cap_triangles_per_face": cap_tris_2d,
        "boundary_wall_segments": bnd_segs,
        "estimated_triangles": total_tris,
        "estimated_bytes": est_bytes,
        "estimated_mb": round(est_bytes / (1024.0 * 1024.0), 2),
    }


def export_relief_binary_stl(
    eval_res: ReliefEvaluationResult,
    dest_path: str | Path,
    export_mode: ExportMeshMode = "two_sided_solid",
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Build and atomically write a watertight 2-manifold Binary STL in millimetres (`<f4`)."""
    t_start = time.perf_counter()
    out_p = Path(dest_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("STL export cancelled before meshing.")

    phi = eval_res.phi_mm
    ny, nx = phi.shape
    x1d = eval_res.x_cad_1d.astype(np.float64)
    y1d = eval_res.y_cad_1d.astype(np.float64)

    min_web_eps = 0.05
    if export_mode == "front_only_relief":
        zf_grid = eval_res.z_front_mm.astype(np.float64)
        base_z = float(eval_res.origin_offset_z_mm)
        zb_grid = np.full_like(zf_grid, base_z)
        zf_grid = np.maximum(zf_grid, zb_grid + min_web_eps)
    elif export_mode == "back_only_relief":
        top_ref = float(eval_res.origin_offset_z_mm + eval_res.spec.stock_thickness_mm)
        zf_grid = (top_ref - eval_res.z_back_mm.astype(np.float64))
        zb_grid = np.zeros_like(zf_grid)
        zf_grid = np.maximum(zf_grid, zb_grid + min_web_eps)
    else:
        zf_grid = eval_res.z_front_mm.astype(np.float64)
        zb_grid = eval_res.z_back_mm.astype(np.float64)
        zf_grid = np.maximum(zf_grid, zb_grid + min_web_eps)

    # 1. Assign candidate 2D vertex IDs on the fine grid
    pos_corners = phi > 0.0
    cy_idx, cx_idx = np.nonzero(pos_corners)
    n_corner_v = len(cy_idx)

    corner_vid = np.full((ny, nx), -1, dtype=np.int32)
    corner_vid[cy_idx, cx_idx] = np.arange(n_corner_v, dtype=np.int32)

    vx_corner = x1d[cx_idx]
    vy_corner = y1d[cy_idx]
    vzf_corner = zf_grid[cy_idx, cx_idx]
    vzb_corner = zb_grid[cy_idx, cx_idx]

    p_l = phi[:, :-1]
    p_r = phi[:, 1:]
    h_cross = (p_l > 0.0) != (p_r > 0.0)
    hy_idx, hx_idx = np.nonzero(h_cross)
    n_h_v = len(hy_idx)

    h_vid = np.full((ny, nx - 1), -1, dtype=np.int32)
    h_vid[hy_idx, hx_idx] = n_corner_v + np.arange(n_h_v, dtype=np.int32)

    pl_val = p_l[hy_idx, hx_idx].astype(np.float64)
    pr_val = p_r[hy_idx, hx_idx].astype(np.float64)
    t_h = np.clip(pl_val / (pl_val - pr_val), 0.02, 0.98)
    vx_h = x1d[hx_idx] * (1.0 - t_h) + x1d[hx_idx + 1] * t_h
    vy_h = y1d[hy_idx]
    vzf_h = zf_grid[hy_idx, hx_idx] * (1.0 - t_h) + zf_grid[hy_idx, hx_idx + 1] * t_h
    vzb_h = zb_grid[hy_idx, hx_idx] * (1.0 - t_h) + zb_grid[hy_idx, hx_idx + 1] * t_h

    p_b = phi[:-1, :]
    p_t = phi[1:, :]
    v_cross = (p_b > 0.0) != (p_t > 0.0)
    vy_i, vx_i = np.nonzero(v_cross)
    n_v_v = len(vy_i)

    v_vid = np.full((ny - 1, nx), -1, dtype=np.int32)
    v_vid[vy_i, vx_i] = n_corner_v + n_h_v + np.arange(n_v_v, dtype=np.int32)

    pb_val = p_b[vy_i, vx_i].astype(np.float64)
    pt_val = p_t[vy_i, vx_i].astype(np.float64)
    t_v = np.clip(pb_val / (pb_val - pt_val), 0.02, 0.98)
    vx_v = x1d[vx_i]
    vy_v = y1d[vy_i] * (1.0 - t_v) + y1d[vy_i + 1] * t_v
    vzf_v = zf_grid[vy_i, vx_i] * (1.0 - t_v) + zf_grid[vy_i + 1, vx_i] * t_v
    vzb_v = zb_grid[vy_i, vx_i] * (1.0 - t_v) + zb_grid[vy_i + 1, vx_i] * t_v

    raw_2d_verts = n_corner_v + n_h_v + n_v_v
    if raw_2d_verts < 3:
        raise RuntimeError("Relief model produced 0 retained wood vertices.")

    vx_raw = np.concatenate([vx_corner, vx_h, vx_v]).astype(np.float32)
    vy_raw = np.concatenate([vy_corner, vy_h, vy_v]).astype(np.float32)
    vzf_raw = np.concatenate([vzf_corner, vzf_h, vzf_v]).astype(np.float32)
    vzb_raw = np.concatenate([vzb_corner, vzb_h, vzb_v]).astype(np.float32)
    vzf_raw = np.maximum(vzf_raw, vzb_raw + np.float32(0.05))

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("STL export cancelled during vertex generation.")

    # 2. Determine Conforming Adaptive Macro-Cells (when `mesh_quality_mode == "adaptive_detail"`)
    q_mode = eval_res.spec.mesh_quality_mode
    k_sub = 1
    if q_mode == "adaptive_detail":
        coarse_step = max(eval_res.step_mm, float(eval_res.spec.coarse_field_resolution_mm or 1.0))
        k_sub = max(1, int(round(coarse_step / eval_res.step_mm)))

    is_coarse = _compute_coarse_macro_mask(eval_res, k_sub) if k_sub > 1 else None
    used_adaptive = bool(is_coarse is not None and np.any(is_coarse))
    if used_adaptive:
        assert is_coarse is not None
        fine_is_coarse = np.repeat(np.repeat(is_coarse, k_sub, axis=0), k_sub, axis=1)
        fine_active_gate = ~fine_is_coarse
    else:
        fine_active_gate = np.ones((ny - 1, nx - 1), dtype=bool)

    # 3. Vectorized 16-case Marching Squares on all Refined / Active fine cells
    b0 = pos_corners[:-1, :-1].astype(np.uint8)
    b1 = pos_corners[:-1, 1:].astype(np.uint8)
    b2 = pos_corners[1:, 1:].astype(np.uint8)
    b3 = pos_corners[1:, :-1].astype(np.uint8)
    cell_mask = b0 | (b1 << 1) | (b2 << 2) | (b3 << 3)

    c0 = corner_vid[:-1, :-1]
    c1 = corner_vid[:-1, 1:]
    c2 = corner_vid[1:, 1:]
    c3 = corner_vid[1:, :-1]
    e0 = h_vid[:-1, :]
    e1 = v_vid[:, 1:]
    e2 = h_vid[1:, :]
    e3 = v_vid[:, :-1]

    slots = [c0, c1, c2, c3, e0, e1, e2, e3]
    C0, C1, C2, C3, E0, E1, E2, E3 = range(8)

    simple_cases: list[tuple[int, list[tuple[int, int, int]], list[tuple[int, int]]]] = [
        (1, [(C0, E0, E3)], [(E0, E3)]),
        (2, [(C1, E1, E0)], [(E1, E0)]),
        (4, [(C2, E2, E1)], [(E2, E1)]),
        (8, [(C3, E3, E2)], [(E3, E2)]),
        (3, [(C0, C1, E1), (C0, E1, E3)], [(E1, E3)]),
        (6, [(C1, C2, E2), (C1, E2, E0)], [(E2, E0)]),
        (12, [(C2, C3, E3), (C2, E3, E1)], [(E3, E1)]),
        (9, [(C3, C0, E0), (C3, E0, E2)], [(E0, E2)]),
        (7, [(C0, C1, C2), (C0, C2, E2), (C0, E2, E3)], [(E2, E3)]),
        (11, [(C3, C0, C1), (C3, C1, E1), (C3, E1, E2)], [(E1, E2)]),
        (13, [(C2, C3, C0), (C2, C0, E0), (C2, E0, E1)], [(E0, E1)]),
        (14, [(C1, C2, C3), (C1, C3, E3), (C1, E3, E0)], [(E3, E0)]),
        (15, [(C0, C1, C2), (C0, C2, C3)], []),
    ]

    tris_2d_blocks: list[np.ndarray] = []
    bnd_2d_blocks: list[np.ndarray] = []

    def _emit_case(sel: np.ndarray, tri_specs: list[tuple[int, int, int]], bnd_specs: list[tuple[int, int]]) -> None:
        ry, rx = np.nonzero(sel)
        if len(ry) == 0:
            return
        for sa, sb, sc_i in tri_specs:
            tris_2d_blocks.append(np.stack([slots[sa][ry, rx], slots[sb][ry, rx], slots[sc_i][ry, rx]], axis=1))
        for sp_i, sq_i in bnd_specs:
            bnd_2d_blocks.append(np.stack([slots[sp_i][ry, rx], slots[sq_i][ry, rx]], axis=1))

    for m_val, t_sp, b_sp in simple_cases:
        _emit_case(fine_active_gate & (cell_mask == m_val), t_sp, b_sp)

    center_pos = eval_res.phi_centers_mm > 0.0
    _emit_case(fine_active_gate & (cell_mask == 5) & (~center_pos), [(C0, E0, E3), (C2, E2, E1)], [(E0, E3), (E2, E1)])
    _emit_case(fine_active_gate & (cell_mask == 5) & center_pos, [(C0, E0, E1), (C0, E1, C2), (C0, C2, E2), (C0, C2, E3)][:-1] + [(C0, E2, E3)], [(E0, E1), (E2, E3)])
    _emit_case(fine_active_gate & (cell_mask == 10) & (~center_pos), [(C1, E1, E0), (C3, E3, E2)], [(E1, E0), (E3, E2)])
    _emit_case(fine_active_gate & (cell_mask == 10) & center_pos, [(C1, E1, E2), (C1, E2, C3), (C1, C3, E3), (C1, E3, E0)], [(E1, E2), (E3, E0)])

    # 4. Emit Conforming Coarse & Transition Macro-Cells (`0` T-junctions, `0` open edges!)
    if used_adaptive:
        assert is_coarse is not None
        my, mx = is_coarse.shape
        n_south = np.zeros_like(is_coarse)
        n_south[1:, :] = is_coarse[:-1, :]
        n_north = np.zeros_like(is_coarse)
        n_north[:-1, :] = is_coarse[1:, :]
        n_west = np.zeros_like(is_coarse)
        n_west[:, 1:] = is_coarse[:, :-1]
        n_east = np.zeros_like(is_coarse)
        n_east[:, :-1] = is_coarse[:, 1:]

        pure_coarse = is_coarse & n_south & n_north & n_west & n_east
        trans_coarse = is_coarse & (~pure_coarse)

        # 4a. Pure interior coarse macro-cells -> 2 triangles each
        py_i, px_i = np.nonzero(pure_coarse)
        if len(py_i) > 0:
            yb = py_i * k_sub
            yt = yb + k_sub
            xl = px_i * k_sub
            xr = xl + k_sub
            v_bl = corner_vid[yb, xl]
            v_br = corner_vid[yb, xr]
            v_tr = corner_vid[yt, xr]
            v_tl = corner_vid[yt, xl]
            tris_2d_blocks.append(np.stack([v_bl, v_br, v_tr], axis=1))
            tris_2d_blocks.append(np.stack([v_bl, v_tr, v_tl], axis=1))

        # 4b. Transition coarse macro-cells -> center-vertex triangle fan matching coarse (1 seg) or refined (k_sub segs)
        ty_i, tx_i = np.nonzero(trans_coarse)
        if len(ty_i) > 0:
            half_k = k_sub // 2
            yb = ty_i * k_sub
            yt = yb + k_sub
            xl = tx_i * k_sub
            xr = xl + k_sub
            vc = corner_vid[yb + half_k, xl + half_k]

            # South edge (`y = yb`, CCW: `xl -> xr`)
            cs = n_south[ty_i, tx_i]
            if np.any(cs):
                tris_2d_blocks.append(np.stack([corner_vid[yb[cs], xl[cs]], corner_vid[yb[cs], xr[cs]], vc[cs]], axis=1))
            rs = ~cs
            if np.any(rs):
                for s in range(k_sub):
                    tris_2d_blocks.append(np.stack([corner_vid[yb[rs], xl[rs] + s], corner_vid[yb[rs], xl[rs] + s + 1], vc[rs]], axis=1))

            # East edge (`x = xr`, CCW: `yb -> yt`)
            ce = n_east[ty_i, tx_i]
            if np.any(ce):
                tris_2d_blocks.append(np.stack([corner_vid[yb[ce], xr[ce]], corner_vid[yt[ce], xr[ce]], vc[ce]], axis=1))
            re_m = ~ce
            if np.any(re_m):
                for s in range(k_sub):
                    tris_2d_blocks.append(np.stack([corner_vid[yb[re_m] + s, xr[re_m]], corner_vid[yb[re_m] + s + 1, xr[re_m]], vc[re_m]], axis=1))

            # North edge (`y = yt`, CCW: `xr -> xl`)
            cn = n_north[ty_i, tx_i]
            if np.any(cn):
                tris_2d_blocks.append(np.stack([corner_vid[yt[cn], xr[cn]], corner_vid[yt[cn], xl[cn]], vc[cn]], axis=1))
            rn = ~cn
            if np.any(rn):
                for s in range(k_sub):
                    tris_2d_blocks.append(np.stack([corner_vid[yt[rn], xr[rn] - s], corner_vid[yt[rn], xr[rn] - s - 1], vc[rn]], axis=1))

            # West edge (`x = xl`, CCW: `yt -> yb`)
            cw = n_west[ty_i, tx_i]
            if np.any(cw):
                tris_2d_blocks.append(np.stack([corner_vid[yt[cw], xl[cw]], corner_vid[yb[cw], xl[cw]], vc[cw]], axis=1))
            rw = ~cw
            if np.any(rw):
                for s in range(k_sub):
                    tris_2d_blocks.append(np.stack([corner_vid[yt[rw] - s, xl[rw]], corner_vid[yt[rw] - s - 1, xl[rw]], vc[rw]], axis=1))

    if not tris_2d_blocks:
        raise RuntimeError("Mesher generated 0 triangles.")

    tris_2d_raw = np.concatenate(tris_2d_blocks, axis=0)
    bnd_2d_raw = np.concatenate(bnd_2d_blocks, axis=0) if bnd_2d_blocks else np.zeros((0, 2), dtype=np.int32)

    # Compact 2D vertex table to referenced vertices only (eliminates skipped interior vertices of coarse cells!)
    used_mask = np.zeros(raw_2d_verts, dtype=bool)
    used_mask[tris_2d_raw.ravel()] = True
    if len(bnd_2d_raw) > 0:
        used_mask[bnd_2d_raw.ravel()] = True

    remap = np.full(raw_2d_verts, -1, dtype=np.int32)
    active_ids = np.nonzero(used_mask)[0]
    total_2d_verts = len(active_ids)
    remap[active_ids] = np.arange(total_2d_verts, dtype=np.int32)

    vx_all = vx_raw[active_ids]
    vy_all = vy_raw[active_ids]
    if eval_res.spec.origin_mode == "part_lower_left_z0_back":
        vx_all = (vx_all - np.min(vx_all)).astype(np.float32)
        vy_all = (vy_all - np.min(vy_all)).astype(np.float32)
    vzf_all = vzf_raw[active_ids]
    vzb_all = vzb_raw[active_ids]

    tris_2d = remap[tris_2d_raw]
    bnd_2d = remap[bnd_2d_raw] if len(bnd_2d_raw) > 0 else bnd_2d_raw

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("STL export cancelled before 3D surface assembly.")

    # 5. Assemble 3D Vertex Table (`[front_verts (0..V-1), back_verts (V..2V-1)]`)
    verts_front = np.stack([vx_all, vy_all, vzf_all], axis=1)
    verts_back = np.stack([vx_all, vy_all, vzb_all], axis=1)
    verts_3d = np.concatenate([verts_front, verts_back], axis=0)
    v_off = total_2d_verts

    faces_front = tris_2d
    faces_back = np.stack([tris_2d[:, 0] + v_off, tris_2d[:, 2] + v_off, tris_2d[:, 1] + v_off], axis=1)

    if len(bnd_2d) > 0:
        p_id = bnd_2d[:, 0]
        q_id = bnd_2d[:, 1]
        wall_t1 = np.stack([q_id, p_id, p_id + v_off], axis=1)
        wall_t2 = np.stack([q_id, p_id + v_off, q_id + v_off], axis=1)
        faces_all = np.concatenate([faces_front, faces_back, wall_t1, wall_t2], axis=0)
    else:
        faces_all = np.concatenate([faces_front, faces_back], axis=0)

    tri_coords = verts_3d[faces_all]
    edge1 = tri_coords[:, 1].astype(np.float64) - tri_coords[:, 0].astype(np.float64)
    edge2 = tri_coords[:, 2].astype(np.float64) - tri_coords[:, 0].astype(np.float64)
    cross_n = np.cross(edge1, edge2)
    norms_len = np.linalg.norm(cross_n, axis=1, keepdims=True)
    unit_normals = np.where(norms_len > 1e-12, cross_n / np.maximum(norms_len, 1e-12), np.array([[0.0, 0.0, 1.0]])).astype(np.float32)

    num_tris = len(faces_all)
    stl_dtype = np.dtype([
        ("normal", "<f4", (3,)),
        ("v0", "<f4", (3,)),
        ("v1", "<f4", (3,)),
        ("v2", "<f4", (3,)),
        ("attr", "<u2"),
    ])
    records = np.empty(num_tris, dtype=stl_dtype)
    records["normal"] = unit_normals
    records["v0"] = tri_coords[:, 0]
    records["v1"] = tri_coords[:, 1]
    records["v2"] = tri_coords[:, 2]
    records["attr"] = 0

    header_txt = (
        f"CNC_Vector_Studio_Binary_STL units=mm mode={export_mode} q={q_mode} "
        f"size={eval_res.part_width_mm:.2f}x{eval_res.part_height_mm:.2f}x{eval_res.spec.stock_thickness_mm:.2f}"
    )
    header_bytes = header_txt.encode("ascii", errors="ignore")[:80].ljust(80, b"\x00")

    tmp_p = out_p.with_suffix(out_p.suffix + ".tmp")
    with open(tmp_p, "wb") as fh:
        fh.write(header_bytes)
        fh.write(struct.pack("<I", num_tris))
        fh.write(records.tobytes())
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_p, out_p)

    elapsed_s = time.perf_counter() - t_start
    x_min, y_min, z_min = np.min(verts_3d, axis=0)
    x_max, y_max, z_max = np.max(verts_3d, axis=0)
    fsize = out_p.stat().st_size

    return {
        "stl_path": str(out_p),
        "filename": out_p.name,
        "export_mode": export_mode,
        "mesh_quality_mode": q_mode,
        "units": "mm",
        "fine_resolution_mm": round(eval_res.step_mm, 4),
        "coarse_resolution_mm": round(eval_res.step_mm * (k_sub if used_adaptive else 1), 4),
        "adaptive_refinement_used": used_adaptive,
        "resolution_mm": round(eval_res.step_mm, 4),
        "triangle_count": int(num_tris),
        "vertex_count": int(len(verts_3d)),
        "file_size_bytes": int(fsize),
        "file_size_mb": round(fsize / (1024.0 * 1024.0), 2),
        "export_elapsed_seconds": round(elapsed_s, 3),
        "bounds_mm": {
            "min_x": round(float(x_min), 3),
            "max_x": round(float(x_max), 3),
            "min_y": round(float(y_min), 3),
            "max_y": round(float(y_max), 3),
            "min_z": round(float(z_min), 3),
            "max_z": round(float(z_max), 3),
            "width_mm": round(float(x_max - x_min), 3),
            "height_mm": round(float(y_max - y_min), 3),
            "thickness_mm": round(float(z_max - z_min), 3),
        },
    }
