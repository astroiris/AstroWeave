"""One offline IERS policy for the desktop and observation workers."""

from contextlib import ExitStack, contextmanager
from threading import Lock

from astropy.utils import iers


_guard = Lock()
_users = 0
_restore = ExitStack()


@contextmanager
def report_orientation_once(progress):
    """Aggregate only the two known offline accuracy warnings for a CLI run."""
    from astropy import log

    emitted = False

    def report(record):
        nonlocal emitted
        if record.levelname != "WARNING" or not record.getMessage().startswith((
                "Tried to get polar motions for times ", "IERSDegradedAccuracyWarning:")):
            return True
        if not emitted:
            emitted = True
            progress("精度提示 · 时刻超出离线 IERS 数据范围，地平坐标为估算值，精确指向请用拍照解算复核。")
        return False

    log.addFilter(report)
    try:
        yield
    finally:
        log.removeFilter(report)


@contextmanager
def offline_iers():
    """Use bundled Earth rotation data even after its 30-day refresh deadline.

    Astropy's configuration is process-wide. Planning can overlap the mount
    clock and polar alignment, so restore settings only after the last user
    leaves. The lock never covers the coordinate calculations themselves.
    """
    global _users, _restore
    with _guard:
        if not _users:
            with ExitStack() as stack:
                stack.enter_context(iers.conf.set_temp("auto_download", False))
                stack.enter_context(iers.conf.set_temp("auto_max_age", None))
                stack.enter_context(iers.conf.set_temp("iers_degraded_accuracy", "warn"))
                _restore = stack.pop_all()
        _users += 1
    try:
        yield
    finally:
        with _guard:
            _users -= 1
            if not _users:
                _restore.close()
