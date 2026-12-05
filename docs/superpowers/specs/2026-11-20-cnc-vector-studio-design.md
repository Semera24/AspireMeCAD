# CNC Vector Studio — design for review

Date: 2026-11-20. Status: draft; platform direction accepted, detailed design awaiting review.

## Intent

Deliver a local Mac/Windows desktop tool whose primary action turns artwork into a clean trace. Prioritize useful geometry and a simple workflow over building a general drawing application. Requirements IDs and acceptance criteria live in [REQUIREMENTS.md](../../REQUIREMENTS.md).

## Approaches considered

| Approach | Benefit | Cost | Decision |
|---|---|---|---|
| Python + PySide6 | Direct Python image-processing and tracing integrations | Native dependency packaging and Qt license review | Chosen direction after user discussion |
| C# + Avalonia | Shared desktop UI; .NET application structure | Additional tracing integration work | Credible alternative; not selected |
| C# + MAUI | Shared desktop/mobile framework | Mac Catalyst and no needed mobile advantage | Not selected |
| Browser-only | Easy access across computers | Browser engine compatibility, memory and offline persistence work | Not selected |
| Browser + Python server | Python processing with web UI | Local server installation or hosted uploads | Not selected |

All desktop choices still need distinct platform packages and manual checks. Language choice does not by itself determine native tracing speed.

## Proposed implementation defaults

These are builder proposals, not additional user commitments. Use Python 3.12 as a conservative starting candidate; confirm wheel availability before pinning it. Use PySide6 Qt Widgets, Pillow for image loading, OpenCV for preprocessing, and a version-pinned VTracer adapter first. Evaluate Potrace separately for binary contours and license compatibility. Do not install or bundle it just because it is named here.

Use a single main window with Open/Drop, Trace and Export; original/vector views; physical width; an optional advanced panel; and a concise status/report area. Initial preset is black-and-white artwork. Changing parameters marks the output stale; export requires a completed result matching the current settings. Re-tracing is explicit in MVP to avoid surprise heavy background jobs.

## Processing and state

1. Load into a normalized RGBA image after checking decoded size; apply EXIF orientation.
2. Keep original bytes unchanged. Process an independent image; white compositing is the initial transparency policy, with an inspectable processed preview.
3. Apply threshold/invert/despeckle parameters in a fixed documented order.
4. Pass normalized image and settings to an engine adapter.
5. Parse the generated vector into the internal document; preserve raw SVG and engine/version/settings provenance.
6. Show result and basic statistics. Later cleanup produces a new revision, never overwriting raw output.
7. Export the selected successful revision with explicit physical dimensions and geometry report.

Represent job state as idle/loading/processing/ready/error with unique job IDs. Run heavy preprocessing and tracing in a separate worker process to avoid native calls blocking the UI and to support cancellation. Terminate only the application's worker; discard its temporary outputs. UI updates use Qt signals. A failed/cancelled job leaves the preceding successful revision intact. One active job per document initially.

## Geometry and dimensions

Use pixel-based document coordinates after orientation/crop. Document extent is the full processed canvas, not the visible-content bounding box. Store mm-per-coordinate-unit separately. Width/height remain aspect-locked in MVP. At width W mm and canvas width P units, scale is W/P; physical tolerances are converted using that scale.

Internal vector model: document extent, physical width, layers and path records. A path record has stable ID, ordered subpaths, move/line/quadratic/cubic/close commands, fill/stroke and fill rule. Normalize generated transforms and SVG arcs into supported geometry before analysis; record approximation tolerances when applicable. Keep raw SVG available. Generic arbitrary SVG import is outside MVP.

Count path elements separately from contours. A contour is a subpath starting at a move command. Explicit closure and coincident endpoints are separate facts; implicit SVG fill closure does not justify labelling an engraving contour closed. Segment count excludes move commands. Later node statistics must define whether control points are included.

Preserve holes and winding/fill rules. Disable destructive cleanup by default. First duplicate detection targets normalized exact geometry; tolerant duplicate/overlap checks are later work. Any simplification must report tolerance and retain a before/after revision. Bounds alone cannot establish minimum local feature width; do not label small bounding boxes a full machinability analysis.

## Storage and export

MVP keeps stages in memory/application temporary storage and exports SVG; closing or replacing unsaved work prompts the user. Export writes to a temporary sibling file then atomically replaces the destination after overwrite confirmation. Source paths cannot be selected as export destinations.

Later project format: .cncvector ZIP with schema-versioned manifest.json, source image bytes, raw SVG, cleaned SVG, settings, layers, dimensions, app/engine versions and revision metadata. Store relative archive entries; reject traversal, oversized decompression and unsupported newer schemas. Save atomically. Reopen does not require source files or automatically rerun a changed engine. History has a configurable memory cap; source and saved checkpoints remain preserved.

SVG uses explicit mm width/height plus viewBox. Avoid external resources, scripts and embedded raster in vector exports. DXF comes later through a selected library: mm units, closed contours, verified Y-axis conversion and curve handling; flattening, if needed, uses a visible physical tolerance.

## Proposed source organization

```text
src/cnc_vector_studio/
  app.py
  ui/             # windows, previews, settings, notifications
  domain/         # documents, paths, revisions, units, presets
  imaging/        # loading and deterministic preparation
  tracing/        # engine interface and adapters
  geometry/       # parsing, analysis and reversible cleanup
  jobs/           # worker process and cancellation protocol
  projects/       # versioned project archive, added later
  exporting/      # SVG first, DXF and other formats later
resources/        # application icons and presets
docs/             # requirements, tracking and manual evidence
```

No automated test directory or test framework is planned. Manual acceptance fixtures and screenshots are user-approved local artwork, never automatically uploaded.

## Release and validation

First prove a Mac development workflow, then build a packaged Mac application early enough to reveal native dependency issues. Windows packaging and manual startup/trace/export checks are mandatory for a cross-platform release claim. Determine minimum OS versions and CPU targets from selected wheels and actual machines; Intel Mac support is uncommitted until verified. Do not promise a universal Mac binary.

Pin dependency versions, retain license texts and record transitive dependencies. Use official release documentation matching those pins; upstream VTracer main-branch documentation currently differs from the stable PyPI API.

Manual acceptance covers holes, thin ornaments, transparent images, scale, bad inputs, cancellation, large images and Illustrator/Aspire imports. Developer build/import/startup checks are allowed; automated test suites are excluded. User owns artistic and target-application acceptance.

## Risks and limits

- Engine quality is unmeasured on the user's artwork; benchmark manually before promising one-click results.
- Stacked color shapes can look correct yet contain overlapping contours; keep color output separate from CNC geometry suitability.
- Automatic classification is initially a user-selected mode plus hints, not semantic understanding.
- PySide6 and tracing engine licensing need version-specific review; do not infer distribution permission from a top-level label alone.
- A usable SVG preview does not prove Aspire compatibility or machinability.
- Windows and commercial application checks cannot be marked complete without access and observed evidence.

## Review boundary

Review this design before implementation. Gemini receives the research and this design as an independent reviewer; no Gemini review has occurred. Missing OS/CPU details and representative artwork are required for platform/quality acceptance, but do not prevent documenting the project. Builder may choose minor UI spacing and internal helpers without changing requirements.
