"""Generic Project-Driven Two-Sided Multi-Component 3D Assembly Panel (Right Inspector).

Reads the active project's actual canvas, stock thickness, flip axis, outer cut boundary,
and openings count (0 when none exist). Contains zero hardcoded project/cross paths or presets.
Supports:
- Multi-select Import Components... (16-bit PNGs, preserving aspect ratio)
- Load Component Set... / Save Component Set... (.component_set.json external presets)
- Explicit empty-state guidance & disabled controls/Bake/Export when no components are loaded
- Live Move, Resize, Rotate, Join (Merge/Add/Subtract/Low), Relief Height, Base Height, Fade, Tilt
- Remaining-Wood X-Ray check (only inside solid material, marking provisional stock thickness).
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.relief.component_assembly import (
    ReliefComponentItem,
    compose_two_sided_assembly,
    compute_z_clipping_report,
    export_assembled_faces,
    extract_component_vector_boundary,
    load_component_set_json,
    load_heightmap_norm_01,
    rasterize_project_geometry_masks,
    render_clipart_thumbnail_rgb,
    render_thickness_xray_rgb,
    save_component_set_json,
    slice_relief_into_z_layers,
)
from cnc_vector_studio.relief.region_layers import render_interactive_relief_rgb


class ComponentAssemblyPanel(QWidget):
    """Right-Inspector Panel for Generic Two-Sided Multi-Component 3D Assembly."""

    show_assembly_canvas_requested = Signal()
    assembly_changed = Signal()
    vector_boundary_created = Signal(object)  # PathRecord (#14)

    def __init__(
        self,
        get_session_cb: Callable[[], Any],
        push_undo_cb: Callable[[], None],
        assembly_canvas: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_session = get_session_cb
        self._push_undo = push_undo_cb
        self._canvas = assembly_canvas
        self._components: list[ReliefComponentItem] = []
        self._hmap_cache: dict[str, np.ndarray] = {}
        self._mask_cache: dict[str, Any] = {}
        self._last_assembly: dict[str, Any] | None = None
        self._active_view: str = "front"  # "front" | "back" | "xray"
        self._syncing: bool = False
        self._pending_id: str = ""
        self._pending_backup: dict[str, Any] | None = None
        self._build_ui()
        if self._canvas is not None:
            self.attach_canvas(self._canvas)
        self._clear_and_disable_component_controls()

    def attach_canvas(self, canvas: Any) -> None:
        self._canvas = canvas
        canvas.component_selected.connect(self._on_canvas_selected)
        canvas.component_transform_started.connect(self._on_canvas_transform_started)
        canvas.component_changed_live.connect(self._on_canvas_changed_live)
        canvas.component_transform_finished.connect(self._on_canvas_transform_finished)
        canvas.cursor_mm_moved.connect(self.update_cursor_mm)
        if hasattr(canvas, "orbit_angles_changed"):
            canvas.orbit_angles_changed.connect(self._on_orbit_angles_changed)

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
        lay.setSpacing(6)

        self.lbl_project_summary = QLabel("Active Project: Open a project to inspect canvas, boundary, and openings.")
        self.lbl_project_summary.setWordWrap(True)
        self.lbl_project_summary.setStyleSheet(
            "font-size: 10px; color: #1e293b; background: #e0f2fe; border: 1px solid #7dd3fc; "
            "border-radius: 5px; padding: 5px 6px;"
        )
        lay.addWidget(self.lbl_project_summary)

        # Face View Bar: FRONT | BACK | X-Ray Thickness
        vrow = QHBoxLayout()
        vrow.setSpacing(3)
        self.btn_view_front = QPushButton("FRONT")
        self.btn_view_front.setCheckable(True)
        self.btn_view_front.setChecked(True)
        self.btn_view_front.setMinimumWidth(0)
        self.btn_view_front.clicked.connect(lambda: self.set_active_view("front"))

        self.btn_view_back = QPushButton("BACK")
        self.btn_view_back.setCheckable(True)
        self.btn_view_back.setMinimumWidth(0)
        self.btn_view_back.clicked.connect(lambda: self.set_active_view("back"))

        self.btn_view_xray = QPushButton("X-Ray")
        self.btn_view_xray.setCheckable(True)
        self.btn_view_xray.setMinimumWidth(0)
        self.btn_view_xray.setToolTip("Show Front-to-Back Remaining Wood Thickness heatmap inside solid material.")
        self.btn_view_xray.clicked.connect(lambda: self.set_active_view("xray"))

        vrow.addWidget(self.btn_view_front, 1)
        vrow.addWidget(self.btn_view_back, 1)
        vrow.addWidget(self.btn_view_xray, 1)
        lay.addLayout(vrow)

        # 3D Orbit + Side Profile + Wood & Depth Setup Popup
        vrow2 = QHBoxLayout()
        vrow2.setSpacing(3)
        self.btn_view_orbit = QPushButton("3D Orbit")
        self.btn_view_orbit.setCheckable(True)
        self.btn_view_orbit.setMinimumWidth(0)
        self.btn_view_orbit.setToolTip("Rotate and tilt the assembled 3D cross freely (drag to rotate, scroll to zoom).")
        self.btn_view_orbit.clicked.connect(self._toggle_orbit_3d)

        self.btn_view_side = QPushButton("Side View")
        self.btn_view_side.setMinimumWidth(0)
        self.btn_view_side.setToolTip("Tilt the assembled 3D cross to a low side profile (14° pitch) to inspect relief height.")
        self.btn_view_side.clicked.connect(self._show_side_profile_3d)

        self.btn_wood_setup = QPushButton("Wood & Depth…")
        self.btn_wood_setup.setMinimumWidth(0)
        self.btn_wood_setup.setToolTip("Set board thickness (e.g. 25 mm / 30 mm) and see plain-English diagram of Front Relief, Solid Wood Web, Back Relief, and Edge Blend.")
        self.btn_wood_setup.clicked.connect(self.open_wood_depth_setup_dialog)

        vrow2.addWidget(self.btn_view_orbit, 1)
        vrow2.addWidget(self.btn_view_side, 1)
        vrow2.addWidget(self.btn_wood_setup, 1)
        lay.addLayout(vrow2)

        # 1. Components List & Generic Import / Set Actions
        grp_list = QGroupBox("1. 3D Components")
        ll = QVBoxLayout(grp_list)
        ll.setContentsMargins(8, 10, 8, 8)
        ll.setSpacing(4)

        imp_row = QHBoxLayout()
        imp_row.setSpacing(3)
        self.btn_import_cmp = QPushButton("+ Import…")
        self.btn_import_cmp.setToolTip("Import one or more 16-bit PNG, TIFF, STL, or OBJ 3D relief components onto the active face.")
        self.btn_import_cmp.setMinimumWidth(0)
        self.btn_import_cmp.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_import_cmp.clicked.connect(self.import_components_dialog)

        self.btn_load_set = QPushButton("Load Set…")
        self.btn_load_set.setToolTip("Load a saved external .component_set.json preset onto the active project.")
        self.btn_load_set.setMinimumWidth(0)
        self.btn_load_set.clicked.connect(self.load_component_set_dialog)

        self.btn_save_set = QPushButton("Save Set…")
        self.btn_save_set.setToolTip("Save current components as a reusable .component_set.json preset.")
        self.btn_save_set.setMinimumWidth(0)
        self.btn_save_set.setEnabled(False)
        self.btn_save_set.clicked.connect(self.save_component_set_dialog)

        self.btn_two_rail_sweep = QPushButton("+ Sweep…")
        self.btn_two_rail_sweep.setMinimumWidth(0)
        self.btn_two_rail_sweep.setToolTip(
            "Aspire-style Two-Rail Sweep: generate a smooth 16-bit 3D molding, wreath, halo, arch, or frame component."
        )
        self.btn_two_rail_sweep.clicked.connect(self.open_two_rail_sweep_dialog)

        self.btn_extrude_weave = QPushButton("+ Weave…")
        self.btn_extrude_weave.setMinimumWidth(0)
        self.btn_extrude_weave.setToolTip(
            "Aspire-style Extrude & Weave: generate a 3D rope braid, basketweave, diagonal fishnet, or cross interlace component."
        )
        self.btn_extrude_weave.clicked.connect(self.open_extrude_weave_dialog)

        imp_row.addWidget(self.btn_import_cmp, 1)
        imp_row.addWidget(self.btn_two_rail_sweep, 1)
        imp_row.addWidget(self.btn_extrude_weave, 1)
        imp_row.addWidget(self.btn_load_set, 1)
        imp_row.addWidget(self.btn_save_set, 1)
        ll.addLayout(imp_row)

        # Row 2: Clipart Browser (#16), Create Vector Boundary (#14), Scale Z Height (#15), Slice 3D Model (#17)
        tools3d_row = QHBoxLayout()
        tools3d_row.setSpacing(4)
        self.btn_clipart = QPushButton("Clipart…")
        self.btn_clipart.setMinimumWidth(0)
        self.btn_clipart.setToolTip("Local 3D Clipart Thumbnail Browser: browse folders of .stl, .obj, and 16-bit .png reliefs.")
        self.btn_clipart.clicked.connect(self.open_clipart_browser_dialog)

        self.btn_vec_boundary = QPushButton("Boundary")
        self.btn_vec_boundary.setMinimumWidth(0)
        self.btn_vec_boundary.setToolTip("1-Click Create Vector Boundary around the selected 3D component for Selected-Vector 3D machining.")
        self.btn_vec_boundary.clicked.connect(self.create_vector_boundary_for_selected)

        self.btn_scale_z = QPushButton("Scale Z…")
        self.btn_scale_z.setMinimumWidth(0)
        self.btn_scale_z.setToolTip("Inspect exact Max Z / Min Z vs. board thickness and scale 3D model height.")
        self.btn_scale_z.clicked.connect(self.open_scale_z_dialog)

        self.btn_slice_z = QPushButton("Slice Z…")
        self.btn_slice_z.setMinimumWidth(0)
        self.btn_slice_z.setToolTip("Slice thick 3D relief into stackable horizontal Z-layers (16-bit PNGs).")
        self.btn_slice_z.clicked.connect(self.open_slice_z_dialog)

        tools3d_row.addWidget(self.btn_clipart, 1)
        tools3d_row.addWidget(self.btn_vec_boundary, 1)
        tools3d_row.addWidget(self.btn_scale_z, 1)
        tools3d_row.addWidget(self.btn_slice_z, 1)
        ll.addLayout(tools3d_row)

        tx_row = QHBoxLayout()
        tx_row.setSpacing(4)
        self.btn_apply_tx = QPushButton("✓ Applied")
        self.btn_apply_tx.setMinimumWidth(0)
        self.btn_apply_tx.setEnabled(False)
        self.btn_apply_tx.setStyleSheet(
            "QPushButton { background:#15803d; color:white; font-weight:700; padding:4px; border-radius:4px; }"
            "QPushButton:disabled { background:#cbd5e1; color:#64748b; font-weight:600; }"
        )
        self.btn_apply_tx.clicked.connect(self.apply_pending_edit)
        self.btn_cancel_tx = QPushButton("✕ Cancel")
        self.btn_cancel_tx.setMinimumWidth(0)
        self.btn_cancel_tx.setEnabled(False)
        self.btn_cancel_tx.setStyleSheet(
            "QPushButton { background:#b91c1c; color:white; font-weight:700; padding:4px; border-radius:4px; }"
            "QPushButton:disabled { background:#e2e8f0; color:#94a3b8; font-weight:600; }"
        )
        self.btn_cancel_tx.clicked.connect(self.cancel_pending_edit)
        tx_row.addWidget(self.btn_apply_tx, 1)
        tx_row.addWidget(self.btn_cancel_tx, 1)
        ll.addLayout(tx_row)

        self.lbl_confirm_banner = QLabel("")
        self.lbl_confirm_banner.setWordWrap(True)
        self.lbl_confirm_banner.hide()
        ll.addWidget(self.lbl_confirm_banner)
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setSingleShot(True)
        self._confirm_timer.timeout.connect(self.lbl_confirm_banner.hide)

        self.list_comps = QListWidget()
        self.list_comps.setMinimumHeight(110)
        self.list_comps.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_comps.setToolTip("Click to select one piece, or Shift+Click / Cmd+Click to select multiple pieces for batch height & blend setup.")
        self.list_comps.currentRowChanged.connect(self._on_list_selected)
        ll.addWidget(self.list_comps)

        sel_all_row = QHBoxLayout()
        sel_all_row.setSpacing(3)
        self.btn_select_all_face = QPushButton("Select All on Active Face")
        self.btn_select_all_face.setMinimumWidth(0)
        self.btn_select_all_face.setToolTip("Select all components on the active face (FRONT or BACK) so you can apply the same Relief Height and Edge Blend to all at once.")
        self.btn_select_all_face.clicked.connect(self.select_all_on_active_face)
        sel_all_row.addWidget(self.btn_select_all_face, 1)
        ll.addLayout(sel_all_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(3)
        self.btn_vis = QPushButton("Hide/Show")
        self.btn_vis.setMinimumWidth(0)
        self.btn_vis.clicked.connect(self._toggle_vis)
        self.btn_dup = QPushButton("Dup")
        self.btn_dup.setMinimumWidth(0)
        self.btn_dup.clicked.connect(self.duplicate_selected)
        self.btn_mir = QPushButton("Flip H")
        self.btn_mir.setMinimumWidth(0)
        self.btn_mir.clicked.connect(self._toggle_mirror_h)
        self.btn_del = QPushButton("Del")
        self.btn_del.setMinimumWidth(0)
        self.btn_del.clicked.connect(self.delete_selected)
        act_row.addWidget(self.btn_vis, 2)
        act_row.addWidget(self.btn_dup, 1)
        act_row.addWidget(self.btn_mir, 1)
        act_row.addWidget(self.btn_del, 1)
        ll.addLayout(act_row)
        lay.addWidget(grp_list)

        # 2. Selected Component Controls (cleared & disabled when no component is loaded!)
        grp_ed = QGroupBox("2. Selected Component")
        ef = QFormLayout(grp_ed)
        ef.setContentsMargins(8, 10, 8, 8)
        ef.setSpacing(4)
        ef.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        def _spin(lo: float, hi: float, val: float, step: float, suf: str, pref: str = "") -> QDoubleSpinBox:
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setDecimals(2)
            sp.setSingleStep(step)
            sp.setValue(val)
            sp.setSuffix(suf)
            if pref:
                sp.setPrefix(pref)
            sp.setMinimumWidth(44)
            sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return sp

        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText("No component selected")
        ef.addRow("Name:", self.txt_name)

        fl_row = QHBoxLayout()
        self.combo_face = QComboBox()
        self.combo_face.addItem("FRONT", "front")
        self.combo_face.addItem("BACK", "back")
        self.combo_face.currentIndexChanged.connect(lambda _i: self._on_live_edit("face"))
        self.chk_lock = QCheckBox("Lock")
        self.chk_lock.toggled.connect(self._on_lock_toggled)
        fl_row.addWidget(self.combo_face, 1)
        fl_row.addWidget(self.chk_lock)
        ef.addRow("Face:", fl_row)

        pos_row = QHBoxLayout()
        pos_row.setSpacing(3)
        self.spin_x = _spin(0.0, 2000.0, 0.0, 1.0, "", "X ")
        self.spin_x.valueChanged.connect(lambda _v: self._on_live_edit("pos"))
        self.spin_y = _spin(0.0, 2000.0, 0.0, 1.0, "", "Y ")
        self.spin_y.valueChanged.connect(lambda _v: self._on_live_edit("pos"))
        pos_row.addWidget(self.spin_x, 1)
        pos_row.addWidget(self.spin_y, 1)
        ef.addRow("Pos (mm):", pos_row)

        align_row = QHBoxLayout()
        align_row.setSpacing(3)
        self.btn_align_cx = QPushButton("Center X")
        self.btn_align_cx.setMinimumWidth(0)
        self.btn_align_cx.setToolTip("Center selected component horizontally on the active project canvas.")
        self.btn_align_cx.clicked.connect(lambda: self.align_selected("cx"))
        self.btn_align_cy = QPushButton("Center Y")
        self.btn_align_cy.setMinimumWidth(0)
        self.btn_align_cy.setToolTip("Center selected component vertically on the active project canvas.")
        self.btn_align_cy.clicked.connect(lambda: self.align_selected("cy"))
        self.btn_align_both = QPushButton("Center Job")
        self.btn_align_both.setMinimumWidth(0)
        self.btn_align_both.setToolTip("Center selected component at the exact center of the project canvas.")
        self.btn_align_both.clicked.connect(lambda: self.align_selected("both"))
        align_row.addWidget(self.btn_align_cx, 1)
        align_row.addWidget(self.btn_align_cy, 1)
        align_row.addWidget(self.btn_align_both, 1)
        ef.addRow("Align:", align_row)

        # Reference Component Guide Lines & 1-Click Symmetry (e.g., match St. John to Standing Mary)
        self.combo_ref_comp = QComboBox()
        self.combo_ref_comp.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ref_comp.setMinimumContentsLength(10)
        self.combo_ref_comp.setToolTip(
            "Pick another component on this face (e.g., Standing Mary) to display live guide lines\n"
            "(Top / Center Y / Bottom + Mirror X) and unlock 1-click Align Y, Mirror X, and Match H."
        )
        self.combo_ref_comp.currentIndexChanged.connect(self._on_ref_comp_changed)
        ef.addRow("Ref Guide:", self.combo_ref_comp)

        ref_row = QHBoxLayout()
        ref_row.setSpacing(3)
        self.btn_ref_align_y = QPushButton("Align Y")
        self.btn_ref_align_y.setMinimumWidth(0)
        self.btn_ref_align_y.setToolTip("Match selected component's vertical Y position to the Reference component.")
        self.btn_ref_align_y.clicked.connect(lambda: self.align_to_reference("y"))
        self.btn_ref_mirror_x = QPushButton("Mirror X")
        self.btn_ref_mirror_x.setMinimumWidth(0)
        self.btn_ref_mirror_x.setToolTip("Place selected component at the exact opposite mirror X across the cross centerline from the Reference component.")
        self.btn_ref_mirror_x.clicked.connect(lambda: self.align_to_reference("mirror_x"))
        self.btn_ref_match_h = QPushButton("Match H")
        self.btn_ref_match_h.setMinimumWidth(0)
        self.btn_ref_match_h.setToolTip("Scale selected component proportionally to match the exact height (mm) of the Reference component.")
        self.btn_ref_match_h.clicked.connect(lambda: self.align_to_reference("match_h"))
        ref_row.addWidget(self.btn_ref_align_y, 1)
        ref_row.addWidget(self.btn_ref_mirror_x, 1)
        ref_row.addWidget(self.btn_ref_match_h, 1)
        ef.addRow("Match Ref:", ref_row)

        sz_row = QHBoxLayout()
        sz_row.setSpacing(3)
        self.spin_w = _spin(1.0, 2000.0, 1.0, 1.0, "", "W ")
        self.spin_w.valueChanged.connect(lambda _v: self._on_live_edit("w"))
        self.spin_h = _spin(1.0, 2000.0, 1.0, 1.0, "", "H ")
        self.spin_h.valueChanged.connect(lambda _v: self._on_live_edit("h"))
        sz_row.addWidget(self.spin_w, 1)
        sz_row.addWidget(self.spin_h, 1)
        ef.addRow("Size (mm):", sz_row)

        rot_row = QHBoxLayout()
        self.spin_rot = _spin(-180.0, 180.0, 0.0, 1.0, "°")
        self.spin_rot.valueChanged.connect(lambda _v: self._on_live_edit("rot"))
        self.chk_aspect = QCheckBox("Keep Aspect")
        self.chk_aspect.setChecked(True)
        rot_row.addWidget(self.spin_rot, 1)
        rot_row.addWidget(self.chk_aspect)
        ef.addRow("Rotate:", rot_row)

        self.combo_combine = QComboBox()
        self.combo_combine.addItem("Merge Highest", "merge")
        self.combo_combine.addItem("Add (Stack)", "add")
        self.combo_combine.addItem("Subtract", "subtract")
        self.combo_combine.addItem("Merge Lowest", "low")
        self.combo_combine.setToolTip(
            "How this component combines with other components on the same face.\n"
            "Scope: Selected component · Changes exported 16-bit PNG & STL."
        )
        self.combo_combine.currentIndexChanged.connect(lambda _i: self._on_live_edit("shape"))
        ef.addRow("Join Mode:", self.combo_combine)

        self.spin_z_h = _spin(0.2, 20.0, 4.0, 0.2, " mm")
        self.spin_z_h.setToolTip("Physical carved relief height (mm) for this component.\nScope: Selected component · Changes exported PNG & STL.")
        self.spin_z_h.valueChanged.connect(lambda _v: self._on_live_edit("shape"))
        ef.addRow("Relief Height:", self.spin_z_h)

        self.spin_base_h = _spin(0.0, 10.0, 0.0, 0.2, " mm")
        self.spin_base_h.setToolTip("Uniform base plinth height (mm) added under non-zero pixels.\nScope: Selected component · Changes exported PNG & STL.")
        self.spin_base_h.valueChanged.connect(lambda _v: self._on_live_edit("shape"))
        ef.addRow("Base Height:", self.spin_base_h)

        self.spin_feather = _spin(0.0, 15.0, 1.5, 0.2, " mm")
        self.spin_feather.setToolTip("Soft edge fade width (mm) so the piece blends smoothly into the wood surface with no sharp box step.")
        self.spin_feather.valueChanged.connect(lambda _v: self._on_live_edit("shape"))
        ef.addRow("Edge Blend:", self.spin_feather)

        self.btn_batch_apply = QPushButton("Apply Height && Blend to Selected / All")
        self.btn_batch_apply.setMinimumWidth(0)
        self.btn_batch_apply.setToolTip(
            "Copy the current Relief Height, Base Height, and Edge Blend to all Shift/Cmd-selected pieces\n"
            "(or all unlocked pieces on this face if only 1 piece is selected)."
        )
        self.btn_batch_apply.setStyleSheet("background:#0369a1; color:white; font-weight:700; padding:4px; border-radius:4px;")
        self.btn_batch_apply.clicked.connect(self.apply_height_blend_to_selected_or_all)
        ef.addRow(self.btn_batch_apply)

        ft_row = QHBoxLayout()
        ft_row.setSpacing(3)
        self.spin_fade = _spin(0.0, 80.0, 0.0, 5.0, "%", "Fade ")
        self.spin_fade.valueChanged.connect(lambda _v: self._on_live_edit("shape"))
        self.spin_tilt = _spin(-10.0, 10.0, 0.0, 0.5, "°", "Tilt ")
        self.spin_tilt.valueChanged.connect(lambda _v: self._on_live_edit("shape"))
        ft_row.addWidget(self.spin_fade, 1)
        ft_row.addWidget(self.spin_tilt, 1)
        ef.addRow("Fade / Tilt:", ft_row)
        lay.addWidget(grp_ed)

        # 3. Wood Thickness Check, Save Relief & Simulate Handoff
        grp_out = QGroupBox("3. Wood Safety, Save && Simulate")
        ol = QVBoxLayout(grp_out)
        ol.setContentsMargins(8, 10, 8, 8)
        ol.setSpacing(5)

        self.lbl_thickness = QLabel("No assembly components loaded.")
        self.lbl_thickness.setWordWrap(True)
        self.lbl_thickness.setStyleSheet(
            "font-size: 10px; font-weight: 700; color: #0f172a; background: #f1f5f9; "
            "border: 1px solid #cbd5e1; border-radius: 4px; padding: 5px;"
        )
        ol.addWidget(self.lbl_thickness)

        self.btn_bake = QPushButton("Save Assembled 3D Relief to Project")
        self.btn_bake.setEnabled(False)
        self.btn_bake.setStyleSheet(
            "QPushButton { background:#0f766e; color:white; font-weight:700; padding:6px; border-radius:4px; }"
            "QPushButton:disabled { background:#cbd5e1; color:#64748b; }"
        )
        self.btn_bake.clicked.connect(self.bake_to_project)
        ol.addWidget(self.btn_bake)

        self.btn_go_simulate = QPushButton("Next: Generate && Simulate Carved Wood →")
        self.btn_go_simulate.setEnabled(False)
        self.btn_go_simulate.setStyleSheet(
            "QPushButton { background:#15803d; color:white; font-weight:700; padding:6px; border-radius:4px; }"
            "QPushButton:disabled { background:#e2e8f0; color:#94a3b8; }"
        )
        self.btn_go_simulate.clicked.connect(self.open_toolpaths_and_simulate)
        ol.addWidget(self.btn_go_simulate)

        self.btn_export = QPushButton("Export Assembled Faces (PNG + STL)…")
        self.btn_export.setEnabled(False)
        self.btn_export.setStyleSheet("background:#0f172a; color:white; font-weight:700; padding:5px; border-radius:4px;")
        self.btn_export.clicked.connect(self.export_assembled_dialog)
        ol.addWidget(self.btn_export)
        lay.addWidget(grp_out)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    # =========================================================================
    # PERSISTENCE (SAVE / REOPEN IN .CNCVECTOR)
    # =========================================================================

    def load_from_doc(self) -> None:
        self._pending_backup = None
        self._pending_id = ""
        self._set_pending_ui(False)
        self._mask_cache.clear()
        sess = self._get_session()
        if sess is None or sess.doc is None:
            self._components = []
            self._refresh_list()
            return
        rm = sess.doc.relief_model if isinstance(sess.doc.relief_model, dict) else {}
        raw = rm.get("assembly_components") or []
        self._components = [ReliefComponentItem.from_dict(c) for c in raw if isinstance(c, dict)]
        self._refresh_list()
        if self._canvas is not None and self._canvas.isVisible():
            self.refresh_live_canvas()

    def save_to_doc(self, *, mark_unbaked: bool = True, bump_rev: bool = True) -> None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        if not isinstance(sess.doc.relief_model, dict):
            sess.doc.relief_model = {}
        sess.doc.relief_model["assembly_components"] = [c.to_dict() for c in self._components]
        if mark_unbaked and isinstance(sess.doc.relief_model.get("assembled_relief"), dict):
            sess.doc.relief_model["assembled_relief"]["baked"] = False
        if bump_rev:
            from cnc_vector_studio.cam.pipeline_state import bump_revision
            bump_revision(sess.doc, "assembly", invalidate_ops=True)
        sess.doc.is_dirty = True
        self.assembly_changed.emit()

    def set_active_view(self, view: str) -> None:
        self._active_view = view if view in ("front", "back", "xray") else "front"
        for btn, key in (
            (self.btn_view_front, "front"),
            (self.btn_view_back, "back"),
            (self.btn_view_xray, "xray"),
        ):
            btn.blockSignals(True)
            btn.setChecked(key == self._active_view)
            btn.blockSignals(False)
        if hasattr(self, "btn_view_orbit"):
            self.btn_view_orbit.blockSignals(True)
            self.btn_view_orbit.setChecked(False)
            self.btn_view_orbit.blockSignals(False)
        if self._canvas is not None and hasattr(self._canvas, "set_orbit_mode"):
            self._canvas.set_orbit_mode(False)
        self.show_assembly_canvas_requested.emit()
        self.refresh_live_canvas()

    def _toggle_orbit_3d(self, checked: bool) -> None:
        if self._canvas is None:
            return
        self.show_assembly_canvas_requested.emit()
        self._canvas.set_orbit_mode(bool(checked))
        if checked:
            self._refresh_orbit_3d_view()
        else:
            self.refresh_live_canvas()

    def _show_side_profile_3d(self) -> None:
        if self._canvas is None:
            return
        self._canvas.orbit_yaw_deg = -24.0
        self._canvas.orbit_pitch_deg = 14.0
        self.btn_view_orbit.blockSignals(True)
        self.btn_view_orbit.setChecked(True)
        self.btn_view_orbit.blockSignals(False)
        self._toggle_orbit_3d(True)

    def _on_orbit_angles_changed(self, _yaw: float, _pitch: float) -> None:
        self._refresh_orbit_3d_view()

    def _refresh_orbit_3d_view(self) -> None:
        if self._canvas is None or not getattr(self._canvas, "orbit_mode", False):
            return
        from cnc_vector_studio.relief.region_layers import render_orbit_3d_clay_rgb

        asm = self._last_assembly or self.compute_assembly()
        if asm is None:
            return
        is_back = self._active_view == "back"
        z_arr = asm["back_z_mm"] if is_back else asm["front_z_mm"]
        fg_arr = asm["back_body_mask"] if is_back else asm["body_mask"]
        max_z = max(1.0, float(asm["back_max_z_mm"] if is_back else asm["front_max_z_mm"]))
        orb = render_orbit_3d_clay_rgb(
            z_arr,
            fg_arr,
            width_mm=float(asm["canvas_w_mm"]),
            height_mm=float(asm["canvas_h_mm"]),
            max_z_mm=max_z,
            yaw_deg=float(getattr(self._canvas, "orbit_yaw_deg", -28.0)),
            pitch_deg=float(getattr(self._canvas, "orbit_pitch_deg", 34.0)),
            light_mode="left",
            viewer_z_exaggeration=2.0,
            stock_thickness_mm=float(asm.get("stock_thickness_mm", 25.0)),
        )
        self._canvas.set_orbit_image(orb)

    def select_all_on_active_face(self) -> None:
        target_face = "back" if self._active_view == "back" else "front"
        self.list_comps.blockSignals(True)
        self.list_comps.clearSelection()
        first_row = -1
        count = 0
        for row, c in enumerate(self._components):
            if c.face == target_face:
                item = self.list_comps.item(row)
                if item is not None:
                    item.setSelected(True)
                    if first_row < 0:
                        first_row = row
                    count += 1
        self.list_comps.blockSignals(False)
        if first_row >= 0:
            self.list_comps.setCurrentRow(first_row)
            self._show_confirm_toast(
                f"Selected all {count} component(s) on {target_face.upper()} face — adjust Relief Height/Edge Blend, then click 'Apply Height & Blend to Selected / All'.",
                kind="apply",
            )

    def apply_height_blend_to_selected_or_all(self) -> None:
        target_face = "back" if self._active_view == "back" else "front"
        sel_rows = [idx.row() for idx in self.list_comps.selectedIndexes()]
        if len(sel_rows) > 1:
            targets = [self._components[r] for r in sel_rows if 0 <= r < len(self._components) and not self._components[r].locked]
        else:
            targets = [c for c in self._components if c.face == target_face and not c.locked]
        if not targets:
            self._show_confirm_toast("No unlocked components found on this face.", kind="cancel")
            return
        if self._pending_backup is not None:
            self.apply_pending_edit()
        self._push_undo()
        new_z = float(self.spin_z_h.value())
        new_base = float(self.spin_base_h.value())
        new_blend = float(self.spin_feather.value())
        for c in targets:
            c.shape_height_mm = round(new_z, 2)
            c.base_height_mm = round(new_base, 2)
            c.edge_feather_mm = round(new_blend, 2)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()
        self._show_confirm_toast(
            f"✓ Applied Relief Height {new_z:.2f} mm, Base {new_base:.2f} mm, Edge Blend {new_blend:.2f} mm to {len(targets)} component(s) (Cmd+Z to Undo).",
            kind="apply",
        )

    def open_wood_depth_setup_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

        sess = self._get_session()
        if sess is None or sess.doc is None:
            return
        asm = self._last_assembly or self.compute_assembly()
        front_z = float(asm["front_max_z_mm"]) if asm else 0.0
        back_z = float(asm["back_max_z_mm"]) if asm else 0.0
        stock_t = float(getattr(sess.doc, "stock_thickness_mm", 25.0) or 25.0)

        dlg = QDialog(self)
        dlg.setWindowTitle("Wood Thickness & Relief Depth Setup")
        dlg.setMinimumSize(540, 420)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(14, 14, 14, 14)
        v.setSpacing(10)

        guide = QLabel(
            "<b>How Depth Is Measured on Your Wood Board (mm, NOT cm):</b><br>"
            "• <b>Wood Thickness (25 mm = 2.5 cm, or 30 mm = 3.0 cm):</b> Total thickness of your timber board.<br>"
            "• <b>Relief Height (e.g. 4.00 mm):</b> How tall the carved figure stands up from the flat background on that face (0.00 mm = flat background, 4.00 mm = highest peak).<br>"
            "• <b>Base Height (0.00 mm):</b> Extra solid pedestal underneath the figure before its 3D relief starts.<br>"
            "• <b>Edge Blend (1.50 mm):</b> Soft fade width around each piece's border so it blends smoothly into the wood with no sharp rectangular step."
        )
        guide.setWordWrap(True)
        guide.setStyleSheet("font-size: 11px; color: #0f172a; background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 6px; padding: 8px;")
        v.addWidget(guide)

        form = QFormLayout()
        sp_stock = QDoubleSpinBox()
        sp_stock.setRange(10.0, 100.0)
        sp_stock.setDecimals(1)
        sp_stock.setSingleStep(1.0)
        sp_stock.setSuffix(" mm")
        sp_stock.setValue(stock_t)
        form.addRow("Wood Board Thickness:", sp_stock)

        quick_row = QHBoxLayout()
        b25 = QPushButton("25 mm (2.5 cm)")
        b25.clicked.connect(lambda: sp_stock.setValue(25.0))
        b30 = QPushButton("30 mm (3.0 cm)")
        b30.clicked.connect(lambda: sp_stock.setValue(30.0))
        quick_row.addWidget(b25)
        quick_row.addWidget(b30)
        form.addRow("Quick Presets:", quick_row)
        v.addLayout(form)

        lbl_slice = QLabel()
        lbl_slice.setWordWrap(True)
        v.addWidget(lbl_slice)

        def _refresh_slice() -> None:
            t = float(sp_stock.value())
            web = t - front_z - back_z
            ok = web >= 10.0
            bg = "#dcfce7" if ok else "#fee2e2"
            fg = "#166534" if ok else "#991b1b"
            bd = "#22c55e" if ok else "#ef4444"
            lbl_slice.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {fg}; background: {bg}; border: 1.5px solid {bd}; border-radius: 6px; padding: 8px;")
            lbl_slice.setText(
                f"Side Cross-Section of Your {t:.1f} mm ({t/10.0:.2f} cm) Board:\n"
                f"  Top (Front Relief):      {front_z:.2f} mm\n"
                f"  Middle (Solid Wood Web): {web:.2f} mm   {'✓ SAFE (strong for 900 mm cross)' if ok else '⚠ THIN — use thicker wood or shallower relief!'}\n"
                f"  Bottom (Back Relief):    {back_z:.2f} mm"
            )

        sp_stock.valueChanged.connect(lambda _x: _refresh_slice())
        _refresh_slice()

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._push_undo()
            sess.doc.stock_thickness_mm = round(float(sp_stock.value()), 2)
            self.save_to_doc()
            self.refresh_live_canvas()
            self._show_confirm_toast(
                f"✓ Wood thickness updated to {sess.doc.stock_thickness_mm:.1f} mm ({sess.doc.stock_thickness_mm/10.0:.2f} cm).",
                kind="apply",
            )

    def _selected_comp(self) -> ReliefComponentItem | None:
        row = self.list_comps.currentRow()
        if 0 <= row < len(self._components):
            return self._components[row]
        return None

    def _clear_and_disable_component_controls(self) -> None:
        """Clear & disable all selected-component controls so stale defaults never look like loaded data."""
        self._syncing = True
        try:
            self.txt_name.clear()
            self.chk_lock.setChecked(False)
            for sp in (self.spin_x, self.spin_y, self.spin_w, self.spin_h, self.spin_rot, self.spin_z_h, self.spin_base_h, self.spin_feather, self.spin_fade, self.spin_tilt):
                sp.setValue(sp.minimum())
            for w in (
                self.txt_name, self.combo_face, self.chk_lock, self.spin_x, self.spin_y, self.spin_w, self.spin_h,
                self.spin_rot, self.chk_aspect, self.combo_combine, self.spin_z_h, self.spin_base_h,
                self.spin_feather, self.spin_fade, self.spin_tilt,
                self.btn_align_cx, self.btn_align_cy, self.btn_align_both,
                self.btn_vis, self.btn_dup, self.btn_mir, self.btn_del,
            ):
                w.setEnabled(False)
        finally:
            self._syncing = False

    def _refresh_list(self) -> None:
        cur = self.list_comps.currentRow()
        self.list_comps.blockSignals(True)
        self.list_comps.clear()
        for c in self._components:
            v = "👁" if c.visible else "🚫"
            lk = " 🔒" if c.locked else ""
            face_tag = "F" if c.face == "front" else "B"
            item = QListWidgetItem(f"{v} [{face_tag}]{lk} {c.name}  · {c.shape_height_mm:.1f}mm")
            item.setData(Qt.ItemDataRole.UserRole, c.component_id)
            if not c.visible:
                item.setForeground(Qt.GlobalColor.gray)
            self.list_comps.addItem(item)
        self.list_comps.blockSignals(False)
        has_any = len(self._components) > 0
        self.btn_save_set.setEnabled(has_any)
        if has_any:
            self.list_comps.setCurrentRow(max(0, min(cur, self.list_comps.count() - 1)))
            self._on_list_selected(self.list_comps.currentRow())
        else:
            self._clear_and_disable_component_controls()

    def _on_list_selected(self, row: int) -> None:
        if not (0 <= row < len(self._components)):
            self._clear_and_disable_component_controls()
            return
        c = self._components[row]
        if self._pending_backup is not None and self._pending_id != c.component_id:
            self.apply_pending_edit()
        self._sync_controls_from_comp(c)
        self._refresh_ref_combo()
        if self._active_view != "xray" and self._active_view != c.face:
            self.set_active_view(c.face)
        elif self._canvas is not None:
            self._canvas.set_components(self._components, c.component_id)

    def _refresh_ref_combo(self) -> None:
        if not hasattr(self, "combo_ref_comp"):
            return
        sel = self._selected_comp()
        prev_ref = str(self.combo_ref_comp.currentData() or "")
        self.combo_ref_comp.blockSignals(True)
        self.combo_ref_comp.clear()
        self.combo_ref_comp.addItem("None (No Ref Guides)", "")
        if sel is not None:
            others = [x for x in self._components if x.visible and x.face == sel.face and x.component_id != sel.component_id]
            for o in others:
                self.combo_ref_comp.addItem(o.name, o.component_id)
            idx = self.combo_ref_comp.findData(prev_ref)
            if idx >= 0:
                self.combo_ref_comp.setCurrentIndex(idx)
        self.combo_ref_comp.blockSignals(False)
        self._on_ref_comp_changed()

    def _on_ref_comp_changed(self) -> None:
        ref_id = str(self.combo_ref_comp.currentData() or "") if hasattr(self, "combo_ref_comp") else ""
        if self._canvas is not None and hasattr(self._canvas, "set_reference_component"):
            self._canvas.set_reference_component(ref_id)
        has_ref = bool(ref_id)
        sel = self._selected_comp()
        can_use = has_ref and sel is not None and not sel.locked and sel.visible
        for btn in (self.btn_ref_align_y, self.btn_ref_mirror_x, self.btn_ref_match_h):
            btn.setEnabled(can_use)

    def align_to_reference(self, mode: str) -> None:
        c = self._selected_comp()
        ref_id = str(self.combo_ref_comp.currentData() or "") if hasattr(self, "combo_ref_comp") else ""
        ref = next((x for x in self._components if x.component_id == ref_id), None)
        if c is None or ref is None or c.locked or not c.visible:
            return
        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else 600.0
        self._begin_edit_if_needed(c)
        if mode == "y":
            c.center_y_mm = round(float(ref.center_y_mm), 2)
            note = f"Aligned '{c.name}' Y = {c.center_y_mm:.2f} mm (matching '{ref.name}'). Click Apply to keep."
        elif mode == "mirror_x":
            c.center_x_mm = round(max(0.0, min(cw, cw - float(ref.center_x_mm))), 2)
            note = f"Mirrored '{c.name}' X = {c.center_x_mm:.2f} mm across center from '{ref.name}'. Click Apply to keep."
        elif mode == "match_h":
            oh = max(1.0, float(c.height_mm))
            scale = float(ref.height_mm) / oh
            c.height_mm = round(float(ref.height_mm), 2)
            c.width_mm = round(max(5.0, float(c.width_mm) * scale), 2)
            note = f"Matched '{c.name}' Height = {c.height_mm:.2f} mm (same as '{ref.name}'). Click Apply to keep."
        else:
            return
        self._sync_controls_from_comp(c)
        self.refresh_live_canvas()
        self._show_confirm_toast(note, kind="apply")

    def _sync_controls_from_comp(self, c: ReliefComponentItem) -> None:
        self._syncing = True
        try:
            self.txt_name.setText(c.name)
            fidx = self.combo_face.findData(c.face)
            if fidx >= 0:
                self.combo_face.setCurrentIndex(fidx)
            self.chk_lock.setChecked(c.locked)
            self.spin_x.setValue(c.center_x_mm)
            self.spin_y.setValue(c.center_y_mm)
            self.spin_w.setValue(c.width_mm)
            self.spin_h.setValue(c.height_mm)
            self.spin_rot.setValue(c.rotation_deg)
            cidx = self.combo_combine.findData(c.combine_mode)
            if cidx >= 0:
                self.combo_combine.setCurrentIndex(cidx)
            self.spin_z_h.setValue(c.shape_height_mm)
            self.spin_base_h.setValue(c.base_height_mm)
            self.spin_feather.setValue(c.edge_feather_mm)
            self.spin_fade.setValue(c.fade_pct)
            self.spin_tilt.setValue(c.tilt_deg)
            self.chk_lock.setEnabled(True)
            self.btn_vis.setEnabled(True)
            self.btn_dup.setEnabled(True)
            editable = not c.locked
            for w in (
                self.txt_name, self.combo_face, self.spin_x, self.spin_y, self.spin_w, self.spin_h,
                self.spin_rot, self.chk_aspect, self.combo_combine, self.spin_z_h, self.spin_base_h,
                self.spin_feather, self.spin_fade, self.spin_tilt,
                self.btn_align_cx, self.btn_align_cy, self.btn_align_both, self.btn_mir, self.btn_del,
            ):
                w.setEnabled(editable)
        finally:
            self._syncing = False

    # =========================================================================
    # LIVE EDITING, APPLY / CANCEL, UNDO / REDO
    # =========================================================================

    def _show_confirm_toast(self, message: str, *, kind: str = "apply") -> None:
        if kind == "cancel":
            style = "font-size: 10px; font-weight: 700; color: #92400e; background: #fef3c7; border: 1px solid #f59e0b; border-radius: 4px; padding: 4px 6px;"
        else:
            style = "font-size: 10px; font-weight: 700; color: #166534; background: #dcfce7; border: 1px solid #22c55e; border-radius: 4px; padding: 4px 6px;"
        self.lbl_confirm_banner.setStyleSheet(style)
        self.lbl_confirm_banner.setText(message)
        self.lbl_confirm_banner.show()
        self._confirm_timer.start(4000)
        win = self.window()
        if win is not None and hasattr(win, "statusBar") and win.statusBar() is not None:
            win.statusBar().showMessage(message, 5000)

    def _set_pending_ui(self, pending: bool) -> None:
        self.btn_apply_tx.setEnabled(pending)
        self.btn_cancel_tx.setEnabled(pending)
        self.btn_apply_tx.setText("✓ Apply Changes" if pending else "✓ Applied")

    def _begin_edit_if_needed(self, c: ReliefComponentItem) -> None:
        if self._pending_backup is not None and self._pending_id == c.component_id:
            return
        if self._pending_backup is not None:
            self.apply_pending_edit()
        self._pending_id = c.component_id
        self._pending_backup = copy.deepcopy(c.to_dict())
        self._set_pending_ui(True)

    def _on_canvas_selected(self, cid: str) -> None:
        if not cid:
            if self._pending_backup is not None:
                self.apply_pending_edit()
            self.list_comps.blockSignals(True)
            self.list_comps.clearSelection()
            self.list_comps.setCurrentRow(-1)
            self.list_comps.blockSignals(False)
            self._clear_and_disable_component_controls()
            self._refresh_ref_combo()
            return
        for i, c in enumerate(self._components):
            if c.component_id == cid:
                self.list_comps.setCurrentRow(i)
                break

    def _on_canvas_transform_started(self, cid: str) -> None:
        c = next((x for x in self._components if x.component_id == cid), None)
        if c is not None and not c.locked:
            self._begin_edit_if_needed(c)

    def _on_canvas_changed_live(self, cid: str) -> None:
        c = next((x for x in self._components if x.component_id == cid), None)
        if c is not None:
            self._sync_controls_from_comp(c)
            self.refresh_live_canvas()

    def _on_canvas_transform_finished(self, cid: str) -> None:
        self._on_canvas_changed_live(cid)

    def _on_live_edit(self, which: str) -> None:
        if self._syncing:
            return
        c = self._selected_comp()
        if c is None or c.locked:
            return
        self._begin_edit_if_needed(c)
        if which == "face":
            c.face = str(self.combo_face.currentData() or "front")
            self._active_view = c.face
        elif which == "pos":
            c.center_x_mm = float(self.spin_x.value())
            c.center_y_mm = float(self.spin_y.value())
        elif which in ("w", "h"):
            ow, oh = max(1.0, c.width_mm), max(1.0, c.height_mm)
            nw, nh = float(self.spin_w.value()), float(self.spin_h.value())
            if self.chk_aspect.isChecked():
                if which == "w":
                    nh = max(5.0, oh * (nw / ow))
                    self.spin_h.blockSignals(True)
                    self.spin_h.setValue(nh)
                    self.spin_h.blockSignals(False)
                else:
                    nw = max(5.0, ow * (nh / oh))
                    self.spin_w.blockSignals(True)
                    self.spin_w.setValue(nw)
                    self.spin_w.blockSignals(False)
            c.width_mm, c.height_mm = nw, nh
        elif which == "rot":
            c.rotation_deg = float(self.spin_rot.value())
        else:
            c.combine_mode = str(self.combo_combine.currentData() or "merge")
            c.shape_height_mm = float(self.spin_z_h.value())
            c.base_height_mm = float(self.spin_base_h.value())
            c.edge_feather_mm = float(self.spin_feather.value())
            c.fade_pct = float(self.spin_fade.value())
            c.tilt_deg = float(self.spin_tilt.value())
        self.refresh_live_canvas()

    def apply_pending_edit(self) -> None:
        if self._pending_backup is None:
            return
        c = next((x for x in self._components if x.component_id == self._pending_id), None)
        backup = self._pending_backup
        self._pending_backup = None
        self._pending_id = ""
        self._set_pending_ui(False)
        if c is None:
            return
        c.name = self.txt_name.text().strip() or c.name
        new_dict = copy.deepcopy(c.to_dict())
        restored_old = ReliefComponentItem.from_dict(backup)
        for k in ReliefComponentItem.__dataclass_fields__:
            setattr(c, k, getattr(restored_old, k))
        self.save_to_doc()
        self._push_undo()
        restored_new = ReliefComponentItem.from_dict(new_dict)
        for k in ReliefComponentItem.__dataclass_fields__:
            setattr(c, k, getattr(restored_new, k))
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()
        self._show_confirm_toast(f"✓ Applied changes to '{c.name}' (Cmd+Z to Undo).", kind="apply")

    def cancel_pending_edit(self) -> None:
        if self._pending_backup is None:
            return
        c = next((x for x in self._components if x.component_id == self._pending_id), None)
        backup = self._pending_backup
        self._pending_backup = None
        self._pending_id = ""
        self._set_pending_ui(False)
        if c is not None:
            restored = ReliefComponentItem.from_dict(backup)
            for k in ReliefComponentItem.__dataclass_fields__:
                setattr(c, k, getattr(restored, k))
            self._sync_controls_from_comp(c)
            self._show_confirm_toast(f"✕ Cancelled edits — reverted '{c.name}'.", kind="cancel")
        self.refresh_live_canvas()

    # =========================================================================
    # GENERIC COMPONENT IMPORT & EXTERNAL COMPONENT SET PRESETS
    # =========================================================================

    def import_component_files(self, paths: list[str | Path], *, face: str | None = None) -> list[ReliefComponentItem]:
        """Import one or more 16-bit PNG/TIFF heightmaps or STL/OBJ 3D meshes (preserving aspect ratio)."""
        from cnc_vector_studio.relief.component_assembly import encode_heightmap_01_b64, rasterize_mesh_to_heightmap_01

        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else 300.0
        ch = float(sess.doc.physical_height_mm) if (sess and sess.doc and sess.doc.physical_height_mm) else 300.0
        target_face = face if face in ("front", "back") else ("back" if self._active_view == "back" else "front")

        added: list[ReliefComponentItem] = []
        valid_paths = [Path(p) for p in paths if Path(p).exists()]
        if not valid_paths:
            return added
        self._push_undo()
        for idx, p in enumerate(valid_paths):
            ext = p.suffix.lower()
            if ext == ".v3m":
                self.lbl_thickness.setText(
                    "Note: .v3m is Vectric's proprietary closed format and cannot be opened directly. "
                    "Please use standard .stl, .obj, or 16-bit .png relief files instead."
                )
                continue
            z_h = 4.0
            if ext in (".stl", ".obj"):
                mres = rasterize_mesh_to_heightmap_01(p)
                if mres is None:
                    continue
                hm, nat_w, nat_h, nat_z = mres
                self._hmap_cache[str(p)] = hm
                w_mm = min(cw * 0.85, max(10.0, nat_w))
                h_mm = w_mm * (nat_h / max(1e-3, nat_w))
                z_h = max(0.5, min(20.0, round(nat_z, 2)))
            else:
                hm = load_heightmap_norm_01(p)
                if hm is None:
                    continue
                sh, sw = hm.shape[:2]
                w_mm = min(cw * 0.45, 200.0)
                h_mm = w_mm * (float(sh) / max(1.0, float(sw)))
            if h_mm > ch * 0.80:
                sc = (ch * 0.80) / h_mm
                w_mm *= sc
                h_mm *= sc
            item = ReliefComponentItem(
                name=p.stem.replace("_16bit", ""),
                face=target_face,
                source_png_path=str(p),
                center_x_mm=round(cw * 0.5 + idx * 12.0, 1),
                center_y_mm=round(ch * 0.5 + idx * 12.0, 1),
                width_mm=round(w_mm, 1),
                height_mm=round(h_mm, 1),
                shape_height_mm=z_h,
                embedded_heightmap_b64=encode_heightmap_01_b64(hm),
            )
            self._components.append(item)
            added.append(item)
        if added:
            self.save_to_doc()
            self._refresh_list()
            self.list_comps.setCurrentRow(len(self._components) - 1)
            self.show_assembly_canvas_requested.emit()
            self.refresh_live_canvas()
        return added

    def import_components_dialog(self) -> None:
        from cnc_vector_studio.ui.dialog_dirs import get_last_dialog_dir, remember_dialog_dir

        start_dir = get_last_dialog_dir("assembly_import")
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import 3D Relief Component(s) (PNG / TIFF / STL / OBJ)",
            start_dir,
            "3D Relief Files (*.png *.webp *.tif *.tiff *.stl *.obj);;All Files (*)",
        )
        if paths:
            remember_dialog_dir("assembly_import", paths[0])
            self.import_component_files(paths)

    def open_two_rail_sweep_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle("Two-Rail Sweep 3D Component")
        form = QFormLayout(dlg)
        cb_shape = QComboBox()
        cb_shape.addItem("Circular Wreath / Halo", "ring")
        cb_shape.addItem("Rectangular Frame Molding", "frame")
        cb_shape.addItem("Curved Arch Ribbon", "arch")
        cb_shape.addItem("Straight Molding Bar", "bar")
        cb_prof = QComboBox()
        cb_prof.addItem("Half-Round Arch (Convex)", "half_round")
        cb_prof.addItem("Classic Ogee Molding", "ogee")
        cb_prof.addItem("Crisp Bevel Peak", "bevel")
        cb_prof.addItem("Concave Cove / Flute", "cove")
        sp_w = QDoubleSpinBox()
        sp_w.setRange(15.0, 1200.0)
        sp_w.setValue(120.0)
        sp_w.setSuffix(" mm")
        sp_h = QDoubleSpinBox()
        sp_h.setRange(15.0, 1200.0)
        sp_h.setValue(120.0)
        sp_h.setSuffix(" mm")
        sp_bw = QDoubleSpinBox()
        sp_bw.setRange(3.0, 200.0)
        sp_bw.setValue(18.0)
        sp_bw.setSuffix(" mm")
        sp_z = QDoubleSpinBox()
        sp_z.setRange(0.5, 40.0)
        sp_z.setValue(5.0)
        sp_z.setSuffix(" mm")
        form.addRow("Sweep Path:", cb_shape)
        form.addRow("Cross-Section:", cb_prof)
        form.addRow("Width:", sp_w)
        form.addRow("Height:", sp_h)
        form.addRow("Rail Band Width:", sp_bw)
        form.addRow("Peak Z Height:", sp_z)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.add_two_rail_sweep_component(
                sweep_shape=str(cb_shape.currentData()),
                profile_kind=str(cb_prof.currentData()),
                width_mm=float(sp_w.value()),
                height_mm=float(sp_h.value()),
                band_width_mm=float(sp_bw.value()),
                shape_height_mm=float(sp_z.value()),
            )

    def add_two_rail_sweep_component(
        self,
        *,
        sweep_shape: str = "ring",
        profile_kind: str = "half_round",
        width_mm: float = 120.0,
        height_mm: float = 120.0,
        band_width_mm: float = 18.0,
        shape_height_mm: float = 5.0,
        face: str | None = None,
    ) -> ReliefComponentItem:
        """Generate a 16-bit Two-Rail Sweep component and add it to the active assembly with Undo/Redo."""
        import uuid
        from cnc_vector_studio.relief.component_assembly import generate_two_rail_sweep_png

        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else 300.0
        ch = float(sess.doc.physical_height_mm) if (sess and sess.doc and sess.doc.physical_height_mm) else 300.0
        target_face = face if face in ("front", "back") else ("back" if self._active_view == "back" else "front")

        sweep_dir = Path.home() / ".cnc_vector_studio" / "sweeps"
        out_png = sweep_dir / f"sweep_{sweep_shape}_{profile_kind}_{uuid.uuid4().hex[:6]}.png"
        generate_two_rail_sweep_png(
            out_png,
            sweep_shape=sweep_shape,
            profile_kind=profile_kind,
            width_mm=width_mm,
            height_mm=height_mm,
            band_width_mm=band_width_mm,
        )
        self._push_undo()
        item = ReliefComponentItem(
            name=f"Sweep_{sweep_shape.title()}_{profile_kind.title()}",
            face=target_face,
            source_png_path=str(out_png),
            center_x_mm=round(cw * 0.5, 2),
            center_y_mm=round(ch * 0.5, 2),
            width_mm=round(float(width_mm), 2),
            height_mm=round(float(height_mm), 2),
            shape_height_mm=round(float(shape_height_mm), 2),
            combine_mode="merge_highest",
        )
        self._components.append(item)
        self.save_to_doc()
        self._refresh_list()
        self.list_comps.setCurrentRow(len(self._components) - 1)
        self.show_assembly_canvas_requested.emit()
        self.refresh_live_canvas()
        return item

    def open_extrude_weave_dialog(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle("Extrude & Weave 3D Component")
        form = QFormLayout(dlg)
        cb_pat = QComboBox()
        cb_pat.addItem("Basketweave Lattice", "basketweave")
        cb_pat.addItem("Diagonal Fishnet Rope", "fishnet")
        cb_pat.addItem("Cross Interlace Grid", "cross_interlace")
        cb_pat.addItem("2-Strand Rope Braid Border", "rope_braid")
        sp_w = QDoubleSpinBox()
        sp_w.setRange(20.0, 1200.0)
        sp_w.setValue(160.0)
        sp_w.setSuffix(" mm")
        sp_h = QDoubleSpinBox()
        sp_h.setRange(20.0, 1200.0)
        sp_h.setValue(160.0)
        sp_h.setSuffix(" mm")
        sp_pitch = QDoubleSpinBox()
        sp_pitch.setRange(6.0, 120.0)
        sp_pitch.setValue(22.0)
        sp_pitch.setSuffix(" mm")
        sp_sw = QDoubleSpinBox()
        sp_sw.setRange(2.0, 80.0)
        sp_sw.setValue(10.0)
        sp_sw.setSuffix(" mm")
        sp_z = QDoubleSpinBox()
        sp_z.setRange(0.5, 30.0)
        sp_z.setValue(4.0)
        sp_z.setSuffix(" mm")
        form.addRow("Weave Pattern:", cb_pat)
        form.addRow("Width:", sp_w)
        form.addRow("Height:", sp_h)
        form.addRow("Weave Pitch:", sp_pitch)
        form.addRow("Strand Width:", sp_sw)
        form.addRow("Peak Z Height:", sp_z)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.add_extrude_weave_component(
                pattern=str(cb_pat.currentData()),
                width_mm=float(sp_w.value()),
                height_mm=float(sp_h.value()),
                pitch_mm=float(sp_pitch.value()),
                strand_width_mm=float(sp_sw.value()),
                shape_height_mm=float(sp_z.value()),
            )

    def add_extrude_weave_component(
        self,
        *,
        pattern: str = "basketweave",
        width_mm: float = 160.0,
        height_mm: float = 160.0,
        pitch_mm: float = 22.0,
        strand_width_mm: float = 10.0,
        shape_height_mm: float = 4.0,
        face: str | None = None,
    ) -> ReliefComponentItem:
        """Generate a 16-bit Extrude & Weave component and add it to the active assembly with Undo/Redo."""
        import uuid
        from cnc_vector_studio.relief.component_assembly import generate_extrude_weave_png

        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else 300.0
        ch = float(sess.doc.physical_height_mm) if (sess and sess.doc and sess.doc.physical_height_mm) else 300.0
        target_face = face if face in ("front", "back") else ("back" if self._active_view == "back" else "front")

        out_png = Path.home() / ".cnc_vector_studio" / "weaves" / f"weave_{pattern}_{uuid.uuid4().hex[:6]}.png"
        generate_extrude_weave_png(
            out_png,
            pattern=pattern,
            width_mm=width_mm,
            height_mm=height_mm,
            pitch_mm=pitch_mm,
            strand_width_mm=strand_width_mm,
        )
        self._push_undo()
        item = ReliefComponentItem(
            name=f"Weave_{pattern.title()}",
            face=target_face,
            source_png_path=str(out_png),
            center_x_mm=round(cw * 0.5, 2),
            center_y_mm=round(ch * 0.5, 2),
            width_mm=round(float(width_mm), 2),
            height_mm=round(float(height_mm), 2),
            shape_height_mm=round(float(shape_height_mm), 2),
            combine_mode="merge_highest",
        )
        self._components.append(item)
        self.save_to_doc()
        self._refresh_list()
        self.list_comps.setCurrentRow(len(self._components) - 1)
        self.show_assembly_canvas_requested.emit()
        self.refresh_live_canvas()
        return item

    def add_component_from_preview_png(
        self,
        png_path: str,
        width_mm: float,
        height_mm: float,
        max_z_mm: float,
        face: str = "front",
    ) -> ReliefComponentItem:
        """Add a 16-bit 3D component created from a Toolpath Preview into 3D Assembly."""
        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else width_mm
        ch = float(sess.doc.physical_height_mm) if (sess and sess.doc and sess.doc.physical_height_mm) else height_mm
        self._push_undo()
        item = ReliefComponentItem(
            name=f"ToolpathPreview_{face.upper()}",
            face="back" if face == "back" else "front",
            source_png_path=str(png_path),
            center_x_mm=round(cw * 0.5, 2),
            center_y_mm=round(ch * 0.5, 2),
            width_mm=round(float(width_mm), 2),
            height_mm=round(float(height_mm), 2),
            shape_height_mm=round(max(0.5, float(max_z_mm)), 2),
            combine_mode="merge_highest",
        )
        self._components.append(item)
        self.save_to_doc()
        self._refresh_list()
        self.list_comps.setCurrentRow(len(self._components) - 1)
        self.show_assembly_canvas_requested.emit()
        self.refresh_live_canvas()
        return item

    def load_component_set_file(self, json_path: str | Path) -> list[ReliefComponentItem]:
        """Load an external `.component_set.json` preset into the active project."""
        items = load_component_set_json(json_path)
        if not items:
            return []
        self._push_undo()
        self._components = items
        self.save_to_doc()
        self._refresh_list()
        self.show_assembly_canvas_requested.emit()
        self.refresh_live_canvas()
        return item

    def load_component_set_dialog(self) -> None:
        from cnc_vector_studio.ui.dialog_dirs import get_last_dialog_dir, remember_dialog_dir

        path, _ = QFileDialog.getOpenFileName(
            self, "Load Component Set Preset", get_last_dialog_dir("assembly_set"), "Component Set (*.component_set.json *.json);;All Files (*)"
        )
        if path:
            remember_dialog_dir("assembly_set", path)
            self.load_component_set_file(path)

    def save_component_set_dialog(self) -> None:
        if not self._components:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Component Set Preset", "My_Components.component_set.json", "Component Set (*.component_set.json)"
        )
        if path:
            save_component_set_json(path, self._components)

    def align_selected(self, mode: str) -> None:
        c = self._selected_comp()
        sess = self._get_session()
        if c is None or c.locked or sess is None or sess.doc is None:
            return
        cw = float(getattr(sess.doc, "physical_width_mm", 300.0) or 300.0)
        ch = float(getattr(sess.doc, "physical_height_mm", 300.0) or 300.0)
        self._begin_edit_if_needed(c)
        if mode in ("cx", "both"):
            c.center_x_mm = round(cw * 0.5, 2)
        if mode in ("cy", "both"):
            c.center_y_mm = round(ch * 0.5, 2)
        self._sync_controls_from_comp(c)
        self.refresh_live_canvas()

    def _toggle_vis(self) -> None:
        c = self._selected_comp()
        if c is None:
            return
        self._push_undo()
        c.visible = not c.visible
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    def _on_lock_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        c = self._selected_comp()
        if c is None:
            return
        self._push_undo()
        c.locked = bool(checked)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    def _toggle_mirror_h(self) -> None:
        c = self._selected_comp()
        if c is None or c.locked:
            return
        self._push_undo()
        c.mirror_h = not c.mirror_h
        self.save_to_doc()
        self.refresh_live_canvas()

    def duplicate_selected(self) -> None:
        c = self._selected_comp()
        if c is None:
            return
        self._push_undo()
        d = copy.deepcopy(c.to_dict())
        d.pop("component_id", None)
        d["name"] = f"{c.name} Copy"
        d["center_x_mm"] = round(c.center_x_mm + 15.0, 1)
        d["center_y_mm"] = round(c.center_y_mm + 15.0, 1)
        d["locked"] = False
        self._components.append(ReliefComponentItem.from_dict(d))
        self.save_to_doc()
        self._refresh_list()
        self.list_comps.setCurrentRow(len(self._components) - 1)
        self.refresh_live_canvas()

    def delete_selected(self) -> None:
        row = self.list_comps.currentRow()
        if not (0 <= row < len(self._components)) or self._components[row].locked:
            return
        self._push_undo()
        self._components.pop(row)
        self.save_to_doc()
        self._refresh_list()
        self.refresh_live_canvas()

    # =========================================================================
    # PROJECT-DRIVEN COMPOSITING, EMPTY STATE, BAKE & EXPORT
    # =========================================================================

    def _read_project_setup_meta(self, sess: Any) -> dict[str, Any]:
        doc = sess.doc
        cw = max(1.0, float(getattr(doc, "physical_width_mm", 300.0) or 300.0))
        ch = max(1.0, float(getattr(doc, "physical_height_mm", 300.0) or 300.0))
        stock_t = float(getattr(doc, "stock_thickness_mm", 0.0) or 0.0)
        stock_provisional = True
        flip_axis = "x"
        job_type = "Single-Sided"
        try:
            setup = sess.get_two_sided_setup()
            if setup is not None:
                if getattr(setup, "stock_thickness_mm", None) and float(setup.stock_thickness_mm) > 0:
                    stock_t = float(setup.stock_thickness_mm)
                if getattr(setup, "flip_axis", None):
                    fa = str(setup.flip_axis).lower()
                    flip_axis = "y" if ("y" in fa or "top" in fa) else "x"
                if getattr(setup, "enabled", False) or getattr(setup, "two_sided", False):
                    job_type = "Two-Sided"
                    stock_provisional = False
        except Exception:
            pass
        if stock_t <= 0.1:
            stock_t = 25.0
            stock_provisional = True
        return {
            "canvas_w_mm": cw,
            "canvas_h_mm": ch,
            "stock_thickness_mm": stock_t,
            "stock_is_provisional": stock_provisional,
            "flip_axis": flip_axis,
            "job_type": job_type,
        }

    def compute_assembly(self) -> dict[str, Any] | None:
        sess = self._get_session()
        if sess is None or sess.doc is None:
            return None
        doc = sess.doc
        meta = self._read_project_setup_meta(sess)
        cw, ch = meta["canvas_w_mm"], meta["canvas_h_mm"]

        grid_w = 720
        grid_h = max(320, min(1200, int(round(grid_w * (ch / cw)))))
        mkey = (id(doc), len(getattr(doc, "paths", None) or []), round(cw, 1), round(ch, 1), grid_w, grid_h)
        if self._mask_cache.get("key") != mkey:
            masks = rasterize_project_geometry_masks(doc, grid_w, grid_h)
            self._mask_cache = {"key": mkey, **masks}

        asm = compose_two_sided_assembly(
            self._components,
            canvas_w_mm=cw,
            canvas_h_mm=ch,
            stock_thickness_mm=meta["stock_thickness_mm"],
            stock_is_provisional=meta["stock_is_provisional"],
            flip_axis=meta["flip_axis"],
            has_vector_boundary=self._mask_cache["has_vector_boundary"],
            openings_count=self._mask_cache["openings_count"],
            body_mask=self._mask_cache["body_mask"],
            holes_mask=self._mask_cache["holes_mask"],
            grid_w=grid_w,
            grid_h=grid_h,
            heightmap_cache=self._hmap_cache,
        )
        asm["outer_polys_mm"] = self._mask_cache["outer_polys_mm"]
        asm["hole_polys_mm"] = self._mask_cache["hole_polys_mm"]
        asm["job_type"] = meta["job_type"]
        self._last_assembly = asm

        # Update honest project summary & checks
        bnd_txt = (
            f"Cut Boundary: Present ({asm['openings_count']} openings)"
            if asm["has_vector_boundary"]
            else "No cut boundary defined (0 openings)"
        )
        prov_txt = " (Provisional)" if asm["stock_is_provisional"] else ""
        flip_txt = "Left↔Right (X)" if asm["flip_axis"] == "x" else "Top↔Bottom (Y)"
        self.lbl_project_summary.setText(
            f"Canvas: {cw:.0f} × {ch:.0f} mm · {bnd_txt}\n"
            f"Stock: {asm['stock_thickness_mm']:.1f} mm{prov_txt} · Flip: {flip_txt}"
        )

        has_any = bool(asm["has_any_component"])
        self.btn_bake.setEnabled(has_any)
        self.btn_bake.setText("Save Assembled 3D Relief to Project")
        if hasattr(self, "btn_go_simulate"):
            self.btn_go_simulate.setEnabled(has_any)
        self.btn_export.setEnabled(has_any)
        if self._canvas is not None and getattr(self._canvas, "orbit_mode", False):
            self._refresh_orbit_3d_view()

        if not has_any:
            self.lbl_thickness.setText(
                f"No components loaded yet ({asm['openings_count']} openings detected).\n"
                "Import 16-bit PNGs or load a Component Set to enable Bake & Export."
            )
        else:
            safe = "SAFE" if asm["safe_web_passed"] else "THIN WARNING (<6 mm)"
            ov_txt = f" · ⚠ {len(asm['hole_overlaps'])} opening overlap(s)" if asm["hole_overlaps"] else f" · {asm['openings_count']} openings (0 overlaps)"
            web_scope = "Overlap Web" if asm["has_two_sided_overlap"] else "Single-Side Min Web"
            self.lbl_thickness.setText(
                f"{web_scope}: {asm['min_remaining_wood_mm']:.2f} mm / {asm['stock_thickness_mm']:.1f} mm{prov_txt} ({safe})\n"
                f"Front: {asm['front_max_z_mm']:.2f} mm · Back: {asm['back_max_z_mm']:.2f} mm{ov_txt}"
            )
        return asm

    def refresh_live_canvas(self) -> None:
        asm = self.compute_assembly()
        if asm is None or self._canvas is None:
            return
        cw, ch = asm["canvas_w_mm"], asm["canvas_h_mm"]
        prov = " (Provisional)" if asm["stock_is_provisional"] else ""

        if not asm["has_any_component"]:
            bnd_line = (
                f"Cut Boundary: Present ({asm['openings_count']} openings detected)"
                if asm["has_vector_boundary"]
                else "No cut boundary defined (0 openings — relief-only preview)"
            )
            self._canvas.set_rendered_image(
                None,
                canvas_w_mm=cw,
                canvas_h_mm=ch,
                outer_polys_mm=asm["outer_polys_mm"],
                hole_polys_mm=asm["hole_polys_mm"],
                active_view=self._active_view,
                flip_axis=asm["flip_axis"],
                status_banner=f"3D ASSEMBLY · {cw:.0f} × {ch:.0f} mm · 0 Components Loaded",
                empty_state_title="3D Assembly — No Components Loaded",
                empty_state_body=(
                    f"Project Canvas: {cw:.0f} × {ch:.0f} mm · Stock: {asm['stock_thickness_mm']:.1f} mm{prov}\n"
                    f"{bnd_line}\n\n"
                    "Click '+ Import…' to place 16-bit relief PNGs, or 'Load Set…' to open a saved component set."
                ),
            )
            self._canvas.set_components([], "")
            return

        if self._active_view == "xray":
            rgb = render_thickness_xray_rgb(asm["remaining_wood_mm"], asm["body_mask"], asm["stock_thickness_mm"])
            banner = f"REMAINING WOOD X-RAY · Min Web: {asm['min_remaining_wood_mm']:.2f} mm{prov} (Target ≥ 6.0 mm)"
        elif self._active_view == "back":
            rgb = render_interactive_relief_rgb(asm["back_z_mm"], asm["back_body_mask"], width_mm=cw, light_mode="left", viewer_z_exaggeration=1.0)
            clip_rep = compute_z_clipping_report(asm["back_z_mm"], asm["stock_thickness_mm"])
            if clip_rep["clipped_px"] > 0 and clip_rep["clipped_mask"] is not None:
                rgb = rgb.copy()
                cm = clip_rep["clipped_mask"]
                rgb[cm, 0] = 244
                rgb[cm, 1] = 63
                rgb[cm, 2] = 94
            clip_tag = f" · ⚠ Z-CLIP ({clip_rep['max_z_mm']:.1f}>{asm['stock_thickness_mm']:.1f}mm)" if clip_rep["clipped_px"] > 0 else ""
            banner = f"3D ASSEMBLY (BACK) · Max Z: {asm['back_max_z_mm']:.2f} mm · Min Web: {asm['min_remaining_wood_mm']:.2f} mm{clip_tag}"
        else:
            rgb = render_interactive_relief_rgb(asm["front_z_mm"], asm["body_mask"], width_mm=cw, light_mode="left", viewer_z_exaggeration=1.0)
            clip_rep = compute_z_clipping_report(asm["front_z_mm"], asm["stock_thickness_mm"])
            if clip_rep["clipped_px"] > 0 and clip_rep["clipped_mask"] is not None:
                rgb = rgb.copy()
                cm = clip_rep["clipped_mask"]
                rgb[cm, 0] = 244
                rgb[cm, 1] = 63
                rgb[cm, 2] = 94
            clip_tag = f" · ⚠ Z-CLIP ({clip_rep['max_z_mm']:.1f}>{asm['stock_thickness_mm']:.1f}mm)" if clip_rep["clipped_px"] > 0 else ""
            banner = f"3D ASSEMBLY (FRONT) · Max Z: {asm['front_max_z_mm']:.2f} mm · Min Web: {asm['min_remaining_wood_mm']:.2f} mm{clip_tag}"

        self._canvas.set_rendered_image(
            rgb,
            canvas_w_mm=cw,
            canvas_h_mm=ch,
            outer_polys_mm=asm["outer_polys_mm"],
            hole_polys_mm=asm["hole_polys_mm"],
            active_view=self._active_view,
            flip_axis=asm["flip_axis"],
            status_banner=banner,
            empty_state_title="",
            empty_state_body="",
        )
        sel = self._selected_comp()
        self._canvas.set_components(self._components, sel.component_id if sel else "")

    def update_cursor_mm(self, x_mm: float, y_mm: float) -> None:
        asm = self._last_assembly
        if asm is None or self._canvas is None or not asm["has_any_component"]:
            return
        h, w = asm["front_z_mm"].shape[:2]
        ix = max(0, min(w - 1, int(round((x_mm / asm["canvas_w_mm"]) * (w - 1)))))
        iy = max(0, min(h - 1, int(round((y_mm / asm["canvas_h_mm"]) * (h - 1)))))
        fz = float(asm["front_z_mm"][iy, ix])
        bx = ix if str(asm["flip_axis"]).lower().startswith("y") else (w - 1 - ix)
        by = (h - 1 - iy) if str(asm["flip_axis"]).lower().startswith("y") else iy
        bz = float(asm["back_z_mm"][by, bx])
        rem = float(asm["remaining_wood_mm"][iy, ix])
        self._canvas.set_cursor_text(f"X {x_mm:.1f}, Y {y_mm:.1f} mm | Front Z: {fz:.2f} | Back Z: {bz:.2f} | Web: {rem:.1f} mm")

    def bake_to_project(self) -> dict[str, Any] | None:
        from cnc_vector_studio.relief.component_assembly import persist_assembled_relief_to_doc

        asm = self.compute_assembly()
        sess = self._get_session()
        if asm is None or not asm["has_any_component"] or sess is None or sess.doc is None:
            return None
        self._push_undo()
        self.save_to_doc(mark_unbaked=False, bump_rev=False)
        wdir_val = getattr(sess, "work_dir", None) or getattr(sess, "workspace_dir", None)
        meta = persist_assembled_relief_to_doc(sess.doc, wdir_val, asm)
        self.assembly_changed.emit()
        self.lbl_thickness.setText(
            f"✓ RELIEF SAVED (Rev A{meta['assembly_rev']}) · Front {asm['front_max_z_mm']:.2f} mm · Back {asm['back_max_z_mm']:.2f} mm · "
            f"Min Solid Wood: {asm['min_remaining_wood_mm']:.2f} mm"
        )
        self.btn_bake.setText("✓ Assembled 3D Relief Saved")
        if hasattr(self, "btn_go_simulate"):
            self.btn_go_simulate.setEnabled(True)
        self._show_confirm_toast(
            f"✓ Saved Assembled 3D Relief (Rev A{meta['assembly_rev']})! Next step: click 'Next: Generate & Simulate Carved Wood →' below.",
            kind="apply",
        )
        return asm

    def open_toolpaths_and_simulate(self) -> None:
        asm = self.bake_to_project()
        win = self.window()
        if win is None:
            return
        target_face = "back" if (asm and asm.get("back_has_any") and not asm.get("front_has_any")) else self._active_view
        if target_face not in ("front", "back"):
            target_face = "back" if (asm and asm.get("back_has_any")) else "front"
        if hasattr(win, "workspace_redesign") and hasattr(win.workspace_redesign, "open_preview_toolpaths_workspace"):
            win.workspace_redesign.open_preview_toolpaths_workspace()
        if hasattr(win, "toolpath_preview_panel") and hasattr(win.toolpath_preview_panel, "run_assembled_carved_wood_preview"):
            win.toolpath_preview_panel.run_assembled_carved_wood_preview(face=target_face)

    def export_assembled_dialog(self) -> None:
        asm = self.compute_assembly()
        if asm is None or not asm["has_any_component"]:
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Folder for Assembled 16-Bit PNG + STL Export")
        if not dest:
            return
        sess = self._get_session()
        stem = Path(sess.doc.project_name).stem if (sess and sess.doc and getattr(sess.doc, "project_name", "")) else "Assembled_Project"
        res = export_assembled_faces(asm, Path(dest), stem=stem)
        parts = []
        if "front" in res:
            parts.append(f"Front diff {res['front']['max_png_stl_diff_mm']:.4f} mm")
        if "back" in res:
            parts.append(f"Back diff {res['back']['max_png_stl_diff_mm']:.4f} mm")
        self.lbl_thickness.setText(f"Exported 16-bit PNG + STL ({', '.join(parts)})")

    # =========================================================================
    # 3D MODELING UTILITIES: VECTOR BOUNDARY (#14), SCALE Z (#15), CLIPART (#16), SLICE Z (#17)
    # =========================================================================

    def create_vector_boundary_for_selected(self) -> Any | None:
        """1-Click Create Vector Boundary around the selected 3D component (#14)."""
        comp = self._selected_comp()
        if comp is None and self._components:
            comp = self._components[0]
        sess = self._get_session()
        if comp is None or sess is None or sess.doc is None:
            self.lbl_thickness.setText("Select a 3D component first to create a vector boundary.")
            return None
        cw = float(sess.doc.physical_width_mm or 300.0)
        ch = float(sess.doc.physical_height_mm or 300.0)
        mpp = max(1e-4, float(getattr(sess.doc, "mm_per_px", 1.0) or 1.0))
        rec = extract_component_vector_boundary(comp, width_mm=cw, height_mm=ch, mm_per_px=mpp)
        if rec is None:
            self.lbl_thickness.setText("Could not trace silhouette boundary for this 3D component.")
            return None
        self.vector_boundary_created.emit(rec)
        self.lbl_thickness.setText(f"Created 2D Vector Boundary around '{comp.name}' ({len(rec.subpaths)} contour(s)).")
        return rec

    def scale_all_components_z_to_max(self, target_max_z_mm: float) -> bool:
        """Programmatic Z-height scaler (#15) that scales all components on the active face to target_max_z_mm."""
        asm = self._last_assembly or self.compute_assembly()
        if asm is None:
            return False
        face = "back" if self._active_view == "back" else "front"
        cur_max = float(asm["back_max_z_mm"] if face == "back" else asm["front_max_z_mm"])
        if cur_max <= 1e-4 or target_max_z_mm <= 0.1:
            return False
        factor = float(target_max_z_mm) / cur_max
        self._push_undo()
        for c in self._components:
            if c.face == face:
                c.shape_height_mm = round(max(0.2, float(c.shape_height_mm) * factor), 3)
                c.base_height_mm = round(float(c.base_height_mm) * factor, 3)
        self._save_to_session()
        self.refresh_live_canvas()
        self.assembly_changed.emit()
        self.lbl_thickness.setText(f"Scaled {face.upper()} 3D model height to {target_max_z_mm:.2f} mm (×{factor:.2f}).")
        return True

    def open_scale_z_dialog(self) -> None:
        """Scale Z Height of Model dialog (#15) with exact Max Z / Min Z vs. board thickness."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel
        asm = self._last_assembly or self.compute_assembly()
        if asm is None or not asm.get("has_any_component"):
            self.lbl_thickness.setText("Import a 3D component first to inspect/scale Z height.")
            return
        face = "back" if self._active_view == "back" else "front"
        z_arr = asm["back_z_mm"] if face == "back" else asm["front_z_mm"]
        rep = compute_z_clipping_report(z_arr, asm["stock_thickness_mm"])
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Scale Z Height ({face.upper()} Model)")
        form = QFormLayout(dlg)
        status = "⚠ EXCEEDS BOARD THICKNESS (clipped in red)" if rep["clipped_px"] > 0 else "✓ Fits safely inside material"
        lbl = QLabel(
            f"Board Thickness: {rep['board_mm']:.2f} mm\n"
            f"Current Max Z: {rep['max_z_mm']:.3f} mm · Min Z: {rep['min_z_mm']:.3f} mm\n"
            f"Status: {status}"
        )
        lbl.setWordWrap(True)
        form.addRow(lbl)
        sp_target = QDoubleSpinBox()
        sp_target.setRange(0.5, max(50.0, rep["board_mm"] * 2.0))
        sp_target.setDecimals(2)
        sp_target.setSuffix(" mm")
        sp_target.setValue(min(rep["max_z_mm"] or 4.0, max(0.5, rep["board_mm"] - 1.0)))
        form.addRow("Target Max Z Height:", sp_target)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.scale_all_components_z_to_max(float(sp_target.value()))

    def place_library_entry(self, entry: Any, *, face: str | None = None) -> list[ReliefComponentItem]:
        """Place a copy of a bundled or user clipart library entry into the current open project."""
        from cnc_vector_studio.relief.clipart_library import resolve_entry_asset_path
        from cnc_vector_studio.relief.component_assembly import encode_heightmap_01_b64

        asset_path = resolve_entry_asset_path(entry)
        if not asset_path.exists():
            return []
        added = self.import_component_files([asset_path], face=face)
        if not added:
            return []
        sess = self._get_session()
        cw = float(sess.doc.physical_width_mm) if (sess and sess.doc and sess.doc.physical_width_mm) else 300.0
        ch = float(sess.doc.physical_height_mm) if (sess and sess.doc and sess.doc.physical_height_mm) else 300.0
        item = added[0]
        item.name = str(entry.name)
        w_mm = float(entry.default_width_mm)
        h_mm = float(entry.default_height_mm)
        if w_mm > cw * 0.90 or h_mm > ch * 0.90:
            sc = min((cw * 0.85) / max(1.0, w_mm), (ch * 0.85) / max(1.0, h_mm))
            w_mm *= sc
            h_mm *= sc
        item.width_mm = round(w_mm, 1)
        item.height_mm = round(h_mm, 1)
        item.shape_height_mm = round(float(entry.default_relief_height_mm), 2)
        hm = load_heightmap_norm_01(asset_path)
        if hm is not None:
            item.embedded_heightmap_b64 = encode_heightmap_01_b64(hm)
        self.save_to_doc()
        self._refresh_list()
        self.compute_assembly()
        return [item]

    def _open_add_to_library_dialog(self, parent_dlg: QDialog, initial_file: Path | None = None) -> Any:
        """Dialog to add a 16-bit PNG/TIFF height map or STL/OBJ mesh into the persistent user clipart library."""
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import (
            QCheckBox,
            QComboBox,
            QDialog,
            QDialogButtonBox,
            QDoubleSpinBox,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QMessageBox,
            QPushButton,
            QVBoxLayout,
        )
        from cnc_vector_studio.relief.clipart_library import add_file_to_user_library, inspect_clipart_source

        src_path = initial_file
        if src_path is None:
            fp, _ = QFileDialog.getOpenFileName(
                parent_dlg,
                "Choose 16-bit Height Map (PNG/TIFF) or 3D Mesh (STL/OBJ)",
                str(Path.home()),
                "Relief Clipart (*.png *.webp *.tif *.tiff *.stl *.obj);;All Files (*)",
            )
            if not fp:
                return None
            src_path = Path(fp)

        dlg = QDialog(parent_dlg)
        dlg.setWindowTitle("Add to My Clipart Library")
        dlg.resize(560, 460)
        vl = QVBoxLayout(dlg)
        vl.setSpacing(10)

        note = QLabel(
            "Saves a copy into your persistent User Library (~/.cnc_vector_studio/user_clipart_library) "
            "so it stays available across all projects and app updates. Does not modify any open project."
        )
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #334155;")
        vl.addWidget(note)

        top_row = QHBoxLayout()
        lbl_thumb = QLabel()
        lbl_thumb.setFixedSize(128, 128)
        lbl_thumb.setStyleSheet("border: 1px solid #cbd5e1; border-radius: 6px; background: #f1f5f9;")
        top_row.addWidget(lbl_thumb)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        edit_name = QLineEdit(src_path.stem.replace("_", " ").replace("-", " ").title())
        combo_cat = QComboBox()
        combo_cat.setEditable(True)
        combo_cat.addItems(["My Clipart", "Medallions & Rosettes", "Wreaths & Borders", "Corners & Scrolls", "Religious & Crosses", "Custom"])
        lbl_file_info = QLabel("")
        lbl_file_info.setWordWrap(True)
        lbl_file_info.setStyleSheet("font-size: 11px; color: #0f172a;")
        form.addRow("Name:", edit_name)
        form.addRow("Category:", combo_cat)
        form.addRow("Detected File:", lbl_file_info)
        top_row.addLayout(form, 1)
        vl.addLayout(top_row)

        dim_form = QFormLayout()
        dim_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        spin_w = QDoubleSpinBox()
        spin_w.setRange(5.0, 2000.0)
        spin_w.setSuffix(" mm")
        spin_h = QDoubleSpinBox()
        spin_h.setRange(5.0, 2000.0)
        spin_h.setSuffix(" mm")
        spin_z = QDoubleSpinBox()
        spin_z.setRange(0.2, 100.0)
        spin_z.setValue(4.0)
        spin_z.setSuffix(" mm")
        chk_lock_aspect = QCheckBox("Lock W × H proportions")
        chk_lock_aspect.setChecked(True)

        combo_units = QComboBox()
        combo_units.addItem("Millimeters (mm)", "mm")
        combo_units.addItem("Inches (in)", "inch")
        combo_up = QComboBox()
        combo_up.addItem("Z-Up (Standard CNC)", "Z")
        combo_up.addItem("Y-Up → Z-Up", "Y")
        combo_up.addItem("X-Up → Z-Up", "X")

        is_mesh = src_path.suffix.lower() in (".stl", ".obj")
        dim_form.addRow("Physical Width:", spin_w)
        dim_form.addRow("Physical Height:", spin_h)
        dim_form.addRow("Max Relief Height (Z):", spin_z)
        dim_form.addRow("", chk_lock_aspect)
        if is_mesh:
            dim_form.addRow("Mesh Units:", combo_units)
            dim_form.addRow("Mesh Orientation:", combo_up)
        vl.addLayout(dim_form)

        aspect_ratio = [1.0]
        syncing_dim = [False]

        def _refresh_preview() -> None:
            try:
                info = inspect_clipart_source(
                    src_path,
                    mesh_units=str(combo_units.currentData() or "mm"),
                    mesh_up_axis=str(combo_up.currentData() or "Z"),
                )
            except Exception as exc:
                lbl_file_info.setText(f"<span style='color:#b91c1c;'>Error: {exc}</span>")
                return
            rgb = info["thumb_rgb"]
            h_i, w_i = rgb.shape[:2]
            qimg = QImage(rgb.data, w_i, h_i, w_i * 3, QImage.Format.Format_RGB888).copy()
            lbl_thumb.setPixmap(QPixmap.fromImage(qimg))

            syncing_dim[0] = True
            dw = float(info["detected_w_mm"])
            dh = float(info["detected_h_mm"])
            dz = float(info["detected_z_mm"])
            aspect_ratio[0] = dh / max(1e-3, dw)
            spin_w.setValue(dw)
            spin_h.setValue(dh)
            spin_z.setValue(max(0.5, min(50.0, dz)))
            syncing_dim[0] = False

            if info["kind"] == "heightmap":
                px = info["dimensions_px"]
                lbl_file_info.setText(
                    f"{info['file_format']} · <b>{info['bit_depth']}</b> ({info['channels']} ch) · "
                    f"{px[0]} × {px[1]} px · Raw {info['raw_min']}–{info['raw_max']}"
                )
            else:
                lbl_file_info.setText(
                    f"{info['file_format']} Mesh · Detected: <b>{dw:.1f} × {dh:.1f} × {dz:.1f} mm</b>"
                )

        def _on_w_changed(val: float) -> None:
            if syncing_dim[0] or not chk_lock_aspect.isChecked():
                return
            syncing_dim[0] = True
            spin_h.setValue(round(val * aspect_ratio[0], 2))
            syncing_dim[0] = False

        def _on_h_changed(val: float) -> None:
            if syncing_dim[0] or not chk_lock_aspect.isChecked():
                return
            syncing_dim[0] = True
            spin_w.setValue(round(val / max(1e-3, aspect_ratio[0]), 2))
            syncing_dim[0] = False

        spin_w.valueChanged.connect(_on_w_changed)
        spin_h.valueChanged.connect(_on_h_changed)
        combo_units.currentIndexChanged.connect(_refresh_preview)
        combo_up.currentIndexChanged.connect(_refresh_preview)
        _refresh_preview()

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save_btn = btns.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Save to My Library")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        vl.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        try:
            return add_file_to_user_library(
                src_path,
                name=edit_name.text().strip() or src_path.stem,
                category=combo_cat.currentText().strip() or "My Clipart",
                width_mm=float(spin_w.value()),
                height_mm=float(spin_h.value()),
                relief_height_mm=float(spin_z.value()),
                mesh_units=str(combo_units.currentData() or "mm"),
                mesh_up_axis=str(combo_up.currentData() or "Z"),
            )
        except Exception as exc:
            QMessageBox.warning(parent_dlg, "Add to Library Failed", str(exc))
            return None

    def open_clipart_browser_dialog(self) -> None:
        """Reusable Bundled + Persistent User Clipart & 16-bit Height Maps Browser."""
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QIcon, QImage, QPixmap
        from PySide6.QtWidgets import (
            QComboBox,
            QDialog,
            QFileDialog,
            QHBoxLayout,
            QInputDialog,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QMessageBox,
            QPushButton,
            QVBoxLayout,
        )
        from cnc_vector_studio.relief.clipart_library import (
            export_user_library_zip,
            import_user_library_zip,
            load_bundled_entries,
            load_user_entries,
            remove_user_entry,
            rename_or_recategorize_user_entry,
            resolve_entry_asset_path,
            resolve_entry_thumb_path,
        )

        dlg = QDialog(self)
        dlg.setWindowTitle("Clipart & 16-bit Height Maps Library")
        dlg.resize(780, 580)
        vl = QVBoxLayout(dlg)
        vl.setSpacing(8)

        # Top filter & library action bar
        top = QHBoxLayout()
        top.addWidget(QLabel("Library:"))
        combo_scope = QComboBox()
        combo_scope.addItems(["All Clipart", "Built-in Samples (Protected)", "My User Library"])
        top.addWidget(combo_scope)

        top.addWidget(QLabel("Category:"))
        combo_cat = QComboBox()
        top.addWidget(combo_cat, 1)

        btn_add_lib = QPushButton("Add to My Library…")
        btn_add_lib.setToolTip("Save your own 16-bit PNG/TIFF height map or STL/OBJ mesh into your persistent User Library.")
        btn_add_lib.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:5px 10px;")
        top.addWidget(btn_add_lib)

        btn_browse_folder = QPushButton("Browse Folder…")
        btn_browse_folder.setToolTip("Inspect a one-off local folder without adding items to your library.")
        top.addWidget(btn_browse_folder)
        vl.addLayout(top)

        lw = QListWidget()
        lw.setViewMode(QListWidget.ViewMode.IconMode)
        lw.setIconSize(QSize(104, 104))
        lw.setResizeMode(QListWidget.ResizeMode.Adjust)
        lw.setSpacing(10)
        vl.addWidget(lw, 1)

        lbl_specs = QLabel("Select an item to inspect its format, bit depth, size, and license.")
        lbl_specs.setWordWrap(True)
        lbl_specs.setStyleSheet(
            "font-size: 11px; color: #0f172a; background: #f8fafc; "
            "border: 1px solid #cbd5e1; border-radius: 5px; padding: 7px 9px;"
        )
        vl.addWidget(lbl_specs)

        # Organize / Export / Place row
        bot = QHBoxLayout()
        btn_rename = QPushButton("Rename / Category…")
        btn_remove = QPushButton("Remove")
        btn_export_lib = QPushButton("Export Library…")
        btn_import_lib = QPushButton("Import Library…")
        bot.addWidget(btn_rename)
        bot.addWidget(btn_remove)
        bot.addWidget(btn_export_lib)
        bot.addWidget(btn_import_lib)
        bot.addStretch(1)

        btn_place = QPushButton("Place in Current Project")
        btn_place.setToolTip("Insert an editable copy into the currently open project (saved inside the .cncvector file).")
        btn_place.setStyleSheet("background:#0284c7; color:white; font-weight:700; padding:6px 12px;")
        btn_cls = QPushButton("Close")
        bot.addWidget(btn_place)
        bot.addWidget(btn_cls)
        vl.addLayout(bot)

        state: dict[str, Any] = {"entries": [], "folder_mode": False}

        def _reload_library(select_id: str | None = None) -> None:
            state["folder_mode"] = False
            builtin = load_bundled_entries()
            user = load_user_entries()
            all_entries = builtin + user
            state["entries"] = all_entries

            prev_cat = combo_cat.currentText() or "All Categories"
            cats = sorted({e.category for e in all_entries if e.category})
            combo_cat.blockSignals(True)
            combo_cat.clear()
            combo_cat.addItem("All Categories")
            for c in cats:
                combo_cat.addItem(c)
            c_idx = combo_cat.findText(prev_cat)
            combo_cat.setCurrentIndex(c_idx if c_idx >= 0 else 0)
            combo_cat.blockSignals(False)

            _populate_list(select_id=select_id)

        def _populate_list(select_id: str | None = None) -> None:
            lw.clear()
            scope = combo_scope.currentText()
            cat = combo_cat.currentText()
            row_to_sel = 0
            idx = 0
            for e in state["entries"]:
                if scope == "Built-in Samples (Protected)" and e.source != "builtin":
                    continue
                if scope == "My User Library" and e.source != "user":
                    continue
                if cat and cat != "All Categories" and e.category != cat:
                    continue
                tag = "[Built-in]" if e.source == "builtin" else "[My Library]"
                it = QListWidgetItem(f"{e.name}\n{tag}")
                it.setData(Qt.ItemDataRole.UserRole, ("entry", e))
                tp = resolve_entry_thumb_path(e)
                if tp.exists():
                    it.setIcon(QIcon(str(tp)))
                else:
                    ap = resolve_entry_asset_path(e)
                    rgb = render_clipart_thumbnail_rgb(ap, size=104)
                    if rgb is not None:
                        h_i, w_i = rgb.shape[:2]
                        qimg = QImage(rgb.data, w_i, h_i, w_i * 3, QImage.Format.Format_RGB888).copy()
                        it.setIcon(QIcon(QPixmap.fromImage(qimg)))
                lw.addItem(it)
                if select_id and e.entry_id == select_id:
                    row_to_sel = idx
                idx += 1
            if lw.count() > 0:
                lw.setCurrentRow(row_to_sel)
            _on_sel_changed()

        def _on_sel_changed() -> None:
            it = lw.currentItem()
            if it is None:
                lbl_specs.setText("No clipart selected. Click <b>Add to My Library…</b> to add your own 16-bit PNG/TIFF or STL/OBJ.")
                btn_rename.setEnabled(False)
                btn_remove.setEnabled(False)
                btn_place.setEnabled(False)
                return
            kind, payload = it.data(Qt.ItemDataRole.UserRole)
            btn_place.setEnabled(True)
            if kind == "folder_file":
                fpath = Path(payload)
                btn_rename.setEnabled(False)
                btn_remove.setEnabled(False)
                lbl_specs.setText(f"<b>{fpath.name}</b> · Local folder file ({fpath.stat().st_size // 1024} KB)")
                return
            e = payload
            is_user = e.source == "user"
            btn_rename.setEnabled(is_user)
            btn_remove.setEnabled(is_user)
            if not is_user:
                btn_rename.setToolTip("Built-in CC0 samples are protected.")
                btn_remove.setToolTip("Built-in CC0 samples cannot be deleted.")
            else:
                btn_rename.setToolTip("Rename or change category of this custom library item.")
                btn_remove.setToolTip("Remove this item from your persistent User Library.")
            px_txt = f"{e.dimensions_px[0]} × {e.dimensions_px[1]} px · " if e.dimensions_px else ""
            src_badge = "Built-in Sample (Protected)" if e.source == "builtin" else "My User Library (Persistent)"
            url_txt = f" · Source: {e.source_url}" if e.source_url else ""
            lbl_specs.setText(
                f"<b>{e.name}</b> · Category: {e.category} · <i>{src_badge}</i><br>"
                f"Format: {e.file_format} (<b>{e.bit_depth}</b>) · {px_txt}"
                f"Default Size: <b>{e.default_width_mm:.1f} × {e.default_height_mm:.1f} × {e.default_relief_height_mm:.1f} mm</b><br>"
                f"License: {e.license_text}{url_txt}"
            )

        lw.currentItemChanged.connect(lambda _c, _p: _on_sel_changed())
        combo_scope.currentIndexChanged.connect(lambda: _populate_list())
        combo_cat.currentIndexChanged.connect(lambda: _populate_list())

        def _on_add_to_lib() -> None:
            added = self._open_add_to_library_dialog(dlg)
            if added is not None:
                combo_scope.setCurrentIndex(0)
                _reload_library(select_id=added.entry_id)

        def _on_rename() -> None:
            it = lw.currentItem()
            if it is None:
                return
            kind, e = it.data(Qt.ItemDataRole.UserRole)
            if kind != "entry" or e.source != "user":
                return
            new_name, ok1 = QInputDialog.getText(dlg, "Rename Clipart", "Name:", text=e.name)
            if not ok1 or not new_name.strip():
                return
            new_cat, ok2 = QInputDialog.getText(dlg, "Category", "Category:", text=e.category)
            if not ok2:
                return
            rename_or_recategorize_user_entry(e.entry_id, new_name, new_cat)
            _reload_library(select_id=e.entry_id)

        def _on_remove() -> None:
            it = lw.currentItem()
            if it is None:
                return
            kind, e = it.data(Qt.ItemDataRole.UserRole)
            if kind != "entry" or e.source != "user":
                return
            if QMessageBox.question(dlg, "Remove Clipart", f"Remove '{e.name}' from My User Library?") == QMessageBox.StandardButton.Yes:
                remove_user_entry(e.entry_id)
                _reload_library()

        def _on_export_lib() -> None:
            fp, _ = QFileDialog.getSaveFileName(dlg, "Export My Clipart Library", str(Path.home() / "CNC_Vector_Studio_Clipart_Library.zip"), "Zip Archive (*.zip)")
            if not fp:
                return
            count = export_user_library_zip(Path(fp))
            QMessageBox.information(dlg, "Library Exported", f"Exported {count} user clipart item(s) to:\n{fp}")

        def _on_import_lib() -> None:
            fp, _ = QFileDialog.getOpenFileName(dlg, "Import Clipart Library Archive", str(Path.home()), "Zip Archive (*.zip)")
            if not fp:
                return
            try:
                count = import_user_library_zip(Path(fp))
                _reload_library()
                QMessageBox.information(dlg, "Library Imported", f"Imported {count} clipart item(s) into your persistent User Library.")
            except Exception as exc:
                QMessageBox.warning(dlg, "Import Failed", str(exc))

        def _on_browse_folder() -> None:
            d = QFileDialog.getExistingDirectory(dlg, "Browse Local Clipart Folder", str(Path.home()))
            if not d:
                return
            folder = Path(d)
            lw.clear()
            exts = {".stl", ".obj", ".png", ".tif", ".tiff"}
            for f in sorted([p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in exts])[:60]:
                rgb = render_clipart_thumbnail_rgb(f, size=104)
                it = QListWidgetItem(f.stem)
                it.setData(Qt.ItemDataRole.UserRole, ("folder_file", str(f)))
                if rgb is not None:
                    h_i, w_i = rgb.shape[:2]
                    qimg = QImage(rgb.data, w_i, h_i, w_i * 3, QImage.Format.Format_RGB888).copy()
                    it.setIcon(QIcon(QPixmap.fromImage(qimg)))
                lw.addItem(it)
            if lw.count() > 0:
                lw.setCurrentRow(0)

        def _place() -> None:
            it = lw.currentItem()
            if it is None:
                return
            kind, payload = it.data(Qt.ItemDataRole.UserRole)
            if kind == "entry":
                self.place_library_entry(payload)
                dlg.accept()
            elif kind == "folder_file":
                self.import_component_files([payload])
                dlg.accept()

        btn_add_lib.clicked.connect(_on_add_to_lib)
        btn_rename.clicked.connect(_on_rename)
        btn_remove.clicked.connect(_on_remove)
        btn_export_lib.clicked.connect(_on_export_lib)
        btn_import_lib.clicked.connect(_on_import_lib)
        btn_browse_folder.clicked.connect(_on_browse_folder)
        btn_place.clicked.connect(_place)
        lw.itemDoubleClicked.connect(lambda _it: _place())
        btn_cls.clicked.connect(dlg.reject)

        _reload_library()
        dlg.exec()

    def open_slice_z_dialog(self) -> None:
        """Slice 3D Model into stackable horizontal Z-layers (#17)."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QLabel
        asm = self._last_assembly or self.compute_assembly()
        if asm is None or not asm.get("has_any_component"):
            self.lbl_thickness.setText("Import a 3D component first to slice into Z-layers.")
            return
        face = "back" if self._active_view == "back" else "front"
        z_arr = asm["back_z_mm"] if face == "back" else asm["front_z_mm"]
        z_max = float(np.max(z_arr)) if z_arr.size else 0.0
        dlg = QDialog(self)
        dlg.setWindowTitle("Slice 3D Model into Z-Layers")
        form = QFormLayout(dlg)
        form.addRow(QLabel(f"Active Face: {face.upper()} · Model Max Z: {z_max:.2f} mm"))
        sp_sl = QDoubleSpinBox()
        sp_sl.setRange(1.0, 200.0)
        sp_sl.setDecimals(2)
        sp_sl.setSuffix(" mm")
        sp_sl.setValue(max(2.0, round(z_max / 2.0, 2) if z_max > 4.0 else 18.0))
        form.addRow("Slice Thickness:", sp_sl)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose Output Folder for 3D Z-Slices", str(Path.home() / "Desktop"))
        if not out_dir:
            return
        files = slice_relief_into_z_layers(
            z_arr,
            width_mm=asm["canvas_w_mm"],
            height_mm=asm["canvas_h_mm"],
            slice_thickness_mm=float(sp_sl.value()),
            out_dir=out_dir,
            base_name=f"{face}_slice",
        )
        self.lbl_thickness.setText(f"Sliced {face.upper()} 3D model into {len(files)} Z-layer PNGs ({sp_sl.value():.1f} mm each).")
