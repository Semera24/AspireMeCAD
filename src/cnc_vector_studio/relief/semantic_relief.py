"""Semantic Feature Relief & Click-Guided CIE-Lab Segmentation Engine.

Treats features according to their physical meaning rather than raw brightness:
  - `hair_mass`    : Continuous boundary-matched raised hair mass + subtle interior curls
  - `eyebrow_arch` : Narrow, smooth, tapered eyebrow arch calibrated to local skin
  - `eye_iris`     : Sclera-matched smooth iris lens + crisp shallow rim (preserves gaze, no deep hole)
  - `dark_fold`    : Recessed cloth/drapery groove preservation
  - `custom_offset`: Strictly bounded manual ±mm offset

All operations are strictly clipped inside each approved binary mask so pixels outside
remain 0.000000 mm unchanged. Uses open-source OpenCV/NumPy algorithms only.
"""
from __future__ import annotations

import base64
import zlib
from typing import Any

import cv2
import numpy as np

SEMANTIC_ROLES: tuple[tuple[str, str, tuple[int, int, int]], ...] = (
    ("custom_offset", "Smooth Raise (+mm) / Recess (−mm)", (14, 165, 233)),
    ("hair_mass", "Raised Hair Mass (Smooth Hairline)", (168, 85, 247)),
    ("eyebrow_arch", "Shaped Eyebrow Arch (Tapered)", (236, 72, 153)),
    ("eye_iris", "Eye Iris / Gaze (Keep Pupil Smooth)", (59, 130, 246)),
    ("dark_fold", "Clothing Fold / Shadow (Recess −mm)", (20, 184, 166)),
)


def click_select_lab_mask(
    orig_rgb: np.ndarray,
    fg_mask: np.ndarray,
    pos_pts: list[tuple[int, int]],
    neg_pts: list[tuple[int, int]] | None = None,
    *,
    lab_tol: float = 34.0,
    max_l_val: float | None = None,
    erode_px: int = 0,
    fringe_gray_thr: int | None = None,
    fringe_dilate_px: int = 0,
) -> np.ndarray:
    """Click-guided CIE-Lab + spatial-barrier connected-component segmentation.

    - `pos_pts`: (x, y) clicks INSIDE the desired feature.
    - `neg_pts`: optional (x, y) clicks on adjacent features to exclude.
    - Returns boolean mask of shape (H, W) strictly inside `fg_mask`.
    """
    h, w = fg_mask.shape[:2]
    if not pos_pts:
        return np.zeros((h, w), dtype=bool)
    rgb = orig_rgb[:, :, :3]
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    pos_samples = []
    valid_pos: list[tuple[int, int]] = []
    for px, py in pos_pts:
        pxi = int(np.clip(px, 0, w - 1))
        pyi = int(np.clip(py, 0, h - 1))
        valid_pos.append((pxi, pyi))
        x0, x1 = max(0, pxi - 1), min(w, pxi + 2)
        y0, y1 = max(0, pyi - 1), min(h, pyi + 2)
        pos_samples.append(np.median(lab[y0:y1, x0:x1].reshape(-1, 3), axis=0))

    min_d_pos = np.full((h, w), 1e9, dtype=np.float32)
    for s in pos_samples:
        d = np.linalg.norm(lab - s[None, None, :], axis=2)
        min_d_pos = np.minimum(min_d_pos, d)

    cand = fg_mask & (min_d_pos <= float(lab_tol))
    if max_l_val is not None:
        cand &= (lab[:, :, 0] <= float(max_l_val))

    if neg_pts:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        min_pos_sp = np.full((h, w), 1e9, dtype=np.float32)
        for pxi, pyi in valid_pos:
            min_pos_sp = np.minimum(min_pos_sp, np.hypot(xx - pxi, yy - pyi))
        for nx, ny in neg_pts:
            nxi = int(np.clip(nx, 0, w - 1))
            nyi = int(np.clip(ny, 0, h - 1))
            x0, x1 = max(0, nxi - 1), min(w, nxi + 2)
            y0, y1 = max(0, nyi - 1), min(h, nyi + 2)
            s_neg = np.median(lab[y0:y1, x0:x1].reshape(-1, 3), axis=0)
            d_lab_neg = np.linalg.norm(lab - s_neg[None, None, :], axis=2)
            d_sp_neg = np.hypot(xx - nxi, yy - nyi)
            near_neg = d_sp_neg < np.maximum(24.0, min_pos_sp * 0.85)
            cand &= ~((d_lab_neg < min_d_pos * 1.05) & near_neg)
            cand &= (d_sp_neg > 3.5)

    if erode_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
        cand_cc = cv2.erode(cand.astype(np.uint8), k) > 0
    else:
        cand_cc = cand

    _, labels = cv2.connectedComponents(cand_cc.astype(np.uint8), connectivity=4)
    keep = np.zeros((h, w), dtype=bool)
    for pxi, pyi in valid_pos:
        lbl = int(labels[pyi, pxi])
        if lbl > 0:
            keep |= (labels == lbl)

    if erode_px > 0 and np.any(keep):
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
        keep = (cv2.dilate(keep.astype(np.uint8), k) > 0) & cand

    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    keep = (cv2.morphologyEx(keep.astype(np.uint8), cv2.MORPH_CLOSE, k_close) > 0) & cand

    # Fill any interior holes (e.g., iris specular highlights or brown speckles) without expanding the outer boundary
    if np.any(keep):
        inv = (~keep).astype(np.uint8)
        _, inv_lbl = cv2.connectedComponents(inv, connectivity=4)
        border_lbls = (
            set(np.unique(inv_lbl[0, :]))
            | set(np.unique(inv_lbl[-1, :]))
            | set(np.unique(inv_lbl[:, 0]))
            | set(np.unique(inv_lbl[:, -1]))
        )
        holes = ~np.isin(inv_lbl, list(border_lbls))
        keep = (keep | holes) & fg_mask

    if fringe_dilate_px > 0 and fringe_gray_thr is not None and np.any(keep):
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        kf = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * fringe_dilate_px + 1, 2 * fringe_dilate_px + 1))
        keep = keep | ((cv2.dilate(keep.astype(np.uint8), kf) > 0) & (gray < int(fringe_gray_thr)) & fg_mask)
    return keep


def harmonic_inpaint_boundary_z(
    z_mm: np.ndarray,
    mask: np.ndarray,
    *,
    n_iters: int = 220,
    exclude_fringe_px: int = 0,
) -> np.ndarray:
    """Solve Laplace equation inside `mask` matching exterior boundary heights."""
    m = mask.astype(bool)
    ys, xs = np.where(m)
    if not ys.size:
        return z_mm.copy()
    pad = max(12, exclude_fringe_px + 8)
    y0, y1 = max(0, int(ys.min()) - pad), min(z_mm.shape[0], int(ys.max()) + pad + 1)
    x0, x1 = max(0, int(xs.min()) - pad), min(z_mm.shape[1], int(xs.max()) + pad + 1)

    sub_z = z_mm[y0:y1, x0:x1].astype(np.float32).copy()
    sub_m = m[y0:y1, x0:x1]

    if exclude_fringe_px > 0:
        kf = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * exclude_fringe_px + 1, 2 * exclude_fringe_px + 1))
        solve_m = cv2.dilate(sub_m.astype(np.uint8), kf) > 0
    else:
        solve_m = sub_m

    k_ring = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    ring_outer = (cv2.dilate(solve_m.astype(np.uint8), k_ring) > 0) & (~solve_m)
    init_val = float(np.median(sub_z[ring_outer])) if np.any(ring_outer) else float(np.median(sub_z[~solve_m]))

    bc_z = cv2.GaussianBlur(sub_z, (5, 5), 1.0) if exclude_fringe_px > 0 else sub_z
    work = np.where(solve_m, init_val, bc_z).astype(np.float32)

    for _ in range(n_iters):
        avg = 0.25 * (
            np.roll(work, 1, axis=0)
            + np.roll(work, -1, axis=0)
            + np.roll(work, 1, axis=1)
            + np.roll(work, -1, axis=1)
        )
        work[solve_m] = avg[solve_m]

    out = z_mm.copy()
    out[y0:y1, x0:x1][sub_m] = work[sub_m]
    return out


def apply_semantic_hair_mass(
    z_mm: np.ndarray,
    hair_mask: np.ndarray,
    *,
    strength_mm: float = 0.28,
    curl_amp_mm: float = 0.04,
    seam_ramp_px: float = 16.0,
    max_z_mm: float = 4.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Continuous boundary-matched raised hair mass + subtle interior curls (0.000000 mm outside)."""
    m = hair_mask.astype(bool)
    if not np.any(m):
        return z_mm.copy(), {"affected_px": 0, "max_delta_outside_mm": 0.0}
    z_exact = harmonic_inpaint_boundary_z(z_mm, m, n_iters=200, exclude_fringe_px=0)
    z_clean = harmonic_inpaint_boundary_z(z_mm, m, n_iters=240, exclude_fringe_px=4)

    d_in = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 5)
    max_d = max(1.0, float(d_in.max()))
    d_norm = np.clip(d_in / max_d, 0.0, 1.0)
    t = np.clip(d_in / float(seam_ramp_px), 0.0, 1.0)
    w_in = t * t * (3.0 - 2.0 * t)

    dome = w_in * (0.40 + 0.60 * np.sin(0.5 * np.pi * d_norm)) * float(strength_mm)

    rng = np.random.default_rng(42)
    noise = rng.normal(0.0, 1.0, size=z_mm.shape).astype(np.float32)
    curls = cv2.GaussianBlur(noise, (0, 0), sigmaX=2.8) - cv2.GaussianBlur(noise, (0, 0), sigmaX=7.5)
    c_std = float(np.std(curls[m])) + 1e-6
    curls = np.clip(curls / (2.5 * c_std), -1.0, 1.0) * float(curl_amp_mm) * (w_in ** 2.2)

    z_target = z_exact * (1.0 - w_in) + (z_clean + dome + curls) * w_in
    z_cand = np.where(m, np.clip(z_target, 0.0, float(max_z_mm)), z_mm).astype(np.float32)
    z_pol = cv2.GaussianBlur(z_cand, (0, 0), sigmaX=1.0)
    z_out = np.where(m, z_pol, z_mm).astype(np.float32)

    diff = np.abs(z_out - z_mm)
    return z_out, {
        "affected_px": int(np.count_nonzero(m)),
        "max_delta_inside_mm": round(float(np.max(diff[m])), 4),
        "max_delta_outside_mm": float(np.max(diff[~m])),
    }


def apply_semantic_eyebrow_arch(
    z_mm: np.ndarray,
    brow_mask: np.ndarray,
    *,
    strength_mm: float = 0.22,
    inner_taper_side: str = "auto",
    max_z_mm: float = 4.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Smooth, non-stepped, tapered eyebrow arch calibrated to adjacent brow-bone skin."""
    m = brow_mask.astype(bool)
    if not np.any(m):
        return z_mm.copy(), {"affected_px": 0, "max_delta_outside_mm": 0.0}
    z_exact = harmonic_inpaint_boundary_z(z_mm, m, n_iters=180, exclude_fringe_px=0)
    z_skin_ref = harmonic_inpaint_boundary_z(z_mm, m, n_iters=220, exclude_fringe_px=3)

    d_raw = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 5)
    d_smooth = cv2.GaussianBlur(d_raw, (0, 0), sigmaX=2.2) * m.astype(np.float32)
    max_d = max(1.0, float(d_smooth.max()))
    d_norm = np.clip(d_smooth / max_d, 0.0, 1.0)

    t = np.clip(d_smooth / 5.5, 0.0, 1.0)
    w_edge = (t * t * t * (t * (t * 6.0 - 15.0) + 10.0)) * m.astype(np.float32)

    ys, xs = np.where(m)
    x_min, x_max = float(xs.min()), float(xs.max())
    x_span = max(1.0, x_max - x_min)
    _, xx = np.mgrid[0:z_mm.shape[0], 0:z_mm.shape[1]].astype(np.float32)
    u = np.clip((xx - x_min) / x_span, 0.0, 1.0)

    if inner_taper_side == "left":
        taper_in = np.clip(u / 0.32, 0.0, 1.0) ** 0.80
        taper_out = np.clip((1.0 - u) / 0.25, 0.0, 1.0) ** 0.75
    elif inner_taper_side == "right":
        taper_out = np.clip(u / 0.25, 0.0, 1.0) ** 0.75
        taper_in = np.clip((1.0 - u) / 0.32, 0.0, 1.0) ** 0.80
    else:
        taper_out = np.clip(u / 0.28, 0.0, 1.0) ** 0.75
        taper_in = np.clip((1.0 - u) / 0.28, 0.0, 1.0) ** 0.75
    long_taper = np.minimum(taper_in, taper_out)

    ridge_shape = (d_norm ** 1.45) * (0.30 + 0.70 * long_taper) * w_edge
    z_base_brow = z_exact * (1.0 - w_edge) + z_skin_ref * w_edge
    z_target = z_base_brow + ridge_shape * max(0.05, float(strength_mm)) * 1.45
    z_cand = np.where(m, np.clip(z_target, 0.0, float(max_z_mm)), z_mm).astype(np.float32)
    z_pol = cv2.GaussianBlur(z_cand, (0, 0), sigmaX=1.35)
    z_out = np.where(m, z_pol, z_mm).astype(np.float32)

    diff = np.abs(z_out - z_mm)
    return z_out, {
        "affected_px": int(np.count_nonzero(m)),
        "max_delta_inside_mm": round(float(np.max(diff[m])), 4),
        "max_delta_outside_mm": float(np.max(diff[~m])),
    }


def apply_semantic_eye_iris(
    z_mm: np.ndarray,
    iris_mask: np.ndarray,
    *,
    lens_dome_mm: float = 0.09,
    rim_groove_mm: float = 0.11,
    max_z_mm: float = 4.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Preserve eye gaze without a deep painted hole:
    - Harmonics-fills the deep dark-pigment crater up to the exact surrounding white sclera height
    - Adds a crisp, shallow circular iris rim (`-rim_groove_mm`) so the iris boundary & gaze
      remain unmistakably readable in clay and machining
    - Shapes a clean, smooth convex corneal/iris lens (`+lens_dome_mm`) with zero noisy pits
    - Strictly clipped inside `iris_mask`: 0.000000 mm change to sclera, eyelids, or skin!
    """
    m = iris_mask.astype(bool)
    if not np.any(m):
        return z_mm.copy(), {"affected_px": 0, "max_delta_outside_mm": 0.0}

    # Sample clean white sclera height just outside the iris (upper percentile ignores thin dark eyelid lines!)
    k_in = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    k_out = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    ring = (cv2.dilate(m.astype(np.uint8), k_out) > 0) & (~(cv2.dilate(m.astype(np.uint8), k_in) > 0))
    sclera_z = float(np.percentile(z_mm[ring], 72)) if np.any(ring) else float(np.max(z_mm[m]))
    z_eyeball = np.full_like(z_mm, sclera_z, dtype=np.float32)

    # Smooth distance field inside the solid iris circle
    d_raw = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 5)
    d_sm = cv2.GaussianBlur(d_raw, (0, 0), sigmaX=1.6) * m.astype(np.float32)
    max_d = max(1.0, float(d_sm.max()))
    d_norm = np.clip(d_sm / max_d, 0.0, 1.0)

    # Crisp shallow circular iris-outline groove near the outer rim + smooth convex lens + subtle pupil
    rim = np.exp(-((d_norm - 0.16) / 0.13) ** 2) * float(rim_groove_mm)
    t_lens = np.clip((d_norm - 0.20) / 0.80, 0.0, 1.0)
    lens = np.sin(0.5 * np.pi * t_lens) * float(lens_dome_mm)
    pupil = np.exp(-((1.0 - d_norm) / 0.20) ** 2) * 0.05

    z_target = z_eyeball - rim + lens - pupil
    z_cand = np.where(m, np.clip(z_target, 0.0, float(max_z_mm)), z_mm).astype(np.float32)
    z_pol = cv2.GaussianBlur(z_cand, (0, 0), sigmaX=1.0)
    z_out = np.where(m, z_pol, z_mm).astype(np.float32)

    diff = np.abs(z_out - z_mm)
    return z_out, {
        "affected_px": int(np.count_nonzero(m)),
        "iris_before_min_mm": round(float(np.min(z_mm[m])), 3),
        "iris_before_mean_mm": round(float(np.mean(z_mm[m])), 3),
        "iris_after_mean_mm": round(float(np.mean(z_out[m])), 3),
        "iris_after_max_mm": round(float(np.max(z_out[m])), 3),
        "max_delta_outside_mm": float(np.max(diff[~m])),
    }


def apply_semantic_dark_fold(
    z_mm: np.ndarray,
    fold_mask: np.ndarray,
    *,
    recess_mm: float = 0.25,
    max_z_mm: float = 4.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Keep or gently deepen a dark cloth fold groove strictly inside `fold_mask`."""
    m = fold_mask.astype(bool)
    if not np.any(m):
        return z_mm.copy(), {"affected_px": 0, "max_delta_outside_mm": 0.0}
    d_in = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 5)
    t = np.clip(d_in / 5.0, 0.0, 1.0)
    w = (t * t * (3.0 - 2.0 * t)) * m.astype(np.float32)
    z_out = np.where(m, np.clip(z_mm - w * abs(float(recess_mm)), 0.0, float(max_z_mm)), z_mm).astype(np.float32)
    diff = np.abs(z_out - z_mm)
    return z_out, {"affected_px": int(np.count_nonzero(m)), "max_delta_outside_mm": float(np.max(diff[~m]))}


def encode_bool_mask_b64(mask: np.ndarray) -> dict[str, Any]:
    u8 = (mask > 0).astype(np.uint8)
    raw = zlib.compress(np.packbits(u8).tobytes(), level=6)
    return {"h": int(u8.shape[0]), "w": int(u8.shape[1]), "b64": base64.b64encode(raw).decode("ascii")}


def decode_bool_mask_b64(payload: dict[str, Any] | None) -> np.ndarray | None:
    if not isinstance(payload, dict) or not payload.get("b64"):
        return None
    h, w = int(payload.get("h", 0)), int(payload.get("w", 0))
    if h <= 0 or w <= 0:
        return None
    raw = zlib.decompress(base64.b64decode(payload["b64"]))
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8))[: h * w]
    return bits.reshape((h, w)) > 0


def apply_semantic_features_to_relief(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    features: list[dict[str, Any]],
    *,
    max_z_mm: float = 4.0,
) -> tuple[np.ndarray, dict[str, dict[str, Any]]]:
    """Apply enabled semantic feature items sequentially, strictly clipped to each feature's mask."""
    cur = z_mm.astype(np.float32, copy=True)
    all_stats: dict[str, dict[str, Any]] = {}
    for feat in features:
        if not feat.get("enabled", True):
            continue
        m = feat.get("mask")
        if m is None:
            continue
        if m.shape != cur.shape:
            m = cv2.resize(m.astype(np.uint8), (cur.shape[1], cur.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        m = (m > 0) & fg_mask
        if not np.any(m):
            continue
        role = str(feat.get("role", "custom_offset"))
        strength = float(feat.get("strength_mm", 0.25))
        name = str(feat.get("name", role))
        if role == "hair_mass":
            cur, st = apply_semantic_hair_mass(cur, m, strength_mm=strength, max_z_mm=max_z_mm)
        elif role == "eyebrow_arch":
            taper = str(feat.get("inner_taper_side", "auto"))
            cur, st = apply_semantic_eyebrow_arch(cur, m, strength_mm=strength, inner_taper_side=taper, max_z_mm=max_z_mm)
        elif role == "eye_iris":
            cur, st = apply_semantic_eye_iris(cur, m, lens_dome_mm=max(0.04, min(0.18, strength * 0.4)), max_z_mm=max_z_mm)
        elif role == "dark_fold":
            cur, st = apply_semantic_dark_fold(cur, m, recess_mm=abs(strength), max_z_mm=max_z_mm)
        else:
            d_in = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 5)
            t = np.clip(d_in / 8.0, 0.0, 1.0)
            w_in = (t * t * (3.0 - 2.0 * t)) * m.astype(np.float32)
            z_next = np.where(m, np.clip(cur + w_in * strength, 0.0, float(max_z_mm)), cur).astype(np.float32)
            diff = np.abs(z_next - cur)
            st = {"affected_px": int(np.count_nonzero(m)), "max_delta_outside_mm": float(np.max(diff[~m]))}
            cur = z_next
        all_stats[name] = st
    return cur, all_stats
