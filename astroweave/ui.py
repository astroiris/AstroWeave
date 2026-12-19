from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from . import ASSETS

ACCENT = "#91bbd8"
TEXT = "#e5e8ed"
MUTED = "#a5aeb9"

STYLE = """
QWidget { background: #24272d; color: #e5e8ed; }
QLabel, QCheckBox { background: transparent; }
QWidget#imageWorkspace, QWidget#emptyWorkspace { background: #181a1e; }
QWidget#emptyWorkspace QPushButton#primary { padding: 6px 18px; }
QMenuBar { background: #272a30; padding: 1px 6px; border-bottom: 1px solid #141619; }
QMenuBar::item { padding: 5px 11px; }
QMenuBar::item:selected, QMenu::item:selected { background: #384853; }
QMenu { background: #2a2d34; border: 1px solid #4b535d; padding: 4px; }
QMenu::item { padding: 5px 25px 5px 22px; }
QMenu::separator { height: 1px; margin: 3px 6px; background: #424850; }
QMenu::item:disabled { color: #9ba2ad; background: transparent; }
QToolBar#mainToolbar { background: #30343b; border: 0; border-bottom: 1px solid #131518;
                        padding: 3px 7px; spacing: 4px; }
QToolBar::separator { background: #4c525c; width: 1px; margin: 4px 5px; }
QDockWidget { color: #e5e8ed; font-weight: 600; titlebar-close-icon: url("@ASSETS@/dock-close.png");
              dockwidget-close-icon: url("@ASSETS@/dock-close.png");
              titlebar-normal-icon: url("@ASSETS@/dock-float.png"); }
QDockWidget::title { text-align: left; background: #30343a; border-bottom: 1px solid #15181b;
                     padding: 5px 46px 5px 9px; }
QDockWidget::close-button, QDockWidget::float-button {
    border: 0; border-radius: 3px; padding: 1px; icon-size: 17px;
}
QDockWidget::close-button:hover, QDockWidget::float-button:hover { background: #49515d; }
QDockWidget::close-button:hover { background: #633f46; }
QMainWindow::separator { background: #15171b; width: 5px; height: 5px; }
QMainWindow::separator:hover { background: #526c7e; }
QStatusBar { background: #292c32; border-top: 1px solid #141619; padding: 2px 5px; }
QStatusBar::item { border: 0; }
QPushButton, QToolButton, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: #30343c;
    border: 1px solid #454c56;
    border-radius: 3px;
    padding: 4px 8px;
    selection-background-color: #38536a;
}
QPushButton:hover, QToolButton:hover, QComboBox:hover { background: #3a414b; border-color: #596878; }
QPushButton:focus, QToolButton:focus, QComboBox:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QLineEdit:focus { border-color: #91bbd8; }
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled { color: #9199a4; border-color: #373d46; }
QToolBar QToolButton { background: transparent; border-color: transparent; padding: 4px 7px; }
QToolBar QToolButton:hover, QToolBar QToolButton:focus { background: #414953; border-color: #647889; }
QPushButton#primary { background: #36566d; border-color: #6c98b3; color: #f1f5f8; font-weight: 600; }
QPushButton#primary:hover { background: #446e88; }
QPushButton#primary:disabled { background: #2c343d; border-color: #404b55; color: #a3aab2; }
QPushButton#process {
    text-align: left; background: transparent; border: 1px solid transparent; padding: 4px 9px;
}
QPushButton#process:hover, QPushButton#process:focus { background: #343b44; border-color: #536271; }
QPushButton#process:checked { background: #324757; border-color: #5d8097; color: #ecf4fa; }
QPushButton#closeParameters { padding: 1px 6px; }
QStackedWidget { border: 0; }
QTabWidget::pane { border: 0; }
QTabBar::tab { background: #292c32; color: #b2bac5; border: 1px solid #181a1d;
               padding: 5px 10px; margin-right: 1px; }
QTabBar::tab:selected { background: #343e49; border-top: 2px solid #88afcb; color: #f0f3f7; }
QTabBar::tab:hover { background: #3a434d; }
QTabBar QToolButton { padding: 0; }
QComboBox#previewMode { padding-left: 6px; }
QComboBox QAbstractItemView { background: #2b2f36; selection-background-color: #38536a; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator { width: 13px; height: 13px; background: #292e36; border: 1px solid #75828e; border-radius: 2px; }
QCheckBox::indicator:checked { background: #83aec9; border-color: #c2ddeb; }
QCheckBox:focus { color: #c7dfef; }
QTreeWidget#library, QPlainTextEdit { background: #1d2025; border: 1px solid #373e47;
                                      selection-background-color: #344e62; }
QTreeWidget#library::item { min-height: 23px; }
QHeaderView::section { background: #2c3037; border: 0; border-bottom: 1px solid #3d434e;
                        color: #aeb9c5; padding: 4px 6px; }
QPlainTextEdit { padding: 4px; }
QPlainTextEdit#processLog { border: 0; }
QScrollArea { border: 0; }
QScrollBar:vertical { width: 9px; background: #24282e; }
QScrollBar:horizontal { height: 9px; background: #24282e; }
QScrollBar::handle { min-height: 22px; min-width: 22px; background: #4b5560; border-radius: 3px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QToolTip { color: #eef2f6; background: #343b44; border: 1px solid #5d6b7a; padding: 4px; }
""".replace("@ASSETS@", ASSETS.as_posix())


class ComboBox(QComboBox):
    def wheelEvent(self, event):
        # Leave scrolling to the parent panel or the opened menu's list.
        event.ignore()


def label(text: str, size: int = 13, color: str = TEXT, weight=QFont.Weight.Normal) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    font = widget.font()
    font.setPixelSize(size)
    font.setWeight(weight)
    widget.setFont(font)
    widget.setStyleSheet(f"color: {color}; font-size: {size}px;")
    return widget


def column(parent, margins=(0, 0, 0, 0), spacing=0) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def row(parent=None, margins=(0, 0, 0, 0), spacing=0) -> QHBoxLayout:
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def button(text: str, icon_name: str | None = None, kind: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        widget.setIcon(icon(icon_name))
    return widget


def icon(name: str, color: str = ACCENT) -> QIcon:
    return QIcon(icon_pixmap(name, color, 40))


def icon_pixmap(name: str, color: str = ACCENT, size: int = 40) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    painter.setPen(QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

    def line(x1, y1, x2, y2):
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def circle(x, y, radius):
        painter.drawEllipse(QPointF(x, y), radius, radius)

    def box(x, y, width, height):
        painter.drawRoundedRect(QRectF(x, y, width, height), 1.8, 1.8)

    if name == "brand":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#29213f"))
        painter.drawRoundedRect(QRectF(0, 0, 24, 24), 6, 6)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(color), 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.save()
        painter.translate(12, 12)
        painter.rotate(-36)
        painter.drawEllipse(QRectF(-8.2, -3.3, 16.4, 6.6))
        painter.restore()
        line(12, 5, 12, 19)
        line(7, 12, 17, 12)
        painter.setBrush(QColor("#ebe5ff"))
        circle(12, 12, 1.3)
    elif name == "image":
        box(3, 4, 18, 16)
        circle(16, 8.5, 1.6)
        for segment in ((4, 17, 10, 11), (10, 11, 14, 15), (14, 15, 17, 12), (17, 12, 20, 15)):
            line(*segment)
    elif name == "target":
        circle(12, 12, 6.5)
        circle(12, 12, 2)
        for segment in ((3, 12, 7, 12), (17, 12, 21, 12), (12, 3, 12, 7), (12, 17, 12, 21)):
            line(*segment)
    elif name in ("split", "combine"):
        if name == "combine":
            painter.translate(24, 0)
            painter.scale(-1, 1)
        line(4, 12, 9, 12)
        for height in (5, 12, 19):
            line(9, 12, 15, height)
            line(15, height, 20, height)
    elif name == "balance":
        for x, height in ((5, 14), (12, 8), (19, 12)):
            line(x, 4, x, height - 2)
            line(x, height + 2, x, 20)
            circle(x, height, 2)
    elif name == "background":
        line(4, 19, 20, 19)
        path = QPainterPath(QPointF(4, 15))
        path.cubicTo(10, 15, 12, 7, 20, 7)
        painter.drawPath(path)
    elif name == "dock-close":
        painter.setPen(QPen(QColor(color), 2., Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        line(5, 5, 19, 19)
        line(19, 5, 5, 19)
    elif name == "dock-float":
        painter.setPen(QPen(QColor(color), 2., Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        box(3, 8, 13, 13)
        line(10, 3, 21, 3)
        line(21, 3, 21, 14)
    elif name == "stop":
        box(6, 6, 12, 12)
    elif name == "layers":
        for x, y in ((4, 11), (4, 16)):
            line(x, y, 12, y + 4)
            line(12, y + 4, 20, y)
        for segment in ((4, 8, 12, 4), (12, 4, 20, 8), (20, 8, 12, 12), (12, 12, 4, 8)):
            line(*segment)
    elif name == "arrow":
        line(4, 12, 19, 12)
        line(14, 7, 19, 12)
        line(14, 17, 19, 12)
    elif name == "settings":
        circle(12, 12, 7)
        circle(12, 12, 2.8)
        for x, y in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            line(12 + 7*x, 12 + 7*y, 12 + 9*x, 12 + 9*y)
    elif name == "folder":
        box(3, 7, 18, 12)
        line(4, 6, 9, 6)
        line(9, 6, 11, 7)
    elif name == "plus":
        line(12, 5, 12, 19)
        line(5, 12, 19, 12)
    painter.end()
    return pixmap
