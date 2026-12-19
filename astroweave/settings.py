from pathlib import Path

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QLineEdit

from .ui import ACCENT, button, column, label, row


class SettingsDialog(QDialog):
    def __init__(self, settings, parent):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("AstroWeave 设置")
        self.setMinimumWidth(405)
        layout = column(self, (14, 13, 14, 13), 8)

        directory_label = label("默认素材目录")
        layout.addWidget(directory_label)
        path = row(spacing=6)
        self.directory = QLineEdit(settings.value("workspace/folder", "", type=str))
        self.directory.setPlaceholderText("打开素材对话框时使用的目录")
        directory_label.setBuddy(self.directory)
        path.addWidget(self.directory, 1)
        browse = button("选择目录", "folder")
        browse.clicked.connect(self.choose_folder)
        path.addWidget(browse)
        layout.addLayout(path)
        self.status = label("", 12, ACCENT)
        layout.addWidget(self.status)
        actions = QDialogButtonBox()
        actions.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole)
        actions.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        actions.accepted.connect(self.save)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def choose_folder(self):
        selected = QFileDialog.getExistingDirectory(self, "选择默认素材目录", self.directory.text())
        if selected:
            self.directory.setText(selected)

    def save(self):
        folder = self.directory.text().strip()
        try:
            path = Path(folder).expanduser().resolve(strict=True) if folder else None
        except (OSError, RuntimeError):
            self.status.setText("请选择有效的素材目录。")
            return
        if path is not None and not path.is_dir():
            self.status.setText("请选择有效的素材目录。")
            return
        self.settings.setValue("workspace/folder", str(path) if path else "")
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self.status.setText("无法保存设置。")
            return
        self.accept()
