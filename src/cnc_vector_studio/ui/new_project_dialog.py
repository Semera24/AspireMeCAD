"""Unified New Project setup dialog with reusable user-editable setup presets."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.two_sided_setup import validate_part_stock_fixture_clearance
from cnc_vector_studio.domain.presets import (
    DEFAULT_PRESET_NAME,
    PROJECT_PRESETS,
    UserProjectPreset,
    load_user_project_presets,
    save_user_project_presets,
)


@dataclass(frozen=True)
class NewProjectConfig:
    project_name: str
    canvas_width_mm: float
    canvas_height_mm: float
    stock_width_mm: float
    stock_height_mm: float
    stock_thickness_mm: float
    use_target_part: bool = True
    target_part_width_mm: float | None = 532.31
    target_part_height_mm: float | None = 900.0
    keep_proportions: bool = True
    job_type: str = "two_sided"
    display_units: str = "mm"
    flip_axis: str = "x_center"
    stock_is_provisional: bool = True


_CUSTOM_EDITABLE_LABEL = "Custom Size (Editable)"


class NewProjectDialog(QDialog):
    """Project setup dialog with reusable presets, Canvas, Wood Blank, and Planned Finished Size."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New Project Setup")
        self.setMinimumSize(720, 720)
        self.resize(760, 880)
        self.setStyleSheet(
            "QGroupBox { font-weight: bold; font-size: 12px; border: 1px solid #cbd5e1; "
            "border-radius: 8px; margin-top: 10px; padding-top: 10px; background: #ffffff; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; color: #0f172a; }"
            "QDoubleSpinBox { min-height: 28px; padding: 2px 6px; }"
            "QLineEdit, QComboBox { min-height: 28px; }"
            "QCheckBox { spacing: 8px; padding: 2px 0; }"
            "QPushButton { min-height: 26px; padding: 3px 10px; }"
        )

        self._user_presets: dict[str, UserProjectPreset] = load_user_project_presets()
        self._applying_preset = False
        self._name_manually_edited = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(4, 2, 4, 4)
        root.setSpacing(10)

        intro = QLabel(
            "Set up your job dimensions here (setup only — creates an empty project with no vectors, photo, "
            "holes, relief, or toolpaths). Save reusable presets for your boards or restore the Ethiopian Cross default anytime."
        )
        intro.setWordWrap(True)
        intro.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        intro.setStyleSheet("font-size: 12px; color: #334155;")
        root.addWidget(intro)

        # Top form: Name, Preset + Management, Job, Flip Axis
        top_form = QFormLayout()
        top_form.setVerticalSpacing(7)
        top_form.setHorizontalSpacing(12)
        top_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.edit_name = QLineEdit("New CNC Project")
        self.edit_name.textEdited.connect(self._on_name_edited)
        top_form.addRow("Project name:", self.edit_name)

        preset_col = QVBoxLayout()
        preset_col.setSpacing(6)

        self.combo_preset = QComboBox()
        self.combo_preset.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_preset.currentTextChanged.connect(self._on_preset_changed)
        preset_col.addWidget(self.combo_preset)

        preset_btns_row = QHBoxLayout()
        preset_btns_row.setSpacing(6)
        self.btn_save_preset = QPushButton("Save Current Setup as Preset…")
        self.btn_save_preset.setToolTip(
            "Save the current canvas, stock, and job dimensions as a reusable preset (no photo, vectors, or toolpaths)."
        )
        self.btn_save_preset.clicked.connect(self._on_save_preset_clicked)
        preset_btns_row.addWidget(self.btn_save_preset)

        self.btn_rename_preset = QPushButton("Rename…")
        self.btn_rename_preset.clicked.connect(self._on_rename_preset_clicked)
        preset_btns_row.addWidget(self.btn_rename_preset)

        self.btn_delete_preset = QPushButton("Delete")
        self.btn_delete_preset.clicked.connect(self._on_delete_preset_clicked)
        preset_btns_row.addWidget(self.btn_delete_preset)
        preset_btns_row.addStretch(1)
        preset_col.addLayout(preset_btns_row)

        preset_opts_row = QHBoxLayout()
        preset_opts_row.setSpacing(12)
        self.chk_keep_preset = QCheckBox("Keep in preset list")
        self.chk_keep_preset.setChecked(True)
        self.chk_keep_preset.setToolTip(
            "Checked: keep this custom preset after restarting the app. "
            "Unchecked: treat as a temporary setup for this session/project only."
        )
        self.chk_keep_preset.toggled.connect(self._on_keep_preset_toggled)
        preset_opts_row.addWidget(self.chk_keep_preset)

        self.btn_restore_default = QPushButton("Restore Default Setup")
        self.btn_restore_default.setToolTip(
            f"Reset New Project fields to '{DEFAULT_PRESET_NAME}' (600 × 950 mm) without deleting custom presets or changing any open project."
        )
        self.btn_restore_default.clicked.connect(self._on_restore_default_clicked)
        preset_opts_row.addWidget(self.btn_restore_default)
        preset_opts_row.addStretch(1)
        preset_col.addLayout(preset_opts_row)

        self.lbl_preset_status = QLabel("")
        self.lbl_preset_status.setWordWrap(True)
        self.lbl_preset_status.setStyleSheet(
            "font-size: 11px; color: #0f172a; background: #f8fafc; "
            "border: 1px solid #cbd5e1; border-radius: 5px; padding: 5px 8px;"
        )
        preset_col.addWidget(self.lbl_preset_status)

        top_form.addRow("Starting preset:", preset_col)

        job_row = QHBoxLayout()
        job_row.setSpacing(8)
        self.combo_job_type = QComboBox()
        self.combo_job_type.addItem("Double-sided (Front and Back)", "two_sided")
        self.combo_job_type.addItem("Single-sided (Front only)", "single_sided")
        self.combo_units = QComboBox()
        self.combo_units.addItem("Millimeters (mm)", "mm")
        self.combo_units.addItem("Inches (in)", "inch")
        job_row.addWidget(self.combo_job_type, 2)
        job_row.addWidget(self.combo_units, 1)
        top_form.addRow("Job:", job_row)

        flip_row = QHBoxLayout()
        flip_row.setSpacing(8)
        self.combo_flip_axis = QComboBox()
        self.combo_flip_axis.addItem("X-centerline (Left to Right)", "x_center")
        self.combo_flip_axis.addItem("Y-centerline (Top to Bottom)", "y_center")
        lbl_flip_note = QLabel("Subject to physical fixture check")
        lbl_flip_note.setStyleSheet("font-size: 11px; color: #64748b;")
        flip_row.addWidget(self.combo_flip_axis, 1)
        flip_row.addWidget(lbl_flip_note)
        top_form.addRow("Flip axis:", flip_row)
        root.addLayout(top_form)

        def _make_note(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            lbl.setStyleSheet("font-size: 11px; color: #475569; font-weight: normal;")
            return lbl

        # 1. Canvas
        grp_canvas = QGroupBox("1. Canvas (2D Workspace)")
        c_lay = QVBoxLayout(grp_canvas)
        c_lay.setContentsMargins(12, 14, 12, 10)
        c_lay.setSpacing(8)
        c_lay.addWidget(
            _make_note("The 2D drawing sheet around your part (e.g., 600 × 950 mm).")
        )
        c_grid = QGridLayout()
        c_grid.setHorizontalSpacing(10)
        c_grid.addWidget(QLabel("Width:"), 0, 0)
        self.spin_canvas_w = self._make_spin(20.0, 5000.0, 600.0, decimals=2)
        c_grid.addWidget(self.spin_canvas_w, 0, 1)
        c_grid.addWidget(QLabel("Height:"), 0, 2)
        self.spin_canvas_h = self._make_spin(20.0, 5000.0, 950.0, decimals=2)
        c_grid.addWidget(self.spin_canvas_h, 0, 3)
        c_grid.setColumnStretch(1, 1)
        c_grid.setColumnStretch(3, 1)
        c_lay.addLayout(c_grid)
        root.addWidget(grp_canvas)

        # 2. Wood Blank
        grp_stock = QGroupBox("2. Wood Blank (Planned Stock on CNC Table)")
        s_lay = QVBoxLayout(grp_stock)
        s_lay.setContentsMargins(12, 14, 12, 10)
        s_lay.setSpacing(8)
        s_lay.addWidget(
            _make_note(
                "The physical wood board clamped on your router. Planned stock stays unconfirmed until you enter the dimensions of your actual board."
            )
        )
        s_grid = QGridLayout()
        s_grid.setHorizontalSpacing(10)
        s_grid.setVerticalSpacing(8)
        s_grid.addWidget(QLabel("Width:"), 0, 0)
        self.spin_stock_w = self._make_spin(20.0, 5000.0, 600.0, decimals=2)
        s_grid.addWidget(self.spin_stock_w, 0, 1)
        s_grid.addWidget(QLabel("Height:"), 0, 2)
        self.spin_stock_h = self._make_spin(20.0, 5000.0, 950.0, decimals=2)
        s_grid.addWidget(self.spin_stock_h, 0, 3)

        s_grid.addWidget(QLabel("Thickness:"), 1, 0)
        self.spin_stock_thick = self._make_spin(2.0, 400.0, 25.0, decimals=2)
        s_grid.addWidget(self.spin_stock_thick, 1, 1)
        self.lbl_thick_cm = QLabel("= 2.50 cm")
        self.lbl_thick_cm.setStyleSheet("font-size: 12px; font-weight: bold; color: #0f766e;")
        s_grid.addWidget(self.lbl_thick_cm, 1, 2, 1, 2, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        s_grid.setColumnStretch(1, 1)
        s_grid.setColumnStretch(3, 1)
        s_lay.addLayout(s_grid)

        self.chk_provisional_stock = QCheckBox(
            "Planned stock (unconfirmed until actual measured board dimensions are entered)"
        )
        self.chk_provisional_stock.setChecked(True)
        self.chk_provisional_stock.toggled.connect(self._update_stock_status_badge)
        s_lay.addWidget(self.chk_provisional_stock)

        self.lbl_stock_status = QLabel("")
        self.lbl_stock_status.setWordWrap(True)
        s_lay.addWidget(self.lbl_stock_status)
        root.addWidget(grp_stock)

        # 3. Planned Finished Size (Target)
        grp_part = QGroupBox("3. Finished Part — Planned Target Size")
        p_lay = QVBoxLayout(grp_part)
        p_lay.setContentsMargins(12, 14, 12, 10)
        p_lay.setSpacing(8)
        p_lay.addWidget(
            _make_note(
                "Planned finished size until artwork is imported and its actual cut bounds are measured. "
                "With \"Keep proportions\" on, an imported design is never stretched to force both target dimensions; "
                "actual dimensions and any mismatch are shown for review."
            )
        )

        self.chk_use_target = QCheckBox("Set planned finished part size")
        self.chk_use_target.setChecked(True)
        self.chk_use_target.toggled.connect(self._on_target_toggled)
        p_lay.addWidget(self.chk_use_target)

        p_grid = QGridLayout()
        p_grid.setHorizontalSpacing(10)
        p_grid.addWidget(QLabel("Target Width:"), 0, 0)
        self.spin_target_w = self._make_spin(10.0, 5000.0, 532.31, decimals=2)
        p_grid.addWidget(self.spin_target_w, 0, 1)
        p_grid.addWidget(QLabel("Target Height:"), 0, 2)
        self.spin_target_h = self._make_spin(10.0, 5000.0, 900.0, decimals=2)
        p_grid.addWidget(self.spin_target_h, 0, 3)
        p_grid.setColumnStretch(1, 1)
        p_grid.setColumnStretch(3, 1)
        p_lay.addLayout(p_grid)

        self.chk_keep_prop = QCheckBox("Keep proportions (never stretch imported artwork to force both target sizes)")
        self.chk_keep_prop.setChecked(True)
        p_lay.addWidget(self.chk_keep_prop)
        root.addWidget(grp_part)

        # Live Pin & Clamp Clearance Validation Banner
        self.lbl_validation = QLabel("")
        self.lbl_validation.setWordWrap(True)
        self.lbl_validation.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.lbl_validation.setStyleSheet("font-size: 11px; padding: 8px; border-radius: 6px;")
        root.addWidget(self.lbl_validation)

        root.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # Dialog buttons
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if self.ok_btn is not None:
            self.ok_btn.setText("Create Project")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        for sp in (
            self.spin_canvas_w,
            self.spin_canvas_h,
            self.spin_stock_w,
            self.spin_stock_h,
            self.spin_stock_thick,
            self.spin_target_w,
            self.spin_target_h,
        ):
            sp.valueChanged.connect(self._on_any_field_changed)
        self.combo_job_type.currentIndexChanged.connect(self._on_any_field_changed)
        self.combo_units.currentIndexChanged.connect(self._on_any_field_changed)
        self.combo_flip_axis.currentIndexChanged.connect(self._on_any_field_changed)
        self.chk_provisional_stock.toggled.connect(self._on_any_field_changed)
        self.chk_use_target.toggled.connect(self._on_any_field_changed)
        self.chk_keep_prop.toggled.connect(self._on_any_field_changed)

        self._rebuild_preset_combo(select_name=DEFAULT_PRESET_NAME)
        self._apply_preset(DEFAULT_PRESET_NAME)
        self._on_target_toggled(self.chk_use_target.isChecked())
        self._update_stock_status_badge()
        self._update_validation()
        self._update_preset_controls_and_status()

    @staticmethod
    def _make_spin(lo: float, hi: float, val: float, decimals: int = 2) -> QDoubleSpinBox:
        sb = QDoubleSpinBox()
        sb.setRange(lo, hi)
        sb.setDecimals(decimals)
        sb.setSingleStep(10.0)
        sb.setValue(val)
        sb.setSuffix(" mm")
        sb.setMinimumHeight(26)
        return sb

    def _on_name_edited(self, _text: str) -> None:
        self._name_manually_edited = True

    def _rebuild_preset_combo(self, select_name: str | None = None) -> None:
        current = select_name or self.combo_preset.currentText()
        self.combo_preset.blockSignals(True)
        self.combo_preset.clear()
        self.combo_preset.addItem(_CUSTOM_EDITABLE_LABEL)
        for name in PROJECT_PRESETS.keys():
            self.combo_preset.addItem(name)
        for name in self._user_presets.keys():
            self.combo_preset.addItem(name)
        idx = self.combo_preset.findText(current)
        self.combo_preset.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_preset.blockSignals(False)

    def _get_preset_reference(self, name: str) -> UserProjectPreset | None:
        if name in PROJECT_PRESETS:
            p = PROJECT_PRESETS[name]
            tw, th = (532.31, 900.0) if name == DEFAULT_PRESET_NAME else (
                max(10.0, float(p.canvas_width_mm) - 60.0),
                max(10.0, float(p.canvas_height_mm) - 60.0),
            )
            return UserProjectPreset(
                name=p.name,
                canvas_width_mm=float(p.canvas_width_mm),
                canvas_height_mm=float(p.canvas_height_mm),
                stock_width_mm=float(p.stock_width_mm),
                stock_height_mm=float(p.stock_height_mm),
                stock_thickness_mm=float(p.stock_thickness_mm),
                stock_is_provisional=True,
                use_target_part=True,
                target_part_width_mm=tw,
                target_part_height_mm=th,
                keep_proportions=True,
                job_type="two_sided",
                display_units="mm",
                flip_axis="x_center",
                keep_in_list=True,
            )
        if name in self._user_presets:
            return self._user_presets[name]
        return None

    def _apply_preset(self, text: str) -> None:
        ref = self._get_preset_reference(text)
        if ref is None:
            return
        self._applying_preset = True
        try:
            if not self._name_manually_edited:
                self.edit_name.setText(f"{text} Project")
            self.spin_canvas_w.setValue(float(ref.canvas_width_mm))
            self.spin_canvas_h.setValue(float(ref.canvas_height_mm))
            self.spin_stock_w.setValue(float(ref.stock_width_mm))
            self.spin_stock_h.setValue(float(ref.stock_height_mm))
            self.spin_stock_thick.setValue(float(ref.stock_thickness_mm))
            self.chk_provisional_stock.setChecked(bool(ref.stock_is_provisional))
            self.chk_use_target.setChecked(bool(ref.use_target_part))
            if ref.target_part_width_mm is not None:
                self.spin_target_w.setValue(float(ref.target_part_width_mm))
            if ref.target_part_height_mm is not None:
                self.spin_target_h.setValue(float(ref.target_part_height_mm))
            self.chk_keep_prop.setChecked(bool(ref.keep_proportions))
            j_idx = self.combo_job_type.findData(ref.job_type)
            if j_idx >= 0:
                self.combo_job_type.setCurrentIndex(j_idx)
            u_idx = self.combo_units.findData(ref.display_units)
            if u_idx >= 0:
                self.combo_units.setCurrentIndex(u_idx)
            f_idx = self.combo_flip_axis.findData(ref.flip_axis)
            if f_idx >= 0:
                self.combo_flip_axis.setCurrentIndex(f_idx)
        finally:
            self._applying_preset = False

    def _on_preset_changed(self, text: str) -> None:
        self._apply_preset(text)
        self._update_stock_status_badge()
        self._update_validation()
        self._update_preset_controls_and_status()

    def _on_any_field_changed(self) -> None:
        if self._applying_preset:
            return
        self._update_validation()
        self._update_preset_controls_and_status()

    def _current_as_user_preset(self, name: str, keep_in_list: bool) -> UserProjectPreset:
        use_t = bool(self.chk_use_target.isChecked())
        return UserProjectPreset(
            name=name,
            canvas_width_mm=round(float(self.spin_canvas_w.value()), 2),
            canvas_height_mm=round(float(self.spin_canvas_h.value()), 2),
            stock_width_mm=round(float(self.spin_stock_w.value()), 2),
            stock_height_mm=round(float(self.spin_stock_h.value()), 2),
            stock_thickness_mm=round(float(self.spin_stock_thick.value()), 2),
            stock_is_provisional=bool(self.chk_provisional_stock.isChecked()),
            use_target_part=use_t,
            target_part_width_mm=round(float(self.spin_target_w.value()), 2) if use_t else None,
            target_part_height_mm=round(float(self.spin_target_h.value()), 2) if use_t else None,
            keep_proportions=bool(self.chk_keep_prop.isChecked()),
            job_type=str(self.combo_job_type.currentData() or "two_sided"),
            display_units=str(self.combo_units.currentData() or "mm"),
            flip_axis=str(self.combo_flip_axis.currentData() or "x_center"),
            keep_in_list=keep_in_list,
        )

    def _on_save_preset_clicked(self) -> None:
        cur = self.combo_preset.currentText()
        suggested = cur if cur in self._user_presets else "Custom Board Setup"
        name, ok = QInputDialog.getText(
            self,
            "Save Current Setup as Preset",
            "Preset name (saves setup dimensions only — no photo, vectors, holes, relief, or toolpaths):",
            QLineEdit.EchoMode.Normal,
            suggested,
        )
        if not ok:
            return
        clean = name.strip()
        if not clean or clean == _CUSTOM_EDITABLE_LABEL:
            QMessageBox.warning(self, "Invalid Preset Name", "Please enter a valid preset name.")
            return
        if clean in PROJECT_PRESETS:
            QMessageBox.warning(
                self,
                "Built-in Preset Protected",
                f"'{clean}' is a built-in preset and cannot be overwritten. Choose a custom preset name.",
            )
            return
        keep = bool(self.chk_keep_preset.isChecked()) if cur in self._user_presets else True
        self._user_presets[clean] = self._current_as_user_preset(clean, keep_in_list=keep)
        save_user_project_presets(self._user_presets)
        self._rebuild_preset_combo(select_name=clean)
        self._update_preset_controls_and_status()

    def _on_rename_preset_clicked(self) -> None:
        cur = self.combo_preset.currentText()
        if cur not in self._user_presets:
            return
        new_name, ok = QInputDialog.getText(
            self,
            "Rename Custom Preset",
            f"New name for '{cur}':",
            QLineEdit.EchoMode.Normal,
            cur,
        )
        if not ok:
            return
        clean = new_name.strip()
        if not clean or clean == _CUSTOM_EDITABLE_LABEL:
            QMessageBox.warning(self, "Invalid Preset Name", "Please enter a valid preset name.")
            return
        if clean in PROJECT_PRESETS:
            QMessageBox.warning(
                self,
                "Built-in Preset Protected",
                f"'{clean}' is a protected built-in preset name.",
            )
            return
        if clean != cur and clean in self._user_presets:
            QMessageBox.warning(self, "Duplicate Name", f"A custom preset named '{clean}' already exists.")
            return
        up = self._user_presets.pop(cur)
        up.name = clean
        self._user_presets[clean] = up
        save_user_project_presets(self._user_presets)
        self._rebuild_preset_combo(select_name=clean)
        self._update_preset_controls_and_status()

    def _on_delete_preset_clicked(self) -> None:
        cur = self.combo_preset.currentText()
        if cur not in self._user_presets:
            return
        reply = QMessageBox.question(
            self,
            "Delete Custom Preset",
            f"Delete custom preset '{cur}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._user_presets.pop(cur, None)
        save_user_project_presets(self._user_presets)
        self._rebuild_preset_combo(select_name=DEFAULT_PRESET_NAME)
        self._apply_preset(DEFAULT_PRESET_NAME)
        self._update_stock_status_badge()
        self._update_validation()
        self._update_preset_controls_and_status()

    def _on_keep_preset_toggled(self, checked: bool) -> None:
        if self._applying_preset:
            return
        cur = self.combo_preset.currentText()
        if cur in self._user_presets:
            self._user_presets[cur].keep_in_list = bool(checked)
            save_user_project_presets(self._user_presets)
            self._update_preset_controls_and_status()

    def _on_restore_default_clicked(self) -> None:
        self._rebuild_preset_combo(select_name=DEFAULT_PRESET_NAME)
        self._apply_preset(DEFAULT_PRESET_NAME)
        self._update_stock_status_badge()
        self._update_validation()
        self._update_preset_controls_and_status()

    def _update_preset_controls_and_status(self) -> None:
        cur = self.combo_preset.currentText()
        is_builtin = cur in PROJECT_PRESETS
        is_custom = cur in self._user_presets

        self.btn_rename_preset.setEnabled(is_custom)
        self.btn_delete_preset.setEnabled(is_custom)
        if is_builtin:
            self.btn_rename_preset.setToolTip("Built-in presets are protected and cannot be renamed.")
            self.btn_delete_preset.setToolTip("Built-in presets are protected and cannot be deleted.")
        else:
            self.btn_rename_preset.setToolTip("Rename the selected custom preset.")
            self.btn_delete_preset.setToolTip("Delete the selected custom preset.")

        self.chk_keep_preset.blockSignals(True)
        if is_custom:
            self.chk_keep_preset.setEnabled(True)
            self.chk_keep_preset.setChecked(bool(self._user_presets[cur].keep_in_list))
        elif is_builtin:
            self.chk_keep_preset.setEnabled(False)
            self.chk_keep_preset.setChecked(True)
        else:
            self.chk_keep_preset.setEnabled(True)
        self.chk_keep_preset.blockSignals(False)

        ref = self._get_preset_reference(cur)
        if ref is None:
            self.lbl_preset_status.setText(
                f"Selected: <b>{_CUSTOM_EDITABLE_LABEL}</b> — enter your own dimensions or click "
                "<b>Save Current Setup as Preset…</b>."
            )
            return

        if is_builtin:
            kind_txt = "Built-in · Protected"
        elif ref.keep_in_list:
            kind_txt = "Custom · Saved in preset list"
        else:
            kind_txt = "Custom · Temporary (this session/project only)"

        diffs: list[str] = []
        cw, ch = round(float(self.spin_canvas_w.value()), 2), round(float(self.spin_canvas_h.value()), 2)
        sw, sh, st = (
            round(float(self.spin_stock_w.value()), 2),
            round(float(self.spin_stock_h.value()), 2),
            round(float(self.spin_stock_thick.value()), 2),
        )
        if abs(cw - ref.canvas_width_mm) > 0.01:
            diffs.append(f"Canvas W ({ref.canvas_width_mm:.2f} → {cw:.2f} mm)")
        if abs(ch - ref.canvas_height_mm) > 0.01:
            diffs.append(f"Canvas H ({ref.canvas_height_mm:.2f} → {ch:.2f} mm)")
        if abs(sw - ref.stock_width_mm) > 0.01:
            diffs.append(f"Stock W ({ref.stock_width_mm:.2f} → {sw:.2f} mm)")
        if abs(sh - ref.stock_height_mm) > 0.01:
            diffs.append(f"Stock H ({ref.stock_height_mm:.2f} → {sh:.2f} mm)")
        if abs(st - ref.stock_thickness_mm) > 0.01:
            diffs.append(f"Thickness ({ref.stock_thickness_mm:.2f} → {st:.2f} mm)")
        if bool(self.chk_provisional_stock.isChecked()) != bool(ref.stock_is_provisional):
            diffs.append(
                "Stock status (Unconfirmed → Confirmed)"
                if not self.chk_provisional_stock.isChecked()
                else "Stock status (Confirmed → Unconfirmed)"
            )
        if str(self.combo_units.currentData() or "mm") != ref.display_units:
            diffs.append(f"Units ({ref.display_units} → {self.combo_units.currentData()})")
        if str(self.combo_job_type.currentData() or "two_sided") != ref.job_type:
            diffs.append("Job type")
        if bool(self.chk_use_target.isChecked()) != bool(ref.use_target_part):
            diffs.append("Planned target toggle")
        elif self.chk_use_target.isChecked():
            tw = round(float(self.spin_target_w.value()), 2)
            th_t = round(float(self.spin_target_h.value()), 2)
            if ref.target_part_width_mm is not None and abs(tw - ref.target_part_width_mm) > 0.01:
                diffs.append(f"Target W ({ref.target_part_width_mm:.2f} → {tw:.2f} mm)")
            if ref.target_part_height_mm is not None and abs(th_t - ref.target_part_height_mm) > 0.01:
                diffs.append(f"Target H ({ref.target_part_height_mm:.2f} → {th_t:.2f} mm)")

        if diffs:
            diff_html = f"<span style='color:#b45309;'>Modified from preset: {', '.join(diffs)}</span>"
        else:
            diff_html = "<span style='color:#047857;'>Matches preset setup dimensions</span>"

        self.lbl_preset_status.setText(f"Selected: <b>{cur}</b> ({kind_txt}) · {diff_html}")

    def _update_stock_status_badge(self) -> None:
        if self.chk_provisional_stock.isChecked():
            self.lbl_stock_status.setStyleSheet(
                "font-size: 11px; color: #9a3412; background: #fff7ed; "
                "border: 1px solid #fdba74; border-radius: 5px; padding: 4px 8px;"
            )
            self.lbl_stock_status.setText(
                "Status: Unconfirmed planned stock — confirm your actual measured board dimensions before cutting."
            )
        else:
            self.lbl_stock_status.setStyleSheet(
                "font-size: 11px; color: #065f46; background: #ecfdf5; "
                "border: 1px solid #6ee7b7; border-radius: 5px; padding: 4px 8px;"
            )
            self.lbl_stock_status.setText("Status: Confirmed actual wood board dimensions.")

    def _on_target_toggled(self, checked: bool) -> None:
        self.spin_target_w.setEnabled(checked)
        self.spin_target_h.setEnabled(checked)
        self.chk_keep_prop.setEnabled(checked)
        self._update_validation()

    def _update_validation(self) -> None:
        cw, ch = float(self.spin_canvas_w.value()), float(self.spin_canvas_h.value())
        sw, sh, th = float(self.spin_stock_w.value()), float(self.spin_stock_h.value()), float(self.spin_stock_thick.value())
        self.lbl_thick_cm.setText(f"= {th / 10.0:.2f} cm")

        use_t = bool(self.chk_use_target.isChecked())
        tw = float(self.spin_target_w.value()) if use_t else None
        th_p = float(self.spin_target_h.value()) if use_t else None
        res = validate_part_stock_fixture_clearance(
            canvas_w_mm=cw,
            canvas_h_mm=ch,
            stock_w_mm=sw,
            stock_h_mm=sh,
            stock_thick_mm=th,
            part_w_mm=tw,
            part_h_mm=th_p,
            job_type=str(self.combo_job_type.currentData() or "two_sided"),
        )
        self._last_validation = res

        if res["status"] == "error":
            self.lbl_validation.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #991b1b; background: #fee2e2; "
                "border: 1px solid #f87171; border-radius: 6px; padding: 8px;"
            )
            self.lbl_validation.setText("✗ " + res["summary"])
        elif res["status"] == "warning":
            self.lbl_validation.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #9a3412; background: #ffedd5; "
                "border: 1px solid #fb923c; border-radius: 6px; padding: 8px;"
            )
            self.lbl_validation.setText("⚠ " + res["summary"])
        else:
            self.lbl_validation.setStyleSheet(
                "font-size: 11px; font-weight: bold; color: #065f46; background: #d1fae5; "
                "border: 1px solid #34d399; border-radius: 6px; padding: 8px;"
            )
            self.lbl_validation.setText("✓ " + res["summary"])

    def get_config(self) -> NewProjectConfig:
        use_t = bool(self.chk_use_target.isChecked())
        return NewProjectConfig(
            project_name=(self.edit_name.text().strip() or "New CNC Project"),
            canvas_width_mm=round(float(self.spin_canvas_w.value()), 2),
            canvas_height_mm=round(float(self.spin_canvas_h.value()), 2),
            stock_width_mm=round(float(self.spin_stock_w.value()), 2),
            stock_height_mm=round(float(self.spin_stock_h.value()), 2),
            stock_thickness_mm=round(float(self.spin_stock_thick.value()), 2),
            use_target_part=use_t,
            target_part_width_mm=round(float(self.spin_target_w.value()), 2) if use_t else None,
            target_part_height_mm=round(float(self.spin_target_h.value()), 2) if use_t else None,
            keep_proportions=bool(self.chk_keep_prop.isChecked()),
            job_type=str(self.combo_job_type.currentData() or "two_sided"),
            display_units=str(self.combo_units.currentData() or "mm"),
            flip_axis=str(self.combo_flip_axis.currentData() or "x_center"),
            stock_is_provisional=bool(self.chk_provisional_stock.isChecked()),
        )
