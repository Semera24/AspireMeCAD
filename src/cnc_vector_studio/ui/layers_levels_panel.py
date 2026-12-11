"""Functional Collapsible Left Panel: 2D Layers Manager & 3D Levels Manager.

- Shows ONLY the relevant manager for the active view (2D Layers in 2D View, 3D Levels in 3D View)
  with a clean 1-click switch if the user wants the other.
- 2D Layers: Add, Rename, Show/Hide (preview only), Lock/Unlock (enforced edit protection),
  Select Objects, Move Selected to Layer, and Outer Profile / Through-Holes ownership tags.
- 3D Levels: Add, Rename, Show/Hide (live 3D preview update, never removes from machining),
  Lock/Unlock (enforced edit protection), Move Component to Level, and independent Front/Back
  selected-level memory.
"""
from __future__ import annotations

import dataclasses
import uuid
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.cam.two_sided_setup import ReliefLevelSpec, TwoSidedSetupSpec
from cnc_vector_studio.domain.models import LayerRecord, PathRecord
from cnc_vector_studio.geometry.path_edit import generate_clean_circle, rebuild_path_record
from cnc_vector_studio.relief.models import ReliefModelSpec


class LayersLevelsPanel(QWidget):
    """Collapsible Left Dock Panel hosting functional 2D Layers and 3D Levels managers."""

    layers_changed = Signal()          # Emitted when 2D layer visibility, lock, ownership, or paths change
    levels_changed = Signal()          # Emitted when 3D level visibility, lock, active level, or components change
    select_path_requested = Signal(int)
    show_in_2d_requested = Signal()
    open_round_shape_requested = Signal(str)  # active level_id
    status_message = Signal(str)

    def __init__(
        self,
        get_doc_cb: Callable[[], Any],
        get_setup_cb: Callable[[], TwoSidedSetupSpec | None],
        save_setup_cb: Callable[[TwoSidedSetupSpec], None],
        get_selected_path_idx_cb: Callable[[], int],
        get_active_face_cb: Callable[[], str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_doc = get_doc_cb
        self._get_setup = get_setup_cb
        self._save_setup = save_setup_cb
        self._get_selected_path_idx = get_selected_path_idx_cb
        self._get_active_face = get_active_face_cb

        self.setMinimumWidth(220)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Clean segmented switch: [2D Layers | 3D Levels]
        sw_row = QHBoxLayout()
        sw_row.setSpacing(4)
        self.btn_tab_layers = QPushButton("2D Layers")
        self.btn_tab_layers.setCheckable(True)
        self.btn_tab_layers.setChecked(True)
        self.btn_tab_levels = QPushButton("3D Levels")
        self.btn_tab_levels.setCheckable(True)
        tab_css = (
            "QPushButton { padding: 5px 8px; border-radius: 5px; font-weight: 600; font-size: 11px; "
            "background: #e2e8f0; color: #1e293b; border: 1px solid #cbd5e1; }"
            "QPushButton:checked { background: #1459d9; color: #ffffff; border: 1px solid #1459d9; }"
        )
        self.btn_tab_layers.setStyleSheet(tab_css)
        self.btn_tab_levels.setStyleSheet(tab_css)
        self.btn_tab_layers.clicked.connect(lambda: self.set_active_manager("layers"))
        self.btn_tab_levels.clicked.connect(lambda: self.set_active_manager("levels"))
        sw_row.addWidget(self.btn_tab_layers, 1)
        sw_row.addWidget(self.btn_tab_levels, 1)
        root.addLayout(sw_row)

        self.stack = QStackedWidget()

        # ---------------- PAGE 0: 2D LAYERS ----------------
        p_layers = QWidget()
        ll = QVBoxLayout(p_layers)
        ll.setContentsMargins(0, 2, 0, 0)
        ll.setSpacing(5)

        self.lbl_layers_hdr = QLabel("Active Layer receives new 2D vectors.\nHide/Show affects preview only (never CAM).")
        self.lbl_layers_hdr.setWordWrap(True)
        self.lbl_layers_hdr.setStyleSheet("font-size: 10px; color: #475569;")
        ll.addWidget(self.lbl_layers_hdr)

        from PySide6.QtWidgets import QCheckBox

        self.chk_hide_empty_layers = QCheckBox("Hide empty layers")
        self.chk_hide_empty_layers.setStyleSheet("font-size: 10px; color: #334155;")
        self.chk_hide_empty_layers.toggled.connect(lambda _c: self._apply_layer_empty_filter())
        ll.addWidget(self.chk_hide_empty_layers)

        self.list_layers = QListWidget()
        self.list_layers.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.list_layers.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_layers.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_layers.customContextMenuRequested.connect(self._on_layers_context_menu)
        self.list_layers.currentRowChanged.connect(self._on_layer_row_selected)
        ll.addWidget(self.list_layers, 1)

        r1 = QHBoxLayout()
        self.btn_ly_add = QPushButton("+ Add")
        self.btn_ly_rename = QPushButton("Rename")
        self.btn_ly_vis = QPushButton("Hide/Show")
        self.btn_ly_lock = QPushButton("Lock")
        self.btn_ly_add.clicked.connect(self._on_add_layer)
        self.btn_ly_rename.clicked.connect(self._on_rename_layer)
        self.btn_ly_vis.clicked.connect(self._on_toggle_layer_visible)
        self.btn_ly_lock.clicked.connect(self._on_toggle_layer_lock)
        for b in (self.btn_ly_add, self.btn_ly_rename, self.btn_ly_vis, self.btn_ly_lock):
            b.setStyleSheet("font-size: 10px; padding: 4px 5px;")
            r1.addWidget(b)
        ll.addLayout(r1)

        r2 = QHBoxLayout()
        self.btn_ly_select_objs = QPushButton("Highlight in 2D")
        self.btn_ly_move_sel = QPushButton("Move Selected")
        self.btn_ly_show_2d = QPushButton("Show 2D")
        self.btn_ly_select_objs.clicked.connect(self._on_select_layer_objects)
        self.btn_ly_move_sel.clicked.connect(self._on_move_selected_to_layer)
        self.btn_ly_show_2d.clicked.connect(self.show_in_2d_requested.emit)
        for b in (self.btn_ly_select_objs, self.btn_ly_move_sel, self.btn_ly_show_2d):
            b.setStyleSheet("font-size: 10px; padding: 4px 5px;")
            r2.addWidget(b)
        ll.addLayout(r2)

        self.btn_ly_new_vec = QPushButton("+ Add Closed Vector on Active Layer")
        self.btn_ly_new_vec.setStyleSheet("font-size: 10px; padding: 5px; background: #0f766e; color: white; font-weight: 600; border-radius: 4px;")
        self.btn_ly_new_vec.clicked.connect(self._on_add_vector_on_active_layer)
        ll.addWidget(self.btn_ly_new_vec)

        self.lbl_ly_feedback = QLabel("")
        self.lbl_ly_feedback.setWordWrap(True)
        self.lbl_ly_feedback.setStyleSheet("font-size: 10px; color: #0369a1; font-weight: 600;")
        ll.addWidget(self.lbl_ly_feedback)
        self.stack.addWidget(p_layers)

        # ---------------- PAGE 1: 3D LEVELS ----------------
        p_levels = QWidget()
        vl = QVBoxLayout(p_levels)
        vl.setContentsMargins(0, 2, 0, 0)
        vl.setSpacing(5)

        self.lbl_levels_face = QLabel("Active Face: FRONT\nHide/Show updates 3D preview only (never CAM).")
        self.lbl_levels_face.setWordWrap(True)
        self.lbl_levels_face.setStyleSheet("font-size: 10px; font-weight: 600;")
        vl.addWidget(self.lbl_levels_face)

        self.list_levels = QListWidget()
        self.list_levels.setMaximumHeight(170)
        self.list_levels.currentRowChanged.connect(self._on_level_row_selected)
        vl.addWidget(self.list_levels)

        lr1 = QHBoxLayout()
        self.btn_lv_add = QPushButton("+ Level")
        self.btn_lv_rename = QPushButton("Rename")
        self.btn_lv_vis = QPushButton("Vis")
        self.btn_lv_lock = QPushButton("Lock")
        self.btn_lv_add.clicked.connect(self._on_add_level)
        self.btn_lv_rename.clicked.connect(self._on_rename_level)
        self.btn_lv_vis.clicked.connect(self._on_toggle_level_visible)
        self.btn_lv_lock.clicked.connect(self._on_toggle_level_lock)
        for b in (self.btn_lv_add, self.btn_lv_rename, self.btn_lv_vis, self.btn_lv_lock):
            b.setStyleSheet("font-size: 10px; padding: 4px 5px;")
            lr1.addWidget(b)
        vl.addLayout(lr1)

        vl.addWidget(QLabel("Components on Selected Level:"))
        self.list_level_comps = QListWidget()
        self.list_level_comps.setMaximumHeight(110)
        vl.addWidget(self.list_level_comps)

        mv_row = QHBoxLayout()
        self.combo_move_target_level = QComboBox()
        self.btn_move_comp = QPushButton("Move Comp")
        self.btn_move_comp.setStyleSheet("font-size: 10px; padding: 4px 6px;")
        self.btn_move_comp.clicked.connect(self._on_move_component_to_level)
        mv_row.addWidget(self.combo_move_target_level, 1)
        mv_row.addWidget(self.btn_move_comp)
        vl.addLayout(mv_row)

        self.btn_lv_round_shape = QPushButton("+ Create 3D Round Shape...")
        self.btn_lv_round_shape.setStyleSheet("font-size: 10px; padding: 5px; background: #0f766e; color: white; font-weight: 600; border-radius: 4px;")
        self.btn_lv_round_shape.clicked.connect(self._on_create_round_shape_clicked)
        vl.addWidget(self.btn_lv_round_shape)

        self.lbl_lv_feedback = QLabel("")
        self.lbl_lv_feedback.setWordWrap(True)
        self.lbl_lv_feedback.setStyleSheet("font-size: 10px; color: #0369a1; font-weight: 600;")
        vl.addWidget(self.lbl_lv_feedback)
        vl.addStretch(1)
        self.stack.addWidget(p_levels)

        root.addWidget(self.stack, 1)

    def set_active_manager(self, which: str) -> None:
        is_levels = (which == "levels")
        self.btn_tab_layers.setChecked(not is_levels)
        self.btn_tab_levels.setChecked(is_levels)
        self.stack.setCurrentIndex(1 if is_levels else 0)

    def refresh(self) -> None:
        self._refresh_layers()
        self._refresh_levels()

    # =========================================================================
    # 2D LAYERS LOGIC
    # =========================================================================

    def _active_layer_id(self) -> str:
        doc = self._get_doc()
        setup = self._get_setup()
        if doc is None or not doc.layers:
            return ""
        lid = setup.active_2d_layer_id if setup else ""
        if lid and any(ly.layer_id == lid for ly in doc.layers):
            return lid
        return doc.layers[0].layer_id

    def is_layer_locked(self, layer_id: str) -> bool:
        doc = self._get_doc()
        if doc is None:
            return False
        for ly in (doc.layers or []):
            if ly.layer_id == layer_id:
                return bool(getattr(ly, "locked", False))
        return False

    def _refresh_layers(self) -> None:
        doc = self._get_doc()
        self.list_layers.blockSignals(True)
        self.list_layers.clear()
        if doc is None:
            self.list_layers.blockSignals(False)
            return

        active_lid = self._active_layer_id()
        # Count paths & identify which layer owns Outer Profile and Through-Holes
        path_counts: dict[str, int] = {}
        subpath_counts: dict[str, int] = {}
        for p in (doc.paths or []):
            path_counts[p.layer_id] = path_counts.get(p.layer_id, 0) + 1
            subpath_counts[p.layer_id] = subpath_counts.get(p.layer_id, 0) + len(p.subpaths)

        sel_row = 0
        for i, ly in enumerate(doc.layers or []):
            v_ic = "👁" if getattr(ly, "visible", True) else "○"
            l_ic = "🔒" if getattr(ly, "locked", False) else "  "
            a_ic = "★ " if ly.layer_id == active_lid else ""
            cnt = path_counts.get(ly.layer_id, 0)
            sp_cnt = subpath_counts.get(ly.layer_id, 0)
            own = ""
            if getattr(ly, "operation_role", "") == "cut" or "cut" in ly.layer_id.lower():
                holes_n = max(0, sp_cnt - 1)
                own = f" · Outer + {holes_n} Holes" if holes_n > 0 else " · Outer Profile"
            item = QListWidgetItem(f"{v_ic} {l_ic} {a_ic}{ly.name} ({cnt}){own}")
            item.setData(Qt.ItemDataRole.UserRole, ly.layer_id)
            self.list_layers.addItem(item)
            if ly.layer_id == active_lid:
                sel_row = i

        if self.list_layers.count() > 0:
            self.list_layers.setCurrentRow(sel_row)
        self.list_layers.blockSignals(False)

    def _selected_layer(self) -> LayerRecord | None:
        doc = self._get_doc()
        item = self.list_layers.currentItem()
        if doc is None or item is None:
            return None
        lid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        for ly in (doc.layers or []):
            if ly.layer_id == lid:
                return ly
        return None

    def _on_layer_row_selected(self, _row: int) -> None:
        ly = self._selected_layer()
        setup = self._get_setup()
        doc = self._get_doc()
        if ly is None or setup is None:
            return
        cnt = sum(1 for p in (doc.paths or []) if p.layer_id == ly.layer_id) if doc else 0
        if cnt == 0:
            self.lbl_ly_feedback.setText(
                f"'{ly.name}' is empty (0 vectors). Click '+ Add Closed Vector' or move selected vectors here."
            )
        else:
            self.lbl_ly_feedback.setText(
                f"'{ly.name}' owns {cnt} vector path(s). Click 'Highlight in 2D' to inspect."
            )
        if setup.active_2d_layer_id != ly.layer_id:
            setup.active_2d_layer_id = ly.layer_id
            self._save_setup(setup)
            self._refresh_layers()
            self.layers_changed.emit()

    def _apply_layer_empty_filter(self) -> None:
        hide_empty = bool(getattr(self, "chk_hide_empty_layers", None) and self.chk_hide_empty_layers.isChecked())
        for i in range(self.list_layers.count()):
            item = self.list_layers.item(i)
            if item is None:
                continue
            txt = item.text()
            is_empty = "(0)" in txt or "(0 objs)" in txt
            item.setHidden(hide_empty and is_empty)

    def _on_layers_context_menu(self, pos: Any) -> None:
        from PySide6.QtWidgets import QMenu

        item = self.list_layers.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self)
        act_dup = menu.addAction("Duplicate Layer")
        act_ren = menu.addAction("Rename Layer")
        chosen = menu.exec(self.list_layers.mapToGlobal(pos))
        if chosen == act_dup:
            self._on_duplicate_layer()
        elif chosen == act_ren:
            self._on_rename_layer()

    def _on_duplicate_layer(self) -> None:
        item = self.list_layers.currentItem()
        if item is None:
            return
        src_name = str(item.data(Qt.ItemDataRole.UserRole) or item.text().split(" (")[0]).strip()
        new_name = f"{src_name} Copy"
        self._on_add_layer(custom_name=new_name)
        self.lbl_ly_feedback.setText(f"✓ Duplicated layer '{src_name}' → '{new_name}'")

    def _on_add_layer(self, custom_name: str | None = None) -> LayerRecord | None:
        doc = self._get_doc()
        setup = self._get_setup()
        if doc is None or setup is None:
            return None
        name = custom_name
        if not name:
            name, ok = QInputDialog.getText(self, "New 2D Layer", "Layer name:", text=f"Layer {len(doc.layers) + 1}")
            if not ok or not name.strip():
                return None
        new_ly = LayerRecord(
            layer_id=f"layer_{uuid.uuid4().hex[:6]}",
            name=name.strip(),
            color="#0284c7",
            operation_role="engrave",
            visible=True,
            locked=False,
        )
        doc.layers = list(doc.layers) + [new_ly]
        setup.active_2d_layer_id = new_ly.layer_id
        self._save_setup(setup)
        self._refresh_layers()
        self.lbl_ly_feedback.setText(f"Added & activated layer '{new_ly.name}'.")
        self.layers_changed.emit()
        return new_ly

    def _replace_layer(self, old_ly: LayerRecord, **kwargs: Any) -> LayerRecord:
        doc = self._get_doc()
        new_ly = dataclasses.replace(old_ly, **kwargs)
        if doc is not None:
            doc.layers = [new_ly if x.layer_id == old_ly.layer_id else x for x in (doc.layers or [])]
        return new_ly

    def _on_rename_layer(self, custom_name: str | None = None) -> None:
        ly = self._selected_layer()
        if ly is None:
            return
        name = custom_name
        if not name:
            name, ok = QInputDialog.getText(self, "Rename 2D Layer", "New layer name:", text=ly.name)
            if not ok or not name.strip():
                return
        self._replace_layer(ly, name=name.strip())
        self._refresh_layers()
        self.layers_changed.emit()

    def _on_toggle_layer_visible(self) -> None:
        ly = self._selected_layer()
        if ly is None:
            return
        updated = self._replace_layer(ly, visible=not bool(getattr(ly, "visible", True)))
        self._refresh_layers()
        self.lbl_ly_feedback.setText(
            f"Layer '{updated.name}' preview {'SHOWN' if updated.visible else 'HIDDEN'} (CAM geometry unchanged)."
        )
        self.layers_changed.emit()

    def _on_toggle_layer_lock(self) -> None:
        ly = self._selected_layer()
        if ly is None:
            return
        updated = self._replace_layer(ly, locked=not bool(getattr(ly, "locked", False)))
        self._refresh_layers()
        self.lbl_ly_feedback.setText(
            f"Layer '{updated.name}' is now {'LOCKED (edits blocked)' if updated.locked else 'UNLOCKED'}."
        )
        self.layers_changed.emit()

    def _on_select_layer_objects(self) -> int:
        doc = self._get_doc()
        ly = self._selected_layer()
        if doc is None or ly is None:
            return -1
        for idx, p in enumerate(doc.paths or []):
            if p.layer_id == ly.layer_id:
                self.show_in_2d_requested.emit()
                self.select_path_requested.emit(idx)
                self.lbl_ly_feedback.setText(f"Highlighted owned contour(s) on '{ly.name}' in 2D View.")
                return idx
        self.lbl_ly_feedback.setText(
            f"'{ly.name}' has 0 vectors in this project. Use '+ Add Closed Vector' or move vectors here."
        )
        return -1

    def _on_move_selected_to_layer(self) -> bool:
        doc = self._get_doc()
        ly = self._selected_layer()
        sel_idx = self._get_selected_path_idx()
        if doc is None or ly is None or not (0 <= sel_idx < len(doc.paths or [])):
            self.lbl_ly_feedback.setText("Select a vector on canvas first to move it to this layer.")
            return False
        rec = doc.paths[sel_idx]
        if self.is_layer_locked(rec.layer_id):
            self.lbl_ly_feedback.setText("Blocked: source layer is LOCKED.")
            return False
        if bool(getattr(ly, "locked", False)):
            self.lbl_ly_feedback.setText(f"Blocked: target layer '{ly.name}' is LOCKED.")
            return False
        doc.paths = [
            dataclasses.replace(p, layer_id=ly.layer_id) if i == sel_idx else p
            for i, p in enumerate(doc.paths)
        ]
        self._refresh_layers()
        self.lbl_ly_feedback.setText(f"Moved selected vector to layer '{ly.name}'.")
        self.layers_changed.emit()
        return True

    def _on_add_vector_on_active_layer(self) -> int:
        doc = self._get_doc()
        if doc is None:
            return -1
        lid = self._active_layer_id()
        if self.is_layer_locked(lid):
            self.lbl_ly_feedback.setText("Blocked: active 2D layer is LOCKED. Unlock it before creating vectors.")
            return -1
        cx = float(doc.canvas_width_px) * 0.5
        cy = float(doc.canvas_height_px) * 0.5
        r_px = max(12.0, 20.0 / max(1e-4, float(doc.mm_per_px)))
        sp = generate_clean_circle(cx, cy, r_px)
        rec = rebuild_path_record(
            PathRecord(
                path_id=f"vec_{uuid.uuid4().hex[:6]}",
                subpaths=(sp,),
                layer_id=lid,
            ),
            [sp],
        )
        doc.paths = list(doc.paths) + [rec]
        new_idx = len(doc.paths) - 1
        self._refresh_layers()
        self.select_path_requested.emit(new_idx)
        self.lbl_ly_feedback.setText(f"Created closed vector on active layer '{lid}'.")
        self.layers_changed.emit()
        return new_idx

    # =========================================================================
    # 3D LEVELS LOGIC (Independent Front & Back Selected Level Memory!)
    # =========================================================================

    def active_level_for_face(self, face: str) -> ReliefLevelSpec | None:
        setup = self._get_setup()
        if setup is None or not setup.relief_levels:
            return None
        want_id = setup.active_back_level_id if face == "back" else setup.active_front_level_id
        for lv in setup.relief_levels:
            if lv.level_id == want_id and lv.face == face:
                return lv
        for lv in setup.relief_levels:
            if lv.face == face:
                return lv
        return setup.relief_levels[0]

    def is_level_locked(self, level_id: str) -> bool:
        setup = self._get_setup()
        if setup is None:
            return False
        for lv in (setup.relief_levels or []):
            if lv.level_id == level_id:
                return bool(lv.locked)
        return False

    def _refresh_levels(self) -> None:
        setup = self._get_setup()
        doc = self._get_doc()
        face = self._get_active_face()
        self.lbl_levels_face.setText(
            f"Active Face: {face.upper()} (remembered per face)\nHide/Show updates 3D preview only (never CAM)."
        )
        self.list_levels.blockSignals(True)
        self.list_levels.clear()
        self.combo_move_target_level.clear()
        if setup is None:
            self.list_levels.blockSignals(False)
            return

        rm = ReliefModelSpec.from_dict(getattr(doc, "relief_model", None)) if doc else None
        comp_counts: dict[str, int] = {}
        if rm:
            for c in rm.components:
                lid = c.level_id or ("lvl_back" if c.face == "back" else "lvl_front")
                comp_counts[lid] = comp_counts.get(lid, 0) + 1

        active_lv = self.active_level_for_face(face)
        active_id = active_lv.level_id if active_lv else ""
        sel_row = 0
        for i, lv in enumerate(setup.relief_levels):
            v_ic = "👁" if lv.visible else "○"
            l_ic = "🔒" if lv.locked else "  "
            a_ic = "★ " if lv.level_id == active_id else ""
            cnt = comp_counts.get(lv.level_id, 0)
            item = QListWidgetItem(f"{v_ic} {l_ic} {a_ic}[{lv.face.upper()}] {lv.name} ({cnt})")
            item.setData(Qt.ItemDataRole.UserRole, lv.level_id)
            self.list_levels.addItem(item)
            self.combo_move_target_level.addItem(f"[{lv.face.upper()}] {lv.name}", lv.level_id)
            if lv.level_id == active_id:
                sel_row = i

        if self.list_levels.count() > 0:
            self.list_levels.setCurrentRow(sel_row)
        self.list_levels.blockSignals(False)
        self._refresh_level_components()

    def _selected_level(self, setup: TwoSidedSetupSpec | None = None) -> ReliefLevelSpec | None:
        st = setup if setup is not None else self._get_setup()
        item = self.list_levels.currentItem()
        if st is None or item is None:
            return None
        lid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        for lv in st.relief_levels:
            if lv.level_id == lid:
                return lv
        return None

    def _refresh_level_components(self) -> None:
        doc = self._get_doc()
        lv = self._selected_level()
        self.list_level_comps.clear()
        if doc is None or lv is None:
            return
        rm = ReliefModelSpec.from_dict(getattr(doc, "relief_model", None))
        for c in rm.components:
            c_lid = c.level_id or ("lvl_back" if c.face == "back" else "lvl_front")
            if c_lid == lv.level_id:
                it = QListWidgetItem(f"{c.name} ({c.profile_kind})")
                it.setData(Qt.ItemDataRole.UserRole, c.component_id)
                self.list_level_comps.addItem(it)

    def _on_level_row_selected(self, _row: int) -> None:
        setup = self._get_setup()
        lv = self._selected_level(setup)
        if lv is None or setup is None:
            return
        changed = False
        if lv.face == "back":
            if setup.active_back_level_id != lv.level_id:
                setup.active_back_level_id = lv.level_id
                changed = True
        else:
            if setup.active_front_level_id != lv.level_id:
                setup.active_front_level_id = lv.level_id
                changed = True
        if changed:
            self._save_setup(setup)
            self._refresh_levels()
            self.levels_changed.emit()
        else:
            self._refresh_level_components()

    def _on_add_level(self, custom_name: str | None = None, face_override: str | None = None) -> ReliefLevelSpec | None:
        setup = self._get_setup()
        if setup is None:
            return None
        face = face_override if face_override in ("front", "back") else self._get_active_face()
        name = custom_name
        if not name:
            name, ok = QInputDialog.getText(
                self, "New 3D Level", f"Level name ({face.upper()}):", text=f"{face.capitalize()} Detail {len(setup.relief_levels) + 1}"
            )
            if not ok or not name.strip():
                return None
        new_lv = ReliefLevelSpec(
            level_id=f"lvl_{face}_{uuid.uuid4().hex[:5]}",
            name=name.strip(),
            face="back" if face == "back" else "front",
            visible=True,
            locked=False,
        )
        setup.relief_levels.append(new_lv)
        if new_lv.face == "back":
            setup.active_back_level_id = new_lv.level_id
        else:
            setup.active_front_level_id = new_lv.level_id
        self._save_setup(setup)
        self._refresh_levels()
        self.lbl_lv_feedback.setText(f"Added & activated 3D level '{new_lv.name}' ({new_lv.face.upper()}).")
        self.levels_changed.emit()
        return new_lv

    def _on_rename_level(self, custom_name: str | None = None) -> None:
        setup = self._get_setup()
        lv = self._selected_level(setup)
        if setup is None or lv is None:
            return
        name = custom_name
        if not name:
            name, ok = QInputDialog.getText(self, "Rename 3D Level", "New level name:", text=lv.name)
            if not ok or not name.strip():
                return
        lv.name = name.strip()
        self._save_setup(setup)
        self._refresh_levels()
        self.levels_changed.emit()

    def _on_toggle_level_visible(self) -> None:
        setup = self._get_setup()
        lv = self._selected_level(setup)
        if setup is None or lv is None:
            return
        lv.visible = not bool(lv.visible)
        self._save_setup(setup)
        self._refresh_levels()
        self.lbl_lv_feedback.setText(
            f"3D Level '{lv.name}' preview {'SHOWN' if lv.visible else 'HIDDEN'} (machining unchanged)."
        )
        self.levels_changed.emit()

    def _on_toggle_level_lock(self) -> None:
        setup = self._get_setup()
        lv = self._selected_level(setup)
        if setup is None or lv is None:
            return
        lv.locked = not bool(lv.locked)
        self._save_setup(setup)
        self._refresh_levels()
        self.lbl_lv_feedback.setText(f"3D Level '{lv.name}' is now {'LOCKED (edits blocked)' if lv.locked else 'UNLOCKED'}.")
        self.levels_changed.emit()

    def _on_move_component_to_level(self) -> bool:
        doc = self._get_doc()
        setup = self._get_setup()
        src_lv = self._selected_level()
        c_item = self.list_level_comps.currentItem()
        if doc is None or setup is None or src_lv is None or c_item is None:
            self.lbl_lv_feedback.setText("Select a component above to move it to another level.")
            return False
        if src_lv.locked:
            self.lbl_lv_feedback.setText(f"Blocked: source level '{src_lv.name}' is LOCKED.")
            return False
        tgt_id = str(self.combo_move_target_level.currentData() or "")
        tgt_lv = next((x for x in setup.relief_levels if x.level_id == tgt_id), None)
        if tgt_lv is None or tgt_lv.level_id == src_lv.level_id:
            return False
        if tgt_lv.locked:
            self.lbl_lv_feedback.setText(f"Blocked: target level '{tgt_lv.name}' is LOCKED.")
            return False

        cid = str(c_item.data(Qt.ItemDataRole.UserRole) or "")
        rm = ReliefModelSpec.from_dict(getattr(doc, "relief_model", None))
        moved = False
        for c in rm.components:
            if c.component_id == cid:
                c.level_id = tgt_lv.level_id
                c.face = tgt_lv.face
                moved = True
                break
        if moved:
            new_rm = rm.to_dict()
            if isinstance(doc.relief_model, dict) and "two_sided_setup" in doc.relief_model:
                new_rm["two_sided_setup"] = doc.relief_model["two_sided_setup"]
            doc.relief_model = new_rm
            self._refresh_levels()
            self.lbl_lv_feedback.setText(f"Moved component to '{tgt_lv.name}'.")
            self.levels_changed.emit()
        return moved

    def _on_create_round_shape_clicked(self) -> None:
        lv = self._selected_level() or self.active_level_for_face(self._get_active_face())
        if lv is None:
            return
        if lv.locked:
            self.lbl_lv_feedback.setText(f"Blocked: 3D Level '{lv.name}' is LOCKED. Unlock it first.")
            return
        self.open_round_shape_requested.emit(lv.level_id)
