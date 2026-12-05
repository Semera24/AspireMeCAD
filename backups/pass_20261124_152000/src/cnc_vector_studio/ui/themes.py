"""Theme definitions and switcher for CNC Vector Studio (PySide6 & Web).

Provides three professional UI themes:
- dark_modern: Polished slate dark theme with high contrast and cyan/emerald accents
- light_cad: Clean architectural drafting theme (light background, crisp dark text)
- blueprint: Classic engineering blueprint (deep navy, electric cyan, safety amber)
"""

from __future__ import annotations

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
        "bg_main": "#f1f5f9",
        "bg_panel": "#ffffff",
        "bg_card": "#f8fafc",
        "border": "#cbd5e1",
        "border_focus": "#0284c7",
        "text_primary": "#0f172a",
        "text_secondary": "#475569",
        "accent_primary": "#2563eb",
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

    return f"""
QMainWindow, QWidget#centralWidget {{
    background-color: {t["bg_main"]};
    color: {t["text_primary"]};
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    font-size: 12px;
}}

QFrame#header_bar {{
    background-color: {t["bg_panel"]};
    border-bottom: 2px solid {t["border"]};
    padding: 4px 8px;
}}
QFrame#ribbon_bar {{
    background-color: {t["bg_card"]};
    border-bottom: 1px solid {t["border"]};
    padding: 3px 8px;
}}
QFrame#quick_layer_bar {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    padding: 3px 8px;
}}
QFrame#banner_widget {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    padding: 6px 10px;
}}

QGroupBox {{
    background-color: {t["bg_panel"]};
    border: 1px solid {t["border"]};
    border-radius: 6px;
    margin-top: 14px;
    padding-top: 14px;
    font-weight: 600;
    font-size: 11px;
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
    font-size: 11px;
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
    border: 2px solid {toggle_border};
    border-radius: 6px;
    font-weight: bold;
    font-size: 12px;
    padding: 4px 12px;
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
    border: none;
    width: 20px;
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
    padding: 5px 8px;
    margin-right: 2px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    font-weight: 600;
    font-size: 11px;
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
    color: {t["text_secondary"]};
    border-top: 1px solid {t["border"]};
}}
"""

