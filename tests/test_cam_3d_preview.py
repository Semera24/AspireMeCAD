"""Verification tests for VCarve/Carbide-style 3D CAM Preview, 2.5 cm Z-depth extrusion, wood/infill colors, and M1 memory/speed."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import LayerRecord, PathRecord, PathSegment, SubpathRecord
from cnc_vector_studio.geometry.path_edit import segments_to_d
from cnc_vector_studio.ui.main_window import MainWindow


def _rect_sp(x0: float, y0: float, x1: float, y1: float, ccw: bool = True) -> SubpathRecord:
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)] if ccw else [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    return SubpathRecord(
        segments=tuple(PathSegment("line", pts[i], pts[(i + 1) % 4]) for i in range(4)),
        closure="explicit_closed",
        closed_explicitly=True,
    )


class TestCam3DPreview(unittest.TestCase):
    def test_3d_depth_25mm_color_studio_and_m1_sleep_efficiency(self) -> None:
        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        win.resize(1360, 860)

        with tempfile.TemporaryDirectory() as td:
            sess = ProjectSession(workspace_dir=Path(td))
            sess.new_project(project_name="Cross_3D_25mm", canvas_width_mm=600.0, canvas_height_mm=950.0)
            doc = sess.doc
            assert doc is not None
            doc.stock_width_mm = 600.0
            doc.stock_height_mm = 950.0
            doc.stock_thickness_mm = 25.0  # 2.5 cm!
            mp = doc.mm_per_px

            outer = _rect_sp(40.0 / mp, 40.0 / mp, 560.0 / mp, 910.0 / mp, ccw=True)
            hole = _rect_sp(140.0 / mp, 200.0 / mp, 240.0 / mp, 320.0 / mp, ccw=False)
            cut_rec = PathRecord(
                path_id="cut_body",
                subpaths=(outer, hole),
                fill="#000000",
                d_normalized=segments_to_d((outer, hole)),
                layer_id="layer_cut",
                geometry_kind="boundary",
            )
            eng_sp = (_rect_sp(260.0 / mp, 380.0 / mp, 340.0 / mp, 560.0 / mp, ccw=True),)
            eng_rec = PathRecord(
                path_id="eng_relief",
                subpaths=eng_sp,
                fill="#0284c7",
                d_normalized=segments_to_d(eng_sp),
                layer_id="layer_engrave",
                geometry_kind="area",
            )
            doc.layers = [
                LayerRecord(layer_id="layer_cut", name="Through Cuts", operation_role="cut", color="#dc2626"),
                LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", operation_role="engrave_area", color="#0284c7"),
            ]
            doc.paths = [cut_rec, eng_rec]

            win._current_doc = doc
            win._sync_all_views_from_project_model()

            # 1. Verify live cm readout for 25.0 mm = 2.50 cm
            self.assertIn("2.50 cm", win.lbl_cam_thick_cm.text())
            self.assertIn("2.50 cm", win.lbl_project_thick_cm.text())
            # While in 2D mode, 3D cache is completely asleep (None)
            self.assertIsNone(win.cam_3d_view._z_top_mm)

            # 2. Toggle to 3D Preview and measure M1 build + render speed
            t0 = time.perf_counter()
            win.btn_toggle_3d.setChecked(True)
            app.processEvents()
            img_25mm = win.cam_3d_view.render_to_image(800, 600)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 1500.0)
            self.assertIsNotNone(win.cam_3d_view._z_top_mm)
            self.assertAlmostEqual(win.cam_3d_view._stock_thick_mm, 25.0, places=2)

            # 3. Verify changing depth from 25.0 mm (2.5 cm) to 8.0 mm (0.8 cm) visibly alters 3D rendered depth!
            win.cam_3d_view.set_camera_preset("edge")
            img_edge_25 = win.cam_3d_view.render_to_image(700, 520)
            ptr25 = img_edge_25.constBits()
            arr_edge_25 = np.frombuffer(ptr25, dtype=np.uint8).reshape((520, 700, 4)).copy()

            win.spin_cam_stock_thick.setValue(8.0)
            app.processEvents()
            self.assertIn("0.80 cm", win.lbl_cam_thick_cm.text())
            img_edge_8 = win.cam_3d_view.render_to_image(700, 520)
            arr_edge_8 = np.frombuffer(img_edge_8.constBits(), dtype=np.uint8).reshape((520, 700, 4)).copy()
            diff_depth = np.mean(np.abs(arr_edge_25.astype(np.float32) - arr_edge_8.astype(np.float32)))
            self.assertGreater(diff_depth, 1.5)

            # 4. Verify Wood Color & Gold Infill Color choices visibly change rendered pixels
            win.spin_cam_stock_thick.setValue(25.0)
            win.combo_op1_mode.setCurrentIndex(1)  # Pocket clear so infill covers interior area
            win.cam_3d_view.set_camera_preset("iso")
            win.cam_3d_view.set_wood_preset("wanza")
            win.cam_3d_view.set_engrave_fill("natural")
            arr_wanza = np.frombuffer(win.cam_3d_view.render_to_image(640, 480).constBits(), dtype=np.uint8).copy()

            win.cam_3d_view.set_wood_preset("walnut")
            win.cam_3d_view.set_engrave_fill("gold")
            arr_walnut_gold = np.frombuffer(win.cam_3d_view.render_to_image(640, 480).constBits(), dtype=np.uint8).copy()
            diff_color = np.mean(np.abs(arr_wanza.astype(np.float32) - arr_walnut_gold.astype(np.float32)))
            self.assertGreater(diff_color, 5.0)

            # 5. Verify Raw Sanded vs High-Gloss Varnish / Polish visibly alters tone & specular sheen
            win.cam_3d_view.set_finish_preset("raw")
            arr_raw = np.frombuffer(win.cam_3d_view.render_to_image(640, 480).constBits(), dtype=np.uint8).copy()
            win.cam_3d_view.set_finish_preset("high_gloss")
            arr_gloss = np.frombuffer(win.cam_3d_view.render_to_image(640, 480).constBits(), dtype=np.uint8).copy()
            self.assertGreater(np.mean(np.abs(arr_raw.astype(np.float32) - arr_gloss.astype(np.float32))), 1.5)

            # 6. Verify True Transparent PNG Alpha export (alpha==0 in empty corners, alpha==255 on Cross)
            img_trans = win.cam_3d_view.render_to_image(500, 400, transparent_bg=True)
            arr_trans = np.frombuffer(img_trans.constBits(), dtype=np.uint8).reshape((400, 500, 4))
            self.assertEqual(int(arr_trans[2, 2, 3]), 0)
            self.assertGreater(int(np.max(arr_trans[:, :, 3])), 240)

            # 7. Verify 1-page Client Presentation PDF Sheet & Binary .STL Mesh export
            pdf_out = Path(td) / "Client_Presentation.pdf"
            stl_out = Path(td) / "Cross_Mesh_25mm.stl"
            win.cam_3d_view.export_presentation_sheet(pdf_out)
            win.cam_3d_view.export_stl_mesh(stl_out)
            self.assertTrue(pdf_out.exists() and pdf_out.stat().st_size > 5000)
            self.assertTrue(pdf_out.read_bytes().startswith(b"%PDF"))
            stl_bytes = stl_out.read_bytes()
            import struct
            tri_cnt = struct.unpack("<I", stl_bytes[80:84])[0]
            self.assertGreater(tri_cnt, 100)
            self.assertEqual(len(stl_bytes), 84 + 50 * tri_cnt)

            # 8. Verify saving & reopening .cncvector preserves Wood, Polish Finish, Fill & Backdrop!
            from cnc_vector_studio.projects.archive import load_project_archive, save_project_archive
            win.cam_3d_view.set_backdrop("white_catalog")
            win._persist_3d_appearance_to_doc()
            arc_path = Path(td) / "Polished_Cross_Saved.cncvector"
            save_project_archive(arc_path, None, win._current_doc)

            win2 = MainWindow()
            loaded_doc, _ = load_project_archive(arc_path, Path(td) / "reopen_work")
            win2._current_doc = loaded_doc
            win2._sync_all_views_from_project_model()
            self.assertEqual(win2.cam_3d_view.wood_preset_id, "walnut")
            self.assertEqual(win2.cam_3d_view.finish_preset_id, "high_gloss")
            self.assertEqual(win2.cam_3d_view.engrave_fill_id, "gold")
            self.assertEqual(win2.cam_3d_view.backdrop_id, "white_catalog")
            win2._exported_current = True
            win2.close()

            # 9. Toggle back to 2D -> verify 3D heightmap memory is immediately freed (0 MB idle)
            win.btn_toggle_3d.setChecked(False)
            app.processEvents()
            self.assertIsNone(win.cam_3d_view._z_top_mm)
            self.assertTrue(win.vector_view.isVisible() or not win.cam_3d_view.isVisible())

        win._exported_current = True
        win.close()
        app.processEvents()

    def test_private_cost_estimator_and_browser_desktop_parity(self) -> None:
        import json
        import threading
        import urllib.request
        from cnc_vector_studio.automation.server import LocalAutomationServer
        from cnc_vector_studio.domain.models import compute_job_cost_estimate

        # 1. Verify private ETB cost estimator math
        est = compute_job_cost_estimate(
            cycle_time_minutes=30.0,
            hourly_router_rate=1600.0,
            timber_cost=4200.0,
            finishing_cost=800.0,
            margin_pct=40.0,
            currency="ETB",
        )
        self.assertAlmostEqual(est["machining_cost"], 800.0, places=2)
        self.assertAlmostEqual(est["total_production_cost"], 5800.0, places=2)
        self.assertAlmostEqual(est["suggested_client_price"], 5800.0 / 0.60, places=1)

        # 2. Verify live Browser server parity (Clean Light CAD, /preview_3d, /export_3d/pdf, /export_3d/stl, split Mach3 export)
        with tempfile.TemporaryDirectory() as td:
            sess = ProjectSession(workspace_dir=Path(td))
            sess.new_project(project_name="Browser_Parity_Cross", canvas_width_mm=600.0, canvas_height_mm=950.0)
            doc = sess.doc
            assert doc is not None
            mp = doc.mm_per_px
            outer = _rect_sp(40.0 / mp, 40.0 / mp, 560.0 / mp, 910.0 / mp, ccw=True)
            hole = _rect_sp(140.0 / mp, 200.0 / mp, 240.0 / mp, 320.0 / mp, ccw=False)
            doc.layers = [
                LayerRecord(layer_id="layer_cut", name="Through Cuts", operation_role="cut", color="#dc2626"),
                LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", operation_role="engrave_area", color="#0284c7"),
            ]
            doc.paths = [
                PathRecord(
                    path_id="cut_body",
                    subpaths=(outer, hole),
                    fill="#000000",
                    d_normalized=segments_to_d((outer, hole)),
                    layer_id="layer_cut",
                    geometry_kind="boundary",
                ),
                PathRecord(
                    path_id="eng_relief",
                    subpaths=(_rect_sp(260.0 / mp, 380.0 / mp, 340.0 / mp, 560.0 / mp, ccw=True),),
                    fill="#0284c7",
                    d_normalized=segments_to_d((_rect_sp(260.0 / mp, 380.0 / mp, 340.0 / mp, 560.0 / mp, ccw=True),)),
                    layer_id="layer_engrave",
                    geometry_kind="area",
                ),
            ]

            srv = LocalAutomationServer(("127.0.0.1", 0), sess)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                from cnc_vector_studio import BUILD_ID, __version__
                base = f"http://127.0.0.1:{port}"
                health = json.loads(urllib.request.urlopen(f"{base}/health").read().decode("utf-8"))
                self.assertEqual(health["version"], __version__)
                self.assertEqual(health["build_id"], BUILD_ID)

                html = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                self.assertIn("theme-light-cad", html)
                self.assertIn('id="main_toolbar_frame"', html)
                self.assertIn('id="compact_context_bar"', html)
                self.assertIn('id="inspector_dock"', html)
                self.assertIn('id="splitter-raster"', html)
                self.assertIn('id="splitter-inspector"', html)
                self.assertIn('id="btn-sculpt-mode"', html)
                self.assertIn('id="rng-sculpt-stretch"', html)
                self.assertIn('id="rng-sculpt-bend"', html)
                self.assertIn('id="combo-sidebar-section"', html)
                self.assertIn('id="status_bar"', html)
                self.assertIn("Fit to Canvas", html)
                self.assertIn("w3d-stage", html)
                self.assertIn("w3d-clamps", html)
                self.assertIn("bit_accuracy", html)
                self.assertIn("txt-engrave-str", html)
                self.assertIn("w3d-finish", html)
                self.assertIn("satin_varnish", html)
                self.assertIn("mach3", html)
                self.assertIn("web-cost-summary", html)

                png_3d = urllib.request.urlopen(
                    f"{base}/preview_3d?wood=custom&custom_wood=a85520&finish=high_gloss&fill=custom&custom_fill=ffd700&stock_th=25"
                ).read()
                self.assertTrue(png_3d.startswith(b"\x89PNG"))
                self.assertGreater(len(png_3d), 5000)

                pdf_3d = urllib.request.urlopen(f"{base}/export_3d/pdf?wood=walnut&finish=satin_varnish&fill=gold").read()
                self.assertTrue(pdf_3d.startswith(b"%PDF"))

                sheet_png = urllib.request.urlopen(f"{base}/export_3d/pdf?wood=walnut&finish=satin_varnish&fill=gold&fmt=png").read()
                self.assertTrue(sheet_png.startswith(b"\x89PNG"))

                stl_3d = urllib.request.urlopen(f"{base}/export_3d/stl?stock_th=25").read()
                self.assertGreater(len(stl_3d), 5000)

                proj_bytes = urllib.request.urlopen(f"{base}/project/download_cncvector").read()
                self.assertGreater(len(proj_bytes), 500)

                import base64
                up_req = urllib.request.Request(
                    f"{base}/project/upload_file",
                    data=json.dumps({
                        "filename": "reopened.cncvector",
                        "data_b64": base64.b64encode(proj_bytes).decode("ascii"),
                        "action": "open",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                up_res = json.loads(urllib.request.urlopen(up_req).read().decode("utf-8"))
                self.assertTrue(up_res["success"])

                req = urllib.request.Request(
                    f"{base}/cam/export_operator_usb",
                    data=json.dumps({
                        "dialect": "mach3",
                        "stock_thickness_mm": 25.0,
                        "assigned_operation_ids": ["OP03_PERIMETER"],
                        "include_stage_vectors": False,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                usb_res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
                self.assertTrue(usb_res["success"])
                self.assertEqual(usb_res["gcode_files"], ["03_OP03_PERIMETER.tap"])
                self.assertTrue(usb_res.get("download_rel"))

                # Test New Project (300 x 200 mm) + Dual-Channel PNG upload -> auto-fits & centers inside 300 x 200 mm canvas!
                from PIL import Image, ImageDraw
                png_path = Path(td) / "test_cross_blue_black.png"
                im = Image.new("RGB", (800, 1200), (255, 255, 255))
                dr = ImageDraw.Draw(im)
                dr.rectangle([120, 80, 680, 1120], fill=(15, 15, 15))
                dr.rectangle([260, 260, 540, 940], fill=(0, 60, 245))
                im.save(png_path, "PNG")

                new_req = urllib.request.Request(
                    f"{base}/project/new",
                    data=json.dumps({
                        "project_name": "Benchtop Cross",
                        "canvas_width_mm": 300.0,
                        "canvas_height_mm": 200.0,
                        "stock_width_mm": 320.0,
                        "stock_height_mm": 220.0,
                        "stock_thickness_mm": 18.0,
                        "force": True,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(new_req).read()

                png_up_req = urllib.request.Request(
                    f"{base}/project/upload_file",
                    data=json.dumps({
                        "filename": "test_cross_blue_black.png",
                        "data_b64": base64.b64encode(png_path.read_bytes()).decode("ascii"),
                        "action": "import",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                png_up_res = json.loads(urllib.request.urlopen(png_up_req).read().decode("utf-8"))
                self.assertTrue(png_up_res["success"])
                st_after = png_up_res["state"]
                self.assertAlmostEqual(st_after["physical_width_mm"], 300.0, places=1)
                self.assertAlmostEqual(st_after["physical_height_mm"], 200.0, places=1)
                ab_after = st_after["artwork_bounds"]
                # Tall image (800x1200) inside landscape 300x200 canvas (10mm margin -> max height 180mm) must fit cleanly inside!
                self.assertLessEqual(ab_after["height_mm"], 182.0)
                self.assertGreaterEqual(ab_after["height_mm"], 175.0)
                self.assertLessEqual(ab_after["width_mm"], 281.0)
                # Centered horizontally inside 300 mm canvas
                cx_mm = 0.5 * (ab_after["min_x_mm"] + ab_after["max_x_mm"])
                cy_mm = 0.5 * (ab_after["min_y_mm"] + ab_after["max_y_mm"])
                self.assertAlmostEqual(cx_mm, 150.0, delta=2.0)
                self.assertAlmostEqual(cy_mm, 100.0, delta=2.0)
                # Both Cut and Shallow Engraving layers extracted!
                ly_map = {ly["layer_id"]: ly["path_count"] for ly in st_after["layers"]}
                self.assertGreaterEqual(ly_map.get("layer_cut", 0), 1)
                self.assertGreaterEqual(ly_map.get("layer_engrave", 0), 1)

                # Test PhysCAD-inspired features:
                # 1. Stage 2 (Op 1 Done: Holes pierced, outer uncut) + Clamps & G54 + Bit Accuracy rest-material check
                png_acc = urllib.request.urlopen(
                    f"{base}/preview_3d?finish=bit_accuracy&stage=op2_holes&clamps=1&stock_th=24"
                ).read()
                self.assertTrue(png_acc.startswith(b"\x89PNG"))
                self.assertGreater(len(png_acc), 5000)

                # 2. 3-View Auto-Dimensioned Engineering Shop Drawing PDF
                dwg_pdf = urllib.request.urlopen(f"{base}/export_3d/drawing_pdf?stock_th=24").read()
                self.assertTrue(dwg_pdf.startswith(b"%PDF"))
                self.assertGreater(len(dwg_pdf), 10000)

                # 3. 360-degree Turntable Animated GIF export
                spin_gif = urllib.request.urlopen(f"{base}/export_3d/gif?wood=wanza&finish=high_gloss").read()
                self.assertTrue(spin_gif.startswith(b"GIF8"))
                self.assertGreater(len(spin_gif), 10000)

                # 4. Engraving Text Tool (Amharic / Ge'ez + Latin -> Pure Cubic Bézier Contours + Undo!)
                txt_req = urllib.request.Request(
                    f"{base}/project/add_text",
                    data=json.dumps({
                        "text": "መስቀል 2026",
                        "font_family": "Kefa",
                        "height_mm": 14.0,
                        "placement": "pedestal",
                        "layer_id": "layer_engrave",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                txt_res = json.loads(urllib.request.urlopen(txt_req).read().decode("utf-8"))
                self.assertTrue(txt_res["success"])
                self.assertGreaterEqual(txt_res["text_info"]["contour_count"], 4)
                self.assertAlmostEqual(txt_res["text_info"]["height_mm"], 14.0, delta=1.0)

                # 5. Sculpt & Bend API (/sculpt/region + /sculpt/apply live preview + commit + Undo!)
                reg_res = json.loads(urllib.request.urlopen(f"{base}/sculpt/region?preset=supporters").read().decode("utf-8"))
                self.assertGreater(reg_res["width_mm"], 50.0)
                w_before = reg_res["width_mm"]

                sc_prev_req = urllib.request.Request(
                    f"{base}/sculpt/apply",
                    data=json.dumps({
                        "mode": "regional",
                        "region_preset": "supporters",
                        "stretch_x_pct": 35.0,
                        "bend_arch_mm": 22.0,
                        "mirror_symmetry": True,
                        "pin_center_stem": True,
                        "preview": True,
                        "commit_preview": True,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                sc_res = json.loads(urllib.request.urlopen(sc_prev_req).read().decode("utf-8"))
                self.assertTrue(sc_res["success"])
                self.assertTrue(sc_res["committed"])
                w_after = sc_res["state"]["artwork_bounds"]["width_mm"]
                self.assertGreater(w_after, w_before + 15.0)

                # Undo restores exact pre-sculpt width in 1 step!
                undo_req = urllib.request.Request(f"{base}/undo", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(undo_req).read()
                st_undone = json.loads(urllib.request.urlopen(f"{base}/state").read().decode("utf-8"))
                self.assertAlmostEqual(st_undone["artwork_bounds"]["width_mm"], w_before, delta=0.5)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_left_to_right_splitter_resize_and_sculpt_engine(self) -> None:
        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        win.resize(1440, 900)
        win.show()
        app.processEvents()
        try:
            # Enable BOTH Raster View AND 3D Preview (the exact state from user's screenshot!)
            win._inspector_dock.hide()
            win.btn_toggle_3d.setChecked(True)
            win.btn_toggle_raster.setChecked(True)
            app.processEvents()

            self.assertEqual(win.preview_splitter.handleWidth(), 9)
            self.assertLessEqual(win._inspector_dock.minimumWidth(), 300)

            # Dragging preview_splitter from left to right must expand left_tabs smoothly past 60% of window width!
            total_sp = max(600, sum(win.preview_splitter.sizes()))
            win.preview_splitter.setSizes([int(total_sp * 0.65), int(total_sp * 0.35)])
            app.processEvents()
            sizes = win.preview_splitter.sizes()
            self.assertGreaterEqual(
                sizes[0],
                int(sum(sizes) * 0.60),
                f"Expected left Raster View >= 60% of splitter width when dragged right, got {sizes}",
            )

            # Verify Sculpt mode toggles cleanly & maintains closed contours
            win.btn_sculpt_mode.setChecked(True)
            app.processEvents()
            self.assertTrue(win.vector_view.sculpt_mode)
            self.assertFalse(win.btn_toggle_3d.isChecked())
        finally:
            win._exported_current = True
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()

