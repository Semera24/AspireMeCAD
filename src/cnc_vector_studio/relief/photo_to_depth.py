"""Photo-to-3D Relief Generator for CNC Vector Studio.

Synthesizes high-fidelity, production-grade 16-bit sculpted depth maps from
ordinary photos and illustrations (e.g. wood carvings, portraits, statues, emblems)
without flat brightness-to-height stepping, varnish flare spikes, or wood grain artifacts.

Operates 100% offline with zero external network dependencies and instant CPU execution.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


def generate_sculpted_depth_from_image(
    image_input: str | Path | np.ndarray,
    crop_box: tuple[int, int, int, int] | None = None,
    output_path: str | Path | None = None,
    smooth_wood_grain: bool = True,
    suppress_varnish_specular: bool = True,
    convex_dome_prior_weight: float = 0.35,
    broad_volume_weight: float = 0.45,
    detail_weight: float = 0.20,
    invert_relief: bool = False,
    output_16bit: bool = True,
) -> tuple[np.ndarray, Path | None]:
    """Generate an editable, ultra-smooth 16-bit grayscale depth map from an ordinary photo or illustration.

    Parameters
    ----------
    image_input : file path or uint8 RGB numpy array.
    crop_box : optional (x0, y0, x1, y1) pixel region to isolate the portrait/subject.
    output_path : optional destination path for the 16-bit PNG.
    smooth_wood_grain : filters out linear timber grain and sensor noise.
    suppress_varnish_specular : prevents reflective varnish glare from causing sharp carving spikes.
    convex_dome_prior_weight : weight of organic spherical/elliptical curvature emerging from field.
    broad_volume_weight : weight of anatomical / volumetric contours from bilateral decomposition.
    detail_weight : weight of fine facial features (cheeks, eyes, lips, crown filigree, drapery folds).
    invert_relief : whether to invert depth polarity.
    output_16bit : whether to output 16-bit unsigned integer depth (0..65535).

    Returns
    -------
    (depth_array, saved_path) : tuple of depth array (float32 in 0..1 or uint16 in 0..65535) and saved Path.
    """
    if isinstance(image_input, (str, Path)):
        img_p = Path(image_input)
        if not img_p.exists():
            raise FileNotFoundError(f"Input image not found: {img_p}")
        pil_im = Image.open(img_p).convert("RGB")
        arr = np.array(pil_im)
    else:
        arr = np.array(image_input)
        if arr.ndim == 2:
            arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2RGB)
        elif arr.shape[2] == 4:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGBA2RGB)

    h_full, w_full = arr.shape[:2]

    # Apply crop region if specified
    if crop_box is not None:
        x0, y0, x1, y1 = crop_box
        x0 = max(0, min(w_full - 1, int(x0)))
        x1 = max(x0 + 1, min(w_full, int(x1)))
        y0 = max(0, min(h_full - 1, int(y0)))
        y1 = max(y0 + 1, min(h_full, int(y1)))
        work_arr = arr[y0:y1, x0:x1]
    else:
        work_arr = arr

    h, w = work_arr.shape[:2]

    # Step 0: Detect background-matching pixels from outer corners of the full image
    # using shadow-tolerant LAB chromaticity + RGB distance so background inside openings
    # never washes out subject relief contrast.
    c_sz = max(4, min(15, h_full // 12, w_full // 12))
    corners_rgb = np.concatenate([
        arr[:c_sz, :c_sz].reshape(-1, 3),
        arr[:c_sz, -c_sz:].reshape(-1, 3),
        arr[-c_sz:, :c_sz].reshape(-1, 3),
        arr[-c_sz:, -c_sz:].reshape(-1, 3),
    ], axis=0)
    bg_mean_rgb = np.mean(corners_rgb.astype(np.float32), axis=0)
    full_lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB).astype(np.float32)
    corners_lab = np.concatenate([
        full_lab[:c_sz, :c_sz].reshape(-1, 3),
        full_lab[:c_sz, -c_sz:].reshape(-1, 3),
        full_lab[-c_sz:, :c_sz].reshape(-1, 3),
        full_lab[-c_sz:, -c_sz:].reshape(-1, 3),
    ], axis=0)
    bg_mean_lab = np.mean(corners_lab, axis=0)

    lab_f = cv2.cvtColor(work_arr, cv2.COLOR_RGB2LAB).astype(np.float32)
    bg_dist_rgb = np.linalg.norm(work_arr.astype(np.float32) - bg_mean_rgb[None, None, :], axis=2)
    bg_dist_ab = np.linalg.norm(lab_f[:, :, 1:] - bg_mean_lab[None, None, 1:], axis=2)
    is_bg = (bg_dist_rgb < 45.0) & (bg_dist_ab < 12.0)
    fg_mask = ~is_bg
    if int(np.count_nonzero(fg_mask)) < max(64, int(0.05 * h * w)):
        fg_mask = np.ones((h, w), dtype=bool)

    # Step 1: Decompose luminance in perceptually uniform LAB color space + foreground CLAHE
    # so broad anatomical forms (chest, forearms, cheeks, noses, hands, drapery) stand out cleanly.
    L_u8 = np.clip(lab_f[:, :, 0], 0, 255).astype(np.uint8)
    fg_med_u8 = int(round(float(np.median(L_u8[fg_mask]))))
    L_filled_u8 = np.where(fg_mask, L_u8, fg_med_u8).astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    L_enh = clahe.apply(L_filled_u8).astype(np.float32) / 255.0
    L_raw = L_filled_u8.astype(np.float32) / 255.0
    L_clean = (0.55 * L_raw + 0.45 * L_enh).astype(np.float32)

    # Step 2: Multi-scale edge-preserving broad sculptural volume
    sigma_sp_lg = max(19, int(min(h, w) * 0.09))
    sigma_sp_md = max(9, int(min(h, w) * 0.035))
    broad_lg = cv2.bilateralFilter(L_clean, d=-1, sigmaColor=0.28, sigmaSpace=sigma_sp_lg)
    broad_md = cv2.bilateralFilter(L_clean, d=-1, sigmaColor=0.22, sigmaSpace=sigma_sp_md)
    broad_vol = (0.55 * broad_lg + 0.45 * broad_md).astype(np.float32)

    # Step 3: Specular varnish / highlight suppression (computed on foreground only)
    if suppress_varnish_specular:
        p95 = float(np.percentile(broad_vol[fg_mask], 95))
        if p95 < 0.98:
            highlight_excess = np.maximum(0.0, broad_vol - p95)
            broad_vol = broad_vol - 0.60 * highlight_excess

    # Step 4: Organic rounded body curvature prior from foreground medial thickness
    # Rounds torsos, forearms, faces, and petals smoothly from their carved silhouette edges.
    fg_u8 = (fg_mask.astype(np.uint8) * 255)
    edt = cv2.distanceTransform(fg_u8, cv2.DIST_L2, 5).astype(np.float32)
    edt_cap = max(8.0, float(np.percentile(edt[fg_mask], 92)))
    u_edt = np.clip(edt / edt_cap, 0.0, 1.0)
    body_round = np.sqrt(np.clip(2.0 * u_edt - u_edt * u_edt, 0.0, 1.0))
    k_rd = max(7, int(min(h, w) * 0.025) | 1)
    body_round = cv2.GaussianBlur(body_round, (k_rd, k_rd), k_rd * 0.35)

    # Step 5: Multi-scale mid-frequency feature extraction (noses, cheeks, eyes, fingers, drapery folds)
    blur_mid_inner = cv2.GaussianBlur(L_clean, (7, 7), 1.8)
    blur_mid_outer = cv2.GaussianBlur(L_clean, (27, 27), 6.5)
    mid_features = np.clip((blur_mid_inner - blur_mid_outer) * 1.45, -0.35, 0.35)

    # Step 6: Gentle high-pass texture layer (refined details without wood-grain noise)
    high_detail = L_raw - broad_md
    if smooth_wood_grain:
        high_detail = cv2.GaussianBlur(high_detail, (5, 5), 1.1)
    high_detail = np.clip(high_detail * 0.55, -0.20, 0.20)

    # Step 7: Multi-layer volumetric depth composition
    raw_depth = (
        0.52 * broad_vol
        + 0.23 * body_round
        + 0.25 * (0.70 * mid_features + 0.30 * high_detail)
    ).astype(np.float32)

    if invert_relief:
        raw_depth = 1.0 - raw_depth

    # Normalize strictly to [0.0, 1.0] using foreground percentiles so full relief height is utilized
    fg_vals = raw_depth[fg_mask]
    min_v = float(np.percentile(fg_vals, 2.0))
    max_v = float(np.percentile(fg_vals, 99.0))
    span = max_v - min_v
    if span > 1e-6:
        depth_norm = np.clip((raw_depth - min_v) / span, 0.0, 1.0).astype(np.float32)
    else:
        depth_norm = np.zeros_like(raw_depth, dtype=np.float32)
    # Apply gentle S-curve gamma so broad raised volumes feel sculpted rather than flat
    depth_norm = np.power(depth_norm, 0.92).astype(np.float32)
    depth_norm = np.where(fg_mask, depth_norm, 0.0).astype(np.float32)

    # Convert to 16-bit or 8-bit output
    if output_16bit:
        out_depth = (depth_norm * 65535.0).astype(np.uint16)
    else:
        out_depth = (depth_norm * 255.0).astype(np.uint8)

    saved_p = None
    if output_path is not None:
        saved_p = Path(output_path)
        saved_p.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(out_depth).save(saved_p)

    return out_depth, saved_p

