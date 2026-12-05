"""Application entrypoint for CNC Vector Studio."""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication

from cnc_vector_studio.ui.main_window import MainWindow


class _CNCVectorApplication(QApplication):
    """QApplication subclass that handles macOS Finder/open -a FileOpen events."""

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        self._main_window: MainWindow | None = None
        self._pending_files: list[Path] = []

    def bind_window(self, window: MainWindow) -> None:
        self._main_window = window
        for p in self._pending_files:
            window.open_initial_image(p)
        self._pending_files.clear()

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.FileOpen:
            file_str = getattr(event, "file", lambda: "")()
            if file_str:
                p = Path(file_str)
                if self._main_window is not None:
                    self._main_window.open_initial_image(p)
                else:
                    self._pending_files.append(p)
                return True
        return super().event(event)


def main() -> int:
    """Launch the CNC Vector Studio desktop application."""
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--open", dest="open_path", default=None)
    parser.add_argument("--solid3d", action="store_true", default=False)
    args, qt_args = parser.parse_known_args(sys.argv[1:])

    # Also pick up any positional file path (.cncvector, .svg, .png, .jpg, .dxf)
    open_target = args.open_path
    clean_qt_args: list[str] = []
    for a in qt_args:
        if not a.startswith("-") and Path(a).exists() and open_target is None:
            open_target = a
        else:
            clean_qt_args.append(a)

    # Set application identity prior to QApplication construction for macOS Cocoa integration
    QCoreApplication.setApplicationName("CNC Vector Studio")
    QCoreApplication.setOrganizationName("CNC Vector Studio")
    QCoreApplication.setOrganizationDomain("com.cncvectorstudio.app")

    app = _CNCVectorApplication([sys.argv[0], *clean_qt_args])
    app.setApplicationName("CNC Vector Studio")
    app.setApplicationDisplayName("CNC Vector Studio")
    app.setOrganizationName("CNC Vector Studio")
    app.setOrganizationDomain("com.cncvectorstudio.app")
    window = MainWindow()
    window.show()
    app.bind_window(window)
    if open_target:
        p = Path(open_target)
        QTimer.singleShot(80, lambda: window.open_initial_image(p, show_solid_3d=bool(args.solid3d)))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

