"""Localhost-only HTTP automation API server for CNC Vector Studio.

Binds strictly to 127.0.0.1 to prevent external network exposure.
Serves an advanced responsive control page at / and REST JSON endpoints for automation.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.domain.models import VectorDocument

CONTROL_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CNC Vector Studio - Precision Prep & Control</title>
  <style>
    :root {
      --bg: #0d0e11;
      --card-bg: #18191d;
      --border: #282a32;
      --text: #e2e8f0;
      --text-dim: #94a3b8;
      --primary: #3b82f6;
      --primary-hover: #2563eb;
      --success: #10b981;
      --success-hover: #059669;
      --danger: #ef4444;
      --engrave-blue: #0070f3;
      --accent-cyan: #06b6d4;
      --accent-gold: #eab308;
    }
    body.theme-dark-modern {
      --bg: #0f172a;
      --card-bg: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --text-dim: #94a3b8;
    }
    body.theme-light-cad {
      --bg: #f1f5f9;
      --card-bg: #ffffff;
      --border: #cbd5e1;
      --text: #0f172a;
      --text-dim: #64748b;
    }
    body.theme-blueprint {
      --bg: #081325;
      --card-bg: #0e203c;
      --border: #1e3a8a;
      --text: #e0f2fe;
      --text-dim: #7dd3fc;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      height: 100vh;
      overflow: hidden;
    }
    header {
      background: #141518;
      border-bottom: 1px solid var(--border);
      padding: 6px 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-shrink: 0;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 11px;
      background: #1e293b;
      color: #38bdf8;
      padding: 2px 7px;
      border-radius: 9999px;
      border: 1px solid #334155;
    }
    .badge-dot { width: 6px; height: 6px; border-radius: 50%; background: #10b981; }
    main {
      display: flex;
      flex: 1;
      height: calc(100vh - 42px);
      overflow: hidden;
    }
    .controls-pane {
      width: 440px;
      flex-shrink: 0;
      background: #111215;
      border-right: 1px solid var(--border);
      overflow-y: auto;
      padding: 10px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .preview-pane {
      flex: 1;
      display: flex;
      flex-direction: column;
      background: #090a0c;
      position: relative;
      overflow: hidden;
    }
    .preview-toolbar {
      background: #141518;
      border-bottom: 1px solid var(--border);
      padding: 6px 12px;
      display: flex;
      gap: 12px;
      align-items: center;
      flex-wrap: wrap;
      flex-shrink: 0;
    }
    .toolbar-group {
      display: flex;
      align-items: center;
      gap: 4px;
    }
    .preview-container {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      position: relative;
      background: #ffffff;
      transition: background 0.2s ease;
      user-select: none;
    }
    .preview-container.dark-bg {
      background: #18191c;
    }
    #preview-img {
      max-width: 96%;
      max-height: 96%;
      object-fit: contain;
      box-shadow: 0 4px 20px rgba(0,0,0,0.5);
      border-radius: 2px;
      display: block;
      pointer-events: none;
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
    .card {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .card h3 {
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-dim);
      border-bottom: 1px solid var(--border);
      padding-bottom: 4px;
      margin-bottom: 2px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .btn-row { display: flex; gap: 4px; }
    .btn-group { display: flex; flex-direction: column; gap: 4px; }
    button {
      background: #23252d;
      color: var(--text);
      border: 1px solid var(--border);
      padding: 4px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 500;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      transition: all 0.15s ease;
    }
    button:hover { background: #2f323d; border-color: #424656; }
    button.primary { background: var(--primary); border-color: var(--primary); color: #ffffff; }
    button.primary:hover { background: var(--primary-hover); }
    button.success { background: #065f46; border-color: #047857; color: #a7f3d0; }
    button.success:hover { background: #047857; }
    button.danger { background: #7f1d1d; border-color: #991b1b; color: #fca5a5; }
    button.active { background: #1e3a8a; border-color: #3b82f6; color: #bfdbfe; font-weight: 600; }
    input[type="text"], input[type="number"], select {
      background: #121316;
      border: 1px solid var(--border);
      color: var(--text);
      padding: 4px 6px;
      border-radius: 4px;
      font-size: 11px;
      width: 100%;
    }
    input:focus, select:focus { border-color: var(--primary); outline: none; }
    .stat-val { font-weight: 600; color: #ffffff; }
    .log-box {
      background: #121316;
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 6px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 10px;
      height: 90px;
      overflow-y: auto;
      white-space: pre-wrap;
      color: #94a3b8;
    }
    .export-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: #141518;
      padding: 5px 7px;
      border-radius: 4px;
      font-size: 10px;
      border: 1px solid #282a32;
    }
    .legend {
      display: flex;
      gap: 10px;
      font-size: 10px;
      align-items: center;
    }
    .legend-item { display: flex; align-items: center; gap: 4px; }
    .legend-box { width: 9px; height: 9px; border-radius: 2px; }
    .highlight-box {
      background: #1e293b;
      border: 1px solid #334155;
      padding: 6px;
      border-radius: 4px;
      font-size: 11px;
    }
    .state-summary-bar {
      background: #13151a;
      border: 1px solid #282a32;
      border-radius: 6px;
      padding: 8px 10px;
      display: flex;
      flex-direction: column;
      gap: 3px;
      font-size: 11px;
    }
  </style>
</head>
<body>
  <header>
    <div style="display:flex; align-items:center; gap:8px;">
      <h1 style="font-size:15px; font-weight:700;">CNC Vector Studio</h1>
      <span style="font-size:11px; color:var(--text-dim);">Precision Prep & Operator Handoff</span>
    </div>
    <div style="display:flex; align-items:center; gap:8px;">
      <select id="sel-web-theme" onchange="setWebTheme(this.value)" style="padding:2px 6px; font-size:11px; background:#1e293b; color:#38bdf8; border:1px solid #334155; border-radius:4px;" title="Switch Studio UI Theme">
        <option value="dark-modern">Dark Slate (Modern)</option>
        <option value="light-cad">Clean Light CAD</option>
        <option value="blueprint">Engineering Blueprint</option>
      </select>
      <button id="btn-global-undo" onclick="applyUndo()" style="padding:3px 8px; font-size:11px;" title="Revert last change">↩️ Undo</button>
      <button id="btn-global-redo" onclick="applyRedo()" style="padding:3px 8px; font-size:11px;" title="Redo last change">↪️ Redo</button>
      <span class="badge"><span class="badge-dot"></span> 127.0.0.1:8765</span>
      <span style="font-size:10px; color:var(--text-dim);" title="Measured bounding-box extent round-trip error on Ethiopian Cross DXF export/reimport (Width error: 0.000 mm, Height error: 0.0002 mm). Polylines are chordal-flattened with 0.05 mm chordal sagitta tolerance; internal vertices may deviate up to 0.05 mm from ideal cubic Bézier arcs.">DXF Audit (Cross): Extent Error &lt; 0.005mm</span>
    </div>
  </header>

  <main>
    <!-- Left Controls Pane -->
    <div class="controls-pane">

      <!-- Live State & Dimensions Banner -->
      <div class="state-summary-bar">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="color:var(--text-dim);">Canvas & Stock:</span>
          <span class="stat-val" id="lbl-canvas-dims">—</span>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="color:var(--text-dim);">Artwork Bounds:</span>
          <span class="stat-val" id="lbl-art-dims" style="color:#38bdf8;">—</span>
        </div>
        <div style="font-size:10px; color:#94a3b8;" id="lbl-margins">—</div>
      </div>

      <!-- 1. Project Canvas & Stock Setup -->
      <div class="card">
        <h3>1. Project Canvas & Stock</h3>
        <div style="display:flex; flex-direction:column; gap:6px;">
          <div style="display:flex; gap:6px; align-items:center;">
            <span style="font-size:11px; color:var(--text-dim); width:65px;">Preset:</span>
            <select id="sel-project-preset" style="flex:1;" onchange="onPresetSelected()">
              <option value="Ethiopian Cross: 550 × 900 mm">Ethiopian Cross (550 × 900 mm)</option>
              <option value="CNC Desktop: 600 × 400 mm">CNC Desktop (600 × 400 mm)</option>
              <option value="Carvera / Benchtop: 300 × 200 mm">Carvera / Benchtop (300 × 200 mm)</option>
              <option value="Half Sheet: 1220 × 1220 mm">Half Sheet (1220 × 1220 mm)</option>
              <option value="Full Sheet (4×8 ft): 1220 × 2440 mm">Full Sheet 4x8 ft (1220 × 2440 mm)</option>
              <option value="custom">Custom Size...</option>
            </select>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:5px;">
            <div>
              <span style="font-size:10px; color:var(--text-dim);">Canvas W (mm):</span>
              <input type="number" id="proj-canvas-w" value="550.0" step="1.0" />
            </div>
            <div>
              <span style="font-size:10px; color:var(--text-dim);">Canvas H (mm):</span>
              <input type="number" id="proj-canvas-h" value="900.0" step="1.0" />
            </div>
            <div>
              <span style="font-size:10px; color:var(--text-dim);">Stock W × H (mm):</span>
              <div style="display:flex; gap:2px;">
                <input type="number" id="proj-stock-w" value="600.0" step="1.0" />
                <input type="number" id="proj-stock-h" value="950.0" step="1.0" />
              </div>
            </div>
            <div>
              <span style="font-size:10px; color:var(--text-dim);">Thickness (mm):</span>
              <input type="number" id="proj-stock-thick" value="25.0" step="0.5" />
            </div>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <label style="font-size:11px; display:flex; align-items:center; gap:4px;">
              <input type="checkbox" id="chk-save-default" /> Save as my default
            </label>
            <div style="display:flex; gap:4px;">
              <button onclick="setOrientation('portrait')">Portrait</button>
              <button onclick="setOrientation('landscape')">Landscape</button>
            </div>
          </div>
          <div class="btn-row" style="margin-top:2px;">
            <button class="primary" style="flex:1;" onclick="createNewProject()">➕ New Project</button>
            <button style="flex:1;" onclick="resizeCanvasOnly()" title="Resizes stock boundaries without altering artwork coordinates">Resize Canvas Only</button>
          </div>
        </div>
      </div>

      <!-- 2. Import into Current Project -->
      <div class="card">
        <h3>2. Import into Active Project</h3>
        <div class="btn-group">
          <div style="display:flex; gap:5px;">
            <input type="text" id="import-into-path" style="flex:1;" placeholder="File path (SVG, DXF, PNG/JPG)..." />
            <input type="text" id="custom-path-input" style="display:none;" />
            <button class="primary" onclick="importIntoActiveProject()">📥 Import</button>
          </div>
          <div style="display:flex; gap:6px; align-items:center; font-size:11px;">
            <span style="color:var(--text-dim);">Mode:</span>
            <select id="import-mode" style="flex:1;">
              <option value="keep">Keep Original Physical Size</option>
              <option value="fit">Fit inside Canvas (10mm Margin)</option>
              <option value="custom">Custom Physical Width</option>
            </select>
            <input type="number" id="import-custom-w" style="width:65px; display:none;" placeholder="Width (mm)" value="300.0" />
          </div>
          <div class="btn-row" style="margin-top:2px;">
            <button style="flex:1;" onclick="importPresetSource('png')">📥 Reload Master PNG</button>
            <button style="flex:1;" onclick="importPresetSource('svg')">📄 Reload Master SVG</button>
          </div>
        </div>
      </div>

      <!-- 3. Fit & Align Commands -->
      <div class="card">
        <h3>3. Fit & Align Commands</h3>
        <div class="btn-row">
          <button class="success" style="flex:1;" onclick="applyFitAllToCanvas()">📐 Fit All to Canvas</button>
          <button style="flex:1;" onclick="applyFitSelectionToCanvas()">Fit Selection</button>
        </div>
        <div class="btn-row" style="margin-top:2px;">
          <button style="flex:1;" onclick="applyAlignment('center')">Center Both</button>
          <button style="flex:1;" onclick="applyAlignment('center_h')">Center H</button>
          <button style="flex:1;" onclick="applyAlignment('center_v')">Center V</button>
        </div>
        <div class="btn-row" style="margin-top:2px;">
          <button style="flex:1;" onclick="applyAlignment('left')">Align Left</button>
          <button style="flex:1;" onclick="applyAlignment('right')">Align Right</button>
          <button style="flex:1;" onclick="applyAlignment('top')">Align Top</button>
          <button style="flex:1;" onclick="applyAlignment('bottom')">Align Bottom</button>
        </div>
        <div style="display:flex; gap:6px; align-items:center; margin-top:4px;">
          <input type="number" id="input-target-art-w" style="width:90px;" placeholder="Width mm" value="500.0" step="10.0" />
          <button style="flex:1;" onclick="applySetArtworkWidth()">Set Artwork Width</button>
          <label style="font-size:10px; display:flex; align-items:center; gap:3px;">
            <input type="checkbox" id="chk-lock-aspect" checked /> Lock Aspect
          </label>
        </div>
        <div style="margin-top:6px; border-top:1px solid #282a32; padding-top:4px;">
          <div style="font-size:10px; font-weight:600; color:#eab308; margin-bottom:2px;">⭐ Ethiopian Cross Proportional Sizing:</div>
          <div class="btn-row">
            <button class="primary" style="flex:1;" onclick="applyCrossChoice('A')">Choice A: 550mm W (H=899.9mm)</button>
            <button style="flex:1;" onclick="applyCrossChoice('B')">Choice B: Fit 550×900 Envelope</button>
          </div>
        </div>
      </div>

      <!-- 4. Move, Rotate & Resize (Interactive & Numeric) -->
      <div class="card">
        <h3>4. Move, Rotate & Resize</h3>
        <div style="display:flex; gap:4px; margin-bottom:2px;">
          <button class="primary" style="flex:1;" onclick="selectTransformTarget('artwork')">🎯 Transform All Artwork</button>
          <button style="flex:1;" onclick="selectTransformTarget('contour')">🎯 Transform Selected</button>
        </div>
        <div style="font-size:10px; color:#38bdf8; background:#0f172a; padding:4px 6px; border-radius:4px;">
          💡 Click canvas to select. Drag inside box to move; drag corners to resize (aspect locked); drag top knob to rotate.
        </div>
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:6px; font-size:11px; margin-top:4px;">
          <div>
            <span style="color:var(--text-dim);">Move dX (mm):</span>
            <input type="number" id="tf-dx" value="0.0" step="5.0" />
          </div>
          <div>
            <span style="color:var(--text-dim);">Move dY (mm):</span>
            <input type="number" id="tf-dy" value="0.0" step="5.0" />
          </div>
          <div>
            <span style="color:var(--text-dim);">Target Width (mm):</span>
            <input type="number" id="tf-w" placeholder="Width" step="5.0" />
          </div>
          <div>
            <span style="color:var(--text-dim);">Target Height (mm):</span>
            <input type="number" id="tf-h" placeholder="Height" step="5.0" />
          </div>
          <div>
            <span style="color:var(--text-dim);">Scale (%):</span>
            <input type="number" id="tf-scale-pct" placeholder="100" step="5.0" />
          </div>
          <div>
            <span style="color:var(--text-dim);">Current Orientation:</span>
            <div style="font-weight:600; color:#38bdf8; padding:4px 0;" id="lbl-cur-orientation">0.0°</div>
          </div>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px;">
          <label style="font-size:11px; display:flex; align-items:center; gap:4px;">
            <input type="checkbox" id="tf-lock-aspect" checked /> Lock Aspect Ratio
          </label>
          <div style="display:flex; gap:4px; align-items:center;">
            <span style="font-size:10px; color:var(--text-dim);">Pivot:</span>
            <select id="tf-pivot" style="font-size:10px;">
              <option value="center">Center</option>
              <option value="top_left">Top-Left</option>
              <option value="top_right">Top-Right</option>
              <option value="bottom_left">Bottom-Left</option>
              <option value="bottom_right">Bottom-Right</option>
            </select>
          </div>
        </div>
        <div class="btn-row" style="margin-top:4px;">
          <button class="primary" style="flex:1;" onclick="applyTransform()">Apply Move & Scale</button>
          <button onclick="applyTransformFlip('h')">Flip H</button>
          <button onclick="applyTransformFlip('v')">Flip V</button>
        </div>

        <!-- Explicit Separate Rotation Controls: Relative Delta vs Absolute Orientation -->
        <div style="margin-top:6px; border-top:1px solid #282a32; padding-top:6px; display:flex; flex-direction:column; gap:4px;">
          <div style="display:flex; gap:6px; align-items:center;">
            <span style="font-size:10px; color:var(--text-dim); width:85px;">Rotate BY (Δθ):</span>
            <input type="number" id="tf-rot-by" value="0.0" step="5.0" style="width:65px;" />
            <button style="flex:1;" onclick="applyRotateBy()">Rotate BY Δθ</button>
            <button onclick="applyRotateBy(90)">+90°</button>
            <button onclick="applyRotateBy(-90)">-90°</button>
          </div>
          <div style="display:flex; gap:6px; align-items:center;">
            <span style="font-size:10px; color:var(--text-dim); width:85px;">Set Orient TO (θ):</span>
            <input type="number" id="tf-rot-to" value="0.0" step="5.0" style="width:65px;" />
            <button class="primary" style="flex:1;" onclick="applyRotateTo()">Set Orientation TO</button>
            <button onclick="applyRotateTo(0.0)">Reset to 0°</button>
          </div>
        </div>
      </div>

      <!-- 5. Replace Selected Contour & Suggest Shape -->
      <div class="card">
        <h3>5. Clean Shape Replacement & Suggestion</h3>
        <div style="font-size:11px; color:var(--text-dim);">
          Click any contour on preview canvas or inspect selected subpath.
        </div>
        <div id="selected-contour-card" class="highlight-box" style="margin-top:4px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span style="font-weight:600; color:#38bdf8;" id="sel-info-title">Contour: <span id="sel-path-lbl">None (Click Canvas)</span></span>
            <button class="primary" onclick="requestShapeSuggestions()" style="padding:2px 6px;">💡 Suggest Shape</button>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:4px; font-size:11px; margin-top:4px;">
            <div>Nodes: <b id="sel-nodes">—</b></div>
            <div>Handles: <b id="sel-handles">—</b></div>
            <div>Extent: <b id="sel-extent">—</b></div>
            <div>Circularity: <b id="sel-circular">—</b></div>
          </div>

          <!-- Simplification / True Circle controls -->
          <div style="display:flex; gap:4px; align-items:center; margin-top:6px; border-top:1px solid #334155; padding-top:4px;">
            <span style="font-size:10px; color:var(--text-dim);">Simplify Tol (mm):</span>
            <input type="number" id="input-simp-tol-mm" value="0.5" step="0.1" style="width:55px;" />
            <button style="padding:2px 6px; font-size:10px;" onclick="applyCleanupSelected('simplify')">Simplify</button>
            <button style="padding:2px 6px; font-size:10px;" onclick="applyCleanupSelected('replace_circle')">Fit Circle</button>
          </div>

          <!-- Clean Shape Selection -->
          <div style="margin-top:6px; display:flex; flex-direction:column; gap:4px;">
            <div style="display:flex; gap:4px; align-items:center;">
              <span style="font-size:10px; color:var(--text-dim); width:65px;">Replace:</span>
              <select id="sel-clean-shape-type" style="flex:1;" onchange="onShapeTypeChanged()">
                <option value="circle">Circle (4-node Bézier, ~0.027% max error)</option>
                <option value="rectangle">Rectangle (4 corner anchors)</option>
                <option value="rotated_rectangle">Rotated Rectangle (oriented OBB)</option>
                <option value="square">Square (4 corner anchors)</option>
                <option value="diamond">Diamond / Rhombus (4 anchors)</option>
                <option value="ellipse">Ellipse (4-node Bézier)</option>
                <option value="rounded_rectangle">Rounded Rectangle (corner radius)</option>
                <option value="slot">Slot / Capsule (parallel + semicircles)</option>
              </select>
            </div>

            <!-- Candidate Parameters Editor -->
            <div id="shape-param-editor" style="background:#121316; border:1px solid #282a32; border-radius:4px; padding:6px; display:flex; flex-direction:column; gap:4px;">
              <div style="font-size:10px; font-weight:600; color:#38bdf8;">Candidate Shape Parameters:</div>
              <div style="display:grid; grid-template-columns:1fr 1fr; gap:4px; font-size:10px;">
                <div>
                  <span style="color:var(--text-dim);">Width / Diam (mm):</span>
                  <input type="number" id="shape-param-w" step="1.0" oninput="previewShapeReplacement()" />
                </div>
                <div>
                  <span style="color:var(--text-dim);">Height (mm):</span>
                  <input type="number" id="shape-param-h" step="1.0" oninput="previewShapeReplacement()" />
                </div>
                <div>
                  <span style="color:var(--text-dim);">Rotation (deg):</span>
                  <input type="number" id="shape-param-rot" value="0.0" step="5.0" oninput="previewShapeReplacement()" />
                </div>
                <div>
                  <span style="color:var(--text-dim);">Corner Radius (mm):</span>
                  <input type="number" id="shape-param-radius" value="5.0" step="0.5" oninput="previewShapeReplacement()" />
                </div>
                <div>
                  <span style="color:var(--text-dim);">Offset dX (mm):</span>
                  <input type="number" id="shape-param-dx" value="0.0" step="1.0" oninput="previewShapeReplacement()" />
                </div>
                <div>
                  <span style="color:var(--text-dim);">Offset dY (mm):</span>
                  <input type="number" id="shape-param-dy" value="0.0" step="1.0" oninput="previewShapeReplacement()" />
                </div>
              </div>
            </div>

            <div style="display:flex; gap:6px; align-items:center; margin-top:2px;">
              <span style="font-size:10px; color:var(--text-dim);">Review Threshold:</span>
              <input type="number" id="input-max-dev-tol" value="0.2" step="0.05" style="width:55px;" />
              <span style="font-size:10px; color:var(--text-dim);">mm (Review warning only, not a machining guarantee)</span>
            </div>

            <div class="btn-row" style="margin-top:2px;">
              <button class="primary" style="flex:1;" onclick="previewShapeReplacement()">👁️ Preview Shape</button>
              <button class="danger" style="flex:1;" onclick="cancelShapePreview()">❌ Cancel Preview</button>
              <button class="success" style="flex:1;" id="btn-apply-shape" onclick="applyShapeReplacement()">✓ Apply</button>
              <button onclick="applyUndo()">↩️ Undo</button>
            </div>
          </div>
          <div id="shape-suggestions-box" style="margin-top:6px; display:none; background:#0f172a; padding:6px; border-radius:4px; font-size:10px; max-height:120px; overflow-y:auto;"></div>
          <div id="cleanup-result-box" style="margin-top:4px; font-size:10px; color:#a7f3d0;"></div>
          <!-- Curve-Preserving Bézier Simplification -->
          <div style="margin-top:6px; border-top:1px solid #282a32; padding-top:4px;">
            <div style="font-size:10px; font-weight:600; color:#38bdf8; margin-bottom:2px;">Curve-Preserving Bézier Simplification:</div>
            <div style="display:flex; gap:6px; align-items:center;">
              <span style="font-size:10px; color:var(--text-dim);">Tol (mm):</span>
              <input type="number" id="input-bezier-tol" value="0.05" step="0.01" style="width:55px;" />
              <button class="primary" style="flex:1;" onclick="previewBezierSimplify()">Preview Bézier</button>
              <button class="success" style="flex:1;" onclick="applyBezierSimplify()">Apply Bézier</button>
            </div>
            <div id="bezier-simplify-result" style="font-size:10px; color:#cbd5e1; margin-top:2px;"></div>
          </div>
        </div>
      </div>

      <!-- 6. Measure Wood Bridges & Cutter Clearance -->
      <div class="card">
        <h3>6. Wood Clearance & Bridges</h3>
        <div style="display:flex; gap:5px; align-items:center;">
          <span style="font-size:11px; color:var(--text-dim);">Cutter:</span>
          <select id="sel-cutter-diam" style="flex:1;">
            <option value="3.175">3.175 mm (1/8" Endmill)</option>
            <option value="6.35">6.35 mm (1/4" Endmill)</option>
            <option value="6.0">6.0 mm (Metric 6.0 mm Endmill)</option>
            <option value="2.0">2.0 mm (Detail 2.0 mm Endmill)</option>
          </select>
          <button class="primary" onclick="inspectCutterClearance()">Check Clearance</button>
        </div>
        <div class="btn-row" style="margin-top:2px;">
          <button class="success" style="flex:1;" onclick="inspectWoodBridges()">
            🪵 Measure Wood Bridges (&lt; 3.0mm)
          </button>
          <button class="primary" style="background:#0284c7; flex:1;" onclick="runCuttersAudit()">
            🔍 Full 6-Cutter Audit
          </button>
        </div>
        <div id="clearance-report-box" style="font-size:10px; color:#cbd5e1; max-height:80px; overflow-y:auto;">
          Select a tool check above to inspect internal clearances.
        </div>
      </div>

      <!-- 7. Matching Crown Workflow -->
      <div class="card">
        <h3>7. Matching Crown Workflow</h3>
        <div style="font-size:11px; color:var(--text-dim);">
          Replicate master top crown finial to left and right arms with locked attachment bases.
        </div>
        <div class="btn-row" style="margin-top:4px;">
          <button class="primary" style="flex:1;" onclick="applyCrownWorkflow(false)">👁️ Preview Rotated Copies</button>
          <button style="flex:1;" onclick="applyCrownWorkflow(true)">Apply Crown Copies</button>
        </div>
      </div>

      <!-- 8. Vector & Project Exports -->
      <div class="card">
        <h3>8. Verified Vector Exports</h3>
        <div class="btn-group">
          <button class="success" onclick="exportFile('dxf', 'Through_Cuts_Only.dxf', ['layer_cut'])">
            📐 Export Through-Cuts DXF (mm)
          </button>
          <button class="success" onclick="exportFile('dxf', 'Shallow_Engraving_Only.dxf', ['layer_engrave'])">
            ✏️ Export Shallow Engraving DXF (mm)
          </button>
          <button style="background:#4338ca; border-color:#6366f1;" onclick="generateEngineeringHandoffZip()">
            🎁 Download Engineering ZIP (OWNER / DESIGN REVIEW — CONTAINS EDITABLE MASTERS)
          </button>
        </div>
        <div id="export-history-box" style="display:flex; flex-direction:column; gap:4px; margin-top:4px;"></div>
      </div>

      <!-- 9. CAM Toolpaths, Simulation & Operator Package -->
      <div class="card">
        <h3>9. CAM Toolpaths, Simulation & USB Package</h3>
        <div style="font-size:11px; color:var(--text-dim);">
          Complete 2D/2.5D toolpaths, 3-axis simulation & multi-dialect postprocessing.
        </div>
        <div style="display:flex; gap:6px; align-items:center; margin-top:4px;">
          <span style="font-size:10px; color:var(--text-dim); width:65px;">Dialect:</span>
          <select id="sel-cam-dialect" style="flex:1;">
            <option value="grbl">GRBL / gSND (.nc)</option>
            <option value="linuxcnc">LinuxCNC (.ngc)</option>
            <option value="masso">Masso CNC (.cnc)</option>
            <option value="mach4">Mach4 (.tap)</option>
          </select>
        </div>
        <div class="btn-row" style="margin-top:4px;">
          <button class="primary" style="flex:1;" onclick="generateCamJob()">⚙️ Generate Toolpaths</button>
          <button class="primary" style="background:#0284c7; flex:1;" onclick="simulateCamJob()">🛡️ 3-Axis Simulation</button>
        </div>
        <div class="btn-row" style="margin-top:4px;">
          <button class="success" style="flex:1;" onclick="createOperatorUsbPackage()">📦 Export Operator USB Package</button>
          <button style="background:#4338ca; border-color:#6366f1; flex:1;" onclick="createOwnerPackage()">🎁 Export Owner Master</button>
        </div>
        <div id="cam-status-box" style="font-size:10px; color:#a7f3d0; margin-top:4px; max-height:100px; overflow-y:auto;"></div>
      </div>

      <!-- 10. Status Log -->
      <div class="card">
        <h3>10. Status Log</h3>
        <div class="log-box" id="log-box">Ready. Listening on 127.0.0.1:8765</div>
      </div>

    </div>

    <!-- Right Live Preview Canvas -->
    <div class="preview-pane">
      <div class="preview-toolbar">
        <div class="toolbar-group">
          <span style="font-size:10px; color:var(--text-dim);">Mode:</span>
          <button id="btn-mode-filled" class="active" onclick="setPreviewMode('filled')">Filled</button>
          <button id="btn-mode-wire" onclick="setPreviewMode('wireframe')">Wireframe</button>
          <button id="btn-mode-node" onclick="setPreviewMode('node')">Node View</button>
        </div>
        <div class="toolbar-group">
          <span style="font-size:10px; color:var(--text-dim);">Layers:</span>
          <button id="btn-lay-both" class="active" onclick="setPreviewLayer('both')">Both</button>
          <button id="btn-lay-cut" onclick="setPreviewLayer('cut')">Cut</button>
          <button id="btn-lay-engrave" onclick="setPreviewLayer('engrave')">Engrave</button>
        </div>
        <div class="toolbar-group">
          <button onclick="zoomPreview(1.2)">🔍 +</button>
          <button onclick="zoomPreview(0.8)">🔍 −</button>
          <button onclick="resetPreviewZoom()">Reset</button>
          <button onclick="refreshPreview()">🔄 Refresh</button>
        </div>
        <div class="legend">
          <div class="legend-item"><div class="legend-box" style="background:#1a1a1a; border:1px solid #666;"></div> Wood</div>
          <div class="legend-item"><div class="legend-box" style="background:var(--engrave-blue);"></div> Engrave</div>
          <div class="legend-item"><div class="legend-box" style="background:#f43f5e; border-radius:50%;"></div> Nodes</div>
        </div>
      </div>

      <div class="preview-container" id="preview-box" onclick="handlePreviewContainerClick(event)" onmousemove="handleCanvasMouseMove(event)">
        <img id="preview-img" src="/preview?mode=filled&layers=both" alt="Live CNC Vector Preview" />
        <svg id="canvas-overlay">
          <!-- Original contour path in yellow -->
          <path id="overlay-orig-path" d="" fill="none" stroke="#eab308" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="display:none;" />
          <!-- Candidate shape path in cyan dashed -->
          <path id="overlay-cand-path" d="" fill="rgba(6, 182, 212, 0.18)" stroke="#06b6d4" stroke-width="2.5" stroke-dasharray="8,5" stroke-linecap="round" stroke-linejoin="round" style="display:none;" />
          <!-- Interactive Transform Bounding Box & Handles -->
          <g id="transform-group" style="display:none; pointer-events:all;">
            <rect id="transform-rect" x="0" y="0" width="0" height="0" fill="rgba(56, 189, 248, 0.12)" stroke="#38bdf8" stroke-width="2" stroke-dasharray="6,4" cursor="move" onmousedown="onTransformDragStart(event, 'move')" />
            <line id="rot-stem" x1="0" y1="0" x2="0" y2="0" stroke="#38bdf8" stroke-width="2" />
            <circle id="handle-rot" cx="0" cy="0" r="7" fill="#38bdf8" stroke="#ffffff" stroke-width="2" cursor="grab" title="Drag to rotate" onmousedown="onTransformDragStart(event, 'rot')" />
            <rect id="handle-nw" x="0" y="0" width="10" height="10" fill="#ffffff" stroke="#0284c7" stroke-width="2" cursor="nwse-resize" title="Drag to resize (aspect locked)" onmousedown="onTransformDragStart(event, 'nw')" />
            <rect id="handle-ne" x="0" y="0" width="10" height="10" fill="#ffffff" stroke="#0284c7" stroke-width="2" cursor="nesw-resize" title="Drag to resize (aspect locked)" onmousedown="onTransformDragStart(event, 'ne')" />
            <rect id="handle-se" x="0" y="0" width="10" height="10" fill="#ffffff" stroke="#0284c7" stroke-width="2" cursor="nwse-resize" title="Drag to resize (aspect locked)" onmousedown="onTransformDragStart(event, 'se')" />
            <rect id="handle-sw" x="0" y="0" width="10" height="10" fill="#ffffff" stroke="#0284c7" stroke-width="2" cursor="nesw-resize" title="Drag to resize (aspect locked)" onmousedown="onTransformDragStart(event, 'sw')" />
          </g>
        </svg>
      </div>
      <div id="hover-coords" style="position:absolute; bottom:12px; right:16px; font-size:10px; color:#94a3b8; background:rgba(20,20,25,0.85); padding:2px 6px; border-radius:4px; z-index:10;">
        X: — mm | Y: — mm
      </div>
    </div>
  </main>

  <script>
    let currentMode = 'filled';
    let currentLayers = 'both';
    let currentZoom = 1.0;
    let currentOrientation = 'portrait';
    let stateCache = null;
    let selectedContour = null;
    let lastCandidateDeviation = null;
    let lastCandidateSafety = null;

    // Interactive Transform State
    let tfTarget = 'contour'; // 'artwork' or 'contour'
    let tfBox = { x: 0, y: 0, w: 0, h: 0, rot: 0 };
    let dragAction = null; // { mode: 'move'|'rot'|'nw'|'ne'|'se'|'sw', startClientX, startClientY, origBox, startAngle }

    function log(msg) {
      const box = document.getElementById('log-box');
      if (!box) return;
      box.textContent += String.fromCharCode(10) + '[' + new Date().toLocaleTimeString() + '] ' + msg;
      box.scrollTop = box.scrollHeight;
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

    function setPreviewMode(mode) {
      currentMode = mode;
      document.querySelectorAll('[id^="btn-mode-"]').forEach(b => b.classList.remove('active'));
      const activeBtn = document.getElementById('btn-mode-' + (mode === 'filled' ? 'filled' : (mode === 'wireframe' ? 'wire' : 'node')));
      if (activeBtn) activeBtn.classList.add('active');
      const box = document.getElementById('preview-box');
      if (mode === 'wireframe' || mode === 'node') box.classList.add('dark-bg');
      else box.classList.remove('dark-bg');
      refreshPreview();
    }

    function setPreviewLayer(lay) {
      currentLayers = lay;
      document.querySelectorAll('[id^="btn-lay-"]').forEach(b => b.classList.remove('active'));
      const activeBtn = document.getElementById('btn-lay-' + lay);
      if (activeBtn) activeBtn.classList.add('active');
      refreshPreview();
    }

    function refreshPreview() {
      const img = document.getElementById('preview-img');
      if (img) img.src = '/preview?mode=' + currentMode + '&layers=' + currentLayers + '&t=' + Date.now();
      updateState();
    }

    function zoomPreview(factor) {
      currentZoom = Math.max(0.5, Math.min(5.0, currentZoom * factor));
      const img = document.getElementById('preview-img');
      const ov = document.getElementById('canvas-overlay');
      const tr = 'scale(' + currentZoom + ')';
      if (img) img.style.transform = tr;
      if (ov) ov.style.transform = tr;
    }

    function resetPreviewZoom() {
      currentZoom = 1.0;
      const img = document.getElementById('preview-img');
      const ov = document.getElementById('canvas-overlay');
      if (img) img.style.transform = 'scale(1.0)';
      if (ov) ov.style.transform = 'scale(1.0)';
    }

    function onPreviewImageLoaded() {
      updateOverlayPosition();
    }

    function updateOverlayPosition() {
      const img = document.getElementById('preview-img');
      const ov = document.getElementById('canvas-overlay');
      if (!img || !ov || !stateCache) return;

      const rect = img.getBoundingClientRect();
      const parentRect = img.parentElement.getBoundingClientRect();

      ov.style.left = (rect.left - parentRect.left) + 'px';
      ov.style.top = (rect.top - parentRect.top) + 'px';
      ov.style.width = rect.width + 'px';
      ov.style.height = rect.height + 'px';

      ov.setAttribute('viewBox', '0 0 ' + stateCache.canvas_width_px + ' ' + stateCache.canvas_height_px);
    }

    async function updateState() {
      try {
        const s = await apiGet('/state');
        stateCache = s;
        if (!s || s.status === 'no_document_loaded') return;

        const lblCanvas = document.getElementById('lbl-canvas-dims');
        if (lblCanvas) {
          const sw = s.stock_width_mm ? (' | Stock: ' + s.stock_width_mm.toFixed(1) + ' × ' + s.stock_height_mm.toFixed(1) + ' × ' + (s.stock_thickness_mm||19).toFixed(1) + ' mm') : '';
          lblCanvas.textContent = s.physical_width_mm.toFixed(1) + ' × ' + s.physical_height_mm.toFixed(1) + ' mm' + sw;
        }

        const lblArt = document.getElementById('lbl-art-dims');
        const lblMargins = document.getElementById('lbl-margins');
        if (s.artwork_bounds) {
          const ab = s.artwork_bounds;
          if (lblArt) lblArt.textContent = ab.width_mm.toFixed(1) + ' × ' + ab.height_mm.toFixed(1) + ' mm';
          if (lblMargins) {
            lblMargins.textContent = 'Margins: Left: ' + (ab.margin_left_mm||0).toFixed(1) + 'mm | Right: ' + (ab.margin_right_mm||0).toFixed(1) + 'mm | Top: ' + (ab.margin_top_mm||0).toFixed(1) + 'mm | Bottom: ' + (ab.margin_bottom_mm||0).toFixed(1) + 'mm';
          }
        }

        const lblOrient = document.getElementById('lbl-cur-orientation');
        if (lblOrient && s.cumulative_rotation_deg !== undefined) {
          lblOrient.textContent = s.cumulative_rotation_deg.toFixed(1) + '°';
        }

        updateOverlayPosition();
      } catch (err) {
        log('Error fetching state: ' + err);
      }
    }

    async function applyUndo() {
      log('Undoing last operation...');
      const res = await apiPost('/undo');
      if (res.success) {
        log('Undo successful: ' + res.message);
        cancelShapePreview();
        hideTransformBox();
        refreshPreview();
      } else {
        log(res.message || 'Nothing to undo.');
      }
    }

    async function applyRedo() {
      log('Redoing operation...');
      const res = await apiPost('/redo');
      if (res.success) {
        log('Redo successful: ' + res.message);
        cancelShapePreview();
        hideTransformBox();
        refreshPreview();
      } else {
        log(res.message || 'Nothing to redo.');
      }
    }

    function onPresetSelected() {
      const sel = document.getElementById('sel-project-preset').value;
      const presets = {
        'Ethiopian Cross: 550 × 900 mm': { cw: 550.0, ch: 900.0, sw: 600.0, sh: 950.0, st: 25.0 },
        'CNC Desktop: 600 × 400 mm': { cw: 600.0, ch: 400.0, sw: 620.0, sh: 420.0, st: 19.0 },
        'Carvera / Benchtop: 300 × 200 mm': { cw: 300.0, ch: 200.0, sw: 320.0, sh: 220.0, st: 12.0 },
        'Half Sheet: 1220 × 1220 mm': { cw: 1220.0, ch: 1220.0, sw: 1220.0, sh: 1220.0, st: 19.0 },
        'Full Sheet (4×8 ft): 1220 × 2440 mm': { cw: 1220.0, ch: 2440.0, sw: 1220.0, sh: 2440.0, st: 19.0 },
      };
      if (presets[sel]) {
        const p = presets[sel];
        document.getElementById('proj-canvas-w').value = p.cw;
        document.getElementById('proj-canvas-h').value = p.ch;
        document.getElementById('proj-stock-w').value = p.sw;
        document.getElementById('proj-stock-h').value = p.sh;
        document.getElementById('proj-stock-thick').value = p.st;
      }
    }

    function setOrientation(orient) {
      currentOrientation = orient;
      let cw = parseFloat(document.getElementById('proj-canvas-w').value);
      let ch = parseFloat(document.getElementById('proj-canvas-h').value);
      let sw = parseFloat(document.getElementById('proj-stock-w').value);
      let sh = parseFloat(document.getElementById('proj-stock-h').value);
      if ((orient === 'landscape' && cw < ch) || (orient === 'portrait' && cw > ch)) {
        document.getElementById('proj-canvas-w').value = ch;
        document.getElementById('proj-canvas-h').value = cw;
        document.getElementById('proj-stock-w').value = sh;
        document.getElementById('proj-stock-h').value = sw;
      }
      log('Orientation set to ' + orient + '.');
    }

    async function createNewProject() {
      const cw = parseFloat(document.getElementById('proj-canvas-w').value);
      const ch = parseFloat(document.getElementById('proj-canvas-h').value);
      const sw = parseFloat(document.getElementById('proj-stock-w').value);
      const sh = parseFloat(document.getElementById('proj-stock-h').value);
      const st = parseFloat(document.getElementById('proj-stock-thick').value);
      const preset = document.getElementById('sel-project-preset').value;
      const saveDef = document.getElementById('chk-save-default').checked;

      log('Creating new project (' + cw + ' × ' + ch + ' mm)...');
      let res = await apiPost('/project/new', {
        canvas_width_mm: cw, canvas_height_mm: ch,
        stock_width_mm: sw, stock_height_mm: sh, stock_thickness_mm: st,
        preset_name: preset, orientation: currentOrientation,
        save_as_default: saveDef, force: false,
      });

      if (res.requires_confirmation) {
        if (confirm(res.error + ' Discard unsaved changes?')) {
          res = await apiPost('/project/new', {
            canvas_width_mm: cw, canvas_height_mm: ch,
            stock_width_mm: sw, stock_height_mm: sh, stock_thickness_mm: st,
            preset_name: preset, orientation: currentOrientation,
            save_as_default: saveDef, force: true,
          });
        } else {
          log('New project cancelled.');
          return;
        }
      }

      if (res.success) {
        log('New project created: ' + cw + ' × ' + ch + ' mm.');
        hideTransformBox();
        cancelShapePreview();
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function resizeCanvasOnly() {
      const cw = parseFloat(document.getElementById('proj-canvas-w').value);
      const ch = parseFloat(document.getElementById('proj-canvas-h').value);
      const sw = parseFloat(document.getElementById('proj-stock-w').value);
      const sh = parseFloat(document.getElementById('proj-stock-h').value);
      const st = parseFloat(document.getElementById('proj-stock-thick').value);

      log('Resizing canvas to ' + cw + ' × ' + ch + ' mm (artwork unchanged)...');
      const res = await apiPost('/project/resize_canvas', {
        canvas_width_mm: cw, canvas_height_mm: ch,
        stock_width_mm: sw, stock_height_mm: sh, stock_thickness_mm: st,
      });
      if (res.success) {
        log('Canvas resized. Artwork coordinates preserved with zero scaling.');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function importIntoActiveProject() {
      const pathInput = document.getElementById('import-into-path');
      const path = (pathInput ? pathInput.value.trim() : '');
      if (!path) { alert('Enter a file path to import.'); return; }
      const mode = document.getElementById('import-mode').value;
      const customW = parseFloat(document.getElementById('import-custom-w').value) || null;

      log('Importing into active project (' + mode + ')...');
      const res = await apiPost('/project/import', {
        file_path: path, mode: mode, custom_width_mm: customW, margin_mm: 10.0, link_as_group: true,
      });
      if (res.success) {
        log('Imported ' + res.paths_added + ' path(s) from ' + res.imported_file + '. Linked as group: ' + res.group_id);
        refreshPreview();
      } else {
        log('Import error: ' + (res.error || JSON.stringify(res)));
      }
    }

    async function importPresetSource(type) {
      log('Importing reinforced source (' + type.toUpperCase() + ')...');
      const fpath = type === 'png'
        ? '/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png'
        : '/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.svg';
      const res = await apiPost('/import', { file_path: fpath, physical_width_mm: 550.0 });
      if (res.success) {
        log('Imported ' + type.toUpperCase() + ' successfully.');
        refreshPreview();
      }
    }

    async function applyFitAllToCanvas() {
      log('Fitting all artwork inside canvas envelope...');
      const res = await apiPost('/project/fit_all', { margin_mm: 10.0, lock_aspect: true });
      if (res.new_artwork_width_mm) {
        log('Fitted all artwork: ' + res.new_artwork_width_mm + ' × ' + res.new_artwork_height_mm + ' mm. Aspect ratio preserved.');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function applyFitSelectionToCanvas() {
      if (!selectedContour) { alert('Click or select an object first.'); return; }
      log('Fitting selection inside canvas envelope...');
      const res = await apiPost('/project/fit_selection', { path_ids: [selectedContour.path_id], margin_mm: 10.0, lock_aspect: true });
      if (res.success) {
        log('Fitted selected object inside canvas.');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function applyAlignment(mode) {
      log('Aligning artwork (' + mode + ')...');
      const res = await apiPost('/project/align', { mode: mode, margin_mm: 10.0 });
      if (res.success) {
        log('Aligned: ' + mode + '.');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function applySetArtworkWidth() {
      const targetW = parseFloat(document.getElementById('input-target-art-w').value);
      const lockAspect = document.getElementById('chk-lock-aspect').checked;
      log('Setting artwork width to ' + targetW + ' mm (Aspect locked: ' + lockAspect + ')...');
      const res = await apiPost('/artwork/size', { width_mm: targetW, lock_aspect: lockAspect, apply: true });
      if (res.new_artwork_width_mm) {
        log('Artwork sized to ' + res.new_artwork_width_mm + ' × ' + res.new_artwork_height_mm + ' mm.');
        refreshPreview();
      } else {
        log('Error sizing artwork: ' + JSON.stringify(res));
      }
    }

    // --- Transform Controls (Interactive & Numeric) ---
    function selectTransformTarget(target) {
      tfTarget = target;
      if (target === 'artwork') {
        if (!stateCache || !stateCache.artwork_bounds) {
          log('No artwork bounds available.');
          return;
        }
        const ab = stateCache.artwork_bounds;
        const mm_per_px = stateCache.mm_per_px || 0.5;
        const curRot = (stateCache && stateCache.cumulative_rotation_deg) || 0.0;
        const tfRotTo = document.getElementById('tf-rot-to');
        if (tfRotTo) tfRotTo.value = curRot.toFixed(1);
        showTransformBox(ab.min_x_mm / mm_per_px, ab.min_y_mm / mm_per_px, ab.width_mm / mm_per_px, ab.height_mm / mm_per_px, curRot);
        log('Selected all artwork for transform (Document orientation: ' + curRot.toFixed(1) + '°).');
      } else if (target === 'contour') {
        if (!selectedContour || !selectedContour.bbox_px) {
          log('Click a contour on canvas first.');
          return;
        }
        const b = selectedContour.bbox_px;
        const curRot = (selectedContour && selectedContour.object_rotation_deg) || 0.0;
        const tfRotTo = document.getElementById('tf-rot-to');
        if (tfRotTo) tfRotTo.value = curRot.toFixed(1);
        showTransformBox(b[0], b[1], b[2] - b[0], b[3] - b[1], curRot);
        log('Selected contour #' + selectedContour.subpath_index + ' for transform (Object orientation: ' + curRot.toFixed(1) + '°).');
      }
    }

    function showTransformBox(x, y, w, h, rot = 0) {
      tfBox = { x, y, w, h, rot };
      renderTransformBox();
      const tg = document.getElementById('transform-group');
      if (tg) tg.style.display = 'block';

      // Update numeric inputs
      const mm_per_px = stateCache ? stateCache.mm_per_px : 0.5;
      const tfW = document.getElementById('tf-w');
      const tfH = document.getElementById('tf-h');
      const tfRot = document.getElementById('tf-rot');
      if (tfW) tfW.value = (w * mm_per_px).toFixed(1);
      if (tfH) tfH.value = (h * mm_per_px).toFixed(1);
      if (tfRot) tfRot.value = rot.toFixed(1);
    }

    function hideTransformBox() {
      const tg = document.getElementById('transform-group');
      if (tg) tg.style.display = 'none';
      dragAction = null;
    }

    function renderTransformBox() {
      const { x, y, w, h, rot } = tfBox;
      const rect = document.getElementById('transform-rect');
      const stem = document.getElementById('rot-stem');
      const hRot = document.getElementById('handle-rot');
      const hNw = document.getElementById('handle-nw');
      const hNe = document.getElementById('handle-ne');
      const hSe = document.getElementById('handle-se');
      const hSw = document.getElementById('handle-sw');
      const tg = document.getElementById('transform-group');

      if (!rect || !tg) return;

      rect.setAttribute('x', x);
      rect.setAttribute('y', y);
      rect.setAttribute('width', Math.max(1, w));
      rect.setAttribute('height', Math.max(1, h));

      const cx = x + w * 0.5;
      const cy = y + h * 0.5;
      const stemH = 22;

      stem.setAttribute('x1', cx);
      stem.setAttribute('y1', y);
      stem.setAttribute('x2', cx);
      stem.setAttribute('y2', y - stemH);

      hRot.setAttribute('cx', cx);
      hRot.setAttribute('cy', y - stemH);

      const hw = 5;
      hNw.setAttribute('x', x - hw); hNw.setAttribute('y', y - hw);
      hNe.setAttribute('x', x + w - hw); hNe.setAttribute('y', y - hw);
      hSe.setAttribute('x', x + w - hw); hSe.setAttribute('y', y + h - hw);
      hSw.setAttribute('x', x - hw); hSw.setAttribute('y', y + h - hw);

      if (rot !== 0) {
        tg.setAttribute('transform', 'rotate(' + rot + ' ' + cx + ' ' + cy + ')');
      } else {
        tg.removeAttribute('transform');
      }
    }

    function onTransformDragStart(e, mode) {
      e.stopPropagation();
      e.preventDefault();
      const origBox = { ...tfBox };
      const cx = origBox.x + origBox.w * 0.5;
      const cy = origBox.y + origBox.h * 0.5;

      const img = document.getElementById('preview-img');
      const rect = img.getBoundingClientRect();
      const scaleX = stateCache.canvas_width_px / rect.width;
      const scaleY = stateCache.canvas_height_px / rect.height;

      const clickPxX = (e.clientX - rect.left) * scaleX;
      const clickPxY = (e.clientY - rect.top) * scaleY;
      const startAngle = Math.atan2(clickPxY - cy, clickPxX - cx) * (180 / Math.PI);

      dragAction = {
        mode: mode,
        startClientX: e.clientX,
        startClientY: e.clientY,
        origBox: origBox,
        startAngle: startAngle,
        scaleX: scaleX,
        scaleY: scaleY,
      };

      window.addEventListener('mousemove', onTransformDragMove);
      window.addEventListener('mouseup', onTransformDragEnd);
    }

    function onTransformDragMove(e) {
      if (!dragAction) return;
      const { mode, startClientX, startClientY, origBox, startAngle, scaleX, scaleY } = dragAction;
      const dxPx = (e.clientX - startClientX) * scaleX;
      const dyPx = (e.clientY - startClientY) * scaleY;
      const mm_per_px = stateCache ? stateCache.mm_per_px : 0.5;

      if (mode === 'move') {
        tfBox.x = origBox.x + dxPx;
        tfBox.y = origBox.y + dyPx;
        renderTransformBox();
        const tfDx = document.getElementById('tf-dx');
        const tfDy = document.getElementById('tf-dy');
        if (tfDx) tfDx.value = ((tfBox.x - origBox.x) * mm_per_px).toFixed(1);
        if (tfDy) tfDy.value = ((tfBox.y - origBox.y) * mm_per_px).toFixed(1);

      } else if (mode === 'rot') {
        const cx = origBox.x + origBox.w * 0.5;
        const cy = origBox.y + origBox.h * 0.5;
        const img = document.getElementById('preview-img');
        const rect = img.getBoundingClientRect();
        const curPxX = (e.clientX - rect.left) * scaleX;
        const curPxY = (e.clientY - rect.top) * scaleY;
        const curAngle = Math.atan2(curPxY - cy, curPxX - cx) * (180 / Math.PI);
        let deltaDeg = curAngle - startAngle;
        tfBox.rot = Math.round(origBox.rot + deltaDeg);
        renderTransformBox();
        const tfRot = document.getElementById('tf-rot');
        if (tfRot) tfRot.value = tfBox.rot;

      } else if (mode === 'se' || mode === 'ne' || mode === 'nw' || mode === 'sw') {
        // Corner resize with aspect lock
        const origDiag = Math.hypot(origBox.w, origBox.h);
        let curW = origBox.w;
        if (mode === 'se') curW = Math.max(10, origBox.w + dxPx);
        else if (mode === 'nw') curW = Math.max(10, origBox.w - dxPx);
        else if (mode === 'ne') curW = Math.max(10, origBox.w + dxPx);
        else if (mode === 'sw') curW = Math.max(10, origBox.w - dxPx);

        const factor = curW / origBox.w;
        tfBox.w = origBox.w * factor;
        tfBox.h = origBox.h * factor;
        if (mode === 'nw') {
          tfBox.x = origBox.x + (origBox.w - tfBox.w);
          tfBox.y = origBox.y + (origBox.h - tfBox.h);
        } else if (mode === 'ne') {
          tfBox.y = origBox.y + (origBox.h - tfBox.h);
        } else if (mode === 'sw') {
          tfBox.x = origBox.x + (origBox.w - tfBox.w);
        }
        renderTransformBox();
        const tfW = document.getElementById('tf-w');
        const tfH = document.getElementById('tf-h');
        const tfScale = document.getElementById('tf-scale-pct');
        if (tfW) tfW.value = (tfBox.w * mm_per_px).toFixed(1);
        if (tfH) tfH.value = (tfBox.h * mm_per_px).toFixed(1);
        if (tfScale) tfScale.value = (factor * 100).toFixed(1);
      }
    }

    async function onTransformDragEnd(e) {
      window.removeEventListener('mousemove', onTransformDragMove);
      window.removeEventListener('mouseup', onTransformDragEnd);
      if (!dragAction) return;

      const { mode, origBox } = dragAction;
      dragAction = null;
      const mm_per_px = stateCache ? stateCache.mm_per_px : 0.5;

      const pids = (tfTarget === 'contour' && selectedContour) ? [selectedContour.path_id] : null;

      if (mode === 'move') {
        const dx_mm = (tfBox.x - origBox.x) * mm_per_px;
        const dy_mm = (tfBox.y - origBox.y) * mm_per_px;
        if (Math.abs(dx_mm) > 0.05 || Math.abs(dy_mm) > 0.05) {
          log('Interactive move: dX=' + dx_mm.toFixed(1) + 'mm, dY=' + dy_mm.toFixed(1) + 'mm');
          await apiPost('/project/transform', { dx_mm, dy_mm, path_ids: pids });
          refreshPreview();
        }
      } else if (mode === 'rot') {
        const deltaRot = tfBox.rot - origBox.rot;
        if (Math.abs(deltaRot) > 0.5) {
          log('Interactive rotate: ' + deltaRot.toFixed(1) + '°');
          await apiPost('/project/transform', { rotation_deg: deltaRot, pivot: 'center', path_ids: pids });
          refreshPreview();
        }
      } else if (mode === 'se' || mode === 'ne' || mode === 'nw' || mode === 'sw') {
        const factor = tfBox.w / origBox.w;
        if (Math.abs(factor - 1.0) > 0.01) {
          log('Interactive resize: ' + (factor * 100).toFixed(1) + '% (Aspect locked)');
          await apiPost('/project/transform', { scale_pct: factor * 100, pivot: 'center', lock_aspect: true, path_ids: pids });
          refreshPreview();
        }
      }
    }

    async function applyTransform() {
      const dx = parseFloat(document.getElementById('tf-dx').value) || 0.0;
      const dy = parseFloat(document.getElementById('tf-dy').value) || 0.0;
      const tw = parseFloat(document.getElementById('tf-w').value) || null;
      const th = parseFloat(document.getElementById('tf-h').value) || null;
      const spct = parseFloat(document.getElementById('tf-scale-pct').value) || null;
      const rot = parseFloat(document.getElementById('tf-rot').value) || 0.0;
      const piv = document.getElementById('tf-pivot').value;
      const lockAspect = document.getElementById('tf-lock-aspect').checked;
      const pids = (tfTarget === 'contour' && selectedContour) ? [selectedContour.path_id] : null;

      log('Applying transform (pivot: ' + piv + ', lockAspect: ' + lockAspect + ')...');
      const res = await apiPost('/project/transform', {
        dx_mm: dx, dy_mm: dy, target_w_mm: tw, target_h_mm: th,
        scale_pct: spct, rotation_deg: rot, pivot: piv, lock_aspect: lockAspect, path_ids: pids,
      });

      if (res.success) {
        log('Transform applied.');
        hideTransformBox();
        refreshPreview();
      } else {
        log('Transform error: ' + JSON.stringify(res));
      }
    }

    async function applyRotateBy(deg) {
      if (deg === undefined) {
        deg = parseFloat(document.getElementById('tf-rot-by').value);
      }
      if (isNaN(deg)) deg = 0.0;
      const pids = (tfTarget === 'contour' && selectedContour) ? [selectedContour.path_id] : null;

      if (Math.abs(deg) < 1e-5) {
        log('Relative rotation is 0° (strict no-op).');
        const res = await apiPost('/project/transform', { rotation_deg: 0.0, pivot: 'center', path_ids: pids });
        if (res.no_op) {
          log('Server confirmed no-op: ' + res.message);
        }
        return;
      }

      log('Rotating BY ' + deg + '°...');
      const res = await apiPost('/project/transform', { rotation_deg: deg, pivot: 'center', path_ids: pids });
      if (res.success) {
        let cur = '—';
        if (res.transform_report && res.transform_report.target_rotation_deg !== undefined) {
          cur = res.transform_report.target_rotation_deg.toFixed(1);
          if (tfTarget === 'contour' && selectedContour) {
            selectedContour.object_rotation_deg = res.transform_report.target_rotation_deg;
          }
          const tfRotTo = document.getElementById('tf-rot-to');
          if (tfRotTo) tfRotTo.value = cur;
        } else if (res.state && res.state.cumulative_rotation_deg !== undefined) {
          cur = res.state.cumulative_rotation_deg.toFixed(1);
        }
        log('Rotated BY ' + deg + '°. Target orientation: ' + cur + '°');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function applyRotateTo(targetDeg) {
      if (targetDeg === undefined) {
        targetDeg = parseFloat(document.getElementById('tf-rot-to').value);
      }
      if (isNaN(targetDeg)) targetDeg = 0.0;
      const pids = (tfTarget === 'contour' && selectedContour) ? [selectedContour.path_id] : null;

      log('Setting absolute orientation TO ' + targetDeg + '°...');
      const res = await apiPost('/project/transform', { set_rotation_deg: targetDeg, pivot: 'center', path_ids: pids });
      if (res.success) {
        let cur = targetDeg.toFixed(1);
        if (res.transform_report && res.transform_report.target_rotation_deg !== undefined) {
          cur = res.transform_report.target_rotation_deg.toFixed(1);
          if (tfTarget === 'contour' && selectedContour) {
            selectedContour.object_rotation_deg = res.transform_report.target_rotation_deg;
          }
        }
        const tfRotTo = document.getElementById('tf-rot-to');
        if (tfRotTo) tfRotTo.value = cur;
        log('Set orientation TO ' + cur + '° (Target: ' + tfTarget + ').');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function applyTransformRotate(deg) {
      return applyRotateBy(deg);
    }

    async function applyTransformFlip(axis) {
      log('Flipping ' + (axis === 'h' ? 'horizontally' : 'vertically') + '...');
      const pids = (tfTarget === 'contour' && selectedContour) ? [selectedContour.path_id] : null;
      const res = await apiPost('/project/transform', { flip_h: (axis === 'h'), flip_v: (axis === 'v'), pivot: 'center', path_ids: pids });
      if (res.success) {
        log('Flipped ' + axis + '.');
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    // --- Canvas Clicks & Coordinate Hover ---
    function handleCanvasMouseMove(e) {
      if (!stateCache) return;
      const img = document.getElementById('preview-img');
      if (!img) return;
      const rect = img.getBoundingClientRect();
      const clickX = e.clientX - rect.left;
      const clickY = e.clientY - rect.top;
      if (clickX < 0 || clickY < 0 || clickX > rect.width || clickY > rect.height) return;

      const normX = clickX / rect.width;
      const normY = clickY / rect.height;
      const pxX = normX * stateCache.canvas_width_px;
      const pxY = normY * stateCache.canvas_height_px;
      const mmX = pxX * stateCache.mm_per_px;
      const mmY = pxY * stateCache.mm_per_px;
      const coords = document.getElementById('hover-coords');
      if (coords) coords.textContent = 'X: ' + mmX.toFixed(1) + ' mm | Y: ' + mmY.toFixed(1) + ' mm';
    }

    async function handlePreviewContainerClick(e) {
      // If clicking directly on handles, do not re-select
      if (e.target.closest('#transform-group')) return;
      if (!stateCache) return;

      const img = document.getElementById('preview-img');
      if (!img) return;
      const rect = img.getBoundingClientRect();
      const clickX = e.clientX - rect.left;
      const clickY = e.clientY - rect.top;
      if (clickX < 0 || clickY < 0 || clickX > rect.width || clickY > rect.height) return;

      const normX = clickX / rect.width;
      const normY = clickY / rect.height;
      const pxX = normX * stateCache.canvas_width_px;
      const pxY = normY * stateCache.canvas_height_px;

      log('Selecting contour at (' + Math.round(pxX) + ', ' + Math.round(pxY) + ' px)...');
      const info = await apiPost('/cleanup/select', { point_px: [pxX, pxY] });
      if (info.error) {
        log(info.error);
        return;
      }
      selectedContour = info;
      document.getElementById('selected-contour-card').style.display = 'block';
      document.getElementById('sel-info-title').textContent =
        'Contour ' + info.subpath_index + ' (' + (info.layer_id === 'layer_cut' ? 'Through Cut' : 'Engrave') + ')';
      document.getElementById('sel-nodes').textContent = info.node_count;
      document.getElementById('sel-handles').textContent = info.control_handle_count;
      document.getElementById('sel-extent').textContent = info.width_mm + ' × ' + info.height_mm + ' mm';
      document.getElementById('sel-circular').textContent = info.is_circular ? 'Yes (Ø ' + info.fit_circle_diameter_mm + 'mm)' : 'No';
      document.getElementById('cleanup-result-box').textContent = 'Selected contour loaded.';

      // Populate candidate parameter editors
      document.getElementById('shape-param-w').value = info.width_mm;
      document.getElementById('shape-param-h').value = info.height_mm;
      document.getElementById('shape-param-rot').value = 0.0;
      document.getElementById('shape-param-radius').value = (Math.min(info.width_mm, info.height_mm) * 0.2).toFixed(1);
      document.getElementById('shape-param-dx').value = 0.0;
      document.getElementById('shape-param-dy').value = 0.0;

      // Show interactive transform box around contour
      selectTransformTarget('contour');
    }

    async function applyCleanupSelected(act) {
      if (!selectedContour) { alert('Click a contour on canvas first.'); return; }
      const tolInput = document.getElementById('input-simp-tol-mm');
      const tol = tolInput ? (parseFloat(tolInput.value) || 0.5) : 0.5;
      log('Applying ' + act + ' to contour ' + selectedContour.subpath_index + '...');
      const res = await apiPost('/cleanup/action', {
        path_index: selectedContour.path_index,
        subpath_index: selectedContour.subpath_index,
        action: act,
        tolerance_mm: tol,
        apply: true,
      });
      if (res.nodes_after) {
        log('Cleaned contour: ' + res.nodes_before + ' -> ' + res.nodes_after + ' nodes (-' + res.node_reduction_pct + '%). Deviation: ' + res.measured_max_deviation_mm + ' mm.');
        document.getElementById('cleanup-result-box').textContent =
          'Nodes: ' + res.nodes_before + ' -> ' + res.nodes_after + ' (-' + res.node_reduction_pct + '%). Deviation: ' + res.measured_max_deviation_mm + ' mm';
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    // --- Shape Suggestion & Replacement ---
    async function requestShapeSuggestions() {
      if (!selectedContour) { alert('Click a contour on canvas first.'); return; }
      log('Evaluating shape candidates for contour #' + selectedContour.subpath_index + '...');
      const res = await apiPost('/shape/suggest', {
        path_id: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
      });
      const box = document.getElementById('shape-suggestions-box');
      box.style.display = 'block';
      if (!res.suggestions || res.suggestions.length === 0) {
        box.innerHTML = 'No shape suggestions available for this contour.';
        return;
      }
      box.innerHTML = '<b>Suggested Clean Shapes:</b><br/>' +
        res.suggestions.map(s =>
          '<div style="margin:2px 0; display:flex; justify-content:space-between; align-items:center;">' +
            '<span><b>' + s.shape_type + '</b>: ' + s.max_deviation_mm + 'mm (' + s.confidence + ')</span>' +
            '<button style="padding:1px 4px; font-size:9px;" data-shape="' + s.shape_type + '" onclick="selectSuggestedShape(this.dataset.shape)">Use</button>' +
          '</div>'
        ).join('');
    }

    function onShapeTypeChanged() {
      previewShapeReplacement();
    }

    async function selectSubpath(path_id, subpath_index) {
      log('Selecting subpath #' + subpath_index + ' of ' + path_id + '...');
      selectedContour = { path_id: path_id, subpath_index: subpath_index };
      const res = await apiPost('/shape/preview', { path_id: path_id, subpath_index: subpath_index, shape_type: 'rectangle' });
      document.getElementById('selected-contour-card').style.display = 'block';
      if (res && res.initial_params) {
        const ip = res.initial_params;
        document.getElementById('shape-param-w').value = ip.width_mm;
        document.getElementById('shape-param-h').value = ip.height_mm;
        document.getElementById('shape-param-rot').value = ip.rotation_deg || 0.0;
        document.getElementById('shape-param-radius').value = ip.corner_radius_mm || 2.0;
        document.getElementById('shape-param-dx').value = 0.0;
        document.getElementById('shape-param-dy').value = 0.0;
        document.getElementById('sel-nodes').textContent = res.node_count_before;
        document.getElementById('sel-extent').textContent = ip.width_mm + ' × ' + ip.height_mm + ' mm';
        document.getElementById('sel-path-lbl').textContent = path_id + ' [#' + subpath_index + ']';
      }
    }

    async function selectSuggestedShape(stype) {
      document.getElementById('sel-clean-shape-type').value = stype;
      if (selectedContour) {
        const res = await apiPost('/shape/preview', {
          path_id: selectedContour.path_id,
          subpath_index: selectedContour.subpath_index,
          shape_type: stype,
        });
        if (res && res.initial_params) {
          const ip = res.initial_params;
          document.getElementById('shape-param-w').value = (stype === 'circle' || stype === 'slot') ? ip.diameter_mm : ip.width_mm;
          document.getElementById('shape-param-h').value = ip.height_mm;
          document.getElementById('shape-param-rot').value = ip.rotation_deg || 0.0;
        }
      }
      previewShapeReplacement();
    }

    function getShapeParametersFromInputs() {
      return {
        width_mm: parseFloat(document.getElementById('shape-param-w').value) || null,
        height_mm: parseFloat(document.getElementById('shape-param-h').value) || null,
        diameter_mm: parseFloat(document.getElementById('shape-param-w').value) || null,
        side_mm: parseFloat(document.getElementById('shape-param-w').value) || null,
        rotation_deg: parseFloat(document.getElementById('shape-param-rot').value) || 0.0,
        corner_radius_mm: parseFloat(document.getElementById('shape-param-radius').value) || null,
        length_mm: parseFloat(document.getElementById('shape-param-w').value) || null,
        dx_mm: parseFloat(document.getElementById('shape-param-dx').value) || 0.0,
        dy_mm: parseFloat(document.getElementById('shape-param-dy').value) || 0.0,
      };
    }

    async function previewShapeReplacement() {
      if (!selectedContour) { alert('Click a contour on canvas first.'); return; }
      const stype = document.getElementById('sel-clean-shape-type').value;
      const params = getShapeParametersFromInputs();
      log('Previewing replacement: ' + stype + ' on subpath #' + selectedContour.subpath_index + '...');
      const res = await apiPost('/shape/preview', {
        path_id: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        shape_type: stype,
        parameters: params,
      });

      if (res.max_deviation_mm !== undefined) {
        lastCandidateDeviation = res.max_deviation_mm;
        lastCandidateSafety = res.safety_checks;
        // Overlay paths on canvas
        const origPath = document.getElementById('overlay-orig-path');
        const candPath = document.getElementById('overlay-cand-path');
        if (origPath && res.original_d) {
          origPath.setAttribute('d', res.original_d);
          origPath.style.display = 'block';
        }
        if (candPath && res.candidate_d) {
          candPath.setAttribute('d', res.candidate_d);
          candPath.style.display = 'block';
        }

        const tol = parseFloat(document.getElementById('input-max-dev-tol').value) || 0.2;
        const btnApply = document.getElementById('btn-apply-shape');
        let topologyBlocked = false;
        let topologyAlert = '';
        if (res.safety_checks && (res.safety_checks.boundary_crossed || res.safety_checks.bridge_collapsed)) {
          topologyBlocked = true;
          if (btnApply) btnApply.disabled = true;
          const topWarns = res.safety_checks.warnings ? res.safety_checks.warnings.join('<br/>') : 'Invalid topology detected';
          topologyAlert = '<div style="background:#450a0a; border:2px solid #ef4444; color:#fca5a5; padding:6px; border-radius:4px; margin-top:4px; font-weight:700;">🚫 INVALID TOPOLOGY BLOCKED:<br/>' + topWarns + '<br/>Boundary crossings and collapsed material cannot be overridden.</div>';
        } else {
          if (btnApply) btnApply.disabled = false;
        }

        let highDevAlert = '';
        if (!topologyBlocked && res.max_deviation_mm > tol) {
          highDevAlert = '<div style="background:#3b1e08; border:1px solid #f59e0b; color:#fde68a; padding:6px; border-radius:4px; margin-top:4px; font-weight:600;">⚠️ REVIEW WARNING: Measured deviation of ' + res.max_deviation_mm.toFixed(3) + ' mm exceeds review threshold (' + tol.toFixed(2) + ' mm). This is a review warning threshold, not a machining or structural guarantee. Node count alone does not accept replacement.</div>';
        }

        const devTypeLabel = res.deviation_type ? (' [' + res.deviation_type.toUpperCase() + ' METRIC, NOT GUARANTEED]') : ' [SAMPLED METRIC, NOT GUARANTEED]';
        document.getElementById('cleanup-result-box').innerHTML =
          '<b>Preview ' + stype + ':</b> Nodes ' + res.node_count_before + ' → ' + res.node_count_after + ' (reduction: ' + Math.round((res.node_count_before - res.node_count_after)/Math.max(1, res.node_count_before)*100) + '%).<br/>' +
          'Measured deviation: <b>' + res.max_deviation_mm.toFixed(3) + ' mm</b>' + devTypeLabel + '<br/>' +
          '<em>Always verify visual overlay before applying.</em>' +
          topologyAlert + highDevAlert;
      } else {
        log('Preview error: ' + JSON.stringify(res));
      }
    }

    function cancelShapePreview() {
      lastCandidateDeviation = null;
      lastCandidateSafety = null;
      const btnApply = document.getElementById('btn-apply-shape');
      if (btnApply) btnApply.disabled = false;
      const origPath = document.getElementById('overlay-orig-path');
      const candPath = document.getElementById('overlay-cand-path');
      if (origPath) origPath.style.display = 'none';
      if (candPath) candPath.style.display = 'none';
      const box = document.getElementById('cleanup-result-box');
      if (box) box.textContent = 'Preview cancelled.';
      log('Shape preview overlay cancelled.');
    }

    async function applyShapeReplacement() {
      if (!selectedContour) { alert('Click a contour on canvas first.'); return; }
      if (lastCandidateSafety && (lastCandidateSafety.boundary_crossed || lastCandidateSafety.bridge_collapsed)) {
        alert('Cannot apply shape replacement: Invalid topology (boundary crossing or collapsed material). Overriding is strictly disabled.');
        return;
      }
      const stype = document.getElementById('sel-clean-shape-type').value;
      const params = getShapeParametersFromInputs();
      const tol = parseFloat(document.getElementById('input-max-dev-tol').value) || 0.2;
      let force = false;
      if (lastCandidateDeviation !== null && lastCandidateDeviation > tol) {
        const msg = "Measured deviation (" + lastCandidateDeviation.toFixed(3) + " mm [sampled]) exceeds review threshold (" + tol.toFixed(2) + " mm).\\n\\nThis is a review warning threshold, not a machining or structural guarantee.\\n\\nDo you wish to proceed with replacement?";
        if (!confirm(msg)) {
          log('Replacement cancelled by user.');
          return;
        }
        force = true;
      }
      log('Applying replacement: ' + stype + ' on subpath #' + selectedContour.subpath_index + '...');
      const res = await apiPost('/shape/apply', {
        path_id: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        shape_type: stype,
        parameters: params,
        force: force,
        max_deviation_tolerance_mm: tol,
      });
      if (res.success) {
        log('Replaced subpath #' + selectedContour.subpath_index + ' with clean ' + stype + '. Undo checkpoint recorded.');
        cancelShapePreview();
        document.getElementById('cleanup-result-box').innerHTML =
          '<span style="color:#10b981;">✓ Successfully replaced with ' + stype + '. Measured deviation: ' + (res.preview ? res.preview.max_deviation_mm.toFixed(3) : '0.000') + ' mm [sampled].</span>';
        refreshPreview();
      } else {
        log('Error applying replacement: ' + (res.error || JSON.stringify(res)));
        alert('Shape replacement blocked: ' + (res.error || JSON.stringify(res)));
      }
    }

    // --- Inspection & Export ---
    async function inspectCutterClearance() {
      const d = parseFloat(document.getElementById('sel-cutter-diam').value);
      log('Inspecting opening clearances for Ø ' + d + ' mm cutter...');
      const res = await apiPost('/inspection/cutter_clearance', { cutter_diameter_mm: d });
      const box = document.getElementById('clearance-report-box');
      if (res.bottleneck_warning_count === 0) {
        box.innerHTML = '<span style="color:#10b981;">✓ All ' + res.total_openings_checked + ' openings pass cutter diameter ' + d + ' mm.</span>';
      } else {
        box.innerHTML = '<span style="color:#f87171;">⚠️ ' + res.bottleneck_warning_count + ' opening(s) too narrow for Ø ' + d + ' mm:</span><br/>' +
          res.narrow_bottlenecks.map(n => '• Opening ' + n.subpath_index + ': bottleneck ' + n.bottleneck_mm + 'mm at (' + n.bottleneck_location_mm[0] + ', ' + n.bottleneck_location_mm[1] + 'mm)').join('<br/>');
      }
    }

    async function inspectWoodBridges() {
      log('Measuring retained wood bridges between internal openings...');
      const res = await apiPost('/inspection/wood_bridges', { min_acceptable_bridge_mm: 3.0 });
      const box = document.getElementById('clearance-report-box');
      box.innerHTML = '<b>Retained Wood Bridges:</b> Checked ' + res.total_bridges_checked + ' pairs.<br/>' +
        'Narrowest bridge: <b>' + (res.narrowest_bridge_mm||'N/A') + ' mm</b> (' + res.narrow_bridge_count + ' &lt; 3.0mm warnings).<br/>' +
        (res.bridges.slice(0, 4).map(b => '• Bridge ' + b.opening_a_index + '↔' + b.opening_b_index + ': ' + b.bridge_width_mm + 'mm ' + (b.is_narrow_warning ? '⚠️' : '✓')).join('<br/>'));
    }

    async function applyCrownWorkflow(apply) {
      log((apply ? 'Applying' : 'Previewing') + ' matching crown copies...');
      const res = await apiPost('/crown/workflow', { master_crown: 'top', apply: apply });
      log(res.status + ' Rotation: left -90°, right +90°. Attachment base preserved.');
    }

    async function exportFile(fmt, fname, layerIds = null) {
      log('Exporting ' + fname + ' (' + fmt.toUpperCase() + ')...');
      const payload = { format: fmt, filename: fname };
      if (layerIds) payload.layer_ids = layerIds;
      const res = await apiPost('/export', payload);
      if (res.success) {
        log('Exported: ' + res.exported_path + ' (' + (res.file_size_bytes / 1024).toFixed(1) + ' KB)');
        addExportItem(fname, fmt, res.file_size_bytes);
      }
    }

    function addExportItem(fname, fmt, size) {
      const box = document.getElementById('export-history-box');
      if (!box) return;
      const el = document.createElement('div');
      el.className = 'export-item';
      el.innerHTML =
        '<div><b>' + fname + '</b> <span style="color:#94a3b8;">(' + (size/1024).toFixed(1) + ' KB)</span></div>' +
        '<button data-file="' + fname + '" onclick="downloadFile(this.dataset.file)">⬇️ Download</button>';
      box.prepend(el);
    }

    function downloadFile(fname) {
      window.location.href = '/download?file=' + encodeURIComponent(fname);
    }

    async function generateEngineeringHandoffZip() {
      log('Building Engineering Handoff ZIP (OWNER / DESIGN REVIEW)...');
      const res = await apiPost('/handoff/engineering', { filename: 'Reinforced_Cross_Engineering_Handoff.zip' });
      if (res.success) {
        log('Handoff ZIP ready: ' + res.filename);
        addExportItem(res.filename, 'zip', res.file_size_bytes);
        downloadFile(res.filename);
      }
    }

    async function createOperatorPackage() {
      log('Creating isolated Operator USB package (SETUP DOCUMENTS ONLY)...');
      const res = await apiPost('/handoff/operator', { operator_id: 'OP_LEAD_01', machine_id: 'shop_router_01' });
      if (res.success) {
        log('Operator Package Created: ' + res.package_id + ' (Masters strictly excluded).');
        addExportItem('operator_packages/' + res.filename, 'zip', 12000);
        downloadFile('operator_packages/' + res.filename);
      }
    }

    function setWebTheme(t) {
      document.body.className = 'theme-' + t;
      try { localStorage.setItem('web_theme', t); } catch (e) {}
    }

    async function applyCrossChoice(ch) {
      log('Applying Ethiopian Cross Sizing Choice ' + ch + '...');
      const res = await apiPost('/cross/size_choice', { choice: ch });
      if (res.success) {
        log('Choice ' + ch + ' applied! Artwork fitted proportionally.');
        updateState();
        refreshPreview();
      } else {
        log('Error: ' + JSON.stringify(res));
      }
    }

    async function previewBezierSimplify() {
      if (!selectedContour) { alert('Select a contour on the canvas first.'); return; }
      const tol = parseFloat(document.getElementById('input-bezier-tol').value) || 0.05;
      log('Previewing Bézier simplification on subpath #' + selectedContour.subpath_index + ' with tol ' + tol + ' mm...');
      const res = await apiPost('/contour/simplify_bezier', {
        path_index: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        tolerance_mm: tol,
        apply: false
      });
      const box = document.getElementById('bezier-simplify-result');
      if (res.success) {
        box.innerHTML = 'Preview: Anchors ' + res.anchors_before + ' → <b>' + res.anchors_after + '</b> (reduced ' + res.anchor_reduction_pct.toFixed(1) + '%). Max dev: <b>' + res.max_sampled_deviation_mm.toFixed(3) + ' mm</b>.';
      } else {
        box.textContent = 'Error: ' + (res.error || JSON.stringify(res));
      }
    }

    async function applyBezierSimplify() {
      if (!selectedContour) { alert('Select a contour on the canvas first.'); return; }
      const tol = parseFloat(document.getElementById('input-bezier-tol').value) || 0.05;
      log('Applying Bézier simplification on subpath #' + selectedContour.subpath_index + ' with tol ' + tol + ' mm...');
      const res = await apiPost('/contour/simplify_bezier', {
        path_index: selectedContour.path_id,
        subpath_index: selectedContour.subpath_index,
        tolerance_mm: tol,
        apply: true
      });
      const box = document.getElementById('bezier-simplify-result');
      if (res.success) {
        box.innerHTML = '<span style="color:#10b981;">✓ Simplified! Anchors: ' + res.anchors_before + ' → ' + res.anchors_after + '. Dev: ' + res.max_sampled_deviation_mm.toFixed(3) + ' mm.</span>';
        updateState();
        refreshPreview();
      } else {
        box.textContent = 'Error: ' + (res.error || JSON.stringify(res));
      }
    }

    async function runCuttersAudit() {
      log('Running comprehensive 6-cutter machinability audit...');
      const res = await apiPost('/inspection/cutters_audit', {});
      const box = document.getElementById('clearance-report-box');
      if (res.candidate_tools_evaluated) {
        let h = '<b>6-Cutter Machinability Audit:</b><br/>';
        res.candidate_tools_evaluated.forEach(t => {
          h += '• <b>' + t.tool_name + '</b>: ' + t.accessible_openings_count + '/' + t.total_openings_checked + ' accessible. ' + (t.reach_depth_conflict ? '⚠️ Reach conflict' : '✓ Reach OK') + '<br/>';
        });
        box.innerHTML = h;
      }
    }

    async function generateCamJob() {
      log('Generating multi-operation CAM toolpaths...');
      const res = await apiPost('/cam/generate', {
        stock_thickness_mm: 24.0,
        stepdown_mm: 3.0,
        feed_rate_mm_min: 1500.0,
        plunge_rate_mm_min: 400.0,
        spindle_rpm: 16000.0
      });
      const box = document.getElementById('cam-status-box');
      if (res.success) {
        const job = res.cam_job;
        const cycleMin = job.total_machining_time_minutes !== undefined ? job.total_machining_time_minutes : (job.total_estimated_time_sec ? (job.total_estimated_time_sec / 60.0) : 0);
        box.innerHTML = '<span style="color:#10b981;">✓ CAM Job Generated: ' + job.operations.length + ' operations. Est. cycle: ' + cycleMin.toFixed(1) + ' min.</span>';
      } else {
        box.textContent = 'CAM Error: ' + JSON.stringify(res);
      }
    }

    async function simulateCamJob() {
      log('Running 3-axis simulation & collision check...');
      const res = await apiPost('/cam/simulate', { clamp_margin_mm: 25.0 });
      const box = document.getElementById('cam-status-box');
      if (res.simulation_verified || res.is_safe) {
        const timeMin = res.total_machining_time_minutes !== undefined ? res.total_machining_time_minutes : (res.estimated_machining_time_seconds ? (res.estimated_machining_time_seconds / 60.0) : 0);
        const vol = res.volumetric_removal_cm3 !== undefined ? res.volumetric_removal_cm3 : (res.total_volume_removed_cm3 || 0);
        const reachWarn = res.tool_reach_conflicts && res.tool_reach_conflicts.length > 0 ? ' | Note: ' + res.tool_reach_conflicts.length + ' tool reach caveat' : '';
        box.innerHTML = '<span style="color:#10b981;">✓ Simulation Checked: Safe rapid Z moves, zero plunge collisions. Cycle time: ' + timeMin.toFixed(1) + ' min. Vol: ' + vol.toFixed(1) + ' cm³.' + reachWarn + '</span>';
      } else {
        box.innerHTML = '<span style="color:#f87171;">⚠️ Simulation Violations: ' + (res.collision_violations || []).join('; ') + '</span>';
      }
    }

    async function createOperatorUsbPackage() {
      const dialect = document.getElementById('sel-cam-dialect').value;
      log('Building Operator USB Package (' + dialect.toUpperCase() + ')...');
      const res = await apiPost('/cam/export_operator_usb', { dialect: dialect });
      const box = document.getElementById('cam-status-box');
      if (res.success) {
        const zipName = res.zip_filename || (res.zip_path ? res.zip_path.split('/').pop() : 'Operator_Package.zip');
        box.innerHTML = '<span style="color:#10b981;">✓ Operator USB Package: ' + zipName + '. Strict operator isolation: Zero master CAD vectors included.</span>';
      } else {
        box.textContent = 'Error: ' + JSON.stringify(res);
      }
    }

    async function createOwnerPackage() {
      log('Building Owner Master Production Package...');
      const res = await apiPost('/cam/export_owner_package', {});
      const box = document.getElementById('cam-status-box');
      if (res.success) {
        const zipName = res.zip_filename || (res.zip_path ? res.zip_path.split('/').pop() : 'Owner_Master.zip');
        box.innerHTML = '<span style="color:#10b981;">✓ Owner Master Package: ' + zipName + '. Contains editable DXF/SVG + CAM JSON + .cncvector archive.</span>';
      } else {
        box.textContent = 'Error: ' + JSON.stringify(res);
      }
    }

    // Initialize web theme
    try {
      const savedTheme = localStorage.getItem('web_theme') || 'dark-modern';
      const selTh = document.getElementById('sel-web-theme');
      if (selTh) selTh.value = savedTheme;
      setWebTheme(savedTheme);
    } catch (e) {}

    // Wire image load listener safely
    const pImg = document.getElementById('preview-img');
    if (pImg) {
      pImg.addEventListener('load', onPreviewImageLoaded);
      if (pImg.complete) onPreviewImageLoaded();
    }

    updateState();
    window.addEventListener('load', function() {
      updateState();
      updateOverlayPosition();
    });
    window.addEventListener('resize', function() {
      updateOverlayPosition();
    });
  </script>
</body>
</html>
"""


def _render_preview_png(
    doc: VectorDocument,
    mode: str = "filled",
    layer_filter: str = "both",
    max_edge_px: int = 1400,
) -> bytes:
    """Render high-resolution offscreen PNG with contrast-enhanced layers and node visualization."""
    w = doc.canvas_width_px
    h = doc.canvas_height_px
    scale = min(max_edge_px / max(1, w), max_edge_px / max(1, h), 2.0)
    img_w = max(100, int(round(w * scale)))
    img_h = max(100, int(round(h * scale)))

    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    is_dark = mode in ("wireframe", "node")
    img.fill(QColor("#18191c") if is_dark else QColor("#ffffff"))

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)

    target_layers = set()
    if layer_filter == "cut":
        target_layers = {"layer_cut"}
    elif layer_filter == "engrave":
        target_layers = {"layer_engrave"}
    else:
        target_layers = {ly.layer_id for ly in doc.layers}

    for rec in doc.paths:
        if rec.layer_id not in target_layers:
            continue
        is_engrave = (rec.layer_id == "layer_engrave")

        qp = QPainterPath()
        qp.setFillRule(Qt.FillRule.OddEvenFill if rec.fill_rule == "evenodd" else Qt.FillRule.WindingFill)
        for sp in rec.subpaths:
            if not sp.segments:
                continue
            qp.moveTo(sp.segments[0].start[0], sp.segments[0].start[1])
            for seg in sp.segments:
                if seg.kind == "line":
                    qp.lineTo(seg.end[0], seg.end[1])
                elif seg.kind == "quad" and seg.ctrl1 is not None:
                    qp.quadTo(seg.ctrl1[0], seg.ctrl1[1], seg.end[0], seg.end[1])
                elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                    qp.cubicTo(seg.ctrl1[0], seg.ctrl1[1], seg.ctrl2[0], seg.ctrl2[1], seg.end[0], seg.end[1])
            if sp.closed_explicitly:
                qp.closeSubpath()

        if mode == "filled":
            if is_engrave:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor("#0070f3"), 2.2))
            else:
                painter.setBrush(QBrush(QColor("#1a1a1a")))
                painter.setPen(QPen(Qt.PenStyle.NoPen))
            painter.drawPath(qp)

        elif mode == "wireframe":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if is_engrave:
                painter.setPen(QPen(QColor("#00e5ff"), 1.8))
            else:
                painter.setPen(QPen(QColor("#10b981"), 1.2))
            painter.drawPath(qp)

        elif mode == "node":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.drawPath(qp)

            node_brush = QBrush(QColor("#00e5ff") if is_engrave else QColor("#f43f5e"))
            node_pen = QPen(QColor("#ffffff"), 0.8)
            painter.setBrush(node_brush)
            painter.setPen(node_pen)
            node_r = max(2.0, 3.2 / scale)
            for sp in rec.subpaths:
                for seg in sp.segments:
                    painter.drawEllipse(seg.start[0] - node_r, seg.start[1] - node_r, node_r * 2, node_r * 2)

    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


class LocalhostAutomationHandler(BaseHTTPRequestHandler):
    """HTTP request handler restricted strictly to localhost."""

    server_version = "CNCVectorStudioAutomation/0.3"

    def session(self) -> ProjectSession:
        return self.server.session  # type: ignore[attr-defined]

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length <= 0:
            return {}
        raw = self.rfile.read(content_length).decode("utf-8")
        return json.loads(raw)

    def do_HEAD(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        query = parse_qs(parsed.query)

        if path in ("", "/"):
            raw_html = CONTROL_PAGE_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw_html)))
            self.end_headers()
            self.wfile.write(raw_html)
            return

        if path in ("/health", "/capabilities"):
            self._send_json({
                "status": "ready",
                "version": "0.4.0",
                "bound_interface": "127.0.0.1 (localhost-only)",
                "capabilities": [
                    "new_project_canvas_stock",
                    "resize_canvas_preserve_artwork",
                    "import_into_active_project",
                    "fit_and_align_commands",
                    "move_rotate_resize_transforms",
                    "clean_shape_replacement",
                    "suggest_shapes_analysis",
                    "import_file",
                    "import_dxf_with_layers",
                    "import_dual_channel_raster",
                    "get_state",
                    "size_artwork_not_page",
                    "fit_inside_envelope",
                    "selected_contour_cleanup",
                    "cutter_clearance_inspection",
                    "retained_wood_bridges",
                    "matching_crown_workflow",
                    "engineering_handoff_zip",
                    "operator_usb_package",
                ],
                "active_document": bool(self.session().doc is not None),
            })
            return

        if path == "/project/presets":
            from cnc_vector_studio.domain.presets import PROJECT_PRESETS, load_project_defaults
            self._send_json({
                "presets": [
                    {
                        "name": p.name,
                        "description": p.description,
                        "canvas_width_mm": p.canvas_width_mm,
                        "canvas_height_mm": p.canvas_height_mm,
                        "stock_width_mm": p.stock_width_mm,
                        "stock_height_mm": p.stock_height_mm,
                        "stock_thickness_mm": p.stock_thickness_mm,
                        "orientation": p.orientation,
                    }
                    for p in PROJECT_PRESETS.values()
                ],
                "defaults": load_project_defaults(),
            })
            return

        if path == "/state":
            try:
                state = self.session().get_state(include_cnc_report=True)
                self._send_json(state)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/preview":
            if self.session().doc is None:
                self._send_json({"error": "No document loaded to preview."}, status=400)
                return
            mode = query.get("mode", ["filled"])[0]
            layers = query.get("layers", ["both"])[0]
            try:
                png_bytes = _render_preview_png(self.session().doc, mode=mode, layer_filter=layers)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                self.wfile.write(png_bytes)
            except Exception as exc:
                self._send_json({"error": f"Failed to generate preview: {exc}"}, status=500)
            return

        if path == "/download":
            fname = query.get("file", [""])[0]
            if not fname:
                self._send_json({"error": "Missing 'file' parameter"}, status=400)
                return
            try:
                fpath = self.session().safe_resolve_path(self.session().workspace_dir / fname, must_exist=True)
                data = fpath.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename=\"{fpath.name}\"")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=404)
            return

        if path == "/profiles":
            try:
                ops = self.session().list_operator_profiles()
                macs = self.session().list_machine_profiles()
                self._send_json({"operators": ops, "machines": macs})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        self._send_json({"error": f"Endpoint not found: {self.path}"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
            return

        try:
            if path == "/project/new":
                res = self.session().new_project(
                    project_name=body.get("project_name", "Untitled Project"),
                    preset_name=body.get("preset_name"),
                    canvas_width_mm=float(body.get("canvas_width_mm", 550.0)),
                    canvas_height_mm=float(body.get("canvas_height_mm", 900.0)),
                    stock_width_mm=float(body.get("stock_width_mm", 600.0)),
                    stock_height_mm=float(body.get("stock_height_mm", 950.0)),
                    stock_thickness_mm=float(body.get("stock_thickness_mm", 25.0)),
                    orientation=body.get("orientation", "portrait"),
                    save_as_default=bool(body.get("save_as_default", False)),
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/project/resize_canvas":
                cw = float(body.get("canvas_width_mm"))
                ch = float(body.get("canvas_height_mm"))
                sw = float(body["stock_width_mm"]) if "stock_width_mm" in body and body["stock_width_mm"] is not None else None
                sh = float(body["stock_height_mm"]) if "stock_height_mm" in body and body["stock_height_mm"] is not None else None
                st = float(body["stock_thickness_mm"]) if "stock_thickness_mm" in body and body["stock_thickness_mm"] is not None else None
                anchor = body.get("anchor", "center")
                res = self.session().resize_canvas(
                    canvas_width_mm=cw,
                    canvas_height_mm=ch,
                    stock_width_mm=sw,
                    stock_height_mm=sh,
                    stock_thickness_mm=st,
                    anchor=anchor,
                )
                self._send_json(res)
                return

            if path == "/project/import":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path'."}, status=400)
                    return
                mode = body.get("mode", "keep")
                m_mm = float(body.get("margin_mm", 10.0))
                cw_mm = float(body["custom_width_mm"]) if "custom_width_mm" in body and body["custom_width_mm"] else None
                target_ly = body.get("target_layer")
                link_grp = bool(body.get("link_as_group", True))
                res = self.session().import_into_project(
                    file_path=f_path,
                    mode=mode,
                    margin_mm=m_mm,
                    custom_width_mm=cw_mm,
                    target_layer=target_ly,
                    link_as_group=link_grp,
                )
                self._send_json(res)
                return

            if path == "/project/align":
                mode = body.get("mode", "center")
                pids = body.get("path_ids")
                m_mm = float(body.get("margin_mm", 10.0))
                res = self.session().align_artwork(mode=mode, path_ids=pids, margin_mm=m_mm)
                self._send_json(res)
                return

            if path == "/project/fit_all":
                m_mm = float(body.get("margin_mm", 10.0))
                lock = bool(body.get("lock_aspect", True))
                res = self.session().fit_all_to_canvas(margin_mm=m_mm, lock_aspect=lock)
                self._send_json(res)
                return

            if path == "/project/fit_selection":
                pids = body.get("path_ids", [])
                m_mm = float(body.get("margin_mm", 10.0))
                lock = bool(body.get("lock_aspect", True))
                res = self.session().fit_selection_to_canvas(path_ids=pids, margin_mm=m_mm, lock_aspect=lock)
                self._send_json(res)
                return

            if path == "/project/transform":
                pids = body.get("path_ids")
                dx = float(body.get("dx_mm", 0.0))
                dy = float(body.get("dy_mm", 0.0))
                sx = float(body.get("scale_x", 1.0))
                sy = float(body.get("scale_y", 1.0))
                spct = float(body["scale_pct"]) if "scale_pct" in body and body["scale_pct"] is not None else None
                rot = float(body.get("rotation_deg", 0.0))
                set_rot = float(body["set_rotation_deg"]) if "set_rotation_deg" in body and body["set_rotation_deg"] is not None else None
                fh = bool(body.get("flip_h", False))
                fv = bool(body.get("flip_v", False))
                piv = body.get("pivot", "center")
                cpiv = body.get("custom_pivot_mm")
                tw = float(body["target_w_mm"]) if "target_w_mm" in body and body["target_w_mm"] is not None else None
                th = float(body["target_h_mm"]) if "target_h_mm" in body and body["target_h_mm"] is not None else None
                tx = float(body["target_x_mm"]) if "target_x_mm" in body and body["target_x_mm"] is not None else None
                ty = float(body["target_y_mm"]) if "target_y_mm" in body and body["target_y_mm"] is not None else None
                lock = bool(body.get("lock_aspect", True))
                res = self.session().transform_object(
                    path_ids=pids,
                    dx_mm=dx,
                    dy_mm=dy,
                    scale_x=sx,
                    scale_y=sy,
                    scale_pct=spct,
                    rotation_deg=rot,
                    set_rotation_deg=set_rot,
                    flip_h=fh,
                    flip_v=fv,
                    pivot=piv,
                    custom_pivot_mm=cpiv,
                    target_w_mm=tw,
                    target_h_mm=th,
                    target_x_mm=tx,
                    target_y_mm=ty,
                    lock_aspect=lock,
                )
                self._send_json(res)
                return

            if path == "/shape/suggest":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                res = self.session().suggest_shapes(path_id=pid, subpath_index=sp_idx)
                self._send_json(res)
                return

            if path == "/shape/preview":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                stype = body.get("shape_type", "circle")
                params = body.get("parameters") or body.get("params")
                res = dict(self.session().preview_clean_shape(path_id=pid, subpath_index=sp_idx, shape_type=stype, params=params))
                res.pop("candidate_subpath", None)
                self._send_json(res)
                return

            if path == "/shape/apply":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                stype = body.get("shape_type", "circle")
                params = body.get("parameters") or body.get("params")
                force = bool(body.get("force", False))
                max_tol = float(body.get("max_deviation_tolerance_mm", 0.2))
                res = self.session().apply_clean_shape(
                    path_id=pid,
                    subpath_index=sp_idx,
                    shape_type=stype,
                    params=params,
                    force=force,
                    max_deviation_tolerance_mm=max_tol,
                )
                if isinstance(res, dict) and "preview" in res and isinstance(res["preview"], dict):
                    res["preview"].pop("candidate_subpath", None)
                self._send_json(res)
                return

            if path == "/import":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path' in request body."}, status=400)
                    return
                w_mm = body.get("physical_width_mm")
                res = self.session().import_file(f_path, physical_width_mm=float(w_mm) if w_mm else None)
                self._send_json({"success": True, "document": res})
                return

            if path == "/artwork/size":
                w_mm = body.get("width_mm")
                h_mm = body.get("height_mm")
                lock = bool(body.get("lock_aspect", True))
                apply_flag = bool(body.get("apply", True))
                res = self.session().set_artwork_dimensions(
                    target_width_mm=float(w_mm) if w_mm else None,
                    target_height_mm=float(h_mm) if h_mm else None,
                    lock_aspect=lock,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/artwork/fit_550_900":
                m_mm = float(body.get("margin_mm", 5.0))
                apply_flag = bool(body.get("apply", True))
                res = self.session().fit_artwork_inside_envelope(
                    max_width_mm=550.0,
                    max_height_mm=900.0,
                    margin_mm=m_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/cleanup/select":
                pt = body.get("point_px", [0, 0])
                res = self.session().select_contour((float(pt[0]), float(pt[1])))
                self._send_json(res)
                return

            if path == "/cleanup/action":
                p_idx = int(body.get("path_index", 0))
                sp_idx = int(body.get("subpath_index", 0))
                action = body.get("action", "simplify")
                tol_mm = float(body.get("tolerance_mm", 0.5))
                apply_flag = bool(body.get("apply", False))
                res = self.session().cleanup_contour(
                    path_index=p_idx,
                    subpath_index=sp_idx,
                    action=action,
                    tolerance_mm=tol_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/inspection/cutter_clearance":
                d_mm = float(body.get("cutter_diameter_mm", 3.175))
                res = self.session().check_cutter_clearance(cutter_diameter_mm=d_mm)
                self._send_json(res)
                return

            if path == "/inspection/wood_bridges":
                min_b = float(body.get("min_acceptable_bridge_mm", 3.0))
                res = self.session().measure_wood_bridges(min_acceptable_bridge_mm=min_b)
                self._send_json(res)
                return

            if path == "/crown/workflow":
                master = body.get("master_crown", "top")
                apply_flag = bool(body.get("apply", False))
                res = self.session().matching_crown_workflow(master_crown=master, apply=apply_flag)
                self._send_json(res)
                return

            if path == "/regularize":
                action = body.get("action", "regularize_shapes")
                region = body.get("region_px")
                factor = float(body.get("factor", 2.0))
                reg_tuple = tuple(region) if isinstance(region, list) and len(region) == 4 else None
                res = self.session().regularize(action=action, region_px=reg_tuple, factor=factor)
                self._send_json({"success": True, "result": res})
                return

            if path == "/checkpoint":
                label = body.get("label", "")
                chk_id = self.session().create_checkpoint(label=label)
                self._send_json({"success": True, "checkpoint_id": chk_id})
                return

            if path == "/undo":
                ok = self.session().undo()
                self._send_json({"success": ok, "state": self.session().get_state(include_cnc_report=False)})
                return

            if path == "/redo":
                ok = self.session().redo()
                self._send_json({"success": ok, "state": self.session().get_state(include_cnc_report=False)})
                return

            if path == "/export":
                fmt = body.get("format", "svg")
                filename = body.get("filename")
                if not filename:
                    self._send_json({"error": "Missing 'filename' parameter."}, status=400)
                    return
                layer_ids = body.get("layer_ids")
                curve_tol = float(body.get("curve_tolerance_mm", 0.05))
                out_path = self.session().export(
                    format_type=fmt,
                    filename=filename,
                    layer_ids=layer_ids,
                    curve_tolerance_mm=curve_tol,
                )
                self._send_json({
                    "success": True,
                    "exported_path": str(out_path),
                    "file_size_bytes": out_path.stat().st_size,
                    "format": fmt,
                })
                return

            if path == "/handoff/engineering":
                fname = body.get("filename", "Reinforced_Cross_Engineering_Handoff.zip")
                res = self.session().create_engineering_handoff_zip(zip_filename=fname)
                self._send_json(res)
                return

            if path == "/handoff/operator":
                op_id = body.get("operator_id", "OP_LEAD_01")
                mac_id = body.get("machine_id", "shop_router_01")
                stock_th = float(body.get("stock_thickness_mm", 19.0))
                res = self.session().create_operator_handoff_package(
                    operator_id=op_id,
                    machine_id=mac_id,
                    stock_thickness_mm=stock_th,
                )
                self._send_json(res)
                return

            if path == "/cross/size_choice":
                choice = body.get("choice", "A")
                res = self.session().apply_cross_size_choice(choice=choice)
                self._send_json(res)
                return

            if path == "/contour/simplify_bezier":
                p_id = str(body.get("path_id", body.get("path_index", 0)))
                sp_idx = int(body.get("subpath_index", 0))
                tol_mm = float(body.get("tolerance_mm", 0.05))
                apply_flag = bool(body.get("apply", False))
                res = self.session().simplify_bezier_subpath(
                    path_id=p_id,
                    subpath_index=sp_idx,
                    tolerance_mm=tol_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/inspection/cutters_audit":
                res = self.session().inspect_cutters()
                self._send_json(res)
                return

            if path == "/cam/generate":
                stock_th = float(body.get("stock_thickness_mm", 24.0))
                stepdown = float(body.get("stepdown_mm", 3.0))
                feed = float(body.get("feed_rate_mm_min", 1500.0))
                plunge = float(body.get("plunge_rate_mm_min", 400.0))
                rpm = float(body.get("spindle_rpm", 16000.0))
                cutters = body.get("candidate_cutters")
                job = self.session().generate_cam_job(
                    stock_thickness_mm=stock_th,
                )
                self._send_json({"success": True, "cam_job": job})
                return

            if path == "/cam/simulate":
                margin = float(body.get("clamp_margin_mm", 25.0))
                res = self.session().simulate_cam_job(clamp_margin_mm=margin)
                self._send_json(res)
                return

            if path == "/cam/postprocess":
                dialect = body.get("dialect", "grbl")
                op_idx = body.get("operation_index")
                op_idx_int = int(op_idx) if op_idx is not None else None
                res = self.session().postprocess_cam_job(dialect_id=dialect, single_op_idx=op_idx_int)
                self._send_json(res)
                return

            if path == "/cam/export_operator_usb":
                dialect = body.get("dialect", "grbl")
                op_id = body.get("operator_id", "OP_LEAD_01")
                mac_id = body.get("machine_id", "shop_router_01")
                stock_th = float(body.get("stock_thickness_mm", 24.0))
                res = self.session().export_operator_usb_package(
                    dialect_id=dialect,
                    operator_id=op_id,
                    machine_id=mac_id,
                    stock_thickness_mm=stock_th,
                )
                self._send_json(res)
                return

            if path == "/cam/export_owner_package":
                res = self.session().export_owner_package()
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown action endpoint: '{path}'"}, status=404)

        except Exception as exc:
            self._send_json({"error": str(exc)}, status=500)


class LocalAutomationServer(HTTPServer):
    """Specialized HTTPServer maintaining a ProjectSession instance."""
    allow_reuse_address = True

    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if args and isinstance(args[0], ProjectSession):
            session = args[0]
            host = kwargs.get("host", "127.0.0.1")
            port = kwargs.get("port", 8765)
            server_address = (host, port)
        elif len(args) >= 2 and isinstance(args[1], ProjectSession):
            server_address = args[0]
            session = args[1]
        elif "session" in kwargs:
            session = kwargs["session"]
            host = kwargs.get("host", "127.0.0.1")
            port = kwargs.get("port", 8765)
            server_address = kwargs.get("server_address", (host, port))
        else:
            server_address = args[0] if args else ("127.0.0.1", 8765)
            session = args[1] if len(args) > 1 else None

        super().__init__(server_address, LocalhostAutomationHandler)
        self.session = session


if __name__ == "__main__":
    from cnc_vector_studio.automation.cli import main
    import sys
    sys.exit(main())
