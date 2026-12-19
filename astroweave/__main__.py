import sys

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from . import VERSION
from .window import MainWindow
from .ui import icon


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setOrganizationName("AstroWeave")
    app.setApplicationName("AstroWeave")
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("astroweave")
    app.setWindowIcon(icon("brand"))
    window = MainWindow(QSettings())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
