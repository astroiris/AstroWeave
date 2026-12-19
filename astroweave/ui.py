from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

ACCENT = "#b4a3ff"
TEXT = "#f3f2fa"
MUTED = "#a7a9bd"

STYLE = """
QWidget {
    background: #0e1018;
    color: #f3f2fa;
}
QLabel { background: transparent; }
QFrame#panel { background: #161924; border: 1px solid #2a2d3e; border-radius: 13px; }
QWidget#deviceForm, QStackedWidget#deviceForms { background: transparent; }
QPushButton, QToolButton, QComboBox {
    background: #1d2030;
    border: 1px solid #32364a;
    border-radius: 7px;
    padding: 7px 12px;
}
QPushButton:hover, QToolButton:hover, QComboBox:hover {
    background: #272940;
    border-color: #515271;
}
QPushButton:focus, QToolButton:focus, QComboBox:focus { border-color: #ad9aff; }
QPushButton:disabled { background: #191b27; color: #707388; border-color: #2a2d3e; }
QPushButton#primary {
    background: #b5a3ff;
    border-color: #b5a3ff;
    color: #151126;
    font-weight: 700;
}
QPushButton#primary:hover { background: #c6b8ff; }
QPushButton#primary:focus { border-color: #ffffff; }
QPushButton#device {
    text-align: left;
    background: #1b1e2c;
    border-color: #2b2e40;
    padding: 7px 12px;
}
QPushButton#device:hover, QPushButton#device:focus { border-color: #8071b2; }
QPushButton#device:checked { color: #d1c5ff; background: #29223d; border-color: #65558e; }
QTabWidget::pane { border: 0; }
QTabBar::tab {
    background: #1b1e2c;
    color: #a7a9bd;
    border: 1px solid #2b2e40;
    border-radius: 6px;
    padding: 7px 14px;
    margin: 0 5px 6px 0;
}
QTabBar::tab:selected { background: #29223d; color: #d1c5ff; border-color: #65558e; }
QTabBar::tab:hover { border-color: #8071b2; }
QTabBar QToolButton { padding: 0; border-radius: 4px; }
QSpinBox, QDoubleSpinBox {
    background: #1b1e2c;
    border: 1px solid #32364a;
    border-radius: 7px;
    padding: 6px 8px;
}
QSpinBox:focus, QDoubleSpinBox:focus { border-color: #9d88ed; }
QLineEdit {
    background: #10131e;
    border: 1px solid #32364a;
    border-radius: 7px;
    padding: 7px 10px;
    selection-background-color: #6955a3;
}
QLineEdit:focus { border-color: #9d88ed; }
QComboBox QAbstractItemView { background: #1b1e2c; selection-background-color: #473b68; }
QToolTip { color: #f3f2fa; background: #262538; border: 1px solid #4a4563; padding: 5px; }
QMenuBar, QStatusBar { background: #161924; }
QMenuBar::item { padding: 4px 10px; }
QMenu { background: #1b1e2c; border: 1px solid #43455b; }
QMenu::item { padding: 5px 20px; }
QMenuBar::item:selected, QMenu::item:selected { background: #3a3153; }
"""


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


def panel():
    frame = QFrame()
    frame.setObjectName("panel")
    return frame


def button(text: str, icon_name: str | None = None, kind: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        widget.setIcon(icon(icon_name, "#18122a" if kind == "primary" else ACCENT))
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
    elif name == "camera":
        box(3, 7, 18, 13)
        circle(12, 13, 3.2)
        line(7, 7, 9, 4)
        line(9, 4, 14, 4)
        line(14, 4, 16, 7)
    elif name == "mount":
        line(5, 11, 18, 5)
        line(6, 14, 20, 8)
        line(5, 11, 6, 14)
        line(18, 5, 20, 8)
        line(12, 12, 12, 15)
        line(12, 15, 8, 21)
        line(12, 15, 16, 21)
    elif name == "guide":
        circle(12, 12, 6.5)
        circle(12, 12, 2)
        for x1, y1, x2, y2 in ((3, 12, 7, 12), (17, 12, 21, 12), (12, 3, 12, 7), (12, 17, 12, 21)):
            line(x1, y1, x2, y2)
    elif name == "rotate":
        painter.drawArc(QRectF(5, 5, 14, 14), 45 * 16, 306 * 16)
        line(17, 4, 17, 8)
        line(17, 8, 21, 7)
        circle(12, 12, 2)
    elif name == "focus":
        circle(12, 12, 7)
        circle(12, 12, 3)
        line(3, 12, 7, 12)
        line(17, 12, 21, 12)
    elif name == "filter":
        circle(12, 12, 8)
        for x, y in ((12, 7.7), (8.2, 14.2), (15.8, 14.2)):
            circle(x, y, 1.65)
    painter.end()
    return pixmap
