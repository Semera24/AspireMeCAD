"""Coherent Full-Window Workspace Redesign Controller for CNC Vector Studio.

Implements:
1. Single compact top navigation row (`Artwork | Relief | Setup | Toolpaths | Simulate | Export`
   + `Undo | Redo | Tools ▾ | Layers/Levels | Inspector`), reclaiming ~150 px of vertical canvas.
2. Independently collapsible & resizable Left Dock (`LayersLevelsPanel`) showing ONLY the relevant
   manager for the active view (2D Layers in 2D View, 3D Levels in 3D View) with a 1-click switch.
3. Single adaptive 36 px contextual View Bar with STRICT 2D vs. 3D separation (zero clipped labels
   at 1280x800, zero duplicate Front/Back/Fit controls, never showing 2D Canvas + 3D Measure together).
4. Atomic Front <-> Back face synchronization with independent Front/Back active 3D Level memory.
5. Independent Canvas Background control (`Light`, `Dark`, `Neutral Gray`, `Custom Color`) applied
   immediately in 2D and 3D with automatic contrast adaptation and project persistence.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QDockWidget,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.ui.design_studio_panel import DesignStudioPanel
from cnc_vector_studio.ui.layers_levels_panel import LayersLevelsPanel
from cnc_vector_studio.ui.component_assembly_canvas import ComponentAssemblyCanvas
from cnc_vector_studio.ui.component_assembly_panel import ComponentAssemblyPanel
from cnc_vector_studio.ui.relief_regions_panel import ReliefRegionsPanel
from cnc_vector_studio.ui.relief_sculpt_canvas import ReliefRegionSculptCanvas
from cnc_vector_studio.ui.toolpath_preview_panel import ToolpathPreviewPanel
from cnc_vector_studio.ui.toolpaths_studio_panel import ToolpathsStudioPanel

CANVAS_BG_PRESETS: dict[str, tuple[str, str]] = {
    "light": ("Light", "#f1f5f9"),
    "dark": ("Dark", "#0f172a"),
    "neutral_gray": ("Neutral Gray", "#475569"),
}


class WorkspaceRedesignController:
    """Applies and manages the streamlined, synchronized studio workspace on a MainWindow instance."""

    def __init__(self, win: Any) -> None:
        self.win = win
        win._workspace_redesign = self
        self._active_face: str = "front"
        self._active_view_mode: str = "2d"  # "2d" | "3d" | "static_preview"
        self._initialized = False

    @property
    def active_face(self) -> str:
        return self._active_face

    @property
    def active_view_mode(self) -> str:
        return self._active_view_mode

    def install(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        w = self.win

        # 1. Hide the bloated multi-row legacy header_frame (its actions stay 1-click accessible in `Tools ▾`)
        #    and hide the duplicate legacy 2D context bar (`compact_context_bar`) by default.
        if hasattr(w, "btn_trace") and w.btn_trace.parentWidget() is not None:
            w.btn_trace.parentWidget().setVisible(False)
        ctx_bar = w.findChild(QFrame, "compact_context_bar")
        if ctx_bar is not None:
            ctx_bar.setVisible(False)

        # 2. Build the collapsible & freely resizable Left Dock hosting [Design | Layers | Levels]
        self.left_dock = QDockWidget("Design && Layers", w)
        self.left_dock.setObjectName("left_layers_levels_dock")
        self.left_dock.setMinimumWidth(180)
        self.left_dock.setMaximumWidth(560)
        self.left_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.left_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )

        left_container = QWidget(self.left_dock)
        lc_lay = QVBoxLayout(left_container)
        lc_lay.setContentsMargins(4, 4, 4, 4)
        lc_lay.setSpacing(4)

        ltab_row = QHBoxLayout()
        ltab_row.setSpacing(3)
        ltab_css = (
            "QPushButton { padding: 4px 6px; border-radius: 4px; font-weight: 600; font-size: 11px; "
            "background: #e2e8f0; color: #1e293b; border: 1px solid #cbd5e1; }"
            "QPushButton:checked { background: #1459d9; color: #ffffff; border: 1px solid #1459d9; }"
        )
        self.btn_left_design = QPushButton("Design")
        self.btn_left_layers = QPushButton("Layers")
        self.btn_left_levels = QPushButton("Levels")
        for b in (self.btn_left_design, self.btn_left_layers, self.btn_left_levels):
            b.setCheckable(True)
            b.setStyleSheet(ltab_css)
            ltab_row.addWidget(b, 1)
        self.btn_left_design.setChecked(True)
        lc_lay.addLayout(ltab_row)

        self.left_stack = QStackedWidget()
        self.layers_levels_panel = LayersLevelsPanel(
            get_doc_cb=lambda: w._current_doc,
            get_setup_cb=self._get_setup,
            save_setup_cb=self._save_setup,
            get_selected_path_idx_cb=lambda: w.vector_view.selected_index if hasattr(w, "vector_view") else -1,
            get_active_face_cb=lambda: self._active_face,
            parent=left_container,
        )
        self.design_studio_panel = DesignStudioPanel(
            get_doc_cb=lambda: w._current_doc,
            get_active_layer_id_cb=self.layers_levels_panel._active_layer_id,
            is_layer_locked_cb=self.layers_levels_panel.is_layer_locked,
            parent=left_container,
        )
        self.left_stack.addWidget(self.design_studio_panel)   # 0: Design Icon Palette
        self.left_stack.addWidget(self.layers_levels_panel)   # 1: 2D Layers / 3D Levels
        lc_lay.addWidget(self.left_stack, 1)

        self.btn_left_design.clicked.connect(lambda: self.select_left_tab("design"))
        self.btn_left_layers.clicked.connect(lambda: self.select_left_tab("layers"))
        self.btn_left_levels.clicked.connect(lambda: self.select_left_tab("levels"))

        self.design_studio_panel.vector_created.connect(self._on_design_vector_created)
        self.design_studio_panel.action_triggered.connect(self._on_design_action)
        if hasattr(w, "vector_view"):
            w.vector_view.selection_changed.connect(self.design_studio_panel.update_selection_info)

        self.left_dock.setWidget(left_container)
        w.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.left_dock)
        self.left_dock.setVisible(True)

        # Register visual Toolpaths Studio Panel in the Right Inspector stack
        def _get_sess_for_tp():
            if w._current_doc is not None:
                w._sync_session_from_doc()
            return w._session

        self.toolpaths_studio_panel = ToolpathsStudioPanel(_get_sess_for_tp, parent=w)
        self.toolpaths_studio_panel.open_setup_requested.connect(lambda: w._on_desktop_select_stage("setup"))
        self.toolpaths_studio_panel.preview_image_ready.connect(self.show_static_preview)
        self.toolpaths_studio_panel.toolpath_sim_ready.connect(self.show_interactive_toolpath_preview)

        # Register Aspire-style Preview Toolpaths Panel (opened by Simulate stage!)
        self.toolpath_preview_panel = ToolpathPreviewPanel(_get_sess_for_tp, parent=w)
        self.toolpath_preview_panel.preview_frame_ready.connect(self.show_live_preview_frame)
        self.toolpath_preview_panel.back_to_toolpaths_requested.connect(lambda: w._on_desktop_select_stage("toolpaths"))
        self.toolpath_preview_panel.create_3d_component_requested.connect(self._on_create_3d_component_from_preview)
        if hasattr(w, "relief_clay_view") and hasattr(w.relief_clay_view, "toolpath_sim_double_clicked"):
            w.relief_clay_view.toolpath_sim_double_clicked.connect(self.toolpath_preview_panel.remove_waste_at_uv)
        if hasattr(w, "relief_clay_view") and hasattr(w.relief_clay_view, "toolpath_sim_hovered"):
            w.relief_clay_view.toolpath_sim_hovered.connect(self.toolpath_preview_panel.probe_at_uv)

        # Register Interactive Sculpt Canvas + Non-Destructive Relief Regions Editor Panel!
        def _get_trial_depth_mm() -> float:
            sp_d = getattr(w, "spin_pd_depth", None)
            return float(sp_d.value()) if sp_d is not None else 4.0

        self.relief_sculpt_canvas = ReliefRegionSculptCanvas(w)
        if hasattr(w, "canvas_stack") and w.canvas_stack is not None:
            w.canvas_stack.addWidget(self.relief_sculpt_canvas)
        w.relief_sculpt_canvas = self.relief_sculpt_canvas

        self.relief_regions_panel = ReliefRegionsPanel(
            _get_sess_for_tp,
            push_undo_cb=w._push_desktop_relief_undo,
            get_trial_depth_cb=_get_trial_depth_mm,
            sculpt_canvas=self.relief_sculpt_canvas,
            parent=w,
        )
        self.relief_regions_panel.preview_sheet_ready.connect(self._show_relief_regions_sheet)
        self.relief_regions_panel.show_sculpt_canvas_requested.connect(self._show_relief_sculpt_canvas)
        self._install_cad_shortcuts()
        self._install_autobackup_timer()
        if hasattr(w, "vector_view"):
            if hasattr(w.vector_view, "paths_drag_moved"):
                w.vector_view.paths_drag_moved.connect(self._on_canvas_drag_moved)
            if hasattr(w.vector_view, "paths_drag_duplicated"):
                w.vector_view.paths_drag_duplicated.connect(self._on_canvas_drag_duplicated)
            if hasattr(w.vector_view, "paths_scaled"):
                w.vector_view.paths_scaled.connect(self._on_canvas_scaled)
            if hasattr(w.vector_view, "paths_rotated"):
                w.vector_view.paths_rotated.connect(self._on_canvas_rotated)
            if hasattr(w.vector_view, "selection_changed"):
                w.vector_view.selection_changed.connect(self._on_canvas_selection_changed)
            if hasattr(w.vector_view, "node_edit_requested"):
                w.vector_view.node_edit_requested.connect(self._on_canvas_node_edit_requested)
            if hasattr(w.vector_view, "interactive_polyline_finished"):
                w.vector_view.interactive_polyline_finished.connect(self._on_interactive_polyline_finished)
            if hasattr(w.vector_view, "interactive_arc3_finished"):
                w.vector_view.interactive_arc3_finished.connect(self._on_interactive_arc3_finished)
            if hasattr(w.vector_view, "scissors_trim_clicked"):
                w.vector_view.scissors_trim_clicked.connect(self._on_scissors_trim_clicked)
            if hasattr(w.vector_view, "calibrate_2pt_picked"):
                w.vector_view.calibrate_2pt_picked.connect(self._on_calibrate_2pt_picked)
            if hasattr(w.vector_view, "interactive_tabs_changed"):
                w.vector_view.interactive_tabs_changed.connect(self._on_interactive_tabs_changed)
        def _on_source_pipeline_updated() -> None:
            if hasattr(w, "_update_window_title"):
                w._update_window_title()
            if hasattr(self, "toolpaths_studio_panel") and hasattr(self.toolpaths_studio_panel, "_refresh_ops_list"):
                self.toolpaths_studio_panel._refresh_ops_list()
            if hasattr(self, "toolpath_preview_panel"):
                self.toolpath_preview_panel.refresh(emit_blank_if_empty=False)

        self.relief_regions_panel.regions_changed.connect(_on_source_pipeline_updated)
        if hasattr(self, "toolpaths_studio_panel"):
            self.toolpaths_studio_panel.toolpaths_changed.connect(
                lambda: self.toolpath_preview_panel.refresh(emit_blank_if_empty=False)
                if hasattr(self, "toolpath_preview_panel")
                else None
            )
        if hasattr(w, "combo_sidebar_section"):
            w.combo_sidebar_section.currentTextChanged.connect(self._on_inspector_section_changed)

        self.assembly_canvas = ComponentAssemblyCanvas(w)
        if hasattr(w, "canvas_stack") and w.canvas_stack is not None:
            w.canvas_stack.addWidget(self.assembly_canvas)
        w.assembly_canvas = self.assembly_canvas

        self.component_assembly_panel = ComponentAssemblyPanel(
            _get_sess_for_tp,
            push_undo_cb=w._push_desktop_relief_undo,
            assembly_canvas=self.assembly_canvas,
            parent=w,
        )
        self.component_assembly_panel.show_assembly_canvas_requested.connect(self._show_assembly_canvas)
        self.component_assembly_panel.assembly_changed.connect(_on_source_pipeline_updated)
        self.component_assembly_panel.assembly_changed.connect(
            lambda: self.relief_regions_panel._refresh_surface_source_options()
            if hasattr(self, "relief_regions_panel") and hasattr(self.relief_regions_panel, "_refresh_surface_source_options")
            else None
        )
        self.component_assembly_panel.vector_boundary_created.connect(self._on_3d_vector_boundary_created)

        from cnc_vector_studio.ui.vector_properties_panel import VectorPropertiesPanel

        self.vector_properties_panel = VectorPropertiesPanel(
            get_doc_cb=lambda: w._current_doc,
            get_selected_indices_cb=self._selected_cad_path_indices,
            parent=w,
        )
        self.vector_properties_panel.transform_apply_requested.connect(self._on_inspector_transform_apply)
        self.vector_properties_panel.color_apply_requested.connect(
            lambda sh, fh: self.run_cad_set_color(stroke_hex=sh, fill_hex=fh)
        )
        self.vector_properties_panel.text_update_requested.connect(self._on_inspector_text_update)
        self.vector_properties_panel.convert_text_to_vectors_requested.connect(self._on_inspector_convert_text_to_vectors)
        self.vector_properties_panel.action_requested.connect(self._on_inspector_vector_action)

        if hasattr(w, "sidebar_tabs") and hasattr(w, "combo_sidebar_section"):
            if w.combo_sidebar_section.findText("Vector & Node") < 0:
                w.sidebar_tabs.addTab(self.vector_properties_panel, "Vector & Node")
                w.combo_sidebar_section.addItem("Vector & Node")
            if w.combo_sidebar_section.findText("Toolpaths Studio") < 0:
                w.sidebar_tabs.addTab(self.toolpaths_studio_panel, "Toolpaths Studio")
                w.combo_sidebar_section.addItem("Toolpaths Studio")
            if w.combo_sidebar_section.findText("Preview Toolpaths") < 0:
                w.sidebar_tabs.addTab(self.toolpath_preview_panel, "Preview Toolpaths")
                w.combo_sidebar_section.addItem("Preview Toolpaths")
            if w.combo_sidebar_section.findText("Relief Regions") < 0:
                w.sidebar_tabs.addTab(self.relief_regions_panel, "Relief Regions")
                w.combo_sidebar_section.addItem("Relief Regions")
            if w.combo_sidebar_section.findText("3D Assembly") < 0:
                w.sidebar_tabs.addTab(self.component_assembly_panel, "3D Assembly")
                w.combo_sidebar_section.addItem("3D Assembly")
        w.design_studio_panel = self.design_studio_panel
        w.toolpaths_studio_panel = self.toolpaths_studio_panel
        w.toolpath_preview_panel = self.toolpath_preview_panel
        w.relief_regions_panel = self.relief_regions_panel
        w.component_assembly_panel = self.component_assembly_panel
        w.vector_properties_panel = self.vector_properties_panel

        # Clicking Simulate stage in top bar opens Preview Toolpaths directly!
        sim_btn = getattr(w, "_stage_buttons", {}).get("simulate")
        if sim_btn is not None:
            sim_btn.clicked.connect(self.open_preview_toolpaths_workspace)

        self.layers_levels_panel.layers_changed.connect(self._on_layers_changed)
        self.layers_levels_panel.levels_changed.connect(self._on_levels_changed)
        self.layers_levels_panel.select_path_requested.connect(self._on_select_path_requested)
        self.layers_levels_panel.show_in_2d_requested.connect(lambda: self.switch_view("2d"))
        self.layers_levels_panel.open_round_shape_requested.connect(self._on_open_round_shape_for_level)

        # Balanced default dock widths + unrestricted user resizing on BOTH docks (including Trace tab!)
        from PySide6.QtWidgets import QScrollArea, QSizePolicy

        w.resizeDocks([self.left_dock], [220], Qt.Orientation.Horizontal)
        insp_dock = getattr(w, "_inspector_dock", None) or getattr(w, "inspector_dock", None)
        if insp_dock is not None:
            insp_dock.setMinimumWidth(260)
            insp_dock.setMaximumWidth(16777215)
            if hasattr(w, "sidebar_container") and w.sidebar_container is not None:
                w.sidebar_container.setMinimumWidth(240)
                w.sidebar_container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            if hasattr(w, "sidebar_tabs") and w.sidebar_tabs is not None:
                w.sidebar_tabs.setMinimumWidth(240)
                for sa in w.sidebar_tabs.findChildren(QScrollArea):
                    sa.setMinimumWidth(0)
                    if sa.widget() is not None:
                        sa.widget().setMinimumWidth(0)
            w.resizeDocks([insp_dock], [332], Qt.Orientation.Horizontal)
        if hasattr(w, "two_sided_setup_panel") and hasattr(w.two_sided_setup_panel, "open_toolpaths_requested"):
            w.two_sided_setup_panel.open_toolpaths_requested.connect(lambda: w._on_desktop_select_stage("toolpaths"))
        if hasattr(w, "two_sided_setup_panel") and hasattr(w.two_sided_setup_panel, "setup_changed"):
            w.two_sided_setup_panel.setup_changed.connect(self._on_setup_configuration_changed)

        # 3. Reparent `workflow_stage_bar` into a FULL-WIDTH Top QToolBar (spans 100% of 1280px/1440px above BOTH docks!)
        stage_bar = w.findChild(QFrame, "workflow_stage_bar")
        self._stage_bar = stage_bar
        self._nav_action_buttons: list[QPushButton] = []
        if stage_bar is not None:
            if hasattr(w, "lbl_stage_context"):
                w.lbl_stage_context.setVisible(False)
            if hasattr(w, "btn_stage_next"):
                w.btn_stage_next.setVisible(False)
            # Concise, 100% unclipped stage labels at 1280x800!
            clean_labels = {
                "artwork": "Artwork",
                "relief": "Relief",
                "setup": "Setup",
                "toolpaths": "Toolpaths",
                "simulate": "Simulate",
                "export": "Export",
            }
            for k, lbl in clean_labels.items():
                btn = getattr(w, "_stage_buttons", {}).get(k)
                if btn is not None:
                    btn.setText(lbl)
                    btn.setMinimumWidth(0)

            stage_lay = stage_bar.layout()
            stage_row = stage_lay.itemAt(0).layout() if (stage_lay and stage_lay.count() > 0) else None
            if stage_row is not None:
                btn_undo_top = QPushButton("Undo")
                btn_undo_top.clicked.connect(w._on_undo)
                stage_row.addWidget(btn_undo_top)

                btn_redo_top = QPushButton("Redo")
                btn_redo_top.clicked.connect(w._on_redo)
                stage_row.addWidget(btn_redo_top)

                # Single Theme selector lives in `Tools` (Qt automatically draws the dropdown arrow)
                self.btn_tools_menu = QPushButton("Tools")
                t_menu = QMenu(self.btn_tools_menu)
                for text, slot in [
                    ("Project Info && Dimensions...", self.open_project_info_dialog),
                    ("Inspect DXF (Read-Only)...", self.open_dxf_inspector_dialog),
                    ("Clipart && Height Maps Browser...", self.open_clipart_browser),
                    ("Import as Relief Source / Raster Only...", w._on_import_relief_source_clicked),
                    ("Trace Photo to Lines", w._on_trace_clicked),
                    ("Create 3D Relief from Photo", w._on_create_relief_from_image_clicked),
                    ("Check Holes & Cutouts", getattr(w, "_on_review_trace_clicked", lambda: None)),
                    ("Show / Hide Source Photo", lambda: w.btn_toggle_raster.toggle() if hasattr(w, "btn_toggle_raster") else None),
                    ("Auto-Save Settings...", w._on_autosave_settings_clicked),
                    ("Fit Artwork to Wood Size", w._on_fit_to_canvas),
                    ("Open Tool Library...", lambda: self.toolpaths_studio_panel.open_tool_database()),
                    ("AI Assistant", w._on_toggle_ai_dock),
                ]:
                    act = QAction(text, t_menu)
                    act.triggered.connect(slot)
                    t_menu.addAction(act)
                t_menu.addSeparator()
                for t_idx, t_name in enumerate(("App Theme: Light", "App Theme: Dark", "App Theme: Blueprint")):
                    act_t = QAction(t_name, t_menu)
                    act_t.triggered.connect(lambda _=False, idx=t_idx: w.combo_theme.setCurrentIndex(idx))
                    t_menu.addAction(act_t)
                self.btn_tools_menu.setMenu(t_menu)
                stage_row.addWidget(self.btn_tools_menu)

                # Collapsible Left Panel toggle
                self.btn_toggle_left = QPushButton("Design")
                self.btn_toggle_left.setCheckable(True)
                self.btn_toggle_left.setChecked(True)
                self.btn_toggle_left.toggled.connect(self.left_dock.setVisible)
                self.left_dock.visibilityChanged.connect(self._sync_left_toggle_btn)
                stage_row.addWidget(self.btn_toggle_left)

                # Collapsible Right Inspector toggle
                self.btn_toggle_right = QPushButton("Inspector")
                self.btn_toggle_right.setCheckable(True)
                self.btn_toggle_right.setChecked(True)
                self.btn_toggle_right.clicked.connect(w._on_toggle_inspector_dock)
                stage_row.addWidget(self.btn_toggle_right)

                self._nav_action_buttons = [
                    btn_undo_top, btn_redo_top, self.btn_tools_menu,
                    self.btn_toggle_left, self.btn_toggle_right,
                ]

            # Mount stage_bar in a non-movable TopToolBar so it spans FULL window width above Left & Right docks!
            self.top_nav_toolbar = QToolBar("Navigation", w)
            self.top_nav_toolbar.setMovable(False)
            self.top_nav_toolbar.setFloatable(False)
            self.top_nav_toolbar.setStyleSheet("QToolBar { border: none; spacing: 0px; padding: 0px; }")
            stage_bar.setParent(self.top_nav_toolbar)
            self.top_nav_toolbar.addWidget(stage_bar)
            w.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.top_nav_toolbar)

        # Follow app theme changes on the top navigation bar!
        if hasattr(w, "combo_theme"):
            w.combo_theme.currentIndexChanged.connect(self.apply_theme)
        self.apply_theme()

        # 4. Rebuild `studio_canvas_bar` (zero clipping at 1280x800 with BOTH docks open!)
        #    and rebuild `relief_measure_toolbar` into 2 clean non-overlapping rows (collapsed by default!)
        self._rebuild_contextual_view_bar()
        self._rebuild_measure_toolbar()

        # Escape any single '&' in QGroupBox titles across all panels so Qt never renders '_' underscores
        from PySide6.QtWidgets import QGroupBox
        for gb in w.findChildren(QGroupBox):
            t = gb.title()
            if " & " in t and " && " not in t:
                gb.setTitle(t.replace(" & ", " && "))

        # Expose convenient references on MainWindow for tests & existing callers
        w.workspace_redesign = self
        w.layers_levels_panel = self.layers_levels_panel
        w.left_layers_levels_dock = self.left_dock

    def _sync_left_toggle_btn(self, visible: bool) -> None:
        if hasattr(self, "btn_toggle_left"):
            self.btn_toggle_left.blockSignals(True)
            self.btn_toggle_left.setChecked(bool(visible))
            self.btn_toggle_left.blockSignals(False)

    def _sync_photo_toggle_btn(self, visible: bool) -> None:
        if hasattr(self, "btn_2d_photo"):
            self.btn_2d_photo.blockSignals(True)
            self.btn_2d_photo.setChecked(bool(visible))
            self.btn_2d_photo.blockSignals(False)

    def _rebuild_contextual_view_bar(self) -> None:
        w = self.win
        bar = getattr(w, "studio_canvas_bar", None)
        if bar is None:
            return

        # Remove old crowded widgets from studio_canvas_bar cleanly
        old_lay = bar.layout()
        if old_lay is not None:
            while old_lay.count():
                item = old_lay.takeAt(0)
                if item.widget() is not None:
                    item.widget().setParent(None)

        bar.setStyleSheet(
            "QFrame { background: #0f172a; border-bottom: 1px solid #334155; }"
            "QLabel { color: #cbd5e1; font-size: 11px; font-weight: 600; }"
        )
        lay = old_lay if old_lay is not None else QHBoxLayout(bar)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        pill_css = (
            "QPushButton { background: #1e293b; color: #f8fafc; border: 1px solid #475569; "
            "border-radius: 4px; padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #334155; color: #ffffff; }"
            "QPushButton:checked { background: #0284c7; color: #ffffff; border: 1px solid #38bdf8; }"
        )

        def _pill(text: str, checkable: bool = True, checked: bool = False) -> QPushButton:
            b = QPushButton(text)
            b.setCheckable(checkable)
            b.setChecked(checked)
            b.setStyleSheet(pill_css)
            return b

        # Always visible: [2D View | 3D View | Split | Split V]
        w.btn_studio_2d = _pill("2D View", True, True)
        w.btn_studio_3d = _pill("3D View", True, False)
        self.btn_studio_split = _pill("Split", True, False)
        self.btn_studio_split.setToolTip("Side-by-Side Split View: show 2D View on the left and 3D Clay Relief on the right simultaneously.")
        self.btn_studio_split_v = _pill("Split V", True, False)
        self.btn_studio_split_v.setToolTip("Over/Under Split View: show 2D View on top and 3D Clay Relief on the bottom simultaneously.")
        w.btn_studio_2d.clicked.connect(lambda: self.switch_view("2d"))
        w.btn_studio_3d.clicked.connect(lambda: self.switch_view("3d"))
        self.btn_studio_split.clicked.connect(lambda: self.switch_view("split"))
        self.btn_studio_split_v.clicked.connect(lambda: self.switch_view("split_v"))
        lay.addWidget(w.btn_studio_2d)
        lay.addWidget(w.btn_studio_3d)
        lay.addWidget(self.btn_studio_split)
        lay.addWidget(self.btn_studio_split_v)
        self._split_2d_3d: QSplitter | None = None

        # ---- STRICT 2D-ONLY GROUP (Ultra-compact — ZERO clipping even with BOTH docks open at 1280x800!) ----
        self.grp_2d = QWidget(bar)
        l2 = QHBoxLayout(self.grp_2d)
        l2.setContentsMargins(4, 0, 0, 0)
        l2.setSpacing(5)

        # Hidden backing controls preserve 100% API compatibility with existing persistence & tests
        w.chk_studio_rulers = _pill("Rulers", True, True)
        w.chk_studio_grid = _pill("Grid", True, True)
        w.chk_studio_snap = _pill("Snap", True, False)
        w.chk_studio_stock_box = _pill("Stock", True, True)
        w.spin_studio_grid_mm = QDoubleSpinBox()
        w.spin_studio_grid_mm.setRange(1.0, 200.0)
        w.spin_studio_grid_mm.setDecimals(1)
        w.spin_studio_grid_mm.setValue(10.0)

        self.btn_2d_grid_menu = _pill("Grid", False)
        g_menu = QMenu(self.btn_2d_grid_menu)
        for lbl, backing in [
            ("Show Rulers", w.chk_studio_rulers),
            ("Show Grid", w.chk_studio_grid),
            ("Snap to Grid", w.chk_studio_snap),
            ("Show Wood Border", w.chk_studio_stock_box),
        ]:
            act = QAction(lbl, g_menu)
            act.setCheckable(True)
            act.setChecked(backing.isChecked())
            act.toggled.connect(backing.setChecked)
            backing.toggled.connect(act.setChecked)
            g_menu.addAction(act)
        g_menu.addSeparator()
        for sp_mm in (5.0, 10.0, 12.5, 25.0):
            act_sp = QAction(f"Grid Size: {sp_mm:g} mm", g_menu)
            act_sp.triggered.connect(lambda _=False, v=sp_mm: w.spin_studio_grid_mm.setValue(v))
            g_menu.addAction(act_sp)
        g_menu.addSeparator()
        act_add_cg = g_menu.addAction("Add Center V/H Guides")
        act_add_cg.triggered.connect(w.vector_view.add_center_guides)
        act_show_g = g_menu.addAction("Show Guidelines")
        act_show_g.setCheckable(True)
        act_show_g.setChecked(True)
        act_show_g.toggled.connect(w.vector_view.set_guides_visible)
        act_clr_g = g_menu.addAction("Clear Guidelines")
        act_clr_g.triggered.connect(w.vector_view.clear_guides)
        g_menu.addSeparator()
        act_smart_snap = g_menu.addAction("Smart Snap (Centerlines & Guides)")
        act_smart_snap.setCheckable(True)
        act_smart_snap.setChecked(True)

        def _toggle_smart_snap(on: bool) -> None:
            if hasattr(self, "relief_sculpt_canvas"):
                self.relief_sculpt_canvas.snap_enabled = bool(on)
            if hasattr(self, "assembly_canvas"):
                self.assembly_canvas.snap_enabled = bool(on)

        act_smart_snap.toggled.connect(_toggle_smart_snap)
        self.btn_2d_grid_menu.setMenu(g_menu)

        def _zoom_active_out() -> None:
            if hasattr(self, "assembly_canvas") and self.assembly_canvas.isVisible():
                self.assembly_canvas.zoom_out()
            elif hasattr(self, "relief_sculpt_canvas") and self.relief_sculpt_canvas.isVisible():
                self.relief_sculpt_canvas.zoom_out()
            elif w.relief_clay_view.isVisible():
                w.relief_clay_view.zoom_out()
            else:
                w.vector_view.zoom_out()

        def _zoom_active_in() -> None:
            if hasattr(self, "assembly_canvas") and self.assembly_canvas.isVisible():
                self.assembly_canvas.zoom_in()
            elif hasattr(self, "relief_sculpt_canvas") and self.relief_sculpt_canvas.isVisible():
                self.relief_sculpt_canvas.zoom_in()
            elif w.relief_clay_view.isVisible():
                w.relief_clay_view.zoom_in()
            else:
                w.vector_view.zoom_in()

        def _fit_active() -> None:
            if hasattr(self, "assembly_canvas") and self.assembly_canvas.isVisible():
                self.assembly_canvas.fit_content()
            elif hasattr(self, "relief_sculpt_canvas") and self.relief_sculpt_canvas.isVisible():
                self.relief_sculpt_canvas.fit_content()
            elif w.relief_clay_view.isVisible():
                w.relief_clay_view.fit_content()
            else:
                w.vector_view.fit_content()

        def _zoom_sel_active() -> None:
            if hasattr(self, "assembly_canvas") and self.assembly_canvas.isVisible():
                self.assembly_canvas.zoom_to_selection()
            elif hasattr(self, "relief_sculpt_canvas") and self.relief_sculpt_canvas.isVisible():
                self.relief_sculpt_canvas.zoom_to_selection()
            else:
                w.vector_view.zoom_to_selection()

        self.btn_2d_zout = _pill("−", False)
        self.btn_2d_zout.setToolTip("Zoom Out")
        self.btn_2d_zout.clicked.connect(_zoom_active_out)
        self.btn_2d_zin = _pill("+", False)
        self.btn_2d_zin.setToolTip("Zoom In")
        self.btn_2d_zin.clicked.connect(_zoom_active_in)
        self.btn_2d_fit = _pill("Fit", False)
        self.btn_2d_fit.setToolTip("Fit View (show entire canvas)")
        self.btn_2d_fit.clicked.connect(_fit_active)
        self.btn_2d_zsel = _pill("Sel", False)
        self.btn_2d_zsel.setToolTip("Zoom to Selection (jumps onto selected vector, region mask, or 3D component)")
        self.btn_2d_zsel.clicked.connect(_zoom_sel_active)
        self.btn_2d_zbox = _pill("Box", True, False)
        self.btn_2d_zbox.setToolTip("Zoom to Box: drag a rectangle in 2D View to zoom directly into that area")
        self.btn_2d_zbox.toggled.connect(w.vector_view.set_zoom_box_mode)

        # Direct 1-click Source Photo (Original / Prepared raster pane) toggle!
        is_raster_open = bool(hasattr(w, "left_tabs") and w.left_tabs.isVisible())
        self.btn_2d_photo = _pill("Photo", True, is_raster_open)
        self.btn_2d_photo.setToolTip("Show or hide the Original & Prepared Source Photo panel on the left")
        if hasattr(w, "btn_toggle_raster"):
            self.btn_2d_photo.toggled.connect(w.btn_toggle_raster.setChecked)
            w.btn_toggle_raster.toggled.connect(self._sync_photo_toggle_btn)
        else:
            self.btn_2d_photo.toggled.connect(lambda c: w.left_tabs.setVisible(c) if hasattr(w, "left_tabs") else None)

        l2.addWidget(self.btn_2d_grid_menu)
        l2.addWidget(self.btn_2d_zout)
        l2.addWidget(self.btn_2d_zin)
        l2.addWidget(self.btn_2d_fit)
        l2.addWidget(self.btn_2d_zsel)
        l2.addWidget(self.btn_2d_zbox)
        l2.addWidget(self.btn_2d_photo)
        lay.addWidget(self.grp_2d)

        # ---- STRICT 3D-ONLY GROUP (Compact — ZERO clipping at 1280x800!) ----
        self.grp_3d = QWidget(bar)
        l3 = QHBoxLayout(self.grp_3d)
        l3.setContentsMargins(4, 0, 0, 0)
        l3.setSpacing(4)
        self.btn_3d_front = _pill("Front", True, True)
        self.btn_3d_back = _pill("Back", True, False)
        self.btn_3d_front.clicked.connect(lambda: self.set_active_face("front"))
        self.btn_3d_back.clicked.connect(lambda: self.set_active_face("back"))
        self.btn_3d_fit = _pill("Fit View", False)
        self.btn_3d_fit.clicked.connect(lambda: w._on_desktop_relief_orientation_preset("fit"))
        w.btn_studio_measure = _pill("Measure", True, False)
        w.btn_studio_measure.toggled.connect(self._on_measure_toggled)
        self.lbl_3d_sync_badge = QLabel("FRONT")
        self.lbl_3d_sync_badge.setVisible(False)
        for item in (
            self.btn_3d_front,
            self.btn_3d_back,
            self.btn_3d_fit,
            w.btn_studio_measure,
        ):
            l3.addWidget(item)
        self.grp_3d.setVisible(False)
        lay.addWidget(self.grp_3d)

        # ---- INTERACTIVE TOOLPATH PREVIEW GROUP (Front/Back, Paths, Zoom -/+/Fit!) ----
        self.grp_sim = QWidget(bar)
        ls = QHBoxLayout(self.grp_sim)
        ls.setContentsMargins(4, 0, 0, 0)
        ls.setSpacing(4)
        self.btn_sim_front = _pill("Front", True, True)
        self.btn_sim_back = _pill("Back", True, False)
        self.btn_sim_lines = _pill("Paths", True, True)
        self.btn_sim_zout = _pill("−", False)
        self.btn_sim_zin = _pill("+", False)
        self.btn_sim_fit = _pill("Fit View", False)
        self.btn_sim_front.clicked.connect(lambda: self._update_toolpath_preview_face("front"))
        self.btn_sim_back.clicked.connect(lambda: self._update_toolpath_preview_face("back"))
        self.btn_sim_lines.toggled.connect(lambda _c: self._rerender_active_toolpath_preview())
        self.btn_sim_zout.clicked.connect(lambda: w.relief_clay_view.zoom_out())
        self.btn_sim_zin.clicked.connect(lambda: w.relief_clay_view.zoom_in())
        self.btn_sim_fit.clicked.connect(lambda: w.relief_clay_view.fit_content())
        for item in (
            self.btn_sim_front,
            self.btn_sim_back,
            self.btn_sim_lines,
            self.btn_sim_zout,
            self.btn_sim_zin,
            self.btn_sim_fit,
        ):
            ls.addWidget(item)
        self.grp_sim.setVisible(False)
        lay.addWidget(self.grp_sim)
        self._active_sim_payload: dict[str, Any] | None = None
        self._active_sim_face: str = "front"

        lay.addStretch(1)

        # Independent Canvas Background selector (plain English, no double arrow)
        self.btn_canvas_bg = _pill("Background", False)
        bg_menu = QMenu(self.btn_canvas_bg)
        for mode_key, (label, _hex) in CANVAS_BG_PRESETS.items():
            act = QAction(label, bg_menu)
            act.triggered.connect(lambda _=False, mk=mode_key: self.set_canvas_background_mode(mk))
            bg_menu.addAction(act)
        bg_menu.addSeparator()
        act_custom = QAction("Custom Color...", bg_menu)
        act_custom.triggered.connect(self._on_pick_custom_bg)
        bg_menu.addAction(act_custom)
        self.btn_canvas_bg.setMenu(bg_menu)
        lay.addWidget(self.btn_canvas_bg)

        # Connect 2D grid/ruler persistence
        w.chk_studio_rulers.toggled.connect(w._on_studio_grid_option_changed)
        w.chk_studio_grid.toggled.connect(w._on_studio_grid_option_changed)
        w.chk_studio_snap.toggled.connect(w._on_studio_grid_option_changed)
        w.spin_studio_grid_mm.valueChanged.connect(w._on_studio_grid_option_changed)
        w.chk_studio_stock_box.toggled.connect(w._on_studio_grid_option_changed)

    # =========================================================================
    # STATE HELPERS & SYNCHRONIZATION
    # =========================================================================

    def _get_setup(self):
        w = self.win
        if w._current_doc is None:
            return None
        w._sync_session_from_doc()
        return w._session.get_two_sided_setup()

    def _save_setup(self, setup) -> None:
        w = self.win
        if w._current_doc is None:
            return
        w._session.save_two_sided_setup(setup)
        w._current_doc = w._session.doc

    def _restore_views_from_split(self) -> None:
        w = self.win
        if hasattr(self, "btn_studio_split"):
            self.btn_studio_split.blockSignals(True)
            self.btn_studio_split.setChecked(False)
            self.btn_studio_split.blockSignals(False)
        if getattr(self, "_split_2d_3d", None) is not None and hasattr(w, "canvas_stack") and w.canvas_stack is not None:
            for v in (w.vector_view, w.relief_clay_view):
                if v.parent() is self._split_2d_3d:
                    v.hide()
                    w.canvas_stack.addWidget(v)
            self._split_2d_3d.hide()

    def switch_view(self, mode: str) -> None:
        """Switch cleanly between 2D View, Interactive 3D View, and Side-by-Side Split 2D | 3D View."""
        from PySide6.QtWidgets import QSplitter

        w = self.win
        # If user is currently in 3D Assembly, toggling 2D View / 3D View switches between flat layout and interactive 3D Orbit without losing Assembly!
        cur_sec = w.combo_sidebar_section.currentText() if hasattr(w, "combo_sidebar_section") else ""
        if (self._active_view_mode == "assembly" or cur_sec == "3D Assembly") and mode in ("2d", "3d"):
            is_3d = (mode == "3d")
            self._show_assembly_canvas()
            for btn, chk in (
                (w.btn_studio_2d, not is_3d),
                (w.btn_studio_3d, is_3d),
                (self.btn_studio_split, False),
                (self.btn_studio_split_v, False),
            ):
                btn.blockSignals(True)
                btn.setChecked(chk)
                btn.blockSignals(False)
            if hasattr(self, "component_assembly_panel"):
                cap = self.component_assembly_panel
                if hasattr(cap, "btn_view_orbit"):
                    cap.btn_view_orbit.blockSignals(True)
                    cap.btn_view_orbit.setChecked(is_3d)
                    cap.btn_view_orbit.blockSignals(False)
                cap._toggle_orbit_3d(is_3d)
            return

        # If user is currently in Relief Regions, toggling 2D View / 3D View switches between
        # clean 2D Clay and interactive rotatable 3D Orbit Clay (without leaving blue nodes on top)!
        if cur_sec == "Relief Regions" and mode in ("2d", "3d") and hasattr(self, "relief_regions_panel"):
            is_3d = (mode == "3d")
            self._show_relief_sculpt_canvas()
            for btn, chk in (
                (w.btn_studio_2d, not is_3d),
                (w.btn_studio_3d, is_3d),
                (self.btn_studio_split, False),
                (self.btn_studio_split_v, False),
            ):
                btn.blockSignals(True)
                btn.setChecked(chk)
                btn.blockSignals(False)
            if is_3d:
                self.relief_regions_panel.deselect_all_and_clean_view(switch_to_clay=False)
                self.relief_regions_panel.set_canvas_view_mode("orbit_3d")
            else:
                self.relief_regions_panel.set_canvas_view_mode("clay")
            return

        if mode in ("split", "split_v"):
            self._active_view_mode = mode
            is_vert = (mode == "split_v")
            for btn, chk in (
                (w.btn_studio_2d, False),
                (w.btn_studio_3d, False),
                (self.btn_studio_split, not is_vert),
                (self.btn_studio_split_v, is_vert),
            ):
                btn.blockSignals(True)
                btn.setChecked(chk)
                btn.blockSignals(False)
            self.grp_2d.setVisible(True)
            self.grp_3d.setVisible(False)
            if hasattr(self, "grp_sim"):
                self.grp_sim.setVisible(False)
            if w._current_doc is not None and w._current_doc.paths:
                w._sync_session_from_doc()
                self.set_active_face(self._active_face, force_render=True)
            if self._split_2d_3d is None:
                self._split_2d_3d = QSplitter(Qt.Orientation.Vertical if is_vert else Qt.Orientation.Horizontal, w)
                self._split_2d_3d.setHandleWidth(4)
                w.canvas_stack.addWidget(self._split_2d_3d)
            else:
                self._split_2d_3d.setOrientation(Qt.Orientation.Vertical if is_vert else Qt.Orientation.Horizontal)
            w.vector_view.setMinimumWidth(140)
            w.relief_clay_view.setMinimumWidth(140)
            self._split_2d_3d.addWidget(w.vector_view)
            self._split_2d_3d.addWidget(w.relief_clay_view)
            self._split_2d_3d.setStretchFactor(0, 1)
            self._split_2d_3d.setStretchFactor(1, 1)
            w.vector_view.show()
            w.relief_clay_view.show()
            self._split_2d_3d.setSizes([500, 500])
            w.canvas_stack.setCurrentWidget(self._split_2d_3d)
            self._split_2d_3d.show()
            w.vector_view.fit_content()
            return

        self._restore_views_from_split()
        is_3d = (mode == "3d")
        self._active_view_mode = "3d" if is_3d else "2d"

        for btn, chk in (
            (w.btn_studio_2d, not is_3d),
            (w.btn_studio_3d, is_3d),
            (self.btn_studio_split, False),
            (self.btn_studio_split_v, False),
        ):
            btn.blockSignals(True)
            btn.setChecked(chk)
            btn.blockSignals(False)

        # Strict mutual exclusion: ONLY 2D controls in 2D View, ONLY 3D controls in 3D View
        self.grp_2d.setVisible(not is_3d)
        self.grp_3d.setVisible(is_3d)
        if hasattr(self, "grp_sim"):
            self.grp_sim.setVisible(False)

        # Show ONLY the relevant manager in the left panel (user can still switch with 1 click)
        self.layers_levels_panel.set_active_manager("levels" if is_3d else "layers")

        if is_3d:
            w.relief_clay_view.set_static_preview_banner("")
            if w._current_doc is not None and w._current_doc.paths:
                w._sync_session_from_doc()
                w._refresh_desktop_hole_selector()
                self.set_active_face(self._active_face, force_render=True)
            if hasattr(w, "relief_measure_toolbar"):
                w.relief_measure_toolbar.setVisible(bool(w.btn_studio_measure.isChecked()))
        else:
            if hasattr(w, "relief_measure_toolbar"):
                w.relief_measure_toolbar.hide()
            w._set_active_viewport("vector")
            w.vector_view.fit_content()
            self._sync_2d_layer_states()

        self.layers_levels_panel.refresh()
        self._update_status_and_badges()

    def show_static_preview(self, png_bytes: bytes, title: str) -> None:
        """Display a clearly badged static preview (Flip Simulation or Cross-Section) distinct from live 3D."""
        from PySide6.QtGui import QPixmap
        w = self.win
        self._active_view_mode = "static_preview"
        pm = QPixmap()
        pm.loadFromData(png_bytes, "PNG")
        w.relief_clay_view.set_layout_meta({"mode": "pro_depth_triptych"})
        w.relief_clay_view.set_static_preview_banner(
            f"STATIC PREVIEW: {title}  —  Click '3D View' for interactive Solid 3D"
        )
        w.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
        w._set_active_viewport("relief_clay")
        if hasattr(w, "relief_measure_toolbar"):
            w.relief_measure_toolbar.hide()
        self.grp_2d.setVisible(False)
        self.grp_3d.setVisible(False)
        if hasattr(self, "grp_sim"):
            self.grp_sim.setVisible(False)
        for btn in (w.btn_studio_2d, w.btn_studio_3d):
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)

    def show_interactive_toolpath_preview(self, payload: dict[str, Any]) -> None:
        """Open a persistent, zoomable, pannable Toolpath & Material-Removal Preview synchronized with the operation."""
        self._active_sim_payload = dict(payload)
        self._active_sim_face = str(payload.get("face", "front")).lower()
        self._active_view_mode = "toolpath_sim"
        w = self.win
        self.grp_2d.setVisible(False)
        self.grp_3d.setVisible(False)
        self.grp_sim.setVisible(True)
        if hasattr(w, "relief_measure_toolbar"):
            w.relief_measure_toolbar.hide()
        for btn in (w.btn_studio_2d, w.btn_studio_3d):
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)
        self.btn_sim_front.blockSignals(True)
        self.btn_sim_front.setChecked(self._active_sim_face == "front")
        self.btn_sim_front.blockSignals(False)
        self.btn_sim_back.blockSignals(True)
        self.btn_sim_back.setChecked(self._active_sim_face == "back")
        self.btn_sim_back.blockSignals(False)
        w.relief_clay_view.zoom_factor = 1.0
        w.relief_clay_view.pan_x = 0.0
        w.relief_clay_view.pan_y = 0.0
        self._rerender_active_toolpath_preview()

    def _on_inspector_section_changed(self, text: str) -> None:
        if text == "Relief Regions" and self.win._current_doc is not None:
            if hasattr(self.win, "_sync_session_from_doc"):
                self.win._sync_session_from_doc()
            self._show_relief_sculpt_canvas()
            self.relief_regions_panel._base_cache.clear()
            self.relief_regions_panel.load_from_doc()
            self.relief_regions_panel.refresh_live_canvas()
        elif text == "3D Assembly" and self.win._current_doc is not None:
            self._show_assembly_canvas()
            self.component_assembly_panel.refresh_live_canvas()

    def _show_assembly_canvas(self) -> None:
        w = self.win
        self._active_view_mode = "assembly"
        self._restore_views_from_split()
        if hasattr(w, "canvas_stack") and hasattr(self, "assembly_canvas"):
            w.canvas_stack.setCurrentWidget(self.assembly_canvas)
            self.assembly_canvas.show()
            if hasattr(w, "relief_measure_toolbar"):
                w.relief_measure_toolbar.hide()

    def _show_relief_sculpt_canvas(self) -> None:
        w = self.win
        self._active_view_mode = "sculpt"
        self._restore_views_from_split()
        if hasattr(w, "canvas_stack") and hasattr(self, "relief_sculpt_canvas"):
            w.canvas_stack.setCurrentWidget(self.relief_sculpt_canvas)
            self.relief_sculpt_canvas.show()
            if hasattr(w, "relief_measure_toolbar"):
                w.relief_measure_toolbar.hide()

    def _show_relief_regions_sheet(self, png_bytes: bytes, banner: str) -> None:
        from PySide6.QtGui import QPixmap

        w = self.win
        pm = QPixmap()
        pm.loadFromData(png_bytes, "PNG")
        w.relief_clay_view.set_layout_meta({"mode": "pro_depth_triptych"})
        w.relief_clay_view.set_static_preview_banner(banner)
        w.relief_clay_view.zoom_factor = 1.0
        w.relief_clay_view.pan_x = 0.0
        w.relief_clay_view.pan_y = 0.0
        w.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
        w._set_active_viewport("relief_clay")

    def open_preview_toolpaths_workspace(self) -> None:
        """Switch Inspector to Preview Toolpaths and display the interactive carved wood blank."""
        w = self.win
        if hasattr(w, "inspector_dock") and w.inspector_dock is not None:
            w.inspector_dock.setVisible(True)
        if hasattr(w, "combo_sidebar_section"):
            idx = w.combo_sidebar_section.findText("Preview Toolpaths")
            if idx >= 0:
                w.combo_sidebar_section.setCurrentIndex(idx)
        self._active_sim_payload = None  # Use live Preview Toolpaths engine
        self.toolpath_preview_panel.refresh(emit_blank_if_empty=True)

    def show_live_preview_frame(self, png_bytes: bytes, banner: str, face: str) -> None:
        """Display a live frame from ToolpathPreviewPanel while preserving user zoom/pan."""
        from PySide6.QtGui import QPixmap

        w = self.win
        entering = self._active_view_mode != "toolpath_sim"
        self._active_view_mode = "toolpath_sim"
        self._active_sim_face = "back" if face == "back" else "front"
        self.grp_2d.setVisible(False)
        self.grp_3d.setVisible(False)
        self.grp_sim.setVisible(True)
        if hasattr(w, "relief_measure_toolbar"):
            w.relief_measure_toolbar.hide()
        for btn in (w.btn_studio_2d, w.btn_studio_3d):
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)
        self.btn_sim_front.blockSignals(True)
        self.btn_sim_front.setChecked(self._active_sim_face == "front")
        self.btn_sim_front.blockSignals(False)
        self.btn_sim_back.blockSignals(True)
        self.btn_sim_back.setChecked(self._active_sim_face == "back")
        self.btn_sim_back.blockSignals(False)
        if entering:
            w.relief_clay_view.zoom_factor = 1.0
            w.relief_clay_view.pan_x = 0.0
            w.relief_clay_view.pan_y = 0.0
        pm = QPixmap()
        pm.loadFromData(png_bytes, "PNG")
        w.relief_clay_view.set_layout_meta({"mode": "toolpath_sim"})
        w.relief_clay_view.set_static_preview_banner(banner)
        w.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
        w._set_active_viewport("relief_clay")

    def _update_toolpath_preview_face(self, face: str) -> None:
        self._active_sim_face = "back" if face == "back" else "front"
        self.btn_sim_front.blockSignals(True)
        self.btn_sim_front.setChecked(self._active_sim_face == "front")
        self.btn_sim_front.blockSignals(False)
        self.btn_sim_back.blockSignals(True)
        self.btn_sim_back.setChecked(self._active_sim_face == "back")
        self.btn_sim_back.blockSignals(False)
        if self._active_sim_payload:
            self._rerender_active_toolpath_preview()
        elif hasattr(self, "toolpath_preview_panel"):
            self.toolpath_preview_panel.set_face(self._active_sim_face)

    def _rerender_active_toolpath_preview(self) -> None:
        if not self._active_sim_payload:
            if hasattr(self, "toolpath_preview_panel"):
                self.toolpath_preview_panel.set_show_paths(bool(self.btn_sim_lines.isChecked()))
            return
        from PySide6.QtGui import QPixmap
        from cnc_vector_studio.cam.volumetric_sim import render_interactive_toolpath_face_png

        w = self.win
        p = self._active_sim_payload
        show_lines = bool(self.btn_sim_lines.isChecked())
        png_bytes = render_interactive_toolpath_face_png(
            p["sim"],
            p.get("gcode_path"),
            face=self._active_sim_face,
            op_name=str(p.get("op_name", "")),
            show_toolpath_lines=show_lines,
        )
        pm = QPixmap()
        pm.loadFromData(png_bytes, "PNG")
        # Set layout_meta BEFORE set_pixmap so _recolor_pixmap_bg & resizeEvent preserve toolpath_sim mode!
        w.relief_clay_view.set_layout_meta({"mode": "toolpath_sim"})
        st_lbl = str(p.get("status", "calculated")).upper()
        w.relief_clay_view.set_static_preview_banner(
            f"TOOLPATH PREVIEW ({self._active_sim_face.upper()}): {p.get('op_name', '')} · "
            f"{st_lbl} · {float(p.get('est_time_min', 0.0)):.1f}m · Max Gouge {float(p.get('max_gouge_mm', 0.0)):.2f}mm"
        )
        w.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
        w._set_active_viewport("relief_clay")
        if hasattr(w, "relief_measure_toolbar"):
            w.relief_measure_toolbar.hide()

    def set_active_face(self, face: str, *, force_render: bool = False) -> None:
        """Atomically switch Front <-> Back across 3D model, HUD badge, remembered 3D Level, and Inspector."""
        w = self.win
        new_face = "back" if str(face).lower() == "back" else "front"
        changed = (new_face != self._active_face)
        self._active_face = new_face

        self.btn_3d_front.blockSignals(True)
        self.btn_3d_front.setChecked(new_face == "front")
        self.btn_3d_front.blockSignals(False)
        self.btn_3d_back.blockSignals(True)
        self.btn_3d_back.setChecked(new_face == "back")
        self.btn_3d_back.blockSignals(False)

        if hasattr(w, "combo_rel_active_face"):
            idx = w.combo_rel_active_face.findData(new_face)
            if idx >= 0:
                w.combo_rel_active_face.blockSignals(True)
                w.combo_rel_active_face.setCurrentIndex(idx)
                w.combo_rel_active_face.blockSignals(False)

        if self._active_view_mode == "3d" or force_render:
            if w._current_doc is not None and w._current_doc.paths:
                w.relief_clay_view.set_static_preview_banner("")
                w.relief_clay_view.set_active_face(new_face)
                w._set_desktop_relief_clay_view(new_face)
                if hasattr(w, "relief_measure_toolbar"):
                    w.relief_measure_toolbar.setVisible(bool(w.btn_studio_measure.isChecked()))
        else:
            w.relief_clay_view.set_active_face(new_face)

        self.layers_levels_panel.refresh()
        self._update_status_and_badges()

    def apply_theme(self, *_args: Any) -> None:
        """Keep the Top Navigation Bar cleanly synchronized with the chosen Light / Dark / Blueprint app theme."""
        w = self.win
        theme_txt = w.combo_theme.currentText().lower() if hasattr(w, "combo_theme") else "light"
        is_dark = ("dark" in theme_txt)
        if self._stage_bar is not None:
            if is_dark:
                self._stage_bar.setStyleSheet(
                    "QFrame#workflow_stage_bar { background-color: #0f172a; border-bottom: 1px solid #334155; }"
                )
                nav_css = (
                    "QPushButton { background: #1e293b; color: #f1f5f9; border: 1px solid #475569; "
                    "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
                    "QPushButton:hover { background: #334155; }"
                    "QPushButton:checked { background: #0284c7; color: #ffffff; border: 1px solid #38bdf8; }"
                )
            else:
                self._stage_bar.setStyleSheet(
                    "QFrame#workflow_stage_bar { background-color: #f8fafc; border-bottom: 1px solid #cbd5e1; }"
                )
                nav_css = (
                    "QPushButton { background: #ffffff; color: #1e293b; border: 1px solid #cbd5e1; "
                    "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
                    "QPushButton:hover { background: #e2e8f0; }"
                    "QPushButton:checked { background: #dbeafe; color: #1d4ed8; border: 1px solid #93c5fd; }"
                )
            for b in self._nav_action_buttons:
                b.setStyleSheet(nav_css)
            # Re-style stage buttons cleanly
            active_st = getattr(w, "_desktop_active_stage", "artwork")
            for k, btn in getattr(w, "_stage_buttons", {}).items():
                if k == active_st:
                    btn.setStyleSheet(
                        "QPushButton { background: #1459d9; color: #ffffff; border: 1px solid #1459d9; "
                        "border-radius: 4px; padding: 4px 10px; font-size: 11px; font-weight: 700; }"
                    )
                else:
                    btn.setStyleSheet(nav_css)

    def _rebuild_measure_toolbar(self) -> None:
        """Rebuild Measure toolbar into 2 clean non-overlapping rows so Hole dropdown is NEVER covered by -/+ buttons."""
        w = self.win
        tb = getattr(w, "relief_measure_toolbar", None)
        if tb is None:
            return
        from PySide6.QtWidgets import QVBoxLayout
        old_lay = tb.layout()
        # Detach existing widgets safely without deleting them
        if old_lay is not None:
            while old_lay.count():
                item = old_lay.takeAt(0)
                if item.layout() is not None:
                    sub = item.layout()
                    while sub.count():
                        si = sub.takeAt(0)
                        if si.widget() is not None:
                            si.widget().setParent(tb)
                elif item.widget() is not None:
                    item.widget().setParent(tb)
            QWidget().setLayout(old_lay)

        # Hide any leftover un-layouted children (such as old duplicate -/+/Fit buttons) so nothing paints over Row 1/2!
        keep_widgets = {
            getattr(w, a, None)
            for a in (
                "btn_vm_measure_pt",
                "btn_vm_measure_span",
                "btn_vm_measure_hole",
                "btn_vm_measure_clear",
                "combo_vm_hole_select",
                "lbl_vm_measure_banner",
            )
        }
        for ch in list(tb.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)):
            if ch not in keep_widgets:
                ch.hide()

        outer = QVBoxLayout(tb)
        outer.setContentsMargins(8, 4, 8, 4)
        outer.setSpacing(4)

        row1 = QHBoxLayout()
        row1.setSpacing(5)
        measure_labels = {
            "btn_vm_measure_pt": "Pick Point",
            "btn_vm_measure_span": "Distance",
            "btn_vm_measure_hole": "Inspect Hole",
            "btn_vm_measure_clear": "Clear",
        }
        for attr, plain_lbl in measure_labels.items():
            btn = getattr(w, attr, None)
            if btn is not None:
                btn.setText(plain_lbl)
                row1.addWidget(btn)
        row1.addStretch(1)
        outer.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        lbl_h = QLabel("Through-Hole:")
        lbl_h.setStyleSheet("color: #cbd5e1; font-size: 11px; font-weight: 600;")
        row2.addWidget(lbl_h)
        if hasattr(w, "combo_vm_hole_select"):
            w.combo_vm_hole_select.setMinimumWidth(140)
            row2.addWidget(w.combo_vm_hole_select, 1)
        outer.addLayout(row2)

        if hasattr(w, "lbl_vm_measure_banner"):
            outer.addWidget(w.lbl_vm_measure_banner)

        # Strictly collapsed by default until user explicitly clicks Measure!
        tb.hide()

    def _on_measure_toggled(self, checked: bool) -> None:
        w = self.win
        if hasattr(w, "relief_measure_toolbar"):
            w.relief_measure_toolbar.setVisible(bool(checked and self._active_view_mode == "3d"))
            if checked and self._active_view_mode == "3d":
                w._refresh_desktop_hole_selector()

    # =========================================================================
    # INDEPENDENT CANVAS BACKGROUND (2D & 3D, PERSISTED)
    # =========================================================================

    def set_canvas_background_mode(self, mode: str, custom_hex: str | None = None, *, persist: bool = True) -> None:
        w = self.win
        m = mode if mode in ("light", "dark", "neutral_gray", "custom") else "neutral_gray"
        setup = self._get_setup()
        if m == "custom":
            hex_col = custom_hex or (setup.canvas_bg_custom_hex if setup else "#475569")
            lbl = f"Custom ({hex_col})"
        else:
            lbl, hex_col = CANVAS_BG_PRESETS[m]

        self.btn_canvas_bg.setText(f"Background: {lbl}")
        if hasattr(w, "vector_view"):
            w.vector_view.set_canvas_background(hex_col)
        if hasattr(w, "relief_clay_view"):
            w.relief_clay_view.set_canvas_background(hex_col)

        if persist and setup is not None:
            setup.canvas_bg_mode = m  # type: ignore[assignment]
            if m == "custom":
                setup.canvas_bg_custom_hex = hex_col
            self._save_setup(setup)

    def _on_pick_custom_bg(self) -> None:
        col = QColorDialog.getColor(QColor("#475569"), self.win, "Choose Canvas Background Color")
        if col.isValid():
            self.set_canvas_background_mode("custom", col.name(), persist=True)

    # =========================================================================
    # LAYER / LEVEL CHANGE HANDLERS
    # =========================================================================

    def _sync_2d_layer_states(self) -> None:
        w = self.win
        doc = w._current_doc
        if doc is None or not hasattr(w, "vector_view"):
            return
        hidden = {ly.layer_id for ly in (doc.layers or []) if not getattr(ly, "visible", True)}
        locked = {ly.layer_id for ly in (doc.layers or []) if getattr(ly, "locked", False)}
        w.vector_view.set_layer_states(hidden, locked)

    def _on_layers_changed(self) -> None:
        w = self.win
        if w._current_doc is not None and hasattr(w, "vector_view"):
            w.vector_view.set_vector_data(
                w._current_doc.paths,
                w._current_doc.canvas_width_px,
                w._current_doc.canvas_height_px,
                fit=False,
            )
            self._sync_2d_layer_states()
        self._update_status_and_badges()

    def _on_levels_changed(self) -> None:
        w = self.win
        if self._active_view_mode == "3d" and w._current_doc is not None and w._current_doc.paths:
            w._sync_session_from_doc()
            w._set_desktop_relief_clay_view(self._active_face)
        self._update_status_and_badges()

    def _on_select_path_requested(self, idx: int) -> None:
        w = self.win
        if hasattr(w, "vector_view") and idx >= 0:
            w.vector_view.select_path(idx)

    def _on_open_round_shape_for_level(self, level_id: str) -> None:
        w = self.win
        if hasattr(w, "two_sided_setup_panel"):
            w.two_sided_setup_panel._on_open_round_shape_dialog()
            self.layers_levels_panel.refresh()
            self._on_levels_changed()

    def select_left_tab(self, which: str) -> None:
        self.btn_left_design.setChecked(which == "design")
        self.btn_left_layers.setChecked(which == "layers")
        self.btn_left_levels.setChecked(which == "levels")
        if which == "design":
            self.left_stack.setCurrentIndex(0)
        elif which == "levels":
            self.left_stack.setCurrentIndex(1)
            self.layers_levels_panel.set_active_manager("levels")
        else:
            self.left_stack.setCurrentIndex(1)
            self.layers_levels_panel.set_active_manager("layers")

    def _on_design_vector_created(self, new_idx: int) -> None:
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        doc = getattr(self.win, "_current_doc", None)
        if doc is not None and 0 <= new_idx < len(doc.paths or []) and hasattr(self.win, "vector_view"):
            self.win.vector_view._selected_path_ids = [doc.paths[new_idx].path_id]
            self.win.vector_view._selected_idx = new_idx
            self.win.vector_view._rebuild_scene()
        self._on_select_path_requested(new_idx)
        self.design_studio_panel.update_selection_info(new_idx)
        self.focus_vector_inspector()

    def _on_design_action(self, action_key: str) -> None:
        w = self.win
        if action_key == "node_edit":
            self.switch_view("2d")
            cur_ed = bool(getattr(w.vector_view, "_edit_mode", False)) if hasattr(w, "vector_view") else False
            w._on_edit_mode_toggled(not cur_ed)
            self.focus_vector_inspector()
            if hasattr(self, "vector_properties_panel"):
                self.vector_properties_panel.set_node_edit_checked(not cur_ed)
        elif action_key == "sculpt_2d":
            self.switch_view("2d")
            if hasattr(w, "btn_sculpt_mode"):
                w.btn_sculpt_mode.setChecked(not w.btn_sculpt_mode.isChecked())
        elif action_key == "fit_canvas":
            w._on_fit_to_canvas()
        elif action_key == "trace":
            if hasattr(w, "open_cut_silhouette_trace_preview"):
                w.open_cut_silhouette_trace_preview()
            else:
                w._on_trace_clicked()
        elif action_key == "review":
            if hasattr(w, "_on_review_trace_clicked"):
                w._on_review_trace_clicked()
        elif action_key == "round_shape":
            self._on_open_round_shape_for_level("")
        elif action_key == "sculpt_3d":
            w._on_desktop_select_stage("relief")
            if hasattr(w, "btn_ls_paint"):
                w.btn_ls_paint.setChecked(True)
        elif action_key == "depth_map":
            w._on_desktop_select_stage("relief")
        elif action_key == "clipart_browser":
            self.open_clipart_browser()
        elif action_key == "setup":
            w._on_desktop_select_stage("setup")
        elif action_key == "cad_polyline":
            self.switch_view("2d")
            if hasattr(w, "vector_view"):
                w.vector_view.set_interactive_tool("polyline")
            self._set_cad_status("Polyline tool active: click points on 2D canvas, double-click or right-click to finish (click start to close).")
        elif action_key == "cad_arc3":
            self.switch_view("2d")
            if hasattr(w, "vector_view"):
                w.vector_view.set_interactive_tool("arc3")
            self._set_cad_status("3-Point Arc tool active: click Start, Through-Point, and End on the 2D canvas.")
        elif action_key == "cad_trim":
            self.switch_view("2d")
            if hasattr(w, "vector_view"):
                cur = w.vector_view.interactive_tool()
                nxt = "" if cur == "trim" else "trim"
                w.vector_view.set_interactive_tool(nxt)
                self._set_cad_status(
                    "Scissors Trim active: click any overlapping vector span to trim & auto-join (right-click to exit)."
                    if nxt == "trim"
                    else "Scissors Trim exited."
                )
        elif action_key == "cad_calibrate":
            self.switch_view("2d")
            if hasattr(w, "vector_view"):
                w.vector_view.set_interactive_tool("calibrate")
            self._set_cad_status("Calibrate Image active: click 2 points on the 2D canvas with a known real-world mm distance.")
        elif action_key == "project_info":
            self.open_project_info_dialog()
        elif action_key == "cad_offset":
            from PySide6.QtWidgets import QInputDialog
            val, ok = QInputDialog.getDouble(
                w,
                "Offset Vectors (mm)",
                "Offset distance in mm (+ outward, − inward):",
                5.0,
                -500.0,
                500.0,
                2,
            )
            if ok:
                self.run_cad_offset(float(val))
        elif action_key == "cad_weld":
            self.run_cad_boolean("weld")
        elif action_key == "cad_subtract":
            self.run_cad_boolean("subtract")
        elif action_key == "cad_intersect":
            self.run_cad_boolean("intersect")
        elif action_key == "cad_validate":
            self.run_cad_validate()
        elif action_key == "cad_text":
            self._open_cad_text_dialog()
        elif action_key == "cad_array":
            self._open_cad_array_dialog()
        elif action_key == "cad_mirror_h":
            self.run_cad_mirror("h")
        elif action_key == "cad_mirror_v":
            self.run_cad_mirror("v")
        elif action_key == "cad_nest":
            self._open_cad_nest_dialog()
        elif action_key == "cad_set_size":
            self._open_cad_set_size_dialog()
        elif action_key == "cad_color":
            self._open_cad_color_dialog()
        elif action_key == "cad_fillet":
            self._open_cad_fillet_dialog()
        elif action_key == "cad_duplicate":
            self.run_cad_duplicate()
        elif action_key == "cad_group":
            self.run_cad_group()
        elif action_key == "cad_ungroup":
            self.run_cad_ungroup()
        elif action_key.startswith("cad_align_"):
            self.run_cad_align(action_key.replace("cad_align_", ""))

    def _selected_cad_path_indices(self) -> list[int]:
        """Return ordered indices of currently selected PathRecords in 2D Vector View."""
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            return []
        vv = getattr(w, "vector_view", None)
        indices: list[int] = []
        sel_ids = list(getattr(vv, "_selected_path_ids", []) or []) if vv is not None else []
        if sel_ids:
            id_to_idx = {getattr(p, "path_id", ""): i for i, p in enumerate(doc.paths)}
            for pid in sel_ids:
                if pid in id_to_idx and id_to_idx[pid] not in indices:
                    indices.append(id_to_idx[pid])
        if not indices and vv is not None:
            si = int(getattr(vv, "selected_index", -1))
            if 0 <= si < len(doc.paths):
                indices.append(si)
        return indices

    def _set_cad_status(self, msg: str) -> None:
        if hasattr(self, "design_studio_panel") and hasattr(self.design_studio_panel, "lbl_cad_status"):
            self.design_studio_panel.lbl_cad_status.setText(msg)
        if hasattr(self.win, "statusBar") and self.win.statusBar() is not None:
            self.win.statusBar().showMessage(msg, 5000)

    def run_cad_offset(self, offset_mm: float) -> bool:
        """Offset currently selected closed vector(s) outward (+mm) or inward (−mm) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import offset_path_mm

        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            self._set_cad_status("No vectors in document to offset.")
            return False
        idxs = self._selected_cad_path_indices()
        if not idxs:
            self._set_cad_status("Select at least 1 closed vector in 2D View before clicking Offset.")
            return False
        mm_per_px = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        created = []
        for idx in idxs:
            res = offset_path_mm(doc.paths[idx], float(offset_mm), mm_per_px)
            if res is not None:
                created.append(res)
        if not created:
            self._set_cad_status(f"Offset {offset_mm:+.2f} mm produced no geometry (shape may be too small for inward offset).")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + created
        w._apply_paths(new_paths, refresh_view=True)
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Created {len(created)} offset curve(s) ({offset_mm:+.2f} mm). Undo/Redo ready.")
        return True

    def run_cad_boolean(self, op: str) -> bool:
        """Run Boolean Weld / Subtract / Intersect on 2+ selected vectors with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import boolean_paths_op

        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            self._set_cad_status("No vectors in document.")
            return False
        idxs = self._selected_cad_path_indices()
        if len(idxs) < 2:
            self._set_cad_status(f"Shift-click at least 2 closed vectors in 2D View before clicking {op.title()}.")
            return False
        sel_paths = [doc.paths[i] for i in idxs]
        res = boolean_paths_op(sel_paths, op)
        if res is None:
            self._set_cad_status(f"{op.title()} produced empty geometry (shapes may not overlap).")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        drop = set(idxs)
        new_paths = [p for i, p in enumerate(doc.paths) if i not in drop] + [res]
        w._apply_paths(new_paths, refresh_view=True)
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"{op.title()} combined {len(idxs)} vectors into 1 path. Undo/Redo ready.")
        return True

    def run_cad_validate(self) -> dict:
        """Run Aspire-style Vector Validator across all document vectors."""
        from cnc_vector_studio.vector.cad_ops import validate_vectors

        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            self._set_cad_status("No vectors in document to validate.")
            return {"passed": True, "total_paths": 0, "summary": "No vectors."}
        mm_per_px = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        res = validate_vectors(list(doc.paths), mm_per_px)
        self._set_cad_status(res["summary"])
        return res

    def _open_cad_text_dialog(self) -> None:
        from PySide6.QtWidgets import (
            QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
            QFontComboBox, QFormLayout, QHBoxLayout, QPlainTextEdit,
        )
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None:
            self._set_cad_status("Open or create a project before adding vector text.")
            return
        dlg = QDialog(w)
        dlg.setWindowTitle("Create CNC Vector Text / Inscription")
        form = QFormLayout(dlg)
        txt_in = QPlainTextEdit("CNC STUDIO")
        txt_in.setMaximumHeight(72)
        font_cb = QFontComboBox()
        sp_h = QDoubleSpinBox()
        sp_h.setRange(3.0, 400.0)
        sp_h.setValue(24.0)
        sp_h.setSuffix(" mm")
        cb_align = QComboBox()
        cb_align.addItem("Left", "left")
        cb_align.addItem("Center", "center")
        cb_align.addItem("Right", "right")
        cb_align.setCurrentIndex(1)
        st_row = QHBoxLayout()
        chk_bold = QCheckBox("Bold")
        chk_italic = QCheckBox("Italic")
        st_row.addWidget(chk_bold)
        st_row.addWidget(chk_italic)
        st_row.addStretch(1)
        form.addRow("Text (multi-line):", txt_in)
        form.addRow("Font:", font_cb)
        form.addRow("Line Height:", sp_h)
        form.addRow("Align:", cb_align)
        form.addRow("Style:", st_row)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.run_cad_text(
                txt_in.toPlainText(),
                height_mm=float(sp_h.value()),
                font_family=font_cb.currentFont().family(),
                bold=chk_bold.isChecked(),
                italic=chk_italic.isChecked(),
                align=str(cb_align.currentData() or "center"),
            )

    def run_cad_text(
        self,
        text: str,
        *,
        height_mm: float = 24.0,
        font_family: str = "",
        bold: bool = False,
        italic: bool = False,
        align: str = "center",
        center_mm: tuple[float, float] | None = None,
    ) -> bool:
        """Create closed CNC vector text outlines on the active layer with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import create_text_path_record

        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None:
            return False
        mm_per_px = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        cw = float(getattr(doc, "physical_width_mm", 300.0) or 300.0)
        ch = float(getattr(doc, "physical_height_mm", 300.0) or 300.0)
        c_mm = center_mm if center_mm is not None else (cw * 0.5, ch * 0.5)
        lid = (
            str(self.layers_levels_panel._active_layer_id() or "layer_cut")
            if hasattr(self, "layers_levels_panel") and callable(getattr(self.layers_levels_panel, "_active_layer_id", None))
            else "layer_cut"
        )
        pr = create_text_path_record(
            text,
            center_mm=c_mm,
            height_mm=height_mm,
            mm_per_px=mm_per_px,
            font_family=font_family,
            bold=bold,
            italic=italic,
            align=align,
            layer_id=lid or "layer_cut",
        )
        if pr is None:
            self._set_cad_status("Enter non-empty text to generate vector outlines.")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + [pr]
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [pr.path_id]
            w.vector_view._selected_idx = len(new_paths) - 1
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self.focus_vector_inspector()
        self._set_cad_status(f"Created vector text '{text.strip()}' ({len(pr.subpaths)} contours, {height_mm:.1f} mm). Drag to move or click Color…")
        return True

    def _open_cad_color_dialog(self) -> None:
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QCheckBox, QColorDialog, QDialog, QDialogButtonBox, QFormLayout, QPushButton
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select 1+ vector(s) or text box in 2D View before clicking Color.")
            return
        cur_p = doc.paths[idxs[0]]
        cur_stroke = cur_p.stroke if (cur_p.stroke and cur_p.stroke != "none") else "#0284c7"
        cur_fill = cur_p.fill if (cur_p.fill and cur_p.fill != "none") else "#0f172a"
        state = {"stroke": cur_stroke, "fill": cur_fill}

        dlg = QDialog(w)
        dlg.setWindowTitle("Vector / Text Color")
        form = QFormLayout(dlg)
        btn_stroke = QPushButton(f"Stroke: {state['stroke']}")
        btn_stroke.setStyleSheet(f"background:{state['stroke']}; color:white; font-weight:700; padding:4px;")
        def _pick_s():
            c = QColorDialog.getColor(QColor(state["stroke"]), dlg, "Pick Outline / Stroke Color")
            if c.isValid():
                state["stroke"] = c.name()
                btn_stroke.setText(f"Stroke: {c.name()}")
                btn_stroke.setStyleSheet(f"background:{c.name()}; color:white; font-weight:700; padding:4px;")
        btn_stroke.clicked.connect(_pick_s)

        chk_fill = QCheckBox("Fill Shape / Text")
        chk_fill.setChecked(bool(cur_p.fill and cur_p.fill != "none"))
        btn_fill = QPushButton(f"Fill: {state['fill']}")
        btn_fill.setStyleSheet(f"background:{state['fill']}; color:white; font-weight:700; padding:4px;")
        def _pick_f():
            c = QColorDialog.getColor(QColor(state["fill"]), dlg, "Pick Fill Color")
            if c.isValid():
                state["fill"] = c.name()
                chk_fill.setChecked(True)
                btn_fill.setText(f"Fill: {c.name()}")
                btn_fill.setStyleSheet(f"background:{c.name()}; color:white; font-weight:700; padding:4px;")
        btn_fill.clicked.connect(_pick_f)

        form.addRow("Outline Color:", btn_stroke)
        form.addRow("", chk_fill)
        form.addRow("Fill Color:", btn_fill)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.run_cad_set_color(
                stroke_hex=state["stroke"],
                fill_hex=(state["fill"] if chk_fill.isChecked() else "none"),
            )

    def run_cad_set_color(self, *, stroke_hex: str = "#0284c7", fill_hex: str = "none") -> bool:
        """Change stroke and fill color of selected 2D vector(s) / text with Undo/Redo."""
        from dataclasses import replace as _dc_replace
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i in idxs:
            new_paths[i] = _dc_replace(new_paths[i], stroke=str(stroke_hex), fill=str(fill_hex))
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [new_paths[i].path_id for i in idxs]
            w.vector_view._rebuild_scene()
        self._set_cad_status(f"Updated color (Stroke {stroke_hex}, Fill {fill_hex}) on {len(idxs)} vector(s). Undo/Redo ready.")
        return True

    def _open_cad_array_dialog(self) -> None:
        from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QSpinBox
        w = self.win
        idxs = self._selected_cad_path_indices()
        if not idxs:
            self._set_cad_status("Select 1+ vector(s) in 2D View before clicking Array.")
            return
        dlg = QDialog(w)
        dlg.setWindowTitle("Array Copy (Linear Grid / Circular)")
        form = QFormLayout(dlg)
        cb_mode = QComboBox()
        cb_mode.addItem("Linear Grid (Rows × Cols)", "linear")
        cb_mode.addItem("Circular Array (Around Job Center)", "circular")
        sp_rows = QSpinBox()
        sp_rows.setRange(1, 20)
        sp_rows.setValue(2)
        sp_cols = QSpinBox()
        sp_cols.setRange(1, 20)
        sp_cols.setValue(3)
        sp_dx = QDoubleSpinBox()
        sp_dx.setRange(-1000.0, 1000.0)
        sp_dx.setValue(45.0)
        sp_dx.setSuffix(" mm")
        sp_dy = QDoubleSpinBox()
        sp_dy.setRange(-1000.0, 1000.0)
        sp_dy.setValue(45.0)
        sp_dy.setSuffix(" mm")
        sp_cnt = QSpinBox()
        sp_cnt.setRange(2, 36)
        sp_cnt.setValue(6)
        chk_rot = QCheckBox("Rotate copies around circle")
        chk_rot.setChecked(True)
        form.addRow("Mode:", cb_mode)
        form.addRow("Rows (Linear):", sp_rows)
        form.addRow("Cols (Linear):", sp_cols)
        form.addRow("Step X:", sp_dx)
        form.addRow("Step Y:", sp_dy)
        form.addRow("Count (Circular):", sp_cnt)
        form.addRow("", chk_rot)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if cb_mode.currentData() == "circular":
                self.run_cad_array_circular(int(sp_cnt.value()), rotate_items=chk_rot.isChecked())
            else:
                self.run_cad_array_linear(int(sp_rows.value()), int(sp_cols.value()), float(sp_dx.value()), float(sp_dy.value()))

    def run_cad_array_linear(self, rows: int, cols: int, dx_mm: float, dy_mm: float) -> bool:
        from cnc_vector_studio.vector.cad_ops import array_linear_paths
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        mm_per_px = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        created = array_linear_paths([doc.paths[i] for i in idxs], rows=rows, cols=cols, dx_mm=dx_mm, dy_mm=dy_mm, mm_per_px=mm_per_px)
        if not created:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        w._apply_paths(list(doc.paths) + created, refresh_view=True)
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Linear Array added {len(created)} copy/copies ({rows}×{cols}). Undo/Redo ready.")
        return True

    def run_cad_array_circular(self, count: int, *, rotate_items: bool = True) -> bool:
        from cnc_vector_studio.vector.cad_ops import array_circular_paths
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        mm_per_px = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        cx_px = float(getattr(doc, "physical_width_mm", 300.0) or 300.0) * 0.5 / mm_per_px
        cy_px = float(getattr(doc, "physical_height_mm", 300.0) or 300.0) * 0.5 / mm_per_px
        created = array_circular_paths([doc.paths[i] for i in idxs], count=count, center_px=(cx_px, cy_px), rotate_items=rotate_items)
        if not created:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        w._apply_paths(list(doc.paths) + created, refresh_view=True)
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Circular Array added {len(created)} copy/copies ({count} total around job center). Undo/Redo ready.")
        return True

    def run_cad_mirror(self, axis: str = "h") -> bool:
        from cnc_vector_studio.vector.cad_ops import mirror_path_record
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select 1+ vector(s) in 2D View before mirroring.")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i in idxs:
            new_paths[i] = mirror_path_record(new_paths[i], axis=axis)
        w._apply_paths(new_paths, refresh_view=True)
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        lbl = "Horizontally" if axis.lower().startswith("h") else "Vertically"
        self._set_cad_status(f"Mirrored {len(idxs)} vector(s) {lbl}. Undo/Redo ready.")
        return True

    def _open_cad_set_size_dialog(self) -> None:
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout
        from cnc_vector_studio.vector.cad_ops import _combined_bbox_px
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select 1+ vector(s) in 2D View before clicking Set Size.")
            return
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        x0, y0, x1, y1 = _combined_bbox_px([doc.paths[i] for i in idxs])
        cur_w = max(1.0, (x1 - x0) * m)
        cur_h = max(1.0, (y1 - y0) * m)
        dlg = QDialog(w)
        dlg.setWindowTitle("Set Selected Object Size (mm)")
        form = QFormLayout(dlg)
        sp_w = QDoubleSpinBox()
        sp_w.setRange(0.5, 4000.0)
        sp_w.setValue(round(cur_w, 2))
        sp_w.setSuffix(" mm")
        sp_h = QDoubleSpinBox()
        sp_h.setRange(0.5, 4000.0)
        sp_h.setValue(round(cur_h, 2))
        sp_h.setSuffix(" mm")
        chk_link = QCheckBox("Link XY (Preserve Aspect Ratio)")
        chk_link.setChecked(True)
        form.addRow("Width (X):", sp_w)
        form.addRow("Height (Y):", sp_h)
        form.addRow("", chk_link)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.run_cad_set_size(float(sp_w.value()), float(sp_h.value()), keep_aspect=chk_link.isChecked())

    def run_cad_set_size(self, target_w_mm: float, target_h_mm: float, *, keep_aspect: bool = True) -> bool:
        from cnc_vector_studio.vector.cad_ops import resize_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        scaled = resize_paths_mm([doc.paths[i] for i in idxs], target_w_mm=target_w_mm, target_h_mm=target_h_mm, mm_per_px=m, keep_aspect=keep_aspect)
        if not scaled:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for idx, sp in zip(idxs, scaled):
            new_paths[idx] = sp
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [sp.path_id for sp in scaled]
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Resized {len(idxs)} vector(s) to {target_w_mm:.2f} × {target_h_mm:.2f} mm. Undo/Redo ready.")
        return True

    def _open_cad_fillet_dialog(self) -> None:
        from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout
        w = self.win
        if not self._selected_cad_path_indices():
            self._set_cad_status("Select 1+ closed vector(s) in 2D View before clicking Fillet.")
            return
        dlg = QDialog(w)
        dlg.setWindowTitle("Corner Fillets (Round / Dog-Bone / T-Bone)")
        form = QFormLayout(dlg)
        cb_k = QComboBox()
        cb_k.addItem("Normal Round Fillet", "round")
        cb_k.addItem("Dog-Bone Joint Relief", "dog_bone")
        cb_k.addItem("T-Bone Joint Relief", "t_bone")
        sp_r = QDoubleSpinBox()
        sp_r.setRange(0.5, 200.0)
        sp_r.setValue(6.0)
        sp_r.setSuffix(" mm")
        form.addRow("Fillet Type:", cb_k)
        form.addRow("Tool / Corner Radius:", sp_r)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.run_cad_fillet(float(sp_r.value()), kind=str(cb_k.currentData()))

    def run_cad_fillet(self, radius_mm: float, *, kind: str = "round") -> bool:
        from cnc_vector_studio.vector.cad_ops import fillet_path_corners_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        new_paths = list(doc.paths)
        changed = 0
        new_ids: list[str] = []
        for i in idxs:
            res = fillet_path_corners_mm(doc.paths[i], radius_mm, m, kind=kind)
            if res is not None:
                new_paths[i] = res
                new_ids.append(res.path_id)
                changed += 1
        if changed == 0:
            self._set_cad_status("Fillet produced no changes (radius may be too small/large).")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view") and new_ids:
            w.vector_view._selected_path_ids = new_ids
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Applied {kind.replace('_', '-').title()} fillet (R={radius_mm:.1f} mm) to {changed} vector(s). Undo/Redo ready.")
        return True

    def run_cad_align(self, mode: str) -> bool:
        from cnc_vector_studio.vector.cad_ops import align_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select 1+ vector(s) in 2D View before aligning.")
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        cw = float(getattr(doc, "physical_width_mm", 300.0) or 300.0)
        ch = float(getattr(doc, "physical_height_mm", 300.0) or 300.0)
        # Aspire rule: if 2+ vectors selected and mode != center_job, align to the LAST selected vector!
        ref_path = doc.paths[idxs[-1]] if (len(idxs) >= 2 and mode != "center_job") else None
        move_idxs = idxs[:-1] if ref_path is not None else idxs
        aligned = align_paths_mm([doc.paths[i] for i in move_idxs], mode, canvas_w_mm=cw, canvas_h_mm=ch, mm_per_px=m, ref_path=ref_path)
        if not aligned:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, ap in zip(move_idxs, aligned):
            new_paths[i] = ap
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [new_paths[i].path_id for i in idxs]
        self._on_layers_changed()
        self._set_cad_status(f"Aligned {len(move_idxs)} vector(s) ({mode.replace('_', ' ')}). Undo/Redo ready.")
        return True

    def run_cad_duplicate(self, offset_mm: float = 10.0) -> bool:
        from cnc_vector_studio.vector.cad_ops import duplicate_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select 1+ vector(s) in 2D View before duplicating.")
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        dups = duplicate_paths_mm([doc.paths[i] for i in idxs], offset_mm, m)
        if not dups:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        w._apply_paths(list(doc.paths) + dups, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [d.path_id for d in dups]
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Duplicated {len(dups)} vector(s). Undo/Redo ready.")
        return True

    def run_cad_nudge(self, dx_mm: float, dy_mm: float) -> bool:
        from cnc_vector_studio.vector.cad_ops import nudge_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        moved = nudge_paths_mm([doc.paths[i] for i in idxs], dx_mm, dy_mm, m)
        if not moved:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, mp in zip(idxs, moved):
            new_paths[i] = mp
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [mp.path_id for mp in moved]
        self._set_cad_status(f"Nudged {len(idxs)} vector(s) by ({dx_mm:+.2f}, {dy_mm:+.2f}) mm.")
        return True

    def run_cad_group(self) -> bool:
        """Group 2+ selected vectors into a single compound PathRecord (hotkey G) with Undo/Redo."""
        import uuid
        from cnc_vector_studio.domain.models import PathRecord
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or len(idxs) < 2:
            self._set_cad_status("Shift-click 2+ vectors before pressing Group (G).")
            return False
        sel = [doc.paths[i] for i in idxs]
        all_sps = tuple(sp for p in sel for sp in (getattr(p, "subpaths", ()) or ()))
        d_norm = " ".join(getattr(p, "d_normalized", "") or "" for p in sel)
        grouped = PathRecord(
            path_id=f"grp_{uuid.uuid4().hex[:8]}",
            subpaths=all_sps,
            fill=sel[0].fill,
            stroke=sel[0].stroke,
            d_normalized=d_norm,
            layer_id=sel[0].layer_id,
            geometry_kind="group",
        )
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        drop = set(idxs)
        new_paths = [p for i, p in enumerate(doc.paths) if i not in drop] + [grouped]
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [grouped.path_id]
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Grouped {len(idxs)} vectors into 1 object (U to ungroup). Undo/Redo ready.")
        return True

    def run_cad_ungroup(self) -> bool:
        """Ungroup selected multi-subpath vector group back into individual PathRecords (hotkey U) with Undo/Redo."""
        import uuid
        from cnc_vector_studio.domain.models import PathRecord
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            self._set_cad_status("Select a grouped vector before pressing Ungroup (U).")
            return False
        created: list[PathRecord] = []
        drop: set[int] = set()
        for i in idxs:
            p = doc.paths[i]
            sps = getattr(p, "subpaths", ()) or ()
            if len(sps) >= 2:
                drop.add(i)
                for sp in sps:
                    created.append(
                        PathRecord(
                            path_id=f"ugrp_{uuid.uuid4().hex[:8]}",
                            subpaths=(sp,),
                            fill=p.fill,
                            stroke=p.stroke,
                            d_normalized="",
                            layer_id=p.layer_id,
                            geometry_kind="ungrouped",
                        )
                    )
        if not created:
            self._set_cad_status("Selected vector is already a single contour.")
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = [p for i, p in enumerate(doc.paths) if i not in drop] + created
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [c.path_id for c in created]
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self._set_cad_status(f"Ungrouped into {len(created)} individual vectors. Undo/Redo ready.")
        return True

    def _install_cad_shortcuts(self) -> None:
        """Install Aspire-style 2D CAD hotkeys (F9 Center, G Group, U Ungroup, Ctrl/Cmd+D Dup, Arrow Nudge)."""
        from PySide6.QtGui import QKeySequence, QShortcut
        from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit

        w = self.win

        def _in_text_input() -> bool:
            fw = QApplication.focusWidget()
            return isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox))

        def _guard_2d(fn):
            def _wrapped():
                if self._active_view_mode in ("2d", "split") and not _in_text_input():
                    fn()
            return _wrapped

        def _nudge_step_mm() -> float:
            # Zoom-aware nudge step: finer when zoomed in, larger when zoomed out
            vv = getattr(w, "vector_view", None)
            zoom = float(vv.transform().m11()) if (vv is not None and hasattr(vv, "transform")) else 1.0
            return round(max(0.1, min(10.0, 2.0 / max(0.15, zoom))), 2)

        self._cad_shortcuts = []
        bindings = [
            ("F9", lambda: self.run_cad_align("center_job")),
            ("G", self.run_cad_group),
            ("U", self.run_cad_ungroup),
            ("Ctrl+D", self.run_cad_duplicate),
            ("Left", lambda: self.run_cad_nudge(-_nudge_step_mm(), 0.0)),
            ("Right", lambda: self.run_cad_nudge(+_nudge_step_mm(), 0.0)),
            ("Up", lambda: self.run_cad_nudge(0.0, -_nudge_step_mm())),
            ("Down", lambda: self.run_cad_nudge(0.0, +_nudge_step_mm())),
        ]
        for key_str, cb in bindings:
            sc = QShortcut(QKeySequence(key_str), w)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(_guard_2d(cb))
            self._cad_shortcuts.append(sc)

        # F11 -> Design workspace, F12 -> Toolpaths workspace (#2, always active)
        for key_str, cb in (
            ("F11", lambda: self.switch_workspace_tab("design")),
            ("F12", lambda: self.switch_workspace_tab("toolpaths")),
        ):
            sc = QShortcut(QKeySequence(key_str), w)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(cb)
            self._cad_shortcuts.append(sc)

    def switch_workspace_tab(self, which: str) -> None:
        """Switch cleanly between Design (F11) and Toolpaths (F12) workspaces (#2)."""
        w = self.win
        key = (which or "design").strip().lower()
        if key == "toolpaths":
            if hasattr(w, "_on_desktop_select_stage"):
                w._on_desktop_select_stage("toolpaths")
        else:
            if hasattr(w, "_on_desktop_select_stage"):
                w._on_desktop_select_stage("artwork")
            self.select_left_tab("design")

    def _install_autobackup_timer(self) -> None:
        """Periodic silent auto-backup (every 5 min) when a project has unsaved changes."""
        from PySide6.QtCore import QTimer
        self._autobackup_timer = QTimer(self.win)
        self._autobackup_timer.setInterval(5 * 60 * 1000)
        self._autobackup_timer.timeout.connect(self.run_autobackup_if_dirty)
        self._autobackup_timer.start()

    def run_autobackup_if_dirty(self) -> Path | None:
        """Write a non-destructive .autosave.cncvector backup copy if the active project has unsaved edits."""
        from pathlib import Path
        w = self.win
        sess = getattr(w, "_session", None)
        doc = getattr(w, "_current_doc", None)
        if sess is None or doc is None or not getattr(doc, "is_dirty", False):
            return None
        proj_p = getattr(sess, "project_path", None)
        stem = Path(str(proj_p)).stem if proj_p else (getattr(doc, "project_name", None) or "Untitled")
        bdir = Path.home() / ".cnc_vector_studio" / "autosave"
        bdir.mkdir(parents=True, exist_ok=True)
        out_p = bdir / f"{stem}.autosave.cncvector"
        try:
            sess.save_project(out_p)
            return out_p
        except Exception:
            return None

    def focus_vector_inspector(self) -> None:
        """Context-sync the right Inspector to 'Vector & Node' whenever working with 2D shapes/text/nodes."""
        w = self.win
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()
        if hasattr(w, "combo_sidebar_section") and hasattr(w, "sidebar_tabs"):
            idx = w.combo_sidebar_section.findText("Vector & Node")
            if idx >= 0 and w.combo_sidebar_section.currentIndex() != idx:
                w.combo_sidebar_section.setCurrentIndex(idx)
                w.sidebar_tabs.setCurrentWidget(self.vector_properties_panel)

    def _on_canvas_selection_changed(self, path_idx: int) -> None:
        self.design_studio_panel.update_selection_info(path_idx)
        if path_idx >= 0 and self._active_view_mode in ("2d", "split"):
            self.focus_vector_inspector()
        elif hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()

    def _on_canvas_drag_moved(self, dx_mm: float, dy_mm: float) -> None:
        self.run_cad_nudge(dx_mm, dy_mm)
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()

    def _on_canvas_scaled(self, ax_px: float, ay_px: float, sx: float, sy: float) -> None:
        from cnc_vector_studio.vector.cad_ops import scale_paths_from_anchor_px
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return
        scaled = scale_paths_from_anchor_px([doc.paths[i] for i in idxs], (ax_px, ay_px), sx, sy)
        if not scaled:
            return
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, sp in zip(idxs, scaled):
            new_paths[i] = sp
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [sp.path_id for sp in scaled]
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(f"Scaled {len(idxs)} vector(s) ({sx:.2f}×, {sy:.2f}×). Undo/Redo ready.")

    def _on_canvas_rotated(self, cx_px: float, cy_px: float, angle_deg: float) -> None:
        from cnc_vector_studio.vector.cad_ops import rotate_paths_deg
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return
        rotated = rotate_paths_deg([doc.paths[i] for i in idxs], angle_deg, center_px=(cx_px, cy_px))
        if not rotated:
            return
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, rp in zip(idxs, rotated):
            new_paths[i] = rp
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [rp.path_id for rp in rotated]
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(f"Rotated {len(idxs)} vector(s) by {angle_deg:+.1f}°. Undo/Redo ready.")

    def _on_canvas_node_edit_requested(self, path_idx: int) -> None:
        w = self.win
        self.switch_view("2d")
        if hasattr(w, "vector_view"):
            w.vector_view._selected_idx = path_idx
        w._on_edit_mode_toggled(True)
        self.focus_vector_inspector()
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.set_node_edit_checked(True)

    def _on_inspector_transform_apply(
        self, cx_mm: float, cy_mm: float, w_mm: float, h_mm: float, keep_aspect: bool, rot_deg: float
    ) -> None:
        from cnc_vector_studio.vector.cad_ops import _combined_bbox_px, nudge_paths_mm, resize_paths_mm, rotate_paths_deg
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        sel = [doc.paths[i] for i in idxs]
        x0, y0, x1, y1 = _combined_bbox_px(sel)
        cur_cx, cur_cy = 0.5 * (x0 + x1) * m, 0.5 * (y0 + y1) * m
        sel = resize_paths_mm(sel, target_w_mm=w_mm, target_h_mm=h_mm, mm_per_px=m, keep_aspect=keep_aspect)
        if abs(rot_deg) > 0.05:
            sel = rotate_paths_deg(sel, rot_deg)
        if abs(cx_mm - cur_cx) > 0.05 or abs(cy_mm - cur_cy) > 0.05:
            sel = nudge_paths_mm(sel, cx_mm - cur_cx, cy_mm - cur_cy, m)
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, sp in zip(idxs, sel):
            new_paths[i] = sp
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [sp.path_id for sp in sel]
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self.vector_properties_panel.refresh_from_selection()

    def _on_inspector_vector_action(self, key: str) -> None:
        w = self.win
        if key == "node_edit_toggle":
            cur_ed = bool(getattr(w.vector_view, "_edit_mode", False)) if hasattr(w, "vector_view") else False
            w._on_edit_mode_toggled(not cur_ed)
            self.vector_properties_panel.set_node_edit_checked(not cur_ed)
        elif key == "smooth_nodes" and hasattr(w, "vector_view"):
            w.vector_view.smooth_selected_nodes()
        elif key == "delete_nodes" and hasattr(w, "vector_view"):
            w.vector_view.delete_selected_nodes()
        elif key == "center_f9":
            self.run_cad_align("center_job")
            self.vector_properties_panel.refresh_from_selection()
        elif key == "fillet":
            self._open_cad_fillet_dialog()
        elif key == "offset":
            self._on_design_action("cad_offset")
        elif key == "dup":
            self.run_cad_duplicate()
            self.vector_properties_panel.refresh_from_selection()
        elif key == "delete_vec":
            doc = getattr(w, "_current_doc", None)
            idxs = set(self._selected_cad_path_indices())
            if doc is not None and idxs:
                if hasattr(w, "_undo_stack"):
                    w._undo_stack.append(list(doc.paths))
                    if hasattr(w, "_redo_stack"):
                        w._redo_stack.clear()
                new_paths = [p for i, p in enumerate(doc.paths) if i not in idxs]
                w._apply_paths(new_paths, refresh_view=True)
                if hasattr(w, "vector_view"):
                    w.vector_view._selected_path_ids = []
                    w.vector_view._selected_idx = -1
                    w.vector_view._rebuild_scene()
                self._on_layers_changed()
                self.layers_levels_panel.refresh()
                self.vector_properties_panel.refresh_from_selection()

    def _on_inspector_text_update(
        self,
        text: str,
        font_family: str,
        height_mm: float,
        bold: bool,
        italic: bool = False,
        align: str = "center",
        letter_spacing_pct: float = 0.0,
    ) -> bool:
        """Re-generate an Editable Text PathRecord in-place at its current center with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import _path_bbox_px, create_text_path_record
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or len(idxs) != 1:
            return False
        i = idxs[0]
        old_p = doc.paths[i]
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        x0, y0, x1, y1 = _path_bbox_px(old_p)
        cx_mm, cy_mm = 0.5 * (x0 + x1) * m, 0.5 * (y0 + y1) * m
        new_p = create_text_path_record(
            text,
            center_mm=(cx_mm, cy_mm),
            height_mm=height_mm,
            mm_per_px=m,
            font_family=font_family,
            bold=bold,
            italic=italic,
            align=align,
            letter_spacing_pct=letter_spacing_pct,
            layer_id=old_p.layer_id,
            fill=old_p.fill or "#0f172a",
            stroke=old_p.stroke or "#0284c7",
        )
        if new_p is None:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        new_paths[i] = new_p
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [new_p.path_id]
            w.vector_view._selected_idx = i
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(f"Updated text -> '{text.strip()[:30]}' ({height_mm:.1f} mm, {align}, spacing {letter_spacing_pct:+.0f}%).")
        return True

    def _on_canvas_drag_duplicated(self, dx_mm: float, dy_mm: float) -> bool:
        """Option/Alt + Drag Duplicate (#12): duplicate selected vectors shifted by (dx_mm, dy_mm) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import nudge_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        sel = [doc.paths[i] for i in idxs if 0 <= i < len(doc.paths)]
        copies = nudge_paths_mm(sel, dx_mm, dy_mm, m)
        if not copies:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + copies
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [c.path_id for c in copies]
            w.vector_view._selected_idx = len(new_paths) - 1
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        if hasattr(self, "vector_properties_panel"):
            self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(f"Duplicated {len(copies)} vector(s) via Option+Drag ({dx_mm:+.1f}, {dy_mm:+.1f} mm).")
        return True

    def _on_interactive_polyline_finished(self, pts_px: list, closed: bool) -> bool:
        """Commit interactive Polyline (#6) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import create_polyline_path_record
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not pts_px:
            return False
        lid = (
            str(self.layers_levels_panel._active_layer_id() or "layer_cut")
            if hasattr(self, "layers_levels_panel") and callable(getattr(self.layers_levels_panel, "_active_layer_id", None))
            else "layer_cut"
        )
        rec = create_polyline_path_record(pts_px, closed=bool(closed), layer_id=lid)
        if rec is None:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + [rec]
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [rec.path_id]
            w.vector_view._selected_idx = len(new_paths) - 1
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self._set_cad_status(f"Created {'closed' if closed else 'open'} Polyline ({len(pts_px)} pts).")
        return True

    def _on_interactive_arc3_finished(self, x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> bool:
        """Commit interactive 3-Point Arc (#6) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import create_arc_3pt_path_record
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None:
            return False
        lid = (
            str(self.layers_levels_panel._active_layer_id() or "layer_cut")
            if hasattr(self, "layers_levels_panel") and callable(getattr(self.layers_levels_panel, "_active_layer_id", None))
            else "layer_cut"
        )
        rec = create_arc_3pt_path_record((x1, y1), (x2, y2), (x3, y3), layer_id=lid)
        if rec is None:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + [rec]
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [rec.path_id]
            w.vector_view._selected_idx = len(new_paths) - 1
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self._set_cad_status("Created 3-Point Arc.")
        return True

    def _on_scissors_trim_clicked(self, x_px: float, y_px: float) -> bool:
        """Interactive Scissors Trim + Auto-Join (#7) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import scissors_trim_at_point_px
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not doc.paths:
            return False
        vv = getattr(w, "vector_view", None)
        v_scale = max(0.1, abs(vv.transform().m11())) if vv is not None else 1.0
        tol_px = max(6.0, 12.0 / v_scale)
        new_paths, changed, msg = scissors_trim_at_point_px(list(doc.paths), (x_px, y_px), hit_tol_px=tol_px, auto_join=True)
        if changed:
            if hasattr(w, "_undo_stack"):
                w._undo_stack.append(list(doc.paths))
                if hasattr(w, "_redo_stack"):
                    w._redo_stack.clear()
            w._apply_paths(new_paths, refresh_view=True)
            self._on_layers_changed()
        self._set_cad_status(msg)
        return changed

    def _on_calibrate_2pt_picked(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """2-Point Reference Photo Calibration (#19): prompt for real-world mm distance and rescale document mm_per_px."""
        from PySide6.QtWidgets import QInputDialog
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None:
            return False
        dist_px = float(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5)
        if dist_px < 2.0:
            self._set_cad_status("Calibration points are too close — pick two distinct points.")
            return False
        cur_mm = round(dist_px * max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0)), 2)
        val, ok = QInputDialog.getDouble(
            w,
            "Calibrate Reference Scale (2-Point)",
            f"Measured pixel span: {dist_px:.1f} px (currently {cur_mm:.2f} mm).\nEnter exact real-world distance (mm):",
            max(1.0, cur_mm),
            0.5,
            10000.0,
            2,
        )
        if not ok or val <= 0.0:
            return False
        return self.apply_calibrate_scale(dist_px, float(val))

    def apply_calibrate_scale(self, dist_px: float, target_mm: float) -> bool:
        """Programmatic helper for 2-Point Reference Calibration (#19)."""
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or dist_px <= 1e-3 or target_mm <= 1e-3:
            return False
        new_mpp = float(target_mm) / float(dist_px)
        if getattr(doc, "canvas_width_px", 0) > 0:
            doc.physical_width_mm = round(float(doc.canvas_width_px) * new_mpp, 2)
        if hasattr(doc, "mm_per_px"):
            try:
                doc.mm_per_px = new_mpp
            except AttributeError:
                pass
        doc.is_dirty = True
        if hasattr(w, "vector_view"):
            w.vector_view._mm_per_px = new_mpp
            w.vector_view.viewport().update()
        self._set_cad_status(
            f"Calibrated scale: {new_mpp:.4f} mm/px · Job canvas now {doc.physical_width_mm:.1f} × {doc.physical_height_mm:.1f} mm."
        )
        return True

    def _on_interactive_tabs_changed(self, tabs_mm: list) -> None:
        """Persist custom interactive holding tabs (#8) onto the currently selected Profile toolpath."""
        if hasattr(self, "toolpaths_studio_panel") and hasattr(self.toolpaths_studio_panel, "set_current_op_custom_tabs"):
            self.toolpaths_studio_panel.set_current_op_custom_tabs(tabs_mm)
        self._set_cad_status(f"Holding Tabs updated: {len(tabs_mm)} custom tab(s) placed on 2D canvas.")

    def open_dxf_inspector_dialog(self, dxf_path: Any = None) -> None:
        """Open a separate read-only DXF inspection & active-project comparison window."""
        from pathlib import Path
        from PySide6.QtWidgets import QFileDialog
        from cnc_vector_studio.ui.dxf_inspector_dialog import DxfInspectorDialog

        w = self.win
        if not dxf_path or isinstance(dxf_path, bool):
            start_dir = str(getattr(w, "_current_project_path", None).parent) if getattr(w, "_current_project_path", None) else str(Path.home() / "Desktop")
            fp, _ = QFileDialog.getOpenFileName(w, "Inspect DXF (Read-Only)", start_dir, "DXF Files (*.dxf)")
            if not fp:
                return
            dxf_path = Path(fp)
        dlg = DxfInspectorDialog(Path(dxf_path), active_doc=getattr(w, "_current_doc", None), parent=w)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.exec()

    def open_clipart_browser(self) -> None:
        """Open the Local 3D Clipart & 16-bit Height Map Browser and switch to Relief stage."""
        w = self.win
        if hasattr(w, "_on_desktop_select_stage"):
            w._on_desktop_select_stage("relief")
        if hasattr(self, "component_assembly_panel") and self.component_assembly_panel is not None:
            self.component_assembly_panel.open_clipart_browser_dialog()

    def open_project_info_dialog(self) -> None:
        """Open the All-in-One Editable Project Info & Dimensions Dialog (Board, Canvas, Outer & Inner Holes)."""
        from cnc_vector_studio.ui.project_info_dialog import ProjectInfoDialog
        w = self.win
        if getattr(w, "_current_doc", None) is None:
            self._set_cad_status("Open or create a project first to view Project Info & Dimensions.")
            return
        dlg = ProjectInfoDialog(
            get_doc_cb=lambda: w._current_doc,
            apply_changes_cb=self.apply_project_info_changes,
            parent=w,
        )
        dlg.exec()

    def apply_project_info_changes(self, payload: dict) -> bool:
        """Apply board, canvas, and outer/inner vector dimension changes cleanly with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import _combined_bbox_px, _path_bbox_px, resize_paths_mm
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None:
            return False

        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()

        doc.project_name = str(payload.get("project_name", doc.project_name) or doc.project_name)
        doc.stock_width_mm = float(payload["stock_w_mm"])
        doc.stock_height_mm = float(payload["stock_h_mm"])
        doc.stock_thickness_mm = float(payload["stock_th_mm"])

        # Update Canvas W x H with exact physical_height_mm_override so 950.00 mm stays exact 950.00 mm!
        m = max(1e-5, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        cw_mm = float(payload["canvas_w_mm"])
        ch_mm = float(payload["canvas_h_mm"])
        doc.physical_width_mm = cw_mm
        doc.physical_height_mm_override = ch_mm
        doc.canvas_width_px = max(32, int(round(cw_mm / m)))
        doc.canvas_height_px = max(32, int(round(ch_mm / m)))
        # Keep mm_per_px consistent with canvas_width_px -> physical_width_mm
        m = doc.mm_per_px

        new_paths = list(doc.paths or [])
        if new_paths:
            x0, y0, x1, y1 = _combined_bbox_px(new_paths)
            cur_aw = (x1 - x0) * m
            cur_ah = (y1 - y0) * m
            tgt_aw = float(payload["all_w_mm"])
            tgt_ah = float(payload["all_h_mm"])
            if abs(tgt_aw - cur_aw) > 0.02 or abs(tgt_ah - cur_ah) > 0.02:
                new_paths = resize_paths_mm(
                    new_paths, target_w_mm=tgt_aw, target_h_mm=tgt_ah, mm_per_px=m,
                    keep_aspect=bool(payload.get("lock_aspect", True)),
                )

            if bool(payload.get("scale_outer_only", False)) and new_paths:
                ox0, oy0, ox1, oy1 = _path_bbox_px(new_paths[0])
                cur_ow, cur_oh = (ox1 - ox0) * m, (oy1 - oy0) * m
                tgt_ow, tgt_oh = float(payload["outer_w_mm"]), float(payload["outer_h_mm"])
                if abs(tgt_ow - cur_ow) > 0.02 or abs(tgt_oh - cur_oh) > 0.02:
                    scaled_outer = resize_paths_mm(
                        [new_paths[0]], target_w_mm=tgt_ow, target_h_mm=tgt_oh, mm_per_px=m,
                        keep_aspect=bool(payload.get("lock_aspect", True)),
                    )
                    if scaled_outer:
                        new_paths[0] = scaled_outer[0]

            h_pct = float(payload.get("holes_scale_pct", 100.0) or 100.0)
            if abs(h_pct - 100.0) > 0.05 and len(new_paths) > 1:
                fac = h_pct / 100.0
                for idx_h in range(1, len(new_paths)):
                    hx0, hy0, hx1, hy1 = _path_bbox_px(new_paths[idx_h])
                    hw_mm = max(0.2, (hx1 - hx0) * m * fac)
                    hh_mm = max(0.2, (hy1 - hy0) * m * fac)
                    sc_h = resize_paths_mm([new_paths[idx_h]], target_w_mm=hw_mm, target_h_mm=hh_mm, mm_per_px=m, keep_aspect=True)
                    if sc_h:
                        new_paths[idx_h] = sc_h[0]

        w._apply_paths(new_paths, refresh_view=True)
        if bool(payload.get("center_on_canvas", True)) and new_paths:
            if hasattr(w, "vector_view"):
                w.vector_view._selected_path_ids = [p.path_id for p in new_paths]
                w.vector_view._selected_idx = 0
            self.run_cad_align("center_job")
        if hasattr(w, "_sync_all_views_from_project_model"):
            w._sync_all_views_from_project_model()
        if hasattr(w, "_update_window_title"):
            w._update_window_title()
        self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(
            f"Updated Project Info: Canvas {cw_mm:.1f}×{ch_mm:.1f} mm · Stock {doc.stock_width_mm:.1f}×{doc.stock_height_mm:.1f}×{doc.stock_thickness_mm:.1f} mm."
        )
        return True

    def _on_3d_vector_boundary_created(self, rec: Any) -> None:
        """Add the 1-click 3D Component Vector Boundary (#14) to the 2D document and select it."""
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or rec is None:
            return
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths) + [rec]
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [rec.path_id]
            w.vector_view._selected_idx = len(new_paths) - 1
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self._set_cad_status("Added 3D Component Vector Boundary to 2D canvas (ready for Selected-Vector 3D machining).")

    def _on_inspector_convert_text_to_vectors(self) -> bool:
        """Convert selected Editable Text into plain vector curves (clears text_meta) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import convert_text_to_vectors
        w = self.win
        doc = getattr(w, "_current_doc", None)
        idxs = self._selected_cad_path_indices()
        if doc is None or not idxs:
            return False
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i in idxs:
            new_paths[i] = convert_text_to_vectors(new_paths[i])
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [new_paths[i].path_id for i in idxs]
            w.vector_view._rebuild_scene()
        self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status("Converted text to plain vector curves (now editable per-node). Undo/Redo ready.")
        return True

    def _open_cad_nest_dialog(self) -> None:
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            self._set_cad_status("Add 2+ shapes before running True-Shape Nesting.")
            return
        dlg = QDialog(w)
        dlg.setWindowTitle("True-Shape Nesting (Pack Parts on Sheet)")
        form = QFormLayout(dlg)
        sp_gap = QDoubleSpinBox()
        sp_gap.setRange(1.0, 50.0)
        sp_gap.setValue(8.0)
        sp_gap.setSuffix(" mm")
        sp_mar = QDoubleSpinBox()
        sp_mar.setRange(0.0, 100.0)
        sp_mar.setValue(10.0)
        sp_mar.setSuffix(" mm")
        chk_rot = QCheckBox("Allow 90° Rotation for tighter packing")
        chk_rot.setChecked(True)
        form.addRow("Part Gap (Tool Clearance):", sp_gap)
        form.addRow("Sheet Edge Margin:", sp_mar)
        form.addRow("", chk_rot)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.run_cad_nest(gap_mm=float(sp_gap.value()), margin_mm=float(sp_mar.value()), allow_rotation_90=chk_rot.isChecked())

    def run_cad_nest(self, *, gap_mm: float = 8.0, margin_mm: float = 10.0, allow_rotation_90: bool = True) -> dict:
        """Run True-Shape Nesting on selected vectors (or all document vectors) with Undo/Redo."""
        from cnc_vector_studio.vector.cad_ops import nest_paths_on_sheet
        w = self.win
        doc = getattr(w, "_current_doc", None)
        if doc is None or not getattr(doc, "paths", None):
            return {"placed": 0, "unplaced": 0, "summary": "No vectors."}
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        sw = float(getattr(doc, "physical_width_mm", 300.0) or 300.0)
        sh = float(getattr(doc, "physical_height_mm", 300.0) or 300.0)
        idxs = self._selected_cad_path_indices()
        target_idxs = idxs if len(idxs) >= 2 else list(range(len(doc.paths)))
        target_paths = [doc.paths[i] for i in target_idxs]
        nested, info = nest_paths_on_sheet(
            target_paths,
            sheet_w_mm=sw,
            sheet_h_mm=sh,
            mm_per_px=m,
            gap_mm=gap_mm,
            margin_mm=margin_mm,
            allow_rotation_90=allow_rotation_90,
        )
        if hasattr(w, "_undo_stack"):
            w._undo_stack.append(list(doc.paths))
            if hasattr(w, "_redo_stack"):
                w._redo_stack.clear()
        new_paths = list(doc.paths)
        for i, np_rec in zip(target_idxs, nested):
            new_paths[i] = np_rec
        w._apply_paths(new_paths, refresh_view=True)
        if hasattr(w, "vector_view"):
            w.vector_view._selected_path_ids = [new_paths[i].path_id for i in target_idxs]
            w.vector_view._rebuild_scene()
        self._on_layers_changed()
        self.layers_levels_panel.refresh()
        self.vector_properties_panel.refresh_from_selection()
        self._set_cad_status(info["summary"])
        return info

    def _on_create_3d_component_from_preview(
        self,
        png_path: str,
        width_mm: float,
        height_mm: float,
        max_z_mm: float,
        face: str,
    ) -> None:
        """Receive a 16-bit heightmap baked from Toolpath Preview and add it to 3D Assembly."""
        if hasattr(self, "component_assembly_panel"):
            self.component_assembly_panel.add_component_from_preview_png(
                png_path, width_mm, height_mm, max_z_mm, face=face
            )
            self.switch_view("assembly")
            if hasattr(self.win, "statusBar") and self.win.statusBar() is not None:
                self.win.statusBar().showMessage(
                    f"Created 3D Component from {face.upper()} Toolpath Preview ({width_mm:.0f} × {height_mm:.0f} mm, Z={max_z_mm:.2f} mm).",
                    6000,
                )

    def _on_setup_configuration_changed(self) -> None:
        """Propagate Setup edits immediately to 2D/3D views, status bar, measurements, levels, and Toolpaths."""
        w = self.win
        if w._session is not None and w._session.doc is not None:
            w._current_doc = w._session.doc
        if hasattr(w, "_sync_all_views_from_project_model"):
            w._sync_all_views_from_project_model()
        if hasattr(self, "toolpaths_studio_panel"):
            self.toolpaths_studio_panel.refresh()
        if hasattr(self, "toolpath_preview_panel"):
            self.toolpath_preview_panel.refresh()
        self.layers_levels_panel.refresh()
        self._update_status_and_badges()

    def sync_from_project(self) -> None:
        """Sync Left panel, Canvas Background, 2D Layer visibility/lock, Toolpaths Studio, and Face/Level badges."""
        if getattr(self, "_syncing_from_project", False):
            return
        self._syncing_from_project = True
        try:
            setup = self._get_setup()
            if setup is not None:
                self.set_canvas_background_mode(setup.canvas_bg_mode, setup.canvas_bg_custom_hex, persist=False)
            self._sync_2d_layer_states()
            self.layers_levels_panel.refresh()
            if hasattr(self, "toolpaths_studio_panel"):
                self.toolpaths_studio_panel.refresh()
            if hasattr(self, "relief_regions_panel"):
                self.relief_regions_panel.load_from_doc()
            if hasattr(self, "component_assembly_panel"):
                self.component_assembly_panel.load_from_doc()
            if hasattr(self.win, "two_sided_setup_panel"):
                self.win.two_sided_setup_panel.refresh_from_session()
            self._update_status_and_badges()
        finally:
            self._syncing_from_project = False

    def _update_status_and_badges(self) -> None:
        w = self.win
        lv = self.layers_levels_panel.active_level_for_face(self._active_face)
        lv_txt = f"[{lv.face.upper()}] {lv.name}" if lv else f"[{self._active_face.upper()}]"
        self.lbl_3d_sync_badge.setText(f"{self._active_face.upper()} FACE · {lv_txt}")
        if hasattr(w, "lbl_stage_context"):
            w.lbl_stage_context.setText(f"Face: {self._active_face.capitalize()} · Level: {lv_txt}")
