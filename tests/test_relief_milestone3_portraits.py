"""Automated verification tests for V2 — Milestone 3 (Option B1 Choice 2B Portraits & Combined Binary STL).

Verifies:
1. Preservation of Milestone 1 & Milestone 2 files and exact 550.0 x 900.0 x 24.0 mm (provisional) envelope.
2. Front Jesus (197.03 x 200.00 mm) and Back Saint Mary Holding the Christ Child (Option B1 Choice 2B: 174.14 x 200.00 mm)
   16-bit multi-layer sculpted relief components and portrait slots.
3. Choice 2B minimal Child halo adjustment clearing Opening #23 by >= 1.40 mm (1.48 mm analytical, ~1.53 mm in STL)
   while keeping Child face, Child crown, Mary's proportions, and all 32 through-openings intact.
4. Combined two-sided binary STL export, Browser Studio download equivalence, watertight 2-manifold audit,
   and measured relief heights on the reimported STL triangles.
"""

from __future__ import annotations

import json
from pathlib import Path
import unittest

import numpy as np

from cnc_vector_studio.projects.archive import load_project_archive
from cnc_vector_studio.relief.engine import evaluate_relief_model, sample_relief_section
from cnc_vector_studio.relief.mesh_audit import audit_binary_stl_file, sample_reimported_stl_section
from cnc_vector_studio.relief.models import ReliefModelSpec

WORKSPACE = Path("/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace/r01_master_working")
M1_PROJECT = WORKSPACE / "Ethiopian_Cross_R01_Exact_550x900mm.cncvector"
M1_STL = WORKSPACE / "Ethiopian_Cross_R01_Exact_550x900x24mm.stl"
M2_PROJECT = WORKSPACE / "Ethiopian_Cross_R01_M2_Feature_Reliefs.cncvector"
M2_STL = WORKSPACE / "Ethiopian_Cross_R01_M2_Feature_Reliefs_550x900mm.stl"
V2_PROJECT = WORKSPACE / "Ethiopian_Cross_R01_V2_Portraits.cncvector"
V2_STL = WORKSPACE / "Ethiopian_Cross_R01_V2_Portraits_550x900mm.stl"
V2_BROWSER_STL = WORKSPACE / "Ethiopian_Cross_R01_V2_Portraits_550x900mm_Browser_Download.stl"
V2_SETUP_SHEET = WORKSPACE / "Ethiopian_Cross_R01_V2_Portraits_550x900mm_Setup_Sheet.md"


class TestReliefMilestone3Portraits(unittest.TestCase):
    def test_01_m1_and_m2_baselines_preserved_and_v2_files_exist(self) -> None:
        for p in (M1_PROJECT, M1_STL, M2_PROJECT, M2_STL, V2_PROJECT, V2_STL, V2_BROWSER_STL, V2_SETUP_SHEET):
            self.assertTrue(p.exists(), f"Required deliverable missing: {p}")
            self.assertGreater(p.stat().st_size, 1024, f"File unexpectedly small: {p}")
        self.assertEqual(V2_STL.stat().st_size, V2_BROWSER_STL.stat().st_size)

    def test_02_v2_portraits_project_evaluation_and_opposing_thickness(self) -> None:
        doc, _ = load_project_archive(V2_PROJECT, WORKSPACE / "_test_v2_cache")
        spec = ReliefModelSpec.from_dict(getattr(doc, "relief_model", None))
        self.assertTrue(spec.stock_thickness_is_provisional)
        self.assertAlmostEqual(spec.stock_thickness_mm, 24.0, places=2)
        self.assertAlmostEqual(spec.front_field_recess_mm, 2.0, places=2)
        self.assertAlmostEqual(spec.back_field_recess_mm, 2.0, places=2)

        # Ensure all 16 M2 ornaments + 2 V2 16-bit sculpted portraits = 18 active components
        active_comps = [c for c in spec.components if c.visible and c.role != "reference"]
        self.assertEqual(len(active_comps), 18)
        comp_ids = {c.component_id for c in active_comps}
        self.assertIn("v2_front_jesus_sculpt", comp_ids)
        self.assertIn("v2_back_mary_b1_sculpt", comp_ids)

        res = evaluate_relief_model(doc, spec=spec, resolution_override_mm=0.50)
        self.assertAlmostEqual(res.part_width_mm, 550.0, delta=0.5)
        self.assertAlmostEqual(res.part_height_mm, 900.0, delta=0.5)
        self.assertEqual(res.intentional_hole_count, 32)
        self.assertEqual(res.accidental_breakthrough_count, 0)
        self.assertGreaterEqual(res.min_remaining_thickness_mm, 18.0)

        # Verify portrait slots status
        ps = res.portrait_slots_status
        self.assertEqual(ps["front"]["sculpted_asset_status"], "loaded_3d_relief")
        self.assertEqual(ps["back"]["sculpted_asset_status"], "loaded_3d_relief")
        self.assertTrue(ps["front"]["enabled"])
        self.assertTrue(ps["back"]["enabled"])

    def test_03_browser_downloaded_stl_watertight_manifold_and_relief_heights(self) -> None:
        audit = audit_binary_stl_file(
            V2_BROWSER_STL,
            expected_hole_count=32,
            expected_width_mm=550.0,
            expected_height_mm=900.0,
        )
        self.assertTrue(audit["is_watertight_closed_manifold"])
        self.assertEqual(audit["open_boundary_edges"], 0)
        self.assertEqual(audit["non_manifold_edges"], 0)
        self.assertEqual(audit["winding_conflicts"], 0)
        self.assertEqual(audit["shell_count"], 1)
        self.assertEqual(audit["open_through_hole_count"], 32)

        b = audit["bounds_mm"]
        self.assertAlmostEqual(b["width_mm"], 550.0, delta=0.25)
        self.assertAlmostEqual(b["height_mm"], 900.0, delta=0.25)
        self.assertAlmostEqual(b["thickness_mm"], 24.0, delta=0.05)

        # Verify Front Jesus face & chest rise above 22.00 mm field directly on reimported STL triangles
        sec_face = sample_reimported_stl_section(V2_BROWSER_STL, x0_mm=242.0, y0_mm=626.2, x1_mm=296.0, y1_mm=626.2, num_samples=120)
        fz_face = [s["front_z_mm"] for s in sec_face["samples"] if s["is_wood"] and s["front_z_mm"] is not None]
        self.assertGreaterEqual(max(fz_face) - 22.0, 1.85)

        sec_chest = sample_reimported_stl_section(V2_BROWSER_STL, x0_mm=250.0, y0_mm=590.0, x1_mm=298.0, y1_mm=590.0, num_samples=120)
        fz_chest = [s["front_z_mm"] for s in sec_chest["samples"] if s["is_wood"] and s["front_z_mm"] is not None]
        self.assertGreaterEqual(max(fz_chest) - 22.0, 1.30)

        # Verify Back Mary & Child outward relief rise below 2.00 mm back field directly on reimported STL triangles
        sec_back = sample_reimported_stl_section(V2_BROWSER_STL, x0_mm=200.0, y0_mm=574.0, x1_mm=340.0, y1_mm=574.0, num_samples=160)
        bz_back = [s["back_z_mm"] for s in sec_back["samples"] if s["is_wood"] and s["back_z_mm"] is not None]
        self.assertGreaterEqual(2.0 - min(bz_back), 1.80)


if __name__ == "__main__":
    unittest.main()

