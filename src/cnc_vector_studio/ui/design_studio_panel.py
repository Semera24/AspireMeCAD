"""Icon-Driven Design Studio Panel (Left Dock) — Only Working Tools + Inline Tool Settings + Selection Info.

Groups:
1. Create Vectors (Circle, Ellipse, Rectangle, Rounded Rect, Diamond, Slot) -> opens real inline settings form
2. Edit & Transform (Node Edit, Sculpt/Bend, Fit to Canvas, Trace Image, Review Trace)
3. 3D Modeling (Create 3D Round Shape, Local 3D Sculpt, Depth Map Studio, Two-Sided Setup)
4. Live Selected Geometry Card (shows Layer, Center X/Y, Width/Height in mm)
"""
from __future__ import annotations

import uuid
from typing import Any, Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.domain.models import PathRecord
from cnc_vector_studio.geometry.path_edit import (
    generate_clean_circle,
    generate_clean_diamond,
    generate_clean_ellipse,
    generate_clean_rectangle,
    generate_clean_rounded_rectangle,
    generate_clean_slot,
    rebuild_path_record,
    subpath_bbox,
)
from cnc_vector_studio.ui.studio_icons import make_studio_icon


class DesignStudioPanel(QWidget):
    """Compact icon-grid Design workspace panel with inline tool settings and live selection info."""

    vector_created = Signal(int)      # new path index
    action_triggered = Signal(str)    # "node_edit" | "sculpt_2d" | "fit_canvas" | "trace" | "review" | "round_shape" | "sculpt_3d" | "depth_map" | "setup"

    def __init__(
        self,
        get_doc_cb: Callable[[], Any],
        get_active_layer_id_cb: Callable[[], str],
        is_layer_locked_cb: Callable[[str], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_doc = get_doc_cb
        self._get_active_layer_id = get_active_layer_id_cb
        self._is_layer_locked = is_layer_locked_cb
        self._active_create_kind: str = ""
        self._tool_buttons: dict[str, QToolButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 4, 6, 6)
        lay.setSpacing(7)

        # Hover / Active tool label strip
        self.lbl_active_tool = QLabel("Pick a tool below")
        self.lbl_active_tool.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #0369a1; padding: 2px 4px;"
        )
        lay.addWidget(self.lbl_active_tool)

        def _make_icon_btn(key: str, icon_kind: str, tip: str, slot: Callable[[], None]) -> QToolButton:
            b = QToolButton()
            b.setIcon(make_studio_icon(icon_kind, 26))
            b.setIconSize(QSize(26, 26))
            b.setFixedSize(40, 38)
            b.setToolTip(tip)
            b.setStatusTip(tip)
            b.setStyleSheet(
                "QToolButton { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 3px; }"
                "QToolButton:hover { background: #e0f2fe; border: 1px solid #38bdf8; }"
                "QToolButton:checked { background: #dbeafe; border: 2px solid #0284c7; }"
            )
            b.clicked.connect(slot)
            self._tool_buttons[key] = b
            return b

        # 1. Draw Shapes Icon Grid (6 working shape generators)
        grp_cv = QGroupBox("Draw Shapes")
        g_cv = QGridLayout(grp_cv)
        g_cv.setContentsMargins(6, 8, 6, 6)
        g_cv.setSpacing(5)
        cv_specs = [
            ("vec_circle", "vec_circle", "Draw Circle (mm)"),
            ("vec_ellipse", "vec_ellipse", "Draw Ellipse (mm)"),
            ("vec_rect", "vec_rect", "Draw Rectangle (mm)"),
            ("vec_round_rect", "vec_round_rect", "Draw Rounded Rectangle (mm)"),
            ("vec_diamond", "vec_diamond", "Draw Diamond (mm)"),
            ("vec_slot", "vec_slot", "Draw Slot (mm)"),
            ("vec_star", "vec_diamond", "Draw Star (custom points & inner %)"),
            ("vec_polygon", "vec_rect", "Draw Regular Polygon (3–12 sides)"),
        ]
        for i, (k, ik, tip) in enumerate(cv_specs):
            btn = _make_icon_btn(k, ik, tip, lambda _=False, kind=k, t=tip: self.open_vector_tool(kind, t))
            btn.setCheckable(True)
            g_cv.addWidget(btn, i // 4, i % 4)
        lay.addWidget(grp_cv)

        # Inline Create Vector Settings Panel (appears when any Create Vector icon is clicked!)
        self.grp_vec_settings = QGroupBox("Create Vector Settings")
        vs_l = QVBoxLayout(self.grp_vec_settings)
        vs_l.setContentsMargins(6, 8, 6, 6)
        vs_l.setSpacing(4)
        vf = QFormLayout()
        vf.setSpacing(3)
        self.spin_cx = QDoubleSpinBox()
        self.spin_cx.setRange(-2000, 4000)
        self.spin_cx.setSuffix(" mm")
        self.spin_cy = QDoubleSpinBox()
        self.spin_cy.setRange(-2000, 4000)
        self.spin_cy.setSuffix(" mm")
        self.spin_w = QDoubleSpinBox()
        self.spin_w.setRange(1.0, 3000.0)
        self.spin_w.setValue(60.0)
        self.spin_w.setSuffix(" mm")
        self.spin_h = QDoubleSpinBox()
        self.spin_h.setRange(1.0, 3000.0)
        self.spin_h.setValue(40.0)
        self.spin_h.setSuffix(" mm")
        self.spin_rad = QDoubleSpinBox()
        self.spin_rad.setRange(1.0, 1500.0)
        self.spin_rad.setValue(25.0)
        self.spin_rad.setSuffix(" mm")
        self.spin_sides = QSpinBox()
        self.spin_sides.setRange(3, 24)
        self.spin_sides.setValue(6)
        self.spin_inner_pct = QDoubleSpinBox()
        self.spin_inner_pct.setRange(15.0, 90.0)
        self.spin_inner_pct.setValue(42.0)
        self.spin_inner_pct.setSuffix(" %")
        self.combo_rect_corner = QComboBox()
        self.combo_rect_corner.addItem("Square Corners", "square")
        self.combo_rect_corner.addItem("Radius External (Rounded)", "external")
        self.combo_rect_corner.addItem("Radius Internal (Scalloped)", "internal")
        vf.addRow("Center X:", self.spin_cx)
        vf.addRow("Center Y:", self.spin_cy)
        vf.addRow("Width:", self.spin_w)
        vf.addRow("Height:", self.spin_h)
        vf.addRow("Radius:", self.spin_rad)
        vf.addRow("Corner Style:", self.combo_rect_corner)
        vf.addRow("Points/Sides:", self.spin_sides)
        vf.addRow("Star Inner:", self.spin_inner_pct)
        vs_l.addLayout(vf)

        self.lbl_vec_target_layer = QLabel("Target Layer: Active 2D Layer")
        self.lbl_vec_target_layer.setStyleSheet("font-size: 10px; color: #475569;")
        vs_l.addWidget(self.lbl_vec_target_layer)

        vb_row = QHBoxLayout()
        self.btn_create_vec = QPushButton("Create")
        self.btn_create_vec.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:4px;")
        self.btn_create_vec.clicked.connect(self._on_create_vector_clicked)
        self.btn_close_vec = QPushButton("Close")
        self.btn_close_vec.clicked.connect(self._close_vector_tool)
        vb_row.addWidget(self.btn_create_vec)
        vb_row.addWidget(self.btn_close_vec)
        vs_l.addLayout(vb_row)
        self.grp_vec_settings.setVisible(False)
        lay.addWidget(self.grp_vec_settings)

        # 2. Edit Shapes Icon Grid (5 working tools)
        grp_ed = QGroupBox("Edit Shapes")
        g_ed = QGridLayout(grp_ed)
        g_ed.setContentsMargins(6, 8, 6, 6)
        g_ed.setSpacing(5)
        ed_specs = [
            ("node_edit", "edit_nodes", "Edit Curve Points"),
            ("sculpt_2d", "edit_sculpt", "Bend or Smooth Shapes"),
            ("fit_canvas", "edit_fit_canvas", "Fit Artwork to Wood Size"),
            ("trace", "edit_trace", "Trace Photo into Lines"),
            ("review", "edit_review", "Check Holes & Cutouts"),
        ]
        for i, (act, ik, tip) in enumerate(ed_specs):
            btn = _make_icon_btn(act, ik, tip, lambda _=False, a=act, t=tip: self._emit_action(a, t))
            g_ed.addWidget(btn, i // 4, i % 4)
        lay.addWidget(grp_ed)

        # 2b. Vector CAD Tools (Aspire-style Offset, Booleans, Validator)
        grp_cad = QGroupBox("Vector CAD Tools")
        cad_v = QVBoxLayout(grp_cad)
        cad_v.setContentsMargins(6, 8, 6, 6)
        cad_v.setSpacing(4)
        cad_grid = QGridLayout()
        cad_grid.setSpacing(4)
        cad_specs = [
            ("cad_polyline", "Polyline", "Interactive Draw Polyline: click points on 2D canvas, double-click or press Enter/Right-Click to finish (click start point to close)."),
            ("cad_arc3", "3-Pt Arc", "Interactive Draw 3-Point Arc: click Start, Through-Point, and End on the 2D canvas."),
            ("cad_trim", "Scissors Trim", "Interactive Scissors Trim: click any overlapping vector span to trim it cleanly & auto-join."),
            ("cad_calibrate", "Calibrate Img", "2-Point Reference Photo Calibration: click 2 points on your photo and enter the exact real-world mm distance."),
            ("cad_offset", "Offset…", "Create an outward (+mm) or inward (−mm) offset curve from the selected vector(s)."),
            ("cad_text", "Text…", "Create closed CNC vector text/inscriptions (multi-line, italic, aligned, Latin & Ethiopic/Ge'ez)."),
            ("cad_weld", "Weld", "Combine 2+ overlapping closed vectors into one outer silhouette (Union)."),
            ("cad_subtract", "Subtract", "Cut the 2nd+ selected vectors out of the 1st selected vector (A − B)."),
            ("cad_intersect", "Intersect", "Keep only the overlapping area shared by 2+ selected vectors (A ∩ B)."),
            ("cad_array", "Array…", "Duplicate selected vector(s) in a Linear Grid (rows × cols) or Circular Array around a center."),
            ("cad_mirror_h", "Mirror H", "Mirror selected vector(s) horizontally (left ↔ right)."),
            ("cad_mirror_v", "Mirror V", "Mirror selected vector(s) vertically (top ↕ bottom)."),
            ("cad_nest", "Nest…", "True-Shape Nesting: pack multiple 2D parts tightly onto the sheet with tool clearance."),
            ("cad_validate", "Validate", "Check all vectors for open contours, zero-length spans, tiny fragments, and duplicates."),
        ]
        for idx, (act, label, tip) in enumerate(cad_specs):
            pb = QPushButton(label)
            pb.setToolTip(tip)
            pb.setStatusTip(tip)
            pb.setStyleSheet(
                "QPushButton { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; "
                "padding: 3px 6px; font-size: 11px; font-weight: 600; color: #0f172a; }"
                "QPushButton:hover { background: #e0f2fe; border-color: #38bdf8; }"
            )
            pb.clicked.connect(lambda _=False, a=act, t=tip: self._emit_action(a, t))
            setattr(self, f"btn_{act}", pb)
            cad_grid.addWidget(pb, idx // 2, idx % 2)
        cad_v.addLayout(cad_grid)
        self.lbl_cad_status = QLabel("Select 1 shape for Offset/Size/Fillet, or Shift-click 2+ for Weld/Align.")
        self.lbl_cad_status.setWordWrap(True)
        self.lbl_cad_status.setStyleSheet("font-size: 10px; color: #475569;")
        cad_v.addWidget(self.lbl_cad_status)
        lay.addWidget(grp_cad)

        # 2c. Transform & Align Objects (Aspire-style Set Size, Fillets, Group/Ungroup, F9 Center & Align)
        grp_tx = QGroupBox("Transform && Align")
        tx_v = QVBoxLayout(grp_tx)
        tx_v.setContentsMargins(6, 8, 6, 6)
        tx_v.setSpacing(4)
        tx_grid = QGridLayout()
        tx_grid.setSpacing(4)
        tx_specs = [
            ("cad_set_size", "Set Size…", "Resize selected vector(s) to exact Width × Height (mm) with optional Aspect Lock."),
            ("cad_color", "Color…", "Change the Stroke and Fill color of selected vector(s) or text."),
            ("cad_fillet", "Fillet…", "Apply Round, Dog-Bone, or T-Bone corner fillets (mm) to selected vector(s)."),
            ("cad_duplicate", "Duplicate", "Duplicate selected vector(s) (Cmd/Ctrl+D)."),
            ("cad_group", "Group (G)", "Group 2+ selected vectors together so they move and resize as one."),
            ("cad_ungroup", "Ungroup (U)", "Ungroup selected vector group back into individual vectors."),
            ("cad_align_center_job", "Center (F9)", "Center selected vector(s) horizontally & vertically in the Job Canvas (F9)."),
            ("project_info", "Project Info…", "All-in-one editable Project Info & Dimensions: Board/Stock, Canvas, Cross Outer & Inner Holes."),
        ]
        for idx, (act, label, tip) in enumerate(tx_specs):
            pb = QPushButton(label)
            pb.setToolTip(tip)
            pb.setStyleSheet(
                "QPushButton { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; "
                "padding: 3px 5px; font-size: 10px; font-weight: 600; color: #0f172a; }"
                "QPushButton:hover { background: #e0f2fe; border-color: #38bdf8; }"
            )
            pb.clicked.connect(lambda _=False, a=act, t=tip: self._emit_action(a, t))
            setattr(self, f"btn_{act}", pb)
            tx_grid.addWidget(pb, idx // 2, idx % 2)
        tx_v.addLayout(tx_grid)

        al_row = QHBoxLayout()
        al_row.setSpacing(3)
        for act, lbl, tip in [
            ("cad_align_left", "L", "Align Left edges"),
            ("cad_align_center_h", "CH", "Align Center Horizontally"),
            ("cad_align_right", "R", "Align Right edges"),
            ("cad_align_top", "T", "Align Top edges"),
            ("cad_align_center_v", "CV", "Align Center Vertically"),
            ("cad_align_bottom", "B", "Align Bottom edges"),
        ]:
            ab = QPushButton(lbl)
            ab.setToolTip(tip)
            ab.setMinimumWidth(0)
            ab.setStyleSheet(
                "QPushButton { background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 3px; "
                "padding: 2px 3px; font-size: 10px; font-weight: 700; color: #0f172a; }"
                "QPushButton:hover { background: #dbeafe; border-color: #0284c7; }"
            )
            ab.clicked.connect(lambda _=False, a=act, t=tip: self._emit_action(a, t))
            setattr(self, f"btn_{act}", ab)
            al_row.addWidget(ab, 1)
        tx_v.addLayout(al_row)
        lay.addWidget(grp_tx)

        # 3. 3D Shapes Icon Grid (3 dedicated 3D modeling tools — Setup stays in Top Bar)
        grp_3d = QGroupBox("3D Shapes")
        v_3d = QVBoxLayout(grp_3d)
        v_3d.setContentsMargins(6, 8, 6, 6)
        v_3d.setSpacing(6)
        g_3d = QGridLayout()
        g_3d.setContentsMargins(0, 0, 0, 0)
        g_3d.setSpacing(5)
        m3_specs = [
            ("round_shape", "mod_round_shape", "Create 3D Dome or Bevel"),
            ("sculpt_3d", "mod_3d_sculpt", "Sculpt 3D Surface"),
            ("depth_map", "mod_depth_map", "3D Relief Depth Controls"),
        ]
        for i, (act, ik, tip) in enumerate(m3_specs):
            btn = _make_icon_btn(act, ik, tip, lambda _=False, a=act, t=tip: self._emit_action(a, t))
            g_3d.addWidget(btn, i // 4, i % 4)
        v_3d.addLayout(g_3d)
        btn_clipart_sb = QPushButton("Clipart / Height Maps…")
        btn_clipart_sb.setToolTip("Browse & import 16-bit PNG/TIFF relief height maps and 3D STL/OBJ clipart.")
        btn_clipart_sb.clicked.connect(lambda: self._emit_action("clipart_browser", "Clipart / Height Maps"))
        v_3d.addWidget(btn_clipart_sb)
        lay.addWidget(grp_3d)

        # 4. Live Selection Info Card (shows selected shape size & layer)
        self.grp_sel = QGroupBox("Selected Shape")
        sl = QVBoxLayout(self.grp_sel)
        sl.setContentsMargins(6, 6, 6, 6)
        self.lbl_sel_info = QLabel("Nothing selected.\nClick any shape in 2D View to see its size and layer.")
        self.lbl_sel_info.setWordWrap(True)
        self.lbl_sel_info.setStyleSheet("font-size: 10px; color: #334155;")
        sl.addWidget(self.lbl_sel_info)
        lay.addWidget(self.grp_sel)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    def _emit_action(self, action_key: str, label: str) -> None:
        self.lbl_active_tool.setText(label)
        self.action_triggered.emit(action_key)

    def open_vector_tool(self, kind: str, title: str) -> None:
        self._active_create_kind = kind
        self.lbl_active_tool.setText(title)
        for k, b in self._tool_buttons.items():
            if k.startswith("vec_"):
                b.setChecked(k == kind)
        doc = self._get_doc()
        if doc is not None:
            self.spin_cx.setValue(round(float(doc.physical_width_mm) * 0.5, 1))
            self.spin_cy.setValue(round(float(doc.physical_height_mm) * 0.5, 1))
        lid = self._get_active_layer_id()
        self.lbl_vec_target_layer.setText(f"Target Layer: {lid or 'Default'}")
        self.grp_vec_settings.setTitle(title)
        self.grp_vec_settings.setVisible(True)

    def _close_vector_tool(self) -> None:
        self._active_create_kind = ""
        for k, b in self._tool_buttons.items():
            if k.startswith("vec_"):
                b.setChecked(False)
        self.grp_vec_settings.setVisible(False)
        self.lbl_active_tool.setText("Select a tool icon below")

    def _on_create_vector_clicked(self) -> int:
        doc = self._get_doc()
        if doc is None or not self._active_create_kind:
            return -1
        lid = self._get_active_layer_id()
        if self._is_layer_locked(lid):
            self.lbl_vec_target_layer.setText(f"Blocked: Layer '{lid}' is LOCKED!")
            return -1
        m = max(1e-4, float(doc.mm_per_px))
        cx = self.spin_cx.value() / m
        cy = self.spin_cy.value() / m
        w_px = self.spin_w.value() / m
        h_px = self.spin_h.value() / m
        r_px = self.spin_rad.value() / m

        k = self._active_create_kind
        if k == "vec_circle":
            sp = generate_clean_circle(cx, cy, r_px)
        elif k == "vec_ellipse":
            sp = generate_clean_ellipse(cx, cy, w_px * 0.5, h_px * 0.5)
        elif k == "vec_rect":
            c_style = str(self.combo_rect_corner.currentData() or "square")
            if c_style in ("external", "internal"):
                from cnc_vector_studio.vector.cad_ops import create_scalloped_rectangle_path_record
                rec = create_scalloped_rectangle_path_record(
                    self.spin_cx.value(), self.spin_cy.value(),
                    self.spin_w.value(), self.spin_h.value(),
                    self.spin_rad.value(), corner_style=c_style, mm_per_px=m, layer_id=lid,
                )
                doc.paths = list(doc.paths) + [rec]
                new_idx = len(doc.paths) - 1
                self.lbl_vec_target_layer.setText(f"Created {c_style} rect on layer '{lid}' (path #{new_idx + 1}).")
                self.vector_created.emit(new_idx)
                return new_idx
            sp = generate_clean_rectangle(cx - w_px * 0.5, cy - h_px * 0.5, w_px, h_px)
        elif k == "vec_round_rect":
            c_style = str(self.combo_rect_corner.currentData() or "external")
            if c_style == "internal":
                from cnc_vector_studio.vector.cad_ops import create_scalloped_rectangle_path_record
                rec = create_scalloped_rectangle_path_record(
                    self.spin_cx.value(), self.spin_cy.value(),
                    self.spin_w.value(), self.spin_h.value(),
                    self.spin_rad.value(), corner_style="internal", mm_per_px=m, layer_id=lid,
                )
                doc.paths = list(doc.paths) + [rec]
                new_idx = len(doc.paths) - 1
                self.lbl_vec_target_layer.setText(f"Created scalloped rect on layer '{lid}' (path #{new_idx + 1}).")
                self.vector_created.emit(new_idx)
                return new_idx
            sp = generate_clean_rounded_rectangle(cx - w_px * 0.5, cy - h_px * 0.5, w_px, h_px, min(r_px, w_px * 0.25, h_px * 0.25))
        elif k == "vec_diamond":
            sp = generate_clean_diamond(cx, cy, w_px * 0.5, h_px * 0.5)
        elif k == "vec_star":
            from cnc_vector_studio.vector.cad_ops import create_star_path_record
            rec = create_star_path_record(
                self.spin_cx.value(), self.spin_cy.value(), self.spin_rad.value(),
                points=int(self.spin_sides.value()), inner_pct=float(self.spin_inner_pct.value()),
                mm_per_px=m, layer_id=lid,
            )
            doc.paths = list(doc.paths) + [rec]
            new_idx = len(doc.paths) - 1
            self.lbl_vec_target_layer.setText(f"Created Star on layer '{lid}' (path #{new_idx + 1}).")
            self.vector_created.emit(new_idx)
            return new_idx
        elif k == "vec_polygon":
            from cnc_vector_studio.vector.cad_ops import create_polygon_path_record
            rec = create_polygon_path_record(
                self.spin_cx.value(), self.spin_cy.value(), self.spin_rad.value(),
                sides=int(self.spin_sides.value()), mm_per_px=m, layer_id=lid,
            )
            doc.paths = list(doc.paths) + [rec]
            new_idx = len(doc.paths) - 1
            self.lbl_vec_target_layer.setText(f"Created {int(self.spin_sides.value())}-gon on layer '{lid}' (path #{new_idx + 1}).")
            self.vector_created.emit(new_idx)
            return new_idx
        else:
            sp = generate_clean_slot(cx, cy, w_px, h_px)

        rec = rebuild_path_record(
            PathRecord(
                path_id=f"vec_{uuid.uuid4().hex[:6]}",
                subpaths=(sp,),
                fill="none",
                stroke="#0284c7",
                layer_id=lid,
            ),
            [sp],
        )
        doc.paths = list(doc.paths) + [rec]
        new_idx = len(doc.paths) - 1
        self.lbl_vec_target_layer.setText(f"Created on layer '{lid}' (path #{new_idx + 1}).")
        self.vector_created.emit(new_idx)
        return new_idx

    def update_selection_info(self, path_idx: int) -> None:
        doc = self._get_doc()
        if doc is None or not (0 <= path_idx < len(doc.paths or [])):
            self.lbl_sel_info.setText("No vector selected.\nClick a vector in 2D View to inspect its dimensions and layer.")
            return
        rec = doc.paths[path_idx]
        m = max(1e-4, float(doc.mm_per_px))
        xs, ys = [], []
        for sp in rec.subpaths:
            x0, y0, x1, y1 = subpath_bbox(sp)
            xs.extend([x0, x1])
            ys.extend([y0, y1])
        if xs and ys:
            w_mm = (max(xs) - min(xs)) * m
            h_mm = (max(ys) - min(ys)) * m
            cx_mm = ((min(xs) + max(xs)) * 0.5) * m
            cy_mm = ((min(ys) + max(ys)) * 0.5) * m
            ly_name = next((ly.name for ly in (doc.layers or []) if ly.layer_id == rec.layer_id), rec.layer_id)
            self.lbl_sel_info.setText(
                f"Path #{path_idx + 1} · Layer: {ly_name}\n"
                f"Size: {w_mm:.2f} × {h_mm:.2f} mm\n"
                f"Center: ({cx_mm:.1f}, {cy_mm:.1f}) mm · Subpaths: {len(rec.subpaths)}"
            )

