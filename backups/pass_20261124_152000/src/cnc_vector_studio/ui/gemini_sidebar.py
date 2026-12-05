"""Optional AI sidebar with explicit model selection and background requests."""
from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QBuffer, QIODevice, QSettings, QThread, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)
from cnc_vector_studio.ai.app_knowledge import offline_help_answer
from cnc_vector_studio.ai.gemini_helper import (
    GeminiAssistantError, ask_gemini_for_action, ask_openai_for_action, list_models,
)


class _AiWorkerThread(QThread):
    result = Signal(str, object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, *, task: str, is_gemini: bool, api_key: str, model: str,
                 msg: str = "", ctx: dict | None = None, snapshot_b64=None,
                 extra_image_b64=None, history=None, parent=None):
        super().__init__(parent)
        self.task, self.is_gemini = task, is_gemini
        self.api_key, self.model = api_key, model
        self.msg, self.ctx = msg, ctx or {}
        self.snapshot_b64, self.extra_image_b64 = snapshot_b64, extra_image_b64
        self.history = history or []
        self.cancel = threading.Event()

    def run(self):
        try:
            if self.task == "models":
                answer = list_models(self.api_key, self.is_gemini, self.cancel, self.progress.emit)
            else:
                ask = ask_gemini_for_action if self.is_gemini else ask_openai_for_action
                answer = ask(self.api_key, self.msg, self.ctx, self.snapshot_b64, self.history,
                             model=self.model, extra_image_b64=self.extra_image_b64,
                             cancel=self.cancel, progress=self.progress.emit)
            if not self.cancel.is_set():
                self.result.emit(self.task, answer)
        except GeminiAssistantError as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))
        except Exception as exc:
            # Never include arbitrary exception data, which may contain credentials.
            if not self.cancel.is_set():
                self.failed.emit(f"Unexpected response ({type(exc).__name__}). No edit was applied.")
        finally:
            self.api_key = ""
            self.snapshot_b64 = None


class GeminiSidebarDock(QDockWidget):
    def __init__(self, get_context_cb: Callable[[], dict],
                 get_snapshot_cb: Callable[[], str | None],
                 apply_action_cb: Callable[[str, float], None], parent=None, *, settings=None):
        super().__init__("AI & App Assistant (Gemini / GPT)", parent)
        self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea | Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setMinimumWidth(350)
        self._get_context_cb = get_context_cb
        self._get_snapshot_cb = get_snapshot_cb
        self._apply_action_cb = apply_action_cb
        self._settings = settings if settings is not None else QSettings("CNCVectorStudio", "Assistant")
        self._history: list[tuple[str, str]] = []
        self._worker = None
        self._provider = 0
        self._session_keys: dict[int, str] = {}
        self._model_load_attempted: set[int] = set()
        self._request_context = {}
        self._request_snapshot = None
        self._request_label = ""
        self._extra_image_b64: str | None = None
        self._extra_image_label: str = ""
        self._build_ui()

    def _build_ui(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        self.lbl_ctx = QLabel("Pin: none | Path: none | Selected nodes: 0")
        self.lbl_ctx.setWordWrap(True)
        layout.addWidget(self.lbl_ctx)
        self.chat_log = QTextEdit()
        self.chat_log.setReadOnly(True)
        self.chat_log.setPlainText(
            "Ask about the app offline, or choose a provider and API model below. "
            "Send uploads your question and geometry context to that provider. "
            "Attach canvas includes the vector preview, not your whole screen."
        )
        layout.addWidget(self.chat_log, 1)
        row = QHBoxLayout()
        self.edit_msg = QLineEdit()
        self.edit_msg.setPlaceholderText("Ask about your artwork or an app control…")
        self.edit_msg.returnPressed.connect(self._on_send)
        self.btn_send = QPushButton("Send")
        self.btn_send.clicked.connect(self._on_send)
        row.addWidget(self.edit_msg, 1)
        row.addWidget(self.btn_send)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.chk_canvas = QCheckBox("Attach canvas")
        self.chk_canvas.setChecked(True)
        row.addWidget(self.chk_canvas)
        self.btn_attach_img = QPushButton("Attach Screenshot…")
        self.btn_attach_img.setToolTip("Attach a screenshot or reference image file for Gemini/GPT to inspect.")
        self.btn_attach_img.clicked.connect(self._on_attach_image)
        row.addWidget(self.btn_attach_img)
        self.btn_paste_img = QPushButton("Paste Clipboard")
        self.btn_paste_img.setToolTip("Attach a screenshot directly from your macOS clipboard.")
        self.btn_paste_img.clicked.connect(self._on_paste_clipboard_image)
        row.addWidget(self.btn_paste_img)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_request)
        row.addWidget(self.btn_cancel)
        layout.addLayout(row)
        self.lbl_attached_img = QLabel("Attached image: none")
        self.lbl_attached_img.setStyleSheet("color: #00aaff; font-size: 11px;")
        layout.addWidget(self.lbl_attached_img)
        copy = QPushButton("Copy question + geometry context")
        copy.clicked.connect(self._on_copy_context)
        layout.addWidget(copy)
        row = QHBoxLayout()
        row.addWidget(QLabel("Provider:"))
        self.combo_provider = QComboBox()
        self.combo_provider.addItems(["Gemini (Google)", "OpenAI (GPT)"])
        self.combo_provider.currentIndexChanged.connect(self._on_provider_changed)
        row.addWidget(self.combo_provider, 1)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Model:"))
        self.combo_model = QComboBox()
        self.combo_model.setEditable(True)
        self.combo_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo_model.lineEdit().setPlaceholderText("Refresh models or enter an API model ID")
        self.combo_model.currentTextChanged.connect(self._persist_model)
        row.addWidget(self.combo_model, 1)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.btn_models = QPushButton("Refresh models")
        self.btn_models.clicked.connect(lambda: self._start_request("models"))
        self.btn_test = QPushButton("Test connection")
        self.btn_test.setToolTip("Sends a small text request to the selected model. No artwork. API charges may apply.")
        self.btn_test.clicked.connect(lambda: self._start_request("test"))
        row.addWidget(self.btn_models)
        row.addWidget(self.btn_test)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.edit_key = QLineEdit()
        self.edit_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_key.textChanged.connect(self._persist_key)
        self.edit_key.editingFinished.connect(self._ensure_models)
        self.chk_remember = QCheckBox("Save key")
        self.chk_remember.setToolTip("Stored in local application settings, not an encrypted password vault.")
        self.chk_remember.toggled.connect(self._persist_key)
        row.addWidget(self.edit_key, 1)
        row.addWidget(self.chk_remember)
        layout.addLayout(row)
        self.lbl_key_status = QLabel()
        self.lbl_key_status.setWordWrap(True)
        layout.addWidget(self.lbl_key_status)
        self.lbl_status = QLabel("Ready. Refresh models to check API access.")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)
        note = QLabel("Use API model IDs, not app picker names. A listed model may not support "
                      "image input or this API endpoint. Test connection checks text generation only.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #888888; font-size: 11px;")
        layout.addWidget(note)
        index = str(self._settings.value("provider", "0"))
        self.combo_provider.blockSignals(True)
        self.combo_provider.setCurrentIndex(1 if index == "1" else 0)
        self.combo_provider.blockSignals(False)
        self._provider = self.combo_provider.currentIndex()
        self._load_provider()
        self.setWidget(root)

    def _prefix(self):
        return "gemini" if self._provider == 0 else "openai"

    def _persist_key(self):
        key = self.edit_key.text().strip()
        self._session_keys[self._provider] = key
        name = self._prefix() + "_api_key"
        if self.chk_remember.isChecked() and key:
            self._settings.setValue(name, key)
        else:
            self._settings.remove(name)
        self._settings.sync()
        if self._settings.status() != QSettings.Status.NoError:
            self.lbl_key_status.setText("Could not update saved key; the key remains usable this session.")
        else:
            self.lbl_key_status.setText("Key saved in local settings." if self.chk_remember.isChecked() and key
                                        else "Key not saved by the app.")

    def _persist_model(self, model):
        self._settings.setValue(self._prefix() + "_model", model.strip())
        self._settings.sync()

    def _load_provider(self):
        prefix = self._prefix()
        saved = str(self._settings.value(prefix + "_api_key", "") or "")
        env = os.environ.get("GEMINI_API_KEY" if self._provider == 0 else "OPENAI_API_KEY", "")
        key = self._session_keys.get(self._provider, saved or env)
        self.edit_key.blockSignals(True)
        self.chk_remember.blockSignals(True)
        self.edit_key.setText(key)
        self.chk_remember.setChecked(bool(saved))
        self.edit_key.blockSignals(False)
        self.chk_remember.blockSignals(False)
        self.edit_key.setPlaceholderText("Gemini API key" if self._provider == 0 else "OpenAI API key")
        self.lbl_key_status.setText("Loaded saved key." if saved else "Key not saved by the app.")
        self.combo_model.blockSignals(True)
        self.combo_model.clear()
        cached = self._settings.value(prefix + "_models", [])
        if isinstance(cached, str):
            cached = [cached] if cached else []
        if isinstance(cached, list):
            self.combo_model.addItems([m for m in cached if isinstance(m, str)])
        self.combo_model.setCurrentIndex(-1)
        saved_m = str(self._settings.value(prefix + "_model", "") or "")
        if self._provider == 0 and (
            not saved_m
            or saved_m.startswith("gemini-2.")
            or saved_m.startswith("gemini-4-")
        ):
            saved_m = "gemini-flash-lite-latest"
            self._settings.setValue(prefix + "_model", saved_m)
        self.combo_model.setEditText(saved_m)
        self.combo_model.blockSignals(False)

    def _on_provider_changed(self, index):
        self._session_keys[self._provider] = self.edit_key.text().strip()
        self._provider = index
        self._settings.setValue("provider", str(index))
        self._settings.sync()
        self._history.clear()
        self._load_provider()
        self.lbl_status.setText("Provider changed. Refresh models or enter a model ID.")
        QTimer.singleShot(0, self._ensure_models)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._ensure_models)

    def _ensure_models(self):
        if (self.isVisible() and not self.has_active_request()
                and self.edit_key.text().strip() and self.combo_model.count() == 0
                and self._provider not in self._model_load_attempted):
            self._start_request("models")

    @staticmethod
    def _initial_model(models, is_gemini):
        # A visible initial suggestion, not a fallback for a failed chosen model.
        excluded = ("embedding", "audio", "tts", "image", "realtime", "live",
                    "transcrib", "video", "robotics", "computer-use", "research")
        candidates = [m for m in models if not any(word in m.lower() for word in excluded)]
        candidates = [m for m in candidates if m.startswith("gemini-")] if is_gemini else [
            m for m in candidates if m.startswith("gpt-") or m.startswith(("o1", "o3", "o4"))]
        if is_gemini:
            for fast_pref in (
                "gemini-flash-lite-latest",
                "gemini-3.5-flash-lite",
                "gemini-3.8-flash",
                "gemini-3.7-flash",
                "gemini-flash-latest",
            ):
                if fast_pref in candidates:
                    return fast_pref
        preferred = "flash" if is_gemini else "mini"
        return next((m for m in candidates if preferred in m and "preview" not in m),
                    candidates[0] if candidates else "")

    def refresh_context_banner(self):
        ctx = self._get_context_cb()
        reg = ctx.get("region_mm")
        reg_str = f" | Box: {reg}" if reg else ""
        self.lbl_ctx.setText(
            f"Pin: {ctx.get('pin_mm') or 'none'}{reg_str} | Path: {ctx.get('path_id', 'none')} | "
            f"Selected nodes: {ctx.get('selected_nodes_count', 0)}"
        )

    def _encode_qimage(self, img: QImage, label: str) -> None:
        if img.isNull():
            return
        scaled = img.scaled(
            512, 512, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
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
        if img.isNull():
            md = cb.mimeData()
            if md is not None and md.hasUrls():
                for u in md.urls():
                    if u.isLocalFile():
                        cand = QImage(u.toLocalFile())
                        if not cand.isNull():
                            img = cand
                            self._encode_qimage(img, Path(u.toLocalFile()).name)
                            return
        if not img.isNull():
            self._encode_qimage(img, "Clipboard Screenshot")
        else:
            self.lbl_attached_img.setText(
                "Clipboard has no image (use Cmd+Ctrl+Shift+4 or copy an image file in Finder)."
            )

    def _append_msg(self, sender, text):
        # Provider text is plain text, never interpreted as rich-text markup.
        cursor = self.chat_log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(f"\n\n[{sender}]\n{text}")
        self.chat_log.setTextCursor(cursor)
        self.chat_log.ensureCursorVisible()

    def has_active_request(self):
        return self._worker is not None

    def cancel_request(self):
        if self._worker is not None:
            self._worker.cancel.set()
            self.lbl_status.setText("Cancelling; waiting for the current network call (up to 30s). No edit will be applied.")
            self.btn_cancel.setEnabled(False)

    def _set_busy(self, busy):
        for control in (self.btn_send, self.btn_models, self.btn_test, self.combo_provider,
                        self.combo_model, self.edit_key, self.chk_remember, self.chk_canvas):
            control.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.btn_send.setText("Working…" if busy else "Send")

    def _on_send(self):
        self._start_request("chat")

    def _start_request(self, task):
        if self.has_active_request():
            return
        msg = self.edit_msg.text().strip() if task == "chat" else "Reply with action none and explanation Connection successful."
        if task == "chat" and not msg:
            return
        key = self.edit_key.text().strip()
        if not key:
            if task == "chat":
                self._append_msg("You", msg)
                self._append_msg("Offline Assistant", offline_help_answer(msg))
                self.edit_msg.clear()
            else:
                self.lbl_status.setText("Enter an API key for the selected provider first.")
            return
        model = self.combo_model.currentText().strip()
        if task != "models" and not model:
            self._append_msg("System", "No model selected. Loading available models now; "
                             "your question stays in the input. Confirm the selected model, then press Send.")
            self._start_request("models")
            return
        if task == "models":
            self._model_load_attempted.add(self._provider)
        self._persist_key()
        self._persist_model(model)
        ctx = self._get_context_cb() if task == "chat" else {}
        local_snapshot = self._get_snapshot_cb() if task == "chat" else None
        snap = local_snapshot if self.chk_canvas.isChecked() else None
        self._request_context = ctx
        # Retain a local comparison even when the user does not upload the canvas.
        self._request_snapshot = local_snapshot
        self._request_label = ("Gemini" if self._provider == 0 else "OpenAI") + f" / {model}"
        history = list(self._history)
        if task == "chat":
            self.edit_msg.clear()
            you_hdr = f"You (+ Attached: {self._extra_image_label})" if self._extra_image_label else "You"
            self._append_msg(you_hdr, msg)
            self._history.append(("You", msg))
            self.refresh_context_banner()
        self._set_busy(True)
        self.lbl_status.setText("Loading API models…" if task == "models" else f"Contacting {self._request_label}…")
        self._worker = _AiWorkerThread(task=task, is_gemini=self._provider == 0,
                                       api_key=key, model=model, msg=msg, ctx=ctx,
                                       snapshot_b64=snap,
                                       extra_image_b64=self._extra_image_b64 if task == "chat" else None,
                                       history=history if task == "chat" else [], parent=self)
        self._worker.result.connect(self._on_result)
        self._worker.failed.connect(self._on_error)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    @Slot(str)
    def _on_progress(self, text):
        if self._worker and not self._worker.cancel.is_set():
            self.lbl_status.setText(text)

    @Slot(str, object)
    def _on_result(self, task, answer):
        if self._worker is None or self._worker.cancel.is_set():
            return
        if task == "models":
            current = self.combo_model.currentText().strip()
            self.combo_model.blockSignals(True)
            self.combo_model.clear()
            self.combo_model.addItems(answer)
            self.combo_model.setCurrentIndex(-1)
            selected = current or self._initial_model(answer, self._provider == 0)
            self.combo_model.setEditText(selected)
            self.combo_model.blockSignals(False)
            self._settings.setValue(self._prefix() + "_models", answer)
            self._persist_model(selected)
            if answer:
                message = (f"Loaded {len(answer)} models. Selected: {selected}. "
                           "You can change it in Model, then press Send." if selected else
                           f"Loaded {len(answer)} models. Choose a text/image model in the Model dropdown, then press Send.")
            else:
                message = "No models returned. Check API access or enter an API model ID manually."
            self.lbl_status.setText(message)
            self._append_msg("System", message)
            return
        if task == "test":
            self.lbl_status.setText(f"Connected: {self._request_label}. Text generation succeeded; image support not yet checked.")
            return
        action = answer.get("action", "none")
        settings_upd = answer.get("settings") or {}
        explanation = answer.get("explanation", "")
        self._append_msg(self._request_label, explanation)
        self._history.append(("Assistant", explanation))
        self._history = self._history[-12:]
        if action != "none" or settings_upd:
            stale = self._request_context != self._get_context_cb()
            if stale:
                self._append_msg("System", "Artwork or selection changed while waiting. Suggested edit was not applied; ask again.")
            else:
                try:
                    if settings_upd and hasattr(self.parent(), "_apply_ai_settings"):
                        self.parent()._apply_ai_settings(settings_upd)
                    action_detail = ""
                    if action != "none":
                        res_detail = self._apply_action_cb(action, answer.get("tolerance_px", 1.5))
                        action_detail = str(res_detail or action)
                    applied_msg = []
                    if settings_upd:
                        applied_msg.append(f"updated sidebar ({', '.join(f'{k}={v}' for k, v in settings_upd.items())})")
                    if action_detail:
                        applied_msg.append(action_detail)
                    self._append_msg("System", f"Applied: {'; '.join(applied_msg)}. Inspect the result; Undo is available.")
                except Exception:
                    self._append_msg("System", "The editor could not complete that action. Inspect your selection and try again.")
        self.lbl_status.setText(f"Response received from {self._request_label}.")

    @Slot(str)
    def _on_error(self, error):
        if self._worker is not None and not self._worker.cancel.is_set():
            self.lbl_status.setText("Request failed. See the diagnostic in the conversation.")
            self._append_msg(self._request_label + " Error", error)

    @Slot()
    def _on_finished(self):
        worker = self._worker
        self._worker = None
        self._request_snapshot = None
        if worker is not None:
            if worker.cancel.is_set():
                self.lbl_status.setText("Request cancelled. Ready.")
            worker.deleteLater()
        self._set_busy(False)

    def _on_copy_context(self):
        text = ("CNC Vector Studio — Context & Request:\n"
                f"Question: {self.edit_msg.text().strip() or '(describe your request)'}\n"
                f"{json.dumps(self._get_context_cb(), indent=2)}")
        QApplication.clipboard().setText(text)
        self._append_msg("System", "Copied question and geometry context to clipboard.")
