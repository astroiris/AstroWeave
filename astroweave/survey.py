"""Archived DSS photographic cutouts with their FITS sky coordinates."""

import hashlib
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from PyQt6.QtCore import QStandardPaths, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QDoubleSpinBox, QWidget

from .exposure import decode_frame
from .indi import check_cancel
from .session import Session
from .sky import coordinates
from .ui import ACCENT, MUTED, button, column, label, row

MAX_DOWNLOAD = 48 * 1024**2


def dss_url(target, field):
    _, ra, dec = target
    return "https://archive.stsci.edu/cgi-bin/dss_search?" + urlencode({
        "v": "poss2ukstu_red", "r": f"{ra:.8f}", "d": f"{dec:.8f}", "e": "J2000",
        "h": f"{field * 60:.3f}", "w": f"{field * 60:.3f}", "f": "fits", "c": "none",
    })


def read_cutout(payload):
    frame = decode_frame(payload, "反双曲正弦")
    with fits.open(BytesIO(payload), memmap=False) as hdus:
        wcs = WCS(hdus[0].header).celestial
    if not wcs.has_celestial:
        raise ValueError("巡天数据缺少天球坐标")
    return frame, wcs


class SurveyCanvas(QWidget):
    target_picked = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(260)
        self.pixmap = QPixmap()
        self.wcs = None
        self.dimensions = (0, 0)
        self.selection = None
        self.setAccessibleName("DSS2 实拍巡天影像")

    def set_cutout(self, frame, wcs):
        image = frame.preview
        height, width = image.shape
        self.pixmap = QPixmap.fromImage(QImage(image.data, width, height, image.strides[0],
                                             QImage.Format.Format_Grayscale8).copy())
        self.wcs, self.dimensions = wcs, frame.pixels.shape[-2:][::-1]
        self.selection = None
        self.update()

    def image_rect(self):
        size = self.pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        rectangle = self.rect()
        rectangle.setSize(size)
        rectangle.moveCenter(self.rect().center())
        return rectangle

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#101318"))
        if self.pixmap.isNull():
            painter.setPen(QColor(MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "选择目标后下载真实巡天影像")
        else:
            painter.drawPixmap(self.image_rect(), self.pixmap)
            painter.setPen(QColor(ACCENT))
            rectangle = self.image_rect()
            center = rectangle.center()
            if self.selection is not None:
                center.setX(round(rectangle.left() + self.selection[0] * rectangle.width()))
                center.setY(round(rectangle.top() + self.selection[1] * rectangle.height()))
            painter.drawLine(center.x()-7, center.y(), center.x()+7, center.y())
            painter.drawLine(center.x(), center.y()-7, center.x(), center.y()+7)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.wcs is None:
            return
        rectangle = self.image_rect()
        if not rectangle.contains(event.position().toPoint()):
            return
        width, height = self.dimensions
        x = (event.position().x() - rectangle.left() + .5) / rectangle.width() * width - .5
        y = height - .5 - (event.position().y() - rectangle.top() + .5) / rectangle.height() * height
        position = self.wcs.pixel_to_world(x, y).icrs
        ra, dec = position.ra.deg, position.dec.deg
        if np.isfinite(ra) and np.isfinite(dec):
            self.selection = ((event.position().x() - rectangle.left()) / rectangle.width(),
                              (event.position().y() - rectangle.top()) / rectangle.height())
            self.update()
            self.target_picked.emit((f"巡天选点 · {coordinates(ra, dec)}", float(ra), float(dec)))


class SurveyPage(QWidget):
    target_picked = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.target = None
        self.reply = None
        self.session = Session(self)
        self.network = QNetworkAccessManager(self)
        self.cache = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)) / "dss"
        self.pending = None
        self.decoding_path = None
        self.canvas = SurveyCanvas()
        self.canvas.target_picked.connect(self.target_picked)
        layout = column(self, (8, 8, 8, 8), 7)
        controls = row(spacing=6)
        self.field = QDoubleSpinBox()
        self.field.setDecimals(2)
        self.field.setRange(.05, 1)
        self.field.setValue(.5)
        self.field.setSuffix(" °")
        self.field.setAccessibleName("巡天影像宽度")
        controls.addWidget(label("视场宽度", 12))
        controls.addWidget(self.field)
        self.download = button("下载巡天影像", kind="primary")
        self.download.clicked.connect(self.fetch)
        controls.addWidget(self.download)
        self.cancel = button("取消")
        self.cancel.clicked.connect(self.abort)
        controls.addWidget(self.cancel)
        controls.addStretch()
        credit = button("数据来源")
        credit.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://archive.stsci.edu/dss/")))
        controls.addWidget(credit)
        layout.addLayout(controls)
        self.caption = label("DSS2 Red · STScI / AURA · 归档实拍巡天", 11, MUTED)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        layout.addWidget(self.canvas, 1)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.session.finished.connect(self.status.setText)
        self.session.finished.connect(self.invalidate_cache)
        self.session.busy_changed.connect(self.update_actions)
        self.update_actions()

    def select_target(self, target):
        self.target = target
        self.update_actions()

    def update_actions(self):
        busy = self.reply is not None or self.session.operation is not None
        self.download.setEnabled(self.target is not None and not busy)
        self.field.setEnabled(not busy)
        self.cancel.setEnabled(busy)

    def fetch(self):
        if not self.target or self.reply is not None or self.session.operation is not None:
            return
        target, field = self.target, self.field.value()
        url = dss_url(target, field)
        path = self.cache / (hashlib.sha256(url.encode()).hexdigest() + ".fits")
        if path.is_file():
            try:
                self.decode(path.read_bytes(), target, field, path)
                return
            except OSError:
                pass
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(30000)
        self.pending = target, field, path
        self.reply = self.network.get(request)
        self.reply.downloadProgress.connect(self.progress)
        self.reply.finished.connect(self.received)
        self.status.setText(f"正在下载 {target[0]} · {field:g}°")
        self.update_actions()

    def progress(self, received, _total):
        if received > MAX_DOWNLOAD and self.reply is not None:
            self.status.setText("巡天下载超过 48 MiB")
            self.reply.abort()

    def received(self):
        reply, self.reply = self.reply, None
        target, field, path = self.pending
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                self.status.setText(f"巡天下载未完成 · {reply.errorString()}")
                return
            payload = bytes(reply.readAll())
            if not payload.startswith(b"SIMPLE") or len(payload) > MAX_DOWNLOAD:
                self.status.setText("巡天服务未返回有效 FITS 图像，请稍后重试")
                return
            self.decode(payload, target, field, path)
        finally:
            reply.deleteLater()
            self.update_actions()

    def decode(self, payload, target, field, path=None):
        self.decoding_path = path
        def load(cancel, _progress, _image):
            check_cancel(cancel)
            result = read_cutout(payload)
            check_cancel(cancel)
            if path:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(payload)
                    files = sorted(path.parent.glob("*.fits"), key=lambda item: item.stat().st_mtime, reverse=True)
                    for old in files[8:]:
                        old.unlink(missing_ok=True)
                except OSError:
                    pass
            return result
        self.session.start(load, lambda cutout: self.show_cutout(cutout, target, field))
        self.status.setText("正在读取巡天图像…")

    def invalidate_cache(self, error):
        if error == "操作已停止":
            return
        if self.decoding_path is not None:
            try:
                self.decoding_path.unlink(missing_ok=True)
            except OSError:
                pass

    def show_cutout(self, cutout, target, field):
        if cutout is not None:
            self.canvas.set_cutout(*cutout)
            date = cutout[1].wcs.dateobs
            observed = f" · 观测日期 {date[:10]}" if date else ""
            self.caption.setText(f"{target[0]} · {coordinates(*target[1:])} · 请求视场 {field:g}°"
                                 f" · DSS2 Red / STScI / AURA{observed}")
            self.status.setText("点击影像可选择天球坐标，再使用左侧 GoTo")

    def abort(self):
        if self.reply is not None:
            self.reply.abort()
        self.session.stop()

    def close_resources(self):
        self.abort()
