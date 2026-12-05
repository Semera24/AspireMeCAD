"""Automated end-to-end regression test for General 3D Relief-to-STL workflow.

Tests starting from a fresh project, importing custom artwork (botanical plaque),
assigning Raised (+2 mm), Recessed (-1 mm), and Through-Cut actions, adding a back-face
grayscale heightmap, packaging and extracting self-contained .cncvector archives,
and exporting and auditing watertight binary STLs.
"""

import os
import unittest
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.relief.mesh_audit import audit_binary_stl_file


class TestGeneralReliefPlaqueWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path("dist/automation_workspace")
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.session = ProjectSession(self.workspace)

    def test_end_to_end_plaque_workflow_and_stl_export(self) -> None:
        # 1. Create fresh project
        res_new = self.session.new_project(
            project_name="Botanical Plaque Test",
            canvas_width_mm=220.0,
            canvas_height_mm=170.0,
            stock_width_mm=240.0,
            stock_height_mm=190.0,
            stock_thickness_mm=20.0,
            force=True,
        )
        self.assertIsNotNone(self.session.doc)
        self.assertEqual(self.session.doc.stock_thickness_mm, 20.0)

        # 2. Import botanical plaque SVG
        svg_path = self.workspace / "sample_plaque" / "Botanical_Plaque_Artwork.svg"
        if not svg_path.exists():
            self.skipTest(f"Plaque SVG not found at {svg_path}")

        res_imp = self.session.import_into_project(svg_path.resolve(), mode="keep", replace_existing=True)
        self.assertTrue(res_imp.get("success"))
        self.assertGreaterEqual(len(self.session.doc.paths), 5)

        # 3. Identify paths by bounding dimensions
        path_map: dict[str, str] = {}
        for p in self.session.doc.paths:
            details = self.session.select_contour_by_id(p.path_id, 0)
            w = details.get("width_mm", 0.0)
            cy = details.get("center_y_mm", 0.0)
            if w > 190.0:
                path_map["outer"] = p.path_id
            elif w > 150.0:
                path_map["groove"] = p.path_id
            elif w > 40.0:
                path_map["flower"] = p.path_id
            elif cy > 110.0:
                path_map["hole"] = p.path_id
            else:
                path_map["core"] = p.path_id

        self.assertIn("hole", path_map)
        self.assertIn("groove", path_map)
        self.assertIn("flower", path_map)

        # 4. Assign Through-Cut to Hole
        res_hole = self.session.assign_contour_relief_action(
            path_id=path_map["hole"],
            subpath_index=0,
            role="through_cut",
            name="Through Hanging Hole",
        )
        self.assertTrue(res_hole.get("success"))

        # 5. Assign Recessed Groove (-1.00 mm)
        res_groove = self.session.assign_contour_relief_action(
            path_id=path_map["groove"],
            subpath_index=0,
            role="recess",
            name="Border Frame Groove",
            face="front",
            profile_kind="groove_round",
            relief_height_mm=1.00,
            stroke_width_mm=2.50,
        )
        self.assertTrue(res_groove.get("success"))

        # 6. Assign Raised Flower (+2.00 mm)
        res_flower = self.session.assign_contour_relief_action(
            path_id=path_map["flower"],
            subpath_index=0,
            role="raise",
            name="Flower Petals",
            face="front",
            profile_kind="dome",
            relief_height_mm=2.00,
            stroke_width_mm=2.50,
        )
        self.assertTrue(res_flower.get("success"))

        # 6B. Assign Raised Flower Core Dome (+2.50 mm)
        res_core = self.session.assign_contour_relief_action(
            path_id=path_map["core"],
            subpath_index=0,
            role="raise",
            name="Flower Core Dome",
            face="front",
            profile_kind="dome",
            relief_height_mm=2.50,
            stroke_width_mm=2.00,
        )
        self.assertTrue(res_core.get("success"))

        # 7. Add Back-Face Grayscale Heightmap (+1.50 mm)
        hm_path = self.workspace / "sample_plaque" / "Back_Medallion_Heightmap.png"
        if hm_path.exists():
            res_hm = self.session.upsert_heightmap_relief_component(
                file_path=str(hm_path),
                name="Back Medallion Rosette",
                face="back",
                role="raise",
                relief_height_mm=1.50,
                center_x_mm=100.0,
                center_y_mm=75.0,
                width_mm=60.0,
                height_mm=60.0,
            )
            self.assertIn("component", res_hm)

        # 8. Set Field Recesses to prevent blank boundary clipping
        self.session.update_relief_settings({
            "front_field_recess_mm": 3.0,
            "back_field_recess_mm": 2.0,
            "stock_thickness_mm": 20.0,
        })

        # 9. Save and Reload .cncvector Archive
        out_archive_name = "Test_Plaque.cncvector"
        saved_archive = self.session.export("cncvector", out_archive_name)
        self.assertTrue(saved_archive.exists())

        # Reload
        rel_to_ws = saved_archive.resolve().relative_to(self.workspace.resolve())
        res_reload = self.session.load_project(rel_to_ws)
        self.assertIsNotNone(res_reload)
        r_state = self.session.get_relief_state()
        self.assertEqual(len(r_state["spec"]["components"]), 4)

        # 10. Export Binary STL
        export_res = self.session.export_cnc_relief_stl(
            export_mode="two_sided_solid",
            mesh_quality_mode="uniform",
            resolution_mm=1.0,
            run_audit=True,
        )
        self.assertTrue(export_res.get("success"))
        stl_path = Path(export_res["stl_path"])
        self.assertTrue(stl_path.exists())

        audit = audit_binary_stl_file(
            stl_path,
            expected_hole_count=1,
            expected_width_mm=200.0,
            expected_height_mm=150.0,
        )
        self.assertTrue(audit.get("passed"))
        self.assertTrue(audit.get("is_watertight_closed_manifold"))
        self.assertEqual(audit.get("open_boundary_edges"), 0)
        self.assertEqual(audit.get("non_manifold_edges"), 0)
        self.assertEqual(audit.get("open_through_hole_count"), 1)


if __name__ == "__main__":
    unittest.main()
