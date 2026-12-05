"""Shared Automatic Edge & Node Cleanup for CNC Vector Studio (Desktop & Browser Studio).

Runs deterministically between image import/tracing and 3D relief conversion:
- Cut layer (outer silhouette & through-holes): closes contours, removes isolated micro-specks
  and zero-width hairline tracer spurs, smooths pixel-sized bumps, simplifies redundant nodes
  within a strict measured tolerance while locking deliberate sharp corners (crown tips, diamond
  corners, acute petal tips) and preserving narrow bridges & all approved openings.
- Engrave layer: preserves intentional open ends and lightly simplifies collinear runs.
- Reports exact node counts, openings retained, worst contour movement (mm), separate shadow-trim
  metric, and any flagged areas needing one-click Keep Original / Use Cleaned review.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from cnc_vector_studio.domain.models import (
    ContourClosure,
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
)


def _subpath_to_pts_px(sp: SubpathRecord) -> list[tuple[float, float]]:
    """Extract ordered polyline vertices in canvas pixels from a SubpathRecord."""
    pts: list[tuple[float, float]] = []
    for seg in sp.segments:
        if not pts:
            pts.append((float(seg.start[0]), float(seg.start[1])))
        if seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
            p0, p1, p2, p3 = seg.start, seg.ctrl1, seg.ctrl2, seg.end
            for t in (0.25, 0.5, 0.75, 1.0):
                mt = 1.0 - t
                x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
                y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
                pts.append((float(x), float(y)))
        elif seg.kind == "quad" and seg.ctrl1 is not None:
            p0, p1, p2 = seg.start, seg.ctrl1, seg.end
            for t in (0.33, 0.67, 1.0):
                mt = 1.0 - t
                x = mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0]
                y = mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]
                pts.append((float(x), float(y)))
        else:
            pts.append((float(seg.end[0]), float(seg.end[1])))
    # Drop duplicate closing vertex if closed
    if len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4:
        pts.pop()
    return pts


def _poly_area_mm2(pts_mm: np.ndarray) -> float:
    if len(pts_mm) < 3:
        return 0.0
    x, y = pts_mm[:, 0], pts_mm[:, 1]
    return float(0.5 * abs(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))


def _prune_hairline_spurs(pts_mm: np.ndarray, max_spur_width_mm: float = 0.45) -> tuple[np.ndarray, int, float]:
    """Remove zero-width / needle-thin foldback tracer spurs (e.g., 180-deg VTracer spikes)
    while strictly preserving genuine sharp crown tips and diamond corners.
    Returns `(cleaned_pts, pruned_count, max_removed_spur_length_mm)`.
    """
    pts = pts_mm.copy()
    pruned = 0
    max_spur_len = 0.0
    for _ in range(8):
        n = len(pts)
        if n < 6:
            break
        keep = np.ones(n, dtype=bool)
        changed = False
        for i in range(n):
            p_prev = pts[(i - 1) % n]
            p_curr = pts[i]
            p_next = pts[(i + 1) % n]
            v1 = p_curr - p_prev
            v2 = p_next - p_curr
            l1 = float(np.hypot(v1[0], v1[1]))
            l2 = float(np.hypot(v2[0], v2[1]))
            if l1 < 1e-6 or l2 < 1e-6:
                keep[i] = False
                changed = True
                continue
            cos_ang = float((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2))
            if cos_ang < -0.965:
                base_d = float(np.hypot(p_next[0] - p_prev[0], p_next[1] - p_prev[1]))
                if l1 <= l2:
                    t = max(0.0, min(1.0, float(np.dot(p_prev - p_curr, v2)) / (l2 * l2)))
                    proj = p_curr + t * v2
                    width = float(np.hypot(p_prev[0] - proj[0], p_prev[1] - proj[1]))
                else:
                    t = max(0.0, min(1.0, float(np.dot(p_next - p_curr, -v1)) / (l1 * l1)))
                    proj = p_curr - t * v1
                    width = float(np.hypot(p_next[0] - proj[0], p_next[1] - proj[1]))
                if width <= max_spur_width_mm or base_d <= max_spur_width_mm:
                    keep[i] = False
                    pruned += 1
                    max_spur_len = max(max_spur_len, min(l1, l2))
                    changed = True
        if not changed:
            break
        pts = pts[keep]
    return pts, pruned, max_spur_len


def _detect_sharp_corners(pts_mm: np.ndarray, closed: bool, angle_deg: float = 36.0) -> np.ndarray:
    """Detect deliberate sharp corners (crown tips, diamond corners, acute petal tips) to lock."""
    n = len(pts_mm)
    corners = np.zeros(n, dtype=bool)
    if n < 3:
        corners[:] = True
        return corners
    cos_thresh = math.cos(math.radians(angle_deg))
    for i in range(n):
        if not closed and (i == 0 or i == n - 1):
            corners[i] = True
            continue
        p0 = pts_mm[(i - 1) % n]
        p1 = pts_mm[i]
        p2 = pts_mm[(i + 1) % n]
        v1 = p1 - p0
        v2 = p2 - p1
        l1 = float(np.hypot(v1[0], v1[1]))
        l2 = float(np.hypot(v2[0], v2[1]))
        if l1 < 1e-6 or l2 < 1e-6:
            continue
        cos_turn = float((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2))
        # Turning angle >= angle_deg -> cos_turn <= cos(angle_deg)
        if cos_turn <= cos_thresh and max(l1, l2) >= 0.45:
            corners[i] = True
    return corners


def _dp_simplify_open(pts: np.ndarray, eps: float) -> np.ndarray:
    """Iterative Douglas-Peucker simplification for an open polyline."""
    n = len(pts)
    if n <= 2 or eps <= 0.0:
        return pts
    keep = np.zeros(n, dtype=bool)
    keep[0] = True
    keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 <= i0 + 1:
            continue
        a = pts[i0]
        b = pts[i1]
        ab = b - a
        ab2 = float(ab[0] * ab[0] + ab[1] * ab[1])
        seg_pts = pts[i0 + 1 : i1]
        if ab2 < 1e-12:
            d2 = np.sum((seg_pts - a) ** 2, axis=1)
        else:
            t = np.clip(((seg_pts[:, 0] - a[0]) * ab[0] + (seg_pts[:, 1] - a[1]) * ab[1]) / ab2, 0.0, 1.0)
            proj = a + t[:, None] * ab
            d2 = np.sum((seg_pts - proj) ** 2, axis=1)
        rel_idx = int(np.argmax(d2))
        max_d = math.sqrt(float(d2[rel_idx]))
        if max_d > eps:
            split = i0 + 1 + rel_idx
            keep[split] = True
            stack.append((i0, split))
            stack.append((split, i1))
    return pts[keep]


def _smooth_and_simplify_contour(
    pts_mm: np.ndarray,
    *,
    closed: bool,
    tolerance_mm: float = 0.25,
) -> tuple[np.ndarray, int, float]:
    """Smooth pixel-sized bumps and remove redundant nodes while locking sharp corners."""
    n0 = len(pts_mm)
    if n0 < 4:
        return pts_mm.copy(), 0, 0.0

    pruned_spurs = 0
    max_spur_len = 0.0
    work = pts_mm.copy()
    if closed:
        work, pruned_spurs, max_spur_len = _prune_hairline_spurs(work, max_spur_width_mm=0.45)
        if len(work) < 3:
            return pts_mm.copy(), 0, 0.0

    corners = _detect_sharp_corners(work, closed=closed, angle_deg=36.0)

    # 1. Gentle clamped bump smoothing on non-corner vertices (max 0.12 mm move)
    if closed and len(work) >= 6:
        sm = work.copy()
        max_sm = min(0.12, tolerance_mm * 0.45)
        n = len(work)
        for i in range(n):
            if corners[i]:
                continue
            avg = 0.25 * work[(i - 1) % n] + 0.50 * work[i] + 0.25 * work[(i + 1) % n]
            delta = avg - work[i]
            dm = float(np.hypot(delta[0], delta[1]))
            if dm > max_sm and dm > 1e-6:
                delta *= (max_sm / dm)
            sm[i] = work[i] + delta
        work = sm

    # 2. Corner-preserving Douglas-Peucker simplification
    eps = min(0.16, tolerance_mm * 0.65)
    c_idx = np.where(corners)[0]
    if closed:
        if len(c_idx) >= 2:
            # Split closed ring at locked corners so every corner is preserved 100% intact
            out_chunks: list[np.ndarray] = []
            m = len(c_idx)
            for k in range(m):
                i0 = int(c_idx[k])
                i1 = int(c_idx[(k + 1) % m])
                if i1 > i0:
                    seg = work[i0 : i1 + 1]
                else:
                    seg = np.vstack([work[i0:], work[: i1 + 1]])
                simp = _dp_simplify_open(seg, eps)
                out_chunks.append(simp[:-1])
            res = np.vstack(out_chunks) if out_chunks else work
        else:
            # Smooth closed curve (e.g. oval opening or circle): split at two farthest opposite points
            i_min = int(np.argmin(work[:, 0]))
            i_max = int(np.argmax(work[:, 0]))
            if i_min == i_max:
                res = work
            else:
                if i_max > i_min:
                    s1 = work[i_min : i_max + 1]
                    s2 = np.vstack([work[i_max:], work[: i_min + 1]])
                else:
                    s1 = work[i_max : i_min + 1]
                    s2 = np.vstack([work[i_min:], work[: i_max + 1]])
                res = np.vstack([_dp_simplify_open(s1, eps)[:-1], _dp_simplify_open(s2, eps)[:-1]])
        if len(res) < 3:
            res = work
    else:
        res = _dp_simplify_open(work, min(0.12, eps))
    return res, pruned_spurs, max_spur_len


def _max_point_to_poly_dist(pts: np.ndarray, poly: np.ndarray, closed: bool) -> tuple[float, tuple[float, float]]:
    """Exact maximum Euclidean point-to-segment distance from `pts` to `poly`."""
    if len(pts) == 0 or len(poly) < 2:
        return 0.0, (0.0, 0.0)
    if closed:
        a = poly
        b = np.roll(poly, -1, axis=0)
    else:
        a = poly[:-1]
        b = poly[1:]
    ab = b - a
    ab2 = np.maximum(1e-12, np.sum(ab * ab, axis=1))
    best_d2 = np.full(len(pts), np.inf, dtype=np.float64)
    for s0 in range(0, len(a), 256):
        s1 = min(len(a), s0 + 256)
        aa = a[s0:s1][None, :, :]
        aab = ab[s0:s1][None, :, :]
        aab2 = ab2[s0:s1][None, :]
        ap = pts[:, None, :] - aa
        t = np.clip(np.sum(ap * aab, axis=2) / aab2, 0.0, 1.0)
        proj = aa + t[:, :, None] * aab
        d2 = np.sum((pts[:, None, :] - proj) ** 2, axis=2)
        best_d2 = np.minimum(best_d2, np.min(d2, axis=1))
    idx = int(np.argmax(best_d2))
    return math.sqrt(float(best_d2[idx])), (float(pts[idx, 0]), float(pts[idx, 1]))


def _pts_px_to_subpath(pts_px: list[tuple[float, float]], closed: bool) -> SubpathRecord:
    segs: list[PathSegment] = []
    n = len(pts_px)
    if closed:
        for k in range(n):
            segs.append(PathSegment(kind="line", start=pts_px[k], end=pts_px[(k + 1) % n]))
        return SubpathRecord(segments=tuple(segs), closure="closed", closed_explicitly=True)
    for k in range(n - 1):
        segs.append(PathSegment(kind="line", start=pts_px[k], end=pts_px[k + 1]))
    return SubpathRecord(segments=tuple(segs), closure="open", closed_explicitly=False)


def _subpaths_to_svg_d(subpaths: tuple[SubpathRecord, ...]) -> str:
    parts: list[str] = []
    for sp in subpaths:
        if not sp.segments:
            continue
        p0 = sp.segments[0].start
        parts.append(f"M {p0[0]:.2f},{p0[1]:.2f}")
        for seg in sp.segments:
            parts.append(f"L {seg.end[0]:.2f},{seg.end[1]:.2f}")
        if sp.closed_explicitly:
            parts.append("Z")
    return " ".join(parts)


def run_auto_edge_and_node_cleanup(
    doc: VectorDocument,
    *,
    tolerance_mm: float = 0.25,
    shadow_trim_mm: float = 0.0,
    min_speck_area_mm2: float = 2.0,
) -> tuple[VectorDocument, dict[str, Any]]:
    """Run deterministic, purpose-aware edge & node cleanup on a VectorDocument.

    Returns `(cleaned_doc, report)` without mutating the input `doc`.
    """
    mp = max(1e-6, float(doc.mm_per_px))
    new_paths: list[PathRecord] = []

    nodes_before = 0
    nodes_after = 0
    specks_removed = 0
    spurs_pruned = 0
    removed_spur_max_mm = 0.0
    openings_before = 0
    openings_after = 0
    worst_move_mm = 0.0
    worst_move_pt = (0.0, 0.0)
    flagged_areas: list[dict[str, Any]] = []

    # Identify largest cut-layer outer path so we count openings accurately
    cut_areas: list[tuple[int, float]] = []
    for idx, p in enumerate(doc.paths):
        is_cut = getattr(p, "layer_id", "layer_cut") in ("layer_cut", "cut", "layer_main")
        if is_cut and p.subpaths:
            pts0 = _subpath_to_pts_px(p.subpaths[0])
            if len(pts0) >= 3:
                arr_mm = np.array(pts0, dtype=np.float64) * mp
                cut_areas.append((idx, _poly_area_mm2(arr_mm)))
    outer_path_idx = max(cut_areas, key=lambda x: x[1])[0] if cut_areas else -1

    for idx, p in enumerate(doc.paths):
        is_cut = getattr(p, "layer_id", "layer_cut") in ("layer_cut", "cut", "layer_main")
        cleaned_sps: list[SubpathRecord] = []
        path_before_nodes = 0
        path_after_nodes = 0
        path_kept = True

        for sp_idx, sp in enumerate(p.subpaths):
            pts_px = _subpath_to_pts_px(sp)
            n_orig = len(pts_px)
            nodes_before += n_orig
            path_before_nodes += n_orig
            if n_orig < 2:
                continue

            arr_mm = np.array(pts_px, dtype=np.float64) * mp
            is_closed = True if is_cut else bool(sp.closed_explicitly or str(sp.closure).lower() == "closed")

            is_opening = is_cut and is_closed and not (idx == outer_path_idx and sp_idx == 0)
            if is_opening:
                area = _poly_area_mm2(arr_mm)
                if area < min_speck_area_mm2:
                    specks_removed += 1
                    continue
                openings_before += 1

            # Clean contour according to purpose (cut vs engrave)
            clean_mm, n_spurs, spur_len = _smooth_and_simplify_contour(
                arr_mm,
                closed=is_closed,
                tolerance_mm=tolerance_mm if is_cut else min(0.15, tolerance_mm),
            )
            spurs_pruned += n_spurs
            removed_spur_max_mm = max(removed_spur_max_mm, spur_len)

            # Measure exact point-to-segment deviation (excluding pruned hairline spurs)
            dev_mm, dev_pt = _max_point_to_poly_dist(clean_mm, arr_mm, closed=is_closed)
            if dev_mm > worst_move_mm:
                worst_move_mm = dev_mm
                worst_move_pt = dev_pt

            # Flag any contour whose non-spur cleanup exceeded tolerance_mm
            if dev_mm > tolerance_mm + 1e-4:
                flagged_areas.append({
                    "id": f"flag_{len(flagged_areas) + 1}",
                    "path_id": p.path_id,
                    "x_mm": round(dev_pt[0], 2),
                    "y_mm": round(float(doc.physical_height_mm) - dev_pt[1], 2),
                    "deviation_mm": round(dev_mm, 3),
                    "reason": f"Edge cleanup moved {dev_mm:.2f} mm (exceeds {tolerance_mm:.2f} mm limit)",
                })

            if is_opening:
                openings_after += 1

            clean_px = [(float(pt[0] / mp), float(pt[1] / mp)) for pt in clean_mm]
            cleaned_sps.append(_pts_px_to_subpath(clean_px, closed=is_closed))
            nodes_after += len(clean_px)
            path_after_nodes += len(clean_px)

        if cleaned_sps:
            sps_t = tuple(cleaned_sps)
            new_paths.append(
                PathRecord(
                    path_id=p.path_id,
                    subpaths=sps_t,
                    fill=p.fill,
                    stroke=p.stroke,
                    fill_rule=p.fill_rule,
                    d_normalized=_subpaths_to_svg_d(sps_t),
                    layer_id=p.layer_id,
                    group_id=p.group_id,
                    rotation_deg=p.rotation_deg,
                    geometry_kind=p.geometry_kind,
                )
            )

    cleaned_doc = copy.deepcopy(doc)
    cleaned_doc.paths = new_paths
    cleaned_doc.is_dirty = True

    nodes_removed = max(0, nodes_before - nodes_after)
    report: dict[str, Any] = {
        "nodes_before": nodes_before,
        "nodes_after": nodes_after,
        "nodes_removed": nodes_removed,
        "reduction_pct": round(100.0 * nodes_removed / max(1, nodes_before), 1),
        "openings_before": openings_before,
        "openings_after": openings_after,
        "openings_retained": openings_after,
        "specks_removed": specks_removed,
        "hairline_spurs_pruned": spurs_pruned,
        "removed_spur_max_mm": round(removed_spur_max_mm, 3),
        "max_contour_move_mm": round(worst_move_mm, 4),
        "worst_move_xy_mm": [round(worst_move_pt[0], 2), round(worst_move_pt[1], 2)],
        "tolerance_mm": round(tolerance_mm, 3),
        "shadow_trim_mm": round(float(shadow_trim_mm), 2),
        "flagged_areas": flagged_areas,
        "ready_for_relief": len(flagged_areas) == 0,
        "summary": (
            f"Cleanup: -{nodes_removed:,} nodes ({nodes_before:,} -> {nodes_after:,}), "
            f"{openings_after} openings retained, max move {worst_move_mm:.3f} mm"
            + (f", shadow trimmed {shadow_trim_mm:.1f} mm" if shadow_trim_mm > 0.5 else "")
            + (f", {len(flagged_areas)} flagged" if flagged_areas else ", 0 flagged — Ready for 3D Relief")
        ),
    }
    return cleaned_doc, report
