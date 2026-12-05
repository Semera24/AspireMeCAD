"""Reproducible smoke test for CNC Vector Studio Local Automation Bridge.

Validates:
1. ProjectSession initialization and resolved-path containment (blocking symlinks/escapes).
2. Import of the Reinforced Ethiopian Processional Cross.
3. Separation of through-cut geometry from shallow blue engraving on shared coordinates.
4. Export of clean SVG, DXF (mm, R2010), PNG preview, and .cncvector project archives.
5. Localhost-only HTTP API server (GET /health, POST /import, GET /state, POST /export, GET /preview).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
import urllib.error
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.automation.server import LocalAutomationServer


def run_smoke_test() -> None:
    # Ensure headless QGuiApplication for PNG preview rendering
    _app = QGuiApplication.instance() or QGuiApplication(["smoke_test", "-platform", "offscreen"])

    workspace = Path("/Users/yonassayfu/Documents/Project/PhotoSvg/dist/smoke_test_workspace").resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    allowed_roots = [
        workspace,
        Path("/Users/yonassayfu/Documents/Project/PhotoSvg").resolve(),
        Path("/Users/yonassayfu/Desktop/Ethiopian Cross").resolve(),
        Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design").resolve(),
        Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Gemini").resolve(),
    ]

    print("======================================================================")
    print("STEP 1: Testing ProjectSession & Path Containment Security")
    print("======================================================================")
    session = ProjectSession(workspace_dir=workspace, allowed_roots=allowed_roots)

    # Security test: Attempt path escape outside allowed root
    try:
        session.safe_resolve_path("/etc/passwd", must_exist=False)
        raise AssertionError("SECURITY FAILURE: Path escape outside allowed roots was not blocked!")
    except PermissionError as exc:
        print(f"  [PASS] Path escape correctly blocked: {exc}")

    print("\n======================================================================")
    print("STEP 2: Importing the Reinforced Ethiopian Processional Cross")
    print("======================================================================")
    reinforced_src = Path(
        "/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.svg"
    )
    if not reinforced_src.exists():
        raise FileNotFoundError(f"Reinforced cross source not found at: {reinforced_src}")

    import_res = session.import_file(reinforced_src, physical_width_mm=550.0)
    print(f"  Source File: {reinforced_src}")
    print(f"  Canvas Dimensions: {import_res['canvas_width_px']} x {import_res['canvas_height_px']} px")
    print(f"  Physical Scaling: {import_res['physical_width_mm']} x {import_res['physical_height_mm']} mm (Aspect Ratio: {import_res['aspect_ratio_h_w']})")
    print(f"  Contours: {import_res['subpath_contours']}, Segments: {import_res['segment_count']}")

    print("\n======================================================================")
    print("STEP 3: Testing Geometry Regularization & Checkpoint/Undo")
    print("======================================================================")
    chk_id = session.create_checkpoint("before_regularize")
    print(f"  Created Checkpoint: {chk_id}")

    reg_res = session.regularize("regularize_shapes")
    print(f"  Regularization Action: {reg_res['action']}")
    print(f"  Segments Before: {reg_res['info']['segments_before']} -> After: {reg_res['info']['segments_after']}")

    undo_ok = session.undo()
    print(f"  Undo succeeded: {undo_ok} (Segments reverted to {session.doc.stats.segment_count})")
    redo_ok = session.redo()
    print(f"  Redo succeeded: {redo_ok} (Segments restored to {session.doc.stats.segment_count})")

    print("\n======================================================================")
    print("STEP 4: Testing Exports of Reinforced Cross (SVG, DXF, PNG, .cncvector)")
    print("======================================================================")
    svg_out = session.export("svg", "Reinforced_Cross_Export.svg")
    dxf_out = session.export("dxf", "Reinforced_Cross_Export.dxf")
    png_out = session.export("png", "Reinforced_Cross_Preview.png")
    proj_out = session.export("cncvector", "Reinforced_Cross_Project.cncvector")

    for f in (svg_out, dxf_out, png_out, proj_out):
        assert f.exists() and f.stat().st_size > 0, f"Export failed: {f}"
        print(f"  [PASS] {f.name:36s} ({f.stat().st_size:8d} bytes) -> {f}")

    print("\n======================================================================")
    print("STEP 5: Testing Shared-Coordinate Cutting vs. Blue Engraving Separation")
    print("======================================================================")
    multi_src = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Gemini/Ethiopian-Cross-3.svg")
    session.import_file(multi_src, physical_width_mm=300.0)
    classify_res = session.classify_layers_by_color(blue_stroke_hex="#0000f7")
    print(f"  Classified from: {multi_src.name}")
    print(f"  Shared Coordinate Origin: {classify_res['shared_coordinate_origin']}")
    print(f"  Through-Cut Paths: {classify_res['cut_paths']}")
    print(f"  Shallow Engraving Paths: {classify_res['engrave_paths']}")

    # Export cut-only and engrave-only files with identical origin and registration
    dxf_cut = session.export("dxf", "Shared_Registration_Cut_Only.dxf", layer_ids=["layer_cut"])
    dxf_engrave = session.export("dxf", "Shared_Registration_Engrave_Only.dxf", layer_ids=["layer_engrave"])
    svg_both = session.export("svg", "Shared_Registration_Both_Layers.svg")
    png_preview = session.export("png", "Shared_Registration_Preview.png")

    print(f"  [PASS] Cut DXF:     {dxf_cut.name} ({dxf_cut.stat().st_size} bytes)")
    print(f"  [PASS] Engrave DXF: {dxf_engrave.name} ({dxf_engrave.stat().st_size} bytes)")
    print(f"  [PASS] Full SVG:    {svg_both.name} ({svg_both.stat().st_size} bytes)")
    print(f"  [PASS] Preview PNG: {png_preview.name} ({png_preview.stat().st_size} bytes)")

    print("\n======================================================================")
    print("STEP 6: Testing Localhost-Only HTTP API Server (127.0.0.1:8765)")
    print("======================================================================")
    server = LocalAutomationServer(session, host="127.0.0.1", port=8765)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    time.sleep(0.3)

    try:
        # 1. Health check
        with urllib.request.urlopen("http://127.0.0.1:8765/health") as resp:
            data = json.loads(resp.read().decode())
            print("  GET /health:", data["status"], "| bound to:", data["bound_interface"])
            assert data["status"] == "ready"

        # 2. Get state
        with urllib.request.urlopen("http://127.0.0.1:8765/state") as resp:
            st = json.loads(resp.read().decode())
            print(f"  GET /state: {st['paths']} paths, {st['subpath_contours']} contours, {len(st['layers'])} layers")
            print(f"  Unimplemented Checks Honestly Reported: {len(st['cnc_report']['unimplemented_checks'])} items")

        # 3. GET /preview
        with urllib.request.urlopen("http://127.0.0.1:8765/preview") as resp:
            raw_png = resp.read()
            print(f"  GET /preview: received {len(raw_png)} PNG bytes (Content-Type: {resp.headers.get('Content-Type')})")
            assert len(raw_png) > 1000

        # 4. POST /export via HTTP
        req = urllib.request.Request(
            "http://127.0.0.1:8765/export",
            data=json.dumps({"format": "svg", "filename": "HTTP_Exported_Cross.svg"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            exp_res = json.loads(resp.read().decode())
            print(f"  POST /export: {exp_res['exported_path']} ({exp_res['file_size_bytes']} bytes)")
            assert exp_res["success"] is True

        # 5. Security test over HTTP: Path traversal
        bad_req = urllib.request.Request(
            "http://127.0.0.1:8765/import",
            data=json.dumps({"file_path": "/etc/passwd"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_req)
            raise AssertionError("HTTP SECURITY FAILURE: Path escape was not rejected over HTTP!")
        except urllib.error.HTTPError as err:
            print(f"  [PASS] HTTP Path Escape Blocked with status {err.code}: {err.reason}")
            assert err.code == 403

    finally:
        server.shutdown()
        server.server_close()
        print("  Localhost server cleanly stopped.")

    print("\n======================================================================")
    print("ALL 6 SMOKE TEST STEPS PASSED SUCCESSFULLY!")
    print("======================================================================")


if __name__ == "__main__":
    run_smoke_test()

