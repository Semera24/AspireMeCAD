"""Built-in offline knowledge base of CNC Vector Studio UI, tools, and architecture."""

from __future__ import annotations

BUTTON_GUIDE: dict[str, str] = {
    "open image": "Opens a local raster image (PNG, JPEG, WebP, BMP, TIFF, GIF). Original bytes are never modified.",
    "open svg": "Imports an existing .svg file, fits it to the canvas, and lets you edit nodes, clean geometry, and re-export.",
    "open project": "Opens a portable .cncvector ZIP archive containing source image, settings, layers, and edited vectors.",
    "save project": "Saves the current artwork, settings, layers, and vectors into a portable .cncvector file.",
    "batch": "Opens Batch Conversion to trace and export a folder of images to SVG/DXF with error isolation.",
    "trace": "Runs background image preparation (OpenCV/Pillow) and tracing (VTracer) in an isolated worker process.",
    "cancel": "Stops the active background trace safely while keeping your previous valid result intact.",
    "export svg": "Exports clean SVG with explicit physical mm dimensions and viewBox for Illustrator and Vectric Aspire.",
    "export dxf": "Exports R2010 DXF in millimetres (Y-up CAD coordinates) with 0.05 mm curve flattening via ezdxf.",
    "more exports": "Exports PNG preview, physical-scale vector PDF, or pure-PostScript EPS.",
    "edit nodes": "Shortcut (E). Click a path to isolate that contour's nodes; click/Shift+click or drag a box to select nodes.",
    "delete": "Deletes selected anchor nodes (reconnecting the contour), or deletes the whole selected path if no nodes are selected.",
    "straighten": "Converts selected nodes/segments into a dead-straight line, removing curve wobble.",
    "align h": "Snaps 2+ selected nodes to the same horizontal Y line.",
    "align v": "Snaps 2+ selected nodes to the same vertical X line.",
    "smooth": "Converts straight segments into smooth Catmull-Rom cubic Bezier curves.",
    "circle": "Replaces the selected contour/nodes with a clean 4-node Bezier circle.",
    "rect": "Replaces the selected contour/nodes with a crisp 4-corner rectangle.",
    "simplify": "Live slider (0.2–8.0 px) that reduces excess nodes on the selected path; release to commit.",
    "undo": "Reverts the last vector edit (Cmd/Ctrl+Z).",
    "redo": "Re-applies an undone vector edit (Cmd/Ctrl+Shift+Z).",
    "revert": "Restores the original unedited traced/imported vectors.",
    "pin": "Drops a red crosshair pin at any point/corner/axis to capture exact (x mm, y mm) coordinates.",
    "fit to canvas": "Normalizes and centers all vector paths onto the white canvas.",
    "wireframe": "Shows vector outlines only (no fill) so you can spot overlapping shapes or double lines.",
    "black/white cutoff": "Threshold (0–255): controls how dark a pixel must be to become black.",
    "remove tiny dots": "Despeckle (px): removes isolated dust specks smaller than this pixel area before tracing.",
    "corner sharpness": "Corner threshold (0–180): lower = sharper corners; higher = smoother rounded curves.",
}

APP_ARCHITECTURE_SUMMARY = """
CNC Vector Studio (Python 3.12 + PySide6-Essentials):
- Offline-first desktop app for macOS and Windows; does NOT generate G-code (Aspire handles CAM/toolpaths).
- Front-end (src/cnc_vector_studio/ui/): MainWindow, RasterPreviewView, VectorPreviewView (QPainterPath + Fill/Wireframe + contour-isolated node editing + marquee selection), BatchConvertDialog, GeminiSidebar.
- Back-end pipeline:
  * imaging/loader.py: EXIF orientation, 25 MP warning, 100 MP cap, RGBA normalization.
  * imaging/preprocess.py: White transparency compositing, brightness/contrast/gamma, bilateral denoise, unsharp mask, threshold/palette quantization, connected-component despeckle.
  * tracing/vtracer_adapter.py: VTracer 0.6.15 (binary & color modes).
  * geometry/svg_parser.py: svgelements 1.9.6 parser, explicit/coincident/open contour classification, canvas fitting.
  * geometry/path_edit.py: anchor/handle editing, straighten, align H/V, smooth, circle/rect fitting, RDP simplify, lossless collinear cleanup.
  * geometry/cnc_analysis.py: physical-mm tiny path, duplicate, open-contour warnings (self-intersections marked 'Not checked').
  * jobs/worker.py: Qt-free multiprocessing 'spawn' worker for responsive cancellation.
  * exporting/: SVG (mm + viewBox), DXF (ezdxf, mm, Y-up), PNG, PDF, EPS.
  * projects/archive.py: portable .cncvector ZIP archives.
""".strip()


def offline_help_answer(question: str) -> str:
    """Return an instant offline answer if the question matches a known button or topic."""
    q = question.lower().strip()
    matches: list[str] = []
    for key, desc in BUTTON_GUIDE.items():
        if key in q:
            matches.append(f"**{key.title()}**: {desc}")
    if matches:
        return "\n".join(matches)
    if any(w in q for w in ("code", "architecture", "backend", "front", "how it works")):
        return APP_ARCHITECTURE_SUMMARY
    return (
        "I am currently in **Offline Mode** (no Gemini API key set). "
        "Ask about any button name (e.g., *Straighten*, *Wireframe*, *Black/White Cutoff*, *Export DXF*), "
        "or click **Copy Prompt for Browser / Antigravity** to paste your full context into Gemini."
    )

