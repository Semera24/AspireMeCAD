import sys
from pathlib import Path
import numpy as np

from cnc_vector_studio.automation.project_session import ProjectSession

session = ProjectSession(workspace_dir=Path("dist/automation_workspace"))
session.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)

# Import and trace image
imp = session.import_file("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png")
print(f"Imported: {imp.get('paths')} paths, {imp.get('contours')} contours")

# Create 3D relief with 1:1 mapping across artwork
res = session.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=2.5)
print("3D Relief synthesis success:", res.get("success"))
comp = res.get("component")
fb = comp.get("fit_box_part_mm") or {}
print(f"Component Placement: width={fb.get('width_mm')} mm, height={fb.get('height_mm')} mm, center_x={fb.get('center_x_mm')} mm, center_y={fb.get('center_y_mm')} mm")

# Verify that width is NOT 42% (231 mm), but full ~550 mm
assert fb.get("width_mm") > 400.0, f"Expected full-width 1:1 mapping, got {fb.get('width_mm')} mm!"
print("✓ Verified 1:1 full-width placement (no miniature duplicate scaling)!")

# Export STL
out_stl = Path("dist/automation_workspace/exports/Carved_Ethiopian_Cross_1to1_Verified.stl")
out_stl.parent.mkdir(parents=True, exist_ok=True)
exp = session.export_cnc_relief_stl(export_mode="two_sided_solid", dest_stl_path=out_stl)
print(f"STL exported: {exp['stl_path']} ({Path(exp['stl_path']).stat().st_size} bytes)")
