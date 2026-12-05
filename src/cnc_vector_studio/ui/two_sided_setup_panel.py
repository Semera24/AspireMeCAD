"""Original CNC Vector Studio Workspace Panel:
Job Setup (Stock vs. Canvas vs. Finished Part, mm/inch, XY/Z Datum + Numeric Offset, Resolution & Material),
3D Component Levels (Show/Hide/Lock/Rename), Two-Sided Registration & Animated Flip,
Editable Tool Database, and Persistent Named Toolpaths Palette + Single/Full Volumetric Simulation & Export.
"""
from __future__ import annotations

import math
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.production_cam import _generate_op_gcode_lines, export_production_cam_package
from cnc_vector_studio.cam.two_sided_setup import (
    CAMOperationSpec,
    ClampZone,
    OpKind,
    ReliefLevelSpec,
    ToolEntry,
    TwoSidedSetupSpec,
    build_default_operations,
    generate_asymmetric_pins,
    get_stale_enabled_ops,
    mark_all_ops_needs_recalc,
    validate_part_stock_fixture_clearance,
    validate_tool_and_operations_against_machine,
)
from cnc_vector_studio.cam.volumetric_sim import render_volumetric_sim_png, simulate_posted_gcode_volumetric


class TwoSidedSetupPanel(QWidget):
    """Unified Job Setup, 3D Levels, Two-Sided Registration, Tool DB & Toolpaths Studio Panel."""

    preview_image_ready = Signal(bytes, str)
    setup_changed = Signal()
    levels_changed = Signal()
    open_toolpaths_requested = Signal()

    def __init__(self, get_session_fn: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_session = get_session_fn
        self._setup: TwoSidedSetupSpec | None = None
        self._flip_timer = QTimer(self)
        self._flip_timer.setInterval(85)
        self._flip_timer.timeout.connect(self._on_flip_anim_tick)
        self._flip_dir = 1
        self._build_ui()

    def _build_ui(self) -> None:
        from PySide6.QtWidgets import QAbstractSpinBox, QSizePolicy

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        inner.setMinimumWidth(0)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 6, 12, 14)
        lay.setSpacing(8)

        def _fit(w: QWidget) -> QWidget:
            w.setMinimumWidth(42)
            w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if isinstance(w, QAbstractSpinBox):
                w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
                w.setStyleSheet("padding: 2px 4px; font-size: 11px; color: #0f172a; background: #ffffff;")
            return w

        def _combo() -> QComboBox:
            cb = QComboBox()
            cb.setMinimumWidth(60)
            cb.setMinimumContentsLength(6)
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return cb

        # =====================================================================
        # 1. WOOD & JOB SETUP (Spacious, zero horizontal overflow, simple English)
        # =====================================================================
        grp_setup = QGroupBox("1. Wood && Job Setup")
        f_s = QFormLayout(grp_setup)
        f_s.setContentsMargins(8, 10, 8, 8)
        f_s.setSpacing(5)
        f_s.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.lbl_dim_summary = QLabel("Finished part: —\nCanvas: —\nWood blank: —")
        self.lbl_dim_summary.setWordWrap(True)
        self.lbl_dim_summary.setStyleSheet(
            "background: #0f172a; color: #e2e8f0; border: 1px solid #334155; "
            "border-radius: 5px; padding: 6px 8px; font-family: Menlo; font-size: 10px;"
        )
        f_s.addRow(self.lbl_dim_summary)

        # Editable Canvas, Wood Blank & Planned Target (unified with New Project!)
        cv_row = QHBoxLayout()
        cv_row.setSpacing(4)
        self.spin_canvas_w = QDoubleSpinBox()
        self.spin_canvas_w.setRange(20.0, 5000.0)
        self.spin_canvas_w.setDecimals(2)
        self.spin_canvas_w.setPrefix("W ")
        _fit(self.spin_canvas_w)
        self.spin_canvas_h = QDoubleSpinBox()
        self.spin_canvas_h.setRange(20.0, 5000.0)
        self.spin_canvas_h.setDecimals(2)
        self.spin_canvas_h.setPrefix("H ")
        _fit(self.spin_canvas_h)
        cv_row.addWidget(self.spin_canvas_w, 1)
        cv_row.addWidget(self.spin_canvas_h, 1)
        f_s.addRow("Canvas (mm):", cv_row)

        st_row = QHBoxLayout()
        st_row.setSpacing(3)
        self.spin_stock_w = QDoubleSpinBox()
        self.spin_stock_w.setRange(20.0, 5000.0)
        self.spin_stock_w.setDecimals(2)
        self.spin_stock_w.setPrefix("W ")
        _fit(self.spin_stock_w)
        self.spin_stock_h = QDoubleSpinBox()
        self.spin_stock_h.setRange(20.0, 5000.0)
        self.spin_stock_h.setDecimals(2)
        self.spin_stock_h.setPrefix("H ")
        _fit(self.spin_stock_h)
        self.spin_stock_th = QDoubleSpinBox()
        self.spin_stock_th.setRange(2.0, 400.0)
        self.spin_stock_th.setDecimals(2)
        self.spin_stock_th.setPrefix("T ")
        _fit(self.spin_stock_th)
        st_row.addWidget(self.spin_stock_w, 1)
        st_row.addWidget(self.spin_stock_h, 1)
        st_row.addWidget(self.spin_stock_th, 1)
        f_s.addRow("Wood Blank:", st_row)

        tg_row = QHBoxLayout()
        tg_row.setSpacing(4)
        self.spin_target_w = QDoubleSpinBox()
        self.spin_target_w.setRange(10.0, 5000.0)
        self.spin_target_w.setDecimals(2)
        self.spin_target_w.setPrefix("W ")
        _fit(self.spin_target_w)
        self.spin_target_h = QDoubleSpinBox()
        self.spin_target_h.setRange(10.0, 5000.0)
        self.spin_target_h.setDecimals(2)
        self.spin_target_h.setPrefix("H ")
        _fit(self.spin_target_h)
        tg_row.addWidget(self.spin_target_w, 1)
        tg_row.addWidget(self.spin_target_h, 1)
        f_s.addRow("Target Size:", tg_row)

        self.lbl_clearance_check = QLabel("Pin & clamp clearance: Ready")
        self.lbl_clearance_check.setWordWrap(True)
        self.lbl_clearance_check.setStyleSheet(
            "font-size: 10px; font-weight: 600; color: #065f46; background: #d1fae5; "
            "border: 1px solid #34d399; border-radius: 4px; padding: 5px;"
        )
        f_s.addRow(self.lbl_clearance_check)

        self.combo_job_type = _combo()
        self.combo_job_type.addItem("Two-Sided (Front & Back)", "two_sided")
        self.combo_job_type.addItem("One-Sided (Front Only)", "single_sided")
        f_s.addRow("Cutting Mode:", self.combo_job_type)

        self.combo_units = _combo()
        self.combo_units.addItem("Millimeters (mm)", "mm")
        self.combo_units.addItem("Inches (in)", "inch")
        self.combo_units.currentIndexChanged.connect(self._on_units_changed)
        f_s.addRow("Units:", self.combo_units)

        self.combo_flip_axis = _combo()
        self.combo_flip_axis.addItem("Left to Right (X Center)", "x_center")
        self.combo_flip_axis.addItem("Top to Bottom (Y Center)", "y_center")
        f_s.addRow("Flip Direction:", self.combo_flip_axis)

        self.combo_xy_datum = _combo()
        self.combo_xy_datum.addItem("Bottom-Left Corner", "lower_left")
        self.combo_xy_datum.addItem("Center of Wood", "center")
        self.combo_xy_datum.addItem("Alignment Pin #1", "pin_1")
        f_s.addRow("Start Corner:", self.combo_xy_datum)

        self.chk_xy_offset = QCheckBox("Use XY Offset")
        f_s.addRow("", self.chk_xy_offset)

        xy_off_row = QHBoxLayout()
        xy_off_row.setSpacing(4)
        self.spin_xy_off_x = QDoubleSpinBox()
        self.spin_xy_off_x.setRange(-2000, 2000)
        self.spin_xy_off_x.setPrefix("X ")
        _fit(self.spin_xy_off_x)
        self.spin_xy_off_y = QDoubleSpinBox()
        self.spin_xy_off_y.setRange(-2000, 2000)
        self.spin_xy_off_y.setPrefix("Y ")
        _fit(self.spin_xy_off_y)
        xy_off_row.addWidget(self.spin_xy_off_x, 1)
        xy_off_row.addWidget(self.spin_xy_off_y, 1)
        f_s.addRow("XY Offset:", xy_off_row)

        self.combo_front_z = _combo()
        self.combo_front_z.addItem("Top of Wood", "stock_top")
        self.combo_front_z.addItem("Machine Table", "spoilboard")
        f_s.addRow("Front Z Zero:", self.combo_front_z)

        self.combo_back_z = _combo()
        self.combo_back_z.addItem("Machine Table", "spoilboard")
        self.combo_back_z.addItem("Top of Wood", "stock_top")
        f_s.addRow("Back Z Zero:", self.combo_back_z)

        self.combo_mod_res = _combo()
        self.combo_mod_res.addItem("Standard (0.50 mm)", 0.50)
        self.combo_mod_res.addItem("High Detail (0.25 mm)", 0.25)
        self.combo_mod_res.addItem("Fast Draft (1.00 mm)", 1.00)
        f_s.addRow("3D Quality:", self.combo_mod_res)

        self.combo_mat_appear = _combo()
        self.combo_mat_appear.addItem("Matte Clay", "matte_clay")
        self.combo_mat_appear.addItem("Mahogany Wood", "warm_mahogany")
        self.combo_mat_appear.addItem("Light Birch", "light_birch")
        f_s.addRow("Wood Preview:", self.combo_mat_appear)
        lay.addWidget(grp_setup)

        # =====================================================================
        # 2. MACHINE & SPINDLE SETTINGS
        # =====================================================================
        grp_mach = QGroupBox("2. Machine && Spindle")
        f_m = QFormLayout(grp_mach)
        f_m.setContentsMargins(8, 10, 8, 8)
        f_m.setSpacing(5)
        f_m.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.combo_post = _combo()
        self.combo_post.addItem("Mach3 (.tap)", "mach3")
        self.combo_post.addItem("Mach4 (.tap)", "mach4")
        f_m.addRow("Controller:", self.combo_post)

        wcs_row = QHBoxLayout()
        wcs_row.setSpacing(4)
        self.txt_front_wcs = QLineEdit("G54")
        _fit(self.txt_front_wcs)
        self.txt_back_wcs = QLineEdit("G55")
        _fit(self.txt_back_wcs)
        wcs_row.addWidget(QLabel("Front:"))
        wcs_row.addWidget(self.txt_front_wcs, 1)
        wcs_row.addWidget(QLabel("Back:"))
        wcs_row.addWidget(self.txt_back_wcs, 1)
        f_m.addRow("Work Offsets:", wcs_row)

        m_row = QHBoxLayout()
        m_row.setSpacing(3)
        self.spin_mx = QDoubleSpinBox()
        self.spin_mx.setRange(100, 4000)
        self.spin_mx.setDecimals(0)
        self.spin_mx.setValue(1200)
        self.spin_mx.setPrefix("X ")
        _fit(self.spin_mx)
        self.spin_my = QDoubleSpinBox()
        self.spin_my.setRange(100, 4000)
        self.spin_my.setDecimals(0)
        self.spin_my.setValue(1200)
        self.spin_my.setPrefix("Y ")
        _fit(self.spin_my)
        self.spin_mz = QDoubleSpinBox()
        self.spin_mz.setRange(30, 600)
        self.spin_mz.setDecimals(0)
        self.spin_mz.setValue(150)
        self.spin_mz.setPrefix("Z ")
        _fit(self.spin_mz)
        m_row.addWidget(self.spin_mx, 1)
        m_row.addWidget(self.spin_my, 1)
        m_row.addWidget(self.spin_mz, 1)
        f_m.addRow("Table Size (mm):", m_row)

        rpm_row = QHBoxLayout()
        rpm_row.setSpacing(4)
        self.spin_min_rpm = QSpinBox()
        self.spin_min_rpm.setRange(1000, 30000)
        self.spin_min_rpm.setSingleStep(1000)
        self.spin_min_rpm.setValue(6000)
        _fit(self.spin_min_rpm)
        self.spin_max_rpm = QSpinBox()
        self.spin_max_rpm.setRange(3000, 40000)
        self.spin_max_rpm.setSingleStep(1000)
        self.spin_max_rpm.setValue(24000)
        _fit(self.spin_max_rpm)
        rpm_row.addWidget(self.spin_min_rpm, 1)
        rpm_row.addWidget(QLabel("to"))
        rpm_row.addWidget(self.spin_max_rpm, 1)
        f_m.addRow("Spindle RPM:", rpm_row)

        self.combo_spindle_ctrl = _combo()
        self.combo_spindle_ctrl.addItem("Automatic (G-Code RPM)", "gcode_rpm")
        self.combo_spindle_ctrl.addItem("Manual Speed Dial", "manual_dial")
        f_m.addRow("Speed Control:", self.combo_spindle_ctrl)

        off_row = QHBoxLayout()
        off_row.setSpacing(4)
        self.spin_meas_dx = QDoubleSpinBox()
        self.spin_meas_dx.setRange(-10, 10)
        self.spin_meas_dx.setDecimals(2)
        self.spin_meas_dx.setPrefix("dX ")
        _fit(self.spin_meas_dx)
        self.spin_meas_dy = QDoubleSpinBox()
        self.spin_meas_dy.setRange(-10, 10)
        self.spin_meas_dy.setDecimals(2)
        self.spin_meas_dy.setPrefix("dY ")
        _fit(self.spin_meas_dy)
        off_row.addWidget(self.spin_meas_dx, 1)
        off_row.addWidget(self.spin_meas_dy, 1)
        f_m.addRow("Flip Adjust (mm):", off_row)

        btn_save_setup = QPushButton("Save Setup && Check Machine")
        btn_save_setup.setStyleSheet("background: #0284c7; color: white; font-weight: bold; padding: 6px; border-radius: 4px;")
        btn_save_setup.clicked.connect(self._on_apply_setup)
        f_m.addRow(btn_save_setup)
        lay.addWidget(grp_mach)

        # =====================================================================
        # 3. ALIGNMENT PINS & BOARD FLIP
        # =====================================================================
        grp_reg = QGroupBox("3. Alignment Pins && Board Flip")
        rl = QVBoxLayout(grp_reg)
        rl.setContentsMargins(8, 10, 8, 8)
        rl.setSpacing(5)

        pin_row1 = QHBoxLayout()
        pin_row1.setSpacing(4)
        btn_auto_pins = QPushButton("Place 4 Pins")
        btn_auto_pins.clicked.connect(self._on_auto_pins)
        btn_add_clamp = QPushButton("Add Corner Clamps")
        btn_add_clamp.clicked.connect(self._on_add_corner_clamps)
        btn_manage_fix = QPushButton("Fixtures…")
        btn_manage_fix.setToolTip("Draw, edit, or remove custom clamps, screws, pins, and keep-out zones with real Z heights.")
        btn_manage_fix.clicked.connect(self.open_fixtures_dialog)
        pin_row1.addWidget(btn_auto_pins, 1)
        pin_row1.addWidget(btn_add_clamp, 1)
        pin_row1.addWidget(btn_manage_fix, 1)
        rl.addLayout(pin_row1)

        btn_verify_pins = QPushButton("Check Flip Alignment")
        btn_verify_pins.setStyleSheet("background: #059669; color: white; font-weight: bold; padding: 5px; border-radius: 4px;")
        btn_verify_pins.clicked.connect(self._on_verify_pins)
        rl.addWidget(btn_verify_pins)

        self.lbl_pin_status = QLabel("Alignment Check: Ready")
        self.lbl_pin_status.setWordWrap(True)
        self.lbl_pin_status.setStyleSheet("font-size: 10px; color: #334155;")
        rl.addWidget(self.lbl_pin_status)

        flip_row = QHBoxLayout()
        flip_row.setSpacing(5)
        flip_row.addWidget(QLabel("Flip:"))
        self.slider_flip = QSlider(Qt.Orientation.Horizontal)
        self.slider_flip.setRange(0, 180)
        self.slider_flip.setValue(0)
        self.slider_flip.valueChanged.connect(self._on_flip_slider_changed)
        self.btn_play_flip = QPushButton("Flip Preview")
        self.btn_play_flip.setCheckable(True)
        self.btn_play_flip.clicked.connect(self._on_toggle_flip_anim)
        flip_row.addWidget(self.slider_flip, 1)
        flip_row.addWidget(self.btn_play_flip)
        rl.addLayout(flip_row)
        lay.addWidget(grp_reg)

        # Quick shortcuts to the dedicated Tool Library & Toolpaths panel (no duplicated controls!)
        nav_row = QHBoxLayout()
        nav_row.setSpacing(5)
        self.btn_open_tool_db = QPushButton("Tool Library...")
        self.btn_open_tool_db.setStyleSheet("background:#1e293b; color:white; font-weight:600; padding:5px; border-radius:4px;")
        self.btn_open_tool_db.clicked.connect(self._on_open_tool_database)
        btn_go_tp = QPushButton("Go to Toolpaths →")
        btn_go_tp.setStyleSheet("background:#0284c7; color:white; font-weight:600; padding:5px; border-radius:4px;")
        btn_go_tp.clicked.connect(self.open_toolpaths_requested.emit)
        nav_row.addWidget(self.btn_open_tool_db, 1)
        nav_row.addWidget(btn_go_tp, 1)
        lay.addLayout(nav_row)

        # =====================================================================
        # HIDDEN LEGACY BACKING WIDGETS (Zero duplicate UI; preserves API compatibility)
        # Levels -> Left Dock 'Levels' tab | Tools -> Tool Library | Ops -> Toolpaths Studio
        # =====================================================================
        self._legacy_hidden_container = QWidget(self)
        self._legacy_hidden_container.setVisible(False)
        hl = QVBoxLayout(self._legacy_hidden_container)
        self.list_levels = QListWidget()
        self.list_levels.currentRowChanged.connect(self._on_level_selected)
        self.txt_level_name = QLineEdit()
        self.chk_level_vis = QCheckBox("Visible")
        self.chk_level_lock = QCheckBox("Lock")
        self.btn_create_round_shape = QPushButton("Create 3D Round Shape...")
        self.btn_create_round_shape.clicked.connect(self._on_open_round_shape_dialog)
        self.combo_tool_db = QComboBox()
        self.combo_tool_db.currentIndexChanged.connect(self._on_tool_selected)
        self.txt_tool_name = QLineEdit()
        self.combo_tool_type = QComboBox()
        for lbl, k in (
            ("Flat Endmill", "flat_endmill"),
            ("Ball Nose", "ball_nose"),
            ("Tapered Ball Nose", "tapered_ball_nose"),
            ("V-Bit", "v_bit"),
            ("Engraving Tool", "engraving"),
            ("Form Tool", "form_tool"),
            ("Drill", "drill"),
        ):
            self.combo_tool_type.addItem(lbl, k)
        self.spin_t_dia = QDoubleSpinBox()
        self.spin_t_dia.setRange(0.5, 50.0)
        self.spin_t_flute = QDoubleSpinBox()
        self.spin_t_flute.setRange(2.0, 120.0)
        self.spin_t_rpm = QSpinBox()
        self.spin_t_rpm.setRange(1000, 36000)
        self.spin_t_feed = QDoubleSpinBox()
        self.spin_t_feed.setRange(50, 10000)
        self.spin_t_plunge = QDoubleSpinBox()
        self.spin_t_plunge.setRange(30, 5000)
        self.spin_t_pass = QDoubleSpinBox()
        self.spin_t_pass.setRange(0.1, 25.0)
        self.spin_t_step = QDoubleSpinBox()
        self.spin_t_step.setRange(2.0, 100.0)
        self.spin_t_safez = QDoubleSpinBox()
        self.spin_t_safez.setRange(2.0, 80.0)
        self.lbl_tp_mat_strip = QLabel("")
        self.grp_prism = QGroupBox("")
        self.spin_prism_start = QDoubleSpinBox()
        self.spin_prism_depth = QDoubleSpinBox()
        self.spin_prism_depth.setValue(4.0)
        self.spin_prism_vec_w = QDoubleSpinBox()
        self.spin_prism_vec_w.setValue(12.0)
        self.combo_prism_dir = QComboBox()
        self.combo_prism_dir.addItem("Conventional", "conventional")
        self.combo_prism_dir.addItem("Climb", "climb")
        self.chk_prism_order = QCheckBox("Vector Order")
        self.lbl_prism_info = QLabel("")
        self.list_ops = QListWidget()
        self.list_ops.currentRowChanged.connect(self._on_op_selected)
        self.chk_op_enabled = QCheckBox("On")
        self.txt_op_name = QLineEdit()
        self.combo_op_face = QComboBox()
        self.combo_op_face.addItem("Front", "front")
        self.combo_op_face.addItem("Back", "back")
        self.combo_op_tool = QComboBox()
        self.spin_op_rpm = QSpinBox()
        self.spin_op_rpm.setRange(1000, 36000)
        self.btn_export_and_sim = QPushButton("Export")
        self.lbl_cam_val_status = QLabel("Ready")
        for hw in (
            self.list_levels, self.txt_level_name, self.chk_level_vis, self.chk_level_lock,
            self.btn_create_round_shape, self.combo_tool_db, self.txt_tool_name, self.combo_tool_type,
            self.spin_t_dia, self.spin_t_flute, self.spin_t_rpm, self.spin_t_feed, self.spin_t_plunge,
            self.spin_t_pass, self.spin_t_step, self.spin_t_safez, self.lbl_tp_mat_strip, self.grp_prism,
            self.spin_prism_start, self.spin_prism_depth, self.spin_prism_vec_w, self.combo_prism_dir,
            self.chk_prism_order, self.lbl_prism_info, self.list_ops, self.chk_op_enabled, self.txt_op_name,
            self.combo_op_face, self.combo_op_tool, self.spin_op_rpm, self.btn_export_and_sim, self.lbl_cam_val_status,
        ):
            hl.addWidget(hw)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    def _fmt_len(self, mm_val: float) -> str:
        u = str(self.combo_units.currentData() or "mm")
        if u == "inch":
            return f"{mm_val / 25.4:.3f} in"
        return f"{mm_val:.2f} mm"

    def _refresh_dim_summary(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        doc = sess.doc
        setup = self._setup or sess.get_two_sided_setup()
        st = sess.get_finished_size_status() if doc.paths else {}
        cw = float(doc.physical_width_mm)
        ch = float(doc.physical_height_mm)
        sw = float(st.get("stock_width_mm", doc.stock_width_mm or cw))
        sh = float(st.get("stock_height_mm", doc.stock_height_mm or ch))
        sth = float(st.get("stock_thickness_mm", getattr(doc, "stock_thickness_mm", 0.0) or sess._ensure_relief_spec().stock_thickness_mm))
        if doc.paths:
            pw = float(st.get("actual_width_mm", cw))
            ph = float(st.get("actual_height_mm", ch))
            part_tag = "LOCKED" if st.get("approved_size_locked") else "Measured"
        else:
            pw = float(setup.planned_target_width_mm)
            ph = float(setup.planned_target_height_mm)
            part_tag = "Planned target"
        meas = "MEASURED" if (st.get("stock_dimensions_measured") and not setup.stock_is_provisional) else "PROVISIONAL"
        self.lbl_dim_summary.setText(
            f"Finished part: {self._fmt_len(pw)} × {self._fmt_len(ph)} ({part_tag})\n"
            f"Canvas:        {self._fmt_len(cw)} × {self._fmt_len(ch)}\n"
            f"Wood blank:    {self._fmt_len(sw)} × {self._fmt_len(sh)} × {self._fmt_len(sth)} [{meas}]"
        )
        chk = validate_part_stock_fixture_clearance(
            canvas_w_mm=cw,
            canvas_h_mm=ch,
            stock_w_mm=sw,
            stock_h_mm=sh,
            stock_thick_mm=sth,
            part_w_mm=pw if (doc.paths or setup.planned_target_enabled) else None,
            part_h_mm=ph if (doc.paths or setup.planned_target_enabled) else None,
            job_type=setup.job_type,
        )
        if chk["status"] == "error":
            self.lbl_clearance_check.setStyleSheet(
                "font-size: 10px; font-weight: 700; color: #991b1b; background: #fee2e2; "
                "border: 1px solid #f87171; border-radius: 4px; padding: 5px;"
            )
            self.lbl_clearance_check.setText("✗ " + chk["summary"])
        elif chk["status"] == "warning":
            self.lbl_clearance_check.setStyleSheet(
                "font-size: 10px; font-weight: 700; color: #9a3412; background: #ffedd5; "
                "border: 1px solid #fb923c; border-radius: 4px; padding: 5px;"
            )
            self.lbl_clearance_check.setText("⚠ " + chk["summary"])
        else:
            self.lbl_clearance_check.setStyleSheet(
                "font-size: 10px; font-weight: 600; color: #065f46; background: #d1fae5; "
                "border: 1px solid #34d399; border-radius: 4px; padding: 5px;"
            )
            self.lbl_clearance_check.setText("✓ " + chk["summary"])

        if self._setup:
            self.lbl_tp_mat_strip.setText(
                f"Home: X{self._setup.home_x_mm:.0f} Y{self._setup.home_y_mm:.0f} Z{self._setup.home_z_mm:.0f} | "
                f"WCS: {self._setup.front_wcs}/{self._setup.back_wcs} | "
                f"Post: {self._setup.machine.post_dialect.upper()} | "
                f"Pins: {len(self._setup.pins)} | Clamps: {len(self._setup.clamps)}"
            )

    def _on_units_changed(self, _idx: int) -> None:
        if self._setup is not None:
            self._setup.display_units = "inch" if self.combo_units.currentData() == "inch" else "mm"
        self._refresh_dim_summary()

    def refresh_from_session(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        setup = sess.get_two_sided_setup()
        self._setup = setup

        def _set_combo(cb: QComboBox, val: Any) -> None:
            idx = cb.findData(val)
            if idx >= 0:
                cb.blockSignals(True)
                cb.setCurrentIndex(idx)
                cb.blockSignals(False)

        doc = sess.doc
        for sp, val in (
            (self.spin_canvas_w, float(doc.physical_width_mm)),
            (self.spin_canvas_h, float(doc.physical_height_mm)),
            (self.spin_stock_w, float(doc.stock_width_mm or doc.physical_width_mm)),
            (self.spin_stock_h, float(doc.stock_height_mm or doc.physical_height_mm)),
            (self.spin_stock_th, float(getattr(doc, "stock_thickness_mm", 0.0) or sess._ensure_relief_spec().stock_thickness_mm)),
            (self.spin_target_w, float(setup.planned_target_width_mm)),
            (self.spin_target_h, float(setup.planned_target_height_mm)),
        ):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)

        _set_combo(self.combo_job_type, setup.job_type)
        _set_combo(self.combo_units, setup.display_units)
        _set_combo(self.combo_flip_axis, setup.flip_axis)
        _set_combo(self.combo_xy_datum, setup.xy_datum)
        _set_combo(self.combo_front_z, setup.front_z_zero)
        _set_combo(self.combo_back_z, setup.back_z_zero)
        _set_combo(self.combo_mod_res, setup.modeling_resolution_mm)
        _set_combo(self.combo_mat_appear, setup.material_appearance)
        _set_combo(self.combo_post, setup.machine.post_dialect)
        _set_combo(self.combo_spindle_ctrl, setup.machine.spindle_control)
        self.chk_xy_offset.setChecked(setup.use_xy_offset)
        self.spin_xy_off_x.setValue(setup.xy_offset_x_mm)
        self.spin_xy_off_y.setValue(setup.xy_offset_y_mm)
        self.txt_front_wcs.setText(setup.front_wcs)
        self.txt_back_wcs.setText(setup.back_wcs)
        self.spin_mx.setValue(setup.machine.travel_x_mm)
        self.spin_my.setValue(setup.machine.travel_y_mm)
        self.spin_mz.setValue(setup.machine.travel_z_mm)
        self.spin_min_rpm.setValue(setup.machine.min_spindle_rpm)
        self.spin_max_rpm.setValue(setup.machine.max_spindle_rpm)
        self.spin_meas_dx.setValue(setup.measured_dx_mm)
        self.spin_meas_dy.setValue(setup.measured_dy_mm)

        self._refresh_dim_summary()
        self._refresh_levels_list()
        self._refresh_tool_combos()
        self._refresh_ops_list()

    def _refresh_levels_list(self) -> None:
        if self._setup is None:
            return
        self.list_levels.blockSignals(True)
        self.list_levels.clear()
        for lv in self._setup.relief_levels:
            v_ic = "👁" if lv.visible else "○"
            l_ic = "🔒" if lv.locked else "  "
            item = QListWidgetItem(f"{v_ic} {l_ic} [{lv.face.upper()}] {lv.name}")
            item.setData(Qt.ItemDataRole.UserRole, lv.level_id)
            self.list_levels.addItem(item)
        self.list_levels.blockSignals(False)
        if self.list_levels.count() > 0:
            self.list_levels.setCurrentRow(0)
        self.levels_changed.emit()

    def _on_level_selected(self, row: int) -> None:
        if self._setup is None or not (0 <= row < len(self._setup.relief_levels)):
            return
        lv = self._setup.relief_levels[row]
        self.txt_level_name.setText(lv.name)
        self.chk_level_vis.setChecked(lv.visible)
        self.chk_level_lock.setChecked(lv.locked)

    def _on_save_level(self) -> None:
        sess = self._get_session()
        row = self.list_levels.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.relief_levels)):
            return
        lv = self._setup.relief_levels[row]
        lv.name = self.txt_level_name.text().strip() or lv.name
        lv.visible = self.chk_level_vis.isChecked()
        lv.locked = self.chk_level_lock.isChecked()
        sess.save_two_sided_setup(self._setup)
        self._refresh_levels_list()

    def _on_add_level(self) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        n = len(self._setup.relief_levels) + 1
        self._setup.relief_levels.append(ReliefLevelSpec(f"lvl_{n}", f"3D Level {n}", "front", True, False))
        sess.save_two_sided_setup(self._setup)
        self._refresh_levels_list()

    def _refresh_tool_combos(self) -> None:
        if self._setup is None:
            return
        for cb in (self.combo_tool_db, self.combo_op_tool):
            cur = cb.currentData()
            cb.blockSignals(True)
            cb.clear()
            for t in self._setup.tool_library:
                cb.addItem(f"{t.tool_id}: {t.name} ({t.spindle_rpm} RPM)", t.tool_id)
            if cur:
                idx = cb.findData(cur)
                if idx >= 0:
                    cb.setCurrentIndex(idx)
            cb.blockSignals(False)
        self._on_tool_selected(self.combo_tool_db.currentIndex())

    def _refresh_ops_list(self) -> None:
        if self._setup is None:
            return
        cur_row = max(0, self.list_ops.currentRow())
        self.list_ops.blockSignals(True)
        self.list_ops.clear()
        for op in self._setup.operations:
            mark = "✓" if op.enabled else "○"
            st_tag = "NEEDS RECALC" if op.status == "needs_recalc" else op.status.upper()
            t_str = f"{op.est_time_min:.1f}m" if op.est_time_min > 0 else "—"
            d_str = (
                f"Prism {op.prism_depth_mm:.1f}"
                if op.op_kind == "prism_carving"
                else (f"Z{op.target_depth_mm:.1f}" if op.target_depth_mm > 0 else "AutoZ")
            )
            item = QListWidgetItem(
                f"[{mark}] [{op.face.upper()}] {op.name} · {op.tool_id} · {op.spindle_rpm} RPM · {d_str} · {t_str} · [{st_tag}]"
            )
            item.setData(Qt.ItemDataRole.UserRole, op.op_id)
            self.list_ops.addItem(item)
        self.list_ops.blockSignals(False)
        if self.list_ops.count() > 0:
            self.list_ops.setCurrentRow(min(cur_row, self.list_ops.count() - 1))

    def _on_apply_setup(self, *, confirm_rescale: bool = True) -> dict[str, Any]:
        from PySide6.QtWidgets import QMessageBox

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return {"applied": False}
        doc = sess.doc
        # Always pull the fresh authoritative setup from session so Toolpaths/Levels changes are never overwritten!
        setup = sess.get_two_sided_setup()
        rel_spec = sess._ensure_relief_spec()

        old_cw = float(doc.physical_width_mm)
        old_ch = float(doc.physical_height_mm)
        old_sw = float(doc.stock_width_mm or old_cw)
        old_sh = float(doc.stock_height_mm or old_ch)
        old_th = float(getattr(doc, "stock_thickness_mm", 0.0) or rel_spec.stock_thickness_mm)

        new_cw = round(float(self.spin_canvas_w.value()), 2)
        new_ch = round(float(self.spin_canvas_h.value()), 2)
        new_sw = round(float(self.spin_stock_w.value()), 2)
        new_sh = round(float(self.spin_stock_h.value()), 2)
        new_th = round(float(self.spin_stock_th.value()), 2)
        new_tw = round(float(self.spin_target_w.value()), 2)
        new_th_part = round(float(self.spin_target_h.value()), 2)

        canvas_changed = abs(new_cw - old_cw) > 0.01 or abs(new_ch - old_ch) > 0.01
        if canvas_changed and doc.paths and confirm_rescale:
            reply = QMessageBox.question(
                self,
                "Confirm Canvas Size Change",
                f"Change Canvas dimensions?\n\n"
                f"Before: {old_cw:.2f} × {old_ch:.2f} mm\n"
                f"After:  {new_cw:.2f} × {new_ch:.2f} mm\n\n"
                f"Existing vectors and relief components will NOT be silently stretched or moved. "
                f"Affected toolpaths will be marked NEEDS RECALC.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.refresh_from_session()
                return {"applied": False, "cancelled": True}

        changed_fields: list[str] = []
        if canvas_changed:
            changed_fields.append(f"Canvas {old_cw:.1f}×{old_ch:.1f}→{new_cw:.1f}×{new_ch:.1f} mm")
            if not doc.paths:
                doc.canvas_width_px = max(50, int(round(new_cw / 0.5)))
                doc.canvas_height_px = max(50, int(round(new_ch / 0.5)))
                doc.physical_width_mm = new_cw
            else:
                # Preserve existing vector physical mm scale without silently stretching artwork!
                mm_per_px = max(1e-6, float(doc.mm_per_px))
                doc.canvas_width_px = max(50, int(round(new_cw / mm_per_px)))
                doc.canvas_height_px = max(50, int(round(new_ch / mm_per_px)))
                doc.physical_width_mm = new_cw

        if abs(new_sw - old_sw) > 0.01 or abs(new_sh - old_sh) > 0.01:
            changed_fields.append(f"Wood blank {old_sw:.1f}×{old_sh:.1f}→{new_sw:.1f}×{new_sh:.1f} mm")
            doc.stock_width_mm = new_sw
            doc.stock_height_mm = new_sh
        if abs(new_th - old_th) > 0.01:
            changed_fields.append(f"Thickness {old_th:.1f}→{new_th:.1f} mm")
            doc.stock_thickness_mm = new_th
            rel_spec.stock_thickness_mm = new_th
        if abs(new_tw - float(setup.planned_target_width_mm)) > 0.01 or abs(new_th_part - float(setup.planned_target_height_mm)) > 0.01:
            changed_fields.append(f"Target {setup.planned_target_width_mm:.2f}×{setup.planned_target_height_mm:.1f}→{new_tw:.2f}×{new_th_part:.1f} mm")
            setup.planned_target_width_mm = new_tw
            setup.planned_target_height_mm = new_th_part

        new_job = str(self.combo_job_type.currentData() or "two_sided")
        new_flip = str(self.combo_flip_axis.currentData() or "x_center")
        new_datum = str(self.combo_xy_datum.currentData() or "lower_left")
        new_fz = str(self.combo_front_z.currentData() or "stock_top")
        new_bz = str(self.combo_back_z.currentData() or "spoilboard")
        if new_job != setup.job_type:
            changed_fields.append(f"Job {setup.job_type}→{new_job}")
        if new_flip != setup.flip_axis:
            changed_fields.append(f"Flip {setup.flip_axis}→{new_flip}")
        if new_datum != setup.xy_datum:
            changed_fields.append(f"XY datum {setup.xy_datum}→{new_datum}")
        if new_fz != setup.front_z_zero or new_bz != setup.back_z_zero:
            changed_fields.append(f"Z zero {setup.front_z_zero}/{setup.back_z_zero}→{new_fz}/{new_bz}")

        setup.job_type = new_job  # type: ignore[assignment]
        setup.display_units = "inch" if self.combo_units.currentData() == "inch" else "mm"
        setup.flip_axis = new_flip  # type: ignore[assignment]
        setup.xy_datum = new_datum  # type: ignore[assignment]
        setup.use_xy_offset = self.chk_xy_offset.isChecked()
        setup.xy_offset_x_mm = float(self.spin_xy_off_x.value())
        setup.xy_offset_y_mm = float(self.spin_xy_off_y.value())
        setup.front_z_zero = new_fz  # type: ignore[assignment]
        setup.back_z_zero = new_bz  # type: ignore[assignment]
        setup.modeling_resolution_mm = float(self.combo_mod_res.currentData() or 0.50)
        setup.material_appearance = str(self.combo_mat_appear.currentData() or "matte_clay")  # type: ignore[assignment]
        setup.front_wcs = self.txt_front_wcs.text().strip() or "G54"
        setup.back_wcs = self.txt_back_wcs.text().strip() or "G55"
        setup.machine.post_dialect = str(self.combo_post.currentData() or "mach3")  # type: ignore[assignment]
        setup.machine.spindle_control = str(self.combo_spindle_ctrl.currentData() or "gcode_rpm")  # type: ignore[assignment]
        setup.machine.travel_x_mm = float(self.spin_mx.value())
        setup.machine.travel_y_mm = float(self.spin_my.value())
        setup.machine.travel_z_mm = float(self.spin_mz.value())
        setup.machine.min_spindle_rpm = int(self.spin_min_rpm.value())
        setup.machine.max_spindle_rpm = int(self.spin_max_rpm.value())
        setup.measured_dx_mm = float(self.spin_meas_dx.value())
        setup.measured_dy_mm = float(self.spin_meas_dy.value())

        affected_ops: list[str] = []
        if changed_fields and setup.operations:
            affected_ops = mark_all_ops_needs_recalc(setup, "; ".join(changed_fields))

        sess.save_two_sided_setup(setup)
        self._setup = setup
        self._refresh_dim_summary()
        self._refresh_ops_list()
        stock_w = float(sess.doc.stock_width_mm or sess.doc.physical_width_mm)
        stock_h = float(sess.doc.stock_height_mm or sess.doc.physical_height_mm)
        stock_th = float(sess._ensure_relief_spec().stock_thickness_mm)
        v = validate_tool_and_operations_against_machine(setup, stock_w, stock_h, stock_th)
        if affected_ops:
            self.lbl_pin_status.setText(
                f"Setup updated ({'; '.join(changed_fields)}). {len(affected_ops)} toolpath(s) marked NEEDS RECALC."
            )
        self.lbl_cam_val_status.setText(v["summary"])
        self._on_flip_slider_changed(self.slider_flip.value())
        self.setup_changed.emit()
        return {"applied": True, "changed_fields": changed_fields, "affected_ops": affected_ops}

    def _on_auto_pins(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        setup = self._setup or sess.get_two_sided_setup()
        stock_w = float(sess.doc.stock_width_mm or sess.doc.physical_width_mm)
        stock_h = float(sess.doc.stock_height_mm or sess.doc.physical_height_mm)
        info = sess.list_model_contours_and_holes() if sess.doc.paths else {}
        outer = info.get("outer") or {}
        pw = float(outer.get("width_mm", stock_w * 0.85))
        ph = float(outer.get("height_mm", stock_h * 0.85))
        ox = max(0.0, (stock_w - pw) * 0.5)
        oy = max(0.0, (stock_h - ph) * 0.5)
        setup.pins = generate_asymmetric_pins(stock_w, stock_h, (ox, oy, ox + pw, oy + ph), flip_axis=setup.flip_axis)
        sess.save_two_sided_setup(setup)
        self._on_verify_pins()

    def _on_verify_pins(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        res = sess.verify_two_sided_pin_invariance()
        self.lbl_pin_status.setText(res["summary"])
        self.lbl_pin_status.setStyleSheet(
            "font-size: 10px; font-weight: bold; color: #059669;" if res["passed"] else "font-size: 10px; font-weight: bold; color: #dc2626;"
        )
        self._on_flip_slider_changed(self.slider_flip.value())

    def open_fixtures_dialog(self) -> None:
        """Interactive dialog to add, edit, and remove clamps, screws, pins, and keep-out zones."""
        import uuid
        from PySide6.QtWidgets import (
            QComboBox,
            QDialog,
            QDialogButtonBox,
            QDoubleSpinBox,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QPushButton,
            QVBoxLayout,
        )

        sess = self._get_session()
        if sess is None:
            return
        if self._setup is None:
            self._setup = sess.get_two_sided_setup()
        setup = self._setup

        dlg = QDialog(self)
        dlg.setWindowTitle("Fixtures & Keep-Out Zones (Clamps · Screws · Pins)")
        dlg.resize(620, 480)
        vl = QVBoxLayout(dlg)

        note = QLabel(
            "<b>Modeled vs. Unmodeled Obstacles:</b> Software collision checks (cutter, shank, collet, and G0 rapids) "
            "ONLY check fixtures explicitly listed below. Physical clamps, screws, dust boots, or board warp not modeled "
            "here are NOT checked by software."
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "font-size: 11px; color: #9a3412; background: #fff7ed; "
            "border: 1px solid #fdba74; border-radius: 5px; padding: 6px 8px;"
        )
        vl.addWidget(note)

        lw = QListWidget()
        vl.addWidget(lw, 1)

        def _refresh() -> None:
            lw.clear()
            for c in setup.clamps:
                it = QListWidgetItem(
                    f"[{c.fixture_kind.upper()} · {c.shape}] {c.name} — "
                    f"({c.x_mm:.1f}, {c.y_mm:.1f}) mm · {c.width_mm:.1f}×{c.height_mm:.1f} mm · "
                    f"Z={c.z_height_mm:.1f} mm · Face: {c.setup}"
                )
                it.setData(Qt.ItemDataRole.UserRole, c.clamp_id)
                lw.addItem(it)

        def _edit_fixture(existing: ClampZone | None = None) -> None:
            ed = QDialog(dlg)
            ed.setWindowTitle("Edit Fixture" if existing else "Add Fixture / Keep-Out")
            f = QFormLayout(ed)
            e_name = QLineEdit(existing.name if existing else f"Clamp {len(setup.clamps) + 1}")
            c_kind = QComboBox()
            c_kind.addItems(["clamp", "screw", "pin", "keepout"])
            if existing:
                c_kind.setCurrentText(existing.fixture_kind)
            c_shape = QComboBox()
            c_shape.addItems(["rect", "circle"])
            if existing:
                c_shape.setCurrentText(existing.shape)
            c_face = QComboBox()
            c_face.addItems(["both", "front", "back"])
            if existing:
                c_face.setCurrentText(existing.setup)
            sp_x = QDoubleSpinBox(); sp_x.setRange(-200, 3000); sp_x.setSuffix(" mm"); sp_x.setValue(existing.x_mm if existing else 20.0)
            sp_y = QDoubleSpinBox(); sp_y.setRange(-200, 3000); sp_y.setSuffix(" mm"); sp_y.setValue(existing.y_mm if existing else 20.0)
            sp_w = QDoubleSpinBox(); sp_w.setRange(2, 1000); sp_w.setSuffix(" mm"); sp_w.setValue(existing.width_mm if existing else 30.0)
            sp_h = QDoubleSpinBox(); sp_h.setRange(2, 1000); sp_h.setSuffix(" mm"); sp_h.setValue(existing.height_mm if existing else 30.0)
            sp_z = QDoubleSpinBox(); sp_z.setRange(0.5, 150); sp_z.setSuffix(" mm"); sp_z.setValue(existing.z_height_mm if existing else 14.0)
            f.addRow("Name:", e_name)
            f.addRow("Kind:", c_kind)
            f.addRow("Shape:", c_shape)
            f.addRow("Active Face:", c_face)
            f.addRow("Origin X (min):", sp_x)
            f.addRow("Origin Y (min):", sp_y)
            f.addRow("Width (or Ø):", sp_w)
            f.addRow("Height (or Ø):", sp_h)
            f.addRow("Height Above Stock (Z):", sp_z)
            bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            bb.accepted.connect(ed.accept); bb.rejected.connect(ed.reject)
            f.addRow(bb)
            if ed.exec() == QDialog.DialogCode.Accepted:
                item = ClampZone(
                    clamp_id=existing.clamp_id if existing else f"FX_{uuid.uuid4().hex[:6]}",
                    name=e_name.text().strip() or "Fixture",
                    x_mm=round(float(sp_x.value()), 2),
                    y_mm=round(float(sp_y.value()), 2),
                    width_mm=round(float(sp_w.value()), 2),
                    height_mm=round(float(sp_h.value()), 2),
                    z_height_mm=round(float(sp_z.value()), 2),
                    setup=c_face.currentText(),  # type: ignore[arg-type]
                    fixture_kind=c_kind.currentText(),  # type: ignore[arg-type]
                    shape=c_shape.currentText(),  # type: ignore[arg-type]
                )
                if existing:
                    idx = setup.clamps.index(existing)
                    setup.clamps[idx] = item
                else:
                    setup.clamps.append(item)
                _refresh()

        row = QHBoxLayout()
        b_add = QPushButton("Add Fixture…"); b_add.clicked.connect(lambda: _edit_fixture(None))
        b_ed = QPushButton("Edit…"); b_ed.clicked.connect(lambda: _edit_fixture(next((c for c in setup.clamps if lw.currentItem() and c.clamp_id == lw.currentItem().data(Qt.ItemDataRole.UserRole)), None)) if lw.currentItem() else None)
        b_del = QPushButton("Remove"); b_del.clicked.connect(lambda: (setup.clamps.__setitem__(slice(None), [c for c in setup.clamps if not (lw.currentItem() and c.clamp_id == lw.currentItem().data(Qt.ItemDataRole.UserRole))]), _refresh()))
        b_cls = QPushButton("Done"); b_cls.clicked.connect(dlg.accept)
        row.addWidget(b_add); row.addWidget(b_ed); row.addWidget(b_del); row.addStretch(1); row.addWidget(b_cls)
        vl.addLayout(row)

        _refresh()
        dlg.exec()
        sess.save_two_sided_setup(setup)
        self._refresh_dim_summary()

    def _on_add_corner_clamps(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        setup = self._setup or sess.get_two_sided_setup()
        sw = float(sess.doc.stock_width_mm or sess.doc.physical_width_mm)
        sh = float(sess.doc.stock_height_mm or sess.doc.physical_height_mm)
        setup.clamps = [
            ClampZone("CL_BL", "Bottom-Left Clamp", 0.0, 0.0, 28.0, 28.0, 12.0, "both"),
            ClampZone("CL_BR", "Bottom-Right Clamp", max(0.0, sw - 28.0), 0.0, 28.0, 28.0, 12.0, "both"),
            ClampZone("CL_TL", "Top-Left Clamp", 0.0, max(0.0, sh - 28.0), 28.0, 28.0, 12.0, "both"),
            ClampZone("CL_TR", "Top-Right Clamp", max(0.0, sw - 28.0), max(0.0, sh - 28.0), 28.0, 28.0, 12.0, "both"),
        ]
        sess.save_two_sided_setup(setup)
        self._on_verify_pins()

    def _on_flip_slider_changed(self, deg: int) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        try:
            png_b = sess.render_two_sided_flip_preview_bytes(flip_angle_deg=float(deg))
            self.preview_image_ready.emit(png_b, f"Two-Sided Flip Preview ({deg}°)")
        except Exception:
            pass

    def _on_toggle_flip_anim(self, checked: bool) -> None:
        if checked:
            self.btn_play_flip.setText("⏸ Pause")
            self._flip_timer.start()
        else:
            self.btn_play_flip.setText("▶ Animate Flip")
            self._flip_timer.stop()

    def _on_flip_anim_tick(self) -> None:
        v = self.slider_flip.value() + self._flip_dir * 15
        if v >= 180:
            v = 180
            self._flip_dir = -1
        elif v <= 0:
            v = 0
            self._flip_dir = 1
        self.slider_flip.setValue(v)

    def _on_tool_selected(self, _idx: int) -> None:
        if self._setup is None:
            return
        tid = str(self.combo_tool_db.currentData() or "")
        t = self._setup.get_tool(tid)
        self.txt_tool_name.setText(t.name)
        idx_t = self.combo_tool_type.findData(t.tool_type)
        if idx_t >= 0:
            self.combo_tool_type.setCurrentIndex(idx_t)
        self.spin_t_dia.setValue(t.diameter_mm)
        self.spin_t_flute.setValue(t.flute_length_mm)
        self.spin_t_rpm.setValue(t.spindle_rpm)
        self.spin_t_feed.setValue(t.feed_rate_mm_min)
        self.spin_t_plunge.setValue(t.plunge_rate_mm_min)
        self.spin_t_pass.setValue(t.pass_depth_mm)
        self.spin_t_step.setValue(t.stepover_pct)
        self.spin_t_safez.setValue(t.safe_z_mm)

    def _on_save_tool(self) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        tid = str(self.combo_tool_db.currentData() or "")
        t = self._setup.get_tool(tid)
        t.name = self.txt_tool_name.text().strip() or t.name
        t.tool_type = str(self.combo_tool_type.currentData() or "flat_endmill")  # type: ignore[assignment]
        t.diameter_mm = float(self.spin_t_dia.value())
        t.tip_radius_mm = t.diameter_mm * 0.5 if t.tool_type in ("ball_nose", "tapered_ball_nose") else 0.0
        t.flute_length_mm = float(self.spin_t_flute.value())
        t.spindle_rpm = int(self.spin_t_rpm.value())
        t.feed_rate_mm_min = float(self.spin_t_feed.value())
        t.plunge_rate_mm_min = float(self.spin_t_plunge.value())
        t.pass_depth_mm = float(self.spin_t_pass.value())
        t.stepover_pct = float(self.spin_t_step.value())
        t.safe_z_mm = float(self.spin_t_safez.value())
        from cnc_vector_studio.cam.two_sided_setup import mark_dependent_ops_needs_recalc
        mark_dependent_ops_needs_recalc(self._setup, t.tool_id)
        sess.save_two_sided_setup(self._setup)
        self._refresh_tool_combos()
        self._refresh_ops_list()

    def _on_open_tool_database(self) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        from cnc_vector_studio.ui.tool_database_dialog import ToolDatabaseDialog
        dlg = ToolDatabaseDialog(self._setup, parent=self)
        if dlg.exec():
            sess.save_two_sided_setup(self._setup)
            self._refresh_tool_combos()
            self._refresh_ops_list()
            if dlg.affected_op_ids:
                self.lbl_cam_val_status.setText(
                    f"Tool Database updated: {len(dlg.affected_op_ids)} dependent op(s) marked NEEDS RECALC."
                )

    def _on_open_round_shape_dialog(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None or self._setup is None:
            return
        import numpy as np
        from cnc_vector_studio.relief.engine import _extract_cut_polygons_canvas_mm, evaluate_relief_model
        from cnc_vector_studio.ui.round_shape_dialog import CreateRoundShapeDialog

        eval_res = evaluate_relief_model(sess.doc, resolution_override_mm=max(0.5, self._setup.modeling_resolution_mm))
        # Use a clean closed medallion polygon centered on the solid part (or selected closed vector)
        cx = eval_res.origin_offset_xy_mm[0] + eval_res.part_width_mm * 0.5
        cy = eval_res.origin_offset_xy_mm[1] + eval_res.part_height_mm * 0.5
        r_med = max(8.0, min(eval_res.part_width_mm, eval_res.part_height_mm) * 0.12)
        ang = np.linspace(0.0, 2.0 * np.pi, 48, endpoint=False)
        poly_cad = np.column_stack([cx + r_med * np.cos(ang), cy + r_med * np.sin(ang)]).astype(np.float32)

        def _after_commit() -> None:
            self.levels_changed.emit()

        dlg = CreateRoundShapeDialog(
            sess.doc, eval_res, self._setup, poly_cad, on_commit_callback=_after_commit, parent=self
        )
        dlg.exec()

    def _on_set_full_prism_depth(self) -> None:
        if self._setup is None:
            return
        from cnc_vector_studio.cam.production_cam import compute_prism_cross_section
        tid = str(self.combo_op_tool.currentData() or "T5")
        t = self._setup.get_tool(tid)
        info = compute_prism_cross_section(
            self.spin_prism_vec_w.value(), t.v_angle_deg or 90.0, self.spin_prism_start.value(), 99.0
        )
        self.spin_prism_depth.setValue(float(info["full_prism_depth_mm"]))
        self._on_preview_prism_section()

    def _on_preview_prism_section(self) -> None:
        if self._setup is None:
            return
        import cv2
        from cnc_vector_studio.cam.production_cam import compute_prism_cross_section, render_prism_cross_section_png
        tid = str(self.combo_op_tool.currentData() or "T5")
        t = self._setup.get_tool(tid)
        sess = self._get_session()
        stock_th = float(getattr(sess.doc, "stock_thickness_mm", 25.0) or 25.0) if (sess and sess.doc) else 25.0
        info = compute_prism_cross_section(
            self.spin_prism_vec_w.value(),
            t.v_angle_deg or 90.0,
            self.spin_prism_start.value(),
            self.spin_prism_depth.value(),
            stock_thickness_mm=stock_th,
        )
        self.lbl_prism_info.setText(
            f"V-Bit {info['v_angle_deg']:.0f}° | Eff Depth: {info['effective_prism_depth_mm']:.2f} mm | "
            f"Bevel/side: {info['bevel_width_per_side_mm']:.2f} mm | Top Flat: {info['top_flat_width_mm']:.2f} mm | "
            f"Full Prism: {info['full_prism_depth_mm']:.2f} mm"
        )
        img_bgr = render_prism_cross_section_png(info)
        ok, buf = cv2.imencode(".png", img_bgr)
        if ok:
            self.preview_image_ready.emit(buf.tobytes(), "Prism Carving V-Bit Cross-Section")

    def _on_add_tool(self) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        nxt = f"T{len(self._setup.tool_library) + 1}"
        self._setup.tool_library.append(ToolEntry(tool_id=nxt, name=f"Custom Tool {nxt}"))
        sess.save_two_sided_setup(self._setup)
        self._refresh_tool_combos()
        self.combo_tool_db.setCurrentIndex(self.combo_tool_db.count() - 1)

    def _on_add_palette_op(self, op_kind: OpKind, def_tool_id: str, label: str) -> None:
        sess = self._get_session()
        if sess is None or self._setup is None:
            return
        t = self._setup.get_tool(def_tool_id)
        n = len(self._setup.operations) + 1
        self._setup.operations.append(CAMOperationSpec(
            op_id=f"op_{int(time.time() * 1000)}_{n}",
            name=f"{n}. {label}",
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
        ))
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.list_ops.setCurrentRow(self.list_ops.count() - 1)

    def _on_op_selected(self, row: int) -> None:
        if self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        self.chk_op_enabled.setChecked(op.enabled)
        self.txt_op_name.setText(op.name)
        idx_f = self.combo_op_face.findData(op.face)
        if idx_f >= 0:
            self.combo_op_face.setCurrentIndex(idx_f)
        idx = self.combo_op_tool.findData(op.tool_id)
        if idx >= 0:
            self.combo_op_tool.setCurrentIndex(idx)
        self.spin_op_rpm.setValue(op.spindle_rpm)
        self.spin_prism_start.setValue(float(getattr(op, "start_depth_mm", 0.0)))
        self.spin_prism_depth.setValue(float(getattr(op, "prism_depth_mm", 4.0)))
        idx_cd = self.combo_prism_dir.findData(getattr(op, "cut_direction", "conventional"))
        if idx_cd >= 0:
            self.combo_prism_dir.setCurrentIndex(idx_cd)
        self.chk_prism_order.setChecked(bool(getattr(op, "use_vector_order", False)))

    def _on_update_op(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        op.enabled = self.chk_op_enabled.isChecked()
        op.name = self.txt_op_name.text().strip() or op.name
        op.face = "back" if self.combo_op_face.currentData() == "back" else "front"
        op.tool_id = str(self.combo_op_tool.currentData() or op.tool_id)
        t = self._setup.get_tool(op.tool_id)
        op.spindle_rpm = int(self.spin_op_rpm.value())
        op.feed_rate_mm_min = t.feed_rate_mm_min
        op.plunge_rate_mm_min = t.plunge_rate_mm_min
        op.pass_depth_mm = t.pass_depth_mm
        op.stepover_pct = t.stepover_pct
        op.safe_z_mm = t.safe_z_mm
        op.start_depth_mm = float(self.spin_prism_start.value())
        op.prism_depth_mm = float(self.spin_prism_depth.value())
        op.cut_direction = "climb" if self.combo_prism_dir.currentData() == "climb" else "conventional"
        op.use_vector_order = bool(self.chk_prism_order.isChecked())
        op.status = "pending"
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()

    def _on_reorder_op(self, delta: int) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None:
            return
        nxt = row + delta
        if not (0 <= row < len(self._setup.operations) and 0 <= nxt < len(self._setup.operations)):
            return
        self._setup.operations[row], self._setup.operations[nxt] = self._setup.operations[nxt], self._setup.operations[row]
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.list_ops.setCurrentRow(nxt)

    def _on_delete_op(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        self._setup.operations.pop(row)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()

    def _on_rebuild_ops(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None or self._setup is None:
            return
        spec = sess._ensure_relief_spec()
        has_back = any(c.visible and c.face == "back" and c.role != "reference" for c in spec.components)
        has_holes = int(sess.list_model_contours_and_holes().get("hole_count", 0)) > 0
        self._setup.operations = build_default_operations(self._setup, has_back=has_back, has_holes=has_holes)
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()

    def _on_preview_single_op(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or sess.doc is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        eval_res = sess.get_cached_relief_eval(resolution_mm=0.5)
        stock_w = float(sess.doc.stock_width_mm or sess.doc.physical_width_mm)
        stock_h = float(sess.doc.stock_height_mm or sess.doc.physical_height_mm)
        stock_th = float(eval_res.spec.stock_thickness_mm)
        tool = self._setup.get_tool(op.tool_id)
        tmp_tap = Path(tempfile.gettempdir()) / f"preview_{op.op_id}.tap"
        lines = _generate_op_gcode_lines(op, tool, self._setup, sess.doc, eval_res, stock_w, stock_h, stock_th, "Preview")
        tmp_tap.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sim = simulate_posted_gcode_volumetric(
            [{"gcode_path": str(tmp_tap), "face": op.face, "tool_id": op.tool_id}],
            eval_res, self._setup,
            stock_w_mm=stock_w, stock_h_mm=stock_h, stock_th_mm=stock_th, sim_step_mm=0.75,
        )
        cut_d = float(sim.parsed_files[0]["cut_distance_mm"]) if sim.parsed_files else 0.0
        op.est_time_min = round(cut_d / max(100.0, op.feed_rate_mm_min), 1)
        op.status = "sim_pass" if sim.passed else "sim_issues"
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.lbl_cam_val_status.setText(f"[1-Op Preview: {op.name}] {sim.summary_text} (Physical dry-run PENDING)")
        self.preview_image_ready.emit(render_volumetric_sim_png(sim), f"Single-Op Volumetric Preview: {op.name}")

    def _on_export_single_op(self) -> None:
        sess = self._get_session()
        row = self.list_ops.currentRow()
        if sess is None or sess.doc is None or self._setup is None or not (0 <= row < len(self._setup.operations)):
            return
        op = self._setup.operations[row]
        fp, _ = QFileDialog.getSaveFileName(self, f"Export {op.name} (.tap)", f"{op.op_id}_{self._setup.machine.post_dialect}.tap", "G-Code (*.tap *.nc)")
        if not fp:
            return
        eval_res = sess.get_cached_relief_eval(resolution_mm=0.5)
        stock_w = float(sess.doc.stock_width_mm or sess.doc.physical_width_mm)
        stock_h = float(sess.doc.stock_height_mm or sess.doc.physical_height_mm)
        stock_th = float(eval_res.spec.stock_thickness_mm)
        tool = self._setup.get_tool(op.tool_id)
        lines = _generate_op_gcode_lines(op, tool, self._setup, sess.doc, eval_res, stock_w, stock_h, stock_th, Path(fp).stem)
        Path(fp).write_text("\n".join(lines) + "\n", encoding="utf-8")
        op.last_gcode_path = fp
        op.status = "calculated"
        sess.save_two_sided_setup(self._setup)
        self._refresh_ops_list()
        self.lbl_cam_val_status.setText(f"Exported single op '{op.name}' ({op.spindle_rpm} RPM) -> {Path(fp).name} [TEST ONLY — Physical dry-run PENDING]")

    def _on_export_and_simulate(self) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None or not sess.doc.paths:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose Folder for Mach3/Mach4 G-Code & Volumetric Simulation")
        if not out_dir:
            return
        self.run_export_and_sim_to_dir(Path(out_dir))

    def run_export_and_sim_to_dir(self, out_dir: Path, sim_step_mm: float = 0.75) -> dict[str, Any]:
        sess = self._get_session()
        res = sess.export_production_cam_and_simulate(out_dir, sim_step_mm=sim_step_mm)
        sim = res.get("volumetric_sim")
        if self._setup is not None and sim is not None:
            for ef in res.get("exported_files", []):
                op_m = next((o for o in self._setup.operations if o.op_id == ef["op_id"]), None)
                if op_m is not None:
                    op_m.last_gcode_path = ef["gcode_path"]
                    pf = next((p for p in sim.parsed_files if p["file"] == Path(ef["gcode_path"]).name), None)
                    if pf:
                        op_m.est_time_min = round(float(pf["cut_distance_mm"]) / max(100.0, op_m.feed_rate_mm_min), 1)
                    op_m.status = "sim_pass" if sim.passed else "sim_issues"
            sess.save_two_sided_setup(self._setup)
            self._refresh_ops_list()
        if sim is not None:
            self.lbl_cam_val_status.setText(
                f"{sim.summary_text} | Setup Sheet: {Path(res['setup_sheet_path']).name} [TEST ONLY — Physical dry-run PENDING]"
            )
        if res.get("sim_png_path") and Path(res["sim_png_path"]).exists():
            self.preview_image_ready.emit(Path(res["sim_png_path"]).read_bytes(), "Volumetric Posted G-Code Simulation")
        return res
