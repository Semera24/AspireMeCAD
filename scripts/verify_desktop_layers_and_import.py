"""Real-UI Desktop verification script for SVG import, Both/Cut/Engrave filtering, layer controls, Undo, Fit View, and screenshots."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from cnc_vector_studio import BUILD_ID, __version__ as APP_VERSION
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.ui.main_window import MainWindow

REVIEW_DIR = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review")
MASTER_SVG = REVIEW_DIR / "Cross_550mm_Review_Master.svg"
COMPAT_SVG = REVIEW_DIR / "Cross_550mm_App_Compatible.svg"
ARTIFACT_DIR = Path("/Users/yonassayfu/.gemini/antigravity/brain/49c92a90-d660-4867-ac24-4ccf38116257")


def click_widget(widget) -> None:
    pos = widget.rect().center()
    gpos = widget.mapToGlobal(pos)
    QApplication.sendEvent(
        widget,
        QMouseEvent(QMouseEvent.Type.MouseButtonPress, pos, gpos, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        widget,
        QMouseEvent(QMouseEvent.Type.MouseButtonRelease, pos, gpos, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.processEvents()


def run() -> None:
    print("=" * 80)
    print(f"DESKTOP REAL-UI LAYER & IMPORT VERIFICATION (v{APP_VERSION} · {BUILD_ID})")
    print(f"Executable: {sys.executable}")
    print("=" * 80)

    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    QApplication.processEvents()

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_master = tmp / MASTER_SVG.name
        copy_compat = tmp / COMPAT_SVG.name
        shutil.copy2(MASTER_SVG, copy_master)
        shutil.copy2(COMPAT_SVG, copy_compat)

        # 1. Create new project (550x900 canvas, 600x950x24 stock)
        win._session.new_project(
            project_name="Cross 550mm Desktop Test",
            canvas_width_mm=550.0,
            canvas_height_mm=900.0,
            stock_width_mm=600.0,
            stock_height_mm=950.0,
            stock_thickness_mm=24.0,
            force=True,
        )
        win._current_doc = win._session.doc
        win._sync_all_views_from_project_model()
        QApplication.processEvents()

        # Verify stock synchronization between Inspector and Status Bar
        assert "600.0 × 950.0 × 24.0 mm" in win.lbl_active_stock_val.text()
        assert "600.0 × 950.0 × 24.0 mm" in win.lbl_sb_stock.text()
        print("  ✓ Stock synchronized between Inspector and Status Bar:", win.lbl_sb_stock.text())

        # 2. Import Cross_550mm_Review_Master.svg at original physical size
        res = win._session.import_into_project(copy_master, mode="keep")
        win._current_doc = win._session.doc
        win._sync_all_views_from_project_model()
        QApplication.processEvents()

        bounds_before = compute_artwork_bounds(win._current_doc.paths, win._current_doc.mm_per_px)
        assert abs(bounds_before["width_mm"] - 550.0) < 0.05
        assert abs(bounds_before["height_mm"] - 899.657) < 0.05
        cut_count = sum(1 for p in win._current_doc.paths if p.layer_id == "layer_cut")
        eng_count = sum(1 for p in win._current_doc.paths if p.layer_id == "layer_engrave")
        assert cut_count == 1 and eng_count == 32
        print(f"  ✓ Imported Review Master SVG: {bounds_before['width_mm']:.3f} × {bounds_before['height_mm']:.3f} mm (Cut={cut_count}, Engrave={eng_count})")

        # 3. Click Fit View and confirm it ONLY changes zoom, NEVER geometry dimensions
        click_widget(win.btn_fit)
        QApplication.processEvents()
        bounds_after_fit = compute_artwork_bounds(win._current_doc.paths, win._current_doc.mm_per_px)
        assert abs(bounds_after_fit["width_mm"] - bounds_before["width_mm"]) < 1e-6
        assert abs(bounds_after_fit["height_mm"] - bounds_before["height_mm"]) < 1e-6
        print("  ✓ Fit View preserved exact geometry bounds (zoom-only confirmed)")

        # Switch Inspector to Layers tab so layer inspector is visible in screenshots
        for i in range(win.sidebar_tabs.count()):
            if "layer" in win.sidebar_tabs.tabText(i).lower():
                win.sidebar_tabs.setCurrentIndex(i)
                break
        win._inspector_dock.show()
        win._inspector_dock.raise_()
        QApplication.processEvents()

        # 4. Click Both, Cut, Engrave via real mouse clicks and capture screenshots
        click_widget(win.btn_layer_both)
        QApplication.processEvents()
        assert win.btn_layer_both.isChecked()
        win.grab().save(str(ARTIFACT_DIR / "desktop_layers_both.png"))
        print("  ✓ Captured desktop_layers_both.png")

        click_widget(win.btn_layer_cut)
        QApplication.processEvents()
        assert win.btn_layer_cut.isChecked()
        assert win.vector_view._visible_layers == {"layer_cut"}
        win.grab().save(str(ARTIFACT_DIR / "desktop_layers_cut.png"))
        print("  ✓ Captured desktop_layers_cut.png (visible_layers={'layer_cut'})")

        click_widget(win.btn_layer_engrave)
        QApplication.processEvents()
        assert win.btn_layer_engrave.isChecked()
        assert win.vector_view._visible_layers == {"layer_engrave"}
        win.grab().save(str(ARTIFACT_DIR / "desktop_layers_engrave.png"))
        print("  ✓ Captured desktop_layers_engrave.png (visible_layers={'layer_engrave'})")

        click_widget(win.btn_layer_both)
        QApplication.processEvents()

        # 5. Lock, hide, reassign a test path, and verify Undo
        # Select engraving layer in list_layers
        for i in range(win.list_layers.count()):
            if win.list_layers.item(i).data(Qt.ItemDataRole.UserRole) == "layer_engrave":
                win.list_layers.setCurrentRow(i)
                break
        click_widget(win.btn_layer_lock)
        assert any(ly.layer_id == "layer_engrave" and ly.locked for ly in win._current_doc.layers)
        click_widget(win.btn_layer_lock)  # unlock
        assert any(ly.layer_id == "layer_engrave" and not ly.locked for ly in win._current_doc.layers)

        # Select an engraving path and move it to layer_cut, then Undo
        eng_idx = next(i for i, p in enumerate(win._current_doc.paths) if p.layer_id == "layer_engrave")
        win.vector_view.set_edit_mode(True)
        win.vector_view.select_path(eng_idx)
        for i in range(win.list_layers.count()):
            if win.list_layers.item(i).data(Qt.ItemDataRole.UserRole) == "layer_cut":
                win.list_layers.setCurrentRow(i)
                break
        click_widget(win.btn_assign_layer)
        assert win._current_doc.paths[eng_idx].layer_id == "layer_cut"
        win._on_undo()
        QApplication.processEvents()
        assert win._current_doc.paths[eng_idx].layer_id == "layer_engrave"
        print("  ✓ Lock, unlock, Move Selection to Layer, and Undo verified in Desktop UI")

        # 6. Verify App Compatible SVG in fresh project
        win._session.new_project(
            project_name="Cross 550mm Compat Test",
            canvas_width_mm=550.0,
            canvas_height_mm=900.0,
            stock_width_mm=600.0,
            stock_height_mm=950.0,
            stock_thickness_mm=24.0,
            force=True,
        )
        win._session.import_into_project(copy_compat, mode="keep")
        win._current_doc = win._session.doc
        win._sync_all_views_from_project_model()
        b_compat = compute_artwork_bounds(win._current_doc.paths, win._current_doc.mm_per_px)
        assert abs(b_compat["width_mm"] - 550.0) < 0.05
        assert sum(1 for p in win._current_doc.paths if p.layer_id == "layer_cut") == 1
        assert sum(1 for p in win._current_doc.paths if p.layer_id == "layer_engrave") == 32
        print(f"  ✓ Verified App Compatible SVG in Desktop: {b_compat['width_mm']:.3f} × {b_compat['height_mm']:.3f} mm")

    print("=" * 80)
    print("DESKTOP REAL-UI VERIFICATION PASSED!")
    print("=" * 80)


if __name__ == "__main__":
    run()
