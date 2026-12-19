"""Manage INDI processes started by the terminal."""

from contextlib import contextmanager
from pathlib import Path
from socket import create_connection
from subprocess import Popen, STDOUT, TimeoutExpired
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic

from .components import local_indi_command
from .indi import EquipmentError, check_cancel


@contextmanager
def local_service(host, port, drivers, *, log=None):
    with TemporaryDirectory(prefix="astroweave-indi-") as directory:
        command = local_indi_command(host, port, drivers, Path(directory))
        with Popen(command, stdout=log, stderr=STDOUT if log is not None else None,
                   start_new_session=True) as process:
            try:
                yield process
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(3)
                    except TimeoutExpired:
                        process.kill()
                        process.wait()


@contextmanager
def ready_service(host, port, drivers, cancel):
    with TemporaryFile() as log, local_service(host, port, drivers, log=log) as process:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            check_cancel(cancel)
            if process.poll() is not None:
                break
            try:
                with create_connection((host, port), timeout=.3):
                    break
            except ConnectionRefusedError:
                cancel.wait(.12)
        else:
            raise EquipmentError(f"本机 INDI 在 {host}:{port} 启动超时")
        if process.poll() is not None:
            log.seek(max(0, log.seek(0, 2) - 1200))
            lines = log.read().decode(errors="replace").strip().splitlines()
            detail = lines[-1] if lines else f"退出码 {process.returncode}"
            raise EquipmentError(f"本机 INDI 启动失败 · {detail}")
        yield
