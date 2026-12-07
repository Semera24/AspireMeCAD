"""Persistent last-used folder memory for file Open / Save / Import / Export dialogs."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings


def _settings() -> QSettings:
    return QSettings("CNCVectorStudio", "CNCVectorStudio")


def get_last_dialog_dir(category: str = "general", fallback: Path | str | None = None) -> str:
    """Return the last used directory for `category`, falling back to shared last_dir or `fallback`."""
    s = _settings()
    for key in (f"dialog_dirs/{category}", "dialog_dirs/last_any"):
        val = str(s.value(key, "") or "").strip()
        if val:
            p = Path(val)
            if p.exists() and p.is_dir():
                return str(p)
    if fallback is not None:
        fp = Path(fallback)
        cand = fp if fp.is_dir() else fp.parent
        if cand.exists() and cand.is_dir():
            return str(cand)
    return str(Path.home())


def remember_dialog_dir(category: str, chosen_path: str | Path | None) -> None:
    """Persist the directory of `chosen_path` for `category` and as the shared last_any folder."""
    if not chosen_path:
        return
    p = Path(chosen_path)
    d = p if p.is_dir() else p.parent
    if not d.exists() or not d.is_dir():
        return
    s = _settings()
    s.setValue(f"dialog_dirs/{category}", str(d))
    s.setValue("dialog_dirs/last_any", str(d))
    s.sync()

