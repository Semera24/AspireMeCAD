"""2D/2.5D Toolpath generation engine with cutter radius compensation, tabs, swept corridors, and multi-pass profiling.

Generates machine-ready toolpaths from VectorDocument geometry:
- Profile inside (cutouts) with cutter radius compensation (r = D / 2)
- Profile outside (perimeter) with cutter radius compensation and hold-down tabs
- Engraving & V-carving (shallow grooving along paths or pocket clearance)
- Multi-pass Z stepdowns with ramp/lead-in entry
- Visual swept cutter corridor generation and tool-reach conflict auditing
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from cnc_vector_studio.domain.models import (
    CamJobSettings,
    CamOperationConfig,
    LayerRecord,
    MachineProfile,
    PathRecord,
    SubpathRecord,
    ToolDefinition,
    VectorDocument,
    get_default_cross_cam_operations,
    get_standard_tool_library,
)
from cnc_vector_studio.geometry.path_edit import (
    _subpath_anchor_points,
    check_opening_cutter_clearance,
    subpath_bbox,
    subpath_signed_area,
)


@dataclass
class ToolpathMove:
    """Individual CNC motion command."""

    move_type: Literal["G0", "G1", "G2", "G3", "G4"]
    x: float
    y: float
    z: float
    i: float | None = None
    j: float | None = None
    feed_rate: float | None = None
    comment: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "type": self.move_type,
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "z": round(self.z, 3),
        }
        if self.i is not None:
            d["i"] = round(self.i, 3)
        if self.j is not None:
            d["j"] = round(self.j, 3)
        if self.feed_rate is not None:
            d["f"] = round(self.feed_rate, 1)
        if self.comment:
            d["comment"] = self.comment
        return d


@dataclass
class HoldDownTab:
    """A retained wood bridge left on the perimeter cut to secure the workpiece."""

    x: float
    y: float
    width_mm: float = 8.0
    height_mm: float = 3.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "width_mm": round(self.width_mm, 2),
            "height_mm": round(self.height_mm, 2),
        }


@dataclass
class MachiningOperation:
    """Setup parameters for a specific CNC machining operation."""

    operation_id: str
    name: str
    operation_type: Literal["profile_inside", "profile_outside", "engrave_vcarve", "engrave_follow", "engrave_pocket", "finishing_inside", "pocket_clearing", "perimeter", "cutout", "engrave"]
    tool: ToolDefinition
    target_depth_mm: float
    stepdown_mm: float
    stepover_mm: float = 1.0
    feed_cut_mm_min: float = 1800.0
    feed_plunge_mm_min: float = 350.0
    feed_ramp_mm_min: float = 600.0
    spindle_rpm: int = 18000
    cut_direction: Literal["climb", "conventional"] = "climb"
    lead_in_type: Literal["ramp", "plunge", "spiral"] = "ramp"
    tabs_enabled: bool = False
    tab_count: int = 4
    tab_width_mm: float = 8.0
    tab_height_mm: float = 3.5
    through_cut_allowance_mm: float = 0.2
    spoilboard_allowance_mm: float = 0.5
    layer_ids: tuple[str, ...] = ("layer_cut",)
    safe_z_mm: float = 10.0
    clearance_z_mm: float = 5.0
    retract_z_mm: float = 3.0
    z_zero_reference: Literal["stock_top", "spoilboard"] = "stock_top"


@dataclass
class OperationToolpath:
    """Computed toolpath for a machining operation."""

    operation: MachiningOperation
    moves: list[ToolpathMove]
    total_cut_length_mm: float
    total_rapid_length_mm: float
    pass_count: int
    estimated_time_minutes: float
    tabs_placed: list[HoldDownTab] = field(default_factory=list)
    inaccessible_cutouts: list[int] = field(default_factory=list)
    inaccessible_cutouts_detail: list[dict[str, Any]] = field(default_factory=list)
    swept_corridors: list[list[tuple[float, float]]] = field(default_factory=list)
    entry_points: list[tuple[float, float, float]] = field(default_factory=list)
    tool_reach_conflict: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation.operation_id,
            "operation_name": self.operation.name,
            "operation_type": self.operation.operation_type,
            "tool_id": self.operation.tool.tool_id,
            "tool_name": self.operation.tool.name,
            "tool_diameter_mm": self.operation.tool.diameter_mm,
            "tool_flute_length_mm": self.operation.tool.cutting_length_mm,
            "tool_reach_mm": self.operation.tool.overall_reach_mm,
            "target_depth_mm": round(self.operation.target_depth_mm, 2),
            "stepdown_mm": round(self.operation.stepdown_mm, 2),
            "feed_cut_mm_min": round(self.operation.feed_cut_mm_min, 1),
            "feed_plunge_mm_min": round(self.operation.feed_plunge_mm_min, 1),
            "spindle_rpm": self.operation.spindle_rpm,
            "lead_in_type": self.operation.lead_in_type,
            "pass_count": self.pass_count,
            "total_cut_length_mm": round(self.total_cut_length_mm, 2),
            "total_rapid_length_mm": round(self.total_rapid_length_mm, 2),
            "estimated_time_minutes": round(self.estimated_time_minutes, 2),
            "moves_count": len(self.moves),
            "tabs_count": len(self.tabs_placed),
            "tabs_placed": [t.to_dict() for t in self.tabs_placed],
            "inaccessible_cutouts": self.inaccessible_cutouts,
            "inaccessible_cutouts_detail": self.inaccessible_cutouts_detail,
            "tool_reach_conflict": self.tool_reach_conflict,
            "entry_points": [[round(c, 3) for c in pt] for pt in self.entry_points],
            "warnings": self.warnings,
        }


@dataclass
class CAMJob:
    """Complete multi-operation CNC program specification."""

    job_name: str
    machine_profile: MachineProfile
    stock_dimensions_mm: tuple[float, float, float]
    operations: list[OperationToolpath]
    total_machining_time_minutes: float
    bounding_box_mm: dict[str, float]
    warnings: list[str] = field(default_factory=list)
    tool_reach_audit: list[dict[str, Any]] = field(default_factory=list)
    release_state: str = "draft"
    toolpath_revision: int = 1
    is_toolpath_stale: bool = False
    is_verified_for_production: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": self.job_name,
            "machine_profile": {
                "controller": self.machine_profile.controller_type,
                "postprocessor": self.machine_profile.postprocessor,
                "stock_thickness_mm": self.machine_profile.stock_thickness_mm,
                "work_zero": self.machine_profile.work_zero_location,
                "z_zero_reference": getattr(self.machine_profile, "z_zero_reference", "stock_top"),
                "travel_x_mm": self.machine_profile.travel_x_mm,
                "travel_y_mm": self.machine_profile.travel_y_mm,
                "travel_z_mm": self.machine_profile.travel_z_mm,
                "safe_z_clearance_mm": self.machine_profile.safe_z_clearance_mm,
            },
            "stock_dimensions_mm": list(self.stock_dimensions_mm),
            "stock_thickness_mm": self.stock_dimensions_mm[2] if len(self.stock_dimensions_mm) > 2 else 24.0,
            "total_operations": len(self.operations),
            "total_machining_time_minutes": round(self.total_machining_time_minutes, 2),
            "bounding_box_mm": self.bounding_box_mm,
            "operations": [op.to_dict() for op in self.operations],
            "tool_reach_audit": self.tool_reach_audit,
            "release_state": self.release_state,
            "toolpath_revision": self.toolpath_revision,
            "is_toolpath_stale": self.is_toolpath_stale,
            "warnings": self.warnings,
            "is_verified_for_production": self.is_verified_for_production,
        }


def _subpath_to_polygon_points(sp: SubpathRecord, mm_per_px: float, samples_per_seg: int = 12) -> list[tuple[float, float]]:
    """Discretize a cubic Bézier subpath into finely sampled (x, y) millimetre points."""
    pts: list[tuple[float, float]] = []
    if not sp.segments:
        return pts

    first_pt = sp.segments[0].start
    pts.append((first_pt[0] * mm_per_px, first_pt[1] * mm_per_px))

    for seg in sp.segments:
        if seg.kind == "line" or (seg.ctrl1 is None and seg.ctrl2 is None):
            pts.append((seg.end[0] * mm_per_px, seg.end[1] * mm_per_px))
        elif seg.kind == "quad" and seg.ctrl1 is not None:
            p0 = seg.start
            p1 = seg.ctrl1
            p2 = seg.end
            for step in range(1, samples_per_seg + 1):
                t = step / float(samples_per_seg)
                mt = 1.0 - t
                x = mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0]
                y = mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1]
                pts.append((x * mm_per_px, y * mm_per_px))
        elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
            p0 = seg.start
            p1 = seg.ctrl1
            p2 = seg.ctrl2
            p3 = seg.end
            for step in range(1, samples_per_seg + 1):
                t = step / float(samples_per_seg)
                mt = 1.0 - t
                x = mt * mt * mt * p0[0] + 3.0 * mt * mt * t * p1[0] + 3.0 * mt * t * t * p2[0] + t * t * t * p3[0]
                y = mt * mt * mt * p0[1] + 3.0 * mt * mt * t * p1[1] + 3.0 * mt * t * t * p2[1] + t * t * t * p3[1]
                pts.append((x * mm_per_px, y * mm_per_px))
    return pts


def _offset_polygon_contour(points: list[tuple[float, float]], offset_distance_mm: float) -> list[tuple[float, float]]:
    """Offset a closed 2D polygon perpendicular to its tangent vectors by offset_distance_mm."""
    n = len(points)
    if n < 3:
        return points

    pts = list(points)
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4:
        pts.pop()
    n = len(pts)
    if n < 3:
        return points

    area2 = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area2 += (x1 * y2 - x2 * y1)
    is_ccw = area2 > 0

    sign = 1.0 if is_ccw else -1.0
    dist = offset_distance_mm * sign

    offset_pts: list[tuple[float, float]] = []
    for i in range(n):
        prev_p = pts[(i - 1) % n]
        cur_p = pts[i]
        next_p = pts[(i + 1) % n]

        dx1, dy1 = cur_p[0] - prev_p[0], cur_p[1] - prev_p[1]
        len1 = math.hypot(dx1, dy1)
        if len1 < 1e-6:
            dx1, dy1 = 1.0, 0.0
            len1 = 1.0
        n1 = (-dy1 / len1, dx1 / len1)

        dx2, dy2 = next_p[0] - cur_p[0], next_p[1] - cur_p[1]
        len2 = math.hypot(dx2, dy2)
        if len2 < 1e-6:
            dx2, dy2 = 1.0, 0.0
            len2 = 1.0
        n2 = (-dy2 / len2, dx2 / len2)

        nx = (n1[0] + n2[0]) * 0.5
        ny = (n1[1] + n2[1]) * 0.5
        n_len = math.hypot(nx, ny)
        if n_len < 1e-4:
            nx, ny = n1[0], n1[1]
            n_len = 1.0
        else:
            nx /= n_len
            ny /= n_len

        dot = n1[0] * nx + n1[1] * ny
        miter_scale = 1.0 / max(0.25, dot)
        miter_scale = min(2.5, miter_scale)

        ox = cur_p[0] + nx * dist * miter_scale
        oy = cur_p[1] + ny * dist * miter_scale
        offset_pts.append((ox, oy))

    if offset_pts:
        offset_pts.append(offset_pts[0])
    return offset_pts


def _select_smart_perimeter_tabs(
    offset_pts: list[tuple[float, float]],
    tab_count: int,
    tab_width_mm: float,
    tab_height_mm: float,
) -> list[HoldDownTab]:
    """Place hold-down tabs spaced by physical perimeter distance on straight/flat segments."""
    if tab_count <= 0 or len(offset_pts) < 4:
        return []

    pts = list(offset_pts)
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4:
        pts.pop()
    n = len(pts)
    if n < 3:
        return []

    cum_len: list[float] = [0.0]
    seg_lens: list[float] = []
    for i in range(n):
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        sl = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        seg_lens.append(sl)
        cum_len.append(cum_len[-1] + sl)

    total_len = cum_len[-1]
    if total_len < max(1.0, tab_width_mm * 2.0):
        return [HoldDownTab(x=pts[0][0], y=pts[0][1], width_mm=tab_width_mm, height_mm=tab_height_mm)]

    sector_len = total_len / float(tab_count)
    tabs: list[HoldDownTab] = []

    for s_idx in range(tab_count):
        s_start = s_idx * sector_len
        s_end = (s_idx + 1) * sector_len
        s_mid = 0.5 * (s_start + s_end)

        best_pt: tuple[float, float] | None = None
        best_score = -1e9

        for i in range(n):
            mid_arc = cum_len[i] + 0.5 * seg_lens[i]
            if not (s_start <= mid_arc < s_end):
                continue
            if seg_lens[i] < 0.2:
                continue

            p_prev = pts[(i - 1) % n]
            p_cur = pts[i]
            p_next = pts[(i + 1) % n]
            p_next2 = pts[(i + 2) % n]

            v1 = (p_cur[0] - p_prev[0], p_cur[1] - p_prev[1])
            v2 = (p_next[0] - p_cur[0], p_next[1] - p_cur[1])
            v3 = (p_next2[0] - p_next[0], p_next2[1] - p_next[1])
            l1 = max(1e-6, math.hypot(v1[0], v1[1]))
            l2 = max(1e-6, math.hypot(v2[0], v2[1]))
            l3 = max(1e-6, math.hypot(v3[0], v3[1]))

            cos12 = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
            cos23 = (v2[0] * v3[0] + v2[1] * v3[1]) / (l2 * l3)
            straightness = 0.5 * (cos12 + cos23)  # +1.0 = dead straight, -1.0 = hair-pin reversal

            # Prefer horizontal/vertical flat edges (like cross base/arms) and longer straight runs
            axis_align = max(abs(v2[0]) / l2, abs(v2[1]) / l2)
            len_bonus = min(1.0, seg_lens[i] / max(2.0, tab_width_mm))
            center_bias = 1.0 - 0.35 * (abs(mid_arc - s_mid) / max(1e-6, 0.5 * sector_len))

            score = (straightness * 3.0) + (len_bonus * 1.2) + (axis_align * 0.5) + (center_bias * 0.6)
            if score > best_score:
                best_score = score
                best_pt = (0.5 * (p_cur[0] + p_next[0]), 0.5 * (p_cur[1] + p_next[1]))

        if best_pt is None:
            # Fallback to point nearest sector midpoint
            nearest_i = min(range(n), key=lambda k: abs(cum_len[k] - s_mid))
            best_pt = pts[nearest_i]

        tabs.append(HoldDownTab(x=best_pt[0], y=best_pt[1], width_mm=tab_width_mm, height_mm=tab_height_mm))

    return tabs


def _point_dist_to_rings_sq(px: float, py: float, rings: list[list[tuple[float, float]]]) -> float:
    """Minimum squared distance from (px, py) to any polygon boundary segment."""
    min_d2 = 1e18
    for ring in rings:
        m = len(ring)
        if m < 2:
            continue
        for i in range(m - 1):
            ax, ay = ring[i]
            bx, by = ring[i + 1]
            dx, dy = bx - ax, by - ay
            seg_l2 = dx * dx + dy * dy
            if seg_l2 < 1e-12:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_l2))
                proj_x = ax + t * dx
                proj_y = ay + t * dy
                d2 = (px - proj_x) ** 2 + (py - proj_y) ** 2
            if d2 < min_d2:
                min_d2 = d2
    return min_d2


def _generate_pocket_scan_segments(
    rings: list[list[tuple[float, float]]],
    tool_radius_mm: float,
    stepover_mm: float,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Generate flat-bottom raster clearing segments strictly inside even-odd polygon rings."""
    valid_rings: list[list[tuple[float, float]]] = []
    min_y = 1e18
    max_y = -1e18
    for r in rings:
        if len(r) < 3:
            continue
        closed = list(r)
        if math.hypot(closed[0][0] - closed[-1][0], closed[0][1] - closed[-1][1]) > 1e-5:
            closed.append(closed[0])
        valid_rings.append(closed)
        for _, ry in closed:
            if ry < min_y:
                min_y = ry
            if ry > max_y:
                max_y = ry

    if not valid_rings or max_y <= min_y:
        return []

    eff_r = max(0.12, tool_radius_mm)
    step_y = max(0.25, stepover_mm)
    safe_r2 = (eff_r * 0.85) ** 2
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []

    y = min_y + eff_r
    row_idx = 0
    while y <= max_y - eff_r + 1e-6:
        xs: list[float] = []
        for ring in valid_rings:
            for i in range(len(ring) - 1):
                x1, y1 = ring[i]
                x2, y2 = ring[i + 1]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    t = (y - y1) / (y2 - y1)
                    xs.append(x1 + t * (x2 - x1))
        xs.sort()
        row_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for k in range(0, len(xs) - 1, 2):
            xl = xs[k] + eff_r
            xr = xs[k + 1] - eff_r
            if xr - xl < 0.15:
                continue
            # Trim endpoints slightly if adjacent slanted edges come closer than eff_r
            while xr - xl >= 0.15 and _point_dist_to_rings_sq(xl, y, valid_rings) < safe_r2:
                xl += eff_r * 0.35
            while xr - xl >= 0.15 and _point_dist_to_rings_sq(xr, y, valid_rings) < safe_r2:
                xr -= eff_r * 0.35
            if xr - xl >= 0.15:
                if row_idx % 2 == 1:
                    row_segs.append(((xr, y), (xl, y)))
                else:
                    row_segs.append(((xl, y), (xr, y)))
        if row_idx % 2 == 1:
            row_segs.reverse()
        segments.extend(row_segs)
        y += step_y
        row_idx += 1

    return segments


def generate_operation_toolpath(
    op: MachiningOperation,
    paths: list[PathRecord],
    mm_per_px: float,
    canvas_w_mm: float,
    canvas_h_mm: float,
    layers: list[LayerRecord] | None = None,
) -> OperationToolpath:
    """Generate G-code motion moves, swept area, and reach audit for a single machining operation."""
    moves: list[ToolpathMove] = []
    tabs_placed: list[HoldDownTab] = []
    inaccessible: list[int] = []
    inaccessible_detail: list[dict[str, Any]] = []
    swept_corridors: list[list[tuple[float, float]]] = []
    entry_points: list[tuple[float, float, float]] = []
    warnings: list[str] = []

    tool_radius = op.tool.diameter_mm * 0.5
    stock_th = op.target_depth_mm
    stepdown = max(0.5, op.stepdown_mm)
    safe_z = op.safe_z_mm
    clearance_z = op.clearance_z_mm
    total_cut_dist = 0.0
    total_rapid_dist = 0.0

    # Calculate actual final cutting depth including through-cut allowance
    is_through = op.operation_type in ("profile_inside", "profile_outside", "finishing_inside", "cutout", "perimeter", "through_cut")
    is_pocket_engrave = op.operation_type in ("engrave_pocket", "pocket_clearing")
    is_engrave_op = op.operation_type in ("engrave_vcarve", "engrave_follow", "engrave_pocket", "pocket_clearing", "engrave")
    effective_final_depth = stock_th
    extra_depth = max(op.through_cut_allowance_mm, getattr(op, "spoilboard_allowance_mm", 0.0))
    if is_through and extra_depth > 0:
        effective_final_depth += extra_depth

    # Tool reach and flute length audit
    tool_reach_audit: dict[str, Any] | None = None
    if op.target_depth_mm > op.tool.cutting_length_mm:
        flute_deficit = round(op.target_depth_mm - op.tool.cutting_length_mm, 2)
        collet_deficit = max(0.0, round(op.target_depth_mm - op.tool.overall_reach_mm, 2))
        tool_reach_audit = {
            "operation_id": op.operation_id,
            "operation_name": op.name,
            "tool_id": op.tool.tool_id,
            "tool_name": op.tool.name,
            "target_depth_mm": round(op.target_depth_mm, 2),
            "cutting_length_mm": round(op.tool.cutting_length_mm, 2),
            "overall_reach_mm": round(op.tool.overall_reach_mm, 2),
            "flute_deficit_mm": flute_deficit,
            "collet_deficit_mm": collet_deficit,
            "is_critical": True,
            "explanation": (
                f"Tool '{op.tool.name}' has {op.tool.cutting_length_mm:.1f} mm flute cutting length, "
                f"but operation cuts {op.target_depth_mm:.1f} mm deep (flute deficit: {flute_deficit:.1f} mm). "
                f"Smaller stepdowns do NOT solve flute deficits because the final passes still plunge 24 mm deep into oak, "
                f"causing the non-fluted shank to rub against slot walls. A relieved-shank or extended-flute cutter (LOC >= {op.target_depth_mm:.1f} mm) is required."
            ),
        }
        warnings.append(
            f"REACH WARNING on {op.name}: Target depth {op.target_depth_mm:.1f} mm exceeds flute length {op.tool.cutting_length_mm:.1f} mm by {flute_deficit:.1f} mm. Relieved-shank cutter required."
        )

    # Initial safe move
    cur_x, cur_y, cur_z = 0.0, 0.0, safe_z
    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment=f"Safe Z clearance for {op.name}"))

    # Calculate Z pass levels
    num_passes = max(1, math.ceil(effective_final_depth / stepdown))
    z_passes: list[float] = []
    for i in range(1, num_passes + 1):
        depth = min(effective_final_depth, i * stepdown)
        # Compute coordinate based on Z-zero reference
        if op.z_zero_reference == "spoilboard":
            # Z=0 is spoilboard surface, stock top is Z=+stock_th
            z_coord = stock_th - depth
        else:
            # Z=0 is stock top (standard default)
            z_coord = -depth
        z_passes.append(z_coord)

    # Filter target paths strictly by semantic layer role and explicit layer assignment.
    # Never fall back to all paths, and never allow through-cut operations to target
    # engraving, reference, or unassigned geometry.
    layer_roles = {ly.layer_id: ly.operation_role for ly in (layers or [])}
    target_paths: list[PathRecord] = []
    for p in paths:
        role = layer_roles.get(p.layer_id)
        if role is None:
            role = (
                "cut"
                if p.layer_id in ("layer_cut", "cut")
                else "engrave_area"
                if p.layer_id in ("layer_engrave", "engrave")
                else "reference"
                if p.layer_id == "layer_reference"
                else "unassigned"
            )
        if role in ("reference", "unassigned"):
            continue
        if is_through:
            if role != "cut":
                continue
            if op.layer_ids and p.layer_id not in op.layer_ids and role != "cut":
                continue
            target_paths.append(p)
        elif is_engrave_op:
            if not role.startswith("engrave"):
                continue
            target_paths.append(p)
        else:
            if p.layer_id in op.layer_ids:
                target_paths.append(p)

    if not target_paths:
        warnings.append(
            f"EMPTY TARGET LAYER on {op.name}: 0 paths matched semantic layer assignment {op.layer_ids}. "
            "No fallback to other layers was performed to protect against misclassified cuts."
        )
    elif is_engrave_op:
        area_paths = [p for p in target_paths if getattr(p, "geometry_kind", "unknown") == "area" or layer_roles.get(p.layer_id) == "engrave_area"]
        if area_paths and op.operation_type == "engrave_follow":
            warnings.append(
                f"ENGRAVING AREA BOUNDARY NOTICE on {op.name}: {len(area_paths)} path(s) are filled engraving areas "
                "(geometry_kind='area'), not centreline strokes. Following their boundary traces the outline only "
                "and does not automatically pocket-carve or V-carve the interior."
            )

    for p in target_paths:
        if is_pocket_engrave:
            poly_rings = [_subpath_to_polygon_points(sp, mm_per_px) for sp in p.subpaths]
            poly_rings = [r for r in poly_rings if len(r) >= 3]
            if not poly_rings:
                continue
            eff_diam = op.tool.effective_width_at_depth(effective_final_depth)
            eff_r = max(0.15, eff_diam * 0.5)
            step_mm = max(0.25, min(eff_diam * 0.65, op.stepover_mm if op.stepover_mm > 0 else eff_diam * 0.5))
            scan_segs = _generate_pocket_scan_segments(poly_rings, tool_radius_mm=eff_r, stepover_mm=step_mm)

            for r_idx, ring in enumerate(poly_rings):
                inset_ring = _offset_polygon_contour(ring, offset_distance_mm=(-eff_r if r_idx == 0 else eff_r))
                swept_corridors.append(inset_ring if len(inset_ring) >= 3 else ring)

            for pass_z in z_passes:
                if scan_segs:
                    for (sx, sy), (ex, ey) in scan_segs:
                        jump_d = math.hypot(sx - cur_x, sy - cur_y)
                        if cur_z > pass_z + 1e-4 or jump_d > step_mm * 2.5:
                            if cur_z < safe_z - 1e-4:
                                moves.append(ToolpathMove("G0", cur_x, cur_y, clearance_z))
                                cur_z = clearance_z
                            total_rapid_dist += jump_d
                            moves.append(ToolpathMove("G0", sx, sy, clearance_z, comment="Pocket scan rapid"))
                            cur_x, cur_y, cur_z = sx, sy, clearance_z
                            entry_points.append((sx, sy, clearance_z))
                            moves.append(ToolpathMove("G1", sx, sy, pass_z, feed_rate=op.feed_plunge_mm_min))
                            cur_z = pass_z
                        else:
                            total_cut_dist += jump_d
                            moves.append(ToolpathMove("G1", sx, sy, pass_z, feed_rate=op.feed_cut_mm_min))
                            cur_x, cur_y = sx, sy
                        seg_d = math.hypot(ex - cur_x, ey - cur_y)
                        total_cut_dist += seg_d
                        moves.append(ToolpathMove("G1", ex, ey, pass_z, feed_rate=op.feed_cut_mm_min))
                        cur_x, cur_y, cur_z = ex, ey, pass_z
                    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="Retract after pocket fill"))
                    cur_z = safe_z

                # Crisp perimeter cleanup pass inside each contour ring (or along centre if narrower than bit)
                for r_idx, ring in enumerate(poly_rings):
                    b_pts = _offset_polygon_contour(ring, offset_distance_mm=(-eff_r if r_idx == 0 else eff_r))
                    if len(b_pts) < 3:
                        b_pts = ring
                    bx0, by0 = b_pts[0]
                    total_rapid_dist += math.hypot(bx0 - cur_x, by0 - cur_y)
                    moves.append(ToolpathMove("G0", bx0, by0, safe_z, comment="Pocket wall cleanup rapid"))
                    cur_x, cur_y, cur_z = bx0, by0, safe_z
                    moves.append(ToolpathMove("G1", bx0, by0, pass_z, feed_rate=op.feed_plunge_mm_min))
                    cur_z = pass_z
                    for bpx, bpy in b_pts[1:]:
                        total_cut_dist += math.hypot(bpx - cur_x, bpy - cur_y)
                        moves.append(ToolpathMove("G1", bpx, bpy, pass_z, feed_rate=op.feed_cut_mm_min))
                        cur_x, cur_y = bpx, bpy
                    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="Retract after wall cleanup"))
                    cur_z = safe_z
            continue

        for sp_idx, sp in enumerate(p.subpaths):
            raw_pts = _subpath_to_polygon_points(sp, mm_per_px)
            if len(raw_pts) < 3:
                continue

            # Outer vs inner contour role:
            # Subpath 0 (or positive signed area) is the exterior boundary.
            # Negative signed areas represent internal openings / holes.
            area_val = subpath_signed_area(sp)
            if len(p.subpaths) > 1:
                is_outer = (sp_idx == 0) or (area_val > 0)
            else:
                is_outer = (area_val > 0) or (len(raw_pts) > 50)

            if op.operation_type in ("profile_outside", "perimeter"):
                if not is_outer:
                    continue  # Exterior perimeter only
                offset_pts = _offset_polygon_contour(raw_pts, offset_distance_mm=tool_radius)

            elif op.operation_type in ("profile_inside", "finishing_inside", "cutout"):
                if is_outer:
                    continue  # Interior cutouts only
                bbox = subpath_bbox(sp)
                w_mm = (bbox[2] - bbox[0]) * mm_per_px
                h_mm = (bbox[3] - bbox[1]) * mm_per_px
                min_span = min(w_mm, h_mm)

                if min_span < op.tool.diameter_mm:
                    inaccessible.append(sp_idx)
                    inaccessible_detail.append({
                        "subpath_index": sp_idx,
                        "x_mm": round((bbox[0] + bbox[2]) * 0.5 * mm_per_px, 2),
                        "y_mm": round((bbox[1] + bbox[3]) * 0.5 * mm_per_px, 2),
                        "width_mm": round(w_mm, 2),
                        "height_mm": round(h_mm, 2),
                        "min_span_mm": round(min_span, 2),
                        "cutter_diam_mm": round(op.tool.diameter_mm, 2),
                        "deficit_mm": round(op.tool.diameter_mm - min_span, 2),
                        "status": "Inaccessible: opening narrower than cutter diameter",
                    })
                    continue
                offset_pts = _offset_polygon_contour(raw_pts, offset_distance_mm=-tool_radius)

            elif op.operation_type in ("engrave_vcarve", "engrave_follow", "engrave"):
                offset_pts = raw_pts
            else:
                offset_pts = raw_pts

            if len(offset_pts) < 3:
                continue

            swept_corridors.append(offset_pts)

            # Smart flat-edge hold-down tabs for outside perimeter cut
            op_tabs: list[HoldDownTab] = []
            if op.tabs_enabled and op.operation_type in ("profile_outside", "perimeter"):
                op_tabs = _select_smart_perimeter_tabs(
                    offset_pts,
                    tab_count=op.tab_count,
                    tab_width_mm=op.tab_width_mm,
                    tab_height_mm=op.tab_height_mm,
                )
                tabs_placed.extend(op_tabs)

            # Rapid to entry position
            entry_x, entry_y = offset_pts[0]
            dist_rapid = math.hypot(entry_x - cur_x, entry_y - cur_y)
            total_rapid_dist += dist_rapid
            moves.append(ToolpathMove("G0", entry_x, entry_y, safe_z, comment=f"Rapid to contour #{sp_idx} entry"))
            cur_x, cur_y = entry_x, entry_y
            entry_points.append((entry_x, entry_y, safe_z))

            # Multi-pass Z cutting
            for pass_idx, pass_z in enumerate(z_passes):
                is_final_pass = (pass_idx == len(z_passes) - 1)

                # Entry: ramp vs plunge
                if op.lead_in_type == "ramp" and len(offset_pts) > 2:
                    p_ramp = offset_pts[1]
                    ramp_f = op.feed_ramp_mm_min
                    moves.append(ToolpathMove("G1", p_ramp[0], p_ramp[1], pass_z, feed_rate=ramp_f, comment=f"Ramp entry pass {pass_idx + 1} Z={pass_z:.2f}mm"))
                    cur_x, cur_y, cur_z = p_ramp[0], p_ramp[1], pass_z
                    pts_to_cut = offset_pts[2:] + [offset_pts[0], offset_pts[1]]
                else:
                    moves.append(ToolpathMove("G1", cur_x, cur_y, pass_z, feed_rate=op.feed_plunge_mm_min, comment=f"Plunge pass {pass_idx + 1} Z={pass_z:.2f}mm"))
                    cur_z = pass_z
                    pts_to_cut = offset_pts[1:]

                # Cut contour
                for pt_idx, (px, py) in enumerate(pts_to_cut):
                    in_tab = False
                    if is_final_pass and op_tabs:
                        for tab in op_tabs:
                            if math.hypot(px - tab.x, py - tab.y) < (tab.width_mm * 0.5):
                                in_tab = True
                                break

                    cut_z = (pass_z + tab.height_mm) if in_tab else pass_z
                    d_cut = math.hypot(px - cur_x, py - cur_y, cut_z - cur_z)
                    total_cut_dist += d_cut
                    moves.append(ToolpathMove("G1", px, py, cut_z, feed_rate=op.feed_cut_mm_min))
                    cur_x, cur_y, cur_z = px, py, cut_z

            # Retract after contour
            moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="Retract to Safe Z"))
            cur_z = safe_z

    # Final retract
    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="End of operation safe retract"))

    # Runtime calculation
    time_cut_min = total_cut_dist / max(100.0, op.feed_cut_mm_min)
    time_rapid_min = total_rapid_dist / 3500.0
    time_plunge_min = (len(z_passes) * stock_th) / max(50.0, op.feed_plunge_mm_min)
    total_time_min = time_cut_min + time_rapid_min + time_plunge_min

    return OperationToolpath(
        operation=op,
        moves=moves,
        total_cut_length_mm=total_cut_dist,
        total_rapid_length_mm=total_rapid_dist,
        pass_count=len(z_passes),
        estimated_time_minutes=total_time_min,
        tabs_placed=tabs_placed,
        inaccessible_cutouts=inaccessible,
        inaccessible_cutouts_detail=inaccessible_detail,
        swept_corridors=swept_corridors,
        entry_points=entry_points,
        tool_reach_conflict=tool_reach_audit,
        warnings=warnings,
    )


def generate_cam_job(
    doc: VectorDocument,
    machine_profile: MachineProfile | None = None,
    stock_thickness_mm: float = 24.0,
    cam_settings: CamJobSettings | dict[str, Any] | None = None,
    oak_cross_preset: bool = True,
) -> CAMJob:
    """Assemble a multi-operation CAM job reading saved job configuration with full parameter editing."""
    mm_per_px = doc.mm_per_px
    cw_mm = doc.physical_width_mm
    ch_mm = doc.physical_height_mm

    # Parse cam_settings if dict
    settings_dict: dict[str, Any] = {}
    if isinstance(cam_settings, dict):
        settings_dict = cam_settings
    elif hasattr(cam_settings, "__dict__"):
        settings_dict = getattr(cam_settings, "__dict__", {})
    elif isinstance(getattr(doc, "cam_settings", None), dict) and doc.cam_settings:
        settings_dict = doc.cam_settings

    # Resolve stock dimensions
    st_th = float(settings_dict.get("stock_thickness_mm", stock_thickness_mm or 24.0))
    st_w = float(settings_dict.get("stock_width_mm", doc.stock_width_mm if doc.stock_width_mm > 0 else (cw_mm + 50.0)))
    st_h = float(settings_dict.get("stock_height_mm", doc.stock_height_mm if doc.stock_height_mm > 0 else (ch_mm + 50.0)))
    z_zero_ref = str(settings_dict.get("z_zero_reference", "stock_top"))
    safe_z = float(settings_dict.get("safe_z_mm", 10.0))
    clearance_z = float(settings_dict.get("clearance_z_mm", 5.0))
    retract_z = float(settings_dict.get("retract_z_mm", 3.0))

    if machine_profile is None:
        mp_data = settings_dict.get("machine_profile", {})
        if isinstance(mp_data, dict) and mp_data:
            machine_profile = MachineProfile(
                controller_type=str(mp_data.get("controller_type", "GRBL v1.1")),
                postprocessor=str(mp_data.get("postprocessor", "grbl_mm.cps")),
                travel_x_mm=float(mp_data.get("travel_x_mm", 800.0)),
                travel_y_mm=float(mp_data.get("travel_y_mm", 1200.0)),
                travel_z_mm=float(mp_data.get("travel_z_mm", 120.0)),
                stock_material=str(mp_data.get("stock_material", "Solid White Oak")),
                stock_thickness_mm=st_th,
                stock_width_mm=st_w,
                stock_length_mm=st_h,
                work_zero_location=str(mp_data.get("work_zero_location", "Top Surface, Lower-Left Corner")),
                z_zero_reference=z_zero_ref,  # type: ignore[arg-type]
                safe_z_clearance_mm=safe_z,
                clearance_z_mm=clearance_z,
                retract_z_mm=retract_z,
            )
        else:
            machine_profile = MachineProfile(
                stock_thickness_mm=st_th,
                stock_width_mm=st_w,
                stock_length_mm=st_h,
                z_zero_reference=z_zero_ref,  # type: ignore[arg-type]
                safe_z_clearance_mm=safe_z,
            )

    # Build tool index (standard + custom)
    tools_by_id: dict[str, ToolDefinition] = {t.tool_id: t for t in get_standard_tool_library()}
    for ct in settings_dict.get("custom_tools", []):
        if isinstance(ct, dict) and "tool_id" in ct:
            td = ToolDefinition(
                tool_id=str(ct["tool_id"]),
                name=str(ct.get("name", "Custom Tool")),
                tool_type=ct.get("tool_type", "flat_end_mill"),
                diameter_mm=float(ct.get("diameter_mm", 3.175)),
                cutting_length_mm=float(ct.get("cutting_length_mm", 15.0)),
                shank_diameter_mm=float(ct.get("shank_diameter_mm", 3.175)),
                overall_reach_mm=float(ct.get("overall_reach_mm", 28.0)),
                v_angle_deg=float(ct["v_angle_deg"]) if ct.get("v_angle_deg") else None,
                tip_diameter_mm=float(ct.get("tip_diameter_mm", 0.0)),
                tool_number=int(ct.get("tool_number", 1)),
                stickout_mm=float(ct.get("stickout_mm", 30.0)),
                intended_operation=str(ct.get("intended_operation", "through_cut")),
                intended_depth_mm=float(ct.get("intended_depth_mm", st_th)),
                default_feed_rate_mm_min=float(ct.get("default_feed_rate_mm_min", 1200.0)),
                default_plunge_rate_mm_min=float(ct.get("default_plunge_rate_mm_min", 300.0)),
                default_spindle_rpm=int(ct.get("default_spindle_rpm", 16000)),
                is_custom=True,
            )
            tools_by_id[td.tool_id] = td

    # Resolve operations to generate
    raw_ops = settings_dict.get("operations", [])
    ops_to_run: list[MachiningOperation] = []

    if raw_ops:
        for rop in raw_ops:
            if not rop.get("enabled", True):
                continue
            tid = str(rop.get("tool_id", "T05_3175_EM"))
            tool = tools_by_id.get(tid, tools_by_id["T05_3175_EM"])
            target_depth = float(rop.get("target_depth_mm", st_th))
            op_type = str(rop.get("operation_type", "profile_inside"))
            op_id = str(rop.get("operation_id", ""))
            is_through_op = (
                op_type in ("profile_inside", "profile_outside", "cutout", "perimeter", "through_cut", "finishing_inside")
                or op_id in ("OP02_CUTOUTS", "OP03_PERIMETER")
            )
            if is_through_op and abs(target_depth - 24.0) < 1e-4 and st_th != 24.0:
                target_depth = st_th
            elif is_through_op and stock_thickness_mm is not None:
                target_depth = st_th
            stepdown = float(rop.get("stepdown_mm", 3.0))
            stepover = float(rop.get("stepover_mm", 1.0))
            tab_cnt = int(rop.get("tab_count", rop.get("tabs_count", settings_dict.get("tabs_count", 6))))
            tabs_on = bool(rop.get("tabs_enabled", op_type in ("profile_outside", "perimeter") and tab_cnt > 0))
            layer_ids_raw = rop.get("layer_ids")
            if not layer_ids_raw and rop.get("target_layer_id"):
                layer_ids_raw = (str(rop["target_layer_id"]),)
            elif not layer_ids_raw:
                layer_ids_raw = ("layer_engrave",) if op_type in ("engrave_follow", "engrave_pocket", "engrave_vcarve", "engrave") else ("layer_cut",)

            m_op = MachiningOperation(
                operation_id=str(rop.get("operation_id", "OP_CUSTOM")),
                name=str(rop.get("name", "Machining Operation")),
                operation_type=rop.get("operation_type", "profile_inside"),
                tool=tool,
                target_depth_mm=target_depth,
                stepdown_mm=stepdown,
                stepover_mm=stepover,
                feed_cut_mm_min=float(rop.get("feed_cut_mm_min", rop.get("feed_rate_cut_mm_min", tool.default_feed_rate_mm_min))),
                feed_plunge_mm_min=float(rop.get("feed_plunge_mm_min", rop.get("feed_rate_plunge_mm_min", tool.default_plunge_rate_mm_min))),
                feed_ramp_mm_min=float(rop.get("feed_ramp_mm_min", 600.0)),
                spindle_rpm=int(rop.get("spindle_rpm", tool.default_spindle_rpm)),
                cut_direction=rop.get("cut_direction", "climb"),
                lead_in_type=rop.get("lead_in_type", "ramp"),
                tabs_enabled=tabs_on,
                tab_count=tab_cnt,
                tab_width_mm=float(rop.get("tab_width_mm", 8.0)),
                tab_height_mm=float(rop.get("tab_height_mm", 3.5)),
                through_cut_allowance_mm=float(rop.get("through_cut_allowance_mm", 0.2)),
                spoilboard_allowance_mm=float(rop.get("spoilboard_allowance_mm", 0.5)),
                layer_ids=tuple(layer_ids_raw),
                safe_z_mm=safe_z,
                clearance_z_mm=clearance_z,
                retract_z_mm=retract_z,
                z_zero_reference=z_zero_ref,  # type: ignore[arg-type]
            )
            ops_to_run.append(m_op)

    if not ops_to_run:
        # Fallback to calibrated Ethiopian Cross 3-operation sequence
        default_configs = get_default_cross_cam_operations(st_th)
        for dc in default_configs:
            if not dc.enabled:
                continue
            tool = tools_by_id.get(dc.tool_id, tools_by_id["T05_3175_EM"])
            m_op = MachiningOperation(
                operation_id=dc.operation_id,
                name=dc.name,
                operation_type=dc.operation_type,
                tool=tool,
                target_depth_mm=dc.target_depth_mm,
                stepdown_mm=dc.stepdown_mm,
                feed_cut_mm_min=dc.feed_cut_mm_min,
                feed_plunge_mm_min=dc.feed_plunge_mm_min,
                feed_ramp_mm_min=dc.feed_ramp_mm_min,
                spindle_rpm=dc.spindle_rpm,
                cut_direction=dc.cut_direction,
                lead_in_type=dc.lead_in_type,
                tabs_enabled=dc.tabs_enabled,
                tab_count=dc.tab_count,
                tab_width_mm=dc.tab_width_mm,
                tab_height_mm=dc.tab_height_mm,
                through_cut_allowance_mm=dc.through_cut_allowance_mm,
                spoilboard_allowance_mm=dc.spoilboard_allowance_mm,
                layer_ids=dc.layer_ids,
                safe_z_mm=safe_z,
                clearance_z_mm=clearance_z,
                retract_z_mm=retract_z,
                z_zero_reference=z_zero_ref,  # type: ignore[arg-type]
            )
            ops_to_run.append(m_op)

    computed_ops: list[OperationToolpath] = []
    total_time = 0.0
    all_warnings: list[str] = []
    reach_audits: list[dict[str, Any]] = []

    # Audit unassigned geometry before generating toolpaths
    layer_roles = {ly.layer_id: ly.operation_role for ly in doc.layers}
    unassigned_count = sum(
        1 for p in doc.paths
        if layer_roles.get(p.layer_id, "unassigned") == "unassigned" or p.layer_id == "layer_unassigned"
    )
    if unassigned_count > 0:
        all_warnings.append(
            f"BLOCKING LAYER WARNING: {unassigned_count} path(s) remain Unassigned. "
            "Assign all machining paths to Cut, Engrave, or Reference before releasing for production."
        )

    for op in ops_to_run:
        top = generate_operation_toolpath(op, doc.paths, mm_per_px, cw_mm, ch_mm, layers=doc.layers)
        computed_ops.append(top)
        total_time += top.estimated_time_minutes
        all_warnings.extend(top.warnings)
        if top.tool_reach_conflict:
            reach_audits.append(top.tool_reach_conflict)

    bbox = {
        "min_x_mm": 0.0,
        "max_x_mm": round(cw_mm, 2),
        "min_y_mm": 0.0,
        "max_y_mm": round(ch_mm, 2),
        "min_z_mm": round(-st_th, 2),
        "max_z_mm": round(safe_z, 2),
    }

    rel_state = str(settings_dict.get("release_state", "toolpaths_generated"))
    rev = int(settings_dict.get("toolpath_revision", 1))

    return CAMJob(
        job_name=f"{doc.project_name} - Multi-Op Production Job",
        machine_profile=machine_profile,
        stock_dimensions_mm=(st_w, st_h, st_th),
        operations=computed_ops,
        total_machining_time_minutes=total_time,
        bounding_box_mm=bbox,
        warnings=all_warnings,
        tool_reach_audit=reach_audits,
        release_state=rel_state,
        toolpath_revision=rev,
        is_toolpath_stale=False,
        is_verified_for_production=(rel_state == "released_for_production"),
    )
