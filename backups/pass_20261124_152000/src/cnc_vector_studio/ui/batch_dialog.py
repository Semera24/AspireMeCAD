"""Batch conversion dialog with failure isolation and collision handling."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from cnc_vector_studio.domain.models import VectorDocument
from cnc_vector_studio.domain.presets import PRESETS
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.exporting.svg_exporter import export_svg_atomic
from cnc_vector_studio.geometry.svg_parser import parse_svg_to_records
from cnc_vector_studio.imaging.loader import load_and_normalize_image
from cnc_vector_studio.imaging.preprocess import prepare_image_for_tracing
from cnc_vector_studio.tracing.vtracer_adapter import get_vtracer_version, trace_image


class BatchConvertDialog(QDialog):
    """Sequential offline batch converter with per-file error isolation."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Batch Convert Images")
        self.resize(620, 460)
        self._input_files: list[Path] = []
        self._output_dir: Path | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        top_btns = QHBoxLayout()
        btn_add = QPushButton("Select Images...")
        btn_add.clicked.connect(self._on_select_images)
        btn_out = QPushButton("Output Folder...")
        btn_out.clicked.connect(self._on_select_output)
        self.lbl_out = QLabel("Output: (not selected)")
        top_btns.addWidget(btn_add)
        top_btns.addWidget(btn_out)
        top_btns.addWidget(self.lbl_out, stretch=1)
        layout.addLayout(top_btns)

        form = QFormLayout()
        self.combo_preset = QComboBox()
        self.combo_preset.addItems(list(PRESETS.keys()))

        self.combo_format = QComboBox()
        self.combo_format.addItems(["SVG", "DXF", "SVG + DXF"])

        self.spin_width = QDoubleSpinBox()
        self.spin_width.setRange(0.01, 100000.0)
        self.spin_width.setValue(300.0)
        self.spin_width.setSuffix(" mm")

        form.addRow("Preset:", self.combo_preset)
        form.addRow("Format:", self.combo_format)
        form.addRow("Target Width:", self.spin_width)
        layout.addLayout(form)

        self.list_log = QListWidget()
        layout.addWidget(self.list_log, stretch=1)

        bottom = QHBoxLayout()
        self.btn_run = QPushButton("Run Batch")
        self.btn_run.clicked.connect(self._on_run_batch)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        bottom.addStretch()
        bottom.addWidget(self.btn_run)
        bottom.addWidget(btn_close)
        layout.addLayout(bottom)

    def _on_select_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Images for Batch",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.gif)",
        )
        if files:
            self._input_files = [Path(f) for f in files]
            self.list_log.clear()
            for p in self._input_files:
                self.list_log.addItem(f"Queued: {p.name}")

    def _on_select_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Output Folder")
        if folder:
            self._output_dir = Path(folder)
            self.lbl_out.setText(f"Output: {self._output_dir}")

    @staticmethod
    def _unique_dest(folder: Path, stem: str, ext: str) -> Path:
        candidate = folder / f"{stem}{ext}"
        idx = 1
        while candidate.exists():
            candidate = folder / f"{stem}_{idx}{ext}"
            idx += 1
        return candidate

    def _on_run_batch(self) -> None:
        if not self._input_files:
            QMessageBox.warning(self, "No Files", "Select one or more input images first.")
            return
        if self._output_dir is None:
            QMessageBox.warning(self, "No Output Folder", "Select an output folder first.")
            return

        preset = PRESETS[self.combo_preset.currentText()]
        fmt = self.combo_format.currentText()
        width_mm = self.spin_width.value()
        engine_ver = get_vtracer_version()

        self.list_log.clear()
        ok_count = 0
        fail_count = 0
        tmp_root = Path(tempfile.mkdtemp(prefix="cnc_batch_"))
        try:
            for i, src in enumerate(self._input_files):
                item_dir = tmp_root / f"item_{i}"
                try:
                    info = load_and_normalize_image(src, item_dir)
                    prep_path = item_dir / "prepared.png"
                    prepare_image_for_tracing(info.normalized_rgba_path, prep_path, preset.prep)
                    raw_svg = trace_image(prep_path, item_dir / "raw.svg", preset.trace)
                    paths, stats = parse_svg_to_records(raw_svg)
                    doc = VectorDocument(
                        canvas_width_px=info.width,
                        canvas_height_px=info.height,
                        physical_width_mm=width_mm,
                        raw_svg=raw_svg,
                        paths=paths,
                        stats=stats,
                        engine_name="vtracer",
                        engine_version=engine_ver,
                        prep_settings=preset.prep,
                        trace_settings=preset.trace,
                    )
                    written: list[str] = []
                    if "SVG" in fmt:
                        out_svg = self._unique_dest(self._output_dir, src.stem, ".svg")
                        export_svg_atomic(doc, out_svg, source_image_path=src)
                        written.append(out_svg.name)
                    if "DXF" in fmt:
                        out_dxf = self._unique_dest(self._output_dir, src.stem, ".dxf")
                        export_dxf_atomic(doc, out_dxf, source_image_path=src)
                        written.append(out_dxf.name)
                    ok_count += 1
                    self.list_log.addItem(f"OK: {src.name} -> {', '.join(written)}")
                except Exception as exc:
                    fail_count += 1
                    self.list_log.addItem(f"FAIL: {src.name} -> {exc}")
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

        QMessageBox.information(
            self,
            "Batch Complete",
            f"Finished: {ok_count} succeeded, {fail_count} failed.",
        )

