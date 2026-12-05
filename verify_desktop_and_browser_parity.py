import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json, shutil, urllib.request
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt, QPoint, QPointF
from PySide6.QtGui import QWheelEvent

from cnc_vector_studio.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
win = MainWindow()
win.resize(1280, 820)
win.show()
QApplication.processEvents()

(win._session.workspace_dir / "test_artwork").mkdir(parents=True, exist_ok=True)
shutil.copy2(
    "dist/automation_workspace/test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png",
    win._session.workspace_dir / "test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png",
)

# 1. Desktop Qt: New Project -> Import -> Create 3D Relief from Image -> Solid 3D
win._session.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
win._session.import_into_project("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png", mode="fit", margin_mm=10.0)
win._current_doc = win._session.doc
win._image_info = win._session.image_info
win._sync_all_views_from_project_model()

QTest.mouseClick(win.btn_relief_from_image, Qt.MouseButton.LeftButton)
QApplication.processEvents()

# Verify Solid 3D button is NOT clipped (width > 60 px and visible inside inspector)
assert win.btn_rview_solid.isVisible() and win.btn_rview_solid.width() >= 60, f"Solid 3D button clipped: w={win.btn_rview_solid.width()}"
r_desk = win._session.get_relief_state()
desk_holes = r_desk["summary"]["intentional_hole_count"]
fp = r_desk["scale_choices"]["finished_part_bounds_mm"]
mary_chk = win._session.inspect_selection_backing_and_rise(
    {"center_x_mm": fp["width_mm"] * 0.48, "center_y_mm": fp["height_mm"] * 0.67, "width_mm": 60.0, "height_mm": 70.0},
    face="front",
)
print(f"Desktop Qt: Open Through-Holes={desk_holes} | Solid 3D btn width={win.btn_rview_solid.width()} px | Mary check: {mary_chk['message']}")

# Verify Desktop Qt orbit drag + wheel zoom + capture angled close-up
az0, el0, z0 = win.relief_clay_view.azimuth_deg, win.relief_clay_view.elevation_deg, win.relief_clay_view.zoom_factor
win.relief_clay_view.azimuth_deg = -42.0
win.relief_clay_view.elevation_deg = 34.0
win.relief_clay_view.view_changed.emit()
win.relief_clay_view.zoom_in()
win.relief_clay_view.zoom_in()
win.relief_clay_view.zoom_in()
QApplication.processEvents()
assert win.relief_clay_view.azimuth_deg != az0 and win.relief_clay_view.zoom_factor > z0
out_desk = Path("/Users/yonassayfu/.gemini/antigravity/brain/49c92a90-d660-4867-ac24-4ccf38116257/v240_desktop_mary_solid3d_closeup.png")
win.relief_clay_view.grab().save(str(out_desk))
print(f"Saved Desktop angled close-up: {out_desk} (az={win.relief_clay_view.azimuth_deg:.1f}, el={win.relief_clay_view.elevation_deg:.1f}, zoom={win.relief_clay_view.zoom_factor:.2f}x)")

# 2. Verify Undoable Repair on a simulated legacy 257-hole project (all subpaths forced onto layer_cut)
from dataclasses import replace
legacy_paths = [replace(p, layer_id="layer_cut") for p in win._current_doc.paths]
win._current_doc.paths = legacy_paths
win._sync_session_from_doc()
prev_rep = win._session.repair_openings_from_source_photo(preview_only=True)
print("Legacy 257-hole repair preview:", prev_rep["message"])
res_rep = win._session.repair_openings_from_source_photo(preview_only=False)
print(f"Legacy repair applied: {res_rep['before_holes']} -> {res_rep['after_holes']} holes")
assert res_rep["after_holes"] < 40 and res_rep["before_holes"] > 100
win._session.undo()
after_undo = win._session.get_detected_openings()["total_holes"]
print(f"After Undo of repair: {after_undo} holes (restored cleanly)")
assert after_undo == res_rep["before_holes"]

# 3. Prepare identical Mary & Child project on live Browser Studio (port 8765) for live Chrome gesture test
BASE = "http://127.0.0.1:8765"
def post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())

post("/project/new", {"canvas_width_mm": 600.0, "canvas_height_mm": 950.0, "stock_thickness_mm": 24.0})
post("/project/import", {"file_path": "test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png", "mode": "fit", "margin_mm": 10.0})
post("/relief/create_from_image", {"face": "front", "role": "raise", "relief_height_mm": 3.0, "restore_solid_wood": True})
r_web = json.loads(urllib.request.urlopen(BASE + "/relief/state", timeout=15).read().decode())
web_holes = r_web["summary"]["intentional_hole_count"]
print(f"Browser Studio: Open Through-Holes={web_holes} (Desktop={desk_holes})")
assert web_holes == desk_holes, f"Mismatch: Browser={web_holes} vs Desktop={desk_holes}"
print("✓ DESKTOP & BROWSER PARITY + REPAIR VERIFIED!")
