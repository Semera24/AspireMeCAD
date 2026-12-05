"""Application entrypoint for CNC Vector Studio."""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from cnc_vector_studio.ui.main_window import MainWindow


def main() -> int:
    """Launch the CNC Vector Studio desktop application."""
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--open", dest="open_path", default=None)
    args, qt_args = parser.parse_known_args(sys.argv[1:])

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("CNC Vector Studio")
    window = MainWindow()
    window.show()
    if args.open_path:
        window.open_initial_image(Path(args.open_path))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

