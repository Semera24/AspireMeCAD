# Independent Technical Review & Open-Source Audit — CNC Vector Studio

**Reviewer Role:** Independent Senior Technical Reviewer & Open-Source Auditor  
**Review Date:** 2026-11-20  
**Reviewed Documents:** `README.md`, `Refernce.md`, `docs/REQUIREMENTS.md`, `docs/superpowers/specs/2026-11-20-cnc-vector-studio-design.md`, `docs/DEPENDENCIES.md`, `docs/ROADMAP.md`, `docs/DECISIONS.md`, `docs/MANUAL_ACCEPTANCE.md`, `docs/GEMINI_REVIEW.md`  

---

## 1. Verdict

**Verdict: `ready with changes`**

The proposed architecture is unusually disciplined: it scopes down to an offline, deterministic **Open → Trace → Inspect → Export SVG** workflow, explicitly excludes G-code/CAM, separates raw tracing from reversible cleanup, uses an isolated worker process for cancellable native execution, and avoids fabricating quality or machinability guarantees.

However, **four critical issues** and **six important issues** should be resolved in the specification and P1 feasibility plan before P2 implementation begins—most urgently around **VTracer's binary/hole behavior vs. Potrace's GPLv2+ license**, **Aspire SVG scaling assumptions**, **QtSvg preview parity**, and **LGPLv3 packaging constraints**.

---

## 2. Understanding of the Product

**CNC Vector Studio** is an offline macOS and Windows desktop application for an Adobe Illustrator-literate creator preparing hardwood CNC artwork—specifically Ethiopian/Orthodox crosses, fine ornaments, logos, signs, and decorative panels.

- **Core workflow:** Open/drop local raster image → minimal deterministic preparation → trace to editable vectors → inspect geometry & set physical width in mm → export clean SVG (with DXF, layers, project archives, and advanced cleanup in later phases).
- **Downstream handoff:** Exports go to **Adobe Illustrator** for artistic refinement and **Vectric Aspire** for CAM/toolpath generation. The app **must never** generate G-code, claim guaranteed machinability, upload artwork, or include telemetry.
- **Validation model:** No automated test suites; the developer performs basic build/startup checks and the user runs manual acceptance (`M01`–`M22`).

---

## 3. Platform Evaluation: Python + PySide6 vs. C# + Avalonia and C# + MAUI

### Facts
- **Python + PySide6 (`6.12.0`):** Prebuilt wheels exist on PyPI for macOS (`universal2`), Windows (`win_amd64`), and Linux (`Requires-Python: >=3.10, <3.16`). It gives direct, zero-FFI-wrapper access to `vtracer` (`0.6.15`), `opencv-python-headless` (`5.1.0.95`), `Pillow` (`13.0.0`), `svgelements` (`1.9.6`), and `ezdxf` (`1.4.5`).
- **C# + Avalonia:** Cross-platform .NET desktop framework supporting macOS (native Cocoa backend) and Windows (Win32) under the permissive MIT license, with single-toolchain AOT/self-contained publishing. However, there is no official .NET NuGet equivalent to `vtracer`, `ezdxf`, or OpenCV without maintaining C++/Rust P/Invoke bindings or wrapping Python/CLI subprocesses.
- **C# + .NET MAUI:** Targets macOS via **Mac Catalyst** (iPadOS-on-macOS abstraction rather than native AppKit/Cocoa desktop idioms) and requires Windows/macOS host builds with mobile-oriented tooling overhead.

### Judgment
**Do not reopen the Python + PySide6 decision.** For an image-processing and vector-pipeline desktop app developed on macOS first without a dedicated C++/Rust FFI team, Python + PySide6 is the most practical choice. The real costs of Python + PySide6 are **packaging size**, **LGPLv3 dynamic-linking compliance**, and **QtSvg's rendering subset**—all of which are manageable if addressed explicitly in P1/P3 rather than switching to C# (where Avalonia would still be the only credible alternative, and MAUI is a poor fit for desktop CAD/vector tooling).

---

## 4. Dependency & License Verification

All PyPI metadata below was verified directly against `https://pypi.org/pypi/<package>/json` on **2026-11-20**. Transitive native libraries bundled inside binary wheels (e.g., OpenCV's codecs, Qt's bundled libraries) were **not** unpacked or audited yet and remain required for `T011`.

| Candidate | Verified PyPI Version | Python Req | Mac / Win Wheels | Direct License (Verified) | API / Technical Notes & Risks |
|---|---|---|---|---|---|
| **VTracer** (`vtracer`) | `0.6.15` | `>=3.7` | `macosx_arm64`, `macosx_x86_64`, `win_amd64` (129 wheels) | **MIT** (PyPI metadata); **MIT OR Apache-2.0** (GitHub `visioncortex/vtracer`) | **API mismatch warning:** PyPI `0.6.15` exposes `convert_image_to_svg_py(...)` and `convert_raw_image_to_svg(...)`. Upstream `master` README documents a `1.0` alpha OO API (`vtracer.Config()`). Pin `0.6.15` and code only to its verified API. Uses a stacking strategy in color mode; binary mode hole/compound-path behavior on intricate crosses must be tested in `T012`. |
| **Potrace** (`pypotrace` / `potracer` / C CLI) | `pypotrace 0.3` / `potracer 0.0.4` | — | `pypotrace`: sdist/C-ext (no Mac/Win wheels); `potracer`: pure Python (`py3-none-any`) | **GPL-2.0-or-later** (commercial dual-license available from Peter Selinger / Icosasoft) | **Commercial blocker:** Bundling `pypotrace` or `potracer` in a closed-source commercial app triggers GPL copyleft unless a commercial license is purchased. `pypotrace` also fails to build cleanly on Windows/macOS without C/AGG headers; `potracer` is pure Python and likely much slower on high-res artwork. |
| **AutoTrace** | GitHub `autotrace/autotrace` | N/A (C library/CLI) | Source / Homebrew / GitHub Win installers; no official PyPI wheel | **GPL-2.0-or-later** (CLI) / **LGPL-2.1-or-later** (`libautotrace`) | **Do not adopt for MVP:** Higher integration/build complexity across Mac/Win without PyPI wheels. Only relevant later if centerline tracing is explicitly requested. |
| **Pillow** (`Pillow`) | `13.0.0` | `>=3.11` | `macosx_arm64`, `macosx_x86_64`, `win_amd64` | **MIT-CMU** (PIL License) | Mature image decode, EXIF orientation (`ImageOps.exif_transpose`), RGBA conversion, and `MAX_IMAGE_PIXELS` decompression-bomb guard. Check transitive codec licenses (`libjpeg-turbo`, `libtiff`, `libwebp`, etc.) in `T011`. |
| **OpenCV** (`opencv-python-headless`) | `5.1.0.95` | `>=3.6` | `macosx_arm64`, `macosx_x86_64`, `win_amd64` | **Apache-2.0** | Headless build avoids Qt plugin conflicts with PySide6. Verify `5.1.0.95` vs `4.x` API stability and audit bundled third-party codecs/dependencies in `T011`. |
| **PySide6** (`PySide6`) | `6.12.0` | `>=3.10, <3.16` | `macosx_universal2`, `win_amd64` | **LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only** (Commercial option via Qt) | **Packaging & SVG caveat:** LGPLv3 commercial use requires dynamic linking (`--onedir` bundle where Qt shared libraries remain replaceable). `QtSvg` targets SVG Tiny 1.2 (extended in Qt 6.7+), which is risky as the sole geometry inspection renderer. |
| **svgpathtools** | `1.8.0` | `>=3.8` | `py3-none-any` | **MIT** | **Avoid for MVP:** Pulls in `numpy`, `svgwrite`, and **`scipy`**, adding massive bundle bloat and slower startup just for SVG path math. |
| **svgelements** | `1.9.6` | Any Python 3 | `py3-none-any` | **MIT** | **Recommended over `svgpathtools`:** Zero external dependencies (`requires_dist: None`), actively maintained (from `meerk40t` laser/CNC ecosystem), parses full SVG transforms, units, arcs, and path commands. |
| **ezdxf** | `1.4.5` | `>=3.10` | `macosx_arm64`, `macosx_x86_64`, `universal2`, `win_amd64` | **MIT** | Mature DXF R12–R2018 writer (`LWPOLYLINE`, `SPLINE`, `ezdxf.math.BSpline` approximation). Deferred to P5, though Aspire SVG vs DXF scale behavior should be spot-checked early. |
| **PyInstaller** | `6.22.3` | `>=3.8, <3.16` | `macosx_universal2`, `win_amd64` | **GPLv2-or-later with bootloader exception** (permits commercial apps) | **Recommended for MVP packaging** in `--onedir` mode (preserves LGPLv3 dynamic linking for PySide6, faster build times, mature Qt hooks). |
| **Nuitka / `pyside6-deploy`** | `4.3.5` (Nuitka) | — | Source/wheel | **AGPL-3.0** (for Nuitka compiler itself; commercial license available) | `pyside6-deploy` wraps Nuitka. Long C++ compile times; `--onefile` mode complicates LGPLv3 compliance for PySide6. |

*Note on local dev environment:* The current Mac workstation reports `Python 3.15.0` (`arm64`). Because `PySide6 6.12.0` requires `<3.16` and `Pillow 13.0.0` requires `>=3.11`, **Python 3.12** (or `3.13`) must be explicitly managed in a virtual environment rather than using the system Python.

---

## 5. Prioritized Findings

### Critical Findings

1. **C1 — VTracer Binary/Hole Quality vs. Potrace GPLv2+ Deadlock**
   - **Affected:** `R03`, `D08`, `T011`, `T012`, `T013`
   - **Evidence:** `vtracer 0.6.15` is MIT/Apache-2.0 and uses a stacking strategy optimized for color regions, whereas Potrace (`pypotrace`/`potracer`) is GPLv2+ and requires a commercial license from Peter Selinger for closed-source distribution.
   - **Impact:** Ethiopian/Orthodox crosses have intricate interior holes and sharp/curved transitions. If `T012` reveals that VTracer's `binary` mode drops holes, produces overlapping stacked paths, or creates jagged/stair-stepped curves on fine crosses, the project has no commercially clean fallback engine ready for MVP.
   - **Recommended Correction:** Make `T012` a strict binary gate on real Ethiopian cross and fine-ornament samples *before* `T020`. Document a fallback decision path in `T013`: either (a) tune OpenCV preprocessing + VTracer `binary` parameters if geometry is clean, (b) budget for a commercial Potrace license, or (c) evaluate invoking a user-supplied external `potrace` CLI binary (with legal review).

2. **C2 — SVG Physical Scaling & DPI Ambiguity in Vectric Aspire / Illustrator**
   - **Affected:** `R07`, `R08`, `D10`, `T024`, `M06`, `M08`
   - **Evidence:** `DESIGN.md` specifies `width="300mm" height="225mm" viewBox="0 0 1200 900"`. Vectric Aspire and Illustrator historically have DPI interpretation quirks (96 DPI CSS standard vs. 72 DPI legacy Illustrator) when importing SVGs, and `vtracer 0.6.15` emits pixel `width`/`height` without `mm` units or `viewBox` normalization.
   - **Impact:** An SVG that renders at 300×225 mm in one viewer may import at 225×168.75 mm (72/96 scale) or 1200×900 mm in Aspire or Illustrator, silently ruining CNC part dimensions.
   - **Recommended Correction:** Explicitly normalize the exported SVG root (`width="{W}mm"`, `height="{H}mm"`, `viewBox="0 0 {P_w} {P_h}"`, and no CSS `px` units on geometry), and run an **Aspire + Illustrator SVG scale smoke test during P1/P2** (`T012`/`T024`) rather than waiting until `T032` (P3). If Aspire mis-scales SVG imports reliably, consider promoting basic 2D `ezdxf` (`LWPOLYLINE` / `SPLINE` in mm) from P5 to P3/P4.

3. **C3 — `QtSvg` Preview Fidelity & Lack of Geometry Inspection Overlays**
   - **Affected:** `R06`, `R10`, `T023`, `DEPENDENCIES.md`
   - **Evidence:** `DEPENDENCIES.md` pairs PySide6 with `QtSvg` for preview. `QtSvg` implements SVG Tiny 1.2 (plus selected Qt 6.7+ extensions) and renders a flattened visual image—it does not expose individual subpaths, open-contour endpoints, or wireframe strokes.
   - **Impact:** Stacked overlapping shapes or unclosed contours that look clean in a filled `QtSvg` preview will cause double-cutting or failed toolpaths in Aspire (`REQUIREMENTS.md` Geometry Safeguards).
   - **Recommended Correction:** Use `svgelements` to parse the traced SVG into the internal path model (`domain/`) and render the vector preview via **`QGraphicsView` / `QPainterPath`** (converting cubic/quadratic/line/move/close commands directly). This guarantees 100% parity with internal statistics (`R10`), enables pan/zoom (`R06`), and makes a **Fill / Wireframe (Outline) toggle** trivial in MVP.

4. **C4 — LGPLv3 & Transitive Packaging Compliance Not Reflected in Packaging Choice**
   - **Affected:** `R25`, `T011`, `T013`, `T030`, `T031`
   - **Evidence:** `PySide6 6.12.0` is LGPLv3; `Nuitka 4.3.5` (used by `pyside6-deploy`) is AGPLv3; `PyInstaller 6.22.3` has a bootloader exception for commercial software.
   - **Impact:** Building a `--onefile` executable with PyInstaller or Nuitka bundles LGPLv3 Qt libraries into a single binary, which complicates or violates the LGPLv3 requirement that end users be able to replace the Qt shared libraries in a commercial distribution.
   - **Recommended Correction:** Standardize on **PyInstaller `--onedir`** (folder distribution wrapped in a standard `.app` bundle on macOS and an installer/ZIP on Windows) for MVP (`T013`/`T030`/`T031`), and explicitly record all bundled native library notices from `Pillow` and `opencv-python-headless` in `THIRD_PARTY_NOTICES`.

---

### Important Findings

5. **I1 — Replace `svgpathtools` with `svgelements` for Geometry Parsing**
   - **Affected:** `DEPENDENCIES.md`, `T010`, `T023`
   - **Evidence:** `svgpathtools 1.8.0` requires `numpy`, `svgwrite`, and `scipy`; `svgelements 1.9.6` has zero dependencies, is MIT-licensed, and is purpose-built for CNC/laser SVG ingestion.
   - **Impact:** Avoiding `scipy` cuts packaged `.app`/`.exe` size by hundreds of megabytes and eliminates complex Fortran/C++ binary bundling issues on macOS and Windows.
   - **Recommended Correction:** Select `svgelements 1.9.6` as the primary SVG parser in `T010`.

6. **I2 — Worker Process `spawn` Overhead & Large-Image IPC**
   - **Affected:** `R09`, `DESIGN.md` (Processing and state), `T022`
   - **Evidence:** Both macOS and Windows use `spawn` (not `fork`) for Python `multiprocessing`. The design caps decoded images at 100 MP (up to ~400 MB RGBA uncompressed).
   - **Impact:** If the worker module imports `PySide6` or passes 400 MB arrays over a `multiprocessing.Pipe`, cancellation/tracing will feel sluggish and spike peak RAM past 1 GB.
   - **Recommended Correction:** Keep `jobs/` strictly free of `PySide6` imports (pure Python/Pillow/OpenCV/VTracer), and pass temporary file paths (or `multiprocessing.shared_memory`) rather than pickling raw pixel buffers over IPC.

7. **I3 — Open vs. Closed Contour Semantics on VTracer Output**
   - **Affected:** `R10`, `M10`, `DESIGN.md` (Geometry and dimensions)
   - **Evidence:** `R10` requires reporting explicit closed vs. open contours. Some SVG generators omit trailing `Z` commands even when start and end points coincide, or emit open strokes.
   - **Impact:** Misreporting closed shapes as open (or vice versa) misleads CNC operators preparing V-carve or profile cuts.
   - **Recommended Correction:** Distinguish `explicit_closed` (ends with `Z`/`z`), `coincident_endpoints` (start ≈ end within epsilon, no `Z`), and `open` in the internal model, and display them clearly in `R10` statistics.

8. **I4 — Missing Wireframe/Outline Inspection Toggle in MVP**
   - **Affected:** `R06`, `T023`
   - **Evidence:** `R06` provides zoom/pan/fit, while overlays are deferred to `R20`/`T043` (P4).
   - **Impact:** Without a wireframe (stroke-only) view in MVP, users cannot visually spot overlapping paths or stray interior geometry before exporting to Illustrator/Aspire.
   - **Recommended Correction:** Add a simple **Fill / Wireframe** toggle to the MVP vector preview (`T023`).

9. **I5 — Python Version Pinning vs. Workstation Environment**
   - **Affected:** `D09`, `T010`
   - **Evidence:** Workstation `python3` is `3.15.0` (`arm64`), while `PySide6 6.12.0` requires `<3.16,>=3.10` and `vtracer 0.6.15` wheel coverage must be verified for the exact pinned Python minor version.
   - **Impact:** Using system Python could cause wheel resolution failures or ABI mismatches.
   - **Recommended Correction:** Pin **Python 3.12** (or **3.13**) via an isolated virtual environment (`uv` or `venv`) in `T010` and document exact wheel tags for `macosx_arm64`, `macosx_x86_64` (if Intel Mac is supported), and `win_amd64`.

10. **I6 — Single-Step Parameter Revert / Last-Good Comparison in MVP**
    - **Affected:** `R04`, `R09`, `T022`
    - **Evidence:** Full undo/redo (`R20`) is in P4 (`T042`), while MVP only preserves the last successful result on error/cancel.
    - **Impact:** Tuning threshold/despeckle on noisy scans without a quick "Restore previous trace" or "Reset defaults" makes manual iteration frustrating.
    - **Recommended Correction:** Include a lightweight "Reset parameters" and "Keep/Compare previous trace" toggle in MVP without building the full P4 revision stack.

---

### Optional Findings

11. **O1 — Code Signing & Gatekeeper / SmartScreen Expectation (`R25`):** Unsigned macOS `.app` and Windows `.exe` packages trigger OS security warnings for end users. Document whether MVP (`P3`) targets local/self-signed operator use or signed commercial distribution.
12. **O2 — `cv2` 5.x vs. 4.x Verification (`T010`):** `opencv-python-headless` is now at `5.1.0.95`. Verify that standard preprocessing calls (`cvtColor`, `threshold`, `adaptiveThreshold`, `morphologyEx`, `connectedComponentsWithStats`) behave identically and that wheel size is acceptable.

---

## 6. Recommended MVP Scope

Keep MVP (`P2`–`P3`) laser-focused on **reliable binary/line-art tracing to clean, correctly scaled SVG**:
- **Keep in MVP:** `R01`–`R12`, `R25`, plus **Fill/Wireframe toggle** in `R06` and **explicit/coincident/open contour** distinction in `R10`.
- **Keep deferred to P4–P6:** Color tracing (`R13`), advanced prep (`R14`), destructive/automated cleanup (`R15`), full tolerance-based CNC report (`R16`), presets (`R17`), layers (`R18`), `.cncvector` ZIP archives (`R19`), full undo/redo stack (`R20`), DXF (`R21` — *unless* P1/P2 Aspire testing reveals SVG scaling is unreliable), PDF/EPS/PNG (`R22`), batch (`R23`).

---

## 7. Minimal Manual Experiments Needed (Before P2 Coding)

Do not invent quality or compatibility results. Run these 4 small experiments in `P1` (`T010`–`T013`) using representative local artwork (an Ethiopian/Orthodox cross with interior holes, a fine ornament, a noisy scan, and a transparent PNG):

1. **VTracer `0.6.15` Binary Trace Check (`T012`):** Run `vtracer.convert_image_to_svg_py(..., colormode="binary")` on the cross and ornament (with and without OpenCV Otsu/adaptive thresholding + connected-component despeckle). Inspect whether interior holes stay true compound paths or become stacked/overlapping shapes, and record node counts and elapsed time.
2. **Potrace Comparison Benchmark (`T012`):** Trace the exact same binary images with `potrace` (CLI or `potracer` in a scratch check—without bundling) to establish an objective quality baseline for corners, curves, and holes.
3. **Aspire & Illustrator SVG Scale/Hole Smoke Test (`M08` early check):** Export a `1200×900` trace normalized to `width="300mm" height="225mm" viewBox="0 0 1200 900"` and open it in both Adobe Illustrator and Vectric Aspire. Measure imported width/height and verify holes are selectable as closed vectors.
4. **PyInstaller `--onedir` Smoke Bundle (`T013`):** Package a minimal PySide6 + Pillow + OpenCV + VTracer + svgelements window on macOS `arm64` to measure bundle size, startup time, and `multiprocessing` `spawn` behavior before building the full UI.

---

## 8. Questions Only the User Can Answer

1. **Potrace Commercial Licensing:** If `T012` shows Potrace produces noticeably cleaner geometry than VTracer on intricate Ethiopian crosses, are you willing to either (a) pay for a commercial Potrace license for closed-source distribution, (b) open-source CNC Vector Studio under GPL, or (c) require users to install `potrace` separately?
2. **Intel Mac (`x86_64`) Support:** Do you need to distribute to Intel Macs (`macosx_x86_64`), or is Apple Silicon (`arm64`) + Windows (`win_amd64`) sufficient for `R01`/`R25`?
3. **Aspire Version & Access:** Which exact version of Vectric Aspire (and Adobe Illustrator) will be used for `M08`/`M20` validation, and do you have access to it now for the P1 SVG scale smoke test?
4. **Code Signing:** For `P3` (`R25`), do you have Apple Developer / Windows Authenticode certificates, or is `P3` an internal/unsigned distribution for your own Mac/Windows machines first?

---

## 9. Concise Handoff for Codex

1. **Lock Python & Core Dependencies (`T010`):** Pin Python `3.12` (or `3.13`) in an isolated venv (do not use system Python `3.15.0`). Pin `PySide6==6.12.0`, `vtracer==0.6.15`, `Pillow==13.0.0`, `opencv-python-headless==5.1.0.95`, and **replace `svgpathtools` with `svgelements==1.9.6`** to avoid `scipy` bloat.
2. **Use `QGraphicsView` + `QPainterPath` Instead of `QtSvg` (`T023`):** Parse VTracer's SVG output with `svgelements` into the internal path model, render directly via `QPainterPath`, and add a **Fill / Wireframe** toggle in MVP (`R06`).
3. **Keep `jobs/` Qt-Free (`T022`):** Ensure the `spawn` worker process never imports `PySide6` and exchanges file paths or shared memory rather than large raw pixel buffers.
4. **Gate P2 on `T012` + Early Aspire SVG Check:** Run the VTracer vs. Potrace quality check on real Ethiopian cross artwork and verify `width="300mm" height="225mm" viewBox="0 0 1200 900"` in Illustrator and Aspire before committing to the full MVP UI.
5. **Target PyInstaller `--onedir` (`T013`/`T030`):** Prefer `--onedir` over `--onefile` or `pyside6-deploy` (Nuitka) to preserve LGPLv3 dynamic-linking compliance for PySide6.

