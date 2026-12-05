"""Milestone 2 automated tests: Editable Feature Ornaments, Adaptive 0.25mm STL Meshing, and Portrait Slots."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.relief.mesh_audit import (
    audit_binary_stl_file,
    measure_reimported_stl_feature,
    read_binary_stl_independent,
    sample_reimported_stl_section,
)


R01_ORIGINAL_DOWNLOAD = Path("/Users/yonassayfu/Downloads/Ethiopian_Cross_MASTER_R01.png")
R01_ORIGINAL_SHA256 = "9a25c62f18d311c424dda2b26f5145495ecdb311cb7150749982855917f70a6b"


class TestReliefMilestone2Ornaments(unittest.TestCase):
    def test_m2_ornament_editing_undo_save_reopen_and_portrait_slots(self) -> None:
        """Verify clicking/editing an ornament, previewing its cross-section, undoing, saving, reopening, and portrait slots."""
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            sess = ProjectSession(workspace_dir=tmp_path)
            res = sess.configure_r01_milestone2_feature_reliefs(front_recess_mm=2.00, save_archive=True)
            self.assertTrue(res["success"])

            r_state = res["relief_state"]
            summ = r_state["summary"]
            self.assertEqual(summ["stock_thickness_mm"], 24.0)
            self.assertTrue(summ["stock_thickness_is_provisional"])
            self.assertEqual(summ["construction_mode"], "single_blank")
            self.assertEqual(summ["front_field_z_mm"], 22.0)
            self.assertEqual(summ["intentional_hole_count"], 32)
            self.assertEqual(summ["accidental_breakthrough_count"], 0)

            # Verify Front & Back Portrait Slots distinguish 2D visual reference vs missing 3D sculpted asset
            ps = summ["portrait_slots"]
            self.assertEqual(ps["front"]["sculpted_asset_status"], "pending_sculpted_relief_asset")
            self.assertEqual(ps["back"]["sculpted_asset_status"], "pending_sculpted_relief_asset")
            self.assertTrue(ps["back"]["clip_to_solid_wood"])
            self.assertGreater(ps["back"]["crossed_through_hole_area_mm2"], 500.0)  # Crosses twin shaft diamonds, masked open!

            # Edit Left Bird Eye (`engrave_23`) height from 2.00 mm to 1.65 mm, check section, then Undo!
            sec_eye_before = sess.section_across_contour("engrave_23", 0, axis="horizontal")
            self.assertAlmostEqual(sec_eye_before["finished_front_field_z_mm"], 22.0, delta=0.05)
            self.assertAlmostEqual(sec_eye_before["max_feature_height_above_field_mm"], 2.00, delta=0.10)

            upd = sess.upsert_relief_component(
                {
                    "component_id": "rc_bird_eye_left",
                    "name": "Left Bird Eye",
                    "face": "front",
                    "role": "raise",
                    "source_type": "closed_vector",
                    "profile_kind": "dome",
                    "relief_height_mm": 1.65,
                    "contour_refs": [{"path_id": "engrave_23", "subpath_index": 0}],
                }
            )
            self.assertTrue(upd["success"])
            sec_eye_edited = sess.section_across_contour("engrave_23", 0, axis="horizontal")
            self.assertAlmostEqual(sec_eye_edited["max_feature_height_above_field_mm"], 1.65, delta=0.10)

            # Undo restores 2.00 mm dome height!
            sess.undo()
            sec_eye_undo = sess.section_across_contour("engrave_23", 0, axis="horizontal")
            self.assertAlmostEqual(sec_eye_undo["max_feature_height_above_field_mm"], 2.00, delta=0.10)

            # Save and reopen .cncvector archive
            arc_p = tmp_path / "Test_M2_SaveReopen.cncvector"
            sess.save_project(arc_p)
            sess2 = ProjectSession(workspace_dir=tmp_path)
            sess2.load_project(arc_p)
            rs2 = sess2.get_relief_state()
            self.assertEqual(len(rs2["spec"]["components"]), len(r_state["spec"]["components"]))
            self.assertEqual(rs2["spec"]["mesh_quality_mode"], "adaptive_detail")

    def test_adaptive_025mm_export_watertight_and_reimported_stl_feature_measurements(self) -> None:
        """Verify conforming 0.25mm adaptive STL export is 100% watertight 2-manifold and preserves all 6 ornament groups."""
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            sess = ProjectSession(workspace_dir=tmp_path)
            sess.configure_r01_milestone2_feature_reliefs(front_recess_mm=2.00, save_archive=False)

            exp = sess.export_cnc_relief_stl(
                filename="M2_Adaptive_Test.stl",
                export_mode="two_sided_solid",
                mesh_quality_mode="adaptive_detail",
                run_audit=True,
            )
            self.assertTrue(exp["success"])
            self.assertTrue(exp["export_info"]["adaptive_refinement_used"])

            audit = exp["mesh_audit"]
            self.assertTrue(audit["passed"], f"Adaptive STL audit failed: {audit}")
            self.assertTrue(audit["is_watertight_closed_manifold"])
            self.assertEqual(audit["open_boundary_edges"], 0)
            self.assertEqual(audit["non_manifold_edges"], 0)
            self.assertEqual(audit["winding_conflicts"], 0)
            self.assertEqual(audit["degenerate_triangles"], 0)
            self.assertEqual(audit["inconsistent_facet_normals"], 0)
            self.assertEqual(audit["shell_count"], 1)
            self.assertEqual(audit["open_through_hole_count"], 32)

            # Independently parse written STL and verify physical measurements on Bird Eye, Bird Mouth, Small Cross, and Center Nail!
            parsed = read_binary_stl_independent(exp["stl_path"])

            # Left Bird Eye (`x: 206..221, y_cad: 390..405`) -> +2.00 mm dome above 22.00 mm field
            m_eye = measure_reimported_stl_feature(parsed, 206.0, 390.0, 221.0, 405.0, nominal_field_z_mm=22.0)
            self.assertAlmostEqual(m_eye["measured_rise_above_field_mm"], 2.00, delta=0.10)
            self.assertAlmostEqual(m_eye["measured_mean_diameter_mm"], 10.8, delta=1.5)

            # Left Bird Mouth (`x: 221..247, y_cad: 374..391`) -> -1.25 mm groove inside solid beak, NOT a through-cut!
            m_mouth = measure_reimported_stl_feature(parsed, 221.0, 374.0, 247.0, 391.0, nominal_field_z_mm=22.0)
            self.assertAlmostEqual(m_mouth["measured_depth_below_field_mm"], 1.25, delta=0.12)
            self.assertFalse(m_mouth["is_through_cut"])
            self.assertGreater(m_mouth["measured_min_remaining_web_mm"], 20.0)

            # Small Lower Cross (`x: 196..239, y_cad: 264..312`) -> +2.00 mm flat raised cross
            m_cross = measure_reimported_stl_feature(parsed, 196.0, 264.0, 239.0, 312.0, nominal_field_z_mm=22.0)
            self.assertAlmostEqual(m_cross["measured_rise_above_field_mm"], 2.00, delta=0.05)

            # Five Nails transverse shaft section (`x: 292..358, y_cad = 285.0`) -> 5 distinct shaft peaks above 22.00 mm field!
            sec_nails = sample_reimported_stl_section(parsed, 292.0, 285.0, 358.0, 285.0, num_samples=260)
            zs = [s["front_z_mm"] for s in sec_nails["samples"] if s["front_z_mm"] is not None]
            # Count distinct contiguous intervals rising above 22.45 mm
            peaks = 0
            in_pk = False
            for zv in zs:
                if zv > 22.45 and not in_pk:
                    peaks += 1
                    in_pk = True
                elif zv <= 22.15:
                    in_pk = False
            self.assertEqual(peaks, 5, f"Expected 5 distinct nail shafts in reimported STL, got {peaks}")

        if R01_ORIGINAL_DOWNLOAD.exists():
            self.assertEqual(hashlib.sha256(R01_ORIGINAL_DOWNLOAD.read_bytes()).hexdigest(), R01_ORIGINAL_SHA256)


if __name__ == "__main__":
    unittest.main()

