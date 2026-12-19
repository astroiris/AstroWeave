import os
import sys

from . import VERSION


def desktop(argv, config=None):
    if sys.platform.startswith("linux") and not any(os.environ.get(key) for key in
                                                     ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        print("未找到图形会话。可在终端运行 astrow 继续操作。", file=sys.stderr)
        return 1

    from PyQt6.QtWidgets import QApplication

    from .cli import settings_for
    from .ui import icon
    from .window import MainWindow

    app = QApplication(argv)
    app.setStyle("Fusion")
    app.setOrganizationName("AstroWeave")
    app.setApplicationName("AstroWeave")
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("astroweave")
    app.setWindowIcon(icon("brand"))
    window = MainWindow(settings_for(config))
    window.show()
    return app.exec()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--terminal":
        from .cli import main as terminal

        return terminal(argv[1:])
    if argv and argv[0] in ("-h", "--help", "--version", "-desk"):
        from .cli import main as terminal

        return terminal(argv)
    return desktop([sys.argv[0], *argv])


if __name__ == "__main__":
    raise SystemExit(main())
