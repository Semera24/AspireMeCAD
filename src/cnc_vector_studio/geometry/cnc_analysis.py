"""CNC geometry analysis and reversible cleanup operations."""

from __future__ import annotations

import math
from dataclasses import replace

from cnc_vector_studio.domain.models import (
    CncReport,
    PathRecord,
    PathSegment,
    SubpathRecord,
)
from cnc_vector_studio.geometry.path_edit import (
    build_oriented_rectangle_subpath,
    compute_artwork_bounds,
    compute_min_obb,
    fit_circle_subpath,
    fit_rectangle_subpath,
    rebuild_path_record,
    remove_redundant_collinear,
    simplify_subpath,
    subpath_bbox,
    subpath_signed_area,
)


def _path_bbox_px(rec: PathRecord) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for sp in rec.subpaths:
        for seg in sp.segments:
            xs.extend((seg.start[0], seg.end[0]))
            ys.extend((seg.start[1], seg.end[1]))
            if seg.ctrl1 is not None:
                xs.append(seg.ctrl1[0])
                ys.append(seg.ctrl1[1])
            if seg.ctrl2 is not None:
                xs.append(seg.ctrl2[0])
                ys.append(seg.ctrl2[1])
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def analyze_cnc_geometry(
    paths: list[PathRecord],
    mm_per_px: float,
    min_feature_mm: float = 1.0,
    max_nodes_per_path: int = 400,
) -> CncReport:
    """Analyze vector geometry in physical mm units without claiming machinability."""
    tiny_paths = 0
    duplicate_paths = 0
    open_contours = 0
    excessive_node_paths = 0
    seen_d: set[str] = set()

    for rec in paths:
        if rec.d_normalized:
            if rec.d_normalized in seen_d:
                duplicate_paths += 1
            else:
                seen_d.add(rec.d_normalized)

        min_x, min_y, max_x, max_y = _path_bbox_px(rec)
        max_dim_mm = max(max_x - min_x, max_y - min_y) * mm_per_px
        if max_dim_mm < min_feature_mm:
            tiny_paths += 1

        seg_count = 0
        for sp in rec.subpaths:
            seg_count += len(sp.segments)
            if sp.closure == "open":
                open_contours += 1
        if seg_count > max_nodes_per_path:
            excessive_node_paths += 1

    warnings: list[str] = []
    if tiny_paths > 0:
        warnings.append(
            f"{tiny_paths} path(s) have bounding box < {min_feature_mm:.2f} mm."
        )
    if duplicate_paths > 0:
        warnings.append(f"{duplicate_paths} exact duplicate path(s) detected.")
    if open_contours > 0:
        warnings.append(f"{open_contours} open contour(s) detected.")
    if excessive_node_paths > 0:
        warnings.append(
            f"{excessive_node_paths} path(s) exceed {max_nodes_per_path} segments (consider simplifying)."
        )
    if not warnings:
        warnings.append("No basic geometry warnings. Verify toolpaths in Aspire.")

    return CncReport(
        min_feature_mm=min_feature_mm,
        tiny_paths=tiny_paths,
        duplicate_paths=duplicate_paths,
        open_contours=open_contours,
        excessive_node_paths=excessive_node_paths,
        warnings=tuple(warnings),
    )


def remove_duplicate_paths(paths: list[PathRecord]) -> list[PathRecord]:
    """Remove exact duplicate paths based on normalized geometry."""
    seen: set[str] = set()
    out: list[PathRecord] = []
    for rec in paths:
        key = rec.d_normalized
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(rec)
    return out


def remove_tiny_paths(
    paths: list[PathRecord],
    mm_per_px: float,
    min_feature_mm: float,
) -> list[PathRecord]:
    """Remove paths whose bounding box is smaller than `min_feature_mm`."""
    out: list[PathRecord] = []
    for rec in paths:
        min_x, min_y, max_x, max_y = _path_bbox_px(rec)
        if max(max_x - min_x, max_y - min_y) * mm_per_px >= min_feature_mm:
            out.append(rec)
    return out


def close_open_contours(
    paths: list[PathRecord],
    tolerance_px: float = 2.0,
) -> list[PathRecord]:
    """Explicitly close open contours whose endpoints are within `tolerance_px`."""
    out: list[PathRecord] = []
    for rec in paths:
        new_sps: list[SubpathRecord] = []
        changed = False
        for sp in rec.subpaths:
            if sp.closure == "open" and sp.segments:
                start = sp.segments[0].start
                end = sp.segments[-1].end
                if math.hypot(start[0] - end[0], start[1] - end[1]) <= tolerance_px:
                    segs = list(sp.segments)
                    if math.hypot(start[0] - end[0], start[1] - end[1]) > 1e-3:
                        segs.append(PathSegment(kind="line", start=end, end=start))
                    new_sps.append(
                        replace(
                            sp,
                            segments=tuple(segs),
                            closure="explicit_closed",
                            closed_explicitly=True,
                        )
                    )
                    changed = True
                    continue
            new_sps.append(sp)
        out.append(rebuild_path_record(rec, tuple(new_sps)) if changed else rec)
    return out


def simplify_all_paths(
    paths: list[PathRecord],
    tolerance_px: float = 1.0,
) -> list[PathRecord]:
    """Apply RDP simplification across all paths."""
    out: list[PathRecord] = []
    for rec in paths:
        new_sps = tuple(simplify_subpath(sp, tolerance_px) for sp in rec.subpaths)
        out.append(rebuild_path_record(rec, new_sps))
    return out


def _sample_subpath_points(sp: SubpathRecord) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for seg in sp.segments:
        pts.append(seg.start)
        if seg.kind == "quad" and seg.ctrl1 is not None:
            mx = 0.25 * seg.start[0] + 0.5 * seg.ctrl1[0] + 0.25 * seg.end[0]
            my = 0.25 * seg.start[1] + 0.5 * seg.ctrl1[1] + 0.25 * seg.end[1]
            pts.append((mx, my))
        elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
            mx = 0.125 * (seg.start[0] + 3 * seg.ctrl1[0] + 3 * seg.ctrl2[0] + seg.end[0])
            my = 0.125 * (seg.start[1] + 3 * seg.ctrl1[1] + 3 * seg.ctrl2[1] + seg.end[1])
            pts.append((mx, my))
        else:
            pts.append(((seg.start[0] + seg.end[0]) * 0.5, (seg.start[1] + seg.end[1]) * 0.5))
    return pts


def _polygon_area(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def _convex_hull(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    uniq = sorted({(round(x, 2), round(y, 2)) for x, y in pts})
    if len(uniq) <= 3:
        return uniq

    def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in uniq:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(uniq):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _max_area_k_gon(hull: list[tuple[float, float]], k: int) -> list[tuple[float, float]]:
    n = len(hull)
    if n <= k:
        return list(hull)
    if n > 24:
        step = max(1, n // 24)
        hull = [hull[i] for i in range(0, n, step)][:24]
        n = len(hull)
    if k == 3:
        best_a = -1.0
        best_p = hull[:3]
        for i in range(n):
            for j in range(i + 1, n):
                for m in range(j + 1, n):
                    p = [hull[i], hull[j], hull[m]]
                    a = _polygon_area(p)
                    if a > best_a:
                        best_a, best_p = a, p
        return best_p
    best_a = -1.0
    best_p = hull[:4]
    for i in range(n):
        for j in range(i + 1, n):
            for m in range(j + 1, n):
                for q in range(m + 1, n):
                    p = [hull[i], hull[j], hull[m], hull[q]]
                    a = _polygon_area(p)
                    if a > best_a:
                        best_a, best_p = a, p
    return best_p


def _inset_convex_polygon(
    poly: list[tuple[float, float]], offset: float
) -> list[tuple[float, float]]:
    pts = list(poly)
    n = len(pts)
    if n < 3:
        return pts
    signed = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
    if signed < 0:
        pts.reverse()
    lines: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-6:
            return pts
        nx, ny = -dy / length, dx / length
        lines.append(((x1 + nx * offset, y1 + ny * offset), (dx, dy)))
    inset_pts: list[tuple[float, float]] = []
    for i in range(n):
        (px1, py1), (dx1, dy1) = lines[i - 1]
        (px2, py2), (dx2, dy2) = lines[i]
        det = dx1 * dy2 - dy1 * dx2
        if abs(det) < 1e-6:
            inset_pts.append((px2, py2))
        else:
            t = ((px2 - px1) * dy2 - (py2 - py1) * dx2) / det
            inset_pts.append((px1 + t * dx1, py1 + t * dy1))
    return inset_pts


def _poly_to_subpath(pts: list[tuple[float, float]], target_sign: float) -> SubpathRecord:
    segs = tuple(
        PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % len(pts)])
        for i in range(len(pts))
    )
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        from cnc_vector_studio.geometry.path_edit import reverse_subpath

        return reverse_subpath(sp)
    return sp


def _snap_angle_rad(th: float) -> float:
    deg = math.degrees(th) % 90.0
    if deg <= 9.0 or deg >= 81.0:
        return 0.0
    if abs(deg - 45.0) <= 9.0:
        return math.radians(45.0)
    return th


def _project_obb_at_angle(
    pts: list[tuple[float, float]], th: float
) -> tuple[float, float, float, float]:
    c, s = math.cos(th), math.sin(th)
    us = [x * c + y * s for x, y in pts]
    vs = [-x * s + y * c for x, y in pts]
    u0, u1 = min(us), max(us)
    v0, v1 = min(vs), max(vs)
    return ((u0 + u1) * 0.5, (v0 + v1) * 0.5, max(1.0, u1 - u0), max(1.0, v1 - v0))


def _optimize_contour_preserve_shape(
    sp: SubpathRecord,
    tol_px: float = 0.65,
) -> tuple[SubpathRecord, bool]:
    """Remove redundant collinear and seam-midpoint nodes while preserving sharp tips."""
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")
    if is_closed and len(sp.segments) > 3 and all(s.kind == "line" for s in sp.segments):
        pts = [s.start for s in sp.segments]
        orig_n = len(pts)
        changed = True
        while changed and len(pts) > 3:
            changed = False
            n = len(pts)
            for idx in range(n):
                p_prev = pts[(idx - 1) % n]
                p_cur = pts[idx]
                p_next = pts[(idx + 1) % n]
                dx = p_next[0] - p_prev[0]
                dy = p_next[1] - p_prev[1]
                l_sq = dx * dx + dy * dy
                if l_sq <= 1e-9:
                    continue
                t_raw = ((p_cur[0] - p_prev[0]) * dx + (p_cur[1] - p_prev[1]) * dy) / l_sq
                if not (0.05 <= t_raw <= 0.95):
                    continue
                d_perp = math.hypot(
                    p_cur[0] - (p_prev[0] + t_raw * dx),
                    p_cur[1] - (p_prev[1] + t_raw * dy),
                )
                if d_perp <= tol_px:
                    pts.pop(idx)
                    changed = True
                    break
        if len(pts) >= 3 and len(pts) < orig_n:
            segs = tuple(
                PathSegment(kind="line", start=pts[k], end=pts[(k + 1) % len(pts)])
                for k in range(len(pts))
            )
            return (replace(sp, segments=segs), True)
    cleaned = remove_redundant_collinear(sp, eps_px=tol_px)
    if len(cleaned.segments) < len(sp.segments):
        return (cleaned, True)
    return (cleaned, False)


def _loop_perim(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    return sum(
        math.hypot(pts[(k + 1) % n][0] - pts[k][0], pts[(k + 1) % n][1] - pts[k][1])
        for k in range(n)
    )


def _heal_pinches_and_thorns(sp: SubpathRecord) -> list[SubpathRecord]:
    """Close/split tight pinch-neck gaps (<= 6.0 px) and amputate spiky thorns/cracks on hole contours."""
    sp_c, _ = _optimize_contour_preserve_shape(sp, tol_px=0.65)
    if (
        sp_c.closure not in ("explicit_closed", "coincident_closed")
        or not all(s.kind == "line" for s in sp_c.segments)
    ):
        return [sp_c]
    orig_sign = subpath_signed_area(sp_c)
    if orig_sign >= 0:
        return [sp_c]
    queue: list[list[tuple[float, float]]] = [[s.start for s in sp_c.segments]]
    results: list[list[tuple[float, float]]] = []
    while queue:
        pts = queue.pop(0)
        n = len(pts)
        if n < 3:
            continue

        # Priority 1: Tight pinch-neck split (<= 6.0 px) into two separate closed contours
        best_split: tuple[int, int] | None = None
        best_split_d = 6.0
        for i in range(n):
            for j in range(i + 3, n):
                if i == 0 and j >= n - 2:
                    continue
                d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
                if d > best_split_d:
                    continue
                loop1 = pts[i : j + 1]
                loop2 = pts[j:] + pts[: i + 1]
                if len(loop1) < 4 or len(loop2) < 4:
                    continue
                a1 = _polygon_area(loop1)
                a2 = _polygon_area(loop2)
                p1 = _loop_perim(loop1)
                p2 = _loop_perim(loop2)
                if min(a1, a2) >= 75.0 and d < 0.22 * min(p1, p2):
                    best_split_d = d
                    best_split = (i, j)

        if best_split is not None:
            i, j = best_split
            queue.append(pts[i:j])
            queue.append(pts[j:] + pts[:i])
            continue

        # Priority 2: Small thorn / hairpin crack amputation (area < 75 px^2, neck <= 7.5 px)
        best_thorn: tuple[int, int, bool] | None = None
        best_thorn_d = 7.5
        for i in range(n):
            for j in range(i + 2, n):
                if i == 0 and j == n - 1:
                    continue
                d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
                if d <= best_thorn_d:
                    loop1 = pts[i : j + 1]
                    loop2 = pts[j:] + pts[: i + 1]
                    a1 = _polygon_area(loop1) if len(loop1) >= 3 else 0.0
                    a2 = _polygon_area(loop2) if len(loop2) >= 3 else 0.0
                    if min(a1, a2) < 75.0 and max(a1, a2) > min(a1, a2) * 3.0:
                        best_thorn_d = d
                        best_thorn = (i, j, a1 < a2)

        if best_thorn is not None:
            i, j, drop_first = best_thorn
            mid = ((pts[i][0] + pts[j][0]) * 0.5, (pts[i][1] + pts[j][1]) * 0.5)
            if drop_first:
                queue.append(pts[:i] + [mid] + pts[j + 1 :])
            else:
                queue.append([mid] + pts[i + 1 : j])
            continue

        # Priority 3: 1-vertex hairpin fold-back (edge reverses ~180 deg directly onto itself)
        hairpin_idx: int | None = None
        for i in range(n):
            p_prev = pts[(i - 1) % n]
            p_cur = pts[i]
            p_next = pts[(i + 1) % n]
            ux, uy = p_prev[0] - p_cur[0], p_prev[1] - p_cur[1]
            vx, vy = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
            lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
            if min(lu, lv) > 1e-6 and (ux * vx + uy * vy) / (lu * lv) > 0.90 and min(lu, lv) <= 28.0:
                hairpin_idx = i
                break
        if hairpin_idx is not None:
            pts.pop(hairpin_idx)
            queue.append(pts)
            continue

        results.append(pts)
    return [_poly_to_subpath(lp, orig_sign) for lp in results if len(lp) >= 3]


def regularize_cnc_shapes(
    paths: list[PathRecord],
    collinear_eps_px: float = 0.65,
    region_px: tuple[float, float, float, float] | None = None,
    force_shape: str = "auto",
    raw_paths: list[PathRecord] | None = None,
) -> tuple[list[PathRecord], dict[str, object]]:
    """In-place, shape-preserving node & primitive optimization for any vector artwork.

    - Supports 4 geometric families with strict inner/outer contour alignment and uniform wall thickness:
      1) Concentric Circles (large medallion rings, circular ear rings, wheel hubs)
      2) Oriented Rectangles & 45° Diamonds (convex-hull notch healing + angle/size quantization)
      3) Parallel Inner+Outer 3-Corner Triangles
      4) Parallel Inner+Outer 4-Corner Radial Sectors / Trapezoids
    - When `region_px` and `raw_paths` are provided, restores original unedited contours inside
      `region_px` before optimizing so region re-runs always fix previously edited geometry.
    """
    circles_fitted = 0
    rects_fitted = 0
    curves_cleaned = 0
    segs_before = 0
    segs_after = 0
    modified_subpaths: set[tuple[int, int]] = set()

    def _in_region(b: tuple[float, float, float, float]) -> bool:
        if region_px is None:
            return True
        rx0, ry0, rx1, ry1 = region_px
        cx = (b[0] + b[2]) * 0.5
        cy = (b[1] + b[3]) * 0.5
        if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
            return True
        # Also include small/medium shapes touched by the edge of region_px
        if max(b[2] - b[0], b[3] - b[1]) <= 65.0:
            ix0, iy0 = max(rx0 - 6.0, b[0]), max(ry0 - 6.0, b[1])
            ix1, iy1 = min(rx1 + 6.0, b[2]), min(ry1 + 6.0, b[3])
            if ix1 > ix0 and iy1 > iy0:
                return ((ix1 - ix0) * (iy1 - iy0)) >= 0.15 * max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
        return False

    working_paths: list[PathRecord] = []
    for cur_rec in paths:
        # Heal pinch-necks (close open gaps between merged shapes) & amputate spiky thorns
        healed_sps: list[SubpathRecord] = []
        for sp in cur_rec.subpaths:
            if len(sp.segments) >= 3:
                b = subpath_bbox(sp)
                if _in_region(b) and max(b[2] - b[0], b[3] - b[1]) <= 260.0:
                    healed_sps.extend(_heal_pinches_and_thorns(sp))
                else:
                    healed_sps.append(sp)
        working_paths.append(rebuild_path_record(cur_rec, tuple(healed_sps)))

    all_boxes = [_path_bbox_px(r) for r in working_paths if r.subpaths]
    if all_boxes:
        doc_w = max(b[2] for b in all_boxes) - min(b[0] for b in all_boxes)
        doc_h = max(b[3] for b in all_boxes) - min(b[1] for b in all_boxes)
        max_prim_span = max(doc_w, doc_h) * 0.08
    else:
        max_prim_span = 1e9

    out: list[PathRecord] = []
    for p_idx, rec in enumerate(working_paths):
        bboxes = [subpath_bbox(sp) if len(sp.segments) >= 3 else (0.0, 0.0, 0.0, 0.0) for sp in rec.subpaths]
        signs = [subpath_signed_area(sp) if len(sp.segments) >= 3 else 1.0 for sp in rec.subpaths]

        enclosed_holes_map: dict[int, list[int]] = {}
        parent_of_single_hole: dict[int, int] = {}
        for o_idx, ob in enumerate(bboxes):
            if signs[o_idx] <= 0 or max(ob[2] - ob[0], ob[3] - ob[1]) > max_prim_span:
                continue
            inns = [
                i_idx
                for i_idx, (ib, isign) in enumerate(zip(bboxes, signs))
                if i_idx != o_idx
                and isign < 0
                and ib[0] >= ob[0] - 1.5
                and ib[1] >= ob[1] - 1.5
                and ib[2] <= ob[2] + 1.5
                and ib[3] <= ob[3] + 1.5
            ]
            enclosed_holes_map[o_idx] = inns
            if len(inns) == 1:
                parent_of_single_hole[inns[0]] = o_idx

        replaced_sps: dict[int, SubpathRecord] = {}
        drop_slivers: set[int] = set()

        for idx, sp in enumerate(rec.subpaths):
            if idx in replaced_sps or idx in parent_of_single_hole:
                continue
            n_seg = len(sp.segments)
            is_closed = sp.closure in ("explicit_closed", "coincident_closed")
            if not is_closed or n_seg < 4:
                continue
            b = bboxes[idx]
            if not _in_region(b):
                continue
            w, h = b[2] - b[0], b[3] - b[1]
            if w < 2.0 or h < 2.0:
                continue

            pts = _sample_subpath_points(sp)
            raw_area = _polygon_area(pts)
            aspect = w / h
            orig_sign = signs[idx]
            inns = enclosed_holes_map.get(idx, [])

            # Large concentric circular rings (e.g. central medallion rings > max_prim_span)
            if max(w, h) > max_prim_span:
                if force_shape != "rectangle" and 0.88 <= aspect <= 1.14 and n_seg >= 24:
                    cx, cy = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
                    rx, ry = w * 0.5, h * 0.5
                    r_errs = [abs(math.hypot((x - cx) / rx, (y - cy) / ry) - 1.0) for x, y in pts]
                    if (sum(r_errs) / len(r_errs)) <= 0.025 and max(r_errs) <= 0.045:
                        replaced_sps[idx] = fit_circle_subpath(b, target_sign=orig_sign)
                        circles_fitted += 1
                continue

            # Drop unmachinable childless positive dust islands inside holes or ultra-thin hole slivers
            if (orig_sign > 0 and not inns and (max(w, h) <= 10.0 or (min(w, h) <= 4.5 and raw_area < 55.0))) or (
                orig_sign < 0 and min(w, h) <= 2.6 and raw_area < 32.0
            ):
                drop_slivers.add(idx)
                continue

            if force_shape == "circle":
                replaced_sps[idx] = fit_circle_subpath(b, target_sign=orig_sign)
                circles_fitted += 1
                if len(inns) == 1:
                    i_idx = inns[0]
                    ib = bboxes[i_idx]
                    wall = max(2.2, ((w - (ib[2] - ib[0])) + (h - (ib[3] - ib[1]))) * 0.25)
                    replaced_sps[i_idx] = fit_circle_subpath(
                        (b[0] + wall, b[1] + wall, b[2] - wall, b[3] - wall),
                        target_sign=signs[i_idx],
                    )
                    circles_fitted += 1
                continue

            hull = _convex_hull(pts)
            hull_area = _polygon_area(hull)
            th, cu, cv, wu, hv = compute_min_obb(hull)
            hull_fill = hull_area / max(1e-3, wu * hv)
            raw_fill = raw_area / max(1e-3, wu * hv)
            convexity = raw_area / max(1e-3, hull_area)

            # 1. Concentric circular rings & round ear holes
            sp_col, _ = _optimize_contour_preserve_shape(sp, tol_px=0.65)
            cx, cy = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
            rx, ry = w * 0.5, h * 0.5
            r_errs = [abs(math.hypot((x - cx) / rx, (y - cy) / ry) - 1.0) for x, y in pts]
            mean_rerr = sum(r_errs) / len(r_errs)
            is_outer_circle = orig_sign > 0 and mean_rerr <= 0.088 and max(r_errs) <= 0.34
            is_inner_ear_circle = orig_sign < 0 and mean_rerr <= 0.068 and max(r_errs) <= 0.22
            if (
                force_shape != "rectangle"
                and 0.78 <= aspect <= 1.28
                and len(sp_col.segments) >= 6
                and (is_outer_circle or is_inner_ear_circle)
            ):
                replaced_sps[idx] = fit_circle_subpath(b, target_sign=orig_sign)
                circles_fitted += 1
                if len(inns) == 1:
                    i_idx = inns[0]
                    ib = bboxes[i_idx]
                    wall = max(2.2, ((w - (ib[2] - ib[0])) + (h - (ib[3] - ib[1]))) * 0.25)
                    replaced_sps[i_idx] = fit_circle_subpath(
                        (b[0] + wall, b[1] + wall, b[2] - wall, b[3] - wall),
                        target_sign=signs[i_idx],
                    )
                    circles_fitted += 1
                continue

            # 2. Single-hole outer contour (paired outer + inner shape with parallel walls)
            if orig_sign > 0 and len(inns) == 1 and convexity >= 0.80:
                i_idx = inns[0]
                i_pts = _sample_subpath_points(rec.subpaths[i_idx])
                i_hull = _convex_hull(i_pts)
                perim = 2.0 * (wu + hv)
                wall = max(
                    2.2,
                    min(min(wu, hv) * 0.26, (hull_area - _polygon_area(i_hull)) / max(1.0, perim)),
                )

                deg_mod = math.degrees(th) % 90.0
                is_axis_aligned = deg_mod <= 9.0 or deg_mod >= 81.0
                is_45_square = abs(deg_mod - 45.0) <= 9.0 and 0.65 <= (wu / hv) <= 1.55
                min_rect_fill = 0.76 if (is_axis_aligned or is_45_square) else 0.89
                if force_shape == "rectangle" or (
                    hull_fill >= min_rect_fill and raw_fill >= (min_rect_fill - 0.05) and 0.14 <= (wu / hv) <= 7.0
                ):
                    th_s = _snap_angle_rad(th)
                    cu_s, cv_s, wu_s, hv_s = _project_obb_at_angle(hull, th_s)
                    if 0.85 <= (wu_s / hv_s) <= 1.18:
                        side = (wu_s + hv_s) * 0.5
                        wu_s = hv_s = side
                    replaced_sps[idx] = build_oriented_rectangle_subpath(
                        th_s, cu_s, cv_s, wu_s, hv_s, target_sign=orig_sign
                    )
                    replaced_sps[i_idx] = build_oriented_rectangle_subpath(
                        th_s,
                        cu_s,
                        cv_s,
                        max(2.0, wu_s - 2.0 * wall),
                        max(2.0, hv_s - 2.0 * wall),
                        target_sign=signs[i_idx],
                    )
                    rects_fitted += 2
                    continue

                tri = _max_area_k_gon(hull, 3)
                tri_ratio = _polygon_area(tri) / max(1e-3, hull_area)
                if hull_fill < 0.70 and tri_ratio >= 0.71:
                    outer_poly = tri
                else:
                    outer_poly = _max_area_k_gon(hull, 4)
                inner_poly = _inset_convex_polygon(outer_poly, wall)
                if _polygon_area(inner_poly) >= 4.0:
                    replaced_sps[idx] = _poly_to_subpath(outer_poly, orig_sign)
                    replaced_sps[i_idx] = _poly_to_subpath(inner_poly, signs[i_idx])
                    rects_fitted += 2
                    continue

            # 3. Standalone inner hole (only if it does NOT enclose any inner positive island!)
            if orig_sign < 0:
                has_inner_island = any(
                    signs[j] > 0
                    and bboxes[j][0] >= b[0] - 1.5
                    and bboxes[j][1] >= b[1] - 1.5
                    and bboxes[j][2] <= b[2] + 1.5
                    and bboxes[j][3] <= b[3] + 1.5
                    for j in range(len(bboxes))
                    if j != idx
                )
                if has_inner_island:
                    continue
                if max(wu, hv) <= 23.0 and hull_fill >= 0.66:
                    deg = math.degrees(th) % 90.0
                    th_s = math.radians(45.0) if 18.0 <= deg <= 72.0 else 0.0
                    cu_s, cv_s, wu_s, hv_s = _project_obb_at_angle(hull, th_s)
                    if 0.75 <= (wu_s / hv_s) <= 1.33:
                        side = (wu_s + hv_s) * 0.5
                        wu_s = hv_s = side
                    replaced_sps[idx] = build_oriented_rectangle_subpath(
                        th_s, cu_s, cv_s, wu_s, hv_s, target_sign=orig_sign
                    )
                    rects_fitted += 1
                    continue
                elif raw_fill >= 0.76 and hull_fill >= 0.78 and 0.14 <= (wu / hv) <= 7.0:
                    deg_mod = math.degrees(th) % 90.0
                    is_tilted_elongated = (
                        10.0 < deg_mod < 80.0
                        and max(wu, hv) >= 40.0
                        and not (0.65 <= (wu / hv) <= 1.55)
                        and raw_fill < 0.89
                    )
                    if is_tilted_elongated:
                        quad = _max_area_k_gon(hull, 4)
                        replaced_sps[idx] = _poly_to_subpath(quad, orig_sign)
                    else:
                        th_s = _snap_angle_rad(th)
                        cu_s, cv_s, wu_s, hv_s = _project_obb_at_angle(hull, th_s)
                        replaced_sps[idx] = build_oriented_rectangle_subpath(
                            th_s, cu_s, cv_s, wu_s, hv_s, target_sign=orig_sign
                        )
                    rects_fitted += 1
                    continue
                elif (convexity >= 0.85 or max(wu, hv) <= 24.0) and 0.48 <= hull_fill <= 0.74:
                    tri = _max_area_k_gon(hull, 3)
                    if _polygon_area(tri) / max(1e-3, hull_area) >= 0.72:
                        replaced_sps[idx] = _poly_to_subpath(tri, orig_sign)
                        rects_fitted += 1
                        continue

        new_sps: list[SubpathRecord] = []
        for idx, sp in enumerate(rec.subpaths):
            n_seg = len(sp.segments)
            segs_before += n_seg
            if idx in drop_slivers:
                continue
            out_idx = len(new_sps)
            if idx in replaced_sps:
                r_sp = replaced_sps[idx]
                segs_after += len(r_sp.segments)
                modified_subpaths.add((p_idx, out_idx))
                new_sps.append(r_sp)
            elif _in_region(bboxes[idx]):
                cleaned_sp, changed = _optimize_contour_preserve_shape(sp, tol_px=collinear_eps_px)
                if changed or region_px is not None:
                    curves_cleaned += 1
                    modified_subpaths.add((p_idx, out_idx))
                segs_after += len(cleaned_sp.segments)
                new_sps.append(cleaned_sp)
            else:
                segs_after += n_seg
                new_sps.append(sp)

        out.append(rebuild_path_record(rec, tuple(new_sps)))

    summary: dict[str, object] = {
        "circles_fitted": circles_fitted,
        "rects_fitted": rects_fitted,
        "curves_cleaned": curves_cleaned,
        "segments_before": segs_before,
        "segments_after": segs_after,
        "modified_subpaths": modified_subpaths,
    }
    return (out, summary)


def coarsen_rectangular_grids(
    paths: list[PathRecord],
    coarsen: int = 2,
    region_px: tuple[float, float, float, float] | None = None,
) -> tuple[list[PathRecord], dict[str, object]]:
    """Replace dense rectangular grid lattices with fewer, larger cells.

    - Only pairs free-standing outer squares with their enclosed inner hole contours;
      never deletes unpaired border-fused holes (preventing solid black border lumps).
    - Bounds each rebuilt row/column band to the exact span of original cells in that
      band so rebuilt cells never overlap adjacent curved medallions or borders.
    - If `region_px` is set, only operates on grids inside `region_px`.
    """
    factor = max(2, min(4, int(coarsen)))
    grids_rebuilt = 0
    cells_before = 0
    cells_after = 0
    modified_subpaths: set[tuple[int, int]] = set()

    def _cluster_1d_vals(vals: list[float], tol: float) -> list[list[int]]:
        if not vals:
            return []
        indexed = sorted(enumerate(vals), key=lambda x: x[1])
        clusters: list[list[tuple[int, float]]] = [[indexed[0]]]
        for idx, v in indexed[1:]:
            if abs(v - clusters[-1][-1][1]) <= tol:
                clusters[-1].append((idx, v))
            else:
                clusters.append([(idx, v)])
        return [[i for i, _ in cl] for cl in clusters]

    out: list[PathRecord] = []
    for p_idx, rec in enumerate(paths):
        bboxes = [subpath_bbox(sp) if len(sp.segments) >= 3 else (0.0, 0.0, 0.0, 0.0) for sp in rec.subpaths]
        signs = [subpath_signed_area(sp) if len(sp.segments) >= 3 else 1.0 for sp in rec.subpaths]
        if not bboxes:
            out.append(rec)
            continue

        doc_w = max(b[2] for b in bboxes) - min(b[0] for b in bboxes)
        doc_h = max(b[3] for b in bboxes) - min(b[1] for b in bboxes)
        max_cell = max(doc_w, doc_h) * 0.045

        # 1. Identify candidate small rectangular subpaths
        rect_cands: list[int] = []
        for idx, sp in enumerate(rec.subpaths):
            if sp.closure not in ("explicit_closed", "coincident_closed") or len(sp.segments) < 4:
                continue
            x0, y0, x1, y1 = bboxes[idx]
            if region_px is not None:
                rx0, ry0, rx1, ry1 = region_px
                if x0 < rx0 - 5 or y0 < ry0 - 5 or x1 > rx1 + 5 or y1 > ry1 + 5:
                    continue
            w, h = x1 - x0, y1 - y0
            if w < 3.0 or h < 3.0 or max(w, h) > max_cell:
                continue
            if not (0.68 <= (w / h) <= 1.45):
                continue
            pts = _sample_subpath_points(sp)
            area = _polygon_area(pts)
            if 0.78 <= (area / (w * h)) <= 1.06:
                rect_cands.append(idx)

        # Pair each outer cell square with any inner hole subpaths enclosed inside its bbox
        pos_c = [i for i in rect_cands if signs[i] >= 0]
        neg_c = [i for i in rect_cands if signs[i] < 0]
        is_paired = len(pos_c) >= 6 and len(neg_c) >= 6
        cell_children: dict[int, list[int]] = {}

        if is_paired:
            avg_pos = sum((bboxes[i][2] - bboxes[i][0]) for i in pos_c) / len(pos_c)
            avg_neg = sum((bboxes[i][2] - bboxes[i][0]) for i in neg_c) / len(neg_c)
            raw_outers = pos_c if avg_pos >= avg_neg else neg_c
            outer_sign = 1.0 if avg_pos >= avg_neg else -1.0
            stroke_px = max(1.8, abs(avg_pos - avg_neg) * 0.5)

            # Keep only free-standing outer squares that enclose at least one opposite-sign hole
            outer_cands: list[int] = []
            for o in raw_outers:
                ob = bboxes[o]
                inns = [
                    j for j, (ib, jsign) in enumerate(zip(bboxes, signs))
                    if j != o
                    and (jsign * outer_sign) < 0
                    and ib[0] >= ob[0] - 1.5
                    and ib[1] >= ob[1] - 1.5
                    and ib[2] <= ob[2] + 1.5
                    and ib[3] <= ob[3] + 1.5
                ]
                if inns:
                    outer_cands.append(o)
                    cell_children[o] = inns
        else:
            outer_cands = rect_cands
            outer_sign = 1.0 if len(pos_c) >= len(neg_c) else -1.0
            stroke_px = 0.0
            for o in outer_cands:
                cell_children[o] = []

        if len(outer_cands) < 6:
            out.append(rec)
            continue

        sides = sorted(((bboxes[i][2] - bboxes[i][0]) + (bboxes[i][3] - bboxes[i][1])) * 0.5 for i in outer_cands)
        med_side = sides[len(sides) // 2]
        outer_cands = [
            i for i in outer_cands
            if 0.70 * med_side <= ((bboxes[i][2] - bboxes[i][0]) + (bboxes[i][3] - bboxes[i][1])) * 0.5 <= 1.35 * med_side
        ]

        gap_limit = med_side * 0.75
        unvisited = set(outer_cands)
        blocks: list[list[int]] = []
        while unvisited:
            seed = next(iter(unvisited))
            unvisited.remove(seed)
            comp = [seed]
            q = [seed]
            while q:
                cur = q.pop()
                cx0, cy0, cx1, cy1 = bboxes[cur]
                eb = (cx0 - gap_limit, cy0 - gap_limit, cx1 + gap_limit, cy1 + gap_limit)
                hits = [
                    c for c in unvisited
                    if not (bboxes[c][2] < eb[0] or bboxes[c][0] > eb[2] or bboxes[c][3] < eb[1] or bboxes[c][1] > eb[3])
                ]
                for h_i in hits:
                    unvisited.remove(h_i)
                    comp.append(h_i)
                    q.append(h_i)
            if len(comp) >= 6:
                blocks.append(comp)

        drop_indices: set[int] = set()
        rebuilt_sps: list[SubpathRecord] = []
        rebuilt_cell_boxes: list[tuple[float, float, float, float]] = []
        grid_block_boxes: list[tuple[float, float, float, float]] = []

        for block in blocks:
            cxs = [(bboxes[i][0] + bboxes[i][2]) * 0.5 for i in block]
            cys = [(bboxes[i][1] + bboxes[i][3]) * 0.5 for i in block]
            col_groups = _cluster_1d_vals(cxs, tol=med_side * 0.45)
            row_groups = _cluster_1d_vals(cys, tol=med_side * 0.45)
            if min(len(col_groups), len(row_groups)) < 2 or max(len(col_groups), len(row_groups)) < 3:
                continue

            max_col_len = max(len(g) for g in col_groups)
            max_row_len = max(len(g) for g in row_groups)
            valid_col_members = {block[k] for g in col_groups if len(g) >= max(2, max_col_len * 0.45) for k in g}
            valid_row_members = {block[k] for g in row_groups if len(g) >= max(2, max_row_len * 0.45) for k in g}
            core = sorted(valid_col_members & valid_row_members)
            if len(core) < 6:
                continue

            bx0 = min(bboxes[i][0] for i in core)
            by0 = min(bboxes[i][1] for i in core)
            bx1 = max(bboxes[i][2] for i in core)
            by1 = max(bboxes[i][3] for i in core)
            bw, bh = bx1 - bx0, by1 - by0
            grid_block_boxes.append((bx0, by0, bx1, by1))

            for o_idx in core:
                drop_indices.add(o_idx)
                for child_idx in cell_children.get(o_idx, []):
                    drop_indices.add(child_idx)

            old_cols = sum(1 for g in col_groups if len(g) >= max(2, max_col_len * 0.45))
            old_rows = sum(1 for g in row_groups if len(g) >= max(2, max_row_len * 0.45))
            new_cols = max(1, int(round(old_cols / factor)))
            new_rows = max(1, int(round(old_rows / factor)))
            grids_rebuilt += 1
            cells_before += len(core)

            raw_gap = (bw - old_cols * med_side) / max(1, old_cols - 1)
            orig_gap = max(2.2, min(med_side * 0.42, raw_gap))

            if bw >= bh:
                # Horizontal grid: compute each row band's actual [row_x0, row_x1] from core cells in that Y band
                cell_h = (bh - (new_rows - 1) * orig_gap) / new_rows
                for r_i in range(new_rows):
                    cy0 = by0 + r_i * (cell_h + orig_gap)
                    cy1 = cy0 + cell_h
                    band_cells = [
                        i for i in core
                        if (bboxes[i][1] + bboxes[i][3]) * 0.5 >= cy0 - med_side * 0.6
                        and (bboxes[i][1] + bboxes[i][3]) * 0.5 <= cy1 + med_side * 0.6
                    ]
                    if not band_cells:
                        continue
                    rx0 = min(bboxes[i][0] for i in band_cells)
                    rx1 = max(bboxes[i][2] for i in band_cells)
                    rbw = rx1 - rx0
                    cell_w = (rbw - (new_cols - 1) * orig_gap) / new_cols
                    if cell_w <= stroke_px * 2.5:
                        continue
                    for c_i in range(new_cols):
                        cx0 = rx0 + c_i * (cell_w + orig_gap)
                        cx1 = cx0 + cell_w
                        rebuilt_cell_boxes.append((cx0, cy0, cx1, cy1))
                        outer_sp = fit_rectangle_subpath((cx0, cy0, cx1, cy1), target_sign=outer_sign)
                        rebuilt_sps.append(outer_sp)
                        cells_after += 1
                        if is_paired and stroke_px > 0 and min(cell_w, cell_h) > stroke_px * 2.5:
                            inner_sp = fit_rectangle_subpath(
                                (cx0 + stroke_px, cy0 + stroke_px, cx1 - stroke_px, cy1 - stroke_px),
                                target_sign=-outer_sign,
                            )
                            rebuilt_sps.append(inner_sp)
            else:
                # Vertical grid: compute each col band's actual [col_y0, col_y1] from core cells in that X band
                cell_w = (bw - (new_cols - 1) * orig_gap) / new_cols
                for c_i in range(new_cols):
                    cx0 = bx0 + c_i * (cell_w + orig_gap)
                    cx1 = cx0 + cell_w
                    band_cells = [
                        i for i in core
                        if (bboxes[i][0] + bboxes[i][2]) * 0.5 >= cx0 - med_side * 0.6
                        and (bboxes[i][0] + bboxes[i][2]) * 0.5 <= cx1 + med_side * 0.6
                    ]
                    if not band_cells:
                        continue
                    ry0 = min(bboxes[i][1] for i in band_cells)
                    ry1 = max(bboxes[i][3] for i in band_cells)
                    rbh = ry1 - ry0
                    cell_h = (rbh - (new_rows - 1) * orig_gap) / new_rows
                    if cell_h <= stroke_px * 2.5:
                        continue
                    for r_i in range(new_rows):
                        cy0 = ry0 + r_i * (cell_h + orig_gap)
                        cy1 = cy0 + cell_h
                        rebuilt_cell_boxes.append((cx0, cy0, cx1, cy1))
                        outer_sp = fit_rectangle_subpath((cx0, cy0, cx1, cy1), target_sign=outer_sign)
                        rebuilt_sps.append(outer_sp)
                        cells_after += 1
                        if is_paired and stroke_px > 0 and min(cell_w, cell_h) > stroke_px * 2.5:
                            inner_sp = fit_rectangle_subpath(
                                (cx0 + stroke_px, cy0 + stroke_px, cx1 - stroke_px, cy1 - stroke_px),
                                target_sign=-outer_sign,
                            )
                            rebuilt_sps.append(inner_sp)

        # Drop any small contour (or its enclosing small outer cell) that overlaps any rebuilt cell box
        for cand_idx, cb in enumerate(bboxes):
            if cand_idx in drop_indices:
                continue
            cw, ch = cb[2] - cb[0], cb[3] - cb[1]
            if max(cw, ch) > max_cell * 1.35:
                continue
            c_area = max(1.0, cw * ch)
            for rcx0, rcy0, rcx1, rcy1 in rebuilt_cell_boxes:
                ix0, iy0 = max(rcx0, cb[0]), max(rcy0, cb[1])
                ix1, iy1 = min(rcx1, cb[2]), min(rcy1, cb[3])
                if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) >= 0.20 * c_area:
                    drop_indices.add(cand_idx)
                    for child_idx in cell_children.get(cand_idx, []):
                        drop_indices.add(child_idx)
                    break

        # Trim any border-fused peninsula vertices of large cavity contours that poke inside rebuilt grid cells
        new_sps: list[SubpathRecord] = []
        for idx, sp in enumerate(rec.subpaths):
            if idx in drop_indices:
                continue
            cb = bboxes[idx]
            cw, ch = cb[2] - cb[0], cb[3] - cb[1]
            if (
                grid_block_boxes
                and max(cw, ch) > med_side * 2.2
                and sp.closure in ("explicit_closed", "coincident_closed")
                and all(s.kind == "line" for s in sp.segments)
            ):
                orig_sign = signs[idx]
                pts = [s.start for s in sp.segments]
                kept_pts = [
                    (vx, vy)
                    for (vx, vy) in pts
                    if not any(
                        (gbx0 - 1.5) <= vx <= (gbx1 + 1.5) and (gby0 - 1.5) <= vy <= (gby1 + 1.5)
                        for (gbx0, gby0, gbx1, gby1) in grid_block_boxes
                    )
                ]
                if len(kept_pts) >= 4 and len(kept_pts) < len(pts):
                    sp = _poly_to_subpath(kept_pts, orig_sign)
            new_sps.append(sp)
        start_hl = len(new_sps)
        new_sps.extend(rebuilt_sps)
        for h_idx in range(start_hl, len(new_sps)):
            modified_subpaths.add((p_idx, h_idx))
        out.append(rebuild_path_record(rec, tuple(new_sps)))

    return (
        out,
        {
            "grids_rebuilt": grids_rebuilt,
            "cells_before": cells_before,
            "cells_after": cells_after,
            "modified_subpaths": modified_subpaths,
        },
    )

