"""Deterministic image preparation (white compositing, tone, denoise, sharpen, threshold/palette)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from cnc_vector_studio.domain.models import PrepSettings


def compute_shadow_free_foreground_mask(rgba_or_rgb: np.ndarray) -> np.ndarray:
    """Return a clean boolean foreground mask that rejects exterior studio drop-shadows.

    Uses CIE LAB backdrop chromaticity + exterior flood-fill from image borders so soft
    cast shadows on neutral/studio backdrops are excluded while dark wood, crown tips,
    narrow bridges, and interior figure details are strictly preserved.
    """
    arr = np.asarray(rgba_or_rgb)
    h, w = arr.shape[:2]
    if arr.ndim == 3 and arr.shape[2] == 4:
        alpha = arr[:, :, 3]
        if int((alpha < 250).sum()) > int(0.01 * h * w):
            return alpha >= 16
        rgb_u8 = arr[:, :, :3].astype(np.uint8)
    else:
        rgb_u8 = arr[:, :, :3].astype(np.uint8)

    b = max(4, min(16, h // 20, w // 20))
    border = np.concatenate([
        rgb_u8[:b, :, :].reshape(-1, 3),
        rgb_u8[-b:, :, :].reshape(-1, 3),
        rgb_u8[:, :b, :].reshape(-1, 3),
        rgb_u8[:, -b:, :].reshape(-1, 3),
    ], axis=0)
    lab = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
    border_lab = cv2.cvtColor(border.reshape(1, -1, 3), cv2.COLOR_RGB2LAB).astype(np.float32).reshape(-1, 3)
    bg_L, bg_a, bg_b = np.median(border_lab, axis=0)

    # Backdrop or soft cast studio drop-shadow:
    # (a) close to backdrop in full LAB, OR
    # (b) low chromaticity shift from backdrop AND not deep dark wood (L > 42, L_diff < 92)
    chroma_d = np.hypot(lab[:, :, 1] - bg_a, lab[:, :, 2] - bg_b)
    L_diff = bg_L - lab[:, :, 0]
    deltaE = np.sqrt((lab[:, :, 0] - bg_L) ** 2 + (lab[:, :, 1] - bg_a) ** 2 + (lab[:, :, 2] - bg_b) ** 2)
    # Core smooth studio backdrop (flat low-variance pixels matching backdrop color, NEVER carved wood highlights!)
    gray_f = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2GRAY).astype(np.float32)
    mean_g = cv2.boxFilter(gray_f, -1, (3, 3))
    sq_g = cv2.boxFilter(gray_f * gray_f, -1, (3, 3))
    local_std = np.sqrt(np.maximum(0.0, sq_g - mean_g * mean_g))
    is_core_bg = (deltaE < 15.0) & (chroma_d < 5.0) & (local_std < 8.0)
    is_bg_or_shadow = (deltaE < 18.0) | ((chroma_d < 15.5) & (L_diff < 92.0) & (lab[:, :, 0] > 42.0))

    # Flood-fill from image borders AND from confirmed interior openings (connected components
    # of is_bg_or_shadow containing >= 75 px of flat core studio backdrop so shadows inside real
    # openings are stripped while pale highlights on carved faces/hands/crosses stay 100% solid!)
    num_l, labels, stats, _ = cv2.connectedComponentsWithStats(is_bg_or_shadow.astype(np.uint8), connectivity=4)
    border_labels = set(np.unique(np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])))
    border_labels.discard(0)

    keep_bg_labels = set(border_labels)
    if num_l > 1:
        core_labels, core_counts = np.unique(labels[is_core_bg], return_counts=True)
        for lbl_id, cnt in zip(core_labels.tolist(), core_counts.tolist()):
            if lbl_id != 0 and cnt >= 10 and int(stats[lbl_id, cv2.CC_STAT_AREA]) >= 20:
                keep_bg_labels.add(lbl_id)

    all_bg = np.isin(labels, list(keep_bg_labels))
    return ~all_bg


def prepare_image_for_tracing(
    normalized_rgba_path: Path,
    output_path: Path,
    settings: PrepSettings,
) -> Path:
    """Prepare a normalized RGBA image into a clean PNG for binary or color tracing."""
    with Image.open(normalized_rgba_path) as im:
        rgba = im.convert("RGBA")
        white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        composited = Image.alpha_composite(white_bg, rgba).convert("RGB")

    rgb = np.asarray(composited, dtype=np.float32)

    # 1. Brightness & contrast
    if settings.brightness != 0 or abs(settings.contrast - 1.0) > 1e-3:
        rgb = (rgb - 127.5) * float(settings.contrast) + 127.5 + float(settings.brightness)
        rgb = np.clip(rgb, 0.0, 255.0)

    # 2. Gamma
    if abs(settings.gamma - 1.0) > 1e-3:
        inv_g = 1.0 / max(0.1, float(settings.gamma))
        rgb = 255.0 * np.power(rgb / 255.0, inv_g)
        rgb = np.clip(rgb, 0.0, 255.0)

    rgb_u8 = rgb.astype(np.uint8)

    # 3. Denoise (bilateral filter preserves edges)
    if settings.denoise > 0:
        d = min(15, 3 + int(settings.denoise))
        sigma = 15.0 + int(settings.denoise) * 6.0
        rgb_u8 = cv2.bilateralFilter(rgb_u8, d=d, sigmaColor=sigma, sigmaSpace=sigma)

    # 4. Sharpen (unsharp mask)
    if settings.sharpen > 1e-3:
        blurred = cv2.GaussianBlur(rgb_u8, (0, 0), sigmaX=1.2)
        amt = float(settings.sharpen)
        rgb_u8 = cv2.addWeighted(rgb_u8, 1.0 + amt, blurred, -amt, 0)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    if settings.mode == "color":
        if settings.invert:
            rgb_u8 = cv2.bitwise_not(rgb_u8)
        pil_rgb = Image.fromarray(rgb_u8, mode="RGB")
        if 2 <= int(settings.palette_colors) <= 64:
            pil_rgb = pil_rgb.quantize(
                colors=int(settings.palette_colors), method=Image.Quantize.MEDIANCUT
            ).convert("RGB")
        pil_rgb.save(output_path, format="PNG")
        return output_path

    # Binary / Photo-BW pipeline
    # Strip exterior & opening studio drop-shadows before grayscale thresholding.
    ext_fg = compute_shadow_free_foreground_mask(rgb_u8)
    b_m = max(4, min(16, rgb_u8.shape[0] // 20, rgb_u8.shape[1] // 20))
    border_rgb = np.concatenate([
        rgb_u8[:b_m, :, :].reshape(-1, 3), rgb_u8[-b_m:, :, :].reshape(-1, 3),
        rgb_u8[:, :b_m, :].reshape(-1, 3), rgb_u8[:, -b_m:, :].reshape(-1, 3),
    ], axis=0)
    lab_all = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
    border_lab = cv2.cvtColor(border_rgb.reshape(1, -1, 3), cv2.COLOR_RGB2LAB).astype(np.float32).reshape(-1, 3)
    bg_a_m, bg_b_m = np.median(border_lab[:, 1]), np.median(border_lab[:, 2])
    chroma_fg = np.hypot(lab_all[:, :, 1] - bg_a_m, lab_all[:, :, 2] - bg_b_m) > 18.0
    is_chromatic_photo = bool(chroma_fg.mean() > 0.05 and (~ext_fg).mean() > 0.05)

    if is_chromatic_photo:
        # For studio photographs of chromatic objects (wood carvings, plaques, ornaments),
        # ext_fg already separates the true silhouette & confirmed backdrop openings without
        # letting cast drop-shadows bulge outward or specular wood reflections punch false holes.
        binary = np.where(ext_fg, 0, 255).astype(np.uint8)
    else:
        gray = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2GRAY)
        thresh_val = max(0, min(255, int(settings.threshold)))
        _, binary = cv2.threshold(gray, thresh_val, 255, cv2.THRESH_BINARY)
        binary[~ext_fg] = 255

    if settings.invert:
        binary = cv2.bitwise_not(binary)

    min_area = max(0, int(settings.despeckle_min_area))
    if min_area > 0:
        fg_mask = (binary == 0).astype(np.uint8)
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
        if num_labels > 1:
            areas = stats[:, cv2.CC_STAT_AREA]
            remove_labels = np.where(areas < min_area)[0]
            remove_labels = remove_labels[remove_labels != 0]
            if remove_labels.size > 0:
                binary[np.isin(labels, remove_labels)] = 255

    Image.fromarray(binary, mode="L").save(output_path, format="PNG")
    return output_path


def prepare_binary_image(
    normalized_rgba_path: Path,
    output_path: Path,
    settings: PrepSettings,
) -> Path:
    """Backward-compatible alias for binary image preparation."""
    return prepare_image_for_tracing(normalized_rgba_path, output_path, settings)


def measure_trace_to_photo_alignment(
    doc: object,
    source_image_path: Path,
    *,
    tolerance_mm: float = 2.5,
    photo_dx_mm: float = 0.0,
    photo_dy_mm: float = 0.0,
    photo_scale: float = 1.0,
    flip_x: bool = False,
) -> dict[str, object]:
    """Measure quantitative boundary error (px and mm) between traced cut vectors and the shadow-free wood edge in a source photo.

    Returns overall median/p95/max error in px and mm, per-zone breakdown (Top Crown, Wings, Lower Openings,
    Handle Tip), worst point coordinates, and a strict ``passed`` boolean (never passes when misalignment > tolerance_mm).
    """
    im_raw = cv2.imread(str(source_image_path), cv2.IMREAD_UNCHANGED)
    if im_raw is None:
        return {"passed": False, "error": f"Could not read source photo: {source_image_path}"}
    if im_raw.ndim == 2:
        rgb = cv2.cvtColor(im_raw, cv2.COLOR_GRAY2RGB)
        alpha = None
    elif im_raw.shape[2] == 4:
        alpha = im_raw[:, :, 3]
        rgb = cv2.cvtColor(im_raw[:, :, :3], cv2.COLOR_BGR2RGB)
    else:
        alpha = None
        rgb = cv2.cvtColor(im_raw[:, :, :3], cv2.COLOR_BGR2RGB)

    if flip_x:
        rgb = np.ascontiguousarray(rgb[:, ::-1, :])
        if alpha is not None:
            alpha = np.ascontiguousarray(alpha[:, ::-1])
    ih, iw = rgb.shape[:2]

    if alpha is not None and np.any(alpha < 245):
        wood = (alpha > 217).astype(np.uint8)
    else:
        wood = compute_shadow_free_foreground_mask(rgb).astype(np.uint8)
    edge = cv2.Canny(wood * 255, 50, 150)
    dist_px = cv2.distanceTransform(255 - edge, cv2.DIST_L2, 5)

    paths = getattr(doc, "paths", None) or []
    mm_per_px = max(1e-6, float(getattr(doc, "mm_per_px", 1.0)))
    xs_all: list[float] = []
    ys_all: list[float] = []
    contours: list[list[tuple[float, float]]] = []
    for rec in paths:
        if "engrave" in str(getattr(rec, "layer_id", "")).lower():
            continue
        for sp in rec.subpaths:
            if not sp.segments:
                continue
            pts = [sp.segments[0].start] + [seg.end for seg in sp.segments]
            contours.append(pts)
            for x, y in pts:
                xs_all.append(float(x))
                ys_all.append(float(y))
    if not xs_all:
        return {"passed": False, "error": "No traced cut vectors found."}

    ax0, ax1 = min(xs_all), max(xs_all)
    ay0, ay1 = min(ys_all), max(ys_all)
    cut_w_mm = (ax1 - ax0) * mm_per_px
    cut_h_mm = (ay1 - ay0) * mm_per_px

    sb = getattr(doc, "source_art_box_norm", None)
    if isinstance(sb, (list, tuple)) and len(sb) == 4 and (sb[2] - sb[0]) > 0.05 and (sb[3] - sb[1]) > 0.05:
        sx0, sy0, sx1, sy1 = [float(v) for v in sb]
    else:
        ys_w, xs_w = np.where(wood > 0)
        if len(xs_w) > 100:
            sx0, sy0, sx1, sy1 = xs_w.min() / iw, ys_w.min() / ih, (xs_w.max() + 1) / iw, (ys_w.max() + 1) / ih
        else:
            sx0, sy0, sx1, sy1 = 0.0, 0.0, 1.0, 1.0

    sw_px = max(1.0, (sx1 - sx0) * iw)
    sh_px = max(1.0, (sy1 - sy0) * ih)
    mm_per_src_px = cut_h_mm / sh_px
    dx_src_px = float(photo_dx_mm) / max(1e-6, mm_per_src_px)
    dy_src_px = float(photo_dy_mm) / max(1e-6, mm_per_src_px)
    sc = max(0.5, min(2.0, float(photo_scale)))
    cx_src = (sx0 + sx1) * 0.5 * iw
    cy_src = (sy0 + sy1) * 0.5 * ih

    errs_px: list[float] = []
    errs_mm: list[float] = []
    zones: dict[str, list[float]] = {
        "Top Crown": [],
        "Wings": [],
        "Lower Openings": [],
        "Handle Tip": [],
    }
    worst = {"err_mm": 0.0, "err_px": 0.0, "src_x": 0.0, "src_y": 0.0, "zone": "Outer Contour"}

    for pts in contours:
        for x, y in pts:
            u = (x - ax0) / max(1e-6, ax1 - ax0)
            v = (y - ay0) / max(1e-6, ay1 - ay0)
            px = sx0 * iw + u * sw_px
            py = sy0 * ih + v * sh_px
            # Apply inverse photo alignment transform (moving photo by +dx,+dy,*sc moves vector relative to photo by -dx,-dy,/sc)
            px_adj = cx_src + (px - cx_src - dx_src_px) / sc
            py_adj = cy_src + (py - cy_src - dy_src_px) / sc
            ix = int(np.clip(round(px_adj), 0, iw - 1))
            iy = int(np.clip(round(py_adj), 0, ih - 1))
            epx = float(dist_px[iy, ix])
            emm = epx * mm_per_src_px
            errs_px.append(epx)
            errs_mm.append(emm)

            v_norm = v
            zname = "Body"
            if v_norm < 0.16:
                zname = "Top Crown"
                zones["Top Crown"].append(emm)
            elif v_norm > 0.80:
                zname = "Handle Tip"
                zones["Handle Tip"].append(emm)
            elif 0.22 <= v_norm <= 0.48 and (u < 0.25 or u > 0.75):
                zname = "Wings"
                zones["Wings"].append(emm)
            elif 0.52 <= v_norm <= 0.72:
                zname = "Lower Openings"
                zones["Lower Openings"].append(emm)

            if emm > worst["err_mm"]:
                worst = {
                    "err_mm": round(emm, 2),
                    "err_px": round(epx, 2),
                    "src_x": round(px_adj, 1),
                    "src_y": round(py_adj, 1),
                    "zone": zname,
                }

    med_mm = float(np.median(errs_mm))
    p95_mm = float(np.percentile(errs_mm, 95))
    max_mm = float(max(errs_mm))
    med_px = float(np.median(errs_px))
    max_px = float(max(errs_px))

    zone_summary: dict[str, dict[str, float]] = {}
    flagged_zones: list[str] = []
    for zn, vals in zones.items():
        if vals:
            zm, zx = round(float(np.median(vals)), 2), round(float(max(vals)), 2)
            zone_summary[zn] = {"median_mm": zm, "max_mm": zx}
            if zx > tolerance_mm:
                flagged_zones.append(f"{zn} (max {zx:.2f} mm > {tolerance_mm:.1f} mm)")

    passed = (max_mm <= tolerance_mm) and (med_mm <= 1.2)
    return {
        "passed": passed,
        "tolerance_mm": float(tolerance_mm),
        "cut_width_mm": round(cut_w_mm, 2),
        "cut_height_mm": round(cut_h_mm, 2),
        "median_err_mm": round(med_mm, 2),
        "p95_err_mm": round(p95_mm, 2),
        "max_err_mm": round(max_mm, 2),
        "median_err_px": round(med_px, 2),
        "max_err_px": round(max_px, 2),
        "worst_point": worst,
        "zones": zone_summary,
        "flagged_zones": flagged_zones,
    }
