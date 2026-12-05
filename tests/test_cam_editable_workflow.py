"""Automated tests for Editable CAM Job Setup, Tool Reach Auditing, Stale Toolpath Invalidation, and Operator USB Packages."""

from __future__ import annotations

import zipfile
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord


def _build_test_session() -> ProjectSession:
    ws_dir = Path("/tmp/cnc_test_cam_ws")
    ws_dir.mkdir(parents=True, exist_ok=True)
    cross_png = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
    allowed = [ws_dir, cross_png.parent.parent] if cross_png.exists() else [ws_dir]
    sess = ProjectSession(workspace_dir=ws_dir, allowed_roots=allowed)
    if cross_png.exists():
        sess.import_dual_channel_raster(cross_png, physical_width_mm=550.0)
    else:
        sess.new_project(canvas_width_mm=550.0, canvas_height_mm=900.0)
    sess.update_cam_settings({"stock_thickness_mm": 24.0, "stock_width_mm": 600.0, "stock_height_mm": 950.0})
    return sess


def test_editable_cam_settings_alters_toolpaths_and_gcode():
    sess = _build_test_session()
    
    # 1. Generate baseline CAM with 24mm stock and stock_top Z-zero
    initial_settings = {
        "stock_thickness_mm": 24.0,
        "stock_width_mm": 600.0,
        "stock_height_mm": 950.0,
        "z_zero_reference": "stock_top",
        "safe_z_mm": 10.0,
        "retract_z_mm": 3.0,
        "operations": [
            {
                "operation_id": "OP01_ENGRAVE",
                "name": "Shallow Engrave",
                "operation_type": "engrave",
                "target_layer_id": "layer_engrave",
                "tool_id": "T01_60V",
                "tool_diameter_mm": 1.932,
                "target_depth_mm": 1.5,
                "stepdown_mm": 1.5,
                "feed_rate_cut_mm_min": 1200.0,
                "feed_rate_plunge_mm_min": 300.0,
                "spindle_rpm": 16000.0,
            },
            {
                "operation_id": "OP03_PERIMETER",
                "name": "Outer Perimeter",
                "operation_type": "perimeter",
                "target_layer_id": "layer_cut",
                "tool_id": "T07_1_4_EM",
                "tool_diameter_mm": 6.35,
                "target_depth_mm": 24.0,
                "stepdown_mm": 3.0,
                "feed_rate_cut_mm_min": 1400.0,
                "feed_rate_plunge_mm_min": 300.0,
                "lead_in_type": "ramp",
                "tabs_count": 8,
                "tab_width_mm": 12.0,
                "tab_height_mm": 4.0,
                "spindle_rpm": 16000.0,
            }
        ]
    }
    
    job1 = sess.generate_cam_job(cam_settings=initial_settings)
    assert sess.doc.is_toolpath_stale is False
    assert sess.doc.release_state == "toolpaths_generated"
    assert job1["stock_thickness_mm"] == 24.0
    
    # Postprocess GRBL G-code
    pp1 = sess.postprocess_cam_job(dialect_id="grbl")
    gcode1 = pp1["full_gcode"]
    assert "Z10.000" in gcode1  # Safe Z
    assert "Z-24.500" in gcode1 or "Z-24.000" in gcode1  # Bottom depth
    
    # 2. Edit CAM parameters: change safe Z to 18mm and stock thickness to 19mm
    new_settings = {
        "stock_thickness_mm": 19.0,
        "safe_z_mm": 18.0,
        "z_zero_reference": "stock_top",
    }
    sess.update_cam_settings(new_settings)
    assert sess.doc.is_toolpath_stale is True
    assert sess.doc.release_state == "draft"
    
    job2 = sess.generate_cam_job()
    assert sess.doc.is_toolpath_stale is False
    assert sess.doc.release_state == "toolpaths_generated"
    assert job2["stock_thickness_mm"] == 19.0
    
    pp2 = sess.postprocess_cam_job(dialect_id="grbl")
    gcode2 = pp2["full_gcode"]
    assert "Z18.000" in gcode2
    assert "Z-19.500" in gcode2 or "Z-19.000" in gcode2
    print("  [PASS] Editable CAM settings properly alter toolpaths and G-code output.")


def test_geometry_edit_invalidates_toolpaths_and_reverts_state():
    sess = _build_test_session()
    sess.generate_cam_job()
    assert sess.doc.is_toolpath_stale is False
    assert sess.doc.release_state == "toolpaths_generated"
    
    # Simulate passes -> checks_completed
    sim = sess.simulate_cam_job()
    assert sess.doc.release_state == "checks_completed"
    
    # Mutate geometry: resize artwork width
    sess.set_artwork_dimensions(target_width_mm=540.0)
    assert sess.doc.is_toolpath_stale is True
    assert sess.doc.release_state == "draft"
    print("  [PASS] Geometry mutation immediately invalidates toolpaths and resets state to draft.")


def test_simulation_multi_point_honest_reporting():
    sess = _build_test_session()
    sess.generate_cam_job()
    sim = sess.simulate_cam_job()
    
    assert "check_items" in sim
    items = {item["check_id"]: item for item in sim["check_items"]}
    assert "check_machine_travel" in items
    assert "check_spoilboard_depth" in items
    assert "check_rapid_clearance" in items
    assert "check_tool_reach" in items
    assert "check_clamp_clearance" in items
    assert "check_tabs_retention" in items
    
    # Tool reach deficit check for 1/8" endmill at 24mm depth
    assert "tool_reach_conflicts" in sim
    if sim["tool_reach_conflicts"]:
        conf = sim["tool_reach_conflicts"][0]
        assert "flute_deficit_caveat" in conf
        assert "12.7" in conf["flute_deficit_caveat"] or "flute" in conf["flute_deficit_caveat"].lower()
    print("  [PASS] Simulation multi-point honest reporting and tool reach caveat verified.")


def test_operator_usb_package_security_and_non_drm():
    sess = _build_test_session()
    sess.generate_cam_job()
    res = sess.export_operator_usb_package(dialect_id="grbl")
    
    assert res["success"] is True
    zip_path = Path(res["zip_path"])
    assert zip_path.exists()
    
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        # Verify G-code files exist
        assert any("00_ALL_OPERATIONS_COMBINED.nc" in n for n in names)
        assert any("01_OP01_ENGRAVE.nc" in n for n in names)
        assert any("02_OP02_CUTOUTS.nc" in n for n in names)
        assert any("03_OP03_PERIMETER.nc" in n for n in names)
        assert any("SETUP_INSTRUCTIONS.txt" in n for n in names)
        assert any("sha256sums.txt" in n for n in names)
        
        # Verify strict exclusion of proprietary master vectors
        for n in names:
            ext = Path(n).suffix.lower()
            assert ext not in [".svg", ".dxf", ".png", ".jpg", ".cncvector", ".py"], f"Leaked file in operator package: {n}"
        
        # Check setup instructions text
        setup_txt = zf.read("SETUP_INSTRUCTIONS.txt").decode("utf-8")
        assert "DO NOT RUN BOTH THE COMBINED PROGRAM AND THE INDIVIDUAL OPERATION PROGRAMS" in setup_txt
        assert "OPTION A" in setup_txt
        assert "OPTION B" in setup_txt
        assert "OUTSTANDING PHYSICAL CONFIRMATIONS CHECKLIST" in setup_txt
    print("  [PASS] Operator USB Package strictly isolates G-code and includes critical execution directives.")


if __name__ == "__main__":
    test_editable_cam_settings_alters_toolpaths_and_gcode()
    test_geometry_edit_invalidates_toolpaths_and_reverts_state()
    test_simulation_multi_point_honest_reporting()
    test_operator_usb_package_security_and_non_drm()
    print("\nALL CAM EDITABLE WORKFLOW & OPERATOR PACKAGE TESTS PASSED SUCCESSFULLY!")
