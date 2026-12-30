"""Bounded full-field autofocus for cameras and absolute INDI focusers."""

from contextlib import nullcontext
from math import ceil, floor, isfinite
from statistics import median
from time import time

from .focus_stars import field_fwhm
from .indi import EquipmentError, ImageTransferError, IndiClient, check_cancel
from .observing import camera_bayer, capture_frame, prepare_camera


class FocusQualityError(EquipmentError):
    pass


FOCUS_POSITION = "ABS_FOCUS_POSITION"
FOCUS_AXIS = "FOCUS_ABSOLUTE_POSITION"


def focus_position(client, focus):
    vector = client.property(focus, FOCUS_POSITION)
    if vector.state in ("Busy", "Alert") or vector.permission == "ro" or FOCUS_AXIS not in vector.bounds:
        raise EquipmentError("电调焦未就绪或驱动未提供可写的绝对位置与行程")
    return vector


class FocusSearch:
    def __init__(self, start, bounds, step, driver_compensation, position, sample, report, backlash):
        self.start = self.current = start
        self.direction = 0
        self.low = max(bounds[0], start - 12*step)
        self.high = min(bounds[1], start + 12*step)
        self.step = step
        self.driver_compensation = driver_compensation
        self.overscan = 0 if driver_compensation else step
        self.position, self.sample, self.report = position, sample, report
        self.backlash = backlash
        self.values = {}

    def go(self, target):
        if target != self.current:
            self.position(target)
            self.direction = 1 if target > self.current else -1
            self.current = target

    def approach(self, target, *, repeat=False):
        if target < self.low or target > self.high:
            raise FocusQualityError("候选位置超出本次行程")
        if self.overscan and (target < self.current or self.direction < 0 or repeat):
            preload = max(self.low, target - self.overscan)
            if target - preload < self.overscan:
                self.report(f"靠近行程下限 · 可用消隙距离 {target-preload} 步")
            self.go(preload)
        self.go(target)

    def read(self, target):
        self.approach(target)
        try:
            value = self.sample(target)
        except FocusQualityError as error:
            self.report(str(error))
            return
        self.values[target] = value

    def bracket(self):
        best = min(self.values, key=self.values.get)
        threshold = self.values[best] + max(.12, .06*self.values[best])
        left = [p for p, v in self.values.items() if p < best and v >= threshold]
        right = [p for p, v in self.values.items() if p > best and v >= threshold]
        return max(left, default=None), best, min(right, default=None)

    def run(self):
        self.values[self.start] = self.sample(self.start)
        if self.high - self.low < 4:
            raise FocusQualityError("可用行程不足，无法测量焦点两侧")
        if self.overscan and self.start > self.low:
            self.approach(self.start, repeat=True)
            self.values[self.start] = self.sample(self.start)
        for scale in (1, 2, 4, 8):
            left, _, right = self.bracket()
            for needed, direction in ((left is None, -1), (right is None, 1)):
                target = min(self.high, max(self.low, self.start + direction*scale*self.step))
                if needed and target not in self.values:
                    self.report(f"粗调 · 相对起点 {target-self.start:+d} 步")
                    self.read(target)
                    if scale == 1 and target not in self.values and abs(target-self.start) > 1:
                        self.report("初始步长处星点不足 · 减半步长重新取样")
                        self.read((target + self.start) // 2)
            left, best, right = self.bracket()
            if left is not None and right is not None:
                break
        else:
            raise FocusQualityError("行程内未测到焦点两侧显著变宽。请检查步长、打滑或初始焦点")

        if self.overscan:
            # Compare opposite approaches on a measured slope, away from the flat minimum.
            span = self.values[right] - self.values[best]
            extra = min(self.high - right, 2*self.step)
            if extra >= self.step:
                self.go(right + extra)
                self.go(right)
                try:
                    reverse = self.sample(right)
                    delta = reverse - self.values[right]
                    if delta > max(.12, .06*self.values[right]):
                        estimate = ceil(delta * (right-best) / span)
                        self.overscan = min(4*self.step, max(self.step, ceil(1.25*estimate)))
                        self.backlash(f"表观空程约 {estimate} 步 · 同向消隙 {self.overscan} 步")
                    else:
                        self.backlash(f"反向复测差值 {delta:+.2f} px · 保持同向消隙 {self.step} 步")
                except FocusQualityError:
                    self.backlash("反向复测星点不足 · 保留同向消隙")
            else:
                self.backlash("靠近行程上限 · 跳过空程估计，保持同向消隙")
        # Refine the measured valley by bisection on either side of its best sample.
        resolution = max(1, self.step // 8)
        for _ in range(7):
            positions = sorted(self.values)
            best = min(positions, key=self.values.get)
            index = positions.index(best)
            if not 0 < index < len(positions)-1:
                raise FocusQualityError("最优点缺少双侧测量")
            neighbours = positions[index-1], positions[index+1]
            candidates = [(p+best)//2 for p in neighbours if abs(p-best) > resolution]
            new = [p for p in candidates if p not in self.values]
            if not new:
                break
            self.report(f"细调 · 当前最小中值 {self.values[best]:.2f} px · 步长 {abs(new[0]-best)} 步")
            for target in new:
                self.read(target)
            if not any(p in self.values for p in new):
                break
        best = min(self.values, key=self.values.get)
        expected = self.values[best]
        for attempt in range(2):
            self.approach(best, repeat=True)
            verified = median((self.sample(best), self.sample(best)))
            if abs(verified-expected) <= max(.18, .10*expected):
                return f"自动对焦完成 · 位置 {best} 步 · 复核 FWHM 中值 {verified:.2f} px"
            if attempt == 0:
                self.overscan = min(4*self.step, 2*self.overscan)
                self.report(f"焦点复核偏差 {verified-expected:+.2f} px · 重新接近并复拍")
                if self.overscan:
                    self.backlash(f"复核重试 · 同向消隙 {self.overscan} 步")
        raise FocusQualityError("焦点复核不一致，请检查空程、打滑、云层或视宁度")


def autofocus(rig, options, cancel, progress, preview, backlash, *, client=None, deadline=None, sky=None):
    from .usb_camera import observing_link

    camera, focus = (rig["names"][key] for key in ("camera", "focus"))

    def remaining():
        return float("inf") if deadline is None else deadline - time()

    with (nullcontext(client) if client is not None else
          observing_link(rig, {"camera", "focus"}, cancel, IndiClient)) as client:
        for name in (camera, focus):
            if not name or not client.equipment(name).connected:
                raise EquipmentError("请先连接拍摄相机和电调焦")
        client.discover_equipment(.35)
        vector = focus_position(client, focus)
        try:
            start = round(float(vector.values[FOCUS_AXIS]))
        except (KeyError, ValueError, OverflowError) as error:
            raise EquipmentError("驱动未返回有效的电调焦起始位置") from error
        low, high = vector.bounds[FOCUS_AXIS]
        travel = client.vectors.get((focus, "FOCUS_MAX"))
        if travel and float(travel.values.get("FOCUS_MAX_VALUE", 0)) > 0:
            high = min(high, float(travel.values["FOCUS_MAX_VALUE"]))
        if not all(isfinite(x) for x in (low, high)) or not low <= start <= high:
            raise EquipmentError("驱动返回的电调焦位置或行程无效")
        stream = client.vectors.get((camera, "CCD_VIDEO_STREAM"))
        if client.property(camera, "CCD_EXPOSURE").state == "Busy" or (stream and stream.values.get("STREAM_ON") == "On"):
            raise EquipmentError("拍摄相机正在曝光或传输视频，请结束后开始对焦")
        prepare_camera(client, camera, {**options, "frame": "LIGHT", "gain": -1, "offset": -1})
        debayer = options["binning"] == "1×1"
        pattern = camera_bayer(client, camera) if debayer else ""
        driver = client.vectors.get((focus, "FOCUS_BACKLASH_TOGGLE"))
        steps = client.vectors.get((focus, "FOCUS_BACKLASH_STEPS"))
        has_backlash_steps = steps is not None and float(steps.values.get("FOCUS_BACKLASH_VALUE", 0)) > 0
        compensated = (bool(driver and driver.values.get("INDI_ENABLED") == "On") if steps is None
                       else has_backlash_steps and (driver is None or driver.values.get("INDI_ENABLED") == "On"))
        backlash("驱动已启用空程补偿" if compensated else f"同向接近 · 初始消隙 {options['step']} 步")
        min_stars = 3

        def sample(position):
            nonlocal min_stars
            for attempt in range(2):
                check_cancel(cancel)
                allowance = remaining() - options["exposure"]
                if allowance <= 0:
                    raise EquipmentError("目标观测窗口剩余时间不足，已停止自动对焦")
                progress(f"位置 {position} 步 · 正在曝光并测量全场星点")
                step = {"kind": "refocus", "deadline": deadline} if deadline is not None else {}
                if sky is not None:
                    step["sky"] = sky
                _, frame = capture_frame(client, camera, options["exposure"], rig, step, cancel, progress,
                                         bayer=pattern, debayer=debayer)
                width, count = field_fwhm(frame, cancel)
                preview(frame, position, width, count)
                if count >= min_stars:
                    progress(f"{position} 步 · {count} 颗星 · FWHM 中值 {width:.2f} px")
                    if position == start and min_stars == 3:
                        min_stars = max(3, count // 5)
                    return width
                progress(f"有效星点 {count} / 至少 {min_stars} · " + ("正在复拍" if not attempt else "此采样点无效"))
            raise FocusQualityError(f"位置 {position} 步星点不足。请检查曝光、饱和及初始焦点")

        def position(target):
            check_cancel(cancel)
            allowance = remaining() - options["settle"]
            if allowance <= 0:
                raise EquipmentError("目标观测窗口剩余时间不足，已停止自动对焦")
            progress(f"电调焦移动到 {target} 步")
            try:
                client.position(focus, FOCUS_POSITION, FOCUS_AXIS, target, seconds=min(90, allowance))
            except (EquipmentError, OSError) as error:
                stopped = client.abort(focus, "FOCUS_ABORT_MOTION")
                detail = "已发送停止请求" if stopped else "未能发送停止请求，请核查电调焦状态"
                raise EquipmentError(f"移动至 {target} 步中断 · {error} · {detail}") from error
            if cancel.wait(options["settle"]):
                check_cancel(cancel)

        search = FocusSearch(start, (ceil(low), floor(high)), options["step"], compensated,
                             position, sample, progress, backlash)
        try:
            return search.run()
        except (FocusQualityError, ImageTransferError) as error:
            check_cancel(cancel)
            search.approach(start, repeat=search.current != start)
            raise EquipmentError(f"{error} · 电调焦位于起始位置 {start} 步") from error
