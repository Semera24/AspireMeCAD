"""Controlled 3D Round Shape Creation Engine (Raised / Recessed, Internal Corner Preservation,
Height Limit, Scale, Base Height, Fade, Tilt, Combine Modes, and Two-Sided Breakthrough Check).

All physical coordinates and heights are strictly in millimetres (mm).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Literal

import cv2
import numpy as np

from cnc_vector_studio.relief.models import ReliefComponent

RoundProfileType = Literal["curved", "angular", "flat"]
RoundLimitMode = Literal["no_limit", "limit_height_mm", "scale_to_height_mm"]


@dataclass
class RoundShapeSpec:
    """Parameters for creating an editable raised or recessed 3D round/beveled shape from a closed vector."""

    name: str = "Round Shape 1"
    face: Literal["front", "back"] = "front"
    level_id: str = "lvl_front"
    profile_type: RoundProfileType = "curved"
    profile_angle_deg: float = 45.0          # +deg = raised, -deg = recessed
    limit_mode: RoundLimitMode = "limit_height_mm"
    limit_height_mm: float = 3.0
    preserve_internal_corners: bool = False
    scale_pct: float = 100.0
    base_height_mm: float = 0.0
    fade_enabled: bool = False
    fade_pct: float = 0.0                    # 0..100% linear fade across chosen axis
    fade_axis: Literal["y_up", "y_down", "x_right", "x_left"] = "y_up"
    tilt_enabled: bool = False
    tilt_deg: float = 0.0                    # -20..+20 deg planar tilt
    tilt_axis: Literal["y_up", "x_right"] = "y_up"
    combine_mode: Literal["add", "subtract", "merge_high", "merge_low"] = "add"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "RoundShapeSpec":
        if not isinstance(d, dict):
            return cls()
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


def evaluate_round_shape_on_grid(
    poly_cad_mm: np.ndarray,
    x_cad_1d: np.ndarray,
    y_cad_1d: np.ndarray,
    step_mm: float,
    params: dict[str, Any] | RoundShapeSpec,
) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate a 3D round shape height delta (mm) on the CAD grid `(y_cad_1d, x_cad_1d)`.

    Returns `(delta_z_mm, inside_mask)` both shaped `(len(y_cad_1d), len(x_cad_1d))`.
    Positive `delta_z_mm` raises the active face outward; negative `delta_z_mm` recesses into the blank.
    """
    spec = params if isinstance(params, RoundShapeSpec) else RoundShapeSpec.from_dict(params)
    ny, nx = len(y_cad_1d), len(x_cad_1d)
    delta = np.zeros((ny, nx), dtype=np.float32)
    mask_bool = np.zeros((ny, nx), dtype=bool)
    if poly_cad_mm is None or len(poly_cad_mm) < 3 or ny < 2 or nx < 2:
        return delta, mask_bool

    pts = np.asarray(poly_cad_mm, dtype=np.float32)
    px0, py0 = float(np.min(pts[:, 0])), float(np.min(pts[:, 1]))
    px1, py1 = float(np.max(pts[:, 0])), float(np.max(pts[:, 1]))
    if (px1 - px0) < 0.2 or (py1 - py0) < 0.2:
        return delta, mask_bool

    # Tight ROI slice for fast evaluation
    pad = max(2.0, step_mm * 3.0)
    ix0 = max(0, int(np.searchsorted(x_cad_1d, px0 - pad)) - 1)
    ix1 = min(nx, int(np.searchsorted(x_cad_1d, px1 + pad)) + 2)
    iy0 = max(0, int(np.searchsorted(y_cad_1d, py0 - pad)) - 1)
    iy1 = min(ny, int(np.searchsorted(y_cad_1d, py1 + pad)) + 2)
    rw, rh = ix1 - ix0, iy1 - iy0
    if rw < 2 or rh < 2:
        return delta, mask_bool

    rx = x_cad_1d[ix0:ix1]
    ry = y_cad_1d[iy0:iy1]
    ox = float(rx[0])
    oy = float(ry[0])
    dx_grid = max(1e-4, float(rx[1] - rx[0]))
    dy_grid = max(1e-4, float(ry[1] - ry[0]))

    poly_px = np.rint(
        np.column_stack([(pts[:, 0] - ox) / dx_grid, (pts[:, 1] - oy) / dy_grid])
    ).astype(np.int32)
    roi_u8 = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillPoly(roi_u8, [poly_px], 255)
    inside = roi_u8 > 0
    if not np.any(inside):
        return delta, mask_bool

    # Distance to closed vector boundary in mm
    dist_l2 = cv2.distanceTransform(roi_u8, cv2.DIST_L2, 5).astype(np.float32) * float(step_mm)
    if spec.preserve_internal_corners:
        # Preserve crisp internal corner creases: keep exact L2 medial ridge without boundary smoothing
        dist_mm = dist_l2
    else:
        # Soften distance field slightly to blend internal corners smoothly
        ksize = max(3, int(round(max(1.5, step_mm * 3.0) / max(0.2, step_mm))) | 1)
        ksize = min(ksize, 15)
        dist_soft = cv2.GaussianBlur(dist_l2, (ksize, ksize), 0.0)
        dist_mm = np.where(inside, np.minimum(dist_l2 * 1.05, dist_soft), 0.0).astype(np.float32)

    d_max = float(np.max(dist_mm[inside])) if np.any(inside) else 1.0
    d_max = max(1e-3, d_max)

    ang = float(spec.profile_angle_deg)
    sign = 1.0 if ang >= 0.0 else -1.0
    abs_ang = min(89.0, max(0.0, abs(ang)))

    if spec.profile_type == "flat" or abs_ang < 0.05:
        h = np.zeros_like(dist_mm, dtype=np.float32)
    elif spec.profile_type == "angular":
        slope = math.tan(math.radians(abs_ang))
        h = dist_mm * float(slope)
    else:
        # Curved circular-arc dome profile whose tangent angle at boundary is abs_ang
        u = np.clip(dist_mm / d_max, 0.0, 1.0)
        rad_ang = math.radians(max(1.0, abs_ang))
        # Normalized circular arc of half-angle `rad_ang`: exact semicircle at 90 deg, gentle dome at smaller angles
        sin_a = max(1e-4, math.sin(rad_ang))
        cos_a = math.cos(rad_ang)
        R = d_max / sin_a
        # At u=0 (edge): x_arc = d_max -> h=0; at u=1 (center): x_arc = 0 -> h = R*(1 - cos_a)
        x_arc = d_max * (1.0 - u)
        h = np.sqrt(np.maximum(0.0, R * R - x_arc * x_arc)) - R * cos_a
        h = np.maximum(0.0, h).astype(np.float32)

    # Apply height limit mode before sign & scale
    lim = max(0.0, float(spec.limit_height_mm))
    if spec.limit_mode == "limit_height_mm" and lim > 0.0:
        h = np.minimum(h, lim)
    elif spec.limit_mode == "scale_to_height_mm" and lim > 0.0:
        cur_max = float(np.max(h[inside])) if np.any(inside) else 0.0
        if cur_max > 1e-4:
            h = h * (lim / cur_max)

    # Apply sign, vertical scale %, and flat base height
    h = h * float(sign) * (float(spec.scale_pct) / 100.0)
    h = h + float(spec.base_height_mm)

    # Optional Fade ramp (linearly attenuates height along chosen axis)
    if spec.fade_enabled and abs(float(spec.fade_pct)) > 1e-3:
        gx, gy = np.meshgrid(rx, ry)
        if spec.fade_axis == "y_up":
            t = np.clip((gy - py0) / max(1e-3, py1 - py0), 0.0, 1.0)
        elif spec.fade_axis == "y_down":
            t = np.clip((py1 - gy) / max(1e-3, py1 - py0), 0.0, 1.0)
        elif spec.fade_axis == "x_right":
            t = np.clip((gx - px0) / max(1e-3, px1 - px0), 0.0, 1.0)
        else:
            t = np.clip((px1 - gx) / max(1e-3, px1 - px0), 0.0, 1.0)
        fade_frac = max(0.0, min(1.0, float(spec.fade_pct) / 100.0))
        h = h * (1.0 - fade_frac * t)

    # Optional Tilt ramp (adds planar tilt in degrees)
    if spec.tilt_enabled and abs(float(spec.tilt_deg)) > 1e-3:
        gx, gy = np.meshgrid(rx, ry)
        slope_t = math.tan(math.radians(max(-30.0, min(30.0, float(spec.tilt_deg)))))
        if spec.tilt_axis == "x_right":
            h = h + (gx - px0) * float(slope_t)
        else:
            h = h + (gy - py0) * float(slope_t)

    roi_delta = np.where(inside, h, 0.0).astype(np.float32)
    delta[iy0:iy1, ix0:ix1] = roi_delta
    mask_bool[iy0:iy1, ix0:ix1] = inside
    return delta, mask_bool


def check_round_shape_z_and_breakthrough(
    eval_res: Any,
    poly_cad_mm: np.ndarray,
    params: dict[str, Any] | RoundShapeSpec,
    min_safe_web_mm: float = 1.0,
) -> dict[str, Any]:
    """Preview the round shape against the evaluated two-sided relief model and check Front/Back remaining wood.

    Explicitly flags `breakthrough_warning=True` if applying this shape would cut through the opposite face
    (`min_remaining_web_mm <= 0.0`) or violate `min_safe_web_mm`.
    """
    spec = params if isinstance(params, RoundShapeSpec) else RoundShapeSpec.from_dict(params)
    delta, inside = evaluate_round_shape_on_grid(
        poly_cad_mm, eval_res.x_cad_1d, eval_res.y_cad_1d, eval_res.step_mm, spec
    )
    active = inside & eval_res.wood_mask
    if not np.any(active):
        return {
            "valid": False,
            "min_z_mm": 0.0,
            "max_z_mm": 0.0,
            "total_height_mm": 0.0,
            "min_remaining_web_mm": float(eval_res.min_remaining_thickness_mm),
            "breakthrough_warning": False,
            "cuts_through": False,
            "breakthrough_area_mm2": 0.0,
            "summary": "Selected vector does not overlap solid wood.",
        }

    z_front = eval_res.z_front_mm.copy()
    z_back = eval_res.z_back_mm.copy()
    stock_th = float(eval_res.spec.stock_thickness_mm)

    if spec.face == "front":
        base_z = z_front
        if spec.combine_mode == "subtract":
            cand = base_z - delta
        elif spec.combine_mode == "merge_high":
            cand = np.maximum(base_z, eval_res.front_field_z_mm + delta)
        elif spec.combine_mode == "merge_low":
            cand = np.minimum(base_z, eval_res.front_field_z_mm + delta)
        else:
            cand = base_z + delta
        z_front = np.where(active, np.minimum(stock_th, cand), z_front)
        shape_z = z_front[active]
    else:
        base_z = z_back
        # On Back face, raising outward moves Z toward 0; recessing moves Z upward toward Front!
        if spec.combine_mode == "subtract":
            cand = base_z + delta
        elif spec.combine_mode == "merge_high":
            cand = np.minimum(base_z, eval_res.back_field_z_mm - delta)
        elif spec.combine_mode == "merge_low":
            cand = np.maximum(base_z, eval_res.back_field_z_mm - delta)
        else:
            cand = base_z - delta
        z_back = np.where(active, np.maximum(0.0, cand), z_back)
        shape_z = z_back[active]

    rem_web = (z_front - z_back)[active]
    min_web = float(np.min(rem_web))
    cuts_through = bool(min_web <= 0.0)
    thin_warning = bool(min_web < float(min_safe_web_mm))
    cell_area = float(eval_res.step_mm) ** 2
    bt_area = float(np.sum(rem_web <= 0.0)) * cell_area
    d_vals = delta[active]
    min_d = float(np.min(d_vals))
    max_d = float(np.max(d_vals))

    if cuts_through:
        summary = (
            f"BREAKTHROUGH WARNING: Shape cuts through opposite face! "
            f"Min remaining wood = {min_web:.2f} mm ({bt_area:.1f} mm² breakthrough)."
        )
    elif thin_warning:
        summary = (
            f"THIN WEB WARNING: Remaining wood drops to {min_web:.2f} mm (< {min_safe_web_mm:.1f} mm threshold)."
        )
    else:
        summary = (
            f"SAFE: Shape Z [{float(np.min(shape_z)):.2f} .. {float(np.max(shape_z)):.2f}] mm | "
            f"Delta [{min_d:+.2f} .. {max_d:+.2f}] mm | Min remaining wood: {min_web:.2f} mm."
        )

    return {
        "valid": True,
        "min_z_mm": round(float(np.min(shape_z)), 3),
        "max_z_mm": round(float(np.max(shape_z)), 3),
        "min_delta_mm": round(min_d, 3),
        "max_delta_mm": round(max_d, 3),
        "total_height_mm": round(max_d - min(0.0, min_d), 3),
        "min_remaining_web_mm": round(min_web, 3),
        "breakthrough_warning": cuts_through or thin_warning,
        "cuts_through": cuts_through,
        "breakthrough_area_mm2": round(bt_area, 2),
        "summary": summary,
    }


def create_round_shape_component(
    poly_cad_mm: np.ndarray,
    spec: RoundShapeSpec,
    component_id: str,
) -> ReliefComponent:
    """Create a persistent, editable `ReliefComponent` for a 3D Round Shape."""
    pts = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in poly_cad_mm]
    is_recess = (spec.profile_angle_deg < 0.0) or (spec.combine_mode == "subtract")
    return ReliefComponent(
        component_id=component_id,
        name=spec.name or "Round Shape",
        face=spec.face,
        role="recess" if is_recess else "raise",
        source_type="closed_vector",
        region_polygon_mm=pts,
        profile_kind="round_shape",
        bevel_angle_deg=float(spec.profile_angle_deg),
        base_elevation_mm=float(spec.base_height_mm),
        relief_height_mm=float(spec.limit_height_mm),
        height_limit_mm=float(spec.limit_height_mm) if spec.limit_mode != "no_limit" else None,
        combine_mode=spec.combine_mode,
        visible=True,
        level_id=str(spec.level_id),
        shape_params=spec.to_dict(),
        notes=f"3D Round Shape ({spec.profile_type}, {spec.profile_angle_deg:+.1f} deg)",
    )

