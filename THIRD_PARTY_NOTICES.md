# Third-Party Notices — CNC Vector Studio

This inventory records the direct Python packages pinned in `pyproject.toml` and their primary licenses as verified on PyPI (`2026-11-20`). Before commercial redistribution of a packaged binary, inspect the full transitive native libraries bundled inside `PySide6-Essentials`, `Pillow`, and `opencv-python-headless` wheels.

| Package | Pinned Version | Direct License | Source / Notes |
|---|---|---|---|
| `PySide6-Essentials` | `6.12.0` | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` | https://pypi.org/project/PySide6-Essentials/ — Qt for Python core GUI (`QtCore`, `QtGui`, `QtWidgets`). Dynamic linking (`--onedir`) used to keep Qt shared libraries replaceable under LGPLv3. |
| `vtracer` | `0.6.15` | `MIT` (PyPI) / `MIT OR Apache-2.0` (upstream) | https://github.com/visioncortex/vtracer — Rust/PyO3 raster-to-vector tracer. |
| `Pillow` | `13.0.0` | `MIT-CMU` | https://github.com/python-pillow/Pillow — Image decoding, EXIF orientation, RGBA normalization. |
| `opencv-python-headless` | `5.1.0.95` | `Apache-2.0` | https://github.com/opencv/opencv-python — Grayscale/threshold/bilateral/morphology preprocessing. |
| `svgelements` | `1.9.6` | `MIT` | https://github.com/meerk40t/svgelements — SVG path & transform parser. |
| `ezdxf` | `1.4.5` | `MIT` | https://github.com/mozman/ezdxf — DXF CAD writer. |
| `numpy` | `2.5.5` | `BSD-3-Clause` | https://numpy.org/ — Numerical array dependency of OpenCV. |
| `pyinstaller` | `6.22.3` | `GPLv2-or-later` with Bootloader Exception | https://pyinstaller.org/ — Packaging tool (bootloader exception permits commercial app bundles). |

