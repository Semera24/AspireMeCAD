"""Milestone 1 automated tests: Two-Sided Solid Relief Body & Verified Watertight Binary STL Export."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import (
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
)
from cnc_vector_studio.geometry.path_edit import compute_stats
from cnc_vector_studio.relief.engine import evaluate_relief_model
from cnc_vector_studio.relief.mesh_audit import render_reimported_stl_proof_png
from cnc_vector_studio.relief.models import ReliefComponent, ReliefModelSpec


R01_ORIGINAL_DOWNLOAD = Path("/Users/yonassayfu/Downloads/Ethiopian_Cross_MASTER_R01.png")
R01_ORIGINAL_SHA256 = "9a25c62f18d311c424dda2b26f5145495ecdb311cb7150749982855917f70a6b"


def _make_box_subpath(x0: float, y0: float, x1: float, y1: float) -> SubpathRecord:
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    segs = tuple(PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % 4]) for i in range(4))
    return SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)


class TestReliefMilestone1SolidStl(unittest.TestCase):
    def test_r01_master_untouched_and_part_scale_resolution_with_undo_and_archive(self) -> None:
        """Verify original R01 master stays untouched, scale choices report exact scale_x/scale_y, and Undo + .cncvector persist."""
        if R01_ORIGINAL_DOWNLOAD.exists():
            sha_before = hashlib.sha256(R01_ORIGINAL_DOWNLOAD.read_bytes()).hexdigest()
            self.assertEqual(sha_before, R01_ORIGINAL_SHA256)

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            session = ProjectSession(workspace_dir=tmp_path)
            res = session.load_r01_master_working_copy()
            self.assertTrue(res["success"])

            if R01_ORIGINAL_DOWNLOAD.exists():
                sha_after = hashlib.sha256(R01_ORIGINAL_DOWNLOAD.read_bytes()).hexdigest()
                self.assertEqual(sha_after, R01_ORIGINAL_SHA256)

            sc = res["scale_choices"]
            fp = sc["finished_part_bounds_mm"]
            cb = sc["canvas_bounds_mm"]
            sb = sc["stock_bounds_mm"]

            # Separate Finished Part, Canvas, and Stock dimensions
            self.assertAlmostEqual(fp["height_mm"], 900.0, delta=0.15)
            self.assertAlmostEqual(fp["width_mm"], 576.08, delta=0.25)
            self.assertGreater(cb["width_mm"], fp["width_mm"] + 40.0)
            self.assertGreater(sb["width_mm"], cb["width_mm"] + 10.0)
            self.assertEqual(sb["thickness_mm"], 24.0)
            self.assertTrue(sb["is_provisional"])

            choices = sc["choices"]
            c_fit = choices["preserve_proportions_fit_550x900"]
            c_h900 = choices["preserve_proportions_height_900"]
            c_exact = choices["exact_550x900"]

            self.assertTrue(c_fit["uniform_proportions"])
            self.assertAlmostEqual(c_fit["finished_width_mm"], 550.0, delta=0.1)
            self.assertAlmostEqual(c_fit["finished_height_mm"], 859.25, delta=0.2)

            self.assertTrue(c_h900["uniform_proportions"])
            self.assertAlmostEqual(c_h900["finished_height_mm"], 900.0, delta=0.1)

            self.assertFalse(c_exact["uniform_proportions"])
            self.assertEqual(c_exact["finished_width_mm"], 550.0)
            self.assertEqual(c_exact["finished_height_mm"], 900.0)
            self.assertAlmostEqual(c_exact["scale_x_vs_native_h900"], 0.9547, delta=0.001)
            self.assertAlmostEqual(c_exact["scale_y_vs_native_h900"], 1.0, delta=0.0005)

            # Attach a back-face relief component off-center so we verify single-pass lockstep scaling
            comp_res = session.upsert_relief_component(
                {
                    "name": "Back Alignment Test Medallion",
                    "face": "back",
                    "profile_kind": "dome",
                    "combine_mode": "add",
                    "height_limit_mm": 2.5,
                    "use_selected_contour": False,
                    "xy_transform_mm": {"dx_mm": 100.0, "dy_mm": 50.0},
                }
            )
            comp_id = comp_res["component"]["component_id"]
            expected_rx = 550.0 / fp["width_mm"]

            # Apply Exact 550.0 x 900.0 mm choice ONCE
            applied = session.apply_part_scale_choice("exact_550x900")
            self.assertTrue(applied["success"])
            fp_after = applied["scale_choices"]["finished_part_bounds_mm"]
            self.assertAlmostEqual(fp_after["width_mm"], 550.0, delta=0.15)
            self.assertAlmostEqual(fp_after["height_mm"], 900.0, delta=0.15)
            self.assertTrue(applied["scale_choices"]["scale_decision"]["confirmed_by_user"])
            self.assertEqual(applied["scale_choices"]["scale_decision"]["mode"], "exact_550x900")

            comp_after = next(c for c in applied["relief_state"]["spec"]["components"] if c["component_id"] == comp_id)
            self.assertAlmostEqual(comp_after["xy_transform_mm"]["dx_mm"], 100.0 * expected_rx, delta=0.05)
            self.assertAlmostEqual(comp_after["xy_transform_mm"]["dy_mm"], 50.0, delta=0.05)

            # Verify Undo / Redo restores native vs scaled dimensions cleanly
            session.undo()
            sc_undo = session.get_part_scale_choices()
            self.assertAlmostEqual(sc_undo["finished_part_bounds_mm"]["width_mm"], 576.08, delta=0.25)
            self.assertFalse(sc_undo["scale_decision"]["confirmed_by_user"])

            session.redo()
            sc_redo = session.get_part_scale_choices()
            self.assertAlmostEqual(sc_redo["finished_part_bounds_mm"]["width_mm"], 550.0, delta=0.15)
            self.assertTrue(sc_redo["scale_decision"]["confirmed_by_user"])

            # Verify .cncvector round-trip persistence
            archive_path = tmp_path / "R01_Exact_550x900.cncvector"
            session.save_project(archive_path)
            self.assertTrue(archive_path.exists())

            session2 = ProjectSession(workspace_dir=tmp_path)
            session2.load_project(archive_path)
            sc_loaded = session2.get_part_scale_choices()
            self.assertEqual(sc_loaded["scale_decision"]["mode"], "exact_550x900")
            self.assertTrue(sc_loaded["scale_decision"]["confirmed_by_user"])
            self.assertAlmostEqual(sc_loaded["finished_part_bounds_mm"]["width_mm"], 550.0, delta=0.15)
            self.assertEqual(len(session2.get_relief_state()["spec"]["components"]), 1)

    def test_pre_cam_watertight_stl_export_and_32_through_holes(self) -> None:
        """Verify watertight 2-manifold Binary STL exports BEFORE CAM toolpaths exist, with all 32 through-holes open."""
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            session = ProjectSession(workspace_dir=tmp_path)
            session.load_r01_master_working_copy()
            session.apply_part_scale_choice("exact_550x900")

            self.assertIsNotNone(session.doc)
            assert session.doc is not None
            self.assertFalse(getattr(session.doc, "has_generated_toolpaths", False))
            self.assertIsNone(getattr(session, "_cam_job", None))

            exp = session.export_cnc_relief_stl(
                filename="Milestone1_R01_550x900x24mm.stl",
                export_mode="two_sided_solid",
                resolution_mm=1.25,
                run_audit=True,
            )
            self.assertTrue(exp["success"])

            stl_path = Path(exp["stl_path"])
            sheet_path = Path(exp["setup_sheet_path"])
            self.assertTrue(stl_path.exists())
            self.assertGreater(stl_path.stat().st_size, 100_000)
            self.assertTrue(sheet_path.exists())

            sheet_txt = sheet_path.read_text(encoding="utf-8")
            self.assertIn("PROVISIONAL", sheet_txt)
            self.assertTrue("Plain Flat Body Handle" in sheet_txt or "flat_body_profile" in sheet_txt)

            audit = exp["mesh_audit"]
            self.assertTrue(audit["passed"], f"Mesh audit failed: {audit}")
            self.assertTrue(audit["is_watertight_closed_manifold"])
            self.assertEqual(audit["open_boundary_edges"], 0)
            self.assertEqual(audit["non_manifold_edges"], 0)
            self.assertEqual(audit["winding_conflicts"], 0)
            self.assertEqual(audit["degenerate_triangles"], 0)
            self.assertEqual(audit["inconsistent_facet_normals"], 0)
            self.assertEqual(audit["open_through_hole_count"], 32)

            bounds = audit["bounds_mm"]
            self.assertEqual(bounds["min_x"], 0.0)
            self.assertEqual(bounds["min_y"], 0.0)
            self.assertEqual(bounds["min_z"], 0.0)
            self.assertAlmostEqual(bounds["width_mm"], 550.0, delta=1.8)
            self.assertAlmostEqual(bounds["height_mm"], 900.0, delta=1.8)
            self.assertAlmostEqual(bounds["thickness_mm"], 24.0, delta=0.05)

            proof_png = tmp_path / "proof_clay.png"
            render_reimported_stl_proof_png(stl_path, proof_png, audit_report=audit)
            self.assertTrue(proof_png.exists())
            self.assertGreater(proof_png.stat().st_size, 20_000)

    def test_stl_bit_identical_across_views_and_lighting(self) -> None:
        """Verify clay views render cleanly and STL export bytes are 100% independent of view mode, camera, or wood finish."""
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            session = ProjectSession(workspace_dir=tmp_path)
            session.load_r01_master_working_copy()

            for vm in ("front", "back", "section", "finished_solid"):
                png_bytes = session.render_relief_preview_bytes(
                    view_mode=vm, width=480, height=480, azimuth_deg=-35.0, elevation_deg=42.0
                )
                self.assertEqual(png_bytes[:8], b"\x89PNG\r\n\x1a\n")
                self.assertGreater(len(png_bytes), 5_000)

            e1 = session.export_cnc_relief_stl(filename="a.stl", resolution_mm=1.6, run_audit=False)
            session.render_relief_preview_bytes(view_mode="back", width=640, height=640, azimuth_deg=140.0, elevation_deg=15.0)
            assert session.doc is not None
            session.doc.cam_settings = {"wood_preset": "ebony_dark", "finish": "high_gloss", "lighting": "dramatic"}
            e2 = session.export_cnc_relief_stl(filename="b.stl", resolution_mm=1.6, run_audit=False)

            h1 = hashlib.sha256(Path(e1["stl_path"]).read_bytes()).hexdigest()
            h2 = hashlib.sha256(Path(e2["stl_path"]).read_bytes()).hexdigest()
            self.assertEqual(h1, h2)

    def test_single_pass_back_flip_registration_no_double_mirror(self) -> None:
        """Verify back-face components mirror ONCE across the chosen flip axis (never double-mirrored)."""
        from cnc_vector_studio.domain.models import LayerRecord

        outer = _make_box_subpath(0.0, 0.0, 200.0, 200.0)
        ur_feature = _make_box_subpath(130.0, 20.0, 170.0, 60.0)
        paths = [
            PathRecord(path_id="outer_cut", d_normalized="", subpaths=(outer,), layer_id="layer_cut"),
            PathRecord(path_id="ur_feat", d_normalized="", subpaths=(ur_feature,), layer_id="layer_engrave"),
        ]
        doc_ur = VectorDocument(
            raw_svg="",
            canvas_width_px=200,
            canvas_height_px=200,
            physical_width_mm=200.0,
            layers=[
                LayerRecord(layer_id="layer_cut", name="Cut", operation_role="cut"),
                LayerRecord(layer_id="layer_engrave", name="Engrave", operation_role="engrave_area"),
            ],
            paths=paths,
            stats=compute_stats(paths),
        )
        comp_ur = ReliefComponent(
            component_id="rc_back_ur",
            name="Back UR Feature",
            face="back",
            role="raise",
            source_type="closed_vector",
            contour_refs=[{"path_id": "ur_feat", "subpath_index": 0}],
            profile_kind="flat",
            base_elevation_mm=0.0,
            relief_height_mm=3.0,
            height_limit_mm=3.0,
        )
        ev_ux = evaluate_relief_model(
            doc_ur,
            spec=ReliefModelSpec(
                stock_thickness_mm=24.0, back_field_recess_mm=5.0, flip_axis="x_center", mesh_resolution_mm=1.0, components=[comp_ur]
            ),
        )
        ev_uy = evaluate_relief_model(
            doc_ur,
            spec=ReliefModelSpec(
                stock_thickness_mm=24.0, back_field_recess_mm=5.0, flip_axis="y_center", mesh_resolution_mm=1.0, components=[comp_ur]
            ),
        )
        ys_x, xs_x = np.where(np.abs(ev_ux.z_back_mm - ev_ux.back_field_z_mm) > 0.5)
        ys_y, xs_y = np.where(np.abs(ev_uy.z_back_mm - ev_uy.back_field_z_mm) > 0.5)
        self.assertGreater(len(xs_x), 10)
        self.assertGreater(len(xs_y), 10)
        mean_x_ux = float(np.mean(ev_ux.x_cad_1d[xs_x]))
        mean_y_ux = float(np.mean(ev_ux.y_cad_1d[ys_x]))
        mean_x_uy = float(np.mean(ev_uy.x_cad_1d[xs_y]))
        mean_y_uy = float(np.mean(ev_uy.y_cad_1d[ys_y]))
        # Source feature in Back view is upper-right: x_cad in [130, 170], y_cad in [140, 180].
        # Under x_center flip, X mirrors ONCE to [30, 70] (< 100) while Y stays [140, 180] (> 100).
        # Under y_center flip, X stays [130, 170] (> 100) while Y mirrors ONCE to [20, 60] (< 100).
        self.assertLess(mean_x_ux, 100.0)
        self.assertGreater(mean_y_ux, 100.0)
        self.assertGreater(mean_x_uy, 100.0)
        self.assertLess(mean_y_uy, 100.0)


if __name__ == "__main__":
    unittest.main()
