# Decision log

| ID | Status | Decision | Reason |
|---|---|---|---|
| D01 | Accepted direction | Desktop, Python + PySide6 | User accepted Mac/Windows desktop direction after ecosystem discussion |
| D02 | Accepted | Develop on Mac, support Windows with a separate build | User uses both; current workstation is Mac |
| D03 | Accepted | Simple open → trace → inspect/export workflow | User's primary job is attaching artwork and obtaining a clean trace |
| D04 | Accepted | Documentation before implementation | User requested full requirements, phases and task tracker |
| D05 | Accepted | No automated test suites | User will manually validate; basic developer build/startup checks allowed |
| D06 | Requirement | Offline/local core; no G-code | Original reference boundaries |
| D07 | Proposed | Binary artwork first, SVG first | Limits initial integration scope while serving crosses and ornaments |
| D08 | Proposed | VTracer first evaluation; Potrace comparison, no automatic bundling | Direct integration route, with quality and licensing still unverified |
| D09 | Proposed | Python 3.12, Qt Widgets and worker process | Conservative candidate and cancellable native processing; verify dependencies first |
| D10 | Proposed | Canvas-based physical scaling | Predictable 1200×900 → 300×225 mm behavior without silently trimming margins |
| D11 | Proposed | Versioned ZIP project format | Portable original, stages and settings across both machines |

## Change control

Update this log when scope, format, default behavior or dependencies change. Mark recommendations as proposed until agreed or delegated. Choosing desktop does not constitute approval of every detail in the design draft. Gemini feedback is advisory and must be verified before changing decisions.
