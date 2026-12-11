"""Offline two-sided CNC relief geometry evaluation, sculpted ornaments, cross-sections, and clay views.

Strictly decoupled from `Cam3DPreviewWidget`, CAM toolpath simulation, wood grain, varnish sheen,
and camera zoom. Evaluates physical front & back Z surfaces in millimetres (mm).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.cam.toolpath import _subpath_to_polygon_points
from cnc_vector_studio.domain.models import PathRecord, VectorDocument
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds, subpath_signed_area
from cnc_vector_studio.relief.models import PortraitSlotSpec, ReliefComponent, ReliefModelSpec


@dataclass
class ReliefEvaluationResult:
    """Evaluated two-sided physical relief grids in right-handed CAD coordinates (+X right, +Y up, +Z front)."""

    spec: ReliefModelSpec
    grid_nx: int
    grid_ny: int
    step_mm: float
    pad_cells: int
    part_min_x_canvas_mm: float
    part_max_x_canvas_mm: float
    part_min_y_canvas_mm: float
    part_max_y_canvas_mm: float
    part_width_mm: float
    part_height_mm: float
    origin_offset_xy_mm: tuple[float, float]
    origin_offset_z_mm: float
    x_cad_1d: np.ndarray            # float32 (Nx,)
    y_cad_1d: np.ndarray            # float32 (Ny,)
    phi_mm: np.ndarray              # float32 (Ny, Nx) signed distance: >0 inside wood, <0 air/holes
    phi_centers_mm: np.ndarray      # float32 (Ny-1, Nx-1) cell-center signed distance for saddle disambiguation
    wood_mask: np.ndarray           # bool (Ny, Nx)
    hole_mask: np.ndarray           # bool (Ny, Nx) intentional through-holes
    feature_detail_mask: np.ndarray # bool (Ny, Nx) cells touched by 3D relief features (for adaptive refinement)
    z_front_mm: np.ndarray          # float32 (Ny, Nx) in CAD Z
    z_back_mm: np.ndarray           # float32 (Ny, Nx) in CAD Z
    front_field_z_mm: float
    back_field_z_mm: float
    finished_field_thickness_mm: float
    min_remaining_thickness_mm: float
    max_remaining_thickness_mm: float
    intentional_hole_count: int
    accidental_breakthrough_count: int
    accidental_breakthrough_area_mm2: float
    thin_web_area_mm2: float
    portrait_slots_status: dict[str, Any] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def nx(self) -> int:
        return self.grid_nx

    @property
    def ny(self) -> int:
        return self.grid_ny

    def summary_dict(self) -> dict[str, Any]:
        z_min = float(np.min(self.z_back_mm[self.wood_mask])) if np.any(self.wood_mask) else 0.0
        z_max = float(np.max(self.z_front_mm[self.wood_mask])) if np.any(self.wood_mask) else self.spec.stock_thickness_mm
        return {
            "review_stage_label": self.spec.review_stage_label,
            "part_width_mm": round(self.part_width_mm, 3),
            "part_height_mm": round(self.part_height_mm, 3),
            "stock_thickness_mm": round(self.spec.stock_thickness_mm, 3),
            "stock_thickness_is_provisional": bool(self.spec.stock_thickness_is_provisional),
            "construction_mode": self.spec.construction_mode,
            "front_field_recess_mm": round(float(self.spec.front_field_recess_mm), 3),
            "front_field_recess_is_provisional": bool(self.spec.front_field_recess_is_provisional),
            "back_field_recess_mm": round(float(self.spec.back_field_recess_mm), 3),
            "flip_axis": self.spec.flip_axis,
            "handle_construction": self.spec.handle_construction,
            "origin_mode": self.spec.origin_mode,
            "mesh_quality_mode": self.spec.mesh_quality_mode,
            "mesh_resolution_mm": round(self.step_mm, 4),
            "fine_feature_resolution_mm": round(float(self.spec.fine_feature_resolution_mm), 4),
            "coarse_field_resolution_mm": round(float(self.spec.coarse_field_resolution_mm), 4),
            "grid_size": [self.grid_nx, self.grid_ny],
            "original_stock_top_z_mm": round(self.origin_offset_z_mm + self.spec.stock_thickness_mm, 3),
            "original_stock_bottom_z_mm": round(self.origin_offset_z_mm, 3),
            "front_field_z_mm": round(self.front_field_z_mm, 3),
            "back_field_z_mm": round(self.back_field_z_mm, 3),
            "finished_field_thickness_mm": round(self.finished_field_thickness_mm, 3),
            "z_min_mm": round(z_min, 3),
            "z_max_mm": round(z_max, 3),
            "overall_z_span_mm": round(z_max - z_min, 3),
            "min_remaining_thickness_mm": round(self.min_remaining_thickness_mm, 3),
            "max_remaining_thickness_mm": round(self.max_remaining_thickness_mm, 3),
            "intentional_hole_count": self.intentional_hole_count,
            "accidental_breakthrough_count": self.accidental_breakthrough_count,
            "accidental_breakthrough_area_mm2": round(self.accidental_breakthrough_area_mm2, 3),
            "thin_web_area_mm2": round(self.thin_web_area_mm2, 3),
            "active_component_count": sum(1 for c in self.spec.components if c.visible and c.role != "reference"),
            "reference_component_count": sum(1 for c in self.spec.components if c.role == "reference"),
            "portrait_slots": self.portrait_slots_status,
            "warnings": list(self.warnings),
        }


def _extract_cut_polygons_canvas_mm(doc: VectorDocument) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Extract outer body contours and internal through-hole contours in 2D canvas mm."""
    mm_per_px = max(1e-6, doc.mm_per_px)
    role_map = {ly.layer_id: ly.operation_role for ly in doc.layers}
    outer_polys: list[np.ndarray] = []
    hole_polys: list[np.ndarray] = []

    cut_paths: list[PathRecord] = []
    for rec in doc.paths:
        role = role_map.get(rec.layer_id, "")
        if role == "reference":
            continue
        is_eng = role.startswith("engrave") or "engrav" in rec.layer_id.lower()
        if role == "cut" or "cut" in rec.layer_id.lower() or not is_eng:
            cut_paths.append(rec)

    raw_candidates: list[tuple[float, np.ndarray]] = []
    for rec in cut_paths:
        for sp_idx, sp in enumerate(rec.subpaths):
            pts = _subpath_to_polygon_points(sp, mm_per_px, samples_per_seg=22)
            if len(pts) < 3:
                continue
            area_mm2 = subpath_signed_area(sp) * (mm_per_px * mm_per_px)
            arr = np.array(pts, dtype=np.float32)
            if len(rec.subpaths) > 1:
                if (sp_idx == 0) and (abs(area_mm2) > 100.0):
                    outer_polys.append(arr)
                else:
                    hole_polys.append(arr)
            else:
                raw_candidates.append((area_mm2, arr))

    if raw_candidates:
        if not outer_polys:
            # The largest single-subpath contour on layer_cut is the outer body perimeter;
            # any other single-subpath contour enclosed within its bounding box (<75% area) is an interior through-hole!
            raw_candidates.sort(key=lambda item: abs(item[0]), reverse=True)
            max_area_abs = max(1e-3, abs(raw_candidates[0][0]))
            ox0, oy0 = float(np.min(raw_candidates[0][1][:, 0])), float(np.min(raw_candidates[0][1][:, 1]))
            ox1, oy1 = float(np.max(raw_candidates[0][1][:, 0])), float(np.max(raw_candidates[0][1][:, 1]))
            outer_polys.append(raw_candidates[0][1])
            for s_area, arr in raw_candidates[1:]:
                cx = float(np.mean(arr[:, 0]))
                cy = float(np.mean(arr[:, 1]))
                inside_outer_box = (ox0 <= cx <= ox1) and (oy0 <= cy <= oy1)
                if s_area < 0 or (inside_outer_box and abs(s_area) < max_area_abs * 0.75):
                    hole_polys.append(arr)
                else:
                    outer_polys.append(arr)
        else:
            all_out = np.concatenate(outer_polys, axis=0)
            ox0, oy0 = float(np.min(all_out[:, 0])), float(np.min(all_out[:, 1]))
            ox1, oy1 = float(np.max(all_out[:, 0])), float(np.max(all_out[:, 1]))
            max_area_abs = max(float(cv2.contourArea(p)) for p in outer_polys)
            for s_area, arr in raw_candidates:
                cx = float(np.mean(arr[:, 0]))
                cy = float(np.mean(arr[:, 1]))
                inside_outer_box = (ox0 <= cx <= ox1) and (oy0 <= cy <= oy1)
                if s_area < 0 or (inside_outer_box and abs(s_area) < max_area_abs * 0.75):
                    hole_polys.append(arr)
                else:
                    outer_polys.append(arr)

    if not outer_polys and hole_polys:
        hole_polys.sort(key=lambda a: float(cv2.contourArea(a)), reverse=True)
        outer_polys.append(hole_polys.pop(0))

    return outer_polys, hole_polys


def _transform_pts_cad(
    pts_cad: np.ndarray,
    tf: dict[str, float],
    pivot_xy: tuple[float, float],
) -> np.ndarray:
    """Apply component local 2D XY transform (scale, rotate, translate in mm) around contour centroid."""
    sx = float(tf.get("scale_x", 1.0) or 1.0)
    sy = float(tf.get("scale_y", 1.0) or 1.0)
    rot_deg = float(tf.get("rotation_deg", 0.0) or 0.0)
    dx = float(tf.get("dx_mm", 0.0) or 0.0)
    dy = float(tf.get("dy_mm", 0.0) or 0.0)
    if abs(sx - 1.0) < 1e-6 and abs(sy - 1.0) < 1e-6 and abs(rot_deg) < 1e-6 and abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return pts_cad
    px, py = pivot_xy
    shifted = pts_cad.copy()
    shifted[:, 0] = (shifted[:, 0] - px) * sx
    shifted[:, 1] = (shifted[:, 1] - py) * sy
    if abs(rot_deg) >= 1e-6:
        rad = math.radians(rot_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        rx = shifted[:, 0] * ca - shifted[:, 1] * sa
        ry = shifted[:, 0] * sa + shifted[:, 1] * ca
        shifted[:, 0] = rx
        shifted[:, 1] = ry
    shifted[:, 0] += px + dx
    shifted[:, 1] += py + dy
    return shifted


def _map_back_face_xy_to_part_cad(
    pts_back_cad: np.ndarray,
    part_w_mm: float,
    part_h_mm: float,
    flip_axis: str,
    origin_offset_xy: tuple[float, float],
) -> np.ndarray:
    """Map Back-view component coordinates into the shared 3D solid frame EXACTLY ONCE."""
    out = pts_back_cad.copy()
    ox, oy = origin_offset_xy
    if flip_axis == "y_center":
        out[:, 1] = oy + (part_h_mm - (out[:, 1] - oy))
    else:
        out[:, 0] = ox + (part_w_mm - (out[:, 0] - ox))
    return out


def _evaluate_component_delta_mm(
    comp: ReliefComponent,
    doc: VectorDocument,
    x_cad_1d: np.ndarray,
    y_cad_1d: np.ndarray,
    step_mm: float,
    part_min_x_c: float,
    part_max_y_c: float,
    part_w_mm: float,
    part_h_mm: float,
    origin_offset_xy: tuple[float, float],
    flip_axis: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(delta_z_mm, active_mask)` for a single component on a tight ROI slice for fast M1 evaluation."""
    ny, nx = len(y_cad_1d), len(x_cad_1d)
    delta = np.zeros((ny, nx), dtype=np.float32)
    mask_bool = np.zeros((ny, nx), dtype=bool)

    if not comp.visible or comp.role == "reference" or comp.source_type == "reference_image" or comp.profile_kind == "none":
        return delta, mask_bool

    # Direct local 3D sculpt signed-delta 16-bit PNG layer (preserves master contours & holes)
    if comp.profile_kind == "sculpt_delta" and comp.asset_path:
        from cnc_vector_studio.relief.local_sculpt import load_sculpt_delta_png
        d_mm = load_sculpt_delta_png(comp.asset_path, (ny, nx))
        return d_mm, (np.abs(d_mm) > 1e-4)

    # Controlled 3D Round Shape component (raised/recessed dome, bevel, flat, fade, tilt, internal corner preserve)
    if comp.profile_kind == "round_shape":
        from cnc_vector_studio.relief.round_shape import evaluate_round_shape_on_grid
        poly_pts = comp.region_polygon_mm or []
        if len(poly_pts) >= 3:
            poly_arr = np.asarray(poly_pts, dtype=np.float32)
            return evaluate_round_shape_on_grid(
                poly_arr, x_cad_1d, y_cad_1d, step_mm, comp.shape_params or {}
            )
        return delta, mask_bool

    mm_per_px = max(1e-6, doc.mm_per_px)
    ox, oy = origin_offset_xy
    x0_grid = float(x_cad_1d[0])
    y0_grid = float(y_cad_1d[0])

    def _canvas_pts_to_cad(pts_c_mm: np.ndarray) -> np.ndarray:
        arr = np.empty((len(pts_c_mm), 2), dtype=np.float32)
        arr[:, 0] = (pts_c_mm[:, 0] - part_min_x_c) + ox
        arr[:, 1] = (part_max_y_c - pts_c_mm[:, 1]) + oy
        return arr

    path_map = {p.path_id: p for p in doc.paths}

    def _collect_ref_polys_cad(refs: list[dict[str, Any]], apply_comp_tf: bool = True) -> list[np.ndarray]:
        raw_cad_list: list[np.ndarray] = []
        for ref in refs:
            pid = str(ref.get("path_id", ""))
            sidx = int(ref.get("subpath_index", 0))
            rec = path_map.get(pid)
            if rec is None or not (0 <= sidx < len(rec.subpaths)):
                continue
            pts_c = _subpath_to_polygon_points(rec.subpaths[sidx], mm_per_px, samples_per_seg=20)
            if len(pts_c) >= 2:
                raw_cad_list.append(_canvas_pts_to_cad(np.array(pts_c, dtype=np.float32)))
        if not raw_cad_list:
            return []
        all_pts = np.concatenate(raw_cad_list, axis=0)
        piv = (float(np.mean(all_pts[:, 0])), float(np.mean(all_pts[:, 1])))
        out_list: list[np.ndarray] = []
        for arr in raw_cad_list:
            t_arr = _transform_pts_cad(arr, comp.xy_transform_mm, piv) if apply_comp_tf else arr
            if comp.face == "back":
                t_arr = _map_back_face_xy_to_part_cad(t_arr, part_w_mm, part_h_mm, flip_axis, origin_offset_xy)
            out_list.append(t_arr)
        return out_list

    sign_dir = -1.0 if comp.role in ("recess", "engrave") else 1.0
    amp_mm = abs(float(comp.relief_height_mm))
    base_mm = float(comp.base_elevation_mm)
    pad_px = max(8, int(math.ceil((max(4.0, float(comp.stroke_width_mm), float(comp.smooth_mm) * 4.0)) / step_mm)))

    if comp.source_type in ("closed_vector", "curve_stroke"):
        polys_cad = _collect_ref_polys_cad(comp.contour_refs, apply_comp_tf=True)
        if not polys_cad:
            return delta, mask_bool

        all_cad = np.concatenate(polys_cad, axis=0)
        rx0 = max(0, int(math.floor((float(np.min(all_cad[:, 0])) - x0_grid) / step_mm)) - pad_px)
        rx1 = min(nx, int(math.ceil((float(np.max(all_cad[:, 0])) - x0_grid) / step_mm)) + pad_px + 1)
        ry0 = max(0, int(math.floor((float(np.min(all_cad[:, 1])) - y0_grid) / step_mm)) - pad_px)
        ry1 = min(ny, int(math.ceil((float(np.max(all_cad[:, 1])) - y0_grid) / step_mm)) + pad_px + 1)
        if rx1 <= rx0 + 2 or ry1 <= ry0 + 2:
            return delta, mask_bool

        r_ny, r_nx = ry1 - ry0, rx1 - rx0
        roi_polys = []
        for p in polys_cad:
            if len(p) >= 2:
                gi = np.empty((len(p), 2), dtype=np.int32)
                gi[:, 0] = np.round((p[:, 0] - x0_grid) / step_mm).astype(np.int32) - rx0
                gi[:, 1] = np.round((p[:, 1] - y0_grid) / step_mm).astype(np.int32) - ry0
                roi_polys.append(gi)

        roi_delta = np.zeros((r_ny, r_nx), dtype=np.float32)
        roi_mask = np.zeros((r_ny, r_nx), dtype=bool)

        if comp.source_type == "curve_stroke" or comp.profile_kind in ("groove_round", "groove_v", "ridge"):
            half_w_mm = max(step_mm * 0.8, float(comp.stroke_width_mm) * 0.5)
            line_u8 = np.zeros((r_ny, r_nx), dtype=np.uint8)
            is_closed_stroke = comp.source_type == "closed_vector"
            cv2.polylines(line_u8, roi_polys, isClosed=is_closed_stroke, color=255, thickness=1)
            inv_u8 = np.where(line_u8 > 0, 0, 255).astype(np.uint8)
            dist_mm = cv2.distanceTransform(inv_u8, cv2.DIST_L2, 5) * step_mm
            inside = dist_mm <= half_w_mm
            roi_mask = inside
            u = np.clip(1.0 - (dist_mm / max(1e-4, half_w_mm)), 0.0, 1.0)
            if comp.profile_kind == "groove_v":
                prof = u
                s_eff = -1.0 if comp.role != "raise" else 1.0
            elif comp.profile_kind == "ridge":
                prof = np.sqrt(np.clip(1.0 - (1.0 - u) ** 2, 0.0, 1.0))
                s_eff = 1.0 if comp.role != "recess" else -1.0
            else:
                prof = np.sqrt(np.clip(1.0 - (1.0 - u) ** 2, 0.0, 1.0))
                s_eff = -1.0 if comp.role in ("recess", "engrave") else 1.0
            raw_h = base_mm + s_eff * amp_mm * prof
            roi_delta[inside] = raw_h[inside]

        else:
            valid_rings = [g for g in roi_polys if len(g) >= 3]
            if not valid_rings:
                return delta, mask_bool
            comp_u8 = np.zeros((r_ny, r_nx), dtype=np.uint8)
            cv2.fillPoly(comp_u8, valid_rings, 255)
            inside = comp_u8 > 127
            if not np.any(inside):
                return delta, mask_bool
            roi_mask = inside
            edt_mm = cv2.distanceTransform(comp_u8, cv2.DIST_L2, 5) * step_mm
            max_d = max(step_mm, float(np.max(edt_mm)))

            if comp.profile_kind == "flat":
                # Clean flat top with subtle 0.25 mm steep edge ramp so side facets triangulate crisply
                ramp_mm = max(step_mm * 0.75, 0.25)
                prof = np.clip(edt_mm / ramp_mm, 0.0, 1.0)
                raw_h = base_mm + sign_dir * (amp_mm * prof)
                roi_delta[inside] = raw_h[inside]

            elif comp.profile_kind == "bevel":
                tan_a = math.tan(math.radians(max(5.0, min(85.0, float(comp.bevel_angle_deg)))))
                prof = np.clip((edt_mm * tan_a) / max(1e-4, amp_mm), 0.0, 1.0) if amp_mm > 1e-4 else np.ones_like(edt_mm)
                raw_h = base_mm + sign_dir * (amp_mm * prof)
                roi_delta[inside] = raw_h[inside]

            elif comp.profile_kind == "trough_u":
                # Smooth round-bottom engraved trough filling the closed contour interior (ideal for bird mouths & interlace)
                norm_d = np.clip(edt_mm / max_d, 0.0, 1.0)
                prof = np.sqrt(np.clip(2.0 * norm_d - norm_d * norm_d, 0.0, 1.0))
                s_eff = -1.0 if comp.role != "raise" else 1.0
                raw_h = base_mm + s_eff * (amp_mm * prof)
                roi_delta[inside] = raw_h[inside]

            elif comp.profile_kind == "nail_head_shaft":
                # Sculpted Nail: distinct circular 3D rounded head dome at max-inscribed locus + tapered crowned shaft ridge
                hy_i, hx_i = np.unravel_index(int(np.argmax(edt_mm)), edt_mm.shape)
                r_max = float(edt_mm[hy_i, hx_i])
                r_head = max(step_mm * 2.0, 1.14 * r_max)
                yy, xx = np.indices((r_ny, r_nx), dtype=np.float32)
                d_hc = np.hypot((xx - float(hx_i)) * step_mm, (yy - float(hy_i)) * step_mm)

                # Head cap: smooth rounded dome reaching full `amp_mm` at head center with crisp rim step above shaft
                u_head = np.clip(1.0 - (d_hc / r_head) ** 2, 0.0, 1.0)
                h_head = amp_mm * (0.42 + 0.58 * np.sqrt(u_head))

                # Shaft ridge: crowned cross-section along slender nail body with subtle longitudinal taper toward point
                d_max_tip = max(r_head + step_mm, float(np.max(d_hc[inside])))
                long_u = np.clip((d_hc - r_head) / max(1e-3, d_max_tip - r_head), 0.0, 1.0)
                taper = 1.0 - 0.18 * long_u
                r_sh_ref = max(step_mm, 0.50 * r_max)
                u_sh = np.clip(edt_mm / r_sh_ref, 0.0, 1.0)
                prof_sh = np.sqrt(np.clip(2.0 * u_sh - u_sh * u_sh, 0.0, 1.0))
                sh_ratio = max(0.25, min(0.92, float(comp.shaft_height_ratio)))
                h_shaft = amp_mm * sh_ratio * prof_sh * taper

                raw_h = base_mm + np.where(d_hc <= r_head, h_head, h_shaft)
                roi_delta[inside] = raw_h[inside]

            elif comp.profile_kind == "feather_plumes":
                # Curved Feather Grooves + Sculpted Wooden Ridges following organic wing plumage geometry:
                # `stroke_width_mm` = Groove Width (mm), `relief_height_mm` = Groove Depth (mm), `ridge_height_mm` = Ridge Rise (mm)
                groove_w = max(step_mm * 1.5, float(comp.stroke_width_mm))
                half_gw = 0.5 * groove_w
                ridge_h = max(0.0, float(comp.ridge_height_mm))
                # Periodic curved plumes driven by inward distance `edt_mm`:
                #   band [0 .. half_gw]: outer/cleft curved groove (-amp_mm)
                #   band [half_gw .. half_gw + ridge_w]: wooden feather ridge #1 (+ridge_h)
                #   band [half_gw + ridge_w .. half_gw + ridge_w + groove_w]: inner curved rachis groove (-0.85 * amp_mm)
                #   deeper interior: wooden feather ridge #2 (+ridge_h)
                ridge_w = max(1.6, 1.25 * groove_w)
                period = groove_w + ridge_w
                #Also include boundary groove ring `half_gw` outside/straddling polygon outline for crisp plume clefts
                outline_u8 = np.zeros((r_ny, r_nx), dtype=np.uint8)
                cv2.polylines(outline_u8, [valid_rings[0]], isClosed=True, color=255, thickness=1)
                d_out_mm = cv2.distanceTransform(np.where(outline_u8 > 0, 0, 255).astype(np.uint8), cv2.DIST_L2, 5) * step_mm

                active_feather = inside | (d_out_mm <= half_gw)
                roi_mask = active_feather

                # Phase along curved inward offset
                phase_mm = edt_mm
                g1_u = np.clip(1.0 - d_out_mm / max(1e-4, half_gw), 0.0, 1.0)
                g1_prof = -amp_mm * np.sqrt(np.clip(1.0 - (1.0 - g1_u) ** 2, 0.0, 1.0))

                # Inner secondary curved feather groove centered at `c2 = half_gw + ridge_w + half_gw`
                c2 = ridge_w + groove_w
                d_g2 = np.abs(phase_mm - c2)
                g2_u = np.clip(1.0 - d_g2 / max(1e-4, half_gw), 0.0, 1.0)
                g2_prof = -0.88 * amp_mm * np.sqrt(np.clip(1.0 - (1.0 - g2_u) ** 2, 0.0, 1.0))

                # Smooth crowned wooden ridge between grooves
                d_r1 = np.abs(phase_mm - (half_gw + 0.5 * ridge_w))
                r1_u = np.clip(1.0 - d_r1 / max(1e-4, 0.55 * ridge_w), 0.0, 1.0)
                r2_u = np.clip((phase_mm - (c2 + half_gw)) / max(1e-4, 0.6 * ridge_w), 0.0, 1.0)
                ridge_prof = ridge_h * np.maximum(
                    np.sqrt(np.clip(2.0 * r1_u - r1_u * r1_u, 0.0, 1.0)),
                    np.sqrt(np.clip(2.0 * r2_u - r2_u * r2_u, 0.0, 1.0)),
                )

                combined_f = np.where(d_out_mm <= half_gw, g1_prof, np.where(d_g2 <= half_gw, g2_prof, ridge_prof))
                roi_delta[active_feather] = base_mm + combined_f[active_feather]

            else:
                # Carveco/Aspire smooth rounded dome: quarter-elliptical profile over local inscribed radius
                norm_d = np.clip(edt_mm / max_d, 0.0, 1.0)
                prof = np.sqrt(np.clip(2.0 * norm_d - norm_d * norm_d, 0.0, 1.0))
                raw_h = base_mm + sign_dir * (amp_mm * prof)
                roi_delta[inside] = raw_h[inside]

        if comp.height_limit_mm is not None and np.any(roi_mask):
            lim = abs(float(comp.height_limit_mm))
            roi_delta[roi_mask] = np.clip(roi_delta[roi_mask], -lim, lim)

        if comp.smooth_mm > 0.02 and np.any(roi_mask):
            sigma_cells = float(comp.smooth_mm) / max(1e-4, step_mm)
            if sigma_cells >= 0.25:
                k = max(3, int(math.ceil(sigma_cells * 3.0)) * 2 + 1)
                roi_delta = cv2.GaussianBlur(roi_delta, (k, k), sigma_cells)
                roi_mask = roi_mask | (np.abs(roi_delta) > 1e-4)

        delta[ry0:ry1, rx0:rx1] = roi_delta
        mask_bool[ry0:ry1, rx0:rx1] = roi_mask
        return delta, mask_bool

    elif comp.source_type == "hand_sculpt" and not comp.asset_path:
        # Parametric local brush / circular / elliptical / closed-outline polygon sculpt region in part-local mm.
        # Supports Move (dx/dy), Scale (scale_x/scale_y), Rotate (rotation_deg),
        # Raise/Recess (combine_mode="add" or "merge_high"), Extrude ("flat"), and Smooth Edge (smooth_mm).
        rot_deg = float(comp.xy_transform_mm.get("rotation_deg", 0.0) or 0.0)
        dx_m = float(comp.xy_transform_mm.get("dx_mm", 0.0))
        dy_m = float(comp.xy_transform_mm.get("dy_mm", 0.0))
        sx_m = max(0.05, float(comp.xy_transform_mm.get("scale_x", 1.0)))
        sy_m = max(0.05, float(comp.xy_transform_mm.get("scale_y", 1.0)))
        if getattr(comp, "region_polygon_mm", None) and len(comp.region_polygon_mm) >= 3:
            pts_p = np.array(comp.region_polygon_mm, dtype=np.float32)
            pts_cad = np.empty_like(pts_p)
            pts_cad[:, 0] = ox + pts_p[:, 0]
            pts_cad[:, 1] = oy + pts_p[:, 1]
            piv = (float(np.mean(pts_cad[:, 0])), float(np.mean(pts_cad[:, 1])))
            pts_cad = _transform_pts_cad(pts_cad, comp.xy_transform_mm, piv)
            if comp.face == "back":
                pts_cad = _map_back_face_xy_to_part_cad(pts_cad, part_w_mm, part_h_mm, flip_axis, origin_offset_xy)
            rx0 = max(0, int(math.floor((float(np.min(pts_cad[:, 0])) - x0_grid) / step_mm)) - pad_px)
            rx1 = min(nx, int(math.ceil((float(np.max(pts_cad[:, 0])) - x0_grid) / step_mm)) + pad_px + 1)
            ry0 = max(0, int(math.floor((float(np.min(pts_cad[:, 1])) - y0_grid) / step_mm)) - pad_px)
            ry1 = min(ny, int(math.ceil((float(np.max(pts_cad[:, 1])) - y0_grid) / step_mm)) + pad_px + 1)
            if rx1 > rx0 + 2 and ry1 > ry0 + 2:
                r_ny, r_nx = ry1 - ry0, rx1 - rx0
                gi = np.empty((len(pts_cad), 2), dtype=np.int32)
                gi[:, 0] = np.round((pts_cad[:, 0] - x0_grid) / step_mm).astype(np.int32) - rx0
                gi[:, 1] = np.round((pts_cad[:, 1] - y0_grid) / step_mm).astype(np.int32) - ry0
                poly_u8 = np.zeros((r_ny, r_nx), dtype=np.uint8)
                cv2.fillPoly(poly_u8, [gi], 255)
                inside = poly_u8 > 127
                if np.any(inside):
                    edt_mm = cv2.distanceTransform(poly_u8, cv2.DIST_L2, 5) * step_mm
                    max_d = max(step_mm, float(np.max(edt_mm)))
                    if comp.profile_kind == "flat":
                        ramp_mm = max(step_mm * 0.75, float(comp.smooth_mm) or 0.3)
                        prof = np.clip(edt_mm / ramp_mm, 0.0, 1.0)
                    elif comp.profile_kind == "bevel":
                        prof = np.clip(edt_mm / max_d, 0.0, 1.0)
                    else:
                        norm_d = np.clip(edt_mm / max_d, 0.0, 1.0)
                        prof = np.sqrt(np.clip(2.0 * norm_d - norm_d * norm_d, 0.0, 1.0))
                    roi_delta = np.zeros((r_ny, r_nx), dtype=np.float32)
                    roi_delta[inside] = base_mm + sign_dir * amp_mm * prof[inside]
                    roi_mask = inside
                    if comp.smooth_mm > 0.05:
                        sigma_cells = float(comp.smooth_mm) / max(1e-4, step_mm)
                        if sigma_cells >= 0.3:
                            k = max(3, int(math.ceil(sigma_cells * 3.0)) * 2 + 1)
                            roi_delta = cv2.GaussianBlur(roi_delta, (k, k), sigma_cells)
                            roi_mask = roi_mask | (np.abs(roi_delta) > 1e-4)
                    delta[ry0:ry1, rx0:rx1] = roi_delta
                    mask_bool[ry0:ry1, rx0:rx1] = roi_mask
        else:
            fb_part = comp.fit_box_part_mm if isinstance(comp.fit_box_part_mm, dict) else {}
            cx_p = float(fb_part.get("center_x_mm", part_w_mm * 0.5)) + dx_m
            cy_p = float(fb_part.get("center_y_mm", part_h_mm * 0.5)) + dy_m
            w_p = max(1.0, float(fb_part.get("width_mm", 16.0)) * sx_m)
            h_p = max(1.0, float(fb_part.get("height_mm", 16.0)) * sy_m)
            if comp.face == "back":
                if flip_axis == "y_center":
                    cy_p = part_h_mm - cy_p
                else:
                    cx_p = part_w_mm - cx_p
            cx_cad = ox + cx_p
            cy_cad = oy + cy_p
            rx_mm = max(0.5, w_p * 0.5)
            ry_mm = max(0.5, h_p * 0.5)
            r_bound = math.hypot(rx_mm, ry_mm) + max(4.0, float(comp.smooth_mm) * 4.0)
            gx0 = max(0, int(math.floor((cx_cad - r_bound - x0_grid) / step_mm)))
            gx1 = min(nx, int(math.ceil((cx_cad + r_bound - x0_grid) / step_mm)) + 1)
            gy0 = max(0, int(math.floor((cy_cad - r_bound - y0_grid) / step_mm)))
            gy1 = min(ny, int(math.ceil((cy_cad + r_bound - y0_grid) / step_mm)) + 1)
            if gx1 > gx0 + 1 and gy1 > gy0 + 1:
                xs = x_cad_1d[gx0:gx1][None, :] - cx_cad
                ys = y_cad_1d[gy0:gy1][:, None] - cy_cad
                if abs(rot_deg) > 1e-3:
                    th = math.radians(-rot_deg)
                    c_t, s_t = math.cos(th), math.sin(th)
                    xr = xs * c_t - ys * s_t
                    yr = xs * s_t + ys * c_t
                else:
                    xr, yr = xs, ys
                d_norm = np.sqrt((xr / rx_mm) ** 2 + (yr / ry_mm) ** 2).astype(np.float32)
                inside = d_norm <= 1.0
                if np.any(inside):
                    if comp.profile_kind == "flat":
                        edge_frac = min(0.35, max(0.05, float(comp.smooth_mm) / max(0.5, min(rx_mm, ry_mm))))
                        prof = np.clip((1.0 - d_norm) / max(1e-4, edge_frac), 0.0, 1.0)
                    elif comp.profile_kind == "bevel":
                        prof = np.clip(1.0 - d_norm, 0.0, 1.0)
                    else:
                        prof = 0.5 * (1.0 + np.cos(np.pi * np.clip(d_norm, 0.0, 1.0)))
                    roi_delta = np.zeros_like(d_norm, dtype=np.float32)
                    roi_delta[inside] = base_mm + sign_dir * amp_mm * prof[inside]
                    roi_mask = inside
                    if comp.smooth_mm > 0.05:
                        sigma_cells = float(comp.smooth_mm) / max(1e-4, step_mm)
                        if sigma_cells >= 0.3:
                            k = max(3, int(math.ceil(sigma_cells * 3.0)) * 2 + 1)
                            roi_delta = cv2.GaussianBlur(roi_delta, (k, k), sigma_cells)
                            roi_mask = roi_mask | (np.abs(roi_delta) > 1e-4)
                    delta[gy0:gy1, gx0:gx1] = roi_delta
                    mask_bool[gy0:gy1, gx0:gx1] = roi_mask

    elif comp.source_type in ("heightmap_16bit", "hand_sculpt") and comp.asset_path:
        ap = Path(comp.asset_path)
        if ap.exists():
            raw_img = cv2.imread(str(ap), cv2.IMREAD_UNCHANGED)
            if raw_img is not None:
                if raw_img.ndim == 3:
                    alpha_ch = raw_img[:, :, 3] if raw_img.shape[2] == 4 else None
                    gray = cv2.cvtColor(raw_img[:, :, :3], cv2.COLOR_BGR2GRAY)
                else:
                    alpha_ch = None
                    gray = raw_img
                max_val = 65535.0 if gray.dtype == np.uint16 else 255.0
                scalar = (gray.astype(np.float32) / max_val)[::-1, :]
                if alpha_ch is not None:
                    alpha_f = (alpha_ch[::-1, :].astype(np.float32)) / (65535.0 if alpha_ch.dtype == np.uint16 else 255.0)
                else:
                    alpha_f = np.ones_like(scalar)

                blk = float(comp.black_level)
                wht = max(blk + 1e-4, float(comp.white_level))
                scalar = np.clip((scalar - blk) / (wht - blk), 0.0, 1.0)
                if comp.invert:
                    scalar = 1.0 - scalar
                centered = scalar - float(comp.zero_level)

                mask_polys = _collect_ref_polys_cad(comp.mask_refs or comp.contour_refs, apply_comp_tf=True)
                fb_part = comp.fit_box_part_mm if isinstance(comp.fit_box_part_mm, dict) else None
                if fb_part and float(fb_part.get("width_mm", 0.0)) > 0.5 and float(fb_part.get("height_mm", 0.0)) > 0.5:
                    cx_p = float(fb_part.get("center_x_mm", part_w_mm * 0.5)) + float(comp.xy_transform_mm.get("dx_mm", 0.0))
                    cy_p = float(fb_part.get("center_y_mm", part_h_mm * 0.5)) + float(comp.xy_transform_mm.get("dy_mm", 0.0))
                    w_p = max(1.0, float(fb_part.get("width_mm", part_w_mm)) * max(0.05, float(comp.xy_transform_mm.get("scale_x", 1.0))))
                    h_p = max(1.0, float(fb_part.get("height_mm", part_h_mm)) * max(0.05, float(comp.xy_transform_mm.get("scale_y", 1.0))))
                    if comp.face == "back":
                        if flip_axis == "y_center":
                            cy_p = part_h_mm - cy_p
                        else:
                            cx_p = part_w_mm - cx_p
                    bx0 = ox + cx_p - w_p * 0.5
                    bx1 = ox + cx_p + w_p * 0.5
                    by0 = oy + cy_p - h_p * 0.5
                    by1 = oy + cy_p + h_p * 0.5
                elif mask_polys:
                    all_mp = np.concatenate(mask_polys, axis=0)
                    bx0, by0 = float(np.min(all_mp[:, 0])), float(np.min(all_mp[:, 1]))
                    bx1, by1 = float(np.max(all_mp[:, 0])), float(np.max(all_mp[:, 1]))
                else:
                    bx0, by0 = ox, oy
                    bx1, by1 = ox + part_w_mm, oy + part_h_mm

                gx0 = max(0, int(round((bx0 - x0_grid) / step_mm)))
                gx1 = min(nx, int(round((bx1 - x0_grid) / step_mm)))
                gy0 = max(0, int(round((by0 - y0_grid) / step_mm)))
                gy1 = min(ny, int(round((by1 - y0_grid) / step_mm)))
                if gx1 > gx0 + 2 and gy1 > gy0 + 2:
                    if comp.face == "back":
                        if flip_axis == "y_center":
                            centered = centered[::-1, :]
                            alpha_f = alpha_f[::-1, :]
                        else:
                            centered = centered[:, ::-1]
                            alpha_f = alpha_f[:, ::-1]
                    resized = cv2.resize(centered, (gx1 - gx0, gy1 - gy0), interpolation=cv2.INTER_CUBIC)
                    resized_a = cv2.resize(alpha_f, (gx1 - gx0, gy1 - gy0), interpolation=cv2.INTER_LINEAR)
                    rot_deg = float(comp.xy_transform_mm.get("rotation_deg", 0.0) or 0.0)
                    if abs(rot_deg) > 1e-3:
                        rh_r, rw_r = resized.shape[:2]
                        M_rot = cv2.getRotationMatrix2D((rw_r * 0.5, rh_r * 0.5), -rot_deg, 1.0)
                        resized = cv2.warpAffine(resized, M_rot, (rw_r, rh_r), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
                        resized_a = cv2.warpAffine(resized_a, M_rot, (rw_r, rh_r), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
                    sub_mask = resized_a > 0.05
                    if mask_polys:
                        clip_u8 = np.zeros((ny, nx), dtype=np.uint8)
                        gi_list = []
                        for p in mask_polys:
                            if len(p) >= 3:
                                gi = np.empty((len(p), 2), dtype=np.int32)
                                gi[:, 0] = np.round((p[:, 0] - x0_grid) / step_mm).astype(np.int32)
                                gi[:, 1] = np.round((p[:, 1] - y0_grid) / step_mm).astype(np.int32)
                                gi_list.append(gi)
                        cv2.fillPoly(clip_u8, gi_list, 255)
                        sub_mask = sub_mask & (clip_u8[gy0:gy1, gx0:gx1] > 127)
                    patch = np.zeros((gy1 - gy0, gx1 - gx0), dtype=np.float32)
                    patch[sub_mask] = base_mm + sign_dir * amp_mm * resized[sub_mask]
                    if comp.smooth_mm > 0.25:
                        sigma_cells = float(comp.smooth_mm) / max(1e-4, step_mm)
                        if sigma_cells >= 0.4:
                            k = max(3, int(math.ceil(sigma_cells * 3.0)) * 2 + 1)
                            patch = cv2.GaussianBlur(patch, (k, k), sigma_cells)
                    delta[gy0:gy1, gx0:gx1] = patch
                    mask_bool[gy0:gy1, gx0:gx1] = sub_mask

    if comp.height_limit_mm is not None and np.any(mask_bool):
        lim = abs(float(comp.height_limit_mm))
        delta[mask_bool] = np.clip(delta[mask_bool], -lim, lim)

    return delta, mask_bool


def _combine_surface_delta(
    acc: np.ndarray,
    comp_delta: np.ndarray,
    comp_mask: np.ndarray,
    combine_mode: str,
) -> np.ndarray:
    if not np.any(comp_mask):
        return acc
    out = acc.copy()
    if combine_mode == "add":
        out[comp_mask] = out[comp_mask] + comp_delta[comp_mask]
    elif combine_mode == "subtract":
        out[comp_mask] = out[comp_mask] - np.abs(comp_delta[comp_mask])
    elif combine_mode == "merge_low":
        out[comp_mask] = np.minimum(out[comp_mask], comp_delta[comp_mask])
    elif combine_mode == "replace":
        out[comp_mask] = comp_delta[comp_mask]
    else:  # "merge_high"
        pos = comp_mask & (comp_delta >= 0.0)
        neg = comp_mask & (comp_delta < 0.0)
        out[pos] = np.maximum(out[pos], comp_delta[pos])
        out[neg] = np.minimum(out[neg], comp_delta[neg])
    return out


def _evaluate_portrait_slot_status(
    slot: PortraitSlotSpec,
    x0_grid: float,
    y0_grid: float,
    step_mm: float,
    nx: int,
    ny: int,
    wood_mask: np.ndarray,
    hole_mask: np.ndarray,
    part_w_mm: float,
    part_h_mm: float,
    origin_offset_xy: tuple[float, float],
    flip_axis: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Audit Milestone 3 Portrait Slot: check visual reference file vs sculpted 3D asset & hole overlap."""
    ref_p = Path(slot.reference_image_path).expanduser() if slot.reference_image_path else None
    sculpt_p = Path(slot.sculpted_asset_path).expanduser() if slot.sculpted_asset_path else None
    ref_exists = bool(ref_p and ref_p.exists())
    sculpt_exists = bool(sculpt_p and sculpt_p.exists())

    fb = dict(slot.fit_box_cad_mm or {})
    bx0 = float(fb.get("x0_mm", 175.0))
    by0 = float(fb.get("y0_mm", 450.0))
    bx1 = float(fb.get("x1_mm", 375.0))
    by1 = float(fb.get("y1_mm", 660.0))

    pts = np.array([[bx0, by0], [bx1, by1]], dtype=np.float32)
    if slot.face == "back":
        pts = _map_back_face_xy_to_part_cad(pts, part_w_mm, part_h_mm, flip_axis, origin_offset_xy)
    px0, px1 = float(np.min(pts[:, 0])), float(np.max(pts[:, 0]))
    py0, py1 = float(np.min(pts[:, 1])), float(np.max(pts[:, 1]))

    gx0 = max(0, min(nx, int(round((px0 - x0_grid) / step_mm))))
    gx1 = max(0, min(nx, int(round((px1 - x0_grid) / step_mm))))
    gy0 = max(0, min(ny, int(round((py0 - y0_grid) / step_mm))))
    gy1 = max(0, min(ny, int(round((py1 - y0_grid) / step_mm))))

    cell_a = step_mm * step_mm
    solid_wood_area = float(np.count_nonzero(wood_mask[gy0:gy1, gx0:gx1])) * cell_a if (gx1 > gx0 and gy1 > gy0) else 0.0
    crossed_hole_area = float(np.count_nonzero(hole_mask[gy0:gy1, gx0:gx1])) * cell_a if (gx1 > gx0 and gy1 > gy0) else 0.0

    warns: list[dict[str, Any]] = []
    if crossed_hole_area > 1.0:
        warns.append({
            "severity": "info" if slot.clip_to_solid_wood else "warning",
            "code": "portrait_slot_crosses_through_hole",
            "face": slot.face,
            "crossed_hole_area_mm2": round(crossed_hole_area, 1),
            "message": (
                f"{slot.face.title()} portrait envelope '{slot.title}' spans {crossed_hole_area:.1f} mm² of through-openings "
                f"(solid-wood mask {'ACTIVE — upper & lower diamonds stay open' if slot.clip_to_solid_wood else 'DISABLED'})."
            ),
        })

    status = {
        "face": slot.face,
        "title": slot.title,
        "reference_image_path": slot.reference_image_path,
        "reference_image_status": "present_2d_visual_only" if ref_exists else ("missing_file" if slot.reference_image_path else "not_set"),
        "sculpted_asset_path": slot.sculpted_asset_path,
        "sculpted_asset_status": "loaded_3d_relief" if sculpt_exists else "pending_sculpted_relief_asset",
        "fit_box_cad_mm": {"x0_mm": round(bx0, 2), "y0_mm": round(by0, 2), "x1_mm": round(bx1, 2), "y1_mm": round(by1, 2)},
        "mapped_solid_box_mm": {"x0_mm": round(px0, 2), "y0_mm": round(py0, 2), "x1_mm": round(px1, 2), "y1_mm": round(py1, 2)},
        "lock_aspect": bool(slot.lock_aspect),
        "z_scale_mm": round(float(slot.z_scale_mm), 3),
        "zero_level": round(float(slot.zero_level), 3),
        "clip_to_solid_wood": bool(slot.clip_to_solid_wood),
        "available_solid_wood_area_mm2": round(solid_wood_area, 1),
        "crossed_through_hole_area_mm2": round(crossed_hole_area, 1),
        "enabled": bool(slot.enabled and sculpt_exists),
        "notes": slot.notes,
    }
    return status, warns


def _resample_canvas_heightmap_to_cad_grid(
    arr_canvas_mm: np.ndarray,
    *,
    canvas_w_mm: float,
    canvas_h_mm: float,
    x_cad_1d: np.ndarray,
    y_cad_1d: np.ndarray,
    min_x_c: float,
    max_y_c: float,
    ox: float,
    oy: float,
    flip_axis: str = "",
) -> np.ndarray:
    """
    Resample a top-down canvas-space heightmap `arr_canvas_mm` into `(len(y_cad_1d), len(x_cad_1d))`
    Y-up Front-aligned CAD grid coordinates. If `flip_axis` is `'x'` or `'y'` (for a Back-view map),
    align it back into Front CAD coordinates first.
    """
    src = np.asarray(arr_canvas_mm, dtype=np.float32)
    if src.ndim != 2 or src.size < 4:
        return np.zeros((len(y_cad_1d), len(x_cad_1d)), dtype=np.float32)

    fa = str(flip_axis or "").strip().lower()
    if fa.startswith("x"):
        src = np.fliplr(src)
    elif fa.startswith("y"):
        src = np.flipud(src)

    ah, aw = src.shape
    cw = max(1e-3, float(canvas_w_mm))
    ch = max(1e-3, float(canvas_h_mm))
    cad_x = (x_cad_1d - ox) + min_x_c
    cad_y = max_y_c - (y_cad_1d - oy)
    map_x = np.broadcast_to((cad_x / cw) * max(1, aw - 1), (len(y_cad_1d), len(x_cad_1d))).astype(np.float32)
    map_y = np.broadcast_to(((cad_y / ch) * max(1, ah - 1))[:, None], (len(y_cad_1d), len(x_cad_1d))).astype(np.float32)
    out = cv2.remap(
        src,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )
    return np.maximum(0.0, out).astype(np.float32)


def _resample_artwork_heightmap_to_cad_grid(
    arr_art_mm: np.ndarray,
    *,
    part_w_mm: float,
    part_h_mm: float,
    x_cad_1d: np.ndarray,
    y_cad_1d: np.ndarray,
    ox: float,
    oy: float,
) -> np.ndarray:
    """Resample an artwork-bounds top-down heightmap (`u in [0..part_w], v in [0..part_h]`) to CAD grid."""
    src = np.asarray(arr_art_mm, dtype=np.float32)
    if src.ndim != 2 or src.size < 4:
        return np.zeros((len(y_cad_1d), len(x_cad_1d)), dtype=np.float32)
    ah, aw = src.shape
    pw = max(1e-3, float(part_w_mm))
    ph = max(1e-3, float(part_h_mm))
    gx = x_cad_1d - ox
    gy = ph - (y_cad_1d - oy)
    map_x = np.broadcast_to((gx / pw) * max(1, aw - 1), (len(y_cad_1d), len(x_cad_1d))).astype(np.float32)
    map_y = np.broadcast_to(((gy / ph) * max(1, ah - 1))[:, None], (len(y_cad_1d), len(x_cad_1d))).astype(np.float32)
    out = cv2.remap(
        src,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )
    return np.maximum(0.0, out).astype(np.float32)


def _load_authoritative_surfaces_for_eval(
    doc: VectorDocument,
    x_cad_1d: np.ndarray,
    y_cad_1d: np.ndarray,
    min_x_c: float,
    max_y_c: float,
    part_w_mm: float,
    part_h_mm: float,
    ox: float,
    oy: float,
    flip_axis: str,
) -> tuple[np.ndarray, np.ndarray, float, float]:
    """
    Load authoritative Front & Back heightmaps from `doc.relief_model`:
    1) Baked 16-bit `assembled_relief` (when up to date on disk), or live fallback from `assembly_components`
    2) Relief Regions saved 16-bit results (`pro_depth_result_16bit_front`, `pro_depth_result_16bit_back`, or legacy `pro_depth_result_16bit`)
    Returns `(front_z_cad, back_z_cad_aligned, front_max_z, back_max_z)`.
    """
    ny, nx = len(y_cad_1d), len(x_cad_1d)
    front_out = np.zeros((ny, nx), dtype=np.float32)
    back_out = np.zeros((ny, nx), dtype=np.float32)
    front_max = 0.0
    back_max = 0.0

    rm = getattr(doc, "relief_model", None)
    if not isinstance(rm, dict):
        return front_out, back_out, 0.0, 0.0

    asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
    asm_comps = list(rm.get("assembly_components", []) or [])
    loaded_baked_front = False
    loaded_baked_back = False

    if asm_meta and bool(asm_meta.get("baked", True)):
        cw = float(asm_meta.get("canvas_w_mm") or getattr(doc, "physical_width_mm", part_w_mm) or part_w_mm)
        ch = float(asm_meta.get("canvas_h_mm") or getattr(doc, "physical_height_mm", part_h_mm) or part_h_mm)
        fa = str(asm_meta.get("flip_axis") or flip_axis or "x").lower()

        f_lp = str(asm_meta.get("front_local_path", "") or "").strip()
        f_max = float(asm_meta.get("front_max_z_mm", 0.0) or 0.0)
        if f_lp and f_max > 1e-4 and Path(f_lp).is_file():
            img_u16 = cv2.imread(f_lp, cv2.IMREAD_UNCHANGED)
            if img_u16 is not None and img_u16.ndim >= 2:
                if img_u16.ndim == 3:
                    img_u16 = img_u16[:, :, 0]
                denom = 65535.0 if img_u16.dtype == np.uint16 else 255.0
                f_mm = (img_u16.astype(np.float32) / denom) * f_max
                front_out = _resample_canvas_heightmap_to_cad_grid(
                    f_mm,
                    canvas_w_mm=cw,
                    canvas_h_mm=ch,
                    x_cad_1d=x_cad_1d,
                    y_cad_1d=y_cad_1d,
                    min_x_c=min_x_c,
                    max_y_c=max_y_c,
                    ox=ox,
                    oy=oy,
                    flip_axis="",
                )
                front_max = max(front_max, f_max)
                loaded_baked_front = True

        b_lp = str(asm_meta.get("back_local_path", "") or "").strip()
        b_max = float(asm_meta.get("back_max_z_mm", 0.0) or 0.0)
        if b_lp and b_max > 1e-4 and Path(b_lp).is_file():
            img_u16 = cv2.imread(b_lp, cv2.IMREAD_UNCHANGED)
            if img_u16 is not None and img_u16.ndim >= 2:
                if img_u16.ndim == 3:
                    img_u16 = img_u16[:, :, 0]
                denom = 65535.0 if img_u16.dtype == np.uint16 else 255.0
                b_mm = (img_u16.astype(np.float32) / denom) * b_max
                back_out = _resample_canvas_heightmap_to_cad_grid(
                    b_mm,
                    canvas_w_mm=cw,
                    canvas_h_mm=ch,
                    x_cad_1d=x_cad_1d,
                    y_cad_1d=y_cad_1d,
                    min_x_c=min_x_c,
                    max_y_c=max_y_c,
                    ox=ox,
                    oy=oy,
                    flip_axis=fa,
                )
                back_max = max(back_max, b_max)
                loaded_baked_back = True

    # Fallback: compose live from `assembly_components` if unbaked or missing PNG assets
    if asm_comps and not (loaded_baked_front and loaded_baked_back):
        from cnc_vector_studio.relief.component_assembly import (
            ReliefComponentItem,
            compose_assembly_for_doc,
        )

        items = [ReliefComponentItem.from_dict(c) for c in asm_comps if isinstance(c, dict)]
        has_visible_f = any(c.visible and str(c.face or "front").lower() != "back" for c in items)
        has_visible_b = any(c.visible and str(c.face or "front").lower() == "back" for c in items)
        need_f = has_visible_f and not loaded_baked_front
        need_b = has_visible_b and not loaded_baked_back
        if need_f or need_b:
            asm_res = compose_assembly_for_doc(
                doc,
                items,
                grid_max_dim=max(240, min(520, max(nx, ny))),
                flip_axis=flip_axis or "x",
            )
            cw = float(asm_res.get("canvas_w_mm") or getattr(doc, "physical_width_mm", part_w_mm) or part_w_mm)
            ch = float(asm_res.get("canvas_h_mm") or getattr(doc, "physical_height_mm", part_h_mm) or part_h_mm)
            fa = str(asm_res.get("flip_axis") or flip_axis or "x").lower()
            if need_f and asm_res.get("front_has_any"):
                f_arr = np.asarray(asm_res["front_z_mm"], dtype=np.float32)
                front_out = _resample_canvas_heightmap_to_cad_grid(
                    f_arr,
                    canvas_w_mm=cw,
                    canvas_h_mm=ch,
                    x_cad_1d=x_cad_1d,
                    y_cad_1d=y_cad_1d,
                    min_x_c=min_x_c,
                    max_y_c=max_y_c,
                    ox=ox,
                    oy=oy,
                    flip_axis="",
                )
                front_max = max(front_max, float(asm_res.get("front_max_z_mm", 0.0) or 0.0))
            if need_b and asm_res.get("back_has_any"):
                b_arr = np.asarray(asm_res["back_z_mm"], dtype=np.float32)
                back_out = _resample_canvas_heightmap_to_cad_grid(
                    b_arr,
                    canvas_w_mm=cw,
                    canvas_h_mm=ch,
                    x_cad_1d=x_cad_1d,
                    y_cad_1d=y_cad_1d,
                    min_x_c=min_x_c,
                    max_y_c=max_y_c,
                    ox=ox,
                    oy=oy,
                    flip_axis=fa,
                )
                back_max = max(back_max, float(asm_res.get("back_max_z_mm", 0.0) or 0.0))

    # Overlay / apply Relief Regions 16-bit saved heightmaps when present
    for rk in ("pro_depth_result_16bit_front", "pro_depth_result_16bit_back", "pro_depth_result_16bit"):
        res16 = rm.get(rk)
        if not isinstance(res16, dict):
            continue
        lp = str(res16.get("local_path", "") or "").strip()
        rmax = float(res16.get("max_z_mm", 0.0) or 0.0)
        if not lp or rmax <= 1e-4 or not Path(lp).is_file():
            continue
        rface = str(res16.get("face") or ("back" if rk.endswith("_back") else "front")).lower()
        # Avoid applying legacy key twice if face-specific keys also exist
        if rk == "pro_depth_result_16bit" and isinstance(rm.get(f"pro_depth_result_16bit_{rface}"), dict):
            continue
        img_u16 = cv2.imread(lp, cv2.IMREAD_UNCHANGED)
        if img_u16 is None or img_u16.ndim < 2:
            continue
        if img_u16.ndim == 3:
            img_u16 = img_u16[:, :, 0]
        denom = 65535.0 if img_u16.dtype == np.uint16 else 255.0
        r_mm = (img_u16.astype(np.float32) / denom) * rmax

        coord_space = str(res16.get("coordinate_space", "artwork") or "artwork").lower()
        rfa = str(res16.get("flip_axis") or flip_axis or "x").lower() if rface == "back" else ""
        if coord_space == "canvas":
            cw = float(res16.get("width_mm") or getattr(doc, "physical_width_mm", part_w_mm) or part_w_mm)
            ch = float(res16.get("height_mm") or getattr(doc, "physical_height_mm", part_h_mm) or part_h_mm)
            reg_cad = _resample_canvas_heightmap_to_cad_grid(
                r_mm,
                canvas_w_mm=cw,
                canvas_h_mm=ch,
                x_cad_1d=x_cad_1d,
                y_cad_1d=y_cad_1d,
                min_x_c=min_x_c,
                max_y_c=max_y_c,
                ox=ox,
                oy=oy,
                flip_axis=rfa,
            )
        else:
            if rfa.startswith("x"):
                r_mm = np.fliplr(r_mm)
            elif rfa.startswith("y"):
                r_mm = np.flipud(r_mm)
            reg_cad = _resample_artwork_heightmap_to_cad_grid(
                r_mm,
                part_w_mm=part_w_mm,
                part_h_mm=part_h_mm,
                x_cad_1d=x_cad_1d,
                y_cad_1d=y_cad_1d,
                ox=ox,
                oy=oy,
            )

        supersedes = str(res16.get("source_mode", "") or "").lower() == "assembled"
        if rface == "back":
            back_out = reg_cad if supersedes else np.maximum(back_out, reg_cad)
            back_max = rmax if supersedes else max(back_max, rmax)
        else:
            front_out = reg_cad if supersedes else np.maximum(front_out, reg_cad)
            front_max = rmax if supersedes else max(front_max, rmax)

    return front_out, back_out, float(front_max), float(back_max)


def evaluate_relief_model(
    doc: VectorDocument,
    spec: ReliefModelSpec | None = None,
    resolution_override_mm: float | None = None,
    macro_multiple: int = 1,
    respect_level_visibility: bool = True,
) -> ReliefEvaluationResult:
    """Evaluate front and back physical Z surfaces, signed boundary SDF, and CNC thickness checks."""
    if doc is None:
        raise ValueError("Cannot evaluate relief model: VectorDocument is None.")
    rm_dict = getattr(doc, "relief_model", None) if isinstance(getattr(doc, "relief_model", None), dict) else {}
    has_relief_src = bool(rm_dict.get("relief_source_only") or rm_dict.get("components") or rm_dict.get("pro_depth_backend"))
    if not doc.paths and not has_relief_src:
        raise ValueError("Cannot evaluate relief model: VectorDocument has no paths.")

    active_spec = spec if spec is not None else ReliefModelSpec.from_dict(getattr(doc, "relief_model", None))
    if resolution_override_mm is not None:
        step_mm = float(resolution_override_mm)
    elif active_spec.mesh_quality_mode == "adaptive_detail":
        step_mm = float(active_spec.fine_feature_resolution_mm or 0.25)
        if macro_multiple <= 1:
            coarse_step = max(step_mm, float(active_spec.coarse_field_resolution_mm or 1.0))
            macro_multiple = max(1, int(round(coarse_step / step_mm)))
    else:
        step_mm = float(active_spec.mesh_resolution_mm or 1.0)
    step_mm = max(0.20, min(4.0, step_mm))

    if doc.paths:
        outer_polys_c, hole_polys_c = _extract_cut_polygons_canvas_mm(doc)
        ab = compute_artwork_bounds(doc.paths, doc.mm_per_px, doc.canvas_width_px, doc.canvas_height_px)
        min_x_c = float(ab["min_x_mm"])
        max_x_c = float(ab["max_x_mm"])
        min_y_c = float(ab["min_y_mm"])
        max_y_c = float(ab["max_y_mm"])
    else:
        rso = rm_dict.get("relief_source_only") if isinstance(rm_dict.get("relief_source_only"), dict) else {}
        pw_fb = float(rm_dict.get("physical_width_mm") or rso.get("placed_width_mm") or getattr(doc, "physical_width_mm", 190.0) or 190.0)
        ph_fb = float(rm_dict.get("physical_height_mm") or rso.get("placed_height_mm") or getattr(doc, "physical_height_mm", 190.0) or 190.0)
        min_x_c, min_y_c, max_x_c, max_y_c = 0.0, 0.0, max(10.0, pw_fb), max(10.0, ph_fb)
        outer_polys_c = [np.array([[0.0, 0.0], [max_x_c, 0.0], [max_x_c, max_y_c], [0.0, max_y_c]], dtype=np.float32)]
        hole_polys_c = []
    part_w_mm = max(1.0, max_x_c - min_x_c)
    part_h_mm = max(1.0, max_y_c - min_y_c)

    if spec is not None:
        stock_th = max(1.0, float(active_spec.stock_thickness_mm or getattr(doc, "stock_thickness_mm", 24.0) or 24.0))
    else:
        stock_th = max(1.0, float(getattr(doc, "stock_thickness_mm", 0.0) or active_spec.stock_thickness_mm or 24.0))
    active_spec.stock_thickness_mm = stock_th

    if active_spec.origin_mode == "part_center_z_mid":
        ox, oy = -part_w_mm * 0.5, -part_h_mm * 0.5
        oz = -stock_th * 0.5
    elif active_spec.origin_mode == "canvas_g54_lower_left":
        ox = min_x_c
        oy = float(doc.physical_height_mm) - max_y_c
        oz = 0.0
    else:
        ox, oy = 0.0, 0.0
        oz = 0.0

    # Pad grid by >= 4 empty air cells around all sides, and align `(nx-1), (ny-1)` to `macro_multiple` when adaptive!
    pad_cells = max(4, macro_multiple)
    cells_x = max(16, int(math.ceil(part_w_mm / step_mm)) + 2 * pad_cells)
    cells_y = max(16, int(math.ceil(part_h_mm / step_mm)) + 2 * pad_cells)
    if macro_multiple > 1:
        if cells_x % macro_multiple != 0:
            cells_x += macro_multiple - (cells_x % macro_multiple)
        if cells_y % macro_multiple != 0:
            cells_y += macro_multiple - (cells_y % macro_multiple)
    nx = cells_x + 1
    ny = cells_y + 1

    x_cad_1d = (ox - pad_cells * step_mm + np.arange(nx, dtype=np.float32) * step_mm)
    y_cad_1d = (oy - pad_cells * step_mm + np.arange(ny, dtype=np.float32) * step_mm)

    # Supersample 4x to build an accurate sub-cell signed distance field `phi_mm` that preserves sharp petal tips & slits
    ss = 4
    ss_step = step_mm / float(ss)
    snx = (nx - 1) * ss + 1
    sny = (ny - 1) * ss + 1
    sx0 = float(x_cad_1d[0])
    sy0 = float(y_cad_1d[0])

    def _to_ss_pts(poly_c_mm: np.ndarray) -> np.ndarray:
        cad_x = (poly_c_mm[:, 0] - min_x_c) + ox
        cad_y = (max_y_c - poly_c_mm[:, 1]) + oy
        arr = np.empty((len(poly_c_mm), 2), dtype=np.int32)
        arr[:, 0] = np.round((cad_x - sx0) / ss_step).astype(np.int32)
        arr[:, 1] = np.round((cad_y - sy0) / ss_step).astype(np.int32)
        return arr

    ss_outer_u8 = np.zeros((sny, snx), dtype=np.uint8)
    ss_holes_u8 = np.zeros((sny, snx), dtype=np.uint8)
    if outer_polys_c:
        outer_ss_list = [_to_ss_pts(p) for p in outer_polys_c]
        cv2.fillPoly(ss_outer_u8, outer_ss_list, 255)
    if hole_polys_c:
        hole_ss_list = [_to_ss_pts(p) for p in hole_polys_c]
        cv2.fillPoly(ss_holes_u8, hole_ss_list, 255)
        # Keep razor-sharp pointed petal tips open at sub-cell resolution so Marching Squares does not blunt them
        cv2.polylines(ss_holes_u8, hole_ss_list, isClosed=True, color=255, thickness=1)

    ss_wood_u8 = np.where((ss_outer_u8 > 127) & (ss_holes_u8 == 0), 255, 0).astype(np.uint8)
    ss_wood_u8[0, :] = 0
    ss_wood_u8[-1, :] = 0
    ss_wood_u8[:, 0] = 0
    ss_wood_u8[:, -1] = 0

    dist_in = cv2.distanceTransform(ss_wood_u8, cv2.DIST_L2, 5) * ss_step
    dist_out = cv2.distanceTransform(255 - ss_wood_u8, cv2.DIST_L2, 5) * ss_step
    ss_phi = np.where(ss_wood_u8 > 127, dist_in - 0.5 * ss_step, -(dist_out - 0.5 * ss_step)).astype(np.float32)

    phi_mm = ss_phi[::ss, ::ss].copy()
    phi_mm = np.where(np.abs(phi_mm) < 1e-5, -1e-5, phi_mm).astype(np.float32)
    phi_mm[0, :] = -abs(step_mm)
    phi_mm[-1, :] = -abs(step_mm)
    phi_mm[:, 0] = -abs(step_mm)
    phi_mm[:, -1] = -abs(step_mm)

    phi_centers_mm = ss_phi[(ss // 2)::ss, (ss // 2)::ss].copy()

    wood_mask = phi_mm > 0.0
    hole_mask = (ss_outer_u8[::ss, ::ss] > 127) & (ss_holes_u8[::ss, ::ss] > 127)

    front_rec = max(0.0, float(active_spec.front_field_recess_mm))
    back_rec = max(0.0, float(active_spec.back_field_recess_mm))

    front_delta = np.zeros((ny, nx), dtype=np.float32)
    back_delta = np.zeros((ny, nx), dtype=np.float32)
    feature_detail_mask = np.zeros((ny, nx), dtype=bool)

    asm_front_z, asm_back_z_aligned, asm_front_max, asm_back_max = _load_authoritative_surfaces_for_eval(
        doc,
        x_cad_1d,
        y_cad_1d,
        min_x_c,
        max_y_c,
        part_w_mm,
        part_h_mm,
        ox,
        oy,
        active_spec.flip_axis,
    )
    if asm_front_max > 1e-4:
        front_delta = np.where(wood_mask, asm_front_z, 0.0).astype(np.float32)
        feature_detail_mask |= wood_mask & (asm_front_z > 0.05)
        front_rec = max(front_rec, asm_front_max)
    if asm_back_max > 1e-4:
        back_delta = np.where(wood_mask, asm_back_z_aligned, 0.0).astype(np.float32)
        feature_detail_mask |= wood_mask & (asm_back_z_aligned > 0.05)
        back_rec = max(back_rec, asm_back_max)

    front_field_z = oz + stock_th - front_rec
    back_field_z = oz + back_rec
    finished_field_th = max(0.2, front_field_z - back_field_z)
    warnings: list[dict[str, Any]] = []

    # Respect 3D Component Level visibility for preview ONLY (never silently remove from machining when respect_level_visibility=False!)
    hidden_levels: set[str] = set()
    if respect_level_visibility:
        rm_raw = getattr(doc, "relief_model", None)
        if isinstance(rm_raw, dict):
            ts_raw = rm_raw.get("two_sided_setup")
            if isinstance(ts_raw, dict):
                for lv in ts_raw.get("relief_levels") or []:
                    if isinstance(lv, dict) and not lv.get("visible", True):
                        hidden_levels.add(str(lv.get("level_id", "")))

    for comp in active_spec.components:
        if not comp.visible:
            continue
        if comp.level_id and comp.level_id in hidden_levels:
            continue
        if comp.is_test_placeholder:
            warnings.append({
                "severity": "info",
                "code": "test_placeholder_relief",
                "component_id": comp.component_id,
                "message": f"Component '{comp.name}' is marked as a test placeholder (not an authored production portrait).",
            })
        if comp.role == "reference" or comp.source_type == "reference_image":
            continue

        c_delta, c_mask = _evaluate_component_delta_mm(
            comp,
            doc,
            x_cad_1d,
            y_cad_1d,
            step_mm,
            min_x_c,
            max_y_c,
            part_w_mm,
            part_h_mm,
            (ox, oy),
            active_spec.flip_axis,
        )
        feature_detail_mask |= c_mask
        if np.any(c_mask & hole_mask):
            overlap_mm2 = float(np.count_nonzero(c_mask & hole_mask)) * (step_mm * step_mm)
            warnings.append({
                "severity": "warning",
                "code": "relief_overlaps_through_hole",
                "component_id": comp.component_id,
                "overlap_area_mm2": round(overlap_mm2, 2),
                "message": f"Component '{comp.name}' ({comp.face}) overlaps intentional through-hole(s) by {overlap_mm2:.1f} mm² (clipped to open air).",
            })
        if comp.face == "back":
            back_delta = _combine_surface_delta(back_delta, c_delta, c_mask, comp.combine_mode)
        else:
            front_delta = _combine_surface_delta(front_delta, c_delta, c_mask, comp.combine_mode)

    # Dilate `feature_detail_mask` slightly (by ~1.2 mm) so smooth ornament skirts & transitions stay finely meshed
    if np.any(feature_detail_mask):
        dil_r = max(2, int(math.ceil(1.2 / step_mm)))
        kern_f = np.ones((2 * dil_r + 1, 2 * dil_r + 1), np.uint8)
        feature_detail_mask = cv2.dilate(feature_detail_mask.astype(np.uint8), kern_f) > 0

    def _apply_face_depth_controls(
        delta_arr: np.ndarray,
        ctrl: dict[str, float] | None,
        face_name: str,
    ) -> np.ndarray:
        if not isinstance(ctrl, dict) or not np.any(wood_mask):
            return delta_arr
        ov_form = max(0.1, min(3.0, float(ctrl.get("overall_form", 1.0))))
        fn_det = max(0.0, min(3.0, float(ctrl.get("fine_detail", 1.0))))
        mid_g = max(0.35, min(2.5, float(ctrl.get("midtone_gamma", 1.0))))
        sm_str = max(0.0, min(1.0, float(ctrl.get("smooth_strength", 0.0))))
        base_lvl = max(-8.0, min(8.0, float(ctrl.get("base_level_mm", 0.0))))
        if (
            abs(ov_form - 1.0) < 1e-3
            and abs(fn_det - 1.0) < 1e-3
            and abs(mid_g - 1.0) < 1e-3
            and sm_str < 1e-3
            and abs(base_lvl) < 1e-3
        ):
            return delta_arr

        # Build persistent protection mask for this face (protects eyes, crown, narrow bridges from smoothing/edits)
        prot_mask = np.zeros_like(wood_mask, dtype=bool)
        for pr in getattr(active_spec, "protected_regions", []) or []:
            if not isinstance(pr, dict):
                continue
            if str(pr.get("face", "front")).lower() != face_name:
                continue
            pcx = ox + float(pr.get("cx_mm", 0.0))
            pcy = oy + float(pr.get("cy_mm", 0.0))
            prad = max(2.0, float(pr.get("radius_mm", 18.0)))
            dx2 = (x_cad_1d[None, :] - pcx) ** 2
            dy2 = (y_cad_1d[:, None] - pcy) ** 2
            prot_mask |= (dx2 + dy2) <= (prad * prad)

        d_in = np.where(wood_mask, delta_arr, 0.0).astype(np.float32)
        out_d = d_in.copy()

        # 1. Independent Overall Form vs Fine Detail frequency split
        if abs(ov_form - 1.0) >= 1e-3 or abs(fn_det - 1.0) >= 1e-3:
            sig_px = max(1.5, 4.5 / max(0.15, step_mm))
            low_f = cv2.GaussianBlur(out_d, (0, 0), sigmaX=sig_px, sigmaY=sig_px)
            high_f = out_d - low_f
            out_d = low_f * ov_form + high_f * fn_det

        # 2. Midtone curve (keeps low & high endpoints fixed while rounding cheek transitions)
        if abs(mid_g - 1.0) >= 1e-3:
            pos = out_d > 0.0
            if np.any(pos & wood_mask):
                pmax = max(1e-4, float(np.max(out_d[pos & wood_mask])))
                u = np.clip(out_d / pmax, 0.0, 1.0)
                out_d = np.where(pos, (np.power(u, mid_g) * pmax).astype(np.float32), out_d)

        # 3. Detail-protected local smoothing (bilateral edge preservation + protected_regions lock)
        if sm_str >= 1e-3:
            sm_sig = max(0.8, (1.2 + 3.2 * sm_str) / max(0.15, step_mm))
            smoothed = cv2.GaussianBlur(out_d, (0, 0), sigmaX=sm_sig, sigmaY=sm_sig)
            # Edge/detail protection: attenuate smoothing on steep fine engraving slopes
            gx = cv2.Sobel(out_d, cv2.CV_32F, 1, 0, ksize=3) / max(1e-3, 8.0 * step_mm)
            gy = cv2.Sobel(out_d, cv2.CV_32F, 0, 1, ksize=3) / max(1e-3, 8.0 * step_mm)
            slope = np.hypot(gx, gy)
            detail_keep = np.clip(slope / 1.2, 0.0, 0.85)
            blend = sm_str * (1.0 - detail_keep)
            out_d = out_d * (1.0 - blend) + smoothed * blend

        if abs(base_lvl) >= 1e-3:
            out_d = out_d + base_lvl

        # Strictly honor protected_regions (never modify protected areas) and wood_mask
        if np.any(prot_mask):
            out_d = np.where(prot_mask, d_in, out_d)
        return np.where(wood_mask, out_d, 0.0).astype(np.float32)

    front_delta = _apply_face_depth_controls(front_delta, getattr(active_spec, "front_depth_controls", None), "front")
    back_delta = _apply_face_depth_controls(back_delta, getattr(active_spec, "back_depth_controls", None), "back")

    # Carve physical 3D centerline engraving grooves (both explicit `engraved_grooves` and `centerline_engrave` vector strokes)
    def _carve_groove_polylines(
        target_delta: np.ndarray,
        polylines_part_mm: list[tuple[np.ndarray, float, float]],
    ) -> np.ndarray:
        if not polylines_part_mm or not np.any(wood_mask):
            return target_delta
        out_d = target_delta.copy()
        for pts_mm, g_width_mm, g_depth_mm in polylines_part_mm:
            if len(pts_mm) < 2 or g_width_mm <= 0.05 or g_depth_mm <= 0.01:
                continue
            stroke_u8 = np.zeros((ny, nx), dtype=np.uint8)
            ix = np.clip(np.rint((ox + pts_mm[:, 0] - float(x_cad_1d[0])) / step_mm), 0, nx - 1).astype(np.int32)
            iy = np.clip(np.rint((oy + pts_mm[:, 1] - float(y_cad_1d[0])) / step_mm), 0, ny - 1).astype(np.int32)
            cv2.polylines(stroke_u8, [np.column_stack([ix, iy])], isClosed=False, color=255, thickness=1)
            dist_mm = cv2.distanceTransform(255 - stroke_u8, cv2.DIST_L2, 5).astype(np.float32) * step_mm
            half_w = max(step_mm * 0.6, float(g_width_mm) * 0.5)
            in_g = wood_mask & (dist_mm <= half_w)
            if np.any(in_g):
                # Smooth V/U profile: full depth at centerline, smoothly tapering to 0 at +/- half_w
                u = np.clip(1.0 - (dist_mm / half_w), 0.0, 1.0)
                groove_cut = float(g_depth_mm) * u
                out_d = np.where(in_g, out_d - groove_cut, out_d)
                feature_detail_mask[in_g] = True
        return out_d

    front_grooves: list[tuple[np.ndarray, float, float]] = []
    back_grooves: list[tuple[np.ndarray, float, float]] = []
    for g in getattr(active_spec, "engraved_grooves", []) or []:
        if not isinstance(g, dict):
            continue
        pts_raw = g.get("points_part_mm") or []
        if len(pts_raw) < 2:
            continue
        arr_g = np.array([[float(pt[0]), float(pt[1])] for pt in pts_raw], dtype=np.float32)
        gw = float(g.get("width_mm", active_spec.centerline_groove_width_mm))
        gd = float(g.get("depth_mm", active_spec.centerline_groove_depth_mm))
        if str(g.get("face", "front")).lower() == "back":
            back_grooves.append((arr_g, gw, gd))
        else:
            front_grooves.append((arr_g, gw, gd))

    if getattr(active_spec, "carve_centerlines_in_stl", True):
        mp_doc = max(1e-6, float(doc.mm_per_px))
        gw_def = float(getattr(active_spec, "centerline_groove_width_mm", 2.0))
        gd_def = float(getattr(active_spec, "centerline_groove_depth_mm", 0.8))
        for p in doc.paths:
            if getattr(p, "geometry_kind", "") != "centerline_engrave":
                continue
            for sp in p.subpaths:
                pts_c = [(seg.start[0] * mp_doc - min_x_c, max_y_c - seg.start[1] * mp_doc) for seg in sp.segments]
                if sp.segments:
                    last_e = sp.segments[-1].end
                    pts_c.append((last_e[0] * mp_doc - min_x_c, max_y_c - last_e[1] * mp_doc))
                if len(pts_c) >= 2:
                    front_grooves.append((np.array(pts_c, dtype=np.float32), gw_def, gd_def))

    if front_grooves:
        front_delta = _carve_groove_polylines(front_delta, front_grooves)
    if back_grooves:
        back_delta = _carve_groove_polylines(back_delta, back_grooves)

    z_front_mm = (front_field_z + front_delta).astype(np.float32)
    z_back_mm = (back_field_z - back_delta).astype(np.float32)

    if active_spec.construction_mode == "single_blank":
        z_max_blank = oz + stock_th
        z_min_blank = oz
        if np.any(wood_mask & (z_front_mm > z_max_blank + 1e-3)):
            exc = float(np.max(z_front_mm[wood_mask]) - z_max_blank)
            warnings.append({
                "severity": "warning",
                "code": "front_exceeds_single_blank",
                "excess_mm": round(exc, 3),
                "message": (
                    f"Front raised relief exceeds {stock_th:.1f} mm single-blank top by {exc:.2f} mm. "
                    f"Increase Front Field Recess (>= {front_rec + exc:.2f} mm) or switch to Separately Applied Relief."
                ),
            })
            z_front_mm = np.minimum(z_front_mm, z_max_blank)
        if np.any(wood_mask & (z_back_mm < z_min_blank - 1e-3)):
            exc_b = float(z_min_blank - np.min(z_back_mm[wood_mask]))
            warnings.append({
                "severity": "warning",
                "code": "back_exceeds_single_blank",
                "excess_mm": round(exc_b, 3),
                "message": (
                    f"Back raised relief exceeds {stock_th:.1f} mm single-blank bottom by {exc_b:.2f} mm. "
                    f"Increase Back Field Recess (>= {back_rec + exc_b:.2f} mm) or switch to Separately Applied Relief."
                ),
            })
            z_back_mm = np.maximum(z_back_mm, z_min_blank)

    rem_mm = z_front_mm - z_back_mm
    cell_area = step_mm * step_mm
    if np.any(wood_mask):
        min_rem = float(np.min(rem_mm[wood_mask]))
        max_rem = float(np.max(rem_mm[wood_mask]))
    else:
        min_rem = 0.0
        max_rem = 0.0

    breakthrough_mask = wood_mask & (rem_mm <= 0.05)
    accidental_bt_cells = int(np.count_nonzero(breakthrough_mask))
    accidental_bt_area = accidental_bt_cells * cell_area
    accidental_bt_count = 0
    if accidental_bt_cells > 0:
        n_bt, _ = cv2.connectedComponents(breakthrough_mask.astype(np.uint8))
        accidental_bt_count = max(1, int(n_bt) - 1)
        warnings.append({
            "severity": "error",
            "code": "front_back_breakthrough",
            "regions": accidental_bt_count,
            "area_mm2": round(accidental_bt_area, 2),
            "message": f"CRITICAL: Front and back carvings intersect/break through in {accidental_bt_count} wood region(s) ({accidental_bt_area:.1f} mm²)!",
        })

    thin_mask = wood_mask & (rem_mm > 0.05) & (rem_mm < float(active_spec.min_web_warning_mm))
    thin_area = float(np.count_nonzero(thin_mask)) * cell_area
    if thin_area > 0.5:
        warnings.append({
            "severity": "warning",
            "code": "thin_remaining_web",
            "min_remaining_mm": round(min_rem, 2),
            "area_mm2": round(thin_area, 2),
            "message": f"Thin remaining wood web detected: min thickness {min_rem:.2f} mm < {active_spec.min_web_warning_mm:.1f} mm ({thin_area:.1f} mm²).",
        })

    if active_spec.stock_thickness_is_provisional:
        warnings.append({
            "severity": "info",
            "code": "provisional_stock_thickness",
            "stock_thickness_mm": round(stock_th, 2),
            "message": f"Stock thickness ({stock_th:.1f} mm) and ornament depths are PROVISIONAL — measure the actual planed hardwood blank with calipers before final CAM.",
        })

    # Evaluate Milestone 3 Front & Back Portrait Asset Slots
    fp_status, fp_warns = _evaluate_portrait_slot_status(
        active_spec.front_portrait_slot,
        float(x_cad_1d[0]),
        float(y_cad_1d[0]),
        step_mm,
        nx,
        ny,
        wood_mask,
        hole_mask,
        part_w_mm,
        part_h_mm,
        (ox, oy),
        active_spec.flip_axis,
    )
    bp_status, bp_warns = _evaluate_portrait_slot_status(
        active_spec.back_portrait_slot,
        float(x_cad_1d[0]),
        float(y_cad_1d[0]),
        step_mm,
        nx,
        ny,
        wood_mask,
        hole_mask,
        part_w_mm,
        part_h_mm,
        (ox, oy),
        active_spec.flip_axis,
    )
    warnings.extend(fp_warns)
    warnings.extend(bp_warns)

    holes_inside_u8 = ((ss_outer_u8 > 127) & (ss_holes_u8 > 127)).astype(np.uint8)
    n_h_lbls, _, h_stats, _ = cv2.connectedComponentsWithStats(holes_inside_u8)
    ss_cell_area_mm2 = (step_mm / float(ss)) ** 2
    min_hole_cells = max(3, int(np.ceil(2.0 / ss_cell_area_mm2)))
    intentional_holes = sum(1 for k in range(1, n_h_lbls) if int(h_stats[k, cv2.CC_STAT_AREA]) >= min_hole_cells)

    return ReliefEvaluationResult(
        spec=active_spec,
        grid_nx=nx,
        grid_ny=ny,
        step_mm=step_mm,
        pad_cells=pad_cells,
        part_min_x_canvas_mm=min_x_c,
        part_max_x_canvas_mm=max_x_c,
        part_min_y_canvas_mm=min_y_c,
        part_max_y_canvas_mm=max_y_c,
        part_width_mm=part_w_mm,
        part_height_mm=part_h_mm,
        origin_offset_xy_mm=(ox, oy),
        origin_offset_z_mm=oz,
        x_cad_1d=x_cad_1d,
        y_cad_1d=y_cad_1d,
        phi_mm=phi_mm,
        phi_centers_mm=phi_centers_mm,
        wood_mask=wood_mask,
        hole_mask=hole_mask,
        feature_detail_mask=feature_detail_mask,
        z_front_mm=z_front_mm,
        z_back_mm=z_back_mm,
        front_field_z_mm=front_field_z,
        back_field_z_mm=back_field_z,
        finished_field_thickness_mm=finished_field_th,
        min_remaining_thickness_mm=min_rem,
        max_remaining_thickness_mm=max_rem,
        intentional_hole_count=intentional_holes,
        accidental_breakthrough_count=accidental_bt_count,
        accidental_breakthrough_area_mm2=accidental_bt_area,
        thin_web_area_mm2=thin_area,
        portrait_slots_status={"front": fp_status, "back": bp_status},
        warnings=warnings,
    )


def sample_relief_section(
    eval_res: ReliefEvaluationResult,
    x0_mm: float | None = None,
    y0_mm: float | None = None,
    x1_mm: float | None = None,
    y1_mm: float | None = None,
    num_samples: int = 360,
) -> dict[str, Any]:
    """Sample `front_z_mm`, `back_z_mm`, feature height vs field, and remaining wood along any 2D cut line in CAD mm."""
    ox, oy = eval_res.origin_offset_xy_mm
    sec = eval_res.spec.section_line_mm or {}
    sx0 = float(x0_mm if x0_mm is not None else sec.get("x0_mm", ox))
    sy0 = float(y0_mm if y0_mm is not None else sec.get("y0_mm", oy + eval_res.part_height_mm * 0.52))
    sx1 = float(x1_mm if x1_mm is not None else sec.get("x1_mm", ox + eval_res.part_width_mm))
    sy1 = float(y1_mm if y1_mm is not None else sec.get("y1_mm", oy + eval_res.part_height_mm * 0.52))

    n = max(16, int(num_samples))
    ts = np.linspace(0.0, 1.0, n, dtype=np.float32)
    xs = sx0 + ts * (sx1 - sx0)
    ys = sy0 + ts * (sy1 - sy0)
    length_mm = float(math.hypot(sx1 - sx0, sy1 - sy0))
    s_dist = ts * length_mm

    gx = np.clip(np.round((xs - float(eval_res.x_cad_1d[0])) / eval_res.step_mm).astype(np.int32), 0, eval_res.grid_nx - 1)
    gy = np.clip(np.round((ys - float(eval_res.y_cad_1d[0])) / eval_res.step_mm).astype(np.int32), 0, eval_res.grid_ny - 1)

    is_wood = eval_res.wood_mask[gy, gx]
    is_hole = eval_res.hole_mask[gy, gx]
    fz = np.where(is_wood, eval_res.z_front_mm[gy, gx], np.nan)
    bz = np.where(is_wood, eval_res.z_back_mm[gy, gx], np.nan)
    rem = np.where(is_wood, fz - bz, 0.0)

    valid_rem = rem[is_wood]
    valid_fz = fz[is_wood]
    max_proud = float(np.max(valid_fz) - eval_res.front_field_z_mm) if len(valid_fz) else 0.0
    max_groove = float(eval_res.front_field_z_mm - np.min(valid_fz)) if len(valid_fz) else 0.0
    return {
        "x0_mm": round(sx0, 2),
        "y0_mm": round(sy0, 2),
        "x1_mm": round(sx1, 2),
        "y1_mm": round(sy1, 2),
        "length_mm": round(length_mm, 2),
        "original_stock_top_z_mm": round(eval_res.origin_offset_z_mm + eval_res.spec.stock_thickness_mm, 3),
        "original_stock_bottom_z_mm": round(eval_res.origin_offset_z_mm, 3),
        "finished_front_field_z_mm": round(eval_res.front_field_z_mm, 3),
        "finished_back_field_z_mm": round(eval_res.back_field_z_mm, 3),
        "max_feature_height_above_field_mm": round(max(0.0, max_proud), 3),
        "max_groove_depth_below_field_mm": round(max(0.0, max_groove), 3),
        "min_remaining_on_section_mm": round(float(np.min(valid_rem)), 3) if len(valid_rem) else 0.0,
        "max_remaining_on_section_mm": round(float(np.max(valid_rem)), 3) if len(valid_rem) else 0.0,
        "open_hole_samples": int(np.count_nonzero(is_hole)),
        "wood_samples": int(np.count_nonzero(is_wood)),
        "samples": [
            {
                "s_mm": round(float(s_dist[i]), 2),
                "x_mm": round(float(xs[i]), 2),
                "y_mm": round(float(ys[i]), 2),
                "is_wood": bool(is_wood[i]),
                "is_through_hole": bool(is_hole[i]),
                "front_z_mm": round(float(fz[i]), 3) if is_wood[i] else None,
                "back_z_mm": round(float(bz[i]), 3) if is_wood[i] else None,
                "height_vs_front_field_mm": round(float(fz[i] - eval_res.front_field_z_mm), 3) if is_wood[i] else None,
                "remaining_thickness_mm": round(float(rem[i]), 3) if is_wood[i] else 0.0,
            }
            for i in range(n)
        ],
    }


def render_relief_view_png(
    eval_res: ReliefEvaluationResult,
    view_mode: str = "finished_solid",
    width: int = 960,
    height: int = 960,
    azimuth_deg: float = -26.0,
    elevation_deg: float = 46.0,
    crop_box_cad_mm: tuple[float, float, float, float] | None = None,
    highlight_region_part_mm: dict[str, Any] | None = None,
    openings_overlay: list[dict[str, Any]] | None = None,
    out_layout_meta: dict[str, Any] | None = None,
    action_badge: str = "",
    show_alignment_overlay: bool = False,
    photo_overlay_rgb: np.ndarray | None = None,
    photo_overlay_opacity: float = 0.0,
    zoom_factor: float = 1.0,
    pan_x_norm: float = 0.0,
    pan_y_norm: float = 0.0,
    front_ref_rgb: np.ndarray | None = None,
    back_ref_rgb: np.ndarray | None = None,
    section_probe_t: float | None = None,
    interactive_lod: bool = False,
) -> bytes:
    """Render an offline, neutral matte-clay inspection image (`front`, `back`, `section`, `finished_solid`).

    Zero wood grain or gloss polish is applied so physical 3D shape and open through-holes are unmistakable.
    """
    canvas = np.full((height, width, 3), 24, dtype=np.uint8)
    canvas[:, :, 0] = 36
    canvas[:, :, 1] = 26
    canvas[:, :, 2] = 18

    ny, nx = eval_res.grid_ny, eval_res.grid_nx
    wood = eval_res.wood_mask
    step = eval_res.step_mm

    def _shade_heightfield(z_surf: np.ndarray, mask: np.ndarray, flip_x_view: bool = False) -> np.ndarray:
        zf = np.where(mask, z_surf, eval_res.front_field_z_mm).astype(np.float32)
        if flip_x_view:
            zf = zf[:, ::-1]
            m_use = mask[:, ::-1]
        else:
            m_use = mask
        zf = zf[::-1, :]
        m_use = m_use[::-1, :]

        # Exaggerate slope normal slightly (1.8x) for crisp clay inspection of 1..2 mm ornaments while keeping wood finish OFF!
        dz_dx = (cv2.Sobel(zf, cv2.CV_32F, 1, 0, ksize=3) / (8.0 * step)) * 1.8
        dz_dy = (cv2.Sobel(zf, cv2.CV_32F, 0, 1, ksize=3) / (8.0 * step)) * 1.8
        er = cv2.erode(m_use.astype(np.uint8) * 255, np.ones((3, 3), np.uint8), iterations=1)
        cliff = m_use & (er == 0)
        dz_dx[cliff] = 0.0
        dz_dy[cliff] = 0.0

        nx_s = -dz_dx
        ny_s = -dz_dy
        nz_s = np.ones_like(zf)
        inv = 1.0 / (np.sqrt(nx_s * nx_s + ny_s * ny_s + nz_s * nz_s) + 1e-6)
        nx_s *= inv
        ny_s *= inv
        nz_s *= inv

        ndotl = np.clip(nx_s * (-0.48) + ny_s * (-0.52) + nz_s * 0.71, 0.0, 1.0)
        ndot_fill = np.clip(nx_s * 0.35 + ny_s * 0.30 + nz_s * 0.88, 0.0, 1.0)
        # Subtle elevation cue (+/- 0.06) so raised vs recessed vs field is immediately legible in orthographic clay
        rel_elev = np.clip((zf - eval_res.front_field_z_mm) / 3.0, -1.0, 1.0) * 0.07
        lum = np.clip(0.26 + 0.58 * ndotl + 0.14 * ndot_fill + rel_elev, 0.06, 0.99)

        img_bgr = np.zeros((ny, nx, 3), dtype=np.uint8)
        img_bgr[:, :, 0] = 36
        img_bgr[:, :, 1] = 26
        img_bgr[:, :, 2] = 18
        clay_bgr = np.stack([
            np.clip(222.0 * lum, 0, 255),
            np.clip(216.0 * lum, 0, 255),
            np.clip(208.0 * lum, 0, 255),
        ], axis=-1).astype(np.uint8)
        img_bgr[m_use] = clay_bgr[m_use]
        return img_bgr

    mode = (view_mode or "finished_solid").lower().strip()

    if mode in ("front", "back"):
        if mode == "front":
            shaded = _shade_heightfield(eval_res.z_front_mm, wood, flip_x_view=False)
            title = f"FRONT RELIEF CLAY (Wood Finish OFF) · {eval_res.part_width_mm:.1f} x {eval_res.part_height_mm:.1f} mm"
        else:
            outward_back = -eval_res.z_back_mm
            shaded = _shade_heightfield(outward_back, wood, flip_x_view=(eval_res.spec.flip_axis == "x_center"))
            title = f"BACK RELIEF CLAY (Assembled Back View · Flip: {eval_res.spec.flip_axis})"

        if crop_box_cad_mm is not None:
            cx0, cy0, cx1, cy1 = crop_box_cad_mm
            x0_g, y0_g = float(eval_res.x_cad_1d[0]), float(eval_res.y_cad_1d[0])
            gx0 = max(0, min(nx - 2, int(round((cx0 - x0_g) / step))))
            gx1 = max(gx0 + 2, min(nx, int(round((cx1 - x0_g) / step))))
            # Remember `shaded` flipped Y so row 0 is `y_cad_max`!
            iy0 = max(0, min(ny - 2, ny - int(round((cy1 - y0_g) / step))))
            iy1 = max(iy0 + 2, min(ny, ny - int(round((cy0 - y0_g) / step))))
            shaded = shaded[iy0:iy1, gx0:gx1]
            title = f"CLAY CLOSE-UP (Wood Finish OFF) · X [{cx0:.1f}..{cx1:.1f}] Y [{cy0:.1f}..{cy1:.1f}] mm"

        sh_h, sh_w = shaded.shape[:2]
        avail_w = width - 80
        avail_h = height - 110
        sc = min(avail_w / float(max(1, sh_w)), avail_h / float(max(1, sh_h)))
        rw = max(10, int(round(sh_w * sc)))
        rh = max(10, int(round(sh_h * sc)))
        resized = cv2.resize(shaded, (rw, rh), interpolation=cv2.INTER_AREA if sc < 1.0 else cv2.INTER_LINEAR)
        x0 = (width - rw) // 2
        y0 = 56 + (avail_h - rh) // 2
        canvas[y0:y0 + rh, x0:x0 + rw] = resized

        if mode == "front" and photo_overlay_rgb is not None and photo_overlay_opacity > 0.01 and crop_box_cad_mm is None:
            op_a = max(0.0, min(1.0, float(photo_overlay_opacity)))
            ph_bgr = cv2.cvtColor(photo_overlay_rgb, cv2.COLOR_RGB2BGR)
            ph_res = cv2.resize(ph_bgr, (rw, rh), interpolation=cv2.INTER_AREA)
            roi_c = canvas[y0:y0 + rh, x0:x0 + rw]
            canvas[y0:y0 + rh, x0:x0 + rw] = cv2.addWeighted(ph_res, op_a, roi_c, 1.0 - op_a, 0.0)

        span_x = max(1e-3, float(eval_res.x_cad_1d[-1] - eval_res.x_cad_1d[0]))
        span_y = max(1e-3, float(eval_res.y_cad_1d[-1] - eval_res.y_cad_1d[0]))
        if isinstance(out_layout_meta, dict):
            out_layout_meta.update({
                "mode": mode,
                "x0_px": x0,
                "y0_px": y0,
                "rw_px": rw,
                "rh_px": rh,
                "x_cad_min": float(eval_res.x_cad_1d[0]),
                "y_cad_min": float(eval_res.y_cad_1d[0]),
                "span_x_mm": span_x,
                "span_y_mm": span_y,
                "part_w_mm": eval_res.part_width_mm,
                "part_h_mm": eval_res.part_height_mm,
                "flip_x": (mode == "back" and eval_res.spec.flip_axis == "x_center"),
            })

        def _part_mm_to_canvas_px(px_mm: float, py_mm: float) -> tuple[int, int]:
            x_eff = (eval_res.part_width_mm - px_mm) if (mode == "back" and eval_res.spec.flip_axis == "x_center") else px_mm
            x_cad = eval_res.origin_offset_xy_mm[0] + x_eff
            y_cad = eval_res.origin_offset_xy_mm[1] + py_mm
            ux = (x_cad - float(eval_res.x_cad_1d[0])) / span_x
            uy = 1.0 - (y_cad - float(eval_res.y_cad_1d[0])) / span_y
            return (int(round(x0 + ux * rw)), int(round(y0 + uy * rh)))

        if openings_overlay and crop_box_cad_mm is None:
            for op in openings_overlay:
                ocx = float(op.get("center_x_mm", 0.0))
                ocy = float(op.get("center_y_mm", 0.0))
                ow = float(op.get("width_mm", 6.0))
                oh = float(op.get("height_mm", 6.0))
                is_h = bool(op.get("is_hole", False))
                is_unc = bool(op.get("uncertain", False))
                if not is_h and not is_unc:
                    continue
                p_tl = _part_mm_to_canvas_px(ocx - ow * 0.5, ocy + oh * 0.5)
                p_br = _part_mm_to_canvas_px(ocx + ow * 0.5, ocy - oh * 0.5)
                col_bgr = (80, 220, 120) if is_h else (40, 180, 250)  # Green = Open Hole, Amber = Uncertain
                cv2.rectangle(canvas, (min(p_tl[0], p_br[0]), min(p_tl[1], p_br[1])), (max(p_tl[0], p_br[0]), max(p_tl[1], p_br[1])), col_bgr, 1, cv2.LINE_AA)

        if show_alignment_overlay and crop_box_cad_mm is None:
            # Translucent body & through-hole edge overlay to help align second-side artwork
            m_al = wood[:, ::-1] if (mode == "back" and eval_res.spec.flip_axis == "x_center") else wood
            m_al = (m_al[::-1, :].astype(np.uint8) * 255)
            edges = cv2.Canny(m_al, 80, 180)
            edges_r = cv2.resize(edges, (rw, rh), interpolation=cv2.INTER_NEAREST)
            ov_roi = canvas[y0:y0 + rh, x0:x0 + rw]
            edge_mask = edges_r > 0
            ov_roi[edge_mask] = (ov_roi[edge_mask].astype(np.float32) * 0.35 + np.array([60, 210, 255], dtype=np.float32) * 0.65).astype(np.uint8)

        if highlight_region_part_mm and crop_box_cad_mm is None:
            ov = canvas.copy()
            poly_pts = highlight_region_part_mm.get("polygon_part_mm")
            if poly_pts and len(poly_pts) >= 3:
                px_arr = np.array([_part_mm_to_canvas_px(float(pt[0]), float(pt[1])) for pt in poly_pts], dtype=np.int32)
                cv2.fillPoly(ov, [px_arr], (255, 220, 60))
                canvas = cv2.addWeighted(ov, 0.28, canvas, 0.72, 0.0)
                cv2.polylines(canvas, [px_arr], isClosed=True, color=(255, 240, 60), thickness=2, lineType=cv2.LINE_AA)
            else:
                hcx = float(highlight_region_part_mm.get("center_x_mm", 0.0))
                hcy = float(highlight_region_part_mm.get("center_y_mm", 0.0))
                hw = max(2.0, float(highlight_region_part_mm.get("width_mm", 12.0)))
                hh = max(2.0, float(highlight_region_part_mm.get("height_mm", 12.0)))
                c_px_pt = _part_mm_to_canvas_px(hcx, hcy)
                rx_px = max(4, int(round((hw * 0.5 / span_x) * rw)))
                ry_px = max(4, int(round((hh * 0.5 / span_y) * rh)))
                cv2.ellipse(ov, c_px_pt, (rx_px, ry_px), 0.0, 0.0, 360.0, (255, 220, 60), -1, cv2.LINE_AA)
                canvas = cv2.addWeighted(ov, 0.28, canvas, 0.72, 0.0)
                cv2.ellipse(canvas, c_px_pt, (rx_px, ry_px), 0.0, 0.0, 360.0, (255, 240, 60), 2, cv2.LINE_AA)
                cv2.circle(canvas, c_px_pt, 3, (255, 240, 60), -1, cv2.LINE_AA)

        if action_badge:
            cv2.rectangle(canvas, (20, 44), (min(width - 20, 20 + len(action_badge) * 10 + 28), 72), (30, 58, 138), -1)
            cv2.putText(canvas, action_badge, (30, 63), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (255, 255, 255), 1, cv2.LINE_AA)

        if mode == "front" and crop_box_cad_mm is None:
            sec = eval_res.spec.section_line_mm or {}
            x_s0 = float(sec.get("x0_mm", 0.0))
            y_s0 = float(sec.get("y0_mm", 450.0))
            x_s1 = float(sec.get("x1_mm", eval_res.part_width_mm))
            y_s1 = float(sec.get("y1_mm", 450.0))
            px0_l = int(round(x0 + ((x_s0 - float(eval_res.x_cad_1d[0])) / span_x) * rw))
            py0_l = int(round(y0 + (1.0 - (y_s0 - float(eval_res.y_cad_1d[0])) / span_y) * rh))
            px1_l = int(round(x0 + ((x_s1 - float(eval_res.x_cad_1d[0])) / span_x) * rw))
            py1_l = int(round(y0 + (1.0 - (y_s1 - float(eval_res.y_cad_1d[0])) / span_y) * rh))
            cv2.line(canvas, (px0_l, py0_l), (px1_l, py1_l), (80, 190, 255), 2, cv2.LINE_AA)

        cv2.putText(canvas, title, (22, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (241, 245, 249), 2, cv2.LINE_AA)
        sub = (
            f"Open Through-Holes: {eval_res.intentional_hole_count}  |  "
            f"Field Z: {eval_res.front_field_z_mm:.2f} mm  |  Min Web: {eval_res.min_remaining_thickness_mm:.2f} mm  |  "
            f"Blank: {eval_res.spec.stock_thickness_mm:.1f} mm ({'Provisional' if eval_res.spec.stock_thickness_is_provisional else 'Confirmed'})"
        )
        cv2.putText(canvas, sub, (22, height - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (148, 163, 184), 1, cv2.LINE_AA)

    elif mode == "section":
        sec_data = sample_relief_section(eval_res, num_samples=480)
        canvas[:, :] = (248, 249, 250)

        # Compute authoritative global thinnest point across the entire 3D model (exact STL grid!)
        web_grid = (eval_res.z_front_mm - eval_res.z_back_mm).astype(np.float32)
        if np.any(wood):
            web_masked = np.where(wood, web_grid, 1e9)
            flat_min = int(np.argmin(web_masked))
            my_i, mx_i = divmod(flat_min, nx)
            ox_m, oy_m = eval_res.origin_offset_xy_mm
            min_model_dict = {
                "x_mm": round(float(eval_res.x_cad_1d[mx_i] - ox_m), 2),
                "y_mm": round(float(eval_res.y_cad_1d[my_i] - oy_m), 2),
                "front_z_mm": round(float(eval_res.z_front_mm[my_i, mx_i]), 2),
                "back_z_mm": round(float(eval_res.z_back_mm[my_i, mx_i]), 2),
                "web_mm": round(float(web_grid[my_i, mx_i]), 2),
            }
        else:
            min_model_dict = {"x_mm": 0.0, "y_mm": 0.0, "front_z_mm": 0.0, "back_z_mm": 0.0, "web_mm": 0.0}

        samples = sec_data["samples"]
        s_max = max(0.5, float(sec_data["length_mm"]))
        part_w_m = max(1.0, float(eval_res.part_width_mm))
        part_h_m = max(1.0, float(eval_res.part_height_mm))
        flip_ax = str(eval_res.spec.flip_axis or "x_center")

        # Find thinnest solid wood point on the current slice
        wood_smps = [(i, smp) for i, smp in enumerate(samples) if smp["is_wood"]]
        if wood_smps:
            min_i, min_s = min(wood_smps, key=lambda kv: float(kv[1]["remaining_thickness_mm"]))
            min_slice_dict = {
                "t": round(min_i / max(1, len(samples) - 1), 4),
                "s_mm": round(float(min_s["s_mm"]), 2),
                "x_mm": round(float(min_s["x_mm"]), 2),
                "y_mm": round(float(min_s["y_mm"]), 2),
                "front_z_mm": round(float(min_s["front_z_mm"]), 2),
                "back_z_mm": round(float(min_s["back_z_mm"]), 2),
                "web_mm": round(float(min_s["remaining_thickness_mm"]), 2),
            }
        else:
            min_slice_dict = None

        # Active probe point along the slice (0..1); defaults to thinnest point on this slice
        if section_probe_t is not None:
            pt_t = max(0.0, min(1.0, float(section_probe_t)))
        elif min_slice_dict is not None:
            pt_t = float(min_slice_dict["t"])
        else:
            pt_t = 0.5
        probe_idx = max(0, min(len(samples) - 1, int(round(pt_t * (len(samples) - 1)))))
        ps = samples[probe_idx]
        probe_dict = {
            "t": round(pt_t, 4),
            "s_mm": round(float(ps["s_mm"]), 2),
            "x_mm": round(float(ps["x_mm"]), 2),
            "y_mm": round(float(ps["y_mm"]), 2),
            "front_z_mm": round(float(ps["front_z_mm"]), 2) if ps["is_wood"] else None,
            "back_z_mm": round(float(ps["back_z_mm"]), 2) if ps["is_wood"] else None,
            "web_mm": round(float(ps["remaining_thickness_mm"]), 2) if ps["is_wood"] else 0.0,
            "is_wood": bool(ps["is_wood"]),
            "status": "SOLID WOOD" if ps["is_wood"] else "THROUGH-CUT HOLE",
        }

        # Header banner (cleanly fitted inside width)
        is_vert = abs(float(sec_data["x1_mm"]) - float(sec_data["x0_mm"])) < abs(float(sec_data["y1_mm"]) - float(sec_data["y0_mm"]))
        orient_lbl = f"VERTICAL @ X={sec_data['x0_mm']:.1f} mm" if is_vert else f"HORIZONTAL @ Y={sec_data['y0_mm']:.1f} mm"
        hdr_title = f"TWO-SIDED CROSS-SECTION  |  {orient_lbl}  |  Flip: {flip_ax}"
        hdr_sc = 0.50 if width >= 900 else 0.42
        cv2.putText(canvas, hdr_title, (16, 26), cv2.FONT_HERSHEY_SIMPLEX, hdr_sc, (15, 23, 42), 2, cv2.LINE_AA)
        prov_tag = " [Provisional]" if eval_res.spec.stock_thickness_is_provisional else ""
        sub_hdr = (
            f"Blank: 0..{sec_data['original_stock_top_z_mm']:.1f} mm{prov_tag}  |  "
            f"Slice Min: {sec_data['min_remaining_on_section_mm']:.2f} mm  |  "
            f"Model Min: {min_model_dict['web_mm']:.2f} mm @ ({min_model_dict['x_mm']:.1f}, {min_model_dict['y_mm']:.1f})"
        )
        sub_sc = 0.39 if width >= 900 else 0.34
        cv2.putText(canvas, sub_hdr, (16, 48), cv2.FONT_HERSHEY_SIMPLEX, sub_sc, (51, 65, 85), 1, cv2.LINE_AA)

        # 3-panel layout: [Front Ref Thumb] | [Cross-Section Graph] | [Back Ref Thumb]
        top_y = 62
        bot_y = height - 48
        panel_h = max(180, bot_y - top_y)
        thumb_w = max(130, min(220, int(width * 0.21)))
        gap = 12
        fx0, fy0, fw, fh = 14, top_y, thumb_w, panel_h
        bx0, by0, bw, bh = width - 14 - thumb_w, top_y, thumb_w, panel_h
        gx0 = fx0 + fw + gap + 30
        gx1 = bx0 - gap - 8
        gw = max(220, gx1 - gx0)
        gy0 = top_y + 42
        gh = max(140, panel_h - 50)

        def _render_thumb_panel(x_box: int, y_box: int, w_box: int, h_box: int, ref_rgb: np.ndarray | None, face_tag: str, flip_x_thumb: bool) -> list[int]:
            cv2.rectangle(canvas, (x_box, y_box), (x_box + w_box, y_box + h_box), (226, 232, 240), -1)
            cv2.rectangle(canvas, (x_box, y_box), (x_box + w_box, y_box + h_box), (148, 163, 184), 1)
            hdr_t = f"{face_tag} REF PHOTO" + (" (Flip X)" if flip_x_thumb else "")
            cv2.putText(canvas, hdr_t, (x_box + 6, y_box + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.37, (15, 23, 42), 1, cv2.LINE_AA)
            cv2.putText(canvas, "Reference Only (drag slice)", (x_box + 6, y_box + h_box - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.33, (71, 85, 105), 1, cv2.LINE_AA)
            inner_x, inner_y = x_box + 6, y_box + 22
            inner_w, inner_h = max(20, w_box - 12), max(20, h_box - 40)
            # Aspect-preserving fit of the physical cross silhouette inside (inner_w, inner_h)
            sc = min(inner_w / part_w_m, inner_h / part_h_m)
            rw_t = max(16, int(round(part_w_m * sc)))
            rh_t = max(16, int(round(part_h_m * sc)))
            rx_t = inner_x + (inner_w - rw_t) // 2
            ry_t = inner_y + (inner_h - rh_t) // 2

            if ref_rgb is not None and ref_rgb.size > 0:
                ref_bgr = cv2.cvtColor(ref_rgb, cv2.COLOR_RGB2BGR)
                rs_img = cv2.resize(ref_bgr, (rw_t, rh_t), interpolation=cv2.INTER_AREA)
                canvas[ry_t:ry_t + rh_t, rx_t:rx_t + rw_t] = rs_img
            else:
                # Fallback shaded relief silhouette if photo unavailable
                z_src = eval_res.z_front_mm[::-1, :] if not flip_x_thumb else (-eval_res.z_back_mm[::-1, ::-1])
                m_src = wood[::-1, :] if not flip_x_thumb else wood[::-1, ::-1]
                z_lo_t = float(np.percentile(z_src[m_src], 2)) if np.any(m_src) else 0.0
                z_hi_t = float(np.percentile(z_src[m_src], 98)) if np.any(m_src) else 1.0
                norm_z = np.clip((z_src - z_lo_t) / max(1e-3, z_hi_t - z_lo_t), 0.0, 1.0)
                shade = np.where(m_src, (105 + norm_z * 115).astype(np.uint8), 32)
                rgb_fb = np.stack([shade, shade, shade], axis=-1)
                canvas[ry_t:ry_t + rh_t, rx_t:rx_t + rw_t] = cv2.resize(rgb_fb, (rw_t, rh_t), interpolation=cv2.INTER_AREA)

            def _part_to_thumb(px_m: float, py_m: float) -> tuple[int, int]:
                ux = ((part_w_m - px_m) if flip_x_thumb else px_m) / part_w_m
                uy = 1.0 - (py_m / part_h_m)
                return (
                    int(round(rx_t + max(0.0, min(1.0, ux)) * rw_t)),
                    int(round(ry_t + max(0.0, min(1.0, uy)) * rh_t)),
                )

            # Draw current slice line in bright gold/amber
            p_l0 = _part_to_thumb(float(sec_data["x0_mm"]), float(sec_data["y0_mm"]))
            p_l1 = _part_to_thumb(float(sec_data["x1_mm"]), float(sec_data["y1_mm"]))
            cv2.line(canvas, p_l0, p_l1, (15, 23, 42), 4, cv2.LINE_AA)
            cv2.line(canvas, p_l0, p_l1, (0, 200, 255), 2, cv2.LINE_AA)

            # Draw thinnest point on this slice (red diamond)
            if min_slice_dict is not None:
                pm_x, pm_y = _part_to_thumb(min_slice_dict["x_mm"], min_slice_dict["y_mm"])
                dm = np.array([[pm_x, pm_y - 6], [pm_x + 6, pm_y], [pm_x, pm_y + 6], [pm_x - 6, pm_y]], dtype=np.int32)
                cv2.fillPoly(canvas, [dm], (40, 40, 235))
                cv2.polylines(canvas, [dm], True, (255, 255, 255), 1, cv2.LINE_AA)

            # Draw active probe crosshair (bright cyan)
            pr_x, pr_y = _part_to_thumb(probe_dict["x_mm"], probe_dict["y_mm"])
            cv2.circle(canvas, (pr_x, pr_y), 7, (15, 23, 42), 3, cv2.LINE_AA)
            cv2.circle(canvas, (pr_x, pr_y), 7, (255, 235, 0), 2, cv2.LINE_AA)
            cv2.line(canvas, (pr_x - 10, pr_y), (pr_x + 10, pr_y), (255, 235, 0), 1, cv2.LINE_AA)
            cv2.line(canvas, (pr_x, pr_y - 10), (pr_x, pr_y + 10), (255, 235, 0), 1, cv2.LINE_AA)
            return [rx_t, ry_t, rw_t, rh_t]

        front_rect = _render_thumb_panel(fx0, fy0, fw, fh, front_ref_rgb, "FRONT", False)
        back_rect = _render_thumb_panel(bx0, by0, bw, bh, back_ref_rgb, "BACK", flip_ax == "x_center")

        # Center Graph Frame
        cv2.rectangle(canvas, (gx0, gy0), (gx0 + gw, gy0 + gh), (255, 255, 255), -1)
        cv2.rectangle(canvas, (gx0, gy0), (gx0 + gw, gy0 + gh), (148, 163, 184), 1)

        z_lo = eval_res.origin_offset_z_mm - 2.0
        z_hi = eval_res.origin_offset_z_mm + eval_res.spec.stock_thickness_mm + 2.5

        def _pt_px(s_val: float, z_val: float) -> tuple[int, int]:
            px = int(round(gx0 + (s_val / s_max) * gw))
            py = int(round(gy0 + gh * (1.0 - (z_val - z_lo) / max(1e-3, z_hi - z_lo))))
            return (px, py)

        # Stock top & bottom lines + Z axis labels
        _, y_top_blank = _pt_px(0.0, sec_data["original_stock_top_z_mm"])
        _, y_bot_blank = _pt_px(0.0, sec_data["original_stock_bottom_z_mm"])
        cv2.line(canvas, (gx0, y_top_blank), (gx0 + gw, y_top_blank), (148, 163, 184), 1, cv2.LINE_AA)
        cv2.line(canvas, (gx0, y_bot_blank), (gx0 + gw, y_bot_blank), (148, 163, 184), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"{sec_data['original_stock_top_z_mm']:.0f}", (gx0 - 28, y_top_blank + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (71, 85, 105), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"{sec_data['original_stock_bottom_z_mm']:.0f}", (gx0 - 22, y_bot_blank + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (71, 85, 105), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"Stock Top {sec_data['original_stock_top_z_mm']:.1f} mm (Front)", (gx0 + 6, max(gy0 + 13, y_top_blank - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (100, 116, 139), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"Stock Bottom {sec_data['original_stock_bottom_z_mm']:.1f} mm (Back)", (gx0 + 6, min(gy0 + gh - 5, y_bot_blank + 13)), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (100, 116, 139), 1, cv2.LINE_AA)

        # Retained wood body polygon runs & labeled white through-hole gaps
        run: list[dict[str, Any]] = []
        runs: list[list[dict[str, Any]]] = []
        hole_runs: list[tuple[float, float]] = []
        h_start: float | None = None
        for smp in samples:
            if smp["is_wood"]:
                if h_start is not None:
                    hole_runs.append((h_start, float(smp["s_mm"])))
                    h_start = None
                run.append(smp)
            else:
                if h_start is None and runs:
                    h_start = float(smp["s_mm"])
                if run:
                    runs.append(run)
                    run = []
        if run:
            runs.append(run)

        for seg_run in runs:
            if len(seg_run) < 2:
                continue
            top_pts = [_pt_px(s["s_mm"], float(s["front_z_mm"])) for s in seg_run]
            bot_pts = [_pt_px(s["s_mm"], float(s["back_z_mm"])) for s in reversed(seg_run)]
            poly = np.array(top_pts + bot_pts, dtype=np.int32)
            cv2.fillPoly(canvas, [poly], (190, 206, 222))
            cv2.polylines(canvas, [np.array(top_pts, dtype=np.int32)], False, (205, 110, 10), 2, cv2.LINE_AA)
            cv2.polylines(canvas, [np.array(bot_pts, dtype=np.int32)], False, (10, 110, 215), 2, cv2.LINE_AA)

        # Label interior white through-hole gaps cleanly
        mid_y_gap = int(0.5 * (y_top_blank + y_bot_blank))
        for hs0, hs1 in hole_runs:
            gx_a, _ = _pt_px(hs0, 0.0)
            gx_b, _ = _pt_px(hs1, 0.0)
            if (gx_b - gx_a) >= 26:
                cv2.putText(canvas, "HOLE", (int(0.5 * (gx_a + gx_b)) - 16, mid_y_gap), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (148, 163, 184), 1, cv2.LINE_AA)

        # Mark thinnest point on current slice (red vertical line + callout)
        if min_slice_dict is not None:
            mx_top, my_top = _pt_px(min_slice_dict["s_mm"], min_slice_dict["front_z_mm"])
            mx_bot, my_bot = _pt_px(min_slice_dict["s_mm"], min_slice_dict["back_z_mm"])
            cv2.line(canvas, (mx_top, my_top), (mx_bot, my_bot), (40, 40, 235), 2, cv2.LINE_AA)
            cv2.circle(canvas, (mx_top, my_top), 4, (40, 40, 235), -1)
            cv2.circle(canvas, (mx_bot, my_bot), 4, (40, 40, 235), -1)
            lbl_min = f"Thinnest: {min_slice_dict['web_mm']:.2f} mm"
            tx_m = max(gx0 + 6, min(gx0 + gw - 130, mx_top - 45))
            cv2.putText(canvas, lbl_min, (tx_m, min(gy0 + gh - 18, my_bot + 16)), cv2.FONT_HERSHEY_SIMPLEX, 0.37, (30, 30, 210), 1, cv2.LINE_AA)

        # Active interactive probe vertical cursor + 2-line HUD bar clipped cleanly inside [gx0, gx0 + gw]
        pr_gx, _ = _pt_px(probe_dict["s_mm"], 0.0)
        cv2.line(canvas, (pr_gx, gy0), (pr_gx, gy0 + gh), (220, 180, 0), 2, cv2.LINE_AA)
        if probe_dict["is_wood"]:
            _, py_fz = _pt_px(probe_dict["s_mm"], float(probe_dict["front_z_mm"]))
            _, py_bz = _pt_px(probe_dict["s_mm"], float(probe_dict["back_z_mm"]))
            cv2.circle(canvas, (pr_gx, py_fz), 5, (255, 235, 0), -1)
            cv2.circle(canvas, (pr_gx, py_bz), 5, (255, 235, 0), -1)
            hud_l1 = f"PROBE ({probe_dict['x_mm']:.1f}, {probe_dict['y_mm']:.1f}) mm  [SOLID WOOD]"
            hud_l2 = f"Front Z: {probe_dict['front_z_mm']:.2f} | Back Z: {probe_dict['back_z_mm']:.2f} | Web: {probe_dict['web_mm']:.2f} mm"
            hud_bg = (15, 23, 42)
        else:
            hud_l1 = f"PROBE ({probe_dict['x_mm']:.1f}, {probe_dict['y_mm']:.1f}) mm  [THROUGH-CUT HOLE]"
            hud_l2 = "Web: 0.00 mm — Open Through Both Faces"
            hud_bg = (120, 53, 15)
        cv2.rectangle(canvas, (gx0, top_y), (gx0 + gw, top_y + 38), hud_bg, -1)
        hud_sc = 0.36 if gw >= 360 else 0.32
        cv2.putText(canvas, hud_l1, (gx0 + 8, top_y + 15), cv2.FONT_HERSHEY_SIMPLEX, hud_sc, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(canvas, hud_l2, (gx0 + 8, top_y + 32), cv2.FONT_HERSHEY_SIMPLEX, hud_sc, (226, 232, 240), 1, cv2.LINE_AA)

        info_line = (
            f"Slice Web: Min {sec_data['min_remaining_on_section_mm']:.2f} / Max {sec_data['max_remaining_on_section_mm']:.2f} mm  |  "
            f"Holes: {sec_data['open_hole_samples']} samples  |  Click graph to probe, drag photos to move slice"
        )
        foot_sc = 0.39 if width >= 900 else 0.33
        cv2.putText(canvas, info_line, (16, height - 18), cv2.FONT_HERSHEY_SIMPLEX, foot_sc, (30, 41, 59), 1, cv2.LINE_AA)

        if isinstance(out_layout_meta, dict):
            out_layout_meta.update({
                "mode": "section",
                "front_thumb_rect": front_rect,
                "graph_rect": [gx0, gy0, gw, gh],
                "back_thumb_rect": back_rect,
                "part_w_mm": part_w_m,
                "part_h_mm": part_h_m,
                "flip_axis": flip_ax,
                "is_vertical": is_vert,
                "probe": probe_dict,
                "min_web_slice": min_slice_dict,
                "min_web_model": min_model_dict,
                "section_line_mm": {
                    "x0_mm": float(sec_data["x0_mm"]),
                    "y0_mm": float(sec_data["y0_mm"]),
                    "x1_mm": float(sec_data["x1_mm"]),
                    "y1_mm": float(sec_data["y1_mm"]),
                },
            })

    else:
        # True continuous, antialiased Z-buffered 3D heightfield + vertical wall renderer.
        # Replaces the legacy 36-slice stacker so zoomed-in cheeks, noses, and petal openings render smoothly with zero stair-stepping.
        m_img = wood[::-1, :]
        zf_img = eval_res.z_front_mm[::-1, :].astype(np.float32)
        zb_img = eval_res.z_back_mm[::-1, :].astype(np.float32)

        az = math.radians(azimuth_deg)
        el = math.radians(elevation_deg)
        ca, sa = math.cos(az), math.sin(az)
        se, ce = math.sin(el), math.cos(el)
        cw = float(eval_res.part_width_mm)
        ch = float(eval_res.part_height_mm)
        st_th = float(eval_res.spec.stock_thickness_mm)
        z0 = float(eval_res.origin_offset_z_mm)
        z_mid = z0 + st_th * 0.5

        zoom = max(0.35, min(12.0, float(zoom_factor)))
        # Exact projected 3D bounding-box fit so the model is NEVER clipped at Fit (zoom=1.0)
        # regardless of azimuth, elevation, part aspect ratio, or window dimensions.
        hx, hy, hz = cw * 0.5, ch * 0.5, st_th * 0.5
        corners_x = np.array([-hx, hx, -hx, hx, -hx, hx, -hx, hx], dtype=np.float64)
        corners_y = np.array([-hy, -hy, hy, hy, -hy, -hy, hy, hy], dtype=np.float64)
        corners_z = np.array([-hz, -hz, -hz, -hz, hz, hz, hz, hz], dtype=np.float64)
        c_rx = corners_x * ca - corners_y * sa
        c_ry = corners_x * sa + corners_y * ca
        c_sy = c_ry * se - corners_z * ce
        proj_w_mm = max(10.0, float(np.max(c_rx) - np.min(c_rx)))
        proj_h_mm = max(10.0, float(np.max(c_sy) - np.min(c_sy)))
        pad_top = max(58.0, float(height) * 0.09)
        pad_bot = max(78.0, float(height) * 0.13)
        pad_x = max(28.0, float(width) * 0.05)
        avail_w = max(80.0, float(width) - 2.0 * pad_x)
        avail_h = max(80.0, float(height) - pad_top - pad_bot)
        px_mm_base = min(avail_w / proj_w_mm, avail_h / proj_h_mm) * 0.94
        scale = px_mm_base * zoom
        cx_s = width * 0.5 + float(pan_x_norm) * width
        cy_s = pad_top + avail_h * 0.5 + float(pan_y_norm) * height

        # Use true physical relief height (mild 1.35x relief clarity boost in 3D clay so cheeks & noses read naturally like Blender)
        f_field = float(eval_res.front_field_z_mm)
        b_field = float(eval_res.back_field_z_mm)
        zf_vis = f_field + (zf_img - f_field) * 1.35
        zb_vis = b_field + (zb_img - b_field) * 1.35

        # Determine visible part sub-window in grid coordinates so zooming in stays fast AND ultra-sharp
        xs_mm_full = np.linspace(-cw * 0.5, cw * 0.5, nx, dtype=np.float32)
        ys_mm_full = np.linspace(-ch * 0.5, ch * 0.5, ny, dtype=np.float32)
        if zoom > 1.05:
            # Coarse 64x64 visibility probe to tightly bracket the on-screen region
            p_step_y = max(1, ny // 64)
            p_step_x = max(1, nx // 64)
            px_g, py_g = np.meshgrid(xs_mm_full[::p_step_x], ys_mm_full[::p_step_y])
            rx_p = px_g * ca - py_g * sa
            ry_p = px_g * sa + py_g * ca
            sx_p = cx_s + rx_p * scale
            sy_p = cy_s + ry_p * se * scale
            pad_px = max(90.0, st_th * ce * scale + 60.0)
            vis_p = (sx_p >= -pad_px) & (sx_p <= width + pad_px) & (sy_p >= -pad_px) & (sy_p <= height + pad_px)
            if np.any(vis_p):
                vy, vx = np.where(vis_p)
                r0 = max(0, int(vy.min()) * p_step_y - p_step_y * 2)
                r1 = min(ny, int(vy.max() + 1) * p_step_y + p_step_y * 2)
                c0 = max(0, int(vx.min()) * p_step_x - p_step_x * 2)
                c1 = min(nx, int(vx.max() + 1) * p_step_x + p_step_x * 2)
            else:
                r0, r1, c0, c1 = 0, ny, 0, nx
        else:
            r0, r1, c0, c1 = 0, ny, 0, nx

        m_sub = m_img[r0:r1, c0:c1]
        zf_sub = zf_vis[r0:r1, c0:c1]
        zb_sub = zb_vis[r0:r1, c0:c1]
        zf_raw_sub = zf_img[r0:r1, c0:c1]
        xs_sub = xs_mm_full[c0:c1]
        ys_sub = ys_mm_full[r0:r1]

        # Dynamically resample visible sub-grid so projected samples are <= 0.55 px apart (or fast draft LOD while orbiting)
        px_per_sample = float(step) * scale
        if interactive_lod:
            up_factor = max(0.25, min(1.0, px_per_sample / 1.35))
            max_samples = 140_000.0
        else:
            up_factor = max(1.0, min(5.0, px_per_sample / 0.55))
            max_samples = 1_350_000.0
        # Cap total active grid samples to keep frame time crisp
        cur_h, cur_w = m_sub.shape
        if (cur_h * up_factor) * (cur_w * up_factor) > max_samples:
            up_factor = math.sqrt(max_samples / max(1.0, float(cur_h * cur_w)))
        up_factor = max(0.22 if interactive_lod else 0.35, up_factor)

        if abs(up_factor - 1.0) > 0.08:
            tw = max(4, int(round(cur_w * up_factor)))
            th = max(4, int(round(cur_h * up_factor)))
            interp_z = cv2.INTER_CUBIC if up_factor > 1.0 else cv2.INTER_AREA
            zf_sub = cv2.resize(zf_sub, (tw, th), interpolation=interp_z)
            zb_sub = cv2.resize(zb_sub, (tw, th), interpolation=interp_z)
            zf_raw_sub = cv2.resize(zf_raw_sub, (tw, th), interpolation=interp_z)
            m_sub_f = cv2.resize(m_sub.astype(np.float32), (tw, th), interpolation=cv2.INTER_LINEAR)
            m_sub = m_sub_f >= 0.5
            xs_sub = np.linspace(float(xs_sub[0]), float(xs_sub[-1]), tw, dtype=np.float32)
            ys_sub = np.linspace(float(ys_sub[0]), float(ys_sub[-1]), th, dtype=np.float32)
            eff_step = float(step) / up_factor
        else:
            eff_step = float(step)

        # Compute smooth continuous surface normals (Phong-like Gaussian pre-smoothing eliminates grid grain while keeping fine carving crisp)
        zf_fill = np.where(m_sub, zf_raw_sub, f_field).astype(np.float32)
        norm_sigma = max(0.65, min(2.4, 0.75 * up_factor))
        zf_norm_src = cv2.GaussianBlur(zf_fill, (0, 0), sigmaX=norm_sigma, sigmaY=norm_sigma)
        dz_dx = (cv2.Sobel(zf_norm_src, cv2.CV_32F, 1, 0, ksize=3) / (8.0 * max(1e-4, eff_step))) * 1.15
        dz_dy = (cv2.Sobel(zf_norm_src, cv2.CV_32F, 0, 1, ksize=3) / (8.0 * max(1e-4, eff_step))) * 1.15
        er_m = cv2.erode(m_sub.astype(np.uint8) * 255, np.ones((3, 3), np.uint8), iterations=1)
        cliff = m_sub & (er_m == 0)
        dz_dx[cliff] = 0.0
        dz_dy[cliff] = 0.0
        nx_s = -dz_dx
        ny_s = -dz_dy
        nz_s = np.ones_like(zf_fill)
        inv_n = 1.0 / (np.sqrt(nx_s * nx_s + ny_s * ny_s + nz_s * nz_s) + 1e-6)
        nx_s *= inv_n
        ny_s *= inv_n
        nz_s *= inv_n

        # Neutral Blender-like matte clay raking key + soft fill light
        ndotl = np.clip(nx_s * (-0.54) + ny_s * (-0.48) + nz_s * 0.69, 0.0, 1.0)
        ndot_fill = np.clip(nx_s * 0.36 + ny_s * 0.28 + nz_s * 0.89, 0.0, 1.0)
        rel_elev = np.clip((zf_fill - f_field) / 4.0, -1.0, 1.0) * 0.05
        lum = np.clip(0.30 + 0.54 * ndotl + 0.14 * ndot_fill + rel_elev, 0.12, 0.98)
        top_b = np.clip(212.0 * lum, 0, 255).astype(np.uint8)
        top_g = np.clip(220.0 * lum, 0, 255).astype(np.uint8)
        top_r = np.clip(226.0 * lum, 0, 255).astype(np.uint8)

        # Project all active front surface points + vertical wall strips into one vectorized int64 Z-buffer
        zbuf = np.zeros((height, width), dtype=np.int64)
        gx, gy = np.meshgrid(xs_sub, ys_sub)
        splat_2x2 = (float(eff_step) * scale) > 0.68

        def _splat_points(xm_1d: np.ndarray, ym_1d: np.ndarray, zm_1d: np.ndarray, b_1d: np.ndarray, g_1d: np.ndarray, r_1d: np.ndarray, expand_2x2: bool = False) -> None:
            if xm_1d.size == 0:
                return
            rx_v = xm_1d * ca - ym_1d * sa
            ry_v = xm_1d * sa + ym_1d * ca
            z_e = zm_1d - z_mid
            sx_i = np.rint(cx_s + rx_v * scale).astype(np.int32)
            sy_i = np.rint(cy_s + (ry_v * se - z_e * ce) * scale).astype(np.int32)
            inb = (sx_i >= 0) & (sx_i < width) & (sy_i >= 0) & (sy_i < height)
            if not np.any(inb):
                return
            sx_i = sx_i[inb]
            sy_i = sy_i[inb]
            depth_v = ry_v[inb] * ce + z_e[inb] * se
            # Quantize depth into positive 32-bit integer shifted above 24-bit BGR payload
            depth_q = np.clip(np.rint((depth_v + 4000.0) * 1024.0), 1, (1 << 36) - 1).astype(np.int64)
            rgb24 = (
                (r_1d[inb].astype(np.int64) << 16)
                | (g_1d[inb].astype(np.int64) << 8)
                | b_1d[inb].astype(np.int64)
            )
            packed = (depth_q << 24) | rgb24
            np.maximum.at(zbuf, (sy_i, sx_i), packed)
            if expand_2x2:
                sx1 = np.minimum(width - 1, sx_i + 1)
                sy1 = np.minimum(height - 1, sy_i + 1)
                np.maximum.at(zbuf, (sy_i, sx1), packed)
                np.maximum.at(zbuf, (sy1, sx_i), packed)
                np.maximum.at(zbuf, (sy1, sx1), packed)

        # 1. Splat vertical perimeter & through-hole timber walls first
        if np.any(cliff):
            wall_x = gx[cliff]
            wall_y = gy[cliff]
            wall_z0 = zb_sub[cliff]
            wall_z1 = zf_sub[cliff]
            # Shade walls gently based on outward normal direction so open petals read with clear 3D depth
            wx_g = cv2.Sobel(m_sub.astype(np.float32), cv2.CV_32F, 1, 0, ksize=3)[cliff]
            wy_g = cv2.Sobel(m_sub.astype(np.float32), cv2.CV_32F, 0, 1, ksize=3)[cliff]
            wn = np.sqrt(wx_g * wx_g + wy_g * wy_g) + 1e-6
            w_ndotl = np.clip((-wx_g / wn) * (-0.54) + (-wy_g / wn) * (-0.48), -1.0, 1.0)
            w_lum = np.clip(0.46 + 0.18 * w_ndotl, 0.26, 0.68)
            wb = np.clip(188.0 * w_lum, 0, 255).astype(np.uint8)
            wg = np.clip(194.0 * w_lum, 0, 255).astype(np.uint8)
            wr = np.clip(200.0 * w_lum, 0, 255).astype(np.uint8)
            wall_steps = max(14, min(56, int(round(st_th * max(0.25, ce) * scale * 1.4))))
            ts = np.linspace(0.0, 1.0, wall_steps, dtype=np.float32)
            for t_val in ts:
                _splat_points(wall_x, wall_y, wall_z0 + (wall_z1 - wall_z0) * t_val, wb, wg, wr, expand_2x2=splat_2x2)

        # 2. Splat continuous front relief surface (zero slices, zero stair-steps, zero pinholes!)
        if np.any(m_sub):
            _splat_points(gx[m_sub], gy[m_sub], zf_sub[m_sub], top_b[m_sub], top_g[m_sub], top_r[m_sub], expand_2x2=splat_2x2)

        hit_mask = zbuf > 0
        if np.any(hit_mask):
            pix = zbuf[hit_mask]
            canvas[hit_mask, 0] = (pix & 0xFF).astype(np.uint8)
            canvas[hit_mask, 1] = ((pix >> 8) & 0xFF).astype(np.uint8)
            canvas[hit_mask, 2] = ((pix >> 16) & 0xFF).astype(np.uint8)
            # Fill any isolated 1-pixel pinhole strictly inside the solid silhouette (never into open through-holes)
            hm_u8 = hit_mask.astype(np.uint8)
            closed = cv2.morphologyEx(hm_u8, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
            pinholes = (closed > 0) & (~hit_mask)
            if np.any(pinholes):
                blurred = cv2.medianBlur(canvas, 3)
                canvas[pinholes] = blurred[pinholes]

        # Clean, non-clipping top-left caption (leaves top-right clear for Blender gizmo & bottom-left clear for Physical HUD)
        cv2.putText(
            canvas,
            f"3D Relief Clay  |  Part {cw:.1f} x {ch:.1f} x {st_th:.1f} mm  |  Zoom {zoom:.2f}x",
            (14, height - 12) if height < 320 else (14, 38),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.44,
            (148, 163, 184),
            1,
            cv2.LINE_AA,
        )
        foot_txt = (
            f"{eval_res.intentional_hole_count} Holes | "
            f"{sum(1 for c in eval_res.spec.components if c.visible and c.role != 'reference')} Comp | "
            f"Min Web {eval_res.min_remaining_thickness_mm:.1f} mm"
        )
        (ftw, _fth), _ = cv2.getTextSize(foot_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.42, 1)
        cv2.putText(
            canvas,
            foot_txt,
            (max(14, width - ftw - 14), height - 14),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (148, 163, 184),
            1,
            cv2.LINE_AA,
        )

    ok, enc = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode relief preview PNG.")
    return bytes(enc.tobytes())
