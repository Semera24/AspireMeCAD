"""Non-Destructive Masked Relief Regions & Local Sculpt Brushes Panel (Right Inspector).

Connected live to ReliefRegionSculptCanvas:
- Draw Region & Subtract Area (click points or drag lasso, Enter/Double-click to close, Esc to cancel, vertex editing)
- Instant Hide/Show (👁 vs 🚫 HIDDEN) and Lock (🔒 prevents edits & protects pixels from adjacent regions)
- Local Sculpt Brushes: Raise, Lower, Smooth, Flatten, Restore + Fine Detail (3 mm) preset, Undo/Redo per stroke
- Live Raking-Light (Left / Right / Top), Source Overlay opacity, Viewer Z Scale (1.0x/1.5x/2.0x display only)
- Pre-export Surface Audit & exact-parity 16-bit PNG + Binary STL export.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.relief.region_layers import (
    ReliefRegionLayer,
    analyze_and_polish_ball_nose_mm,
    apply_local_sculpt_brush,
    compose_region_relief_mm,
    compute_foreground_mask_from_rgba,
    decode_sculpt_delta_b64,
    encode_sculpt_delta_b64,
    export_component_handoff_bundle,
    export_composited_16bit_and_stl,
    magic_wand_polygon_from_rgb,
    render_interactive_relief_rgb,
    render_raking_and_section_sheet_png,
)


class ReliefRegionsPanel(QWidget):
    """Right-Dock Panel for interactive masked relief region drawing, sculpting, and parity export."""

    preview_sheet_ready = Signal(bytes, str)
    show_sculpt_canvas_requested = Signal()
    regions_changed = Signal()

    def __init__(
        self,
        get_session_cb: Callable[[], Any],
        push_undo_cb: Callable[[], None],
        get_trial_depth_cb: Callable[[], float],
        sculpt_canvas: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_session = get_session_cb
        self._push_undo = push_undo_cb
        self._get_trial_depth = get_trial_depth_cb
        self._canvas = sculpt_canvas
        self._regions: list[ReliefRegionLayer] = []
        self._sculpt_delta_mm: np.ndarray | None = None
        self._base_cache: dict[str, Any] = {}
        self._last_composed: dict[str, Any] | None = None
        self._section_uv: tuple[float, float, float, float] = (0.74, 0.41, 0.61, 0.45)
        self._syncing = False
        self._flatten_stroke_ref_mm: float | None = None
        self._pending_transform_reg_id: str = ""
        self._pending_transform_backup: dict[str, Any] | None = None
        self._clipboard_kind: str = ""  # "" | "region" | "point"
        self._clipboard_region: dict[str, Any] | None = None
        self._clipboard_point_uv: list[float] | None = None
        self._preview_seq: int = 0
        self._live_preview_timer = QTimer(self)
        self._live_preview_timer.setSingleShot(True)
        self._live_preview_timer.timeout.connect(self._run_scheduled_live_preview)
        self._build_ui()
        if self._canvas is not None:
            self.attach_canvas(self._canvas)

    def attach_canvas(self, canvas: Any) -> None:
        self._canvas = canvas
        canvas.region_selected.connect(self._on_canvas_region_selected)
        canvas.region_transform_started.connect(self._on_canvas_transform_started)
        canvas.region_geometry_changed.connect(self._on_canvas_geometry_changed)
        canvas.region_transform_apply_requested.connect(self.apply_pending_transform)
        canvas.region_transform_cancel_requested.connect(self.cancel_pending_transform)
        canvas.region_vertex_added.connect(self._on_canvas_vertex_added)
        canvas.region_vertex_removed.connect(self._on_canvas_vertex_removed)
        canvas.wand_clicked.connect(self._on_wand_clicked)
        canvas.context_menu_requested.connect(self._on_canvas_context_menu)
        canvas.copy_requested.connect(self.copy_selected)
        canvas.paste_requested.connect(self.paste_clipboard)
        canvas.duplicate_requested.connect(self.duplicate_selected_region)
        canvas.polygon_completed.connect(self._on_canvas_polygon_completed)
        canvas.polygon_cancelled.connect(self._on_canvas_mode_reset)
        canvas.brush_stroke_started.connect(self._on_brush_stroke_started)
        canvas.brush_dab_requested.connect(self._on_brush_dab)
        canvas.brush_stroke_finished.connect(self._on_brush_stroke_finished)
        canvas.cursor_uv_moved.connect(self.update_cursor_height_uv)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setMinimumWidth(0)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 6, 12, 10)
        lay.setSpacing(6)

        lbl_info = QLabel(
            "Base depth comes from Relief Model → Pro Depth. "
            "Relief Regions & Brushes edit only the selected mask (live clay preview; Apply to commit, Cancel to revert)."
        )
        lbl_info.setWordWrap(True)
        lbl_info.setStyleSheet(
            "font-size: 10px; color: #1e293b; background: #e0f2fe; border: 1px solid #7dd3fc; "
            "border-radius: 5px; padding: 5px 6px;"
        )
        lay.addWidget(lbl_info)

        # Quick View Mode Bar (Source | Clay | Source + Clay) + Show Mask + Before/After
        vm_row = QHBoxLayout()
        vm_row.setSpacing(3)
        self.btn_view_source = QPushButton("Source")
        self.btn_view_source.setCheckable(True)
        self.btn_view_source.setMinimumWidth(0)
        self.btn_view_source.setToolTip("Show approved color source photo only (100% photo, 0% clay).\nScope: Display only — does NOT change exported relief.")
        self.btn_view_source.clicked.connect(lambda: self.set_canvas_view_mode("source"))

        self.btn_view_clay = QPushButton("Clay")
        self.btn_view_clay.setCheckable(True)
        self.btn_view_clay.setMinimumWidth(0)
        self.btn_view_clay.setToolTip("Show pure 3D clay relief with color hidden so you can judge true carved shape.\nScope: Display only — does NOT change exported relief.")
        self.btn_view_clay.clicked.connect(lambda: self.set_canvas_view_mode("clay"))

        self.btn_view_overlay = QPushButton("Src+Clay")
        self.btn_view_overlay.setCheckable(True)
        self.btn_view_overlay.setChecked(True)
        self.btn_view_overlay.setMinimumWidth(0)
        self.btn_view_overlay.setToolTip("Blend approved source photo over live 3D clay relief (use Source Overlay slider to adjust opacity).\nScope: Display only — does NOT change exported relief.")
        self.btn_view_overlay.clicked.connect(lambda: self.set_canvas_view_mode("overlay"))

        vm_row.addWidget(self.btn_view_source, 1)
        vm_row.addWidget(self.btn_view_clay, 1)
        vm_row.addWidget(self.btn_view_overlay, 1)
        lay.addLayout(vm_row)

        vis_bar = QHBoxLayout()
        vis_bar.setSpacing(4)
        self.chk_show_mask = QCheckBox("Show Mask")
        self.chk_show_mask.setChecked(True)
        self.chk_show_mask.setToolTip("Show or hide the selected mask outline and handles so you can inspect pure clay.\nScope: Display only — does NOT change exported relief.")
        self.chk_show_mask.toggled.connect(self._on_show_mask_toggled)
        self.btn_before_after = QPushButton("Before / After")
        self.btn_before_after.setCheckable(True)
        self.btn_before_after.setMinimumWidth(0)
        self.btn_before_after.setToolTip("Toggle between BEFORE (pre-edit or selected region off) and AFTER in live clay.\nScope: Display only — does NOT change exported relief.")
        self.btn_before_after.toggled.connect(self._on_before_after_toggled)
        vis_bar.addWidget(self.chk_show_mask, 1)
        vis_bar.addWidget(self.btn_before_after, 1)
        lay.addLayout(vis_bar)

        # ---------------------------------------------------------------------
        # 1. REGIONS LIST & DRAWING TOOLS
        # ---------------------------------------------------------------------
        grp_list = QGroupBox("1. Relief Regions")
        ll = QVBoxLayout(grp_list)
        ll.setContentsMargins(8, 10, 8, 8)
        ll.setSpacing(5)

        draw_row = QHBoxLayout()
        draw_row.setSpacing(3)
        self.btn_select_mode = QPushButton("Select")
        self.btn_select_mode.setToolTip("Select/Edit Region: click outline to select, drag inside to move, drag boxes to resize, drag vertices to reshape.")
        self.btn_select_mode.setMinimumWidth(0)
        self.btn_select_mode.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_select_mode.clicked.connect(lambda: self.start_canvas_mode("select"))
        self.btn_draw_new = QPushButton("Draw")
        self.btn_draw_new.setToolTip("Draw Region: click points or drag lasso, Enter/Double-click to close.")
        self.btn_draw_new.setMinimumWidth(0)
        self.btn_draw_new.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_draw_new.clicked.connect(lambda: self.start_canvas_mode("draw_new"))
        self.btn_wand = QPushButton("Wand")
        self.btn_wand.setToolTip("Magic Wand: click once on any colored area (hair, book, halo) to auto-create an editable mask.")
        self.btn_wand.setMinimumWidth(0)
        self.btn_wand.setStyleSheet("background:#7e22ce; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_wand.clicked.connect(lambda: self.start_canvas_mode("wand"))
        self.btn_sub_reg = QPushButton("Sub")
        self.btn_sub_reg.setToolTip("Subtract Area: cut a hole out of the selected region.")
        self.btn_sub_reg.setMinimumWidth(0)
        self.btn_sub_reg.clicked.connect(lambda: self.start_canvas_mode("subtract"))
        draw_row.addWidget(self.btn_select_mode, 1)
        draw_row.addWidget(self.btn_draw_new, 1)
        draw_row.addWidget(self.btn_wand, 1)
        draw_row.addWidget(self.btn_sub_reg, 1)
        ll.addLayout(draw_row)

        self.chk_show_all_outlines = QCheckBox("Show All Outlines")
        self.chk_show_all_outlines.setToolTip("Unchecked = show only the selected region's outline and handles.")
        self.chk_show_all_outlines.setChecked(False)
        self.chk_show_all_outlines.toggled.connect(self._on_show_all_outlines_toggled)
        ll.addWidget(self.chk_show_all_outlines)

        # Inline Apply / Cancel bar for in-progress Move / Resize / Vertex transforms
        tx_row = QHBoxLayout()
        tx_row.setSpacing(4)
        self.btn_apply_tx = QPushButton("✓ Apply")
        self.btn_apply_tx.setToolTip("Commit move, resize, or vertex edit (Enter)")
        self.btn_apply_tx.setMinimumWidth(0)
        self.btn_apply_tx.setEnabled(False)
        self.btn_apply_tx.setStyleSheet("background:#15803d; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_apply_tx.clicked.connect(self.apply_pending_transform)
        self.btn_cancel_tx = QPushButton("✕ Cancel")
        self.btn_cancel_tx.setToolTip("Cancel in-progress transform (Esc)")
        self.btn_cancel_tx.setMinimumWidth(0)
        self.btn_cancel_tx.setEnabled(False)
        self.btn_cancel_tx.clicked.connect(self.cancel_pending_transform)
        tx_row.addWidget(self.btn_apply_tx, 1)
        tx_row.addWidget(self.btn_cancel_tx, 1)
        ll.addLayout(tx_row)

        self.list_regions = QListWidget()
        self.list_regions.setMinimumHeight(118)
        self.list_regions.currentRowChanged.connect(self._on_region_selected)
        ll.addWidget(self.list_regions)

        act_row = QHBoxLayout()
        act_row.setSpacing(3)
        self.btn_toggle_vis = QPushButton("Hide/Show")
        self.btn_toggle_vis.setMinimumWidth(0)
        self.btn_toggle_vis.clicked.connect(self._on_toggle_selected_visibility)
        btn_up = QPushButton("Up")
        btn_up.setMinimumWidth(0)
        btn_up.clicked.connect(lambda: self._reorder_selected(-1))
        btn_dn = QPushButton("Dn")
        btn_dn.setMinimumWidth(0)
        btn_dn.clicked.connect(lambda: self._reorder_selected(+1))
        btn_del = QPushButton("Del")
        btn_del.setMinimumWidth(0)
        btn_del.clicked.connect(self._delete_selected)
        act_row.addWidget(self.btn_toggle_vis, 2)
        act_row.addWidget(btn_up, 1)
        act_row.addWidget(btn_dn, 1)
        act_row.addWidget(btn_del, 1)
        ll.addLayout(act_row)

        cp_row = QHBoxLayout()
        cp_row.setSpacing(3)
        self.btn_copy_reg = QPushButton("Copy")
        self.btn_copy_reg.setToolTip("Copy selected region — or copy selected vertex node if a point is selected (Cmd+C)")
        self.btn_copy_reg.setMinimumWidth(0)
        self.btn_copy_reg.clicked.connect(self.copy_selected)
        self.btn_paste_reg = QPushButton("Paste")
        self.btn_paste_reg.setToolTip("Paste copied region or vertex node (Cmd+V)")
        self.btn_paste_reg.setMinimumWidth(0)
        self.btn_paste_reg.clicked.connect(lambda: self.paste_clipboard())
        self.btn_mirror_reg = QPushButton("Mirror H")
        self.btn_mirror_reg.setToolTip("Duplicate & mirror selected region horizontally (e.g., Left Eye -> Right Eye)")
        self.btn_mirror_reg.setMinimumWidth(0)
        self.btn_mirror_reg.clicked.connect(self.duplicate_mirrored_h)
        cp_row.addWidget(self.btn_copy_reg, 1)
        cp_row.addWidget(self.btn_paste_reg, 1)
        cp_row.addWidget(self.btn_mirror_reg, 1)
        ll.addLayout(cp_row)
        lay.addWidget(grp_list)

        # ---------------------------------------------------------------------
        # 2. SELECTED REGION SETTINGS (Physical mm)
        # ---------------------------------------------------------------------
        grp_ed = QGroupBox("2. Region Settings (Physical mm)")
        ef = QFormLayout(grp_ed)
        ef.setContentsMargins(8, 10, 8, 8)
        ef.setSpacing(4)
        ef.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        def _spin(lo: float, hi: float, val: float, step: float, suf: str) -> QDoubleSpinBox:
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setDecimals(2)
            sp.setSingleStep(step)
            sp.setValue(val)
            sp.setSuffix(suf)
            sp.setMinimumWidth(52)
            sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return sp

        self.txt_reg_name = QLineEdit()
        self.txt_reg_name.setPlaceholderText("Region name...")
        ef.addRow("Name:", self.txt_reg_name)

        flags_row = QHBoxLayout()
        flags_row.setSpacing(4)
        self.chk_reg_vis = QCheckBox("Visible")
        self.chk_reg_vis.setChecked(True)
        self.chk_reg_vis.toggled.connect(self._on_vis_checkbox_toggled)
        self.chk_reg_lock = QCheckBox("Lock")
        self.chk_reg_lock.toggled.connect(self._on_lock_checkbox_toggled)
        self.chk_reg_protect = QCheckBox("Protect")
        self.chk_reg_protect.setToolTip("Protect locked adjacent regions from being altered by this region.")
        self.chk_reg_protect.setChecked(True)
        flags_row.addWidget(self.chk_reg_vis)
        flags_row.addWidget(self.chk_reg_lock)
        flags_row.addWidget(self.chk_reg_protect)
        ef.addRow(flags_row)

        # Numeric Mask Position & Size (mm) + Add/Remove Vertex (Aspire-style precision)
        pos_row = QHBoxLayout()
        pos_row.setSpacing(3)
        self.spin_pos_x = _spin(0.0, 2000.0, 130.0, 0.5, "")
        self.spin_pos_x.setPrefix("X ")
        self.spin_pos_x.setMinimumWidth(44)
        self.spin_pos_x.valueChanged.connect(lambda _v: self._on_numeric_transform_changed("pos"))
        self.spin_pos_y = _spin(0.0, 2000.0, 130.0, 0.5, "")
        self.spin_pos_y.setPrefix("Y ")
        self.spin_pos_y.setMinimumWidth(44)
        self.spin_pos_y.valueChanged.connect(lambda _v: self._on_numeric_transform_changed("pos"))
        pos_row.addWidget(self.spin_pos_x, 1)
        pos_row.addWidget(self.spin_pos_y, 1)
        ef.addRow("Pos (mm):", pos_row)

        size_row = QHBoxLayout()
        size_row.setSpacing(3)
        self.spin_size_w = _spin(2.0, 2000.0, 20.0, 0.5, "")
        self.spin_size_w.setPrefix("W ")
        self.spin_size_w.setMinimumWidth(44)
        self.spin_size_w.valueChanged.connect(lambda _v: self._on_numeric_transform_changed("w"))
        self.spin_size_h = _spin(2.0, 2000.0, 20.0, 0.5, "")
        self.spin_size_h.setPrefix("H ")
        self.spin_size_h.setMinimumWidth(44)
        self.spin_size_h.valueChanged.connect(lambda _v: self._on_numeric_transform_changed("h"))
        size_row.addWidget(self.spin_size_w, 1)
        size_row.addWidget(self.spin_size_h, 1)
        ef.addRow("Size (mm):", size_row)

        vtx_row = QHBoxLayout()
        vtx_row.setSpacing(4)
        self.chk_keep_aspect = QCheckBox("Keep Aspect")
        self.chk_keep_aspect.setChecked(True)
        self.btn_add_vertex = QPushButton("+ Pt")
        self.btn_add_vertex.setMinimumWidth(0)
        self.btn_add_vertex.setToolTip("Insert a vertex on the longest edge (or double-click any edge on canvas)")
        self.btn_add_vertex.clicked.connect(self._on_add_vertex_btn)
        self.btn_rem_vertex = QPushButton("− Pt")
        self.btn_rem_vertex.setMinimumWidth(0)
        self.btn_rem_vertex.setToolTip("Remove selected vertex (or right-click / Alt+click a vertex on canvas)")
        self.btn_rem_vertex.clicked.connect(self._on_remove_vertex_btn)
        vtx_row.addWidget(self.chk_keep_aspect, 2)
        vtx_row.addWidget(self.btn_add_vertex, 1)
        vtx_row.addWidget(self.btn_rem_vertex, 1)
        ef.addRow(vtx_row)

        self.combo_combine = QComboBox()
        self.combo_combine.addItem("Blend / Replace", "blend")
        self.combo_combine.addItem("Merge Highest (Aspire)", "merge_high")
        self.combo_combine.addItem("Add (+Delta)", "add")
        self.combo_combine.setToolTip(
            "How this region combines with the relief underneath:\n"
            "• Blend / Replace: smoothly replaces underlying depth (e.g., leveling dark hair or eye pits).\n"
            "• Merge Highest (Aspire): keeps whichever height is higher — avoids double-bumps on overlapping shapes.\n"
            "• Add (+Delta): adds this region's height change on top of existing detail.\n"
            "Scope: Selected region only · Changes exported 16-bit PNG & STL."
        )
        self.combo_combine.currentIndexChanged.connect(lambda _i: self._on_live_setting_changed())
        ef.addRow("Combine:", self.combo_combine)

        self.spin_feather = _spin(0.3, 15.0, 2.2, 0.2, " mm")
        self.spin_feather.setToolTip(
            "Soft transition width along the mask edge so the edit blends smoothly without a hard step.\n"
            "Scope: Selected region only · Units: mm · Changes exported 16-bit PNG & STL."
        )
        self.spin_feather.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Edge Blend:", self.spin_feather)

        self.spin_raise = _spin(-6.0, 6.0, 0.0, 0.1, " mm")
        self.spin_raise.setToolTip(
            "Raises (+) or lowers (-) the entire selected region uniformly.\n"
            "Scope: Selected region only · Units: mm · Changes exported 16-bit PNG & STL."
        )
        self.spin_raise.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Height Offset:", self.spin_raise)

        self.spin_flat_z = _spin(0.0, 15.0, 3.0, 0.1, " mm")
        self.spin_flat_z.setToolTip(
            "Target surface height (in mm) that this region moves toward when 'Pull to Target' > 0%.\n"
            "Example: set 2.8 mm on dark hair or lips to lift dark-pixel pits to a clean carving level.\n"
            "Scope: Selected region only · Units: mm · Changes exported 16-bit PNG & STL."
        )
        self.spin_flat_z.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Target Height:", self.spin_flat_z)

        self.spin_flat_blend = _spin(0.0, 100.0, 0.0, 5.0, " %")
        self.spin_flat_blend.setToolTip(
            "How strongly (0–100%) to pull pixels toward Target Height. 0% = off; 100% = completely flat at Target Height.\n"
            "Scope: Selected region only · Units: % · Changes exported 16-bit PNG & STL."
        )
        self.spin_flat_blend.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Pull to Target:", self.spin_flat_blend)

        self.spin_dome = _spin(-4.0, 6.0, 0.0, 0.1, " mm")
        self.spin_dome.setToolTip(
            "Adds a smooth rounded convex pillow (+) or shallow dish (-) peaking at the center of the mask.\n"
            "Example: +0.3 mm gives eyelids, eyeballs, or lips gentle organic fullness.\n"
            "Scope: Selected region only · Units: mm · Changes exported 16-bit PNG & STL."
        )
        self.spin_dome.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Pillow / Dome:", self.spin_dome)

        self.spin_smooth = _spin(0.0, 100.0, 0.0, 5.0, " %")
        self.spin_smooth.setToolTip(
            "Softens bumps, ridges, and dark-line creases inside the mask.\n"
            "Scope: Selected region only · Units: % · Changes exported 16-bit PNG & STL."
        )
        self.spin_smooth.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Smoothness:", self.spin_smooth)

        self.spin_strands = _spin(0.0, 0.80, 0.0, 0.05, " mm")
        self.spin_strands.setToolTip(
            "Optional shallow wavy carved hair ridges inside the mask (0.00 = off).\n"
            "Scope: Selected region only · Units: mm · Changes exported 16-bit PNG & STL."
        )
        self.spin_strands.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        ef.addRow("Strand Texture:", self.spin_strands)

        self.btn_apply_reg = QPushButton("✓ Apply Region Changes")
        self.btn_apply_reg.setToolTip("Commit pending region position, size, and height edits onto the Undo stack (Enter).")
        self.btn_apply_reg.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_apply_reg.clicked.connect(self._on_apply_region_edits)
        ef.addRow(self.btn_apply_reg)
        lay.addWidget(grp_ed)

        # ---------------------------------------------------------------------
        # 3. LOCAL SCULPT BRUSHES (Constrained to Selected Region & Locked Safe)
        # ---------------------------------------------------------------------
        grp_br = QGroupBox("3. Local Sculpt Brushes (Undoable)")
        bf = QFormLayout(grp_br)
        bf.setContentsMargins(8, 10, 8, 8)
        bf.setSpacing(4)
        bf.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.combo_brush_mode = QComboBox()
        self.combo_brush_mode.addItem("Off (Select / Edit Region)", "select")
        self.combo_brush_mode.addItem("Raise / Deposit (+mm)", "brush_raise")
        self.combo_brush_mode.addItem("Lower / Remove (-mm)", "brush_lower")
        self.combo_brush_mode.addItem("Smooth Brush", "brush_smooth")
        self.combo_brush_mode.addItem("Smudge Brush (Push Clay)", "brush_smudge")
        self.combo_brush_mode.addItem("Flatten Brush", "brush_flatten")
        self.combo_brush_mode.addItem("Restore / Undo Brush", "brush_restore")
        self.combo_brush_mode.currentIndexChanged.connect(self._on_brush_mode_changed)
        bf.addRow("Brush:", self.combo_brush_mode)

        self.spin_brush_dia = _spin(1.5, 45.0, 6.0, 0.5, " mm")
        self.spin_brush_dia.valueChanged.connect(self._on_brush_params_changed)
        bf.addRow("Diameter:", self.spin_brush_dia)

        self.spin_brush_str = _spin(0.03, 1.00, 0.15, 0.05, " mm")
        bf.addRow("Strength:", self.spin_brush_str)

        self.spin_brush_soft = _spin(20.0, 100.0, 75.0, 5.0, " %")
        bf.addRow("Soft Edge:", self.spin_brush_soft)

        btn_fine = QPushButton("Fine Detail Preset (3 mm Eyelids / Lips)")
        btn_fine.clicked.connect(self._apply_fine_detail_preset)
        bf.addRow(btn_fine)
        lay.addWidget(grp_br)

        # ---------------------------------------------------------------------
        # 4. LIVE VIEW, AI DEPTH, CARVABILITY & COMPONENT HANDOFF
        # ---------------------------------------------------------------------
        grp_view = QGroupBox("4. View, AI Depth && Handoff")
        vl = QVBoxLayout(grp_view)
        vl.setContentsMargins(8, 10, 8, 8)
        vl.setSpacing(5)

        eng_row = QHBoxLayout()
        eng_row.setSpacing(4)
        eng_row.addWidget(QLabel("Base:"))
        self.combo_base_engine = QComboBox()
        self.combo_base_engine.addItem("Offline Poisson + Shading", "offline_poisson")
        self.combo_base_engine.addItem("AI Depth Anything V2 (16-bit)", "depth_anything_v2_onnx")
        self.combo_base_engine.currentIndexChanged.connect(self._on_base_engine_changed)
        eng_row.addWidget(self.combo_base_engine, 1)
        vl.addLayout(eng_row)

        carv_row = QHBoxLayout()
        carv_row.setSpacing(4)
        self.combo_ball_bit = QComboBox()
        for dia in (1.0, 1.5, 2.0, 3.0):
            self.combo_ball_bit.addItem(f"Ball {dia:.1f} mm", dia)
        self.combo_ball_bit.setCurrentIndex(1)  # 1.5 mm default
        self.combo_ball_bit.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        self.chk_ball_polish = QCheckBox("Cutter-Safe Polish")
        self.chk_ball_polish.setToolTip(
            "Smooths narrow crevices and interior walls steeper than 70° so the chosen ball-nose bit can carve cleanly.\n"
            "Scope: Whole relief · Units: mm (cutter diameter) · Changes exported 16-bit PNG & STL."
        )
        self.chk_ball_polish.toggled.connect(lambda _c: self.refresh_live_canvas())
        carv_row.addWidget(self.combo_ball_bit, 1)
        carv_row.addWidget(self.chk_ball_polish, 1)
        vl.addLayout(carv_row)

        ov_row = QHBoxLayout()
        ov_row.addWidget(QLabel("Source Overlay:"))
        self.slider_overlay = QSlider(Qt.Orientation.Horizontal)
        self.slider_overlay.setRange(0, 100)
        self.slider_overlay.setValue(30)
        self.slider_overlay.setToolTip(
            "Opacity (0–100%) of the approved color source over live clay in Src+Clay view.\n"
            "Scope: Display only · Units: % · Does NOT change exported 16-bit PNG or STL."
        )
        self.slider_overlay.valueChanged.connect(self._on_overlay_changed)
        ov_row.addWidget(self.slider_overlay, 1)
        vl.addLayout(ov_row)

        lt_row = QHBoxLayout()
        lt_row.setSpacing(4)
        self.combo_light = QComboBox()
        self.combo_light.addItem("Left Raking Light", "left")
        self.combo_light.addItem("Right Raking Light", "right")
        self.combo_light.addItem("Top Light", "top")
        self.combo_light.setToolTip("Virtual raking-light direction on clay.\nScope: Display only — does NOT change export.")
        self.combo_light.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        self.combo_z_exag = QComboBox()
        self.combo_z_exag.addItem("1.0x True Export", 1.0)
        self.combo_z_exag.addItem("1.5x Display Only", 1.5)
        self.combo_z_exag.addItem("2.0x Display Only", 2.0)
        self.combo_z_exag.setToolTip(
            "Preview height exaggeration (1.0x = true physical carving height; 1.5x / 2.0x exaggerate shading to spot defects).\n"
            "Scope: Display only · Does NOT change exported 16-bit PNG or STL."
        )
        self.combo_z_exag.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        lt_row.addWidget(self.combo_light, 1)
        lt_row.addWidget(self.combo_z_exag, 1)
        vl.addLayout(lt_row)

        self.lbl_cursor_z = QLabel("Cursor: Move over relief for physical Z (mm)")
        self.lbl_cursor_z.setStyleSheet("font-size: 10px; font-weight: 600; color: #0369a1;")
        vl.addWidget(self.lbl_cursor_z)

        btn_live = QPushButton("Open Live Sculpt Canvas")
        btn_live.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:5px; border-radius:4px;")
        btn_live.clicked.connect(self.open_live_sculpt_canvas)
        vl.addWidget(btn_live)

        self.btn_preview_sheet = QPushButton("Compare Raking Light && Cross-Section")
        self.btn_preview_sheet.clicked.connect(self.render_and_show_raking_preview)
        vl.addWidget(self.btn_preview_sheet)

        self.btn_export_handoff = QPushButton("Export Component Handoff (PNG+STL+Spec)...")
        self.btn_export_handoff.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_handoff.clicked.connect(self.export_component_handoff_dialog)
        vl.addWidget(self.btn_export_handoff)

        self.btn_export_pair = QPushButton("Audit && Export 16-Bit PNG + STL...")
        self.btn_export_pair.setStyleSheet("background:#0f172a; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_pair.clicked.connect(self.export_audited_png_and_stl)
        vl.addWidget(self.btn_export_pair)

        self.lbl_audit = QLabel("Surface Audit: Ready")
        self.lbl_audit.setWordWrap(True)
        self.lbl_audit.setStyleSheet("font-size: 10px; color: #334155;")
        vl.addWidget(self.lbl_audit)
        lay.addWidget(grp_view)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    # =========================================================================
    # PERSISTENCE & SELECTION
    # =========================================================================

    def load_from_doc(self) -> None:
        self._pending_transform_backup = None
        self._pending_transform_reg_id = ""
        self._set_transform_pending_ui(False)
        sess = self._get_session()
        if sess is None or sess.doc is None:
            self._regions = []
            self._sculpt_delta_mm = None
            self._refresh_list()
            return
        rm = sess.doc.relief_model if isinstance(sess.doc.relief_model, dict) else {}
        raw = rm.get("pro_depth_regions") or []
        self._regions = [ReliefRegionLayer.from_dict(r) for r in raw if isinstance(r, dict)]
        sec = rm.get("pro_depth_section_uv")
        if isinstance(sec, (list, tuple)) and len(sec) == 4:
            self._section_uv = (float(sec[0]), float(sec[1]), float(sec[2]), float(sec[3]))
        self._sculpt_delta_payload = rm.get("pro_depth_sculpt_delta_b64")
        self._sculpt_delta_mm = None  # Decoded lazily against active heightfield shape
        saved_backend = str(rm.get("pro_depth_backend") or "offline_poisson")
        bidx = self.combo_base_engine.findData(saved_backend)
        if bidx >= 0:
            self.combo_base_engine.blockSignals(True)
            self.combo_base_engine.setCurrentIndex(bidx)
            self.combo_base_engine.blockSignals(False)
        self._refresh_list()
        if self._canvas is not None and self._canvas.isVisible():
            self.refresh_live_canvas()

    def save_to_doc(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        if not isinstance(sess.doc.relief_model, dict):
            sess.doc.relief_model = {}
        sess.doc.relief_model["pro_depth_regions"] = [r.to_dict() for r in self._regions]
        sess.doc.relief_model["pro_depth_section_uv"] = list(self._section_uv)
        sess.doc.relief_model["pro_depth_backend"] = str(self.combo_base_engine.currentData() or "offline_poisson")
        enc = encode_sculpt_delta_b64(self._sculpt_delta_mm)
        if enc is not None:
            sess.doc.relief_model["pro_depth_sculpt_delta_b64"] = enc
        else:
            sess.doc.relief_model.pop("pro_depth_sculpt_delta_b64", None)
        sess.doc.is_dirty = True
        self.regions_changed.emit()

    def _selected_region(self) -> ReliefRegionLayer | None:
        row = self.list_regions.currentRow()
        if 0 <= row < len(self._regions):
            return self._regions[row]
        return None

    def _refresh_list(self) -> None:
        cur = self.list_regions.currentRow()
        self.list_regions.blockSignals(True)
        self.list_regions.clear()
        for r in self._regions:
            v = "👁" if r.visible else "🚫 HIDDEN"
            lk = " 🔒" if r.locked else ""
            item = QListWidgetItem(f"{v}{lk}  {r.name}")
            item.setData(Qt.ItemDataRole.UserRole, r.region_id)
            if not r.visible:
                item.setForeground(Qt.GlobalColor.gray)
            self.list_regions.addItem(item)
        self.list_regions.blockSignals(False)
        if self.list_regions.count() > 0:
            self.list_regions.setCurrentRow(max(0, min(cur, self.list_regions.count() - 1)))
            self._on_region_selected(self.list_regions.currentRow())

    def _on_region_selected(self, row: int) -> None:
        if not (0 <= row < len(self._regions)):
            return
        r = self._regions[row]
        if self._pending_transform_backup is not None and self._pending_transform_reg_id != r.region_id:
            self.apply_pending_transform()
        self._syncing = True
        try:
            self.txt_reg_name.setText(r.name)
            self.chk_reg_vis.setChecked(r.visible)
            self.chk_reg_lock.setChecked(r.locked)
            self.chk_reg_protect.setChecked(r.protect_adjacent)
            cidx = self.combo_combine.findData(getattr(r, "combine_mode", "blend"))
            if cidx >= 0:
                self.combo_combine.setCurrentIndex(cidx)
            self.spin_feather.setValue(r.feather_mm)
            self.spin_raise.setValue(r.raise_lower_mm)
            self.spin_flat_z.setValue(r.flatten_target_mm)
            self.spin_flat_blend.setValue(r.flatten_blend * 100.0)
            self.spin_dome.setValue(r.dome_height_mm)
            self.spin_smooth.setValue(r.smooth_strength * 100.0)
            self.spin_strands.setValue(r.hair_strands_mm)
            self._sync_numeric_bounds_from_region(r)
            self._apply_lock_ui_state(r.locked, r.visible)
        finally:
            self._syncing = False
        if self._canvas is not None:
            self._canvas.set_regions(self._regions, r.region_id, self._section_uv)

    def _apply_lock_ui_state(self, locked: bool, visible: bool = True) -> None:
        editable = (not locked) and bool(visible)
        for w in (
            self.txt_reg_name, self.combo_combine, self.spin_feather, self.spin_raise, self.spin_flat_z,
            self.spin_flat_blend, self.spin_dome, self.spin_smooth, self.spin_strands,
            self.btn_apply_reg, self.btn_sub_reg,
            self.spin_pos_x, self.spin_pos_y, self.spin_size_w, self.spin_size_h,
            self.chk_keep_aspect, self.btn_add_vertex, self.btn_rem_vertex,
        ):
            w.setEnabled(editable)

    def _current_relief_wh_mm(self) -> tuple[float, float]:
        if self._last_composed is not None:
            return float(self._last_composed["width_mm"]), float(self._last_composed["height_mm"])
        if self._canvas is not None:
            return float(self._canvas._width_mm), float(self._canvas._height_mm)
        return 260.0, 260.0

    def _sync_numeric_bounds_from_region(self, r: ReliefRegionLayer) -> None:
        if len(r.polygon_uv) < 3:
            return
        w_mm, h_mm = self._current_relief_wh_mm()
        us = [p[0] for p in r.polygon_uv]
        vs = [p[1] for p in r.polygon_uv]
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        cx_mm = ((u0 + u1) * 0.5) * w_mm
        cy_mm = ((v0 + v1) * 0.5) * h_mm
        rw_mm = max(0.5, (u1 - u0) * w_mm)
        rh_mm = max(0.5, (v1 - v0) * h_mm)
        for sp, val in (
            (self.spin_pos_x, cx_mm),
            (self.spin_pos_y, cy_mm),
            (self.spin_size_w, rw_mm),
            (self.spin_size_h, rh_mm),
        ):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)

    # =========================================================================
    # INSTANT VISIBILITY & LOCKING (IMMEDIATE 3D PREVIEW UPDATE!)
    # =========================================================================

    def _on_vis_checkbox_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None:
            return
        if self._pending_transform_backup is not None:
            self.apply_pending_transform()
        self._push_undo()
        r.visible = bool(checked)
        self._apply_lock_ui_state(r.locked, r.visible)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    def _on_toggle_selected_visibility(self) -> None:
        r = self._selected_region()
        if r is None:
            return
        self.chk_reg_vis.setChecked(not r.visible)

    def _on_lock_checkbox_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None:
            return
        if self._pending_transform_backup is not None:
            self.apply_pending_transform()
        self._push_undo()
        r.locked = bool(checked)
        self._apply_lock_ui_state(r.locked, r.visible)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    # =========================================================================
    # INTERACTIVE CANVAS SELECTION, LIVE PREVIEW, TRANSFORMS & BEFORE/AFTER
    # =========================================================================

    def set_canvas_view_mode(self, mode: str) -> None:
        m = mode if mode in ("source", "clay", "overlay") else "overlay"
        for btn, key in (
            (self.btn_view_source, "source"),
            (self.btn_view_clay, "clay"),
            (self.btn_view_overlay, "overlay"),
        ):
            btn.blockSignals(True)
            btn.setChecked(key == m)
            btn.blockSignals(False)
        if self._canvas is not None:
            self._canvas.set_view_mode(m)

    def _on_show_mask_toggled(self, checked: bool) -> None:
        if self._canvas is not None:
            self._canvas.set_show_mask_outline(bool(checked))

    def _on_before_after_toggled(self, checked: bool) -> None:
        if self._canvas is not None:
            self._canvas.set_before_mode_active(bool(checked))
        self.refresh_live_canvas()

    def _schedule_live_preview(self, *, immediate: bool = False) -> None:
        self._preview_seq += 1
        if self._canvas is not None:
            self._canvas.set_updating_preview(True)
        if immediate:
            self._live_preview_timer.stop()
            self._run_scheduled_live_preview()
        else:
            self._live_preview_timer.start(40)

    def _run_scheduled_live_preview(self) -> None:
        seq = self._preview_seq
        self.refresh_live_canvas()
        if seq == self._preview_seq and self._canvas is not None:
            self._canvas.set_updating_preview(False)

    def _on_show_all_outlines_toggled(self, checked: bool) -> None:
        if self._canvas is not None:
            self._canvas.set_show_all_outlines(bool(checked))

    def _on_canvas_region_selected(self, region_id: str) -> None:
        for i, r in enumerate(self._regions):
            if r.region_id == region_id:
                self.list_regions.setCurrentRow(i)
                break

    def _set_transform_pending_ui(self, pending: bool) -> None:
        self.btn_apply_tx.setEnabled(pending)
        self.btn_cancel_tx.setEnabled(pending)
        if self._canvas is not None:
            self._canvas.set_transform_pending(pending)

    def _begin_transform_if_needed(self, reg: ReliefRegionLayer) -> None:
        if self._pending_transform_backup is not None and self._pending_transform_reg_id == reg.region_id:
            return
        if self._pending_transform_backup is not None:
            self.apply_pending_transform()
        self._pending_transform_reg_id = reg.region_id
        self._pending_transform_backup = copy.deepcopy(reg.to_dict())
        self._set_transform_pending_ui(True)

    def _on_canvas_transform_started(self, region_id: str) -> None:
        for r in self._regions:
            if r.region_id == region_id and not r.locked and r.visible:
                self._begin_transform_if_needed(r)
                break

    def _on_canvas_geometry_changed(self, region_id: str) -> None:
        for r in self._regions:
            if r.region_id == region_id:
                self._sync_numeric_bounds_from_region(r)
                self._schedule_live_preview(immediate=True)
                break

    def _on_live_setting_changed(self) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None or r.locked or not r.visible:
            return
        self._begin_transform_if_needed(r)
        r.combine_mode = str(self.combo_combine.currentData() or "blend")
        r.feather_mm = float(self.spin_feather.value())
        r.raise_lower_mm = float(self.spin_raise.value())
        r.flatten_target_mm = float(self.spin_flat_z.value())
        r.flatten_blend = float(self.spin_flat_blend.value()) / 100.0
        r.dome_height_mm = float(self.spin_dome.value())
        r.smooth_strength = float(self.spin_smooth.value()) / 100.0
        r.hair_strands_mm = float(self.spin_strands.value())
        self._schedule_live_preview(immediate=True)

    def _restore_region_from_dict(self, reg: ReliefRegionLayer, data: dict[str, Any]) -> None:
        restored = ReliefRegionLayer.from_dict(copy.deepcopy(data))
        for k in ReliefRegionLayer.__dataclass_fields__:
            setattr(reg, k, getattr(restored, k))

    def apply_pending_transform(self) -> None:
        if self._pending_transform_backup is None:
            return
        reg = next((r for r in self._regions if r.region_id == self._pending_transform_reg_id), None)
        backup_dict = self._pending_transform_backup
        self._pending_transform_backup = None
        self._pending_transform_reg_id = ""
        self._set_transform_pending_ui(False)
        if reg is None:
            return
        new_dict = copy.deepcopy(reg.to_dict())
        # Snapshot pre-edit state onto MainWindow's Undo stack so Undo reverts cleanly!
        self._restore_region_from_dict(reg, backup_dict)
        self.save_to_doc()
        self._push_undo()
        # Now apply committed edit
        self._restore_region_from_dict(reg, new_dict)
        self.save_to_doc()
        self._sync_numeric_bounds_from_region(reg)
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Committed changes to '{reg.name}'.")

    def cancel_pending_transform(self) -> None:
        if self._pending_transform_backup is None:
            return
        reg = next((r for r in self._regions if r.region_id == self._pending_transform_reg_id), None)
        backup_dict = self._pending_transform_backup
        self._pending_transform_backup = None
        self._pending_transform_reg_id = ""
        self._set_transform_pending_ui(False)
        if reg is not None:
            self._restore_region_from_dict(reg, backup_dict)
            self._on_region_selected(self.list_regions.currentRow())
            self.lbl_audit.setText(f"Cancelled edits on '{reg.name}' — previous geometry restored.")
        self.refresh_live_canvas()

    def _on_numeric_transform_changed(self, which: str) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None or r.locked or not r.visible or len(r.polygon_uv) < 3:
            return
        self._begin_transform_if_needed(r)
        w_mm, h_mm = self._current_relief_wh_mm()
        us = [p[0] for p in r.polygon_uv]
        vs = [p[1] for p in r.polygon_uv]
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        cur_w_mm = max(0.5, (u1 - u0) * w_mm)
        cur_h_mm = max(0.5, (v1 - v0) * h_mm)

        new_cx = float(self.spin_pos_x.value())
        new_cy = float(self.spin_pos_y.value())
        new_w = float(self.spin_size_w.value())
        new_h = float(self.spin_size_h.value())

        if self.chk_keep_aspect.isChecked():
            if which == "w" and cur_w_mm > 1e-4:
                new_h = max(2.0, cur_h_mm * (new_w / cur_w_mm))
                self.spin_size_h.blockSignals(True)
                self.spin_size_h.setValue(new_h)
                self.spin_size_h.blockSignals(False)
            elif which == "h" and cur_h_mm > 1e-4:
                new_w = max(2.0, cur_w_mm * (new_h / cur_h_mm))
                self.spin_size_w.blockSignals(True)
                self.spin_size_w.setValue(new_w)
                self.spin_size_w.blockSignals(False)

        nu0 = max(0.0, min(1.0 - 0.008, (new_cx - new_w * 0.5) / w_mm))
        nu1 = max(nu0 + 0.008, min(1.0, (new_cx + new_w * 0.5) / w_mm))
        nv0 = max(0.0, min(1.0 - 0.008, (new_cy - new_h * 0.5) / h_mm))
        nv1 = max(nv0 + 0.008, min(1.0, (new_cy + new_h * 0.5) / h_mm))

        ow = max(1e-4, u1 - u0)
        oh = max(1e-4, v1 - v0)

        def _remap(pts: list[list[float]]) -> list[list[float]]:
            return [
                [round(nu0 + ((pu - u0) / ow) * (nu1 - nu0), 4), round(nv0 + ((pv - v0) / oh) * (nv1 - nv0), 4)]
                for pu, pv in pts
            ]

        r.polygon_uv = _remap(r.polygon_uv)
        r.subtract_polygons_uv = [_remap(sp) for sp in r.subtract_polygons_uv]
        self._schedule_live_preview(immediate=True)

    def _on_canvas_vertex_added(self, region_id: str, insert_idx: int, u: float, v: float) -> None:
        reg = next((r for r in self._regions if r.region_id == region_id), None)
        if reg is None or reg.locked or not reg.visible:
            return
        self._begin_transform_if_needed(reg)
        idx = max(0, min(len(reg.polygon_uv), int(insert_idx)))
        reg.polygon_uv.insert(idx, [round(u, 4), round(v, 4)])
        self._sync_numeric_bounds_from_region(reg)
        if self._canvas is not None:
            self._canvas.set_regions(self._regions, reg.region_id, self._section_uv)
        self.lbl_audit.setText(f"Added vertex to '{reg.name}' ({len(reg.polygon_uv)} pts) — press Apply or Enter.")

    def _on_canvas_vertex_removed(self, region_id: str, vidx: int) -> None:
        reg = next((r for r in self._regions if r.region_id == region_id), None)
        if reg is None or reg.locked or not reg.visible or len(reg.polygon_uv) <= 3:
            return
        if not (0 <= vidx < len(reg.polygon_uv)):
            return
        self._begin_transform_if_needed(reg)
        reg.polygon_uv.pop(vidx)
        self._sync_numeric_bounds_from_region(reg)
        if self._canvas is not None:
            self._canvas.set_regions(self._regions, reg.region_id, self._section_uv)
        self.lbl_audit.setText(f"Removed vertex from '{reg.name}' ({len(reg.polygon_uv)} pts) — press Apply or Enter.")

    def _on_add_vertex_btn(self) -> None:
        r = self._selected_region()
        if r is None or r.locked or not r.visible or len(r.polygon_uv) < 3:
            return
        # Insert midpoint on longest edge
        n = len(r.polygon_uv)
        best_i, best_d = 0, -1.0
        for i in range(n):
            u1, v1 = r.polygon_uv[i]
            u2, v2 = r.polygon_uv[(i + 1) % n]
            d = (u2 - u1) ** 2 + (v2 - v1) ** 2
            if d > best_d:
                best_d = d
                best_i = i
        u1, v1 = r.polygon_uv[best_i]
        u2, v2 = r.polygon_uv[(best_i + 1) % n]
        self._on_canvas_vertex_added(r.region_id, best_i + 1, (u1 + u2) * 0.5, (v1 + v2) * 0.5)

    def _on_remove_vertex_btn(self) -> None:
        r = self._selected_region()
        if r is None or r.locked or not r.visible or len(r.polygon_uv) <= 3:
            return
        vidx = self._canvas._selected_vertex_idx if self._canvas is not None else -1
        if not (0 <= vidx < len(r.polygon_uv)):
            vidx = len(r.polygon_uv) - 1
        self._on_canvas_vertex_removed(r.region_id, vidx)

    # =========================================================================
    # COPY / PASTE (WHOLE REGION & SINGLE POINT/NODE), MIRROR, MAGIC WAND & RIGHT-CLICK MENU
    # =========================================================================

    def copy_selected(self) -> bool:
        """Copy selected vertex point if a node is active, else copy the selected region."""
        r = self._selected_region()
        if r is None:
            return False
        vidx = self._canvas._selected_vertex_idx if self._canvas is not None else -1
        if 0 <= vidx < len(r.polygon_uv):
            return self.copy_vertex(vidx)
        return self.copy_region()

    def copy_vertex(self, vidx: int) -> bool:
        r = self._selected_region()
        if r is None or not (0 <= vidx < len(r.polygon_uv)):
            return False
        self._clipboard_point_uv = list(r.polygon_uv[vidx])
        self._clipboard_kind = "point"
        self.lbl_audit.setText(f"Copied point #{vidx + 1} from '{r.name}'. Press Paste (Cmd+V) to insert.")
        return True

    def copy_region(self) -> bool:
        r = self._selected_region()
        if r is None:
            return False
        self._clipboard_region = copy.deepcopy(r.to_dict())
        self._clipboard_kind = "region"
        self.lbl_audit.setText(f"Copied region '{r.name}'. Press Paste (Cmd+V) or Right-Click -> Paste Here.")
        return True

    def paste_clipboard(self, target_uv: tuple[float, float] | None = None) -> bool:
        uv = target_uv if isinstance(target_uv, (tuple, list)) and len(target_uv) == 2 else None
        if self._clipboard_kind == "point" and self._clipboard_point_uv is not None:
            return self.paste_vertex(target_uv=uv)
        if self._clipboard_region is not None:
            return self.paste_region(target_uv=uv, mirror_h=False)
        self.lbl_audit.setText("Clipboard is empty — copy a region or point first (Cmd+C).")
        return False

    def paste_vertex(self, insert_after_idx: int | None = None, target_uv: tuple[float, float] | None = None) -> bool:
        r = self._selected_region()
        if r is None or r.locked or not r.visible or self._clipboard_point_uv is None:
            return False
        if insert_after_idx is None:
            vidx = self._canvas._selected_vertex_idx if self._canvas is not None else -1
            insert_after_idx = vidx if 0 <= vidx < len(r.polygon_uv) else (len(r.polygon_uv) - 1)
        if target_uv is not None:
            nu, nv = float(target_uv[0]), float(target_uv[1])
        else:
            # Slight +0.008 UV nudge so the pasted node is immediately distinct and grabbable!
            nu = min(0.995, float(self._clipboard_point_uv[0]) + 0.008)
            nv = min(0.995, float(self._clipboard_point_uv[1]) + 0.008)
        self._push_undo()
        ins = min(len(r.polygon_uv), insert_after_idx + 1)
        r.polygon_uv.insert(ins, [round(nu, 4), round(nv, 4)])
        self.save_to_doc()
        self._sync_numeric_bounds_from_region(r)
        if self._canvas is not None:
            self._canvas._selected_vertex_idx = ins
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Pasted point into '{r.name}' ({len(r.polygon_uv)} pts).")
        return True

    def paste_region(
        self,
        target_uv: tuple[float, float] | None = None,
        *,
        mirror_h: bool = False,
        source_dict: dict[str, Any] | None = None,
    ) -> ReliefRegionLayer | None:
        src = source_dict if source_dict is not None else self._clipboard_region
        if src is None:
            return None
        if self._pending_transform_backup is not None:
            self.apply_pending_transform()
        self._push_undo()
        data = copy.deepcopy(src)
        data.pop("region_id", None)
        base_name = str(data.get("name", "Region")).strip()
        suffix = " (Mirrored)" if mirror_h else " Copy"
        data["name"] = f"{base_name}{suffix}"
        data["locked"] = False
        data["visible"] = True
        reg = ReliefRegionLayer.from_dict(data)

        if len(reg.polygon_uv) >= 3:
            us = [p[0] for p in reg.polygon_uv]
            vs = [p[1] for p in reg.polygon_uv]
            cu, cv_ = (min(us) + max(us)) * 0.5, (min(vs) + max(vs)) * 0.5
            if mirror_h:
                # Mirror horizontally across image centerline (0.5) for instant Left <-> Right symmetry!
                reg.polygon_uv = [[round(max(0.0, min(1.0, 1.0 - p[0])), 4), p[1]] for p in reg.polygon_uv]
                reg.subtract_polygons_uv = [
                    [[round(max(0.0, min(1.0, 1.0 - p[0])), 4), p[1]] for p in sp]
                    for sp in reg.subtract_polygons_uv
                ]
            elif target_uv is not None:
                du = float(target_uv[0]) - cu
                dv = float(target_uv[1]) - cv_
                du = max(-min(us), min(1.0 - max(us), du))
                dv = max(-min(vs), min(1.0 - max(vs), dv))
                reg.polygon_uv = [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in reg.polygon_uv]
                reg.subtract_polygons_uv = [
                    [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in sp] for sp in reg.subtract_polygons_uv
                ]
            else:
                du = min(0.025, 1.0 - max(us))
                dv = min(0.025, 1.0 - max(vs))
                reg.polygon_uv = [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in reg.polygon_uv]
                reg.subtract_polygons_uv = [
                    [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in sp] for sp in reg.subtract_polygons_uv
                ]

        self._regions.append(reg)
        self.save_to_doc()
        self._refresh_list()
        self.list_regions.setCurrentRow(len(self._regions) - 1)
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Pasted '{reg.name}'.")
        return reg

    def duplicate_selected_region(self) -> ReliefRegionLayer | None:
        r = self._selected_region()
        if r is None:
            return None
        return self.paste_region(source_dict=r.to_dict(), mirror_h=False)

    def duplicate_mirrored_h(self) -> ReliefRegionLayer | None:
        r = self._selected_region()
        if r is None:
            return None
        return self.paste_region(source_dict=r.to_dict(), mirror_h=True)

    def _on_wand_clicked(self, u: float, v: float) -> None:
        if self._last_composed is None:
            self.compute_composited_relief()
        comp = self._last_composed
        if comp is None or comp.get("orig_rgb") is None:
            self.lbl_audit.setText("Magic Wand needs a loaded relief source image.")
            return
        poly = magic_wand_polygon_from_rgb(
            comp["orig_rgb"],
            u,
            v,
            fg_mask=comp.get("fg_mask"),
            tolerance=28.0,
        )
        if len(poly) < 3:
            self.lbl_audit.setText("Magic Wand: clicked outside artwork or region too small. Try clicking directly on a colored area.")
            return
        reg = self.add_region_from_polygon_uv(poly, f"Wand Region {len(self._regions) + 1}")
        if self._canvas is not None:
            self._canvas.set_mode("select")
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Magic Wand created '{reg.name}' ({len(poly)} editable points).")

    def build_context_menu(self, hit_info: dict[str, Any]) -> QMenu:
        """Build context-aware Right-Click menu for Vertex, Edge, Region, or Empty Canvas."""
        menu = QMenu(self)
        uv = hit_info.get("uv")
        vidx = int(hit_info.get("vertex_idx", -1))
        edge_hit = hit_info.get("edge_hit")
        r = self._selected_region()
        has_reg_hit = bool(hit_info.get("region_id")) and r is not None

        if vidx >= 0 and r is not None:
            a_cp = menu.addAction(f"Copy Point #{vidx + 1}")
            a_cp.triggered.connect(lambda: self.copy_vertex(vidx))
            a_pp = menu.addAction("Paste Point Here")
            a_pp.setEnabled(self._clipboard_point_uv is not None and not r.locked and r.visible)
            a_pp.triggered.connect(lambda: self.paste_vertex(insert_after_idx=vidx))
            a_dp = menu.addAction(f"Delete Point #{vidx + 1}")
            a_dp.setEnabled(not r.locked and r.visible and len(r.polygon_uv) > 3)
            a_dp.triggered.connect(lambda: self._on_canvas_vertex_removed(r.region_id, vidx))
            menu.addSeparator()

        if edge_hit is not None and r is not None and not r.locked and r.visible:
            ins_idx, (nu, nv) = edge_hit
            a_ins = menu.addAction("Insert Point on Edge")
            a_ins.triggered.connect(lambda: self._on_canvas_vertex_added(r.region_id, ins_idx, nu, nv))
            menu.addSeparator()

        if has_reg_hit and r is not None:
            a_cr = menu.addAction(f"Copy Region '{r.name}' (Cmd+C)")
            a_cr.triggered.connect(self.copy_region)
            a_pr = menu.addAction("Paste Region (Cmd+V)")
            a_pr.setEnabled(self._clipboard_region is not None)
            a_pr.triggered.connect(lambda: self.paste_region(target_uv=uv))
            a_dup = menu.addAction("Duplicate Region (Cmd+D)")
            a_dup.triggered.connect(self.duplicate_selected_region)
            a_mir = menu.addAction("Duplicate & Mirror Horizontal")
            a_mir.triggered.connect(self.duplicate_mirrored_h)
            menu.addSeparator()
            a_vis = menu.addAction("Hide Region" if r.visible else "Show Region")
            a_vis.triggered.connect(self._on_toggle_selected_visibility)
            a_lck = menu.addAction("Unlock Region" if r.locked else "Lock Region")
            a_lck.triggered.connect(lambda: self.chk_reg_lock.setChecked(not r.locked))
            a_sub = menu.addAction("Subtract Area from Region...")
            a_sub.setEnabled(not r.locked and r.visible)
            a_sub.triggered.connect(lambda: self.start_canvas_mode("subtract"))
            menu.addSeparator()
            a_del = menu.addAction(f"Delete '{r.name}'")
            a_del.triggered.connect(self._delete_selected)
        else:
            a_ph = menu.addAction("Paste Region Here")
            a_ph.setEnabled(self._clipboard_region is not None)
            a_ph.triggered.connect(lambda: self.paste_region(target_uv=uv))
            if self._clipboard_point_uv is not None and r is not None and not r.locked and r.visible:
                a_pp2 = menu.addAction("Paste Copied Point Here")
                a_pp2.triggered.connect(lambda: self.paste_vertex(target_uv=uv))
            menu.addSeparator()
            a_wand = menu.addAction("Magic Wand (Auto-Mask Color)")
            a_wand.triggered.connect(lambda: self.start_canvas_mode("wand"))
            a_fit = menu.addAction("Fit View")
            if self._canvas is not None:
                a_fit.triggered.connect(self._canvas.fit_content)
            a_all = menu.addAction("Show All Region Outlines")
            a_all.setCheckable(True)
            a_all.setChecked(self.chk_show_all_outlines.isChecked())
            a_all.toggled.connect(self.chk_show_all_outlines.setChecked)

        return menu

    def _on_canvas_context_menu(self, global_pos: Any, hit_info: dict[str, Any]) -> None:
        menu = self.build_context_menu(hit_info)
        menu.exec(global_pos)

    def open_live_sculpt_canvas(self) -> None:
        self.show_sculpt_canvas_requested.emit()
        self.refresh_live_canvas()

    def start_canvas_mode(self, mode: str) -> None:
        if self._pending_transform_backup is not None and mode != "select":
            self.apply_pending_transform()
        if mode == "subtract":
            r = self._selected_region()
            if r is None:
                self.lbl_audit.setText("Select a region first before using Subtract Area.")
                return
            if r.locked:
                self.lbl_audit.setText(f"Region '{r.name}' is LOCKED — unlock it before editing.")
                return
            if not r.visible:
                self.lbl_audit.setText(f"Region '{r.name}' is HIDDEN — show it before editing.")
                return
        if mode == "select":
            self._on_canvas_mode_reset()
        self.open_live_sculpt_canvas()
        if self._canvas is not None:
            self._canvas.set_mode(mode)

    def _on_brush_mode_changed(self) -> None:
        mode = str(self.combo_brush_mode.currentData() or "select")
        if self._pending_transform_backup is not None and mode.startswith("brush_"):
            self.apply_pending_transform()
        if mode.startswith("brush_"):
            self.open_live_sculpt_canvas()
        if self._canvas is not None:
            self._canvas.brush_diameter_mm = float(self.spin_brush_dia.value())
            self._canvas.set_mode(mode)

    def _on_brush_params_changed(self) -> None:
        if self._canvas is not None:
            self._canvas.brush_diameter_mm = float(self.spin_brush_dia.value())
            self._canvas.update()

    def _apply_fine_detail_preset(self) -> None:
        self.spin_brush_dia.setValue(3.0)
        self.spin_brush_str.setValue(0.08)
        self.spin_brush_soft.setValue(80.0)
        idx = self.combo_brush_mode.findData("brush_raise")
        if idx >= 0:
            self.combo_brush_mode.setCurrentIndex(idx)

    def _on_overlay_changed(self, val: int) -> None:
        if self._canvas is not None:
            self._canvas.set_overlay_opacity(float(val) / 100.0)

    def _on_canvas_polygon_completed(self, mode: str, poly_uv: list[list[float]]) -> None:
        if len(poly_uv) < 3:
            self.lbl_audit.setText("Drawing cancelled: need at least 3 points to form a closed region.")
            return
        if mode == "subtract":
            if self.subtract_polygon_from_selected(poly_uv):
                self.lbl_audit.setText("Subtracted area from selected region.")
                self.refresh_live_canvas()
        else:
            reg = self.add_region_from_polygon_uv(poly_uv)
            self.lbl_audit.setText(f"Created region '{reg.name}' ({len(poly_uv)} points).")
            self.refresh_live_canvas()

    def _on_canvas_mode_reset(self) -> None:
        self.combo_brush_mode.blockSignals(True)
        self.combo_brush_mode.setCurrentIndex(0)
        self.combo_brush_mode.blockSignals(False)

    def _on_brush_stroke_started(self) -> None:
        r = self._selected_region()
        if r is not None and r.locked:
            self.lbl_audit.setText(f"Blocked: '{r.name}' is LOCKED.")
            return
        self._push_undo()
        self._flatten_stroke_ref_mm = None
        self._last_brush_uv: tuple[float, float] | None = None

    def _on_brush_dab(self, u: float, v: float) -> None:
        if self._last_composed is None:
            self.compute_composited_relief()
        comp = self._last_composed
        if comp is None:
            return
        r = self._selected_region()
        if r is not None and r.locked:
            return
        mode = str(self.combo_brush_mode.currentData() or "select")
        if not mode.startswith("brush_"):
            return
        bkind = mode.replace("brush_", "")
        # ZBrush-style Sculpting Modifier Keys (#20): Shift = temporary Smooth, Option/Alt = invert Raise <-> Lower
        from PySide6.QtWidgets import QApplication
        mods = QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier:
            bkind = "smooth"
        elif mods & Qt.KeyboardModifier.AltModifier:
            if bkind == "raise":
                bkind = "lower"
            elif bkind == "lower":
                bkind = "raise"
        z_cur = comp["z_mm"]
        if self._sculpt_delta_mm is None or self._sculpt_delta_mm.shape != z_cur.shape:
            self._sculpt_delta_mm = np.zeros_like(z_cur, dtype=np.float32)

        constrain = comp["region_masks"].get(r.region_id) if (r is not None and r.visible) else None
        locked_mask = comp.get("locked_mask")
        if bkind == "flatten" and self._flatten_stroke_ref_mm is None:
            h, w = z_cur.shape
            self._flatten_stroke_ref_mm = float(z_cur[int(np.clip(round(v * (h - 1)), 0, h - 1)), int(np.clip(round(u * (w - 1)), 0, w - 1))])

        prev_uv = getattr(self, "_last_brush_uv", None)
        du = (u - prev_uv[0]) if prev_uv is not None else 0.0
        dv = (v - prev_uv[1]) if prev_uv is not None else 0.0
        self._last_brush_uv = (u, v)

        self._sculpt_delta_mm = apply_local_sculpt_brush(
            self._sculpt_delta_mm,
            z_cur,
            u=u,
            v=v,
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            mode=bkind,
            diameter_mm=float(self.spin_brush_dia.value()),
            strength=float(self.spin_brush_str.value()),
            softness=float(self.spin_brush_soft.value()) / 100.0,
            fg_mask=comp["fg_mask"],
            constrain_mask=constrain,
            locked_mask=locked_mask,
            flatten_ref_mm=self._flatten_stroke_ref_mm,
            drag_du=du,
            drag_dv=dv,
        )
        self.refresh_live_canvas()

    def _on_brush_stroke_finished(self) -> None:
        self._flatten_stroke_ref_mm = None
        self._last_brush_uv = None
        self.save_to_doc()

    # =========================================================================
    # REGION CRUD
    # =========================================================================

    def add_region_from_polygon_uv(self, poly_uv: list[list[float]], name: str = "") -> ReliefRegionLayer:
        self._push_undo()
        reg = ReliefRegionLayer(
            name=name or f"Region {len(self._regions) + 1}",
            polygon_uv=poly_uv,
        )
        self._regions.append(reg)
        self.save_to_doc()
        self._refresh_list()
        self.list_regions.setCurrentRow(len(self._regions) - 1)
        return reg

    def subtract_polygon_from_selected(self, poly_uv: list[list[float]]) -> bool:
        r = self._selected_region()
        if r is None or r.locked:
            return False
        self._push_undo()
        r.subtract_polygons_uv.append(poly_uv)
        self.save_to_doc()
        return True

    def _on_apply_region_edits(self) -> None:
        r = self._selected_region()
        if r is None or r.locked:
            return
        if self._pending_transform_backup is not None and self._pending_transform_reg_id == r.region_id:
            r.name = self.txt_reg_name.text().strip() or r.name
            r.protect_adjacent = self.chk_reg_protect.isChecked()
            self.apply_pending_transform()
            self._refresh_list()
            return
        self._push_undo()
        r.name = self.txt_reg_name.text().strip() or r.name
        r.visible = self.chk_reg_vis.isChecked()
        r.combine_mode = str(self.combo_combine.currentData() or "blend")
        r.locked = self.chk_reg_lock.isChecked()
        r.protect_adjacent = self.chk_reg_protect.isChecked()
        r.feather_mm = float(self.spin_feather.value())
        r.raise_lower_mm = float(self.spin_raise.value())
        r.flatten_target_mm = float(self.spin_flat_z.value())
        r.flatten_blend = float(self.spin_flat_blend.value()) / 100.0
        r.dome_height_mm = float(self.spin_dome.value())
        r.smooth_strength = float(self.spin_smooth.value()) / 100.0
        r.hair_strands_mm = float(self.spin_strands.value())
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    def _reorder_selected(self, delta: int) -> None:
        row = self.list_regions.currentRow()
        nxt = row + delta
        if not (0 <= row < len(self._regions)) or not (0 <= nxt < len(self._regions)):
            return
        self._push_undo()
        self._regions[row], self._regions[nxt] = self._regions[nxt], self._regions[row]
        self.save_to_doc()
        self._refresh_list()
        self.list_regions.setCurrentRow(nxt)
        self.refresh_live_canvas()

    def _delete_selected(self) -> None:
        row = self.list_regions.currentRow()
        if not (0 <= row < len(self._regions)) or self._regions[row].locked:
            return
        self._push_undo()
        self._regions.pop(row)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    # =========================================================================
    # COMPOSITING, LIVE CANVAS RENDER & AUDITED PARITY EXPORT
    # =========================================================================

    def _on_base_engine_changed(self) -> None:
        self._base_cache.clear()
        self.save_to_doc()
        self.refresh_live_canvas()

    def compute_composited_relief(self) -> dict[str, Any] | None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        from cnc_vector_studio.relief.pro_depth_studio import (
            ProDepthParams,
            check_onnx_backend_status,
            compute_base_depth_components,
            shape_depth_map_realtime,
        )

        trial_z = max(0.5, float(self._get_trial_depth() or 4.0))
        orig_rgb = sess._load_pro_depth_face_rgb("front")
        rso = (sess.doc.relief_model or {}).get("relief_source_only") if isinstance(sess.doc.relief_model, dict) else {}
        w_mm = float((rso or {}).get("placed_width_mm") or sess.doc.physical_width_mm)
        h_mm = float((rso or {}).get("placed_height_mm") or sess.doc.physical_height_mm)

        req_backend = str(self.combo_base_engine.currentData() or "offline_poisson")
        if req_backend == "depth_anything_v2_onnx" and not check_onnx_backend_status().get("model_ready"):
            req_backend = "offline_poisson"

        ckey = (orig_rgb.shape, round(trial_z, 2), round(w_mm, 1), round(h_mm, 1), req_backend)
        if self._base_cache.get("key") != ckey:
            fg_mask = compute_foreground_mask_from_rgba(orig_rgb)
            params = ProDepthParams(
                face="front",
                backend=req_backend,
                relief_depth_mm=trial_z,
                fine_detail=0.20,
                smoothing=0.38,
            )
            base_comp = compute_base_depth_components(orig_rgb, backend=req_backend)
            shaped = shape_depth_map_realtime(base_comp, params, w_mm, h_mm)
            base_z_mm = (shaped["depth_u16"].astype(np.float32) / 65535.0) * trial_z
            self._base_cache = {
                "key": ckey,
                "base_z_mm": base_z_mm,
                "fg_mask": fg_mask,
                "used_backend": str(base_comp.get("used_backend", req_backend)),
            }

        base_z_mm = self._base_cache["base_z_mm"]
        fg_mask = self._base_cache["fg_mask"]
        if self._sculpt_delta_mm is None:
            payload = getattr(self, "_sculpt_delta_payload", None)
            self._sculpt_delta_mm = decode_sculpt_delta_b64(payload, base_z_mm.shape[:2])

        # Support live Before / After toggle without altering saved regions
        active_regions = self._regions
        if getattr(self, "btn_before_after", None) is not None and self.btn_before_after.isChecked():
            sel_r = self._selected_region()
            if sel_r is not None:
                active_regions = []
                for r in self._regions:
                    if r.region_id == sel_r.region_id:
                        if self._pending_transform_backup is not None and self._pending_transform_reg_id == r.region_id:
                            active_regions.append(ReliefRegionLayer.from_dict(copy.deepcopy(self._pending_transform_backup)))
                        else:
                            rc = ReliefRegionLayer.from_dict(copy.deepcopy(r.to_dict()))
                            rc.visible = False
                            active_regions.append(rc)
                    else:
                        active_regions.append(r)

        comp = compose_region_relief_mm(
            base_z_mm,
            active_regions,
            width_mm=w_mm,
            height_mm=h_mm,
            max_z_mm=trial_z,
            fg_mask=fg_mask,
            orig_rgb=orig_rgb,
            calm_dark_seams=True,
            sculpt_delta_mm=self._sculpt_delta_mm,
        )
        ball_dia = float(self.combo_ball_bit.currentData() or 1.5)
        apply_polish = self.chk_ball_polish.isChecked()
        carv = analyze_and_polish_ball_nose_mm(
            comp["z_mm"],
            comp["fg_mask"],
            comp["px_mm"],
            ball_diameter_mm=ball_dia,
            apply_polish=apply_polish,
        )
        if apply_polish:
            comp["z_mm"] = carv["z_polished_mm"]
        comp["ball_nose"] = {k: v for k, v in carv.items() if not isinstance(v, np.ndarray)}
        comp["used_backend"] = self._base_cache.get("used_backend", req_backend)
        comp["width_mm"] = w_mm
        comp["height_mm"] = h_mm
        comp["max_z_mm"] = trial_z
        comp["orig_rgb"] = orig_rgb
        self._last_composed = comp
        eng_tag = "AI-16bit" if comp["used_backend"] == "depth_anything_v2_onnx" else "Poisson"
        self.lbl_audit.setText(
            f"[{eng_tag}] Ball {ball_dia:.1f}mm: {carv['uncarvable_crevice_pct']:.1f}% tight crevices "
            f"(max {carv['max_lost_detail_mm']:.2f}mm) | {comp['audit']['summary']}"
        )
        return comp

    def refresh_live_canvas(self) -> None:
        comp = self.compute_composited_relief()
        if not comp or self._canvas is None:
            return
        exag = float(self.combo_z_exag.currentData() or 1.0)
        lmode = str(self.combo_light.currentData() or "left")
        rel_rgb = render_interactive_relief_rgb(
            comp["z_mm"],
            comp["fg_mask"],
            width_mm=comp["width_mm"],
            light_mode=lmode,
            viewer_z_exaggeration=exag,
        )
        self._canvas.set_images(
            rel_rgb,
            comp["orig_rgb"],
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            viewer_z_exag=exag,
        )
        sel = self._selected_region()
        self._canvas.set_regions(self._regions, sel.region_id if sel else "", self._section_uv)

    def update_cursor_height_uv(self, u: float, v: float) -> None:
        if not self._last_composed:
            return
        z_mm = self._last_composed["z_mm"]
        h, w = z_mm.shape
        ix = max(0, min(w - 1, int(round(u * (w - 1)))))
        iy = max(0, min(h - 1, int(round(v * (h - 1)))))
        zv = float(z_mm[iy, ix])
        xm = u * float(self._last_composed["width_mm"])
        ym = (1.0 - v) * float(self._last_composed["height_mm"])
        txt = f"X {xm:.1f}, Y {ym:.1f} mm | Physical Z: {zv:.2f} mm"
        self.lbl_cursor_z.setText(f"Cursor: {txt}")
        if self._canvas is not None:
            self._canvas.set_cursor_z_text(txt)

    def render_and_show_raking_preview(self) -> None:
        comp = self.compute_composited_relief()
        if not comp:
            return
        exag = float(self.combo_z_exag.currentData() or 1.0)
        palette = [(0, 215, 255), (80, 220, 100), (255, 160, 40), (220, 120, 255)]
        outlines = [
            (r.name, r.polygon_uv, palette[i % len(palette)])
            for i, r in enumerate(self._regions)
            if r.visible and len(r.polygon_uv) >= 3
        ]
        png = render_raking_and_section_sheet_png(
            comp["z_mm"],
            comp["fg_mask"],
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            section_uv=self._section_uv,
            viewer_z_exaggeration=exag,
            region_outlines=outlines,
        )
        self.preview_sheet_ready.emit(
            png,
            f"RELIEF REGIONS PREVIEW · Physical Z: 0.00–{comp['max_z_mm']:.2f} mm · Viewer Z Scale: {exag:.1f}x",
        )

    def export_component_handoff_dialog(self) -> None:
        comp = self.compute_composited_relief()
        if not comp:
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Folder for Workflow B Component Handoff")
        if not dest:
            return
        sess = self._get_session()
        stem = Path(sess.doc.name).stem if (sess and sess.doc and sess.doc.name) else "WorkflowB_Component"
        res = export_component_handoff_bundle(
            comp["z_mm"],
            comp["fg_mask"],
            component_name=stem,
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            out_dir=Path(dest),
            ball_diameter_mm=float(self.combo_ball_bit.currentData() or 1.5),
            apply_ball_polish=self.chk_ball_polish.isChecked(),
            section_uv=self._section_uv,
        )
        self.lbl_audit.setText(
            f"Handoff Exported ({res['component_name']}): 16-bit PNG + STL + SpecSheet | "
            f"PNG↔STL diff: {res['export_parity']['max_png_stl_diff_mm']:.4f} mm"
        )

    def export_audited_png_and_stl(self) -> None:
        comp = self.compute_composited_relief()
        if not comp:
            return
        audit = comp["audit"]
        if not audit["passed"]:
            reply = QMessageBox.warning(
                self,
                "Surface Audit Warning",
                f"Pre-export surface check flagged:\n{audit['summary']}\n\nExport anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        dest = QFileDialog.getExistingDirectory(self, "Choose Folder for 16-Bit PNG + STL Export")
        if not dest:
            return
        stem = "FRONT_Mary_Child_RegionRelief"
        res = export_composited_16bit_and_stl(
            comp["z_mm"],
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            out_png_path=Path(dest) / f"{stem}_16bit.png",
            out_stl_path=Path(dest) / f"{stem}.stl",
        )
        self.lbl_audit.setText(
            f"Exported 16-bit PNG + STL | Max PNG↔STL diff: {res['max_png_stl_diff_mm']:.4f} mm "
            f"({'PASS' if res['parity_passed'] else 'CHECK'})"
        )
