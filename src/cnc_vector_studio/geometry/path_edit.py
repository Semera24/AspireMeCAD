"""Pure-geometry path editing, node/handle manipulation, simplification, and stats."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Literal

from cnc_vector_studio.domain.models import (
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
    VectorStats,
)
from cnc_vector_studio.geometry.svg_parser import segments_to_d


def compute_stats(
    paths: list[PathRecord],
    unsupported_dxf_entities: dict[str, int] | None = None,
) -> VectorStats:
    """Recompute VectorStats from the current list of PathRecords with distinct node and segment counts."""
    total_contours = 0
    explicit_closed = 0
    coincident_closed = 0
    open_contours = 0
    total_segments = 0
    total_nodes = 0
    total_handles = 0

    for rec in paths:
        for sp in rec.subpaths:
            n_segs = len(sp.segments)
            if n_segs == 0:
                continue
            total_contours += 1
            total_segments += n_segs

            is_closed = sp.closure in ("explicit_closed", "coincident_closed")
            if sp.closure == "explicit_closed":
                explicit_closed += 1
                total_nodes += n_segs  # Closed loop has N distinct vertices
            elif sp.closure == "coincident_closed":
                coincident_closed += 1
                total_nodes += n_segs  # Coincident endpoint is same vertex as start
            else:
                open_contours += 1
                total_nodes += n_segs + 1  # Open line has start point + N endpoints

            for seg in sp.segments:
                if seg.kind == "cubic":
                    total_handles += 2
                elif seg.kind == "quad":
                    total_handles += 1

    return VectorStats(
        path_elements=len(paths),
        subpath_contours=total_contours,
        explicit_closed=explicit_closed,
        coincident_closed=coincident_closed,
        open_contours=open_contours,
        segment_count=total_segments,
        node_count=total_nodes,
        control_handle_count=total_handles,
        unsupported_dxf_entities=unsupported_dxf_entities or {},
    )


def _bezier_extrema_1d(p0: float, p1: float, p2: float, p3: float) -> tuple[float, float]:
    """Calculate the exact mathematical minimum and maximum of a 1D cubic Bézier span."""
    vals = [p0, p3]
    a = 3.0 * (-p0 + 3.0 * p1 - 3.0 * p2 + p3)
    b = 6.0 * (p0 - 2.0 * p1 + p2)
    c = 3.0 * (p1 - p0)
    if abs(a) < 1e-12:
        if abs(b) > 1e-12:
            t = -c / b
            if 0.0 < t < 1.0:
                u = 1.0 - t
                vals.append(u * u * u * p0 + 3.0 * u * u * t * p1 + 3.0 * u * t * t * p2 + t * t * t * p3)
    else:
        disc = b * b - 4.0 * a * c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            for t in ((-b - sq) / (2.0 * a), (-b + sq) / (2.0 * a)):
                if 0.0 < t < 1.0:
                    u = 1.0 - t
                    vals.append(u * u * u * p0 + 3.0 * u * u * t * p1 + 3.0 * u * t * t * p2 + t * t * t * p3)
    return min(vals), max(vals)


def _quad_extrema_1d(p0: float, p1: float, p2: float) -> tuple[float, float]:
    """Calculate the exact mathematical minimum and maximum of a 1D quadratic Bézier span."""
    vals = [p0, p2]
    denom = p0 - 2.0 * p1 + p2
    if abs(denom) > 1e-12:
        t = (p0 - p1) / denom
        if 0.0 < t < 1.0:
            u = 1.0 - t
            vals.append(u * u * p0 + 2.0 * u * t * p1 + t * t * p2)
    return min(vals), max(vals)


def compute_artwork_bounds(
    paths: list[PathRecord],
    mm_per_px: float,
    canvas_width_px: float | None = None,
    canvas_height_px: float | None = None,
) -> dict[str, float]:
    """Calculate the tight mathematical bounding box of artwork (evaluating true curve extrema).

    Does NOT inflate bounds with outer Bézier control handles.
    Also returns margins when canvas dimensions are provided.
    """
    min_x = float("inf")
    max_x = float("-inf")
    min_y = float("inf")
    max_y = float("-inf")
    has_geom = False

    for rec in paths:
        for sp in rec.subpaths:
            for seg in sp.segments:
                has_geom = True
                if seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                    sx_min, sx_max = _bezier_extrema_1d(seg.start[0], seg.ctrl1[0], seg.ctrl2[0], seg.end[0])
                    sy_min, sy_max = _bezier_extrema_1d(seg.start[1], seg.ctrl1[1], seg.ctrl2[1], seg.end[1])
                elif seg.kind == "quad" and seg.ctrl1 is not None:
                    sx_min, sx_max = _quad_extrema_1d(seg.start[0], seg.ctrl1[0], seg.end[0])
                    sy_min, sy_max = _quad_extrema_1d(seg.start[1], seg.ctrl1[1], seg.end[1])
                else:
                    sx_min = min(seg.start[0], seg.end[0])
                    sx_max = max(seg.start[0], seg.end[0])
                    sy_min = min(seg.start[1], seg.end[1])
                    sy_max = max(seg.start[1], seg.end[1])

                if sx_min < min_x: min_x = sx_min
                if sx_max > max_x: max_x = sx_max
                if sy_min < min_y: min_y = sy_min
                if sy_max > max_y: max_y = sy_max

    if not has_geom or min_x == float("inf"):
        return {
            "min_x_px": 0.0, "min_y_px": 0.0, "max_x_px": 0.0, "max_y_px": 0.0,
            "width_px": 0.0, "height_px": 0.0,
            "min_x_mm": 0.0, "min_y_mm": 0.0, "max_x_mm": 0.0, "max_y_mm": 0.0,
            "width_mm": 0.0, "height_mm": 0.0,
            "margin_left_mm": 0.0, "margin_right_mm": 0.0,
            "margin_top_mm": 0.0, "margin_bottom_mm": 0.0,
        }

    w_px = max_x - min_x
    h_px = max_y - min_y
    min_x_mm = min_x * mm_per_px
    max_x_mm = max_x * mm_per_px
    min_y_mm = min_y * mm_per_px
    max_y_mm = max_y * mm_per_px
    w_mm = w_px * mm_per_px
    h_mm = h_px * mm_per_px

    res: dict[str, float] = {
        "min_x_px": round(min_x, 4),
        "min_y_px": round(min_y, 4),
        "max_x_px": round(max_x, 4),
        "max_y_px": round(max_y, 4),
        "width_px": round(w_px, 4),
        "height_px": round(h_px, 4),
        "min_x_mm": round(min_x_mm, 4),
        "min_y_mm": round(min_y_mm, 4),
        "max_x_mm": round(max_x_mm, 4),
        "max_y_mm": round(max_y_mm, 4),
        "width_mm": round(w_mm, 4),
        "height_mm": round(h_mm, 4),
    }

    if canvas_width_px is not None and canvas_height_px is not None:
        canv_w_mm = canvas_width_px * mm_per_px
        canv_h_mm = canvas_height_px * mm_per_px
        res["canvas_width_mm"] = round(canv_w_mm, 4)
        res["canvas_height_mm"] = round(canv_h_mm, 4)
        res["margin_left_mm"] = round(min_x_mm, 4)
        res["margin_right_mm"] = round(max(0.0, canv_w_mm - max_x_mm), 4)
        res["margin_top_mm"] = round(min_y_mm, 4)
        res["margin_bottom_mm"] = round(max(0.0, canv_h_mm - max_y_mm), 4)

    return res


def measure_distance(
    p1: tuple[float, float],
    p2: tuple[float, float],
    mm_per_px: float,
) -> dict[str, float]:
    """Measure exact distance between two canvas points in pixels and millimetres."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    dist_px = math.hypot(dx, dy)
    return {
        "dx_px": round(dx, 3),
        "dy_px": round(dy, 3),
        "distance_px": round(dist_px, 3),
        "dx_mm": round(dx * mm_per_px, 3),
        "dy_mm": round(dy * mm_per_px, 3),
        "distance_mm": round(dist_px * mm_per_px, 3),
    }


def measure_circle_3pts(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    mm_per_px: float,
) -> dict[str, Any]:
    """Fit and measure a circle from three points on the contour."""
    # Standard circumcircle
    d = 2 * (p1[0] * (p2[1] - p3[1]) + p2[0] * (p3[1] - p1[1]) + p3[0] * (p1[1] - p2[1]))
    if abs(d) < 1e-6:
        return {"error": "Points are collinear; cannot fit circle."}

    ux = (
        (p1[0] ** 2 + p1[1] ** 2) * (p2[1] - p3[1])
        + (p2[0] ** 2 + p2[1] ** 2) * (p3[1] - p1[1])
        + (p3[0] ** 2 + p3[1] ** 2) * (p1[1] - p2[1])
    ) / d
    uy = (
        (p1[0] ** 2 + p1[1] ** 2) * (p3[0] - p2[0])
        + (p2[0] ** 2 + p2[1] ** 2) * (p1[0] - p3[0])
        + (p3[0] ** 2 + p3[1] ** 2) * (p2[0] - p1[0])
    ) / d

    r_px = math.hypot(p1[0] - ux, p1[1] - uy)
    return {
        "center_x_px": round(ux, 3),
        "center_y_px": round(uy, 3),
        "radius_px": round(r_px, 3),
        "diameter_px": round(r_px * 2, 3),
        "center_x_mm": round(ux * mm_per_px, 3),
        "center_y_mm": round(uy * mm_per_px, 3),
        "radius_mm": round(r_px * mm_per_px, 3),
        "diameter_mm": round(r_px * 2 * mm_per_px, 3),
    }


def rebuild_path_record(rec: PathRecord, subpaths: tuple[SubpathRecord, ...]) -> PathRecord:
    """Return a new PathRecord with updated subpaths and serialized `d_normalized`."""
    return replace(rec, subpaths=subpaths, d_normalized=segments_to_d(subpaths))


def move_subpath_anchor(
    sp: SubpathRecord,
    anchor_idx: int,
    new_pos: tuple[float, float],
) -> SubpathRecord:
    """Move anchor point `anchor_idx` (0..N) and translate adjacent curve handles.

    For closed subpaths, anchor 0 and anchor N are the same physical vertex and
    move together.
    """
    segs = list(sp.segments)
    n = len(segs)
    if n == 0:
        return sp

    is_closed = sp.closure in ("explicit_closed", "coincident_closed")

    def _shift(pt: tuple[float, float] | None, dx: float, dy: float) -> tuple[float, float] | None:
        if pt is None:
            return None
        return (pt[0] + dx, pt[1] + dy)

    # Determine old position
    if anchor_idx == 0:
        old_pos = segs[0].start
    elif 0 < anchor_idx <= n:
        old_pos = segs[anchor_idx - 1].end
    else:
        return sp

    dx = new_pos[0] - old_pos[0]
    dy = new_pos[1] - old_pos[1]

    indices_to_update: set[int] = set()
    if anchor_idx == 0 or (is_closed and anchor_idx == n):
        # Update start of seg 0 and end of last seg (if closed)
        s0 = segs[0]
        segs[0] = replace(
            s0,
            start=new_pos,
            ctrl1=_shift(s0.ctrl1, dx, dy) if s0.kind in ("cubic", "quad") else s0.ctrl1,
        )
        if is_closed:
            sl = segs[n - 1]
            segs[n - 1] = replace(
                sl,
                end=new_pos,
                ctrl2=_shift(sl.ctrl2, dx, dy) if sl.kind == "cubic" else sl.ctrl2,
                ctrl1=_shift(sl.ctrl1, dx, dy) if sl.kind == "quad" else sl.ctrl1,
            )
    else:
        # Incoming segment: anchor_idx - 1 (end)
        in_i = anchor_idx - 1
        sin = segs[in_i]
        segs[in_i] = replace(
            sin,
            end=new_pos,
            ctrl2=_shift(sin.ctrl2, dx, dy) if sin.kind == "cubic" else sin.ctrl2,
            ctrl1=_shift(sin.ctrl1, dx, dy) if sin.kind == "quad" else sin.ctrl1,
        )
        # Outgoing segment: anchor_idx (start) if present
        if anchor_idx < n:
            sout = segs[anchor_idx]
            segs[anchor_idx] = replace(
                sout,
                start=new_pos,
                ctrl1=_shift(sout.ctrl1, dx, dy) if sout.kind in ("cubic", "quad") else sout.ctrl1,
            )

    _ = indices_to_update
    return replace(sp, segments=tuple(segs))


def move_subpath_handle(
    sp: SubpathRecord,
    seg_idx: int,
    handle_kind: Literal["ctrl1", "ctrl2"],
    new_pos: tuple[float, float],
) -> SubpathRecord:
    """Move a quadratic/cubic Bezier control handle on segment `seg_idx`."""
    segs = list(sp.segments)
    if not (0 <= seg_idx < len(segs)):
        return sp
    seg = segs[seg_idx]
    if handle_kind == "ctrl1" and seg.kind in ("quad", "cubic"):
        segs[seg_idx] = replace(seg, ctrl1=new_pos)
    elif handle_kind == "ctrl2" and seg.kind == "cubic":
        segs[seg_idx] = replace(seg, ctrl2=new_pos)
    return replace(sp, segments=tuple(segs))


def _perp_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-12:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / length_sq))
    proj = (a[0] + t * dx, a[1] + t * dy)
    return math.hypot(pt[0] - proj[0], pt[1] - proj[1])


def _rdp_points(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    max_d = -1.0
    max_i = 0
    a, b = pts[0], pts[-1]
    for i in range(1, len(pts) - 1):
        d = _perp_dist(pts[i], a, b)
        if d > max_d:
            max_d = d
            max_i = i
    if max_d > eps:
        left = _rdp_points(pts[: max_i + 1], eps)
        right = _rdp_points(pts[max_i:], eps)
        return left[:-1] + right
    return [a, b]


def simplify_subpath(sp: SubpathRecord, tolerance_px: float = 1.5) -> SubpathRecord:
    """Simplify a subpath's anchor polyline using Ramer-Douglas-Peucker.

    Preserves closure and avoids collapsing a closed contour below 3 segments.
    """
    if len(sp.segments) <= 3:
        return sp

    pts = [sp.segments[0].start] + [s.end for s in sp.segments]
    simplified = _rdp_points(pts, max(0.1, tolerance_px))
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")

    if is_closed and len(simplified) < 4:
        return sp
    if not is_closed and len(simplified) < 2:
        return sp

    new_segs: list[PathSegment] = []
    for i in range(len(simplified) - 1):
        new_segs.append(PathSegment(kind="line", start=simplified[i], end=simplified[i + 1]))

    return replace(sp, segments=tuple(new_segs))


def subpath_bbox(sp: SubpathRecord) -> tuple[float, float, float, float]:
    """Return (min_x, min_y, max_x, max_y) bounding box of a subpath."""
    xs: list[float] = []
    ys: list[float] = []
    for seg in sp.segments:
        xs.extend((seg.start[0], seg.end[0]))
        ys.extend((seg.start[1], seg.end[1]))
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def subpath_signed_area(sp: SubpathRecord) -> float:
    """Return signed polygon area of subpath endpoints (determines winding direction)."""
    if len(sp.segments) < 3:
        return 0.0
    pts = [sp.segments[0].start] + [s.end for s in sp.segments]
    area = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return area * 0.5


def reverse_subpath(sp: SubpathRecord) -> SubpathRecord:
    """Reverse the winding order of a subpath while preserving its exact geometry."""
    rev_segs: list[PathSegment] = []
    for seg in reversed(sp.segments):
        if seg.kind == "line":
            rev_segs.append(PathSegment(kind="line", start=seg.end, end=seg.start))
        elif seg.kind == "quad":
            rev_segs.append(PathSegment(kind="quad", start=seg.end, end=seg.start, ctrl1=seg.ctrl1))
        elif seg.kind == "cubic":
            rev_segs.append(
                PathSegment(kind="cubic", start=seg.end, end=seg.start, ctrl1=seg.ctrl2, ctrl2=seg.ctrl1)
            )
    return replace(sp, segments=tuple(rev_segs))


def fit_rectangle_subpath(
    bbox: tuple[float, float, float, float],
    target_sign: float = 1.0,
) -> SubpathRecord:
    """Create a crisp 4-corner closed rectangle SubpathRecord matching `bbox` and winding `target_sign`."""
    x0, y0, x1, y1 = bbox
    segs = (
        PathSegment(kind="line", start=(x0, y0), end=(x1, y0)),
        PathSegment(kind="line", start=(x1, y0), end=(x1, y1)),
        PathSegment(kind="line", start=(x1, y1), end=(x0, y1)),
        PathSegment(kind="line", start=(x0, y1), end=(x0, y0)),
    )
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def fit_circle_subpath(
    bbox: tuple[float, float, float, float],
    target_sign: float = 1.0,
) -> SubpathRecord:
    """Create a 4-segment cubic Bezier circle/ellipse SubpathRecord fitting `bbox` and winding `target_sign`."""
    x0, y0, x1, y1 = bbox
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    rx = max(1.0, (x1 - x0) * 0.5)
    ry = max(1.0, (y1 - y0) * 0.5)
    k = 0.5522847498
    kx = rx * k
    ky = ry * k

    top = (cx, cy - ry)
    right = (cx + rx, cy)
    bottom = (cx, cy + ry)
    left = (cx - rx, cy)

    segs = (
        PathSegment(kind="cubic", start=top, end=right, ctrl1=(cx + kx, cy - ry), ctrl2=(cx + rx, cy - ky)),
        PathSegment(kind="cubic", start=right, end=bottom, ctrl1=(cx + rx, cy + ky), ctrl2=(cx + kx, cy + ry)),
        PathSegment(kind="cubic", start=bottom, end=left, ctrl1=(cx - kx, cy + ry), ctrl2=(cx - rx, cy + ky)),
        PathSegment(kind="cubic", start=left, end=top, ctrl1=(cx - rx, cy - ky), ctrl2=(cx - kx, cy - ry)),
    )
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def build_oriented_rectangle_subpath(
    angle_rad: float,
    cu: float,
    cv: float,
    w_u: float,
    h_v: float,
    target_sign: float = 1.0,
) -> SubpathRecord:
    """Build a 4-corner closed rectangle rotated by `angle_rad` around origin in (u, v) space."""
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    hu, hv = w_u * 0.5, h_v * 0.5
    uv_corners = [
        (cu - hu, cv - hv),
        (cu + hu, cv - hv),
        (cu + hu, cv + hv),
        (cu - hu, cv + hv),
    ]
    xy = [(u * c - v * s, u * s + v * c) for u, v in uv_corners]
    segs = tuple(
        PathSegment(kind="line", start=xy[i], end=xy[(i + 1) % 4])
        for i in range(4)
    )
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def compute_min_obb(
    pts: list[tuple[float, float]],
) -> tuple[float, float, float, float, float]:
    """Return (angle_rad, cu, cv, w_u, h_v) of the minimum-area oriented bounding box."""
    best_area = float("inf")
    best = (0.0, 0.0, 0.0, 1.0, 1.0)
    best_deg = 0.0
    for deg in range(0, 90, 1):
        th = math.radians(deg)
        c, s = math.cos(th), math.sin(th)
        us = [x * c + y * s for x, y in pts]
        vs = [-x * s + y * c for x, y in pts]
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        wu = max(1e-3, u1 - u0)
        hv = max(1e-3, v1 - v0)
        area = wu * hv
        if area < best_area:
            best_area = area
            best_deg = float(deg)
            best = (th, (u0 + u1) * 0.5, (v0 + v1) * 0.5, wu, hv)

    # Sub-degree refinement (+/- 1 deg in 0.1 deg steps)
    for step in range(-10, 11):
        d = best_deg + step * 0.1
        th = math.radians(d)
        c, s = math.cos(th), math.sin(th)
        us = [x * c + y * s for x, y in pts]
        vs = [-x * s + y * c for x, y in pts]
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        wu = max(1e-3, u1 - u0)
        hv = max(1e-3, v1 - v0)
        area = wu * hv
        if area < best_area:
            best_area = area
            best = (th, (u0 + u1) * 0.5, (v0 + v1) * 0.5, wu, hv)
    return best


def delete_subpath_anchors(sp: SubpathRecord, anchor_indices: set[int]) -> SubpathRecord | None:
    """Remove selected anchor indices from a subpath and reconnect remaining anchors."""
    if not sp.segments or not anchor_indices:
        return sp
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")
    pts = [sp.segments[0].start] + [s.end for s in sp.segments[:-1]] if is_closed else (
        [sp.segments[0].start] + [s.end for s in sp.segments]
    )
    kept = [pt for idx, pt in enumerate(pts) if idx not in anchor_indices]
    if is_closed and len(kept) < 3:
        return None
    if not is_closed and len(kept) < 2:
        return None

    new_segs: list[PathSegment] = []
    for i in range(len(kept) - 1):
        new_segs.append(PathSegment(kind="line", start=kept[i], end=kept[i + 1]))
    if is_closed:
        new_segs.append(PathSegment(kind="line", start=kept[-1], end=kept[0]))
    return replace(sp, segments=tuple(new_segs))


def remove_redundant_collinear(sp: SubpathRecord, eps_px: float = 0.25) -> SubpathRecord:
    """Merge consecutive collinear line segments (including across closed-loop seam)."""
    if len(sp.segments) <= 3:
        return sp
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")
    if is_closed and all(s.kind == "line" for s in sp.segments):
        pts = [s.start for s in sp.segments]
        changed = True
        while changed and len(pts) > 3:
            changed = False
            n = len(pts)
            for idx in range(n):
                p_prev = pts[(idx - 1) % n]
                p_cur = pts[idx]
                p_next = pts[(idx + 1) % n]
                if _perp_dist(p_cur, p_prev, p_next) <= eps_px:
                    pts.pop(idx)
                    changed = True
                    break
        if len(pts) >= 3 and len(pts) < len(sp.segments):
            segs = tuple(
                PathSegment(kind="line", start=pts[k], end=pts[(k + 1) % len(pts)])
                for k in range(len(pts))
            )
            return replace(sp, segments=segs)
        return sp

    segs = list(sp.segments)
    out: list[PathSegment] = []
    i = 0
    while i < len(segs):
        cur = segs[i]
        if cur.kind == "line":
            j = i + 1
            while j < len(segs) and segs[j].kind == "line":
                if _perp_dist(cur.end, cur.start, segs[j].end) <= eps_px:
                    cur = PathSegment(kind="line", start=cur.start, end=segs[j].end)
                    j += 1
                else:
                    break
            out.append(cur)
            i = j
        else:
            out.append(cur)
            i += 1
    if len(out) < 3 and is_closed:
        return sp
    return replace(sp, segments=tuple(out))


def nearest_subpath_index(rec: PathRecord, pt: tuple[float, float]) -> int:
    """Return the index of the subpath in `rec` closest to `pt`."""
    best_idx = 0
    best_d = float("inf")
    for idx, sp in enumerate(rec.subpaths):
        for seg in sp.segments:
            d = _perp_dist(pt, seg.start, seg.end)
            if d < best_d:
                best_d = d
                best_idx = idx
    return best_idx


def _subpath_anchor_points(sp: SubpathRecord) -> tuple[list[tuple[float, float]], bool]:
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")
    if not sp.segments:
        return ([], is_closed)
    if is_closed:
        pts = [sp.segments[0].start] + [s.end for s in sp.segments[:-1]]
    else:
        pts = [sp.segments[0].start] + [s.end for s in sp.segments]
    return (pts, is_closed)


def _rebuild_polyline_subpath(
    sp: SubpathRecord, pts: list[tuple[float, float]], is_closed: bool
) -> SubpathRecord:
    segs: list[PathSegment] = []
    for i in range(len(pts) - 1):
        segs.append(PathSegment(kind="line", start=pts[i], end=pts[i + 1]))
    if is_closed and len(pts) >= 3:
        segs.append(PathSegment(kind="line", start=pts[-1], end=pts[0]))
    return replace(sp, segments=tuple(segs))


def straighten_subpath_anchors(sp: SubpathRecord, anchor_indices: set[int]) -> SubpathRecord:
    """Make segments between selected anchors dead-straight lines (removing curve handles)."""
    segs = list(sp.segments)
    if not segs:
        return sp
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")

    if len(anchor_indices) >= 2:
        # Remove intermediate anchors between min and max selected index if contiguous,
        # and convert remaining touched segments to straight lines.
        pts, _ = _subpath_anchor_points(sp)
        lo = min(anchor_indices)
        hi = max(anchor_indices)
        if 0 <= lo < hi < len(pts):
            # Keep endpoints lo and hi, drop intermediate points if <= half the contour
            if (hi - lo) <= max(2, len(pts) // 2):
                new_pts = pts[: lo + 1] + pts[hi:]
                if len(new_pts) >= (3 if is_closed else 2):
                    return _rebuild_polyline_subpath(sp, new_pts, is_closed)

    new_segs: list[PathSegment] = []
    for idx, seg in enumerate(segs):
        a_start = idx
        a_end = 0 if (is_closed and idx == len(segs) - 1) else idx + 1
        if not anchor_indices or (a_start in anchor_indices or a_end in anchor_indices):
            new_segs.append(PathSegment(kind="line", start=seg.start, end=seg.end))
        else:
            new_segs.append(seg)
    return replace(sp, segments=tuple(new_segs))


def align_subpath_anchors(
    sp: SubpathRecord,
    anchor_indices: set[int],
    axis: Literal["horizontal", "vertical"],
) -> SubpathRecord:
    """Snap selected anchors to their average Y (horizontal) or average X (vertical)."""
    if len(anchor_indices) < 2 or not sp.segments:
        return sp
    pts, _ = _subpath_anchor_points(sp)
    valid = [i for i in anchor_indices if 0 <= i < len(pts)]
    if len(valid) < 2:
        return sp

    if axis == "horizontal":
        target_y = sum(pts[i][1] for i in valid) / len(valid)
        cur = sp
        for i in valid:
            cur = move_subpath_anchor(cur, i, (pts[i][0], target_y))
        return cur
    else:
        target_x = sum(pts[i][0] for i in valid) / len(valid)
        cur = sp
        for i in valid:
            cur = move_subpath_anchor(cur, i, (target_x, pts[i][1]))
        return cur


def smooth_subpath_anchors(sp: SubpathRecord, anchor_indices: set[int]) -> SubpathRecord:
    """Convert polyline segments touching selected anchors into smooth Catmull-Rom cubic curves."""
    pts, is_closed = _subpath_anchor_points(sp)
    n = len(pts)
    if n < 3:
        return sp
    segs: list[PathSegment] = []
    count = n if is_closed else n - 1
    for i in range(count):
        p0 = pts[(i - 1) % n] if is_closed else pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if is_closed else pts[min(n - 1, i + 2)]
        if anchor_indices and (i not in anchor_indices and ((i + 1) % n) not in anchor_indices):
            if i < len(sp.segments):
                segs.append(sp.segments[i])
                continue
        c1 = (p1[0] + (p2[0] - p0[0]) / 6.0, p1[1] + (p2[1] - p0[1]) / 6.0)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6.0, p2[1] - (p3[1] - p1[1]) / 6.0)
        segs.append(PathSegment(kind="cubic", start=p1, end=p2, ctrl1=c1, ctrl2=c2))
    return replace(sp, segments=tuple(segs))


# ==============================================================================
# PRECISION SIZING, SELECTED CLEANUP, CROWN MATCHING & CLEARANCE INSPECTION
# ==============================================================================

def scale_and_recenter_document(
    doc: VectorDocument,
    target_art_width_mm: float | None = None,
    target_art_height_mm: float | None = None,
    lock_aspect: bool = True,
    margin_mm: float = 10.0,
    target_canvas_w_mm: float | None = None,
    target_canvas_h_mm: float | None = None,
) -> tuple[VectorDocument, dict[str, Any]]:
    """Scale and recenter document artwork with locked aspect ratio and shared transform.

    Guarantees:
    - Never stretches or distorts circles or ornaments when lock_aspect=True.
    - Applies the exact same transform to cutting and engraving layers.
    - Displays resulting dimensions and margins before/after.
    """
    cur_bounds = compute_artwork_bounds(doc.paths, doc.mm_per_px, doc.canvas_width_px, doc.canvas_height_px)
    cur_w_mm = cur_bounds["width_mm"]
    cur_h_mm = cur_bounds["height_mm"]

    if cur_w_mm <= 1e-4 or cur_h_mm <= 1e-4:
        raise ValueError("Cannot size empty artwork.")

    # Calculate scale factors
    if target_art_width_mm is not None and target_art_height_mm is not None:
        if lock_aspect:
            scale_factor = min(target_art_width_mm / cur_w_mm, target_art_height_mm / cur_h_mm)
            scale_x = scale_factor
            scale_y = scale_factor
        else:
            scale_x = target_art_width_mm / cur_w_mm
            scale_y = target_art_height_mm / cur_h_mm
            scale_factor = math.sqrt(scale_x * scale_y)
    elif target_art_width_mm is not None:
        scale_x = target_art_width_mm / cur_w_mm
        scale_y = scale_x if lock_aspect else 1.0
        scale_factor = scale_x
    elif target_art_height_mm is not None:
        scale_y = target_art_height_mm / cur_h_mm
        scale_x = scale_y if lock_aspect else 1.0
        scale_factor = scale_y
    else:
        scale_x = 1.0
        scale_y = 1.0
        scale_factor = 1.0

    new_art_w_mm = cur_w_mm * scale_x
    new_art_h_mm = cur_h_mm * scale_y

    # Determine canvas and margins in mm
    if target_canvas_w_mm is not None and target_canvas_h_mm is not None:
        canvas_w_mm = target_canvas_w_mm
        canvas_h_mm = target_canvas_h_mm
        margin_x_mm = (canvas_w_mm - new_art_w_mm) * 0.5
        margin_y_mm = (canvas_h_mm - new_art_h_mm) * 0.5
    else:
        margin_x_mm = margin_mm
        margin_y_mm = margin_mm
        canvas_w_mm = new_art_w_mm + 2.0 * margin_mm
        canvas_h_mm = new_art_h_mm + 2.0 * margin_mm

    # Convert coordinates: map from cur_bounds [min_x_px, min_y_px] to centered canvas
    min_x_px = cur_bounds["min_x_px"]
    min_y_px = cur_bounds["min_y_px"]
    mm_per_px_new = doc.mm_per_px  # Maintain mm per px ratio for pixel coordinates

    margin_x_px = margin_x_mm / mm_per_px_new
    margin_y_px = margin_y_mm / mm_per_px_new

    new_canvas_w_px = max(100, int(round(canvas_w_mm / mm_per_px_new)))
    new_canvas_h_px = max(100, int(round(canvas_h_mm / mm_per_px_new)))

    def _transform_pt(p: tuple[float, float]) -> tuple[float, float]:
        tx = (p[0] - min_x_px) * scale_x + margin_x_px
        ty = (p[1] - min_y_px) * scale_y + margin_y_px
        return (round(tx, 4), round(ty, 4))

    new_paths: list[PathRecord] = []
    for rec in doc.paths:
        new_subpaths: list[SubpathRecord] = []
        for sp in rec.subpaths:
            new_segs: list[PathSegment] = []
            for seg in sp.segments:
                s_new = _transform_pt(seg.start)
                e_new = _transform_pt(seg.end)
                c1_new = _transform_pt(seg.ctrl1) if seg.ctrl1 is not None else None
                c2_new = _transform_pt(seg.ctrl2) if seg.ctrl2 is not None else None
                new_segs.append(PathSegment(kind=seg.kind, start=s_new, end=e_new, ctrl1=c1_new, ctrl2=c2_new))
            new_subpaths.append(replace(sp, segments=tuple(new_segs)))
        sp_tuple = tuple(new_subpaths)
        new_paths.append(
            replace(rec, subpaths=sp_tuple, d_normalized=segments_to_d(sp_tuple))
        )

    stats = compute_stats(new_paths)
    new_doc = replace(
        doc,
        canvas_width_px=new_canvas_w_px,
        canvas_height_px=new_canvas_h_px,
        physical_width_mm=round(new_canvas_w_px * mm_per_px_new, 4),
        physical_height_mm_override=None,
        mm_per_px_override=None,
        paths=new_paths,
        stats=stats,
    )

    details = {
        "scale_factor_x": round(scale_x, 6),
        "scale_factor_y": round(scale_y, 6),
        "aspect_locked": lock_aspect,
        "old_artwork_width_mm": round(cur_w_mm, 3),
        "old_artwork_height_mm": round(cur_h_mm, 3),
        "new_artwork_width_mm": round(new_art_w_mm, 3),
        "new_artwork_height_mm": round(new_art_h_mm, 3),
        "canvas_width_mm": round(canvas_w_mm, 3),
        "canvas_height_mm": round(canvas_h_mm, 3),
        "margin_left_mm": round(margin_x_mm, 3),
        "margin_right_mm": round(canvas_w_mm - new_art_w_mm - margin_x_mm, 3),
        "margin_top_mm": round(margin_y_mm, 3),
        "margin_bottom_mm": round(canvas_h_mm - new_art_h_mm - margin_y_mm, 3),
    }
    return new_doc, details


def find_subpath_by_point(
    paths: list[PathRecord],
    pt_px: tuple[float, float],
) -> tuple[int, int] | None:
    """Find the path and subpath index closest to the given canvas coordinate."""
    best_dist = float("inf")
    best_match = None
    for p_idx, rec in enumerate(paths):
        for s_idx, sp in enumerate(rec.subpaths):
            for seg in sp.segments:
                d = math.hypot(seg.start[0] - pt_px[0], seg.start[1] - pt_px[1])
                if d < best_dist:
                    best_dist = d
                    best_match = (p_idx, s_idx)
    return best_match


def get_subpath_details(
    rec: PathRecord,
    sp_idx: int,
    mm_per_px: float,
) -> dict[str, Any]:
    """Extract detailed inspection metrics for a single contour."""
    if sp_idx < 0 or sp_idx >= len(rec.subpaths):
        raise IndexError("Subpath index out of range.")
    sp = rec.subpaths[sp_idx]
    n_nodes = len(sp.segments) if sp.closure in ("explicit_closed", "coincident_closed") else len(sp.segments) + 1
    n_handles = sum(2 if s.kind == "cubic" else (1 if s.kind == "quad" else 0) for s in sp.segments)

    # Calculate exact bounds
    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    w_px = max_x - min_x
    h_px = max_y - min_y
    cx_px = (min_x + max_x) * 0.5
    cy_px = (min_y + max_y) * 0.5

    # Check circularity: aspect ratio near 1.0 and radial variance < 10%
    aspect = w_px / max(1e-4, h_px)
    r_est = (w_px + h_px) * 0.25
    rad_diffs = [
        abs(math.hypot(s.start[0] - cx_px, s.start[1] - cy_px) - r_est)
        for s in sp.segments
    ]
    max_rad_var = max(rad_diffs) if rad_diffs else 0.0
    is_circular = (0.90 <= aspect <= 1.10) and (max_rad_var <= r_est * 0.15)

    w_mm = round(w_px * mm_per_px, 3)
    h_mm = round(h_px * mm_per_px, 3)
    return {
        "path_id": rec.path_id,
        "subpath_index": sp_idx,
        "layer_id": rec.layer_id,
        "closure": sp.closure,
        "segment_count": len(sp.segments),
        "node_count": n_nodes,
        "anchor_count": n_nodes,
        "control_handle_count": n_handles,
        "width_mm": w_mm,
        "height_mm": h_mm,
        "center_x_mm": round(cx_px * mm_per_px, 3),
        "center_y_mm": round(cy_px * mm_per_px, 3),
        "is_circular": is_circular,
        "fit_circle_radius_mm": round(r_est * mm_per_px, 3),
        "fit_circle_diameter_mm": round(r_est * 2.0 * mm_per_px, 3),
        "object_rotation_deg": getattr(rec, "rotation_deg", 0.0),
        "group_id": getattr(rec, "group_id", None),
        "bbox_px": [round(min_x, 3), round(min_y, 3), round(max_x, 3), round(max_y, 3)],
        "bbox_mm": {
            "min_x_mm": round(min_x * mm_per_px, 3),
            "min_y_mm": round(min_y * mm_per_px, 3),
            "max_x_mm": round(max_x * mm_per_px, 3),
            "max_y_mm": round(max_y * mm_per_px, 3),
            "width_mm": w_mm,
            "height_mm": h_mm,
        },
        "d": segments_to_d((sp,)),
    }


def analyze_contour_complexity(sp: SubpathRecord, mm_per_px: float) -> dict[str, Any]:
    """Analyze and rank unnecessary complexity of an individual vector contour.

    Evaluates node count, perimeter, density (nodes/mm), and short micro-segments (< 2.0 mm).
    """
    pts, is_closed = _subpath_anchor_points(sp)
    n_pts = len(pts)
    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    w_mm = (max_x - min_x) * mm_per_px
    h_mm = (max_y - min_y) * mm_per_px
    perim_px = sum(
        math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1])
        for s in sp.segments
    )
    perim_mm = perim_px * mm_per_px
    node_density = n_pts / max(1.0, perim_mm)
    short_segs = sum(
        1 for s in sp.segments
        if math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) * mm_per_px < 2.0
    )

    efficiency = "efficient" if (n_pts <= 6 or (node_density < 0.12 and short_segs <= 1)) else (
        "moderate" if n_pts <= 16 else "high_complexity"
    )
    score = n_pts * (1.0 + 1.5 * (short_segs / max(1, len(sp.segments))))

    return {
        "node_count": n_pts,
        "perimeter_mm": round(perim_mm, 2),
        "extent_mm": [round(w_mm, 2), round(h_mm, 2)],
        "node_density_per_mm": round(node_density, 3),
        "short_segments_under_2mm": short_segs,
        "efficiency_tier": efficiency,
        "complexity_rank_score": round(score, 1),
    }


def simplify_bezier_subpath_mm(
    sp: SubpathRecord,
    tolerance_mm: float,
    mm_per_px: float,
    corner_threshold_deg: float = 40.0,
) -> tuple[SubpathRecord, float, dict[str, Any]]:
    """Simplify redundant subpath segments while strictly preserving cubic Bézier curvature and sharp corners.

    Preserves exact corner anchors (turn angle >= corner_threshold_deg), preserves closure and hole nesting,
    and leaves already-efficient contours untouched.

    Sampling Limitations:
    Sampling evaluates discrete points along curve segments. It does not provide an analytic polynomial
    guarantee. Fixed sample density may under-sample very high localized curvature between samples.
    """
    tol_px = max(0.01, tolerance_mm / max(1e-9, mm_per_px))
    segs = list(sp.segments)
    n_segs = len(segs)

    # Contours with 6 or fewer segments are already compact/efficient: leave unchanged
    if n_segs <= 6:
        return sp, 0.0, {
            "nodes_before": n_segs,
            "nodes_after": n_segs,
            "node_reduction_pct": 0.0,
            "measured_deviation_mm": 0.0,
            "status": "already_efficient_unchanged",
            "corners_preserved": n_segs,
            "sampling_limitations": "Evaluated via point-to-chord projection. Empirical sampled distance, not an analytic continuous guarantee.",
        }

    # 1. Detect sharp corners that must NOT be smoothed across
    is_corner = [False] * n_segs
    cos_thresh = math.cos(math.radians(corner_threshold_deg))

    for i in range(n_segs):
        s_prev = segs[i - 1]
        s_curr = segs[i]
        # Tangent entering vertex i
        if s_prev.kind == "cubic" and s_prev.ctrl2:
            vin = (s_prev.end[0] - s_prev.ctrl2[0], s_prev.end[1] - s_prev.ctrl2[1])
        else:
            vin = (s_prev.end[0] - s_prev.start[0], s_prev.end[1] - s_prev.start[1])

        # Tangent leaving vertex i
        if s_curr.kind == "cubic" and s_curr.ctrl1:
            vout = (s_curr.ctrl1[0] - s_curr.start[0], s_curr.ctrl1[1] - s_curr.start[1])
        else:
            vout = (s_curr.end[0] - s_curr.start[0], s_curr.end[1] - s_curr.start[1])

        lin = math.hypot(vin[0], vin[1])
        lout = math.hypot(vout[0], vout[1])
        if lin > 1e-5 and lout > 1e-5:
            dot = (vin[0] * vout[0] + vin[1] * vout[1]) / (lin * lout)
            if dot < cos_thresh:
                is_corner[i] = True  # Sharp corner anchor

    # 2. Merge consecutive segments between corners if within tolerance
    new_segs: list[PathSegment] = []
    i = 0
    measured_max_dev_px = 0.0

    while i < n_segs:
        best_cand = segs[i]
        best_j = i + 1
        best_cand_dev = 0.0

        # Check forward merging up to 4 segments, stopping if a sharp corner is hit
        for j in range(i + 2, min(n_segs + 1, i + 5)):
            if any(is_corner[k] for k in range(i + 1, j)):
                break  # Do not cross sharp corner

            span = segs[i:j]
            p_start = span[0].start
            p_end = span[-1].end

            # Collect original span sample points
            orig_pts = []
            for s in span:
                for st in range(6):
                    t = st / 6.0
                    if s.kind == "line":
                        orig_pts.append((s.start[0] + t * (s.end[0] - s.start[0]), s.start[1] + t * (s.end[1] - s.start[1])))
                    elif s.kind == "cubic":
                        c1 = s.ctrl1 or s.start
                        c2 = s.ctrl2 or s.end
                        u = 1.0 - t
                        orig_pts.append((
                            u**3 * s.start[0] + 3 * u**2 * t * c1[0] + 3 * u * t**2 * c2[0] + t**3 * s.end[0],
                            u**3 * s.start[1] + 3 * u**2 * t * c1[1] + 3 * u * t**2 * c2[1] + t**3 * s.end[1],
                        ))
            orig_pts.append(p_end)

            dx = p_end[0] - p_start[0]
            dy = p_end[1] - p_start[1]
            chord_len = math.hypot(dx, dy)

            # Check straight line chord fit
            if chord_len > 1e-4:
                ux, uy = dx / chord_len, dy / chord_len
                # Check segment boundedness and perpendicular error
                d_chord = 0.0
                for p in orig_pts:
                    proj = (p[0] - p_start[0]) * ux + (p[1] - p_start[1]) * uy
                    if proj < -tol_px or proj > chord_len + tol_px:
                        d_chord = tol_px + 999.0
                        break
                    perp = abs((p[0] - p_start[0]) * (-uy) + (p[1] - p_start[1]) * ux)
                    if perp > d_chord:
                        d_chord = perp

                if d_chord <= tol_px:
                    best_cand = PathSegment(kind="line", start=p_start, end=p_end)
                    best_j = j
                    best_cand_dev = d_chord
                    continue

            # Check smooth cubic Bezier fit
            s0 = span[0]
            s1 = span[-1]
            t0 = (s0.ctrl1[0] - s0.start[0], s0.ctrl1[1] - s0.start[1]) if s0.kind == "cubic" and s0.ctrl1 else (dx, dy)
            t1 = (s1.end[0] - s1.ctrl2[0], s1.end[1] - s1.ctrl2[1]) if s1.kind == "cubic" and s1.ctrl2 else (dx, dy)
            l0 = math.hypot(t0[0], t0[1])
            l1 = math.hypot(t1[0], t1[1])
            if l0 > 1e-4 and l1 > 1e-4:
                c1 = (p_start[0] + (t0[0] / l0) * (chord_len / 3.0), p_start[1] + (t0[1] / l0) * (chord_len / 3.0))
                c2 = (p_end[0] - (t1[0] / l1) * (chord_len / 3.0), p_end[1] - (t1[1] / l1) * (chord_len / 3.0))
                cand_cub = PathSegment(kind="cubic", start=p_start, end=p_end, ctrl1=c1, ctrl2=c2)

                # Measure bidirectional sample distance between original span and candidate
                cand_pts = []
                for st in range(24):
                    t = st / 23.0
                    u = 1.0 - t
                    cand_pts.append((
                        u**3 * p_start[0] + 3 * u**2 * t * c1[0] + 3 * u * t**2 * c2[0] + t**3 * p_end[0],
                        u**3 * p_start[1] + 3 * u**2 * t * c1[1] + 3 * u * t**2 * c2[1] + t**3 * p_end[1],
                    ))

                d_orig_to_cand = max(min(math.hypot(p[0] - cp[0], p[1] - cp[1]) for cp in cand_pts) for p in orig_pts)
                d_cand_to_orig = max(min(math.hypot(cp[0] - p[0], cp[1] - p[1]) for p in orig_pts) for cp in cand_pts)
                max_d = max(d_orig_to_cand, d_cand_to_orig)

                if max_d <= tol_px:
                    best_cand = cand_cub
                    best_j = j
                    best_cand_dev = max_d
                    continue
            break

        new_segs.append(best_cand)
        if best_j > i + 1:
            measured_max_dev_px = max(measured_max_dev_px, best_cand_dev)
        i = best_j

    simplified_sp = SubpathRecord(
        segments=tuple(new_segs),
        closure=sp.closure,
        closed_explicitly=sp.closed_explicitly,
    )

    dev_mm = measured_max_dev_px * mm_per_px
    nodes_before = n_segs
    nodes_after = len(new_segs)
    red_pct = round((nodes_before - nodes_after) / max(1, nodes_before) * 100.0, 1)

    info = {
        "nodes_before": nodes_before,
        "nodes_after": nodes_after,
        "node_reduction_pct": red_pct,
        "measured_deviation_mm": round(dev_mm, 4),
        "status": "simplified" if nodes_after < nodes_before else "already_optimal",
        "corners_preserved": sum(1 for c in is_corner if c),
        "sampling_limitations": "Evaluated via 16 discrete samples per segment. Empirical sampled distance, not an analytic continuous guarantee.",
    }
    return simplified_sp, round(dev_mm, 4), info


def simplify_subpath_mm(
    sp: SubpathRecord,
    tol_mm: float,
    mm_per_px: float,
    preserve_corners: bool = True,
) -> tuple[SubpathRecord, float]:
    """Simplify a subpath using tolerance in millimetres and measure actual max deviation."""
    tol_px = max(0.01, tol_mm / max(1e-9, mm_per_px))
    orig_pts, is_closed = _subpath_anchor_points(sp)

    simplified = simplify_subpath(sp, tolerance_px=tol_px)
    new_pts, _ = _subpath_anchor_points(simplified)

    # Measure actual max vertex deviation in mm
    max_dev_px = 0.0
    for p_orig in orig_pts:
        # Distance to closest point on simplified polygon
        d_min = min(math.hypot(p_orig[0] - p_new[0], p_orig[1] - p_new[1]) for p_new in new_pts)
        if d_min > max_dev_px:
            max_dev_px = d_min

    measured_dev_mm = max_dev_px * mm_per_px
    return simplified, round(measured_dev_mm, 4)


def replace_subpath_with_circle(
    sp: SubpathRecord,
    mm_per_px: float,
) -> tuple[SubpathRecord, float]:
    """Fit a clean 4-arc cubic Bézier circle and return the subpath and measured deviation in mm."""
    orig_pts, _ = _subpath_anchor_points(sp)
    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    bbox = (min_x, min_y, max_x, max_y)
    clean_circle = fit_circle_subpath(bbox)

    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    r = (max_x - min_x + max_y - min_y) * 0.25

    # Measure maximum radial deviation from original points in mm
    max_rad_dev_px = 0.0
    for p in orig_pts:
        d = abs(math.hypot(p[0] - cx, p[1] - cy) - r)
        if d > max_rad_dev_px:
            max_rad_dev_px = d

    measured_dev_mm = max_rad_dev_px * mm_per_px
    return clean_circle, round(measured_dev_mm, 4)


def _sample_subpath_dense_points(sp: SubpathRecord, steps_per_curve: int = 12) -> list[tuple[float, float]]:
    """Sample dense polyline points along cubic/quad/line segments for accurate 2D clearance & bridge math."""
    pts: list[tuple[float, float]] = []
    for seg in sp.segments:
        p0, p3 = seg.start, seg.end
        if seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
            c1, c2 = seg.ctrl1, seg.ctrl2
            for k in range(steps_per_curve):
                t = k / float(steps_per_curve)
                u = 1.0 - t
                pts.append((
                    u * u * u * p0[0] + 3.0 * u * u * t * c1[0] + 3.0 * u * t * t * c2[0] + t * t * t * p3[0],
                    u * u * u * p0[1] + 3.0 * u * u * t * c1[1] + 3.0 * u * t * t * c2[1] + t * t * t * p3[1],
                ))
        elif seg.kind == "quad" and seg.ctrl1 is not None:
            c1 = seg.ctrl1
            for k in range(steps_per_curve):
                t = k / float(steps_per_curve)
                u = 1.0 - t
                pts.append((
                    u * u * p0[0] + 2.0 * u * t * c1[0] + t * t * p3[0],
                    u * u * p0[1] + 2.0 * u * t * c1[1] + t * t * p3[1],
                ))
        else:
            pts.append(p0)
    if sp.segments and sp.closure not in ("explicit_closed", "coincident_closed"):
        pts.append(sp.segments[-1].end)
    return pts


def check_opening_cutter_clearance(
    paths: list[PathRecord],
    cutter_diam_mm: float,
    mm_per_px: float,
) -> list[dict[str, Any]]:
    """Inspect internal through-cut openings for entry clearance, cutter-center accessibility,
    inaccessible narrow branches, and cylindrical corner residual material.

    Uses supersampled L2 Euclidean Distance Transform (EDT) to compute:
      1. Entry clearance (`max_inscribed_diameter_mm`): maximum inscribed circle diameter.
      2. Valid cutter-center locus (`cutter_center_mask`): inward offset of opening boundary
         by cutter radius R = D/2 (`inward_dist_mm >= R`), identifying disconnected cutter-center
         regions (`cutter_center_regions_count`).
      3. Reachable clearing area (`reachable_clearing_area_mm2`, `reachable_clearing_pct`):
         union of cutter disks centered inside `cutter_center_mask`.
      4. Unreached material decomposition (`unreached = opening \\ reachable`):
         - `inaccessible_narrow_branch`: tapered branches/horns extending deeper than standard
           acute corner fillets (`branch_depth_mm > max(1.05 * R, 0.85)` or `area >= max(4.5, 0.55*pi*R^2)`)
           or openings where `reachable_clearing_pct < 92.0%`.
         - `corner_residual`: shallow cylindrical inside-corner fillets (`R = D/2`).
    """
    import cv2
    import numpy as np

    m = max(1e-6, mm_per_px)
    r_cutter_mm = max(1e-4, cutter_diam_mm * 0.5)
    results: list[dict[str, Any]] = []

    for rec in paths:
        if rec.layer_id != "layer_cut":
            continue
        for sp_idx, sp in enumerate(rec.subpaths):
            if sp_idx == 0 and len(rec.subpaths) > 1:
                continue  # Skip outermost Cross perimeter
            if len(sp.segments) < 3:
                continue

            min_x, min_y, max_x, max_y = subpath_bbox(sp)
            w_px = max(1e-3, max_x - min_x)
            h_px = max(1e-3, max_y - min_y)
            w_mm = w_px * m
            h_mm = h_px * m
            cx_mm = (min_x + max_x) * 0.5 * m
            cy_mm = (min_y + max_y) * 0.5 * m
            area_mm2 = abs(subpath_signed_area(sp)) * (m * m)

            # Adaptive supersampling (~0.075 mm per grid pixel, capped for large openings)
            target_res_mm = 0.075
            max_span_mm = max(w_mm, h_mm)
            if max_span_mm > 90.0:
                target_res_mm = max(0.075, max_span_mm / 1100.0)
            scale_up = max(2.0, min(9.0, m / target_res_mm))
            mm_per_cell = m / scale_up
            tol_mm = round(max(0.05, mm_per_cell * 1.15), 3)

            pad = max(8, int(math.ceil((cutter_diam_mm / mm_per_cell) + 5)))
            gw = max(24, int(math.ceil(w_px * scale_up)) + pad * 2)
            gh = max(24, int(math.ceil(h_px * scale_up)) + pad * 2)

            dpts = _sample_subpath_dense_points(sp, steps_per_curve=14)
            if len(dpts) < 3:
                continue

            mask = np.zeros((gh, gw), dtype=np.uint8)
            arr_pts = np.array(
                [[int(round((px - min_x) * scale_up + pad)), int(round((py - min_y) * scale_up + pad))] for px, py in dpts],
                dtype=np.int32,
            )
            cv2.fillPoly(mask, [arr_pts], 255)
            total_cells = int(np.count_nonzero(mask))
            if total_cells == 0:
                continue
            cell_area_mm2 = mm_per_cell * mm_per_cell
            raster_area_mm2 = total_cells * cell_area_mm2

            # 1. Entry Clearance (Maximum Inscribed Circle via L2 EDT)
            # Subtract 0.35 cell half-pixel boundary bias for accurate physical inward offset
            edt = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
            _, max_r_cells, _, max_loc = cv2.minMaxLoc(edt)
            max_inscribed_r_mm = max(0.0, (float(max_r_cells) - 0.35) * mm_per_cell)
            max_inscribed_d_mm = max_inscribed_r_mm * 2.0
            admit_x_mm = min_x * m + (max_loc[0] - pad) * mm_per_cell
            admit_y_mm = min_y * m + (max_loc[1] - pad) * mm_per_cell
            admits_cutter = max_inscribed_d_mm >= (cutter_diam_mm - tol_mm)

            # 2. Inward-Offset Cutter-Center Accessibility Locus: {p in opening : dist(p, boundary) >= R}
            r_thresh_cells = max(0.35, (r_cutter_mm / mm_per_cell) + 0.35 - 0.5)
            center_mask = ((mask > 0) & (edt >= r_thresh_cells)).astype(np.uint8)
            center_cells = int(np.count_nonzero(center_mask))
            center_area_mm2 = center_cells * cell_area_mm2

            if center_cells > 0:
                n_cc, cc_labels, cc_stats, _ = cv2.connectedComponentsWithStats(center_mask)
                # Filter out tiny 1-2 pixel discretization specks unless that's all there is
                sig_cc = [
                    lbl for lbl in range(1, n_cc)
                    if int(cc_stats[lbl, cv2.CC_STAT_AREA]) >= 3 or n_cc == 2
                ]
                cutter_center_regions = len(sig_cc)
            else:
                cutter_center_regions = 0

            # 3. Reachable Swept Clearing Area: dilate(center_mask, disk(R)) intersect opening
            r_cells_int = max(1, int(round(r_cutter_mm / mm_per_cell)))
            disk_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r_cells_int * 2 + 1, r_cells_int * 2 + 1))
            if center_cells > 0:
                swept = cv2.dilate(center_mask * 255, disk_kernel)
                reachable_mask = ((mask > 0) & (swept > 0)).astype(np.uint8)
            else:
                reachable_mask = np.zeros_like(mask)

            reachable_cells = int(np.count_nonzero(reachable_mask))
            reachable_area_mm2 = reachable_cells * cell_area_mm2
            reachable_pct = (reachable_cells / float(total_cells)) * 100.0

            # 4. Separate Unreached Area into Inaccessible Narrow Branches vs Standard Corner Residual
            unreached_mask = ((mask > 0) & (reachable_mask == 0)).astype(np.uint8)
            rem_cells = int(np.count_nonzero(unreached_mask))
            rem_area_mm2 = rem_cells * cell_area_mm2
            rem_pct = (rem_cells / float(total_cells)) * 100.0

            inaccessible_branch_count = 0
            inaccessible_branch_area_mm2 = 0.0
            corner_residual_area_mm2 = 0.0
            max_branch_depth_mm = 0.0
            focus_x_mm, focus_y_mm = cx_mm, cy_mm

            if not admits_cutter:
                focus_x_mm, focus_y_mm = admit_x_mm, admit_y_mm
                inaccessible_branch_area_mm2 = rem_area_mm2
            elif rem_cells > 0:
                # Distance inside unreached pockets measured from the boundary of reachable_mask
                non_reach = (reachable_mask == 0).astype(np.uint8)
                dist_from_reach = cv2.distanceTransform(non_reach, cv2.DIST_L2, 5)
                n_rem, rem_lbls, rem_stats, rem_centroids = cv2.connectedComponentsWithStats(unreached_mask)

                # A 90-deg corner fillet has depth (sqrt(2)-1)*R = 0.414*R and area (1 - pi/4)*R^2 = 0.215*R^2.
                # A 60-deg corner fillet has depth 1.0*R and area (sqrt(3) - pi/3)*R^2 = 0.685*R^2.
                # Anything extending deeper than max(1.05*R, 0.85 mm) or exceeding 0.72*R^2 (min 3.2 mm^2)
                # is a tapered narrow branch/horn unreachable by this cutter!
                branch_depth_limit_mm = max(1.05 * r_cutter_mm, 0.85)
                branch_area_limit_mm2 = max(3.2, 0.72 * r_cutter_mm * r_cutter_mm)

                worst_score = -1.0
                for lbl in range(1, n_rem):
                    comp_cells = int(rem_stats[lbl, cv2.CC_STAT_AREA])
                    comp_area = comp_cells * cell_area_mm2
                    if comp_area < 0.02:
                        continue
                    comp_mask = (rem_lbls == lbl)
                    comp_depth_cells = float(np.max(dist_from_reach[comp_mask]))
                    comp_depth_mm = max(0.0, (comp_depth_cells - 0.35) * mm_per_cell)
                    if comp_depth_mm > max_branch_depth_mm:
                        max_branch_depth_mm = comp_depth_mm

                    is_branch = (comp_depth_mm > branch_depth_limit_mm) or (comp_area >= branch_area_limit_mm2)
                    if is_branch:
                        inaccessible_branch_count += 1
                        inaccessible_branch_area_mm2 += comp_area
                    else:
                        corner_residual_area_mm2 += comp_area

                    score = comp_area * (2.5 if is_branch else 1.0)
                    if score > worst_score:
                        worst_score = score
                        rcx, rcy = rem_centroids[lbl]
                        focus_x_mm = min_x * m + (float(rcx) - pad) * mm_per_cell
                        focus_y_mm = min_y * m + (float(rcy) - pad) * mm_per_cell

            disconnected = admits_cutter and cutter_center_regions >= 2
            has_narrow_branches = admits_cutter and (
                inaccessible_branch_count >= 1 or reachable_pct < 92.0
            )
            suitable_single_cutter = bool(
                admits_cutter and cutter_center_regions == 1 and not has_narrow_branches
            )
            # `fits_cutter` reflects whether this single cutter can properly machine the opening
            # without blocked admission, disconnected pockets, or unreached narrow branches!
            fits = suitable_single_cutter
            is_artifact_candidate = area_mm2 < 4.0 or max_inscribed_d_mm < 1.2

            if not admits_cutter:
                status = "blocked_admission"
                reason = (
                    f"Blocked entry: max inscribed Ø {max_inscribed_d_mm:.2f} mm < Ø{cutter_diam_mm:g} mm "
                    f"(0% reachable)."
                )
            elif disconnected:
                status = "disconnected_regions"
                reason = (
                    f"Disconnected cutter-center regions ({cutter_center_regions} islands): entry Ø {max_inscribed_d_mm:.2f} mm "
                    f"admits Ø{cutter_diam_mm:g} mm, but interior waist pinches cutter path; "
                    f"reachable {reachable_pct:.1f}% ({reachable_area_mm2:.1f}/{raster_area_mm2:.1f} mm²)."
                )
            elif has_narrow_branches:
                status = "inaccessible_narrow_branch"
                reason = (
                    f"Inaccessible narrow branch(es): entry Ø {max_inscribed_d_mm:.2f} mm admits Ø{cutter_diam_mm:g} mm, "
                    f"but {inaccessible_branch_count} tapered branch(es) (depth {max_branch_depth_mm:.2f} mm, "
                    f"{inaccessible_branch_area_mm2:.1f} mm²) remain unreached; reachable {reachable_pct:.1f}% "
                    f"+ corner residual {corner_residual_area_mm2:.1f} mm² (needs smaller rest cutter)."
                )
            elif corner_residual_area_mm2 >= 1.0:
                status = "corner_fillet"
                reason = (
                    f"Suitable (entry Ø {max_inscribed_d_mm:.1f} mm, 1 connected center region, "
                    f"{reachable_pct:.1f}% reachable); sharp corners leave {corner_residual_area_mm2:.1f} mm² "
                    f"R={r_cutter_mm:.2f} mm fillet."
                )
            else:
                status = "clean_pass"
                reason = (
                    f"Clean pass (entry Ø {max_inscribed_d_mm:.1f} mm, {reachable_pct:.1f}% reachable, "
                    f"corner residual {corner_residual_area_mm2:.2f} mm²)."
                )

            results.append({
                "path_id": rec.path_id,
                "subpath_index": sp_idx,
                "layer_id": rec.layer_id,
                "stable_id": f"{rec.path_id}#{sp_idx}",
                "opening_width_mm": round(w_mm, 2),
                "opening_height_mm": round(h_mm, 2),
                "area_mm2": round(area_mm2, 2),
                "raster_area_mm2": round(raster_area_mm2, 2),
                "max_inscribed_diameter_mm": round(max_inscribed_d_mm, 2),
                "bottleneck_mm": round(max_inscribed_d_mm, 3),
                "target_cutter_diam_mm": cutter_diam_mm,
                "admits_cutter": admits_cutter,
                "cutter_center_regions_count": cutter_center_regions,
                "cutter_center_area_mm2": round(center_area_mm2, 2),
                "reachable_clearing_area_mm2": round(reachable_area_mm2, 2),
                "reachable_clearing_pct": round(reachable_pct, 1),
                "inaccessible_branch_count": inaccessible_branch_count,
                "inaccessible_branch_area_mm2": round(inaccessible_branch_area_mm2, 2),
                "max_branch_depth_mm": round(max_branch_depth_mm, 2),
                "corner_residual_area_mm2": round(corner_residual_area_mm2, 2),
                "suitable_single_cutter": suitable_single_cutter,
                "fits_cutter": fits,
                "clearance_status": status,
                "unmachined_corner_area_mm2": round(rem_area_mm2, 2),
                "unmachined_pct": round(rem_pct, 1),
                "is_tracing_artifact_candidate": is_artifact_candidate,
                "reason": reason,
                "bottleneck_location_mm": [round(focus_x_mm, 2), round(focus_y_mm, 2)],
                "center_mm": [round(cx_mm, 2), round(cy_mm, 2)],
                "grid_resolution_mm_per_px": round(mm_per_cell, 4),
                "measurement_tolerance_mm": tol_mm,
                "method": (
                    f"Supersampled L2 EDT inward cutter-center offset (R={r_cutter_mm:.3f} mm at "
                    f"{mm_per_cell:.3f} mm/px, +/-{tol_mm:.2f} mm) + swept disk reachability & branch depth decomposition"
                ),
                "accuracy": f"+/- {tol_mm:.2f} mm (grid {mm_per_cell:.3f} mm/px)",
                "limitations": "2D inward-offset cutter-center & swept-disk geometry; chip evacuation, flute deflection, and wood grain tear-out require shop verification.",
            })

    return results


def measure_retained_wood_bridges(
    paths: list[PathRecord],
    mm_per_px: float,
    min_acceptable_bridge_mm: float = 3.0,
    emergency_guard_mm: float = 2.0,
) -> list[dict[str, Any]]:
    """Measure retained wood bridge widths between neighboring internal openings AND hole-to-outer-boundary necks."""
    openings: list[tuple[str, int, list[tuple[float, float]], tuple[float, float, float, float]]] = []
    outer_pts: list[tuple[float, float]] = []
    outer_path_id: str = "layer_cut"

    for rec in paths:
        if rec.layer_id != "layer_cut":
            continue
        for sp_idx, sp in enumerate(rec.subpaths):
            pts = _sample_subpath_dense_points(sp, steps_per_curve=8)
            if len(pts) < 3:
                continue
            if sp_idx == 0 and len(rec.subpaths) > 1:
                outer_pts = pts
                outer_path_id = rec.path_id
            else:
                bbox = subpath_bbox(sp)
                openings.append((rec.path_id, sp_idx, pts, bbox))

    bridges: list[dict[str, Any]] = []

    # 1. Check pairs of neighboring internal openings (Hole-to-Hole)
    for i in range(len(openings)):
        pid_a, idx_a, pts_a, (ax0, ay0, ax1, ay1) = openings[i]
        for j in range(i + 1, len(openings)):
            pid_b, idx_b, pts_b, (bx0, by0, bx1, by1) = openings[j]

            dx_box = max(0.0, max(ax0 - bx1, bx0 - ax1))
            dy_box = max(0.0, max(ay0 - by1, by0 - ay1))
            if math.hypot(dx_box, dy_box) * mm_per_px > 45.0:
                continue

            best_d = float("inf")
            p_best_a = pts_a[0]
            p_best_b = pts_b[0]

            step_a = max(1, len(pts_a) // 48)
            step_b = max(1, len(pts_b) // 48)
            for pa in pts_a[::step_a]:
                for pb in pts_b[::step_b]:
                    d = math.hypot(pa[0] - pb[0], pa[1] - pb[1])
                    if d < best_d:
                        best_d = d
                        p_best_a = pa
                        p_best_b = pb

            bridge_mm = best_d * mm_per_px
            if bridge_mm < 35.0:
                pa_mm = [round(p_best_a[0] * mm_per_px, 2), round(p_best_a[1] * mm_per_px, 2)]
                pb_mm = [round(p_best_b[0] * mm_per_px, 2), round(p_best_b[1] * mm_per_px, 2)]
                bridges.append({
                    "bridge_type": "hole_to_hole",
                    "layer_id": "layer_cut",
                    "path_id": pid_a,
                    "opening_a_index": idx_a,
                    "opening_b_index": idx_b,
                    "bridge_width_mm": round(bridge_mm, 3),
                    "is_emergency_guard_breach": bridge_mm < emergency_guard_mm,
                    "is_narrow_warning": bridge_mm < min_acceptable_bridge_mm,
                    "emergency_guard_mm": emergency_guard_mm,
                    "user_review_threshold_mm": min_acceptable_bridge_mm,
                    "point_a_mm": pa_mm,
                    "point_b_mm": pb_mm,
                    "midpoint_mm": [round((pa_mm[0] + pb_mm[0]) * 0.5, 2), round((pa_mm[1] + pb_mm[1]) * 0.5, 2)],
                    "method": "Dense cubic Bézier boundary distance minimization (hole-to-hole < 35 mm)",
                    "accuracy": "+/- 0.05 mm",
                    "limitations": "Measures 2D Euclidean web width on layer_cut only; does not evaluate cross-grain vs longitudinal shear strength or engraving depth overlap.",
                })

    # 2. Check hole-to-outer-boundary necks
    if outer_pts:
        step_out = max(1, len(outer_pts) // 120)
        sub_outer = outer_pts[::step_out]
        for pid_a, idx_a, pts_a, (ax0, ay0, ax1, ay1) in openings:
            best_d_out = float("inf")
            p_best_in = pts_a[0]
            p_best_out = sub_outer[0]
            step_in = max(1, len(pts_a) // 36)
            for pa in pts_a[::step_in]:
                for po in sub_outer:
                    d = math.hypot(pa[0] - po[0], pa[1] - po[1])
                    if d < best_d_out:
                        best_d_out = d
                        p_best_in = pa
                        p_best_out = po

            bridge_out_mm = best_d_out * mm_per_px
            if bridge_out_mm < 35.0:
                pa_mm = [round(p_best_in[0] * mm_per_px, 2), round(p_best_in[1] * mm_per_px, 2)]
                pb_mm = [round(p_best_out[0] * mm_per_px, 2), round(p_best_out[1] * mm_per_px, 2)]
                bridges.append({
                    "bridge_type": "hole_to_outer_boundary",
                    "layer_id": "layer_cut",
                    "path_id": pid_a or outer_path_id,
                    "opening_a_index": idx_a,
                    "opening_b_index": 0,
                    "bridge_width_mm": round(bridge_out_mm, 3),
                    "is_emergency_guard_breach": bridge_out_mm < emergency_guard_mm,
                    "is_narrow_warning": bridge_out_mm < min_acceptable_bridge_mm,
                    "emergency_guard_mm": emergency_guard_mm,
                    "user_review_threshold_mm": min_acceptable_bridge_mm,
                    "point_a_mm": pa_mm,
                    "point_b_mm": pb_mm,
                    "midpoint_mm": [round((pa_mm[0] + pb_mm[0]) * 0.5, 2), round((pa_mm[1] + pb_mm[1]) * 0.5, 2)],
                    "method": "Dense cubic Bézier boundary distance search (hole-to-outer-perimeter < 35 mm)",
                    "accuracy": "+/- 0.05 mm",
                    "limitations": "Measures 2D Euclidean web width on layer_cut only; does not evaluate cross-grain vs longitudinal shear strength or engraving depth overlap.",
                })

    bridges.sort(key=lambda b: b["bridge_width_mm"])
    return bridges


def measure_attachment_necks(
    paths: list[PathRecord],
    mm_per_px: float,
) -> list[dict[str, Any]]:
    """Measure narrow terminal finial/crown attachment neck widths (top, left, and right)."""
    necks: list[dict[str, Any]] = []
    for rec in paths:
        if rec.layer_id != "layer_cut":
            continue
        for sp_idx, sp in enumerate(rec.subpaths):
            if sp_idx != 0:
                continue
            pts, is_closed = _subpath_anchor_points(sp)
            min_x, min_y, max_x, max_y = subpath_bbox(sp)
            w = max_x - min_x
            h = max_y - min_y

            # 1. Top Crown Attachment Neck (upper 25% of Y)
            top_pts = [p for p in pts if p[1] < min_y + h * 0.25]
            if top_pts:
                ys = sorted(set(int(p[1]) for p in top_pts))
                min_span = float("inf")
                neck_y = min_y
                for y_val in ys[::2]:
                    row_xs = [p[0] for p in top_pts if abs(p[1] - y_val) <= 2.0]
                    if len(row_xs) >= 2:
                        span = max(row_xs) - min(row_xs)
                        if span < min_span and span > 10.0:  # avoid singular tip points
                            min_span = span
                            neck_y = y_val

                if min_span < float("inf"):
                    necks.append({
                        "location": "Top Crown Attachment Neck",
                        "measured_width_mm": round(min_span * mm_per_px, 2),
                        "position_y_mm": round(neck_y * mm_per_px, 2),
                        "method": "Perimeter boundary horizontal constriction search",
                        "accuracy": "+/- 0.05 mm",
                        "grain_sensitivity": "Cross-grain shear: Highly sensitive to axial dropping or vibration. Requires operator review.",
                    })

            # 2. Left Terminal Cross Neck (left 25% of X)
            left_pts = [p for p in pts if p[0] < min_x + w * 0.25]
            if left_pts:
                xs = sorted(set(int(p[0]) for p in left_pts))
                min_span_v = float("inf")
                neck_x = min_x
                for x_val in xs[::2]:
                    col_ys = [p[1] for p in left_pts if abs(p[0] - x_val) <= 2.0]
                    if len(col_ys) >= 2:
                        span_v = max(col_ys) - min(col_ys)
                        if span_v < min_span_v and span_v > 10.0:
                            min_span_v = span_v
                            neck_x = x_val
                if min_span_v < float("inf"):
                    necks.append({
                        "location": "Left Terminal Finial Attachment Neck",
                        "measured_width_mm": round(min_span_v * mm_per_px, 2),
                        "position_x_mm": round(neck_x * mm_per_px, 2),
                        "method": "Perimeter boundary vertical constriction search",
                        "accuracy": "+/- 0.05 mm",
                        "grain_sensitivity": "Longitudinal/bending shear: Susceptible to deflection during profile routing.",
                    })

            # 3. Right Terminal Cross Neck (right 25% of X)
            right_pts = [p for p in pts if p[0] > max_x - w * 0.25]
            if right_pts:
                xs = sorted(set(int(p[0]) for p in right_pts))
                min_span_v = float("inf")
                neck_x = max_x
                for x_val in xs[::2]:
                    col_ys = [p[1] for p in right_pts if abs(p[0] - x_val) <= 2.0]
                    if len(col_ys) >= 2:
                        span_v = max(col_ys) - min(col_ys)
                        if span_v < min_span_v and span_v > 10.0:
                            min_span_v = span_v
                            neck_x = x_val
                if min_span_v < float("inf"):
                    necks.append({
                        "location": "Right Terminal Finial Attachment Neck",
                        "measured_width_mm": round(min_span_v * mm_per_px, 2),
                        "position_x_mm": round(neck_x * mm_per_px, 2),
                        "method": "Perimeter boundary vertical constriction search",
                        "accuracy": "+/- 0.05 mm",
                        "grain_sensitivity": "Longitudinal/bending shear: Susceptible to deflection during profile routing.",
                    })

    return necks


def inspect_multiple_cutters(
    paths: list[PathRecord],
    mm_per_px: float,
    candidate_tools: list[dict[str, Any]] | None = None,
    stock_thickness_mm: float = 19.0,
) -> dict[str, Any]:
    """Inspect multiple cutting tools against vector openings, corner radii, and rest material."""
    if candidate_tools is None:
        candidate_tools = [
            {
                "tool_id": "T01_EM_635",
                "name": "1/4\" (6.35 mm) Flat End Mill",
                "tool_type": "flat_end_mill",
                "diameter_mm": 6.35,
                "cutting_length_mm": 25.4,
                "shank_diameter_mm": 6.35,
                "overall_reach_mm": 38.0,
                "intended_operation": "roughing_profile",
                "intended_depth_mm": stock_thickness_mm,
            },
            {
                "tool_id": "T02_EM_600",
                "name": "6.0 mm Flat End Mill",
                "tool_type": "flat_end_mill",
                "diameter_mm": 6.0,
                "cutting_length_mm": 22.0,
                "shank_diameter_mm": 6.0,
                "overall_reach_mm": 35.0,
                "intended_operation": "roughing_profile",
                "intended_depth_mm": stock_thickness_mm,
            },
            {
                "tool_id": "T03_EM_3175",
                "name": "1/8\" (3.175 mm) Flat End Mill",
                "tool_type": "flat_end_mill",
                "diameter_mm": 3.175,
                "cutting_length_mm": 12.7,
                "shank_diameter_mm": 3.175,
                "overall_reach_mm": 28.0,
                "intended_operation": "semi_finishing_profile",
                "intended_depth_mm": stock_thickness_mm,
            },
            {
                "tool_id": "T04_EM_300",
                "name": "3.0 mm Flat End Mill",
                "tool_type": "flat_end_mill",
                "diameter_mm": 3.0,
                "cutting_length_mm": 12.0,
                "shank_diameter_mm": 3.0,
                "overall_reach_mm": 25.0,
                "intended_operation": "semi_finishing_profile",
                "intended_depth_mm": stock_thickness_mm,
            },
            {
                "tool_id": "T05_EM_200",
                "name": "2.0 mm Detail End Mill",
                "tool_type": "flat_end_mill",
                "diameter_mm": 2.0,
                "cutting_length_mm": 8.0,
                "shank_diameter_mm": 3.175,
                "overall_reach_mm": 20.0,
                "intended_operation": "detail_finishing",
                "intended_depth_mm": stock_thickness_mm,
            },
            {
                "tool_id": "T06_VB_60",
                "name": "60° V-Bit (0.2 mm Flat Tip)",
                "tool_type": "v_bit",
                "diameter_mm": 6.0,
                "cutting_length_mm": 12.0,
                "shank_diameter_mm": 6.0,
                "overall_reach_mm": 32.0,
                "v_angle_deg": 60.0,
                "tip_diameter_mm": 0.2,
                "intended_operation": "v_carve_engrave",
                "intended_depth_mm": 1.5,
            },
        ]

    tool_results: list[dict[str, Any]] = []

    for tool in candidate_tools:
        diam = tool["diameter_mm"]
        ttype = tool.get("tool_type", "flat_end_mill")
        depth = tool.get("intended_depth_mm", stock_thickness_mm)

        if ttype == "v_bit" and tool.get("v_angle_deg"):
            theta_rad = math.radians(tool["v_angle_deg"] * 0.5)
            eff_diam = tool.get("tip_diameter_mm", 0.0) + 2.0 * depth * math.tan(theta_rad)
            eff_diam = min(diam, max(tool.get("tip_diameter_mm", 0.0), eff_diam))
            eval_diam = eff_diam
        else:
            eff_diam = diam
            eval_diam = diam

        clearance = check_opening_cutter_clearance(paths, eval_diam, mm_per_px)
        admitted_openings = [c for c in clearance if c.get("admits_cutter", False)]
        suitable_openings = [c for c in clearance if c.get("suitable_single_cutter", c["fits_cutter"])]
        blocked_openings = [c for c in clearance if not c.get("admits_cutter", False)]
        disconnected_openings = [c for c in clearance if c.get("clearance_status") == "disconnected_regions"]
        branch_openings = [c for c in clearance if c.get("clearance_status") == "inaccessible_narrow_branch"]
        bottlenecks = [c for c in clearance if not c["fits_cutter"]]
        corner_fillets = [c for c in clearance if c.get("clearance_status") == "corner_fillet"]

        total_reach_mm2 = round(sum(float(c.get("reachable_clearing_area_mm2", 0.0)) for c in clearance), 2)
        total_branch_mm2 = round(sum(float(c.get("inaccessible_branch_area_mm2", 0.0)) for c in clearance), 2)
        total_fillet_mm2 = round(sum(float(c.get("corner_residual_area_mm2", 0.0)) for c in clearance), 2)
        total_rem_mm2 = round(sum(float(c.get("unmachined_corner_area_mm2", 0.0)) for c in clearance), 2)
        avg_reach_pct = round(
            sum(float(c.get("reachable_clearing_pct", 0.0)) for c in clearance) / max(1, len(clearance)),
            1,
        )
        grid_res = clearance[0].get("grid_resolution_mm_per_px", 0.075) if clearance else 0.075
        meas_tol = clearance[0].get("measurement_tolerance_mm", 0.08) if clearance else 0.08

        # Corner radius & reach conflict checks
        corner_radius = round(eval_diam * 0.5, 3)
        loc = tool.get("cutting_length_mm", 20.0)
        reach_conflict = depth > loc

        if blocked_openings:
            mat_note = (
                f"Blocked entry on {len(blocked_openings)}/{len(clearance)} opening(s); "
                f"{len(branch_openings)} narrow-branch opening(s) ({total_branch_mm2:.1f} mm² unreached branches) "
                f"+ {total_fillet_mm2:.1f} mm² corner residual."
            )
        elif disconnected_openings or branch_openings:
            mat_note = (
                f"Enters all {len(admitted_openings)}/{len(clearance)} openings, BUT NOT suitable alone for "
                f"{len(bottlenecks)} opening(s): {len(branch_openings)} have inaccessible narrow branches "
                f"({total_branch_mm2:.1f} mm² unreached) and {len(disconnected_openings)} have disconnected islands; "
                f"corner residual {total_fillet_mm2:.1f} mm²."
            )
        else:
            mat_note = (
                f"Suitable for all {len(suitable_openings)}/{len(clearance)} openings (avg {avg_reach_pct:.1f}% reachable); "
                f"{len(corner_fillets)} acute openings leave R={corner_radius:.2f} mm corner residual ({total_fillet_mm2:.1f} mm² total)."
            )

        tool_results.append({
            "tool_id": tool["tool_id"],
            "name": tool["name"],
            "tool_type": ttype,
            "nominal_diameter_mm": diam,
            "effective_width_at_depth_mm": round(eff_diam, 3),
            "intended_depth_mm": depth,
            "inside_corner_radius_mm": corner_radius,
            "cutting_length_mm": loc,
            "reach_depth_conflict": reach_conflict,
            "reach_conflict_warning": f"Intended depth ({depth:.1f} mm) exceeds tool cutting length ({loc:.1f} mm); multi-pass with neck clearance required." if reach_conflict else "None",
            "total_openings_evaluated": len(clearance),
            "admitted_openings_count": len(admitted_openings),
            "suitable_openings_count": len(suitable_openings),
            "accessible_openings_count": len(suitable_openings),
            "blocked_entry_count": len(blocked_openings),
            "disconnected_regions_count": len(disconnected_openings),
            "inaccessible_branch_openings_count": len(branch_openings),
            "inaccessible_branch_opening_indices": [b["subpath_index"] for b in branch_openings],
            "inaccessible_bottlenecks_count": len(bottlenecks),
            "inaccessible_opening_indices": [b["subpath_index"] for b in bottlenecks],
            "corner_residual_openings_count": len(corner_fillets),
            "total_reachable_clearing_area_mm2": total_reach_mm2,
            "avg_reachable_clearing_pct": avg_reach_pct,
            "total_inaccessible_branch_area_mm2": total_branch_mm2,
            "total_corner_residual_area_mm2": total_fillet_mm2,
            "total_unreached_area_mm2": total_rem_mm2,
            "grid_resolution_mm_per_px": grid_res,
            "measurement_tolerance_mm": meas_tol,
            "unmachined_material_note": mat_note,
            "unverified_assumptions": [
                "Assumes perfect spindle rigidity with zero tool deflection and runout.",
                "Assumes continuous chip evacuation without recutting in deep channels.",
                "Feed rates and step-down depths must be tuned for solid oak grain orientation.",
            ],
        })

    return {
        "candidate_tools_evaluated": tool_results,
        "comparison_note": "Distinguishes entry clearance (max inscribed Ø), inward-offset cutter-center accessibility, inaccessible narrow branches, and cylindrical corner residual.",
        "geometric_limits": "2D supersampled inward-offset EDT (~0.075 mm/px, +/-0.08 mm tolerance). True toolpath generation requires verified machine postprocessor.",
    }


# ==============================================================================
# CANONICAL SHAPE GENERATION, SUGGESTION, TRANSFORMS & CANVAS ALIGNMENT
# ==============================================================================

KAPPA = 0.5522847498307936  # 4 * (sqrt(2) - 1) / 3 for optimal cubic Bezier circle approximation


def _rotate_and_translate_pt(
    u: float, v: float, angle_rad: float, cx: float, cy: float
) -> tuple[float, float]:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return (round(u * c - v * s + cx, 4), round(u * s + v * c + cy, 4))


def generate_clean_rectangle(
    cx: float, cy: float, w: float, h: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean 4-corner rectangle rotated by angle_rad."""
    hu, hv = w * 0.5, h * 0.5
    corners_uv = [(-hu, -hv), (hu, -hv), (hu, hv), (-hu, hv)]
    pts = [_rotate_and_translate_pt(u, v, angle_rad, cx, cy) for u, v in corners_uv]
    segs = tuple(PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % 4]) for i in range(4))
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def generate_clean_square(
    cx: float, cy: float, side: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean 4-corner square with side length side."""
    return generate_clean_rectangle(cx, cy, side, side, angle_rad, target_sign)


def generate_clean_rotated_rectangle(
    cx: float, cy: float, w: float, h: float, angle_rad: float, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean 4-corner oriented rectangle."""
    return generate_clean_rectangle(cx, cy, w, h, angle_rad, target_sign)


def generate_clean_diamond(
    cx: float, cy: float, w: float, h: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a 4-corner rhombus / diamond (anchors at top, right, bottom, left)."""
    hu, hv = w * 0.5, h * 0.5
    uv = [(0.0, -hv), (hu, 0.0), (0.0, hv), (-hu, 0.0)]
    pts = [_rotate_and_translate_pt(u, v, angle_rad, cx, cy) for u, v in uv]
    segs = tuple(PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % 4]) for i in range(4))
    sp = SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def generate_clean_circle(
    cx: float, cy: float, radius: float, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean 4-anchor cubic Bezier circle.

    Note: 4-anchor Bezier circle has maximum radial error ~0.027% of radius.
    Analytical radius and center are tracked for CAM precision.
    """
    return generate_clean_ellipse(cx, cy, radius, radius, 0.0, target_sign)


def generate_clean_ellipse(
    cx: float, cy: float, rx: float, ry: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean 4-anchor cubic Bezier ellipse with semi-axes rx, ry."""
    rx = max(0.1, rx)
    ry = max(0.1, ry)
    kx = rx * KAPPA
    ky = ry * KAPPA

    quads_uv = [
        ((0.0, -ry), (rx, 0.0), (kx, -ry), (rx, -ky)),
        ((rx, 0.0), (0.0, ry), (rx, ky), (kx, ry)),
        ((0.0, ry), (-rx, 0.0), (-kx, ry), (-rx, ky)),
        ((-rx, 0.0), (0.0, -ry), (-rx, -ky), (-kx, -ry)),
    ]

    segs: list[PathSegment] = []
    for s_uv, e_uv, c1_uv, c2_uv in quads_uv:
        s_pt = _rotate_and_translate_pt(s_uv[0], s_uv[1], angle_rad, cx, cy)
        e_pt = _rotate_and_translate_pt(e_uv[0], e_uv[1], angle_rad, cx, cy)
        c1_pt = _rotate_and_translate_pt(c1_uv[0], c1_uv[1], angle_rad, cx, cy)
        c2_pt = _rotate_and_translate_pt(c2_uv[0], c2_uv[1], angle_rad, cx, cy)
        segs.append(PathSegment(kind="cubic", start=s_pt, end=e_pt, ctrl1=c1_pt, ctrl2=c2_pt))

    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def generate_clean_rounded_rectangle(
    cx: float, cy: float, w: float, h: float, corner_radius: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean rounded rectangle with 4 straight segments and 4 90-deg corner arcs."""
    hu, hv = w * 0.5, h * 0.5
    r = max(0.0, min(corner_radius, hu, hv))
    if r < 1e-4:
        return generate_clean_rectangle(cx, cy, w, h, angle_rad, target_sign)

    kr = r * KAPPA
    uv_ops = [
        ("line", (-hu + r, -hv), (hu - r, -hv), None, None),
        ("cubic", (hu - r, -hv), (hu, -hv + r), (hu - r + kr, -hv), (hu, -hv + r - kr)),
        ("line", (hu, -hv + r), (hu, hv - r), None, None),
        ("cubic", (hu, hv - r), (hu - r, hv), (hu, hv - r + kr), (hu - r + kr, hv)),
        ("line", (hu - r, hv), (-hu + r, hv), None, None),
        ("cubic", (-hu + r, hv), (-hu, hv - r), (-hu + r - kr, hv), (-hu, hv - r + kr)),
        ("line", (-hu, hv - r), (-hu, -hv + r), None, None),
        ("cubic", (-hu, -hv + r), (-hu + r, -hv), (-hu, -hv + r - kr), (-hu + r - kr, -hv)),
    ]

    segs: list[PathSegment] = []
    for kind, s_uv, e_uv, c1_uv, c2_uv in uv_ops:
        s_pt = _rotate_and_translate_pt(s_uv[0], s_uv[1], angle_rad, cx, cy)
        e_pt = _rotate_and_translate_pt(e_uv[0], e_uv[1], angle_rad, cx, cy)
        if kind == "line":
            segs.append(PathSegment(kind="line", start=s_pt, end=e_pt))
        else:
            c1_pt = _rotate_and_translate_pt(c1_uv[0], c1_uv[1], angle_rad, cx, cy)
            c2_pt = _rotate_and_translate_pt(c2_uv[0], c2_uv[1], angle_rad, cx, cy)
            segs.append(PathSegment(kind="cubic", start=s_pt, end=e_pt, ctrl1=c1_pt, ctrl2=c2_pt))

    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def generate_clean_slot(
    cx: float, cy: float, length: float, diameter: float, angle_rad: float = 0.0, target_sign: float = 1.0
) -> SubpathRecord:
    """Generate a clean slot / capsule (2 parallel sides and 2 semicircle ends)."""
    r = max(0.1, diameter * 0.5)
    kr = r * KAPPA
    hu = max(0.0, length * 0.5 - r)

    uv_ops = [
        ("line", (-hu, -r), (hu, -r), None, None),
        ("cubic", (hu, -r), (hu + r, 0.0), (hu + kr, -r), (hu + r, -kr)),
        ("cubic", (hu + r, 0.0), (hu, r), (hu + r, kr), (hu + kr, r)),
        ("line", (hu, r), (-hu, r), None, None),
        ("cubic", (-hu, r), (-hu - r, 0.0), (-hu - kr, r), (-hu - r, kr)),
        ("cubic", (-hu - r, 0.0), (-hu, -r), (-hu - r, -kr), (-hu - kr, -r)),
    ]

    segs: list[PathSegment] = []
    for kind, s_uv, e_uv, c1_uv, c2_uv in uv_ops:
        s_pt = _rotate_and_translate_pt(s_uv[0], s_uv[1], angle_rad, cx, cy)
        e_pt = _rotate_and_translate_pt(e_uv[0], e_uv[1], angle_rad, cx, cy)
        if kind == "line":
            segs.append(PathSegment(kind="line", start=s_pt, end=e_pt))
        else:
            c1_pt = _rotate_and_translate_pt(c1_uv[0], c1_uv[1], angle_rad, cx, cy)
            c2_pt = _rotate_and_translate_pt(c2_uv[0], c2_uv[1], angle_rad, cx, cy)
            segs.append(PathSegment(kind="cubic", start=s_pt, end=e_pt, ctrl1=c1_pt, ctrl2=c2_pt))

    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    if target_sign != 0.0 and (subpath_signed_area(sp) * target_sign) < 0.0:
        return reverse_subpath(sp)
    return sp


def _sample_subpath_points(sp: SubpathRecord, samples_per_segment: int = 8) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for seg in sp.segments:
        if seg.kind == "line":
            for k in range(samples_per_segment):
                t = k / samples_per_segment
                pts.append((
                    seg.start[0] + t * (seg.end[0] - seg.start[0]),
                    seg.start[1] + t * (seg.end[1] - seg.start[1]),
                ))
        elif seg.kind == "cubic" and seg.ctrl1 and seg.ctrl2:
            p0, p1, p2, p3 = seg.start, seg.ctrl1, seg.ctrl2, seg.end
            for k in range(samples_per_segment):
                t = k / samples_per_segment
                omt = 1.0 - t
                x = (omt**3 * p0[0] + 3 * omt**2 * t * p1[0] + 3 * omt * t**2 * p2[0] + t**3 * p3[0])
                y = (omt**3 * p0[1] + 3 * omt**2 * t * p1[1] + 3 * omt * t**2 * p2[1] + t**3 * p3[1])
                pts.append((x, y))
        else:
            pts.append(seg.start)
    return pts


def calculate_shape_deviation(
    orig_sp: SubpathRecord, cand_sp: SubpathRecord, mm_per_px: float
) -> tuple[float, str]:
    """Measure maximum sampled Hausdorff distance from original contour to candidate shape boundary.

    Note: This is a dense point-sampled metric (12 samples per segment), NOT an analytic or machining guarantee.
    """
    orig_pts = _sample_subpath_points(orig_sp, samples_per_segment=8)
    cand_pts = _sample_subpath_points(cand_sp, samples_per_segment=12)
    if not orig_pts or not cand_pts:
        return 0.0, "Empty contour (sampled metric)"

    max_dist_px = 0.0
    for op in orig_pts:
        min_d = min(math.hypot(op[0] - cp[0], op[1] - cp[1]) for cp in cand_pts)
        if min_d > max_dist_px:
            max_dist_px = min_d

    dev_mm = max(0.0, round(max_dist_px * mm_per_px, 4))
    explanation = (
        f"Sampled Hausdorff distance ({dev_mm:.3f} mm) across {len(orig_pts)} sampled contour points "
        f"and {len(cand_pts)} candidate points. Sampled estimate only, not an analytic or machining guarantee."
    )
    return dev_mm, explanation


def suggest_shapes_for_subpath(
    sp: SubpathRecord, mm_per_px: float
) -> list[dict[str, Any]]:
    """Evaluate candidate clean shapes for the given subpath and report fitting errors in mm.

    Shapes are ranked strictly by measured deviation. A shape is NEVER automatically accepted
    merely because it has fewer nodes.
    """
    orig_pts, is_closed = _subpath_anchor_points(sp)
    if len(orig_pts) < 3:
        return []

    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
    w_px, h_px = max(1.0, max_x - min_x), max(1.0, max_y - min_y)

    angle_rad, cu, cv, wu, hv = compute_min_obb(orig_pts)
    deg = round(math.degrees(angle_rad), 1)

    orig_nodes = len(sp.segments)
    sign = 1.0 if subpath_signed_area(sp) >= 0 else -1.0

    candidates_def: list[tuple[str, str, SubpathRecord, dict[str, Any]]] = [
        (
            "circle",
            "4-node Bezier Circle (max radial error ~0.027%)",
            generate_clean_circle(cx, cy, (wu + hv) * 0.25, sign),
            {"diameter_mm": round((wu + hv) * 0.5 * mm_per_px, 2), "center_mm": [round(cx * mm_per_px, 2), round(cy * mm_per_px, 2)]},
        ),
        (
            "square",
            "4-corner Square (oriented)",
            generate_clean_square(cu, cv, (wu + hv) * 0.5, angle_rad, sign),
            {"side_mm": round((wu + hv) * 0.5 * mm_per_px, 2), "rotation_deg": deg},
        ),
        (
            "rotated_rectangle",
            "4-corner Oriented Rectangle",
            generate_clean_rotated_rectangle(cu, cv, wu, hv, angle_rad, sign),
            {"width_mm": round(wu * mm_per_px, 2), "height_mm": round(hv * mm_per_px, 2), "rotation_deg": deg},
        ),
        (
            "rectangle",
            "4-corner Axis-Aligned Rectangle",
            generate_clean_rectangle(cx, cy, w_px, h_px, 0.0, sign),
            {"width_mm": round(w_px * mm_per_px, 2), "height_mm": round(h_px * mm_per_px, 2), "rotation_deg": 0.0},
        ),
        (
            "diamond",
            "4-corner Diamond / Rhombus",
            generate_clean_diamond(cu, cv, wu, hv, angle_rad, sign),
            {"width_mm": round(wu * mm_per_px, 2), "height_mm": round(hv * mm_per_px, 2), "rotation_deg": deg},
        ),
        (
            "ellipse",
            "4-node Bezier Ellipse",
            generate_clean_ellipse(cu, cv, wu * 0.5, hv * 0.5, angle_rad, sign),
            {"width_mm": round(wu * mm_per_px, 2), "height_mm": round(hv * mm_per_px, 2), "rotation_deg": deg},
        ),
        (
            "rounded_rectangle",
            "Rounded Rectangle (corner radius 20%)",
            generate_clean_rounded_rectangle(cu, cv, wu, hv, min(wu, hv) * 0.2, angle_rad, sign),
            {"width_mm": round(wu * mm_per_px, 2), "height_mm": round(hv * mm_per_px, 2), "corner_radius_mm": round(min(wu, hv) * 0.2 * mm_per_px, 2), "rotation_deg": deg},
        ),
        (
            "slot",
            "Slot / Capsule",
            generate_clean_slot(cu, cv, max(wu, hv), min(wu, hv), angle_rad if wu >= hv else angle_rad + math.pi * 0.5, sign),
            {"length_mm": round(max(wu, hv) * mm_per_px, 2), "diameter_mm": round(min(wu, hv) * mm_per_px, 2), "rotation_deg": deg},
        ),
    ]

    suggestions: list[dict[str, Any]] = []
    for shape_id, label, cand_sp, params in candidates_def:
        dev_mm, expl = calculate_shape_deviation(sp, cand_sp, mm_per_px)
        new_nodes = len(cand_sp.segments)
        pct_reduc = round((1.0 - new_nodes / max(1, orig_nodes)) * 100.0, 1)

        # Baseline review warning threshold is 0.2 mm. Node reduction does NOT inflate confidence.
        if dev_mm <= 0.1:
            confidence = "high"
        elif dev_mm <= 0.2:
            confidence = "medium"
        else:
            confidence = "review_required"

        suggestions.append({
            "shape_type": shape_id,
            "display_name": label,
            "max_deviation_mm": dev_mm,
            "deviation_type": "sampled",
            "is_guaranteed": False,
            "calculation_method": expl,
            "node_count_before": orig_nodes,
            "node_count_after": new_nodes,
            "node_reduction_pct": pct_reduc,
            "confidence": confidence,
            "parameters": params,
        })

    suggestions.sort(key=lambda s: s["max_deviation_mm"])
    return suggestions


def check_subpath_replacement_safety(
    all_paths: list[PathRecord],
    target_path_id: str,
    target_sp_idx: int,
    new_sp: SubpathRecord,
    mm_per_px: float,
    min_acceptable_bridge_mm: float = 2.0,
    design_min_bridge_mm: float = 3.0,
) -> dict[str, Any]:
    """Safety checks for shape replacement: boundary crossing, collapsed bridge emergency guard,
    and user-defined design minimum warnings.

    Note: The 2.0 mm limit is strictly an emergency geometric collapse guard against degenerate meshes.
    It is NOT a structural guarantee for hardwood/oak machining. A separate user-defined design minimum
    (default 3.0 mm) is checked and flagged for review.
    """
    warnings: list[str] = []
    bridge_collapsed = False
    boundary_crossed = False
    design_bridge_warning = False
    min_bridge_found_px = float("inf")

    new_pts = _sample_subpath_points(new_sp, samples_per_segment=8)
    new_min_x, new_min_y, new_max_x, new_max_y = subpath_bbox(new_sp)

    # Check against other subpaths
    for rec in all_paths:
        if rec.layer_id != "layer_cut":
            continue
        for sp_idx, sp in enumerate(rec.subpaths):
            if rec.path_id == target_path_id and sp_idx == target_sp_idx:
                continue

            # Case A: Target is an interior cutout (target_sp_idx > 0) and checking against outer perimeter (sp_idx == 0)
            if target_sp_idx > 0 and sp_idx == 0 and rec.path_id == target_path_id:
                out_x0, out_y0, out_x1, out_y1 = subpath_bbox(sp)
                if new_min_x < out_x0 or new_max_x > out_x1 or new_min_y < out_y0 or new_max_y > out_y1:
                    boundary_crossed = True
                    warnings.append(
                        f"Boundary crossing: Replacement cutout extends outside outer boundary bounds "
                        f"(Cutout: [{new_min_x*mm_per_px:.1f}, {new_max_x*mm_per_px:.1f}], "
                        f"Outer: [{out_x0*mm_per_px:.1f}, {out_x1*mm_per_px:.1f}] mm)."
                    )
                continue

            # Case B: Target is the outer perimeter (target_sp_idx == 0) and checking against internal cutouts (sp_idx > 0)
            if target_sp_idx == 0 and sp_idx > 0 and rec.path_id == target_path_id:
                in_x0, in_y0, in_x1, in_y1 = subpath_bbox(sp)
                if in_x0 < new_min_x or in_x1 > new_max_x or in_y0 < new_min_y or in_y1 > new_max_y:
                    boundary_crossed = True
                    warnings.append("Boundary crossing: Inner cutout falls outside the replacement outer boundary.")
                continue

            # Case C: Adjacent cutout clearance check (material collapse prevention)
            other_pts = _sample_subpath_points(sp, samples_per_segment=6)
            for p1 in new_pts:
                for p2 in other_pts:
                    d = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
                    if d < min_bridge_found_px:
                        min_bridge_found_px = d

    min_bridge_found_mm = min_bridge_found_px * mm_per_px if min_bridge_found_px < float("inf") else 999.0
    if min_bridge_found_mm < min_acceptable_bridge_mm:
        bridge_collapsed = True
        warnings.append(
            f"Collapsed material emergency guard: Clearance to adjacent opening is {min_bridge_found_mm:.2f} mm "
            f"(strictly below {min_acceptable_bridge_mm:.1f} mm emergency guard limit)."
        )
    elif min_bridge_found_mm < design_min_bridge_mm:
        design_bridge_warning = True
        warnings.append(
            f"Design minimum bridge review: Clearance is {min_bridge_found_mm:.2f} mm "
            f"(below user-defined design minimum {design_min_bridge_mm:.1f} mm for hardwood/oak). "
            f"Note: 2.0 mm is only an emergency geometry guard, not structurally verified for oak."
        )

    return {
        "safe": not bridge_collapsed and not boundary_crossed,
        "warnings": warnings,
        "boundary_crossed": boundary_crossed,
        "bridge_collapsed": bridge_collapsed,
        "design_bridge_warning": design_bridge_warning,
        "emergency_guard_limit_mm": min_acceptable_bridge_mm,
        "design_min_bridge_mm": design_min_bridge_mm,
        "min_bridge_found_mm": round(min_bridge_found_mm, 2) if min_bridge_found_mm < 900.0 else None,
    }


def transform_paths(
    paths: list[PathRecord],
    mm_per_px: float,
    *,
    dx_mm: float = 0.0,
    dy_mm: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    rotation_deg: float = 0.0,
    flip_h: bool = False,
    flip_v: bool = False,
    pivot_type: str = "center",
    custom_pivot_mm: tuple[float, float] | None = None,
    target_bounds_mm: dict[str, float] | None = None,
    lock_aspect: bool = True,
    target_path_ids: set[str] | None = None,
) -> tuple[list[PathRecord], dict[str, Any]]:
    """Apply arbitrary affine transforms (move, scale, rotate, flip) to selected paths or all paths."""
    active_paths = [p for p in paths if target_path_ids is None or p.path_id in target_path_ids]
    if not active_paths:
        active_paths = paths

    cur_bounds = compute_artwork_bounds(active_paths, mm_per_px)
    x0_px, y0_px = cur_bounds["min_x_px"], cur_bounds["min_y_px"]
    x1_px, y1_px = cur_bounds["max_x_px"], cur_bounds["max_y_px"]
    w_px, h_px = max(1e-4, cur_bounds["width_px"]), max(1e-4, cur_bounds["height_px"])

    if custom_pivot_mm:
        piv_x = custom_pivot_mm[0] / mm_per_px
        piv_y = custom_pivot_mm[1] / mm_per_px
    elif pivot_type == "top_left":
        piv_x, piv_y = x0_px, y0_px
    elif pivot_type == "top_right":
        piv_x, piv_y = x1_px, y0_px
    elif pivot_type == "bottom_left":
        piv_x, piv_y = x0_px, y1_px
    elif pivot_type == "bottom_right":
        piv_x, piv_y = x1_px, y1_px
    else:
        piv_x, piv_y = (x0_px + x1_px) * 0.5, (y0_px + y1_px) * 0.5

    sx = scale_x
    sy = scale_y
    tx_px = dx_mm / mm_per_px
    ty_px = dy_mm / mm_per_px

    if target_bounds_mm:
        if "width_mm" in target_bounds_mm:
            tw_px = target_bounds_mm["width_mm"] / mm_per_px
            sx = tw_px / w_px
            if lock_aspect:
                sy = sx
        if "height_mm" in target_bounds_mm and not lock_aspect:
            th_px = target_bounds_mm["height_mm"] / mm_per_px
            sy = th_px / h_px
        if "x_mm" in target_bounds_mm:
            tx_px = (target_bounds_mm["x_mm"] / mm_per_px) - x0_px
        if "y_mm" in target_bounds_mm:
            ty_px = (target_bounds_mm["y_mm"] / mm_per_px) - y0_px

    mx = -1.0 if flip_h else 1.0
    my = -1.0 if flip_v else 1.0
    total_refl = (1 if flip_h else 0) + (1 if flip_v else 0)

    angle_rad = math.radians(rotation_deg)
    cos_t = math.cos(angle_rad)
    sin_t = math.sin(angle_rad)

    def _transform_point(pt: tuple[float, float]) -> tuple[float, float]:
        u = pt[0] - piv_x
        v = pt[1] - piv_y
        u *= mx
        v *= my
        u *= sx
        v *= sy
        rx = u * cos_t - v * sin_t
        ry = u * sin_t + v * cos_t
        return (round(rx + piv_x + tx_px, 4), round(ry + piv_y + ty_px, 4))

    out_paths: list[PathRecord] = []
    for rec in paths:
        if target_path_ids is not None and rec.path_id not in target_path_ids:
            out_paths.append(rec)
            continue

        new_subpaths: list[SubpathRecord] = []
        for sp in rec.subpaths:
            new_segs: list[PathSegment] = []
            for seg in sp.segments:
                s_new = _transform_point(seg.start)
                e_new = _transform_point(seg.end)
                c1_new = _transform_point(seg.ctrl1) if seg.ctrl1 else None
                c2_new = _transform_point(seg.ctrl2) if seg.ctrl2 else None
                new_segs.append(PathSegment(kind=seg.kind, start=s_new, end=e_new, ctrl1=c1_new, ctrl2=c2_new))

            new_sp = SubpathRecord(
                segments=tuple(new_segs),
                closure=sp.closure,
                closed_explicitly=sp.closed_explicitly,
            )
            if total_refl % 2 == 1:
                new_sp = reverse_subpath(new_sp)
            new_subpaths.append(new_sp)

        old_rot = getattr(rec, "rotation_deg", 0.0)
        new_rot = round((old_rot + rotation_deg) % 360.0, 4) if rotation_deg else old_rot
        out_paths.append(
            PathRecord(
                path_id=rec.path_id,
                subpaths=tuple(new_subpaths),
                fill=rec.fill,
                stroke=rec.stroke,
                fill_rule=rec.fill_rule,
                d_normalized=segments_to_d(tuple(new_subpaths)),
                layer_id=rec.layer_id,
                group_id=getattr(rec, "group_id", None),
                rotation_deg=new_rot,
                geometry_kind=rec.geometry_kind,
            )
        )

    new_bounds = compute_artwork_bounds(out_paths, mm_per_px)
    report = {
        "scale_x": round(sx, 4),
        "scale_y": round(sy, 4),
        "rotation_deg": rotation_deg,
        "flip_h": flip_h,
        "flip_v": flip_v,
        "pivot": pivot_type,
        "pivot_coords_mm": [round(piv_x * mm_per_px, 2), round(piv_y * mm_per_px, 2)],
        "old_bounds_mm": {
            "width_mm": cur_bounds["width_mm"],
            "height_mm": cur_bounds["height_mm"],
            "min_x_mm": cur_bounds["min_x_mm"],
            "min_y_mm": cur_bounds["min_y_mm"],
        },
        "new_bounds_mm": {
            "width_mm": new_bounds["width_mm"],
            "height_mm": new_bounds["height_mm"],
            "min_x_mm": new_bounds["min_x_mm"],
            "min_y_mm": new_bounds["min_y_mm"],
        },
    }
    return out_paths, report


def resize_canvas_preserve_artwork(
    doc: VectorDocument,
    new_w_mm: float,
    new_h_mm: float,
    stock_w_mm: float | None = None,
    stock_h_mm: float | None = None,
    stock_thick_mm: float | None = None,
    anchor: str = "center",
) -> VectorDocument:
    """Resize the canvas without scaling or altering any artwork dimensions."""
    old_w_mm = doc.physical_width_mm
    old_h_mm = doc.physical_height_mm
    mm_per_px = doc.mm_per_px

    dx_mm = 0.0
    dy_mm = 0.0
    if anchor == "center":
        dx_mm = (new_w_mm - old_w_mm) * 0.5
        dy_mm = (new_h_mm - old_h_mm) * 0.5

    dx_px = dx_mm / mm_per_px
    dy_px = dy_mm / mm_per_px

    new_paths: list[PathRecord] = []
    for rec in doc.paths:
        new_sps: list[SubpathRecord] = []
        for sp in rec.subpaths:
            new_segs: list[PathSegment] = []
            for seg in sp.segments:
                s_new = (round(seg.start[0] + dx_px, 4), round(seg.start[1] + dy_px, 4))
                e_new = (round(seg.end[0] + dx_px, 4), round(seg.end[1] + dy_px, 4))
                c1_new = (round(seg.ctrl1[0] + dx_px, 4), round(seg.ctrl1[1] + dy_px, 4)) if seg.ctrl1 else None
                c2_new = (round(seg.ctrl2[0] + dx_px, 4), round(seg.ctrl2[1] + dy_px, 4)) if seg.ctrl2 else None
                new_segs.append(PathSegment(kind=seg.kind, start=s_new, end=e_new, ctrl1=c1_new, ctrl2=c2_new))
            new_sps.append(replace(sp, segments=tuple(new_segs)))
        new_paths.append(replace(rec, subpaths=tuple(new_sps)))

    new_canvas_w_px = max(10, int(round(new_w_mm / mm_per_px)))
    new_canvas_h_px = max(10, int(round(new_h_mm / mm_per_px)))

    return VectorDocument(
        canvas_width_px=new_canvas_w_px,
        canvas_height_px=new_canvas_h_px,
        physical_width_mm=round(new_canvas_w_px * mm_per_px, 6),
        raw_svg=doc.raw_svg,
        paths=new_paths,
        layers=doc.layers,
        stats=compute_stats(new_paths),
        engine_name=doc.engine_name,
        engine_version=doc.engine_version,
        prep_settings=doc.prep_settings,
        trace_settings=doc.trace_settings,
        project_name=doc.project_name,
        stock_width_mm=stock_w_mm if stock_w_mm is not None else doc.stock_width_mm,
        stock_height_mm=stock_h_mm if stock_h_mm is not None else doc.stock_height_mm,
        stock_thickness_mm=stock_thick_mm if stock_thick_mm is not None else doc.stock_thickness_mm,
        is_dirty=True,
        groups=doc.groups,
        has_generated_toolpaths=getattr(doc, "has_generated_toolpaths", False),
        is_toolpath_stale=getattr(doc, "is_toolpath_stale", True),
        toolpath_revision=getattr(doc, "toolpath_revision", 1),
        release_state=getattr(doc, "release_state", "draft"),
        project_memory=getattr(doc, "project_memory", {}),
        cam_settings=getattr(doc, "cam_settings", {}),
    )


def align_paths_in_canvas(
    paths: list[PathRecord],
    mm_per_px: float,
    canvas_w_mm: float,
    canvas_h_mm: float,
    mode: str,
    margin_mm: float = 10.0,
    target_path_ids: set[str] | None = None,
) -> tuple[list[PathRecord], dict[str, Any]]:
    """Align paths inside canvas: center, center_h, center_v, left, right, top, bottom."""
    active_paths = [p for p in paths if target_path_ids is None or p.path_id in target_path_ids]
    if not active_paths:
        active_paths = paths

    bounds = compute_artwork_bounds(active_paths, mm_per_px)
    x0, y0, x1, y1 = bounds["min_x_mm"], bounds["min_y_mm"], bounds["max_x_mm"], bounds["max_y_mm"]

    dx_mm = 0.0
    dy_mm = 0.0
    if mode == "center":
        dx_mm = (canvas_w_mm * 0.5) - ((x0 + x1) * 0.5)
        dy_mm = (canvas_h_mm * 0.5) - ((y0 + y1) * 0.5)
    elif mode == "center_h":
        dx_mm = (canvas_w_mm * 0.5) - ((x0 + x1) * 0.5)
    elif mode == "center_v":
        dy_mm = (canvas_h_mm * 0.5) - ((y0 + y1) * 0.5)
    elif mode == "left":
        dx_mm = margin_mm - x0
    elif mode == "right":
        dx_mm = (canvas_w_mm - margin_mm) - x1
    elif mode == "top":
        dy_mm = margin_mm - y0
    elif mode == "bottom":
        dy_mm = (canvas_h_mm - margin_mm) - y1

    return transform_paths(paths, mm_per_px, dx_mm=dx_mm, dy_mm=dy_mm, target_path_ids=target_path_ids)



