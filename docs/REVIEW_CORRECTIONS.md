# Review Corrections & Clarifications — CNC Vector Studio

**Date:** 2026-11-20  
**Scope:** Self-audit of [GEMINI_REVIEW_RESULTS.md](file:///Users/yonassayfu/Documents/Project/PhotoSvg/docs/GEMINI_REVIEW_RESULTS.md) to correct unsupported claims, excessive certainty, blanket legal statements, and severity classifications.  
**Constraint:** Manual validation only; no automated test suites; no application code or existing project documents modified.

---

## 1. Exact-Release Package & License Verification (Primary Sources)

All versions and wheel tags below were verified directly from PyPI release JSON (`https://pypi.org/pypi/<package>/json`) on **2026-11-20**. Transitive native libraries inside binary wheels remain unaudited until `T011`.

| Package & Pin | Direct License (Primary Source) | Verified Primary Source Links | Wheel / Platform Notes |
|---|---|---|---|
| `vtracer==0.6.15` | `MIT` (PyPI metadata); `MIT OR Apache-2.0` (upstream repo `LICENSE` / `Cargo.toml`) | [PyPI](https://pypi.org/project/vtracer/) · [GitHub LICENSE](https://github.com/visioncortex/vtracer/blob/master/LICENSE) | Wheels for `macosx_arm64`, `macosx_x86_64`, `win_amd64` across **`cp37`–`cp314` (`cp315=False`)**. |
| `PySide6==6.12.0` | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` (Commercial option from Qt) | [PyPI](https://pypi.org/project/PySide6/) · [Qt Licensing](https://www.qt.io/licensing/) | `abi3` wheels (`macosx_universal2`, `win_amd64`), `Requires-Python: >=3.10, <3.16`. |
| `Pillow==13.0.0` | `MIT-CMU` | [PyPI](https://pypi.org/project/pillow/) · [GitHub LICENSE](https://github.com/python-pillow/Pillow/blob/main/LICENSE) | Wheels for `macosx_arm64`, `macosx_x86_64`, `win_amd64` (`cp311`–`cp315`). |
| `opencv-python-headless==5.1.0.95` | `Apache-2.0` (bundles third-party codecs) | [PyPI](https://pypi.org/project/opencv-python-headless/) · [GitHub](https://github.com/opencv/opencv-python) | Wheels for `macosx_arm64`, `macosx_x86_64`, `win_amd64` (`abi3`). |
| `svgelements==1.9.6` | `MIT` | [PyPI](https://pypi.org/project/svgelements/) · [GitHub](https://github.com/meerk40t/svgelements) | `py3-none-any`; `requires_dist: None`. |
| `svgpathtools==1.8.0` | `MIT` | [PyPI](https://pypi.org/project/svgpathtools/) · [GitHub](https://github.com/mathandy/svgpathtools) | `py3-none-any`; requires `numpy`, `svgwrite`, `scipy`. |
| `ezdxf==1.4.5` | `MIT` | [PyPI](https://pypi.org/project/ezdxf/) · [GitHub LICENSE](https://github.com/mozman/ezdxf/blob/master/LICENSE) | `macosx_arm64`, `macosx_x86_64`, `universal2`, `win_amd64`; `Requires-Python: >=3.10`. |
| `pyinstaller==6.22.3` | `GPLv2-or-later` with Bootloader Exception | [PyPI](https://pypi.org/project/pyinstaller/) · [COPYING.txt](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt) | `py3-none-macosx_11_0_universal2`, `py3-none-win_amd64`; `Requires-Python: >=3.8, <3.16`. |
| `nuitka==4.3.5` | `AGPL-3.0` (compiler) with Runtime Exception (`LICENSE-RUNTIME.txt`) | [PyPI](https://pypi.org/project/Nuitka/) · [Nuitka Commercial/Licensing](https://nuitka.net/doc/commercial.html) | `sdist` (`wheels=0`); requires C compiler on target OS. |
| `potracer==0.0.4` | `GPLv2+` (tracks upstream Potrace dual-license) | [PyPI](https://pypi.org/project/potracer/) · [GitHub](https://github.com/tatarize/potrace) | `py3-none-any`; pure Python port of Potrace 1.16. |
| `pypotrace==0.3` | `GPL` | [PyPI](https://pypi.org/project/pypotrace/) | `sdist` only (no Mac/Win wheels); requires C `libpotrace` + AGG headers. |

---

## 2. Compiler Licensing vs. Compiled Output Obligations

`GEMINI_REVIEW_RESULTS.md` previously conflated Nuitka's `AGPL-3.0` compiler license with obligations on the compiled output:
- **Correction:** `Nuitka` itself is licensed under `AGPL-3.0`, **not** the compiled user application. Nuitka provides a runtime exception (`LICENSE-RUNTIME.txt`) permitting proprietary/commercial distribution of compiled Python code without AGPL copyleft attaching to the user's application code. (`Nuitka Commercial` is an optional paid tier for extra features such as encryption/IP protection.)
- Similarly, `PyInstaller` is `GPLv2-or-later` with a **Bootloader Exception** (`COPYING.txt`) that allows bundling proprietary applications without GPL attaching to the application's own code.
- **What still governs output:** The licenses of the **bundled dependencies themselves** (`PySide6` LGPLv3, `Pillow`, `OpenCV` bundled codecs, etc.), not the packager/compiler license.

---

## 3. Corrections on LGPLv3 Library Replacement, `--onefile` vs. `--onedir`, and Potrace

Avoid blanket legal conclusions; treat these as **engineering choices subject to legal review** before commercial release:

- **Qt library replacement (`--onedir` vs. `--onefile`):** `GEMINI_REVIEW_RESULTS.md` overstated that `--onefile` flatly violates LGPLv3. In fact, PyInstaller's `--onefile` extracts shared libraries at runtime rather than statically linking them, whereas LGPLv3 Section 4 requires that users be able to replace/relink the LGPL library (alongside license notices and Qt source availability). Using **`--onedir`** makes the `.dll`/`.dylib` files directly visible and replaceable on disk without unpacking an archive, which is a more conservative engineering choice under LGPLv3—not a substitute for legal counsel if commercial distribution is pursued.
- **Potrace wrappers vs. external CLI:** `pypotrace` (C extension) and `potracer` (pure Python port) are both `GPLv2+` in-process libraries. Invoking a user-installed external `potrace` CLI over files/pipes is a separate architectural boundary, but whether a tight wrapper around an external GPL CLI creates a combined work depends on legal interpretation and cannot be cleared here. Keep Potrace out of the default bundle (`D08`).

---

## 4. Why Python 3.12 (or 3.13) Is Preferred Over System Python 3.15.0

`GEMINI_REVIEW_RESULTS.md` previously cited `PySide6 6.12.0`'s `Requires-Python: <3.16,>=3.10`—which actually **permits** Python 3.15 and includes `cp315` (`abi3`) wheels.
- **Actual wheel-compatibility reason:** **`vtracer==0.6.15` publishes prebuilt binary wheels only up to `cp314` (`cp312=True`, `cp313=True`, `cp314=True`, `cp315=False`)**. On this workstation's `Python 3.15.0` (`arm64`), `pip install vtracer==0.6.15` has no prebuilt `cp315` wheel and would attempt a local Rust/PyO3 source build or fail.
- **Correction:** Pin **Python 3.12** (the conservative baseline in `D09`, or `3.13`) in an isolated virtual environment so all core native dependencies (`vtracer`, `PySide6`, `Pillow`, `opencv-python-headless`, `ezdxf`) resolve from prebuilt wheels.

---

## 5. Replacing "100% Parity" and Absolute Claims with Verifiable Manual Criteria

`GEMINI_REVIEW_RESULTS.md` used unguarded phrasing ("guarantees 100% parity", "trivial", "completely exposed"). Replace those with concrete, manually verifiable criteria:
- **Preview vs. Exported SVG (`R06`, `R10`, `T023`):** Instead of claiming "100% parity," require that the preview renders the exact parsed `svgelements` path model via `QPainterPath` (supporting a **Fill / Wireframe** toggle) and that `R10` statistics (path count, explicit-closed vs. coincident-endpoint vs. open contours, segment count) are computed from that same internal model and manually spot-checked against an exported SVG opened in Illustrator (`M08`, `M10`).
- **Aspire/Illustrator Scaling (`M06`, `M08`):** Rather than assuming SVG DPI behavior in Aspire before testing, treat `width="{W}mm" height="{H}mm" viewBox="0 0 {Pw} {Ph}"` as an **unverified import hypothesis** to be checked manually in `P1`/`P2` on the user's actual Illustrator and Aspire versions.

---

## 6. New Gaps vs. Items Already Addressed in Codex's Design

| Topic | Status in Existing Docs | What Is Actually New |
|---|---|---|
| `vtracer` PyPI (`0.6.15`) vs `master` (`1.0` alpha) API | **Already addressed** (`DEPENDENCIES.md`, `DESIGN.md`) | Confirmed exact `0.6.15` wheel tags (`cp37`–`cp314`, no `cp315`). |
| Potrace GPLv2+ commercial risk & no auto-bundling | **Already addressed** (`DEPENDENCIES.md`, `DECISIONS.md` `D08`) | Verified `pypotrace 0.3` (no Mac/Win wheels) and `potracer 0.0.4` (`GPLv2+`). |
| Explicit closed vs. open contours & stacked color overlaps | **Already addressed** (`REQUIREMENTS.md` `R10`, `DESIGN.md`) | — |
| Transitive license audit (`THIRD_PARTY_NOTICES`) | **Already addressed** (`DEPENDENCIES.md`, `T011`) | — |
| Python `3.12` candidate + wheel verification | **Already addressed** (`DESIGN.md`, `D09`, `T010`) | Concrete blocker: local Mac is `3.15.0` and `vtracer 0.6.15` lacks `cp315` wheels. |
| `svgelements` vs `svgpathtools` (`scipy` bloat) | **New gap** | `svgpathtools 1.8.0` pulls in `scipy`; `svgelements 1.9.6` has zero dependencies. |
| `QPainterPath` + Fill/Wireframe toggle vs `QtSvg` | **New gap** | `DEPENDENCIES.md` proposed `QtSvg`, which hides overlapping strokes and doesn't render the internal path model directly. |
| Early Aspire SVG scale smoke test (before `P3` `T032`) | **New gap** | `ROADMAP.md` defers Aspire checks to `T032` (P3), risking late discovery of SVG DPI/unit scaling issues. |
| `spawn` worker process Qt-isolation & path/shared-mem IPC | **New gap** | `DESIGN.md` specifies a worker process (`jobs/`) and 100 MP cap, but not keeping `PySide6` out of worker imports or avoiding raw-buffer Pipe pickling. |
| `--onedir` vs `--onefile` & Nuitka/PyInstaller license distinction | **New gap (refined)** | Clarifies compiler exceptions vs. PySide6 LGPLv3 shared-library replacement ergonomics. |

---

## 7. Reclassified Severity

### Implementation Blockers (Resolve in `T010`–`T013` before `P2` UI/pipeline coding)
1. **Python 3.12/3.13 venv pinning:** Required because `vtracer==0.6.15` has no `cp315` wheels for local Python `3.15.0`.
2. **Select `svgelements==1.9.6` over `svgpathtools==1.8.0`:** Avoids `scipy` dependency and aligns parser with internal path model.
3. **Worker process (`jobs/`) isolation:** Keep `PySide6` out of worker imports and pass file paths/shared memory rather than large RGBA buffers over `spawn` IPC.
4. **Preview renderer choice (`QPainterPath` vs. `QtSvg`):** Render from the parsed internal path model with a Fill/Wireframe toggle so inspection matches `R10` statistics.

### Feasibility Checks (Manual experiments in `P1` before committing to MVP details)
1. **`T012` Binary Tracing Benchmark:** Test `vtracer==0.6.15` (`binary` mode + OpenCV prep) vs. Potrace on real Ethiopian crosses/ornaments (holes, corners, node counts, time).
2. **Early Illustrator & Aspire SVG Scale Check:** Manually import a `width="300mm" height="225mm" viewBox="0 0 1200 900"` SVG into the user's Illustrator and Aspire versions before `P3`.
3. **`T011` / `T013` Packaging & License Audit:** Build a minimal PyInstaller `--onedir` bundle on macOS `arm64`, inspect bundled transitive libraries (`Pillow`, `OpenCV`, `PySide6`), and flag commercial LGPLv3/Potrace questions for legal review if commercial release is planned.

### Optional Improvements
1. **MVP Parameter Reset / Previous-Trace Toggle (`R04`/`R09`):** Useful ergonomics before full P4 undo/redo (`R20`), not a blocker.
2. **macOS Code Signing / Windows SmartScreen (`R25`):** Clarify whether `P3` is unsigned internal distribution or signed release.
3. **`opencv-python-headless==5.1.0.95` Check:** Verify `5.x` wheel size and standard preprocessing calls during `T010`.

