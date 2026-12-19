"""Video recording, image solving and polar alignment tabs."""

from pathlib import Path
from queue import SimpleQueue

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QFileDialog, QLineEdit, QWidget

from .alignment import alignment_sample, polar_error
from .image_view import ImageCanvas
from .indi import Cancelled, EquipmentError, check_cancel
from .observing import rig_settings, run_steps
from .parameters import Parameter as P, form_layout, make_control
from .plates import center_and_scale, header_scale, local_solver, read_image, solve_image, write_solved_fits
from .site import site_settings
from .ui import ACCENT, MUTED, button, column, label, row
from .video import VideoRecording, preview_video, record_ser


IMAGE_FILTER = "图像 (*.fits *.fit *.fts *.fz *.tif *.tiff *.jpg *.jpeg *.png)"


class CaptureTool(QWidget):
    def __init__(self, session):
        super().__init__()
        self.session = session
        self.running = False
        self.layout = column(self, (12, 12, 12, 12), 8)
        self.status = label("", 12, ACCENT)
        self.status.setWordWrap(True)
        self.stop = button("停止")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(session.stop)
        session.busy_changed.connect(self.update_actions)
        session.progress.connect(self.report)
        session.finished.connect(self.report)

    def update_actions(self, busy):
        self.stop.setEnabled(busy and self.running)
        if not busy:
            self.running = False

    def report(self, message):
        if self.running:
            self.status.setText(message)

    def begin(self, task, complete=None):
        if self.session.operation is not None:
            self.status.setText("已有拍摄或设备操作正在执行")
            return
        self.running = True
        self.session.start(task, complete)


class PlatePage(CaptureTool):
    solved = pyqtSignal(object, object)

    def __init__(self, settings, session, recent_frame):
        super().__init__(session)
        self.settings, self.recent_frame = settings, recent_frame
        self.frame = None
        self.target = None
        controls = row(spacing=7)
        self.open = button("打开图像")
        self.open.clicked.connect(self.open_image)
        self.recent = button("使用最近拍摄")
        self.recent.clicked.connect(self.load_recent)
        self.solve = button("解算图像", kind="primary")
        self.solve.clicked.connect(self.solve_current)
        self.save = button("导出带坐标的 FITS")
        self.save.clicked.connect(self.save_image)
        for control in (self.open, self.recent, self.solve, self.save, self.stop):
            controls.addWidget(control)
        controls.addStretch()
        self.layout.addLayout(controls)
        index_row = row(spacing=6)
        self.index_folder = QLineEdit(settings.value("solver/index_dir", "", type=str))
        self.index_folder.editingFinished.connect(
            lambda: settings.setValue("solver/index_dir", self.index_folder.text().strip()))
        self.index_folder.setPlaceholderText("留空使用系统默认索引")
        index_row.addWidget(label("索引目录"))
        index_row.addWidget(self.index_folder, 1)
        browse = button("浏览")
        browse.clicked.connect(self.choose_indexes)
        index_row.addWidget(browse)
        self.layout.addLayout(index_row)
        self.canvas = ImageCanvas()
        self.layout.addWidget(self.canvas, 1)
        self.layout.addWidget(self.status)
        self.update_actions(False)

    def update_actions(self, busy):
        super().update_actions(busy)
        self.open.setEnabled(not busy)
        self.recent.setEnabled(not busy)
        self.solve.setEnabled(not busy and self.frame is not None)
        self.save.setEnabled(not busy and self.frame is not None and self.frame.wcs is not None)

    def choose_indexes(self):
        path = QFileDialog.getExistingDirectory(self, "选择 Astrometry.net 索引目录", self.index_folder.text())
        if path:
            self.index_folder.setText(path)
            self.settings.setValue("solver/index_dir", path)

    def open_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开待解算图像", "", IMAGE_FILTER)
        if path:
            stretch = self.settings.value("preview/stretch", "自动", type=str)
            self.begin(lambda cancel, progress, image: read_image(path, stretch), self.show_frame)

    def load_recent(self):
        frame = self.recent_frame()
        if frame is None:
            self.status.setText("请先拍摄一张图像")
        else:
            self.show_frame(frame)

    def show_frame(self, frame):
        self.frame = frame
        self.canvas.show_frame(frame)
        if frame.wcs is None:
            self.status.setText("图像已载入，可以执行解算")
        else:
            center, sx, sy = center_and_scale(frame)
            self.status.setText(f"中心 ICRS · RA {center.ra.deg:.6f}° · Dec {center.dec.deg:+.6f}° · "
                                f"{sx:.3f} × {sy:.3f} ″/px")
        self.update_actions(self.session.operation is not None)

    def solve_current(self):
        frame = self.frame
        if frame is None:
            return
        indexes = self.index_folder.text().strip()
        self.settings.setValue("solver/index_dir", indexes)
        target = self.target

        def solve(cancel, progress, _image):
            scale = header_scale(frame)
            if frame.wcs is not None:
                center, sx, _ = center_and_scale(frame)
                return solve_image(frame, cancel, progress, indexes, (center.ra.deg, center.dec.deg),
                                   force=True, scale=sx)
            if target:
                try:
                    return solve_image(frame, cancel, progress, indexes, target, scale=scale)
                except Cancelled:
                    raise
                except EquipmentError:
                    progress("目标附近未找到解，尝试全空搜索…")
            return solve_image(frame, cancel, progress, indexes, scale=scale)

        def complete(result):
            self.show_frame(result)
            self.status.setText("解算成功 · " + self.status.text())
            self.solved.emit(frame, result)

        self.begin(solve, complete)

    def save_image(self):
        frame = self.frame
        path, _ = QFileDialog.getSaveFileName(self, "保存解算结果", "solved.fits", "FITS (*.fits)")
        if not path:
            return
        destination = Path(path)
        if destination.suffix.lower() != ".fits":
            destination = destination.with_suffix(".fits")

        def save(cancel, _progress, _image):
            check_cancel(cancel)
            if destination.exists():
                raise ValueError("文件名已存在，请另选文件名")
            write_solved_fits(frame, destination)
            return f"已保存 {destination}"

        self.begin(save)


class PolarPage(CaptureTool):
    def __init__(self, settings, session, exposure_values, index_folder):
        super().__init__(session)
        self.settings, self.exposure_values, self.index_folder = settings, exposure_values, index_folder
        self.samples = []
        self.site = None
        guidance = label("从有星点的视场开始。每次取样后，只沿赤经轴转动约 20–30°，保持赤纬固定且镜筒不翻转。完成三次取样后，按结果调节赤道仪的高度和方位旋钮。", 12, MUTED)
        guidance.setWordWrap(True)
        self.layout.addWidget(guidance)
        self.site_label = label("", 12)
        self.layout.addWidget(self.site_label)
        controls = row(spacing=7)
        self.capture = button("拍摄并解算", kind="primary")
        self.capture.clicked.connect(self.capture_sample)
        self.open = button("导入已解算 FITS")
        self.open.clicked.connect(self.open_sample)
        self.reset = button("重新取样")
        self.reset.clicked.connect(self.reset_samples)
        for control in (self.capture, self.open, self.reset, self.stop):
            controls.addWidget(control)
        controls.addStretch()
        self.layout.addLayout(controls)
        self.count = label("已取样 0 / 3", 13)
        self.layout.addWidget(self.count)
        self.result = label("", 16, ACCENT)
        self.result.setWordWrap(True)
        self.layout.addWidget(self.result)
        self.canvas = ImageCanvas()
        self.layout.addWidget(self.canvas, 1)
        self.layout.addWidget(self.status)
        self.update_actions(False)

    def showEvent(self, event):
        super().showEvent(event)
        site = site_settings(self.settings) if self.settings.contains("site/latitude") and self.settings.contains("site/longitude") else None
        if self.samples and site != self.site:
            self.reset_samples()
        self.site = site
        if site:
            self.site_label.setText(f"{site['name'] or '观测地点'} · 纬度 {site['latitude']:+.5f}° · 经度 {site['longitude']:+.5f}°")
        else:
            self.site_label.setText("请先在「设置 → 观测地点」填写并保存所在地经纬度")
        self.update_actions(self.session.operation is not None)

    def update_actions(self, busy):
        super().update_actions(busy)
        allowed = not busy and self.site is not None and len(self.samples) < 3
        self.capture.setEnabled(allowed)
        self.open.setEnabled(allowed)
        self.reset.setEnabled(not busy and bool(self.samples))

    def reset_samples(self):
        self.samples.clear()
        self.count.setText("已取样 0 / 3")
        self.result.clear()
        self.status.clear()
        self.update_actions(self.session.operation is not None)

    def capture_sample(self):
        rig = rig_settings(self.settings)
        indexes = self.index_folder()
        values = {**self.exposure_values(), "kind": "expose", "frame": "LIGHT", "count": 1,
                  "delay": 0, "dither_every": 0}
        site = self.site
        samples = tuple(self.samples)

        def task(cancel, progress, _image):
            local_solver()
            frames = []
            run_steps([values], rig, {}, False, cancel, progress, lambda frame, _path: frames.append(frame))
            frame = solve_image(frames[0], cancel, progress, indexes, force=True, scale=header_scale(frames[0]))
            return self.sample_result(frame, samples, site)

        self.begin(task, self.show_sample)

    def open_sample(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入已解算且有日期的 FITS", "", "FITS (*.fits *.fit *.fts *.fz)")
        if path:
            samples, site = tuple(self.samples), self.site
            self.begin(lambda cancel, progress, image: self.sample_result(read_image(path, "自动"), samples, site),
                       self.show_sample)

    @staticmethod
    def sample_result(frame, samples, site):
        sample = alignment_sample(frame)
        result = polar_error((*samples, sample), site) if len(samples) == 2 else None
        return frame, sample, result

    def show_sample(self, result):
        frame, sample, alignment = result
        self.samples.append(sample)
        self.canvas.show_frame(frame)
        self.count.setText(f"已取样 {len(self.samples)} / 3")
        if alignment:
            self.result.setText(alignment.description())
            self.status.setText("调整后点「重新取样」复测")
        else:
            self.status.setText("沿赤经轴转到下一个位置，再取样")


class VideoPage(CaptureTool):
    def __init__(self, settings, session):
        super().__init__(session)
        self.settings = settings
        self.camera_limits = (None, None)
        self.adjustments = None
        self.recording = False
        self.update_timer = QTimer(self)
        self.update_timer.setSingleShot(True)
        self.update_timer.setInterval(240)
        self.update_timer.timeout.connect(self.apply_preview_settings)
        parameters = form_layout()
        self.exposure = make_control(P("video_exposure", "单帧曝光", .03, .000001, 2000, " s"),
                                     settings.value("video/exposure", .03, type=float), with_slider=True)
        self.exposure.setToolTip("连接相机后按驱动公布的视频流范围调整")
        self.gain = make_control(P("gain", "视频增益", -1, -1, 2000, zero_text="跟随驱动"),
                                 settings.value("video/gain", -1, type=int), with_slider=True)
        self.duration = make_control(P("video_duration", "录制时长", 30, 1, 3600, " s"),
                                     settings.value("video/duration", 30, type=int))
        parameters.addRow(label("单帧曝光"), self.exposure)
        parameters.addRow(label("增益"), self.gain)
        parameters.addRow(label("录制时长"), self.duration)
        for control in (self.exposure, self.gain):
            control.valueChanged.connect(self.preview_setting_changed)
        self.layout.addLayout(parameters)
        paths = row(spacing=7)
        default_dir = settings.value("imaging/directory", "", type=str) or str(Path.home() / "Videos" / "AstroWeave")
        self.directory = QLineEdit(settings.value("video/directory", default_dir, type=str))
        self.directory.setAccessibleName("视频保存目录")
        paths.addWidget(label("保存目录"))
        paths.addWidget(self.directory, 1)
        browse = button("浏览")
        self.browse = browse
        browse.clicked.connect(self.choose_directory)
        paths.addWidget(browse)
        self.layout.addLayout(paths)
        actions = row(spacing=7)
        self.preview = button("开始实时预览")
        self.preview.clicked.connect(self.run_preview)
        actions.addWidget(self.preview)
        self.record = button("开始录制 SER", kind="primary")
        self.record.clicked.connect(self.run)
        actions.addWidget(self.record)
        actions.addWidget(self.stop)
        actions.addStretch()
        self.layout.addLayout(actions)
        note = label("SER 由相机驱动录制。使用远程 INDI 时，填写服务器上的绝对路径，视频保存在服务器上。", 12, MUTED)
        note.setWordWrap(True)
        self.layout.addWidget(note)
        self.layout.addWidget(self.status)
        self.canvas = ImageCanvas()
        self.canvas.setMouseTracking(False)
        self.canvas.setAccessibleName("相机实时视频预览")
        self.layout.addWidget(self.canvas, 1)
        session.frame_ready.connect(self.show_preview)

    def update_actions(self, busy):
        super().update_actions(busy)
        if not busy:
            self.adjustments = None
            self.recording = False
            self.update_timer.stop()
        adjustable = self.adjustments is not None and not self.recording
        self.record.setEnabled(not busy or adjustable)
        self.preview.setEnabled(not busy)
        for control in (self.exposure, self.gain, self.duration, self.directory, self.browse):
            control.setEnabled(not busy or adjustable)

    def set_camera_limits(self, exposure, gain):
        if (exposure, gain) != self.camera_limits:
            self.camera_limits = (exposure, gain)
            self.exposure.set_driver_range(exposure)
            self.gain.set_driver_range(gain)
            if exposure:
                low, high = exposure
                self.exposure.setToolTip(f"驱动视频流范围 {low:g}–{high:g} 秒")
            else:
                self.exposure.setToolTip("连接相机后按驱动公布的视频流范围调整")

    def preview_setting_changed(self, _value):
        if self.adjustments is not None and not self.recording:
            self.update_timer.start()

    def apply_preview_settings(self):
        if self.adjustments is not None and not self.recording:
            self.adjustments.put(self.video_settings())

    def video_settings(self):
        exposure, gain = self.exposure.value(), self.gain.value()
        self.settings.setValue("video/exposure", exposure)
        self.settings.setValue("video/gain", gain)
        return exposure, gain

    def choose_directory(self):
        path = QFileDialog.getExistingDirectory(self, "选择视频保存目录", self.directory.text())
        if path:
            self.directory.setText(path)

    def show_preview(self, image, _path):
        if self.running and isinstance(image, QImage):
            self.canvas.show_image(image)

    def run_preview(self):
        if self.session.operation is not None:
            return
        rig = rig_settings(self.settings)
        exposure, gain = self.video_settings()
        adjustments = self.adjustments = SimpleQueue()
        self.begin(lambda cancel, progress, image: preview_video(
            rig, exposure, cancel, progress, image, gain=gain, adjustments=adjustments))

    def run(self):
        if self.session.operation is not None and (self.adjustments is None or self.recording):
            return
        rig = rig_settings(self.settings)
        directory = self.directory.text().strip()
        exposure, gain = self.video_settings()
        duration = self.duration.value()
        self.settings.setValue("video/directory", directory)
        self.settings.setValue("video/duration", duration)
        if self.adjustments is not None:
            self.recording = True
            self.update_timer.stop()
            self.adjustments.put(VideoRecording(directory, duration, exposure, gain))
            self.status.setText("正在从预览切换到录制…")
            self.update_actions(True)
            return
        self.begin(lambda cancel, progress, image: record_ser(
            rig, directory, exposure, duration, cancel, progress, image, gain=gain))
