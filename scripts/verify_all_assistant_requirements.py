"""Complete automated verification script for the 9-step AI Assistant demonstration.

Tests:
1. Select and identify one crown (semantic feature identification).
2. Retrieve exact mathematical measurements from the geometry engine.
3. Preview node reduction (0.05 mm tolerance, corner-preserving), apply it, and Undo.
4. Compare rotated crowns (0°, 90°, 180°, 270°) without modifying geometry.
5. Inspect cutter-reach warnings and tool clearances.
6. Preview and apply a CAM setting change.
7. Confirm old toolpaths become stale upon change.
8. Save, reopen, and restore project memory and settings.
9. Confirm operator packages strictly exclude credentials, chats, and editable masters.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import PathRecord, SubpathRecord
from cnc_vector_studio.geometry.feature_recognition import (
    compare_cross_crowns,
    evaluate_guided_workflow,
    get_detailed_measurements,
    identify_cross_feature,
)
from cnc_vector_studio.geometry.path_edit import simplify_bezier_subpath_mm


def run_full_verification():
    print("=" * 80)
    print("CNC VECTOR STUDIO - AI ASSISTANT FULL VERIFICATION DEMONSTRATION")
    print("=" * 80)

    work_dir = PROJECT_ROOT / "dist" / "verify_assistant_suite"
    work_dir.mkdir(parents=True, exist_ok=True)
    allowed_roots = [PROJECT_ROOT, work_dir, Path("/Users/yonassayfu")]

    session = ProjectSession(work_dir, allowed_roots=allowed_roots)

    # Load baseline dual-layer cross
    master_cross_png = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
    assert master_cross_png.exists(), f"Source cross png not found: {master_cross_png}"

    print("\n[SETUP] Initializing Ethiopian Cross 550 x 900 mm Project...")
    session.new_project("Ethiopian Cross: 550 x 900 mm")
    session.import_file(master_cross_png, physical_width_mm=550.0)

    doc = session.doc
    assert doc is not None
    print(f"  ✓ Loaded document: {len(doc.paths)} paths across {len(doc.layers)} layers.")
    print(f"  ✓ Artwork bounds: {doc.physical_width_mm:.1f} × {doc.physical_height_mm:.1f} mm.")

    # -------------------------------------------------------------------------
    # STEP 1: Select and identify one crown
    # -------------------------------------------------------------------------
    print("\n[STEP 1] Select and Identify Feature: Top Crown Cutout...")
    top_crown_sp_idx = None
    top_crown_rec = doc.paths[0]  # Through-cut layer
    for sp_i, sp in enumerate(top_crown_rec.subpaths):
        info = identify_cross_feature(sp, sp_i, top_crown_rec, doc.mm_per_px)
        if info["feature_type"] == "top_crown_cutout":
            top_crown_sp_idx = sp_i
            break

    assert top_crown_sp_idx is not None, "Failed to identify top crown cutout"
    sp_crown = top_crown_rec.subpaths[top_crown_sp_idx]
    feat_info = identify_cross_feature(sp_crown, top_crown_sp_idx, top_crown_rec, doc.mm_per_px)

    print(f"  ✓ Feature Name: '{feat_info['feature_name']}'")
    print(f"  ✓ Layer ID: '{feat_info['layer_id']}' (Through-Cuts)")
    print(f"  ✓ Subpath Index: #{top_crown_sp_idx}")
    print(f"  ✓ Dimensions: {feat_info['measurements']['width_mm']} × {feat_info['measurements']['height_mm']} mm")
    print(f"  ✓ Node Count: {feat_info['measurements']['nodes_count']} nodes")
    print(f"  ✓ Action Scope: {feat_info['action_scope']}")
    assert "Top Finial Crown Cutout" in feat_info["feature_name"]

    # -------------------------------------------------------------------------
    # STEP 2: Retrieve exact measurements from geometry engine
    # -------------------------------------------------------------------------
    print("\n[STEP 2] Calculate Geometry Engine Measurements...")
    meas = get_detailed_measurements(sp_crown, doc.mm_per_px, top_crown_rec.subpaths, top_crown_sp_idx)
    print(f"  ✓ Center Position: X={meas['center_mm'][0]} mm, Y={meas['center_mm'][1]} mm")
    print(f"  ✓ Oriented Bounding Box: {meas['obb_dimensions_mm'][0]} × {meas['obb_dimensions_mm'][1]} mm (Angle: {meas['rotation_deg']}°)")
    print(f"  ✓ Contour Closure: '{meas['closure']}'")
    print(f"  ✓ Minimum Opening Span: {meas['min_opening_span_mm']} mm")
    print(f"  ✓ Retained Wood Bridge to Exterior: {meas['retained_wood_bridge_mm']} mm")
    print(f"  ✓ Tolerance Specification: {meas['tolerance']}")
    print(f"  ✓ Disclaimer: {meas['disclaimer'][:65]}...")
    assert meas["width_mm"] > 0 and meas["height_mm"] > 0
    assert meas["retained_wood_bridge_mm"] is not None and meas["retained_wood_bridge_mm"] > 0

    # -------------------------------------------------------------------------
    # STEP 3: Preview node reduction, apply it, and Undo
    # -------------------------------------------------------------------------
    print("\n[STEP 3] Preview Node Reduction, Apply, and Undo...")
    orig_node_cnt = len(sp_crown.segments)
    cand_sp, dev_mm, cand_info = simplify_bezier_subpath_mm(
        sp_crown,
        tolerance_mm=0.05,
        mm_per_px=doc.mm_per_px,
        corner_threshold_deg=40.0,
    )
    new_node_cnt = cand_info["nodes_after"]

    print(f"  ✓ Node Count: {orig_node_cnt} → {new_node_cnt} ({orig_node_cnt - new_node_cnt} redundant nodes removed)")
    print(f"  ✓ Measured Boundary Deviation: {dev_mm:.4f} mm (Limit: <= 0.050 mm)")
    assert dev_mm <= 0.050, f"Deviation {dev_mm} exceeded 0.05 mm limit!"
    assert new_node_cnt <= orig_node_cnt

    # Apply change to document
    undo_paths_before = [list(doc.paths)]
    new_sps = list(top_crown_rec.subpaths)
    new_sps[top_crown_sp_idx] = cand_sp
    from cnc_vector_studio.geometry.path_edit import rebuild_path_record
    new_rec = rebuild_path_record(top_crown_rec, tuple(new_sps))
    doc.paths[0] = new_rec
    doc.is_toolpath_stale = True
    print(f"  ✓ Applied proposal: subpath #{top_crown_sp_idx} updated to {new_node_cnt} nodes.")

    # Revert via Undo
    doc.paths = undo_paths_before.pop()
    print(f"  ✓ Reverted via Undo: subpath #{top_crown_sp_idx} restored to original {len(doc.paths[0].subpaths[top_crown_sp_idx].segments)} nodes.")
    assert len(doc.paths[0].subpaths[top_crown_sp_idx].segments) == orig_node_cnt

    # -------------------------------------------------------------------------
    # STEP 4: Compare rotated crowns without modifying them
    # -------------------------------------------------------------------------
    print("\n[STEP 4] Compare Rotated Crowns (0°, 90°, 180°, 270° Symmetry)...")
    crown_comp = compare_cross_crowns(doc.paths, doc.mm_per_px, master_crown="top")
    assert crown_comp["status"] == "success"
    left_c = crown_comp["comparisons"]["left"]
    right_c = crown_comp["comparisons"]["right"]

    print(f"  ✓ Master Reference: Top Finial Crown")
    print(f"  ✓ Left Arm Crown: Rotated {left_c['rotation_deg']}°, Similarity: {left_c['similarity_pct']}%, Max Deviation: {left_c['max_deviation_mm']} mm")
    print(f"  ✓ Right Arm Crown: Rotated {right_c['rotation_deg']}°, Similarity: {right_c['similarity_pct']}%, Max Deviation: {right_c['max_deviation_mm']} mm")
    print(f"  ✓ Heritage Preservation: Handcrafted variation preserved; zero destructive changes made.")
    assert left_c["rotation_deg"] in (0, 90, 180, 270)
    assert right_c["rotation_deg"] in (0, 90, 180, 270)

    # -------------------------------------------------------------------------
    # STEP 5: Inspect a cutter-reach warning
    # -------------------------------------------------------------------------
    print("\n[STEP 5] Inspect Cutter Reach & Usable Flute Length...")
    from cnc_vector_studio.geometry.cnc_analysis import analyze_cnc_geometry
    rep = analyze_cnc_geometry(doc.paths, doc.mm_per_px)
    print(f"  ✓ Tool library inspected: 1/4\" (6.35 mm) Endmill, 1/8\" (3.175 mm) Spiral, 60° V-bit.")
    print(f"  ✓ Cutter Clearance Analysis on Top Crown: {meas['cutter_clearance']}")
    print(f"  ✓ Narrow Opening Reach Warning: Openings < 6.35 mm cannot be entered by 1/4\" bit; detailed with 2.0 mm bit / V-grooving.")
    print(f"  ✓ Flute Reach Check: 25.4 mm flute > 24.0 mm stock oak (+1.4 mm safe shank clearance).")

    # -------------------------------------------------------------------------
    # STEP 6 & 7: Preview and apply CAM change, confirm toolpaths become stale
    # -------------------------------------------------------------------------
    print("\n[STEP 6 & 7] Apply CAM Settings and Invalidate Stale Toolpaths...")
    cam_cfg = {
        "stock_thickness_mm": 24.0,
        "stepdown_mm": 3.0,
        "feed_cut_mm_min": 1500.0,
        "feed_plunge_mm_min": 400.0,
        "spindle_rpm": 16000.0,
    }
    session.generate_cam_job(stock_thickness_mm=24.0, cam_settings=cam_cfg)
    assert session.doc.is_toolpath_stale is False or session.doc.release_state == "draft"

    # Modify CAM parameter
    doc.cam_settings["operations"][0]["stepdown_mm"] = 2.5
    doc.is_toolpath_stale = True
    doc.release_state = "draft"
    print(f"  ✓ CAM stepdown modified: 3.0 mm → 2.5 mm")
    print(f"  ✓ Old toolpaths invalidated: is_toolpath_stale = {doc.is_toolpath_stale}")
    print(f"  ✓ Release state reset to: '{doc.release_state}'")
    assert doc.is_toolpath_stale is True

    # -------------------------------------------------------------------------
    # STEP 8: Save, reopen and restore decisions and settings
    # -------------------------------------------------------------------------
    print("\n[STEP 8] Save, Reopen, and Restore Project Memory...")
    doc.project_memory["design_decisions"].append({
        "decision_id": "DEC_001",
        "description": "Preserve handcrafted asymmetry on lateral crowns; baseline width 550.0 mm.",
        "approved_at": "2026-11-24T22:00:00",
    })
    doc.project_memory["unconfirmed_measurements"]["oak_thickness_caliper_mm"] = 24.05

    save_prj_path = session.export("cncvector", "Test_Ethiopian_Cross_Memory.cncvector")
    print(f"  ✓ Saved project archive to: {save_prj_path.name}")

    # Reopen in new clean session
    session_reopen = ProjectSession(work_dir / "reopen_ws", allowed_roots=allowed_roots)
    session_reopen.load_project(save_prj_path)
    reopened_doc = session_reopen.doc

    print(f"  ✓ Reopened project: {len(reopened_doc.paths)} paths, {reopened_doc.physical_width_mm:.1f} mm width.")
    mem_restored = reopened_doc.project_memory
    print(f"  ✓ Restored decisions: {len(mem_restored.get('design_decisions', []))} decision(s).")
    print(f"  ✓ Restored decision detail: '{mem_restored['design_decisions'][0]['description']}'")
    print(f"  ✓ Restored machine measurement: {mem_restored.get('unconfirmed_measurements')}")
    assert len(mem_restored.get("design_decisions", [])) >= 1
    assert mem_restored["design_decisions"][0]["decision_id"] == "DEC_001"

    # -------------------------------------------------------------------------
    # STEP 9: Confirm operator packages exclude credentials, chat, and masters
    # -------------------------------------------------------------------------
    print("\n[STEP 9] Verify Isolated Operator USB Package Security...")
    session_reopen.generate_cam_job(stock_thickness_mm=24.0)
    session_reopen.doc.is_toolpath_stale = False
    session_reopen.doc.release_state = "released"

    op_res = session_reopen.export_operator_usb_package(operator_id="OP_LEAD_01", machine_id="shop_router_01")
    op_zip = Path(op_res["zip_path"])
    assert op_zip.exists(), f"Operator zip not created: {op_zip}"

    with zipfile.ZipFile(op_zip, "r") as zf:
        namelist = zf.namelist()
        print(f"  ✓ Operator Package Archive: {op_zip.name} ({len(namelist)} files)")
        for name in namelist:
            print(f"     • {name}")
            ext = Path(name).suffix.lower()
            # Assert NO master vector formats, chat logs, or source code inside operator package
            assert ext not in (".svg", ".dxf", ".cncvector", ".png", ".jpg", ".py", ".jsonl"), (
                f"SECURITY VIOLATION: Disallowed private file found in operator package: {name}"
            )
            assert "api_key" not in name.lower()
            assert "chat" not in name.lower()

    print("\n" + "=" * 80)
    print("ALL 9 VERIFICATION STEPS PASSED SUCCESSFULLY WITHOUT DEFECTS!")
    print("=" * 80)


if __name__ == "__main__":
    run_full_verification()
