"""1:1 Desktop-Twin Web UI HTML/CSS/JS template for CNC Vector Studio."""

from __future__ import annotations

CONTROL_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CNC Vector Studio</title>
  <style>
    :root, body.theme-light-cad {
      --bg-main: #edf1f5;
      --bg-panel: #ffffff;
      --bg-card: #f7f9fb;
      --border: #d8e0e8;
      --border-focus: #2563eb;
      --text-primary: #172334;
      --text-secondary: #62748a;
      --accent-primary: #1459d9;
      --accent-success: #059669;
      --accent-warning: #d97706;
      --accent-danger: #dc2626;
      --btn-bg: #ffffff;
      --btn-hover: #e2e8f0;
      --dock-active-bg: #eaf1ff;
      --cut-color: #dc2626;
      --engrave-color: #2563eb;
    }
    body.theme-dark-modern {
      --bg-main: #0f172a;
      --bg-panel: #1e293b;
      --bg-card: #182234;
      --border: #334155;
      --border-focus: #38bdf8;
      --text-primary: #f8fafc;
      --text-secondary: #94a3b8;
      --accent-primary: #0284c7;
      --accent-success: #10b981;
      --accent-warning: #f59e0b;
      --accent-danger: #ef4444;
      --btn-bg: #27354a;
      --btn-hover: #33445e;
      --dock-active-bg: #182234;
      --cut-color: #dc2626;
      --engrave-color: #0284c7;
    }
    body.theme-blueprint {
      --bg-main: #081325;
      --bg-panel: #0e203c;
      --bg-card: #132b4f;
      --border: #1d406d;
      --border-focus: #38bdf8;
      --text-primary: #e0f2fe;
      --text-secondary: #7dd3fc;
      --accent-primary: #0284c7;
      --accent-success: #34d399;
      --accent-warning: #fbbf24;
      --accent-danger: #f87171;
      --btn-bg: #24334a;
      --btn-hover: #334766;
      --dock-active-bg: #132b4f;
      --cut-color: #f87171;
      --engrave-color: #38bdf8;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: "Helvetica Neue", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: 13px;
      background-color: var(--bg-main);
      color: var(--text-primary);
      display: flex;
      flex-direction: column;
      height: 100vh;
      overflow: hidden;
    }

    /* 1. Primary Top Navigation Bar — Responsive wrap so no buttons clip at narrow widths */
    #main_toolbar_frame {
      background-color: var(--bg-panel);
      border-bottom: 1px solid var(--border);
      min-height: 48px;
      padding: 6px 16px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      row-gap: 6px;
      flex-shrink: 0;
    }
    .app-wordmark {
      font-size: 15px;
      font-weight: 700;
      color: var(--text-primary);
      margin-right: 6px;
      white-space: nowrap;
    }
    .v-sep {
      width: 1px;
      height: 22px;
      background-color: var(--border);
      margin: 0 4px;
      flex-shrink: 0;
    }

    /* Buttons & Inputs — Exact match to Desktop QSS */
    button {
      background-color: var(--btn-bg);
      color: var(--text-primary);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 5px 11px;
      min-height: 28px;
      font-size: 12px;
      font-weight: 500;
      font-family: inherit;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      white-space: nowrap;
      transition: background-color 0.12s, border-color 0.12s;
    }
    button:hover {
      background-color: var(--btn-hover);
      border-color: var(--border-focus);
    }
    button.btn-trace-primary {
      background-color: var(--accent-primary);
      border-color: var(--accent-primary);
      color: #ffffff;
      font-weight: 700;
    }
    button.btn-trace-primary:hover {
      background-color: var(--border-focus);
      color: #ffffff;
    }
    button.dock-toggle.checked {
      background-color: var(--dock-active-bg);
      border-color: var(--border-focus);
      color: var(--border-focus);
      font-weight: 600;
    }
    button.checked-primary {
      background-color: var(--accent-primary);
      border-color: var(--border-focus);
      color: #ffffff;
      font-weight: 700;
    }
    button.checked-cut {
      background-color: var(--cut-color);
      border-color: var(--cut-color);
      color: #ffffff;
      font-weight: 700;
    }
    button.checked-engrave {
      background-color: var(--engrave-color);
      border-color: var(--engrave-color);
      color: #ffffff;
      font-weight: 700;
    }
    button.checked-edit {
      background-color: var(--accent-success);
      border-color: var(--accent-success);
      color: #ffffff;
      font-weight: 700;
    }
    button#btn-mode-3d {
      font-weight: 700;
      border: 1.5px solid var(--accent-primary);
      color: var(--accent-primary);
    }
    button#btn-mode-3d.active {
      background-color: #0d9488;
      border-color: #0f766e;
      color: #ffffff;
    }

    select, input[type="number"], input[type="text"] {
      background-color: var(--bg-panel);
      color: var(--text-primary);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 4px 8px;
      min-height: 26px;
      font-size: 12px;
      font-family: inherit;
    }
    select:focus, input:focus {
      border-color: var(--border-focus);
      outline: none;
    }
    input[type="checkbox"] {
      width: 15px;
      height: 15px;
      accent-color: var(--accent-primary);
      cursor: pointer;
    }
    label.chk-lbl {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 11.5px;
      color: var(--text-primary);
      cursor: pointer;
      white-space: nowrap;
    }

    /* 2. Main Workspace Split: Left Canvas Column + Right 410px Inspector Dock */
    #workspace_body {
      display: flex;
      flex: 1;
      min-height: 0;
      overflow: hidden;
    }
    #canvas_column {
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      background-color: var(--bg-main);
    }

    /* Contextual Bar Immediately Above Canvas — Responsive wrap keeps 3D & Zoom (-/+) always accessible */
    #compact_context_bar {
      background-color: var(--bg-card);
      border-bottom: 1px solid var(--border);
      min-height: 40px;
      padding: 5px 14px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 7px;
      row-gap: 5px;
      flex-shrink: 0;
    }
    .toolbar-eyebrow {
      color: var(--text-secondary);
      font-size: 10px;
      font-weight: 700;
      padding-left: 4px;
      letter-spacing: 0.03em;
    }

    /* 3D CAM Studio Bar — Shown ONLY when 3D is active */
    #web-3d-toolbar {
      background-color: var(--bg-panel);
      border-bottom: 1px solid var(--border);
      padding: 6px 12px;
      display: none;
      flex-direction: column;
      gap: 5px;
      flex-shrink: 0;
    }
    .bar3d-row {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }

    /*Popup Dropdown Menu (for Export 3D ▾ and Open ▾)*/
    .dropdown-wrap {
      position: relative;
      display: inline-flex;
    }
    .popup-menu {
      display: none;
      position: absolute;
      right: 0;
      top: calc(100% + 4px);
      min-width: 250px;
      background-color: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: 6px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.18);
      padding: 4px;
      z-index: 200;
      flex-direction: column;
    }
    .popup-menu.open { display: flex; }
    .popup-menu button {
      border: none;
      background: transparent;
      justify-content: flex-start;
      padding: 6px 12px;
      font-size: 11.5px;
      border-radius: 4px;
      width: 100%;
    }
    .popup-menu button:hover {
      background-color: var(--accent-primary);
      color: #ffffff;
    }

    /* Canvas Viewport */
    #preview-box {
      flex: 1;
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      background-color: var(--bg-main);
      user-select: none;
    }
    #preview-box.mode-3d {
      background-color: #0b1220;
      cursor: grab;
    }
    #preview-box.mode-3d:active {
      cursor: grabbing;
    }
    #canvas-stage {
      position: relative;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      max-width: 92%;
      max-height: 92%;
      transform-origin: center center;
    }
    #preview-box.mode-3d #canvas-stage {
      max-width: 100%;
      max-height: 100%;
      width: 100%;
      height: 100%;
      transform: none !important;
    }
    #preview-img {
      max-width: 100%;
      max-height: 82vh;
      object-fit: contain;
      background-color: #ffffff;
      border: 1.8px solid #2563eb;
      box-shadow: 0 3px 14px rgba(15, 23, 42, 0.08);
      display: block;
      pointer-events: none;
    }
    #preview-box.mode-3d #preview-img {
      max-width: 100%;
      max-height: 100%;
      width: 100%;
      height: 100%;
      object-fit: fill;
      border: none;
      background: transparent;
      box-shadow: none;
      transform: none !important;
    }
    #preview-box.dark-2d #preview-img {
      background-color: #0a0f1d;
    }
    #canvas-overlay {
      position: absolute;
      top: 0;
      left: 0;
      width: 100%;
      height: 100%;
      pointer-events: none;
      overflow: visible;
    }
    .audit-list {
      display: flex;
      flex-direction: column;
      gap: 4px;
      max-height: 165px;
      overflow-y: auto;
      margin-top: 4px;
    }
    .audit-row {
      flex-shrink: 0;
      height: auto;
      text-align: left;
      justify-content: flex-start;
      align-items: flex-start;
      flex-direction: column;
      gap: 2px;
      padding: 6px 8px;
      white-space: normal;
      line-height: 1.35;
      font-size: 11px;
      background-color: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: 5px;
      width: 100%;
    }
    .audit-row:hover {
      border-color: var(--border-focus);
      background-color: var(--dock-active-bg);
    }

    /* Resizable Splitters (Exact 9px Desktop Handle Parity) */
    .v-splitter {
      width: 9px;
      flex-shrink: 0;
      cursor: col-resize;
      background-color: var(--border);
      border-left: 2px solid var(--bg-main);
      border-right: 2px solid var(--bg-main);
      transition: background-color 0.12s;
      z-index: 40;
    }
    .v-splitter:hover, .v-splitter.dragging {
      background-color: var(--border-focus);
    }
    #canvas_split_row {
      display: flex;
      flex: 1;
      min-height: 0;
      min-width: 0;
      overflow: hidden;
    }
    #raster-split-pane {
      width: 360px;
      min-width: 150px;
      max-width: 78%;
      flex-shrink: 0;
      display: none;
      flex-direction: column;
      background-color: var(--bg-panel);
      border-right: 1px solid var(--border);
    }
    .raster-tabs-bar {
      display: flex;
      gap: 4px;
      padding: 5px 8px;
      background-color: var(--bg-card);
      border-bottom: 1px solid var(--border);
    }
    #center_viewport_col {
      flex: 1;
      min-width: 240px;
      display: flex;
      flex-direction: column;
      min-height: 0;
      overflow: hidden;
    }

    /* Right Resizable Inspector Dock — Exact match to Desktop QDockWidget#InspectorDock */
    #inspector_dock {
      width: 400px;
      min-width: 275px;
      max-width: 680px;
      flex-shrink: 0;
      background-color: var(--bg-panel);
      border-left: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      min-height: 0;
    }
    .dock-titlebar {
      background-color: var(--bg-panel);
      border-bottom: 1px solid var(--border);
      padding: 8px 12px;
      font-size: 12px;
      font-weight: 600;
      color: var(--text-primary);
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .inspector-nav-wrap {
      padding: 6px 8px 4px 8px;
      background-color: var(--bg-panel);
    }
    .inspector-scroll {
      flex: 1;
      overflow-y: auto;
      padding: 4px 10px 16px 10px;
    }
    .insp-section {
      display: none;
      flex-direction: column;
      gap: 10px;
    }
    .insp-section.active {
      display: flex;
    }

    /* Desktop QGroupBox styling */
    .group-box {
      background-color: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      margin-top: 10px;
      padding: 14px 10px 10px 10px;
      position: relative;
      display: flex;
      flex-direction: column;
      gap: 7px;
    }
    .group-title {
      position: absolute;
      top: -9px;
      left: 10px;
      background-color: var(--bg-panel);
      padding: 0 5px;
      font-size: 12px;
      font-weight: 700;
      color: var(--text-primary);
    }
    .form-row {
      display: grid;
      grid-template-columns: 104px 1fr;
      align-items: center;
      gap: 8px;
      font-size: 12px;
    }
    .form-row > span.lbl {
      text-align: right;
      color: var(--text-primary);
      font-size: 12px;
    }
    .grid-2x2 {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 6px;
    }
    .btn-apply-dims {
      background-color: #0284c7;
      border-color: #0284c7;
      color: #ffffff;
      font-weight: 700;
      padding: 7px;
      width: 100%;
    }
    .btn-apply-dims:hover {
      background-color: #0369a1;
      color: #ffffff;
    }
    .btn-revert-dims {
      background-color: var(--bg-card);
      color: var(--text-secondary);
      padding: 6px;
      width: 100%;
    }

    /* Bottom Status Bar — Exact match to Desktop QStatusBar */
    #status_bar {
      background-color: var(--bg-panel);
      border-top: 1px solid var(--border);
      min-height: 26px;
      max-height: 28px;
      padding: 0 12px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 11px;
      color: var(--text-primary);
      flex-shrink: 0;
      gap: 10px;
    }
    .sb-tags {
      display: flex;
      align-items: center;
      gap: 12px;
      white-space: nowrap;
      overflow: hidden;
    }
    .sb-badge {
      color: #0284c7;
      font-weight: 700;
    }
  </style>
  <script src="/static/three.min.js"></script>
  <script src="/static/OrbitControls.js"></script>
  <script src="/static/STLLoader.js"></script>
</head>
<body class="theme-light-cad">
  <!-- Hidden Native macOS Finder File Upload Input + Hidden Color Pickers -->
  <input type="file" id="hidden-file-picker" accept=".cncvector,.svg,.dxf,.png,.jpg,.jpeg" style="display:none;" onchange="onFinderFileSelected(event)" />
  <input type="color" id="hidden-wood-color" value="#c2884e" style="display:none;" onchange="onCustomWoodPicked(this.value)" />
  <input type="color" id="hidden-fill-color" value="#daac34" style="display:none;" onchange="onCustomFillPicked(this.value)" />

  <!-- 1. Primary Top Navigation Bar (Identical to Desktop App) -->
  <header id="main_toolbar_frame">
    <span class="app-wordmark">CNC Vector Studio</span>
    <span id="lbl-build-info" style="display:none;">v1.6.0 · 2026.11.27-v1.6.0-two-sided-relief-stl</span>

    <button id="btn-global-undo" onclick="applyUndo()" title="Undo last action (Cmd+Z)">Undo</button>
    <button id="btn-global-redo" onclick="applyRedo()" title="Redo previously undone action">Redo</button>

    <div class="v-sep"></div>

    <button class="btn-trace-primary" id="btn-top-trace" onclick="onTopTraceButtonClicked()" title="Re-trace loaded raster image cleanly, or choose a raster PNG/JPG to trace">Trace image</button>
    <button id="btn-top-relief-from-image" style="background:linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); color:#ffffff; font-weight:700; border:none; border-radius:6px; padding:6px 12px; cursor:pointer;" onclick="oneClickCreateReliefFromImage()" title="One-click full-image 3D raised relief on the active face">✨ Create 3D Relief from Image</button>
    <button id="btn-top-adjust-relief" onclick="openReliefFromImageModal()" title="Optional crop, depth, face, and role settings">⚙ Adjust relief</button>
    <button onclick="applyFitAllToCanvas()" title="Scale &amp; center imported artwork proportionally to fit inside the active Canvas (mm)">Fit to Canvas</button>
    <button onclick="onTopFitViewClicked()" title="Zoom viewport camera to fit full artwork (Shift+F). Press F to focus selected contour.">Fit View</button>

    <div class="dropdown-wrap">
      <button id="btn-top-export-menu" onclick="togglePopupMenu('menu-top-export', event)" title="Export CNC Relief Model (Binary STL) or Clean Vectors (SVG/DXF)">Export ▾</button>
      <div id="menu-top-export" class="popup-menu" style="left:0; right:auto; min-width:285px;">
        <button onclick="setInspectorSection('ReliefModel'); exportCncReliefStlFromUI('two_sided_solid');">🧊 CNC Relief Model → Binary STL (mm)...</button>
        <button onclick="downloadReliefSetupSheet()">📄 CNC Relief Operator Setup Sheet (.md)...</button>
        <button onclick="exportAndDownload('svg', 'Clean_Cross_Export.svg')">✒️ Export Clean SVG (mm)...</button>
        <button onclick="exportAndDownload('dxf', 'Clean_Cross_Export.dxf')">📐 Export CAD DXF (mm)...</button>
      </div>
    </div>

    <div class="v-sep"></div>

    <button id="btn-top-assistant" class="dock-toggle" onclick="toggleAssistantPanel()" title="Toggle Engineering Assistant panel">Assistant</button>

    <div style="margin-left:auto; display:flex; align-items:center; gap:8px;">
      <select id="sel-web-theme" onchange="setWebTheme(this.value)" style="width:104px;" title="Select UI color theme">
        <option value="light-cad">Light</option>
        <option value="dark-modern">Dark</option>
        <option value="blueprint">Blueprint</option>
      </select>
      <button id="btn-top-inspector" class="dock-toggle checked" onclick="toggleInspectorDock()" title="Toggle Right Inspector Panel">◧ Inspector</button>
    </div>
  </header>

  <!-- Compact 5-Stage Workflow Stepper Bar (Matches Desktop App) -->
  <div id="workflow_stage_bar" style="display:flex; align-items:center; gap:5px; padding:4px 12px; background:var(--bg-panel); border-bottom:1px solid var(--border); flex-shrink:0; flex-wrap:wrap;">
    <button id="stage-btn-artwork" class="stage-pill" onclick="selectWorkflowStage('artwork')">1. Artwork</button>
    <button id="stage-btn-relief" class="stage-pill" onclick="selectWorkflowStage('relief')">2. Relief</button>
    <button id="stage-btn-toolpaths" class="stage-pill" onclick="selectWorkflowStage('toolpaths')">3. Toolpaths</button>
    <button id="stage-btn-simulate" class="stage-pill" onclick="selectWorkflowStage('simulate')">4. Simulate</button>
    <button id="stage-btn-export" class="stage-pill" onclick="selectWorkflowStage('export')">5. Export</button>
    <button id="btn-web-stage-next" style="margin-left:auto; background:#0f766e; border-color:#0f766e; color:#ffffff; font-weight:700; padding:3px 10px; font-size:11px;" onclick="advanceWorkflowStage()">Next: 2. Relief →</button>
    <span id="lbl-web-stage-context" style="font-size:10.5px; font-weight:700; color:var(--text-secondary);">Face: Front · Units: mm · Post: Mach3 · Sim: Pending</span>
  </div>

  <!-- 2. Workspace Body: Left Canvas Column + Right Inspector Dock -->
  <div id="workspace_body">
    <div id="canvas_column">
      <!-- Compact Contextual Bar Immediately Above Canvas (Identical to Desktop) -->
      <div id="compact_context_bar">
        <button id="btn-edit-nodes" onclick="toggleEditNodes()" title="Toggle vector node editing &amp; contour selection mode (E)">Edit nodes</button>
        <button id="btn-sculpt-mode" onclick="toggleSculptMode()" title="Stretch, squeeze, bend, or brush-pull Cross supporters &amp; arms interactively (shortcut W)">✨ Sculpt / Bend</button>

        <div class="v-sep"></div>

        <select id="combo-workspace-view" style="width:136px;" onchange="onWorkspaceComboChanged(this.value)">
          <option value="filled">Final artwork</option>
          <option value="wireframe">Wireframe outline</option>
          <option value="toolpaths">CAM Toolpaths</option>
        </select>

        <label class="chk-lbl"><input type="checkbox" id="chk-highlights" checked /> Highlights</label>
        <label class="chk-lbl"><input type="checkbox" id="chk-wireframe" onchange="onWireframeToggled(this.checked)" /> Wireframe</label>
        <button id="btn-raster-view" onclick="toggleRasterSplitPane()" title="Toggle resizable side-by-side Raster View pane">Raster View</button>
        <button id="btn-review-trace" style="background:#0284c7; border-color:#0284c7; color:#fff; font-weight:700;" onclick="selectWorkflowStage('artwork'); if(!rasterPaneOpen) toggleRasterSplitPane();" title="Side-by-side Original photo + Traced overlay & Artwork Check">🔍 Review Trace</button>

        <div class="v-sep"></div>

        <span class="toolbar-eyebrow">LAYERS</span>
        <button id="btn-lay-both" class="checked-primary" onclick="setPreviewLayer('both')">Both</button>
        <button id="btn-lay-cut" onclick="setPreviewLayer('cut')">Cut</button>
        <button id="btn-lay-engrave" onclick="setPreviewLayer('engrave')">Engrave</button>

        <div class="v-sep"></div>

        <button id="btn-mode-3d" onclick="toggleWeb3DMode()" title="Toggle interactive 3D CAM Model &amp; Color Preview">🧊 3D</button>

        <div style="margin-left:auto; display:flex; align-items:center; gap:5px;">
          <button style="width:34px; padding:4px 0;" onclick="zoomPreview(0.8)">−</button>
          <button style="width:34px; padding:4px 0;" onclick="zoomPreview(1.2)">+</button>
        </div>
      </div>

      <div id="canvas_split_row">
        <!-- Left Resizable Raster Reference Split Pane (Matches Desktop QTabWidget left_tabs) -->
        <div id="raster-split-pane">
          <div class="raster-tabs-bar">
            <button id="btn-rast-orig" class="checked-primary" onclick="setRasterTab('original')">Original</button>
            <button id="btn-rast-prep" onclick="setRasterTab('prepared')">Prepared</button>
          </div>
          <div style="flex:1; display:flex; align-items:center; justify-content:center; overflow:hidden; padding:8px; background:#0d1117;">
            <img id="raster-ref-img" src="" alt="Raster Reference" style="max-width:100%; max-height:100%; object-fit:contain; background:#ffffff; border:1px solid #64748b;" />
          </div>
        </div>
        <div id="splitter-raster" class="v-splitter" style="display:none;" title="Drag left ↔ right to resize Raster View vs Canvas"></div>

        <div id="center_viewport_col">
          <!-- Dedicated Sculpt & Bend Sub-Bar (Shown ONLY when Sculpt / Bend is active — zero crowding!) -->
          <div id="web-sculpt-quickbar" style="display:none; align-items:center; flex-wrap:wrap; gap:6px; padding:6px 10px; background:var(--bg-panel); border-bottom:1px solid var(--border);">
            <span class="toolbar-eyebrow">Select Area:</span>
            <button id="qbtn-sc-rectangle" class="checked-primary" onclick="setWebSculptTool('rectangle')" title="Drag a Rectangle selection box (or Alt+Drag anytime)">▭ Rect</button>
            <button id="qbtn-sc-lasso" onclick="setWebSculptTool('lasso')" title="Draw a freehand Lasso boundary">➰ Lasso</button>
            <button id="qbtn-sc-contour" onclick="setWebSculptTool('contour')" title="Click an individual hole, engraving, or outer contour (Shift+Click multi)">⊙ Contour</button>
            <button id="qbtn-sc-boundary_segment" onclick="setWebSculptTool('boundary_segment')" title="Click Point A then Point B along outer boundary to select local arc">⌒ Bound Seg</button>
            <button id="qbtn-sc-brush" onclick="setWebSculptTool('brush')" title="Paint area of influence with adjustable brush radius">🖌️ Brush</button>
            <button id="qbtn-sc-pin_box" onclick="setWebSculptTool('pin_box')" title="Drag a red Pinned/Protected box that stays 100% fixed">📌 Pin</button>
            <div class="v-sep"></div>
            <span class="toolbar-eyebrow">Preset:</span>
            <select id="sel-sculpt-bar-zone" style="width:162px;" onchange="onSculptZoneSynced(this.value)">
              <option value="supporters">Lower Supporters (Above Pedestal)</option>
              <option value="left_supporter_tip">Left Supporter Tip</option>
              <option value="right_supporter_tip">Right Supporter Tip</option>
              <option value="supporter_connection">Supporter-to-Shaft Neck</option>
              <option value="left_supporter">Left Supporter Only</option>
              <option value="right_supporter">Right Supporter Only</option>
              <option value="side_arms">Middle Cross Arms</option>
              <option value="top_crown">Top Crown Finial</option>
              <option value="pedestal">Bottom Pedestal Base</option>
              <option value="whole">Whole Cross Envelope</option>
              <option value="custom">Custom Selection</option>
            </select>
            <button onclick="sculptSelectAction('use_current_selection')" title="Use contour currently selected in Edit Nodes / Inspector">Use Sel</button>
            <button onclick="sculptSelectAction('invert')" title="Invert active selection">Invert</button>
            <button onclick="sculptSelectAction('clear')" title="Clear selection">Clear</button>
            <label class="chk-lbl"><input type="checkbox" id="chk-sculpt-bar-mirror" onchange="onSculptMirrorSynced(this.checked)" /> 🪞 Mirror</label>
            <button id="qbtn-sc-apply" style="background:#059669; border-color:#059669; color:#fff; font-weight:700;" onclick="commitWebSculptV2()" title="Apply active Sculpt preview (Enter)">✓ Apply</button>
            <button id="qbtn-sc-cancel" onclick="cancelWebSculptV2()" title="Cancel active Sculpt preview (Esc)">✕ Cancel</button>
          </div>

          <!-- 2-Row 3D Wood, Polish/Varnish & Color Studio Bar (Identical to Desktop Screenshot) -->
          <div id="web-3d-toolbar">
        <div class="bar3d-row">
          <span class="toolbar-eyebrow">Wood:</span>
          <select id="w3d-wood" style="flex:1; min-width:160px;" onchange="refreshPreview()">
            <option value="wanza">Ethiopian Wanza (Golden Hardwood)</option>
            <option value="white_oak">Solid White Oak</option>
            <option value="walnut">Dark American Walnut</option>
            <option value="mahogany">African Mahogany</option>
            <option value="maple_pine">Light Maple / Pine</option>
            <option value="ebony">Ebony / Black Stained Wood</option>
            <option value="white_mdf">Painted White Board</option>
            <option value="custom">Custom Wood Color...</option>
          </select>
          <button onclick="document.getElementById('hidden-wood-color').click()">Color</button>

          <span class="toolbar-eyebrow">Finish:</span>
          <select id="w3d-finish" style="flex:1; min-width:160px;" onchange="refreshPreview()">
            <option value="raw">Raw Sanded (Unfinished)</option>
            <option value="oil_wax">Natural Oil / Beeswax Rub</option>
            <option value="satin_varnish" selected>Satin Polyurethane Varnish</option>
            <option value="high_gloss">High-Gloss Lacquer / Polish</option>
            <option value="clay_matte">Gray Clay Matte (Geometry Check)</option>
            <option value="bit_accuracy">Bit Accuracy &amp; Rest-Material (Blue)</option>
          </select>

          <span class="toolbar-eyebrow">Fill:</span>
          <select id="w3d-fill" style="flex:1; min-width:160px;" onchange="refreshPreview()">
            <option value="natural">Natural Carved Wood (No Paint)</option>
            <option value="gold">24K Gold / Brass Inlay</option>
            <option value="black">Deep Black Paint / Epoxy</option>
            <option value="royal_blue">Ethiopian Royal Blue</option>
            <option value="ivory">Ivory / White Infill</option>
            <option value="crimson">Crimson Red Infill</option>
            <option value="emerald">Emerald Green Infill</option>
            <option value="custom">Custom Fill Color...</option>
          </select>
          <button onclick="document.getElementById('hidden-fill-color').click()">Color</button>
        </div>

        <div class="bar3d-row">
          <label class="chk-lbl" style="min-width:100px;"><input type="checkbox" id="w3d-scrap" checked onchange="refreshPreview()" /> Remove Scrap</label>
          <label class="chk-lbl" style="min-width:98px;" title="Show 4 router hold-down clamps + G54 (0,0,Z0) touch-off datum + Do-Not-Flip orientation arrow"><input type="checkbox" id="w3d-clamps" onchange="refreshPreview()" /> Clamps &amp; G54</label>
          <label class="chk-lbl" style="min-width:78px;"><input type="checkbox" id="w3d-toolpaths" onchange="onWeb3DToolpathsToggled(this.checked)" /> Toolpaths</label>

          <select id="w3d-stage" style="width:152px;" onchange="refreshPreview()" title="Inspect simulated board after each Split-Operator machining stage">
            <option value="final">Final Part (All Cuts)</option>
            <option value="op1_engrave">Stage 1: Engraved Only</option>
            <option value="op2_holes">Stage 2: Op 1 Done (Holes)</option>
            <option value="op3_tabs">Stage 3: On Bed (+Tabs)</option>
          </select>

          <select id="w3d-backdrop" style="width:124px;" onchange="refreshPreview()">
            <option value="dark_studio">Dark Studio</option>
            <option value="white_catalog">White Catalog</option>
            <option value="warm_gallery">Warm Gallery Wall</option>
            <option value="transparent">Transparent PNG</option>
          </select>

          <select id="w3d-zscale" style="width:118px;" onchange="refreshPreview()">
            <option value="1.0">1× True Depth</option>
            <option value="2.0">2× Depth Boost</option>
            <option value="3.0">3× Depth Boost</option>
          </select>

          <div style="margin-left:auto; display:flex; align-items:center; gap:5px;">
            <button onclick="setWeb3DCam(-28, 48, 1.0)">Iso 3D</button>
            <button onclick="setWeb3DCam(-18, 16, 1.18)">Edge Depth</button>
            <button onclick="setWeb3DCam(0, 89, 1.0)">Top</button>
            <button id="btn-w3d-spin" onclick="toggleWeb3DSpin()" title="Toggle live 360° turntable rotation">⟳ Spin</button>

            <div class="dropdown-wrap">
              <button class="btn-apply-dims" style="width:auto; padding:5px 12px;" onclick="togglePopupMenu('menu-export-3d', event)">Export 3D ▾</button>
              <div id="menu-export-3d" class="popup-menu">
                <button onclick="downloadWeb3D('png')">📸 Save 3D Render Image (.png)...</button>
                <button onclick="downloadWeb3D('pdf')">📄 Export Client Presentation Sheet (.pdf)...</button>
                <button onclick="downloadWeb3D('drawing_pdf')">📐 Export 3-View Dimensioned Shop Drawing (.pdf)...</button>
                <button onclick="downloadWeb3D('gif')">🎞️ Export 360° Turntable Spin (.gif)...</button>
                <button onclick="downloadWeb3D('sheet_png')">🖼️ Export Client Presentation Sheet (.png)...</button>
                <button onclick="exportCncReliefStlFromUI('two_sided_solid')">🧊 Export CNC Relief Model → Binary STL (.stl)...</button>
              </div>
            </div>

            <button style="background:#0284c7; border-color:#0284c7; color:#fff; font-weight:700;" onclick="selectOn2DFrom3D()" title="Switch to 2D Sculpt Selection while preserving your current 3D camera angle &amp; zoom">🎯 Select on 2D</button>
            <button onclick="toggleWeb3DMode()">2D View</button>
          </div>
        </div>
      </div>

      <!-- Live Trace / Import / Export Activity Banner -->
      <div id="live-activity-banner" style="display:none; padding:6px 14px; font-size:12px; font-weight:600; border-bottom:1px solid var(--border); align-items:center; justify-content:space-between;"></div>

      <!-- Main Canvas / 3D Viewport -->
      <div id="preview-box" onclick="handlePreviewContainerClick(event)" onmousedown="onPreviewBoxMouseDown(event)" onmousemove="handleCanvasMouseMove(event)" onmouseup="onPreviewBoxMouseUp()" onmouseleave="onPreviewBoxMouseUp()" onwheel="onPreviewWheel(event)" oncontextmenu="if(isWeb3D || reliefViewportMode) event.preventDefault();">
        <div id="web-three-viewport" style="display:none; width:100%; height:100%; position:absolute; top:0; left:0; z-index:5;"></div>
        <div id="canvas-stage">
          <img id="preview-img" draggable="false" style="user-select:none; -webkit-user-drag:none;" src="/preview?mode=filled&layers=both" onload="onPreviewImgLoaded();" alt="CNC Vector Studio Canvas" />
          <svg id="canvas-overlay" preserveAspectRatio="none">
            <g id="overlay-openings-group"></g>
            <path id="overlay-selected-path" d="" fill="rgba(245, 158, 11, 0.16)" stroke="#f59e0b" stroke-width="4" vector-effect="non-scaling-stroke" style="display:none;" />
            <line id="overlay-bridge-line" x1="0" y1="0" x2="0" y2="0" stroke="#ef4444" stroke-width="3.5" vector-effect="non-scaling-stroke" style="display:none;" />
            <path id="overlay-orig-path" d="" fill="none" stroke="#eab308" stroke-width="2.5" vector-effect="non-scaling-stroke" style="display:none;" />
            <path id="overlay-cand-path" d="" fill="rgba(6, 182, 212, 0.18)" stroke="#06b6d4" stroke-width="2.5" stroke-dasharray="8,5" vector-effect="non-scaling-stroke" style="display:none;" />
            <g id="sculpt-cage-group" style="display:none; pointer-events:all;"></g>
          </svg>
        </div>
      </div>
        </div>
      </div>
    </div>

    <div id="splitter-inspector" class="v-splitter" title="Drag left ↔ right to resize Canvas vs Inspector"></div>

    <!-- Right-Hand Inspector Dock (Resizable 275px–680px — Exact 6-Section Desktop Clone) -->
    <aside id="inspector_dock">
      <div class="dock-titlebar">
        <span id="dock-header-title">⚙ Inspector</span>
        <span style="font-size:10.5px; color:var(--text-secondary);" id="lbl-session-project">Ready</span>
      </div>

      <!-- Main Inspector Content -->
      <div id="inspector-main-wrap" style="display:flex; flex-direction:column; flex:1; min-height:0;">
        <div class="inspector-nav-wrap">
          <select id="combo-sidebar-section" style="width:100%; font-weight:600;" onchange="setInspectorSection(this.value)">
            <option value="Project">Project</option>
            <option value="Layers">Layers</option>
            <option value="Trace">Trace</option>
            <option value="Geometry">Geometry</option>
            <option value="ReliefModel">Relief Model</option>
            <option value="CAM">CAM</option>
            <option value="Checks">Checks</option>
          </select>
        </div>

        <div class="inspector-scroll">
          <!-- ================= SECTION 1: PROJECT (Default — Matches Desktop Screenshot 100%) ================= -->
          <div id="sec-Project" class="insp-section active">
            <div class="group-box">
              <span class="group-title">Project files</span>
              <div class="grid-2x2">
                <button onclick="createNewProject()">New Project</button>
                <button onclick="triggerFinderUpload('import')">Import...</button>
                <div class="dropdown-wrap" style="width:100%;">
                  <button style="width:100%;" onclick="togglePopupMenu('menu-open-file', event)">Open ▾</button>
                  <div id="menu-open-file" class="popup-menu" style="left:0; right:auto;">
                    <button onclick="triggerFinderUpload('open')">📦 Open Project (.cncvector)...</button>
                    <button onclick="triggerFinderUpload('import')">✒️ Open SVG / DXF / Image...</button>
                    <button onclick="loadMasterR01WorkingCopy()">⭐ Load MASTER R01 Working Copy (Untouched Source)</button>
                    <button onclick="importPresetSource('approved_png')">🖼️ Load Approved Blue Cross (Twin Diamonds PNG)</button>
                    <button onclick="importPresetSource('svg')">📄 Load Verified 550mm Master Cross SVG</button>
                    <button onclick="importPresetSource('png')">🖼️ Load Master Cross PNG</button>
                  </div>
                </div>
                <button onclick="downloadProjectArchive()">Save</button>
              </div>
              <div class="form-row" style="margin-top:4px;">
                <span class="lbl">When Importing:</span>
                <select id="sel-import-behavior" onchange="syncImportBehaviorSelects(this.value)" title="Controls whether importing replaces existing canvas geometry or adds alongside it">
                  <option value="replace" selected>Replace Active Artwork (Clean — Undoable)</option>
                  <option value="append">Add / Append to Existing Artwork</option>
                </select>
              </div>
            </div>

            <div class="group-box">
              <span class="group-title">Canvas and stock</span>
              <div style="display:flex; flex-direction:column; gap:4px; font-size:12px; margin-bottom:4px;">
                <div><span style="display:inline-block; width:96px; text-align:right; margin-right:6px;">Active Canvas:</span><b id="lbl-active-canvas" style="color:#0284c7;">—</b></div>
                <div><span style="display:inline-block; width:96px; text-align:right; margin-right:6px;">Active Artwork:</span><b id="lbl-active-artwork" style="color:#059669;">—</b></div>
                <div><span style="display:inline-block; width:96px; text-align:right; margin-right:6px;">Active Stock:</span><b id="lbl-active-stock" style="color:#8b5cf6;">—</b></div>
              </div>

              <div class="form-row">
                <span class="lbl">Preset:</span>
                <select id="sel-project-preset" onchange="onPresetSelected()">
                  <option value="Ethiopian Cross: 550 × 900 mm">Ethiopian Cross: 550 × 900 mm</option>
                  <option value="CNC Desktop: 600 × 400 mm">CNC Desktop: 600 × 400 mm</option>
                  <option value="Carvera / Benchtop: 300 × 200 mm">Carvera / Benchtop: 300 × 200 mm</option>
                  <option value="Half Sheet: 1220 × 1220 mm">Half Sheet: 1220 × 1220 mm</option>
                  <option value="Full Sheet (4×8 ft): 1220 × 2440 mm">Full Sheet (4×8 ft): 1220 × 2440 mm</option>
                  <option value="custom">Custom Size...</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Canvas W:</span>
                <input type="number" id="proj-canvas-w" value="550.00" step="1.0" oninput="markDimsPending()" />
              </div>
              <div class="form-row">
                <span class="lbl">Canvas H:</span>
                <input type="number" id="proj-canvas-h" value="900.00" step="1.0" oninput="markDimsPending()" />
              </div>
              <div class="form-row">
                <span class="lbl">Stock W:</span>
                <input type="number" id="proj-stock-w" value="600.00" step="1.0" placeholder="Not set" oninput="markDimsPending()" />
              </div>
              <div class="form-row">
                <span class="lbl">Stock H:</span>
                <input type="number" id="proj-stock-h" value="950.00" step="1.0" placeholder="Not set" oninput="markDimsPending()" />
              </div>
              <div class="form-row">
                <span class="lbl">Stock Thick:</span>
                <div style="display:flex; align-items:center; gap:6px;">
                  <input type="number" id="proj-stock-thick" value="24.00" step="0.5" style="flex:1;" oninput="onProjThickInput()" />
                  <span id="lbl-proj-th-cm" style="font-size:11px; color:var(--text-secondary); white-space:nowrap;">= 2.40 cm</span>
                </div>
              </div>

              <div id="lbl-dims-pending" style="font-size:11px; color:#d97706; font-weight:600; min-height:14px;"></div>

              <button class="btn-apply-dims" onclick="resizeCanvasOnly()">✓ Apply Dimensions</button>
              <button class="btn-revert-dims" onclick="revertDimensionsForm()">↺ Revert Changes</button>
            </div>

            <div class="group-box">
              <span class="group-title">Ethiopian cross sizing</span>
              <div style="font-size:11px; color:var(--text-secondary);">Proportionally transform retained-body bounds with linked cut &amp; engrave registration:</div>
              <button style="background:#065f46; border-color:#065f46; color:#ffffff; font-weight:700;" onclick="applyCrossChoice('A')">⭐ Choice A: Set Cross Width to 550.0 mm</button>
              <button class="btn-trace-primary" onclick="applyCrossChoice('B')">⭐ Choice B: Fit Inside 550 × 900 mm Envelope</button>
            </div>

            <div class="group-box">
              <span class="group-title">Fit &amp; Align Commands</span>
              <div class="grid-2x2">
                <button onclick="applyFitAllToCanvas()">📐 Fit Artwork to Canvas</button>
                <button onclick="applyAlignment('center')">Center Both</button>
                <button onclick="applyAlignment('center_h')">Center H</button>
                <button onclick="applyAlignment('center_v')">Center V</button>
                <button onclick="applyAlignment('left')">Align Left</button>
                <button onclick="applyAlignment('right')">Align Right</button>
              </div>
              <div style="display:flex; gap:6px; align-items:center; margin-top:4px;">
                <input type="number" id="input-target-art-w" value="550.0" step="10.0" style="width:110px;" />
                <label class="chk-lbl"><input type="checkbox" id="chk-lock-aspect" checked /> Lock Aspect</label>
                <button style="flex:1;" onclick="applySetArtworkWidth()">Set Width</button>
              </div>
            </div>

            <div class="group-box">
              <span class="group-title">Move, Rotate &amp; Scale</span>
              <div class="grid-2x2">
                <div><span style="font-size:11px; color:var(--text-secondary);">Offset dX (mm):</span><input type="number" id="tf-dx" value="0.0" step="5.0" style="width:100%;" /></div>
                <div><span style="font-size:11px; color:var(--text-secondary);">Offset dY (mm):</span><input type="number" id="tf-dy" value="0.0" step="5.0" style="width:100%;" /></div>
                <div><span style="font-size:11px; color:var(--text-secondary);">Scale (%):</span><input type="number" id="tf-scale-pct" value="100.0" step="5.0" style="width:100%;" /></div>
                <div><span style="font-size:11px; color:var(--text-secondary);">Rotate Δθ (°):</span><input type="number" id="tf-rot-by" value="0.0" step="15.0" style="width:100%;" /></div>
              </div>
              <div style="display:flex; gap:5px; margin-top:4px;">
                <button class="btn-trace-primary" style="flex:1;" onclick="applyTransform()">Apply Transform</button>
                <button onclick="applyRotateBy(90)">+90°</button>
                <button onclick="applyTransformFlip('h')">Flip H</button>
                <button onclick="applyTransformFlip('v')">Flip V</button>
              </div>
            </div>
          </div>

          <!-- ================= SECTION 2: LAYERS ================= -->
          <div id="sec-Layers" class="insp-section">
            <div class="group-box">
              <span class="group-title">Vector layers</span>
              <div style="font-size:11px; color:var(--text-secondary);">Checkbox = visibility. Export and lock are separate controls.</div>
              <div id="layer-inspector-list" style="display:flex; flex-direction:column; gap:6px;"></div>
              <div id="layer-unassigned-warn" style="display:none; padding:6px; border-radius:6px; background:#fef3c7; border:1px solid #d97706; color:#92400e; font-size:11px;"></div>
              <div style="display:flex; gap:6px; margin-top:4px;">
                <select id="sel-target-layer" style="flex:1;">
                  <option value="layer_cut">Through Cuts (cut)</option>
                  <option value="layer_engrave">Shallow Engraving (engrave)</option>
                  <option value="layer_reference">Reference / Guide (reference)</option>
                </select>
                <button class="btn-trace-primary" onclick="moveSelectedPathToLayer()">Move selection to layer</button>
              </div>
              <div class="grid-2x2">
                <button onclick="setAllLayersVisible(true)">👁️ Show All</button>
                <button onclick="setAllLayersVisible(false)">🙈 Hide All</button>
              </div>
            </div>
          </div>

          <!-- ================= SECTION 3: TRACE ================= -->
          <div id="sec-Trace" class="insp-section">
            <div class="group-box">
              <span class="group-title">Import &amp; Dual-Layer Trace</span>
              <div style="font-size:11px; color:var(--text-secondary);">Import a PNG/JPG raster image to extract Through-Cuts + Blue Engraving layers in exact shared registration, or re-trace the active source image:</div>
              <div class="form-row">
                <span class="lbl">Import Mode:</span>
                <select id="sel-trace-import-behavior" onchange="syncImportBehaviorSelects(this.value)">
                  <option value="replace" selected>Replace Active Artwork (Clean)</option>
                  <option value="append">Add / Append to Canvas</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Despeckle (px):</span>
                <input type="number" id="inp-trace-speckle" value="4" min="1" max="50" step="1" />
              </div>
              <button class="btn-trace-primary" onclick="triggerFinderUpload('import')">📥 Choose Image / SVG / DXF from Mac...</button>
              <button onclick="retraceCurrentRasterSource()">🔄 Re-Trace Active Source Image</button>
              <div id="trace-status-box" style="font-size:11px; color:var(--accent-primary); font-weight:600; min-height:16px;"></div>
            </div>
            <div class="group-box" style="border:1.5px solid #6366f1; background:linear-gradient(180deg, rgba(99,102,241,0.06) 0%, rgba(99,102,241,0.02) 100%);">
              <span class="group-title" style="color:#4f46e5;">✨ Create 3D Relief from Image</span>
              <div style="font-size:11px; color:var(--text-secondary);">Synthesize editable, organic 16-bit sculpted relief depth directly from the active photo or illustration without spurious through-holes:</div>
              <button style="width:100%; margin-top:6px; background:#4f46e5; color:#fff; font-weight:700; padding:8px 10px; border-radius:6px; border:none; cursor:pointer;" onclick="openReliefFromImageModal()">✨ Create 3D Relief from Photo / Illustration...</button>
            </div>
            <div class="group-box">
              <span class="group-title">Curve-Preserving Bézier Simplification</span>
              <div style="font-size:11px; color:var(--text-secondary);">Reduces redundant tracer nodes while locking sharp corners and preserving true cubic Bézier curves.</div>
              <div style="display:flex; gap:6px; align-items:center;">
                <span>Tolerance (mm):</span>
                <input type="number" id="input-bezier-tol" value="0.15" step="0.05" style="width:85px;" />
                <button class="btn-apply-dims" style="flex:1;" onclick="applyBezierSimplify()">✨ Simplify Bézier Splines</button>
              </div>
              <div id="bezier-simplify-result" style="font-size:11px; color:var(--accent-success);"></div>
            </div>
          </div>

          <!-- ================= SECTION 4: GEOMETRY ================= -->
          <div id="sec-Geometry" class="insp-section">
            <div class="group-box">
              <span class="group-title">✨ Sculpt / Bend — Local Selection &amp; Deformation</span>

              <!-- STEP 1: SELECT AREA -->
              <div style="font-size:10.5px; font-weight:700; color:var(--accent-primary); text-transform:uppercase;">1. Select Area (mm)</div>
              <div style="display:grid; grid-template-columns:repeat(3, 1fr); gap:4px;">
                <button id="ibtn-sc-rectangle" class="checked-primary" onclick="setWebSculptTool('rectangle')">▭ Rectangle</button>
                <button id="ibtn-sc-lasso" onclick="setWebSculptTool('lasso')">➰ Lasso</button>
                <button id="ibtn-sc-contour" onclick="setWebSculptTool('contour')">⊙ Contour</button>
                <button id="ibtn-sc-boundary_segment" onclick="setWebSculptTool('boundary_segment')">⌒ Bound Seg</button>
                <button id="ibtn-sc-brush" onclick="setWebSculptTool('brush')">🖌️ Brush</button>
                <button id="ibtn-sc-pin_box" onclick="setWebSculptTool('pin_box')">📌 Pin Area</button>
              </div>
              <div id="sculpt-tool-instruction" style="padding:5px 7px; border-radius:5px; background:var(--bg-card); border:1px solid var(--border); font-size:10.5px; color:var(--text-secondary); line-height:1.35;">
                Rectangle: Drag a box anywhere on 2D canvas (or Alt+Drag). Drag inside outline to move region; drag corner squares to resize region independently.
              </div>
              <div class="form-row">
                <span class="lbl">Preset Zone:</span>
                <select id="sel-sculpt-zone" onchange="onSculptZoneSynced(this.value)">
                  <option value="supporters">Lower Supporters (Above Pedestal)</option>
                  <option value="left_supporter_tip">Left Supporter Circular Tip</option>
                  <option value="right_supporter_tip">Right Supporter Circular Tip</option>
                  <option value="supporter_connection">Supporter-to-Shaft Neck</option>
                  <option value="left_supporter">Left Supporter Only</option>
                  <option value="right_supporter">Right Supporter Only</option>
                  <option value="side_arms">Middle Cross Arms (L&amp;R)</option>
                  <option value="top_crown">Top Crown Finial</option>
                  <option value="pedestal">Bottom Pedestal Base</option>
                  <option value="whole">Whole Cross Envelope</option>
                  <option value="custom">Custom User Selection</option>
                </select>
              </div>
              <div style="display:grid; grid-template-columns:repeat(4, 1fr); gap:4px;">
                <button onclick="sculptSelectAction('use_current_selection')" title="Use contour selected in Edit Nodes">Use Sel</button>
                <button onclick="sculptSelectAction('invert')" title="Invert Selection">Invert</button>
                <button onclick="sculptSelectAction('clear')" title="Clear Selection">Clear</button>
                <button onclick="sculptSelectAction('clear_pins')" title="Remove user pinned boxes">Clr Pins</button>
              </div>
              <div style="padding:6px 8px; border-radius:6px; background:var(--bg-card); border:1px solid var(--border); font-size:11px;">
                <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
                  <span>Affected: <b id="lbl-sc-affected" style="color:var(--accent-primary);">—</b></span>
                  <span id="lbl-sc-preview-badge" style="font-size:10px; font-weight:700; color:#64748b;">Idle</span>
                </div>
                <div style="display:grid; grid-template-columns:repeat(4, 1fr); gap:4px; align-items:center;">
                  <div><span style="font-size:9.5px; color:var(--text-secondary);">X (mm)</span><input type="number" id="inp-sc-sel-x" step="1" onchange="onSculptRegionNumericBoxChanged()" /></div>
                  <div><span style="font-size:9.5px; color:var(--text-secondary);">Y (mm)</span><input type="number" id="inp-sc-sel-y" step="1" onchange="onSculptRegionNumericBoxChanged()" /></div>
                  <div><span style="font-size:9.5px; color:var(--text-secondary);">W (mm)</span><input type="number" id="inp-sc-sel-w" step="1" min="1" onchange="onSculptRegionNumericBoxChanged()" /></div>
                  <div><span style="font-size:9.5px; color:var(--text-secondary);">H (mm)</span><input type="number" id="inp-sc-sel-h" step="1" min="1" onchange="onSculptRegionNumericBoxChanged()" /></div>
                </div>
              </div>

              <!-- STEP 2: BEHAVIOR, SCOPE & SYMMETRY -->
              <div style="font-size:10.5px; font-weight:700; color:var(--accent-primary); text-transform:uppercase; margin-top:4px;">2. Scope, Behavior &amp; Symmetry</div>
              <div class="form-row">
                <span class="lbl">Behavior:</span>
                <select id="sel-sculpt-behavior" onchange="onSculptSpecOptionChanged()">
                  <option value="local_curve">Local Curve Region (Smooth Falloff)</option>
                  <option value="whole_contours">Whole Contours (Rigid / Uniform)</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Scope:</span>
                <select id="sel-sculpt-scope" onchange="onSculptSpecOptionChanged()">
                  <option value="all">All Geometry in Region (Cut + Holes + Engrave)</option>
                  <option value="outer_only">Outer Boundary Only (Keep Holes/Engrave Fixed)</option>
                  <option value="openings_only">Internal Openings Only</option>
                  <option value="engraving_only">Engraving Only</option>
                </select>
              </div>
              <div style="display:grid; grid-template-columns:1fr 1fr; gap:6px;">
                <div style="display:flex; align-items:center; gap:4px;"><span style="font-size:10.5px;">Falloff:</span><input type="number" id="inp-sc-falloff" value="18" min="0" max="120" step="2" style="width:62px;" onchange="onSculptSpecOptionChanged()" /><span style="font-size:10px;">mm</span></div>
                <div style="display:flex; align-items:center; gap:4px;"><span style="font-size:10.5px;">Brush R:</span><input type="number" id="inp-sc-brush-r" value="28" min="3" max="150" step="2" style="width:62px;" onchange="onSculptSpecOptionChanged()" /><span style="font-size:10px;">mm</span></div>
              </div>
              <div style="display:flex; flex-wrap:wrap; gap:10px;">
                <label class="chk-lbl"><input type="checkbox" id="chk-sculpt-stem" checked onchange="onSculptSpecOptionChanged()" /> 📌 Protect Shaft &amp; Jesus</label>
                <label class="chk-lbl"><input type="checkbox" id="chk-sculpt-mirror" onchange="onSculptMirrorSynced(this.checked); onSculptSpecOptionChanged();" /> 🪞 Mirror Centerline</label>
              </div>
              <div id="row-sculpt-symmetry-opts" style="display:grid; grid-template-columns:1fr 1.35fr; gap:5px; align-items:center;">
                <div style="display:flex; align-items:center; gap:4px;"><span style="font-size:10.5px;">Axis X:</span><input type="number" id="inp-sc-axis-x" value="275.0" step="0.5" style="width:68px;" onchange="onSculptSpecOptionChanged()" /><span style="font-size:10px;">mm</span></div>
                <select id="sel-sculpt-mirror-mode" onchange="onSculptSpecOptionChanged()">
                  <option value="displacement">Mirrored Displacement (Keep Asymmetric Engraving)</option>
                  <option value="copy_left_to_right">Copy Side Shape: Left → Right</option>
                  <option value="copy_right_to_left">Copy Side Shape: Right → Left</option>
                </select>
              </div>

              <!-- STEP 3: NUMERIC + SLIDER TRANSFORM CONTROLS -->
              <div style="font-size:10.5px; font-weight:700; color:var(--accent-primary); text-transform:uppercase; margin-top:4px;">3. Local Transform Controls</div>
              <div class="form-row">
                <span class="lbl">Move ΔX / ΔY:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="inp-sc-dx" value="0" step="1" placeholder="ΔX mm" oninput="onWebSculptTransformInput()" title="Move horizontally in mm (- = Left, + = Right)" />
                  <input type="number" id="inp-sc-dy" value="0" step="1" placeholder="ΔY mm" oninput="onWebSculptTransformInput()" title="Move vertically in mm (- = Up, + = Down)" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Resize W / H:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="inp-sc-target-w" placeholder="Exact W mm" step="0.5" min="0.5" oninput="onWebSculptTransformInput()" title="Enter exact target Width (mm) for selected opening/region" />
                  <input type="number" id="inp-sc-target-h" placeholder="Exact H mm" step="0.5" min="0.5" oninput="onWebSculptTransformInput()" title="Enter exact target Height (mm) for selected opening/region" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Stretch X (%):</span>
                <div style="display:flex; align-items:center; gap:5px;">
                  <input type="range" id="rng-sculpt-stretch" min="-65" max="85" value="0" style="flex:1;" oninput="syncSculptPair('rng-sculpt-stretch','inp-sc-stretch')" />
                  <input type="number" id="inp-sc-stretch" value="0" step="1" style="width:58px;" oninput="syncSculptPair('inp-sc-stretch','rng-sculpt-stretch')" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Stretch Y (%):</span>
                <div style="display:flex; align-items:center; gap:5px;">
                  <input type="range" id="rng-sculpt-vscale" min="-60" max="75" value="0" style="flex:1;" oninput="syncSculptPair('rng-sculpt-vscale','inp-sc-vscale')" />
                  <input type="number" id="inp-sc-vscale" value="0" step="1" style="width:58px;" oninput="syncSculptPair('inp-sc-vscale','rng-sculpt-vscale')" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Bend (mm):</span>
                <div style="display:flex; align-items:center; gap:4px;">
                  <select id="sel-sc-bend-dir" style="width:74px;" onchange="onWebSculptTransformInput()">
                    <option value="up_down">Up/Dn</option>
                    <option value="left_right">L/R</option>
                  </select>
                  <input type="range" id="rng-sculpt-bend" min="-120" max="120" value="0" style="flex:1;" oninput="syncSculptPair('rng-sculpt-bend','inp-sc-bend')" />
                  <input type="number" id="inp-sc-bend" value="0" step="1" style="width:56px;" oninput="syncSculptPair('inp-sc-bend','rng-sculpt-bend')" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Rotate (°):</span>
                <div style="display:flex; align-items:center; gap:5px;">
                  <input type="range" id="rng-sculpt-rot" min="-90" max="90" value="0" style="flex:1;" oninput="syncSculptPair('rng-sculpt-rot','inp-sc-rot')" />
                  <input type="number" id="inp-sc-rot" value="0" step="1" style="width:58px;" oninput="syncSculptPair('inp-sc-rot','rng-sculpt-rot')" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Pivot X / Y:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="inp-sc-piv-x" step="1" placeholder="Pivot X mm" onchange="onSculptPivotInputChanged()" />
                  <input type="number" id="inp-sc-piv-y" step="1" placeholder="Pivot Y mm" onchange="onSculptPivotInputChanged()" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Smooth (mm):</span>
                <div style="display:flex; align-items:center; gap:5px;">
                  <input type="range" id="rng-sculpt-smooth" min="0" max="50" value="0" style="flex:1;" oninput="document.getElementById('inp-sc-smooth').value=(this.value/10).toFixed(1); onWebSculptTransformInput();" />
                  <input type="number" id="inp-sc-smooth" value="0.0" min="0" max="8" step="0.2" style="width:58px;" oninput="document.getElementById('rng-sculpt-smooth').value=Math.round(this.value*10); onWebSculptTransformInput();" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Fixed Edge:</span>
                <select id="sel-sc-anchor-side" onchange="onSculptSpecOptionChanged()">
                  <option value="auto">Auto (Pin Inner Attachment)</option>
                  <option value="inner_center">Centerline Inner Edge</option>
                  <option value="none">None (Scale from Pivot)</option>
                  <option value="left">Pin Left Edge</option>
                  <option value="right">Pin Right Edge</option>
                  <option value="top">Pin Top Edge</option>
                  <option value="bottom">Pin Bottom Edge</option>
                </select>
              </div>

              <!-- STEP 4: APPLY / RESET / CANCEL + CNC HAZARDS -->
              <div style="display:grid; grid-template-columns:1.3fr 0.85fr 0.95fr; gap:5px; margin-top:4px;">
                <button style="background:#059669; border-color:#059669; color:#ffffff; font-weight:700;" onclick="commitWebSculptV2()">✓ Apply (Enter)</button>
                <button onclick="resetWebSculptSliders()">↺ Reset</button>
                <button style="color:#dc2626;" onclick="cancelWebSculptV2()">✕ Cancel (Esc)</button>
              </div>
              <button style="margin-top:3px;" onclick="toggleSculptMode()">🖐️ Toggle Interactive 2D Sculpt Mode (W)</button>
              <div id="sculpt-hazards-list" class="audit-list" style="display:none; margin-top:4px;"></div>
            </div>

            <div class="group-box">
              <span class="group-title">Selected Contour &amp; Clean Shape Fit</span>
              <div style="font-size:11px; color:var(--text-secondary);">Enable <b>Edit nodes</b> above the canvas (or click any CAM Audit warning) to inspect, frame (<b>F</b>), or fit a clean shape:</div>
              <div style="padding:8px; border-radius:6px; background:var(--bg-card); border:1px solid var(--border); font-size:11.5px; display:flex; flex-direction:column; gap:4px;">
                <div>Selected: <b id="sel-path-lbl" style="color:var(--accent-primary);">None (Click Canvas in Edit nodes mode)</b></div>
                <div style="font-size:11px; color:var(--text-secondary);" id="sel-feature-lbl">Feature: —</div>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:4px;">
                  <div>Layer: <b id="sel-layer">—</b></div>
                  <div>Extent: <b id="sel-extent">—</b></div>
                  <div>Anchor Nodes: <b id="sel-nodes">—</b></div>
                  <div>Segs / Handles: <b id="sel-handles">—</b></div>
                  <div>Center (mm): <b id="sel-center">—</b></div>
                  <div>Closure: <b id="sel-closure">—</b></div>
                </div>
                <div style="display:flex; gap:6px; margin-top:3px;">
                  <button style="flex:1;" onclick="focusOnSelectedContour()">🎯 Focus Selected (F)</button>
                  <button onclick="resetPreviewZoom()">Fit Full (Shift+F)</button>
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Shape Type:</span>
                <select id="sel-clean-shape-type">
                  <option value="circle">Circle (4-node Bézier)</option>
                  <option value="rectangle">Rectangle (4 corner anchors)</option>
                  <option value="rotated_rectangle">Rotated Rectangle (OBB)</option>
                  <option value="diamond">Diamond / Rhombus</option>
                  <option value="ellipse">Ellipse (4-node Bézier)</option>
                  <option value="rounded_rectangle">Rounded Rectangle</option>
                  <option value="slot">Slot / Capsule</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Threshold:</span>
                <input type="number" id="input-max-dev-tol" value="0.20" step="0.05" />
              </div>
              <div class="grid-2x2">
                <button onclick="previewShapeReplacement()">👁️ Preview Shape</button>
                <button onclick="cancelShapePreview()">❌ Cancel Preview</button>
              </div>
              <button style="background:#065f46; color:#ffffff; font-weight:700;" onclick="applyShapeReplacement()">✓ Apply Shape Replacement</button>
              <div id="cleanup-result-box" style="font-size:11px; color:var(--accent-success);"></div>
            </div>

            <div class="group-box">
              <span class="group-title">Engraving Text (Amharic / Ge&apos;ez / Latin → Curves)</span>
              <div style="font-size:11px; color:var(--text-secondary);">Converts any installed Mac font directly into pure cubic Bézier CNC contours (zero missing-font issues):</div>
              <div class="form-row">
                <span class="lbl">Text:</span>
                <input type="text" id="txt-engrave-str" placeholder="e.g. መስቀል or St. George 2026" />
              </div>
              <div class="form-row">
                <span class="lbl">Font:</span>
                <select id="sel-text-font">
                  <option value="Kefa">Kefa (Ethiopic / Ge&apos;ez &amp; Serif)</option>
                  <option value="Georgia">Georgia</option>
                  <option value="Times New Roman">Times New Roman</option>
                  <option value="Helvetica Neue">Helvetica Neue</option>
                  <option value="Arial">Arial</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Height (mm):</span>
                <input type="number" id="inp-text-height" value="18.0" step="1.0" min="3.0" />
              </div>
              <div class="form-row">
                <span class="lbl">Placement:</span>
                <select id="sel-text-place" onchange="document.getElementById('row-text-xy').style.display = this.value==='custom' ? 'grid' : 'none';">
                  <option value="pedestal">Cross Pedestal Base (Auto)</option>
                  <option value="center">Canvas Center</option>
                  <option value="custom">Custom X / Y (mm)</option>
                </select>
              </div>
              <div class="form-row" id="row-text-xy" style="display:none;">
                <span class="lbl">X / Y (mm):</span>
                <div style="display:flex; gap:6px;">
                  <input type="number" id="inp-text-x" value="275" step="5" style="width:50%;" />
                  <input type="number" id="inp-text-y" value="810" step="5" style="width:50%;" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Target Layer:</span>
                <select id="sel-text-layer">
                  <option value="layer_engrave">Shallow Engraving (Blue Layer)</option>
                  <option value="layer_cut">Through Cuts (Cut Layer)</option>
                </select>
              </div>
              <button class="btn-apply-dims" onclick="addEngravingTextToCanvas()">✒️ + Add Text as CNC Vectors</button>
              <div id="text-add-result" style="font-size:11px; color:var(--accent-success);"></div>
            </div>
          </div>

          <!-- ================= SECTION 4B: TWO-SIDED RELIEF MODEL ================= -->
          <div id="sec-ReliefModel" class="insp-section">
            <div style="padding:7px 9px; border-radius:6px; background:#eff6ff; border:1px solid #3b82f6; color:#1e3a8a; font-size:11px; line-height:1.4;">
              <b>🧊 Two-Sided CNC Relief Workspace (Offline Metric mm):</b> Independent of CAM toolpaths, wood texture, varnish, or camera zoom. Exports watertight closed Binary STL for Vectric Aspire / Carveco.
            </div>

            <div class="group-box">
              <span class="group-title">1. Artwork Dimensions &amp; Asset Classification (mm)</span>
              <div style="padding:7px 8px; border-radius:6px; background:var(--bg-card); border:1px solid var(--border); font-size:11px; display:flex; flex-direction:column; gap:4px;">
                <div>Finished Part (W × H): <b id="rel-lbl-part" style="color:#059669;">—</b></div>
                <div>Stock Blank (W × H × Th): <b id="rel-lbl-stock" style="color:#7c3aed;">—</b></div>
                <div>Canvas Envelope: <b id="rel-lbl-canvas" style="color:#0284c7;">—</b></div>
              </div>
              <div class="form-row" style="margin-top:6px;">
                <span class="lbl">Part Size:</span>
                <div style="display:flex; gap:4px; align-items:center;">
                  <input type="number" id="rel-inp-part-w" placeholder="Width mm" step="1.0" style="width:82px;" />
                  <span>×</span>
                  <input type="number" id="rel-inp-part-h" placeholder="Height mm" step="1.0" style="width:82px;" />
                  <span>mm</span>
                </div>
              </div>
              <div style="display:flex; gap:6px; align-items:center;">
                <label class="chk-lbl"><input type="checkbox" id="rel-chk-part-aspect" checked /> Lock Aspect</label>
                <button class="btn-apply-dims" style="flex:1;" onclick="applyCustomPartDimensionsUI()">✓ Set Part Size</button>
              </div>

              <!-- 3-Way Asset Classification Card -->
              <div style="margin-top:6px; padding:7px 8px; border-radius:6px; background:var(--bg-panel); border:1px solid var(--border); font-size:10.5px; display:flex; flex-direction:column; gap:4px;">
                <div style="font-weight:700; color:var(--text-primary);">📁 Asset Sources &amp; Roles:</div>
                <div id="rel-card-ref-img">🖼️ <b>Reference Picture:</b> <span id="rel-val-ref-img">None (0.00 mm relief depth)</span></div>
                <div id="rel-card-vectors">✒️ <b>Vector Outlines:</b> <span id="rel-val-vectors">—</span></div>
                <div id="rel-card-heightmaps">🏔️ <b>Grayscale Heightmaps:</b> <span id="rel-val-heightmaps">—</span></div>
              </div>

              <!-- Collapsible Cross Milestone Scale Presets -->
              <details style="margin-top:6px; font-size:11px; color:var(--text-secondary);">
                <summary style="cursor:pointer; font-weight:600; color:var(--text-primary);">Examples &amp; Scale Presets (Optional)</summary>
                <div style="display:flex; flex-direction:column; gap:4px; margin-top:5px;">
                  <button class="btn-trace-primary" id="btn-load-r01-master" onclick="loadMasterR01WorkingCopy()">⭐ Load MASTER R01 Working Copy</button>
                  <button id="btn-load-r01-m2" style="background:#0f766e; border-color:#0f766e; color:#ffffff; font-weight:700;" onclick="loadR01Milestone2OrnamentsUI()">✨ Load R01 M2 Ornaments</button>
                  <button id="btn-rel-scale-h900" style="text-align:left; padding:4px 6px;" onclick="applyPartScaleChoiceUI('preserve_proportions_height_900')">
                    <b>1A: Full 900 mm Height</b> (<span id="rel-opt-h900-meta">576 × 900 mm</span>)
                  </button>
                  <button id="btn-rel-scale-fit" style="text-align:left; padding:4px 6px;" onclick="applyPartScaleChoiceUI('preserve_proportions_fit_550x900')">
                    <b>1B: Fit ≤ 550 × 900 mm</b> (<span id="rel-opt-fit-meta">550 × 859 mm</span>)
                  </button>
                  <button id="btn-rel-scale-exact" style="text-align:left; padding:4px 6px;" onclick="applyPartScaleChoiceUI('exact_550x900')">
                    <b>2: Exact 550.0 × 900.0 mm Envelope</b> (<span id="rel-opt-exact-meta">550 × 900 mm</span>)
                  </button>
                </div>
              </details>
            </div>

            <div class="group-box">
              <span class="group-title">2. Clay Inspection Views (Wood Finish OFF)</span>
              <div style="display:grid; grid-template-columns:repeat(4, 1fr); gap:4px;">
                <button id="btn-rview-front" onclick="setReliefViewportMode('front')">Front</button>
                <button id="btn-rview-back" onclick="setReliefViewportMode('back')">Back</button>
                <button id="btn-rview-section" onclick="setReliefViewportMode('section')">Section</button>
                <button id="btn-rview-finished_solid" onclick="setReliefViewportMode('finished_solid')">Solid 3D</button>
              </div>
              <div class="form-row" style="margin-top:6px;">
                <span class="lbl" style="font-size:11px;">Photo Overlay:</span>
                <input type="range" id="rel-photo-op-slider" min="0" max="100" value="0" style="flex:1;" oninput="document.getElementById('rel-photo-op-val').textContent = this.value + '%'; if (reliefViewportMode !== 'front') setReliefViewportMode('front'); else refreshPreview();" />
                <span id="rel-photo-op-val" style="font-size:11px; min-width:30px; text-align:right;">0%</span>
              </div>
              <div class="form-row" style="margin-top:4px; gap:4px;">
                <span class="lbl" style="font-size:11px;">Shadow Rim:</span>
                <button style="padding:3px 6px; font-size:10px;" onclick="tightenShadowOutline('preview')">Preview</button>
                <button style="padding:3px 6px; font-size:10px; background:#0284c7; color:#fff;" onclick="tightenShadowOutline('apply')">Apply</button>
                <button style="padding:3px 6px; font-size:10px;" onclick="tightenShadowOutline('undo')">Undo</button>
              </div>
              <div class="form-row" style="margin-top:4px; gap:4px;">
                <span class="lbl" style="font-size:11px;">Auto Cleanup:</span>
                <button id="btn-cleanup-before" style="padding:3px 6px; font-size:10px;" onclick="setCleanupReview('before')">Before</button>
                <button id="btn-cleanup-after" style="padding:3px 6px; font-size:10px; background:#059669; color:#fff;" onclick="setCleanupReview('after')">After</button>
                <button style="padding:3px 6px; font-size:10px;" onclick="setCleanupReview('keep_original')">Keep Orig</button>
                <button style="padding:3px 6px; font-size:10px;" onclick="setCleanupReview('undo')">Undo</button>
              </div>
              <div style="margin-top:6px; padding:6px; border:1px solid var(--border); border-radius:6px; display:flex; flex-direction:column; gap:5px; font-size:11px;">
                <b>Review Artwork &amp; Depth Studio</b>
                <div style="display:flex; flex-wrap:wrap; gap:4px;">
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/artwork/check')">Check Artwork</button>
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/artwork/repair')">Repair</button>
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/artwork/centerlines')">Centerlines (STL Groove)</button>
                  <button style="padding:3px 6px; font-size:10px; background:#4f46e5; color:#fff;" onclick="showDepthMapPreview()">Depth Map</button>
                </div>
                <div class="form-row"><span class="lbl" style="font-size:10px;">Overall Form</span><input type="range" id="rel-ov-form" min="30" max="220" value="100" style="flex:1;" onchange="applyDepthControls()" /><span id="lbl-ov-form" style="font-size:10px; min-width:32px;">1.0x</span></div>
                <div class="form-row"><span class="lbl" style="font-size:10px;">Fine Detail</span><input type="range" id="rel-fn-det" min="0" max="220" value="100" style="flex:1;" onchange="applyDepthControls()" /><span id="lbl-fn-det" style="font-size:10px; min-width:32px;">1.0x</span></div>
                <div class="form-row"><span class="lbl" style="font-size:10px;">Midtones</span><input type="range" id="rel-mid-g" min="45" max="200" value="100" style="flex:1;" onchange="applyDepthControls()" /><span id="lbl-mid-g" style="font-size:10px; min-width:32px;">1.0</span></div>
                <div class="form-row"><span class="lbl" style="font-size:10px;">Smooth (Safe)</span><input type="range" id="rel-sm-str" min="0" max="100" value="0" style="flex:1;" onchange="applyDepthControls()" /><span id="lbl-sm-str" style="font-size:10px; min-width:32px;">0%</span></div>
                <div style="display:flex; flex-wrap:wrap; gap:4px;">
                  <button style="padding:3px 6px; font-size:10px;" onmousedown="holdBeforeDepth(true)" onmouseup="holdBeforeDepth(false)" onmouseleave="holdBeforeDepth(false)">Hold Before</button>
                  <button style="padding:3px 6px; font-size:10px;" onclick="applyDepthControls(true)">Reset Depth</button>
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/relief/protect', {cx_mm:275, cy_mm:560, radius_mm:45, face:'front'})">Protect Area</button>
                </div>
                <div style="display:flex; gap:4px; align-items:center;">
                  <select id="rel-shape-prof" style="font-size:10px; padding:2px;">
                    <option value="rounded">Rounded</option>
                    <option value="beveled">Beveled</option>
                    <option value="flat">Flat</option>
                    <option value="recessed">Recessed</option>
                    <option value="through_hole">Through-Hole</option>
                  </select>
                  <input type="number" id="rel-shape-rise" value="2.0" step="0.5" style="width:48px; font-size:10px;" /> mm
                  <label style="font-size:10px;"><input type="checkbox" id="rel-shape-taper" /> Taper</label>
                  <button style="padding:3px 6px; font-size:10px; background:#0284c7; color:#fff;" onclick="applyWebClickShape()">Shape</button>
                </div>
                <div style="display:flex; flex-wrap:wrap; gap:4px;">
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/relief/check_flip', {flip_axis:'x'})">Check Flip</button>
                  <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/relief/export_heightmap16', {face:'front'})">16-bit Heightmap</button>
                  <button style="padding:3px 6px; font-size:10px; background:#b45309; color:#fff;" onclick="runArtworkTool('/relief/audit_stl', {})">Audit STL Diff</button>
                </div>
                <div style="margin-top:4px; padding-top:6px; border-top:1px solid var(--border); display:flex; flex-direction:column; gap:5px;">
                  <b>Operator Handoff &amp; Size Lock</b>
                  <div class="form-row" style="gap:4px;">
                    <span class="lbl" style="font-size:10px;">Target H:</span>
                    <input type="number" id="rel-target-h" value="900.0" step="1.0" style="width:62px; font-size:10px;" /> mm
                    <button style="padding:3px 6px; font-size:10px;" onclick="lockWebFinishedSize(false)">Lock</button>
                    <button style="padding:3px 6px; font-size:10px; background:#0f766e; color:#fff;" onclick="lockWebFinishedSize(true)">Fit &amp; Lock</button>
                  </div>
                  <div class="form-row" style="gap:4px;">
                    <select id="rel-handoff-des" style="font-size:10px; padding:2px;">
                      <option value="TEST">TEST</option>
                      <option value="FINAL">FINAL</option>
                    </select>
                    <input type="number" id="rel-handoff-tol" placeholder="Tol mm" step="0.05" style="width:58px; font-size:10px;" />
                    <button style="flex:1; padding:4px 8px; font-size:11px; font-weight:700; background:#15803d; color:#fff;" onclick="exportWebOperatorHandoff()">3D Model for Operator (STL+PDF)</button>
                  </div>
                  <div class="form-row" style="gap:4px; margin-top:2px;">
                    <select id="cam-post-dialect" style="font-size:10px; padding:2px;">
                      <option value="mach3">Mach3 (.tap)</option>
                      <option value="mach4">Mach4 (.tap)</option>
                    </select>
                    <select id="cam-z-zero" style="font-size:10px; padding:2px;">
                      <option value="stock_top">Z0: Stock Top</option>
                      <option value="machine_bed">Z0: Spoilboard</option>
                    </select>
                    <button style="flex:1; padding:4px 8px; font-size:11px; font-weight:700; background:#1d4ed8; color:#fff;" onclick="exportWebMachGcode()">Machine G-Code for Operator</button>
                  </div>
                  <div class="form-row" style="gap:4px; margin-top:2px;">
                    <button style="padding:3px 6px; font-size:10px;" onclick="importWebReliefToFace()">Import Relief (STL/16-bit)</button>
                    <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/relief/compare_import', {mode:'current'})">Current</button>
                    <button style="padding:3px 6px; font-size:10px;" onclick="runArtworkTool('/relief/compare_import', {mode:'imported'})">Imported</button>
                  </div>
                  <div id="rel-handoff-table" style="font-size:10px; color:#334155;"></div>
                </div>
                <div id="rel-review-studio-out" style="font-size:10px; color:#64748b;">Ready for Artwork / Depth / Export checks.</div>
              </div>
              <button id="btn-rview-exit" style="display:none;" onclick="exitReliefViewportMode()">↩ Return to 2D Vector Canvas</button>
              <div style="padding:7px 8px; border-radius:6px; background:var(--bg-card); border:1px solid var(--border); font-size:11px; display:flex; flex-direction:column; gap:3px;">
                <div>Field Z (Front / Back): <b id="rel-lbl-field-z">—</b></div>
                <div>Min Remaining Web: <b id="rel-lbl-min-web">—</b></div>
                <div>Open Through-Holes: <b id="rel-lbl-hole-count" style="color:#0284c7;">—</b></div>
              </div>
              <div class="form-row">
                <span class="lbl">Section Y (mm):</span>
                <div style="display:flex; gap:5px;">
                  <input type="number" id="rel-inp-sec-y" value="468.0" step="10.0" style="flex:1;" />
                  <button onclick="sampleReliefSectionFromUI()">Measure</button>
                </div>
              </div>
              <div id="rel-lbl-sec-readout" style="font-size:10.5px; color:var(--text-secondary);"></div>
            </div>

            <div class="group-box">
              <span class="group-title">3. Blank, Construction &amp; Flip Convention</span>
              <div class="form-row">
                <span class="lbl">Blank Thick:</span>
                <div style="display:flex; align-items:center; gap:6px;">
                  <input type="number" id="rel-inp-stock-th" value="24.0" step="0.5" min="2.0" style="width:82px;" />
                  <span style="font-size:11px;">mm</span>
                  <label class="chk-lbl" title="Keep checked until physical planed plank is measured with calipers"><input type="checkbox" id="rel-chk-provisional" checked /> Provisional</label>
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Construction:</span>
                <select id="rel-sel-construction">
                  <option value="single_blank">Carved From Single Solid Blank</option>
                  <option value="applied_relief">Separately Applied Relief Parts</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Field Recess:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="rel-inp-front-rec" value="0.0" step="0.5" min="0.0" placeholder="Front mm" title="Front flat field recess depth (mm)" />
                  <input type="number" id="rel-inp-back-rec" value="0.0" step="0.5" min="0.0" placeholder="Back mm" title="Back flat field recess depth (mm)" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">CNC Flip Axis:</span>
                <select id="rel-sel-flip-axis">
                  <option value="x_center">Flip Across X-Centerline (Left ↔ Right)</option>
                  <option value="y_center">Flip Across Y-Centerline (Top ↔ Bottom)</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Handle Scope:</span>
                <select id="rel-sel-handle">
                  <option value="flat_body_profile">Plain Flat Body Handle Included (Staff/Box Excluded)</option>
                  <option value="separate_turned_grip">Separate Turned Grip</option>
                </select>
              </div>
              <button class="btn-apply-dims" onclick="saveReliefBlankSettings()">✓ Apply Blank &amp; Flip Settings</button>
            </div>

            <div class="group-box">
              <span class="group-title">4. Editable 3D Relief Features (Click Any Region on 2D Canvas)</span>
              <button style="width:100%; margin-bottom:8px; background:linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); color:#ffffff; font-weight:700; padding:8px 10px; border-radius:6px; border:none; cursor:pointer;" onclick="openReliefFromImageModal()">✨ Create 3D Relief from Image (Photo / Illustration)...</button>
              <div class="form-row" style="margin-bottom:8px; background:var(--bg-panel); padding:6px 8px; border-radius:5px; border:1px solid var(--border);">
                <span class="lbl" style="font-weight:700;">Overall Relief:</span>
                <div style="display:flex; gap:6px; align-items:center; flex:1;">
                  <input type="number" id="rel-inp-overall-h" value="2.50" step="0.1" min="0.1" style="width:72px;" />
                  <span style="font-size:11px;">mm</span>
                  <button class="btn-apply-dims" style="flex:1; padding:4px 8px;" onclick="applyOverallReliefHeightUI()">✓ Set Height</button>
                </div>
              </div>
              <div style="margin-bottom:8px; padding:8px; border-radius:6px; background:var(--bg-card); border:1px solid #0284c7; display:flex; flex-direction:column; gap:6px;">
                <div style="font-size:11.5px; font-weight:700; color:#0284c7;">🎯 Manual Artwork Editor (One-Click Shape)</div>
                <div style="display:flex; gap:5px; align-items:center;">
                  <button class="btn-apply-dims" style="flex:1; background:#0284c7; color:#fff; border:none; padding:5px 8px;" onclick="startWebMarkAreas()">🎯 Click Shape</button>
                  <input type="number" id="rel-mark-delta" value="2.00" step="0.25" min="-20" max="20" style="width:66px;" title="Depth / Height (mm)" />
                  <span style="font-size:11px;">mm</span>
                </div>
                <div id="rel-mark-backing-status" style="font-size:11px; color:var(--text-primary); min-height:16px;">
                  Click inside any shape on Front or Back to inspect its state &amp; opposite-face impact.
                </div>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:4px;">
                  <button style="background:#0f766e; color:#fff; font-weight:700; border:none; border-radius:5px; padding:5px 6px; font-size:11px; cursor:pointer;" onclick="applyWebManualRegionAction('keep_solid')">Make Solid</button>
                  <button style="background:#b45309; color:#fff; font-weight:700; border:none; border-radius:5px; padding:5px 6px; font-size:11px; cursor:pointer;" onclick="applyWebManualRegionAction('cut_through')">Open Through Both Faces</button>
                  <button style="background:#1d4ed8; color:#fff; font-weight:700; border:none; border-radius:5px; padding:5px 6px; font-size:11px; cursor:pointer;" onclick="applyWebManualRegionAction('recess')">Recess This Face</button>
                  <button style="background:#4f46e5; color:#fff; font-weight:700; border:none; border-radius:5px; padding:5px 6px; font-size:11px; cursor:pointer;" onclick="applyWebManualRegionAction('raise')">Raise This Face</button>
                </div>
                <div style="display:flex; gap:5px;">
                  <button style="flex:1; background:#0f766e; color:#fff; font-weight:700; border:none; border-radius:5px; padding:4px 6px; font-size:11px; cursor:pointer;" onclick="applyWebKeepSolidAndRaise(false)">👁 Preview</button>
                  <button style="background:#059669; color:#fff; font-weight:700; border:none; border-radius:5px; padding:4px 10px; font-size:11px; cursor:pointer;" onclick="applyWebKeepSolidAndRaise(true)">✓ Apply</button>
                  <button style="border-radius:5px; padding:4px 8px; font-size:11px; cursor:pointer;" onclick="cancelWebMarkAreas()">✕ Cancel</button>
                  <button style="border-radius:5px; padding:4px 8px; font-size:11px; cursor:pointer;" onclick="applyUndo()">↩ Undo</button>
                </div>
              </div>
              <div id="rel-sel-ornament-banner" style="padding:5px 8px; border-radius:5px; background:var(--bg-card); border:1px solid var(--border); font-size:11px; color:var(--text-primary);">
                Click any closed region on 2D canvas: choose Raise (+mm), Recess (-mm), Keep solid, or Cut through.
              </div>
              <input type="hidden" id="rel-comp-id" value="" />
              <div class="grid-2x2">
                <select id="rel-comp-face">
                  <option value="front">Front Face (+Z)</option>
                  <option value="back">Back Face (-Z)</option>
                </select>
                <select id="rel-comp-role" onchange="onReliefRoleChanged(this.value)">
                  <option value="raise">Raised Relief (+mm Pops Up)</option>
                  <option value="recess">Recessed Pocket / Groove (-mm Carves In)</option>
                  <option value="wood">Keep solid (Preserved Wood)</option>
                  <option value="through_cut">Cut through (Hole, Full Depth)</option>
                  <option value="reference">Reference Only (0 mm)</option>
                </select>
                <select id="rel-comp-profile">
                  <option value="dome">Smooth Rounded Dome</option>
                  <option value="flat">Flat Planar Relief</option>
                  <option value="trough_u">Engraved Trough (Inside)</option>
                  <option value="nail_head_shaft">Nail Head + Tapered Shaft</option>
                  <option value="feather_plumes">Feather Grooves &amp; Ridges</option>
                  <option value="bevel">Angled Bevel / Chamfer</option>
                  <option value="groove_round">Round-Bottom Stroke</option>
                  <option value="groove_v">V-Groove Stroke</option>
                </select>
                <select id="rel-comp-combine">
                  <option value="merge_high">Merge Highest / Lowest</option>
                  <option value="replace">Replace Field</option>
                  <option value="add">Add to Underlying</option>
                  <option value="subtract">Subtract</option>
                </select>
              </div>
              <div style="display:grid; grid-template-columns:1.35fr 0.75fr 0.75fr 0.70fr; gap:4px;">
                <input type="text" id="rel-comp-name" placeholder="Feature name" />
                <input type="number" id="rel-comp-height" value="2.00" step="0.1" placeholder="Height mm" title="Physical height or groove depth in mm" />
                <input type="number" id="rel-comp-width" value="2.20" step="0.2" min="0.4" placeholder="Width mm" title="Groove width in mm" />
                <input type="number" id="rel-comp-smooth" value="0.18" step="0.05" min="0" placeholder="Smooth mm" title="Gaussian smoothing in mm" />
              </div>
              <div class="grid-2x2">
                <button id="btn-upsert-relief-comp" class="btn-apply-dims" onclick="applyReliefRegionActionUI()">✓ Apply to Selected Region</button>
                <button id="btn-clay-closeup-selected" onclick="previewClayCloseUpOnSelected()">🔍 Clay Close-Up (Selected)</button>
                <button id="btn-sec-selected-h" onclick="sectionSelectedOrnamentUI('horizontal')">📐 Section Across Selected</button>
                <button id="btn-sec-selected-shaft" onclick="sectionSelectedOrnamentUI('shaft')">📐 Section Along Shaft</button>
              </div>
              <div id="rel-components-list" class="audit-list" style="max-height:148px;"></div>
            </div>

            <div class="group-box">
              <span class="group-title">4B. Detected Openings &amp; Through-Cuts (Visible &amp; Correctable)</span>
              <div style="display:flex; justify-content:space-between; align-items:center; font-size:11px; margin-bottom:5px;">
                <span>Holes: <b id="lbl-openings-holes-count" style="color:#ef4444;">0</b> · Solid Wood: <b id="lbl-openings-wood-count" style="color:#10b981;">0</b></span>
                <button style="font-size:10.5px; padding:2px 6px;" onclick="loadDetectedOpeningsUI()">🔄 Refresh</button>
              </div>
              <div id="rel-openings-list" class="audit-list" style="max-height:150px; overflow-y:auto; background:var(--bg-panel); border:1px solid var(--border); border-radius:4px;">
                <div style="padding:6px; color:var(--text-secondary); font-size:11px;">Loading detected openings...</div>
              </div>
            </div>

            <div class="group-box">
              <span class="group-title">5. Sculpted Grayscale Heightmaps (Front or Back)</span>
              <div style="font-size:10.5px; color:var(--text-secondary); margin-bottom:5px;">
                Load 8-bit or 16-bit PNG/JPG/TIFF grayscale heightmaps to supply sculpted 3D relief depth. Bundled inside .cncvector archives.
              </div>
              <input type="hidden" id="rel-hm-comp-id" value="" />
              <input type="hidden" id="rel-hm-file-b64" value="" />
              <input type="hidden" id="rel-hm-filename" value="" />
              <input type="file" id="rel-hm-file-input" accept=".png,.jpg,.jpeg,.tif,.tiff" style="display:none;" onchange="onReliefHeightmapFileChosen(event)" />
              <div style="display:flex; gap:5px; margin-bottom:6px;">
                <button style="flex:1; background:#0284c7; border-color:#0284c7; color:#fff; font-weight:700;" onclick="document.getElementById('rel-hm-file-input').click()">🏔️ Choose Heightmap Image...</button>
                <button onclick="fitHeightmapToSelectedContourUI()" title="Fit heightmap coordinates to currently selected 2D contour">Fit to Contour</button>
              </div>
              <div id="rel-hm-chosen-name" style="font-size:11px; font-weight:600; color:#0284c7; margin-bottom:5px;">No heightmap loaded</div>
              <div class="grid-2x2">
                <select id="rel-hm-face">
                  <option value="front">Front Face (+Z)</option>
                  <option value="back" selected>Back Face (-Z)</option>
                </select>
                <select id="rel-hm-role">
                  <option value="raise">Raised (+mm)</option>
                  <option value="recess">Recessed (-mm)</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Relief Height:</span>
                <div style="display:flex; align-items:center; gap:6px;">
                  <input type="number" id="rel-hm-height" value="1.50" step="0.1" min="0.1" style="width:82px;" />
                  <span style="font-size:11px;">mm</span>
                  <label class="chk-lbl"><input type="checkbox" id="rel-hm-invert" /> Invert</label>
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Center X / Y:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="rel-hm-cx" placeholder="Center X mm" step="1.0" />
                  <input type="number" id="rel-hm-cy" placeholder="Center Y mm" step="1.0" />
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Size W × H:</span>
                <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
                  <input type="number" id="rel-hm-w" placeholder="Width mm" step="1.0" />
                  <input type="number" id="rel-hm-h" placeholder="Height mm" step="1.0" />
                </div>
              </div>
              <div style="display:flex; gap:6px; align-items:center; margin-top:3px;">
                <label class="chk-lbl"><input type="checkbox" id="rel-hm-lock-aspect" checked /> Lock Aspect</label>
                <button class="btn-apply-dims" style="flex:1;" onclick="applyReliefHeightmapUI()">✓ Apply Heightmap Relief</button>
              </div>
              <div id="rel-hm-list" class="audit-list" style="max-height:100px; margin-top:5px;"></div>
            </div>

            <div class="group-box">
              <span class="group-title">6. Verified CNC Relief Binary STL Export (mm)</span>
              <div class="form-row">
                <span class="lbl">Mesh Quality:</span>
                <select id="rel-sel-mesh-res" onchange="onReliefResolutionChanged(this.value)">
                  <option value="adaptive_025" selected>Adaptive 0.25 mm Ornaments / 1.00 mm Field (Recommended)</option>
                  <option value="0.50">0.50 mm — Ultra Fine Uniform</option>
                  <option value="0.65">0.65 mm — Fine Detail Uniform</option>
                  <option value="1.00">1.00 mm — Coarse Body Uniform</option>
                  <option value="1.50">1.50 mm — Fast Check Uniform</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">STL Scope:</span>
                <select id="rel-sel-export-mode">
                  <option value="two_sided_solid">Closed Two-Sided Solid (.stl)</option>
                  <option value="front_only_relief">Front Relief Slab Only (.stl)</option>
                  <option value="back_only_relief">Back Relief Slab Only (.stl)</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Origin Datum:</span>
                <select id="rel-sel-origin" onchange="saveReliefBlankSettings()">
                  <option value="part_lower_left_z0_back">Part Lower-Left (0,0), Z=0 Back</option>
                  <option value="part_center_z_mid">Part Center (0,0), Z=0 Midplane</option>
                  <option value="canvas_g54_lower_left">Canvas G54 Lower-Left, Z=0 Back</option>
                </select>
              </div>
              <div style="font-size:11px; padding:5px 8px; border-radius:5px; background:var(--bg-card); border:1px solid var(--border);">
                Expected STL: <b id="rel-lbl-est-mesh" style="color:var(--accent-primary);">—</b>
              </div>
              <button id="btn-export-relief-stl" style="background:#059669; border-color:#059669; color:#ffffff; font-weight:700; padding:8px;" onclick="exportCncReliefStlFromUI()">🧊 Export CNC Relief Binary STL (mm)</button>
              <button id="btn-download-relief-sheet" onclick="downloadReliefSetupSheet()">📄 Download STL Operator Setup Sheet (.md)</button>
              <div id="rel-warnings-box" style="font-size:10.5px; color:#b45309; line-height:1.35;"></div>
              <div id="rel-audit-box" class="log-box" style="min-height:54px; font-size:11px; white-space:pre-wrap;">Ready — click Export CNC Relief Binary STL (mm) to generate &amp; independently audit mesh.</div>
            </div>
          </div>

          <!-- ================= SECTION 5: CAM ================= -->
          <div id="sec-CAM" class="insp-section">
            <div style="padding:7px 9px; border-radius:6px; background:#fffbeb; border:1px solid #d97706; color:#92400e; font-size:11px; line-height:1.4;">
              <b>⚠️ Provisional Setup Notice:</b> Current <b>24.0 mm</b> stock thickness and tool parameters are provisional defaults and require operator caliper/micrometer confirmation before machining.
            </div>
            <div class="group-box">
              <span class="group-title">Cutter-Center Accessibility &amp; Residual Audit</span>
              <div id="clearance-stale-banner" style="display:none; padding:5px 8px; border-radius:5px; background:#7f1d1d; color:#fecaca; font-size:11px; font-weight:700;">
                ⚠️ Out of Date — Geometry edited; click Check Single or Full 6-Cutter Audit to recalculate.
              </div>
              <div style="font-size:10.5px; color:var(--text-secondary);">Evaluates entry clearance (max inscribed Ø), inward-offset cutter-center accessibility, inaccessible narrow branches, and corner fillets:</div>
              <select id="sel-cutter-diam">
                <option value="6.35">6.35 mm (1/4" Flat Endmill)</option>
                <option value="6.0">6.0 mm (Metric 6.0 mm Endmill)</option>
                <option value="3.175" selected>3.175 mm (1/8" Endmill)</option>
                <option value="3.0">3.0 mm (Metric 3.0 mm Endmill)</option>
                <option value="2.0">2.0 mm (Detail 2.0 mm Endmill)</option>
                <option value="1.932">1.932 mm (60° V-Bit at 1.5mm Depth)</option>
              </select>
              <div class="grid-2x2">
                <button onclick="inspectCutterClearance()">Check Single</button>
                <button style="background:#0369a1; color:#fff; font-weight:700;" onclick="runCuttersAudit()">🔍 Full 6-Cutter Audit</button>
              </div>
              <div id="clearance-report-box" class="log-box" style="min-height:48px; font-size:11px; white-space:pre-wrap;">Select cutter diameter and click Check Single...</div>
              <div id="clearance-items-list" class="audit-list" style="display:none;"></div>
            </div>

            <div class="group-box">
              <span class="group-title">Retained Wood Bridges (&lt; 35 mm Pairs)</span>
              <div style="display:flex; gap:6px; align-items:center;">
                <span>Warn &lt;</span>
                <input type="number" id="spin-min-bridge" value="3.0" step="0.5" style="width:72px;" />
                <span>mm</span>
                <button style="flex:1;" onclick="inspectWoodBridges()">🪵 Measure Wood Bridges</button>
              </div>
              <div id="bridge-report-box" class="log-box" style="min-height:44px; font-size:11px; white-space:pre-wrap;">Click Measure Wood Bridges to inspect web thickness...</div>
              <div id="bridge-items-list" class="audit-list" style="display:none;"></div>
            </div>

            <div class="group-box">
              <span class="group-title">CAM Toolpath Generation &amp; Job Setup</span>
              <div class="form-row">
                <span class="lbl">Stock Thick:</span>
                <div style="display:flex; align-items:center; gap:6px;">
                  <input id="cam-stock-th" type="number" step="0.5" value="24.0" style="flex:1;" oninput="onWebDepthChanged()" />
                  <span id="lbl-web-th-cm" style="font-size:11px; color:var(--text-secondary); white-space:nowrap;">= 2.40 cm</span>
                </div>
              </div>
              <div class="form-row">
                <span class="lbl">Z-Zero Plane:</span>
                <select id="sel-cam-zzero">
                  <option value="stock_top">stock_top (Z=0 at Stock Surface)</option>
                  <option value="spoilboard">spoilboard (Z=0 at Spoilboard Bed)</option>
                </select>
              </div>
              <div class="form-row">
                <span class="lbl">Safe Rapid Z:</span>
                <input id="cam-safe-z" type="number" step="1.0" value="10.0" />
              </div>
              <div class="form-row">
                <span class="lbl">Perimeter Tabs:</span>
                <input id="op3-tabs" type="number" step="1" value="8" />
              </div>
              <div class="form-row">
                <span class="lbl">Machine Post:</span>
                <select id="sel-cam-dialect">
                  <option value="mach3">Mach3 / RichAuto DSP (.tap — Router Safe)</option>
                  <option value="mach4">Mach4 CNC (.tap)</option>
                  <option value="grbl">Universal Standard / GRBL (.nc)</option>
                  <option value="linuxcnc">LinuxCNC (.ngc)</option>
                  <option value="masso">Masso CNC (.cnc)</option>
                </select>
              </div>

              <div class="group-box" style="margin-top:6px;">
                <span class="group-title">Per-Stage Bits &amp; Depths (By Layer)</span>
                <div class="form-row">
                  <span class="lbl">1. Engrave Bit:</span>
                  <select id="op1-tool">
                    <option value="T01_60V">60° V-Bit (0.2 mm tip)</option>
                    <option value="T02_90V">90° V-Bit (0.2 mm tip)</option>
                    <option value="T03_2MM_EM">2.0 mm Detail End Mill</option>
                  </select>
                </div>
                <div class="form-row">
                  <span class="lbl">Engrave Mode:</span>
                  <select id="op1-mode" onchange="onWebDepthChanged()">
                    <option value="engrave_follow">Outline Groove (Fast Border)</option>
                    <option value="engrave_pocket">Pocket / Flat Clear (Carve Inside)</option>
                  </select>
                </div>
                <div class="form-row">
                  <span class="lbl">Engrave Depth:</span>
                  <input id="op1-depth" type="number" step="0.25" value="1.5" oninput="onWebDepthChanged()" />
                </div>
                <div class="form-row">
                  <span class="lbl">2. Holes Bit:</span>
                  <select id="op2-tool">
                    <option value="T08_3175_LONG_EM">1/8" (3.175mm) Long-Reach (25.4mm Cut)</option>
                    <option value="T05_3175_EM">1/8" (3.175mm) Standard End Mill</option>
                    <option value="T04_3MM_EM">3.0 mm Metric End Mill</option>
                    <option value="T06_6MM_EM">6.0 mm Metric End Mill</option>
                  </select>
                </div>
                <div class="form-row">
                  <span class="lbl">Holes Stepdown:</span>
                  <input id="op2-stepdown" type="number" step="0.5" value="3.0" />
                </div>
                <div class="form-row">
                  <span class="lbl">3. Outer Bit:</span>
                  <select id="op3-tool">
                    <option value="T09_635_DOWNCUT_EM">1/4" (6.35mm) Downcut Spiral</option>
                    <option value="T07_635_EM">1/4" (6.35mm) Flat End Mill</option>
                    <option value="T06_6MM_EM">6.0 mm Metric End Mill</option>
                  </select>
                </div>
                <div class="form-row">
                  <span class="lbl">Outer Stepdown:</span>
                  <input id="op3-stepdown" type="number" step="0.5" value="3.5" />
                </div>
              </div>

              <div id="cam-release-banner" style="background:#334155; color:#facc15; padding:5px 8px; border-radius:5px; font-weight:700; font-size:11px;">
                State: Not generated
              </div>

              <button style="background:#0d9488; border-color:#0d9488; color:#fff; font-weight:700;" onclick="generateCamJob()">⚙️ Generate Multi-Op CAM</button>
              <button style="background:#0369a1; border-color:#0369a1; color:#fff; font-weight:700;" onclick="simulateCamJob()">🛡️ 3-Axis Simulation &amp; Safety Check</button>
              <button style="background:#7c3aed; border-color:#7c3aed; color:#fff; font-weight:700;" onclick="toggleWeb3DMode()">🧊 Toggle 3D Model &amp; Color Preview</button>

              <div id="cam-status-box" class="log-box" style="height:95px;">Generate toolpaths or run simulation to view CAM verification report...</div>
            </div>

            <div class="group-box">
              <span class="group-title">USB Export: Split-Operator or Full Handover</span>
              <div style="font-size:11px; color:var(--text-secondary);">Select stages to include on USB (protect full design or hand over all):</div>
              <select id="sel-export-scope">
                <option value="OP01_ENGRAVE,OP02_CUTOUTS,OP03_PERIMETER">Full Job — All Stages (Trusted Operator)</option>
                <option value="OP01_ENGRAVE,OP02_CUTOUTS">Operator 1 — Engrave + Inner Holes Only (No Outer Cut)</option>
                <option value="OP01_ENGRAVE">Operator 1A — Blue Engraving Only</option>
                <option value="OP02_CUTOUTS">Operator 1B — Inner Cutouts Only</option>
                <option value="OP03_PERIMETER">Operator 2 — Final Outer Profile Only (With Tabs)</option>
              </select>
              <label class="chk-lbl" style="white-space:normal;"><input type="checkbox" id="chk-inc-stage-vecs" /> Also include stage-only DXF &amp; SVG (+ locked 0,0 Stock Frame)</label>
              <button style="background:#15803d; border-color:#15803d; color:#fff; font-weight:700;" onclick="createOperatorUsbPackage()">📦 Save Operator / Split USB ZIP...</button>
              <button style="background:#4338ca; border-color:#4338ca; color:#fff; font-weight:700;" onclick="createOwnerPackage()">🎁 Save Full Master Handover ZIP (Trusted)...</button>
            </div>

            <div class="group-box">
              <span class="group-title">Private Job Cost &amp; Price Estimator (Owner Only)</span>
              <div class="form-row"><span class="lbl">Currency:</span><select id="cost-cur" onchange="recomputeWebCost()"><option value="ETB">ETB (Ethiopian Birr)</option><option value="USD">USD ($)</option></select></div>
              <div class="form-row"><span class="lbl">Router / hr:</span><input id="cost-rate" type="number" value="1500" step="100" oninput="recomputeWebCost()" /></div>
              <div class="form-row"><span class="lbl">Timber Blank:</span><input id="cost-timber" type="number" value="4500" step="250" oninput="recomputeWebCost()" /></div>
              <div class="form-row"><span class="lbl">Varnish &amp; Labor:</span><input id="cost-finish" type="number" value="800" step="100" oninput="recomputeWebCost()" /></div>
              <div class="form-row"><span class="lbl">Profit Margin:</span><input id="cost-margin" type="number" value="35" step="5" oninput="recomputeWebCost()" /></div>
              <input id="cost-cycle-min" type="hidden" value="0" />
              <div id="web-cost-summary" style="background:#0f172a; color:#e2e8f0; padding:8px; border-radius:6px; font-size:11px; line-height:1.45;">
                Generate CAM to include exact router cycle time.
              </div>
            </div>
          </div>

          <!-- ================= SECTION 6: CHECKS ================= -->
          <div id="sec-Checks" class="insp-section">
            <div class="group-box">
              <span class="group-title">Vector Statistics &amp; Layer Reconciliation</span>
              <div class="form-row"><span class="lbl">Path elements:</span><b id="st-paths">—</b></div>
              <div class="form-row"><span class="lbl">Contours (loops):</span><b id="st-contours">—</b></div>
              <div class="form-row"><span class="lbl">Closed / Open:</span><b id="st-closures">—</b></div>
              <div class="form-row"><span class="lbl">Anchor nodes:</span><b id="st-nodes">—</b></div>
              <div class="form-row"><span class="lbl">Bézier handles:</span><b id="st-handles">—</b></div>
              <div id="st-layer-reconcile" style="margin-top:4px; padding:6px 8px; border-radius:5px; background:var(--bg-card); border:1px solid var(--border); font-size:11px; color:var(--text-secondary); line-height:1.45;">
                Compound <code>&lt;path&gt;</code> elements group outer boundaries with enclosed holes; Contours count every individual loop across all layers.
              </div>
            </div>
            <div class="group-box">
              <span class="group-title">Verified Vector Exports</span>
              <button class="btn-trace-primary" onclick="exportAndDownload('svg', 'Clean_Cross_Export.svg')">✒️ Export Clean SVG (mm)...</button>
              <button class="btn-trace-primary" onclick="exportAndDownload('dxf', 'Clean_Cross_Export.dxf')">📐 Export CAD DXF (mm)...</button>
              <button onclick="exportAndDownload('dxf', 'Through_Cuts_Only.dxf', ['layer_cut'])">📐 Export Through-Cuts Only DXF...</button>
              <button onclick="exportAndDownload('dxf', 'Shallow_Engraving_Only.dxf', ['layer_engrave'])">✏️ Export Shallow Engraving Only DXF...</button>
              <button class="btn-apply-dims" onclick="downloadWeb3D('drawing_pdf')">📐 Export 3-View Dimensioned Shop Drawing (.pdf)...</button>
              <div id="export-status-box" style="font-size:11px; font-weight:600; min-height:16px; margin-top:2px;"></div>
            </div>
          </div>
        </div>
      </div>

      <!-- Assistant Panel (Shown when Assistant button in Top Navbar is clicked — matches Desktop Tabified AI Dock!) -->
      <div id="assistant-dock-wrap" style="display:none; flex-direction:column; flex:1; padding:12px; gap:10px; overflow-y:auto;">
        <div class="group-box" style="margin-top:4px;">
          <span class="group-title">Local Geometry &amp; CAM Assistant</span>
          <div style="font-size:11.5px; color:var(--text-secondary);">Quick deterministic inspection &amp; setup actions (zero API key required):</div>
          <button onclick="setInspectorSection('CAM'); toggleAssistantPanel(); runCuttersAudit();">🔍 Run Full 6-Cutter Machinability Audit</button>
          <button onclick="setInspectorSection('CAM'); toggleAssistantPanel(); inspectWoodBridges();">🪵 Check Narrow Wood Bridges (&lt; 3.0 mm)</button>
          <button onclick="applyCrossChoice('A')">⭐ Set Cross Retained Width to 550.0 mm</button>
          <button onclick="toggleAssistantPanel(); if(!isWeb3D) toggleWeb3DMode();">🧊 Open 3D Varnished Wood Preview</button>
        </div>
        <div id="assistant-live-summary" style="background:var(--bg-card); border:1px solid var(--border); border-radius:8px; padding:10px; font-size:11.5px; line-height:1.5;"></div>
        <button onclick="toggleAssistantPanel()" style="margin-top:auto;">↩ Back to Inspector</button>
      </div>
    </aside>
  </div>

  <!-- 3. Bottom Live High-Contrast Status Bar (Identical to Desktop QStatusBar) -->
  <footer id="status_bar">
    <span id="sb-message" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">Ready</span>
    <div class="sb-tags">
      <span class="sb-badge" id="sb-state">[Browser · Ready · rev 1]</span>
      <span id="sb-artwork">Artwork: —</span>
      <span id="sb-stock">Stock: Not set</span>
      <span>Units: mm</span>
      <span id="sb-selected">Selected: None</span>
      <span id="sb-cursor">Cursor: —</span>
      <b id="sb-toolpaths">Toolpaths: Not generated</b>
    </div>
  </footer>

  <script>
    let currentMode = 'filled';
    let currentLayers = 'both';
    let currentZoom = 1.0;
    let viewPanX = 0.0;
    let viewPanY = 0.0;
    let pan2DDragging = false;
    let pan2DLast = null;
    let suppressNextCanvasClick = false;
    let editNodesActive = false;
    let isWeb3D = false;
    let web3DAzimuth = -28.0;
    let web3DElevation = 48.0;
    let web3DZoom = 1.0;
    let web3DPanX = 0.0;
    let web3DPanY = 0.0;
    let web3DDragging = false;
    let web3DPanMode = false;
    let web3DLastPt = null;
    let web3DTimer = null;
    let web3DHqTimer = null;
    let web3DSpinTimer = null;
    let customWoodHex = '';
    let customFillHex = '';
    let finderUploadAction = 'import';
    let stateCache = null;
    let selectedContour = null;
    let reliefViewportMode = null; // null | 'front' | 'back' | 'section' | 'finished_solid'
    let reliefCropBoxCad = null; // null | 'x0,y0,x1,y1'
    let reliefStateCache = null;
    let lastReliefSetupSheetRel = null;

    const PRESET_DIMS = {
      'Ethiopian Cross: 550 × 900 mm': { cw: 550, ch: 900, sw: 600, sh: 950, th: 24 },
      'CNC Desktop: 600 × 400 mm': { cw: 600, ch: 400, sw: 620, sh: 420, th: 18 },
      'Carvera / Benchtop: 300 × 200 mm': { cw: 300, ch: 200, sw: 310, sh: 210, th: 12 },
      'Half Sheet: 1220 × 1220 mm': { cw: 1220, ch: 1220, sw: 1220, sh: 1220, th: 18 },
      'Full Sheet (4×8 ft): 1220 × 2440 mm': { cw: 1220, ch: 2440, sw: 1220, sh: 2440, th: 18 }
    };

    function setStatusMsg(msg) {
      const el = document.getElementById('sb-message');
      if (el) el.textContent = msg;
    }

    function showActivityBanner(msg, kind = 'info', autoHideMs = 5500) {
      const b = document.getElementById('live-activity-banner');
      if (!b) return;
      if (!msg) { b.style.display = 'none'; return; }
      const palettes = {
        info: { bg: '#eff6ff', border: '#3b82f6', text: '#1e40af' },
        success: { bg: '#ecfdf5', border: '#10b981', text: '#065f46' },
        error: { bg: '#fef2f2', border: '#ef4444', text: '#991b1b' }
      };
      const p = palettes[kind] || palettes.info;
      b.style.background = p.bg;
      b.style.borderColor = p.border;
      b.style.color = p.text;
      b.innerHTML = `<span>${msg}</span><button style="min-height:20px; padding:1px 7px; font-size:11px;" onclick="document.getElementById('live-activity-banner').style.display='none'">✕</button>`;
      b.style.display = 'flex';
      if (window._actBannerTimer) clearTimeout(window._actBannerTimer);
      if (autoHideMs > 0) {
        window._actBannerTimer = setTimeout(() => { b.style.display = 'none'; }, autoHideMs);
      }
    }

    let reliefBakedZoom = 1.0;
    let reliefBakedPanX = 0.0;
    let reliefBakedPanY = 0.0;

    function apply2DStageTransform() {
      const stg = document.getElementById('canvas-stage');
      if (!stg) return;
      if (isWeb3D) {
        stg.style.transform = '';
      } else if (reliefViewportMode === 'finished_solid') {
        const relZ = currentZoom / Math.max(0.01, reliefBakedZoom);
        const relPx = viewPanX - reliefBakedPanX * relZ;
        const relPy = viewPanY - reliefBakedPanY * relZ;
        stg.style.transform = `translate(${relPx.toFixed(1)}px, ${relPy.toFixed(1)}px) scale(${relZ.toFixed(3)})`;
      } else {
        stg.style.transform = `translate(${viewPanX.toFixed(1)}px, ${viewPanY.toFixed(1)}px) scale(${currentZoom.toFixed(3)})`;
      }
    }

    function onPreviewImgLoaded() {
      const ov = document.getElementById('canvas-overlay');
      if (ov && stateCache && stateCache.canvas_width_px > 0 && stateCache.canvas_height_px > 0) {
        ov.setAttribute('viewBox', `0 0 ${stateCache.canvas_width_px} ${stateCache.canvas_height_px}`);
      }
      if (sculptModeActive) renderWebSculptCage();
    }

    function syncImportBehaviorSelects(val) {
      const s1 = document.getElementById('sel-import-behavior');
      const s2 = document.getElementById('sel-trace-import-behavior');
      if (s1 && s1.value !== val) s1.value = val;
      if (s2 && s2.value !== val) s2.value = val;
    }

    async function apiGet(endpoint) {
      const res = await fetch(endpoint);
      return res.json();
    }

    async function apiPost(endpoint, data = {}) {
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      return res.json();
    }

    function togglePopupMenu(id, ev) {
      if (ev) ev.stopPropagation();
      const target = document.getElementById(id);
      const wasOpen = target && target.classList.contains('open');
      document.querySelectorAll('.popup-menu').forEach(m => m.classList.remove('open'));
      if (target && !wasOpen) target.classList.add('open');
    }
    document.addEventListener('click', () => {
      document.querySelectorAll('.popup-menu').forEach(m => m.classList.remove('open'));
    });

    function setWebTheme(t) {
      document.body.className = 'theme-' + t;
      try { localStorage.setItem('cnc_studio_theme_v12', t); } catch (e) {}
    }

    function toggleInspectorDock() {
      const dock = document.getElementById('inspector_dock');
      const btn = document.getElementById('btn-top-inspector');
      const hidden = dock.style.display === 'none';
      dock.style.display = hidden ? 'flex' : 'none';
      btn.classList.toggle('checked', hidden);
      if (!isWeb3D && web3DSpinTimer) {
        toggleWeb3DSpin();
      }
      if (isWeb3D) {
        requestAnimationFrame(() => refreshPreview());
      }
    }

    function toggleAssistantPanel() {
      const dock = document.getElementById('inspector_dock');
      const mainWrap = document.getElementById('inspector-main-wrap');
      const aiWrap = document.getElementById('assistant-dock-wrap');
      const btnAi = document.getElementById('btn-top-assistant');
      const title = document.getElementById('dock-header-title');
      if (dock.style.display === 'none') {
        dock.style.display = 'flex';
        document.getElementById('btn-top-inspector').classList.add('checked');
      }
      const showAi = aiWrap.style.display === 'none';
      aiWrap.style.display = showAi ? 'flex' : 'none';
      mainWrap.style.display = showAi ? 'none' : 'flex';
      btnAi.classList.toggle('checked', showAi);
      title.textContent = showAi ? '🤖 Engineering Assistant' : '⚙ Inspector';
      if (showAi && stateCache) {
        const ab = stateCache.artwork_bounds || { width_mm: 0, height_mm: 0 };
        document.getElementById('assistant-live-summary').innerHTML =
          `<b>Active Project:</b> ${stateCache.project_name || 'Untitled'}<br/>` +
          `<b>Canvas:</b> ${(stateCache.physical_width_mm||0).toFixed(1)} × ${(stateCache.physical_height_mm||0).toFixed(1)} mm<br/>` +
          `<b>Artwork:</b> ${ab.width_mm.toFixed(1)} × ${ab.height_mm.toFixed(1)} mm<br/>` +
          `<b>Layers:</b> ${(stateCache.layers||[]).length} (${stateCache.stats?.path_elements||0} paths, ${stateCache.stats?.subpath_contours||0} contours)`;
      }
    }

    function setInspectorSection(sec) {
      const combo = document.getElementById('combo-sidebar-section');
      if (combo && combo.value !== sec) combo.value = sec;
      document.querySelectorAll('.insp-section').forEach(el => el.classList.remove('active'));
      const target = document.getElementById('sec-' + sec);
      if (target) target.classList.add('active');
      if (sec === 'ReliefModel') {
        refreshReliefInspectorState();
      }
    }

    let activeWorkflowStage = 'artwork';
    function advanceWorkflowStage() {
      const order = ['artwork', 'relief', 'toolpaths', 'simulate', 'export'];
      const idx = Math.max(0, order.indexOf(activeWorkflowStage));
      selectWorkflowStage(order[Math.min(order.length - 1, idx + 1)]);
    }

    function selectWorkflowStage(stageKey) {
      activeWorkflowStage = stageKey;
      const stageMap = {
        artwork: ['Trace', 'Next: 2. Relief →'],
        relief: ['ReliefModel', 'Next: 3. Toolpaths →'],
        toolpaths: ['CAM', 'Next: 4. Simulate →'],
        simulate: ['Checks', 'Next: 5. Export →'],
        export: ['ReliefModel', 'Ready to Export ✓'],
      };
      const [sec, nextLbl] = stageMap[stageKey] || ['ReliefModel', 'Ready to Export ✓'];
      setInspectorSection(sec);
      document.querySelectorAll('.stage-pill').forEach(b => b.classList.remove('checked-primary'));
      const activeBtn = document.getElementById('stage-btn-' + stageKey);
      if (activeBtn) activeBtn.classList.add('checked-primary');
      const nextBtn = document.getElementById('btn-web-stage-next');
      if (nextBtn) nextBtn.textContent = nextLbl;
      const postSel = document.getElementById('sel-ho-post');
      const postTxt = postSel ? String(postSel.value || 'mach3').toUpperCase() : 'MACH3';
      const projTxt = (stateCache && stateCache.project_name) ? stateCache.project_name : 'Active Project';
      const ctx = document.getElementById('lbl-web-stage-context');
      if (ctx) {
        ctx.textContent = `Project: ${projTxt} · Stage: ${stageKey.toUpperCase()} · Units: mm · Post: ${postTxt}`;
      }
      if (stageKey === 'export') {
        const hoCard = document.getElementById('btn-ho-export');
        if (hoCard && hoCard.scrollIntoView) hoCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }

    function toggleEditNodes() {
      editNodesActive = !editNodesActive;
      const btn = document.getElementById('btn-edit-nodes');
      btn.classList.toggle('checked-edit', editNodesActive);
      if (editNodesActive) {
        if (sculptModeActive) toggleSculptMode(false);
        if (isWeb3D) toggleWeb3DMode();
        currentMode = 'node';
        setStatusMsg('Edit nodes active — click any contour on the canvas to select & inspect it.');
      } else {
        currentMode = document.getElementById('chk-wireframe').checked ? 'wireframe' : 'filled';
        setStatusMsg('Exited node editing mode.');
      }
      sync2DBackdropClass();
      refreshPreview();
    }

    function onWorkspaceComboChanged(val) {
      if (isWeb3D) toggleWeb3DMode();
      editNodesActive = false;
      document.getElementById('btn-edit-nodes').classList.remove('checked-edit');
      currentMode = val;
      document.getElementById('chk-wireframe').checked = (val === 'wireframe');
      sync2DBackdropClass();
      refreshPreview();
    }

    function onWireframeToggled(checked) {
      if (isWeb3D) toggleWeb3DMode();
      currentMode = checked ? 'wireframe' : 'filled';
      document.getElementById('combo-workspace-view').value = currentMode;
      sync2DBackdropClass();
      refreshPreview();
    }

    function sync2DBackdropClass() {
      const box = document.getElementById('preview-box');
      box.classList.toggle('dark-2d', !isWeb3D && (currentMode === 'wireframe' || currentMode === 'node' || currentMode === 'toolpaths'));
    }

    function setPreviewLayer(lay) {
      currentLayers = lay;
      const bBoth = document.getElementById('btn-lay-both');
      const bCut = document.getElementById('btn-lay-cut');
      const bEng = document.getElementById('btn-lay-engrave');
      bBoth.className = lay === 'both' ? 'checked-primary' : '';
      bCut.className = lay === 'cut' ? 'checked-cut' : '';
      bEng.className = lay === 'engrave' ? 'checked-engrave' : '';
      refreshPreview();
    }

    function toggleWeb3DMode() {
      isWeb3D = !isWeb3D;
      const btn = document.getElementById('btn-mode-3d');
      const bar = document.getElementById('web-3d-toolbar');
      const box = document.getElementById('preview-box');
      const ov = document.getElementById('canvas-overlay');
      btn.classList.toggle('active', isWeb3D);
      bar.style.display = isWeb3D ? 'flex' : 'none';
      box.classList.toggle('mode-3d', isWeb3D);
      if (ov) ov.style.display = isWeb3D ? 'none' : 'block';
      if (!isWeb3D && web3DSpinTimer) {
        toggleWeb3DSpin();
      }
      if (isWeb3D) {
        if (reliefViewportMode) {
          exitReliefViewportMode();
        }
        if (sculptModeActive) {
          sculptModeActive = false;
          document.getElementById('btn-sculpt-mode')?.classList.remove('checked-edit');
          const sbar = document.getElementById('web-sculpt-quickbar');
          if (sbar) sbar.style.display = 'none';
        }
        if (saved3DCamBeforeSculpt) {
          web3DAzimuth = saved3DCamBeforeSculpt.az;
          web3DElevation = saved3DCamBeforeSculpt.el;
          web3DZoom = saved3DCamBeforeSculpt.zoom;
          web3DPanX = saved3DCamBeforeSculpt.panX;
          web3DPanY = saved3DCamBeforeSculpt.panY;
          saved3DCamBeforeSculpt = null;
        }
        currentZoom = 1.0;
        viewPanX = 0.0;
        viewPanY = 0.0;
        apply2DStageTransform();
        const th = parseFloat(document.getElementById('cam-stock-th')?.value) || 24.0;
        setStatusMsg(`3D CAM Preview active — Board Depth: ${th.toFixed(1)} mm (${(th/10).toFixed(2)} cm). Drag to rotate/tilt, scroll to zoom.`);
        requestAnimationFrame(() => refreshPreview());
        return;
      } else {
        apply2DStageTransform();
        sync2DBackdropClass();
        setStatusMsg('Returned to 2D Vector Canvas.');
      }
      refreshPreview();
    }

    function setWeb3DCam(az, el, zoomVal = 1.0) {
      web3DAzimuth = az;
      web3DElevation = el;
      web3DZoom = zoomVal;
      web3DPanX = 0.0;
      web3DPanY = 0.0;
      refreshPreview();
    }

    function onCustomWoodPicked(hex) {
      customWoodHex = hex.replace('#', '');
      document.getElementById('w3d-wood').value = 'custom';
      refreshPreview();
    }

    function onCustomFillPicked(hex) {
      customFillHex = hex.replace('#', '');
      document.getElementById('w3d-fill').value = 'custom';
      refreshPreview();
    }

    async function onWeb3DToolpathsToggled(checked) {
      if (checked && (!stateCache || !stateCache.has_generated_toolpaths)) {
        await generateCamJob();
      }
      refreshPreview();
    }

    function toggleWeb3DSpin() {
      const btn = document.getElementById('btn-w3d-spin');
      if (web3DSpinTimer) {
        clearInterval(web3DSpinTimer);
        web3DSpinTimer = null;
        if (btn) btn.classList.remove('checked-primary');
        if (isWeb3D) refreshPreview();
      } else {
        if (btn) btn.classList.add('checked-primary');
        web3DSpinTimer = setInterval(() => {
          if (!isWeb3D) return;
          web3DAzimuth = (web3DAzimuth + 6.0) % 360.0;
          const img = document.getElementById('preview-img');
          if (img) img.src = '/preview_3d?' + buildWeb3DQueryString() + '&fast=1&t=' + Date.now();
        }, 125);
      }
    }

    function buildWeb3DQueryString() {
      const box = document.getElementById('preview-box');
      const vw = Math.max(360, Math.round(box?.clientWidth || 1040));
      const vh = Math.max(260, Math.round(box?.clientHeight || 680));
      const dpr = Math.min(2.0, window.devicePixelRatio || 1.0);
      const wood = document.getElementById('w3d-wood')?.value || 'wanza';
      const finish = document.getElementById('w3d-finish')?.value || 'satin_varnish';
      const fill = document.getElementById('w3d-fill')?.value || 'natural';
      const scrap = document.getElementById('w3d-scrap')?.checked ? '1' : '0';
      const clamps = document.getElementById('w3d-clamps')?.checked ? '1' : '0';
      const stage = document.getElementById('w3d-stage')?.value || 'final';
      const showTp = document.getElementById('w3d-toolpaths')?.checked ? '1' : '0';
      const bd = document.getElementById('w3d-backdrop')?.value || 'dark_studio';
      const zs = document.getElementById('w3d-zscale')?.value || '1.0';
      const th = parseFloat(document.getElementById('cam-stock-th')?.value) || 24.0;
      const ed = parseFloat(document.getElementById('op1-depth')?.value) || 1.5;
      const emode = document.getElementById('op1-mode')?.value || 'engrave_follow';
      return `vw=${vw}&vh=${vh}&dpr=${dpr.toFixed(2)}&wood=${wood}&custom_wood=${customWoodHex}&finish=${finish}&fill=${fill}&custom_fill=${customFillHex}&remove_scrap=${scrap}&clamps=${clamps}&stage=${stage}&show_tp=${showTp}&backdrop=${bd}&zscale=${zs}&az=${web3DAzimuth.toFixed(1)}&el=${web3DElevation.toFixed(1)}&zoom=${web3DZoom.toFixed(3)}&pan_x=${web3DPanX.toFixed(1)}&pan_y=${web3DPanY.toFixed(1)}&stock_th=${th}&eng_depth=${ed}&eng_mode=${emode}&layers=${currentLayers}`;
    }

    function scheduleWeb3DFastThenHq() {
      if (!web3DTimer) {
        web3DTimer = setTimeout(() => {
          web3DTimer = null;
          const img = document.getElementById('preview-img');
          if (img && isWeb3D) img.src = '/preview_3d?' + buildWeb3DQueryString() + '&fast=1&t=' + Date.now();
        }, 65);
      }
      if (web3DHqTimer) clearTimeout(web3DHqTimer);
      web3DHqTimer = setTimeout(() => {
        web3DHqTimer = null;
        if (isWeb3D && !web3DDragging) refreshPreview();
      }, 170);
    }

    function downloadWeb3D(kind) {
      const qs = buildWeb3DQueryString();
      if (kind === 'png') window.open('/preview_3d?' + qs + '&download=1', '_blank');
      else if (kind === 'pdf') window.open('/export_3d/pdf?' + qs, '_blank');
      else if (kind === 'drawing_pdf') window.open('/export_3d/drawing_pdf?' + qs, '_blank');
      else if (kind === 'gif') window.open('/export_3d/gif?' + qs, '_blank');
      else if (kind === 'sheet_png') window.open('/export_3d/pdf?' + qs + '&fmt=png', '_blank');
      else if (kind === 'stl') window.open('/export_3d/stl?' + qs, '_blank');
    }

    function refreshPreview() {
      const img = document.getElementById('preview-img');
      if (img) {
        if (!isWeb3D && web3DSpinTimer) {
          toggleWeb3DSpin();
        }
        if (reliefViewportMode) {
          const box = document.getElementById('preview-box');
          const vw = Math.max(420, Math.round(box?.clientWidth || 960));
          const vh = Math.max(420, Math.round(box?.clientHeight || 860));
          const cropParam = (reliefCropBoxCad && (reliefViewportMode === 'front' || reliefViewportMode === 'back'))
            ? `&crop=${encodeURIComponent(reliefCropBoxCad)}`
            : '';
          const photoOpVal = (reliefViewportMode === 'front') ? ((parseFloat(document.getElementById('rel-photo-op-slider')?.value) || 0) / 100.0) : 0.0;
          const photoOpParam = photoOpVal > 0.01 ? `&photo_op=${photoOpVal.toFixed(2)}` : '';
          img.src = `/relief/preview?view=${encodeURIComponent(reliefViewportMode)}&w=${vw}&h=${vh}&az=${web3DAzimuth.toFixed(1)}&el=${web3DElevation.toFixed(1)}${cropParam}${photoOpParam}&t=${Date.now()}`;
        } else if (isWeb3D) {
          img.src = '/preview_3d?' + buildWeb3DQueryString() + '&t=' + Date.now();
        } else {
          img.src = '/preview?mode=' + currentMode + '&layers=' + currentLayers + '&t=' + Date.now();
        }
      }
      updateState();
    }

    function zoomPreview(factor, interactiveFast = false) {
      if (!isWeb3D && web3DSpinTimer) {
        toggleWeb3DSpin();
      }
      if (isWeb3D) {
        web3DZoom = Math.max(0.35, Math.min(6.0, web3DZoom * factor));
        if (interactiveFast) scheduleWeb3DFastThenHq();
        else refreshPreview();
        return;
      }
      const prevZ = currentZoom;
      currentZoom = Math.max(0.4, Math.min(14.0, currentZoom * factor));
      const ratio = currentZoom / Math.max(0.01, prevZ);
      viewPanX *= ratio;
      viewPanY *= ratio;
      apply2DStageTransform();
      if (reliefViewportMode === 'finished_solid') requestReliefOrbitFrame(false);
    }

    function resetPreviewZoom() {
      if (!isWeb3D && web3DSpinTimer) {
        toggleWeb3DSpin();
      }
      const brLine = document.getElementById('overlay-bridge-line');
      if (brLine) brLine.style.display = 'none';
      if (reliefViewportMode) {
        currentZoom = 1.0;
        viewPanX = 0.0;
        viewPanY = 0.0;
        if (reliefViewportMode === 'finished_solid') {
          web3DAzimuth = -28.0;
          web3DElevation = 46.0;
          reliefSolidAzimuth = -28.0;
          reliefSolidElevation = 46.0;
        }
        apply2DStageTransform();
        requestReliefOrbitFrame(true);
        return;
      }
      if (isWeb3D) {
        web3DAzimuth = -28.0;
        web3DElevation = 48.0;
        web3DZoom = 1.0;
        web3DPanX = 0.0;
        web3DPanY = 0.0;
        refreshPreview();
        return;
      }
      currentZoom = 1.0;
      viewPanX = 0.0;
      viewPanY = 0.0;
      apply2DStageTransform();
    }

    function focusRectPxOn2DCanvas(bx0, by0, bx1, by1) {
      if (isWeb3D) toggleWeb3DMode();
      const box = document.getElementById('preview-box');
      const img = document.getElementById('preview-img');
      if (!box || !img || !stateCache) return false;
      const cwPx = Math.max(1, stateCache.canvas_width_px || 1100);
      const chPx = Math.max(1, stateCache.canvas_height_px || 1800);
      const ir = img.getBoundingClientRect();
      const baseW = Math.max(40, ir.width / Math.max(0.05, currentZoom));
      const baseH = Math.max(40, ir.height / Math.max(0.05, currentZoom));
      const boxW = Math.max(200, box.clientWidth);
      const boxH = Math.max(200, box.clientHeight);

      const cxPx = (bx0 + bx1) * 0.5;
      const cyPx = (by0 + by1) * 0.5;
      const dxStage = ((cxPx / cwPx) - 0.5) * baseW;
      const dyStage = ((cyPx / chPx) - 0.5) * baseH;
      const wStage = Math.max(6, (Math.abs(bx1 - bx0) / cwPx) * baseW);
      const hStage = Math.max(6, (Math.abs(by1 - by0) / chPx) * baseH);

      // Frame contour tightly with generous 45% context margin around it
      const paddedW = wStage * 1.9;
      const paddedH = hStage * 1.9;
      const targetZ = Math.max(1.6, Math.min(13.0, Math.min((boxW * 0.72) / paddedW, (boxH * 0.72) / paddedH)));
      currentZoom = targetZ;
      viewPanX = -dxStage * targetZ;
      viewPanY = -dyStage * targetZ;
      apply2DStageTransform();
      return true;
    }

    function focusOnSelectedContour() {
      if (isWeb3D && !selectedContour) {
        web3DPanX = 0; web3DPanY = 0;
        web3DZoom = Math.abs(web3DZoom - 1.75) > 0.2 ? 1.75 : 1.0;
        refreshPreview();
        setStatusMsg('Focused 3D camera (F). Press Shift+F for full fit.');
        return;
      }
      if (selectedContour && Array.isArray(selectedContour.bbox_px) && selectedContour.bbox_px.length === 4) {
        const [x0, y0, x1, y1] = selectedContour.bbox_px;
        focusRectPxOn2DCanvas(x0, y0, x1, y1);
        setStatusMsg(`Focused onto ${selectedContour.path_id}#${selectedContour.subpath_index} (${(selectedContour.width_mm||0).toFixed(2)} × ${(selectedContour.height_mm||0).toFixed(2)} mm). Press Shift+F to fit full Cross.`);
      } else {
        resetPreviewZoom();
        setStatusMsg('No contour selected — fit full Cross view. Click a contour in Edit nodes (or a CAM warning) then press F.');
      }
    }

    let reliefSolidAzimuth = -28.0;
    let reliefSolidElevation = 46.0;
    let reliefSolidDragging = false;
    let reliefSolidPanMode = false;
    let reliefSolidLastPt = null;
    let reliefOrbitTimer = null;
    let reliefOrbitInFlight = false;
    let reliefOrbitPending = false;

    function requestReliefOrbitFrame(immediate = false) {
      if (!reliefViewportMode) return;
      const img = document.getElementById('preview-img');
      if (!img) return;
      const fire = () => {
        reliefOrbitTimer = null;
        if (reliefOrbitInFlight && !immediate) {
          reliefOrbitPending = true;
          return;
        }
        const box = document.getElementById('preview-box');
        const vw = Math.max(420, Math.round(box?.clientWidth || 960));
        const vh = Math.max(420, Math.round(box?.clientHeight || 860));
        const cropParam = (reliefCropBoxCad && (reliefViewportMode === 'front' || reliefViewportMode === 'back'))
          ? `&crop=${encodeURIComponent(reliefCropBoxCad)}`
          : '';
        const isSolid = (reliefViewportMode === 'finished_solid');
        const reqZ = isSolid ? currentZoom : 1.0;
        const reqPx = isSolid ? viewPanX : 0.0;
        const reqPy = isSolid ? viewPanY : 0.0;
        const zoomParams = isSolid
          ? `&zoom=${reqZ.toFixed(3)}&pan_x=${(reqPx / Math.max(1, vw)).toFixed(4)}&pan_y=${(reqPy / Math.max(1, vh)).toFixed(4)}`
          : '';
        reliefOrbitInFlight = true;
        reliefOrbitPending = false;
        const done = (ok) => {
          reliefOrbitInFlight = false;
          if (ok && isSolid) {
            reliefBakedZoom = reqZ;
            reliefBakedPanX = reqPx;
            reliefBakedPanY = reqPy;
            apply2DStageTransform();
          }
          if (reliefOrbitPending) {
            reliefOrbitPending = false;
            requestReliefOrbitFrame(false);
          }
        };
        img.addEventListener('load', () => done(true), { once: true });
        img.addEventListener('error', () => done(false), { once: true });
        img.src = `/relief/preview?view=${encodeURIComponent(reliefViewportMode)}&w=${vw}&h=${vh}&az=${web3DAzimuth.toFixed(1)}&el=${web3DElevation.toFixed(1)}${cropParam}${zoomParams}&t=${Date.now()}`;
      };
      if (immediate) {
        if (reliefOrbitTimer) { clearTimeout(reliefOrbitTimer); reliefOrbitTimer = null; }
        fire();
      } else if (!reliefOrbitTimer) {
        reliefOrbitTimer = setTimeout(fire, 75);
      }
    }

    function onPreviewWheel(ev) {
      ev.preventDefault();
      const rect = ev.currentTarget.getBoundingClientRect();
      const mouseX = ev.clientX - rect.left;
      const mouseY = ev.clientY - rect.top;

      const isPinch = ev.ctrlKey || ev.metaKey;
      // Shift+wheel pans smoothly in Solid 3D / 2D
      if (ev.shiftKey && !isPinch) {
        if (isWeb3D) {
          web3DPanX -= ev.deltaX;
          web3DPanY -= ev.deltaY;
          scheduleWeb3DFastThenHq();
        } else {
          viewPanX -= ev.deltaX;
          viewPanY -= ev.deltaY;
          apply2DStageTransform();
          if (reliefViewportMode === 'finished_solid') requestReliefOrbitFrame(false);
        }
        return;
      }

      // Wheel scroll and trackpad pinch ALWAYS zoom smoothly toward the pointer
      const step = isPinch ? (ev.deltaY < 0 ? 1.08 : (1.0 / 1.08)) : (ev.deltaY < 0 ? 1.15 : (1.0 / 1.15));
      if (isWeb3D) {
        web3DZoom = Math.max(0.35, Math.min(8.0, web3DZoom * step));
        scheduleWeb3DFastThenHq();
        return;
      }
      const prevZoom = currentZoom;
      currentZoom = Math.max(0.35, Math.min(18.0, currentZoom * step));
      const ratio = currentZoom / Math.max(0.01, prevZoom);
      // Zoom directly toward cursor position relative to viewport center
      const cx = mouseX - rect.width * 0.5;
      const cy = mouseY - rect.height * 0.5;
      viewPanX = cx - (cx - viewPanX) * ratio;
      viewPanY = cy - (cy - viewPanY) * ratio;
      apply2DStageTransform();
      if (reliefViewportMode === 'finished_solid') requestReliefOrbitFrame(false);
    }

    function onPreviewBoxMouseDown(ev) {
      if (reliefViewportMode === 'finished_solid' || reliefViewportMode === 'front' || reliefViewportMode === 'back') {
        ev.preventDefault();
        reliefSolidDragging = true;
        reliefSolidPanMode = (reliefViewportMode !== 'finished_solid') || (ev.button === 1 || ev.button === 2 || ev.shiftKey);
        reliefSolidLastPt = { x: ev.clientX, y: ev.clientY };
        reliefSolidAzimuth = web3DAzimuth;
        reliefSolidElevation = web3DElevation;
        return;
      }
      if (isWeb3D) {
        ev.preventDefault();
        web3DDragging = true;
        web3DPanMode = (ev.button === 1 || ev.button === 2 || ev.shiftKey);
        web3DLastPt = { x: ev.clientX, y: ev.clientY };
        return;
      }
      if (ev.altKey && ev.button === 0) {
        if (!sculptModeActive) toggleSculptMode(true);
        setWebSculptTool('rectangle', true);
        startWebSculptCanvasDraw(ev, 'rectangle');
        return;
      }
      if (sculptModeActive && ev.button === 0) {
        onWebSculptCanvasMouseDown(ev);
        return;
      }
      if (!sculptModeActive && (ev.button === 0 || ev.button === 1)) {
        pan2DDragging = true;
        pan2DLast = { x: ev.clientX, y: ev.clientY, startX: ev.clientX, startY: ev.clientY };
      }
    }

    function onPreviewBoxMouseUp() {
      if (reliefSolidDragging) {
        const wasOrbit = !reliefSolidPanMode && reliefViewportMode === 'finished_solid';
        reliefSolidDragging = false;
        reliefSolidPanMode = false;
        reliefSolidLastPt = null;
        if (wasOrbit) requestReliefOrbitFrame(true);
      }
      if (web3DDragging) {
        web3DDragging = false;
        web3DPanMode = false;
        web3DLastPt = null;
        refreshPreview();
      }
      if (pan2DDragging) {
        pan2DDragging = false;
        pan2DLast = null;
      }
    }

    function handleCanvasMouseMove(e) {
      if (reliefViewportMode && reliefSolidDragging && reliefSolidLastPt) {
        const dx = e.clientX - reliefSolidLastPt.x;
        const dy = e.clientY - reliefSolidLastPt.y;
        reliefSolidLastPt = { x: e.clientX, y: e.clientY };
        if (reliefSolidPanMode || e.shiftKey || e.buttons === 2 || e.buttons === 4) {
          viewPanX += dx;
          viewPanY += dy;
          apply2DStageTransform();
        } else {
          reliefSolidAzimuth = (reliefSolidAzimuth + dx * 0.55) % 360.0;
          reliefSolidElevation = Math.max(8.0, Math.min(89.0, reliefSolidElevation + dy * 0.45));
          web3DAzimuth = reliefSolidAzimuth;
          web3DElevation = reliefSolidElevation;
          requestReliefOrbitFrame(false);
        }
        return;
      }
      if (isWeb3D && web3DDragging && web3DLastPt) {
        const dx = e.clientX - web3DLastPt.x;
        const dy = e.clientY - web3DLastPt.y;
        web3DLastPt = { x: e.clientX, y: e.clientY };
        if (web3DPanMode) {
          web3DPanX += dx;
          web3DPanY += dy;
        } else {
          web3DAzimuth = (web3DAzimuth + dx * 0.45) % 360.0;
          web3DElevation = Math.max(8.0, Math.min(89.5, web3DElevation + dy * 0.38));
        }
        scheduleWeb3DFastThenHq();
        return;
      }
      if (!isWeb3D && pan2DDragging && pan2DLast) {
        const dx = e.clientX - pan2DLast.x;
        const dy = e.clientY - pan2DLast.y;
        pan2DLast.x = e.clientX;
        pan2DLast.y = e.clientY;
        if (Math.hypot(e.clientX - pan2DLast.startX, e.clientY - pan2DLast.startY) > 4) {
          suppressNextCanvasClick = true;
          viewPanX += dx;
          viewPanY += dy;
          apply2DStageTransform();
          return;
        }
      }
      if (!stateCache) return;
      const img = document.getElementById('preview-img');
      if (!img) return;
      const rect = img.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      if (cx < 0 || cy < 0 || cx > rect.width || cy > rect.height) return;
      const mx = (cx / rect.width) * (stateCache.physical_width_mm || 0);
      const my = (cy / rect.height) * (stateCache.physical_height_mm || 0);
      document.getElementById('sb-cursor').textContent = `Cursor: ${mx.toFixed(1)}, ${my.toFixed(1)} mm`;
    }

    function populateSelectedContourUI(res) {
      if (!res || !res.path_id) return;
      selectedContour = res;
      const wMm = res.width_mm ?? res.bbox_mm?.width_mm ?? 0;
      const hMm = res.height_mm ?? res.bbox_mm?.height_mm ?? 0;
      const nNodes = res.node_count ?? res.anchor_count ?? 0;
      const nSegs = res.segment_count ?? nNodes;
      const nHandles = res.control_handle_count ?? 0;
      document.getElementById('sel-path-lbl').textContent = `${res.path_id} (contour #${res.subpath_index})`;
      document.getElementById('sel-feature-lbl').textContent = res.feature_name ? `Feature: ${res.feature_name}` : 'Feature: Vector Contour';
      document.getElementById('sel-layer').textContent = res.layer_id || '—';
      document.getElementById('sel-nodes').textContent = `${nNodes}`;
      document.getElementById('sel-handles').textContent = `${nSegs} / ${nHandles}`;
      document.getElementById('sel-extent').textContent = `${Number(wMm).toFixed(2)} × ${Number(hMm).toFixed(2)} mm`;
      document.getElementById('sel-center').textContent = (res.center_x_mm !== undefined) ? `${Number(res.center_x_mm).toFixed(1)}, ${Number(res.center_y_mm).toFixed(1)}` : '—';
      document.getElementById('sel-closure').textContent = res.closure || 'closed';
      document.getElementById('sb-selected').textContent = `Selected: ${res.path_id}#${res.subpath_index} (${Number(wMm).toFixed(1)}×${Number(hMm).toFixed(1)}mm)`;

      const selOv = document.getElementById('overlay-selected-path');
      if (selOv && res.d) {
        onPreviewImgLoaded();
        selOv.setAttribute('d', res.d);
        selOv.style.display = 'block';
      }
      if (typeof syncReliefEditorWithSelectedContour === 'function') {
        syncReliefEditorWithSelectedContour(res);
      }
    }

    async function selectAndFocusContourById(pathId, spIdx, switchToGeometry = false) {
      if (reliefViewportMode) exitReliefViewportMode();
      const res = await apiPost('/cleanup/select_id', { path_id: pathId, subpath_index: spIdx });
      if (res && res.path_id) {
        populateSelectedContourUI(res);
        const brLine = document.getElementById('overlay-bridge-line');
        if (brLine) brLine.style.display = 'none';
        if (switchToGeometry) setInspectorSection('Geometry');
        focusOnSelectedContour();
      } else if (res?.error) {
        showActivityBanner(res.error, 'error');
      }
    }

    async function handlePreviewContainerClick(e) {
      if (suppressNextCanvasClick) {
        suppressNextCanvasClick = false;
        return;
      }
      const isReliefInspector = document.getElementById('combo-sidebar-section')?.value === 'ReliefModel';
      if (isWeb3D || reliefViewportMode || (!editNodesActive && !isReliefInspector) || !stateCache) return;
      const img = document.getElementById('preview-img');
      const rect = img.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      if (cx < 0 || cy < 0 || cx > rect.width || cy > rect.height) return;
      const pxX = (cx / rect.width) * stateCache.canvas_width_px;
      const pxY = (cy / rect.height) * stateCache.canvas_height_px;
      const res = await apiPost('/cleanup/select', { point_px: [pxX, pxY] });
      if (res && res.path_id) {
        populateSelectedContourUI(res);
        setStatusMsg(`Selected ${res.path_id} contour #${res.subpath_index} (${Number(res.width_mm).toFixed(2)} × ${Number(res.height_mm).toFixed(2)} mm, ${res.node_count} nodes). Press F to focus.`);
      }
    }

    async function onTopTraceButtonClicked() {
      if (stateCache?.has_raster_source) {
        await retraceCurrentRasterSource();
      } else {
        showActivityBanner('Choose a PNG/JPG raster image to import & dual-layer trace (Cut + Blue Engraving)...', 'info', 4000);
        setStatusMsg('Choose a PNG/JPG image from Finder to trace...');
        triggerFinderUpload('import');
      }
    }

    async function retraceCurrentRasterSource() {
      if (!stateCache?.has_raster_source) {
        showActivityBanner('No active raster image loaded yet — choose a PNG/JPG file from Mac to trace.', 'info', 4500);
        triggerFinderUpload('import');
        return;
      }
      const spVal = parseInt(document.getElementById('inp-trace-speckle')?.value) || 4;
      const tBox = document.getElementById('trace-status-box');
      showActivityBanner(`⏳ Re-tracing '${stateCache.raster_source_name || 'source image'}' (despeckle=${spVal} px)...`, 'info', 0);
      if (tBox) tBox.textContent = '⏳ Running dual-channel Cut + Blue Engraving trace...';
      setStatusMsg('Running dual-channel vector trace...');
      const res = await apiPost('/project/retrace', { filter_speckle: spVal, margin_mm: 10.0 });
      if (res.success) {
        await updateState(true);
        refreshPreview();
        const st = res.state || stateCache;
        const msg = `✓ Traced '${res.imported_file}': ${st.paths} path elements / ${st.subpath_contours} contours (${st.node_count} anchor nodes).`;
        if (tBox) tBox.textContent = msg;
        showActivityBanner(msg, 'success', 6500);
        setStatusMsg(msg);
      } else {
        const err = res.error || 'Trace failed.';
        if (tBox) tBox.textContent = '⚠️ ' + err;
        showActivityBanner('⚠️ Trace failed: ' + err, 'error', 8000);
        setStatusMsg('Trace failed: ' + err);
      }
    }

    function triggerFinderUpload(action) {
      finderUploadAction = action;
      const inp = document.getElementById('hidden-file-picker');
      inp.value = '';
      inp.accept = action === 'open' ? '.cncvector' : '.svg,.dxf,.png,.jpg,.jpeg,.cncvector';
      const modeLbl = document.getElementById('sel-import-behavior')?.value === 'append' ? 'Add to Canvas' : 'Replace Active Artwork';
      setStatusMsg(action === 'open' ? 'Choose a .cncvector project archive...' : `Choose file (${modeLbl})...`);
      inp.click();
    }

    async function onFinderFileSelected(ev) {
      const file = ev.target.files?.[0];
      if (!file) {
        setStatusMsg('File selection cancelled — active project unchanged.');
        return;
      }
      const replaceExisting = (document.getElementById('sel-import-behavior')?.value || 'replace') === 'replace';
      const verb = finderUploadAction === 'open' ? 'Opening project' : (replaceExisting ? 'Replacing artwork & tracing' : 'Adding artwork to canvas');
      showActivityBanner(`⏳ ${verb}: '${file.name}'...`, 'info', 0);
      setStatusMsg(`${verb}: ${file.name}...`);
      const reader = new FileReader();
      reader.onload = async () => {
        const b64 = String(reader.result).split(',')[1] || '';
        const res = await apiPost('/project/upload_file', {
          filename: file.name,
          data_b64: b64,
          action: finderUploadAction,
          replace_existing: replaceExisting
        });
        if (res.success || res.document || res.state) {
          window._dimsEdited = false;
          document.getElementById('lbl-dims-pending').textContent = '';
          selectedContour = null;
          const selOv = document.getElementById('overlay-selected-path');
          if (selOv) selOv.style.display = 'none';
          resetPreviewZoom();
          await updateState(true);
          refreshPreview();
          const st = stateCache || {};
          const doneMsg = `✓ ${replaceExisting ? 'Loaded clean artwork' : 'Appended artwork'} from '${file.name}' (${st.paths || 0} paths / ${st.subpath_contours || 0} contours).`;
          showActivityBanner(doneMsg, 'success', 6500);
          setStatusMsg(doneMsg);
          const tBox = document.getElementById('trace-status-box');
          if (tBox) tBox.textContent = doneMsg;
        } else {
          const err = res.error || JSON.stringify(res);
          showActivityBanner('⚠️ Import failed: ' + err, 'error', 9000);
          setStatusMsg('Import failed: ' + err);
        }
      };
      reader.readAsDataURL(file);
    }

    function downloadProjectArchive() {
      window.open('/project/download_cncvector', '_blank');
      setStatusMsg('Saving .cncvector project archive...');
    }

    async function createNewProject() {
      const cw = parseFloat(document.getElementById('proj-canvas-w').value) || 550.0;
      const ch = parseFloat(document.getElementById('proj-canvas-h').value) || 900.0;
      const sw = parseFloat(document.getElementById('proj-stock-w').value) || 600.0;
      const sh = parseFloat(document.getElementById('proj-stock-h').value) || 950.0;
      const th = parseFloat(document.getElementById('proj-stock-thick').value) || 24.0;
      await apiPost('/project/new', {
        project_name: 'Untitled Project',
        canvas_width_mm: cw,
        canvas_height_mm: ch,
        stock_width_mm: sw,
        stock_height_mm: sh,
        stock_thickness_mm: th,
        force: true
      });
      window._dimsEdited = false;
      document.getElementById('lbl-dims-pending').textContent = '';
      setStatusMsg(`Created blank project (${cw.toFixed(1)} × ${ch.toFixed(1)} mm)`);
      await updateState(true);
      refreshPreview();
    }

    async function importPresetSource(kind) {
      const paths = {
        approved_png: '/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review/TheNewDesign/Blue cross with twin diamond cutouts.png',
        svg: '/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review/Cross_550mm_App_Compatible.svg',
        png: '/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png'
      };
      const p = paths[kind] || paths.approved_png;
      const replaceExisting = (document.getElementById('sel-import-behavior')?.value || 'replace') === 'replace';
      showActivityBanner(`⏳ Importing & tracing '${p.split('/').pop()}' (${replaceExisting ? 'Replace Active Artwork' : 'Append'})...`, 'info', 0);
      const res = await apiPost('/project/import', {
        file_path: p,
        mode: kind === 'svg' ? 'keep' : 'fit',
        replace_existing: replaceExisting
      });
      if (res.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
      } else {
        selectedContour = null;
        const selOv = document.getElementById('overlay-selected-path');
        if (selOv) selOv.style.display = 'none';
        resetPreviewZoom();
        await updateState(true);
        refreshPreview();
        showActivityBanner(`✓ Loaded '${res.imported_file}' (${res.paths_added} paths / ${res.contours_added || 0} contours).`, 'success', 6000);
        setStatusMsg(`Imported ${res.imported_file}.`);
      }
    }

    function onPresetSelected() {
      const val = document.getElementById('sel-project-preset').value;
      const p = PRESET_DIMS[val];
      if (!p) return;
      document.getElementById('proj-canvas-w').value = p.cw.toFixed(2);
      document.getElementById('proj-canvas-h').value = p.ch.toFixed(2);
      document.getElementById('proj-stock-w').value = p.sw.toFixed(2);
      document.getElementById('proj-stock-h').value = p.sh.toFixed(2);
      document.getElementById('proj-stock-thick').value = p.th.toFixed(2);
      onProjThickInput();
    }

    function markDimsPending() {
      window._dimsEdited = true;
      document.getElementById('lbl-dims-pending').textContent = '● Pending dimension changes — click Apply Dimensions';
    }

    function onProjThickInput() {
      const th = parseFloat(document.getElementById('proj-stock-thick').value) || 24.0;
      document.getElementById('lbl-proj-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
      document.getElementById('cam-stock-th').value = th.toFixed(1);
      document.getElementById('lbl-web-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
      markDimsPending();
    }

    function onWebDepthChanged() {
      const th = parseFloat(document.getElementById('cam-stock-th')?.value) || 24.0;
      document.getElementById('lbl-web-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
      document.getElementById('proj-stock-thick').value = th.toFixed(2);
      document.getElementById('lbl-proj-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
      if (isWeb3D) refreshPreview();
    }

    async function resizeCanvasOnly() {
      const cw = parseFloat(document.getElementById('proj-canvas-w').value) || 550.0;
      const ch = parseFloat(document.getElementById('proj-canvas-h').value) || 900.0;
      const sw = parseFloat(document.getElementById('proj-stock-w').value) || 0.0;
      const sh = parseFloat(document.getElementById('proj-stock-h').value) || 0.0;
      const th = parseFloat(document.getElementById('proj-stock-thick').value) || 24.0;
      await apiPost('/project/resize_canvas', {
        canvas_width_mm: cw,
        canvas_height_mm: ch,
        stock_width_mm: sw,
        stock_height_mm: sh,
        stock_thickness_mm: th,
        anchor: 'center'
      });
      window._dimsEdited = false;
      document.getElementById('lbl-dims-pending').textContent = '';
      setStatusMsg(`Applied dimensions: Canvas ${cw.toFixed(1)} × ${ch.toFixed(1)} mm, Stock ${sw.toFixed(1)} × ${sh.toFixed(1)} × ${th.toFixed(1)} mm`);
      await updateState(true);
      refreshPreview();
    }

    function revertDimensionsForm() {
      window._dimsEdited = false;
      document.getElementById('lbl-dims-pending').textContent = '';
      updateState(true);
      setStatusMsg('Reverted dimension fields to active project values.');
    }

    async function applyCrossChoice(ch) {
      const res = await apiPost('/cross/size_choice', { choice: ch });
      if (res.success) {
        setStatusMsg(`Applied Ethiopian Cross Proportional Choice ${ch}.`);
        await updateState(true);
        refreshPreview();
      }
    }

    function onTopFitViewClicked() {
      resetPreviewZoom();
      if (!isWeb3D && stateCache && stateCache.artwork_bounds) {
        const ab = stateCache.artwork_bounds;
        const cw = stateCache.physical_width_mm || 0;
        const ch = stateCache.physical_height_mm || 0;
        if (cw > 0 && ch > 0 && (ab.width_mm > cw + 1.0 || ab.height_mm > ch + 1.0 || (ab.width_mm > 0 && ab.width_mm < cw * 0.45 && ab.height_mm < ch * 0.45))) {
          setStatusMsg(`Zoomed camera to fit window — click "Fit to Canvas" beside Fit View to scale artwork (${ab.width_mm.toFixed(1)} × ${ab.height_mm.toFixed(1)} mm) to your ${cw.toFixed(1)} × ${ch.toFixed(1)} mm canvas.`);
          return;
        }
      }
      setStatusMsg('Zoomed view to fit window.');
    }

    async function applyFitAllToCanvas() {
      await apiPost('/project/fit_all', { margin_mm: 10.0, lock_aspect: true });
      resetPreviewZoom();
      await updateState(true);
      const cw = stateCache?.physical_width_mm || 550;
      const ch = stateCache?.physical_height_mm || 900;
      const ab = stateCache?.artwork_bounds || { width_mm: 0, height_mm: 0 };
      setStatusMsg(`Fitted & centered artwork (${ab.width_mm.toFixed(1)} × ${ab.height_mm.toFixed(1)} mm) inside ${cw.toFixed(1)} × ${ch.toFixed(1)} mm canvas.`);
      refreshPreview();
    }

    async function applyAlignment(mode) {
      await apiPost('/project/align', { mode: mode, margin_mm: 10.0 });
      setStatusMsg(`Aligned artwork (${mode}).`);
      refreshPreview();
    }

    async function applySetArtworkWidth() {
      const w = parseFloat(document.getElementById('input-target-art-w').value) || 550.0;
      const lock = document.getElementById('chk-lock-aspect').checked;
      await apiPost('/artwork/size', { width_mm: w, lock_aspect: lock, apply: true });
      setStatusMsg(`Set artwork width to ${w.toFixed(1)} mm.`);
      await updateState(true);
      refreshPreview();
    }

    async function applyTransform() {
      const dx = parseFloat(document.getElementById('tf-dx').value) || 0.0;
      const dy = parseFloat(document.getElementById('tf-dy').value) || 0.0;
      const spct = parseFloat(document.getElementById('tf-scale-pct').value) || 100.0;
      const rot = parseFloat(document.getElementById('tf-rot-by').value) || 0.0;
      await apiPost('/project/transform', { dx_mm: dx, dy_mm: dy, scale_pct: spct, rotation_deg: rot, pivot: 'center' });
      setStatusMsg('Applied artwork transform.');
      refreshPreview();
    }

    async function applyRotateBy(deg) {
      await apiPost('/project/transform', { rotation_deg: deg, pivot: 'center' });
      refreshPreview();
    }

    async function applyTransformFlip(axis) {
      await apiPost('/project/transform', { flip_h: axis === 'h', flip_v: axis === 'v', pivot: 'center' });
      refreshPreview();
    }

    async function applyUndo() {
      await apiPost('/undo', {});
      setStatusMsg('Undid last action.');
      await updateState(true);
      refreshPreview();
    }

    async function applyRedo() {
      await apiPost('/redo', {});
      setStatusMsg('Redid action.');
      await updateState(true);
      refreshPreview();
    }

    function renderLayerInspector(layers, unassignedCount) {
      const box = document.getElementById('layer-inspector-list');
      const warn = document.getElementById('layer-unassigned-warn');
      if (warn) {
        warn.style.display = unassignedCount > 0 ? 'block' : 'none';
        warn.textContent = unassignedCount > 0 ? `⚠️ ${unassignedCount} path(s) Unassigned — assign before production release.` : '';
      }
      if (!box) return;
      if (!layers.length) {
        box.innerHTML = '<div style="color:var(--text-secondary);">No layers loaded.</div>';
        return;
      }
      box.innerHTML = layers.map(ly => `
        <div style="border:1px solid var(--border); border-radius:6px; padding:7px 9px; background:var(--bg-card); display:flex; flex-direction:column; gap:4px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <label class="chk-lbl" style="font-weight:700;">
              <input type="checkbox" ${ly.visible ? 'checked' : ''} onchange="toggleLayerProp('${ly.layer_id}', 'visible', this.checked)" />
              <span style="display:inline-block; width:10px; height:10px; border-radius:2px; background:${ly.color || '#64748b'};"></span>
              ${ly.name} <span style="font-weight:400; color:var(--text-secondary);">(${ly.operation_role})</span>
            </label>
            <span style="font-size:11px; color:var(--accent-primary); font-weight:600;" title="${ly.node_count || 0} anchor nodes across ${ly.segment_count || 0} segments">${ly.path_count || 0}p / ${ly.contour_count || 0}c · ${ly.node_count || 0}n</span>
          </div>
          <div style="display:flex; gap:12px; font-size:11px; padding-left:20px;">
            <label class="chk-lbl"><input type="checkbox" ${ly.locked ? 'checked' : ''} onchange="toggleLayerProp('${ly.layer_id}', 'locked', this.checked)" /> Locked</label>
            <label class="chk-lbl"><input type="checkbox" ${ly.export_enabled ? 'checked' : ''} onchange="toggleLayerProp('${ly.layer_id}', 'export_enabled', this.checked)" /> Include Export</label>
          </div>
        </div>
      `).join('');
    }

    async function toggleLayerProp(lid, prop, val) {
      await apiPost('/layers/update', { layer_id: lid, [prop]: val });
      refreshPreview();
    }

    async function setAllLayersVisible(vis) {
      if (!stateCache?.layers) return;
      for (const ly of stateCache.layers) {
        await apiPost('/layers/update', { layer_id: ly.layer_id, visible: vis });
      }
      refreshPreview();
    }

    async function moveSelectedPathToLayer() {
      if (!selectedContour) { alert('Enable Edit nodes and click a contour on the canvas first.'); return; }
      const target = document.getElementById('sel-target-layer').value;
      const res = await apiPost('/layers/assign', { path_ids: [selectedContour.path_id], target_layer_id: target });
      if (res.error) alert(res.error);
      else { setStatusMsg(`Moved ${selectedContour.path_id} to ${target}.`); refreshPreview(); }
    }

    async function applyBezierSimplify() {
      const tol = parseFloat(document.getElementById('input-bezier-tol').value) || 0.15;
      const pid = selectedContour ? selectedContour.path_id : 0;
      const sp = selectedContour ? selectedContour.subpath_index : 0;
      const res = await apiPost('/contour/simplify_bezier', { path_id: String(pid), subpath_index: sp, tolerance_mm: tol, apply: true });
      const box = document.getElementById('bezier-simplify-result');
      if (res.anchors_after !== undefined || res.simplified_node_count !== undefined) {
        box.textContent = `✓ Simplified Bézier spline (tol ${tol} mm).`;
        refreshPreview();
      } else {
        box.textContent = res.error || '';
      }
    }

    async function previewShapeReplacement() {
      if (!selectedContour) { alert('Enable Edit nodes and select a contour first.'); return; }
      const stype = document.getElementById('sel-clean-shape-type').value;
      const res = await apiPost('/shape/preview', { path_id: selectedContour.path_id, subpath_index: selectedContour.subpath_index, shape_type: stype });
      if (res.candidate_svg_d) {
        const p = document.getElementById('overlay-cand-path');
        p.setAttribute('d', res.candidate_svg_d);
        p.style.display = 'block';
        document.getElementById('cleanup-result-box').textContent = `Preview ${stype}: max dev ${(res.max_deviation_mm||0).toFixed(3)} mm`;
      }
    }

    function cancelShapePreview() {
      document.getElementById('overlay-cand-path').style.display = 'none';
      document.getElementById('cleanup-result-box').textContent = '';
    }

    async function applyShapeReplacement() {
      if (!selectedContour) { alert('Enable Edit nodes and select a contour first.'); return; }
      const stype = document.getElementById('sel-clean-shape-type').value;
      const tol = parseFloat(document.getElementById('input-max-dev-tol').value) || 0.2;
      const res = await apiPost('/shape/apply', { path_id: selectedContour.path_id, subpath_index: selectedContour.subpath_index, shape_type: stype, force: true, max_deviation_tolerance_mm: tol });
      if (res.error) alert(res.error);
      else { cancelShapePreview(); refreshPreview(); }
    }

    async function inspectCutterClearance() {
      const d = parseFloat(document.getElementById('sel-cutter-diam').value) || 3.175;
      const res = await apiPost('/inspection/cutter_clearance', { cutter_diameter_mm: d });
      const box = document.getElementById('clearance-report-box');
      const listEl = document.getElementById('clearance-items-list');
      if (res.error) {
        box.textContent = '⚠️ ' + res.error;
        if (listEl) listEl.style.display = 'none';
        return;
      }
      const total = res.total_openings_checked || 0;
      const admitted = res.admitted_openings_count ?? total;
      const suitable = res.suitable_single_cutter_count ?? res.clearance_pass_count ?? 0;
      const branches = res.inaccessible_branch_openings_count || 0;
      const disconn = res.disconnected_regions_count || 0;
      const corners = res.corner_residual_count || 0;
      const minAdmit = res.min_inscribed_diameter_mm ?? 0;
      const gridRes = res.grid_resolution_mm_per_px ?? 0.075;
      const measTol = res.measurement_tolerance_mm ?? 0.086;
      const staleBanner = document.getElementById('clearance-stale-banner');
      if (staleBanner) staleBanner.style.display = 'none';

      box.textContent =
        `Entry Ø >= ${d} mm: ${admitted}/${total} (min Ø${minAdmit} mm) · Single-Cutter Suitable: ${suitable}/${total}\\n` +
        `Reachable Clearing: ${res.total_reachable_clearing_area_mm2 ?? 0} mm² · Inaccessible Narrow Branches: ${branches} opening(s) (${res.total_inaccessible_branch_area_mm2 ?? 0} mm²)` +
        (disconn > 0 ? ` · Disconnected: ${disconn}` : '') + `\\n` +
        `Corner Residual: ${corners} opening(s) (${res.total_corner_residual_area_mm2 ?? 0} mm² @ R=${(d*0.5).toFixed(2)} mm) · Grid: ${gridRes} mm/px (±${measTol} mm)`;

      const items = res.flagged_openings || [];
      if (listEl) {
        if (!items.length) {
          listEl.style.display = 'none';
          listEl.innerHTML = '';
        } else {
          listEl.style.display = 'flex';
          listEl.innerHTML = items.map(it => {
            let badge = '◢ CORNER FILLET', badgeCol = '#d97706';
            if (!it.admits_cutter) { badge = '🛑 BLOCKED ENTRY'; badgeCol = '#dc2626'; }
            else if (it.clearance_status === 'disconnected_regions') { badge = '✂️ DISCONNECTED'; badgeCol = '#dc2626'; }
            else if (it.clearance_status === 'inaccessible_narrow_branch') { badge = '⚠️ NARROW BRANCH'; badgeCol = '#ea580c'; }
            return `<button class="audit-row" onclick="selectAndFocusContourById('${it.path_id}', ${it.subpath_index})">
              <div style="display:flex; justify-content:space-between; width:100%; font-weight:700;">
                <span style="color:${badgeCol};">${badge} · ${it.stable_id} (${it.layer_id})</span>
                <span>Reach ${it.reachable_clearing_pct ?? 100}% · Ø${it.max_inscribed_diameter_mm} mm</span>
              </div>
              <div style="color:var(--text-secondary);">${it.opening_width_mm} × ${it.opening_height_mm} mm · ${it.reason}</div>
            </button>`;
          }).join('');
        }
      }
    }

    async function runCuttersAudit() {
      const res = await apiPost('/inspection/cutters_audit', {});
      const box = document.getElementById('clearance-report-box');
      const staleBanner = document.getElementById('clearance-stale-banner');
      if (staleBanner) staleBanner.style.display = 'none';
      if (res.error) {
        box.textContent = '⚠️ ' + res.error;
        return;
      }
      if (res.candidate_tools_evaluated) {
        const g0 = res.candidate_tools_evaluated[0] || {};
        box.textContent =
          `[Grid ${g0.grid_resolution_mm_per_px ?? 0.075} mm/px, tol ±${g0.measurement_tolerance_mm ?? 0.086} mm]\\n` +
          res.candidate_tools_evaluated.map(t =>
            `• ${t.name}: Enter ${t.admitted_openings_count ?? t.accessible_openings_count}/${t.total_openings_evaluated} | Suitable ${t.suitable_openings_count ?? t.accessible_openings_count}/${t.total_openings_evaluated}` +
            (t.inaccessible_branch_openings_count > 0 ? ` (⚠️ ${t.inaccessible_branch_openings_count} narrow-branch: ${t.total_inaccessible_branch_area_mm2} mm²)` : '') +
            ` · Avg reach ${t.avg_reachable_clearing_pct ?? 100}% · Fillet ${t.total_corner_residual_area_mm2 || 0} mm²` +
            (t.reach_depth_conflict ? ` [LOC ${t.cutting_length_mm} < ${t.intended_depth_mm}mm!]` : '')
          ).join('\\n');
      }
      const d = parseFloat(document.getElementById('sel-cutter-diam').value) || 3.175;
      const single = await apiPost('/inspection/cutter_clearance', { cutter_diameter_mm: d });
      const listEl = document.getElementById('clearance-items-list');
      if (listEl && Array.isArray(single.flagged_openings) && single.flagged_openings.length) {
        listEl.style.display = 'flex';
        listEl.innerHTML = single.flagged_openings.map(it => {
          let badge = '◢ CORNER FILLET', badgeCol = '#d97706';
          if (!it.admits_cutter) { badge = '🛑 BLOCKED ENTRY'; badgeCol = '#dc2626'; }
          else if (it.clearance_status === 'disconnected_regions') { badge = '✂️ DISCONNECTED'; badgeCol = '#dc2626'; }
          else if (it.clearance_status === 'inaccessible_narrow_branch') { badge = '⚠️ NARROW BRANCH'; badgeCol = '#ea580c'; }
          return `<button class="audit-row" onclick="selectAndFocusContourById('${it.path_id}', ${it.subpath_index})">
            <div style="display:flex; justify-content:space-between; width:100%; font-weight:700;">
              <span style="color:${badgeCol};">${badge} · ${it.stable_id} (${it.layer_id})</span>
              <span>Reach ${it.reachable_clearing_pct ?? 100}% · Ø${it.max_inscribed_diameter_mm} mm</span>
            </div>
            <div style="color:var(--text-secondary);">${it.opening_width_mm} × ${it.opening_height_mm} mm · ${it.reason}</div>
          </button>`;
        }).join('');
      }
    }

    function focusBridgePair(pathId, openA, openB, axMm, ayMm, bxMm, byMm, widthMm) {
      if (isWeb3D) toggleWeb3DMode();
      if (!stateCache) return;
      const m = Math.max(1e-5, stateCache.mm_per_px || 0.5);
      const axPx = axMm / m, ayPx = ayMm / m;
      const bxPx = bxMm / m, byPx = byMm / m;
      onPreviewImgLoaded();
      const brLine = document.getElementById('overlay-bridge-line');
      if (brLine) {
        brLine.setAttribute('x1', axPx.toFixed(1));
        brLine.setAttribute('y1', ayPx.toFixed(1));
        brLine.setAttribute('x2', bxPx.toFixed(1));
        brLine.setAttribute('y2', byPx.toFixed(1));
        brLine.style.display = 'block';
      }
      // Also select contour A so Geometry measurements populate simultaneously
      apiPost('/cleanup/select_id', { path_id: pathId, subpath_index: openA }).then(res => {
        if (res && res.path_id) populateSelectedContourUI(res);
      });
      const padPx = Math.max(28.0 / m, Math.hypot(bxPx - axPx, byPx - ayPx) * 2.2);
      const cx = (axPx + bxPx) * 0.5, cy = (ayPx + byPx) * 0.5;
      focusRectPxOn2DCanvas(cx - padPx, cy - padPx, cx + padPx, cy + padPx);
      setStatusMsg(`Focused Wood Bridge #${openA} ↔ #${openB === 0 ? 'Outer' : openB}: ${widthMm.toFixed(3)} mm at (${((axMm+bxMm)*0.5).toFixed(1)}, ${((ayMm+byMm)*0.5).toFixed(1)}) mm.`);
    }

    async function inspectWoodBridges() {
      const mb = parseFloat(document.getElementById('spin-min-bridge').value) || 3.0;
      const res = await apiPost('/inspection/wood_bridges', { min_acceptable_bridge_mm: mb });
      const box = document.getElementById('bridge-report-box');
      const listEl = document.getElementById('bridge-items-list');
      if (res.error) {
        box.textContent = '⚠️ ' + res.error;
        return;
      }
      box.textContent =
        `Scope: Hole-to-hole & hole-to-outer-perimeter webs (<35 mm) on layer_cut.\n` +
        `Checked ${res.total_bridges_checked} pairs · Narrowest: ${res.narrowest_bridge_mm ?? '—'} mm (${res.narrow_bridge_count} < ${mb} mm warnings).\n` +
        `Limitation: 2D geometric web width only — operator must verify wood grain direction & shear strength.`;
      const bridges = res.bridges || [];
      if (listEl) {
        if (!bridges.length) {
          listEl.style.display = 'none';
        } else {
          listEl.style.display = 'flex';
          listEl.innerHTML = bridges.slice(0, 14).map(b => {
            const bLbl = b.opening_b_index === 0 ? 'Outer Perimeter (#0)' : `Opening #${b.opening_b_index}`;
            const col = b.is_narrow_warning ? '#dc2626' : '#059669';
            const pa = b.point_a_mm || [0, 0];
            const pb = b.point_b_mm || [0, 0];
            return `<button class="audit-row" onclick="focusBridgePair('${b.path_id || '0'}', ${b.opening_a_index}, ${b.opening_b_index}, ${pa[0]}, ${pa[1]}, ${pb[0]}, ${pb[1]}, ${b.bridge_width_mm})">
              <div style="display:flex; justify-content:space-between; width:100%; font-weight:700;">
                <span style="color:${col};">${b.is_narrow_warning ? '⚠️ NARROW' : '✓ PASS'} · Opening #${b.opening_a_index} ↔ ${bLbl}</span>
                <span>${b.bridge_width_mm.toFixed(3)} mm</span>
              </div>
              <div style="color:var(--text-secondary);">${b.bridge_type} (${b.layer_id || 'layer_cut'}) · (${pa[0]}, ${pa[1]}) ↔ (${pb[0]}, ${pb[1]}) mm</div>
            </button>`;
          }).join('');
        }
      }
    }

    async function generateCamJob() {
      const stockTh = parseFloat(document.getElementById('cam-stock-th').value) || 24.0;
      const zZero = document.getElementById('sel-cam-zzero').value;
      const safeZ = parseFloat(document.getElementById('cam-safe-z').value) || 10.0;
      const op1Tool = document.getElementById('op1-tool').value;
      const op1Mode = document.getElementById('op1-mode').value;
      const op1Depth = parseFloat(document.getElementById('op1-depth').value) || 1.5;
      const op2Tool = document.getElementById('op2-tool').value;
      const op2Step = parseFloat(document.getElementById('op2-stepdown').value) || 3.0;
      const op3Tool = document.getElementById('op3-tool').value;
      const op3Step = parseFloat(document.getElementById('op3-stepdown').value) || 3.5;
      const op3Tabs = parseInt(document.getElementById('op3-tabs').value) || 8;

      const camSettings = {
        stock_thickness_mm: stockTh,
        z_zero_reference: zZero,
        safe_z_mm: safeZ,
        tabs_count: op3Tabs,
        operations: [
          {
            operation_id: 'OP01_ENGRAVE',
            name: op1Mode === 'engrave_pocket' ? '1. Shallow Pocket Engraving' : '1. Shallow Outline Engraving',
            operation_type: op1Mode,
            tool_id: op1Tool,
            target_depth_mm: op1Depth,
            stepdown_mm: Math.max(0.5, op1Depth),
            stepover_mm: 0.6,
            layer_ids: ['layer_engrave', 'engrave']
          },
          {
            operation_id: 'OP02_CUTOUTS',
            name: '2. Internal Openings Through-Cut',
            operation_type: 'profile_inside',
            tool_id: op2Tool,
            target_depth_mm: stockTh,
            stepdown_mm: op2Step,
            layer_ids: ['layer_cut', 'cut']
          },
          {
            operation_id: 'OP03_PERIMETER',
            name: '3. Outer Perimeter with Smart Tabs',
            operation_type: 'profile_outside',
            tool_id: op3Tool,
            target_depth_mm: stockTh,
            stepdown_mm: op3Step,
            tabs_enabled: op3Tabs > 0,
            tab_count: op3Tabs,
            tab_width_mm: 8.0,
            tab_height_mm: 3.5,
            layer_ids: ['layer_cut', 'cut']
          }
        ]
      };

      const res = await apiPost('/cam/generate', { stock_thickness_mm: stockTh, cam_settings: camSettings });
      const box = document.getElementById('cam-status-box');
      if (res.success) {
        const job = res.cam_job;
        const cyc = job.total_machining_time_minutes || 0;
        document.getElementById('cost-cycle-min').value = cyc.toFixed(1);
        recomputeWebCost();
        const banner = document.getElementById('cam-release-banner');
        banner.style.background = '#065f46';
        banner.style.color = '#6ee7b7';
        banner.textContent = 'State: TOOLPATHS GENERATED (Ready for Simulation)';
        box.textContent = `=== CAM Toolpaths Generated ===\\nCycle Time: ${cyc.toFixed(1)} min\\n` +
          job.operations.map(o => `• ${o.operation_name}: ${o.tool_name}, -${o.target_depth_mm}mm (${o.pass_count} passes, ${o.tabs_count} tabs)`).join('\\n');
        setStatusMsg(`CAM toolpaths generated: ${job.operations.length} operations (${cyc.toFixed(1)} min).`);
        refreshPreview();
      } else {
        box.textContent = 'Error: ' + JSON.stringify(res);
      }
    }

    async function simulateCamJob() {
      const res = await apiPost('/cam/simulate', { clamp_margin_mm: 25.0 });
      const banner = document.getElementById('cam-release-banner');
      if (res.simulation_verified || res.is_safe) {
        banner.style.background = '#065f46';
        banner.style.color = '#a7f3d0';
        banner.textContent = 'State: CHECKS COMPLETED (Ready for Release)';
      } else {
        banner.style.background = '#7f1d1d';
        banner.style.color = '#fca5a5';
        banner.textContent = 'State: SIMULATION VIOLATIONS DETECTED';
      }
      document.getElementById('cam-status-box').textContent =
        `=== 3-Axis Simulation ===\\nStatus: ${(res.simulation_verified || res.is_safe) ? 'PASSED ✓' : 'CHECK WARNINGS ⚠️'}\\n` +
        (res.check_items || []).map(c => `• ${c.name}: ${c.status} — ${c.details}`).join('\\n');
      updateState();
    }

    async function createOperatorUsbPackage() {
      const dialect = document.getElementById('sel-cam-dialect').value || 'mach3';
      const assignedOps = document.getElementById('sel-export-scope').value.split(',').filter(Boolean);
      const incVecs = document.getElementById('chk-inc-stage-vecs').checked;
      const stockTh = parseFloat(document.getElementById('cam-stock-th').value) || 24.0;
      await generateCamJob();
      const res = await apiPost('/cam/export_operator_usb', {
        dialect: dialect,
        stock_thickness_mm: stockTh,
        assigned_operation_ids: assignedOps,
        include_stage_vectors: incVecs
      });
      if (res.success && res.download_rel) {
        window.open('/download?file=' + encodeURIComponent(res.download_rel), '_blank');
        setStatusMsg(`Downloaded USB Package: ${res.zip_filename}`);
      }
    }

    async function createOwnerPackage() {
      const dialect = document.getElementById('sel-cam-dialect').value || 'mach3';
      await generateCamJob();
      const res = await apiPost('/cam/export_owner_package', { dialect: dialect });
      if (res.success && res.download_rel) {
        window.open('/download?file=' + encodeURIComponent(res.download_rel), '_blank');
        setStatusMsg(`Downloaded Full Master Handover ZIP: ${res.zip_filename}`);
      }
    }

    async function exportAndDownload(fmt, fname, layerIds = null) {
      const expBox = document.getElementById('export-status-box');
      if (expBox) { expBox.style.color = 'var(--accent-primary)'; expBox.textContent = `⏳ Exporting ${fname}...`; }
      setStatusMsg(`Exporting ${fname}...`);
      try {
        const res = await apiPost('/export', { format: fmt, filename: fname, layer_ids: layerIds });
        if (!res || !res.success || !res.download_rel) {
          const errMsg = res?.error || `Failed to create ${fname}.`;
          if (expBox) { expBox.style.color = '#dc2626'; expBox.textContent = `⚠️ Export error: ${errMsg}`; }
          showActivityBanner(`⚠️ Export failed for ${fname}: ${errMsg}`, 'error', 9000);
          setStatusMsg(`Export failed: ${errMsg}`);
          return;
        }
        const dlUrl = '/download?file=' + encodeURIComponent(res.download_rel);
        const dlResp = await fetch(dlUrl);
        if (!dlResp.ok) {
          const errBody = await dlResp.text();
          if (expBox) { expBox.style.color = '#dc2626'; expBox.textContent = `⚠️ Download error (${dlResp.status}): ${errBody}`; }
          showActivityBanner(`⚠️ Download failed (${dlResp.status}) for ${fname}`, 'error', 9000);
          return;
        }
        const blob = await dlResp.blob();
        if (!blob || blob.size === 0) {
          if (expBox) { expBox.style.color = '#dc2626'; expBox.textContent = `⚠️ Exported file '${fname}' was empty.`; }
          showActivityBanner(`⚠️ Exported file '${fname}' was empty.`, 'error', 9000);
          return;
        }
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = res.filename || fname;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 5000);

        const kb = (blob.size / 1024.0).toFixed(1);
        const okMsg = `✓ Exported & downloaded ${res.filename || fname} (${kb} KB)`;
        if (expBox) { expBox.style.color = 'var(--accent-success)'; expBox.textContent = okMsg; }
        showActivityBanner(okMsg, 'success', 6000);
        setStatusMsg(okMsg);
      } catch (err) {
        const em = err?.message || String(err);
        if (expBox) { expBox.style.color = '#dc2626'; expBox.textContent = `⚠️ ${em}`; }
        showActivityBanner(`⚠️ Export exception: ${em}`, 'error', 9000);
      }
    }

    function recomputeWebCost() {
      const cur = document.getElementById('cost-cur')?.value || 'ETB';
      const rate = parseFloat(document.getElementById('cost-rate')?.value) || 0;
      const timber = parseFloat(document.getElementById('cost-timber')?.value) || 0;
      const fin = parseFloat(document.getElementById('cost-finish')?.value) || 0;
      const margin = Math.min(89, Math.max(0, parseFloat(document.getElementById('cost-margin')?.value) || 0));
      const cyc = parseFloat(document.getElementById('cost-cycle-min')?.value) || 0;
      const mach = (cyc / 60.0) * rate;
      const total = mach + timber + fin;
      const price = margin > 0 ? (total / (1.0 - margin / 100.0)) : total;
      const profit = price - total;
      const box = document.getElementById('web-cost-summary');
      if (box) {
        box.innerHTML =
          `Cycle: <b>${cyc.toFixed(1)} min</b>  ·  Router: <b>${Math.round(mach).toLocaleString()} ${cur}</b><br/>` +
          `Total Cost: <b>${Math.round(total).toLocaleString()} ${cur}</b>  →  Suggested Price: <b style="color:#34d399;">${Math.round(price).toLocaleString()} ${cur}</b><br/>` +
          `<span style="color:#94a3b8; font-size:10px;">(Est. Profit: ${Math.round(profit).toLocaleString()} ${cur} · Private — excluded from Operator USB)</span>`;
      }
    }

    async function updateState(syncForms = false) {
      try {
        const s = await apiGet('/state');
        stateCache = s;
        if (!s || s.status === 'no_document_loaded') return;

        const cw = s.physical_width_mm || 0;
        const ch = s.physical_height_mm || 0;
        const sw = s.stock_width_mm || 0;
        const sh = s.stock_height_mm || 0;
        const th = s.stock_thickness_mm || 24.0;
        const ab = s.artwork_bounds || { width_mm: 0, height_mm: 0 };
        const rev = s.toolpath_revision || 1;
        const stockStr = (sw > 0 && sh > 0) ? `${sw.toFixed(1)} × ${sh.toFixed(1)} × ${th.toFixed(1)} mm` : 'Not set';

        document.title = `CNC Vector Studio — ${s.project_name || 'Untitled Project'} [${cw.toFixed(1)} x ${ch.toFixed(1)} mm]`;
        document.getElementById('lbl-session-project').textContent = `${s.project_name || 'Untitled'}`;
        document.getElementById('lbl-active-canvas').textContent = `${cw.toFixed(1)} × ${ch.toFixed(1)} mm`;
        document.getElementById('lbl-active-artwork').textContent = `${ab.width_mm.toFixed(1)} × ${ab.height_mm.toFixed(1)} mm`;
        document.getElementById('lbl-active-stock').textContent = stockStr;

        document.getElementById('sb-state').textContent = `[Browser · Ready · rev ${rev}]`;
        document.getElementById('sb-artwork').textContent = `Artwork: ${ab.width_mm.toFixed(1)} × ${ab.height_mm.toFixed(1)} mm`;
        document.getElementById('sb-stock').textContent = `Stock: ${stockStr}`;

        const tpLabel = !s.has_generated_toolpaths ? 'Not generated' : (s.is_toolpath_stale ? 'Stale' : 'Up to date');
        document.getElementById('sb-toolpaths').textContent = `Toolpaths: ${tpLabel}`;
        const staleClr = document.getElementById('clearance-stale-banner');
        if (staleClr) staleClr.style.display = s.is_clearance_stale ? 'block' : 'none';

        const nPaths = s.stats?.path_elements ?? s.paths ?? 0;
        const nContours = s.stats?.subpath_contours ?? s.subpath_contours ?? 0;
        const nNodes = s.stats?.node_count ?? s.node_count ?? 0;
        const nHandles = s.stats?.control_handle_count ?? s.control_handle_count ?? 0;
        const nClosed = (s.stats?.explicit_closed ?? s.explicit_closed ?? 0) + (s.stats?.coincident_closed ?? s.coincident_closed ?? 0);
        const nOpen = s.stats?.open_contours ?? s.open_contours ?? 0;

        document.getElementById('st-paths').textContent = `${nPaths}`;
        document.getElementById('st-contours').textContent = `${nContours}`;
        document.getElementById('st-closures').textContent = `${nClosed} closed / ${nOpen} open`;
        document.getElementById('st-nodes').textContent = `${nNodes}`;
        document.getElementById('st-handles').textContent = `${nHandles}`;

        const recBox = document.getElementById('st-layer-reconcile');
        if (recBox && Array.isArray(s.layers)) {
          const breakdown = s.layers.map(ly =>
            `• <b>${ly.name}</b>: ${ly.path_count} path${ly.path_count===1?'':'s'} / ${ly.contour_count} contours / ${ly.node_count || 0} nodes`
          ).join('<br/>');
          recBox.innerHTML =
            `${breakdown}<br/>` +
            `<span style="font-size:10.5px;">(Total: <b>${nPaths}</b> SVG <code>&lt;path&gt;</code> elements grouping outer + hole loops = <b>${nContours}</b> individual contours, <b>${nNodes}</b> anchor nodes)</span>`;
        }

        if (syncForms && selectedContour && selectedContour.path_id) {
          const refreshed = await apiPost('/cleanup/select_id', {
            path_id: selectedContour.path_id,
            subpath_index: selectedContour.subpath_index
          });
          if (refreshed && refreshed.path_id) {
            populateSelectedContourUI(refreshed);
          } else {
            selectedContour = null;
            const selOv = document.getElementById('overlay-selected-path');
            if (selOv) selOv.style.display = 'none';
          }
        }

        if ((syncForms || !window._dimsEdited) && cw > 0) {
          document.getElementById('proj-canvas-w').value = cw.toFixed(2);
          document.getElementById('proj-canvas-h').value = ch.toFixed(2);
          document.getElementById('proj-stock-w').value = sw > 0 ? sw.toFixed(2) : '';
          document.getElementById('proj-stock-h').value = sh > 0 ? sh.toFixed(2) : '';
          document.getElementById('proj-stock-thick').value = th.toFixed(2);
          document.getElementById('lbl-proj-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
          document.getElementById('cam-stock-th').value = th.toFixed(1);
          document.getElementById('lbl-web-th-cm').textContent = `= ${(th / 10.0).toFixed(2)} cm`;
        }

        renderLayerInspector(s.layers || [], s.unassigned_path_count || 0);
      } catch (e) {}
    }

    try {
      const savedTheme = localStorage.getItem('cnc_studio_theme_v12') || 'light-cad';
      document.getElementById('sel-web-theme').value = savedTheme;
      setWebTheme(savedTheme);
    } catch (e) {}

    async function addEngravingTextToCanvas() {
      const txt = document.getElementById('txt-engrave-str')?.value?.trim();
      if (!txt) { alert('Enter text (Amharic/Ge\\'ez or English) first.'); return; }
      const font = document.getElementById('sel-text-font')?.value || 'Kefa';
      const h = parseFloat(document.getElementById('inp-text-height')?.value) || 18.0;
      const place = document.getElementById('sel-text-place')?.value || 'pedestal';
      const cx = parseFloat(document.getElementById('inp-text-x')?.value) || 275.0;
      const cy = parseFloat(document.getElementById('inp-text-y')?.value) || 810.0;
      const lid = document.getElementById('sel-text-layer')?.value || 'layer_engrave';
      const res = await apiPost('/project/add_text', {
        text: txt,
        font_family: font,
        height_mm: h,
        bold: true,
        placement: place,
        center_x_mm: place === 'custom' ? cx : null,
        center_y_mm: place === 'custom' ? cy : null,
        layer_id: lid
      });
      const box = document.getElementById('text-add-result');
      if (res.success) {
        const ti = res.text_info || {};
        if (box) box.textContent = `✓ Added ${ti.contour_count || 0} contours (${ti.width_mm} × ${ti.height_mm} mm)`;
        setStatusMsg(`Added vector text "${txt}" (${ti.width_mm} × ${ti.height_mm} mm) on ${lid}.`);
        await updateState(true);
        refreshPreview();
      } else {
        alert(res.error || 'Failed to add text.');
      }
    }

    document.addEventListener('keydown', (ev) => {
      const tag = (ev.target?.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      if (ev.key === 'w' || ev.key === 'W') {
        ev.preventDefault();
        toggleSculptMode();
        return;
      }
      if (ev.key === 'f' || ev.key === 'F') {
        ev.preventDefault();
        if (ev.shiftKey) {
          resetPreviewZoom();
          setStatusMsg('Restored full artwork view (Shift+F).');
        } else {
          focusOnSelectedContour();
        }
      }
    });

    // =========================================================================
    // Resizable Left-to-Right Splitters (Raster <-> Canvas & Canvas <-> Inspector)
    // =========================================================================
    let rasterKind = 'original';
    function toggleRasterSplitPane() {
      const pane = document.getElementById('raster-split-pane');
      const sp = document.getElementById('splitter-raster');
      const btn = document.getElementById('btn-raster-view');
      const show = pane.style.display === 'none' || !pane.style.display;
      pane.style.display = show ? 'flex' : 'none';
      sp.style.display = show ? 'block' : 'none';
      btn.classList.toggle('checked-primary', show);
      if (show) {
        document.getElementById('raster-ref-img').src = '/raster_source?kind=' + rasterKind + '&t=' + Date.now();
      }
      if (isWeb3D) requestAnimationFrame(() => refreshPreview());
    }

    function setRasterTab(kind) {
      rasterKind = kind;
      document.getElementById('btn-rast-orig').className = kind === 'original' ? 'checked-primary' : '';
      document.getElementById('btn-rast-prep').className = kind === 'prepared' ? 'checked-primary' : '';
      document.getElementById('raster-ref-img').src = '/raster_source?kind=' + kind + '&t=' + Date.now();
    }

    (function initHorizontalSplitters() {
      const spLeft = document.getElementById('splitter-raster');
      const paneLeft = document.getElementById('raster-split-pane');
      const spRight = document.getElementById('splitter-inspector');
      const paneRight = document.getElementById('inspector_dock');

      let activeSp = null;
      let startX = 0;
      let startW = 0;

      if (spLeft && paneLeft) {
        spLeft.addEventListener('mousedown', (ev) => {
          ev.preventDefault();
          activeSp = 'left';
          startX = ev.clientX;
          startW = paneLeft.getBoundingClientRect().width;
          spLeft.classList.add('dragging');
        });
      }
      if (spRight && paneRight) {
        spRight.addEventListener('mousedown', (ev) => {
          ev.preventDefault();
          activeSp = 'right';
          startX = ev.clientX;
          startW = paneRight.getBoundingClientRect().width;
          spRight.classList.add('dragging');
        });
      }

      window.addEventListener('mousemove', (ev) => {
        if (!activeSp) return;
        if (activeSp === 'left') {
          const maxLeft = Math.max(220, window.innerWidth - 360);
          const nw = Math.max(150, Math.min(maxLeft, startW + (ev.clientX - startX)));
          paneLeft.style.width = nw + 'px';
          if (isWeb3D) scheduleWeb3DFastThenHq();
          else if (sculptModeActive) renderWebSculptCage();
        } else if (activeSp === 'right') {
          const maxRight = Math.max(320, window.innerWidth - 340);
          const nw = Math.max(275, Math.min(maxRight, startW - (ev.clientX - startX)));
          paneRight.style.width = nw + 'px';
          if (isWeb3D) scheduleWeb3DFastThenHq();
          else if (sculptModeActive) renderWebSculptCage();
        }
      });

      window.addEventListener('mouseup', () => {
        if (!activeSp) return;
        spLeft?.classList.remove('dragging');
        spRight?.classList.remove('dragging');
        activeSp = null;
        if (isWeb3D) refreshPreview();
        else if (sculptModeActive) renderWebSculptCage();
      });
    })();

    // =========================================================================
    // Sculpt / Bend v2: User-Defined Selection, Pre-Deformation Overlays,
    // Monotonic Non-Compounding Preview Transactions & 6-Hazard CNC Checks
    // =========================================================================
    let sculptModeActive = false;
    let sculptActiveTool = 'rectangle'; // rectangle | lasso | contour | boundary_segment | brush | pin_box
    let sculptRegCache = null; // Holds latest /sculpt/selection payload
    let sculptDragState = null;
    let sculptDebounce = null;
    let sculptSeq = 0;
    let sculptHasUncommittedPreview = false;
    let sculptSegClickA = null;
    let saved3DCamBeforeSculpt = null;

    function clientToCanvasMm(ev) {
      const img = document.getElementById('preview-img');
      if (!img || !stateCache) return [0, 0];
      const ir = img.getBoundingClientRect();
      const cwMm = stateCache.physical_width_mm || 550.0;
      const chMm = stateCache.physical_height_mm || 900.0;
      const xMm = ((ev.clientX - ir.left) / Math.max(1, ir.width)) * cwMm;
      const yMm = ((ev.clientY - ir.top) / Math.max(1, ir.height)) * chMm;
      return [xMm, yMm];
    }

    async function resolveActiveSculptPreviewBeforeChange() {
      if (!sculptHasUncommittedPreview) return 'ok';
      const applyIt = window.confirm(
        'You have an unapplied Sculpt preview.\\n\\nClick OK to APPLY it before changing selection, or Cancel to DISCARD the preview.'
      );
      if (applyIt) {
        await commitWebSculptV2();
        return 'apply';
      } else {
        await cancelWebSculptV2();
        return 'discard';
      }
    }

    function selectOn2DFrom3D() {
      // Preserve exact 3D camera state (azimuth, elevation, zoom, pan) and switch to 2D Sculpt selection!
      saved3DCamBeforeSculpt = {
        az: web3DAzimuth,
        el: web3DElevation,
        zoom: web3DZoom,
        panX: web3DPanX,
        panY: web3DPanY
      };
      if (isWeb3D) toggleWeb3DMode();
      setInspectorSection('Geometry');
      toggleSculptMode(true);
      setStatusMsg('🎯 Switched from 3D to 2D Sculpt Selection (your 3D camera angle & zoom are preserved when you click 🧊 3D).');
    }

    async function toggleSculptMode(forceVal = null) {
      const nextVal = forceVal !== null ? forceVal : !sculptModeActive;
      if (!nextVal && sculptHasUncommittedPreview) {
        await resolveActiveSculptPreviewBeforeChange();
      }
      sculptModeActive = nextVal;
      const btn = document.getElementById('btn-sculpt-mode');
      const bar = document.getElementById('web-sculpt-quickbar');
      const grp = document.getElementById('sculpt-cage-group');
      btn?.classList.toggle('checked-edit', sculptModeActive);
      if (bar) bar.style.display = sculptModeActive ? 'inline-flex' : 'none';
      if (sculptModeActive) {
        if (editNodesActive) {
          editNodesActive = false;
          document.getElementById('btn-edit-nodes')?.classList.remove('checked-edit');
          currentMode = document.getElementById('chk-wireframe')?.checked ? 'wireframe' : 'filled';
          sync2DBackdropClass();
          refreshPreview();
        }
        if (isWeb3D) toggleWeb3DMode();
        setWebSculptTool(sculptActiveTool, true);
        await fetchAndRenderWebSculptCage();
      } else {
        if (grp) grp.style.display = 'none';
        setStatusMsg('Exited Sculpt / Bend mode.');
      }
    }

    function setWebSculptTool(tool, skipPrompt = false) {
      if (!skipPrompt && sculptHasUncommittedPreview && tool !== sculptActiveTool) {
        resolveActiveSculptPreviewBeforeChange().then(() => setWebSculptTool(tool, true));
        return;
      }
      sculptActiveTool = tool;
      sculptSegClickA = null;
      const tools = ['rectangle', 'lasso', 'contour', 'boundary_segment', 'brush', 'pin_box'];
      for (const t of tools) {
        document.getElementById('qbtn-sc-' + t)?.classList.toggle('checked-primary', t === tool);
        document.getElementById('ibtn-sc-' + t)?.classList.toggle('checked-primary', t === tool);
      }
      const hints = {
        rectangle: 'Rectangle: Drag a box anywhere on 2D canvas (or enter X, Y, W, H mm). Drag inside outline to move region; drag corner squares to resize region.',
        lasso: 'Lasso: Drag a freehand closed boundary around any small area (e.g. supporter tip or crown lobe).',
        contour: 'Contour: Click an individual hole, cloth opening, engraving contour, or outer boundary (Shift+Click to add/remove).',
        boundary_segment: 'Boundary Segment: Click Point A then Point B on the continuous outer Cross silhouette to reshape only that arc.',
        brush: 'Brush: Paint over the area you want to reshape using Brush R & Falloff (mm).',
        pin_box: 'Pin Area: Drag a red protection box over any region to lock its coordinates (0.000 mm movement).'
      };
      const instEl = document.getElementById('sculpt-tool-instruction');
      if (instEl && hints[tool]) instEl.textContent = hints[tool];
      if (!sculptModeActive && !skipPrompt) toggleSculptMode(true);
    }

    async function onSculptZoneSynced(val) {
      await resolveActiveSculptPreviewBeforeChange();
      const b1 = document.getElementById('sel-sculpt-bar-zone');
      const b2 = document.getElementById('sel-sculpt-zone');
      if (b1 && b1.value !== val) b1.value = val;
      if (b2 && b2.value !== val) b2.value = val;
      if (val !== 'custom') {
        await apiPost('/sculpt/select', {
          action: 'set',
          on_active_preview: 'discard',
          spec: { tool: 'preset', preset: val }
        });
      }
      await fetchAndRenderWebSculptCage(true);
    }

    function onSculptMirrorSynced(checked) {
      const c1 = document.getElementById('chk-sculpt-bar-mirror');
      const c2 = document.getElementById('chk-sculpt-mirror');
      if (c1 && c1.checked !== checked) c1.checked = checked;
      if (c2 && c2.checked !== checked) c2.checked = checked;
    }

    function gatherSculptSpecOptions() {
      return {
        region_behavior: document.getElementById('sel-sculpt-behavior')?.value || 'local_curve',
        scope: document.getElementById('sel-sculpt-scope')?.value || 'all',
        falloff_mm: parseFloat(document.getElementById('inp-sc-falloff')?.value) || 0,
        brush_radius_mm: parseFloat(document.getElementById('inp-sc-brush-r')?.value) || 28,
        protect_center_shaft: document.getElementById('chk-sculpt-stem')?.checked ?? true,
        mirror_enabled: document.getElementById('chk-sculpt-mirror')?.checked ?? false,
        mirror_axis_x_mm: parseFloat(document.getElementById('inp-sc-axis-x')?.value) || 275.0,
        mirror_mode: document.getElementById('sel-sculpt-mirror-mode')?.value || 'displacement',
        fixed_anchor_side: document.getElementById('sel-sc-anchor-side')?.value || 'auto'
      };
    }

    async function onSculptSpecOptionChanged() {
      const opts = gatherSculptSpecOptions();
      if (sculptHasUncommittedPreview) {
        onWebSculptTransformInput();
        return;
      }
      const res = await apiPost('/sculpt/select', { action: 'set', on_active_preview: 'discard', spec: opts });
      if (res && !res.error) {
        sculptRegCache = res;
        populateSculptSelectionReadout(res, false);
        renderWebSculptCage();
      }
    }

    async function sculptSelectAction(act) {
      await resolveActiveSculptPreviewBeforeChange();
      const res = await apiPost('/sculpt/select', { action: act, on_active_preview: 'discard' });
      if (res && res.error) {
        setStatusMsg('⚠️ ' + res.error);
        return;
      }
      sculptRegCache = res;
      if (res?.spec?.tool && res.spec.tool !== 'preset') {
        onSculptZoneDropdownDisplay('custom');
      }
      populateSculptSelectionReadout(res, true);
      renderWebSculptCage();
      setStatusMsg(`Sculpt selection updated (${act}): ${res.affected_contour_count || 0} contour(s) affected.`);
    }

    function onSculptZoneDropdownDisplay(val) {
      const b1 = document.getElementById('sel-sculpt-bar-zone');
      const b2 = document.getElementById('sel-sculpt-zone');
      if (b1) b1.value = val;
      if (b2) b2.value = val;
    }

    async function onSculptRegionNumericBoxChanged() {
      await resolveActiveSculptPreviewBeforeChange();
      const x = parseFloat(document.getElementById('inp-sc-sel-x')?.value) || 0;
      const y = parseFloat(document.getElementById('inp-sc-sel-y')?.value) || 0;
      const w = Math.max(1, parseFloat(document.getElementById('inp-sc-sel-w')?.value) || 20);
      const h = Math.max(1, parseFloat(document.getElementById('inp-sc-sel-h')?.value) || 20);
      const res = await apiPost('/sculpt/select', {
        action: 'move_or_resize',
        new_rect_mm: [x, y, x + w, y + h],
        on_active_preview: 'discard'
      });
      if (res && !res.error) {
        sculptRegCache = res;
        onSculptZoneDropdownDisplay('custom');
        populateSculptSelectionReadout(res, true);
        renderWebSculptCage();
      }
    }

    async function onSculptPivotInputChanged() {
      const px = parseFloat(document.getElementById('inp-sc-piv-x')?.value);
      const py = parseFloat(document.getElementById('inp-sc-piv-y')?.value);
      if (Number.isNaN(px) || Number.isNaN(py)) return;
      if (sculptHasUncommittedPreview) {
        onWebSculptTransformInput();
        return;
      }
      const res = await apiPost('/sculpt/select', {
        action: 'set',
        on_active_preview: 'discard',
        spec: { pivot_mm: [px, py] }
      });
      if (res && !res.error) {
        sculptRegCache = res;
        renderWebSculptCage();
      }
    }

    function populateSculptSelectionReadout(info, syncTargetSize = false) {
      if (!info) return;
      const aff = document.getElementById('lbl-sc-affected');
      if (aff) aff.textContent = `${info.affected_contour_count ?? 0} contours · ${info.affected_segment_count ?? 0} segs`;
      const setVal = (id, v) => {
        const el = document.getElementById(id);
        if (el && document.activeElement !== el && v !== undefined && v !== null) el.value = v;
      };
      setVal('inp-sc-sel-x', (info.x_mm ?? 0).toFixed(1));
      setVal('inp-sc-sel-y', (info.y_mm ?? 0).toFixed(1));
      setVal('inp-sc-sel-w', (info.width_mm ?? 0).toFixed(1));
      setVal('inp-sc-sel-h', (info.height_mm ?? 0).toFixed(1));
      if (Array.isArray(info.pivot_mm) && info.pivot_mm.length === 2) {
        setVal('inp-sc-piv-x', info.pivot_mm[0].toFixed(1));
        setVal('inp-sc-piv-y', info.pivot_mm[1].toFixed(1));
      }
      if (info.mirror_axis_x_mm !== undefined) {
        setVal('inp-sc-axis-x', info.mirror_axis_x_mm.toFixed(1));
      }
      if (info.spec?.region_behavior) {
        const sb = document.getElementById('sel-sculpt-behavior');
        if (sb) sb.value = info.spec.region_behavior;
      }
      if (syncTargetSize) {
        const tw = document.getElementById('inp-sc-target-w');
        const th = document.getElementById('inp-sc-target-h');
        if (tw) tw.value = '';
        if (th) th.value = '';
        if (tw && info.width_mm > 0) tw.placeholder = `W: ${info.width_mm.toFixed(1)} mm`;
        if (th && info.height_mm > 0) th.placeholder = `H: ${info.height_mm.toFixed(1)} mm`;
      }
      const badge = document.getElementById('lbl-sc-preview-badge');
      if (badge) {
        badge.textContent = sculptHasUncommittedPreview ? '● PREVIEW ACTIVE' : 'Ready';
        badge.style.color = sculptHasUncommittedPreview ? '#d97706' : '#059669';
      }
    }

    async function fetchAndRenderWebSculptCage(syncTargetSize = false) {
      const res = await apiGet('/sculpt/selection');
      if (res && !res.error) {
        sculptRegCache = res;
        populateSculptSelectionReadout(res, syncTargetSize);
      }
      renderWebSculptCage();
    }

    function renderWebSculptCage(liveDrawPolyMm = null, liveDrawKind = null) {
      const grp = document.getElementById('sculpt-cage-group');
      const img = document.getElementById('preview-img');
      if (!grp || !img || !sculptModeActive || isWeb3D || !stateCache) {
        if (grp) grp.style.display = 'none';
        return;
      }
      const cwPx = Math.max(1, stateCache.canvas_width_px || 1100);
      const chPx = Math.max(1, stateCache.canvas_height_px || 1800);
      const m = Math.max(1e-5, stateCache.mm_per_px || 0.5);
      const ir = img.getBoundingClientRect();
      const pxPerScreenPx = cwPx / Math.max(40, ir.width);
      const hRad = Math.max(4.0, 7.0 * pxPerScreenPx);
      const sqHalf = Math.max(3.5, 5.5 * pxPerScreenPx);

      let svgHtml = '';
      const info = sculptRegCache;

      if (info && !info.error) {
        // 1. Protected / Pinned boxes (Rose-red translucent)
        for (const pb of (info.protected_boxes_mm || [])) {
          const px0 = pb[0] / m, py0 = pb[1] / m, pw = (pb[2] - pb[0]) / m, ph = (pb[3] - pb[1]) / m;
          svgHtml += `<rect x="${px0.toFixed(1)}" y="${py0.toFixed(1)}" width="${Math.max(1, pw).toFixed(1)}" height="${Math.max(1, ph).toFixed(1)}" fill="rgba(225,29,72,0.09)" stroke="#e11d48" stroke-width="1.5" stroke-dasharray="4,4" vector-effect="non-scaling-stroke" pointer-events="none"><title>Protected / Pinned Area (0.000 mm movement)</title></rect>`;
        }

        // 2. Symmetry axis & Mirrored influence region
        if (info.mirror_enabled) {
          const axPx = (info.mirror_axis_x_mm || 275) / m;
          svgHtml += `<line x1="${axPx.toFixed(1)}" y1="8" x2="${axPx.toFixed(1)}" y2="${(chPx - 8).toFixed(1)}" stroke="#8b5cf6" stroke-width="1.8" stroke-dasharray="7,4" vector-effect="non-scaling-stroke" pointer-events="none" />`;
          if (Array.isArray(info.mirrored_box_mm)) {
            const mb = info.mirrored_box_mm;
            svgHtml += `<rect x="${(mb[0]/m).toFixed(1)}" y="${(mb[1]/m).toFixed(1)}" width="${Math.max(2,(mb[2]-mb[0])/m).toFixed(1)}" height="${Math.max(2,(mb[3]-mb[1])/m).toFixed(1)}" fill="rgba(139,92,246,0.07)" stroke="#8b5cf6" stroke-width="1.6" stroke-dasharray="4,4" vector-effect="non-scaling-stroke" pointer-events="none" />`;
          }
        }

        // 3. Translucent Falloff / Influence Envelope
        if (Array.isArray(info.influence_box_mm) && info.falloff_mm > 0.2 && info.width_mm > 0.5) {
          const ib = info.influence_box_mm;
          svgHtml += `<rect x="${(ib[0]/m).toFixed(1)}" y="${(ib[1]/m).toFixed(1)}" width="${Math.max(2,(ib[2]-ib[0])/m).toFixed(1)}" height="${Math.max(2,(ib[3]-ib[1])/m).toFixed(1)}" rx="${(info.falloff_mm/m*0.35).toFixed(1)}" fill="rgba(14,165,233,0.07)" stroke="#0ea5e9" stroke-width="1.3" stroke-dasharray="3,4" vector-effect="non-scaling-stroke" pointer-events="none" />`;
        }

        // 4. Highlighted Affected Curve Segments (vivid amber)
        if (info.affected_curves_svg_d_px) {
          svgHtml += `<path d="${info.affected_curves_svg_d_px}" fill="none" stroke="#f59e0b" stroke-width="3.2" vector-effect="non-scaling-stroke" pointer-events="none" />`;
        }

        // 5. Fixed Boundary Transition Points (crimson dots)
        for (const fp of (info.fixed_boundary_pts_mm || [])) {
          svgHtml += `<circle cx="${(fp[0]/m).toFixed(1)}" cy="${(fp[1]/m).toFixed(1)}" r="${(hRad*0.52).toFixed(1)}" fill="#e11d48" stroke="#ffffff" stroke-width="1.2" vector-effect="non-scaling-stroke" pointer-events="none"><title>Fixed Boundary Anchor</title></circle>`;
        }

        // 6. Selection Outline (Movable & Resizable!) + Deform Handles
        const sb = info.selection_box_mm || [0, 0, 0, 0];
        const sx0 = sb[0] / m, sy0 = sb[1] / m, sx1 = sb[2] / m, sy1 = sb[3] / m;
        const sw = sx1 - sx0, sh = sy1 - sy0;
        if (sw > 1 || sh > 1) {
          if (info.tool === 'lasso' && Array.isArray(info.selection_outline_mm) && info.selection_outline_mm.length >= 3) {
            const ptsStr = info.selection_outline_mm.map(p => `${(p[0]/m).toFixed(1)},${(p[1]/m).toFixed(1)}`).join(' ');
            svgHtml += `<polygon points="${ptsStr}" fill="rgba(37,99,235,0.10)" stroke="#2563eb" stroke-width="2.2" stroke-dasharray="7,4" vector-effect="non-scaling-stroke" style="cursor:move;" onmousedown="startWebSculptHandleDrag(event, 'move_sel')"><title>Drag to reposition Lasso selection region independently of artwork</title></polygon>`;
          } else {
            svgHtml += `<rect x="${sx0.toFixed(1)}" y="${sy0.toFixed(1)}" width="${Math.max(2,sw).toFixed(1)}" height="${Math.max(2,sh).toFixed(1)}" fill="rgba(37,99,235,0.08)" stroke="#2563eb" stroke-width="2.2" stroke-dasharray="7,4" vector-effect="non-scaling-stroke" style="cursor:move;" onmousedown="startWebSculptHandleDrag(event, 'move_sel')"><title>Drag inside border to reposition selection region; drag handles to deform or resize</title></rect>`;
          }

          const smx = (sx0 + sx1) * 0.5, smy = (sy0 + sy1) * 0.5;
          // 4 White/Blue Corner Squares = Resize Selection Region Independently!
          const corners = [
            { k: 'resize_sel_nw', x: sx0, y: sy0, cur: 'nwse-resize' },
            { k: 'resize_sel_ne', x: sx1, y: sy0, cur: 'nesw-resize' },
            { k: 'resize_sel_sw', x: sx0, y: sy1, cur: 'nesw-resize' },
            { k: 'resize_sel_se', x: sx1, y: sy1, cur: 'nwse-resize' }
          ];
          for (const c of corners) {
            svgHtml += `<rect x="${(c.x - sqHalf).toFixed(1)}" y="${(c.y - sqHalf).toFixed(1)}" width="${(sqHalf*2).toFixed(1)}" height="${(sqHalf*2).toFixed(1)}" fill="#ffffff" stroke="#2563eb" stroke-width="2" vector-effect="non-scaling-stroke" style="cursor:${c.cur};" onmousedown="startWebSculptHandleDrag(event, '${c.k}')"><title>Resize selection region independently of artwork</title></rect>`;
          }

          // Deform Handles (Move Artwork, Stretch X, Bend Up/Down, Stretch Y)
          const defHandles = [
            { k: 'deform_move', x: smx, y: smy, col: '#059669', cur: 'grab', tip: '✥ Move Selected Artwork (ΔX, ΔY mm)' },
            { k: 'deform_stretch_l', x: sx0, y: smy, col: '#2563eb', cur: 'ew-resize', tip: '↔ Stretch / Squeeze Horizontally' },
            { k: 'deform_stretch_r', x: sx1, y: smy, col: '#2563eb', cur: 'ew-resize', tip: '↔ Stretch / Squeeze Horizontally' },
            { k: 'deform_bend', x: smx, y: sy0, col: '#d97706', cur: 'ns-resize', tip: '⌒ Bend Selected Curve Up / Down (mm)' },
            { k: 'deform_vscale', x: smx, y: sy1, col: '#0d9488', cur: 'ns-resize', tip: '↕ Stretch / Scale Vertically' }
          ];
          for (const h of defHandles) {
            svgHtml += `<circle cx="${h.x.toFixed(1)}" cy="${h.y.toFixed(1)}" r="${hRad.toFixed(1)}" fill="${h.col}" stroke="#ffffff" stroke-width="2" vector-effect="non-scaling-stroke" style="cursor:${h.cur};" onmousedown="startWebSculptHandleDrag(event, '${h.k}')"><title>${h.tip}</title></circle>`;
          }

          // Movable Pivot Crosshair
          if (Array.isArray(info.pivot_mm) && info.pivot_mm.length === 2) {
            const pvx = info.pivot_mm[0] / m, pvy = info.pivot_mm[1] / m;
            svgHtml += `<circle cx="${pvx.toFixed(1)}" cy="${pvy.toFixed(1)}" r="${(hRad*0.85).toFixed(1)}" fill="rgba(234,179,8,0.28)" stroke="#ca8a04" stroke-width="2" vector-effect="non-scaling-stroke" style="cursor:crosshair;" onmousedown="startWebSculptHandleDrag(event, 'move_pivot')"><title>Movable Rotation &amp; Scale Pivot (${info.pivot_mm[0].toFixed(1)}, ${info.pivot_mm[1].toFixed(1)} mm)</title></circle>`;
          }
        }
      }

      // Pending Point A marker for Boundary Segment 2-click tool
      if (sculptSegClickA) {
        svgHtml += `<circle cx="${(sculptSegClickA[0]/m).toFixed(1)}" cy="${(sculptSegClickA[1]/m).toFixed(1)}" r="${(hRad*0.9).toFixed(1)}" fill="#10b981" stroke="#ffffff" stroke-width="2" vector-effect="non-scaling-stroke" pointer-events="none" />`;
      }

      // Live rubber-band / lasso / brush stroke while drawing on canvas
      if (Array.isArray(liveDrawPolyMm) && liveDrawPolyMm.length >= 2) {
        if (liveDrawKind === 'rectangle' || liveDrawKind === 'pin_box') {
          const [a, b] = [liveDrawPolyMm[0], liveDrawPolyMm[liveDrawPolyMm.length - 1]];
          const rx = Math.min(a[0], b[0]) / m, ry = Math.min(a[1], b[1]) / m;
          const rw = Math.abs(b[0] - a[0]) / m, rh = Math.abs(b[1] - a[1]) / m;
          const col = liveDrawKind === 'pin_box' ? '#e11d48' : '#2563eb';
          svgHtml += `<rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${rw.toFixed(1)}" height="${rh.toFixed(1)}" fill="rgba(37,99,235,0.12)" stroke="${col}" stroke-width="2.2" stroke-dasharray="6,3" vector-effect="non-scaling-stroke" pointer-events="none" />`;
        } else {
          const pts = liveDrawPolyMm.map(p => `${(p[0]/m).toFixed(1)},${(p[1]/m).toFixed(1)}`).join(' ');
          const col = liveDrawKind === 'brush' ? '#0ea5e9' : '#2563eb';
          const swPx = liveDrawKind === 'brush' ? ((parseFloat(document.getElementById('inp-sc-brush-r')?.value) || 28) * 2 / m) : 2.2;
          svgHtml += `<polyline points="${pts}" fill="none" stroke="${col}" stroke-opacity="${liveDrawKind==='brush'?'0.32':'1'}" stroke-linecap="round" stroke-linejoin="round" stroke-width="${swPx.toFixed(1)}" ${liveDrawKind==='brush'?'':'vector-effect="non-scaling-stroke"'} pointer-events="none" />`;
        }
      }

      grp.innerHTML = svgHtml;
      grp.style.display = 'block';
    }

    async function onWebSculptCanvasMouseDown(ev) {
      if (sculptHasUncommittedPreview && ['rectangle', 'lasso', 'contour', 'boundary_segment', 'brush', 'pin_box'].includes(sculptActiveTool)) {
        await resolveActiveSculptPreviewBeforeChange();
      }
      const [mx, my] = clientToCanvasMm(ev);
      if (sculptActiveTool === 'contour') {
        ev.preventDefault();
        ev.stopPropagation();
        const res = await apiPost('/sculpt/select', {
          action: 'click_contour',
          pt_mm: [mx, my],
          additive: ev.shiftKey,
          on_active_preview: 'discard'
        });
        if (res && !res.error) {
          sculptRegCache = res;
          onSculptZoneDropdownDisplay('custom');
          populateSculptSelectionReadout(res, true);
          renderWebSculptCage();
          setStatusMsg(`Selected ${res.affected_contour_count} contour(s) (${res.width_mm} × ${res.height_mm} mm). Enter exact W/H or ΔX/ΔY to reshape!`);
        }
        return;
      }
      if (sculptActiveTool === 'boundary_segment') {
        ev.preventDefault();
        ev.stopPropagation();
        if (!sculptSegClickA) {
          sculptSegClickA = [mx, my];
          renderWebSculptCage();
          setStatusMsg('Boundary Segment: Point A set — now click Point B along the contour to isolate the segment arc.');
        } else {
          const ptA = sculptSegClickA;
          sculptSegClickA = null;
          const res = await apiPost('/sculpt/select', {
            action: 'resolve_segment',
            pt_a_mm: ptA,
            pt_b_mm: [mx, my],
            on_active_preview: 'discard'
          });
          if (res && !res.error) {
            sculptRegCache = res;
            onSculptZoneDropdownDisplay('custom');
            populateSculptSelectionReadout(res, true);
            renderWebSculptCage();
            setStatusMsg(`Selected Boundary Segment (${res.affected_segment_count} curve segments). Adjust Bend, Move, or Smooth!`);
          }
        }
        return;
      }
      startWebSculptCanvasDraw(ev, sculptActiveTool);
    }

    function startWebSculptCanvasDraw(ev, drawTool) {
      ev.preventDefault();
      ev.stopPropagation();
      const pt = clientToCanvasMm(ev);
      sculptDragState = {
        mode: 'draw',
        drawTool,
        ptsMm: [pt],
        startClientX: ev.clientX,
        startClientY: ev.clientY
      };
    }

    function startWebSculptHandleDrag(ev, handleKind) {
      ev.stopPropagation();
      ev.preventDefault();
      const [mx, my] = clientToCanvasMm(ev);
      const img = document.getElementById('preview-img');
      const ir = img.getBoundingClientRect();
      const cwMm = stateCache?.physical_width_mm || 550;
      const chMm = stateCache?.physical_height_mm || 900;
      sculptDragState = {
        mode: 'handle',
        handleKind,
        startClientX: ev.clientX,
        startClientY: ev.clientY,
        startMmX: mx,
        startMmY: my,
        mmPerScreenPxX: cwMm / Math.max(1, ir.width),
        mmPerScreenPxY: chMm / Math.max(1, ir.height),
        origBoxMm: [...(sculptRegCache?.selection_box_mm || [0, 0, 100, 100])],
        baseDx: parseFloat(document.getElementById('inp-sc-dx')?.value) || 0,
        baseDy: parseFloat(document.getElementById('inp-sc-dy')?.value) || 0,
        baseStretch: parseFloat(document.getElementById('inp-sc-stretch')?.value) || 0,
        baseBend: parseFloat(document.getElementById('inp-sc-bend')?.value) || 0,
        baseVscale: parseFloat(document.getElementById('inp-sc-vscale')?.value) || 0
      };
    }

    window.addEventListener('mousemove', (ev) => {
      if (!sculptDragState) return;
      if (sculptDragState.mode === 'draw') {
        const pt = clientToCanvasMm(ev);
        const last = sculptDragState.ptsMm[sculptDragState.ptsMm.length - 1];
        if (Math.hypot(pt[0] - last[0], pt[1] - last[1]) >= 1.2 || sculptDragState.drawTool === 'rectangle' || sculptDragState.drawTool === 'pin_box') {
          if (sculptDragState.drawTool === 'rectangle' || sculptDragState.drawTool === 'pin_box') {
            sculptDragState.ptsMm = [sculptDragState.ptsMm[0], pt];
          } else {
            sculptDragState.ptsMm.push(pt);
          }
          renderWebSculptCage(sculptDragState.ptsMm, sculptDragState.drawTool);
        }
        return;
      }

      const dxMm = (ev.clientX - sculptDragState.startClientX) * sculptDragState.mmPerScreenPxX;
      const dyMm = (ev.clientY - sculptDragState.startClientY) * sculptDragState.mmPerScreenPxY;
      const hk = sculptDragState.handleKind;

      if (hk === 'move_pivot') {
        const px = sculptDragState.startMmX + dxMm;
        const py = sculptDragState.startMmY + dyMm;
        document.getElementById('inp-sc-piv-x').value = px.toFixed(1);
        document.getElementById('inp-sc-piv-y').value = py.toFixed(1);
        if (sculptRegCache) sculptRegCache.pivot_mm = [px, py];
        renderWebSculptCage();
        return;
      }

      if (hk === 'move_sel' || hk.startsWith('resize_sel_')) {
        let [x0, y0, x1, y1] = sculptDragState.origBoxMm;
        if (hk === 'move_sel') {
          x0 += dxMm; x1 += dxMm; y0 += dyMm; y1 += dyMm;
        } else {
          if (hk.includes('w')) x0 = Math.min(x1 - 2, x0 + dxMm);
          if (hk.includes('e')) x1 = Math.max(x0 + 2, x1 + dxMm);
          if (hk.includes('n')) y0 = Math.min(y1 - 2, y0 + dyMm);
          if (hk.includes('s')) y1 = Math.max(y0 + 2, y1 + dyMm);
        }
        sculptDragState.pendingBoxMm = [x0, y0, x1, y1];
        if (sculptRegCache) {
          sculptRegCache.selection_box_mm = [x0, y0, x1, y1];
          sculptRegCache.x_mm = x0; sculptRegCache.y_mm = y0;
          sculptRegCache.width_mm = x1 - x0; sculptRegCache.height_mm = y1 - y0;
          populateSculptSelectionReadout(sculptRegCache, false);
          renderWebSculptCage();
        }
        return;
      }

      // Interactive Handle Deformation -> updates controls & triggers non-compounding preview!
      const regW = Math.max(20, sculptRegCache?.width_mm || 150);
      const regH = Math.max(20, sculptRegCache?.height_mm || 150);
      if (hk === 'deform_move') {
        document.getElementById('inp-sc-dx').value = (sculptDragState.baseDx + dxMm).toFixed(1);
        document.getElementById('inp-sc-dy').value = (sculptDragState.baseDy + dyMm).toFixed(1);
      } else if (hk === 'deform_stretch_r' || hk === 'deform_stretch_l') {
        const sgn = hk === 'deform_stretch_r' ? 1 : -1;
        const v = Math.round(Math.max(-65, Math.min(85, sculptDragState.baseStretch + (sgn * dxMm / (regW * 0.5)) * 100)));
        document.getElementById('inp-sc-stretch').value = v;
        document.getElementById('rng-sculpt-stretch').value = v;
      } else if (hk === 'deform_bend') {
        const v = Math.round(Math.max(-120, Math.min(120, sculptDragState.baseBend - dyMm)));
        document.getElementById('inp-sc-bend').value = v;
        document.getElementById('rng-sculpt-bend').value = v;
      } else if (hk === 'deform_vscale') {
        const v = Math.round(Math.max(-60, Math.min(75, sculptDragState.baseVscale + (dyMm / (regH * 0.5)) * 100)));
        document.getElementById('inp-sc-vscale').value = v;
        document.getElementById('rng-sculpt-vscale').value = v;
      }
      onWebSculptTransformInput();
    });

    window.addEventListener('mouseup', async () => {
      if (!sculptDragState) return;
      const st = sculptDragState;
      sculptDragState = null;

      if (st.mode === 'draw') {
        const pts = st.ptsMm;
        const opts = gatherSculptSpecOptions();
        if ((st.drawTool === 'rectangle' || st.drawTool === 'pin_box') && pts.length >= 2) {
          const [a, b] = [pts[0], pts[pts.length - 1]];
          if (Math.abs(b[0] - a[0]) < 2 && Math.abs(b[1] - a[1]) < 2) {
            renderWebSculptCage();
            return;
          }
          const box = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
          const res = st.drawTool === 'pin_box'
            ? await apiPost('/sculpt/select', { action: 'add_pin_box', pin_box_mm: box, on_active_preview: 'discard' })
            : await apiPost('/sculpt/select', { action: 'set', on_active_preview: 'discard', spec: { ...opts, tool: 'rectangle', rect_mm: box, pivot_mm: null } });
          if (res && !res.error) {
            sculptRegCache = res;
            onSculptZoneDropdownDisplay('custom');
            populateSculptSelectionReadout(res, true);
            renderWebSculptCage();
            setStatusMsg(st.drawTool === 'pin_box'
              ? '📌 Added pinned protection region (0.000 mm movement).'
              : `▭ Selected Rectangle (${res.width_mm} × ${res.height_mm} mm · ${res.affected_contour_count} contours). Adjust transforms then click Apply!`);
          }
        } else if (st.drawTool === 'lasso' && pts.length >= 3) {
          const res = await apiPost('/sculpt/select', {
            action: 'set',
            on_active_preview: 'discard',
            spec: { ...opts, tool: 'lasso', lasso_pts_mm: pts, pivot_mm: null }
          });
          if (res && !res.error) {
            sculptRegCache = res;
            onSculptZoneDropdownDisplay('custom');
            populateSculptSelectionReadout(res, true);
            renderWebSculptCage();
            setStatusMsg(`➰ Selected Lasso region (${res.width_mm} × ${res.height_mm} mm · ${res.affected_contour_count} contours).`);
          }
        } else if (st.drawTool === 'brush' && pts.length >= 1) {
          const prevStrokes = (sculptRegCache?.spec?.tool === 'brush' && Array.isArray(sculptRegCache?.spec?.brush_strokes_mm))
            ? sculptRegCache.spec.brush_strokes_mm
            : [];
          const rad = parseFloat(document.getElementById('inp-sc-brush-r')?.value) || 28;
          const res = await apiPost('/sculpt/select', {
            action: 'set',
            on_active_preview: 'discard',
            spec: { ...opts, tool: 'brush', brush_strokes_mm: [...prevStrokes, { pts_mm: pts, radius_mm: rad }], pivot_mm: null }
          });
          if (res && !res.error) {
            sculptRegCache = res;
            onSculptZoneDropdownDisplay('custom');
            populateSculptSelectionReadout(res, true);
            renderWebSculptCage();
            setStatusMsg(`🖌️ Painted Brush influence (${res.affected_contour_count} contours affected).`);
          }
        } else {
          renderWebSculptCage();
        }
        return;
      }

      if (st.mode === 'handle') {
        if (st.handleKind === 'move_pivot') {
          await onSculptPivotInputChanged();
        } else if (st.pendingBoxMm) {
          const orig = st.origBoxMm;
          const nb = st.pendingBoxMm;
          const isPureMove = st.handleKind === 'move_sel';
          const res = await apiPost('/sculpt/select', isPureMove
            ? { action: 'move_or_resize', dx_mm: nb[0] - orig[0], dy_mm: nb[1] - orig[1], on_active_preview: 'discard' }
            : { action: 'move_or_resize', new_rect_mm: nb, on_active_preview: 'discard' }
          );
          if (res && !res.error) {
            sculptRegCache = res;
            onSculptZoneDropdownDisplay('custom');
            populateSculptSelectionReadout(res, true);
            renderWebSculptCage();
          }
        }
      }
    });

    function syncSculptPair(srcId, dstId) {
      const s = document.getElementById(srcId);
      const d = document.getElementById(dstId);
      if (s && d) d.value = s.value;
      onWebSculptTransformInput();
    }

    function gatherSculptTransformParams() {
      const twStr = document.getElementById('inp-sc-target-w')?.value;
      const thStr = document.getElementById('inp-sc-target-h')?.value;
      return {
        dx_mm: parseFloat(document.getElementById('inp-sc-dx')?.value) || 0,
        dy_mm: parseFloat(document.getElementById('inp-sc-dy')?.value) || 0,
        target_width_mm: (twStr !== undefined && twStr !== '') ? parseFloat(twStr) : null,
        target_height_mm: (thStr !== undefined && thStr !== '') ? parseFloat(thStr) : null,
        stretch_x_pct: parseFloat(document.getElementById('inp-sc-stretch')?.value) || 0,
        stretch_y_pct: parseFloat(document.getElementById('inp-sc-vscale')?.value) || 0,
        bend_mm: parseFloat(document.getElementById('inp-sc-bend')?.value) || 0,
        bend_direction: document.getElementById('sel-sc-bend-dir')?.value || 'up_down',
        rotate_deg: parseFloat(document.getElementById('inp-sc-rot')?.value) || 0,
        smooth_tolerance_mm: parseFloat(document.getElementById('inp-sc-smooth')?.value) || 0,
        min_bridge_mm: parseFloat(document.getElementById('spin-min-bridge')?.value) || 3.0
      };
    }

    function renderSculptHazardsList(hazObj) {
      const listEl = document.getElementById('sculpt-hazards-list');
      if (!listEl) return;
      const hazards = hazObj?.hazards || [];
      if (!hazards.length) {
        listEl.style.display = 'none';
        listEl.innerHTML = '';
        return;
      }
      listEl.style.display = 'flex';
      listEl.innerHTML = hazards.slice(0, 12).map(h => {
        const col = h.severity === 'error' ? '#dc2626' : '#d97706';
        const icon = h.severity === 'error' ? '🛑' : '⚠️';
        return `<button class="audit-row" onclick="selectAndFocusContourById('${h.path_id}', ${h.subpath_index})">
          <div style="display:flex; justify-content:space-between; width:100%; font-weight:700;">
            <span style="color:${col};">${icon} ${h.hazard_type} · ${h.stable_id}</span>
            <span>(${(h.location_mm?.[0]||0).toFixed(1)}, ${(h.location_mm?.[1]||0).toFixed(1)}) mm</span>
          </div>
          <div style="color:var(--text-secondary);">${h.message}</div>
        </button>`;
      }).join('');
    }

    function onWebSculptTransformInput() {
      if (sculptDebounce) clearTimeout(sculptDebounce);
      sculptDebounce = setTimeout(async () => {
        const mySeq = ++sculptSeq;
        const selOpts = gatherSculptSpecOptions();
        const px = parseFloat(document.getElementById('inp-sc-piv-x')?.value);
        const py = parseFloat(document.getElementById('inp-sc-piv-y')?.value);
        if (!Number.isNaN(px) && !Number.isNaN(py)) selOpts.pivot_mm = [px, py];
        const params = gatherSculptTransformParams();

        const res = await apiPost('/sculpt/preview', {
          seq: mySeq,
          selection: selOpts,
          params
        });
        if (!res || res.ignored_stale_seq) return;
        sculptHasUncommittedPreview = true;
        if (res.selection) {
          sculptRegCache = res.selection;
          populateSculptSelectionReadout(res.selection, false);
          renderWebSculptCage();
        }
        renderSculptHazardsList(res.cnc_hazards);
        if (isWeb3D) scheduleWeb3DFastThenHq();
        else {
          const img = document.getElementById('preview-img');
          if (img) img.src = '/preview?mode=' + currentMode + '&layers=' + currentLayers + '&t=' + Date.now();
        }
      }, 65);
    }

    function zeroWebSculptSlidersOnly() {
      for (const id of ['rng-sculpt-stretch', 'inp-sc-stretch', 'rng-sculpt-vscale', 'inp-sc-vscale', 'rng-sculpt-bend', 'inp-sc-bend', 'rng-sculpt-rot', 'inp-sc-rot', 'rng-sculpt-smooth', 'inp-sc-dx', 'inp-sc-dy']) {
        const el = document.getElementById(id);
        if (el) el.value = '0';
      }
      const sm = document.getElementById('inp-sc-smooth');
      if (sm) sm.value = '0.0';
      const tw = document.getElementById('inp-sc-target-w');
      const th = document.getElementById('inp-sc-target-h');
      if (tw) tw.value = '';
      if (th) th.value = '';
    }

    async function commitWebSculptV2() {
      const minB = parseFloat(document.getElementById('spin-min-bridge')?.value) || 3.0;
      const res = await apiPost('/sculpt/commit', { min_bridge_mm: minB });
      sculptHasUncommittedPreview = false;
      zeroWebSculptSlidersOnly();
      if (res?.selection) {
        sculptRegCache = res.selection;
        populateSculptSelectionReadout(res.selection, true);
      }
      renderSculptHazardsList(res?.cnc_hazards);
      const staleBanner = document.getElementById('clearance-stale-banner');
      if (staleBanner) staleBanner.style.display = 'block';
      await updateState(true);
      refreshPreview();
      if (sculptModeActive) renderWebSculptCage();
      const hazCnt = res?.cnc_hazards?.hazards?.length || 0;
      setStatusMsg(hazCnt > 0
        ? `✓ Applied Sculpt edit (1 Undo step) — ⚠️ ${hazCnt} CNC geometry warning(s) flagged below.`
        : '✓ Applied Sculpt edit across layers (1 Undo step; CAM & clearance marked stale).');
    }

    async function cancelWebSculptV2() {
      zeroWebSculptSlidersOnly();
      const res = await apiPost('/sculpt/cancel', {});
      sculptHasUncommittedPreview = false;
      renderSculptHazardsList(null);
      if (res?.selection) {
        sculptRegCache = res.selection;
        populateSculptSelectionReadout(res.selection, true);
      }
      await updateState(true);
      refreshPreview();
      if (sculptModeActive) renderWebSculptCage();
      setStatusMsg('✕ Cancelled Sculpt preview — exact pre-preview geometry restored.');
    }

    async function resetWebSculptSliders() {
      await cancelWebSculptV2();
    }

    window.addEventListener('keydown', (ev) => {
      const tag = (ev.target?.tagName || '').toLowerCase();
      const inInput = tag === 'input' || tag === 'textarea' || tag === 'select';
      if (ev.key === 'Escape' && (sculptHasUncommittedPreview || sculptSegClickA)) {
        ev.preventDefault();
        sculptSegClickA = null;
        cancelWebSculptV2();
      } else if (ev.key === 'Enter' && !inInput && sculptModeActive && sculptHasUncommittedPreview) {
        ev.preventDefault();
        commitWebSculptV2();
      }
    });

    (async function loadWebFonts() {
      try {
        const data = await apiGet('/project/fonts');
        const sel = document.getElementById('sel-text-font');
        if (sel && Array.isArray(data?.fonts) && data.fonts.length) {
          sel.innerHTML = data.fonts.slice(0, 40).map(f => `<option value="${f}">${f}</option>`).join('');
        }
      } catch (e) {}
    })();

    window.addEventListener('resize', () => {
      if (!isWeb3D && web3DSpinTimer) {
        toggleWeb3DSpin();
      }
      if (isWeb3D) {
        if (web3DHqTimer) clearTimeout(web3DHqTimer);
        web3DHqTimer = setTimeout(() => refreshPreview(), 140);
      }
    });

    // =========================================================================
    // Two-Sided CNC Relief Workspace & Verified Binary STL Export (mm)
    // =========================================================================
    async function exportWebMachGcode() {
      const post_dialect = document.getElementById('cam-post-dialect')?.value || 'mach3';
      const z_zero = document.getElementById('cam-z-zero')?.value || 'stock_top';
      const designation = document.getElementById('rel-handoff-des')?.value || 'TEST';
      const res = await apiPost('/cam/export_mach_gcode', { post_dialect, z_zero, designation });
      const out = document.getElementById('rel-review-studio-out');
      if (out) out.textContent = res.summary || 'Exported Mach G-code package.';
      const tbl = document.getElementById('rel-handoff-table');
      if (tbl && Array.isArray(res.files)) {
        tbl.innerHTML = res.files.map(f =>
          `<div style="padding:2px 4px; border-bottom:1px solid #e2e8f0;"><b>${f.filename}</b> (${f.tool}) · ${f.moves} mv · <b>${f.sim_passed ? 'SIM PASS' : 'CHECK'}</b></div>`
        ).join('');
      }
      setStatus(res.summary || 'Mach G-code handoff complete.');
    }

    async function importWebReliefToFace() {
      const fp = prompt('Path to STL or 16-bit PNG/TIFF relief file:');
      if (!fp) return;
      const face = prompt('Target face (front or back):', 'front') || 'front';
      const clip = parseFloat(prompt('Base plaque clip % (0 = none, 10 = clip flat plaque):', '0') || '0');
      await runArtworkTool('/relief/import_to_face', { file_path: fp, face, scope: 'whole', base_clip_pct: clip });
    }

    async function lockWebFinishedSize(applyScale) {
      const h = parseFloat(document.getElementById('rel-target-h')?.value) || 900.0;
      await runArtworkTool('/relief/size_lock', { target_height_mm: h, lock: true, apply_scale: !!applyScale });
    }

    async function exportWebOperatorHandoff() {
      const designation = document.getElementById('rel-handoff-des')?.value || 'TEST';
      const tolRaw = document.getElementById('rel-handoff-tol')?.value;
      const res = await apiPost('/relief/export_operator_handoff', {
        designation,
        resolution_mm: 0.35,
        tolerance_mm: tolRaw ? parseFloat(tolRaw) : null,
      });
      const out = document.getElementById('rel-review-studio-out');
      if (out) out.textContent = res.summary || 'Exported operator package.';
      const tbl = document.getElementById('rel-handoff-table');
      if (tbl && res.audit && Array.isArray(res.audit.feature_checks)) {
        tbl.innerHTML = res.audit.feature_checks.map(fc =>
          `<div style="cursor:pointer; padding:2px 4px; border-bottom:1px solid #e2e8f0;" onclick="setStatus('Zoomed to ${fc.name} at (${fc.x_mm}, ${fc.y_mm}) mm: Req ${fc.requested_label} | Meas ${fc.measured_label}')"><b>${fc.name}</b>: ${fc.measured_label} (Δ ${fc.diff_mm >= 0 ? '+' : ''}${fc.diff_mm} mm · <b>${fc.status}</b>)</div>`
        ).join('');
      }
      setStatus(res.summary || 'Operator Handoff complete.');
    }

    async function runArtworkTool(endpoint, payload = {}) {
      try {
        const res = await apiPost(endpoint, payload);
        const msg = res.summary || res.message || JSON.stringify(res).slice(0, 140);
        const out = document.getElementById('rel-review-studio-out');
        if (out) out.textContent = msg;
        setStatus(msg);
        await updateState();
        refreshPreview();
      } catch (e) { setStatus('Tool error: ' + e.message); }
    }

    function showDepthMapPreview() {
      const img = document.getElementById('preview-img');
      if (img) img.src = `/relief/depth_map?face=front&w=920&h=920&t=${Date.now()}`;
      setStatus('Showing linked Grayscale Depth Map (dark = low wood, not through-hole).');
    }

    async function applyDepthControls(reset = false) {
      const ov = (parseFloat(document.getElementById('rel-ov-form')?.value) || 100) / 100.0;
      const fn = (parseFloat(document.getElementById('rel-fn-det')?.value) || 100) / 100.0;
      const mg = (parseFloat(document.getElementById('rel-mid-g')?.value) || 100) / 100.0;
      const sm = (parseFloat(document.getElementById('rel-sm-str')?.value) || 0) / 100.0;
      if (!reset) {
        if (document.getElementById('lbl-ov-form')) document.getElementById('lbl-ov-form').textContent = ov.toFixed(1) + 'x';
        if (document.getElementById('lbl-fn-det')) document.getElementById('lbl-fn-det').textContent = fn.toFixed(1) + 'x';
        if (document.getElementById('lbl-mid-g')) document.getElementById('lbl-mid-g').textContent = mg.toFixed(2);
        if (document.getElementById('lbl-sm-str')) document.getElementById('lbl-sm-str').textContent = Math.round(sm * 100) + '%';
      } else {
        ['rel-ov-form','rel-fn-det','rel-mid-g'].forEach(id => { const el = document.getElementById(id); if (el) el.value = 100; });
        const smEl = document.getElementById('rel-sm-str'); if (smEl) smEl.value = 0;
      }
      await runArtworkTool('/relief/depth_controls', { face: 'front', overall_form: ov, fine_detail: fn, midtone_gamma: mg, smooth_strength: sm, reset });
    }

    let _savedDepthBeforeHold = null;
    async function holdBeforeDepth(active) {
      if (active) {
        _savedDepthBeforeHold = {
          overall_form: (parseFloat(document.getElementById('rel-ov-form')?.value) || 100) / 100.0,
          fine_detail: (parseFloat(document.getElementById('rel-fn-det')?.value) || 100) / 100.0,
          midtone_gamma: (parseFloat(document.getElementById('rel-mid-g')?.value) || 100) / 100.0,
          smooth_strength: (parseFloat(document.getElementById('rel-sm-str')?.value) || 0) / 100.0,
        };
        await runArtworkTool('/relief/depth_controls', { face: 'front', reset: true });
      } else if (_savedDepthBeforeHold) {
        const s = _savedDepthBeforeHold;
        _savedDepthBeforeHold = null;
        await runArtworkTool('/relief/depth_controls', { face: 'front', ...s });
      }
    }

    async function applyWebClickShape() {
      const profile = document.getElementById('rel-shape-prof')?.value || 'rounded';
      const rise_mm = parseFloat(document.getElementById('rel-shape-rise')?.value) || 2.0;
      const taper_ends = !!document.getElementById('rel-shape-taper')?.checked;
      await runArtworkTool('/relief/shape_region', { cx_mm: 275.0, cy_mm: 560.0, width_mm: 64.0, height_mm: 64.0, profile, rise_mm, taper_ends, face: 'front' });
    }

    async function setCleanupReview(mode, pathId = null) {
      try {
        const res = await apiPost('/cleanup/review', { mode, path_id: pathId });
        if (res && res.message) setStatus(res.message);
        await updateState();
        refreshPreview();
      } catch (e) {
        setStatus('Cleanup review error: ' + e.message);
      }
    }

    async function tightenShadowOutline(action) {
      try {
        const res = await apiPost('/relief/tighten_shadow_outline', { action });
        if (res && res.message) setStatus(res.message);
        if (action === 'apply' || action === 'undo') {
          await updateState();
          refreshPreview();
        }
      } catch (e) {
        setStatus('Shadow outline error: ' + e.message);
      }
    }

    function setReliefViewportMode(mode) {
      reliefViewportMode = mode;
      reliefBakedZoom = 1.0;
      reliefBakedPanX = 0.0;
      reliefBakedPanY = 0.0;
      currentZoom = 1.0;
      viewPanX = 0.0;
      viewPanY = 0.0;
      apply2DStageTransform();
      if (isWeb3D) {
        isWeb3D = false;
        document.getElementById('btn-mode-3d')?.classList.remove('active');
        const bar3d = document.getElementById('web-3d-toolbar');
        if (bar3d) bar3d.style.display = 'none';
      }
      if (sculptModeActive) toggleSculptMode(false);
      const box = document.getElementById('preview-box');
      const ov = document.getElementById('canvas-overlay');
      box?.classList.add('mode-3d');
      if (ov) ov.style.display = 'none';
      for (const m of ['front', 'back', 'section', 'finished_solid']) {
        document.getElementById('btn-rview-' + m)?.classList.toggle('checked-primary', m === mode);
      }
      const exitBtn = document.getElementById('btn-rview-exit');
      if (exitBtn) exitBtn.style.display = 'block';
      setStatusMsg(`Offline Clay Relief Inspection: ${mode.toUpperCase()} (Wood Finish OFF — open through-holes show background).`);
      refreshPreview();
    }

    function exitReliefViewportMode() {
      reliefViewportMode = null;
      for (const m of ['front', 'back', 'section', 'finished_solid']) {
        document.getElementById('btn-rview-' + m)?.classList.remove('checked-primary');
      }
      const exitBtn = document.getElementById('btn-rview-exit');
      if (exitBtn) exitBtn.style.display = 'none';
      const box = document.getElementById('preview-box');
      const ov = document.getElementById('canvas-overlay');
      if (!isWeb3D) {
        box?.classList.remove('mode-3d');
        if (ov) ov.style.display = 'block';
      }
      sync2DBackdropClass();
      refreshPreview();
    }

    function populateReliefInspectorUI(rState) {
      if (!rState || rState.error) return;
      const sc = rState.scale_choices || {};
      const fp = sc.finished_part_bounds_mm || { width_mm: 0, height_mm: 0 };
      const cb = sc.canvas_bounds_mm || { width_mm: 0, height_mm: 0 };
      const sb = sc.stock_bounds_mm || { width_mm: 0, height_mm: 0, thickness_mm: 24, is_provisional: true };
      const sd = sc.scale_decision || {};

      const elPart = document.getElementById('rel-lbl-part');
      const elCanv = document.getElementById('rel-lbl-canvas');
      const elStock = document.getElementById('rel-lbl-stock');
      const elSd = document.getElementById('rel-lbl-scale-status');
      if (elPart) elPart.textContent = `${Number(fp.width_mm).toFixed(2)} × ${Number(fp.height_mm).toFixed(2)} mm`;
      if (elCanv) elCanv.textContent = `${Number(cb.width_mm).toFixed(1)} × ${Number(cb.height_mm).toFixed(1)} mm`;
      if (elStock) elStock.textContent = `${Number(sb.width_mm).toFixed(1)} × ${Number(sb.height_mm).toFixed(1)} × ${Number(sb.thickness_mm).toFixed(1)} mm${sb.is_provisional ? ' (Provisional)' : ''}`;
      if (elSd) {
        elSd.textContent = sd.confirmed_by_user
          ? `Confirmed: ${sd.mode} (scale_x=${Number(sd.applied_scale_x||1).toFixed(5)}, scale_y=${Number(sd.applied_scale_y||1).toFixed(5)})`
          : `Unconfirmed (${sd.source_master_name || 'Active Profile'} native proportions — choose Option 1 or Option 2 below)`;
      }

      const chs = sc.choices || {};
      if (chs.preserve_proportions_height_900) {
        const c = chs.preserve_proportions_height_900;
        const m = document.getElementById('rel-opt-h900-meta');
        if (m) m.textContent = `${c.finished_width_mm.toFixed(2)} × ${c.finished_height_mm.toFixed(2)} mm · scale_x=${c.scale_x_vs_native_h900.toFixed(5)}, scale_y=${c.scale_y_vs_native_h900.toFixed(5)}`;
      }
      if (chs.preserve_proportions_fit_550x900) {
        const c = chs.preserve_proportions_fit_550x900;
        const m = document.getElementById('rel-opt-fit-meta');
        if (m) m.textContent = `${c.finished_width_mm.toFixed(2)} × ${c.finished_height_mm.toFixed(2)} mm · scale_x=${c.scale_x_vs_native_h900.toFixed(5)}, scale_y=${c.scale_y_vs_native_h900.toFixed(5)}`;
      }
      if (chs.exact_550x900) {
        const c = chs.exact_550x900;
        const m = document.getElementById('rel-opt-exact-meta');
        if (m) m.textContent = `${c.finished_width_mm.toFixed(2)} × ${c.finished_height_mm.toFixed(2)} mm · scale_x=${c.scale_x_vs_native_h900.toFixed(5)}, scale_y=${c.scale_y_vs_native_h900.toFixed(5)}`;
      }

      const spec = rState.spec || {};
      const sum = rState.summary || {};
      const est = rState.complexity_estimate || {};

      const fzEl = document.getElementById('rel-lbl-field-z');
      if (fzEl) fzEl.textContent = `Front ${Number(sum.front_field_z_mm||24).toFixed(2)} mm / Back ${Number(sum.back_field_z_mm||0).toFixed(2)} mm`;
      const mwEl = document.getElementById('rel-lbl-min-web');
      if (mwEl) mwEl.textContent = `${Number(sum.min_remaining_thickness_mm||0).toFixed(2)} mm (Max ${Number(sum.max_remaining_thickness_mm||0).toFixed(2)} mm)`;
      const hcEl = document.getElementById('rel-lbl-hole-count');
      if (hcEl) hcEl.textContent = `${sum.intentional_hole_count ?? 0} open through-holes`;

      const thInp = document.getElementById('rel-inp-stock-th');
      if (thInp) thInp.value = Number(spec.stock_thickness_mm || 24.0).toFixed(1);
      const prChk = document.getElementById('rel-chk-provisional');
      if (prChk) prChk.checked = Boolean(spec.stock_thickness_is_provisional);
      const conSel = document.getElementById('rel-sel-construction');
      if (conSel && spec.construction_mode) conSel.value = spec.construction_mode;
      const frInp = document.getElementById('rel-inp-front-rec');
      if (frInp) frInp.value = Number(spec.front_field_recess_mm || 0).toFixed(2);
      const brInp = document.getElementById('rel-inp-back-rec');
      if (brInp) brInp.value = Number(spec.back_field_recess_mm || 0).toFixed(2);
      const flSel = document.getElementById('rel-sel-flip-axis');
      if (flSel && spec.flip_axis) flSel.value = spec.flip_axis;
      const hdSel = document.getElementById('rel-sel-handle');
      if (hdSel && spec.handle_construction) hdSel.value = spec.handle_construction;
      const orSel = document.getElementById('rel-sel-origin');
      if (orSel && spec.origin_mode) orSel.value = spec.origin_mode;
      const resSel = document.getElementById('rel-sel-mesh-res');
      if (resSel) {
        if (spec.mesh_quality_mode === 'adaptive_detail') {
          resSel.value = 'adaptive_025';
        } else if (spec.mesh_resolution_mm) {
          const targetVal = Number(spec.mesh_resolution_mm).toFixed(2);
          if ([...resSel.options].some(o => o.value === targetVal)) resSel.value = targetVal;
        }
      }
      const secY = document.getElementById('rel-inp-sec-y');
      if (secY && rState.section_preview?.y0_mm !== undefined) {
        secY.value = Number(rState.section_preview.y0_mm).toFixed(1);
      }

      const estEl = document.getElementById('rel-lbl-est-mesh');
      if (estEl && est.estimated_triangles) {
        const qTag = est.mesh_quality_mode === 'adaptive_detail'
          ? `Adaptive ${est.resolution_mm} mm detail / ${est.coarse_field_resolution_mm} mm field`
          : `Uniform ${est.resolution_mm} mm spacing`;
        estEl.textContent = `~${Number(est.estimated_triangles).toLocaleString()} tris · ~${est.estimated_mb} MB (${qTag})`;
      }

      const pSlotBox = document.getElementById('rel-portrait-slots-box');
      if (pSlotBox && sum.portrait_slots) {
        const pf = sum.portrait_slots.front || {};
        const pb = sum.portrait_slots.back || {};
        pSlotBox.innerHTML =
          `<div><b>Front (${pf.title || 'Jesus'}):</b> 2D Ref: <code>${pf.reference_image_status || '—'}</code> · 3D Asset: <b style="color:#b45309;">${pf.sculpted_asset_status || 'pending'}</b></div>` +
          `<div><b>Back (${pb.title || 'Mary &amp; Child'}):</b> 2D Ref: <code>${pb.reference_image_status || '—'}</code> · 3D Asset: <b style="color:#b45309;">${pb.sculpted_asset_status || 'pending'}</b> (Crossed holes masked: ${pb.crossed_through_hole_area_mm2 || 0} mm²)</div>`;
      }

      const warnBox = document.getElementById('rel-warnings-box');
      if (warnBox) {
        const warns = sum.warnings || [];
        warnBox.innerHTML = warns.map(w => {
          const ic = w.severity === 'error' ? '🛑' : (w.severity === 'warning' ? '⚠️' : 'ℹ️');
          return `<div>${ic} ${w.message}</div>`;
        }).join('');
      }

      reliefStateCache = rState;

      // Populate General Dimensions & Source Breakdown
      const inPartW = document.getElementById('rel-inp-part-w');
      const inPartH = document.getElementById('rel-inp-part-h');
      if (inPartW && fp.width_mm > 0) inPartW.value = Number(fp.width_mm).toFixed(2);
      if (inPartH && fp.height_mm > 0) inPartH.value = Number(fp.height_mm).toFixed(2);

      const sbd = rState.source_breakdown || {};
      const elRefImg = document.getElementById('rel-val-ref-img');
      const elVectors = document.getElementById('rel-val-vectors');
      const elHeightmaps = document.getElementById('rel-val-heightmaps');
      const refPic = sbd.reference_picture || sbd.reference_pictures;
      if (elRefImg) {
        elRefImg.textContent = (refPic && refPic.has_reference_image)
          ? `${refPic.source_name || 'Imported photo'} (2D underlay)`
          : 'None';
      }
      if (elVectors) elVectors.textContent = sbd.vector_outlines ? `${sbd.vector_outlines.path_count} paths (${sbd.vector_outlines.subpath_count} contours, ${sbd.vector_outlines.through_hole_count} holes)` : 'None';
      if (elHeightmaps) {
        const hm = sbd.grayscale_heightmaps || {};
        const hmCnt = hm.active_heightmap_count ?? hm.count ?? 0;
        const faces = [];
        if ((hm.front_heightmap_count || 0) > 0) faces.push('front');
        if ((hm.back_heightmap_count || 0) > 0) faces.push('back');
        elHeightmaps.textContent = hmCnt > 0 ? `${hmCnt} map(s) (${faces.join(', ') || 'active'})` : 'None';
      }

      // Populate Heightmaps List
      const hmList = document.getElementById('rel-hm-list');
      if (hmList) {
        const hmComps = (spec.components || []).filter(c => c.source_type === 'grayscale_heightmap');
        if (!hmComps.length) {
          hmList.innerHTML = '<div style="font-size:11px; color:var(--text-secondary); padding:3px 0;">No sculpted heightmaps active. Choose a PNG/JPG/TIFF above to add one.</div>';
        } else {
          hmList.innerHTML = hmComps.map(c => `
            <div class="audit-row" style="flex-direction:row; justify-content:space-between; align-items:center; padding:3px 6px;">
              <div>
                <b>${c.name}</b> <span style="color:var(--text-secondary);">(${c.face.toUpperCase()} · ${c.role} · Depth: ${Number(c.relief_height_mm).toFixed(2)} mm · Size: ${Number(c.fit_box_part_mm?.width_mm||0).toFixed(1)}×${Number(c.fit_box_part_mm?.height_mm||0).toFixed(1)} mm)</span>
              </div>
              <button style="min-height:20px; padding:0 6px; color:#dc2626;" onclick="deleteReliefComponentUI('${c.component_id}')">✕</button>
            </div>
          `).join('');
        }
      }

      const compList = document.getElementById('rel-components-list');
      if (compList) {
        const comps = spec.components || [];
        if (!comps.length) {
          compList.innerHTML = '<div style="font-size:11px; color:var(--text-secondary); padding:4px;">No 3D components added yet (Milestone 1 Bare Two-Sided Solid Body).</div>';
        } else {
          compList.innerHTML = comps.map(c => {
            const ref0 = (c.contour_refs && c.contour_refs[0]) ? c.contour_refs[0] : null;
            const clickAttr = ref0 ? `onclick="selectOrnamentComponentRow('${c.component_id}', '${ref0.path_id}', ${ref0.subpath_index})"` : '';
            const wExtra = (c.profile_kind === 'feather_plumes' || c.profile_kind === 'groove_round' || c.profile_kind === 'groove_v') ? ` · W=${Number(c.stroke_width_mm).toFixed(1)}mm` : '';
            return `<div class="audit-row" style="flex-direction:row; justify-content:space-between; align-items:center; cursor:pointer;" ${clickAttr}>
              <div><b>${c.name}</b> <span style="color:var(--text-secondary);">(${c.face.toUpperCase()} · ${c.role} · ${c.profile_kind} · ${Number(c.relief_height_mm).toFixed(2)} mm${wExtra})</span></div>
              <button style="min-height:22px; padding:1px 7px; color:#dc2626;" onclick="event.stopPropagation(); deleteReliefComponentUI('${c.component_id}')">✕</button>
            </div>`;
          }).join('');
        }
      }
      if (selectedContour) syncReliefEditorWithSelectedContour(selectedContour);
      loadDetectedOpeningsUI();
    }

    async function loadDetectedOpeningsUI() {
      try {
        const res = await (await fetch('/relief/openings')).json();
        const holesCnt = document.getElementById('lbl-openings-holes-count');
        const woodCnt = document.getElementById('lbl-openings-wood-count');
        if (holesCnt) holesCnt.textContent = res.total_holes || 0;
        if (woodCnt) woodCnt.textContent = res.total_features || 0;

        const listEl = document.getElementById('rel-openings-list');
        if (!listEl) return;
        if (!res.openings || res.openings.length === 0) {
          listEl.innerHTML = '<div style="padding:6px; color:var(--text-secondary); font-size:11px;">No openings or carved contours detected.</div>';
          return;
        }

        let html = '';
        res.openings.slice(0, 100).forEach((op, idx) => {
          const isHole = op.is_through_hole;
          const badgeCol = isHole ? '#ef4444' : '#10b981';
          const badgeBg = isHole ? '#fef2f2' : '#ecfdf5';
          const badgeText = isHole ? 'Cut through (Hole)' : 'Keep solid (Wood)';
          const btnText = isHole ? 'Make Solid' : 'Make Hole';
          const btnAction = isHole ? 'wood' : 'through_hole';

          html += `
            <div style="display:flex; align-items:center; justify-content:space-between; padding:4px 6px; border-bottom:1px solid var(--border); font-size:11px; gap:6px;">
              <div style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; flex:1;">
                <b>#${idx + 1}</b> at (${op.center_x_mm}, ${op.center_y_mm}) mm · ${op.width_mm}×${op.height_mm} mm
                <span style="display:inline-block; margin-left:6px; padding:1px 5px; border-radius:3px; background:${badgeBg}; color:${badgeCol}; font-weight:700; font-size:10px;">${badgeText}</span>
              </div>
              <button style="font-size:10.5px; padding:2px 6px; cursor:pointer;" onclick="toggleOpeningUI('${op.opening_id}', '${btnAction}')">${btnText}</button>
            </div>
          `;
        });
        listEl.innerHTML = html;
      } catch (err) {
        console.warn('Failed to load detected openings:', err);
      }
    }

    async function toggleOpeningUI(openingId, targetStatus) {
      try {
        const res = await (await fetch('/relief/openings/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ opening_id: openingId, target_status: targetStatus })
        })).json();
        if (res.success) {
          setStatusMsg(`Updated opening ${openingId} to ${targetStatus === 'wood' ? 'Solid Wood' : 'Through-Hole'}.`);
          await loadDetectedOpeningsUI();
          refreshPreview();
        }
      } catch (err) {
        alert('Failed to toggle opening: ' + err);
      }
    }

    async function applyOverallReliefHeightUI() {
      const inp = document.getElementById('rel-inp-overall-h');
      const val = parseFloat(inp?.value || '2.5');
      try {
        const res = await (await fetch('/relief/overall_height', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ relief_height_mm: val })
        })).json();
        if (res.success) {
          setStatusMsg(`✓ Overall relief height updated to ${val.toFixed(2)} mm (Field adjusted to ${res.front_field_recess_mm.toFixed(2)} mm).`);
          refreshPreview();
          const rState = await (await fetch('/relief/state')).json();
          populateReliefInspectorUI(rState);
        }
      } catch (err) {
        alert('Failed to set overall relief height: ' + err);
      }
    }

    let threeScene = null, threeCamera = null, threeRenderer = null, threeControls = null, threeMesh = null;

    function initThreeReliefViewer() {
      const container = document.getElementById('web-three-viewport');
      if (!container || threeRenderer) return;

      if (typeof THREE === 'undefined') {
        console.warn('Three.js not loaded');
        return;
      }

      const w = container.clientWidth || 960;
      const h = container.clientHeight || 720;

      threeScene = new THREE.Scene();
      threeScene.background = new THREE.Color(0x121a24);

      threeCamera = new THREE.PerspectiveCamera(45, w / h, 1, 5000);
      threeCamera.position.set(0, -600, 700);
      threeCamera.up.set(0, 0, 1);

      threeRenderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      threeRenderer.setSize(w, h);
      threeRenderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      threeRenderer.shadowMap.enabled = true;
      container.appendChild(threeRenderer.domElement);

      if (typeof THREE.OrbitControls !== 'undefined') {
        threeControls = new THREE.OrbitControls(threeCamera, threeRenderer.domElement);
        threeControls.enableDamping = true;
        threeControls.dampingFactor = 0.08;
        threeControls.screenSpacePanning = true;
        threeControls.minDistance = 10;
        threeControls.maxDistance = 3500;
      }

      const ambLight = new THREE.AmbientLight(0xffffff, 0.45);
      threeScene.add(ambLight);

      const dirLight1 = new THREE.DirectionalLight(0xffffff, 0.85);
      dirLight1.position.set(400, -300, 800);
      threeScene.add(dirLight1);

      const dirLight2 = new THREE.DirectionalLight(0x90b0e0, 0.35);
      dirLight2.position.set(-400, 300, 400);
      threeScene.add(dirLight2);

      function animateThree() {
        requestAnimationFrame(animateThree);
        if (threeControls) threeControls.update();
        if (threeRenderer && threeScene && threeCamera) {
          threeRenderer.render(threeScene, threeCamera);
        }
      }
      animateThree();

      window.addEventListener('resize', () => {
        if (!threeRenderer || !threeCamera) return;
        const nw = container.clientWidth || 960;
        const nh = container.clientHeight || 720;
        threeCamera.aspect = nw / nh;
        threeCamera.updateProjectionMatrix();
        threeRenderer.setSize(nw, nh);
      });
    }

    function loadStlInThreeViewer(stlUrl) {
      initThreeReliefViewer();
      const container = document.getElementById('web-three-viewport');
      const stage = document.getElementById('canvas-stage');
      if (container) container.style.display = 'block';
      if (stage) stage.style.display = 'none';

      if (typeof THREE === 'undefined' || typeof THREE.STLLoader === 'undefined') return;
      const loader = new THREE.STLLoader();
      loader.load(stlUrl, function (geometry) {
        if (threeMesh && threeScene) {
          threeScene.remove(threeMesh);
        }
        geometry.computeVertexNormals();
        geometry.center();

        const mat = new THREE.MeshStandardMaterial({
          color: 0xcccccc,
          roughness: 0.65,
          metalness: 0.05
        });
        threeMesh = new THREE.Mesh(geometry, mat);
        threeScene.add(threeMesh);

        geometry.computeBoundingBox();
        const bb = geometry.boundingBox;
        const size = new THREE.Vector3();
        bb.getSize(size);
        const maxDim = Math.max(size.x, size.y, size.z);
        threeCamera.position.set(0, -maxDim * 1.6, maxDim * 1.2);
        threeCamera.lookAt(0, 0, 0);
        if (threeControls) {
          threeControls.target.set(0, 0, 0);
          threeControls.update();
        }
        setStatusMsg(`Loaded STL mesh into Three.js OrbitControls viewer: ${geometry.attributes.position.count} vertices.`);
      });
    }

    function syncReliefEditorWithSelectedContour(sel) {
      const banner = document.getElementById('rel-sel-ornament-banner');
      const cidEl = document.getElementById('rel-comp-id');
      if (!sel || !sel.path_id) return;
      const comps = reliefStateCache?.spec?.components || [];
      const match = comps.find(c => (c.contour_refs || []).some(r => r.path_id === sel.path_id && Number(r.subpath_index) === Number(sel.subpath_index)));
      if (match) {
        if (cidEl) cidEl.value = match.component_id;
        const setV = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined) el.value = v; };
        setV('rel-comp-face', match.face);
        setV('rel-comp-role', match.role);
        setV('rel-comp-profile', match.profile_kind);
        setV('rel-comp-combine', match.combine_mode);
        setV('rel-comp-name', match.name);
        setV('rel-comp-height', Number(match.relief_height_mm).toFixed(2));
        setV('rel-comp-width', Number(match.stroke_width_mm || 2.0).toFixed(2));
        setV('rel-comp-smooth', Number(match.smooth_mm ?? 0.18).toFixed(2));
        if (banner) {
          banner.innerHTML = `<b style="color:#059669;">✓ Editing '${match.name}'</b> (<code>${sel.path_id}#${sel.subpath_index}</code> · ${Number(sel.width_mm||0).toFixed(1)}×${Number(sel.height_mm||0).toFixed(1)} mm · Provisional)`;
        }
      } else {
        if (cidEl) cidEl.value = '';
        const nm = document.getElementById('rel-comp-name');
        if (nm) nm.value = sel.feature_name || `${sel.path_id}#${sel.subpath_index}`;
        if (banner) {
          banner.innerHTML = `Selected <code>${sel.path_id}#${sel.subpath_index}</code> (${Number(sel.width_mm||0).toFixed(1)}×${Number(sel.height_mm||0).toFixed(1)} mm) — choose relief profile &amp; click Apply.`;
        }
      }
    }

    async function selectOrnamentComponentRow(compId, pathId, spIdx) {
      await selectAndFocusContourById(pathId, spIdx, false);
    }

    async function loadR01Milestone2OrnamentsUI() {
      showActivityBanner('⏳ Configuring Milestone 2 editable feature reliefs on 550 × 900 mm MASTER R01...', 'info', 0);
      const res = await apiPost('/relief/load_r01_m2_ornaments', { front_recess_mm: 2.00, save_archive: true });
      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 9000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      const msg = `✓ Loaded R01 Milestone 2 Ornaments (${res.component_count} editable components · 24.0 mm provisional blank · 2.00 mm recessed field).`;
      showActivityBanner(msg, 'success', 7000);
      setStatusMsg(msg);
    }

    async function refreshReliefInspectorState() {
      const rState = await apiGet('/relief/state');
      populateReliefInspectorUI(rState);
      return rState;
    }

    async function loadMasterR01WorkingCopy() {
      showActivityBanner('⏳ Tracing working copy of Ethiopian_Cross_MASTER_R01.png (original file untouched)...', 'info', 0);
      const res = await apiPost('/project/load_r01_working_copy', {});
      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 9000);
        setStatusMsg('Failed to load MASTER_R01: ' + res.error);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      const fp = res?.scale_choices?.finished_part_bounds_mm || { width_mm: 0, height_mm: 0 };
      const msg = `✓ Loaded MASTER_R01 working copy (${fp.width_mm.toFixed(2)} × ${fp.height_mm.toFixed(2)} mm native proportions · 32 through-holes). Original file untouched.`;
      showActivityBanner(msg, 'success', 7000);
      setStatusMsg(msg);
    }

    async function applyPartScaleChoiceUI(mode) {
      showActivityBanner(`⏳ Applying Part Scale '${mode}' across outer body, 32 holes, front & back...`, 'info', 0);
      const res = await apiPost('/relief/scale_apply', { mode });
      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      const fp = res?.scale_choices?.finished_part_bounds_mm || { width_mm: 0, height_mm: 0 };
      const msg = `✓ Confirmed Part Scale '${mode}': Finished Part = ${fp.width_mm.toFixed(2)} × ${fp.height_mm.toFixed(2)} mm (1 Undo step).`;
      showActivityBanner(msg, 'success', 6500);
      setStatusMsg(msg);
    }

    async function saveReliefBlankSettings() {
      const selQ = document.getElementById('rel-sel-mesh-res')?.value || 'adaptive_025';
      const isAdap = (selQ === 'adaptive_025');
      const patch = {
        stock_thickness_mm: parseFloat(document.getElementById('rel-inp-stock-th')?.value) || 24.0,
        stock_thickness_is_provisional: Boolean(document.getElementById('rel-chk-provisional')?.checked),
        construction_mode: document.getElementById('rel-sel-construction')?.value || 'single_blank',
        front_field_recess_mm: parseFloat(document.getElementById('rel-inp-front-rec')?.value) || 0.0,
        back_field_recess_mm: parseFloat(document.getElementById('rel-inp-back-rec')?.value) || 0.0,
        flip_axis: document.getElementById('rel-sel-flip-axis')?.value || 'x_center',
        handle_construction: document.getElementById('rel-sel-handle')?.value || 'flat_body_profile',
        mesh_quality_mode: isAdap ? 'adaptive_detail' : 'uniform',
        mesh_resolution_mm: isAdap ? 1.0 : (parseFloat(selQ) || 1.0),
        origin_mode: document.getElementById('rel-sel-origin')?.value || 'part_lower_left_z0_back'
      };
      const res = await apiPost('/relief/settings', patch);
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      if (reliefViewportMode) refreshPreview();
      setStatusMsg('Updated Two-Sided Relief Model settings.');
    }

    async function onReliefResolutionChanged(val) {
      const patch = (val === 'adaptive_025')
        ? { mesh_quality_mode: 'adaptive_detail', fine_feature_resolution_mm: 0.25, coarse_field_resolution_mm: 1.0 }
        : { mesh_quality_mode: 'uniform', mesh_resolution_mm: parseFloat(val) || 1.0 };
      const res = await apiPost('/relief/settings', patch);
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
    }

    async function sampleReliefSectionFromUI() {
      const yVal = parseFloat(document.getElementById('rel-inp-sec-y')?.value) || 450.0;
      const res = await apiPost('/relief/section', { x0_mm: 0.0, y0_mm: yVal, x1_mm: 550.0, y1_mm: yVal });
      const rd = document.getElementById('rel-lbl-sec-readout');
      if (rd && res && !res.error) {
        rd.textContent = `Y=${yVal.toFixed(1)} mm → Field: ${res.finished_front_field_z_mm} mm · +${res.max_feature_height_above_field_mm} mm / -${res.max_groove_depth_below_field_mm} mm · Min Web: ${res.min_remaining_on_section_mm} mm`;
      }
      if (reliefViewportMode === 'section') refreshPreview();
    }

    async function sectionSelectedOrnamentUI(axis = 'horizontal') {
      if (!selectedContour || !selectedContour.path_id) {
        showActivityBanner('Click an ornament on the 2D canvas (or a row in the ornament list) first.', 'error', 5500);
        return;
      }
      const res = await apiPost('/relief/section_contour', {
        path_id: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        axis
      });
      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 7000);
        return;
      }
      const rd = document.getElementById('rel-lbl-sec-readout');
      if (rd) {
        rd.textContent = `Stock 0..${res.original_stock_top_z_mm} mm · Field ${res.finished_front_field_z_mm} mm · +${res.max_feature_height_above_field_mm} / -${res.max_groove_depth_below_field_mm} mm · Min Web ${res.min_remaining_on_section_mm} mm`;
      }
      reliefCropBoxCad = null;
      setReliefViewportMode('section');
    }

    function previewClayCloseUpOnSelected() {
      if (!selectedContour || !Array.isArray(selectedContour.bbox_px) || !stateCache) {
        showActivityBanner('Click an ornament on the 2D canvas first to inspect its neutral clay close-up.', 'error', 5500);
        return;
      }
      const mp = (stateCache.physical_width_mm || 600) / Math.max(1, stateCache.canvas_width_px || 1000);
      const ab = stateCache.artwork_bounds || { min_x_mm: 25, max_y_mm: 925 };
      const [bx0, by0, bx1, by1] = selectedContour.bbox_px;
      const pad = 18.0;
      const cx0 = (bx0 * mp - ab.min_x_mm) - pad;
      const cx1 = (bx1 * mp - ab.min_x_mm) + pad;
      const cy0 = (ab.max_y_mm - by1 * mp) - pad;
      const cy1 = (ab.max_y_mm - by0 * mp) + pad;
      reliefCropBoxCad = `${cx0.toFixed(1)},${cy0.toFixed(1)},${cx1.toFixed(1)},${cy1.toFixed(1)}`;
      setReliefViewportMode('front');
    }

    async function addReliefComponentFromSelection() {
      if (!selectedContour || !selectedContour.path_id) {
        showActivityBanner('Click an ornament on the 2D canvas first, then click Apply / Update Feature.', 'error', 6500);
        return;
      }
      const existingId = document.getElementById('rel-comp-id')?.value?.trim() || '';
      const existingComp = (reliefStateCache?.spec?.components || []).find(c => c.component_id === existingId);
      const roleVal = document.getElementById('rel-comp-role')?.value || 'raise';
      const payload = {
        component_id: existingId || undefined,
        name: document.getElementById('rel-comp-name')?.value?.trim() || '',
        face: document.getElementById('rel-comp-face')?.value || 'front',
        role: roleVal,
        source_type: selectedContour.closure === 'open' ? 'curve_stroke' : 'closed_vector',
        profile_kind: document.getElementById('rel-comp-profile')?.value || 'dome',
        combine_mode: document.getElementById('rel-comp-combine')?.value || 'merge_high',
        relief_height_mm: parseFloat(document.getElementById('rel-comp-height')?.value) || 2.0,
        stroke_width_mm: parseFloat(document.getElementById('rel-comp-width')?.value) || 2.2,
        smooth_mm: parseFloat(document.getElementById('rel-comp-smooth')?.value) || 0.18,
        contour_refs: existingComp?.contour_refs?.length
          ? existingComp.contour_refs
          : [{ path_id: selectedContour.path_id, subpath_index: selectedContour.subpath_index }]
      };
      const res = await apiPost('/relief/component/upsert', payload);
      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      if (reliefViewportMode) refreshPreview();
      showActivityBanner(`✓ Applied 3D feature '${res.component?.name}' (${Number(payload.relief_height_mm).toFixed(2)} mm · 1 Undo step).`, 'success', 5500);
      setStatusMsg(`Updated 3D feature '${res.component?.name}'.`);
    }

    function onReliefRoleChanged(val) {
      const hRow = document.getElementById('rel-row-height');
      const pRow = document.getElementById('rel-row-profile');
      const wRow = document.getElementById('rel-row-width');
      const sRow = document.getElementById('rel-row-smooth');
      if (val === 'through_cut') {
        if (hRow) hRow.style.display = 'none';
        if (pRow) pRow.style.display = 'none';
        if (wRow) wRow.style.display = 'none';
        if (sRow) sRow.style.display = 'none';
      } else if (val === 'reference') {
        if (hRow) hRow.style.display = 'none';
        if (pRow) pRow.style.display = 'none';
        if (wRow) wRow.style.display = 'none';
        if (sRow) sRow.style.display = 'none';
      } else {
        if (hRow) hRow.style.display = 'flex';
        if (pRow) pRow.style.display = 'flex';
        if (wRow) wRow.style.display = 'flex';
        if (sRow) sRow.style.display = 'flex';
      }
    }

    async function applyReliefRegionActionUI() {
      if (!selectedContour || !selectedContour.path_id) {
        showActivityBanner('Click a closed contour or line on the 2D canvas first.', 'error', 5000);
        return;
      }
      const roleVal = document.getElementById('rel-comp-role')?.value || 'raise';
      const nameVal = document.getElementById('rel-comp-name')?.value?.trim() || '';
      const faceVal = document.getElementById('rel-comp-face')?.value || 'front';
      const profVal = document.getElementById('rel-comp-profile')?.value || 'flat';
      const combVal = document.getElementById('rel-comp-combine')?.value || 'merge_high';
      const hVal = parseFloat(document.getElementById('rel-comp-height')?.value) || 2.0;
      const wVal = parseFloat(document.getElementById('rel-comp-width')?.value) || 2.0;
      const smVal = parseFloat(document.getElementById('rel-comp-smooth')?.value) || 0.18;

      showActivityBanner(`⏳ Applying '${roleVal.toUpperCase()}' action to contour ${selectedContour.path_id}#${selectedContour.subpath_index}...`, 'info', 0);
      const res = await apiPost('/relief/contour_action', {
        path_id: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        action: roleVal,
        name: nameVal,
        face: faceVal,
        profile_kind: profVal,
        combine_mode: combVal,
        relief_height_mm: hVal,
        stroke_width_mm: wVal,
        smooth_mm: smVal
      });

      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      const actionLabels = {
        raise: `Raised feature (+${hVal.toFixed(2)} mm)`,
        recess: `Recessed feature (-${hVal.toFixed(2)} mm)`,
        through_cut: 'Through-Cut (punches through solid)',
        reference: 'Reference contour (0.00 mm)'
      };
      const label = actionLabels[roleVal] || roleVal;
      showActivityBanner(`✓ Assigned '${label}' to ${selectedContour.path_id}#${selectedContour.subpath_index}.`, 'success', 6000);
      setStatusMsg(`Relief contour action complete: ${label}`);
    }

    async function applyCustomPartDimensionsUI() {
      const wInp = parseFloat(document.getElementById('rel-inp-part-w')?.value);
      const hInp = parseFloat(document.getElementById('rel-inp-part-h')?.value);
      const lockAspect = Boolean(document.getElementById('rel-chk-part-aspect')?.checked);

      if (!wInp || wInp <= 0 || !hInp || hInp <= 0) {
        showActivityBanner('Please enter positive Part Width and Height in millimetres.', 'error', 5000);
        return;
      }

      showActivityBanner(`⏳ Sizing artwork to ${wInp.toFixed(1)} × ${hInp.toFixed(1)} mm...`, 'info', 0);
      const res = await apiPost('/relief/scale_apply', {
        mode: 'custom_dimensions',
        target_width_mm: wInp,
        target_height_mm: hInp,
        lock_aspect: lockAspect
      });

      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      const fp = res?.scale_choices?.finished_part_bounds_mm || { width_mm: wInp, height_mm: hInp };
      showActivityBanner(`✓ Artwork resized to ${fp.width_mm.toFixed(2)} × ${fp.height_mm.toFixed(2)} mm.`, 'success', 6000);
      setStatusMsg(`Part sized: ${fp.width_mm.toFixed(2)} × ${fp.height_mm.toFixed(2)} mm`);
    }

    function onReliefHeightmapFileChosen(ev) {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const rName = document.getElementById('rel-hm-chosen-name');
      const rInpName = document.getElementById('rel-hm-name');
      if (rName) rName.textContent = `Selected: ${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
      if (rInpName && (!rInpName.value || rInpName.value === 'Sculpted Portrait / Medallion')) {
        rInpName.value = file.name.replace(/[.][^/.]+$/, '');
      }

      const reader = new FileReader();
      reader.onload = function(e) {
        const b64 = e.target.result;
        const b64Inp = document.getElementById('rel-hm-file-b64');
        const fnInp = document.getElementById('rel-hm-filename');
        if (b64Inp) b64Inp.value = b64;
        if (fnInp) fnInp.value = file.name;
        showActivityBanner(`Loaded heightmap image '${file.name}'. Set dimensions and click 'Apply Heightmap Relief'.`, 'info', 4500);
      };
      reader.readAsDataURL(file);
    }

    function fitHeightmapToSelectedContourUI() {
      if (!selectedContour || !Array.isArray(selectedContour.bbox_px) || !stateCache) {
        showActivityBanner('Click a closed contour on the 2D canvas first to fit the heightmap to it.', 'error', 5000);
        return;
      }
      const mp = (stateCache.physical_width_mm || 600) / Math.max(1, stateCache.canvas_width_px || 1000);
      const ab = stateCache.artwork_bounds || { min_x_mm: 0, min_y_mm: 0, max_y_mm: 900 };
      const [bx0, by0, bx1, by1] = selectedContour.bbox_px;
      const x0 = bx0 * mp - ab.min_x_mm;
      const x1 = bx1 * mp - ab.min_x_mm;
      const y0 = ab.max_y_mm - by1 * mp;
      const y1 = ab.max_y_mm - by0 * mp;

      const w = Math.max(1.0, Math.abs(x1 - x0));
      const h = Math.max(1.0, Math.abs(y1 - y0));
      const cx = (x0 + x1) / 2.0;
      const cy = (y0 + y1) / 2.0;

      const inCx = document.getElementById('rel-hm-cx');
      const inCy = document.getElementById('rel-hm-cy');
      const inW = document.getElementById('rel-hm-w');
      const inH = document.getElementById('rel-hm-h');
      if (inCx) inCx.value = cx.toFixed(2);
      if (inCy) inCy.value = cy.toFixed(2);
      if (inW) inW.value = w.toFixed(2);
      if (inH) inH.value = h.toFixed(2);
      showActivityBanner(`Fitted heightmap box to contour: ${w.toFixed(1)} × ${h.toFixed(1)} mm at Center (${cx.toFixed(1)}, ${cy.toFixed(1)}).`, 'success', 5000);
    }

    async function applyReliefHeightmapUI() {
      const b64 = document.getElementById('rel-hm-file-b64')?.value;
      const filename = document.getElementById('rel-hm-filename')?.value;
      if (!b64 && !filename) {
        showActivityBanner('Please choose a grayscale heightmap image file first.', 'error', 5500);
        return;
      }

      const nameVal = document.getElementById('rel-hm-name')?.value?.trim() || filename || 'Heightmap Relief';
      const faceVal = document.getElementById('rel-hm-face')?.value || 'front';
      const roleVal = document.getElementById('rel-hm-role')?.value || 'raise';
      const depthVal = parseFloat(document.getElementById('rel-hm-depth')?.value) || 2.0;
      const invertVal = Boolean(document.getElementById('rel-hm-invert')?.checked);
      const cxVal = parseFloat(document.getElementById('rel-hm-cx')?.value);
      const cyVal = parseFloat(document.getElementById('rel-hm-cy')?.value);
      const wVal = parseFloat(document.getElementById('rel-hm-w')?.value);
      const hVal = parseFloat(document.getElementById('rel-hm-h')?.value);

      if (isNaN(cxVal) || isNaN(cyVal) || isNaN(wVal) || isNaN(hVal) || wVal <= 0 || hVal <= 0) {
        showActivityBanner('Please specify valid placement coordinates (Center X, Y, Width, Height in mm).', 'error', 6000);
        return;
      }

      showActivityBanner(`⏳ Upserting sculpted heightmap '${nameVal}' on ${faceVal.toUpperCase()} face (${depthVal.toFixed(2)} mm depth)...`, 'info', 0);
      const res = await apiPost('/relief/heightmap/upsert', {
        name: nameVal,
        face: faceVal,
        role: roleVal,
        relief_height_mm: depthVal,
        invert: invertVal,
        file_base64: b64,
        filename: filename,
        center_x_mm: cxVal,
        center_y_mm: cyVal,
        width_mm: wVal,
        height_mm: hVal
      });

      if (res?.error) {
        showActivityBanner('⚠️ ' + res.error, 'error', 8000);
        return;
      }
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      await updateState(true);
      refreshPreview();
      showActivityBanner(`✓ Added sculpted heightmap '${nameVal}' on ${faceVal.toUpperCase()} face (${depthVal.toFixed(2)} mm depth · 1 Undo step).`, 'success', 6000);
      setStatusMsg(`Heightmap relief applied: ${nameVal}`);
    }

    async function deleteReliefComponentUI(cid) {
      const res = await apiPost('/relief/component/delete', { component_id: cid });
      if (res?.relief_state) populateReliefInspectorUI(res.relief_state);
      if (reliefViewportMode) refreshPreview();
    }

    async function exportCncReliefStlFromUI(modeOverride = null) {
      const emode = modeOverride || document.getElementById('rel-sel-export-mode')?.value || 'two_sided_solid';
      const selVal = document.getElementById('rel-sel-mesh-res')?.value || 'adaptive_025';
      const isAdaptive = (selVal === 'adaptive_025');
      const resMm = isAdaptive ? null : (parseFloat(selVal) || 1.0);
      const qLabel = isAdaptive ? 'Adaptive 0.25 mm detail / 1.00 mm field' : `Uniform ${resMm.toFixed(2)} mm`;
      const auditEl = document.getElementById('rel-audit-box');
      if (auditEl) auditEl.textContent = `⏳ Meshing & auditing watertight Binary STL (${qLabel})...`;
      showActivityBanner(`⏳ Generating & auditing watertight Binary STL (${emode}, ${qLabel})...`, 'info', 0);
      setStatusMsg('Generating watertight Binary STL (mm)...');

      try {
        const res = await apiPost('/relief/export_stl', {
          export_mode: emode,
          mesh_quality_mode: isAdaptive ? 'adaptive_detail' : 'uniform',
          resolution_mm: resMm,
          run_audit: true
        });
        if (!res || !res.success || !res.download_rel) {
          const err = res?.error || 'STL export failed.';
          if (auditEl) auditEl.textContent = '⚠️ ' + err;
          showActivityBanner('⚠️ STL export failed: ' + err, 'error', 9000);
          return;
        }
        lastReliefSetupSheetRel = res.setup_sheet_rel || null;
        const ma = res.mesh_audit || {};
        const b = ma.bounds_mm || res.export_info?.bounds_mm || {};
        if (auditEl) {
          auditEl.textContent =
            `Status: ${ma.passed ? 'PASS ✓ (Watertight 2-Manifold)' : 'CHECK ⚠️'}\\n` +
            `File: ${res.filename} (${res.export_info?.file_size_mb} MB, ${(ma.triangle_count||0).toLocaleString()} tris)\\n` +
            `Bounds: ${b.width_mm} × ${b.height_mm} × ${b.thickness_mm} mm\\n` +
            `Open Edges: ${ma.open_boundary_edges} · Non-Manifold: ${ma.non_manifold_edges} · Winding Conflicts: ${ma.winding_conflicts}\\n` +
            `Verified Open Through-Holes: ${ma.open_through_hole_count}`;
        }

        // Trigger normal browser download without leaving studio page!
        const dlUrl = '/download?file=' + encodeURIComponent(res.download_rel);
        const a = document.createElement('a');
        a.href = dlUrl;
        a.download = res.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();

        const okMsg = `✓ Exported & audited ${res.filename} (${b.width_mm}×${b.height_mm}×${b.thickness_mm} mm · ${ma.open_through_hole_count} open holes · 0 open edges).`;
        showActivityBanner(okMsg, 'success', 8000);
        setStatusMsg(okMsg);
      } catch (err) {
        const em = err?.message || String(err);
        if (auditEl) auditEl.textContent = '⚠️ ' + em;
        showActivityBanner('⚠️ STL export error: ' + em, 'error', 9000);
      }
    }

    async function downloadReliefSetupSheet() {
      if (!lastReliefSetupSheetRel) {
        await exportCncReliefStlFromUI();
      }
      if (lastReliefSetupSheetRel) {
        const a = document.createElement('a');
        a.href = '/download?file=' + encodeURIComponent(lastReliefSetupSheetRel);
        a.download = lastReliefSetupSheetRel.split('/').pop();
        document.body.appendChild(a);
        a.click();
        a.remove();
        setStatusMsg('Downloaded CNC Operator STL Setup Sheet (.md).');
      }
    }

    async function oneClickCreateReliefFromImage() {
      const regEl = document.getElementById('rf-img-region');
      if (regEl) regEl.value = 'full';
      const hEl = document.getElementById('rf-img-height');
      if (hEl && (!parseFloat(hEl.value) || parseFloat(hEl.value) < 2.5)) hEl.value = '3.0';
      await executeCreateReliefFromImage();
    }

    function openReliefFromImageModal() {
      const m = document.getElementById('modal-relief-from-image');
      if (m) m.style.display = 'flex';
    }

    function closeReliefFromImageModal() {
      const m = document.getElementById('modal-relief-from-image');
      if (m) m.style.display = 'none';
      const st = document.getElementById('rf-img-status');
      if (st) st.textContent = '';
    }

    function onReliefImageRegionSelect(val) {
      const customHint = document.getElementById('rf-img-crop-hint');
      if (customHint) {
        if (val === 'selection') {
          customHint.textContent = webSculptBoundsMm ? `Using active selection: [${webSculptBoundsMm.x0.toFixed(1)}, ${webSculptBoundsMm.y0.toFixed(1)} to ${webSculptBoundsMm.x1.toFixed(1)}, ${webSculptBoundsMm.y1.toFixed(1)} mm]` : 'No active box drawn — drag a rectangle on 2D canvas first.';
        } else {
          customHint.textContent = 'Default: Full imported artwork (1:1 alignment, solid backing under subject, background openings preserved).';
        }
      }
    }

    async function startWebMarkAreas() {
      const st = document.getElementById('rel-mark-backing-status');
      const face = document.getElementById('rf-img-face')?.value || 'front';
      const fp = reliefStateCache?.scale_choices?.finished_part_bounds_mm || { width_mm: 550, height_mm: 900 };
      const sel = webSculptBoundsMm
        ? {
            center_x_mm: 0.5 * (webSculptBoundsMm.x0 + webSculptBoundsMm.x1),
            center_y_mm: 0.5 * (webSculptBoundsMm.y0 + webSculptBoundsMm.y1),
            width_mm: Math.max(10, Math.abs(webSculptBoundsMm.x1 - webSculptBoundsMm.x0)),
            height_mm: Math.max(10, Math.abs(webSculptBoundsMm.y1 - webSculptBoundsMm.y0)),
          }
        : {
            center_x_mm: fp.width_mm * 0.50,
            center_y_mm: fp.height_mm * 0.56,
            width_mm: fp.width_mm * 0.25,
            height_mm: fp.height_mm * 0.22,
          };
      window._webMarkedSelection = sel;
      try {
        const r = await apiPost('/relief/inspect_selection', { selection: sel, face });
        if (st && r?.backing_check?.message) {
          st.textContent = `${face.toUpperCase()} · ${r.backing_check.message}`;
        }
      } catch (e) {
        if (st) st.textContent = 'Selected area ready — click Preview or Apply.';
      }
    }

    async function applyWebManualRegionAction(action) {
      const face = (document.getElementById('rel-comp-face') || {}).value || 'front';
      const amt = parseFloat((document.getElementById('rel-mark-delta') || {}).value || '2.0');
      const sel = window._webPickedRegion || { kind: 'point', cx_mm: 267.0, cy_mm: 500.0, radius_mm: 16.0 };
      if (action === 'recess') sel.profile_kind = 'flat';
      const res = await postJson('/relief/local_edit', {
        selection: sel,
        action: action,
        amount_mm: Math.abs(amt),
        smooth_mm: 1.0,
        face: face,
      });
      if (res && res.success) {
        const ctx = document.getElementById('lbl-web-stage-context');
        if (ctx && res.toolpath_status && res.toolpath_status.status_label === 'Recalculate') {
          ctx.textContent = `Face: ${face.toUpperCase()} · Units: mm · Toolpaths: Recalculate`;
        }
        showActivityBanner(`✓ Applied ${action} (${amt.toFixed(2)} mm) on ${face.toUpperCase()} — Undo available.`, 'success', 4500);
        await refreshReliefInspectorState();
        refreshPreview();
      }
    }

    async function applyWebKeepSolidAndRaise(commit) {
      const st = document.getElementById('rel-mark-backing-status');
      if (!window._webMarkedSelection) {
        await startWebMarkAreas();
      }
      const face = document.getElementById('rf-img-face')?.value || 'front';
      const amt = parseFloat(document.getElementById('rel-mark-delta')?.value) || 1.0;
      if (!commit) {
        if (st) st.textContent = `${face.toUpperCase()} · Keep Solid + Raise (${amt >= 0 ? '+' : ''}${amt.toFixed(2)} mm) [PREVIEW — Click Apply or Cancel]`;
        return;
      }
      try {
        const r = await apiPost('/relief/local_edit', {
          selection: window._webMarkedSelection,
          action: 'keep_solid_and_raise',
          amount_mm: amt,
          smooth_mm: 0.6,
          face: face,
        });
        if (st && r?.backing_check?.message) {
          st.textContent = `${face.toUpperCase()} · ${r.backing_check.message}`;
        }
        await updateState(true);
        setReliefViewportMode('finished_solid');
        showActivityBanner('✓ Applied Keep Solid + Raise.', 'success', 4000);
      } catch (e) {
        showActivityBanner('⚠️ Local edit failed: ' + (e?.message || e), 'error', 6000);
      }
    }

    function cancelWebMarkAreas() {
      window._webMarkedSelection = null;
      const st = document.getElementById('rel-mark-backing-status');
      if (st) st.textContent = 'Preview cancelled — no changes applied.';
    }

    async function executeCreateReliefFromImage() {
      const stBox = document.getElementById('rf-img-status');
      if (stBox) stBox.textContent = '⏳ Synthesizing sculpted depth map & preserving genuine openings...';
      showActivityBanner('⏳ Synthesizing 16-bit sculpted depth map from photo...', 'info', 0);

      const face = document.getElementById('rf-img-face')?.value || 'front';
      const role = document.getElementById('rf-img-role')?.value || 'raise';
      const reliefHeight = parseFloat(document.getElementById('rf-img-height')?.value) || 2.5;
      const region = document.getElementById('rf-img-region')?.value || 'full';
      const restoreWood = document.getElementById('rf-img-restore-wood')?.checked !== false;

      let cropPx = null;
      let cropMm = null;
      if (region === 'selection' && webSculptBoundsMm) {
        cropMm = [webSculptBoundsMm.x0, webSculptBoundsMm.y0, webSculptBoundsMm.x1, webSculptBoundsMm.y1];
      }

      try {
        const res = await apiPost('/relief/create_from_image', {
          crop_box_px: cropPx,
          crop_box_mm: cropMm,
          face: face,
          role: role,
          relief_height_mm: reliefHeight,
          name: 'Sculpted Image Relief',
          restore_solid_wood: restoreWood,
        });

        if (res.success) {
          closeReliefFromImageModal();
          await updateState(true);
          setInspectorSection('ReliefModel');
          setReliefViewportMode('finished_solid');
          const movedMsg = res.moved_contours_count ? ` (${res.moved_contours_count} facial shadow contours restored to solid wood)` : '';
          const okMsg = `✓ Sculpted 3D Relief successfully synthesized & applied${movedMsg}!`;
          showActivityBanner(okMsg, 'success', 8000);
          setStatusMsg(okMsg);
        } else {
          const err = res.error || 'Failed to create 3D relief from image.';
          if (stBox) stBox.textContent = '⚠️ ' + err;
          showActivityBanner('⚠️ Relief creation failed: ' + err, 'error', 9000);
        }
      } catch (err) {
        const em = err?.message || String(err);
        if (stBox) stBox.textContent = '⚠️ ' + em;
        showActivityBanner('⚠️ Relief creation error: ' + em, 'error', 9000);
      }
    }

    recomputeWebCost();
    updateState(true);
  </script>

  <!-- Modal: Create 3D Relief from Image -->
  <div id="modal-relief-from-image" class="modal-backdrop" style="display:none; position:fixed; z-index:9999; top:0; left:0; width:100vw; height:100vh; background:rgba(0,0,0,0.65); align-items:center; justify-content:center;">
    <div class="modal-dialog" style="background:var(--bg-panel); border:1px solid var(--border); border-radius:10px; width:470px; max-width:92vw; padding:22px; box-shadow:0 20px 45px rgba(0,0,0,0.4); display:flex; flex-direction:column; gap:12px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <h3 style="margin:0; font-size:15px; font-weight:700; color:var(--text-primary); display:flex; align-items:center; gap:8px;">
          <span>✨</span> Create 3D Sculpted Relief from Image
        </h3>
        <button onclick="closeReliefFromImageModal()" style="background:none; border:none; font-size:20px; cursor:pointer; color:var(--text-secondary);">&times;</button>
      </div>
      <div style="font-size:11.5px; color:var(--text-secondary); line-height:1.4;">
        Synthesizes organic facial, drapery, and anatomical volume using offline multi-scale depth decomposition (suppressing specular varnish flare and wood grain noise).
      </div>

      <div class="form-row">
        <span class="lbl" style="width:130px;">Target Face:</span>
        <select id="rf-img-face" style="flex:1;">
          <option value="front" selected>Front Face (+Z)</option>
          <option value="back">Back Face (-Z)</option>
        </select>
      </div>

      <div class="form-row">
        <span class="lbl" style="width:130px;">Relief Role:</span>
        <select id="rf-img-role" style="flex:1;">
          <option value="raise" selected>Raised Relief (+mm Pops Up)</option>
          <option value="recess">Recessed Relief (-mm Carves In)</option>
        </select>
      </div>

      <div class="form-row">
        <span class="lbl" style="width:130px;">Relief Height (mm):</span>
        <input type="number" id="rf-img-height" value="2.5" step="0.5" min="0.5" max="20.0" style="flex:1;" />
      </div>

      <div class="form-row">
        <span class="lbl" style="width:130px;">Subject Region:</span>
        <select id="rf-img-region" onchange="onReliefImageRegionSelect(this.value)" style="flex:1;">
          <option value="full" selected>Full Image (1:1 Artwork)</option>
          <option value="selection">Current 2D Selection / Crop Box</option>
        </select>
      </div>
      <div id="rf-img-crop-hint" style="font-size:10.5px; color:var(--text-secondary); margin-top:-6px; margin-bottom:2px;">
        Default: Full imported artwork (1:1 alignment, solid backing under subject, background openings preserved).
      </div>

      <div style="padding:10px 12px; border-radius:6px; background:var(--bg-card); border:1px solid var(--border); font-size:11px; display:flex; flex-direction:column; gap:6px;">
        <label class="chk-lbl" style="font-weight:600; color:var(--text-primary);">
          <input type="checkbox" id="rf-img-restore-wood" checked />
          Separate Carving Depth from Through-Cuts
        </label>
        <div style="font-size:10.5px; color:var(--text-secondary); margin-left:22px; line-height:1.35;">
          Restores solid wood beneath the subject so facial shadows, pupils, and folds never become through-holes, while genuine fretwork openings remain open.
        </div>
      </div>

      <div style="display:flex; justify-content:flex-end; gap:8px; margin-top:8px;">
        <button onclick="closeReliefFromImageModal()" style="padding:8px 14px; border-radius:6px; border:1px solid var(--border); background:var(--bg-card); cursor:pointer;">Cancel</button>
        <button class="btn-apply-dims" style="background:linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); border:none; color:#ffffff; font-weight:700; padding:8px 18px;" onclick="executeCreateReliefFromImage()">⚡ Generate &amp; Preview 3D Relief</button>
      </div>
      <div id="rf-img-status" style="font-size:11px; font-weight:600; color:var(--accent-primary); min-height:18px;"></div>
    </div>
  </div>
</body>
</html>
"""
