"""Context-Synced Right Inspector Panel for 2D Vectors, Text, Colors, Transforms & Node Editing."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFontComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.vector.cad_ops import _combined_bbox_px


class VectorPropertiesPanel(QWidget):
    """Right-Inspector panel that automatically syncs whenever 2D shapes, text, or nodes are edited."""

    transform_apply_requested = Signal(float, float, float, float, bool, float)  # cx, cy, w, h, keep_aspect, rot_deg
    color_apply_requested = Signal(str, str)  # stroke_hex, fill_hex ("none" for outline-only)
    text_update_requested = Signal(str, str, float, bool, bool, str, float)  # text, font, h_mm, bold, italic, align, letter_spacing_pct
    convert_text_to_vectors_requested = Signal()
    action_requested = Signal(str)  # "node_edit_toggle" | "smooth_nodes" | "delete_nodes" | "center_f9" | "fillet" | "offset" | "dup" | "delete_vec"

    def __init__(
        self,
        get_doc_cb: Callable[[], Any],
        get_selected_indices_cb: Callable[[], list[int]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_doc = get_doc_cb
        self._get_sel_idxs = get_selected_indices_cb
        self._stroke_hex: str = "#0284c7"
        self._fill_hex: str = "none"
        self._syncing: bool = False
        self._build_ui()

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
        lay.setSpacing(7)
        lay.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)

        # 1. Selection Summary
        self.lbl_summary = QLabel("No 2D vector selected.\nClick or drag a box around any shape or text in 2D View.")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet(
            "background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 6px; "
            "padding: 6px 8px; font-size: 11px; font-weight: 600; color: #0c4a6e;"
        )
        lay.addWidget(self.lbl_summary)

        # 1b. Editable Text Card (shown automatically whenever an Editable Text object is selected!)
        self.grp_text_edit = QGroupBox("Editable Text")
        tel = QVBoxLayout(self.grp_text_edit)
        tel.setContentsMargins(8, 8, 8, 8)
        tel.setSpacing(4)
        tef = QFormLayout()
        tef.setSpacing(4)
        self.txt_edit_str = QPlainTextEdit()
        self.txt_edit_str.setPlaceholderText("Enter single or multi-line text…")
        self.txt_edit_str.setMaximumHeight(58)
        self.combo_edit_font = QFontComboBox()
        self.combo_edit_font.setMinimumWidth(0)
        self.spin_edit_txt_h = QDoubleSpinBox()
        self.spin_edit_txt_h.setRange(3.0, 400.0)
        self.spin_edit_txt_h.setValue(24.0)
        self.spin_edit_txt_h.setSuffix(" mm")
        self.spin_edit_spacing = QDoubleSpinBox()
        self.spin_edit_spacing.setRange(-40.0, 200.0)
        self.spin_edit_spacing.setValue(0.0)
        self.spin_edit_spacing.setSuffix(" %")
        self.spin_edit_spacing.setToolTip("Adjust letter spacing (kerning): positive spreads letters apart, negative pulls them closer.")
        self.combo_edit_align = QComboBox()
        self.combo_edit_align.addItem("Left", "left")
        self.combo_edit_align.addItem("Center", "center")
        self.combo_edit_align.addItem("Right", "right")
        self.combo_edit_align.setCurrentIndex(1)
        style_row = QHBoxLayout()
        style_row.setSpacing(8)
        self.chk_edit_bold = QCheckBox("Bold")
        self.chk_edit_italic = QCheckBox("Italic")
        style_row.addWidget(self.chk_edit_bold)
        style_row.addWidget(self.chk_edit_italic)
        style_row.addStretch(1)
        tef.addRow("Text:", self.txt_edit_str)
        tef.addRow("Font:", self.combo_edit_font)
        tef.addRow("Height:", self.spin_edit_txt_h)
        tef.addRow("Align:", self.combo_edit_align)
        tef.addRow("Spacing:", self.spin_edit_spacing)
        tef.addRow("Style:", style_row)
        tel.addLayout(tef)
        te_btns = QHBoxLayout()
        te_btns.setSpacing(4)
        self.btn_update_text = QPushButton("✓ Update Text")
        self.btn_update_text.setStyleSheet("background: #0284c7; color: white; font-weight: 700; padding: 4px 6px; border-radius: 4px;")
        self.btn_update_text.clicked.connect(self._on_update_text_clicked)
        self.btn_convert_curves = QPushButton("Convert to Vectors")
        self.btn_convert_curves.setToolTip("Convert editable text into raw editable vector curves/nodes.")
        self.btn_convert_curves.clicked.connect(self.convert_text_to_vectors_requested.emit)
        te_btns.addWidget(self.btn_update_text, 1)
        te_btns.addWidget(self.btn_convert_curves, 1)
        tel.addLayout(te_btns)
        self.grp_text_edit.setVisible(False)
        lay.addWidget(self.grp_text_edit)

        # 2. Appearance (Outline & Fill Color — instant customization!)
        grp_col = QGroupBox("Appearance (Outline && Fill)")
        cl = QVBoxLayout(grp_col)
        cl.setContentsMargins(8, 8, 8, 8)
        cl.setSpacing(5)

        r_st = QHBoxLayout()
        r_st.setSpacing(5)
        self.btn_stroke_col = QPushButton("Outline Color…")
        self.btn_stroke_col.clicked.connect(self._pick_stroke_color)
        self.lbl_stroke_sw = QLabel("   ")
        self.lbl_stroke_sw.setFixedSize(24, 22)
        r_st.addWidget(self.lbl_stroke_sw)
        r_st.addWidget(self.btn_stroke_col, 1)
        cl.addLayout(r_st)

        r_fl = QHBoxLayout()
        r_fl.setSpacing(5)
        self.chk_fill = QCheckBox("Fill")
        self.chk_fill.toggled.connect(self._on_fill_toggled)
        self.lbl_fill_sw = QLabel("   ")
        self.lbl_fill_sw.setFixedSize(24, 22)
        self.btn_fill_col = QPushButton("Fill Color…")
        self.btn_fill_col.clicked.connect(self._pick_fill_color)
        r_fl.addWidget(self.chk_fill)
        r_fl.addWidget(self.lbl_fill_sw)
        r_fl.addWidget(self.btn_fill_col, 1)
        cl.addLayout(r_fl)

        # 1-click quick color swatches
        sw_grid = QGridLayout()
        sw_grid.setSpacing(4)
        presets = [
            ("No Fill", "#0284c7", "none"),
            ("Black", "#0f172a", "#0f172a"),
            ("CAD Blue", "#0369a1", "#0284c7"),
            ("Crimson", "#991b1b", "#dc2626"),
            ("Gold", "#b45309", "#f59e0b"),
            ("Forest", "#166534", "#16a34a"),
        ]
        for idx, (lbl, s_hex, f_hex) in enumerate(presets):
            b = QPushButton(lbl)
            bg = "#f8fafc" if f_hex == "none" else f_hex
            fg = "#0f172a" if f_hex in ("none", "#f59e0b") else "#ffffff"
            b.setStyleSheet(
                f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid #94a3b8; "
                f"border-radius: 4px; padding: 3px 4px; font-size: 10px; font-weight: 700; }}"
            )
            b.clicked.connect(lambda _=False, sh=s_hex, fh=f_hex: self._apply_preset_color(sh, fh))
            sw_grid.addWidget(b, idx // 3, idx % 3)
        cl.addLayout(sw_grid)
        lay.addWidget(grp_col)

        # 3. Position, Exact Size & Rotation
        grp_tx = QGroupBox("Position, Size && Rotation")
        tl = QVBoxLayout(grp_tx)
        tl.setContentsMargins(8, 8, 8, 8)
        tl.setSpacing(4)
        tf = QFormLayout()
        tf.setSpacing(4)
        self.spin_cx = QDoubleSpinBox()
        self.spin_cx.setRange(-5000.0, 5000.0)
        self.spin_cx.setSuffix(" mm")
        self.spin_cy = QDoubleSpinBox()
        self.spin_cy.setRange(-5000.0, 5000.0)
        self.spin_cy.setSuffix(" mm")
        self.spin_w = QDoubleSpinBox()
        self.spin_w.setRange(0.5, 5000.0)
        self.spin_w.setSuffix(" mm")
        self.spin_h = QDoubleSpinBox()
        self.spin_h.setRange(0.5, 5000.0)
        self.spin_h.setSuffix(" mm")
        self.spin_rot = QDoubleSpinBox()
        self.spin_rot.setRange(-360.0, 360.0)
        self.spin_rot.setValue(0.0)
        self.spin_rot.setSuffix(" °")
        self.chk_aspect = QCheckBox("Lock Aspect Ratio")
        self.chk_aspect.setChecked(True)
        tf.addRow("Center X:", self.spin_cx)
        tf.addRow("Center Y:", self.spin_cy)
        tf.addRow("Width:", self.spin_w)
        tf.addRow("Height:", self.spin_h)
        tf.addRow("Rotate Δ:", self.spin_rot)
        tf.addRow("", self.chk_aspect)
        tl.addLayout(tf)

        self.btn_apply_tx = QPushButton("✓ Apply Size / Position / Rotate")
        self.btn_apply_tx.setStyleSheet(
            "background: #0284c7; color: white; font-weight: 700; padding: 5px; border-radius: 4px;"
        )
        self.btn_apply_tx.clicked.connect(self._on_apply_tx)
        tl.addWidget(self.btn_apply_tx)
        lay.addWidget(grp_tx)

        # 4. Node Editing & Quick Vector Actions
        grp_nd = QGroupBox("Node Editing && Actions")
        nl = QVBoxLayout(grp_nd)
        nl.setContentsMargins(8, 8, 8, 8)
        nl.setSpacing(4)

        self.btn_node_edit = QPushButton("Edit Nodes (Drag Vertices & Curves)")
        self.btn_node_edit.setCheckable(True)
        self.btn_node_edit.setStyleSheet(
            "QPushButton { background: #f8fafc; border: 1px solid #0284c7; color: #0369a1; "
            "font-weight: 700; padding: 5px; border-radius: 4px; }"
            "QPushButton:checked { background: #0284c7; color: white; }"
        )
        self.btn_node_edit.clicked.connect(lambda: self.action_requested.emit("node_edit_toggle"))
        nl.addWidget(self.btn_node_edit)

        g_act = QGridLayout()
        g_act.setSpacing(4)
        acts = [
            ("smooth_nodes", "Smooth Nodes"),
            ("delete_nodes", "Delete Nodes"),
            ("center_f9", "Center (F9)"),
            ("fillet", "Fillet…"),
            ("offset", "Offset…"),
            ("dup", "Duplicate"),
            ("delete_vec", "Delete Shape"),
        ]
        for idx, (k, lbl) in enumerate(acts):
            pb = QPushButton(lbl)
            pb.setStyleSheet(
                "QPushButton { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; "
                "padding: 3px 5px; font-size: 10px; font-weight: 600; color: #0f172a; }"
                "QPushButton:hover { background: #e0f2fe; border-color: #38bdf8; }"
            )
            pb.clicked.connect(lambda _=False, key=k: self.action_requested.emit(key))
            g_act.addWidget(pb, idx // 2, idx % 2)
        nl.addLayout(g_act)

        lbl_hint = QLabel(
            "Canvas Tips:\n"
            "• Drag blue handles to scale (Alt = free stretch, Shift = from center)\n"
            "• Drag green top handle to rotate (Shift = 15° snap)\n"
            "• Drag empty space to marquee-select multiple shapes\n"
            "• Double-click a shape to edit individual nodes"
        )
        lbl_hint.setWordWrap(True)
        lbl_hint.setStyleSheet("font-size: 10px; color: #475569; padding-top: 4px;")
        nl.addWidget(lbl_hint)
        lay.addWidget(grp_nd)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        self._update_swatches()

    def _update_swatches(self) -> None:
        sc = self._stroke_hex if (self._stroke_hex and self._stroke_hex != "none") else "#0284c7"
        self.lbl_stroke_sw.setStyleSheet(f"background: {sc}; border: 1px solid #64748b; border-radius: 3px;")
        if self._fill_hex and self._fill_hex != "none":
            self.lbl_fill_sw.setStyleSheet(f"background: {self._fill_hex}; border: 1px solid #64748b; border-radius: 3px;")
        else:
            self.lbl_fill_sw.setStyleSheet("background: #ffffff; border: 1px dashed #94a3b8; border-radius: 3px;")

    def _pick_stroke_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._stroke_hex or "#0284c7"), self, "Pick Outline Color")
        if c.isValid():
            self._stroke_hex = c.name()
            self._update_swatches()
            self.color_apply_requested.emit(self._stroke_hex, self._fill_hex if self.chk_fill.isChecked() else "none")

    def _pick_fill_color(self) -> None:
        cur = self._fill_hex if (self._fill_hex and self._fill_hex != "none") else "#0f172a"
        c = QColorDialog.getColor(QColor(cur), self, "Pick Fill Color")
        if c.isValid():
            self._fill_hex = c.name()
            self._syncing = True
            self.chk_fill.setChecked(True)
            self._syncing = False
            self._update_swatches()
            self.color_apply_requested.emit(self._stroke_hex, self._fill_hex)

    def _on_fill_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        if checked and (not self._fill_hex or self._fill_hex == "none"):
            self._fill_hex = "#0f172a"
        self._update_swatches()
        self.color_apply_requested.emit(self._stroke_hex, self._fill_hex if checked else "none")

    def _apply_preset_color(self, stroke_hex: str, fill_hex: str) -> None:
        self._stroke_hex = stroke_hex
        self._fill_hex = fill_hex
        self._syncing = True
        self.chk_fill.setChecked(fill_hex != "none")
        self._syncing = False
        self._update_swatches()
        self.color_apply_requested.emit(stroke_hex, fill_hex)

    def _on_update_text_clicked(self) -> None:
        self.text_update_requested.emit(
            self.txt_edit_str.toPlainText(),
            self.combo_edit_font.currentFont().family(),
            float(self.spin_edit_txt_h.value()),
            bool(self.chk_edit_bold.isChecked()),
            bool(self.chk_edit_italic.isChecked()),
            str(self.combo_edit_align.currentData() or "center"),
            float(self.spin_edit_spacing.value()),
        )

    def _on_apply_tx(self) -> None:
        self.transform_apply_requested.emit(
            float(self.spin_cx.value()),
            float(self.spin_cy.value()),
            float(self.spin_w.value()),
            float(self.spin_h.value()),
            bool(self.chk_aspect.isChecked()),
            float(self.spin_rot.value()),
        )
        self.spin_rot.setValue(0.0)

    def set_node_edit_checked(self, active: bool) -> None:
        self.btn_node_edit.setChecked(bool(active))

    def refresh_from_selection(self) -> None:
        doc = self._get_doc()
        idxs = self._get_sel_idxs()
        if doc is None or not idxs:
            self.lbl_summary.setText("No 2D vector selected.\nClick or drag a box around any shape or text in 2D View.")
            self.grp_text_edit.setVisible(False)
            return
        sel = [doc.paths[i] for i in idxs if 0 <= i < len(doc.paths)]
        if not sel:
            return
        m = max(1e-4, float(getattr(doc, "mm_per_px", 1.0) or 1.0))
        x0, y0, x1, y1 = _combined_bbox_px(sel)
        w_mm = max(0.1, (x1 - x0) * m)
        h_mm = max(0.1, (y1 - y0) * m)
        cx_mm = 0.5 * (x0 + x1) * m
        cy_mm = 0.5 * (y0 + y1) * m
        n_contours = sum(len(getattr(p, "subpaths", ()) or ()) for p in sel)
        n_nodes = sum(len(getattr(sp, "segments", ()) or ()) for p in sel for sp in (getattr(p, "subpaths", ()) or ()))

        self._syncing = True
        self.spin_cx.setValue(round(cx_mm, 2))
        self.spin_cy.setValue(round(cy_mm, 2))
        self.spin_w.setValue(round(w_mm, 2))
        self.spin_h.setValue(round(h_mm, 2))
        self.spin_rot.setValue(0.0)
        first = sel[0]
        self._stroke_hex = first.stroke if (first.stroke and first.stroke != "none") else "#0284c7"
        self._fill_hex = first.fill if (first.fill and first.fill != "none") else "none"
        self.chk_fill.setChecked(self._fill_hex != "none")
        # Show Editable Text card automatically if a single Editable Text object is selected
        tmeta = getattr(first, "text_meta", None) if len(sel) == 1 else None
        if isinstance(tmeta, dict) and tmeta.get("text"):
            from PySide6.QtGui import QFont
            self.txt_edit_str.setPlainText(str(tmeta.get("text", "")))
            if tmeta.get("font_family"):
                self.combo_edit_font.setCurrentFont(QFont(str(tmeta["font_family"])))
            self.spin_edit_txt_h.setValue(float(tmeta.get("height_mm", h_mm) or h_mm))
            self.spin_edit_spacing.setValue(float(tmeta.get("letter_spacing_pct", 0.0) or 0.0))
            self.chk_edit_bold.setChecked(bool(tmeta.get("bold", False)))
            self.chk_edit_italic.setChecked(bool(tmeta.get("italic", False)))
            al_idx = self.combo_edit_align.findData(str(tmeta.get("align", "center") or "center"))
            if al_idx >= 0:
                self.combo_edit_align.setCurrentIndex(al_idx)
            self.grp_text_edit.setVisible(True)
        else:
            self.grp_text_edit.setVisible(False)
        self._syncing = False
        self._update_swatches()

        self.lbl_summary.setText(
            f"Selected: {len(sel)} vector(s) · {n_contours} contour(s) · {n_nodes} node(s)\n"
            f"Size: {w_mm:.1f} × {h_mm:.1f} mm · Center: ({cx_mm:.1f}, {cy_mm:.1f}) mm"
        )

