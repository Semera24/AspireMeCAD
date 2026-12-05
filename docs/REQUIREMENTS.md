# Product requirements

Version: draft 0.1 — 2026-11-20. Read with the design and roadmap.

## Purpose and users

Help an Illustrator-experienced artwork creator prepare Ethiopian/Orthodox crosses, ornaments, logos, signs, and decorative panels for CNC operators. Success is a clean, editable vector with correct scale and preserved intended detail, produced with few routine actions.

Default workflow: select or drop an image, click Trace, inspect the result, set physical width, and export. Advanced settings remain optional. One-click tracing means sensible defaults, not a guarantee that every photograph becomes usable carving geometry.

## Release scope and acceptance criteria

| ID | Requirement | Release | Acceptance criterion |
|---|---|---|---|
| R01 | Desktop application on Mac and Windows | MVP | Same workflow available on both; separate platform checks recorded. Mac development build comes first. |
| R02 | Open and drop local PNG/JPEG | MVP | Valid files display with correct orientation; unsupported/corrupt files show useful errors without discarding current work. |
| R03 | Default black-and-white tracing | MVP | Trace produces actual editable SVG paths, with no embedded raster substituted for vector output. |
| R04 | Basic preparation | MVP | Grayscale, threshold, invert, and conservative despeckle controls produce visible, repeatable results. |
| R05 | Transparency policy | MVP | Transparent pixels do not become accidental dark foreground; the user can inspect a white-backed processing preview. |
| R06 | Original/vector inspection | MVP | Original and vector views offer zoom, pan, and fit; the original stays unchanged. |
| R07 | Physical size | MVP | Width in mm is positive and finite; height follows image aspect ratio; 1200×900 at 300 mm exports as 300×225 mm. |
| R08 | SVG export | MVP | SVG has explicit mm dimensions and a consistent viewBox, preserves contours/holes, and opens in Illustrator; Aspire import is separately recorded. |
| R09 | Responsive conversion | MVP | UI stays usable during work; cancellation and errors leave the last successful result intact; stale results cannot replace newer input. |
| R10 | Basic vector statistics | MVP | Report path elements, subpath contours, explicit closed/open contours and segment count with defined labels; do not invent unavailable checks. |
| R11 | Local operation | MVP | Core workflow works with networking disabled; no artwork upload or telemetry. |
| R12 | Useful errors | MVP | Missing engine, invalid image, failed trace, and unwritable export produce actionable messages; no silent partial export. |
| R13 | Color and additional image inputs | Enhanced | Color tracing and WebP/BMP/TIFF are manually verified; animated/multipage inputs use an explicitly selected or disclosed first frame. GIF is optional. |
| R14 | Advanced preparation | Enhanced | Contrast, gamma, denoise, sharpen, palette reduction, crop, resize and background controls remain reversible. Upscaling is optional and never described as recovered detail. |
| R15 | Geometry cleanup | Enhanced | Tiny-path removal, exact duplicate removal, simplification and endpoint closure are separately selectable, previewable and undoable. |
| R16 | CNC geometry report | Enhanced | Report tolerances and detected issues in physical units; unsupported self-intersection/overlap checks say “not checked.” |
| R17 | Presets | Enhanced | General, fine ornament, Ethiopian cross, V-carving, profile and pocket presets are editable; defaults do not silently remove important holes. |
| R18 | Layers | Enhanced | User can name, show/hide and include/exclude layers. Semantic roles such as “outer border” are not promised from automatic tracing. |
| R19 | Save/reopen project | Enhanced | Source image, stages, parameters, dimensions, layers and engine/app versions reopen on either supported platform without original file paths. |
| R20 | Undo/redo and comparison | Enhanced | Major processing/cleanup edits support undo/redo; original/raw/clean comparison and overlays allow visual review. |
| R21 | DXF export | Enhanced | Known-scale artwork imports at the intended dimensions; curve approximation tolerance is reported; output is checked in Aspire. |
| R22 | Additional exports | Later | PNG preview, PDF and EPS receive their own acceptance checks before being advertised. Native AI export is excluded. |
| R23 | Batch conversion | Later | Per-image status, errors and output collision handling; one failure does not lose other results. |
| R24 | Photo/grayscale handling | Enhanced | User can mark complex/photo input; application explains outline tracing limitations. Relief preparation preserves grayscale but does not create 3D relief/toolpaths. |
| R25 | Packaging | MVP release | Mac app and Windows package run without user-managed Python; notices and setup guide included. |

## Geometry safeguards

An SVG that visually hides filled shapes beneath other shapes can still contain unsuitable overlapping CNC contours. Visual appearance alone does not establish geometry quality. Preserve compound-path holes and fill rules. Never automatically close an intentional open engraving stroke or delete a decorative island merely because it is small.

Minimum feature and hole sizes are user settings in mm, not assumed tool capability. Report warnings, not “guaranteed machinable.” Final suitability depends on operator, tooling, material and strategy.

## Non-functional requirements

- Preserve input bytes; do not overwrite a source image when exporting.
- Use background processing and bounded previews; never silently downsample the exported result.
- Provisional resource policy: warn above 25 megapixels, cap decoded input at 100 megapixels, cap preview longest edge at 2048 pixels. Validate and tune on target hardware before release.
- Record conversion time, dimensions and observed peak memory for sample images; no unsupported speed guarantee.
- No cloud account or AI subscription needed to run the app.
- Audit selected dependency versions and transitive licenses before distribution.
- Manual validation only, per user preference. No automated test suites.

## Explicit exclusions

G-code, CAM simulation, feeds/speeds, guaranteed manufacturability, full Illustrator-style node editing, native .ai output, mandatory AI, cloud sync and mobile apps are outside initial scope. Optional AI, PDF image extraction and more sophisticated relief workflows are future proposals, not committed deliverables.
