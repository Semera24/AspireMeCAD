"""Responsive Local 3D Sculpting Brush Engine (Smooth, Deposit/Raise, Remove/Recess, Detail Refine).

Operates strictly inside a user-defined circular brush footprint (radius 1.5..40 mm, strength 5..100%)
on a signed 16-bit delta heightmap layer (`sculpt_delta`, ±6.0 mm @ 0.00018 mm resolution), leaving
outside regions untouched (Δ = 0.0000 mm) and preserving all master contours & through-holes.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np

SculptBrushKind = Literal["smooth", "deposit", "remove", "refine"]
SCULPT_MAX_ABS_MM = 6.0


def encode_sculpt_delta_u16(delta_mm: np.ndarray) -> np.ndarray:
    """Encode signed float32 delta_mm (-6..+6 mm) into lossless 16-bit PNG (32768 = 0.0 mm)."""
    norm = np.clip(delta_mm.astype(np.float32) / SCULPT_MAX_ABS_MM, -1.0, 1.0)
    u16 = np.rint((norm * 0.5 + 0.5) * 65534.0).astype(np.uint16)
    return u16


def decode_sculpt_delta_u16(u16: np.ndarray) -> np.ndarray:
    """Decode 16-bit signed-offset sculpt delta PNG back into float32 mm."""
    f = (u16.astype(np.float32) / 65534.0 - 0.5) * 2.0
    return (f * SCULPT_MAX_ABS_MM).astype(np.float32)


def save_sculpt_delta_png(delta_mm: np.ndarray, dest_path: str | Path) -> Path:
    p = Path(dest_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(p), encode_sculpt_delta_u16(delta_mm))
    return p


def load_sculpt_delta_png(png_path: str | Path, target_hw: tuple[int, int]) -> np.ndarray:
    p = Path(png_path)
    if not p.exists():
        return np.zeros(target_hw, dtype=np.float32)
    raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None or raw.dtype != np.uint16:
        return np.zeros(target_hw, dtype=np.float32)
    delta = decode_sculpt_delta_u16(raw)
    if delta.shape[:2] != target_hw:
        delta = cv2.resize(delta, (target_hw[1], target_hw[0]), interpolation=cv2.INTER_LINEAR)
    return delta.astype(np.float32)


def apply_sculpt_brush_dab(
    base_z_mm: np.ndarray,
    delta_mm: np.ndarray,
    wood_mask: np.ndarray,
    *,
    x_part_mm: float,
    y_part_mm: float,
    part_w_mm: float,
    part_h_mm: float,
    step_mm: float,
    brush: SculptBrushKind = "smooth",
    radius_mm: float = 6.0,
    strength: float = 0.50,
    max_step_mm: float = 0.35,
) -> dict[str, Any]:
    """Apply a single responsive brush dab in-place onto `delta_mm` (strictly inside `radius_mm`).

    Coordinates `(x_part_mm, y_part_mm)` are part-local CAD mm (y=0 at bottom, y=part_h at top),
    matching `eval_res` row/col layout (`y` index 0 = bottom).
    Returns exact ROI bounds and measured peak local change in mm.
    """
    ny, nx = delta_mm.shape
    cx_i = int(round((float(x_part_mm) / max(1e-4, float(part_w_mm))) * (nx - 1)))
    cy_i = int(round((float(y_part_mm) / max(1e-4, float(part_h_mm))) * (ny - 1)))
    rad = max(1.0, min(50.0, float(radius_mm)))
    kr = max(2, int(math.ceil(rad / max(0.1, float(step_mm)))))

    r0 = max(0, cy_i - kr)
    r1 = min(ny, cy_i + kr + 1)
    c0 = max(0, cx_i - kr)
    c1 = min(nx, cx_i + kr + 1)
    if r1 <= r0 or c1 <= c0:
        return {"applied": False, "max_delta_mm": 0.0}

    ys = (np.arange(r0, r1, dtype=np.float32) - float(cy_i)) * float(step_mm)
    xs = (np.arange(c0, c1, dtype=np.float32) - float(cx_i)) * float(step_mm)
    gx, gy = np.meshgrid(xs, ys)
    dist = np.sqrt(gx * gx + gy * gy)
    inside = (dist <= rad) & wood_mask[r0:r1, c0:c1]
    if not np.any(inside):
        return {"applied": False, "max_delta_mm": 0.0}

    # Smooth raised-cosine brush falloff (1.0 at center -> 0.0 smoothly at radius boundary)
    falloff = np.where(inside, 0.5 * (1.0 + np.cos(math.pi * np.minimum(1.0, dist / rad))), 0.0).astype(np.float32)
    str_clamped = max(0.05, min(1.0, float(strength)))

    cur_z = (base_z_mm[r0:r1, c0:c1] + delta_mm[r0:r1, c0:c1]).astype(np.float32)
    before_sub = delta_mm[r0:r1, c0:c1].copy()

    if brush == "deposit":
        inc = falloff * (float(max_step_mm) * str_clamped)
        new_delta = before_sub + inc
    elif brush == "remove":
        dec = falloff * (float(max_step_mm) * str_clamped)
        new_delta = before_sub - dec
    elif brush == "smooth":
        # Edge-preserving gentle bilateral smoothing inside ROI so dark pits smooth out without smearing sharp eyelid rims
        sigma_sp = max(1.0, rad / max(0.2, float(step_mm)) * 0.45)
        sm = cv2.bilateralFilter(cur_z, d=0, sigmaColor=0.65, sigmaSpace=sigma_sp)
        diff = sm - cur_z
        new_delta = before_sub + diff * (falloff * str_clamped * 0.85)
    elif brush == "refine":
        # Local unsharp mask (detail sharpen) strictly inside brush footprint
        blur = cv2.GaussianBlur(cur_z, (0, 0), sigmaX=max(0.8, rad / max(0.2, float(step_mm)) * 0.25))
        detail = np.clip(cur_z - blur, -0.35, 0.35)
        new_delta = before_sub + detail * (falloff * str_clamped * 0.65)
    else:
        new_delta = before_sub

    new_delta = np.where(inside, np.clip(new_delta, -SCULPT_MAX_ABS_MM, SCULPT_MAX_ABS_MM), before_sub)
    delta_mm[r0:r1, c0:c1] = new_delta
    peak_change = float(np.max(np.abs(new_delta - before_sub)))
    return {
        "applied": True,
        "brush": brush,
        "center_mm": [round(float(x_part_mm), 2), round(float(y_part_mm), 2)],
        "radius_mm": round(rad, 2),
        "max_delta_mm": round(peak_change, 4),
    }

