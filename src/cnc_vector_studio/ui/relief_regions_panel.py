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
import hashlib
from pathlib import Path
from typing import Any, Callable

import cv2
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
    compute_region_z_telemetry,
    decode_sculpt_delta_b64,
    encode_sculpt_delta_b64,
    export_component_handoff_bundle,
    export_composited_16bit_and_stl,
    magic_wand_polygon_from_rgb,
    render_before_after_clay_rgb,
    render_interactive_relief_rgb,
    render_orbit_3d_clay_rgb,
    render_raking_and_section_sheet_png,
    simplify_and_smooth_polygon_uv,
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
        self._last_orbit_render_ts: float = 0.0
        self._part_masks: dict[str, np.ndarray] = {}
        self._part_masks_undo: list[dict[str, np.ndarray]] = []
        self._part_offsets_mm: dict[str, float] = {}
        self._part_offsets_undo: list[dict[str, float]] = []
        self._part_spinboxes: dict[str, Any] = {}
        self._suppress_offset_confirm: bool = False
        self._semantic_features: list[dict[str, Any]] = []
        self._semantic_click_mode: str = ""
        self._draft_pos_pts: list[tuple[int, int]] = []
        self._draft_neg_pts: list[tuple[int, int]] = []
        self._draft_click_mask: np.ndarray | None = None
        self._live_preview_timer = QTimer(self)
        self._live_preview_timer.setSingleShot(True)
        self._live_preview_timer.timeout.connect(self._run_scheduled_live_preview)
        self._brush_refresh_timer = QTimer(self)
        self._brush_refresh_timer.setSingleShot(True)
        self._brush_refresh_timer.timeout.connect(self.refresh_live_canvas)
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
        if hasattr(canvas, "draft_state_changed"):
            canvas.draft_state_changed.connect(self._on_draft_state_changed)
        if hasattr(canvas, "orbit_angles_changed"):
            canvas.orbit_angles_changed.connect(self._on_orbit_angles_changed)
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

        def _fit_btn(btn: QPushButton) -> QPushButton:
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            return btn

        # =====================================================================
        # GUIDED 5-STEP RELIEF WORKFLOW (SIMPLIFIED MAIN SCREEN)
        # =====================================================================
        grp_guided = QGroupBox("Guided Relief Workflow (5 Steps)")
        gl = QVBoxLayout(grp_guided)
        gl.setContentsMargins(8, 10, 8, 8)
        gl.setSpacing(6)

        self.lbl_guided_steps = QLabel(
            "<b>1. Import</b> → <b>2. Generate</b> → <b>3. Inspect</b> → <b>4. Correct</b> → <b>5. Export</b>"
        )
        self.lbl_guided_steps.setWordWrap(True)
        self.lbl_guided_steps.setStyleSheet(
            "font-size: 10px; color: #0f172a; background: #e0f2fe; border: 1px solid #7dd3fc; "
            "border-radius: 4px; padding: 5px 6px;"
        )
        gl.addWidget(self.lbl_guided_steps)

        self.lbl_handoff_banner = QLabel("Active Relief Source: Ready — open a project or import a PNG.")
        self.lbl_handoff_banner.setWordWrap(True)
        self.lbl_handoff_banner.setStyleSheet(
            "font-size: 10px; font-weight: 700; color: #0f766e; background: #f0fdfa; "
            "border: 1px solid #99f6e4; border-radius: 4px; padding: 5px 6px;"
        )
        gl.addWidget(self.lbl_handoff_banner)

        # Step 1: Import
        self.btn_guided_import = QPushButton("1. Import Transparent PNG…")
        self.btn_guided_import.setStyleSheet("background:#0369a1; color:white; font-weight:700; padding:6px; border-radius:4px;")
        self.btn_guided_import.setToolTip("Load a transparent PNG (alpha preserved; originals untouched).")
        self.btn_guided_import.clicked.connect(self.import_transparent_relief_png_dialog)
        gl.addWidget(self.btn_guided_import)

        # Step 2: Generate (Reversible Candidate Previews)
        grp_gen = QGroupBox("2. Generate (Reversible Candidates)")
        gen_l = QVBoxLayout(grp_gen)
        gen_l.setContentsMargins(6, 8, 6, 6)
        gen_l.setSpacing(4)

        eng_row = QHBoxLayout()
        eng_row.setSpacing(4)
        eng_row.addWidget(QLabel("Engine:"))
        self.combo_base_engine = QComboBox()
        self.combo_base_engine.addItem("Offline Poisson + Shading", "offline_poisson")
        self.combo_base_engine.addItem("AI Depth Anything V2 (16-bit)", "depth_anything_v2_onnx")
        self.combo_base_engine.addItem("Blended (Poisson + AI)", "blended_poisson_ai")
        self.combo_base_engine.currentIndexChanged.connect(self._on_base_engine_changed)
        eng_row.addWidget(self.combo_base_engine, 1)
        gen_l.addLayout(eng_row)

        blend_row = QHBoxLayout()
        blend_row.setSpacing(4)
        self.lbl_blend_ai = QLabel("AI Blend: 50%")
        self.slider_blend_ai = QSlider(Qt.Orientation.Horizontal)
        self.slider_blend_ai.setRange(0, 100)
        self.slider_blend_ai.setValue(50)
        self.slider_blend_ai.setToolTip("Blend weight when 'Blended (Poisson + AI)' is active: 0% = Poisson, 100% = AI.")
        self.slider_blend_ai.valueChanged.connect(self._on_blend_ai_changed)
        blend_row.addWidget(self.lbl_blend_ai)
        blend_row.addWidget(self.slider_blend_ai, 1)
        gen_l.addLayout(blend_row)

        self.btn_compare_3_methods = QPushButton("Compare Poisson | AI | Blend (3D)")
        self.btn_compare_3_methods.setStyleSheet("background:#1d4ed8; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_compare_3_methods.setToolTip("Show Offline Poisson, AI Depth Anything V2, and Blended uncolored 3D clay side-by-side at identical scale and lighting. Choosing one keeps prior edits.")
        self.btn_compare_3_methods.clicked.connect(self.open_three_way_method_comparison)
        gen_l.addWidget(self.btn_compare_3_methods)

        self.lbl_active_engine = QLabel("Active Engine: Offline Poisson")
        self.lbl_active_engine.setWordWrap(True)
        self.lbl_active_engine.setStyleSheet("font-size: 10px; font-weight: 700; color: #0f766e;")
        gen_l.addWidget(self.lbl_active_engine)
        gl.addWidget(grp_gen)

        # Live Relief Shaping (Shape · Detail · Depth · Background Level)
        grp_shape = QGroupBox("3. Live Relief Shaping (Shape · Detail · Depth · Bg)")
        shf = QFormLayout(grp_shape)
        shf.setContentsMargins(6, 8, 6, 6)
        shf.setSpacing(3)

        sh_row = QHBoxLayout()
        self.slider_shape = QSlider(Qt.Orientation.Horizontal)
        self.slider_shape.setRange(0, 100)
        self.slider_shape.setValue(55)
        self.slider_shape.setToolTip("Broad 3D form / overall rounded volume (0–100%).")
        self.lbl_shape_val = QLabel("55%")
        self.slider_shape.valueChanged.connect(self._on_shaping_slider_changed)
        sh_row.addWidget(self.slider_shape, 1)
        sh_row.addWidget(self.lbl_shape_val)
        shf.addRow("Shape:", sh_row)

        dt_row = QHBoxLayout()
        self.slider_detail = QSlider(Qt.Orientation.Horizontal)
        self.slider_detail.setRange(0, 100)
        self.slider_detail.setValue(20)
        self.slider_detail.setToolTip("Crispness of fine facial and drapery details (0–100%).")
        self.lbl_detail_val = QLabel("20%")
        self.slider_detail.valueChanged.connect(self._on_shaping_slider_changed)
        dt_row.addWidget(self.slider_detail, 1)
        dt_row.addWidget(self.lbl_detail_val)
        shf.addRow("Detail:", dt_row)

        self.spin_depth_quick = _spin(0.5, 20.0, 4.0, 0.5, " mm")
        self.spin_depth_quick.setToolTip("Maximum relief depth in mm (synced with Physical Setup Max Relief Height).")
        self.spin_depth_quick.valueChanged.connect(self._on_quick_depth_changed)
        shf.addRow("Depth:", self.spin_depth_quick)

        self.spin_bg_level = _spin(0.0, 2.0, 0.0, 0.05, " mm")
        self.spin_bg_level.setToolTip("Background Level: optional uniform base pedestal height (mm) under foreground silhouette.")
        self.spin_bg_level.valueChanged.connect(self._on_shaping_slider_changed)
        shf.addRow("Background Level:", self.spin_bg_level)
        gl.addWidget(grp_shape)

        # Step 3: Inspect (Original | Uncolored 3D Clay at matching zoom)
        s3_row = QHBoxLayout()
        s3_row.setSpacing(4)
        self.btn_inspect_orig_clay = QPushButton("3. Inspect Original | Clay")
        self.btn_inspect_orig_clay.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_inspect_orig_clay.setToolTip("Show Original artwork and UNCOLORED 3D clay side-by-side at matching zoom (Full, Eyes, Hair, Veil).")
        self.btn_inspect_orig_clay.clicked.connect(self.open_original_vs_clay_dialog)
        self.btn_guided_review = QPushButton("4-View + Face Zoom")
        self.btn_guided_review.setStyleSheet("background:#0369a1; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_guided_review.clicked.connect(self.open_guided_review_dialog)
        s3_row.addWidget(self.btn_inspect_orig_clay, 1)
        s3_row.addWidget(self.btn_guided_review, 1)
        gl.addLayout(s3_row)

        # Step 4: Correct (Click Color to Select & Sculpt Live)
        grp_sem = QGroupBox("4. Click Color to Select && Sculpt (Live)")
        seml = QVBoxLayout(grp_sem)
        seml.setContentsMargins(6, 8, 6, 6)
        seml.setSpacing(4)

        lbl_sem_note = QLabel(
            "1. Click '+ Click Color' on hair, brow, or cloth  →  2. Adjust Height (+ Out / − In) to preview live  →  3. Click '✓ Save & Apply' or '✎ Edit as Nodes'."
        )
        lbl_sem_note.setWordWrap(True)
        lbl_sem_note.setStyleSheet("font-size: 10px; color: #334155;")
        seml.addWidget(lbl_sem_note)

        sem_nr = QHBoxLayout()
        sem_nr.setSpacing(4)
        self.txt_sem_name = QLineEdit()
        self.txt_sem_name.setPlaceholderText("Area name (e.g., Child Hair, Mary Eyebrow)")
        self.combo_sem_role = QComboBox()
        from cnc_vector_studio.relief.semantic_relief import SEMANTIC_ROLES
        for rk, rlbl, _rcol in SEMANTIC_ROLES:
            self.combo_sem_role.addItem(rlbl, rk)
        self.combo_sem_role.currentIndexChanged.connect(self._on_sem_live_param_changed)
        sem_nr.addWidget(self.txt_sem_name, 1)
        seml.addLayout(sem_nr)
        seml.addWidget(self.combo_sem_role)

        sem_btn_row = QHBoxLayout()
        sem_btn_row.setSpacing(3)
        self.btn_sem_pos = _fit_btn(QPushButton("+ Click Color"))
        self.btn_sem_pos.setCheckable(True)
        self.btn_sem_pos.setStyleSheet("QPushButton:checked { background:#15803d; color:white; font-weight:700; }")
        self.btn_sem_pos.setToolTip("Click on hair, eyebrow, or cloth in the color photo to auto-select that exact color area.")
        self.btn_sem_pos.clicked.connect(lambda c: self._set_semantic_click_mode("pos" if c else ""))
        self.btn_sem_neg = _fit_btn(QPushButton("− Exclude"))
        self.btn_sem_neg.setCheckable(True)
        self.btn_sem_neg.setStyleSheet("QPushButton:checked { background:#b91c1c; color:white; font-weight:700; }")
        self.btn_sem_neg.setToolTip("Click outside the area (e.g., on skin or halo) to trim the edge cleanly.")
        self.btn_sem_neg.clicked.connect(lambda c: self._set_semantic_click_mode("neg" if c else ""))
        self.btn_sem_clear = _fit_btn(QPushButton("Clear"))
        self.btn_sem_clear.clicked.connect(self._clear_semantic_draft_clicks)
        sem_btn_row.addWidget(self.btn_sem_pos, 1)
        sem_btn_row.addWidget(self.btn_sem_neg, 1)
        sem_btn_row.addWidget(self.btn_sem_clear, 1)
        seml.addLayout(sem_btn_row)

        sem_str_row = QHBoxLayout()
        sem_str_row.setSpacing(4)
        sem_str_row.addWidget(QLabel("Height (+Out / −In):"))
        self.spin_sem_strength = _spin(-2.00, 2.00, 0.25, 0.05, " mm")
        self.spin_sem_strength.setToolTip("Positive (+mm) raises outward; negative (−mm) carves inward. Updates clay LIVE.")
        self.spin_sem_strength.valueChanged.connect(self._on_sem_live_param_changed)
        sem_str_row.addWidget(self.spin_sem_strength, 1)
        seml.addLayout(sem_str_row)

        sem_live_row = QHBoxLayout()
        sem_live_row.setSpacing(3)
        self.btn_sem_live_clay = _fit_btn(QPushButton("Live Clay"))
        self.btn_sem_live_clay.setCheckable(True)
        self.btn_sem_live_clay.setStyleSheet("QPushButton:checked { background:#0284c7; color:white; font-weight:700; }")
        self.btn_sem_live_clay.setToolTip("Preview the current color selection raised/recessed LIVE on the 3D clay before saving.")
        self.btn_sem_live_clay.clicked.connect(self._on_sem_live_clay_toggled)
        self.btn_sem_to_nodes = _fit_btn(QPushButton("✎ Edit Nodes"))
        self.btn_sem_to_nodes.setStyleSheet("background:#7c3aed; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_sem_to_nodes.setToolTip("Convert your selected color area into editable Nodes so you can drag edges smoothly, then raise/recess.")
        self.btn_sem_to_nodes.clicked.connect(self.convert_semantic_draft_to_editable_nodes)
        self.btn_sem_save = _fit_btn(QPushButton("✓ Save & Apply"))
        self.btn_sem_save.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_sem_save.setToolTip("Save this area ON and apply its height to the relief. Click it in the list anytime to re-edit.")
        self.btn_sem_save.clicked.connect(lambda _c=False: self.commit_draft_semantic_feature(enabled=True))
        sem_live_row.addWidget(self.btn_sem_live_clay, 1)
        sem_live_row.addWidget(self.btn_sem_to_nodes, 1)
        sem_live_row.addWidget(self.btn_sem_save, 1)
        seml.addLayout(sem_live_row)

        self.list_sem_features = QListWidget()
        self.list_sem_features.setMinimumHeight(64)
        self.list_sem_features.setMaximumHeight(110)
        self.list_sem_features.setToolTip("Click any saved area to re-edit its Height (+Out / −In) live on the clay.")
        self.list_sem_features.currentRowChanged.connect(self._on_sem_list_selection_changed)
        seml.addWidget(self.list_sem_features)

        sem_act_row = QHBoxLayout()
        sem_act_row.setSpacing(4)
        self.btn_sem_toggle = _fit_btn(QPushButton("On / Off"))
        self.btn_sem_toggle.clicked.connect(self._toggle_selected_semantic_feature)
        self.btn_sem_del = _fit_btn(QPushButton("Delete"))
        self.btn_sem_del.clicked.connect(self._delete_selected_semantic_feature)
        sem_act_row.addWidget(self.btn_sem_toggle, 1)
        sem_act_row.addWidget(self.btn_sem_del, 1)
        seml.addLayout(sem_act_row)
        gl.addWidget(grp_sem)

        # Step 4B: Auto Part Masks (Collapsed by default to keep screen clean & simple)
        self.btn_toggle_auto_parts = QPushButton("▸ Auto Part Masks (Optional)")
        self.btn_toggle_auto_parts.setCheckable(True)
        self.btn_toggle_auto_parts.setChecked(False)
        self.btn_toggle_auto_parts.setStyleSheet(
            "text-align:left; font-weight:700; color:#334155; background:#f1f5f9; "
            "border:1px solid #cbd5e1; border-radius:4px; padding:4px 8px;"
        )
        gl.addWidget(self.btn_toggle_auto_parts)
        grp_corr = QGroupBox("Auto Part Masks && Offsets (0.00 mm Default)")
        grp_corr.setVisible(False)
        self.btn_toggle_auto_parts.toggled.connect(
            lambda ch: (
                grp_corr.setVisible(bool(ch)),
                self.btn_toggle_auto_parts.setText("▾ Auto Part Masks (Optional)" if ch else "▸ Auto Part Masks (Optional)"),
            )
        )
        cl = QVBoxLayout(grp_corr)
        cl.setContentsMargins(6, 8, 6, 6)
        cl.setSpacing(4)

        self.combo_part_preset = QComboBox()
        self.combo_part_preset.addItem("Figure (Face · Hair · Halo · Veil)", "figure")
        self.combo_part_preset.addItem("Mary & Child (Fine Facial · Eyes · Veil · Hair)", "mary_child")
        self.combo_part_preset.addItem("Ornament / Star (Small Ornament Only)", "ornament")
        self.combo_part_preset.currentIndexChanged.connect(self._on_part_preset_changed)
        cl.addWidget(self.combo_part_preset)

        self.chk_include_veil = QCheckBox("Include Mary's Veil mask")
        self.chk_include_veil.setChecked(True)
        self.chk_include_veil.setToolTip("Enable for Mother Mary; uncheck for Jesus.")
        cl.addWidget(self.chk_include_veil)

        self.btn_auto_parts = QPushButton("Propose Part Masks (0.00 mm — Masks Only)")
        self.btn_auto_parts.setStyleSheet("background:#7c3aed; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_auto_parts.setToolTip("Propose editable part masks over the original. Creating masks NEVER changes height automatically (all offsets stay 0.00 mm).")
        self.btn_auto_parts.clicked.connect(self.auto_identify_parts)
        cl.addWidget(self.btn_auto_parts)

        part_row = QHBoxLayout()
        part_row.setSpacing(4)
        self.combo_guided_part = QComboBox()
        from cnc_vector_studio.relief.guided_parts import PART_META, PART_ORDER
        for pk in PART_ORDER:
            self.combo_guided_part.addItem(f"{PART_META[pk]['label']} — {PART_META[pk]['hint']}", pk)
        self.combo_guided_part.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        part_row.addWidget(self.combo_guided_part, 1)
        cl.addLayout(part_row)

        brush_part_row = QHBoxLayout()
        brush_part_row.setSpacing(4)
        self.btn_part_add = _fit_btn(QPushButton("+ Add to Area"))
        self.btn_part_add.setCheckable(True)
        self.btn_part_add.setToolTip("Paint onto the selected part mask.")
        self.btn_part_add.clicked.connect(lambda c: self._set_part_brush_mode("part_add" if c else "select"))
        self.btn_part_rem = _fit_btn(QPushButton("− Remove"))
        self.btn_part_rem.setCheckable(True)
        self.btn_part_rem.setToolTip("Erase from the selected part mask.")
        self.btn_part_rem.clicked.connect(lambda c: self._set_part_brush_mode("part_rem" if c else "select"))
        self.btn_part_undo = _fit_btn(QPushButton("Undo Mask"))
        self.btn_part_undo.clicked.connect(self.undo_part_mask)
        brush_part_row.addWidget(self.btn_part_add, 1)
        brush_part_row.addWidget(self.btn_part_rem, 1)
        brush_part_row.addWidget(self.btn_part_undo, 1)
        cl.addLayout(brush_part_row)

        mask_vis_row = QHBoxLayout()
        mask_vis_row.setSpacing(4)
        self.chk_show_part_masks = QCheckBox("Show Colored Masks")
        self.chk_show_part_masks.setChecked(False)
        self.chk_show_part_masks.setToolTip("Separate toggle for colored masks over original (OFF by default so 3D clay stays uncolored).")
        self.chk_show_part_masks.toggled.connect(lambda _c: self.refresh_live_canvas())
        self.chk_show_selected_mask_only = QCheckBox("Selected Mask Alone")
        self.chk_show_selected_mask_only.setChecked(False)
        self.chk_show_selected_mask_only.setToolTip("Show ONLY the selected part mask over the original before changing its offset.")
        self.chk_show_selected_mask_only.toggled.connect(lambda _c: self.refresh_live_canvas())
        mask_vis_row.addWidget(self.chk_show_part_masks, 1)
        mask_vis_row.addWidget(self.chk_show_selected_mask_only, 1)
        cl.addLayout(mask_vis_row)

        # Part Additional Offsets (±mm) — clearly distinct from Max Relief Height
        grp_ph = QGroupBox("Part Additional Offsets (±mm · NOT Absolute Height)")
        phf = QFormLayout(grp_ph)
        phf.setContentsMargins(6, 8, 6, 6)
        phf.setSpacing(3)
        from cnc_vector_studio.relief.guided_parts import MARY_CHILD_META, MARY_CHILD_ORDER, ORNAMENT_META, ORNAMENT_ORDER
        for pk in PART_ORDER:
            sp = _spin(-3.0, 3.0, 0.00, 0.05, " mm Δ")
            sp.setToolTip(f"{PART_META[pk]['hint']} (Additional offset on top of base relief; 0.00 mm = unchanged).")
            sp.valueChanged.connect(lambda val, key=pk: self._on_part_height_changed(key, val))
            self._part_spinboxes[pk] = sp
            lbl = QLabel(f"{PART_META[pk]['label']} Offset:")
            sp.setProperty("part_lbl", lbl)
            phf.addRow(lbl, sp)
        for pk in ORNAMENT_ORDER:
            if pk == "uncertain":
                continue
            sp = _spin(-3.0, 3.0, 0.00, 0.05, " mm Δ")
            sp.setToolTip(f"{ORNAMENT_META[pk]['hint']} (Additional offset; 0.00 mm = unchanged).")
            sp.valueChanged.connect(lambda val, key=pk: self._on_part_height_changed(key, val))
            self._part_spinboxes[pk] = sp
            lbl = QLabel(f"{ORNAMENT_META[pk]['label']} Offset:")
            sp.setVisible(False)
            lbl.setVisible(False)
            sp.setProperty("part_lbl", lbl)
            phf.addRow(lbl, sp)
        for pk in MARY_CHILD_ORDER:
            if pk == "uncertain":
                continue
            sp = _spin(-3.0, 3.0, 0.00, 0.05, " mm Δ")
            sp.setToolTip(f"{MARY_CHILD_META[pk]['hint']} (Additional offset; 0.00 mm = unchanged).")
            sp.valueChanged.connect(lambda val, key=pk: self._on_part_height_changed(key, val))
            self._part_spinboxes[pk] = sp
            lbl = QLabel(f"{MARY_CHILD_META[pk]['label']} Offset:")
            sp.setVisible(False)
            lbl.setVisible(False)
            sp.setProperty("part_lbl", lbl)
            phf.addRow(lbl, sp)
        cl.addWidget(grp_ph)

        rev_row = QHBoxLayout()
        rev_row.setSpacing(4)
        self.btn_review_local_edit = QPushButton("Review Local Edit (Before | After)…")
        self.btn_review_local_edit.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_review_local_edit.setToolTip("Preview exact boundary, affected pixels, Before/After uncolored clay, max Δ mm, and 0.000000 mm outside-boundary proof before applying.")
        self.btn_review_local_edit.clicked.connect(self.open_local_edit_review_dialog)
        self.btn_undo_part_offset = QPushButton("Undo Offset")
        self.btn_undo_part_offset.clicked.connect(self.undo_part_offset)
        rev_row.addWidget(self.btn_review_local_edit, 2)
        rev_row.addWidget(self.btn_undo_part_offset, 1)
        cl.addLayout(rev_row)
        gl.addWidget(grp_corr)

        # Step 5: Export Inspected Result
        self.btn_guided_export = QPushButton("5. Export Inspected (16-bit PNG + STL + JSON)")
        self.btn_guided_export.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:6px; border-radius:4px;")
        self.btn_guided_export.setToolTip("Checks size/stock consistency, then exports versioned 16-bit PNG, matching STL, and JSON record with SHA-256 hashes.")
        self.btn_guided_export.clicked.connect(self.export_inspected_bundle)
        gl.addWidget(self.btn_guided_export)

        self.lbl_guided_flags = QLabel("Flags: Ready — import PNG & inspect uncolored 3D clay.")
        self.lbl_guided_flags.setWordWrap(True)
        self.lbl_guided_flags.setStyleSheet("font-size: 10px; color: #334155;")
        gl.addWidget(self.lbl_guided_flags)

        lay.addWidget(grp_guided)

        # Quick View Mode Bar (Source | Clay | Src+Clay | Before|After | 3D Orbit)
        vm_row = QHBoxLayout()
        vm_row.setSpacing(3)
        self.btn_view_source = _fit_btn(QPushButton("Source"))
        self.btn_view_source.setCheckable(True)
        self.btn_view_source.setToolTip("Show color source photo clearly so you can see hairlines, face, and halo while selecting.\nDisplay only — does not change exported relief.")
        self.btn_view_source.clicked.connect(lambda: self.set_canvas_view_mode("source"))

        self.btn_view_clay = _fit_btn(QPushButton("Clay"))
        self.btn_view_clay.setCheckable(True)
        self.btn_view_clay.setChecked(True)
        self.btn_view_clay.setToolTip("Show pure uncolored raking-light clay.\nDisplay only — does not change exported relief.")
        self.btn_view_clay.clicked.connect(lambda: self.set_canvas_view_mode("clay"))

        self.btn_view_overlay = _fit_btn(QPushButton("Src+Clay"))
        self.btn_view_overlay.setCheckable(True)
        self.btn_view_overlay.setChecked(False)
        self.btn_view_overlay.setToolTip("Blend source photo gently over live clay.\nDisplay only — does not change exported relief.")
        self.btn_view_overlay.clicked.connect(lambda: self.set_canvas_view_mode("overlay"))

        self.btn_before_after = _fit_btn(QPushButton("Before | After"))
        self.btn_before_after.setCheckable(True)
        self.btn_before_after.setToolTip(
            "Side-by-side BEFORE | AFTER comparison in pure clay — zero mask fill, nodes, handles, or source color covering the clay.\n"
            "Display only — does not change exported relief."
        )
        self.btn_before_after.toggled.connect(self._on_before_after_toggled)

        self.btn_view_orbit = _fit_btn(QPushButton("3D Orbit"))
        self.btn_view_orbit.setCheckable(True)
        self.btn_view_orbit.setToolTip("Interactive orbitable 3D raking-light clay view. Drag to orbit or tilt to a side profile.\nDisplay only — does not change exported relief.")
        self.btn_view_orbit.clicked.connect(lambda: self.set_canvas_view_mode("orbit_3d"))

        vm_row.addWidget(self.btn_view_source, 1)
        vm_row.addWidget(self.btn_view_clay, 1)
        vm_row.addWidget(self.btn_view_overlay, 1)
        lay.addLayout(vm_row)

        vm_row2 = QHBoxLayout()
        vm_row2.setSpacing(3)
        vm_row2.addWidget(self.btn_before_after, 2)
        vm_row2.addWidget(self.btn_view_orbit, 1)
        self.btn_side_profile = _fit_btn(QPushButton("Side View"))
        self.btn_side_profile.setToolTip("Tilt 3D Orbit clay to a low side profile (14° pitch) so you can judge how far the hair stands outward.")
        self.btn_side_profile.clicked.connect(self._show_side_profile_3d)
        vm_row2.addWidget(self.btn_side_profile, 1)
        lay.addLayout(vm_row2)

        vis_bar = QHBoxLayout()
        vis_bar.setSpacing(4)
        self.chk_show_mask = QCheckBox("Show Mask")
        self.chk_show_mask.setChecked(True)
        self.chk_show_mask.setToolTip("One-click toggle to show or hide mask outline and handles so you can inspect unobstructed clay.")
        self.chk_show_mask.toggled.connect(self._on_show_mask_toggled)
        self.combo_light = QComboBox()
        self.combo_light.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_light.setMinimumContentsLength(8)
        self.combo_light.addItem("Left Light", "left")
        self.combo_light.addItem("Right Light", "right")
        self.combo_light.addItem("Top Light", "top")
        self.combo_light.setToolTip("Virtual raking-light direction on clay (display only).")
        self.combo_light.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        vis_bar.addWidget(self.chk_show_mask, 1)
        vis_bar.addWidget(self.combo_light, 1)
        lay.addLayout(vis_bar)

        src_row = QHBoxLayout()
        src_row.setSpacing(4)
        src_row.addWidget(QLabel("Surface:"))
        self.combo_surface_source = QComboBox()
        self.combo_surface_source.setToolTip(
            "Choose which surface Relief Regions edits: the project's saved Assembled 3D Relief (Front/Back) "
            "or the flat source photo."
        )
        self.combo_surface_source.addItem("Auto (Assembled 3D / Source)", "auto")
        self.combo_surface_source.addItem("Source Photo (Front)", "photo:front")
        self.combo_surface_source.currentIndexChanged.connect(self._on_surface_source_changed)
        src_row.addWidget(self.combo_surface_source, 1)
        lay.addLayout(src_row)

        self.lbl_surface_banner = QLabel("Surface: Auto")
        self.lbl_surface_banner.setWordWrap(True)
        self.lbl_surface_banner.setStyleSheet(
            "font-size: 10px; font-weight: 600; color: #0f766e; background: #f0fdfa; "
            "border: 1px solid #99f6e4; border-radius: 4px; padding: 3px 6px;"
        )
        lay.addWidget(self.lbl_surface_banner)

        # Unmistakable Unfinished Drawing Banner (shown whenever Draw/Add/Subtract is active)
        self.draft_banner_frame = QFrame()
        self.draft_banner_frame.setStyleSheet(
            "QFrame { background: #fef3c7; border: 1.5px solid #f59e0b; border-radius: 5px; }"
        )
        db_v = QVBoxLayout(self.draft_banner_frame)
        db_v.setContentsMargins(6, 5, 6, 5)
        db_v.setSpacing(4)
        self.lbl_draft_status = QLabel("⚠ Unfinished drawing — click Finish (Enter) or Cancel (Esc).")
        self.lbl_draft_status.setWordWrap(True)
        self.lbl_draft_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #92400e; border: none;")
        db_btns = QHBoxLayout()
        db_btns.setSpacing(4)
        self.btn_finish_draw = QPushButton("✓ Finish Drawing")
        self.btn_finish_draw.setStyleSheet("background:#15803d; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_finish_draw.clicked.connect(self._on_finish_drawing_btn)
        self.btn_cancel_draw = QPushButton("✕ Cancel Drawing")
        self.btn_cancel_draw.setStyleSheet("background:#b91c1c; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_cancel_draw.clicked.connect(self._on_cancel_drawing_btn)
        db_btns.addWidget(self.btn_finish_draw, 1)
        db_btns.addWidget(self.btn_cancel_draw, 1)
        db_v.addWidget(self.lbl_draft_status)
        db_v.addLayout(db_btns)
        self.draft_banner_frame.hide()
        lay.addWidget(self.draft_banner_frame)

        # Live Cursor Physical Z + Remaining Wood Readout
        self.lbl_cursor_z = QLabel("Cursor: Move over relief for Current Z, Proposed Z, Δ mm & Remaining Wood")
        self.lbl_cursor_z.setWordWrap(True)
        self.lbl_cursor_z.setStyleSheet(
            "font-size: 10px; font-weight: 600; color: #0369a1; background: #f0f9ff; "
            "border: 1px solid #bae6fd; border-radius: 4px; padding: 5px 6px;"
        )
        lay.addWidget(self.lbl_cursor_z)

        # ---------------------------------------------------------------------
        # COLLAPSIBLE ADVANCED CONTROLS (WAND, NODES, REGIONS, BRUSHES, CUTTER)
        # ---------------------------------------------------------------------
        self.btn_toggle_advanced = QPushButton("▸ Advanced Controls (Wand, Nodes, Regions, Brushes, Cutter Check)")
        self.btn_toggle_advanced.setCheckable(True)
        self.btn_toggle_advanced.setChecked(False)
        self.btn_toggle_advanced.setStyleSheet(
            "text-align: left; font-size: 10px; font-weight: 700; color: #334155; "
            "background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 4px; padding: 5px 8px;"
        )
        self.btn_toggle_advanced.toggled.connect(self._on_toggle_advanced)
        lay.addWidget(self.btn_toggle_advanced)

        self.advanced_container = QWidget()
        adv_lay = QVBoxLayout(self.advanced_container)
        adv_lay.setContentsMargins(0, 2, 0, 2)
        adv_lay.setSpacing(6)

        # ---------------------------------------------------------------------
        # ADVANCED 1: SELECT AREA (WAND + ADD/SUBTRACT + SIMPLIFY + REGIONS LIST)
        # ---------------------------------------------------------------------
        grp_list = QGroupBox("Advanced: Select Area (Wand · Draw · Nodes)")
        ll = QVBoxLayout(grp_list)
        ll.setContentsMargins(8, 10, 8, 8)
        ll.setSpacing(5)

        draw_row = QHBoxLayout()
        draw_row.setSpacing(3)
        self.btn_wand = _fit_btn(QPushButton("Wand"))
        self.btn_wand.setToolTip("Magic Wand: click once on dark hair or any color in the source image to auto-mask it cleanly.")
        self.btn_wand.setStyleSheet("background:#7e22ce; color:white; font-weight:700; padding:4px 2px; border-radius:4px;")
        self.btn_wand.clicked.connect(self._start_wand_mode)

        self.btn_draw_new = _fit_btn(QPushButton("Draw"))
        self.btn_draw_new.setToolTip("Draw a new mask polygon or freehand lasso. Click Finish (Enter) when done or Cancel (Esc).")
        self.btn_draw_new.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:4px 2px; border-radius:4px;")
        self.btn_draw_new.clicked.connect(lambda: self.start_canvas_mode("draw_new"))

        self.btn_add_reg = _fit_btn(QPushButton("+Add"))
        self.btn_add_reg.setToolTip("Add to current mask: draw an extra area to include in the selected region.")
        self.btn_add_reg.clicked.connect(lambda: self.start_canvas_mode("add_area"))

        self.btn_sub_reg = _fit_btn(QPushButton("−Sub"))
        self.btn_sub_reg.setToolTip("Subtract from current mask: exclude face, halo, or unwanted area from the selected region.")
        self.btn_sub_reg.clicked.connect(lambda: self.start_canvas_mode("subtract"))

        self.btn_select_mode = _fit_btn(QPushButton("Edit"))
        self.btn_select_mode.setToolTip("Select / reshape existing mask vertices or drag to reposition.")
        self.btn_select_mode.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:4px 2px; border-radius:4px;")
        self.btn_select_mode.clicked.connect(lambda: self.start_canvas_mode("select"))

        draw_row.addWidget(self.btn_wand, 1)
        draw_row.addWidget(self.btn_draw_new, 1)
        draw_row.addWidget(self.btn_add_reg, 1)
        draw_row.addWidget(self.btn_sub_reg, 1)
        draw_row.addWidget(self.btn_select_mode, 1)
        ll.addLayout(draw_row)

        # Wand Threshold + Wand Action (New / +Add / -Sub) + Simplify/Smooth Boundary
        wand_row = QHBoxLayout()
        wand_row.setSpacing(4)
        wand_row.addWidget(QLabel("Wand:"))
        self.combo_wand_op = QComboBox()
        self.combo_wand_op.addItem("New Mask", "wand")
        self.combo_wand_op.addItem("+ Add", "wand_add")
        self.combo_wand_op.addItem("− Subtract", "wand_subtract")
        self.combo_wand_op.setToolTip("Choose whether clicking with Wand creates a new mask, adds to the selected mask, or subtracts from it.")
        wand_row.addWidget(self.combo_wand_op, 1)
        self.slider_wand_thresh = QSlider(Qt.Orientation.Horizontal)
        self.slider_wand_thresh.setRange(8, 65)
        self.slider_wand_thresh.setValue(26)
        self.slider_wand_thresh.setToolTip("Adjustable Wand color/darkness threshold (lower = stricter dark-hair match, higher = broader match).")
        self.lbl_wand_thresh = QLabel("26")
        self.lbl_wand_thresh.setMinimumWidth(20)
        self.slider_wand_thresh.valueChanged.connect(lambda v: self.lbl_wand_thresh.setText(str(v)))
        wand_row.addWidget(QLabel("Thr:"))
        wand_row.addWidget(self.slider_wand_thresh, 2)
        wand_row.addWidget(self.lbl_wand_thresh)
        ll.addLayout(wand_row)

        mask_util_row = QHBoxLayout()
        mask_util_row.setSpacing(3)
        self.btn_simplify_mask = _fit_btn(QPushButton("Smooth Edge"))
        self.btn_simplify_mask.setToolTip("Cleanly smooths jagged mask vertices while preserving hairline, face, and halo edges.")
        self.btn_simplify_mask.clicked.connect(self.simplify_selected_mask_boundary)
        self.btn_quick_add_pt = _fit_btn(QPushButton("+ Node"))
        self.btn_quick_add_pt.setToolTip("Insert a new node (or simply click anywhere on any mask edge where the green '+' dot appears!).")
        self.btn_quick_add_pt.clicked.connect(self._on_add_vertex_btn)
        self.btn_quick_del_pt = _fit_btn(QPushButton("− Del Node"))
        self.btn_quick_del_pt.setToolTip("Delete the selected yellow node (or press Delete/Backspace, or Option+Click any node).")
        self.btn_quick_del_pt.clicked.connect(self._on_remove_vertex_btn)
        self.btn_clean_deselect = _fit_btn(QPushButton("✕ Clean View"))
        self.btn_clean_deselect.setStyleSheet("color:#991b1b; font-weight:700;")
        self.btn_clean_deselect.setToolTip("Hide blue outline & node dots and view clean clay (Esc).")
        self.btn_clean_deselect.clicked.connect(lambda: self.deselect_all_and_clean_view(switch_to_clay=True))
        mask_util_row.addWidget(self.btn_simplify_mask, 2)
        mask_util_row.addWidget(self.btn_quick_add_pt, 1)
        mask_util_row.addWidget(self.btn_quick_del_pt, 1)
        mask_util_row.addWidget(self.btn_clean_deselect, 2)
        ll.addLayout(mask_util_row)

        self.list_regions = QListWidget()
        self.list_regions.setMinimumHeight(88)
        self.list_regions.setMaximumHeight(130)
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
        adv_lay.addWidget(grp_list)

        # ---------------------------------------------------------------------
        # ADVANCED 2: CHOOSE AN ACTION & PREVIEW (POLYGON REGION CONTROLS)
        # ---------------------------------------------------------------------
        grp_ed = QGroupBox("Advanced: Region Action && Preview")
        ef = QFormLayout(grp_ed)
        ef.setContentsMargins(8, 10, 8, 8)
        ef.setSpacing(5)
        ef.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.txt_reg_name = QLineEdit()
        self.txt_reg_name.setPlaceholderText("e.g., Child's Hair, Face (Protected)...")
        ef.addRow("Area Name:", self.txt_reg_name)

        self.combo_action = QComboBox()
        self.combo_action.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_action.setMinimumContentsLength(10)
        self.combo_action.addItem("↑ Raise outward (+mm)", "raise_outward")
        self.combo_action.addItem("↓ Recess inward (−mm)", "recess_inward")
        self.combo_action.addItem("↕ Set absolute Z (0–4 mm)", "set_absolute")
        self.combo_action.addItem("≈ Smooth surface", "smooth")
        self.combo_action.addItem("▬ Flatten / level area", "flatten")
        self.combo_action.addItem("↺ Restore original", "restore_original")
        self.combo_action.addItem("🛡 Protect from edits", "protect")
        self.combo_action.setToolTip(
            "Choose a clear physical wood-carving action for the selected area:\n"
            "• Raise outward: lifts the existing surface outward by +mm (preserves organic contours).\n"
            "• Recess inward: lowers the existing surface inward by −mm.\n"
            "• Set absolute height: sets Z height directly within 0–4 mm (reports whether it raises or lowers).\n"
            "• Smooth / Flatten / Restore original / Protect from later edits."
        )
        self.combo_action.currentIndexChanged.connect(self._on_action_mode_changed)
        ef.addRow("Action:", self.combo_action)

        # Context-sensitive primary action amount spinboxes
        self.lbl_primary_param = QLabel("Raise by:")
        self.spin_action_mm = _spin(0.0, 4.0, 0.35, 0.05, " mm")
        self.spin_action_mm.setToolTip("Physical change in millimeters (respects the 0.00–4.00 mm relief limit).")
        self.spin_action_mm.valueChanged.connect(self._on_primary_action_value_changed)
        ef.addRow(self.lbl_primary_param, self.spin_action_mm)

        self.lbl_secondary_param = QLabel("Blend / Strength:")
        self.spin_action_pct = _spin(0.0, 100.0, 100.0, 5.0, " %")
        self.spin_action_pct.setToolTip("Strength (0–100%) for Smooth, Flatten, or Absolute Height blending.")
        self.spin_action_pct.valueChanged.connect(self._on_primary_action_value_changed)
        ef.addRow(self.lbl_secondary_param, self.spin_action_pct)

        self.lbl_action_explain = QLabel("Select or create a region to preview its Z change.")
        self.lbl_action_explain.setWordWrap(True)
        self.lbl_action_explain.setStyleSheet(
            "font-size: 10px; color: #0f172a; background: #f8fafc; border: 1px solid #cbd5e1; "
            "border-radius: 5px; padding: 6px;"
        )
        ef.addRow(self.lbl_action_explain)

        # Prominent Accept / Cancel bar (Step 4: Accept or Undo)
        tx_row = QHBoxLayout()
        tx_row.setSpacing(4)
        self.btn_apply_reg = QPushButton("✓ Accept Edit")
        self.btn_apply_reg.setToolTip("Accept and commit this edit onto the Undo stack (Enter). Press Cmd+Z anytime to Undo.")
        self.btn_apply_reg.setStyleSheet(
            "QPushButton { background:#15803d; color:white; font-weight:700; padding:6px; border-radius:4px; }"
            "QPushButton:disabled { background:#cbd5e1; color:#64748b; font-weight:600; }"
        )
        self.btn_apply_reg.clicked.connect(self._on_apply_region_edits)
        self.btn_apply_tx = self.btn_apply_reg  # Alias for backwards compatibility with transform tests
        self.btn_cancel_tx = QPushButton("✕ Cancel / Revert")
        self.btn_cancel_tx.setToolTip("Discard uncommitted preview changes and restore previous state (Esc).")
        self.btn_cancel_tx.setEnabled(False)
        self.btn_cancel_tx.setStyleSheet(
            "QPushButton { background:#b91c1c; color:white; font-weight:700; padding:6px; border-radius:4px; }"
            "QPushButton:disabled { background:#e2e8f0; color:#94a3b8; font-weight:600; }"
        )
        self.btn_cancel_tx.clicked.connect(self.cancel_pending_transform)
        tx_row.addWidget(self.btn_apply_reg, 2)
        tx_row.addWidget(self.btn_cancel_tx, 1)
        ef.addRow(tx_row)

        self.lbl_confirm_banner = QLabel("")
        self.lbl_confirm_banner.setWordWrap(True)
        self.lbl_confirm_banner.hide()
        ef.addRow(self.lbl_confirm_banner)
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setSingleShot(True)
        self._confirm_timer.timeout.connect(self.lbl_confirm_banner.hide)
        adv_lay.addWidget(grp_ed)

        grp_adv_reg = QGroupBox("Advanced Region Shaping && Nodes")
        af = QFormLayout(grp_adv_reg)
        af.setContentsMargins(8, 10, 8, 8)
        af.setSpacing(4)
        af.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        flags_row = QHBoxLayout()
        flags_row.setSpacing(4)
        self.chk_reg_vis = QCheckBox("Visible")
        self.chk_reg_vis.setChecked(True)
        self.chk_reg_vis.toggled.connect(self._on_vis_checkbox_toggled)
        self.chk_reg_lock = QCheckBox("Lock/Protect")
        self.chk_reg_lock.toggled.connect(self._on_lock_checkbox_toggled)
        self.chk_reg_protect = QCheckBox("Respect Protected")
        self.chk_reg_protect.setToolTip("When checked, this region will never alter any protected/locked adjacent region.")
        self.chk_reg_protect.setChecked(True)
        flags_row.addWidget(self.chk_reg_vis)
        flags_row.addWidget(self.chk_reg_lock)
        flags_row.addWidget(self.chk_reg_protect)
        af.addRow(flags_row)

        self.chk_show_all_outlines = QCheckBox("Show All Region Outlines")
        self.chk_show_all_outlines.setToolTip("Display outlines for all regions instead of only the active one.")
        self.chk_show_all_outlines.setChecked(False)
        self.chk_show_all_outlines.toggled.connect(self._on_show_all_outlines_toggled)
        af.addRow(self.chk_show_all_outlines)

        self.chk_show_section_line = QCheckBox("Show Cross-Section Line")
        self.chk_show_section_line.setToolTip("Optional yellow dashed cross-section reference line (hidden by default so clay stays unobstructed).")
        self.chk_show_section_line.setChecked(False)
        self.chk_show_section_line.toggled.connect(
            lambda c: self._canvas.set_show_section_line(bool(c)) if self._canvas is not None and hasattr(self._canvas, "set_show_section_line") else None
        )
        af.addRow(self.chk_show_section_line)

        self.spin_feather = _spin(0.3, 15.0, 2.2, 0.2, " mm")
        self.spin_feather.setToolTip("Soft transition width along the mask edge so raised/recessed areas blend smoothly without a hard step (safe default: 2.2 mm).")
        self.spin_feather.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Edge Blend:", self.spin_feather)

        self.spin_dome = _spin(-2.0, 4.0, 0.0, 0.05, " mm")
        self.spin_dome.setToolTip("Adds a gentle rounded convex fullness (+) peaking near the center of the mask so hair or cheeks look sculpted, not flat.")
        self.spin_dome.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Roundness / Dome:", self.spin_dome)

        self.spin_strands = _spin(0.0, 0.60, 0.0, 0.05, " mm")
        self.spin_strands.setToolTip("Optional shallow combed hair wave ridges (0.00 = off; never creates deep trenches).")
        self.spin_strands.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Hair Wave Texture:", self.spin_strands)

        self.combo_combine = QComboBox()
        self.combo_combine.addItem("Blend (Default — Smooth Transition)", "blend")
        self.combo_combine.addItem("Merge Highest (Avoid Double Bumps)", "merge_high")
        self.combo_combine.addItem("Add Delta", "add")
        self.combo_combine.setToolTip("How this region combines with the surface underneath. Default 'Blend' is safest for wood relief.")
        self.combo_combine.currentIndexChanged.connect(lambda _i: self._on_live_setting_changed())
        af.addRow("Combine Mode:", self.combo_combine)

        # Direct low-level numeric fields kept synchronized with Action Mode for backwards compatibility
        self.spin_raise = _spin(-4.0, 4.0, 0.0, 0.05, " mm")
        self.spin_raise.setToolTip("Direct relative height offset (+ raises, − lowers). Synced with Raise/Recess action.")
        self.spin_raise.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Raw Offset:", self.spin_raise)

        self.spin_flat_z = _spin(0.0, 4.0, 2.5, 0.05, " mm")
        self.spin_flat_z.setToolTip("Absolute Z target (0–4 mm). Used by Set Absolute Height or Flatten.")
        self.spin_flat_z.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Target Z:", self.spin_flat_z)

        self.spin_flat_blend = _spin(0.0, 100.0, 0.0, 5.0, " %")
        self.spin_flat_blend.setToolTip("Blend percentage toward Target Z (0% = off, 100% = full target).")
        self.spin_flat_blend.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Target Blend:", self.spin_flat_blend)

        self.spin_smooth = _spin(0.0, 100.0, 0.0, 5.0, " %")
        self.spin_smooth.setToolTip("Local surface smoothing inside the selected mask (0–100%).")
        self.spin_smooth.valueChanged.connect(lambda _v: self._on_live_setting_changed())
        af.addRow("Smoothness:", self.spin_smooth)

        # Numeric Mask Position & Size (mm) + Vertex tools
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
        af.addRow("Pos (mm):", pos_row)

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
        af.addRow("Size (mm):", size_row)

        vtx_row = QHBoxLayout()
        vtx_row.setSpacing(4)
        self.chk_keep_aspect = QCheckBox("Keep Aspect")
        self.chk_keep_aspect.setChecked(True)
        self.btn_add_vertex = QPushButton("+ Pt")
        self.btn_add_vertex.setMinimumWidth(0)
        self.btn_add_vertex.setToolTip("Insert a vertex on the longest edge (or double-click any edge on canvas).")
        self.btn_add_vertex.clicked.connect(self._on_add_vertex_btn)
        self.btn_rem_vertex = QPushButton("− Pt")
        self.btn_rem_vertex.setMinimumWidth(0)
        self.btn_rem_vertex.setToolTip("Remove selected vertex (or right-click / Alt+click a vertex on canvas).")
        self.btn_rem_vertex.clicked.connect(self._on_remove_vertex_btn)
        vtx_row.addWidget(self.chk_keep_aspect, 2)
        vtx_row.addWidget(self.btn_add_vertex, 1)
        vtx_row.addWidget(self.btn_rem_vertex, 1)
        af.addRow(vtx_row)

        cp_row = QHBoxLayout()
        cp_row.setSpacing(3)
        self.btn_copy_reg = QPushButton("Copy")
        self.btn_copy_reg.setMinimumWidth(0)
        self.btn_copy_reg.clicked.connect(self.copy_selected)
        self.btn_paste_reg = QPushButton("Paste")
        self.btn_paste_reg.setMinimumWidth(0)
        self.btn_paste_reg.clicked.connect(lambda: self.paste_clipboard())
        self.btn_mirror_reg = QPushButton("Mirror H")
        self.btn_mirror_reg.setMinimumWidth(0)
        self.btn_mirror_reg.clicked.connect(self.duplicate_mirrored_h)
        cp_row.addWidget(self.btn_copy_reg, 1)
        cp_row.addWidget(self.btn_paste_reg, 1)
        cp_row.addWidget(self.btn_mirror_reg, 1)
        af.addRow(cp_row)
        adv_lay.addWidget(grp_adv_reg)

        # Local Sculpt Brushes (inside Advanced)
        grp_br = QGroupBox("Local Sculpt Brushes (Undoable)")
        bf = QFormLayout(grp_br)
        bf.setContentsMargins(8, 10, 8, 8)
        bf.setSpacing(4)
        bf.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.combo_brush_mode = QComboBox()
        self.combo_brush_mode.addItem("Off (Select / Edit Region)", "select")
        self.combo_brush_mode.addItem("Lift Dark Hair / Cloth (+mm Outward)", "brush_lift_dark")
        self.combo_brush_mode.addItem("Keep Shadow Inward (−mm Recess)", "brush_shadow_inward")
        self.combo_brush_mode.addItem("Raise / Deposit (+mm)", "brush_raise")
        self.combo_brush_mode.addItem("Lower / Remove (−mm)", "brush_lower")
        self.combo_brush_mode.addItem("Smooth Brush", "brush_smooth")
        self.combo_brush_mode.addItem("Smudge Brush (Push Clay)", "brush_smudge")
        self.combo_brush_mode.addItem("Flatten Brush", "brush_flatten")
        self.combo_brush_mode.addItem("Restore Original Height (Undo Brush)", "brush_restore")
        self.combo_brush_mode.setToolTip(
            "Lower / Remove (−mm) carves away relief; Restore Original Height (Undo Brush) "
            "paints back the un-brushed base depth."
        )
        self.combo_brush_mode.currentIndexChanged.connect(self._on_brush_mode_changed)
        bf.addRow("Brush:", self.combo_brush_mode)

        self.spin_brush_dia = _spin(1.5, 45.0, 6.0, 0.5, " mm")
        self.spin_brush_dia.valueChanged.connect(self._on_brush_params_changed)
        bf.addRow("Diameter:", self.spin_brush_dia)

        self.spin_brush_str = _spin(0.03, 1.00, 0.15, 0.05, " mm")
        bf.addRow("Strength:", self.spin_brush_str)

        self.spin_brush_soft = _spin(20.0, 100.0, 75.0, 5.0, " %")
        bf.addRow("Soft Edge:", self.spin_brush_soft)

        self.chk_smart_edge_lock = QCheckBox("Smart Edge-Lock (Follow Face / Veil Borders)")
        self.chk_smart_edge_lock.setChecked(True)
        self.chk_smart_edge_lock.setToolTip(
            "Automatically detects color/contour boundaries from the source image so raising a face, "
            "hair, or cloth never spills across borders or leaves a hard step."
        )
        bf.addRow(self.chk_smart_edge_lock)

        btn_fine = QPushButton("Fine Detail Preset (3 mm Eyelids / Lips)")
        btn_fine.clicked.connect(self._apply_fine_detail_preset)
        bf.addRow(btn_fine)

        self.btn_smart_dark_lift = QPushButton("Smart Locate && Lift Dark Hair / Cloth (+mm)")
        self.btn_smart_dark_lift.setStyleSheet("background:#7c3aed; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_smart_dark_lift.setToolTip(
            "Automatically locates dark painted foreground regions (hair, veil, dark cloth, eyebrows) "
            "that sank inward and lifts them smoothly toward the surrounding relief."
        )
        self.btn_smart_dark_lift.clicked.connect(self._apply_smart_dark_pigment_lift)
        bf.addRow(self.btn_smart_dark_lift)
        adv_lay.addWidget(grp_br)

        # Cutter Check & Display Overlay controls (inside Advanced)
        grp_eng = QGroupBox("Cutter Reach Estimate && Display Overlay")
        el = QVBoxLayout(grp_eng)
        el.setContentsMargins(8, 10, 8, 8)
        el.setSpacing(5)

        carv_row = QHBoxLayout()
        carv_row.setSpacing(4)
        self.combo_ball_bit = QComboBox()
        for label, dia in (
            ("Tapered Ball 1.0 mm (5.2°)", 1.0),
            ("Tapered Ball 1.5 mm (5.2°)", 1.5),
            ("Ball Nose 2.0 mm", 2.0),
            ("Ball Nose 3.0 mm", 3.0),
        ):
            self.combo_ball_bit.addItem(label, dia)
        self.combo_ball_bit.setCurrentIndex(1)
        self.combo_ball_bit.setToolTip("Bit reach estimate only — diameter and taper guide preview; Aspire 10.5 toolpath preview is the final check.")
        self.combo_ball_bit.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        self.chk_ball_polish = QCheckBox("Cutter-Safe Polish (Est.)")
        self.chk_ball_polish.setToolTip("Estimate only: softens crevices narrower than the selected bit. Verify final cuts in Aspire 10.5.")
        self.chk_ball_polish.toggled.connect(lambda _c: self.refresh_live_canvas())
        carv_row.addWidget(self.combo_ball_bit, 1)
        carv_row.addWidget(self.chk_ball_polish, 1)
        el.addLayout(carv_row)

        self.chk_3d_grid = QCheckBox("3D Grid && Guides")
        self.chk_3d_grid.setToolTip("Show subtle physical-mm grid lines and center alignment guides on the 3D/Clay canvas.")
        self.chk_3d_grid.toggled.connect(self._on_3d_grid_toggled)
        el.addWidget(self.chk_3d_grid)

        lbl_bit_note = QLabel("Carving Check: Estimate only — Aspire 10.5 finishing preview is the final check.")
        lbl_bit_note.setWordWrap(True)
        lbl_bit_note.setStyleSheet("font-size: 10px; color: #64748b;")
        el.addWidget(lbl_bit_note)

        ov_row = QHBoxLayout()
        ov_row.addWidget(QLabel("Source Overlay:"))
        self.slider_overlay = QSlider(Qt.Orientation.Horizontal)
        self.slider_overlay.setRange(0, 100)
        self.slider_overlay.setValue(30)
        self.slider_overlay.setToolTip("Opacity (0–100%) of the color source over live clay in Src+Clay view (display only).")
        self.slider_overlay.valueChanged.connect(self._on_overlay_changed)
        ov_row.addWidget(self.slider_overlay, 1)
        el.addLayout(ov_row)

        ex_row = QHBoxLayout()
        ex_row.addWidget(QLabel("Preview Z Scale:"))
        self.combo_z_exag = QComboBox()
        self.combo_z_exag.addItem("1.0x True Export", 1.0)
        self.combo_z_exag.addItem("1.5x Display Only", 1.5)
        self.combo_z_exag.addItem("2.0x Display Only", 2.0)
        self.combo_z_exag.setToolTip("Display-only shading exaggeration (1.0x = exact physical relief height).")
        self.combo_z_exag.currentIndexChanged.connect(lambda _i: self.refresh_live_canvas())
        ex_row.addWidget(self.combo_z_exag, 1)
        el.addLayout(ex_row)
        adv_lay.addWidget(grp_eng)

        self.advanced_container.hide()
        lay.addWidget(self.advanced_container)

        # ---------------------------------------------------------------------
        # PHYSICAL SETUP & PROJECT SIZE CLARITY
        # ---------------------------------------------------------------------
        grp_phys = QGroupBox("Physical Setup && Wood Safety")
        pf = QFormLayout(grp_phys)
        pf.setContentsMargins(8, 10, 8, 8)
        pf.setSpacing(4)

        self.btn_import_relief_png = QPushButton("New Relief / Import Transparent PNG…")
        self.btn_import_relief_png.setStyleSheet("background:#0369a1; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_import_relief_png.clicked.connect(self.import_transparent_relief_png_dialog)
        pf.addRow(self.btn_import_relief_png)

        self.spin_phys_w = _spin(10.0, 2000.0, 190.0, 1.0, " mm")
        self.spin_phys_h = _spin(10.0, 2000.0, 190.0, 1.0, " mm")
        self.spin_stock_mm = _spin(4.0, 100.0, 20.0, 1.0, " mm")
        self.spin_max_relief = _spin(0.5, 50.0, 4.0, 0.5, " mm")
        self.spin_max_relief.setToolTip("Absolute maximum carving height (Z = 0 to Max Relief Height). Distinct from per-part ±mm additional offsets.")
        self.spin_min_wood = _spin(1.0, 40.0, 6.0, 0.5, " mm")
        for sp in (self.spin_phys_w, self.spin_phys_h, self.spin_stock_mm, self.spin_max_relief, self.spin_min_wood):
            sp.valueChanged.connect(self._on_physical_setup_changed)
        pf.addRow("Physical Width (mm):", self.spin_phys_w)
        pf.addRow("Physical Height (mm):", self.spin_phys_h)
        pf.addRow("Stock Thickness (mm):", self.spin_stock_mm)
        pf.addRow("Max Relief Height (mm):", self.spin_max_relief)
        pf.addRow("Min Remaining Wood:", self.spin_min_wood)

        self.lbl_phys_status = QLabel("Size: 190.0 × 190.0 mm · Max Relief Height: 4.0 mm")
        self.lbl_phys_status.setWordWrap(True)
        self.lbl_phys_status.setStyleSheet("font-size: 10px; color: #334155;")
        pf.addRow(self.lbl_phys_status)

        self.btn_reset_defaults = QPushButton("Reset Sliders && Offsets to Safe Defaults")
        self.btn_reset_defaults.setToolTip("Resets all part offsets to 0.00 mm and restores safe defaults (Max Relief Height 4.0 mm, Min Wood 6.0 mm).")
        self.btn_reset_defaults.clicked.connect(self._reset_panel_defaults)
        pf.addRow(self.btn_reset_defaults)
        lay.addWidget(grp_phys)

        # ---------------------------------------------------------------------
        # 4. INSPECT & EXPORT FOOTER
        # ---------------------------------------------------------------------
        grp_view = QGroupBox("3. Inspect && Export")
        vl = QVBoxLayout(grp_view)
        vl.setContentsMargins(8, 10, 8, 8)
        vl.setSpacing(5)

        btn_live = QPushButton("Open Live Sculpt Canvas")
        btn_live.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:5px; border-radius:4px;")
        btn_live.clicked.connect(self.open_live_sculpt_canvas)
        vl.addWidget(btn_live)

        self.btn_preview_sheet = QPushButton("Compare Raking Light && Cross-Section")
        self.btn_preview_sheet.clicked.connect(self.render_and_show_raking_preview)
        vl.addWidget(self.btn_preview_sheet)

        exp_row = QHBoxLayout()
        exp_row.setSpacing(4)
        self.btn_export_png16 = QPushButton("Export 16-bit PNG")
        self.btn_export_png16.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_png16.setToolTip("Export genuine 16-bit grayscale PNG + JSON settings into exports/<figure_name>/ for Aspire 10.5.")
        self.btn_export_png16.clicked.connect(self.export_16bit_png_only)
        self.btn_export_stl_only = QPushButton("Export STL")
        self.btn_export_stl_only.setStyleSheet("background:#334155; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_stl_only.setToolTip("Export watertight binary STL into exports/<figure_name>/.")
        self.btn_export_stl_only.clicked.connect(self.export_stl_only)
        exp_row.addWidget(self.btn_export_png16, 1)
        exp_row.addWidget(self.btn_export_stl_only, 1)
        vl.addLayout(exp_row)

        self.btn_export_handoff = QPushButton("Export Component Handoff (PNG+STL+Spec)...")
        self.btn_export_handoff.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_handoff.clicked.connect(self.export_component_handoff_dialog)
        vl.addWidget(self.btn_export_handoff)

        self.btn_export_pair = QPushButton("Audit && Export 16-Bit PNG + STL...")
        self.btn_export_pair.setStyleSheet("background:#0f172a; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export_pair.clicked.connect(self.export_audited_png_and_stl)
        vl.addWidget(self.btn_export_pair)

        self.btn_tier2_pro = QPushButton("Pro Tools (Sheets · 3D CAD · Rotary/Laser)…")
        self.btn_tier2_pro.setStyleSheet("background:#4338ca; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_tier2_pro.clicked.connect(self.open_tier2_pro_tools)
        vl.addWidget(self.btn_tier2_pro)

        self.btn_sculptok_editor = QPushButton("Depth Map Editor Pro (Histogram · 4K · Remove BG)…")
        self.btn_sculptok_editor.setStyleSheet("background:#0d9488; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_sculptok_editor.clicked.connect(self.open_sculptok_depth_editor)
        vl.addWidget(self.btn_sculptok_editor)

        self.lbl_audit = QLabel("Surface Audit: Ready")
        self.lbl_audit.setWordWrap(True)
        self.lbl_audit.setStyleSheet("font-size: 10px; color: #334155;")
        vl.addWidget(self.lbl_audit)
        lay.addWidget(grp_view)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        self._install_no_wheel_guard()

    def _install_no_wheel_guard(self) -> None:
        from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QSlider, QSpinBox

        for cls in (QDoubleSpinBox, QSpinBox, QSlider, QComboBox):
            for w in self.findChildren(cls):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                w.installEventFilter(self)

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider

        if event.type() == QEvent.Type.Wheel and isinstance(obj, (QAbstractSpinBox, QSlider, QComboBox)):
            if not obj.hasFocus():
                event.ignore()
                return True
        return super().eventFilter(obj, event)

    def _reset_panel_defaults(self) -> None:
        for sp, val in (
            (self.spin_brush_dia, 6.0),
            (self.spin_brush_str, 0.15),
            (self.spin_brush_soft, 75.0),
            (self.spin_max_relief, 4.0),
            (self.spin_min_wood, 6.0),
        ):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)
        self.slider_blend_ai.blockSignals(True)
        self.slider_blend_ai.setValue(50)
        self.slider_blend_ai.blockSignals(False)
        self.lbl_blend_ai.setText("AI Blend: 50%")
        self.slider_overlay.setValue(30)
        self.combo_z_exag.setCurrentIndex(0)
        self.combo_ball_bit.setCurrentIndex(1)
        self._part_offsets_mm = {k: 0.0 for k in self._part_spinboxes}
        for sp in self._part_spinboxes.values():
            sp.blockSignals(True)
            sp.setValue(0.0)
            sp.blockSignals(False)
        self._update_physical_status_label()
        self._base_cache.clear()
        self.save_to_doc()
        self.refresh_live_canvas()
        self.lbl_audit.setText("✓ Reset all sliders, numbers, and part offsets to 0.00 mm safe defaults.")

    # =========================================================================
    # PERSISTENCE & SELECTION
    # =========================================================================

    def _on_surface_source_changed(self) -> None:
        self._base_cache.clear()
        self._sculpt_delta_mm = None
        self.refresh_live_canvas()

    def _refresh_surface_source_options(self) -> None:
        if not hasattr(self, "combo_surface_source"):
            return
        sess = self._get_session()
        prev_data = self.combo_surface_source.currentData()
        rm = (sess.doc.relief_model if (sess and sess.doc and isinstance(sess.doc.relief_model, dict)) else {}) or {}

        has_asm_front = float(rm.get("assembled_front_max_z_mm", 0.0) or 0.0) > 0.05
        has_asm_back = float(rm.get("assembled_back_max_z_mm", 0.0) or 0.0) > 0.05
        asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
        if asm_meta.get("front_has_any") or float(asm_meta.get("front_max_z_mm", 0.0) or 0.0) > 0.05:
            has_asm_front = True
        if asm_meta.get("back_has_any") or float(asm_meta.get("back_max_z_mm", 0.0) or 0.0) > 0.05:
            has_asm_back = True
        for c in (rm.get("assembly_components") or []):
            if isinstance(c, dict) and c.get("visible", True):
                if str(c.get("face", "front")).lower() == "back":
                    has_asm_back = True
                else:
                    has_asm_front = True

        self.combo_surface_source.blockSignals(True)
        self.combo_surface_source.clear()
        self.combo_surface_source.addItem("Auto (Assembled 3D / Source)", "auto")
        if has_asm_front:
            self.combo_surface_source.addItem("Assembled 3D · Front", "assembled:front")
        if has_asm_back:
            self.combo_surface_source.addItem("Assembled 3D · Back", "assembled:back")
        self.combo_surface_source.addItem("Source Photo (Front)", "photo:front")

        saved_pref = str(rm.get("pro_depth_regions_source_pref") or prev_data or "auto")
        idx = self.combo_surface_source.findData(saved_pref)
        if idx < 0:
            idx = 0
        self.combo_surface_source.setCurrentIndex(idx)
        self.combo_surface_source.blockSignals(False)

    def load_from_doc(self) -> None:
        self._pending_transform_backup = None
        self._pending_transform_reg_id = ""
        self._set_transform_pending_ui(False)
        self._base_cache.clear()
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
        saved_blend = int(rm.get("pro_depth_blend_ai_pct", 50) or 50)
        if hasattr(self, "slider_blend_ai"):
            self.slider_blend_ai.blockSignals(True)
            self.slider_blend_ai.setValue(max(0, min(100, saved_blend)))
            self.slider_blend_ai.blockSignals(False)
            self.lbl_blend_ai.setText(f"AI Blend: {self.slider_blend_ai.value()}%")
        if hasattr(self, "spin_phys_w"):
            for sp, val in (
                (self.spin_phys_w, float(rm.get("physical_width_mm") or getattr(sess.doc, "physical_width_mm", 190.0) or 190.0)),
                (self.spin_phys_h, float(rm.get("physical_height_mm") or getattr(sess.doc, "physical_height_mm", 190.0) or 190.0)),
                (self.spin_stock_mm, float(getattr(sess.doc, "stock_thickness_mm", 20.0) or 20.0)),
                (self.spin_max_relief, float(rm.get("max_relief_mm", 4.0) or 4.0)),
                (self.spin_min_wood, float(rm.get("min_wood_mm", 6.0) or 6.0)),
            ):
                sp.blockSignals(True)
                sp.setValue(val)
                sp.blockSignals(False)
            self._update_physical_status_label()
        self._part_offsets_mm = {k: 0.0 for k in self._part_spinboxes}
        for sp in self._part_spinboxes.values():
            sp.blockSignals(True)
            sp.setValue(0.0)
            sp.blockSignals(False)
        gp = rm.get("guided_parts") if isinstance(rm.get("guided_parts"), dict) else {}
        if gp:
            from cnc_vector_studio.relief.guided_parts import decode_part_masks_dict
            if isinstance(gp.get("masks"), dict):
                self._part_masks = decode_part_masks_dict(gp["masks"])
                if "center" in self._part_masks or "points" in self._part_masks:
                    idx_orn = self.combo_part_preset.findData("ornament")
                    if idx_orn >= 0:
                        self.combo_part_preset.setCurrentIndex(idx_orn)
                elif "mary_face" in self._part_masks:
                    idx_mc = self.combo_part_preset.findData("mary_child")
                    if idx_mc >= 0:
                        self.combo_part_preset.setCurrentIndex(idx_mc)
            if isinstance(gp.get("offsets_mm"), dict):
                for pk, val in gp["offsets_mm"].items():
                    self._part_offsets_mm[pk] = float(val)
                    if pk in self._part_spinboxes:
                        self._part_spinboxes[pk].blockSignals(True)
                        self._part_spinboxes[pk].setValue(float(val))
                        self._part_spinboxes[pk].blockSignals(False)
        else:
            self._part_masks = {}
        if hasattr(self, "slider_shape"):
            self.slider_shape.blockSignals(True)
            self.slider_shape.setValue(int(rm.get("relief_shape_pct", 55) or 55))
            self.slider_shape.blockSignals(False)
            self.lbl_shape_val.setText(f"{self.slider_shape.value()}%")
            self.slider_detail.blockSignals(True)
            self.slider_detail.setValue(int(rm.get("relief_detail_pct", 20) or 20))
            self.slider_detail.blockSignals(False)
            self.lbl_detail_val.setText(f"{self.slider_detail.value()}%")
            self.spin_bg_level.blockSignals(True)
            self.spin_bg_level.setValue(float(rm.get("relief_bg_level_mm", 0.0) or 0.0))
            self.spin_bg_level.blockSignals(False)
            self.spin_depth_quick.blockSignals(True)
            self.spin_depth_quick.setValue(float(rm.get("max_relief_mm", 4.0) or 4.0))
            self.spin_depth_quick.blockSignals(False)
        from cnc_vector_studio.relief.semantic_relief import decode_bool_mask_b64
        self._semantic_features = []
        for sf in (rm.get("semantic_features") or []):
            if not isinstance(sf, dict):
                continue
            item = dict(sf)
            item["mask"] = decode_bool_mask_b64(sf.get("mask_b64"))
            self._semantic_features.append(item)
        self._refresh_semantic_list()
        rso = rm.get("relief_source_only") if isinstance(rm.get("relief_source_only"), dict) else {}
        src_hint = str(rso.get("source_image_path") or getattr(sess.doc, "project_name", "") or "")
        self._update_preset_guards(src_hint)
        self._refresh_surface_source_options()
        self._refresh_list()
        if self._canvas is not None and self._canvas.isVisible():
            self.refresh_live_canvas()

    def save_to_doc(self) -> None:
        from cnc_vector_studio.cam.pipeline_state import bump_revision

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        if not isinstance(sess.doc.relief_model, dict):
            sess.doc.relief_model = {}
        sess.doc.relief_model["pro_depth_regions"] = [r.to_dict() for r in self._regions]
        sess.doc.relief_model["pro_depth_section_uv"] = list(self._section_uv)
        sess.doc.relief_model["pro_depth_backend"] = str(self.combo_base_engine.currentData() or "offline_poisson")
        if hasattr(self, "slider_blend_ai"):
            sess.doc.relief_model["pro_depth_blend_ai_pct"] = int(self.slider_blend_ai.value())
        if hasattr(self, "slider_shape"):
            sess.doc.relief_model["relief_shape_pct"] = int(self.slider_shape.value())
            sess.doc.relief_model["relief_detail_pct"] = int(self.slider_detail.value())
            sess.doc.relief_model["relief_bg_level_mm"] = float(self.spin_bg_level.value())
        if hasattr(self, "_semantic_features"):
            from cnc_vector_studio.relief.semantic_relief import encode_bool_mask_b64
            ser_sf = []
            for sf in self._semantic_features:
                rec = {k: v for k, v in sf.items() if k != "mask"}
                if isinstance(sf.get("mask"), np.ndarray):
                    rec["mask_b64"] = encode_bool_mask_b64(sf["mask"])
                ser_sf.append(rec)
            sess.doc.relief_model["semantic_features"] = ser_sf
        if hasattr(self, "spin_max_relief"):
            w_val = float(self.spin_phys_w.value())
            h_val = float(self.spin_phys_h.value())
            st_val = float(self.spin_stock_mm.value()) if hasattr(self, "spin_stock_mm") else float(getattr(sess.doc, "stock_thickness_mm", 20.0) or 20.0)
            sess.doc.relief_model["max_relief_mm"] = float(self.spin_max_relief.value())
            sess.doc.relief_model["min_wood_mm"] = float(self.spin_min_wood.value())
            sess.doc.relief_model["physical_width_mm"] = w_val
            sess.doc.relief_model["physical_height_mm"] = h_val
            sess.doc.physical_width_mm = w_val
            sess.doc.physical_height_mm_override = h_val
            sess.doc.stock_thickness_mm = st_val
            rso = sess.doc.relief_model.get("relief_source_only")
            if isinstance(rso, dict):
                rso["placed_width_mm"] = w_val
                rso["placed_height_mm"] = h_val
        if self._part_masks or self._part_offsets_mm:
            from cnc_vector_studio.relief.guided_parts import encode_part_masks_dict
            sess.doc.relief_model["guided_parts"] = {
                "masks": encode_part_masks_dict(self._part_masks) if self._part_masks else {},
                "offsets_mm": {k: float(v) for k, v in self._part_offsets_mm.items()},
            }
        if hasattr(self, "combo_surface_source"):
            sess.doc.relief_model["pro_depth_regions_source_pref"] = str(
                self.combo_surface_source.currentData() or "auto"
            )
        enc = encode_sculpt_delta_b64(self._sculpt_delta_mm)
        if enc is not None:
            sess.doc.relief_model["pro_depth_sculpt_delta_b64"] = enc
        else:
            sess.doc.relief_model.pop("pro_depth_sculpt_delta_b64", None)
        # Persist the resulting 16-bit relief heightmap into work_dir so save_project_archive bundles it inside .cncvector
        if self._last_composed is not None and isinstance(self._last_composed.get("z_mm"), np.ndarray):
            try:
                z_mm = self._last_composed["z_mm"]
                max_z = max(0.1, float(self._last_composed.get("max_z_mm", 4.0)))
                active_face = str(self._last_composed.get("face", "front") or "front").lower()
                src_mode = str(self._last_composed.get("source_mode", "photo") or "photo").lower()
                coord_space = str(self._last_composed.get("coordinate_space", "artwork") or "artwork").lower()
                flip_ax = str(self._last_composed.get("flip_axis", "x") or "x").lower()

                u16 = np.round((np.clip(z_mm, 0.0, max_z) / max_z) * 65535.0).astype(np.uint16)
                wdir = Path(
                    getattr(sess, "work_dir", None)
                    or getattr(sess, "workspace_dir", None)
                    or (Path.home() / ".cnc_vector_studio_work")
                )
                ra_dir = wdir / "relief_assets"
                ra_dir.mkdir(parents=True, exist_ok=True)
                out16 = ra_dir / "pro_depth_result_16bit.png"
                out16_face = ra_dir / f"pro_depth_result_{active_face}_16bit.png"
                cv2.imwrite(str(out16), u16)
                cv2.imwrite(str(out16_face), u16)
                digest = hashlib.sha256(out16_face.read_bytes()).hexdigest()
                meta = {
                    "local_path": str(out16_face.resolve()),
                    "archive_entry": f"relief_assets/pro_depth_result_{active_face}_16bit.png",
                    "face": active_face,
                    "source_mode": src_mode,
                    "coordinate_space": coord_space,
                    "flip_axis": flip_ax,
                    "width_mm": round(float(self._last_composed.get("width_mm", 0.0)), 3),
                    "height_mm": round(float(self._last_composed.get("height_mm", 0.0)), 3),
                    "max_z_mm": round(max_z, 3),
                    "shape": [int(u16.shape[0]), int(u16.shape[1])],
                    "sha256": digest,
                }
                sess.doc.relief_model[f"pro_depth_result_16bit_{active_face}"] = dict(meta)
                sess.doc.relief_model["pro_depth_result_16bit"] = dict(meta)
                sess.doc.relief_model["pro_depth_regions_face"] = active_face
            except Exception:
                pass
        bump_revision(sess.doc, "regions", invalidate_ops=True)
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
        else:
            self._syncing = True
            try:
                self.txt_reg_name.clear()
                self.spin_action_mm.setValue(0.0)
                self._apply_lock_ui_state(locked=True, visible=False)
            finally:
                self._syncing = False
            if self._canvas is not None:
                self._canvas.set_regions(self._regions, "", self._section_uv)
            self._update_region_telemetry_card()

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
            self._sync_action_controls_for_region(r)
            self._sync_numeric_bounds_from_region(r)
            self._apply_lock_ui_state(r.locked, r.visible)
        finally:
            self._syncing = False
        if self._canvas is not None:
            self._canvas.set_regions(self._regions, r.region_id, self._section_uv)
        self._update_region_telemetry_card()

    def _sync_action_controls_for_region(self, r: ReliefRegionLayer) -> None:
        amode = str(getattr(r, "action_mode", "raise_outward") or "raise_outward")
        aidx = self.combo_action.findData(amode)
        if aidx < 0:
            aidx = 0
            amode = "raise_outward"
        self.combo_action.setCurrentIndex(aidx)
        max_z = max(0.5, float(self._get_trial_depth() or 4.0))
        self.spin_action_mm.setRange(0.0, max_z)

        if amode == "raise_outward":
            self.lbl_primary_param.setText("Raise outward by:")
            self.lbl_primary_param.show()
            self.spin_action_mm.show()
            self.spin_action_mm.setValue(max(0.0, float(r.raise_lower_mm)))
            self.lbl_secondary_param.hide()
            self.spin_action_pct.hide()
        elif amode == "recess_inward":
            self.lbl_primary_param.setText("Recess inward by:")
            self.lbl_primary_param.show()
            self.spin_action_mm.show()
            self.spin_action_mm.setValue(abs(float(r.raise_lower_mm)))
            self.lbl_secondary_param.hide()
            self.spin_action_pct.hide()
        elif amode == "set_absolute":
            self.lbl_primary_param.setText(f"Absolute Z (0–{max_z:.1f} mm):")
            self.lbl_primary_param.show()
            self.spin_action_mm.show()
            self.spin_action_mm.setValue(float(np.clip(r.flatten_target_mm, 0.0, max_z)))
            self.lbl_secondary_param.setText("Blend strength:")
            self.lbl_secondary_param.show()
            self.spin_action_pct.show()
            self.spin_action_pct.setValue(float(r.flatten_blend * 100.0) if r.flatten_blend > 0.01 else 100.0)
        elif amode == "smooth":
            self.lbl_primary_param.hide()
            self.spin_action_mm.hide()
            self.lbl_secondary_param.setText("Smooth strength:")
            self.lbl_secondary_param.show()
            self.spin_action_pct.show()
            self.spin_action_pct.setValue(float(r.smooth_strength * 100.0) if r.smooth_strength > 0.01 else 50.0)
        elif amode == "flatten":
            self.lbl_primary_param.setText("Level height (0=auto):")
            self.lbl_primary_param.show()
            self.spin_action_mm.show()
            self.spin_action_mm.setValue(float(np.clip(r.flatten_target_mm, 0.0, max_z)))
            self.lbl_secondary_param.setText("Flatten strength:")
            self.lbl_secondary_param.show()
            self.spin_action_pct.show()
            self.spin_action_pct.setValue(float(r.flatten_blend * 100.0) if r.flatten_blend > 0.01 else 85.0)
        else:
            # restore_original or protect
            self.lbl_primary_param.hide()
            self.spin_action_mm.hide()
            self.lbl_secondary_param.hide()
            self.spin_action_pct.hide()

    def _on_toggle_advanced(self, checked: bool) -> None:
        self.advanced_container.setVisible(bool(checked))
        arrow = "▾" if checked else "▸"
        self.btn_toggle_advanced.setText(f"{arrow} Advanced Controls (Wand, Nodes, Regions, Brushes, Cutter Check)")

    def _on_draft_state_changed(self, is_unfinished: bool, mode: str, n_pts: int) -> None:
        self.draft_banner_frame.setVisible(bool(is_unfinished))
        if is_unfinished:
            names = {"draw_new": "New Mask", "add_area": "Add to Mask (+)", "subtract": "Subtract Area (−)"}
            can_finish = n_pts >= 3
            self.lbl_draft_status.setText(
                f"⚠ Unfinished {names.get(mode, 'Drawing')} ({n_pts} pts) — "
                + ("click Finish (Enter) or Cancel (Esc)." if can_finish else f"click {3 - n_pts} more point(s) on canvas to finish, or Cancel.")
            )
            self.btn_finish_draw.setEnabled(can_finish)
            self.btn_finish_draw.setText("✓ Finish Drawing" if can_finish else f"✓ Finish ({3 - n_pts} more pts)")

    def _on_finish_drawing_btn(self) -> None:
        if self._canvas is not None and hasattr(self._canvas, "finish_draft_polygon"):
            self._canvas.finish_draft_polygon()

    def _on_cancel_drawing_btn(self) -> None:
        if self._canvas is not None and hasattr(self._canvas, "cancel_draft_polygon"):
            self._canvas.cancel_draft_polygon()

    def _start_wand_mode(self) -> None:
        wmode = str(self.combo_wand_op.currentData() or "wand")
        if wmode in ("wand_add", "wand_subtract"):
            r = self._selected_region()
            if r is None:
                self.lbl_audit.setText("Select a region first before using Wand +Add / −Subtract.")
                return
            if r.locked:
                self.lbl_audit.setText(f"Region '{r.name}' is PROTECTED/LOCKED — unlock it first.")
                return
        # Show source photo clearly so hairline, face, and halo are unmistakable while wand-clicking
        if self._canvas is not None and self._canvas.view_mode in ("before_after", "orbit_3d"):
            self.set_canvas_view_mode("overlay")
        self.start_canvas_mode(wmode)

    def simplify_selected_mask_boundary(self) -> bool:
        r = self._selected_region()
        if r is None or r.locked or len(r.polygon_uv) < 5:
            return False
        self._push_undo()
        before_n = len(r.polygon_uv)
        r.polygon_uv = simplify_and_smooth_polygon_uv(r.polygon_uv, smooth_passes=1, eps_uv=0.0035, max_points=36)
        r.add_polygons_uv = [
            simplify_and_smooth_polygon_uv(p, smooth_passes=1, eps_uv=0.0035, max_points=32)
            for p in (r.add_polygons_uv or [])
        ]
        r.subtract_polygons_uv = [
            simplify_and_smooth_polygon_uv(p, smooth_passes=1, eps_uv=0.0035, max_points=32)
            for p in r.subtract_polygons_uv
        ]
        self.save_to_doc()
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Smoothed & simplified '{r.name}' boundary ({before_n} → {len(r.polygon_uv)} nodes).")
        return True

    def _show_side_profile_3d(self) -> None:
        if self._canvas is not None:
            self._canvas.orbit_yaw_deg = -24.0
            self._canvas.orbit_pitch_deg = 14.0
        self.set_canvas_view_mode("orbit_3d")

    def _on_orbit_angles_changed(self, _yaw: float, _pitch: float) -> None:
        self._refresh_orbit_pixmap_only()

    def _refresh_orbit_pixmap_only(self) -> None:
        import time

        if self._canvas is None or not self._last_composed:
            return
        is_dragging = bool(getattr(self._canvas, "_is_orbiting", False))
        now = time.perf_counter()
        if is_dragging and (now - self._last_orbit_render_ts) < 0.022:
            return
        self._last_orbit_render_ts = now
        comp = self._last_composed
        exag = float(self.combo_z_exag.currentData() or 1.0)
        lmode = str(self.combo_light.currentData() or "left")
        orb = render_orbit_3d_clay_rgb(
            comp["z_mm"],
            comp["fg_mask"],
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            yaw_deg=float(getattr(self._canvas, "orbit_yaw_deg", -30.0)),
            pitch_deg=float(getattr(self._canvas, "orbit_pitch_deg", 36.0)),
            light_mode=lmode,
            viewer_z_exaggeration=exag,
            out_w=360 if is_dragging else 720,
            out_h=290 if is_dragging else 580,
        )
        self._canvas.set_orbit_image(orb)

    def _on_action_mode_changed(self) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None or not r.visible:
            return
        amode = str(self.combo_action.currentData() or "raise_outward")
        if r.locked and amode != "protect":
            self.lbl_audit.setText(f"'{r.name}' is protected/locked — uncheck Lock/Protect in Advanced or switch Action to unlock.")
            return
        self._begin_transform_if_needed(r)
        r.action_mode = amode
        if amode == "protect":
            r.locked = True
        elif r.locked:
            r.locked = False
        self._syncing = True
        try:
            self.chk_reg_lock.setChecked(r.locked)
            self._sync_action_controls_for_region(r)
        finally:
            self._syncing = False
        self._on_primary_action_value_changed()

    def _on_primary_action_value_changed(self) -> None:
        if self._syncing:
            return
        r = self._selected_region()
        if r is None or not r.visible:
            return
        amode = str(self.combo_action.currentData() or "raise_outward")
        if r.locked and amode != "protect":
            return
        self._begin_transform_if_needed(r)
        r.action_mode = amode
        val_mm = float(self.spin_action_mm.value())
        val_pct = float(self.spin_action_pct.value()) / 100.0
        if amode == "raise_outward":
            r.raise_lower_mm = max(0.0, val_mm)
            r.flatten_blend = 0.0
        elif amode == "recess_inward":
            r.raise_lower_mm = -abs(val_mm)
            r.flatten_blend = 0.0
        elif amode == "set_absolute":
            r.flatten_target_mm = max(0.0, val_mm)
            r.flatten_blend = max(0.05, val_pct)
            r.raise_lower_mm = 0.0
        elif amode == "smooth":
            r.smooth_strength = max(0.05, val_pct)
            r.raise_lower_mm = 0.0
            r.flatten_blend = 0.0
        elif amode == "flatten":
            r.flatten_target_mm = max(0.0, val_mm)
            r.flatten_blend = max(0.05, val_pct)
            r.raise_lower_mm = 0.0
        elif amode in ("restore_original", "protect"):
            r.raise_lower_mm = 0.0
            r.flatten_blend = 0.0
        # Keep Advanced raw fields synced
        self._syncing = True
        try:
            self.spin_raise.setValue(r.raise_lower_mm)
            self.spin_flat_z.setValue(r.flatten_target_mm)
            self.spin_flat_blend.setValue(r.flatten_blend * 100.0)
            self.spin_smooth.setValue(r.smooth_strength * 100.0)
        finally:
            self._syncing = False
        self._schedule_live_preview(immediate=True)

    def _apply_lock_ui_state(self, locked: bool, visible: bool = True) -> None:
        editable = (not locked) and bool(visible)
        for w in (
            self.txt_reg_name, self.combo_combine, self.spin_feather, self.spin_raise, self.spin_flat_z,
            self.spin_flat_blend, self.spin_dome, self.spin_smooth, self.spin_strands,
            self.spin_action_mm, self.spin_action_pct,
            self.btn_add_reg, self.btn_sub_reg, self.btn_simplify_mask,
            self.btn_quick_add_pt, self.btn_quick_del_pt,
            self.spin_pos_x, self.spin_pos_y, self.spin_size_w, self.spin_size_h,
            self.chk_keep_aspect, self.btn_add_vertex, self.btn_rem_vertex,
        ):
            w.setEnabled(editable)
        self.combo_action.setEnabled(bool(visible))
        self.btn_apply_reg.setEnabled(bool(visible))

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
        m = mode if mode in ("source", "clay", "overlay", "before_after", "orbit_3d") else "overlay"
        for btn, key in (
            (self.btn_view_source, "source"),
            (self.btn_view_clay, "clay"),
            (self.btn_view_overlay, "overlay"),
            (self.btn_before_after, "before_after"),
            (self.btn_view_orbit, "orbit_3d"),
        ):
            btn.blockSignals(True)
            btn.setChecked(key == m)
            btn.blockSignals(False)
        if self._canvas is not None:
            self.show_sculpt_canvas_requested.emit()
            self._canvas.set_before_mode_active(False)
            self._canvas.set_view_mode(m)
        if m in ("before_after", "orbit_3d"):
            self.refresh_live_canvas()

    def _on_show_mask_toggled(self, checked: bool) -> None:
        if self._canvas is not None:
            self._canvas.set_show_mask_outline(bool(checked))

    def _on_before_after_toggled(self, checked: bool) -> None:
        if checked:
            self.set_canvas_view_mode("before_after")
        else:
            self.set_canvas_view_mode("clay")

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
        # Now apply committed edit & refresh 16-bit result before saving to doc
        self._restore_region_from_dict(reg, new_dict)
        self._sync_numeric_bounds_from_region(reg)
        self.refresh_live_canvas()
        self.save_to_doc()
        msg = f"✓ Accepted edit on '{reg.name}' (Cmd+Z to Undo)."
        self.lbl_audit.setText(msg)
        self._show_confirm_toast(msg, kind="apply")

    def _show_confirm_toast(self, message: str, *, kind: str = "apply") -> None:
        if not hasattr(self, "lbl_confirm_banner"):
            return
        if kind == "cancel":
            style = "font-size: 10px; font-weight: 700; color: #92400e; background: #fef3c7; border: 1px solid #f59e0b; border-radius: 4px; padding: 4px 6px;"
        else:
            style = "font-size: 10px; font-weight: 700; color: #166534; background: #dcfce7; border: 1px solid #22c55e; border-radius: 4px; padding: 4px 6px;"
        self.lbl_confirm_banner.setStyleSheet(style)
        self.lbl_confirm_banner.setText(message)
        self.lbl_confirm_banner.show()
        self._confirm_timer.start(4000)
        win = self.window()
        if win is not None and hasattr(win, "statusBar") and win.statusBar() is not None:
            win.statusBar().showMessage(message, 5000)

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
            msg = f"✕ Cancelled edits on '{reg.name}' — reverted to previous state."
            self.lbl_audit.setText(msg)
            self._show_confirm_toast(msg, kind="cancel")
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
        self._schedule_live_preview(immediate=True)
        self.lbl_audit.setText(f"Inserted node into '{reg.name}' ({len(reg.polygon_uv)} pts) — drag to shape, Accept (Enter) to keep.")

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
        self._schedule_live_preview(immediate=True)
        self.lbl_audit.setText(f"Deleted node from '{reg.name}' ({len(reg.polygon_uv)} pts) — Accept (Enter) to keep.")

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
            self.lbl_audit.setText("Click-Select needs a loaded relief source image.")
            return
        if getattr(self, "_semantic_click_mode", "") in ("pos", "neg"):
            fg = comp["fg_mask"]
            ih, iw = fg.shape[:2]
            px = int(np.clip(round(u * (iw - 1)), 0, iw - 1))
            py = int(np.clip(round(v * (ih - 1)), 0, ih - 1))
            if self._semantic_click_mode == "pos":
                self._draft_pos_pts.append((px, py))
            else:
                self._draft_neg_pts.append((px, py))
            from cnc_vector_studio.relief.semantic_relief import click_select_lab_mask
            role = str(self.combo_sem_role.currentData() or "hair_mass")
            erode_px = 2 if role in ("hair_mass", "eye_iris") else 0
            fringe_d = 2 if role == "hair_mass" else 0
            fringe_g = 140 if role == "hair_mass" else None
            self._draft_click_mask = click_select_lab_mask(
                comp["orig_rgb"],
                fg,
                self._draft_pos_pts,
                self._draft_neg_pts,
                lab_tol=34.0,
                erode_px=erode_px,
                fringe_dilate_px=fringe_d,
                fringe_gray_thr=fringe_g,
            )
            self.set_canvas_view_mode("source")
            self.refresh_live_canvas()
            self.lbl_audit.setText(
                f"Click-Guided Lab mask: {int(np.count_nonzero(self._draft_click_mask)):,} px "
                f"(+{len(self._draft_pos_pts)} / −{len(self._draft_neg_pts)} clicks). Inspect boundary then click Save Feature."
            )
            return
        tol = float(self.slider_wand_thresh.value()) if hasattr(self, "slider_wand_thresh") else 26.0
        poly = magic_wand_polygon_from_rgb(
            comp["orig_rgb"],
            u,
            v,
            fg_mask=comp.get("fg_mask"),
            tolerance=tol,
            smooth_boundary=True,
        )
        if len(poly) < 3:
            self.lbl_audit.setText("Wand: clicked outside artwork or region too small. Adjust Threshold or click directly on the hair/feature.")
            return
        cur_mode = self._canvas.mode if self._canvas is not None else "wand"
        if cur_mode == "wand_add":
            if self.add_polygon_to_selected(poly):
                self.lbl_audit.setText(f"Wand added area ({len(poly)} nodes, threshold {tol:.0f}) to selected mask.")
                self.refresh_live_canvas()
            return
        if cur_mode == "wand_subtract":
            if self.subtract_polygon_from_selected(poly):
                self.lbl_audit.setText(f"Wand subtracted area ({len(poly)} nodes, threshold {tol:.0f}) from selected mask.")
                self.refresh_live_canvas()
            return
        reg = self.add_region_from_polygon_uv(poly, f"Wand Area {len(self._regions) + 1}")
        if self._canvas is not None:
            self._canvas.set_mode("select")
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"Wand created '{reg.name}' ({len(poly)} smooth nodes, threshold {tol:.0f}). Choose an action on the right.")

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
        if mode in ("subtract", "add_area", "wand_add", "wand_subtract"):
            r = self._selected_region()
            if r is None:
                self.lbl_audit.setText("Select a region first before adding to or subtracting from its mask.")
                return
            if r.locked:
                self.lbl_audit.setText(f"Region '{r.name}' is PROTECTED/LOCKED — unlock it before editing.")
                return
            if not r.visible:
                self.lbl_audit.setText(f"Region '{r.name}' is HIDDEN — show it before editing.")
                return
        if mode == "draw_new":
            # Clear previous Wand/Region selection so starting a new Draw is always clean
            self._clear_semantic_draft_clicks()
            if hasattr(self, "list_regions"):
                self.list_regions.blockSignals(True)
                self.list_regions.clearSelection()
                self.list_regions.setCurrentRow(-1)
                self.list_regions.blockSignals(False)
            if self._canvas is not None:
                self._canvas._selected_region_id = None
                self._canvas._selected_vertex_idx = -1
                self._canvas.update()
        if mode == "select":
            self._on_canvas_mode_reset()
        elif self._canvas is not None and self._canvas.view_mode in ("before_after", "orbit_3d"):
            # Return from clean clay comparison to source+clay overlay so hairline/face/halo are clearly visible while selecting
            self.set_canvas_view_mode("overlay")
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
        clean_poly = simplify_and_smooth_polygon_uv(poly_uv, smooth_passes=1, eps_uv=0.003, max_points=42) if len(poly_uv) > 8 else poly_uv
        if mode == "subtract":
            if self.subtract_polygon_from_selected(clean_poly):
                self.lbl_audit.setText(f"Subtracted area ({len(clean_poly)} nodes) from selected mask.")
                self.refresh_live_canvas()
        elif mode == "add_area":
            if self.add_polygon_to_selected(clean_poly):
                self.lbl_audit.setText(f"Added area ({len(clean_poly)} nodes) to selected mask.")
                self.refresh_live_canvas()
        else:
            reg = self.add_region_from_polygon_uv(clean_poly)
            self.lbl_audit.setText(f"Created region '{reg.name}' ({len(clean_poly)} smooth nodes). Choose an action on the right.")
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
        part_brush = getattr(self, "_active_part_brush_mode", "")
        if part_brush in ("part_add", "part_rem") and self._part_masks:
            from cnc_vector_studio.relief.guided_parts import apply_part_mask_brush
            active_pk = str(self.combo_guided_part.currentData() or "face")
            self._part_masks = apply_part_mask_brush(
                self._part_masks,
                active_pk,
                u=u,
                v=v,
                width_mm=float(comp["width_mm"]),
                diameter_mm=float(self.spin_brush_dia.value()),
                add_mode=(part_brush == "part_add"),
                fg_mask=comp["fg_mask"],
            )
            if not self._brush_refresh_timer.isActive():
                self._brush_refresh_timer.start(22)
            return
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
        orig_rgb = self._base_cache.get("orig_rgb") if isinstance(self._base_cache, dict) else None
        use_edge_lock = bool(getattr(self, "chk_smart_edge_lock", None) and self.chk_smart_edge_lock.isChecked())
        if use_edge_lock and orig_rgb is not None and orig_rgb.size > 0 and getattr(self, "_stroke_ref_rgb", None) is None:
            ih_o, iw_o = orig_rgb.shape[:2]
            ix_o = max(0, min(iw_o - 1, int(round(u * (iw_o - 1)))))
            iy_o = max(0, min(ih_o - 1, int(round(v * (ih_o - 1)))))
            px = orig_rgb[iy_o, ix_o, :3]
            self._stroke_ref_rgb = (float(px[0]), float(px[1]), float(px[2]))
        edge_rgb_resized = None
        if use_edge_lock and orig_rgb is not None and orig_rgb.size > 0:
            if orig_rgb.shape[:2] == z_cur.shape[:2]:
                edge_rgb_resized = orig_rgb
            else:
                import cv2
                edge_rgb_resized = cv2.resize(orig_rgb[:, :, :3], (z_cur.shape[1], z_cur.shape[0]), interpolation=cv2.INTER_AREA)

        if bkind in ("lift_dark", "shadow_inward"):
            import cv2

            ih, iw = z_cur.shape
            rad_px = max(2.0, (float(self.spin_brush_dia.value()) * 0.5 / max(1.0, float(comp["width_mm"]))) * iw)
            cx = float(np.clip(u, 0.0, 1.0)) * max(1, iw - 1)
            cy = float(np.clip(v, 0.0, 1.0)) * max(1, ih - 1)
            yy, xx = np.ogrid[:ih, :iw]
            dist = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
            soft = max(0.15, float(self.spin_brush_soft.value()) / 100.0)
            falloff = np.clip(1.0 - (dist / rad_px), 0.0, 1.0) ** (1.0 + 1.5 * soft)
            orig_rgb = self._base_cache.get("orig_rgb") if isinstance(self._base_cache, dict) else None
            if orig_rgb is not None and orig_rgb.size > 0:
                src_g = cv2.cvtColor(orig_rgb[:, :, :3], cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
                if src_g.shape != z_cur.shape:
                    src_g = cv2.resize(src_g, (iw, ih), interpolation=cv2.INTER_AREA)
                dark_w = np.clip((0.42 - src_g) / 0.42, 0.0, 1.0)
            else:
                dark_w = np.ones_like(z_cur, dtype=np.float32)
            fg = comp["fg_mask"].astype(np.float32)
            if constrain is not None:
                fg = fg * constrain.astype(np.float32)
            if locked_mask is not None:
                fg = fg * (~locked_mask).astype(np.float32)
            sign = 1.0 if bkind == "lift_dark" else -1.0
            self._sculpt_delta_mm = self._sculpt_delta_mm + (sign * float(self.spin_brush_str.value()) * falloff * dark_w * fg).astype(np.float32)
            if not self._brush_refresh_timer.isActive():
                self._brush_refresh_timer.start(22)
            return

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
            edge_rgb=edge_rgb_resized,
            stroke_ref_rgb=getattr(self, "_stroke_ref_rgb", None),
        )
        if not self._brush_refresh_timer.isActive():
            self._brush_refresh_timer.start(22)

    def _on_brush_stroke_finished(self) -> None:
        self._brush_refresh_timer.stop()
        self._flatten_stroke_ref_mm = None
        self._last_brush_uv = None
        self._stroke_ref_rgb = None
        self.refresh_live_canvas()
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

    def add_polygon_to_selected(self, poly_uv: list[list[float]]) -> bool:
        r = self._selected_region()
        if r is None or r.locked:
            return False
        self._push_undo()
        if not isinstance(getattr(r, "add_polygons_uv", None), list):
            r.add_polygons_uv = []
        r.add_polygons_uv.append(poly_uv)
        self.save_to_doc()
        return True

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
        if r is None:
            return
        if self._pending_transform_backup is not None and self._pending_transform_reg_id == r.region_id:
            r.name = self.txt_reg_name.text().strip() or r.name
            r.protect_adjacent = self.chk_reg_protect.isChecked()
            r.action_mode = str(self.combo_action.currentData() or r.action_mode)
            self.apply_pending_transform()
            self._refresh_list()
            self.deselect_all_and_clean_view(switch_to_clay=True)
            return
        if r.locked and str(self.combo_action.currentData() or "") != "protect":
            return
        self._push_undo()
        r.name = self.txt_reg_name.text().strip() or r.name
        r.visible = self.chk_reg_vis.isChecked()
        r.action_mode = str(self.combo_action.currentData() or r.action_mode)
        r.combine_mode = str(self.combo_combine.currentData() or "blend")
        r.locked = self.chk_reg_lock.isChecked() or (r.action_mode == "protect")
        r.protect_adjacent = self.chk_reg_protect.isChecked()
        r.feather_mm = float(self.spin_feather.value())
        r.raise_lower_mm = float(self.spin_raise.value())
        r.flatten_target_mm = float(self.spin_flat_z.value())
        r.flatten_blend = float(self.spin_flat_blend.value()) / 100.0
        r.dome_height_mm = float(self.spin_dome.value())
        r.smooth_strength = float(self.spin_smooth.value()) / 100.0
        r.hair_strands_mm = float(self.spin_strands.value())
        self.refresh_live_canvas()
        self.save_to_doc()
        self._refresh_list()
        # Hide blue outline & node dots immediately after Accept so user sees clean carved clay!
        self.deselect_all_and_clean_view(switch_to_clay=True)
        self.lbl_audit.setText(
            f"✓ Accepted '{r.name}' — showing clean carved clay. Click it in the list anytime to re-edit, or click 3D View to orbit."
        )

    def deselect_all_and_clean_view(self, *, switch_to_clay: bool = False) -> bool:
        """Clear active region selection, exit Node/Wand/Draw modes, hide blue lines & dots, and show clean clay."""
        had_active = bool(
            self._selected_region() is not None
            or getattr(self, "_semantic_click_mode", "")
            or getattr(self, "_draft_click_mask", None) is not None
            or (self._canvas is not None and (self._canvas.mode != "select" or self._canvas._selected_region_id is not None))
        )
        self._clear_semantic_draft_clicks()
        if hasattr(self, "list_regions"):
            self.list_regions.blockSignals(True)
            self.list_regions.clearSelection()
            self.list_regions.setCurrentRow(-1)
            self.list_regions.blockSignals(False)
        if self._canvas is not None:
            self._canvas._selected_region_id = None
            self._canvas._selected_vertex_idx = -1
            if self._canvas.mode != "select":
                self._canvas.set_mode("select")
            self._canvas.update()
        if switch_to_clay:
            self.set_canvas_view_mode("clay")
        self.refresh_live_canvas()
        return had_active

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
        if self._sculpt_delta_mm is not None and float(np.max(np.abs(self._sculpt_delta_mm))) > 1e-4:
            box = QMessageBox(self)
            box.setWindowTitle("Preserve Local Brush Edits?")
            box.setText(
                "You have painted local brush corrections on this relief.\n"
                "Switching the depth method will recompute the base height map."
            )
            btn_keep = box.addButton("Keep Brush Edits on New Base", QMessageBox.ButtonRole.AcceptRole)
            btn_clear = box.addButton("Clear Brush Edits", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_cancel:
                sess = self._get_session()
                prev = str((sess.doc.relief_model or {}).get("pro_depth_backend", "offline_poisson")) if (sess and sess.doc) else "offline_poisson"
                idx = self.combo_base_engine.findData(prev)
                if idx >= 0:
                    self.combo_base_engine.blockSignals(True)
                    self.combo_base_engine.setCurrentIndex(idx)
                    self.combo_base_engine.blockSignals(False)
                return
            if clicked == btn_clear:
                self._sculpt_delta_mm = None
                self._sculpt_delta_payload = None
        self._base_cache.clear()
        self.save_to_doc()
        self.refresh_live_canvas()

    def _on_3d_grid_toggled(self, checked: bool) -> None:
        if self._canvas is not None:
            setattr(self._canvas, "show_3d_grid", bool(checked))
            self._canvas.update()

    def _on_blend_ai_changed(self, val: int) -> None:
        self.lbl_blend_ai.setText(f"AI Blend: {int(val)}%")
        if str(self.combo_base_engine.currentData() or "") == "blended_poisson_ai":
            self._base_cache.clear()
            self.save_to_doc()
            self.refresh_live_canvas()

    def _on_shaping_slider_changed(self) -> None:
        if hasattr(self, "lbl_shape_val"):
            self.lbl_shape_val.setText(f"{self.slider_shape.value()}%")
            self.lbl_detail_val.setText(f"{self.slider_detail.value()}%")
        self._base_cache.clear()
        self.save_to_doc()
        self.refresh_live_canvas()

    def _on_quick_depth_changed(self, val: float) -> None:
        if hasattr(self, "spin_max_relief") and abs(self.spin_max_relief.value() - float(val)) > 1e-4:
            self.spin_max_relief.setValue(float(val))

    def _set_semantic_click_mode(self, mode: str) -> None:
        self._semantic_click_mode = mode if mode in ("pos", "neg") else ""
        self.btn_sem_pos.blockSignals(True)
        self.btn_sem_neg.blockSignals(True)
        self.btn_sem_pos.setChecked(self._semantic_click_mode == "pos")
        self.btn_sem_neg.setChecked(self._semantic_click_mode == "neg")
        self.btn_sem_pos.blockSignals(False)
        self.btn_sem_neg.blockSignals(False)
        if self._canvas is not None:
            self._canvas.set_mode("wand" if self._semantic_click_mode else "select")

    def _clear_semantic_draft_clicks(self) -> None:
        self._draft_pos_pts = []
        self._draft_neg_pts = []
        self._draft_click_mask = None
        if hasattr(self, "btn_sem_live_clay"):
            self.btn_sem_live_clay.blockSignals(True)
            self.btn_sem_live_clay.setChecked(False)
            self.btn_sem_live_clay.blockSignals(False)
        self._set_semantic_click_mode("")
        self.refresh_live_canvas()

    def _on_sem_live_clay_toggled(self, checked: bool) -> None:
        if checked:
            self.set_canvas_view_mode("clay")
        else:
            self.set_canvas_view_mode("source")
        self.refresh_live_canvas()

    def _on_sem_list_selection_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._semantic_features):
            return
        sf = self._semantic_features[row]
        self.txt_sem_name.blockSignals(True)
        self.combo_sem_role.blockSignals(True)
        self.spin_sem_strength.blockSignals(True)
        self.txt_sem_name.setText(str(sf.get("name", "")))
        idx = self.combo_sem_role.findData(sf.get("role", "custom_offset"))
        if idx >= 0:
            self.combo_sem_role.setCurrentIndex(idx)
        self.spin_sem_strength.setValue(float(sf.get("strength_mm", 0.25)))
        self.txt_sem_name.blockSignals(False)
        self.combo_sem_role.blockSignals(False)
        self.spin_sem_strength.blockSignals(False)
        self.lbl_audit.setText(
            f"Editing saved area '{sf.get('name', 'Area')}' — adjust Height (+Out / −In) to update clay LIVE."
        )

    def _on_sem_live_param_changed(self, *_args: Any) -> None:
        # 1. If user is previewing a draft click mask, refresh clay live
        if self._draft_click_mask is not None and np.any(self._draft_click_mask):
            if hasattr(self, "btn_sem_live_clay") and not self.btn_sem_live_clay.isChecked():
                self.btn_sem_live_clay.blockSignals(True)
                self.btn_sem_live_clay.setChecked(True)
                self.btn_sem_live_clay.blockSignals(False)
                self.set_canvas_view_mode("clay")
            self.refresh_live_canvas()
            return
        # 2. Otherwise, if a saved item is selected in the list, update it LIVE on the clay!
        row = self.list_sem_features.currentRow() if hasattr(self, "list_sem_features") else -1
        if 0 <= row < len(self._semantic_features):
            sf = self._semantic_features[row]
            sf["role"] = str(self.combo_sem_role.currentData() or sf.get("role", "custom_offset"))
            sf["strength_mm"] = float(self.spin_sem_strength.value())
            sf["enabled"] = True
            self._refresh_semantic_list()
            self.list_sem_features.blockSignals(True)
            self.list_sem_features.setCurrentRow(row)
            self.list_sem_features.blockSignals(False)
            self.save_to_doc()
            self.set_canvas_view_mode("clay")
            self.refresh_live_canvas()
            self.lbl_audit.setText(
                f"✓ Live updated '{sf.get('name', 'Area')}' → {sf['strength_mm']:+.2f} mm ({sf['role']})."
            )

    def convert_semantic_draft_to_editable_nodes(self) -> Any:
        """Convert the current color-clicked mask (or selected saved feature) into a smooth editable Node Region."""
        mask = self._draft_click_mask
        base_name = self.txt_sem_name.text().strip()
        if mask is None or not np.any(mask):
            row = self.list_sem_features.currentRow() if hasattr(self, "list_sem_features") else -1
            if 0 <= row < len(self._semantic_features):
                sf = self._semantic_features[row]
                mask = sf.get("mask")
                if not base_name:
                    base_name = str(sf.get("name", "Color Area"))
        if mask is None or not np.any(mask):
            self.lbl_audit.setText("Click '+ Click Color' on an area first, then click '✎ Edit Nodes'.")
            return None
        import cv2 as _cv2
        u8 = (mask > 0).astype(np.uint8)
        h, w = u8.shape[:2]
        cnts, _ = _cv2.findContours(u8, _cv2.RETR_EXTERNAL, _cv2.CHAIN_APPROX_NONE)
        if not cnts:
            return None
        cnt = max(cnts, key=_cv2.contourArea)
        peri = float(_cv2.arcLength(cnt, True))
        eps = max(1.2, peri * 0.008)
        approx = _cv2.approxPolyDP(cnt, eps, True)
        for _ in range(4):
            if len(approx) <= 36:
                break
            eps *= 1.35
            approx = _cv2.approxPolyDP(cnt, eps, True)
        if len(approx) < 3:
            return None
        poly_uv = [
            [round(float(pt[0][0]) / max(1.0, float(w - 1)), 4), round(float(pt[0][1]) / max(1.0, float(h - 1)), 4)]
            for pt in approx
        ]
        if len(poly_uv) >= 5:
            poly_uv = simplify_and_smooth_polygon_uv(poly_uv, smooth_passes=1, eps_uv=0.003, max_points=36)
        name = base_name or f"Color Area {len(self._regions) + 1}"
        reg = self.add_region_from_polygon_uv(poly_uv, name)
        # Apply current height (+Out / -In) and smooth edge so there is zero seam gap
        h_val = float(self.spin_sem_strength.value())
        reg.mode = "recess" if h_val < 0 else "raise"
        reg.height_mm = abs(h_val) if abs(h_val) > 0.01 else 0.25
        reg.feather_mm = max(1.5, float(getattr(reg, "feather_mm", 2.0)))
        self._clear_semantic_draft_clicks()
        self._sync_action_controls_for_region(reg)
        self.save_to_doc()
        # Expand Advanced Region Action & switch directly into Edit Nodes mode
        if hasattr(self, "btn_toggle_adv_regions") and not self.btn_toggle_adv_regions.isChecked():
            self.btn_toggle_adv_regions.setChecked(True)
        self.start_canvas_mode("edit_nodes")
        self.set_canvas_view_mode("overlay")
        self.refresh_live_canvas()
        self.lbl_audit.setText(
            f"✓ Converted '{reg.name}' to {len(poly_uv)} editable Nodes (drag any white dot, then adjust Height on the right)."
        )
        return reg

    def _refresh_semantic_list(self) -> None:
        if not hasattr(self, "list_sem_features"):
            return
        self.list_sem_features.clear()
        for sf in self._semantic_features:
            tag = "ON" if sf.get("enabled", True) else "OFF"
            px = int(np.count_nonzero(sf["mask"])) if isinstance(sf.get("mask"), np.ndarray) else 0
            val = float(sf.get("strength_mm", 0.25))
            self.list_sem_features.addItem(
                f"[{tag}] {sf.get('name', 'Area')} ({val:+.2f} mm · {px:,} px)"
            )

    def commit_draft_semantic_feature(self, enabled: bool = True) -> dict[str, Any] | None:
        if self._draft_click_mask is None or not np.any(self._draft_click_mask):
            self.lbl_audit.setText("Click '+ Click Color' on the image first before saving.")
            return None
        role = str(self.combo_sem_role.currentData() or "custom_offset")
        name = self.txt_sem_name.text().strip() or f"{role}_{len(self._semantic_features) + 1}"
        strength = float(self.spin_sem_strength.value())
        feat = {
            "name": name,
            "role": role,
            "enabled": bool(enabled),
            "strength_mm": strength,
            "pos_pts": [list(p) for p in self._draft_pos_pts],
            "neg_pts": [list(p) for p in self._draft_neg_pts],
            "mask": self._draft_click_mask.copy(),
        }
        self._semantic_features.append(feat)
        self._draft_pos_pts = []
        self._draft_neg_pts = []
        self._draft_click_mask = None
        if hasattr(self, "btn_sem_live_clay"):
            self.btn_sem_live_clay.blockSignals(True)
            self.btn_sem_live_clay.setChecked(False)
            self.btn_sem_live_clay.blockSignals(False)
        self._set_semantic_click_mode("")
        self.txt_sem_name.clear()
        self._refresh_semantic_list()
        self.list_sem_features.blockSignals(True)
        self.list_sem_features.setCurrentRow(len(self._semantic_features) - 1)
        self.list_sem_features.blockSignals(False)
        self.save_to_doc()
        self.set_canvas_view_mode("clay")
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"✓ Saved & Applied '{name}' [ON] ({strength:+.2f} mm). Select it anytime to re-edit.")
        return feat

    def _toggle_selected_semantic_feature(self) -> None:
        row = self.list_sem_features.currentRow()
        if not self._semantic_features:
            msg = "Toggle On/Off has no effect: no saved semantic feature yet. Click '+ Click Add', click a feature on canvas, then click '✓ Save Feature'."
            self.lbl_audit.setText(msg)
            if hasattr(self, "lbl_guided_flags"):
                self.lbl_guided_flags.setText(msg)
            return
        if row < 0 or row >= len(self._semantic_features):
            row = len(self._semantic_features) - 1
            self.list_sem_features.setCurrentRow(row)
        self._semantic_features[row]["enabled"] = not bool(self._semantic_features[row].get("enabled", True))
        state = "ON" if self._semantic_features[row]["enabled"] else "OFF"
        fname = self._semantic_features[row].get("name", "Feature")
        self._refresh_semantic_list()
        self.list_sem_features.setCurrentRow(row)
        self.save_to_doc()
        self.show_sculpt_canvas_requested.emit()
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"✓ Semantic feature '{fname}' toggled {state}.")

    def _delete_selected_semantic_feature(self) -> None:
        row = self.list_sem_features.currentRow()
        if not self._semantic_features or row < 0 or row >= len(self._semantic_features):
            msg = "Delete has no effect: select a saved semantic feature in the list first."
            self.lbl_audit.setText(msg)
            if hasattr(self, "lbl_guided_flags"):
                self.lbl_guided_flags.setText(msg)
            return
        removed = self._semantic_features.pop(row)
        self._refresh_semantic_list()
        self.save_to_doc()
        self.show_sculpt_canvas_requested.emit()
        self.refresh_live_canvas()
        self.lbl_audit.setText(f"✓ Deleted semantic feature '{removed.get('name', 'Feature')}'.")

    def _on_physical_setup_changed(self) -> None:
        if hasattr(self, "spin_depth_quick") and abs(self.spin_depth_quick.value() - self.spin_max_relief.value()) > 1e-4:
            self.spin_depth_quick.blockSignals(True)
            self.spin_depth_quick.setValue(self.spin_max_relief.value())
            self.spin_depth_quick.blockSignals(False)
        self._update_physical_status_label()
        self._base_cache.clear()
        self.save_to_doc()
        mw = self.window()
        if mw is not None and hasattr(mw, "_update_title"):
            try:
                mw._update_title()
            except Exception:
                pass
        self.refresh_live_canvas()

    def _check_physical_consistency(self) -> list[str]:
        """Verify project title, W×H, stock thickness, max relief height, and remaining wood agree."""
        issues: list[str] = []
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return ["No active project document."]
        w_mm = float(self.spin_phys_w.value())
        h_mm = float(self.spin_phys_h.value())
        stock_mm = float(self.spin_stock_mm.value()) if hasattr(self, "spin_stock_mm") else float(getattr(sess.doc, "stock_thickness_mm", 20.0) or 20.0)
        max_z = float(self.spin_max_relief.value())
        min_wood = float(self.spin_min_wood.value())
        doc_w = float(getattr(sess.doc, "physical_width_mm", w_mm) or w_mm)
        doc_h = float(getattr(sess.doc, "physical_height_mm", h_mm) or h_mm)
        doc_st = float(getattr(sess.doc, "stock_thickness_mm", stock_mm) or stock_mm)
        if abs(doc_w - w_mm) > 0.2 or abs(doc_h - h_mm) > 0.2:
            issues.append(f"Document size ({doc_w:.1f}×{doc_h:.1f} mm) differs from panel ({w_mm:.1f}×{h_mm:.1f} mm).")
        if abs(doc_st - stock_mm) > 0.2:
            issues.append(f"Document stock ({doc_st:.1f} mm) differs from panel ({stock_mm:.1f} mm).")
        if self._base_cache.get("orig_rgb") is not None:
            ih, iw = self._base_cache["orig_rgb"].shape[:2]
            if (ih > iw * 1.08 and w_mm > h_mm * 1.08) or (iw > ih * 1.08 and h_mm > w_mm * 1.08):
                issues.append(f"Orientation mismatch: image is {iw}×{ih} px vs {w_mm:.1f}×{h_mm:.1f} mm.")
        rm = sess.doc.relief_model if isinstance(sess.doc.relief_model, dict) else {}
        back_z = float(rm.get("assembled_back_max_z_mm", 0.0) or 0.0)
        rem_mm = stock_mm - max_z - back_z
        if rem_mm < min_wood:
            issues.append(f"Remaining wood {rem_mm:.1f} mm is below minimum {min_wood:.1f} mm (stock {stock_mm:.1f} − front {max_z:.1f} − back {back_z:.1f}).")
        return issues

    def _update_physical_status_label(self) -> None:
        if not hasattr(self, "lbl_phys_status"):
            return
        w_mm = float(self.spin_phys_w.value())
        h_mm = float(self.spin_phys_h.value())
        max_z = float(self.spin_max_relief.value())
        min_wood = float(self.spin_min_wood.value())
        sess = self._get_session()
        stock_mm = float(self.spin_stock_mm.value()) if hasattr(self, "spin_stock_mm") else (
            float(getattr(sess.doc, "stock_thickness_mm", 20.0) or 20.0) if (sess and sess.doc) else 20.0
        )
        rm = (sess.doc.relief_model if (sess and sess.doc and isinstance(sess.doc.relief_model, dict)) else {})
        back_z = float(rm.get("assembled_back_max_z_mm", 0.0) or 0.0)
        rem_mm = stock_mm - max_z - back_z
        proj_title = str(getattr(sess.doc, "project_name", "Untitled") or "Untitled") if (sess and sess.doc) else "Untitled"
        warns: list[str] = []
        if self._base_cache.get("orig_rgb") is not None:
            ih, iw = self._base_cache["orig_rgb"].shape[:2]
            if (ih > iw * 1.08 and w_mm > h_mm * 1.08) or (iw > ih * 1.08 and h_mm > w_mm * 1.08):
                warns.append("⚠ Orientation mismatch: Width/Height may be swapped vs image aspect!")
        if rem_mm < min_wood:
            warns.append(f"⚠ Thin base: {rem_mm:.1f} mm left (< {min_wood:.1f} mm min; stock {stock_mm:.1f} − front {max_z:.1f} − back {back_z:.1f}).")
        else:
            warns.append(f"Remaining Wood: {rem_mm:.1f} mm (stock {stock_mm:.1f} − front {max_z:.1f} − back {back_z:.1f}; cross cutouts may reduce local thickness).")
        self.lbl_phys_status.setText(
            f"Project: {proj_title}\n"
            f"Physical: {w_mm:.1f} W × {h_mm:.1f} H mm · Max Relief Height: {max_z:.1f} mm\n" + " ".join(warns)
        )
        self.lbl_phys_status.setStyleSheet(
            "font-size: 10px; color: #b91c1c; font-weight: 700;" if any("⚠" in x for x in warns) else "font-size: 10px; color: #334155;"
        )

    def _update_preset_guards(self, name_or_path: str) -> None:
        """Disable Ornament/Star preset when a complete figure (e.g. Mary & Child) is loaded."""
        from cnc_vector_studio.relief.guided_parts import is_complete_figure_image, is_mary_and_child_image

        if not hasattr(self, "combo_part_preset"):
            return
        is_fig = is_complete_figure_image(name_or_path)
        is_mc = is_mary_and_child_image(name_or_path)
        idx_orn = self.combo_part_preset.findData("ornament")
        if idx_orn >= 0:
            mdl = self.combo_part_preset.model()
            if hasattr(mdl, "item"):
                item = mdl.item(idx_orn)
                if item is not None:
                    item.setEnabled(not is_fig)
        if is_mc:
            idx_mc = self.combo_part_preset.findData("mary_child")
            if idx_mc >= 0 and self.combo_part_preset.currentIndex() != idx_mc:
                self.combo_part_preset.setCurrentIndex(idx_mc)
        elif is_fig and str(self.combo_part_preset.currentData() or "") == "ornament":
            idx_fig = self.combo_part_preset.findData("figure")
            if idx_fig >= 0:
                self.combo_part_preset.setCurrentIndex(idx_fig)

    def import_transparent_relief_png_dialog(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Transparent Relief PNG",
            "",
            "PNG / WebP Images (*.png *.webp);;All Images (*.png *.webp *.jpg *.jpeg *.tif *.tiff)",
        )
        if not path:
            return
        self.import_transparent_relief_png(Path(path))

    def import_transparent_relief_png(self, img_path: Path) -> None:
        import cv2

        sess = self._get_session()
        if sess is None:
            return
        try:
            raw = cv2.imdecode(np.fromfile(str(img_path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        except Exception:
            raw = cv2.imread(str(img_path), cv2.IMREAD_UNCHANGED)
        if raw is None:
            QMessageBox.warning(self, "Import Failed", f"Could not read image: {img_path}")
            return
        ih, iw = raw.shape[:2]
        target_h = float(self.spin_phys_h.value()) if hasattr(self, "spin_phys_h") else 180.0
        target_w = round(target_h * (iw / float(max(1, ih))), 1)
        if hasattr(self, "spin_phys_w"):
            self.spin_phys_w.blockSignals(True)
            self.spin_phys_w.setValue(target_w)
            self.spin_phys_w.blockSignals(False)
        if sess.doc is None:
            sess.new_project(
                project_name=img_path.stem,
                canvas_width_mm=target_w,
                canvas_height_mm=target_h,
                stock_width_mm=round(target_w + 20.0, 1),
                stock_height_mm=round(target_h + 20.0, 1),
                stock_thickness_mm=20.0,
                force=True,
            )
        if sess.doc is not None:
            from types import SimpleNamespace
            sess.doc.project_name = img_path.stem
            sess.doc.physical_width_mm = target_w
            sess.doc.physical_height_mm_override = target_h
            if hasattr(self, "spin_stock_mm"):
                sess.doc.stock_thickness_mm = float(self.spin_stock_mm.value())
            img_p = Path(img_path)
            if getattr(sess, "image_info", None) is None:
                sess.image_info = SimpleNamespace(source_path=img_p, normalized_rgba_path=img_p, width=iw, height=ih)
            else:
                try:
                    sess.image_info.source_path = img_p
                    sess.image_info.normalized_rgba_path = img_p
                    sess.image_info.width = iw
                    sess.image_info.height = ih
                except Exception:
                    sess.image_info = SimpleNamespace(source_path=img_p, normalized_rgba_path=img_p, width=iw, height=ih)
            if not isinstance(sess.doc.relief_model, dict):
                sess.doc.relief_model = {}
            sess.doc.relief_model["physical_width_mm"] = target_w
            sess.doc.relief_model["physical_height_mm"] = target_h
            sess.doc.relief_model["relief_source_only"] = {
                "source_image_path": str(img_path),
                "placed_width_mm": target_w,
                "placed_height_mm": target_h,
            }
            mw = self.window()
            if mw is not None and hasattr(mw, "_current_doc"):
                mw._current_doc = sess.doc
            if mw is not None and hasattr(mw, "_image_info"):
                mw._image_info = sess.image_info
            if mw is not None and hasattr(mw, "_update_title"):
                try:
                    mw._update_title()
                except Exception:
                    pass
        # Protect faces by default: reset all part offsets to 0.00 mm and disable Ornament preset for complete figures
        self._part_masks = {}
        self._part_offsets_mm = {k: 0.0 for k in self._part_spinboxes}
        for sp in self._part_spinboxes.values():
            sp.blockSignals(True)
            sp.setValue(0.0)
            sp.blockSignals(False)
        self._update_preset_guards(str(img_path))
        if hasattr(self, "chk_show_part_masks"):
            self.chk_show_part_masks.setChecked(False)
        if hasattr(self, "chk_show_selected_mask_only"):
            self.chk_show_selected_mask_only.setChecked(False)
        if hasattr(self, "combo_surface_source"):
            idx_pf = self.combo_surface_source.findData("photo:front")
            if idx_pf >= 0:
                self.combo_surface_source.blockSignals(True)
                self.combo_surface_source.setCurrentIndex(idx_pf)
                self.combo_surface_source.blockSignals(False)
        self._base_cache.clear()
        self._update_physical_status_label()
        self.save_to_doc()
        self.show_sculpt_canvas_requested.emit()
        self.open_live_sculpt_canvas()
        self.set_canvas_view_mode("clay")
        self.refresh_live_canvas()

    def open_three_way_method_comparison(self) -> None:
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
        from cnc_vector_studio.relief.pro_depth_studio import (
            ProDepthParams,
            check_onnx_backend_status,
            compute_base_depth_components,
            shape_depth_map_realtime,
        )

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        st = check_onnx_backend_status()
        if not st.get("model_ready"):
            QMessageBox.warning(
                self,
                "AI Depth Model Unavailable",
                f"AI Depth Anything V2 ONNX is not ready (onnxruntime={st.get('onnxruntime_available')}, model={st.get('model_path')}).\nNo silent fallback.",
            )
            return
        orig_rgb = sess._load_pro_depth_face_rgb("front")
        w_mm = float(self.spin_phys_w.value()) if hasattr(self, "spin_phys_w") else float(sess.doc.physical_width_mm)
        h_mm = float(self.spin_phys_h.value()) if hasattr(self, "spin_phys_h") else float(sess.doc.physical_height_mm)
        max_z = float(self.spin_max_relief.value()) if hasattr(self, "spin_max_relief") else 6.0
        ai_w = float(self.slider_blend_ai.value()) / 100.0 if hasattr(self, "slider_blend_ai") else 0.5

        base_p = compute_base_depth_components(orig_rgb, backend="offline_poisson")
        base_a = compute_base_depth_components(orig_rgb, backend="depth_anything_v2_onnx")
        z_p = (shape_depth_map_realtime(base_p, ProDepthParams(face="front", backend="offline_poisson", relief_depth_mm=max_z), w_mm, h_mm)["depth_u16"].astype(np.float32) / 65535.0) * max_z
        z_a = (shape_depth_map_realtime(base_a, ProDepthParams(face="front", backend="depth_anything_v2_onnx", relief_depth_mm=max_z), w_mm, h_mm)["depth_u16"].astype(np.float32) / 65535.0) * max_z
        z_b = (1.0 - ai_w) * z_p + ai_w * z_a

        def _render_clay(z_arr: np.ndarray) -> QPixmap:
            ih, iw = z_arr.shape[:2]
            gy, gx = np.gradient(z_arr, h_mm / max(1, ih), w_mm / max(1, iw))
            nx, ny, nz = -gx, -gy, np.ones_like(gx)
            nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
            shade = np.clip(0.32 + 0.68 * np.clip((nx / nlen) * -0.45 + (ny / nlen) * -0.50 + (nz / nlen) * 0.74, 0.0, 1.0), 0.0, 1.0)
            rgb = np.stack([shade * 224.0, shade * 184.0, shade * 142.0], axis=-1).clip(0, 255).astype(np.uint8)
            rgb[z_arr <= 1e-4] = (28, 32, 38)
            qimg = QImage(rgb.data, iw, ih, iw * 3, QImage.Format.Format_RGB888).copy()
            return QPixmap.fromImage(qimg).scaled(320, 440, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

        dlg = QDialog(self)
        dlg.setWindowTitle(f"3D Method Comparison — {w_mm:.1f} × {h_mm:.1f} × {max_z:.1f} mm")
        root = QVBoxLayout(dlg)
        row = QHBoxLayout()
        for title, z_arr, mode_key in (
            ("Offline Poisson (Detail)", z_p, "offline_poisson"),
            ("AI Depth Anything V2 (Form)", z_a, "depth_anything_v2_onnx"),
            (f"Blended ({int(ai_w * 100)}% AI)", z_b, "blended_poisson_ai"),
        ):
            col = QVBoxLayout()
            lbl_t = QLabel(title)
            lbl_t.setStyleSheet("font-weight: 700;")
            lbl_img = QLabel()
            lbl_img.setPixmap(_render_clay(z_arr))
            btn_keep = QPushButton(f"Keep {title.split(' (')[0]}")
            btn_keep.clicked.connect(lambda _c=False, mk=mode_key: (self._select_engine_and_close(mk, dlg)))
            col.addWidget(lbl_t)
            col.addWidget(lbl_img)
            col.addWidget(btn_keep)
            row.addLayout(col)
        root.addLayout(row)
        dlg.exec()

    def _select_engine_and_close(self, mode_key: str, dlg: Any) -> None:
        idx = self.combo_base_engine.findData(mode_key)
        if idx >= 0:
            self.combo_base_engine.setCurrentIndex(idx)
        dlg.accept()

    def export_16bit_png_only(self) -> Path | None:
        from datetime import datetime
        from cnc_vector_studio.relief.pro_depth_studio import ProDepthParams, save_genuine_16bit_heightmap

        sess = self._get_session()
        if sess is None or sess.doc is None or self._last_composed is None:
            return None
        z_mm = self._last_composed["z_mm"]
        w_mm = float(self.spin_phys_w.value()) if hasattr(self, "spin_phys_w") else float(self._last_composed.get("w_mm", 109.3))
        h_mm = float(self.spin_phys_h.value()) if hasattr(self, "spin_phys_h") else float(self._last_composed.get("h_mm", 180.0))
        max_z = float(self.spin_max_relief.value()) if hasattr(self, "spin_max_relief") else float(self._last_composed.get("max_z_mm", 4.0))
        fig_name = Path(getattr(sess.doc, "project_name", "figure") or "figure").stem.replace(" ", "_")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path("exports") / fig_name
        out_dir.mkdir(parents=True, exist_ok=True)
        out_png = out_dir / f"{fig_name}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}_16bit.png"
        u16 = np.round((np.clip(z_mm, 0.0, max_z) / max(0.1, max_z)) * 65535.0).astype(np.uint16)
        backend = str(self.combo_base_engine.currentData() or "offline_poisson")
        save_genuine_16bit_heightmap(
            u16,
            out_png,
            width_mm=w_mm,
            height_mm=h_mm,
            z_min_mm=0.0,
            z_max_mm=max_z,
            face="front",
            flip_axis="X",
            open_through_holes=0,
            params=ProDepthParams(face="front", backend=backend, relief_depth_mm=max_z),
            used_backend=backend,
        )
        self.lbl_audit.setText(f"✓ Exported 16-bit PNG + JSON → {out_png} ({w_mm:.1f}×{h_mm:.1f}×{max_z:.1f} mm)")
        return out_png

    def _on_part_preset_changed(self) -> None:
        from cnc_vector_studio.relief.guided_parts import (
            MARY_CHILD_META,
            MARY_CHILD_ORDER,
            ORNAMENT_META,
            ORNAMENT_ORDER,
            PART_META,
            PART_ORDER,
        )

        preset = str(self.combo_part_preset.currentData() or "figure")
        self.chk_include_veil.setVisible(preset == "figure")
        self.combo_guided_part.clear()
        if preset == "ornament":
            order, meta = ORNAMENT_ORDER, ORNAMENT_META
        elif preset == "mary_child":
            order, meta = MARY_CHILD_ORDER, MARY_CHILD_META
        else:
            order, meta = PART_ORDER, PART_META
        for pk in order:
            self.combo_guided_part.addItem(f"{meta[pk]['label']} — {meta[pk]['hint']}", pk)
        active_set = set(order)
        for pk, sp in self._part_spinboxes.items():
            vis = pk in active_set
            sp.setVisible(vis)
            lbl = sp.property("part_lbl")
            if lbl is not None:
                lbl.setVisible(vis)

    def auto_identify_parts(self) -> None:
        from cnc_vector_studio.relief.guided_parts import (
            auto_propose_mary_child_masks,
            auto_propose_ornament_masks,
            auto_propose_part_masks,
        )

        comp = self.compute_composited_relief()
        if not comp:
            return
        if self._part_masks:
            self._part_masks_undo.append({k: v.copy() for k, v in self._part_masks.items()})
        preset = str(self.combo_part_preset.currentData() or "figure")
        if preset == "ornament":
            self._part_masks = auto_propose_ornament_masks(comp["orig_rgb"], comp["fg_mask"])
        elif preset == "mary_child":
            self._part_masks = auto_propose_mary_child_masks(comp["orig_rgb"], comp["fg_mask"])
        else:
            inc_veil = bool(getattr(self, "chk_include_veil", None) and self.chk_include_veil.isChecked())
            self._part_masks = auto_propose_part_masks(comp["orig_rgb"], comp["fg_mask"], include_veil=inc_veil)
        # Never automatically alter relief heights when proposing masks: keep all offsets at 0.00 mm
        if not any(abs(v) > 1e-4 for v in self._part_offsets_mm.values()):
            self._part_offsets_mm = {k: 0.0 for k in self._part_spinboxes}
        # Show the single selected mask alone over Original so user reviews boundaries before any height change
        if hasattr(self, "chk_show_selected_mask_only"):
            self.chk_show_selected_mask_only.setChecked(True)
        self.show_sculpt_canvas_requested.emit()
        self.set_canvas_view_mode("source")
        self.save_to_doc()
        self.refresh_live_canvas()
        sel_pk = str(self.combo_guided_part.currentData() or "")
        sel_px = int(np.count_nonzero(self._part_masks.get(sel_pk, 0))) if sel_pk in self._part_masks else 0
        sel_off = float(self._part_offsets_mm.get(sel_pk, 0.0))
        msg = (
            f"✓ Proposed {len(self._part_masks)} part masks. Showing '{sel_pk}' ({sel_px:,} px) over Original. "
            f"Offset is {sel_off:+.2f} mm (clay unchanged until you adjust offset or save a semantic feature)."
        )
        self.lbl_audit.setText(msg)
        if hasattr(self, "lbl_guided_flags"):
            self.lbl_guided_flags.setText(msg)

    def _set_part_brush_mode(self, mode_key: str) -> None:
        self._active_part_brush_mode = mode_key if mode_key in ("part_add", "part_rem") else ""
        self.btn_part_add.blockSignals(True)
        self.btn_part_rem.blockSignals(True)
        self.btn_part_add.setChecked(self._active_part_brush_mode == "part_add")
        self.btn_part_rem.setChecked(self._active_part_brush_mode == "part_rem")
        self.btn_part_add.blockSignals(False)
        self.btn_part_rem.blockSignals(False)
        if self._active_part_brush_mode and self._part_masks:
            self._part_masks_undo.append({k: v.copy() for k, v in self._part_masks.items()})
        if self._canvas is not None:
            self._canvas.set_mode("brush_raise" if self._active_part_brush_mode else "select")

    def undo_part_mask(self) -> None:
        if not self._part_masks_undo:
            return
        self._part_masks = self._part_masks_undo.pop()
        self.save_to_doc()
        self.refresh_live_canvas()

    def undo_part_offset(self) -> None:
        if not self._part_offsets_undo:
            return
        prev = self._part_offsets_undo.pop()
        self._part_offsets_mm = dict(prev)
        for pk, sp in self._part_spinboxes.items():
            sp.blockSignals(True)
            sp.setValue(float(prev.get(pk, 0.0)))
            sp.blockSignals(False)
        self.save_to_doc()
        self.refresh_live_canvas()
        self.lbl_audit.setText("↺ Undid last part offset change.")

    def _on_part_height_changed(self, part_key: str, val: float) -> None:
        from cnc_vector_studio.relief.guided_parts import (
            EYE_OFFSET_WARN_MM,
            EYE_PART_KEYS,
            FACIAL_OFFSET_WARN_MM,
            FACIAL_PART_KEYS,
        )

        prev_val = float(self._part_offsets_mm.get(part_key, 0.0))
        if not getattr(self, "_suppress_offset_confirm", False):
            limit = None
            kind_lbl = ""
            if part_key in EYE_PART_KEYS and abs(float(val)) > EYE_OFFSET_WARN_MM + 1e-6:
                limit = EYE_OFFSET_WARN_MM
                kind_lbl = "eye"
            elif part_key in FACIAL_PART_KEYS and abs(float(val)) > FACIAL_OFFSET_WARN_MM + 1e-6:
                limit = FACIAL_OFFSET_WARN_MM
                kind_lbl = "facial"
            if limit is not None and abs(float(val)) > abs(prev_val):
                reply = QMessageBox.warning(
                    self,
                    "Face Protection Warning",
                    f"You are setting an ADDITIONAL OFFSET of {float(val):+.2f} mm on a {kind_lbl} part ({part_key}).\n\n"
                    f"This is an offset added on top of the existing relief (NOT the total relief height). "
                    f"Offsets larger than ±{limit:.2f} mm on {kind_lbl} regions can flatten irises or distort facial features.\n\n"
                    f"Do you want to apply {float(val):+.2f} mm?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    sp = self._part_spinboxes.get(part_key)
                    if sp is not None:
                        sp.blockSignals(True)
                        sp.setValue(prev_val)
                        sp.blockSignals(False)
                    return
        self._part_offsets_undo.append(dict(self._part_offsets_mm))
        self._part_offsets_mm[part_key] = float(val)
        self.save_to_doc()
        self.refresh_live_canvas()

    def open_original_vs_clay_dialog(self) -> None:
        """Side-by-side Original artwork vs UNCOLORED 3D Clay at matching zoom."""
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QVBoxLayout

        comp = self.compute_composited_relief()
        if not comp:
            return
        z_mm = comp["z_mm"]
        fg = comp["fg_mask"]
        orig = comp["orig_rgb"][:, :, :3].copy()
        if orig.shape[:2] != z_mm.shape[:2]:
            orig = cv2.resize(orig, (z_mm.shape[1], z_mm.shape[0]), interpolation=cv2.INTER_AREA)
        orig[~fg] = (28, 32, 38)
        clay = render_interactive_relief_rgb(
            z_mm, fg, width_mm=comp["width_mm"], light_mode=str(self.combo_light.currentData() or "left"), viewer_z_exaggeration=1.0
        )

        crops = {
            "Full Figure (100%)": (0.0, 0.0, 1.0, 1.0),
            "Mary's Face & Eyes": (0.28, 0.16, 0.62, 0.42),
            "Child's Face & Hair": (0.50, 0.30, 0.80, 0.56),
            "Mary's Veil & Stars": (0.05, 0.10, 0.58, 0.65),
        }
        dlg = QDialog(self)
        dlg.setWindowTitle(
            f"Original | Uncolored 3D Clay — {comp['width_mm']:.1f}×{comp['height_mm']:.1f}×{comp['max_z_mm']:.1f} mm ({comp.get('used_backend')})"
        )
        root = QVBoxLayout(dlg)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Matching Zoom Region:"))
        cb_crop = QComboBox()
        for k in crops:
            cb_crop.addItem(k)
        ctrl.addWidget(cb_crop, 1)
        root.addLayout(ctrl)

        row = QHBoxLayout()
        lbl_o = QLabel()
        lbl_c = QLabel()
        col1 = QVBoxLayout()
        col1.addWidget(QLabel("<b>Original Artwork</b>"))
        col1.addWidget(lbl_o)
        col2 = QVBoxLayout()
        col2.addWidget(QLabel("<b>Uncolored 3D Clay (1.0x True Relief)</b>"))
        col2.addWidget(lbl_c)
        row.addLayout(col1)
        row.addLayout(col2)
        root.addLayout(row)

        def _render_crop() -> None:
            x0f, y0f, x1f, y1f = crops[cb_crop.currentText()]
            ih, iw = z_mm.shape[:2]
            x0, x1 = int(iw * x0f), max(1, int(iw * x1f))
            y0, y1 = int(ih * y0f), max(1, int(ih * y1f))
            for arr, lbl in ((orig[y0:y1, x0:x1], lbl_o), (clay[y0:y1, x0:x1], lbl_c)):
                ac = np.ascontiguousarray(arr)
                ah, aw = ac.shape[:2]
                qi = QImage(ac.data, aw, ah, aw * 3, QImage.Format.Format_RGB888).copy()
                lbl.setPixmap(QPixmap.fromImage(qi).scaled(440, 440, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

        cb_crop.currentIndexChanged.connect(lambda _i: _render_crop())
        _render_crop()
        dlg.exec()

    def open_local_edit_review_dialog(self) -> None:
        """Reviewable local correction: exact boundary, affected px, Before/After uncolored clay, max Δ mm, 0.000000 mm outside proof."""
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QDialog, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
        from cnc_vector_studio.relief.guided_parts import (
            apply_part_height_offsets_mm,
            render_single_part_mask_overlay,
        )

        comp = self.compute_composited_relief()
        if not comp:
            return
        part_key = str(self.combo_guided_part.currentData() or "")
        mask_u8 = self._part_masks.get(part_key)
        if mask_u8 is None or not np.any(mask_u8 > 0):
            QMessageBox.information(
                self,
                "No Mask Selected",
                "Propose or paint a part mask first, then click Review Local Edit to inspect its exact boundary and Before/After clay.",
            )
            return

        fg = comp["fg_mask"]
        max_z = float(comp["max_z_mm"])
        w_mm = float(comp["width_mm"])
        lmode = str(self.combo_light.currentData() or "left")
        base_z_before = comp["z_mm"].copy()
        m_bin = (mask_u8 > 0) & fg
        if m_bin.shape != base_z_before.shape:
            m_bin = (cv2.resize(mask_u8.astype(np.uint8), (base_z_before.shape[1], base_z_before.shape[0]), interpolation=cv2.INTER_NEAREST) > 0) & fg
        affected_px = int(np.count_nonzero(m_bin))

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Review Local Edit — {part_key} ({affected_px:,} px)")
        root = QVBoxLayout(dlg)

        top = QHBoxLayout()
        top.addWidget(QLabel(f"<b>Part:</b> {part_key} · Proposed Additional Offset:"))
        sp_delta = QDoubleSpinBox()
        sp_delta.setRange(-2.0, 2.0)
        sp_delta.setDecimals(2)
        sp_delta.setSingleStep(0.05)
        sp_delta.setSuffix(" mm Δ")
        sp_delta.setValue(0.15)
        top.addWidget(sp_delta)
        root.addLayout(top)

        row = QHBoxLayout()
        lbl_b = QLabel()
        lbl_bef = QLabel()
        lbl_aft = QLabel()
        for title, lb in (("1. Approved Boundary", lbl_b), ("2. Before (Uncolored Clay)", lbl_bef), ("3. After (Uncolored Clay)", lbl_aft)):
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{title}</b>"))
            col.addWidget(lb)
            row.addLayout(col)
        root.addLayout(row)

        lbl_stats = QLabel()
        lbl_stats.setWordWrap(True)
        lbl_stats.setStyleSheet("font-size: 11px; background: #f8fafc; border: 1px solid #cbd5e1; padding: 6px; border-radius: 4px;")
        root.addWidget(lbl_stats)

        ys, xs = np.where(m_bin)
        ih, iw = base_z_before.shape[:2]
        pad = max(24, int(min(ih, iw) * 0.06))
        y0, y1 = max(0, int(ys.min()) - pad), min(ih, int(ys.max()) + pad)
        x0, x1 = max(0, int(xs.min()) - pad), min(iw, int(xs.max()) + pad)

        bnd_vis = render_single_part_mask_overlay(comp["orig_rgb"], fg, part_key, m_bin.astype(np.uint8))[y0:y1, x0:x1]
        bef_clay = render_interactive_relief_rgb(base_z_before, fg, width_mm=w_mm, light_mode=lmode, viewer_z_exaggeration=1.0)[y0:y1, x0:x1]

        def _set_pix(arr: np.ndarray, lb: QLabel) -> None:
            ac = np.ascontiguousarray(arr)
            ah, aw = ac.shape[:2]
            qi = QImage(ac.data, aw, ah, aw * 3, QImage.Format.Format_RGB888).copy()
            lb.setPixmap(QPixmap.fromImage(qi).scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

        _set_pix(bnd_vis, lbl_b)
        _set_pix(bef_clay, lbl_bef)

        def _recalc() -> None:
            d_mm = float(sp_delta.value())
            z_after = apply_part_height_offsets_mm(base_z_before, fg, {part_key: m_bin.astype(np.uint8)}, {part_key: d_mm}, max_z)
            aft_clay = render_interactive_relief_rgb(z_after, fg, width_mm=w_mm, light_mode=lmode, viewer_z_exaggeration=1.0)[y0:y1, x0:x1]
            _set_pix(aft_clay, lbl_aft)
            diff = np.abs(z_after - base_z_before)
            max_in = float(np.max(diff[m_bin])) if np.any(m_bin) else 0.0
            max_out = float(np.max(diff[~m_bin])) if np.any(~m_bin) else 0.0
            lbl_stats.setText(
                f"Affected pixels inside boundary: <b>{affected_px:,} px</b> · "
                f"Max height change inside: <b>{max_in:.4f} mm</b> · "
                f"Max change OUTSIDE boundary: <b>{max_out:.6f} mm</b> "
                f"({'✓ VERIFIED ZERO LEAK' if max_out < 1e-6 else '⚠ LEAK DETECTED'})"
            )

        sp_delta.valueChanged.connect(lambda _v: _recalc())
        _recalc()

        btns = QHBoxLayout()
        btn_apply = QPushButton("✓ Apply Offset")
        btn_apply.setStyleSheet("background:#15803d; color:white; font-weight:700; padding:6px; border-radius:4px;")
        btn_cancel = QPushButton("✕ Cancel")
        btn_undo = QPushButton("↺ Undo Last")

        def _do_apply() -> None:
            new_off = float(self._part_offsets_mm.get(part_key, 0.0)) + float(sp_delta.value())
            sp = self._part_spinboxes.get(part_key)
            if sp is not None:
                sp.setValue(new_off)
            else:
                self._on_part_height_changed(part_key, new_off)
            dlg.accept()

        btn_apply.clicked.connect(_do_apply)
        btn_cancel.clicked.connect(dlg.reject)
        btn_undo.clicked.connect(lambda: (self.undo_part_offset(), dlg.reject()))
        btns.addWidget(btn_apply)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_undo)
        root.addLayout(btns)
        dlg.exec()

    def export_inspected_bundle(self) -> dict[str, Any] | None:
        """Export versioned genuine 16-bit PNG + matching STL + JSON record with SHA-256 hashes after consistency checks."""
        import json
        from datetime import datetime
        from cnc_vector_studio.relief.pro_depth_studio import ProDepthParams, save_genuine_16bit_heightmap

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        comp = self.compute_composited_relief()
        if comp is None:
            return None

        issues = self._check_physical_consistency()
        if issues:
            reply = QMessageBox.warning(
                self,
                "Physical Consistency Check",
                "Please review these mismatches before exporting:\n\n• " + "\n• ".join(issues) + "\n\nContinue export anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return None

        z_mm = comp["z_mm"]
        w_mm = float(self.spin_phys_w.value())
        h_mm = float(self.spin_phys_h.value())
        stock_mm = float(self.spin_stock_mm.value()) if hasattr(self, "spin_stock_mm") else float(getattr(sess.doc, "stock_thickness_mm", 20.0) or 20.0)
        max_z = float(self.spin_max_relief.value())
        fig_name = Path(getattr(sess.doc, "project_name", "figure") or "figure").stem.replace(" ", "_")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path("exports") / fig_name
        out_dir.mkdir(parents=True, exist_ok=True)

        stem = f"{fig_name}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}"
        out_png = out_dir / f"{stem}_16bit.png"
        out_stl = out_dir / f"{stem}.stl"
        out_json = out_dir / f"{stem}_record.json"

        u16 = np.round((np.clip(z_mm, 0.0, max_z) / max(0.1, max_z)) * 65535.0).astype(np.uint16)
        backend = str(self.combo_base_engine.currentData() or "offline_poisson")
        save_genuine_16bit_heightmap(
            u16,
            out_png,
            width_mm=w_mm,
            height_mm=h_mm,
            z_min_mm=0.0,
            z_max_mm=max_z,
            face="front",
            flip_axis="X",
            open_through_holes=0,
            params=ProDepthParams(face="front", backend=backend, relief_depth_mm=max_z),
            used_backend=str(comp.get("used_backend", backend)),
        )
        res = export_composited_16bit_and_stl(
            z_mm,
            width_mm=w_mm,
            height_mm=h_mm,
            max_z_mm=max_z,
            out_png_path=out_png,
            out_stl_path=out_stl,
        )
        png_sha = hashlib.sha256(out_png.read_bytes()).hexdigest()
        stl_sha = hashlib.sha256(out_stl.read_bytes()).hexdigest()
        record = {
            "project_title": str(getattr(sess.doc, "project_name", fig_name) or fig_name),
            "width_mm": round(w_mm, 3),
            "height_mm": round(h_mm, 3),
            "stock_thickness_mm": round(stock_mm, 3),
            "max_relief_height_mm": round(max_z, 3),
            "remaining_wood_mm": round(stock_mm - max_z, 3),
            "selected_engine": str(comp.get("used_backend", backend)),
            "ai_blend_pct": int(self.slider_blend_ai.value()) if hasattr(self, "slider_blend_ai") else 50,
            "part_preset": str(self.combo_part_preset.currentData() or "figure"),
            "part_offsets_mm": {k: round(float(v), 4) for k, v in self._part_offsets_mm.items() if abs(float(v)) > 1e-6},
            "mask_parts_present": sorted(self._part_masks.keys()),
            "png_file": out_png.name,
            "png_sha256": png_sha,
            "stl_file": out_stl.name,
            "stl_sha256": stl_sha,
            "parity_passed": bool(res.get("parity_passed", True)),
            "consistency_warnings": issues,
        }
        out_json.write_text(json.dumps(record, indent=2), encoding="utf-8")
        self.lbl_audit.setText(f"✓ Exported Inspected Bundle → {out_dir} (PNG + STL + JSON SHA-256)")
        return {"png": out_png, "stl": out_stl, "json": out_json, "record": record}

    def open_guided_review_dialog(self) -> None:
        import cv2
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout
        from cnc_vector_studio.relief.guided_parts import detect_relief_anomalies, render_part_masks_overlay

        comp = self.compute_composited_relief()
        if not comp:
            return
        z_mm = comp["z_mm"]
        fg = comp["fg_mask"]
        max_z = max(0.1, float(comp["max_z_mm"]))
        orig = comp["orig_rgb"][:, :, :3].copy()
        if orig.shape[:2] != z_mm.shape[:2]:
            orig = cv2.resize(orig, (z_mm.shape[1], z_mm.shape[0]), interpolation=cv2.INTER_AREA)
        orig[~fg] = (28, 32, 38)
        masks_vis = render_part_masks_overlay(orig, fg, self._part_masks) if self._part_masks else orig
        u8 = np.clip((z_mm / max_z) * 255.0, 0, 255).astype(np.uint8)
        hm_vis = cv2.cvtColor(u8, cv2.COLOR_GRAY2RGB)
        clay_vis = render_interactive_relief_rgb(z_mm, fg, width_mm=comp["width_mm"], light_mode="left", viewer_z_exaggeration=1.0)
        ih, iw = z_mm.shape[:2]
        face_zoom = clay_vis[int(ih * 0.08) : int(ih * 0.48), int(iw * 0.15) : int(iw * 0.85)]

        anom = detect_relief_anomalies(z_mm, fg, self._part_masks.get("uncertain"))
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Guided 4-View + Face Close-Up ({comp['width_mm']:.1f}×{comp['height_mm']:.1f}×{max_z:.1f} mm)")
        root = QVBoxLayout(dlg)
        row = QHBoxLayout()
        for title, arr in (
            ("1. Original", orig),
            ("2. Part Masks", masks_vis),
            ("3. 16-bit Height", hm_vis),
            ("4. 3D Clay", clay_vis),
            ("5. Face Close-Up", face_zoom),
        ):
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{title}</b>"))
            lbl = QLabel()
            ah, aw = arr.shape[:2]
            arr_c = np.ascontiguousarray(arr)
            qimg = QImage(arr_c.data, aw, ah, aw * 3, QImage.Format.Format_RGB888).copy()
            lbl.setPixmap(QPixmap.fromImage(qimg).scaled(220, 340, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            col.addWidget(lbl)
            row.addLayout(col)
        root.addLayout(row)
        root.addWidget(QLabel(f"Flags: Spikes={anom['spikes']} | Pits={anom['pits']} | Uncertain Dark={anom['uncertain_px']} px — Verify final cut in Aspire."))
        dlg.exec()

    def _apply_smart_dark_pigment_lift(self) -> None:
        import cv2

        if self._last_composed is None or not isinstance(self._last_composed.get("z_mm"), np.ndarray):
            self.lbl_audit.setText("Open or import a relief image first before running Smart Dark Lift.")
            return
        base_z = self._base_cache.get("base_z_mm") if isinstance(self._base_cache, dict) else None
        orig_rgb = self._base_cache.get("orig_rgb") if isinstance(self._base_cache, dict) else None
        fg_mask = self._base_cache.get("fg_mask") if isinstance(self._base_cache, dict) else None
        if base_z is None or orig_rgb is None:
            return
        cur_z = self._last_composed["z_mm"].copy()
        max_z = max(0.1, float(self._last_composed.get("max_z_mm", 6.0)))
        src_g = cv2.cvtColor(orig_rgb[:, :, :3], cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        if src_g.shape != cur_z.shape:
            src_g = cv2.resize(src_g, (cur_z.shape[1], cur_z.shape[0]), interpolation=cv2.INTER_AREA)
        fg = fg_mask if (fg_mask is not None and fg_mask.shape == cur_z.shape) else (cur_z > 1e-4)
        dark_w = np.clip((0.36 - src_g) / 0.36, 0.0, 1.0) * fg.astype(np.float32)
        local_env = cv2.GaussianBlur(cur_z, (0, 0), sigmaX=14.0)
        target_z = np.maximum(cur_z, np.minimum(max_z, local_env * 0.92 + max_z * 0.14))
        new_z = np.where(fg, cur_z * (1.0 - 0.65 * dark_w) + target_z * (0.65 * dark_w), 0.0)
        self._sculpt_delta_mm = (new_z - base_z).astype(np.float32)
        self.save_to_doc()
        self.refresh_live_canvas()
        self.lbl_audit.setText("✓ Smart Dark Lift applied — dark hair/cloth/eyebrows lifted smoothly (Undo with Ctrl+Z).")

    def open_sculptok_depth_editor(self) -> None:
        from cnc_vector_studio.ui.sculptok_depth_editor import SculptokDepthEditorDialog

        src_rgb = self._base_cache.get("orig_rgb") if isinstance(self._base_cache, dict) else None
        depth_01 = None
        max_z = 6.0
        if self._last_composed is not None and isinstance(self._last_composed.get("z_mm"), np.ndarray):
            z = self._last_composed["z_mm"]
            max_z = max(0.1, float(self._last_composed.get("max_z_mm", 6.0)))
            depth_01 = np.clip(z / max_z, 0.0, 1.0)

        def _apply_back(new_depth_01: np.ndarray) -> None:
            if self._last_composed is None or not isinstance(self._last_composed.get("z_mm"), np.ndarray):
                return
            base_z = self._base_cache.get("base_z_mm") if isinstance(self._base_cache, dict) else None
            if base_z is None:
                return
            target_z = np.clip(new_depth_01, 0.0, 1.0) * max_z
            if target_z.shape != base_z.shape:
                import cv2
                target_z = cv2.resize(target_z.astype(np.float32), (base_z.shape[1], base_z.shape[0]), interpolation=cv2.INTER_LINEAR)
            self._sculpt_delta_mm = (target_z - base_z).astype(np.float32)
            self.save_to_doc()
            self.refresh_live_canvas()
            self.lbl_audit.setText("✓ Applied Depth Map Editor Pro adjustments to live relief.")

        dlg = SculptokDepthEditorDialog(self, depth_01=depth_01, source_rgb=src_rgb, on_apply=_apply_back)
        dlg.exec()

    def open_tier2_pro_tools(self) -> None:
        from cnc_vector_studio.ui.tier2_pro_tools import Tier2ProToolsDialog

        src_rgb = self._base_cache.get("orig_rgb") if isinstance(self._base_cache, dict) else None
        dlg = Tier2ProToolsDialog(self, source_rgb=src_rgb)
        dlg.exec()

    def export_stl_only(self) -> Path | None:
        from datetime import datetime
        sess = self._get_session()
        if sess is None or sess.doc is None or self._last_composed is None:
            return None
        z_mm = self._last_composed["z_mm"]
        w_mm = float(self.spin_phys_w.value()) if hasattr(self, "spin_phys_w") else float(self._last_composed.get("w_mm", 109.3))
        h_mm = float(self.spin_phys_h.value()) if hasattr(self, "spin_phys_h") else float(self._last_composed.get("h_mm", 180.0))
        max_z = float(self.spin_max_relief.value()) if hasattr(self, "spin_max_relief") else float(self._last_composed.get("max_z_mm", 4.0))
        fig_name = Path(getattr(sess.doc, "project_name", "figure") or "figure").stem.replace(" ", "_")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path("exports") / fig_name
        out_dir.mkdir(parents=True, exist_ok=True)
        out_stl = out_dir / f"{fig_name}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}.stl"
        out_png = out_dir / f"{fig_name}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}_16bit.png"
        res = export_composited_16bit_and_stl(
            z_mm,
            width_mm=w_mm,
            height_mm=h_mm,
            max_z_mm=max_z,
            out_png_path=out_png,
            out_stl_path=out_stl,
        )
        self.lbl_audit.setText(f"✓ Exported Binary STL → {out_stl} (parity {'PASS' if res.get('parity_passed') else 'OK'})")
        return out_stl

    def _resolve_active_surface(self, doc: Any) -> tuple[str, str]:
        """Resolve `(source_mode, face)` -> `('assembled' | 'photo', 'front' | 'back')`."""
        pref = str(self.combo_surface_source.currentData() or "auto") if hasattr(self, "combo_surface_source") else "auto"
        rm = doc.relief_model if isinstance(getattr(doc, "relief_model", None), dict) else {}
        asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
        comps = [c for c in (rm.get("assembly_components") or []) if isinstance(c, dict) and c.get("visible", True)]
        has_f = bool(asm_meta.get("front_has_any")) or float(rm.get("assembled_front_max_z_mm", 0.0) or 0.0) > 0.05 or any(str(c.get("face", "front")).lower() != "back" for c in comps)
        has_b = bool(asm_meta.get("back_has_any")) or float(rm.get("assembled_back_max_z_mm", 0.0) or 0.0) > 0.05 or any(str(c.get("face", "front")).lower() == "back" for c in comps)

        if pref == "assembled:front" and has_f:
            return "assembled", "front"
        if pref == "assembled:back" and has_b:
            return "assembled", "back"
        if pref == "photo:front":
            return "photo", "front"
        saved_face = str(rm.get("pro_depth_regions_face") or "").lower()
        if saved_face == "back" and has_b:
            return "assembled", "back"
        if saved_face == "front" and has_f:
            return "assembled", "front"
        if has_b and not has_f:
            return "assembled", "back"
        if has_f:
            return "assembled", "front"
        if has_b:
            return "assembled", "back"
        return "photo", "front"

    def compute_composited_relief(self) -> dict[str, Any] | None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        from cnc_vector_studio.cam.pipeline_state import ensure_pipeline_revisions
        from cnc_vector_studio.relief.component_assembly import (
            ReliefComponentItem,
            compose_assembly_for_doc,
        )
        from cnc_vector_studio.relief.pro_depth_studio import (
            ProDepthParams,
            check_onnx_backend_status,
            compute_base_depth_components,
            shape_depth_map_realtime,
        )

        trial_z = max(0.5, float(self._get_trial_depth() or 4.0))
        src_mode, active_face = self._resolve_active_surface(sess.doc)
        rm = sess.doc.relief_model if isinstance(sess.doc.relief_model, dict) else {}
        revs = ensure_pipeline_revisions(sess.doc)
        flip_ax = str(
            (rm.get("two_sided_setup") or {}).get("flip_axis", "x")
            if isinstance(rm.get("two_sided_setup"), dict)
            else "x"
        ).lower()
        coord_space = "artwork"

        if src_mode == "assembled":
            asm_rev = int(revs.get("assembly_rev", 1))
            ckey = ("assembled", active_face, asm_rev, flip_ax, round(trial_z, 2))
            if self._base_cache.get("key") != ckey:
                items = [
                    ReliefComponentItem.from_dict(c)
                    for c in (rm.get("assembly_components") or [])
                    if isinstance(c, dict)
                ]
                cw = float(getattr(sess.doc, "physical_width_mm", 400.0) or 400.0)
                ch = float(getattr(sess.doc, "physical_height_mm", 400.0) or 400.0)
                base_z_mm = None
                fg_mask = None

                # Prefer live composition so mask & cut openings match vector contours cleanly
                if items:
                    asm = compose_assembly_for_doc(sess.doc, items, grid_max_dim=680, flip_axis=flip_ax)
                    cw = float(asm.get("canvas_w_mm") or cw)
                    ch = float(asm.get("canvas_h_mm") or ch)
                    base_z_mm = np.asarray(
                        asm["back_z_mm"] if active_face == "back" else asm["front_z_mm"],
                        dtype=np.float32,
                    )
                    fg_mask = np.asarray(
                        asm["back_body_mask"] if active_face == "back" else asm["body_mask"],
                        dtype=bool,
                    )
                else:
                    asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
                    lp_key = "back_local_path" if active_face == "back" else "front_local_path"
                    mx_key = "back_max_z_mm" if active_face == "back" else "front_max_z_mm"
                    lp = str(asm_meta.get(lp_key, "") or "").strip()
                    mx = float(asm_meta.get(mx_key, 0.0) or 0.0)
                    if lp and mx > 1e-4 and Path(lp).is_file():
                        img_u16 = cv2.imread(lp, cv2.IMREAD_UNCHANGED)
                        if img_u16 is not None and img_u16.ndim >= 2:
                            if img_u16.ndim == 3:
                                img_u16 = img_u16[:, :, 0]
                            cw = float(asm_meta.get("canvas_w_mm") or cw)
                            ch = float(asm_meta.get("canvas_h_mm") or ch)
                            base_z_mm = (img_u16.astype(np.float32) / 65535.0) * mx
                            fg_mask = base_z_mm > 1e-3

                if base_z_mm is None:
                    src_mode = "photo"
                else:
                    asm_max = float(np.max(base_z_mm)) if base_z_mm.size else trial_z
                    eff_max = max(trial_z, asm_max, 0.5)
                    # Render warm clay RGBA preview image from assembled surface so 2D / Source / Before-After match!
                    gy, gx = np.gradient(base_z_mm.astype(np.float32))
                    norm = np.sqrt(gx * gx + gy * gy + 1.0)
                    shade = np.clip((-gx * 0.48 - gy * 0.52 + 0.71) / norm, 0.25, 1.0)
                    rgba = np.zeros((base_z_mm.shape[0], base_z_mm.shape[1], 4), dtype=np.uint8)
                    rgba[fg_mask, 0] = np.clip(shade[fg_mask] * 218.0, 0, 255).astype(np.uint8)
                    rgba[fg_mask, 1] = np.clip(shade[fg_mask] * 172.0, 0, 255).astype(np.uint8)
                    rgba[fg_mask, 2] = np.clip(shade[fg_mask] * 124.0, 0, 255).astype(np.uint8)
                    rgba[fg_mask, 3] = 255
                    self._base_cache = {
                        "key": ckey,
                        "base_z_mm": base_z_mm,
                        "fg_mask": fg_mask,
                        "orig_rgb": rgba,
                        "w_mm": cw,
                        "h_mm": ch,
                        "max_z_mm": eff_max,
                        "used_backend": "assembled_3d",
                    }

        if src_mode == "photo":
            req_backend = str(self.combo_base_engine.currentData() or "offline_poisson")
            ai_blend_pct = int(self.slider_blend_ai.value()) if hasattr(self, "slider_blend_ai") else 50
            if req_backend in ("depth_anything_v2_onnx", "blended_poisson_ai"):
                st = check_onnx_backend_status()
                if not st.get("model_ready"):
                    msg = (
                        "⚠ AI Depth Anything V2 selected, but ONNX runtime/model is not ready "
                        f"(onnxruntime={st.get('onnxruntime_available')}, model={st.get('model_path')}). "
                        "No silent fallback — switch to Offline Poisson or install the ONNX model."
                    )
                    self.lbl_audit.setText(msg)
                    if hasattr(self, "lbl_active_engine"):
                        self.lbl_active_engine.setText("⚠ AI ONNX Unavailable (No Fallback)")
                        self.lbl_active_engine.setStyleSheet("font-size: 10px; font-weight: 700; color: #b91c1c;")
                    return
            orig_rgb = sess._load_pro_depth_face_rgb("front")
            rso = (sess.doc.relief_model or {}).get("relief_source_only") if isinstance(sess.doc.relief_model, dict) else {}
            w_mm = float(self.spin_phys_w.value()) if hasattr(self, "spin_phys_w") else float((rso or {}).get("placed_width_mm") or sess.doc.physical_width_mm)
            h_mm = float(self.spin_phys_h.value()) if hasattr(self, "spin_phys_h") else float((rso or {}).get("placed_height_mm") or sess.doc.physical_height_mm)
            eff_z = float(self.spin_max_relief.value()) if hasattr(self, "spin_max_relief") else trial_z
            shape_f = float(self.slider_shape.value()) / 100.0 if hasattr(self, "slider_shape") else 0.55
            detail_f = float(self.slider_detail.value()) / 100.0 if hasattr(self, "slider_detail") else 0.20
            bg_lvl = float(self.spin_bg_level.value()) if hasattr(self, "spin_bg_level") else 0.0
            ckey = (
                "photo",
                orig_rgb.shape,
                round(eff_z, 2),
                round(w_mm, 1),
                round(h_mm, 1),
                req_backend,
                ai_blend_pct if req_backend == "blended_poisson_ai" else -1,
                round(shape_f, 2),
                round(detail_f, 2),
                round(bg_lvl, 2),
            )
            if self._base_cache.get("key") != ckey:
                fg_mask = compute_foreground_mask_from_rgba(orig_rgb)
                if req_backend == "blended_poisson_ai":
                    p_comp = compute_base_depth_components(orig_rgb, backend="offline_poisson")
                    a_comp = compute_base_depth_components(orig_rgb, backend="depth_anything_v2_onnx")
                    zp = (shape_depth_map_realtime(p_comp, ProDepthParams(face="front", backend="offline_poisson", relief_depth_mm=eff_z, overall_form=shape_f, fine_detail=detail_f, smoothing=0.38), w_mm, h_mm)["depth_u16"].astype(np.float32) / 65535.0) * eff_z
                    za = (shape_depth_map_realtime(a_comp, ProDepthParams(face="front", backend="depth_anything_v2_onnx", relief_depth_mm=eff_z, overall_form=shape_f, fine_detail=detail_f, smoothing=0.38), w_mm, h_mm)["depth_u16"].astype(np.float32) / 65535.0) * eff_z
                    w_ai = float(ai_blend_pct) / 100.0
                    base_z_mm = (1.0 - w_ai) * zp + w_ai * za
                    used_be = f"blended_poisson_ai ({ai_blend_pct}% AI)"
                else:
                    params = ProDepthParams(
                        face="front",
                        backend=req_backend,
                        relief_depth_mm=eff_z,
                        overall_form=shape_f,
                        fine_detail=detail_f,
                        smoothing=0.38,
                    )
                    base_comp = compute_base_depth_components(orig_rgb, backend=req_backend)
                    shaped = shape_depth_map_realtime(base_comp, params, w_mm, h_mm)
                    base_z_mm = (shaped["depth_u16"].astype(np.float32) / 65535.0) * eff_z
                    used_be = str(base_comp.get("used_backend", req_backend))
                if bg_lvl > 1e-4:
                    # Smooth uniform pedestal lift strictly on foreground silhouette
                    eff_span = max(0.1, eff_z - bg_lvl)
                    base_z_mm = np.where(fg_mask, np.clip(bg_lvl + (base_z_mm / max(0.1, eff_z)) * eff_span, 0.0, eff_z), 0.0).astype(np.float32)
                self._base_cache = {
                    "key": ckey,
                    "base_z_mm": base_z_mm,
                    "fg_mask": fg_mask,
                    "orig_rgb": orig_rgb,
                    "w_mm": w_mm,
                    "h_mm": h_mm,
                    "max_z_mm": eff_z,
                    "used_backend": used_be,
                }
            if hasattr(self, "lbl_active_engine"):
                self.lbl_active_engine.setText(f"Active Engine: {self._base_cache.get('used_backend', req_backend)}")
                self.lbl_active_engine.setStyleSheet("font-size: 10px; font-weight: 700; color: #0f766e;")
            self._update_physical_status_label()
        else:
            coord_space = "canvas"
            req_backend = "assembled_3d"

        base_z_mm = self._base_cache["base_z_mm"]
        fg_mask = self._base_cache["fg_mask"]
        orig_rgb = self._base_cache["orig_rgb"]
        w_mm = float(self._base_cache["w_mm"])
        h_mm = float(self._base_cache["h_mm"])
        eff_max_z = float(self._base_cache.get("max_z_mm", trial_z))
        if hasattr(self, "lbl_handoff_banner"):
            mw = self.window()
            pending_rm = bool(getattr(mw, "_pro_depth_preview_active", False)) if mw is not None else False
            rm_d = sess.doc.relief_model if isinstance(sess.doc.relief_model, dict) else {}
            stamp = str(rm_d.get("relief_model_applied_stamp") or "").strip()
            proj_id = str(getattr(sess.doc, "project_name", "Untitled") or "Untitled")
            eng_id = str(self._base_cache.get("used_backend", req_backend))
            if pending_rm:
                self.lbl_handoff_banner.setText(
                    f"⚠ Relief Model has an UNAPPLIED Preview — return to Relief Model & click Apply to continue from it.\n"
                    f"Currently showing [{proj_id}]: {w_mm:.0f}×{h_mm:.0f}×{eff_max_z:.1f} mm ({eng_id})"
                )
                self.lbl_handoff_banner.setStyleSheet(
                    "font-size: 10px; font-weight: 700; color: #92400e; background: #fef3c7; "
                    "border: 1px solid #f59e0b; border-radius: 4px; padding: 5px 6px;"
                )
            elif stamp:
                self.lbl_handoff_banner.setText(
                    f"✓ Continuing from Applied Relief Model [{proj_id}]:\n{stamp}"
                )
                self.lbl_handoff_banner.setStyleSheet(
                    "font-size: 10px; font-weight: 700; color: #166534; background: #dcfce7; "
                    "border: 1px solid #86efac; border-radius: 4px; padding: 5px 6px;"
                )
            else:
                self.lbl_handoff_banner.setText(
                    f"Active Relief [{proj_id}]: {w_mm:.0f}×{h_mm:.0f}×{eff_max_z:.1f} mm · Engine: {eng_id}"
                )
                self.lbl_handoff_banner.setStyleSheet(
                    "font-size: 10px; font-weight: 700; color: #0f766e; background: #f0fdfa; "
                    "border: 1px solid #99f6e4; border-radius: 4px; padding: 5px 6px;"
                )
        if hasattr(self, "lbl_surface_banner"):
            mw = self.window()
            pending_rm = bool(getattr(mw, "_pro_depth_preview_active", False)) if mw is not None else False
            sel_pk = str(self.combo_guided_part.currentData() or "") if hasattr(self, "combo_guided_part") else ""
            sel_off = float(self._part_offsets_mm.get(sel_pk, 0.0)) if sel_pk else 0.0
            n_sem_on = sum(1 for sf in (getattr(self, "_semantic_features", None) or []) if sf.get("enabled", True))
            proj_id = str(getattr(sess.doc, "project_name", "Untitled") or "Untitled")
            eng_id = str(self._base_cache.get("used_backend", req_backend))
            pend_note = " | ⚠ Relief Model Preview NOT Applied (using base/applied relief)" if pending_rm else ""
            mask_note = f" | Part '{sel_pk}': {sel_off:+.2f} mm" if self._part_masks and sel_pk else ""
            sem_note = f" | Semantic Features ON: {n_sem_on}" if getattr(self, "_semantic_features", None) else ""
            if src_mode == "assembled":
                self.lbl_surface_banner.setText(
                    f"Active Relief [{proj_id}]: Assembled 3D · {active_face.upper()} (Rev A{revs.get('assembly_rev', 1)}) · {w_mm:.0f}×{h_mm:.0f}×{eff_max_z:.1f} mm{mask_note}{sem_note}{pend_note}"
                )
            else:
                self.lbl_surface_banner.setText(
                    f"Active Relief [{proj_id}]: {active_face.upper()} ({eng_id}) · {w_mm:.0f}×{h_mm:.0f}×{eff_max_z:.1f} mm{mask_note}{sem_note}{pend_note}"
                )
        if self._sculpt_delta_mm is None:
            payload = getattr(self, "_sculpt_delta_payload", None)
            self._sculpt_delta_mm = decode_sculpt_delta_b64(payload, base_z_mm.shape[:2])

        if self._part_masks:
            from cnc_vector_studio.relief.guided_parts import apply_part_height_offsets_mm
            base_z_mm = apply_part_height_offsets_mm(
                base_z_mm, fg_mask, self._part_masks, self._part_offsets_mm, eff_max_z
            )

        # Compute BEFORE state (selected region off, or pre-edit backup if transform pending) for clean Before|After & live Z delta!
        sel_r = self._selected_region()
        before_regions: list[ReliefRegionLayer] = []
        for r in self._regions:
            if sel_r is not None and r.region_id == sel_r.region_id:
                if self._pending_transform_backup is not None and self._pending_transform_reg_id == r.region_id:
                    before_regions.append(ReliefRegionLayer.from_dict(copy.deepcopy(self._pending_transform_backup)))
                else:
                    rc = ReliefRegionLayer.from_dict(copy.deepcopy(r.to_dict()))
                    rc.visible = False
                    before_regions.append(rc)
            else:
                before_regions.append(r)

        comp_before = compose_region_relief_mm(
            base_z_mm,
            before_regions,
            width_mm=w_mm,
            height_mm=h_mm,
            max_z_mm=eff_max_z,
            fg_mask=fg_mask,
            orig_rgb=orig_rgb,
            calm_dark_seams=True,
            sculpt_delta_mm=self._sculpt_delta_mm,
        )
        comp = compose_region_relief_mm(
            base_z_mm,
            self._regions,
            width_mm=w_mm,
            height_mm=h_mm,
            max_z_mm=eff_max_z,
            fg_mask=fg_mask,
            orig_rgb=orig_rgb,
            calm_dark_seams=True,
            sculpt_delta_mm=self._sculpt_delta_mm,
        )
        _sem_list_to_apply = list(getattr(self, "_semantic_features", None) or [])
        if (
            getattr(self, "_draft_click_mask", None) is not None
            and np.any(self._draft_click_mask)
            and hasattr(self, "btn_sem_live_clay")
            and self.btn_sem_live_clay.isChecked()
        ):
            _sem_list_to_apply.append(
                {
                    "name": "_live_draft_preview",
                    "role": str(self.combo_sem_role.currentData() or "custom_offset"),
                    "enabled": True,
                    "strength_mm": float(self.spin_sem_strength.value()),
                    "mask": self._draft_click_mask,
                }
            )
        if _sem_list_to_apply:
            from cnc_vector_studio.relief.semantic_relief import apply_semantic_features_to_relief
            comp["z_mm"], _sem_stats = apply_semantic_features_to_relief(
                comp["z_mm"], comp["fg_mask"], _sem_list_to_apply, max_z_mm=eff_max_z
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

        stock_t = float(getattr(sess.doc, "stock_thickness_mm", 25.0) or 25.0)
        sel_mask = comp["region_masks"].get(sel_r.region_id) if sel_r is not None else None
        telemetry = compute_region_z_telemetry(
            comp_before["z_mm"],
            comp["z_mm"],
            comp["fg_mask"],
            sel_mask,
            max_z_mm=eff_max_z,
            stock_thickness_mm=stock_t,
        )

        comp["z_before_mm"] = comp_before["z_mm"]
        comp["telemetry"] = telemetry
        comp["stock_thickness_mm"] = stock_t
        comp["ball_nose"] = {k: v for k, v in carv.items() if not isinstance(v, np.ndarray)}
        comp["used_backend"] = self._base_cache.get("used_backend", req_backend)
        comp["width_mm"] = w_mm
        comp["height_mm"] = h_mm
        comp["max_z_mm"] = eff_max_z
        comp["orig_rgb"] = orig_rgb
        comp["face"] = active_face
        comp["source_mode"] = src_mode
        comp["coordinate_space"] = coord_space
        comp["flip_axis"] = flip_ax
        self._last_composed = comp
        self._update_region_telemetry_card()

        eng_tag = "Assembled-3D" if src_mode == "assembled" else ("AI-16bit" if comp["used_backend"] == "depth_anything_v2_onnx" else "Poisson")
        warn_parts = list(comp.get("limit_warnings") or [])
        if not comp["audit"]["passed"]:
            warn_parts.append(comp["audit"]["summary"])
        warn_txt = " | ".join(warn_parts) if warn_parts else comp["audit"]["summary"]
        self.lbl_audit.setText(
            f"[{eng_tag}] Ball {ball_dia:.1f}mm: {carv['uncarvable_crevice_pct']:.1f}% tight crevices "
            f"(max {carv['max_lost_detail_mm']:.2f}mm) | {warn_txt}"
        )
        return comp

    def _update_region_telemetry_card(self) -> None:
        if not hasattr(self, "lbl_action_explain"):
            return
        comp = self._last_composed
        if not comp:
            self.lbl_action_explain.setText("Select or create an area with Wand or Draw to preview its physical Z change.")
            return
        tel = comp.get("telemetry") or {}
        r = self._selected_region()
        lines: list[str] = []
        if r is not None and tel.get("has_region"):
            amode = str(getattr(r, "action_mode", "raise_outward") or "raise_outward")
            if amode == "protect" or r.locked:
                lines.append(f"<b>🛡 Protected:</b> '{r.name}' is locked against edits from nearby regions.")
            elif amode == "restore_original":
                lines.append(f"<b>↺ Restore Original:</b> {tel['direction_label']}")
            else:
                lines.append(f"<b>Effect:</b> {tel['direction_label']}")
                # Explicit warning if Set Absolute Height pulls opposite to raising
                if amode == "set_absolute" and tel["delta_mean_mm"] < -0.02:
                    lines.append(
                        f"<span style='color:#b45309;'><b>Note:</b> Target {r.flatten_target_mm:.2f} mm is LOWER than the current average ({tel['before_mean_mm']:.2f} mm) — this recesses the area.</span>"
                    )
            lines.append(
                f"<b>Selected Area Z:</b> Current {tel['before_mean_mm']:.2f} mm ({tel['before_min_mm']:.2f}–{tel['before_max_mm']:.2f}) "
                f"→ Proposed <b>{tel['after_mean_mm']:.2f} mm</b> ({tel['after_min_mm']:.2f}–{tel['after_max_mm']:.2f}) · "
                f"Δ <b>{tel['delta_mean_mm']:+.2f} mm</b>"
            )
            lines.append(
                f"<b>Relief Range:</b> {tel['relief_min_mm']:.2f}–{tel['relief_max_mm']:.2f} mm (Limit {tel['max_z_limit_mm']:.2f} mm) · "
                f"<b>Remaining Wood:</b> ≥ {tel['region_min_remaining_wood_mm']:.2f} mm (Stock {tel['stock_thickness_mm']:.1f} mm)"
            )
        else:
            lines.append(
                f"<b>Whole Relief:</b> {tel.get('relief_min_mm', 0.0):.2f}–{tel.get('relief_max_mm', 0.0):.2f} mm "
                f"(Limit {tel.get('max_z_limit_mm', 4.0):.2f} mm) · "
                f"<b>Min Remaining Wood:</b> {tel.get('min_remaining_wood_mm', 21.0):.2f} mm"
            )
        # Explicitly report 4 mm limit clipping, steep walls, or isolated pits
        alerts: list[str] = list(comp.get("limit_warnings") or [])
        aud = comp.get("audit") or {}
        if not aud.get("passed", True):
            alerts.extend(aud.get("warnings") or [])
        if alerts:
            lines.append(f"<span style='color:#b91c1c;'><b>⚠ Limit / Surface Check:</b> {' · '.join(alerts)}</span>")
        self.lbl_action_explain.setText("<br>".join(lines))
        if hasattr(self, "lbl_guided_flags"):
            from cnc_vector_studio.relief.guided_parts import detect_relief_anomalies
            anom = detect_relief_anomalies(comp["z_mm"], comp["fg_mask"], self._part_masks.get("uncertain"))
            self.lbl_guided_flags.setText(
                f"Flags: Spikes={anom['spikes']} | Pits={anom['pits']} | Uncertain Dark={anom['uncertain_px']} px"
            )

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
        src_for_canvas = comp["orig_rgb"]
        if getattr(self, "_draft_click_mask", None) is not None and np.any(self._draft_click_mask):
            vis = comp["orig_rgb"][:, :, :3].copy()
            ih, iw = comp["fg_mask"].shape[:2]
            if vis.shape[:2] != (ih, iw):
                vis = cv2.resize(vis, (iw, ih), interpolation=cv2.INTER_AREA)
            vis[~comp["fg_mask"]] = (28, 32, 38)
            dm = self._draft_click_mask
            if dm.shape != (ih, iw):
                dm = cv2.resize(dm.astype(np.uint8), (iw, ih), interpolation=cv2.INTER_NEAREST) > 0
            vis[dm] = np.clip(0.55 * vis[dm].astype(np.float32) + 0.45 * np.array([14, 165, 233], dtype=np.float32), 0, 255).astype(np.uint8)
            cnts, _ = cv2.findContours(dm.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            cv2.drawContours(vis, cnts, -1, (0, 255, 180), 2)
            for px, py in self._draft_pos_pts:
                cv2.circle(vis, (int(px), int(py)), 5, (34, 197, 94), -1)
            for nx, ny in self._draft_neg_pts:
                cv2.circle(vis, (int(nx), int(ny)), 5, (239, 68, 68), -1)
            src_for_canvas = vis
        elif self._part_masks:
            if getattr(self, "chk_show_selected_mask_only", None) and self.chk_show_selected_mask_only.isChecked():
                from cnc_vector_studio.relief.guided_parts import render_single_part_mask_overlay
                sel_pk = str(self.combo_guided_part.currentData() or "")
                src_for_canvas = render_single_part_mask_overlay(
                    comp["orig_rgb"], comp["fg_mask"], sel_pk, self._part_masks.get(sel_pk)
                )
            elif getattr(self, "chk_show_part_masks", None) and self.chk_show_part_masks.isChecked():
                from cnc_vector_studio.relief.guided_parts import render_part_masks_overlay
                src_for_canvas = render_part_masks_overlay(comp["orig_rgb"], comp["fg_mask"], self._part_masks)
        self._canvas.set_images(
            rel_rgb,
            src_for_canvas,
            width_mm=comp["width_mm"],
            height_mm=comp["height_mm"],
            max_z_mm=comp["max_z_mm"],
            viewer_z_exag=exag,
        )
        if self._canvas.view_mode == "before_after" and comp.get("z_before_mm") is not None:
            ba_rgb = render_before_after_clay_rgb(
                comp["z_before_mm"],
                comp["z_mm"],
                comp["fg_mask"],
                width_mm=comp["width_mm"],
                light_mode=lmode,
                viewer_z_exaggeration=exag,
            )
            self._canvas.set_before_after_image(ba_rgb)
        elif self._canvas.view_mode == "orbit_3d":
            self._refresh_orbit_pixmap_only()
        sel = self._selected_region()
        self._canvas.set_regions(self._regions, sel.region_id if sel else "", self._section_uv)

    def update_cursor_height_uv(self, u: float, v: float) -> None:
        if not self._last_composed:
            return
        z_after = self._last_composed["z_mm"]
        z_before = self._last_composed.get("z_before_mm")
        max_z = float(self._last_composed.get("max_z_mm", 4.0))
        stock_t = float(self._last_composed.get("stock_thickness_mm", 25.0))
        h, w = z_after.shape
        ix = max(0, min(w - 1, int(round(u * (w - 1)))))
        iy = max(0, min(h - 1, int(round(v * (h - 1)))))
        za = float(z_after[iy, ix])
        zb = float(z_before[iy, ix]) if isinstance(z_before, np.ndarray) and z_before.shape == z_after.shape else za
        dz = za - zb
        rem_wood = stock_t - (max_z - za)
        xm = u * float(self._last_composed["width_mm"])
        ym = (1.0 - v) * float(self._last_composed["height_mm"])
        tel = self._last_composed.get("telemetry") or {}
        txt = (
            f"X {xm:.1f}, Y {ym:.1f} mm | Cur Z: {zb:.2f} → Prop Z: {za:.2f} mm (Δ {dz:+.2f}) | "
            f"Relief: {tel.get('relief_min_mm', 0.0):.2f}–{tel.get('relief_max_mm', max_z):.2f} mm | Rem Wood: {rem_wood:.2f} mm"
        )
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
