"""End-to-end tests for the unified, revisioned Project-to-CAM pipeline and Toolpath Preview."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.cam.pipeline_state import (
    analyze_project_cam_readiness,
    bump_revision,
    ensure_pipeline_revisions,
    is_operation_stale,
    op_revision_signature,
    preview_cache_key,
    probe_preview_pixel,
)
from cnc_vector_studio.cam.production_cam import (
    _generate_op_gcode_lines,
    export_production_cam_package,
)
from cnc_vector_studio.cam.toolpath_preview_engine import ToolpathPreviewSession, parse_gcode_segments
from cnc_vector_studio.cam.two_sided_setup import TwoSidedSetupSpec, build_default_operations
from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
)
from cnc_vector_studio.projects.archive import load_project_archive, save_project_archive
from cnc_vector_studio.relief.component_assembly import (
    ReliefComponentItem,
    compose_assembly_for_doc,
    persist_assembled_relief_to_doc,
)
from cnc_vector_studio.relief.engine import evaluate_relief_model
from cnc_vector_studio.ui.relief_regions_panel import ReliefRegionsPanel
from cnc_vector_studio.ui.toolpath_preview_panel import ToolpathPreviewPanel


def _make_rect_subpath(x0: float, y0: float, x1: float, y1: float) -> SubpathRecord:
    segs = (
        PathSegment("line", (x0, y0), (x1, y0)),
        PathSegment("line", (x1, y0), (x1, y1)),
        PathSegment("line", (x1, y1), (x0, y1)),
        PathSegment("line", (x0, y1), (x0, y0)),
    )
    return SubpathRecord(segments=segs, closure="closed", closed_explicitly=True)


def _make_generic_two_sided_doc(work_dir: Path) -> tuple[VectorDocument, Path]:
    """Build a generic non-cross plaque (220x160 mm) with 2 openings + Front & Back relief PNGs."""
    sw_mm, sh_mm, sth_mm = 260.0, 200.0, 24.0
    outer = _make_rect_subpath(20.0, 20.0, 240.0, 180.0)
    hole1 = _make_rect_subpath(45.0, 45.0, 75.0, 75.0)
    hole2 = _make_rect_subpath(185.0, 125.0, 215.0, 155.0)

    paths = [
        PathRecord(path_id="outer_plaque", subpaths=(outer,), geometry_kind="outer_contour"),
        PathRecord(path_id="hole_left", subpaths=(hole1,), geometry_kind="inner_contour"),
        PathRecord(path_id="hole_right", subpaths=(hole2,), geometry_kind="inner_contour"),
    ]
    doc = VectorDocument(
        project_name="Generic_Plaque_Test",
        canvas_width_px=260,
        canvas_height_px=200,
        physical_width_mm=260.0,
        physical_height_mm_override=200.0,
        mm_per_px_override=1.0,
        stock_width_mm=sw_mm,
        stock_height_mm=sh_mm,
        stock_thickness_mm=sth_mm,
        raw_svg='<svg xmlns="http://www.w3.org/2000/svg" width="260" height="200"/>',
        layers=[LayerRecord(layer_id="layer_main", name="Main")],
        paths=paths,
    )

    yy, xx = np.mgrid[0:128, 0:128]
    r = np.sqrt(((xx - 63.5) / 56.0) ** 2 + ((yy - 63.5) / 56.0) ** 2)
    dome = np.clip(1.0 - r * r, 0.0, 1.0)
    dome_u16 = np.round(dome * 65535.0).astype(np.uint16)

    front_png = work_dir / "front_medallion.png"
    back_png = work_dir / "back_crest.png"
    cv2.imwrite(str(front_png), dome_u16)
    cv2.imwrite(str(back_png), dome_u16)

    c_front = ReliefComponentItem(
        component_id="cmp_f1",
        name="Front_Medallion",
        face="front",
        source_png_path=str(front_png),
        center_x_mm=130.0,
        center_y_mm=100.0,
        width_mm=90.0,
        height_mm=90.0,
        shape_height_mm=4.5,
        edge_feather_mm=1.0,
    )
    c_back = ReliefComponentItem(
        component_id="cmp_b1",
        name="Back_Crest",
        face="back",
        source_png_path=str(back_png),
        center_x_mm=130.0,
        center_y_mm=100.0,
        width_mm=70.0,
        height_mm=70.0,
        shape_height_mm=3.5,
        edge_feather_mm=1.0,
    )
    doc.relief_model = {"assembly_components": [c_front.to_dict(), c_back.to_dict()]}
    asm = compose_assembly_for_doc(doc, [c_front, c_back], grid_max_dim=260, flip_axis="x")
    persist_assembled_relief_to_doc(doc, work_dir, asm)
    return doc, work_dir


class TestUnifiedCAMPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_generic_non_cross_pipeline_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cvs_generic_test_") as td:
            work_dir = Path(td)
            doc, _ = _make_generic_two_sided_doc(work_dir)
            info = analyze_project_cam_readiness(doc)
            self.assertEqual(info["open_subpaths"], 0)
            self.assertEqual(info["inner_openings_est"], 2)
            self.assertTrue(info["has_front_relief"])
            self.assertTrue(info["has_back_relief"])
            self.assertGreater(info["front_relief_max_z_mm"], 4.0)
            self.assertGreater(info["back_relief_max_z_mm"], 3.0)

            setup = TwoSidedSetupSpec(job_type="two_sided")
            ops = build_default_operations(setup, doc=doc)
            setup.operations = ops
            doc.relief_model["two_sided_setup"] = setup.to_dict()

            f_ops = [o for o in ops if o.face == "front" and o.op_kind.startswith("3d_")]
            b_ops = [o for o in ops if o.face == "back" and o.op_kind.startswith("3d_")]
            self.assertTrue(len(f_ops) >= 2)
            self.assertTrue(len(b_ops) >= 2)
            for op in ops:
                self.assertNotIn("cross", op.name.lower())
                self.assertNotIn("ethiopian", op.name.lower())

            eval_res = evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)
            self.assertTrue(np.any(eval_res.wood_mask))
            self.assertTrue(np.any(eval_res.hole_mask))
            front_depth = float(np.max(doc.stock_thickness_mm - eval_res.z_front_mm[eval_res.wood_mask]))
            back_depth = float(np.max(eval_res.z_back_mm[eval_res.wood_mask]))
            self.assertGreater(front_depth, 3.8)
            self.assertGreater(back_depth, 2.8)

            f_rough = next(o for o in ops if o.op_kind == "3d_roughing" and o.face == "front")
            b_rough = next(o for o in ops if o.op_kind == "3d_roughing" and o.face == "back")
            b_fin = next(o for o in ops if o.op_kind == "3d_finishing" and o.face == "back")

            for op in (f_rough, b_rough, b_fin):
                lines = _generate_op_gcode_lines(
                    op,
                    setup.get_tool(op.tool_id),
                    setup,
                    doc,
                    eval_res,
                    doc.stock_width_mm,
                    doc.stock_height_mm,
                    doc.stock_thickness_mm,
                    "Generic_Test",
                )
                segs = parse_gcode_segments(
                    lines,
                    face=op.face,
                    z_zero_ref=(setup.front_z_zero if op.face == "front" else setup.back_z_zero),
                    stock_w_mm=doc.stock_width_mm,
                    stock_h_mm=doc.stock_height_mm,
                    stock_th_mm=doc.stock_thickness_mm,
                    flip_axis=setup.flip_axis,
                )
                cut_segs = [s for s in segs if not s.is_rapid]
                self.assertGreater(len(cut_segs), 20, f"Expected real G-code cuts for {op.name}")
                op.status = "calculated"
                op.calculated_rev = op_revision_signature(doc, op)
                self.assertFalse(is_operation_stale(doc, op))

            sim_sess = ToolpathPreviewSession()
            sim_sess.ensure_initialized(doc, setup)
            key_before = sim_sess._doc_key
            sim_sess.enqueue_operations(doc, setup, ops, eval_res=eval_res)
            sim_sess.finish_all_pending()
            self.assertTrue(sim_sess.remove_outer_waste())
            # Hide Waste must preserve solid artwork body (never delete tabbed part)
            rem_after_waste = sim_sess._remaining_wood()
            kept_body = rem_after_waste[sim_sess.wood_mask_stock & (~sim_sess.hidden_waste_mask)]
            self.assertGreater(len(kept_body), int(np.count_nonzero(sim_sess.wood_mask_stock) * 0.9))

            stats = sim_sess.get_statistics()
            self.assertGreater(stats["material_removed_pct"], 0.1)
            self.assertGreater(stats["front_cut_max_mm"], 2.0)
            self.assertGreater(stats["back_cut_max_mm"], 2.0)

            sim_sess.color_mode = "comparison"
            comp_png = sim_sess.render_png(face="back")
            self.assertGreater(len(comp_png), 500)
            sec_png = sim_sess.render_section_png(axis="x", pos_frac=0.5)
            self.assertGreater(len(sec_png), 500)

            hole_probe = probe_preview_pixel(doc, sim_sess, stock_x_mm=60.0, stock_y_mm=140.0, face="front", setup=setup)
            self.assertEqual(hole_probe["region_kind"], "through_opening")
            self.assertTrue(hole_probe["all_contours_closed"])

            out_probe = probe_preview_pixel(doc, sim_sess, stock_x_mm=5.0, stock_y_mm=5.0, face="front", setup=setup)
            self.assertEqual(out_probe["region_kind"], "outside_artwork")

            doc.relief_model["two_sided_setup"] = setup.to_dict()
            bump_revision(doc, "assembly", invalidate_ops=True)
            setup_after = TwoSidedSetupSpec.from_dict(doc.relief_model["two_sided_setup"])
            f_rough_after = next(o for o in setup_after.operations if o.op_id == f_rough.op_id)
            self.assertEqual(f_rough_after.status, "stale")
            self.assertNotEqual(preview_cache_key(doc, setup_after), key_before)

            arc_path = work_dir / "generic_test.cncvector"
            save_project_archive(arc_path, None, doc)
            reopen_dir = work_dir / "reopened"
            reopen_dir.mkdir(parents=True, exist_ok=True)
            doc2, _ = load_project_archive(arc_path, reopen_dir)
            eval_reopen = evaluate_relief_model(doc2, resolution_override_mm=1.0, respect_level_visibility=False)
            self.assertAlmostEqual(
                float(np.max(doc2.stock_thickness_mm - eval_reopen.z_front_mm[eval_reopen.wood_mask])),
                front_depth,
                delta=0.15,
            )
            self.assertAlmostEqual(
                float(np.max(eval_reopen.z_back_mm[eval_reopen.wood_mask])),
                back_depth,
                delta=0.15,
            )

    def test_disposable_cross_copy_assembly_cam_regions_and_probe(self) -> None:
        orig_arc = Path(
            "/Users/yonassayfu/Desktop/The Cross Project Orginal/Orginal On Progress/"
            "04_Assembly/Ethiopian_Cross_Assembly_V1.cncvector"
        )
        if not orig_arc.is_file():
            self.skipTest(f"Sample project not found at {orig_arc}")

        with tempfile.TemporaryDirectory(prefix="cvs_cross_copy_") as td:
            td_path = Path(td)
            copy_arc = td_path / "Ethiopian_Cross_Assembly_V1_DISPOSABLE_COPY.cncvector"
            shutil.copy2(orig_arc, copy_arc)
            work_dir = td_path / "work"
            work_dir.mkdir(parents=True, exist_ok=True)

            doc, _ = load_project_archive(copy_arc, work_dir)
            sess = ProjectSession(workspace_dir=work_dir)
            sess.doc = doc
            sess.work_dir = work_dir

            info = analyze_project_cam_readiness(doc)
            self.assertEqual(info["open_subpaths"], 0)
            self.assertEqual(info["closed_subpaths"], 23)
            self.assertTrue(info["has_back_relief"])
            self.assertFalse(info["has_front_relief"])

            setup = sess.get_two_sided_setup()
            self.assertEqual(setup.job_type, "two_sided")
            eval_res = evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)
            self.assertEqual(eval_res.spec.stock_thickness_mm, float(doc.stock_thickness_mm))
            back_max_cut = float(np.max(eval_res.z_back_mm[eval_res.wood_mask]))
            self.assertGreater(back_max_cut, 3.0)

            rec_ops = [o for o in build_default_operations(setup, doc=doc) if o.enabled]
            setup.operations = rec_ops
            pkg = export_production_cam_package(
                doc,
                eval_res,
                setup,
                td_path / "cam_out",
                project_name="CrossCopy",
                sim_step_mm=1.0,
            )
            self.assertGreaterEqual(len(pkg["exported_files"]), 4)
            sim = pkg["volumetric_sim"]
            self.assertTrue(sim.passed, sim.summary_text)
            self.assertEqual(len(sim.rapid_violations), 0)
            self.assertEqual(len(sim.clamp_collisions), 0)

            rr_panel = ReliefRegionsPanel(lambda: sess, lambda: None, lambda: 4.0)
            rr_panel.load_from_doc()
            src_mode, src_face = rr_panel._resolve_active_surface(doc)
            self.assertEqual(src_mode, "assembled")
            self.assertEqual(src_face, "back")
            comp = rr_panel.compute_composited_relief()
            self.assertIsNotNone(comp)
            self.assertEqual(comp["source_mode"], "assembled")
            self.assertGreater(float(np.max(comp["z_mm"])), 3.0)

            rev_before = ensure_pipeline_revisions(doc)["regions_rev"]
            rr_panel.save_to_doc()
            self.assertEqual(ensure_pipeline_revisions(doc)["regions_rev"], rev_before + 1)

            for o in setup.operations:
                o.enabled = False
            sess.save_two_sided_setup(setup)
            tpp = ToolpathPreviewPanel(lambda: sess)
            tpp.refresh()
            tpp.preview_checked_toolpaths()
            self.assertIn("No Included", tpp.lbl_status.text())
            self.assertEqual(tpp.engine.get_statistics()["material_removed_pct"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

