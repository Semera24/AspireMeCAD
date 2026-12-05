import struct
from pathlib import Path
import numpy as np

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.projects.archive import save_project_archive, load_project_archive
from cnc_vector_studio.relief.engine import evaluate_relief_model

def load_stl_verts(p: Path) -> np.ndarray:
    data = p.read_bytes()
    n_tris = struct.unpack_from("<I", data, 80)[0]
    dt = np.dtype([("n", "<f4", (3,)), ("v0", "<f4", (3,)), ("v1", "<f4", (3,)), ("v2", "<f4", (3,)), ("a", "<u2")])
    arr = np.frombuffer(data, dtype=dt, count=n_tris, offset=84)
    return np.concatenate([arr["v0"], arr["v1"], arr["v2"]], axis=0)

def stl_verts_near(verts, x, y, r=3.5):
    d2 = (verts[:, 0] - x) ** 2 + (verts[:, 1] - y) ** 2
    sub = verts[d2 <= r * r]
    if len(sub) == 0:
        return None, None, 0
    return float(np.min(sub[:, 2])), float(np.max(sub[:, 2])), int(len(sub))

ws = Path("dist/automation_workspace")
exp_dir = ws / "exports"
exp_dir.mkdir(parents=True, exist_ok=True)

print("=== 1. WARM AMBER CRUCIFIX (import_into_project -> 1-click Generate -> STL) ===")
s = ProjectSession(workspace_dir=ws)
s.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
s.import_into_project("test_artwork/Ethiopian_Processional_Cross_Warm_Amber.png", mode="fit", margin_mm=10.0)
s.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=3.0, restore_solid_wood=True)
meta = {}
s.render_relief_preview_bytes(view_mode="front", width=800, height=800, out_layout_meta=meta)
rstate = s.get_relief_state()
fp = rstate["scale_choices"]["finished_part_bounds_mm"]
pw, ph = fp["width_mm"], fp["height_mm"]
print(f"Warm Amber ({pw:.1f}x{ph:.1f} mm): Preview holes={meta['summary']['intentional_hole_count']} | Inspector holes={rstate['summary']['intentional_hole_count']}")
assert meta["summary"]["intentional_hole_count"] == rstate["summary"]["intentional_hole_count"]
assert rstate["source_breakdown"]["reference_picture"]["has_reference_image"] is True
assert rstate["source_breakdown"]["grayscale_heightmaps"]["active_heightmap_count"] == 1

# Check 3 required locations:
chest_chk = s.inspect_selection_backing_and_rise({"center_x_mm": pw * 0.50, "center_y_mm": ph * 0.58, "width_mm": 45.0, "height_mm": 55.0}, face="front")
diamond_above_halo = (pw * 0.50, ph * 0.78)  # image y=0.22 -> part y=0.78
left_scroll = (pw * 0.37, ph * 0.45)         # image y=0.55 -> part y=0.45
right_scroll = (pw * 0.63, ph * 0.45)
diam_chk = s.inspect_selection_backing_and_rise({"center_x_mm": diamond_above_halo[0], "center_y_mm": diamond_above_halo[1], "width_mm": 22.0, "height_mm": 26.0}, face="front")
lscr_chk = s.inspect_selection_backing_and_rise({"center_x_mm": left_scroll[0], "center_y_mm": left_scroll[1], "width_mm": 35.0, "height_mm": 35.0}, face="front")
rscr_chk = s.inspect_selection_backing_and_rise({"center_x_mm": right_scroll[0], "center_y_mm": right_scroll[1], "width_mm": 35.0, "height_mm": 35.0}, face="front")
print("  Chest:", chest_chk["message"])
print("  Diamond above halo:", diam_chk["message"])
print("  Left lower scroll:", lscr_chk["message"])
print("  Right lower scroll:", rscr_chk["message"])
assert chest_chk["has_solid_backing"] and chest_chk["rise_above_nearby_mm"] > 0.5, f"Chest check failed: {chest_chk}"
assert not diam_chk["has_solid_backing"], f"Diamond above halo still filled: {diam_chk}"
assert not lscr_chk["has_solid_backing"] and not rscr_chk["has_solid_backing"], "Lower scroll openings filled!"

wa_proj = exp_dir / "Warm_Amber_Cross_Verified.cncvector"
save_project_archive(wa_proj, s.image_info.normalized_rgba_path, s.doc)
wa_stl = exp_dir / "Warm_Amber_Cross_Verified.stl"
exp_wa = s.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.75, dest_stl_path=wa_stl)
v_wa = load_stl_verts(wa_stl)
zmin_ch, zmax_ch, n_ch = stl_verts_near(v_wa, pw * 0.50, ph * 0.58, r=4.0)
_, _, n_diam = stl_verts_near(v_wa, diamond_above_halo[0], diamond_above_halo[1], r=5.0)
_, _, n_lscr = stl_verts_near(v_wa, left_scroll[0], left_scroll[1], r=8.0)
print(f"  Reopened Warm Amber STL ({wa_stl.stat().st_size} bytes): Chest Z=[{zmin_ch:.2f}..{zmax_ch:.2f}] mm ({n_ch} verts), Diamond-above-halo verts={n_diam}, Left-scroll verts={n_lscr}")
assert n_ch > 0 and n_diam == 0 and n_lscr == 0

print("\n=== 2. MARY & CHILD CROSS ===")
s2 = ProjectSession(workspace_dir=ws)
s2.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
s2.import_into_project("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png", mode="fit", margin_mm=10.0)
s2.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=3.0, restore_solid_wood=True)
r2 = s2.get_relief_state()
fp2 = r2["scale_choices"]["finished_part_bounds_mm"]
mary_chk = s2.inspect_selection_backing_and_rise({"center_x_mm": fp2["width_mm"] * 0.48, "center_y_mm": fp2["height_mm"] * 0.67, "width_mm": 60.0, "height_mm": 70.0}, face="front")
print(f"Mary & Child: Open Through-Holes={r2['summary']['intentional_hole_count']} | Mary face check: {mary_chk['message']}")
assert r2["summary"]["intentional_hole_count"] >= 18 and mary_chk["has_solid_backing"] and mary_chk["rise_above_nearby_mm"] > 0.5

print("\n=== 3. UNRELATED ASYMMETRIC DOT PLATE (LOCAL EDIT + SAVE/REOPEN + STL) ===")
s3 = ProjectSession(workspace_dir=ws)
s3.new_project(canvas_width_mm=200.0, canvas_height_mm=200.0, stock_thickness_mm=18.0)
s3.import_into_project("test_artwork/Asymmetric_Dot_Hole_Plate.png", mode="fit", margin_mm=10.0)
s3.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=3.0, restore_solid_wood=True)
r3 = s3.get_relief_state()
fp3 = r3["scale_choices"]["finished_part_bounds_mm"]
pw3, ph3 = fp3["width_mm"], fp3["height_mm"]
dot_sel = {"center_x_mm": pw3 * 0.25, "center_y_mm": ph3 * 0.75, "width_mm": 30.0, "height_mm": 30.0}
s3.apply_relief_local_edit(dot_sel, action="keep_solid_and_raise", amount_mm=1.0, face="front")
p3_proj = exp_dir / "Asymmetric_Plate_v230.cncvector"
save_project_archive(p3_proj, s3.image_info.normalized_rgba_path, s3.doc)
reopen3, _ = load_project_archive(p3_proj, ws / ".reopen_v230_p3")
s3.doc = reopen3
p3_stl = exp_dir / "Asymmetric_Plate_v230.stl"
s3.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.8, dest_stl_path=p3_stl)
v3 = load_stl_verts(p3_stl)
_, z_dot, n_dot = stl_verts_near(v3, pw3 * 0.25, ph3 * 0.75, r=4.0)
_, _, n_phole = stl_verts_near(v3, pw3 * 0.75, ph3 * 0.25, r=6.0)
print(f"Asymmetric Plate: Open Holes={r3['summary']['intentional_hole_count']}, Dot Z={z_dot:.2f} mm ({n_dot} verts), Lower-right hole verts={n_phole}")
assert r3["summary"]["intentional_hole_count"] == 1 and n_dot > 0 and n_phole == 0
print("ALL 3 IMAGE VERIFICATIONS PASSED!")
