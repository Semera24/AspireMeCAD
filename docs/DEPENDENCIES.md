# Dependency research and selection ledger

Reviewed: 2026-11-20. This is an initial shortlist, not a completed version-specific license audit or performance benchmark. Nothing is installed or pinned by this document.

| Component | Intended role | Current decision | Remaining verification |
|---|---|---|---|
| Python | Main application | 3.12 starting candidate | Exact patch, supported target wheels and OS minimums |
| PySide6 | Desktop GUI and Qt SVG preview | Selected framework | Exact release/modules; LGPL/GPL/commercial distribution conditions |
| Pillow | Image decode/orientation | Candidate | Format coverage, pixel limits, exact license and wheels |
| OpenCV | Threshold/noise preparation | Candidate; prefer headless package to avoid competing Qt plugins | Required operations, native package size/licenses |
| VTracer | Initial tracing | First engine to evaluate | Stable API, binary quality, holes/overlaps, performance, wheels and transitive licenses |
| Potrace | Alternative binary tracing | Evaluation only | Quality advantage, GPL/commercial route and distribution implications |
| AutoTrace | Alternative/centerline research | Comparison candidate; not planned dependency | Maintenance, build availability, license and relevance versus outline tracing |
| svgpathtools / svgelements | Geometry parsing/manipulation | Compare before selecting one | Supported commands, transforms, curves and license |
| ezdxf | DXF output | Later candidate | Curve export and actual Aspire compatibility |
| pyside6-deploy / PyInstaller | Packaging | Evaluate early; choose one | Native engine bundling, startup, notices, Mac/Windows output |

## Findings and sources

- Qt documents Python desktop deployment on Windows/macOS/Linux and offers a deployment tool. This establishes a distribution route, not evidence that our dependency bundle works. [Qt deployment](https://doc.qt.io/qtforpython-6.8/deployment/index.html), [pyside6-deploy](https://doc.qt.io/qtforpython-6/deployment/deployment-pyside6-deploy.html).
- PySide6 is offered under LGPL/GPL and commercial terms. Review the exact modules and distribution process before release. [Qt for Python](https://doc.qt.io/qtforpython-6.10/).
- VTracer's main-branch README describes a 1.0 alpha API while the retrieved PyPI metadata describes convert_image_to_svg_py. Do not mix those APIs. Select and pin a release, then use matching documentation. [Repository README](https://github.com/visioncortex/vtracer/blob/master/README.md), [PyPI metadata](https://pypi.org/pypi/vtracer/json), [repository license](https://github.com/visioncortex/vtracer/blob/master/LICENSE).
- Potrace provides bitmap tracing and several vector outputs; its site describes GPL and an alternative licensing program. Keep evaluation distinct from a decision to bundle. [Official site](https://potrace.sourceforge.net/).
- OpenCV maintains Python processing documentation. [Python tutorials](https://docs.opencv.org/4.x/d6/d00/tutorial_py_root.html).
- Avalonia supports the required desktop platforms; MAUI supports Mac through Catalyst. They remain documented alternatives, not installed dependencies. [Avalonia](https://docs.avaloniaui.net/docs/supported-platforms), [MAUI](https://learn.microsoft.com/en-us/dotnet/maui/supported-platforms?view=net-maui-10.0).

## Evaluation procedure

For each engine, record release/API, license, platform/CPU availability, image preparation, settings, elapsed time, path/segment counts, preservation of corners/holes and manual import results. Compare the same inputs and physical scale. Do not infer CNC suitability from visual compactness or a low path count alone.

Prefer released, reproducible packages over latest-branch examples. Record direct and transitive versions and copy required notices into THIRD_PARTY_NOTICES when actual dependencies are selected. No notice file should pretend unaudited candidates are an installed dependency inventory.

Sample quality, commercial redistribution analysis, AutoTrace comparison and packaging compatibility are pending. Research from the reference document is background material, not evidence that those tasks are complete.
