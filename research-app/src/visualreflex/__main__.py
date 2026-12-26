"""Run VisualReflex Studio from a checkout."""
import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from . import __version__
from .ui.theme import apply_theme
from .ui.window import Studio


def main():
    parser = argparse.ArgumentParser(description="VisualReflex Studio")
    parser.add_argument("project", type=Path, nargs="?", help="기존 프로젝트 폴더")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("VisualReflex Studio")
    app.setOrganizationName("VisualReflex")
    app.setApplicationVersion(__version__)
    apply_theme(app)
    window = Studio()
    window.show()
    if args.project:
        window.open_project(args.project)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
