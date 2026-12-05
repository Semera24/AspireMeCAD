"""Live 2-Slider Cut-Silhouette Trace Preview Dialog (Outer Silhouette + Deliberate Openings Only).

Designed for wood-textured, shaded, or colored artwork on a clean background:
- Uses background-color distance (sampled from image corners, or alpha channel) so wood grain,
  carved surface details, shadows, and decorative lines stay solid and NEVER become false cuts.
- Live preview over the original photo: Green = Outer Silhouette, Cyan = Internal Openings.
- Shows exact live count (1 Outer + N Openings) and measured W × H in mm BEFORE applying.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord


def extract_cut_silhouette_and_openings(
    img_bgr: np.ndarray,
    *,
    mm_per_px: float,
    bg_cutoff: int = 38,
    min_hole_area_mm2: float = 15.0,
    smooth_px: int = 1,
    invert: bool = False,
    single_outer_only: bool = True,
    alpha_mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """Extract clean outer silhouette + deliberate internal openings from a BGR image (ignoring wood grain)."""
    h, w = img_bgr.shape[:2]
    mpp = max(1e-5, float(mm_per_px))
    px_area_mm2 = mpp * mpp

    if alpha_mask is not None and np.any(alpha_mask < 245):
        # Transparent PNG: alpha channel is exact ground truth for silhouette + openings!
        fg = (alpha_mask > max(10, min(245, 255 - int(bg_cutoff)))).astype(np.uint8) * 255
    else:
        # Sample median background color from the 4 corners (robust against minor corner noise)
        p = max(2, min(16, min(h, w) // 40))
        corners = np.concatenate([
            img_bgr[:p, :p].reshape(-1, 3),
            img_bgr[:p, w - p:].reshape(-1, 3),
            img_bgr[h - p:, :p].reshape(-1, 3),
            img_bgr[h - p:, w - p:].reshape(-1, 3),
        ], axis=0)
        bg_bgr = np.median(corners, axis=0).astype(np.float32)
        diff = img_bgr.astype(np.float32) - bg_bgr[None, None, :]
        dist = np.sqrt(np.sum(diff * diff, axis=2))
        thr = float(max(4, min(220, int(bg_cutoff))))
        fg = (dist > thr).astype(np.uint8) * 255

    if invert:
        fg = cv2.bitwise_not(fg)

    # Mild morphological closing seals tiny 1-2px wood specular highlights without closing real openings
    if smooth_px > 0:
        k_sz = int(smooth_px) * 2 + 1
        kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kern)

    # Extract two-level hierarchy (outer contours + direct internal holes)
    contours, hierarchy = cv2.findContours(fg, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours or hierarchy is None:
        return {
            "outer_contours": [],
            "hole_contours": [],
            "width_mm": 0.0,
            "height_mm": 0.0,
            "bbox_px": (0, 0, 0, 0),
        }

    hier = hierarchy[0]
    outer_candidates: list[tuple[float, int]] = []
    for idx, cnt in enumerate(contours):
        if hier[idx][3] == -1:  # top-level external contour
            area_px = float(cv2.contourArea(cnt))
            if area_px >= 64.0:
                outer_candidates.append((area_px, idx))
    outer_candidates.sort(key=lambda t: t[0], reverse=True)
    if not outer_candidates:
        return {
            "outer_contours": [],
            "hole_contours": [],
            "width_mm": 0.0,
            "height_mm": 0.0,
            "bbox_px": (0, 0, 0, 0),
        }

    chosen_outer_idxs = [outer_candidates[0][1]] if single_outer_only else [i for _, i in outer_candidates]
    chosen_outer_set = set(chosen_outer_idxs)

    outer_contours = [contours[i] for i in chosen_outer_idxs]
    min_hole_px = max(12.0, float(min_hole_area_mm2) / max(1e-9, px_area_mm2))
    hole_contours: list[np.ndarray] = []
    for idx, cnt in enumerate(contours):
        parent_idx = int(hier[idx][3])
        if parent_idx in chosen_outer_set:
            area_px = float(cv2.contourArea(cnt))
            if area_px >= min_hole_px:
                hole_contours.append(cnt)

    # Measure combined outer bounding box in mm
    all_pts = np.vstack([c.reshape(-1, 2) for c in outer_contours])
    x0, y0 = int(np.min(all_pts[:, 0])), int(np.min(all_pts[:, 1]))
    x1, y1 = int(np.max(all_pts[:, 0])), int(np.max(all_pts[:, 1]))
    w_mm = round((x1 - x0) * mpp, 2)
    h_mm = round((y1 - y0) * mpp, 2)

    return {
        "outer_contours": outer_contours,
        "hole_contours": hole_contours,
        "width_mm": w_mm,
        "height_mm": h_mm,
        "bbox_px": (x0, y0, x1, y1),
    }


def contours_to_cut_path_records(
    outer_contours: list[np.ndarray],
    hole_contours: list[np.ndarray],
    *,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    layer_id: str = "layer_cut",
    simplify_eps_ratio: float = 0.0006,
) -> list[PathRecord]:
    """Convert outer silhouette + internal hole contours into clean closed PathRecords."""
    out: list[PathRecord] = []

    def _cnt_to_subpath(cnt: np.ndarray) -> tuple[SubpathRecord | None, str]:
        peri = float(cv2.arcLength(cnt, True))
        eps = max(0.5, peri * float(simplify_eps_ratio))
        approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
        if len(approx) < 3:
            return None, ""
        pts = [(float(p[0]) * scale_x, float(p[1]) * scale_y) for p in approx]
        n = len(pts)
        segs = [PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % n]) for i in range(n)]
        sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
        d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z"
        return sp, d_str

    for cnt in outer_contours:
        sp, d_str = _cnt_to_subpath(cnt)
        if sp is not None:
            out.append(PathRecord(
                path_id=f"cut_outer_{uuid.uuid4().hex[:6]}",
                subpaths=(sp,),
                fill="none",
                stroke="#0284c7",
                d_normalized=d_str,
                layer_id=layer_id,
                geometry_kind="traced_outer_silhouette",
            ))
    for cnt in hole_contours:
        sp, d_str = _cnt_to_subpath(cnt)
        if sp is not None:
            out.append(PathRecord(
                path_id=f"cut_hole_{uuid.uuid4().hex[:6]}",
                subpaths=(sp,),
                fill="none",
                stroke="#0891b2",
                d_normalized=d_str,
                layer_id=layer_id,
                geometry_kind="traced_through_hole",
            ))
    return out


class CutSilhouetteTraceDialog(QDialog):
    """Live 2-Slider Cut-Silhouette Preview Dialog (preview Green Outer + Cyan Openings before applying)."""

    def __init__(
        self,
        image_path: str | Path,
        *,
        canvas_w_px: int,
        canvas_h_px: int,
        mm_per_px: float,
        layer_id: str = "layer_cut",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Trace Cut Silhouette — Live Preview (Outer + Openings Only)")
        self.resize(920, 680)
        self._image_path = Path(image_path)
        self._canvas_w_px = max(1, int(canvas_w_px))
        self._canvas_h_px = max(1, int(canvas_h_px))
        self._mm_per_px = max(1e-5, float(mm_per_px))
        self._layer_id = layer_id or "layer_cut"
        self.result_paths: list[PathRecord] = []
        self.last_result: dict[str, Any] = {}

        raw = cv2.imread(str(self._image_path), cv2.IMREAD_UNCHANGED)
        if raw is None:
            raise ValueError(f"Could not read image: {self._image_path}")
        if raw.ndim == 2:
            self._img_bgr = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
            self._alpha = None
        elif raw.shape[2] == 4:
            self._img_bgr = raw[:, :, :3].copy()
            self._alpha = raw[:, :, 3].copy()
        else:
            self._img_bgr = raw[:, :, :3].copy()
            self._alpha = None

        # Downsample working preview copy if huge (>1400 px) so slider drags are instant (<30ms)
        oh, ow = self._img_bgr.shape[:2]
        self._orig_w, self._orig_h = ow, oh
        sc = min(1.0, 1200.0 / max(1, max(ow, oh)))
        if sc < 1.0:
            pw, ph = max(32, int(round(ow * sc))), max(32, int(round(oh * sc)))
            self._work_bgr = cv2.resize(self._img_bgr, (pw, ph), interpolation=cv2.INTER_AREA)
            self._work_alpha = cv2.resize(self._alpha, (pw, ph), interpolation=cv2.INTER_AREA) if self._alpha is not None else None
        else:
            self._work_bgr = self._img_bgr
            self._work_alpha = self._alpha
        self._work_mpp = self._mm_per_px * (float(self._canvas_w_px) / max(1.0, float(self._work_bgr.shape[1])))

        self._build_ui()
        self.update_preview()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Left: Live Overlay Preview Canvas
        left = QVBoxLayout()
        self.lbl_preview = QLabel("Loading preview…")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumSize(520, 560)
        self.lbl_preview.setStyleSheet("background: #1e293b; border: 1px solid #334155; border-radius: 6px;")
        left.addWidget(self.lbl_preview, 1)

        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet(
            "background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 6px; "
            "padding: 8px 10px; font-size: 12px; font-weight: 700; color: #0c4a6e;"
        )
        left.addWidget(self.lbl_stats)
        root.addLayout(left, 3)

        # Right: Simple 2-Slider Controls
        right = QVBoxLayout()
        right.setSpacing(8)
        lbl_hdr = QLabel(
            "<b>Cut-Only Silhouette Trace</b><br>"
            "<span style='color:#475569; font-size:11px;'>"
            "Traces <b>only</b> the outer silhouette (<span style='color:#16a34a;'><b>Green</b></span>) "
            "and white internal openings (<span style='color:#0891b2;'><b>Cyan</b></span>). "
            "Wood grain, carved reliefs, and decorative lines are automatically ignored."
            "</span>"
        )
        lbl_hdr.setWordWrap(True)
        right.addWidget(lbl_hdr)

        form = QFormLayout()
        form.setSpacing(8)

        # Slider 1: Background Cutoff
        bg_box = QHBoxLayout()
        self.slider_bg = QSlider(Qt.Orientation.Horizontal)
        self.slider_bg.setRange(5, 160)
        self.slider_bg.setValue(38)
        self.spin_bg = QSpinBox()
        self.spin_bg.setRange(5, 160)
        self.spin_bg.setValue(38)
        self.slider_bg.valueChanged.connect(self.spin_bg.setValue)
        self.spin_bg.valueChanged.connect(self.slider_bg.setValue)
        self.spin_bg.valueChanged.connect(lambda _v: self.update_preview())
        bg_box.addWidget(self.slider_bg, 1)
        bg_box.addWidget(self.spin_bg)
        form.addRow("Background Cutoff:", bg_box)

        # Slider 2: Minimum Opening Area (mm^2)
        hole_box = QHBoxLayout()
        self.slider_hole = QSlider(Qt.Orientation.Horizontal)
        self.slider_hole.setRange(1, 300)
        self.slider_hole.setValue(15)
        self.spin_hole = QDoubleSpinBox()
        self.spin_hole.setRange(0.5, 1000.0)
        self.spin_hole.setValue(15.0)
        self.spin_hole.setSuffix(" mm²")
        self.slider_hole.valueChanged.connect(lambda v: self.spin_hole.setValue(float(v)))
        self.spin_hole.valueChanged.connect(lambda _v: self.update_preview())
        hole_box.addWidget(self.slider_hole, 1)
        hole_box.addWidget(self.spin_hole)
        form.addRow("Ignore Holes < :", hole_box)

        self.spin_smooth = QSpinBox()
        self.spin_smooth.setRange(0, 6)
        self.spin_smooth.setValue(1)
        self.spin_smooth.setSuffix(" px")
        self.spin_smooth.valueChanged.connect(lambda _v: self.update_preview())
        form.addRow("Seal Pinholes:", self.spin_smooth)

        self.chk_single_outer = QCheckBox("Keep Single Largest Outer Silhouette Only")
        self.chk_single_outer.setChecked(True)
        self.chk_single_outer.toggled.connect(lambda _c: self.update_preview())
        form.addRow("", self.chk_single_outer)

        self.chk_invert = QCheckBox("Invert (Light artwork on dark background)")
        self.chk_invert.setChecked(False)
        self.chk_invert.toggled.connect(lambda _c: self.update_preview())
        form.addRow("", self.chk_invert)
        right.addLayout(form)

        lbl_tip = QLabel(
            "<b>Check before applying:</b><br>"
            "• Green line should hug the outer edge cleanly.<br>"
            "• Cyan lines should appear <i>only</i> inside real open cutouts.<br>"
            "• Raise <b>Ignore Holes &lt;</b> if any tiny glare dot shows up.<br>"
            "• Click <b>Cancel</b> anytime — nothing changes until you click Apply."
        )
        lbl_tip.setWordWrap(True)
        lbl_tip.setStyleSheet("font-size: 11px; color: #334155; background: #f8fafc; padding: 8px; border-radius: 6px; border: 1px solid #e2e8f0;")
        right.addWidget(lbl_tip)
        right.addStretch(1)

        btn_row = QHBoxLayout()
        self.btn_apply = QPushButton("✓ Apply Clean Cut Vectors")
        self.btn_apply.setStyleSheet(
            "background: #15803d; color: white; font-weight: 700; padding: 8px 12px; border-radius: 5px;"
        )
        self.btn_apply.clicked.connect(self._on_apply)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setStyleSheet("padding: 8px 12px;")
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_apply, 2)
        btn_row.addWidget(self.btn_cancel, 1)
        right.addLayout(btn_row)
        root.addLayout(right, 2)

    def update_preview(self) -> None:
        res = extract_cut_silhouette_and_openings(
            self._work_bgr,
            mm_per_px=self._work_mpp,
            bg_cutoff=int(self.spin_bg.value()),
            min_hole_area_mm2=float(self.spin_hole.value()),
            smooth_px=int(self.spin_smooth.value()),
            invert=self.chk_invert.isChecked(),
            single_outer_only=self.chk_single_outer.isChecked(),
            alpha_mask=self._work_alpha,
        )
        self.last_result = res
        vis = self._work_bgr.copy()
        thick_o = max(2, int(round(max(vis.shape[:2]) / 380.0)))
        thick_h = max(2, int(round(max(vis.shape[:2]) / 460.0)))
        if res["outer_contours"]:
            cv2.drawContours(vis, res["outer_contours"], -1, (74, 222, 128), thick_o)   # Green (BGR)
        if res["hole_contours"]:
            cv2.drawContours(vis, res["hole_contours"], -1, (235, 206, 6), thick_h)    # Cyan (BGR)

        rgb = cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)
        h_v, w_v = rgb.shape[:2]
        qimg = QImage(rgb.data, w_v, h_v, w_v * 3, QImage.Format.Format_RGB888).copy()
        pix = QPixmap.fromImage(qimg).scaled(
            max(480, self.lbl_preview.width() - 8),
            max(520, self.lbl_preview.height() - 8),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.lbl_preview.setPixmap(pix)

        n_o = len(res["outer_contours"])
        n_h = len(res["hole_contours"])
        self.lbl_stats.setText(
            f"Preview: {n_o} Outer Silhouette (Green) + {n_h} Internal Opening(s) (Cyan)  ·  "
            f"Measured Size: {res['width_mm']:.1f} × {res['height_mm']:.1f} mm"
        )
        self.btn_apply.setEnabled(n_o > 0)

    def _on_apply(self) -> None:
        # Run final high-precision extraction on full-resolution image so curves are razor sharp
        full_mpp = self._mm_per_px * (float(self._canvas_w_px) / max(1.0, float(self._orig_w)))
        res = extract_cut_silhouette_and_openings(
            self._img_bgr,
            mm_per_px=full_mpp,
            bg_cutoff=int(self.spin_bg.value()),
            min_hole_area_mm2=float(self.spin_hole.value()),
            smooth_px=int(self.spin_smooth.value()),
            invert=self.chk_invert.isChecked(),
            single_outer_only=self.chk_single_outer.isChecked(),
            alpha_mask=self._alpha,
        )
        sx = float(self._canvas_w_px) / max(1.0, float(self._orig_w))
        sy = float(self._canvas_h_px) / max(1.0, float(self._orig_h))
        self.result_paths = contours_to_cut_path_records(
            res["outer_contours"],
            res["hole_contours"],
            scale_x=sx,
            scale_y=sy,
            layer_id=self._layer_id,
        )
        self.last_result = res
        self.accept()

