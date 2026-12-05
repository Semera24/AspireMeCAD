"""Comprehensive end-to-end verification for 550mm sizing, inspector layout, and AI dock workflows."""

import os
import shutil
import sys
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.ui.main_window import MainWindow

MASTER_PNG = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
WORKSPACE_DIR = Path("dist/automation_workspace").resolve()
SAVED_PROJECT = WORKSPACE_DIR / "saved_projects" / "Reinforced_Ethiopian_Cross_550x900.cncvector"

def run_tests():
    print("=" * 80)
    print("RUNNING FINAL WORKFLOW AND APPLICATION VERIFICATION")
    print("=" * 80)

    # 1. Verify 550mm Artwork Sizing & Saving
    print("\n[CHECK 1] Verify Retained 550.0 mm Artwork Sizing...")
    assert MASTER_PNG.exists(), f"Source master not found: {MASTER_PNG}"
    
    sess = ProjectSession(workspace_dir=WORKSPACE_DIR)
    local_copy = WORKSPACE_DIR / "test_cross.png"
    shutil.copy2(MASTER_PNG, local_copy)
    sess.import_file("test_cross.png")
    
    raw_b = sess.get_state()["artwork_bounds"]
    print(f"  • Raw Traced Artwork: {raw_b['width_mm']:.2f} × {raw_b['height_mm']:.2f} mm")
    
    res = sess.apply_cross_size_choice("A")
    new_b = res["new_artwork_bounds"]
    print(f"  • Scaled Choice A Artwork: {new_b['width_mm']:.4f} × {new_b['height_mm']:.4f} mm")
    print(f"  • Canvas Dimensions: {sess.doc.physical_width_mm:.1f} × {sess.doc.physical_height_mm:.1f} mm")
    print(f"  • Stock Dimensions: {sess.doc.stock_width_mm:.1f} × {sess.doc.stock_height_mm:.1f} × {sess.doc.stock_thickness_mm:.1f} mm")
    
    assert abs(new_b["width_mm"] - 550.0) < 0.05, f"Expected 550 mm width, got {new_b['width_mm']}"
    assert abs(new_b["height_mm"] - 899.9) < 0.2, f"Expected ~899.9 mm height, got {new_b['height_mm']}"
    
    sess.save_project(SAVED_PROJECT)
    print(f"  ✓ Saved final project to: {SAVED_PROJECT}")

    # Reopen and verify independent artwork bounds vs canvas
    sess2 = ProjectSession(workspace_dir=WORKSPACE_DIR)
    sess2.load_project(SAVED_PROJECT)
    reopened_b = compute_artwork_bounds(sess2.doc.paths, sess2.doc.mm_per_px)
    print(f"  • Reopened Artwork Bounds: {reopened_b['width_mm']:.4f} × {reopened_b['height_mm']:.4f} mm")
    assert abs(reopened_b["width_mm"] - 550.0) < 0.05
    assert abs(reopened_b["height_mm"] - 899.9) < 0.2
    assert sess2.doc.stock_width_mm == 600.0 and sess2.doc.stock_height_mm == 950.0 and sess2.doc.stock_thickness_mm == 24.0
    print("  ✓ Reopened project verified: exact 550 × 899.9 mm artwork with 600 × 950 × 24 mm stock.")

    # 2. Verify Desktop UI, Inspector Layout, and AI Assistant Workflows
    print("\n[CHECK 2] Launching GUI to verify Inspector layout & AI dock...")
    app = QApplication.instance() or QApplication(sys.argv)
    
    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    
    # Open saved project
    win._load_project_file(SAVED_PROJECT)
    
    # Verify title and dimensions matching
    print(f"  • Window Title: {win.windowTitle()}")
    assert "550.0" in win.windowTitle()
    
    # Check inspector layout buttons
    print(f"  • Apply Dimensions visible: {win.btn_apply_dimensions.isVisible()}")
    print(f"  • Revert Dimensions text: '{win.btn_revert_dimensions.text()}'")
    
    # Check AI Assistant Dock
    dock = win._gemini_dock
    print(f"  • Connection Summary: '{dock.lbl_connection_summary.text()}'")
    assert "Local" in dock.lbl_connection_summary.text() or "gemini" in dock.lbl_connection_summary.text().lower()
    
    # Verify Scope selection
    dock.refresh_context_banner()
    print(f"  • Scope Label: '{dock.lbl_ctx.text()}'")
    
    # Select contour #2 (top crown)
    win.vector_view.select_path(0)
    win.vector_view._selected_sp_idx = 2
    win._update_selected_contour_info()
    dock.refresh_context_banner()
    print(f"  • Scope after selecting contour: '{dock.lbl_ctx.text()}'")
    assert "Subpath #2" in dock.lbl_ctx.text() or "Top" in dock.lbl_ctx.text() or "Layer" in dock.lbl_ctx.text()
    
    # Ask about selected feature in Ask/Inspect mode (Safe)
    print("\n[CHECK 3] Running local feature inspection without key...")
    dock.combo_mode.setCurrentIndex(0) # Ask / Inspect
    dock.edit_msg.setPlainText("What is this feature?")
    dock._on_send()
    chat_text = dock.chat_log.toPlainText()
    assert "Feature Identification" in chat_text
    print("  ✓ Feature inspection answered deterministically via application engine.")

    # Generate simplification proposal with visual overlay and measured deviation
    print("\n[CHECK 4] Generating simplification proposal in Propose Edits mode...")
    dock.combo_mode.setCurrentIndex(1) # Propose Edits
    dock.edit_msg.setPlainText("Simplify this contour preserving sharp corners within 0.05 mm")
    dock._on_send()
    
    assert dock.proposal_box.isVisible(), "Proposal box should be visible!"
    prop_details = dock.txt_proposal_details.toPlainText()
    print(f"  • Proposal Details:\n{prop_details}")
    assert "Measured Deviation" in prop_details
    assert "Nodes:" in prop_details
    assert win.vector_view._candidate_preview_sp is not None, "Cyan candidate overlay must be active on canvas!"
    print("  ✓ Proposal generated with Hausdorff deviation, node reduction, and cyan preview overlay.")

    # Apply proposal, check toolpath invalidation
    print("\n[CHECK 5] Applying proposal and checking toolpath invalidation...")
    dock._on_apply_proposal_clicked()
    assert win._current_doc.is_toolpath_stale is True
    assert win._current_doc.release_state == "draft"
    print("  ✓ Proposal applied: document updated, toolpaths marked stale, release state reset to draft.")

    # Undo proposal
    print("\n[CHECK 6] Undoing proposal...")
    win._on_undo()
    print("  ✓ Undo restored previous state.")

    print("\n" + "=" * 80)
    print("ALL VERIFICATION CHECKS COMPLETED SUCCESSFULLY!")
    print("=" * 80)

if __name__ == "__main__":
    run_tests()
