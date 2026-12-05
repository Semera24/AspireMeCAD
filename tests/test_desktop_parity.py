"""Test verification of desktop UI parity with browser features."""

import os
import sys
from pathlib import Path

# Ensure offscreen Qt platform
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from cnc_vector_studio.ui.main_window import MainWindow


def test_main_window_parity() -> None:
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    win = MainWindow()
    assert win is not None

    # 1. Verify Top Bar Web Panel Button
    assert hasattr(win, "btn_open_web")
    assert win.btn_open_web.text() == "🌐 Web Panel (8765)"

    # 2. Verify Dimensions Banner Widgets
    assert hasattr(win, "banner_widget")
    assert hasattr(win, "lbl_banner_canvas")
    assert hasattr(win, "lbl_banner_artwork")
    assert hasattr(win, "lbl_banner_margins")
    assert hasattr(win, "lbl_banner_orient")

    # 3. Verify Transform & Fit Tab Widgets
    assert hasattr(win, "combo_tf_preset")
    assert hasattr(win, "spin_canvas_w")
    assert hasattr(win, "spin_canvas_h")
    assert hasattr(win, "spin_stock_w")
    assert hasattr(win, "spin_stock_h")
    assert hasattr(win, "spin_stock_thick")
    assert hasattr(win, "spin_target_art_w")
    assert hasattr(win, "spin_rot_by")
    assert hasattr(win, "spin_rot_to")

    # 4. Verify Clean Shapes Tab Widgets
    assert hasattr(win, "lbl_sel_contour_title")
    assert hasattr(win, "lbl_sel_contour_stats")
    assert hasattr(win, "combo_clean_shape_type")
    assert hasattr(win, "spin_cand_w")
    assert hasattr(win, "spin_cand_h")
    assert hasattr(win, "spin_cand_rot")
    assert hasattr(win, "spin_cand_radius")
    assert hasattr(win, "spin_cand_dx")
    assert hasattr(win, "spin_cand_dy")
    assert hasattr(win, "spin_max_dev_tol")
    assert hasattr(win, "btn_preview_shape")
    assert hasattr(win, "btn_cancel_shape")
    assert hasattr(win, "btn_apply_shape")

    # 5. Verify CNC & Tooling Tab Widgets
    assert hasattr(win, "combo_cutter_diam")
    assert hasattr(win, "txt_clearance_report")
    assert hasattr(win, "spin_min_bridge_mm")
    assert hasattr(win, "txt_bridge_report")

    # 6. Load a compound SVG document and verify state and features
    test_svg = Path("dist/automation_workspace/test_compound_hole.svg")
    if not test_svg.exists():
        test_svg = Path("tests/fixtures/test_compound_hole.svg")

    if test_svg.exists():
        win._load_svg_path(test_svg)
        assert win._current_doc is not None
        assert "Canvas:" in win.lbl_banner_canvas.text()
        assert "Artwork:" in win.lbl_banner_artwork.text()
        assert "Margins:" in win.lbl_banner_margins.text()
        assert win.lbl_banner_orient.text() == "Orientation: 0.0°"

        # Test selecting a contour and updating contour inspector
        win.vector_view._selected_idx = 0
        win.vector_view._selected_sp_idx = 1
        win._update_selected_contour_info()
        assert "subpath #1" in win.lbl_sel_contour_title.text()

        # Test previewing clean rectangle shape
        win.combo_clean_shape_type.setCurrentText("rectangle")
        win._on_preview_clean_shape()
        assert win.vector_view._candidate_preview_sp is not None
        assert win._last_candidate_deviation is not None

        # Test canceling preview
        win._on_cancel_clean_shape_preview()
        assert win.vector_view._candidate_preview_sp is None

        # Test cutter clearance inspection
        win._on_check_cutter_clearance()
        assert win.txt_clearance_report.toPlainText() != ""

        # Test retained wood bridge measurement
        win._on_measure_wood_bridges()
        assert win.txt_bridge_report.toPlainText() != ""

        # Test absolute rotation to 15 deg and back to 0 deg
        win._on_apply_rotate_to(15.0)
        assert abs(win._session.doc.cumulative_rotation_deg - 15.0) < 1e-4
        assert "15.0°" in win.lbl_banner_orient.text()

        win._on_apply_rotate_to(0.0)
        assert abs(win._session.doc.cumulative_rotation_deg - 0.0) < 1e-4
        assert "0.0°" in win.lbl_banner_orient.text()

    print("Desktop UI parity tests passed successfully!")


if __name__ == "__main__":
    test_main_window_parity()
