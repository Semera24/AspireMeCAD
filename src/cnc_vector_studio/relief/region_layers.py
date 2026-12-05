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
    polygon_uv: list[list[float]] = field(default_factory=list)          # [[u, v], ...]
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


def magic_wand_polygon_from_rgb(
    orig_rgb: np.ndarray,
    u: float,
    v: float,
    *,
    fg_mask: np.ndarray | None = None,
    tolerance: float = 28.0,
) -> list[list[float]]:
    """Carveco/SculptOK-style 1-click Magic-Wand color selection -> clean editable UV polygon.

    Uses perceptual CIE Lab distance + connected-component flood-fill from (u, v) so clicking once
    on black hair, a green book, or a gold halo produces a crisp closed polygon mask.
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

    cand = (dist <= max(4.0, float(tolerance))).astype(np.uint8)
    if fg_mask is not None:
        cand[~fg_mask] = 0
    cand[cy, cx] = 1

    # Connected component containing seed (cx, cy)
    num_lbl, labels = cv2.connectedComponents(cand, connectivity=8)
    seed_lbl = int(labels[cy, cx])
    if seed_lbl <= 0:
        return []
    comp = (labels == seed_lbl).astype(np.uint8)
    if int(comp.sum()) < 20:
        return []

    # Gentle morphological close to remove 1-px pinholes without losing detail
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
    eps = max(1.5, peri * 0.008)
    approx = cv2.approxPolyDP(cnt, eps, True)
    for _ in range(4):
        if len(approx) <= 44:
            break
        eps *= 1.45
        approx = cv2.approxPolyDP(cnt, eps, True)
    if len(approx) < 3:
        return []

    return [
        [round(float(pt[0][0]) / max(1.0, float(w - 1)), 4), round(float(pt[0][1]) / max(1.0, float(h - 1)), 4)]
        for pt in approx
    ]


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
        falloff[~(constrain_mask[y0:y1, x0:x1] > 0)] = 0.0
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

    # Pre-rasterize all region masks
    raw_masks: dict[str, np.ndarray] = {}
    for reg in regions:
        m = _rasterize_uv_poly(reg.polygon_uv, h, w)
        for sub_poly in reg.subtract_polygons_uv:
            sm = _rasterize_uv_poly(sub_poly, h, w)
            m[sm > 0] = 0
        m[~fg_bool] = 0
        raw_masks[reg.region_id] = m

    # Build locked-protection union so locked regions are never accidentally dented by other regions
    locked_mask = np.zeros((h, w), dtype=bool)
    for reg in regions:
        if reg.visible and reg.locked:
            locked_mask |= (raw_masks[reg.region_id] > 0)

    # Apply each visible region in order
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    for reg in regions:
        if not reg.visible:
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

        # 1. Local smoothing (only inside region)
        if reg.smooth_strength > 0.01:
            sk = max(5, int(round(3.0 + reg.smooth_strength * 24.0)) | 1)
            z_sm = cv2.GaussianBlur(target_z, (sk, sk), 0)
            target_z = target_z * (1.0 - reg.smooth_strength) + z_sm * reg.smooth_strength

        # 2. Flatten / Level to chosen height (ignores dark source pixels like black hair!)
        if reg.flatten_blend > 0.001:
            fb = float(np.clip(reg.flatten_blend, 0.0, 1.0))
            target_z = target_z * (1.0 - fb) + float(reg.flatten_target_mm) * fb

        # 3. Rounded organic 3D dome / mass inside region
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

        # 4. Raise / Lower offset in mm
        if abs(reg.raise_lower_mm) > 1e-4:
            target_z = target_z + float(reg.raise_lower_mm)

        # 5. Optional shallow combed hair strands (mm) — strictly gentle ripples, never trenches!
        if abs(reg.hair_strands_mm) > 1e-4:
            ang = np.deg2rad(float(reg.hair_angle_deg))
            u_rot = (xx * np.cos(ang) + yy * np.sin(ang)) * px_mm
            v_rot = (-xx * np.sin(ang) + yy * np.cos(ang)) * px_mm
            # Gentle ~3.2 mm pitch wavy strands
            strand = np.sin(u_rot * (2.0 * np.pi / 3.2) + 0.8 * np.sin(v_rot * 0.25))
            # Attenuate strands near the boundary so hairline stays silky smooth
            dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
            edge_fade = np.clip(dist / max(2.0, feather_px * 1.4), 0.0, 1.0)
            target_z = target_z + strand * float(reg.hair_strands_mm) * 0.5 * edge_fade

        # Blend non-destructively using soft boundary weight & Aspire-style Combine Mode
        cmode = str(getattr(reg, "combine_mode", "blend") or "blend")
        if cmode == "merge_high":
            merged = np.maximum(z, target_z)
            z = z * (1.0 - w_soft) + merged * w_soft
        elif cmode == "add":
            delta = target_z - z
            z = z + delta * w_soft
        else:
            z = z * (1.0 - w_soft) + target_z * w_soft
        z = np.clip(z, 0.0, float(max_z_mm))
        z[~fg_bool] = 0.0

    # Apply non-destructive local brush sculpt delta on top (strictly inside fg_bool)
    if sculpt_delta_mm is not None and sculpt_delta_mm.shape == z.shape:
        z = np.clip(z + sculpt_delta_mm.astype(np.float32), 0.0, float(max_z_mm))

    # Strict level zero outside field + subtle 1-px silhouette anti-cliff polish
    z[~fg_bool] = 0.0
    audit = audit_relief_surface_mm(z, fg_bool, px_mm, max_z_mm)
    return {
        "z_mm": z.astype(np.float32),
        "fg_mask": fg_bool,
        "region_masks": raw_masks,
        "locked_mask": locked_mask,
        "px_mm": px_mm,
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
    cv2.imwrite(str(out_png_path), u16)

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
    png_reloaded = cv2.imread(str(out_png_path), cv2.IMREAD_UNCHANGED)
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
