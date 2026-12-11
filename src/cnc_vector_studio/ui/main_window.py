"""Main application window for CNC Vector Studio (Pro Workflow)."""

from __future__ import annotations

import base64
import math
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QProcess, QRect, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QColor,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.ai.gemini_helper import build_geometry_context
from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PrepSettings,
    TraceSettings,
    VectorDocument,
)
from cnc_vector_studio.domain.presets import (
    PRESETS,
    PROJECT_PRESETS,
    load_project_defaults,
    save_project_defaults,
)
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.exporting.extra_exporters import (
    export_eps_atomic,
    export_pdf_atomic,
    export_png_atomic,
)
from cnc_vector_studio.exporting.svg_exporter import ExportError, export_svg_atomic
from cnc_vector_studio.geometry.cnc_analysis import (
    analyze_cnc_geometry,
    close_open_contours,
    coarsen_rectangular_grids,
    regularize_cnc_shapes,
    remove_duplicate_paths,
    remove_tiny_paths,
    simplify_all_paths,
)
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import (
    _subpath_anchor_points,
    align_paths_in_canvas,
    compute_artwork_bounds,
    compute_stats,
    scale_and_recenter_document,
    subpath_bbox,
    subpath_signed_area,
    suggest_shapes_for_subpath,
    transform_paths,
)
from cnc_vector_studio.geometry.svg_parser import load_svg_file, normalize_paths_to_canvas
from cnc_vector_studio.imaging.loader import (
    ImageLoadError,
    LoadedImageInfo,
    SUPPORTED_EXTENSIONS,
    load_and_normalize_image,
)
from cnc_vector_studio.jobs.worker import TraceJobRunner
from cnc_vector_studio.projects.archive import (
    ProjectArchiveError,
    load_project_archive,
    save_project_archive,
)
from cnc_vector_studio.ui.batch_dialog import BatchConvertDialog
from cnc_vector_studio.ui.canvas_views import RasterPreviewView, VectorPreviewView
from cnc_vector_studio.ui.gemini_sidebar import GeminiSidebarDock
from cnc_vector_studio.ui.themes import THEMES, generate_qss

APP_DEFAULT_THEME = "light_cad"


class _ResponsiveFlowLayout(QLayout):
    """Responsive toolbar flow layout that wraps onto clean rows when splitters narrow the pane."""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 6, v_spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self._h_space = h_spacing
        self._v_space = v_spacing

    def addWidget(self, w: QWidget, stretch: int = 0) -> None:  # type: ignore[override]
        super().addWidget(w)

    def addStretch(self, _stretch: int = 0) -> None:
        pass

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(120, width), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return QSize(480, self.heightForWidth(860))

    def minimumSize(self) -> QSize:
        return QSize(160, 32)

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        x = rect.x()
        y = rect.y()
        line_h = 0
        right_edge = rect.right()
        for item in self._items:
            wid = item.widget()
            if wid is not None and wid.isHidden():
                continue
            hint = item.sizeHint()
            iw = min(max(24, hint.width()), max(80, rect.width()))
            ih = max(24, hint.height())
            if x > rect.x() and (x + iw) > right_edge + 1:
                x = rect.x()
                y += line_h + self._v_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(iw, ih)))
            x += iw + self._h_space
            line_h = max(line_h, ih)
        return (y + line_h - rect.y()) if self._items else 0


from cnc_vector_studio.ui.main_window_relief_ext import MainWindowReliefMixin


class MainWindow(QMainWindow, MainWindowReliefMixin):
    """Main window: Open/Project -> Prep/Presets -> Trace -> Edit/Clean -> Export."""

    def __init__(self) -> None:
        super().__init__()
        from cnc_vector_studio import __version__ as _app_ver
        self.setWindowTitle(f"CNC Vector Studio v{_app_ver} (v14)")
        self.setMinimumSize(960, 640)
        self.setAcceptDrops(True)

        self._settings = QSettings("CNCVectorStudio", "UI")
        self._current_theme_id = APP_DEFAULT_THEME

        self._work_dir = Path(tempfile.mkdtemp(prefix="cnc_vector_studio_"))
        self._current_project_path: Path | None = None
        self._image_info: LoadedImageInfo | None = None
        self._current_doc: VectorDocument | None = None
        self._raw_paths: list[PathRecord] = []
        self._undo_stack: list[list[PathRecord]] = []
        self._redo_stack: list[list[PathRecord]] = []
        self._stale_result: bool = False
        self._exported_current: bool = False
        self._quick_layer_mode = "both"
        self._syncing_ui: bool = False

        self._runner = TraceJobRunner()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(50)
        self._poll_timer.timeout.connect(self._on_poll_worker)

        self._session = ProjectSession(self._work_dir, allowed_roots=[Path("/")])
        self._candidate_preview_sp = None
        self._last_candidate_deviation: float | None = None
        self._shape_suggestions: list[dict] = []
        self._cumulative_rotation_deg: float = 0.0
        self._saved_raster_split_ratio: float = 0.38
        self._sculpt_slider_base_paths: list[PathRecord] | None = None
        self._suppress_sculpt_signals: bool = False

        self._build_ui()
        self._setup_native_menu_bar()
        self._init_theme()
        self._apply_preset("Ethiopian Cross — Clean")
        self._update_controls_state()
        self._restore_layout_state()
        self._update_empty_state()
        self._ensure_workspace_redesign()

        screen = QApplication.primaryScreen()
        if screen:
            self.setGeometry(screen.availableGeometry())
        self.showMaximized()

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("centralWidget")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------------------------------------------------------------
        # 1. Compact Main Toolbar (40-44 px high)
        # ---------------------------------------------------------------------
        header_frame = QFrame()
        header_frame.setObjectName("main_toolbar_frame")
        header_frame.setMinimumWidth(260)
        header_layout = _ResponsiveFlowLayout(header_frame, h_spacing=8, v_spacing=5)
        header_frame.setContentsMargins(16, 6, 16, 6)

        lbl_logo = QLabel("CNC Vector Studio")
        lbl_logo.setObjectName("app_wordmark")
        header_layout.addWidget(lbl_logo)

        # Primary Frequent Actions on Toolbar: Open · Save · Undo · Redo · Trace · Fit View · AI Assistant
        self.btn_open_menu = QPushButton("Open ▾")
        self.btn_open_menu.setObjectName("btn_open_menu")
        self.btn_open_menu.setToolTip("Open project (.cncvector), SVG, DXF, or image file (Cmd+O / Ctrl+O)")
        open_sub_menu = QMenu(self)
        act_o_proj = QAction("📂 Project Archive (.cncvector)...", self)
        act_o_proj.triggered.connect(self._on_open_project)
        act_o_svg = QAction("📐 SVG Vector File...", self)
        act_o_svg.triggered.connect(self._on_open_svg_clicked)
        act_o_dxf = QAction("📏 DXF CAD File (mm)...", self)
        act_o_dxf.triggered.connect(self._on_open_dxf_clicked)
        act_o_img = QAction("🖼️ Open Raster Image as New Reference (Replaces Project)...", self)
        act_o_img.triggered.connect(self._on_open_clicked)
        act_o_r01 = QAction("⭐ Load MASTER R01 Working Copy (Untouched Source)", self)
        act_o_r01.triggered.connect(self._on_load_r01_master_working_copy)
        open_sub_menu.addActions([act_o_proj, act_o_svg, act_o_dxf, act_o_img, act_o_r01])
        self.btn_open_menu.setMenu(open_sub_menu)
        header_layout.addWidget(self.btn_open_menu)

        self.btn_save_proj = QPushButton("Save")
        self.btn_save_proj.setObjectName("btn_save_proj")
        self.btn_save_proj.setToolTip("Save project archive (.cncvector) (Cmd+S / Ctrl+S)")
        self.btn_save_proj.clicked.connect(self._on_save_project)
        header_layout.addWidget(self.btn_save_proj)

        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setToolTip("Undo last action (Cmd+Z / Ctrl+Z)")
        self.btn_undo.clicked.connect(self._on_undo)
        header_layout.addWidget(self.btn_undo)

        self.btn_redo = QPushButton("Redo")
        self.btn_redo.setToolTip("Redo previously undone action (Cmd+Shift+Z / Ctrl+Y)")
        self.btn_redo.clicked.connect(self._on_redo)
        header_layout.addWidget(self.btn_redo)

        # Separator line
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.VLine)
        sep1.setFrameShadow(QFrame.Shadow.Sunken)
        header_layout.addWidget(sep1)

        self.btn_trace = QPushButton("Trace image")
        self.btn_trace.setObjectName("btn_trace")
        self.btn_trace.setToolTip("Trace loaded raster image into clean vector paths.")
        self.btn_trace.clicked.connect(self._on_trace_clicked)
        header_layout.addWidget(self.btn_trace)

        self.btn_relief_from_image = QPushButton("Create 3D Relief from Image")
        self.btn_relief_from_image.setObjectName("btn_relief_from_image")
        self.btn_relief_from_image.setStyleSheet("font-weight: bold; background-color: #4f46e5; color: #ffffff;")
        self.btn_relief_from_image.setToolTip("Synthesize continuous organic 3D depth from imported photo/illustration without spurious through-holes.")
        self.btn_relief_from_image.clicked.connect(self._on_create_relief_from_image_clicked)
        header_layout.addWidget(self.btn_relief_from_image)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.btn_cancel.setVisible(False)
        header_layout.addWidget(self.btn_cancel)

        self.btn_fit_canvas = QPushButton("Resize to Canvas")
        self.btn_fit_canvas.setToolTip("Physically resizes & centers artwork inside the active Canvas with margin — changes physical mm dimensions (Cmd+Shift+F)")
        self.btn_fit_canvas.clicked.connect(self._on_fit_to_canvas)
        header_layout.addWidget(self.btn_fit_canvas)

        self.btn_fit = QPushButton("Zoom to Fit")
        self.btn_fit.setToolTip("Screen zoom only — fits the view to the window without changing physical mm dimensions (Cmd+0 / Ctrl+0)")
        self.btn_fit.clicked.connect(self._on_fit_views)
        header_layout.addWidget(self.btn_fit)

        # Separator line
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.VLine)
        sep2.setFrameShadow(QFrame.Shadow.Sunken)
        header_layout.addWidget(sep2)

        self.btn_gemini = QPushButton("Assistant")
        self.btn_gemini.setObjectName("btn_gemini")
        self.btn_gemini.setCheckable(True)
        self.btn_gemini.setChecked(False)
        self.btn_gemini.setToolTip("Toggle AI Engineering Assistant panel (Cmd+J / Ctrl+J)")
        self.btn_gemini.clicked.connect(self._on_toggle_ai_dock)
        header_layout.addWidget(self.btn_gemini)

        header_layout.addStretch(1)

        # Theme Selector
        self.combo_theme = QComboBox()
        self.combo_theme.setToolTip("Select UI color theme")
        self.combo_theme.addItems(["Light", "Dark", "Blueprint"])
        self.combo_theme.setFixedWidth(104)
        self.combo_theme.currentIndexChanged.connect(self._on_theme_changed)
        header_layout.addWidget(self.combo_theme)

        # Inspector Toggle Button
        self.btn_toggle_sidebar = QPushButton("Inspector")
        self.btn_toggle_sidebar.setObjectName("btn_toggle_sidebar")
        self.btn_toggle_sidebar.setCheckable(True)
        self.btn_toggle_sidebar.setChecked(True)
        self.btn_toggle_sidebar.setToolTip("Toggle Right Inspector Panel (Cmd+B / Ctrl+B / F4)")
        self.btn_toggle_sidebar.clicked.connect(self._on_toggle_inspector_dock)
        header_layout.addWidget(self.btn_toggle_sidebar)

        root.addWidget(header_frame)

        # Compact 5-Stage Workflow Stepper Bar (fits cleanly on 13-inch MacBook Air with zero clipping)
        stage_bar = QFrame()
        stage_bar.setObjectName("workflow_stage_bar")
        stage_bar.setStyleSheet(
            "QFrame#workflow_stage_bar { background-color: #f8fafc; border-bottom: 1px solid #cbd5e1; }"
        )
        stage_lay = QVBoxLayout(stage_bar)
        stage_lay.setContentsMargins(8, 3, 8, 3)
        stage_lay.setSpacing(2)
        stage_row = QHBoxLayout()
        stage_row.setSpacing(4)
        self._stage_buttons: dict[str, QPushButton] = {}
        for st_key, st_label in (
            ("artwork", "1. Artwork"),
            ("relief", "2. Relief"),
            ("setup", "2B. Setup"),
            ("toolpaths", "3. Toolpaths"),
            ("simulate", "4. Simulate"),
            ("export", "5. Export"),
        ):
            b_st = QPushButton(st_label)
            b_st.setStyleSheet("font-size: 11px; padding: 3px 8px; border-radius: 4px;")
            b_st.setMinimumWidth(78)
            b_st.clicked.connect(lambda _chk=False, k=st_key: self._on_desktop_select_stage(k))
            self._stage_buttons[st_key] = b_st
            stage_row.addWidget(b_st)
        stage_row.addStretch(1)
        self.btn_stage_next = QPushButton("Next: 2. Relief →")
        self.btn_stage_next.setStyleSheet(
            "font-size: 11px; font-weight: bold; padding: 3px 10px; border-radius: 4px; background-color: #0f766e; color: #ffffff;"
        )
        self.btn_stage_next.clicked.connect(self._on_desktop_stage_next_clicked)
        stage_row.addWidget(self.btn_stage_next)
        stage_lay.addLayout(stage_row)
        self.lbl_stage_context = QLabel("Project: Ready · Face: Front · Units: mm · Post: Mach3 · Sim: Pending")
        self.lbl_stage_context.setStyleSheet("font-size: 10px; color: #334155; font-weight: bold;")
        stage_lay.addWidget(self.lbl_stage_context)
        self._desktop_active_stage = "artwork"
        root.addWidget(stage_bar)

        # Backward compatibility aliases and non-displayed buttons required by legacy tests
        self.btn_file_menu = self.btn_open_menu
        self.btn_project_menu = self.btn_open_menu
        self.btn_new_proj = QPushButton("New Project")
        self.btn_new_proj.clicked.connect(self._on_new_project_clicked)
        self.btn_import_into = QPushButton("Import")
        import_sub_menu = QMenu(self)
        act_imp_relief = QAction("Import as Relief Source / Raster Only (No Tracing)...", self)
        act_imp_relief.triggered.connect(self._on_import_relief_source_clicked)
        act_imp_trace = QAction("Import && Trace Artwork (SVG / DXF / Photo)...", self)
        act_imp_trace.triggered.connect(self._on_import_into_clicked)
        import_sub_menu.addActions([act_imp_relief, act_imp_trace])
        self.btn_import_into.setMenu(import_sub_menu)
        self.btn_open = QPushButton("Open")
        self.btn_open.clicked.connect(self._on_open_clicked)
        self.btn_open_svg = QPushButton("Open SVG")
        self.btn_open_svg.clicked.connect(self._on_open_svg_clicked)
        self.btn_open_dxf = QPushButton("Open DXF")
        self.btn_open_dxf.clicked.connect(self._on_open_dxf_clicked)
        self.btn_open_proj = QPushButton("Open Proj")
        self.btn_open_proj.clicked.connect(self._on_open_project)
        self.btn_batch = QPushButton("Batch")
        self.btn_batch.clicked.connect(self._on_batch_clicked)
        self.btn_open_web = QPushButton("🌐 Web Panel (8765)")
        self.btn_open_web.clicked.connect(self._on_open_web_panel)
        self.btn_reload = QPushButton("Reload")
        self.btn_reload.clicked.connect(self._on_reload_app)
        self.btn_theme_toggle = QPushButton("🌙 Dark")
        self.btn_theme_toggle.clicked.connect(self._on_toggle_theme_mode)
        self.btn_pin_mode = QPushButton("Pin")
        self.btn_pin_mode.setCheckable(True)
        self.btn_pin_mode.toggled.connect(self._on_pin_mode_toggled)
        self.btn_region_mode = QPushButton("Region")
        self.btn_region_mode.setCheckable(True)
        self.btn_region_mode.toggled.connect(self._on_region_mode_toggled)
        self.btn_edit_menu = QPushButton("Edit")
        self.btn_delete_path = QPushButton("Delete")
        self.btn_delete_path.clicked.connect(self._on_delete_path)
        self.btn_revert_raw = QPushButton("Revert")
        self.btn_revert_raw.clicked.connect(self._on_revert_raw)
        self.btn_gen_clean = QPushButton("Gen Clean")
        self.btn_gen_clean.clicked.connect(self._on_generate_clean_layer)
        self.btn_shapes_menu = QPushButton("Shapes")
        self.btn_suggest_shape = QPushButton("Suggest")
        self.btn_suggest_shape.clicked.connect(self._on_suggest_shape_clicked)
        self.btn_clean_shapes = self.btn_shapes_menu
        self.btn_cam_menu = QPushButton("CAM")
        self.btn_export_more = self.btn_cam_menu
        self.btn_export_svg = QPushButton("Export SVG")
        self.btn_export_svg.clicked.connect(self._on_export_svg)
        self.btn_export_dxf = QPushButton("Export DXF")
        self.btn_export_dxf.clicked.connect(self._on_export_dxf)
        self.btn_more_menu = self.btn_cam_menu
        self.btn_transform_menu = QPushButton("Transform")
        self.slider_simplify = QSlider(Qt.Orientation.Horizontal)

        # ---------------------------------------------------------------------
        # 2. Compact Contextual Toolbar Immediately Above Canvas (32-36 px high)
        # ---------------------------------------------------------------------
        ribbon_frame = QFrame()
        ribbon_frame.setObjectName("compact_context_bar")
        ribbon_frame.setMinimumWidth(260)
        ribbon_layout = _ResponsiveFlowLayout(ribbon_frame, h_spacing=8, v_spacing=4)
        ribbon_frame.setContentsMargins(14, 5, 14, 5)

        self.btn_edit_mode = QPushButton("Edit nodes")
        self.btn_edit_mode.setObjectName("btn_edit_mode")
        self.btn_edit_mode.setCheckable(True)
        self.btn_edit_mode.setToolTip("Toggle vector node editing mode (shortcut E)")
        self.btn_edit_mode.toggled.connect(self._on_edit_mode_toggled)
        ribbon_layout.addWidget(self.btn_edit_mode)

        self.btn_sculpt_mode = QPushButton("✨ Sculpt / Bend")
        self.btn_sculpt_mode.setObjectName("btn_sculpt_mode")
        self.btn_sculpt_mode.setCheckable(True)
        self.btn_sculpt_mode.setToolTip(
            "Stretch, squeeze, bend, or brush-pull Cross supporters & arms interactively on canvas (shortcut W)"
        )
        self.btn_sculpt_mode.toggled.connect(self._on_sculpt_mode_toggled)
        ribbon_layout.addWidget(self.btn_sculpt_mode)

        # Dedicated Sculpt & Bend Sub-Bar (placed cleanly above canvas like cam_3d_toolbar — zero crowding!)
        from cnc_vector_studio.geometry.shape_sculpt import SCULPT_REGION_PRESETS

        self.sculpt_tools_widget = QFrame()
        self.sculpt_tools_widget.setObjectName("sculpt_sub_toolbar")
        self.sculpt_tools_widget.setMinimumWidth(0)
        self.sculpt_tools_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        sc_bar = _ResponsiveFlowLayout(self.sculpt_tools_widget, h_spacing=6, v_spacing=4)
        self.sculpt_tools_widget.setContentsMargins(10, 5, 10, 5)

        lbl_sc_tool = QLabel("Select Area:")
        lbl_sc_tool.setObjectName("toolbar_eyebrow")
        self.combo_sculpt_bar_tool = QComboBox()
        for t_id, t_lbl in (
            ("rectangle", "▭ Rectangle"),
            ("lasso", "➰ Lasso"),
            ("contour", "⊙ Contour"),
            ("boundary_segment", "⌒ Bound Seg"),
            ("brush", "🖌️ Brush"),
            ("pin_box", "📌 Pin Area"),
        ):
            self.combo_sculpt_bar_tool.addItem(t_lbl, t_id)
        self.combo_sculpt_bar_tool.currentIndexChanged.connect(self._on_sculpt_bar_tool_changed)

        lbl_sc_zone = QLabel("Preset:")
        lbl_sc_zone.setObjectName("toolbar_eyebrow")
        self.combo_sculpt_bar_zone = QComboBox()
        for pid, plbl in SCULPT_REGION_PRESETS:
            short_lbl = plbl.split(" (")[0] if len(plbl) > 28 else plbl
            self.combo_sculpt_bar_zone.addItem(short_lbl, pid)
        self.combo_sculpt_bar_zone.setToolTip("Preset Cross zone shortcut or Custom Selection")
        self.combo_sculpt_bar_zone.currentIndexChanged.connect(self._on_sculpt_bar_zone_changed)

        btn_use_sel = QPushButton("Use Sel")
        btn_use_sel.setToolTip("Use contour currently selected in Edit Nodes / Inspector")
        btn_use_sel.clicked.connect(lambda: self._on_sculpt_select_action("use_current_selection"))

        btn_inv_sel = QPushButton("Invert")
        btn_inv_sel.clicked.connect(lambda: self._on_sculpt_select_action("invert"))

        btn_clr_sel = QPushButton("Clear")
        btn_clr_sel.clicked.connect(lambda: self._on_sculpt_select_action("clear"))

        self.chk_sculpt_bar_mirror = QCheckBox("🪞 Mirror")
        self.chk_sculpt_bar_mirror.setChecked(False)
        self.chk_sculpt_bar_mirror.setToolTip("Mirror across Cross centerline")
        self.chk_sculpt_bar_mirror.toggled.connect(self._on_sculpt_bar_mirror_toggled)

        btn_sc_bar_apply = QPushButton("✓ Apply")
        btn_sc_bar_apply.setStyleSheet("font-weight: bold; background-color: #059669; color: #ffffff;")
        btn_sc_bar_apply.clicked.connect(self._on_commit_sculpt_sliders)

        btn_sc_bar_cancel = QPushButton("✕ Cancel")
        btn_sc_bar_cancel.clicked.connect(self._on_reset_sculpt_sliders)

        sc_bar.addWidget(lbl_sc_tool)
        sc_bar.addWidget(self.combo_sculpt_bar_tool)
        sc_bar.addWidget(lbl_sc_zone)
        sc_bar.addWidget(self.combo_sculpt_bar_zone)
        sc_bar.addWidget(btn_use_sel)
        sc_bar.addWidget(btn_inv_sel)
        sc_bar.addWidget(btn_clr_sel)
        sc_bar.addWidget(self.chk_sculpt_bar_mirror)
        sc_bar.addWidget(btn_sc_bar_apply)
        sc_bar.addWidget(btn_sc_bar_cancel)
        self.sculpt_tools_widget.setVisible(False)

        # Node editing actions (compact cluster shown when node editing is active)
        self.node_tools_widget = QWidget()
        nt_layout = QHBoxLayout(self.node_tools_widget)
        nt_layout.setContentsMargins(0, 0, 0, 0)
        nt_layout.setSpacing(4)
        self.btn_align_h = QPushButton("Align H")
        self.btn_align_h.setToolTip("Snap selected nodes horizontally (same Y)")
        self.btn_align_h.clicked.connect(self._on_align_h)
        self.btn_align_v = QPushButton("Align V")
        self.btn_align_v.setToolTip("Snap selected nodes vertically (same X)")
        self.btn_align_v.clicked.connect(self._on_align_v)
        self.btn_smooth = QPushButton("Smooth")
        self.btn_smooth.setToolTip("Smooth segment to Bézier curve")
        self.btn_smooth.clicked.connect(self._on_smooth)
        self.btn_straighten = QPushButton("Straighten")
        self.btn_straighten.setToolTip("Straighten selected curve into straight line segment")
        self.btn_straighten.clicked.connect(self._on_straighten)
        nt_layout.addWidget(self.btn_align_h)
        nt_layout.addWidget(self.btn_align_v)
        nt_layout.addWidget(self.btn_smooth)
        nt_layout.addWidget(self.btn_straighten)
        self.btn_align_menu = QPushButton("Align Nodes ▾")
        self.node_tools_widget.setVisible(False)
        ribbon_layout.addWidget(self.node_tools_widget)

        # Separator line
        r_sep1 = QFrame()
        r_sep1.setFrameShape(QFrame.Shape.VLine)
        r_sep1.setFrameShadow(QFrame.Shadow.Sunken)
        ribbon_layout.addWidget(r_sep1)

        # View Mode & Canvas View Options
        self.combo_workspace = QComboBox()
        self.combo_workspace.addItems([
            "Final artwork",
            "Original reference",
            "Compare overlay",
        ])
        self.combo_workspace.setToolTip("Switch display layer between CNC Perfected, Original, or Overlay")
        self.combo_workspace.currentIndexChanged.connect(self._on_workspace_view_changed)
        ribbon_layout.addWidget(self.combo_workspace)

        self.chk_highlight = QCheckBox("Highlights")
        self.chk_highlight.setChecked(True)
        self.chk_highlight.setToolTip("Highlight modified shapes on canvas")
        self.chk_highlight.toggled.connect(self._on_highlight_toggled)
        ribbon_layout.addWidget(self.chk_highlight)

        self.chk_wireframe = QCheckBox("Wireframe")
        self.chk_wireframe.setToolTip("Show vector outlines only")
        self.chk_wireframe.toggled.connect(self._on_wireframe_toggled)
        ribbon_layout.addWidget(self.chk_wireframe)

        self.btn_toggle_raster = QPushButton("Raster View")
        self.btn_toggle_raster.setCheckable(True)
        self.btn_toggle_raster.setChecked(False)
        self.btn_toggle_raster.setToolTip("Toggle side-by-side Original & Prepared photo panel without altering geometry")
        self.btn_toggle_raster.toggled.connect(self._on_raster_toggle_clicked)
        ribbon_layout.addWidget(self.btn_toggle_raster)

        self.btn_review_trace = QPushButton("Review Trace")
        self.btn_review_trace.setStyleSheet("font-size: 11px; font-weight: bold; padding: 4px 9px; background-color: #0284c7; color: #ffffff; border-radius: 4px;")
        self.btn_review_trace.setToolTip("Open side-by-side Original photo + Traced overlay, check openings, and run Artwork Check")
        self.btn_review_trace.clicked.connect(lambda: self._on_desktop_review_trace_clicked(open_raster=True))
        ribbon_layout.addWidget(self.btn_review_trace)

        # Separator line
        r_sep2 = QFrame()
        r_sep2.setFrameShape(QFrame.Shape.VLine)
        r_sep2.setFrameShadow(QFrame.Shadow.Sunken)
        ribbon_layout.addWidget(r_sep2)

        # Compact Quick Layer Filter
        self.btn_layer_both = QPushButton("Both")
        self.btn_layer_both.setObjectName("btn_layer_both")
        self.btn_layer_both.setCheckable(True)
        self.btn_layer_both.setChecked(True)
        self.btn_layer_both.setToolTip("Show and enable both Through-Cuts and Shallow Engraving layers.")
        self.btn_layer_both.clicked.connect(lambda: self._on_quick_layer_filter("both"))

        self.btn_layer_cut = QPushButton("Cut")
        self.btn_layer_cut.setObjectName("btn_layer_cut")
        self.btn_layer_cut.setCheckable(True)
        self.btn_layer_cut.setToolTip("Filter view to only Through-Cuts layer.")
        self.btn_layer_cut.clicked.connect(lambda: self._on_quick_layer_filter("cut"))

        self.btn_layer_engrave = QPushButton("Engrave")
        self.btn_layer_engrave.setObjectName("btn_layer_engrave")
        self.btn_layer_engrave.setCheckable(True)
        self.btn_layer_engrave.setToolTip("Filter view to only Shallow Engraving layer.")
        self.btn_layer_engrave.clicked.connect(lambda: self._on_quick_layer_filter("engrave"))

        layer_label = QLabel("LAYERS")
        layer_label.setObjectName("toolbar_eyebrow")
        ribbon_layout.addWidget(layer_label)
        ribbon_layout.addWidget(self.btn_layer_both)
        ribbon_layout.addWidget(self.btn_layer_cut)
        ribbon_layout.addWidget(self.btn_layer_engrave)

        r_sep3 = QFrame()
        r_sep3.setFrameShape(QFrame.Shape.VLine)
        r_sep3.setFrameShadow(QFrame.Shadow.Sunken)
        ribbon_layout.addWidget(r_sep3)

        self.btn_toggle_3d = QPushButton("🧊 3D")
        self.btn_toggle_3d.setObjectName("btn_toggle_3d")
        self.btn_toggle_3d.setCheckable(True)
        self.btn_toggle_3d.setChecked(False)
        self.btn_toggle_3d.setToolTip("Toggle between 2D Vector Canvas and interactive 3D CAM Model & Color Preview")
        self.btn_toggle_3d.toggled.connect(self._on_toggle_3d_preview)
        ribbon_layout.addWidget(self.btn_toggle_3d)

        ribbon_layout.addStretch(1)

        # Zoom Controls
        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setFixedWidth(34)
        self.btn_zoom_out.clicked.connect(self._on_zoom_out)

        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setFixedWidth(34)
        self.btn_zoom_in.clicked.connect(self._on_zoom_in)

        self.btn_fit_context = QPushButton("Fit View")
        self.btn_fit_context.clicked.connect(self._on_fit_views)

        ribbon_layout.addWidget(self.btn_zoom_out)
        ribbon_layout.addWidget(self.btn_zoom_in)
        self.btn_fit_context.setVisible(False)  # Fit View is already in the primary toolbar.

        root.addWidget(ribbon_frame)

        # ---------------------------------------------------------------------
        # 3. Canvas Workspace with Empty State Overlay
        # ---------------------------------------------------------------------
        self.preview_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.left_tabs = QTabWidget()
        self.original_view = RasterPreviewView()
        self.prepared_view = RasterPreviewView()
        self.left_tabs.addTab(self.original_view, "Original")
        self.left_tabs.addTab(self.prepared_view, "Prepared")
        self.left_tabs.setVisible(False)

        self.vector_view = VectorPreviewView()
        self.vector_view.selection_changed.connect(self._on_vector_selection_changed)
        self.vector_view.node_selection_changed.connect(self._on_node_selection_changed)
        self.vector_view.pin_placed.connect(self._on_pin_placed)
        self.vector_view.region_selected.connect(self._on_region_selected)
        self.vector_view.paths_committed.connect(self._on_paths_committed)
        self.vector_view.cursor_moved.connect(self._on_canvas_cursor_moved)
        self.vector_view.sculpt_live_changed.connect(self._on_canvas_sculpt_live_changed)
        self.vector_view.canvas_clicked_px.connect(self._on_desktop_2d_canvas_clicked_for_review)

        vector_container = QWidget()
        vector_container.setMinimumWidth(260)
        v_layout = QVBoxLayout(vector_container)
        v_layout.setContentsMargins(0, 0, 0, 0)
        v_layout.setSpacing(0)

        # 3D CAM Material, Color & Depth Bar (Shown ONLY when 3D Preview is active — 0 clutter in 2D!)
        from cnc_vector_studio.ui.cam_preview_3d import (
            BACKDROP_PRESETS,
            ENGRAVE_FILL_PRESETS,
            FINISH_PRESETS,
            SIM_STAGE_PRESETS,
            WOOD_PRESETS,
            Cam3DPreviewWidget,
        )

        self.cam_3d_toolbar = QFrame()
        self.cam_3d_toolbar.setObjectName("cam_3d_toolbar")
        self.cam_3d_toolbar.setMinimumWidth(0)
        self.cam_3d_toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        bar3d_outer = QVBoxLayout(self.cam_3d_toolbar)
        bar3d_outer.setContentsMargins(10, 5, 10, 5)
        bar3d_outer.setSpacing(5)

        bar3d_r1 = _ResponsiveFlowLayout(h_spacing=6, v_spacing=4)
        bar3d_r2 = _ResponsiveFlowLayout(h_spacing=8, v_spacing=4)

        lbl_wood = QLabel("Wood:")
        lbl_wood.setObjectName("toolbar_eyebrow")
        self.combo_3d_wood = QComboBox()
        self.combo_3d_wood.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_3d_wood.setMinimumContentsLength(9)
        for wp in WOOD_PRESETS:
            self.combo_3d_wood.addItem(wp.name, wp.preset_id)
        self.combo_3d_wood.addItem("Custom Wood Color...", "custom")
        self.combo_3d_wood.currentIndexChanged.connect(self._on_3d_wood_changed)

        self.btn_3d_wood_color = QPushButton("Color")
        self.btn_3d_wood_color.setToolTip("Pick any custom board / wood color")
        self.btn_3d_wood_color.clicked.connect(self._on_pick_custom_wood_color)

        lbl_finish = QLabel("Finish:")
        lbl_finish.setObjectName("toolbar_eyebrow")
        self.combo_3d_finish = QComboBox()
        self.combo_3d_finish.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_3d_finish.setMinimumContentsLength(10)
        for fp in FINISH_PRESETS:
            self.combo_3d_finish.addItem(fp.name, fp.finish_id)
        idx_satin = self.combo_3d_finish.findData("satin_varnish")
        if idx_satin >= 0:
            self.combo_3d_finish.setCurrentIndex(idx_satin)
        self.combo_3d_finish.setToolTip("Compare Raw Sanded wood vs Hand-Rubbed Oil/Beeswax, Satin Varnish, or High-Gloss Polish")
        self.combo_3d_finish.currentIndexChanged.connect(self._on_3d_finish_changed)

        lbl_fill = QLabel("Fill:")
        lbl_fill.setObjectName("toolbar_eyebrow")
        self.combo_3d_fill = QComboBox()
        self.combo_3d_fill.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_3d_fill.setMinimumContentsLength(9)
        for fid, fname, _ in ENGRAVE_FILL_PRESETS:
            self.combo_3d_fill.addItem(fname, fid)
        self.combo_3d_fill.addItem("Custom Fill Color...", "custom")
        self.combo_3d_fill.currentIndexChanged.connect(self._on_3d_fill_changed)

        self.btn_3d_fill_color = QPushButton("Color")
        self.btn_3d_fill_color.setToolTip("Pick any custom paint / epoxy infill color for engraving")
        self.btn_3d_fill_color.clicked.connect(self._on_pick_custom_fill_color)

        bar3d_r1.addWidget(lbl_wood)
        bar3d_r1.addWidget(self.combo_3d_wood, 1)
        bar3d_r1.addWidget(self.btn_3d_wood_color)
        bar3d_r1.addWidget(lbl_finish)
        bar3d_r1.addWidget(self.combo_3d_finish, 1)
        bar3d_r1.addWidget(lbl_fill)
        bar3d_r1.addWidget(self.combo_3d_fill, 1)
        bar3d_r1.addWidget(self.btn_3d_fill_color)

        self.chk_3d_remove_scrap = QCheckBox("Remove Scrap")
        self.chk_3d_remove_scrap.setChecked(True)
        self.chk_3d_remove_scrap.setMinimumWidth(104)
        self.chk_3d_remove_scrap.setToolTip("Checked = Finished free-standing 3D Cross.\nUnchecked = Full timber plank showing kerf slots & 3D hold-down tabs.")
        self.chk_3d_remove_scrap.toggled.connect(self._on_3d_remove_scrap_toggled)

        self.chk_3d_clamps = QCheckBox("Clamps & G54")
        self.chk_3d_clamps.setChecked(False)
        self.chk_3d_clamps.setMinimumWidth(104)
        self.chk_3d_clamps.setToolTip("Show 4 perimeter router hold-down clamps (with collision check), G54 (0,0,Z0) touch-off datum, and Do-Not-Flip orientation arrow")
        self.chk_3d_clamps.toggled.connect(self._on_3d_clamps_toggled)

        self.chk_3d_toolpaths = QCheckBox("Toolpaths")
        self.chk_3d_toolpaths.setChecked(False)
        self.chk_3d_toolpaths.setMinimumWidth(80)
        self.chk_3d_toolpaths.setToolTip("Overlay generated 3D G-code cutting and rapid trajectories")
        self.chk_3d_toolpaths.toggled.connect(self._on_3d_toolpaths_toggled)

        self.combo_3d_stage = QComboBox()
        self.combo_3d_stage.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_3d_stage.setMinimumContentsLength(10)
        for st_id, st_name in SIM_STAGE_PRESETS:
            self.combo_3d_stage.addItem(st_name, st_id)
        self.combo_3d_stage.setToolTip("Step through Split-Operator machining stages (Engraved -> Holes Cut [Op 1 Done] -> On Bed + Tabs -> Final Part)")
        self.combo_3d_stage.currentIndexChanged.connect(self._on_3d_stage_changed)

        self.combo_3d_backdrop = QComboBox()
        self.combo_3d_backdrop.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_3d_backdrop.setMinimumContentsLength(8)
        for bid, bname, _, _ in BACKDROP_PRESETS:
            self.combo_3d_backdrop.addItem(bname, bid)
        self.combo_3d_backdrop.setToolTip("Studio background or Transparent PNG export mode")
        self.combo_3d_backdrop.currentIndexChanged.connect(self._on_3d_backdrop_changed)

        self.combo_3d_zscale = QComboBox()
        self.combo_3d_zscale.addItem("1× True Depth", 1.0)
        self.combo_3d_zscale.addItem("2× Depth Boost", 2.0)
        self.combo_3d_zscale.addItem("3× Depth Boost", 3.0)
        self.combo_3d_zscale.setToolTip("1× shows exact 1:1 physical mm/cm thickness; 2×/3× exaggerates shallow relief details")
        self.combo_3d_zscale.currentIndexChanged.connect(self._on_3d_zscale_changed)

        btn_v_iso = QPushButton("Iso 3D")
        btn_v_iso.setToolTip("Standard 3D isometric angle")
        btn_v_iso.clicked.connect(lambda: self.cam_3d_view.set_camera_preset("iso"))

        btn_v_edge = QPushButton("Edge Depth")
        btn_v_edge.setToolTip("Low side angle to inspect vertical board thickness (mm / cm) & tabs")
        btn_v_edge.clicked.connect(lambda: self.cam_3d_view.set_camera_preset("edge"))

        btn_v_top = QPushButton("Top")
        btn_v_top.setToolTip("Top-down finished color & varnish preview")
        btn_v_top.clicked.connect(lambda: self.cam_3d_view.set_camera_preset("top"))

        self.btn_3d_spin = QPushButton("⟳ Spin")
        self.btn_3d_spin.setCheckable(True)
        self.btn_3d_spin.setToolTip("Toggle live 360° turntable rotation")
        self.btn_3d_spin.toggled.connect(self._on_3d_spin_toggled)

        self.btn_export_3d_menu = QPushButton("Export 3D ▾")
        self.btn_export_3d_menu.setStyleSheet("font-weight: bold; background-color: #0284c7; color: #ffffff;")
        self.btn_export_3d_menu.setToolTip("Export 3D Polished Render PNG, Client PDF, 3-View Dimensioned Shop Drawing PDF, 360° GIF, or .STL Mesh")
        menu_3d_exp = QMenu(self)
        act_3d_png = QAction("📸 Save 3D Render Image (.png)...", self)
        act_3d_png.triggered.connect(self._on_save_3d_snapshot)
        act_3d_pdf = QAction("📄 Export Client Presentation Sheet (.pdf)...", self)
        act_3d_pdf.triggered.connect(lambda: self._on_export_3d_presentation_sheet("pdf"))
        act_3d_dwg = QAction("📐 Export 3-View Dimensioned Shop Drawing (.pdf)...", self)
        act_3d_dwg.triggered.connect(self._on_export_3d_shop_drawing)
        act_3d_gif = QAction("🎞️ Export 360° Turntable Spin (.gif)...", self)
        act_3d_gif.triggered.connect(self._on_export_3d_turntable_gif)
        act_3d_sheet_png = QAction("🖼️ Export Client Presentation Sheet (.png)...", self)
        act_3d_sheet_png.triggered.connect(lambda: self._on_export_3d_presentation_sheet("png"))
        act_3d_stl = QAction("🧊 Export 3D Carved Mesh (.stl)...", self)
        act_3d_stl.triggered.connect(self._on_export_3d_stl_mesh)
        menu_3d_exp.addActions([act_3d_png, act_3d_pdf, act_3d_dwg, act_3d_gif, act_3d_sheet_png, act_3d_stl])
        self.btn_export_3d_menu.setMenu(menu_3d_exp)

        btn_sel_2d_from_3d = QPushButton("🎯 Select on 2D")
        btn_sel_2d_from_3d.setStyleSheet("font-weight: bold; background-color: #0284c7; color: #ffffff;")
        btn_sel_2d_from_3d.setToolTip("Switch to 2D Sculpt Selection while preserving your current 3D camera angle & zoom")
        btn_sel_2d_from_3d.clicked.connect(self._on_select_on_2d_from_3d)

        btn_back_2d = QPushButton("2D View")
        btn_back_2d.setToolTip("Return to 2D Vector Canvas")
        btn_back_2d.clicked.connect(lambda: self.btn_toggle_3d.setChecked(False))

        bar3d_r2.addWidget(self.chk_3d_remove_scrap)
        bar3d_r2.addWidget(self.chk_3d_clamps)
        bar3d_r2.addWidget(self.chk_3d_toolpaths)
        bar3d_r2.addWidget(self.combo_3d_stage)
        bar3d_r2.addWidget(self.combo_3d_backdrop)
        bar3d_r2.addWidget(self.combo_3d_zscale)
        bar3d_r2.addStretch(1)
        bar3d_r2.addWidget(btn_v_iso)
        bar3d_r2.addWidget(btn_v_edge)
        bar3d_r2.addWidget(btn_v_top)
        bar3d_r2.addWidget(self.btn_3d_spin)
        bar3d_r2.addWidget(self.btn_export_3d_menu)
        bar3d_r2.addWidget(btn_sel_2d_from_3d)
        bar3d_r2.addWidget(btn_back_2d)

        bar3d_outer.addLayout(bar3d_r1)
        bar3d_outer.addLayout(bar3d_r2)
        self.cam_3d_toolbar.hide()

        self.cam_3d_view = Cam3DPreviewWidget(vector_container)
        self.cam_3d_view.view_changed.connect(self._persist_3d_appearance_to_doc)

        from cnc_vector_studio.ui.relief_clay_view import ReliefClayViewWidget
        self.relief_clay_view = ReliefClayViewWidget(vector_container)
        self.relief_clay_view.view_changed.connect(self._on_desktop_relief_view_rotated)
        self.relief_clay_view.part_clicked.connect(self._on_desktop_relief_part_clicked)
        self.relief_clay_view.part_dragged.connect(self._on_desktop_relief_part_dragged)
        self.relief_clay_view.lasso_completed.connect(self._on_desktop_relief_lasso_completed)
        self.relief_clay_view.section_interacted.connect(self._on_desktop_section_interacted)
        self.relief_clay_view.orientation_preset_clicked.connect(self._on_desktop_relief_orientation_preset)
        self.relief_clay_view.measure_clicked.connect(self._on_desktop_relief_measure_clicked)
        self.relief_clay_view.escape_pressed.connect(self._on_desktop_relief_measure_clear)
        self._esc_clear_measure_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_clear_measure_shortcut.activated.connect(self._on_desktop_relief_escape_shortcut)
        self._desktop_relief_view_mode: str | None = None
        self._desktop_relief_selection: dict | None = None
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action: str = ""
        self._desktop_measure_span_p0: tuple[float, float] | None = None
        self._desktop_model_holes_cache: dict | None = None

        self.canvas_stack = QStackedWidget(vector_container)
        self.canvas_stack.addWidget(self.vector_view)
        self.canvas_stack.addWidget(self.cam_3d_view)
        self.canvas_stack.addWidget(self.relief_clay_view)
        self.canvas_stack.setCurrentWidget(self.vector_view)

        # Unified Center-Canvas Studio Header Bar (2D/3D Switch, 2D Vector Layer, 3D Relief Level, Front/Back, Fit)
        self.studio_canvas_bar = QFrame(vector_container)
        self.studio_canvas_bar.setStyleSheet(
            "QFrame { background-color: #1e293b; border-bottom: 1px solid #334155; } "
            "QLabel { color: #cbd5e1; font-size: 11px; font-weight: bold; } "
            "QPushButton { background-color: #334155; color: #f8fafc; border: 1px solid #475569; "
            "border-radius: 4px; padding: 3px 9px; font-size: 11px; } "
            "QPushButton:checked { background-color: #0284c7; border-color: #38bdf8; font-weight: bold; } "
            "QComboBox { background-color: #0f172a; color: #f8fafc; border: 1px solid #475569; "
            "border-radius: 4px; padding: 2px 6px; font-size: 11px; }"
        )
        scb_lay = QHBoxLayout(self.studio_canvas_bar)
        scb_lay.setContentsMargins(8, 4, 8, 4)
        scb_lay.setSpacing(6)

        self.btn_studio_2d = QPushButton("2D View")
        self.btn_studio_2d.setCheckable(True)
        self.btn_studio_2d.setChecked(True)
        self.btn_studio_2d.clicked.connect(lambda: self._on_studio_switch_view("2d"))

        self.btn_studio_3d = QPushButton("3D View")
        self.btn_studio_3d.setCheckable(True)
        self.btn_studio_3d.clicked.connect(lambda: self._on_studio_switch_view("3d"))

        self.combo_studio_layer = QComboBox()
        self.combo_studio_layer.setMinimumWidth(135)
        self.combo_studio_layer.setToolTip("2D Vector Layers (Cut & Artwork Contours)")
        self.combo_studio_layer.addItem("All 2D Layers", "all")

        self.combo_studio_level = QComboBox()
        self.combo_studio_level.setMinimumWidth(145)
        self.combo_studio_level.setToolTip("3D Relief Component Levels (Raised & Recessed 3D Model)")
        self.combo_studio_level.addItem("Front 3D Relief", "lvl_front")

        btn_st_front = QPushButton("Front")
        btn_st_front.clicked.connect(lambda: self._on_desktop_select_face_view("front"))
        btn_st_back = QPushButton("Back")
        btn_st_back.clicked.connect(lambda: self._on_desktop_select_face_view("back"))
        btn_st_fit = QPushButton("Fit")
        btn_st_fit.clicked.connect(self._on_studio_fit_active_view)

        scb_lay.addWidget(self.btn_studio_2d)
        scb_lay.addWidget(self.btn_studio_3d)
        scb_lay.addWidget(QLabel("  2D Layer:"))
        scb_lay.addWidget(self.combo_studio_layer)
        scb_lay.addWidget(QLabel("  3D Level:"))
        scb_lay.addWidget(self.combo_studio_level)
        scb_lay.addStretch(1)
        scb_lay.addWidget(btn_st_front)
        scb_lay.addWidget(btn_st_back)
        scb_lay.addWidget(btn_st_fit)

        # Discoverable Solid 3D Viewer Toolbar (Measure, Holes, Fit/Zoom, and Legible Results Banner)
        self.relief_measure_toolbar = QFrame(vector_container)
        self.relief_measure_toolbar.setStyleSheet(
            "QFrame { background-color: #0f172a; border-bottom: 1px solid #334155; } "
            "QLabel { color: #e2e8f0; font-size: 11px; } "
            "QPushButton { background-color: #1e293b; color: #f8fafc; border: 1px solid #475569; "
            "border-radius: 4px; padding: 3px 8px; font-size: 11px; } "
            "QPushButton:checked { background-color: #0284c7; border-color: #38bdf8; font-weight: bold; } "
            "QComboBox { background-color: #1e293b; color: #f8fafc; border: 1px solid #475569; "
            "border-radius: 4px; padding: 2px 6px; font-size: 11px; }"
        )
        rm_outer = QVBoxLayout(self.relief_measure_toolbar)
        rm_outer.setContentsMargins(8, 4, 8, 4)
        rm_outer.setSpacing(4)

        rm_top = QHBoxLayout()
        rm_top.setSpacing(5)
        self.btn_vm_measure_pt = QPushButton("📏 Point (X/Y/Z)")
        self.btn_vm_measure_pt.setCheckable(True)
        self.btn_vm_measure_pt.setToolTip("Click anywhere on the relief to read X, Y, Front Z, Back Z, and remaining wood thickness")
        self.btn_vm_measure_pt.clicked.connect(lambda: self._on_viewer_measure_btn("measure_point"))

        self.btn_vm_measure_span = QPushButton("📏 2-Point Distance")
        self.btn_vm_measure_span.setCheckable(True)
        self.btn_vm_measure_span.setToolTip("Click Point A then Point B to measure exact Euclidean distance (mm) and minimum wood web")
        self.btn_vm_measure_span.clicked.connect(lambda: self._on_viewer_measure_btn("measure_span"))

        self.btn_vm_measure_hole = QPushButton("📏 Hole / Contour")
        self.btn_vm_measure_hole.setCheckable(True)
        self.btn_vm_measure_hole.setToolTip("Click any through-hole or outer contour to inspect size, center, area, and nearest wood bridge")
        self.btn_vm_measure_hole.clicked.connect(lambda: self._on_viewer_measure_btn("measure_hole"))

        self.btn_vm_measure_clear = QPushButton("Clear")
        self.btn_vm_measure_clear.clicked.connect(self._on_desktop_relief_measure_clear)

        self.combo_vm_hole_select = QComboBox()
        self.combo_vm_hole_select.setMinimumWidth(190)
        self.combo_vm_hole_select.addItem("— Through-Holes (0) —", -1)
        self.combo_vm_hole_select.currentIndexChanged.connect(self._on_viewer_hole_combo_changed)

        btn_vm_fit = QPushButton("Fit")
        btn_vm_fit.setToolTip("Reset zoom, pan, and framing so the full 3D model is unclipped")
        btn_vm_fit.clicked.connect(lambda: self._on_desktop_relief_orientation_preset("fit"))
        btn_vm_zin = QPushButton("+")
        btn_vm_zin.clicked.connect(self.relief_clay_view.zoom_in)
        btn_vm_zout = QPushButton("−")
        btn_vm_zout.clicked.connect(self.relief_clay_view.zoom_out)

        rm_top.addWidget(self.btn_vm_measure_pt)
        rm_top.addWidget(self.btn_vm_measure_span)
        rm_top.addWidget(self.btn_vm_measure_hole)
        rm_top.addWidget(self.btn_vm_measure_clear)
        rm_top.addWidget(QLabel("  Hole:"))
        rm_top.addWidget(self.combo_vm_hole_select, 1)
        rm_top.addWidget(btn_vm_zout)
        rm_top.addWidget(btn_vm_zin)
        rm_top.addWidget(btn_vm_fit)
        rm_outer.addLayout(rm_top)

        self.lbl_vm_measure_banner = QLabel(
            "Viewer Ready · Trackpad scroll/pinch zooms toward cursor · Drag orbits · Click a Measure button above for Point, 2-Point, or Hole readouts."
        )
        self.lbl_vm_measure_banner.setWordWrap(True)
        self.lbl_vm_measure_banner.setStyleSheet(
            "background-color: #1e293b; color: #bae6fd; border: 1px solid #334155; "
            "border-radius: 4px; padding: 4px 8px; font-size: 11px; font-weight: 500;"
        )
        rm_outer.addWidget(self.lbl_vm_measure_banner)
        self.relief_measure_toolbar.hide()

        v_layout.addWidget(self.studio_canvas_bar)
        v_layout.addWidget(self.sculpt_tools_widget)
        v_layout.addWidget(self.cam_3d_toolbar)
        v_layout.addWidget(self.relief_measure_toolbar)
        v_layout.addWidget(self.canvas_stack, 1)

        # Empty State Overlay Card
        self.empty_state_card = QFrame(self.vector_view)
        self.empty_state_card.setObjectName("empty_state_card")
        es_layout = QVBoxLayout(self.empty_state_card)
        es_layout.setContentsMargins(32, 30, 32, 30)
        es_layout.setSpacing(14)
        es_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl_es_title = QLabel("Start with your artwork")
        lbl_es_title.setObjectName("empty_state_title")
        lbl_es_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_title.setWordWrap(True)
        es_layout.addWidget(lbl_es_title)

        lbl_es_sub = QLabel("Import an image or vector file to trace, refine and prepare it for CNC.")
        lbl_es_sub.setObjectName("empty_state_description")
        lbl_es_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_sub.setWordWrap(True)
        es_layout.addWidget(lbl_es_sub)

        self.btn_empty_resume = QPushButton("Resume last project")
        self.btn_empty_resume.setStyleSheet(
            "font-size: 13px; font-weight: bold; padding: 9px 18px; border-radius: 6px; background-color: #15803d; color: #ffffff;"
        )
        self.btn_empty_resume.clicked.connect(self._on_resume_last_project)
        es_layout.addWidget(self.btn_empty_resume, 0, Qt.AlignmentFlag.AlignCenter)

        es_btn_row = QHBoxLayout()
        es_btn_row.setSpacing(8)
        es_btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_empty_open = QPushButton("Open project (.cncvector)")
        self.btn_empty_open.setStyleSheet(
            "font-size: 13px; font-weight: bold; padding: 9px 18px; border-radius: 6px; background-color: #0f766e; color: #ffffff;"
        )
        self.btn_empty_open.clicked.connect(self._on_open_project)

        self.btn_empty_import = QPushButton("Import artwork")
        self.btn_empty_import.setObjectName("btn_empty_import")
        self.btn_empty_import.setStyleSheet(
            "font-size: 13px; font-weight: bold; padding: 9px 18px; border-radius: 6px; background-color: #1459d9; color: #ffffff;"
        )
        self.btn_empty_import.clicked.connect(self._on_import_into_clicked)

        self.btn_empty_new = QPushButton("New blank project")
        self.btn_empty_new.setStyleSheet("font-size: 11px; padding: 5px 12px; color: #475569;")
        self.btn_empty_new.clicked.connect(self._on_new_project_clicked)

        es_btn_row.addWidget(self.btn_empty_open)
        es_btn_row.addWidget(self.btn_empty_import)
        es_layout.addLayout(es_btn_row)
        es_layout.addWidget(self.btn_empty_new, 0, Qt.AlignmentFlag.AlignCenter)
        self._refresh_resume_buttons()

        # Floating canvas hint (non-blocking for active empty project or raster reference)
        self.lbl_canvas_hint = QLabel(self.vector_view)
        self.lbl_canvas_hint.setObjectName("lbl_canvas_hint")
        self.lbl_canvas_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_canvas_hint.setStyleSheet(
            "background-color: rgba(15, 23, 42, 0.85); color: #f1f5f9; font-size: 11px; "
            "padding: 6px 14px; border-radius: 12px; border: 1px solid rgba(255, 255, 255, 0.2);"
        )
        self.lbl_canvas_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.lbl_canvas_hint.hide()

        self.left_tabs.setMinimumWidth(140)
        self.preview_splitter.setHandleWidth(9)
        self.preview_splitter.setOpaqueResize(True)
        self.preview_splitter.addWidget(self.left_tabs)
        self.preview_splitter.addWidget(vector_container)
        self.preview_splitter.setSizes([0, 1000])
        self.preview_splitter.setCollapsible(0, True)
        self.preview_splitter.setCollapsible(1, False)
        self.preview_splitter.setStretchFactor(0, 0)
        self.preview_splitter.setStretchFactor(1, 1)
        self.preview_splitter.splitterMoved.connect(self._on_splitter_moved)

        root.addWidget(self.preview_splitter, 1)

        # Compatibility container for legacy tests inspecting banner labels
        self.banner_widget = QFrame()
        self.lbl_banner_title = QLabel("Vector Workspace: CNC Perfected")
        self.lbl_vector_header = self.lbl_banner_title
        self.lbl_banner_canvas = QLabel("Canvas: —")
        self.lbl_banner_artwork = QLabel("Artwork: —")
        self.lbl_banner_margins = QLabel("Margins: —")
        self.lbl_banner_orient = QLabel("Orientation: 0.0°")

        # ---------------------------------------------------------------------
        # 4. Resizable Right Inspector Panel (QDockWidget)
        # ---------------------------------------------------------------------
        self.sidebar_container = QWidget()
        self.sidebar_container.setObjectName("sidebar_container")
        sb_layout = QVBoxLayout(self.sidebar_container)
        sb_layout.setContentsMargins(4, 4, 4, 4)
        sb_layout.setSpacing(4)

        # Single Navigation Mechanism: Section Selector
        self.combo_sidebar_section = QComboBox()
        self.combo_sidebar_section.addItems([
            "Project",
            "Layers",
            "Trace",
            "Geometry",
            "Relief Model",
            "CAM",
            "Checks",
            "Two-Sided Setup",
        ])
        self.combo_sidebar_section.setToolTip("Inspector section: Project, Layers, Trace, Geometry, Relief Model, CAM, Checks, Two-Sided Setup")
        self.combo_sidebar_section.currentIndexChanged.connect(self._on_sidebar_combo_changed)
        sb_layout.addWidget(self.combo_sidebar_section)

        self.sidebar_tabs = QTabWidget()
        # Hide tab bar to prevent horizontal crowding; section selector acts as navigation
        self.sidebar_tabs.tabBar().hide()
        self.sidebar_tabs.currentChanged.connect(self._on_sidebar_tab_changed)

        for name, widget in (
            ("Project", self._build_transform_tab()),
            ("Layers", self._build_layers_tab()),
            ("Trace", self._build_prep_tab()),
            ("Geometry", self._build_shape_tab()),
            ("Relief Model", self._build_relief_tab()),
            ("CAM", self._build_tooling_tab()),
            ("Checks", self._build_cnc_tab()),
            ("Two-Sided Setup", self._build_two_sided_setup_tab()),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(widget)
            self.sidebar_tabs.addTab(scroll, name)

        sb_layout.addWidget(self.sidebar_tabs, 1)

        self._inspector_dock = QDockWidget("Inspector", self)
        self._inspector_dock.setObjectName("InspectorDock")
        self._inspector_dock.setWidget(self.sidebar_container)
        self._inspector_dock.setMinimumWidth(285)
        self._inspector_dock.visibilityChanged.connect(self._on_inspector_dock_visibility_changed)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._inspector_dock)

        # AI Assistant Dock Widget (Tabified with Inspector Dock)
        self._gemini_dock = GeminiSidebarDock(
            get_context_cb=self._build_ai_context,
            get_snapshot_cb=self._capture_vector_snapshot_b64,
            apply_action_cb=self._apply_ai_action,
            parent=self,
        )
        self._gemini_dock.setObjectName("AIDock")
        self._gemini_dock.setMinimumWidth(285)
        self._gemini_dock.visibilityChanged.connect(self._on_ai_dock_visibility_changed)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._gemini_dock)

        # Tabify Inspector and AI Dock to preserve exact canvas width
        self.tabifyDockWidget(self._inspector_dock, self._gemini_dock)
        self._inspector_dock.raise_()
        self.resizeDocks([self._inspector_dock], [390], Qt.Orientation.Horizontal)

        # Backward compatibility alias for legacy tests expecting self.splitter
        self.splitter = self.preview_splitter

        # Shortcuts
        QShortcut(QKeySequence.StandardKey.ZoomIn, self, self._on_zoom_in)
        QShortcut(QKeySequence("Ctrl+="), self, self._on_zoom_in)
        QShortcut(QKeySequence.StandardKey.ZoomOut, self, self._on_zoom_out)
        QShortcut(QKeySequence("Ctrl+0"), self, self._on_fit_views)
        QShortcut(QKeySequence("F"), self, lambda: self._on_focus_shortcut(False))
        QShortcut(QKeySequence("Shift+F"), self, lambda: self._on_focus_shortcut(True))
        QShortcut(QKeySequence("E"), self, self.btn_edit_mode.toggle)
        QShortcut(QKeySequence("W"), self, self.btn_sculpt_mode.toggle)
        # Note: Key_Escape is handled by the single unified self._esc_clear_measure_shortcut
        # (which also calls _on_sculpt_escape_shortcut) to prevent Qt ambiguous-shortcut silencing.
        QShortcut(QKeySequence(Qt.Key.Key_Return), self, self._on_sculpt_enter_shortcut)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, self._on_delete_path)
        QShortcut(QKeySequence(Qt.Key.Key_Backspace), self, self._on_delete_path)
        QShortcut(QKeySequence.StandardKey.Undo, self, self._on_undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, self._on_redo)
        QShortcut(QKeySequence("Ctrl+R"), self, self._on_reload_app)
        QShortcut(QKeySequence("F5"), self, self._on_reload_app)
        QShortcut(QKeySequence("Ctrl+B"), self, self.btn_toggle_sidebar.toggle)
        QShortcut(QKeySequence("F4"), self, self.btn_toggle_sidebar.toggle)
        QShortcut(QKeySequence("Ctrl+J"), self, self.btn_gemini.toggle)

        # ---------------------------------------------------------------------
        # 5. Live High-Contrast Status Bar
        # ---------------------------------------------------------------------
        self._init_status_bar()

    def _build_prep_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # --- 1. Artwork Review Trace Workflow Card (Front-and-center, zero Inspector hunting) ---
        rev_grp = QGroupBox("1. Review Trace & Artwork Regions")
        rev_lay = QVBoxLayout(rev_grp)
        rev_lay.setSpacing(5)

        btn_rev_now = QPushButton("🔍 Review Trace (Photo + Cut Overlay)")
        btn_rev_now.setStyleSheet("font-size: 11px; font-weight: bold; padding: 5px 8px; background-color: #0284c7; color: #ffffff;")
        btn_rev_now.clicked.connect(lambda: self._on_desktop_review_trace_clicked(open_raster=True))
        rev_lay.addWidget(btn_rev_now)

        lbl_leg = QLabel(
            "<b>Legend:</b> <span style='color:#0f172a;'>■ Black = Solid Cut Body</span> · "
            "<span style='color:#047857;'>■ Openings = Through-Holes</span> · "
            "<span style='color:#1d4ed8;'>■ Blue = Shallow Engraving Lines (not holes)</span>"
        )
        lbl_leg.setWordWrap(True)
        lbl_leg.setStyleSheet("font-size: 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; padding: 4px;")
        rev_lay.addWidget(lbl_leg)

        self.lbl_art_regions_hdr = QLabel("Detected Regions (Through-Holes · Solid · Engraving):")
        self.lbl_art_regions_hdr.setStyleSheet("font-size: 10px; font-weight: bold; color: #334155;")
        rev_lay.addWidget(self.lbl_art_regions_hdr)

        self.list_art_regions = QListWidget()
        self.list_art_regions.setMaximumHeight(115)
        self.list_art_regions.setStyleSheet("font-size: 10px;")
        self.list_art_regions.itemClicked.connect(self._on_desktop_art_region_clicked)
        rev_lay.addWidget(self.list_art_regions)

        self.lbl_art_selected_banner = QLabel("Selected Region: None — click a row above or click directly on the 2D trace.")
        self.lbl_art_selected_banner.setWordWrap(True)
        self.lbl_art_selected_banner.setStyleSheet("font-size: 10px; font-weight: bold; color: #0369a1; background: #e0f2fe; border: 1px solid #38bdf8; border-radius: 4px; padding: 4px;")
        rev_lay.addWidget(self.lbl_art_selected_banner)

        art_act1 = QHBoxLayout()
        self.btn_art_solid = QPushButton("Make Solid")
        self.btn_art_solid.setEnabled(False)
        self.btn_art_solid.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 5px; background: #0f766e; color: #fff;")
        self.btn_art_solid.clicked.connect(lambda: self._on_desktop_art_region_action("keep_solid"))
        self.btn_art_open = QPushButton("Open Through")
        self.btn_art_open.setEnabled(False)
        self.btn_art_open.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 5px; background: #b45309; color: #fff;")
        self.btn_art_open.clicked.connect(lambda: self._on_desktop_art_region_action("cut_through"))
        self.btn_art_recess = QPushButton("Recess Face")
        self.btn_art_recess.setEnabled(False)
        self.btn_art_recess.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 5px; background: #1d4ed8; color: #fff;")
        self.btn_art_recess.clicked.connect(lambda: self._on_desktop_art_region_action("recess"))
        art_act1.addWidget(self.btn_art_solid, 1)
        art_act1.addWidget(self.btn_art_open, 1)
        art_act1.addWidget(self.btn_art_recess, 1)
        rev_lay.addLayout(art_act1)

        art_act2 = QHBoxLayout()
        btn_art_undo = QPushButton("↩ Undo")
        btn_art_undo.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_art_undo.clicked.connect(self._on_undo)
        self.btn_art_zoom_sel = QPushButton("🔍 Zoom to Selected")
        self.btn_art_zoom_sel.setToolTip("Screen zoom onto the selected outer edge or opening over the registered photo (no mm change).")
        self.btn_art_zoom_sel.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_art_zoom_sel.clicked.connect(self._on_desktop_art_zoom_selected)
        self.btn_art_edit_boundary = QPushButton("Edit Nodes")
        self.btn_art_edit_boundary.setCheckable(True)
        self.btn_art_edit_boundary.setToolTip("Edit the selected boundary's nodes directly over the registered photo; click again to Apply & mark relief/toolpaths stale.")
        self.btn_art_edit_boundary.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_art_edit_boundary.toggled.connect(self._on_desktop_art_edit_boundary_toggled)
        self.btn_art_use_lasso = QPushButton("Lasso Custom Region")
        self.btn_art_use_lasso.setToolTip("Draw an exact custom boundary on the relief/photo instead of using an unbounded contour.")
        self.btn_art_use_lasso.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_art_use_lasso.clicked.connect(self._on_desktop_art_use_lasso)
        btn_art_cancel = QPushButton("✕ Clear")
        btn_art_cancel.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_art_cancel.clicked.connect(self._on_desktop_art_cancel_selection)
        art_act2.addWidget(btn_art_undo)
        art_act2.addWidget(self.btn_art_zoom_sel)
        art_act2.addWidget(self.btn_art_edit_boundary)
        art_act2.addWidget(self.btn_art_use_lasso)
        art_act2.addWidget(btn_art_cancel)
        rev_lay.addLayout(art_act2)

        # Photo Overlay + Cut Fill Opacity sliders so user inspects thin outline over full-color photo by default
        ov_row = QHBoxLayout()
        ov_lbl = QLabel("Photo:")
        ov_lbl.setStyleSheet("font-size: 10px; font-weight: bold;")
        self.slider_art_overlay_op = QSlider(Qt.Orientation.Horizontal)
        self.slider_art_overlay_op.setRange(0, 100)
        self.slider_art_overlay_op.setValue(85)
        self.slider_art_overlay_op.setToolTip("Adjust registered Original color photo opacity behind the cut outline.")
        self.lbl_art_overlay_val = QLabel("85%")
        self.lbl_art_overlay_val.setStyleSheet("font-size: 10px; min-width: 26px;")
        self.slider_art_overlay_op.valueChanged.connect(self._on_art_overlay_opacity_changed)
        ov_row.addWidget(ov_lbl)
        ov_row.addWidget(self.slider_art_overlay_op, 1)
        ov_row.addWidget(self.lbl_art_overlay_val)

        fill_lbl = QLabel("Cut Fill:")
        fill_lbl.setStyleSheet("font-size: 10px; font-weight: bold;")
        self.slider_art_fill_op = QSlider(Qt.Orientation.Horizontal)
        self.slider_art_fill_op.setRange(0, 100)
        self.slider_art_fill_op.setValue(15)
        self.slider_art_fill_op.setToolTip("Solid black cut fill opacity (0–15% shows thin high-contrast outline over wood; 100% shows solid black).")
        self.lbl_art_fill_val = QLabel("15%")
        self.lbl_art_fill_val.setStyleSheet("font-size: 10px; min-width: 26px;")
        self.slider_art_fill_op.valueChanged.connect(self._on_art_fill_opacity_changed)
        ov_row.addWidget(fill_lbl)
        ov_row.addWidget(self.slider_art_fill_op, 1)
        ov_row.addWidget(self.lbl_art_fill_val)
        rev_lay.addLayout(ov_row)

        # Auto Check Artwork findings + Zoom to Issue
        self.lbl_art_check_hdr = QLabel("Check Artwork Findings (click to Zoom to Issue):")
        self.lbl_art_check_hdr.setStyleSheet("font-size: 10px; font-weight: bold; color: #334155;")
        rev_lay.addWidget(self.lbl_art_check_hdr)

        self.list_art_findings = QListWidget()
        self.list_art_findings.setMaximumHeight(82)
        self.list_art_findings.setStyleSheet("font-size: 10px;")
        self.list_art_findings.itemClicked.connect(self._on_desktop_art_finding_clicked)
        rev_lay.addWidget(self.list_art_findings)

        # Explicit Auto Cleanup (Before / After / Accept / Undo — never silent)
        self.lbl_art_cleanup_metrics = QLabel("Auto Cleanup: Run preview to see Nodes Removed, Max Edge Shift (mm) & Openings Changed.")
        self.lbl_art_cleanup_metrics.setWordWrap(True)
        self.lbl_art_cleanup_metrics.setStyleSheet("font-size: 10px; color: #475569;")
        rev_lay.addWidget(self.lbl_art_cleanup_metrics)

        ac_row = QHBoxLayout()
        btn_ac_prev = QPushButton("Preview After")
        btn_ac_prev.setStyleSheet("font-size: 10px; padding: 3px 6px; background: #0f766e; color: #fff; font-weight: bold;")
        btn_ac_prev.clicked.connect(self._on_desktop_art_cleanup_preview)
        btn_ac_acc = QPushButton("✓ Accept")
        btn_ac_acc.setStyleSheet("font-size: 10px; padding: 3px 6px; background: #15803d; color: #fff; font-weight: bold;")
        btn_ac_acc.clicked.connect(self._on_desktop_art_cleanup_accept)
        btn_ac_undo = QPushButton("Before / Undo")
        btn_ac_undo.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_ac_undo.clicked.connect(self._on_desktop_art_cleanup_before)
        ac_row.addWidget(btn_ac_prev, 1)
        ac_row.addWidget(btn_ac_acc, 1)
        ac_row.addWidget(btn_ac_undo, 1)
        rev_lay.addLayout(ac_row)

        # Prominent Measured Cut Bounds readout (separate from Canvas & Stock) + Undoable Reference Photo Alignment
        self.lbl_art_measured_bounds = QLabel("Measured Cut Bounds: —  |  Canvas: —  |  Stock: —")
        self.lbl_art_measured_bounds.setWordWrap(True)
        self.lbl_art_measured_bounds.setStyleSheet(
            "font-size: 10px; font-weight: bold; color: #0f172a; background: #e0f2fe; "
            "border: 1px solid #7dd3fc; border-radius: 4px; padding: 4px 6px;"
        )
        rev_lay.addWidget(self.lbl_art_measured_bounds)

        palign_row = QHBoxLayout()
        self.spin_palign_dx = QDoubleSpinBox(); self.spin_palign_dx.setRange(-100.0, 100.0); self.spin_palign_dx.setSingleStep(0.5); self.spin_palign_dx.setPrefix("Photo dX:"); self.spin_palign_dx.setSuffix(" mm")
        self.spin_palign_dy = QDoubleSpinBox(); self.spin_palign_dy.setRange(-100.0, 100.0); self.spin_palign_dy.setSingleStep(0.5); self.spin_palign_dy.setPrefix("dY:"); self.spin_palign_dy.setSuffix(" mm")
        self.spin_palign_sc = QDoubleSpinBox(); self.spin_palign_sc.setRange(80.0, 120.0); self.spin_palign_sc.setSingleStep(0.2); self.spin_palign_sc.setValue(100.0); self.spin_palign_sc.setPrefix("Sc:"); self.spin_palign_sc.setSuffix("%")
        palign_row.addWidget(self.spin_palign_dx, 1)
        palign_row.addWidget(self.spin_palign_dy, 1)
        palign_row.addWidget(self.spin_palign_sc, 1)
        rev_lay.addLayout(palign_row)

        palign_btns = QHBoxLayout()
        btn_pa_apply = QPushButton("Align Photo to Master")
        btn_pa_apply.setStyleSheet("font-size: 10px; padding: 3px 6px; background: #0284c7; color: #fff; font-weight: bold;")
        btn_pa_apply.setToolTip("Shift/scale the reference photo against the locked master cut vectors (undoable; does not alter cut geometry).")
        btn_pa_apply.clicked.connect(self._on_apply_photo_align)
        btn_pa_reset = QPushButton("Reset")
        btn_pa_reset.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_pa_reset.clicked.connect(self._on_reset_photo_align)
        btn_pa_undo = QPushButton("Undo Align")
        btn_pa_undo.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_pa_undo.clicked.connect(self._on_undo_photo_align)
        palign_btns.addWidget(btn_pa_apply, 1)
        palign_btns.addWidget(btn_pa_reset)
        palign_btns.addWidget(btn_pa_undo)
        rev_lay.addLayout(palign_btns)
        self._photo_align_history: list[tuple[float, float, float]] = [(0.0, 0.0, 1.0)]

        # Direct linear progression: Set Finished Size (in Artwork) -> Create 3D Relief
        next_row = QHBoxLayout()
        self.btn_go_size = QPushButton("Set Finished Size")
        self.btn_go_size.setToolTip("Open the Finished Cross Size control right here in 1. Artwork.")
        self.btn_go_size.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background: #1e293b; color: #fff;")
        self.btn_go_size.clicked.connect(self._on_desktop_toggle_artwork_size_panel)
        btn_go_relief = QPushButton("→ Create 3D Relief")
        btn_go_relief.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background: #4f46e5; color: #fff;")
        btn_go_relief.clicked.connect(self._on_create_relief_from_image_clicked)
        next_row.addWidget(self.btn_go_size, 1)
        next_row.addWidget(btn_go_relief, 1)
        rev_lay.addLayout(next_row)

        # Inline Finished Part Size card inside 1. Artwork (W, H, Keep Proportions, Canvas/Stock Fit Preview)
        self.art_size_card = QFrame()
        self.art_size_card.setVisible(False)
        self.art_size_card.setStyleSheet("QFrame { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 4px; }")
        asc_lay = QVBoxLayout(self.art_size_card)
        asc_lay.setContentsMargins(6, 6, 6, 6)
        asc_lay.setSpacing(4)
        self.lbl_art_size_summary = QLabel("Finished Part: —\nProject Canvas: — | Wood Stock: —")
        self.lbl_art_size_summary.setWordWrap(True)
        self.lbl_art_size_summary.setStyleSheet("font-size: 10px; color: #0f172a; border: none;")
        asc_lay.addWidget(self.lbl_art_size_summary)

        asc_wh = QHBoxLayout()
        asc_wh.addWidget(QLabel("Target W:"))
        self.spin_art_target_w = QDoubleSpinBox()
        self.spin_art_target_w.setRange(20.0, 2500.0)
        self.spin_art_target_w.setDecimals(2)
        self.spin_art_target_w.setSingleStep(10.0)
        self.spin_art_target_w.setValue(534.0)
        self.spin_art_target_w.setSuffix(" mm")
        self.spin_art_target_w.valueChanged.connect(self._on_art_target_w_changed)
        asc_wh.addWidget(self.spin_art_target_w)

        asc_wh.addWidget(QLabel("H:"))
        self.spin_art_target_h = QDoubleSpinBox()
        self.spin_art_target_h.setRange(20.0, 2500.0)
        self.spin_art_target_h.setDecimals(2)
        self.spin_art_target_h.setSingleStep(10.0)
        self.spin_art_target_h.setValue(900.0)
        self.spin_art_target_h.setSuffix(" mm")
        self.spin_art_target_h.valueChanged.connect(self._on_art_target_h_changed)
        asc_wh.addWidget(self.spin_art_target_h)
        asc_lay.addLayout(asc_wh)

        asc_opt = QHBoxLayout()
        self.chk_art_keep_aspect = QCheckBox("Keep proportions (auto-calculates other dimension)")
        self.chk_art_keep_aspect.setChecked(True)
        self.chk_art_keep_aspect.setToolTip("When checked, editing Target H automatically calculates Target W (and editing W calculates H) from the original proportions.")
        self.chk_art_keep_aspect.setStyleSheet("font-size: 10px;")
        self.chk_art_keep_aspect.toggled.connect(lambda _: self._update_art_size_preview_label())
        self.btn_art_apply_size = QPushButton("Apply & Lock Size")
        self.btn_art_apply_size.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 8px; background: #0f766e; color: #fff;")
        self.btn_art_apply_size.clicked.connect(lambda: self._on_desktop_size_lock(True))
        asc_opt.addWidget(self.chk_art_keep_aspect)
        asc_opt.addStretch(1)
        asc_opt.addWidget(self.btn_art_apply_size)
        asc_lay.addLayout(asc_opt)

        self.lbl_art_size_preview = QLabel("Note: New imports fit inside the active canvas with a 10 mm margin per side.")
        self.lbl_art_size_preview.setWordWrap(True)
        self.lbl_art_size_preview.setStyleSheet("font-size: 9px; color: #475569; border: none;")
        asc_lay.addWidget(self.lbl_art_size_preview)
        rev_lay.addWidget(self.art_size_card)
        layout.addWidget(rev_grp)

        preset_group = QGroupBox("Preset & Mode")
        p_form = QFormLayout(preset_group)
        self.combo_preset = QComboBox()
        self.combo_preset.addItems(list(PRESETS.keys()))
        self.combo_preset.currentTextChanged.connect(self._apply_preset)

        self.combo_mode = QComboBox()
        self.combo_mode.addItems(["B&W Line Art", "Color Illustration", "Photo / Complex"])
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)

        self.lbl_photo_warn = QLabel(
            "Note: Photos are not directly V-carve ready; simplify or use relief workflows."
        )
        self.lbl_photo_warn.setWordWrap(True)
        self.lbl_photo_warn.setStyleSheet("color: #f0ad4e;")
        self.lbl_photo_warn.setVisible(False)

        p_form.addRow("Preset:", self.combo_preset)
        p_form.addRow("Mode:", self.combo_mode)
        p_form.addRow(self.lbl_photo_warn)
        layout.addWidget(preset_group)

        prep_group = QGroupBox("Image Cleanup (Before Trace)")
        prep_form = QFormLayout(prep_group)
        self.btn_preview_cut_silhouette = QPushButton("🔍 Preview Cut Silhouette (Outer + Openings)…")
        self.btn_preview_cut_silhouette.setStyleSheet(
            "background: #15803d; color: white; font-weight: 700; padding: 6px 8px; border-radius: 4px;"
        )
        self.btn_preview_cut_silhouette.setToolTip(
            "Live 2-slider preview of ONLY the outer silhouette (Green) + internal openings (Cyan), "
            "automatically ignoring wood grain and carved surface details. Nothing changes until you click Apply."
        )
        self.btn_preview_cut_silhouette.clicked.connect(self.open_cut_silhouette_trace_preview)
        prep_form.addRow(self.btn_preview_cut_silhouette)
        self.spin_threshold = QSpinBox()
        self.spin_threshold.setRange(0, 255)
        self.spin_threshold.setToolTip("Controls how dark a pixel must be to become black. Lower = thinner lines; higher = bolder.")
        self.spin_threshold.valueChanged.connect(self._mark_stale)

        self.spin_despeckle = QSpinBox()
        self.spin_despeckle.setRange(0, 500)
        self.spin_despeckle.setSuffix(" px")
        self.spin_despeckle.setToolTip("Removes tiny isolated dust dots smaller than this pixel area before tracing.")
        self.spin_despeckle.valueChanged.connect(self._mark_stale)

        self.chk_invert = QCheckBox("Swap Black & White")
        self.chk_invert.setToolTip("Enable if your artwork is white/light lines on a dark background.")
        self.chk_invert.toggled.connect(self._mark_stale)

        self.spin_brightness = QSpinBox()
        self.spin_brightness.setRange(-100, 100)
        self.spin_brightness.setToolTip("Shifts overall image lightness (-100 darker to +100 brighter).")
        self.spin_brightness.valueChanged.connect(self._mark_stale)

        self.spin_contrast = QDoubleSpinBox()
        self.spin_contrast.setRange(0.5, 2.5)
        self.spin_contrast.setSingleStep(0.1)
        self.spin_contrast.setToolTip("Boosts separation between dark artwork and light background.")
        self.spin_contrast.valueChanged.connect(self._mark_stale)

        self.spin_gamma = QDoubleSpinBox()
        self.spin_gamma.setRange(0.3, 3.0)
        self.spin_gamma.setSingleStep(0.1)
        self.spin_gamma.setToolTip("Adjusts midtone thickness without clipping pure black or white.")
        self.spin_gamma.valueChanged.connect(self._mark_stale)

        self.spin_denoise = QSpinBox()
        self.spin_denoise.setRange(0, 10)
        self.spin_denoise.setToolTip("Smooths scan grain while keeping edges sharp (0 = off).")
        self.spin_denoise.valueChanged.connect(self._mark_stale)

        self.spin_sharpen = QDoubleSpinBox()
        self.spin_sharpen.setRange(0.0, 2.0)
        self.spin_sharpen.setSingleStep(0.2)
        self.spin_sharpen.setToolTip("Crisps up blurry edges before tracing (0 = off).")
        self.spin_sharpen.valueChanged.connect(self._mark_stale)

        self.spin_palette = QSpinBox()
        self.spin_palette.setRange(0, 32)
        self.spin_palette.setSpecialValueText("Off")
        self.spin_palette.setToolTip("Reduces image to N solid colors (for Color Illustration mode).")
        self.spin_palette.valueChanged.connect(self._mark_stale)

        prep_form.addRow("Black/White Cutoff:", self.spin_threshold)
        prep_form.addRow("Remove Tiny Dots:", self.spin_despeckle)
        prep_form.addRow("Brightness:", self.spin_brightness)
        prep_form.addRow("Contrast:", self.spin_contrast)
        prep_form.addRow("Midtone Balance:", self.spin_gamma)
        prep_form.addRow("Smooth Grain:", self.spin_denoise)
        prep_form.addRow("Edge Crispness:", self.spin_sharpen)
        prep_form.addRow("Max Colors:", self.spin_palette)
        prep_form.addRow("", self.chk_invert)
        layout.addWidget(prep_group)

        trace_group = QGroupBox("Tracing Shape Quality")
        t_form = QFormLayout(trace_group)
        self.spin_speckle = QSpinBox()
        self.spin_speckle.setRange(0, 100)
        self.spin_speckle.setToolTip("Ignores tiny traced islands smaller than this size.")
        self.spin_speckle.valueChanged.connect(self._mark_stale)

        self.spin_corner = QSpinBox()
        self.spin_corner.setRange(0, 180)
        self.spin_corner.setToolTip("Lower = sharper corners (best for crosses/text); higher = rounder curves.")
        self.spin_corner.valueChanged.connect(self._mark_stale)

        self.spin_precision = QSpinBox()
        self.spin_precision.setRange(1, 8)
        self.spin_precision.setToolTip("Decimal detail of curves (3 is ideal for clean CNC paths).")
        self.spin_precision.valueChanged.connect(self._mark_stale)

        self.spin_color_prec = QSpinBox()
        self.spin_color_prec.setRange(1, 8)
        self.spin_color_prec.setToolTip("How closely similar colors are grouped in Color mode.")
        self.spin_color_prec.valueChanged.connect(self._mark_stale)

        t_form.addRow("Ignore Small Specks:", self.spin_speckle)
        t_form.addRow("Corner Sharpness:", self.spin_corner)
        t_form.addRow("Curve Accuracy:", self.spin_precision)
        t_form.addRow("Color Sensitivity:", self.spin_color_prec)
        layout.addWidget(trace_group)

        # Curve-Preserving Bézier Simplification
        rf_img_group = QGroupBox("✨ Create 3D Sculpted Relief from Image")
        rf_img_lay = QVBoxLayout(rf_img_group)
        lbl_rf_img_info = QLabel("Synthesizes organic 16-bit sculpted depth directly from the active photo or illustration without spurious through-holes.")
        lbl_rf_img_info.setWordWrap(True)
        lbl_rf_img_info.setStyleSheet("color: #94a3b8; font-size: 11px;")
        rf_img_lay.addWidget(lbl_rf_img_info)
        btn_prep_relief = QPushButton("✨ Create 3D Relief from Photo / Illustration...")
        btn_prep_relief.setStyleSheet("background-color: #4f46e5; color: #ffffff; font-weight: bold; padding: 6px;")
        btn_prep_relief.clicked.connect(self._on_create_relief_from_image_clicked)
        rf_img_lay.addWidget(btn_prep_relief)
        layout.addWidget(rf_img_group)

        bez_group = QGroupBox("Curve-Preserving Bézier Simplification")
        bez_layout = QVBoxLayout(bez_group)
        lbl_bez_info = QLabel("Reduces redundant tracer nodes while locking sharp corners and keeping true cubic Bézier curvature (never facets into straight lines).")
        lbl_bez_info.setWordWrap(True)
        lbl_bez_info.setStyleSheet("color: #94a3b8; font-size: 11px;")
        bez_layout.addWidget(lbl_bez_info)

        bez_row = QHBoxLayout()
        bez_row.addWidget(QLabel("Tolerance:"))
        self.spin_bezier_tol_mm = QDoubleSpinBox()
        self.spin_bezier_tol_mm.setRange(0.01, 5.0)
        self.spin_bezier_tol_mm.setValue(0.15)
        self.spin_bezier_tol_mm.setSingleStep(0.05)
        self.spin_bezier_tol_mm.setSuffix(" mm")
        self.btn_bezier_simp = QPushButton("✨ Simplify Bézier Splines")
        self.btn_bezier_simp.setStyleSheet(
            "QPushButton { background-color: #0284c7; color: #ffffff; font-weight: bold; } "
            "QPushButton:hover { background-color: #38bdf8; color: #0f172a; }"
        )
        self.btn_bezier_simp.clicked.connect(self._on_simplify_bezier_curves)
        bez_row.addWidget(self.spin_bezier_tol_mm)
        bez_row.addWidget(self.btn_bezier_simp)
        bez_layout.addLayout(bez_row)
        layout.addWidget(bez_group)

        layout.addStretch()
        return tab

    def _sync_session_from_doc(self) -> None:
        self._session.doc = self._current_doc
        self._session.image_info = self._image_info
        self._session.raw_paths = self._raw_paths

    def _update_dimensions_banner(self) -> None:
        self._update_workspace_state()

    def _build_transform_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(8)

        # Quick Project & File Actions
        file_quick_group = QGroupBox("Project files")
        fq_layout = QVBoxLayout(file_quick_group)
        fq_layout.setContentsMargins(6, 6, 6, 6)
        fq_layout.setSpacing(5)

        self.btn_resume_proj = QPushButton("Resume Last Project")
        self.btn_resume_proj.setStyleSheet(
            "font-size: 11px; font-weight: bold; padding: 5px 8px; background-color: #15803d; color: #ffffff;"
        )
        self.btn_resume_proj.clicked.connect(self._on_resume_last_project)
        fq_layout.addWidget(self.btn_resume_proj)

        row_f1 = QHBoxLayout()
        row_f1.setSpacing(4)
        row_f1.addWidget(self.btn_new_proj)
        row_f1.addWidget(self.btn_import_into)

        row_f2 = QHBoxLayout()
        row_f2.setSpacing(4)
        row_f2.addWidget(self.btn_open_menu)
        row_f2.addWidget(self.btn_save_proj)

        fq_layout.addLayout(row_f1)
        fq_layout.addLayout(row_f2)
        self._refresh_resume_buttons()
        layout.addWidget(file_quick_group)

        # 0. Proportional Cross Sizing (Choices A & B)
        prod_group = QGroupBox("Preset Part Sizing")
        prod_layout = QVBoxLayout(prod_group)
        prod_layout.setSpacing(5)

        lbl_prod_desc = QLabel("Proportionally transform retained-body bounds (542.7 × 887.9 mm) with linked cut & engrave registration:")
        lbl_prod_desc.setWordWrap(True)
        lbl_prod_desc.setObjectName("inspector_help_text")
        prod_layout.addWidget(lbl_prod_desc)

        self.btn_size_choice_a = QPushButton("Set width to 550 mm · keep proportions")
        self.btn_size_choice_a.setToolTip("Scales proportionally to 550.00 × 899.89 mm. 0.11 mm clearance inside 900 mm envelope.")
        self.btn_size_choice_a.clicked.connect(lambda: self._on_apply_cross_size_choice("A"))

        self.btn_size_choice_b = QPushButton("Fit inside 550 × 900 mm")
        self.btn_size_choice_b.setToolTip("Width governs at 550.00 mm. Zero artwork margin on canvas; 600 × 950 mm separate stock.")
        self.btn_size_choice_b.clicked.connect(lambda: self._on_apply_cross_size_choice("B"))

        prod_layout.addWidget(self.btn_size_choice_a)
        prod_layout.addWidget(self.btn_size_choice_b)

        # 1. Project Canvas & Stock
        stock_group = QGroupBox("Canvas and stock")
        st_form = QFormLayout(stock_group)

        # Active Read-Only Summary Labels (Authoritative Document State)
        self.lbl_active_canvas_val = QLabel("—")
        self.lbl_active_canvas_val.setStyleSheet("font-weight: bold; color: #0284c7;")
        self.lbl_active_artwork_val = QLabel("—")
        self.lbl_active_artwork_val.setStyleSheet("font-weight: bold; color: #10b981;")
        self.lbl_active_stock_val = QLabel("—")
        self.lbl_active_stock_val.setStyleSheet("font-weight: bold; color: #8b5cf6;")

        st_form.addRow("Active Canvas:", self.lbl_active_canvas_val)
        st_form.addRow("Active Artwork:", self.lbl_active_artwork_val)
        st_form.addRow("Active Stock:", self.lbl_active_stock_val)

        self.combo_tf_preset = QComboBox()
        self.combo_tf_preset.addItems([
            "Ethiopian Cross: 550 × 900 mm",
            "CNC Desktop: 600 × 400 mm",
            "Carvera / Benchtop: 300 × 200 mm",
            "Half Sheet: 1220 × 1220 mm",
            "Full Sheet (4×8 ft): 1220 × 2440 mm",
            "Custom Size...",
        ])
        self.combo_tf_preset.currentTextChanged.connect(self._on_tf_preset_changed)

        self.spin_canvas_w = QDoubleSpinBox()
        self.spin_canvas_w.setRange(10.0, 10000.0)
        self.spin_canvas_w.setValue(550.0)
        self.spin_canvas_w.setSuffix(" mm")
        self.spin_canvas_w.valueChanged.connect(self._on_dimensions_form_input_changed)

        self.spin_canvas_h = QDoubleSpinBox()
        self.spin_canvas_h.setRange(10.0, 10000.0)
        self.spin_canvas_h.setValue(900.0)
        self.spin_canvas_h.setSuffix(" mm")
        self.spin_canvas_h.valueChanged.connect(self._on_dimensions_form_input_changed)

        self.spin_stock_w = QDoubleSpinBox()
        self.spin_stock_w.setRange(0.0, 10000.0)
        self.spin_stock_w.setSpecialValueText("Not set")
        self.spin_stock_w.setValue(600.0)
        self.spin_stock_w.setSuffix(" mm")
        self.spin_stock_w.valueChanged.connect(self._on_dimensions_form_input_changed)

        self.spin_stock_h = QDoubleSpinBox()
        self.spin_stock_h.setRange(0.0, 10000.0)
        self.spin_stock_h.setSpecialValueText("Not set")
        self.spin_stock_h.setValue(950.0)
        self.spin_stock_h.setSuffix(" mm")
        self.spin_stock_h.valueChanged.connect(self._on_dimensions_form_input_changed)

        self.spin_stock_thick = QDoubleSpinBox()
        self.spin_stock_thick.setRange(1.0, 200.0)
        self.spin_stock_thick.setValue(24.0)
        self.spin_stock_thick.setSuffix(" mm")
        self.lbl_project_thick_cm = QLabel("= 2.40 cm")
        self.lbl_project_thick_cm.setObjectName("inspector_help_text")
        self.spin_stock_thick.valueChanged.connect(self._on_dimensions_form_input_changed)
        self.spin_stock_thick.valueChanged.connect(
            lambda v: self.lbl_project_thick_cm.setText(f"= {v / 10.0:.2f} cm")
        )

        row_proj_th = QHBoxLayout()
        row_proj_th.setSpacing(6)
        row_proj_th.addWidget(self.spin_stock_thick, 1)
        row_proj_th.addWidget(self.lbl_project_thick_cm)

        st_form.addRow("Preset:", self.combo_tf_preset)
        st_form.addRow("Canvas W:", self.spin_canvas_w)
        st_form.addRow("Canvas H:", self.spin_canvas_h)
        st_form.addRow("Stock W:", self.spin_stock_w)
        st_form.addRow("Stock H:", self.spin_stock_h)
        st_form.addRow("Stock Thick:", row_proj_th)

        # Pending Changes Notice & Apply / Revert Buttons
        self.lbl_dims_pending = QLabel("")
        self.lbl_dims_pending.setStyleSheet("color: #d97706; font-size: 11px; font-weight: bold;")
        self.lbl_dims_pending.setWordWrap(True)
        st_form.addRow(self.lbl_dims_pending)

        self.btn_apply_dimensions = QPushButton("✓ Apply Dimensions")
        self.btn_apply_dimensions.setStyleSheet("font-weight: bold; background-color: #0284c7; color: white; padding: 7px; border-radius: 4px;")
        self.btn_apply_dimensions.setEnabled(False)
        self.btn_apply_dimensions.clicked.connect(self._on_apply_dimensions_clicked)

        self.btn_revert_dimensions = QPushButton("↺ Revert Changes")
        self.btn_revert_dimensions.setStyleSheet("padding: 6px; border-radius: 4px;")
        self.btn_revert_dimensions.setEnabled(False)
        self.btn_revert_dimensions.clicked.connect(self._on_revert_dimensions_clicked)

        st_form.addRow(self.btn_apply_dimensions)
        st_form.addRow(self.btn_revert_dimensions)

        row_orient = QHBoxLayout()
        btn_port = QPushButton("Portrait")
        btn_port.clicked.connect(lambda: self._on_set_orientation("portrait"))
        btn_land = QPushButton("Landscape")
        btn_land.clicked.connect(lambda: self._on_set_orientation("landscape"))
        row_orient.addWidget(btn_port)
        row_orient.addWidget(btn_land)

        btn_res_canvas = QPushButton("Resize Canvas Only")
        btn_res_canvas.setToolTip("Resizes stock & canvas envelope without altering artwork coordinates")
        btn_res_canvas.clicked.connect(self._on_resize_canvas_only)
        layout.addWidget(stock_group)
        layout.addWidget(prod_group)
        layout.addLayout(row_orient)
        layout.addWidget(btn_res_canvas)

        # 2. Fit & Align Commands
        fit_group = QGroupBox("Fit & Align Commands")
        fit_layout = QVBoxLayout(fit_group)

        row_fit = QHBoxLayout()
        btn_fit_all = QPushButton("📐 Fit Artwork to Canvas")
        btn_fit_all.setStyleSheet("font-weight: bold;")
        btn_fit_all.setToolTip("Fit all paths inside canvas with 10mm margins, preserving aspect ratio")
        btn_fit_all.clicked.connect(self._on_apply_fit_all_artwork)

        btn_fit_sel = QPushButton("Fit Selection")
        btn_fit_sel.clicked.connect(self._on_apply_fit_selection)
        row_fit.addWidget(btn_fit_all)
        row_fit.addWidget(btn_fit_sel)
        fit_layout.addLayout(row_fit)

        row_c = QHBoxLayout()
        btn_c_both = QPushButton("Center Both")
        btn_c_both.clicked.connect(lambda: self._on_align_artwork("center"))
        btn_c_h = QPushButton("Center H")
        btn_c_h.clicked.connect(lambda: self._on_align_artwork("center_h"))
        btn_c_v = QPushButton("Center V")
        btn_c_v.clicked.connect(lambda: self._on_align_artwork("center_v"))
        row_c.addWidget(btn_c_both)
        row_c.addWidget(btn_c_h)
        row_c.addWidget(btn_c_v)
        fit_layout.addLayout(row_c)

        row_al_top = QHBoxLayout()
        row_al_bottom = QHBoxLayout()
        for index, (mode, title) in enumerate([("left", "Align Left"), ("right", "Align Right"), ("top", "Align Top"), ("bottom", "Align Bottom")]):
            b = QPushButton(title)
            b.clicked.connect(lambda m=mode: self._on_align_artwork(m))
            (row_al_top if index < 2 else row_al_bottom).addWidget(b)
        fit_layout.addLayout(row_al_top)
        fit_layout.addLayout(row_al_bottom)

        row_art_w = QHBoxLayout()
        self.spin_target_art_w = QDoubleSpinBox()
        self.spin_target_art_w.setRange(1.0, 10000.0)
        self.spin_target_art_w.setValue(500.0)
        self.spin_target_art_w.setSuffix(" mm")
        self.chk_lock_art_aspect = QCheckBox("Lock Aspect")
        self.chk_lock_art_aspect.setChecked(True)
        btn_set_art_w = QPushButton("Set Artwork Width")
        btn_set_art_w.clicked.connect(self._on_apply_set_artwork_width)
        row_art_w.addWidget(self.spin_target_art_w)
        row_art_w.addWidget(self.chk_lock_art_aspect)
        fit_layout.addLayout(row_art_w)
        fit_layout.addWidget(btn_set_art_w)

        layout.addWidget(fit_group)

        # 3. Move, Rotate & Scale (Interactive & Numeric)
        tf_group = QGroupBox("Move, Rotate & Scale")
        tf_form = QFormLayout(tf_group)

        self.combo_tf_target = QComboBox()
        self.combo_tf_target.addItems(["All Artwork", "Selected Contour Only"])
        self.combo_tf_target.currentIndexChanged.connect(self._on_tf_target_changed)

        self.spin_tf_dx = QDoubleSpinBox()
        self.spin_tf_dx.setRange(-5000.0, 5000.0)
        self.spin_tf_dx.setValue(0.0)
        self.spin_tf_dx.setSuffix(" mm")

        self.spin_tf_dy = QDoubleSpinBox()
        self.spin_tf_dy.setRange(-5000.0, 5000.0)
        self.spin_tf_dy.setValue(0.0)
        self.spin_tf_dy.setSuffix(" mm")

        self.spin_tf_w = QDoubleSpinBox()
        self.spin_tf_w.setRange(0.0, 10000.0)
        self.spin_tf_w.setValue(0.0)
        self.spin_tf_w.setSpecialValueText("Auto")
        self.spin_tf_w.setSuffix(" mm")

        self.spin_tf_h = QDoubleSpinBox()
        self.spin_tf_h.setRange(0.0, 10000.0)
        self.spin_tf_h.setValue(0.0)
        self.spin_tf_h.setSpecialValueText("Auto")
        self.spin_tf_h.setSuffix(" mm")

        self.spin_tf_scale_pct = QDoubleSpinBox()
        self.spin_tf_scale_pct.setRange(1.0, 1000.0)
        self.spin_tf_scale_pct.setValue(100.0)
        self.spin_tf_scale_pct.setSuffix(" %")

        self.combo_tf_pivot = QComboBox()
        self.combo_tf_pivot.addItems(["center", "top_left", "top_right", "bottom_left", "bottom_right"])

        self.lbl_cur_orientation_val = QLabel("0.0°")
        self.lbl_cur_orientation_val.setStyleSheet("font-weight: bold; color: #38bdf8;")

        tf_form.addRow("Target:", self.combo_tf_target)
        tf_form.addRow("Move dX:", self.spin_tf_dx)
        tf_form.addRow("Move dY:", self.spin_tf_dy)
        tf_form.addRow("Target Width:", self.spin_tf_w)
        tf_form.addRow("Target Height:", self.spin_tf_h)
        tf_form.addRow("Scale %:", self.spin_tf_scale_pct)
        tf_form.addRow("Pivot:", self.combo_tf_pivot)
        tf_form.addRow("Orientation:", self.lbl_cur_orientation_val)

        row_tf_btns = QHBoxLayout()
        btn_apply_tf = QPushButton("Apply Move & Scale")
        btn_apply_tf.setStyleSheet("font-weight: bold;")
        btn_apply_tf.clicked.connect(self._on_apply_transform_move_scale)
        btn_flip_h = QPushButton("Flip H")
        btn_flip_h.clicked.connect(lambda: self._on_transform_flip("h"))
        btn_flip_v = QPushButton("Flip V")
        btn_flip_v.clicked.connect(lambda: self._on_transform_flip("v"))
        row_tf_btns.addWidget(btn_apply_tf)
        row_tf_btns.addWidget(btn_flip_h)
        row_tf_btns.addWidget(btn_flip_v)

        # 4. Relative vs Absolute Rotation Controls
        rot_group = QGroupBox("Rotation Semantics")
        rot_layout = QVBoxLayout(rot_group)

        row_rot_by = QHBoxLayout()
        row_rot_by.addWidget(QLabel("Rotate by:"))
        self.spin_rot_by = QDoubleSpinBox()
        self.spin_rot_by.setRange(-360.0, 360.0)
        self.spin_rot_by.setValue(0.0)
        self.spin_rot_by.setSuffix("°")
        btn_apply_rot_by = QPushButton("Apply")
        btn_apply_rot_by.clicked.connect(lambda: self._on_apply_rotate_by())
        btn_rot_p90 = QPushButton("+90°")
        btn_rot_p90.clicked.connect(lambda: self._on_apply_rotate_by(90.0))
        btn_rot_m90 = QPushButton("-90°")
        btn_rot_m90.clicked.connect(lambda: self._on_apply_rotate_by(-90.0))
        row_rot_by.addWidget(self.spin_rot_by)
        row_rot_by.addWidget(btn_apply_rot_by)
        rot_layout.addLayout(row_rot_by)
        row_rot_quick = QHBoxLayout()
        row_rot_quick.addWidget(btn_rot_p90)
        row_rot_quick.addWidget(btn_rot_m90)
        rot_layout.addLayout(row_rot_quick)

        row_rot_to = QHBoxLayout()
        row_rot_to.addWidget(QLabel("Set angle:"))
        self.spin_rot_to = QDoubleSpinBox()
        self.spin_rot_to.setRange(-360.0, 360.0)
        self.spin_rot_to.setValue(0.0)
        self.spin_rot_to.setSuffix("°")
        btn_apply_rot_to = QPushButton("Set TO")
        btn_apply_rot_to.setStyleSheet("font-weight: bold;")
        btn_apply_rot_to.clicked.connect(lambda: self._on_apply_rotate_to())
        btn_reset_rot = QPushButton("Reset to 0°")
        btn_reset_rot.clicked.connect(lambda: self._on_apply_rotate_to(0.0))
        row_rot_to.addWidget(self.spin_rot_to)
        row_rot_to.addWidget(btn_apply_rot_to)
        row_rot_to.addWidget(btn_reset_rot)
        rot_layout.addLayout(row_rot_to)

        layout.addWidget(tf_group)
        layout.addLayout(row_tf_btns)
        layout.addWidget(rot_group)
        layout.addStretch()
        return tab

    def _build_shape_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(6)

        # 0. Sculpt / Bend v2: User-Defined Selection, Pre-Deformation Readout, Symmetry & CNC Hazard Checks
        from cnc_vector_studio.geometry.shape_sculpt import SCULPT_REGION_PRESETS

        sculpt_group = QGroupBox("✨ Sculpt / Bend — Local Selection && Deformation")
        sc_layout = QVBoxLayout(sculpt_group)
        sc_layout.setSpacing(4)

        lbl_step1 = QLabel("1. SELECT AREA (MM)")
        lbl_step1.setStyleSheet("font-size: 10px; font-weight: bold; color: #0284c7;")
        sc_layout.addWidget(lbl_step1)

        self.combo_sculpt_tool = QComboBox()
        self.combo_sculpt_tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for t_id, t_lbl in (
            ("rectangle", "▭ Rectangle (Drag Box / mm)"),
            ("lasso", "➰ Lasso (Freehand Loop)"),
            ("contour", "⊙ Contour (Click Hole / Outer)"),
            ("boundary_segment", "⌒ Boundary Segment (Pt A → B)"),
            ("brush", "🖌️ Brush (Paint Influence)"),
            ("pin_box", "📌 Pin / Protect Box (Fixed)"),
        ):
            self.combo_sculpt_tool.addItem(t_lbl, t_id)
        self.combo_sculpt_tool.currentIndexChanged.connect(self._on_sculpt_inspector_tool_changed)
        sc_layout.addWidget(self.combo_sculpt_tool)

        self.lbl_sculpt_instruction = QLabel(
            "Rectangle: Drag a box anywhere on 2D canvas (or Alt+Drag). Drag corner handles to resize region independently."
        )
        self.lbl_sculpt_instruction.setWordWrap(True)
        self.lbl_sculpt_instruction.setStyleSheet(
            "font-size: 10.5px; color: #64748b; padding: 4px 6px; border: 1px solid #cbd5e1; border-radius: 4px;"
        )
        sc_layout.addWidget(self.lbl_sculpt_instruction)

        sc_zone_row = QHBoxLayout()
        sc_zone_row.addWidget(QLabel("Preset:"))
        self.combo_sculpt_zone = QComboBox()
        self.combo_sculpt_zone.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for pid, plbl in SCULPT_REGION_PRESETS:
            self.combo_sculpt_zone.addItem(plbl, pid)
        self.combo_sculpt_zone.currentIndexChanged.connect(self._on_sculpt_inspector_zone_changed)
        sc_zone_row.addWidget(self.combo_sculpt_zone, 1)
        sc_layout.addLayout(sc_zone_row)

        sc_sel_btns = QHBoxLayout()
        sc_sel_btns.setSpacing(4)
        for b_txt, b_act in (("Use Sel", "use_current_selection"), ("Invert", "invert"), ("Clear", "clear"), ("Clr Pins", "clear_pins")):
            b_w = QPushButton(b_txt)
            b_w.clicked.connect(lambda _c=False, a=b_act: self._on_sculpt_select_action(a))
            sc_sel_btns.addWidget(b_w)
        sc_layout.addLayout(sc_sel_btns)

        self.lbl_sculpt_affected = QLabel("Affected: — contours · — segs | Idle")
        self.lbl_sculpt_affected.setStyleSheet("font-size: 11px; font-weight: bold; color: #0284c7;")
        sc_layout.addWidget(self.lbl_sculpt_affected)

        sel_xywh_row = QHBoxLayout()
        sel_xywh_row.setSpacing(4)
        self.spin_sc_sel_x = QDoubleSpinBox()
        self.spin_sc_sel_y = QDoubleSpinBox()
        self.spin_sc_sel_w = QDoubleSpinBox()
        self.spin_sc_sel_h = QDoubleSpinBox()
        for sp_w, pref in (
            (self.spin_sc_sel_x, "X:"),
            (self.spin_sc_sel_y, "Y:"),
            (self.spin_sc_sel_w, "W:"),
            (self.spin_sc_sel_h, "H:"),
        ):
            sp_w.setRange(-2000.0, 4000.0)
            sp_w.setDecimals(1)
            sp_w.setPrefix(pref)
            sp_w.editingFinished.connect(self._on_sculpt_sel_box_spin_edited)
            sel_xywh_row.addWidget(sp_w)
        sc_layout.addLayout(sel_xywh_row)

        lbl_step2 = QLabel("2. BEHAVIOR, SCOPE & SYMMETRY")
        lbl_step2.setStyleSheet("font-size: 10px; font-weight: bold; color: #0284c7; margin-top: 3px;")
        sc_layout.addWidget(lbl_step2)

        sc_form = QFormLayout()
        sc_form.setSpacing(4)

        self.combo_sculpt_behavior = QComboBox()
        self.combo_sculpt_behavior.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_sculpt_behavior.addItem("Local Curve Region (Smooth Falloff)", "local_curve")
        self.combo_sculpt_behavior.addItem("Whole Contours (Rigid / Uniform)", "whole_contours")
        self.combo_sculpt_behavior.currentIndexChanged.connect(self._on_sculpt_spec_ui_changed)

        self.combo_sculpt_scope = QComboBox()
        self.combo_sculpt_scope.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_sculpt_scope.addItem("All Geometry in Region (Cut+Holes+Engrave)", "all")
        self.combo_sculpt_scope.addItem("Outer Boundary Only (Preserve Holes)", "outer_only")
        self.combo_sculpt_scope.addItem("Internal Openings Only", "openings_only")
        self.combo_sculpt_scope.addItem("Engraving Only", "engraving_only")
        self.combo_sculpt_scope.currentIndexChanged.connect(self._on_sculpt_spec_ui_changed)

        fb_row = QHBoxLayout()
        self.spin_sculpt_falloff = QDoubleSpinBox()
        self.spin_sculpt_falloff.setRange(0.0, 150.0)
        self.spin_sculpt_falloff.setValue(18.0)
        self.spin_sculpt_falloff.setSuffix(" mm")
        self.spin_sculpt_falloff.valueChanged.connect(self._on_sculpt_spec_ui_changed)
        self.spin_sculpt_brush_r = QDoubleSpinBox()
        self.spin_sculpt_brush_r.setRange(2.0, 150.0)
        self.spin_sculpt_brush_r.setValue(28.0)
        self.spin_sculpt_brush_r.setSuffix(" mm")
        self.spin_sculpt_brush_r.valueChanged.connect(self._on_sculpt_spec_ui_changed)
        fb_row.addWidget(QLabel("Falloff:"))
        fb_row.addWidget(self.spin_sculpt_falloff)
        fb_row.addWidget(QLabel("Brush R:"))
        fb_row.addWidget(self.spin_sculpt_brush_r)

        sc_form.addRow("Behavior:", self.combo_sculpt_behavior)
        sc_form.addRow("Scope:", self.combo_sculpt_scope)
        sc_form.addRow("Falloff/Brush:", fb_row)

        sc_chk_row = QHBoxLayout()
        self.chk_sculpt_pin_stem = QCheckBox("📌 Protect Shaft && Jesus")
        self.chk_sculpt_pin_stem.setChecked(True)
        self.chk_sculpt_pin_stem.toggled.connect(self._on_sculpt_spec_ui_changed)
        self.chk_sculpt_mirror = QCheckBox("🪞 Mirror Centerline")
        self.chk_sculpt_mirror.setChecked(False)
        self.chk_sculpt_mirror.toggled.connect(self._on_sculpt_mirror_changed)
        sc_chk_row.addWidget(self.chk_sculpt_pin_stem)
        sc_chk_row.addWidget(self.chk_sculpt_mirror)

        sym_row = QHBoxLayout()
        self.spin_sculpt_axis_x = QDoubleSpinBox()
        self.spin_sculpt_axis_x.setRange(-1000.0, 3000.0)
        self.spin_sculpt_axis_x.setDecimals(1)
        self.spin_sculpt_axis_x.setValue(275.0)
        self.spin_sculpt_axis_x.setSuffix(" mm")
        self.spin_sculpt_axis_x.valueChanged.connect(self._on_sculpt_spec_ui_changed)
        self.combo_sculpt_mirror_mode = QComboBox()
        self.combo_sculpt_mirror_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_sculpt_mirror_mode.addItem("Mirrored Displacement (Keep Engrave)", "displacement")
        self.combo_sculpt_mirror_mode.addItem("Copy Side Shape: Left → Right", "copy_left_to_right")
        self.combo_sculpt_mirror_mode.addItem("Copy Side Shape: Right → Left", "copy_right_to_left")
        self.combo_sculpt_mirror_mode.currentIndexChanged.connect(self._on_sculpt_spec_ui_changed)
        sym_row.addWidget(self.spin_sculpt_axis_x)
        sym_row.addWidget(self.combo_sculpt_mirror_mode, 1)
        sc_form.addRow("Protection:", sc_chk_row)
        sc_form.addRow("Axis / Mode:", sym_row)

        # STEP 3: TRANSFORM CONTROLS (SLIDERS + NUMERIC FIELDS)
        def _make_slider_spin_row(min_v: int, max_v: int, suffix: str):
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(min_v, max_v)
            sl.setValue(0)
            sp = QDoubleSpinBox()
            sp.setRange(float(min_v) * 2.0, float(max_v) * 2.0)
            sp.setDecimals(1)
            sp.setValue(0.0)
            sp.setSuffix(suffix)
            sp.setFixedWidth(78)
            sl.valueChanged.connect(lambda v: (sp.blockSignals(True), sp.setValue(float(v)), sp.blockSignals(False), self._on_sculpt_sliders_changed()))
            sp.valueChanged.connect(lambda v: (sl.blockSignals(True), sl.setValue(int(round(v))), sl.blockSignals(False), self._on_sculpt_sliders_changed()))
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(5)
            rl.addWidget(sl, 1)
            rl.addWidget(sp)
            return sl, sp, row_w

        move_row = QHBoxLayout()
        self.spin_sculpt_dx = QDoubleSpinBox()
        self.spin_sculpt_dx.setRange(-1000.0, 1000.0)
        self.spin_sculpt_dx.setDecimals(1)
        self.spin_sculpt_dx.setPrefix("ΔX ")
        self.spin_sculpt_dx.setSuffix(" mm")
        self.spin_sculpt_dx.valueChanged.connect(self._on_sculpt_sliders_changed)
        self.spin_sculpt_dy = QDoubleSpinBox()
        self.spin_sculpt_dy.setRange(-1000.0, 1000.0)
        self.spin_sculpt_dy.setDecimals(1)
        self.spin_sculpt_dy.setPrefix("ΔY ")
        self.spin_sculpt_dy.setSuffix(" mm")
        self.spin_sculpt_dy.valueChanged.connect(self._on_sculpt_sliders_changed)
        move_row.addWidget(self.spin_sculpt_dx)
        move_row.addWidget(self.spin_sculpt_dy)

        size_row = QHBoxLayout()
        self.spin_sculpt_target_w = QDoubleSpinBox()
        self.spin_sculpt_target_w.setRange(0.0, 3000.0)
        self.spin_sculpt_target_w.setSpecialValueText("Auto W")
        self.spin_sculpt_target_w.setDecimals(2)
        self.spin_sculpt_target_w.setSuffix(" mm")
        self.spin_sculpt_target_w.valueChanged.connect(self._on_sculpt_sliders_changed)
        self.spin_sculpt_target_h = QDoubleSpinBox()
        self.spin_sculpt_target_h.setRange(0.0, 3000.0)
        self.spin_sculpt_target_h.setSpecialValueText("Auto H")
        self.spin_sculpt_target_h.setDecimals(2)
        self.spin_sculpt_target_h.setSuffix(" mm")
        self.spin_sculpt_target_h.valueChanged.connect(self._on_sculpt_sliders_changed)
        size_row.addWidget(self.spin_sculpt_target_w)
        size_row.addWidget(self.spin_sculpt_target_h)

        self.slider_sculpt_stretch, self.spin_sculpt_stretch, row_sc_str = _make_slider_spin_row(-65, 85, "%")
        self.slider_sculpt_vscale, self.spin_sculpt_vscale, row_sc_vsc = _make_slider_spin_row(-60, 75, "%")
        self.slider_sculpt_bend, self.spin_sculpt_bend, row_sc_bend_inner = _make_slider_spin_row(-120, 120, " mm")
        self.combo_sculpt_bend_dir = QComboBox()
        self.combo_sculpt_bend_dir.addItem("Up/Dn", "up_down")
        self.combo_sculpt_bend_dir.addItem("L/R", "left_right")
        self.combo_sculpt_bend_dir.currentIndexChanged.connect(self._on_sculpt_sliders_changed)
        bend_wrap = QWidget()
        bw_l = QHBoxLayout(bend_wrap)
        bw_l.setContentsMargins(0, 0, 0, 0)
        bw_l.setSpacing(4)
        bw_l.addWidget(self.combo_sculpt_bend_dir)
        bw_l.addWidget(row_sc_bend_inner, 1)

        self.slider_sculpt_rot, self.spin_sculpt_rot, row_sc_rot = _make_slider_spin_row(-90, 90, "°")

        piv_row = QHBoxLayout()
        self.spin_sculpt_piv_x = QDoubleSpinBox()
        self.spin_sculpt_piv_x.setRange(-1000.0, 3000.0)
        self.spin_sculpt_piv_x.setDecimals(1)
        self.spin_sculpt_piv_x.setPrefix("X ")
        self.spin_sculpt_piv_x.setSuffix(" mm")
        self.spin_sculpt_piv_x.editingFinished.connect(self._on_sculpt_spec_ui_changed)
        self.spin_sculpt_piv_y = QDoubleSpinBox()
        self.spin_sculpt_piv_y.setRange(-1000.0, 3000.0)
        self.spin_sculpt_piv_y.setDecimals(1)
        self.spin_sculpt_piv_y.setPrefix("Y ")
        self.spin_sculpt_piv_y.setSuffix(" mm")
        self.spin_sculpt_piv_y.editingFinished.connect(self._on_sculpt_spec_ui_changed)
        piv_row.addWidget(self.spin_sculpt_piv_x)
        piv_row.addWidget(self.spin_sculpt_piv_y)

        self.spin_sculpt_smooth = QDoubleSpinBox()
        self.spin_sculpt_smooth.setRange(0.0, 10.0)
        self.spin_sculpt_smooth.setSingleStep(0.2)
        self.spin_sculpt_smooth.setValue(0.0)
        self.spin_sculpt_smooth.setSuffix(" mm")
        self.spin_sculpt_smooth.valueChanged.connect(self._on_sculpt_sliders_changed)

        # Keep hidden legacy flare/taper sliders so existing tests/references never fail
        self.slider_sculpt_flare = QSlider(Qt.Orientation.Horizontal)
        self.slider_sculpt_taper = QSlider(Qt.Orientation.Horizontal)
        self.lbl_sculpt_stretch = QLabel("0%")
        self.lbl_sculpt_bend = QLabel("0 mm")
        self.lbl_sculpt_flare = QLabel("0%")
        self.lbl_sculpt_vscale = QLabel("0%")
        self.lbl_sculpt_taper = QLabel("0%")

        sc_form.addRow("Move ΔX/ΔY:", move_row)
        sc_form.addRow("Resize W/H:", size_row)
        sc_form.addRow("Stretch X:", row_sc_str)
        sc_form.addRow("Stretch Y:", row_sc_vsc)
        sc_form.addRow("Bend:", bend_wrap)
        sc_form.addRow("Rotate:", row_sc_rot)
        sc_form.addRow("Pivot:", piv_row)
        sc_form.addRow("Smooth Tol:", self.spin_sculpt_smooth)
        sc_layout.addLayout(sc_form)

        sc_btn_row = QHBoxLayout()
        self.btn_sculpt_apply = QPushButton("✓ Apply (Enter)")
        self.btn_sculpt_apply.setStyleSheet("font-weight: bold; background-color: #059669; color: #ffffff;")
        self.btn_sculpt_apply.clicked.connect(self._on_commit_sculpt_sliders)

        self.btn_sculpt_reset = QPushButton("↺ Reset")
        self.btn_sculpt_reset.clicked.connect(self._on_reset_sculpt_sliders)

        self.btn_sculpt_cancel = QPushButton("✕ Cancel (Esc)")
        self.btn_sculpt_cancel.setStyleSheet("color: #dc2626; font-weight: bold;")
        self.btn_sculpt_cancel.clicked.connect(self._on_reset_sculpt_sliders)

        sc_btn_row.addWidget(self.btn_sculpt_apply)
        sc_btn_row.addWidget(self.btn_sculpt_reset)
        sc_btn_row.addWidget(self.btn_sculpt_cancel)
        sc_layout.addLayout(sc_btn_row)

        self.btn_sculpt_canvas_toggle = QPushButton("🖐️ Toggle Interactive 2D Sculpt Mode (W)")
        self.btn_sculpt_canvas_toggle.clicked.connect(lambda: self.btn_sculpt_mode.setChecked(not self.btn_sculpt_mode.isChecked()))
        sc_layout.addWidget(self.btn_sculpt_canvas_toggle)

        self.list_sculpt_hazards = QListWidget()
        self.list_sculpt_hazards.setMaximumHeight(95)
        self.list_sculpt_hazards.setVisible(False)
        self.list_sculpt_hazards.itemClicked.connect(self._on_clearance_item_clicked)
        sc_layout.addWidget(self.list_sculpt_hazards)

        layout.addWidget(sculpt_group)

        # 1. Selected Contour Inspector
        insp_group = QGroupBox("Selected Contour Inspector")
        i_layout = QVBoxLayout(insp_group)

        self.lbl_sel_contour_title = QLabel("Contour: None (Click in Canvas)")
        self.lbl_sel_contour_title.setStyleSheet("font-weight: bold; color: #38bdf8;")
        self.lbl_sel_contour_stats = QLabel("Nodes: — | Handles: — | Extent: — | Circularity: —")
        self.lbl_sel_contour_stats.setWordWrap(True)
        i_layout.addWidget(self.lbl_sel_contour_title)
        i_layout.addWidget(self.lbl_sel_contour_stats)

        row_simp = QHBoxLayout()
        row_simp.addWidget(QLabel("Simplify Tol (mm):"))
        self.spin_shape_simp_tol_mm = QDoubleSpinBox()
        self.spin_shape_simp_tol_mm.setRange(0.01, 50.0)
        self.spin_shape_simp_tol_mm.setValue(0.5)
        self.spin_shape_simp_tol_mm.setSuffix(" mm")
        btn_simp_contour = QPushButton("Simplify")
        btn_simp_contour.clicked.connect(self._on_simplify_selected_contour_mm)
        btn_fit_circle = QPushButton("Fit Circle")
        btn_fit_circle.clicked.connect(self._on_fit_true_circle_selected)
        row_simp.addWidget(self.spin_shape_simp_tol_mm)
        row_simp.addWidget(btn_simp_contour)
        row_simp.addWidget(btn_fit_circle)
        i_layout.addLayout(row_simp)

        layout.addWidget(insp_group)

        # 2. Canonical Shape Suggestions
        sug_group = QGroupBox("Shape Suggestions")
        s_layout = QVBoxLayout(sug_group)
        btn_suggest = QPushButton("💡 Suggest Clean Shapes")
        btn_suggest.setStyleSheet("font-weight: bold;")
        btn_suggest.clicked.connect(self._on_request_shape_suggestions)
        s_layout.addWidget(btn_suggest)

        self.list_shape_suggestions = QListWidget()
        self.list_shape_suggestions.setMaximumHeight(90)
        self.list_shape_suggestions.itemClicked.connect(self._on_shape_suggestion_item_clicked)
        s_layout.addWidget(self.list_shape_suggestions)
        layout.addWidget(sug_group)

        # 3. Candidate Shape Parameter Editor
        param_group = QGroupBox("Candidate Shape Parameters")
        p_form = QFormLayout(param_group)

        self.combo_clean_shape_type = QComboBox()
        self.combo_clean_shape_type.addItems([
            "circle",
            "rectangle",
            "rotated_rectangle",
            "square",
            "diamond",
            "ellipse",
            "rounded_rectangle",
            "slot",
        ])
        self.combo_clean_shape_type.currentTextChanged.connect(self._on_shape_type_combo_changed)

        self.spin_cand_w = QDoubleSpinBox()
        self.spin_cand_w.setRange(0.01, 5000.0)
        self.spin_cand_w.setValue(20.0)
        self.spin_cand_w.setSuffix(" mm")
        self.spin_cand_w.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_cand_h = QDoubleSpinBox()
        self.spin_cand_h.setRange(0.01, 5000.0)
        self.spin_cand_h.setValue(20.0)
        self.spin_cand_h.setSuffix(" mm")
        self.spin_cand_h.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_cand_rot = QDoubleSpinBox()
        self.spin_cand_rot.setRange(-360.0, 360.0)
        self.spin_cand_rot.setValue(0.0)
        self.spin_cand_rot.setSuffix("°")
        self.spin_cand_rot.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_cand_radius = QDoubleSpinBox()
        self.spin_cand_radius.setRange(0.0, 500.0)
        self.spin_cand_radius.setValue(5.0)
        self.spin_cand_radius.setSuffix(" mm")
        self.spin_cand_radius.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_cand_dx = QDoubleSpinBox()
        self.spin_cand_dx.setRange(-500.0, 500.0)
        self.spin_cand_dx.setValue(0.0)
        self.spin_cand_dx.setSuffix(" mm")
        self.spin_cand_dx.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_cand_dy = QDoubleSpinBox()
        self.spin_cand_dy.setRange(-500.0, 500.0)
        self.spin_cand_dy.setValue(0.0)
        self.spin_cand_dy.setSuffix(" mm")
        self.spin_cand_dy.valueChanged.connect(self._on_candidate_param_changed)

        self.spin_max_dev_tol = QDoubleSpinBox()
        self.spin_max_dev_tol.setRange(0.01, 100.0)
        self.spin_max_dev_tol.setValue(0.2)
        self.spin_max_dev_tol.setSingleStep(0.05)
        self.spin_max_dev_tol.setSuffix(" mm")
        self.spin_max_dev_tol.setToolTip("Review threshold (0.2 mm default) — Review warning only, not a machining or structural guarantee.")

        p_form.addRow("Shape Type:", self.combo_clean_shape_type)
        p_form.addRow("Width / Diam:", self.spin_cand_w)
        p_form.addRow("Height:", self.spin_cand_h)
        p_form.addRow("Rotation:", self.spin_cand_rot)
        p_form.addRow("Corner Radius:", self.spin_cand_radius)
        p_form.addRow("Offset dX:", self.spin_cand_dx)
        p_form.addRow("Offset dY:", self.spin_cand_dy)
        p_form.addRow("Review Threshold (mm):", self.spin_max_dev_tol)

        layout.addWidget(param_group)

        # Action Buttons
        btn_row1 = QHBoxLayout()
        self.btn_preview_shape = QPushButton("👁️ Preview Shape")
        self.btn_preview_shape.setStyleSheet("font-weight: bold; color: #06b6d4;")
        self.btn_preview_shape.clicked.connect(self._on_preview_clean_shape)

        self.btn_cancel_shape = QPushButton("❌ Cancel Preview")
        self.btn_cancel_shape.clicked.connect(self._on_cancel_clean_shape_preview)
        btn_row1.addWidget(self.btn_preview_shape)
        btn_row1.addWidget(self.btn_cancel_shape)
        layout.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.btn_apply_shape = QPushButton("✓ Apply Shape Replacement")
        self.btn_apply_shape.setStyleSheet("font-weight: bold; background-color: #065f46; color: #a7f3d0;")
        self.btn_apply_shape.clicked.connect(self._on_apply_clean_shape)

        btn_undo = QPushButton("↩️ Undo")
        btn_undo.clicked.connect(self._on_undo)
        btn_row2.addWidget(self.btn_apply_shape)
        btn_row2.addWidget(btn_undo)
        layout.addLayout(btn_row2)

        self.lbl_shape_result = QLabel("")
        self.lbl_shape_result.setWordWrap(True)
        self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #a7f3d0;")
        layout.addWidget(self.lbl_shape_result)

        # Engraving Text Tool (Amharic / Ge'ez / Latin -> Pure Bézier Curves)
        from cnc_vector_studio.geometry.text_vectors import list_available_cnc_fonts
        from PySide6.QtWidgets import QLineEdit

        txt_group = QGroupBox("Engraving Text (Amharic / Ge'ez / Latin → Curves)")
        txt_form = QFormLayout(txt_group)
        txt_form.setSpacing(5)

        self.txt_engrave_input = QLineEdit()
        self.txt_engrave_input.setPlaceholderText("e.g. መስቀል or St. George 2026")

        self.combo_text_font = QComboBox()
        self.combo_text_font.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for fam in list_available_cnc_fonts()[:45]:
            self.combo_text_font.addItem(fam)

        self.spin_text_height_mm = QDoubleSpinBox()
        self.spin_text_height_mm.setRange(3.0, 250.0)
        self.spin_text_height_mm.setValue(18.0)
        self.spin_text_height_mm.setSuffix(" mm")

        self.combo_text_placement = QComboBox()
        self.combo_text_placement.addItem("Cross Pedestal Base (Auto)", "pedestal")
        self.combo_text_placement.addItem("Canvas Center", "center")
        self.combo_text_placement.addItem("Custom X / Y (mm)", "custom")

        self.spin_text_x_mm = QDoubleSpinBox()
        self.spin_text_x_mm.setRange(0.0, 3000.0)
        self.spin_text_x_mm.setValue(275.0)
        self.spin_text_x_mm.setSuffix(" mm")

        self.spin_text_y_mm = QDoubleSpinBox()
        self.spin_text_y_mm.setRange(0.0, 3000.0)
        self.spin_text_y_mm.setValue(810.0)
        self.spin_text_y_mm.setSuffix(" mm")

        row_txy = QWidget()
        txy_l = QHBoxLayout(row_txy)
        txy_l.setContentsMargins(0, 0, 0, 0)
        txy_l.setSpacing(4)
        txy_l.addWidget(self.spin_text_x_mm)
        txy_l.addWidget(self.spin_text_y_mm)
        row_txy.setVisible(False)
        self.combo_text_placement.currentIndexChanged.connect(
            lambda _i: row_txy.setVisible(self.combo_text_placement.currentData() == "custom")
        )

        self.combo_text_layer = QComboBox()
        self.combo_text_layer.addItem("Shallow Engraving (Blue Layer)", "layer_engrave")
        self.combo_text_layer.addItem("Through Cuts (Cut Layer)", "layer_cut")

        self.btn_add_text_vec = QPushButton("✒️ + Add Text as CNC Vectors")
        self.btn_add_text_vec.setStyleSheet("font-weight: bold; background-color: #0284c7; color: #ffffff;")
        self.btn_add_text_vec.clicked.connect(self._on_add_engraving_text)

        txt_form.addRow("Text:", self.txt_engrave_input)
        txt_form.addRow("Font:", self.combo_text_font)
        txt_form.addRow("Height:", self.spin_text_height_mm)
        txt_form.addRow("Place:", self.combo_text_placement)
        txt_form.addRow("X / Y:", row_txy)
        txt_form.addRow("Layer:", self.combo_text_layer)
        txt_form.addRow(self.btn_add_text_vec)
        layout.addWidget(txt_group)

        layout.addStretch()
        return tab

    def _build_tooling_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(6)

        lbl_provisional = QLabel(
            "⚠️ Provisional Setup Notice: 24.0 mm stock thickness and tool parameters are provisional defaults — "
            "operator must caliper actual plank thickness & bit diameter before machining."
        )
        lbl_provisional.setWordWrap(True)
        lbl_provisional.setStyleSheet(
            "background-color: #fffbeb; color: #92400e; border: 1px solid #d97706; border-radius: 5px; padding: 6px; font-size: 11px;"
        )
        layout.addWidget(lbl_provisional)

        # 1. Cutter-Center Accessibility & Residual Audit
        clearance_group = QGroupBox("Cutter-Center Accessibility && Residual Audit")
        c_layout = QVBoxLayout(clearance_group)
        self.lbl_clearance_stale_banner = QLabel("⚠️ Out of Date — Geometry edited; click Check Single or Full Audit to recalculate.")
        self.lbl_clearance_stale_banner.setWordWrap(True)
        self.lbl_clearance_stale_banner.setStyleSheet(
            "background-color: #7f1d1d; color: #fecaca; padding: 4px 6px; border-radius: 4px; font-weight: bold; font-size: 10.5px;"
        )
        self.lbl_clearance_stale_banner.setVisible(False)
        c_layout.addWidget(self.lbl_clearance_stale_banner)
        c_row = QHBoxLayout()
        c_row.addWidget(QLabel("Cutter:"))
        self.combo_cutter_diam = QComboBox()
        self.combo_cutter_diam.addItems([
            "6.35 mm (1/4\" Flat Endmill)",
            "6.0 mm (Metric 6.0 mm Endmill)",
            "3.175 mm (1/8\" Endmill)",
            "3.0 mm (Metric 3.0 mm Endmill)",
            "2.0 mm (Detail 2.0 mm Endmill)",
            "1.932 mm (60° V-Bit at 1.5mm Depth)",
        ])
        btn_check_clearance = QPushButton("Check Single")
        btn_check_clearance.setStyleSheet("font-weight: bold;")
        btn_check_clearance.clicked.connect(self._on_check_cutter_clearance)

        self.btn_inspect_all_cutters = QPushButton("🔍 Full 6-Cutter Audit")
        self.btn_inspect_all_cutters.setStyleSheet(
            "QPushButton { background-color: #0369a1; color: #ffffff; font-weight: bold; } "
            "QPushButton:hover { background-color: #38bdf8; color: #0f172a; }"
        )
        self.btn_inspect_all_cutters.clicked.connect(self._on_inspect_all_cutters)

        c_layout.addWidget(self.combo_cutter_diam)

        c_btn_row = QHBoxLayout()
        btn_check_clearance = QPushButton("Check Single")
        btn_check_clearance.setStyleSheet("font-weight: bold;")
        btn_check_clearance.clicked.connect(self._on_check_cutter_clearance)

        self.btn_inspect_all_cutters = QPushButton("🔍 Full 6-Cutter Audit")
        self.btn_inspect_all_cutters.setStyleSheet(
            "QPushButton { background-color: #0369a1; color: #ffffff; font-weight: bold; } "
            "QPushButton:hover { background-color: #38bdf8; color: #0f172a; }"
        )
        self.btn_inspect_all_cutters.clicked.connect(self._on_inspect_all_cutters)

        c_btn_row.addWidget(btn_check_clearance)
        c_btn_row.addWidget(self.btn_inspect_all_cutters)
        c_layout.addLayout(c_btn_row)

        self.txt_clearance_report = QTextEdit()
        self.txt_clearance_report.setReadOnly(True)
        self.txt_clearance_report.setMaximumHeight(74)
        self.txt_clearance_report.setPlaceholderText("Select cutter diameter and click Check Single...")
        c_layout.addWidget(self.txt_clearance_report)

        self.list_clearance_items = QListWidget()
        self.list_clearance_items.setMaximumHeight(125)
        self.list_clearance_items.setToolTip("Click any flagged contour to select, highlight, and tightly frame it on the 2D canvas")
        self.list_clearance_items.itemClicked.connect(self._on_clearance_item_clicked)
        self.list_clearance_items.setVisible(False)
        c_layout.addWidget(self.list_clearance_items)
        layout.addWidget(clearance_group)

        # 2. Retained Wood Bridges
        bridge_group = QGroupBox("Retained Wood Bridges (< 35 mm Pairs)")
        b_layout = QVBoxLayout(bridge_group)
        b_row = QHBoxLayout()
        b_row.addWidget(QLabel("Min Bridge:"))
        self.spin_min_bridge_mm = QDoubleSpinBox()
        self.spin_min_bridge_mm.setRange(0.5, 20.0)
        self.spin_min_bridge_mm.setValue(3.0)
        self.spin_min_bridge_mm.setSuffix(" mm")
        btn_check_bridges = QPushButton("🪵 Measure Wood Bridges")
        btn_check_bridges.clicked.connect(self._on_measure_wood_bridges)
        b_row.addWidget(self.spin_min_bridge_mm)
        b_row.addWidget(btn_check_bridges)
        b_layout.addLayout(b_row)

        self.txt_bridge_report = QTextEdit()
        self.txt_bridge_report.setReadOnly(True)
        self.txt_bridge_report.setMaximumHeight(70)
        self.txt_bridge_report.setPlaceholderText("Click Measure Wood Bridges to inspect web thickness...")
        b_layout.addWidget(self.txt_bridge_report)

        self.list_bridge_items = QListWidget()
        self.list_bridge_items.setMaximumHeight(125)
        self.list_bridge_items.setToolTip("Click any bridge pair to highlight and focus its exact location on the 2D canvas")
        self.list_bridge_items.itemClicked.connect(self._on_bridge_item_clicked)
        self.list_bridge_items.setVisible(False)
        b_layout.addWidget(self.list_bridge_items)
        layout.addWidget(bridge_group)

        # 3. Matching Crown Finial Workflow
        crown_group = QGroupBox("Matching Crown Finial Workflow")
        cr_layout = QVBoxLayout(crown_group)
        lbl_crown_info = QLabel("Replicate master top crown finial to left and right arms with locked attachment bases.")
        lbl_crown_info.setWordWrap(True)
        lbl_crown_info.setStyleSheet("color: #94a3b8; font-size: 11px;")
        cr_layout.addWidget(lbl_crown_info)

        cr_row = QHBoxLayout()
        btn_crown_prev = QPushButton("👁️ Preview Rotated Copies")
        btn_crown_prev.clicked.connect(lambda: self._on_crown_workflow(apply=False))
        btn_crown_apply = QPushButton("Apply Crown Copies")
        btn_crown_apply.clicked.connect(lambda: self._on_crown_workflow(apply=True))
        cr_row.addWidget(btn_crown_prev)
        cr_row.addWidget(btn_crown_apply)
        cr_layout.addLayout(cr_row)
        layout.addWidget(crown_group)

        # 4. CAM Toolpaths & 3-Axis Simulation
        cam_group = QGroupBox("CAM Toolpath Generation && Job Setup")
        cam_layout = QVBoxLayout(cam_group)

        # Job configuration form
        cam_form = QFormLayout()
        self.spin_cam_stock_thick = QDoubleSpinBox()
        self.spin_cam_stock_thick.setRange(1.0, 150.0)
        self.spin_cam_stock_thick.setValue(24.0)
        self.spin_cam_stock_thick.setSuffix(" mm")
        self.spin_cam_stock_thick.setToolTip("Measured stock thickness for Z-depth & 3D model (e.g. 25.0 mm = 2.50 cm)")
        self.lbl_cam_thick_cm = QLabel("= 2.40 cm")
        self.lbl_cam_thick_cm.setObjectName("inspector_help_text")
        self.spin_cam_stock_thick.valueChanged.connect(self._on_cam_live_depth_changed)

        row_cam_th = QHBoxLayout()
        row_cam_th.setSpacing(6)
        row_cam_th.addWidget(self.spin_cam_stock_thick, 1)
        row_cam_th.addWidget(self.lbl_cam_thick_cm)

        self.combo_cam_zzero = QComboBox()
        self.combo_cam_zzero.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_cam_zzero.addItems([
            "stock_top (Z=0 at Stock Surface)",
            "spoilboard (Z=0 at Spoilboard Bed)",
        ])
        self.combo_cam_zzero.setToolTip("Z-Zero touch-off reference plane")

        self.spin_cam_safe_z = QDoubleSpinBox()
        self.spin_cam_safe_z.setRange(1.0, 50.0)
        self.spin_cam_safe_z.setValue(10.0)
        self.spin_cam_safe_z.setSuffix(" mm")

        self.spin_cam_tabs = QSpinBox()
        self.spin_cam_tabs.setRange(0, 32)
        self.spin_cam_tabs.setValue(8)
        self.spin_cam_tabs.setToolTip("Smart straight-edge hold-down tabs on outer perimeter pass")

        self.combo_cam_dialect = QComboBox()
        self.combo_cam_dialect.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for label_txt, d_id in (
            ("Mach3 / RichAuto DSP (.tap — Router Safe)", "mach3"),
            ("Mach4 CNC (.tap)", "mach4"),
            ("Universal Standard / GRBL (.nc)", "grbl"),
            ("LinuxCNC (.ngc)", "linuxcnc"),
            ("Masso CNC (.cnc)", "masso"),
        ):
            self.combo_cam_dialect.addItem(label_txt, d_id)

        cam_form.addRow("Stock Thickness:", row_cam_th)
        cam_form.addRow("Z-Zero Plane:", self.combo_cam_zzero)
        cam_form.addRow("Safe Rapid Z:", self.spin_cam_safe_z)
        cam_form.addRow("Perimeter Tabs:", self.spin_cam_tabs)
        cam_form.addRow("Machine Post:", self.combo_cam_dialect)
        cam_layout.addLayout(cam_form)

        # Per-Stage Tool, Depth & Carve Selector (Simple 3-Stage Cross Setup)
        from cnc_vector_studio.domain.models import get_standard_tool_library
        std_tools = get_standard_tool_library()

        stage_group = QGroupBox("Per-Stage Bits & Depths (By Layer)")
        st_form = QFormLayout(stage_group)
        st_form.setSpacing(5)

        self.combo_op1_tool = QComboBox()
        self.combo_op1_tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_op2_tool = QComboBox()
        self.combo_op2_tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_op3_tool = QComboBox()
        self.combo_op3_tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

        for t in std_tools:
            short_lbl = f"{t.name} (Ø{t.diameter_mm:g}mm, LOC {t.cutting_length_mm:g}mm)"
            self.combo_op1_tool.addItem(short_lbl, t.tool_id)
            self.combo_op2_tool.addItem(short_lbl, t.tool_id)
            self.combo_op3_tool.addItem(short_lbl, t.tool_id)

        idx_op1 = self.combo_op1_tool.findData("T01_60V")
        if idx_op1 >= 0:
            self.combo_op1_tool.setCurrentIndex(idx_op1)
        idx_op2 = self.combo_op2_tool.findData("T08_3175_LONG_EM")
        if idx_op2 >= 0:
            self.combo_op2_tool.setCurrentIndex(idx_op2)
        idx_op3 = self.combo_op3_tool.findData("T09_635_DOWNCUT_EM")
        if idx_op3 >= 0:
            self.combo_op3_tool.setCurrentIndex(idx_op3)

        self.combo_op1_mode = QComboBox()
        self.combo_op1_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_op1_mode.addItem("Outline Groove (Fast Border)", "engrave_follow")
        self.combo_op1_mode.addItem("Pocket / Flat Clear (Carve Inside)", "engrave_pocket")

        self.combo_op1_mode.currentIndexChanged.connect(self._on_cam_live_depth_changed)

        self.spin_op1_depth = QDoubleSpinBox()
        self.spin_op1_depth.setRange(0.2, 50.0)
        self.spin_op1_depth.setSingleStep(0.25)
        self.spin_op1_depth.setValue(1.5)
        self.spin_op1_depth.setSuffix(" mm")
        self.lbl_op1_depth_cm = QLabel("= 0.15 cm")
        self.lbl_op1_depth_cm.setObjectName("inspector_help_text")
        self.spin_op1_depth.valueChanged.connect(self._on_cam_live_depth_changed)
        row_op1_d = QHBoxLayout()
        row_op1_d.setSpacing(6)
        row_op1_d.addWidget(self.spin_op1_depth, 1)
        row_op1_d.addWidget(self.lbl_op1_depth_cm)

        self.spin_op2_stepdown = QDoubleSpinBox()
        self.spin_op2_stepdown.setRange(0.5, 25.0)
        self.spin_op2_stepdown.setSingleStep(0.5)
        self.spin_op2_stepdown.setValue(3.0)
        self.spin_op2_stepdown.setSuffix(" mm/pass")

        self.spin_op3_stepdown = QDoubleSpinBox()
        self.spin_op3_stepdown.setRange(0.5, 25.0)
        self.spin_op3_stepdown.setSingleStep(0.5)
        self.spin_op3_stepdown.setValue(3.5)
        self.spin_op3_stepdown.setSuffix(" mm/pass")

        self.combo_op1_tool.currentIndexChanged.connect(self._on_cam_live_depth_changed)
        self.combo_op2_tool.currentIndexChanged.connect(self._on_cam_live_depth_changed)
        self.combo_op3_tool.currentIndexChanged.connect(self._on_cam_live_depth_changed)
        self.spin_cam_tabs.valueChanged.connect(self._on_cam_live_depth_changed)

        st_form.addRow("1. Engrave Bit:", self.combo_op1_tool)
        st_form.addRow("   Engrave Mode:", self.combo_op1_mode)
        st_form.addRow("   Engrave Depth:", row_op1_d)
        st_form.addRow("2. Inner Holes Bit:", self.combo_op2_tool)
        st_form.addRow("   Holes Stepdown:", self.spin_op2_stepdown)
        st_form.addRow("3. Outer Cut Bit:", self.combo_op3_tool)
        st_form.addRow("   Outer Stepdown:", self.spin_op3_stepdown)
        cam_layout.addWidget(stage_group)

        # Release State and Stale Status Banner
        self.lbl_cam_release_banner = QLabel("State:Not generated")
        self.lbl_cam_release_banner.setStyleSheet(
            "QLabel { background-color: #334155; color: #facc15; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 11px; }"
        )
        cam_layout.addWidget(self.lbl_cam_release_banner)

        c_act_row = QVBoxLayout()
        c_act_row.setSpacing(5)
        self.btn_gen_cam = QPushButton("⚙️ Generate Multi-Op CAM")
        self.btn_gen_cam.setStyleSheet("font-weight: bold; background-color: #0d9488; color: #ffffff;")
        self.btn_gen_cam.clicked.connect(self._on_generate_cam_toolpaths)
        self.btn_sim_cam = QPushButton("🛡️ 3-Axis Simulation & Safety Check")
        self.btn_sim_cam.setStyleSheet("font-weight: bold; background-color: #0369a1; color: #ffffff;")
        self.btn_sim_cam.clicked.connect(self._on_simulate_cam_toolpaths)
        self.btn_open_3d_cam = QPushButton("🧊 Toggle 3D Model & Color Preview")
        self.btn_open_3d_cam.setStyleSheet("font-weight: bold; background-color: #7c3aed; color: #ffffff;")
        self.btn_open_3d_cam.setToolTip("Inspect 3D carved Cross thickness (mm/cm), wood grain, and paint infill colors")
        self.btn_open_3d_cam.clicked.connect(lambda: self.btn_toggle_3d.toggle())

        c_act_row.addWidget(self.btn_gen_cam)
        c_act_row.addWidget(self.btn_sim_cam)
        c_act_row.addWidget(self.btn_open_3d_cam)
        cam_layout.addLayout(c_act_row)

        self.txt_cam_report = QTextEdit()
        self.txt_cam_report.setReadOnly(True)
        self.txt_cam_report.setMaximumHeight(110)
        self.txt_cam_report.setPlaceholderText("Generate toolpaths or run simulation to view CAM verification report...")
        cam_layout.addWidget(self.txt_cam_report)
        layout.addWidget(cam_group)

        # 5. Split-Operator & Full Trusted Handover Packages
        pkg_group = QGroupBox("USB Export: Split-Operator or Full Handover")
        pkg_layout = QVBoxLayout(pkg_group)
        pkg_layout.setSpacing(6)

        lbl_scope = QLabel("Select stages to include on USB (protect full design or hand over all):")
        lbl_scope.setWordWrap(True)
        lbl_scope.setObjectName("inspector_help_text")
        pkg_layout.addWidget(lbl_scope)

        self.combo_export_scope = QComboBox()
        self.combo_export_scope.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_export_scope.addItem(
            "Full Job — All Stages (Trusted Operator)",
            ["OP01_ENGRAVE", "OP02_CUTOUTS", "OP03_PERIMETER"],
        )
        self.combo_export_scope.addItem(
            "Operator 1 — Engrave + Inner Holes Only (No Outer Cut)",
            ["OP01_ENGRAVE", "OP02_CUTOUTS"],
        )
        self.combo_export_scope.addItem(
            "Operator 1A — Blue Engraving Only",
            ["OP01_ENGRAVE"],
        )
        self.combo_export_scope.addItem(
            "Operator 1B — Inner Cutouts Only",
            ["OP02_CUTOUTS"],
        )
        self.combo_export_scope.addItem(
            "Operator 2 — Final Outer Profile Only (With Tabs)",
            ["OP03_PERIMETER"],
        )
        pkg_layout.addWidget(self.combo_export_scope)

        self.chk_include_stage_vectors = QCheckBox("Also include stage-only DXF & SVG (+ locked 0,0 Stock Frame)")
        self.chk_include_stage_vectors.setChecked(False)
        self.chk_include_stage_vectors.setToolTip(
            "Unchecked = G-code + Setup Sheet only.\n"
            "Checked = Adds DXF & SVG containing ONLY the selected stage(s) plus a 0,0 Stock Datum rectangle so VCarve/Fusion cannot shift alignment."
        )
        pkg_layout.addWidget(self.chk_include_stage_vectors)

        self.btn_op_handoff = QPushButton("📦 Save Operator / Split USB ZIP...")
        self.btn_op_handoff.setToolTip("Save selected stage(s) as plug-and-play USB ZIP (Mach3 .tap / .nc + Setup Sheet)")
        self.btn_op_handoff.setStyleSheet("font-weight: bold; background-color: #15803d; color: #ffffff;")
        self.btn_op_handoff.clicked.connect(self._on_export_operator_usb_package)

        self.btn_eng_handoff = QPushButton("🎁 Save Full Master Handover ZIP (Trusted)...")
        self.btn_eng_handoff.setToolTip("Complete handover for a trusted partner: Full DXF, SVG, G-code, Setup Sheet & .cncvector archive")
        self.btn_eng_handoff.setStyleSheet("font-weight: bold; background-color: #4338ca; color: #ffffff;")
        self.btn_eng_handoff.clicked.connect(self._on_export_owner_package)

        pkg_layout.addWidget(self.btn_op_handoff)
        pkg_layout.addWidget(self.btn_eng_handoff)
        layout.addWidget(pkg_group)

        # 6. Private Owner Job Cost & Client Price Estimator (Never exported to CNC operators)
        cost_group = QGroupBox("Private Job Cost & Price Estimator (Owner Only)")
        cost_form = QFormLayout(cost_group)
        cost_form.setSpacing(5)

        self.combo_cost_currency = QComboBox()
        self.combo_cost_currency.addItems(["ETB (Ethiopian Birr)", "USD ($)"])
        self.combo_cost_currency.currentIndexChanged.connect(self._recompute_job_cost_ui)

        self.spin_cost_hourly = QDoubleSpinBox()
        self.spin_cost_hourly.setRange(0.0, 1000000.0)
        self.spin_cost_hourly.setDecimals(0)
        self.spin_cost_hourly.setSingleStep(100.0)
        self.spin_cost_hourly.setValue(1500.0)
        self.spin_cost_hourly.setToolTip("CNC router shop rate per hour")
        self.spin_cost_hourly.valueChanged.connect(self._recompute_job_cost_ui)

        self.spin_cost_timber = QDoubleSpinBox()
        self.spin_cost_timber.setRange(0.0, 1000000.0)
        self.spin_cost_timber.setDecimals(0)
        self.spin_cost_timber.setSingleStep(250.0)
        self.spin_cost_timber.setValue(4500.0)
        self.spin_cost_timber.setToolTip("Hardwood plank cost (e.g. Wanza / Oak / Walnut)")
        self.spin_cost_timber.valueChanged.connect(self._recompute_job_cost_ui)

        self.spin_cost_finish = QDoubleSpinBox()
        self.spin_cost_finish.setRange(0.0, 1000000.0)
        self.spin_cost_finish.setDecimals(0)
        self.spin_cost_finish.setSingleStep(100.0)
        self.spin_cost_finish.setValue(800.0)
        self.spin_cost_finish.setToolTip("Sanding, sealer, oil/varnish, and paint infill labor")
        self.spin_cost_finish.valueChanged.connect(self._recompute_job_cost_ui)

        self.spin_cost_margin = QDoubleSpinBox()
        self.spin_cost_margin.setRange(0.0, 85.0)
        self.spin_cost_margin.setDecimals(0)
        self.spin_cost_margin.setSingleStep(5.0)
        self.spin_cost_margin.setValue(35.0)
        self.spin_cost_margin.setSuffix(" %")
        self.spin_cost_margin.valueChanged.connect(self._recompute_job_cost_ui)

        self.lbl_cost_summary = QLabel("Generate CAM to include exact router cycle time.")
        self.lbl_cost_summary.setWordWrap(True)
        self.lbl_cost_summary.setStyleSheet(
            "background-color: #0f172a; color: #e2e8f0; padding: 7px 9px; border-radius: 6px; font-size: 11px;"
        )

        cost_form.addRow("Currency:", self.combo_cost_currency)
        cost_form.addRow("Router / hr:", self.spin_cost_hourly)
        cost_form.addRow("Timber Blank:", self.spin_cost_timber)
        cost_form.addRow("Varnish & Labor:", self.spin_cost_finish)
        cost_form.addRow("Profit Margin:", self.spin_cost_margin)
        cost_form.addRow(self.lbl_cost_summary)
        layout.addWidget(cost_group)

        layout.addStretch()
        return tab

    def _build_cnc_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        size_group = QGroupBox("Physical Output Size")
        s_form = QFormLayout(size_group)
        self.spin_width_mm = QDoubleSpinBox()
        self.spin_width_mm.setRange(0.01, 100000.0)
        self.spin_width_mm.setDecimals(2)
        self.spin_width_mm.setValue(300.0)
        self.spin_width_mm.setSuffix(" mm")
        self.spin_width_mm.valueChanged.connect(self._on_width_changed)

        self.lbl_height_mm = QLabel("—")
        self.lbl_pixels = QLabel("—")
        s_form.addRow("Width:", self.spin_width_mm)
        s_form.addRow("Height (locked):", self.lbl_height_mm)
        s_form.addRow("Canvas pixels:", self.lbl_pixels)
        layout.addWidget(size_group)

        stats_group = QGroupBox("Vector Statistics")
        st_form = QFormLayout(stats_group)
        self.lbl_paths = QLabel("—")
        self.lbl_contours = QLabel("—")
        self.lbl_closure = QLabel("—")
        self.lbl_segments = QLabel("—")
        self.lbl_nodes = QLabel("—")
        self.lbl_elapsed = QLabel("—")
        st_form.addRow("Path elements:", self.lbl_paths)
        st_form.addRow("Subpath contours:", self.lbl_contours)
        st_form.addRow("Closed / Coinc / Open:", self.lbl_closure)
        st_form.addRow("Segments (lines/curves):", self.lbl_segments)
        st_form.addRow("Editable anchor nodes:", self.lbl_nodes)
        st_form.addRow("Trace time:", self.lbl_elapsed)
        layout.addWidget(stats_group)

        cnc_group = QGroupBox("CNC Geometry Report & Cleanup")
        c_layout = QVBoxLayout(cnc_group)
        c_form = QFormLayout()
        self.spin_min_feat = QDoubleSpinBox()
        self.spin_min_feat.setRange(0.1, 50.0)
        self.spin_min_feat.setValue(1.0)
        self.spin_min_feat.setSuffix(" mm")
        self.spin_min_feat.valueChanged.connect(self._refresh_cnc_report)

        self.lbl_cnc_tiny = QLabel("—")
        self.lbl_cnc_dups = QLabel("—")
        self.lbl_cnc_self = QLabel("Not checked (verify in Aspire)")
        self.lbl_cnc_warn = QLabel("—")
        self.lbl_cnc_warn.setWordWrap(True)

        c_form.addRow("Min feature:", self.spin_min_feat)
        c_form.addRow("Tiny paths:", self.lbl_cnc_tiny)
        c_form.addRow("Exact duplicates:", self.lbl_cnc_dups)
        c_form.addRow("Self-intersections:", self.lbl_cnc_self)
        c_form.addRow("Warnings:", self.lbl_cnc_warn)
        c_layout.addLayout(c_form)

        self.btn_clean_regularize = QPushButton("Optimize Nodes (Preserve Shape)")
        self.btn_clean_regularize.setToolTip(
            "In-place node cleanup: removes redundant collinear/jitter nodes without moving, resizing, or altering any shape."
        )
        self.btn_clean_regularize.clicked.connect(self._on_clean_regularize)

        self.btn_clean_dups = QPushButton("Remove Exact Duplicates")
        self.btn_clean_dups.clicked.connect(self._on_clean_duplicates)
        self.btn_clean_tiny = QPushButton("Remove Tiny Paths (< Min Feature)")
        self.btn_clean_tiny.clicked.connect(self._on_clean_tiny)
        self.btn_clean_close = QPushButton("Close Near-Open Contours (≤ 2 px)")
        self.btn_clean_close.clicked.connect(self._on_clean_close)
        self.btn_clean_simplify = QPushButton("Simplify All Paths (1.0 px)")
        self.btn_clean_simplify.clicked.connect(self._on_clean_simplify_all)

        for b in (
            self.btn_clean_regularize,
            self.btn_clean_dups,
            self.btn_clean_tiny,
            self.btn_clean_close,
            self.btn_clean_simplify,
        ):
            c_layout.addWidget(b)

        disclaimer = QLabel(
            "Disclaimer: Warnings reflect geometry only; toolpath suitability depends on operator, tooling, and material."
        )
        disclaimer.setWordWrap(True)
        disclaimer.setStyleSheet("color: #888888; font-size: 11px;")
        c_layout.addWidget(disclaimer)
        layout.addWidget(cnc_group)
        layout.addStretch()
        return tab

    def _build_layers_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        # Before / After Compare Slider
        comp_group = QGroupBox("Before / After Visual Compare")
        comp_layout = QVBoxLayout(comp_group)
        comp_layout.addWidget(QLabel("Original Image Underlay Opacity:"))
        self.slider_compare = QSlider(Qt.Orientation.Horizontal)
        self.slider_compare.setRange(0, 100)
        self.slider_compare.setValue(0)
        self.slider_compare.valueChanged.connect(self._on_compare_changed)
        comp_layout.addWidget(self.slider_compare)
        layout.addWidget(comp_group)

        # Vector Layers Management
        lay_group = QGroupBox("Vector layers")
        lay_layout = QVBoxLayout(lay_group)

        lbl_info = QLabel("Checkbox = visibility. Export and lock are separate controls.")
        lbl_info.setStyleSheet("color: #64748b; font-size: 11px;")
        lbl_info.setWordWrap(True)
        lay_layout.addWidget(lbl_info)

        self.list_layers = QListWidget()
        self.list_layers.setObjectName("list_layers")
        self.list_layers.setMinimumHeight(150)
        self.list_layers.itemChanged.connect(self._on_layer_item_changed)
        self.list_layers.itemSelectionChanged.connect(self._on_layer_selected)
        lay_layout.addWidget(self.list_layers)

        self.lbl_layer_details = QLabel("Select a layer to inspect its role and contents.")
        self.lbl_layer_details.setWordWrap(True)
        lay_layout.addWidget(self.lbl_layer_details)

        # Action Buttons Row 1: Add & Assign
        lay_btns = QHBoxLayout()
        lay_btns.setSpacing(6)
        self.btn_add_layer = QPushButton("➕ Add Layer")
        self.btn_add_layer.setObjectName("btn_add_layer")
        self.btn_add_layer.setToolTip("Create a new custom vector layer.")
        self.btn_add_layer.clicked.connect(self._on_add_layer)

        self.btn_assign_layer = QPushButton("Move selection to layer")
        self.btn_assign_layer.setObjectName("btn_assign_layer")
        self.btn_assign_layer.setToolTip("Assign the currently selected vector path to the selected layer.")
        self.btn_assign_layer.clicked.connect(self._on_assign_path_layer)

        lay_btns.addWidget(self.btn_add_layer)
        lay_btns.addWidget(self.btn_assign_layer)
        lay_layout.addLayout(lay_btns)

        layer_settings = QHBoxLayout()
        self.btn_layer_lock = QPushButton("Lock / unlock")
        self.btn_layer_lock.clicked.connect(self._on_toggle_layer_lock)
        self.btn_layer_export = QPushButton("Include / exclude export")
        self.btn_layer_export.clicked.connect(self._on_toggle_layer_export)
        layer_settings.addWidget(self.btn_layer_lock)
        layer_settings.addWidget(self.btn_layer_export)
        lay_layout.addLayout(layer_settings)

        # Action Buttons Row 2: Show/Hide All
        vis_btns = QHBoxLayout()
        vis_btns.setSpacing(6)
        self.btn_show_all = QPushButton("👁️ Show All")
        self.btn_show_all.setToolTip("Show all layers without changing export inclusion.")
        self.btn_show_all.clicked.connect(lambda: self._set_all_layers_visible(True))

        self.btn_hide_all = QPushButton("🙈 Hide All")
        self.btn_hide_all.setToolTip("Hide all layers.")
        self.btn_hide_all.clicked.connect(lambda: self._set_all_layers_visible(False))

        vis_btns.addWidget(self.btn_show_all)
        vis_btns.addWidget(self.btn_hide_all)
        lay_layout.addLayout(vis_btns)

        layout.addWidget(lay_group)
        layout.addStretch()
        return tab

    def _apply_preset(self, name: str) -> None:
        preset = PRESETS.get(name)
        if preset is None:
            return
        self._syncing_ui = True
        try:
            mode_idx = {"bw": 0, "color": 1, "photo": 2}[preset.prep.mode]
            self.combo_mode.setCurrentIndex(mode_idx)
            self.lbl_photo_warn.setVisible(preset.prep.mode == "photo")
            self.spin_threshold.setValue(preset.prep.threshold)
            self.spin_despeckle.setValue(preset.prep.despeckle_min_area)
            self.chk_invert.setChecked(preset.prep.invert)
            self.spin_brightness.setValue(preset.prep.brightness)
            self.spin_contrast.setValue(preset.prep.contrast)
            self.spin_gamma.setValue(preset.prep.gamma)
            self.spin_denoise.setValue(preset.prep.denoise)
            self.spin_sharpen.setValue(preset.prep.sharpen)
            self.spin_palette.setValue(preset.prep.palette_colors)
            self.spin_speckle.setValue(preset.trace.filter_speckle)
            self.spin_corner.setValue(preset.trace.corner_threshold)
            self.spin_precision.setValue(preset.trace.path_precision)
            self.spin_color_prec.setValue(preset.trace.color_precision)
        finally:
            self._syncing_ui = False
        self._mark_stale()

    def _on_mode_changed(self, idx: int) -> None:
        self.lbl_photo_warn.setVisible(idx == 2)
        self._mark_stale()

    def _current_prep_settings(self) -> PrepSettings:
        mode = ("bw", "color", "photo")[self.combo_mode.currentIndex()]
        return PrepSettings(
            mode=mode,
            grayscale=(mode != "color"),
            threshold=self.spin_threshold.value(),
            invert=self.chk_invert.isChecked(),
            despeckle_min_area=self.spin_despeckle.value(),
            brightness=self.spin_brightness.value(),
            contrast=self.spin_contrast.value(),
            gamma=self.spin_gamma.value(),
            denoise=self.spin_denoise.value(),
            sharpen=self.spin_sharpen.value(),
            palette_colors=self.spin_palette.value(),
        )

    def _current_trace_settings(self) -> TraceSettings:
        is_color = self.combo_mode.currentIndex() == 1
        return TraceSettings(
            colormode="color" if is_color else "binary",
            filter_speckle=self.spin_speckle.value(),
            color_precision=self.spin_color_prec.value(),
            corner_threshold=self.spin_corner.value(),
            path_precision=self.spin_precision.value(),
        )

    def _mark_stale(self) -> None:
        if self._syncing_ui:
            return
        if self._current_doc is not None and self._current_doc.engine_name != "svg-import":
            self._stale_result = True
            self.lbl_vector_header.setText("Vector Preview (Stale — click Trace to update)")
            self._update_controls_state()

    def _on_width_changed(self) -> None:
        w_mm = self.spin_width_mm.value()
        if self._current_doc is not None:
            self._current_doc.physical_width_mm = w_mm
            self._exported_current = False
            self._refresh_cnc_report()
        self._update_size_labels()

    def _update_size_labels(self) -> None:
        if self._image_info is None:
            self.lbl_height_mm.setText("—")
            self.lbl_pixels.setText("—")
            return
        w_px, h_px = self._image_info.width, self._image_info.height
        w_mm = self.spin_width_mm.value()
        h_mm = w_mm * (h_px / w_px) if w_px > 0 else 0.0
        self.lbl_height_mm.setText(f"{h_mm:.2f} mm")
        self.lbl_pixels.setText(f"{w_px} × {h_px} px")

    def _update_controls_state(self) -> None:
        busy = self._runner.is_running
        has_img = self._image_info is not None and self._image_info.source_path.suffix.lower() != ".svg"
        has_doc = self._current_doc is not None
        has_sel = has_doc and self.vector_view.edit_mode and self.vector_view.selected_index >= 0
        can_export = (
            not busy
            and has_doc
            and not self._stale_result
            and self.spin_width_mm.value() > 0
        )
        self.btn_open.setEnabled(not busy)
        self.btn_open_svg.setEnabled(not busy)
        self.btn_open_proj.setEnabled(not busy)
        self.btn_save_proj.setEnabled(has_doc and not busy)
        self.btn_batch.setEnabled(not busy)
        self.btn_trace.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.btn_export_svg.setEnabled(can_export)
        self.btn_export_dxf.setEnabled(can_export)
        self.btn_export_more.setEnabled(can_export)
        has_nodes = has_sel and self.vector_view.selected_node_count >= 2
        self.btn_edit_mode.setEnabled(has_doc and not busy)
        self.btn_delete_path.setEnabled(has_sel and not busy)
        self.btn_straighten.setEnabled(has_sel and not busy)
        self.btn_align_h.setEnabled(has_nodes and not busy)
        self.btn_align_v.setEnabled(has_nodes and not busy)
        self.btn_smooth.setEnabled(has_sel and not busy)
        self.btn_clean_shapes.setEnabled(has_sel and not busy)
        self.btn_suggest_shape.setEnabled(has_sel and not busy)
        self.btn_transform_menu.setEnabled(has_doc and not busy)
        self.slider_simplify.setEnabled(has_sel and not busy)
        self.btn_pin_mode.setEnabled(has_doc and not busy)
        self.btn_region_mode.setEnabled(has_doc and not busy)
        self.btn_gemini.setEnabled(not busy)
        self.btn_fit_canvas.setEnabled(has_doc and bool(self._current_doc.paths) and not busy)
        self.btn_gen_clean.setEnabled(has_doc and not busy)
        self.combo_workspace.setEnabled(has_doc and not busy)
        self.btn_undo.setEnabled(bool(self._undo_stack) and not busy)
        self.btn_redo.setEnabled(bool(self._redo_stack) and not busy)
        self.btn_revert_raw.setEnabled(bool(self._undo_stack) and not busy)
        for b in (
            self.btn_clean_regularize,
            self.btn_clean_dups,
            self.btn_clean_tiny,
            self.btn_clean_close,
            self.btn_clean_simplify,
            self.btn_add_layer,
        ):
            b.setEnabled(has_doc and not busy)
        self.btn_assign_layer.setEnabled(has_sel and not busy)

    def open_initial_image(self, path: Path, show_solid_3d: bool = False) -> None:
        if path.exists():
            if path.suffix.lower() == ".cncvector":
                self._load_project_file(path)
                if show_solid_3d or bool(getattr(self._current_doc, "relief_model", None)):
                    self._on_desktop_select_stage("relief")
                    self._set_desktop_relief_clay_view("finished_solid")
            elif path.suffix.lower() == ".svg":
                self._load_svg_path(path)
            else:
                self._load_image(path)

    def _get_last_project_path(self) -> Path | None:
        raw = str(self._settings.value("last_project_path", "") or "").strip()
        if raw:
            p = Path(raw)
            if p.exists() and p.suffix.lower() == ".cncvector":
                return p
        return None

    def _remember_last_project(self, path: Path) -> None:
        if path.suffix.lower() != ".cncvector":
            return
        self._current_project_path = path.resolve()
        self._settings.setValue("last_project_path", str(self._current_project_path))
        self._settings.sync()
        self._refresh_resume_buttons()

    def _refresh_resume_buttons(self) -> None:
        lp = self._get_last_project_path()
        for attr in ("btn_empty_resume", "btn_resume_proj"):
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            if lp is not None:
                btn.setVisible(True)
                stem = lp.stem
                if len(stem) > 30:
                    stem = stem[:16] + "…" + stem[-12:]
                btn.setText(f"Resume: {stem}")
                btn.setToolTip(f"Reopen last saved project: {lp}")
            else:
                btn.setVisible(False)

    def _on_resume_last_project(self) -> None:
        lp = self._get_last_project_path()
        if lp is None:
            QMessageBox.information(self, "Resume Last Project", "No saved .cncvector project found yet. Use Open Project or Import Artwork.")
            return
        self.open_initial_image(lp, show_solid_3d=True)

    def _on_reload_app(self) -> None:
        if self._gemini_dock.has_active_request():
            self._gemini_dock.cancel_request()
            self.statusBar().showMessage("Cancelling AI request. Reload again when the assistant is ready.")
            return
        self._runner.cancel()
        # Only reload into a real saved .cncvector project (never replay an old untraced raw PNG!)
        target_proj = self._current_project_path if (self._current_project_path and self._current_project_path.exists()) else None
        shutil.rmtree(self._work_dir, ignore_errors=True)
        if getattr(sys, "frozen", False):
            launch_args = ["--open", str(target_proj)] if target_proj else []
            QProcess.startDetached(sys.executable, launch_args)
        else:
            args = ["-m", "cnc_vector_studio.app"]
            if target_proj:
                args.extend(["--open", str(target_proj)])
            QProcess.startDetached(sys.executable, args)
        QApplication.quit()

    def _on_zoom_in(self) -> None:
        if self._desktop_relief_view_mode:
            self.relief_clay_view.zoom_in()
            return
        self.original_view.zoom_in()
        self.prepared_view.zoom_in()
        self.vector_view.zoom_in()

    def _on_zoom_out(self) -> None:
        if self._desktop_relief_view_mode:
            self.relief_clay_view.zoom_out()
            return
        self.original_view.zoom_out()
        self.prepared_view.zoom_out()
        self.vector_view.zoom_out()

    def _on_fit_to_canvas(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        try:
            self._push_desktop_relief_undo()
            self._sync_session_from_doc()
            self._session.fit_all_to_canvas(margin_mm=10.0, lock_aspect=True)
            self._current_doc = self._session.doc
            self._current_doc.is_dirty = True
            self._current_doc.is_toolpath_stale = True
            self._sync_all_views_from_project_model()
            self._refresh_desktop_relief_ui()
            self._refresh_desktop_stage_context()
            self.vector_view.fit_content()
            bounds = compute_artwork_bounds(
                self._current_doc.paths,
                self._current_doc.mm_per_px,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
            )
            self.statusBar().showMessage(
                f"Resized & centered artwork ({bounds['width_mm']:.1f} × {bounds['height_mm']:.1f} mm) inside "
                f"{self._current_doc.physical_width_mm:.1f} × {self._current_doc.physical_height_mm:.1f} mm canvas (Toolpaths invalidated)."
            )
        except Exception as exc:
            QMessageBox.warning(self, "Resize to Canvas Failed", str(exc))

    def _resolve_face_raster_reference(self, face: str, prefer_color: bool = True) -> tuple[Path | None, str]:
        """Return (image_path, human_label) for the active face ('front' or 'back').

        For Back, prefers an original color Back photo if available, otherwise falls back to the
        prepared grayscale Back relief source (clearly labeled).
        """
        face_k = "back" if str(face or "front").lower().strip() == "back" else "front"
        if face_k == "back":
            spec_r = self._session._ensure_relief_spec() if hasattr(self, "_session") and self._session.doc is not None else None
            color_cands: list[Path] = []
            gray_cands: list[Path] = []
            if hasattr(self, "_session"):
                color_cands.append(self._session.workspace_dir / ".session_cache" / "relief_assets" / "color_src_back.png")
            if spec_r is not None:
                for comp in reversed(spec_r.components):
                    if comp.face == "back" and getattr(comp, "asset_path", None):
                        ap = Path(str(comp.asset_path))
                        color_cands.append(ap.parent / "color_src_back.png")
                        gray_cands.append(ap)
            if prefer_color:
                for cp in color_cands:
                    if cp.exists() and cp.is_file():
                        return cp, "Back (Color)"
            for gp in gray_cands:
                if gp.exists() and gp.is_file():
                    return gp, "Back (Relief Grayscale)"
            for cp in color_cands:
                if cp.exists() and cp.is_file():
                    return cp, "Back (Color)"
            return None, "Back (No Image)"

        front_p = self._find_front_reference_photo() if hasattr(self, "_find_front_reference_photo") else None
        return front_p, "Original (Front)"

    def _sync_raster_reference_for_active_face(self, face: str | None = None) -> tuple[Path | None, str]:
        """Keep Raster View strictly synchronized to the active Front or Back face."""
        if face is None:
            vm = str(getattr(self, "_desktop_relief_view_mode", "") or "").lower().strip()
            if vm in ("front", "back"):
                face = vm
            elif hasattr(self, "combo_rel_active_face"):
                face = str(self.combo_rel_active_face.currentData() or "front")
            else:
                face = "front"
        ref_p, tab_lbl = self._resolve_face_raster_reference(face, prefer_color=True)
        if ref_p is not None and hasattr(self, "original_view"):
            self.original_view.set_image_file(ref_p)
            self._active_raster_ref_path = ref_p
            self._active_raster_ref_label = tab_lbl
            if hasattr(self, "raster_tabs") and self.raster_tabs.count() > 0:
                self.raster_tabs.setTabText(0, tab_lbl)
        return ref_p, tab_lbl

    def _refresh_desktop_raster_views(self) -> None:
        """Populate Original (active face reference) and Prepared (processed trace image) views cleanly without altering geometry."""
        # If currently inspecting Back face, keep Back reference displayed instead of resetting to Front!
        vm = str(getattr(self, "_desktop_relief_view_mode", "") or "").lower().strip()
        if vm == "back":
            ref_p, _ = self._sync_raster_reference_for_active_face("back")
            if ref_p is not None:
                return
        orig_p = None
        prep_p = None
        if self._image_info is not None:
            for cand in (
                getattr(self._image_info, "source_path", None),
                getattr(self._image_info, "preview_path", None),
                getattr(self._image_info, "normalized_rgba_path", None),
            ):
                if cand is not None and Path(cand).exists() and Path(cand).suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"):
                    orig_p = Path(cand)
                    break
            prep_cand = getattr(self._image_info, "normalized_rgba_path", None)
            if prep_cand is not None and Path(prep_cand).exists():
                prep_p = Path(prep_cand)
        if orig_p is None and getattr(self._session, "image_info", None) is not None:
            si = self._session.image_info
            for cand in (getattr(si, "source_path", None), getattr(si, "preview_path", None), getattr(si, "normalized_rgba_path", None)):
                if cand is not None and Path(cand).exists():
                    orig_p = Path(cand)
                    break
        if orig_p is not None and (prep_p is None or prep_p == orig_p):
            # Build a crisp Prepared (grayscale/edge-enhanced) preview alongside Original so Prepared tab is always meaningful
            try:
                import cv2 as _cv2
                g = _cv2.imread(str(orig_p), _cv2.IMREAD_GRAYSCALE)
                if g is not None:
                    _, bw = _cv2.threshold(g, 0, 255, _cv2.THRESH_BINARY + _cv2.THRESH_OTSU)
                    prep_out = self._work_dir / f"prepared_{orig_p.stem}.png"
                    _cv2.imwrite(str(prep_out), bw)
                    prep_p = prep_out
            except Exception:
                prep_p = orig_p
        self.original_view.set_image_file(orig_p)
        self.prepared_view.set_image_file(prep_p, empty_message="Prepared trace preview will appear after importing or tracing an image.")

    def _on_raster_toggle_clicked(self, checked: bool) -> None:
        if hasattr(self, "preview_splitter"):
            self.left_tabs.setVisible(checked)
            self.preview_splitter.setCollapsible(0, not checked)
            if checked:
                self._refresh_desktop_raster_views()
                total_w = max(800, self.preview_splitter.width())
                ratio = max(0.20, min(0.75, getattr(self, "_saved_raster_split_ratio", 0.38)))
                left_w = max(240, int(total_w * ratio))
                self.preview_splitter.setSizes([left_w, max(280, total_w - left_w)])
                QTimer.singleShot(25, self.original_view.fit_content)
                QTimer.singleShot(25, self.prepared_view.fit_content)
            else:
                self.preview_splitter.setSizes([0, 1000])

    def _on_toggle_inspector_dock(self, checked: bool) -> None:
        if hasattr(self, "_inspector_dock"):
            self._inspector_dock.setVisible(checked)
            if checked:
                self._inspector_dock.raise_()

    def _on_toggle_ai_dock(self, checked: bool) -> None:
        if hasattr(self, "_gemini_dock"):
            self._gemini_dock.setVisible(checked)
            if checked:
                self._gemini_dock.raise_()

    def _on_inspector_dock_visibility_changed(self, visible: bool) -> None:
        if hasattr(self, "btn_toggle_sidebar"):
            self.btn_toggle_sidebar.blockSignals(True)
            self.btn_toggle_sidebar.setChecked(visible)
            self.btn_toggle_sidebar.setText("◨ Inspector" if visible else "◧ Inspector")
            self.btn_toggle_sidebar.blockSignals(False)

    def _on_ai_dock_visibility_changed(self, visible: bool) -> None:
        if hasattr(self, "btn_gemini"):
            self.btn_gemini.blockSignals(True)
            self.btn_gemini.setChecked(visible)
            self.btn_gemini.blockSignals(False)

    def _on_toggle_sidebar(self, checked: bool) -> None:
        self._on_toggle_inspector_dock(checked)

    def _on_canvas_cursor_moved(self, x_px: float, y_px: float) -> None:
        if not hasattr(self, "lbl_sb_cursor"):
            return
        if self._current_doc is not None and self._current_doc.mm_per_px > 0:
            mm = self._current_doc.mm_per_px
            x_mm = x_px * mm
            y_mm = y_px * mm
            self.lbl_sb_cursor.setText(f"Cursor: {x_mm:.1f}, {y_mm:.1f} mm")
        else:
            self.lbl_sb_cursor.setText(f"Cursor: {x_px:.0f}, {y_px:.0f} px")

    def _init_status_bar(self) -> None:
        sb = self.statusBar()
        sb.clearMessage()

        self.lbl_sb_state = QLabel("[No Project]")
        self.lbl_sb_state.setObjectName("status_tag_state")
        self.lbl_sb_state.setStyleSheet("font-weight: bold; color: #0284c7; padding: 0 4px;")

        self.lbl_sb_art = QLabel("Artwork: —")
        self.lbl_sb_art.setStyleSheet("font-weight: 500; padding: 0 4px;")

        self.lbl_sb_stock = QLabel("Stock: —")
        self.lbl_sb_stock.setStyleSheet("padding: 0 4px;")

        self.lbl_sb_units = QLabel("Units: mm")
        self.lbl_sb_units.setStyleSheet("padding: 0 4px;")

        self.lbl_sb_feature = QLabel("Selected: None")
        self.lbl_sb_feature.setStyleSheet("padding: 0 4px;")

        self.lbl_sb_cursor = QLabel("Cursor: 0.0, 0.0 mm")
        self.lbl_sb_cursor.setStyleSheet("padding: 0 4px;")

        self.lbl_sb_cam = QLabel("Toolpaths: Up to date")
        self.lbl_sb_cam.setStyleSheet("font-weight: bold; padding: 0 4px;")

        sb.addPermanentWidget(self.lbl_sb_state)
        sb.addPermanentWidget(self.lbl_sb_art)
        sb.addPermanentWidget(self.lbl_sb_stock)
        sb.addPermanentWidget(self.lbl_sb_units)
        sb.addPermanentWidget(self.lbl_sb_feature)
        sb.addPermanentWidget(self.lbl_sb_cursor)
        sb.addPermanentWidget(self.lbl_sb_cam)
        sb.showMessage("Ready. Create a project or open existing artwork.")

    def _update_workspace_state(self) -> None:
        if not hasattr(self, "_current_doc"):
            return

        has_doc = self._current_doc is not None
        has_paths = bool(has_doc and self._current_doc.paths)
        has_raster = getattr(self, "_image_info", None) is not None

        vw = max(200, self.vector_view.width()) if hasattr(self, "vector_view") else 600
        vh = max(200, self.vector_view.height()) if hasattr(self, "vector_view") else 400

        # State A: No project and no raster reference
        if not has_doc and not has_raster:
            if hasattr(self, "empty_state_card") and hasattr(self, "vector_view"):
                self.empty_state_card.show()
                self.empty_state_card.adjustSize()
                sh = self.empty_state_card.sizeHint()
                cw = min(560, max(440, sh.width() + 24, min(520, vw - 40)))
                ch = min(max(305, sh.height() + 20), max(280, vh - 32))
                self.empty_state_card.setGeometry(max(10, (vw - cw) // 2), max(10, (vh - ch) // 2), cw, ch)
            if hasattr(self, "lbl_canvas_hint"):
                self.lbl_canvas_hint.hide()

            if hasattr(self, "lbl_sb_state"):
                self.lbl_sb_state.setText("[No Project]")
            if hasattr(self, "lbl_sb_art"):
                self.lbl_sb_art.setText("Artwork: —")
            if hasattr(self, "lbl_sb_stock"):
                self.lbl_sb_stock.setText("Stock: —")
            if hasattr(self, "lbl_sb_cam"):
                self.lbl_sb_cam.setText("Toolpaths: —")
            if hasattr(self, "lbl_banner_canvas"):
                self.lbl_banner_canvas.setText("Canvas & Stock: —")
                self.lbl_banner_artwork.setText("Artwork Bounds: —")
                self.lbl_banner_margins.setText("Margins: —")
            if hasattr(self, "lbl_vector_header"):
                self.lbl_vector_header.setText("Vector Preview")

        # State B: Raster reference loaded without vector paths
        elif has_raster and (not has_doc or not has_paths):
            if hasattr(self, "empty_state_card"):
                self.empty_state_card.hide()
            if hasattr(self, "lbl_canvas_hint") and hasattr(self, "vector_view"):
                self.lbl_canvas_hint.setText("Raster Reference Loaded — Not Traced (Click 'Trace' to vectorize)")
                self.lbl_canvas_hint.adjustSize()
                hw = min(vw - 20, self.lbl_canvas_hint.width() + 24)
                hh = self.lbl_canvas_hint.height() + 10
                self.lbl_canvas_hint.setGeometry(max(10, (vw - hw) // 2), max(10, vh - hh - 24), hw, hh)
                self.lbl_canvas_hint.show()

            ref_name = self._image_info.source_path.name
            img_w = self._image_info.width
            img_h = self._image_info.height
            if hasattr(self, "lbl_sb_state"):
                self.lbl_sb_state.setText("[Raster Reference]")
            if hasattr(self, "lbl_sb_art"):
                self.lbl_sb_art.setText("Artwork: Raster Reference Only (Not Traced)")
            if hasattr(self, "lbl_sb_stock"):
                self.lbl_sb_stock.setText(f"Image: {img_w} × {img_h} px")
            if hasattr(self, "lbl_sb_cam"):
                self.lbl_sb_cam.setText("Toolpaths: Not generated")
            if hasattr(self, "lbl_banner_canvas"):
                self.lbl_banner_canvas.setText(f"Raster: {img_w} × {img_h} px ({self.spin_width_mm.value():.1f} mm)")
                self.lbl_banner_artwork.setText("Artwork Bounds: Raster Reference Only (Not Traced)")
                self.lbl_banner_margins.setText("Margins: —")
            if hasattr(self, "lbl_vector_header"):
                self.lbl_vector_header.setText(f"Vector Preview — Raster Reference Only ({ref_name})")

        # State C: Active Empty Project (unobstructed canvas + subtle hint)
        elif has_doc and not has_paths:
            if hasattr(self, "empty_state_card"):
                self.empty_state_card.hide()
            if hasattr(self, "lbl_canvas_hint") and hasattr(self, "vector_view"):
                self.lbl_canvas_hint.setText("Canvas Ready — Import artwork (Cmd+I) or draw shapes.")
                self.lbl_canvas_hint.adjustSize()
                hw = min(vw - 20, self.lbl_canvas_hint.width() + 24)
                hh = self.lbl_canvas_hint.height() + 10
                self.lbl_canvas_hint.setGeometry(max(10, (vw - hw) // 2), max(10, vh - hh - 24), hw, hh)
                self.lbl_canvas_hint.show()

            cw = self._current_doc.physical_width_mm
            ch = self._current_doc.physical_height_mm
            sw = getattr(self._current_doc, "stock_width_mm", cw)
            sh = getattr(self._current_doc, "stock_height_mm", ch)
            thick = getattr(self._current_doc, "stock_thickness_mm", 24.0)

            stock_str = f"{sw:.1f} × {sh:.1f} × {thick:.1f} mm" if (sw > 0 and sh > 0) else "Not set"
            if hasattr(self, "lbl_sb_state"):
                rev = getattr(self._current_doc, "toolpath_revision", 1)
                self.lbl_sb_state.setText(f"[Desktop · Empty · rev {rev}]")
            if hasattr(self, "lbl_sb_art"):
                self.lbl_sb_art.setText("Artwork: None")
            if hasattr(self, "lbl_sb_stock"):
                self.lbl_sb_stock.setText(f"Stock: {stock_str}")
            if hasattr(self, "lbl_sb_cam"):
                self.lbl_sb_cam.setText("Toolpaths: Not generated")
            if hasattr(self, "lbl_banner_canvas"):
                self.lbl_banner_canvas.setText(f"Canvas: {cw:.1f} × {ch:.1f} mm | Stock: {stock_str}")
                self.lbl_banner_artwork.setText("Artwork Bounds: None (Empty Project)")
                self.lbl_banner_margins.setText("Margins: —")
            if hasattr(self, "lbl_vector_header"):
                self.lbl_vector_header.setText(f"Vector Preview — {self._current_doc.project_name or 'Empty Project'}")

        # State D: Active Project with Vectors (Ready)
        else:
            if hasattr(self, "empty_state_card"):
                self.empty_state_card.hide()
            if hasattr(self, "lbl_canvas_hint"):
                self.lbl_canvas_hint.hide()

            cw = self._current_doc.physical_width_mm
            ch = self._current_doc.physical_height_mm
            sw = getattr(self._current_doc, "stock_width_mm", 0.0)
            sh = getattr(self._current_doc, "stock_height_mm", 0.0)
            thick = getattr(self._current_doc, "stock_thickness_mm", 24.0)
            stock_str = f"{sw:.1f} × {sh:.1f} × {thick:.1f} mm" if (sw > 0 and sh > 0) else "Not set"

            bounds = compute_artwork_bounds(
                self._current_doc.paths,
                self._current_doc.mm_per_px,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
            )

            if hasattr(self, "lbl_sb_state"):
                rev = getattr(self._current_doc, "toolpath_revision", 1)
                self.lbl_sb_state.setText(f"[Desktop · Ready · rev {rev}]")
            if hasattr(self, "lbl_sb_art"):
                self.lbl_sb_art.setText(f"Artwork: {bounds['width_mm']:.1f} × {bounds['height_mm']:.1f} mm")
            if hasattr(self, "lbl_sb_stock"):
                self.lbl_sb_stock.setText(f"Stock: {stock_str}")
            if hasattr(self, "lbl_sb_cam"):
                has_tp = getattr(self._current_doc, "has_generated_toolpaths", False)
                is_stale = getattr(self._current_doc, "is_toolpath_stale", False)
                if not has_tp:
                    self.lbl_sb_cam.setText("Toolpaths: Not generated")
                    if hasattr(self, "vector_view") and self.vector_view._cam_tabs_px:
                        self.vector_view.set_cam_tabs_overlay([])
                elif is_stale:
                    self.lbl_sb_cam.setText("Toolpaths: Stale")
                else:
                    self.lbl_sb_cam.setText("Toolpaths: Up to date")
            if hasattr(self, "lbl_banner_canvas"):
                self.lbl_banner_canvas.setText(f"Canvas: {cw:.1f} × {ch:.1f} mm | Stock: {stock_str}")
                self.lbl_banner_artwork.setText(f"Artwork: {bounds['width_mm']:.2f} × {bounds['height_mm']:.2f} mm")
                self.lbl_banner_margins.setText(
                    f"Margins: L: {bounds.get('margin_left_mm', 0.0):.2f} | R: {bounds.get('margin_right_mm', 0.0):.2f} | "
                    f"T: {bounds.get('margin_top_mm', 0.0):.2f} | B: {bounds.get('margin_bottom_mm', 0.0):.2f} mm"
                )
            if hasattr(self, "lbl_vector_header"):
                self.lbl_vector_header.setText("Vector Preview")

        rot = getattr(self._current_doc, "cumulative_rotation_deg", 0.0) if self._current_doc else 0.0
        if hasattr(self, "lbl_banner_orient"):
            self.lbl_banner_orient.setText(f"Orientation: {rot:.1f}°")
        if hasattr(self, "lbl_cur_orientation_val"):
            self.lbl_cur_orientation_val.setText(f"{rot:.1f}°")

        self._update_window_title()

    def _update_empty_state(self) -> None:
        self._update_workspace_state()

    def _update_window_title(self) -> None:
        if self._current_doc and self._current_doc.paths:
            dirty = " *" if getattr(self._current_doc, "is_dirty", False) else ""
            raw_stem = self._image_info.source_path.stem if self._image_info else ""
            if raw_stem in ("source_normalized", "prepared_trace"):
                raw_stem = ""
            name = (
                getattr(self._current_doc, "project_name", None)
                or getattr(self._current_doc, "name", None)
                or raw_stem
                or "Cross Project"
            )
            from cnc_vector_studio import __version__ as _app_ver
            _ver_tag = f"CNC Vector Studio v{_app_ver} (v14)"
            w = self._current_doc.physical_width_mm
            h = self._current_doc.physical_height_mm
            self.setWindowTitle(f"{_ver_tag} — {name}{dirty} [{w:.1f} × {h:.1f} mm]")
        elif self._current_doc and not self._current_doc.paths:
            from cnc_vector_studio import __version__ as _app_ver
            _ver_tag = f"CNC Vector Studio v{_app_ver} (v14)"
            dirty = " *" if getattr(self._current_doc, "is_dirty", False) else ""
            name = getattr(self._current_doc, "project_name", "New Project")
            rm = self._current_doc.relief_model if isinstance(self._current_doc.relief_model, dict) else {}
            rso = rm.get("relief_source_only")
            regs = rm.get("pro_depth_regions") or []
            if rso or regs:
                w = self._current_doc.physical_width_mm
                h = self._current_doc.physical_height_mm
                reg_note = f" · {len(regs)} Regions" if regs else ""
                self.setWindowTitle(f"{_ver_tag} — {name}{dirty} [{w:.0f} × {h:.0f} mm · Relief Source{reg_note}]")
            else:
                self.setWindowTitle(f"{_ver_tag} — {name}{dirty} [Empty]")
        elif getattr(self, "_image_info", None):
            from cnc_vector_studio import __version__ as _app_ver
            self.setWindowTitle(f"CNC Vector Studio v{_app_ver} (v14) — {self._image_info.source_path.stem} [Raster Reference]")
        else:
            from cnc_vector_studio import __version__ as _app_ver
            self.setWindowTitle(f"CNC Vector Studio v{_app_ver} (v14)")

    def _on_close_project(self) -> None:
        if self._current_doc and getattr(self._current_doc, "is_dirty", False):
            reply = QMessageBox.question(
                self,
                "Unsaved Changes",
                "The active project has unsaved changes. Discard and close project?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._current_doc = None
        self._image_info = None
        self._raw_paths = []
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._reference_paths = []
        self._perfected_paths = []
        self.vector_view.clear_vector()
        self.vector_view.set_underlay(None, 0.0)
        self.original_view.set_image_file(None)
        self.prepared_view.set_image_file(None)
        self.left_tabs.setVisible(False)
        self._update_stats_labels(None)
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()
        self._update_workspace_state()
        self.statusBar().showMessage("Closed project. Ready.")

    def _on_reset_layout(self) -> None:
        self.resize(1440, 900)
        if hasattr(self, "_inspector_dock"):
            self._inspector_dock.show()
            self._inspector_dock.raise_()
        if hasattr(self, "_gemini_dock"):
            self._gemini_dock.hide()
            self.tabifyDockWidget(self._inspector_dock, self._gemini_dock)
            self._inspector_dock.raise_()
        if hasattr(self, "_inspector_dock"):
            self.resizeDocks([self._inspector_dock], [360], Qt.Orientation.Horizontal)
        if hasattr(self, "preview_splitter"):
            self.preview_splitter.setSizes([0, 1000])
        self._on_fit_views()
        self._update_empty_state()
        self.statusBar().showMessage("Reset workspace layout to standard view.", 3000)

    def _save_layout_state(self) -> None:
        self._settings.setValue("window_geometry", self.saveGeometry())
        self._settings.setValue("window_state", self.saveState())

    def _restore_layout_state(self) -> None:
        geom = self._settings.value("window_geometry")
        state = self._settings.value("window_state")
        if geom:
            self.restoreGeometry(geom)
        if state:
            self.restoreState(state)
        else:
            self.resize(1440, 900)
            if hasattr(self, "_inspector_dock"):
                self._inspector_dock.show()
                self._inspector_dock.raise_()
                self.resizeDocks([self._inspector_dock], [360], Qt.Orientation.Horizontal)
            if hasattr(self, "_gemini_dock"):
                self._gemini_dock.hide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "chk_highlight"):
            self.chk_highlight.setVisible(self.width() >= 1360)
        self._update_empty_state()

    def _on_splitter_moved(self, pos: int, index: int) -> None:
        if hasattr(self, "preview_splitter") and self.left_tabs.isVisible():
            sizes = self.preview_splitter.sizes()
            total = sum(sizes)
            if total > 200 and sizes[0] > 80:
                self._saved_raster_split_ratio = max(0.15, min(0.82, sizes[0] / float(total)))
            self.original_view.fit_content()
            self.prepared_view.fit_content()

    def _on_sidebar_combo_changed(self, idx: int) -> None:
        if hasattr(self, "sidebar_tabs") and self.sidebar_tabs.currentIndex() != idx:
            self.sidebar_tabs.setCurrentIndex(idx)

    def _on_sidebar_tab_changed(self, idx: int) -> None:
        if hasattr(self, "combo_sidebar_section") and self.combo_sidebar_section.currentIndex() != idx:
            self.combo_sidebar_section.blockSignals(True)
            self.combo_sidebar_section.setCurrentIndex(idx)
            self.combo_sidebar_section.blockSignals(False)
        if hasattr(self, "combo_sidebar_section") and self.combo_sidebar_section.currentText() == "Relief Model":
            self._refresh_desktop_relief_ui()

    def _on_fit_views(self) -> None:
        if self._desktop_relief_view_mode:
            self.relief_clay_view.fit_content()
            return
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked() and hasattr(self, "cam_3d_view"):
            self.cam_3d_view.set_camera_preset("iso")
            return
        self.original_view.fit_content()
        self.prepared_view.fit_content()
        self.vector_view.fit_content()
        if self._current_doc is not None and self._current_doc.paths:
            bounds = compute_artwork_bounds(
                self._current_doc.paths,
                self._current_doc.mm_per_px,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
            )
            cw = self._current_doc.physical_width_mm
            ch = self._current_doc.physical_height_mm
            aw = bounds["width_mm"]
            ah = bounds["height_mm"]
            if aw > cw + 1.0 or ah > ch + 1.0 or (aw > 0 and aw < cw * 0.45 and ah < ch * 0.45):
                self.statusBar().showMessage(
                    f"Zoomed camera to fit window — click 'Fit to Canvas' beside Fit View to scale artwork "
                    f"({aw:.1f} × {ah:.1f} mm) to your {cw:.1f} × {ch:.1f} mm canvas.",
                    8000,
                )
                return
        self.statusBar().showMessage("Zoomed view to fit window.", 4000)

    def _on_workspace_view_changed(self, idx: int) -> None:
        mode = {0: "perfected", 1: "original", 2: "overlay"}.get(idx, "perfected")
        self.vector_view.set_workspace_mode(mode)  # type: ignore[arg-type]
        if idx == 0:
            self.lbl_vector_header.setText("Vector Workspace: CNC Perfected Layer (Active for Export)")
        elif idx == 1:
            self.lbl_vector_header.setText("Vector Workspace: Original Untouched Reference")
        else:
            self.lbl_vector_header.setText("Vector Workspace: Overlay (Original in Blue + CNC Perfected on Top)")

    def _on_generate_clean_layer(self) -> None:
        if self._current_doc is None or not self._raw_paths:
            return
        # Always start from a fresh copy of _raw_paths so any prior partial edits are cleanly reset
        self._current_doc.paths = list(self._raw_paths)
        self.vector_view.clear_region()
        msg = self._apply_ai_action("coarsen_grids", 2.0)
        self.combo_workspace.setCurrentIndex(0)
        self.statusBar().showMessage(
            f"Regenerated CNC Perfected layer ({msg}). Use the 'View:' dropdown to compare with Original!"
        )

    def _on_highlight_toggled(self, checked: bool) -> None:
        self.vector_view.set_show_highlights(checked)

    def _on_wireframe_toggled(self, checked: bool) -> None:
        self.vector_view.set_wireframe(checked)

    def _on_compare_changed(self, value: int) -> None:
        path = self._image_info.preview_path if self._image_info else None
        self.vector_view.set_underlay(path, value / 100.0, source_art_box_norm=self._get_or_compute_source_art_box_norm())

    def _on_edit_mode_toggled(self, checked: bool) -> None:
        if checked and hasattr(self, "btn_sculpt_mode") and self.btn_sculpt_mode.isChecked():
            self.btn_sculpt_mode.blockSignals(True)
            self.btn_sculpt_mode.setChecked(False)
            self.btn_sculpt_mode.blockSignals(False)
            self.sculpt_tools_widget.setVisible(False)
            self.vector_view.set_sculpt_mode(False)
        self.vector_view.set_edit_mode(checked)
        self._update_controls_state()

    def _on_select_on_2d_from_3d(self) -> None:
        """Switch from 3D view to 2D Sculpt Selection while preserving exact 3D camera state."""
        if hasattr(self, "cam_3d_view"):
            self._saved_3d_cam_state = (
                self.cam_3d_view.azimuth_deg,
                self.cam_3d_view.elevation_deg,
                self.cam_3d_view.zoom_factor,
                self.cam_3d_view.pan_x_px,
                self.cam_3d_view.pan_y_px,
            )
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked():
            self.btn_toggle_3d.setChecked(False)
        if hasattr(self, "_inspector_dock"):
            self._inspector_dock.setVisible(True)
        if hasattr(self, "combo_sidebar_section"):
            idx = self.combo_sidebar_section.findText("Geometry")
            if idx >= 0:
                self.combo_sidebar_section.setCurrentIndex(idx)
        self.btn_sculpt_mode.setChecked(True)
        self.statusBar().showMessage(
            "🎯 Switched from 3D to 2D Sculpt Selection (your 3D camera angle & zoom are preserved when returning to 3D)."
        )

    def _resolve_active_desktop_sculpt_preview(self) -> bool:
        if getattr(self._session, "_sculpt_tx_base_paths", None) is None and self._sculpt_slider_base_paths is None:
            return True
        ans = QMessageBox.question(
            self,
            "Active Sculpt Preview",
            "You have an unapplied Sculpt deformation preview.\n\nApply it before changing selection, or Discard it?",
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Apply,
        )
        if ans == QMessageBox.StandardButton.Cancel:
            return False
        if ans == QMessageBox.StandardButton.Apply:
            self._on_commit_sculpt_sliders(silent_if_zero=True)
        else:
            self._on_reset_sculpt_sliders()
        return True

    def _on_sculpt_escape_shortcut(self) -> None:
        rsc = getattr(self, "relief_sculpt_canvas", None)
        if rsc is not None and rsc.isVisible():
            if rsc.mode != "select":
                rsc._draft_uv.clear()
                rsc.set_mode("select")
                rsc.polygon_cancelled.emit()
                return
            if rsc.transform_pending:
                rsc.region_transform_cancel_requested.emit()
                return
        if self.vector_view._sculpt_seg_pt_a_mm is not None:
            self.vector_view._sculpt_seg_pt_a_mm = None
            self.vector_view._rebuild_scene()
            self.statusBar().showMessage("Cancelled Boundary Segment point selection.")
            return
        if getattr(self._session, "_sculpt_tx_base_paths", None) is not None or self._sculpt_slider_base_paths is not None:
            self._on_reset_sculpt_sliders()

    def _on_sculpt_enter_shortcut(self) -> None:
        rsc = getattr(self, "relief_sculpt_canvas", None)
        if rsc is not None and rsc.isVisible():
            if rsc.mode in ("draw_new", "subtract"):
                rsc._finish_draft_polygon()
                return
            if rsc.mode == "select" and rsc.transform_pending:
                rsc.region_transform_apply_requested.emit()
                return
        if self.btn_sculpt_mode.isChecked() and (
            getattr(self._session, "_sculpt_tx_base_paths", None) is not None or self._sculpt_slider_base_paths is not None
        ):
            self._on_commit_sculpt_sliders()

    def _sync_sculpt_overlay_from_session(self, sync_target_wh: bool = False) -> dict:
        if self._current_doc is None:
            return {}
        if getattr(self._session, "_sculpt_tx_base_paths", None) is None:
            self._sync_session_from_doc()
        info = self._session.get_sculpt_selection()
        self.vector_view.set_mm_per_px(self._current_doc.mm_per_px)
        self.vector_view.set_sculpt_options(
            tool=str(info.get("tool", "rectangle")) if info.get("tool") != "preset" else str(self.combo_sculpt_tool.currentData() or "rectangle"),
            mirror_symmetry=bool(info.get("mirror_enabled", False)),
            pin_center_stem=self.chk_sculpt_pin_stem.isChecked(),
            brush_radius_mm=self.spin_sculpt_brush_r.value(),
            falloff_mm=self.spin_sculpt_falloff.value(),
            overlay_info=info,
        )
        has_prev = bool(info.get("has_active_preview", False))
        self.lbl_sculpt_affected.setText(
            f"Affected: {info.get('affected_contour_count', 0)} contours · {info.get('affected_segment_count', 0)} segs | "
            f"{'● PREVIEW' if has_prev else 'Ready'}"
        )
        if info.get("instruction"):
            self.lbl_sculpt_instruction.setText(str(info["instruction"]))
        self._suppress_sculpt_signals = True
        try:
            self.spin_sc_sel_x.setValue(float(info.get("x_mm", 0.0)))
            self.spin_sc_sel_y.setValue(float(info.get("y_mm", 0.0)))
            self.spin_sc_sel_w.setValue(float(info.get("width_mm", 0.0)))
            self.spin_sc_sel_h.setValue(float(info.get("height_mm", 0.0)))
            piv = info.get("pivot_mm") or [0.0, 0.0]
            if len(piv) == 2:
                self.spin_sculpt_piv_x.setValue(float(piv[0]))
                self.spin_sculpt_piv_y.setValue(float(piv[1]))
            if info.get("mirror_axis_x_mm") is not None:
                self.spin_sculpt_axis_x.setValue(float(info["mirror_axis_x_mm"]))
            if sync_target_wh:
                self.spin_sculpt_target_w.setValue(0.0)
                self.spin_sculpt_target_h.setValue(0.0)
        finally:
            self._suppress_sculpt_signals = False
        return info

    def _on_sculpt_mode_toggled(self, checked: bool) -> None:
        if not checked and not self._resolve_active_desktop_sculpt_preview():
            self.btn_sculpt_mode.blockSignals(True)
            self.btn_sculpt_mode.setChecked(True)
            self.btn_sculpt_mode.blockSignals(False)
            return
        if checked:
            if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked():
                self.btn_toggle_3d.setChecked(False)
            if self.btn_edit_mode.isChecked():
                self.btn_edit_mode.blockSignals(True)
                self.btn_edit_mode.setChecked(False)
                self.btn_edit_mode.blockSignals(False)
                self.node_tools_widget.setVisible(False)
            self.vector_view.set_sculpt_mode(True)
            self.sculpt_tools_widget.setVisible(True)
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)
            self.statusBar().showMessage(
                "✨ Sculpt / Bend active: Select Area (Rect, Lasso, Contour, Bound Seg, Brush), preview deformation, then press Enter to Apply or Esc to Cancel."
            )
        else:
            self.sculpt_tools_widget.setVisible(False)
            self.vector_view.set_sculpt_mode(False)
            self.statusBar().showMessage("Exited Sculpt / Bend mode.")
        self._update_controls_state()

    def _on_sculpt_bar_tool_changed(self, _idx: int) -> None:
        tool = str(self.combo_sculpt_bar_tool.currentData() or "rectangle")
        if hasattr(self, "combo_sculpt_tool"):
            i = self.combo_sculpt_tool.findData(tool)
            if i >= 0 and self.combo_sculpt_tool.currentIndex() != i:
                self.combo_sculpt_tool.setCurrentIndex(i)
                return
        self.vector_view.set_sculpt_options(tool=tool)

    def _on_sculpt_inspector_tool_changed(self, _idx: int) -> None:
        if not self._resolve_active_desktop_sculpt_preview():
            return
        tool = str(self.combo_sculpt_tool.currentData() or "rectangle")
        if hasattr(self, "combo_sculpt_bar_tool"):
            i = self.combo_sculpt_bar_tool.findData(tool)
            if i >= 0 and self.combo_sculpt_bar_tool.currentIndex() != i:
                self.combo_sculpt_bar_tool.blockSignals(True)
                self.combo_sculpt_bar_tool.setCurrentIndex(i)
                self.combo_sculpt_bar_tool.blockSignals(False)
        from cnc_vector_studio.geometry.shape_sculpt import SCULPT_TOOL_INSTRUCTIONS
        self.lbl_sculpt_instruction.setText(SCULPT_TOOL_INSTRUCTIONS.get(tool, ""))
        self.vector_view.set_sculpt_options(tool=tool)
        if not self.btn_sculpt_mode.isChecked():
            self.btn_sculpt_mode.setChecked(True)

    def _on_sculpt_bar_zone_changed(self, _idx: int) -> None:
        zone = str(self.combo_sculpt_bar_zone.currentData() or "supporters")
        if hasattr(self, "combo_sculpt_zone"):
            i = self.combo_sculpt_zone.findData(zone)
            if i >= 0 and self.combo_sculpt_zone.currentIndex() != i:
                self.combo_sculpt_zone.setCurrentIndex(i)
                return
        if zone != "custom" and self._current_doc is not None:
            self._sync_session_from_doc()
            self._session.sculpt_select(action="set", spec={"tool": "preset", "preset": zone}, on_active_preview="discard")
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)

    def _on_sculpt_inspector_zone_changed(self, _idx: int) -> None:
        if not self._resolve_active_desktop_sculpt_preview():
            return
        zone = str(self.combo_sculpt_zone.currentData() or "supporters")
        if hasattr(self, "combo_sculpt_bar_zone"):
            i = self.combo_sculpt_bar_zone.findData(zone)
            if i >= 0 and self.combo_sculpt_bar_zone.currentIndex() != i:
                self.combo_sculpt_bar_zone.blockSignals(True)
                self.combo_sculpt_bar_zone.setCurrentIndex(i)
                self.combo_sculpt_bar_zone.blockSignals(False)
        if zone != "custom" and self._current_doc is not None:
            self._sync_session_from_doc()
            self._session.sculpt_select(action="set", spec={"tool": "preset", "preset": zone}, on_active_preview="discard")
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)

    def _on_sculpt_bar_mirror_toggled(self, checked: bool) -> None:
        if hasattr(self, "chk_sculpt_mirror") and self.chk_sculpt_mirror.isChecked() != checked:
            self.chk_sculpt_mirror.blockSignals(True)
            self.chk_sculpt_mirror.setChecked(checked)
            self.chk_sculpt_mirror.blockSignals(False)
        self._on_sculpt_spec_ui_changed()

    def _on_sculpt_mirror_changed(self, checked: bool) -> None:
        if hasattr(self, "chk_sculpt_bar_mirror") and self.chk_sculpt_bar_mirror.isChecked() != checked:
            self.chk_sculpt_bar_mirror.blockSignals(True)
            self.chk_sculpt_bar_mirror.setChecked(checked)
            self.chk_sculpt_bar_mirror.blockSignals(False)
        self._on_sculpt_spec_ui_changed()

    def _gather_desktop_sculpt_spec_opts(self) -> dict:
        return {
            "region_behavior": str(self.combo_sculpt_behavior.currentData() or "local_curve"),
            "scope": str(self.combo_sculpt_scope.currentData() or "all"),
            "falloff_mm": float(self.spin_sculpt_falloff.value()),
            "brush_radius_mm": float(self.spin_sculpt_brush_r.value()),
            "protect_center_shaft": bool(self.chk_sculpt_pin_stem.isChecked()),
            "mirror_enabled": bool(self.chk_sculpt_mirror.isChecked()),
            "mirror_axis_x_mm": float(self.spin_sculpt_axis_x.value()),
            "mirror_mode": str(self.combo_sculpt_mirror_mode.currentData() or "displacement"),
            "pivot_mm": [float(self.spin_sculpt_piv_x.value()), float(self.spin_sculpt_piv_y.value())],
        }

    def _on_sculpt_spec_ui_changed(self, *_args) -> None:
        if self._suppress_sculpt_signals or self._current_doc is None:
            return
        if getattr(self._session, "_sculpt_tx_base_paths", None) is not None:
            self._on_sculpt_sliders_changed()
            return
        self._sync_session_from_doc()
        self._session.sculpt_select(action="set", spec=self._gather_desktop_sculpt_spec_opts(), on_active_preview="discard")
        self._sync_sculpt_overlay_from_session(sync_target_wh=False)

    def _on_sculpt_select_action(self, act: str) -> None:
        if self._current_doc is None or not self._resolve_active_desktop_sculpt_preview():
            return
        self._sync_session_from_doc()
        if act == "use_current_selection" and 0 <= self.vector_view.selected_index < len(self._current_doc.paths):
            rec = self._current_doc.paths[self.vector_view.selected_index]
            self._session._last_selected_contour = {"path_id": rec.path_id, "subpath_index": self.vector_view.selected_subpath_index}
        res = self._session.sculpt_select(action=act, on_active_preview="discard")
        if res.get("error"):
            self.statusBar().showMessage(f"⚠️ {res['error']}")
            return
        self._set_sculpt_zone_dropdown_custom()
        self._sync_sculpt_overlay_from_session(sync_target_wh=True)
        self.statusBar().showMessage(f"Sculpt selection ({act}): {res.get('affected_contour_count', 0)} contour(s) affected.")

    def _set_sculpt_zone_dropdown_custom(self) -> None:
        for cb in (self.combo_sculpt_zone, self.combo_sculpt_bar_zone):
            idx = cb.findData("custom")
            if idx >= 0:
                cb.blockSignals(True)
                cb.setCurrentIndex(idx)
                cb.blockSignals(False)

    def _on_sculpt_sel_box_spin_edited(self) -> None:
        if self._suppress_sculpt_signals or self._current_doc is None or not self._resolve_active_desktop_sculpt_preview():
            return
        x = self.spin_sc_sel_x.value()
        y = self.spin_sc_sel_y.value()
        w = max(1.0, self.spin_sc_sel_w.value())
        h = max(1.0, self.spin_sc_sel_h.value())
        self._sync_session_from_doc()
        self._session.sculpt_select(action="move_or_resize", new_rect_mm=[x, y, x + w, y + h], on_active_preview="discard")
        self._set_sculpt_zone_dropdown_custom()
        self._sync_sculpt_overlay_from_session(sync_target_wh=True)

    def _on_canvas_sculpt_live_changed(self, info: dict) -> None:
        if self._current_doc is None:
            return
        kind = str(info.get("kind", ""))
        if kind == "alt_sculpt_activated":
            self.btn_sculpt_mode.blockSignals(True)
            self.btn_sculpt_mode.setChecked(True)
            self.btn_sculpt_mode.blockSignals(False)
            self.sculpt_tools_widget.setVisible(True)
            return
        if kind == "segment_pt_a_set":
            self.statusBar().showMessage("Boundary Segment: Point A set — click Point B along the contour to isolate the arc.")
            return
        if kind == "pivot_moved":
            self._suppress_sculpt_signals = True
            self.spin_sculpt_piv_x.setValue(float(info["pivot_x_mm"]))
            self.spin_sculpt_piv_y.setValue(float(info["pivot_y_mm"]))
            self._suppress_sculpt_signals = False
            self._on_sculpt_spec_ui_changed()
            return
        if kind == "region_drag_live":
            nb = info["new_rect_mm"]
            self._sync_session_from_doc()
            self._session.sculpt_select(action="move_or_resize", new_rect_mm=nb, on_active_preview="discard")
            self._set_sculpt_zone_dropdown_custom()
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)
            return
        if kind in ("custom_box_set", "pin_box_set", "click_contour", "resolve_segment", "draw_complete"):
            if not self._resolve_active_desktop_sculpt_preview():
                return
            self._sync_session_from_doc()
            opts = self._gather_desktop_sculpt_spec_opts()
            opts["pivot_mm"] = None
            if kind == "custom_box_set":
                self._session.sculpt_select(action="set", spec={**opts, "tool": "rectangle", "rect_mm": info["rect_mm"]}, on_active_preview="discard")
            elif kind == "pin_box_set":
                self._session.sculpt_select(action="add_pin_box", pin_box_mm=info["pin_box_mm"], on_active_preview="discard")
            elif kind == "click_contour":
                self._session.sculpt_select(action="click_contour", pt_mm=[info["x_mm"], info["y_mm"]], additive=bool(info.get("additive", False)), on_active_preview="discard")
            elif kind == "resolve_segment":
                self._session.sculpt_select(action="resolve_segment", pt_a_mm=info["pt_a_mm"], pt_b_mm=info["pt_b_mm"], on_active_preview="discard")
            elif kind == "draw_complete":
                dt = info["tool"]
                pts_mm = info["pts_mm"]
                if dt == "lasso" and len(pts_mm) >= 3:
                    self._session.sculpt_select(action="set", spec={**opts, "tool": "lasso", "lasso_pts_mm": pts_mm}, on_active_preview="discard")
                elif dt == "brush" and len(pts_mm) >= 1:
                    cur_s = self._session._ensure_sculpt_spec()
                    prev_st = list(cur_s.brush_strokes_mm) if cur_s.tool == "brush" else []
                    prev_st.append({"pts_mm": pts_mm, "radius_mm": self.spin_sculpt_brush_r.value()})
                    self._session.sculpt_select(action="set", spec={**opts, "tool": "brush", "brush_strokes_mm": prev_st}, on_active_preview="discard")
            self._set_sculpt_zone_dropdown_custom()
            sel = self._sync_sculpt_overlay_from_session(sync_target_wh=True)
            self.statusBar().showMessage(
                f"Selected {sel.get('width_mm', 0):.1f} × {sel.get('height_mm', 0):.1f} mm ({sel.get('affected_contour_count', 0)} contours)."
            )
            return
        if kind == "handle_deform_live":
            self._suppress_sculpt_signals = True
            try:
                if "dx_mm" in info:
                    self.spin_sculpt_dx.setValue(float(info["dx_mm"]))
                    self.spin_sculpt_dy.setValue(float(info["dy_mm"]))
                if "stretch_x_pct" in info:
                    self.spin_sculpt_stretch.setValue(float(info["stretch_x_pct"]))
                    self.slider_sculpt_stretch.setValue(int(round(float(info["stretch_x_pct"]))))
                if "bend_mm" in info:
                    self.spin_sculpt_bend.setValue(float(info["bend_mm"]))
                    self.slider_sculpt_bend.setValue(int(round(float(info["bend_mm"]))))
                if "stretch_y_pct" in info:
                    self.spin_sculpt_vscale.setValue(float(info["stretch_y_pct"]))
                    self.slider_sculpt_vscale.setValue(int(round(float(info["stretch_y_pct"]))))
            finally:
                self._suppress_sculpt_signals = False
            self._on_sculpt_sliders_changed()

    def _populate_desktop_sculpt_hazards(self, haz_dict: dict | None) -> None:
        self.list_sculpt_hazards.clear()
        hazards = (haz_dict or {}).get("hazards") or []
        self.list_sculpt_hazards.setVisible(bool(hazards))
        for h in hazards[:14]:
            icon = "🛑" if h.get("severity") == "error" else "⚠️"
            item = QListWidgetItem(f"{icon} {h.get('stable_id')} · {h.get('message')}")
            item.setData(Qt.ItemDataRole.UserRole, (h.get("path_id"), int(h.get("subpath_index", 0))))
            self.list_sculpt_hazards.addItem(item)

    def _on_sculpt_sliders_changed(self, _val: float = 0.0) -> None:
        if self._suppress_sculpt_signals or self._current_doc is None or not self._current_doc.paths:
            return
        if getattr(self._session, "_sculpt_tx_base_paths", None) is None:
            self._sync_session_from_doc()
            self._sculpt_slider_base_paths = list(self._current_doc.paths)

        tw = self.spin_sculpt_target_w.value() if self.spin_sculpt_target_w.value() > 0.05 else None
        th = self.spin_sculpt_target_h.value() if self.spin_sculpt_target_h.value() > 0.05 else None
        params = {
            "dx_mm": self.spin_sculpt_dx.value(),
            "dy_mm": self.spin_sculpt_dy.value(),
            "target_width_mm": tw,
            "target_height_mm": th,
            "stretch_x_pct": self.spin_sculpt_stretch.value(),
            "stretch_y_pct": self.spin_sculpt_vscale.value(),
            "bend_mm": self.spin_sculpt_bend.value(),
            "bend_direction": str(self.combo_sculpt_bend_dir.currentData() or "up_down"),
            "rotate_deg": self.spin_sculpt_rot.value(),
            "smooth_tolerance_mm": self.spin_sculpt_smooth.value(),
            "min_bridge_mm": self.spin_min_bridge_mm.value() if hasattr(self, "spin_min_bridge_mm") else 3.0,
        }
        res = self._session.sculpt_preview_v2(
            seq=0,
            selection=self._gather_desktop_sculpt_spec_opts(),
            params=params,
        )
        self._current_doc.paths = list(self._session.doc.paths)
        self._current_doc.stats = compute_stats(self._current_doc.paths)
        self.vector_view.set_mm_per_px(self._current_doc.mm_per_px)
        self.vector_view.set_sculpt_options(overlay_info=res.get("selection"))
        self.vector_view.set_vector_data(
            self._current_doc.paths,
            self._current_doc.canvas_width_px,
            self._current_doc.canvas_height_px,
            fit=False,
        )
        sel_i = res.get("selection") or {}
        self.lbl_sculpt_affected.setText(
            f"Affected: {sel_i.get('affected_contour_count', 0)} contours · {sel_i.get('affected_segment_count', 0)} segs | ● PREVIEW"
        )
        self._populate_desktop_sculpt_hazards(res.get("cnc_hazards"))
        self._refresh_3d_preview_if_active()

    def _reset_sculpt_slider_widgets_zero(self) -> None:
        self._suppress_sculpt_signals = True
        try:
            for sl in (self.slider_sculpt_stretch, self.slider_sculpt_vscale, self.slider_sculpt_bend, self.slider_sculpt_rot):
                sl.setValue(0)
            for sp in (
                self.spin_sculpt_dx,
                self.spin_sculpt_dy,
                self.spin_sculpt_target_w,
                self.spin_sculpt_target_h,
                self.spin_sculpt_stretch,
                self.spin_sculpt_vscale,
                self.spin_sculpt_bend,
                self.spin_sculpt_rot,
                self.spin_sculpt_smooth,
            ):
                sp.setValue(0.0)
        finally:
            self._suppress_sculpt_signals = False

    def _on_commit_sculpt_sliders(self, silent_if_zero: bool = False) -> None:
        if self._current_doc is None:
            return
        if getattr(self._session, "_sculpt_tx_base_paths", None) is None and self._sculpt_slider_base_paths is None:
            if not silent_if_zero:
                self.statusBar().showMessage("Adjust a Sculpt control or drag a handle first to preview, then click Apply.")
            return
        base = list(getattr(self._session, "_sculpt_tx_base_paths", None) or self._sculpt_slider_base_paths or self._current_doc.paths)
        min_b = self.spin_min_bridge_mm.value() if hasattr(self, "spin_min_bridge_mm") else 3.0
        res = self._session.sculpt_commit_v2(min_bridge_mm=min_b)
        edited = list(self._session.doc.paths)
        self._sculpt_slider_base_paths = None
        self._reset_sculpt_slider_widgets_zero()
        self._populate_desktop_sculpt_hazards(res.get("cnc_hazards"))
        if edited != base:
            self._undo_stack.append(base)
            if len(self._undo_stack) > 50:
                self._undo_stack.pop(0)
            self._redo_stack.clear()
            self._current_doc.is_clearance_stale = True
            self._apply_paths(edited, refresh_view=True)
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)
            haz_cnt = len((res.get("cnc_hazards") or {}).get("hazards") or [])
            self.statusBar().showMessage(
                f"✓ Applied Sculpt edit (1 Undo step) — ⚠️ {haz_cnt} CNC hazard warning(s)." if haz_cnt
                else "✓ Applied Sculpt edit across layers (press Cmd+Z anytime to Undo)."
            )

    def _on_reset_sculpt_sliders(self) -> None:
        self._reset_sculpt_slider_widgets_zero()
        self._populate_desktop_sculpt_hazards(None)
        if self._current_doc is not None and (
            getattr(self._session, "_sculpt_tx_base_paths", None) is not None or self._sculpt_slider_base_paths is not None
        ):
            res = self._session.sculpt_cancel_v2()
            self._sculpt_slider_base_paths = None
            if self._session.doc is not None:
                self._current_doc.paths = list(self._session.doc.paths)
                self._current_doc.stats = compute_stats(self._current_doc.paths)
            self._sync_all_views_from_project_model()
            self._sync_sculpt_overlay_from_session(sync_target_wh=True)
            self.statusBar().showMessage("✕ Cancelled Sculpt preview — exact pre-preview geometry restored.")

    def _on_vector_selection_changed(self, idx: int) -> None:
        if idx >= 0 and self._current_doc is not None:
            rec = self._current_doc.paths[idx]
            seg_total = sum(len(sp.segments) for sp in rec.subpaths)
            self.statusBar().showMessage(
                f"Selected {rec.path_id}: {len(rec.subpaths)} contour(s), {seg_total} segment(s). Drag a box or Shift+click nodes."
            )
        self._update_selected_contour_info()
        self._update_controls_state()

    def _on_node_selection_changed(self, count: int) -> None:
        if count > 0:
            self.statusBar().showMessage(
                f"{count} node(s) selected — drag any selected node to move all, or press Delete."
            )

    def _on_paths_committed(self, new_paths: list[PathRecord]) -> None:
        if self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._apply_paths(new_paths, refresh_view=False)

    def _apply_paths(self, paths: list[PathRecord], refresh_view: bool = True) -> None:
        if self._current_doc is None:
            return
        self._current_doc.paths = list(paths)
        self._current_doc.stats = compute_stats(self._current_doc.paths)
        if getattr(self._current_doc, "has_generated_toolpaths", False):
            self._current_doc.is_toolpath_stale = True
        self._current_doc.is_clearance_stale = True
        self._current_doc.release_state = "draft"
        self._current_doc.is_dirty = True
        self._exported_current = False
        self._sync_all_views_from_project_model()

    def _on_delete_path(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.delete_selected_nodes_or_path()

    def _on_to_circle(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.convert_selected_to_shape("circle")

    def _on_to_rect(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.convert_selected_to_shape("rectangle")

    def _on_new_project_clicked(self) -> None:
        if self._current_doc and getattr(self._current_doc, "is_dirty", False):
            reply = QMessageBox.question(
                self,
                "Unsaved Work Protection",
                "The active project has unsaved changes. Do you want to discard them and create a new project?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        from cnc_vector_studio.ui.new_project_dialog import NewProjectDialog

        dlg = NewProjectDialog(self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self.create_new_project_from_config(dlg.get_config())

    def create_new_project_from_config(self, cfg) -> None:
        """Create a clean empty project from NewProjectConfig (used by New Project dialog and tests)."""
        cw = max(20.0, float(cfg.canvas_width_mm))
        ch = max(20.0, float(cfg.canvas_height_mm))
        sw = max(20.0, float(cfg.stock_width_mm))
        sh = max(20.0, float(cfg.stock_height_mm))
        thick = max(2.0, float(cfg.stock_thickness_mm))

        canvas_w_px = max(50, int(round(cw / 0.5)))
        canvas_h_px = max(50, int(round(ch / 0.5)))
        layers = [
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
        ]
        doc = VectorDocument(
            canvas_width_px=canvas_w_px,
            canvas_height_px=canvas_h_px,
            physical_width_mm=cw,
            raw_svg="",
            paths=[],
            layers=layers,
            stats=compute_stats([]),
            project_name=str(cfg.project_name or "Untitled Project"),
            stock_width_mm=sw,
            stock_height_mm=sh,
            stock_thickness_mm=thick,
            is_dirty=False,
            groups=[],
        )
        self._current_doc = doc
        self._current_project_path = None
        self._image_info = None
        self._desktop_relief_view_mode = None
        use_target = bool(getattr(cfg, "use_target_part", False) and cfg.target_part_width_mm and cfg.target_part_height_mm)
        self._pending_target_part = (
            (float(cfg.target_part_width_mm), float(cfg.target_part_height_mm), bool(cfg.keep_proportions))
            if use_target
            else None
        )
        # Persist New Project configuration directly into the shared TwoSidedSetupSpec (same config used by Setup!)
        self._sync_session_from_doc()
        if self._session.doc is None:
            self._session.doc = doc
        setup = self._session.get_two_sided_setup()
        setup.job_type = str(getattr(cfg, "job_type", "two_sided") or "two_sided")  # type: ignore[assignment]
        setup.display_units = "inch" if getattr(cfg, "display_units", "mm") == "inch" else "mm"
        setup.flip_axis = str(getattr(cfg, "flip_axis", "x_center") or "x_center")  # type: ignore[assignment]
        setup.planned_target_enabled = use_target
        if use_target and cfg.target_part_width_mm and cfg.target_part_height_mm:
            setup.planned_target_width_mm = float(cfg.target_part_width_mm)
            setup.planned_target_height_mm = float(cfg.target_part_height_mm)
        setup.planned_target_keep_proportions = bool(getattr(cfg, "keep_proportions", True))
        setup.stock_is_provisional = bool(getattr(cfg, "stock_is_provisional", True))
        rel_spec = self._session._ensure_relief_spec()
        rel_spec.stock_thickness_mm = thick
        self._session.save_two_sided_setup(setup)
        if self._session.doc is not None:
            self._current_doc = self._session.doc
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._reference_paths = []
        self._perfected_paths = []
        self.vector_view.set_underlay(None, 0.0)
        self.original_view.set_image_file(None)
        self.prepared_view.set_image_file(None)
        self.left_tabs.setVisible(False)
        self._set_active_viewport("vector")
        self._on_desktop_select_stage("artwork")
        self._sync_all_views_from_project_model()
        self._refresh_resume_buttons()
        self.vector_view.fit_content()
        t_note = (
            f" | Target Part: {cfg.target_part_width_mm:.1f} × {cfg.target_part_height_mm:.1f} mm"
            if self._pending_target_part
            else ""
        )
        self.statusBar().showMessage(
            f"Created new project '{doc.project_name}': Canvas {cw:.1f} × {ch:.1f} mm | Stock {sw:.1f} × {sh:.1f} × {thick:.1f} mm{t_note}"
        )

    def _on_import_into_clicked(self) -> None:
        if self._current_doc is None:
            # Auto-create a clean Ethiopian Cross default project so 'Import artwork' works in 1 click from Start Screen!
            preset = PROJECT_PRESETS.get("Ethiopian Cross: 550 × 900 mm") or next(iter(PROJECT_PRESETS.values()))
            canvas_w_px = max(50, int(round(preset.canvas_width_mm / 0.5)))
            canvas_h_px = max(50, int(round(preset.canvas_height_mm / 0.5)))
            self._current_doc = VectorDocument(
                canvas_width_px=canvas_w_px,
                canvas_height_px=canvas_h_px,
                physical_width_mm=preset.canvas_width_mm,
                raw_svg="",
                paths=[],
                layers=[
                    LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
                    LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
                ],
                stats=compute_stats([]),
                project_name="New Cross Project",
                stock_width_mm=preset.stock_width_mm,
                stock_height_mm=preset.stock_height_mm,
                stock_thickness_mm=preset.stock_thickness_mm,
                is_dirty=False,
                groups=[],
            )
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Import Into Active Project",
            "",
            "Vector & Images (*.svg *.dxf *.png *.jpg *.jpeg *.bmp *.cncvector);;SVG (*.svg);;DXF (*.dxf);;Project Archive (*.cncvector);;Images (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path_str:
            return
        src_path = Path(path_str)
        replace_existing = False
        if self._current_doc.paths:
            msg = QMessageBox(self)
            msg.setWindowTitle("Import Artwork Into Active Project")
            msg.setText(f"Active project already contains {len(self._current_doc.paths)} path(s) ({self._current_doc.stats.subpath_contours} contours).")
            msg.setInformativeText("Do you want to REPLACE the active artwork cleanly (Undoable), or ADD alongside existing geometry?")
            btn_rep = msg.addButton("Replace Active Artwork", QMessageBox.ButtonRole.AcceptRole)
            btn_add = msg.addButton("Add to Canvas", QMessageBox.ButtonRole.ActionRole)
            btn_can = msg.addButton(QMessageBox.StandardButton.Cancel)
            msg.setDefaultButton(btn_rep)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == btn_can:
                return
            replace_existing = (clicked == btn_rep)
            if replace_existing:
                self._undo_stack.append(list(self._current_doc.paths))
                if len(self._undo_stack) > 50:
                    self._undo_stack.pop(0)
                self._redo_stack.clear()
                self._current_doc.paths = []
                self._current_doc.stats = compute_stats([])

        if src_path.suffix.lower() == ".svg" and not replace_existing:
            self._import_svg_into_project(src_path)
            return
        self.statusBar().showMessage(f"Importing '{src_path.name}'...")
        QApplication.processEvents()
        suf = src_path.suffix.lower()
        new_paths: list[PathRecord] = []
        imp_mm_per_px = self._current_doc.mm_per_px

        try:
            if suf == ".svg":
                imp_doc = load_svg_file(src_path, default_width_mm=self._current_doc.physical_width_mm)
                cur_ly_ids = {ly.layer_id for ly in self._current_doc.layers}
                has_cut_layer = "layer_cut" in cur_ly_ids
                has_engrave_layer = "layer_engrave" in cur_ly_ids
                new_paths = []
                for p in imp_doc.paths:
                    is_blue = (
                        (p.stroke and any(c in str(p.stroke).lower() for c in ("#0000f", "#00f", "blue")))
                        or (p.fill and any(c in str(p.fill).lower() for c in ("#0000f", "#00f", "blue")))
                        or "engrave" in p.path_id.lower()
                        or p.layer_id == "layer_engrave"
                    )
                    if is_blue and has_engrave_layer:
                        target_ly = "layer_engrave"
                    elif has_cut_layer:
                        target_ly = "layer_cut"
                    else:
                        target_ly = p.layer_id
                    new_paths.append(replace(p, layer_id=target_ly))
                imp_mm_per_px = imp_doc.mm_per_px
                for ly in imp_doc.layers:
                    if ly.layer_id not in cur_ly_ids and any(p.layer_id == ly.layer_id for p in new_paths):
                        self._current_doc.layers.append(ly)
            elif suf == ".dxf":
                imp_doc, _ = load_dxf_file(src_path)
                cur_ly_ids = {ly.layer_id for ly in self._current_doc.layers}
                has_cut_layer = "layer_cut" in cur_ly_ids
                has_engrave_layer = "layer_engrave" in cur_ly_ids
                new_paths = []
                for p in imp_doc.paths:
                    is_blue = (
                        (p.stroke and any(c in str(p.stroke).lower() for c in ("#0000f", "#00f", "blue")))
                        or (p.fill and any(c in str(p.fill).lower() for c in ("#0000f", "#00f", "blue")))
                        or "engrave" in p.path_id.lower()
                        or p.layer_id == "layer_engrave"
                    )
                    if is_blue and has_engrave_layer:
                        target_ly = "layer_engrave"
                    elif has_cut_layer:
                        target_ly = "layer_cut"
                    else:
                        target_ly = p.layer_id
                    new_paths.append(replace(p, layer_id=target_ly))
                imp_mm_per_px = imp_doc.mm_per_px
                for ly in imp_doc.layers:
                    if ly.layer_id not in cur_ly_ids and any(p.layer_id == ly.layer_id for p in new_paths):
                        self._current_doc.layers.append(ly)
            elif suf == ".cncvector":
                from cnc_vector_studio.projects.archive import load_project_archive
                imp_doc, imp_info = load_project_archive(src_path, self._work_dir)
                new_paths = imp_doc.paths
                imp_mm_per_px = imp_doc.mm_per_px
                # Merge any missing layers from archive
                cur_ly_ids = {ly.layer_id for ly in self._current_doc.layers}
                for ly in imp_doc.layers:
                    if ly.layer_id not in cur_ly_ids:
                        self._current_doc.layers.append(ly)
            elif suf in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
                self._sync_session_from_doc()
                self._undo_stack.append(list(self._current_doc.paths))
                res = self._session.import_into_project(src_path, mode="fit", margin_mm=10.0)
                self._current_doc = self._session.doc
                self._image_info = self._session.image_info or load_and_normalize_image(src_path, self._work_dir)
                # Ensure Original & Prepared raster panels immediately display the actual color PNG & prepared view!
                self._refresh_desktop_raster_views()
                self.vector_view.set_underlay(src_path, 0.35, source_art_box_norm=self._get_or_compute_source_art_box_norm())
                self._sync_all_views_from_project_model()
                self.vector_view.fit_content()
                # Automatically run Check Artwork & populate Artwork Review list!
                if hasattr(self, "_on_desktop_review_trace_clicked"):
                    self._on_desktop_review_trace_clicked(open_raster=True)
                ib = res.get("imported_bounds_mm", {})
                self.statusBar().showMessage(
                    f"Imported & traced '{src_path.name}' ({ib.get('width_mm', 0.0):.1f} × {ib.get('height_mm', 0.0):.1f} mm). Review Trace ready."
                )
                return
            else:
                raise ValueError(f"Unsupported file format: {src_path.suffix}")

            if not new_paths:
                raise ValueError(f"No vector paths could be imported from '{src_path.name}'.")

            # Determine placement / scaling
            doc_scale = imp_mm_per_px / self._current_doc.mm_per_px
            if not self._current_doc.paths:
                # Active project is currently empty: convert to doc pixels, then center & fit cleanly inside canvas
                scaled_to_doc, _ = transform_paths(
                    new_paths,
                    self._current_doc.mm_per_px,
                    scale_x=doc_scale,
                    scale_y=doc_scale,
                    custom_pivot_mm=(0.0, 0.0),
                )
                raw_b = compute_artwork_bounds(scaled_to_doc, self._current_doc.mm_per_px)
                raw_w = raw_b["width_mm"]
                raw_h = raw_b["height_mm"]
                canvas_w = self._current_doc.physical_width_mm
                canvas_h = self._current_doc.physical_height_mm

                avail_w = max(10.0, canvas_w - 20.0)
                avail_h = max(10.0, canvas_h - 20.0)
                fit_scale = min(avail_w / max(1e-4, raw_w), avail_h / max(1e-4, raw_h))

                target_cx = canvas_w * 0.5
                target_cy = canvas_h * 0.5
                cur_cx = (raw_b["min_x_mm"] + raw_b["max_x_mm"]) * 0.5
                cur_cy = (raw_b["min_y_mm"] + raw_b["max_y_mm"]) * 0.5

                fitted_paths, _ = transform_paths(
                    scaled_to_doc,
                    self._current_doc.mm_per_px,
                    dx_mm=target_cx - cur_cx,
                    dy_mm=target_cy - cur_cy,
                    scale_x=fit_scale,
                    scale_y=fit_scale,
                    pivot_type="center",
                )
            else:
                fitted_paths, _ = transform_paths(
                    new_paths,
                    self._current_doc.mm_per_px,
                    scale_x=doc_scale,
                    scale_y=doc_scale,
                    custom_pivot_mm=(0.0, 0.0),
                )

            self._undo_stack.append(list(self._current_doc.paths))
            self._current_doc.paths.extend(fitted_paths)
            self._current_doc.stats = compute_stats(self._current_doc.paths)
            self._current_doc.is_dirty = True
            self._current_doc.is_toolpath_stale = True
            self._current_doc.release_state = "draft"
            self._sync_all_views_from_project_model()
            self.vector_view.fit_content()
            if suf in (".svg", ".dxf"):
                has_engrave = any(p.layer_id == "layer_engrave" or (p.stroke and "#0000f" in str(p.stroke).lower()) for p in new_paths)
                if not has_engrave:
                    self.statusBar().showMessage(f"Imported '{src_path.name}': through-cut vectors only. (Notice: shallow engraving not found in file)", 10000)
                else:
                    self.statusBar().showMessage(f"Imported {len(fitted_paths)} path(s) from '{src_path.name}' into active project.")
            else:
                self.statusBar().showMessage(f"Imported {len(fitted_paths)} path(s) from '{src_path.name}' into active project.")
        except Exception as exc:
            self._update_workspace_state()
            QMessageBox.warning(self, "Import Error", f"Failed to import '{src_path.name}': {exc}")

    def _import_svg_into_project(self, src_path: Path) -> None:
        """Review an SVG's physical geometry and mapping before changing the project."""
        try:
            incoming = load_svg_file(src_path)
            if not incoming.paths:
                raise ValueError("No supported vector paths were found.")
            bounds = compute_artwork_bounds(incoming.paths, incoming.mm_per_px)
            unassigned = [path for path in incoming.paths if path.layer_id == "layer_unassigned"]
            color_fallback = False
            if unassigned:
                choice, accepted = QInputDialog.getItem(
                    self,
                    "Review SVG layer mapping",
                    f"{len(unassigned)} path(s) have no explicit machining layer. Choose their mapping:",
                    ["Keep Unassigned (safe)", "Map black fills to Cut and blue fills to Engrave", "Assign all to Reference"],
                    0,
                    False,
                )
                if not accepted:
                    return
                color_fallback = choice.startswith("Map black")
                reference_fallback = choice.startswith("Assign all")
            else:
                reference_fallback = False
            layer_counts = {lid: sum(path.layer_id == lid for path in incoming.paths) for lid in ("layer_cut", "layer_engrave", "layer_unassigned")}
            reply = QMessageBox.question(
                self,
                "Review SVG import",
                f"{src_path.name}\n\n"
                f"Source: {incoming.physical_width_mm:.3f} × {incoming.physical_height_mm:.3f} mm\n"
                f"Curve bounds: {bounds['width_mm']:.3f} × {bounds['height_mm']:.3f} mm\n"
                f"Cut: {layer_counts['layer_cut']} path(s) · Engrave: {layer_counts['layer_engrave']} path(s) · Unassigned: {layer_counts['layer_unassigned']} path(s)\n\n"
                "Import at original physical size and original coordinates?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._sync_session_from_doc()
            self._undo_stack.append(list(self._current_doc.paths))
            result = self._session.import_into_project(src_path, mode="keep")
            imported_ids = set(self._current_doc.groups[-1]["path_ids"]) if self._current_doc.groups else set()
            if color_fallback or reference_fallback:
                mapped = []
                for path in self._current_doc.paths:
                    if path.path_id not in imported_ids or path.layer_id != "layer_unassigned":
                        mapped.append(path)
                        continue
                    if reference_fallback:
                        new_layer = "layer_reference"
                    else:
                        color = (path.fill or path.stroke or "").lower()
                        new_layer = "layer_engrave" if color in {"#0000f7", "#009cff", "#0000ff", "#00f", "blue"} else "layer_cut" if color in {"#000000", "#000", "black"} else "layer_unassigned"
                    mapped.append(replace(path, layer_id=new_layer))
                self._current_doc.paths = mapped
                for layer in incoming.layers:
                    if layer.layer_id not in {ly.layer_id for ly in self._current_doc.layers}:
                        self._current_doc.layers.append(layer)
                if reference_fallback and "layer_reference" not in {ly.layer_id for ly in self._current_doc.layers}:
                    self._current_doc.layers.append(LayerRecord("layer_reference", "Reference", operation_role="reference"))
                self._current_doc.stats = compute_stats(mapped)
            self._sync_all_views_from_project_model()
            self.statusBar().showMessage(
                f"Imported {result['paths_added']} SVG path(s) at original physical size; review Cut/Engrave layers before CAM.", 12000
            )
        except Exception as exc:
            QMessageBox.warning(self, "Import Error", f"Could not import '{src_path.name}': {exc}")

    def _on_suggest_shape_clicked(self) -> None:
        if self._current_doc is None or not self.vector_view.edit_mode:
            return
        p_idx = self.vector_view.selected_index
        sp_idx = self.vector_view.selected_subpath_index
        if not (0 <= p_idx < len(self._current_doc.paths)):
            QMessageBox.information(self, "Suggest Shape", "Select a path or contour first.")
            return
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        sp = rec.subpaths[sp_idx]
        suggestions = suggest_shapes_for_subpath(sp, self._current_doc.mm_per_px)
        if not suggestions:
            QMessageBox.information(self, "Suggest Shape", "No clean shape fits this contour within acceptable error.")
            return

        items = [
            f"{s['display_name']} — Error: ±{s['max_deviation_mm']:.2f}mm ({s['node_reduction_pct']}% node reduction, {s['confidence']} confidence)"
            for s in suggestions
        ]
        choice, ok = QInputDialog.getItem(
            self,
            "Suggest Shape Candidates",
            f"Evaluated {len(suggestions)} canonical shape candidates for contour #{sp_idx}:",
            items,
            0,
            False,
        )
        if ok and choice:
            idx = items.index(choice)
            chosen_shape = suggestions[idx]["shape_type"]
            self._undo_stack.append(list(self._current_doc.paths))
            self.vector_view.convert_selected_to_shape(chosen_shape)
            self.statusBar().showMessage(f"Replaced contour #{sp_idx} with clean {chosen_shape} (Error: ±{suggestions[idx]['max_deviation_mm']}mm).")

    def _on_fit_all_artwork(self) -> None:
        if self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        bounds = compute_artwork_bounds(self._current_doc.paths, self._current_doc.mm_per_px)
        cur_w = bounds["width_mm"]
        cur_h = bounds["height_mm"]
        avail_w = max(10.0, self._current_doc.physical_width_mm - 20.0)
        avail_h = max(10.0, self._current_doc.physical_height_mm - 20.0)
        scale = min(avail_w / max(1e-4, cur_w), avail_h / max(1e-4, cur_h))

        new_paths, _ = transform_paths(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            scale_x=scale,
            scale_y=scale,
            pivot_type="center",
        )
        self._apply_paths(new_paths)
        self.statusBar().showMessage(f"Fitted all artwork to canvas (proportions preserved, scale: {scale:.3f}).")

    def _on_align_artwork(self, mode: str) -> None:
        if self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        new_paths, _ = align_paths_in_canvas(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            self._current_doc.physical_width_mm,
            self._current_doc.physical_height_mm,
            mode=mode,
            margin_mm=10.0,
        )
        self._apply_paths(new_paths)
        self.statusBar().showMessage(f"Aligned artwork ({mode}).")

    def _on_transform_rotate(self, deg: float) -> None:
        if self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        new_paths, _ = transform_paths(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            rotation_deg=deg,
            pivot_type="center",
        )
        self._apply_paths(new_paths)
        self.statusBar().showMessage(f"Rotated artwork {deg}° around canvas center.")

    def _on_transform_flip(self, axis: str) -> None:
        if self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        new_paths, _ = transform_paths(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            flip_h=(axis == "h"),
            flip_v=(axis == "v"),
            pivot_type="center",
        )
        self._apply_paths(new_paths)
        self.statusBar().showMessage(f"Flipped artwork {axis} (winding & hole nesting preserved).")

    def _on_straighten(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.straighten_selected()

    def _on_align_h(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.align_selected("horizontal")

    def _on_align_v(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.align_selected("vertical")

    def _on_smooth(self) -> None:
        if self.vector_view.edit_mode:
            self.vector_view.smooth_selected()

    def _on_pin_mode_toggled(self, checked: bool) -> None:
        if checked and self.btn_region_mode.isChecked():
            self.btn_region_mode.setChecked(False)
        self.vector_view.set_pin_mode(checked)
        if checked:
            self.statusBar().showMessage("Pin mode: click any corner, node, or axis to mark coordinates.")

    def _on_region_mode_toggled(self, checked: bool) -> None:
        if checked and self.btn_pin_mode.isChecked():
            self.btn_pin_mode.setChecked(False)
        self.vector_view.set_region_mode(checked)
        if checked:
            self.statusBar().showMessage(
                "Select Region mode: drag a magenta box over the area you want fixed (click once to clear)."
            )

    def _on_region_selected(self, rect_obj: object) -> None:
        self._gemini_dock.refresh_context_banner()
        if rect_obj is None:
            self.statusBar().showMessage("Cleared region box (actions apply to full document).")
        elif self._current_doc is not None and isinstance(rect_obj, tuple):
            mm = self._current_doc.mm_per_px
            rx0, ry0, rx1, ry1 = rect_obj
            self.statusBar().showMessage(
                f"Selected region ({rx0*mm:.1f}, {ry0*mm:.1f}) → ({rx1*mm:.1f}, {ry1*mm:.1f}) mm."
            )

    def _on_pin_placed(self, x_px: float, y_px: float) -> None:
        if self._current_doc is not None:
            mm = self._current_doc.mm_per_px
            self.statusBar().showMessage(
                f"Pinned at ({x_px * mm:.2f} mm, {y_px * mm:.2f} mm). Click 'AI Assistant' to ask or copy."
            )

    def _build_ai_context(self) -> dict:
        sidebar = {
            "preset": self.combo_preset.currentText(),
            "mode": self.combo_mode.currentText(),
            "black_white_cutoff": self.spin_threshold.value(),
            "remove_tiny_dots_px": self.spin_despeckle.value(),
            "ignore_small_specks": self.spin_speckle.value(),
            "corner_sharpness": self.spin_corner.value(),
            "curve_accuracy": self.spin_precision.value(),
            "width_mm": round(self.spin_width_mm.value(), 2),
            "min_feature_mm": round(self.spin_min_feat.value(), 2),
            "wireframe": self.chk_wireframe.isChecked(),
        }
        if self._current_doc is None:
            return {"status": "No vector loaded yet", "sidebar_settings": sidebar}

        idx = self.vector_view.selected_index
        rec = self._current_doc.paths[idx] if 0 <= idx < len(self._current_doc.paths) else None
        
        from cnc_vector_studio.geometry.cnc_analysis import analyze_cnc_geometry
        from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
        bounds = compute_artwork_bounds(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            self._current_doc.canvas_width_px,
            self._current_doc.canvas_height_px,
        )

        doc_summary = {
            "canvas_width_mm": round(self._current_doc.physical_width_mm, 2),
            "canvas_height_mm": round(self._current_doc.physical_height_mm, 2),
            "stock_width_mm": round(getattr(self._current_doc, "stock_width_mm", 0.0), 2),
            "stock_height_mm": round(getattr(self._current_doc, "stock_height_mm", 0.0), 2),
            "stock_thickness_mm": round(getattr(self._current_doc, "stock_thickness_mm", 24.0), 2),
            "artwork_bounds": bounds,
            "paths": self._current_doc.stats.path_elements,
            "contours": self._current_doc.stats.subpath_contours,
            "segments": self._current_doc.stats.segment_count,
            "sidebar_settings": sidebar,
        }

        layers_summary = [
            {
                "layer_id": ly.layer_id,
                "name": ly.name,
                "visible": ly.visible,
                "export_enabled": ly.export_enabled,
                "paths_count": sum(1 for p in self._current_doc.paths if p.layer_id == ly.layer_id),
                "subpaths_count": sum(len(p.subpaths) for p in self._current_doc.paths if p.layer_id == ly.layer_id),
            }
            for ly in self._current_doc.layers
        ]

        cam_settings = getattr(self._current_doc, "cam_settings", {})
        cam_summary = {
            "is_toolpath_stale": getattr(self._current_doc, "is_toolpath_stale", True),
            "release_state": getattr(self._current_doc, "release_state", "draft"),
            "toolpath_revision": getattr(self._current_doc, "toolpath_revision", 0),
            "operations": [
                {
                    "operation_id": op.get("operation_id"),
                    "name": op.get("name"),
                    "tool_id": op.get("tool_id"),
                    "target_depth_mm": op.get("target_depth_mm"),
                    "stepdown_mm": op.get("stepdown_mm"),
                    "feed_cut_mm_min": op.get("feed_cut_mm_min"),
                    "spindle_rpm": op.get("spindle_rpm"),
                    "tabs_enabled": op.get("tabs_enabled"),
                    "tab_count": op.get("tab_count"),
                }
                for op in cam_settings.get("operations", [])
            ] if isinstance(cam_settings, dict) else [],
        }

        rep = analyze_cnc_geometry(self._current_doc.paths, self._current_doc.mm_per_px)
        cnc_report = {
            "tiny_paths_count": rep.tiny_paths if isinstance(rep.tiny_paths, int) else len(rep.tiny_paths),
            "duplicate_paths_count": rep.duplicate_paths if isinstance(rep.duplicate_paths, int) else len(rep.duplicate_paths),
            "open_contours_count": rep.open_contours if isinstance(rep.open_contours, int) else len(rep.open_contours),
            "self_intersections": rep.self_intersections_status,
            "warnings": list(rep.warnings),
        }

        return build_geometry_context(
            rec=rec,
            subpath_idx=self.vector_view.selected_subpath_index,
            selected_nodes=self.vector_view.selected_nodes,
            pin_px=self.vector_view.pin_pos,
            mm_per_px=self._current_doc.mm_per_px,
            doc_summary=doc_summary,
            cam_summary=cam_summary,
            layers_summary=layers_summary,
            cnc_report=cnc_report,
            region_rect_px=self.vector_view.region_rect,
        )

    def _apply_ai_cam_proposals(self, cam_props: list[dict[str, Any]]) -> None:
        """Apply approved CAM setting proposals and invalidate toolpaths."""
        if self._current_doc is None or not isinstance(getattr(self._current_doc, "cam_settings", None), dict):
            return
        
        ops = self._current_doc.cam_settings.get("operations", [])
        modified = False
        for prop in cam_props:
            op_id = prop.get("operation_id")
            param = prop.get("parameter")
            val = prop.get("proposed_value")
            if not op_id or not param or val is None:
                continue
            for op in ops:
                if op.get("operation_id") == op_id:
                    op[param] = val
                    modified = True

        if modified:
            self._current_doc.is_toolpath_stale = True
            self._current_doc.release_state = "draft"
            self._current_doc.is_dirty = True
            self.statusBar().showMessage(f"Applied {len(cam_props)} CAM proposal(s). Toolpaths marked stale.")

    def _apply_ai_settings(self, settings: dict) -> None:
        if "black_white_cutoff" in settings:
            self.spin_threshold.setValue(int(settings["black_white_cutoff"]))
        if "remove_tiny_dots_px" in settings:
            self.spin_despeckle.setValue(int(settings["remove_tiny_dots_px"]))
        if "ignore_small_specks" in settings:
            self.spin_speckle.setValue(int(settings["ignore_small_specks"]))
        if "corner_sharpness" in settings:
            self.spin_corner.setValue(int(settings["corner_sharpness"]))
        if "curve_accuracy" in settings:
            self.spin_precision.setValue(int(settings["curve_accuracy"]))
        if "min_feature_mm" in settings:
            self.spin_min_feat.setValue(float(settings["min_feature_mm"]))
        if "width_mm" in settings:
            self.spin_width_mm.setValue(float(settings["width_mm"]))

    def _capture_vector_snapshot_b64(self) -> str | None:
        if self._current_doc is None:
            return None
        viewport = self.vector_view.viewport()
        pix = viewport.grab()
        if pix.isNull():
            return None

        # Increase visual detail appropriately for inspecting a selected feature or region
        target_pix = pix
        if self.vector_view.region_rect is not None:
            rx, ry, rw, rh = self.vector_view.region_rect
            p1 = self.vector_view.mapFromScene(rx, ry)
            p2 = self.vector_view.mapFromScene(rx + rw, ry + rh)
            crop_x = max(0, min(p1.x(), p2.x()) - 15)
            crop_y = max(0, min(p1.y(), p2.y()) - 15)
            crop_w = min(pix.width() - crop_x, abs(p2.x() - p1.x()) + 30)
            crop_h = min(pix.height() - crop_y, abs(p2.y() - p1.y()) + 30)
            if crop_w > 20 and crop_h > 20:
                target_pix = pix.copy(int(crop_x), int(crop_y), int(crop_w), int(crop_h))
        elif self.vector_view.selected_index >= 0 and self.vector_view.selected_index < len(self._current_doc.paths):
            rec = self._current_doc.paths[self.vector_view.selected_index]
            sp_i = self.vector_view.selected_subpath_index
            if 0 <= sp_i < len(rec.subpaths):
                sp = rec.subpaths[sp_i]
                bbox = subpath_bbox(sp)
                p1 = self.vector_view.mapFromScene(bbox[0], bbox[1])
                p2 = self.vector_view.mapFromScene(bbox[2], bbox[3])
                crop_x = max(0, min(p1.x(), p2.x()) - 20)
                crop_y = max(0, min(p1.y(), p2.y()) - 20)
                crop_w = min(pix.width() - crop_x, abs(p2.x() - p1.x()) + 40)
                crop_h = min(pix.height() - crop_y, abs(p2.y() - p1.y()) + 40)
                if crop_w > 25 and crop_h > 25:
                    target_pix = pix.copy(int(crop_x), int(crop_y), int(crop_w), int(crop_h))

        scaled = target_pix.scaled(
            512, 512, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        scaled.save(buf, "PNG")
        return base64.b64encode(bytes(buf.data())).decode("ascii")

    def _apply_ai_action(self, action: str, tol: float) -> str:
        if action == "regularize_shapes":
            return self._on_clean_regularize()
        elif action == "coarsen_grids":
            if self._current_doc is None:
                return "No document loaded."
            factor = max(2, min(4, int(round(tol))))
            reg_rect = self.vector_view.region_rect
            if reg_rect is not None and self._raw_paths:
                # Restore raw contours inside selected region first so repeat region runs always work
                base_paths, _ = regularize_cnc_shapes(
                    self._current_doc.paths,
                    region_px=reg_rect,
                    raw_paths=self._raw_paths,
                )
            elif reg_rect is None and self._raw_paths:
                base_paths = list(self._raw_paths)
            else:
                base_paths = list(self._current_doc.paths)
            segs_before = sum(len(sp.segments) for r in base_paths for sp in r.subpaths)
            grid_paths, info = coarsen_rectangular_grids(
                base_paths,
                coarsen=factor,
                region_px=reg_rect,
            )
            cleaned, reg_info = regularize_cnc_shapes(
                grid_paths,
                region_px=reg_rect,
            )
            self._on_paths_committed(cleaned)
            self._apply_paths(cleaned, refresh_view=True)
            mod_set: set[tuple[int, int]] = set()
            if isinstance(info.get("modified_subpaths"), set):
                mod_set |= info["modified_subpaths"]  # type: ignore[arg-type]
            if isinstance(reg_info.get("modified_subpaths"), set):
                mod_set |= reg_info["modified_subpaths"]  # type: ignore[arg-type]
            self.vector_view.set_highlighted_subpaths(mod_set)
            msg = (
                f"Perfected all shapes ({reg_info['rects_fitted']} aligned rects/triangles/quads, "
                f"{reg_info['circles_fitted']} circles, {reg_info['curves_cleaned']} polygons/curves) "
                f"& rebuilt {info['grids_rebuilt']} grid(s) "
                f"({info['cells_before']} tiny cells → {info['cells_after']} larger {factor}× cells); "
                f"segments {segs_before} → {self._current_doc.stats.segment_count}."
            )
            self.statusBar().showMessage(msg)
            return msg
        elif action == "straighten":
            self.vector_view.straighten_selected()
        elif action == "align_horizontal":
            self.vector_view.align_selected("horizontal")
        elif action == "align_vertical":
            self.vector_view.align_selected("vertical")
        elif action == "smooth":
            self.vector_view.smooth_selected()
        elif action == "to_circle":
            if self.vector_view.region_rect is not None:
                return self._on_clean_regularize(force_shape="circle")
            self.vector_view.convert_selected_to_shape("circle")
        elif action == "to_rectangle":
            if self.vector_view.region_rect is not None:
                return self._on_clean_regularize(force_shape="rectangle")
            self.vector_view.convert_selected_to_shape("rectangle")
        elif action == "to_square":
            self.vector_view.convert_selected_to_shape("square")
        elif action == "to_diamond":
            if self.vector_view.region_rect is not None:
                return self._on_clean_regularize(force_shape="diamond")
            self.vector_view.convert_selected_to_shape("diamond")
        elif action == "to_ellipse":
            self.vector_view.convert_selected_to_shape("ellipse")
        elif action == "to_slot":
            self.vector_view.convert_selected_to_shape("slot")
        elif action == "to_rounded_rectangle":
            self.vector_view.convert_selected_to_shape("rounded_rectangle")
        elif action in ("close_open", "remove_tiny", "remove_duplicates", "simplify"):
            if self.vector_view.region_rect is not None:
                # When a Select Region box is active, always run full region shape + node + pinch healing
                return self._on_clean_regularize()
            if action == "simplify":
                if self.vector_view.selected_index >= 0 and self._current_doc is not None:
                    p_idx = self.vector_view.selected_index
                    sp_idx = max(0, self.vector_view.selected_subpath_index)
                    rec = self._current_doc.paths[p_idx]
                    if 0 <= sp_idx < len(rec.subpaths):
                        from cnc_vector_studio.geometry.path_edit import simplify_bezier_subpath_mm, rebuild_path_record
                        cand_sp, dev_mm, cand_info = simplify_bezier_subpath_mm(
                            rec.subpaths[sp_idx],
                            tolerance_mm=0.05,
                            mm_per_px=self._current_doc.mm_per_px,
                            corner_threshold_deg=40.0,
                        )
                        new_sps = list(rec.subpaths)
                        new_sps[sp_idx] = cand_sp
                        new_rec = rebuild_path_record(rec, tuple(new_sps))
                        new_paths = list(self._current_doc.paths)
                        new_paths[p_idx] = new_rec
                        self._on_paths_committed(new_paths)
                        self._current_doc.is_toolpath_stale = True
                        self._current_doc.release_state = "draft"
                        msg = (
                            f"Simplified contour: nodes {cand_info['nodes_before']} → {cand_info['nodes_after']} "
                            f"({cand_info['measured_deviation_mm']:.4f} mm deviation, sharp corners preserved)."
                        )
                        self.statusBar().showMessage(msg)
                        return msg
                    else:
                        self.vector_view.preview_simplify_selected(tol)
                        self.vector_view.commit_simplify_selected()
                elif self._current_doc is not None:
                    before = self._current_doc.stats.segment_count
                    cleaned = simplify_all_paths(self._current_doc.paths, tolerance_px=tol)
                    self._on_paths_committed(cleaned)
                    self._apply_paths(cleaned, refresh_view=True)
                    after = self._current_doc.stats.segment_count
                    msg = f"Simplified all paths ({tol:.1f} px): segments {before} → {after}."
                    self.statusBar().showMessage(msg)
                    return msg
            elif action == "remove_duplicates":
                self._on_clean_duplicates()
            elif action == "remove_tiny":
                self._on_clean_tiny()
            elif action == "close_open":
                self._on_clean_close()
                return self._on_clean_regularize()
        elif action == "fit_canvas":
            self._on_fit_to_canvas()
        elif action == "toggle_wireframe":
            self.chk_wireframe.toggle()
        return action

    def _on_ask_gemini(self) -> None:
        self._gemini_dock.refresh_context_banner()
        self._gemini_dock.setVisible(not self._gemini_dock.isVisible())
        if self._gemini_dock.isVisible():
            self._gemini_dock.raise_()

    def _on_simplify_slider_moved(self, val: int) -> None:
        tol = val / 10.0
        self.lbl_simp_val.setText(f"{tol:.1f} px")
        if self.vector_view.edit_mode and self.vector_view.selected_index >= 0:
            segs = self.vector_view.preview_simplify_selected(tol)
            self.statusBar().showMessage(f"Live simplify ({tol:.1f} px): {segs} segments")

    def _on_simplify_slider_released(self) -> None:
        if self.vector_view.edit_mode and self.vector_view.selected_index >= 0:
            self.vector_view.commit_simplify_selected()

    def _push_desktop_relief_undo(self) -> None:
        if self._current_doc is None:
            return
        import copy as _copy
        self._undo_stack.append(("__doc_snapshot__", _copy.deepcopy(self._current_doc)))
        self._redo_stack.clear()

    def _make_media_undo_snapshot(self) -> tuple[Any, ...]:
        import copy as _copy
        return (
            "__project_media_snapshot__",
            _copy.deepcopy(self._current_doc),
            _copy.deepcopy(self._image_info),
            getattr(self, "_underlay_path", None),
            float(getattr(self, "_underlay_opacity", 0.0)),
        )

    def _restore_desktop_undo_entry(self, entry) -> None:
        if self._current_doc is None:
            return
        import copy as _copy
        if isinstance(entry, tuple) and len(entry) == 5 and entry[0] == "__project_media_snapshot__":
            self._current_doc = _copy.deepcopy(entry[1])
            self._image_info = _copy.deepcopy(entry[2])
            ul_path, ul_op = entry[3], float(entry[4])
            self._underlay_path = ul_path
            self._underlay_opacity = ul_op
            if self._image_info is not None and self._image_info.normalized_rgba_path.exists():
                self.original_view.set_image_file(self._image_info.normalized_rgba_path)
                self.prepared_view.set_image_file(self._image_info.normalized_rgba_path)
            else:
                self.original_view.set_image_file(None)
                self.prepared_view.set_image_file(None)
            self.vector_view.set_underlay(ul_path, ul_op if ul_path else 0.0)
            self._sync_all_views_from_project_model()
            self._update_workspace_state()
        elif isinstance(entry, tuple) and len(entry) == 2 and entry[0] == "__doc_snapshot__":
            self._current_doc = _copy.deepcopy(entry[1])
            self._sync_all_views_from_project_model()
            self._update_workspace_state()
        elif isinstance(entry, tuple) and len(entry) == 2:
            paths_val, rm_val = entry
            self._current_doc.relief_model = _copy.deepcopy(rm_val)
            self._apply_paths(paths_val, refresh_view=True)
            self._sync_session_from_doc()
        else:
            self._apply_paths(entry, refresh_view=True)
            self._sync_session_from_doc()
        self._refresh_desktop_relief_ui()
        self._refresh_finished_size_displays()
        self._refresh_desktop_stage_context()
        if getattr(self, "_active_viewport", "vector") == "relief" and self._desktop_relief_view_mode:
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        elif hasattr(self, "list_art_regions") and self.list_art_regions.count() > 0:
            self._on_desktop_review_trace_clicked(open_raster=False)
            n_holes = self._session.get_detected_openings().get("total_holes", 0)
            if hasattr(self, "lbl_art_selected_banner"):
                self.lbl_art_selected_banner.setText(
                    f"↩ Undone — Through-Holes restored: {n_holes}. Click a row or 2D region to select."
                )

    def _on_undo(self) -> None:
        # If an uncommitted live transform is pending in 3D Assembly or Relief Regions, Undo reverts it immediately!
        cap = getattr(self, "component_assembly_panel", None)
        if cap is not None and getattr(cap, "_pending_backup", None) is not None:
            cap.cancel_pending_edit()
            return
        rrp = getattr(self, "relief_regions_panel", None)
        if rrp is not None and getattr(rrp, "_pending_transform_backup", None) is not None:
            rrp.cancel_pending_transform()
            return
        if not self._undo_stack or self._current_doc is None:
            return
        entry = self._undo_stack.pop()
        if isinstance(entry, tuple) and len(entry) == 5 and entry[0] == "__project_media_snapshot__":
            self._redo_stack.append(self._make_media_undo_snapshot())
        else:
            import copy as _copy
            self._redo_stack.append(("__doc_snapshot__", _copy.deepcopy(self._current_doc)))
        self._restore_desktop_undo_entry(entry)

    def _on_redo(self) -> None:
        if not self._redo_stack or self._current_doc is None:
            return
        entry = self._redo_stack.pop()
        if isinstance(entry, tuple) and len(entry) == 5 and entry[0] == "__project_media_snapshot__":
            self._undo_stack.append(self._make_media_undo_snapshot())
        else:
            import copy as _copy
            self._undo_stack.append(("__doc_snapshot__", _copy.deepcopy(self._current_doc)))
        self._restore_desktop_undo_entry(entry)

    def _on_revert_raw(self) -> None:
        if not self._raw_paths or self._current_doc is None:
            return
        self._on_paths_committed(list(self._raw_paths))
        self._apply_paths(list(self._raw_paths), refresh_view=True)

    def _on_clean_regularize(self, force_shape: str = "auto") -> str:
        if self._current_doc is None:
            return "No document loaded."
        cleaned, info = regularize_cnc_shapes(
            self._current_doc.paths,
            region_px=self.vector_view.region_rect,
            force_shape=force_shape,
            raw_paths=self._raw_paths,
        )
        self._on_paths_committed(cleaned)
        self._apply_paths(cleaned, refresh_view=True)
        mod_set = info.get("modified_subpaths", set())
        if isinstance(mod_set, set):
            self.vector_view.set_highlighted_subpaths(mod_set)
        scope = "in selected region" if self.vector_view.region_rect else "in-place"
        msg = (
            f"Optimized nodes {scope}: "
            f"{info['circles_fitted']} circles, {info['rects_fitted']} aligned rects/triangles/quads, "
            f"{info['curves_cleaned']} polygons/curves cleaned; "
            f"segments reduced {info['segments_before']} → {info['segments_after']}."
        )
        self.statusBar().showMessage(msg)
        return msg

    def _on_clean_duplicates(self) -> None:
        if self._current_doc is None:
            return
        cleaned = remove_duplicate_paths(self._current_doc.paths)
        self._on_paths_committed(cleaned)
        self._apply_paths(cleaned, refresh_view=True)

    def _on_clean_tiny(self) -> None:
        if self._current_doc is None:
            return
        cleaned = remove_tiny_paths(
            self._current_doc.paths, self._current_doc.mm_per_px, self.spin_min_feat.value()
        )
        self._on_paths_committed(cleaned)
        self._apply_paths(cleaned, refresh_view=True)

    def _on_clean_close(self) -> None:
        if self._current_doc is None:
            return
        cleaned = close_open_contours(self._current_doc.paths, tolerance_px=2.0)
        self._on_paths_committed(cleaned)
        self._apply_paths(cleaned, refresh_view=True)

    def _on_clean_simplify_all(self) -> None:
        if self._current_doc is None:
            return
        cleaned = simplify_all_paths(self._current_doc.paths, tolerance_px=1.0)
        self._on_paths_committed(cleaned)
        self._apply_paths(cleaned, refresh_view=True)

    def _refresh_cnc_report(self) -> None:
        if self._current_doc is None:
            self.lbl_cnc_tiny.setText("—")
            self.lbl_cnc_dups.setText("—")
            self.lbl_cnc_warn.setText("—")
            return
        rep = analyze_cnc_geometry(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            min_feature_mm=self.spin_min_feat.value(),
        )
        self.lbl_cnc_tiny.setText(str(rep.tiny_paths))
        self.lbl_cnc_dups.setText(str(rep.duplicate_paths))
        self.lbl_cnc_warn.setText(" | ".join(rep.warnings))

    def _refresh_layers_list(self) -> None:
        selected_id = self.list_layers.currentItem().data(Qt.ItemDataRole.UserRole) if self.list_layers.currentItem() else None
        self.list_layers.blockSignals(True)
        self.list_layers.clear()
        if self._current_doc is not None:
            for ly in self._current_doc.layers:
                members = [p for p in self._current_doc.paths if p.layer_id == ly.layer_id]
                contours = sum(len(p.subpaths) for p in members)
                flags = f"{'Locked' if ly.locked else 'Editable'} · {'Export' if ly.export_enabled else 'No export'}"
                item = QListWidgetItem(f"{ly.name} · {ly.operation_role}\n{len(members)} paths / {contours} contours · {flags}")
                swatch = QPixmap(14, 14)
                swatch.fill(QColor(ly.color))
                item.setIcon(QIcon(swatch))
                item.setData(Qt.ItemDataRole.UserRole, ly.layer_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setCheckState(
                    Qt.CheckState.Checked if ly.visible else Qt.CheckState.Unchecked
                )
                self.list_layers.addItem(item)
                if ly.layer_id == selected_id:
                    self.list_layers.setCurrentItem(item)
        self.list_layers.blockSignals(False)
        self._update_selected_layer_details()

    def _apply_layer_view_filter(self) -> None:
        if self._current_doc is None:
            return
        mode = self._quick_layer_mode
        known_lids = {ly.layer_id for ly in self._current_doc.layers}
        visible_ids = {
            ly.layer_id for ly in self._current_doc.layers
            if ly.visible and (mode == "both" or (mode == "cut" and ly.operation_role == "cut") or (mode == "engrave" and ly.operation_role.startswith("engrave")))
        }
        # Never hide paths whose layer_id isn't yet registered in doc.layers (e.g. 'layer_cut' on blank-canvas trace)
        for p_rec in (self._current_doc.paths or []):
            if p_rec.layer_id and p_rec.layer_id not in known_lids:
                if mode == "both" or (mode == "cut" and "engrav" not in p_rec.layer_id.lower()):
                    visible_ids.add(p_rec.layer_id)
        self.vector_view.set_visible_layers(visible_ids)
        if hasattr(self, "cam_3d_view"):
            self.cam_3d_view.set_visible_layers(visible_ids)

    def _on_layer_selected(self) -> None:
        self._update_selected_layer_details()
        if self._current_doc is None:
            return
        item = self.list_layers.currentItem()
        lid = item.data(Qt.ItemDataRole.UserRole) if item else None
        highlighted = {(idx, sp_idx) for idx, path in enumerate(self._current_doc.paths) if path.layer_id == lid for sp_idx in range(len(path.subpaths))}
        self.vector_view.set_highlighted_subpaths(highlighted)

    def _update_selected_layer_details(self) -> None:
        item = self.list_layers.currentItem()
        if self._current_doc is None or item is None:
            self.lbl_layer_details.setText("Select a layer to inspect its role and contents.")
            return
        lid = item.data(Qt.ItemDataRole.UserRole)
        layer = next((ly for ly in self._current_doc.layers if ly.layer_id == lid), None)
        if layer is None:
            return
        members = [p for p in self._current_doc.paths if p.layer_id == lid]
        contours = sum(len(p.subpaths) for p in members)
        self.lbl_layer_details.setText(
            f"{layer.name} · {layer.operation_role} · {len(members)} path(s), {contours} contour(s)\n"
            f"Visibility: {'on' if layer.visible else 'off'} · Lock: {'on' if layer.locked else 'off'} · Export: {'included' if layer.export_enabled else 'excluded'}"
            + ("\nThis layer is empty." if not members else "")
        )

    def _on_toggle_layer_lock(self) -> None:
        if self._current_doc is None or self.list_layers.currentItem() is None:
            return
        lid = self.list_layers.currentItem().data(Qt.ItemDataRole.UserRole)
        self._current_doc.layers = [replace(ly, locked=not ly.locked) if ly.layer_id == lid else ly for ly in self._current_doc.layers]
        self._current_doc.is_dirty = True
        self.vector_view.set_locked_layers({ly.layer_id for ly in self._current_doc.layers if ly.locked})
        self._refresh_layers_list()

    def _on_toggle_layer_export(self) -> None:
        if self._current_doc is None or self.list_layers.currentItem() is None:
            return
        lid = self.list_layers.currentItem().data(Qt.ItemDataRole.UserRole)
        self._current_doc.layers = [replace(ly, export_enabled=not ly.export_enabled) if ly.layer_id == lid else ly for ly in self._current_doc.layers]
        self._current_doc.is_dirty = True
        self._refresh_layers_list()

    def _set_all_layers_visible(self, visible: bool) -> None:
        if self._current_doc is None:
            return
        self._current_doc.layers = [
            replace(ly, visible=visible) for ly in self._current_doc.layers
        ]
        self._apply_layer_view_filter()
        self._refresh_layers_list()
        self.statusBar().showMessage(f"All layers {'shown' if visible else 'hidden'}.")

    def _on_quick_layer_filter(self, mode: str) -> None:
        """Filter visible layers quickly from the canvas bar."""
        if self._current_doc is None:
            return
        self.btn_layer_both.setChecked(mode == "both")
        self.btn_layer_cut.setChecked(mode == "cut")
        self.btn_layer_engrave.setChecked(mode == "engrave")

        self._quick_layer_mode = mode
        self._apply_layer_view_filter()
        count = sum(1 for p in self._current_doc.paths if mode == "both" or (mode == "cut" and p.layer_id in {ly.layer_id for ly in self._current_doc.layers if ly.operation_role == "cut"}) or (mode == "engrave" and p.layer_id in {ly.layer_id for ly in self._current_doc.layers if ly.operation_role.startswith("engrave")}))
        self.statusBar().showMessage(f"{mode.title()} view: {count} path(s)" + (" — layer is empty" if not count else ""))

    def _on_layer_item_changed(self, item: QListWidgetItem) -> None:
        if self._current_doc is None:
            return
        lid = item.data(Qt.ItemDataRole.UserRole)
        checked = item.checkState() == Qt.CheckState.Checked
        self._current_doc.layers = [
            replace(ly, visible=checked) if ly.layer_id == lid else ly
            for ly in self._current_doc.layers
        ]
        self._current_doc.is_dirty = True
        self._apply_layer_view_filter()
        self._update_selected_layer_details()

    def _on_add_layer(self) -> None:
        if self._current_doc is None:
            return
        name, ok = QInputDialog.getText(self, "Add Layer", "Layer name:")
        if not (ok and name.strip()):
            return
        role_choices = [
            "Through Cut (cut)",
            "Shallow Engraving (engrave)",
            "Reference / Guide — Do Not Cut (reference)",
        ]
        role_label, ok_role = QInputDialog.getItem(
            self,
            "Layer Machining Role",
            "Select how CAM should treat this layer:",
            role_choices,
            0,
            False,
        )
        if not ok_role:
            return
        role_map = {
            role_choices[0]: ("cut", "#dc2626"),
            role_choices[1]: ("engrave", "#0284c7"),
            role_choices[2]: ("reference", "#64748b"),
        }
        op_role, color = role_map.get(role_label, ("reference", "#64748b"))
        lid = f"layer_custom_{len(self._current_doc.layers) + 1}"
        self._current_doc.layers.append(
            LayerRecord(
                layer_id=lid,
                name=name.strip(),
                export_enabled=(op_role != "reference"),
                operation_role=op_role,
                color=color,
            )
        )
        self._current_doc.is_dirty = True
        self._refresh_layers_list()

    def _on_assign_path_layer(self) -> None:
        if self._current_doc is None:
            return
        if self.vector_view.selected_index < 0 or self.vector_view.selected_index >= len(self._current_doc.paths):
            QMessageBox.information(self, "Select Path", "Select a vector path on the canvas first (enable Edit Nodes and click a contour).")
            return
        cur_item = self.list_layers.currentItem()
        if cur_item is None:
            QMessageBox.information(self, "Select Layer", "Select a target layer in the list first.")
            return
        lid = cur_item.data(Qt.ItemDataRole.UserRole)
        idx = self.vector_view.selected_index
        cur_path = self._current_doc.paths[idx]
        locked_ids = {ly.layer_id for ly in self._current_doc.layers if ly.locked}
        if cur_path.layer_id in locked_ids:
            QMessageBox.warning(self, "Locked Layer", f"Cannot move path from locked layer '{cur_path.layer_id}'. Unlock it first.")
            return
        new_paths = list(self._current_doc.paths)
        new_paths[idx] = replace(cur_path, layer_id=lid)
        self._on_paths_committed(new_paths)
        self._apply_paths(new_paths, refresh_view=True)
        self.statusBar().showMessage(f"Moved '{cur_path.path_id}' to layer '{lid}'. Toolpaths marked stale.")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    suf = Path(url.toLocalFile()).suffix.lower()
                    if suf in SUPPORTED_EXTENSIONS or suf == ".svg":
                        event.acceptProposedAction()
                        return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                suf = p.suffix.lower()
                if suf == ".svg":
                    self._load_svg_path(p)
                elif suf == ".dxf":
                    self._load_dxf_path(p)
                elif suf == ".cncvector":
                    self._load_project_file(p)
                else:
                    self._load_image(p)
                return

    def _on_open_svg_clicked(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self, "Open SVG File for Editing", "", "SVG Files (*.svg)"
        )
        if file_str:
            self._load_svg_path(Path(file_str))

    def _on_open_dxf_clicked(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self, "Open DXF CAD File", "", "DXF Files (*.dxf)"
        )
        if file_str:
            self._load_dxf_path(Path(file_str))

    def _load_dxf_path(self, path: Path) -> None:
        if self._runner.is_running:
            QMessageBox.information(self, "Busy", "Cancel active trace before opening a DXF.")
            return
        try:
            doc, unsupp = load_dxf_file(path, default_width_mm=self.spin_width_mm.value())
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Open DXF", f"Could not parse DXF '{path.name}': {exc}")
            return

        self._image_info = LoadedImageInfo(
            source_path=path,
            width=doc.canvas_width_px,
            height=doc.canvas_height_px,
            normalized_rgba_path=path,
            preview_path=path,
        )
        self._current_doc = doc
        self._raw_paths = list(doc.paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = True

        self._syncing_ui = True
        try:
            self.spin_width_mm.setValue(doc.physical_width_mm)
        finally:
            self._syncing_ui = False

        self.left_tabs.setVisible(False)
        if hasattr(self, "btn_toggle_raster"):
            self.btn_toggle_raster.setChecked(False)
        if hasattr(self, "preview_splitter"):
            self.preview_splitter.setSizes([0, 1000])
        self.original_view.set_image_file(None)
        self.prepared_view.set_image_file(None)
        self.vector_view.set_underlay(None, 0.0)
        self.vector_view.set_visible_layers(None)
        self.vector_view.set_reference_paths(self._raw_paths)
        self.vector_view.set_vector_data(doc.paths, doc.canvas_width_px, doc.canvas_height_px)
        self.lbl_vector_header.setText(f"Vector Preview (Imported DXF: {path.name})")
        self._sync_session_from_doc()
        self._update_stats_labels(doc.stats)
        self._update_dimensions_banner()
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()

        msg = f"Imported DXF {path.name}: {len(doc.paths)} paths, {doc.stats.subpath_contours} contours in millimetres."
        if unsupp:
            msg += f" Note: unsupported entities reported: {dict(unsupp)}"
            QMessageBox.information(
                self,
                "DXF Import Report",
                f"Imported {path.name} ({doc.physical_width_mm:.1f} mm wide).\n\n"
                f"Supported entities converted successfully.\n"
                f"Unsupported entities found: {dict(unsupp)} (reported, not silently dropped).",
            )
        self.statusBar().showMessage(msg)

    def _load_svg_path(self, path: Path) -> None:
        if self._runner.is_running:
            QMessageBox.information(self, "Busy", "Cancel the active trace before opening an SVG.")
            return
        try:
            doc = load_svg_file(path, default_width_mm=self.spin_width_mm.value())
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Open SVG", f"Could not parse SVG '{path.name}': {exc}")
            return

        self._image_info = LoadedImageInfo(
            source_path=path,
            width=doc.canvas_width_px,
            height=doc.canvas_height_px,
            normalized_rgba_path=path,
            preview_path=path,
        )
        self._current_doc = doc
        self._raw_paths = list(doc.paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = True

        self._syncing_ui = True
        try:
            self.spin_width_mm.setValue(doc.physical_width_mm)
        finally:
            self._syncing_ui = False

        self.left_tabs.setVisible(False)
        if hasattr(self, "btn_toggle_raster"):
            self.btn_toggle_raster.setChecked(False)
        if hasattr(self, "preview_splitter"):
            self.preview_splitter.setSizes([0, 1000])
        self.original_view.set_image_file(None)
        self.prepared_view.set_image_file(None)
        self.vector_view.set_underlay(None, 0.0)
        self.vector_view.set_visible_layers(None)
        self.vector_view.set_reference_paths(self._raw_paths)
        self._sync_all_views_from_project_model()
        self.statusBar().showMessage(
            f"Imported {path.name}: {doc.stats.path_elements} paths, {doc.stats.subpath_contours} contours."
        )

    def _on_import_relief_source_clicked(self) -> None:
        """Import a PNG/JPG into the active project as a Relief Source ONLY (zero tracing, zero through-holes, undoable)."""
        if self._current_doc is None:
            QMessageBox.information(
                self,
                "No Active Project",
                "Create or open a project first (File → New Project), then use Import as Relief Source / Raster Only.",
            )
            return
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Import as Relief Source / Raster Only (No Tracing)",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
        )
        if file_str:
            self.import_relief_source_image(Path(file_str))

    def import_relief_source_image(
        self,
        path: Path,
        *,
        target_width_mm: float | None = None,
        target_height_mm: float | None = None,
        keep_proportions: bool | None = None,
    ) -> dict[str, Any]:
        """Place a transparent PNG/JPG onto the active project canvas as a relief source ONLY (0 vectors, 0 holes, undoable)."""
        from PIL import Image as _PilImage

        if self._current_doc is None:
            raise RuntimeError("No active project loaded.")
        doc = self._current_doc
        self._sync_session_from_doc()
        setup = self._session.get_two_sided_setup()

        # 1. Push full pre-import media snapshot so Undo restores exact state & Redo restores image + placement!
        self._undo_stack.append(self._make_media_undo_snapshot())
        self._redo_stack.clear()

        cw_mm = float(doc.physical_width_mm)
        ch_mm = float(doc.physical_height_mm)
        cw_px = max(200, int(doc.canvas_width_px))
        ch_px = max(200, int(doc.canvas_height_px))

        # Resolve planned target size (never stretch when keep_proportions is True!)
        kp = bool(setup.planned_target_keep_proportions if keep_proportions is None else keep_proportions)
        tw = float(
            target_width_mm
            if target_width_mm is not None
            else (setup.planned_target_width_mm if setup.planned_target_enabled else cw_mm * 0.86)
        )
        th = float(
            target_height_mm
            if target_height_mm is not None
            else (setup.planned_target_height_mm if setup.planned_target_enabled else ch_mm * 0.86)
        )
        tw = min(tw, cw_mm)
        th = min(th, ch_mm)

        src_im = _PilImage.open(path).convert("RGBA")
        sw, sh = src_im.size
        # Tight crop to non-transparent bounding box if image has alpha transparency
        alpha_band = src_im.getchannel("A")
        alpha_bbox = alpha_band.getbbox()
        has_alpha = alpha_bbox is not None and alpha_band.getextrema()[0] < 250
        if has_alpha and alpha_bbox is not None:
            src_im = src_im.crop(alpha_bbox)
            sw, sh = src_im.size

        if kp:
            scale = min(tw / max(1.0, float(sw)), th / max(1.0, float(sh)))
            placed_w_mm = round(float(sw) * scale, 2)
            placed_h_mm = round(float(sh) * scale, 2)
        else:
            placed_w_mm = round(tw, 2)
            placed_h_mm = round(th, 2)

        # Preserve 100% of the source image's native pixel resolution (NEVER downsample eyes/hands detail!)
        px_per_mm = max(float(sw) / max(1e-4, placed_w_mm), float(sh) / max(1e-4, placed_h_mm), 4.0)
        out_cw = max(200, min(4096, int(round(cw_mm * px_per_mm))))
        out_ch = max(200, min(4096, int(round(ch_mm * px_per_mm))))
        pw_px = max(8, int(round((placed_w_mm / max(1e-4, cw_mm)) * out_cw)))
        ph_px = max(8, int(round((placed_h_mm / max(1e-4, ch_mm)) * out_ch)))
        ox_px = max(0, (out_cw - pw_px) // 2)
        oy_px = max(0, (out_ch - ph_px) // 2)

        resized = src_im if (pw_px == sw and ph_px == sh) else src_im.resize((pw_px, ph_px), _PilImage.Resampling.LANCZOS)
        canvas_rgba = _PilImage.new("RGBA", (out_cw, out_ch), (0, 0, 0, 0))
        canvas_rgba.paste(resized, (ox_px, oy_px), resized)

        out_dir = self._work_dir / "relief_sources"
        out_dir.mkdir(parents=True, exist_ok=True)
        canvas_png = out_dir / f"{path.stem}_relief_source_canvas.png"
        canvas_rgba.save(canvas_png, "PNG")

        # Keep ZERO traced vectors & ZERO through-holes!
        doc.paths = []
        doc.stats = compute_stats([])
        if not isinstance(doc.relief_model, dict):
            doc.relief_model = {}
        placement = {
            "mode": "relief_source_only",
            "source_filename": path.name,
            "canvas_png_path": str(canvas_png),
            "placed_width_mm": placed_w_mm,
            "placed_height_mm": placed_h_mm,
            "offset_x_mm": round((cw_mm - placed_w_mm) * 0.5, 2),
            "offset_y_mm": round((ch_mm - placed_h_mm) * 0.5, 2),
            "keep_proportions": kp,
            "has_alpha": bool(has_alpha),
            "traced_vectors": 0,
            "through_holes": 0,
        }
        doc.relief_model["relief_source_only"] = placement
        doc.is_dirty = True

        self._image_info = LoadedImageInfo(
            source_path=path,
            width=out_cw,
            height=out_ch,
            normalized_rgba_path=canvas_png,
            preview_path=canvas_png,
        )
        self._underlay_path = canvas_png
        self._underlay_opacity = 1.0
        self._raw_paths = []
        self._sync_session_from_doc()
        self.original_view.set_image_file(canvas_png)
        self.prepared_view.set_image_file(canvas_png)
        self._sync_all_views_from_project_model()
        self.vector_view.set_underlay(canvas_png, 1.0)
        self.vector_view.fit_content()
        self._set_active_viewport("vector")
        self._update_workspace_state()
        if hasattr(self, "_update_window_title"):
            self._update_window_title()
        self.statusBar().showMessage(
            f"Imported '{path.name}' as Relief Source Only ({placed_w_mm:.1f} × {placed_h_mm:.1f} mm centered, 0 through-holes — ready for Pro Depth Map Studio).",
            8000,
        )
        return placement

    def _on_open_clicked(self) -> None:
        if self._current_doc is not None:
            msg = (
                "Opening a standalone Raster Image will replace your current project with a separate "
                "Raster Reference document and clear Undo history.\n\n"
                "To add an image to your current project without tracing, cancel and use "
                "File → Import as Relief Source / Raster Only.\n\n"
                "Continue replacing the current project?"
            )
            reply = QMessageBox.question(
                self,
                "Replace Current Project with Raster Reference?",
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open Raster Image as New Reference (Replaces Project)",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.gif)",
        )
        if file_str:
            self._load_image(Path(file_str))

    def _load_image(self, path: Path) -> None:
        if self._runner.is_running:
            QMessageBox.information(self, "Busy", "Cancel the active trace before opening a new image.")
            return
        try:
            info = load_and_normalize_image(path, self._work_dir)
        except ImageLoadError as exc:
            QMessageBox.warning(self, "Cannot Open Image", str(exc))
            return

        # Preserve active empty project's canvas & stock envelope if user created a New Project before opening an image
        if self._current_doc is not None and not self._current_doc.paths:
            self._pending_project_envelope = (
                self._current_doc.physical_width_mm,
                self._current_doc.physical_height_mm,
                getattr(self._current_doc, "stock_width_mm", 600.0),
                getattr(self._current_doc, "stock_height_mm", 950.0),
                getattr(self._current_doc, "stock_thickness_mm", 24.0),
                getattr(self._current_doc, "project_name", ""),
            )
        else:
            self._pending_project_envelope = None

        self._image_info = info
        if getattr(self, "_session", None) is not None:
            self._session.image_info = info
        self._current_doc = None
        self._raw_paths = []
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = False

        self.left_tabs.setVisible(True)
        if hasattr(self, "btn_toggle_raster"):
            self.btn_toggle_raster.setChecked(True)
        if hasattr(self, "preview_splitter"):
            self.preview_splitter.setSizes([380, 800])
        self.original_view.set_image_file(info.preview_path)
        self.prepared_view.set_image_file(None)
        self.vector_view.set_underlay(
            info.preview_path,
            self.slider_compare.value() / 100.0,
            source_art_box_norm=self._get_or_compute_source_art_box_norm(),
        )
        self.vector_view.clear_vector()
        self.lbl_vector_header.setText("Vector Preview (Click Trace)")
        self._update_stats_labels(None)
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()
        self._update_workspace_state()

        if info.warning_message:
            QMessageBox.warning(self, "Image Notice", info.warning_message)
        self.statusBar().showMessage(f"Loaded {path.name} ({info.width}×{info.height} px) as raster reference. Click 'Trace' to vectorize.")

    def _update_stats_labels(self, stats) -> None:
        if stats is None:
            for lbl in (self.lbl_paths, self.lbl_contours, self.lbl_closure, self.lbl_segments, self.lbl_nodes, self.lbl_elapsed):
                lbl.setText("—")
            return
        self.lbl_paths.setText(str(stats.path_elements))
        self.lbl_contours.setText(str(stats.subpath_contours))
        self.lbl_closure.setText(
            f"{stats.explicit_closed} / {stats.coincident_closed} / {stats.open_contours}"
        )
        self.lbl_segments.setText(str(stats.segment_count))
        self.lbl_nodes.setText(str(stats.node_count))

    def open_cut_silhouette_trace_preview(self) -> bool:
        """Open Live 2-Slider Cut-Silhouette Preview Dialog (Outer + Openings Only) before applying any vectors."""
        from PySide6.QtWidgets import QDialog
        from cnc_vector_studio.ui.cut_silhouette_dialog import CutSilhouetteTraceDialog

        img_path = None
        if self._image_info is not None:
            cand = getattr(self._image_info, "normalized_rgba_path", None) or getattr(self._image_info, "source_path", None)
            if cand and Path(str(cand)).exists():
                img_path = Path(str(cand))
        if img_path is None and self._session is not None and getattr(self._session, "image_info", None) is not None:
            cand = getattr(self._session.image_info, "normalized_rgba_path", None) or getattr(self._session.image_info, "source_path", None)
            if cand and Path(str(cand)).exists():
                img_path = Path(str(cand))
        if img_path is None:
            file_str, _ = QFileDialog.getOpenFileName(
                self,
                "Select Photo / Raster Reference to Trace Cut Silhouette",
                "",
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
            )
            if not file_str:
                return False
            img_path = Path(file_str)
            if self._current_doc is None:
                self._load_image(img_path)

        doc = self._current_doc
        if doc is None:
            return False
        lid = "layer_cut"
        if getattr(self, "_workspace_redesign", None) is not None and hasattr(self._workspace_redesign, "layers_levels_panel"):
            llp = self._workspace_redesign.layers_levels_panel
            if callable(getattr(llp, "_active_layer_id", None)):
                lid = str(llp._active_layer_id() or "layer_cut")

        dlg = CutSilhouetteTraceDialog(
            img_path,
            canvas_w_px=int(getattr(doc, "canvas_width_px", 1000) or 1000),
            canvas_h_px=int(getattr(doc, "canvas_height_px", 1000) or 1000),
            mm_per_px=float(getattr(doc, "mm_per_px", 1.0) or 1.0),
            layer_id=lid,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result_paths:
            self.statusBar().showMessage("Cut-Silhouette preview cancelled — no changes made.")
            return False

        self._undo_stack.append(list(doc.paths))
        if hasattr(self, "_redo_stack"):
            self._redo_stack.clear()
        if isinstance(getattr(doc, "relief_model", None), dict):
            doc.relief_model.pop("relief_source_only", None)
        self._apply_paths(list(dlg.result_paths), refresh_view=True)
        # Keep raster reference visible & registered behind the new vectors for visual comparison!
        if hasattr(self, "vector_view") and img_path.exists():
            sb_norm = None
            b_px = dlg.last_result.get("bbox_px") if isinstance(getattr(dlg, "last_result", None), dict) else None
            if b_px and len(b_px) == 4 and (b_px[2] > b_px[0]) and (b_px[3] > b_px[1]):
                ow = max(1.0, float(getattr(dlg, "_orig_w", 1) or 1))
                oh = max(1.0, float(getattr(dlg, "_orig_h", 1) or 1))
                sb_norm = (b_px[0] / ow, b_px[1] / oh, b_px[2] / ow, b_px[3] / oh)
                doc.source_art_box_norm = sb_norm
            self.vector_view.set_underlay(img_path, 0.45, source_art_box_norm=sb_norm)
            # Auto-select the outer silhouette so W × H mm shows immediately in Vector & Node!
            self.vector_view._selected_path_ids = [dlg.result_paths[0].path_id]
            self.vector_view._selected_idx = 0
            self.vector_view._rebuild_scene()
        if getattr(self, "_workspace_redesign", None) is not None:
            self._workspace_redesign._on_layers_changed()
            self._workspace_redesign.focus_vector_inspector()
        n_h = max(0, len(dlg.result_paths) - len(dlg.last_result.get("outer_contours", [])))
        w_mm = float(dlg.last_result.get("width_mm", 0.0))
        h_mm = float(dlg.last_result.get("height_mm", 0.0))
        self.statusBar().showMessage(
            f"Applied Clean Cut Vectors: 1 Outer Silhouette + {n_h} Opening(s) · Measured: {w_mm:.1f} × {h_mm:.1f} mm."
        )
        return True

    def _on_trace_clicked(self) -> None:
        if self._image_info is None or self._image_info.source_path.suffix.lower() in (".svg", ".dxf", ".cncvector"):
            file_str, _ = QFileDialog.getOpenFileName(
                self,
                "Select Image to Trace Into Project",
                "",
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
            )
            if not file_str:
                return
            img_p = Path(file_str)
            if self._current_doc is not None:
                self._sync_session_from_doc()
                self._undo_stack.append(list(self._current_doc.paths))
                res = self._session.import_into_project(img_p, mode="fit", margin_mm=10.0)
                self._current_doc = self._session.doc
                self._image_info = self._session.image_info
                self.vector_view.set_underlay(None, 0.0)
                self._sync_all_views_from_project_model()
                self.vector_view.fit_content()
                ib = res.get("imported_bounds_mm", {})
                self.statusBar().showMessage(
                    f"Traced & fitted '{img_p.name}' ({ib.get('width_mm', 0.0):.1f} × {ib.get('height_mm', 0.0):.1f} mm) "
                    f"inside {self._current_doc.physical_width_mm:.1f} × {self._current_doc.physical_height_mm:.1f} mm canvas."
                )
                return
            self._load_image(img_p)
            if self._image_info is None:
                return
        self._runner.start(
            self._image_info.normalized_rgba_path,
            self._work_dir,
            self._current_prep_settings(),
            self._current_trace_settings(),
        )
        self._poll_timer.start()
        self.statusBar().showMessage("Tracing in background worker...")
        self._update_controls_state()

    def _on_cancel_clicked(self) -> None:
        self._runner.cancel()
        self._poll_timer.stop()
        self.statusBar().showMessage("Trace cancelled. Previous valid result retained.")
        self._update_controls_state()

    def _on_create_relief_from_image_clicked(self) -> None:
        """Synthesize sculpted 3D relief directly from active photo or illustration without through-holes."""
        if self._current_doc is None:
            file_str, _ = QFileDialog.getOpenFileName(
                self,
                "Select Photo or Illustration to Create 3D Relief",
                "",
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
            )
            if not file_str:
                return
            self._session.import_file(Path(file_str))
            self._current_doc = self._session.doc
            self._image_info = self._session.image_info
            self._sync_all_views_from_project_model()

        self._sync_session_from_doc()
        has_raster = bool(self._session.image_info and self._session.image_info.source_path and Path(self._session.image_info.source_path).exists())
        if not has_raster:
            file_str, _ = QFileDialog.getOpenFileName(
                self,
                "Select Photo or Illustration to Create 3D Relief",
                "",
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
            )
            if not file_str:
                return
            self._session.import_file(Path(file_str))
            self._current_doc = self._session.doc
            self._image_info = self._session.image_info
            self._sync_all_views_from_project_model()

        self.statusBar().showMessage("Synthesizing 16-bit sculpted depth map from photo...")
        try:
            self._push_desktop_relief_undo()
            active_face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
            res = self._session.create_3d_relief_from_image(
                face=active_face,
                role="raise",
                relief_height_mm=3.0,
                restore_solid_wood=True,
            )
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self.combo_sidebar_section.setCurrentText("Relief Model")
            self.relief_clay_view.fit_content()
            self._set_desktop_relief_clay_view("finished_solid")
            ops = self._session.get_detected_openings()
            msg = (
                f"✓ 3D Relief created on {active_face.upper()} face "
                f"({ops.get('total_holes', 0)} open through-holes, {ops.get('total_features', 0)} solid interior features)."
            )
            self.statusBar().showMessage(msg, 8000)
        except Exception as e:
            QMessageBox.warning(self, "Relief Creation Error", str(e))

    def _on_poll_worker(self) -> None:
        res = self._runner.poll()
        if res is None:
            return
        self._poll_timer.stop()
        job_id, status, payload = res
        if job_id != self._runner.active_job_id:
            return

        if status == "error":
            self.statusBar().showMessage("Trace failed.")
            QMessageBox.warning(self, "Trace Error", str(payload))
            self._update_controls_state()
            return

        assert self._image_info is not None
        stats = payload["stats"]
        paths = payload["paths"]
        layers = payload.get(
            "layers",
            [LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True)],
        )
        has_engraving = payload.get("has_engraving", False)
        # Apply the exact same shadow-tolerant background-opening classification used by Browser Studio
        # so File->Open / Trace Image never turns interior photo shadows into 250+ false through-holes.
        if not has_engraving and self._image_info.normalized_rgba_path.exists():
            try:
                import numpy as _np
                from PIL import Image as _PILImage
                from cnc_vector_studio.automation.project_session import ProjectSession as _PS
                with _PILImage.open(self._image_info.normalized_rgba_path) as _im:
                    _arr = _np.array(_im.convert("RGB"))
                paths = _PS._separate_background_openings(paths, _arr, self._image_info.width, self._image_info.height)
                stats = compute_stats(paths)
                ly_ids = {ly.layer_id for ly in layers}
                if "layer_cut" not in ly_ids:
                    layers.append(LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True, operation_role="cut", color="#1f2937"))
                if "layer_engrave" not in ly_ids:
                    layers.append(LayerRecord(layer_id="layer_engrave", name="Shallow Engraving / Carved Feature", visible=True, export_enabled=True, operation_role="engrave_area", color="#2563eb"))
            except Exception:
                pass

        cw = 550.0
        if hasattr(self, "spin_canvas_w") and self.spin_canvas_w.value() > 10.0:
            cw = self.spin_canvas_w.value()
        elif hasattr(self, "spin_width_mm") and self.spin_width_mm.value() > 10.0:
            cw = self.spin_width_mm.value()

        aspect = self._image_info.height / max(1, self._image_info.width)
        ch = cw * aspect

        sw = self.spin_stock_w.value() if hasattr(self, "spin_stock_w") and self.spin_stock_w.value() > 10.0 else 600.0
        sh = self.spin_stock_h.value() if hasattr(self, "spin_stock_h") and self.spin_stock_h.value() > 10.0 else 950.0
        thick = self.spin_stock_thick.value() if hasattr(self, "spin_stock_thick") and self.spin_stock_thick.value() > 0.0 else 24.0

        pending_env = getattr(self, "_pending_project_envelope", None)
        self._pending_project_envelope = None

        doc = VectorDocument(
            canvas_width_px=self._image_info.width,
            canvas_height_px=self._image_info.height,
            physical_width_mm=cw,
            raw_svg=payload["raw_svg"],
            paths=paths,
            layers=layers,
            stats=stats,
            engine_name="vtracer",
            engine_version=payload["engine_version"],
            prep_settings=self._current_prep_settings(),
            trace_settings=self._current_trace_settings(),
            project_name=(pending_env[5] if pending_env and pending_env[5] else f"{self._image_info.source_path.stem} Project"),
            stock_width_mm=pending_env[2] if pending_env else sw,
            stock_height_mm=pending_env[3] if pending_env else sh,
            stock_thickness_mm=pending_env[4] if pending_env else thick,
            is_toolpath_stale=False,
            has_generated_toolpaths=False,
        )
        # Capture exact raw source-PNG artwork bounding box BEFORE any canvas fit/resize!
        if doc.paths and self._image_info and self._image_info.width > 0 and self._image_info.height > 0:
            raw_mp = max(1e-6, float(doc.mm_per_px))
            raw_ab = compute_artwork_bounds(doc.paths, raw_mp, doc.canvas_width_px, doc.canvas_height_px)
            iw_f = float(self._image_info.width)
            ih_f = float(self._image_info.height)
            doc.source_art_box_norm = (
                max(0.0, min(1.0, (float(raw_ab["min_x_mm"]) / raw_mp) / iw_f)),
                max(0.0, min(1.0, (float(raw_ab["min_y_mm"]) / raw_mp) / ih_f)),
                max(0.0, min(1.0, (float(raw_ab["max_x_mm"]) / raw_mp) / iw_f)),
                max(0.0, min(1.0, (float(raw_ab["max_y_mm"]) / raw_mp) / ih_f)),
            )
        if pending_env is not None and paths:
            env_cw, env_ch = pending_env[0], pending_env[1]
            fit_margin = min(25.0, max(5.0, 0.06 * min(env_cw, env_ch)))
            doc, _ = scale_and_recenter_document(
                doc,
                target_art_width_mm=max(10.0, env_cw - 2.0 * fit_margin),
                target_art_height_mm=max(10.0, env_ch - 2.0 * fit_margin),
                lock_aspect=True,
                margin_mm=fit_margin,
                target_canvas_w_mm=env_cw,
                target_canvas_h_mm=env_ch,
            )
            self.vector_view.set_underlay(None, 0.0)
        # Automatic deterministic edge & node cleanup strictly on fresh raster trace (never overwrites saved projects)
        if doc.paths:
            try:
                import copy as _copy
                from cnc_vector_studio.geometry.auto_cleanup import run_auto_edge_and_node_cleanup
                self._cleanup_before_doc = _copy.deepcopy(doc)
                doc, c_rep = run_auto_edge_and_node_cleanup(doc, tolerance_mm=0.25)
                doc.stats = compute_stats(doc.paths)
                self._cleanup_after_doc = _copy.deepcopy(doc)
                self._cleanup_report = c_rep
                if hasattr(self, "lbl_rel_cleanup_summary"):
                    self.lbl_rel_cleanup_summary.setText(str(c_rep.get("summary", "")))
            except Exception:
                pass
        self._current_doc = doc
        self._raw_paths = list(doc.paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = False

        self.prepared_view.set_image_file(Path(payload["prepared_path"]))
        self.vector_view.set_visible_layers(None)
        self.vector_view.set_reference_paths(self._raw_paths)
        self.lbl_elapsed.setText(f"{payload['elapsed_sec']:.2f} s")

        self._sync_all_views_from_project_model()
        self.vector_view.fit_content()

        # If New Project specified an optional Target Finished Part, show actual traced size beside target immediately!
        pending_tp = getattr(self, "_pending_target_part", None)
        if pending_tp is not None and doc.paths and hasattr(self, "art_size_card"):
            tp_w, tp_h, tp_keep = pending_tp
            self._pending_target_part = None
            self.art_size_card.setVisible(True)
            if hasattr(self, "chk_art_keep_aspect"):
                self.chk_art_keep_aspect.blockSignals(True)
                self.chk_art_keep_aspect.setChecked(bool(tp_keep))
                self.chk_art_keep_aspect.blockSignals(False)
            if hasattr(self, "spin_art_target_w") and hasattr(self, "spin_art_target_h"):
                self.spin_art_target_w.blockSignals(True)
                self.spin_art_target_h.blockSignals(True)
                self.spin_art_target_w.setValue(float(tp_w))
                self.spin_art_target_h.setValue(float(tp_h))
                self.spin_art_target_w.blockSignals(False)
                self.spin_art_target_h.blockSignals(False)
            if hasattr(self, "spin_ho_target_h"):
                self.spin_ho_target_h.blockSignals(True)
                self.spin_ho_target_h.setValue(float(tp_h))
                self.spin_ho_target_h.blockSignals(False)
            self._refresh_finished_size_displays()
            self._update_art_size_preview_label()

        if has_engraving:
            self.statusBar().showMessage(
                f"Trace complete in {payload['elapsed_sec']:.2f} s: {len(layers)} layers, {stats.path_elements} paths, {stats.subpath_contours} contours (Through cuts + Shallow engraving preserved)."
            )
        else:
            self.statusBar().showMessage(
                f"Trace complete in {payload['elapsed_sec']:.2f} s: 1 layer, {stats.path_elements} paths, {stats.subpath_contours} contours. Warning: Shallow engraving layer not found in image.",
                10000,
            )

    def _save_project_to_path(self, dest_path: Path, *, auto: bool = False) -> bool:
        """Atomically save the active project to `dest_path` without prompting."""
        if self._current_doc is None:
            return False
        from cnc_vector_studio.ui.dialog_dirs import remember_dialog_dir

        self._persist_3d_appearance_to_doc()
        try:
            dest_p = Path(dest_path)
            self._current_doc.project_name = dest_p.stem
            src_img = self._image_info.normalized_rgba_path if self._image_info is not None else None
            save_project_archive(dest_p, src_img, self._current_doc)
            self._current_project_path = dest_p
            self._current_doc.is_dirty = False
            self._exported_current = True
            self._remember_last_project(dest_p)
            remember_dialog_dir("project", dest_p)
            if hasattr(self, "_update_window_title"):
                self._update_window_title()
            if auto:
                from datetime import datetime
                ts = datetime.now().strftime("%H:%M:%S")
                self.statusBar().showMessage(f"Auto-saved '{dest_p.name}' at {ts}", 6000)
            else:
                self.statusBar().showMessage(f"Saved: {dest_p.name}", 6000)
            return True
        except ProjectArchiveError as exc:
            if not auto:
                QMessageBox.critical(self, "Save Project Failed", str(exc))
            else:
                self.statusBar().showMessage(f"Auto-save failed: {exc}", 6000)
            return False

    def _on_save_project(self) -> None:
        """Direct File -> Save (Cmd+S): overwrites the current project file, or prompts Save As if unsaved."""
        if self._current_doc is None:
            return
        cur_path = getattr(self, "_current_project_path", None)
        if cur_path is not None:
            self._save_project_to_path(Path(cur_path), auto=False)
        else:
            self._on_save_project_as()

    def _on_save_project_as(self) -> None:
        """File -> Save Project As... (Cmd+Shift+S): prompts for a new .cncvector filename."""
        if self._current_doc is None:
            return
        from cnc_vector_studio.ui.dialog_dirs import get_last_dialog_dir, remember_dialog_dir

        default_stem = (
            self._current_project_path.stem
            if getattr(self, "_current_project_path", None) is not None
            else (
                self._image_info.source_path.stem
                if self._image_info is not None
                else (self._current_doc.project_name or "Cross_Project")
            )
        )
        start_dir = get_last_dialog_dir("project", fallback=getattr(self, "_current_project_path", None))
        default_full = str(Path(start_dir) / f"{default_stem}.cncvector")
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Save Project As", default_full, "CNC Vector Project (*.cncvector)"
        )
        if not dest_str:
            return
        remember_dialog_dir("project", dest_str)
        self._save_project_to_path(Path(dest_str), auto=False)

    def _init_autosave(self) -> None:
        from PySide6.QtCore import QSettings, QTimer

        s = QSettings("CNCVectorStudio", "CNCVectorStudio")
        self._autosave_enabled: bool = str(s.value("autosave/enabled", "true")).lower() in ("true", "1", "yes")
        try:
            self._autosave_interval_min: int = max(1, min(60, int(s.value("autosave/interval_min", 5))))
        except Exception:
            self._autosave_interval_min = 5
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self._on_autosave_tick)
        self._apply_autosave_timer()

    def _apply_autosave_timer(self) -> None:
        if hasattr(self, "_autosave_timer"):
            if self._autosave_enabled:
                self._autosave_timer.start(int(self._autosave_interval_min) * 60 * 1000)
            else:
                self._autosave_timer.stop()
        if hasattr(self, "_act_autosave_settings"):
            lbl = (
                f"Auto-Save Settings (Every {self._autosave_interval_min} min)..."
                if self._autosave_enabled
                else "Auto-Save Settings (Off)..."
            )
            self._act_autosave_settings.setText(lbl)

    def _on_autosave_tick(self) -> None:
        if not getattr(self, "_autosave_enabled", False):
            return
        if self._current_doc is None:
            return
        cur_path = getattr(self, "_current_project_path", None)
        if cur_path is None:
            return
        if not getattr(self._current_doc, "is_dirty", False):
            return
        self._save_project_to_path(Path(cur_path), auto=True)

    def _on_autosave_settings_clicked(self) -> None:
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QSpinBox, QVBoxLayout

        dlg = QDialog(self)
        dlg.setWindowTitle("Auto-Save Settings")
        dlg.setMinimumWidth(360)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        chk = QCheckBox("Enable automatic save")
        chk.setChecked(bool(getattr(self, "_autosave_enabled", True)))
        lay.addWidget(chk)

        form = QFormLayout()
        spin = QSpinBox()
        spin.setRange(1, 60)
        spin.setValue(int(getattr(self, "_autosave_interval_min", 5)))
        spin.setSuffix(" min")
        spin.setEnabled(chk.isChecked())
        chk.toggled.connect(spin.setEnabled)
        form.addRow("Save every:", spin)
        lay.addLayout(form)

        note = QLabel(
            "Automatically saves changes to your open project file when you have unsaved edits. "
            "New projects must be saved once with File → Save before Auto-Save runs."
        )
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #475569;")
        lay.addWidget(note)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._autosave_enabled = bool(chk.isChecked())
            self._autosave_interval_min = int(spin.value())
            s = QSettings("CNCVectorStudio", "CNCVectorStudio")
            s.setValue("autosave/enabled", self._autosave_enabled)
            s.setValue("autosave/interval_min", self._autosave_interval_min)
            self._apply_autosave_timer()
            if self._autosave_enabled:
                self.statusBar().showMessage(f"Auto-Save enabled: every {self._autosave_interval_min} minute(s).", 5000)
            else:
                self.statusBar().showMessage("Auto-Save turned off.", 5000)

    def _on_open_project(self) -> None:
        from cnc_vector_studio.ui.dialog_dirs import get_last_dialog_dir, remember_dialog_dir

        start_dir = get_last_dialog_dir("project", fallback=getattr(self, "_current_project_path", None))
        file_str, _ = QFileDialog.getOpenFileName(
            self, "Open CNC Vector Project", start_dir, "CNC Vector Project (*.cncvector)"
        )
        if file_str:
            remember_dialog_dir("project", file_str)
            self._load_project_file(Path(file_str))

    def _load_project_file(self, path: Path) -> None:
        from cnc_vector_studio.ui.dialog_dirs import remember_dialog_dir

        try:
            doc, src_png = load_project_archive(path, self._work_dir)
            remember_dialog_dir("project", path)
        except ProjectArchiveError as exc:
            QMessageBox.warning(self, "Cannot Open Project", str(exc))
            return

        img_w, img_h = doc.canvas_width_px, doc.canvas_height_px
        if src_png is not None and Path(src_png).exists():
            try:
                from PIL import Image as _PilImage
                with _PilImage.open(src_png) as _im_sz:
                    img_w, img_h = _im_sz.size
            except Exception:
                pass
        self._image_info = LoadedImageInfo(
            source_path=src_png,
            width=img_w,
            height=img_h,
            normalized_rgba_path=src_png,
            preview_path=src_png,
        )
        self._current_doc = doc
        self._current_project_path = Path(path)
        self._raw_paths = list(doc.paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = True

        self._syncing_ui = True
        try:
            self.spin_width_mm.setValue(doc.physical_width_mm)
        finally:
            self._syncing_ui = False

        self.original_view.set_image_file(src_png)
        self._refresh_desktop_raster_views()
        self.lbl_vector_header.setText("Vector Preview (Project Loaded)")
        self._set_active_viewport("vector")
        self._remember_last_project(path)
        self._sync_all_views_from_project_model()
        # Restore registered source photo underlay on the 2D working canvas automatically on Save/Reopen!
        if src_png and Path(src_png).exists():
            is_raster_only = isinstance(doc.relief_model, dict) and bool(doc.relief_model.get("relief_source_only"))
            def_op = 1.0 if is_raster_only else 0.45
            self._underlay_path = Path(src_png)
            self._underlay_opacity = def_op
            sb = None if is_raster_only else self._get_or_compute_source_art_box_norm()
            self.vector_view.set_underlay(Path(src_png), def_op, source_art_box_norm=sb)
            if hasattr(self, "slider_compare"):
                self.slider_compare.blockSignals(True)
                self.slider_compare.setValue(int(round(def_op * 100)))
                self.slider_compare.blockSignals(False)
            if hasattr(self, "slider_art_overlay_op"):
                self.slider_art_overlay_op.blockSignals(True)
                self.slider_art_overlay_op.setValue(int(round(def_op * 100)))
                self.slider_art_overlay_op.blockSignals(False)
            self.vector_view.fit_content()
        self._refresh_finished_size_displays()
        self._refresh_cm_list()
        self._refresh_desktop_stage_context()
        self.statusBar().showMessage(f"Opened project: {path.name}")

    def _ensure_review_trace_clean_2d_mode(self) -> None:
        """Guarantee Edit Nodes is OFF so Review Trace never shows dense node squares or lags."""
        if hasattr(self, "btn_edit_nodes") and self.btn_edit_nodes.isChecked():
            self.btn_edit_nodes.setChecked(False)
        if hasattr(self, "vector_view") and self.vector_view.edit_mode:
            self.vector_view.set_edit_mode(False)

    def _on_desktop_review_trace_clicked(
        self,
        open_raster: bool = True,
        preserve_selection_center: tuple[float, float] | None = None,
        preserve_opening_id: str | None = None,
    ) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._ensure_review_trace_clean_2d_mode()
        self._sync_session_from_doc()
        self._on_desktop_select_stage("artwork")
        self._refresh_desktop_raster_views()
        if open_raster and hasattr(self, "btn_toggle_raster"):
            if not self.btn_toggle_raster.isChecked():
                self.btn_toggle_raster.setChecked(True)
            else:
                self._on_raster_toggle_clicked(True)
        # Default Review Trace to crisp thin outline over registered color photo so wood edge is never obscured
        if open_raster and hasattr(self, "slider_art_overlay_op") and hasattr(self, "slider_art_fill_op"):
            self._on_art_overlay_opacity_changed(self.slider_art_overlay_op.value())
            self._on_art_fill_opacity_changed(self.slider_art_fill_op.value())

        # Populate Detected Regions list (Through-Holes first, then Reliable Solid Regions, then Unbounded)
        matched_row = -1
        if hasattr(self, "list_art_regions"):
            self.list_art_regions.clear()
            ops = self._session.get_detected_openings().get("openings", [])
            holes = [o for o in ops if o.get("is_hole")]
            solids = [o for o in ops if not o.get("is_hole")]
            reliable_solids = [o for o in solids if o.get("has_reliable_boundary")]
            unbounded_solids = [o for o in solids if not o.get("has_reliable_boundary")]
            ordered_ops = holes + reliable_solids[:40] + unbounded_solids[:10]
            # If we are preserving a just-edited solid region that fell outside the top 40, ensure it stays visible
            if preserve_opening_id and not any(o.get("opening_id") == preserve_opening_id for o in ordered_ops):
                extra = next((o for o in ops if o.get("opening_id") == preserve_opening_id), None)
                if extra is not None:
                    ordered_ops.insert(len(holes), extra)

            n_eng = sum(1 for p in self._current_doc.paths if "engrave" in str(p.layer_id).lower())
            self.lbl_art_regions_hdr.setText(
                f"Detected Regions ({len(holes)} Through-Holes · {len(reliable_solids)} Bounded Solid · {n_eng} Engraving):"
            )
            best_dist = 2.5
            for idx, o in enumerate(ordered_ops, start=1):
                if o.get("is_hole"):
                    tag = "Through-Hole"
                elif o.get("has_reliable_boundary"):
                    tag = "Solid Region"
                else:
                    tag = "Solid (Unbounded — Use Lasso)"
                item_dict = dict(o)
                item_dict["_display_idx"] = idx
                it = QListWidgetItem(
                    f"[{tag}] #{idx} ({o['width_mm']:.1f}×{o['height_mm']:.1f} mm @ {o['center_x_mm']:.0f},{o['center_y_mm']:.0f})"
                )
                it.setData(Qt.ItemDataRole.UserRole, item_dict)
                self.list_art_regions.addItem(it)

                if preserve_opening_id and o.get("opening_id") == preserve_opening_id:
                    matched_row = idx - 1
                    best_dist = -1.0
                elif preserve_selection_center is not None and best_dist >= 0.0:
                    d = math.hypot(
                        float(o.get("center_x_mm", 0.0)) - preserve_selection_center[0],
                        float(o.get("center_y_mm", 0.0)) - preserve_selection_center[1],
                    )
                    if d < best_dist:
                        best_dist = d
                        matched_row = idx - 1

            if matched_row >= 0:
                self.list_art_regions.setCurrentRow(matched_row)
                it_sel = self.list_art_regions.item(matched_row)
                self.list_art_regions.scrollToItem(it_sel)
                self._on_desktop_art_region_clicked(it_sel)
            else:
                self._clear_review_trace_selection_ui()

        # Run quantitative vector-to-photo boundary alignment audit LAST (never overwritten by static placeholder)
        self._refresh_review_trace_alignment_audit()
        if hasattr(self, "list_art_findings"):
            try:
                chk = self._session.check_artwork_before_relief()
                for fnd in (chk.get("findings", []) or [])[:15]:
                    it = QListWidgetItem(f"[{fnd.get('severity', 'info').upper()}] {fnd.get('title', 'Finding')} — Click to Zoom")
                    it.setData(Qt.ItemDataRole.UserRole, fnd)
                    self.list_art_findings.addItem(it)
            except Exception:
                pass

    def _clear_review_trace_selection_ui(self) -> None:
        self._desktop_relief_selection = None
        if hasattr(self, "vector_view"):
            self.vector_view.set_review_highlight_px(None)
        if hasattr(self, "original_view"):
            self.original_view.set_review_highlight_norm(None)
        if hasattr(self, "list_art_regions"):
            self.list_art_regions.clearSelection()
            self.list_art_regions.setCurrentRow(-1)
        for btn_attr in ("btn_art_solid", "btn_art_open", "btn_art_recess"):
            b = getattr(self, btn_attr, None)
            if b is not None:
                b.setEnabled(False)
        if hasattr(self, "btn_art_use_lasso"):
            self.btn_art_use_lasso.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        if hasattr(self, "lbl_art_selected_banner"):
            self.lbl_art_selected_banner.setText(
                "Selected Region: None — click a row above or click directly on the 2D trace."
            )

    def _on_desktop_art_cancel_selection(self) -> None:
        self._clear_review_trace_selection_ui()
        self.statusBar().showMessage("Selection cleared.", 3000)

    def _on_desktop_art_use_lasso(self) -> None:
        """Offer a clean handoff to the Relief Lasso tool when a traced region has no reliable closed boundary."""
        self._on_desktop_select_stage("relief")
        if hasattr(self, "combo_rel_tool"):
            idx = self.combo_rel_tool.findData("lasso")
            if idx >= 0:
                self.combo_rel_tool.setCurrentIndex(idx)
        self.statusBar().showMessage(
            "Lasso Tool active — draw the exact closed boundary on Front or Back view, then choose Open Through or Recess Face.",
            7000,
        )

    def _get_or_compute_source_art_box_norm(self) -> tuple[float, float, float, float] | None:
        """Return the exact shadow-free normalized [0..1] (sx0, sy0, sx1, sy1) wood bbox in the source PNG.

        Automatically heals legacy shadow-polluted ``source_art_box_norm`` values when they diverge
        by > 6 px from ``compute_shadow_free_foreground_mask``.
        """
        if self._current_doc is None:
            return None
        sb_raw = getattr(self._current_doc, "source_art_box_norm", None)
        sb_valid = (
            (float(sb_raw[0]), float(sb_raw[1]), float(sb_raw[2]), float(sb_raw[3]))
            if isinstance(sb_raw, (list, tuple)) and len(sb_raw) == 4 and (sb_raw[2] - sb_raw[0]) > 0.05 and (sb_raw[3] - sb_raw[1]) > 0.05
            else None
        )
        orig_p = self._find_front_reference_photo() if hasattr(self, "_find_front_reference_photo") else None
        if orig_p is not None:
            try:
                import cv2 as _cv2
                import numpy as _np
                from cnc_vector_studio.imaging.preprocess import compute_shadow_free_foreground_mask

                im_raw = _cv2.imread(str(orig_p), _cv2.IMREAD_UNCHANGED)
                if im_raw is not None and im_raw.shape[0] > 16 and im_raw.shape[1] > 16:
                    ih, iw = im_raw.shape[:2]
                    if im_raw.ndim == 3 and im_raw.shape[2] == 4 and _np.any(im_raw[:, :, 3] < 245):
                        mask = im_raw[:, :, 3] > 217
                    else:
                        im_bgr = im_raw[:, :, :3] if im_raw.ndim == 3 else _cv2.cvtColor(im_raw, _cv2.COLOR_GRAY2BGR)
                        rgb = _cv2.cvtColor(im_bgr, _cv2.COLOR_BGR2RGB)
                        mask = compute_shadow_free_foreground_mask(rgb)
                    ys, xs = _np.where(mask)
                    if len(xs) > 100:
                        sb_clean = (float(xs.min()) / iw, float(ys.min()) / ih, float(xs.max() + 1) / iw, float(ys.max() + 1) / ih)
                        if sb_valid is None:
                            self._current_doc.source_art_box_norm = sb_clean
                            return sb_clean
                        # Auto-heal if stored box was polluted by cast drop-shadow (> 6 px discrepancy on any edge)
                        max_px_diff = max(
                            abs(sb_valid[0] - sb_clean[0]) * iw,
                            abs(sb_valid[1] - sb_clean[1]) * ih,
                            abs(sb_valid[2] - sb_clean[2]) * iw,
                            abs(sb_valid[3] - sb_clean[3]) * ih,
                        )
                        if max_px_diff > 6.0:
                            self._current_doc.source_art_box_norm = sb_clean
                            return sb_clean
                        return sb_valid
            except Exception:
                pass
        return sb_valid

    def _highlight_review_region_on_both_views(self, o: dict, custom_banner: str | None = None) -> None:
        """Draw the EXACT traced polygon boundary on BOTH the 2D trace and Original photo (0.0 px affine registration)."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        mp = max(1e-6, float(self._current_doc.mm_per_px))
        ab = compute_artwork_bounds(self._current_doc.paths, mp, self._current_doc.canvas_width_px, self._current_doc.canvas_height_px)
        min_x = float(ab.get("min_x_mm", 0.0))
        max_x = float(ab.get("max_x_mm", self._current_doc.physical_width_mm))
        min_y = float(ab.get("min_y_mm", 0.0))
        max_y = float(ab.get("max_y_mm", self._current_doc.physical_height_mm))
        art_min_x_px = min_x / mp
        art_max_x_px = max_x / mp
        art_min_y_px = min_y / mp
        art_max_y_px = max_y / mp
        art_w_px = max(1e-6, art_max_x_px - art_min_x_px)
        art_h_px = max(1e-6, art_max_y_px - art_min_y_px)

        cx = float(o.get("center_x_mm", 0.0))
        cy = float(o.get("center_y_mm", 0.0))
        rw = max(6.0, float(o.get("width_mm", 18.0)))
        rh = max(6.0, float(o.get("height_mm", 18.0)))
        is_hole = bool(o.get("is_hole", False))
        is_reliable = bool(o.get("has_reliable_boundary", True))
        idx_num = o.get("_display_idx", "")
        kind_label = "Through-Hole" if is_hole else ("Solid Region" if is_reliable else "Unbounded Region")
        tag = f"SELECTED: {kind_label} #{idx_num}".strip()
        col_hex = "#00e5ff" if is_hole else ("#f59e0b" if is_reliable else "#ef4444")

        # Exact polygon in scene pixels (for 2D vector trace)
        poly_px = [(float(pt[0]), float(pt[1])) for pt in (o.get("polygon_px") or [])]
        x0_px = (min_x + cx - rw * 0.5) / mp
        x1_px = (min_x + cx + rw * 0.5) / mp
        y0_px = (max_y - (cy + rh * 0.5)) / mp
        y1_px = (max_y - (cy - rh * 0.5)) / mp
        self.vector_view.set_review_highlight_px(
            (x0_px, y0_px, x1_px, y1_px),
            label=tag,
            color_hex=col_hex,
            polygon_px=poly_px if len(poly_px) >= 3 else None,
            is_reliable=is_reliable,
        )

        # Invariant affine mapping from current fitted vector pixels -> Original source PNG normalized [0..1]
        sb = self._get_or_compute_source_art_box_norm()
        if sb is not None:
            sx0, sy0, sx1, sy1 = sb
            sw_n, sh_n = (sx1 - sx0), (sy1 - sy0)
            def _map_px_to_src_norm(px_x: float, px_y: float) -> tuple[float, float]:
                u = (px_x - art_min_x_px) / art_w_px
                v = (px_y - art_min_y_px) / art_h_px
                return (max(0.0, min(1.0, sx0 + u * sw_n)), max(0.0, min(1.0, sy0 + v * sh_n)))
        else:
            cw_px = max(1.0, float(self._current_doc.canvas_width_px))
            ch_px = max(1.0, float(self._current_doc.canvas_height_px))
            def _map_px_to_src_norm(px_x: float, px_y: float) -> tuple[float, float]:
                return (max(0.0, min(1.0, px_x / cw_px)), max(0.0, min(1.0, px_y / ch_px)))

        poly_norm = [_map_px_to_src_norm(pt[0], pt[1]) for pt in poly_px]
        nx0, ny0 = _map_px_to_src_norm(x0_px, y0_px)
        nx1, ny1 = _map_px_to_src_norm(x1_px, y1_px)
        self.original_view.set_review_highlight_norm(
            (nx0, ny0, nx1, ny1),
            label=tag,
            color_hex=col_hex,
            polygon_norm=poly_norm if len(poly_norm) >= 3 else None,
            is_reliable=is_reliable,
        )

        # Enable only safe, valid actions for this exact region
        if hasattr(self, "btn_art_solid"):
            self.btn_art_solid.setEnabled(bool(is_hole))
        if hasattr(self, "btn_art_open"):
            self.btn_art_open.setEnabled(bool((not is_hole) and is_reliable))
        if hasattr(self, "btn_art_recess"):
            self.btn_art_recess.setEnabled(bool(is_reliable))
        if hasattr(self, "btn_art_use_lasso"):
            if not is_reliable:
                self.btn_art_use_lasso.setStyleSheet(
                    "font-size: 10px; font-weight: bold; padding: 3px 6px; background: #dc2626; color: #fff;"
                )
            else:
                self.btn_art_use_lasso.setStyleSheet("font-size: 10px; padding: 3px 6px;")

        if hasattr(self, "lbl_art_selected_banner"):
            if custom_banner:
                self.lbl_art_selected_banner.setText(custom_banner)
            elif not is_reliable:
                note = o.get("boundary_note") or "No reliable closed boundary."
                self.lbl_art_selected_banner.setText(
                    f"{tag} ({rw:.1f}×{rh:.1f} mm) — {note} Open Through & Recess Face are disabled."
                )
            elif is_hole:
                self.lbl_art_selected_banner.setText(
                    f"{tag} ({rw:.1f}×{rh:.1f} mm @ {cx:.0f}, {cy:.0f} mm) — Currently OPEN Through-Hole. Click 'Make Solid' to fill (no raise)."
                )
            else:
                self.lbl_art_selected_banner.setText(
                    f"{tag} ({rw:.1f}×{rh:.1f} mm @ {cx:.0f}, {cy:.0f} mm) — Currently SOLID Wood (closed boundary). Ready for Open Through or Recess Face."
                )

    def _on_desktop_2d_canvas_clicked_for_review(self, x_px: float, y_px: float) -> None:
        """Two-way selection: clicking directly on the 2D trace highlights & scrolls to the matching row in list_art_regions."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        if not hasattr(self, "list_art_regions") or self.list_art_regions.count() == 0:
            return
        self._ensure_review_trace_clean_2d_mode()
        mp = max(1e-6, float(self._current_doc.mm_per_px))
        ab = compute_artwork_bounds(self._current_doc.paths, mp, self._current_doc.canvas_width_px, self._current_doc.canvas_height_px)
        min_x = float(ab.get("min_x_mm", 0.0))
        max_y = float(ab.get("max_y_mm", self._current_doc.physical_height_mm))
        click_x_mm = x_px * mp - min_x
        click_y_mm = max_y - y_px * mp

        best_row = -1
        best_score = 1e9
        for row in range(self.list_art_regions.count()):
            it = self.list_art_regions.item(row)
            o = it.data(Qt.ItemDataRole.UserRole)
            if not isinstance(o, dict):
                continue
            cx, cy = float(o.get("center_x_mm", 0.0)), float(o.get("center_y_mm", 0.0))
            rw, rh = max(6.0, float(o.get("width_mm", 16.0))), max(6.0, float(o.get("height_mm", 16.0)))
            inside = (abs(click_x_mm - cx) <= rw * 0.55) and (abs(click_y_mm - cy) <= rh * 0.55)
            d = math.hypot(click_x_mm - cx, click_y_mm - cy)
            # Strongly prefer exact interior hits on reliable contours (smaller area wins if nested), else nearest within 28 mm
            reliability_pen = 0.0 if o.get("has_reliable_boundary", True) else 500.0
            score = (reliability_pen + d * 0.2 + (rw * rh) * 1e-4) if inside else (1000.0 + reliability_pen + d)
            if (inside or d <= 28.0) and score < best_score:
                best_score = score
                best_row = row

        if best_row >= 0:
            self.list_art_regions.setCurrentRow(best_row)
            it = self.list_art_regions.item(best_row)
            self.list_art_regions.scrollToItem(it)
            self._on_desktop_art_region_clicked(it)

    def _on_desktop_art_region_clicked(self, item: QListWidgetItem) -> None:
        self._ensure_review_trace_clean_2d_mode()
        o = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(o, dict):
            return
        idx_num = o.get("_display_idx", "")
        is_hole = bool(o.get("is_hole", False))
        is_reliable = bool(o.get("has_reliable_boundary", True))
        self._desktop_relief_selection = {
            "kind": "opening",
            "opening_id": o.get("opening_id"),
            "path_id": o.get("path_id"),
            "subpath_index": int(o.get("subpath_index", 0)),
            "is_hole": is_hole,
            "has_reliable_boundary": is_reliable,
            "display_label": f"{'Through-Hole' if is_hole else 'Solid Region'} #{idx_num}",
            "center_x_mm": float(o.get("center_x_mm", 0.0)),
            "center_y_mm": float(o.get("center_y_mm", 0.0)),
            "width_mm": float(o.get("width_mm", 16.0)),
            "height_mm": float(o.get("height_mm", 16.0)),
            "polygon_part_mm": list(o.get("polygon_part_mm") or []),
            "polygon_px": list(o.get("polygon_px") or []),
        }
        self._highlight_review_region_on_both_views(o)
        self.statusBar().showMessage(
            f"Selected {self._desktop_relief_selection['display_label']} at ({o.get('center_x_mm', 0):.1f}, {o.get('center_y_mm', 0):.1f}) mm — exact boundary highlighted on both views.",
            5000,
        )

    def _on_desktop_art_region_action(self, action: str) -> None:
        sel = getattr(self, "_desktop_relief_selection", None)
        if not sel:
            QMessageBox.information(self, "Review Trace", "Click a detected region in the list (or on the 2D trace) first.")
            return
        if action in ("cut_through", "recess") and not sel.get("has_reliable_boundary", True):
            QMessageBox.warning(
                self,
                "Reliable Boundary Required",
                "This row does not have a reliable closed boundary. Open Through and Recess Face are disabled.\n\nUse 'Lasso Custom Region' to draw the exact boundary instead.",
            )
            return

        self._sync_session_from_doc()
        before_holes = int(self._session.get_detected_openings().get("total_holes", 0))
        cx = float(sel.get("center_x_mm", 0.0))
        cy = float(sel.get("center_y_mm", 0.0))

        res = self._on_desktop_apply_local_edit(action, stay_in_current_view=True)
        if not res:
            return

        after_holes = int(self._session.get_detected_openings().get("total_holes", 0))
        new_op_id = res.get("opening_id") if isinstance(res, dict) else None

        # Refresh list & keep the EXACT SAME edited region selected and highlighted on both views!
        self._on_desktop_review_trace_clicked(
            open_raster=False,
            preserve_selection_center=(cx, cy),
            preserve_opening_id=str(new_op_id) if new_op_id else None,
        )

        # Report exact resulting state & hole count with NO implied raise for Make Solid / Open Through
        cur_item = self.list_art_regions.currentItem()
        cur_o = cur_item.data(Qt.ItemDataRole.UserRole) if cur_item else None
        if action == "keep_solid":
            msg = f"✓ Make Solid applied (no raise) — Region is now SOLID Wood · Through-Holes: {before_holes} → {after_holes} (Undo with Cmd+Z)"
        elif action == "cut_through":
            msg = f"✓ Open Through applied — Region is now an OPEN Through-Hole · Through-Holes: {before_holes} → {after_holes} (Undo with Cmd+Z)"
        elif action == "recess":
            amt = abs(float(self.spin_rel_local_delta.value())) if hasattr(self, "spin_rel_local_delta") else 1.0
            msg = f"✓ Recess Face applied (-{amt:.2f} mm) — Through-Holes unchanged: {after_holes} (Undo with Cmd+Z)"
        else:
            msg = f"✓ Applied '{action}' · Through-Holes: {before_holes} → {after_holes}"

        if cur_o and hasattr(self, "lbl_art_selected_banner"):
            self._highlight_review_region_on_both_views(cur_o, custom_banner=msg)
        elif hasattr(self, "lbl_art_selected_banner"):
            self.lbl_art_selected_banner.setText(msg)
        self.statusBar().showMessage(msg, 7000)

    def _on_desktop_art_finding_clicked(self, item: QListWidgetItem) -> None:
        fnd = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(fnd, dict):
            return
        self.statusBar().showMessage(f"Zoomed to issue: {fnd.get('title', '')} — {fnd.get('detail', '')}", 7000)

    def _on_desktop_art_cleanup_preview(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        try:
            self._sync_session_from_doc()
            res = self._session.preview_auto_edge_cleanup()
            m = res.get("metrics", {})
            self.lbl_art_cleanup_metrics.setText(
                f"Auto Cleanup PREVIEW: Nodes removed = {m.get('nodes_removed', 0)} | "
                f"Max edge shift = {m.get('max_edge_shift_mm', 0.0):.3f} mm | "
                f"Openings changed = {m.get('openings_changed', 0)} (Click Accept or Before/Undo)"
            )
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
        except Exception as exc:
            self.lbl_art_cleanup_metrics.setText(f"Auto Cleanup preview note: {exc}")

    def _on_desktop_art_cleanup_accept(self) -> None:
        if self._current_doc is None:
            return
        try:
            res = self._session.accept_auto_edge_cleanup()
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self.lbl_art_cleanup_metrics.setText("✓ Auto Cleanup accepted (Undoable anytime via Cmd+Z).")
            self._on_desktop_review_trace_clicked(open_raster=False)
        except Exception as exc:
            self.lbl_art_cleanup_metrics.setText(f"Auto Cleanup accept note: {exc}")

    def _on_desktop_art_cleanup_before(self) -> None:
        if self._current_doc is None:
            return
        try:
            self._session.revert_auto_edge_cleanup()
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self.lbl_art_cleanup_metrics.setText("Restored original traced geometry (Before Auto Cleanup).")
        except Exception:
            self._on_undo()

    def _on_batch_clicked(self) -> None:
        dlg = BatchConvertDialog(self)
        dlg.exec()

    def _default_export_stem(self) -> str:
        return self._image_info.source_path.stem if self._image_info else "output"

    def _on_export_svg(self) -> None:
        if self._current_doc is None or self._stale_result:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Export Clean SVG", f"{self._default_export_stem()}.svg", "SVG Files (*.svg)"
        )
        if not dest_str:
            return
        try:
            src = self._image_info.source_path if self._image_info else None
            export_svg_atomic(self._current_doc, Path(dest_str), source_image_path=src)
            self._exported_current = True
            self.statusBar().showMessage(
                f"Exported SVG ({self._current_doc.physical_width_mm:.2f} × {self._current_doc.physical_height_mm:.2f} mm)."
            )
        except ExportError as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _on_export_dxf(self) -> None:
        if self._current_doc is None or self._stale_result:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Export DXF (mm)", f"{self._default_export_stem()}.dxf", "DXF Files (*.dxf)"
        )
        if not dest_str:
            return
        try:
            src = self._image_info.source_path if self._image_info else None
            export_dxf_atomic(
                self._current_doc, Path(dest_str), curve_tolerance_mm=0.05, source_image_path=src
            )
            self._exported_current = True
            self.statusBar().showMessage("Exported DXF (mm, curve tolerance 0.05 mm).")
        except ExportError as exc:
            QMessageBox.critical(self, "DXF Export Failed", str(exc))

    def _on_export_png(self) -> None:
        if self._current_doc is None or self._stale_result:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Export PNG Preview", f"{self._default_export_stem()}_preview.png", "PNG Files (*.png)"
        )
        if dest_str:
            export_png_atomic(self._current_doc, Path(dest_str))
            self.statusBar().showMessage(f"Exported PNG: {Path(dest_str).name}")

    def _on_export_pdf(self) -> None:
        if self._current_doc is None or self._stale_result:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Export PDF", f"{self._default_export_stem()}.pdf", "PDF Files (*.pdf)"
        )
        if dest_str:
            export_pdf_atomic(self._current_doc, Path(dest_str))
            self.statusBar().showMessage(f"Exported PDF: {Path(dest_str).name}")

    def _on_export_eps(self) -> None:
        if self._current_doc is None or self._stale_result:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Export EPS", f"{self._default_export_stem()}.eps", "EPS Files (*.eps)"
        )
        if dest_str:
            export_eps_atomic(self._current_doc, Path(dest_str))
            self.statusBar().showMessage(f"Exported EPS: {Path(dest_str).name}")

    def _on_open_web_panel(self) -> None:
        import base64
        import json as _json
        import socket
        import subprocess
        import threading
        import urllib.request

        from cnc_vector_studio import BUILD_ID
        from cnc_vector_studio.automation.project_session import ProjectSession
        from cnc_vector_studio.automation.server import LocalAutomationServer
        from cnc_vector_studio.exporters.project_archive import save_project_archive

        # Save a snapshot of the active Desktop document so Browser opens with the exact same project
        sync_archive: Path | None = None
        if self._current_doc is not None:
            try:
                self._persist_3d_appearance_to_doc()
                sync_archive = Path(self._work_dir) / f"{(self._current_doc.project_name or 'Active_Project').replace(' ', '_')}.cncvector"
                save_project_archive(self._current_doc, sync_archive)
            except Exception:
                sync_archive = None

        # 1. If our embedded server is already running, sync snapshot & open
        embedded_srv = getattr(self, "_embedded_web_server", None)
        if embedded_srv is not None:
            port = int(getattr(self, "_embedded_web_port", 8765))
            if sync_archive and sync_archive.exists():
                try:
                    embedded_srv.session.load_project(sync_archive)
                except Exception:
                    pass
            url = f"http://127.0.0.1:{port}/"
            QDesktopServices.openUrl(QUrl(url))
            self.statusBar().showMessage(f"Opened browser studio at {url}")
            return

        # 2. Check if port 8765 already has an up-to-date or stale server
        port = 8765
        is_listening = False
        remote_build = ""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                is_listening = s.connect_ex(("127.0.0.1", port)) == 0
        except Exception:
            is_listening = False

        if is_listening:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.4) as resp:
                    hdata = _json.loads(resp.read().decode("utf-8"))
                    remote_build = str(hdata.get("build_id", ""))
            except Exception:
                remote_build = ""

            if remote_build != BUILD_ID:
                # Shut down stale localhost server so Browser gets the latest Desktop-twin UI
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/admin/shutdown",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=0.4)
                except Exception:
                    pass
                try:
                    pids_out = subprocess.check_output(["lsof", "-ti", f"tcp:{port}"], text=True, stderr=subprocess.DEVNULL).strip()
                    for pid_s in pids_out.splitlines():
                        if pid_s.strip().isdigit() and int(pid_s.strip()) != os.getpid():
                            os.kill(int(pid_s.strip()), 15)
                except Exception:
                    pass
                for _ in range(8):
                    time.sleep(0.1)
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                        if s.connect_ex(("127.0.0.1", port)) != 0:
                            is_listening = False
                            break

        # 3. If an up-to-date external server is already running on 8765, sync active project to it
        if is_listening and remote_build == BUILD_ID:
            if sync_archive and sync_archive.exists():
                try:
                    payload = _json.dumps({
                        "filename": sync_archive.name,
                        "data_b64": base64.b64encode(sync_archive.read_bytes()).decode("ascii"),
                        "action": "open",
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/project/upload_file",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=1.5)
                except Exception:
                    pass
            url = f"http://127.0.0.1:{port}/"
            QDesktopServices.openUrl(QUrl(url))
            self.statusBar().showMessage(f"Opened browser studio at {url}")
            return

        # 4. Start embedded daemon LocalAutomationServer (works in Python AND frozen macOS .app DMG!)
        web_ws = Path.home() / "Documents" / "CNCVectorStudio_WebWorkspace"
        web_ws.mkdir(parents=True, exist_ok=True)
        allowed = [web_ws, Path(self._work_dir), Path.home() / "Desktop", Path.home() / "Documents"]
        web_session = ProjectSession(workspace_dir=web_ws, allowed_roots=allowed)
        if sync_archive and sync_archive.exists():
            try:
                web_session.load_project(sync_archive)
            except Exception:
                pass

        bound_srv = None
        for candidate_port in (8765, 8766):
            try:
                bound_srv = LocalAutomationServer(web_session, host="127.0.0.1", port=candidate_port)
                port = candidate_port
                break
            except OSError:
                continue

        if bound_srv is not None:
            self._embedded_web_server = bound_srv
            self._embedded_web_port = port
            threading.Thread(target=bound_srv.serve_forever, daemon=True).start()

        url = f"http://127.0.0.1:{port}/"
        QDesktopServices.openUrl(QUrl(url))
        self.statusBar().showMessage(f"Opened browser studio at {url}")

    def _on_dimensions_form_input_changed(self) -> None:
        if getattr(self, "_suppress_dim_signals", False) or self._current_doc is None:
            return
        cw = self.spin_canvas_w.value()
        ch = self.spin_canvas_h.value()
        sw = self.spin_stock_w.value()
        sh = self.spin_stock_h.value()
        th = self.spin_stock_thick.value()

        doc_cw = self._current_doc.physical_width_mm
        doc_ch = self._current_doc.physical_height_mm
        doc_sw = getattr(self._current_doc, "stock_width_mm", doc_cw) or doc_cw
        doc_sh = getattr(self._current_doc, "stock_height_mm", doc_ch) or doc_ch
        doc_th = getattr(self._current_doc, "stock_thickness_mm", 24.0) or 24.0

        is_different = (
            abs(cw - doc_cw) > 0.05
            or abs(ch - doc_ch) > 0.05
            or abs(sw - doc_sw) > 0.05
            or abs(sh - doc_sh) > 0.05
            or abs(th - doc_th) > 0.05
        )

        if is_different:
            if hasattr(self, "lbl_dims_pending"):
                self.lbl_dims_pending.setText("⚠️ Pending changes not applied")
            if hasattr(self, "btn_apply_dimensions"):
                self.btn_apply_dimensions.setEnabled(True)
            if hasattr(self, "btn_revert_dimensions"):
                self.btn_revert_dimensions.setEnabled(True)
        else:
            if hasattr(self, "lbl_dims_pending"):
                self.lbl_dims_pending.setText("")
            if hasattr(self, "btn_apply_dimensions"):
                self.btn_apply_dimensions.setEnabled(False)
            if hasattr(self, "btn_revert_dimensions"):
                self.btn_revert_dimensions.setEnabled(False)
        if has_paths and hasattr(self, "_refresh_finished_size_displays"):
            self._refresh_finished_size_displays()
        if has_doc and hasattr(self, "_update_workspace_state"):
            self._update_workspace_state()

    def _on_tf_preset_changed(self, text: str) -> None:
        if getattr(self, "_suppress_dim_signals", False):
            return
        if text in PROJECT_PRESETS:
            p = PROJECT_PRESETS[text]
            self._suppress_dim_signals = True
            try:
                self.spin_canvas_w.setValue(p.canvas_width_mm)
                self.spin_canvas_h.setValue(p.canvas_height_mm)
                self.spin_stock_w.setValue(p.stock_width_mm)
                self.spin_stock_h.setValue(p.stock_height_mm)
                self.spin_stock_thick.setValue(p.stock_thickness_mm)
            finally:
                self._suppress_dim_signals = False
            self._on_dimensions_form_input_changed()

    def _on_apply_dimensions_clicked(self) -> None:
        if self._current_doc is None:
            return
        cw = self.spin_canvas_w.value()
        ch = self.spin_canvas_h.value()
        sw = self.spin_stock_w.value()
        sh = self.spin_stock_h.value()
        thick = self.spin_stock_thick.value()

        old_th = getattr(self._current_doc, "stock_thickness_mm", 24.0)
        old_cw = self._current_doc.physical_width_mm
        old_ch = self._current_doc.physical_height_mm

        self._push_desktop_relief_undo()
        self._sync_session_from_doc()
        self._session.resize_canvas(
            canvas_width_mm=cw,
            canvas_height_mm=ch,
            stock_width_mm=sw,
            stock_height_mm=sh,
            stock_thickness_mm=thick,
        )
        self._current_doc = self._session.doc
        self._current_doc.is_dirty = True

        if abs(old_th - thick) > 0.01 or abs(old_cw - cw) > 0.1 or abs(old_ch - ch) > 0.1:
            if getattr(self._current_doc, "has_generated_toolpaths", False):
                self._current_doc.is_toolpath_stale = True

        self._sync_all_views_from_project_model()
        self.statusBar().showMessage(
            f"Applied project dimensions: Canvas {cw:.1f} × {ch:.1f} mm, Stock {sw:.1f} × {sh:.1f} × {thick:.1f} mm."
        )

    def _on_revert_dimensions_clicked(self) -> None:
        if self._current_doc is None:
            return
        self._sync_all_views_from_project_model()
        self.statusBar().showMessage("Reverted dimension form changes to active project values.")

    def _sync_all_views_from_project_model(self) -> None:
        """One authoritative sync from self._current_doc to all UI views, status, canvas, AI, and CAM."""
        if not hasattr(self, "_current_doc"):
            return

        has_doc = self._current_doc is not None
        has_paths = bool(has_doc and self._current_doc.paths)

        # 1. Update Canvas
        if has_doc and hasattr(self, "vector_view"):
            self.vector_view.set_mm_per_px(self._current_doc.mm_per_px)
            self.vector_view.set_vector_data(
                self._current_doc.paths,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
                fit=False,
            )
            self.vector_view.set_locked_layers({ly.layer_id for ly in self._current_doc.layers if ly.locked})
            self._apply_layer_view_filter()

        # 2. Synchronize Session & AI Context
        self._sync_session_from_doc()

        # 3. Synchronize Stats Labels
        if has_doc:
            self._update_stats_labels(self._current_doc.stats)
        else:
            self._update_stats_labels(None)

        # 4. Refresh Layers List & Counts
        self._refresh_layers_list()

        # 5. Refresh CNC Geometry Report
        self._refresh_cnc_report()

        # 6. Synchronize Inspector Transform & Dimension Controls
        if has_doc and hasattr(self, "spin_canvas_w"):
            cw = self._current_doc.physical_width_mm
            ch = self._current_doc.physical_height_mm
            sw = self._current_doc.stock_width_mm
            sh = self._current_doc.stock_height_mm
            thick = self._current_doc.stock_thickness_mm

            bounds = compute_artwork_bounds(
                self._current_doc.paths,
                self._current_doc.mm_per_px,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
            ) if has_paths else {"width_mm": 0.0, "height_mm": 0.0}

            if hasattr(self, "lbl_active_canvas_val"):
                self.lbl_active_canvas_val.setText(f"{cw:.1f} × {ch:.1f} mm")
            if hasattr(self, "lbl_active_artwork_val"):
                self.lbl_active_artwork_val.setText(f"{bounds['width_mm']:.1f} × {bounds['height_mm']:.1f} mm" if has_paths else "None")
            if hasattr(self, "lbl_active_stock_val"):
                stock_str = f"{sw:.1f} × {sh:.1f} × {thick:.1f} mm" if (sw > 0 and sh > 0) else "Not set"
                self.lbl_active_stock_val.setText(stock_str)

        if hasattr(self, "lbl_rel_part_bounds"):
            self._refresh_desktop_relief_ui()

            self._suppress_dim_signals = True
            try:
                self.spin_canvas_w.setValue(cw)
                self.spin_canvas_h.setValue(ch)
                self.spin_stock_w.setValue(sw)
                self.spin_stock_h.setValue(sh)
                self.spin_stock_thick.setValue(thick)
                if hasattr(self, "lbl_project_thick_cm"):
                    self.lbl_project_thick_cm.setText(f"= {thick / 10.0:.2f} cm")
                if hasattr(self, "spin_cam_stock_thick"):
                    self.spin_cam_stock_thick.blockSignals(True)
                    self.spin_cam_stock_thick.setValue(thick)
                    self.spin_cam_stock_thick.blockSignals(False)
                if hasattr(self, "lbl_cam_thick_cm"):
                    self.lbl_cam_thick_cm.setText(f"= {thick / 10.0:.2f} cm")
                if hasattr(self, "spin_width_mm"):
                    self.spin_width_mm.setValue(cw)

                matched_preset = "Custom Size..."
                for pname, p in PROJECT_PRESETS.items():
                    if abs(p.canvas_width_mm - cw) < 1.0 and abs(p.canvas_height_mm - ch) < 1.0:
                        matched_preset = pname
                        break
                if hasattr(self, "combo_tf_preset"):
                    idx = self.combo_tf_preset.findText(matched_preset)
                    if idx >= 0:
                        self.combo_tf_preset.setCurrentIndex(idx)
                    else:
                        self.combo_tf_preset.setCurrentText("Custom Size...")

                if hasattr(self, "lbl_dims_pending"):
                    self.lbl_dims_pending.setText("")
                if hasattr(self, "btn_apply_dimensions"):
                    self.btn_apply_dimensions.setEnabled(False)
                if hasattr(self, "btn_revert_dimensions"):
                    self.btn_revert_dimensions.setEnabled(False)
            finally:
                self._suppress_dim_signals = False

        # 7. Update Workspace State (Banner, Status Bar, Title, Hints) & Restore Saved 3D Finish
        self._restore_3d_appearance_from_doc()
        self._update_selected_contour_info()
        self._update_workspace_state()
        self._refresh_3d_preview_if_active()

        # 8. Update UI controls state & Stale Clearance Banner
        if hasattr(self, "lbl_clearance_stale_banner"):
            self.lbl_clearance_stale_banner.setVisible(bool(has_doc and getattr(self._current_doc, "is_clearance_stale", False)))
        self._update_controls_state()

    def _on_set_orientation(self, mode: str) -> None:
        cw = self.spin_canvas_w.value()
        ch = self.spin_canvas_h.value()
        sw = self.spin_stock_w.value()
        sh = self.spin_stock_h.value()
        if (mode == "portrait" and cw > ch) or (mode == "landscape" and ch > cw):
            self.spin_canvas_w.setValue(ch)
            self.spin_canvas_h.setValue(cw)
            self.spin_stock_w.setValue(sh)
            self.spin_stock_h.setValue(sw)

    def _on_resize_canvas_only(self) -> None:
        if self._current_doc is None:
            return
        cw = self.spin_canvas_w.value()
        ch = self.spin_canvas_h.value()
        sw = self.spin_stock_w.value()
        sh = self.spin_stock_h.value()
        thick = self.spin_stock_thick.value()
        self._sync_session_from_doc()
        self._session.resize_canvas(
            canvas_width_mm=cw,
            canvas_height_mm=ch,
            stock_width_mm=sw,
            stock_height_mm=sh,
            stock_thickness_mm=thick,
        )
        self._current_doc = self._session.doc
        self._sync_all_views_from_project_model()
        self.statusBar().showMessage(f"Resized canvas envelope to {cw} × {ch} mm (artwork coordinates preserved).")

    def _on_apply_fit_all_artwork(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.fit_all_to_canvas(margin_mm=10.0)
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage("Fitted all artwork inside canvas with 10mm margins.")

    def _on_apply_fit_selection(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            QMessageBox.information(self, "Fit Selection", "Select a path or contour first.")
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.fit_selection_to_canvas(rec.path_id, sp_idx, margin_mm=10.0)
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage(f"Fitted contour #{sp_idx} to canvas bounds.")

    def _on_apply_set_artwork_width(self) -> None:
        if self._current_doc is None:
            return
        w = self.spin_target_art_w.value()
        lock = self.chk_lock_art_aspect.isChecked()
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.set_artwork_dimensions(target_width_mm=w, lock_aspect=lock)
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage(f"Set artwork width to {w:.2f} mm (aspect locked: {lock}).")

    def _on_apply_transform_move_scale(self) -> None:
        if self._current_doc is None:
            return
        is_sel = (self.combo_tf_target.currentIndex() == 1) and (self.vector_view.selected_index >= 0)
        p_idx = self.vector_view.selected_index if is_sel else None
        path_id = self._current_doc.paths[p_idx].path_id if p_idx is not None else None

        dx = self.spin_tf_dx.value()
        dy = self.spin_tf_dy.value()
        target_w = self.spin_tf_w.value() if self.spin_tf_w.value() > 0 else None
        target_h = self.spin_tf_h.value() if self.spin_tf_h.value() > 0 else None
        scale_pct = self.spin_tf_scale_pct.value() if self.spin_tf_scale_pct.value() != 100.0 else None
        pivot = self.combo_tf_pivot.currentText()

        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.transform_object(
            path_ids=[path_id] if (is_sel and path_id) else None,
            dx_mm=dx,
            dy_mm=dy,
            scale_pct=scale_pct,
            target_w_mm=target_w,
            target_h_mm=target_h,
            pivot=pivot,
        )
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self._on_tf_target_changed()
        self.statusBar().showMessage("Applied transform.")

    def _on_tf_target_changed(self) -> None:
        if not hasattr(self, "lbl_cur_orientation_val"):
            return
        is_sel = (self.combo_tf_target.currentIndex() == 1) and (self.vector_view.selected_index >= 0)
        if is_sel and self._current_doc and 0 <= self.vector_view.selected_index < len(self._current_doc.paths):
            rot = getattr(self._current_doc.paths[self.vector_view.selected_index], "rotation_deg", 0.0)
            self.lbl_cur_orientation_val.setText(f"{rot:.1f}° (Object)")
        elif self._current_doc:
            rot = getattr(self._current_doc, "cumulative_rotation_deg", 0.0)
            self.lbl_cur_orientation_val.setText(f"{rot:.1f}° (Artwork)")

    def _on_apply_rotate_by(self, delta_deg: float | None = None) -> None:
        if self._current_doc is None:
            return
        if delta_deg is None:
            delta_deg = self.spin_rot_by.value()
        if abs(delta_deg) < 1e-6:
            return
        is_sel = (self.combo_tf_target.currentIndex() == 1) and (self.vector_view.selected_index >= 0)
        p_idx = self.vector_view.selected_index if is_sel else None
        path_id = self._current_doc.paths[p_idx].path_id if p_idx is not None else None

        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.transform_object(
            path_ids=[path_id] if (is_sel and path_id) else None,
            rotation_deg=delta_deg,
            pivot="center",
        )
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self._on_tf_target_changed()
        target_name = f"contour '{path_id}'" if is_sel else "artwork"
        self.statusBar().showMessage(f"Rotated {target_name} BY {delta_deg:+.1f}°.")

    def _on_apply_rotate_to(self, target_deg: float | None = None) -> None:
        if self._current_doc is None:
            return
        if target_deg is None:
            target_deg = self.spin_rot_to.value()
        is_sel = (self.combo_tf_target.currentIndex() == 1) and (self.vector_view.selected_index >= 0)
        p_idx = self.vector_view.selected_index if is_sel else None
        path_id = self._current_doc.paths[p_idx].path_id if p_idx is not None else None

        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.transform_object(
            path_ids=[path_id] if (is_sel and path_id) else None,
            set_rotation_deg=target_deg,
            pivot="center",
        )
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self._on_tf_target_changed()
        target_name = f"contour '{path_id}'" if is_sel else "artwork"
        self.statusBar().showMessage(f"Set {target_name} orientation TO {target_deg:.1f}°.")

    def _update_selected_contour_info(self) -> None:
        if not hasattr(self, "lbl_sel_contour_title"):
            return
        if self._current_doc is None or self.vector_view.selected_index < 0:
            self.lbl_sel_contour_title.setText("Contour: None (Click in Canvas)")
            self.lbl_sel_contour_stats.setText("Nodes: — | Handles: — | Extent: — | Circularity: —")
            if hasattr(self, "lbl_sb_feature"):
                self.lbl_sb_feature.setText("Selected: None")
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        if not (0 <= p_idx < len(self._current_doc.paths)):
            return
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        sp = rec.subpaths[sp_idx]
        mm = self._current_doc.mm_per_px
        pts, is_closed = _subpath_anchor_points(sp)
        min_x, min_y, max_x, max_y = subpath_bbox(sp)
        w_mm = (max_x - min_x) * mm
        h_mm = (max_y - min_y) * mm
        area = abs(subpath_signed_area(sp))
        perim = sum(
            ((seg.end[0] - seg.start[0]) ** 2 + (seg.end[1] - seg.start[1]) ** 2) ** 0.5
            for seg in sp.segments
        )
        circularity = (4.0 * 3.14159265 * area / (perim * perim)) if perim > 0 else 0.0
        from cnc_vector_studio.geometry.feature_recognition import identify_cross_feature
        feat = identify_cross_feature(sp, sp_idx, rec, mm, self._current_doc.physical_width_mm, self._current_doc.physical_height_mm)
        self.lbl_sel_contour_title.setText(f"Feature: {feat['feature_name']} (subpath #{sp_idx})")
        self.lbl_sel_contour_stats.setText(
            f"Layer: {feat['layer_id']} | Nodes: {len(pts)} | Extent: {w_mm:.1f} × {h_mm:.1f} mm | Min Span: {feat['measurements']['min_span_mm']} mm"
        )
        if hasattr(self, "lbl_sb_feature"):
            self.lbl_sb_feature.setText(f"Selected: {feat['feature_name']}")
        if hasattr(self, "_gemini_dock"):
            self._gemini_dock.refresh_context_banner()

        if not self._syncing_ui:
            self._syncing_ui = True
            try:
                self.spin_cand_w.setValue(round(w_mm, 2))
                self.spin_cand_h.setValue(round(h_mm, 2))
                self.spin_cand_dx.setValue(0.0)
                self.spin_cand_dy.setValue(0.0)
            finally:
                self._syncing_ui = False
        if hasattr(self, "_sync_desktop_relief_selected_ornament"):
            self._sync_desktop_relief_selected_ornament(rec.path_id, sp_idx, feat.get("feature_name", ""), w_mm, h_mm)

    def _on_candidate_param_changed(self) -> None:
        if self._syncing_ui:
            return
        if getattr(self, "_candidate_preview_sp", None) is not None:
            self._on_preview_clean_shape()

    def _on_shape_type_combo_changed(self, text: str) -> None:
        if self._syncing_ui:
            return
        if getattr(self, "_candidate_preview_sp", None) is not None:
            self._on_preview_clean_shape()

    def _on_request_shape_suggestions(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            QMessageBox.information(self, "Suggest Shapes", "Click to select a contour on the preview canvas first.")
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        self._sync_session_from_doc()
        res = self._session.suggest_shapes(rec.path_id, sp_idx)
        self._shape_suggestions = res.get("suggestions", [])
        self.list_shape_suggestions.clear()
        if not self._shape_suggestions:
            self.lbl_shape_result.setText("No clean shape candidates match this contour within threshold.")
            return
        for s in self._shape_suggestions:
            item = QListWidgetItem(
                f"{s['display_name']} — Error: ±{s['max_deviation_mm']:.2f}mm ({s['node_reduction_pct']}% node reduction, {s['confidence']})"
            )
            item.setData(Qt.ItemDataRole.UserRole, s)
            self.list_shape_suggestions.addItem(item)
        self.lbl_shape_result.setText(f"Evaluated {len(self._shape_suggestions)} shape candidate(s). Click one to preview.")

    def _on_shape_suggestion_item_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        stype = data["shape_type"]
        idx = self.combo_clean_shape_type.findText(stype)
        if idx >= 0:
            self.combo_clean_shape_type.setCurrentIndex(idx)
        self._on_preview_clean_shape()

    def _on_preview_clean_shape(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        stype = self.combo_clean_shape_type.currentText()
        params = {
            "width_mm": self.spin_cand_w.value(),
            "height_mm": self.spin_cand_h.value(),
            "diameter_mm": self.spin_cand_w.value(),
            "side_mm": self.spin_cand_w.value(),
            "rotation_deg": self.spin_cand_rot.value(),
            "corner_radius_mm": self.spin_cand_radius.value(),
            "dx_mm": self.spin_cand_dx.value(),
            "dy_mm": self.spin_cand_dy.value(),
        }
        self._sync_session_from_doc()
        try:
            res = self._session.preview_clean_shape(rec.path_id, sp_idx, stype, params)
            cand_sp = res.get("candidate_subpath")
            self._candidate_preview_sp = cand_sp
            self._last_candidate_deviation = res["max_deviation_mm"]
            self._last_candidate_safety = res.get("safety_checks", {})
            self.vector_view.set_candidate_shape_preview(cand_sp)
            dev = res["max_deviation_mm"]
            dev_type = res.get("deviation_type", "sampled").upper()
            safety = res.get("safety_checks", {})
            is_top_err = safety.get("boundary_crossed") or safety.get("bridge_collapsed")

            if is_top_err:
                top_msg = "; ".join(safety.get("warnings", ["Topology violation"]))
                self.btn_apply_shape.setEnabled(False)
                self.lbl_shape_result.setText(
                    f"🚫 BLOCKED: Invalid Topology ({top_msg}).\n"
                    f"Candidate: {stype} | Measured Deviation: {dev:.3f} mm [{dev_type} METRIC, NOT GUARANTEED] | "
                    f"Nodes: {res['node_count_before']} → {res['node_count_after']}\n"
                    f"Boundary crossings and collapsed material cannot be overridden."
                )
                self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #ef4444; font-weight: bold;")
            else:
                self.btn_apply_shape.setEnabled(True)
                tol = self.spin_max_dev_tol.value()
                is_warn = dev > tol
                warn_txt = (
                    f"\n⚠️ REVIEW WARNING: Measured deviation ({dev:.3f} mm) exceeds review threshold ({tol:.2f} mm).\n"
                    f"Review warning threshold only, not a machining guarantee. Fewer nodes do not qualify shape."
                    if is_warn else ""
                )
                self.lbl_shape_result.setText(
                    f"Candidate: {stype} | Measured Deviation: {dev:.3f} mm [{dev_type} METRIC, NOT GUARANTEED] | "
                    f"Nodes: {res['node_count_before']} → {res['node_count_after']}{warn_txt}"
                )
                if is_warn:
                    self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #f59e0b; font-weight: bold;")
                else:
                    self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #a7f3d0;")
        except Exception as exc:
            self.lbl_shape_result.setText(f"Preview error: {exc}")
            self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #f87171;")

    def _on_cancel_clean_shape_preview(self) -> None:
        self._candidate_preview_sp = None
        self._last_candidate_deviation = None
        self._last_candidate_safety = None
        self.btn_apply_shape.setEnabled(True)
        self.vector_view.set_candidate_shape_preview(None)
        self.lbl_shape_result.setText("Preview cancelled.")
        self.lbl_shape_result.setStyleSheet("font-size: 11px; color: #94a3b8;")

    def _on_apply_clean_shape(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        stype = self.combo_clean_shape_type.currentText()
        params = {
            "width_mm": self.spin_cand_w.value(),
            "height_mm": self.spin_cand_h.value(),
            "diameter_mm": self.spin_cand_w.value(),
            "side_mm": self.spin_cand_w.value(),
            "rotation_deg": self.spin_cand_rot.value(),
            "corner_radius_mm": self.spin_cand_radius.value(),
            "dx_mm": self.spin_cand_dx.value(),
            "dy_mm": self.spin_cand_dy.value(),
        }
        tol = self.spin_max_dev_tol.value()
        self._sync_session_from_doc()
        try:
            prev = self._session.preview_clean_shape(rec.path_id, sp_idx, stype, params)
            dev = prev["max_deviation_mm"]
            safety = prev.get("safety_checks", {})
            if safety.get("boundary_crossed") or safety.get("bridge_collapsed"):
                reasons = "; ".join(safety.get("warnings", ["Invalid topology detected"]))
                QMessageBox.critical(
                    self,
                    "Invalid Topology Blocked",
                    f"Shape replacement cannot be applied:\n\n{reasons}\n\n"
                    f"Topology violations (boundary crossings and collapsed material) cannot be overridden.",
                )
                return

            if dev > tol:
                reply = QMessageBox.warning(
                    self,
                    "Review Threshold Warning",
                    f"Candidate {stype} has a measured deviation of {dev:.3f} mm [sampled],\n"
                    f"which exceeds the review threshold ({tol:.2f} mm).\n\n"
                    f"This is a review warning threshold, not a machining guarantee.\n"
                    f"Fewer nodes do not automatically accept the replacement.\n\n"
                    f"Do you want to proceed anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

            self._undo_stack.append(list(self._current_doc.paths))
            res = self._session.apply_clean_shape(rec.path_id, sp_idx, stype, params, force=True, max_deviation_tolerance_mm=tol)
            self._apply_paths(self._session.doc.paths, refresh_view=True)
            self._on_cancel_clean_shape_preview()
            self.statusBar().showMessage(f"Replaced contour #{sp_idx} with clean {stype} (deviation: {dev:.3f} mm [sampled]).")
        except Exception as exc:
            QMessageBox.critical(self, "Apply Shape Error", str(exc))

    def _on_simplify_selected_contour_mm(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        tol_mm = self.spin_shape_simp_tol_mm.value()
        self._sync_session_from_doc()
        res = self._session.cleanup_contour((0.0, 0.0), action="simplify", tolerance_mm=tol_mm, path_id=rec.path_id, subpath_index=sp_idx)
        self._undo_stack.append(list(self._current_doc.paths))
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage(f"Simplified contour #{sp_idx}: {res['nodes_before']} → {res['nodes_after']} nodes.")

    def _on_fit_true_circle_selected(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        if not (0 <= sp_idx < len(rec.subpaths)):
            return
        self._sync_session_from_doc()
        res = self._session.cleanup_contour((0.0, 0.0), action="replace_circle", tolerance_mm=0.5, path_id=rec.path_id, subpath_index=sp_idx)
        self._undo_stack.append(list(self._current_doc.paths))
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage(f"Replaced contour #{sp_idx} with true 4-node Bézier circle (Error: ±{res['max_deviation_mm']:.3f} mm).")

    def _on_check_cutter_clearance(self) -> None:
        if self._current_doc is None:
            self.txt_clearance_report.setText("No vector document loaded.")
            return
        text = self.combo_cutter_diam.currentText()
        diam = float(text.split()[0])
        self._sync_session_from_doc()
        res = self._session.check_cutter_clearance(cutter_diameter_mm=diam)
        self._current_doc.is_clearance_stale = False
        if hasattr(self, "lbl_clearance_stale_banner"):
            self.lbl_clearance_stale_banner.setVisible(False)
        total = res["total_openings_checked"]
        admitted = res.get("admitted_openings_count", total)
        suitable = res.get("suitable_single_cutter_count", res["clearance_pass_count"])
        branches = res.get("inaccessible_branch_openings_count", 0)
        corners = res.get("corner_residual_count", 0)
        min_admit = res.get("min_inscribed_diameter_mm", 0.0)
        grid_res = res.get("grid_resolution_mm_per_px", 0.075)
        meas_tol = res.get("measurement_tolerance_mm", 0.086)
        msg = (
            f"Entry Ø >= {diam:g} mm: {admitted}/{total} (min Ø{min_admit} mm) · Suitable alone: {suitable}/{total}\n"
            f"Narrow branches: {branches} opening(s) ({res.get('total_inaccessible_branch_area_mm2', 0)} mm²) · "
            f"Corner fillets: {corners} ({res.get('total_corner_residual_area_mm2', 0)} mm²) · "
            f"Grid {grid_res} mm/px (±{meas_tol} mm)"
        )
        self.txt_clearance_report.setText(msg)

        self.list_clearance_items.clear()
        flagged = res.get("flagged_openings", [])
        self.list_clearance_items.setVisible(bool(flagged))
        for it in flagged:
            if not it.get("admits_cutter", True):
                tag = "🛑 BLOCKED"
            elif it.get("clearance_status") == "disconnected_regions":
                tag = "✂️ DISCONN"
            elif it.get("clearance_status") == "inaccessible_narrow_branch":
                tag = "⚠️ BRANCH"
            else:
                tag = "◢ CORNER"
            item = QListWidgetItem(
                f"{tag} {it['stable_id']} ({it['layer_id']}) · Reach {it.get('reachable_clearing_pct', 100)}% · {it['reason']}"
            )
            item.setData(Qt.ItemDataRole.UserRole, (it["path_id"], int(it["subpath_index"])))
            self.list_clearance_items.addItem(item)

    def _on_clearance_item_clicked(self, item: QListWidgetItem) -> None:
        if self._current_doc is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        pid, sp_idx = payload
        p_idx = next((i for i, p in enumerate(self._current_doc.paths) if p.path_id == pid), 0)
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked():
            self.btn_toggle_3d.setChecked(False)
        self.vector_view.select_and_focus_subpath(p_idx, int(sp_idx))
        self._update_selected_contour_info()
        self.statusBar().showMessage(f"Focused {pid}#{sp_idx} on 2D canvas (press Shift+F to restore full view).")

    def _on_inspect_all_cutters(self) -> None:
        if self._current_doc is None:
            self.txt_clearance_report.setText("No vector document loaded.")
            return
        self._sync_session_from_doc()
        res = self._session.inspect_cutters()
        self._current_doc.is_clearance_stale = False
        if hasattr(self, "lbl_clearance_stale_banner"):
            self.lbl_clearance_stale_banner.setVisible(False)
        tools = res.get("candidate_tools_evaluated", [])
        g0 = tools[0] if tools else {}
        lines = [
            f"6-Cutter Inward-Offset Accessibility Audit [Grid {g0.get('grid_resolution_mm_per_px', 0.075)} mm/px, ±{g0.get('measurement_tolerance_mm', 0.086)} mm]:"
        ]
        for t in tools:
            nb = t.get("inaccessible_branch_openings_count", 0)
            br_str = f", ⚠️ {nb} narrow-branch ({t.get('total_inaccessible_branch_area_mm2', 0)} mm²)" if nb else ""
            reach_warn = f" [LOC {t['cutting_length_mm']}mm < {t['intended_depth_mm']}mm!]" if t.get("reach_depth_conflict") else ""
            lines.append(
                f" • {t['name']}: Enter {t.get('admitted_openings_count', 0)}/{t['total_openings_evaluated']}, "
                f"Suitable {t.get('suitable_openings_count', 0)}/{t['total_openings_evaluated']}"
                f"{br_str}, AvgReach {t.get('avg_reachable_clearing_pct', 100)}%, Fillet {t.get('total_corner_residual_area_mm2', 0)} mm²{reach_warn}"
            )
        self.txt_clearance_report.setText("\n".join(lines))

    def _on_apply_cross_size_choice(self, choice: str = "A") -> None:
        if self._current_doc is None:
            QMessageBox.information(self, "Cross Sizing", "Please open or trace a vector document first.")
            return
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.apply_cross_size_choice(choice.upper())
        self._current_doc = self._session.doc
        self._sync_all_views_from_project_model()
        nb = res["new_artwork_bounds"]
        self.statusBar().showMessage(
            f"Applied Proportional Size Choice {choice.upper()}: Artwork {nb['width_mm']:.1f} × {nb['height_mm']:.1f} mm | Canvas {self._current_doc.physical_width_mm:.1f} × {self._current_doc.physical_height_mm:.1f} mm"
        )

    def _setup_native_menu_bar(self) -> None:
        """Create standard macOS/desktop native top menu bar."""
        mb = self.menuBar()
        mb.clear()

        # ---------------------------------------------------------------------
        # 1. File Menu
        # ---------------------------------------------------------------------
        menu_file = mb.addMenu("&File")

        act_new = QAction("New Project...", self)
        act_new.setShortcut(QKeySequence.StandardKey.New)
        act_new.triggered.connect(self._on_new_project_clicked)
        menu_file.addAction(act_new)

        act_open = QAction("Open Project Archive (.cncvector)...", self)
        act_open.setShortcut(QKeySequence.StandardKey.Open)
        act_open.triggered.connect(self._on_open_project)
        menu_file.addAction(act_open)

        act_import = QAction("Import && Trace Artwork Into Project...", self)
        act_import.setShortcut(QKeySequence("Ctrl+I"))
        act_import.triggered.connect(self._on_import_into_clicked)
        menu_file.addAction(act_import)

        act_imp_relief = QAction("Import as Relief Source / Raster Only (No Tracing)...", self)
        act_imp_relief.triggered.connect(self._on_import_relief_source_clicked)
        menu_file.addAction(act_imp_relief)

        act_save = QAction("Save", self)
        act_save.setShortcut(QKeySequence.StandardKey.Save)
        act_save.triggered.connect(self._on_save_project)
        menu_file.addAction(act_save)

        act_save_as = QAction("Save Project As...", self)
        act_save_as.setShortcut(QKeySequence.StandardKey.SaveAs)
        act_save_as.triggered.connect(self._on_save_project_as)
        menu_file.addAction(act_save_as)

        self._act_autosave_settings = QAction("Auto-Save Settings...", self)
        self._act_autosave_settings.triggered.connect(self._on_autosave_settings_clicked)
        menu_file.addAction(self._act_autosave_settings)
        self._init_autosave()

        act_close = QAction("Close Project", self)
        act_close.setShortcut(QKeySequence("Ctrl+W"))
        act_close.triggered.connect(self._on_close_project)
        menu_file.addAction(act_close)

        menu_file.addSeparator()

        act_svg = QAction("Open SVG Vector File...", self)
        act_svg.triggered.connect(self._on_open_svg_clicked)
        menu_file.addAction(act_svg)

        act_dxf = QAction("Open DXF CAD File (mm)...", self)
        act_dxf.triggered.connect(self._on_open_dxf_clicked)
        menu_file.addAction(act_dxf)

        act_inspect_dxf = QAction("Inspect DXF (Read-Only)...", self)
        act_inspect_dxf.triggered.connect(lambda: self._workspace_redesign.open_dxf_inspector_dialog() if getattr(self, "_workspace_redesign", None) else None)
        menu_file.addAction(act_inspect_dxf)

        act_img = QAction("Open Raster Image as New Reference (Replaces Project)...", self)
        act_img.triggered.connect(self._on_open_clicked)
        menu_file.addAction(act_img)

        menu_file.addSeparator()

        menu_export = menu_file.addMenu("Export")
        menu_relief_exp = menu_export.addMenu("CNC Relief Model")
        act_rel_stl_solid = QAction("Binary STL — Closed Two-Sided Solid (mm)...", self)
        act_rel_stl_solid.triggered.connect(lambda: self._on_export_cnc_relief_stl("two_sided_solid"))
        menu_relief_exp.addAction(act_rel_stl_solid)
        act_rel_stl_front = QAction("Binary STL — Front Relief Slab Only (mm)...", self)
        act_rel_stl_front.triggered.connect(lambda: self._on_export_cnc_relief_stl("front_only_relief"))
        menu_relief_exp.addAction(act_rel_stl_front)
        act_rel_stl_back = QAction("Binary STL — Back Relief Slab Only (mm)...", self)
        act_rel_stl_back.triggered.connect(lambda: self._on_export_cnc_relief_stl("back_only_relief"))
        menu_relief_exp.addAction(act_rel_stl_back)
        menu_export.addSeparator()

        act_svg_exp = QAction("Clean SVG Vector...", self)
        act_svg_exp.triggered.connect(self._on_export_svg)
        menu_export.addAction(act_svg_exp)

        act_dxf_exp = QAction("DXF CAD (Millimetres)...", self)
        act_dxf_exp.triggered.connect(self._on_export_dxf)
        menu_export.addAction(act_dxf_exp)

        act_png_exp = QAction("PNG Preview...", self)
        act_png_exp.triggered.connect(self._on_export_png)
        menu_export.addAction(act_png_exp)

        act_pdf_exp = QAction("PDF Document...", self)
        act_pdf_exp.triggered.connect(self._on_export_pdf)
        menu_export.addAction(act_pdf_exp)

        act_eps_exp = QAction("EPS Vector...", self)
        act_eps_exp.triggered.connect(self._on_export_eps)
        menu_export.addAction(act_eps_exp)

        menu_export.addSeparator()
        act_m_3d_pdf = QAction("3D Client Presentation Sheet (.pdf)...", self)
        act_m_3d_pdf.triggered.connect(lambda: self._on_export_3d_presentation_sheet("pdf"))
        menu_export.addAction(act_m_3d_pdf)

        act_m_3d_dwg = QAction("3-View Dimensioned Shop Drawing (.pdf)...", self)
        act_m_3d_dwg.triggered.connect(self._on_export_3d_shop_drawing)
        menu_export.addAction(act_m_3d_dwg)

        act_m_3d_gif = QAction("360° Turntable Spin Animation (.gif)...", self)
        act_m_3d_gif.triggered.connect(self._on_export_3d_turntable_gif)
        menu_export.addAction(act_m_3d_gif)

        act_m_3d_stl = QAction("3D Carved Mesh Model (.stl)...", self)
        act_m_3d_stl.triggered.connect(self._on_export_3d_stl_mesh)
        menu_export.addAction(act_m_3d_stl)

        menu_export.addSeparator()
        act_eng_pkg = QAction("Engineering Handoff ZIP...", self)
        act_eng_pkg.triggered.connect(self._on_export_engineering_handoff)
        menu_export.addAction(act_eng_pkg)

        act_op_pkg = QAction("Operator USB Package...", self)
        act_op_pkg.triggered.connect(self._on_export_operator_package)
        menu_export.addAction(act_op_pkg)

        menu_file.addSeparator()

        act_batch = QAction("Batch Convert Folder...", self)
        act_batch.triggered.connect(self._on_batch_clicked)
        menu_file.addAction(act_batch)

        menu_file.addSeparator()

        act_quit = QAction("Quit CNC Vector Studio", self)
        act_quit.setShortcut(QKeySequence.StandardKey.Quit)
        act_quit.triggered.connect(self.close)
        menu_file.addAction(act_quit)

        # ---------------------------------------------------------------------
        # 2. Edit Menu
        # ---------------------------------------------------------------------
        menu_edit = mb.addMenu("&Edit")
        act_undo = QAction("Undo", self)
        act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        act_undo.triggered.connect(self._on_undo)
        menu_edit.addAction(act_undo)

        act_redo = QAction("Redo", self)
        act_redo.setShortcut(QKeySequence.StandardKey.Redo)
        act_redo.triggered.connect(self._on_redo)
        menu_edit.addAction(act_redo)

        menu_edit.addSeparator()

        act_del = QAction("Delete Selected Nodes / Path", self)
        act_del.setShortcut(QKeySequence.StandardKey.Delete)
        act_del.triggered.connect(self._on_delete_path)
        menu_edit.addAction(act_del)

        act_straight = QAction("Straighten Segment", self)
        act_straight.triggered.connect(self._on_straighten)
        menu_edit.addAction(act_straight)

        act_smooth = QAction("Smooth to Bézier Curve", self)
        act_smooth.triggered.connect(self._on_smooth)
        menu_edit.addAction(act_smooth)

        act_ah = QAction("Snap Horizontal (Same Y)", self)
        act_ah.triggered.connect(self._on_align_h)
        menu_edit.addAction(act_ah)

        act_av = QAction("Snap Vertical (Same X)", self)
        act_av.triggered.connect(self._on_align_v)
        menu_edit.addAction(act_av)

        menu_edit.addSeparator()

        act_revert = QAction("Revert to Raw Vectors", self)
        act_revert.triggered.connect(self._on_revert_raw)
        menu_edit.addAction(act_revert)

        act_clean = QAction("Regenerate Clean CNC Layer", self)
        act_clean.triggered.connect(self._on_generate_clean_layer)
        menu_edit.addAction(act_clean)

        # ---------------------------------------------------------------------
        # 3. View Menu
        # ---------------------------------------------------------------------
        menu_view = mb.addMenu("&View")

        menu_theme = menu_view.addMenu("Theme")
        for tid, tname in [
            ("light_cad", "Clean Light CAD"),
            ("dark_modern", "Dark Slate"),
            ("blueprint", "Engineering Blueprint"),
        ]:
            act_t = QAction(tname, self)
            act_t.triggered.connect(lambda checked=False, t_id=tid: self._apply_theme(t_id))
            menu_theme.addAction(act_t)

        menu_view.addSeparator()

        act_insp = QAction("Inspector Panel", self)
        act_insp.setShortcut(QKeySequence("Ctrl+B"))
        act_insp.triggered.connect(lambda: self.btn_toggle_sidebar.toggle())
        menu_view.addAction(act_insp)

        act_ai = QAction("AI Assistant Panel", self)
        act_ai.setShortcut(QKeySequence("Ctrl+J"))
        act_ai.triggered.connect(lambda: self.btn_gemini.toggle())
        menu_view.addAction(act_ai)

        act_reset_layout = QAction("Reset Workspace Layout", self)
        act_reset_layout.triggered.connect(self._on_reset_layout)
        menu_view.addAction(act_reset_layout)

        menu_view.addSeparator()

        act_fit_v = QAction("Fit View (Zoom)", self)
        act_fit_v.setShortcut(QKeySequence("Ctrl+0"))
        act_fit_v.triggered.connect(self._on_fit_views)
        menu_view.addAction(act_fit_v)

        act_fit_art = QAction("Fit Artwork to Canvas (Scale)", self)
        act_fit_art.setShortcut(QKeySequence("Ctrl+Shift+F"))
        act_fit_art.triggered.connect(self._on_fit_to_canvas)
        menu_view.addAction(act_fit_art)

        act_zin = QAction("Zoom In", self)
        act_zin.setShortcut(QKeySequence.StandardKey.ZoomIn)
        act_zin.triggered.connect(self._on_zoom_in)
        menu_view.addAction(act_zin)

        act_zout = QAction("Zoom Out", self)
        act_zout.setShortcut(QKeySequence.StandardKey.ZoomOut)
        act_zout.triggered.connect(self._on_zoom_out)
        menu_view.addAction(act_zout)

        menu_view.addSeparator()

        act_raster = QAction("Raster View Underlay", self)
        act_raster.setCheckable(True)
        act_raster.setChecked(False)
        act_raster.triggered.connect(lambda: self.btn_toggle_raster.toggle())
        menu_view.addAction(act_raster)

        act_reload = QAction("Reload Application", self)
        act_reload.setShortcut(QKeySequence("Ctrl+R"))
        act_reload.triggered.connect(self._on_reload_app)
        menu_view.addAction(act_reload)

        # ---------------------------------------------------------------------
        # 4. Geometry Menu
        # ---------------------------------------------------------------------
        menu_geom = mb.addMenu("&Geometry")
        act_sugg = QAction("Suggest Best Primitive Shape...", self)
        act_sugg.triggered.connect(self._on_suggest_shape_clicked)
        menu_geom.addAction(act_sugg)
        menu_geom.addSeparator()
        for s_title, s_id in [
            ("Circle (4-node Bézier)", "circle"),
            ("Ellipse (4-node Bézier)", "ellipse"),
            ("Rectangle (4 corner anchors)", "rectangle"),
            ("Rotated Rectangle (oriented OBB)", "rotated_rectangle"),
            ("Square (4 corner anchors)", "square"),
            ("Diamond / Rhombus", "diamond"),
            ("Rounded Rectangle", "rounded_rectangle"),
            ("Slot / Capsule", "slot"),
        ]:
            act = QAction(s_title, self)
            act.triggered.connect(lambda checked=False, sid=s_id: self.vector_view.convert_selected_to_shape(sid))
            menu_geom.addAction(act)

        menu_geom.addSeparator()
        menu_align = menu_geom.addMenu("Align Artwork")
        act_cen = QAction("Center on Canvas", self)
        act_cen.triggered.connect(lambda: self._on_align_artwork("center"))
        act_rcw = QAction("Rotate 90° Clockwise", self)
        act_rcw.triggered.connect(lambda: self._on_transform_rotate(90))
        act_rccw = QAction("Rotate 90° Counter-Clockwise", self)
        act_rccw.triggered.connect(lambda: self._on_transform_rotate(-90))
        act_fh = QAction("Flip Horizontal", self)
        act_fh.triggered.connect(lambda: self._on_transform_flip("h"))
        act_fv = QAction("Flip Vertical", self)
        act_fv.triggered.connect(lambda: self._on_transform_flip("v"))
        menu_align.addActions([act_cen, act_rcw, act_rccw, act_fh, act_fv])

        # ---------------------------------------------------------------------
        # 5. CAM Menu
        # ---------------------------------------------------------------------
        menu_cam = mb.addMenu("&CAM")
        act_regen = QAction("Regenerate All Toolpaths", self)
        act_regen.triggered.connect(self._on_generate_cam_toolpaths)
        menu_cam.addAction(act_regen)

        act_audit_cutters = QAction("Cutter Clearance & Reach Audit...", self)
        act_audit_cutters.triggered.connect(self._on_inspect_all_cutters)
        menu_cam.addAction(act_audit_cutters)

        act_bridges = QAction("Measure Retained Wood Bridges...", self)
        act_bridges.triggered.connect(self._on_measure_wood_bridges)
        menu_cam.addAction(act_bridges)

        menu_cam.addSeparator()
        menu_cam.addAction(act_op_pkg)
        menu_cam.addAction(act_eng_pkg)

        # ---------------------------------------------------------------------
        # 6. Help Menu
        # ---------------------------------------------------------------------
        menu_help = mb.addMenu("&Help")
        act_wf = QAction("🧭 Guided Production Workflow...", self)
        act_wf.triggered.connect(lambda: self._gemini_dock._on_show_workflow_dialog() if hasattr(self, "_gemini_dock") else None)
        menu_help.addAction(act_wf)

        act_mem = QAction("📋 Project Memory & Decisions...", self)
        act_mem.triggered.connect(lambda: self._gemini_dock._on_show_project_memory_dialog() if hasattr(self, "_gemini_dock") else None)
        menu_help.addAction(act_mem)

        act_web = QAction("🌐 Web Control Panel (8765)...", self)
        act_web.triggered.connect(self._on_open_web_panel)
        menu_help.addAction(act_web)

        menu_help.addSeparator()
        act_about = QAction("About CNC Vector Studio", self)
        def _show_about() -> None:
            from cnc_vector_studio import BUILD_ID, __version__ as APP_VERSION
            QMessageBox.about(
                self,
                "About CNC Vector Studio",
                f"<b>CNC Vector Studio v{APP_VERSION}</b><br>"
                f"<b>Build:</b> {BUILD_ID}<br>"
                f"<b>Session:</b> Desktop Session (Independent from Browser — use Save/Open .cncvector to transfer)<br>"
                f"<b>Executable:</b> <code>{sys.executable}</code><br><br>"
                "Professional dual-layer CNC vector preparation and machining studio."
            )
        act_about.triggered.connect(_show_about)
        menu_help.addAction(act_about)

    def _init_theme(self) -> None:
        saved_theme = str(self._settings.value("theme_id", "light_cad"))
        if saved_theme not in THEMES:
            saved_theme = "light_cad"
        self._apply_theme(saved_theme)

    def _apply_theme(self, theme_id: str) -> None:
        if theme_id not in THEMES:
            theme_id = "light_cad"
        self._current_theme_id = theme_id
        self._settings.setValue("theme_id", theme_id)

        # Apply QSS
        qss = generate_qss(theme_id)
        self.setStyleSheet(qss)

        # Update Vector canvas colors
        t = THEMES[theme_id]
        if hasattr(self, "vector_view"):
            self.vector_view.set_theme_colors(
                bg_color=t["bg_main"],
                sheet_color=t["canvas_sheet"],
                border_color=t["canvas_border"],
                cut_color=t["cut_color"],
                engrave_color=t["engrave_color"],
            )

        # Update toggle button
        if hasattr(self, "btn_theme_toggle"):
            if theme_id == "light_cad":
                self.btn_theme_toggle.setText("🌙 Dark Mode")
                self.btn_theme_toggle.setToolTip("Currently in Clean Light CAD mode. Click to toggle to Dark Slate.")
            else:
                self.btn_theme_toggle.setText("☀️ Light Mode")
                self.btn_theme_toggle.setToolTip(f"Currently in {t['name']}. Click to toggle to Clean Light CAD.")

        # Sync combo box without loop
        if hasattr(self, "combo_theme"):
            self.combo_theme.blockSignals(True)
            theme_keys = ["light_cad", "dark_modern", "blueprint"]
            if theme_id in theme_keys:
                self.combo_theme.setCurrentIndex(theme_keys.index(theme_id))
            self.combo_theme.blockSignals(False)

        self.statusBar().showMessage(f"Theme: {t['name']}")

    def _on_toggle_theme_mode(self) -> None:
        """1-click toggle between Clean Light CAD and Dark Slate."""
        if getattr(self, "_current_theme_id", "light_cad") == "light_cad":
            self._apply_theme("dark_modern")
        else:
            self._apply_theme("light_cad")

    def _on_theme_changed(self, idx: int) -> None:
        theme_keys = ["light_cad", "dark_modern", "blueprint"]
        key = theme_keys[idx] if idx < len(theme_keys) else "light_cad"
        self._apply_theme(key)

    def _on_simplify_bezier_curves(self) -> None:
        if self._current_doc is None:
            return
        tol = getattr(self, "spin_bezier_tol_mm", None)
        tol_val = tol.value() if tol else 0.15
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.simplify_bezier_subpath(path_index=0, subpath_index=0, tolerance_mm=tol_val)
        self._current_doc = self._session.doc
        self._apply_paths(self._session.doc.paths, refresh_view=True)
        self.statusBar().showMessage(
            f"Bézier Simplification: {res['original_node_count']} → {res['simplified_node_count']} nodes ({res['reduction_pct']:.1f}% reduction, locked {res['sharp_corners_preserved']} corners, deviation {res['measured_deviation_mm']:.3f} mm)."
        )

    def _on_measure_wood_bridges(self) -> None:
        if self._current_doc is None:
            self.txt_bridge_report.setText("No vector document loaded.")
            return
        min_bridge = self.spin_min_bridge_mm.value()
        self._sync_session_from_doc()
        res = self._session.measure_wood_bridges(min_acceptable_bridge_mm=min_bridge)
        total = res["total_bridges_checked"]
        narrow = res["narrow_bridge_count"]
        narrowest = res.get("narrowest_bridge_mm")
        msg = (
            f"Checked {total} bridge pairs (<35 mm on layer_cut).\n"
            f"Narrowest: {narrowest} mm ({narrow} < {min_bridge} mm warnings). Click below to focus:"
        )
        self.txt_bridge_report.setText(msg)
        self.list_bridge_items.clear()
        bridges = res.get("bridges", [])[:15]
        self.list_bridge_items.setVisible(bool(bridges))
        for b in bridges:
            warn = "⚠️" if b.get("is_narrow_warning") else "✓"
            b_lbl = "Outer (#0)" if b["opening_b_index"] == 0 else f"#{b['opening_b_index']}"
            pa = b.get("point_a_mm", [0.0, 0.0])
            pb = b.get("point_b_mm", [0.0, 0.0])
            item = QListWidgetItem(
                f"{warn} #{b['opening_a_index']} ↔ {b_lbl}: {b['bridge_width_mm']:.3f} mm at ({pa[0]:.1f}, {pa[1]:.1f}) mm"
            )
            item.setData(Qt.ItemDataRole.UserRole, (b.get("path_id", ""), int(b["opening_a_index"]), pa, pb))
            self.list_bridge_items.addItem(item)

    def _on_bridge_item_clicked(self, item: QListWidgetItem) -> None:
        if self._current_doc is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        pid, idx_a, pa, pb = payload
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked():
            self.btn_toggle_3d.setChecked(False)
        p_idx = next((i for i, p in enumerate(self._current_doc.paths) if p.path_id == pid), 0)
        self.vector_view.select_and_focus_subpath(p_idx, idx_a)
        self.vector_view.focus_mm_point_pair((float(pa[0]), float(pa[1])), (float(pb[0]), float(pb[1])))
        self._update_selected_contour_info()
        self.statusBar().showMessage(f"Focused retained wood bridge near Opening #{idx_a}.")

    def _on_crown_workflow(self, apply: bool) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        res = self._session.matching_crown_workflow(master_crown="top", apply=apply)
        if apply and self._session.doc:
            self._undo_stack.append(list(self._current_doc.paths))
            self._apply_paths(self._session.doc.paths, refresh_view=True)
            self.statusBar().showMessage(res.get("status", "Applied crown copies."))
        else:
            QMessageBox.information(self, "Matching Crown Workflow", res.get("status", "Crown preview complete.") + "\nLeft crown rotated -90°, right crown rotated +90° around attachment bases.")

    def _on_export_engineering_handoff(self) -> None:
        if self._current_doc is None:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Engineering Handoff ZIP (Owner/Design Review)",
            "Reinforced_Cross_Engineering_Handoff.zip",
            "ZIP Archives (*.zip)",
        )
        if not dest_str:
            return
        self._sync_session_from_doc()
        dest_p = Path(dest_str)
        res = self._session.create_engineering_handoff_zip(filename=dest_p.name, output_dir=dest_p.parent)
        if res.get("success"):
            QMessageBox.information(
                self,
                "Engineering Handoff ZIP Created",
                f"Successfully built Engineering Handoff package:\n{res['zip_path']}\n\nContents:\n• Verified DXF & SVG\n• Clean PNG Renderings\n• Full .cncvector Project Archive\n• Engineering Verification & Dimensions Report",
            )
            self.statusBar().showMessage(f"Created handoff ZIP: {dest_p.name}")

    def _on_export_operator_package(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        res = self._session.create_operator_handoff_package(operator_id="OP_LEAD_01", machine_id="shop_router_01")
        if res.get("success"):
            QMessageBox.information(
                self,
                "Operator USB Package Created",
                f"Successfully created isolated Operator Package:\n{res['filename']}\n\nContents:\n• Operator Tooling & Stock Setup Sheet\n• Package Manifest & Safety Checklist\n(Editable master vectors strictly excluded for operator security)",
            )
            self.statusBar().showMessage(f"Created Operator USB package: {res['filename']}")

    def _collect_ui_cam_settings(self) -> dict:
        stock_th = self.spin_cam_stock_thick.value() if hasattr(self, "spin_cam_stock_thick") else 24.0
        z_ref = "spoilboard" if hasattr(self, "combo_cam_zzero") and self.combo_cam_zzero.currentIndex() == 1 else "stock_top"
        safe_z = self.spin_cam_safe_z.value() if hasattr(self, "spin_cam_safe_z") else 10.0
        tabs_c = self.spin_cam_tabs.value() if hasattr(self, "spin_cam_tabs") else 8

        op1_tid = str(self.combo_op1_tool.currentData() or "T01_60V") if hasattr(self, "combo_op1_tool") else "T01_60V"
        op1_mode = str(self.combo_op1_mode.currentData() or "engrave_follow") if hasattr(self, "combo_op1_mode") else "engrave_follow"
        op1_depth = self.spin_op1_depth.value() if hasattr(self, "spin_op1_depth") else 1.5

        op2_tid = str(self.combo_op2_tool.currentData() or "T08_3175_LONG_EM") if hasattr(self, "combo_op2_tool") else "T08_3175_LONG_EM"
        op2_step = self.spin_op2_stepdown.value() if hasattr(self, "spin_op2_stepdown") else 3.0

        op3_tid = str(self.combo_op3_tool.currentData() or "T09_635_DOWNCUT_EM") if hasattr(self, "combo_op3_tool") else "T09_635_DOWNCUT_EM"
        op3_step = self.spin_op3_stepdown.value() if hasattr(self, "spin_op3_stepdown") else 3.5

        dialect_id = str(self.combo_cam_dialect.currentData() or "mach3") if hasattr(self, "combo_cam_dialect") else "mach3"
        ctrl_names = {
            "mach3": "Mach3 / RichAuto DSP",
            "mach4": "Mach4 CNC",
            "grbl": "GRBL v1.1 / Universal",
            "linuxcnc": "LinuxCNC",
            "masso": "Masso G3",
        }
        op1_title = (
            "1. Shallow Pocket Engraving (Blue Layer)"
            if op1_mode == "engrave_pocket"
            else "1. Shallow Outline Engraving (Blue Layer)"
        )

        existing_3d = {}
        if self._current_doc is not None and isinstance(getattr(self._current_doc, "cam_settings", None), dict):
            existing_3d = self._current_doc.cam_settings.get("preview_3d", {})
        if hasattr(self, "cam_3d_view"):
            existing_3d = self.cam_3d_view.get_appearance_dict()

        cost_cfg = {
            "currency": "USD" if (hasattr(self, "combo_cost_currency") and self.combo_cost_currency.currentIndex() == 1) else "ETB",
            "hourly_router_rate": self.spin_cost_hourly.value() if hasattr(self, "spin_cost_hourly") else 1500.0,
            "timber_cost": self.spin_cost_timber.value() if hasattr(self, "spin_cost_timber") else 4500.0,
            "finishing_cost": self.spin_cost_finish.value() if hasattr(self, "spin_cost_finish") else 800.0,
            "margin_pct": self.spin_cost_margin.value() if hasattr(self, "spin_cost_margin") else 35.0,
        }

        return {
            "stock_thickness_mm": stock_th,
            "z_zero_reference": z_ref,
            "safe_z_mm": safe_z,
            "tabs_count": tabs_c,
            "preview_3d": existing_3d,
            "cost_estimator": cost_cfg,
            "machine_profile": {
                "controller_type": ctrl_names.get(dialect_id, "Mach3 / RichAuto DSP"),
                "z_zero_reference": z_ref,
                "safe_z_clearance_mm": safe_z,
            },
            "operations": [
                {
                    "operation_id": "OP01_ENGRAVE",
                    "name": op1_title,
                    "enabled": True,
                    "operation_type": op1_mode,
                    "tool_id": op1_tid,
                    "target_depth_mm": op1_depth,
                    "stepdown_mm": max(0.5, op1_depth),
                    "stepover_mm": 0.6,
                    "tabs_enabled": False,
                    "layer_ids": ["layer_engrave", "engrave"],
                },
                {
                    "operation_id": "OP02_CUTOUTS",
                    "name": "2. Internal Openings Through-Cut",
                    "enabled": True,
                    "operation_type": "profile_inside",
                    "tool_id": op2_tid,
                    "target_depth_mm": stock_th,
                    "stepdown_mm": op2_step,
                    "tabs_enabled": False,
                    "through_cut_allowance_mm": 0.2,
                    "spoilboard_allowance_mm": 0.5,
                    "layer_ids": ["layer_cut", "cut"],
                },
                {
                    "operation_id": "OP03_PERIMETER",
                    "name": "3. Outer Perimeter Profile with Smart Tabs",
                    "enabled": True,
                    "operation_type": "profile_outside",
                    "tool_id": op3_tid,
                    "target_depth_mm": stock_th,
                    "stepdown_mm": op3_step,
                    "tabs_enabled": tabs_c > 0,
                    "tab_count": tabs_c,
                    "tab_width_mm": 8.0,
                    "tab_height_mm": 3.5,
                    "through_cut_allowance_mm": 0.2,
                    "spoilboard_allowance_mm": 0.5,
                    "layer_ids": ["layer_cut", "cut"],
                },
            ],
        }

    def _on_generate_cam_toolpaths(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        cam_settings = self._collect_ui_cam_settings()
        stock_th = cam_settings["stock_thickness_mm"]
        z_ref = cam_settings["z_zero_reference"]
        job = self._session.generate_cam_job(
            stock_thickness_mm=stock_th,
            cam_settings=cam_settings,
        )
        if hasattr(self, "lbl_cam_release_banner"):
            self.lbl_cam_release_banner.setText("State: TOOLPATHS GENERATED (Ready for Simulation)")
            self.lbl_cam_release_banner.setStyleSheet(
                "QLabel { background-color: #065f46; color: #6ee7b7; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 11px; }"
            )
        ops = job.get("operations", [])
        dur = job.get("total_machining_time_minutes", job.get("total_estimated_time_sec", 0.0) / 60.0)
        rep = [
            "=== CAM Toolpaths Generated ===",
            f"Operations Count: {len(ops)}",
            f"Estimated Cycle Time: {dur:.1f} minutes",
            f"Z-Zero Reference: {z_ref}",
            f"Stock Thickness: {stock_th:.1f} mm",
        ]
        tabs_overlay_px: list[tuple[float, float, float]] = []
        mm_per_px = max(1e-6, self._session.doc.mm_per_px if self._session.doc else 1.0)
        for op in ops:
            op_name = op.get("operation_name", op.get("name", op.get("op_id", "Operation")))
            tool_n = op.get("tool_name", f"Ø{op.get('tool_diameter_mm', 3.175)}mm")
            depth = op.get("target_depth_mm", op.get("depth_mm", 0.0))
            passes = op.get("pass_count", op.get("passes_count", op.get("passes", 1)))
            tabs = op.get("tabs_count", op.get("tabs", 0))
            rep.append(f"• {op_name}: {tool_n}, Depth -{depth}mm ({passes} pass(es), {tabs} tabs)")
            for t_info in op.get("tabs_placed", []):
                tabs_overlay_px.append(
                    (
                        float(t_info["x"]) / mm_per_px,
                        float(t_info["y"]) / mm_per_px,
                        float(t_info.get("width_mm", 8.0)) / mm_per_px,
                    )
                )
        if job.get("warnings"):
            rep.append("\nNotices:")
            for w in job["warnings"]:
                rep.append(f"  ⚠️ {w}")
        self.txt_cam_report.setPlainText("\n".join(rep))
        self._current_doc = self._session.doc
        if hasattr(self, "vector_view"):
            self.vector_view.set_cam_tabs_overlay(tabs_overlay_px)
        self._last_cam_cycle_minutes = float(dur)
        self._recompute_job_cost_ui()
        self._refresh_3d_preview_if_active()
        self._update_workspace_state()
        self.statusBar().showMessage(f"CAM toolpaths generated: {len(ops)} operations ({len(tabs_overlay_px)} smart perimeter tabs shown on canvas).")

    # ------------------------------------------------------------------
    # 3D CAM Model & Color Studio Handlers
    # ------------------------------------------------------------------
    def _refresh_3d_preview_if_active(self) -> None:
        if not hasattr(self, "cam_3d_view"):
            return
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked():
            cam_cfg = self._collect_ui_cam_settings()
            cam_job = getattr(self._session, "_cam_job", None)
            self.cam_3d_view.set_project_state(self._current_doc, cam_cfg, cam_job)

    def _set_active_viewport(self, mode: str) -> None:
        """Enforce strict mutual exclusion across 2D Vector Canvas, 3D CAM Preview, and Relief Clay View."""
        ws = getattr(self, "_workspace_redesign", None) or getattr(self, "_workspace_mgr", None)
        if mode == "relief_clay" and ws is not None and getattr(ws, "_active_view_mode", "") in ("assembly", "sculpt", "split"):
            return
        if mode == "vector":
            self._desktop_relief_view_mode = None
            if hasattr(self, "btn_toggle_3d"):
                self.btn_toggle_3d.blockSignals(True)
                self.btn_toggle_3d.setChecked(False)
                self.btn_toggle_3d.blockSignals(False)
            if hasattr(self, "cam_3d_toolbar"):
                self.cam_3d_toolbar.hide()
            if hasattr(self, "relief_measure_toolbar"):
                self.relief_measure_toolbar.hide()
            self._on_desktop_relief_measure_clear(silent=True)
            if hasattr(self, "btn_rview_exit"):
                self.btn_rview_exit.setVisible(False)
            if hasattr(self, "canvas_stack"):
                self.canvas_stack.setCurrentWidget(self.vector_view)
            self.cam_3d_view.hide()
            self.relief_clay_view.hide()
            self.vector_view.show()
        elif mode == "cam_3d":
            self._desktop_relief_view_mode = None
            if hasattr(self, "btn_toggle_3d"):
                self.btn_toggle_3d.blockSignals(True)
                self.btn_toggle_3d.setChecked(True)
                self.btn_toggle_3d.blockSignals(False)
            if hasattr(self, "btn_rview_exit"):
                self.btn_rview_exit.setVisible(False)
            if hasattr(self, "cam_3d_toolbar"):
                self.cam_3d_toolbar.show()
            if hasattr(self, "relief_measure_toolbar"):
                self.relief_measure_toolbar.hide()
            self._on_desktop_relief_measure_clear(silent=True)
            if hasattr(self, "canvas_stack"):
                self.canvas_stack.setCurrentWidget(self.cam_3d_view)
            self.vector_view.hide()
            self.relief_clay_view.hide()
            self.cam_3d_view.show()
        elif mode == "relief_clay":
            if hasattr(self, "btn_toggle_3d"):
                self.btn_toggle_3d.blockSignals(True)
                self.btn_toggle_3d.setChecked(False)
                self.btn_toggle_3d.blockSignals(False)
            if hasattr(self, "cam_3d_toolbar"):
                self.cam_3d_toolbar.hide()
            if hasattr(self, "relief_measure_toolbar"):
                self.relief_measure_toolbar.setVisible(
                    bool(getattr(self, "btn_studio_measure", None) and self.btn_studio_measure.isChecked())
                )
            if hasattr(self, "btn_rview_exit"):
                self.btn_rview_exit.setVisible(True)
            if hasattr(self, "canvas_stack"):
                self.canvas_stack.setCurrentWidget(self.relief_clay_view)
            self.vector_view.hide()
            self.cam_3d_view.hide()
            self.relief_clay_view.show()

    def _on_toggle_3d_preview(self, enabled: bool) -> None:
        if not hasattr(self, "cam_3d_view"):
            return
        if enabled:
            if hasattr(self, "btn_sculpt_mode") and self.btn_sculpt_mode.isChecked():
                self.btn_sculpt_mode.setChecked(False)
            self._set_active_viewport("cam_3d")
            cam_cfg = self._collect_ui_cam_settings()
            cam_job = getattr(self._session, "_cam_job", None)
            self.cam_3d_view.set_project_state(self._current_doc, cam_cfg, cam_job)
            saved_cam = getattr(self, "_saved_3d_cam_state", None)
            if saved_cam is not None and len(saved_cam) == 5:
                (
                    self.cam_3d_view.azimuth_deg,
                    self.cam_3d_view.elevation_deg,
                    self.cam_3d_view.zoom_factor,
                    self.cam_3d_view.pan_x_px,
                    self.cam_3d_view.pan_y_px,
                ) = saved_cam
                self._saved_3d_cam_state = None
                self.cam_3d_view.update()
            st_th = cam_cfg["stock_thickness_mm"]
            self.statusBar().showMessage(
                f"3D CAM Preview active — Board Depth: {st_th:.1f} mm ({st_th / 10.0:.2f} cm). Drag to rotate/tilt, scroll to zoom."
            )
        else:
            self.cam_3d_view.clear_cache_to_sleep()
            self._set_active_viewport("vector")
            self._update_workspace_state()
            self.statusBar().showMessage("Returned to 2D Vector Canvas (3D preview sleeping — 0 MB extra RAM).")

    def _on_cam_live_depth_changed(self, *_args) -> None:  # noqa: ANN002
        if hasattr(self, "spin_cam_stock_thick") and hasattr(self, "lbl_cam_thick_cm"):
            th = self.spin_cam_stock_thick.value()
            self.lbl_cam_thick_cm.setText(f"= {th / 10.0:.2f} cm")
            if self._current_doc is not None and not getattr(self, "_suppress_dim_signals", False):
                self._current_doc.stock_thickness_mm = th
                self._current_doc.is_toolpath_stale = True
                if hasattr(self, "spin_stock_thick"):
                    self.spin_stock_thick.blockSignals(True)
                    self.spin_stock_thick.setValue(th)
                    self.spin_stock_thick.blockSignals(False)
                if hasattr(self, "lbl_project_thick_cm"):
                    self.lbl_project_thick_cm.setText(f"= {th / 10.0:.2f} cm")
                self._update_workspace_state()
        if hasattr(self, "spin_op1_depth") and hasattr(self, "lbl_op1_depth_cm"):
            ed = self.spin_op1_depth.value()
            self.lbl_op1_depth_cm.setText(f"= {ed / 10.0:.2f} cm")
            if self._current_doc is not None:
                self._current_doc.is_toolpath_stale = True
        self._refresh_3d_preview_if_active()

    def _recompute_job_cost_ui(self, *_args) -> None:  # noqa: ANN002
        if not hasattr(self, "lbl_cost_summary"):
            return
        from cnc_vector_studio.domain.models import compute_job_cost_estimate

        cur = "USD" if self.combo_cost_currency.currentIndex() == 1 else "ETB"
        cyc_min = float(getattr(self, "_last_cam_cycle_minutes", 0.0) or 0.0)
        if cyc_min <= 0.0 and getattr(self._session, "_cam_job", None) is not None:
            cyc_min = float(self._session._cam_job.total_machining_time_minutes)
        est = compute_job_cost_estimate(
            cycle_time_minutes=cyc_min,
            hourly_router_rate=self.spin_cost_hourly.value(),
            timber_cost=self.spin_cost_timber.value(),
            finishing_cost=self.spin_cost_finish.value(),
            margin_pct=self.spin_cost_margin.value(),
            currency=cur,
        )
        self.lbl_cost_summary.setText(
            f"Cycle: {est['cycle_time_minutes']:.1f} min  ·  Router: {est['machining_cost']:,.0f} {cur}\n"
            f"Total Cost: {est['total_production_cost']:,.0f} {cur}  →  Suggested Price: {est['suggested_client_price']:,.0f} {cur}\n"
            f"(Est. Profit: {est['estimated_profit']:,.0f} {cur} · Private — excluded from Operator USB)"
        )
        if self._current_doc is not None and not getattr(self, "_suppress_dim_signals", False):
            if not isinstance(getattr(self._current_doc, "cam_settings", None), dict):
                self._current_doc.cam_settings = {}
            self._current_doc.cam_settings["cost_estimator"] = {
                "currency": cur,
                "hourly_router_rate": self.spin_cost_hourly.value(),
                "timber_cost": self.spin_cost_timber.value(),
                "finishing_cost": self.spin_cost_finish.value(),
                "margin_pct": self.spin_cost_margin.value(),
            }

    def _persist_3d_appearance_to_doc(self) -> None:
        if self._current_doc is None or not hasattr(self, "cam_3d_view"):
            return
        if not isinstance(getattr(self._current_doc, "cam_settings", None), dict):
            self._current_doc.cam_settings = {}
        self._current_doc.cam_settings["preview_3d"] = self.cam_3d_view.get_appearance_dict()

    def _restore_3d_appearance_from_doc(self) -> None:
        if self._current_doc is None or not hasattr(self, "cam_3d_view"):
            return
        cam_cfg = getattr(self._current_doc, "cam_settings", None)
        if isinstance(cam_cfg, dict) and isinstance(cam_cfg.get("cost_estimator"), dict):
            ce = cam_cfg["cost_estimator"]
            for w_spin, key in (
                (getattr(self, "spin_cost_hourly", None), "hourly_router_rate"),
                (getattr(self, "spin_cost_timber", None), "timber_cost"),
                (getattr(self, "spin_cost_finish", None), "finishing_cost"),
                (getattr(self, "spin_cost_margin", None), "margin_pct"),
            ):
                if w_spin is not None and key in ce:
                    w_spin.blockSignals(True)
                    w_spin.setValue(float(ce[key]))
                    w_spin.blockSignals(False)
            if hasattr(self, "combo_cost_currency") and "currency" in ce:
                self.combo_cost_currency.blockSignals(True)
                self.combo_cost_currency.setCurrentIndex(1 if str(ce["currency"]).upper() == "USD" else 0)
                self.combo_cost_currency.blockSignals(False)
        self._recompute_job_cost_ui()
        if not isinstance(cam_cfg, dict) or "preview_3d" not in cam_cfg:
            return
        p3d = cam_cfg["preview_3d"]
        if not isinstance(p3d, dict):
            return
        self.cam_3d_view.apply_appearance_dict(p3d)
        for combo, key in (
            (getattr(self, "combo_3d_wood", None), "wood_preset_id"),
            (getattr(self, "combo_3d_finish", None), "finish_preset_id"),
            (getattr(self, "combo_3d_fill", None), "engrave_fill_id"),
            (getattr(self, "combo_3d_backdrop", None), "backdrop_id"),
            (getattr(self, "combo_3d_stage", None), "sim_stage"),
        ):
            if combo is not None and key in p3d:
                idx = combo.findData(p3d[key])
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
        if hasattr(self, "chk_3d_remove_scrap") and "remove_scrap" in p3d:
            self.chk_3d_remove_scrap.blockSignals(True)
            self.chk_3d_remove_scrap.setChecked(bool(p3d["remove_scrap"]))
            self.chk_3d_remove_scrap.blockSignals(False)
        if hasattr(self, "chk_3d_clamps") and "show_clamps_and_datum" in p3d:
            self.chk_3d_clamps.blockSignals(True)
            self.chk_3d_clamps.setChecked(bool(p3d["show_clamps_and_datum"]))
            self.chk_3d_clamps.blockSignals(False)
        if hasattr(self, "combo_3d_zscale") and "depth_scale_factor" in p3d:
            idx_z = self.combo_3d_zscale.findData(float(p3d["depth_scale_factor"]))
            if idx_z >= 0:
                self.combo_3d_zscale.blockSignals(True)
                self.combo_3d_zscale.setCurrentIndex(idx_z)
                self.combo_3d_zscale.blockSignals(False)

    def _on_focus_shortcut(self, full_fit: bool = False) -> None:
        if hasattr(self, "btn_toggle_3d") and self.btn_toggle_3d.isChecked() and hasattr(self, "cam_3d_view"):
            self.cam_3d_view.focus_view(full_fit=full_fit)
            self.statusBar().showMessage("Fit full 3D model (Shift+F)." if full_fit else "Focused 3D view (F). Press Shift+F for full fit.", 4000)
            return
        focused_sel = self.vector_view.focus_selected_or_fit(full_fit=full_fit)
        if focused_sel:
            self.statusBar().showMessage("Focused camera on selected contour (F). Press Shift+F for full canvas.", 4000)
        else:
            self.statusBar().showMessage("Fit full canvas in window.", 4000)

    def _on_add_engraving_text(self) -> None:
        txt = self.txt_engrave_input.text().strip() if hasattr(self, "txt_engrave_input") else ""
        if not txt:
            QMessageBox.information(self, "Engraving Text", "Enter the text to engrave (Amharic/Ge'ez or English) first.")
            return
        if self._current_doc is None:
            self._session.new_project(project_name="Text Engraving Project", force=True)
            self._current_doc = self._session.doc
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        self._redo_stack.clear()
        place = str(self.combo_text_placement.currentData() or "pedestal")
        lid = str(self.combo_text_layer.currentData() or "layer_engrave")
        try:
            res = self._session.add_engraving_text(
                txt,
                font_family=self.combo_text_font.currentText(),
                height_mm=self.spin_text_height_mm.value(),
                bold=True,
                placement=place,
                center_x_mm=self.spin_text_x_mm.value() if place == "custom" else None,
                center_y_mm=self.spin_text_y_mm.value() if place == "custom" else None,
                layer_id=lid,
            )
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            ti = res.get("text_info", {})
            self.statusBar().showMessage(
                f"Added vector text '{txt}' ({ti.get('width_mm', 0):.1f} × {ti.get('height_mm', 0):.1f} mm, {ti.get('contour_count', 0)} contours) on {lid}."
            )
        except Exception as exc:
            QMessageBox.warning(self, "Text Vector Error", str(exc))

    def _on_3d_stage_changed(self, _idx: int) -> None:
        sid = str(self.combo_3d_stage.currentData() or "final")
        self.cam_3d_view.set_sim_stage(sid)
        self._persist_3d_appearance_to_doc()

    def _on_3d_clamps_toggled(self, checked: bool) -> None:
        self.cam_3d_view.set_show_clamps_and_datum(checked)
        self._persist_3d_appearance_to_doc()

    def _on_3d_spin_toggled(self, checked: bool) -> None:
        self.cam_3d_view.set_turntable_spin(checked)

    def _on_export_3d_shop_drawing(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "Shop Drawing PDF", "Import or trace artwork first.")
            return
        self.cam_3d_view.set_project_state(self._current_doc, self._collect_ui_cam_settings(), getattr(self._session, "_cam_job", None))
        proj_slug = (self._current_doc.project_name or "Cross").replace(" ", "_")
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export 3-View Dimensioned Engineering Shop Drawing (.pdf)",
            f"{proj_slug}_Shop_Drawing_Dimensioned.pdf",
            "PDF Document (*.pdf);;PNG Image (*.png)",
        )
        if not dest_str:
            return
        out_p = Path(dest_str)
        if out_p.suffix.lower() not in (".pdf", ".png"):
            out_p = out_p.with_suffix(".pdf")
        self.cam_3d_view.export_shop_drawing_pdf(out_p)
        self._exported_current = True
        self.statusBar().showMessage(f"Exported 3-View Dimensioned Shop Drawing: {out_p.name}")

    def _on_export_3d_turntable_gif(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "360° Turntable GIF", "Import or trace artwork first.")
            return
        self.cam_3d_view.set_project_state(self._current_doc, self._collect_ui_cam_settings(), getattr(self._session, "_cam_job", None))
        proj_slug = (self._current_doc.project_name or "Cross").replace(" ", "_")
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export 360° Turntable Spin Animation (.gif)",
            f"{proj_slug}_360_Turntable.gif",
            "Animated GIF (*.gif)",
        )
        if not dest_str:
            return
        out_p = Path(dest_str)
        if out_p.suffix.lower() != ".gif":
            out_p = out_p.with_suffix(".gif")
        self.statusBar().showMessage("Rendering 360° turntable GIF frames...")
        QApplication.processEvents()
        self.cam_3d_view.export_turntable_gif(out_p)
        self._exported_current = True
        self.statusBar().showMessage(f"Exported 360° Turntable GIF: {out_p.name}")

    def _on_3d_wood_changed(self, _idx: int) -> None:
        pid = str(self.combo_3d_wood.currentData() or "wanza")
        if pid == "custom":
            self._on_pick_custom_wood_color()
        else:
            self.cam_3d_view.set_wood_preset(pid)
            self._persist_3d_appearance_to_doc()

    def _on_3d_finish_changed(self, _idx: int) -> None:
        fid = str(self.combo_3d_finish.currentData() or "satin_varnish")
        self.cam_3d_view.set_finish_preset(fid)
        self._persist_3d_appearance_to_doc()

    def _on_3d_backdrop_changed(self, _idx: int) -> None:
        bid = str(self.combo_3d_backdrop.currentData() or "dark_studio")
        self.cam_3d_view.set_backdrop(bid)
        self._persist_3d_appearance_to_doc()

    def _on_3d_remove_scrap_toggled(self, checked: bool) -> None:
        self.cam_3d_view.set_remove_scrap(checked)
        self._persist_3d_appearance_to_doc()

    def _on_3d_zscale_changed(self, _idx: int) -> None:
        self.cam_3d_view.set_depth_scale(float(self.combo_3d_zscale.currentData() or 1.0))
        self._persist_3d_appearance_to_doc()

    def _on_pick_custom_wood_color(self) -> None:
        r, g, b = self.cam_3d_view.custom_wood_rgb
        col = QColorDialog.getColor(QColor(r, g, b), self, "Select Custom Board / Wood Color")
        if col.isValid():
            rgb = (col.red(), col.green(), col.blue())
            idx = self.combo_3d_wood.findData("custom")
            if idx >= 0:
                self.combo_3d_wood.blockSignals(True)
                self.combo_3d_wood.setCurrentIndex(idx)
                self.combo_3d_wood.blockSignals(False)
            self.cam_3d_view.set_wood_preset("custom", custom_rgb=rgb)
            self._persist_3d_appearance_to_doc()

    def _on_3d_fill_changed(self, _idx: int) -> None:
        fid = str(self.combo_3d_fill.currentData() or "natural")
        if fid == "custom":
            self._on_pick_custom_fill_color()
        else:
            self.cam_3d_view.set_engrave_fill(fid)
            self._persist_3d_appearance_to_doc()

    def _on_pick_custom_fill_color(self) -> None:
        r, g, b = self.cam_3d_view.custom_engrave_rgb
        col = QColorDialog.getColor(QColor(r, g, b), self, "Select Custom Engraved Paint / Epoxy Fill Color")
        if col.isValid():
            rgb = (col.red(), col.green(), col.blue())
            idx = self.combo_3d_fill.findData("custom")
            if idx >= 0:
                self.combo_3d_fill.blockSignals(True)
                self.combo_3d_fill.setCurrentIndex(idx)
                self.combo_3d_fill.blockSignals(False)
            self.cam_3d_view.set_engrave_fill("custom", custom_rgb=rgb)
            self._persist_3d_appearance_to_doc()

    def _on_3d_toolpaths_toggled(self, checked: bool) -> None:
        if checked and self._current_doc is not None and getattr(self._session, "_cam_job", None) is None:
            self._on_generate_cam_toolpaths()
        self.cam_3d_view.set_show_toolpaths(checked)

    def _on_save_3d_snapshot(self) -> None:
        if self._current_doc is None:
            return
        self.cam_3d_view.set_project_state(self._current_doc, self._collect_ui_cam_settings(), getattr(self._session, "_cam_job", None))
        out_p = self.cam_3d_view.save_snapshot_dialog()
        if out_p is not None:
            self._exported_current = True
            self.statusBar().showMessage(f"Saved 3D polished preview image: {out_p.name}")

    def _on_export_3d_presentation_sheet(self, fmt: str = "pdf") -> None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "3D Presentation Sheet", "Import or trace artwork first.")
            return
        self.cam_3d_view.set_project_state(self._current_doc, self._collect_ui_cam_settings(), getattr(self._session, "_cam_job", None))
        proj_slug = (self._current_doc.project_name or "Cross").replace(" ", "_")
        ext = "pdf" if fmt == "pdf" else "png"
        filt = "PDF Document (*.pdf)" if fmt == "pdf" else "PNG Image (*.png)"
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export 3D Client Presentation & Finish Sheet",
            f"{proj_slug}_3D_Presentation_Sheet.{ext}",
            filt,
        )
        if not dest_str:
            return
        out_p = Path(dest_str)
        if out_p.suffix.lower() != f".{ext}":
            out_p = out_p.with_suffix(f".{ext}")
        self.cam_3d_view.export_presentation_sheet(out_p)
        self._exported_current = True
        self.statusBar().showMessage(f"Exported 3D Client Presentation Sheet: {out_p.name}")

    def _on_export_3d_stl_mesh(self) -> None:
        self._on_export_cnc_relief_stl("two_sided_solid")

    def _build_relief_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)

        notice = QLabel(
            "<b>🧊 Two-Sided CNC Relief Workspace (mm):</b> Offline physical geometry independent of CAM toolpaths, wood finish, or camera zoom."
        )
        notice.setWordWrap(True)
        notice.setStyleSheet(
            "background-color: #eff6ff; color: #1e3a8a; border: 1px solid #3b82f6; border-radius: 6px; padding: 6px; font-size: 11px;"
        )
        layout.addWidget(notice)

        # 1. Master Asset & Explicit Part Scale Resolution
        grp_scale = QGroupBox("1. Part Scale & Examples")
        sc_lay = QVBoxLayout(grp_scale)
        sc_lay.setSpacing(5)

        ex_row = QHBoxLayout()
        self.btn_rel_examples = QPushButton("Examples ▾")
        self.btn_rel_examples.setStyleSheet("font-size: 11px; padding: 4px 8px;")
        ex_menu = QMenu(self)
        act_ex_r01 = QAction("Load MASTER R01 Working Copy (Untouched)", self)
        act_ex_r01.triggered.connect(self._on_load_r01_master_working_copy)
        act_ex_m2 = QAction("Load R01 Milestone 2 Ornaments (550×900 mm)", self)
        act_ex_m2.triggered.connect(self._on_load_desktop_r01_m2_ornaments)
        ex_menu.addAction(act_ex_r01)
        ex_menu.addAction(act_ex_m2)
        self.btn_rel_examples.setMenu(ex_menu)
        # Keep hidden legacy references for any automated scripts
        self.btn_rel_load_r01 = QPushButton("Load MASTER R01 Working Copy (Untouched)")
        self.btn_rel_load_r01.clicked.connect(self._on_load_r01_master_working_copy)
        self.btn_rel_load_m2 = QPushButton("Load R01 Milestone 2 Ornaments (550×900 mm)")
        self.btn_rel_load_m2.clicked.connect(self._on_load_desktop_r01_m2_ornaments)
        ex_row.addWidget(self.btn_rel_examples)
        ex_row.addStretch(1)
        sc_lay.addLayout(ex_row)

        self.lbl_rel_part_bounds = QLabel("Finished Part: —")
        self.lbl_rel_part_bounds.setStyleSheet("font-weight: bold; color: #059669;")
        self.lbl_rel_canvas_bounds = QLabel("Canvas Sheet: —")
        self.lbl_rel_stock_bounds = QLabel("Timber Blank: —")
        self.lbl_rel_scale_status = QLabel("Scale Decision: —")
        self.lbl_rel_scale_status.setWordWrap(True)
        self.lbl_rel_scale_status.setStyleSheet("color: #64748b; font-size: 11px;")
        sc_lay.addWidget(self.lbl_rel_part_bounds)
        sc_lay.addWidget(self.lbl_rel_canvas_bounds)
        sc_lay.addWidget(self.lbl_rel_stock_bounds)
        sc_lay.addWidget(self.lbl_rel_scale_status)

        self.btn_rel_scale_h900 = QPushButton("Option 1A: Preserve Proportions (H = 900 mm)")
        self.btn_rel_scale_h900.clicked.connect(lambda: self._on_apply_desktop_part_scale("preserve_proportions_height_900"))
        self.btn_rel_scale_fit = QPushButton("Option 1B: Preserve Proportions (Fit ≤ 550×900 mm)")
        self.btn_rel_scale_fit.clicked.connect(lambda: self._on_apply_desktop_part_scale("preserve_proportions_fit_550x900"))
        self.btn_rel_scale_exact = QPushButton("Option 2: Exact 550.0 × 900.0 mm Envelope")
        self.btn_rel_scale_exact.clicked.connect(lambda: self._on_apply_desktop_part_scale("exact_550x900"))
        for sb_btn in (self.btn_rel_scale_h900, self.btn_rel_scale_fit, self.btn_rel_scale_exact):
            sb_btn.setStyleSheet("font-size: 11px; padding: 4px 6px; text-align: left;")
            sc_lay.addWidget(sb_btn)
        layout.addWidget(grp_scale)

        # 2. Clay Inspection Views (Wood Finish OFF) — 2 rows so Solid 3D is never clipped at narrow Inspector widths
        grp_views = QGroupBox("2. Clay Inspection Views (Wood Finish OFF)")
        vw_lay = QVBoxLayout(grp_views)
        vw_row1 = QHBoxLayout()
        vw_row1.setSpacing(4)
        vw_row2 = QHBoxLayout()
        vw_row2.setSpacing(4)
        self.btn_rview_front = QPushButton("Front")
        self.btn_rview_front.clicked.connect(lambda: self._on_desktop_select_face_view("front"))
        self.btn_rview_back = QPushButton("Back")
        self.btn_rview_back.clicked.connect(lambda: self._on_desktop_select_face_view("back"))
        self.btn_rview_flip = QPushButton("🔄 Flip")
        self.btn_rview_flip.setToolTip("Flip workpiece between Front and Back face across the active flip axis")
        self.btn_rview_flip.clicked.connect(self._on_desktop_flip_face)
        self.btn_rview_sec = QPushButton("Section")
        self.btn_rview_sec.clicked.connect(lambda: self._set_desktop_relief_clay_view("section"))
        self.btn_rview_solid = QPushButton("🧊 Solid 3D")
        self.btn_rview_solid.clicked.connect(lambda: self._set_desktop_relief_clay_view("finished_solid"))
        for b in (self.btn_rview_front, self.btn_rview_back, self.btn_rview_flip):
            b.setStyleSheet("font-size: 11px; padding: 4px 4px;")
            vw_row1.addWidget(b)
        self.btn_rview_sec.setStyleSheet("font-size: 11px; padding: 5px 6px;")
        self.btn_rview_solid.setStyleSheet("font-size: 11px; padding: 5px 6px;")
        vw_row2.addWidget(self.btn_rview_sec)
        vw_row2.addWidget(self.btn_rview_solid)
        vw_lay.addLayout(vw_row1)
        vw_lay.addLayout(vw_row2)

        # Photo <-> Relief opacity slider for instant Front alignment check
        ph_ov_row = QHBoxLayout()
        ph_ov_row.addWidget(QLabel("Photo Overlay:"))
        self.slider_rel_photo_op = QSlider(Qt.Orientation.Horizontal)
        self.slider_rel_photo_op.setRange(0, 100)
        self.slider_rel_photo_op.setValue(0)
        self.slider_rel_photo_op.setToolTip("Blend original photo over Front clay relief to verify alignment by eye")
        self.lbl_rel_photo_op = QLabel("0%")
        self.slider_rel_photo_op.valueChanged.connect(self._on_desktop_photo_overlay_changed)
        ph_ov_row.addWidget(self.slider_rel_photo_op, 1)
        ph_ov_row.addWidget(self.lbl_rel_photo_op)
        vw_lay.addLayout(ph_ov_row)

        # Tighten Shadow Outline (Preview / Apply / Undo) for existing projects
        sh_row = QHBoxLayout()
        sh_row.addWidget(QLabel("Shadow Rim:"))
        self.btn_rel_shadow_prev = QPushButton("Preview")
        self.btn_rel_shadow_prev.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_rel_shadow_prev.clicked.connect(lambda: self._on_desktop_tighten_shadow_outline("preview"))
        self.btn_rel_shadow_apply = QPushButton("Apply")
        self.btn_rel_shadow_apply.setStyleSheet("font-size: 10px; padding: 3px 6px; background-color: #0284c7; color: #fff;")
        self.btn_rel_shadow_apply.clicked.connect(lambda: self._on_desktop_tighten_shadow_outline("apply"))
        self.btn_rel_shadow_undo = QPushButton("Undo")
        self.btn_rel_shadow_undo.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_rel_shadow_undo.clicked.connect(lambda: self._on_desktop_tighten_shadow_outline("undo"))
        sh_row.addWidget(self.btn_rel_shadow_prev)
        sh_row.addWidget(self.btn_rel_shadow_apply)
        sh_row.addWidget(self.btn_rel_shadow_undo)
        vw_lay.addLayout(sh_row)

        # Auto Edge & Node Cleanup one-glance review (Before / After / Keep Orig / Undo)
        cl_row = QHBoxLayout()
        cl_row.addWidget(QLabel("Auto Cleanup:"))
        self.btn_rel_cl_before = QPushButton("Before")
        self.btn_rel_cl_before.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        self.btn_rel_cl_before.clicked.connect(lambda: self._on_desktop_cleanup_review("before"))
        self.btn_rel_cl_after = QPushButton("After")
        self.btn_rel_cl_after.setStyleSheet("font-size: 10px; padding: 3px 5px; background-color: #059669; color: #fff;")
        self.btn_rel_cl_after.clicked.connect(lambda: self._on_desktop_cleanup_review("after"))
        self.btn_rel_cl_keep = QPushButton("Keep Orig")
        self.btn_rel_cl_keep.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        self.btn_rel_cl_keep.clicked.connect(lambda: self._on_desktop_cleanup_review("keep_original"))
        self.btn_rel_cl_undo = QPushButton("Undo")
        self.btn_rel_cl_undo.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        self.btn_rel_cl_undo.clicked.connect(lambda: self._on_desktop_cleanup_review("undo"))
        cl_row.addWidget(self.btn_rel_cl_before)
        cl_row.addWidget(self.btn_rel_cl_after)
        cl_row.addWidget(self.btn_rel_cl_keep)
        cl_row.addWidget(self.btn_rel_cl_undo)
        vw_lay.addLayout(cl_row)
        self.lbl_rel_cleanup_summary = QLabel("Auto Cleanup: Ready on raster import")
        self.lbl_rel_cleanup_summary.setWordWrap(True)
        self.lbl_rel_cleanup_summary.setStyleSheet("font-size: 10px; color: #475569;")
        vw_lay.addWidget(self.lbl_rel_cleanup_summary)

        # --- Review Artwork, Review Depth, Click-to-Shape, Measure, Flip & Export Audit Studio ---
        art_chk_row = QHBoxLayout()
        for lbl, act_fn in (
            ("Check Artwork", lambda: self._on_desktop_review_tool("check_artwork")),
            ("Repair", lambda: self._on_desktop_review_tool("repair_artwork")),
            ("Centerlines (STL Groove)", lambda: self._on_desktop_review_tool("centerlines")),
            ("Depth Map", lambda: self._on_desktop_review_tool("depth_map")),
        ):
            b = QPushButton(lbl)
            b.setStyleSheet("font-size: 10px; padding: 3px 5px;")
            b.clicked.connect(act_fn)
            art_chk_row.addWidget(b)
        vw_lay.addLayout(art_chk_row)

        def _add_depth_slider(label: str, lo: int, hi: int, val: int) -> QSlider:
            r = QHBoxLayout()
            r.addWidget(QLabel(label))
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(val)
            sl.sliderReleased.connect(self._on_desktop_depth_controls_changed)
            r.addWidget(sl, 1)
            vw_lay.addLayout(r)
            return sl

        self.sl_rel_ov_form = _add_depth_slider("Overall Form:", 30, 220, 100)
        self.sl_rel_fn_det = _add_depth_slider("Fine Detail:", 0, 220, 100)
        self.sl_rel_midtone = _add_depth_slider("Midtones:", 45, 200, 100)
        self.sl_rel_smooth = _add_depth_slider("Smooth (Safe):", 0, 100, 0)

        dc_btn_row = QHBoxLayout()
        btn_hold = QPushButton("Hold Before")
        btn_hold.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_hold.pressed.connect(lambda: self._on_desktop_hold_before(True))
        btn_hold.released.connect(lambda: self._on_desktop_hold_before(False))
        btn_prot = QPushButton("Protect Area")
        btn_prot.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_prot.clicked.connect(lambda: self._on_desktop_review_tool("protect_area"))
        btn_rst_d = QPushButton("Reset Depth")
        btn_rst_d.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_rst_d.clicked.connect(lambda: self._on_desktop_review_tool("reset_depth"))
        dc_btn_row.addWidget(btn_hold)
        dc_btn_row.addWidget(btn_prot)
        dc_btn_row.addWidget(btn_rst_d)
        vw_lay.addLayout(dc_btn_row)

        sh_band_row = QHBoxLayout()
        self.combo_rel_shape_prof = QComboBox()
        for lbl, key in (("Rounded", "rounded"), ("Beveled", "beveled"), ("Flat", "flat"), ("Recessed", "recessed"), ("Through-Hole", "through_hole")):
            self.combo_rel_shape_prof.addItem(lbl, key)
        self.spin_rel_shape_rise = QDoubleSpinBox()
        self.spin_rel_shape_rise.setRange(-8.0, 12.0)
        self.spin_rel_shape_rise.setValue(2.0)
        self.spin_rel_shape_rise.setSuffix(" mm")
        self.chk_rel_shape_taper = QCheckBox("Taper")
        btn_shape_apply = QPushButton("Shape")
        btn_shape_apply.setStyleSheet("font-size: 10px; padding: 3px 6px; background-color: #0284c7; color: #fff;")
        btn_shape_apply.clicked.connect(lambda: self._on_desktop_review_tool("apply_shape"))
        sh_band_row.addWidget(self.combo_rel_shape_prof)
        sh_band_row.addWidget(self.spin_rel_shape_rise)
        sh_band_row.addWidget(self.chk_rel_shape_taper)
        sh_band_row.addWidget(btn_shape_apply)
        vw_lay.addLayout(sh_band_row)

        aud_row = QHBoxLayout()
        for lbl, key in (
            ("Measure", "measure"),
            ("Check Flip", "check_flip"),
            ("16-bit Map", "export_heightmap16"),
            ("Audit STL Diff", "audit_stl"),
        ):
            b = QPushButton(lbl)
            b.setStyleSheet("font-size: 10px; padding: 3px 5px;")
            b.clicked.connect(lambda _=False, k=key: self._on_desktop_review_tool(k))
            aud_row.addWidget(b)
        vw_lay.addLayout(aud_row)

        # --- Model-Geometry Measurement Mode & Numbered 25-Hole Selector ---
        meas_row = QHBoxLayout()
        meas_row.setSpacing(4)
        meas_row.addWidget(QLabel("📏 Measure:"))
        self.combo_rel_measure_mode = QComboBox()
        self.combo_rel_measure_mode.setStyleSheet("font-size: 10px;")
        self.combo_rel_measure_mode.addItem("Off (Orbit)", "orbit")
        self.combo_rel_measure_mode.addItem("3D Point (X/Y/Z/Web)", "measure_point")
        self.combo_rel_measure_mode.addItem("2-Point Distance (mm)", "measure_span")
        self.combo_rel_measure_mode.addItem("Click Contour / Hole", "measure_hole")
        self.combo_rel_measure_mode.currentIndexChanged.connect(self._on_desktop_relief_measure_mode_changed)
        meas_row.addWidget(self.combo_rel_measure_mode, 1)
        self.btn_rel_measure_clear = QPushButton("Clear")
        self.btn_rel_measure_clear.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_rel_measure_clear.clicked.connect(self._on_desktop_relief_measure_clear)
        meas_row.addWidget(self.btn_rel_measure_clear)
        vw_lay.addLayout(meas_row)

        hole_row = QHBoxLayout()
        hole_row.setSpacing(4)
        hole_row.addWidget(QLabel("Through-Hole:"))
        self.combo_rel_hole_select = QComboBox()
        self.combo_rel_hole_select.setStyleSheet("font-size: 10px;")
        self.combo_rel_hole_select.addItem("— Through-Holes (0) —", -1)
        self.combo_rel_hole_select.currentIndexChanged.connect(self._on_desktop_relief_hole_selected)
        hole_row.addWidget(self.combo_rel_hole_select, 1)
        vw_lay.addLayout(hole_row)

        self.lbl_rel_review_status = QLabel("Review Studio: Ready")
        self.lbl_rel_review_status.setWordWrap(True)
        self.lbl_rel_review_status.setStyleSheet("font-size: 10px; color: #334155;")
        vw_lay.addWidget(self.lbl_rel_review_status)

        # --- Pro Depth Map Studio (16-bit Poisson / Optional Local Depth Anything V2 ONNX) ---
        self._pro_depth_box = QGroupBox("Pro Depth Map Studio (16-bit)")
        self._pro_depth_box.setStyleSheet(
            "QGroupBox { font-weight: bold; font-size: 11px; border: 1px solid #93c5fd; "
            "border-radius: 6px; margin-top: 8px; padding-top: 10px; background: #f8fafc; }"
        )
        pd_lay = QVBoxLayout(self._pro_depth_box)
        pd_lay.setSpacing(4)

        pd_top = QHBoxLayout()
        pd_top.addWidget(QLabel("Face:"))
        self.combo_pd_face = QComboBox()
        self.combo_pd_face.addItems(["Front", "Back"])
        self.combo_pd_face.setStyleSheet("font-size: 10px;")
        pd_top.addWidget(self.combo_pd_face)
        pd_top.addWidget(QLabel("Engine:"))
        self.combo_pd_engine = QComboBox()
        self.combo_pd_engine.addItems(["Offline Poisson+Shading", "Local Depth Anything V2 (Opt-In)"])
        self.combo_pd_engine.setStyleSheet("font-size: 10px;")
        pd_top.addWidget(self.combo_pd_engine, 1)
        pd_lay.addLayout(pd_top)

        pd_onnx_row = QHBoxLayout()
        self.btn_pd_onnx = QPushButton("Load / Download ONNX (Opt-In)...")
        self.btn_pd_onnx.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_pd_onnx.clicked.connect(self._on_pro_depth_onnx_opt_in)
        self.lbl_pd_onnx = QLabel("Offline Ready (AI ONNX optional)")
        self.lbl_pd_onnx.setStyleSheet("font-size: 9px; color: #475569; font-weight: normal;")
        pd_onnx_row.addWidget(self.btn_pd_onnx)
        pd_onnx_row.addWidget(self.lbl_pd_onnx, 1)
        pd_lay.addLayout(pd_onnx_row)

        pd_depth_row = QHBoxLayout()
        pd_depth_row.addWidget(QLabel("Relief Depth:"))
        self.spin_pd_depth_mm = QDoubleSpinBox()
        self.spin_pd_depth_mm.setRange(0.5, 16.0)
        self.spin_pd_depth_mm.setSingleStep(0.5)
        self.spin_pd_depth_mm.setValue(4.0)
        self.spin_pd_depth_mm.setSuffix(" mm")
        pd_depth_row.addWidget(self.spin_pd_depth_mm)
        pd_depth_row.addWidget(QLabel("Max Slope:"))
        self.spin_pd_slope = QDoubleSpinBox()
        self.spin_pd_slope.setRange(40.0, 88.0)
        self.spin_pd_slope.setSingleStep(2.0)
        self.spin_pd_slope.setValue(72.0)
        self.spin_pd_slope.setSuffix("°")
        pd_depth_row.addWidget(self.spin_pd_slope)
        self.chk_pd_invert = QCheckBox("Invert entire relief (preview until Apply)")
        self.chk_pd_invert.setStyleSheet("font-size: 10px; font-weight: normal;")
        self.chk_pd_invert.setToolTip(
            "Reverses ALL highs and lows across the entire image within 0–max depth (global effect).\n"
            "Changes ONLY the pending preview until you click Apply."
        )
        self.chk_pd_invert.toggled.connect(
            lambda _c: self._on_pro_depth_preview() if getattr(self, "_pro_depth_preview_active", False) else None
        )
        pd_depth_row.addWidget(self.chk_pd_invert)
        pd_lay.addLayout(pd_depth_row)

        def _add_pd_slider(title: str, lo: int, hi: int, val: int) -> QSlider:
            r = QHBoxLayout()
            l_t = QLabel(title)
            l_t.setStyleSheet("font-size: 10px; font-weight: normal; min-width: 78px;")
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(val)
            l_v = QLabel(f"{val}")
            l_v.setStyleSheet("font-size: 10px; font-weight: normal; min-width: 28px;")
            sl.valueChanged.connect(lambda v, lv=l_v: lv.setText(f"{v}"))
            r.addWidget(l_t)
            r.addWidget(sl, 1)
            r.addWidget(l_v)
            pd_lay.addLayout(r)
            return sl

        self.sl_pd_form = _add_pd_slider("Overall Form:", 0, 100, 55)
        self.sl_pd_detail = _add_pd_slider("Fine Detail:", 0, 100, 45)
        self.sl_pd_midtones = _add_pd_slider("Midtones (%):", 40, 220, 100)
        self.sl_pd_smooth = _add_pd_slider("Smoothing:", 0, 100, 25)
        self.sl_pd_black = _add_pd_slider("Black Level:", 0, 45, 3)
        self.sl_pd_white = _add_pd_slider("White Level:", 55, 100, 97)

        pd_btn_row1 = QHBoxLayout()
        btn_pd_prev = QPushButton("Preview (3-Panel)")
        btn_pd_prev.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 6px; background: #2563eb; color: white; border-radius: 4px;")
        btn_pd_prev.clicked.connect(self._on_pro_depth_preview)
        btn_pd_apply = QPushButton("Apply")
        btn_pd_apply.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 8px; background: #059669; color: white; border-radius: 4px;")
        btn_pd_apply.clicked.connect(self._on_pro_depth_apply)
        btn_pd_cancel = QPushButton("✕ Exit Preview")
        btn_pd_cancel.setToolTip("Exit 3-Panel Preview / Pit Inspection and return to the original/clay view (saved model unchanged).")
        btn_pd_cancel.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        btn_pd_cancel.clicked.connect(self._on_pro_depth_cancel)
        btn_pd_undo = QPushButton("Undo")
        btn_pd_undo.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        btn_pd_undo.clicked.connect(self._on_pro_depth_undo)
        pd_btn_row1.addWidget(btn_pd_prev)
        pd_btn_row1.addWidget(btn_pd_apply)
        pd_btn_row1.addWidget(btn_pd_cancel)
        pd_btn_row1.addWidget(btn_pd_undo)
        pd_lay.addLayout(pd_btn_row1)

        # Local Detail / Pit Inspection (Pupils, Eyelids, Nostrils, Lips — non-destructive preview)
        pd_pit_row = QHBoxLayout()
        pd_pit_row.setSpacing(4)
        self.btn_pd_inspect_pits = QPushButton("🔍 Inspect Local Pits (Preview)")
        self.btn_pd_inspect_pits.setToolTip(
            "Inspect dark-pigment or cast-shadow pits in the selected region (or center face) with Before/After angled clay & cross-section — never silently applied"
        )
        self.btn_pd_inspect_pits.setStyleSheet("font-size: 10px; padding: 4px 6px; background: #4338ca; color: white; border-radius: 4px;")
        self.btn_pd_inspect_pits.clicked.connect(self._on_pro_depth_inspect_local_pits)
        self.spin_pd_pit_strength = QDoubleSpinBox()
        self.spin_pd_pit_strength.setRange(0.10, 0.90)
        self.spin_pd_pit_strength.setSingleStep(0.05)
        self.spin_pd_pit_strength.setValue(0.72)
        self.spin_pd_pit_strength.setPrefix("Protect ")
        self.spin_pd_pit_strength.setStyleSheet("font-size: 10px;")
        pd_pit_row.addWidget(self.btn_pd_inspect_pits, 1)
        pd_pit_row.addWidget(self.spin_pd_pit_strength)
        pd_lay.addLayout(pd_pit_row)

        pd_exp_row = QHBoxLayout()
        btn_pd_export = QPushButton("Export 16-bit + STL...")
        btn_pd_export.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 6px; background: #0f172a; color: white; border-radius: 4px;")
        btn_pd_export.clicked.connect(self._on_pro_depth_export)
        btn_aspire_handoff = QPushButton("Aspire Handoff (DXF + 16-bit + STL)...")
        btn_aspire_handoff.setStyleSheet("font-size: 10px; font-weight: bold; padding: 4px 6px; background: #0369a1; color: white; border-radius: 4px;")
        btn_aspire_handoff.clicked.connect(self._on_export_aspire_handoff)
        pd_exp_row.addWidget(btn_pd_export)
        pd_exp_row.addWidget(btn_aspire_handoff)
        pd_lay.addLayout(pd_exp_row)

        self.lbl_pd_status = QLabel("Pro Depth Studio: Ready (outer contour & all through-holes protected)")
        self.lbl_pd_status.setWordWrap(True)
        self.lbl_pd_status.setStyleSheet("font-size: 10px; color: #0f172a; font-weight: normal;")
        pd_lay.addWidget(self.lbl_pd_status)
        vw_lay.addWidget(self._pro_depth_box)
        self._pro_depth_onnx_path = ""
        self._pro_depth_preview_active = False

        # --- Local 3D Sculpting Brushes (Smooth, Deposit/Raise, Remove/Recess, Detail Refine) ---
        grp_ls = QGroupBox("Local 3D Sculpting Brushes (Non-Destructive)")
        grp_ls.setStyleSheet(
            "QGroupBox { font-weight: bold; font-size: 11px; border: 1px solid #a78bfa; "
            "border-radius: 6px; margin-top: 8px; padding-top: 10px; background: #faf5ff; }"
        )
        ls_lay = QVBoxLayout(grp_ls)
        ls_lay.setSpacing(4)
        ls_r1 = QHBoxLayout()
        ls_r1.addWidget(QLabel("Brush:"))
        self.combo_ls_brush = QComboBox()
        self.combo_ls_brush.setStyleSheet("font-size: 10px;")
        for lbl, k in (
            ("Smooth (Pit-Safe)", "smooth"),
            ("Deposit / Raise (+)", "deposit"),
            ("Remove / Recess (-)", "remove"),
            ("Detail Refine (Sharpen)", "refine"),
        ):
            self.combo_ls_brush.addItem(lbl, k)
        ls_r1.addWidget(self.combo_ls_brush, 1)
        ls_lay.addLayout(ls_r1)

        ls_r2 = QHBoxLayout()
        self.spin_ls_radius = QDoubleSpinBox()
        self.spin_ls_radius.setRange(1.5, 40.0)
        self.spin_ls_radius.setSingleStep(0.5)
        self.spin_ls_radius.setValue(4.5)
        self.spin_ls_radius.setPrefix("Rad ")
        self.spin_ls_radius.setSuffix(" mm")
        self.spin_ls_radius.valueChanged.connect(
            lambda v: self.relief_clay_view.set_brush_radius_mm(float(v))
            if hasattr(self, "relief_clay_view") and hasattr(self.relief_clay_view, "set_brush_radius_mm")
            else None
        )
        self.spin_ls_strength = QSpinBox()
        self.spin_ls_strength.setRange(5, 100)
        self.spin_ls_strength.setSingleStep(5)
        self.spin_ls_strength.setValue(45)
        self.spin_ls_strength.setPrefix("Str ")
        self.spin_ls_strength.setSuffix("%")
        ls_r2.addWidget(self.spin_ls_radius)
        ls_r2.addWidget(self.spin_ls_strength)
        ls_lay.addLayout(ls_r2)

        ls_r3 = QHBoxLayout()
        self.btn_ls_paint = QPushButton("🖌 Paint Brush")
        self.btn_ls_paint.setCheckable(True)
        self.btn_ls_paint.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        self.btn_ls_paint.toggled.connect(self._on_local_sculpt_toggle)
        btn_ls_apply = QPushButton("✓ Apply")
        btn_ls_apply.setStyleSheet("font-size: 10px; padding: 4px 6px; background: #059669; color: white; font-weight: bold;")
        btn_ls_apply.clicked.connect(self._on_local_sculpt_apply)
        btn_ls_cancel = QPushButton("Cancel")
        btn_ls_cancel.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        btn_ls_cancel.clicked.connect(self._on_local_sculpt_cancel)
        btn_ls_undo = QPushButton("Undo")
        btn_ls_undo.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        btn_ls_undo.clicked.connect(self._on_local_sculpt_undo)
        ls_r3.addWidget(self.btn_ls_paint)
        ls_r3.addWidget(btn_ls_apply)
        ls_r3.addWidget(btn_ls_cancel)
        ls_r3.addWidget(btn_ls_undo)
        ls_lay.addLayout(ls_r3)
        self.lbl_ls_status = QLabel("Local 3D Sculpt: Ready (click Paint Brush then click clay to sculpt)")
        self.lbl_ls_status.setWordWrap(True)
        self.lbl_ls_status.setStyleSheet("font-size: 10px; color: #4c1d95; font-weight: normal;")
        ls_lay.addWidget(self.lbl_ls_status)
        vw_lay.addWidget(grp_ls)
        self._install_relief_model_wheel_guard()

        # --- Component Manager (Front & Back Editable Relief Components + Cropped Placement) ---
        self._cm_box = QGroupBox("Component Manager (Front & Back)")
        self._cm_box.setStyleSheet(
            "QGroupBox { font-weight: bold; font-size: 11px; border: 1px solid #86efac; "
            "border-radius: 6px; margin-top: 8px; padding-top: 10px; background: #f8fafc; }"
        )
        cm_lay = QVBoxLayout(self._cm_box)
        cm_lay.setSpacing(4)

        self.list_cm_components = QListWidget()
        self.list_cm_components.setMaximumHeight(112)
        self.list_cm_components.setStyleSheet("font-size: 10px;")
        self.list_cm_components.currentRowChanged.connect(self._on_cm_selection_changed)
        cm_lay.addWidget(self.list_cm_components)

        cm_row1 = QHBoxLayout()
        self.txt_cm_name = QLineEdit()
        self.txt_cm_name.setPlaceholderText("Component name")
        self.combo_cm_face = QComboBox()
        self.combo_cm_face.addItems(["front", "back"])
        self.chk_cm_visible = QCheckBox("Show")
        self.chk_cm_visible.setChecked(True)
        cm_row1.addWidget(self.txt_cm_name, 1)
        cm_row1.addWidget(self.combo_cm_face)
        cm_row1.addWidget(self.chk_cm_visible)
        cm_lay.addLayout(cm_row1)

        cm_row2 = QHBoxLayout()
        cm_row2.addWidget(QLabel("Combine:"))
        self.combo_cm_combine = QComboBox()
        self.combo_cm_combine.addItems(["merge_high", "add", "subtract", "merge_low", "replace"])
        cm_row2.addWidget(self.combo_cm_combine, 1)
        cm_row2.addWidget(QLabel("Z:"))
        self.spin_cm_height = QDoubleSpinBox()
        self.spin_cm_height.setRange(0.1, 20.0)
        self.spin_cm_height.setSingleStep(0.25)
        self.spin_cm_height.setValue(3.5)
        self.spin_cm_height.setSuffix(" mm")
        cm_row2.addWidget(self.spin_cm_height)
        cm_lay.addLayout(cm_row2)

        cm_pos1 = QHBoxLayout()
        self.spin_cm_cx = QDoubleSpinBox(); self.spin_cm_cx.setRange(-500.0, 3000.0); self.spin_cm_cx.setPrefix("X:"); self.spin_cm_cx.setSuffix(" mm"); self.spin_cm_cx.setValue(270.0)
        self.spin_cm_cy = QDoubleSpinBox(); self.spin_cm_cy.setRange(-500.0, 3000.0); self.spin_cm_cy.setPrefix("Y:"); self.spin_cm_cy.setSuffix(" mm"); self.spin_cm_cy.setValue(560.0)
        cm_pos1.addWidget(self.spin_cm_cx, 1)
        cm_pos1.addWidget(self.spin_cm_cy, 1)
        cm_lay.addLayout(cm_pos1)

        cm_pos2 = QHBoxLayout()
        self.spin_cm_w = QDoubleSpinBox(); self.spin_cm_w.setRange(5.0, 3000.0); self.spin_cm_w.setPrefix("W:"); self.spin_cm_w.setSuffix(" mm"); self.spin_cm_w.setValue(200.0)
        self.spin_cm_h = QDoubleSpinBox(); self.spin_cm_h.setRange(5.0, 3000.0); self.spin_cm_h.setPrefix("H:"); self.spin_cm_h.setSuffix(" mm"); self.spin_cm_h.setValue(240.0)
        self.spin_cm_rot = QDoubleSpinBox(); self.spin_cm_rot.setRange(-360.0, 360.0); self.spin_cm_rot.setPrefix("Rot:"); self.spin_cm_rot.setSuffix("°"); self.spin_cm_rot.setValue(0.0)
        cm_pos2.addWidget(self.spin_cm_w, 1)
        cm_pos2.addWidget(self.spin_cm_h, 1)
        cm_pos2.addWidget(self.spin_cm_rot, 1)
        cm_lay.addLayout(cm_pos2)

        cm_act1 = QHBoxLayout()
        btn_cm_add = QPushButton("+ Add Cropped...")
        btn_cm_add.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_cm_add.clicked.connect(self._on_cm_add_cropped)
        btn_cm_rep = QPushButton("Replace...")
        btn_cm_rep.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_cm_rep.clicked.connect(self._on_cm_replace_asset)
        btn_cm_mask = QPushButton("Mask w/ Sel")
        btn_cm_mask.setStyleSheet("font-size: 10px; padding: 3px 5px;")
        btn_cm_mask.clicked.connect(self._on_cm_attach_mask)
        cm_act1.addWidget(btn_cm_add)
        cm_act1.addWidget(btn_cm_rep)
        cm_act1.addWidget(btn_cm_mask)
        cm_lay.addLayout(cm_act1)

        cm_act2 = QHBoxLayout()
        btn_cm_up = QPushButton("▲")
        btn_cm_up.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_cm_up.clicked.connect(lambda: self._on_cm_reorder(-1))
        btn_cm_dn = QPushButton("▼")
        btn_cm_dn.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_cm_dn.clicked.connect(lambda: self._on_cm_reorder(1))
        btn_cm_del = QPushButton("Delete")
        btn_cm_del.setStyleSheet("font-size: 10px; padding: 3px 6px; color: #b91c1c;")
        btn_cm_del.clicked.connect(self._on_cm_delete)
        btn_cm_apply = QPushButton("✓ Apply Comp")
        btn_cm_apply.setStyleSheet("font-size: 10px; font-weight: bold; padding: 3px 6px; background: #059669; color: white; border-radius: 4px;")
        btn_cm_apply.clicked.connect(self._on_cm_apply)
        cm_act2.addWidget(btn_cm_up)
        cm_act2.addWidget(btn_cm_dn)
        cm_act2.addWidget(btn_cm_del)
        cm_act2.addWidget(btn_cm_apply, 1)
        cm_lay.addLayout(cm_act2)

        self.lbl_cm_status = QLabel("Component Manager: Ready (master contour & all through-holes protected)")
        self.lbl_cm_status.setWordWrap(True)
        self.lbl_cm_status.setStyleSheet("font-size: 9px; color: #334155; font-weight: normal;")
        cm_lay.addWidget(self.lbl_cm_status)
        vw_lay.addWidget(self._cm_box)

        # --- Clean Card: Finished-Part Size Lock & Operator Handoff (STL + One-Page PDF) ---
        self._ho_box = QGroupBox("Operator Handoff & Finished-Size Lock")
        ho_box = self._ho_box
        ho_box.setStyleSheet("QGroupBox { font-weight: bold; font-size: 11px; border: 1px solid #cbd5e1; border-radius: 6px; margin-top: 8px; padding-top: 10px; }")
        ho_lay = QVBoxLayout(ho_box)
        ho_lay.setSpacing(5)
        self.lbl_ho_size_rows = QLabel("Target: Unlocked | Actual: — | Stock: —")
        self.lbl_ho_size_rows.setWordWrap(True)
        self.lbl_ho_size_rows.setStyleSheet("font-size: 10px; color: #0f172a; font-weight: normal;")
        ho_lay.addWidget(self.lbl_ho_size_rows)

        sz_row = QHBoxLayout()
        sz_row.addWidget(QLabel("Target H:"))
        self.spin_ho_target_h = QDoubleSpinBox()
        self.spin_ho_target_h.setRange(20.0, 3000.0)
        self.spin_ho_target_h.setValue(900.0)
        self.spin_ho_target_h.setSuffix(" mm")
        btn_ho_lock = QPushButton("Lock")
        btn_ho_lock.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        btn_ho_lock.clicked.connect(lambda: self._on_desktop_size_lock(False))
        btn_ho_fit = QPushButton("Fit & Lock")
        btn_ho_fit.setStyleSheet("font-size: 10px; padding: 3px 6px; background-color: #0f766e; color: #fff;")
        btn_ho_fit.clicked.connect(lambda: self._on_desktop_size_lock(True))
        sz_row.addWidget(self.spin_ho_target_h)
        sz_row.addWidget(btn_ho_lock)
        sz_row.addWidget(btn_ho_fit)
        ho_lay.addLayout(sz_row)

        # Import Relief to Face (STL or 16-bit PNG/TIFF) + Current / Imported Toggle (2 clean rows, never clips)
        self.btn_rel_import_face = QPushButton("Import Relief to Face (STL / 16-bit)...")
        self.btn_rel_import_face.setStyleSheet("font-size: 10px; padding: 4px 8px; background-color: #1d4ed8; color: #fff; font-weight: bold;")
        self.btn_rel_import_face.setToolTip("Import an external STL or 16-bit PNG/TIFF relief onto the active Front or Back face while preserving the outer cut and 27 openings.")
        self.btn_rel_import_face.clicked.connect(self._on_desktop_import_relief_to_face)
        ho_lay.addWidget(self.btn_rel_import_face)

        cmp_row = QHBoxLayout()
        self.btn_rel_compare_cur = QPushButton("Show Current")
        self.btn_rel_compare_cur.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_rel_compare_cur.clicked.connect(lambda: self._on_desktop_toggle_import_compare("current"))
        self.btn_rel_compare_imp = QPushButton("Show Imported")
        self.btn_rel_compare_imp.setStyleSheet("font-size: 10px; padding: 3px 6px;")
        self.btn_rel_compare_imp.clicked.connect(lambda: self._on_desktop_toggle_import_compare("imported"))
        cmp_row.addWidget(self.btn_rel_compare_cur, 1)
        cmp_row.addWidget(self.btn_rel_compare_imp, 1)
        ho_lay.addLayout(cmp_row)

        exp_cfg = QHBoxLayout()
        self.combo_ho_des = QComboBox()
        self.combo_ho_des.addItem("TEST", "TEST")
        self.combo_ho_des.addItem("FINAL", "FINAL")
        self.spin_ho_tol = QDoubleSpinBox()
        self.spin_ho_tol.setRange(0.0, 5.0)
        self.spin_ho_tol.setSpecialValueText("Review")
        self.spin_ho_tol.setSuffix(" mm")
        exp_cfg.addWidget(self.combo_ho_des, 1)
        exp_cfg.addWidget(self.spin_ho_tol, 1)
        ho_lay.addLayout(exp_cfg)

        btn_ho_export = QPushButton("3D Model for Operator (STL + PDF)")
        btn_ho_export.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 8px; background-color: #15803d; color: #fff;")
        btn_ho_export.clicked.connect(self._on_desktop_export_operator_handoff)
        ho_lay.addWidget(btn_ho_export)

        mach_cfg = QHBoxLayout()
        self.combo_ho_post = QComboBox()
        self.combo_ho_post.addItem("Mach3 (.tap)", "mach3")
        self.combo_ho_post.addItem("Mach4 (.tap)", "mach4")
        self.combo_ho_post.currentIndexChanged.connect(lambda _i: self._refresh_desktop_stage_context())
        self.combo_ho_zzero = QComboBox()
        self.combo_ho_zzero.addItem("Z0: Stock Top", "stock_top")
        self.combo_ho_zzero.addItem("Z0: Spoilboard", "machine_bed")
        mach_cfg.addWidget(self.combo_ho_post, 1)
        mach_cfg.addWidget(self.combo_ho_zzero, 1)
        ho_lay.addLayout(mach_cfg)

        btn_ho_mach = QPushButton("Machine G-Code for Operator (.tap + PDF)")
        btn_ho_mach.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 8px; background-color: #7c3aed; color: #fff;")
        btn_ho_mach.clicked.connect(self._on_desktop_export_mach_gcode)
        ho_lay.addWidget(btn_ho_mach)

        self.list_ho_checks = QListWidget()
        self.list_ho_checks.setMaximumHeight(96)
        self.list_ho_checks.setStyleSheet("font-size: 10px;")
        self.list_ho_checks.itemClicked.connect(self._on_desktop_ho_check_clicked)
        ho_lay.addWidget(self.list_ho_checks)
        vw_lay.addWidget(ho_box)

        self.btn_rview_exit = QPushButton("↩ Return to 2D Vector Canvas")
        self.btn_rview_exit.setVisible(False)
        self.btn_rview_exit.clicked.connect(self._exit_desktop_relief_clay_view)
        vw_lay.addWidget(self.btn_rview_exit)

        self.lbl_rel_metrics = QLabel("Field Z: — | Min Web: — | Open Through-Holes: —")
        self.lbl_rel_metrics.setWordWrap(True)
        self.lbl_rel_metrics.setStyleSheet("font-size: 11px;")
        vw_lay.addWidget(self.lbl_rel_metrics)

        # Two-sided face assignment & section line quick controls
        face_row = QHBoxLayout()
        self.combo_rel_active_face = QComboBox()
        self.combo_rel_active_face.addItem("Front Face", "front")
        self.combo_rel_active_face.addItem("Back Face", "back")
        self.btn_rel_import_face_photo = QPushButton("📷 Photo → Face")
        self.btn_rel_import_face_photo.setToolTip("Import a photo or heightmap onto the selected Front or Back face aligned to the same body.")
        self.btn_rel_import_face_photo.clicked.connect(self._on_desktop_import_photo_to_face)
        face_row.addWidget(self.combo_rel_active_face, 1)
        face_row.addWidget(self.btn_rel_import_face_photo, 1)
        vw_lay.addLayout(face_row)

        sec_row = QHBoxLayout()
        self.combo_rel_sec_axis = QComboBox()
        self.combo_rel_sec_axis.addItem("Horiz (Y)", "horizontal")
        self.combo_rel_sec_axis.addItem("Vert (X)", "vertical")
        self.combo_rel_sec_axis.currentIndexChanged.connect(self._on_desktop_sec_axis_changed)
        self.spin_rel_sec_y = QDoubleSpinBox()
        self.spin_rel_sec_y.setRange(0.0, 2000.0)
        self.spin_rel_sec_y.setDecimals(1)
        self.spin_rel_sec_y.setValue(450.0)
        self.spin_rel_sec_y.setPrefix("Y: ")
        self.spin_rel_sec_y.setSuffix(" mm")
        self.btn_rel_apply_sec_y = QPushButton("📐 Slice")
        self.btn_rel_apply_sec_y.clicked.connect(self._on_desktop_apply_section_y)
        self.btn_rel_jump_thinnest = QPushButton("⚠ Thinnest")
        self.btn_rel_jump_thinnest.setToolTip("Jump Section slice directly to the thinnest remaining wood point in the entire 3D model.")
        self.btn_rel_jump_thinnest.clicked.connect(self._on_desktop_jump_to_thinnest_web)
        sec_row.addWidget(self.combo_rel_sec_axis)
        sec_row.addWidget(self.spin_rel_sec_y, 1)
        sec_row.addWidget(self.btn_rel_apply_sec_y)
        sec_row.addWidget(self.btn_rel_jump_thinnest)
        vw_lay.addLayout(sec_row)

        self.lbl_rel_sec_probe = QLabel("Section Probe: Click the graph to inspect X/Y, Front Z, Back Z, remaining wood, or drag on Front/Back photos.")
        self.lbl_rel_sec_probe.setWordWrap(True)
        self.lbl_rel_sec_probe.setStyleSheet("font-size: 9px; color: #334155;")
        vw_lay.addWidget(self.lbl_rel_sec_probe)
        layout.addWidget(grp_views)

        # 2B. Interactive Sculpt, Openings & Transform Tools (Beside 3D Model)
        grp_local = QGroupBox("2B. Mark Areas, Preview/Apply && Transform")
        loc_lay = QVBoxLayout(grp_local)
        loc_lay.setSpacing(5)

        mark_row = QHBoxLayout()
        self.btn_rel_mark_areas = QPushButton("🎯 Mark Areas")
        self.btn_rel_mark_areas.setStyleSheet("font-weight: bold; background-color: #0284c7; color: #ffffff; padding: 4px 8px;")
        self.btn_rel_mark_areas.setToolTip("Mark regions by click, brush, or closed outline before previewing and applying relief edits.")
        self.btn_rel_mark_areas.clicked.connect(self._on_desktop_mark_areas_clicked)
        self.chk_rel_align_overlay = QCheckBox("Alignment Overlay")
        self.chk_rel_align_overlay.setToolTip("Show transparent body & through-hole outline overlay to align Front & Back artwork.")
        self.chk_rel_align_overlay.toggled.connect(self._on_desktop_relief_overlay_toggled)
        mark_row.addWidget(self.btn_rel_mark_areas)
        mark_row.addWidget(self.chk_rel_align_overlay)
        loc_lay.addLayout(mark_row)

        mark_ctrl_row = QHBoxLayout()
        self.btn_rel_undo_mark = QPushButton("↺ Undo Mark / Edit")
        self.btn_rel_undo_mark.setToolTip("Undo the last Lasso/Brush mark, preview, or applied relief edit.")
        self.btn_rel_undo_mark.clicked.connect(self._on_desktop_undo_mark_areas)
        self.btn_rel_cancel_mark = QPushButton("✕ Cancel / Clear Mark (Esc)")
        self.btn_rel_cancel_mark.setStyleSheet("color: #991b1b; font-weight: bold;")
        self.btn_rel_cancel_mark.setToolTip("Clear current Lasso/Brush selection and return to Orbit / Pan (Esc).")
        self.btn_rel_cancel_mark.clicked.connect(self._on_desktop_cancel_mark_areas)
        mark_ctrl_row.addWidget(self.btn_rel_undo_mark)
        mark_ctrl_row.addWidget(self.btn_rel_cancel_mark)
        loc_lay.addLayout(mark_ctrl_row)

        mode_row = QHBoxLayout()
        self.combo_rel_tool = QComboBox()
        self.combo_rel_tool.addItem("Orbit / Pan", "orbit")
        self.combo_rel_tool.addItem("Click Select", "select")
        self.combo_rel_tool.addItem("Brush Add", "brush")
        self.combo_rel_tool.addItem("Brush Erase", "brush_erase")
        self.combo_rel_tool.addItem("Closed Outline (Lasso)", "lasso")
        self.combo_rel_tool.addItem("Move Feature", "move")
        self.combo_rel_tool.addItem("Section Line", "section")
        self.combo_rel_tool.currentIndexChanged.connect(self._on_desktop_relief_tool_changed)
        self.spin_rel_brush_diam = QDoubleSpinBox()
        self.spin_rel_brush_diam.setRange(2.0, 200.0)
        self.spin_rel_brush_diam.setDecimals(1)
        self.spin_rel_brush_diam.setValue(16.0)
        self.spin_rel_brush_diam.setPrefix("Ø ")
        self.spin_rel_brush_diam.setSuffix(" mm")
        mode_row.addWidget(self.combo_rel_tool, 1)
        mode_row.addWidget(self.spin_rel_brush_diam)
        loc_lay.addLayout(mode_row)

        self.chk_rel_show_openings = QCheckBox("Show Detected Openings Overlay (Green=Cut, Amber=Uncertain)")
        self.chk_rel_show_openings.toggled.connect(self._on_desktop_relief_overlay_toggled)
        loc_lay.addWidget(self.chk_rel_show_openings)

        self.btn_rel_repair_openings = QPushButton("🔧 Repair False Openings from Source Photo (Undoable)")
        self.btn_rel_repair_openings.setToolTip("Re-classify false holes on an older project using its source photo while preserving manual relief edits.")
        self.btn_rel_repair_openings.clicked.connect(self._on_desktop_repair_openings_clicked)
        loc_lay.addWidget(self.btn_rel_repair_openings)

        self.lbl_rel_local_sel = QLabel("Selection: Click any shape in Front or Back view (or use Lasso)")
        self.lbl_rel_local_sel.setWordWrap(True)
        self.lbl_rel_local_sel.setStyleSheet("font-size: 11px; color: #0284c7; font-weight: bold;")
        loc_lay.addWidget(self.lbl_rel_local_sel)

        self.lbl_rel_opp_impact = QLabel("Opposite face: —")
        self.lbl_rel_opp_impact.setWordWrap(True)
        self.lbl_rel_opp_impact.setStyleSheet("font-size: 10px; color: #475569;")
        loc_lay.addWidget(self.lbl_rel_opp_impact)

        # Unified 4-Choice Manual Artwork Editor (2 clean rows, never clips)
        op_row1 = QHBoxLayout()
        self.btn_rel_keep_solid = QPushButton("Make Solid")
        self.btn_rel_keep_solid.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background-color: #0f766e; color: #ffffff;")
        self.btn_rel_keep_solid.setToolTip("Fill an open through-hole with solid wood on both faces.")
        self.btn_rel_keep_solid.clicked.connect(lambda: self._on_desktop_apply_local_edit("keep_solid"))
        self.btn_rel_cut_through = QPushButton("Open Through Both Faces")
        self.btn_rel_cut_through.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background-color: #b45309; color: #ffffff;")
        self.btn_rel_cut_through.setToolTip("Cut the selected shape all the way through BOTH Front and Back faces.")
        self.btn_rel_cut_through.clicked.connect(lambda: self._on_desktop_apply_local_edit("cut_through"))
        op_row1.addWidget(self.btn_rel_keep_solid, 1)
        op_row1.addWidget(self.btn_rel_cut_through, 1)
        loc_lay.addLayout(op_row1)

        op_row2 = QHBoxLayout()
        self.btn_rel_recess_face = QPushButton("Recess This Face")
        self.btn_rel_recess_face.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background-color: #1d4ed8; color: #ffffff;")
        self.btn_rel_recess_face.setToolTip("Carve a flat pocket on the selected face only, keeping solid wood behind it.")
        self.btn_rel_recess_face.clicked.connect(lambda: self._on_desktop_apply_local_edit("recess"))
        self.btn_rel_keep_solid_raise = QPushButton("Raise This Face")
        self.btn_rel_keep_solid_raise.setStyleSheet("font-size: 10px; font-weight: bold; padding: 5px 6px; background-color: #4f46e5; color: #ffffff;")
        self.btn_rel_keep_solid_raise.setToolTip("Raise the selected shape on the active face (restoring solid backing if needed).")
        self.btn_rel_keep_solid_raise.clicked.connect(lambda: self._on_desktop_apply_local_edit("raise"))
        op_row2.addWidget(self.btn_rel_recess_face, 1)
        op_row2.addWidget(self.btn_rel_keep_solid_raise, 1)
        loc_lay.addLayout(op_row2)

        depth_form = QFormLayout()
        self.spin_rel_local_delta = QDoubleSpinBox()
        self.spin_rel_local_delta.setRange(-24.0, 24.0)
        self.spin_rel_local_delta.setDecimals(2)
        self.spin_rel_local_delta.setSingleStep(0.25)
        self.spin_rel_local_delta.setValue(1.00)
        self.spin_rel_local_delta.setSuffix(" mm")
        self.spin_rel_local_smooth = QDoubleSpinBox()
        self.spin_rel_local_smooth.setRange(0.0, 12.0)
        self.spin_rel_local_smooth.setDecimals(2)
        self.spin_rel_local_smooth.setSingleStep(0.25)
        self.spin_rel_local_smooth.setValue(0.60)
        self.spin_rel_local_smooth.setSuffix(" mm")
        depth_form.addRow("Raise/Recess:", self.spin_rel_local_delta)
        depth_form.addRow("Smooth Edge:", self.spin_rel_local_smooth)
        loc_lay.addLayout(depth_form)

        prev_row = QHBoxLayout()
        self.btn_rel_preview_edit = QPushButton("👁 Preview")
        self.btn_rel_preview_edit.setToolTip("Preview the selected height/action on the active face before committing.")
        self.btn_rel_preview_edit.clicked.connect(lambda: self._on_desktop_preview_local_edit("raise"))
        self.btn_rel_apply_preview = QPushButton("✓ Apply")
        self.btn_rel_apply_preview.setStyleSheet("font-weight: bold; background-color: #059669; color: #ffffff;")
        self.btn_rel_apply_preview.clicked.connect(self._on_desktop_commit_preview_edit)
        self.btn_rel_cancel_preview = QPushButton("✕ Cancel")
        self.btn_rel_cancel_preview.clicked.connect(self._on_desktop_cancel_preview_edit)
        prev_row.addWidget(self.btn_rel_preview_edit)
        prev_row.addWidget(self.btn_rel_apply_preview)
        prev_row.addWidget(self.btn_rel_cancel_preview)
        loc_lay.addLayout(prev_row)

        act_row = QHBoxLayout()
        self.btn_rel_local_raise = QPushButton("⬆ Raise/Recess")
        self.btn_rel_local_raise.clicked.connect(lambda: self._on_desktop_apply_local_edit("raise"))
        self.btn_rel_local_extrude = QPushButton("⬛ Extrude")
        self.btn_rel_local_extrude.clicked.connect(lambda: self._on_desktop_apply_local_edit("extrude"))
        self.btn_rel_local_smooth = QPushButton("〰 Smooth")
        self.btn_rel_local_smooth.clicked.connect(lambda: self._on_desktop_apply_local_edit("smooth"))
        act_row.addWidget(self.btn_rel_local_raise)
        act_row.addWidget(self.btn_rel_local_extrude)
        act_row.addWidget(self.btn_rel_local_smooth)
        loc_lay.addLayout(act_row)

        tf_form = QFormLayout()
        tf_xy = QHBoxLayout()
        self.spin_rel_dx = QDoubleSpinBox()
        self.spin_rel_dx.setRange(-1000.0, 1000.0)
        self.spin_rel_dx.setDecimals(2)
        self.spin_rel_dx.setPrefix("dX ")
        self.spin_rel_dx.setSuffix(" mm")
        self.spin_rel_dy = QDoubleSpinBox()
        self.spin_rel_dy.setRange(-1000.0, 1000.0)
        self.spin_rel_dy.setDecimals(2)
        self.spin_rel_dy.setPrefix("dY ")
        self.spin_rel_dy.setSuffix(" mm")
        tf_xy.addWidget(self.spin_rel_dx)
        tf_xy.addWidget(self.spin_rel_dy)
        tf_sc = QHBoxLayout()
        self.spin_rel_sx = QDoubleSpinBox()
        self.spin_rel_sx.setRange(0.05, 10.0)
        self.spin_rel_sx.setDecimals(2)
        self.spin_rel_sx.setSingleStep(0.05)
        self.spin_rel_sx.setValue(1.00)
        self.spin_rel_sx.setPrefix("SX ")
        self.spin_rel_sy = QDoubleSpinBox()
        self.spin_rel_sy.setRange(0.05, 10.0)
        self.spin_rel_sy.setDecimals(2)
        self.spin_rel_sy.setSingleStep(0.05)
        self.spin_rel_sy.setValue(1.00)
        self.spin_rel_sy.setPrefix("SY ")
        tf_sc.addWidget(self.spin_rel_sx)
        tf_sc.addWidget(self.spin_rel_sy)
        self.spin_rel_rot = QDoubleSpinBox()
        self.spin_rel_rot.setRange(-360.0, 360.0)
        self.spin_rel_rot.setDecimals(1)
        self.spin_rel_rot.setSuffix(" °")
        tf_form.addRow("Move:", tf_xy)
        tf_form.addRow("Scale:", tf_sc)
        tf_form.addRow("Rotate:", self.spin_rel_rot)
        loc_lay.addLayout(tf_form)

        lock_row = QHBoxLayout()
        self.chk_rel_lock_aspect = QCheckBox("Lock Proportions")
        self.chk_rel_lock_aspect.setChecked(True)
        self.chk_rel_lock_body = QCheckBox("Lock Body")
        self.chk_rel_lock_body.setChecked(True)
        lock_row.addWidget(self.chk_rel_lock_aspect)
        lock_row.addWidget(self.chk_rel_lock_body)
        loc_lay.addLayout(lock_row)

        tf_btns = QHBoxLayout()
        self.btn_rel_apply_tf = QPushButton("✓ Apply Transform")
        self.btn_rel_apply_tf.clicked.connect(self._on_desktop_apply_relief_transform)
        self.btn_rel_undo = QPushButton("↩ Undo")
        self.btn_rel_undo.clicked.connect(self._on_undo)
        self.btn_rel_redo = QPushButton("↪ Redo")
        self.btn_rel_redo.clicked.connect(self._on_redo)
        tf_btns.addWidget(self.btn_rel_apply_tf)
        tf_btns.addWidget(self.btn_rel_undo)
        tf_btns.addWidget(self.btn_rel_redo)
        loc_lay.addLayout(tf_btns)
        layout.addWidget(grp_local)

        # 3. Blank, Construction & Flip Axis
        grp_blank = QGroupBox("3. Blank, Construction && Flip Convention")
        bl_form = QFormLayout(grp_blank)
        self.spin_rel_stock_th = QDoubleSpinBox()
        self.spin_rel_stock_th.setRange(2.0, 250.0)
        self.spin_rel_stock_th.setDecimals(1)
        self.spin_rel_stock_th.setValue(24.0)
        self.spin_rel_stock_th.setSuffix(" mm")
        self.chk_rel_provisional = QCheckBox("Provisional (Confirm w/ Calipers)")
        self.chk_rel_provisional.setChecked(True)

        self.combo_rel_construction = QComboBox()
        self.combo_rel_construction.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rel_construction.addItem("Carved From Single Solid Blank", "single_blank")
        self.combo_rel_construction.addItem("Separately Applied Relief Parts", "applied_relief")

        self.spin_rel_front_rec = QDoubleSpinBox()
        self.spin_rel_front_rec.setRange(0.0, 80.0)
        self.spin_rel_front_rec.setDecimals(2)
        self.spin_rel_front_rec.setSuffix(" mm")
        self.spin_rel_back_rec = QDoubleSpinBox()
        self.spin_rel_back_rec.setRange(0.0, 80.0)
        self.spin_rel_back_rec.setDecimals(2)
        self.spin_rel_back_rec.setSuffix(" mm")

        self.combo_rel_flip_axis = QComboBox()
        self.combo_rel_flip_axis.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rel_flip_axis.addItem("Flip Across X-Centerline (Left ↔ Right)", "x_center")
        self.combo_rel_flip_axis.addItem("Flip Across Y-Centerline (Top ↔ Bottom)", "y_center")

        bl_form.addRow("Blank Thick:", self.spin_rel_stock_th)
        bl_form.addRow("", self.chk_rel_provisional)
        bl_form.addRow("Construction:", self.combo_rel_construction)
        bl_form.addRow("Front Recess:", self.spin_rel_front_rec)
        bl_form.addRow("Back Recess:", self.spin_rel_back_rec)
        bl_form.addRow("CNC Flip Axis:", self.combo_rel_flip_axis)

        btn_apply_rel_set = QPushButton("✓ Apply Blank && Flip Settings")
        btn_apply_rel_set.clicked.connect(self._on_save_desktop_relief_settings)
        bl_form.addRow(btn_apply_rel_set)
        layout.addWidget(grp_blank)

        # 3B. Interactive Ornament Relief Editor (Click Any Ornament on 2D Canvas)
        grp_orn = QGroupBox("4. Editable 3D Ornaments (Click on 2D Canvas)")
        orn_lay = QVBoxLayout(grp_orn)
        orn_lay.setSpacing(5)
        self._desktop_selected_relief_comp_id = ""
        self.lbl_rel_sel_ornament = QLabel("Click any ornament contour on 2D canvas to highlight & edit.")
        self.lbl_rel_sel_ornament.setWordWrap(True)
        self.lbl_rel_sel_ornament.setStyleSheet("font-size: 11px; color: #0f766e; font-weight: bold;")
        orn_lay.addWidget(self.lbl_rel_sel_ornament)

        orn_form = QFormLayout()
        self.txt_rel_comp_name = QLineEdit()
        self.txt_rel_comp_name.setPlaceholderText("Ornament name")
        self.combo_rel_comp_role = QComboBox()
        self.combo_rel_comp_role.addItem("Raised Relief (+mm)", "raise")
        self.combo_rel_comp_role.addItem("Recessed Pocket / Groove (-mm)", "recess")
        self.combo_rel_comp_role.addItem("Engraved Groove (-mm)", "engrave")
        self.combo_rel_comp_role.addItem("Through-Cut (Punches Through Solid)", "through_cut")
        self.combo_rel_comp_role.addItem("Reference Only (0 mm)", "reference")

        self.combo_rel_comp_profile = QComboBox()
        self.combo_rel_comp_profile.addItem("Smooth Rounded Dome", "dome")
        self.combo_rel_comp_profile.addItem("Flat Planar Relief", "flat")
        self.combo_rel_comp_profile.addItem("Engraved Trough (Inside)", "trough_u")
        self.combo_rel_comp_profile.addItem("Nail Head + Tapered Shaft", "nail_head_shaft")
        self.combo_rel_comp_profile.addItem("Feather Grooves & Ridges", "feather_plumes")
        self.combo_rel_comp_profile.addItem("Angled Bevel / Chamfer", "bevel")

        self.spin_rel_comp_h = QDoubleSpinBox()
        self.spin_rel_comp_h.setRange(0.0, 24.0)
        self.spin_rel_comp_h.setDecimals(2)
        self.spin_rel_comp_h.setSingleStep(0.10)
        self.spin_rel_comp_h.setValue(2.00)
        self.spin_rel_comp_h.setSuffix(" mm")

        self.spin_rel_comp_w = QDoubleSpinBox()
        self.spin_rel_comp_w.setRange(0.4, 25.0)
        self.spin_rel_comp_w.setDecimals(2)
        self.spin_rel_comp_w.setSingleStep(0.20)
        self.spin_rel_comp_w.setValue(2.20)
        self.spin_rel_comp_w.setSuffix(" mm")

        orn_form.addRow("Name:", self.txt_rel_comp_name)
        orn_form.addRow("Role:", self.combo_rel_comp_role)
        orn_form.addRow("Profile:", self.combo_rel_comp_profile)
        orn_form.addRow("Height/Depth:", self.spin_rel_comp_h)
        orn_form.addRow("Groove Width:", self.spin_rel_comp_w)
        orn_lay.addLayout(orn_form)

        orn_btns = QHBoxLayout()
        self.btn_rel_apply_orn = QPushButton("✓ Apply Ornament")
        self.btn_rel_apply_orn.clicked.connect(self._on_apply_desktop_selected_ornament)
        self.btn_rel_sec_orn = QPushButton("📐 Section Selected")
        self.btn_rel_sec_orn.clicked.connect(lambda: self._on_section_desktop_selected_ornament("horizontal"))
        orn_btns.addWidget(self.btn_rel_apply_orn)
        orn_btns.addWidget(self.btn_rel_sec_orn)
        orn_lay.addLayout(orn_btns)
        layout.addWidget(grp_orn)

        # 4. Verified CNC Relief Binary STL Export
        grp_exp = QGroupBox("5. Verified CNC Relief Binary STL Export (mm)")
        ex_lay = QVBoxLayout(grp_exp)
        ex_form = QFormLayout()

        self.combo_rel_mesh_res = QComboBox()
        self.combo_rel_mesh_res.addItem("Adaptive 0.25 mm Ornaments / 1.00 mm Field", "adaptive_025")
        self.combo_rel_mesh_res.addItem("0.50 mm — Ultra Fine Uniform", 0.50)
        self.combo_rel_mesh_res.addItem("0.65 mm — Fine Detail Uniform", 0.65)
        self.combo_rel_mesh_res.addItem("1.00 mm — Coarse Body Uniform", 1.00)
        self.combo_rel_mesh_res.addItem("1.50 mm — Fast Check Uniform", 1.50)
        self.combo_rel_mesh_res.setCurrentIndex(0)
        self.combo_rel_mesh_res.currentIndexChanged.connect(self._on_desktop_relief_res_changed)

        self.combo_rel_export_mode = QComboBox()
        self.combo_rel_export_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rel_export_mode.addItem("Closed Two-Sided Solid (.stl)", "two_sided_solid")
        self.combo_rel_export_mode.addItem("Front Relief Slab Only (.stl)", "front_only_relief")
        self.combo_rel_export_mode.addItem("Back Relief Slab Only (.stl)", "back_only_relief")

        ex_form.addRow("Mesh Spacing:", self.combo_rel_mesh_res)
        ex_form.addRow("STL Scope:", self.combo_rel_export_mode)
        ex_lay.addLayout(ex_form)

        self.lbl_rel_est_mesh = QLabel("Expected STL: —")
        self.lbl_rel_est_mesh.setWordWrap(True)
        self.lbl_rel_est_mesh.setStyleSheet("font-weight: bold; color: #0284c7; font-size: 11px;")
        ex_lay.addWidget(self.lbl_rel_est_mesh)

        self.btn_export_relief_stl_main = QPushButton("🧊 Export CNC Relief Binary STL (mm)...")
        self.btn_export_relief_stl_main.setStyleSheet(
            "font-weight: bold; background-color: #059669; color: #ffffff; padding: 8px;"
        )
        self.btn_export_relief_stl_main.clicked.connect(lambda: self._on_export_cnc_relief_stl(None))
        ex_lay.addWidget(self.btn_export_relief_stl_main)

        self.txt_rel_audit_log = QTextEdit()
        self.txt_rel_audit_log.setReadOnly(True)
        self.txt_rel_audit_log.setFixedHeight(96)
        self.txt_rel_audit_log.setPlainText("Ready — export Binary STL to run independent 2-manifold & through-hole audit.")
        ex_lay.addWidget(self.txt_rel_audit_log)

        layout.addWidget(grp_exp)
        layout.addStretch()
        return tab

    def _refresh_desktop_relief_ui(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        try:
            self._sync_session_from_doc()
            r_state = self._session.get_relief_state()
            sc = r_state.get("scale_choices", {})
            fp = sc.get("finished_part_bounds_mm", {})
            cb = sc.get("canvas_bounds_mm", {})
            sb = sc.get("stock_bounds_mm", {})
            sd = sc.get("scale_decision", {})

            self.lbl_rel_part_bounds.setText(f"Finished Part: {fp.get('width_mm', 0):.2f} × {fp.get('height_mm', 0):.2f} mm")
            self.lbl_rel_canvas_bounds.setText(f"Canvas Sheet: {cb.get('width_mm', 0):.1f} × {cb.get('height_mm', 0):.1f} mm")
            prov_str = " (Provisional)" if sb.get("is_provisional", True) else ""
            self.lbl_rel_stock_bounds.setText(
                f"Timber Blank: {sb.get('width_mm', 0):.1f} × {sb.get('height_mm', 0):.1f} × {sb.get('thickness_mm', 24):.1f} mm{prov_str}"
            )
            if sd.get("confirmed_by_user"):
                self.lbl_rel_scale_status.setText(
                    f"Scale Confirmed: {sd.get('mode')} (scale_x={sd.get('applied_scale_x', 1.0):.5f}, scale_y={sd.get('applied_scale_y', 1.0):.5f})"
                )
            else:
                self.lbl_rel_scale_status.setText(
                    f"Unconfirmed ({sd.get('source_master_name') or 'Active Profile'} native proportions — choose Option 1 or Option 2)"
                )

            chs = sc.get("choices", {})
            if "preserve_proportions_height_900" in chs:
                c = chs["preserve_proportions_height_900"]
                self.btn_rel_scale_h900.setText(
                    f"1A: Prop H=900 ({c['finished_width_mm']:.2f}×{c['finished_height_mm']:.2f} mm · sx={c['scale_x_vs_native_h900']:.4f})"
                )
            if "preserve_proportions_fit_550x900" in chs:
                c = chs["preserve_proportions_fit_550x900"]
                self.btn_rel_scale_fit.setText(
                    f"1B: Prop Fit ({c['finished_width_mm']:.2f}×{c['finished_height_mm']:.2f} mm · sx={c['scale_x_vs_native_h900']:.4f})"
                )
            if "exact_550x900" in chs:
                c = chs["exact_550x900"]
                self.btn_rel_scale_exact.setText(
                    f"2: Exact {c['finished_width_mm']:.0f}×{c['finished_height_mm']:.0f} mm (sx={c['scale_x_vs_native_h900']:.4f}, sy={c['scale_y_vs_native_h900']:.4f})"
                )

            summ = r_state.get("summary", {})
            est = r_state.get("complexity_estimate", {})
            self.lbl_rel_metrics.setText(
                f"Front Z: {summ.get('front_field_z_mm', 24):.2f} mm | Back Z: {summ.get('back_field_z_mm', 0):.2f} mm\n"
                f"Min Remaining Web: {summ.get('min_remaining_thickness_mm', 24):.2f} mm | "
                f"Open Through-Holes: {summ.get('intentional_hole_count', 0)}"
            )
            self.lbl_rel_est_mesh.setText(
                f"Expected STL: ~{est.get('estimated_triangles', 0):,} tris · ~{est.get('estimated_mb', 0)} MB ({est.get('resolution_mm', 1.0)} mm)"
            )
            spec = r_state.get("spec", {})
            self.spin_rel_stock_th.blockSignals(True)
            self.spin_rel_stock_th.setValue(float(spec.get("stock_thickness_mm", 24.0)))
            self.spin_rel_stock_th.blockSignals(False)
            self.chk_rel_provisional.setChecked(bool(spec.get("stock_thickness_is_provisional", True)))
        except Exception:
            pass

    def _on_load_r01_master_working_copy(self) -> None:
        try:
            self._sync_session_from_doc()
            res = self._session.load_r01_master_working_copy()
            self._current_doc = self._session.doc
            self._image_info = self._session.image_info
            self._raw_paths = list(self._session.raw_paths)
            self._undo_stack.clear()
            self._redo_stack.clear()
            self._sync_all_views_from_project_model()
            self.vector_view.fit_content()
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
            fp = res.get("scale_choices", {}).get("finished_part_bounds_mm", {})
            self.statusBar().showMessage(
                f"✓ Loaded MASTER_R01 working copy ({fp.get('width_mm', 0):.2f} × {fp.get('height_mm', 0):.2f} mm · 32 through-holes). Original untouched."
            )
        except Exception as exc:
            QMessageBox.warning(self, "Load MASTER R01", str(exc))

    def _on_apply_desktop_part_scale(self, mode: str) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.apply_part_scale_choice(mode=mode)
        self._current_doc = self._session.doc
        self._sync_all_views_from_project_model()
        self.vector_view.fit_content()

        # If New Project specified an optional Target Finished Part, show actual traced size beside target immediately!
        pending_tp = getattr(self, "_pending_target_part", None)
        if pending_tp is not None and doc.paths and hasattr(self, "art_size_card"):
            tp_w, tp_h, tp_keep = pending_tp
            self._pending_target_part = None
            self.art_size_card.setVisible(True)
            if hasattr(self, "chk_art_keep_aspect"):
                self.chk_art_keep_aspect.blockSignals(True)
                self.chk_art_keep_aspect.setChecked(bool(tp_keep))
                self.chk_art_keep_aspect.blockSignals(False)
            if hasattr(self, "spin_art_target_w") and hasattr(self, "spin_art_target_h"):
                self.spin_art_target_w.blockSignals(True)
                self.spin_art_target_h.blockSignals(True)
                self.spin_art_target_w.setValue(float(tp_w))
                self.spin_art_target_h.setValue(float(tp_h))
                self.spin_art_target_w.blockSignals(False)
                self.spin_art_target_h.blockSignals(False)
            if hasattr(self, "spin_ho_target_h"):
                self.spin_ho_target_h.blockSignals(True)
                self.spin_ho_target_h.setValue(float(tp_h))
                self.spin_ho_target_h.blockSignals(False)
            self._refresh_finished_size_displays()
            self._update_art_size_preview_label()
        if self._desktop_relief_view_mode:
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        fp = res.get("scale_choices", {}).get("finished_part_bounds_mm", {})
        self.statusBar().showMessage(
            f"✓ Confirmed Part Scale ({mode}): Finished Part = {fp.get('width_mm', 0):.2f} × {fp.get('height_mm', 0):.2f} mm."
        )

    def _on_save_desktop_relief_settings(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        cur_q = self.combo_rel_mesh_res.currentData()
        is_adap = cur_q == "adaptive_025"
        patch = {
            "stock_thickness_mm": float(self.spin_rel_stock_th.value()),
            "stock_thickness_is_provisional": bool(self.chk_rel_provisional.isChecked()),
            "construction_mode": str(self.combo_rel_construction.currentData() or "single_blank"),
            "front_field_recess_mm": float(self.spin_rel_front_rec.value()),
            "back_field_recess_mm": float(self.spin_rel_back_rec.value()),
            "flip_axis": str(self.combo_rel_flip_axis.currentData() or "x_center"),
            "mesh_quality_mode": "adaptive_detail" if is_adap else "uniform",
            "mesh_resolution_mm": 1.0 if is_adap else float(cur_q or 1.0),
        }
        self._session.update_relief_settings(patch)
        self._current_doc = self._session.doc
        self._sync_all_views_from_project_model()
        if self._desktop_relief_view_mode:
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        self.statusBar().showMessage("Updated Two-Sided Relief Model settings.")

    def _on_desktop_relief_res_changed(self, _idx: int) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        cur_data = self.combo_rel_mesh_res.currentData()
        if cur_data == "adaptive_025":
            self._session.update_relief_settings(
                {"mesh_quality_mode": "adaptive_detail", "fine_feature_resolution_mm": 0.25, "coarse_field_resolution_mm": 1.0}
            )
        else:
            res_mm = float(cur_data or 1.0)
            self._session.update_relief_settings({"mesh_quality_mode": "uniform", "mesh_resolution_mm": res_mm})
        self._current_doc = self._session.doc
        self._refresh_desktop_relief_ui()

    def _on_load_desktop_r01_m2_ornaments(self) -> None:
        try:
            self._sync_session_from_doc()
            res = self._session.configure_r01_milestone2_feature_reliefs(front_recess_mm=2.00, save_archive=True)
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self.vector_view.fit_content()
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
            self.statusBar().showMessage(
                f"✓ Configured Milestone 2 R01 Ornaments ({res.get('component_count', 0)} editable components · 24.0 mm provisional blank)."
            )
        except Exception as exc:
            QMessageBox.warning(self, "Milestone 2 Ornaments", str(exc))

    def _sync_desktop_relief_selected_ornament(
        self, path_id: str, subpath_index: int, feat_name: str, w_mm: float, h_mm: float
    ) -> None:
        if self._current_doc is None or not hasattr(self, "lbl_rel_sel_ornament"):
            return
        raw_rm = getattr(self._current_doc, "relief_model", None) or {}
        comps = raw_rm.get("components", [])
        match = next(
            (
                c
                for c in comps
                if any(
                    str(r.get("path_id")) == str(path_id) and int(r.get("subpath_index", 0)) == int(subpath_index)
                    for r in c.get("contour_refs", [])
                )
            ),
            None,
        )
        if match:
            self._desktop_selected_relief_comp_id = str(match.get("component_id", ""))
            self.txt_rel_comp_name.setText(str(match.get("name", "")))
            idx_r = self.combo_rel_comp_role.findData(match.get("role", "raise"))
            if idx_r >= 0:
                self.combo_rel_comp_role.setCurrentIndex(idx_r)
            idx_p = self.combo_rel_comp_profile.findData(match.get("profile_kind", "dome"))
            if idx_p >= 0:
                self.combo_rel_comp_profile.setCurrentIndex(idx_p)
            self.spin_rel_comp_h.setValue(float(match.get("relief_height_mm", 2.0)))
            self.spin_rel_comp_w.setValue(float(match.get("stroke_width_mm", 2.2)))
            self.lbl_rel_sel_ornament.setText(
                f"✓ Editing '{match.get('name')}' ({path_id}#{subpath_index} · {w_mm:.1f}×{h_mm:.1f} mm · Provisional)"
            )
        else:
            self._desktop_selected_relief_comp_id = ""
            self.txt_rel_comp_name.setText(feat_name or f"{path_id}#{subpath_index}")
            self.lbl_rel_sel_ornament.setText(f"Selected {path_id}#{subpath_index} ({w_mm:.1f}×{h_mm:.1f} mm) — click Apply Ornament")

    def _on_apply_desktop_selected_ornament(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            QMessageBox.information(self, "Apply Ornament", "Click an ornament contour on the 2D canvas first.")
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        role = str(self.combo_rel_comp_role.currentData() or "raise")
        if role == "through_cut":
            self._session.assign_contour_relief_action(
                path_id=rec.path_id,
                subpath_index=sp_idx,
                action="through_cut",
                name=self.txt_rel_comp_name.text().strip() or f"{rec.path_id}#{sp_idx}",
            )
            self._current_doc = self._session.doc
            self._desktop_selected_relief_comp_id = ""
            self._refresh_desktop_relief_ui()
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
            self.statusBar().showMessage(f"✓ Assigned Through-Cut to contour {rec.path_id}#{sp_idx}.")
            return

        payload = {
            "component_id": self._desktop_selected_relief_comp_id or None,
            "name": self.txt_rel_comp_name.text().strip() or f"{rec.path_id}#{sp_idx}",
            "face": "front",
            "role": role,
            "source_type": "closed_vector",
            "profile_kind": str(self.combo_rel_comp_profile.currentData() or "dome"),
            "relief_height_mm": float(self.spin_rel_comp_h.value()),
            "stroke_width_mm": float(self.spin_rel_comp_w.value()),
            "contour_refs": [{"path_id": rec.path_id, "subpath_index": sp_idx}],
        }
        res = self._session.upsert_relief_component(payload)
        self._current_doc = self._session.doc
        self._desktop_selected_relief_comp_id = str(res["component"]["component_id"])
        self._refresh_desktop_relief_ui()
        if self._desktop_relief_view_mode:
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        self.statusBar().showMessage(f"✓ Applied 3D ornament '{res['component']['name']}' ({payload['relief_height_mm']:.2f} mm).")

    def _on_section_desktop_selected_ornament(self, axis: str = "horizontal") -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            QMessageBox.information(self, "Section Ornament", "Click an ornament contour on the 2D canvas first.")
            return
        p_idx = self.vector_view.selected_index
        sp_idx = max(0, self.vector_view.selected_subpath_index)
        rec = self._current_doc.paths[p_idx]
        self._sync_session_from_doc()
        self._session.section_across_contour(rec.path_id, sp_idx, axis=axis)
        self._current_doc = self._session.doc
        self._set_desktop_relief_clay_view("section")

    def _has_doc_or_relief_source(self) -> bool:
        if self._current_doc is None:
            return False
        if self._current_doc.paths:
            return True
        rm = getattr(self._current_doc, "relief_model", None)
        if isinstance(rm, dict) and (rm.get("relief_source_only") or rm.get("components") or rm.get("pro_depth_backend")):
            return True
        return getattr(self, "_image_info", None) is not None

    def _on_desktop_mark_areas_clicked(self) -> None:
        if not self._has_doc_or_relief_source():
            return
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        idx_lasso = self.combo_rel_tool.findData("lasso")
        if idx_lasso >= 0:
            self.combo_rel_tool.setCurrentIndex(idx_lasso)
        self.relief_clay_view.set_interaction_mode("lasso")
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        self._set_desktop_relief_clay_view(active_face)
        self.lbl_rel_local_sel.setText(
            f"Mark Areas (LASSO active on {active_face.upper()} clay) — drag a closed loop on the clay, then click Preview or Apply."
        )
        self.statusBar().showMessage(
            f"Mark Areas active on {active_face.upper()} face — draw a closed outline, or switch to Click / Brush Add / Brush Erase.",
            6000,
        )

    def _on_desktop_select_face_view(self, face: str) -> None:
        idx = self.combo_rel_active_face.findData(face)
        if idx >= 0:
            self.combo_rel_active_face.setCurrentIndex(idx)
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        self._set_desktop_relief_clay_view(face)

    def _on_desktop_flip_face(self) -> None:
        cur = str(self.combo_rel_active_face.currentData() or "front")
        nxt = "back" if cur == "front" else "front"
        self._on_desktop_select_face_view(nxt)
        flip_ax = str(self.combo_rel_flip_axis.currentData() or "x_center")
        edge_lbl = "Left <-> Right across X-Center" if flip_ax == "x_center" else "Top <-> Bottom across Y-Center"
        self.statusBar().showMessage(f"Flipped workpiece to {nxt.upper()} FACE ({edge_lbl}).", 5000)

    def _on_desktop_relief_tool_changed(self, _idx: int) -> None:
        mode = str(self.combo_rel_tool.currentData() or "orbit")
        self.relief_clay_view.set_interaction_mode(mode)
        if mode in ("select", "brush", "brush_erase", "lasso", "move", "section"):
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            if self._desktop_relief_view_mode not in ("front", "back"):
                self._set_desktop_relief_clay_view(active_face)

    def _on_desktop_relief_overlay_toggled(self, _checked: bool) -> None:
        if self._desktop_relief_view_mode in ("front", "back"):
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        elif self._current_doc is not None and self._current_doc.paths:
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            self._set_desktop_relief_clay_view(active_face)

    def _push_desktop_relief_sel_undo(self) -> None:
        import copy as _copy
        stack = getattr(self, "_desktop_relief_sel_undo", None)
        if stack is None:
            stack = []
            self._desktop_relief_sel_undo = stack
        stack.append(_copy.deepcopy(getattr(self, "_desktop_relief_selection", None)))
        if len(stack) > 30:
            del stack[:-30]

    def _on_desktop_cancel_mark_areas(self) -> None:
        self._push_desktop_relief_sel_undo()
        self._desktop_relief_selection = None
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        if hasattr(self, "combo_rel_tool"):
            idx = self.combo_rel_tool.findData("orbit")
            if idx >= 0:
                self.combo_rel_tool.setCurrentIndex(idx)
        if hasattr(self, "relief_clay_view"):
            self.relief_clay_view.set_interaction_mode("orbit")
        active_face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        if hasattr(self, "lbl_rel_local_sel"):
            self.lbl_rel_local_sel.setText("Mark cleared — Orbit / Pan active. Click Mark Areas or select Lasso/Brush to mark again.")
        if self._has_doc_or_relief_source() and self._desktop_relief_view_mode in ("front", "back"):
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
        self.statusBar().showMessage("Mark Areas cancelled — returned to Orbit / Pan (Esc).", 4000)

    def _on_desktop_undo_mark_areas(self) -> None:
        if getattr(self, "_desktop_relief_preview_spec", None) is not None:
            self._desktop_relief_preview_spec = None
            self._desktop_relief_preview_action = ""
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            if hasattr(self, "lbl_rel_local_sel"):
                self.lbl_rel_local_sel.setText(f"{active_face.upper()} · Preview undone — previous mark restored.")
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
            self.statusBar().showMessage("Undid local relief preview.", 3500)
            return
        stack = getattr(self, "_desktop_relief_sel_undo", None)
        if stack:
            prev_sel = stack.pop()
            self._desktop_relief_selection = prev_sel
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            if prev_sel is None:
                self.lbl_rel_local_sel.setText(f"{active_face.upper()} · Selection undone (no active mark).")
            else:
                self.lbl_rel_local_sel.setText(
                    f"{active_face.upper()} · Restored mark: {prev_sel.get('name', prev_sel.get('kind', 'region'))}"
                )
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
            self.statusBar().showMessage("Undid last Mark Areas selection.", 3500)
            return
        # Fallback: undo last applied relief edit
        if hasattr(self, "_on_desktop_undo_relief_edit"):
            self._on_desktop_undo_relief_edit()

    @staticmethod
    def _chaikin_smooth_closed(pts: list, iterations: int = 2) -> list[list[float]]:
        cur = [[float(p[0]), float(p[1])] for p in pts]
        if len(cur) < 4:
            return cur
        for _ in range(max(1, iterations)):
            nxt: list[list[float]] = []
            n = len(cur)
            for i in range(n):
                p0 = cur[i]
                p1 = cur[(i + 1) % n]
                nxt.append([0.75 * p0[0] + 0.25 * p1[0], 0.75 * p0[1] + 0.25 * p1[1]])
                nxt.append([0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1]])
            cur = nxt
            if len(cur) > 240:
                step = max(1, len(cur) // 160)
                cur = cur[::step]
        return cur

    def _on_desktop_relief_lasso_completed(self, pts_mm: list) -> None:
        if not pts_mm or len(pts_mm) < 3:
            return
        self._push_desktop_relief_sel_undo()
        smooth_pts = self._chaikin_smooth_closed(pts_mm, iterations=2)
        xs = [float(p[0]) for p in smooth_pts]
        ys = [float(p[1]) for p in smooth_pts]
        cx = 0.5 * (min(xs) + max(xs))
        cy = 0.5 * (min(ys) + max(ys))
        w = max(2.0, max(xs) - min(xs))
        h = max(2.0, max(ys) - min(ys))
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        self._desktop_relief_selection = {
            "kind": "polygon",
            "name": f"Smooth Outline ({w:.1f}×{h:.1f} mm)",
            "face": active_face,
            "center_x_mm": round(cx, 3),
            "center_y_mm": round(cy, 3),
            "width_mm": round(w, 3),
            "height_mm": round(h, 3),
            "polygon_part_mm": smooth_pts,
        }
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        self.lbl_rel_local_sel.setText(
            f"{active_face.upper()} · Smooth Outline ({len(smooth_pts)} pts, {w:.1f}×{h:.1f} mm) — Click Raise/Recess, Undo, or Esc to Cancel"
        )
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)

    def _build_brush_selection_from_dabs(self, dabs: list[tuple[float, float, float]], face: str) -> dict | None:
        if not dabs:
            return None
        import cv2 as _cv2
        import numpy as _np
        xs_min = min(x - r for x, y, r in dabs) - 2.0
        xs_max = max(x + r for x, y, r in dabs) + 2.0
        ys_min = min(y - r for x, y, r in dabs) - 2.0
        ys_max = max(y + r for x, y, r in dabs) + 2.0
        w_mm = max(2.0, xs_max - xs_min)
        h_mm = max(2.0, ys_max - ys_min)
        res = max(0.35, max(w_mm, h_mm) / 180.0)
        gw = max(16, int(round(w_mm / res)) + 4)
        gh = max(16, int(round(h_mm / res)) + 4)
        mask = _np.zeros((gh, gw), dtype=_np.uint8)
        for x, y, r in dabs:
            px = int(round((x - xs_min) / res))
            py = int(round((y - ys_min) / res))
            pr = max(2, int(round(r / res)))
            _cv2.circle(mask, (px, py), pr, 255, -1)
        mask = _cv2.GaussianBlur(mask, (5, 5), 0)
        _, mask = _cv2.threshold(mask, 120, 255, _cv2.THRESH_BINARY)
        cnts, _ = _cv2.findContours(mask, _cv2.RETR_EXTERNAL, _cv2.CHAIN_APPROX_SIMPLE)
        poly: list[list[float]] = []
        if cnts:
            biggest = max(cnts, key=_cv2.contourArea)
            eps = max(1.0, 0.008 * _cv2.arcLength(biggest, True))
            approx = _cv2.approxPolyDP(biggest, eps, True)
            raw_pts = [[xs_min + float(pt[0][0]) * res, ys_min + float(pt[0][1]) * res] for pt in approx]
            poly = self._chaikin_smooth_closed(raw_pts, iterations=1) if len(raw_pts) >= 4 else raw_pts
        cx = 0.5 * (xs_min + xs_max)
        cy = 0.5 * (ys_min + ys_max)
        return {
            "kind": "brush",
            "name": f"Painted Brush Area ({len(dabs)} dabs, {w_mm:.1f}×{h_mm:.1f} mm)",
            "face": face,
            "center_x_mm": round(cx, 3),
            "center_y_mm": round(cy, 3),
            "width_mm": round(w_mm, 3),
            "height_mm": round(h_mm, 3),
            "radius_mm": round(float(dabs[-1][2]), 3),
            "brush_dabs": [list(d) for d in dabs],
            "polygon_part_mm": poly,
        }

    def _on_desktop_relief_part_clicked(self, x_mm: float, y_mm: float) -> None:
        if not self._has_doc_or_relief_source():
            return
        self._sync_session_from_doc()
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        if hasattr(self, "btn_ls_paint") and self.btn_ls_paint.isChecked():
            self._on_local_sculpt_dab(active_face, x_mm, y_mm)
            return
        tool_mode = str(self.combo_rel_tool.currentData() or "select")
        brush_r = float(self.spin_rel_brush_diam.value()) * 0.5
        if tool_mode == "brush_erase":
            self._push_desktop_relief_sel_undo()
            cur_sel = getattr(self, "_desktop_relief_selection", None)
            if isinstance(cur_sel, dict) and cur_sel.get("brush_dabs"):
                kept = [
                    (float(dx), float(dy), float(dr))
                    for dx, dy, dr in cur_sel["brush_dabs"]
                    if ((dx - x_mm) ** 2 + (dy - y_mm) ** 2) ** 0.5 > max(brush_r, dr * 0.6)
                ]
                self._desktop_relief_selection = self._build_brush_selection_from_dabs(kept, active_face) if kept else None
            else:
                self._desktop_relief_selection = None
            self._desktop_relief_preview_spec = None
            self._desktop_relief_preview_action = ""
            if self._desktop_relief_selection is None:
                self.lbl_rel_local_sel.setText(f"{active_face.upper()} · Selection cleared (Brush Erase · Undo available)")
            else:
                self.lbl_rel_local_sel.setText(f"{active_face.upper()} · {self._desktop_relief_selection.get('name', 'Brush')} (Erased)")
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
            return
        if tool_mode == "brush":
            self._push_desktop_relief_sel_undo()
            cur_sel = getattr(self, "_desktop_relief_selection", None)
            dabs: list[tuple[float, float, float]] = []
            if isinstance(cur_sel, dict) and cur_sel.get("face") == active_face and cur_sel.get("brush_dabs"):
                dabs = [(float(dx), float(dy), float(dr)) for dx, dy, dr in cur_sel["brush_dabs"]]
            dabs.append((float(x_mm), float(y_mm), float(brush_r)))
            sel = self._build_brush_selection_from_dabs(dabs, active_face)
            self._desktop_relief_selection = sel
            self._desktop_relief_preview_spec = None
            self._desktop_relief_preview_action = ""
            if sel is not None:
                self.lbl_rel_local_sel.setText(
                    f"{active_face.upper()} · {sel.get('name', 'Brush')} — Raise/Recess, Undo, or Esc to Cancel"
                )
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
            return
        self._push_desktop_relief_sel_undo()
        if tool_mode == "select":
            sel = self._session.pick_photo_or_relief_region(x_mm, y_mm, face=active_face)
        else:
            sel = self._session.select_relief_at_part_mm(
                x_mm,
                y_mm,
                face=active_face,
                brush_radius_mm=brush_r,
                prefer_brush=False,
            )
        self._desktop_relief_selection = sel
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        if hasattr(self, "lbl_rel_opp_impact"):
            self.lbl_rel_opp_impact.setText(
                f"State: {sel.get('current_state', sel.get('kind', 'region'))} | {sel.get('opposite_face_impact', '')}"
            )
        kind = sel.get("kind", "brush")
        if kind == "component":
            tf = sel.get("xy_transform_mm") or {}
            self.spin_rel_dx.setValue(float(tf.get("dx_mm", 0.0)))
            self.spin_rel_dy.setValue(float(tf.get("dy_mm", 0.0)))
            self.spin_rel_sx.setValue(float(tf.get("scale_x", 1.0)))
            self.spin_rel_sy.setValue(float(tf.get("scale_y", 1.0)))
            self.spin_rel_rot.setValue(float(tf.get("rotation_deg", 0.0)))
            self.spin_rel_local_smooth.setValue(float(sel.get("smooth_mm", 0.5)))
        status_tag = ""
        if kind == "opening":
            status_tag = " [OPEN HOLE]" if sel.get("is_hole") else " [SOLID WOOD]"
        self.lbl_rel_local_sel.setText(
            f"{active_face.upper()} · Selected ({kind}): {sel.get('name', '')}{status_tag} at ({sel.get('center_x_mm', 0):.1f}, {sel.get('center_y_mm', 0):.1f}) mm"
        )
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)

    def _on_desktop_preview_local_edit(self, action: str = "raise") -> None:
        if not self._has_doc_or_relief_source() or not self._desktop_relief_selection:
            return
        import copy as _copy
        import numpy as _np
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.models import ReliefComponent

        self._sync_session_from_doc()
        spec_before = self._session._ensure_relief_spec()
        spec_copy = _copy.deepcopy(spec_before)
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        opp_face = "BACK" if active_face == "front" else "FRONT"
        amt = float(self.spin_rel_local_delta.value())
        sm = float(self.spin_rel_local_smooth.value())
        sel = self._desktop_relief_selection
        act_low = str(action).lower().strip()
        if act_low == "recess" and amt > 0:
            amt = -abs(amt)
        role_val = "recess" if (act_low == "recess" or amt < 0) else "raise"
        prof_val = "flat" if act_low == "extrude" else "dome"
        poly_pts = sel.get("polygon_part_mm") or []

        # Measure BEFORE remaining wood & prevent a Recess from ever breaking through into a through-hole!
        ev_before = evaluate_relief_model(self._current_doc, spec=spec_before, resolution_override_mm=1.0)
        min_web_before = float(_np.min((ev_before.z_front_mm - ev_before.z_back_mm)[ev_before.wood_mask])) if _np.any(ev_before.wood_mask) else 0.0
        eff_depth = abs(amt)
        clamp_note = ""
        if role_val == "recess" and eff_depth > max(0.5, min_web_before - 2.0):
            eff_depth = max(0.5, round(min_web_before - 2.0, 2))
            clamp_note = f" (clamped to {eff_depth:.2f} mm so recess never breaks through to a hole)"

        comp = ReliefComponent.from_dict({
            "component_id": "_preview_tmp",
            "name": f"Preview {act_low.title()}",
            "face": active_face,
            "role": role_val,
            "source_type": "hand_sculpt",
            "fit_box_part_mm": {
                "center_x_mm": float(sel.get("center_x_mm", 0.0)),
                "center_y_mm": float(sel.get("center_y_mm", 0.0)),
                "width_mm": max(2.0, float(sel.get("width_mm", 16.0))),
                "height_mm": max(2.0, float(sel.get("height_mm", 16.0))),
                "lock_aspect": 1.0,
            },
            "region_polygon_mm": [[float(pt[0]), float(pt[1])] for pt in poly_pts] if len(poly_pts) >= 3 else [],
            "profile_kind": prof_val,
            "relief_height_mm": eff_depth,
            "smooth_mm": max(0.0, sm),
            "combine_mode": "replace" if act_low == "extrude" else "add",
            "is_provisional_depth": False,
        })
        spec_copy.components.append(comp)
        ev_after = evaluate_relief_model(self._current_doc, spec=spec_copy, resolution_override_mm=1.0)
        min_web_after = float(_np.min((ev_after.z_front_mm - ev_after.z_back_mm)[ev_after.wood_mask])) if _np.any(ev_after.wood_mask) else 0.0

        self._desktop_relief_preview_spec = spec_copy
        self._desktop_relief_preview_action = act_low
        expl_map = {
            "raise": f"Raises {active_face.upper()} surface by +{eff_depth:.2f} mm inside boundary",
            "recess": f"Carves {active_face.upper()}-only pocket -{eff_depth:.2f} mm (never cuts through)",
            "extrude": f"Replaces region with flat plateau +{eff_depth:.2f} mm on {active_face.upper()}",
        }
        expl = expl_map.get(act_low, f"{act_low.title()} {eff_depth:.2f} mm on {active_face.upper()}")
        msg = (
            f"[PREVIEW — Click Apply or Cancel] {expl}{clamp_note} | "
            f"{opp_face} stays intact; outer contour unchanged | "
            f"Predicted Min Web: {min_web_before:.2f} → {min_web_after:.2f} mm"
        )
        self.lbl_rel_local_sel.setText(msg)
        if hasattr(self, "lbl_rel_opp_impact"):
            self.lbl_rel_opp_impact.setText(msg)
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)

    def _on_desktop_commit_preview_edit(self) -> None:
        act = self._desktop_relief_preview_action or "raise"
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        self._on_desktop_apply_local_edit(act)

    def _on_desktop_cancel_preview_edit(self) -> None:
        self._desktop_relief_preview_spec = None
        self._desktop_relief_preview_action = ""
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        self.lbl_rel_local_sel.setText(f"{active_face.upper()} · Preview discarded (no change applied)")
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)

    def _on_desktop_relief_part_dragged(self, x0_mm: float, y0_mm: float, x1_mm: float, y1_mm: float) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        tool_mode = str(self.combo_rel_tool.currentData() or "orbit")
        if tool_mode == "section":
            self._sync_session_from_doc()
            self._session.sample_relief_cross_section(x0_mm=x0_mm, y0_mm=y0_mm, x1_mm=x1_mm, y1_mm=y1_mm)
            self._current_doc = self._session.doc
            self.spin_rel_sec_y.setValue(round(0.5 * (y0_mm + y1_mm), 1))
            self._set_desktop_relief_clay_view("section")
        elif tool_mode == "move" and self._desktop_relief_selection:
            cid = self._desktop_relief_selection.get("component_id")
            if cid:
                dx_new = float(self.spin_rel_dx.value()) + (x1_mm - x0_mm)
                dy_new = float(self.spin_rel_dy.value()) + (y1_mm - y0_mm)
                self.spin_rel_dx.setValue(dx_new)
                self.spin_rel_dy.setValue(dy_new)
                self._on_desktop_apply_relief_transform()

    def _on_desktop_apply_local_edit(self, action: str, stay_in_current_view: bool = False) -> dict | None:
        if not self._has_doc_or_relief_source():
            return None
        if not self._desktop_relief_selection:
            QMessageBox.information(self, "Local Relief Edit", "Select a contour or brush a region on the relief first.")
            return None
        self._push_desktop_relief_undo()
        self._sync_session_from_doc()
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        amt = float(self.spin_rel_local_delta.value())
        sm = float(self.spin_rel_local_smooth.value())
        try:
            res = self._session.apply_relief_local_edit(
                self._desktop_relief_selection,
                action=action,
                amount_mm=amt,
                smooth_mm=sm,
                face=active_face,
            )
            self._current_doc = self._session.doc
            if res.get("component"):
                comp = res["component"]
                fb = comp.get("fit_box_part_mm") or {}
                tf = comp.get("xy_transform_mm") or {}
                self._desktop_relief_selection = {
                    "kind": "component",
                    "component_id": comp["component_id"],
                    "name": comp["name"],
                    "face": comp["face"],
                    "center_x_mm": float(fb.get("center_x_mm", self._desktop_relief_selection.get("center_x_mm", 0.0))) + float(tf.get("dx_mm", 0.0)),
                    "center_y_mm": float(fb.get("center_y_mm", self._desktop_relief_selection.get("center_y_mm", 0.0))) + float(tf.get("dy_mm", 0.0)),
                    "width_mm": float(fb.get("width_mm", 16.0)) * float(tf.get("scale_x", 1.0)),
                    "height_mm": float(fb.get("height_mm", 16.0)) * float(tf.get("scale_y", 1.0)),
                    "xy_transform_mm": dict(tf),
                    "smooth_mm": float(comp.get("smooth_mm", sm)),
                }
            self._sync_all_views_from_project_model()
            self._refresh_desktop_relief_ui()
            if (not stay_in_current_view) or getattr(self, "_active_viewport", "vector") == "relief":
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or active_face)
            if action == "keep_solid":
                holes_now = self._session.get_detected_openings().get("total_holes", 0)
                self.statusBar().showMessage(f"✓ Make Solid applied (no raise) — Through-Holes: {holes_now}.", 5000)
            elif action == "cut_through":
                holes_now = self._session.get_detected_openings().get("total_holes", 0)
                self.statusBar().showMessage(f"✓ Open Through applied — Through-Holes: {holes_now}.", 5000)
            else:
                self.statusBar().showMessage(f"✓ Applied '{action}' ({amt:+.2f} mm, smooth {sm:.2f} mm).", 5000)
            return res
        except Exception as exc:
            QMessageBox.warning(self, "Local Relief Edit Error", str(exc))
            return None

    def _on_desktop_apply_relief_transform(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        sel = self._desktop_relief_selection or {}
        cid = sel.get("component_id")
        self._sync_session_from_doc()
        spec = self._session._ensure_relief_spec()
        if not cid and spec.components:
            # Fallback to the most recently added component on the active face
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            cand = next((c for c in reversed(spec.components) if c.face == active_face), spec.components[-1])
            cid = cand.component_id
        if not cid:
            QMessageBox.information(self, "Transform Relief", "Select or create a relief feature first.")
            return
        self._push_desktop_relief_undo()
        lock_asp = self.chk_rel_lock_aspect.isChecked()
        lock_body = self.chk_rel_lock_body.isChecked()
        sx = float(self.spin_rel_sx.value())
        sy = sx if lock_asp else float(self.spin_rel_sy.value())
        if lock_asp:
            self.spin_rel_sy.setValue(sy)
        res = self._session.transform_relief_component(
            cid,
            dx_mm=float(self.spin_rel_dx.value()),
            dy_mm=float(self.spin_rel_dy.value()),
            scale_x=sx,
            scale_y=sy,
            rotation_deg=float(self.spin_rel_rot.value()),
            lock_aspect=lock_asp,
            lock_body=lock_body,
        )
        self._current_doc = self._session.doc
        comp = res["component"]
        fb = comp.get("fit_box_part_mm") or {}
        tf = comp.get("xy_transform_mm") or {}
        self._desktop_relief_selection = {
            "kind": "component",
            "component_id": comp["component_id"],
            "name": comp["name"],
            "face": comp["face"],
            "center_x_mm": float(fb.get("center_x_mm", 0.0)) + float(tf.get("dx_mm", 0.0)),
            "center_y_mm": float(fb.get("center_y_mm", 0.0)) + float(tf.get("dy_mm", 0.0)),
            "width_mm": float(fb.get("width_mm", 16.0)) * float(tf.get("scale_x", 1.0)),
            "height_mm": float(fb.get("height_mm", 16.0)) * float(tf.get("scale_y", 1.0)),
            "xy_transform_mm": dict(tf),
        }
        self._refresh_desktop_relief_ui()
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or comp.get("face", "front"))
        self.statusBar().showMessage(f"✓ Transformed '{comp['name']}' (dX={tf['dx_mm']:.2f}, dY={tf['dy_mm']:.2f}, rot={tf['rotation_deg']:.1f}°).", 5000)

    def _on_desktop_import_photo_to_face(self, image_path_override: str | None = None) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "Photo to Face", "Import or open a body project first.")
            return
        file_str = image_path_override
        if not file_str:
            file_str, _ = QFileDialog.getOpenFileName(
                self,
                "Select Photo or Heightmap for Active Face",
                "",
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
            )
        if not file_str:
            return
        self._push_desktop_relief_undo()
        self._sync_session_from_doc()
        active_face = str(self.combo_rel_active_face.currentData() or "front")
        res = self._session.create_3d_relief_from_image(
            image_path=Path(file_str),
            face=active_face,
            role="raise",
            relief_height_mm=2.5,
            restore_solid_wood=False,
            name=f"{active_face.title()} Relief — {Path(file_str).stem}",
        )
        self._current_doc = self._session.doc
        self._refresh_desktop_relief_ui()
        self._set_desktop_relief_clay_view(active_face)
        self.statusBar().showMessage(f"✓ Assigned '{Path(file_str).name}' to {active_face.upper()} face.", 6000)

    def _on_desktop_repair_openings_clicked(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        try:
            prev = self._session.repair_openings_from_source_photo(preview_only=True)
            reply = QMessageBox.question(
                self,
                "Repair False Openings (Undoable)",
                f"{prev.get('message', '')}\n\nExisting manual relief components will be preserved. Apply this repair?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._push_desktop_relief_undo()
            res = self._session.repair_openings_from_source_photo(preview_only=False)
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self._refresh_desktop_relief_ui()
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
            self.statusBar().showMessage(
                f"✓ Repaired openings: {res['before_holes']} → {res['after_holes']} genuine openings (Undoable).",
                6000,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Repair Openings", str(exc))

    def _on_desktop_sec_axis_changed(self) -> None:
        is_vert = (str(self.combo_rel_sec_axis.currentData() or "horizontal") == "vertical") if hasattr(self, "combo_rel_sec_axis") else False
        if hasattr(self, "spin_rel_sec_y"):
            self.spin_rel_sec_y.setPrefix("X: " if is_vert else "Y: ")
        if self._current_doc is not None and self._current_doc.paths:
            self._sync_session_from_doc()
            pb = self._session.get_part_scale_choices().get("finished_part_bounds_mm") or {}
            pw = float(pb.get("width_mm") or 540.0)
            ph = float(pb.get("height_mm") or 900.0)
            self.spin_rel_sec_y.blockSignals(True)
            self.spin_rel_sec_y.setValue(round(pw * 0.5 if is_vert else ph * 0.5, 1))
            self.spin_rel_sec_y.blockSignals(False)
            self._on_desktop_apply_section_y()

    def _on_desktop_apply_section_y(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        part_bounds = self._session.get_part_scale_choices().get("finished_part_bounds_mm") or {}
        pw = float(part_bounds.get("width_mm") or self._current_doc.physical_width_mm or 540.0)
        ph = float(part_bounds.get("height_mm") or self._current_doc.physical_height_mm or 900.0)
        is_vert = (str(self.combo_rel_sec_axis.currentData() or "horizontal") == "vertical") if hasattr(self, "combo_rel_sec_axis") else False
        val = float(self.spin_rel_sec_y.value())
        if is_vert:
            val = max(0.0, min(pw, val))
            self._session.sample_relief_cross_section(x0_mm=val, y0_mm=0.0, x1_mm=val, y1_mm=ph)
        else:
            val = max(0.0, min(ph, val))
            self._session.sample_relief_cross_section(x0_mm=0.0, y0_mm=val, x1_mm=pw, y1_mm=val)
        self._current_doc = self._session.doc
        self._desktop_section_probe_t = None
        self._set_desktop_relief_clay_view("section")

    def _on_desktop_jump_to_thinnest_web(self) -> None:
        """Jump Section slice directly to the thinnest remaining wood point in the entire 3D model."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        import numpy as _np
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        self._sync_session_from_doc()
        ev = evaluate_relief_model(self._current_doc, resolution_override_mm=0.80)
        if not _np.any(ev.wood_mask):
            return
        web = (ev.z_front_mm - ev.z_back_mm).astype(_np.float32)
        flat_min = int(_np.argmin(_np.where(ev.wood_mask, web, 1e9)))
        my_i, mx_i = divmod(flat_min, ev.grid_nx)
        ox, oy = ev.origin_offset_xy_mm
        tx = float(ev.x_cad_1d[mx_i] - ox)
        ty = float(ev.y_cad_1d[my_i] - oy)
        min_w = float(web[my_i, mx_i])
        pw = max(1.0, float(ev.part_width_mm))
        if hasattr(self, "combo_rel_sec_axis"):
            self.combo_rel_sec_axis.blockSignals(True)
            self.combo_rel_sec_axis.setCurrentIndex(0)  # Horizontal
            self.combo_rel_sec_axis.blockSignals(False)
        if hasattr(self, "spin_rel_sec_y"):
            self.spin_rel_sec_y.blockSignals(True)
            self.spin_rel_sec_y.setPrefix("Y: ")
            self.spin_rel_sec_y.setValue(round(ty, 1))
            self.spin_rel_sec_y.blockSignals(False)
        self._session.sample_relief_cross_section(x0_mm=0.0, y0_mm=ty, x1_mm=pw, y1_mm=ty)
        self._current_doc = self._session.doc
        self._desktop_section_probe_t = max(0.0, min(1.0, tx / pw))
        self._set_desktop_relief_clay_view("section")
        self.statusBar().showMessage(
            f"⚠ Jumped to thinnest point in entire model: {min_w:.2f} mm remaining wood at ({tx:.1f}, {ty:.1f}) mm.",
            8000,
        )

    def _on_desktop_section_interacted(self, kind: str, u: float, v: float) -> None:
        """Handle interactive click/drag on Section graph (probe) or Front/Back thumbnails (move slice)."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        meta = getattr(self.relief_clay_view, "_layout_meta", None) or {}
        pw = max(1.0, float(meta.get("part_w_mm", 540.0)))
        ph = max(1.0, float(meta.get("part_h_mm", 900.0)))
        is_vert = (str(self.combo_rel_sec_axis.currentData() or "horizontal") == "vertical") if hasattr(self, "combo_rel_sec_axis") else False
        if kind == "probe":
            self._desktop_section_probe_t = max(0.0, min(1.0, float(u)))
            self._set_desktop_relief_clay_view("section")
        elif kind in ("slice_front", "slice_back"):
            part_x = ((1.0 - float(u)) * pw) if (kind == "slice_back" and meta.get("flip_axis", "x_center") == "x_center") else (float(u) * pw)
            part_y = float(v) * ph
            self._sync_session_from_doc()
            if is_vert:
                self.spin_rel_sec_y.blockSignals(True)
                self.spin_rel_sec_y.setValue(round(part_x, 1))
                self.spin_rel_sec_y.blockSignals(False)
                self._session.sample_relief_cross_section(x0_mm=part_x, y0_mm=0.0, x1_mm=part_x, y1_mm=ph)
                self._desktop_section_probe_t = max(0.0, min(1.0, part_y / ph))
            else:
                self.spin_rel_sec_y.blockSignals(True)
                self.spin_rel_sec_y.setValue(round(part_y, 1))
                self.spin_rel_sec_y.blockSignals(False)
                self._session.sample_relief_cross_section(x0_mm=0.0, y0_mm=part_y, x1_mm=pw, y1_mm=part_y)
                self._desktop_section_probe_t = max(0.0, min(1.0, part_x / pw))
            self._current_doc = self._session.doc
            self._set_desktop_relief_clay_view("section")

    def _on_desktop_photo_overlay_changed(self, val: int) -> None:
        if hasattr(self, "lbl_rel_photo_op"):
            self.lbl_rel_photo_op.setText(f"{int(val)}%")
        if self._current_doc is not None and self._current_doc.paths:
            self._set_desktop_relief_clay_view("front")

    def _on_desktop_tighten_shadow_outline(self, action: str) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        try:
            res = self._session.tighten_shadow_outline(action=action)
        except Exception as exc:
            self.statusBar().showMessage(f"Shadow outline {action} error: {exc}", 5000)
            return
        if action in ("apply", "undo") and res.get("success"):
            self._current_doc = self._session.doc
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or "front")
        self.statusBar().showMessage(str(res.get("message", "Shadow outline updated.")), 6000)

    def _on_desktop_cleanup_review(self, mode: str) -> None:
        before_doc = getattr(self, "_cleanup_before_doc", None)
        after_doc = getattr(self, "_cleanup_after_doc", None)
        if before_doc is None or after_doc is None:
            self.statusBar().showMessage("No auto-cleanup snapshot for this saved project (preserved as saved).", 5000)
            return
        import copy as _copy
        self._session._cleanup_before_doc = _copy.deepcopy(before_doc)
        self._session._cleanup_after_doc = _copy.deepcopy(after_doc)
        self._session._cleanup_report = getattr(self, "_cleanup_report", {})
        res = self._session.set_cleanup_review_mode(mode=mode)
        if res.get("success"):
            self._current_doc = self._session.doc
            self._cleanup_after_doc = _copy.deepcopy(self._session._cleanup_after_doc)
            self._render_document(self._current_doc)
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        self.statusBar().showMessage(str(res.get("message", "Cleanup review updated.")), 5000)
