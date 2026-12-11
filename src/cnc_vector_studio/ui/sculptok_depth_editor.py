"""SculptOK-Style Free Offline Depth Map Editor Pro for CNC Vector Studio.

Features (100% local, zero credits):
- Live Depth Histogram + Min/Max/Mean/Median + Black/White Clip %
- Cleanup & Tone Shaping: Smart Denoise, Detail Protection, Highlights, Shadows,
  Midtone, Contrast, Black Point, White Point, Invert, Normalize Protection
- Press-and-Hold 'Hold for Before' comparison
- 1-Click Local Background Removal (GrabCut)
- Free 2K / 4K Upscale + 16-bit PNG (Aspire) / 32-bit Float TIFF Export
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)


class _HistogramWidget(QWidget):
    """Live 256-bin depth histogram widget."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(110)
        self.setMaximumHeight(125)
        self._hist = np.zeros(256, dtype=np.float32)

    def set_depth(self, depth_01: np.ndarray) -> None:
        u8 = np.clip(depth_01 * 255.0, 0, 255).astype(np.uint8)
        h, _ = np.histogram(u8.ravel(), bins=256, range=(0, 256))
        mx = float(np.max(h)) if h.size else 1.0
        self._hist = (h.astype(np.float32) / max(1.0, mx))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0f172a"))
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2:
            return
        p.setPen(QColor("#38bdf8"))
        for i in range(256):
            x = int(i * w / 256)
            bh = int(self._hist[i] * (h - 8))
            p.drawLine(x, h - 2, x, h - 2 - bh)


class SculptokDepthEditorDialog(QDialog):
    """Offline Depth Map Editor Pro with Histogram, Tone/Cleanup, Remove BG, and 4K/16-bit/32-bit Export."""

    def __init__(
        self,
        parent: QWidget | None = None,
        depth_01: np.ndarray | None = None,
        source_rgb: np.ndarray | None = None,
        on_apply: Any = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Depth Map Editor Pro — Free Offline (Histogram · Tone · 4K · Remove BG)")
        self.resize(1120, 680)
        self._on_apply = on_apply
        self._source_rgb = source_rgb
        if depth_01 is not None and depth_01.size > 0:
            self._orig_depth = np.clip(depth_01.astype(np.float32), 0.0, 1.0)
        elif source_rgb is not None and source_rgb.size > 0:
            g = cv2.cvtColor(source_rgb[:, :, :3], cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
            self._orig_depth = g
        else:
            self._orig_depth = np.zeros((320, 320), dtype=np.float32)
        self._fg_mask: np.ndarray | None = None
        self._cur_depth = self._orig_depth.copy()
        self._holding_before = False

        root = QHBoxLayout(self)

        # LEFT: Cleanup & Tone Sliders
        left = QVBoxLayout()
        grp_clean = QGroupBox("Cleanup & Tone Shaping")
        cf = QFormLayout(grp_clean)

        self.sl_denoise = self._mk_slider(0, 100, 0)
        self.sl_detail = self._mk_slider(0, 100, 70)
        self.sl_highlights = self._mk_slider(-100, 100, 0)
        self.sl_shadows = self._mk_slider(-100, 100, 0)
        self.sl_midtone = self._mk_slider(30, 250, 100)
        self.sl_contrast = self._mk_slider(-100, 100, 0)
        self.sl_black = self._mk_slider(0, 45, 0)
        self.sl_white = self._mk_slider(55, 100, 100)
        self.sl_dark_lift = self._mk_slider(0, 100, 0)
        self.chk_invert = QCheckBox("Invert Height")
        self.chk_norm = QCheckBox("Normalize Protection")
        self.chk_norm.setChecked(True)
        self.chk_invert.toggled.connect(self._recompute)
        self.chk_norm.toggled.connect(self._recompute)

        cf.addRow("Smart Denoise:", self.sl_denoise)
        cf.addRow("Detail Protection:", self.sl_detail)
        cf.addRow("Highlights:", self.sl_highlights)
        cf.addRow("Shadows:", self.sl_shadows)
        cf.addRow("Midtone:", self.sl_midtone)
        cf.addRow("Contrast:", self.sl_contrast)
        cf.addRow("Black Point (%):", self.sl_black)
        cf.addRow("White Point (%):", self.sl_white)
        cf.addRow("Dark-Pigment Lift (Hair/Cloth):", self.sl_dark_lift)
        cf.addRow(self.chk_invert)
        cf.addRow(self.chk_norm)
        left.addWidget(grp_clean)

        btn_bg = QPushButton("1-Click Remove BG (Local GrabCut)")
        btn_bg.setStyleSheet("background:#0369a1; color:white; font-weight:700; padding:6px; border-radius:4px;")
        btn_bg.clicked.connect(self._on_remove_bg)
        left.addWidget(btn_bg)

        btn_face = QPushButton("Face Detail Preset (Eyes / Nose / Veil)")
        btn_face.setStyleSheet("background:#7c3aed; color:white; font-weight:700; padding:6px; border-radius:4px;")
        btn_face.clicked.connect(self._on_face_preset)
        left.addWidget(btn_face)

        btn_hold = QPushButton("Hold for Before")
        btn_hold.pressed.connect(self._on_hold_pressed)
        btn_hold.released.connect(self._on_hold_released)
        left.addWidget(btn_hold)

        btn_reset = QPushButton("Reset All Sliders")
        btn_reset.clicked.connect(self._on_reset)
        left.addWidget(btn_reset)
        left.addStretch(1)
        root.addLayout(left, 1)

        # CENTER: Live 16-bit Depth + 3D Clay Split Preview
        center = QVBoxLayout()
        self.lbl_preview = QLabel("Depth Preview")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setStyleSheet("background:#1e293b; border-radius:6px;")
        center.addWidget(self.lbl_preview, 1)
        self.lbl_info = QLabel("Ready")
        self.lbl_info.setStyleSheet("font-size: 11px; color: #0f766e; font-weight: 700;")
        center.addWidget(self.lbl_info)
        root.addLayout(center, 2)

        # RIGHT: Live Histogram + Clipping + 2K/4K & Bit-Depth Export
        right = QVBoxLayout()
        grp_hist = QGroupBox("Live Depth Histogram")
        hl = QVBoxLayout(grp_hist)
        self.hist_widget = _HistogramWidget()
        hl.addWidget(self.hist_widget)
        self.lbl_stats = QLabel("Min: 0 | Max: 255 | Mean: 0 | Median: 0")
        self.lbl_stats.setStyleSheet("font-size: 10px; color: #334155;")
        self.lbl_clip = QLabel("Black clip: 0.00% | White clip: 0.00%")
        self.lbl_clip.setStyleSheet("font-size: 10px; font-weight: 700; color: #0f172a;")
        hl.addWidget(self.lbl_stats)
        hl.addWidget(self.lbl_clip)
        right.addWidget(grp_hist)

        grp_exp = QGroupBox("Free High-Res Export (No Credits)")
        ef = QFormLayout(grp_exp)
        self.combo_res = QComboBox()
        self.combo_res.addItem("Original Resolution", 0)
        self.combo_res.addItem("2K Upscale (2048 px)", 2048)
        self.combo_res.addItem("4K Upscale (4096 px)", 4096)
        self.combo_bits = QComboBox()
        self.combo_bits.addItem("16-bit PNG (Aspire Recommended)", "png16")
        self.combo_bits.addItem("32-bit Float TIFF", "tiff32")
        self.combo_bits.addItem("8-bit PNG (Preview)", "png8")
        ef.addRow("Output Size:", self.combo_res)
        ef.addRow("Bit Depth:", self.combo_bits)
        btn_exp = QPushButton("Export Depth Map…")
        btn_exp.setStyleSheet("background:#0f766e; color:white; font-weight:700; padding:7px; border-radius:4px;")
        btn_exp.clicked.connect(self._on_export)
        ef.addRow(btn_exp)
        if self._on_apply is not None:
            btn_apply = QPushButton("✓ Apply to Active Relief")
            btn_apply.setStyleSheet("background:#1d4ed8; color:white; font-weight:700; padding:7px; border-radius:4px;")
            btn_apply.clicked.connect(self._on_apply_clicked)
            ef.addRow(btn_apply)
        right.addWidget(grp_exp)
        right.addStretch(1)
        root.addLayout(right, 1)

        self._recompute()

    def _mk_slider(self, lo: int, hi: int, val: int) -> QSlider:
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        s.setValue(val)
        s.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        s.installEventFilter(self)
        s.valueChanged.connect(self._recompute)
        return s

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent

        if event.type() == QEvent.Type.Wheel and isinstance(obj, QSlider) and not obj.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)

    def _on_face_preset(self) -> None:
        for sl, v in (
            (self.sl_denoise, 18),
            (self.sl_detail, 88),
            (self.sl_highlights, 12),
            (self.sl_shadows, 16),
            (self.sl_midtone, 118),
            (self.sl_contrast, 18),
            (self.sl_black, 2),
            (self.sl_white, 98),
        ):
            sl.blockSignals(True)
            sl.setValue(v)
            sl.blockSignals(False)
        self._recompute()
        self.lbl_info.setText("✓ Applied Face Detail Preset (smooth skin, raised midtones, preserved eyes/nose/veil).")

    def _on_apply_clicked(self) -> None:
        if callable(self._on_apply):
            self._on_apply(self._cur_depth.copy())
            self.accept()

    def _on_reset(self) -> None:
        for sl, v in (
            (self.sl_denoise, 0),
            (self.sl_detail, 70),
            (self.sl_highlights, 0),
            (self.sl_shadows, 0),
            (self.sl_midtone, 100),
            (self.sl_contrast, 0),
            (self.sl_black, 0),
            (self.sl_white, 100),
            (self.sl_dark_lift, 0),
        ):
            sl.blockSignals(True)
            sl.setValue(v)
            sl.blockSignals(False)
        self.chk_invert.setChecked(False)
        self.chk_norm.setChecked(True)
        self._fg_mask = None
        self._recompute()

    def _on_hold_pressed(self) -> None:
        self._holding_before = True
        self._update_preview(self._orig_depth)

    def _on_hold_released(self) -> None:
        self._holding_before = False
        self._update_preview(self._cur_depth)

    def _on_remove_bg(self) -> None:
        if self._source_rgb is None or self._source_rgb.size == 0:
            self.lbl_info.setText("No color source image available for GrabCut Remove BG.")
            return
        rgb = self._source_rgb[:, :, :3].copy()
        h, w = rgb.shape[:2]
        mask = np.zeros((h, w), np.uint8)
        bgd = np.zeros((1, 65), np.float64)
        fgd = np.zeros((1, 65), np.float64)
        rect = (max(2, int(w * 0.04)), max(2, int(h * 0.04)), max(8, int(w * 0.92)), max(8, int(h * 0.92)))
        try:
            cv2.grabCut(rgb, mask, rect, bgd, fgd, 3, cv2.GC_INIT_WITH_RECT)
            fg = np.where((mask == 2) | (mask == 0), 0, 1).astype(bool)
            if fg.shape != self._orig_depth.shape:
                fg = cv2.resize(fg.astype(np.uint8), (self._orig_depth.shape[1], self._orig_depth.shape[0]), interpolation=cv2.INTER_NEAREST).astype(bool)
            self._fg_mask = fg
            self.lbl_info.setText("✓ Local GrabCut Remove BG applied (background zeroed).")
            self._recompute()
        except Exception as exc:
            self.lbl_info.setText(f"Remove BG failed: {exc}")

    def _recompute(self) -> None:
        d = self._orig_depth.copy()
        if self._fg_mask is not None:
            d = np.where(self._fg_mask, d, 0.0)
        if self.chk_norm.isChecked() and float(np.max(d) - np.min(d)) > 1e-5:
            d = (d - float(np.min(d))) / max(1e-5, float(np.max(d) - np.min(d)))

        den = self.sl_denoise.value()
        if den > 0:
            sig_s = 1.0 + (den / 100.0) * 8.0
            sig_c = 0.05 + (1.0 - self.sl_detail.value() / 100.0) * 0.35
            d = cv2.bilateralFilter(d.astype(np.float32), d=5, sigmaColor=sig_c, sigmaSpace=sig_s)

        bp = self.sl_black.value() / 100.0
        wp = max(bp + 0.05, self.sl_white.value() / 100.0)
        d = np.clip((d - bp) / (wp - bp), 0.0, 1.0)

        gamma = max(0.3, self.sl_midtone.value() / 100.0)
        d = np.power(np.clip(d, 0.0, 1.0), 1.0 / gamma)

        hi = self.sl_highlights.value() / 100.0
        sh = self.sl_shadows.value() / 100.0
        d = np.clip(d + hi * np.power(d, 2.0) * 0.35 + sh * np.power(1.0 - d, 2.0) * 0.35, 0.0, 1.0)

        con = 1.0 + (self.sl_contrast.value() / 100.0) * 0.8
        d = np.clip((d - 0.5) * con + 0.5, 0.0, 1.0)

        if self.chk_invert.isChecked():
            d = 1.0 - d
        dark_lift = self.sl_dark_lift.value() / 100.0
        if dark_lift > 0.01 and self._source_rgb is not None and self._source_rgb.size > 0:
            src_g = cv2.cvtColor(self._source_rgb[:, :, :3], cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
            if src_g.shape != d.shape:
                src_g = cv2.resize(src_g, (d.shape[1], d.shape[0]), interpolation=cv2.INTER_AREA)
            fg = self._fg_mask if self._fg_mask is not None else (d > 1e-4)
            # Detect dark painted foreground pixels (hair, dark cloth, eyebrows) and lift toward local neighborhood
            dark_w = np.clip((0.38 - src_g) / 0.38, 0.0, 1.0) * fg.astype(np.float32)
            local_env = cv2.GaussianBlur(d, (0, 0), sigmaX=14.0)
            target_d = np.maximum(d, local_env * 0.92 + 0.12)
            d = np.clip(d * (1.0 - dark_lift * dark_w) + target_d * (dark_lift * dark_w), 0.0, 1.0)
        if self._fg_mask is not None:
            d = np.where(self._fg_mask, d, 0.0)

        self._cur_depth = d.astype(np.float32)
        if not self._holding_before:
            self._update_preview(self._cur_depth)

    def _update_preview(self, depth_01: np.ndarray) -> None:
        self.hist_widget.set_depth(depth_01)
        u8 = np.clip(depth_01 * 255.0, 0, 255).astype(np.uint8)
        b_clip = float(np.mean(u8 <= 1) * 100.0)
        w_clip = float(np.mean(u8 >= 254) * 100.0)
        self.lbl_stats.setText(f"Min: {int(u8.min())} | Max: {int(u8.max())} | Mean: {int(u8.mean())} | Median: {int(np.median(u8))}")
        self.lbl_clip.setText(f"Black clip: {b_clip:.2f}% | White clip: {w_clip:.2f}%")

        gy, gx = np.gradient(depth_01 * 6.0)
        shade = np.clip(0.32 + 0.68 * np.clip(-gx * 0.45 - gy * 0.50 + 0.74, 0.0, 1.0), 0.0, 1.0)
        clay = np.stack([shade * 224.0, shade * 184.0, shade * 142.0], axis=-1).clip(0, 255).astype(np.uint8)
        gray_rgb = cv2.cvtColor(u8, cv2.COLOR_GRAY2RGB)
        both = np.hstack([gray_rgb, clay])
        qimg = QImage(both.data, both.shape[1], both.shape[0], both.shape[1] * 3, QImage.Format.Format_RGB888).copy()
        self.lbl_preview.setPixmap(QPixmap.fromImage(qimg).scaled(560, 520, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _on_export(self) -> None:
        fmt = str(self.combo_bits.currentData() or "png16")
        ext = ".tif" if fmt == "tiff32" else ".png"
        path, _ = QFileDialog.getSaveFileName(self, "Export Depth Map", f"depth_map_pro{ext}", f"Depth Map (*{ext})")
        if not path:
            return
        d = self._cur_depth.copy()
        target_max = int(self.combo_res.currentData() or 0)
        if target_max > 0:
            h, w = d.shape[:2]
            scale = target_max / float(max(h, w))
            if scale > 1.01:
                d = cv2.resize(d, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_LANCZOS4)
                d = np.clip(d, 0.0, 1.0)
        out_p = Path(path)
        if fmt == "tiff32":
            cv2.imwrite(str(out_p), d.astype(np.float32))
        elif fmt == "png8":
            cv2.imwrite(str(out_p), np.clip(np.round(d * 255.0), 0, 255).astype(np.uint8))
        else:
            cv2.imwrite(str(out_p), np.clip(np.round(d * 65535.0), 0, 65535).astype(np.uint16))
        self.lbl_info.setText(f"✓ Exported {fmt.upper()} ({d.shape[1]}×{d.shape[0]}) → {out_p.name}")
