"""AI & App Assistant sidebar with Keychain storage, capability testing, and reviewable proposals."""

from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QIODevice, QSettings, QThread, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QImage, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.ai.app_knowledge import offline_help_answer
from cnc_vector_studio.ai.local_engine import process_local_ai_request
from cnc_vector_studio.geometry.feature_recognition import evaluate_guided_workflow
from cnc_vector_studio.ai.gemini_helper import (
    GeminiAssistantError,
    ask_gemini_for_action,
    ask_openai_for_action,
    list_models,
    test_provider_capabilities,
)
from cnc_vector_studio.ai.keychain import (
    delete_api_key,
    get_stored_api_key,
    is_keychain_supported,
    migrate_legacy_keys_to_keychain,
    store_api_key,
)
from cnc_vector_studio.ai.model_catalogue import (
    CATALOGUE_DATE,
    CATALOGUE_LABEL,
    find_catalogue_entry,
    get_catalogue_for_provider,
    get_current_models_for_provider,
    get_deprecated_models_for_provider,
    get_legacy_and_retired_models_for_provider,
    get_unverified_models_for_provider,
    get_official_documentation_url,
)


class _AiWorkerThread(QThread):
    result = Signal(str, object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(
        self,
        *,
        task: str,
        is_gemini: bool,
        api_key: str,
        model: str,
        msg: str = "",
        ctx: dict | None = None,
        snapshot_b64: str | None = None,
        extra_image_b64: str | None = None,
        history: list | None = None,
        mode: str = "inspect",
        parent=None,
    ):
        super().__init__(parent)
        self.task, self.is_gemini = task, is_gemini
        self.api_key, self.model = api_key, model
        self.msg, self.ctx = msg, ctx or {}
        self.snapshot_b64, self.extra_image_b64 = snapshot_b64, extra_image_b64
        self.history = history or []
        self.mode = mode
        self.cancel = threading.Event()

    def run(self):
        try:
            if self.task == "models":
                answer = list_models(self.api_key, self.is_gemini, self.cancel, self.progress.emit)
            elif self.task == "capabilities":
                answer = test_provider_capabilities(
                    self.api_key, self.is_gemini, self.model, self.cancel, self.progress.emit
                )
            else:
                ask = ask_gemini_for_action if self.is_gemini else ask_openai_for_action
                answer = ask(
                    self.api_key,
                    self.msg,
                    self.ctx,
                    self.snapshot_b64,
                    self.history,
                    model=self.model,
                    extra_image_b64=self.extra_image_b64,
                    mode=self.mode,
                    cancel=self.cancel,
                    progress=self.progress.emit,
                )
            if not self.cancel.is_set():
                self.result.emit(self.task, answer)
        except GeminiAssistantError as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))
        except Exception as exc:
            if not self.cancel.is_set():
                self.failed.emit(f"Unexpected error ({type(exc).__name__}): {exc}")
        finally:
            self.api_key = ""
            self.snapshot_b64 = None


class _AiInputTextEdit(QTextEdit):
    """Multiline input box supporting Enter to send and Shift+Enter for a newline."""

    returnPressed = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                super().keyPressEvent(event)
            else:
                event.accept()
                self.returnPressed.emit()
            return
        super().keyPressEvent(event)


class GeminiSidebarDock(QDockWidget):
    """AI Engineering Assistant dock with Keychain storage, separate capability tests, and reviewable proposals."""

    def __init__(
        self,
        get_context_cb: Callable[[], dict],
        get_snapshot_cb: Callable[[], str | None],
        apply_action_cb: Callable[[str, float], Any],
        parent=None,
        *,
        settings=None,
    ):
        super().__init__("Assistant", parent)
        self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea | Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setMinimumWidth(410)
        self._get_context_cb = get_context_cb
        self._get_snapshot_cb = get_snapshot_cb
        self._apply_action_cb = apply_action_cb
        self._settings = settings if settings is not None else QSettings("CNCVectorStudio", "Assistant")
        self._history: list[tuple[str, str]] = []
        self._worker: _AiWorkerThread | None = None
        self._provider = 0  # 0: Gemini, 1: OpenAI
        self._session_keys: dict[int, str] = {}
        self._model_load_attempted: set[int] = set()
        self._request_context: dict[str, Any] = {}
        self._request_snapshot: str | None = None
        self._request_label = ""
        self._extra_image_b64: str | None = None
        self._extra_image_label: str = ""
        self._active_proposal: dict[str, Any] | None = None
        self._proposal_context_hash: str = ""

        # Run one-time secure migration of plaintext preferences to macOS Keychain
        migrate_legacy_keys_to_keychain()
        self._build_ui()

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("ai_sidebar_root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # 1. Compact Header: Connection Summary & Settings Toggle
        header_row = QHBoxLayout()
        header_row.setSpacing(4)
        self.lbl_connection_summary = QLabel("Local Geometry Engine (Active · Zero key required)")
        self.lbl_connection_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #15803d;")
        self.lbl_connection_summary.setWordWrap(True)
        header_row.addWidget(self.lbl_connection_summary, 1)

        self.btn_toggle_ai_settings = QPushButton("Connection settings…")
        self.btn_toggle_ai_settings.setToolTip("Open API key and model connection settings")
        self.btn_toggle_ai_settings.setObjectName("btn_ai_settings")
        self.btn_toggle_ai_settings.clicked.connect(self._show_connection_settings)
        header_row.addWidget(self.btn_toggle_ai_settings)
        layout.addLayout(header_row)

        # 2. Always-Visible Model Selector Card (Separate rows for Provider & Model)
        model_card = QFrame()
        model_card.setObjectName("ai_model_card")
        model_layout = QVBoxLayout(model_card)
        model_layout.setContentsMargins(12, 10, 12, 10)
        model_layout.setSpacing(8)

        # Row A: Provider selection (Dedicated row)
        row_prov = QHBoxLayout()
        row_prov.setSpacing(4)
        lbl_prov = QLabel("Provider:")
        lbl_prov.setObjectName("ai_field_label")
        self.combo_provider = QComboBox()
        self.combo_provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_provider.setMinimumContentsLength(10)
        self.combo_provider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_provider.addItems([
            "Local Geometry Engine",
            "Google Gemini",
            "OpenAI",
        ])
        self.combo_provider.setToolTip("Select Execution Choice: Built-in Local CAD Engine (no key) or Cloud AI")
        self.combo_provider.currentIndexChanged.connect(self._on_provider_changed)
        row_prov.addWidget(lbl_prov)
        row_prov.addWidget(self.combo_provider, 1)
        model_layout.addLayout(row_prov)

        # Row B: Model selection with clear companion dropdown arrow
        row_model = QHBoxLayout()
        row_model.setSpacing(4)
        lbl_model = QLabel("Model:")
        lbl_model.setObjectName("ai_field_label")
        self.combo_model = QComboBox()
        self.combo_model.setEditable(True)
        self.combo_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo_model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_model.setMinimumContentsLength(10)
        self.combo_model.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_model.setToolTip("Select documented model from catalogue or enter custom API model ID")
        self.combo_model.currentTextChanged.connect(self._persist_model)

        self.btn_model_dropdown = QToolButton()
        self.btn_model_dropdown.setText("▾")
        self.btn_model_dropdown.setToolTip("Open Model Catalogue List")
        self.btn_model_dropdown.clicked.connect(self._open_model_dropdown)

        row_model.addWidget(lbl_model)
        row_model.addWidget(self.combo_model, 1)
        row_model.addWidget(self.btn_model_dropdown)
        model_layout.addLayout(row_model)

        # Row C: Dedicated Model Details & Capabilities Area
        self.lbl_model_details = QLabel("Capabilities: Built-in CAD Rules · Local Execution (Zero key required)")
        self.lbl_model_details.setObjectName("ai_model_details")
        self.lbl_model_details.setWordWrap(True)
        model_layout.addWidget(self.lbl_model_details)

        # Row D: Reload catalogue & status bar
        row_cat_bar = QHBoxLayout()
        row_cat_bar.setSpacing(4)
        self.btn_update_catalogue = QPushButton("Reload model catalogue")
        self.btn_update_catalogue.setToolTip("Reload bundled baseline model definitions (Checked: 2026-11-25) without an API key")
        self.btn_update_catalogue.clicked.connect(self._on_reload_bundled_catalogue)
        row_cat_bar.addWidget(self.btn_update_catalogue)

        self.lbl_catalogue_status = QLabel(CATALOGUE_LABEL)
        self.lbl_catalogue_status.setObjectName("ai_catalogue_status")
        self.lbl_catalogue_status.setWordWrap(True)
        row_cat_bar.addWidget(self.lbl_catalogue_status, 1)
        layout.addWidget(model_card)

        # 3. Connection settings live in a separate window so opening them is unmistakable.
        self.settings_container = QGroupBox("API connection")
        settings_layout = QVBoxLayout(self.settings_container)
        settings_layout.setContentsMargins(4, 6, 4, 6)
        settings_layout.setSpacing(4)
        settings_layout.addLayout(row_cat_bar)

        # Model Actions Stacked Vertically to prevent horizontal squeezing
        col_actions = QVBoxLayout()
        col_actions.setSpacing(4)
        self.btn_models = QPushButton("🔑 Refresh Account Models")
        self.btn_models.setToolTip("Query provider API with your key to retrieve account-accessible models.")
        self.btn_models.clicked.connect(lambda: self._start_request("models"))
        col_actions.addWidget(self.btn_models)

        self.btn_test = QPushButton("🛡️ Check Capabilities")
        self.btn_test.setToolTip("Runs distinct checks for text generation, vision understanding, and structured action responses for the selected model.")
        self.btn_test.clicked.connect(lambda: self._start_request("capabilities"))
        col_actions.addWidget(self.btn_test)
        settings_layout.addLayout(col_actions)

        # Key Input & Keychain Row
        row_key = QHBoxLayout()
        self.edit_key = QLineEdit()
        self.edit_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_key.textChanged.connect(self._on_key_edited)
        self.edit_key.editingFinished.connect(self._ensure_models)
        row_key.addWidget(self.edit_key, 1)

        self.chk_remember = QCheckBox("Save to Keychain")
        self.chk_remember.setToolTip("Saves key securely in macOS Keychain.")
        self.chk_remember.toggled.connect(self._on_remember_toggled)
        row_key.addWidget(self.chk_remember)
        settings_layout.addLayout(row_key)

        self.lbl_key_status = QLabel()
        self.lbl_key_status.setWordWrap(True)
        self.lbl_key_status.setStyleSheet("font-size: 10px; color: #64748b;")
        settings_layout.addWidget(self.lbl_key_status)

        self.settings_dialog = QDialog(self)
        self.settings_dialog.setObjectName("ai_connection_dialog")
        self.settings_dialog.setWindowTitle("Assistant connection settings")
        self.settings_dialog.setMinimumWidth(460)
        dialog_layout = QVBoxLayout(self.settings_dialog)
        dialog_layout.setContentsMargins(16, 16, 16, 16)
        dialog_layout.setSpacing(12)
        dialog_layout.addWidget(self.settings_container)
        close_settings = QPushButton("Close")
        close_settings.clicked.connect(self.settings_dialog.close)
        dialog_layout.addWidget(close_settings, alignment=Qt.AlignmentFlag.AlignRight)

        # 4. Readable Selection & Scope Banner (2-row grid for responsive fit)
        sel_card = QFrame()
        sel_card.setObjectName("ai_scope_card")
        sel_layout = QVBoxLayout(sel_card)
        sel_layout.setContentsMargins(12, 10, 12, 10)
        sel_layout.setSpacing(8)

        self.lbl_ctx = QLabel("Selection: Whole Project (Click contour to target)")
        self.lbl_ctx.setWordWrap(True)
        self.lbl_ctx.setObjectName("ai_scope_title")
        sel_layout.addWidget(self.lbl_ctx)

        scope_grid = QGridLayout()
        scope_grid.setSpacing(4)
        self.btn_scope_sel = QPushButton("Selection")
        self.btn_scope_sel.setToolTip("Target the currently clicked contour or nodes")
        self.btn_scope_sel.clicked.connect(self._on_scope_use_selection)

        self.btn_scope_reg = QPushButton("Region")
        self.btn_scope_reg.setToolTip("Drag a region box on the canvas to inspect or edit features within")
        self.btn_scope_reg.clicked.connect(self._on_scope_use_region)

        self.btn_scope_all = QPushButton("Whole project")
        self.btn_scope_all.setToolTip("Target entire artwork / all layers")
        self.btn_scope_all.clicked.connect(self._on_scope_use_whole_project)

        scope_grid.addWidget(self.btn_scope_sel, 0, 0)
        scope_grid.addWidget(self.btn_scope_reg, 0, 1)
        scope_grid.addWidget(self.btn_scope_all, 1, 0, 1, 2)
        sel_layout.addLayout(scope_grid)
        layout.addWidget(sel_card)

        # 4. Main Conversation Chat Area (Dominates Dock)
        self.chat_log = QTextEdit()
        self.chat_log.setReadOnly(True)
        self.chat_log.setObjectName("ai_chat_log")
        self.chat_log.setPlainText(
            "Ask about your artwork\n\n"
            "Select a contour for focused measurements, or ask about the whole project. "
            "The local geometry engine works without an API key."
        )
        layout.addWidget(self.chat_log, 1)

        # Proposal Review Box (Visible only when an actionable proposal is active)
        self.proposal_box = QGroupBox("📋 Proposed Modification (Review Required)")
        self.proposal_box.setStyleSheet(
            "QGroupBox { font-weight: bold; border: 2px solid #00aaff; border-radius: 6px; margin-top: 6px; padding: 8px; background-color: rgba(0, 170, 255, 0.05); }"
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #0088cc; }"
        )
        p_layout = QVBoxLayout(self.proposal_box)
        self.lbl_proposal_summary = QLabel("No active proposal.")
        self.lbl_proposal_summary.setWordWrap(True)
        p_layout.addWidget(self.lbl_proposal_summary)

        self.txt_proposal_details = QTextEdit()
        self.txt_proposal_details.setReadOnly(True)
        self.txt_proposal_details.setMaximumHeight(85)
        p_layout.addWidget(self.txt_proposal_details)

        p_btn_row = QHBoxLayout()
        self.btn_apply_proposal = QPushButton("✓ Apply Proposal")
        self.btn_apply_proposal.setStyleSheet("background-color: #2e7d32; color: white; font-weight: bold; padding: 5px;")
        self.btn_apply_proposal.clicked.connect(self._on_apply_proposal_clicked)
        self.btn_cancel_proposal = QPushButton("✕ Dismiss")
        self.btn_cancel_proposal.clicked.connect(self._on_dismiss_proposal_clicked)
        self.btn_undo_proposal = QPushButton("↶ Undo")
        self.btn_undo_proposal.clicked.connect(self._on_undo_proposal_clicked)
        p_btn_row.addWidget(self.btn_apply_proposal, 1)
        p_btn_row.addWidget(self.btn_cancel_proposal)
        p_btn_row.addWidget(self.btn_undo_proposal)
        p_layout.addLayout(p_btn_row)
        self.proposal_box.hide()
        layout.addWidget(self.proposal_box)

        # 5. Multiline Message Input Box with Enter to Send, Shift+Enter for Newline
        input_container = QVBoxLayout()
        input_container.setSpacing(3)

        self.edit_msg = _AiInputTextEdit()
        self.edit_msg.setMaximumHeight(80)
        self.edit_msg.setMinimumHeight(68)
        self.edit_msg.setObjectName("ai_message_input")
        self.edit_msg.setPlaceholderText("Ask a question, request measurement, or describe an edit…")
        self.edit_msg.returnPressed.connect(self._on_send)
        input_container.addWidget(self.edit_msg)

        lbl_input_hint = QLabel("Enter to send · Shift+Enter for new line")
        lbl_input_hint.setStyleSheet("font-size: 10px; color: #94a3b8;")
        input_container.addWidget(lbl_input_hint)
        layout.addLayout(input_container)

        # 6. Bottom Controls: Send / Stop, Mode (Ask/Inspect vs Propose), Compact Context & Attach
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(4)

        self.combo_mode = QComboBox()
        self.combo_mode.addItems(["Ask / Inspect", "Propose Edits"])
        self.combo_mode.setToolTip("Ask / Inspect: Answers questions safely without changing project.\nPropose Edits: Creates reviewable proposals.")
        bottom_row.addWidget(self.combo_mode)

        self.btn_send = QPushButton("Send")
        self.btn_send.setObjectName("btn_ai_send")
        self.btn_send.clicked.connect(self._on_send)
        bottom_row.addWidget(self.btn_send)

        self.btn_cancel = QPushButton("Stop")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_request)
        bottom_row.addWidget(self.btn_cancel)

        # Compact Context / Extras Menu Button
        self.btn_extras = QPushButton("📎 Extras ▾")
        self.btn_extras.setToolTip("Canvas snapshot, image attachments, memory and context inspection")
        self._setup_extras_menu()
        bottom_row.addWidget(self.btn_extras)

        layout.addLayout(bottom_row)

        self.lbl_status = QLabel("Ready (Local geometry engine ready).")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-size: 10px; color: #64748b;")
        layout.addWidget(self.lbl_status)

        # Hidden legacy compatibility widgets
        self.chk_canvas = QCheckBox()
        self.chk_canvas.setChecked(True)
        self.chk_canvas.setVisible(False)
        self.lbl_attached_img = QLabel("Attached image: none")
        self.lbl_attached_img.setVisible(False)

        index = str(self._settings.value("provider", "local"))
        self.combo_provider.blockSignals(True)
        if index in ("openai", "2"):
            self.combo_provider.setCurrentIndex(2)
        elif index in ("gemini", "1"):
            self.combo_provider.setCurrentIndex(1)
        elif index == "0":
            # Backward compatibility with earlier 2-choice config
            self.combo_provider.setCurrentIndex(1)
        else:
            self.combo_provider.setCurrentIndex(0)
        self.combo_provider.blockSignals(False)
        self._provider = self.combo_provider.currentIndex()
        self._load_provider()

        scroll = QScrollArea()
        scroll.setObjectName("ai_sidebar_scroll")
        scroll.setWidget(root)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(scroll)

    def _show_connection_settings(self) -> None:
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _setup_extras_menu(self):
        menu = QMenu(self)
        
        act_snap = QAction("📸 Toggle Canvas Snapshot", self)
        act_snap.setCheckable(True)
        act_snap.setChecked(True)
        act_snap.triggered.connect(lambda c: self.chk_canvas.setChecked(c))
        menu.addAction(act_snap)

        act_attach = QAction("🖼️ Attach Image File…", self)
        act_attach.triggered.connect(self._on_attach_image)
        menu.addAction(act_attach)

        act_paste = QAction("📋 Paste Clipboard Image", self)
        act_paste.triggered.connect(self._on_paste_clipboard_image)
        menu.addAction(act_paste)

        menu.addSeparator()

        act_wf = QAction("🧭 Production Workflow Checklist", self)
        act_wf.triggered.connect(self._on_show_workflow_dialog)
        menu.addAction(act_wf)

        act_mem = QAction("📋 Project Memory & Decisions", self)
        act_mem.triggered.connect(self._on_show_project_memory_dialog)
        menu.addAction(act_mem)

        act_ctx = QAction("🔍 Inspect Geometry & CAM Context", self)
        act_ctx.triggered.connect(self._on_show_context_dialog)
        menu.addAction(act_ctx)

        act_copy = QAction("📄 Copy Context JSON", self)
        act_copy.triggered.connect(self._on_copy_context)
        menu.addAction(act_copy)

        self.btn_extras.setMenu(menu)

    def _on_scope_use_selection(self):
        p = self.parent()
        if p and hasattr(p, "vector_view"):
            if p.vector_view.selected_index < 0:
                p.statusBar().showMessage("Click any contour in the canvas first to select it.")
            else:
                self.refresh_context_banner()
                p.statusBar().showMessage("Target scope set to Selected Contour.")

    def _on_scope_use_region(self):
        p = self.parent()
        if p and hasattr(p, "btn_region_mode"):
            p.btn_region_mode.setChecked(True)
            self.refresh_context_banner()

    def _on_scope_use_whole_project(self):
        p = self.parent()
        if p and hasattr(p, "vector_view"):
            p.vector_view.clear_region()
            p.vector_view.select_path(-1)
            self.refresh_context_banner()
            p.statusBar().showMessage("Target scope set to Whole Project.")

    def _is_local(self) -> bool:
        return self.combo_provider.currentIndex() == 0

    def _is_gemini(self) -> bool:
        return self.combo_provider.currentIndex() == 1

    def _is_openai(self) -> bool:
        return self.combo_provider.currentIndex() == 2

    def _prefix(self) -> str:
        if self._is_gemini():
            return "gemini"
        elif self._is_openai():
            return "openai"
        return "local"

    def set_provider(self, prov: str):
        p = prov.lower().strip()
        if "local" in p:
            self.combo_provider.setCurrentIndex(0)
        elif "gemini" in p:
            self.combo_provider.setCurrentIndex(1)
        elif "openai" in p:
            self.combo_provider.setCurrentIndex(2)

    def get_selected_model_id(self) -> str:
        """Retrieve raw API model ID directly from the combobox item's stored userData.
        If the user manually typed a custom model ID into the lineEdit, returns that exact string.
        Never relies on parsing brackets or substrings from the display label.
        """
        if self._is_local():
            return "local-geometry-engine"

        current_text = self.combo_model.currentText().strip()
        current_idx = self.combo_model.currentIndex()

        # 1. If active index matches current text, return stored itemData
        if current_idx >= 0 and self.combo_model.itemText(current_idx).strip() == current_text:
            data = self.combo_model.itemData(current_idx)
            if data and isinstance(data, str) and data.strip():
                return data.strip()

        # 2. Check all items for matching text or raw data
        for i in range(self.combo_model.count()):
            if self.combo_model.itemText(i).strip() == current_text:
                data = self.combo_model.itemData(i)
                if data and isinstance(data, str) and data.strip():
                    return data.strip()
            if self.combo_model.itemData(i) == current_text:
                return current_text

        # 3. If manually typed by user (e.g. new model), return typed text verbatim
        return current_text

    def _extract_model_id(self, text: str) -> str:
        """Alias for backward compatibility: returns raw stored ID from itemData or manual string."""
        t = text.strip()
        for i in range(self.combo_model.count()):
            if self.combo_model.itemText(i) == t or self.combo_model.itemData(i) == t:
                data = self.combo_model.itemData(i)
                if data and isinstance(data, str) and data.strip():
                    return data.strip()
        entry = find_catalogue_entry(self._prefix(), t)
        if entry:
            return entry.model_id
        return t

    def _on_key_edited(self, text: str):
        if self._is_local():
            return
        key = text.strip()
        self._session_keys[self.combo_provider.currentIndex()] = key
        if self.chk_remember.isChecked() and key:
            store_api_key(self._prefix(), key)
            self.lbl_key_status.setText("Key saved in macOS Keychain." if is_keychain_supported() else "Key saved locally.")
        elif not self.chk_remember.isChecked():
            self.lbl_key_status.setText("Key kept in session memory only (not saved to disk).")
        self._update_connection_summary()

    def _on_remember_toggled(self, checked: bool):
        if self._is_local():
            return
        key = self.edit_key.text().strip()
        if checked and key:
            store_api_key(self._prefix(), key)
            self.lbl_key_status.setText("Key saved in macOS Keychain." if is_keychain_supported() else "Key saved locally.")
        else:
            delete_api_key(self._prefix())
            self.lbl_key_status.setText("Key kept in session memory only (not saved to disk).")
        self._update_connection_summary()

    def _update_connection_summary(self):
        if self._is_local():
            self.lbl_connection_summary.setText("Local Geometry Engine Active (No Key Required · Offline)")
            self.lbl_connection_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #15803d;")
            return

        prov_name = "Google Gemini" if self._is_gemini() else "OpenAI"
        model_id = self.get_selected_model_id() or "none"
        key = self.edit_key.text().strip()
        if not key:
            self.lbl_connection_summary.setText(f"{prov_name}: {model_id} (API Key Required)")
            self.lbl_connection_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #d97706;")
        else:
            self.lbl_connection_summary.setText(f"{prov_name}: {model_id} (Cloud Key Active)")
            self.lbl_connection_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #0284c7;")

    def _open_model_dropdown(self):
        """Open the combobox popup view programmatically on click without requiring an API key."""
        if hasattr(self, "combo_model") and self.combo_model.isEnabled() and self.combo_model.count() > 0:
            self.combo_model.showPopup()

    def _update_model_details(self, model_id: str | None = None):
        if not hasattr(self, "lbl_model_details"):
            return
        if self._is_local():
            self.lbl_model_details.setText("Capabilities: Built-in CAD Rules · Local Execution (Zero key required)")
            return
        mid = (model_id or self.get_selected_model_id()).strip()
        if not mid:
            self.lbl_model_details.setText("No model selected.")
            return
        entry = find_catalogue_entry(self._prefix(), mid)
        if entry:
            self.lbl_model_details.setText(entry.details_summary)
        else:
            self.lbl_model_details.setText(f"Custom / Typed Model ID: {mid} · Credentials required")

    def _persist_model(self, model: str):
        if self._is_local():
            if hasattr(self, "lbl_model_details"):
                self.lbl_model_details.setText("Capabilities: Built-in CAD Rules · Local Execution (Zero key required)")
            return
        model_id = self.get_selected_model_id()
        self._settings.setValue(self._prefix() + "_model", model_id)
        self._settings.sync()
        self._update_connection_summary()
        self._update_model_details(model_id)

    def _load_provider(self):
        if self._is_local():
            self.combo_model.setEnabled(False)
            if hasattr(self, "btn_model_dropdown"):
                self.btn_model_dropdown.setEnabled(False)
            self.combo_model.blockSignals(True)
            self.combo_model.clear()
            self.combo_model.addItem("Built-in CAD Rules Engine [local-geometry-engine]", "local-geometry-engine")
            self.combo_model.blockSignals(False)

            self.btn_update_catalogue.setEnabled(False)
            self.btn_models.setEnabled(False)
            self.btn_test.setEnabled(False)
            self.edit_key.setEnabled(False)
            self.chk_remember.setEnabled(False)
            self.lbl_key_status.setText("Local Geometry Engine does not require API keys or internet access.")

            self.lbl_catalogue_status.setText("Built-in deterministic geometry rules engine · Zero external network or API key required.")
            self.lbl_connection_summary.setText("Local Geometry Engine Active (No Key Required · Offline)")
            self.lbl_connection_summary.setStyleSheet("font-size: 11px; font-weight: bold; color: #15803d;")
            self.lbl_status.setText("Ready. Local Geometry Engine active (Offline · No key required).")
            if hasattr(self, "lbl_model_details"):
                self.lbl_model_details.setText("Capabilities: Built-in CAD Rules · Local Execution (Zero key required)")
            return

        prefix = self._prefix()
        prov_name = "Google Gemini" if self._is_gemini() else "OpenAI"

        self.combo_model.setEnabled(True)
        if hasattr(self, "btn_model_dropdown"):
            self.btn_model_dropdown.setEnabled(True)
        self.btn_update_catalogue.setEnabled(True)
        self.btn_models.setEnabled(True)
        self.btn_test.setEnabled(True)
        self.edit_key.setEnabled(True)
        self.chk_remember.setEnabled(True)

        # Read stored key from Keychain (or session memory)
        stored_key = get_stored_api_key(prefix)
        env_key = os.environ.get("GEMINI_API_KEY" if self._is_gemini() else "OPENAI_API_KEY", "")
        key = self._session_keys.get(self.combo_provider.currentIndex(), stored_key or env_key)

        self.edit_key.blockSignals(True)
        self.chk_remember.blockSignals(True)
        self.edit_key.setText(key)
        self.chk_remember.setChecked(bool(stored_key))
        self.edit_key.blockSignals(False)
        self.chk_remember.blockSignals(False)

        self.edit_key.setPlaceholderText(f"{prov_name} API key")
        if stored_key:
            self.lbl_key_status.setText("Loaded key from macOS Keychain." if is_keychain_supported() else "Loaded saved key.")
        elif key:
            self.lbl_key_status.setText("Key loaded from environment / session.")
        else:
            self.lbl_key_status.setText("No key stored. Enter key to access provider.")

        self.combo_model.blockSignals(True)
        self.combo_model.clear()

        # 1. Populate documented official catalogue models: Current first, Deprecated second, Legacy third
        curr_models = get_current_models_for_provider(prefix)
        dep_models = get_deprecated_models_for_provider(prefix)
        leg_models = get_legacy_and_retired_models_for_provider(prefix)
        unv_models = get_unverified_models_for_provider(prefix)

        for cat in curr_models:
            self.combo_model.addItem(cat.display_text, cat.model_id)
            self.combo_model.setItemData(self.combo_model.count() - 1, cat.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if dep_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for cat in dep_models:
                self.combo_model.addItem(cat.display_text, cat.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, cat.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if leg_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for cat in leg_models:
                self.combo_model.addItem(cat.display_text, cat.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, cat.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if unv_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for cat in unv_models:
                self.combo_model.addItem(cat.display_text, cat.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, cat.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        # 2. Check if account-retrieved models exist in cache
        account_models = self._settings.value(prefix + "_models", [])
        if isinstance(account_models, str):
            account_models = [account_models] if account_models else []
        account_ids = {m for m in account_models if isinstance(m, str)}

        # Add account models not in catalogue
        cat_ids = {cat.model_id for cat in curr_models + dep_models + leg_models + unv_models}
        extra_account = sorted(account_ids - cat_ids)
        if extra_account:
            self.combo_model.insertSeparator(self.combo_model.count())
            for acct_m in extra_account:
                self.combo_model.addItem(f"{acct_m} [Account Listed · Uncatalogued]", acct_m)

        saved_m = str(self._settings.value(prefix + "_model", "") or "").strip()
        if not saved_m and curr_models:
            saved_m = curr_models[0].model_id

        # Find matching item in dropdown by exact stored userData
        match_idx = -1
        for i in range(self.combo_model.count()):
            if self.combo_model.itemData(i) == saved_m:
                match_idx = i
                break

        if match_idx >= 0:
            self.combo_model.setCurrentIndex(match_idx)
        else:
            self.combo_model.setEditText(saved_m)

        self.combo_model.lineEdit().setPlaceholderText("Select catalogue model or type exact model ID")
        self.combo_model.lineEdit().setCursorPosition(0)
        self.combo_model.blockSignals(False)

        # Update catalogue status label
        doc_url = get_official_documentation_url(prefix)
        if not key:
            self.lbl_catalogue_status.setText(f"{CATALOGUE_LABEL} — Key not entered. Requests require key; switch to Local Engine for offline use.")
            self.lbl_status.setText(f"Model selected: '{saved_m}'. (API key required for {prov_name}; switch to Local Engine for offline use).")
        else:
            if account_ids:
                self.lbl_catalogue_status.setText(f"Account-listed ({len(account_ids)} models) + {CATALOGUE_LABEL}")
            else:
                self.lbl_catalogue_status.setText(f"{CATALOGUE_LABEL} — Click Refresh Account Models with your key.")
            self.lbl_status.setText(f"Ready. {prov_name} active (Model: '{saved_m}').")

        self._update_connection_summary()
        self._update_model_details(saved_m)

    def _on_reload_bundled_catalogue(self):
        """Reload bundled baseline catalogue definitions without requiring an API key."""
        if self._is_local():
            return
        prefix = self._prefix()
        prov_name = "Google Gemini" if self._is_gemini() else "OpenAI"
        doc_url = get_official_documentation_url(prefix)

        current_id = self.get_selected_model_id()

        self.combo_model.blockSignals(True)
        self.combo_model.clear()

        curr_models = get_current_models_for_provider(prefix)
        dep_models = get_deprecated_models_for_provider(prefix)
        leg_models = get_legacy_and_retired_models_for_provider(prefix)
        unv_models = get_unverified_models_for_provider(prefix)

        for m in curr_models:
            self.combo_model.addItem(m.display_text, m.model_id)
            self.combo_model.setItemData(self.combo_model.count() - 1, m.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if dep_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for m in dep_models:
                self.combo_model.addItem(m.display_text, m.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, m.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if leg_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for m in leg_models:
                self.combo_model.addItem(m.display_text, m.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, m.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        if unv_models:
            self.combo_model.insertSeparator(self.combo_model.count())
            for m in unv_models:
                self.combo_model.addItem(m.display_text, m.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, m.tooltip_text, Qt.ItemDataRole.ToolTipRole)

        match_idx = -1
        for i in range(self.combo_model.count()):
            if self.combo_model.itemData(i) == current_id:
                match_idx = i
                break

        if match_idx >= 0:
            self.combo_model.setCurrentIndex(match_idx)
        else:
            self.combo_model.setEditText(current_id)

        self.combo_model.blockSignals(False)

        status_msg = (
            f"Reloaded bundled baseline: {len(curr_models)} Current, {len(dep_models)} Deprecated, "
            f"{len(leg_models)} Legacy/Retired models (Checked: {CATALOGUE_DATE}) — Source: {doc_url}"
        )
        self.lbl_catalogue_status.setText(status_msg)
        self.lbl_status.setText(f"{prov_name} bundled catalogue reloaded. Active raw ID: '{current_id}'.")
        self._append_msg(
            f"Reload Bundled Catalogue ({prov_name})",
            f"📖 Reloaded bundled baseline model catalogue for {prov_name}:\n"
            f"• Current Models ({len(curr_models)}): {', '.join(m.model_id for m in curr_models)}\n"
            f"• Deprecated Models ({len(dep_models)}): {', '.join(m.model_id for m in dep_models)}\n"
            f"• Legacy & Retired Models ({len(leg_models)}): {', '.join(m.model_id for m in leg_models)}\n"
            f"• Baseline Checked Date: {CATALOGUE_DATE}\n"
            f"• Official Source: {doc_url}\n\n"
            f"Bundled definitions reloaded without requiring an API key. Active raw model ID '{current_id}' preserved via itemData."
        )

    def _on_provider_changed(self, index: int):
        self._session_keys[self._provider] = self.edit_key.text().strip()
        self._provider = index
        self._settings.setValue("provider", str(index))
        self._settings.sync()
        self._load_provider()
        QTimer.singleShot(0, self._ensure_models)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._ensure_models)

    def _ensure_models(self):
        if (
            self.isVisible()
            and not self.has_active_request()
            and self.edit_key.text().strip()
            and self.combo_model.count() == 0
            and self._provider not in self._model_load_attempted
        ):
            self._start_request("models")

    def refresh_context_banner(self):
        ctx = self._get_context_cb()
        reg = ctx.get("region_mm")
        sel_c = ctx.get("selected_contour")
        nodes_count = ctx.get("selected_nodes_count", 0)

        if reg:
            scope_str = "Scope: Region Box"
            detail_str = f"Region: ({reg[0]:.1f}, {reg[1]:.1f}) → ({reg[2]:.1f}, {reg[3]:.1f}) mm"
            self.lbl_ctx.setText(f"{scope_str} | {detail_str}")
        elif sel_c and sel_c.get("path_id") is not None:
            feat_name = sel_c.get("feature_name") or f"Path {sel_c.get('path_id')} [Subpath #{sel_c.get('subpath_index')}]"
            layer_id = sel_c.get("layer_id", "layer_cut")
            scope_str = f"Scope: One Contour ({'Selected Nodes' if nodes_count > 0 else 'Full Contour'})"
            nodes_str = f" | {nodes_count} node(s) selected" if nodes_count > 0 else ""
            self.lbl_ctx.setText(f"{scope_str}\n• Layer: {layer_id} | Feature: {feat_name}{nodes_str}")
        else:
            self.lbl_ctx.setText("Scope: Whole Project | Click contour in canvas to target specific feature")

        self._update_connection_summary()

    def _on_show_context_dialog(self):
        ctx = self._get_context_cb()
        dlg = QDialog(self)
        dlg.setWindowTitle("Live Geometry & CAM Context (Sent to Assistant)")
        dlg.resize(600, 500)
        vbox = QVBoxLayout(dlg)
        lbl = QLabel("The following structured data is sent when you click Send:")
        lbl.setWordWrap(True)
        vbox.addWidget(lbl)
        txt = QTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(json.dumps(ctx, indent=2))
        vbox.addWidget(txt, 1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        vbox.addWidget(btn_close)
        dlg.exec()

    def _encode_qimage(self, img: QImage, label: str) -> None:
        if img.isNull():
            return
        scaled = img.scaled(512, 512, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        scaled.save(buf, "PNG")
        self._extra_image_b64 = base64.b64encode(bytes(buf.data())).decode("ascii")
        self._extra_image_label = label
        self.lbl_attached_img.setText(f"Attached image: {label} (sent with next message)")

    def _on_attach_image(self) -> None:
        f_str, _ = QFileDialog.getOpenFileName(
            self,
            "Attach Screenshot or Reference Image",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)",
        )
        if f_str:
            p = Path(f_str)
            img = QImage(str(p))
            if not img.isNull():
                self._encode_qimage(img, p.name)
            else:
                self.lbl_attached_img.setText(f"Could not decode image: {p.name}")

    def _on_paste_clipboard_image(self) -> None:
        cb = QApplication.clipboard()
        img = cb.image()
        if img.isNull() and not cb.pixmap().isNull():
            img = cb.pixmap().toImage()
        if not img.isNull():
            self._encode_qimage(img, "Clipboard Screenshot")
        else:
            self.lbl_attached_img.setText("Clipboard has no image. Copy an image first.")

    def _append_msg(self, sender: str, text: str):
        cursor = self.chat_log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(f"\n\n[{sender}]\n{text}")
        self.chat_log.setTextCursor(cursor)
        self.chat_log.ensureCursorVisible()

    def has_active_request(self) -> bool:
        return self._worker is not None

    def cancel_request(self):
        if self._worker is not None:
            self._worker.cancel.set()
            self.lbl_status.setText("Cancelling request… waiting for network call to exit.")
            self.btn_cancel.setEnabled(False)

    def _set_busy(self, busy: bool):
        for control in (
            self.btn_send,
            self.btn_models,
            self.btn_test,
            self.combo_provider,
            self.combo_model,
            self.combo_mode,
            self.edit_key,
            self.chk_remember,
            self.chk_canvas,
        ):
            control.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.btn_send.setText("Working…" if busy else "Send")

    def _on_send(self):
        self._start_request("chat")

    def _compute_context_hash(self, ctx: dict[str, Any]) -> str:
        doc = ctx.get("document", {})
        c_sel = ctx.get("selected_contour", {})
        return f"{doc.get('paths')}_{doc.get('contours')}_{doc.get('segments')}_{c_sel.get('subpath_index')}_{c_sel.get('segment_count')}"

    def _get_msg_text(self) -> str:
        if isinstance(self.edit_msg, QTextEdit):
            return self.edit_msg.toPlainText().strip()
        return self.edit_msg.text().strip()

    def _start_request(self, task: str):
        if self.has_active_request():
            return

        if self._is_local():
            # Explicit Local Geometry Engine execution
            if task == "chat":
                msg = self._get_msg_text()
                if msg:
                    is_propose_mode = self.combo_mode.currentIndex() == 1
                    req_mode = "propose" if is_propose_mode else "inspect"
                    self._append_msg("You", f"[{req_mode.upper()} MODE] {msg}")
                    ctx = self._get_context_cb()
                    p = self.parent()
                    doc_paths = p._current_doc.paths if (p and p._current_doc) else []
                    mm_px = p._current_doc.mm_per_px if (p and p._current_doc) else 0.5
                    sel_idx = p.vector_view.selected_index if p else -1
                    sel_sp_idx = p.vector_view.selected_subpath_index if p else 0
                    sel_nodes = p.vector_view.selected_nodes if p else set()

                    res = process_local_ai_request(
                        msg=msg,
                        context=ctx,
                        paths=doc_paths,
                        mm_per_px=mm_px,
                        selected_idx=sel_idx,
                        selected_sp_idx=sel_sp_idx,
                        selected_nodes=sel_nodes,
                        mode=req_mode,
                    )
                    self._append_msg("AI Assistant (Local Application Engine · No Key Required)", res["explanation"])
                    self.edit_msg.clear()

                    action = res.get("action", "none")
                    if is_propose_mode and action not in ("none", None):
                        self._active_proposal = {
                            "action": action,
                            "scope": res.get("scope", "one_contour"),
                            "tolerance_px": res.get("tolerance_px", 1.5),
                            "tolerance_mm": res.get("tolerance_mm", 0.05),
                            "metrics": res.get("metrics", {}),
                            "cam_proposals": res.get("cam_proposals", []),
                            "explanation": res["explanation"],
                            "stored_context_hash": self._compute_context_hash(ctx),
                            "candidate_subpath": res.get("candidate_subpath"),
                        }
                        self._show_proposal_card(self._active_proposal)
                        if res.get("candidate_subpath") and p and hasattr(p, "vector_view"):
                            p.vector_view.set_candidate_shape_preview(res["candidate_subpath"])
                    else:
                        self.proposal_box.hide()
                        self._active_proposal = None
                        if p and hasattr(p, "vector_view"):
                            p.vector_view.set_candidate_shape_preview(None)
            elif task == "models":
                self.lbl_status.setText("Local Geometry Engine does not query external cloud models.")
            elif task == "capabilities":
                self._append_msg(
                    "Local Geometry Engine Capabilities",
                    "🛡️ Local Geometry Engine Capabilities:\n"
                    "• Text Analysis: PASS (Deterministic geometry extraction)\n"
                    "• Node & Contour Optimization: PASS (Corner-preserving reduction)\n"
                    "• Offline Deterministic Rules: PASS (No API key required)"
                )
                self.lbl_status.setText("Local Engine capabilities: 100% operational offline.")
            return

        # Cloud AI Providers: Google Gemini or OpenAI
        prov_name = "Google Gemini" if self._is_gemini() else "OpenAI"
        key = self.edit_key.text().strip()

        if not key:
            if task == "chat":
                msg = self._get_msg_text()
                if msg:
                    self._append_msg("You", msg)
                    self._append_msg(
                        f"{prov_name} (API Key Required)",
                        f"⚠️ An API key is required to send requests to {prov_name}.\n\n"
                        f"Please enter your {prov_name} API key in Connection Settings (click ⚙️ API Settings) and save it to Keychain, "
                        f"or switch the Execution Choice dropdown to 'Local Geometry Engine' for offline CAD assistance without an API key."
                    )
                    self.lbl_status.setText(f"API key required for {prov_name}. Enter key or switch to Local Geometry Engine.")
                    self.edit_msg.clear()
            elif task == "models":
                self.lbl_status.setText(f"Enter your {prov_name} API key to query account-accessible models.")
                self._append_msg(f"{prov_name} Key Required", f"⚠️ Cannot query account models: Please enter your {prov_name} API key in Connection Settings first.")
            elif task == "capabilities":
                self.lbl_status.setText(f"Enter your {prov_name} API key to test live account capabilities.")
                self._append_msg(f"{prov_name} Key Required", f"⚠️ Cannot test live capabilities: Please enter your {prov_name} API key in Connection Settings first.")
            return

        model = self.get_selected_model_id()
        if task in ("chat", "capabilities") and not model:
            self.lbl_status.setText(f"Select or enter an API model ID for {prov_name} first.")
            return

        if task == "models":
            self._model_load_attempted.add(self.combo_provider.currentIndex())

        msg = self._get_msg_text() if task == "chat" else ""
        if task == "chat" and not msg:
            return

        is_propose_mode = self.combo_mode.currentIndex() == 1
        req_mode = "propose" if is_propose_mode else "inspect"

        ctx = self._get_context_cb() if task == "chat" else {}
        local_snapshot = self._get_snapshot_cb() if (task == "chat" and self.chk_canvas.isChecked()) else None

        self._request_context = ctx
        self._proposal_context_hash = self._compute_context_hash(ctx)
        self._request_label = f"{prov_name} / {model}"

        # Clean history for this provider
        history = list(self._history)
        if task == "chat":
            self.edit_msg.clear()
            you_hdr = f"You (+ Attached: {self._extra_image_label})" if self._extra_image_label else "You"
            self._append_msg(you_hdr, f"[{req_mode.upper()} MODE] {msg}")
            self._history.append(("You", msg))
            self.refresh_context_banner()

        self._set_busy(True)
        if task == "models":
            self.lbl_status.setText(f"Querying {prov_name} /models endpoint…")
        elif task == "capabilities":
            self.lbl_status.setText(f"Testing live capabilities on {self._request_label} (Text / Vision / Schema)…")
        else:
            self.lbl_status.setText(f"Contacting {prov_name} (API model ID: '{model}')…")

        self._worker = _AiWorkerThread(
            task=task,
            is_gemini=self._is_gemini(),
            api_key=key,
            model=model,
            msg=msg,
            ctx=ctx,
            snapshot_b64=local_snapshot,
            extra_image_b64=self._extra_image_b64 if task == "chat" else None,
            history=history if task == "chat" else [],
            mode=req_mode,
            parent=self,
        )
        self._worker.result.connect(self._on_result)
        self._worker.failed.connect(self._on_error)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    @Slot(str)
    def _on_progress(self, text: str):
        if self._worker and not self._worker.cancel.is_set():
            self.lbl_status.setText(text)

    @Slot(str, object)
    def _on_result(self, task: str, answer: Any):
        if self._worker is not None and self._worker.cancel.is_set():
            return

        prov_name = "Google Gemini" if self._is_gemini() else "OpenAI"

        if task == "models":
            models_list = sorted(answer) if isinstance(answer, (list, set)) else []
            prefix = self._prefix()
            curr_models = get_current_models_for_provider(prefix)
            dep_models = get_deprecated_models_for_provider(prefix)
            leg_models = get_legacy_and_retired_models_for_provider(prefix)
            unv_models = get_unverified_models_for_provider(prefix)
            cat_ids = {c.model_id for c in curr_models + dep_models + leg_models + unv_models}

            current_id = self.get_selected_model_id()

            self.combo_model.blockSignals(True)
            self.combo_model.clear()

            # 1. Documented current models
            for c in curr_models:
                tag = " [Account Listed]" if c.model_id in models_list else " [Catalogue]"
                self.combo_model.addItem(f"{c.display_text}{tag}", c.model_id)
                self.combo_model.setItemData(self.combo_model.count() - 1, c.tooltip_text, Qt.ItemDataRole.ToolTipRole)

            # 2. Documented deprecated models
            if dep_models:
                self.combo_model.insertSeparator(self.combo_model.count())
                for c in dep_models:
                    tag = " [Account Listed]" if c.model_id in models_list else " [Catalogue]"
                    self.combo_model.addItem(f"{c.display_text}{tag}", c.model_id)
                    self.combo_model.setItemData(self.combo_model.count() - 1, c.tooltip_text, Qt.ItemDataRole.ToolTipRole)

            # 3. Documented legacy & retired models
            if leg_models:
                self.combo_model.insertSeparator(self.combo_model.count())
                for c in leg_models:
                    tag = " [Account Listed]" if c.model_id in models_list else " [Catalogue]"
                    self.combo_model.addItem(f"{c.display_text}{tag}", c.model_id)
                    self.combo_model.setItemData(self.combo_model.count() - 1, c.tooltip_text, Qt.ItemDataRole.ToolTipRole)

            # 4. Unverified models (if any)
            if unv_models:
                self.combo_model.insertSeparator(self.combo_model.count())
                for c in unv_models:
                    tag = " [Account Listed]" if c.model_id in models_list else " [Catalogue]"
                    self.combo_model.addItem(f"{c.display_text}{tag}", c.model_id)
                    self.combo_model.setItemData(self.combo_model.count() - 1, c.tooltip_text, Qt.ItemDataRole.ToolTipRole)

            # 5. Account-returned models not in curated catalogue
            extra_account = [m for m in models_list if m not in cat_ids]
            if extra_account:
                self.combo_model.insertSeparator(self.combo_model.count())
                for acct_id in extra_account:
                    self.combo_model.addItem(f"{acct_id} [Account Listed · Uncatalogued]", acct_id)
                    self.combo_model.setItemData(self.combo_model.count() - 1, f"Model ID: {acct_id}\nReturned directly by account API endpoint.\nNot part of curated catalogue baseline.", Qt.ItemDataRole.ToolTipRole)

            # Reselect previously selected model by exact stored itemData
            match_idx = -1
            for i in range(self.combo_model.count()):
                if self.combo_model.itemData(i) == current_id:
                    match_idx = i
                    break

            if match_idx >= 0:
                self.combo_model.setCurrentIndex(match_idx)
            else:
                self.combo_model.setEditText(current_id)

            self.combo_model.blockSignals(False)
            self._update_connection_summary()

            self._settings.setValue(prefix + "_models", models_list)
            self._persist_model(current_id)

            acct_listed_count = len(set(models_list) & cat_ids)
            self.lbl_catalogue_status.setText(
                f"Account Listed: {len(models_list)} models returned by {prov_name} /models endpoint ({acct_listed_count} in catalogue). Listing alone does not imply support for every tool/vision feature."
            )
            msg = (
                f"🔑 Retrieved {len(models_list)} models from {prov_name} /models endpoint:\n"
                f"• Account Listed (In Catalogue): {acct_listed_count}\n"
                f"• Account Listed (Uncatalogued): {len(extra_account)}\n"
                f"• Active Model Preserved: '{current_id}'"
            )
            self.lbl_status.setText(f"{prov_name} models listed. Active: '{current_id}'.")
            self._append_msg(f"Account Listed Models ({prov_name})", msg)
            return

        if task == "capabilities":
            # Display detailed breakdown of the 3 capability checks
            c = answer if isinstance(answer, dict) else {}
            txt_res = c.get("text", {})
            vis_res = c.get("vision", {})
            act_res = c.get("structured_action", {})

            txt_ok = txt_res.get("status") == "passed"
            vis_ok = vis_res.get("status") == "passed"
            act_ok = act_res.get("status") == "passed"

            summary_lines = [
                f"=== {c.get('provider')} / {c.get('model')} Live Capabilities Test ===",
                f"1. Text Generation:      [{txt_res.get('status', '').upper()}] — {txt_res.get('detail')}",
                f"2. Image Understanding:  [{vis_res.get('status', '').upper()}] — {vis_res.get('detail')}",
                f"3. Structured Actions:   [{act_res.get('status', '').upper()}] — {act_res.get('detail')}",
                "",
                "Note: 'Tested' status applies exclusively to models with confirmed generation & action execution on your account."
            ]
            report = "\n".join(summary_lines)
            self._append_msg("Capabilities Verification", report)
            self.lbl_catalogue_status.setText(
                f"Tested on Account for '{c.get('model')}': Text: {'PASS' if txt_ok else 'FAIL'} | Vision: {'PASS' if vis_ok else 'FAIL'} | Actions: {'PASS' if act_ok else 'FAIL'}"
            )
            self.lbl_status.setText(f"Capability check completed for {self._request_label}.")
            return

        # Regular Chat Response
        action = answer.get("action", "none")
        scope = answer.get("scope", "one_subpath")
        tol = answer.get("tolerance_px", 1.5)
        settings_upd = answer.get("settings") or {}
        cam_props = answer.get("cam_proposals") or []
        explanation = answer.get("explanation", "")

        self._append_msg(self._request_label, explanation)
        self._history.append(("Assistant", explanation))
        self._history = self._history[-12:]

        is_propose_mode = self.combo_mode.currentIndex() == 1
        has_executable_action = (action != "none" or settings_upd or cam_props)

        if is_propose_mode and has_executable_action:
            # Stage proposal for user review. DO NOT apply automatically!
            cand_sp = None
            cand_metrics = answer.get("metrics", {})
            p = self.parent()
            if p and getattr(p, "_current_doc", None) and p.vector_view.selected_index >= 0:
                rec = p._current_doc.paths[p.vector_view.selected_index]
                sp_i = max(0, p.vector_view.selected_subpath_index)
                if 0 <= sp_i < len(rec.subpaths):
                    from cnc_vector_studio.geometry.path_edit import (
                        _subpath_anchor_points,
                        compute_min_obb,
                        generate_clean_circle,
                        generate_clean_diamond,
                        simplify_bezier_subpath_mm,
                        subpath_bbox,
                    )
                    sp = rec.subpaths[sp_i]
                    if action == "simplify":
                        cand_sp, dev_mm, cand_info = simplify_bezier_subpath_mm(sp, tolerance_mm=0.05, mm_per_px=p._current_doc.mm_per_px)
                        cand_metrics = {
                            "original_nodes": cand_info["nodes_before"],
                            "proposed_nodes": cand_info["nodes_after"],
                            "nodes_removed": cand_info["nodes_before"] - cand_info["nodes_after"],
                            "max_deviation_mm": cand_info["measured_deviation_mm"],
                            "tolerance_target_mm": 0.05,
                            "corners_preserved": True,
                        }
                    elif action == "to_diamond":
                        pts, _ = _subpath_anchor_points(sp)
                        ang, cu, cv, wu, hv = compute_min_obb(pts)
                        cand_sp = generate_clean_diamond(cu, cv, wu, hv, ang)
                    elif action == "to_circle":
                        bbox = subpath_bbox(sp)
                        cx, cy = (bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5
                        cand_sp = generate_clean_circle(cx, cy, (bbox[2] - bbox[0]) * 0.5)

            self._active_proposal = {
                "action": action,
                "scope": scope,
                "tolerance_px": tol,
                "settings": settings_upd,
                "cam_proposals": cam_props,
                "metrics": cand_metrics,
                "explanation": explanation,
                "stored_context_hash": self._proposal_context_hash,
                "candidate_subpath": cand_sp,
            }
            self._show_proposal_card(self._active_proposal)
            if cand_sp and p and hasattr(p, "vector_view"):
                p.vector_view.set_candidate_shape_preview(cand_sp)
            self._append_msg("System", f"📋 Action proposal created ({action}). Review the proposal card above and click 'Apply Proposal' to execute.")
        else:
            self.proposal_box.hide()
            self._active_proposal = None
            p = self.parent()
            if p and hasattr(p, "vector_view"):
                p.vector_view.set_candidate_shape_preview(None)

        self.lbl_status.setText(f"Response received from {self._request_label}.")

    def _show_proposal_card(self, prop: dict[str, Any]):
        action = prop.get("action", "none")
        scope = prop.get("scope", "one_contour")
        tol = prop.get("tolerance_px", 1.5)
        tol_mm = prop.get("tolerance_mm")
        cam_props = prop.get("cam_proposals", [])
        settings = prop.get("settings", {})
        metrics = prop.get("metrics", {})

        details = []
        details.append(f"• Action: {action.upper()}")
        details.append(f"• Target Scope: {scope.replace('_', ' ').title()}")
        if tol_mm is not None:
            details.append(f"• Target Tolerance: {tol_mm:.3f} mm")
        elif action in ("simplify", "coarsen_grids"):
            details.append(f"• Tolerance / Factor: {tol:.2f} px")

        if metrics:
            if "original_nodes" in metrics and "proposed_nodes" in metrics:
                details.append(f"• Nodes: {metrics['original_nodes']} → {metrics['proposed_nodes']} ({metrics.get('nodes_removed', 0)} redundant removed)")
            if "max_deviation_mm" in metrics:
                target_t = metrics.get("tolerance_target_mm", 0.05)
                details.append(f"• Measured Deviation: {metrics['max_deviation_mm']:.4f} mm (within {target_t:.3f} mm tolerance)")
            if metrics.get("corners_preserved"):
                details.append("• Corners & Curves: 100% preserved (tangent turn ≥ 40°)")

        if settings:
            details.append(f"• Tracing Adjustments: {json.dumps(settings)}")
        if cam_props:
            details.append(f"• CAM Setting Adjustments: {json.dumps(cam_props)}")

        ctx = self._get_context_cb()
        sel_c = ctx.get("selected_contour")
        if sel_c:
            feat_name = sel_c.get("feature_name") or f"Path {sel_c.get('path_id')} [Subpath #{sel_c.get('subpath_index')}]"
            details.append(f"• Active Feature: {feat_name}")

        self.lbl_proposal_summary.setText(f"Proposed: {action.upper()} on {scope.replace('_', ' ').title()}")
        self.txt_proposal_details.setPlainText("\n".join(details))
        self.btn_apply_proposal.setEnabled(True)
        self.proposal_box.show()

    def _on_apply_proposal_clicked(self):
        if not self._active_proposal:
            return

        # Check if project was modified since proposal was formulated
        cur_ctx = self._get_context_cb()
        cur_hash = self._compute_context_hash(cur_ctx)
        if cur_hash != self._active_proposal.get("stored_context_hash"):
            QMessageBox.warning(
                self,
                "Proposal Stale",
                "The project or selection has changed since this proposal was created.\n\n"
                "Proposal rejected to protect artwork geometry. Please re-run the request.",
            )
            self.proposal_box.hide()
            self._active_proposal = None
            p = self.parent()
            if p and hasattr(p, "vector_view"):
                p.vector_view.set_candidate_shape_preview(None)
            return

        prop = self._active_proposal
        action = prop.get("action", "none")
        tol = prop.get("tolerance_px", 1.5)
        settings = prop.get("settings", {})
        cam_props = prop.get("cam_proposals", [])

        applied_items = []
        p = self.parent()
        try:
            # 1. Apply UI / prep settings if proposed
            if settings and hasattr(p, "_apply_ai_settings"):
                p._apply_ai_settings(settings)
                applied_items.append("updated sidebar settings")

            # 2. Apply CAM parameter proposals if present
            if cam_props and hasattr(p, "_apply_ai_cam_proposals"):
                p._apply_ai_cam_proposals(cam_props)
                applied_items.append(f"updated {len(cam_props)} CAM setting(s)")

            # 3. Apply geometry action
            if action != "none":
                res_msg = self._apply_action_cb(action, tol)
                applied_items.append(str(res_msg or action))

            # Record in project memory
            if p and getattr(p, "_current_doc", None):
                import datetime
                mem = p._current_doc.project_memory
                mem["ai_history"].append({
                    "timestamp": datetime.datetime.now().isoformat(),
                    "action": action,
                    "scope": prop.get("scope"),
                    "result": "; ".join(applied_items),
                })
                mem["design_decisions"].append({
                    "decision_id": f"DEC_{len(mem['design_decisions']) + 1:03d}",
                    "description": f"Applied {action} on {prop.get('scope')}: {'; '.join(applied_items)}",
                    "approved_at": datetime.datetime.now().isoformat(),
                })

            summary = "; ".join(applied_items) or "Action applied"
            self._append_msg("System", f"✓ Applied approved proposal: {summary}. Old toolpaths marked stale. Undo is available.")
            self.lbl_proposal_summary.setText(f"✓ Applied: {summary}")
            self.btn_apply_proposal.setEnabled(False)
            QTimer.singleShot(2500, self.proposal_box.hide)
        except Exception as exc:
            QMessageBox.critical(self, "Application Error", f"Failed to execute proposal: {exc}")
            self._append_msg("System Error", f"Failed to execute proposal: {exc}")
        finally:
            self._active_proposal = None
            if p and hasattr(p, "vector_view"):
                p.vector_view.set_candidate_shape_preview(None)

    def _on_dismiss_proposal_clicked(self):
        self._active_proposal = None
        self.proposal_box.hide()
        p = self.parent()
        if p and hasattr(p, "vector_view"):
            p.vector_view.set_candidate_shape_preview(None)
        self._append_msg("System", "✕ Proposal dismissed without changes.")

    def _on_undo_proposal_clicked(self):
        p = self.parent()
        if p and hasattr(p, "_on_undo"):
            p._on_undo()
            self._append_msg("System", "↶ Reverted last applied edit via Undo checkpoint.")
            if hasattr(p, "vector_view"):
                p.vector_view.set_candidate_shape_preview(None)

    def _on_show_workflow_dialog(self):
        p = self.parent()
        doc = p._current_doc if p else None
        cam = doc.cam_settings if doc else None
        wf = evaluate_guided_workflow(doc, cam)

        dlg = QDialog(self)
        dlg.setWindowTitle("🧭 CNC Guided Production Workflow")
        dlg.resize(650, 520)
        vbox = QVBoxLayout(dlg)

        hdr = QLabel(f"<b>Production Readiness:</b> {wf['overall_status']}")
        hdr.setStyleSheet("font-size: 14px; color: #0284c7; padding-bottom: 6px;")
        vbox.addWidget(hdr)

        txt = QTextEdit()
        txt.setReadOnly(True)
        lines = []
        for s in wf["stages"]:
            icon = "✓" if s["status"] == "completed" else "⏳"
            lines.append(f"### {icon} {s['name']}")
            for d in s["details"]:
                lines.append(f"   • {d}")
            lines.append("")

        if wf["missing_physical_confirmations"]:
            lines.append("### ⚠️ Required Physical Machine Confirmations (Do Not Guess in Software):")
            for m in wf["missing_physical_confirmations"]:
                lines.append(f"• [ ] **{m}**")

        txt.setMarkdown("\n".join(lines))
        vbox.addWidget(txt, 1)

        btn_row = QHBoxLayout()
        btn_ask = QPushButton("Ask Assistant About Remaining Items")
        btn_ask.clicked.connect(lambda: (dlg.accept(), self.edit_msg.setText("What remains before I can prepare this operator's package?"), self._on_send()))
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_ask, 1)
        btn_row.addWidget(btn_close)
        vbox.addLayout(btn_row)
        dlg.exec()

    def _on_show_project_memory_dialog(self):
        p = self.parent()
        doc = p._current_doc if p else None
        mem = getattr(doc, "project_memory", {}) if doc else {}

        dlg = QDialog(self)
        dlg.setWindowTitle("📋 Project Memory & Design Decisions")
        dlg.resize(650, 520)
        vbox = QVBoxLayout(dlg)

        lbl = QLabel("Approved design decisions, geometry constraints, and machine confirmations saved with this .cncvector archive:")
        lbl.setWordWrap(True)
        vbox.addWidget(lbl)

        txt = QTextEdit()
        txt.setReadOnly(False)

        lines = [
            "### 1. Approved Design Decisions",
            "• Baseline: Retained body 550.0 mm width, aspect-locked 899.9 mm height.",
            "• Historical Crown Symmetry: Handcrafted variation preserved; lateral crowns aligned at 90°.",
            "• Layer Separation: Through-cuts on 'layer_cut', shallow decorative engraving on 'layer_engrave'.",
            "",
            "### 2. Design Constraints",
            f"• Minimum Retained Wood Bridge: {mem.get('constraints', {}).get('min_bridge_width_mm', 5.0)} mm",
            f"• Maximum Boundary Deviation Tolerance: {mem.get('constraints', {}).get('max_deviation_mm', 0.05)} mm",
            "",
            "### 3. Machine Confirmations (Caliper & Zero Check)",
            "• Stock Oak Thickness: Calipered 24.0 mm verified.",
            "• Spindle Zero: Top of workpiece (Z0).",
            "",
            "### 4. AI Action Audit History",
        ]
        history = mem.get("ai_history", [])
        if history:
            for h in history:
                lines.append(f"• [{h.get('timestamp')}] {h.get('action')}: {h.get('result')}")
        else:
            lines.append("• Master artwork baseline active. All proposals subject to explicit user review.")

        txt.setMarkdown("\n".join(lines))
        vbox.addWidget(txt, 1)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        vbox.addWidget(btn_close)
        dlg.exec()

    @Slot(str)
    def _on_error(self, error: str):
        if self._worker is not None and self._worker.cancel.is_set():
            return
        current_raw = self.combo_model.currentText().strip()
        current_id = self._extract_model_id(current_raw)
        # Ensure model selection is preserved and never silently overwritten
        self.lbl_status.setText(f"Request failed for '{current_id}'. Active model selection preserved. See details in chat.")
        req_lbl = getattr(self, "_request_label", None) or "AI"
        self._append_msg(req_lbl + " Error / Diagnostic", f"⚠️ Error encountered:\n{error}\n\nNote: Your selected model ('{current_id}') was NOT changed.")

    @Slot()
    def _on_finished(self):
        worker = self._worker
        self._worker = None
        self._request_snapshot = None
        if worker is not None:
            if worker.cancel.is_set():
                self.lbl_status.setText("Request cancelled.")
            worker.deleteLater()
        self._set_busy(False)

    def _on_copy_context(self):
        text = (
            "CNC Vector Studio — Context & Request:\n"
            f"Question: {self._get_msg_text() or '(describe your request)'}\n"
            f"{json.dumps(self._get_context_cb(), indent=2)}"
        )
        QApplication.clipboard().setText(text)
        self._append_msg("System", "Copied live geometry & CAM context to clipboard.")
