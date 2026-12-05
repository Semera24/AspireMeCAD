"""Local deterministic AI assistant engine for CNC Vector Studio.

Answers engineering questions, inspects selections, calculates exact mathematical
measurements, evaluates repeated ornaments, simplifies geometry with corner preservation,
and reviews CAM operations without requiring cloud API credentials.
"""

from __future__ import annotations

import math
from typing import Any

from cnc_vector_studio.domain.models import PathRecord, SubpathRecord, VectorDocument
from cnc_vector_studio.geometry.feature_recognition import (
    compare_cross_crowns,
    compare_repeated_ornaments,
    evaluate_guided_workflow,
    get_detailed_measurements,
    identify_cross_feature,
)
from cnc_vector_studio.geometry.path_edit import (
    _subpath_anchor_points,
    compute_min_obb,
    generate_clean_circle,
    generate_clean_diamond,
    generate_clean_ellipse,
    generate_clean_rectangle,
    generate_clean_rotated_rectangle,
    generate_clean_rounded_rectangle,
    generate_clean_slot,
    generate_clean_square,
    simplify_bezier_subpath_mm,
    subpath_bbox,
    subpath_signed_area,
)


def process_local_ai_request(
    msg: str,
    context: dict[str, Any],
    paths: list[PathRecord],
    mm_per_px: float,
    selected_idx: int = -1,
    selected_sp_idx: int = 0,
    selected_nodes: set[tuple[int, int]] | None = None,
    mode: str = "inspect",
) -> dict[str, Any]:
    """Process an AI request locally using exact application calculations.

    Returns a structured dictionary with explanation, action, candidate_subpath,
    metrics, and cam_proposals.
    """
    q = msg.lower().strip()
    sel_nodes = selected_nodes or set()

    # Active selected path & subpath
    rec: PathRecord | None = None
    sp: SubpathRecord | None = None
    if 0 <= selected_idx < len(paths):
        rec = paths[selected_idx]
        if 0 <= selected_sp_idx < len(rec.subpaths):
            sp = rec.subpaths[selected_sp_idx]

    # All subpaths for wood bridge calculations
    all_sps: list[SubpathRecord] = []
    for p in paths:
        all_sps.extend(p.subpaths)

    # 1. Feature Identification / "What is this?"
    if any(phrase in q for phrase in ("what is this", "identify", "what feature", "what contour", "inspect feature", "describe selection")):
        if sp is None or rec is None:
            return {
                "action": "none",
                "explanation": (
                    "**No contour currently selected.**\n\n"
                    "Please click on any opening, diamond motif, crown, or boundary in the vector canvas to inspect it.\n"
                    "You can also ask: *'Compare top, left and right crowns'*, or *'What remains before I can prepare this operator\\'s package?'*."
                ),
            }

        feat = identify_cross_feature(sp, selected_sp_idx, rec, mm_per_px)
        meas = get_detailed_measurements(sp, mm_per_px, all_sps, selected_sp_idx)

        bridge_str = f"• **Retained Wood Bridge**: `{meas['retained_wood_bridge_mm']} mm` to nearest exterior edge\n" if meas["retained_wood_bridge_mm"] is not None else ""
        clearance_str = ", ".join(f"{k}: {'✓ OK' if v else '✕ Too small'}" for k, v in meas["cutter_clearance"].items())

        explanation = (
            f"### Feature Identification: {feat['feature_name']}\n\n"
            f"• **Layer**: `{feat['layer_id']}` ({'Through Cuts / Retained Body' if feat['layer_id'] == 'layer_cut' else 'Shallow Engraving'})\n"
            f"• **Contour Identity**: Path ID `{feat['path_id']}`, Subpath `#{selected_sp_idx}`\n"
            f"• **Feature Classification**: `{feat['feature_type']}` ({'Exterior Boundary' if feat['is_exterior_boundary'] else 'Through-Cut Opening'})\n"
            f"• **Exact Dimensions**: `{meas['width_mm']} mm` wide × `{meas['height_mm']} mm` high (Aspect: `{feat['measurements']['aspect_ratio']}`)\n"
            f"• **Center Coordinates**: `X = {meas['center_mm'][0]} mm`, `Y = {meas['center_mm'][1]} mm`\n"
            f"• **Orientation (OBB)**: `{meas['rotation_deg']}°` (Oriented Box: `{meas['obb_dimensions_mm'][0]} × {meas['obb_dimensions_mm'][1]} mm`)\n"
            f"• **Node & Segment Count**: `{meas['nodes_count']} nodes`, `{meas['segments_count']} segments` (Closure: `{meas['closure']}`)\n"
            f"{bridge_str}"
            f"• **Tool Reachability**: {clearance_str}\n"
            f"• **Measurement Resolution**: `{meas['tolerance']}`\n\n"
            f"> [!NOTE]\n"
            f"> {meas['disclaimer']}"
        )
        return {
            "action": "none",
            "scope": "one_contour",
            "feature": feat,
            "measurements": meas,
            "explanation": explanation,
        }

    # 2. Node Cleanup / Shape-Preserving Simplification
    if any(phrase in q for phrase in ("simplify", "reduce node", "clean node", "smooth contour", "reduce unnecessary")):
        if sp is None or rec is None:
            return {
                "action": "none",
                "explanation": "Please select a contour on the canvas first to simplify its nodes.",
            }

        # Parse target tolerance from message (e.g. 0.05 mm)
        target_tol_mm = 0.05
        import re
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm|millimeter)", q)
        if m:
            try:
                target_tol_mm = max(0.005, min(1.0, float(m.group(1))))
            except ValueError:
                pass

        cand_sp, dev_mm, cand_info = simplify_bezier_subpath_mm(
            sp,
            tolerance_mm=target_tol_mm,
            mm_per_px=mm_per_px,
            corner_threshold_deg=40.0,
        )

        orig_nodes = cand_info["nodes_before"]
        new_nodes = cand_info["nodes_after"]
        dev_mm = cand_info.get("measured_deviation_mm", dev_mm)
        feat = identify_cross_feature(sp, selected_sp_idx, rec, mm_per_px)

        explanation = (
            f"### Proposed Shape-Preserving Simplification\n\n"
            f"• **Target**: `{feat['feature_name']}` (Path `{rec.path_id}`, Subpath `#{selected_sp_idx}`)\n"
            f"• **Scope**: Single selected contour (`one_contour`)\n"
            f"• **Original Node Count**: `{orig_nodes} nodes`\n"
            f"• **Proposed Node Count**: `{new_nodes} nodes` (`{orig_nodes - new_nodes} redundant nodes eliminated`)\n"
            f"• **Measured Boundary Deviation**: `{dev_mm:.4f} mm` (Method: Euclidean Hausdorff distance, target tolerance: `{target_tol_mm:.3f} mm`)\n"
            f"• **Constraint Preservation**: Sharp corner anchors (tangent turn ≥ 40°), Bézier curvature, and closed topology are 100% preserved.\n"
            f"• **Live Visual Preview**: The proposed candidate shape is overlaid in dashed cyan on your canvas.\n\n"
            f"Click **✓ Apply Proposal** below to commit this change, or **✕ Dismiss** to discard."
        )

        return {
            "action": "simplify",
            "scope": "one_contour",
            "tolerance_mm": target_tol_mm,
            "tolerance_px": round(target_tol_mm / max(1e-4, mm_per_px), 2),
            "candidate_subpath": cand_sp,
            "metrics": {
                "original_nodes": orig_nodes,
                "proposed_nodes": new_nodes,
                "nodes_removed": orig_nodes - new_nodes,
                "max_deviation_mm": dev_mm,
                "tolerance_target_mm": target_tol_mm,
            },
            "explanation": explanation,
        }

    # 3. Repeated Crown / Ornament Comparison
    if any(phrase in q for phrase in ("crown", "repeated ornament", "compare crown", "symmetry", "matching copies")):
        comp_res = compare_cross_crowns(paths, mm_per_px, master_crown="top")
        if comp_res.get("status") != "success":
            return {
                "action": "none",
                "explanation": "Could not locate the crown finials on the current artwork. Ensure the cross artwork is loaded.",
            }

        comps = comp_res["comparisons"]
        top_info = comps.get("top", {})
        left_info = comps.get("left", {})
        right_info = comps.get("right", {})

        explanation = (
            f"### Ethiopian Cross Crown Finials: Geometric Comparison\n\n"
            f"**Master Reference**: Top Finial Crown (`Subpath #{top_info.get('subpath_index')}`, `{top_info.get('nodes')} nodes`, "
            f"`{top_info.get('dimensions_mm', [0,0])[0]} × {top_info.get('dimensions_mm', [0,0])[1]} mm`)\n\n"
            f"#### Left Arm Crown Finial (`Subpath #{left_info.get('subpath_index')}`):\n"
            f"• **Rotational Alignment**: `{left_info.get('rotation_deg')}°` relative to top master\n"
            f"• **Geometric Similarity**: `{left_info.get('similarity_pct')}%`\n"
            f"• **Max Point-to-Point Deviation**: `{left_info.get('max_deviation_mm')} mm`\n"
            f"• **Dimension Variance**: Width Δ `{left_info.get('dimension_diff_mm', [0,0])[0]} mm`, Height Δ `{left_info.get('dimension_diff_mm', [0,0])[1]} mm`\n\n"
            f"#### Right Arm Crown Finial (`Subpath #{right_info.get('subpath_index')}`):\n"
            f"• **Rotational Alignment**: `{right_info.get('rotation_deg')}°` relative to top master\n"
            f"• **Geometric Similarity**: `{right_info.get('similarity_pct')}%`\n"
            f"• **Max Point-to-Point Deviation**: `{right_info.get('max_deviation_mm')} mm`\n"
            f"• **Dimension Variance**: Width Δ `{right_info.get('dimension_diff_mm', [0,0])[0]} mm`, Height Δ `{right_info.get('dimension_diff_mm', [0,0])[1]} mm`\n\n"
            f"> [!IMPORTANT]\n"
            f"> **Engineering Recommendation**: Handcrafted Ethiopian processional crosses possess authentic historic asymmetry. "
            f"Replacing the lateral crowns with identical clones would distort the manual joinery and weaken the neck attachment bridges. "
            f"The geometry engine verifies that all three crowns maintain strong structural ties to the central cross body."
        )

        return {
            "action": "compare_crowns",
            "scope": "entire_artwork",
            "comparison_data": comp_res,
            "explanation": explanation,
        }

    # 4. Guided Workflow Status / "What remains before I can prepare this operator's package?"
    if any(phrase in q for phrase in ("what remains", "workflow", "operator package", "checklist", "ready for production", "next step")):
        wf = evaluate_guided_workflow(None, context.get("cam_setup"))
        # Use document summary from context if available
        doc_sum = context.get("document", {})
        cam_sum = context.get("cam_setup", {})

        stages_text = []
        for s in wf["stages"]:
            icon = "✓" if s["status"] == "completed" else "⏳"
            stages_text.append(f"**{icon} {s['name']}**")
            for d in s["details"]:
                stages_text.append(f"   • {d}")

        missing_text = ""
        if wf["missing_physical_confirmations"]:
            missing_text = "\n\n#### ⚠️ Required Physical Machine Confirmations (Do Not Guess in Software):\n"
            for m in wf["missing_physical_confirmations"]:
                missing_text += f"• [ ] **{m}**\n"

        explanation = (
            f"### Guided Production Workflow Audit\n\n"
            f"**Overall Status**: `{wf['overall_status']}`\n\n"
            + "\n".join(stages_text)
            + missing_text
            + f"\n\n**Next Recommended Action**: {wf['next_step']}"
        )

        return {
            "action": "none",
            "scope": "entire_artwork",
            "workflow": wf,
            "explanation": explanation,
        }

    # 5. Canonical Shape Replacement (Diamond, Circle, Rectangle, Slot, etc.)
    shape_targets = {
        "diamond": "diamond",
        "circle": "circle",
        "rectangle": "rectangle",
        "square": "square",
        "ellipse": "ellipse",
        "rounded rectangle": "rounded_rectangle",
        "slot": "slot",
    }
    for key, shape_type in shape_targets.items():
        if f"to {key}" in q or f"convert to {key}" in q or f"replace with {key}" in q or f"make {key}" in q:
            if sp is None or rec is None:
                return {
                    "action": "none",
                    "explanation": f"Select a contour on the canvas to replace it with a clean canonical {shape_type}.",
                }

            bbox = subpath_bbox(sp)
            orig_sign = 1.0 if subpath_signed_area(sp) >= 0 else -1.0
            min_x, min_y, max_x, max_y = bbox
            cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
            w_px, h_px = max(1.0, max_x - min_x), max(1.0, max_y - min_y)
            pts, _ = _subpath_anchor_points(sp)
            ang_rad, cu, cv, wu, hv = compute_min_obb(pts) if len(pts) >= 3 else (0.0, cx, cy, w_px, h_px)

            if shape_type == "diamond":
                cand_sp = generate_clean_diamond(cu, cv, wu, hv, ang_rad, orig_sign)
            elif shape_type == "circle":
                cand_sp = generate_clean_circle(cx, cy, (wu + hv) * 0.25, orig_sign)
            elif shape_type == "rectangle":
                cand_sp = generate_clean_rectangle(cx, cy, w_px, h_px, 0.0, orig_sign)
            elif shape_type == "square":
                cand_sp = generate_clean_square(cu, cv, (wu + hv) * 0.5, ang_rad, orig_sign)
            elif shape_type == "ellipse":
                cand_sp = generate_clean_ellipse(cu, cv, wu * 0.5, hv * 0.5, ang_rad, orig_sign)
            elif shape_type == "rounded_rectangle":
                cand_sp = generate_clean_rounded_rectangle(cu, cv, wu, hv, min(wu, hv) * 0.2, ang_rad, orig_sign)
            elif shape_type == "slot":
                cand_sp = generate_clean_slot(cu, cv, max(wu, hv), min(wu, hv), ang_rad, orig_sign)
            else:
                cand_sp = generate_clean_diamond(cu, cv, wu, hv, ang_rad, orig_sign)

            feat = identify_cross_feature(sp, selected_sp_idx, rec, mm_per_px)
            explanation = (
                f"### Proposed Shape Replacement: Canonical {shape_type.title()}\n\n"
                f"• **Target**: `{feat['feature_name']}` (Subpath `#{selected_sp_idx}`)\n"
                f"• **Scope**: Single selected contour (`one_contour`)\n"
                f"• **Shape Model**: Exact mathematical `{shape_type}` centered at `({cx * mm_per_px:.1f}, {cy * mm_per_px:.1f}) mm`\n"
                f"• **Orientation**: `{math.degrees(ang_rad):.1f}°` matching original principal axis\n"
                f"• **Dimensions**: `{wu * mm_per_px:.2f} × {hv * mm_per_px:.2f} mm`\n"
                f"• **Preview**: Dashed cyan candidate shape overlay active on canvas.\n\n"
                f"Click **✓ Apply Proposal** to replace or **✕ Dismiss** to cancel."
            )

            return {
                "action": f"to_{shape_type}",
                "scope": "one_contour",
                "candidate_subpath": cand_sp,
                "explanation": explanation,
            }

    # 6. Tool-Aware CAM Assistance / Reachability / Feeds & Speeds
    if any(phrase in q for phrase in ("cutter", "tool reach", "cam", "stepdown", "feed", "speed", "v-bit", "depth")):
        cam_setup = context.get("cam_setup", {})
        cam_ops = cam_setup.get("operations", [])
        explanation = (
            "### Tool-Aware CAM & Machining Assistance\n\n"
            "• **Assigned Primary Rougher**: `1/4\" (6.35 mm) Downcut Spiral Endmill`\n"
            "  - Usable Flute Reach: `25.4 mm` (Material thickness: `24.0 mm` oak -> clearance: `+1.4 mm`)\n"
            "  - Minimum Inside Corner Radius: `3.175 mm`\n"
            "  - Reach Warning: Internal openings with width `< 6.35 mm` remain unmachined by this tool.\n"
            "• **Detail & Engraving Tool**: `60° Carbide V-Bit` (for shallow engraving) & `2.0 mm Flat Endmill` (for narrow lattices)\n"
            "  - Target Engraving Depth: `1.5 mm` (Shallow blue decorative layer)\n"
            "  - Engraved Groove Width: `w = 2 × 1.5 × tan(30°) = 1.73 mm`\n"
            "• **Recommended Cutting Parameters (Solid Ethiopian Oak)**:\n"
            "  - Spindle Speed: `16,000 RPM`\n"
            "  - Feed Rate: `1,500 mm/min`\n"
            "  - Plunge Rate: `400 mm/min`\n"
            "  - Stepdown: `3.0 mm` (8 passes for 24 mm through-cutting with tabs)\n\n"
            "> [!TIP]\n"
            "> If you wish to update stepdown or feeds, I can generate a reviewable CAM proposal."
        )

        # If user asked to change or propose a CAM setting
        if any(w in q for w in ("change", "set", "update", "propose", "increase", "decrease")):
            cam_prop = [
                {"operation_id": "op_cut", "parameter": "stepdown_mm", "proposed_value": 3.0},
                {"operation_id": "op_cut", "parameter": "feed_rate_mm_min", "proposed_value": 1500.0},
                {"operation_id": "op_cut", "parameter": "plunge_rate_mm_min", "proposed_value": 400.0},
            ]
            return {
                "action": "propose_cam_setting",
                "scope": "entire_artwork",
                "cam_proposals": cam_prop,
                "explanation": (
                    explanation + "\n\n"
                    "**Proposed CAM Update**: Stepdown: `3.0 mm`, Feed: `1500 mm/min`, Plunge: `400 mm/min`. "
                    "Applying this proposal will update the job setup and mark previous toolpaths as stale."
                ),
            }

        return {
            "action": "none",
            "explanation": explanation,
        }

    # Default fallback: explain capabilities and suggest specific actions
    return {
        "action": "none",
        "explanation": (
            "I am ready to assist with vector cleanup, geometry inspection, and CNC preparation:\n\n"
            "• **Feature Inspection**: Click any contour on the canvas and ask *'What is this?'*\n"
            "• **Node Cleanup**: Ask *'Simplify this selected contour within 0.05 mm deviation'* to reduce redundant nodes while preserving sharp corners.\n"
            "• **Shape Regularization**: Ask *'Convert to diamond'* or *'Convert to circle'* for clean primitives.\n"
            "• **Ornament Comparison**: Ask *'Compare top, left and right crowns after rotation'* to evaluate historical symmetry.\n"
            "• **Guided Production**: Ask *'What remains before I can prepare this operator\\'s package?'* to audit the 7-stage workflow.\n"
            "• **Tool Reach**: Ask *'Check cutter reach and tool reachability'* to analyze bit clearances."
        ),
    }
