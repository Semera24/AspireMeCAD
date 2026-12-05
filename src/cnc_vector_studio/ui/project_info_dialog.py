"""All-in-One Editable Project Info & Dimensions Dialog.

Lets the user inspect AND edit/apply in one place:
  1. Project Name
  2. Wood Blank / Stock (Width, Height, Thickness in mm)
  3. Working Canvas (Width, Height in mm — exact override, no 949.8mm rounding drift)
  4. All Cut Vectors Together (Outer + Inner Openings: W x H mm, Lock Aspect, Center on Canvas)
  5. Outer Contour Only & Inner Openings Summary (counts, combined W x H, live clearances)
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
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

from cnc_vector_studio.vector.cad_ops import _combined_bbox_px, _path_bbox_px


class ProjectInfoDialog(QDialog):
    """All-in-One Project Info, Stock, Canvas, Outer/Inner Vector Sizing & Clearance Dialog."""

    def __init__(
        self,
        get_doc_cb: Callable[[], Any],
        apply_changes_cb: Callable[[dict[str, Any]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Project Info & Dimensions (Board · Canvas · Cross Outer & Inner)")
        self.setMinimumWidth(660)
        self.resize(700, 700)
        self._get_doc = get_doc_cb
        self._apply_changes = apply_changes_cb
        self._aspect_all: float = 1.0
        self._aspect_outer: float = 1.0
        self._syncing: bool = False
        self._build_ui()
        self.load_from_doc()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # 1. Project Identity
        grp_proj = QGroupBox("1. Project")
        fp = QFormLayout(grp_proj)
        fp.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        fp.setVerticalSpacing(8)
        self.txt_name = QLineEdit()
        self.txt_name.setMinimumWidth(400)
        self.lbl_counts = QLabel("—")
        self.lbl_counts.setMinimumWidth(400)
        self.lbl_counts.setMinimumHeight(22)
        self.lbl_counts.setStyleSheet("font-weight: 600; color: #0369a1;")
        fp.addRow("Project Name:", self.txt_name)
        fp.addRow("Contours:", self.lbl_counts)
        root.addWidget(grp_proj)

        # 2. Wood Blank (Stock) & Working Canvas
        grp_board = QGroupBox("2. Wood Blank (Stock) && Working Canvas (mm)")
        fb = QFormLayout(grp_board)
        fb.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        st_row = QHBoxLayout()
        self.spin_stock_w = self._mm_spin(10, 5000, 600)
        self.spin_stock_h = self._mm_spin(10, 5000, 950)
        self.spin_stock_th = self._mm_spin(1, 300, 25)
        st_row.addWidget(QLabel("W:"))
        st_row.addWidget(self.spin_stock_w, 1)
        st_row.addWidget(QLabel("H:"))
        st_row.addWidget(self.spin_stock_h, 1)
        st_row.addWidget(QLabel("Thick:"))
        st_row.addWidget(self.spin_stock_th, 1)
        fb.addRow("Wood Blank (Stock):", st_row)

        cv_row = QHBoxLayout()
        self.spin_canvas_w = self._mm_spin(10, 5000, 600)
        self.spin_canvas_h = self._mm_spin(10, 5000, 950)
        self.btn_match_stock = QPushButton("Match Stock")
        self.btn_match_stock.setToolTip("Set Working Canvas equal to Wood Blank (Stock) W × H.")
        self.btn_match_stock.clicked.connect(self._on_match_stock)
        cv_row.addWidget(QLabel("W:"))
        cv_row.addWidget(self.spin_canvas_w, 1)
        cv_row.addWidget(QLabel("H:"))
        cv_row.addWidget(self.spin_canvas_h, 1)
        cv_row.addWidget(self.btn_match_stock)
        fb.addRow("Working Canvas:", cv_row)

        for sp in (self.spin_stock_w, self.spin_stock_h, self.spin_canvas_w, self.spin_canvas_h):
            sp.valueChanged.connect(self._update_live_clearances)
        root.addWidget(grp_board)

        # 3. Finished Cross Size (Outer + All Inner Openings Together)
        grp_all = QGroupBox("3. Finished Cross Size — Outer + All Inner Holes Together (mm)")
        fa = QFormLayout(grp_all)
        fa.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        all_row = QHBoxLayout()
        self.spin_all_w = self._mm_spin(1, 5000, 532.31)
        self.spin_all_h = self._mm_spin(1, 5000, 900.0)
        self.spin_all_w.valueChanged.connect(self._on_all_w_changed)
        self.spin_all_h.valueChanged.connect(self._on_all_h_changed)
        all_row.addWidget(QLabel("W:"))
        all_row.addWidget(self.spin_all_w, 1)
        all_row.addWidget(QLabel("H:"))
        all_row.addWidget(self.spin_all_h, 1)
        fa.addRow("Cross Bounds (All):", all_row)

        opt_row = QHBoxLayout()
        self.chk_lock_aspect = QCheckBox("Lock Proportions (No Stretching)")
        self.chk_lock_aspect.setChecked(True)
        self.chk_center_canvas = QCheckBox("Center on Canvas (F9)")
        self.chk_center_canvas.setChecked(True)
        opt_row.addWidget(self.chk_lock_aspect)
        opt_row.addWidget(self.chk_center_canvas)
        fa.addRow("", opt_row)
        root.addWidget(grp_all)

        # 4. Outer Contour & Inner Holes Breakdown
        grp_io = QGroupBox("4. Outer Contour vs. Inner Openings Breakdown")
        fio = QFormLayout(grp_io)
        fio.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        fio.setVerticalSpacing(8)

        out_row = QHBoxLayout()
        self.spin_outer_w = self._mm_spin(1, 5000, 532.31)
        self.spin_outer_h = self._mm_spin(1, 5000, 900.0)
        self.chk_scale_outer_only = QCheckBox("Scale Outer Only")
        self.chk_scale_outer_only.setToolTip("Optional: resize only the outer perimeter without changing inner holes.")
        out_row.addWidget(QLabel("W:"))
        out_row.addWidget(self.spin_outer_w, 1)
        out_row.addWidget(QLabel("H:"))
        out_row.addWidget(self.spin_outer_h, 1)
        out_row.addWidget(self.chk_scale_outer_only)
        fio.addRow("Outer Contour:", out_row)

        self.lbl_holes_summary = QLabel("—")
        self.lbl_holes_summary.setWordWrap(True)
        fio.addRow("Inner Openings:", self.lbl_holes_summary)

        self.spin_holes_scale = QDoubleSpinBox()
        self.spin_holes_scale.setRange(25.0, 400.0)
        self.spin_holes_scale.setValue(100.0)
        self.spin_holes_scale.setSuffix(" %")
        self.spin_holes_scale.setToolTip("Optional: uniformly scale each inner opening around its own center (100% = unchanged).")
        fio.addRow("Scale Inner Holes:", self.spin_holes_scale)
        root.addWidget(grp_io)

        # 5. Live Blank-Edge Clearance Summary
        self.lbl_clearance = QLabel("")
        self.lbl_clearance.setWordWrap(True)
        self.lbl_clearance.setStyleSheet(
            "background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 6px; "
            "padding: 8px 10px; font-size: 11px; color: #0c4a6e;"
        )
        root.addWidget(self.lbl_clearance)

        # Buttons
        bb = QDialogButtonBox()
        self.btn_apply = bb.addButton("✓ Apply All Changes (Undoable)", QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_apply.setStyleSheet("background: #15803d; color: white; font-weight: 700; padding: 6px 12px; border-radius: 4px;")
        self.btn_close = bb.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self._on_apply_clicked)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    @staticmethod
    def _mm_spin(lo: float, hi: float, val: float) -> QDoubleSpinBox:
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setDecimals(2)
        sp.setSuffix(" mm")
        sp.setValue(val)
        return sp

    def _on_match_stock(self) -> None:
        self._syncing = True
        self.spin_canvas_w.setValue(self.spin_stock_w.value())
        self.spin_canvas_h.setValue(self.spin_stock_h.value())
        self._syncing = False
        self._update_live_clearances()

    def _on_all_w_changed(self, val: float) -> None:
        if self._syncing or not self.chk_lock_aspect.isChecked():
            self._update_live_clearances()
            return
        self._syncing = True
        self.spin_all_h.setValue(round(float(val) / max(1e-4, self._aspect_all), 2))
        self._syncing = False
        self._update_live_clearances()

    def _on_all_h_changed(self, val: float) -> None:
        if self._syncing or not self.chk_lock_aspect.isChecked():
            self._update_live_clearances()
            return
        self._syncing = True
        self.spin_all_w.setValue(round(float(val) * self._aspect_all, 2))
        self._syncing = False
        self._update_live_clearances()

    def load_from_doc(self) -> None:
        doc = self._get_doc()
        if doc is None:
            return
        self._syncing = True
        self.txt_name.setText(str(getattr(doc, "project_name", "Untitled") or "Untitled"))
        sw = float(getattr(doc, "stock_width_mm", 0.0) or doc.physical_width_mm)
        sh = float(getattr(doc, "stock_height_mm", 0.0) or doc.physical_height_mm)
        st = float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        cw = float(doc.physical_width_mm)
        ch = float(doc.physical_height_mm)
        self.spin_stock_w.setValue(round(sw, 2))
        self.spin_stock_h.setValue(round(sh, 2))
        self.spin_stock_th.setValue(round(st, 2))
        self.spin_canvas_w.setValue(round(cw, 2))
        self.spin_canvas_h.setValue(round(ch, 2))

        paths = list(getattr(doc, "paths", []) or [])
        m = max(1e-5, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        if paths:
            x0, y0, x1, y1 = _combined_bbox_px(paths)
            aw = max(0.1, (x1 - x0) * m)
            ah = max(0.1, (y1 - y0) * m)
            self._aspect_all = aw / ah
            self.spin_all_w.setValue(round(aw, 2))
            self.spin_all_h.setValue(round(ah, 2))

            ox0, oy0, ox1, oy1 = _path_bbox_px(paths[0])
            ow = max(0.1, (ox1 - ox0) * m)
            oh = max(0.1, (oy1 - oy0) * m)
            self._aspect_outer = ow / oh
            self.spin_outer_w.setValue(round(ow, 2))
            self.spin_outer_h.setValue(round(oh, 2))

            holes = paths[1:]
            if holes:
                hx0, hy0, hx1, hy1 = _combined_bbox_px(holes)
                hw_min = min((_path_bbox_px(h)[2] - _path_bbox_px(h)[0]) * m for h in holes)
                hh_min = min((_path_bbox_px(h)[3] - _path_bbox_px(h)[1]) * m for h in holes)
                self.lbl_holes_summary.setText(
                    f"{len(holes)} opening(s) · Combined span: {(hx1 - hx0) * m:.1f} × {(hy1 - hy0) * m:.1f} mm · "
                    f"Smallest opening bbox: {hw_min:.1f} × {hh_min:.1f} mm"
                )
            else:
                self.lbl_holes_summary.setText("0 internal openings.")
            self.lbl_counts.setText(f"{len(paths)} total contour(s) (1 Outer + {len(holes)} Opening(s))")
        else:
            self.lbl_counts.setText("0 vectors loaded (raster reference only)")
            self.lbl_holes_summary.setText("No traced openings yet.")
        self.spin_holes_scale.setValue(100.0)
        self._syncing = False
        self._update_live_clearances()

    def _update_live_clearances(self) -> None:
        cw = float(self.spin_canvas_w.value())
        ch = float(self.spin_canvas_h.value())
        sw = float(self.spin_stock_w.value())
        sh = float(self.spin_stock_h.value())
        aw = float(self.spin_all_w.value())
        ah = float(self.spin_all_h.value())
        cl_x = 0.5 * (sw - aw)
        cl_y = 0.5 * (sh - ah)
        warn = ""
        if cl_x < 0 or cl_y < 0:
            warn = "  ⚠ CROSS EXCEEDS STOCK!"
        elif abs(cw - sw) > 0.1 or abs(ch - sh) > 0.1:
            warn = "  (Canvas ≠ Stock — click 'Match Stock' to align)"
        self.lbl_clearance.setText(
            f"<b>Centered Clearances on Wood Blank ({sw:.1f} × {sh:.1f} mm):</b><br>"
            f"Top / Bottom Margin: <b>{cl_y:.2f} mm</b> each · Left / Right Margin: <b>{cl_x:.2f} mm</b> each{warn}"
        )

    def _on_apply_clicked(self) -> None:
        payload = {
            "project_name": self.txt_name.text().strip() or "Untitled Project",
            "stock_w_mm": float(self.spin_stock_w.value()),
            "stock_h_mm": float(self.spin_stock_h.value()),
            "stock_th_mm": float(self.spin_stock_th.value()),
            "canvas_w_mm": float(self.spin_canvas_w.value()),
            "canvas_h_mm": float(self.spin_canvas_h.value()),
            "all_w_mm": float(self.spin_all_w.value()),
            "all_h_mm": float(self.spin_all_h.value()),
            "lock_aspect": bool(self.chk_lock_aspect.isChecked()),
            "center_on_canvas": bool(self.chk_center_canvas.isChecked()),
            "scale_outer_only": bool(self.chk_scale_outer_only.isChecked()),
            "outer_w_mm": float(self.spin_outer_w.value()),
            "outer_h_mm": float(self.spin_outer_h.value()),
            "holes_scale_pct": float(self.spin_holes_scale.value()),
        }
        self._apply_changes(payload)
        self.accept()

