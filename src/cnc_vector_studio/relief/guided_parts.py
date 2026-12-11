"""Guided 5-Step Part-Mask & Per-Part Height Engine for CNC Vector Studio.

Identifies separate, editable part masks (Face, Hair/Beard, Halo, Veil,
Body/Clothing, Uncertain/Dark Shadow) and applies per-part height offsets in mm
without treating all dark pixels as one feature.
"""

from __future__ import annotations

import base64
import zlib
from typing import Any

import cv2
import numpy as np

PART_ORDER = ("face", "hair", "halo", "veil", "body", "uncertain")

EYE_PART_KEYS = frozenset({"mary_eyes", "child_eyes"})
FACIAL_PART_KEYS = frozenset({
    "face",
    "hair",
    "mary_face",
    "mary_eyes",
    "mary_nose_lips",
    "child_face",
    "child_eyes",
    "child_nose_lips",
    "child_hair",
})
EYE_OFFSET_WARN_MM = 0.30
FACIAL_OFFSET_WARN_MM = 0.50

PART_META: dict[str, dict[str, Any]] = {
    "face": {"label": "Face", "color": (255, 165, 110), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm to protect face"},
    "hair": {"label": "Hair / Beard", "color": (168, 85, 247), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm (manual review)"},
    "halo": {"label": "Halo", "color": (250, 204, 21), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "veil": {"label": "Veil (Mary)", "color": (59, 130, 246), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "body": {"label": "Body / Clothing", "color": (34, 197, 94), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "uncertain": {"label": "Uncertain / Shadow", "color": (239, 68, 68), "default_offset_mm": 0.00, "hint": "Dark crevices — review before changing"},
}

ORNAMENT_ORDER = ("center", "points", "edges", "recessed", "uncertain")

ORNAMENT_META: dict[str, dict[str, Any]] = {
    "center": {"label": "Raised Center", "color": (250, 204, 21), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "points": {"label": "Star Points", "color": (59, 130, 246), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "edges": {"label": "Bevel Edges", "color": (34, 197, 94), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "recessed": {"label": "Recessed Grooves", "color": (168, 85, 247), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "uncertain": {"label": "Uncertain / Shadow", "color": (239, 68, 68), "default_offset_mm": 0.00, "hint": "Dark outer/crevice pixels to check"},
}

MARY_CHILD_ORDER = (
    "mary_face",
    "mary_eyes",
    "mary_nose_lips",
    "mary_veil_stars",
    "child_face",
    "child_eyes",
    "child_nose_lips",
    "child_hair",
    "halos",
    "clothing",
    "dark_folds",
    "uncertain",
)

MARY_CHILD_META: dict[str, dict[str, Any]] = {
    "mary_face": {"label": "Mary Face Shape", "color": (255, 178, 125), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.50 mm"},
    "mary_eyes": {"label": "Mary Eyes & Brows", "color": (236, 72, 153), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.30 mm"},
    "mary_nose_lips": {"label": "Mary Nose & Lips", "color": (249, 115, 22), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.50 mm"},
    "mary_veil_stars": {"label": "Mary Veil & Stars", "color": (59, 130, 246), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "child_face": {"label": "Child Face Shape", "color": (253, 186, 116), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.50 mm"},
    "child_eyes": {"label": "Child Eyes & Brows", "color": (244, 63, 94), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.30 mm"},
    "child_nose_lips": {"label": "Child Nose & Lips", "color": (234, 88, 12), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.50 mm"},
    "child_hair": {"label": "Child Hair", "color": (168, 85, 247), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm; warn > ±0.50 mm"},
    "halos": {"label": "Both Halos", "color": (250, 204, 21), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "clothing": {"label": "Clothing & Hands", "color": (34, 197, 94), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "dark_folds": {"label": "Dark Folds", "color": (20, 184, 166), "default_offset_mm": 0.00, "hint": "Additional offset (±mm) — starts at 0.00 mm"},
    "uncertain": {"label": "Uncertain Shadows", "color": (239, 68, 68), "default_offset_mm": 0.00, "hint": "Review before raising or recessing"},
}


def is_complete_figure_image(name_or_path: str) -> bool:
    """Return True when filename/title indicates a complete figure (disable Ornament/Star preset)."""
    low = (name_or_path or "").lower()
    figure_tokens = (
        "gold star on mary",
        "mary",
        "jesus",
        "christ",
        "saint",
        "angel",
        "apostle",
        "john",
        "crucifixion",
        "virgin",
        "child",
    )
    return any(tok in low for tok in figure_tokens)


def is_mary_and_child_image(name_or_path: str) -> bool:
    """Return True when filename/title indicates the complete Mary & Child figure."""
    low = (name_or_path or "").lower()
    return ("gold star on mary" in low) or ("mary" in low and "child" in low) or ("mother of jesus" in low)


def auto_propose_part_masks(orig_rgb: np.ndarray, fg_mask: np.ndarray, include_veil: bool = True) -> dict[str, np.ndarray]:
    """Propose initial non-overlapping part masks (uint8 0/1) for Face, Hair, Halo, Veil, Body, Uncertain."""
    h, w = fg_mask.shape[:2]
    rgb = orig_rgb[:, :, :3]
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 1.2)
    grad_mag = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3) ** 2 + cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3) ** 2
    tex = cv2.GaussianBlur(np.sqrt(grad_mag), (15, 15), 4.0)
    yy, xx = np.mgrid[0:h, 0:w]
    yn = yy.astype(np.float32) / max(1, h)

    upper_g = blur[: max(16, int(h * 0.55)), :]
    circles = cv2.HoughCircles(
        upper_g,
        cv2.HOUGH_GRADIENT,
        dp=1.4,
        minDist=max(16, int(w * 0.25)),
        param1=90,
        param2=42,
        minRadius=max(10, int(w * 0.14)),
        maxRadius=max(20, int(w * 0.48)),
    )

    face = np.zeros((h, w), dtype=bool)
    halo = np.zeros((h, w), dtype=bool)
    if circles is not None and len(circles[0]) > 0:
        for cx, cy, r in circles[0][:2]:
            dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
            face |= fg_mask & (dist <= r * 0.52)
            tex_thr = float(np.percentile(tex[fg_mask], 58)) if np.any(fg_mask) else 255.0
            halo |= fg_mask & (dist > r * 0.58) & (dist <= r * 1.05) & (tex < tex_thr)
    else:
        cx, cy, r = w * 0.5, h * 0.22, w * 0.34
        dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        face = fg_mask & (dist <= r * 0.50)
        halo = fg_mask & (dist > r * 0.56) & (dist <= r * 1.05)

    k_dil = max(5, int(round(w * 0.12)) | 1)
    head_zone = cv2.dilate(face.astype(np.uint8), np.ones((k_dil, k_dil), np.uint8)) > 0
    hair = fg_mask & head_zone & (~face) & (~halo) & (gray < 115)

    veil = np.zeros((h, w), dtype=bool)
    if include_veil:
        veil = fg_mask & (~face) & (~halo) & (~hair) & (yn >= 0.14) & (yn <= 0.52)

    uncertain = fg_mask & (~face) & (~halo) & (~hair) & (gray < 55)
    body = fg_mask & (~face) & (~halo) & (~hair) & (~veil) & (~uncertain)

    return {
        "face": face.astype(np.uint8),
        "hair": hair.astype(np.uint8),
        "halo": halo.astype(np.uint8),
        "veil": veil.astype(np.uint8),
        "body": body.astype(np.uint8),
        "uncertain": uncertain.astype(np.uint8),
    }


def auto_propose_ornament_masks(orig_rgb: np.ndarray, fg_mask: np.ndarray) -> dict[str, np.ndarray]:
    """Propose ornament/star masks: Raised Center, Star Points, Bevel Edges, Recessed Grooves, Uncertain."""
    h, w = fg_mask.shape[:2]
    rgb = orig_rgb[:, :, :3]
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    # Distance transform from silhouette boundary
    dist_map = cv2.distanceTransform(fg_mask.astype(np.uint8), cv2.DIST_L2, 5)
    max_d = max(1.0, float(dist_map.max()))
    d_norm = dist_map / max_d

    # Centroid of foreground
    ys, xs = np.where(fg_mask)
    cx = float(np.mean(xs)) if xs.size else w * 0.5
    cy = float(np.mean(ys)) if ys.size else h * 0.5
    yy, xx = np.mgrid[0:h, 0:w]
    rad_c = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / max(1.0, max(w, h) * 0.5)

    # 1. Bevel Edges: outer perimeter rim
    edges = fg_mask & (d_norm <= 0.16)
    # 2. Uncertain / Dark Shadow: very dark pixels near outer rim or deep crevices
    uncertain = fg_mask & (gray < 48) & (d_norm <= 0.25)
    # 3. Recessed Decoration / Grooves: dark inner engraved lines
    recessed = fg_mask & (~edges) & (~uncertain) & (gray < 92)
    # 4. Raised Center: inner core boss
    center = fg_mask & (~edges) & (~uncertain) & (~recessed) & ((rad_c <= 0.30) | (d_norm >= 0.55))
    # 5. Star Points: remaining outward rays/points
    points = fg_mask & (~edges) & (~uncertain) & (~recessed) & (~center)

    return {
        "center": center.astype(np.uint8),
        "points": points.astype(np.uint8),
        "edges": edges.astype(np.uint8),
        "recessed": recessed.astype(np.uint8),
        "uncertain": uncertain.astype(np.uint8),
    }


def apply_part_mask_brush(
    masks: dict[str, np.ndarray],
    active_part: str,
    *,
    u: float,
    v: float,
    width_mm: float,
    diameter_mm: float,
    add_mode: bool,
    fg_mask: np.ndarray,
) -> dict[str, np.ndarray]:
    """Paint Add-to-Area or Remove-from-Area onto `active_part`, keeping masks mutually exclusive."""
    if active_part not in masks:
        return masks
    h, w = fg_mask.shape[:2]
    px_mm = max(1e-4, float(width_mm) / max(1.0, float(w)))
    rad_px = max(2.0, (float(diameter_mm) * 0.5) / px_mm)
    cx = float(np.clip(u, 0.0, 1.0)) * max(1, w - 1)
    cy = float(np.clip(v, 0.0, 1.0)) * max(1, h - 1)
    yy, xx = np.ogrid[:h, :w]
    dab = (((xx - cx) ** 2 + (yy - cy) ** 2) <= (rad_px * rad_px)) & fg_mask

    out = {k: m.copy() for k, m in masks.items()}
    if add_mode:
        for k in out:
            if k == active_part:
                out[k][dab] = 1
            else:
                out[k][dab] = 0
    else:
        out[active_part][dab] = 0
    return out


def apply_part_height_offsets_mm(
    base_z_mm: np.ndarray,
    fg_mask: np.ndarray,
    masks: dict[str, np.ndarray],
    offsets_mm: dict[str, float],
    max_relief_mm: float,
) -> np.ndarray:
    """Apply inward-feathered per-part mm height offsets strictly bounded inside each mask.

    Guarantees 0.000000 mm change to any pixel outside the union of masks with non-zero offsets.
    """
    delta = np.zeros_like(base_z_mm, dtype=np.float32)
    any_nonzero = False
    for key, m in masks.items():
        off = float(offsets_mm.get(key, 0.0))
        if m is None or abs(off) < 1e-4:
            continue
        any_nonzero = True
        if m.shape != base_z_mm.shape:
            m = cv2.resize(m.astype(np.uint8), (base_z_mm.shape[1], base_z_mm.shape[0]), interpolation=cv2.INTER_NEAREST)
        m_bin = (m > 0) & fg_mask
        if not np.any(m_bin):
            continue
        dist_in = cv2.distanceTransform(m_bin.astype(np.uint8), cv2.DIST_L2, 5)
        soft = np.clip(dist_in / 4.0, 0.0, 1.0) * m_bin.astype(np.float32)
        delta += soft * off
    if not any_nonzero:
        return base_z_mm.astype(np.float32, copy=True)
    out = np.where(fg_mask, np.clip(base_z_mm + delta, 0.0, max(0.5, float(max_relief_mm))), 0.0)
    return out.astype(np.float32)


def render_single_part_mask_overlay(
    orig_rgb: np.ndarray,
    fg_mask: np.ndarray,
    part_key: str,
    mask_u8: np.ndarray | None,
) -> np.ndarray:
    """Render one selected part mask ALONE over the original image with a crisp contour outline."""
    h, w = fg_mask.shape[:2]
    rgb = orig_rgb[:, :, :3].copy()
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    rgb[~fg_mask] = (28, 32, 38)
    if mask_u8 is None:
        return rgb
    m = mask_u8
    if m.shape != (h, w):
        m = cv2.resize(m.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
    sel = (m > 0) & fg_mask
    vis = rgb.copy()
    all_meta = {**PART_META, **ORNAMENT_META, **MARY_CHILD_META}
    col_t = all_meta.get(part_key, {}).get("color", (0, 215, 255))
    if np.any(sel):
        col = np.array(col_t, dtype=np.float32)
        vis[sel] = np.clip(0.55 * vis[sel].astype(np.float32) + 0.45 * col, 0, 255).astype(np.uint8)
        cnts, _ = cv2.findContours(sel.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(vis, cnts, -1, (0, 255, 180), 2)
    return vis


def render_part_masks_overlay(orig_rgb: np.ndarray, fg_mask: np.ndarray, masks: dict[str, np.ndarray]) -> np.ndarray:
    """Render colored part masks cleanly over the original image."""
    h, w = fg_mask.shape[:2]
    rgb = orig_rgb[:, :, :3].copy()
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    rgb[~fg_mask] = (28, 32, 38)
    vis = rgb.copy()
    all_meta = {**PART_META, **ORNAMENT_META, **MARY_CHILD_META}
    for key, m in masks.items():
        if m is None or key not in all_meta:
            continue
        if m.shape != (h, w):
            m = cv2.resize(m.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
        sel = (m > 0) & fg_mask
        if np.any(sel):
            col = np.array(all_meta[key]["color"], dtype=np.float32)
            vis[sel] = np.clip(0.42 * vis[sel].astype(np.float32) + 0.58 * col, 0, 255).astype(np.uint8)
    return vis


def _flood_face_contour(
    gray: np.ndarray,
    fg_mask: np.ndarray,
    seed_xy: tuple[int, int],
    max_radius_px: int,
) -> np.ndarray:
    """Grow a smooth contour-following face mask from `seed_xy` bounded by dark veil/hair edges."""
    h, w = gray.shape[:2]
    sx, sy = int(np.clip(seed_xy[0], 0, w - 1)), int(np.clip(seed_xy[1], 0, h - 1))
    # Smooth slightly so skin shading doesn't block flood, but strong dark outlines (veil/hair) stop it
    sm = cv2.GaussianBlur(gray, (5, 5), 1.0)
    cand = fg_mask & (sm >= 58)
    yy, xx = np.ogrid[:h, :w]
    cand &= (((xx - sx) ** 2 + (yy - sy) ** 2) <= (max_radius_px * max_radius_px))
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8))
    if n_lbl <= 1:
        return np.zeros((h, w), dtype=bool)
    # Pick the largest connected skin region inside the face search circle
    best_lbl = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    face = labels == best_lbl
    # Fill interior holes (eyes/pupils/nostrils/mouth) so face contour is a clean solid shape
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    face = cv2.morphologyEx(face.astype(np.uint8), cv2.MORPH_CLOSE, k_close) > 0
    # Flood-fill background from border to fill any remaining internal holes
    ff = (~face).astype(np.uint8)
    n2, l2 = cv2.connectedComponents(ff)
    border_lbls = set(np.unique(l2[0, :])) | set(np.unique(l2[-1, :])) | set(np.unique(l2[:, 0])) | set(np.unique(l2[:, -1]))
    filled = np.isin(l2, list(border_lbls), invert=True) | face
    return filled & fg_mask


def auto_propose_mary_child_masks(orig_rgb: np.ndarray, fg_mask: np.ndarray) -> dict[str, np.ndarray]:
    """Propose contour-following editable masks for Mary & Child Jesus (no rectangular bands)."""
    h, w = fg_mask.shape[:2]
    rgb = orig_rgb[:, :, :3]
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    # 1. Grow Mary & Child face contours from anatomical face seeds (bounded by dark veil/hair outlines)
    mary_face_all = _flood_face_contour(gray, fg_mask, (int(w * 0.45), int(h * 0.29)), int(w * 0.14))
    child_face_all = _flood_face_contour(gray, fg_mask & (~mary_face_all), (int(w * 0.65), int(h * 0.43)), int(w * 0.10))

    # 2. Extract actual curved eyes & eyebrows inside upper 55% of each face via adaptive threshold + CC filter
    def _extract_eyes(face_m: np.ndarray) -> np.ndarray:
        out = np.zeros((h, w), dtype=bool)
        ys, xs = np.where(face_m)
        if not ys.size:
            return out
        y0, y1 = int(ys.min()), int(ys.min() + (ys.max() - ys.min()) * 0.56)
        x0, x1 = int(xs.min()), int(xs.max())
        roi_g = gray[y0:y1, x0:x1]
        roi_f = face_m[y0:y1, x0:x1]
        if roi_g.size == 0:
            return out
        adap = cv2.adaptiveThreshold(roi_g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 8) > 0
        cand = adap & roi_f
        n_l, lbls, stats, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8))
        for i in range(1, n_l):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if 35 <= area <= max(600, int(w * h * 0.004)):
                out[y0:y1, x0:x1] |= (lbls == i)
        # Slightly dilate 2px to include eyelid rims cleanly
        out = cv2.dilate(out.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        return out & face_m

    mary_eyes = _extract_eyes(mary_face_all)
    child_eyes = _extract_eyes(child_face_all)

    # 3. Extract nose & lips inside lower-center of each face using smooth elliptical zone (no straight cutoffs)
    def _extract_nose_lips(face_m: np.ndarray, eyes_m: np.ndarray) -> np.ndarray:
        out = np.zeros((h, w), dtype=bool)
        ys, xs = np.where(face_m)
        if not ys.size:
            return out
        cy = float(ys.min() + (ys.max() - ys.min()) * 0.65)
        ry = max(8.0, float(ys.max() - ys.min()) * 0.24)
        cx = float(np.mean(xs))
        rx = max(8.0, float(xs.max() - xs.min()) * 0.24)
        yy, xx = np.ogrid[:h, :w]
        zone = face_m & (~eyes_m) & ((((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2) <= 1.0)
        return zone

    mary_nose_lips = _extract_nose_lips(mary_face_all, mary_eyes)
    child_nose_lips = _extract_nose_lips(child_face_all, child_eyes)

    mary_face = mary_face_all & (~mary_eyes) & (~mary_nose_lips)
    child_face = child_face_all & (~child_eyes) & (~child_nose_lips)

    # 4. Child hair: dark connected region directly bordering top/right of Child face
    k_hair = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(9, int(w * 0.04) | 1), max(9, int(w * 0.04) | 1)))
    c_border = (cv2.dilate(child_face_all.astype(np.uint8), k_hair) > 0) & (~child_face_all) & (~mary_face_all)
    child_hair = fg_mask & c_border & (gray < 88)

    # 5. Halos: bright smooth rings bordering outside of heads/hair
    yy, xx = np.mgrid[0:h, 0:w]
    yn = yy.astype(np.float32) / max(1, h)
    xn = xx.astype(np.float32) / max(1, w)
    m_rad = np.sqrt((xn - 0.45) ** 2 + (yn - 0.27) ** 2)
    c_rad = np.sqrt((xn - 0.66) ** 2 + (yn - 0.42) ** 2)
    halos = fg_mask & (~mary_face_all) & (~child_face_all) & (~child_hair) & (
        (((m_rad >= 0.14) & (m_rad <= 0.24) & (yn <= 0.39)) | ((c_rad >= 0.10) & (c_rad <= 0.17) & (yn <= 0.54)))
        & (gray >= 85)
    )

    # 6. Veil & stars, dark folds, uncertain shadows, clothing
    mary_veil_stars = fg_mask & (~mary_face_all) & (~child_face_all) & (~child_hair) & (~halos) & (yn >= 0.14) & (yn <= 0.62) & (xn <= 0.62) & (gray >= 62)
    uncertain = fg_mask & (~mary_face_all) & (~child_face_all) & (~child_hair) & (~halos) & (gray < 44)
    dark_folds = fg_mask & (~mary_face_all) & (~child_face_all) & (~child_hair) & (~halos) & (~uncertain) & (gray < 78)
    clothing = fg_mask & (~mary_face_all) & (~child_face_all) & (~child_hair) & (~halos) & (~mary_veil_stars) & (~uncertain) & (~dark_folds)

    return {
        "mary_face": mary_face.astype(np.uint8),
        "mary_eyes": mary_eyes.astype(np.uint8),
        "mary_nose_lips": mary_nose_lips.astype(np.uint8),
        "mary_veil_stars": mary_veil_stars.astype(np.uint8),
        "child_face": child_face.astype(np.uint8),
        "child_eyes": child_eyes.astype(np.uint8),
        "child_nose_lips": child_nose_lips.astype(np.uint8),
        "child_hair": child_hair.astype(np.uint8),
        "halos": halos.astype(np.uint8),
        "clothing": clothing.astype(np.uint8),
        "dark_folds": dark_folds.astype(np.uint8),
        "uncertain": uncertain.astype(np.uint8),
    }


def reconstruct_clean_eye_and_hair_relief(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    masks: dict[str, np.ndarray],
    orig_rgb: np.ndarray,
) -> np.ndarray:
    """Eliminate chaotic black-pupil/white-sclera craters inside eyes and smooth harsh hair pits."""
    out = z_mm.astype(np.float32).copy()
    h, w = out.shape[:2]
    rgb = orig_rgb[:, :, :3]
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0

    # Smooth base dome inside eye masks so dark pupils don't carve irregular craters
    eye_union = np.zeros((h, w), dtype=bool)
    for ek in ("mary_eyes", "child_eyes"):
        em = masks.get(ek)
        if em is not None:
            eb = (em > 0) if em.shape == (h, w) else (cv2.resize(em.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0)
            eye_union |= eb
    if np.any(eye_union):
        # Smooth eyeball surface + crisp shallow eyelid/brow outline
        eye_dome = cv2.GaussianBlur(out, (0, 0), sigmaX=4.5) + 0.14
        # Crisp shallow eyelid/brow rim from smoothed luminance gradient (never deep crater)
        l_sm = cv2.GaussianBlur(gray, (3, 3), 0.7)
        l_edge = cv2.morphologyEx((l_sm * 255).astype(np.uint8), cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).astype(np.float32) / 255.0
        clean_eye_z = eye_dome - 0.14 * np.clip(l_edge * 2.2, 0.0, 1.0)
        soft_eye = cv2.GaussianBlur(eye_union.astype(np.float32), (0, 0), sigmaX=1.5)
        out = out * (1.0 - soft_eye) + clean_eye_z * soft_eye

    # Smooth harsh dark pits in Child's hair while keeping gentle strand grooves
    hm = masks.get("child_hair")
    if hm is not None:
        hb = (hm > 0) if hm.shape == (h, w) else (cv2.resize(hm.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0)
        if np.any(hb):
            hair_env = cv2.GaussianBlur(out, (0, 0), sigmaX=5.0)
            hair_clean = np.maximum(out, hair_env * 0.90 + 0.18)
            soft_h = cv2.GaussianBlur(hb.astype(np.float32), (0, 0), sigmaX=2.0)
            out = out * (1.0 - soft_h) + hair_clean * soft_h

    return np.where(fg_mask, np.maximum(0.0, out), 0.0).astype(np.float32)


def build_anatomical_eye_relief(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    eye_specs: list[dict[str, Any]],
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Build shallow, smooth 3D eye relief (eyeball dome, lids, convex iris, shallow pupil, brow ridge)
    from explicit anatomical outlines — eliminating flat iris patches and deep pupil holes.
    """
    out = z_mm.astype(np.float32).copy()
    h, w = out.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    sclera_mask = np.zeros((h, w), dtype=bool)
    lid_mask = np.zeros((h, w), dtype=bool)
    iris_mask = np.zeros((h, w), dtype=bool)
    pupil_mask = np.zeros((h, w), dtype=bool)
    brow_mask = np.zeros((h, w), dtype=bool)

    for spec in eye_specs:
        cx = float(spec["eye_center_uv"][0]) * (w - 1)
        cy = float(spec["eye_center_uv"][1]) * (h - 1)
        rx = max(4.0, float(spec["eye_rx_uv"]) * w)
        ry = max(3.0, float(spec["eye_ry_uv"]) * h)
        ang = float(np.deg2rad(float(spec.get("tilt_deg", 0.0))))
        ca, sa = float(np.cos(ang)), float(np.sin(ang))
        dx, dy = xx - cx, yy - cy
        xr = dx * ca + dy * sa
        yr = -dx * sa + dy * ca
        r_eye = np.sqrt((xr / rx) ** 2 + (yr / ry) ** 2)
        in_eye = fg_mask & (r_eye <= 1.0)
        sclera_mask |= in_eye

        # Smooth underlying eye socket first so painted dark pupil pits don't bleed through
        socket_zone = fg_mask & (r_eye <= 1.35)
        if np.any(socket_zone):
            # Sample surrounding cheek/brow average height (excluding dark paint)
            base_socket = cv2.GaussianBlur(out, (0, 0), sigmaX=max(4.0, rx * 0.45))
            # Eyeball spherical dome (+0.22 mm at center, smooth cosine fade to rim)
            dome = np.where(in_eye, 0.22 * np.sqrt(np.clip(1.0 - r_eye * r_eye, 0.0, 1.0)), 0.0)
            # Raised upper & lower eyelid rim (+0.10 mm) + shallow lash crease (-0.07 mm)
            lid_rim = np.exp(-0.5 * ((r_eye - 0.96) / 0.14) ** 2) * 0.10
            lash_groove = np.exp(-0.5 * ((r_eye - 0.88) / 0.07) ** 2) * (-0.07)
            lid_mask |= fg_mask & (r_eye >= 0.78) & (r_eye <= 1.16)

            # Convex iris dome (+0.09 mm proud of sclera — NO flat patch!)
            ix = float(spec["iris_center_uv"][0]) * (w - 1)
            iy = float(spec["iris_center_uv"][1]) * (h - 1)
            ir = max(2.5, float(spec["iris_r_uv"]) * w)
            r_iris = np.sqrt((xx - ix) ** 2 + (yy - iy) ** 2) / ir
            in_iris = in_eye & (r_iris <= 1.0)
            iris_mask |= in_iris
            iris_dome = np.where(in_iris, 0.09 * np.sqrt(np.clip(1.0 - r_iris * r_iris, 0.0, 1.0)), 0.0)

            # Shallow pupil dimple (-0.03 mm — NEVER a deep hole!)
            pr = max(1.2, float(spec["pupil_r_uv"]) * w)
            r_pup = np.sqrt((xx - ix) ** 2 + (yy - iy) ** 2) / pr
            in_pup = in_eye & (r_pup <= 1.0)
            pupil_mask |= in_pup
            pup_dimple = np.where(in_pup, -0.03 * np.clip(1.0 - r_pup * r_pup, 0.0, 1.0), 0.0)

            target_eye = base_socket + dome + lid_rim + lash_groove + iris_dome + pup_dimple
            blend = cv2.GaussianBlur(socket_zone.astype(np.float32), (0, 0), sigmaX=max(1.5, rx * 0.12))
            out = out * (1.0 - blend) + target_eye * blend

        # Curved Eyebrow ridge (+0.15 mm)
        brow_pts = spec.get("brow_points_uv") or []
        if len(brow_pts) >= 2:
            b_local = np.zeros((h, w), dtype=np.uint8)
            pts_px = np.array([[int(round(px * (w - 1))), int(round(py * (h - 1)))] for px, py in brow_pts], dtype=np.int32)
            thick = max(2, int(round(ry * 0.55)))
            cv2.polylines(b_local, [pts_px], isClosed=False, color=255, thickness=thick, lineType=cv2.LINE_AA)
            brow_mask |= fg_mask & (b_local > 0)
            brow_f = cv2.GaussianBlur(b_local.astype(np.float32) / 255.0, (0, 0), sigmaX=max(1.5, thick * 0.45))
            out += brow_f * 0.15 * fg_mask.astype(np.float32)

    masks_out = {
        "sclera": sclera_mask.astype(np.uint8),
        "lids": lid_mask.astype(np.uint8),
        "iris": iris_mask.astype(np.uint8),
        "pupil": pupil_mask.astype(np.uint8),
        "eyebrow": brow_mask.astype(np.uint8),
    }
    return np.where(fg_mask, np.maximum(0.0, out), 0.0).astype(np.float32), masks_out


def classify_anomalies_by_mask(
    z_mm: np.ndarray,
    fg_mask: np.ndarray,
    masks: dict[str, np.ndarray],
    threshold_mm: float = 0.65,
) -> dict[str, dict[str, int]]:
    """Classify spikes and pits by part mask so genuine ornament/edge detail is separated from face errors."""
    med = cv2.medianBlur(z_mm.astype(np.float32), 5)
    diff = z_mm - med
    sp_m = fg_mask & (diff > float(threshold_mm))
    pt_m = fg_mask & (diff < -float(threshold_mm))
    report: dict[str, dict[str, int]] = {}
    for k, m in masks.items():
        mb = (m > 0) if m.shape == z_mm.shape else (cv2.resize(m.astype(np.uint8), (z_mm.shape[1], z_mm.shape[0]), interpolation=cv2.INTER_NEAREST) > 0)
        sp_c = int(np.sum(sp_m & mb))
        pt_c = int(np.sum(pt_m & mb))
        if sp_c or pt_c:
            report[k] = {"spikes": sp_c, "pits": pt_c}
    return report


def detect_relief_anomalies(z_mm: np.ndarray, fg_mask: np.ndarray, uncertain_mask: np.ndarray | None = None) -> dict[str, int]:
    """Count suspicious spikes, deep pits, and uncertain dark pixels for Step 4 Review."""
    if not np.any(fg_mask):
        return {"spikes": 0, "pits": 0, "uncertain_px": 0}
    med = cv2.medianBlur(z_mm.astype(np.float32), 5)
    diff = z_mm - med
    spikes = int(np.sum(fg_mask & (diff > 0.65)))
    pits = int(np.sum(fg_mask & (diff < -0.65)))
    unc = int(np.sum((uncertain_mask > 0) & fg_mask)) if uncertain_mask is not None else 0
    return {"spikes": spikes, "pits": pits, "uncertain_px": unc}


def clean_isolated_spikes_and_pits(z_mm: np.ndarray, fg_mask: np.ndarray, threshold_mm: float = 0.65) -> np.ndarray:
    """Replace only isolated spike/pit outliers with 5x5 local median without flattening facial detail."""
    med = cv2.medianBlur(z_mm.astype(np.float32), 5)
    diff = np.abs(z_mm - med)
    outlier = fg_mask & (diff > float(threshold_mm))
    out = np.where(outlier, med, z_mm).astype(np.float32)
    return out


def encode_part_masks_dict(masks: dict[str, np.ndarray]) -> dict[str, Any]:
    """Compress part masks to base64 zlib payloads for .cncvector persistence."""
    out: dict[str, Any] = {}
    for k, m in masks.items():
        u8 = (m > 0).astype(np.uint8)
        out[k] = {
            "shape": [int(u8.shape[0]), int(u8.shape[1])],
            "b64": base64.b64encode(zlib.compress(u8.tobytes(), level=6)).decode("ascii"),
        }
    return out


def decode_part_masks_dict(payload: dict[str, Any]) -> dict[str, np.ndarray]:
    """Restore compressed part masks from .cncvector."""
    out: dict[str, np.ndarray] = {}
    for k, item in payload.items():
        if not isinstance(item, dict):
            continue
        sh = item.get("shape")
        b64 = item.get("b64")
        if isinstance(sh, list) and len(sh) == 2 and isinstance(b64, str):
            raw = zlib.decompress(base64.b64decode(b64))
            arr = np.frombuffer(raw, dtype=np.uint8).reshape((int(sh[0]), int(sh[1]))).copy()
            out[k] = arr
    return out
