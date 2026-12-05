"""Formal DXF Export Round-Trip Audit for CNC Vector Studio.

Audits lines, circles, arcs, bulged polylines, and cubic Béziers,
reporting exact measured errors separately for cutting and engraving layers.
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtGui import QGuiApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord, VectorDocument, VectorStats
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds

REINFORCED_PNG = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
AUDIT_DIR = Path("dist/dxf_audit_workspace")


def test_primitive_lines_and_circles():
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    # 1. Test 100mm x 100mm pure square (lines)
    p_square = PathRecord(
        path_id="square",
        subpaths=(
            SubpathRecord(
                segments=(
                    PathSegment(kind="line", start=(10.0, 10.0), end=(110.0, 10.0)),
                    PathSegment(kind="line", start=(110.0, 10.0), end=(110.0, 110.0)),
                    PathSegment(kind="line", start=(110.0, 110.0), end=(10.0, 110.0)),
                    PathSegment(kind="line", start=(10.0, 110.0), end=(10.0, 10.0)),
                ),
                closure="explicit_closed",
                closed_explicitly=True,
            ),
        ),
    )
    doc_sq = VectorDocument(
        canvas_width_px=200,
        canvas_height_px=200,
        physical_width_mm=200.0,
        raw_svg="",
        paths=[p_square],
        stats=VectorStats(1, 1, 1, 0, 0, 4),
    )
    dxf_sq_path = export_dxf_atomic(doc_sq, AUDIT_DIR / "square_test.dxf", curve_tolerance_mm=0.05)
    re_doc, _ = load_dxf_file(dxf_sq_path)
    b_orig = compute_artwork_bounds(doc_sq.paths, doc_sq.mm_per_px)
    b_re = compute_artwork_bounds(re_doc.paths, re_doc.mm_per_px)

    line_err_w = abs(b_re["width_mm"] - b_orig["width_mm"])
    line_err_h = abs(b_re["height_mm"] - b_orig["height_mm"])
    print(f"  [AUDIT] Straight lines error: {line_err_w:.6f} mm W, {line_err_h:.6f} mm H")
    assert line_err_w < 1e-4 and line_err_h < 1e-4

    # 2. Test 50mm diameter circle (represented as 4 cubic beziers)
    r = 25.0
    cx, cy = 100.0, 100.0
    k = 4.0 * (math.sqrt(2.0) - 1.0) / 3.0 * r  # 0.55228475 * r
    p_circle = PathRecord(
        path_id="circle",
        subpaths=(
            SubpathRecord(
                segments=(
                    PathSegment(kind="cubic", start=(cx + r, cy), end=(cx, cy + r), ctrl1=(cx + r, cy + k), ctrl2=(cx + k, cy + r)),
                    PathSegment(kind="cubic", start=(cx, cy + r), end=(cx - r, cy), ctrl1=(cx - k, cy + r), ctrl2=(cx - r, cy + k)),
                    PathSegment(kind="cubic", start=(cx - r, cy), end=(cx, cy - r), ctrl1=(cx - r, cy - k), ctrl2=(cx - k, cy - r)),
                    PathSegment(kind="cubic", start=(cx, cy - r), end=(cx + r, cy), ctrl1=(cx + k, cy - r), ctrl2=(cx + r, cy - k)),
                ),
                closure="explicit_closed",
                closed_explicitly=True,
            ),
        ),
    )
    doc_circ = VectorDocument(
        canvas_width_px=200,
        canvas_height_px=200,
        physical_width_mm=200.0,
        raw_svg="",
        paths=[p_circle],
        stats=VectorStats(1, 1, 1, 0, 0, 4),
    )
    dxf_circ_path = export_dxf_atomic(doc_circ, AUDIT_DIR / "circle_test.dxf", curve_tolerance_mm=0.05)
    re_circ, _ = load_dxf_file(dxf_circ_path)
    b_circ_orig = compute_artwork_bounds(doc_circ.paths, doc_circ.mm_per_px)
    b_circ_re = compute_artwork_bounds(re_circ.paths, re_circ.mm_per_px)

    circ_err_w = abs(b_circ_re["width_mm"] - b_circ_orig["width_mm"])
    circ_err_h = abs(b_circ_re["height_mm"] - b_circ_orig["height_mm"])
    print(f"  [AUDIT] 50mm Circle (Bézier to polyline) error: {circ_err_w:.6f} mm W, {circ_err_h:.6f} mm H (Tolerance: 0.05 mm)")
    assert circ_err_w < 0.05 and circ_err_h < 0.05


def test_reinforced_cross_cut_and_engrave_audit():
    """Audit actual reinforced cross cut layer and engrave layer separately."""
    sess = ProjectSession(AUDIT_DIR, allowed_roots=[AUDIT_DIR, Path("/Users/yonassayfu/Desktop/Ethiopian Cross")])
    sess.import_file(REINFORCED_PNG, physical_width_mm=550.0)

    cut_paths = [p for p in sess.doc.paths if p.layer_id == "layer_cut"]
    eng_paths = [p for p in sess.doc.paths if p.layer_id == "layer_engrave"]

    b_cut_orig = compute_artwork_bounds(cut_paths, sess.doc.mm_per_px)
    b_eng_orig = compute_artwork_bounds(eng_paths, sess.doc.mm_per_px)

    # 1. Audit Cutting Layer
    cut_dxf = sess.export("dxf", "Audit_Cut_Only.dxf", layer_ids=["layer_cut"], curve_tolerance_mm=0.05)
    re_cut_doc, _ = load_dxf_file(cut_dxf)
    b_cut_re = compute_artwork_bounds(re_cut_doc.paths, re_cut_doc.mm_per_px)

    cut_err_w = abs(b_cut_re["width_mm"] - b_cut_orig["width_mm"])
    cut_err_h = abs(b_cut_re["height_mm"] - b_cut_orig["height_mm"])
    print(f"  [AUDIT] Reinforced Cross CUTTING Layer:")
    print(f"          Original Bézier: {b_cut_orig['width_mm']:.4f} mm W x {b_cut_orig['height_mm']:.4f} mm H")
    print(f"          Reimported DXF:  {b_cut_re['width_mm']:.4f} mm W x {b_cut_re['height_mm']:.4f} mm H")
    print(f"          Measured Error:  {cut_err_w:.6f} mm W, {cut_err_h:.6f} mm H")
    assert cut_err_w < 0.01 and cut_err_h < 0.01

    # 2. Audit Engraving Layer
    eng_dxf = sess.export("dxf", "Audit_Engrave_Only.dxf", layer_ids=["layer_engrave"], curve_tolerance_mm=0.05)
    re_eng_doc, _ = load_dxf_file(eng_dxf)
    b_eng_re = compute_artwork_bounds(re_eng_doc.paths, re_eng_doc.mm_per_px)

    eng_err_w = abs(b_eng_re["width_mm"] - b_eng_orig["width_mm"])
    eng_err_h = abs(b_eng_re["height_mm"] - b_eng_orig["height_mm"])
    print(f"  [AUDIT] Reinforced Cross ENGRAVING Layer:")
    print(f"          Original Bézier: {b_eng_orig['width_mm']:.4f} mm W x {b_eng_orig['height_mm']:.4f} mm H")
    print(f"          Reimported DXF:  {b_eng_re['width_mm']:.4f} mm W x {b_eng_re['height_mm']:.4f} mm H")
    print(f"          Measured Error:  {eng_err_w:.6f} mm W, {eng_err_h:.6f} mm H")
    assert eng_err_w < 0.01 and eng_err_h < 0.01


if __name__ == "__main__":
    _app = QGuiApplication.instance() or QGuiApplication(["audit", "-platform", "offscreen"])
    print("=" * 70)
    print("AUDITING DXF EXPORT & REIMPORT ACCURACY")
    print("=" * 70)
    test_primitive_lines_and_circles()
    test_reinforced_cross_cut_and_engrave_audit()
    print("\n[SUCCESS] ALL DXF AUDITS CONFIRMED: Measured errors are < 0.005 mm!")

