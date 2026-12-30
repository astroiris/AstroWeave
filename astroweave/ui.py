import re

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QAbstractButton, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout

from . import ASSETS

ACCENT = "#8ecbfa"
TEXT = "#e8ecef"
MUTED = "#a5b1bc"
THEMES = {"graphite": "石墨蓝", "forest": "松林绿", "ember": "暗红"}

STYLE = """
QWidget { background: #1c1e21; color: #e8ecef; }
QLabel, QCheckBox { background: transparent; }
QLabel[tone="muted"] { color: #a5b1bc; }
QLabel[tone="accent"] { color: #8ecbfa; }
QFrame#workspaceRail { background: #15171a; border-right: 1px solid #30353b; }
QFrame#deviceRail { background: #222529; border-right: 1px solid #343a42; }
QFrame#panel { background: #22262a; border: 1px solid #353d45; border-radius: 3px; }
QStatusBar { background: #17191c; border-top: 1px solid #31373e; padding: 2px 7px; }
QStatusBar::item { border: 0; }

QPushButton, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: #292e34; border: 1px solid #424c56; border-radius: 3px; padding: 5px 9px;
    selection-background-color: #315879;
}
QPushButton:hover, QComboBox:hover { background: #333c45; border-color: #586b7c; }
QPushButton:focus, QToolButton:focus, QComboBox:focus, QLineEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QListWidget:focus { border-color: #8ecbfa; }
QPushButton:disabled { color: #9ca5ae; background: #25282c; border-color: #373e46; }
QPushButton#primary { background: #225779; color: #f1f7fc; border-color: #3c789f; font-weight: 600; }
QPushButton#primary:hover { background: #2a6b94; }
QSlider#captureSlider::groove:horizontal { height: 5px; background: #15181b; border-radius: 2px; }
QSlider#captureSlider::sub-page:horizontal { background: #548eb4; border-radius: 2px; }
QSlider#captureSlider::handle:horizontal {
    background: #84bbda; border: 1px solid #afcfe1; width: 15px; margin: -6px 0; border-radius: 4px;
}
QSlider#captureSlider::handle:horizontal:hover { background: #b6d9ed; }
QSlider#captureSlider::handle:horizontal:disabled { background: #4a5259; border-color: #515961; }
QPushButton#chartTool { padding: 3px 9px; }
QToolButton#workspaceNav, QToolButton#deviceNav {
    padding: 5px 2px; border: 1px solid transparent; border-radius: 3px;
    background: transparent; color: #b5bdc6;
}
QToolButton#workspaceNav:hover, QToolButton#deviceNav:hover { background: #303840; color: #ecf1f5; }
QToolButton#workspaceNav:focus, QToolButton#deviceNav:focus { border-color: #8ecbfa; }
QToolButton#workspaceNav:checked, QToolButton#deviceNav:checked {
    color: #b9e0ff; background: #233a4b; border-left: 2px solid #74bbea;
}
QComboBox::drop-down { border: none; background: transparent; width: 20px; }
QComboBoxPrivateContainer { background: #292e34; border: 1px solid #424c56; padding: 0; }
QComboBox QAbstractItemView { background: #292e34; color: #e8ecef; border: none;
    outline: none; selection-background-color: #315879; selection-color: #ffffff; }
QTabWidget::pane { border: 1px solid #353d45; }
QTabBar::tab { background: #262a2e; color: #bac4cd; border: 1px solid #353d45; padding: 5px 9px; }
QTabBar::tab:selected { background: #284150; color: #e5f2fc; border-bottom: 2px solid #74bbea; }
QScrollArea { border: 0; }
QTableWidget { background: #22262a; border: 1px solid #353d45; gridline-color: #39414a;
    selection-background-color: #294c65; selection-color: #eff7fd; }
QHeaderView::section { background: #29323a; color: #e1e9f0; border: 1px solid #424c56; padding: 4px; }
QListWidget#atlasResults { background: #1b1e22; border: 1px solid #353d45; outline: none; }
QListWidget#atlasResults::item { padding: 6px 7px; }
QListWidget#atlasResults::item:hover { background: #292f37; }
QListWidget#atlasResults::item:selected { background: #284961; color: #f0f6fa; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid #697888; border-radius: 2px; background: #22282f; }
QCheckBox::indicator:checked { background: #78bce9; border-color: #b2deff; }
QCheckBox::indicator:hover { border-color: #8ecbfa; }
QScrollBar:vertical { width: 10px; background: #1b1e22; }
QScrollBar::handle:vertical { background: #485766; min-height: 21px; border-radius: 3px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { color: #e8ecef; background: #2b343d; border: 1px solid #566270; padding: 4px; }
"""


def theme_color(color, theme):
    if theme not in ("forest", "ember"):
        return color
    base = QColor(color)
    hue, saturation = (157, 95) if theme == "forest" else (4, 150)
    # Retain the contrast hierarchy of the base palette for borders, surfaces and text.
    level = base.lightness()
    if theme == "ember" and level > 145:
        level = round(145 + (level - 145) * .62)
    return QColor.fromHsl(hue, saturation if base.saturation() > 60 else saturation // 2, level).name()


def apply_theme(window, theme):
    app = QApplication.instance()
    app.setProperty("interfaceTheme", theme)
    window.setStyleSheet(re.sub(r"#[0-9a-fA-F]{6}\b", lambda m: theme_color(m[0], theme), STYLE))
    for control in window.findChildren(QAbstractButton):
        glyph = control.property("glyph")
        if glyph:
            control.setIcon(navigation_icon(glyph) if isinstance(control, QToolButton) else icon(glyph))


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
    if color in (TEXT, MUTED, ACCENT):
        widget.setProperty("tone", {TEXT: "text", MUTED: "muted", ACCENT: "accent"}[color])
    else:
        widget.setStyleSheet(f"color: {color};")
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


def scrollable(content):
    view = QScrollArea()
    view.setWidgetResizable(True)
    view.setWidget(content)
    return view


def button(text: str, icon_name: str | None = None, kind: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(kind)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        widget.setProperty("glyph", icon_name)
        widget.setIcon(icon(icon_name))
    return widget


def navigation_button(title, glyph, role):
    button = QToolButton()
    button.setObjectName(role)
    button.setText(title)
    button.setAccessibleName(title)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
    button.setProperty("glyph", glyph)
    button.setIcon(navigation_icon(glyph))
    button.setIconSize(QSize(23, 23))
    button.setMinimumHeight(54)
    button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    button.setCheckable(True)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def navigation_icon(glyph):
    symbol = QIcon()
    symbol.addPixmap(icon_pixmap(glyph, MUTED), QIcon.Mode.Normal, QIcon.State.Off)
    symbol.addPixmap(icon_pixmap(glyph), QIcon.Mode.Normal, QIcon.State.On)
    return symbol


def icon(name: str, color: str = ACCENT) -> QIcon:
    if name == "brand":
        return QIcon(str(ASSETS / "astroweave.png"))
    return QIcon(icon_pixmap(name, color, 40))


def icon_pixmap(name: str, color: str = ACCENT, size: int = 40) -> QPixmap:
    color = theme_color(color, QApplication.instance().property("interfaceTheme"))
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

    if name == "equipment":
        box(3, 4, 18, 13)
        line(8, 21, 16, 21)
        line(12, 17, 12, 21)
        line(7, 13, 10, 10)
        line(10, 10, 13, 12)
        line(13, 12, 17, 8)
    elif name == "atlas":
        box(3, 3, 18, 18)
        line(6, 16, 10, 8)
        line(10, 8, 15, 12)
        line(15, 12, 18, 7)
        for x, y in ((6, 16), (10, 8), (15, 12), (18, 7)):
            circle(x, y, .8)
    elif name == "settings":
        for y, x in ((6, 8), (12, 16), (18, 10)):
            line(3, y, x - 2, y)
            circle(x, y, 2)
            line(x + 2, y, 21, y)
    elif name == "search":
        circle(10, 10, 5.8)
        line(14.3, 14.3, 20, 20)
    elif name == "imaging":
        box(3, 4, 18, 16)
        circle(16, 8, 1.2)
        line(5, 16, 10, 11)
        line(10, 11, 15, 16)
        line(15, 16, 19, 12)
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
