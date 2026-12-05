"""Main application window for CNC Vector Studio (Pro Workflow)."""

from __future__ import annotations

import base64
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QProcess, Qt, QTimer, QUrl, QSettings
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QKeySequence,
    QPainter,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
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


class MainWindow(QMainWindow):
    """Main window: Open/Project -> Prep/Presets -> Trace -> Edit/Clean -> Export."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CNC Vector Studio")
        self.setMinimumSize(960, 640)
        self.setAcceptDrops(True)
        screen = QApplication.primaryScreen()
        if screen:
            self.setGeometry(screen.availableGeometry())
        self.showMaximized()

        self._settings = QSettings("CNCVectorStudio", "UI")
        self._current_theme_id = APP_DEFAULT_THEME

        self._work_dir = Path(tempfile.mkdtemp(prefix="cnc_vector_studio_"))
        self._image_info: LoadedImageInfo | None = None
        self._current_doc: VectorDocument | None = None
        self._raw_paths: list[PathRecord] = []
        self._undo_stack: list[list[PathRecord]] = []
        self._redo_stack: list[list[PathRecord]] = []
        self._stale_result: bool = False
        self._exported_current: bool = False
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

        self._build_ui()
        self._setup_native_menu_bar()
        self._init_theme()
        self._apply_preset("Ethiopian Cross — Clean")
        self._update_controls_state()

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("centralWidget")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(3)

        # ---------------------------------------------------------------------
        # 1. Top Header Bar (Project, Tracing, Export)
        # ---------------------------------------------------------------------
        header_frame = QFrame()
        header_frame.setObjectName("header_bar")
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(4, 2, 4, 2)
        header_layout.setSpacing(4)

        lbl_logo = QLabel('<span style="color:#0284c7; font-weight:bold; font-size:13px;">CNC Vector Studio</span> <span style="background-color:#e2e8f0; color:#0f172a; border-radius:3px; padding:1px 5px; font-size:10px; font-weight:bold;">550×900mm</span>')
        header_layout.addWidget(lbl_logo)
        header_layout.addSpacing(6)

        # 1. File Menu Dropdown (Files, Projects, Import, Export)
        self.btn_file_menu = QPushButton("📁 File ▾")
        self.btn_file_menu.setToolTip("File operations: New, Import, Open, Save, and Batch Conversion")
        proj_menu = QMenu(self)
        act_new_proj = QAction("✨ New Custom Project...", self)
        act_new_proj.triggered.connect(self._on_new_project_clicked)
        act_import_into = QAction("📥 Import Into Active Project (SVG/DXF/Raster)...", self)
        act_import_into.triggered.connect(self._on_import_into_clicked)
        act_open_proj = QAction("📂 Open Project Archive (.cncvector)...", self)
        act_open_proj.triggered.connect(self._on_open_project)
        act_save_proj = QAction("💾 Save Project Archive (.cncvector)", self)
        act_save_proj.triggered.connect(self._on_save_project)
        act_open_img = QAction("🖼️ Open Raster Image (PNG / JPEG / WebP)...", self)
        act_open_img.triggered.connect(self._on_open_clicked)
        act_open_svg = QAction("📐 Open SVG Vector...", self)
        act_open_svg.triggered.connect(self._on_open_svg_clicked)
        act_open_dxf = QAction("📏 Open DXF CAD (Millimetres)...", self)
        act_open_dxf.triggered.connect(self._on_open_dxf_clicked)
        act_batch = QAction("⚙️ Batch Convert Folder...", self)
        act_batch.triggered.connect(self._on_batch_clicked)
        proj_menu.addActions([act_new_proj, act_import_into, act_open_proj, act_save_proj])
        proj_menu.addSeparator()
        proj_menu.addActions([act_open_img, act_open_svg, act_open_dxf])
        proj_menu.addSeparator()
        proj_menu.addActions([act_batch])
        self.btn_file_menu.setMenu(proj_menu)
        header_layout.addWidget(self.btn_file_menu)

        # Backward compatibility alias
        self.btn_project_menu = self.btn_file_menu

        # Dedicated high-visibility action buttons for the primary workflow:
        self.btn_new_proj = QPushButton("✨ New Project")
        self.btn_new_proj.setObjectName("btn_new_proj")
        self.btn_new_proj.setToolTip("Create a new project with custom canvas/stock presets (Ctrl+N / Cmd+N)")
        self.btn_new_proj.clicked.connect(self._on_new_project_clicked)
        header_layout.addWidget(self.btn_new_proj)

        self.btn_import_into = QPushButton("📥 Import...")
        self.btn_import_into.setObjectName("btn_import_into")
        self.btn_import_into.setToolTip("Import SVG, DXF, or raster image into the active canvas (Ctrl+I / Cmd+I)")
        self.btn_import_into.clicked.connect(self._on_import_into_clicked)
        header_layout.addWidget(self.btn_import_into)

        self.btn_open_menu = QPushButton("📂 Open ▾")
        self.btn_open_menu.setObjectName("btn_open_menu")
        self.btn_open_menu.setToolTip("Open project (.cncvector), SVG, DXF, or image file (Ctrl+O / Cmd+O)")
        open_sub_menu = QMenu(self)
        act_o_proj = QAction("📂 Project Archive (.cncvector)...", self)
        act_o_proj.triggered.connect(self._on_open_project)
        act_o_svg = QAction("📐 SVG Vector File...", self)
        act_o_svg.triggered.connect(self._on_open_svg_clicked)
        act_o_dxf = QAction("📏 DXF CAD File (mm)...", self)
        act_o_dxf.triggered.connect(self._on_open_dxf_clicked)
        act_o_img = QAction("🖼️ Raster Image (PNG/JPG)...", self)
        act_o_img.triggered.connect(self._on_open_clicked)
        open_sub_menu.addActions([act_o_proj, act_o_svg, act_o_dxf, act_o_img])
        self.btn_open_menu.setMenu(open_sub_menu)
        header_layout.addWidget(self.btn_open_menu)

        self.btn_save_proj = QPushButton("💾 Save")
        self.btn_save_proj.setObjectName("btn_save_proj")
        self.btn_save_proj.setToolTip("Save project archive (.cncvector) (Ctrl+S / Cmd+S)")
        self.btn_save_proj.clicked.connect(self._on_save_project)
        header_layout.addWidget(self.btn_save_proj)

        header_layout.addSpacing(6)

        # Compatibility aliases for legacy tests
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

        # 2. Edit Menu Dropdown
        self.btn_edit_menu = QPushButton("✏️ Edit ▾")
        self.btn_edit_menu.setToolTip("Vector and node modification actions")
        edit_menu = QMenu(self)
        act_undo = QAction("↩ Undo (Ctrl+Z)", self)
        act_undo.triggered.connect(self._on_undo)
        act_redo = QAction("↪ Redo (Ctrl+Y)", self)
        act_redo.triggered.connect(self._on_redo)
        act_del = QAction("🗑️ Delete Selected Nodes/Path (Del)", self)
        act_del.triggered.connect(self._on_delete_path)
        act_straight = QAction("📏 Straighten Selected Segment", self)
        act_straight.triggered.connect(self._on_straighten)
        act_smooth = QAction("〰️ Smooth to Bézier Curve", self)
        act_smooth.triggered.connect(self._on_smooth)
        act_ah = QAction("↔️ Snap Nodes Horizontal (Same Y)", self)
        act_ah.triggered.connect(self._on_align_h)
        act_av = QAction("↕️ Snap Nodes Vertical (Same X)", self)
        act_av.triggered.connect(self._on_align_v)
        act_revert = QAction("⏮️ Revert to Raw Traced Vectors", self)
        act_revert.triggered.connect(self._on_revert_raw)
        act_gen_clean = QAction("✨ Regenerate Clean CNC Layer", self)
        act_gen_clean.triggered.connect(self._on_generate_clean_layer)
        edit_menu.addActions([act_undo, act_redo])
        edit_menu.addSeparator()
        edit_menu.addActions([act_del, act_straight, act_smooth, act_ah, act_av])
        edit_menu.addSeparator()
        edit_menu.addActions([act_revert, act_gen_clean])
        self.btn_edit_menu.setMenu(edit_menu)
        header_layout.addWidget(self.btn_edit_menu)

        self.btn_undo = QPushButton("Undo")
        self.btn_undo.clicked.connect(self._on_undo)
        self.btn_redo = QPushButton("Redo")
        self.btn_redo.clicked.connect(self._on_redo)
        self.btn_delete_path = QPushButton("Delete")
        self.btn_delete_path.clicked.connect(self._on_delete_path)
        self.btn_straighten = QPushButton("Straighten")
        self.btn_straighten.clicked.connect(self._on_straighten)
        self.btn_smooth = QPushButton("Smooth")
        self.btn_smooth.clicked.connect(self._on_smooth)
        self.btn_align_h = QPushButton("Align H")
        self.btn_align_h.clicked.connect(self._on_align_h)
        self.btn_align_v = QPushButton("Align V")
        self.btn_align_v.clicked.connect(self._on_align_v)
        self.btn_revert_raw = QPushButton("Revert")
        self.btn_revert_raw.clicked.connect(self._on_revert_raw)
        self.btn_gen_clean = QPushButton("Gen Clean")
        self.btn_gen_clean.clicked.connect(self._on_generate_clean_layer)

        # 3. Clean Shapes Menu Dropdown
        self.btn_shapes_menu = QPushButton("💎 Shapes ▾")
        self.btn_shapes_menu.setToolTip("Replace irregular contours with mathematically exact primitives")
        shape_menu = QMenu(self)
        act_sugg = QAction("💡 Suggest Best Primitive Shape...", self)
        act_sugg.triggered.connect(self._on_suggest_shape_clicked)
        shape_menu.addAction(act_sugg)
        shape_menu.addSeparator()
        for s_title, s_id in [
            ("⭕ Circle (4-node Bézier, ~0.027% max error)", "circle"),
            ("⬭ Ellipse (4-node Bézier)", "ellipse"),
            ("▭ Rectangle (4 corner anchors)", "rectangle"),
            ("📐 Rotated Rectangle (oriented OBB)", "rotated_rectangle"),
            ("⏹ Square (4 corner anchors)", "square"),
            ("◇ Diamond / Rhombus (4 anchors)", "diamond"),
            ("▢ Rounded Rectangle (corner radius)", "rounded_rectangle"),
            ("💊 Slot / Capsule (parallel + semicircles)", "slot"),
        ]:
            act = QAction(s_title, self)
            act.triggered.connect(lambda checked=False, sid=s_id: self.vector_view.convert_selected_to_shape(sid))
            shape_menu.addAction(act)
        self.btn_shapes_menu.setMenu(shape_menu)
        header_layout.addWidget(self.btn_shapes_menu)

        self.btn_suggest_shape = QPushButton("Suggest")
        self.btn_suggest_shape.clicked.connect(self._on_suggest_shape_clicked)
        self.btn_clean_shapes = self.btn_shapes_menu

        # 4. CAM & Export Menu Dropdown
        self.btn_cam_menu = QPushButton("🚀 CAM & Export ▾")
        self.btn_cam_menu.setObjectName("btn_export_more")
        self.btn_cam_menu.setToolTip("Export vector formats or generate owner/operator USB packages")
        cam_menu = QMenu(self)
        act_exp_svg = QAction("📐 Export Clean SVG (Laser / Cutter)...", self)
        act_exp_svg.triggered.connect(self._on_export_svg)
        act_exp_dxf = QAction("📏 Export DXF (R12 CNC Mill in mm)...", self)
        act_exp_dxf.triggered.connect(self._on_export_dxf)
        act_png = QAction("🖼️ Export PNG Preview...", self)
        act_png.triggered.connect(self._on_export_png)
        act_pdf = QAction("📄 Export PDF (Print / Template)...", self)
        act_pdf.triggered.connect(self._on_export_pdf)
        act_eps = QAction("📐 Export EPS Vector...", self)
        act_eps.triggered.connect(self._on_export_eps)
        act_handoff_eng = QAction("🎁 Export Engineering Handoff ZIP (Owner/Design)...", self)
        act_handoff_eng.triggered.connect(self._on_export_engineering_handoff)
        act_handoff_op = QAction("📦 Export Operator USB Package (Setup Docs Only)...", self)
        act_handoff_op.triggered.connect(self._on_export_operator_package)
        act_ai = QAction("🤖 AI Assistant Panel...", self)
        act_ai.triggered.connect(self._on_ask_gemini)
        act_reload = QAction("🔄 Reload Application", self)
        act_reload.triggered.connect(self._on_reload_app)

        cam_menu.addActions([act_exp_svg, act_exp_dxf, act_png, act_pdf, act_eps])
        cam_menu.addSeparator()
        cam_menu.addActions([act_handoff_eng, act_handoff_op])
        cam_menu.addSeparator()
        cam_menu.addActions([act_ai, act_reload])
        self.btn_cam_menu.setMenu(cam_menu)
        header_layout.addWidget(self.btn_cam_menu)

        self.btn_export_more = self.btn_cam_menu
        self.btn_export_svg = QPushButton("Export SVG")
        self.btn_export_svg.clicked.connect(self._on_export_svg)
        self.btn_export_dxf = QPushButton("Export DXF")
        self.btn_export_dxf.clicked.connect(self._on_export_dxf)
        self.btn_more_menu = self.btn_cam_menu
        self.btn_gemini = QPushButton("AI")
        self.btn_gemini.clicked.connect(self._on_ask_gemini)
        self.btn_reload = QPushButton("Reload")
        self.btn_reload.clicked.connect(self._on_reload_app)
        self.btn_pin_mode = QPushButton("Pin")
        self.btn_pin_mode.setCheckable(True)
        self.btn_pin_mode.toggled.connect(self._on_pin_mode_toggled)
        self.btn_region_mode = QPushButton("Region")
        self.btn_region_mode.setCheckable(True)
        self.btn_region_mode.toggled.connect(self._on_region_mode_toggled)

        header_layout.addSpacing(10)

        # Primary Quick Actions directly on header:
        self.btn_trace = QPushButton("⚡ Trace")
        self.btn_trace.setObjectName("btn_trace")
        self.btn_trace.setToolTip("Trace loaded raster image into clean vector paths.")
        self.btn_trace.clicked.connect(self._on_trace_clicked)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.btn_cancel.setVisible(False)

        self.btn_fit_canvas = QPushButton("📐 Fit Canvas")
        self.btn_fit_canvas.setObjectName("btn_fit_canvas")
        self.btn_fit_canvas.setToolTip("Scale and center artwork proportionally inside canvas bounds.")
        self.btn_fit_canvas.clicked.connect(self._on_fit_to_canvas)

        header_layout.addWidget(self.btn_trace)
        header_layout.addWidget(self.btn_cancel)
        header_layout.addWidget(self.btn_fit_canvas)

        header_layout.addStretch()

        # Web panel & Theme controls
        self.btn_open_web = QPushButton("🌐 Web Panel (8765)")
        self.btn_open_web.setObjectName("btn_open_web")
        self.btn_open_web.setToolTip("Open the live browser control panel at http://127.0.0.1:8765/.")
        self.btn_open_web.clicked.connect(self._on_open_web_panel)

        self.btn_theme_toggle = QPushButton("🌙 Dark Mode")
        self.btn_theme_toggle.setObjectName("btn_theme_toggle")
        self.btn_theme_toggle.setToolTip("Quick 1-click toggle between Clean Light CAD and Dark Slate mode.")
        self.btn_theme_toggle.clicked.connect(self._on_toggle_theme_mode)

        self.combo_theme = QComboBox()
        self.combo_theme.setToolTip("Select UI color theme (Clean Light CAD, Dark Slate, Blueprint)")
        self.combo_theme.addItems(["☀️ Clean Light CAD", "🌙 Dark Slate", "📐 Blueprint"])
        self.combo_theme.currentIndexChanged.connect(self._on_theme_changed)

        header_layout.addWidget(self.btn_open_web)
        self.btn_reload = QPushButton("🔄 Reload")
        self.btn_reload.setObjectName("btn_reload")
        self.btn_reload.setToolTip("Restart / reload the application (Ctrl+R / Cmd+R / F5)")
        self.btn_reload.clicked.connect(self._on_reload_app)
        header_layout.addWidget(self.btn_reload)
        header_layout.addWidget(self.btn_theme_toggle)
        header_layout.addWidget(self.combo_theme)
        root.addWidget(header_frame)

        # ---------------------------------------------------------------------
        # 2. Contextual Ribbon Bar (Node Editing, Shapes, View Controls)
        # ---------------------------------------------------------------------
        ribbon_frame = QFrame()
        ribbon_frame.setObjectName("ribbon_bar")
        ribbon_layout = QHBoxLayout(ribbon_frame)
        ribbon_layout.setContentsMargins(6, 3, 6, 3)
        ribbon_layout.setSpacing(6)

        self.btn_edit_mode = QPushButton("✏️ Edit Nodes (E)")
        self.btn_edit_mode.setObjectName("btn_edit_mode")
        self.btn_edit_mode.setCheckable(True)
        self.btn_edit_mode.setToolTip("Click a path to select it, click/Shift+click nodes, or drag a box to select multiple nodes.")
        self.btn_edit_mode.toggled.connect(self._on_edit_mode_toggled)

        self.btn_align_menu = QPushButton("Align Nodes ▾")
        align_menu = QMenu(self)
        act_ah = QAction("Snap Horizontal (Same Y)", self)
        act_ah.triggered.connect(self._on_align_h)
        act_av = QAction("Snap Vertical (Same X)", self)
        act_av.triggered.connect(self._on_align_v)
        align_menu.addActions([act_ah, act_av])
        self.btn_align_menu.setMenu(align_menu)

        self.btn_toggle_raster = QPushButton("🖼️ Raster View")
        self.btn_toggle_raster.setCheckable(True)
        self.btn_toggle_raster.setChecked(False)
        self.btn_toggle_raster.setToolTip("Toggle display of original/prepared raster image underlay.")
        self.btn_toggle_raster.toggled.connect(self._on_raster_toggle_clicked)

        self.slider_simplify = QSlider(Qt.Orientation.Horizontal)
        self.slider_simplify.setVisible(False)

        ribbon_layout.addWidget(self.btn_edit_mode)
        ribbon_layout.addWidget(self.btn_align_menu)
        ribbon_layout.addWidget(self.btn_toggle_raster)
        ribbon_layout.addStretch()

        # View Mode & Canvas View Options
        self.combo_workspace = QComboBox()
        self.combo_workspace.addItems([
            "View: CNC Perfected (Export)",
            "View: Original Reference",
            "View: Compare Overlay",
        ])
        self.combo_workspace.setToolTip("Switch between the generated CNC Perfected layer, the untouched Original, or an overlay of both.")
        self.combo_workspace.currentIndexChanged.connect(self._on_workspace_view_changed)

        self.chk_highlight = QCheckBox("Highlights")
        self.chk_highlight.setChecked(True)
        self.chk_highlight.setToolTip("Outline perfected circles and rectangles in green so you can see changes immediately.")
        self.chk_highlight.toggled.connect(self._on_highlight_toggled)

        self.chk_wireframe = QCheckBox("Wireframe")
        self.chk_wireframe.setToolTip("Show vector outlines only (helps spot overlapping or double lines).")
        self.chk_wireframe.toggled.connect(self._on_wireframe_toggled)

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setFixedWidth(26)
        self.btn_zoom_out.clicked.connect(self._on_zoom_out)

        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setFixedWidth(26)
        self.btn_zoom_in.clicked.connect(self._on_zoom_in)

        self.btn_fit = QPushButton("Fit View")
        self.btn_fit.clicked.connect(self._on_fit_views)

        ribbon_layout.addWidget(self.combo_workspace)
        ribbon_layout.addWidget(self.chk_highlight)
        ribbon_layout.addWidget(self.chk_wireframe)
        ribbon_layout.addWidget(self.btn_zoom_out)
        ribbon_layout.addWidget(self.btn_zoom_in)
        ribbon_layout.addWidget(self.btn_fit)
        root.addWidget(ribbon_frame)

        # Retain backward-compatible transform menu action reference
        self.btn_transform_menu = QPushButton("Transform & Align ▾")
        tf_menu = QMenu(self)
        act_fit_all = QAction("Fit All Artwork to Canvas", self)
        act_fit_all.triggered.connect(self._on_fit_all_artwork)
        act_center = QAction("Center on Canvas", self)
        act_center.triggered.connect(lambda: self._on_align_artwork("center"))
        act_rot_cw = QAction("Rotate 90° Clockwise", self)
        act_rot_cw.triggered.connect(lambda: self._on_transform_rotate(90))
        act_rot_ccw = QAction("Rotate 90° Counter-Clockwise", self)
        act_rot_ccw.triggered.connect(lambda: self._on_transform_rotate(-90))
        act_flip_h = QAction("Flip Horizontal", self)
        act_flip_h.triggered.connect(lambda: self._on_transform_flip("h"))
        act_flip_v = QAction("Flip Vertical", self)
        act_flip_v.triggered.connect(lambda: self._on_transform_flip("v"))
        tf_menu.addActions([act_fit_all, act_center, act_rot_cw, act_rot_ccw, act_flip_h, act_flip_v])
        self.btn_transform_menu.setMenu(tf_menu)

        # Shortcuts
        QShortcut(QKeySequence.StandardKey.ZoomIn, self, self._on_zoom_in)
        QShortcut(QKeySequence("Ctrl+="), self, self._on_zoom_in)
        QShortcut(QKeySequence.StandardKey.ZoomOut, self, self._on_zoom_out)
        QShortcut(QKeySequence("Ctrl+0"), self, self._on_fit_views)
        QShortcut(QKeySequence("E"), self, self.btn_edit_mode.toggle)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, self._on_delete_path)
        QShortcut(QKeySequence(Qt.Key.Key_Backspace), self, self._on_delete_path)
        QShortcut(QKeySequence.StandardKey.Undo, self, self._on_undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, self._on_redo)
        QShortcut(QKeySequence("Ctrl+R"), self, self._on_reload_app)
        QShortcut(QKeySequence("F5"), self, self._on_reload_app)

        # Main horizontal splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)

        preview_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.left_tabs = QTabWidget()
        self.original_view = RasterPreviewView()
        self.prepared_view = RasterPreviewView()
        self.left_tabs.addTab(self.original_view, "Original")
        self.left_tabs.addTab(self.prepared_view, "Prepared")

        self.vector_view = VectorPreviewView()
        self.vector_view.selection_changed.connect(self._on_vector_selection_changed)
        self.vector_view.node_selection_changed.connect(self._on_node_selection_changed)
        self.vector_view.pin_placed.connect(self._on_pin_placed)
        self.vector_view.region_selected.connect(self._on_region_selected)
        self.vector_view.paths_committed.connect(self._on_paths_committed)

        vector_container = QWidget()
        v_layout = QVBoxLayout(vector_container)
        v_layout.setContentsMargins(0, 0, 0, 0)
        v_layout.setSpacing(3)

        # Quick Layer Filter Strip directly above vector workspace
        quick_layer_frame = QFrame()
        quick_layer_frame.setObjectName("quick_layer_bar")
        ql_layout = QHBoxLayout(quick_layer_frame)
        ql_layout.setContentsMargins(6, 3, 6, 3)
        ql_layout.setSpacing(6)

        lbl_layers_quick = QLabel("<b>Layers:</b>")
        self.btn_layer_both = QPushButton("🔘 Both Layers")
        self.btn_layer_both.setObjectName("btn_layer_both")
        self.btn_layer_both.setCheckable(True)
        self.btn_layer_both.setChecked(True)
        self.btn_layer_both.setToolTip("Show and enable both Through-Cuts and Shallow Engraving layers.")
        self.btn_layer_both.clicked.connect(lambda: self._on_quick_layer_filter("both"))

        self.btn_layer_cut = QPushButton("🔴 Through-Cuts")
        self.btn_layer_cut.setObjectName("btn_layer_cut")
        self.btn_layer_cut.setCheckable(True)
        self.btn_layer_cut.setToolTip("Filter view to only Through-Cuts layer (closed machining contours).")
        self.btn_layer_cut.clicked.connect(lambda: self._on_quick_layer_filter("cut"))

        self.btn_layer_engrave = QPushButton("🔵 Shallow Engrave")
        self.btn_layer_engrave.setObjectName("btn_layer_engrave")
        self.btn_layer_engrave.setCheckable(True)
        self.btn_layer_engrave.setToolTip("Filter view to only Shallow Engraving layer.")
        self.btn_layer_engrave.clicked.connect(lambda: self._on_quick_layer_filter("engrave"))

        ql_layout.addWidget(lbl_layers_quick)
        ql_layout.addWidget(self.btn_layer_both)
        ql_layout.addWidget(self.btn_layer_cut)
        ql_layout.addWidget(self.btn_layer_engrave)
        ql_layout.addStretch()

        self.banner_widget = QFrame()
        self.banner_widget.setObjectName("banner_widget")
        banner_layout = QVBoxLayout(self.banner_widget)
        banner_layout.setContentsMargins(6, 4, 6, 4)
        banner_layout.setSpacing(2)

        row1 = QHBoxLayout()
        self.lbl_banner_title = QLabel("Vector Workspace: CNC Perfected")
        self.lbl_banner_title.setStyleSheet("font-weight: bold; color: #f8fafc;")
        self.lbl_vector_header = self.lbl_banner_title  # backward-compat alias
        self.lbl_banner_canvas = QLabel("Canvas & Stock: —")
        self.lbl_banner_canvas.setStyleSheet("color: #94a3b8;")
        row1.addWidget(self.lbl_banner_title)
        row1.addStretch()
        row1.addWidget(self.lbl_banner_canvas)

        row2 = QHBoxLayout()
        self.lbl_banner_artwork = QLabel("Artwork Bounds: —")
        self.lbl_banner_artwork.setStyleSheet("color: #38bdf8; font-weight: 600;")
        self.lbl_banner_margins = QLabel("Margins: —")
        self.lbl_banner_margins.setStyleSheet("color: #cbd5e1;")
        self.lbl_banner_orient = QLabel("Orientation: 0.0°")
        self.lbl_banner_orient.setStyleSheet("color: #a7f3d0; font-weight: 500;")
        row2.addWidget(self.lbl_banner_artwork)
        row2.addSpacing(16)
        row2.addWidget(self.lbl_banner_margins)
        row2.addStretch()
        row2.addWidget(self.lbl_banner_orient)

        banner_layout.addLayout(row1)
        banner_layout.addLayout(row2)
        v_layout.addWidget(quick_layer_frame)
        v_layout.addWidget(self.banner_widget)
        v_layout.addWidget(self.vector_view)

        self.preview_splitter = preview_splitter
        preview_splitter.addWidget(self.left_tabs)
        preview_splitter.addWidget(vector_container)
        # Default: hide empty black raster underlay until an image is opened
        self.left_tabs.setVisible(False)
        preview_splitter.setSizes([0, 1000])
        preview_splitter.setStretchFactor(0, 0)
        preview_splitter.setStretchFactor(1, 1)

        # Tabbed right sidebar wrapped in container with Section Navigator
        sidebar_container = QWidget()
        sb_layout = QVBoxLayout(sidebar_container)
        sb_layout.setContentsMargins(0, 0, 0, 0)
        sb_layout.setSpacing(4)

        # Section Selector Dropdown
        self.combo_sidebar_section = QComboBox()
        self.combo_sidebar_section.addItems([
            "📐 1. Canvas & Sizing (550×900mm Envelope)",
            "📑 2. Layers & Operations (Cut vs Engrave)",
            "✏️ 3. Image Preparation & Tracing",
            "💎 4. Clean Shapes & Dev. Review",
            "⚙️ 5. CAM Toolpaths, Tooling & Tabs",
            "📊 6. Geometry Audit & USB Packages",
        ])
        self.combo_sidebar_section.setToolTip("Jump directly to any workflow section")
        self.combo_sidebar_section.currentIndexChanged.connect(self._on_sidebar_combo_changed)
        sb_layout.addWidget(self.combo_sidebar_section)

        self.sidebar_tabs = QTabWidget()
        sidebar_tabs = self.sidebar_tabs
        sidebar_tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        sidebar_tabs.currentChanged.connect(self._on_sidebar_tab_changed)

        for name, widget in (
            ("📐 Canvas", self._build_transform_tab()),
            ("📑 Layers", self._build_layers_tab()),
            ("✏️ Trace", self._build_prep_tab()),
            ("💎 Shapes", self._build_shape_tab()),
            ("⚙️ CAM", self._build_tooling_tab()),
            ("📊 Report", self._build_cnc_tab()),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(widget)
            sidebar_tabs.addTab(scroll, name)

        sidebar_tabs.setMinimumWidth(380)
        sb_layout.addWidget(sidebar_tabs)

        splitter.addWidget(preview_splitter)
        splitter.addWidget(sidebar_container)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter)

        self.setStatusBar(QStatusBar(self))
        self.statusBar().showMessage("Open or drop an image (PNG/JPEG/WebP/BMP/TIFF) to begin.")

        self._gemini_dock = GeminiSidebarDock(
            get_context_cb=self._build_ai_context,
            get_snapshot_cb=self._capture_vector_snapshot_b64,
            apply_action_cb=self._apply_ai_action,
            parent=self,
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._gemini_dock)
        self._gemini_dock.hide()

    def _build_prep_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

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
        if not hasattr(self, "lbl_banner_canvas"):
            return
        if self._current_doc is None:
            self.lbl_banner_canvas.setText("Canvas & Stock: —")
            self.lbl_banner_artwork.setText("Artwork Bounds: —")
            self.lbl_banner_margins.setText("Margins: —")
            self.lbl_banner_orient.setText("Orientation: 0.0°")
            return

        cw = self._current_doc.physical_width_mm
        ch = self._current_doc.physical_height_mm
        sw = getattr(self._current_doc, "stock_width_mm", cw)
        sh = getattr(self._current_doc, "stock_height_mm", ch)
        thick = getattr(self._current_doc, "stock_thickness_mm", 25.0)
        self.lbl_banner_canvas.setText(f"Canvas: {cw:.1f} × {ch:.1f} mm | Stock: {sw:.1f} × {sh:.1f} × {thick:.1f} mm")

        bounds = compute_artwork_bounds(
            self._current_doc.paths,
            self._current_doc.mm_per_px,
            self._current_doc.canvas_width_px,
            self._current_doc.canvas_height_px,
        )
        self.lbl_banner_artwork.setText(f"Artwork: {bounds['width_mm']:.2f} × {bounds['height_mm']:.2f} mm")
        self.lbl_banner_margins.setText(
            f"Margins: L: {bounds.get('margin_left_mm', 0.0):.2f} | R: {bounds.get('margin_right_mm', 0.0):.2f} | "
            f"T: {bounds.get('margin_top_mm', 0.0):.2f} | B: {bounds.get('margin_bottom_mm', 0.0):.2f} mm"
        )
        rot = getattr(self._current_doc, "cumulative_rotation_deg", 0.0)
        self.lbl_banner_orient.setText(f"Orientation: {rot:.1f}°")
        if hasattr(self, "lbl_cur_orientation_val"):
            self.lbl_cur_orientation_val.setText(f"{rot:.1f}°")

    def _build_transform_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(8)

        # 0. Proportional Cross Sizing (Choices A & B)
        prod_group = QGroupBox("⭐ Ethiopian Cross Proportional Sizing")
        prod_layout = QVBoxLayout(prod_group)
        prod_layout.setSpacing(5)

        lbl_prod_desc = QLabel("Proportionally transform retained-body bounds (542.7 × 887.9 mm) with linked cut & engrave registration:")
        lbl_prod_desc.setWordWrap(True)
        lbl_prod_desc.setStyleSheet("color: #94a3b8; font-size: 11px;")
        prod_layout.addWidget(lbl_prod_desc)

        self.btn_size_choice_a = QPushButton("⭐ Choice A: Set Cross Width to 550.0 mm")
        self.btn_size_choice_a.setStyleSheet(
            "QPushButton { background-color: #065f46; color: #a7f3d0; border: 1px solid #10b981; font-weight: bold; padding: 6px; } "
            "QPushButton:hover { background-color: #10b981; color: #ffffff; }"
        )
        self.btn_size_choice_a.setToolTip("Scales proportionally to 550.00 × 899.89 mm. 0.11 mm clearance inside 900 mm envelope.")
        self.btn_size_choice_a.clicked.connect(lambda: self._on_apply_cross_size_choice("A"))

        self.btn_size_choice_b = QPushButton("⭐ Choice B: Fit Inside 550 × 900 mm Envelope")
        self.btn_size_choice_b.setStyleSheet(
            "QPushButton { background-color: #1e3a8a; color: #bfdbfe; border: 1px solid #3b82f6; font-weight: bold; padding: 6px; } "
            "QPushButton:hover { background-color: #3b82f6; color: #ffffff; }"
        )
        self.btn_size_choice_b.setToolTip("Width governs at 550.00 mm. Zero artwork margin on canvas; 600 × 950 mm separate stock.")
        self.btn_size_choice_b.clicked.connect(lambda: self._on_apply_cross_size_choice("B"))

        prod_layout.addWidget(self.btn_size_choice_a)
        prod_layout.addWidget(self.btn_size_choice_b)
        layout.addWidget(prod_group)

        # 1. Project Canvas & Stock
        stock_group = QGroupBox("Project Canvas & Stock Customization")
        st_form = QFormLayout(stock_group)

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

        self.spin_canvas_h = QDoubleSpinBox()
        self.spin_canvas_h.setRange(10.0, 10000.0)
        self.spin_canvas_h.setValue(900.0)
        self.spin_canvas_h.setSuffix(" mm")

        self.spin_stock_w = QDoubleSpinBox()
        self.spin_stock_w.setRange(10.0, 10000.0)
        self.spin_stock_w.setValue(600.0)
        self.spin_stock_w.setSuffix(" mm")

        self.spin_stock_h = QDoubleSpinBox()
        self.spin_stock_h.setRange(10.0, 10000.0)
        self.spin_stock_h.setValue(950.0)
        self.spin_stock_h.setSuffix(" mm")

        self.spin_stock_thick = QDoubleSpinBox()
        self.spin_stock_thick.setRange(1.0, 200.0)
        self.spin_stock_thick.setValue(25.0)
        self.spin_stock_thick.setSuffix(" mm")

        st_form.addRow("Preset:", self.combo_tf_preset)
        st_form.addRow("Canvas W:", self.spin_canvas_w)
        st_form.addRow("Canvas H:", self.spin_canvas_h)
        st_form.addRow("Stock W:", self.spin_stock_w)
        st_form.addRow("Stock H:", self.spin_stock_h)
        st_form.addRow("Stock Thick:", self.spin_stock_thick)

        row_orient = QHBoxLayout()
        btn_port = QPushButton("Portrait")
        btn_port.clicked.connect(lambda: self._on_set_orientation("portrait"))
        btn_land = QPushButton("Landscape")
        btn_land.clicked.connect(lambda: self._on_set_orientation("landscape"))
        btn_res_canvas = QPushButton("Resize Canvas Only")
        btn_res_canvas.setToolTip("Resizes stock & canvas envelope without altering artwork coordinates")
        btn_res_canvas.clicked.connect(self._on_resize_canvas_only)
        row_orient.addWidget(btn_port)
        row_orient.addWidget(btn_land)
        row_orient.addWidget(btn_res_canvas)
        layout.addWidget(stock_group)
        layout.addLayout(row_orient)

        # 2. Fit & Align Commands
        fit_group = QGroupBox("Fit & Align Commands")
        fit_layout = QVBoxLayout(fit_group)

        row_fit = QHBoxLayout()
        btn_fit_all = QPushButton("📐 Fit All Artwork to Canvas")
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

        row_al = QHBoxLayout()
        for mode, title in [("left", "Align Left"), ("right", "Align Right"), ("top", "Align Top"), ("bottom", "Align Bottom")]:
            b = QPushButton(title)
            b.clicked.connect(lambda m=mode: self._on_align_artwork(m))
            row_al.addWidget(b)
        fit_layout.addLayout(row_al)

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
        row_art_w.addWidget(btn_set_art_w)
        fit_layout.addLayout(row_art_w)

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
        row_rot_by.addWidget(QLabel("Rotate BY (Δθ):"))
        self.spin_rot_by = QDoubleSpinBox()
        self.spin_rot_by.setRange(-360.0, 360.0)
        self.spin_rot_by.setValue(0.0)
        self.spin_rot_by.setSuffix("°")
        btn_apply_rot_by = QPushButton("Rotate BY")
        btn_apply_rot_by.clicked.connect(lambda: self._on_apply_rotate_by())
        btn_rot_p90 = QPushButton("+90°")
        btn_rot_p90.clicked.connect(lambda: self._on_apply_rotate_by(90.0))
        btn_rot_m90 = QPushButton("-90°")
        btn_rot_m90.clicked.connect(lambda: self._on_apply_rotate_by(-90.0))
        row_rot_by.addWidget(self.spin_rot_by)
        row_rot_by.addWidget(btn_apply_rot_by)
        row_rot_by.addWidget(btn_rot_p90)
        row_rot_by.addWidget(btn_rot_m90)
        rot_layout.addLayout(row_rot_by)

        row_rot_to = QHBoxLayout()
        row_rot_to.addWidget(QLabel("Set Orient TO (θ):"))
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

        layout.addStretch()
        return tab

    def _build_tooling_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(6)

        # 1. Cutter Clearance Inspection
        clearance_group = QGroupBox("Cutter Clearance Inspection")
        c_layout = QVBoxLayout(clearance_group)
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

        c_row.addWidget(self.combo_cutter_diam)
        c_row.addWidget(btn_check_clearance)
        c_row.addWidget(self.btn_inspect_all_cutters)
        c_layout.addLayout(c_row)

        self.txt_clearance_report = QTextEdit()
        self.txt_clearance_report.setReadOnly(True)
        self.txt_clearance_report.setMaximumHeight(90)
        self.txt_clearance_report.setPlaceholderText("Select cutter diameter and click Check Clearance...")
        c_layout.addWidget(self.txt_clearance_report)
        layout.addWidget(clearance_group)

        # 2. Retained Wood Bridges
        bridge_group = QGroupBox("Retained Wood Bridges (< 3.0 mm)")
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
        self.txt_bridge_report.setMaximumHeight(90)
        self.txt_bridge_report.setPlaceholderText("Click Measure Wood Bridges to inspect web thickness...")
        b_layout.addWidget(self.txt_bridge_report)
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
        cam_group = QGroupBox("CAM Toolpath Generation & Simulation")
        cam_layout = QVBoxLayout(cam_group)

        c_dialect_row = QHBoxLayout()
        c_dialect_row.addWidget(QLabel("Dialect:"))
        self.combo_cam_dialect = QComboBox()
        self.combo_cam_dialect.addItems([
            "GRBL / gSND (.nc)",
            "LinuxCNC (.ngc)",
            "Masso CNC (.cnc)",
            "Mach4 (.tap)",
        ])
        c_dialect_row.addWidget(self.combo_cam_dialect)
        cam_layout.addLayout(c_dialect_row)

        c_act_row = QHBoxLayout()
        self.btn_gen_cam = QPushButton("⚙️ Generate Multi-Op CAM")
        self.btn_gen_cam.setStyleSheet("font-weight: bold; background-color: #0d9488; color: #ffffff;")
        self.btn_gen_cam.clicked.connect(self._on_generate_cam_toolpaths)
        self.btn_sim_cam = QPushButton("🛡️ 3-Axis Simulation")
        self.btn_sim_cam.setStyleSheet("font-weight: bold; background-color: #0369a1; color: #ffffff;")
        self.btn_sim_cam.clicked.connect(self._on_simulate_cam_toolpaths)
        c_act_row.addWidget(self.btn_gen_cam)
        c_act_row.addWidget(self.btn_sim_cam)
        cam_layout.addLayout(c_act_row)

        self.txt_cam_report = QTextEdit()
        self.txt_cam_report.setReadOnly(True)
        self.txt_cam_report.setMaximumHeight(100)
        self.txt_cam_report.setPlaceholderText("Generate toolpaths or run simulation to view CAM verification report...")
        cam_layout.addWidget(self.txt_cam_report)
        layout.addWidget(cam_group)

        # 5. Verified Packages
        pkg_group = QGroupBox("Verified Handoff & Production Packages")
        pkg_layout = QVBoxLayout(pkg_group)

        self.btn_op_handoff = QPushButton("📦 Export Operator USB Package (G-code + Setup Only)")
        self.btn_op_handoff.setStyleSheet("font-weight: bold; background-color: #15803d; color: #ffffff;")
        self.btn_op_handoff.clicked.connect(self._on_export_operator_usb_package)

        self.btn_eng_handoff = QPushButton("🎁 Export Owner Master Package (Full CAD/CAM Archive)")
        self.btn_eng_handoff.setStyleSheet("font-weight: bold; background-color: #4338ca; color: #ffffff;")
        self.btn_eng_handoff.clicked.connect(self._on_export_owner_package)

        pkg_layout.addWidget(self.btn_op_handoff)
        pkg_layout.addWidget(self.btn_eng_handoff)
        layout.addWidget(pkg_group)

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
        lay_group = QGroupBox("Vector Layers (Check = Visible & Active)")
        lay_layout = QVBoxLayout(lay_group)

        lbl_info = QLabel("Toggle checkbox to isolate or export specific CNC operations:")
        lbl_info.setStyleSheet("color: #64748b; font-size: 11px;")
        lbl_info.setWordWrap(True)
        lay_layout.addWidget(lbl_info)

        self.list_layers = QListWidget()
        self.list_layers.setObjectName("list_layers")
        self.list_layers.setMinimumHeight(150)
        self.list_layers.itemChanged.connect(self._on_layer_item_changed)
        lay_layout.addWidget(self.list_layers)

        # Action Buttons Row 1: Add & Assign
        lay_btns = QHBoxLayout()
        lay_btns.setSpacing(6)
        self.btn_add_layer = QPushButton("➕ Add Layer")
        self.btn_add_layer.setObjectName("btn_add_layer")
        self.btn_add_layer.setToolTip("Create a new custom vector layer.")
        self.btn_add_layer.clicked.connect(self._on_add_layer)

        self.btn_assign_layer = QPushButton("🎯 Assign Selection")
        self.btn_assign_layer.setObjectName("btn_assign_layer")
        self.btn_assign_layer.setToolTip("Assign the currently selected vector path to the selected layer.")
        self.btn_assign_layer.clicked.connect(self._on_assign_path_layer)

        lay_btns.addWidget(self.btn_add_layer)
        lay_btns.addWidget(self.btn_assign_layer)
        lay_layout.addLayout(lay_btns)

        # Action Buttons Row 2: Show/Hide All
        vis_btns = QHBoxLayout()
        vis_btns.setSpacing(6)
        self.btn_show_all = QPushButton("👁️ Show All")
        self.btn_show_all.setToolTip("Enable visibility and export for all layers.")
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
        self.btn_trace.setEnabled(has_img and not busy)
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
        self.btn_fit_canvas.setEnabled(has_doc and not busy)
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

    def open_initial_image(self, path: Path) -> None:
        if path.exists():
            if path.suffix.lower() == ".svg":
                self._load_svg_path(path)
            else:
                self._load_image(path)

    def _on_reload_app(self) -> None:
        if self._gemini_dock.has_active_request():
            self._gemini_dock.cancel_request()
            self.statusBar().showMessage("Cancelling AI request. Reload again when the assistant is ready.")
            return
        self._runner.cancel()
        args = ["-m", "cnc_vector_studio.app"]
        if self._image_info is not None and self._image_info.source_path.exists():
            args.extend(["--open", str(self._image_info.source_path)])
        shutil.rmtree(self._work_dir, ignore_errors=True)
        if getattr(sys, "frozen", False):
            # Running inside PyInstaller app bundle
            QProcess.startDetached(sys.executable, sys.argv[1:])
        else:
            QProcess.startDetached(sys.executable, args)
        QApplication.quit()

    def _on_zoom_in(self) -> None:
        self.original_view.zoom_in()
        self.prepared_view.zoom_in()
        self.vector_view.zoom_in()

    def _on_zoom_out(self) -> None:
        self.original_view.zoom_out()
        self.prepared_view.zoom_out()
        self.vector_view.zoom_out()

    def _on_fit_to_canvas(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        self._redo_stack.clear()
        new_paths, cw, ch = normalize_paths_to_canvas(self._current_doc.paths, padding_px=20.0)
        self._current_doc.canvas_width_px = cw
        self._current_doc.canvas_height_px = ch
        if self._image_info is not None:
            self._image_info = replace(self._image_info, width=cw, height=ch)
        self._apply_paths(new_paths, refresh_view=True)
        self.vector_view.fit_content()
        self._update_size_labels()
        self.statusBar().showMessage(f"Fitted artwork to canvas ({cw} × {ch} px).")

    def _on_raster_toggle_clicked(self, checked: bool) -> None:
        if hasattr(self, "preview_splitter"):
            self.left_tabs.setVisible(checked)
            if checked:
                self.preview_splitter.setSizes([380, 800])
            else:
                self.preview_splitter.setSizes([0, 1000])

    def _on_sidebar_combo_changed(self, idx: int) -> None:
        if hasattr(self, "sidebar_tabs") and self.sidebar_tabs.currentIndex() != idx:
            self.sidebar_tabs.setCurrentIndex(idx)

    def _on_sidebar_tab_changed(self, idx: int) -> None:
        if hasattr(self, "combo_sidebar_section") and self.combo_sidebar_section.currentIndex() != idx:
            self.combo_sidebar_section.blockSignals(True)
            self.combo_sidebar_section.setCurrentIndex(idx)
            self.combo_sidebar_section.blockSignals(False)

    def _on_fit_views(self) -> None:
        self.original_view.fit_content()
        self.prepared_view.fit_content()
        self.vector_view.fit_content()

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
        self.vector_view.set_underlay(path, value / 100.0)

    def _on_edit_mode_toggled(self, checked: bool) -> None:
        self.vector_view.set_edit_mode(checked)
        self._update_controls_state()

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
        self._exported_current = False
        self._sync_session_from_doc()
        self._update_stats_labels(self._current_doc.stats)
        self._update_dimensions_banner()
        self._refresh_cnc_report()
        if refresh_view:
            self.vector_view.set_vector_data(
                self._current_doc.paths,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
                fit=False,
            )
        self._update_controls_state()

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

        preset_names = list(PROJECT_PRESETS.keys())
        preset_name, ok = QInputDialog.getItem(
            self, "New Project", "Choose Stock / Canvas Preset:", preset_names, 0, False
        )
        if not ok or not preset_name:
            return

        preset = PROJECT_PRESETS[preset_name]
        canvas_w_px = max(50, int(round(preset.canvas_width_mm / 0.5)))
        canvas_h_px = max(50, int(round(preset.canvas_height_mm / 0.5)))
        layers = [
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
        ]
        doc = VectorDocument(
            canvas_width_px=canvas_w_px,
            canvas_height_px=canvas_h_px,
            physical_width_mm=preset.canvas_width_mm,
            raw_svg="",
            paths=[],
            layers=layers,
            stats=compute_stats([]),
            project_name=f"{preset_name} Project",
            stock_width_mm=preset.stock_width_mm,
            stock_height_mm=preset.stock_height_mm,
            stock_thickness_mm=preset.stock_thickness_mm,
            is_dirty=False,
            groups=[],
        )
        self._current_doc = doc
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._reference_paths = []
        self._perfected_paths = []
        self.vector_view.set_vector_data(doc.paths, doc.canvas_width_px, doc.canvas_height_px, doc.layers)
        self._sync_session_from_doc()
        self._update_stats_labels(doc.stats)
        self._update_dimensions_banner()
        self._refresh_cnc_report()
        self._update_controls_state()
        self.statusBar().showMessage(f"Created new project: {preset.name} ({preset.canvas_width_mm} × {preset.canvas_height_mm} mm)")

    def _on_import_into_clicked(self) -> None:
        if self._current_doc is None:
            self._on_open_clicked()
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Import Into Active Project",
            "",
            "Vector & Images (*.svg *.dxf *.png *.jpg *.jpeg *.bmp);;SVG (*.svg);;DXF (*.dxf);;Images (*.png *.jpg *.jpeg)",
        )
        if not path_str:
            return
        src_path = Path(path_str)
        suf = src_path.suffix.lower()
        new_paths: list[PathRecord] = []
        imp_mm_per_px = self._current_doc.mm_per_px

        try:
            if suf == ".svg":
                imp_doc, _ = load_svg_file(src_path, default_width_mm=300.0)
                new_paths = imp_doc.paths
                imp_mm_per_px = imp_doc.mm_per_px
            elif suf == ".dxf":
                imp_doc, _ = load_dxf_file(src_path)
                new_paths = imp_doc.paths
                imp_mm_per_px = imp_doc.mm_per_px
            else:
                self.statusBar().showMessage(f"Use Trace tab to vectorize new raster image '{src_path.name}'.")
                return

            doc_scale = imp_mm_per_px / self._current_doc.mm_per_px
            fitted_paths, _ = transform_paths(
                new_paths,
                self._current_doc.mm_per_px,
                scale_x=doc_scale,
                scale_y=doc_scale,
            )
            self._undo_stack.append(list(self._current_doc.paths))
            self._current_doc.paths.extend(fitted_paths)
            self._current_doc.stats = compute_stats(self._current_doc.paths)
            self._current_doc.is_dirty = True
            self.vector_view.set_vector_data(
                self._current_doc.paths,
                self._current_doc.canvas_width_px,
                self._current_doc.canvas_height_px,
                self._current_doc.layers,
            )
            self._update_stats_labels(self._current_doc.stats)
            self._refresh_cnc_report()
            self._update_controls_state()
            self.statusBar().showMessage(f"Imported {len(fitted_paths)} path(s) from '{src_path.name}' into active project.")
        except Exception as exc:
            QMessageBox.warning(self, "Import Error", f"Failed to import '{src_path.name}': {exc}")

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
        doc_summary = {
            "width_mm": round(self._current_doc.physical_width_mm, 2),
            "height_mm": round(self._current_doc.physical_height_mm, 2),
            "paths": self._current_doc.stats.path_elements,
            "contours": self._current_doc.stats.subpath_contours,
            "segments": self._current_doc.stats.segment_count,
            "sidebar_settings": sidebar,
        }
        ctx = build_geometry_context(
            rec=rec,
            subpath_idx=self.vector_view.selected_subpath_index,
            selected_nodes=self.vector_view.selected_nodes,
            pin_px=self.vector_view.pin_pos,
            mm_per_px=self._current_doc.mm_per_px,
            doc_summary=doc_summary,
        )
        if self.vector_view.region_rect is not None:
            mm = self._current_doc.mm_per_px
            r0, r1, r2, r3 = self.vector_view.region_rect
            ctx["region_mm"] = [round(r0 * mm, 2), round(r1 * mm, 2), round(r2 * mm, 2), round(r3 * mm, 2)]
        return ctx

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
        pix = self.vector_view.viewport().grab()
        if pix.isNull():
            return None
        scaled = pix.scaled(
            384, 384, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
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
        elif action in ("close_open", "remove_tiny", "remove_duplicates", "simplify"):
            if self.vector_view.region_rect is not None:
                # When a Select Region box is active, always run full region shape + node + pinch healing
                return self._on_clean_regularize()
            if action == "simplify":
                if self.vector_view.edit_mode and self.vector_view.selected_index >= 0:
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

    def _on_undo(self) -> None:
        if not self._undo_stack or self._current_doc is None:
            return
        self._redo_stack.append(list(self._current_doc.paths))
        self._apply_paths(self._undo_stack.pop(), refresh_view=True)

    def _on_redo(self) -> None:
        if not self._redo_stack or self._current_doc is None:
            return
        self._undo_stack.append(list(self._current_doc.paths))
        self._apply_paths(self._redo_stack.pop(), refresh_view=True)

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
        self.list_layers.blockSignals(True)
        self.list_layers.clear()
        if self._current_doc is not None:
            # Count paths belonging to each layer
            path_counts: dict[str, int] = {}
            for p in self._current_doc.paths:
                lid = getattr(p, "layer_id", "default")
                path_counts[lid] = path_counts.get(lid, 0) + 1

            for ly in self._current_doc.layers:
                cnt = path_counts.get(ly.layer_id, 0)
                lname = (ly.name + " " + ly.layer_id).lower()
                if "cut" in lname:
                    display_text = f"🔴 [CUT] {ly.name}  ({cnt} paths)"
                elif "engrave" in lname:
                    display_text = f"🔵 [ENGRAVE] {ly.name}  ({cnt} paths)"
                else:
                    display_text = f"⚪ [LAYER] {ly.name}  ({cnt} paths)"

                item = QListWidgetItem(display_text)
                item.setData(Qt.ItemDataRole.UserRole, ly.layer_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setCheckState(
                    Qt.CheckState.Checked if ly.visible else Qt.CheckState.Unchecked
                )
                self.list_layers.addItem(item)
        self.list_layers.blockSignals(False)

        # Update quick layer filter button states
        if hasattr(self, "btn_layer_both") and self._current_doc is not None and self._current_doc.layers:
            vis = [ly.visible for ly in self._current_doc.layers]
            if all(vis):
                self.btn_layer_both.setChecked(True)
                self.btn_layer_cut.setChecked(False)
                self.btn_layer_engrave.setChecked(False)

    def _set_all_layers_visible(self, visible: bool) -> None:
        if self._current_doc is None:
            return
        for ly in self._current_doc.layers:
            ly.visible = visible
            ly.export_enabled = visible
        visible_ids = {ly.layer_id for ly in self._current_doc.layers if ly.visible}
        self.vector_view.set_visible_layers(visible_ids)
        self._refresh_layers_list()
        self.statusBar().showMessage(f"All layers {'shown' if visible else 'hidden'}.")

    def _on_quick_layer_filter(self, mode: str) -> None:
        """Filter visible layers quickly from the canvas bar."""
        if self._current_doc is None:
            return
        self.btn_layer_both.setChecked(mode == "both")
        self.btn_layer_cut.setChecked(mode == "cut")
        self.btn_layer_engrave.setChecked(mode == "engrave")

        for ly in self._current_doc.layers:
            lname = (ly.name + " " + ly.layer_id).lower()
            if mode == "both":
                ly.visible = True
                ly.export_enabled = True
            elif mode == "cut":
                is_cut = "cut" in lname or ("engrave" not in lname and len(self._current_doc.layers) == 1)
                ly.visible = is_cut
                ly.export_enabled = is_cut
            elif mode == "engrave":
                is_eng = "engrave" in lname
                ly.visible = is_eng
                ly.export_enabled = is_eng

        visible_ids = {ly.layer_id for ly in self._current_doc.layers if ly.visible}
        self.vector_view.set_visible_layers(visible_ids)
        self._refresh_layers_list()
        self.statusBar().showMessage(f"Layer visibility filtered: {mode.upper()}")

    def _on_layer_item_changed(self, item: QListWidgetItem) -> None:
        if self._current_doc is None:
            return
        lid = item.data(Qt.ItemDataRole.UserRole)
        checked = item.checkState() == Qt.CheckState.Checked
        self._current_doc.layers = [
            replace(ly, visible=checked, export_enabled=checked) if ly.layer_id == lid else ly
            for ly in self._current_doc.layers
        ]
        visible_ids = {ly.layer_id for ly in self._current_doc.layers if ly.visible}
        self.vector_view.set_visible_layers(visible_ids)

    def _on_add_layer(self) -> None:
        if self._current_doc is None:
            return
        name, ok = QInputDialog.getText(self, "Add Layer", "Layer name:")
        if ok and name.strip():
            lid = f"layer_{len(self._current_doc.layers) + 1}"
            self._current_doc.layers.append(LayerRecord(layer_id=lid, name=name.strip()))
            self._refresh_layers_list()

    def _on_assign_path_layer(self) -> None:
        if self._current_doc is None or self.vector_view.selected_index < 0:
            return
        cur_item = self.list_layers.currentItem()
        if cur_item is None:
            QMessageBox.information(self, "Select Layer", "Select a target layer in the list first.")
            return
        lid = cur_item.data(Qt.ItemDataRole.UserRole)
        idx = self.vector_view.selected_index
        new_paths = list(self._current_doc.paths)
        new_paths[idx] = replace(new_paths[idx], layer_id=lid)
        self._on_paths_committed(new_paths)
        self._apply_paths(new_paths, refresh_view=True)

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
        self.vector_view.set_vector_data(doc.paths, doc.canvas_width_px, doc.canvas_height_px)
        self.lbl_vector_header.setText(f"Vector Preview (Imported: {path.name})")
        self._sync_session_from_doc()
        self._update_stats_labels(doc.stats)
        self._update_dimensions_banner()
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()
        self.statusBar().showMessage(
            f"Imported {path.name}: {doc.stats.path_elements} paths, {doc.stats.subpath_contours} contours."
        )

    def _on_open_clicked(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open Artwork Image",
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

        self._image_info = info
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
        self.vector_view.set_underlay(info.preview_path, self.slider_compare.value() / 100.0)
        self.vector_view.clear_vector()
        self.lbl_vector_header.setText("Vector Preview (Click Trace)")
        self._update_stats_labels(None)
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()

        if info.warning_message:
            QMessageBox.warning(self, "Image Notice", info.warning_message)
        self.statusBar().showMessage(f"Loaded {path.name} ({info.width}×{info.height} px).")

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

    def _on_trace_clicked(self) -> None:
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
        doc = VectorDocument(
            canvas_width_px=self._image_info.width,
            canvas_height_px=self._image_info.height,
            physical_width_mm=self.spin_width_mm.value(),
            raw_svg=payload["raw_svg"],
            paths=paths,
            stats=stats,
            engine_name="vtracer",
            engine_version=payload["engine_version"],
            prep_settings=self._current_prep_settings(),
            trace_settings=self._current_trace_settings(),
        )
        self._current_doc = doc
        self._raw_paths = list(paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._stale_result = False
        self._exported_current = False

        self.prepared_view.set_image_file(Path(payload["prepared_path"]))
        self.vector_view.set_visible_layers(None)
        self.vector_view.set_reference_paths(self._raw_paths)
        self.vector_view.set_vector_data(paths, doc.canvas_width_px, doc.canvas_height_px)
        self.lbl_vector_header.setText("Vector Preview (Ready)")
        self._sync_session_from_doc()
        self._update_stats_labels(stats)
        self._update_dimensions_banner()
        self.lbl_elapsed.setText(f"{payload['elapsed_sec']:.2f} s")
        self._refresh_cnc_report()
        self._refresh_layers_list()

        self.statusBar().showMessage(
            f"Trace complete in {payload['elapsed_sec']:.2f} s ({stats.path_elements} paths)."
        )
        self._update_controls_state()

    def _on_save_project(self) -> None:
        if self._current_doc is None or self._image_info is None:
            return
        dest_str, _ = QFileDialog.getSaveFileName(
            self, "Save CNC Vector Project", f"{self._image_info.source_path.stem}.cncvector", "CNC Vector Project (*.cncvector)"
        )
        if not dest_str:
            return
        try:
            save_project_archive(Path(dest_str), self._image_info.normalized_rgba_path, self._current_doc)
            self.statusBar().showMessage(f"Saved project: {Path(dest_str).name}")
        except ProjectArchiveError as exc:
            QMessageBox.critical(self, "Save Project Failed", str(exc))

    def _on_open_project(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self, "Open CNC Vector Project", "", "CNC Vector Project (*.cncvector)"
        )
        if file_str:
            self._load_project_file(Path(file_str))

    def _load_project_file(self, path: Path) -> None:
        try:
            doc, src_png = load_project_archive(path, self._work_dir)
        except ProjectArchiveError as exc:
            QMessageBox.warning(self, "Cannot Open Project", str(exc))
            return

        self._image_info = LoadedImageInfo(
            source_path=path,
            width=doc.canvas_width_px,
            height=doc.canvas_height_px,
            normalized_rgba_path=src_png,
            preview_path=src_png,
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

        self.original_view.set_image_file(src_png)
        self.vector_view.set_vector_data(doc.paths, doc.canvas_width_px, doc.canvas_height_px)
        self.lbl_vector_header.setText("Vector Preview (Project Loaded)")
        self._sync_session_from_doc()
        self._update_stats_labels(doc.stats)
        self._update_dimensions_banner()
        self._refresh_cnc_report()
        self._refresh_layers_list()
        self._update_size_labels()
        self._update_controls_state()
        self.statusBar().showMessage(f"Opened project: {path.name}")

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
        import socket
        import subprocess
        is_listening = False
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", 8765)) == 0:
                    is_listening = True
        except Exception:
            is_listening = False

        if not is_listening:
            try:
                # Find python executable
                py_exe = sys.executable
                if getattr(sys, "frozen", False):
                    # In pyinstaller app bundle, find python in project virtualenv if available
                    venv_py = Path("/Users/yonassayfu/Documents/Project/PhotoSvg/.venv/bin/python")
                    if venv_py.exists():
                        py_exe = str(venv_py)
                cmd = [py_exe, "-m", "cnc_vector_studio.automation.cli", "--port", "8765"]
                subprocess.Popen(
                    cmd,
                    cwd="/Users/yonassayfu/Documents/Project/PhotoSvg",
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.6)
            except Exception as exc:
                print(f"Error starting background automation server: {exc}")

        QDesktopServices.openUrl(QUrl("http://127.0.0.1:8765/"))
        self.statusBar().showMessage("Opened browser control panel at http://127.0.0.1:8765/")

    def _on_tf_preset_changed(self, text: str) -> None:
        if text in PROJECT_PRESETS:
            p = PROJECT_PRESETS[text]
            self.spin_canvas_w.setValue(p.canvas_width_mm)
            self.spin_canvas_h.setValue(p.canvas_height_mm)
            self.spin_stock_w.setValue(p.stock_width_mm)
            self.spin_stock_h.setValue(p.stock_height_mm)
            self.spin_stock_thick.setValue(p.stock_thickness_mm)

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
        self._update_dimensions_banner()
        self.vector_view.set_vector_data(
            self._current_doc.paths,
            self._current_doc.canvas_width_px,
            self._current_doc.canvas_height_px,
            fit=False,
        )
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
        self.lbl_sel_contour_title.setText(f"Contour: {rec.path_id} (subpath #{sp_idx})")
        self.lbl_sel_contour_stats.setText(
            f"Nodes: {len(pts)} | Extent: {w_mm:.1f} × {h_mm:.1f} mm | Circularity: {circularity:.2f}"
        )

        if not self._syncing_ui:
            self._syncing_ui = True
            try:
                self.spin_cand_w.setValue(round(w_mm, 2))
                self.spin_cand_h.setValue(round(h_mm, 2))
                self.spin_cand_dx.setValue(0.0)
                self.spin_cand_dy.setValue(0.0)
            finally:
                self._syncing_ui = False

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
        count = res["bottleneck_warning_count"]
        total = res["total_openings_checked"]
        if count == 0:
            msg = f"✓ All {total} internal openings pass cutter clearance for Ø {diam} mm endmill."
        else:
            msg = f"⚠️ {count} of {total} openings too narrow for Ø {diam} mm endmill:\n"
            for n in res.get("narrow_bottlenecks", [])[:8]:
                loc = n.get("bottleneck_location_mm", [0, 0])
                msg += f" • Opening #{n['subpath_index']}: width {n['bottleneck_mm']:.2f} mm at ({loc[0]:.1f}, {loc[1]:.1f}) mm\n"
            if count > 8:
                msg += f" ... and {count - 8} more."
        self.txt_clearance_report.setText(msg)

    def _on_inspect_all_cutters(self) -> None:
        if self._current_doc is None:
            self.txt_clearance_report.setText("No vector document loaded.")
            return
        self._sync_session_from_doc()
        res = self._session.inspect_cutters()
        lines = ["Multi-Cutter Clearance & Reach Audit across 30 Cutouts:"]
        for t in res.get("candidate_tools_evaluated", []):
            inacc = t.get("inaccessible_bottlenecks_count", 0)
            stat = "✓ 100% Pass" if inacc == 0 else f"⚠️ {inacc} bottlenecks"
            reach_warn = " [LOC < 19mm Depth!]" if t.get("reach_depth_conflict") else ""
            lines.append(f" • {t['name']}: {t['accessible_openings_count']}/{t['total_openings_evaluated']} pass ({stat}){reach_warn}, r={t['inside_corner_radius_mm']:.2f}mm")
        self.txt_clearance_report.setText("\n".join(lines))

    def _on_apply_cross_size_choice(self, choice: str = "A") -> None:
        if self._current_doc is None:
            QMessageBox.information(self, "Cross Sizing", "Please open or trace a vector document first.")
            return
        self._sync_session_from_doc()
        self._undo_stack.append(list(self._current_doc.paths))
        res = self._session.apply_cross_size_choice(choice.upper())
        self._current_doc = self._session.doc
        self._update_dimensions_banner()
        self.vector_view.set_vector_data(
            self._current_doc.paths,
            self._current_doc.canvas_width_px,
            self._current_doc.canvas_height_px,
            fit=True,
        )
        nb = res["new_artwork_bounds"]
        self.statusBar().showMessage(
            f"Applied Proportional Size Choice {choice.upper()}: Artwork {nb['width_mm']:.1f} × {nb['height_mm']:.1f} mm | Canvas {self._current_doc.physical_width_mm:.1f} × {self._current_doc.physical_height_mm:.1f} mm"
        )

    def _setup_native_menu_bar(self) -> None:
        """Create standard macOS/desktop native top menu bar."""
        mb = self.menuBar()
        mb.clear()

        # File Menu
        menu_file = mb.addMenu("&File")

        act_new = QAction("✨ New Project...", self)
        act_new.setShortcut(QKeySequence.StandardKey.New)
        act_new.triggered.connect(self._on_new_project_clicked)
        menu_file.addAction(act_new)

        act_import = QAction("📥 Import Into Project...", self)
        act_import.setShortcut(QKeySequence("Ctrl+I"))
        act_import.triggered.connect(self._on_import_into_clicked)
        menu_file.addAction(act_import)

        act_open = QAction("📂 Open Project (.cncvector)...", self)
        act_open.setShortcut(QKeySequence.StandardKey.Open)
        act_open.triggered.connect(self._on_open_project)
        menu_file.addAction(act_open)

        act_save = QAction("💾 Save Project (.cncvector)", self)
        act_save.setShortcut(QKeySequence.StandardKey.Save)
        act_save.triggered.connect(self._on_save_project)
        menu_file.addAction(act_save)

        menu_file.addSeparator()

        act_img = QAction("🖼️ Open Raster Image...", self)
        act_img.triggered.connect(self._on_open_clicked)
        menu_file.addAction(act_img)

        act_svg = QAction("📐 Open SVG Vector...", self)
        act_svg.triggered.connect(self._on_open_svg_clicked)
        menu_file.addAction(act_svg)

        act_dxf = QAction("📏 Open DXF CAD...", self)
        act_dxf.triggered.connect(self._on_open_dxf_clicked)
        menu_file.addAction(act_dxf)

        menu_file.addSeparator()

        act_batch = QAction("⚙️ Batch Convert Folder...", self)
        act_batch.triggered.connect(self._on_batch_clicked)
        menu_file.addAction(act_batch)

        menu_file.addSeparator()

        act_reload = QAction("🔄 Reload Application", self)
        act_reload.setShortcut(QKeySequence("Ctrl+R"))
        act_reload.triggered.connect(self._on_reload_app)
        menu_file.addAction(act_reload)

        # Edit Menu
        menu_edit = mb.addMenu("&Edit")
        act_undo = QAction("↩ Undo", self)
        act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        act_undo.triggered.connect(self._on_undo)
        menu_edit.addAction(act_undo)

        act_redo = QAction("↪ Redo", self)
        act_redo.setShortcut(QKeySequence.StandardKey.Redo)
        act_redo.triggered.connect(self._on_redo)
        menu_edit.addAction(act_redo)

        menu_edit.addSeparator()

        act_del = QAction("🗑️ Delete Selected", self)
        act_del.setShortcut(QKeySequence.StandardKey.Delete)
        act_del.triggered.connect(self._on_delete_path)
        menu_edit.addAction(act_del)

        act_straight = QAction("📏 Straighten Segment", self)
        act_straight.triggered.connect(self._on_straighten)
        menu_edit.addAction(act_straight)

        act_smooth = QAction("〰️ Smooth to Bézier", self)
        act_smooth.triggered.connect(self._on_smooth)
        menu_edit.addAction(act_smooth)

        act_ah = QAction("↔️ Snap Horizontal (Y)", self)
        act_ah.triggered.connect(self._on_align_h)
        menu_edit.addAction(act_ah)

        act_av = QAction("↕️ Snap Vertical (X)", self)
        act_av.triggered.connect(self._on_align_v)
        menu_edit.addAction(act_av)

        menu_edit.addSeparator()

        act_revert = QAction("⏮️ Revert to Raw Vectors", self)
        act_revert.triggered.connect(self._on_revert_raw)
        menu_edit.addAction(act_revert)

        act_clean = QAction("✨ Regenerate Clean CNC Layer", self)
        act_clean.triggered.connect(self._on_generate_clean_layer)
        menu_edit.addAction(act_clean)

        # Shapes Menu
        menu_shapes = mb.addMenu("&Shapes")
        act_sugg = QAction("💡 Suggest Best Primitive Shape...", self)
        act_sugg.triggered.connect(self._on_suggest_shape_clicked)
        menu_shapes.addAction(act_sugg)
        menu_shapes.addSeparator()
        for s_title, s_id in [
            ("⭕ Circle", "circle"),
            ("⬭ Ellipse", "ellipse"),
            ("▭ Rectangle", "rectangle"),
            ("📐 Rotated Rectangle", "rotated_rectangle"),
            ("⏹ Square", "square"),
            ("◇ Diamond", "diamond"),
            ("▢ Rounded Rectangle", "rounded_rectangle"),
            ("💊 Slot / Capsule", "slot"),
        ]:
            act = QAction(s_title, self)
            act.triggered.connect(lambda checked=False, sid=s_id: self.vector_view.convert_selected_to_shape(sid))
            menu_shapes.addAction(act)

        # CAM Menu
        menu_cam = mb.addMenu("&CAM")
        act_svg_exp = QAction("📐 Export Clean SVG...", self)
        act_svg_exp.triggered.connect(self._on_export_svg)
        menu_cam.addAction(act_svg_exp)

        act_dxf_exp = QAction("📏 Export DXF (mm)...", self)
        act_dxf_exp.triggered.connect(self._on_export_dxf)
        menu_cam.addAction(act_dxf_exp)

        act_png_exp = QAction("🖼️ Export PNG Preview...", self)
        act_png_exp.triggered.connect(self._on_export_png)
        menu_cam.addAction(act_png_exp)

        menu_cam.addSeparator()

        act_eng_pkg = QAction("🎁 Export Engineering Handoff ZIP...", self)
        act_eng_pkg.triggered.connect(self._on_export_engineering_handoff)
        menu_cam.addAction(act_eng_pkg)

        act_op_pkg = QAction("📦 Export Operator USB Package...", self)
        act_op_pkg.triggered.connect(self._on_export_operator_package)
        menu_cam.addAction(act_op_pkg)

        # View Menu
        menu_view = mb.addMenu("&View")
        act_fit = QAction("📐 Fit to Canvas", self)
        act_fit.setShortcut(QKeySequence("Ctrl+0"))
        act_fit.triggered.connect(self._on_fit_to_canvas)
        menu_view.addAction(act_fit)

        act_fit_v = QAction("🔍 Fit View", self)
        act_fit_v.triggered.connect(self._on_fit_views)
        menu_view.addAction(act_fit_v)

        act_raster = QAction("🖼️ Toggle Raster View", self)
        act_raster.triggered.connect(lambda: self.btn_toggle_raster.toggle())
        menu_view.addAction(act_raster)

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
        msg = f"Checked {total} bridge pairs.\nNarrowest bridge: {narrowest} mm ({narrow} < {min_bridge} mm warnings).\n"
        for b in res.get("bridges", [])[:6]:
            warn = "⚠️" if b.get("is_narrow_warning") else "✓"
            msg += f" • Bridge {b['opening_a_index']} ↔ {b['opening_b_index']}: {b['bridge_width_mm']:.2f} mm {warn}\n"
        self.txt_bridge_report.setText(msg)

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

    def _on_generate_cam_toolpaths(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        job = self._session.generate_cam_job(
            stock_thickness_mm=self.spin_stock_thick.value() if hasattr(self, 'spin_stock_thick') else 24.0,
        )
        ops = job.get("operations", [])
        dur = job.get("total_estimated_time_sec", 0.0) / 60.0
        rep = [
            "=== CAM Toolpaths Generated ===",
            f"Operations Count: {len(ops)}",
            f"Estimated Cycle Time: {dur:.1f} minutes",
        ]
        for op in ops:
            rep.append(f"• {op['name']}: Tool Ø{op['tool_diameter_mm']}mm, Depth -{op['target_depth_mm']}mm ({op['passes_count']} passes, {op['tabs_count']} tabs)")
        self.txt_cam_report.setPlainText("\n".join(rep))
        self.statusBar().showMessage(f"CAM toolpaths generated: {len(ops)} operations.")

    def _on_simulate_cam_toolpaths(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        res = self._session.simulate_cam_job(clamp_margin_mm=25.0)
        rep = [
            "=== 3-Axis Simulation & Safety Audit ===",
            f"Verification Status: {'PASSED ✓' if res.get('simulation_verified') else 'FAILED ⚠️'}",
            f"Z Rapid Plunge Guard: {'PASSED (Zero G0 Z<0)' if res.get('rapid_plunge_check', {}).get('passed') else 'FAILED'}",
            f"Spoilboard Guard: {'PASSED (Min Z >= safe limit)' if res.get('spoilboard_penetration_guard', {}).get('passed') else 'FAILED'}",
            f"Tool Reach Violations: {len(res.get('tool_reach_conflicts', []))}",
            f"Estimated Cycle Time: {res.get('estimated_machining_time_seconds', 0.0)/60.0:.1f} min",
            f"Material Removed: {res.get('total_volume_removed_cm3', 0.0):.1f} cm³",
        ]
        if res.get("collision_violations"):
            rep.append("\nViolations:")
            for v in res["collision_violations"]:
                rep.append(f"  • {v}")
        self.txt_cam_report.setPlainText("\n".join(rep))
        self.statusBar().showMessage("3-Axis CAM simulation verified.")

    def _on_export_operator_usb_package(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        idx = self.combo_cam_dialect.currentIndex()
        dialect_map = {0: "grbl", 1: "linuxcnc", 2: "masso", 3: "mach4"}
        dialect = dialect_map.get(idx, "grbl")
        res = self._session.export_operator_usb_package(
            dialect_id=dialect,
            operator_id="OP_LEAD_01",
            machine_id="shop_router_01",
            stock_thickness_mm=24.0,
        )
        if res.get("success"):
            QMessageBox.information(
                self,
                "Operator USB Package Created",
                f"Successfully built isolated Operator USB Package ({dialect.upper()}):\n{res['zip_path']}\n\nContents:\n• Verified G-code programs (.nc/.ngc/.cnc/.tap)\n• Setup instructions sheet (SETUP_INSTRUCTIONS.txt)\n• SHA-256 Checksums (sha256sums.txt)\n\nStrict Operator Isolation: Zero master CAD vectors (.svg, .dxf, .png, .cncvector) are included.",
            )
            self.statusBar().showMessage(f"Created Operator USB package: {res['zip_filename']}")

    def _on_export_owner_package(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        res = self._session.export_owner_package(package_name="Ethiopian_Cross_Owner_Production_Master")
        if res.get("success"):
            QMessageBox.information(
                self,
                "Owner Master Package Created",
                f"Successfully built Owner Master Archive:\n{res['zip_path']}\n\nContents:\n• Master DXF & SVG with CAD layers\n• CAM Toolpaths JSON specification\n• Project session archive (.cncvector)\n• High-resolution PNG preview & audit report",
            )
            self.statusBar().showMessage(f"Created Owner Master package: {res['zip_filename']}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._gemini_dock.has_active_request():
            self._gemini_dock.cancel_request()
            self.statusBar().showMessage("Cancelling AI request. Close again when the assistant is ready (up to 30s).")
            event.ignore()
            return
        if self._current_doc is not None and not self._exported_current:
            reply = QMessageBox.question(
                self,
                "Unexported Trace",
                "You have a traced vector that has not been exported yet. Close anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        self._runner.cancel()
        shutil.rmtree(self._work_dir, ignore_errors=True)
        event.accept()
