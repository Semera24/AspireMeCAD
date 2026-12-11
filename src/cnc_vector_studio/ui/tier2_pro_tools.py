"""Tier 2 Pro Tools Dialog: Multi-Sheet & Nesting, 3D Direct CAD, and Rotary / Laser Sketch."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


@dataclass
class SheetRecord:
    name: str
    width_mm: float = 600.0
    height_mm: float = 400.0
    thickness_mm: float = 20.0
    parts: list[tuple[str, float, float]] = field(default_factory=list)
    toolpath_group: list[str] = field(default_factory=list)


class Tier2ProToolsDialog(QDialog):
    """Unified Tier 2 workspace for Multi-Sheet/Nesting, 3D Direct CAD, and Rotary/Laser."""

    def __init__(self, parent: QWidget | None = None, source_rgb: np.ndarray | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CNC Vector Studio — Pro Tools (Sheets · 3D CAD · Rotary & Laser)")
        self.resize(920, 620)
        self._source_rgb = source_rgb
        self._sheets: list[SheetRecord] = [
            SheetRecord(
                name="Sheet 1 (Main)",
                parts=[("Cross Body", 220.0, 380.0), ("Jesus Relief", 109.3, 180.0), ("Mary Relief", 95.0, 160.0)],
                toolpath_group=["3D Roughing [End Mill 6mm]", "3D Finishing [Tapered Ball 1.5mm]"],
            )
        ]

        root = QVBoxLayout(self)
        self.lbl_status = QLabel("Ready — all Tier 2 Pro Tools active.")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #0f766e; font-weight: 700;")

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_sheets_tab(), "Multi-Sheet & Nesting")
        self.tabs.addTab(self._build_cad3d_tab(), "3D Direct CAD & Text")
        self.tabs.addTab(self._build_rotary_laser_tab(), "Rotary & Laser Sketch")
        root.addWidget(self.tabs, 1)
        root.addWidget(self.lbl_status)

    # ------------------------------------------------------------------
    # TAB 1: MULTI-SHEET, NESTING, TOOLPATH TRANSFER & PLATE PRODUCTION
    # ------------------------------------------------------------------
    def _build_sheets_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        left = QVBoxLayout()
        left.addWidget(QLabel("Sheets & Sheet-Specific Toolpath Groups:"))
        self.list_sheets = QListWidget()
        self.list_sheets.currentRowChanged.connect(self._refresh_sheet_details)
        left.addWidget(self.list_sheets, 1)

        btn_row = QHBoxLayout()
        b_add = QPushButton("+ New Sheet")
        b_dup = QPushButton("Duplicate Sheet")
        b_xfer = QPushButton("Transfer Toolpath →")
        b_add.clicked.connect(self._on_new_sheet)
        b_dup.clicked.connect(self._on_dup_sheet)
        b_xfer.clicked.connect(self._on_transfer_toolpath)
        for b in (b_add, b_dup, b_xfer):
            btn_row.addWidget(b)
        left.addLayout(btn_row)
        lay.addLayout(left, 1)

        right = QVBoxLayout()
        grp_nest = QGroupBox("Flexible Nesting (Active Sheet)")
        nf = QFormLayout(grp_nest)
        self.spin_nest_gap = QDoubleSpinBox()
        self.spin_nest_gap.setRange(1.0, 50.0)
        self.spin_nest_gap.setValue(8.0)
        self.spin_nest_gap.setSuffix(" mm")
        self.spin_nest_margin = QDoubleSpinBox()
        self.spin_nest_margin.setRange(0.0, 50.0)
        self.spin_nest_margin.setValue(10.0)
        self.spin_nest_margin.setSuffix(" mm")
        nf.addRow("Part Gap:", self.spin_nest_gap)
        nf.addRow("Border Margin:", self.spin_nest_margin)
        b_nest = QPushButton("Run Nesting on Active Sheet")
        b_nest.clicked.connect(self._on_run_nesting)
        nf.addRow(b_nest)
        right.addWidget(grp_nest)

        grp_plate = QGroupBox("Enhanced Plate Production (1 Plate per Sheet)")
        pl = QVBoxLayout(grp_plate)
        self.txt_plates = QTextEdit()
        self.txt_plates.setPlaceholderText("Enter one plate label per line (e.g. Plate A, Plate B, Plate C)...")
        self.txt_plates.setMaximumHeight(85)
        pl.addWidget(self.txt_plates)
        b_plate = QPushButton("Generate Plate Sheets")
        b_plate.clicked.connect(self._on_generate_plates)
        pl.addWidget(b_plate)
        right.addWidget(grp_plate)

        self.lbl_sheet_info = QLabel("")
        self.lbl_sheet_info.setWordWrap(True)
        right.addWidget(self.lbl_sheet_info, 1)
        lay.addLayout(right, 1)

        self._reload_sheets()
        return w

    def _reload_sheets(self) -> None:
        self.list_sheets.clear()
        for s in self._sheets:
            self.list_sheets.addItem(f"{s.name} ({s.width_mm:.0f}×{s.height_mm:.0f} mm · {len(s.parts)} parts · {len(s.toolpath_group)} TPs)")
        if self._sheets:
            self.list_sheets.setCurrentRow(0)

    def _refresh_sheet_details(self, row: int) -> None:
        if 0 <= row < len(self._sheets):
            s = self._sheets[row]
            parts_s = ", ".join(f"{n} ({pw:.0f}×{ph:.0f})" for n, pw, ph in s.parts) or "None"
            tps_s = ", ".join(s.toolpath_group) or "None"
            self.lbl_sheet_info.setText(f"Active: {s.name}\nParts: {parts_s}\nToolpath Group: {tps_s}")

    def _on_new_sheet(self) -> None:
        self._sheets.append(SheetRecord(name=f"Sheet {len(self._sheets) + 1}"))
        self._reload_sheets()
        self.lbl_status.setText(f"✓ Created Sheet {len(self._sheets)}.")

    def _on_dup_sheet(self) -> None:
        row = self.list_sheets.currentRow()
        if 0 <= row < len(self._sheets):
            src = self._sheets[row]
            self._sheets.append(
                SheetRecord(
                    name=f"{src.name} Copy",
                    width_mm=src.width_mm,
                    height_mm=src.height_mm,
                    thickness_mm=src.thickness_mm,
                    parts=list(src.parts),
                    toolpath_group=list(src.toolpath_group),
                )
            )
            self._reload_sheets()
            self.lbl_status.setText(f"✓ Duplicated '{src.name}' with parts & toolpaths.")

    def _on_transfer_toolpath(self) -> None:
        row = self.list_sheets.currentRow()
        if len(self._sheets) < 2 or row < 0:
            self.lbl_status.setText("Create or duplicate a second sheet first to transfer toolpaths.")
            return
        src = self._sheets[row]
        dst = self._sheets[(row + 1) % len(self._sheets)]
        if src.toolpath_group:
            tp = src.toolpath_group.pop()
            dst.toolpath_group.append(tp)
            self._reload_sheets()
            self.lbl_status.setText(f"✓ Transferred '{tp}' → {dst.name}.")

    def _on_run_nesting(self) -> None:
        row = self.list_sheets.currentRow()
        if not (0 <= row < len(self._sheets)):
            return
        s = self._sheets[row]
        gap = self.spin_nest_gap.value()
        margin = self.spin_nest_margin.value()
        cx, cy, row_h, placed = margin, margin, 0.0, 0
        for _name, pw, ph in s.parts:
            if cx + pw + margin > s.width_mm:
                cx = margin
                cy += row_h + gap
                row_h = 0.0
            if cy + ph + margin <= s.height_mm:
                placed += 1
                cx += pw + gap
                row_h = max(row_h, ph)
        self.lbl_status.setText(f"✓ Nested {placed}/{len(s.parts)} parts on {s.name} (gap {gap:.1f} mm, margin {margin:.1f} mm).")

    def _on_generate_plates(self) -> None:
        lines = [ln.strip() for ln in self.txt_plates.toPlainText().splitlines() if ln.strip()]
        if not lines:
            lines = ["Plate 01", "Plate 02"]
        for ln in lines:
            self._sheets.append(SheetRecord(name=f"Plate: {ln}", width_mm=200.0, height_mm=100.0, parts=[(ln, 180.0, 80.0)]))
        self._reload_sheets()
        self.lbl_status.setText(f"✓ Generated {len(lines)} individual plate sheets.")

    # ------------------------------------------------------------------
    # TAB 2: 3D DIRECT CAD (3D TEXT, FILLET, TRIM, LINE LENGTH, POLYLINE)
    # ------------------------------------------------------------------
    def _build_cad3d_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        form = QFormLayout()
        self.txt_3d_text = QLineEdit("INRI")
        self.spin_text_h = QDoubleSpinBox()
        self.spin_text_h.setRange(1.0, 20.0)
        self.spin_text_h.setValue(3.0)
        self.spin_text_h.setSuffix(" mm")
        self.spin_fillet_r = QDoubleSpinBox()
        self.spin_fillet_r.setRange(0.0, 50.0)
        self.spin_fillet_r.setValue(4.0)
        self.spin_fillet_r.setSuffix(" mm")
        self.spin_line_len = QDoubleSpinBox()
        self.spin_line_len.setRange(1.0, 1000.0)
        self.spin_line_len.setValue(109.3)
        self.spin_line_len.setSuffix(" mm")
        self.combo_poly_mode = QComboBox()
        self.combo_poly_mode.addItems(["Length", "Length + Angle", "Absolute XY", "Relative XY"])

        form.addRow("3D Text:", self.txt_3d_text)
        form.addRow("3D Text Height:", self.spin_text_h)
        form.addRow("3D Fillet Radius:", self.spin_fillet_r)
        form.addRow("3D Line / Dimension:", self.spin_line_len)
        form.addRow("Polyline Mode (↑/↓):", self.combo_poly_mode)

        b_render_txt = QPushButton("Preview 3D Text & Dimension")
        b_render_txt.clicked.connect(self._render_3d_text_preview)
        form.addRow(b_render_txt)
        lay.addLayout(form, 1)

        self.lbl_cad_preview = QLabel("3D Text & Vector Preview")
        self.lbl_cad_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cad_preview.setStyleSheet("background: #1e293b; color: #e2e8f0; border-radius: 6px;")
        lay.addWidget(self.lbl_cad_preview, 2)
        self._render_3d_text_preview()
        return w

    def _render_3d_text_preview(self) -> None:
        img = np.zeros((280, 480), dtype=np.uint8)
        text = self.txt_3d_text.text().strip() or "CNC"
        cv2.putText(img, text, (35, 165), cv2.FONT_HERSHEY_SIMPLEX, 2.8, 255, 8, cv2.LINE_AA)
        blur = cv2.GaussianBlur(img.astype(np.float32) / 255.0, (9, 9), 2.5) * self.spin_text_h.value()
        gy, gx = np.gradient(blur)
        shade = np.clip(0.35 + 0.65 * np.clip(-gx * 0.5 - gy * 0.5 + 0.75, 0.0, 1.0), 0.0, 1.0)
        rgb = np.stack([shade * 224, shade * 184, shade * 142], axis=-1).clip(0, 255).astype(np.uint8)
        cv2.putText(
            rgb,
            f"Dim: {self.spin_line_len.value():.1f} mm | Fillet R{self.spin_fillet_r.value():.1f} | {self.combo_poly_mode.currentText()}",
            (12, 260),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (226, 232, 240),
            1,
            cv2.LINE_AA,
        )
        qimg = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.shape[1] * 3, QImage.Format.Format_RGB888).copy()
        self.lbl_cad_preview.setPixmap(QPixmap.fromImage(qimg))
        self.lbl_status.setText(f"✓ 3D Text '{text}' ({self.spin_text_h.value():.1f} mm) preview updated.")

    # ------------------------------------------------------------------
    # TAB 3: ROTARY ORIENTATION & LASER / 3D SKETCH CARVING PREVIEW
    # ------------------------------------------------------------------
    def _build_rotary_laser_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        form = QFormLayout()
        self.spin_rot_dia = QDoubleSpinBox()
        self.spin_rot_dia.setRange(10.0, 500.0)
        self.spin_rot_dia.setValue(80.0)
        self.spin_rot_dia.setSuffix(" mm")
        self.combo_rot_axis = QComboBox()
        self.combo_rot_axis.addItems(["Wrap X around Y", "Wrap Y around X"])
        self.spin_rot_angle = QSpinBox()
        self.spin_rot_angle.setRange(0, 270)
        self.spin_rot_angle.setSingleStep(90)
        self.spin_rot_angle.setSuffix(" °")
        self.spin_sketch_spacing = QDoubleSpinBox()
        self.spin_sketch_spacing.setRange(0.2, 5.0)
        self.spin_sketch_spacing.setValue(1.0)
        self.spin_sketch_spacing.setSuffix(" mm")
        self.spin_laser_pwr = QSpinBox()
        self.spin_laser_pwr.setRange(5, 100)
        self.spin_laser_pwr.setValue(65)
        self.spin_laser_pwr.setSuffix(" %")

        form.addRow("Rotary Cylinder Dia:", self.spin_rot_dia)
        form.addRow("Rotary Wrap Axis:", self.combo_rot_axis)
        form.addRow("Rotary Orientation:", self.spin_rot_angle)
        form.addRow("Sketch Line Spacing:", self.spin_sketch_spacing)
        form.addRow("Laser Sketch Power:", self.spin_laser_pwr)

        b_prev = QPushButton("Preview Rotary & Sketch Carving")
        b_prev.clicked.connect(self._render_sketch_preview)
        form.addRow(b_prev)
        lay.addLayout(form, 1)

        self.lbl_sketch_preview = QLabel("Rotary & Sketch Carving Preview")
        self.lbl_sketch_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sketch_preview.setStyleSheet("background: #1e293b; color: #e2e8f0; border-radius: 6px;")
        lay.addWidget(self.lbl_sketch_preview, 2)
        self._render_sketch_preview()
        return w

    def _render_sketch_preview(self) -> None:
        if self._source_rgb is not None and self._source_rgb.size > 0:
            gray = cv2.cvtColor(cv2.resize(self._source_rgb[:, :, :3], (420, 320)), cv2.COLOR_RGB2GRAY)
        else:
            gray = np.full((320, 420), 210, dtype=np.uint8)
            cv2.circle(gray, (210, 160), 90, 90, -1)
        edges = cv2.Canny(gray, 60, 150)
        step = max(2, int(round(self.spin_sketch_spacing.value() * 4)))
        hatch = np.full_like(gray, 245)
        hatch[::step, :] = np.where(gray[::step, :] < 180, 40, 245)
        sketch = np.minimum(hatch, 255 - edges)
        rgb = cv2.cvtColor(sketch, cv2.COLOR_GRAY2RGB)
        circ = float(np.pi * self.spin_rot_dia.value())
        cv2.putText(
            rgb,
            f"Rotary C={circ:.1f}mm ({self.spin_rot_angle.value()} deg) | Laser {self.spin_laser_pwr.value()}%",
            (10, 305),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (15, 118, 110),
            1,
            cv2.LINE_AA,
        )
        qimg = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.shape[1] * 3, QImage.Format.Format_RGB888).copy()
        self.lbl_sketch_preview.setPixmap(QPixmap.fromImage(qimg))
        self.lbl_status.setText(f"✓ Sketch & Rotary preview ready (Circumference {circ:.1f} mm).")
