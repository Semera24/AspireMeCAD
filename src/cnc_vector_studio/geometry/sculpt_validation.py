"""CNC Geometry Hazard Validation for Interactive Sculpt & Bend Operations.

Checks all 6 required CNC geometry hazards after local or global vector deformation:
  1. Self-intersections on any contour.
  2. Internal holes crossing or escaping the outer retained-body boundary.
  3. Collapsed (near-zero area/span) or reversed-winding contours.
  4. Overlapping internal openings (hole-to-hole intersection or containment).
  5. Shallow engraving extending outside retained wood (beyond outer boundary or into holes).
  6. Narrow retained-wood bridges falling below `min_bridge_mm`.

Every detected hazard returns a stable identifier (`path_id`, `subpath_index`, `layer_id`)
and physical `location_mm` `[x_mm, y_mm]` so Browser and Desktop UIs can select, highlight,
and focus the exact problem region on click.
"""

from __future__ import annotations

import math
from typing import Any

from cnc_vector_studio.domain.models import PathRecord, SubpathRecord
from cnc_vector_studio.geometry.path_edit import (
    _sample_subpath_dense_points,
    measure_retained_wood_bridges,
    subpath_bbox,
    subpath_signed_area,
)


def _segments_properly_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[float, float] | None:
    """Return intersection point `(ix, iy)` if closed segments AB and CD cross strictly."""
    if (
        max(a[0], b[0]) < min(c[0], d[0])
        or min(a[0], b[0]) > max(c[0], d[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or min(a[1], b[1]) > max(c[1], d[1])
    ):
        return None

    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denom = rx * sy - ry * sx
    if abs(denom) < 1e-9:
        return None

    qpx, qpy = c[0] - a[0], c[1] - a[1]
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    eps = 1e-4
    if eps < t < (1.0 - eps) and eps < u < (1.0 - eps):
        return (a[0] + t * rx, a[1] + t * ry)
    return None


def _find_polyline_self_intersection(
    pts: list[tuple[float, float]],
    is_closed: bool = True,
) -> tuple[float, float] | None:
    """Return the first proper self-intersection point along `pts`, or None."""
    n = len(pts)
    if n < 4:
        return None
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for i in range(n - 1):
        if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) > 1e-5:
            segs.append((pts[i], pts[i + 1]))
    if is_closed and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-5:
        segs.append((pts[-1], pts[0]))

    m = len(segs)
    for i in range(m):
        a, b = segs[i]
        ax0, ax1 = min(a[0], b[0]), max(a[0], b[0])
        ay0, ay1 = min(a[1], b[1]), max(a[1], b[1])
        for j in range(i + 2, m):
            if is_closed and i == 0 and j == m - 1:
                continue
            c, d = segs[j]
            if ax1 < min(c[0], d[0]) or ax0 > max(c[0], d[0]) or ay1 < min(c[1], d[1]) or ay0 > max(c[1], d[1]):
                continue
            hit = _segments_properly_intersect(a, b, c, d)
            if hit is not None:
                return hit
    return None


def _polylines_cross(
    pts_a: list[tuple[float, float]],
    pts_b: list[tuple[float, float]],
) -> tuple[float, float] | None:
    """Return intersection point if closed polyline A crosses closed polyline B."""
    na, nb = len(pts_a), len(pts_b)
    if na < 3 or nb < 3:
        return None
    for i in range(na):
        a1 = pts_a[i]
        a2 = pts_a[(i + 1) % na]
        ax0, ax1 = min(a1[0], a2[0]), max(a1[0], a2[0])
        ay0, ay1 = min(a1[1], a2[1]), max(a1[1], a2[1])
        for j in range(nb):
            b1 = pts_b[j]
            b2 = pts_b[(j + 1) % nb]
            if ax1 < min(b1[0], b2[0]) or ax0 > max(b1[0], b2[0]) or ay1 < min(b1[1], b2[1]) or ay0 > max(b1[1], b2[1]):
                continue
            hit = _segments_properly_intersect(a1, a2, b1, b2)
            if hit is not None:
                return hit
    return None


def validate_sculpt_cnc_geometry(
    paths: list[PathRecord],
    mm_per_px: float,
    *,
    base_paths: list[PathRecord] | None = None,
    min_bridge_mm: float = 3.0,
    fast_preview: bool = False,
) -> dict[str, Any]:
    """Validate deformed multi-layer CNC geometry and return clickable hazard items."""
    import cv2
    import numpy as np

    m = max(1e-6, mm_per_px)
    hazards: list[dict[str, Any]] = []

    base_area_map: dict[tuple[str, int], float] = {}
    if base_paths:
        for brec in base_paths:
            for b_idx, bsp in enumerate(brec.subpaths):
                base_area_map[(brec.path_id, b_idx)] = subpath_signed_area(bsp)

    outer_sp: SubpathRecord | None = None
    outer_pts: list[tuple[float, float]] = []
    outer_bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    outer_path_id = ""
    holes: list[tuple[str, int, SubpathRecord, list[tuple[float, float]], tuple[float, float, float, float]]] = []
    engrave_contours: list[tuple[str, int, SubpathRecord, list[tuple[float, float]]]] = []

    curve_steps = 4 if fast_preview else 7

    for rec in paths:
        is_cut = rec.layer_id == "layer_cut"
        is_eng = "engrav" in rec.layer_id.lower()
        for sp_idx, sp in enumerate(rec.subpaths):
            if not sp.segments:
                continue
            bbox = subpath_bbox(sp)
            w_mm = (bbox[2] - bbox[0]) * m
            h_mm = (bbox[3] - bbox[1]) * m
            cx_mm = (bbox[0] + bbox[2]) * 0.5 * m
            cy_mm = (bbox[1] + bbox[3]) * 0.5 * m
            signed_a = subpath_signed_area(sp)
            area_mm2 = abs(signed_a) * (m * m)

            # 1. Collapsed or Reversed Contour Check
            prev_signed = base_area_map.get((rec.path_id, sp_idx))
            if prev_signed is not None and abs(prev_signed) > 1e-2 and (prev_signed * signed_a) < 0.0:
                hazards.append({
                    "hazard_type": "collapsed_or_reversed",
                    "severity": "error",
                    "layer_id": rec.layer_id,
                    "path_id": rec.path_id,
                    "subpath_index": sp_idx,
                    "stable_id": f"{rec.path_id}#{sp_idx}",
                    "location_mm": [round(cx_mm, 2), round(cy_mm, 2)],
                    "measured_mm": round(min(w_mm, h_mm), 2),
                    "message": f"Reversed contour winding (inside-out) on {rec.path_id}#{sp_idx}.",
                })
            elif is_cut and (area_mm2 < 0.6 or min(w_mm, h_mm) < 0.45):
                hazards.append({
                    "hazard_type": "collapsed_or_reversed",
                    "severity": "error",
                    "layer_id": rec.layer_id,
                    "path_id": rec.path_id,
                    "subpath_index": sp_idx,
                    "stable_id": f"{rec.path_id}#{sp_idx}",
                    "location_mm": [round(cx_mm, 2), round(cy_mm, 2)],
                    "measured_mm": round(min(w_mm, h_mm), 2),
                    "message": f"Collapsed contour {rec.path_id}#{sp_idx} ({w_mm:.2f} × {h_mm:.2f} mm, {area_mm2:.2f} mm²).",
                })

            pts = _sample_subpath_dense_points(sp, steps_per_curve=curve_steps)
            if len(pts) > 220:
                stride = max(1, len(pts) // 200)
                pts_check = pts[::stride]
            else:
                pts_check = pts

            # 2. Self-Intersection Check
            is_closed = sp.closure in ("explicit_closed", "coincident_closed")
            hit_self = _find_polyline_self_intersection(pts_check, is_closed=is_closed)
            if hit_self is not None:
                hazards.append({
                    "hazard_type": "self_intersection",
                    "severity": "error",
                    "layer_id": rec.layer_id,
                    "path_id": rec.path_id,
                    "subpath_index": sp_idx,
                    "stable_id": f"{rec.path_id}#{sp_idx}",
                    "location_mm": [round(hit_self[0] * m, 2), round(hit_self[1] * m, 2)],
                    "measured_mm": 0.0,
                    "message": f"Self-intersection detected on {rec.path_id}#{sp_idx} at ({hit_self[0]*m:.1f}, {hit_self[1]*m:.1f}) mm.",
                })

            if is_cut:
                if sp_idx == 0 and len(rec.subpaths) > 1 and outer_sp is None:
                    outer_sp = sp
                    outer_pts = pts_check
                    outer_bbox = bbox
                    outer_path_id = rec.path_id
                else:
                    holes.append((rec.path_id, sp_idx, sp, pts_check, bbox))
            elif is_eng:
                engrave_contours.append((rec.path_id, sp_idx, sp, pts_check))

    # 3. Holes Crossing Outer Boundary
    if outer_pts and len(outer_pts) >= 3:
        outer_cv = np.array(outer_pts, dtype=np.float32)
        for pid, sp_idx, _sp, h_pts, h_bbox in holes:
            cross_pt = None
            if (
                h_bbox[0] <= outer_bbox[0] + 1.0
                or h_bbox[1] <= outer_bbox[1] + 1.0
                or h_bbox[2] >= outer_bbox[2] - 1.0
                or h_bbox[3] >= outer_bbox[3] - 1.0
            ):
                cross_pt = _polylines_cross(h_pts, outer_pts)
            if cross_pt is None:
                step_h = max(1, len(h_pts) // 24)
                for hp in h_pts[::step_h]:
                    dist_out = cv2.pointPolygonTest(outer_cv, (float(hp[0]), float(hp[1])), True)
                    if dist_out < 0.0:
                        cross_pt = hp
                        break
                if cross_pt is None:
                    cross_pt = _polylines_cross(h_pts, outer_pts)
            if cross_pt is not None:
                hazards.append({
                    "hazard_type": "hole_crossing_outer",
                    "severity": "error",
                    "layer_id": "layer_cut",
                    "path_id": pid or outer_path_id,
                    "subpath_index": sp_idx,
                    "stable_id": f"{pid}#{sp_idx}",
                    "location_mm": [round(cross_pt[0] * m, 2), round(cross_pt[1] * m, 2)],
                    "measured_mm": 0.0,
                    "message": f"Internal opening {pid}#{sp_idx} crosses or escapes the outer Cross boundary!",
                })

    # 4. Overlapping Openings
    for i in range(len(holes)):
        pid_a, idx_a, _spa, pts_a, ba = holes[i]
        cv_a = None
        for j in range(i + 1, len(holes)):
            pid_b, idx_b, _spb, pts_b, bb = holes[j]
            if ba[2] < bb[0] or ba[0] > bb[2] or ba[3] < bb[1] or ba[1] > bb[3]:
                continue
            hit_ov = _polylines_cross(pts_a, pts_b)
            if hit_ov is None:
                if cv_a is None:
                    cv_a = np.array(pts_a, dtype=np.float32)
                if cv2.pointPolygonTest(cv_a, (float(pts_b[0][0]), float(pts_b[0][1])), False) >= 0:
                    hit_ov = pts_b[0]
                else:
                    cv_b = np.array(pts_b, dtype=np.float32)
                    if cv2.pointPolygonTest(cv_b, (float(pts_a[0][0]), float(pts_a[0][1])), False) >= 0:
                        hit_ov = pts_a[0]
            if hit_ov is not None:
                hazards.append({
                    "hazard_type": "overlapping_openings",
                    "severity": "error",
                    "layer_id": "layer_cut",
                    "path_id": pid_a,
                    "subpath_index": idx_a,
                    "partner_subpath_index": idx_b,
                    "stable_id": f"{pid_a}#{idx_a}",
                    "location_mm": [round(hit_ov[0] * m, 2), round(hit_ov[1] * m, 2)],
                    "measured_mm": 0.0,
                    "message": f"Overlapping openings: #{idx_a} and #{idx_b} intersect at ({hit_ov[0]*m:.1f}, {hit_ov[1]*m:.1f}) mm.",
                })

    # 5. Engraving Extending Beyond Retained Wood (outside outer perimeter OR inside through-cut holes)
    if outer_pts and engrave_contours:
        pad_px = 12.0
        ox0, oy0, ox1, oy1 = outer_bbox
        grid_step_mm = 0.65 if fast_preview else 0.45
        scale_g = m / grid_step_mm
        gw = max(32, int(math.ceil((ox1 - ox0 + pad_px * 2.0) * scale_g)))
        gh = max(32, int(math.ceil((oy1 - oy0 + pad_px * 2.0) * scale_g)))
        wood_mask = np.zeros((gh, gw), dtype=np.uint8)

        def _to_grid(plist: list[tuple[float, float]]) -> np.ndarray:
            return np.array(
                [[int(round((px - ox0 + pad_px) * scale_g)), int(round((py - oy0 + pad_px) * scale_g))] for px, py in plist],
                dtype=np.int32,
            )

        cv2.fillPoly(wood_mask, [_to_grid(outer_pts)], 255)
        for _pid, _hidx, _hsp, h_pts, _hb in holes:
            if len(h_pts) >= 3:
                cv2.fillPoly(wood_mask, [_to_grid(h_pts)], 0)

        # Allow a tiny 0.8 mm boundary tolerance for V-bit bevel lines touching silhouette edges
        tol_cells = max(1, int(round(0.85 / grid_step_mm)))
        k_tol = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (tol_cells * 2 + 1, tol_cells * 2 + 1))
        safe_wood = cv2.dilate(wood_mask, k_tol)

        for epid, esp_idx, _esp, e_pts in engrave_contours:
            step_e = max(1, len(e_pts) // 24)
            escaped_pt: tuple[float, float] | None = None
            for ep in e_pts[::step_e]:
                gx = int(round((ep[0] - ox0 + pad_px) * scale_g))
                gy = int(round((ep[1] - oy0 + pad_px) * scale_g))
                if gx < 0 or gx >= gw or gy < 0 or gy >= gh or safe_wood[gy, gx] == 0:
                    escaped_pt = ep
                    break
            if escaped_pt is not None:
                hazards.append({
                    "hazard_type": "engraving_outside_wood",
                    "severity": "warning",
                    "layer_id": "layer_engrave",
                    "path_id": epid,
                    "subpath_index": esp_idx,
                    "stable_id": f"{epid}#{esp_idx}",
                    "location_mm": [round(escaped_pt[0] * m, 2), round(escaped_pt[1] * m, 2)],
                    "measured_mm": 0.0,
                    "message": f"Engraving {epid}#{esp_idx} extends outside retained wood (into cutout or air) at ({escaped_pt[0]*m:.1f}, {escaped_pt[1]*m:.1f}) mm.",
                })

    # 6. Narrow Bridges Below Threshold (`min_bridge_mm`)
    if not fast_preview or len(holes) <= 45:
        bridges = measure_retained_wood_bridges(
            paths,
            m,
            min_acceptable_bridge_mm=min_bridge_mm,
            emergency_guard_mm=min(2.0, min_bridge_mm * 0.65),
        )
        for br in bridges:
            if br["bridge_width_mm"] < min_bridge_mm:
                btype_lbl = (
                    f"Openings #{br['opening_a_index']}↔#{br['opening_b_index']}"
                    if br["bridge_type"] == "hole_to_hole"
                    else f"Opening #{br['opening_a_index']}↔Outer Edge"
                )
                hazards.append({
                    "hazard_type": "narrow_bridge",
                    "severity": "error" if br["is_emergency_guard_breach"] else "warning",
                    "layer_id": "layer_cut",
                    "path_id": br["path_id"],
                    "subpath_index": br["opening_a_index"],
                    "stable_id": f"{br['path_id']}#{br['opening_a_index']}",
                    "location_mm": br["midpoint_mm"],
                    "measured_mm": br["bridge_width_mm"],
                    "message": f"Narrow wood bridge ({btype_lbl}): {br['bridge_width_mm']:.2f} mm < {min_bridge_mm:.1f} mm threshold.",
                })

    error_count = sum(1 for h in hazards if h["severity"] == "error")
    warning_count = sum(1 for h in hazards if h["severity"] == "warning")
    return {
        "is_valid": error_count == 0,
        "has_warnings": len(hazards) > 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "min_bridge_threshold_mm": min_bridge_mm,
        "hazards": hazards,
    }

