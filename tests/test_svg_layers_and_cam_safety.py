"""Backend and SVG parser fixture tests for semantic layers, physical scale, round-trip, and CAM safety."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.cam.toolpath import generate_cam_job
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.geometry.svg_parser import load_svg_file

REVIEW_DIR = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review")
MASTER_SVG = REVIEW_DIR / "Cross_550mm_Review_Master.svg"
COMPAT_SVG = REVIEW_DIR / "Cross_550mm_App_Compatible.svg"


class TestSvgLayersAndCamSafety(unittest.TestCase):
    def _verify_supplied_svg(self, svg_source: Path) -> None:
        if not svg_source.exists():
            self.skipTest(f"Review SVG not present: {svg_source}")

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            copy_svg = tmp_path / svg_source.name
            shutil.copy2(svg_source, copy_svg)

            sess = ProjectSession(workspace_dir=tmp_path)
            sess.new_project(
                project_name=f"Cross_550mm_{svg_source.stem}",
                canvas_width_mm=550.0,
                canvas_height_mm=900.0,
                stock_width_mm=600.0,
                stock_height_mm=950.0,
                stock_thickness_mm=24.0,
                force=True,
            )
            res = sess.import_into_project(copy_svg, mode="keep")
            self.assertTrue(res["success"])
            self.assertEqual(res["paths_added"], 33)

            st = res["state"]
            ab = st["artwork_bounds"]
            self.assertLess(abs(ab["width_mm"] - 550.0), 0.05, f"Expected 550 mm width, got {ab['width_mm']}")
            self.assertLess(abs(ab["height_mm"] - 899.657), 0.05, f"Expected ~899.657 mm height, got {ab['height_mm']}")

            layers_by_id = {ly["layer_id"]: ly for ly in st["layers"]}
            self.assertEqual(layers_by_id["layer_cut"]["path_count"], 1)
            self.assertEqual(layers_by_id["layer_cut"]["contour_count"], 31)
            self.assertEqual(layers_by_id["layer_engrave"]["path_count"], 32)
            self.assertEqual(layers_by_id["layer_engrave"]["contour_count"], 32)
            self.assertEqual(st["unassigned_path_count"], 0)

            # Save & reopen .cncvector archive
            archive_path = tmp_path / "cross_roundtrip.cncvector"
            sess.save_project(archive_path)

            sess2 = ProjectSession(workspace_dir=tmp_path)
            reopened = sess2.load_project(archive_path)
            ab2 = reopened["artwork_bounds"]
            self.assertLess(abs(ab2["width_mm"] - 550.0), 0.05)
            self.assertLess(abs(ab2["height_mm"] - 899.657), 0.05)
            re_layers = {ly["layer_id"]: ly for ly in reopened["layers"]}
            self.assertEqual(re_layers["layer_cut"]["path_count"], 1)
            self.assertEqual(re_layers["layer_engrave"]["path_count"], 32)

            # Export SVG & reimport
            exported_svg = sess2.export("svg", "roundtrip_export.svg")
            reimp = load_svg_file(exported_svg)
            ab3 = compute_artwork_bounds(reimp.paths, reimp.mm_per_px)
            self.assertLess(abs(ab3["width_mm"] - 550.0), 0.1)
            self.assertLess(abs(ab3["height_mm"] - 899.657), 0.1)
            self.assertEqual(sum(1 for p in reimp.paths if p.layer_id == "layer_cut"), 1)
            self.assertEqual(sum(1 for p in reimp.paths if p.layer_id == "layer_engrave"), 32)

    def test_review_master_svg(self) -> None:
        self._verify_supplied_svg(MASTER_SVG)

    def test_app_compatible_svg(self) -> None:
        self._verify_supplied_svg(COMPAT_SVG)

    def test_svg_parser_fixtures_units_transforms_inheritance_holes_and_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            # 1. Nested transforms + cm units + inherited colors + explicit Inkscape labels + holes
            svg_cm = tmp_path / "fixture_cm.svg"
            svg_cm.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="10cm" height="20cm" viewBox="0 0 100 200">
  <g id="outer_group" inkscape:label="Through Cuts" fill="#000000" transform="translate(10, 20)">
    <g transform="scale(2)">
      <path id="cut_with_hole" fill-rule="evenodd"
            d="M 0 0 L 40 0 L 40 80 L 0 80 Z M 10 10 L 30 10 L 30 30 L 10 30 Z" />
    </g>
  </g>
  <g id="details" inkscape:label="Shallow Engraving" fill="#0000ff">
    <rect id="engrave_box" x="20" y="30" width="20" height="20" />
  </g>
</svg>
""",
                encoding="utf-8",
            )
            doc_cm = load_svg_file(svg_cm)
            self.assertLess(abs(doc_cm.physical_width_mm - 100.0), 0.01)
            self.assertLess(abs(doc_cm.physical_height_mm - 200.0), 0.01)
            ab_cm = compute_artwork_bounds(doc_cm.paths, doc_cm.mm_per_px)
            self.assertLess(abs(ab_cm["width_mm"] - 80.0), 0.05)
            self.assertLess(abs(ab_cm["height_mm"] - 160.0), 0.05)
            cut_paths = [p for p in doc_cm.paths if p.layer_id == "layer_cut"]
            eng_paths = [p for p in doc_cm.paths if p.layer_id == "layer_engrave"]
            self.assertEqual(len(cut_paths), 1)
            self.assertEqual(len(cut_paths[0].subpaths), 2)
            self.assertEqual(cut_paths[0].fill_rule, "evenodd")
            self.assertEqual(cut_paths[0].fill, "#000000")
            self.assertEqual(len(eng_paths), 1)
            self.assertEqual(eng_paths[0].fill, "#0000ff")

            # 2. Inches unit fixture (2in x 1in = 50.8mm x 25.4mm)
            svg_in = tmp_path / "fixture_in.svg"
            svg_in.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="2in" height="1in" viewBox="0 0 50.8 25.4">
  <g id="CUT_LAYER">
    <rect x="0" y="0" width="50.8" height="25.4" fill="#000000" />
  </g>
</svg>
""",
                encoding="utf-8",
            )
            doc_in = load_svg_file(svg_in)
            ab_in = compute_artwork_bounds(doc_in.paths, doc_in.mm_per_px)
            self.assertLess(abs(ab_in["width_mm"] - 50.8), 0.05)
            self.assertLess(abs(ab_in["height_mm"] - 25.4), 0.05)

            # 3. Ambiguous / unlabeled SVG MUST default to layer_unassigned, NOT layer_cut
            svg_ambig = tmp_path / "fixture_ambiguous.svg"
            svg_ambig.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 100 100">
  <g id="ArtworkLayer1">
    <rect id="mystery_shape" x="10" y="10" width="50" height="50" fill="#123456" />
  </g>
</svg>
""",
                encoding="utf-8",
            )
            doc_ambig = load_svg_file(svg_ambig)
            self.assertEqual(len(doc_ambig.paths), 1)
            self.assertEqual(doc_ambig.paths[0].layer_id, "layer_unassigned")

    def test_layer_controls_lock_reassign_undo_and_cam_safety(self) -> None:
        if not COMPAT_SVG.exists():
            self.skipTest(f"Review SVG not present: {COMPAT_SVG}")

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            copy_svg = tmp_path / COMPAT_SVG.name
            shutil.copy2(COMPAT_SVG, copy_svg)

            sess = ProjectSession(workspace_dir=tmp_path)
            sess.new_project("CAM_Safety_Test", 550.0, 900.0, 600.0, 950.0, 24.0, force=True)
            sess.import_into_project(copy_svg, mode="keep")

            # Independent visibility, lock, and export settings
            sess.update_layer("layer_engrave", visible=False)
            ly_eng = next(ly for ly in sess.doc.layers if ly.layer_id == "layer_engrave")
            self.assertFalse(ly_eng.visible)
            self.assertFalse(ly_eng.locked)
            self.assertTrue(ly_eng.export_enabled)

            sess.update_layer("layer_engrave", locked=True)
            eng_pid = next(p.path_id for p in sess.doc.paths if p.layer_id == "layer_engrave")
            with self.assertRaisesRegex(ValueError, "locked"):
                sess.assign_paths_to_layer([eng_pid], "layer_reference")

            # Unlock, reassign to Reference, verify CAM stale & Undo
            sess.update_layer("layer_engrave", locked=False, visible=True)
            sess.generate_cam_job(stock_thickness_mm=24.0)
            self.assertFalse(sess.doc.is_toolpath_stale)

            sess.assign_paths_to_layer([eng_pid], "layer_reference")
            self.assertTrue(sess.doc.is_toolpath_stale)
            self.assertEqual(next(p for p in sess.doc.paths if p.path_id == eng_pid).layer_id, "layer_reference")

            # Undo restores original layer assignment
            self.assertTrue(sess.undo())
            self.assertEqual(next(p for p in sess.doc.paths if p.path_id == eng_pid).layer_id, "layer_engrave")

            # CAM safety: verify through-cut ops NEVER target engraving paths, and area engraving emits notice
            job = generate_cam_job(sess.doc, stock_thickness_mm=24.0)
            ops_by_id = {op.operation.operation_id: op for op in job.operations}
            self.assertEqual(len(ops_by_id["OP01_ENGRAVE"].swept_corridors), 32)
            self.assertTrue(any("ENGRAVING AREA BOUNDARY NOTICE" in w for w in ops_by_id["OP01_ENGRAVE"].warnings))
            self.assertEqual(len(ops_by_id["OP03_PERIMETER"].swept_corridors), 1)

            # CAM safety: Unassigned path blocks production release
            sess.assign_paths_to_layer([eng_pid], "layer_unassigned")
            sess.generate_cam_job(stock_thickness_mm=24.0)
            with self.assertRaisesRegex(ValueError, "Unassigned"):
                sess.update_release_state("released_for_production")

            # CAM safety: Empty engraving layer blocks production release and does NOT fall back to cutting layer_cut
            sess.undo()
            all_eng_ids = [p.path_id for p in sess.doc.paths if p.layer_id == "layer_engrave"]
            sess.assign_paths_to_layer(all_eng_ids, "layer_reference")
            job_no_eng = sess.generate_cam_job(stock_thickness_mm=24.0)
            eng_op_dict = next(o for o in job_no_eng["operations"] if o["operation_id"] == "OP01_ENGRAVE")
            self.assertLessEqual(eng_op_dict["moves_count"], 2)
            with self.assertRaisesRegex(ValueError, "engraving layer is empty"):
                sess.update_release_state("released_for_production")


if __name__ == "__main__":
    unittest.main()
