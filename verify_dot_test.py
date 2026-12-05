import sys
from pathlib import Path
import numpy as np

from cnc_vector_studio.automation.project_session import ProjectSession

session = ProjectSession(workspace_dir=Path("dist/automation_workspace"))
session.new_project(canvas_width_mm=200.0, canvas_height_mm=200.0, stock_thickness_mm=18.0)

imp = session.import_file("test_artwork/Asymmetric_Dot_Hole_Plate.png")
print("Import result:", imp.get("paths"), "paths,", imp.get("contours"), "contours")

# Create 3D relief from full image (no crop box)
res = session.create_3d_relief_from_image(face="front", role="raise", relief_height_mm=4.0)
print("Relief result success:", res.get("success"))
comp = res.get("component")
fb = comp.get("fit_box_part_mm") or {}
print("Component placement:", {
    "name": comp.get("name"),
    "width_mm": fb.get("width_mm"),
    "height_mm": fb.get("height_mm"),
    "center_x_mm": fb.get("center_x_mm"),
    "center_y_mm": fb.get("center_y_mm"),
    "relief_h": comp.get("relief_height_mm"),
})

# Export STL
exp = session.export_cnc_relief_stl(export_mode="two_sided_solid")
stl_p = Path(exp["stl_path"])
print(f"STL Export: {stl_p} ({stl_p.stat().st_size} bytes)")
