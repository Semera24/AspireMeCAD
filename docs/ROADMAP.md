# Roadmap and task tracker

Updated: 2026-11-20. Status vocabulary: TODO, ACTIVE, REVIEW, DONE, BLOCKED.
DONE requires linked evidence, not merely written code. No delivery dates are promised before processing and packaging feasibility are checked.

## Phases

| Phase | Outcome | Exit condition | State |
|---|---|---|---|
| P0 — Definition | Requirements, architecture, dependency shortlist, Gemini brief | Design reviewed; decisions recorded | REVIEW |
| P1 — Engine feasibility | Pinned working dependencies and sample trace comparison | Candidate runs on Mac; holes/detail/scale assessed; license findings recorded | TODO |
| P2 — Mac prototype | Open → trace → preview → SVG | User manually accepts a real artwork export | TODO |
| P3 — MVP release | Reliable binary tracing and Mac/Windows packages | MVP acceptance checks pass on both platforms | TODO |
| P4 — Professional preparation | Color, advanced preprocessing, cleanup and quality analysis | Each operation reversible; geometry criteria manually demonstrated | TODO |
| P5 — Projects and interchange | Layers, project saving, DXF | Cross-machine reopen and Aspire DXF scale checked | TODO |
| P6 — Productivity | Batch, secondary exports and refinements | Feature-specific manual acceptance completed | TODO |

## Tasks

| ID | Phase | Task / requirement | Depends on | Status | Evidence / completion condition |
|---|---|---|---|---|---|
| T001 | P0 | Document requirements and architecture | — | REVIEW | Documents exist; user design review pending |
| T002 | P0 | Prepare independent Gemini review | T001 | REVIEW | GEMINI_REVIEW.md ready; review not received |
| T003 | P0 | Record design approval and resolve material review findings | T001 | TODO | Approval and decisions recorded |
| T010 | P1 | Verify Python/dependency versions and target wheel availability | T003 | TODO | Version table, Mac/Windows/CPU availability |
| T011 | P1 | Audit direct/transitive licenses | T010 | TODO | Notices for exact versions; no unsupported redistribution assumptions |
| T012 | P1 | Manually compare binary tracing candidates | T010 | TODO | Cross, logo, noisy scan; holes, curves, time and nodes recorded |
| T013 | P1 | Confirm initial engine and packaging approach | T011,T012 | TODO | Decision with limitations and license disposition |
| T020 | P2 | Create application structure and Qt main window | T013 | TODO | Starts on Mac without errors |
| T021 | P2 | Image opening/drop, orientation and size limits (R02,R05) | T020 | TODO | M01–M03 checks |
| T022 | P2 | Preparation and worker tracing (R03,R04,R09) | T021 | TODO | Trace/cancel/error checks; UI remains usable |
| T023 | P2 | SVG model, preview and statistics (R06,R10) | T022 | TODO | Paths/contours/segments labelled correctly |
| T024 | P2 | Dimension control and SVG export (R07,R08,R12) | T023 | TODO | 300×225 mm sample and Illustrator import |
| T025 | P2 | User accepts first artwork result | T024 | TODO | User feedback and fixes recorded |
| T030 | P3 | Build Mac package (R25) | T025,T011 | TODO | Launches without user-managed Python |
| T031 | P3 | Windows build and manual validation (R01,R25) | T030 | TODO | Actual Windows evidence, not inferred from Mac |
| T032 | P3 | Offline/resource/error and Aspire checks | T031 | TODO | MVP cases complete or release limitations explicit |
| T040 | P4 | Color tracing and extra formats (R13,R24) | T032 | TODO | Color overlap limitations visible |
| T041 | P4 | Advanced preparation and presets (R14,R17) | T040 | TODO | Parameters editable; source preserved |
| T042 | P4 | Cleanup, history and comparison (R15,R20) | T041 | TODO | Undo restores geometry; holes/corners preserved |
| T043 | P4 | CNC report and overlays (R16) | T042 | TODO | Physical tolerances; unchecked analyses clearly marked |
| T050 | P5 | Layers and project archives (R18,R19) | T043 | TODO | Reopen on both machines; no original path dependency |
| T051 | P5 | DXF export (R21) | T050 | TODO | Scale, orientation and contours verified in Aspire |
| T060 | P6 | PNG/PDF/EPS exports (R22) | T051 | TODO | Each format manually verified |
| T061 | P6 | Batch conversion (R23) | T060 | TODO | Failure isolation and output collisions handled |

## Maintenance rules

Developer updates task states and links changed files. User records manual outcomes, or developer records the user's explicit feedback. Keep unperformed checks pending. Record bugs with reproduction image, settings, expected/actual result, platform and app version. Do not include private images in a Gemini handoff without user authorization.

## Current blockers and pending inputs

- Detailed design review precedes product implementation.
- Exact Mac/Windows versions and CPU architectures: obtain before finalizing packages.
- Representative artwork: obtain before claiming tracing quality.
- Gemini review: external review pending, not a fabricated completion or an automatic hard dependency unless the user requests it.
- No application code or automated tests exist yet.

## Review evidence

2026-11-20: independent local design reviewer found no unanswered questions preventing planning. Engine quality, licensing and packaging remain explicit feasibility tasks; hardware details and representative artwork remain acceptance inputs. This was not a Gemini review.

Documentation check: eight Markdown documents checked, with no broken local links. Product behavior has not been tested because no application exists yet.
