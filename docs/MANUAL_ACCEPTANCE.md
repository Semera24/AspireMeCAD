# Manual acceptance checklist

No automated test suites are planned. These cases are a user-facing checklist, not test code. All cases are initially **NOT RUN**.

For each session record date, app/dependency versions, OS/CPU, source image dimensions, preset/settings, exported files, observed result and screenshot where useful. Outcomes: PASS / FAIL / NOT RUN / NOT APPLICABLE. Link failures to a task; do not mark compatibility based only on our preview.

## Sample artwork

Use a clean logo, cross with interior holes, fine ornament, noisy scan, transparent logo, low-resolution text, color illustration and photo. Include 1200×900 artwork for size checks and a large image for resource checks. Keep licensed/private originals local. A user-supplied representative image is needed for artistic acceptance.

| Case | Requirements | Action | Expected result | Result |
|---|---|---|---|---|
| M01 | R01,R02 | Open/drop PNG and JPEG, including EXIF-rotated JPEG | Correct orientation and preview on Mac and Windows | NOT RUN |
| M02 | R02,R12 | Open unsupported/corrupt file after successful work | Clear error; previous result survives | NOT RUN |
| M03 | R05 | Trace transparent logo with hidden RGB data | No accidental dark background; preview matches policy | NOT RUN |
| M04 | R03,R04 | Trace clean cross, then noisy scan | Real paths; intended holes/corners preserved; controls visibly affect output | NOT RUN |
| M05 | R06 | Zoom, pan, fit both previews | Usable inspection without modifying source | NOT RUN |
| M06 | R07,R08 | Export 1200×900 at width 300 mm | SVG dimensions 300×225 mm; target-app measurement agrees | NOT RUN |
| M07 | R07 | Enter zero, negative and invalid dimensions | Export prevented; understandable validation | NOT RUN |
| M08 | R08 | Open SVG in Illustrator and Aspire | Editable curves, correct holes/scale; no embedded raster replacement | NOT RUN |
| M09 | R09 | Start large trace, cancel, change input, trace again | Responsive UI; no stale completion replaces current result | NOT RUN |
| M10 | R10 | Inspect known single compound path with multiple contours | Path element count differs correctly from contour count | NOT RUN |
| M11 | R11 | Disable networking and repeat conversion | Core workflow succeeds without uploads/account | NOT RUN |
| M12 | R12 | Export to unwritable path; decline overwrite | Clear outcome, no corrupted existing destination | NOT RUN |
| M13 | R09 | Use images above warning/size cap | Warning/rejection follows documented limits; no silent export downsampling | NOT RUN |
| M14 | R25 | Launch packaged app without user-managed Python | Image → trace → export succeeds on each platform | NOT RUN |
| M15 | R13,R24 | Color art and photograph | Color result inspectable; photo limitations and overlaps not hidden | NOT RUN |
| M16 | R15,R20 | Remove tiny paths/simplify, then undo/redo | Intended geometry can be restored exactly from revisions | NOT RUN |
| M17 | R16 | Apply threshold in mm at different physical sizes | Geometry warnings change consistently with actual scale | NOT RUN |
| M18 | R18,R19 | Save project, move to other OS, reopen | Same artwork/settings/layers without original source path | NOT RUN |
| M19 | R19 | Open damaged/newer-schema project | Useful error; current work retained | NOT RUN |
| M20 | R21 | DXF import into Aspire | Correct mm scale, Y orientation, holes and curve tolerance | NOT RUN |
| M21 | R22 | Open PNG, PDF and EPS exports | Appearance, extent and transparency match documented format policy | NOT RUN |
| M22 | R23 | Batch with valid, corrupt and duplicate-name inputs | Per-item results; no silent overwrite; valid items survive failures | NOT RUN |

## Results log

No validation has been performed. MVP release requires M01–M14; later cases apply as features are implemented. Record Illustrator/Aspire versions separately from OS versions.
