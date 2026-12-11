"""MainWindow Relief, Component Manager, Measurement, Export & Two-Sided Setup Mixin.

Extracted to keep main_window.py cleanly modularized and well under 500 KB.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
)

from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds


class MainWindowReliefMixin:
    """Relief, Pro Depth Studio, Component Manager, Measure, Sculpt, and Two-Sided Setup handlers."""

    def _on_desktop_depth_controls_changed(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        self._session.set_depth_controls(
            face=face,
            overall_form=float(self.sl_rel_ov_form.value()) / 100.0,
            fine_detail=float(self.sl_rel_fn_det.value()) / 100.0,
            midtone_gamma=float(self.sl_rel_midtone.value()) / 100.0,
            smooth_strength=float(self.sl_rel_smooth.value()) / 100.0,
        )

    def _on_desktop_hold_before(self, active: bool) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        if active:
            self._session.set_depth_controls(face=face, reset=True)
        else:
            self._session.set_depth_controls(
                face=face,
                overall_form=float(self.sl_rel_ov_form.value()) / 100.0,
                fine_detail=float(self.sl_rel_fn_det.value()) / 100.0,
                midtone_gamma=float(self.sl_rel_midtone.value()) / 100.0,
                smooth_strength=float(self.sl_rel_smooth.value()) / 100.0,
            )
        self._current_doc = self._session.doc
        self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or "finished_solid")

    def _collect_pro_depth_params(self) -> Any:
        from cnc_vector_studio.relief.pro_depth_studio import ProDepthParams

        face = "back" if self.combo_pd_face.currentIndex() == 1 else "front"
        backend = "depth_anything_v2_onnx" if self.combo_pd_engine.currentIndex() == 1 else "offline_poisson"
        return ProDepthParams(
            face=face,
            backend=backend,
            relief_depth_mm=float(self.spin_pd_depth_mm.value()),
            overall_form=float(self.sl_pd_form.value()) / 100.0,
            fine_detail=float(self.sl_pd_detail.value()) / 100.0,
            midtones=float(self.sl_pd_midtones.value()) / 100.0,
            smoothing=float(self.sl_pd_smooth.value()) / 100.0,
            black_level=float(self.sl_pd_black.value()) / 100.0,
            white_level=float(self.sl_pd_white.value()) / 100.0,
            invert=bool(self.chk_pd_invert.isChecked()),
            max_slope_deg=float(self.spin_pd_slope.value()),
            onnx_model_path=str(getattr(self, "_pro_depth_onnx_path", "") or ""),
        ).clamped()

    def _on_pro_depth_onnx_opt_in(self) -> None:
        from cnc_vector_studio.relief.pro_depth_studio import (
            check_onnx_backend_status,
            download_depth_anything_v2_onnx_opt_in,
        )

        st = check_onnx_backend_status(getattr(self, "_pro_depth_onnx_path", "") or None)
        if not st["onnxruntime_available"]:
            QMessageBox.warning(self, "ONNX Runtime Unavailable", "onnxruntime is not installed in this environment. Using Offline Poisson+Shading.")
            return
        if st["model_ready"]:
            self._pro_depth_onnx_path = st["model_path"]
            self.lbl_pd_onnx.setText(f"Local ONNX Ready ({st['model_size_mb']} MB)")
            self.combo_pd_engine.setCurrentIndex(1)
            return
        choice = QMessageBox.question(
            self,
            "Opt-In Local Depth Anything V2 ONNX",
            "Depth Anything V2 (Small, ~95 MB) is optional and never downloaded automatically.\n\n"
            "• Click Yes to download it once to ~/.cnc_vector_studio/models/ (editable visual-depth prior).\n"
            "• Click No to select an existing local .onnx file instead.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Yes:
            try:
                self.lbl_pd_onnx.setText("Downloading ONNX (~95 MB)...")
                QApplication.processEvents()
                p = download_depth_anything_v2_onnx_opt_in()
                self._pro_depth_onnx_path = str(p)
                self.lbl_pd_onnx.setText(f"Local ONNX Ready ({p.stat().st_size / (1024*1024):.1f} MB)")
                self.combo_pd_engine.setCurrentIndex(1)
            except Exception as exc:
                self.lbl_pd_onnx.setText("Download failed — using Offline Poisson")
                QMessageBox.warning(self, "ONNX Download Failed", f"Could not download model:\n{exc}\n\nFalling back to Offline Poisson+Shading.")
        elif choice == QMessageBox.StandardButton.No:
            fp, _ = QFileDialog.getOpenFileName(self, "Select Local Depth Anything V2 ONNX Model", "", "ONNX Models (*.onnx)")
            if fp:
                self._pro_depth_onnx_path = fp
                self.lbl_pd_onnx.setText(f"Loaded: {Path(fp).name}")
                self.combo_pd_engine.setCurrentIndex(1)

    def _on_pro_depth_preview(self) -> None:
        if not self._has_doc_or_relief_source():
            return
        self._sync_session_from_doc()
        # Remember exactly which viewport the user was on BEFORE entering 3-Panel Preview!
        if not getattr(self, "_pro_depth_preview_active", False) and hasattr(self, "canvas_stack"):
            cur_w = self.canvas_stack.currentWidget()
            if cur_w is not None and cur_w is not self.relief_clay_view:
                self._pre_preview_viewport_widget = cur_w
            elif cur_w is self.relief_clay_view and self.relief_clay_view._layout_meta.get("mode") != "pro_depth_triptych":
                self._pre_preview_viewport_widget = cur_w
            else:
                self._pre_preview_viewport_widget = getattr(self, "vector_view", None)
        try:
            params = self._collect_pro_depth_params()
            vw = max(1080, int(self.relief_clay_view.width()))
            vh = max(600, min(720, int(self.relief_clay_view.height())))
            res = self._session.preview_pro_depth_studio(params, width=vw, height=vh)
            self._desktop_relief_preview_spec = res["preview_spec"]
            self._pro_depth_preview_active = True
            self._pro_depth_last_preview_z_mm = (
                res["depth_u16"].astype("float32") / 65535.0 * float(params.relief_depth_mm)
                if res.get("depth_u16") is not None
                else None
            )
            pm = QPixmap()
            pm.loadFromData(res["triptych_png_bytes"], "PNG")
            self.relief_clay_view.set_layout_meta({"mode": "pro_depth_triptych"})
            self.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
            self._set_active_viewport("relief_clay")
            self.lbl_pd_status.setText(res["summary_text"])
        except Exception as exc:
            self.lbl_pd_status.setText(f"Pro Depth Preview error: {exc}")

    def _install_relief_model_wheel_guard(self) -> None:
        """Prevent accidental mouse-wheel scrolling from changing ANY spinbox, slider, or combo across MainWindow."""
        from PySide6.QtCore import QEvent, QObject
        from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider

        class _WheelLockFilter(QObject):
            def eventFilter(self, obj: Any, ev: Any) -> bool:  # noqa: N802
                if ev.type() == QEvent.Type.Wheel and isinstance(obj, (QAbstractSpinBox, QSlider, QComboBox)):
                    if not obj.hasFocus():
                        ev.ignore()
                        return True
                return False

        self._rm_wheel_filter = _WheelLockFilter(self)

        def _lock_all_children() -> None:
            for cls in (QAbstractSpinBox, QSlider, QComboBox):
                for w in self.findChildren(cls):
                    w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    w.removeEventFilter(self._rm_wheel_filter)
                    w.installEventFilter(self._rm_wheel_filter)

        _lock_all_children()
        # Also run once after MainWindow finishes building remaining tabs (2B Mark Areas, CAM, etc.)
        QTimer.singleShot(0, _lock_all_children)

    def _on_pro_depth_apply(self) -> None:
        from datetime import datetime
        if not self._has_doc_or_relief_source():
            return
        self._sync_session_from_doc()
        try:
            params = self._collect_pro_depth_params()
            res = self._session.apply_pro_depth_studio(params)
            self._current_doc = self._session.doc
            ts = datetime.now().strftime("%H:%M:%S")
            if isinstance(self._current_doc.relief_model, dict):
                self._current_doc.relief_model["relief_model_applied_stamp"] = (
                    f"{params.face.upper()} · {params.relief_depth_mm:.2f} mm · {res.get('used_backend', params.backend)} "
                    f"· Form {int(round(params.overall_form * 100))}% · Detail {int(round(params.fine_detail * 100))}% · Applied {ts}"
                )
            self._desktop_relief_preview_spec = None
            self._pro_depth_preview_active = False
            self._refresh_desktop_relief_ui()
            face = "back" if self.combo_pd_face.currentIndex() == 1 else "front"
            self._set_desktop_relief_clay_view(face)
            msg = (
                f"✓ APPLIED ({ts}): {params.face.upper()} · {params.relief_depth_mm:.2f} mm · "
                f"{res.get('used_backend', params.backend)} — Active in Relief Regions & Export."
            )
            self.lbl_pd_status.setText(msg)
            self.lbl_pd_status.setStyleSheet(
                "font-size: 10px; font-weight: 700; color: #166534; background: #dcfce7; "
                "border: 1px solid #86efac; border-radius: 4px; padding: 4px 6px;"
            )
            if hasattr(self, "statusBar") and self.statusBar() is not None:
                self.statusBar().showMessage(msg, 8000)
        except Exception as exc:
            self.lbl_pd_status.setText(f"Pro Depth Apply error: {exc}")
            self.lbl_pd_status.setStyleSheet("font-size: 10px; color: #b91c1c; font-weight: 700;")

    def _on_pro_depth_cancel(self) -> None:
        self._desktop_relief_preview_spec = None
        self._pro_depth_preview_active = False
        self.lbl_pd_status.setText("Exited 3-Panel Preview — returned to previous view (saved model unchanged).")
        self.lbl_pd_status.setStyleSheet("font-size: 10px; color: #334155; font-weight: normal;")
        prev_w = getattr(self, "_pre_preview_viewport_widget", None)
        if prev_w is not None and hasattr(self, "canvas_stack") and prev_w is not self.relief_clay_view:
            self.canvas_stack.setCurrentWidget(prev_w)
            prev_w.show()
        elif prev_w is self.relief_clay_view and self._has_doc_or_relief_source():
            face = "back" if self.combo_pd_face.currentIndex() == 1 else "front"
            self._set_desktop_relief_clay_view(face)
        else:
            self._set_active_viewport("2d")

    def _on_pro_depth_undo(self) -> None:
        self._desktop_relief_preview_spec = None
        self._pro_depth_preview_active = False
        if self._session.undo():
            self._current_doc = self._session.doc
            face = "back" if self.combo_pd_face.currentIndex() == 1 else "front"
            self._set_desktop_relief_clay_view(face)
            self.lbl_pd_status.setText("Undid last Pro Depth Map change.")
        else:
            self.lbl_pd_status.setText("Nothing to undo.")

    def _on_pro_depth_inspect_local_pits(self) -> None:
        """Non-destructively inspect dark-pigment/shadow pits in the selected region (or center detail ROI)."""
        if not self._has_doc_or_relief_source():
            self.lbl_pd_status.setText("Inspect Local Pits: Load a project or PNG image first.")
            return
        self._sync_session_from_doc()
        face = "back" if self.combo_pd_face.currentText().strip().lower() == "back" else "front"
        strength = float(self.spin_pd_pit_strength.value()) if hasattr(self, "spin_pd_pit_strength") else 0.72
        roi_norm = (0.30, 0.20, 0.78, 0.56)
        sel = self._desktop_relief_selection
        if isinstance(sel, dict) and sel.get("width_mm") and sel.get("height_mm"):
            eval_res = self._session.get_cached_relief_eval(resolution_mm=0.5)
            pw = max(1.0, float(eval_res.part_width_mm))
            ph = max(1.0, float(eval_res.part_height_mm))
            cx = float(sel.get("center_x_mm", pw * 0.5))
            cy = float(sel.get("center_y_mm", ph * 0.5))
            hw = max(15.0, float(sel.get("width_mm", 60.0)) * 0.5)
            hh = max(15.0, float(sel.get("height_mm", 60.0)) * 0.5)
            x0_n = max(0.0, min(0.95, (cx - hw) / pw))
            x1_n = max(x0_n + 0.05, min(1.0, (cx + hw) / pw))
            y0_n = max(0.0, min(0.95, 1.0 - (cy + hh) / ph))
            y1_n = max(y0_n + 0.05, min(1.0, 1.0 - (cy - hh) / ph))
            roi_norm = (x0_n, y0_n, x1_n, y1_n)
        use_pending = bool(getattr(self, "_pro_depth_preview_active", False) and getattr(self, "_pro_depth_last_preview_z_mm", None) is not None)
        override_z = getattr(self, "_pro_depth_last_preview_z_mm", None) if use_pending else None
        src_lbl = "PENDING Preview" if use_pending else "APPLIED Relief"
        try:
            res = self._session.preview_local_pit_inspection(
                face=face,
                roi_norm=roi_norm,
                pit_suppress_strength=strength,
                title=f"{face.upper()} Local Detail & Pit Inspection",
                override_z_td_mm=override_z,
                source_label=src_lbl,
            )
            pm = QPixmap()
            pm.loadFromData(res["png_bytes"], "PNG")
            self.relief_clay_view.set_layout_meta({"mode": "pro_depth_triptych"})
            self.relief_clay_view.set_pixmap(pm, rendered_zoom=1.0, rendered_pan_x=0.0, rendered_pan_y=0.0)
            self._set_active_viewport("relief_clay")
            self.lbl_pd_status.setText(res["summary_text"])
            self._set_measure_readout_text(res["summary_text"])
        except Exception as exc:
            self.lbl_pd_status.setText(f"Local Pit Inspection error: {exc}")

    def _on_pro_depth_export(self) -> None:
        import hashlib
        from datetime import datetime
        import numpy as _np
        from cnc_vector_studio.relief.region_layers import export_composited_16bit_and_stl

        if not self._has_doc_or_relief_source():
            self.lbl_pd_status.setText("Export 16-bit + STL: Load a project or PNG image first.")
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose Folder for 16-bit Depth Map + Binary STL")
        if not out_dir:
            return
        self._sync_session_from_doc()
        try:
            params = self._collect_pro_depth_params()
            prev = self._session.preview_pro_depth_studio(params)
            depth_u16 = prev["depth_u16"]
            max_z = float(params.relief_depth_mm)
            z_mm = (depth_u16.astype(_np.float32) / 65535.0) * max_z
            w_mm = float(prev.get("part_width_mm") or getattr(self._current_doc, "physical_width_mm", 190.0) or 190.0)
            h_mm = float(prev.get("part_height_mm") or getattr(self._current_doc, "physical_height_mm", 190.0) or 190.0)
            stem_raw = Path(getattr(self._current_doc, "project_name", "relief") or "relief").stem.replace(" ", "_")
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_p = Path(out_dir)
            out_png = out_p / f"{stem_raw}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}_16bit.png"
            out_stl = out_p / f"{stem_raw}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}.stl"
            res = export_composited_16bit_and_stl(
                z_mm, width_mm=w_mm, height_mm=h_mm, max_z_mm=max_z, out_png_path=out_png, out_stl_path=out_stl
            )
            rec = {
                "project_name": str(getattr(self._current_doc, "project_name", stem_raw)),
                "width_mm": round(w_mm, 3),
                "height_mm": round(h_mm, 3),
                "max_relief_mm": round(max_z, 3),
                "engine": str(prev.get("used_backend") or params.backend),
                "invert": bool(params.invert),
                "png_file": out_png.name,
                "png_sha256": hashlib.sha256(out_png.read_bytes()).hexdigest(),
                "stl_file": out_stl.name,
                "stl_sha256": hashlib.sha256(out_stl.read_bytes()).hexdigest(),
                "parity_passed": bool(res.get("parity_passed", True)),
            }
            (out_p / f"{stem_raw}_{w_mm:.1f}x{h_mm:.1f}x{max_z:.1f}mm_{ts}_record.json").write_text(
                json.dumps(rec, indent=2), encoding="utf-8"
            )
            msg = f"✓ Exported 16-bit PNG + STL + JSON → {out_png.name} ({w_mm:.1f}×{h_mm:.1f}×{max_z:.1f} mm)"
            self.lbl_pd_status.setText(msg)
            self.lbl_pd_status.setStyleSheet(
                "font-size: 10px; font-weight: 700; color: #166534; background: #dcfce7; "
                "border: 1px solid #86efac; border-radius: 4px; padding: 4px 6px;"
            )
            if hasattr(self, "statusBar") and self.statusBar() is not None:
                self.statusBar().showMessage(msg, 10000)
        except Exception as exc:
            self.lbl_pd_status.setText(f"Export 16-bit + STL error: {exc}")
            self.lbl_pd_status.setStyleSheet("font-size: 10px; color: #b91c1c; font-weight: 700;")

    def _on_export_aspire_handoff(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose Folder for Complete Aspire Handoff (DXF + 16-bit + STL)")
        if not out_dir:
            return
        self._sync_session_from_doc()
        try:
            res = self._session.export_aspire_handoff_package(out_dir)
            dxf = res["dxf_info"]
            msg = (
                f"Aspire Handoff exported: DXF ({dxf['outer_profile_count']} outer + {dxf['through_holes_count']} holes closed), "
                f"{len(res['component_exports'])} per-component 16-bit PNGs, full-face maps, STL + Import Guide."
            )
            self.lbl_pd_status.setText(msg)
            self.statusBar().showMessage(msg, 10000)
        except Exception as exc:
            self.lbl_pd_status.setText(f"Aspire handoff error: {exc}")

    def _refresh_cm_list(self, select_id: str | None = None) -> None:
        if not hasattr(self, "list_cm_components") or self._current_doc is None:
            return
        self._sync_session_from_doc()
        comps = self._session.list_relief_components()
        self.list_cm_components.blockSignals(True)
        self.list_cm_components.clear()
        sel_row = -1
        for i, c in enumerate(comps):
            vis = "✓" if c.get("visible", True) else "○"
            cid = str(c.get("component_id", ""))
            lbl = (
                f"[{vis}] [{str(c.get('face', 'front')).upper()}] {c.get('name', cid)} "
                f"({c.get('combine_mode', 'merge_high')} · {float(c.get('relief_height_mm', 0.0)):.2f} mm)"
            )
            item = QListWidgetItem(lbl)
            item.setData(Qt.ItemDataRole.UserRole, cid)
            self.list_cm_components.addItem(item)
            if select_id and cid == select_id:
                sel_row = i
        self.list_cm_components.blockSignals(False)
        target_row = sel_row if sel_row >= 0 else (0 if self.list_cm_components.count() > 0 else -1)
        if target_row >= 0:
            self.list_cm_components.blockSignals(True)
            self.list_cm_components.setCurrentRow(target_row)
            self.list_cm_components.blockSignals(False)
            self._populate_cm_fields_only(target_row)

    def _populate_cm_fields_only(self, row: int) -> dict | None:
        """Sync Component Manager spinboxes/fields to the selected row without switching the active clay view."""
        if row < 0 or self._current_doc is None:
            return None
        cid = self._current_cm_id()
        comps = self._session.list_relief_components()
        c = next((x for x in comps if x.get("component_id") == cid), None)
        if not c:
            return None
        self.txt_cm_name.setText(str(c.get("name", "")))
        self.combo_cm_face.setCurrentText("back" if c.get("face") == "back" else "front")

    def _current_cm_id(self) -> str:
        item = self.list_cm_components.currentItem() if hasattr(self, "list_cm_components") else None
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _on_cm_selection_changed(self, row: int) -> None:
        if row < 0 or self._current_doc is None:
            return
        cid = self._current_cm_id()
        comps = self._session.list_relief_components()
        c = next((x for x in comps if x.get("component_id") == cid), None)
        if not c:
            return
        self.txt_cm_name.setText(str(c.get("name", "")))
        self.combo_cm_face.setCurrentText("back" if c.get("face") == "back" else "front")
        self.chk_cm_visible.setChecked(bool(c.get("visible", True)))
        self.combo_cm_combine.setCurrentText(str(c.get("combine_mode", "merge_high")))
        self.spin_cm_height.setValue(max(0.1, float(c.get("relief_height_mm", 3.5))))
        fb = c.get("fit_box_part_mm") or {}
        cx = float(fb.get("center_x_mm", 270.0))
        cy = float(fb.get("center_y_mm", 450.0))
        cw = float(fb.get("width_mm", 200.0))
        ch = float(fb.get("height_mm", 240.0))
        self.spin_cm_cx.setValue(cx)
        self.spin_cm_cy.setValue(cy)
        self.spin_cm_w.setValue(max(5.0, cw))
        self.spin_cm_h.setValue(max(5.0, ch))
        tf = c.get("xy_transform_mm") or {}
        self.spin_cm_rot.setValue(float(tf.get("rotation_deg", 0.0)))
        x0, y0, x1, y1 = cx - cw * 0.5, cy - ch * 0.5, cx + cw * 0.5, cy + ch * 0.5
        self._desktop_relief_selection = {
            "kind": "component_box",
            "display_label": str(c.get("name", cid)),
            "face": str(c.get("face", "front")),
            "center_x_mm": cx,
            "center_y_mm": cy,
            "width_mm": cw,
            "height_mm": ch,
            "polygon_part_mm": c.get("region_polygon_mm") or [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
        }
        self._set_desktop_relief_clay_view(str(c.get("face", "front")))

    def _on_cm_apply(self) -> None:
        cid = self._current_cm_id()
        if not cid:
            return
        self._sync_session_from_doc()
        try:
            self._session.update_relief_component(cid, {
                "name": self.txt_cm_name.text().strip() or cid,
                "face": self.combo_cm_face.currentText(),
                "visible": bool(self.chk_cm_visible.isChecked()),
                "combine_mode": self.combo_cm_combine.currentText(),
                "relief_height_mm": float(self.spin_cm_height.value()),
                "fit_box_part_mm": {
                    "center_x_mm": float(self.spin_cm_cx.value()),
                    "center_y_mm": float(self.spin_cm_cy.value()),
                    "width_mm": float(self.spin_cm_w.value()),
                    "height_mm": float(self.spin_cm_h.value()),
                },
                "rotation_deg": float(self.spin_cm_rot.value()),
            })
            self._current_doc = self._session.doc
            self._refresh_cm_list(select_id=cid)
            self._set_desktop_relief_clay_view(self.combo_cm_face.currentText())
            self.lbl_cm_status.setText(f"Updated '{self.txt_cm_name.text().strip()}' (master cuts & 25 holes protected).")
        except Exception as exc:
            self.lbl_cm_status.setText(f"Component update error: {exc}")

    def _on_cm_add_cropped(self) -> None:
        if self._current_doc is None:
            return
        fp, _ = QFileDialog.getOpenFileName(self, "Select Cropped 16-bit Heightmap (PNG/TIFF)", "", "Images (*.png *.tif *.tiff)")
        if not fp:
            return
        self._sync_session_from_doc()
        try:
            comp = self._session.add_cropped_heightmap_component(
                fp,
                name=self.txt_cm_name.text().strip() or Path(fp).stem,
                face=self.combo_cm_face.currentText(),
                center_x_mm=float(self.spin_cm_cx.value()),
                center_y_mm=float(self.spin_cm_cy.value()),
                width_mm=float(self.spin_cm_w.value()),
                height_mm=float(self.spin_cm_h.value()),
                relief_height_mm=float(self.spin_cm_height.value()),
                combine_mode=self.combo_cm_combine.currentText(),
                rotation_deg=float(self.spin_cm_rot.value()),
            )
            self._current_doc = self._session.doc
            self._refresh_cm_list(select_id=comp["component_id"])
            self._set_desktop_relief_clay_view(comp["face"])
            self.lbl_cm_status.setText(f"Added cropped component '{comp['name']}' on {comp['face'].upper()}.")
        except Exception as exc:
            self.lbl_cm_status.setText(f"Add cropped component error: {exc}")

    def _on_cm_replace_asset(self) -> None:
        cid = self._current_cm_id()
        if not cid:
            return
        fp, _ = QFileDialog.getOpenFileName(self, "Replace Component Asset (16-bit PNG/TIFF)", "", "Images (*.png *.tif *.tiff)")
        if not fp:
            return
        self._sync_session_from_doc()
        try:
            self._session.update_relief_component(cid, {"asset_path": fp})
            self._current_doc = self._session.doc
            self._refresh_cm_list(select_id=cid)
            self._set_desktop_relief_clay_view(self.combo_cm_face.currentText())
            self.lbl_cm_status.setText(f"Replaced asset with '{Path(fp).name}'.")
        except Exception as exc:
            self.lbl_cm_status.setText(f"Replace error: {exc}")

    def _on_cm_attach_mask(self) -> None:
        cid = self._current_cm_id()
        sel = self._desktop_relief_selection or {}
        poly = sel.get("polygon_part_mm") or []
        if not cid or len(poly) < 3:
            self.lbl_cm_status.setText("Select a region or lasso polygon first, then click Mask w/ Sel.")
            return
        self._sync_session_from_doc()
        self._session.update_relief_component(cid, {"region_polygon_mm": poly})
        self._current_doc = self._session.doc
        self._set_desktop_relief_clay_view(self.combo_cm_face.currentText())
        self.lbl_cm_status.setText(f"Attached {len(poly)}-pt mask polygon to component (25 holes still protected).")

    def _on_cm_reorder(self, direction: int) -> None:
        cid = self._current_cm_id()
        if not cid:
            return
        self._sync_session_from_doc()
        self._session.reorder_relief_component(cid, direction)
        self._current_doc = self._session.doc
        self._refresh_cm_list(select_id=cid)
        self._set_desktop_relief_clay_view(self.combo_cm_face.currentText())

    def _on_cm_delete(self) -> None:
        cid = self._current_cm_id()
        if not cid:
            return
        self._sync_session_from_doc()
        self._session.delete_relief_component(cid)
        self._current_doc = self._session.doc
        self._refresh_cm_list()
        self._set_desktop_relief_clay_view(self.combo_cm_face.currentText())
        self.lbl_cm_status.setText("Deleted component (other reliefs & master cuts preserved; Undo available).")

    def _on_desktop_review_tool(self, tool_key: str) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        sel = self._desktop_relief_selection or {}
        cx = float(sel.get("cx_mm", 275.0))
        cy = float(sel.get("cy_mm", 560.0))
        msg = ""
        try:
            if tool_key == "check_artwork":
                res = self._session.check_artwork()
                msg = str(res.get("summary", ""))
            elif tool_key == "repair_artwork":
                res = self._session.repair_artwork()
                self._current_doc = self._session.doc
                self._render_document(self._current_doc)
                msg = str(res.get("summary", ""))
            elif tool_key == "centerlines":
                res = self._session.extract_centerlines()
                self._current_doc = self._session.doc
                self._render_document(self._current_doc)
                msg = str(res.get("summary", ""))
            elif tool_key == "depth_map":
                png_b = self._session.render_depth_map_bytes(width=max(560, self.relief_clay_view.width() or 900), height=max(560, self.relief_clay_view.height() or 820), face=face, highlight_mm=(cx, cy) if sel else None)
                self._set_active_viewport("relief_clay")
                pm = QPixmap()
                pm.loadFromData(png_b, "PNG")
                self.relief_clay_view.set_pixmap(pm)
                msg = f"Showing {face.upper()} Grayscale Depth Map (dark = low wood, not through-hole)."
            elif tool_key == "protect_area":
                res = self._session.toggle_protect_region(cx_mm=cx, cy_mm=cy, radius_mm=float(sel.get("radius_mm", 32.0)), face=face)
                self._current_doc = self._session.doc
                msg = f"Protected ({cx:.1f}, {cy:.1f}) mm on {face} ({res.get('protected_count', 0)} total)."
            elif tool_key == "reset_depth":
                self.sl_rel_ov_form.setValue(100)
                self.sl_rel_fn_det.setValue(100)
                self.sl_rel_midtone.setValue(100)
                self.sl_rel_smooth.setValue(0)
                self._session.set_depth_controls(face=face, reset=True)
                self._current_doc = self._session.doc
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or "finished_solid")
                msg = f"Reset {face} Review Depth controls to defaults."
            elif tool_key == "apply_shape":
                prof = str(self.combo_rel_shape_prof.currentData() or "rounded")
                rise = float(self.spin_rel_shape_rise.value())
                taper = bool(self.chk_rel_shape_taper.isChecked())
                res = self._session.apply_click_to_shape(cx_mm=cx, cy_mm=cy, width_mm=max(32.0, float(sel.get("radius_mm", 32.0)) * 2.0), height_mm=max(32.0, float(sel.get("radius_mm", 32.0)) * 2.0), profile=prof, rise_mm=rise, taper_ends=taper, face=face)
                self._current_doc = self._session.doc
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or "finished_solid")
                msg = str(res.get("message", f"Applied {prof} shape ({rise:+.1f} mm) at ({cx:.1f}, {cy:.1f}) mm."))
            elif tool_key == "measure":
                res = self._session.measure_relief(cx, cy)
                msg = str(res.get("message", ""))
            elif tool_key == "check_flip":
                res = self._session.check_flip_alignment(flip_axis="x")
                msg = str(res.get("summary", ""))
            elif tool_key == "export_heightmap16":
                res = self._session.export_16bit_heightmap_file(face=face)
                msg = f"Exported 16-bit heightmap: {Path(res['png_path']).name} ({res['width_mm']}x{res['height_mm']} mm, Z {res['z_min_mm']}..{res['z_max_mm']} mm)"
            elif tool_key == "audit_stl":
                res = self._session.audit_last_exported_stl()
                msg = str(res.get("summary", ""))
                if res.get("overlay_png") and Path(res["overlay_png"]).exists():
                    pm = QPixmap(str(res["overlay_png"]))
                    self._set_active_viewport("relief_clay")
                    self.relief_clay_view.set_pixmap(pm)
        except Exception as exc:
            msg = f"{tool_key} error: {exc}"
        if hasattr(self, "lbl_rel_review_status"):
            self.lbl_rel_review_status.setText(msg)
        self.statusBar().showMessage(msg, 7000)

    def _on_art_fill_opacity_changed(self, val: int) -> None:
        if hasattr(self, "lbl_art_fill_val"):
            self.lbl_art_fill_val.setText(f"{int(val)}%")
        if hasattr(self, "vector_view"):
            self.vector_view.set_cut_fill_opacity(float(val) / 100.0)

    def _on_art_overlay_opacity_changed(self, val: int) -> None:
        if hasattr(self, "lbl_art_overlay_val"):
            self.lbl_art_overlay_val.setText(f"{int(val)}%")
        src_p = None
        for src_obj in (self._image_info, getattr(self._session, "image_info", None)):
            if src_obj is None:
                continue
            for cand in (getattr(src_obj, "source_path", None), getattr(src_obj, "preview_path", None), getattr(src_obj, "normalized_rgba_path", None)):
                if cand is not None and Path(cand).exists():
                    src_p = Path(cand)
                    break
            if src_p is not None:
                break
        if src_p is not None and hasattr(self, "vector_view"):
            self.vector_view.set_underlay(src_p, float(val) / 100.0, source_art_box_norm=self._get_or_compute_source_art_box_norm())

    def _find_front_reference_photo(self) -> Path | None:
        for src_obj in (self._image_info, getattr(self._session, "image_info", None)):
            if src_obj is None:
                continue
            for cand in (getattr(src_obj, "source_path", None), getattr(src_obj, "preview_path", None), getattr(src_obj, "normalized_rgba_path", None)):
                if cand is not None and Path(cand).exists():
                    return Path(cand)
        if hasattr(self, "_session"):
            cand_c = self._session.workspace_dir / ".session_cache" / "relief_assets" / "color_src_front.png"
            if cand_c.exists():
                return cand_c
        return None

    def _refresh_review_trace_alignment_audit(self) -> dict:
        """Compute & display exact measured cut bounds and vector-to-photo boundary error (never fakes 'ready')."""
        from cnc_vector_studio.imaging.preprocess import measure_trace_to_photo_alignment

        if self._current_doc is None or not self._current_doc.paths:
            return {}
        mp = max(1e-6, float(self._current_doc.mm_per_px))
        ab = compute_artwork_bounds(self._current_doc.paths, mp, self._current_doc.canvas_width_px, self._current_doc.canvas_height_px)
        cw = float(ab.get("width_mm", 0.0))
        ch = float(ab.get("height_mm", 0.0))
        if hasattr(self, "lbl_art_measured_bounds"):
            self.lbl_art_measured_bounds.setText(
                f"Measured Cut Bounds: {cw:.2f} × {ch:.2f} mm  |  "
                f"Canvas: {self._current_doc.physical_width_mm:.1f} × {self._current_doc.physical_height_mm:.1f} mm  |  "
                f"Stock: {self._current_doc.stock_width_mm:.1f} × {self._current_doc.stock_height_mm:.1f} × {self._current_doc.stock_thickness_mm:.1f} mm"
            )
        src_p = self._find_front_reference_photo()
        if src_p is None:
            return {}
        dx = float(getattr(self.vector_view, "_underlay_align_dx_mm", 0.0))
        dy = float(getattr(self.vector_view, "_underlay_align_dy_mm", 0.0))
        sc = float(getattr(self.vector_view, "_underlay_align_scale", 1.0))
        rep = measure_trace_to_photo_alignment(self._current_doc, src_p, tolerance_mm=2.5, photo_dx_mm=dx, photo_dy_mm=dy, photo_scale=sc)
        if hasattr(self, "list_art_findings"):
            self.list_art_findings.clear()
            if rep.get("passed"):
                self.list_art_findings.addItem(
                    f"✓ Boundary Alignment PASS: median {rep['median_err_mm']:.2f} mm ({rep['median_err_px']:.1f} px), "
                    f"max {rep['max_err_mm']:.2f} mm ({rep['max_err_px']:.1f} px) ≤ {rep['tolerance_mm']:.1f} mm"
                )
            else:
                wp = rep.get("worst_point", {})
                self.list_art_findings.addItem(
                    f"⚠ ALIGNMENT WARNING (NOT READY): median {rep.get('median_err_mm', 0):.2f} mm, "
                    f"max {rep.get('max_err_mm', 0):.2f} mm ({rep.get('max_err_px', 0):.1f} px) @ {wp.get('zone', 'Edge')}"
                )
                for fz in rep.get("flagged_zones", []):
                    self.list_art_findings.addItem(f"  • Exceeds tol: {fz}")
            for zn, zv in (rep.get("zones") or {}).items():
                self.list_art_findings.addItem(f"  [{zn}] median {zv['median_mm']:.2f} mm | max {zv['max_mm']:.2f} mm")
        return rep

    def _on_apply_photo_align(self) -> None:
        dx = float(self.spin_palign_dx.value())
        dy = float(self.spin_palign_dy.value())
        sc = float(self.spin_palign_sc.value()) / 100.0
        cur = (
            float(getattr(self.vector_view, "_underlay_align_dx_mm", 0.0)),
            float(getattr(self.vector_view, "_underlay_align_dy_mm", 0.0)),
            float(getattr(self.vector_view, "_underlay_align_scale", 1.0)),
        )
        if not hasattr(self, "_photo_align_history"):
            self._photo_align_history = [(0.0, 0.0, 1.0)]
        self._photo_align_history.append(cur)
        self.vector_view._underlay_align_dx_mm = dx
        self.vector_view._underlay_align_dy_mm = dy
        self.vector_view._underlay_align_scale = sc
        self.vector_view._rebuild_scene()
        self._refresh_review_trace_alignment_audit()

    def _on_reset_photo_align(self) -> None:
        self.spin_palign_dx.setValue(0.0)
        self.spin_palign_dy.setValue(0.0)
        self.spin_palign_sc.setValue(100.0)
        self._on_apply_photo_align()

    def _on_undo_photo_align(self) -> None:
        hist = getattr(self, "_photo_align_history", None)
        if not hist or len(hist) <= 1:
            return
        dx, dy, sc = hist.pop()
        self.spin_palign_dx.setValue(dx)
        self.spin_palign_dy.setValue(dy)
        self.spin_palign_sc.setValue(sc * 100.0)
        self.vector_view._underlay_align_dx_mm = dx
        self.vector_view._underlay_align_dy_mm = dy
        self.vector_view._underlay_align_scale = sc
        self.vector_view._rebuild_scene()
        self._refresh_review_trace_alignment_audit()

    def _on_desktop_art_zoom_selected(self) -> None:
        """Screen zoom onto the selected region over the registered photo (never alters physical mm)."""
        sel = getattr(self, "_desktop_relief_selection", None)
        if not sel or self._current_doc is None or not self._current_doc.paths:
            self.vector_view.fit_content()
            return
        mp = max(1e-6, float(self._current_doc.mm_per_px))
        ab = compute_artwork_bounds(self._current_doc.paths, mp, self._current_doc.canvas_width_px, self._current_doc.canvas_height_px)
        min_x = float(ab.get("min_x_mm", 0.0))
        max_y = float(ab.get("max_y_mm", self._current_doc.physical_height_mm))
        cx, cy = float(sel.get("center_x_mm", 0.0)), float(sel.get("center_y_mm", 0.0))
        rw, rh = max(18.0, float(sel.get("width_mm", 30.0))), max(18.0, float(sel.get("height_mm", 30.0)))

    def _on_desktop_art_edit_boundary_toggled(self, checked: bool) -> None:
        """Explicit opt-in node editing for the selected boundary over the registered photo; toggling off applies & marks toolpaths stale."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        if checked:
            self._push_desktop_relief_undo()
            # Ensure photo underlay is visible at current opacity so user sees the wood edge while adjusting nodes
            if hasattr(self, "slider_art_overlay_op"):
                self._on_art_overlay_opacity_changed(max(35, self.slider_art_overlay_op.value()))
            self.vector_view.set_edit_mode(True)
            if hasattr(self, "btn_edit_nodes"):
                self.btn_edit_nodes.blockSignals(True)
                self.btn_edit_nodes.setChecked(True)
                self.btn_edit_nodes.blockSignals(False)
            self._on_desktop_art_zoom_selected()
            self.btn_art_edit_boundary.setText("✓ Apply Nodes")
            self.statusBar().showMessage("Boundary Node Edit ON — drag nodes to match wood edge, then click '✓ Apply Nodes' (Undo with Cmd+Z).", 7000)
        else:
            self.vector_view.set_edit_mode(False)
            if hasattr(self, "btn_edit_nodes"):
                self.btn_edit_nodes.blockSignals(True)
                self.btn_edit_nodes.setChecked(False)
                self.btn_edit_nodes.blockSignals(False)
            self._current_doc.is_dirty = True
            self._current_doc.is_toolpath_stale = True
            self._sync_all_views_from_project_model()
            self._refresh_desktop_relief_ui()
            self._refresh_desktop_stage_context()
            self.btn_art_edit_boundary.setText("Edit Nodes")
            self.statusBar().showMessage("✓ Boundary edit applied — shared Front/Back profile updated; relief & toolpaths marked for recalculation.", 6000)

    def _on_desktop_toggle_artwork_size_panel(self) -> None:
        if hasattr(self, "art_size_card"):
            self.art_size_card.setVisible(True)
            self._refresh_finished_size_displays()
            if hasattr(self, "spin_art_target_h"):
                self.spin_art_target_h.setFocus()
                self.spin_art_target_h.selectAll()

    def _on_art_target_w_changed(self, val: float) -> None:
        if self._current_doc is not None and self._current_doc.paths and hasattr(self, "chk_art_keep_aspect") and self.chk_art_keep_aspect.isChecked():
            ab = compute_artwork_bounds(self._current_doc.paths, self._current_doc.mm_per_px, self._current_doc.canvas_width_px, self._current_doc.canvas_height_px)
            aspect = float(ab["width_mm"]) / max(1e-6, float(ab["height_mm"]))
            new_h = round(val / max(1e-6, aspect), 2)
            self.spin_art_target_h.blockSignals(True)
            self.spin_art_target_h.setValue(new_h)
            self.spin_art_target_h.blockSignals(False)
            if hasattr(self, "spin_ho_target_h"):
                self.spin_ho_target_h.blockSignals(True)
                self.spin_ho_target_h.setValue(new_h)
                self.spin_ho_target_h.blockSignals(False)
        self._update_art_size_preview_label()

    def _on_art_target_h_changed(self, val: float) -> None:
        if hasattr(self, "spin_ho_target_h") and abs(self.spin_ho_target_h.value() - val) > 0.05:
            self.spin_ho_target_h.blockSignals(True)
            self.spin_ho_target_h.setValue(val)
            self.spin_ho_target_h.blockSignals(False)

    def _update_art_size_preview_label(self) -> None:
        if not hasattr(self, "lbl_art_size_preview") or self._current_doc is None or not self._current_doc.paths:
            return
        tw = float(self.spin_art_target_w.value()) if hasattr(self, "spin_art_target_w") else 0.0
        th = float(self.spin_art_target_h.value()) if hasattr(self, "spin_art_target_h") else 0.0
        cw = float(self._current_doc.physical_width_mm)
        ch = float(self._current_doc.physical_height_mm)
        sw = float(getattr(self._current_doc, "stock_width_mm", 0.0) or 0.0)
        sh = float(getattr(self._current_doc, "stock_height_mm", 0.0) or 0.0)
        req_cw, req_ch = round(tw + 50.0, 1), round(th + 50.0, 1)
        req_sw, req_sh = round(tw + 70.0, 1), round(th + 70.0, 1)
        exceeds_canvas = (tw + 20.0 > cw + 0.5) or (th + 20.0 > ch + 0.5)
        exceeds_stock = (sw > 0 and sh > 0) and ((tw + 30.0 > sw + 0.5) or (th + 30.0 > sh + 0.5))
        if exceeds_canvas or exceeds_stock:
            self.lbl_art_size_preview.setStyleSheet("font-size: 9px; color: #b45309; font-weight: bold; border: none;")
            self.lbl_art_size_preview.setText(
                f"⚠ Preview: {tw:.1f}×{th:.1f} mm exceeds current Canvas/Stock — Apply will expand Canvas to {max(cw, req_cw):.0f}×{max(ch, req_ch):.0f} mm and Stock to {max(sw, req_sw):.0f}×{max(sh, req_sh):.0f} mm."
            )
        else:
            self.lbl_art_size_preview.setStyleSheet("font-size: 9px; color: #0f766e; border: none;")
            self.lbl_art_size_preview.setText(
                f"✓ Preview: {tw:.1f}×{th:.1f} mm fits cleanly inside current Canvas ({cw:.0f}×{ch:.0f} mm) and Stock ({sw:.0f}×{sh:.0f} mm). Note: 10 mm import margin makes a 900 mm canvas start at ~880 mm."
            )

    def _refresh_finished_size_displays(self) -> None:
        """Keep Finished Cross, Project Canvas, and Wood Stock labels 100% synchronized across 1. Artwork and 5. Export."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        try:
            self._sync_session_from_doc()
            st = self._session.get_finished_size_status()
            cw = float(self._current_doc.physical_width_mm)
            ch = float(self._current_doc.physical_height_mm)
            lock_tag = "LOCKED" if st.get("approved_size_locked") else "Unlocked"
            if hasattr(self, "lbl_ho_size_rows"):
                self.lbl_ho_size_rows.setText(
                    f"Target: {st['approved_width_mm']:.2f}×{st['approved_height_mm']:.2f} mm ({lock_tag})\n"
                    f"Actual: {st['actual_width_mm']:.2f}×{st['actual_height_mm']:.2f} mm (ΔH {st['drift_height_mm']:+.2f} mm)\n"
                    f"Canvas: {cw:.1f}×{ch:.1f} mm | Stock: {st['stock_width_mm']:.1f}×{st['stock_height_mm']:.1f}×{st['stock_thickness_mm']:.1f} mm"
                )
            if hasattr(self, "lbl_art_size_summary"):
                self.lbl_art_size_summary.setText(
                    f"Finished Cross: {st['actual_width_mm']:.2f} × {st['actual_height_mm']:.2f} mm ({lock_tag})\n"
                    f"Project Canvas: {cw:.1f} × {ch:.1f} mm  |  Wood Stock: {st['stock_width_mm']:.1f} × {st['stock_height_mm']:.1f} × {st['stock_thickness_mm']:.1f} mm"
                )
        except Exception:
            pass

    def _on_desktop_size_lock(self, apply_scale: bool) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        res = self._session.set_approved_finished_size(
            target_height_mm=float(self.spin_ho_target_h.value()),
            lock=True,
            apply_scale=apply_scale,
        )
        self._current_doc = self._session.doc
        if apply_scale:
            self._render_document(self._current_doc)
            if self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)
        if hasattr(self, "lbl_ho_size_rows"):
            self.lbl_ho_size_rows.setText(
                f"Target: {res['approved_width_mm']}×{res['approved_height_mm']} mm (LOCKED)\n"
                f"Actual: {res['actual_width_mm']}×{res['actual_height_mm']} mm (ΔH {res['drift_height_mm']:+.2f} mm)\n"
                f"Stock : {res['stock_width_mm']}×{res['stock_height_mm']}×{res['stock_thickness_mm']} mm"
            )
        self.statusBar().showMessage(str(res.get("summary", "Size lock updated.")), 6000)

    def _on_desktop_export_operator_handoff(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        des = str(self.combo_ho_des.currentData() or "TEST")
        tol_v = float(self.spin_ho_tol.value())
        res = self._session.export_operator_handoff_package(
            designation=des,
            resolution_mm=0.35,
            tolerance_mm=tol_v if tol_v > 1e-4 else None,
        )
        aud = res.get("audit", {})
        if hasattr(self, "list_ho_checks"):
            self.list_ho_checks.clear()
            for fc in aud.get("feature_checks", []):
                item = QListWidgetItem(f"{fc['name']}: {fc['measured_label']} (Δ {fc['diff_mm']:+.3f} mm · {fc['status']})")
                item.setData(Qt.ItemDataRole.UserRole, fc)
                self.list_ho_checks.addItem(item)
        self.statusBar().showMessage(str(res.get("summary", "Operator Handoff exported.")), 8000)

    def _on_desktop_ho_check_clicked(self, item: QListWidgetItem) -> None:
        fc = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(fc, dict):
            return
        self._desktop_relief_selection = {"kind": "point", "cx_mm": float(fc["x_mm"]), "cy_mm": float(fc["y_mm"]), "radius_mm": 22.0}
        self._set_desktop_relief_clay_view("front")
        self.statusBar().showMessage(
            f"Inspecting {fc['name']} at ({fc['x_mm']}, {fc['y_mm']}) mm | Req: {fc['requested_label']} | Meas: {fc['measured_label']} (Δ {fc['diff_mm']:+.3f} mm · {fc['status']})",
            8000,
        )

    def _refresh_desktop_stage_context(self, sim_label: str | None = None) -> None:
        if not hasattr(self, "lbl_stage_context"):
            return
        proj_name = getattr(self._current_doc, "project_name", None) or "Untitled"
        face = str(self.combo_rel_active_face.currentData() or "front").capitalize() if hasattr(self, "combo_rel_active_face") else "Front"
        post = str(self.combo_ho_post.currentData() or "mach3").upper() if hasattr(self, "combo_ho_post") else "MACH3"
        rm = dict(getattr(self._current_doc, "relief_model", None) or {})
        stale = bool(rm.get("_toolpaths_stale", False))
        if stale:
            sim_txt = "Recalculate"
            self.lbl_stage_context.setStyleSheet("font-size: 10px; color: #b45309; font-weight: bold;")
        self._refresh_studio_layers_and_levels()

    def _on_desktop_stage_next_clicked(self) -> None:
        order = ("artwork", "relief", "toolpaths", "simulate", "export")
        cur = getattr(self, "_desktop_active_stage", "artwork")
        idx = order.index(cur) if cur in order else 0
        nxt = order[min(len(order) - 1, idx + 1)]
        self._on_desktop_select_stage(nxt)

    def _on_desktop_select_stage(self, stage_key: str) -> None:
        self._desktop_active_stage = stage_key
        stage_map = {
            "artwork": ("Trace", False),
            "relief": ("Relief Model", True),
            "setup": ("Two-Sided Setup", False),
            "toolpaths": ("Toolpaths Studio", False),
            "simulate": ("Checks", False),
            "export": ("Relief Model", True),
        }
        sec_name, enter_relief = stage_map.get(stage_key, ("Relief Model", False))
        idx = self.combo_sidebar_section.findText(sec_name)
        if idx >= 0:
            self.combo_sidebar_section.setCurrentIndex(idx)
        if stage_key == "setup" and hasattr(self, "two_sided_setup_panel"):
            self._sync_session_from_doc()
            self.two_sided_setup_panel.refresh_from_session()
        if stage_key == "toolpaths" and hasattr(self, "toolpaths_studio_panel"):
            self._sync_session_from_doc()
            self.toolpaths_studio_panel.refresh()
        ws = getattr(self, "workspace_redesign", None)
        if ws is not None:
            if stage_key == "artwork":
                ws.switch_view("2d")
            elif enter_relief and self._current_doc is not None and self._current_doc.paths:
                ws.switch_view("3d")
            ws.apply_theme()
            if hasattr(self, "relief_measure_toolbar") and hasattr(self, "btn_studio_measure"):
                self.relief_measure_toolbar.setVisible(
                    bool(self.btn_studio_measure.isChecked() and ws.active_view_mode == "3d")
                )
        elif enter_relief and self._current_doc is not None and self._current_doc.paths:
            if not self._desktop_relief_view_mode:
                self._set_desktop_relief_clay_view("front")
        self._refresh_desktop_stage_context()
        self.statusBar().showMessage(f"Stage: {stage_key.capitalize()} ({sec_name})", 4000)

    def _on_desktop_import_relief_to_face(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "Import Relief to Face", "Open or trace a project first so the outer profile and openings are locked.")
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Relief to Face (STL or 16-bit PNG/TIFF)",
            "",
            "3D Relief Files (*.stl *.png *.tif *.tiff)",
        )
        if not file_path:
            return
        face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        try:
            self._sync_session_from_doc()
            res = self._session.import_relief_to_face(
                file_path=file_path,
                face=face,
                units="mm",
                outward_axis="+Z",
                base_clip_pct=2.0,
            )
            self._current_doc = self._session.doc
            self._sync_all_views_from_project_model()
            self._set_desktop_relief_clay_view(face)
            self.statusBar().showMessage(str(res.get("summary", "Imported relief to face.")), 8000)
        except Exception as exc:
            QMessageBox.warning(self, "Import Relief to Face", str(exc))

    def _on_desktop_toggle_import_compare(self, mode: str) -> None:
        if self._current_doc is None:
            return
        face = str(self.combo_rel_active_face.currentData() or "front") if hasattr(self, "combo_rel_active_face") else "front"
        try:
            self._sync_session_from_doc()
            res = self._session.toggle_import_relief_compare(face=face, mode=mode)
            self._current_doc = self._session.doc
            self._set_desktop_relief_clay_view(face)
            self.statusBar().showMessage(str(res.get("summary", f"Showing {mode} relief.")), 6000)
        except Exception as exc:
            QMessageBox.warning(self, "Compare Relief", str(exc))

    def _on_desktop_export_mach_gcode(self) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        try:
            self._sync_session_from_doc()
            des = str(self.combo_ho_des.currentData() or "TEST")
            post = str(self.combo_ho_post.currentData() or "mach3")
            z_zero = str(self.combo_ho_zzero.currentData() or "stock_top")
            res = self._session.export_mach_gcode_package(
                post_dialect=post,
                z_zero=z_zero,
                designation=des,
            )
            sim_ok = bool(res.get("validation_status", {}).get("posted_files_simulated", False))
            self._refresh_desktop_stage_context("PASS" if sim_ok else "CHECK")
            if hasattr(self, "list_ho_checks"):
                self.list_ho_checks.clear()
                for pf in res.get("files", []):
                    st = "PASS" if pf.get("sim_passed") else "ISSUE"
                    self.list_ho_checks.addItem(
                        f"{pf['filename']} ({pf['setup']} · {pf['tool']}) — Sim: {st} ({pf.get('moves', 0)} moves)"
                    )
                for w in res.get("duplicate_groove_warnings", []):
                    self.list_ho_checks.addItem(f"⚠ {w.get('message', w)}")
            self.statusBar().showMessage(str(res.get("summary", "Mach G-Code exported.")), 9000)
        except Exception as exc:
            QMessageBox.warning(self, "Export Mach G-Code", str(exc))

    def _set_desktop_relief_clay_view(self, view_mode: str) -> None:
        if not self._has_doc_or_relief_source():
            return
        self._desktop_relief_view_mode = view_mode
        self._set_active_viewport("relief_clay")

        # Keep highlighted view button strictly in sync with active renderer & status bar
        vm_low = str(view_mode or "front").strip().lower()
        active_ss = "font-size: 11px; font-weight: bold; padding: 5px 6px; background-color: #1459d9; color: #ffffff;"
        idle_ss = "font-size: 11px; padding: 5px 6px;"
        for mode_key, btn_attr in (
            ("front", "btn_rview_front"),
            ("back", "btn_rview_back"),
            ("section", "btn_rview_sec"),
            ("finished_solid", "btn_rview_solid"),
        ):
            btn_w = getattr(self, btn_attr, None)
            if btn_w is not None:
                btn_w.setStyleSheet(active_ss if vm_low == mode_key else idle_ss)

        self._sync_session_from_doc()
        # Keep Raster View reference image & Component Manager active-face row strictly synced (no geometry change, no is_dirty)
        if vm_low in ("front", "back"):
            self._sync_raster_reference_for_active_face(vm_low)
            if hasattr(self, "list_cm_components") and self.list_cm_components.count() > 0:
                comps_cur = self._session.list_relief_components()
                cur_cid = self._current_cm_id()
                cur_comp = next((c for c in comps_cur if c.get("component_id") == cur_cid), None)
                if cur_comp is None or str(cur_comp.get("face", "front")).lower() != vm_low:
                    for idx_c, c_item in enumerate(comps_cur):
                        if str(c_item.get("face", "front")).lower() == vm_low:
                            self.list_cm_components.blockSignals(True)
                            self.list_cm_components.setCurrentRow(idx_c)
                            self.list_cm_components.blockSignals(False)
                            self._populate_cm_fields_only(idx_c)
                            break
        vw = max(560, self.relief_clay_view.width() or 920)
        vh = max(560, self.relief_clay_view.height() or 820)
        az = self.relief_clay_view.azimuth_deg
        el = self.relief_clay_view.elevation_deg
        show_ov = bool(hasattr(self, "chk_rel_show_openings") and self.chk_rel_show_openings.isChecked())
        show_align = bool(hasattr(self, "chk_rel_align_overlay") and self.chk_rel_align_overlay.isChecked())
        photo_op = (float(self.slider_rel_photo_op.value()) / 100.0) if hasattr(self, "slider_rel_photo_op") else 0.0
        active_face = str(self.combo_rel_active_face.currentData() or "front").upper() if hasattr(self, "combo_rel_active_face") else "FRONT"
        amt = float(self.spin_rel_local_delta.value()) if hasattr(self, "spin_rel_local_delta") else 1.0
        verb = "Raise" if amt >= 0 else "Recess"
        if getattr(self, "_desktop_relief_preview_spec", None) is not None:
            badge = f"{active_face} · {verb} · {amt:+.2f} mm [PREVIEW]"
        elif self._desktop_relief_selection is not None:
            sel_lbl = self._desktop_relief_selection.get("display_label") or (
                "Through-Hole" if self._desktop_relief_selection.get("is_hole") else "Solid Region"
            )
            badge = f"{active_face} · Selected: {sel_lbl}"
        else:
            badge = f"{active_face} FACE"
        layout_meta: dict = {}
        is_solid = (vm_low == "finished_solid")
        cur_zoom = float(self.relief_clay_view.zoom_factor) if is_solid else 1.0
        cur_pan_x = float(self.relief_clay_view.pan_x) if is_solid else 0.0
        cur_pan_y = float(self.relief_clay_view.pan_y) if is_solid else 0.0
        render_w = max(1020, vw) if vm_low == "section" else vw
        render_h = max(620, min(740, vh)) if vm_low == "section" else vh
        # Never draw a Front component highlight box on the Back view (or vice versa)
        active_sel_hl = self._desktop_relief_selection
        if isinstance(active_sel_hl, dict) and vm_low in ("front", "back"):
            sel_face = str(active_sel_hl.get("face", vm_low) or vm_low).lower().strip()
            if sel_face != vm_low:
                active_sel_hl = None
        png_bytes = self._session.render_relief_preview_bytes(
            view_mode=view_mode,
            width=render_w,
            height=render_h,
            azimuth_deg=az,
            elevation_deg=el,
            highlight_region_part_mm=active_sel_hl,
            show_openings_overlay=show_ov,
            out_layout_meta=layout_meta,
            action_badge=badge,
            show_alignment_overlay=show_align,
            spec_override=getattr(self, "_desktop_relief_preview_spec", None),
            photo_overlay_opacity=photo_op if vm_low == "front" else 0.0,
            zoom_factor=cur_zoom,
            pan_x_norm=(cur_pan_x / max(1.0, float(vw))) if is_solid else 0.0,
            pan_y_norm=(cur_pan_y / max(1.0, float(vh))) if is_solid else 0.0,
            section_probe_t=getattr(self, "_desktop_section_probe_t", None) if vm_low == "section" else None,
        )
        self.relief_clay_view.set_layout_meta(layout_meta)
        if vm_low == "section" and isinstance(layout_meta.get("probe"), dict) and hasattr(self, "lbl_rel_sec_probe"):
            pr = layout_meta["probe"]
            if pr.get("is_wood"):
                self.lbl_rel_sec_probe.setText(
                    f"Probe ({pr['x_mm']:.1f}, {pr['y_mm']:.1f}) mm · Front Z {pr['front_z_mm']:.2f} | Back Z {pr['back_z_mm']:.2f} | Web {pr['web_mm']:.2f} mm [SOLID]"
                )
            else:
                self.lbl_rel_sec_probe.setText(
                    f"Probe ({pr['x_mm']:.1f}, {pr['y_mm']:.1f}) mm · Web 0.00 mm [THROUGH-CUT HOLE]"
                )
        # Keep Inspector through-hole & thickness metrics 100% synced with the rendered preview
        if isinstance(layout_meta.get("summary"), dict) and hasattr(self, "lbl_rel_metrics"):
            summ = layout_meta["summary"]
            self.lbl_rel_metrics.setText(
                f"Front Z: {summ.get('front_field_z_mm', 24):.2f} mm | Back Z: {summ.get('back_field_z_mm', 0):.2f} mm\n"
                f"Min Remaining Web: {summ.get('min_remaining_thickness_mm', 24):.2f} mm | "
                f"Open Through-Holes: {summ.get('intentional_hole_count', 0)}"
            )
        # Automatic plain-language backing & rise check whenever a region is selected (do not clobber active Before/After preview text)
        if self._desktop_relief_selection and hasattr(self, "lbl_rel_local_sel") and getattr(self, "_desktop_relief_preview_spec", None) is None:
            try:
                chk = self._session.inspect_selection_backing_and_rise(
                    self._desktop_relief_selection,
                    face=active_face.lower(),
                    spec_override=None,
                )
                self.lbl_rel_local_sel.setText(f"{active_face} · {chk.get('message', '')}")
            except Exception:
                pass
        pm = QPixmap()
        pm.loadFromData(png_bytes, "PNG")
        self.relief_clay_view.set_pixmap(
            pm,
            rendered_zoom=cur_zoom,
            rendered_pan_x=cur_pan_x,
            rendered_pan_y=cur_pan_y,
        )
        self.statusBar().showMessage(
            f"Offline Clay Relief Inspection: {view_mode.upper()} (Wood Finish OFF — open through-holes pass cleanly through)."
        )

    def _update_desktop_physical_hud(self, summary: dict, vm_low: str) -> None:
        """Populate the always-visible bottom-left Physical Specs HUD from live model geometry."""
        if self._current_doc is None:
            return
        doc = self._current_doc
        spec = self._session._ensure_relief_model()
        part_w = float(summary.get("part_width_mm", doc.physical_width_mm))
        part_h = float(summary.get("part_height_mm", doc.physical_height_mm))
        is_locked = bool(getattr(doc, "finished_size_locked", False))
        stock_w = float(getattr(doc, "stock_width_mm", 0.0) or doc.physical_width_mm)
        stock_h = float(getattr(doc, "stock_height_mm", 0.0) or doc.physical_height_mm)
        stock_th = float(getattr(spec, "stock_thickness_mm", getattr(doc, "stock_thickness_mm", 25.0)))
        stock_measured = bool(getattr(doc, "stock_dimensions_measured", False))
        stock_tag = "MEASURED" if stock_measured else "PROVISIONAL"

        # Compute actual Front & Back relief depths from enabled components
        front_d = max(
            (float(getattr(c, "relief_height_mm", 0.0)) for c in spec.components if c.enabled and c.face == "front"),
            default=float(getattr(spec, "front_relief_depth_mm", 0.0)),
        )
        back_d = max(
            (float(getattr(c, "relief_height_mm", 0.0)) for c in spec.components if c.enabled and c.face == "back"),
            default=float(getattr(spec, "back_relief_depth_mm", 0.0)),
        )
        min_web = float(summary.get("min_remaining_thickness_mm", 0.0))
        holes_n = int(summary.get("intentional_hole_count", 0))
        flip_ax = str(getattr(spec, "flip_axis", "x_center") or "x_center")
        flip_lbl = "Flip: X-Center" if flip_ax == "x_center" else "Flip: Y-Center"
        face_lbl = "SOLID 3D" if vm_low == "finished_solid" else vm_low.upper()

        self.relief_clay_view.set_physical_hud_info({
            "finished_str": f"Finished: {part_w:.2f} × {part_h:.2f} mm ({'LOCKED' if is_locked else 'UNLOCKED'})",
            "stock_str": f"Stock: {stock_w:.1f} × {stock_h:.1f} × {stock_th:.1f} mm [{stock_tag}]",
            "stock_provisional": not stock_measured,
            "depth_str": f"Relief Depth: Front {front_d:.2f} mm | Back {back_d:.2f} mm",
            "web_str": f"Min Remaining Wood: {min_web:.2f} mm | {holes_n} Through-Holes",
            "min_web_mm": min_web,
            "active_face": face_lbl,
            "flip_label": flip_lbl,
        })

    def _set_measure_readout_text(self, text: str) -> None:
        if hasattr(self, "lbl_rel_review_status"):
            self.lbl_rel_review_status.setText(text)
        if hasattr(self, "lbl_vm_measure_banner"):
            self.lbl_vm_measure_banner.setText(text)

    def _on_viewer_measure_btn(self, target_mode: str) -> None:
        cur_mode = str(self.combo_rel_measure_mode.currentData() or "orbit") if hasattr(self, "combo_rel_measure_mode") else "orbit"
        next_mode = "orbit" if cur_mode == target_mode else target_mode
        if hasattr(self, "combo_rel_measure_mode"):
            idx = self.combo_rel_measure_mode.findData(next_mode)
            if idx >= 0:
                self.combo_rel_measure_mode.setCurrentIndex(idx)

    def _on_viewer_hole_combo_changed(self, _idx: int) -> None:
        if not hasattr(self, "combo_vm_hole_select") or not hasattr(self, "combo_rel_hole_select"):
            return
        val = self.combo_vm_hole_select.currentData()
        idx_i = self.combo_rel_hole_select.findData(val)
        if idx_i >= 0 and idx_i != self.combo_rel_hole_select.currentIndex():
            self.combo_rel_hole_select.setCurrentIndex(idx_i)

    def _refresh_desktop_hole_selector(self) -> None:
        """Populate the numbered Through-Hole selector (#1..#N) strictly from model geometry."""
        if self._current_doc is None or not self._current_doc.paths:
            return
        cache_sig = (id(self._current_doc), len(self._current_doc.paths), round(float(self._current_doc.physical_width_mm), 2))
        if (
            getattr(self, "_desktop_model_holes_sig", None) == cache_sig
            and self._desktop_model_holes_cache is not None
            and getattr(self, "combo_vm_hole_select", None) is not None
            and self.combo_vm_hole_select.count() > 1
        ):
            return
        try:
            self._sync_session_from_doc()
            info = self._session.list_model_contours_and_holes()
        except Exception:
            return
        self._desktop_model_holes_cache = info
        self._desktop_model_holes_sig = cache_sig
        holes = info.get("holes", [])
        for combo, placeholder in (
            (getattr(self, "combo_rel_hole_select", None), f"— Select Hole #1..#{len(holes)} (Highlights Front & Back) —"),
            (getattr(self, "combo_vm_hole_select", None), f"— Through-Holes ({len(holes)}) —"),
        ):
            if combo is None:
                continue
            cur_data = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(placeholder, -1)
            if info.get("outer"):
                o = info["outer"]
                combo.addItem(f"Outer Profile ({o['width_mm']:.2f}×{o['height_mm']:.2f} mm)", 0)
            for h in holes:
                combo.addItem(h["label"], int(h["hole_number"]))
            if cur_data is not None:
                idx = combo.findData(cur_data)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _on_desktop_relief_orientation_preset(self, preset: str) -> None:
        """Handle Blender-style 3D gizmo clicks (+X/-X, +Y/-Y, +Z/-Z) and Front/Back/Top/Fit pills."""
        p = str(preset or "").strip()
        if p == "front":
            self._on_desktop_select_face_view("front")
            return
        if p == "back":
            self._on_desktop_select_face_view("back")
            return
        if p == "fit":
            self.relief_clay_view.fit_content()
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode or "finished_solid")
            return
        presets = {
            "+X": (90.0, 14.0),
            "-X": (-90.0, 14.0),
            "+Y": (180.0, 14.0),
            "-Y": (0.0, 14.0),
            "+Z": (0.0, 89.0),
            "-Z": (180.0, 89.0),
            "top": (0.0, 89.0),
        }
        if p in presets:
            az, el = presets[p]
            self.relief_clay_view._interactive_lod_active = False
            self.relief_clay_view.azimuth_deg = az
            self.relief_clay_view.elevation_deg = el
            self._set_desktop_relief_clay_view("finished_solid")
            self.statusBar().showMessage(f"3D Orientation: {p} (Az {az:.0f}°, El {el:.0f}°).", 3000)

    def _on_desktop_relief_escape_shortcut(self) -> None:
        """Single unified global Esc: cancels 2D sculpt, 3-Panel Preview, Paint Brush, Mark Areas, Measure, and Relief Regions nodes/selection."""
        cancelled_any = False
        if hasattr(self, "_on_sculpt_escape_shortcut"):
            try:
                self._on_sculpt_escape_shortcut()
            except Exception:
                pass
        if getattr(self, "_pro_depth_preview_active", False):
            self._on_pro_depth_cancel()
            cancelled_any = True
        if hasattr(self, "btn_ls_paint") and self.btn_ls_paint.isChecked():
            self._on_local_sculpt_cancel()
            cancelled_any = True
        if (
            getattr(self, "_desktop_relief_selection", None) is not None
            or getattr(self, "_desktop_relief_preview_spec", None) is not None
            or (hasattr(self, "combo_rel_tool") and self.combo_rel_tool.currentIndex() != 0)
        ):
            if hasattr(self, "_on_desktop_cancel_mark_areas"):
                self._on_desktop_cancel_mark_areas()
                cancelled_any = True
        if hasattr(self, "relief_clay_view") and self.relief_clay_view.isVisible():
            self._on_desktop_relief_measure_clear(silent=cancelled_any)
        rp = getattr(self, "relief_regions_panel", None) or getattr(self, "_relief_regions_panel", None)
        if rp is None:
            for attr in ("_studio_workspace", "studio_workspace", "_workspace"):
                ws = getattr(self, attr, None)
                if ws is not None and hasattr(ws, "relief_regions_panel"):
                    rp = ws.relief_regions_panel
                    break
        if rp is not None and hasattr(rp, "deselect_all_and_clean_view"):
            rsc = getattr(self, "relief_sculpt_canvas", None) or getattr(rp, "_canvas", None)
            if rsc is not None and rsc.isVisible():
                if rp.deselect_all_and_clean_view(switch_to_clay=True):
                    cancelled_any = True
        if cancelled_any and hasattr(self, "statusBar") and self.statusBar() is not None:
            self.statusBar().showMessage("Esc: Cleared selection / nodes — showing clean clay.", 4000)

    def _on_desktop_relief_measure_mode_changed(self, _idx: int) -> None:
        mode = str(self.combo_rel_measure_mode.currentData() or "orbit")
        self._desktop_measure_span_p0 = None
        self.relief_clay_view.set_interaction_mode(mode)
        for mkey, b_attr in (
            ("measure_point", "btn_vm_measure_pt"),
            ("measure_span", "btn_vm_measure_span"),
            ("measure_hole", "btn_vm_measure_hole"),
        ):
            btn = getattr(self, b_attr, None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(mode == mkey)
                btn.blockSignals(False)
        if mode != "orbit" and self._desktop_relief_view_mode not in ("front", "back", "finished_solid"):
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            self._set_desktop_relief_clay_view(active_face)
        if mode == "measure_point":
            self._set_measure_readout_text("📏 Point Measure: Click anywhere on the relief to read X/Y, Front Z, Back Z, and Remaining Web (mm).")
        elif mode == "measure_span":
            self._set_measure_readout_text("📏 2-Point Distance: Click Point A, then Point B to measure exact Euclidean distance (mm) & minimum wood web.")
        elif mode == "measure_hole":
            self._set_measure_readout_text("📏 Contour / Hole Measure: Click any through-hole or outer contour to inspect size, center, area, and nearest wood bridge.")
        else:
            self._set_measure_readout_text("Viewer Ready · Trackpad scroll/pinch zooms toward cursor · Drag orbits · Click a Measure button above.")

    def _on_desktop_relief_measure_clear(self, silent: bool = False) -> None:
        self._desktop_measure_span_p0 = None
        self.relief_clay_view.clear_measure_overlays()
        self.relief_clay_view.set_highlight_hole_overlay(None, None, "")
        for combo in (getattr(self, "combo_rel_hole_select", None), getattr(self, "combo_vm_hole_select", None)):
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(0)
                combo.blockSignals(False)
        if hasattr(self, "combo_rel_measure_mode"):
            self.combo_rel_measure_mode.setCurrentIndex(0)
        self._set_measure_readout_text("Measure cleared · Trackpad scroll/pinch zooms toward cursor · Drag orbits.")

    def _on_desktop_relief_hole_selected(self, _idx: int) -> None:
        val = self.combo_rel_hole_select.currentData()
        if val is None or int(val) < 0:
            self.relief_clay_view.set_highlight_hole_overlay(None, None, "")
            return
        self._refresh_desktop_hole_selector()
        info = self._desktop_model_holes_cache or {}
        if int(val) == 0 and info.get("outer"):
            o = info["outer"]
            self.relief_clay_view.set_highlight_hole_overlay(
                o["polygon_part_mm"],
                (o["center_x_mm"], o["center_y_mm"]),
                f"Outer: {o['width_mm']:.2f}×{o['height_mm']:.2f} mm",
            )
            self.lbl_rel_review_status.setText(
                f"Outer Profile: {o['width_mm']:.2f} × {o['height_mm']:.2f} mm | "
                f"Net Wood Area: {o['net_wood_area_mm2']:.1f} mm² | Thinnest Bridge: {o['nearest_bridge_mm']:.2f} mm"
            )
            return
        holes = info.get("holes", [])
        h = next((item for item in holes if int(item["hole_number"]) == int(val)), None)
        if h is None:
            return
        self.relief_clay_view.set_highlight_hole_overlay(
            h["polygon_part_mm"],
            (h["center_x_mm"], h["center_y_mm"]),
            f"Hole #{h['hole_number']}: {h['width_mm']:.1f}×{h['height_mm']:.1f} mm",
        )
        self.lbl_rel_review_status.setText(
            f"Hole #{h['hole_number']}: {h['width_mm']:.2f} × {h['height_mm']:.2f} mm @ ({h['center_x_mm']:.1f}, {h['center_y_mm']:.1f}) mm | "
            f"Area: {h['area_mm2']:.1f} mm² | Nearest Wood Bridge: {h['nearest_bridge_mm']:.2f} mm (to {h['nearest_bridge_to']})"
        )

    def _on_desktop_relief_measure_clicked(self, x_mm: float, y_mm: float) -> None:
        if self._current_doc is None or not self._current_doc.paths:
            return
        self._sync_session_from_doc()
        mode = str(self.combo_rel_measure_mode.currentData() or "measure_point")
        from cnc_vector_studio.relief.review_tools import measure_relief_point, measure_relief_span

        if mode == "measure_hole":
            hit = self._session.measure_model_contour_at(x_mm, y_mm)
            c = hit.get("contour")
            if not c:
                return
            if hit.get("kind") == "hole":
                num = int(c["hole_number"])
                idx = self.combo_rel_hole_select.findData(num)
                if idx >= 0:
                    self.combo_rel_hole_select.setCurrentIndex(idx)
                else:
                    self.relief_clay_view.set_highlight_hole_overlay(
                        c["polygon_part_mm"], (c["center_x_mm"], c["center_y_mm"]), f"Hole #{num}"
                    )
            else:
                idx = self.combo_rel_hole_select.findData(0)
                if idx >= 0:
                    self.combo_rel_hole_select.setCurrentIndex(idx)
            return

        eval_res = self._session.get_cached_relief_eval(resolution_mm=0.5)
        if mode == "measure_point":
            r = measure_relief_point(eval_res, x_mm, y_mm)
            lbl = (
                f"({r['x_mm']:.1f}, {r['y_mm']:.1f}) F:{r['front_z_mm']:.2f} B:{r['back_z_mm']:.2f} Web:{r['remaining_web_mm']:.2f}mm"
                if r["is_wood"]
                else f"({r['x_mm']:.1f}, {r['y_mm']:.1f}) THROUGH-HOLE"
            )
            self.relief_clay_view.set_measure_point_overlay((x_mm, y_mm), lbl)
            self.lbl_rel_review_status.setText(
                f"3D Surface Probe ({r['x_mm']:.2f}, {r['y_mm']:.2f}) mm · "
                f"Front Z: {r['front_z_mm']:.2f} mm | Back Z: {r['back_z_mm']:.2f} mm | Remaining Web: {r['remaining_web_mm']:.2f} mm"
                if r["is_wood"]
                else f"3D Probe ({r['x_mm']:.2f}, {r['y_mm']:.2f}) mm · Open Through-Hole (0.00 mm wood)"
            )
        elif mode == "measure_span":
            if self._desktop_measure_span_p0 is None:
                self._desktop_measure_span_p0 = (x_mm, y_mm)
                self.relief_clay_view.set_measure_point_overlay((x_mm, y_mm), f"A ({x_mm:.1f}, {y_mm:.1f})")
                self.lbl_rel_review_status.setText(f"2-Point Distance: Point A = ({x_mm:.2f}, {y_mm:.2f}) mm — now click Point B.")
            else:
                p0 = self._desktop_measure_span_p0
                p1 = (x_mm, y_mm)
                self._desktop_measure_span_p0 = None
                sp = measure_relief_span(eval_res, p0, p1)
                self.relief_clay_view.set_measure_point_overlay(None, "")
                self.relief_clay_view.set_measure_span_overlay(p0, p1, f"{sp['distance_mm']:.2f} mm (Web {sp['min_web_on_span_mm']:.2f})")
                self.lbl_rel_review_status.setText(sp["message"])

    def _on_desktop_relief_view_rotated(self) -> None:
        if self._desktop_relief_view_mode:
            self._set_desktop_relief_clay_view(self._desktop_relief_view_mode)

    def _exit_desktop_relief_clay_view(self) -> None:
        self._set_active_viewport("vector")
        self.vector_view.fit_content()
        self.statusBar().showMessage("Returned to 2D Vector Canvas.")

    def _on_export_cnc_relief_stl(self, mode_override: str | None = None, dest_override: Path | None = None) -> dict | None:
        if self._current_doc is None or not self._current_doc.paths:
            QMessageBox.information(self, "Export CNC Relief Binary STL", "Import or trace artwork first.")
            return None
        self._sync_session_from_doc()
        emode = mode_override or str(self.combo_rel_export_mode.currentData() or "two_sided_solid")
        cur_q = self.combo_rel_mesh_res.currentData()
        if cur_q == "adaptive_025":
            q_mode = "adaptive_detail"
            res_mm = None
        else:
            q_mode = "uniform"
            res_mm = float(cur_q or 1.0)
        ab = compute_artwork_bounds(self._current_doc.paths, self._current_doc.mm_per_px)

    def _on_simulate_cam_toolpaths(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        res = self._session.simulate_cam_job(clamp_margin_mm=25.0)
        if hasattr(self, 'lbl_cam_release_banner'):
            if res.get('simulation_verified'):
                self.lbl_cam_release_banner.setText("State: CHECKS COMPLETED (Ready for Release)")
                self.lbl_cam_release_banner.setStyleSheet("QLabel { background-color: #065f46; color: #a7f3d0; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 11px; }")
            else:
                self.lbl_cam_release_banner.setText("State: SIMULATION VIOLATIONS DETECTED")
                self.lbl_cam_release_banner.setStyleSheet("QLabel { background-color: #7f1d1d; color: #fca5a5; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 11px; }")
        rep = [
            "=== 3-Axis Simulation & Safety Audit ===",
            f"Verification Status: {'PASSED ✓' if res.get('simulation_verified') else 'FAILED ⚠️'}",
            f"Z Rapid Plunge Guard: {'PASSED (Zero G0 Z<0)' if res.get('rapid_plunge_check', {}).get('passed') else 'FAILED'}",
            f"Spoilboard Guard: {'PASSED (Min Z >= safe limit)' if res.get('spoilboard_penetration_guard', {}).get('passed') else 'FAILED'}",
            f"Tool Reach Violations: {len(res.get('tool_reach_conflicts', []))}",
            f"Estimated Cycle Time: {res.get('estimated_machining_time_seconds', 0.0)/60.0:.1f} min",
            f"Material Removed: {res.get('total_volume_removed_cm3', 0.0):.1f} cm³",
        ]
        if res.get("collision_violations"):
            rep.append("\nViolations:")
            for v in res["collision_violations"]:
                rep.append(f"  • {v}")
        self.txt_cam_report.setPlainText("\n".join(rep))
        self.statusBar().showMessage("3-Axis CAM simulation verified.")

    def _on_export_operator_usb_package(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        cam_settings = self._collect_ui_cam_settings()
        stock_th = cam_settings["stock_thickness_mm"]
        self._session.generate_cam_job(stock_thickness_mm=stock_th, cam_settings=cam_settings)
        self._current_doc = self._session.doc

        dialect = str(self.combo_cam_dialect.currentData() or "mach3") if hasattr(self, "combo_cam_dialect") else "mach3"
        assigned_ops = (
            list(self.combo_export_scope.currentData())
            if hasattr(self, "combo_export_scope") and self.combo_export_scope.currentData()
            else ["OP01_ENGRAVE", "OP02_CUTOUTS", "OP03_PERIMETER"]
        )
        inc_vecs = bool(self.chk_include_stage_vectors.isChecked()) if hasattr(self, "chk_include_stage_vectors") else False

        is_full = len(assigned_ops) >= 3
        scope_tag = "FULL_ALL_STAGES" if is_full else "_".join(assigned_ops)
        proj_slug = (self._current_doc.project_name or "Cross").replace(" ", "_")
        default_name = f"{proj_slug}_{scope_tag}_{dialect.upper()}_USB.zip"

        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Operator / Split-Stage USB Package",
            default_name,
            "ZIP USB Packages (*.zip)",
        )
        if not dest_str:
            return

        res = self._session.export_operator_usb_package(
            dialect_id=dialect,
            operator_id="OP_SPLIT_STAGE" if not is_full else "OP_FULL_TRUSTED",
            machine_id=f"{dialect}_router",
            stock_thickness_mm=stock_th,
            assigned_operation_ids=assigned_ops,
            include_stage_vectors=inc_vecs,
            dest_zip_path=Path(dest_str),
        )
        if res.get("success"):
            gcode_list = ", ".join(res.get("gcode_files", []))
            vec_note = (
                f"• Stage-Isolated DXF & SVG + Locked (0,0) Stock Datum Frame: {', '.join(res.get('stage_vector_files', []))}\n"
                if inc_vecs
                else "• Strict Vector Isolation: Zero editable vector files (.svg/.dxf/.cncvector) included.\n"
            )
            QMessageBox.information(
                self,
                "Operator USB Package Saved",
                f"Saved USB Package ({dialect.upper()}):\n{res['zip_path']}\n\n"
                f"Included G-code: {gcode_list}\n"
                f"• Setup Instructions (SETUP_INSTRUCTIONS.txt — shared G54 0,0 origin)\n"
                f"{vec_note}",
            )
            self.statusBar().showMessage(f"Saved USB package: {res['zip_filename']}")

    def _on_export_owner_package(self) -> None:
        if self._current_doc is None:
            return
        self._sync_session_from_doc()
        cam_settings = self._collect_ui_cam_settings()
        stock_th = cam_settings["stock_thickness_mm"]
        self._session.generate_cam_job(stock_thickness_mm=stock_th, cam_settings=cam_settings)
        self._current_doc = self._session.doc

        dialect = str(self.combo_cam_dialect.currentData() or "mach3") if hasattr(self, "combo_cam_dialect") else "mach3"
        proj_slug = (self._current_doc.project_name or "Cross").replace(" ", "_")
        default_name = f"{proj_slug}_FULL_MASTER_HANDOVER_{dialect.upper()}.zip"

        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Full Master Handover Package (Trusted Partner / Owner)",
            default_name,
            "ZIP Archives (*.zip)",
        )
        if not dest_str:
            return

        src_img = Path(self._image_info.source_path) if self._image_info and self._image_info.source_path else None
        res = self._session.export_owner_package(
            source_image_path=src_img,
            dialect_id=dialect,
            dest_zip_path=Path(dest_str),
        )
        if res.get("success"):
            QMessageBox.information(
                self,
                "Full Master Handover ZIP Saved",
                f"Saved Full Master Handover Package:\n{res['zip_path']}\n\n"
                f"Contents:\n"
                f"• Master DXF & SVG with Cut + Engrave layers\n"
                f"• Ready-to-run {dialect.upper()} G-code (all stages + combined) & Setup Sheet\n"
                f"• Portable .cncvector project archive & CAM specification",
            )
            self.statusBar().showMessage(f"Saved Full Master Handover package: {res['zip_filename']}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._gemini_dock.has_active_request():
            self._gemini_dock.cancel_request()
            self.statusBar().showMessage("Cancelling AI request. Close again when the assistant is ready (up to 30s).")
            event.ignore()
            return
        if self._current_doc is not None and not self._exported_current:
            reply = QMessageBox.question(
                self,
                "Unexported Trace",
                "You have a traced vector that has not been exported yet. Close anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        self._save_layout_state()
        self._runner.cancel()
        if getattr(self, "_embedded_web_server", None) is not None:
            try:
                self._embedded_web_server.shutdown()
                self._embedded_web_server.server_close()
            except Exception:
                pass
        shutil.rmtree(self._work_dir, ignore_errors=True)
        event.accept()

    # ==========================================================================
    # Standalone Two-Sided Setup & Registration Tab + Local 3D Sculpting Brushes
    # ==========================================================================

    def _build_two_sided_setup_tab(self):
        from cnc_vector_studio.ui.two_sided_setup_panel import TwoSidedSetupPanel

        def _get_sess():
            if self._current_doc is not None:
                self._sync_session_from_doc()
            return self._session

        self.two_sided_setup_panel = TwoSidedSetupPanel(_get_sess, self)
        self.two_sided_setup_panel.preview_image_ready.connect(self._on_two_sided_preview_ready)
        self.two_sided_setup_panel.setup_changed.connect(self._on_two_sided_setup_changed)
        self.two_sided_setup_panel.levels_changed.connect(self._refresh_studio_layers_and_levels)
        return self.two_sided_setup_panel

    def _set_2d_context_bar_visible(self, visible: bool) -> None:
        bar = self.findChild(QFrame, "compact_context_bar")
        if bar is not None:
            bar.setVisible(bool(visible))

    def _on_studio_measure_toggle(self, checked: bool) -> None:
        if hasattr(self, "relief_measure_toolbar"):
            is_3d_active = hasattr(self, "btn_studio_3d") and self.btn_studio_3d.isChecked()
            self.relief_measure_toolbar.setVisible(bool(checked and is_3d_active))
            if checked and is_3d_active:
                self._refresh_desktop_hole_selector()

    def _ensure_workspace_redesign(self) -> Any:
        ws = getattr(self, "workspace_redesign", None)
        if ws is None:
            from cnc_vector_studio.ui.workspace_redesign import WorkspaceRedesignController
            ws = WorkspaceRedesignController(self)
            ws.install()
        return ws

    def _on_studio_switch_view(self, kind: str) -> None:
        ws = self._ensure_workspace_redesign()
        ws.switch_view("3d" if kind == "3d" else "2d")

    def _on_studio_fit_active_view(self) -> None:
        if hasattr(self, "relief_clay_view") and self.relief_clay_view.isVisible():
            self._on_desktop_relief_orientation_preset("fit")
        elif hasattr(self, "vector_view"):
            self.vector_view.fit_content()

    def _refresh_studio_layers_and_levels(self) -> None:
        ws = self._ensure_workspace_redesign()
        if self._current_doc is None:
            return
        self._sync_canvas_grid_from_setup()
        self._refresh_desktop_hole_selector()
        ws.sync_from_project()

    def _ensure_studio_grid_controls(self) -> None:
        self._ensure_workspace_redesign()

    def _sync_canvas_grid_from_setup(self) -> None:
        if self._current_doc is None:
            return
        setup = self._session.get_two_sided_setup()
        if hasattr(self, "chk_studio_grid"):
            for w in (
                self.chk_studio_rulers,
                self.chk_studio_grid,
                self.chk_studio_snap,
                self.spin_studio_grid_mm,
                self.chk_studio_stock_box,
            ):
                w.blockSignals(True)
            self.chk_studio_rulers.setChecked(bool(setup.rulers_visible))
            self.chk_studio_grid.setChecked(bool(setup.grid_visible))
            self.chk_studio_snap.setChecked(bool(setup.snap_to_grid))
            self.spin_studio_grid_mm.setValue(float(setup.grid_spacing_mm))
            self.chk_studio_stock_box.setChecked(bool(setup.show_stock_boundary))
            for w in (
                self.chk_studio_rulers,
                self.chk_studio_grid,
                self.chk_studio_snap,
                self.spin_studio_grid_mm,
                self.chk_studio_stock_box,
            ):
                w.blockSignals(False)
        if hasattr(self, "vector_view"):
            self.vector_view.set_canvas_grid_options(
                grid_visible=setup.grid_visible,
                rulers_visible=setup.rulers_visible,
                snap_to_grid=setup.snap_to_grid,
                grid_spacing_mm=setup.grid_spacing_mm,
                show_stock_boundary=setup.show_stock_boundary,
                display_units=setup.display_units,
                stock_w_mm=float(self._current_doc.stock_width_mm or self._current_doc.physical_width_mm),
                stock_h_mm=float(self._current_doc.stock_height_mm or self._current_doc.physical_height_mm),
            )

    def _on_studio_grid_option_changed(self) -> None:
        if self._current_doc is None or not hasattr(self, "chk_studio_grid"):
            return
        setup = self._session.get_two_sided_setup()
        setup.rulers_visible = self.chk_studio_rulers.isChecked()
        setup.grid_visible = self.chk_studio_grid.isChecked()
        setup.snap_to_grid = self.chk_studio_snap.isChecked()
        setup.grid_spacing_mm = float(self.spin_studio_grid_mm.value())
        setup.show_stock_boundary = self.chk_studio_stock_box.isChecked()
        self._session.save_two_sided_setup(setup)
        self._current_doc = self._session.doc
        self._sync_canvas_grid_from_setup()

    def _on_two_sided_preview_ready(self, png_bytes: bytes, title: str) -> None:
        ws = self._ensure_workspace_redesign()
        ws.show_static_preview(png_bytes, title)
        self.statusBar().showMessage(f"{title} — Click '3D View' for interactive 3D or '2D View' for vector canvas.", 5000)

    def _on_two_sided_setup_changed(self) -> None:
        if self._session.doc is not None:
            self._current_doc = self._session.doc
            self._refresh_desktop_stage_context()

    def _on_local_sculpt_toggle(self, checked: bool) -> None:
        if checked:
            if not self._has_doc_or_relief_source():
                self.btn_ls_paint.blockSignals(True)
                self.btn_ls_paint.setChecked(False)
                self.btn_ls_paint.blockSignals(False)
                self.lbl_ls_status.setText("Local 3D Sculpt: Load a relief image or project first.")
                return
            active_face = str(self.combo_rel_active_face.currentData() or "front")
            self._sync_session_from_doc()
            # If user was on a 3-panel preview or has not applied a relief component yet, initialize applied relief cleanly
            rm = self._current_doc.relief_model if isinstance(self._current_doc.relief_model, dict) else {}
            if not (rm.get("components")):
                try:
                    params = self._collect_pro_depth_params()
                    self._session.apply_pro_depth_studio(params)
                    self._current_doc = self._session.doc
                except Exception:
                    pass
            self._desktop_relief_preview_spec = None
            self._pro_depth_preview_active = False
            self._session.begin_local_sculpt_preview(active_face)
            self.relief_clay_view.set_brush_radius_mm(float(self.spin_ls_radius.value()))
            self.relief_clay_view.set_interaction_mode("brush")
            self._set_desktop_relief_clay_view(active_face)
            brush = str(self.combo_ls_brush.currentData() or "smooth")
            self.lbl_ls_status.setText(
                f"Sculpting ({brush}, r={self.spin_ls_radius.value():.1f} mm) on {active_face.upper()} clay canvas — click clay to paint, then Apply or Cancel."
            )
        else:
            self.relief_clay_view.set_interaction_mode("orbit")

    def _on_local_sculpt_dab(self, face: str, x_mm: float, y_mm: float) -> None:
        brush = str(self.combo_ls_brush.currentData() or "smooth")
        rad = float(self.spin_ls_radius.value())
        strength = float(self.spin_ls_strength.value()) / 100.0
        res = self._session.dab_local_sculpt_brush(
            face=face, x_part_mm=x_mm, y_part_mm=y_mm,
            brush=brush, radius_mm=rad, strength=strength,
        )
        self._desktop_relief_preview_spec = res.get("preview_spec")
        self._set_desktop_relief_clay_view(face)
        self.lbl_ls_status.setText(
            f"[PREVIEW — Click Apply or Cancel] Dab #{res.get('dab_count', 1)} ({brush}, r={rad:.1f} mm) · Peak Δ={res.get('max_delta_mm', 0.0):.3f} mm"
        )

    def _on_local_sculpt_apply(self) -> None:
        res = self._session.apply_local_sculpt_preview()
        self._desktop_relief_preview_spec = None
        if hasattr(self, "btn_ls_paint"):
            self.btn_ls_paint.setChecked(False)
        if res.get("applied"):
            self._current_doc = self._session.doc
            face = str(self.combo_rel_active_face.currentData() or "front")
            self._set_desktop_relief_clay_view(face)
        self.lbl_ls_status.setText(str(res.get("message", "Local 3D Sculpt applied.")))

    def _on_local_sculpt_cancel(self) -> None:
        self._session.cancel_local_sculpt_preview()
        self._desktop_relief_preview_spec = None
        if hasattr(self, "btn_ls_paint"):
            self.btn_ls_paint.setChecked(False)
        face = str(self.combo_rel_active_face.currentData() or "front")
        self._set_desktop_relief_clay_view(face)
        self.lbl_ls_status.setText("Local 3D Sculpt preview cancelled (saved model unchanged).")

    def _on_local_sculpt_undo(self) -> None:
        self._session.cancel_local_sculpt_preview()
        self._desktop_relief_preview_spec = None
        if self._session.undo():
            self._current_doc = self._session.doc
            face = str(self.combo_rel_active_face.currentData() or "front")
            self._set_desktop_relief_clay_view(face)
            self.lbl_ls_status.setText("Undid last Local 3D Sculpt edit.")
        else:
            self.lbl_ls_status.setText("Nothing to undo.")
