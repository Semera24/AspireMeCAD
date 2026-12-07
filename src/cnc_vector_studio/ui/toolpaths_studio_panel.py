"""Icon-Driven Toolpaths Studio Panel (Right Dock) — Zero-Clipping 1280x800 Layout,
Material Setup Summary, Working CAM Operation Icon Grid, Inline Operation Settings,
Progress/Error Feedback, Persistent Toolpaths List & Synchronized Interactive Toolpath Preview.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.production_cam import (
    _generate_op_gcode_lines,
    export_production_cam_package,
)
from cnc_vector_studio.cam.two_sided_setup import (
    CAMOperationSpec,
    OpKind,
    TwoSidedSetupSpec,
    build_default_operations,
    snapshot_tool_for_export,
)
from cnc_vector_studio.cam.volumetric_sim import (
    simulate_posted_gcode_volumetric,
)
from cnc_vector_studio.relief.engine import evaluate_relief_model
from cnc_vector_studio.ui.studio_icons import make_studio_icon
from cnc_vector_studio.ui.tool_database_dialog import ToolDatabaseDialog

OP_GEOMETRY_LABELS: dict[str, str] = {
    "dowel_drill": "Registration Pins (2 Primary + 2 Loose)",
    "3d_roughing": "3D Relief Surface (Flat Endmill)",
    "3d_finishing": "3D Relief Surface (Ball Nose)",
    "3d_rest_machining": "3D Steep Crevices (Tapered Ball)",
    "2d_inside_cut": "Interior Through-Holes (Inward SDF)",
    "2d_outside_tabs": "Outer Perimeter + Hold-Down Tabs",
    "2d_pocket": "Closed Pocket Region",
    "2d_engrave": "Engraving Vectors (V-Bit)",
    "prism_carving": "Closed Vectors (Beveled Prism)",
    "sketch_carve": "Active Bitmap Image (V12 Sketch Carve, Zero Tracing)",
}


class ToolpathsStudioPanel(QWidget):
    """Compact, zero-clipping Toolpaths Studio with synchronized interactive toolpath preview."""

    open_setup_requested = Signal()
    preview_image_ready = Signal(bytes, str)
    toolpath_sim_ready = Signal(dict)   # {"op_id", "op_name", "face", "sim", "gcode_path", "status", "est_time_min"}
    toolpaths_changed = Signal()

    def __init__(
        self,
        get_session_cb: Callable[[], Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_session = get_session_cb
        self._setup: TwoSidedSetupSpec | None = None
        self._editing_op_idx: int = -1
        self._op_buttons: dict[str, QToolButton] = {}
        self._sim_cache: dict[str, dict[str, Any]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setMinimumWidth(0)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 6, 12, 6)
        lay.setSpacing(6)
        lay.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)

        # 1. Compact Wood & Machine Summary Card
        grp_mat = QGroupBox("Wood && Machine")
        ml = QHBoxLayout(grp_mat)
        ml.setContentsMargins(6, 6, 6, 6)
        ml.setSpacing(6)
        self.lbl_mat_summary = QLabel("Wood: —\nFront Z: Top · Back Z: Table")
        self.lbl_mat_summary.setStyleSheet("font-size: 10px; font-weight: 600;")
        self.lbl_mat_summary.setWordWrap(True)
        btn_set = QPushButton("Setup")
        btn_set.setFixedWidth(58)
        btn_set.setStyleSheet("padding: 3px 6px;")
        btn_set.clicked.connect(self.open_setup_requested.emit)
        ml.addWidget(self.lbl_mat_summary, 1)
        ml.addWidget(btn_set)
        lay.addWidget(grp_mat)

        # 2. Working Toolpath Operations Icon Grid (4 columns -> fits 295px with ZERO clipping!)
        grp_pal = QGroupBox("Add a Toolpath")
        pl = QVBoxLayout(grp_pal)
        pl.setContentsMargins(6, 6, 6, 6)
        pl.setSpacing(4)

        self.lbl_pal_active = QLabel("Pick an operation icon below")
        self.lbl_pal_active.setWordWrap(True)
        self.lbl_pal_active.setStyleSheet("font-size: 10px; font-weight: 700; color: #0369a1;")
        pl.addWidget(self.lbl_pal_active)

        grid = QGridLayout()
        grid.setSpacing(5)

        def _icon_btn(key: str, icon_kind: str, tip: str, slot: Callable[[], None]) -> QToolButton:
            b = QToolButton()
            b.setIcon(make_studio_icon(icon_kind, 24))
            b.setIconSize(QSize(24, 24))
            b.setFixedSize(44, 36)
            b.setToolTip(tip)
            b.setStyleSheet(
                "QToolButton { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 2px; }"
                "QToolButton:hover { background: #e0f2fe; border: 1px solid #38bdf8; }"
                "QToolButton:checked { background: #dbeafe; border: 2px solid #0284c7; }"
            )
            b.clicked.connect(slot)
            self._op_buttons[key] = b
            return b

        op_specs: list[tuple[str, OpKind, str, str]] = [
            ("dowel_drill", "dowel_drill", "T6", "Registration Pins (Drill)"),
            ("3d_roughing", "3d_roughing", "T1", "3D Roughing (Flat Endmill)"),
            ("3d_finishing", "3d_finishing", "T3", "3D Finishing (Ball Nose)"),
            ("3d_rest_machining", "3d_rest_machining", "T4", "3D Rest Detail (Tapered Ball)"),
            ("2d_inside_cut", "2d_inside_cut", "T2", "Inside Through-Holes"),
            ("2d_outside_tabs", "2d_outside_tabs", "T1", "Outside Cutout + Tabs"),
            ("2d_pocket", "2d_pocket", "T2", "2D Pocket"),
            ("2d_engrave", "2d_engrave", "T5", "V-Bit Engraving"),
            ("prism_carving", "prism_carving", "T5", "Prism Carving (V-Bit Bevel)"),
            ("sketch_carve", "sketch_carve", "T5", "V12 Sketch Carving (Image -> V-Bit)"),
        ]
        for idx, (k, okind, dt, tip) in enumerate(op_specs):
            b = _icon_btn(k, f"op_{k}" if k != "sketch_carve" else "op_2d_engrave", tip, lambda _=False, ok=okind, tid=dt, lb=tip: self.add_and_edit_operation(ok, tid, lb))
            b.setCheckable(True)
            grid.addWidget(b, idx // 4, idx % 4)

        b_db = _icon_btn("tool_db", "tool_db", "Open Searchable Tool Database", self.open_tool_database)
        b_sim = _icon_btn("sim_vol", "sim_volumetric", "Calculate & Preview Selected Operation", self.calculate_and_preview_active)
        b_exp = _icon_btn("export_tap", "export_tap", "Export All Enabled Operations (.tap Mach3/Mach4)", self.export_all_operations)
        b_col = QPushButton("Reach & Collet")
        b_col.setToolTip("Check Flute Reach, Stick-out, Collet Nut Wall Clearance, and Spindle Z-Travel against 3D relief.")
        b_col.setStyleSheet("font-size: 10px; font-weight: 700; padding: 4px 6px;")
        b_col.clicked.connect(self.run_reach_and_collet_check)
        b_bp = QPushButton("Backplot .tap…")
        b_bp.setToolTip("Open an exported .tap file, strictly validate all G/M-codes, and simulate material removal.")
        b_bp.setStyleSheet("font-size: 10px; font-weight: 700; padding: 4px 6px;")
        b_bp.clicked.connect(self.open_tap_backplot_dialog)
        grid.addWidget(b_db, 2, 2)
        grid.addWidget(b_sim, 2, 3)
        grid.addWidget(b_exp, 3, 0)
        grid.addWidget(b_col, 3, 1, 1, 2)
        grid.addWidget(b_bp, 3, 3)
        b_post = QPushButton("Post Profiles…")
        b_post.setToolTip("Edit versioned Mach3/Mach4 postprocessor templates, preview header/footer/tool-change, or rollback to stock.")
        b_post.setStyleSheet("font-size: 10px; font-weight: 700; padding: 4px 6px;")
        b_post.clicked.connect(self.open_postprocessor_profiles_dialog)
        grid.addWidget(b_post, 4, 0, 1, 4)
        pl.addLayout(grid)
        lay.addWidget(grp_pal)

        # 3. Inline Operation Settings Panel (Full-width single-column fields — ZERO clipping!)
        self.grp_op_settings = QGroupBox("Operation Settings")
        self.grp_op_settings.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        sl = QVBoxLayout(self.grp_op_settings)
        sl.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        sl.setContentsMargins(6, 6, 12, 6)
        sl.setSpacing(4)

        self.lbl_op_geom = QLabel("Geometry: —")
        self.lbl_op_geom.setWordWrap(True)
        self.lbl_op_geom.setStyleSheet("font-size: 10px; color: #0f766e; font-weight: 600;")
        sl.addWidget(self.lbl_op_geom)

        f = QFormLayout()
        f.setSpacing(3)
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        def _compact_spin(sp: QDoubleSpinBox | QSpinBox) -> None:
            sp.setMinimumWidth(52)
            sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        name_row = QHBoxLayout()
        name_row.setSpacing(4)
        self.chk_op_on = QCheckBox("Include")
        self.chk_op_on.setToolTip("Include this toolpath in G-code Export and Preview Included.")
        self.chk_op_vis = QCheckBox("Visible")
        self.chk_op_vis.setChecked(True)
        self.chk_op_vis.setToolTip("Show this toolpath in Preview Visible without removing it from export.")
        self.txt_op_name = QLineEdit()
        self.txt_op_name.setMinimumWidth(0)
        name_row.addWidget(self.chk_op_on)
        name_row.addWidget(self.chk_op_vis)
        name_row.addWidget(self.txt_op_name, 1)
        f.addRow("Name:", name_row)

        self.combo_op_face = QComboBox()
        self.combo_op_face.setMinimumWidth(0)
        self.combo_op_face.addItem("Front Side", "front")
        self.combo_op_face.addItem("Back Side", "back")
        f.addRow("Side:", self.combo_op_face)

        tool_row = QHBoxLayout()
        tool_row.setSpacing(4)
        self.combo_op_tool = QComboBox()
        self.combo_op_tool.setMinimumWidth(0)
        self.combo_op_tool.setMinimumContentsLength(10)
        self.combo_op_tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_op_tool.currentIndexChanged.connect(self._on_tool_combo_changed)
        btn_tdb = QPushButton("Library")
        btn_tdb.setFixedWidth(52)
        btn_tdb.setStyleSheet("padding: 2px 4px; font-size: 10px;")
        btn_tdb.setToolTip("Open Full Tool Library")
        btn_tdb.clicked.connect(self.open_tool_database)
        tool_row.addWidget(self.combo_op_tool, 1)
        tool_row.addWidget(btn_tdb)
        f.addRow("Tool:", tool_row)

        self.spin_start_d = QDoubleSpinBox()
        self.spin_start_d.setRange(0.0, 50.0)
        self.spin_start_d.setSuffix(" mm")
        _compact_spin(self.spin_start_d)
        f.addRow("Start Depth:", self.spin_start_d)

        self.spin_cut_d = QDoubleSpinBox()
        self.spin_cut_d.setRange(0.0, 80.0)
        self.spin_cut_d.setSuffix(" mm (0=Auto)")
        _compact_spin(self.spin_cut_d)
        f.addRow("Cut Depth:", self.spin_cut_d)

        self.spin_pass_d = QDoubleSpinBox()
        self.spin_pass_d.setRange(0.1, 30.0)
        self.spin_pass_d.setSuffix(" mm")
        _compact_spin(self.spin_pass_d)
        f.addRow("Depth / Pass:", self.spin_pass_d)

        self.spin_step_pct = QDoubleSpinBox()
        self.spin_step_pct.setRange(2.0, 100.0)
        self.spin_step_pct.setSuffix(" %")
        _compact_spin(self.spin_step_pct)
        f.addRow("Stepover:", self.spin_step_pct)

        self.spin_feed = QDoubleSpinBox()
        self.spin_feed.setRange(50, 12000)
        self.spin_feed.setSuffix(" mm/min")
        _compact_spin(self.spin_feed)
        f.addRow("Cut Speed:", self.spin_feed)

        self.spin_plunge = QDoubleSpinBox()
        self.spin_plunge.setRange(20, 6000)
        self.spin_plunge.setSuffix(" mm/min")
        _compact_spin(self.spin_plunge)
        f.addRow("Plunge Speed:", self.spin_plunge)

        self.spin_rpm = QSpinBox()
        self.spin_rpm.setRange(1000, 36000)
        self.spin_rpm.setSingleStep(500)
        self.spin_rpm.setSuffix(" RPM")
        _compact_spin(self.spin_rpm)
        f.addRow("Spindle:", self.spin_rpm)

        self.spin_safe_z = QDoubleSpinBox()
        self.spin_safe_z.setRange(2.0, 80.0)
        self.spin_safe_z.setSuffix(" mm")
        _compact_spin(self.spin_safe_z)
        f.addRow("Safe Height:", self.spin_safe_z)

        self.spin_ramp_len = QDoubleSpinBox()
        self.spin_ramp_len.setRange(0.0, 80.0)
        self.spin_ramp_len.setSuffix(" mm")
        self.spin_ramp_len.setToolTip("Smooth linear entry ramp length into each depth pass (0 = straight plunge).")
        _compact_spin(self.spin_ramp_len)
        f.addRow("Ramp In:", self.spin_ramp_len)

        self.combo_cut_dir = QComboBox()
        self.combo_cut_dir.setMinimumWidth(0)
        self.combo_cut_dir.addItem("Conventional", "conventional")
        self.combo_cut_dir.addItem("Climb", "climb")
        self.combo_cut_dir.setToolTip("Cut direction along closed contours (Climb often gives cleaner hardwood edges).")
        f.addRow("Direction:", self.combo_cut_dir)

        self.spin_dwell = QDoubleSpinBox()
        self.spin_dwell.setRange(0.0, 10.0)
        self.spin_dwell.setSingleStep(0.1)
        self.spin_dwell.setDecimals(2)
        self.spin_dwell.setSuffix(" s")
        self.spin_dwell.setToolTip("Optional pause (G4 P...) at the bottom of each peck drill cycle for crisp hole bottoms.")
        _compact_spin(self.spin_dwell)
        self.lbl_dwell_row = QLabel("Peck Dwell:")
        f.addRow(self.lbl_dwell_row, self.spin_dwell)

        self.chk_project_3d = QCheckBox("Project onto 3D Relief Surface")
        self.chk_project_3d.setToolTip(
            "Aspire-style 3D projection: follows the underlying 3D relief heightfield so V-carving or pocketing "
            "cuts evenly below the curved 3D surface."
        )
        f.addRow("", self.chk_project_3d)

        self.chk_selected_only = QCheckBox("Selected Vectors Only")
        self.chk_selected_only.setToolTip(
            "Machine only the vectors currently selected in 2D View (ideal for pocketing around text or V-carving a specific inscription)."
        )
        f.addRow("", self.chk_selected_only)

        self.sketch_widget = QWidget()
        sk_row = QHBoxLayout(self.sketch_widget)
        sk_row.setContentsMargins(0, 0, 0, 0)
        sk_row.setSpacing(4)
        self.spin_sketch_thick = QSpinBox()
        self.spin_sketch_thick.setRange(1, 100)
        self.spin_sketch_thick.setValue(30)
        self.spin_sketch_thick.setPrefix("Thick ")
        self.spin_sketch_thick.setToolTip("Sketch Carving line thickness (1 = fine shallow detail, 100 = bold deep strokes).")
        _compact_spin(self.spin_sketch_thick)
        self.spin_sketch_flat = QDoubleSpinBox()
        self.spin_sketch_flat.setRange(0.0, 20.0)
        self.spin_sketch_flat.setValue(0.0)
        self.spin_sketch_flat.setPrefix("Flat ")
        self.spin_sketch_flat.setSuffix(" mm")
        self.spin_sketch_flat.setToolTip("Optional max flat depth for Sketch Carving (0 = full V-bit depth).")
        _compact_spin(self.spin_sketch_flat)
        sk_row.addWidget(self.spin_sketch_thick, 1)
        sk_row.addWidget(self.spin_sketch_flat, 1)
        self.lbl_sketch_row = QLabel("Sketch Carve:")
        f.addRow(self.lbl_sketch_row, self.sketch_widget)

        # 3D Roughing / Finishing / Rest Machining controls (Boundary, Offset, Strategy, Allowance, Raster Angle)
        self.grp_3d_opts = QWidget()
        o3_f = QFormLayout(self.grp_3d_opts)
        o3_f.setContentsMargins(0, 2, 0, 2)
        o3_f.setSpacing(3)
        self.combo_3d_boundary = QComboBox()
        self.combo_3d_boundary.setMinimumWidth(0)
        self.combo_3d_boundary.addItem("Model Boundary", "model")
        self.combo_3d_boundary.addItem("Material Boundary", "material")
        self.combo_3d_boundary.addItem("Selected Vector", "selected_vector")
        self.spin_3d_bnd_off = QDoubleSpinBox()
        self.spin_3d_bnd_off.setRange(-25.0, 50.0)
        self.spin_3d_bnd_off.setSuffix(" mm")
        _compact_spin(self.spin_3d_bnd_off)
        self.combo_3d_strategy = QComboBox()
        self.combo_3d_strategy.setMinimumWidth(0)
        self.combo_3d_strategy.addItem("Z-Level (Fast Roughing)", "z_level")
        self.combo_3d_strategy.addItem("3D Raster (With Grain)", "raster")
        self.combo_3d_strategy.addItem("Offset Spiral (Finishing)", "offset")
        self.spin_3d_allowance = QDoubleSpinBox()
        self.spin_3d_allowance.setRange(0.0, 10.0)
        self.spin_3d_allowance.setSingleStep(0.1)
        self.spin_3d_allowance.setSuffix(" mm")
        self.spin_3d_allowance.setToolTip("Machining allowance (stock to leave) for the finishing bit (e.g. 1.0–1.5 mm).")
        _compact_spin(self.spin_3d_allowance)
        self.spin_3d_angle = QDoubleSpinBox()
        self.spin_3d_angle.setRange(0.0, 360.0)
        self.spin_3d_angle.setSingleStep(90.0)
        self.spin_3d_angle.setSuffix(" °")
        self.spin_3d_angle.setToolTip("Raster direction (#25): 0° = X bottom-up, 90° = Y left-right, 180° = X top-down, 270° = Y right-left.")
        _compact_spin(self.spin_3d_angle)
        o3_f.addRow("3D Boundary:", self.combo_3d_boundary)
        o3_f.addRow("Bnd Offset:", self.spin_3d_bnd_off)
        o3_f.addRow("3D Strategy:", self.combo_3d_strategy)
        o3_f.addRow("Allowance:", self.spin_3d_allowance)
        o3_f.addRow("Raster Angle:", self.spin_3d_angle)
        f.addRow(self.grp_3d_opts)

        # Advanced Precision & Automation Controls (#8, #9, #10, #21-#28)
        self.grp_adv_opts = QWidget()
        af = QFormLayout(self.grp_adv_opts)
        af.setContentsMargins(0, 2, 0, 2)
        af.setSpacing(3)

        self.combo_profile_mode = QComboBox()
        self.combo_profile_mode.setMinimumWidth(0)
        self.combo_profile_mode.addItem("Outside / Right", "outside")
        self.combo_profile_mode.addItem("Inside / Left", "inside")
        self.combo_profile_mode.addItem("On Vector (Open/Closed)", "on")
        af.addRow("Profile Side:", self.combo_profile_mode)

        self.spin_fit_allow = QDoubleSpinBox()
        self.spin_fit_allow.setRange(-10.0, 10.0)
        self.spin_fit_allow.setSingleStep(0.05)
        self.spin_fit_allow.setDecimals(2)
        self.spin_fit_allow.setSuffix(" mm")
        self.spin_fit_allow.setToolTip("Pocket / Profile Fit Allowance (#24): +mm = looser fit, -mm = tighter fit.")
        _compact_spin(self.spin_fit_allow)
        af.addRow("Fit Allowance:", self.spin_fit_allow)

        sep_row = QHBoxLayout()
        sep_row.setContentsMargins(0, 0, 0, 0)
        sep_row.setSpacing(4)
        self.chk_sep_last = QCheckBox("Separate Last Pass")
        self.chk_sep_last.setToolTip("Eliminate witness marks (#21): rough passes offset slightly, then 1 clean full-depth finish skim.")
        self.spin_sep_last_mm = QDoubleSpinBox()
        self.spin_sep_last_mm.setRange(0.05, 5.0)
        self.spin_sep_last_mm.setSingleStep(0.1)
        self.spin_sep_last_mm.setDecimals(2)
        self.spin_sep_last_mm.setValue(0.5)
        self.spin_sep_last_mm.setSuffix(" mm")
        _compact_spin(self.spin_sep_last_mm)
        sep_row.addWidget(self.chk_sep_last)
        sep_row.addWidget(self.spin_sep_last_mm, 1)
        af.addRow("", sep_row)

        self.spin_last_z_th = QDoubleSpinBox()
        self.spin_last_z_th.setRange(0.0, 10.0)
        self.spin_last_z_th.setSingleStep(0.1)
        self.spin_last_z_th.setDecimals(2)
        self.spin_last_z_th.setSuffix(" mm (0=Even)")
        self.spin_last_z_th.setToolTip("Thin Last Z Pass (#22): extra-thin final breakthrough pass for tape/vacuum hold-down.")
        _compact_spin(self.spin_last_z_th)
        af.addRow("Last Z Pass:", self.spin_last_z_th)

        self.combo_start_pt = QComboBox()
        self.combo_start_pt.setMinimumWidth(0)
        for lbl_sp, val_sp in (
            ("Optimize", "optimize"),
            ("Keep Node Start", "keep_nodes"),
            ("Bottom Center", "bottom_center"),
            ("Top Center", "top_center"),
            ("Left Center", "left_center"),
            ("Right Center", "right_center"),
            ("Bottom Left", "bottom_left"),
            ("Bottom Right", "bottom_right"),
            ("Top Left", "top_left"),
            ("Top Right", "top_right"),
        ):
            self.combo_start_pt.addItem(lbl_sp, val_sp)
        self.combo_start_pt.setToolTip("Custom Profile Start Point (#23): hide plunge/exit marks on the least visible edge.")
        af.addRow("Start Point:", self.combo_start_pt)

        vc_row = QHBoxLayout()
        vc_row.setContentsMargins(0, 0, 0, 0)
        vc_row.setSpacing(4)
        self.spin_flat_depth = QDoubleSpinBox()
        self.spin_flat_depth.setRange(0.0, 30.0)
        self.spin_flat_depth.setSingleStep(0.5)
        self.spin_flat_depth.setSuffix(" mm")
        self.spin_flat_depth.setToolTip("V-Carve Flat Depth (#10): cap V-carve depth at a flat floor (0 = off).")
        _compact_spin(self.spin_flat_depth)
        self.combo_clear_tool = QComboBox()
        self.combo_clear_tool.setMinimumWidth(0)
        self.combo_clear_tool.setToolTip("Optional flat endmill Clearance Bit (#10) for V-Carve Flat Depth.")
        vc_row.addWidget(self.spin_flat_depth, 1)
        vc_row.addWidget(self.combo_clear_tool, 1)
        af.addRow("Flat / Clear:", vc_row)

        self.combo_vec_sel = QComboBox()
        self.combo_vec_sel.setMinimumWidth(0)
        self.combo_vec_sel.addItem("Manual Selection", "manual")
        self.combo_vec_sel.addItem("Auto: Active Layer", "by_layer")
        self.combo_vec_sel.addItem("Auto: Circles = Tool Dia", "circles_matching_tool")
        self.combo_vec_sel.addItem("Auto: Circles by Dia", "circles_by_diameter")
        self.combo_vec_sel.setToolTip("Automatic Vector Selector (#26): auto-select vectors by layer or drill hole diameter on Recalculate All.")
        af.addRow("Vec Selector:", self.combo_vec_sel)

        df_row = QHBoxLayout()
        df_row.setContentsMargins(0, 0, 0, 0)
        df_row.setSpacing(4)
        self.txt_depth_formula = QLineEdit()
        self.txt_depth_formula.setPlaceholderText("e.g. T, T/2, top_text")
        self.txt_depth_formula.setToolTip("Document Variable / Thickness Formula (#27): T = stock thickness, or any named variable.")
        self.btn_doc_vars = QPushButton("Vars…")
        self.btn_doc_vars.setMaximumWidth(52)
        self.btn_doc_vars.clicked.connect(self.open_document_variables_dialog)
        df_row.addWidget(self.txt_depth_formula, 1)
        df_row.addWidget(self.btn_doc_vars)
        af.addRow("Depth Formula:", df_row)

        arr_row = QHBoxLayout()
        arr_row.setContentsMargins(0, 0, 0, 0)
        arr_row.setSpacing(3)
        self.spin_arr_r = QSpinBox()
        self.spin_arr_r.setRange(1, 20)
        self.spin_arr_r.setPrefix("R")
        _compact_spin(self.spin_arr_r)
        self.spin_arr_c = QSpinBox()
        self.spin_arr_c.setRange(1, 20)
        self.spin_arr_c.setPrefix("C")
        _compact_spin(self.spin_arr_c)
        self.spin_arr_gap = QDoubleSpinBox()
        self.spin_arr_gap.setRange(0.0, 200.0)
        self.spin_arr_gap.setValue(10.0)
        self.spin_arr_gap.setPrefix("Gap ")
        self.spin_arr_gap.setSuffix("mm")
        _compact_spin(self.spin_arr_gap)
        arr_row.addWidget(self.spin_arr_r)
        arr_row.addWidget(self.spin_arr_c)
        arr_row.addWidget(self.spin_arr_gap, 1)
        af.addRow("Array Copy:", arr_row)

        f.addRow(self.grp_adv_opts)

        self.tabs_widget = QWidget()
        t_v = QVBoxLayout(self.tabs_widget)
        t_v.setContentsMargins(0, 0, 0, 0)
        t_v.setSpacing(3)
        t_row = QHBoxLayout()
        t_row.setContentsMargins(0, 0, 0, 0)
        t_row.setSpacing(3)
        self.spin_tab_cnt = QSpinBox()
        self.spin_tab_cnt.setRange(0, 24)
        self.spin_tab_cnt.setPrefix("#")
        _compact_spin(self.spin_tab_cnt)
        self.spin_tab_w = QDoubleSpinBox()
        self.spin_tab_w.setRange(2.0, 40.0)
        self.spin_tab_w.setPrefix("W")
        _compact_spin(self.spin_tab_w)
        self.spin_tab_h = QDoubleSpinBox()
        self.spin_tab_h.setRange(1.0, 15.0)
        self.spin_tab_h.setPrefix("H")
        _compact_spin(self.spin_tab_h)
        t_row.addWidget(self.spin_tab_cnt)
        t_row.addWidget(self.spin_tab_w)
        t_row.addWidget(self.spin_tab_h)
        t_v.addLayout(t_row)
        self.chk_tabs_3d = QCheckBox("3D Ramped Tabs (Smooth Pyramid)")
        self.chk_tabs_3d.setToolTip("Smooth triangular ramp up and down over each tab so the bit leaves no vertical witness marks.")
        t_v.addWidget(self.chk_tabs_3d)
        self.btn_edit_tabs_2d = QPushButton("Edit Tabs on 2D Canvas")
        self.btn_edit_tabs_2d.setCheckable(True)
        self.btn_edit_tabs_2d.setToolTip("Interactive Holding Tabs (#8): Click 2D vector to place, drag to move, Shift+Click to delete.")
        self.btn_edit_tabs_2d.toggled.connect(self._on_edit_tabs_2d_toggled)
        t_v.addWidget(self.btn_edit_tabs_2d)
        f.addRow("Hold Tabs:", self.tabs_widget)
        sl.addLayout(f)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setMaximumHeight(12)
        self.progress_bar.setVisible(False)
        sl.addWidget(self.progress_bar)

        self.btn_calc_prev = QPushButton("Calculate && Preview")
        self.btn_calc_prev.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:6px 8px; border-radius:4px;")
        self.btn_calc_prev.clicked.connect(self.calculate_and_preview_active)
        sl.addWidget(self.btn_calc_prev)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        self.btn_save_op = QPushButton("Save Changes")
        self.btn_save_op.clicked.connect(self.save_active_op_settings)
        self.btn_close_op = QPushButton("Hide Settings")
        self.btn_close_op.clicked.connect(lambda: self.grp_op_settings.setVisible(False))
        btn_row.addWidget(self.btn_save_op, 1)
        btn_row.addWidget(self.btn_close_op, 1)
        sl.addLayout(btn_row)

        self.lbl_op_status = QLabel("Ready")
        self.lbl_op_status.setWordWrap(True)
        self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 600; color: #334155;")
        sl.addWidget(self.lbl_op_status)
        self.grp_op_settings.setVisible(False)
        lay.addWidget(self.grp_op_settings)

        # 4. Persistent Named Toolpaths List
        grp_list = QGroupBox("Saved Toolpaths")
        ll = QVBoxLayout(grp_list)
        ll.setContentsMargins(6, 6, 6, 6)
        ll.setSpacing(4)

        self.list_ops = QListWidget()
        self.list_ops.setMinimumHeight(130)
        self.list_ops.currentRowChanged.connect(self._on_list_row_clicked)
        ll.addWidget(self.list_ops)

        btn_defaults = QPushButton("Generate Recommended Toolpaths")
        btn_defaults.setToolTip("Detect artwork holes and active Front/Back 3D relief to build an ordered sequence.")
        btn_defaults.clicked.connect(self.populate_default_sequence)
        ll.addWidget(btn_defaults)

        vis_row = QHBoxLayout()
        vis_row.setSpacing(4)
        btn_tog_inc = QPushButton("Toggle Include ☑")
        btn_tog_inc.setToolTip("Toggle whether the selected operation is Included for export & Preview Included.")
        btn_tog_inc.clicked.connect(self._toggle_selected_included)
        btn_tog_vis = QPushButton("Toggle Visible 👁")
        btn_tog_vis.setToolTip("Toggle whether the selected operation is Visible in Preview Visible.")
        btn_tog_vis.clicked.connect(self._toggle_selected_visible)
        vis_row.addWidget(btn_tog_inc, 1)
        vis_row.addWidget(btn_tog_vis, 1)
        ll.addLayout(vis_row)

        lr = QHBoxLayout()
        lr.setSpacing(4)
        btn_up = QPushButton("Move Up")
        btn_up.clicked.connect(lambda: self._reorder(-1))
        btn_dn = QPushButton("Move Down")
        btn_dn.clicked.connect(lambda: self._reorder(+1))
        btn_del = QPushButton("Delete")
        btn_del.clicked.connect(self._delete_selected)
        lr.addWidget(btn_up, 1)
        lr.addWidget(btn_dn, 1)
        lr.addWidget(btn_del, 1)
        ll.addLayout(lr)

        calc_row = QHBoxLayout()
        calc_row.setSpacing(4)
        self.btn_calc_sel = QPushButton("Calc Selected")
        self.btn_calc_sel.setToolTip("Calculate and validate only the currently selected toolpath.")
        self.btn_calc_sel.clicked.connect(lambda: self.calculate_operations("selected"))
        self.btn_calc_vis = QPushButton("Calc Visible")
        self.btn_calc_vis.setToolTip("Calculate all Visible (👁) toolpaths without touching hidden ones.")
        self.btn_calc_vis.clicked.connect(lambda: self.calculate_operations("visible"))
        self.btn_calc_all = QPushButton("Calc All")
        self.btn_calc_all.setToolTip("Calculate every toolpath in the list regardless of checkboxes.")
        self.btn_calc_all.clicked.connect(lambda: self.calculate_operations("all"))
        calc_row.addWidget(self.btn_calc_sel, 1)
        calc_row.addWidget(self.btn_calc_vis, 1)
        calc_row.addWidget(self.btn_calc_all, 1)
        ll.addLayout(calc_row)

        tpl_row = QHBoxLayout()
        tpl_row.setSpacing(4)
        self.btn_job_sheet = QPushButton("Job Sheet…")
        self.btn_job_sheet.setToolTip("Export a printable HTML Job Setup Sheet (stock, tools, RPM, feeds, estimated time).")
        self.btn_job_sheet.clicked.connect(self.export_job_setup_sheet_dialog)
        self.btn_save_tpl = QPushButton("Save Tpl…")
        self.btn_save_tpl.setToolTip("Save current toolpath sequence as a reusable JSON Toolpath Template.")
        self.btn_save_tpl.clicked.connect(self.save_toolpath_template_dialog)
        self.btn_load_tpl = QPushButton("Load Tpl…")
        self.btn_load_tpl.setToolTip("Load a saved JSON Toolpath Template into this project.")
        self.btn_load_tpl.clicked.connect(self.load_toolpath_template_dialog)
        tpl_row.addWidget(self.btn_job_sheet, 1)
        tpl_row.addWidget(self.btn_save_tpl, 1)
        tpl_row.addWidget(self.btn_load_tpl, 1)
        ll.addLayout(tpl_row)

        self.btn_quick_test_sim = QPushButton("▶ Test && Simulate Carved Wood (All Toolpaths)")
        self.btn_quick_test_sim.setToolTip(
            "One-click test simulation: recalculates all checked toolpaths (roughing, ball-nose finishing, 22-hole cutouts) "
            "and opens the 3D Carved Wood Simulation preview."
        )
        self.btn_quick_test_sim.setStyleSheet("background:#15803d; color:white; font-weight:700; padding:6px; border-radius:4px;")
        self.btn_quick_test_sim.clicked.connect(self.run_quick_test_simulation)
        ll.addWidget(self.btn_quick_test_sim)

        batch_row = QHBoxLayout()
        batch_row.setSpacing(4)
        self.btn_recalc_all = QPushButton("Recalculate All")
        self.btn_recalc_all.setToolTip("Recalculate all enabled toolpaths after editing vectors or sizes.")
        self.btn_recalc_all.clicked.connect(self.recalculate_all_operations)
        self.btn_export_single_tap = QPushButton("Export (1 File)…")
        self.btn_export_single_tap.setToolTip("Save all enabled toolpaths (sharing a face) into a single combined .tap G-code file.")
        self.btn_export_single_tap.clicked.connect(self.export_checked_single_file_dialog)
        batch_row.addWidget(self.btn_recalc_all, 1)
        batch_row.addWidget(self.btn_export_single_tap, 1)
        ll.addLayout(batch_row)

        # Extra CAM Utilities Row: Numbered Multi-File (#5), Merge by Part (#29), Time Summary Clock (#18), 2D Overlay (#11)
        util_row1 = QHBoxLayout()
        util_row1.setSpacing(4)
        self.btn_export_numbered = QPushButton("Export Numbered…")
        self.btn_export_numbered.setToolTip("Export all checked toolpaths as separate numbered files (1_Pocket.tap, 2_VCarve.tap, ...).")
        self.btn_export_numbered.clicked.connect(self.export_numbered_files_dialog)
        self.btn_merge_by_part = QPushButton("Merge by Part…")
        self.btn_merge_by_part.setToolTip("Merge Same-Bit Toolpaths by Part (#29): finishes Part 1 before moving to Part 2.")
        self.btn_merge_by_part.clicked.connect(self.export_merged_by_part_dialog)
        util_row1.addWidget(self.btn_export_numbered, 1)
        util_row1.addWidget(self.btn_merge_by_part, 1)
        ll.addLayout(util_row1)

        util_row2 = QHBoxLayout()
        util_row2.setSpacing(4)
        self.btn_time_clock = QPushButton("⏱ Time Summary")
        self.btn_time_clock.setToolTip("1-Click Toolpath Time Summary (#18): compare runtimes side-by-side and total job time.")
        self.btn_time_clock.clicked.connect(self.open_time_summary_dialog)
        self.chk_2d_overlay = QCheckBox("2D Path Overlay")
        self.chk_2d_overlay.setToolTip("Show calculated 2D toolpath lines directly on the 2D canvas (#11).")
        self.chk_2d_overlay.toggled.connect(self._refresh_2d_toolpath_overlay)
        self.chk_2d_solid = QCheckBox("Solid")
        self.chk_2d_solid.setToolTip("Show shaded cutter width in 2D Toolpath Overlay (#11).")
        self.chk_2d_solid.toggled.connect(self._refresh_2d_toolpath_overlay)
        util_row2.addWidget(self.btn_time_clock, 1)
        util_row2.addWidget(self.chk_2d_overlay)
        util_row2.addWidget(self.chk_2d_solid)
        ll.addLayout(util_row2)
        lay.addWidget(grp_list)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    # =========================================================================
    # REFRESH & DATA SYNC
    # =========================================================================

    def refresh(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        self._setup = sess.get_two_sided_setup()
        doc = sess.doc
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        fz = "Top" if self._setup.front_z_zero == "stock_top" else "Table"
        bz = "Table" if self._setup.back_z_zero == "spoilboard" else "Top"
        self.lbl_mat_summary.setText(
            f"Wood: {sw:.0f} × {sh:.0f} × {st:.0f} mm\n"
            f"Z Zero: {fz} / {bz} · {self._setup.machine.post_dialect.capitalize()}"
        )
        self._refresh_tool_combo()
        self._refresh_ops_list()

    def _refresh_tool_combo(self) -> None:
        if self._setup is None:
            return
        cur = self.combo_op_tool.currentData()
        self.combo_op_tool.blockSignals(True)
        self.combo_op_tool.clear()
        for t in self._setup.tool_library:
            self.combo_op_tool.addItem(f"{t.tool_id}: {t.name}", t.tool_id)
        if cur:
            idx = self.combo_op_tool.findData(cur)
            if idx >= 0:
                self.combo_op_tool.setCurrentIndex(idx)
        self.combo_op_tool.blockSignals(False)
        if hasattr(self, "combo_clear_tool"):
            cur_c = self.combo_clear_tool.currentData()
            self.combo_clear_tool.blockSignals(True)
            self.combo_clear_tool.clear()
            self.combo_clear_tool.addItem("None (V-Bit Only)", "")
            for t in self._setup.tool_library:
                self.combo_clear_tool.addItem(f"{t.tool_id}: {t.name}", t.tool_id)
            if cur_c:
                ic = self.combo_clear_tool.findData(cur_c)
                if ic >= 0:
                    self.combo_clear_tool.setCurrentIndex(ic)
            self.combo_clear_tool.blockSignals(False)

    def _refresh_ops_list(self) -> None:
        if self._setup is None:
            return
        from cnc_vector_studio.cam.pipeline_state import is_operation_stale

        sess = self._get_session()
        doc = getattr(sess, "doc", None) if sess is not None else None
        cur_row = self.list_ops.currentRow()
        self.list_ops.blockSignals(True)
        self.list_ops.clear()
        for op in self._setup.operations:
            if doc is not None and is_operation_stale(doc, op):
                op.status = "stale"
            inc_mark = "☑" if op.enabled else "☐"
            vis_mark = "👁" if getattr(op, "visible", True) else "·"
            st = str(op.status or "pending").lower()
            if st == "stale":
                st_tag = "STALE"
            elif st == "needs_recalc":
                st_tag = "NEEDS CALC"
            elif st == "blocked":
                st_tag = "NO CUT"
            elif st == "sim_pass":
                st_tag = "SIM PASS"
            elif st == "sim_issues":
                st_tag = "WARNING"
            else:
                st_tag = st.upper()
            t_str = f"{op.est_time_min:.1f}m" if op.est_time_min > 0 else "0m"
            t = self._setup.get_tool(op.tool_id)
            t_lbl = f"{t.name} (Ø{t.diameter_mm:g}mm)" if t is not None else op.tool_id
            sel_cnt = len(getattr(op, "selected_path_ids", []) or [])
            sel_tag = f" · {sel_cnt}v" if sel_cnt > 0 else ""
            item = QListWidgetItem(
                f"{inc_mark}{vis_mark} [{op.face[0].upper()}] {op.name} · {t_lbl}{sel_tag} · {t_str} · [{st_tag}]"
            )
            item.setData(Qt.ItemDataRole.UserRole, op.op_id)
            reason = getattr(op, "blocked_reason", "") or ""
            tip = f"{op.name} ({op.face.upper()}) · {t_lbl} · {op.spindle_rpm} RPM · {st_tag}"
            if reason:
                tip += f"\nReason: {reason}"
            item.setToolTip(tip)
            self.list_ops.addItem(item)
        self.list_ops.blockSignals(False)
        if 0 <= cur_row < self.list_ops.count():
            self.list_ops.setCurrentRow(cur_row)

    def _toggle_selected_included(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        op.enabled = not op.enabled
        self.chk_op_on.setChecked(op.enabled)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.toolpaths_changed.emit()

    def _toggle_selected_visible(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        op.visible = not bool(getattr(op, "visible", True))
        self.chk_op_vis.setChecked(op.visible)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.toolpaths_changed.emit()

    # =========================================================================
    # OPERATION CREATION, EDITING, CALCULATION & SYNCHRONIZED INTERACTIVE PREVIEW
    # =========================================================================

    def add_and_edit_operation(self, op_kind: OpKind, def_tool_id: str, label: str) -> int:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return -1
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        t = self._setup.get_tool(def_tool_id)
        n = len(self._setup.operations) + 1
        short_lbl = label.split("(")[0].strip()
        new_op = CAMOperationSpec(
            op_id=f"op_{int(time.time() * 1000)}_{n}",
            name=f"{n}. {short_lbl}",
            op_kind=op_kind,
            face="front",
            tool_id=t.tool_id,
            spindle_rpm=t.spindle_rpm,
            feed_rate_mm_min=t.feed_rate_mm_min,
            plunge_rate_mm_min=t.plunge_rate_mm_min,
            pass_depth_mm=t.pass_depth_mm,
            stepover_pct=t.stepover_pct,
            safe_z_mm=t.safe_z_mm,
            status="pending",
        )
        self._setup.operations.append(new_op)
        sess.save_two_sided_setup(self._setup)
        self.lbl_pal_active.setText(f"Editing: {short_lbl}")
        self._refresh_ops_list()
        idx = len(self._setup.operations) - 1
        self.list_ops.setCurrentRow(idx)
        self._load_op_into_editor(idx)
        self.toolpaths_changed.emit()
        return idx

    def _on_list_row_clicked(self, row: int) -> None:
        if self._setup is not None and 0 <= row < len(self._setup.operations):
            self._load_op_into_editor(row)
            op = self._setup.operations[row]
            win = self.window()
            vv = getattr(win, "vector_view", None) if win is not None else None
            if vv is not None:
                sel_ids = list(getattr(op, "selected_path_ids", []) or [])
                if sel_ids:
                    vv._selected_path_ids = sel_ids
                    vv.update()
            if op.op_id in self._sim_cache:
                self.toolpath_sim_ready.emit(self._sim_cache[op.op_id])

    def _load_op_into_editor(self, row: int) -> None:
        if self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        self._editing_op_idx = row
        op = self._setup.operations[row]
        for k, b in self._op_buttons.items():
            if b.isCheckable():
                b.setChecked(k == op.op_kind)
        self.grp_op_settings.setTitle(f"Settings — {op.op_kind.replace('_', ' ').title()}")
        sel_ids = list(getattr(op, "selected_path_ids", []) or [])
        sel_info = f" · Targets: {len(sel_ids)} vector(s)" if sel_ids else " · Targets: Auto by Role/Boundary"
        self.lbl_op_geom.setText(f"Geometry: {OP_GEOMETRY_LABELS.get(op.op_kind, op.op_kind)}{sel_info}")
        self.chk_op_on.setChecked(op.enabled)
        self.chk_op_vis.setChecked(bool(getattr(op, "visible", True)))
        self.txt_op_name.setText(op.name)
        idx_f = self.combo_op_face.findData(op.face)
        if idx_f >= 0:
            self.combo_op_face.setCurrentIndex(idx_f)
        self._refresh_tool_combo()
        idx_t = self.combo_op_tool.findData(op.tool_id)
        if idx_t >= 0:
            self.combo_op_tool.blockSignals(True)
            self.combo_op_tool.setCurrentIndex(idx_t)
            self.combo_op_tool.blockSignals(False)
        self.spin_start_d.setValue(float(getattr(op, "start_depth_mm", 0.0)))
        cut_val = float(op.prism_depth_mm) if op.op_kind == "prism_carving" else float(op.target_depth_mm)
        self.spin_cut_d.setValue(cut_val)
        self.spin_pass_d.setValue(float(op.pass_depth_mm))
        self.spin_step_pct.setValue(float(op.stepover_pct))
        self.spin_feed.setValue(float(op.feed_rate_mm_min))
        self.spin_plunge.setValue(float(op.plunge_rate_mm_min))
        self.spin_rpm.setValue(int(op.spindle_rpm))
        self.spin_safe_z.setValue(float(op.safe_z_mm))
        self.spin_ramp_len.setValue(float(getattr(op, "ramp_length_mm", 12.0)))
        idx_dir = self.combo_cut_dir.findData(str(getattr(op, "cut_direction", "conventional")))
        if idx_dir >= 0:
            self.combo_cut_dir.setCurrentIndex(idx_dir)
        self.spin_dwell.setValue(float(getattr(op, "dwell_sec", 0.0)))
        is_drill = op.op_kind == "dowel_drill"
        self.lbl_dwell_row.setVisible(is_drill)
        self.spin_dwell.setVisible(is_drill)
        self.chk_project_3d.setChecked(bool(getattr(op, "project_onto_3d", False)))
        self.chk_project_3d.setVisible(op.op_kind in ("2d_engrave", "2d_pocket", "sketch_carve"))
        self.chk_selected_only.setChecked(bool(getattr(op, "selected_path_ids", [])))
        self.chk_selected_only.setVisible(op.op_kind in ("2d_engrave", "2d_pocket", "2d_inside_cut", "2d_outside_tabs", "prism_carving"))
        is_sketch = op.op_kind == "sketch_carve"
        self.spin_sketch_thick.setValue(int(getattr(op, "sketch_line_thickness", 30) or 30))
        self.spin_sketch_flat.setValue(float(getattr(op, "sketch_flat_depth_mm", 0.0) or 0.0))
        self.lbl_sketch_row.setVisible(is_sketch)
        self.sketch_widget.setVisible(is_sketch)
        is_3d_op = op.op_kind in ("3d_roughing", "3d_finishing", "3d_rest_machining")
        self.grp_3d_opts.setVisible(is_3d_op)
        idx_b = self.combo_3d_boundary.findData(str(getattr(op, "machining_boundary", "model") or "model"))
        if idx_b >= 0:
            self.combo_3d_boundary.setCurrentIndex(idx_b)
        self.spin_3d_bnd_off.setValue(float(getattr(op, "boundary_offset_mm", 0.0) or 0.0))
        def_strat = "z_level" if op.op_kind == "3d_roughing" else "raster"
        idx_st = self.combo_3d_strategy.findData(str(getattr(op, "strategy_3d", def_strat) or def_strat))
        if idx_st >= 0:
            self.combo_3d_strategy.setCurrentIndex(idx_st)
        self.spin_3d_allowance.setValue(float(getattr(op, "stock_to_leave_mm", 0.5) or 0.0))
        self.spin_3d_angle.setValue(float(getattr(op, "raster_angle_deg", 0.0) or 0.0))
        self.spin_tab_cnt.setValue(int(op.tab_count))
        self.spin_tab_w.setValue(float(op.tab_width_mm))
        self.spin_tab_h.setValue(float(op.tab_height_mm))
        self.chk_tabs_3d.setChecked(bool(getattr(op, "tabs_3d", True)))
        self.tabs_widget.setVisible(op.op_kind == "2d_outside_tabs")
        # Load Advanced Precision & Automation controls (#8, #9, #10, #21-#28)
        idx_pm = self.combo_profile_mode.findData(str(getattr(op, "profile_mode", "outside") or "outside"))
        if idx_pm >= 0:
            self.combo_profile_mode.setCurrentIndex(idx_pm)
        self.spin_fit_allow.setValue(float(getattr(op, "fit_allowance_mm", 0.0) or 0.0))
        self.chk_sep_last.setChecked(bool(getattr(op, "separate_last_pass", False)))
        self.spin_sep_last_mm.setValue(float(getattr(op, "separate_last_pass_mm", 0.5) or 0.5))
        self.spin_last_z_th.setValue(float(getattr(op, "last_pass_thickness_mm", 0.0) or 0.0))
        idx_sp = self.combo_start_pt.findData(str(getattr(op, "start_point_mode", "optimize") or "optimize"))
        if idx_sp >= 0:
            self.combo_start_pt.setCurrentIndex(idx_sp)
        self.spin_flat_depth.setValue(float(getattr(op, "flat_depth_mm", 0.0) or 0.0))
        idx_ct = self.combo_clear_tool.findData(str(getattr(op, "clearance_tool_id", "") or ""))
        if idx_ct >= 0:
            self.combo_clear_tool.setCurrentIndex(idx_ct)
        idx_vs = self.combo_vec_sel.findData(str(getattr(op, "vector_selector_mode", "manual") or "manual"))
        if idx_vs >= 0:
            self.combo_vec_sel.setCurrentIndex(idx_vs)
        self.txt_depth_formula.setText(str(getattr(op, "depth_formula", "") or ""))
        self.spin_arr_r.setValue(max(1, int(getattr(op, "array_rows", 1) or 1)))
        self.spin_arr_c.setValue(max(1, int(getattr(op, "array_cols", 1) or 1)))
        self.spin_arr_gap.setValue(float(getattr(op, "array_gap_x_mm", 10.0) or 10.0))
        self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 600; color: #334155;")
        self.lbl_op_status.setText(f"Status: {op.status.upper()} | Est. Time: {op.est_time_min:.1f} min")
        self.grp_op_settings.setVisible(True)

    def _on_tool_combo_changed(self) -> None:
        if self._setup is None or not self.grp_op_settings.isVisible():
            return
        tid = str(self.combo_op_tool.currentData() or "")
        t = self._setup.get_tool(tid)
        self.spin_rpm.setValue(int(t.spindle_rpm))
        self.spin_feed.setValue(float(t.feed_rate_mm_min))
        self.spin_plunge.setValue(float(t.plunge_rate_mm_min))
        self.spin_pass_d.setValue(float(t.pass_depth_mm))
        self.spin_step_pct.setValue(float(t.stepover_pct))
        self.spin_safe_z.setValue(float(t.safe_z_mm))

    def save_active_op_settings(self) -> CAMOperationSpec | None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return None
        if not (0 <= self._editing_op_idx < len(self._setup.operations)):
            cur = self.list_ops.currentRow()
            if 0 <= cur < len(self._setup.operations):
                self._load_op_into_editor(cur)
            elif self._setup.operations:
                self._load_op_into_editor(0)
            else:
                return None
        op = self._setup.operations[self._editing_op_idx]
        op.enabled = self.chk_op_on.isChecked()
        op.visible = self.chk_op_vis.isChecked()
        op.name = self.txt_op_name.text().strip() or op.name
        op.face = "back" if self.combo_op_face.currentData() == "back" else "front"
        op.tool_id = str(self.combo_op_tool.currentData() or op.tool_id)
        op.start_depth_mm = float(self.spin_start_d.value())
        if op.op_kind == "prism_carving":
            op.prism_depth_mm = float(self.spin_cut_d.value())
        else:
            op.target_depth_mm = float(self.spin_cut_d.value())
        op.pass_depth_mm = float(self.spin_pass_d.value())
        op.stepover_pct = float(self.spin_step_pct.value())
        op.feed_rate_mm_min = float(self.spin_feed.value())
        op.plunge_rate_mm_min = float(self.spin_plunge.value())
        op.spindle_rpm = int(self.spin_rpm.value())
        op.safe_z_mm = float(self.spin_safe_z.value())
        op.ramp_length_mm = float(self.spin_ramp_len.value())
        op.cut_direction = "climb" if self.combo_cut_dir.currentData() == "climb" else "conventional"
        op.dwell_sec = float(self.spin_dwell.value())
        op.project_onto_3d = self.chk_project_3d.isChecked()
        if self.chk_selected_only.isChecked():
            win = self.window()
            vv = getattr(win, "vector_view", None)
            sel_ids = list(getattr(vv, "_selected_path_ids", []) or []) if vv is not None else []
            if sel_ids:
                op.selected_path_ids = sel_ids
        else:
            op.selected_path_ids = []
        op.sketch_line_thickness = int(self.spin_sketch_thick.value())
        op.sketch_flat_depth_mm = float(self.spin_sketch_flat.value())
        op.machining_boundary = str(self.combo_3d_boundary.currentData() or "model")
        op.boundary_offset_mm = float(self.spin_3d_bnd_off.value())
        op.strategy_3d = str(self.combo_3d_strategy.currentData() or "z_level")
        op.stock_to_leave_mm = float(self.spin_3d_allowance.value())
        op.raster_angle_deg = float(self.spin_3d_angle.value())
        op.tab_count = int(self.spin_tab_cnt.value())
        op.tab_width_mm = float(self.spin_tab_w.value())
        op.tab_height_mm = float(self.spin_tab_h.value())
        op.tabs_3d = self.chk_tabs_3d.isChecked()
        # Save Advanced Precision & Automation controls (#8, #9, #10, #21-#28)
        op.profile_mode = str(self.combo_profile_mode.currentData() or "outside")
        op.fit_allowance_mm = float(self.spin_fit_allow.value())
        op.separate_last_pass = self.chk_sep_last.isChecked()
        op.separate_last_pass_mm = float(self.spin_sep_last_mm.value())
        op.last_pass_thickness_mm = float(self.spin_last_z_th.value())
        op.start_point_mode = str(self.combo_start_pt.currentData() or "optimize")
        op.flat_depth_mm = float(self.spin_flat_depth.value())
        op.clearance_tool_id = str(self.combo_clear_tool.currentData() or "")
        op.vector_selector_mode = str(self.combo_vec_sel.currentData() or "manual")
        op.depth_formula = self.txt_depth_formula.text().strip()
        op.array_rows = int(self.spin_arr_r.value())
        op.array_cols = int(self.spin_arr_c.value())
        op.array_gap_x_mm = float(self.spin_arr_gap.value())
        op.array_gap_y_mm = float(self.spin_arr_gap.value())
        op.status = "needs_recalc"
        op.calculated_rev = ""
        op.blocked_reason = ""
        from cnc_vector_studio.cam.pipeline_state import bump_revision
        if getattr(sess, "doc", None) is not None:
            bump_revision(sess.doc, "setup", invalidate_ops=False)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.lbl_op_status.setText("Settings saved — click Calculate & Preview.")
        self.toolpaths_changed.emit()
        return op

    def calculate_and_preview_active(self) -> dict[str, Any] | None:
        """Generate G-code, run volumetric simulation with live progress, and open interactive zoom/pan preview."""
        sess = self._get_session()
        if sess is None or sess.doc is None:
            self.lbl_pal_active.setText("Open or trace a project before calculating toolpaths.")
            return None
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        op = self.save_active_op_settings()
        if op is None:
            self.grp_op_settings.setVisible(True)
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #b45309;")
            self.lbl_op_status.setText("No operation selected — click an operation icon or 'Default Sequence' first.")
            return None

        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(15)
        self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #0284c7;")
        self.lbl_op_status.setText(f"Calculating '{op.name}' ({op.face.upper()})...")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()

        try:
            doc = sess.doc
            tool = self._setup.get_tool(op.tool_id)
            eval_res = (
                evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)
                if getattr(doc, "paths", None)
                else None
            )
            self.progress_bar.setValue(45)
            QApplication.processEvents()

            sw = float(doc.stock_width_mm or doc.physical_width_mm)
            sh = float(doc.stock_height_mm or doc.physical_height_mm)
            st = float(eval_res.spec.stock_thickness_mm) if eval_res is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
            img_p = getattr(getattr(sess, "image_info", None), "normalized_rgba_path", None) or getattr(
                getattr(sess, "image_info", None), "source_path", None
            )

            g_lines = _generate_op_gcode_lines(
                op, tool, self._setup, doc, eval_res, sw, sh, st,
                project_name=getattr(doc, "project_name", None) or "CNC_Project",
                source_image_path=img_p,
            )
            tmp_dir = Path(tempfile.mkdtemp(prefix="cvs_op_sim_"))
            tap_path = tmp_dir / f"{op.op_id}.tap"
            tap_path.write_text("\n".join(g_lines) + "\n", encoding="utf-8")
            self.progress_bar.setValue(70)
            self.lbl_op_status.setText(f"Simulating material removal for '{op.name}'...")
            QApplication.processEvents()

            from cnc_vector_studio.cam.pipeline_state import op_revision_signature
            from cnc_vector_studio.cam.toolpath_preview_engine import parse_gcode_segments

            segs_parsed = parse_gcode_segments(tap_path.read_text(encoding="utf-8"))
            has_cut_moves = any(str(s.get("mode", "")).upper() in ("G1", "G2", "G3") for s in segs_parsed)
            sim = simulate_posted_gcode_volumetric(
                [{"gcode_path": str(tap_path), "tool_id": tool.tool_id, "face": op.face}],
                eval_res,
                self._setup,
                stock_w_mm=sw,
                stock_h_mm=sh,
                stock_th_mm=st,
                sim_step_mm=1.0,
            )
            cut_mm = sum(float(f.get("cut_distance_mm", 0.0)) for f in sim.parsed_files)
            op.last_gcode_path = str(tap_path)
            op.exported_tool_snapshot = snapshot_tool_for_export(tool, op)
            if not has_cut_moves or cut_mm < 0.05:
                op.est_time_min = 0.0
                op.status = "blocked"
                op.calculated_rev = ""
                op.blocked_reason = (
                    f"0 cut moves generated on {op.face.upper()} "
                    f"(verify 3D relief depth or contours on {op.face.upper()})."
                )
            else:
                op.est_time_min = round(max(0.1, cut_mm / max(100.0, float(op.feed_rate_mm_min))), 1)
                op.status = "sim_pass" if sim.passed else "sim_issues"
                op.calculated_rev = op_revision_signature(doc, op)
                op.blocked_reason = ""
            sess.save_two_sided_setup(self._setup)
            self._refresh_ops_list()

            self.progress_bar.setValue(100)
            payload = {
                "op_id": op.op_id,
                "op_name": op.name,
                "face": op.face,
                "sim": sim,
                "gcode_path": str(tap_path),
                "status": op.status,
                "blocked_reason": getattr(op, "blocked_reason", ""),
                "est_time_min": op.est_time_min,
                "max_gouge_mm": float(sim.max_gouge_mm),
                "min_wood_mm": float(sim.min_remaining_wood_mm),
            }
            self._sim_cache[op.op_id] = payload

            ok_col = "#059669" if sim.passed else "#dc2626"
            self.lbl_op_status.setStyleSheet(f"font-size: 10px; font-weight: 700; color: {ok_col};")
            self.lbl_op_status.setText(
                f"{op.status.upper()} · {op.est_time_min:.1f} min · Max Gouge: {sim.max_gouge_mm:.2f} mm · Min Wood: {sim.min_remaining_wood_mm:.2f} mm"
            )
            self.toolpath_sim_ready.emit(payload)
            self.toolpaths_changed.emit()
            return payload
        except Exception as exc:
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #dc2626;")
            self.lbl_op_status.setText(f"ERROR in '{op.name}': {exc}")
            return None
        finally:
            QApplication.restoreOverrideCursor()
            self.progress_bar.setVisible(False)

    def open_tool_database(self) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        dlg = ToolDatabaseDialog(self._setup, parent=self)
        if dlg.exec():
            sess.save_two_sided_setup(self._setup)
            self._refresh_tool_combo()
            self._refresh_ops_list()
            if dlg.affected_op_ids:
                self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #b45309;")
                self.lbl_op_status.setText(
                    f"Tool updated: {len(dlg.affected_op_ids)} dependent op(s) marked NEEDS RECALC."
                )
            self.toolpaths_changed.emit()

    def open_postprocessor_profiles_dialog(self) -> None:
        """Versioned, editable Mach3/Mach4 postprocessor profile editor with live preview & stock rollback."""
        from PySide6.QtWidgets import (
            QComboBox,
            QDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QMessageBox,
            QPlainTextEdit,
            QPushButton,
            QVBoxLayout,
        )
        from cnc_vector_studio.cam.postprocessors import (
            PostprocessorProfile,
            load_post_profiles,
            render_post_preview,
            rollback_to_stock_profile,
            save_custom_post_profile,
        )

        dlg = QDialog(self)
        dlg.setWindowTitle("Mach3 / Mach4 Postprocessor Profiles (Versioned & Rollback)")
        dlg.resize(740, 620)
        vl = QVBoxLayout(dlg)

        top = QHBoxLayout()
        top.addWidget(QLabel("Profile:"))
        combo = QComboBox()
        top.addWidget(combo, 1)
        lbl_ver = QLabel("")
        top.addWidget(lbl_ver)
        vl.addLayout(top)

        f = QFormLayout()
        e_name = QLineEdit()
        e_hdr = QPlainTextEdit(); e_hdr.setMaximumHeight(95)
        e_tc = QPlainTextEdit(); e_tc.setMaximumHeight(65)
        e_ftr = QPlainTextEdit(); e_ftr.setMaximumHeight(75)
        e_prev = QPlainTextEdit(); e_prev.setReadOnly(True)
        e_prev.setStyleSheet("font-family: Menlo, monospace; font-size: 11px; background: #0f172a; color: #e2e8f0;")
        f.addRow("Profile Name:", e_name)
        f.addRow("Header Template:", e_hdr)
        f.addRow("Tool Change Block:", e_tc)
        f.addRow("Footer Template:", e_ftr)
        f.addRow("Live Final Preview:", e_prev)
        vl.addLayout(f, 1)

        profiles: dict[str, PostprocessorProfile] = {}

        def _reload(select_id: str | None = None) -> None:
            profiles.clear()
            profiles.update(load_post_profiles())
            combo.blockSignals(True)
            combo.clear()
            for pid, prof in profiles.items():
                tag = "Stock" if prof.is_stock else f"Custom v{prof.version}"
                combo.addItem(f"{prof.name} [{tag}]", pid)
            if select_id:
                idx = combo.findData(select_id)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            combo.blockSignals(False)
            _load_cur()

        def _update_preview() -> None:
            pid = combo.currentData()
            cur = profiles.get(pid)
            if cur is None:
                return
            tmp = PostprocessorProfile(
                profile_id=cur.profile_id,
                dialect_id=cur.dialect_id,
                name=e_name.text().strip() or cur.name,
                version=cur.version,
                is_stock=cur.is_stock,
                header_template=e_hdr.toPlainText(),
                tool_change_template=e_tc.toPlainText(),
                footer_template=e_ftr.toPlainText(),
            )
            try:
                e_prev.setPlainText(render_post_preview(tmp))
            except Exception as exc:
                e_prev.setPlainText(f"Template placeholder error: {exc}")

        def _load_cur() -> None:
            pid = combo.currentData()
            cur = profiles.get(pid)
            if cur is None:
                return
            lbl_ver.setText("Read-only Stock Profile" if cur.is_stock else f"Version v{cur.version}")
            e_name.setText(cur.name)
            e_hdr.setPlainText(cur.header_template)
            e_tc.setPlainText(cur.tool_change_template)
            e_ftr.setPlainText(cur.footer_template)
            _update_preview()

        combo.currentIndexChanged.connect(_load_cur)
        e_hdr.textChanged.connect(_update_preview)
        e_tc.textChanged.connect(_update_preview)
        e_ftr.textChanged.connect(_update_preview)

        row = QHBoxLayout()
        b_save = QPushButton("Save New Version")
        b_save.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:5px 10px;")
        b_roll = QPushButton("Rollback to Stock")
        b_cls = QPushButton("Close")
        row.addWidget(b_save); row.addWidget(b_roll); row.addStretch(1); row.addWidget(b_cls)
        vl.addLayout(row)

        def _on_save() -> None:
            pid = combo.currentData()
            cur = profiles.get(pid)
            if cur is None:
                return
            new_p = PostprocessorProfile(
                profile_id=f"{cur.dialect_id}_custom" if cur.is_stock else cur.profile_id,
                dialect_id=cur.dialect_id,
                name=e_name.text().strip() or f"{cur.dialect_id.upper()} Custom",
                version=1 if cur.is_stock else cur.version + 1,
                is_stock=False,
                header_template=e_hdr.toPlainText(),
                tool_change_template=e_tc.toPlainText(),
                footer_template=e_ftr.toPlainText(),
            )
            saved = save_custom_post_profile(new_p)
            _reload(select_id=saved.profile_id)
            QMessageBox.information(dlg, "Postprocessor Saved", f"Saved '{saved.name}' (v{saved.version}). Stock profile remains available for rollback.")

        def _on_rollback() -> None:
            pid = combo.currentData()
            cur = profiles.get(pid)
            if cur is None:
                return
            st = rollback_to_stock_profile(cur.dialect_id)
            _reload(select_id=st.profile_id)
            QMessageBox.information(dlg, "Rolled Back", f"Restored stock profile '{st.name}'.")

        b_save.clicked.connect(_on_save)
        b_roll.clicked.connect(_on_rollback)
        b_cls.clicked.connect(dlg.accept)

        _reload()
        dlg.exec()

    def open_tap_backplot_dialog(self, tap_path: str | Path | None = None) -> None:
        """Parse an exported .tap file, strictly flag unsupported G/M-codes, and render volumetric removal."""
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QDialog, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout
        from cnc_vector_studio.cam.relief_cam import simulate_posted_gcode_file
        from cnc_vector_studio.cam.volumetric_sim import (
            compute_remaining_material_map,
            render_volumetric_sim_png,
            simulate_posted_gcode_volumetric,
        )

        if not tap_path:
            fp, _ = QFileDialog.getOpenFileName(
                self, "Open Exported .tap/.nc File to Backplot", str(Path.home() / "Desktop"), "G-Code (*.tap *.nc *.ngc *.gcode)"
            )
            if not fp:
                return
            tap_path = fp

        p = Path(tap_path)
        sess = self._get_session()
        setup = self._setup or (sess.get_two_sided_setup() if sess else None)
        sw = float(getattr(sess.doc, "stock_width_mm", 600.0)) if (sess and sess.doc) else 600.0
        sh = float(getattr(sess.doc, "stock_height_mm", 950.0)) if (sess and sess.doc) else 950.0
        st = float(getattr(sess.doc, "stock_thickness_mm", 25.0)) if (sess and sess.doc) else 25.0
        m = setup.machine if setup else None
        travel = (m.travel_x_mm, m.travel_y_mm, m.travel_z_mm) if m else (1200.0, 1200.0, 150.0)
        z_zero = getattr(setup, "z_zero_ref", "stock_top") if setup else "stock_top"
        sp_ctrl = m.spindle_control if m else "gcode_rpm"
        fixtures = [
            {"name": c.name, "x0_mm": c.x_mm, "x1_mm": c.x_mm + c.width_mm, "y0_mm": c.y_mm, "y1_mm": c.y_mm + c.height_mm,
             "top_z_mm": (c.z_height_mm if z_zero == "stock_top" else st + c.z_height_mm)}
            for c in (setup.clamps if setup else [])
        ]
        res = simulate_posted_gcode_file(
            p, travel_limits_mm=travel, stock_size_mm=(sw, sh, st), z_zero=z_zero, fixtures=fixtures, spindle_control=sp_ctrl
        )

        vol_png = b""
        rem_info: dict[str, Any] | None = None
        if setup is not None and sess is not None and sess.doc is not None:
            try:
                eval_res = evaluate_relief_model(sess.doc, resolution_override_mm=1.5, respect_level_visibility=False)
                tid = f"T{res['tools_used'][0]}" if res.get("tools_used") else (setup.operations[0].tool_id if setup.operations else "T1")
                face_d = "back" if res["detected_face"] == "back" else "front"
                vsim = simulate_posted_gcode_volumetric(
                    [{"gcode_path": str(p), "face": face_d, "tool_id": tid}],
                    eval_res,
                    setup,
                    stock_w_mm=sw,
                    stock_h_mm=sh,
                    stock_th_mm=st,
                    sim_step_mm=2.0,
                )
                vol_png = render_volumetric_sim_png(vsim, width=680, height=340)
                next_tool = setup.get_tool("T4") if setup else None
                rem_info = compute_remaining_material_map(vsim, next_tool=next_tool, face=face_d)
            except Exception:
                vol_png = b""
                rem_info = None

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Exported .tap Backplot — {p.name}")
        dlg.resize(740, 620)
        vl = QVBoxLayout(dlg)

        status_col = "#065f46" if res["passed"] else "#991b1b"
        bg_col = "#ecfdf5" if res["passed"] else "#fef2f2"
        lbl_hdr = QLabel(
            f"<b>{res['summary']}</b><br>"
            f"Units: <b>{res['units']}</b> · Mode: <b>{res['coord_mode']}</b> · Origin: <b>{res['work_origin']}</b> · "
            f"Spindle: <b>{res['spindle_state']}</b> ({res['spindle_rpm']} RPM) · Tools: {res['tools_used']}<br>"
            f"Safe Z: {res['safe_z_mm']} mm · Face/Flip: {res['detected_face']} / {res['detected_flip']} · "
            f"Time: {res['estimated_time_label']}<br>"
            f"Bounds X: {res['bounds_x_mm']} mm · Y: {res['bounds_y_mm']} mm · Z: {res['bounds_z_mm']} mm"
        )
        lbl_hdr.setWordWrap(True)
        lbl_hdr.setStyleSheet(f"font-size: 11px; color: {status_col}; background: {bg_col}; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px;")
        vl.addWidget(lbl_hdr)

        if vol_png:
            lbl_img = QLabel()
            pm = QPixmap()
            pm.loadFromData(vol_png)
            lbl_img.setPixmap(pm)
            lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
            vl.addWidget(lbl_img)

        if rem_info is not None:
            lbl_rem = QLabel(
                f"<b>Remaining Material ({rem_info['face'].upper()}):</b> Max {rem_info['max_remaining_mm']:.2f} mm · "
                f"Mean {rem_info['mean_remaining_mm']:.2f} mm · Area &gt; {rem_info['threshold_mm']} mm: "
                f"{rem_info['remaining_area_mm2']:.0f} mm² ({rem_info['remaining_pct']:.1f}%)<br>"
                f"<b>Next-Tool Reachability:</b> {rem_info['reach_note']}<br>"
                f"<i>{rem_info['finish_disclaimer']}</i>"
            )
            lbl_rem.setWordWrap(True)
            lbl_rem.setStyleSheet("font-size: 11px; color: #0f172a; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 5px; padding: 6px 8px;")
            vl.addWidget(lbl_rem)

        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        if res["findings"]:
            txt.setPlainText("\n".join(f"[{f['severity'].upper()}] {f['message']}  |  {f['gcode']}" for f in res["findings"]))
        else:
            txt.setPlainText("No blocking errors, unsupported G/M-codes, rapid crashes, or fixture collisions found in the exported .tap file.")
        vl.addWidget(txt, 1)

        btn_cls = QPushButton("Close")
        btn_cls.clicked.connect(dlg.accept)
        vl.addWidget(btn_cls, 0, Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def run_reach_and_collet_check(self) -> dict[str, Any] | None:
        """Run 3D Collet Nut, Flute-Length Reach, and Spindle Z-Travel collision checks."""
        from cnc_vector_studio.cam.two_sided_setup import check_3d_collet_and_reach_collisions

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        eval_res = evaluate_relief_model(sess.doc, resolution_override_mm=1.0, respect_level_visibility=False)
        res = check_3d_collet_and_reach_collisions(
            self._setup,
            front_z_mm=getattr(eval_res, "front_z_mm", None),
            back_z_mm=getattr(eval_res, "back_z_mm", None),
            grid_w_mm=float(getattr(sess.doc, "stock_width_mm", None) or getattr(sess.doc, "physical_width_mm", 600.0)),
            grid_h_mm=float(getattr(sess.doc, "stock_height_mm", None) or 950.0),
            stock_th_mm=float(getattr(sess.doc, "stock_thickness_mm", None) or 25.0),
        )
        if not res["passed"]:
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #b91c1c;")
            self.lbl_op_status.setText(res["summary"])
        elif res["warnings"]:
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #b45309;")
            self.lbl_op_status.setText("⚠ " + " | ".join(res["warnings"][:2]))
        else:
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #047857;")
            self.lbl_op_status.setText("✓ " + res["summary"])
        return res

    def export_all_operations(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        from cnc_vector_studio.cam.two_sided_setup import get_stale_enabled_ops

        sess = self._get_session()
        if sess is None or sess.doc is None or self._setup is None:
            return
        stale = get_stale_enabled_ops(self._setup)
        if stale:
            names = ", ".join(op.name for op in stale[:5])
            if len(stale) > 5:
                names += f" (+{len(stale) - 5} more)"
            msg = (
                f"Export blocked: {len(stale)} enabled toolpath(s) are marked NEEDS RECALC "
                f"({names}). Recalculate affected operations before exporting G-code."
            )
            self.lbl_op_status.setStyleSheet("font-size: 10px; font-weight: 700; color: #b91c1c;")
            self.lbl_op_status.setText(msg)
            QMessageBox.warning(self, "Stale G-Code Export Blocked", msg)
            return
        col_res = self.run_reach_and_collet_check()
        if col_res is not None and not col_res["passed"]:
            QMessageBox.warning(self, "Collet / Z-Travel Collision Blocked", col_res["summary"])
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Folder for Mach3/Mach4 .tap Package")
        if not dest:
            return
        eval_res = evaluate_relief_model(sess.doc, resolution_override_mm=0.75, respect_level_visibility=False)
        pkg = export_production_cam_package(
            sess.doc, eval_res, self._setup, dest,
            project_name=getattr(sess.doc, "project_name", None) or "CNC_Project",
            run_volumetric_sim=True, sim_step_mm=1.0,
        )
        # Post-export validation gate on every written .tap file
        from cnc_vector_studio.cam.two_sided_setup import audit_toolpaths_reach_and_collet
        audit = audit_toolpaths_reach_and_collet(
            pkg.get("exported_files", []),
            self._setup,
            front_z_mm=getattr(eval_res, "front_z_mm", None),
            back_z_mm=getattr(eval_res, "back_z_mm", None),
            stock_w_mm=float(getattr(sess.doc, "stock_width_mm", 600.0)),
            stock_h_mm=float(getattr(sess.doc, "stock_height_mm", 950.0)),
            stock_th_mm=float(getattr(sess.doc, "stock_thickness_mm", 25.0)),
        )
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        if not audit["passed"]:
            QMessageBox.warning(self, "Post-Export .tap Validation Blocked", audit["summary"])
        self.lbl_op_status.setText(f"Exported {len(pkg['exported_files'])} .tap files to {Path(dest).name}. {audit['summary']}")

    def populate_default_sequence(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        holes_info = sess.list_model_contours_and_holes()
        n_holes = len(holes_info.get("holes", []))
        self._setup.operations = build_default_operations(
            self._setup,
            has_back=(self._setup.job_type == "two_sided"),
            has_holes=(n_holes > 0),
            doc=sess.doc,
        )
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        if self.list_ops.count() > 0:
            self.list_ops.setCurrentRow(0)
        self.toolpaths_changed.emit()

    def _reorder(self, delta: int) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None:
            return
        nxt = row + delta
        if not (0 <= row < len(self._setup.operations)) or not (0 <= nxt < len(self._setup.operations)):
            return
        ops = self._setup.operations
        ops[row], ops[nxt] = ops[nxt], ops[row]
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.list_ops.setCurrentRow(nxt)

    def _delete_selected(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        self._setup.operations.pop(row)
        self._editing_op_idx = -1
        self.grp_op_settings.setVisible(False)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.toolpaths_changed.emit()

    def export_job_setup_sheet_to_path(self, out_html_path: str | Path) -> Path | None:
        """Export a printable HTML Job Setup Sheet to `out_html_path`."""
        from cnc_vector_studio.cam.production_cam import generate_job_setup_sheet_html
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        pname = Path(getattr(sess, "project_path", "") or "CNC_Project").stem
        out_p = generate_job_setup_sheet_html(self._setup, sess.doc, pname, Path(out_html_path))
        self.lbl_pal_active.setText(f"Saved Job Setup Sheet -> {out_p.name}")
        return out_p

    def export_job_setup_sheet_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save Job Setup Sheet (HTML)", "Job_Setup_Sheet.html", "HTML Files (*.html)")
        if path:
            out_p = self.export_job_setup_sheet_to_path(path)
            if out_p is not None:
                import webbrowser
                webbrowser.open(out_p.as_uri())

    def save_toolpath_template_file(self, out_json_path: str | Path) -> Path | None:
        """Save current operations list as a reusable JSON Toolpath Template."""
        import json
        sess = self._get_session()
        if sess is None or self._setup is None:
            return None
        payload = {
            "schema": "cnc_vector_studio.toolpath_template.v1",
            "operations": [op.to_dict() for op in self._setup.operations],
        }
        p = Path(out_json_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self.lbl_pal_active.setText(f"Saved Toolpath Template ({len(self._setup.operations)} ops) -> {p.name}")
        return p

    def save_toolpath_template_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Toolpath Template", "My_Toolpaths.toolpath_template.json", "Toolpath Template (*.toolpath_template.json *.json)"
        )
        if path:
            self.save_toolpath_template_file(path)

    def load_toolpath_template_file(self, json_path: str | Path) -> int:
        """Load a saved JSON Toolpath Template into the active project."""
        import json
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return 0
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        data = json.loads(Path(json_path).read_text(encoding="utf-8"))
        raw_ops = data.get("operations", []) if isinstance(data, dict) else []
        loaded = [CAMOperationSpec.from_dict(d) for d in raw_ops if isinstance(d, dict)]
        if not loaded:
            return 0
        self._setup.operations = loaded
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        if self.list_ops.count() > 0:
            self.list_ops.setCurrentRow(0)
        self.lbl_pal_active.setText(f"Loaded Toolpath Template ({len(loaded)} ops).")
        self.toolpaths_changed.emit()
        return len(loaded)

    def load_toolpath_template_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Toolpath Template", "", "Toolpath Template (*.toolpath_template.json *.json)"
        )
        if path:
            self.load_toolpath_template_file(path)

    def run_quick_test_simulation(self) -> None:
        """Recalculate active operations and open Simulate carved wood view using the unified pipeline."""
        from cnc_vector_studio.cam.pipeline_state import analyze_project_cam_readiness

        sess = self._get_session()
        self.calculate_operations("included")
        win = self.window()
        if win is not None and hasattr(win, "workspace_redesign") and hasattr(win.workspace_redesign, "open_preview_toolpaths_workspace"):
            win.workspace_redesign.open_preview_toolpaths_workspace()
        if win is not None and hasattr(win, "toolpath_preview_panel"):
            face = "front"
            if sess is not None and getattr(sess, "doc", None) is not None:
                info = analyze_project_cam_readiness(sess.doc)
                if info.get("has_back_relief") and not info.get("has_front_relief"):
                    face = "back"
            tpp = win.toolpath_preview_panel
            tpp.set_face(face)
            tpp.preview_included()

    def calculate_operations(self, mode: str = "all") -> int:
        """
        Calculate G-code, real cut-distance & time estimates for selected operations:
        mode = 'selected' | 'visible' | 'included' | 'all'
        """
        from cnc_vector_studio.cam.pipeline_state import op_revision_signature
        from cnc_vector_studio.cam.toolpath_preview_engine import parse_gcode_segments

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return 0
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()

        mode_n = str(mode or "all").strip().lower()
        if mode_n == "selected":
            return 1 if (self.calculate_and_preview_active() is not None) else 0

        doc = sess.doc
        eval_res = (
            evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)
            if getattr(doc, "paths", None)
            else None
        )
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(eval_res.spec.stock_thickness_mm) if eval_res is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        img_p = getattr(getattr(sess, "image_info", None), "normalized_rgba_path", None) or getattr(
            getattr(sess, "image_info", None), "source_path", None
        )

        count = 0
        blocked_count = 0
        tmp_dir = Path(tempfile.mkdtemp(prefix="cvs_batch_calc_"))
        for op in self._setup.operations:
            if mode_n in ("included", "checked", "enabled") and not op.enabled:
                continue
            if mode_n == "visible" and not bool(getattr(op, "visible", True)):
                continue
            tool = self._setup.get_tool(op.tool_id)
            g_lines = _generate_op_gcode_lines(
                op, tool, self._setup, doc, eval_res, sw, sh, st,
                project_name=getattr(doc, "project_name", None) or "CNC_Project",
                source_image_path=img_p,
            )
            gcode_txt = "\n".join(g_lines) + "\n"
            tap_path = tmp_dir / f"{op.op_id}.tap"
            tap_path.write_text(gcode_txt, encoding="utf-8")
            op.last_gcode_path = str(tap_path)
            op.exported_tool_snapshot = snapshot_tool_for_export(tool, op)

            segs = parse_gcode_segments(gcode_txt)
            cut_dist = 0.0
            has_cut = False
            for s in segs:
                if str(s.get("mode", "")).upper() in ("G1", "G2", "G3"):
                    has_cut = True
                    dx = float(s["x1"]) - float(s["x0"])
                    dy = float(s["y1"]) - float(s["y0"])
                    dz = float(s["z1"]) - float(s["z0"])
                    cut_dist += (dx * dx + dy * dy + dz * dz) ** 0.5

            if not has_cut or cut_dist < 0.05:
                op.status = "blocked"
                op.est_time_min = 0.0
                op.calculated_rev = ""
                op.blocked_reason = f"0 cut moves generated on {op.face.upper()}."
                blocked_count += 1
            else:
                op.status = "calculated"
                op.est_time_min = round(max(0.1, cut_dist / max(100.0, float(op.feed_rate_mm_min))), 1)
                op.calculated_rev = op_revision_signature(doc, op)
                op.blocked_reason = ""
                count += 1
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        msg = f"Calculated {count} toolpath(s)"
        if blocked_count > 0:
            msg += f" ({blocked_count} had 0 cut moves — see [NO CUT] tooltips)"
        self.lbl_pal_active.setText(msg + ".")
        self.toolpaths_changed.emit()
        return count

    def recalculate_all_operations(self) -> int:
        """Recalculate G-code & time estimates for all included operations in sequence."""
        return self.calculate_operations("included")

    def export_checked_single_file_to_path(self, out_tap_path: str | Path) -> Path | None:
        """Combine all enabled toolpaths into one sequential .tap G-code file."""
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        enabled_ops = [op for op in self._setup.operations if op.enabled]
        if not enabled_ops:
            self.lbl_pal_active.setText("Enable at least one toolpath before exporting.")
            return None
        doc = sess.doc
        eval_res = (
            evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)
            if getattr(doc, "paths", None)
            else None
        )
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(eval_res.spec.stock_thickness_mm) if eval_res is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        img_p = getattr(getattr(sess, "image_info", None), "normalized_rgba_path", None) or getattr(
            getattr(sess, "image_info", None), "source_path", None
        )
        combined: list[str] = [
            f"( CNC Vector Studio — Combined Toolpaths: {len(enabled_ops)} operation(s) )",
        ]
        for idx, op in enumerate(enabled_ops, start=1):
            tool = self._setup.get_tool(op.tool_id)
            lines = _generate_op_gcode_lines(
                op, tool, self._setup, doc, eval_res, sw, sh, st,
                project_name=getattr(doc, "project_name", None) or "CNC_Project",
                source_image_path=img_p,
            )
            # Strip trailing M30/M2 from intermediate ops so controller runs continuously to the end
            if idx < len(enabled_ops):
                lines = [ln for ln in lines if ln.strip().upper() not in ("M30", "M2", "%")]
            combined.append(f"( === OP {idx}: {op.name} [{op.tool_id}] === )")
            combined.extend(lines)
        p = Path(out_tap_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(combined) + "\n", encoding="utf-8")
        self.lbl_pal_active.setText(f"Exported {len(enabled_ops)} toolpath(s) -> {p.name}")
        return p

    def export_checked_single_file_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Checked Toolpaths (Single File)", "Combined_Toolpaths.tap", "G-Code (*.tap *.nc *.ngc)")
        if path:
            self.export_checked_single_file_to_path(path)

    # =========================================================================
    # INTERACTIVE TABS (#8), 2D OVERLAY (#11), CLOCK (#18), VARS (#27), NUMBERED (#5), MERGE (#29)
    # =========================================================================

    def _on_edit_tabs_2d_toggled(self, checked: bool) -> None:
        win = self.window()
        vv = getattr(win, "vector_view", None)
        if vv is None:
            return
        if checked:
            op = (
                self._setup.operations[self._editing_op_idx]
                if (self._setup and 0 <= self._editing_op_idx < len(self._setup.operations))
                else None
            )
            cur_tabs = list(getattr(op, "custom_tab_points_mm", []) or []) if op is not None else []
            vv.set_interactive_tabs_mm(cur_tabs)
            vv.set_interactive_tool("tabs")
            self.lbl_op_status.setText("2D Tab Edit ON: Click vector to add tab, drag to slide, Shift+Click to delete.")
        else:
            vv.set_interactive_tool("")
            self.lbl_op_status.setText("2D Tab Edit finished.")

    def set_current_op_custom_tabs(self, tabs_mm: list) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None or not (0 <= self._editing_op_idx < len(self._setup.operations)):
            return
        op = self._setup.operations[self._editing_op_idx]
        op.custom_tab_points_mm = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in (tabs_mm or []) if len(p) >= 2]
        sess.save_two_sided_setup(self._setup)
        self.lbl_op_status.setText(f"Saved {len(op.custom_tab_points_mm)} interactive holding tab(s).")

    def open_document_variables_dialog(self) -> None:
        """Document Variables Manager (#27): edit reusable named depth variables (e.g. top_text=3.0)."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QVBoxLayout
        sess = self._get_session()
        if sess is None:
            return
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        dlg = QDialog(self)
        dlg.setWindowTitle("Document Variables (Reusable Depth Formulas)")
        dlg.resize(380, 300)
        vl = QVBoxLayout(dlg)
        vl.addWidget(QLabel("Built-in variable: T = Stock Thickness (mm). Add custom variables below:"))
        lw = QListWidget()
        vl.addWidget(lw, 1)

        def _ref():
            lw.clear()
            for k, v in sorted((self._setup.document_variables or {}).items()):
                lw.addItem(f"{k} = {v:.3f} mm")

        _ref()
        add_r = QHBoxLayout()
        ed_k = QLineEdit()
        ed_k.setPlaceholderText("name (e.g. top_text)")
        sp_v = QDoubleSpinBox()
        sp_v.setRange(-500.0, 500.0)
        sp_v.setDecimals(3)
        sp_v.setValue(3.0)
        sp_v.setSuffix(" mm")
        btn_add = QPushButton("Add / Set")
        def _add():
            nm = ed_k.text().strip().replace(" ", "_")
            if nm and nm.isidentifier():
                self._setup.document_variables[nm] = float(sp_v.value())
                sess.save_two_sided_setup(self._setup)
                _ref()
                ed_k.clear()
        btn_add.clicked.connect(_add)
        add_r.addWidget(ed_k, 1)
        add_r.addWidget(sp_v)
        add_r.addWidget(btn_add)
        vl.addLayout(add_r)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.accept)
        vl.addWidget(bb)
        dlg.exec()

    def open_time_summary_dialog(self) -> None:
        """1-Click Toolpath Time Summary Clock Popup (#18)."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout
        if self._setup is None:
            self.refresh()
        ops = list(self._setup.operations) if self._setup else []
        dlg = QDialog(self)
        dlg.setWindowTitle("Toolpath Machining Time Summary")
        dlg.resize(480, 320)
        vl = QVBoxLayout(dlg)
        tbl = QTableWidget(len(ops), 4)
        tbl.setHorizontalHeaderLabels(["Toolpath", "Face", "Tool", "Est. Time"])
        total_min = 0.0
        for r, op in enumerate(ops):
            t_min = float(op.est_time_min or 0.0)
            if op.enabled:
                total_min += t_min
            tbl.setItem(r, 0, QTableWidgetItem(("✓ " if op.enabled else "○ ") + op.name))
            tbl.setItem(r, 1, QTableWidgetItem(op.face.upper()))
            tbl.setItem(r, 2, QTableWidgetItem(op.tool_id))
            tbl.setItem(r, 3, QTableWidgetItem(f"{t_min:.1f} min"))
        tbl.resizeColumnsToContents()
        vl.addWidget(tbl, 1)
        lbl_tot = QLabel(f"<b>Total Checked Runtime: {total_min:.1f} min ({total_min / 60.0:.2f} hr)</b>")
        lbl_tot.setStyleSheet("font-size: 13px; color: #0c4a6e; padding: 4px;")
        vl.addWidget(lbl_tot)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        bb.accepted.connect(dlg.accept)
        vl.addWidget(bb)
        dlg.exec()

    def export_numbered_files_to_dir(self, out_dir: str | Path) -> list[Path]:
        """Export all enabled toolpaths as execution-order numbered .tap files (#5)."""
        from cnc_vector_studio.cam.production_cam import export_numbered_toolpaths_package
        from cnc_vector_studio.relief.engine import evaluate_relief_model

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return []
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        doc = sess.doc
        ev = evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False) if getattr(doc, "paths", None) else None
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(ev.spec.stock_thickness_mm) if ev is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        img_p = getattr(getattr(sess, "image_info", None), "normalized_rgba_path", None) or getattr(getattr(sess, "image_info", None), "source_path", None)
        files = export_numbered_toolpaths_package(
            out_dir, setup=self._setup, doc=doc, front_eval=ev, back_eval=ev,
            stock_w=sw, stock_h=sh, stock_th=st,
            project_name=getattr(doc, "project_name", None) or "CNC_Project",
            source_image_path=img_p,
        )
        self.lbl_pal_active.setText(f"Exported {len(files)} numbered .tap file(s) -> {Path(out_dir).name}")
        return files

    def export_numbered_files_dialog(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose Folder for Numbered .tap Files", str(Path.home() / "Desktop"))
        if d:
            self.export_numbered_files_to_dir(d)

    def export_merged_by_part_to_path(self, out_path: str | Path) -> Path | None:
        """Merge Same-Bit Toolpaths by Part (#29)."""
        from cnc_vector_studio.cam.production_cam import export_merged_by_part_gcode
        from cnc_vector_studio.relief.engine import evaluate_relief_model

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        ops = [o for o in self._setup.operations if o.enabled]
        if not ops:
            return None
        doc = sess.doc
        ev = evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False) if getattr(doc, "paths", None) else None
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(ev.spec.stock_thickness_mm) if ev is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        res = export_merged_by_part_gcode(
            out_path, ops=ops, setup=self._setup, doc=doc, front_eval=ev, back_eval=ev,
            stock_w=sw, stock_h=sh, stock_th=st,
            project_name=getattr(doc, "project_name", None) or "CNC_Project",
        )
        if res:
            self.lbl_pal_active.setText(f"Exported Merged-By-Part G-Code -> {res.name}")
        return res

    def export_merged_by_part_dialog(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, "Export Merged-By-Part G-Code", "Merged_By_Part.tap", "G-Code (*.tap *.nc *.ngc)")
        if p:
            self.export_merged_by_part_to_path(p)

    def _refresh_2d_toolpath_overlay(self) -> None:
        """Update 2D Toolpath Line & Solid Preview Overlay on the 2D canvas (#11)."""
        from cnc_vector_studio.cam.production_cam import _generate_op_gcode_lines, extract_gcode_xy_polylines_mm
        from cnc_vector_studio.relief.engine import evaluate_relief_model

        win = self.window()
        vv = getattr(win, "vector_view", None)
        if vv is None or not hasattr(vv, "set_toolpath_2d_overlay"):
            return
        vis = bool(self.chk_2d_overlay.isChecked())
        if not vis:
            vv.set_toolpath_2d_overlay([], visible=False)
            return
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        ops = [o for o in self._setup.operations if o.enabled]
        if not ops:
            vv.set_toolpath_2d_overlay([], visible=False)
            return
        doc = sess.doc
        ev = evaluate_relief_model(doc, resolution_override_mm=1.5, respect_level_visibility=False) if getattr(doc, "paths", None) else None
        sw = float(doc.stock_width_mm or doc.physical_width_mm)
        sh = float(doc.stock_height_mm or doc.physical_height_mm)
        st = float(ev.spec.stock_thickness_mm) if ev is not None else float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        all_pls: list[list[tuple[float, float]]] = []
        dia = 3.175
        for op in ops[:4]:
            t = self._setup.get_tool(op.tool_id)
            dia = float(t.diameter_mm or 3.175)
            lines = _generate_op_gcode_lines(op, t, self._setup, doc, ev, sw, sh, st, project_name="Overlay")
            all_pls.extend(extract_gcode_xy_polylines_mm(lines, max_segments=4000))
        vv.set_toolpath_2d_overlay(all_pls, visible=True, solid=bool(self.chk_2d_solid.isChecked()), tool_diameter_mm=dia)
