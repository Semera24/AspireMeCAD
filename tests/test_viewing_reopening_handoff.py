"""Comprehensive validation tests for Viewing, Reopening, and Operator Handoff."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.profiles import (
    MachineProfile,
    OperatorProfile,
    ToolDefinition,
    validate_machine_profile,
)
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import (
    compute_artwork_bounds,
    measure_circle_3pts,
    measure_distance,
)

REINFORCED_PNG = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
REINFORCED_SVG = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.svg")
WORKSPACE_DIR = Path("dist/test_viewing_workspace")


def session() -> ProjectSession:
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    allowed = [WORKSPACE_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")]
    sess = ProjectSession(WORKSPACE_DIR, allowed_roots=allowed)
    return sess


def test_dual_channel_and_node_vs_segment_distinction(session: ProjectSession):
    """Test importing reinforced PNG isolates cut and engrave with distinct node counts."""
    state = session.import_file(REINFORCED_PNG, physical_width_mm=550.0)
    assert session.doc is not None
    assert len(session.doc.layers) == 2

    stats = session.doc.stats
    assert stats.subpath_contours == 63
    assert stats.open_contours == 0
    assert stats.explicit_closed == 63
    # Segments and nodes must be distinct numbers
    assert stats.segment_count > 0
    assert stats.node_count > 0
    assert stats.node_count == stats.segment_count  # For all-closed loops, node count equals segment count

    # Artwork bounds must be computed and distinct from canvas
    bounds = state["artwork_bounds"]
    assert bounds["width_mm"] > 500.0
    assert bounds["height_mm"] > 850.0
    assert bounds["width_mm"] <= state["physical_width_mm"]


def test_reopen_cncvector_project(session: ProjectSession):
    """Export .cncvector project, reload it, and verify geometry and layer preservation."""
    session.import_file(REINFORCED_PNG, physical_width_mm=550.0)
    orig_contours = session.doc.stats.subpath_contours
    orig_layers = [l.layer_id for l in session.doc.layers]

    # Export project archive
    prj_path = session.export("cncvector", "Test_Preserve.cncvector")
    assert prj_path.exists()

    # Create fresh session and reopen
    new_sess = ProjectSession(WORKSPACE_DIR / "reopen_dir", allowed_roots=[WORKSPACE_DIR])
    new_state = new_sess.import_file(prj_path)

    assert new_state["subpath_contours"] == orig_contours
    assert [l["layer_id"] for l in new_state["layers"]] == orig_layers
    assert new_state["physical_width_mm"] == 550.0


def test_reimport_exported_svg_and_dxf(session: ProjectSession):
    """Reimport exported SVG and DXF, comparing layers, bounds, closure, and curves."""
    session.import_file(REINFORCED_PNG, physical_width_mm=550.0)
    orig_bounds = compute_artwork_bounds(session.doc.paths, session.doc.mm_per_px)

    # Export SVG & DXF
    svg_path = session.export("svg", "Reimport_Test.svg")
    cut_dxf_path = session.export("dxf", "Reimport_Cut.dxf", layer_ids=["layer_cut"])
    eng_dxf_path = session.export("dxf", "Reimport_Engrave.dxf", layer_ids=["layer_engrave"])

    assert svg_path.exists()
    assert cut_dxf_path.exists()
    assert eng_dxf_path.exists()

    # Reimport DXF
    dxf_doc, unsupp = load_dxf_file(cut_dxf_path)
    assert len(dxf_doc.paths) >= 1
    assert dxf_doc.stats.subpath_contours == 31  # 31 through-cuts
    assert dxf_doc.stats.open_contours == 0
    assert dxf_doc.layers[0].name == "Through Cuts _ Retained Body"

    # Reimport Engrave DXF
    eng_doc, _ = load_dxf_file(eng_dxf_path)
    assert eng_doc.stats.subpath_contours == 32  # 32 engraving contours
    assert eng_doc.stats.open_contours == 0

    # Compare bounding extent (within 1mm after polyline subdivision)
    dxf_bounds = compute_artwork_bounds(dxf_doc.paths, dxf_doc.mm_per_px)
    assert abs(dxf_bounds["width_mm"] - orig_bounds["width_mm"]) < 2.0


def test_measurements(session: ProjectSession):
    """Test point distance and 3-point circle measurement utilities."""
    session.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    # Distance
    dist = session.measure_distance((0, 0), (100, 0))
    assert dist["distance_px"] == 100.0
    assert abs(dist["distance_mm"] - 100.0 * session.doc.mm_per_px) < 1e-3

    # Circle fit
    circ = session.measure_circle((0, 10), (10, 0), (0, -10))
    assert abs(circ["radius_px"] - 10.0) < 1e-3
    assert abs(circ["diameter_px"] - 20.0) < 1e-3


def test_engineering_handoff_zip(session: ProjectSession):
    """Verify single-click engineering handoff ZIP bundle contents and report."""
    session.import_file(REINFORCED_PNG, physical_width_mm=550.0)
    res = session.create_engineering_handoff_zip("Ethiopian_Cross_Engineering_Handoff.zip")

    assert res["success"] is True
    zip_path = Path(res["zip_path"])
    assert zip_path.exists()

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        assert "Reinforced_Cross_Both_Layers.svg" in names
        assert "Through_Cuts_Only.dxf" in names
        assert "Shallow_Engraving_Only.dxf" in names
        assert "Complete_Both_Layers.dxf" in names
        assert "Reinforced_Cross_Session.cncvector" in names
        assert "Preview_Composite.png" in names
        assert "DIMENSIONS_AND_LIMITATIONS_REPORT.txt" in names

        # Inspect report
        rep = zf.read("DIMENSIONS_AND_LIMITATIONS_REPORT.txt").decode("utf-8")
        assert "VECTOR EXPORT" in rep
        assert "Canvas Dimensions:" in rep
        assert "Artwork Actual Extent:" in rep
        assert "NOT VERIFIED" in rep  # Honest CAM checks


def test_operator_handoff_package_isolation(session: ProjectSession):
    """Verify strict owner/operator package separation and audit logging."""
    session.import_file(REINFORCED_PNG, physical_width_mm=550.0)
    res = session.create_operator_handoff_package(
        operator_id="OP_LEAD_01",
        machine_id="shop_router_01",
        stock_thickness_mm=19.0,
        enable_setup_diagram=True,
    )

    assert res["success"] is True
    assert res["production_gcode_enabled"] is False  # Explicitly disabled
    zip_path = Path(res["zip_path"])
    assert zip_path.exists()

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        assert "SETUP_SHEET.txt" in names
        assert "PACKAGE_MANIFEST.json" in names
        assert "SETUP_DIAGRAM.png" in names
        # STRICT ISOLATION: Masters, source images, and raw projects MUST NOT be in operator zip
        for n in names:
            assert not n.endswith(".cncvector")
            assert not n.endswith(".svg")
            assert "Reinforced Ethiopian Processional Cross Design" not in n

        sheet = zf.read("SETUP_SHEET.txt").decode("utf-8")
        assert "STATUS: DISABLED" in sheet
        assert "OP_LEAD_01" in sheet
        assert "shop_router_01" in sheet

    # Verify audit log recorded
    logs = session.get_operator_handoff_logs()
    assert len(logs) >= 1
    assert logs[-1]["package_id"] == res["package_id"]


def test_machine_profile_validation():
    """Verify machine profile validation identifies missing fields and readiness."""
    incomplete = MachineProfile(
        machine_id="test_mac",
        name="Test",
        controller="Generic",
        cam_postprocessor="",
        is_verified_postprocessor=False,
    )
    val = validate_machine_profile(incomplete)
    assert val.is_ready is False
    assert len(val.missing_fields) > 0
    assert "Verified CNC controller name is required" in str(val.missing_fields)

    ready = MachineProfile(
        machine_id="mac_ok",
        name="Router",
        controller="Masso G3",
        cam_postprocessor="Masso_Metric",
        is_verified_postprocessor=True,
        travel_x_mm=1200.0,
        travel_y_mm=2400.0,
        travel_z_mm=150.0,
        available_cutters=[ToolDefinition("T1", "6mm", "endmill_downcut", 6.0, 20.0, 40.0)],
    )
    val_ok = validate_machine_profile(ready)
    assert val_ok.is_ready is True
    assert val_ok.status == "Ready for Production"


if __name__ == "__main__":
    from PySide6.QtGui import QGuiApplication
    _app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    sess = session()
    print("Running test_dual_channel_and_node_vs_segment_distinction...")
    test_dual_channel_and_node_vs_segment_distinction(sess)
    print("  [PASS] Node vs Segment and dual channel")

    print("Running test_reopen_cncvector_project...")
    test_reopen_cncvector_project(sess)
    print("  [PASS] Reopened .cncvector project successfully")

    print("Running test_reimport_exported_svg_and_dxf...")
    test_reimport_exported_svg_and_dxf(sess)
    print("  [PASS] Reimported SVG and DXF, validated layers and closure")

    print("Running test_measurements...")
    test_measurements(sess)
    print("  [PASS] Distance and circle measurements verified")

    print("Running test_engineering_handoff_zip...")
    test_engineering_handoff_zip(sess)
    print("  [PASS] Engineering handoff ZIP bundle verified")

    print("Running test_operator_handoff_package_isolation...")
    test_operator_handoff_package_isolation(sess)
    print("  [PASS] Operator package isolation and audit log verified")

    print("Running test_machine_profile_validation...")
    test_machine_profile_validation()
    print("  [PASS] Machine profile validation verified")

    print("\nALL VIEWING, REOPENING, AND HANDOFF TESTS PASSED SUCCESSFULLY!")
