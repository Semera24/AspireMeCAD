"""Non-Destructive Masked Relief Region Layers Engine for Pro Depth Map Studio.

Supports:
- Independently editable closed regions (polygon_uv + subtract_polygons_uv) with feather_mm, visibility, lock,
  protect_adjacent, ordering, Raise/Lower (mm), Flatten to height (mm) + blend, Rounded Dome (mm),
  Local Smooth, and Shallow Hair Strands (mm) — without ever modifying the approved color source image.
- Exact flat zero outside field respecting image alpha / outer background boundary.
- Pre-export surface audit (isolated spikes/pits, overly steep interior transitions, zero-field check).
- Exact-parity 16-bit PNG + Binary STL export with automated sampled-height verification.
- Raking-light two-direction 3D preview & Hair -> Forehead -> Eye cross-section profile rendering.
"""
from __future__ import annotations

import base64
import struct
import uuid
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np


@dataclass
class ReliefRegionLayer:
    """Single non-destructive masked relief editing region (coordinates in normalized 0..1 image UV)."""

    region_id: str = field(default_factory=lambda: f"reg_{uuid.uuid4().hex[:8]}")
    name: str = "New Region"
    visible: bool = True
    locked: bool = False
    protect_adjacent: bool = True
    action_mode: str = "raise_outward"   # "raise_outward" | "recess_inward" | "set_absolute" | "smooth" | "flatten" | "restore_original" | "protect" | "custom"
    polygon_uv: list[list[float]] = field(default_factory=list)          # [[u, v], ...]
    add_polygons_uv: list[list[list[float]]] = field(default_factory=list)
    subtract_polygons_uv: list[list[list[float]]] = field(default_factory=list)
    feather_mm: float = 2.2
    raise_lower_mm: float = 0.0
    flatten_target_mm: float = 0.0
    flatten_blend: float = 0.0       # 0..1: 1.0 replaces dark/noisy source pixels with flatten_target_mm
    dome_height_mm: float = 0.0      # adds smooth rounded pillow/mass inside region
    dome_power: float = 0.55
    smooth_strength: float = 0.0     # 0..1 local smoothing
    hair_strands_mm: float = 0.0     # optional shallow combed strand texture (mm)
    hair_angle_deg: float = 35.0
    combine_mode: str = "blend"      # "blend" (Replace/Blend) | "merge_high" (Aspire Merge Highest) | "add" (Add)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ReliefRegionLayer":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        if "action_mode" not in valid:
            # Infer clear action_mode for legacy projects without breaking existing behavior
            if bool(valid.get("locked", False)) and abs(float(valid.get("raise_lower_mm", 0.0))) < 1e-4 and float(valid.get("flatten_blend", 0.0)) < 1e-4:
                valid["action_mode"] = "protect"
            elif float(valid.get("flatten_blend", 0.0)) > 0.01:
                valid["action_mode"] = "set_absolute"
            elif float(valid.get("raise_lower_mm", 0.0)) < -1e-4:
                valid["action_mode"] = "recess_inward"
            elif float(valid.get("smooth_strength", 0.0)) > 0.01 and abs(float(valid.get("raise_lower_mm", 0.0))) < 1e-4:
                valid["action_mode"] = "smooth"
            else:
                valid["action_mode"] = "raise_outward"
        return cls(**valid)


def _rasterize_uv_poly(poly_uv: list[list[float]], h: int, w: int) -> np.ndarray:
    mask = np.zeros((h, w), dtype=np.uint8)
    if len(poly_uv) < 3:
        return mask
    pts = np.array(
        [[int(round(float(u) * (w - 1))), int(round(float(v) * (h - 1)))] for u, v in poly_uv],
        dtype=np.int32,
    )
    cv2.fillPoly(mask, [pts], 1)
    return mask


def _rasterize_region_mask(reg: ReliefRegionLayer, h: int, w: int, fg_bool: np.ndarray) -> np.ndarray:
    m = _rasterize_uv_poly(reg.polygon_uv, h, w)
    for add_poly in getattr(reg, "add_polygons_uv", []) or []:
        am = _rasterize_uv_poly(add_poly, h, w)
        m[am > 0] = 1
    for sub_poly in reg.subtract_polygons_uv:
        sm = _rasterize_uv_poly(sub_poly, h, w)
        m[sm > 0] = 0
    m[~fg_bool] = 0
    return m


def simplify_and_smooth_polygon_uv(
    poly_uv: list[list[float]],
    *,
    smooth_passes: int = 1,
    eps_uv: float = 0.0035,
    max_points: int = 44,
) -> list[list[float]]:
    """Smooth and simplify a closed UV polygon while preserving sharp hairline/face/halo edges."""
    if len(poly_uv) < 3:
        return list(poly_uv)
    pts = np.array([[float(p[0]), float(p[1])] for p in poly_uv], dtype=np.float32)

    # Gentle edge-preserving Chaikin smoothing on non-sharp corners
    for _ in range(max(0, int(smooth_passes))):
        n = len(pts)
        if n < 4:
            break
        nxt_pts = []
        for i in range(n):
            p0 = pts[(i - 1) % n]
            p1 = pts[i]
            p2 = pts[(i + 1) % n]
            v1 = p1 - p0
            v2 = p2 - p1
            l1 = float(np.linalg.norm(v1)) + 1e-8
            l2 = float(np.linalg.norm(v2)) + 1e-8
            cos_ang = float(np.dot(v1, v2) / (l1 * l2))
            # Preserve crisp corners (< ~110 deg); softly smooth shallow jitter
            if cos_ang < -0.35:
                nxt_pts.append(p1)
            else:
                nxt_pts.append(0.2 * p0 + 0.6 * p1 + 0.2 * p2)
        pts = np.array(nxt_pts, dtype=np.float32)

    # Douglas-Peucker simplification in pixel-equivalent scale (1000x1000)
    scaled = (pts * 1000.0).reshape(-1, 1, 2).astype(np.float32)
    eps = max(1.0, float(eps_uv) * 1000.0)
    approx = cv2.approxPolyDP(scaled, eps, True)
    for _ in range(5):
        if len(approx) <= max_points:
            break
        eps *= 1.35
        approx = cv2.approxPolyDP(scaled, eps, True)
    if len(approx) < 3:
        return [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in pts]
    return [
        [round(float(np.clip(pt[0][0] / 1000.0, 0.0, 1.0)), 4), round(float(np.clip(pt[0][1] / 1000.0, 0.0, 1.0)), 4)]
        for pt in approx
    ]


def magic_wand_polygon_from_rgb(
    orig_rgb: np.ndarray,
    u: float,
    v: float,
    *,
    fg_mask: np.ndarray | None = None,
    tolerance: float = 26.0,
    smooth_boundary: bool = True,
) -> list[list[float]]:
    """1-click Magic-Wand color selection -> clean editable UV polygon with dark-hair edge protection.

    Uses perceptual CIE Lab distance + luminance awareness + connected-component flood-fill from (u, v)
    so clicking once on dark hair selects only the hair without bleeding into lighter face or gold halo.
    """
    h, w = orig_rgb.shape[:2]
    rgb = orig_rgb[:, :, :3].astype(np.uint8)
    cx = int(np.clip(round(float(u) * (w - 1)), 0, w - 1))
    cy = int(np.clip(round(float(v) * (h - 1)), 0, h - 1))
    if fg_mask is not None and not bool(fg_mask[cy, cx]):
        return []

    # Sample 3x3 median color around seed for noise immunity
    y0, y1 = max(0, cy - 1), min(h, cy + 2)
    x0, x1 = max(0, cx - 1), min(w, cx + 2)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    seed_lab = np.median(lab[y0:y1, x0:x1].reshape(-1, 3), axis=0)
    dist = np.linalg.norm(lab - seed_lab[None, None, :], axis=2)

    tol = max(4.0, float(tolerance))
    # Dark-region guard (e.g. dark hair): prevent bleeding into brighter skin/gold halo pixels
    if float(seed_lab[0]) < 85.0:
        l_diff = np.maximum(0.0, lab[:, :, 0] - float(seed_lab[0]))
        dist = dist + 0.55 * l_diff

    cand = (dist <= tol).astype(np.uint8)
    if fg_mask is not None:
        cand[~fg_mask] = 0
    cand[cy, cx] = 1

    # Break thin 1-3 px dark outline bridges (e.g. painted contour lines linking hair to robe folds)
    # when selecting dark areas so clicking hair stays inside the hair mass.
    if float(seed_lab[0]) < 85.0:
        k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        core = cv2.erode(cand, k_open, iterations=1)
        if core[cy, cx] == 0:
            # Seed was near the edge; try a smaller 3x3 bridge-breaker
            k_small = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
            core = cv2.erode(cand, k_small, iterations=1)
        if core[cy, cx] > 0:
            _, c_lbl = cv2.connectedComponents(core, connectivity=8)
            s_lbl = int(c_lbl[cy, cx])
            if s_lbl > 0:
                seed_core = (c_lbl == s_lbl).astype(np.uint8)
                regrown = cv2.dilate(seed_core, k_open, iterations=1)
                cand = (regrown & cand).astype(np.uint8)
                cand[cy, cx] = 1

    # Connected component containing seed (cx, cy)
    num_lbl, labels = cv2.connectedComponents(cand, connectivity=8)
    seed_lbl = int(labels[cy, cx])
    if seed_lbl <= 0:
        return []
    comp = (labels == seed_lbl).astype(np.uint8)
    if int(comp.sum()) < 16:
        return []

    # Gentle morphological close to remove 1-px pinholes without losing hairline edge
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    comp = cv2.morphologyEx(comp, cv2.MORPH_CLOSE, k)
    cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts:
        return []
    cnt = max(cnts, key=cv2.contourArea)
    peri = float(cv2.arcLength(cnt, True))
    if peri < 8.0:
        return []

    # Adaptive simplification targeting a clean 14..42 vertex editable polygon
    eps = max(1.2, peri * 0.007)
    approx = cv2.approxPolyDP(cnt, eps, True)
    for _ in range(4):
        if len(approx) <= 44:
            break
        eps *= 1.4
        approx = cv2.approxPolyDP(cnt, eps, True)
    if len(approx) < 3:
        return []

    poly_uv = [
        [round(float(pt[0][0]) / max(1.0, float(w - 1)), 4), round(float(pt[0][1]) / max(1.0, float(h - 1)), 4)]
        for pt in approx
    ]
    if smooth_boundary and len(poly_uv) >= 5:
        poly_uv = simplify_and_smooth_polygon_uv(poly_uv, smooth_passes=1, eps_uv=0.003, max_points=42)
    return poly_uv


def compute_foreground_mask_from_rgba(rgba_or_rgb: np.ndarray) -> np.ndarray:
    """Return bool (H, W) mask of valid artwork pixels (respecting alpha if present, else corner flood-fill)."""
    h, w = rgba_or_rgb.shape[:2]
    if rgba_or_rgb.ndim == 3 and rgba_or_rgb.shape[2] == 4:
        alpha = rgba_or_rgb[:, :, 3]
        if int(alpha.min()) < 250:
            fg = (alpha > 12).astype(np.uint8)
            # Also exclude pure-black outer margin if artwork was pasted on black inside alpha
            rgb = rgba_or_rgb[:, :, :3]
            dark = ((rgb.max(axis=2) < 22) | (alpha <= 12)).astype(np.uint8)
            ff = np.zeros((h + 2, w + 2), dtype=np.uint8)
            bf = dark.copy()
            for sx, sy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0)]:
                if bf[sy, sx] == 1:
                    cv2.floodFill(bf, ff, (sx, sy), 2)
            return (fg > 0) & (bf != 2)

    rgb = rgba_or_rgb[:, :, :3] if rgba_or_rgb.ndim == 3 else np.stack([rgba_or_rgb] * 3, axis=-1)
    # Corner flood-fill for black or uniform background
    corners = np.concatenate([rgb[:8, :8].reshape(-1, 3), rgb[:8, -8:].reshape(-1, 3)], axis=0).astype(np.float32)
    bg_col = np.median(corners, axis=0)
    dist = np.linalg.norm(rgb.astype(np.float32) - bg_col[None, None, :], axis=2)
    bg_cand = (dist < 26.0).astype(np.uint8)
    ff = np.zeros((h + 2, w + 2), dtype=np.uint8)
    bf = bg_cand.copy()
    for sx, sy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0)]:
        if bf[sy, sx] == 1:
            cv2.floodFill(bf, ff, (sx, sy), 2)
    fg = (bf != 2).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    return fg > 0


def encode_sculpt_delta_b64(delta_mm: np.ndarray | None, max_abs_mm: float = 10.0) -> dict[str, Any] | None:
    """Compact lossless-precision base64+zlib encoding of a float32 brush sculpt delta layer for .cncvector persistence."""
    if delta_mm is None or delta_mm.size == 0 or float(np.max(np.abs(delta_mm))) < 1e-4:
        return None
    h, w = delta_mm.shape[:2]
    q = np.clip(np.round((delta_mm.astype(np.float32) / max_abs_mm) * 32767.0), -32767, 32767).astype(np.int16)
    raw = zlib.compress(q.tobytes(), level=6)
    return {
        "shape": [int(h), int(w)],
        "max_abs_mm": float(max_abs_mm),
        "b64": base64.b64encode(raw).decode("ascii"),
    }


def decode_sculpt_delta_b64(payload: dict[str, Any] | None, target_shape: tuple[int, int]) -> np.ndarray:
    """Decode persisted brush sculpt delta layer to float32 (H, W) in mm."""
    th, tw = target_shape
    if not isinstance(payload, dict) or not payload.get("b64"):
        return np.zeros((th, tw), dtype=np.float32)
    try:
        h, w = int(payload["shape"][0]), int(payload["shape"][1])
        max_abs = float(payload.get("max_abs_mm", 10.0))
        raw = zlib.decompress(base64.b64decode(payload["b64"]))
        q = np.frombuffer(raw, dtype=np.int16).reshape((h, w))
        arr = (q.astype(np.float32) / 32767.0) * max_abs
        if (h, w) != (th, tw):
            arr = cv2.resize(arr, (tw, th), interpolation=cv2.INTER_LINEAR)
        return arr.astype(np.float32)
    except Exception:
        return np.zeros((th, tw), dtype=np.float32)


def calm_icon_dark_seams_mm(
    z_mm: np.ndarray,
    orig_rgb: np.ndarray | None,
    fg_mask: np.ndarray,
    px_mm: float,
    max_z_mm: float,
) -> np.ndarray:
    """Gently calm jagged black-ink outline canyons & isolated interior spikes without erasing icon detail."""
    z = z_mm.astype(np.float32).copy()
    interior = cv2.erode(fg_mask.astype(np.uint8), np.ones((5, 5), np.uint8), iterations=1) > 0
    if not np.any(interior):
        return z

    # 1. Detect narrow dark-ink seams in orig_rgb (where black outlines create steep trenches in Poisson depth)
    if orig_rgb is not None and orig_rgb.shape[:2] == z.shape[:2]:
        v_ch = cv2.cvtColor(orig_rgb[:, :, :3], cv2.COLOR_RGB2HSV)[:, :, 2]
        dark_lines = interior & (v_ch < 58)
        if np.any(dark_lines):
            # Local surrounding surface height via morphological closing + blur
            k_seam = max(7, int(round(2.4 / max(0.1, px_mm))) | 1)
            z_env = cv2.GaussianBlur(z, (min(31, k_seam), min(31, k_seam)), 0)
            # Limit seam trench depth to a clean, carvable <= 0.30 mm below local envelope!
            min_seam_z = np.maximum(0.25, z_env - 0.30)
            seam_soft = cv2.GaussianBlur(dark_lines.astype(np.float32), (5, 5), 0)
            lifted = np.maximum(z, min_seam_z)
            z = z * (1.0 - seam_soft) + lifted * seam_soft

    # 2. Calm isolated interior spikes/pits (> 0.28 mm outlier vs 5x5 median)
    for _ in range(3):
        med = cv2.medianBlur(z, 5)
        diff = z - med
        outlier = interior & (np.abs(diff) > 0.28)
        if not np.any(outlier):
            break
        z[outlier] = med[outlier] + np.clip(diff[outlier], -0.28, 0.28)

    # 3. Gentle interior slope calming where slope > 65 deg (preserves crisp edges while eliminating cliffs)
    for _ in range(3):
        gy, gx = np.gradient(z, px_mm)
        slope = np.rad2deg(np.arctan(np.sqrt(gx * gx + gy * gy)))
        steep = interior & (slope > 65.0)
        if not np.any(steep):
            break
        z_bl = cv2.GaussianBlur(z, (5, 5), 0.9)
        w_st = cv2.GaussianBlur(steep.astype(np.float32), (3, 3), 0)
        z = z * (1.0 - 0.65 * w_st) + z_bl * (0.65 * w_st)

    # Final safety clamp on any residual >0.32 mm interior outlier
    med2 = cv2.medianBlur(z, 5)
    diff2 = z - med2
    out2 = interior & (np.abs(diff2) > 0.32)
    if np.any(out2):
        z[out2] = med2[out2] + np.clip(diff2[out2], -0.30, 0.30)

    z[~fg_mask] = 0.0
    return np.clip(z, 0.0, float(max_z_mm)).astype(np.float32)


def apply_local_sculpt_brush(
    sculpt_delta_mm: np.ndarray,
    current_z_mm: np.ndarray,
    *,
    u: float,
    v: float,
    width_mm: float,
    height_mm: float,
    mode: str,
    diameter_mm: float = 6.0,
    strength: float = 0.20,
    softness: float = 0.70,
    fg_mask: np.ndarray | None = None,
    constrain_mask: np.ndarray | None = None,
    locked_mask: np.ndarray | None = None,
    flatten_ref_mm: float | None = None,
    drag_du: float = 0.0,
    drag_dv: float = 0.0,
    edge_rgb: np.ndarray | None = None,
    stroke_ref_rgb: tuple[float, float, float] | None = None,
    edge_tolerance: float = 42.0,
) -> np.ndarray:
    """Apply one soft circular local sculpt brush dab into `sculpt_delta_mm` (returns updated delta array).

    Modes: 'raise', 'lower', 'smooth', 'flatten', 'restore'.
    Strictly respects `constrain_mask` (selected region) and never modifies `locked_mask` or outside field!
    """
    h, w = sculpt_delta_mm.shape[:2]
    out = sculpt_delta_mm.astype(np.float32).copy()
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(w)))
    rad_px = max(2.0, (float(diameter_mm) * 0.5) / px_mm)
    cx = float(u) * (w - 1)
    cy = float(v) * (h - 1)
    x0 = max(0, int(np.floor(cx - rad_px - 2)))
    x1 = min(w, int(np.ceil(cx + rad_px + 3)))
    y0 = max(0, int(np.floor(cy - rad_px - 2)))
    y1 = min(h, int(np.ceil(cy + rad_px + 3)))
    if x0 >= x1 or y0 >= y1:
        return out

    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    r_norm = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / max(1.0, rad_px)
    inside = r_norm <= 1.0
    if not np.any(inside):
        return out

    # Smooth cosine falloff controlled by softness (0.2 = firmer core, 1.0 = full soft dome)
    soft = float(np.clip(softness, 0.15, 1.0))
    t = np.clip((r_norm - (1.0 - soft)) / max(1e-4, soft), 0.0, 1.0)
    falloff = np.where(inside, 0.5 * (1.0 + np.cos(np.pi * t)), 0.0).astype(np.float32)

    if fg_mask is not None:
        falloff[~fg_mask[y0:y1, x0:x1]] = 0.0
    if constrain_mask is not None:
        cm_f = constrain_mask[y0:y1, x0:x1].astype(np.float32)
        if float(cm_f.max()) > 1.0:
            cm_f = cm_f / 255.0
        # Soften binary region edges so brushing inside a region never leaves a hard step
        cm_soft = cv2.GaussianBlur(cm_f, (0, 0), sigmaX=max(1.5, rad_px * 0.20))
        falloff *= np.clip(cm_soft, 0.0, 1.0)
    if edge_rgb is not None and stroke_ref_rgb is not None and mode in ("raise", "lower", "smooth", "flatten"):
        patch_rgb = edge_rgb[y0:y1, x0:x1, :3].astype(np.float32)
        ref = np.array(stroke_ref_rgb, dtype=np.float32).reshape(1, 1, 3)
        cdist = np.sqrt(np.sum((patch_rgb - ref) ** 2, axis=2))
        sig_c = max(12.0, float(edge_tolerance))
        edge_w = np.exp(-0.5 * (cdist / sig_c) ** 2).astype(np.float32)
        edge_w = cv2.GaussianBlur(edge_w, (0, 0), sigmaX=1.2)
        falloff *= np.clip(edge_w, 0.0, 1.0)
    if locked_mask is not None:
        falloff[locked_mask[y0:y1, x0:x1]] = 0.0
    if float(falloff.max()) < 1e-4:
        return out

    patch_d = out[y0:y1, x0:x1]
    patch_z = current_z_mm[y0:y1, x0:x1]
    s = float(strength)

    if mode == "raise":
        patch_d += falloff * s
    elif mode == "lower":
        patch_d -= falloff * s
    elif mode == "restore":
        # Gently pull sculpt_delta back toward 0.0 (un-sculpted region state)
        blend = np.clip(falloff * min(1.0, max(0.05, s)), 0.0, 1.0)
        patch_d *= (1.0 - blend)
    elif mode == "smooth":
        k = max(5, int(round(rad_px * 0.7)) | 1)
        k = min(31, k)
        z_sm = cv2.GaussianBlur(patch_z, (k, k), 0)
        blend = np.clip(falloff * min(1.0, max(0.05, s)), 0.0, 1.0)
        patch_d += (z_sm - patch_z) * blend
    elif mode == "flatten":
        ref_z = float(flatten_ref_mm) if flatten_ref_mm is not None else float(current_z_mm[int(np.clip(round(cy), 0, h - 1)), int(np.clip(round(cx), 0, w - 1))])
        blend = np.clip(falloff * min(1.0, max(0.05, s)), 0.0, 1.0)
        patch_d += (ref_z - patch_z) * blend
    elif mode == "smudge":
        # Aspire-style Smudge Brush: pushes clay smoothly along drag direction (drag_du, drag_dv)
        dx_px = float(drag_du) * (w - 1)
        dy_px = float(drag_dv) * (h - 1)
        mag = float(np.hypot(dx_px, dy_px))
        if mag > 0.15:
            scale = min(rad_px * 0.55, mag) / mag
            shift_x = dx_px * scale * min(1.0, max(0.25, s * 2.5))
            shift_y = dy_px * scale * min(1.0, max(0.25, s * 2.5))
            map_x = (xx - shift_x).astype(np.float32)
            map_y = (yy - shift_y).astype(np.float32)
            pushed = cv2.remap(current_z_mm.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            w_sm = np.clip(falloff * 0.75, 0.0, 0.85)
            patch_d += (pushed - patch_z) * w_sm

    out[y0:y1, x0:x1] = np.clip(patch_d, -8.0, 8.0)
    return out


def render_interactive_relief_rgb(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    *,
    width_mm: float,
    light_mode: str = "left",
    viewer_z_exaggeration: float = 1.0,
) -> np.ndarray:
    """Fast 3D raking-light RGB image of `z_mm` for the live interactive sculpt canvas."""
    h, w = z_mm.shape[:2]
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(w)))
    z_view = z_mm.astype(np.float32) * float(viewer_z_exaggeration)
    gy, gx = np.gradient(z_view, px_mm)
    nz = np.ones_like(gx, dtype=np.float32)
    nrm = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
    nx_v, ny_v, nz_v = -gx / nrm, -gy / nrm, nz / nrm

    if light_mode == "right":
        lx, ly, lz = 0.84, -0.26, 0.48
    elif light_mode == "top":
        lx, ly, lz = -0.15, -0.78, 0.61
    else:
        lx, ly, lz = -0.84, -0.26, 0.48
    ln = (lx * lx + ly * ly + lz * lz) ** 0.5 + 1e-6
    lx, ly, lz = lx / ln, ly / ln, lz / ln
    diff = np.maximum(0.0, nx_v * lx + ny_v * ly + nz_v * lz)
    fill = np.maximum(0.0, nx_v * (-lx * 0.35) + ny_v * (-ly * 0.35) + nz_v * 0.90)
    sh = np.clip(0.24 + 0.72 * diff + 0.14 * fill, 0.10, 1.12)
    rgb = np.clip(np.array([216.0, 186.0, 150.0], dtype=np.float32)[None, None, :] * sh[..., None], 0, 255).astype(np.uint8)
    rgb[~fg_mask] = np.array([38, 44, 54], dtype=np.uint8)
    return rgb


def compose_region_relief_mm(
    base_z_mm: np.ndarray,
    regions: list[ReliefRegionLayer],
    *,
    width_mm: float,
    height_mm: float,
    max_z_mm: float,
    fg_mask: np.ndarray | None = None,
    orig_rgb: np.ndarray | None = None,
    calm_dark_seams: bool = True,
    sculpt_delta_mm: np.ndarray | None = None,
) -> dict[str, Any]:
    """Apply all visible ReliefRegionLayers + non-destructive brush delta in order onto `base_z_mm`."""
    h, w = base_z_mm.shape[:2]
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(w)))
    z = np.clip(base_z_mm.astype(np.float32).copy(), 0.0, float(max_z_mm))
    if fg_mask is None:
        fg_bool = z > 1e-3
    else:
        fg_bool = fg_mask.astype(bool)
    z[~fg_bool] = 0.0
    if calm_dark_seams:
        z = calm_icon_dark_seams_mm(z, orig_rgb, fg_bool, px_mm, max_z_mm)
    base_clean_z = z.copy()

    # Pre-rasterize all region masks (outer + add_polygons_uv - subtract_polygons_uv)
    raw_masks: dict[str, np.ndarray] = {}
    for reg in regions:
        raw_masks[reg.region_id] = _rasterize_region_mask(reg, h, w, fg_bool)

    # Build locked-protection union so locked or "protect" regions are never dented by other regions
    locked_mask = np.zeros((h, w), dtype=bool)
    for reg in regions:
        if reg.visible and (reg.locked or getattr(reg, "action_mode", "") == "protect"):
            locked_mask |= (raw_masks[reg.region_id] > 0)

    # Track any limit-clipping events for explicit user reporting
    clipped_ceiling_pixels = 0
    clipped_floor_pixels = 0
    limit_warnings: list[str] = []

    # Apply each visible region in order
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    for reg in regions:
        if not reg.visible:
            continue
        amode = str(getattr(reg, "action_mode", "raise_outward") or "raise_outward")
        if amode == "protect":
            continue
        m = raw_masks[reg.region_id].copy()
        if reg.protect_adjacent and not reg.locked and np.any(locked_mask):
            m[locked_mask] = 0
        if not np.any(m):
            continue

        # Smooth soft feather weight (0..1) inside/around region boundary (zero trenches!)
        feather_px = max(1.0, float(reg.feather_mm) / px_mm)
        k_f = max(3, int(round(feather_px * 2.5)) | 1)
        w_soft = cv2.GaussianBlur(m.astype(np.float32), (k_f, k_f), sigmaX=max(0.8, feather_px * 0.65))
        if reg.protect_adjacent and not reg.locked and np.any(locked_mask):
            w_soft[locked_mask] = 0.0
        w_soft[~fg_bool] = 0.0
        w_soft = np.clip(w_soft, 0.0, 1.0)

        target_z = z.copy()

        if amode == "restore_original":
            target_z = base_clean_z.copy()
        elif amode == "raise_outward":
            # Strictly raises outward relative to current surface; preserves organic curvature instead of flattening!
            amt = max(0.0, float(reg.raise_lower_mm))
            if reg.smooth_strength > 0.01:
                sk = max(5, int(round(3.0 + reg.smooth_strength * 20.0)) | 1)
                z_sm = cv2.GaussianBlur(target_z, (sk, sk), 0)
                target_z = np.maximum(target_z, target_z * (1.0 - reg.smooth_strength) + z_sm * reg.smooth_strength)
            if amt > 1e-4:
                target_z = target_z + amt
            if abs(reg.dome_height_mm) > 1e-4:
                dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
                dmax = float(dist.max())
                if dmax > 1e-4:
                    dome = np.clip(dist / dmax, 0.0, 1.0) ** max(0.2, float(reg.dome_power))
                    dk = max(5, int(round(dmax * 0.45)) | 1)
                    dome = cv2.GaussianBlur(dome, (min(61, dk), min(61, dk)), 0)
                    if float(dome.max()) > 1e-4:
                        dome = dome / float(dome.max())
                    target_z = target_z + dome * max(0.0, float(reg.dome_height_mm))
            # Guarantee raise_outward never silently lowers any pixel inside the mask
            target_z = np.maximum(z, target_z)
        elif amode == "recess_inward":
            # Strictly recesses inward relative to current surface; never silently raises!
            amt = abs(float(reg.raise_lower_mm))
            if reg.smooth_strength > 0.01:
                sk = max(5, int(round(3.0 + reg.smooth_strength * 20.0)) | 1)
                z_sm = cv2.GaussianBlur(target_z, (sk, sk), 0)
                target_z = target_z * (1.0 - reg.smooth_strength) + z_sm * reg.smooth_strength
            if amt > 1e-4:
                target_z = target_z - amt
            if abs(reg.dome_height_mm) > 1e-4:
                dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
                dmax = float(dist.max())
                if dmax > 1e-4:
                    dome = np.clip(dist / dmax, 0.0, 1.0) ** max(0.2, float(reg.dome_power))
                    dk = max(5, int(round(dmax * 0.45)) | 1)
                    dome = cv2.GaussianBlur(dome, (min(61, dk), min(61, dk)), 0)
                    if float(dome.max()) > 1e-4:
                        dome = dome / float(dome.max())
                    target_z = target_z - dome * abs(float(reg.dome_height_mm))
            # Guarantee recess_inward never silently raises any pixel inside the mask
            target_z = np.minimum(z, target_z)
        elif amode == "smooth":
            st = float(np.clip(reg.smooth_strength if reg.smooth_strength > 0.01 else 0.5, 0.0, 1.0))
            sk = max(5, int(round(3.0 + st * 26.0)) | 1)
            z_sm = cv2.GaussianBlur(target_z, (sk, sk), 0)
            target_z = target_z * (1.0 - st) + z_sm * st
        elif amode == "flatten":
            fb = float(np.clip(reg.flatten_blend if reg.flatten_blend > 0.01 else 0.85, 0.0, 1.0))
            lvl = float(reg.flatten_target_mm) if float(reg.flatten_target_mm) > 1e-4 else float(np.mean(z[m > 0]))
            lvl = float(np.clip(lvl, 0.0, float(max_z_mm)))
            target_z = target_z * (1.0 - fb) + lvl * fb
        elif amode == "set_absolute":
            fb = float(np.clip(reg.flatten_blend if reg.flatten_blend > 0.01 else 1.0, 0.0, 1.0))
            abs_z = float(np.clip(reg.flatten_target_mm, 0.0, float(max_z_mm)))
            target_z = target_z * (1.0 - fb) + abs_z * fb
            if abs(reg.dome_height_mm) > 1e-4:
                dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
                dmax = float(dist.max())
                if dmax > 1e-4:
                    dome = np.clip(dist / dmax, 0.0, 1.0) ** max(0.2, float(reg.dome_power))
                    dk = max(5, int(round(dmax * 0.45)) | 1)
                    dome = cv2.GaussianBlur(dome, (min(61, dk), min(61, dk)), 0)
                    if float(dome.max()) > 1e-4:
                        dome = dome / float(dome.max())
                    target_z = target_z + dome * float(reg.dome_height_mm)
        else:
            # Legacy / "custom" mode: full parameter combination
            if reg.smooth_strength > 0.01:
                sk = max(5, int(round(3.0 + reg.smooth_strength * 24.0)) | 1)
                z_sm = cv2.GaussianBlur(target_z, (sk, sk), 0)
                target_z = target_z * (1.0 - reg.smooth_strength) + z_sm * reg.smooth_strength
            if reg.flatten_blend > 0.001:
                fb = float(np.clip(reg.flatten_blend, 0.0, 1.0))
                target_z = target_z * (1.0 - fb) + float(reg.flatten_target_mm) * fb
            if abs(reg.dome_height_mm) > 1e-4:
                dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
                dmax = float(dist.max())
                if dmax > 1e-4:
                    dome = np.clip(dist / dmax, 0.0, 1.0) ** max(0.2, float(reg.dome_power))
                    dk = max(5, int(round(dmax * 0.45)) | 1)
                    dome = cv2.GaussianBlur(dome, (min(61, dk), min(61, dk)), 0)
                    if float(dome.max()) > 1e-4:
                        dome = dome / float(dome.max())
                    target_z = target_z + dome * float(reg.dome_height_mm)
            if abs(reg.raise_lower_mm) > 1e-4:
                target_z = target_z + float(reg.raise_lower_mm)

        # Optional shallow combed hair strands (mm) — strictly gentle ripples, never trenches!
        if abs(reg.hair_strands_mm) > 1e-4 and amode not in ("restore_original", "protect"):
            ang = np.deg2rad(float(reg.hair_angle_deg))
            u_rot = (xx * np.cos(ang) + yy * np.sin(ang)) * px_mm
            v_rot = (-xx * np.sin(ang) + yy * np.cos(ang)) * px_mm
            strand = np.sin(u_rot * (2.0 * np.pi / 3.2) + 0.8 * np.sin(v_rot * 0.25))
            dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
            edge_fade = np.clip(dist / max(2.0, feather_px * 1.4), 0.0, 1.0)
            target_z = target_z + strand * float(reg.hair_strands_mm) * 0.5 * edge_fade

        # Blend non-destructively using soft boundary weight & Combine Mode
        cmode = str(getattr(reg, "combine_mode", "blend") or "blend")
        if cmode == "merge_high" and amode not in ("recess_inward", "restore_original"):
            merged = np.maximum(z, target_z)
            z_next = z * (1.0 - w_soft) + merged * w_soft
        elif cmode == "add" and amode not in ("restore_original",):
            delta = target_z - z
            z_next = z + delta * w_soft
        else:
            z_next = z * (1.0 - w_soft) + target_z * w_soft

        ceil_hits = int(np.count_nonzero((m > 0) & (z_next > float(max_z_mm) + 1e-3)))
        floor_hits = int(np.count_nonzero((m > 0) & (z_next < -1e-3)))
        if ceil_hits > 0:
            clipped_ceiling_pixels += ceil_hits
            limit_warnings.append(
                f"'{reg.name}' hit the {max_z_mm:.2f} mm relief height ceiling ({ceil_hits} px clamped — reduce raise amount to keep roundness)."
            )
        if floor_hits > 0:
            clipped_floor_pixels += floor_hits
            limit_warnings.append(
                f"'{reg.name}' hit the 0.00 mm relief floor ({floor_hits} px clamped — reduce recess depth)."
            )

        z = np.clip(z_next, 0.0, float(max_z_mm))
        z[~fg_bool] = 0.0

    # Apply non-destructive local brush sculpt delta on top (strictly inside fg_bool; zeroed inside restore_original masks)
    if sculpt_delta_mm is not None and sculpt_delta_mm.shape == z.shape:
        eff_delta = sculpt_delta_mm.astype(np.float32).copy()
        for reg in regions:
            if reg.visible and getattr(reg, "action_mode", "") == "restore_original":
                rm_m = raw_masks.get(reg.region_id)
                if rm_m is not None:
                    eff_delta[rm_m > 0] = 0.0
        z = np.clip(z + eff_delta, 0.0, float(max_z_mm))

    # Strict level zero outside field
    z[~fg_bool] = 0.0
    audit = audit_relief_surface_mm(z, fg_bool, px_mm, max_z_mm)
    if limit_warnings:
        audit["limit_warnings"] = list(limit_warnings)
    else:
        audit["limit_warnings"] = []
    return {
        "z_mm": z.astype(np.float32),
        "base_clean_z_mm": base_clean_z.astype(np.float32),
        "fg_mask": fg_bool,
        "region_masks": raw_masks,
        "locked_mask": locked_mask,
        "px_mm": px_mm,
        "clipped_ceiling_pixels": clipped_ceiling_pixels,
        "clipped_floor_pixels": clipped_floor_pixels,
        "limit_warnings": limit_warnings,
        "audit": audit,
    }


def audit_relief_surface_mm(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    px_mm: float,
    max_z_mm: float,
) -> dict[str, Any]:
    """Audit composited heightfield for flat zero field, isolated spikes/pits, and steep interior cliffs."""
    bg = ~fg_mask
    bg_max_mm = float(z_mm[bg].max()) if np.any(bg) else 0.0
    fg_min_mm = float(z_mm[fg_mask].min()) if np.any(fg_mask) else 0.0
    fg_max_mm = float(z_mm[fg_mask].max()) if np.any(fg_mask) else 0.0

    # Erode foreground by 3 px to check interior spikes/pits/slopes separately from outer boundary wall
    interior = cv2.erode(fg_mask.astype(np.uint8), np.ones((7, 7), np.uint8), iterations=1) > 0
    if np.any(interior):
        med = cv2.medianBlur(z_mm.astype(np.float32), 5)
        diff = np.abs(z_mm - med)
        spike_mask = interior & (diff > 0.35)
        spike_count = int(np.count_nonzero(spike_mask))
        max_spike_mm = float(diff[interior].max())

        gy, gx = np.gradient(z_mm.astype(np.float32), px_mm)
        slope_deg = np.rad2deg(np.arctan(np.sqrt(gx * gx + gy * gy)))
        steep_mask = interior & (slope_deg > 75.0)
        steep_pct = float(np.count_nonzero(steep_mask)) / max(1.0, float(np.count_nonzero(interior))) * 100.0
        p99_slope_deg = float(np.percentile(slope_deg[interior], 99.0))
    else:
        spike_count = 0
        max_spike_mm = 0.0
        steep_pct = 0.0
        p99_slope_deg = 0.0

    warnings: list[str] = []
    if bg_max_mm > 0.001:
        warnings.append(f"Outside field is not flat zero (max {bg_max_mm:.3f} mm).")
    if spike_count > 10:
        warnings.append(f"Detected {spike_count} isolated spike/pit pixels (max deviation {max_spike_mm:.2f} mm).")
    if steep_pct > 2.5:
        warnings.append(f"{steep_pct:.1f}% of interior pixels exceed 75° slope (p99={p99_slope_deg:.1f}°).")

    return {
        "passed": len(warnings) == 0,
        "bg_max_mm": round(bg_max_mm, 4),
        "fg_min_mm": round(fg_min_mm, 3),
        "fg_max_mm": round(fg_max_mm, 3),
        "stated_z_range_mm": [0.0, round(float(max_z_mm), 3)],
        "spike_pit_pixels": spike_count,
        "max_spike_mm": round(max_spike_mm, 3),
        "steep_interior_pct": round(steep_pct, 2),
        "p99_slope_deg": round(p99_slope_deg, 1),
        "warnings": warnings,
        "summary": "PASS — Flat zero field, no isolated spikes/pits, smooth interior slopes." if not warnings else " | ".join(warnings),
    }


def export_composited_16bit_and_stl(
    z_mm: np.ndarray,
    *,
    width_mm: float,
    height_mm: float,
    max_z_mm: float,
    out_png_path: Path,
    out_stl_path: Path,
    stl_max_grid: int = 520,
    sample_uvs: list[tuple[str, float, float]] | None = None,
) -> dict[str, Any]:
    """Export exact-parity 16-bit PNG and Binary STL from the SAME `z_mm` grid, origin (0,0), and Z range.

    Reloads both exported files and compares sampled heights in mm to prove mesh == 16-bit PNG parity.
    """
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    out_stl_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Write 16-bit grayscale PNG (0..65535 -> 0.0..max_z_mm)
    z_clamped = np.clip(z_mm.astype(np.float32), 0.0, float(max_z_mm))
    u16 = np.round((z_clamped / max(1e-5, float(max_z_mm))) * 65535.0).astype(np.uint16)
    ok_enc, buf_png = cv2.imencode(".png", u16)
    if not ok_enc:
        raise RuntimeError(f"Failed to encode 16-bit PNG: {out_png_path}")
    out_png_path.write_bytes(buf_png.tobytes())

    # 2. Build Binary STL on regular grid with EXACT endpoint-aligned sampling matching 16-bit PNG pixels
    h_full, w_full = z_clamped.shape
    scale = min(1.0, float(stl_max_grid) / max(1.0, float(max(h_full, w_full))))
    gw = max(16, int(round(w_full * scale)))
    gh = max(16, int(round(h_full * scale)))
    map_x, map_y = np.meshgrid(
        np.linspace(0.0, float(w_full - 1), gw, dtype=np.float32),
        np.linspace(0.0, float(h_full - 1), gh, dtype=np.float32),
    )
    z_grid = cv2.remap(z_clamped, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    xs = np.linspace(0.0, float(width_mm), gw, dtype=np.float32)
    # Row 0 in image is Y = height_mm (top); row gh-1 is Y = 0.0 (bottom)
    ys = np.linspace(float(height_mm), 0.0, gh, dtype=np.float32)
    X, Y = np.meshgrid(xs, ys)

    # Top surface: 2 triangles per cell -> (gh-1)*(gw-1)*2 triangles
    p00 = np.stack([X[:-1, :-1], Y[:-1, :-1], z_grid[:-1, :-1]], axis=-1).reshape(-1, 3)
    p10 = np.stack([X[:-1, 1:], Y[:-1, 1:], z_grid[:-1, 1:]], axis=-1).reshape(-1, 3)
    p01 = np.stack([X[1:, :-1], Y[1:, :-1], z_grid[1:, :-1]], axis=-1).reshape(-1, 3)
    p11 = np.stack([X[1:, 1:], Y[1:, 1:], z_grid[1:, 1:]], axis=-1).reshape(-1, 3)

    t1 = np.stack([p00, p01, p10], axis=1)
    t2 = np.stack([p10, p01, p11], axis=1)
    tris = np.concatenate([t1, t2], axis=0).astype(np.float32)

    # Compute face normals
    v1 = tris[:, 1, :] - tris[:, 0, :]
    v2 = tris[:, 2, :] - tris[:, 0, :]
    normals = np.cross(v1, v2)
    nlen = np.linalg.norm(normals, axis=1, keepdims=True) + 1e-12
    normals = (normals / nlen).astype(np.float32)

    # Pack binary STL cleanly
    n_tris = tris.shape[0]
    hdr = f"CNC Vector Studio Relief {width_mm:.2f}x{height_mm:.2f}x{max_z_mm:.2f}mm".encode("ascii")[:80].ljust(80, b" ")
    dtype_stl = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    rec = np.zeros(n_tris, dtype=dtype_stl)
    rec["n"] = normals
    rec["v"] = tris
    with open(out_stl_path, "wb") as f:
        f.write(hdr)
        f.write(struct.pack("<I", n_tris))
        rec.tofile(f)

    # 3. Independent Reload & Sampled-Height Parity Verification (PNG vs STL)
    png_reloaded = cv2.imdecode(np.fromfile(str(out_png_path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    assert png_reloaded is not None and png_reloaded.dtype == np.uint16
    png_z_mm = (png_reloaded.astype(np.float32) / 65535.0) * float(max_z_mm)

    with open(out_stl_path, "rb") as f:
        f.seek(80)
        stl_n = struct.unpack("<I", f.read(4))[0]
        stl_rec = np.fromfile(f, dtype=dtype_stl, count=stl_n)
    stl_verts = stl_rec["v"].reshape(-1, 3)
    stl_bbox = {
        "x_min": round(float(stl_verts[:, 0].min()), 3),
        "x_max": round(float(stl_verts[:, 0].max()), 3),
        "y_min": round(float(stl_verts[:, 1].min()), 3),
        "y_max": round(float(stl_verts[:, 1].max()), 3),
        "z_min": round(float(stl_verts[:, 2].min()), 3),
        "z_max": round(float(stl_verts[:, 2].max()), 3),
    }

    checks: list[dict[str, Any]] = []
    max_diff_mm = 0.0
    pts = sample_uvs or [("Center", 0.5, 0.5), ("Top-Left Field", 0.04, 0.04)]
    for lbl, u, v in pts:
        tx = u * float(width_mm)
        ty = (1.0 - v) * float(height_mm)
        # Pick the reloaded STL vertex closest to (tx, ty) and evaluate the reloaded 16-bit PNG at that EXACT (vx, vy)!
        d2 = (stl_verts[:, 0] - tx) ** 2 + (stl_verts[:, 1] - ty) ** 2
        vi = int(np.argmin(d2))
        vx, vy, zs = float(stl_verts[vi, 0]), float(stl_verts[vi, 1]), float(stl_verts[vi, 2])
        px_f = np.clip((vx / max(1e-5, float(width_mm))) * (w_full - 1), 0.0, float(w_full - 1))
        py_f = np.clip((1.0 - vy / max(1e-5, float(height_mm))) * (h_full - 1), 0.0, float(h_full - 1))
        zp = float(cv2.remap(
            png_z_mm,
            np.array([[px_f]], dtype=np.float32),
            np.array([[py_f]], dtype=np.float32),
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )[0, 0])
        diff = abs(zp - zs)
        max_diff_mm = max(max_diff_mm, diff)
        checks.append({
            "label": lbl,
            "x_mm": round(vx, 2),
            "y_mm": round(vy, 2),
            "png_z_mm": round(zp, 3),
            "stl_z_mm": round(zs, 3),
            "abs_diff_mm": round(diff, 4),
        })

    return {
        "png_path": str(out_png_path),
        "stl_path": str(out_stl_path),
        "png_shape": list(png_reloaded.shape),
        "stl_triangles": int(stl_n),
        "stl_bbox_mm": stl_bbox,
        "stated_dimensions_mm": [round(width_mm, 2), round(height_mm, 2), round(max_z_mm, 2)],
        "sampled_parity_checks": checks,
        "max_png_stl_diff_mm": round(max_diff_mm, 4),
        "parity_passed": bool(max_diff_mm < 0.08),
    }


def render_raking_and_section_sheet_png(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    *,
    width_mm: float,
    height_mm: float,
    max_z_mm: float,
    section_uv: tuple[float, float, float, float],
    crop_uv: tuple[float, float, float, float] = (0.35, 0.20, 0.85, 0.65),
    viewer_z_exaggeration: float = 1.0,
    region_outlines: list[tuple[str, list[list[float]], tuple[int, int, int]]] | None = None,
) -> bytes:
    """Render a 3-panel inspection sheet:
    Left: Raking-light from Left (close-up with cross-section line & region boundaries)
    Middle: Raking-light from Right (close-up)
    Right: Exact Physical Height Cross-Section Profile (mm) along `section_uv` (Hair -> Forehead -> Eye).
    """
    h, w = z_mm.shape[:2]
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(w)))

    def _shade(lx: float, ly: float, lz: float) -> np.ndarray:
        # Distinguish Viewer Z Exaggeration from Exported Physical Height!
        z_view = z_mm.astype(np.float32) * float(viewer_z_exaggeration)
        gy, gx = np.gradient(z_view, px_mm)
        nz = np.ones_like(gx, dtype=np.float32)
        nrm = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
        nx_v, ny_v, nz_v = -gx / nrm, -gy / nrm, nz / nrm
        ln = (lx * lx + ly * ly + lz * lz) ** 0.5 + 1e-6
        lx, ly, lz = lx / ln, ly / ln, lz / ln
        diff = np.maximum(0.0, nx_v * lx + ny_v * ly + nz_v * lz)
        fill = np.maximum(0.0, nx_v * (-lx * 0.35) + ny_v * (-ly * 0.35) + nz_v * 0.90)
        sh = np.clip(0.22 + 0.74 * diff + 0.14 * fill, 0.08, 1.12)
        rgb = np.clip(np.array([216.0, 186.0, 150.0], dtype=np.float32)[None, None, :] * sh[..., None], 0, 255).astype(np.uint8)
        rgb[~fg_mask] = np.array([38, 44, 54], dtype=np.uint8)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    img_l = _shade(-0.85, -0.25, 0.46)
    img_r = _shade(0.85, -0.25, 0.46)

    # Draw region outlines & cross-section line on Left raking-light view
    if region_outlines:
        for _name, poly_uv, bgr_col in region_outlines:
            if len(poly_uv) >= 3:
                pts = np.array([[int(u * (w - 1)), int(v * (h - 1))] for u, v in poly_uv], dtype=np.int32)
                cv2.polylines(img_l, [pts], True, bgr_col, 2, cv2.LINE_AA)

    u0, v0, u1, v1 = section_uv
    p0 = (int(round(u0 * (w - 1))), int(round(v0 * (h - 1))))
    p1 = (int(round(u1 * (w - 1))), int(round(v1 * (h - 1))))
    cv2.line(img_l, p0, p1, (0, 255, 255), 2, cv2.LINE_AA)
    cv2.circle(img_l, p0, 5, (0, 255, 0), -1, cv2.LINE_AA)
    cv2.circle(img_l, p1, 5, (0, 80, 255), -1, cv2.LINE_AA)
    cv2.line(img_r, p0, p1, (0, 255, 255), 1, cv2.LINE_AA)

    # Crop close-up window
    cu0, cv0, cu1, cv1 = crop_uv
    x0, y0 = max(0, int(cu0 * w)), max(0, int(cv0 * h))
    x1, y1 = min(w, int(cu1 * w)), min(h, int(cv1 * h))
    pw, ph = 460, 460
    c_l = cv2.resize(img_l[y0:y1, x0:x1], (pw, ph), interpolation=cv2.INTER_CUBIC)
    c_r = cv2.resize(img_r[y0:y1, x0:x1], (pw, ph), interpolation=cv2.INTER_CUBIC)

    # Sample physical Z profile (mm) along section_uv
    n_samp = 240
    us = np.linspace(u0, u1, n_samp)
    vs = np.linspace(v0, v1, n_samp)
    xs_idx = np.clip(np.round(us * (w - 1)).astype(int), 0, w - 1)
    ys_idx = np.clip(np.round(vs * (h - 1)).astype(int), 0, h - 1)
    z_prof = z_mm[ys_idx, xs_idx]
    dist_mm = float(np.hypot((u1 - u0) * width_mm, (v1 - v0) * height_mm))

    # Draw crisp cross-section graph panel (pw x ph)
    graph = np.full((ph, pw, 3), (22, 28, 38), dtype=np.uint8)
    ml, mr, mt, mb = 52, 20, 44, 52
    gw_p, gh_p = pw - ml - mr, ph - mt - mb
    cv2.rectangle(graph, (ml, mt), (ml + gw_p, mt + gh_p), (51, 65, 85), 1)
    y_max_plot = max(max_z_mm * 1.12, 4.5)
    for zv in np.linspace(0.0, max_z_mm, 5):
        gy_p = int(round(mt + gh_p - (zv / y_max_plot) * gh_p))
        cv2.line(graph, (ml, gy_p), (ml + gw_p, gy_p), (40, 50, 66), 1)
        cv2.putText(graph, f"{zv:.1f}", (8, gy_p + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (203, 213, 225), 1, cv2.LINE_AA)

    pts_g = []
    for i in range(n_samp):
        gx_p = int(round(ml + (float(i) / (n_samp - 1)) * gw_p))
        gy_p = int(round(mt + gh_p - (float(z_prof[i]) / y_max_plot) * gh_p))
        pts_g.append([gx_p, gy_p])
    pts_arr = np.array(pts_g, dtype=np.int32)
    # Filled wood cross-section area
    fill_poly = np.vstack([[[ml, mt + gh_p]], pts_arr, [[ml + gw_p, mt + gh_p]]])
    cv2.fillPoly(graph, [fill_poly], (72, 118, 152))
    cv2.polylines(graph, [pts_arr], False, (56, 220, 255), 2, cv2.LINE_AA)

    cv2.putText(graph, "Cross-Section: Hair (Green) -> Forehead -> Eye (Red)", (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (248, 250, 252), 1, cv2.LINE_AA)
    cv2.putText(graph, f"Span: {dist_mm:.1f} mm | Physical Z: {float(z_prof.min()):.2f} .. {float(z_prof.max()):.2f} mm", (12, ph - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (148, 226, 213), 1, cv2.LINE_AA)
    cv2.putText(graph, "Z (mm)", (6, mt - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (148, 163, 184), 1, cv2.LINE_AA)

    def _hdr(im: np.ndarray, title: str) -> np.ndarray:
        out = im.copy()
        cv2.rectangle(out, (0, 0), (out.shape[1], 30), (15, 23, 42), -1)
        cv2.putText(out, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (248, 250, 252), 1, cv2.LINE_AA)
        return out

    top_banner = np.full((34, pw * 3, 3), (15, 23, 42), dtype=np.uint8)
    cv2.putText(
        top_banner,
        f"MARY & CHILD REGION RELIEF | Physical Export Height: 0.00 - {max_z_mm:.2f} mm | Viewer Z Exaggeration: {viewer_z_exaggeration:.1f}x (Display Only)",
        (14, 23),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (224, 242, 254),
        1,
        cv2.LINE_AA,
    )
    row = np.hstack([
        _hdr(c_l, "1. Left Raking-Light Close-Up (Regions + Section)"),
        _hdr(c_r, "2. Right Raking-Light Close-Up"),
        graph,
    ])
    sheet = np.vstack([top_banner, row])
    ok, buf = cv2.imencode(".png", sheet)
    return buf.tobytes() if ok else b""


def analyze_and_polish_ball_nose_mm(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    px_mm: float,
    *,
    ball_diameter_mm: float = 1.5,
    max_draft_deg: float = 70.0,
    apply_polish: bool = False,
) -> dict[str, Any]:
    """Exact spherical Ball-Nose Carvability analysis & optional Relief Maker / Carveco-style draft polish.

    Computes the physically reachable ball-nose contact envelope for `ball_diameter_mm`:
        z_carvable(x, y) = max_{r <= R} ( z(x+dx, y+dy) - (R - sqrt(R^2 - r^2)) )
    Returns metrics (uncarvable_crevice_pct, max_lost_detail_mm, steep_wall_pct) and `z_polished_mm`.
    """
    h, w = z_mm.shape[:2]
    z = z_mm.astype(np.float32).copy()
    z[~fg_mask] = 0.0
    radius_mm = max(0.25, float(ball_diameter_mm) * 0.5)
    rad_px = max(1, min(14, int(np.ceil(radius_mm / max(1e-4, float(px_mm))))))

    # Vectorized exact spherical dilation over ball footprint
    padded = np.pad(z, rad_px, mode="edge")
    z_carv = z.copy()
    for dy in range(-rad_px, rad_px + 1):
        for dx in range(-rad_px, rad_px + 1):
            r_mm = float(np.hypot(dx * px_mm, dy * px_mm))
            if r_mm > radius_mm:
                continue
            drop = radius_mm - float(np.sqrt(max(0.0, radius_mm * radius_mm - r_mm * r_mm)))
            shifted = padded[rad_px + dy : rad_px + dy + h, rad_px + dx : rad_px + dx + w] - drop
            np.maximum(z_carv, shifted, out=z_carv)

    z_carv[~fg_mask] = 0.0
    interior = cv2.erode(fg_mask.astype(np.uint8), np.ones((7, 7), np.uint8), iterations=1) > 0
    lost = np.maximum(0.0, z_carv - z)

    if np.any(interior):
        n_int = float(np.count_nonzero(interior))
        uncarvable_pct = float(np.count_nonzero(interior & (lost > 0.10))) / max(1.0, n_int) * 100.0
        max_lost_mm = float(lost[interior].max())
        gy, gx = np.gradient(z, px_mm)
        slope_deg = np.rad2deg(np.arctan(np.sqrt(gx * gx + gy * gy)))
        steep_pct = float(np.count_nonzero(interior & (slope_deg > float(max_draft_deg)))) / max(1.0, n_int) * 100.0
    else:
        uncarvable_pct = 0.0
        max_lost_mm = 0.0
        steep_pct = 0.0

    z_out = z.copy()
    if apply_polish and np.any(interior):
        # Blend unreachable crevices softly toward the physically carvable ball-nose envelope
        crev_w = np.clip((lost - 0.05) / 0.25, 0.0, 1.0) * 0.80
        crev_w[~interior] = 0.0
        z_out = z_out * (1.0 - crev_w) + z_carv * crev_w
        # Gentle draft-angle polish where interior walls exceed max_draft_deg
        for _ in range(2):
            gy, gx = np.gradient(z_out, px_mm)
            sl = np.rad2deg(np.arctan(np.sqrt(gx * gx + gy * gy)))
            st = interior & (sl > float(max_draft_deg))
            if not np.any(st):
                break
            z_bl = cv2.GaussianBlur(z_out, (5, 5), 0.85)
            w_st = cv2.GaussianBlur(st.astype(np.float32), (3, 3), 0)
            z_out = z_out * (1.0 - 0.60 * w_st) + z_bl * (0.60 * w_st)
        z_out[~fg_mask] = 0.0

    return {
        "ball_diameter_mm": round(float(ball_diameter_mm), 2),
        "max_draft_deg": round(float(max_draft_deg), 1),
        "uncarvable_crevice_pct": round(uncarvable_pct, 2),
        "max_lost_detail_mm": round(max_lost_mm, 3),
        "steep_wall_pct": round(steep_pct, 2),
        "polished_applied": bool(apply_polish),
        "z_carvable_mm": z_carv.astype(np.float32),
        "z_polished_mm": z_out.astype(np.float32),
    }


def export_component_handoff_bundle(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    *,
    component_name: str,
    width_mm: float,
    height_mm: float,
    max_z_mm: float,
    out_dir: Path,
    ball_diameter_mm: float = 1.5,
    apply_ball_polish: bool = False,
    section_uv: tuple[float, float, float, float] = (0.74, 0.41, 0.61, 0.45),
) -> dict[str, Any]:
    """One-click Workflow B Component Handoff: exports matched 16-bit PNG + Binary STL + 1.0x Spec Sheet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(c if (c.isalnum() or c in ("_", "-")) else "_" for c in (component_name or "Component")).strip("_") or "Component"
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(z_mm.shape[1])))

    carv = analyze_and_polish_ball_nose_mm(
        z_mm,
        fg_mask,
        px_mm,
        ball_diameter_mm=ball_diameter_mm,
        apply_polish=apply_ball_polish,
    )
    z_exp = carv["z_polished_mm"] if apply_ball_polish else z_mm
    audit = audit_relief_surface_mm(z_exp, fg_mask, px_mm, max_z_mm)

    png_path = out_dir / f"{safe_stem}_16bit.png"
    stl_path = out_dir / f"{safe_stem}.stl"
    spec_path = out_dir / f"{safe_stem}_SpecSheet.png"

    exp = export_composited_16bit_and_stl(
        z_exp,
        width_mm=width_mm,
        height_mm=height_mm,
        max_z_mm=max_z_mm,
        out_png_path=png_path,
        out_stl_path=stl_path,
        sample_uvs=[
            ("Center", 0.50, 0.50),
            ("Upper-Center", 0.50, 0.32),
            ("Right-Mid", 0.68, 0.45),
            ("Outside Field", 0.03, 0.03),
        ],
    )

    # Render crisp 1.0x Spec Sheet (Full Top Left-Light + Full Top Right-Light + Cross-Section + Metrics Footer)
    sheet_bytes = render_raking_and_section_sheet_png(
        z_exp,
        fg_mask,
        width_mm=width_mm,
        height_mm=height_mm,
        max_z_mm=max_z_mm,
        section_uv=section_uv,
        crop_uv=(0.0, 0.0, 1.0, 1.0),
        viewer_z_exaggeration=1.0,
    )
    arr = cv2.imdecode(np.frombuffer(sheet_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    footer = np.full((52, arr.shape[1], 3), (15, 23, 42), dtype=np.uint8)
    line1 = (
        f"COMPONENT HANDOFF: {safe_stem} | Size: {width_mm:.1f} x {height_mm:.1f} x {max_z_mm:.2f} mm | "
        f"STL: {exp['stl_triangles']:,} tris | PNG<->STL Diff: {exp['max_png_stl_diff_mm']:.4f} mm"
    )
    line2 = (
        f"Ball-Nose ({ball_diameter_mm:.1f} mm): Uncarvable Crevices {carv['uncarvable_crevice_pct']:.2f}% "
        f"(max {carv['max_lost_detail_mm']:.2f} mm) | Polish: {'ON' if apply_ball_polish else 'OFF'} | "
        f"Outside Field: {audit['bg_max_mm']:.4f} mm"
    )
    cv2.putText(footer, line1, (14, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (248, 250, 252), 1, cv2.LINE_AA)
    cv2.putText(footer, line2, (14, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (148, 226, 213), 1, cv2.LINE_AA)
    full_spec = np.vstack([arr, footer])
    ok, enc = cv2.imencode(".png", full_spec)
    if ok:
        spec_path.write_bytes(enc.tobytes())

    return {
        "component_name": safe_stem,
        "png_path": str(png_path),
        "stl_path": str(stl_path),
        "spec_sheet_path": str(spec_path),
        "audit": audit,
        "ball_nose": {k: v for k, v in carv.items() if not isinstance(v, np.ndarray)},
        "export_parity": exp,
    }


def compute_region_z_telemetry(
    z_before_mm: np.ndarray,
    z_after_mm: np.ndarray,
    fg_mask: np.ndarray,
    region_mask: np.ndarray | None,
    *,
    max_z_mm: float,
    stock_thickness_mm: float = 25.0,
) -> dict[str, Any]:
    """Compute exact physical Z telemetry for the whole relief and the selected region."""
    fg = fg_mask.astype(bool)
    rel_min = float(z_after_mm[fg].min()) if np.any(fg) else 0.0
    rel_max = float(z_after_mm[fg].max()) if np.any(fg) else 0.0
    stock_t = max(float(max_z_mm), float(stock_thickness_mm))
    # Carving depth below top of stock = (max_z_mm - z); remaining wood = stock_thickness - carve_depth
    min_rem_wood = stock_t - (float(max_z_mm) - rel_min)

    out: dict[str, Any] = {
        "relief_min_mm": round(rel_min, 3),
        "relief_max_mm": round(rel_max, 3),
        "max_z_limit_mm": round(float(max_z_mm), 3),
        "stock_thickness_mm": round(stock_t, 2),
        "min_remaining_wood_mm": round(min_rem_wood, 2),
        "has_region": False,
    }
    if region_mask is not None and np.any(region_mask > 0):
        rm = (region_mask > 0) & fg
        if np.any(rm):
            zb = z_before_mm[rm].astype(np.float32)
            za = z_after_mm[rm].astype(np.float32)
            dz = za - zb
            b_mean, b_min, b_max = float(zb.mean()), float(zb.min()), float(zb.max())
            a_mean, a_min, a_max = float(za.mean()), float(za.min()), float(za.max())
            d_mean, d_min, d_max = float(dz.mean()), float(dz.min()), float(dz.max())
            n_up = int(np.count_nonzero(dz > 0.015))
            n_dn = int(np.count_nonzero(dz < -0.015))
            n_tot = max(1, int(dz.size))
            if n_up > 0 and n_dn == 0:
                direction = f"Raises outward (+{d_mean:.2f} mm avg, max +{d_max:.2f} mm)"
            elif n_dn > 0 and n_up == 0:
                direction = f"Recesses inward ({d_mean:.2f} mm avg, min {d_min:.2f} mm)"
            elif n_up > 0 and n_dn > 0:
                if d_mean > 0.015:
                    direction = f"Mixed — mostly raises (+{d_mean:.2f} mm avg; lowers {100.0 * n_dn / n_tot:.0f}% of spots)"
                elif d_mean < -0.015:
                    direction = f"Mixed — mostly lowers ({d_mean:.2f} mm avg; raises {100.0 * n_up / n_tot:.0f}% of spots)"
                else:
                    direction = f"Mixed — levels surface ({d_min:+.2f}..{d_max:+.2f} mm)"
            else:
                direction = "No height change (0.00 mm)"
            reg_rem_min = stock_t - (float(max_z_mm) - a_min)
            out.update({
                "has_region": True,
                "before_mean_mm": round(b_mean, 3),
                "before_min_mm": round(b_min, 3),
                "before_max_mm": round(b_max, 3),
                "after_mean_mm": round(a_mean, 3),
                "after_min_mm": round(a_min, 3),
                "after_max_mm": round(a_max, 3),
                "delta_mean_mm": round(d_mean, 3),
                "delta_min_mm": round(d_min, 3),
                "delta_max_mm": round(d_max, 3),
                "direction_label": direction,
                "region_min_remaining_wood_mm": round(reg_rem_min, 2),
                "region_pixels": int(dz.size),
            })
    return out


def render_before_after_clay_rgb(
    z_before_mm: np.ndarray,
    z_after_mm: np.ndarray,
    fg_mask: np.ndarray,
    *,
    width_mm: float,
    light_mode: str = "left",
    viewer_z_exaggeration: float = 1.0,
    crop_uv: tuple[float, float, float, float] | None = None,
) -> np.ndarray:
    """Render a clean, unobstructed side-by-side BEFORE | AFTER clay comparison (RGB uint8).

    Never draws mask fill, nodes, handles, or source color over the clay.
    """
    rgb_b = render_interactive_relief_rgb(
        z_before_mm,
        fg_mask,
        width_mm=width_mm,
        light_mode=light_mode,
        viewer_z_exaggeration=viewer_z_exaggeration,
    )
    rgb_a = render_interactive_relief_rgb(
        z_after_mm,
        fg_mask,
        width_mm=width_mm,
        light_mode=light_mode,
        viewer_z_exaggeration=viewer_z_exaggeration,
    )
    h, w = rgb_b.shape[:2]
    if crop_uv is not None:
        u0, v0, u1, v1 = crop_uv
        x0, y0 = max(0, int(round(u0 * w))), max(0, int(round(v0 * h)))
        x1, y1 = min(w, int(round(u1 * w))), min(h, int(round(v1 * h)))
        if (x1 - x0) >= 24 and (y1 - y0) >= 24:
            rgb_b = rgb_b[y0:y1, x0:x1]
            rgb_a = rgb_a[y0:y1, x0:x1]

    # Add crisp header bars + 4-px divider
    ph, pw = rgb_b.shape[:2]
    hdr_h = max(24, int(round(ph * 0.055)))

    def _with_hdr(img_rgb: np.ndarray, title: str, accent_rgb: tuple[int, int, int]) -> np.ndarray:
        hdr = np.full((hdr_h, img_rgb.shape[1], 3), (15, 23, 42), dtype=np.uint8)
        cv2.rectangle(hdr, (0, hdr_h - 3), (img_rgb.shape[1], hdr_h), accent_rgb, -1)
        fscale = max(0.45, min(0.85, img_rgb.shape[1] / 520.0))
        cv2.putText(
            hdr,
            title,
            (10, int(hdr_h * 0.68)),
            cv2.FONT_HERSHEY_SIMPLEX,
            fscale,
            (248, 250, 252),
            1,
            cv2.LINE_AA,
        )
        return np.vstack([hdr, img_rgb])

    left_p = _with_hdr(rgb_b, "BEFORE (Clean Clay)", (148, 163, 184))
    right_p = _with_hdr(rgb_a, "AFTER (Clean Clay)", (56, 189, 248))
    div = np.full((left_p.shape[0], 4, 3), (56, 189, 248), dtype=np.uint8)
    return np.hstack([left_p, div, right_p])


def render_orbit_3d_clay_rgb(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    *,
    width_mm: float,
    height_mm: float,
    max_z_mm: float,
    yaw_deg: float = -30.0,
    pitch_deg: float = 38.0,
    light_mode: str = "left",
    viewer_z_exaggeration: float = 1.0,
    out_w: int = 720,
    out_h: int = 580,
    stock_thickness_mm: float = 0.0,
) -> np.ndarray:
    """
    Fast, solid, artifact-free 3D orbitable raking-light clay renderer.
    Uses smoothed sub-pixel contour ribbons + dense top surface with depth sorting
    so hole interiors and outer walls render as smooth solid timber without vertical hairs.
    """
    h_in, w_in = z_mm.shape[:2]
    max_grid = 420
    sc = min(1.0, float(max_grid) / max(1.0, float(max(h_in, w_in))))
    gw = max(48, int(round(w_in * sc)))
    gh = max(48, int(round(h_in * sc)))

    z_ds = cv2.resize(z_mm.astype(np.float32), (gw, gh), interpolation=cv2.INTER_AREA)
    fg_ds = cv2.resize(fg_mask.astype(np.uint8), (gw, gh), interpolation=cv2.INTER_NEAREST) > 0
    z_ds[~fg_ds] = 0.0

    # Shaded clay color on the top carved surface
    shaded = render_interactive_relief_rgb(
        z_ds,
        fg_ds,
        width_mm=width_mm,
        light_mode=light_mode,
        viewer_z_exaggeration=viewer_z_exaggeration,
    )

    xs = np.linspace(-width_mm * 0.5, width_mm * 0.5, gw, dtype=np.float32)
    ys = np.linspace(height_mm * 0.5, -height_mm * 0.5, gh, dtype=np.float32)
    X, Y = np.meshgrid(xs, ys)
    Z_top = z_ds * float(viewer_z_exaggeration)

    valid = fg_ds
    if not np.any(valid):
        return np.full((out_h, out_w, 3), (38, 44, 54), dtype=np.uint8)

    pts_x = [X[valid]]
    pts_y = [Y[valid]]
    pts_z = [Z_top[valid]]
    pts_c = [shaded[valid]]

    # Precompute camera angles so we know exact screen density needed for gap-free solid walls
    yaw = np.deg2rad(float(yaw_deg))
    pitch = np.deg2rad(float(np.clip(pitch_deg, 5.0, 88.0)))
    cos_y, sin_y = float(np.cos(yaw)), float(np.sin(yaw))
    cos_p, sin_p = float(np.cos(pitch)), float(np.sin(pitch))

    # Estimate screen scale (`fit`) early from bounding box of top surface + slab
    slab_mm = max(0.0, float(stock_thickness_mm))
    slab_vis = slab_mm * min(1.8, max(1.0, float(viewer_z_exaggeration) * 0.45)) if slab_mm >= 1.0 else 0.0

    # Extract smooth sub-pixel closed contours (outer boundary + all interior holes) for gap-free solid walls
    if slab_mm >= 1.0:
        contours, _ = cv2.findContours(fg_ds.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        wall_x_list: list[np.ndarray] = []
        wall_y_list: list[np.ndarray] = []
        wall_z_top_list: list[np.ndarray] = []
        wall_light_list: list[np.ndarray] = []

        # Rough scale estimate for contour upsampling density (~0.40 px on output canvas)
        rough_span = max(width_mm, height_mm, 1.0)
        approx_fit = min(out_w - 88.0, out_h - 88.0) / rough_span
        px_per_cell = max(0.8, approx_fit * (width_mm / max(1.0, float(gw - 1))))
        sub_per_step = max(3, min(6, int(np.ceil(px_per_cell / 0.42))))

        for cnt in contours:
            if len(cnt) < 6:
                continue
            pts_f = cnt[:, 0, :].astype(np.float32)  # (N, 2) in (col, row)
            # Circular 3-tap smoothing x3 removes staircase pixels cleanly without shrinking holes
            for _ in range(3):
                pts_f = 0.25 * np.roll(pts_f, 1, axis=0) + 0.5 * pts_f + 0.25 * np.roll(pts_f, -1, axis=0)

            # Densify closed contour smoothly so adjacent wall columns never leave 1-px vertical gaps
            nxt_f = np.roll(pts_f, -1, axis=0)
            ts = np.linspace(0.0, 1.0, sub_per_step, endpoint=False, dtype=np.float32)[:, None]
            dense = (pts_f[None, :, :] * (1.0 - ts[..., None]) + nxt_f[None, :, :] * ts[..., None]).transpose(1, 0, 2).reshape(-1, 2)

            dc = dense[:, 0]
            dr = dense[:, 1]
            wx = -width_mm * 0.5 + (dc / max(1.0, float(gw - 1))) * width_mm
            wy = height_mm * 0.5 - (dr / max(1.0, float(gh - 1))) * height_mm

            ic = np.clip(np.round(dc).astype(np.int32), 0, gw - 1)
            ir = np.clip(np.round(dr).astype(np.int32), 0, gh - 1)
            wz = Z_top[ir, ic]

            # Smooth tangent & outward normal along loop for soft timber wall shading
            d_prev = np.roll(dense, 2, axis=0)
            d_next = np.roll(dense, -2, axis=0)
            tx = d_next[:, 0] - d_prev[:, 0]
            ty = -(d_next[:, 1] - d_prev[:, 1])  # +Y is up
            enx = ty
            eny = -tx
            elen = np.sqrt(enx * enx + eny * eny) + 1e-6
            enx /= elen
            eny /= elen
            # Rotate normal into camera view or light relative to studio key light (-0.65, 0.55)
            wl = np.clip(0.64 + 0.28 * (-0.70 * enx + 0.45 * eny), 0.36, 0.94).astype(np.float32)

            wall_x_list.append(wx)
            wall_y_list.append(wy)
            wall_z_top_list.append(wz)
            wall_light_list.append(wl)

        if wall_x_list:
            ex = np.concatenate(wall_x_list)
            ey = np.concatenate(wall_y_list)
            ez_top = np.concatenate(wall_z_top_list)
            edge_light = np.concatenate(wall_light_list)

            slab_px = slab_vis * approx_fit * cos_p
            n_layers = max(48, min(140, int(np.ceil(slab_px * 1.45))))
            for li in range(1, n_layers + 1):
                frac = float(li) / float(n_layers)
                shade_f = edge_light * (0.90 - 0.22 * frac)
                col_edge = np.clip(
                    np.array([196.0, 152.0, 108.0], dtype=np.float32)[None, :] * shade_f[:, None],
                    25,
                    255,
                ).astype(np.uint8)
                pts_x.append(ex)
                pts_y.append(ey)
                pts_z.append(ez_top - frac * slab_vis)
                pts_c.append(col_edge)

    all_x = np.concatenate(pts_x)
    all_y = np.concatenate(pts_y)
    all_z = np.concatenate(pts_z)
    all_c = np.concatenate(pts_c, axis=0)

    x1 = all_x * cos_y - all_y * sin_y
    y1 = all_x * sin_y + all_y * cos_y
    z1 = all_z

    # Camera is at (-Y, +Z) looking toward (+Y, -Z):
    # - Upward on screen (-vy) increases with +Y and +Z
    # - Closest to camera (largest `vd`) has smallest `y1` and largest `+z1`
    vx = x1
    vy = -(y1 * sin_p + z1 * cos_p)
    vd = -y1 * cos_p + z1 * sin_p

    min_x, max_x = float(vx.min()), float(vx.max())
    min_y, max_y = float(vy.min()), float(vy.max())
    span_x = max(1e-3, max_x - min_x)
    span_y = max(1e-3, max_y - min_y)
    pad = 44.0
    fit = min((out_w - 2.0 * pad) / span_x, (out_h - 2.0 * pad) / span_y)

    px = np.round((vx - (min_x + max_x) * 0.5) * fit + out_w * 0.5).astype(np.int32)
    py = np.round((vy - (min_y + max_y) * 0.5) * fit + out_h * 0.5).astype(np.int32)

    order = np.argsort(vd)
    px = px[order]
    py = py[order]
    vc = all_c[order]

    canvas = np.full((out_h, out_w, 3), (34, 41, 52), dtype=np.uint8)
    zbuf = np.full((out_h, out_w), -1e9, dtype=np.float32)
    vd_sorted = vd[order]
    cell_px = fit * (width_mm / max(1.0, float(gw - 1)))
    if cell_px <= 1.35:
        offsets = ((0, 0), (1, 0), (0, 1), (1, 1))
    else:
        r_max = min(2, int(np.ceil(cell_px * 0.55)))
        offsets = [(dx, dy) for dy in range(-r_max + 1, r_max + 1) for dx in range(-r_max + 1, r_max + 1)]
    for pass_i, (dx, dy) in enumerate(offsets):
        qx = px + dx
        qy = py + dy
        ok = (qx >= 0) & (qx < out_w) & (qy >= 0) & (qy < out_h)
        qx_ok = qx[ok]
        qy_ok = qy[ok]
        vd_ok = vd_sorted[ok]
        vc_ok = vc[ok]
        if pass_i == 0:
            canvas[qy_ok, qx_ok] = vc_ok
            zbuf[qy_ok, qx_ok] = vd_ok
        else:
            closer = vd_ok > zbuf[qy_ok, qx_ok]
            if np.any(closer):
                cx = qx_ok[closer]
                cy = qy_ok[closer]
                canvas[cy, cx] = vc_ok[closer]
                zbuf[cy, cx] = vd_ok[closer]

    cv2.rectangle(canvas, (0, 0), (out_w, 28), (15, 23, 42), -1)
    slab_txt = f"Board: {slab_mm:.1f} mm | " if slab_mm >= 1.0 else ""
    cv2.putText(
        canvas,
        f"3D ORBIT CLAY | Yaw {yaw_deg:+.0f} deg, Pitch {pitch_deg:.0f} deg | {slab_txt}Relief Z: {float(z_ds[fg_ds].min()):.2f}..{float(z_ds[fg_ds].max()):.2f} mm",
        (10, 19),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.43,
        (224, 242, 254),
        1,
        cv2.LINE_AA,
    )
    return canvas
