"""Friendly AI / Antigravity Geometry Helper dialog (user-triggered, zero telemetry)."""

from __future__ import annotations

import json
import os
from typing import Callable

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from cnc_vector_studio.ai.gemini_helper import GeminiAssistantError, ask_gemini_for_action


class GeminiAssistantDialog(QDialog):
    """Lets the user describe a fix at their pointed location or copy context for Antigravity."""

    def __init__(
        self,
        context: dict,
        apply_action_cb: Callable[[str, float], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("AI / Antigravity Geometry Helper")
        self.resize(580, 440)
        self._context = context
        self._apply_action_cb = apply_action_cb
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        pin_mm = self._context.get("pin_mm")
        nodes_cnt = self._context.get("selected_nodes_count", 0)
        path_id = self._context.get("path_id", "none")
        summary = (
            f"Pointed Pin: {pin_mm if pin_mm else 'Not set (use Pin button)'}  |  "
            f"Selected Path: {path_id}  |  Selected Nodes: {nodes_cnt}"
        )
        lbl_summary = QLabel(summary)
        lbl_summary.setStyleSheet("font-weight: bold;")
        lbl_summary.setWordWrap(True)
        layout.addWidget(lbl_summary)

        info = QLabel(
            "Describe what you want fixed, then click 'Copy for Antigravity / Browser' to paste "
            "into this chat (no API key needed), or optionally use a Gemini API key below."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.edit_prompt = QLineEdit()
        self.edit_prompt.setMinimumWidth(360)
        self.edit_prompt.setPlaceholderText(
            'e.g. "Make these selected nodes a straight horizontal line" or "Turn this hole into a circle"'
        )
        form.addRow("What to fix:", self.edit_prompt)
        layout.addLayout(form)

        # Primary no-API-key workflow
        btn_copy = QPushButton("Copy Prompt + Coordinates for Antigravity / Browser")
        btn_copy.setMinimumHeight(34)
        btn_copy.clicked.connect(self._on_copy_context)
        layout.addWidget(btn_copy)

        # Collapsible/compact technical context
        ctx_box = QTextEdit()
        ctx_box.setReadOnly(True)
        ctx_box.setMaximumHeight(110)
        ctx_box.setPlainText(json.dumps(self._context, indent=2))
        layout.addWidget(ctx_box)

        # Optional direct API section
        api_group = QGroupBox("Optional: Direct Gemini API (only if you have an API key)")
        api_form = QFormLayout(api_group)
        api_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.edit_key = QLineEdit()
        self.edit_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_key.setMinimumWidth(320)
        env_key = os.environ.get("GEMINI_API_KEY", "")
        if env_key:
            self.edit_key.setText(env_key)
        self.edit_key.setPlaceholderText("Optional: paste Gemini API key (or set GEMINI_API_KEY)")

        btn_ask = QPushButton("Ask Gemini & Apply Directly")
        btn_ask.clicked.connect(self._on_ask_gemini)

        api_form.addRow("API Key:", self.edit_key)
        api_form.addRow("", btn_ask)
        layout.addWidget(api_group)

        self.lbl_result = QLabel("")
        self.lbl_result.setWordWrap(True)
        layout.addWidget(self.lbl_result)

        bottom = QHBoxLayout()
        bottom.addStretch()
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        bottom.addWidget(btn_close)
        layout.addLayout(bottom)

    def _on_copy_context(self) -> None:
        req = self.edit_prompt.text().strip() or "(describe what you want fixed here)"
        text = (
            f"CNC Vector Studio — Please help fix this vector spot:\n"
            f"Request: {req}\n"
            f"```json\n{json.dumps(self._context, indent=2)}\n```"
        )
        QApplication.clipboard().setText(text)
        self.lbl_result.setText("Copied! Now paste into Antigravity Chat or Gemini in your browser.")

    def _on_ask_gemini(self) -> None:
        instruction = self.edit_prompt.text().strip()
        if not instruction:
            QMessageBox.warning(self, "Missing Instruction", "Describe what you want to fix first.")
            return
        try:
            res = ask_gemini_for_action(self.edit_key.text(), instruction, self._context)
        except GeminiAssistantError as exc:
            QMessageBox.warning(self, "Gemini Helper", str(exc))
            return

        action = str(res.get("action", "none"))
        tol = float(res.get("tolerance_px", 1.5))
        explanation = str(res.get("explanation", ""))
        self.lbl_result.setText(f"Action: {action} — {explanation}")
        if action != "none":
            self._apply_action_cb(action, tol)
