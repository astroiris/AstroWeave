"""Offline smoke test. Run with the Windows package's runtime/python.exe."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    runtime = Path(sys.executable).resolve().parent
    app = runtime.parent
    if sys.platform != "win32" or not (app / "astrow.exe").is_file():
        raise SystemExit("请用 AstroWeave 目录下的 runtime\\python.exe 运行此检查")
    for path in (app / "AstroWeave.exe", runtime / "vcruntime140_1.dll",
                 runtime / "Lib/site-packages/rawpy/msvcp140.dll"):
        if not path.is_file():
            raise SystemExit(f"安装包缺少 {path.relative_to(app)}")

    with TemporaryDirectory(prefix="AstroWeave 测试 ") as folder:
        # The launcher embeds Python. A basic offline operation loads NumPy
        # with the launcher's DLL search path and writes only this test INI.
        config = Path(folder) / "test.ini"
        subprocess.run([app / "astrow.exe", "--config", config, "server", "127.0.0.1", "19651"],
                       cwd=folder, check=True, timeout=30)
        if not config.is_file() or b"19651" not in config.read_bytes():
            raise SystemExit("终端未能写入临时配置")
        print("通过 · 终端入口和临时配置")

    # Match the worker's import order. Loading Qt before LibRaw could hide
    # a missing C++ runtime on machines with no system redistributable.
    from astroweave.wpd import Transport
    from astropy.io import fits
    import rawpy

    Transport()  # Loads the native WPD bridge without enumerating or opening any cameras.
    print(f"通过 · USB 组件、FITS 和 NEF 解码器（{fits.__name__}、rawpy {rawpy.__version__}）")

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtWidgets import QApplication, QWidget

    qt = QApplication([])
    preview = QWidget()
    if preview.grab().isNull():
        raise SystemExit("Qt 离屏绘制失败")
    preview.close()
    qt.quit()
    print("通过 · Qt 离屏绘制。未访问相机或触发快门。")


if __name__ == "__main__":
    main()
