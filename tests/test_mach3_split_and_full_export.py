"""Unit and UI verification tests for Mach3 postprocessor, 3-stage bit/pocket/tab CAM, Split-Operator IP isolation, and Full Handover export."""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    SubpathRecord,
    get_standard_tool_library,
)
from cnc_vector_studio.geometry.path_edit import segments_to_d
from cnc_vector_studio.geometry.svg_parser import load_svg_file


def _make_rect_subpath(x0: float, y0: float, x1: float, y1: float, ccw: bool = True) -> SubpathRecord:
    if ccw:
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    else:
        pts = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    segs = tuple(PathSegment("line", pts[i], pts[(i + 1) % 4]) for i in range(4))
    return SubpathRecord(segments=segs, closure="explicit_closed", closed_explicitly=True)


def _create_synthetic_cross_session(ws_dir: Path) -> ProjectSession:
    sess = ProjectSession(workspace_dir=ws_dir, allowed_roots=[ws_dir])
    sess.new_project(project_name="Ethiopian_Cross_Test", canvas_width_mm=600.0, canvas_height_mm=950.0)
    doc = sess.doc
    assert doc is not None
    doc.stock_width_mm = 600.0
    doc.stock_height_mm = 950.0
    doc.stock_thickness_mm = 24.0
    mm_per_px = doc.mm_per_px

    def px(v_mm: float) -> float:
        return v_mm / mm_per_px

    # Outer cross boundary (CCW -> positive area) + 2 interior holes (CW -> negative area)
    outer_sp = _make_rect_subpath(px(25.0), px(25.0), px(575.0), px(925.0), ccw=True)
    hole1_sp = _make_rect_subpath(px(120.0), px(150.0), px(180.0), px(210.0), ccw=False)
    hole2_sp = _make_rect_subpath(px(420.0), px(150.0), px(480.0), px(210.0), ccw=False)
    cut_sps = (outer_sp, hole1_sp, hole2_sp)
    cut_rec = PathRecord(
        path_id="cross_cut_master",
        subpaths=cut_sps,
        fill="#000000",
        stroke="none",
        d_normalized=segments_to_d(cut_sps),
        layer_id="layer_cut",
        geometry_kind="boundary",
    )

    # Blue engraving relief shape in center
    eng_sp = (_make_rect_subpath(px(260.0), px(400.0), px(340.0), px(520.0), ccw=True),)
    eng_rec = PathRecord(
        path_id="christ_relief_engrave",
        subpaths=eng_sp,
        fill="#0284c7",
        stroke="none",
        d_normalized=segments_to_d(eng_sp),
        layer_id="layer_engrave",
        geometry_kind="area",
    )

    doc.layers = [
        LayerRecord(layer_id="layer_cut", name="Through Cuts", operation_role="cut", color="#dc2626"),
        LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", operation_role="engrave_area", color="#0284c7"),
    ]
    doc.paths = [cut_rec, eng_rec]
    return sess


class TestMach3SplitAndFullExport(unittest.TestCase):
    def test_woodworking_tools_pocket_engrave_smart_tabs_and_mach3_gcode(self) -> None:
        tools = {t.tool_id: t for t in get_standard_tool_library()}
        self.assertIn("T08_3175_LONG_EM", tools)
        self.assertIn("T09_635_DOWNCUT_EM", tools)
        self.assertGreaterEqual(tools["T08_3175_LONG_EM"].cutting_length_mm, 24.0)

        with tempfile.TemporaryDirectory() as tmp:
            sess = _create_synthetic_cross_session(Path(tmp))

            # 1. Outline engrave vs Pocket engrave comparison
            outline_job = sess.generate_cam_job(
                stock_thickness_mm=24.0,
                cam_settings={
                    "stock_thickness_mm": 24.0,
                    "operations": [
                        {
                            "operation_id": "OP01_ENGRAVE",
                            "name": "Outline Engrave",
                            "operation_type": "engrave_follow",
                            "tool_id": "T01_60V",
                            "target_depth_mm": 1.5,
                            "stepdown_mm": 1.5,
                            "layer_ids": ["layer_engrave"],
                        },
                        {
                            "operation_id": "OP02_CUTOUTS",
                            "name": "Inner Cutouts Long-Reach",
                            "operation_type": "profile_inside",
                            "tool_id": "T08_3175_LONG_EM",
                            "target_depth_mm": 24.0,
                            "stepdown_mm": 3.0,
                            "layer_ids": ["layer_cut"],
                        },
                        {
                            "operation_id": "OP03_PERIMETER",
                            "name": "Outer Cut Downcut + Smart Tabs",
                            "operation_type": "profile_outside",
                            "tool_id": "T09_635_DOWNCUT_EM",
                            "target_depth_mm": 24.0,
                            "stepdown_mm": 3.5,
                            "tabs_enabled": True,
                            "tab_count": 4,
                            "layer_ids": ["layer_cut"],
                        },
                    ],
                },
            )
            outline_len = outline_job["operations"][0]["total_cut_length_mm"]
            # Zero flute-deficit conflicts because T08_3175_LONG_EM has 25.4 mm LOC >= 24.0 mm oak
            self.assertEqual(len(outline_job["tool_reach_audit"]), 0)
            self.assertEqual(outline_job["operations"][2]["tabs_count"], 4)

            pocket_job = sess.generate_cam_job(
                stock_thickness_mm=24.0,
                cam_settings={
                    "stock_thickness_mm": 24.0,
                    "operations": [
                        {
                            "operation_id": "OP01_ENGRAVE",
                            "name": "Pocket Engrave",
                            "operation_type": "engrave_pocket",
                            "tool_id": "T01_60V",
                            "target_depth_mm": 1.5,
                            "stepdown_mm": 1.5,
                            "stepover_mm": 1.0,
                            "layer_ids": ["layer_engrave"],
                        },
                        {
                            "operation_id": "OP02_CUTOUTS",
                            "name": "Inner Cutouts Long-Reach",
                            "operation_type": "profile_inside",
                            "tool_id": "T08_3175_LONG_EM",
                            "target_depth_mm": 24.0,
                            "stepdown_mm": 3.0,
                            "layer_ids": ["layer_cut"],
                        },
                        {
                            "operation_id": "OP03_PERIMETER",
                            "name": "Outer Cut Downcut + Smart Tabs",
                            "operation_type": "profile_outside",
                            "tool_id": "T09_635_DOWNCUT_EM",
                            "target_depth_mm": 24.0,
                            "stepdown_mm": 3.5,
                            "tabs_enabled": True,
                            "tab_count": 4,
                            "layer_ids": ["layer_cut"],
                        },
                    ],
                },
            )
            pocket_len = pocket_job["operations"][0]["total_cut_length_mm"]
            self.assertGreater(pocket_len, outline_len * 5.0)
            self.assertFalse(any("ENGRAVING AREA BOUNDARY NOTICE" in w for w in pocket_job["warnings"]))

            # 2. Mach3 single-stage G-code safety (no M6, no M8 coolant, no initial M0 pause)
            pp_mach3 = sess.postprocess_cam_job(dialect_id="mach3", single_op_idx=2)
            gcode = pp_mach3["full_gcode"]
            self.assertIn("G21", gcode)
            self.assertIn("G90", gcode)
            self.assertNotIn("M6", gcode)
            self.assertNotIn("M8", gcode)
            self.assertNotIn("\nM0 ", gcode)

    def test_split_operator_ip_protection_datum_frame_and_full_handover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sess = _create_synthetic_cross_session(tmp_p)
            sess.generate_cam_job(stock_thickness_mm=24.0)

            # A. Operator 1 USB: Engrave + Inner Cutouts ONLY (with stage-isolated vectors + Stock Datum)
            op1_zip = tmp_p / "Op1_Engrave_InnerCuts_Mach3.zip"
            res_op1 = sess.export_operator_usb_package(
                dialect_id="mach3",
                assigned_operation_ids=["OP01_ENGRAVE", "OP02_CUTOUTS"],
                include_stage_vectors=True,
                dest_zip_path=op1_zip,
            )
            self.assertTrue(res_op1["success"])
            self.assertTrue(op1_zip.exists())
            with zipfile.ZipFile(op1_zip, "r") as zf:
                names1 = zf.namelist()
                self.assertIn("GCODE/01_OP01_ENGRAVE.tap", names1)
                self.assertIn("GCODE/02_OP02_CUTOUTS.tap", names1)
                # Must NEVER leak Operator 2's perimeter cut or combined all-ops program!
                self.assertFalse(any("OP03_PERIMETER" in n for n in names1))
                self.assertFalse(any("ALL_OPERATIONS_COMBINED" in n for n in names1))
                svg1_name = [n for n in names1 if n.endswith(".svg")][0]
                svg1_file = tmp_p / "extracted_op1.svg"
                svg1_file.write_bytes(zf.read(svg1_name))
                doc1 = load_svg_file(svg1_file)
                # Contains inner holes (2 subpaths) + engrave (1 subpath) + Stock Datum Frame (1 subpath)
                # Outer cross silhouette is stripped!
                cut_paths1 = [p for p in doc1.paths if "cut" in p.layer_id]
                self.assertEqual(sum(len(p.subpaths) for p in cut_paths1), 2)
                self.assertTrue(any("datum" in ly.layer_id.lower() or ly.operation_role == "reference" for ly in doc1.layers))

            # B. Operator 2 USB: Final Outer Perimeter ONLY (with stage-isolated vectors + Stock Datum)
            op2_zip = tmp_p / "Op2_OuterProfileOnly_Mach3.zip"
            res_op2 = sess.export_operator_usb_package(
                dialect_id="mach3",
                assigned_operation_ids=["OP03_PERIMETER"],
                include_stage_vectors=True,
                dest_zip_path=op2_zip,
            )
            self.assertTrue(res_op2["success"])
            with zipfile.ZipFile(op2_zip, "r") as zf:
                names2 = zf.namelist()
                self.assertIn("GCODE/03_OP03_PERIMETER.tap", names2)
                # Must NEVER leak Christ engraving, inner cutouts, or combined program!
                self.assertFalse(any("OP01_ENGRAVE" in n for n in names2))
                self.assertFalse(any("OP02_CUTOUTS" in n for n in names2))
                self.assertFalse(any("ALL_OPERATIONS_COMBINED" in n for n in names2))
                svg2_name = [n for n in names2 if n.endswith(".svg")][0]
                svg2_file = tmp_p / "extracted_op2.svg"
                svg2_file.write_bytes(zf.read(svg2_name))
                doc2 = load_svg_file(svg2_file)
                # Only 1 outer perimeter subpath + 1 Stock Datum Frame; 0 engraving paths!
                eng_paths2 = [p for p in doc2.paths if "engrav" in p.layer_id]
                cut_paths2 = [p for p in doc2.paths if "cut" in p.layer_id]
                self.assertEqual(len(eng_paths2), 0)
                self.assertEqual(sum(len(p.subpaths) for p in cut_paths2), 1)
                # Stock datum frame preserves identical 600 x 950 mm physical coordinate system!
                self.assertAlmostEqual(doc2.physical_width_mm, 600.0, places=2)
                self.assertAlmostEqual(doc2.physical_height_mm, 950.0, places=2)

            # C. Full Trusted Partner Handover Package
            full_zip = tmp_p / "Trusted_Partner_Full_Master.zip"
            res_full = sess.export_owner_package(dialect_id="mach3", dest_zip_path=full_zip)
            self.assertTrue(res_full["success"])
            self.assertTrue(full_zip.exists())
            with zipfile.ZipFile(full_zip, "r") as zf:
                fnames = zf.namelist()
                self.assertIn("Master_Cross_Artwork.dxf", fnames)
                self.assertIn("Master_Cross_Artwork.svg", fnames)
                self.assertIn("Master_Cross_Project.cncvector", fnames)
                self.assertIn("SETUP_INSTRUCTIONS.txt", fnames)
                self.assertIn("GCODE/00_ALL_OPERATIONS_COMBINED.tap", fnames)
                self.assertIn("GCODE/01_OP01_ENGRAVE.tap", fnames)
                self.assertIn("GCODE/02_OP02_CUTOUTS.tap", fnames)
                self.assertIn("GCODE/03_OP03_PERIMETER.tap", fnames)

    def test_desktop_ui_dropdown_chevrons_and_cam_controls(self) -> None:
        from PySide6.QtWidgets import QApplication
        from cnc_vector_studio.ui.main_window import MainWindow
        from cnc_vector_studio.ui.themes import generate_qss

        app = QApplication.instance() or QApplication([])
        qss_light = generate_qss("light_cad")
        self.assertNotIn("data:image/svg+xml", qss_light)
        self.assertIn("chevron_light.png", qss_light)

        win = MainWindow()
        self.assertEqual(win.combo_cam_dialect.currentData(), "mach3")
        self.assertEqual(win.combo_op2_tool.currentData(), "T08_3175_LONG_EM")
        self.assertEqual(win.combo_op3_tool.currentData(), "T09_635_DOWNCUT_EM")
        self.assertEqual(win.combo_export_scope.count(), 5)
        win.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
