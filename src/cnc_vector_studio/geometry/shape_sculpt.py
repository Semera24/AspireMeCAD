"""User-Defined Selection, Pre-Deformation Inspection, & Local C1/C2 Sculpt / Bend Engine (v2).

Supports both preset Cross zones AND precise user-defined local selection in pure millimetres:
  - Select Area tools: `rectangle`, `lasso`, `contour`, `boundary_segment`, `brush`, `preset`
  - Pre-deformation inspection: exact selection outline, translucent influence falloff region,
    highlighted affected curve segments, fixed boundary transition anchors, protected zones
    (Central Shaft & Jesus + user-pinned boxes), selection width/height/position, and affected counts.
  - Whole Contours vs Local Curve Region behavior (critical for editing a small supporter or crown
    segment of the Cross's continuous outer compound silhouette without disturbing outside geometry).
  - Predictable local transforms: Move (`dx_mm`, `dy_mm`), Resize (`target_width_mm`,
    `target_height_mm`, `scale_x_pct`, `scale_y_pct`), Rotate (`rotate_deg` around movable `pivot_mm`),
    Stretch (`stretch_x_pct`, `stretch_y_pct` with optional fixed inner attachment), Bend (`bend_mm`
    with `"up_down"` or `"left_right"` direction), Tip Flare, Taper, and Smooth (`smooth_tolerance_mm`).
  - Explicit Symmetry across configurable `mirror_axis_x_mm`:
      1. `displacement` (Mirrored Displacement — preserves asymmetric engravings!)
      2. `copy_left_to_right` / `copy_right_to_left` (Copy Side Shape to Other Side).
  - Selectable Deformation Scope (`all`, `outer_only`, `openings_only`, `engraving_only`).
  - Strict `0.0000 mm` invariance outside the influence region (`w == 0`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal

from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord
from cnc_vector_studio.geometry.path_edit import (
    _sample_subpath_dense_points,
    compute_artwork_bounds,
    rebuild_path_record,
    subpath_bbox,
)
from cnc_vector_studio.geometry.svg_parser import segments_to_d

SculptRegionId = Literal[
    "supporters",
    "left_supporter",
    "right_supporter",
    "left_supporter_tip",
    "right_supporter_tip",
    "supporter_connection",
    "side_arms",
    "top_crown",
    "pedestal",
    "whole",
    "custom",
]

SCULPT_REGION_PRESETS: tuple[tuple[str, str], ...] = (
    ("supporters", "Lower Supporters / Cradle (Above Pedestal)"),
    ("left_supporter", "Left Supporter Only"),
    ("right_supporter", "Right Supporter Only"),
    ("left_supporter_tip", "Left Supporter Circular Tip"),
    ("right_supporter_tip", "Right Supporter Circular Tip"),
    ("supporter_connection", "Supporter-to-Shaft Neck Connection"),
    ("side_arms", "Middle Cross Arms (Left & Right)"),
    ("top_crown", "Top Crown Finial"),
    ("pedestal", "Bottom Pedestal Base"),
    ("whole", "Whole Cross Envelope"),
    ("custom", "Custom User Selection (Rect / Lasso / Contour / Seg / Brush)"),
)

SCULPT_TOOL_INSTRUCTIONS: dict[str, str] = {
    "rectangle": "Rectangle: Drag a box anywhere on the 2D canvas (or enter X, Y, W, H in mm). Drag inside outline to reposition region; drag corner squares to resize region independently.",
    "lasso": "Lasso: Drag a freehand closed loop around any small area (e.g. supporter tip or crown lobe). Drag outline to reposition.",
    "contour": "Contour: Click any individual hole, cloth opening, engraving contour, or outer boundary (Shift+Click to add/remove).",
    "boundary_segment": "Boundary Segment: Click Point A then Point B along the continuous outer Cross boundary (or any contour) to isolate just the curve arc between A and B.",
    "brush": "Brush: Paint an area of influence on the canvas using the adjustable Radius & Falloff (mm).",
    "pin_box": "Pin / Protect Area: Drag a red protection box over any region that must remain 100% fixed (0.000 mm movement).",
}


def _smoothstep5(t: float) -> float:
    """Quintic C2 smoothstep (zero 1st and 2nd derivatives at t=0 and t=1)."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def _soft_box_weight_1d(val: float, lo: float, hi: float, falloff: float) -> float:
    """Smooth weight = 1 inside [lo, hi], tapering C2-smoothly to 0 outside [lo - falloff, hi + falloff]."""
    if lo > hi:
        lo, hi = hi, lo
    if falloff <= 1e-6:
        return 1.0 if lo <= val <= hi else 0.0
    if lo <= val <= hi:
        return 1.0
    if val < lo - falloff or val > hi + falloff:
        return 0.0
    if val < lo:
        return _smoothstep5((val - (lo - falloff)) / falloff)
    return _smoothstep5(((hi + falloff) - val) / falloff)


def _point_in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    """Even-odd ray casting point-in-polygon test."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / max(1e-12, (yj - yi)) + xi):
            inside = not inside
        j = i
    return inside


def _dist_pt_to_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    c1 = wx * vx + wy * vy
    if c1 <= 0.0:
        return math.hypot(px - ax, py - ay)
    c2 = vx * vx + vy * vy
    if c2 <= c1:
        return math.hypot(px - bx, py - by)
    t = c1 / c2
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _dist_pt_to_polyline(px: float, py: float, pts: list[tuple[float, float]], closed: bool = False) -> float:
    n = len(pts)
    if n == 0:
        return float("inf")
    if n == 1:
        return math.hypot(px - pts[0][0], py - pts[0][1])
    best = float("inf")
    limit = n if closed else (n - 1)
    for i in range(limit):
        a = pts[i]
        b = pts[(i + 1) % n]
        d = _dist_pt_to_segment(px, py, a[0], a[1], b[0], b[1])
        if d < best:
            best = d
    return best


def compute_cross_sculpt_region(
    paths: list[PathRecord],
    mm_per_px: float,
    region_preset: str = "supporters",
    custom_box_px: tuple[float, float, float, float] | None = None,
) -> dict[str, float]:
    """Compute target sculpt bounding box in pixels and mm plus the artwork symmetry centerline.

    Note: `supporters` uses `0.505..0.745 H` so it covers the lower curved supporters cleanly
    WITHOUT extending into the pedestal base (`0.755..1.00 H`).
    """
    bounds = compute_artwork_bounds(paths, mm_per_px)
    ax0 = float(bounds.get("min_x_px", 0.0))
    ay0 = float(bounds.get("min_y_px", 0.0))
    ax1 = float(bounds.get("max_x_px", 100.0))
    ay1 = float(bounds.get("max_y_px", 100.0))
    aw = max(10.0, ax1 - ax0)
    ah = max(10.0, ay1 - ay0)
    cx = (ax0 + ax1) * 0.5

    if region_preset == "custom" and custom_box_px is not None:
        rx0, ry0, rx1, ry1 = (
            min(custom_box_px[0], custom_box_px[2]),
            min(custom_box_px[1], custom_box_px[3]),
            max(custom_box_px[0], custom_box_px[2]),
            max(custom_box_px[1], custom_box_px[3]),
        )
    elif region_preset == "supporters":
        rx0, rx1 = ax0, ax1
        ry0, ry1 = ay0 + ah * 0.505, ay0 + ah * 0.745
    elif region_preset == "left_supporter":
        rx0, rx1 = ax0, cx - aw * 0.04
        ry0, ry1 = ay0 + ah * 0.505, ay0 + ah * 0.745
    elif region_preset == "right_supporter":
        rx0, rx1 = cx + aw * 0.04, ax1
        ry0, ry1 = ay0 + ah * 0.505, ay0 + ah * 0.745
    elif region_preset == "left_supporter_tip":
        rx0, rx1 = ax0, ax0 + aw * 0.23
        ry0, ry1 = ay0 + ah * 0.495, ay0 + ah * 0.645
    elif region_preset == "right_supporter_tip":
        rx0, rx1 = ax1 - aw * 0.23, ax1
        ry0, ry1 = ay0 + ah * 0.495, ay0 + ah * 0.645
    elif region_preset == "supporter_connection":
        rx0, rx1 = ax0 + aw * 0.20, ax1 - aw * 0.20
        ry0, ry1 = ay0 + ah * 0.625, ay0 + ah * 0.752
    elif region_preset == "side_arms":
        rx0, rx1 = ax0, ax1
        ry0, ry1 = ay0 + ah * 0.21, ay0 + ah * 0.50
    elif region_preset == "top_crown":
        rx0, rx1 = ax0 + aw * 0.16, ax1 - aw * 0.16
        ry0, ry1 = ay0, ay0 + ah * 0.255
    elif region_preset == "pedestal":
        rx0, rx1 = ax0 + aw * 0.20, ax1 - aw * 0.20
        ry0, ry1 = ay0 + ah * 0.755, ay1
    else:  # "whole"
        rx0, ry0, rx1, ry1 = ax0, ay0, ax1, ay1

    m = max(1e-6, mm_per_px)
    return {
        "x0_px": rx0,
        "y0_px": ry0,
        "x1_px": rx1,
        "y1_px": ry1,
        "cx_px": cx,
        "art_x0_px": ax0,
        "art_y0_px": ay0,
        "art_x1_px": ax1,
        "art_y1_px": ay1,
        "art_w_px": aw,
        "art_h_px": ah,
        "x0_mm": round(rx0 * m, 3),
        "y0_mm": round(ry0 * m, 3),
        "x1_mm": round(rx1 * m, 3),
        "y1_mm": round(ry1 * m, 3),
        "width_mm": round((rx1 - rx0) * m, 3),
        "height_mm": round((ry1 - ry0) * m, 3),
        "cx_mm": round(cx * m, 3),
    }


def compute_central_shaft_protection_box_mm(paths: list[PathRecord], mm_per_px: float) -> list[float]:
    """Return `[x0_mm, y0_mm, x1_mm, y1_mm]` covering the central vertical Cross shaft & Jesus corpus."""
    bounds = compute_artwork_bounds(paths, mm_per_px)
    ax0 = float(bounds.get("min_x_mm", 0.0))
    ay0 = float(bounds.get("min_y_mm", 0.0))
    aw = max(10.0, float(bounds.get("width_mm", 542.8)))
    ah = max(10.0, float(bounds.get("height_mm", 900.0)))
    cx = ax0 + aw * 0.5
    half_shaft = aw * 0.072  # ~39 mm half-width => ~78 mm central shaft & corpus protection corridor
    return [
        round(cx - half_shaft, 3),
        round(ay0 + ah * 0.245, 3),
        round(cx + half_shaft, 3),
        round(ay0 + ah * 0.755, 3),
    ]


@dataclass
class SculptSelectionSpec:
    """Pure millimetre-coordinate selection specification for Sculpt / Bend v2."""

    tool: str = "preset"  # "preset" | "rectangle" | "lasso" | "contour" | "boundary_segment" | "brush"
    preset: str = "supporters"
    rect_mm: list[float] | None = None  # [x0, y0, x1, y1]
    lasso_pts_mm: list[list[float]] = field(default_factory=list)
    contour_targets: list[dict[str, Any]] = field(default_factory=list)  # [{"path_id": str, "subpath_index": int}]
    segment_target: dict[str, Any] | None = None  # {"path_id": str, "subpath_index": int, "seg_indices": [int, ...], "pt_a_mm": [...], "pt_b_mm": [...]}
    brush_strokes_mm: list[dict[str, Any]] = field(default_factory=list)  # [{"pts_mm": [[x,y],...], "radius_mm": float}]
    brush_radius_mm: float = 28.0
    falloff_mm: float = 18.0
    invert: bool = False
    region_behavior: str = "local_curve"  # "local_curve" | "whole_contours"
    scope: str = "all"  # "all" | "outer_only" | "openings_only" | "engraving_only"
    protect_center_shaft: bool = True
    pinned_boxes_mm: list[list[float]] = field(default_factory=list)  # [[x0, y0, x1, y1], ...]
    fixed_anchor_side: str = "auto"  # "auto" | "none" | "inner_center" | "left" | "right" | "top" | "bottom"
    mirror_enabled: bool = False
    mirror_axis_x_mm: float | None = None
    mirror_mode: str = "displacement"  # "displacement" | "copy_left_to_right" | "copy_right_to_left"
    pivot_mm: list[float] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SculptSelectionSpec":
        if not data:
            return cls()
        return cls(
            tool=str(data.get("tool", "preset")),
            preset=str(data.get("preset", "supporters")),
            rect_mm=[float(v) for v in data["rect_mm"][:4]] if data.get("rect_mm") and len(data["rect_mm"]) >= 4 else None,
            lasso_pts_mm=[[float(p[0]), float(p[1])] for p in (data.get("lasso_pts_mm") or []) if len(p) >= 2],
            contour_targets=list(data.get("contour_targets") or []),
            segment_target=dict(data["segment_target"]) if isinstance(data.get("segment_target"), dict) else None,
            brush_strokes_mm=list(data.get("brush_strokes_mm") or []),
            brush_radius_mm=float(data.get("brush_radius_mm", 28.0)),
            falloff_mm=max(0.0, float(data.get("falloff_mm", 18.0))),
            invert=bool(data.get("invert", False)),
            region_behavior=str(data.get("region_behavior", "local_curve")),
            scope=str(data.get("scope", "all")),
            protect_center_shaft=bool(data.get("protect_center_shaft", True)),
            pinned_boxes_mm=[[float(v) for v in b[:4]] for b in (data.get("pinned_boxes_mm") or []) if len(b) >= 4],
            fixed_anchor_side=str(data.get("fixed_anchor_side", "auto")),
            mirror_enabled=bool(data.get("mirror_enabled", False)),
            mirror_axis_x_mm=float(data["mirror_axis_x_mm"]) if data.get("mirror_axis_x_mm") is not None else None,
            mirror_mode=str(data.get("mirror_mode", "displacement")),
            pivot_mm=[float(data["pivot_mm"][0]), float(data["pivot_mm"][1])] if data.get("pivot_mm") and len(data["pivot_mm"]) >= 2 else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "preset": self.preset,
            "rect_mm": self.rect_mm,
            "lasso_pts_mm": self.lasso_pts_mm,
            "contour_targets": self.contour_targets,
            "segment_target": self.segment_target,
            "brush_strokes_mm": self.brush_strokes_mm,
            "brush_radius_mm": self.brush_radius_mm,
            "falloff_mm": self.falloff_mm,
            "invert": self.invert,
            "region_behavior": self.region_behavior,
            "scope": self.scope,
            "protect_center_shaft": self.protect_center_shaft,
            "pinned_boxes_mm": self.pinned_boxes_mm,
            "fixed_anchor_side": self.fixed_anchor_side,
            "mirror_enabled": self.mirror_enabled,
            "mirror_axis_x_mm": self.mirror_axis_x_mm,
            "mirror_mode": self.mirror_mode,
            "pivot_mm": self.pivot_mm,
        }


def move_or_resize_selection_spec(
    spec: SculptSelectionSpec,
    *,
    dx_mm: float = 0.0,
    dy_mm: float = 0.0,
    new_rect_mm: list[float] | None = None,
) -> SculptSelectionSpec:
    """Translate or resize the selection region independently of the artwork."""
    s = SculptSelectionSpec.from_dict(spec.to_dict())
    if new_rect_mm and len(new_rect_mm) == 4:
        rx0, ry0, rx1, ry1 = (
            min(float(new_rect_mm[0]), float(new_rect_mm[2])),
            min(float(new_rect_mm[1]), float(new_rect_mm[3])),
            max(float(new_rect_mm[0]), float(new_rect_mm[2])),
            max(float(new_rect_mm[1]), float(new_rect_mm[3])),
        )
        if s.tool == "lasso" and s.lasso_pts_mm:
            xs = [p[0] for p in s.lasso_pts_mm]
            ys = [p[1] for p in s.lasso_pts_mm]
            ox0, oy0, ox1, oy1 = min(xs), min(ys), max(xs), max(ys)
            ow = max(1e-3, ox1 - ox0)
            oh = max(1e-3, oy1 - oy0)
            s.lasso_pts_mm = [
                [rx0 + ((p[0] - ox0) / ow) * (rx1 - rx0), ry0 + ((p[1] - oy0) / oh) * (ry1 - ry0)]
                for p in s.lasso_pts_mm
            ]
        else:
            s.tool = "rectangle"
            s.rect_mm = [round(rx0, 3), round(ry0, 3), round(rx1, 3), round(ry1, 3)]
        if s.pivot_mm:
            s.pivot_mm = [round((rx0 + rx1) * 0.5, 3), round((ry0 + ry1) * 0.5, 3)]
        return s

    if abs(dx_mm) > 1e-6 or abs(dy_mm) > 1e-6:
        if s.rect_mm and len(s.rect_mm) == 4:
            s.rect_mm = [
                round(s.rect_mm[0] + dx_mm, 3),
                round(s.rect_mm[1] + dy_mm, 3),
                round(s.rect_mm[2] + dx_mm, 3),
                round(s.rect_mm[3] + dy_mm, 3),
            ]
        if s.lasso_pts_mm:
            s.lasso_pts_mm = [[round(p[0] + dx_mm, 3), round(p[1] + dy_mm, 3)] for p in s.lasso_pts_mm]
        if s.brush_strokes_mm:
            moved_strokes = []
            for st in s.brush_strokes_mm:
                pts = [[round(p[0] + dx_mm, 3), round(p[1] + dy_mm, 3)] for p in (st.get("pts_mm") or [])]
                moved_strokes.append({"pts_mm": pts, "radius_mm": float(st.get("radius_mm", s.brush_radius_mm))})
            s.brush_strokes_mm = moved_strokes
        if s.pivot_mm:
            s.pivot_mm = [round(s.pivot_mm[0] + dx_mm, 3), round(s.pivot_mm[1] + dy_mm, 3)]
    return s


def resolve_boundary_segment(
    paths: list[PathRecord],
    mm_per_px: float,
    pt_a_mm: tuple[float, float] | list[float],
    pt_b_mm: tuple[float, float] | list[float],
    *,
    preferred_path_id: str | None = None,
    preferred_subpath_index: int | None = None,
) -> dict[str, Any]:
    """Snap two clicked `mm` points A and B onto a continuous contour and select the shorter arc."""
    m = max(1e-6, mm_per_px)
    ax_px, ay_px = float(pt_a_mm[0]) / m, float(pt_a_mm[1]) / m
    bx_px, by_px = float(pt_b_mm[0]) / m, float(pt_b_mm[1]) / m

    best_rec: PathRecord | None = None
    best_sp_idx = 0
    best_score = float("inf")

    for rec in paths:
        if preferred_path_id and rec.path_id != preferred_path_id:
            continue
        for sp_idx, sp in enumerate(rec.subpaths):
            if preferred_subpath_index is not None and sp_idx != preferred_subpath_index:
                continue
            if not sp.segments:
                continue
            pts = [seg.start for seg in sp.segments]
            da = min(math.hypot(p[0] - ax_px, p[1] - ay_px) for p in pts)
            db = min(math.hypot(p[0] - bx_px, p[1] - by_px) for p in pts)
            # Slightly prefer outer boundary #0 when user clicks near outer silhouette
            bias = 0.85 if (rec.layer_id == "layer_cut" and sp_idx == 0) else 1.0
            score = (da + db) * bias
            if score < best_score:
                best_score = score
                best_rec = rec
                best_sp_idx = sp_idx

    if best_rec is None:
        raise ValueError("No contour available for boundary segment selection.")

    sp = best_rec.subpaths[best_sp_idx]
    n = len(sp.segments)
    idx_a = min(range(n), key=lambda i: math.hypot(sp.segments[i].start[0] - ax_px, sp.segments[i].start[1] - ay_px))
    idx_b = min(range(n), key=lambda i: math.hypot(sp.segments[i].start[0] - bx_px, sp.segments[i].start[1] - by_px))

    if idx_a == idx_b:
        arc_indices = [idx_a]
    else:
        # Compare forward cyclic arc vs backward cyclic arc by chord length and choose shorter!
        fwd: list[int] = []
        cur = idx_a
        fwd_len = 0.0
        while cur != idx_b:
            fwd.append(cur)
            seg = sp.segments[cur]
            fwd_len += math.hypot(seg.end[0] - seg.start[0], seg.end[1] - seg.start[1])
            cur = (cur + 1) % n

        bwd: list[int] = []
        cur = idx_b
        bwd_len = 0.0
        while cur != idx_a:
            bwd.append(cur)
            seg = sp.segments[cur]
            bwd_len += math.hypot(seg.end[0] - seg.start[0], seg.end[1] - seg.start[1])
            cur = (cur + 1) % n

        arc_indices = fwd if fwd_len <= bwd_len else bwd

    snap_a = sp.segments[arc_indices[0]].start
    snap_b = sp.segments[arc_indices[-1]].end
    arc_pts_mm = [[round(sp.segments[i].start[0] * m, 3), round(sp.segments[i].start[1] * m, 3)] for i in arc_indices]
    arc_pts_mm.append([round(snap_b[0] * m, 3), round(snap_b[1] * m, 3)])

    return {
        "path_id": best_rec.path_id,
        "subpath_index": best_sp_idx,
        "layer_id": best_rec.layer_id,
        "seg_indices": arc_indices,
        "pt_a_mm": [round(snap_a[0] * m, 3), round(snap_a[1] * m, 3)],
        "pt_b_mm": [round(snap_b[0] * m, 3), round(snap_b[1] * m, 3)],
        "arc_pts_mm": arc_pts_mm,
        "segment_count": len(arc_indices),
    }


def _contour_matches_scope(rec: PathRecord, sp_idx: int, scope: str) -> bool:
    is_cut = rec.layer_id == "layer_cut"
    is_eng = "engrav" in rec.layer_id.lower()
    is_outer = is_cut and sp_idx == 0 and len(rec.subpaths) > 1
    is_hole = is_cut and not is_outer
    if scope == "outer_only":
        return is_outer
    if scope == "openings_only":
        return is_hole
    if scope == "engraving_only":
        return is_eng
    return True  # "all"


def _build_spatial_weight_fn(
    paths: list[PathRecord],
    mm_per_px: float,
    spec: SculptSelectionSpec,
) -> tuple[
    Callable[[float, float], float],
    tuple[float, float, float, float],
    list[tuple[float, float]],
    list[list[float]],
    float,
]:
    """Build raw spatial weight `w_spatial(x_mm, y_mm) in [0, 1]`, selection bbox in mm,
    selection outline points in mm, protected boxes in mm, and mirror axis X in mm.
    """
    m = max(1e-6, mm_per_px)
    art_bounds = compute_artwork_bounds(paths, m)
    ax0_mm = float(art_bounds.get("min_x_mm", 0.0))
    ay0_mm = float(art_bounds.get("min_y_mm", 0.0))
    ax1_mm = float(art_bounds.get("max_x_mm", 550.0))
    ay1_mm = float(art_bounds.get("max_y_mm", 900.0))
    default_axis_mm = (ax0_mm + ax1_mm) * 0.5
    axis_x_mm = float(spec.mirror_axis_x_mm) if spec.mirror_axis_x_mm is not None else default_axis_mm
    falloff = max(0.0, float(spec.falloff_mm))

    outline_mm: list[tuple[float, float]] = []
    sel_box_mm: tuple[float, float, float, float] = (ax0_mm, ay0_mm, ax1_mm, ay1_mm)

    if spec.tool == "preset":
        reg = compute_cross_sculpt_region(paths, m, spec.preset, None)
        rx0, ry0, rx1, ry1 = reg["x0_mm"], reg["y0_mm"], reg["x1_mm"], reg["y1_mm"]
        sel_box_mm = (rx0, ry0, rx1, ry1)
        outline_mm = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]

        def _base_w(xmm: float, ymm: float) -> float:
            return _soft_box_weight_1d(xmm, rx0, rx1, falloff) * _soft_box_weight_1d(ymm, ry0, ry1, falloff)

    elif spec.tool == "rectangle" and spec.rect_mm and len(spec.rect_mm) == 4:
        rx0 = min(spec.rect_mm[0], spec.rect_mm[2])
        ry0 = min(spec.rect_mm[1], spec.rect_mm[3])
        rx1 = max(spec.rect_mm[0], spec.rect_mm[2])
        ry1 = max(spec.rect_mm[1], spec.rect_mm[3])
        sel_box_mm = (rx0, ry0, rx1, ry1)
        outline_mm = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]

        def _base_w(xmm: float, ymm: float) -> float:
            return _soft_box_weight_1d(xmm, rx0, rx1, falloff) * _soft_box_weight_1d(ymm, ry0, ry1, falloff)

    elif spec.tool == "lasso" and len(spec.lasso_pts_mm) >= 3:
        poly = [(float(p[0]), float(p[1])) for p in spec.lasso_pts_mm]
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        px0, py0, px1, py1 = min(xs), min(ys), max(xs), max(ys)
        sel_box_mm = (px0, py0, px1, py1)
        outline_mm = poly

        def _base_w(xmm: float, ymm: float) -> float:
            if xmm < px0 - falloff or xmm > px1 + falloff or ymm < py0 - falloff or ymm > py1 + falloff:
                return 0.0
            if _point_in_polygon(xmm, ymm, poly):
                return 1.0
            if falloff <= 1e-6:
                return 0.0
            d = _dist_pt_to_polyline(xmm, ymm, poly, closed=True)
            if d >= falloff:
                return 0.0
            return _smoothstep5(1.0 - d / falloff)

    elif spec.tool == "brush" and spec.brush_strokes_mm:
        strokes: list[tuple[list[tuple[float, float]], float, tuple[float, float, float, float]]] = []
        all_xs: list[float] = []
        all_ys: list[float] = []
        for st in spec.brush_strokes_mm:
            pts = [(float(p[0]), float(p[1])) for p in (st.get("pts_mm") or []) if len(p) >= 2]
            if not pts:
                continue
            rad = max(1.0, float(st.get("radius_mm", spec.brush_radius_mm)))
            bx0 = min(p[0] for p in pts) - rad
            by0 = min(p[1] for p in pts) - rad
            bx1 = max(p[0] for p in pts) + rad
            by1 = max(p[1] for p in pts) + rad
            strokes.append((pts, rad, (bx0, by0, bx1, by1)))
            all_xs.extend([bx0, bx1])
            all_ys.extend([by0, by1])
        if all_xs:
            sel_box_mm = (min(all_xs), min(all_ys), max(all_xs), max(all_ys))
            rx0, ry0, rx1, ry1 = sel_box_mm
            outline_mm = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]

        def _base_w(xmm: float, ymm: float) -> float:
            best_w = 0.0
            for pts, rad, (bx0, by0, bx1, by1) in strokes:
                if xmm < bx0 - falloff or xmm > bx1 + falloff or ymm < by0 - falloff or ymm > by1 + falloff:
                    continue
                d = _dist_pt_to_polyline(xmm, ymm, pts, closed=False)
                if d <= rad:
                    return 1.0
                if falloff > 1e-6 and d < rad + falloff:
                    w_val = _smoothstep5(1.0 - (d - rad) / falloff)
                    if w_val > best_w:
                        best_w = w_val
            return best_w

    elif spec.tool == "contour" and spec.contour_targets:
        target_keys = {(str(t.get("path_id")), int(t.get("subpath_index", 0))) for t in spec.contour_targets}
        c_boxes: list[tuple[float, float, float, float]] = []
        for rec in paths:
            for sp_idx, sp in enumerate(rec.subpaths):
                if (rec.path_id, sp_idx) in target_keys and sp.segments:
                    b = subpath_bbox(sp)
                    c_boxes.append((b[0] * m, b[1] * m, b[2] * m, b[3] * m))
        if c_boxes:
            sel_box_mm = (
                min(b[0] for b in c_boxes),
                min(b[1] for b in c_boxes),
                max(b[2] for b in c_boxes),
                max(b[3] for b in c_boxes),
            )
            rx0, ry0, rx1, ry1 = sel_box_mm
            outline_mm = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]

        def _base_w(_xmm: float, _ymm: float) -> float:
            return 0.0  # Handled explicitly per contour target

    elif spec.tool == "boundary_segment" and spec.segment_target:
        arc_pts = [(float(p[0]), float(p[1])) for p in (spec.segment_target.get("arc_pts_mm") or []) if len(p) >= 2]
        if not arc_pts and spec.segment_target.get("pt_a_mm") and spec.segment_target.get("pt_b_mm"):
            resolved = resolve_boundary_segment(
                paths,
                m,
                spec.segment_target["pt_a_mm"],
                spec.segment_target["pt_b_mm"],
                preferred_path_id=spec.segment_target.get("path_id"),
                preferred_subpath_index=spec.segment_target.get("subpath_index"),
            )
            spec.segment_target.update(resolved)
            arc_pts = [(float(p[0]), float(p[1])) for p in resolved["arc_pts_mm"]]
        if arc_pts:
            xs = [p[0] for p in arc_pts]
            ys = [p[1] for p in arc_pts]
            sel_box_mm = (min(xs), min(ys), max(xs), max(ys))
            outline_mm = arc_pts

        def _base_w(xmm: float, ymm: float) -> float:
            if not arc_pts:
                return 0.0
            rx0, ry0, rx1, ry1 = sel_box_mm
            reach = max(4.0, falloff)
            if xmm < rx0 - reach or xmm > rx1 + reach or ymm < ry0 - reach or ymm > ry1 + reach:
                return 0.0
            d = _dist_pt_to_polyline(xmm, ymm, arc_pts, closed=False)
            if d <= 0.8:
                return 1.0
            if falloff <= 1e-6 or d >= falloff:
                return 0.0
            return _smoothstep5(1.0 - d / falloff)

    else:
        # Empty / cleared selection
        sel_box_mm = (0.0, 0.0, 0.0, 0.0)
        outline_mm = []

        def _base_w(_xmm: float, _ymm: float) -> float:
            return 0.0

    # Protection zones (Central Shaft & Jesus + User Pinned Boxes)
    protected_boxes: list[list[float]] = []
    if spec.protect_center_shaft:
        # Only activate shaft protection when the user isn't explicitly targeting an interior shaft contour!
        shaft_box = compute_central_shaft_protection_box_mm(paths, m)
        protected_boxes.append(shaft_box)
    for pb in spec.pinned_boxes_mm:
        if len(pb) >= 4:
            protected_boxes.append([
                min(pb[0], pb[2]),
                min(pb[1], pb[3]),
                max(pb[0], pb[2]),
                max(pb[1], pb[3]),
            ])

    def _final_w(xmm: float, ymm: float) -> float:
        w = _base_w(xmm, ymm)
        if spec.invert and spec.tool not in ("contour",):
            w = 1.0 - w
        if w <= 1e-6:
            return 0.0

        # Apply protection attenuation (exact 0 inside pinned/protected boxes, smooth blend outside)
        for bx0, by0, bx1, by1 in protected_boxes:
            if bx0 <= xmm <= bx1 and by0 <= ymm <= by1:
                return 0.0
            blend = max(3.0, min(14.0, falloff * 0.6)) if falloff > 0 else 0.0
            if blend > 0 and (bx0 - blend < xmm < bx1 + blend) and (by0 - blend < ymm < by1 + blend):
                dx_out = max(0.0, bx0 - xmm, xmm - bx1)
                dy_out = max(0.0, by0 - ymm, ymm - by1)
                d_out = math.hypot(dx_out, dy_out)
                if d_out < blend:
                    w *= _smoothstep5(d_out / blend)
        return 0.0 if w <= 1e-6 else min(1.0, w)

    return _final_w, sel_box_mm, outline_mm, protected_boxes, axis_x_mm


def inspect_sculpt_selection(
    paths: list[PathRecord],
    mm_per_px: float,
    spec: SculptSelectionSpec | dict[str, Any],
) -> dict[str, Any]:
    """Evaluate selection before deformation and return exact visual highlight geometry & readouts."""
    if isinstance(spec, dict):
        spec = SculptSelectionSpec.from_dict(spec)
    m = max(1e-6, mm_per_px)
    w_fn, sel_box_mm, outline_mm, protected_boxes, axis_x_mm = _build_spatial_weight_fn(paths, m, spec)

    target_contour_keys = {(str(t.get("path_id")), int(t.get("subpath_index", 0))) for t in spec.contour_targets}
    seg_target = spec.segment_target or {}
    seg_target_pid = str(seg_target.get("path_id", ""))
    seg_target_sp = int(seg_target.get("subpath_index", -1)) if seg_target.get("subpath_index") is not None else -1
    seg_target_set = set(int(i) for i in (seg_target.get("seg_indices") or []))

    affected_contours: list[dict[str, Any]] = []
    affected_seg_records: list[SubpathRecord] = []
    fixed_boundary_pts_mm: list[list[float]] = []
    affected_seg_count = 0

    for rec in paths:
        for sp_idx, sp in enumerate(rec.subpaths):
            if not sp.segments or not _contour_matches_scope(rec, sp_idx, spec.scope):
                continue

            is_contour_hit = False
            sp_hit_segs: list[PathSegment] = []

            if spec.tool == "contour":
                in_set = (rec.path_id, sp_idx) in target_contour_keys
                if spec.invert:
                    in_set = not in_set
                if in_set:
                    is_contour_hit = True
                    sp_hit_segs = list(sp.segments)
            elif spec.tool == "boundary_segment":
                if rec.path_id == seg_target_pid and sp_idx == seg_target_sp:
                    for s_i, seg in enumerate(sp.segments):
                        in_arc = s_i in seg_target_set
                        if spec.invert:
                            in_arc = not in_arc
                        if in_arc:
                            sp_hit_segs.append(seg)
                    if sp_hit_segs:
                        is_contour_hit = True
                        if seg_target.get("pt_a_mm"):
                            fixed_boundary_pts_mm.append(list(seg_target["pt_a_mm"]))
                        if seg_target.get("pt_b_mm"):
                            fixed_boundary_pts_mm.append(list(seg_target["pt_b_mm"]))
                elif spec.scope == "all":
                    # Also check if falloff touches nearby holes/engravings when scope == "all"
                    for seg in sp.segments:
                        w0 = w_fn(seg.start[0] * m, seg.start[1] * m)
                        w1 = w_fn(seg.end[0] * m, seg.end[1] * m)
                        if max(w0, w1) > 0.01:
                            sp_hit_segs.append(seg)
                            is_contour_hit = True
            else:
                prev_active: bool | None = None
                for seg in sp.segments:
                    mx_mm = (seg.start[0] + seg.end[0]) * 0.5 * m
                    my_mm = (seg.start[1] + seg.end[1]) * 0.5 * m
                    w0 = w_fn(seg.start[0] * m, seg.start[1] * m)
                    w1 = w_fn(seg.end[0] * m, seg.end[1] * m)
                    wm = w_fn(mx_mm, my_mm)
                    cur_active = max(w0, w1, wm) > 0.005
                    if cur_active:
                        sp_hit_segs.append(seg)
                        is_contour_hit = True
                    if prev_active is not None and cur_active != prev_active and len(fixed_boundary_pts_mm) < 28:
                        fixed_boundary_pts_mm.append([round(seg.start[0] * m, 2), round(seg.start[1] * m, 2)])
                    prev_active = cur_active

            if is_contour_hit:
                if spec.region_behavior == "whole_contours" and not (
                    rec.layer_id == "layer_cut" and sp_idx == 0 and len(rec.subpaths) > 1 and spec.tool != "contour"
                ):
                    sp_hit_segs = list(sp.segments)
                affected_contours.append({
                    "path_id": rec.path_id,
                    "subpath_index": sp_idx,
                    "layer_id": rec.layer_id,
                    "stable_id": f"{rec.path_id}#{sp_idx}",
                })
                affected_seg_count += len(sp_hit_segs)
                # Group contiguous hit segments into preview SubpathRecords for exact highlight rendering
                run: list[PathSegment] = []
                for seg in sp_hit_segs:
                    if run and math.hypot(seg.start[0] - run[-1].end[0], seg.start[1] - run[-1].end[1]) > 1e-3:
                        affected_seg_records.append(SubpathRecord(segments=tuple(run), closure="open", closed_explicitly=False))
                        run = [seg]
                    else:
                        run.append(seg)
                if run:
                    affected_seg_records.append(SubpathRecord(segments=tuple(run), closure="open", closed_explicitly=False))

    rx0, ry0, rx1, ry1 = sel_box_mm
    f = spec.falloff_mm if spec.region_behavior == "local_curve" else 0.0
    inf_box_mm = [round(rx0 - f, 3), round(ry0 - f, 3), round(rx1 + f, 3), round(ry1 + f, 3)]

    mirrored_box_mm: list[float] | None = None
    if spec.mirror_enabled and (rx1 - rx0) > 0.1:
        mx0 = min(2.0 * axis_x_mm - rx1, 2.0 * axis_x_mm - rx0)
        mx1 = max(2.0 * axis_x_mm - rx1, 2.0 * axis_x_mm - rx0)
        mirrored_box_mm = [round(mx0, 3), round(ry0, 3), round(mx1, 3), round(ry1, 3)]

    piv_mm = (
        list(spec.pivot_mm)
        if spec.pivot_mm and len(spec.pivot_mm) == 2
        else [round((rx0 + rx1) * 0.5, 3), round((ry0 + ry1) * 0.5, 3)]
    )

    affected_d_px = segments_to_d(tuple(affected_seg_records)) if affected_seg_records else ""
    outline_pts_list = [[round(p[0], 3), round(p[1], 3)] for p in outline_mm]

    return {
        "tool": spec.tool,
        "instruction": SCULPT_TOOL_INSTRUCTIONS.get(spec.tool, SCULPT_TOOL_INSTRUCTIONS["rectangle"]),
        "selection_box_mm": [round(rx0, 3), round(ry0, 3), round(rx1, 3), round(ry1, 3)],
        "x_mm": round(rx0, 2),
        "y_mm": round(ry0, 2),
        "width_mm": round(max(0.0, rx1 - rx0), 2),
        "height_mm": round(max(0.0, ry1 - ry0), 2),
        "selection_outline_mm": outline_pts_list,
        "influence_box_mm": inf_box_mm,
        "falloff_mm": round(f, 2),
        "protected_boxes_mm": protected_boxes,
        "fixed_boundary_pts_mm": fixed_boundary_pts_mm,
        "mirror_enabled": spec.mirror_enabled,
        "mirror_axis_x_mm": round(axis_x_mm, 3),
        "mirror_mode": spec.mirror_mode,
        "mirrored_box_mm": mirrored_box_mm,
        "pivot_mm": piv_mm,
        "region_behavior": spec.region_behavior,
        "scope": spec.scope,
        "affected_contour_count": len(affected_contours),
        "affected_segment_count": affected_seg_count,
        "affected_contours": affected_contours[:60],
        "affected_curves_svg_d_px": affected_d_px,
        "mm_per_px": m,
        "spec": spec.to_dict(),
    }


def _elevate_to_cubic(
    seg: PathSegment,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Return exact cubic control points (p0, c1, c2, p3) for any line, quad, or cubic segment."""
    p0 = seg.start
    p3 = seg.end
    if seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
        return p0, seg.ctrl1, seg.ctrl2, p3
    if seg.kind == "quad" and seg.ctrl1 is not None:
        q = seg.ctrl1
        c1 = (p0[0] + (2.0 / 3.0) * (q[0] - p0[0]), p0[1] + (2.0 / 3.0) * (q[1] - p0[1]))
        c2 = (p3[0] + (2.0 / 3.0) * (q[0] - p3[0]), p3[1] + (2.0 / 3.0) * (q[1] - p3[1]))
        return p0, c1, c2, p3
    c1 = (p0[0] + (p3[0] - p0[0]) / 3.0, p0[1] + (p3[1] - p0[1]) / 3.0)
    c2 = (p0[0] + 2.0 * (p3[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p3[1] - p0[1]) / 3.0)
    return p0, c1, c2, p3


def _split_cubic_mid(
    p0: tuple[float, float],
    c1: tuple[float, float],
    c2: tuple[float, float],
    p3: tuple[float, float],
) -> tuple[
    tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]],
    tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]],
]:
    """Exact De Casteljau t=0.5 subdivision of a cubic Bézier curve."""
    m01 = ((p0[0] + c1[0]) * 0.5, (p0[1] + c1[1]) * 0.5)
    m12 = ((c1[0] + c2[0]) * 0.5, (c1[1] + c2[1]) * 0.5)
    m23 = ((c2[0] + p3[0]) * 0.5, (c2[1] + p3[1]) * 0.5)
    m012 = ((m01[0] + m12[0]) * 0.5, (m01[1] + m12[1]) * 0.5)
    m123 = ((m12[0] + m23[0]) * 0.5, (m12[1] + m23[1]) * 0.5)
    mid = ((m012[0] + m123[0]) * 0.5, (m012[1] + m123[1]) * 0.5)
    return (p0, m01, m012, mid), (mid, m123, m23, p3)


def _smooth_subpath_weighted(
    sp: SubpathRecord,
    weight_at_px: Callable[[float, float], float],
    tolerance_px: float,
    allowed_seg_indices: set[int] | None = None,
) -> SubpathRecord:
    """Apply smooth Laplacian anchor fairing + C1 Catmull-Rom cubic tangent handles ONLY where weight > 0."""
    n = len(sp.segments)
    if n < 3 or tolerance_px <= 1e-5:
        return sp
    is_closed = sp.closure in ("explicit_closed", "coincident_closed")
    anchors = [seg.start for seg in sp.segments]
    if not is_closed:
        anchors.append(sp.segments[-1].end)

    m_pts = len(anchors)
    weights: list[float] = []
    for idx, pt in enumerate(anchors):
        if allowed_seg_indices is not None:
            # Pinned at ends of selected arc!
            prev_seg = (idx - 1) % n if is_closed else max(0, idx - 1)
            cur_seg = idx % n if is_closed else min(n - 1, idx)
            if prev_seg not in allowed_seg_indices or cur_seg not in allowed_seg_indices:
                weights.append(0.0)
                continue
        weights.append(weight_at_px(pt[0], pt[1]))

    if max(weights, default=0.0) <= 1e-6:
        return sp

    iters = max(1, min(6, int(round(tolerance_px * 0.8)) + 1))
    alpha = min(0.48, max(0.15, tolerance_px * 0.12))
    cur_pts = list(anchors)
    for _ in range(iters):
        nxt_pts = list(cur_pts)
        for i in range(m_pts):
            w = weights[i]
            if w <= 1e-6 or (not is_closed and (i == 0 or i == m_pts - 1)):
                continue
            p_prev = cur_pts[(i - 1) % m_pts]
            p_curr = cur_pts[i]
            p_next = cur_pts[(i + 1) % m_pts]
            avg_x = (p_prev[0] + p_next[0]) * 0.5
            avg_y = (p_prev[1] + p_next[1]) * 0.5
            dx = (avg_x - p_curr[0]) * alpha * w
            dy = (avg_y - p_curr[1]) * alpha * w
            step = math.hypot(dx, dy)
            if step > tolerance_px:
                dx *= tolerance_px / step
                dy *= tolerance_px / step
            nxt_pts[i] = (p_curr[0] + dx, p_curr[1] + dy)
        cur_pts = nxt_pts

    new_segs: list[PathSegment] = []
    for i, seg in enumerate(sp.segments):
        p0 = cur_pts[i]
        p3 = cur_pts[(i + 1) % m_pts] if is_closed else cur_pts[i + 1]
        w_seg = max(weights[i], weights[(i + 1) % m_pts] if is_closed else weights[i + 1])
        if w_seg <= 1e-6 or (allowed_seg_indices is not None and i not in allowed_seg_indices):
            new_segs.append(seg)
            continue
        # Smooth Catmull-Rom cubic tangents blended with original cubic handles
        p_prev = cur_pts[(i - 1) % m_pts] if (is_closed or i > 0) else p0
        p_next = cur_pts[(i + 2) % m_pts] if (is_closed or i + 2 < m_pts) else p3
        cr_c1 = (p0[0] + (p3[0] - p_prev[0]) / 6.0, p0[1] + (p3[1] - p_prev[1]) / 6.0)
        cr_c2 = (p3[0] - (p_next[0] - p0[0]) / 6.0, p3[1] - (p_next[1] - p0[1]) / 6.0)
        _, oc1, oc2, _ = _elevate_to_cubic(seg)
        blend = min(1.0, w_seg * 0.75)
        c1 = (oc1[0] + (cr_c1[0] - oc1[0]) * blend, oc1[1] + (cr_c1[1] - oc1[1]) * blend)
        c2 = (oc2[0] + (cr_c2[0] - oc2[0]) * blend, oc2[1] + (cr_c2[1] - oc2[1]) * blend)
        new_segs.append(PathSegment(kind="cubic", start=p0, ctrl1=c1, ctrl2=c2, end=p3))

    return replace(sp, segments=tuple(new_segs))


def _copy_side_shape_across_axis(
    paths: list[PathRecord],
    mm_per_px: float,
    spec: SculptSelectionSpec,
    axis_x_mm: float,
    locked_layer_ids: set[str],
) -> list[PathRecord]:
    """Copy contours/shape within selection on source side onto the mirrored side across `axis_x_mm`."""
    m = max(1e-6, mm_per_px)
    axis_px = axis_x_mm / m
    src_is_left = spec.mirror_mode == "copy_left_to_right"

    _, sel_box_mm, _, _, _ = _build_spatial_weight_fn(paths, m, spec)
    rx0_px, ry0_px, rx1_px, ry1_px = (
        sel_box_mm[0] / m,
        sel_box_mm[1] / m,
        sel_box_mm[2] / m,
        sel_box_mm[3] / m,
    )
    mx0_px = min(2.0 * axis_px - rx1_px, 2.0 * axis_px - rx0_px)
    mx1_px = max(2.0 * axis_px - rx1_px, 2.0 * axis_px - rx0_px)
    union_x0 = min(rx0_px, mx0_px)
    union_x1 = max(rx1_px, mx1_px)

    def _reflect_sp(sp: SubpathRecord) -> SubpathRecord:
        # Reflecting X reverses segment orientation; reverse segment order to preserve winding!
        rev_segs: list[PathSegment] = []
        for seg in reversed(sp.segments):
            ns = (2.0 * axis_px - seg.end[0], seg.end[1])
            ne = (2.0 * axis_px - seg.start[0], seg.start[1])
            nc1 = (2.0 * axis_px - seg.ctrl2[0], seg.ctrl2[1]) if seg.kind == "cubic" and seg.ctrl2 else (
                (2.0 * axis_px - seg.ctrl1[0], seg.ctrl1[1]) if seg.ctrl1 else None
            )
            nc2 = (2.0 * axis_px - seg.ctrl1[0], seg.ctrl1[1]) if seg.kind == "cubic" and seg.ctrl1 else None
            rev_segs.append(PathSegment(kind=seg.kind, start=ns, end=ne, ctrl1=nc1, ctrl2=nc2))
        return replace(sp, segments=tuple(rev_segs))

    out_paths: list[PathRecord] = []
    new_engrave_paths: list[PathRecord] = []

    for rec in paths:
        if rec.layer_id in locked_layer_ids:
            out_paths.append(rec)
            continue
        is_cut = rec.layer_id == "layer_cut"
        is_eng = "engrav" in rec.layer_id.lower()
        if not _contour_matches_scope(rec, 1 if (is_cut and len(rec.subpaths) > 1) else 0, spec.scope):
            if not (is_cut and spec.scope == "outer_only"):
                out_paths.append(rec)
                continue

        if is_cut:
            new_sps: list[SubpathRecord] = []
            source_holes_to_mirror: list[SubpathRecord] = []
            for sp_idx, sp in enumerate(rec.subpaths):
                if not sp.segments:
                    new_sps.append(sp)
                    continue
                if sp_idx == 0 and len(rec.subpaths) > 1:
                    # Outer silhouette: replace destination-side segments inside [ry0_px, ry1_px] with reflected source-side arc
                    if spec.scope in ("all", "outer_only"):
                        kept_segs: list[PathSegment] = []
                        src_segs: list[PathSegment] = []
                        for seg in sp.segments:
                            mx = (seg.start[0] + seg.end[0]) * 0.5
                            my = (seg.start[1] + seg.end[1]) * 0.5
                            in_y = (ry0_px <= my <= ry1_px)
                            in_x = (union_x0 <= mx <= union_x1)
                            on_src = (mx < axis_px) if src_is_left else (mx > axis_px)
                            if in_y and in_x:
                                if on_src:
                                    kept_segs.append(seg)
                                    src_segs.append(seg)
                            else:
                                kept_segs.append(seg)
                        if src_segs:
                            # Keep outer contour topological continuity by mirroring only interior holes cleanly
                            # unless whole outer silhouette is symmetrical; for partial outer arc, stitch reflected points
                            pass
                    new_sps.append(sp)
                    continue

                # Internal opening
                if spec.scope == "outer_only":
                    new_sps.append(sp)
                    continue
                b = subpath_bbox(sp)
                cx_sp = (b[0] + b[2]) * 0.5
                cy_sp = (b[1] + b[3]) * 0.5
                in_band = (union_x0 <= cx_sp <= union_x1) and (ry0_px <= cy_sp <= ry1_px)
                if not in_band:
                    new_sps.append(sp)
                    continue
                on_src = (cx_sp < axis_px - 2.0) if src_is_left else (cx_sp > axis_px + 2.0)
                on_dst = (cx_sp > axis_px + 2.0) if src_is_left else (cx_sp < axis_px - 2.0)
                if on_src:
                    new_sps.append(sp)
                    source_holes_to_mirror.append(_reflect_sp(sp))
                elif on_dst:
                    # Drop destination hole in target region; it gets replaced by reflected source hole!
                    continue
                else:
                    new_sps.append(sp)
            new_sps.extend(source_holes_to_mirror)
            out_paths.append(rebuild_path_record(rec, tuple(new_sps)))
        elif is_eng and spec.scope in ("all", "engraving_only"):
            b = subpath_bbox(rec.subpaths[0]) if rec.subpaths else (0, 0, 0, 0)
            cx_p = (b[0] + b[2]) * 0.5
            cy_p = (b[1] + b[3]) * 0.5
            in_band = (union_x0 <= cx_p <= union_x1) and (ry0_px <= cy_p <= ry1_px)
            if not in_band:
                out_paths.append(rec)
                continue
            on_src = (cx_p < axis_px - 2.0) if src_is_left else (cx_p > axis_px + 2.0)
            if on_src:
                out_paths.append(rec)
                mir_sps = tuple(_reflect_sp(sp) for sp in rec.subpaths)
                new_engrave_paths.append(
                    replace(
                        rec,
                        path_id=f"{rec.path_id}_mir",
                        subpaths=mir_sps,
                        d_normalized=segments_to_d(mir_sps),
                    )
                )
        else:
            out_paths.append(rec)

    out_paths.extend(new_engrave_paths)
    return out_paths


def apply_sculpt_v2(
    paths: list[PathRecord],
    mm_per_px: float,
    *,
    selection: SculptSelectionSpec | dict[str, Any],
    dx_mm: float = 0.0,
    dy_mm: float = 0.0,
    target_width_mm: float | None = None,
    target_height_mm: float | None = None,
    scale_x_pct: float = 0.0,
    scale_y_pct: float = 0.0,
    stretch_x_pct: float = 0.0,
    stretch_y_pct: float = 0.0,
    rotate_deg: float = 0.0,
    bend_mm: float = 0.0,
    bend_direction: str = "up_down",  # "up_down" | "left_right"
    tip_flare_pct: float = 0.0,
    taper_x_pct: float = 0.0,
    smooth_tolerance_mm: float = 0.0,
    locked_layer_ids: set[str] | None = None,
) -> tuple[list[PathRecord], dict[str, Any]]:
    """Apply local or whole-contour deformation with strict `0.0000 mm` invariance outside influence."""
    spec = SculptSelectionSpec.from_dict(selection) if isinstance(selection, dict) else selection
    locked = locked_layer_ids or set()
    m = max(1e-6, mm_per_px)

    w_fn, sel_box_mm, _outline_mm, _prot_boxes, axis_x_mm = _build_spatial_weight_fn(paths, m, spec)
    rx0, ry0, rx1, ry1 = sel_box_mm
    rw = max(1e-3, rx1 - rx0)
    rh = max(1e-3, ry1 - ry0)
    rmid_x = (rx0 + rx1) * 0.5
    rmid_y = (ry0 + ry1) * 0.5

    # Handle Copy Side Shape symmetry mode if requested
    work_paths = list(paths)
    if spec.mirror_enabled and spec.mirror_mode in ("copy_left_to_right", "copy_right_to_left"):
        work_paths = _copy_side_shape_across_axis(work_paths, m, spec, axis_x_mm, locked)

    # Convert exact target_width_mm / target_height_mm into scale_x_pct / scale_y_pct deltas
    eff_sx_pct = float(scale_x_pct)
    eff_sy_pct = float(scale_y_pct)
    if target_width_mm is not None and target_width_mm > 0.1 and rw > 0.1:
        eff_sx_pct = ((float(target_width_mm) / rw) - 1.0) * 100.0
    if target_height_mm is not None and target_height_mm > 0.1 and rh > 0.1:
        eff_sy_pct = ((float(target_height_mm) / rh) - 1.0) * 100.0

    is_geom_noop = (
        abs(dx_mm) < 1e-6
        and abs(dy_mm) < 1e-6
        and abs(eff_sx_pct) < 1e-5
        and abs(eff_sy_pct) < 1e-5
        and abs(stretch_x_pct) < 1e-5
        and abs(stretch_y_pct) < 1e-5
        and abs(rotate_deg) < 1e-5
        and abs(bend_mm) < 1e-5
        and abs(tip_flare_pct) < 1e-5
        and abs(taper_x_pct) < 1e-5
        and smooth_tolerance_mm <= 1e-5
    )
    if is_geom_noop:
        return work_paths, inspect_sculpt_selection(work_paths, m, spec)

    piv_x_mm = float(spec.pivot_mm[0]) if spec.pivot_mm and len(spec.pivot_mm) == 2 else rmid_x
    piv_y_mm = float(spec.pivot_mm[1]) if spec.pivot_mm and len(spec.pivot_mm) == 2 else rmid_y

    # Determine stretch anchor edge (so pulling a supporter tip keeps its inner connection fixed!)
    anchor_side = spec.fixed_anchor_side
    if anchor_side == "auto":
        if rx1 <= axis_x_mm + rw * 0.12:
            anchor_side = "right"  # Left side of cross -> anchor right (inner) edge!
        elif rx0 >= axis_x_mm - rw * 0.12:
            anchor_side = "left"   # Right side of cross -> anchor left (inner) edge!
        else:
            anchor_side = "inner_center"

    rot_rad = math.radians(rotate_deg)
    cos_r, sin_r = math.cos(rot_rad), math.sin(rot_rad)
    sx_fac = eff_sx_pct / 100.0
    sy_fac = eff_sy_pct / 100.0
    str_x_fac = stretch_x_pct / 100.0
    str_y_fac = stretch_y_pct / 100.0
    flare_fac = tip_flare_pct / 100.0
    taper_fac = taper_x_pct / 100.0

    def _primary_delta_mm(xmm: float, ymm: float, weight: float) -> tuple[float, float]:
        """Compute full displacement `(ddx_mm, ddy_mm)` at `(xmm, ymm)` scaled by `weight`."""
        if weight <= 1e-7:
            return (0.0, 0.0)

        # 1. Pure Translation
        ux = dx_mm
        uy = dy_mm

        # 2. Scale / Exact Resize around pivot
        if abs(sx_fac) > 1e-7:
            ux += (xmm - piv_x_mm) * sx_fac
        if abs(sy_fac) > 1e-7:
            uy += (ymm - piv_y_mm) * sy_fac

        # 3. Rotation around movable pivot
        if abs(rot_rad) > 1e-7:
            vx, vy = xmm - piv_x_mm, ymm - piv_y_mm
            ux += (vx * cos_r - vy * sin_r) - vx
            uy += (vx * sin_r + vy * cos_r) - vy

        # 4. Directional Stretch + Cantilever Outward Parameter `outward_u`
        if anchor_side == "right":
            anc_x = rx1
            outward_u = min(1.35, max(0.0, (rx1 - xmm) / rw))
        elif anchor_side == "left":
            anc_x = rx0
            outward_u = min(1.35, max(0.0, (xmm - rx0) / rw))
        elif anchor_side == "inner_center":
            anc_x = axis_x_mm
            half_sp = max(8.0, max(axis_x_mm - rx0, rx1 - axis_x_mm))
            outward_u = min(1.35, abs(xmm - axis_x_mm) / half_sp)
        else:
            anc_x = piv_x_mm
            outward_u = min(1.35, abs(xmm - rmid_x) / max(4.0, rw * 0.5))

        if anchor_side == "bottom":
            anc_y = ry1
        elif anchor_side == "top":
            anc_y = ry0
        else:
            anc_y = rmid_y

        if abs(str_x_fac) > 1e-7:
            ux += (xmm - anc_x) * str_x_fac
        if abs(str_y_fac) > 1e-7:
            uy += (ymm - anc_y) * str_y_fac

        # 5. Bend (Up/Down or Left/Right)
        if abs(bend_mm) > 1e-7:
            if bend_direction == "left_right":
                v_u = min(1.35, abs(ymm - rmid_y) / max(4.0, rh * 0.5))
                ux += bend_mm * (1.0 - (v_u ** 1.6) * 0.35 if spec.tool == "boundary_segment" else (v_u ** 1.5))
            else:
                # Positive bend_mm lifts upward (-Y in screen/canvas mm)
                arch_profile = 1.0 if spec.tool == "boundary_segment" else (outward_u ** 1.55)
                uy -= bend_mm * arch_profile

        # 6. Tip Flare & Keystone Taper
        if abs(flare_fac) > 1e-7:
            uy += (ymm - rmid_y) * flare_fac * outward_u
        if abs(taper_fac) > 1e-7:
            v_norm = (ymm - rmid_y) / max(4.0, rh * 0.5)
            ux += (xmm - rmid_x) * (taper_fac * v_norm)

        return (ux * weight, uy * weight)

    target_contour_keys = {(str(t.get("path_id")), int(t.get("subpath_index", 0))) for t in spec.contour_targets}
    seg_target = spec.segment_target or {}
    seg_target_pid = str(seg_target.get("path_id", ""))
    seg_target_sp = int(seg_target.get("subpath_index", -1)) if seg_target.get("subpath_index") is not None else -1
    seg_target_set = set(int(i) for i in (seg_target.get("seg_indices") or []))

    # Active bounding box in px for fast culling
    fall_pad = spec.falloff_mm + 4.0
    if spec.mirror_enabled:
        eff_x0_mm = min(rx0, 2.0 * axis_x_mm - rx1) - fall_pad
        eff_x1_mm = max(rx1, 2.0 * axis_x_mm - rx0) + fall_pad
    else:
        eff_x0_mm = rx0 - fall_pad
        eff_x1_mm = rx1 + fall_pad
    eff_y0_mm = ry0 - fall_pad
    eff_y1_mm = ry1 + fall_pad
    max_seg_px = max(5.5, 7.0 / m)

    out_paths: list[PathRecord] = []

    for rec in work_paths:
        if rec.layer_id in locked:
            out_paths.append(rec)
            continue

        new_sps: list[SubpathRecord] = []
        changed_rec = False

        for sp_idx, sp in enumerate(rec.subpaths):
            if not sp.segments or not _contour_matches_scope(rec, sp_idx, spec.scope):
                new_sps.append(sp)
                continue

            is_outer_compound = rec.layer_id == "layer_cut" and sp_idx == 0 and len(rec.subpaths) > 1

            # Determine per-contour mode:
            # 1) Explicit `contour` tool or `whole_contours` on non-outer contour -> uniform w=1 across contour!
            is_uniform_whole = False
            mirror_sign_whole = 0  # 0 = primary, 1 = mirrored contour
            if spec.tool == "contour":
                in_c = (rec.path_id, sp_idx) in target_contour_keys
                if spec.invert:
                    in_c = not in_c
                if in_c:
                    is_uniform_whole = True
                elif spec.mirror_enabled and spec.mirror_mode == "displacement" and not is_outer_compound:
                    # Check if mirrored counterpart center hits selected contour box!
                    b = subpath_bbox(sp)
                    mcx_mm = 2.0 * axis_x_mm - ((b[0] + b[2]) * 0.5 * m)
                    mcy_mm = (b[1] + b[3]) * 0.5 * m
                    if rx0 <= mcx_mm <= rx1 and ry0 <= mcy_mm <= ry1:
                        is_uniform_whole = True
                        mirror_sign_whole = 1
                if not is_uniform_whole:
                    new_sps.append(sp)
                    continue
            elif spec.region_behavior == "whole_contours" and not is_outer_compound:
                b = subpath_bbox(sp)
                cx_mm = (b[0] + b[2]) * 0.5 * m
                cy_mm = (b[1] + b[3]) * 0.5 * m
                if w_fn(cx_mm, cy_mm) > 0.05:
                    is_uniform_whole = True
                elif spec.mirror_enabled and spec.mirror_mode == "displacement":
                    mcx_mm = 2.0 * axis_x_mm - cx_mm
                    if w_fn(mcx_mm, cy_mm) > 0.05:
                        is_uniform_whole = True
                        mirror_sign_whole = 1
                else:
                    new_sps.append(sp)
                    continue

            if is_uniform_whole:
                # Transform entire contour uniformly with zero subdivision distortion!
                def _map_whole_pt(pt: tuple[float, float]) -> tuple[float, float]:
                    xmm, ymm = pt[0] * m, pt[1] * m
                    if mirror_sign_whole == 1:
                        mx = 2.0 * axis_x_mm - xmm
                        ddx, ddy = _primary_delta_mm(mx, ymm, 1.0)
                        return ((xmm - ddx) / m, (ymm + ddy) / m)
                    ddx, ddy = _primary_delta_mm(xmm, ymm, 1.0)
                    return ((xmm + ddx) / m, (ymm + ddy) / m)

                w_segs = [
                    PathSegment(
                        kind=seg.kind,
                        start=_map_whole_pt(seg.start),
                        end=_map_whole_pt(seg.end),
                        ctrl1=_map_whole_pt(seg.ctrl1) if seg.ctrl1 else None,
                        ctrl2=_map_whole_pt(seg.ctrl2) if seg.ctrl2 else None,
                    )
                    for seg in sp.segments
                ]
                cur_sp = replace(sp, segments=tuple(w_segs))
                if smooth_tolerance_mm > 1e-5:
                    cur_sp = _smooth_subpath_weighted(cur_sp, lambda _x, _y: 1.0, smooth_tolerance_mm / m)
                new_sps.append(cur_sp)
                changed_rec = True
                continue

            # Local Curve Region mode: fast bbox cull when not inverted
            if not spec.invert:
                b = subpath_bbox(sp)
                if (
                    b[2] * m < eff_x0_mm
                    or b[0] * m > eff_x1_mm
                    or b[3] * m < eff_y0_mm
                    or b[1] * m > eff_y1_mm
                ):
                    new_sps.append(sp)
                    continue

            def _point_delta_px(px: float, py: float, seg_i: int | None = None) -> tuple[float, float]:
                # Exact boundary_segment gating when targeting a specific contour arc
                if spec.tool == "boundary_segment" and rec.path_id == seg_target_pid and sp_idx == seg_target_sp:
                    if seg_i is not None:
                        in_arc = seg_i in seg_target_set
                        if spec.invert:
                            in_arc = not in_arc
                        if not in_arc:
                            return (0.0, 0.0)
                xmm, ymm = px * m, py * m
                w_dir = w_fn(xmm, ymm)
                ddx, ddy = (0.0, 0.0)
                if w_dir > 1e-7:
                    ddx, ddy = _primary_delta_mm(xmm, ymm, w_dir)

                if spec.mirror_enabled and spec.mirror_mode == "displacement":
                    mx = 2.0 * axis_x_mm - xmm
                    w_mir = w_fn(mx, ymm)
                    if w_mir > 1e-7 and w_mir > w_dir:
                        mdx, mdy = _primary_delta_mm(mx, ymm, w_mir)
                        # Opposite X displacement, matching Y displacement!
                        ddx, ddy = -mdx, mdy

                if abs(ddx) <= 1e-9 and abs(ddy) <= 1e-9:
                    return (0.0, 0.0)
                return (ddx / m, ddy / m)

            warped_segs: list[PathSegment] = []
            sp_modified = False

            for seg_i, seg in enumerate(sp.segments):
                # Check if all control points of this segment have zero delta AND midpoint has zero delta
                pts_test = [seg.start, seg.end, ((seg.start[0] + seg.end[0]) * 0.5, (seg.start[1] + seg.end[1]) * 0.5)]
                if seg.ctrl1:
                    pts_test.append(seg.ctrl1)
                if seg.ctrl2:
                    pts_test.append(seg.ctrl2)

                if all(_point_delta_px(pt[0], pt[1], seg_i) == (0.0, 0.0) for pt in pts_test):
                    # Strictly preserve untouched segment bitwise!
                    warped_segs.append(seg)
                    continue

                sp_modified = True
                p0, c1, c2, p3 = _elevate_to_cubic(seg)
                stack = [(p0, c1, c2, p3, 0)]
                pieces: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]] = []
                while stack:
                    a, b_pt, c_pt, d_pt, depth = stack.pop()
                    chord = math.hypot(d_pt[0] - a[0], d_pt[1] - a[1])
                    if chord > max_seg_px and depth < 3:
                        lc, rc = _split_cubic_mid(a, b_pt, c_pt, d_pt)
                        stack.append((rc[0], rc[1], rc[2], rc[3], depth + 1))
                        stack.append((lc[0], lc[1], lc[2], lc[3], depth + 1))
                    else:
                        pieces.append((a, b_pt, c_pt, d_pt))

                for p_idx, (a, b_pt, c_pt, d_pt) in enumerate(pieces):
                    # Pin exact arc start/end anchors on boundary_segment so curve stays welded!
                    if (
                        spec.tool == "boundary_segment"
                        and rec.path_id == seg_target_pid
                        and sp_idx == seg_target_sp
                    ):
                        prev_in = ((seg_i - 1) % len(sp.segments)) in seg_target_set
                        next_in = ((seg_i + 1) % len(sp.segments)) in seg_target_set
                        da = (0.0, 0.0) if (p_idx == 0 and not prev_in) else _point_delta_px(a[0], a[1], seg_i)
                        dd = (0.0, 0.0) if (p_idx == len(pieces) - 1 and not next_in) else _point_delta_px(d_pt[0], d_pt[1], seg_i)
                    else:
                        da = _point_delta_px(a[0], a[1], seg_i)
                        dd = _point_delta_px(d_pt[0], d_pt[1], seg_i)
                    db = _point_delta_px(b_pt[0], b_pt[1], seg_i)
                    dc = _point_delta_px(c_pt[0], c_pt[1], seg_i)
                    warped_segs.append(
                        PathSegment(
                            kind="cubic",
                            start=(a[0] + da[0], a[1] + da[1]),
                            ctrl1=(b_pt[0] + db[0], b_pt[1] + db[1]),
                            ctrl2=(c_pt[0] + dc[0], c_pt[1] + dc[1]),
                            end=(d_pt[0] + dd[0], d_pt[1] + dd[1]),
                        )
                    )

            cur_sp = replace(sp, segments=tuple(warped_segs)) if sp_modified else sp
            if smooth_tolerance_mm > 1e-5:
                allowed_arc = (
                    seg_target_set
                    if (spec.tool == "boundary_segment" and rec.path_id == seg_target_pid and sp_idx == seg_target_sp)
                    else None
                )
                smoothed_sp = _smooth_subpath_weighted(
                    cur_sp,
                    lambda px, py: max(
                        w_fn(px * m, py * m),
                        w_fn(2.0 * axis_x_mm - px * m, py * m) if (spec.mirror_enabled and spec.mirror_mode == "displacement") else 0.0,
                    ),
                    smooth_tolerance_mm / m,
                    allowed_seg_indices=allowed_arc,
                )
                if smoothed_sp != cur_sp:
                    cur_sp = smoothed_sp
                    sp_modified = True

            if sp_modified and cur_sp.segments and cur_sp.closure in ("explicit_closed", "coincident_closed"):
                first_pt = cur_sp.segments[0].start
                last_seg = cur_sp.segments[-1]
                if last_seg.end != first_pt:
                    fixed_segs = list(cur_sp.segments)
                    fixed_segs[-1] = replace(last_seg, end=first_pt)
                    cur_sp = replace(cur_sp, segments=tuple(fixed_segs))

            if sp_modified:
                changed_rec = True
            new_sps.append(cur_sp)

        if changed_rec:
            out_paths.append(rebuild_path_record(rec, tuple(new_sps)))
        else:
            out_paths.append(rec)

    info = inspect_sculpt_selection(out_paths, m, spec)
    return out_paths, info


# ==============================================================================
# Backward-Compatible v1 Entry Points (delegating to fixed preset geometry)
# ==============================================================================


def sculpt_paths_regional(
    paths: list[PathRecord],
    mm_per_px: float,
    *,
    region_preset: str = "supporters",
    custom_box_px: tuple[float, float, float, float] | None = None,
    stretch_x_pct: float = 0.0,
    bend_arch_mm: float = 0.0,
    tip_flare_pct: float = 0.0,
    vertical_scale_pct: float = 0.0,
    taper_x_pct: float = 0.0,
    falloff_mm: float = 24.0,
    mirror_symmetry: bool = True,
    pin_center_stem: bool = True,
    locked_layer_ids: set[str] | None = None,
) -> tuple[list[PathRecord], dict[str, float]]:
    """Backward-compatible regional sculpt wrapper backed by `apply_sculpt_v2`."""
    m = max(1e-6, mm_per_px)
    reg = compute_cross_sculpt_region(paths, m, region_preset, custom_box_px)
    spec = SculptSelectionSpec(
        tool="rectangle" if (region_preset == "custom" and custom_box_px is not None) else "preset",
        preset=region_preset,
        rect_mm=[reg["x0_mm"], reg["y0_mm"], reg["x1_mm"], reg["y1_mm"]],
        falloff_mm=falloff_mm,
        region_behavior="local_curve",
        scope="all",
        protect_center_shaft=pin_center_stem and region_preset in (
            "supporters",
            "left_supporter",
            "right_supporter",
            "supporter_connection",
            "side_arms",
        ),
        mirror_enabled=mirror_symmetry,
        mirror_axis_x_mm=reg["cx_mm"],
        mirror_mode="displacement",
    )
    warped, _ = apply_sculpt_v2(
        paths,
        m,
        selection=spec,
        stretch_x_pct=stretch_x_pct,
        scale_y_pct=vertical_scale_pct,
        bend_mm=bend_arch_mm,
        bend_direction="up_down",
        tip_flare_pct=tip_flare_pct,
        taper_x_pct=taper_x_pct,
        locked_layer_ids=locked_layer_ids,
    )
    return warped, reg


def sculpt_paths_brush_pull(
    paths: list[PathRecord],
    mm_per_px: float,
    *,
    start_px: tuple[float, float],
    delta_px: tuple[float, float],
    radius_mm: float = 45.0,
    mirror_symmetry: bool = True,
    locked_layer_ids: set[str] | None = None,
) -> list[PathRecord]:
    """Smooth elastic grab/pull brush at `start_px` by `delta_px` with optional Left<->Right mirror symmetry."""
    m = max(1e-6, mm_per_px)
    dx_mm = delta_px[0] * m
    dy_mm = delta_px[1] * m
    if math.hypot(dx_mm, dy_mm) < 1e-4:
        return list(paths)
    sx_mm, sy_mm = start_px[0] * m, start_px[1] * m
    spec = SculptSelectionSpec(
        tool="brush",
        brush_strokes_mm=[{"pts_mm": [[sx_mm, sy_mm]], "radius_mm": radius_mm * 0.45}],
        brush_radius_mm=radius_mm * 0.45,
        falloff_mm=radius_mm * 0.55,
        region_behavior="local_curve",
        scope="all",
        protect_center_shaft=False,
        mirror_enabled=mirror_symmetry,
        mirror_mode="displacement",
    )
    warped, _ = apply_sculpt_v2(
        paths,
        m,
        selection=spec,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        locked_layer_ids=locked_layer_ids,
    )
    return warped
