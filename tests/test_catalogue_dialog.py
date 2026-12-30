"""Exercise the desktop downloader against a local TAP-like busy server."""

from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from astroweave import catalogues as packs
from astroweave.catalogue_dialog import CatalogueDialog

PAYLOAD = b"Name;RA;Dec;Type;MajAx;V-Mag;NGC;IC;Common names\nIC0712A;01:30:00;-00:30:00;G;9.8;12.3;;;Test\n"


def until(condition):
    limit = monotonic() + 12
    while not condition():
        if monotonic() > limit:
            raise AssertionError("Catalogue dialog did not reach its expected state")
        QTest.qWait(20)


class CatalogueDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.responses, self.requests = [503, 200], []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.requests.append(self.path)
                status = test.responses.pop(0) if test.responses else 404
                body = PAYLOAD if status == 200 else b"busy"
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Retry-After", "1")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        worker = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/pack"
        tiny = replace(packs.SOURCES["ic"], url=url, digest=sha256(PAYLOAD).hexdigest())
        self.enterContext(patch.dict(packs.SOURCES, {"ic": tiny}))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(packs, "directory", return_value=folder))
        self.dialog = CatalogueDialog(None)
        self.dialog.show()
        self.addCleanup(self.dialog.close)
        self.get = self.dialog.entries["ic"][1]

    def test_busy_service_recovers_without_duplicate_request(self):
        self.get.click()
        until(self.dialog.retry.isActive)
        self.assertTrue(self.dialog.stop.isVisible())
        self.assertIn("503", self.dialog.status.text())
        self.assertFalse(self.get.isEnabled())
        self.dialog.download("gaia")
        self.assertEqual(self.dialog.key, "ic")
        until(lambda: not self.dialog.busy())
        self.assertEqual(self.requests, ["/pack", "/pack"])
        self.assertIn("已安装", self.dialog.entries["ic"][0].text())
        self.assertEqual(packs.data_path("ic").read_bytes(), PAYLOAD)
        self.assertTrue(self.get.isEnabled())

    def test_cancel_and_close_during_backoff_preserves_previous_file(self):
        self.responses = [429, 503]
        packs.data_path("ic").write_bytes(PAYLOAD)
        self.get.click()
        until(self.dialog.retry.isActive)
        self.dialog.stop.click()
        self.assertFalse(self.dialog.busy())
        self.assertTrue(self.get.isEnabled())
        self.assertIn("取消", self.dialog.status.text())
        self.get.click()
        until(self.dialog.retry.isActive)
        self.dialog.reject()
        until(lambda: not self.dialog.isVisible())
        self.assertFalse(self.dialog.busy())
        QTest.qWait(1100)
        self.assertEqual(self.requests, ["/pack", "/pack"])
        self.assertEqual(packs.data_path("ic").read_bytes(), PAYLOAD)

    def test_file_install_and_open_directory_are_offline(self):
        path = packs.directory() / "另一个名称.data"
        path.write_bytes(PAYLOAD)
        with patch("astroweave.catalogue_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.dialog.local.click()
        until(lambda: not self.dialog.busy())
        self.assertIn("已安装", self.dialog.status.text())
        self.assertTrue(self.dialog.folder.isEnabled())
        with patch("astroweave.catalogue_dialog.QDesktopServices.openUrl", return_value=True) as show:
            self.dialog.folder.click()
        self.assertEqual(Path(show.call_args.args[0].toLocalFile()), packs.directory())
        self.assertEqual(self.requests, [])
