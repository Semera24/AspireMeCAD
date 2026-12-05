"""CLI entrypoint to launch the localhost-only automation bridge server."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication
from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.automation.server import LocalAutomationServer


def main() -> int:
    parser = argparse.ArgumentParser(description="CNC Vector Studio Localhost Automation Server")
    parser.add_argument("--port", type=int, default=8765, help="Port to bind (default: 8765, 127.0.0.1 only)")
    parser.add_argument(
        "--workspace",
        type=str,
        default="/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace",
        help="Workspace directory for project containment",
    )
    parser.add_argument(
        "--preload",
        type=str,
        default="/Users/yonassayfu/Documents/Project/PhotoSvg/dist/Working_Cross_550mm_Layers_Verified.cncvector",
        help="Optional file path to pre-load on startup",
    )
    args = parser.parse_args()

    # Headless QApplication support for 2D & 3D preview rendering
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication(["cnc_automation"])

    ws_path = Path(args.workspace).resolve()
    ws_path.mkdir(parents=True, exist_ok=True)

    allowed_roots = [
        ws_path,
        Path("/Users/yonassayfu/Documents/Project/PhotoSvg").resolve(),
        Path("/Users/yonassayfu/Desktop/Ethiopian Cross").resolve(),
        Path("/Users/yonassayfu/Downloads").resolve(),
    ]

    session = ProjectSession(workspace_dir=ws_path, allowed_roots=allowed_roots)

    # Pre-load verified .cncvector or fallback source if available
    preload_path = Path(args.preload).resolve()
    if preload_path.exists():
        try:
            print(f"Pre-loading project: {preload_path.name}...")
            if preload_path.suffix.lower() == ".cncvector":
                session.load_project(preload_path)
            else:
                session.import_file(preload_path, physical_width_mm=550.0)
            print("  Successfully loaded cutting & engraving layers.")
        except Exception as exc:
            print(f"  Pre-load warning: {exc}")

    server = LocalAutomationServer(session, host="127.0.0.1", port=args.port)

    print(f"\n==================================================================")
    print(f"CNC Vector Studio Local Automation Bridge Running")
    print(f"URL: http://127.0.0.1:{args.port}/")
    print(f"Health: http://127.0.0.1:{args.port}/health")
    print(f"Bound strictly to 127.0.0.1 (localhost-only). Workspace: {ws_path}")
    print(f"==================================================================\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping automation server...")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
