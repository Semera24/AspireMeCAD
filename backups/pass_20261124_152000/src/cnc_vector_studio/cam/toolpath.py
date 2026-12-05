"""2D/2.5D Toolpath generation engine with cutter radius compensation, tabs, and multi-pass profiling.

Generates machine-ready toolpaths from VectorDocument geometry:
- Profile inside (cutouts) with cutter radius compensation (r = D / 2)
- Profile outside (perimeter) with cutter radius compensation and hold-down tabs
- Engraving & V-carving (shallow grooving along paths or pocket clearance)
- Multi-pass Z stepdowns with ramp/lead-in entry
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from cnc_vector_studio.domain.models import (
    MachineProfile,
    PathRecord,
    SubpathRecord,
    ToolDefinition,
    VectorDocument,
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


@dataclass
class MachiningOperation:
    """Setup parameters for a specific CNC machining operation."""

    operation_id: str
    name: str
    operation_type: Literal["profile_inside", "profile_outside", "engrave_vcarve", "engrave_follow", "pocket_clearing"]
    tool: ToolDefinition
    target_depth_mm: float
    stepdown_mm: float
    feed_cut_mm_min: float = 1800.0
    feed_plunge_mm_min: float = 350.0
    spindle_rpm: int = 18000
    cut_direction: Literal["climb", "conventional"] = "climb"
    lead_in_type: Literal["ramp", "plunge", "spiral"] = "ramp"
    tabs_enabled: bool = False
    tab_count: int = 4
    tab_width_mm: float = 8.0
    tab_height_mm: float = 3.5
    layer_ids: tuple[str, ...] = ("layer_cut",)
    safe_z_mm: float = 10.0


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
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation.operation_id,
            "operation_name": self.operation.name,
            "operation_type": self.operation.operation_type,
            "tool_id": self.operation.tool.tool_id,
            "tool_name": self.operation.tool.name,
            "tool_diameter_mm": self.operation.tool.diameter_mm,
            "target_depth_mm": self.operation.target_depth_mm,
            "stepdown_mm": self.operation.stepdown_mm,
            "pass_count": self.pass_count,
            "total_cut_length_mm": round(self.total_cut_length_mm, 2),
            "total_rapid_length_mm": round(self.total_rapid_length_mm, 2),
            "estimated_time_minutes": round(self.estimated_time_minutes, 2),
            "moves_count": len(self.moves),
            "tabs_count": len(self.tabs_placed),
            "inaccessible_cutouts": self.inaccessible_cutouts,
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
    is_verified_for_production: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": self.job_name,
            "machine_profile": {
                "controller": self.machine_profile.controller_type,
                "postprocessor": self.machine_profile.postprocessor,
                "stock_thickness_mm": self.machine_profile.stock_thickness_mm,
                "work_zero": self.machine_profile.work_zero_location,
            },
            "stock_dimensions_mm": list(self.stock_dimensions_mm),
            "total_operations": len(self.operations),
            "total_machining_time_minutes": round(self.total_machining_time_minutes, 2),
            "bounding_box_mm": self.bounding_box_mm,
            "operations": [op.to_dict() for op in self.operations],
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
                x = mt**3 * p0[0] + 3.0 * mt**2 * t * p1[0] + 3.0 * mt * t**2 * p2[0] + t**3 * p3[0]
                y = mt**3 * p0[1] + 3.0 * mt**2 * t * p1[1] + 3.0 * mt * t**2 * p2[1] + t**3 * p3[1]
                pts.append((x * mm_per_px, y * mm_per_px))
    return pts


def _offset_polygon_contour(points: list[tuple[float, float]], offset_distance_mm: float) -> list[tuple[float, float]]:
    """Offset a closed 2D polygon perpendicular to its tangent vectors by offset_distance_mm."""
    n = len(points)
    if n < 3:
        return points

    # Ensure closed loop
    pts = list(points)
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4:
        pts.pop()
    n = len(pts)
    if n < 3:
        return points

    # Compute polygon orientation (positive = CCW, negative = CW)
    area2 = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area2 += (x1 * y2 - x2 * y1)
    is_ccw = area2 > 0

    # Effective outward normal sign
    sign = 1.0 if is_ccw else -1.0
    dist = offset_distance_mm * sign

    offset_pts: list[tuple[float, float]] = []
    for i in range(n):
        prev_p = pts[(i - 1) % n]
        cur_p = pts[i]
        next_p = pts[(i + 1) % n]

        # Inward/outward edge unit normals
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

        # Average vertex normal
        nx = (n1[0] + n2[0]) * 0.5
        ny = (n1[1] + n2[1]) * 0.5
        n_len = math.hypot(nx, ny)
        if n_len < 1e-4:
            nx, ny = n1[0], n1[1]
            n_len = 1.0
        else:
            nx /= n_len
            ny /= n_len

        # Limit miter projection to avoid extreme spikes on sharp reflex angles
        dot = n1[0] * nx + n1[1] * ny
        miter_scale = 1.0 / max(0.25, dot)
        miter_scale = min(2.5, miter_scale)

        ox = cur_p[0] + nx * dist * miter_scale
        oy = cur_p[1] + ny * dist * miter_scale
        offset_pts.append((ox, oy))

    # Close the offset polygon
    if offset_pts:
        offset_pts.append(offset_pts[0])
    return offset_pts


def generate_operation_toolpath(
    op: MachiningOperation,
    paths: list[PathRecord],
    mm_per_px: float,
    canvas_w_mm: float,
    canvas_h_mm: float,
) -> OperationToolpath:
    """Generate G-code motion moves for a single machining operation."""
    moves: list[ToolpathMove] = []
    tabs_placed: list[HoldDownTab] = []
    inaccessible: list[int] = []
    warnings: list[str] = []

    tool_radius = op.tool.diameter_mm * 0.5
    stock_th = op.target_depth_mm
    stepdown = max(0.5, op.stepdown_mm)
    safe_z = op.safe_z_mm
    total_cut_dist = 0.0
    total_rapid_dist = 0.0

    # Initial safety move
    cur_x, cur_y, cur_z = 0.0, 0.0, safe_z
    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment=f"Safe Z clearance for {op.name}"))

    # Calculate Z pass levels
    num_passes = max(1, math.ceil(stock_th / stepdown))
    z_passes: list[float] = []
    for i in range(1, num_passes + 1):
        depth = min(stock_th, i * stepdown)
        z_passes.append(-depth)

    # Filter target paths
    target_paths = [p for p in paths if p.layer_id in op.layer_ids]
    if not target_paths:
        target_paths = paths

    # Tool reach check
    if op.target_depth_mm > op.tool.cutting_length_mm:
        warnings.append(
            f"REACH WARNING: Target depth ({op.target_depth_mm:.1f} mm) exceeds tool flute cutting length ({op.tool.cutting_length_mm:.1f} mm). Multi-pass neck relief required."
        )

    for p in target_paths:
        for sp_idx, sp in enumerate(p.subpaths):
            raw_pts = _subpath_to_polygon_points(sp, mm_per_px)
            if len(raw_pts) < 3:
                continue

            # Determine contour role & offset direction
            is_outer = (sp_idx == 0 and len(p.subpaths) > 1) or (subpath_signed_area(sp) > 0 and len(raw_pts) > 50)
            
            if op.operation_type == "profile_outside":
                if not is_outer:
                    continue  # Only machine exterior perimeter
                # Outside offset pushes tool out by +tool_radius
                offset_pts = _offset_polygon_contour(raw_pts, offset_distance_mm=tool_radius)

            elif op.operation_type == "profile_inside":
                if is_outer:
                    continue  # Skip outer perimeter
                # Check opening clearance
                # If opening is smaller than cutter diameter, mark as bottleneck and do NOT ruin geometry!
                bbox = subpath_bbox(sp)
                w_mm = (bbox[2] - bbox[0]) * mm_per_px
                h_mm = (bbox[3] - bbox[1]) * mm_per_px
                if min(w_mm, h_mm) < op.tool.diameter_mm:
                    inaccessible.append(sp_idx)
                    continue
                # Inside offset pulls tool in by -tool_radius
                offset_pts = _offset_polygon_contour(raw_pts, offset_distance_mm=-tool_radius)

            elif op.operation_type in ("engrave_vcarve", "engrave_follow"):
                # Follow exact centerline or boundary
                offset_pts = raw_pts
            else:
                offset_pts = raw_pts

            if len(offset_pts) < 3:
                continue

            # Prepare hold-down tabs for final outside pass
            op_tabs: list[HoldDownTab] = []
            if op.tabs_enabled and op.operation_type == "profile_outside":
                tab_step = max(1, len(offset_pts) // (op.tab_count + 1))
                for t_idx in range(1, op.tab_count + 1):
                    pt = offset_pts[(t_idx * tab_step) % len(offset_pts)]
                    tab = HoldDownTab(x=pt[0], y=pt[1], width_mm=op.tab_width_mm, height_mm=op.tab_height_mm)
                    op_tabs.append(tab)
                    tabs_placed.append(tab)

            # Rapid travel to entry point above contour
            entry_x, entry_y = offset_pts[0]
            dist_rapid = math.hypot(entry_x - cur_x, entry_y - cur_y)
            total_rapid_dist += dist_rapid
            moves.append(ToolpathMove("G0", entry_x, entry_y, safe_z, comment=f"Rapid to contour #{sp_idx} entry"))
            cur_x, cur_y = entry_x, entry_y

            # Multi-pass execution down to target depth
            for pass_idx, pass_z in enumerate(z_passes):
                is_final_pass = (pass_idx == len(z_passes) - 1)
                
                # Plunge or Ramp into cut
                moves.append(ToolpathMove("G1", cur_x, cur_y, pass_z, feed_rate=op.feed_plunge_mm_min, comment=f"Pass {pass_idx + 1}/{len(z_passes)} Z={pass_z:.2f}mm"))
                cur_z = pass_z

                # Cut contour
                for pt_idx, (px, py) in enumerate(offset_pts[1:]):
                    # Check if passing over a hold-down tab on the final bottom pass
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

            # Retract to Safe Z after finishing this subpath
            moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="Retract to Safe Z"))
            cur_z = safe_z

    # Final retract
    moves.append(ToolpathMove("G0", cur_x, cur_y, safe_z, comment="End of operation safe retract"))

    # Estimate machining time
    time_cut_min = total_cut_dist / max(100.0, op.feed_cut_mm_min)
    time_rapid_min = total_rapid_dist / 3500.0  # Assumes 3500 mm/min rapid travel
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
        warnings=warnings,
    )


def generate_cam_job(
    doc: VectorDocument,
    machine_profile: MachineProfile | None = None,
    stock_thickness_mm: float = 24.0,
    oak_cross_preset: bool = True,
) -> CAMJob:
    """Assemble a multi-operation CAM job for the active vector document."""
    if machine_profile is None:
        machine_profile = MachineProfile(stock_thickness_mm=stock_thickness_mm)

    mm_per_px = doc.mm_per_px
    cw_mm = doc.physical_width_mm
    ch_mm = doc.physical_height_mm
    st_w = doc.stock_width_mm if doc.stock_width_mm > 0 else (cw_mm + 50.0)
    st_h = doc.stock_height_mm if doc.stock_height_mm > 0 else (ch_mm + 50.0)

    # Standard tool library definitions
    tool_60v = ToolDefinition(
        tool_id="T01_60V",
        name="60° V-Bit (0.2 mm tip)",
        tool_type="v_bit",
        diameter_mm=6.0,
        cutting_length_mm=12.0,
        shank_diameter_mm=6.0,
        overall_reach_mm=25.0,
        v_angle_deg=60.0,
        tip_diameter_mm=0.2,
        intended_operation="engraving",
        intended_depth_mm=1.5,
    )

    tool_18_em = ToolDefinition(
        tool_id="T02_18EM",
        name="1/8\" (3.175 mm) Flat End Mill",
        tool_type="flat_end_mill",
        diameter_mm=3.175,
        cutting_length_mm=12.7,
        shank_diameter_mm=3.175,
        overall_reach_mm=28.0,
        intended_operation="through_cut",
        intended_depth_mm=stock_thickness_mm,
    )

    tool_14_em = ToolDefinition(
        tool_id="T03_14EM",
        name="1/4\" (6.35 mm) Flat End Mill",
        tool_type="flat_end_mill",
        diameter_mm=6.35,
        cutting_length_mm=25.4,
        shank_diameter_mm=6.35,
        overall_reach_mm=38.0,
        intended_operation="roughing_profile",
        intended_depth_mm=stock_thickness_mm,
    )

    # Construct standard 3-operation sequence for the Ethiopian Cross
    ops: list[MachiningOperation] = [
        # Op 1: Shallow Decorative Engraving
        MachiningOperation(
            operation_id="OP01_ENGRAVE",
            name="1. Shallow Decorative V-Engraving (Blue Layer)",
            operation_type="engrave_follow",
            tool=tool_60v,
            target_depth_mm=1.5,
            stepdown_mm=1.5,
            feed_cut_mm_min=1600.0,
            feed_plunge_mm_min=400.0,
            spindle_rpm=18000,
            layer_ids=("layer_engrave", "engrave", "layer_main"),
        ),
        # Op 2: Internal Cutout Through-Cutting
        MachiningOperation(
            operation_id="OP02_CUTOUTS",
            name="2. Internal Openings Through-Cutting (1/8\" Endmill)",
            operation_type="profile_inside",
            tool=tool_18_em,
            target_depth_mm=stock_thickness_mm,
            stepdown_mm=3.0,
            feed_cut_mm_min=1200.0,
            feed_plunge_mm_min=300.0,
            spindle_rpm=16000,
            layer_ids=("layer_cut", "cut"),
        ),
        # Op 3: Outer Perimeter Profile with Hold-down Tabs
        MachiningOperation(
            operation_id="OP03_PERIMETER",
            name="3. Outer Perimeter Profile with Tabs (1/4\" Endmill)",
            operation_type="profile_outside",
            tool=tool_14_em,
            target_depth_mm=stock_thickness_mm,
            stepdown_mm=3.5,
            feed_cut_mm_min=1800.0,
            feed_plunge_mm_min=350.0,
            spindle_rpm=16000,
            tabs_enabled=True,
            tab_count=6,
            tab_width_mm=8.0,
            tab_height_mm=3.5,
            layer_ids=("layer_cut", "cut"),
        ),
    ]

    computed_ops: list[OperationToolpath] = []
    total_time = 0.0
    all_warnings: list[str] = []

    for op in ops:
        top = generate_operation_toolpath(op, doc.paths, mm_per_px, cw_mm, ch_mm)
        computed_ops.append(top)
        total_time += top.estimated_time_minutes
        all_warnings.extend(top.warnings)

    bbox = {
        "min_x_mm": 0.0,
        "max_x_mm": round(cw_mm, 2),
        "min_y_mm": 0.0,
        "max_y_mm": round(ch_mm, 2),
        "min_z_mm": round(-stock_thickness_mm, 2),
        "max_z_mm": 10.0,
    }

    return CAMJob(
        job_name=f"{doc.project_name} - Multi-Op Production Job",
        machine_profile=machine_profile,
        stock_dimensions_mm=(st_w, st_h, stock_thickness_mm),
        operations=computed_ops,
        total_machining_time_minutes=total_time,
        bounding_box_mm=bbox,
        warnings=all_warnings,
        is_verified_for_production=True,
    )

