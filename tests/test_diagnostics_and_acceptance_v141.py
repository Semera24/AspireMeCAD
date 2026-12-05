"""Focused regression and end-to-end acceptance tests for v1.4.1 diagnostics & fixes.

Covers all 6 reported defects and the full acceptance workflow on the approved artwork:
  /Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review/TheNewDesign/Blue cross with twin diamond cutouts.png
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.automation.server import LocalAutomationServer
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.geometry.svg_parser import load_svg_file
from cnc_vector_studio.ui.main_window import MainWindow

_APPROVED_PNG_CANDIDATES = [
    Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review/TheNewDesign/Blue cross with twin diamond cutouts.png"),
    Path(__file__).resolve().parents[1] / "dist" / "automation_workspace" / "uploads" / "Blue cross with twin diamond cutouts.png",
    Path(__file__).resolve().parents[1] / "dist" / "automation_workspace" / "testing_duplicates" / "Approved_Blue_Cross_Duplicate.png",
]
APPROVED_PNG = next((p for p in _APPROVED_PNG_CANDIDATES if p.exists()), _APPROVED_PNG_CANDIDATES[0])


def _http_post(base_url: str, route: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{base_url}{route}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req).read().decode("utf-8"))


class TestDiagnosticsAndAcceptanceV141(unittest.TestCase):
    def test_full_acceptance_workflow_browser_and_desktop(self) -> None:
        self.assertTrue(APPROVED_PNG.exists(), f"Approved PNG missing: {APPROVED_PNG}")
        app = QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            sess = ProjectSession(workspace_dir=ws, allowed_roots=[ws, APPROVED_PNG.parent])
            srv = LocalAutomationServer(("127.0.0.1", 0), sess)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            try:
                base = f"http://127.0.0.1:{port}"

                # 0. Verify build health & responsive UI markup
                health = json.loads(urllib.request.urlopen(f"{base}/health").read().decode("utf-8"))
                self.assertGreaterEqual(health["version"], "1.4.1")
                self.assertTrue(bool(health["build_id"]))

                html = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                self.assertIn("flex-wrap: wrap", html)
                self.assertIn('id="clearance-items-list"', html)
                self.assertIn('id="bridge-items-list"', html)
                self.assertIn('id="sel-import-behavior"', html)
                self.assertIn('id="st-layer-reconcile"', html)
                self.assertIn("Provisional Setup Notice", html)

                # 1. Import & dual-channel trace into a fresh project (preserving provisional 24.0 mm stock)
                _http_post(
                    base,
                    "/project/new",
                    {
                        "project_name": "Approved Blue Cross Twin Diamonds",
                        "canvas_width_mm": 550.0,
                        "canvas_height_mm": 900.0,
                        "stock_width_mm": 600.0,
                        "stock_height_mm": 950.0,
                        "stock_thickness_mm": 24.0,
                        "force": True,
                    },
                )
                imp_res = _http_post(
                    base,
                    "/project/upload_file",
                    {
                        "filename": APPROVED_PNG.name,
                        "data_b64": base64.b64encode(APPROVED_PNG.read_bytes()).decode("ascii"),
                        "action": "import",
                        "replace_existing": True,
                    },
                )
                self.assertTrue(imp_res["success"])
                self.assertTrue(imp_res["replaced_existing"])

                # Verify re-importing with replace_existing=True does NOT double/overlap paths!
                imp_again = _http_post(
                    base,
                    "/project/retrace",
                    {"filter_speckle": 4, "margin_mm": 10.0},
                )
                self.assertTrue(imp_again["success"])
                self.assertEqual(imp_again["state"]["paths"], 35)
                self.assertEqual(imp_again["state"]["subpath_contours"], 109)

                # 2. Confirm independent Cut and Engrave visibility
                png_both = urllib.request.urlopen(f"{base}/preview?mode=filled&layers=both").read()
                png_cut = urllib.request.urlopen(f"{base}/preview?mode=filled&layers=cut").read()
                png_eng = urllib.request.urlopen(f"{base}/preview?mode=filled&layers=engrave").read()
                self.assertTrue(png_both.startswith(b"\x89PNG") and len(png_both) > 4000)
                self.assertTrue(png_cut.startswith(b"\x89PNG") and len(png_cut) > 4000)
                self.assertTrue(png_eng.startswith(b"\x89PNG") and len(png_eng) > 4000)
                self.assertNotEqual(png_cut, png_eng)
                self.assertNotEqual(png_both, png_cut)

                # 3. Apply proportional sizing & centering -> 542.8 x 900.0 mm
                sz_res = _http_post(base, "/cross/size_choice", {"choice": "B"})
                self.assertTrue(sz_res["success"])
                st = json.loads(urllib.request.urlopen(f"{base}/state").read().decode("utf-8"))
                ab = st["artwork_bounds"]
                self.assertAlmostEqual(ab["width_mm"], 542.8, delta=0.2)
                self.assertAlmostEqual(ab["height_mm"], 900.0, delta=0.2)
                self.assertAlmostEqual(st["stock_thickness_mm"], 24.0, places=2)

                # Reconcile Layer vs Document Statistics (Fix #2)
                self.assertIn("stats", st)
                self.assertEqual(st["stats"]["path_elements"], 35)
                self.assertEqual(st["stats"]["subpath_contours"], 109)
                sum_ly_paths = sum(ly["path_count"] for ly in st["layers"])
                sum_ly_contours = sum(ly["contour_count"] for ly in st["layers"])
                sum_ly_nodes = sum(ly["node_count"] for ly in st["layers"])
                self.assertEqual(sum_ly_paths, st["stats"]["path_elements"])
                self.assertEqual(sum_ly_contours, st["stats"]["subpath_contours"])
                self.assertEqual(sum_ly_nodes, st["stats"]["node_count"])

                # 4. Select contour #33 and verify populated measurements (Fix #2 & Fix #4)
                cut_pid = [p.path_id for p in sess.doc.paths if p.layer_id == "layer_cut"][0]
                sel33 = _http_post(base, "/cleanup/select_id", {"path_id": cut_pid, "subpath_index": 33})
                self.assertEqual(sel33["subpath_index"], 33)
                self.assertEqual(sel33["layer_id"], "layer_cut")
                self.assertGreater(sel33["node_count"], 0)
                self.assertEqual(sel33["anchor_count"], sel33["node_count"])
                self.assertAlmostEqual(sel33["width_mm"], 14.9, delta=0.3)
                self.assertAlmostEqual(sel33["height_mm"], 12.6, delta=0.3)
                self.assertEqual(len(sel33["bbox_px"]), 4)
                self.assertTrue(sel33["d"].startswith("M"))

                # 5. Cutter Clearance, 6-Cutter Audit & Bridges (Fix #3 + v1.5.0 Inward-Offset Recheck)
                c3175 = _http_post(base, "/inspection/cutter_clearance", {"cutter_diameter_mm": 3.175})
                self.assertEqual(c3175["total_openings_checked"], 35)
                self.assertEqual(c3175["admitted_openings_count"], 35)
                self.assertGreater(c3175["corner_residual_count"], 0)
                self.assertGreater(len(c3175["flagged_openings"]), 0)
                first_flag = c3175["flagged_openings"][0]
                self.assertIn("stable_id", first_flag)
                self.assertIn("reason", first_flag)

                audit6 = _http_post(base, "/inspection/cutters_audit", {})
                self.assertEqual(len(audit6["candidate_tools_evaluated"]), 6)

                br_res = _http_post(base, "/inspection/wood_bridges", {"min_acceptable_bridge_mm": 3.0})
                self.assertGreaterEqual(br_res["total_bridges_checked"], 80)
                self.assertAlmostEqual(br_res["narrowest_bridge_mm"], 8.024, delta=0.25)
                self.assertEqual(br_res["narrow_bridge_count"], 0)

                # 6. Export & Download Clean SVG and Clean DXF -> Verify 200 OK, mm units, layers & bounds (Fix #1)
                exp_svg = _http_post(base, "/export", {"format": "svg", "filename": "Clean_Cross_Export.svg"})
                self.assertTrue(exp_svg["success"])
                self.assertEqual(exp_svg["download_rel"], "exports/Clean_Cross_Export.svg")
                dl_svg_bytes = urllib.request.urlopen(
                    f"{base}/download?file={urllib.parse.quote(exp_svg['download_rel'])}"
                ).read()
                self.assertEqual(len(dl_svg_bytes), exp_svg["file_size_bytes"])
                self.assertGreater(len(dl_svg_bytes), 20000)

                svg_root = ET.fromstring(dl_svg_bytes.decode("utf-8"))
                self.assertTrue(svg_root.attrib.get("width", "").endswith("mm"))
                self.assertTrue(svg_root.attrib.get("height", "").endswith("mm"))

                reopened_svg_doc = load_svg_file(Path(exp_svg["exported_path"]))
                svg_bounds = compute_artwork_bounds(reopened_svg_doc.paths, reopened_svg_doc.mm_per_px)
                self.assertAlmostEqual(svg_bounds["width_mm"], ab["width_mm"], delta=0.2)
                self.assertAlmostEqual(svg_bounds["height_mm"], ab["height_mm"], delta=0.2)
                svg_layer_ids = {p.layer_id for p in reopened_svg_doc.paths}
                self.assertIn("layer_cut", svg_layer_ids)
                self.assertIn("layer_engrave", svg_layer_ids)

                exp_dxf = _http_post(base, "/export", {"format": "dxf", "filename": "Clean_Cross_Export.dxf"})
                self.assertTrue(exp_dxf["success"])
                self.assertEqual(exp_dxf["download_rel"], "exports/Clean_Cross_Export.dxf")
                dl_dxf_bytes = urllib.request.urlopen(
                    f"{base}/download?file={urllib.parse.quote(exp_dxf['download_rel'])}"
                ).read()
                self.assertEqual(len(dl_dxf_bytes), exp_dxf["file_size_bytes"])
                self.assertGreater(len(dl_dxf_bytes), 50000)

                reopened_dxf_doc, _ = load_dxf_file(Path(exp_dxf["exported_path"]))
                dxf_bounds = compute_artwork_bounds(reopened_dxf_doc.paths, reopened_dxf_doc.mm_per_px)
                self.assertAlmostEqual(dxf_bounds["width_mm"], ab["width_mm"], delta=0.35)
                self.assertAlmostEqual(dxf_bounds["height_mm"], ab["height_mm"], delta=0.35)
                dxf_roles = {ly.layer_id: ly.operation_role for ly in reopened_dxf_doc.layers}
                self.assertEqual(dxf_roles.get("layer_cut"), "cut")
                self.assertEqual(dxf_roles.get("layer_engrave"), "engrave_area")

                # 7. Save & Reopen .cncvector Project -> Verify geometry, stats, and provisional 24 mm stock
                proj_bytes = urllib.request.urlopen(f"{base}/project/download_cncvector").read()
                saved_arc = ws / "Saved_Approved_Cross.cncvector"
                saved_arc.write_bytes(proj_bytes)

                sess2 = ProjectSession(workspace_dir=ws / "reopen_ws", allowed_roots=[ws, ws / "reopen_ws"])
                st_reopen = sess2.load_project(saved_arc)
                self.assertEqual(st_reopen["paths"], 35)
                self.assertEqual(st_reopen["subpath_contours"], 109)
                self.assertAlmostEqual(st_reopen["artwork_bounds"]["width_mm"], ab["width_mm"], delta=0.1)
                self.assertAlmostEqual(st_reopen["artwork_bounds"]["height_mm"], ab["height_mm"], delta=0.1)
                self.assertAlmostEqual(st_reopen["stock_thickness_mm"], 24.0, places=2)

                # 8. Desktop MainWindow focus (F / Shift+F) & clickable warning list verification
                win = MainWindow()
                win.resize(1380, 880)
                win._current_doc = sess2.doc
                win._sync_all_views_from_project_model()
                win.show()
                app.processEvents()
                try:
                    win._on_check_cutter_clearance()
                    self.assertGreater(win.list_clearance_items.count(), 0)
                    # Click first warning item -> selects contour, populates Geometry stats, and zooms tightly!
                    full_transform_m11 = win.vector_view.transform().m11()
                    first_item = win.list_clearance_items.item(0)
                    win._on_clearance_item_clicked(first_item)
                    app.processEvents()
                    focused_m11 = win.vector_view.transform().m11()
                    self.assertGreater(focused_m11, full_transform_m11 * 2.5)
                    self.assertIn("Extent:", win.lbl_sel_contour_stats.text())

                    # Shift+F restores full view!
                    win._on_focus_shortcut(full_fit=True)
                    app.processEvents()
                    restored_m11 = win.vector_view.transform().m11()
                    self.assertLess(restored_m11, focused_m11 * 0.5)
                finally:
                    win._exported_current = True
                    win.close()
                    app.processEvents()
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
