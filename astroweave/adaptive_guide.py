"""Assess PHD2 guide steps and supervise bounded, reversible tuning trials."""

from dataclasses import dataclass
import json
from math import hypot, isfinite, sqrt
from socket import create_connection, timeout
from statistics import median
from threading import Event, Lock, Thread
from time import monotonic

from .guide_camera import active_ao_name, primary_guide_axes
from .indi import EquipmentError, check_cancel
from .phd2 import request


WINDOW = 12


@dataclass(frozen=True)
class TuningTrial:
    key: str
    previous: float
    rms: float
    axis_rms: float
    snr: float
    increasing_exposure: bool


def aggression_delta(errors, pulses, tolerance):
    # PHD2 omits direction when it issued no pulse. A noisy centroid alone
    # cannot establish that corrections were excessive or insufficient.
    if median(abs(value) for value in errors) <= tolerance:
        return 0
    directions = [direction for direction in pulses if direction]
    if len(directions) < len(errors) * .75:
        return 0
    signs = [value > 0 for value in errors]
    flips = sum(a != b for a, b in zip(signs, signs[1:]))
    reversals = sum(a != b for a, b in zip(directions, directions[1:]))
    if flips >= (len(errors) - 1) * .7 and reversals >= (len(directions) - 1) * .7:
        return -.03
    persistent_error = max(sum(signs), len(signs) - sum(signs)) >= len(signs) * .9
    middle = len(errors) // 2
    shrinking = median(abs(x) for x in errors[middle:]) < .85 * median(abs(x) for x in errors[:middle])
    if persistent_error and reversals <= 1 and not shrinking:
        return .03
    return 0


def pulse(event, axis):
    direction = event.get(axis + "Direction")
    duration = event.get(axis + "Duration")
    if isinstance(duration, (int, float)) and isfinite(duration) and duration > 0 and direction:
        return direction
    return None


class GuideFeedback:
    def __init__(self, rig, adjust, cancel, progress, *, adjust_exposure=True):
        self.address = rig["guide_host"], rig["guide_port"]
        self.tolerance = rig["guide_settle"]["pixels"]
        self.timeout = rig["guide_settle"]["timeout"]
        self.recovery_seconds = rig["guide_settle"].get("time", 0)
        self.adjust, self.cancel, self.progress = adjust, cancel, progress
        self.adjust_exposure = adjust_exposure
        self.stop = Event()
        self.ended = Event()
        self.lock = Lock()
        self.good = 0
        self.recovering = False
        self.stable_since = 0
        self.interruptions = 0
        self.saturated_frames = 0
        self.last_saturation_notice = None
        self.settling = False
        self.active = True
        self.last = 0
        self.error = ""
        self.samples = []
        self.last_adjust = 0
        self.proposal = None
        self.trial = None
        self.review = []
        self.rejected = set()
        self.overridden = set()
        self.initial, self.applied = {}, {}
        self.uncertain = {}
        self.algorithms = {}
        self.last_frame = None
        self.ao_name = None
        self.time_origin = None
        self.previous_timing = None
        self.periods = []
        self.durations = []
        self.profile = None
        self.thread = Thread(target=self.watch, name="PHD2 guide feedback")

    def call(self, method, params=(), *, cleanup=False):
        return request(*self.address, method, params, Event() if cleanup else self.stop, 4)

    def watch(self):
        try:
            equipment = self.call("get_current_equipment")
            self.ao_name = active_ao_name(equipment)
            if ("AO" in equipment or "ao" in equipment) and not self.ao_name:
                raise EquipmentError("PHD2 已选择自适应光学设备，请先连接该设备或切换到仅赤道仪配置")
            if self.adjust:
                self.profile = self.call("get_profile")["id"]
                axes = ("ra", "dec")
                if self.ao_name:
                    self.progress(f"PHD2 使用 {self.ao_name} 星点反馈，两轴修正强度由 PHD2 管理")
                    axes = ()
                for axis in axes:
                    try:
                        names = self.call("get_algo_param_names", [axis])
                        if "algorithmName" not in names:
                            self.progress(f"PHD2 {axis.upper()} 未报告算法名称，保留当前参数")
                            continue
                        algorithm = self.call("get_algo_param", [axis, "algorithmName"])
                        if "aggression" not in names:
                            self.progress(f"PHD2 {axis.upper()} · {algorithm} · 此算法未提供 aggression 参数")
                            continue
                        self.algorithms[axis] = algorithm
                        base = self.call("get_algo_param", [axis, "aggression"])
                    except EquipmentError as error:
                        self.progress(f"PHD2 {axis.upper()} 修正强度不可调 · {error}")
                        continue
                    if 0 < base <= 1:
                        self.initial[axis] = base
                        self.progress(f"PHD2 {axis.upper()} · {self.algorithms[axis]} · 当前修正强度 {base:.0%}")
                self.initial["exposure"] = self.call("get_exposure")
                if self.adjust_exposure:
                    self.durations = sorted(v for v in self.call("get_exposure_durations") if v > 0)
            self.watch_events()
        except Exception as error:
            if not self.stop.is_set() and not self.cancel.is_set():
                with self.lock:
                    self.error = str(error)
                self.progress(f"导星反馈中断 · {error}")

    def watch_events(self):
        reconnect_deadline = None
        while not self.stop.is_set() and not self.cancel.is_set() and not self.ended.is_set():
            try:
                if reconnect_deadline and self.adjust and self.call("get_profile")["id"] != self.profile:
                    raise EquipmentError("PHD2 配置已更换，已停止自动恢复导星反馈")
                with create_connection(self.address, timeout=min(3, self.timeout)) as wire:
                    wire.settimeout(.25)
                    if reconnect_deadline:
                        self.progress("已重新连接 PHD2，等待导星重新稳定")
                    self.read_events(wire)
            except OSError as error:
                if self.stop.is_set() or self.cancel.is_set():
                    return
                if self.last or reconnect_deadline is None:
                    reconnect_deadline = monotonic() + self.timeout
                    self.progress(f"PHD2 反馈连接中断，正在尝试重连 · {error}")
                self.interrupt()
                self.active = False
                self.settling = False
                self.last_frame = self.time_origin = self.previous_timing = None
                self.periods.clear()
                with self.lock:
                    self.last = 0
                if monotonic() >= reconnect_deadline:
                    raise EquipmentError("PHD2 反馈连接未能恢复，请检查 PHD2 和网络") from error
                self.stop.wait(.25)

    def read_events(self, wire):
        buffer = b""
        while not self.stop.is_set() and not self.cancel.is_set() and not self.ended.is_set():
            try:
                block = wire.recv(16384)
            except timeout:
                continue
            if not block:
                raise ConnectionError("PHD2 关闭了事件连接")
            buffer += block
            if len(buffer) > 1000000:
                raise EquipmentError("PHD2 事件过长")
            while b"\n" in buffer and not self.ended.is_set():
                line, buffer = buffer.split(b"\n", 1)
                if line.strip():
                    self.event(json.loads(line))

    def interrupt(self, *, recover=True):
        self.saturated_frames = 0
        with self.lock:
            self.good = 0
            self.recovering = recover
            self.interruptions += 1
        self.samples.clear()
        self.review.clear()
        self.proposal = None

    def measurement_time(self, frame, stamp, received):
        if type(frame) is not int or type(stamp) not in (int, float) or not isfinite(stamp):
            self.previous_timing = None
            return received
        # GuideStep.Time uses PHD2's session clock, also when PHD2 runs remotely.
        # The smallest observed clock offset excludes socket backlog from a frame's age.
        offset = received - stamp
        self.time_origin = offset if self.time_origin is None else min(self.time_origin, offset)
        measured = self.time_origin + stamp
        if self.previous_timing:
            last_frame, last_stamp, last_received = self.previous_timing
            interval = stamp - last_stamp
            delivery_jitter = abs((received - last_received) - interval)
            if frame == last_frame + 1 and interval > 0 and delivery_jitter <= max(.5, interval * .2):
                if not self.periods:
                    self.periods = [self.cadence, self.cadence]
                self.periods = (self.periods + [interval])[-3:]
                self.cadence = median(self.periods)
        self.previous_timing = frame, stamp, received
        return measured

    def event(self, event):
        kind = event.get("Event")
        if self.ended.is_set():
            return
        if kind in ("GuidingStopped", "LoopingExposures", "LoopingExposuresStopped") or (
                kind == "AppState" and event.get("State") in ("Stopped", "Selected", "Looping")):
            self.interrupt()
            self.ended.set()
            self.progress("PHD2 导星已结束")
            return
        if kind == "AppState":
            self.active = event.get("State") in ("Guiding", "LostLock")
            self.interrupt(recover=self.recovering or event.get("State") == "LostLock")
            return
        if kind in ("StartGuiding", "Resumed", "SettleDone"):
            self.active = kind != "SettleDone" or event.get("Status") == 0
            self.settling = False
            # A successful PHD2 settle has already observed the requested
            # duration. Frames skipped during a dither are not a second loss.
            settled = kind == "SettleDone" and self.active
            self.interrupt(recover=not settled and (self.recovering or not self.active))
            if settled:
                self.last_frame = self.previous_timing = None
                with self.lock:
                    self.last = 0
            return
        if kind in ("SettleBegin", "Settling"):
            self.settling = True
            self.interrupt()
            return
        if kind in ("Paused", "StartCalibration", "CalibrationFailed"):
            self.active = False
            self.interrupt()
            return
        if kind in ("StarLost", "LockPositionLost", "CalibrationDataFlipped", "GuidingDithered"):
            self.interrupt()
            return
        if kind != "GuideStep" or self.settling or not self.active:
            return
        axes = primary_guide_axes(event, self.ao_name)
        if axes is None:
            return
        frame = event.get("Frame")
        stamp = event.get("Time")
        if (("Frame" in event and (type(frame) is not int or frame < 0))
                or ("Time" in event and (type(stamp) not in (int, float) or not 0 <= stamp < float("inf")))):
            self.interrupt()
            return
        if type(frame) is int:
            if self.last_frame is not None and frame != self.last_frame + 1:
                self.interrupt()
                if frame <= self.last_frame:
                    return
            self.last_frame = frame
        try:
            ra, dec, snr = (float(event[key]) for key in (*axes, "SNR"))
        except (KeyError, TypeError, ValueError, OverflowError):
            self.interrupt()
            return
        error_code = event.get("ErrorCode", 0)
        if (type(error_code) is not int or error_code not in (0, 1)
                or not all(isfinite(x) for x in (ra, dec, snr)) or snr <= 0):
            self.interrupt()
            return
        now = monotonic()
        freshness = max(5, self.cadence * 2.5)
        measured = self.measurement_time(frame, stamp, now)
        if now - measured > freshness or (self.last and measured <= self.last and event.get("Time") is not None):
            self.interrupt()
            return
        if self.last and measured - self.last > freshness:
            self.interrupt()
        with self.lock:
            self.last = measured
            if hypot(ra, dec) <= self.tolerance:
                if not self.good:
                    self.stable_since = measured
                self.good += 1
                # Only fresh observations can establish recovery. A timer or
                # three rapid samples alone cannot qualify a short quiet gap.
                if self.good >= 3 and measured - self.stable_since >= self.recovery_seconds:
                    self.recovering = False
            else:
                self.good = 0
                self.recovering = True
                self.interruptions += 1
        self.saturated_frames = self.saturated_frames + 1 if error_code == 1 else 0
        # Borderline clipping and dithers can restart the streak repeatedly.
        # Limit log entries while the panel still reports each clipped frame.
        if (self.saturated_frames >= 3 and
                (self.last_saturation_notice is None or now - self.last_saturation_notice >= 300)):
            self.last_saturation_notice = now
            self.progress("PHD2 导星星点持续饱和，仍按位置误差判断稳定性，饱和帧不参与自动调参。"
                          "请缩短导星曝光、降低增益或改选较暗星点")
        if not self.adjust:
            return
        if error_code == 1 or event.get("RALimited") or event.get("DecLimited"):
            self.samples.clear()
            self.review.clear()
            self.proposal = None
            return
        self.samples.append((ra, dec, snr, pulse(event, "RA"), pulse(event, "DEC")))
        if len(self.samples) == WINDOW:
            self.tune()
            self.samples.clear()

    def read_parameter(self, key, cleanup=False):
        if key == "exposure":
            return self.call("get_exposure", cleanup=cleanup)
        return self.call("get_algo_param", [key, "aggression"], cleanup=cleanup)

    def write_parameter(self, key, value, cleanup=False):
        if key == "exposure":
            self.call("set_exposure", [value], cleanup=cleanup)
        else:
            self.call("set_algo_param", [key, "aggression", value], cleanup=cleanup)

    def same_algorithm(self, key, cleanup=False):
        return key not in self.algorithms or self.call(
            "get_algo_param", [key, "algorithmName"], cleanup=cleanup) == self.algorithms[key]

    def change(self, key, value):
        current = self.applied.get(key, self.initial[key])
        if abs(value - current) < .0001:
            return False
        if self.call("get_profile")["id"] != self.profile:
            raise EquipmentError("PHD2 设备配置已切换，请重新开始计划")
        if not self.same_algorithm(key) or abs(self.read_parameter(key) - current) > .0001:
            self.overridden.add(key)
            self.applied.pop(key, None)
            self.progress(f"PHD2 参数 {key} 已由外部修改，保留新值并停止调节此项")
            return False
        self.uncertain[key] = value
        self.write_parameter(key, value)
        self.applied[key] = self.uncertain.pop(key)
        if key == "exposure":
            self.cadence = value / 1000
        self.last_adjust = monotonic()
        if key == "exposure":
            change = f"导星曝光 {current / 1000:g} s → {value / 1000:g} s"
        else:
            change = f"{key.upper()} 修正强度 {current:.0%} → {value:.0%}"
        self.progress(f"PHD2 自动调节 · {change}")
        return True

    def tune(self):
        ra, dec, snr, ra_pulses, dec_pulses = zip(*self.samples)
        axis_rms = {axis: sqrt(sum(x*x for x in values) / len(values))
                    for axis, values in (("ra", ra), ("dec", dec))}
        rms = hypot(axis_rms["ra"], axis_rms["dec"])
        quality = median(snr)
        if self.trial:
            trial = self.trial
            tuned_axis = axis_rms.get(trial.key, rms)
            self.review.append((rms, tuned_axis, quality))
            degraded = rms > trial.rms * 1.25 + .1 or tuned_axis > trial.axis_rms * 1.25 + .1
            if not degraded and (len(self.review) < 2 or monotonic() - self.last_adjust < 20):
                self.review = self.review[-2:]
                return
            result_rms = sqrt(sum(r*r for r, _, _ in self.review) / len(self.review))
            result_axis = sqrt(sum(a*a for _, a, _ in self.review) / len(self.review))
            result_snr = median(q for _, _, q in self.review)
            if trial.key == "exposure":
                improved = result_snr >= trial.snr * 1.10 if trial.increasing_exposure else result_snr >= 10
            else:
                improved = result_axis < trial.axis_rms * .95 and result_rms <= trial.rms * 1.05
            self.trial = None
            self.review.clear()
            if degraded or not improved:
                value = self.applied[trial.key]
                if self.change(trial.key, trial.previous):
                    self.rejected.add((trial.key, value))
                    self.progress(f"PHD2 试调回退 · 总 RMS {trial.rms:.2f} → {result_rms:.2f} px"
                                  f" · SNR {trial.snr:.1f} → {result_snr:.1f}")
            else:
                self.progress(f"PHD2 试调保留 · 总 RMS {trial.rms:.2f} → {result_rms:.2f} px"
                              f" · SNR {trial.snr:.1f} → {result_snr:.1f}")
            return
        if monotonic() - self.last_adjust < 45:
            self.proposal = None
            return
        key, value = self.propose(ra, dec, quality, ra_pulses, dec_pulses)
        if key is None or (key, value) in self.rejected:
            self.proposal = None
            return
        if self.proposal is None or self.proposal[:2] != (key, value):
            self.proposal = key, value, rms, axis_rms.get(key, rms), quality, monotonic()
            return
        _, _, last_rms, last_axis, last_snr, began = self.proposal
        if monotonic() - began < 20:
            return
        self.proposal = None
        current = self.applied.get(key, self.initial[key])
        if self.change(key, value):
            self.trial = TuningTrial(key, current, hypot(last_rms, rms) / sqrt(2),
                                     hypot(last_axis, axis_rms.get(key, rms)) / sqrt(2),
                                     (last_snr + quality) / 2, key == "exposure" and value > current)

    def propose(self, ra, dec, quality, ra_pulses, dec_pulses):
        base = self.initial["exposure"]
        current = self.applied.get("exposure", base)
        if quality < 10:
            if not self.adjust_exposure or "exposure" in self.overridden:
                return None, None
            longer = [x for x in self.durations if current < x <= min(5000, base * 2)]
            return ("exposure", longer[0]) if longer else (None, None)
        if self.adjust_exposure and quality >= 18 and current > base and "exposure" not in self.overridden:
            shorter = [x for x in self.durations if base <= x < current]
            if shorter:
                return "exposure", shorter[-1]
        for key, errors, pulses in (("ra", ra, ra_pulses), ("dec", dec, dec_pulses)):
            if key not in self.initial or key in self.overridden:
                continue
            delta = aggression_delta(errors, pulses, self.tolerance / 2)
            if delta:
                base = self.initial[key]
                current = self.applied.get(key, base)
                value = round(max(.01, base - .12, min(1., base + .12, current + delta)), 4)
                if value != current and (key, value) not in self.rejected:
                    return key, value
        return None, None

    def wait_ready(self):
        deadline = monotonic() + self.timeout
        notified = False
        while monotonic() < deadline:
            check_cancel(self.cancel)
            with self.lock:
                if self.error:
                    raise EquipmentError(self.error)
                if self.ended.is_set():
                    raise EquipmentError("PHD2 导星已结束")
                recovering = self.recovering
                if not recovering and self.good >= 3 and monotonic() - self.last < max(5, self.cadence * 2.5):
                    return self.interruptions
            if recovering and not notified and self.recovery_seconds:
                self.progress(f"导星反馈异常，等待连续稳定 {self.recovery_seconds:g} 秒且至少三帧达标")
                notified = True
            self.cancel.wait(.15)
        raise EquipmentError("导星反馈未恢复稳定，已停止开启新曝光。请检查星点、云量和赤道仪跟踪")

    def frame_notice(self, initial):
        with self.lock:
            if self.error:
                return "导星反馈中断 · " + self.error
            if self.interruptions != initial or monotonic() - self.last > max(5, self.cadence * 2.5):
                return "本帧采集期间（含相机读出）导星超差或反馈中断，请检查星形"
        return ""

    def __enter__(self):
        self.cadence = max(1, self.call("get_exposure") / 1000)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        if self.applied or self.uncertain:
            if self.call("get_profile", cleanup=True)["id"] != self.profile:
                raise EquipmentError("PHD2 配置已更换，请核对原配置的导星参数")
            failures = []
            for key in dict.fromkeys((*self.applied, *self.uncertain)):
                try:
                    if not self.same_algorithm(key, True):
                        self.progress(f"PHD2 {key.upper()} 算法已切换，请核对原算法参数")
                        continue
                    current = self.read_parameter(key, True)
                    if abs(current - self.initial[key]) < .0001:
                        continue
                    owned = [values[key] for values in (self.applied, self.uncertain) if key in values]
                    if any(abs(current - last) < .0001 for last in owned):
                        self.write_parameter(key, self.initial[key], True)
                    else:
                        self.progress(f"PHD2 参数 {key} 已由外部修改，保留新值")
                except (OSError, EquipmentError) as error:
                    failures.append(str(error))
            if failures:
                raise EquipmentError("恢复 PHD2 参数失败 · " + "、".join(failures))
            self.progress("PHD2 自动调节已结束，已核对导星参数")
