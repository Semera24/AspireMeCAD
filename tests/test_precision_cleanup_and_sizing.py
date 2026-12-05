"""Test suite for Precision Cleanup, Artwork Sizing, and Wood Clearance Inspection."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtGui import QGuiApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds

REINFORCED_PNG = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
TEST_DIR = Path("dist/test_precision_workspace")


def test_artwork_sizing_and_envelope_fit():
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    sess = ProjectSession(TEST_DIR, allowed_roots=[TEST_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")])
    sess.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    orig_b = compute_artwork_bounds(sess.doc.paths, sess.doc.mm_per_px, sess.doc.canvas_width_px, sess.doc.canvas_height_px)
    orig_art_w = orig_b["width_mm"]
    orig_art_h = orig_b["height_mm"]
    orig_ratio = orig_art_h / orig_art_w

    # 1. Test "Set Artwork Width" with aspect locked
    res_scale = sess.set_artwork_dimensions(target_width_mm=500.0, lock_aspect=True, apply=True)
    new_b = sess.get_state()["artwork_bounds"]
    assert abs(new_b["width_mm"] - 500.0) < 0.1
    # Verify no distortion: ratio must be preserved exactly
    new_ratio = new_b["height_mm"] / new_b["width_mm"]
    assert abs(new_ratio - orig_ratio) < 1e-3, f"Aspect ratio distorted: {new_ratio} vs {orig_ratio}"
    print(f"  [PASS] Set Artwork Width: 500.0 mm (Height: {new_b['height_mm']:.2f} mm, Ratio: {new_ratio:.4f} preserved)")

    # 2. Test "Fit Artwork Inside 550 x 900 mm"
    res_fit = sess.fit_artwork_inside_envelope(max_width_mm=550.0, max_height_mm=900.0, margin_mm=5.0, apply=True)
    fit_b = sess.get_state()["artwork_bounds"]
    assert fit_b["width_mm"] <= 540.0 + 1e-3
    assert fit_b["height_mm"] <= 890.0 + 1e-3
    fit_ratio = fit_b["height_mm"] / fit_b["width_mm"]
    assert abs(fit_ratio - orig_ratio) < 1e-3, f"Envelope fit distorted: {fit_ratio} vs {orig_ratio}"
    print(f"  [PASS] Fit Artwork Inside 550x900mm: {fit_b['width_mm']:.2f} x {fit_b['height_mm']:.2f} mm (Ratio: {fit_ratio:.4f} preserved)")

    # Revert to original via undo
    sess.undo()
    sess.undo()
    rev_b = sess.get_state()["artwork_bounds"]
    assert abs(rev_b["width_mm"] - orig_art_w) < 0.1
    print("  [PASS] Undo reverted to original dimensions")


def test_selected_contour_cleanup():
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    sess = ProjectSession(TEST_DIR, allowed_roots=[TEST_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")])
    sess.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    # Pick an internal opening contour (path 0, subpath 5)
    rec = sess.doc.paths[0]
    target_sp_idx = 5
    sp_orig = rec.subpaths[target_sp_idx]
    orig_nodes = len(sp_orig.segments)

    # Test simplify with 0.5 mm tolerance
    res_simp = sess.cleanup_contour(path_index=0, subpath_index=target_sp_idx, action="simplify", tolerance_mm=0.5, apply=False)
    assert res_simp["nodes_after"] <= res_simp["nodes_before"]
    assert res_simp["measured_max_deviation_mm"] >= 0.0
    assert "Measured actual maximum vertex deviation" in res_simp["deviation_label"]
    print(f"  [PASS] Selected Contour Simplify: {res_simp['nodes_before']} -> {res_simp['nodes_after']} nodes (-{res_simp['node_reduction_pct']}%), max deviation: {res_simp['measured_max_deviation_mm']:.4f} mm")

    # Test replace circle on a circular subpath
    # Find a subpath that is circular
    for sp_i in range(1, len(rec.subpaths)):
        info = sess.select_contour(rec.subpaths[sp_i].segments[0].start)
        if info.get("is_circular"):
            res_circ = sess.cleanup_contour(path_index=0, subpath_index=sp_i, action="replace_circle", apply=True)
            assert res_circ["nodes_after"] == 4  # 4 clean Bézier arcs
            assert 0.0 < res_circ["measured_max_deviation_mm"] < 3.0
            print(f"  [PASS] Replace Circle on subpath {sp_i}: 4 clean arcs, deviation: {res_circ['measured_max_deviation_mm']:.4f} mm")
            sess.undo()
            break


def test_clearance_and_bridge_inspection():
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    sess = ProjectSession(TEST_DIR, allowed_roots=[TEST_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")])
    sess.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    # 1. Cutter clearance for Ø 3.175 mm
    rep_cutter = sess.check_cutter_clearance(cutter_diameter_mm=3.175)
    assert rep_cutter["total_openings_checked"] == 30
    assert "chord minimization" in rep_cutter["method"].lower()
    print(f"  [PASS] Cutter Clearance: {rep_cutter['clearance_pass_count']}/{rep_cutter['total_openings_checked']} openings pass Ø 3.175mm")

    # 2. Retained wood bridges
    rep_bridges = sess.measure_wood_bridges(min_acceptable_bridge_mm=3.0)
    assert rep_bridges["total_bridges_checked"] > 0
    assert rep_bridges["narrowest_bridge_mm"] > 0.0
    print(f"  [PASS] Retained Wood Bridges: Checked {rep_bridges['total_bridges_checked']} pairs, narrowest bridge = {rep_bridges['narrowest_bridge_mm']:.2f} mm")


def test_matching_crown_workflow():
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    sess = ProjectSession(TEST_DIR, allowed_roots=[TEST_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")])
    sess.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    rep_crown = sess.matching_crown_workflow(master_crown="top", apply=False)
    assert rep_crown["master_crown"] == "top"
    assert rep_crown["rotation_angles_deg"]["left"] == -90.0
    assert rep_crown["rotation_angles_deg"]["right"] == 90.0
    print(f"  [PASS] Matching Crown Workflow: {rep_crown['status']}")


if __name__ == "__main__":
    _app = QGuiApplication.instance() or QGuiApplication(["test_precision", "-platform", "offscreen"])
    print("=" * 70)
    print("TESTING PRECISION CLEANUP, ARTWORK SIZING & CLEARANCE INSPECTION")
    print("=" * 70)
    test_artwork_sizing_and_envelope_fit()
    test_selected_contour_cleanup()
    test_clearance_and_bridge_inspection()
    test_matching_crown_workflow()
    print("\n[ALL PRECISION FEATURES PASSED SUCCESSFULLY!]")
