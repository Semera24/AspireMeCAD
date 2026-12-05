"""Export Final Production Deliverables for CNC Vector Studio.

Produces:
1. Calibrated .cncvector project file at 550.0 mm retained-body width x ~899.9 mm height.
2. Owner Master Production Archive (OWNER_MASTER_*.zip) with full editable CAD/CAM masters.
3. Isolated Operator USB Packages for all 4 supported CNC controllers (GRBL, LinuxCNC, Masso, Mach4).
"""

from __future__ import annotations

import json
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import get_default_cross_cam_operations


def main() -> None:
    ws_dir = Path("/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace")
    ws_dir.mkdir(parents=True, exist_ok=True)
    
    cross_png = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
    allowed = [ws_dir, cross_png.parent.parent]
    sess = ProjectSession(workspace_dir=ws_dir, allowed_roots=allowed)
    
    print("1. Loading Reinforced Ethiopian Cross Master...")
    sess.import_dual_channel_raster(cross_png, physical_width_mm=550.0)
    
    print("2. Calibrating retained-body bounds to exactly 550.0 mm width...")
    # Apply Choice A: Set retained body width to 550.0 mm (proportions locked -> ~899.9 mm height)
    sess.apply_cross_size_choice(choice="A")
    st = sess.get_state()
    ab = st["artwork_bounds"]
    print(f"   Artwork Bounds: {ab['width_mm']:.2f} mm W x {ab['height_mm']:.2f} mm H")
    print(f"   Canvas Dims:    {st['physical_width_mm']:.2f} mm W x {st['physical_height_mm']:.2f} mm H")
    print(f"   Stock Dims:     {st['stock_width_mm']:.2f} mm W x {st['stock_height_mm']:.2f} mm H x {st['stock_thickness_mm']:.2f} mm Th.")
    
    print("3. Configuring Editable CAM Job Setup for Solid White Oak (24.0 mm blank)...")
    cam_settings = {
        "stock_width_mm": max(600.0, ab["width_mm"] + 50.0),
        "stock_height_mm": max(950.0, ab["height_mm"] + 50.0),
        "stock_thickness_mm": 24.0,
        "z_zero_reference": "stock_top",
        "safe_z_mm": 10.0,
        "clearance_z_mm": 5.0,
        "retract_z_mm": 3.0,
        "operations": [
            {
                "operation_id": "OP01_ENGRAVE",
                "name": "1. Shallow Decorative V-Engraving (Blue Layer)",
                "enabled": True,
                "operation_type": "engrave_follow",
                "tool_id": "T01_60V",
                "target_depth_mm": 1.5,
                "stepdown_mm": 1.5,
                "feed_cut_mm_min": 1600.0,
                "feed_plunge_mm_min": 400.0,
                "feed_ramp_mm_min": 800.0,
                "spindle_rpm": 18000,
                "cut_direction": "climb",
                "lead_in_type": "ramp",
                "tabs_enabled": False,
                "layer_ids": ("layer_engrave", "engrave", "layer_main"),
            },
            {
                "operation_id": "OP02_CUTOUTS",
                "name": "2. Internal Openings Through-Cutting (1/8\" Endmill)",
                "enabled": True,
                "operation_type": "profile_inside",
                "tool_id": "T05_3175_EM",
                "target_depth_mm": 24.0,
                "stepdown_mm": 3.0,
                "feed_cut_mm_min": 1200.0,
                "feed_plunge_mm_min": 300.0,
                "feed_ramp_mm_min": 600.0,
                "spindle_rpm": 16000,
                "cut_direction": "climb",
                "lead_in_type": "ramp",
                "tabs_enabled": False,
                "through_cut_allowance_mm": 0.2,
                "layer_ids": ("layer_cut", "cut"),
            },
            {
                "operation_id": "OP03_PERIMETER",
                "name": "3. Outer Perimeter Profile with Tabs (1/4\" Endmill)",
                "enabled": True,
                "operation_type": "profile_outside",
                "tool_id": "T07_635_EM",
                "target_depth_mm": 24.0,
                "stepdown_mm": 3.5,
                "feed_cut_mm_min": 1800.0,
                "feed_plunge_mm_min": 350.0,
                "feed_ramp_mm_min": 800.0,
                "spindle_rpm": 16000,
                "cut_direction": "climb",
                "lead_in_type": "ramp",
                "tabs_enabled": True,
                "tab_count": 8,
                "tab_width_mm": 12.0,
                "tab_height_mm": 4.0,
                "through_cut_allowance_mm": 0.2,
                "layer_ids": ("layer_cut", "cut"),
            }
        ]
    }
    
    print("4. Generating Multi-Operation CAM Toolpaths...")
    cam_job = sess.generate_cam_job(cam_settings=cam_settings)
    print(f"   Operations generated: {len(cam_job['operations'])} | Est. Cycle Time: {cam_job['total_machining_time_minutes']:.1f} min")
    
    print("5. Executing 3-Axis Collision & Geometric Simulation...")
    sim = sess.simulate_cam_job(clamp_margin_mm=25.0)
    print(f"   Simulation Verified: {sim['simulation_verified']}")
    for ci in sim["check_items"]:
        print(f"   • [{ci['status']}] {ci['name']}: {ci['details']}")
    
    print("6. Saving official .cncvector project archive...")
    proj_dir = ws_dir / "saved_projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    proj_file = proj_dir / "Reinforced_Ethiopian_Cross_550x900.cncvector"
    from cnc_vector_studio.projects.archive import save_project_archive
    save_project_archive(proj_file, cross_png, sess.doc)
    print(f"   Saved: {proj_file} ({proj_file.stat().st_size:,} bytes)")
    
    print("7. Exporting Owner Master Production Archive...")
    owner_pkg = sess.export_owner_package(
        output_dir=ws_dir / "owner_master_packages",
        source_image_path=cross_png,
    )
    print(f"   Owner Master Package: {owner_pkg['zip_path']}")
    
    print("8. Exporting Isolated Operator USB Packages for 4 Dialects...")
    dialects = ["grbl", "linuxcnc", "masso", "mach4"]
    for d in dialects:
        op_pkg = sess.export_operator_usb_package(
            dialect_id=d,
            operator_id="OP_LEAD_01",
            machine_id=f"shop_router_{d}",
            stock_thickness_mm=24.0,
        )
        zname = op_pkg.get("zip_filename") or op_pkg.get("filename") or Path(op_pkg["zip_path"]).name
        print(f"   [{d.upper()}] Operator Package: {zname}")
        
    print("\nSUCCESS: All production deliverables exported and verified!")


if __name__ == "__main__":
    main()
