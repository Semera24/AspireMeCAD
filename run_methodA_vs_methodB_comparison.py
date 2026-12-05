import time
from pathlib import Path
import cv2
import numpy as np
from PIL import Image
import onnxruntime as ort
from huggingface_hub import hf_hub_download

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.projects.archive import save_project_archive

ws = Path("dist/automation_workspace")
exp_dir = ws / "exports"
exp_dir.mkdir(parents=True, exist_ok=True)
art_dir = Path("/Users/yonassayfu/.gemini/antigravity/brain/49c92a90-d660-4867-ac24-4ccf38116257")

# 1. Start ONE fresh Mary & Child project (fixed outline & 27 through-holes throughout)
s = ProjectSession(workspace_dir=ws)
s.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
s.import_into_project("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png", mode="fit", margin_mm=10.0)

# 2. Verify repeatability: Generate TWICE on front face -> must remain 1 component, zero duplication/shift!
r1 = s.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=4.0, restore_solid_wood=True)
fb1 = dict(r1["component"]["fit_box_part_mm"])
r2 = s.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=4.0, restore_solid_wood=True)
fb2 = dict(r2["component"]["fit_box_part_mm"])
n_comps = len(s.doc.relief_model["components"])
print(f"Repeatability check: after 2x Generate -> {n_comps} component(s), fit_box_1={fb1}, fit_box_2={fb2}")
assert n_comps == 1, f"Expected 1 component after 2x Generate, got {n_comps}!"
assert fb1 == fb2, "FitBox shifted between repeated Generate calls!"

# 3. Render 50% Photo <-> Relief Alignment Overlay in Front view
ov_bytes = s.render_relief_preview_bytes(view_mode="front", width=900, height=1400, photo_overlay_opacity=0.50)
ov_path = art_dir / "v250_mary_child_photo_relief_alignment_overlay.png"
ov_path.write_bytes(ov_bytes)
print(f"Saved 50% Photo <-> Relief alignment overlay: {ov_path}")

# 4. Save reusable .cncvector project
proj_path = exp_dir / "Mary_Child_Comparison_Project.cncvector"
save_project_archive(proj_path, s.image_info.normalized_rgba_path, s.doc)
print(f"Saved reusable project: {proj_path}")

# 5. Export Method A (Current) STL at 0.55 mm resolution
stl_a = exp_dir / "Mary_Child_MethodA_Current.stl"
s.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.55, dest_stl_path=stl_a)
print(f"Exported Method A STL: {stl_a} ({stl_a.stat().st_size} bytes)")

# 6. Compute Method B (Depth Anything V2 Small ONNX) on exact same foreground silhouette crop!
src_path = Path(s.image_info.source_path) if (s.image_info and s.image_info.source_path and Path(s.image_info.source_path).exists()) else s.image_info.normalized_rgba_path
full_rgba = np.array(Image.open(src_path).convert("RGBA"))
ax0, ay0, ax1, ay1 = s._foreground_bbox_px(full_rgba)
crop_rgb = full_rgba[ay0:ay1, ax0:ax1, :3]
full_rgb = full_rgba[:, :, :3]
img_h, img_w = full_rgb.shape[:2]
ch_px, cw_px = crop_rgb.shape[:2]

t0 = time.time()
onnx_path = hf_hub_download(repo_id="onnx-community/depth-anything-v2-small", filename="onnx/model.onnx")
sess = ort.InferenceSession(onnx_path, providers=["CoreMLExecutionProvider", "CPUExecutionProvider"])
inp_name = sess.get_inputs()[0].name
# Depth Anything V2 preprocessing: resize to 518x518, ImageNet mean/std
inp_img = cv2.resize(crop_rgb, (518, 518), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
inp_tensor = ((inp_img - mean) / std).transpose(2, 0, 1)[None, :, :, :].astype(np.float32)
out_depth = sess.run(None, {inp_name: inp_tensor})[0]
pred = np.squeeze(out_depth).astype(np.float32)
pred_full = cv2.resize(pred, (cw_px, ch_px), interpolation=cv2.INTER_CUBIC)
elapsed = time.time() - t0
print(f"Depth Anything V2 Small inference completed in {elapsed:.2f}s (shape={pred_full.shape})")

# Mask out background pixels and detrend global camera-tilt plane so full 4.0 mm Z budget goes to bas-relief
c_sz = max(4, min(15, img_h // 12, img_w // 12))
bg_rgb = np.median(np.concatenate([
    full_rgb[:c_sz, :c_sz].reshape(-1, 3), full_rgb[:c_sz, -c_sz:].reshape(-1, 3),
    full_rgb[-c_sz:, :c_sz].reshape(-1, 3), full_rgb[-c_sz:, -c_sz:].reshape(-1, 3),
], axis=0).astype(np.float32), axis=0)
fg_mask = np.linalg.norm(crop_rgb.astype(np.float32) - bg_rgb[None, None, :], axis=2) >= 32.0
ys_fg, xs_fg = np.where(fg_mask)
if ys_fg.size > 100:
    # Fit a linear plane z = a*x + b*y + c to foreground depth and subtract global perspective tilt
    step = max(1, ys_fg.size // 20000)
    A = np.column_stack([xs_fg[::step] / max(1.0, float(cw_px)), ys_fg[::step] / max(1.0, float(ch_px)), np.ones_like(xs_fg[::step], dtype=np.float32)])
    b = pred_full[ys_fg[::step], xs_fg[::step]]
    coef, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    yy, xx = np.mgrid[0:ch_px, 0:cw_px].astype(np.float32)
    plane = coef[0] * (xx / max(1.0, float(cw_px))) + coef[1] * (yy / max(1.0, float(ch_px))) + coef[2]
    detrended = pred_full - plane
else:
    detrended = pred_full
fg_vals = detrended[fg_mask] if np.any(fg_mask) else detrended.ravel()
lo, hi = float(np.percentile(fg_vals, 2.0)), float(np.percentile(fg_vals, 99.0))
norm_b = np.clip((detrended - lo) / max(1e-6, hi - lo), 0.0, 1.0)
norm_b = np.where(fg_mask, norm_b, 0.0)
depth_b_u16 = (norm_b * 65535.0).astype(np.uint16)
depth_b_path = ws / ".session_cache" / "relief_assets" / "methodB_depth_anything_v2_small.png"
depth_b_path.parent.mkdir(parents=True, exist_ok=True)
Image.fromarray(depth_b_u16).save(depth_b_path)

# Import Method B through the EXACT same heightmap component slot & relief height (4.0 mm)!
s.upsert_heightmap_relief_component(
    file_path=str(depth_b_path),
    filename=depth_b_path.name,
    component_id="hm_photo_auto_front",
    name="Method B — Depth Anything V2 Small",
    face="front",
    role="raise",
    relief_height_mm=4.0,
    center_x_mm=fb1["center_x_mm"],
    center_y_mm=fb1["center_y_mm"],
    width_mm=fb1["width_mm"],
    height_mm=fb1["height_mm"],
)
stl_b = exp_dir / "Mary_Child_MethodB_DepthAnythingV2.stl"
s.export_cnc_relief_stl(export_mode="two_sided_solid", resolution_mm=0.55, dest_stl_path=stl_b)
print(f"Exported Method B STL: {stl_b} ({stl_b.stat().st_size} bytes)")
