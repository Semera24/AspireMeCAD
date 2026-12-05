# CNC Vector Studio

Offline desktop raster-to-vector preparation and geometric cleanup tool for CNC artwork, laser cutting, and engraving (macOS & Windows).

Designed specifically for prep workflows feeding into **Adobe Illustrator** (artistic refinement) and **Vectric Aspire** (CAM, V-Carve & toolpaths).

---

## 🚀 How to Run the App

### Option 1: Run via Terminal (Recommended for development)

Open Terminal and execute:

```bash
cd "/Users/yonassayfu/Documents/Project/PhotoSvg"
source .venv/bin/activate
python -m cnc_vector_studio.app
```

Or as a direct single command without activating the environment first:

```bash
/Users/yonassayfu/Documents/Project/PhotoSvg/.venv/bin/python -m cnc_vector_studio.app
```

You can also pass an image or SVG directly on launch:

```bash
/Users/yonassayfu/Documents/Project/PhotoSvg/.venv/bin/python -m cnc_vector_studio.app --open "/path/to/image_or_vector.svg"
```

---

### Option 2: Launch the Standalone macOS App Bundle

A standalone double-clickable macOS desktop application is already packaged and ready:

```bash
open "/Users/yonassayfu/Documents/Project/PhotoSvg/dist/CNC Vector Studio.app"
```

Or find it in Finder:
- 📁 **Application Bundle:** `/Users/yonassayfu/Documents/Project/PhotoSvg/dist/CNC Vector Studio.app`
- 💿 **Installer Disk Image (DMG):** `/Users/yonassayfu/Documents/Project/PhotoSvg/dist/CNC-Vector-Studio-macOS-arm64.dmg`

---

## 🖥️ Server & Execution Architecture: Where Does It Run?

### 1. What server does it run on?
**There is NO remote or local web server.**
CNC Vector Studio is a **100% native, offline desktop application** built with Python 3.12 and Qt6 (PySide6-Essentials).
- All image preprocessing (OpenCV, Pillow) runs locally on your computer's CPU.
- All vector tracing (VTracer Rust engine) runs locally in an isolated multiprocessing worker process.
- All geometric analysis, node regularization, path editing, and DXF/SVG generation execute directly on your machine.
- It does **not** bind to any local HTTP port (no `localhost:8080`, etc.), requires no internet connection for core functionality, and sends no background telemetry.

### 2. Optional AI Assistant (Gemini / GPT)
If you use the built-in **AI Assistant** sidebar:
- **Offline Mode:** If no API key is entered, it operates using the built-in offline knowledge engine (`app_knowledge.py`), providing instant answers about app tools and settings.
- **Online Mode:** When you supply a Google Gemini or OpenAI API key, requests are sent via secure HTTPS directly to:
  - Google Gemini: `https://generativelanguage.googleapis.com`
  - OpenAI GPT: `https://api.openai.com`
  Only the user query, geometry stats, and attached canvas snapshot are sent.

### 3. File & Directory Locations
- **Project Root:** `/Users/yonassayfu/Documents/Project/PhotoSvg`
- **Source Code:** `/Users/yonassayfu/Documents/Project/PhotoSvg/src/cnc_vector_studio/`
- **Virtual Environment:** `/Users/yonassayfu/Documents/Project/PhotoSvg/.venv/`
- **Build / Packaging Artifacts:** `/Users/yonassayfu/Documents/Project/PhotoSvg/dist/`
- **Documentation & Specs:** `/Users/yonassayfu/Documents/Project/PhotoSvg/docs/`
- **Exported Vector Files:** Stored wherever you choose to save (e.g., `/Users/yonassayfu/Desktop/Ethiopian Cross/Gemini/`).

---

## 🛠️ Comprehensive Feature & Tool Breakdown

CNC Vector Studio is organized into an intuitive top toolbar, node editing bar, interactive dual canvas view, and a tabbed right sidebar.

### 1. Top Action Bar

| Tool / Button | Shortcut | What It Does / Implementation Details |
| :--- | :--- | :--- |
| **Open Image** | — | Opens any local raster file (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tiff`). Original image bytes are never overwritten. |
| **Open SVG** | — | Imports an existing `.svg` file directly into the vector engine to inspect contours, edit nodes, clean geometry, and re-export. |
| **Open Project** | — | Opens a `.cncvector` portable ZIP bundle containing original images, tracing settings, layers, and edited paths. |
| **Save Project** | — | Saves your entire session (images, settings, manual edits, layer hierarchy) into a `.cncvector` file. |
| **Batch** | — | Opens the Batch Conversion Dialog to process whole folders of images to SVG/DXF with error isolation and progress reporting. |
| **Trace** | — | Runs image preprocessing and VTracer vectorization in a background multiprocessing worker. Keeps UI completely fluid. |
| **Cancel** | — | Safely aborts an active tracing job without freezing the app or losing previous results. |
| **Export SVG** | — | Exports a standard, clean SVG with explicit physical millimeter dimensions (`width="...mm"`, `height="...mm"`) and accurate `viewBox`. |
| **Export DXF** | — | Exports an AutoCAD R2010 DXF in millimeters with Y-up CAD coordinates, ideal for Vectric Aspire and CNC CAM software. |
| **More ▾** | — | Dropdown menu providing additional exports: **PNG Preview**, **Physical-Scale PDF**, and **Pure-PostScript EPS**. |
| **Reload App** | — | Hot-reloads the Python application in-place to quickly test code updates without manually re-opening Terminal. |

---

### 2. Node & Geometry Editing Bar

| Tool / Button | Shortcut | What It Does / Implementation Details |
| :--- | :--- | :--- |
| **Edit Nodes (E)** | `E` | Toggles interactive anchor node editing. Click any path to isolate its nodes, drag to select multiple nodes, or drag individual nodes to adjust. |
| **Delete** | `Del` / `⌫` | Deletes selected anchor nodes (re-connecting adjacent segments), or deletes the entire selected path if no nodes are active. |
| **Straighten** | — | Converts selected curved segments into a dead-straight line, eliminating unwanted bumps or hand-drawn wobble. |
| **Align H** | — | Snaps two or more selected nodes to the exact same horizontal coordinate ($Y$-axis alignment). |
| **Align V** | — | Snaps two or more selected nodes to the exact same vertical coordinate ($X$-axis alignment). |
| **Smooth** | — | Converts jagged or straight segments into smooth, continuous cubic Bézier curves. |
| **Circle** | — | Fits and replaces the selected contour with a mathematically perfect 4-node Bézier circle. |
| **Rect** | — | Fits and replaces the selected contour with a crisp, oriented 4-corner rectangle with minimal nodes. |
| **Simplify Slider** | — | Live slider ($0.2\text{ px} - 8.0\text{ px}$) using the Ramer-Douglas-Peucker algorithm. Drag to preview node reduction, release to commit. |
| **Undo / Redo** | `⌘Z` / `⇧⌘Z` | Complete undo/redo stack for all manual edits, node movements, and automated geometry operations. |
| **Revert** | — | Restores the unedited raw traced/imported vectors, discarding manual node adjustments. |

---

### 3. View & Canvas Navigation Bar

| Tool / Button | What It Does / Implementation Details |
| :--- | :--- |
| **Pin** | Click any coordinate on the vector canvas to place a crosshair pin; automatically extracts millimeter coordinates for inspection or AI queries. |
| **Select Region** | Drag a magenta bounding box across any section of the vector; restricts AI geometry cleanup and shape optimization strictly to contours inside that box. |
| **AI Assistant…** | Opens/closes the floating/docked AI Assistant panel. |
| **Fit to Canvas** | Centers and scales all vector contours neatly within the canvas boundaries. |
| **Regenerate Clean Layer** | Automatically rebuilds a perfected CNC layer from the reference, standardizing repetitive grids, circles, and polygons. |
| **View Workspace Combo** | Switches display between: <br>• **CNC Perfected** (clean layer active for export)<br>• **Original Reference** (untouched raw trace)<br>• **Compare Overlay** (both layers superimposed) |
| **Highlight Edits** | When checked, outlines newly perfected geometric shapes in green so you can instantly verify changes. |
| **Wireframe** | Toggles between filled vector shapes and hairline vector outlines to easily spot overlapping contours or double lines. |
| **Zoom Controls (`−`, `+`, `Fit View`)** | Smooth canvas zoom in, zoom out (`⌘+`, `⌘-`), or fit entire artwork to view (`⌘0`). |

---

### 4. Right Sidebar Panels

#### Tab 1: Trace & Prep
- **Preset Mode:** Choose from built-in profiles including *Ethiopian Cross — Clean*, *Fine Ornament*, *V-Carving*, *Profile / Pocket*, and *Color Illustration*.
- **Mode:** Switch between *B&W Line Art*, *Color Illustration*, and *Photo / Complex*.
- **Image Cleanup (Before Trace):**
  - *Black/White Cutoff (0–255):* Threshold level determining line thickness and dark/light separation.
  - *Remove Tiny Dots (px):* Connected-component filter removing dust specks and pixel noise before tracing.
  - *Brightness / Contrast / Midtone Balance (Gamma):* Fine-tunes image dynamics.
  - *Smooth Grain (Bilateral Filter):* Denoises paper grain while preserving sharp boundary edges.
  - *Edge Crispness (Unsharp Mask):* Sharpens fuzzy artwork prior to vectorization.
  - *Swap Black & White:* Inverts image for dark-background artwork.
- **Tracing Shape Quality:**
  - *Ignore Small Specks:* VTracer speckle filtering.
  - *Corner Sharpness (0–180°):* Preserves sharp 90° corners for geometric crosses and text.
  - *Curve Accuracy:* Detail level for Bézier curves (3 is optimal for CNC).
  - *Color Sensitivity:* Color quantization grouping tolerance for multi-color mode.

#### Tab 2: CNC & Clean
- **Physical Output Size:** Set explicit millimeter width (`width_mm`); height scales proportionally with canvas aspect ratio.
- **Vector Statistics:** Real-time display of path count, subpath contours, closed vs. open paths, segment count, and tracing speed.
- **CNC Geometry Report & Cleanup:**
  - *Min Feature Size (mm):* Configurable threshold to detect undersized cutouts that CNC bits cannot carve.
  - *Optimize Nodes (Preserve Shape):* Removes redundant collinear nodes and jitters without distorting artwork.
  - *Remove Exact Duplicates:* Eliminates double-cut vector lines that cause torch or spindle burns.
  - *Remove Tiny Paths:* Deletes contours smaller than the minimum feature size.
  - *Close Near-Open Contours:* Connects endpoints that are within $\le 2\text{ px}$ of closing.
  - *Simplify All Paths:* Batch-simplifies all contours across the entire document.

#### Tab 3: Layers & Compare
- **Before / After Visual Compare:** Opacity slider ($0\% - 100\%$) overlaying the original raster artwork underneath vector lines.
- **Vector Layers List:** Multi-layer management with checkboxes controlling layer visibility and export inclusion.

---

### 5. AI App Assistant Dock (Gemini / GPT)

- **Multimodal Visual Context:** Can capture and attach the active vector viewport or an external reference screenshot.
- **Geometry Context:** Automatically serializes selected path IDs, millimeter coordinates, bounding boxes, and node statistics to the prompt.
- **Direct App Controls:** The assistant can return structured actions (`regularize_shapes`, `coarsen_grids`, `simplify`, `close_open`, etc.) and adjust sidebar sliders automatically upon confirmation.
- **Offline Knowledge Base:** Provides built-in help and tool descriptions even when disconnected from the internet.

---

## 📦 File Formats Supported

| Type | Formats |
| :--- | :--- |
| **Raster Input** | PNG, JPEG, JPG, WebP, BMP, TIFF, GIF |
| **Vector Input** | SVG |
| **Project Files** | `.cncvector` (portable ZIP archive containing image, vector layers, and metadata) |
| **Vector Exports** | SVG (physical mm + viewBox), DXF (AutoCAD R2010 mm, Y-up), PDF (vector), EPS (PostScript), PNG (high-res raster preview) |

---

## 🔒 Security & Privacy

- Core application runs **100% locally**.
- No background telemetry, tracking, or automated cloud syncing.
- AI assistant is **strictly opt-in** and only connects to providers when the user explicitly triggers a message.
- Temporary files are stored in sandboxed OS temporary directories and cleaned up upon exit.
