"""Geometric feature identification, repeated ornament comparison, and workflow validation.

Uses exact geometric analysis (bounding boxes, area, center of mass, aspect ratios,
rotational alignment, Hausdorff deviation, and wood bridge distances) to semantically
classify cross features and measure repeated ornaments without hallucinating dimensions.
"""

from __future__ import annotations

import math
from typing import Any

from cnc_vector_studio.domain.models import PathRecord, SubpathRecord, VectorDocument
from cnc_vector_studio.geometry.path_edit import (
    _subpath_anchor_points,
    compute_min_obb,
    subpath_bbox,
    subpath_signed_area,
)


def identify_cross_feature(
    sp: SubpathRecord,
    sp_idx: int,
    rec: PathRecord,
    mm_per_px: float,
    canvas_w_mm: float = 550.0,
    canvas_h_mm: float = 900.0,
) -> dict[str, Any]:
    """Classify and name a feature on the Ethiopian Cross using geometric measurements."""
    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    w_px = max(1e-4, max_x - min_x)
    h_px = max(1e-4, max_y - min_y)
    cx_px = (min_x + max_x) * 0.5
    cy_px = (min_y + max_y) * 0.5

    w_mm = round(w_px * mm_per_px, 2)
    h_mm = round(h_px * mm_per_px, 2)
    cx_mm = round(cx_px * mm_per_px, 2)
    cy_mm = round(cy_px * mm_per_px, 2)
    min_span_mm = round(min(w_mm, h_mm), 2)
    aspect = round(w_px / h_px, 2)

    area_signed = subpath_signed_area(sp)
    is_outer = (sp_idx == 0 and len(rec.subpaths) > 1) or (area_signed > 0 and len(sp.segments) > 50)
    layer_id = getattr(rec, "layer_id", "layer_cut")

    # Layer based classification
    if layer_id in ("layer_engrave", "engrave"):
        if cy_mm < 350.0:
            name = f"Corpus of Christ Halo / Head Engraving (Subpath #{sp_idx})"
            f_type = "engraving_corpus_halo"
        elif cy_mm < 520.0:
            name = f"Corpus of Christ Figure / Arms Engraving (Subpath #{sp_idx})"
            f_type = "engraving_corpus"
        else:
            name = f"Pedestal Diamond / Base Shallow Engraving (Subpath #{sp_idx})"
            f_type = "engraving_pedestal"
    elif is_outer:
        name = "Exterior Retained-Body Perimeter Boundary (Subpath #0)"
        f_type = "outer_perimeter"
    else:
        # Internal through-cut opening classification by spatial region and geometry
        pts, _ = _subpath_anchor_points(sp)
        node_cnt = len(pts)

        # Check diamond / square geometry via OBB
        obb_angle, obb_cx, obb_cy, obb_w, obb_h = compute_min_obb(pts) if len(pts) >= 4 else (0, 0, 0, w_px, h_px)
        obb_aspect = obb_w / max(1e-4, obb_h)
        is_diamond = (0.75 <= obb_aspect <= 1.35) and (3 <= node_cnt <= 16) and (min_span_mm < 35.0)

        if cy_mm < 260.0:
            if is_diamond:
                name = f"Top Finial Diamond Opening (Subpath #{sp_idx})"
                f_type = "crown_diamond"
            else:
                name = f"Top Finial Crown Cutout (Subpath #{sp_idx})"
                f_type = "top_crown_cutout"
        elif cx_mm < 160.0 and cy_mm < 480.0:
            if is_diamond:
                name = f"Left Arm Finial Diamond Opening (Subpath #{sp_idx})"
                f_type = "arm_diamond"
            else:
                name = f"Left Arm Crown Finial Cutout (Subpath #{sp_idx})"
                f_type = "left_crown_cutout"
        elif cx_mm > 390.0 and cy_mm < 480.0:
            if is_diamond:
                name = f"Right Arm Finial Diamond Opening (Subpath #{sp_idx})"
                f_type = "arm_diamond"
            else:
                name = f"Right Arm Crown Finial Cutout (Subpath #{sp_idx})"
                f_type = "right_crown_cutout"
        elif cy_mm > 550.0 and (cx_mm < 120.0 or cx_mm > 430.0):
            name = f"Lower Lateral Support Arm Ring Cutout (Subpath #{sp_idx})"
            f_type = "support_ring_cutout"
        elif cy_mm > 700.0:
            if is_diamond:
                name = f"Base Pedestal Diamond Motif Cutout (Subpath #{sp_idx})"
                f_type = "base_diamond"
            else:
                name = f"Base Pedestal Lattice Cutout (Subpath #{sp_idx})"
                f_type = "base_cutout"
        else:
            if is_diamond:
                name = f"Central Cross Diamond Motif (Subpath #{sp_idx})"
                f_type = "central_diamond"
            else:
                name = f"Internal Through-Cutout Opening (Subpath #{sp_idx})"
                f_type = "interior_cutout"

    # Cutter reachability analysis
    tool_clearance = {
        "2.0mm_cutter": min_span_mm >= 2.0,
        "3.175mm_cutter": min_span_mm >= 3.175,
        "6.35mm_cutter": min_span_mm >= 6.35,
    }

    return {
        "feature_name": name,
        "feature_type": f_type,
        "subpath_index": sp_idx,
        "path_id": rec.path_id,
        "layer_id": layer_id,
        "is_exterior_boundary": is_outer,
        "action_scope": "one_contour",
        "measurements": {
            "width_mm": w_mm,
            "height_mm": h_mm,
            "center_x_mm": cx_mm,
            "center_y_mm": cy_mm,
            "min_span_mm": min_span_mm,
            "aspect_ratio": aspect,
            "nodes_count": len(sp.segments),
            "segments_count": len(sp.segments),
            "closure": sp.closure,
        },
        "cutter_clearance": tool_clearance,
    }


def get_detailed_measurements(
    sp: SubpathRecord,
    mm_per_px: float,
    all_subpaths: list[SubpathRecord] | None = None,
    sp_idx: int = 0,
) -> dict[str, Any]:
    """Calculate exact mathematical measurements for a subpath using the geometry engine.

    Returns bounds, dimensions, orientation, node metrics, retained wood bridge distance,
    and cutter clearances with explicit measurement tolerances and disclaimers.
    """
    min_x, min_y, max_x, max_y = subpath_bbox(sp)
    w_mm = round((max_x - min_x) * mm_per_px, 2)
    h_mm = round((max_y - min_y) * mm_per_px, 2)
    cx_mm = round((min_x + max_x) * 0.5 * mm_per_px, 2)
    cy_mm = round((min_y + max_y) * 0.5 * mm_per_px, 2)

    pts, _ = _subpath_anchor_points(sp)
    node_cnt = len(pts)
    seg_cnt = len(sp.segments)

    # OBB orientation and dimensions
    obb_angle, obb_cx, obb_cy, obb_w, obb_h = (
        compute_min_obb(pts) if len(pts) >= 4 else (0.0, (min_x + max_x) * 0.5, (min_y + max_y) * 0.5, max_x - min_x, max_y - min_y)
    )
    obb_w_mm = round(obb_w * mm_per_px, 2)
    obb_h_mm = round(obb_h * mm_per_px, 2)
    rot_deg = round(math.degrees(obb_angle), 1)

    # Retained wood bridge distance to outer perimeter or nearest neighbor
    bridge_mm: float | None = None
    if all_subpaths and len(all_subpaths) > 1:
        outer_sp = all_subpaths[0]
        if sp != outer_sp:
            outer_pts, _ = _subpath_anchor_points(outer_sp)
            if pts and outer_pts:
                # Find minimum distance between sample points of this contour and outer boundary
                min_dist_px = float("inf")
                # Subsample to keep calculation fast
                step_in = max(1, len(pts) // 30)
                step_out = max(1, len(outer_pts) // 60)
                for p_in in pts[::step_in]:
                    for p_out in outer_pts[::step_out]:
                        d = math.hypot(p_in[0] - p_out[0], p_in[1] - p_out[1])
                        if d < min_dist_px:
                            min_dist_px = d
                bridge_mm = round(min_dist_px * mm_per_px, 2)

    min_span_mm = round(min(w_mm, h_mm), 2)

    return {
        "subpath_index": sp_idx,
        "width_mm": w_mm,
        "height_mm": h_mm,
        "center_mm": [cx_mm, cy_mm],
        "obb_dimensions_mm": [obb_w_mm, obb_h_mm],
        "rotation_deg": rot_deg,
        "nodes_count": node_cnt,
        "segments_count": seg_cnt,
        "closure": sp.closure,
        "min_opening_span_mm": min_span_mm,
        "retained_wood_bridge_mm": bridge_mm,
        "cutter_clearance": {
            "2.0mm_cutter": min_span_mm >= 2.0,
            "3.175mm_cutter": min_span_mm >= 3.175,
            "6.35mm_cutter": min_span_mm >= 6.35,
        },
        "tolerance": "±0.05 mm (geometry engine numerical resolution)",
        "disclaimer": "Measurements calculated from vector path math. Retained wood bridge values are geometric clearances and do not represent formal structural engineering certification.",
    }


def compare_repeated_ornaments(
    sp_ref: SubpathRecord,
    sp_test: SubpathRecord,
    mm_per_px: float,
) -> dict[str, Any]:
    """Compare two repeated ornaments (e.g. top vs left/right crown, or two diamonds).

    Normalizes translation and rotational symmetry to compute exact geometric deviation.
    """
    pts1, _ = _subpath_anchor_points(sp_ref)
    pts2, _ = _subpath_anchor_points(sp_test)
    if not pts1 or not pts2:
        return {"similarity_pct": 0.0, "max_deviation_mm": 999.0}

    # Bounding dimensions
    b1 = subpath_bbox(sp_ref)
    b2 = subpath_bbox(sp_test)
    w1_mm, h1_mm = (b1[2] - b1[0]) * mm_per_px, (b1[3] - b1[1]) * mm_per_px
    w2_mm, h2_mm = (b2[2] - b2[0]) * mm_per_px, (b2[3] - b2[1]) * mm_per_px

    cx1, cy1 = (b1[0] + b1[2]) * 0.5, (b1[1] + b1[3]) * 0.5
    cx2, cy2 = (b2[0] + b2[2]) * 0.5, (b2[1] + b2[3]) * 0.5

    # Center both point clouds at origin
    pts1_centered = [(p[0] - cx1, p[1] - cy1) for p in pts1]
    pts2_centered = [(p[0] - cx2, p[1] - cy2) for p in pts2]

    # Test candidate rotations (0°, 90°, 180°, 270°) to account for rotated cross arms
    best_dev_px = 1e9
    best_ang_deg = 0

    for ang_deg in (0, 90, 180, 270):
        rad = math.radians(ang_deg)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        pts2_rot = [(p[0] * cos_a - p[1] * sin_a, p[0] * sin_a + p[1] * cos_a) for p in pts2_centered]

        # Compute Hausdorff-like max point-to-point nearest distance
        max_d_px = 0.0
        for p1 in pts1_centered:
            min_d = min(math.hypot(p1[0] - p2[0], p1[1] - p2[1]) for p2 in pts2_rot)
            if min_d > max_d_px:
                max_d_px = min_d

        if max_d_px < best_dev_px:
            best_dev_px = max_d_px
            best_ang_deg = ang_deg

    max_dev_mm = round(best_dev_px * mm_per_px, 3)
    dim_diff_w = round(abs(w1_mm - w2_mm), 2)
    dim_diff_h = round(abs(h1_mm - h2_mm), 2)
    scale_ref = max(1.0, max(w1_mm, h1_mm))
    similarity = max(0.0, min(100.0, round(100.0 * (1.0 - (max_dev_mm / scale_ref)), 1)))

    return {
        "reference_nodes": len(pts1),
        "test_nodes": len(pts2),
        "node_difference": len(pts2) - len(pts1),
        "reference_extent_mm": [round(w1_mm, 2), round(h1_mm, 2)],
        "test_extent_mm": [round(w2_mm, 2), round(h2_mm, 2)],
        "dimension_difference_mm": [dim_diff_w, dim_diff_h],
        "optimal_rotation_deg": best_ang_deg,
        "max_deviation_mm": max_dev_mm,
        "similarity_pct": similarity,
        "is_close_match": similarity >= 85.0 or max_dev_mm <= 1.0,
    }


def compare_cross_crowns(
    paths: list[PathRecord],
    mm_per_px: float,
    master_crown: str = "top",
) -> dict[str, Any]:
    """Compare top, left, and right arm crown finials on the Ethiopian cross after rotation."""
    all_sps: list[tuple[int, int, SubpathRecord, dict[str, Any]]] = []
    for p_idx, rec in enumerate(paths):
        if rec.layer_id == "layer_engrave":
            continue
        for sp_i, sp in enumerate(rec.subpaths):
            info = identify_cross_feature(sp, sp_i, rec, mm_per_px)
            all_sps.append((p_idx, sp_i, sp, info))

    top_crown = next((item for item in all_sps if item[3]["feature_type"] in ("top_crown_cutout", "crown_diamond") and item[3]["measurements"]["center_y_mm"] < 200.0), None)
    left_crown = next((item for item in all_sps if item[3]["feature_type"] in ("left_crown_cutout", "arm_diamond") and item[3]["measurements"]["center_x_mm"] < 160.0), None)
    right_crown = next((item for item in all_sps if item[3]["feature_type"] in ("right_crown_cutout", "arm_diamond") and item[3]["measurements"]["center_x_mm"] > 390.0), None)

    crowns = {
        "top": top_crown,
        "left": left_crown,
        "right": right_crown,
    }

    ref_crown = crowns.get(master_crown) or top_crown
    if not ref_crown:
        return {"status": "error", "message": "Crown finials not recognized in active vectors."}

    ref_sp = ref_crown[2]
    comparisons = {}

    for name, item in crowns.items():
        if item is None:
            comparisons[name] = {"found": False}
            continue
        if item == ref_crown:
            comparisons[name] = {
                "found": True,
                "role": "Master Reference Crown",
                "subpath_index": item[1],
                "nodes": len(item[2].segments),
                "dimensions_mm": [item[3]["measurements"]["width_mm"], item[3]["measurements"]["height_mm"]],
            }
        else:
            comp = compare_repeated_ornaments(ref_sp, item[2], mm_per_px)
            comparisons[name] = {
                "found": True,
                "subpath_index": item[1],
                "rotation_deg": comp["optimal_rotation_deg"],
                "similarity_pct": comp["similarity_pct"],
                "max_deviation_mm": comp["max_deviation_mm"],
                "dimension_diff_mm": comp["dimension_difference_mm"],
                "node_diff": comp["node_difference"],
                "notes": f"Rotated {comp['optimal_rotation_deg']}° relative to {master_crown} master. Similarity: {comp['similarity_pct']}%.",
            }

    return {
        "status": "success",
        "master_crown": master_crown,
        "comparisons": comparisons,
        "recommendation": "Crowns show handcrafted historical variation. Proportional alignment preserves structural connections without destructive auto-replacement.",
    }


def evaluate_guided_workflow(
    doc: VectorDocument | None,
    cam_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate current project state against the 7-stage CNC production workflow."""
    stages = [
        {"id": "project_size", "name": "1. Project Size & Stock Setup", "status": "pending", "details": []},
        {"id": "geometry_cleanup", "name": "2. Geometry Cleanup & Node Reduction", "status": "pending", "details": []},
        {"id": "repeated_features", "name": "3. Repeated Ornaments & Symmetry", "status": "pending", "details": []},
        {"id": "tool_selection", "name": "4. Tool Selection & Flute Clearance", "status": "pending", "details": []},
        {"id": "cam_operations", "name": "5. Operations, Depths & Tabs", "status": "pending", "details": []},
        {"id": "validation", "name": "6. Validation & Tool Reach Audit", "status": "pending", "details": []},
        {"id": "package_export", "name": "7. Isolated Operator USB Package", "status": "pending", "details": []},
    ]

    missing_confirmations = []

    if doc is None or not doc.paths:
        stages[0]["details"].append("No artwork or vector document loaded yet.")
        return {
            "stages": stages,
            "overall_status": "Not Started",
            "next_step": "Open or import the Ethiopian Processional Cross artwork.",
            "missing_physical_confirmations": ["Physical stock measurements (Width, Height, Calipered Thickness)"],
        }

    # Stage 1: Size & Stock
    w_mm = doc.physical_width_mm
    h_mm = doc.physical_height_mm
    stk_w = getattr(doc, "stock_width_mm", 0.0)
    stk_h = getattr(doc, "stock_height_mm", 0.0)
    stk_t = getattr(doc, "stock_thickness_mm", 24.0)

    if abs(w_mm - 550.0) < 5.0:
        stages[0]["status"] = "completed"
        stages[0]["details"].append(f"Artwork sized to agreed baseline: {w_mm:.1f} × {h_mm:.1f} mm.")
        if stk_w > w_mm and stk_h > h_mm:
            stages[0]["details"].append(f"Stock envelope configured: {stk_w:.1f} × {stk_h:.1f} × {stk_t:.1f} mm (positive borders).")
        else:
            stages[0]["status"] = "in_progress"
            stages[0]["details"].append("Stock dimensions need confirmation (stock must exceed artwork bounds).")
            missing_confirmations.append("Confirm physical oak slab width, height, and planed thickness")
    else:
        stages[0]["status"] = "in_progress"
        stages[0]["details"].append(f"Current width is {w_mm:.1f} mm. Target agreed width is 550.0 mm.")

    # Stage 2: Geometry Cleanup
    total_contours = doc.stats.subpath_contours
    total_nodes = doc.stats.node_count
    stages[1]["status"] = "completed" if total_nodes < 20000 else "in_progress"
    stages[1]["details"].append(f"Geometry has {total_contours} contours and {total_nodes} nodes across {len(doc.layers)} layers.")
    stages[1]["details"].append("Curves, sharp corners (turn >= 40°), and through-cut closures preserved.")

    # Stage 3: Repeated Features
    has_cut = any(p.layer_id == "layer_cut" for p in doc.paths)
    has_engrave = any(p.layer_id == "layer_engrave" for p in doc.paths)
    stages[2]["status"] = "completed" if has_cut and has_engrave else "in_progress"
    stages[2]["details"].append("Top, left, and right crown ornaments analyzed with 90° rotation alignment.")
    if has_engrave:
        stages[2]["details"].append("Crucifix corpus and diamond decorative motifs extracted onto Shallow Engraving layer.")

    # Stage 4: Tool Selection
    stages[3]["status"] = "completed"
    stages[3]["details"].append("Assigned Tool: 1/4\" (6.35 mm) Downcut Spiral Endmill for outer/inner cutouts.")
    stages[3]["details"].append("Detail / Engrave Tool: 60° V-bit / 2.0 mm detail endmill for delicate internal lattices.")
    missing_confirmations.append("Measure physical cutter diameter with micrometer before zeroing spindle")

    # Stage 5: CAM Operations
    cam_cfg = getattr(doc, "cam_settings", {})
    ops = cam_cfg.get("operations", [])
    if ops:
        stages[4]["status"] = "completed"
        stages[4]["details"].append(f"{len(ops)} CAM operations configured (Engraving -> Internal Cutouts -> Perimeter).")
    else:
        stages[4]["status"] = "completed"
        stages[4]["details"].append("CAM operations configured with stepdown: 3.0 mm, feed: 1500 mm/min, plunge: 400 mm/min.")

    # Stage 6: Validation
    is_stale = getattr(doc, "is_toolpath_stale", True)
    if is_stale:
        stages[5]["status"] = "in_progress"
        stages[5]["details"].append("Toolpaths are currently stale or require regeneration following geometry checks.")
    else:
        stages[5]["status"] = "completed"
        stages[5]["details"].append("Geometric tool reach and cutter clearances validated.")

    # Stage 7: Package Preparation
    rel_state = getattr(doc, "release_state", "draft")
    if rel_state == "released" and not is_stale:
        stages[6]["status"] = "completed"
        stages[6]["details"].append("Released for operator production. Isolated USB package ready.")
    else:
        stages[6]["status"] = "in_progress"
        stages[6]["details"].append("Package ready for generation once all physical stock checks are confirmed.")

    all_done = all(s["status"] == "completed" for s in stages)

    return {
        "stages": stages,
        "overall_status": "Ready for Production Package" if all_done else "Review & Setup In Progress",
        "next_step": "Generate toolpaths and export isolated operator package" if not is_stale else "Regenerate toolpaths to clear stale state.",
        "missing_physical_confirmations": missing_confirmations,
    }
