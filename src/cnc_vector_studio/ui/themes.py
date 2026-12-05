"""Theme definitions and switcher for CNC Vector Studio (PySide6 & Web).

Provides three professional UI themes:
- dark_modern: Polished slate dark theme with high contrast and cyan/emerald accents
- light_cad: Clean architectural drafting theme (light background, crisp dark text)
- blueprint: Classic engineering blueprint (deep navy, electric cyan, safety amber)
"""

from __future__ import annotations

import struct
import tempfile
import zlib
from pathlib import Path


def _ensure_chevron_png(hex_color: str, filename: str) -> str:
    """Write a crisp 16x16 PNG downward chevron icon using stdlib so QSS url() renders in both Python and .app."""
    icon_dir = Path(tempfile.gettempdir()) / "cnc_vector_studio_ui_icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    out_path = icon_dir / filename
    if out_path.exists() and out_path.stat().st_size > 40:
        return out_path.as_posix()

    c = hex_color.lstrip("#")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    w, h = 16, 16
    raw_rows = bytearray()
    # Draw crisp filled V-chevron from y=5..11
    for y in range(h):
        raw_rows.append(0)  # PNG filter type 0
        for x in range(w):
            inside = False
            if 5 <= y <= 11:
                half_span = 11 - y  # y=5 -> 6px each side; y=11 -> tip at x=7..8
                if (7 - half_span) <= x <= (8 + half_span) and abs(x - 7.5) >= max(0.0, half_span - 2.2):
                    inside = True
                elif y >= 9 and abs(x - 7.5) <= (11.5 - y):
                    inside = True
            if inside:
                raw_rows.extend((r, g, b, 235))
            else:
                raw_rows.extend((0, 0, 0, 0))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), 9))
        + _chunk(b"IEND", b"")
    )
    out_path.write_bytes(png_bytes)
    return out_path.as_posix()

THEMES = {
    "dark_modern": {
        "name": "Dark Slate (Modern)",
        "bg_main": "#0f172a",
        "bg_panel": "#1e293b",
        "bg_card": "#182234",
        "border": "#334155",
        "border_focus": "#38bdf8",
        "text_primary": "#f8fafc",
        "text_secondary": "#94a3b8",
        "accent_primary": "#0284c7",
        "accent_success": "#10b981",
        "accent_warning": "#f59e0b",
        "accent_danger": "#ef4444",
        "canvas_sheet": "#f8fafc",
        "canvas_border": "#d97706",
        "cut_color": "#dc2626",
        "engrave_color": "#0284c7",
    },
    "light_cad": {
        "name": "Clean Light CAD (Architectural)",
        "bg_main": "#edf1f5",
        "bg_panel": "#ffffff",
        "bg_card": "#f7f9fb",
        "border": "#d8e0e8",
        "border_focus": "#2563eb",
        "text_primary": "#172334",
        "text_secondary": "#62748a",
        "accent_primary": "#1459d9",
        "accent_success": "#059669",
        "accent_warning": "#d97706",
        "accent_danger": "#dc2626",
        "canvas_sheet": "#ffffff",
        "canvas_border": "#2563eb",
        "cut_color": "#dc2626",
        "engrave_color": "#2563eb",
    },
    "blueprint": {
        "name": "Engineering Blueprint",
        "bg_main": "#081325",
        "bg_panel": "#0e203c",
        "bg_card": "#132b4f",
        "border": "#1d406d",
        "border_focus": "#38bdf8",
        "text_primary": "#e0f2fe",
        "text_secondary": "#7dd3fc",
        "accent_primary": "#0284c7",
        "accent_success": "#34d399",
        "accent_warning": "#fbbf24",
        "accent_danger": "#f87171",
        "canvas_sheet": "#0a192f",
        "canvas_border": "#38bdf8",
        "cut_color": "#f87171",
        "engrave_color": "#38bdf8",
    },
}


def generate_qss(theme_id: str = "light_cad") -> str:
    """Generate PySide6 QSS stylesheet for the given theme id."""
    t = THEMES.get(theme_id, THEMES["light_cad"])
    is_light = theme_id == "light_cad"
    btn_bg = "#ffffff" if is_light else "#24334a" if theme_id == "blueprint" else "#27354a"
    btn_hover = "#e2e8f0" if is_light else "#334766" if theme_id == "blueprint" else "#33445e"

    # Theme Toggle Button prominent styling
    toggle_bg = "#0f172a" if is_light else "#f8fafc"
    toggle_text = "#f8fafc" if is_light else "#0f172a"
    toggle_border = "#0284c7" if is_light else "#f59e0b"

    arrow_norm = _ensure_chevron_png(
        "#334155" if is_light else "#cbd5e1",
        f"chevron_{'light' if is_light else 'dark'}.png",
    )
    arrow_hover = _ensure_chevron_png("#0284c7", "chevron_hover.png")

    return f"""
QMainWindow, QWidget#centralWidget {{
    background-color: {t["bg_main"]};
    color: {t["text_primary"]};
    font-family: "Helvetica Neue";
    font-size: 13px;
}}

/* Main Top Toolbar */
QFrame#main_toolbar_frame, QFrame#header_bar {{
    background-color: {t["bg_panel"]};
    border-bottom: 1px solid {t["border"]};
    min-height: 40px;
    padding: 2px 10px;
}}

/* Contextual Bar Above Canvas */
QFrame#compact_context_bar, QFrame#ribbon_bar {{
    background-color: {t["bg_card"]};
    border-bottom: 1px solid {t["border"]};
    min-height: 34px;
    padding: 3px 8px;
}}

/* Compatibility containers */
QFrame#quick_layer_bar {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 4px;
    padding: 2px 6px;
}}
QFrame#banner_widget {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 4px;
    padding: 4px 8px;
}}

/* Empty State Card */
QFrame#empty_state_card {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
    padding: 28px;
}}

QGroupBox {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    margin-top: 14px;
    padding-top: 12px;
    font-weight: 600;
    font-size: 12px;
    color: {t["text_primary"]};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 8px;
    padding: 0 4px;
    color: {t["border_focus"]};
}}

QPushButton {{
    background-color: {btn_bg};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    border-radius: 4px;
    padding: 4px 10px;
    font-size: 12px;
    min-height: 24px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {btn_hover};
    border-color: {t["border_focus"]};
    color: {t["text_primary"]};
}}
QPushButton:pressed {{
    background-color: {t["bg_card"]};
    border-color: {t["border_focus"]};
}}
QPushButton:checked {{
    background-color: {t["accent_primary"]};
    border-color: {t["border_focus"]};
    color: #ffffff;
    font-weight: bold;
}}
QPushButton:disabled {{
    background-color: {t["bg_main"]};
    color: {t["text_secondary"]};
    border-color: {t["border"]};
}}

/* High-Visibility Theme Toggle Button */
QPushButton#btn_theme_toggle {{
    background-color: {toggle_bg};
    color: {toggle_text};
    border: 1px solid {toggle_border};
    border-radius: 4px;
    font-weight: bold;
    font-size: 11px;
    padding: 3px 8px;
    min-height: 22px;
}}
QPushButton#btn_theme_toggle:hover {{
    background-color: {t["border_focus"]};
    color: #ffffff;
    border-color: {t["border_focus"]};
}}

/* Quick Layer Filter Buttons */
QPushButton#btn_layer_both {{
    font-weight: bold;
}}
QPushButton#btn_layer_both:checked {{
    background-color: {t["accent_primary"]};
    color: #ffffff;
    border-color: {t["border_focus"]};
}}

QPushButton#btn_layer_cut {{
    color: #dc2626;
    border: 1px solid #dc2626;
    font-weight: bold;
}}
QPushButton#btn_layer_cut:checked {{
    background-color: #dc2626;
    color: #ffffff;
    border-color: #b91c1c;
}}

QPushButton#btn_layer_engrave {{
    color: #0284c7;
    border: 1px solid #0284c7;
    font-weight: bold;
}}
QPushButton#btn_layer_engrave:checked {{
    background-color: #0284c7;
    color: #ffffff;
    border-color: #0369a1;
}}

/* Layer Manager Action Buttons */
QPushButton#btn_add_layer {{
    background-color: {t["accent_success"]};
    border: 1px solid {t["accent_success"]};
    color: #ffffff;
    font-weight: bold;
    min-height: 26px;
}}
QPushButton#btn_add_layer:hover {{
    background-color: #047857;
    color: #ffffff;
}}

QPushButton#btn_assign_layer {{
    background-color: {t["accent_primary"]};
    border: 1px solid {t["accent_primary"]};
    color: #ffffff;
    font-weight: bold;
    min-height: 26px;
}}
QPushButton#btn_assign_layer:hover {{
    background-color: #1d4ed8;
    color: #ffffff;
}}

/* Primary Colored Buttons */
QPushButton#btn_trace {{
    background-color: {t["accent_success"]};
    border: 1px solid {t["accent_success"]};
    color: #ffffff;
    font-weight: bold;
}}
QPushButton#btn_fit_canvas {{
    background-color: {t["accent_warning"]};
    border: 1px solid {t["accent_warning"]};
    color: #ffffff;
    font-weight: bold;
}}
QPushButton#btn_new_proj {{
    background-color: {t["bg_card"]};
    border: 1.5px solid {t["accent_primary"]};
    color: {t["accent_primary"]};
    font-weight: bold;
    padding: 3px 8px;
}}
QPushButton#btn_import_into {{
    background-color: {t["bg_card"]};
    border: 1.5px solid {t["accent_primary"]};
    color: {t["accent_primary"]};
    font-weight: bold;
    padding: 3px 8px;
}}
QPushButton#btn_open_web {{
    background-color: {t["bg_card"]};
    border: 1px solid {t["border_focus"]};
    color: {t["border_focus"]};
    font-weight: bold;
}}
QPushButton#btn_reload {{
    background-color: {t["bg_card"]};
    border: 1px solid {t["border"]};
    color: {t["text_primary"]};
    font-weight: bold;
    padding: 3px 8px;
}}
QPushButton#btn_export_more {{
    background-color: {t["accent_primary"]};
    border: 1px solid {t["border_focus"]};
    color: #ffffff;
    font-weight: bold;
}}
QPushButton#btn_suggest_shape {{
    background-color: {t["accent_primary"]};
    border: 1px solid {t["border_focus"]};
    color: #ffffff;
    font-weight: bold;
}}
QPushButton#btn_edit_mode:checked {{
    background-color: {t["accent_success"]};
    border: 1px solid {t["accent_success"]};
    color: #ffffff;
}}

/* Form Inputs */
QSpinBox, QDoubleSpinBox, QComboBox, QLineEdit, QTextEdit {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    border-radius: 4px;
    padding: 3px 6px;
    min-height: 22px;
}}
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QLineEdit:focus, QTextEdit:focus {{
    border-color: {t["border_focus"]};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid {t["border"]};
    border-top-right-radius: 4px;
    border-bottom-right-radius: 4px;
    background-color: {t["bg_card"]};
}}
QComboBox::drop-down:hover {{
    background-color: {btn_hover};
}}
QComboBox::down-arrow {{
    image: url("{arrow_norm}");
    width: 12px;
    height: 12px;
}}
QComboBox::down-arrow:hover {{
    image: url("{arrow_hover}");
}}
QComboBox QAbstractItemView {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    selection-background-color: {t["accent_primary"]};
    selection-color: #ffffff;
    border: 1px solid {t["border"]};
}}

/* List Widget for Layers */
QListWidget {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    padding: 4px;
}}
QListWidget::item {{
    padding: 6px 8px;
    border-bottom: 1px solid {t["border"]};
    border-radius: 4px;
    margin-bottom: 2px;
    color: {t["text_primary"]};
    font-size: 11px;
}}
QListWidget::item:hover {{
    background-color: {btn_hover};
}}
QListWidget::item:selected {{
    background-color: {"#dbeafe" if is_light else "#1e3a5f"};
    color: {"#1e40af" if is_light else "#38bdf8"};
    font-weight: bold;
    border: 1px solid {t["border_focus"]};
}}

/* Checkboxes */
QCheckBox {{
    color: {t["text_primary"]};
    spacing: 6px;
    font-size: 11px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {t["border"]};
    border-radius: 3px;
    background: {t["bg_panel"]};
}}
QCheckBox::indicator:hover {{
    border-color: {t["border_focus"]};
}}
QCheckBox::indicator:checked {{
    background-color: {t["accent_primary"]};
    border-color: {t["border_focus"]};
}}

/* Tab Widgets */
QTabWidget::pane {{
    border: 1px solid {t["border"]};
    background-color: {t["bg_panel"]};
    border-radius: 6px;
    top: -1px;
}}
QTabBar::tab {{
    background-color: {t["bg_main"]};
    color: {t["text_secondary"]};
    border: 1px solid {t["border"]};
    border-bottom: none;
    padding: 4px 6px;
    margin-right: 2px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    font-weight: 600;
    font-size: 11px;
    min-width: 44px;
}}
QTabBar::tab:selected {{
    background-color: {t["bg_panel"]};
    color: {t["border_focus"]};
    border-top: 2px solid {t["border_focus"]};
    font-weight: bold;
}}
QTabBar::tab:hover:!selected {{
    background-color: {btn_hover};
    color: {t["text_primary"]};
}}

/* Popup Dropdown Menus */
QMenu {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 20px 6px 12px;
    border-radius: 4px;
    font-size: 11px;
}}
QMenu::item:selected {{
    background-color: {t["accent_primary"]};
    color: #ffffff;
}}
QMenu::separator {{
    height: 1px;
    background-color: {t["border"]};
    margin: 4px 6px;
}}

/* Sliders */
QSlider::groove:horizontal {{
    height: 4px;
    background: {t["border"]};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {t["accent_primary"]};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {t["border_focus"]};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}

/* ScrollBars */
QScrollBar:vertical {{
    background: {t["bg_main"]};
    width: 8px;
    margin: 0px;
}}
QScrollBar::handle:vertical {{
    background: {t["border"]};
    min-height: 20px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t["border_focus"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QStatusBar {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    border-top: 1px solid {t["border"]};
    font-size: 11px;
    min-height: 24px;
}}
QStatusBar QLabel {{
    color: {t["text_primary"]};
    font-size: 11px;
    padding: 0 4px;
}}
QLabel.status_tag {{
    background-color: {t["bg_card"]};
    color: {t["text_secondary"]};
    border: 1px solid {t["border"]};
    border-radius: 3px;
    padding: 1px 5px;
    font-weight: 500;
}}

/* Dock Widgets */
QDockWidget {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    titlebar-close-icon: none;
}}
QDockWidget::title {{
    background-color: {t["bg_card"]};
    color: {t["text_primary"]};
    font-weight: 600;
    font-size: 12px;
    padding: 6px 10px;
    border-bottom: 1px solid {t["border"]};
}}
QDialog#ai_connection_dialog {{
    background-color: {t["bg_panel"]};
    color: {t["text_primary"]};
}}

/* Tabified Dock Tabs & Resizable Dock Divider */
QMainWindow::separator {{
    background-color: {"#cbd5e1" if is_light else "#334155"};
    width: 7px;
    height: 7px;
}}
QMainWindow::separator:hover {{
    background-color: {t["border_focus"]};
}}

/* Splitters & Left-to-Right Resize Handles (Wide 9px Hit Zone) */
QSplitter::handle:horizontal {{
    background-color: {"#cbd5e1" if is_light else "#334155"};
    border-left: 2px solid {t["bg_main"]};
    border-right: 2px solid {t["bg_main"]};
    width: 9px;
    margin: 0px;
}}
QSplitter::handle:horizontal:hover {{
    background-color: {t["border_focus"]};
    border-left: 1px solid {t["bg_main"]};
    border-right: 1px solid {t["bg_main"]};
}}
QSplitter::handle:horizontal:pressed {{
    background-color: #0284c7;
}}
QSplitter::handle:vertical {{
    background-color: {t["border"]};
    height: 6px;
    margin: 1px 0px;
    border-radius: 2px;
}}
QSplitter::handle:vertical:hover {{
    background-color: {t["border_focus"]};
}}
QSplitter::handle:vertical:pressed {{
    background-color: #0284c7;
}}

/* Workspace hierarchy: quiet chrome, clear primary actions, canvas first. */
QFrame#main_toolbar_frame {{
    background-color: {t["bg_panel"]};
    min-height: 48px;
    padding: 0;
}}
QFrame#compact_context_bar {{
    background-color: {t["bg_card"]};
    min-height: 40px;
    padding: 4px 10px;
}}
QLabel#app_wordmark {{
    color: {t["text_primary"]};
    font-size: 15px;
    font-weight: 700;
}}
QLabel#toolbar_eyebrow {{
    color: {t["text_secondary"]};
    font-size: 10px;
    font-weight: 700;
    padding-left: 6px;
}}
QPushButton {{
    border-radius: 6px;
    padding: 5px 11px;
    min-height: 26px;
}}
QPushButton#btn_trace, QPushButton#btn_empty_import, QPushButton#btn_ai_send {{
    background-color: {t["accent_primary"]};
    border-color: {t["accent_primary"]};
    color: #ffffff;
    font-weight: 700;
}}
QPushButton#btn_trace:hover, QPushButton#btn_empty_import:hover, QPushButton#btn_ai_send:hover {{
    background-color: {t["border_focus"]};
    color: #ffffff;
}}
QPushButton#btn_gemini:checked, QPushButton#btn_toggle_sidebar:checked {{
    background-color: {"#eaf1ff" if is_light else t["bg_card"]};
    border-color: {t["border_focus"]};
    color: {t["border_focus"]};
}}
QPushButton#btn_gemini:!checked, QPushButton#btn_toggle_sidebar:!checked {{
    background-color: {btn_bg};
    border-color: {t["border"]};
    color: {t["text_primary"]};
}}
QPushButton#btn_layer_cut, QPushButton#btn_layer_engrave {{
    color: {t["text_primary"]};
    border-color: {t["border"]};
    font-weight: 500;
}}
QPushButton#btn_layer_cut:checked {{ background-color: {t["cut_color"]}; color: white; border-color: {t["cut_color"]}; }}
QPushButton#btn_layer_engrave:checked {{ background-color: {t["engrave_color"]}; color: white; border-color: {t["engrave_color"]}; }}
QFrame#empty_state_card {{
    border-radius: 14px;
    border-color: {t["border"]};
    padding: 0;
}}
QLabel#empty_state_title {{
    color: {t["text_primary"]};
    font-size: 21px;
    font-weight: 700;
}}
QLabel#empty_state_description {{
    color: {t["text_secondary"]};
    font-size: 12px;
}}
QFrame#ai_model_card, QFrame#ai_scope_card {{
    background-color: {t["bg_card"]};
    border: 1px solid {t["border"]};
    border-radius: 8px;
}}
QWidget#ai_sidebar_root, QScrollArea#ai_sidebar_scroll {{
    background-color: {t["bg_panel"]};
}}
QLabel#ai_field_label {{
    color: {t["text_secondary"]};
    font-size: 11px;
    font-weight: 600;
    min-width: 52px;
}}
QLabel#ai_model_details, QLabel#ai_catalogue_status {{
    color: {t["text_secondary"]};
    font-size: 10px;
}}
QLabel#ai_scope_title {{
    color: {t["text_primary"]};
    font-size: 11px;
    font-weight: 700;
}}
QTextEdit#ai_chat_log {{
    background-color: {t["bg_panel"]};
    border-radius: 8px;
    padding: 12px;
}}
QTextEdit#ai_message_input {{
    border-radius: 8px;
    padding: 8px;
}}
QToolButton {{
    background-color: {btn_bg};
    color: {t["text_primary"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    padding: 4px 8px;
}}
QToolButton:hover {{ background-color: {btn_hover}; }}
QDockWidget::title {{
    background-color: {t["bg_panel"]};
    padding: 10px 12px;
    font-size: 12px;
}}
QGroupBox {{
    border-radius: 8px;
    margin-top: 16px;
    padding-top: 14px;
}}
QGroupBox::title {{
    color: {t["text_primary"]};
    left: 10px;
    padding: 0 5px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#btn_toggle_3d {{
    font-weight: 700;
    border: 1.5px solid {t["accent_primary"]};
    color: {t["accent_primary"]};
}}
QPushButton#btn_toggle_3d:checked {{
    background-color: #0d9488;
    border-color: #0f766e;
    color: #ffffff;
}}
QFrame#cam_3d_toolbar {{
    background-color: {t["bg_panel"]};
    border-bottom: 1px solid {t["border"]};
    padding: 4px 10px;
}}
QLabel#inspector_help_text {{
    color: {t["text_secondary"]};
    font-size: 11px;
}}
"""

