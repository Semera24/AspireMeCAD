"""Aspire-Grade Preview Toolpaths Panel (Right Inspector — Simulate Stage).

Provides:
- Wood style & machined area coloring (Natural Wood / Single Fill Color / Color per Toolpath + color swatch picker)
- Animated cutting playback (Play / Pause / Step / Fast / Finish + Speed slider) with live moving cutter (Show cutting tool)
- Preview Selected Toolpath, Preview All Sides (Front & Back), Preview All, Preview Checked
- Reset Wood, Undo Last, Save Preview Image, and Hide Waste (plus double-click waste removal in viewport)
- Live Toolpaths list right below for instant selection and check/uncheck control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.toolpath_preview_engine import WOOD_STYLES, ToolpathPreviewSession
from cnc_vector_studio.cam.two_sided_setup import CAMOperationSpec, TwoSidedSetupSpec


class ToolpathPreviewPanel(QWidget):
    """Interactive Toolpath Material-Removal Preview Panel."""

    # (png_bytes, banner_text, active_face)
    preview_frame_ready = Signal(bytes, str, str)
    back_to_toolpaths_requested = Signal()
    # (png_path, width_mm, height_mm, max_z_mm, face)
    create_3d_component_requested = Signal(str, float, float, float, str)

    def __init__(self, get_session_cb: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_session = get_session_cb
        self._setup: TwoSidedSetupSpec | None = None
        self.engine = ToolpathPreviewSession()
        self._active_face: str = "front"
        self._show_paths: bool = True
        self._playing: bool = False
        self._fast_mode: bool = False
        self._last_png: bytes = b""
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._on_anim_tick)
        self._build_ui()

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
        lay.setSpacing(7)

        # 0. SOURCE REVISION BANNER & SIMULATION TELEMETRY
        self.lbl_source_banner = QLabel("Source: —")
        self.lbl_source_banner.setWordWrap(True)
        self.lbl_source_banner.setStyleSheet(
            "font-size: 10px; font-weight: 700; color: #0f766e; background: #f0fdfa; "
            "border: 1px solid #99f6e4; border-radius: 4px; padding: 4px 6px;"
        )
        lay.addWidget(self.lbl_source_banner)

        # ---------------------------------------------------------------------
        # 1. WOOD & MACHINED AREA COLOR
        # ---------------------------------------------------------------------
        grp_col = QGroupBox("Wood && Cut Color")
        cf = QFormLayout(grp_col)
        cf.setContentsMargins(8, 10, 8, 8)
        cf.setSpacing(5)
        cf.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.combo_wood = QComboBox()
        self.combo_wood.setMinimumWidth(0)
        for k, (lbl, _b, _g) in WOOD_STYLES.items():
            self.combo_wood.addItem(lbl, k)
        self.combo_wood.currentIndexChanged.connect(self._on_appearance_changed)
        cf.addRow("Wood style:", self.combo_wood)

        self.combo_color_mode = QComboBox()
        self.combo_color_mode.setMinimumWidth(0)
        self.combo_color_mode.addItem("Natural Wood Color", "material")
        self.combo_color_mode.addItem("Laminated / Painted Top-Coat", "painted_surface")
        self.combo_color_mode.addItem("Single Fill Color", "global_fill")
        self.combo_color_mode.addItem("Color per Toolpath", "toolpath_color")
        self.combo_color_mode.addItem("Comparison (Target vs Sim)", "comparison")
        self.combo_color_mode.currentIndexChanged.connect(self._on_appearance_changed)
        cf.addRow("Cut color:", self.combo_color_mode)

        self.combo_sim_quality = QComboBox()
        self.combo_sim_quality.setMinimumWidth(0)
        self.combo_sim_quality.addItem("Standard (Fast)", 1.0)
        self.combo_sim_quality.addItem("High Detail", 1.4)
        self.combo_sim_quality.addItem("Very High (Fine 3D)", 1.8)
        self.combo_sim_quality.setToolTip("Higher simulation quality shows finer tapered ball-nose detail (slower preview).")
        self.combo_sim_quality.currentIndexChanged.connect(self._on_sim_quality_changed)
        cf.addRow("Sim quality:", self.combo_sim_quality)

        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(6)
        self.btn_pick_color = QPushButton("Pick Fill Color...")
        self.btn_pick_color.clicked.connect(self._on_pick_fill_color)
        self.lbl_color_swatch = QLabel("   ")
        self.lbl_color_swatch.setFixedSize(26, 22)
        self._update_swatch_style((24, 24, 28))
        swatch_row.addWidget(self.lbl_color_swatch)
        swatch_row.addWidget(self.btn_pick_color, 1)
        cf.addRow("Fill swatch:", swatch_row)

        chk_row = QHBoxLayout()
        chk_row.setSpacing(6)
        self.chk_animate = QCheckBox("Animate")
        self.chk_animate.setChecked(True)
        self.chk_draw_tool = QCheckBox("Show tool")
        self.chk_draw_tool.setChecked(True)
        self.chk_draw_tool.toggled.connect(lambda _c: self._emit_current_frame())
        self.chk_auto_update = QCheckBox("Auto-Update")
        self.chk_auto_update.setChecked(True)
        self.chk_auto_update.setToolTip("Automatically refresh preview when Include/Visible checkboxes change.")
        chk_row.addWidget(self.chk_animate)
        chk_row.addWidget(self.chk_draw_tool)
        chk_row.addWidget(self.chk_auto_update)
        cf.addRow(chk_row)
        lay.addWidget(grp_col)

        # ---------------------------------------------------------------------
        # 2. PREVIEW CONTROLS & PLAYBACK
        # ---------------------------------------------------------------------
        grp_run = QGroupBox("Preview Toolpaths")
        rl = QVBoxLayout(grp_run)
        rl.setContentsMargins(8, 10, 8, 8)
        rl.setSpacing(5)

        self.btn_prev_selected = QPushButton("Preview Selected Toolpath")
        self.btn_prev_selected.setStyleSheet(
            "background: #0284c7; color: white; font-weight: 700; padding: 6px; border-radius: 4px;"
        )
        self.btn_prev_selected.clicked.connect(self.preview_selected_toolpath)
        rl.addWidget(self.btn_prev_selected)

        # Transport bar: Play | Pause | Step | Fast | Finish
        tb = QHBoxLayout()
        tb.setSpacing(4)
        self.btn_play = QPushButton("▶")
        self.btn_play.setToolTip("Play animation")
        self.btn_play.clicked.connect(self._on_play)
        self.btn_pause = QPushButton("⏸")
        self.btn_pause.setToolTip("Pause animation")
        self.btn_pause.clicked.connect(self._on_pause)
        self.btn_step = QPushButton("⏭")
        self.btn_step.setToolTip("Step forward")
        self.btn_step.clicked.connect(self._on_step)
        self.btn_fast = QPushButton("⏩")
        self.btn_fast.setToolTip("Fast forward")
        self.btn_fast.clicked.connect(self._on_fast)
        self.btn_finish = QPushButton("⏹")
        self.btn_finish.setToolTip("Finish immediately")
        self.btn_finish.clicked.connect(self._on_finish_now)
        for b in (self.btn_play, self.btn_pause, self.btn_step, self.btn_fast, self.btn_finish):
            b.setMinimumHeight(26)
            tb.addWidget(b, 1)
        rl.addLayout(tb)

        sp_row = QHBoxLayout()
        sp_row.setSpacing(6)
        sp_row.addWidget(QLabel("Speed:"))
        self.slider_speed = QSlider(Qt.Orientation.Horizontal)
        self.slider_speed.setRange(1, 10)
        self.slider_speed.setValue(7)
        sp_row.addWidget(self.slider_speed, 1)
        rl.addLayout(sp_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setMaximumHeight(11)
        rl.addWidget(self.progress)

        self.btn_prev_all_sides = QPushButton("Preview All Sides (Front && Back)")
        self.btn_prev_all_sides.setStyleSheet(
            "background: #0f766e; color: white; font-weight: 600; padding: 5px; border-radius: 4px;"
        )
        self.btn_prev_all_sides.clicked.connect(self.preview_all_sides)
        rl.addWidget(self.btn_prev_all_sides)

        r_all = QHBoxLayout()
        r_all.setSpacing(4)
        self.btn_prev_all = QPushButton("Preview All")
        self.btn_prev_all.setToolTip("Simulate all toolpaths on the active face (or all operations).")
        self.btn_prev_all.clicked.connect(self.preview_all_toolpaths)
        self.btn_prev_vis = QPushButton("Preview Visible")
        self.btn_prev_vis.setToolTip("Simulate only toolpaths marked Visible (👁).")
        self.btn_prev_vis.clicked.connect(self.preview_visible_toolpaths)
        self.btn_prev_inc = QPushButton("Preview Included")
        self.btn_prev_inc.setToolTip("Simulate only checked/Included (☑) toolpaths.")
        self.btn_prev_inc.clicked.connect(self.preview_checked_toolpaths)
        r_all.addWidget(self.btn_prev_all, 1)
        r_all.addWidget(self.btn_prev_vis, 1)
        r_all.addWidget(self.btn_prev_inc, 1)
        rl.addLayout(r_all)

        r_undo = QHBoxLayout()
        r_undo.setSpacing(4)
        self.btn_reset = QPushButton("Reset Wood")
        self.btn_reset.clicked.connect(self.reset_preview)
        self.btn_undo = QPushButton("Undo Last")
        self.btn_undo.clicked.connect(self.undo_last_preview)
        r_undo.addWidget(self.btn_reset, 1)
        r_undo.addWidget(self.btn_undo, 1)
        rl.addLayout(r_undo)

        r_save = QHBoxLayout()
        r_save.setSpacing(4)
        self.btn_save_img = QPushButton("Save Image...")
        self.btn_save_img.clicked.connect(self.save_preview_image)
        self.btn_hide_waste = QPushButton("Hide Waste")
        self.btn_hide_waste.clicked.connect(self.hide_outer_waste)
        r_save.addWidget(self.btn_save_img, 1)
        r_save.addWidget(self.btn_hide_waste, 1)
        rl.addLayout(r_save)

        self.chk_show_material = QCheckBox("Show Material Block (Uncheck to inspect raw paths/tabs)")
        self.chk_show_material.setChecked(True)
        self.chk_show_material.toggled.connect(lambda _c: self._emit_current_frame())
        rl.addWidget(self.chk_show_material)

        self.btn_create_3d_comp = QPushButton("Create 3D Component from Preview")
        self.btn_create_3d_comp.setStyleSheet(
            "background: #7c3aed; color: white; font-weight: 700; padding: 5px; border-radius: 4px;"
        )
        self.btn_create_3d_comp.setToolTip(
            "Aspire-style 2D -> 3D conversion: bakes the current carved toolpath preview (pockets, V-carves, profiles) "
            "into an editable 16-bit 3D component in 3D Assembly."
        )
        self.btn_create_3d_comp.clicked.connect(self.create_component_from_preview)
        rl.addWidget(self.btn_create_3d_comp)

        lbl_tip = QLabel("Tip: Double-click any scrap waste piece in the preview to hide it.")
        lbl_tip.setWordWrap(True)
        lbl_tip.setStyleSheet("font-size: 10px; color: #475569;")
        rl.addWidget(lbl_tip)

        self.lbl_status = QLabel("Ready — pick a toolpath below and click Preview.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-size: 10px; font-weight: 600; color: #0369a1;")
        rl.addWidget(self.lbl_status)

        self.lbl_stats = QLabel("Removed: 0.0% · Min Web: — · Max Gouge: 0.00 mm · Time: 0.0m")
        self.lbl_stats.setWordWrap(True)
        self.lbl_stats.setStyleSheet("font-size: 10px; color: #334155; background: #f8fafc; padding: 3px 5px; border-radius: 3px;")
        rl.addWidget(self.lbl_stats)
        lay.addWidget(grp_run)

        # ---------------------------------------------------------------------
        # 2B. GEOMETRY & PIXEL PROBE + CROSS-SECTION SLICE
        # ---------------------------------------------------------------------
        grp_probe = QGroupBox("Hover Geometry Probe && Cross-Section")
        pl = QVBoxLayout(grp_probe)
        pl.setContentsMargins(6, 8, 6, 6)
        pl.setSpacing(4)

        self.lbl_probe = QLabel("Hover over preview image to inspect contour closure, target relief, cut depth & web.")
        self.lbl_probe.setWordWrap(True)
        self.lbl_probe.setStyleSheet("font-size: 10px; color: #1e293b; background: #f1f5f9; padding: 4px 6px; border-radius: 4px;")
        pl.addWidget(self.lbl_probe)

        sec_row = QHBoxLayout()
        sec_row.setSpacing(4)
        self.chk_section = QCheckBox("Cross-Section")
        self.chk_section.setChecked(False)
        self.chk_section.toggled.connect(self._update_section_slice)
        self.combo_sec_axis = QComboBox()
        self.combo_sec_axis.addItem("X Slice (Y=const)", "x")
        self.combo_sec_axis.addItem("Y Slice (X=const)", "y")
        self.combo_sec_axis.currentIndexChanged.connect(self._update_section_slice)
        self.slider_sec_pos = QSlider(Qt.Orientation.Horizontal)
        self.slider_sec_pos.setRange(5, 95)
        self.slider_sec_pos.setValue(50)
        self.slider_sec_pos.valueChanged.connect(self._update_section_slice)
        sec_row.addWidget(self.chk_section)
        sec_row.addWidget(self.combo_sec_axis)
        sec_row.addWidget(self.slider_sec_pos, 1)
        pl.addLayout(sec_row)

        self.lbl_sec_img = QLabel()
        self.lbl_sec_img.setMinimumHeight(96)
        self.lbl_sec_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sec_img.setVisible(False)
        pl.addWidget(self.lbl_sec_img)
        lay.addWidget(grp_probe)

        # ---------------------------------------------------------------------
        # 3. TOOLPATHS LIST (Select or Check/Uncheck)
        # ---------------------------------------------------------------------
        grp_list = QGroupBox("Toolpaths")
        ll = QVBoxLayout(grp_list)
        ll.setContentsMargins(6, 8, 6, 6)
        ll.setSpacing(4)

        self.list_ops = QListWidget()
        self.list_ops.setMinimumHeight(125)
        self.list_ops.itemChanged.connect(self._on_op_check_toggled)
        ll.addWidget(self.list_ops)

        btn_back = QPushButton("Back to Toolpaths Settings")
        btn_back.clicked.connect(self.back_to_toolpaths_requested.emit)
        ll.addWidget(btn_back)
        lay.addWidget(grp_list)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    def _update_swatch_style(self, rgb: tuple[int, int, int]) -> None:
        self.lbl_color_swatch.setStyleSheet(
            f"background: rgb({rgb[0]}, {rgb[1]}, {rgb[2]}); border: 1px solid #64748b; border-radius: 4px;"
        )

    def refresh(self, *, emit_blank_if_empty: bool = False) -> None:
        from cnc_vector_studio.cam.pipeline_state import analyze_project_cam_readiness, composite_revision_tag

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        self._setup = sess.get_two_sided_setup()
        self.engine.ensure_initialized(sess.doc, self._setup)
        if hasattr(self, "lbl_source_banner"):
            info = analyze_project_cam_readiness(sess.doc)
            rev_tag = composite_revision_tag(sess.doc)
            self.lbl_source_banner.setText(
                f"Rev: {rev_tag} · Face: {self._active_face.upper()} · "
                f"Relief F={info['front_relief_max_z_mm']:.1f}mm / B={info['back_relief_max_z_mm']:.1f}mm"
            )
        cur = self.list_ops.currentRow()
        self.list_ops.blockSignals(True)
        self.list_ops.clear()
        for op in self._setup.operations:
            side = "Front" if op.face == "front" else "Back"
            vis_tag = "👁" if getattr(op, "visible", True) else "·"
            st_tag = "NO CUT" if op.status == "blocked" else ("STALE" if op.status == "stale" else "")
            suf = f" [{st_tag}]" if st_tag else ""
            item = QListWidgetItem(f"{vis_tag} [{side}] {op.name} ({op.tool_id}){suf}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if op.enabled else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, op.op_id)
            self.list_ops.addItem(item)
        self.list_ops.blockSignals(False)
        if self.list_ops.count() > 0:
            self.list_ops.setCurrentRow(max(0, min(cur, self.list_ops.count() - 1)))
        self.btn_undo.setEnabled(self.engine.can_undo())
        if emit_blank_if_empty:
            self._emit_current_frame()

    def set_face(self, face: str) -> None:
        self._active_face = "back" if face == "back" else "front"
        self._emit_current_frame()

    def set_show_paths(self, show: bool) -> None:
        self._show_paths = bool(show)
        self._emit_current_frame()

    def _on_sim_quality_changed(self) -> None:
        q = float(self.combo_sim_quality.currentData() or 1.0)
        self.engine.quality_scale = q
        sess = self._get_session()
        if sess is not None and sess.doc is not None and self._setup is not None:
            self.engine.ensure_initialized(sess.doc, self._setup, force_reset=True)
            self._emit_current_frame()
        self.lbl_status.setText(f"Simulation quality set to {self.combo_sim_quality.currentText()} — click Preview.")

    def _on_op_check_toggled(self, item: QListWidgetItem) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        op_id = item.data(Qt.ItemDataRole.UserRole)
        for op in self._setup.operations:
            if op.op_id == op_id:
                op.enabled = item.checkState() == Qt.CheckState.Checked
                break
        sess.save_two_sided_setup(self._setup)
        if hasattr(self, "chk_auto_update") and self.chk_auto_update.isChecked():
            self.engine.reset_blank()
            if any(op.enabled for op in self._setup.operations):
                self.preview_checked_toolpaths()
            else:
                self._emit_current_frame()
                self.lbl_status.setText("0 toolpaths Included (☑) — wood blank reset.")

    def _on_appearance_changed(self) -> None:
        self.engine.set_wood_style(str(self.combo_wood.currentData() or "light_birch"))
        self.engine.color_mode = str(self.combo_color_mode.currentData() or "material")
        self._emit_current_frame()

    def _on_pick_fill_color(self) -> None:
        r, g, b = self.engine.global_fill_rgb
        col = QColorDialog.getColor(QColor(r, g, b), self, "Choose Cut Area Color")
        if not col.isValid():
            return
        rgb = (col.red(), col.green(), col.blue())
        self._update_swatch_style(rgb)
        if self.engine.color_mode == "toolpath_color":
            op = self._selected_op()
            if op is not None:
                self.engine.set_op_color(op.op_id, rgb)
            else:
                self.engine.global_fill_rgb = rgb
        else:
            self.engine.global_fill_rgb = rgb
            if self.engine.color_mode == "material":
                idx = self.combo_color_mode.findData("global_fill")
                if idx >= 0:
                    self.combo_color_mode.setCurrentIndex(idx)
        self._emit_current_frame()

    def _selected_op(self) -> CAMOperationSpec | None:
        if self._setup is None:
            return None
        row = self.list_ops.currentRow()
        if 0 <= row < len(self._setup.operations):
            return self._setup.operations[row]
        return self._setup.operations[0] if self._setup.operations else None

    def _run_ops(self, ops: list[CAMOperationSpec], label: str) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            self.lbl_status.setText("Open a project with artwork first.")
            return
        self._setup = sess.get_two_sided_setup()
        if not ops:
            self.lbl_status.setText("No toolpaths to preview. Add toolpaths in the Toolpaths tab first.")
            return
        self._timer.stop()
        self._playing = False
        self._fast_mode = False
        self.lbl_status.setText(f"Preparing {label}...")
        info = self.engine.enqueue_operations(sess.doc, self._setup, ops)
        self._active_face = ops[0].face
        self.btn_undo.setEnabled(self.engine.can_undo())
        if self.chk_animate.isChecked() and info["total_segments"] > 0:
            self._playing = True
            self.progress.setValue(0)
            self._timer.start()
            self._on_anim_tick()
        else:
            self.engine.finish_all_pending()
            self.progress.setValue(100)
            self.lbl_status.setText(f"Preview complete: {label} ({info['queued_ops']} op(s)).")
            self._emit_current_frame()

    def preview_selected_toolpath(self) -> None:
        op = self._selected_op()
        if op is None:
            self.lbl_status.setText("Select a toolpath from the list below first.")
            return
        self._run_ops([op], op.name)

    def preview_all_toolpaths(self) -> None:
        if self._setup is None:
            self.refresh()
        ops = [op for op in (self._setup.operations if self._setup else []) if op.face == self._active_face]
        if not ops:
            self.lbl_status.setText(
                f"No toolpaths configured on {self._active_face.upper()} face — add or generate recommended toolpaths first."
            )
            self._emit_current_frame()
            return
        self.engine.reset_blank()
        self._run_ops(ops, f"All {self._active_face.capitalize()} Toolpaths")

    def preview_visible_toolpaths(self) -> None:
        if self._setup is None:
            self.refresh()
        ops = [op for op in (self._setup.operations if self._setup else []) if bool(getattr(op, "visible", True))]
        if not ops:
            self.lbl_status.setText("No Visible (👁) toolpaths selected — mark at least one toolpath Visible first.")
            self._emit_current_frame()
            return
        self.engine.reset_blank()
        self._run_ops(ops, "Visible Toolpaths")

    def preview_checked_toolpaths(self) -> None:
        if self._setup is None:
            self.refresh()
        ops = [op for op in (self._setup.operations if self._setup else []) if op.enabled]
        if not ops:
            self.lbl_status.setText("No Included (☑) toolpaths checked — check at least one toolpath or click Preview All.")
            self._emit_current_frame()
            return
        self.engine.reset_blank()
        self._run_ops(ops, "Included Toolpaths")

    def preview_included_toolpaths(self) -> None:
        self.preview_checked_toolpaths()

    def run_assembled_carved_wood_preview(self, face: str = "back") -> None:
        """
        Unified Project-to-CAM carved wood simulation on `face`:
        Evaluates authoritative assembled + region relief and simulates real G-code operations cleanly.
        """
        from cnc_vector_studio.cam.two_sided_setup import build_default_operations

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        self._active_face = "back" if face == "back" else "front"
        self.refresh(emit_blank_if_empty=False)
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()

        # If no operations cover the requested face yet, synthesize recommended ops from project geometry & relief
        ops_face = [op for op in self._setup.operations if op.enabled and op.face == self._active_face]
        if not ops_face:
            holes_info = sess.list_model_contours_and_holes()
            n_holes = len(holes_info.get("holes", []))
            self._setup.operations = build_default_operations(
                self._setup,
                has_back=(self._setup.job_type == "two_sided" or self._active_face == "back"),
                has_holes=(n_holes > 0),
                doc=sess.doc,
            )
            sess.save_two_sided_setup(self._setup)
            self.refresh(emit_blank_if_empty=False)

        ops = [op for op in self._setup.operations if op.enabled]
        self.engine.reset_blank()
        if ops:
            self.engine.enqueue_operations(sess.doc, self._setup, ops)
            self.engine.finish_all_pending()
        self.progress.setValue(100)
        self.lbl_status.setText(
            f"✓ Carved wood simulation complete ({self._active_face.upper()} face via G-code CAM pipeline). "
            "Hover to probe depth/openings or flip Front/Back."
        )
        self._emit_current_frame()

    def preview_all_sides(self) -> None:
        if self._setup is None:
            self.refresh()
        ops = [op for op in (self._setup.operations if self._setup else []) if op.enabled]
        if not ops:
            self.lbl_status.setText("No Included (☑) toolpaths checked — check toolpaths or click Preview All.")
            self._emit_current_frame()
            return
        self.engine.reset_blank()
        self._run_ops(ops, "All Sides (Included Front & Back)")

    def _segments_per_tick(self) -> int:
        sp = int(self.slider_speed.value())
        base = max(4, int(round((sp ** 2.2) * 1.8)))
        return base * 4 if self._fast_mode else base

    def _on_anim_tick(self) -> None:
        if not self.engine.has_pending_work():
            self._timer.stop()
            self._playing = False
            self.progress.setValue(100)
            self.lbl_status.setText("Preview finished. Flip Front/Back or double-click waste wood to hide it.")
            self._emit_current_frame()
            return
        res = self.engine.step_carve(max_segments=self._segments_per_tick())
        if res["active_face"]:
            self._active_face = str(res["active_face"])
        pct = int(round(res["progress"] * 100.0))
        self.progress.setValue(100 if res["done"] else max(1, pct))
        if res["done"]:
            self._timer.stop()
            self._playing = False
            self.lbl_status.setText("Preview finished. Flip Front/Back or double-click waste wood to hide it.")
        else:
            self.lbl_status.setText(f"Cutting: {res['active_op']} ({pct}%)")
        self._emit_current_frame()

    def _on_play(self) -> None:
        if not self.engine.has_pending_work():
            self.preview_selected_toolpath()
            return
        self._fast_mode = False
        self._playing = True
        self._timer.start()

    def _on_pause(self) -> None:
        self._timer.stop()
        self._playing = False
        self.lbl_status.setText("Preview paused.")
        self._emit_current_frame()

    def _on_step(self) -> None:
        self._timer.stop()
        self._playing = False
        if self.engine.has_pending_work():
            self._on_anim_tick()

    def _on_fast(self) -> None:
        self._fast_mode = True
        if not self.engine.has_pending_work():
            self.preview_selected_toolpath()
            return
        self._playing = True
        self._timer.start()

    def _on_finish_now(self) -> None:
        self._timer.stop()
        self._playing = False
        self.engine.finish_all_pending()
        self.progress.setValue(100)
        self.lbl_status.setText("Preview completed.")
        self._emit_current_frame()

    def reset_preview(self) -> None:
        self._timer.stop()
        self._playing = False
        self.engine.reset_blank()
        self.progress.setValue(0)
        self.btn_undo.setEnabled(False)
        self.lbl_status.setText("Wood blank reset to uncut solid board.")
        self._emit_current_frame()

    def undo_last_preview(self) -> None:
        self._timer.stop()
        self._playing = False
        ok = self.engine.undo_last()
        self.btn_undo.setEnabled(self.engine.can_undo())
        self.lbl_status.setText("Undid last preview step." if ok else "Nothing to undo.")
        self._emit_current_frame()

    def hide_outer_waste(self) -> None:
        ok = self.engine.remove_outer_waste()
        self.btn_undo.setEnabled(self.engine.can_undo())
        if ok:
            self.lbl_status.setText("Outer scrap waste removed (click Undo Last or Reset Wood to restore).")
            self._emit_current_frame()
        else:
            self.lbl_status.setText("No separated outer waste yet — preview a full-depth Cutout first.")

    def remove_waste_at_uv(self, u: float, v: float) -> None:
        ok = self.engine.remove_waste_at_uv(u, v, face=self._active_face)
        self.btn_undo.setEnabled(self.engine.can_undo())
        if ok:
            self.lbl_status.setText("Waste piece removed (click Undo Last or Reset Wood to restore).")
            self._emit_current_frame()

    def save_preview_image(self) -> None:
        if not self._last_png:
            self._emit_current_frame()
        if not self._last_png:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Toolpath Preview Image", "toolpath_preview.png", "PNG Images (*.png)")
        if path:
            Path(path).write_bytes(self._last_png)
            self.lbl_status.setText(f"Saved preview image: {Path(path).name}")

    def create_component_from_preview(self) -> Path | None:
        """Convert the current carved 2D/3D toolpath preview heightfield into a reusable 16-bit 3D component."""
        import uuid
        import cv2
        import numpy as np

        eng = self.engine
        z_arr = eng.z_back if (self._active_face == "back" and hasattr(eng, "z_back")) else getattr(eng, "z_front", None)
        if z_arr is None or z_arr.size < 4:
            self.lbl_status.setText("Run a toolpath preview first before converting it to a 3D component.")
            return None
        z_f = np.array(z_arr, dtype=np.float32)
        if hasattr(eng, "hidden_waste_mask") and eng.hidden_waste_mask.shape == z_f.shape:
            z_f = np.where(eng.hidden_waste_mask, 0.0, z_f)
        z_min = float(np.min(z_f))
        z_max = float(np.max(z_f))
        span = max(0.2, z_max - z_min)
        if (z_max - z_min) < 0.02:
            self.lbl_status.setText("No carved depth detected yet — preview at least one toolpath first.")
            return None

        if hasattr(eng, "hidden_waste_mask") and eng.hidden_waste_mask.shape == z_f.shape and np.any(eng.hidden_waste_mask):
            h01 = np.where(eng.hidden_waste_mask, 0.0, np.clip(z_f / max(0.5, z_max), 0.0, 1.0))
            out_z_mm = z_max
        else:
            h01 = np.clip((z_f - z_min) / span, 0.0, 1.0)
            out_z_mm = span

        out_dir = Path.home() / ".cnc_vector_studio" / "preview_components"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_png = out_dir / f"preview_3d_{self._active_face}_{uuid.uuid4().hex[:6]}.png"
        cv2.imwrite(str(out_png), np.round(np.flipud(h01) * 65535.0).astype(np.uint16))

        sw = float(getattr(eng, "stock_w_mm", 300.0) or 300.0)
        sh = float(getattr(eng, "stock_h_mm", 300.0) or 300.0)
        self.lbl_status.setText(f"Converted preview -> 3D Component ({sw:.0f} × {sh:.0f} mm, Z={out_z_mm:.2f} mm).")
        self.create_3d_component_requested.emit(str(out_png), sw, sh, float(out_z_mm), self._active_face)
        return out_png

    def probe_at_uv(self, u: float, v: float) -> None:
        """Inspect hovered preview pixel with the Geometry + Volumetric Pixel Probe."""
        from cnc_vector_studio.cam.pipeline_state import probe_preview_pixel

        sess = self._get_session()
        if sess is None or getattr(sess, "doc", None) is None or self.engine.ny <= 2:
            return
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        info = probe_preview_pixel(
            sess.doc,
            self.engine,
            face=self._active_face,
            setup=self._setup,
            u=u,
            v=v,
        )
        if hasattr(self, "lbl_probe"):
            self.lbl_probe.setText(
                f"<b>{info['classification']}</b> · X={info['stock_x_mm']:.1f} Y={info['stock_y_mm']:.1f}mm<br>"
                f"Cut={info['cut_depth_mm']:.2f}mm / Target={info['target_depth_mm']:.2f}mm · "
                f"Web={info['remaining_wood_mm']:.2f}mm<br>{info['detail']}"
            )

    def _update_section_slice(self) -> None:
        if not hasattr(self, "chk_section") or not hasattr(self, "lbl_sec_img"):
            return
        show = bool(self.chk_section.isChecked())
        self.lbl_sec_img.setVisible(show)
        if not show or self.engine.ny <= 2:
            return
        axis = str(self.combo_sec_axis.currentData() or "x")
        frac = float(self.slider_sec_pos.value()) / 100.0
        png = self.engine.render_section_png(axis=axis, pos_frac=frac, width=320, height=120)
        if png:
            pm = QPixmap()
            pm.loadFromData(png, "PNG")
            self.lbl_sec_img.setPixmap(pm)

    def _emit_current_frame(self) -> None:
        if self.engine.ny <= 2 or self.engine.nx <= 2:
            return
        png = self.engine.render_png(
            face=self._active_face,
            show_paths=self._show_paths,
            show_material=self.chk_show_material.isChecked() if hasattr(self, "chk_show_material") else True,
            draw_tool=self.chk_draw_tool.isChecked(),
        )
        self._last_png = png
        if hasattr(self, "lbl_stats"):
            st = self.engine.get_statistics()
            self.lbl_stats.setText(
                f"Removed: {st['material_removed_pct']:.1f}% · Min Web: {st['min_remaining_wood_mm']:.2f} mm · "
                f"Max Gouge: {st['max_gouge_mm']:.2f} mm · Time: {st['est_total_time_min']:.1f}m"
            )
            if hasattr(self, "lbl_source_banner") and st.get("source_rev_tag"):
                self.lbl_source_banner.setText(
                    f"Rev: {st['source_rev_tag']} · Face: {self._active_face.upper()} · "
                    f"Cut F={st['front_cut_max_mm']:.2f}mm / B={st['back_cut_max_mm']:.2f}mm"
                )
        self._update_section_slice()
        side = self._active_face.upper()
        op_txt = self.engine.active_op_name() or "Interactive Material Preview"
        banner = f"TOOLPATH PREVIEW ({side}) · {op_txt}"
        self.preview_frame_ready.emit(png, banner, self._active_face)

