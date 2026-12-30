"""Explicit, cancellable downloads of optional, read-only catalogue layers."""

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox, QProgressBar

from . import catalogues
from .catalogues import SOURCES, data_path, import_pack, install, installed, retry_delay, retry_notice
from .session import Session
from .sky import catalogue
from .ui import ACCENT, MUTED, button, column, label, panel, row


class CatalogueDialog(QDialog):
    changed = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("扩展星表")
        self.resize(630, 490)
        self.network = QNetworkAccessManager(self)
        self.session = Session(self)
        self.session.finished.connect(self.message)
        self.session.busy_changed.connect(self.refresh)
        self.reply = None
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.setTimerType(Qt.TimerType.PreciseTimer)
        self.retry.timeout.connect(self.fetch)
        self.closing = False
        self.entries = {}
        layout = column(self, (16, 14, 16, 14), 8)
        layout.addWidget(label("扩展星表", 19, weight=QFont.Weight.DemiBold))
        intro = label("内置星表可离线使用。点击下载后才会访问对应数据源，星图和自动编排共用已安装的星表。", 12, MUTED)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        for key, source in SOURCES.items():
            card = panel()
            content = column(card, (12, 8, 12, 8), 4)
            actions = row(spacing=7)
            content.addLayout(actions)
            actions.addWidget(label(source.title, 14, weight=QFont.Weight.DemiBold))
            state = label("", 12, ACCENT)
            actions.addWidget(state, 1)
            get, remove = button("下载", kind="primary"), button("移除")
            get.setAccessibleName("下载" + source.title)
            get.setToolTip(source.url)
            remove.setAccessibleName("移除" + source.title)
            actions.addWidget(get)
            actions.addWidget(remove)
            get.clicked.connect(lambda _, k=key: self.download(k))
            remove.clicked.connect(lambda _, k=key: self.remove(k))
            self.entries[key] = state, get, remove
            for line in (source.detail, source.credit):
                text = label(line, 12, MUTED)
                text.setWordWrap(True)
                content.addWidget(text)
            layout.addWidget(card)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setMaximumHeight(12)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        footer = row(spacing=8)
        self.local = button("从文件导入…")
        self.local.clicked.connect(self.from_file)
        self.local.setToolTip("导入从另一台电脑复制的 .data 星表文件，全程离线")
        footer.addWidget(self.local)
        self.folder = button("打开星表目录")
        self.folder.clicked.connect(self.open_folder)
        self.folder.setToolTip("将已安装的 .data 文件复制到其他电脑，供离线导入")
        footer.addWidget(self.folder)
        footer.addStretch()
        self.stop = button("取消下载")
        self.stop.clicked.connect(self.cancel)
        footer.addWidget(self.stop)
        close = button("关闭")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.refresh()

    def message(self, text):
        self.status.setText(text)

    def busy(self):
        return self.reply is not None or self.session.operation is not None or self.retry.isActive()

    def refresh(self):
        busy = self.busy()
        packs = installed()
        for key, (state, get, remove) in self.entries.items():
            records, error = packs.get(key, (None, ""))
            state.setText(f"已安装 · {len(records):,} 条" if records else "校验失败" if error else "未安装")
            state.setToolTip(error or str(data_path(key)))
            get.setText("重新下载" if key in packs else "下载")
            get.setEnabled(not busy)
            remove.setVisible(key in packs)
            remove.setEnabled(not busy)
        self.stop.setVisible(busy)
        self.progress.setVisible(busy)
        self.local.setEnabled(not busy)
        self.folder.setEnabled(bool(packs) and not busy)
        if self.closing and not busy:
            QTimer.singleShot(0, self.reject)

    def download(self, key):
        if self.busy() or self.closing:
            return
        self.key, self.attempt = key, 0
        self.stop.setText("取消下载")
        self.fetch()

    def fetch(self):
        source = SOURCES[self.key]
        self.message("正在请求 " + source.title + "…")
        self.progress.setRange(0, 0)
        request = QNetworkRequest(QUrl(source.url))
        request.setTransferTimeout(90000)
        self.data, self.problem = bytearray(), ""
        self.reply = self.network.get(request)
        self.reply.setReadBufferSize(256 * 1024)
        self.reply.readyRead.connect(self.receive)
        self.reply.finished.connect(self.downloaded)
        self.refresh()

    def receive(self):
        source = SOURCES[self.key]
        self.data.extend(self.reply.readAll().data())
        if len(self.data) > source.limit:
            self.problem = "文件超过大小上限，下载已停止"
            self.reply.abort()
            return
        self.progress.setRange(0, source.limit)
        self.progress.setValue(len(self.data))
        self.message(f"下载 {source.title} · 已接收 {len(self.data) / 1e6:.2f} MB")

    def downloaded(self):
        reply, self.reply = self.reply, None
        reply.deleteLater()
        key, data = self.key, self.data
        self.data = None
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if not self.problem and not self.closing and status and status >= 400:
            after = next((bytes(value).decode("ascii", "replace") for name, value in reply.rawHeaderPairs()
                          if bytes(name).lower() == b"retry-after"), "")
            delay = retry_delay(status, self.attempt, after)
            if delay is not None:
                self.message(retry_notice(status, self.attempt, delay))
                self.attempt += 1
                self.progress.setRange(0, 0)
                self.retry.start(delay * 1000)
                self.refresh()
                return
            self.problem = f"下载失败（HTTP {status}）。原有星表未改动，请稍后再试。"
        if self.problem or reply.error() != QNetworkReply.NetworkError.NoError:
            self.message(self.problem or f"下载失败 · {reply.errorString()}。原有星表未改动。")
            self.refresh()
            return
        self.message("正在校验数据…")
        self.progress.setRange(0, 0)

        def task(cancel, _progress, _image):
            count = install(key, data, cancel)
            catalogue()  # Prepare the index away from the GUI thread.
            return key, count

        self.session.start(task, self.complete)

    def open_folder(self):
        path = catalogues.directory()
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.message(f"无法打开星表目录 · {path}")

    def from_file(self):
        if self.busy() or self.closing:
            return
        path, _ = QFileDialog.getOpenFileName(self, "导入扩展星表", "", "AstroWeave 星表 (*.data *.csv *.txt)")
        if not path:
            return
        self.message("正在离线校验星表…")
        self.stop.setText("取消导入")
        self.progress.setRange(0, 0)

        def task(cancel, _progress, _image):
            result = import_pack(path, cancel)
            catalogue()
            return result

        self.session.start(task, self.complete)

    def complete(self, result):
        key, count = result
        self.message(f"{SOURCES[key].title}已安装 · {count:,} 条，可直接搜索")
        self.changed.emit()

    def cancel(self):
        if self.retry.isActive():
            self.retry.stop()
            self.message("已取消重试，原有星表未改动。")
            self.refresh()
        elif self.reply is not None:
            self.problem = "下载已取消，原有星表未改动。"
            self.reply.abort()
        elif self.session.operation is not None:
            self.session.stop()

    def remove(self, key):
        if self.busy():
            return
        if QMessageBox.question(self, "移除星表", f"移除本机的{SOURCES[key].title}？已有计划的坐标会保留。",
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            data_path(key).unlink(missing_ok=True)
        except OSError as error:
            self.message("移除失败 · " + str(error))
            return
        self.changed.emit()
        self.refresh()
        self.message("已移除 " + SOURCES[key].title)

    def reject(self):
        if self.busy():
            self.closing = True
            self.cancel()
            return
        super().reject()
