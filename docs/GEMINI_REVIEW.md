# Independent Gemini review brief

Status: prepared; not sent; no Gemini findings received.

Provide Gemini with REQUIREMENTS.md, DEPENDENCIES.md, ROADMAP.md and the design document. Do not include private artwork unless explicitly authorized.

## Prompt

Act as an independent senior desktop/image-processing engineer and open-source dependency reviewer. Review CNC Vector Studio, a Python/PySide6 Mac-and-Windows application that converts local raster artwork into editable vectors for Illustrator/Aspire. The main workflow is open image → trace → inspect → export. Core operation must be offline. CAM and G-code are excluded.

The user explicitly wants documentation first and manual validation, with no automated test suites. Respect that choice; do not propose a test framework as a prerequisite.

Challenge the attached architecture using primary sources and exact releases. Distinguish verified findings, inferences and experiments still needed. In particular:

1. Compare stable VTracer APIs with current development documentation; check Python/native packaging on Mac and Windows.
2. Compare VTracer, Potrace and AutoTrace for binary crosses, fine ornament, holes, overlapping fills and color artwork. Do not invent benchmark results.
3. Check direct/transitive licenses and distribution requirements. Identify uncertainty; do not give blanket commercial clearance.
4. Review the internal path model, fill rules, closure statistics, physical scaling and SVG/DXF compatibility assumptions.
5. Review background processing, cancellation, memory limits and preservation of previous results.
6. Check project scope, dependencies, phase ordering and manual acceptance coverage.

Return prioritized findings with affected requirement/task IDs, source links, suggested changes and minimal manual experiments. Explain any reason to reconsider Python/PySide6; do not favor a framework merely because it is familiar. Do not implement the application.

## Recording the response

Record each finding, evidence, accepted/rejected/deferred disposition and affected document/task. Never mark review complete until an actual response is received. The local design reviewer is not Gemini and must not be represented as Gemini.
