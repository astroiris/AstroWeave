"""Supervise an existing PHD2 run independently of the imaging session."""

from concurrent.futures import Future

from PyQt6.QtCore import QObject

from .adaptive_guide import GuideFeedback
from .indi import EquipmentError, check_cancel
from .phd2 import request
from .session import Session


class ManualGuideTuner(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.session = Session(self)
        self.restored = None

    def start(self, rig, *, fixed_exposure=False):
        if self.session.operation is not None:
            return False
        restored = self.restored = Future()

        def supervise(cancel, progress, _image):
            feedback = None
            try:
                state = request(rig["guide_host"], rig["guide_port"], "get_app_state", {}, cancel, 4)
                if state != "Guiding":
                    raise EquipmentError("请先在 PHD2 开始导星并等待稳定")
                with GuideFeedback(rig, True, cancel, progress, adjust_exposure=fixed_exposure) as feedback:
                    progress("实时调参已开启，正在收集导星星点和校正脉冲")
                    while not cancel.is_set() and feedback.thread.is_alive() and not feedback.ended.is_set():
                        cancel.wait(.15)
                restored.set_result(None)
                if feedback.error:
                    raise EquipmentError(feedback.error)
                return "实时调参已结束"
            except Exception as error:
                if not restored.done():
                    # A failure before the feedback session started has nothing to restore.
                    if feedback is not None:
                        restored.set_exception(error)
                    else:
                        restored.set_result(None)
                raise

        return self.session.start(supervise)

    def release(self):
        if self.session.operation is None:
            return None
        self.session.stop()
        return self.restored

    def handoff(self, task, *, allow_restore_failure=False):
        restored = self.release()
        if restored is None:
            return task

        def after_restore(cancel, progress, image):
            progress("等待实时调参结束并恢复 PHD2 参数")
            try:
                restored.result()
            except Exception as error:
                if not allow_restore_failure:
                    raise
                progress(str(error))
            check_cancel(cancel)
            return task(cancel, progress, image)

        return after_restore
