"""Searchable CNC Tool Database Dialog with Custom Geometry Diagram, Machine/Material Presets,
Exact mm <-> inch Unit Switching, Live Synced Stepover (mm & %), Calculated Chip Load Disclaimer,
and Dependent Operation `Needs Recalculation` Tracking.
"""
from __future__ import annotations

import copy
import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.two_sided_setup import (
    TOOL_TYPE_LABELS,
    ToolEntry,
    TwoSidedSetupSpec,
    mark_dependent_ops_needs_recalc,
)

MM_PER_INCH = 25.4


class ToolGeometryPreviewWidget(QWidget):
    """Original QPainter technical cutter geometry diagram with live dimension annotations."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(170, 210)
        self.setMaximumWidth(210)
        self._tool: ToolEntry | None = None
        self._units: str = "mm"

    def set_tool(self, tool: ToolEntry | None, units: str = "mm") -> None:
        self._tool = tool
        self._units = units
        self.update()

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#0f172a"))
        p.setPen(QPen(QColor("#334155"), 1))
        p.drawRoundedRect(1, 1, w - 2, h - 2, 6, 6)

        if self._tool is None:
            p.setPen(QColor("#94a3b8"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Select a tool")
            return

        t = self._tool
        tt = t.tool_type
        cx = w * 0.5
        top_y = 24.0
        shank_h = 46.0
        flute_y = top_y + shank_h
        tip_y = h - 48.0
        flute_h = max(40.0, tip_y - flute_y)
        shank_hw = 22.0
        cut_hw = 22.0 if tt not in ("tapered_ball_nose", "engraving") else 18.0

        # Shank (steel silver)
        p.setPen(QPen(QColor("#94a3b8"), 1.3))
        p.setBrush(QBrush(QColor("#475569")))
        p.drawRect(QRectF(cx - shank_hw, top_y, shank_hw * 2.0, shank_h))

        # Cutting body path by tool category
        path = QPainterPath()
        if tt == "flat_endmill":
            path.addRect(QRectF(cx - cut_hw, flute_y, cut_hw * 2.0, flute_h))
        elif tt == "ball_nose":
            r = cut_hw
            path.moveTo(cx - r, flute_y)
            path.lineTo(cx + r, flute_y)
            path.lineTo(cx + r, tip_y - r)
            path.arcTo(QRectF(cx - r, tip_y - 2 * r, 2 * r, 2 * r), 0, -180)
            path.closeSubpath()
        elif tt == "tapered_ball_nose":
            r_tip = 7.0
            path.moveTo(cx - shank_hw, flute_y)
            path.lineTo(cx + shank_hw, flute_y)
            path.lineTo(cx + r_tip, tip_y - r_tip)
            path.arcTo(QRectF(cx - r_tip, tip_y - 2 * r_tip, 2 * r_tip, 2 * r_tip), 0, -180)
            path.closeSubpath()
        elif tt == "v_bit":
            v_hw = 30.0
            cone_h = min(flute_h * 0.65, v_hw / max(0.25, math.tan(math.radians(max(15.0, min(140.0, t.v_angle_deg)) * 0.5))))
            shoulder_y = tip_y - cone_h
            path.moveTo(cx - shank_hw, flute_y)
            path.lineTo(cx + shank_hw, flute_y)
            path.lineTo(cx + v_hw, shoulder_y)
            path.lineTo(cx, tip_y)
            path.lineTo(cx - v_hw, shoulder_y)
            path.closeSubpath()
        elif tt == "engraving":
            flat_hw = 4.0
            path.moveTo(cx - shank_hw, flute_y)
            path.lineTo(cx + shank_hw, flute_y)
            path.lineTo(cx + flat_hw, tip_y)
            path.lineTo(cx - flat_hw, tip_y)
            path.closeSubpath()
        elif tt == "form_tool":
            # Decorative roundover / ogee silhouette
            wide_hw = 34.0
            path.moveTo(cx - shank_hw, flute_y)
            path.lineTo(cx + shank_hw, flute_y)
            path.lineTo(cx + wide_hw, flute_y + flute_h * 0.35)
            path.quadTo(cx + shank_hw * 0.7, tip_y - 4.0, cx + 8.0, tip_y)
            path.lineTo(cx - 8.0, tip_y)
            path.quadTo(cx - shank_hw * 0.7, tip_y - 4.0, cx - wide_hw, flute_y + flute_h * 0.35)
            path.closeSubpath()
        else:  # drill
            cone_h = 14.0
            path.moveTo(cx - cut_hw, flute_y)
            path.lineTo(cx + cut_hw, flute_y)
            path.lineTo(cx + cut_hw, tip_y - cone_h)
            path.lineTo(cx, tip_y)
            path.lineTo(cx - cut_hw, tip_y - cone_h)
            path.closeSubpath()

        p.setBrush(QBrush(QColor("#38bdf8")))
        p.setPen(QPen(QColor("#e0f2fe"), 1.5))
        p.drawPath(path)

        # Helical flute accents
        p.setPen(QPen(QColor("#0284c7"), 1.2, Qt.PenStyle.DashLine))
        for k in range(3):
            y0 = flute_y + 10.0 + k * (flute_h * 0.24)
            if y0 + 12.0 < tip_y:
                p.drawLine(QPointF(cx - cut_hw * 0.7, y0), QPointF(cx + cut_hw * 0.7, y0 + 14.0))

        # Dimension labels
        scale = 1.0 / MM_PER_INCH if self._units == "inch" else 1.0
        u_lbl = "in" if self._units == "inch" else "mm"
        p.setFont(QFont("Menlo", 8))
        p.setPen(QColor("#f8fafc"))
        d_txt = f"D = {t.diameter_mm * scale:.4f} {u_lbl}" if self._units == "inch" else f"D = {t.diameter_mm:.3f} mm"
        p.drawText(QRectF(4, h - 38, w - 8, 16), Qt.AlignmentFlag.AlignCenter, d_txt)

        if tt in ("v_bit", "engraving", "drill"):
            sub_txt = f"Angle = {t.v_angle_deg:.1f}° | {t.flute_count}F"
        elif tt in ("ball_nose", "tapered_ball_nose", "form_tool"):
            sub_txt = f"R = {t.tip_radius_mm * scale:.3f} {u_lbl} | {t.flute_count}F"
        else:
            sub_txt = f"Flute L = {t.flute_length_mm * scale:.2f} {u_lbl} | {t.flute_count}F"
        p.setPen(QColor("#93c5fd"))
        p.drawText(QRectF(4, h - 22, w - 8, 16), Qt.AlignmentFlag.AlignCenter, sub_txt)


class ToolDatabaseDialog(QDialog):
    """Full searchable Tool Database Dialog supporting 7 categories, CRUD, Machine/Material presets,
    exact mm <-> inch unit switching, live stepover sync, calculated chip load, and Needs Recalc marking.
    """

    def __init__(self, setup: TwoSidedSetupSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CNC Tool Database")
        self.resize(980, 640)
        self._setup_ref = setup
        # Work on deep copy until Apply/OK so Cancel leaves project untouched
        self._tools: list[ToolEntry] = [ToolEntry.from_dict(t.to_dict()) for t in setup.tool_library]
        self._edited_tool_ids: set[str] = set()
        self._active_tool: ToolEntry | None = None
        self._display_units: str = "mm"  # Default metric mm & mm/min
        self._syncing = False
        self._affected_op_ids: list[str] = []

        self._build_ui()
        self._rebuild_tree()
        if self._tools:
            self._select_tool_by_id(self._tools[0].tool_id)

    @property
    def edited_tool_ids(self) -> set[str]:
        return set(self._edited_tool_ids)

    @property
    def affected_op_ids(self) -> list[str]:
        return list(self._affected_op_ids)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Top Machine & Material Preset Bar
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel("Machine:"))
        self.machine_edit = QLineEdit(self._setup_ref.machine.name)
        self.machine_edit.setMinimumWidth(210)
        top_bar.addWidget(self.machine_edit)

        top_bar.addWidget(QLabel("Material Preset:"))
        self.material_combo = QComboBox()
        for mp in self._setup_ref.material_presets:
            self.material_combo.addItem(str(mp.get("name", "Wood")), mp)
        idx_m = self.material_combo.findText(self._setup_ref.active_material_name)
        if idx_m >= 0:
            self.material_combo.setCurrentIndex(idx_m)
        self.material_combo.setEditable(True)
        top_bar.addWidget(self.material_combo)

        top_bar.addStretch(1)
        top_bar.addWidget(QLabel("Display Units:"))
        self.units_combo = QComboBox()
        self.units_combo.addItem("Metric (mm, mm/min)", "mm")
        self.units_combo.addItem("Imperial (inches, in/min)", "inch")
        self.units_combo.currentIndexChanged.connect(self._on_units_changed)
        top_bar.addWidget(self.units_combo)
        root.addLayout(top_bar)

        # Main Splitter: Left Search + Tree | Right Editor + Diagram
        split = QSplitter(Qt.Orientation.Horizontal)

        left_w = QWidget()
        left_l = QVBoxLayout(left_w)
        left_l.setContentsMargins(0, 0, 0, 0)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search tools by name, category, diameter, or notes...")
        self.search_edit.textChanged.connect(self._rebuild_tree)
        left_l.addWidget(self.search_edit)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Tool Library (7 Categories)", "ID"])
        self.tree.setColumnWidth(0, 260)
        self.tree.currentItemChanged.connect(self._on_tree_selection_changed)
        left_l.addWidget(self.tree, 1)

        crud_row = QHBoxLayout()
        self.btn_add = QPushButton("+ Add")
        self.btn_dup = QPushButton("Duplicate")
        self.btn_del = QPushButton("Remove")
        self.btn_add.clicked.connect(self._on_add_tool)
        self.btn_dup.clicked.connect(self._on_duplicate_tool)
        self.btn_del.clicked.connect(self._on_remove_tool)
        crud_row.addWidget(self.btn_add)
        crud_row.addWidget(self.btn_dup)
        crud_row.addWidget(self.btn_del)
        left_l.addLayout(crud_row)
        split.addWidget(left_w)

        # Right Pane: Details + Geometry Diagram
        right_w = QWidget()
        right_l = QVBoxLayout(right_w)
        right_l.setContentsMargins(6, 0, 0, 0)

        head_row = QHBoxLayout()
        form_top = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.textEdited.connect(self._on_editor_changed)
        form_top.addRow("Tool Name:", self.name_edit)

        self.type_combo = QComboBox()
        for k, lbl in TOOL_TYPE_LABELS.items():
            self.type_combo.addItem(lbl, k)
        self.type_combo.currentIndexChanged.connect(self._on_editor_changed)
        form_top.addRow("Tool Category:", self.type_combo)

        self.tool_num_spin = QSpinBox()
        self.tool_num_spin.setRange(1, 99)
        self.tool_num_spin.valueChanged.connect(self._on_editor_changed)
        form_top.addRow("Tool Number (T#):", self.tool_num_spin)

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setMaximumHeight(56)
        self.notes_edit.textChanged.connect(self._on_editor_changed)
        form_top.addRow("Notes:", self.notes_edit)
        head_row.addLayout(form_top, 1)

        self.geom_preview = ToolGeometryPreviewWidget()
        head_row.addWidget(self.geom_preview)
        right_l.addLayout(head_row)

        # Geometry Group
        geom_box = QGroupBox("Geometry")
        geom_f = QFormLayout(geom_box)
        self.dia_spin = QDoubleSpinBox()
        self.dia_spin.setRange(0.01, 200.0)
        self.dia_spin.setDecimals(4)
        self.dia_spin.valueChanged.connect(self._on_dia_or_pct_changed)
        geom_f.addRow("Diameter (D):", self.dia_spin)

        self.tip_rad_spin = QDoubleSpinBox()
        self.tip_rad_spin.setRange(0.0, 100.0)
        self.tip_rad_spin.setDecimals(4)
        self.tip_rad_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Tip Radius (R):", self.tip_rad_spin)

        self.angle_spin = QDoubleSpinBox()
        self.angle_spin.setRange(5.0, 160.0)
        self.angle_spin.setDecimals(1)
        self.angle_spin.setSuffix(" deg")
        self.angle_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Included Angle:", self.angle_spin)

        self.flutes_spin = QSpinBox()
        self.flutes_spin.setRange(1, 8)
        self.flutes_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Flute Count:", self.flutes_spin)

        self.flute_len_spin = QDoubleSpinBox()
        self.flute_len_spin.setRange(0.5, 250.0)
        self.flute_len_spin.setDecimals(3)
        self.flute_len_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Cutting / Flute Length:", self.flute_len_spin)

        self.reach_spin = QDoubleSpinBox()
        self.reach_spin.setRange(0.05, 300.0)
        self.reach_spin.setDecimals(3)
        self.reach_spin.setToolTip("Physical stick-out exposed below the collet nut (must exceed max cut depth).")
        self.reach_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Stick-out / Reach:", self.reach_spin)

        self.holder_dia_spin = QDoubleSpinBox()
        self.holder_dia_spin.setRange(0.1, 120.0)
        self.holder_dia_spin.setDecimals(3)
        self.holder_dia_spin.setToolTip("Collet nut / tool holder outer diameter for 3D wall collision checking.")
        self.holder_dia_spin.valueChanged.connect(self._on_editor_changed)
        geom_f.addRow("Collet / Holder Ø:", self.holder_dia_spin)
        right_l.addWidget(geom_box)

        # Cutting Parameters & Feeds/Speeds
        cut_box = QGroupBox("Cutting Parameters && Feeds / Speeds")
        cut_f = QFormLayout(cut_box)
        self.pass_depth_spin = QDoubleSpinBox()
        self.pass_depth_spin.setRange(0.01, 100.0)
        self.pass_depth_spin.setDecimals(4)
        self.pass_depth_spin.valueChanged.connect(self._on_editor_changed)
        cut_f.addRow("Pass Depth:", self.pass_depth_spin)

        so_row = QHBoxLayout()
        self.stepover_dist_spin = QDoubleSpinBox()
        self.stepover_dist_spin.setRange(0.001, 200.0)
        self.stepover_dist_spin.setDecimals(4)
        self.stepover_dist_spin.valueChanged.connect(self._on_stepover_dist_changed)
        self.stepover_pct_spin = QDoubleSpinBox()
        self.stepover_pct_spin.setRange(1.0, 100.0)
        self.stepover_pct_spin.setDecimals(2)
        self.stepover_pct_spin.setSuffix(" %")
        self.stepover_pct_spin.valueChanged.connect(self._on_dia_or_pct_changed)
        so_row.addWidget(self.stepover_dist_spin)
        so_row.addWidget(self.stepover_pct_spin)
        cut_f.addRow("Stepover (Dist / %):", so_row)

        self.rpm_spin = QSpinBox()
        self.rpm_spin.setRange(1000, 36000)
        self.rpm_spin.setSingleStep(500)
        self.rpm_spin.setSuffix(" RPM")
        self.rpm_spin.valueChanged.connect(self._on_editor_changed)
        cut_f.addRow("Spindle Speed:", self.rpm_spin)

        self.feed_spin = QDoubleSpinBox()
        self.feed_spin.setRange(1.0, 20000.0)
        self.feed_spin.setDecimals(2)
        self.feed_spin.valueChanged.connect(self._on_editor_changed)
        cut_f.addRow("Feed Rate:", self.feed_spin)

        self.plunge_spin = QDoubleSpinBox()
        self.plunge_spin.setRange(1.0, 10000.0)
        self.plunge_spin.setDecimals(2)
        self.plunge_spin.valueChanged.connect(self._on_editor_changed)
        cut_f.addRow("Plunge Rate:", self.plunge_spin)

        self.chipload_lbl = QLabel("0.0000 mm/tooth — Calculated (not an approved cutting setting)")
        self.chipload_lbl.setStyleSheet("color:#b45309; font-weight:700;")
        cut_f.addRow("Chip Load:", self.chipload_lbl)
        right_l.addWidget(cut_box)

        self.dep_status_lbl = QLabel(
            "Editing a tool marks dependent toolpath operations 'Needs Recalculation' "
            "without modifying earlier exported job snapshots."
        )
        self.dep_status_lbl.setWordWrap(True)
        self.dep_status_lbl.setStyleSheet("color:#94a3b8; font-size:11px;")
        right_l.addWidget(self.dep_status_lbl)

        split.addWidget(right_w)
        split.setSizes([350, 610])
        root.addWidget(split, 1)

        # Dialog Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_apply = QPushButton("Apply")
        self.btn_ok = QPushButton("OK")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_apply.clicked.connect(self._apply_changes)
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_apply)
        btn_row.addWidget(self.btn_ok)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

    def _unit_scale(self) -> float:
        return (1.0 / MM_PER_INCH) if self._display_units == "inch" else 1.0

    def _rebuild_tree(self) -> None:
        q = self.search_edit.text().strip().lower()
        cur_id = self._active_tool.tool_id if self._active_tool else None
        self.tree.blockSignals(True)
        self.tree.clear()
        cat_nodes: dict[str, QTreeWidgetItem] = {}
        for k, lbl in TOOL_TYPE_LABELS.items():
            node = QTreeWidgetItem([lbl, ""])
            node.setFlags(node.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            cat_nodes[k] = node
            self.tree.addTopLevelItem(node)

        for t in self._tools:
            hay = f"{t.tool_id} {t.name} {t.tool_type} {TOOL_TYPE_LABELS.get(t.tool_type, '')} {t.diameter_mm} {t.notes}".lower()
            if q and q not in hay:
                continue
            parent = cat_nodes.get(t.tool_type) or next(iter(cat_nodes.values()))
            item = QTreeWidgetItem([t.name, t.tool_id])
            item.setData(0, Qt.ItemDataRole.UserRole, t.tool_id)
            parent.addChild(item)
            if cur_id and t.tool_id == cur_id:
                self.tree.setCurrentItem(item)

        for node in cat_nodes.values():
            node.setExpanded(True)
            if q and node.childCount() == 0:
                node.setHidden(True)
        self.tree.blockSignals(False)

    def _select_tool_by_id(self, tool_id: str) -> None:
        for i in range(self.tree.topLevelItemCount()):
            cat = self.tree.topLevelItem(i)
            for j in range(cat.childCount()):
                ch = cat.child(j)
                if ch.data(0, Qt.ItemDataRole.UserRole) == tool_id:
                    self.tree.setCurrentItem(ch)
                    self._load_tool_into_editor(tool_id)
                    return

    def _find_tool(self, tool_id: str) -> ToolEntry | None:
        for t in self._tools:
            if t.tool_id == tool_id:
                return t
        return None

    def _on_tree_selection_changed(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        if current is None:
            return
        tid = current.data(0, Qt.ItemDataRole.UserRole)
        if tid:
            self._load_tool_into_editor(str(tid))

    def _load_tool_into_editor(self, tool_id: str) -> None:
        t = self._find_tool(tool_id)
        if t is None:
            return
        self._active_tool = t
        self._syncing = True
        try:
            sc = self._unit_scale()
            u_dist = " in" if self._display_units == "inch" else " mm"
            u_feed = " in/min" if self._display_units == "inch" else " mm/min"
            for sp in (
                self.dia_spin,
                self.tip_rad_spin,
                self.flute_len_spin,
                self.reach_spin,
                self.holder_dia_spin,
                self.pass_depth_spin,
                self.stepover_dist_spin,
            ):
                sp.setSuffix(u_dist)
            self.feed_spin.setSuffix(u_feed)
            self.plunge_spin.setSuffix(u_feed)

            self.name_edit.setText(t.name)
            idx_t = self.type_combo.findData(t.tool_type)
            if idx_t >= 0:
                self.type_combo.setCurrentIndex(idx_t)
            self.tool_num_spin.setValue(int(t.tool_number))
            self.notes_edit.setPlainText(t.notes)
            self.dia_spin.setValue(float(t.diameter_mm) * sc)
            self.tip_rad_spin.setValue(float(t.tip_radius_mm) * sc)
            self.angle_spin.setValue(float(t.v_angle_deg))
            self.flutes_spin.setValue(int(t.flute_count))
            self.flute_len_spin.setValue(float(t.flute_length_mm) * sc)
            self.reach_spin.setValue(float(t.overall_reach_mm) * sc)
            self.holder_dia_spin.setValue(float(t.holder_diameter_mm) * sc)
            self.pass_depth_spin.setValue(float(t.pass_depth_mm) * sc)
            self.stepover_pct_spin.setValue(float(t.stepover_pct))
            self.stepover_dist_spin.setValue(float(t.stepover_mm) * sc)
            self.rpm_spin.setValue(int(t.spindle_rpm))
            self.feed_spin.setValue(float(t.feed_rate_mm_min) * sc)
            self.plunge_spin.setValue(float(t.plunge_rate_mm_min) * sc)
            self._refresh_chipload_and_preview()
        finally:
            self._syncing = False

    def _on_units_changed(self) -> None:
        self._display_units = str(self.units_combo.currentData() or "mm")
        if self._active_tool is not None:
            # Reload display values from exact underlying mm fields (zero drift!)
            self._load_tool_into_editor(self._active_tool.tool_id)

    def set_display_units(self, units: str) -> None:
        """Programmatic unit switch (`mm` or `inch`) that preserves physical mm tool geometry exactly."""
        idx = self.units_combo.findData("inch" if units == "inch" else "mm")
        if idx >= 0:
            self.units_combo.setCurrentIndex(idx)

    def _on_dia_or_pct_changed(self) -> None:
        if self._syncing or self._active_tool is None:
            return
        self._syncing = True
        try:
            d_disp = float(self.dia_spin.value())
            pct = float(self.stepover_pct_spin.value())
            self.stepover_dist_spin.setValue(max(0.001, d_disp * pct / 100.0))
        finally:
            self._syncing = False
        self._on_editor_changed()

    def _on_stepover_dist_changed(self) -> None:
        if self._syncing or self._active_tool is None:
            return
        self._syncing = True
        try:
            d_disp = max(1e-4, float(self.dia_spin.value()))
            dist_disp = float(self.stepover_dist_spin.value())
            self.stepover_pct_spin.setValue(max(1.0, min(100.0, (dist_disp / d_disp) * 100.0)))
        finally:
            self._syncing = False
        self._on_editor_changed()

    def _on_editor_changed(self) -> None:
        if self._syncing or self._active_tool is None:
            return
        t = self._active_tool
        inv_sc = MM_PER_INCH if self._display_units == "inch" else 1.0
        old_type = t.tool_type
        old_name = t.name

        t.name = self.name_edit.text().strip() or t.name
        t.tool_type = str(self.type_combo.currentData() or "flat_endmill")  # type: ignore[assignment]
        t.tool_number = int(self.tool_num_spin.value())
        t.notes = self.notes_edit.toPlainText().strip()
        t.diameter_mm = round(float(self.dia_spin.value()) * inv_sc, 6)
        t.tip_radius_mm = round(float(self.tip_rad_spin.value()) * inv_sc, 6)
        t.v_angle_deg = round(float(self.angle_spin.value()), 2)
        t.flute_count = int(self.flutes_spin.value())
        t.flute_length_mm = round(float(self.flute_len_spin.value()) * inv_sc, 4)
        t.overall_reach_mm = round(float(self.reach_spin.value()) * inv_sc, 3)
        t.holder_diameter_mm = round(float(self.holder_dia_spin.value()) * inv_sc, 3)
        t.pass_depth_mm = round(float(self.pass_depth_spin.value()) * inv_sc, 5)
        t.stepover_pct = round(float(self.stepover_pct_spin.value()), 3)
        t.spindle_rpm = int(self.rpm_spin.value())
        t.feed_rate_mm_min = round(float(self.feed_spin.value()) * inv_sc, 3)
        t.plunge_rate_mm_min = round(float(self.plunge_spin.value()) * inv_sc, 3)
        t.machine_name = self.machine_edit.text().strip() or t.machine_name
        t.material_name = self.material_combo.currentText().strip() or t.material_name

        self._edited_tool_ids.add(t.tool_id)
        if old_type != t.tool_type or old_name != t.name:
            self._rebuild_tree()
        self._refresh_chipload_and_preview()

    def _refresh_chipload_and_preview(self) -> None:
        t = self._active_tool
        if t is None:
            return
        cl_mm = t.chip_load_mm_per_tooth
        if self._display_units == "inch":
            self.chipload_lbl.setText(
                f"{cl_mm / MM_PER_INCH:.5f} in/tooth — Calculated (not an approved cutting setting)"
            )
        else:
            self.chipload_lbl.setText(
                f"{cl_mm:.4f} mm/tooth — Calculated (not an approved cutting setting)"
            )
        self.geom_preview.set_tool(t, self._display_units)

    def _next_tool_id_and_num(self) -> tuple[str, int]:
        nums = [int(t.tool_number) for t in self._tools]
        nxt = max(nums, default=0) + 1
        existing = {t.tool_id for t in self._tools}
        while f"T{nxt}" in existing:
            nxt += 1
        return f"T{nxt}", nxt

    def _on_add_tool(self) -> None:
        tid, tnum = self._next_tool_id_and_num()
        new_t = ToolEntry(
            tool_id=tid,
            name=f"New 6.0mm Endmill ({tid})",
            tool_type="flat_endmill",
            diameter_mm=6.0,
            flute_count=2,
            tool_number=tnum,
            machine_name=self.machine_edit.text().strip() or self._setup_ref.machine.name,
            material_name=self.material_combo.currentText().strip() or self._setup_ref.active_material_name,
        )
        self._tools.append(new_t)
        self._rebuild_tree()
        self._select_tool_by_id(tid)

    def _on_duplicate_tool(self) -> None:
        if self._active_tool is None:
            return
        tid, tnum = self._next_tool_id_and_num()
        dup = ToolEntry.from_dict(copy.deepcopy(self._active_tool.to_dict()))
        dup.tool_id = tid
        dup.tool_number = tnum
        dup.name = f"{dup.name} (Copy)"
        self._tools.append(dup)
        self._rebuild_tree()
        self._select_tool_by_id(tid)

    def _on_remove_tool(self) -> None:
        if self._active_tool is None or len(self._tools) <= 1:
            return
        tid = self._active_tool.tool_id
        self._tools = [t for t in self._tools if t.tool_id != tid]
        self._active_tool = self._tools[0] if self._tools else None
        self._rebuild_tree()
        if self._active_tool:
            self._select_tool_by_id(self._active_tool.tool_id)

    def _apply_changes(self) -> None:
        self._setup_ref.tool_library = [ToolEntry.from_dict(t.to_dict()) for t in self._tools]
        self._setup_ref.machine.name = self.machine_edit.text().strip() or self._setup_ref.machine.name
        self._setup_ref.active_material_name = self.material_combo.currentText().strip() or self._setup_ref.active_material_name
        affected: list[str] = []
        for tid in self._edited_tool_ids:
            affected.extend(mark_dependent_ops_needs_recalc(self._setup_ref, tid))
        self._affected_op_ids = list(dict.fromkeys(affected))
        if self._affected_op_ids:
            self.dep_status_lbl.setText(
                f"Applied: {len(self._affected_op_ids)} dependent operation(s) marked 'Needs Recalculation' "
                f"(exported job snapshots preserved)."
            )
            self.dep_status_lbl.setStyleSheet("color:#fbbf24; font-size:11px; font-weight:600;")

    def _on_ok(self) -> None:
        self._apply_changes()
        self.accept()
