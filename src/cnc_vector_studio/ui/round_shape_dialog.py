"""Controlled 3D Round Shape Creation Dialog with Preview, Apply, Cancel, Undo,
3D Level Placement, Exact Min/Max Z (mm), and Two-Sided Breakthrough Warning.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.two_sided_setup import TwoSidedSetupSpec
from cnc_vector_studio.relief.engine import ReliefEvaluationResult, evaluate_relief_model
from cnc_vector_studio.relief.models import ReliefModelSpec
from cnc_vector_studio.relief.round_shape import (
    RoundShapeSpec,
    check_round_shape_z_and_breakthrough,
    create_round_shape_component,
)


class CreateRoundShapeDialog(QDialog):
    """Create an editable raised or recessed 3D round shape from a closed vector on any 3D Level."""

    def __init__(
        self,
        doc: Any,
        eval_res: ReliefEvaluationResult,
        setup: TwoSidedSetupSpec,
        poly_cad_mm: np.ndarray,
        on_commit_callback: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create 3D Round Shape")
        self.resize(460, 580)
        self._doc = doc
        self._eval_res = eval_res
        self._setup = setup
        self._poly_cad_mm = np.asarray(poly_cad_mm, dtype=np.float32)
        self._on_commit = on_commit_callback
        self._last_preview: dict[str, Any] = {}
        self._added_comp_ids: list[str] = []

        self._build_ui()
        self.run_preview()

    @property
    def last_preview_result(self) -> dict[str, Any]:
        return dict(self._last_preview)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Name & 3D Level
        id_box = QGroupBox("Component Identity && 3D Level")
        id_f = QFormLayout(id_box)
        self.name_edit = QLineEdit("Round Shape 1")
        id_f.addRow("Shape Name:", self.name_edit)

        self.level_combo = QComboBox()
        for lv in self._setup.relief_levels:
            self.level_combo.addItem(f"{lv.name} ({lv.face.upper()})", (lv.level_id, lv.face))
        if self.level_combo.count() == 0:
            self.level_combo.addItem("Front 3D Relief (FRONT)", ("lvl_front", "front"))
        self.level_combo.currentIndexChanged.connect(self.run_preview)
        id_f.addRow("Target 3D Level:", self.level_combo)
        root.addWidget(id_box)

        # Shape Profile & Height Controls
        prof_box = QGroupBox("Round Shape Profile && Height")
        pf = QFormLayout(prof_box)

        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Curved Dome / Dish", "curved")
        self.profile_combo.addItem("Angular Bevel / Pyramid", "angular")
        self.profile_combo.addItem("Flat Plinth", "flat")
        self.profile_combo.currentIndexChanged.connect(self.run_preview)
        pf.addRow("Profile Shape:", self.profile_combo)

        self.angle_spin = QDoubleSpinBox()
        self.angle_spin.setRange(-89.0, 89.0)
        self.angle_spin.setValue(45.0)
        self.angle_spin.setSuffix(" deg (+Raise / -Recess)")
        self.angle_spin.valueChanged.connect(self.run_preview)
        pf.addRow("Profile Angle:", self.angle_spin)

        self.limit_mode_combo = QComboBox()
        self.limit_mode_combo.addItem("Limit to Height (mm)", "limit_height_mm")
        self.limit_mode_combo.addItem("Scale to Exact Height (mm)", "scale_to_height_mm")
        self.limit_mode_combo.addItem("No Height Limit", "no_limit")
        self.limit_mode_combo.currentIndexChanged.connect(self.run_preview)
        pf.addRow("Height Limit Mode:", self.limit_mode_combo)

        self.limit_val_spin = QDoubleSpinBox()
        self.limit_val_spin.setRange(0.1, 100.0)
        self.limit_val_spin.setValue(3.0)
        self.limit_val_spin.setSuffix(" mm")
        self.limit_val_spin.valueChanged.connect(self.run_preview)
        pf.addRow("Height Limit:", self.limit_val_spin)

        self.preserve_corners_cb = QCheckBox("Preserve sharp internal corners")
        self.preserve_corners_cb.toggled.connect(self.run_preview)
        pf.addRow("", self.preserve_corners_cb)

        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setRange(1.0, 500.0)
        self.scale_spin.setValue(100.0)
        self.scale_spin.setSuffix(" %")
        self.scale_spin.valueChanged.connect(self.run_preview)
        pf.addRow("Scale:", self.scale_spin)

        self.base_h_spin = QDoubleSpinBox()
        self.base_h_spin.setRange(-30.0, 30.0)
        self.base_h_spin.setValue(0.0)
        self.base_h_spin.setSuffix(" mm")
        self.base_h_spin.valueChanged.connect(self.run_preview)
        pf.addRow("Base Height:", self.base_h_spin)

        fade_row = QHBoxLayout()
        self.fade_cb = QCheckBox("Fade")
        self.fade_spin = QDoubleSpinBox()
        self.fade_spin.setRange(0.0, 100.0)
        self.fade_spin.setValue(25.0)
        self.fade_spin.setSuffix(" %")
        self.fade_cb.toggled.connect(self.run_preview)
        self.fade_spin.valueChanged.connect(self.run_preview)
        fade_row.addWidget(self.fade_cb)
        fade_row.addWidget(self.fade_spin)
        pf.addRow("Fade Ramp:", fade_row)

        tilt_row = QHBoxLayout()
        self.tilt_cb = QCheckBox("Tilt")
        self.tilt_spin = QDoubleSpinBox()
        self.tilt_spin.setRange(-20.0, 20.0)
        self.tilt_spin.setValue(2.0)
        self.tilt_spin.setSuffix(" deg")
        self.tilt_cb.toggled.connect(self.run_preview)
        self.tilt_spin.valueChanged.connect(self.run_preview)
        tilt_row.addWidget(self.tilt_cb)
        tilt_row.addWidget(self.tilt_spin)
        pf.addRow("Planar Tilt:", tilt_row)

        self.combine_combo = QComboBox()
        self.combine_combo.addItem("Add (+)", "add")
        self.combine_combo.addItem("Subtract (-)", "subtract")
        self.combine_combo.addItem("Merge High (Max)", "merge_high")
        self.combine_combo.addItem("Merge Low (Min)", "merge_low")
        self.combine_combo.currentIndexChanged.connect(self.run_preview)
        pf.addRow("Combine Mode:", self.combine_combo)
        root.addWidget(prof_box)

        # Live Z & Two-Sided Remaining Wood Check
        chk_box = QGroupBox("Live Z Range && Front/Back Remaining Wood Check")
        chk_l = QVBoxLayout(chk_box)
        self.z_readout_lbl = QLabel("Min Z: -- mm | Max Z: -- mm | Min Remaining Wood: -- mm")
        self.z_readout_lbl.setStyleSheet("font-weight:700; color:#0f172a;")
        self.breakthrough_lbl = QLabel("")
        self.breakthrough_lbl.setWordWrap(True)
        chk_l.addWidget(self.z_readout_lbl)
        chk_l.addWidget(self.breakthrough_lbl)
        root.addWidget(chk_box)

        # Action Buttons
        btn_row = QHBoxLayout()
        self.btn_preview = QPushButton("Preview")
        self.btn_apply = QPushButton("Apply")
        self.btn_undo = QPushButton("Undo Last")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_preview.clicked.connect(self.run_preview)
        self.btn_apply.clicked.connect(self.apply_shape)
        self.btn_undo.clicked.connect(self.undo_last_applied)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_preview)
        btn_row.addWidget(self.btn_apply)
        btn_row.addWidget(self.btn_undo)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

    def current_spec(self) -> RoundShapeSpec:
        lv_data = self.level_combo.currentData()
        lv_id, face = lv_data if isinstance(lv_data, tuple) else ("lvl_front", "front")
        return RoundShapeSpec(
            name=self.name_edit.text().strip() or "Round Shape 1",
            face="back" if face == "back" else "front",
            level_id=str(lv_id),
            profile_type=str(self.profile_combo.currentData() or "curved"),  # type: ignore[arg-type]
            profile_angle_deg=float(self.angle_spin.value()),
            limit_mode=str(self.limit_mode_combo.currentData() or "limit_height_mm"),  # type: ignore[arg-type]
            limit_height_mm=float(self.limit_val_spin.value()),
            preserve_internal_corners=bool(self.preserve_corners_cb.isChecked()),
            scale_pct=float(self.scale_spin.value()),
            base_height_mm=float(self.base_h_spin.value()),
            fade_enabled=bool(self.fade_cb.isChecked()),
            fade_pct=float(self.fade_spin.value()) if self.fade_cb.isChecked() else 0.0,
            tilt_enabled=bool(self.tilt_cb.isChecked()),
            tilt_deg=float(self.tilt_spin.value()) if self.tilt_cb.isChecked() else 0.0,
            combine_mode=str(self.combine_combo.currentData() or "add"),  # type: ignore[arg-type]
        )

    def run_preview(self) -> dict[str, Any]:
        spec = self.current_spec()
        res = check_round_shape_z_and_breakthrough(self._eval_res, self._poly_cad_mm, spec)
        self._last_preview = res
        self.z_readout_lbl.setText(
            f"Min Z: {res['min_z_mm']:.2f} mm | Max Z: {res['max_z_mm']:.2f} mm | "
            f"Min Remaining Wood: {res['min_remaining_web_mm']:.2f} mm"
        )
        self.breakthrough_lbl.setText(str(res.get("summary", "")))
        if res.get("cuts_through"):
            self.breakthrough_lbl.setStyleSheet(
                "background:#7f1d1d; color:#fecaca; padding:6px; border-radius:4px; font-weight:700;"
            )
        elif res.get("breakthrough_warning"):
            self.breakthrough_lbl.setStyleSheet(
                "background:#78350f; color:#fde68a; padding:6px; border-radius:4px; font-weight:700;"
            )
        else:
            self.breakthrough_lbl.setStyleSheet(
                "background:#064e3b; color:#a7f3d0; padding:6px; border-radius:4px; font-weight:600;"
            )
        return res

    def apply_shape(self) -> str:
        """Apply the 3D Round Shape component to the project's ReliefModelSpec and re-evaluate."""
        spec = self.current_spec()
        comp_id = f"round_{uuid.uuid4().hex[:8]}"
        comp = create_round_shape_component(self._poly_cad_mm, spec, comp_id)
        rm = ReliefModelSpec.from_dict(getattr(self._doc, "relief_model", None))
        rm.components.append(comp)
        new_rm_dict = rm.to_dict()
        # Preserve two_sided_setup dict inside relief_model
        if isinstance(getattr(self._doc, "relief_model", None), dict) and "two_sided_setup" in self._doc.relief_model:
            new_rm_dict["two_sided_setup"] = self._doc.relief_model["two_sided_setup"]
        self._doc.relief_model = new_rm_dict
        self._added_comp_ids.append(comp_id)
        self._eval_res = evaluate_relief_model(self._doc, resolution_override_mm=self._eval_res.step_mm)
        self.run_preview()
        if self._on_commit is not None:
            self._on_commit()
        return comp_id

    def undo_last_applied(self) -> bool:
        """Undo the most recently applied Round Shape component in this session."""
        if not self._added_comp_ids:
            return False
        last_id = self._added_comp_ids.pop()
        rm = ReliefModelSpec.from_dict(getattr(self._doc, "relief_model", None))
        rm.components = [c for c in rm.components if c.component_id != last_id]
        new_rm_dict = rm.to_dict()
        if isinstance(getattr(self._doc, "relief_model", None), dict) and "two_sided_setup" in self._doc.relief_model:
            new_rm_dict["two_sided_setup"] = self._doc.relief_model["two_sided_setup"]
        self._doc.relief_model = new_rm_dict
        self._eval_res = evaluate_relief_model(self._doc, resolution_override_mm=self._eval_res.step_mm)
        self.run_preview()
        if self._on_commit is not None:
            self._on_commit()
        return True
