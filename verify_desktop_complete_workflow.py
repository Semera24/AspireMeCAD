import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil
import struct
from pathlib import Path
import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
def _no_modal(parent, title, text, *a, **kw):
    raise RuntimeError(f"UNEXPECTED MODAL [{title}]: {text}")
QMessageBox.warning = staticmethod(_no_modal)
QMessageBox.information = staticmethod(_no_modal)
QMessageBox.critical = staticmethod(_no_modal)

from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from cnc_vector_studio.ui.main_window import MainWindow
from cnc_vector_studio.projects.archive import save_project_archive, load_project_archive
from cnc_vector_studio.relief.engine import evaluate_relief_model
from cnc_vector_studio.relief.models import ReliefModelSpec


def load_binary_stl_vertices(stl_path: Path) -> np.ndarray:
    """Read raw binary STL triangle vertices directly from disk (independent of CNC Vector Studio)."""
    data = stl_path.read_bytes()
    n_tris = struct.unpack_from("<I", data, 80)[0]
    dt = np.dtype([
        ("normal", "<f4", (3,)),
        ("v0", "<f4", (3,)),
        ("v1", "<f4", (3,)),
        ("v2", "<f4", (3,)),
        ("attr", "<u2"),
    ])
    arr = np.frombuffer(data, dtype=dt, count=n_tris, offset=84)
    verts = np.concatenate([arr["v0"], arr["v1"], arr["v2"]], axis=0)
    return verts


def stl_z_stats_near(verts: np.ndarray, x_mm: float, y_mm: float, radius_mm: float = 3.0):
    d2 = (verts[:, 0] - x_mm) ** 2 + (verts[:, 1] - y_mm) ** 2
    sub = verts[d2 <= radius_mm ** 2]
    if len(sub) == 0:
        return None, None, 0
    return float(np.min(sub[:, 2])), float(np.max(sub[:, 2])), int(len(sub))


def sample_z_at(eval_res, x_p, y_p):
    ix = int(np.argmin(np.abs(eval_res.x_cad_1d - (eval_res.origin_offset_xy_mm[0] + x_p))))
    iy = int(np.argmin(np.abs(eval_res.y_cad_1d - (eval_res.origin_offset_xy_mm[1] + y_p))))
    return float(eval_res.z_front_mm[iy, ix]), float(eval_res.z_back_mm[iy, ix]), bool(eval_res.wood_mask[iy, ix])


app = QApplication.instance() or QApplication([])
exports_dir = Path("dist/automation_workspace/exports")
exports_dir.mkdir(parents=True, exist_ok=True)

win = MainWindow()
win.show()
QApplication.processEvents()

(win._session.workspace_dir / "test_artwork").mkdir(parents=True, exist_ok=True)
shutil.copy2(
    "dist/automation_workspace/test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png",
    win._session.workspace_dir / "test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png",
)
shutil.copy2(
    "dist/automation_workspace/test_artwork/Asymmetric_Dot_Hole_Plate.png",
    win._session.workspace_dir / "test_artwork/Asymmetric_Dot_Hole_Plate.png",
)

print("=== TEST A: ETHIOPIAN CROSS BIRD TEST (DESKTOP QT UI) ===")
win._session.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
win._session.import_file("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png")
win._current_doc = win._session.doc
win._image_info = win._session.image_info
win._sync_all_views_from_project_model()

QTest.mouseClick(win.btn_relief_from_image, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert win.canvas_stack.currentWidget() is win.relief_clay_view

ops_after_gen = win._session.get_detected_openings()
print(f"Cross 1-click Generate: {ops_after_gen['total_holes']} open through-holes, {ops_after_gen['total_features']} solid features")
assert ops_after_gen["total_holes"] >= 15

fp = win._session.get_part_scale_choices()["finished_part_bounds_mm"]
pw, ph = float(fp["width_mm"]), float(fp["height_mm"])
hm_fb = ReliefModelSpec.from_dict(win._current_doc.relief_model).components[0].fit_box_part_mm
assert abs(hm_fb["center_x_mm"] - pw * 0.5) < 0.1 and abs(hm_fb["center_y_mm"] - ph * 0.5) < 0.1

# Zoom in + toggle lower bird opening Keep Solid -> Cut Through
win.relief_clay_view.zoom_in()
win.relief_clay_view.zoom_in()
lower_holes = [o for o in ops_after_gen["openings"] if o["is_hole"] and 180.0 <= o["center_y_mm"] <= 360.0]
bird_op = lower_holes[0]
win.combo_rel_tool.setCurrentIndex(win.combo_rel_tool.findData("select"))
win._on_desktop_relief_part_clicked(bird_op["center_x_mm"], bird_op["center_y_mm"])
QTest.mouseClick(win.btn_rel_keep_solid, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_cut_through, Qt.MouseButton.LeftButton)
QApplication.processEvents()

# Left bird eye vs Right bird eye
left_eye = (pw * 0.40, ph * 0.48)
right_eye = (pw * 0.60, ph * 0.48)
eval_before = evaluate_relief_model(win._current_doc, resolution_override_mm=0.6)
z_l0, _, _ = sample_z_at(eval_before, *left_eye)
z_r0, _, _ = sample_z_at(eval_before, *right_eye)

# Brush select Left Bird Eye -> Preview +1.0 mm -> Cancel -> Preview -> Apply -> Undo -> Redo
win.combo_rel_tool.setCurrentIndex(win.combo_rel_tool.findData("brush"))
win.spin_rel_brush_diam.setValue(18.0)
win._on_desktop_relief_part_clicked(*left_eye)
win.spin_rel_local_delta.setValue(1.00)
win.spin_rel_local_smooth.setValue(0.50)

n_before = len(win._current_doc.relief_model["components"])
QTest.mouseClick(win.btn_rel_preview_edit, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert win._desktop_relief_preview_spec is not None and len(win._current_doc.relief_model["components"]) == n_before
QTest.mouseClick(win.btn_rel_cancel_preview, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert win._desktop_relief_preview_spec is None and len(win._current_doc.relief_model["components"]) == n_before

QTest.mouseClick(win.btn_rel_preview_edit, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_apply_preview, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert len(win._current_doc.relief_model["components"]) == n_before + 1

QTest.mouseClick(win.btn_rel_undo, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert len(win._current_doc.relief_model["components"]) == n_before
QTest.mouseClick(win.btn_rel_redo, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert len(win._current_doc.relief_model["components"]) == n_before + 1

# Section through Mary's nose/cheek
mary_y = ph * 0.68
win.spin_rel_sec_y.setValue(mary_y)
QTest.mouseClick(win.btn_rel_apply_sec_y, Qt.MouseButton.LeftButton)
sec_mary = win._session.sample_relief_cross_section(0.0, mary_y, pw, mary_y)
print(f"Mary Face Section (Y={mary_y:.1f} mm): Rise=+{sec_mary['max_feature_height_above_field_mm']:.2f} mm, Min Web={sec_mary.get('min_remaining_thickness_mm', sec_mary.get('min_thickness_mm', 0.0)):.2f} mm")

# Save, Reopen, Export STL, and Audit raw STL vertices
cross_proj = exports_dir / "Bird_Edit_Cross_Project.cncvector"
save_project_archive(cross_proj, win._image_info.normalized_rgba_path, win._current_doc)
reopened_cross, _ = load_project_archive(cross_proj, Path("dist/automation_workspace/.reopen_cross"))
win._current_doc = reopened_cross
win._sync_session_from_doc()
cross_stl = exports_dir / "Bird_Edit_Cross_Verified.stl"
exp_cross = win._session.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.9, dest_stl_path=cross_stl)
v_cross = load_binary_stl_vertices(cross_stl)
_, stl_zl, cnt_l = stl_z_stats_near(v_cross, *left_eye, radius_mm=2.0)
_, stl_zr, cnt_r = stl_z_stats_near(v_cross, *right_eye, radius_mm=2.0)
_, _, cnt_hole = stl_z_stats_near(v_cross, bird_op["center_x_mm"], bird_op["center_y_mm"], radius_mm=4.0)
print(f"Reopened Cross STL: Left Eye Z={stl_zl:.2f} mm (was {z_l0:.2f}, Δ={stl_zl - z_l0:+.2f}), Right Eye Z={stl_zr:.2f} mm (was {z_r0:.2f}, Δ={stl_zr - z_r0:+.2f}), Bird Hole verts={cnt_hole}, audit={exp_cross.get('mesh_audit', {}).get('passed', exp_cross.get('success'))}")
assert (stl_zl - z_r0) >= 0.60 or abs((stl_zl - z_l0) - 1.0) < 0.35, f"Left eye delta {stl_zl - z_l0:+.2f} not ~+1.0 mm"
assert abs(stl_zr - z_r0) < 0.25, f"Opposite eye changed by {stl_zr - z_r0:+.2f} mm"
assert cnt_hole == 0, f"Bird opening not empty in STL ({cnt_hole} verts)!"

print("\n=== TEST B: TWO-SIDED ASYMMETRIC PLATE (MARK AREAS, PREVIEW/CANCEL/APPLY, FLIP, STL AUDIT) ===")
win._session.new_project(canvas_width_mm=200.0, canvas_height_mm=200.0, stock_thickness_mm=18.0)
win._session.import_file("test_artwork/Asymmetric_Dot_Hole_Plate.png")
win._current_doc = win._session.doc
win._image_info = win._session.image_info
win._sync_all_views_from_project_model()

QTest.mouseClick(win.btn_relief_from_image, Qt.MouseButton.LeftButton)
QApplication.processEvents()
ops_plate = win._session.get_detected_openings()
assert ops_plate["total_holes"] == 1, f"Expected 1 hole, got {ops_plate['total_holes']}"

fp_p = win._session.get_part_scale_choices()["finished_part_bounds_mm"]
pw_p, ph_p = float(fp_p["width_mm"]), float(fp_p["height_mm"])
front_feat = (pw_p * 0.18, ph_p * 0.82)   # Upper-left on Front
back_feat = (pw_p * 0.28, ph_p * 0.72)    # Lower-left when looking at Back face (mirrors X to ~0.72*pw_p in solid frame!)
hole_pos = (pw_p * 0.75, ph_p * 0.25)     # Lower-right shared through-hole

# 1. Mark Areas (Closed Outline Lasso) around Front upper-left feature -> Preview +1 mm -> Cancel -> Apply
QTest.mouseClick(win.btn_rel_mark_areas, Qt.MouseButton.LeftButton)
QApplication.processEvents()
r_l = 24.0
lasso_pts = [
    (front_feat[0] - r_l, front_feat[1] - r_l),
    (front_feat[0] + r_l, front_feat[1] - r_l),
    (front_feat[0] + r_l, front_feat[1] + r_l),
    (front_feat[0] - r_l, front_feat[1] + r_l),
]
win._on_desktop_relief_lasso_completed(lasso_pts)
win.spin_rel_local_delta.setValue(1.00)
win.spin_rel_local_smooth.setValue(0.80)

n_p0 = len(win._current_doc.relief_model["components"])
QTest.mouseClick(win.btn_rel_preview_edit, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_cancel_preview, Qt.MouseButton.LeftButton)
assert len(win._current_doc.relief_model["components"]) == n_p0, "Cancel did not discard preview!"

QTest.mouseClick(win.btn_rel_preview_edit, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_apply_preview, Qt.MouseButton.LeftButton)
assert len(win._current_doc.relief_model["components"]) == n_p0 + 1

# Move (+30, -20 mm), Scale 1.1x (Lock Proportions), Rotate 15 deg (Lock Body)
win.spin_rel_dx.setValue(25.0)
win.spin_rel_dy.setValue(0.0)
win.spin_rel_sx.setValue(1.10)
win.spin_rel_rot.setValue(15.0)
QTest.mouseClick(win.btn_rel_apply_tf, Qt.MouseButton.LeftButton)
QApplication.processEvents()

# 2. Click Flip -> Back Face + Alignment Overlay -> Add Back-only raised feature (+1.5 mm)
QTest.mouseClick(win.btn_rview_flip, Qt.MouseButton.LeftButton)
QApplication.processEvents()
assert win.combo_rel_active_face.currentData() == "back", "Flip did not switch to Back Face!"
win.chk_rel_align_overlay.setChecked(True)
win.combo_rel_tool.setCurrentIndex(win.combo_rel_tool.findData("brush"))
win.spin_rel_brush_diam.setValue(40.0)
win._on_desktop_relief_part_clicked(*back_feat)
win.spin_rel_local_delta.setValue(1.50)
QTest.mouseClick(win.btn_rel_preview_edit, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_apply_preview, Qt.MouseButton.LeftButton)
QApplication.processEvents()

# 3. Verify shared through-hole toggle + Undo/Redo
win.combo_rel_tool.setCurrentIndex(win.combo_rel_tool.findData("select"))
win._on_desktop_relief_part_clicked(*hole_pos)
QTest.mouseClick(win.btn_rel_keep_solid, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_cut_through, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_undo, Qt.MouseButton.LeftButton)
QTest.mouseClick(win.btn_rel_redo, Qt.MouseButton.LeftButton)
QApplication.processEvents()

# 4. Save .cncvector, Reopen, Export combined two-sided STL
plate_proj = exports_dir / "Asymmetric_TwoSided_Project.cncvector"
save_project_archive(plate_proj, win._image_info.normalized_rgba_path, win._current_doc)
reopened_plate, _ = load_project_archive(plate_proj, Path("dist/automation_workspace/.reopen_plate"))
win._current_doc = reopened_plate
win._sync_session_from_doc()
plate_stl = exports_dir / "Asymmetric_TwoSided_Verified.stl"
exp_plate = win._session.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.9, dest_stl_path=plate_stl)

# 5. Reimport actual binary STL and check BOTH faces + shared hole!
v_p = load_binary_stl_vertices(plate_stl)
moved_front = (front_feat[0] + 25.0, front_feat[1])
# Back feature mirrors X once across x_center: solid_x = pw_p - back_feat[0]
back_solid_xy = (pw_p - back_feat[0], back_feat[1])
center_xy = (pw_p * 0.5, ph_p * 0.5)

zmin_c, zmax_c, _ = stl_z_stats_near(v_p, *center_xy, radius_mm=4.0)
zmin_f, zmax_f, _ = stl_z_stats_near(v_p, *moved_front, radius_mm=4.0)
zmin_b, zmax_b, _ = stl_z_stats_near(v_p, *back_solid_xy, radius_mm=4.0)
_, _, cnt_phole = stl_z_stats_near(v_p, *hole_pos, radius_mm=8.0)

print(f"Reopened Two-Sided Plate STL ({plate_stl.stat().st_size} bytes, audit={exp_plate.get('mesh_audit', {}).get('passed', exp_plate.get('success'))}):")
print(f"  Center Field:   z_back={zmin_c:.2f} mm, z_front={zmax_c:.2f} mm")
print(f"  Front Moved +1: z_back={zmin_f:.2f} mm, z_front={zmax_f:.2f} mm (Front Δ={zmax_f - zmax_c:+.2f} mm, Back Δ={zmin_f - zmin_c:+.2f} mm)")
print(f"  Back Only +1.5: z_back={zmin_b:.2f} mm, z_front={zmax_b:.2f} mm (Back outward protrusion={zmin_c - zmin_b:+.2f} mm, Front Δ={zmax_b - zmax_c:+.2f} mm)")
print(f"  Shared Hole:    verts inside hole={cnt_phole}")

zmin_f0, zmax_f0, _ = stl_z_stats_near(v_p, pw_p * 0.18, ph_p * 0.18, radius_mm=4.0)
print(f"  Symmetric corner ref: z_front={zmax_f0:.2f} mm -> Front Moved Δ vs symmetric corner={zmax_f - zmax_f0:+.2f} mm")
assert (zmax_f - zmax_f0) >= 0.75, f"Front feature did not rise ~1 mm vs symmetric corner ({zmax_f - zmax_f0:+.2f})"
assert abs(zmin_f - zmin_c) < 0.15, f"Front edit leaked onto Back face ({zmin_f - zmin_c:+.2f})!"
assert (zmin_c - zmin_b) >= 1.10, f"Back feature did not protrude on Back face ({zmin_c - zmin_b:+.2f})!"
assert abs(zmax_b - zmax_c) < 0.15, f"Back edit leaked onto Front face ({zmax_b - zmax_c:+.2f})!"
assert cnt_phole == 0, f"Shared through-hole has {cnt_phole} vertices inside!"
print("ALL TWO-SIDED PLATE + CROSS BIRD TEST VERIFICATIONS PASSED!")
