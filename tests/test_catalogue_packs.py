"""Offline catalogue fixtures. No download or write to a real observer profile."""

from dataclasses import replace
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError

from astroweave import catalogues as packs
from astroweave.indi import Cancelled
from astroweave.sky import catalogue
from astroweave.targets import resolve_targets


def nebula(index, name, x, prefix=21, kind="DN"):
    fields = [""] * 45
    fields[0:8] = [str(index), str(x), "12.3", "99", "4", kind, "Test", "58.3"]
    fields[prefix] = str(name)
    return "\t".join(fields) + "\n"


IC = ("Name;RA;Dec;Type;MajAx;V-Mag;NGC;IC;Common names\n"
      "IC0712A;01:30:00;-00:30:00;G;9.8;12.3;;;Test Cloud\n"
      "IC0801;03:12:30;+27:20:00;Dup;;;0700;;\n"
      "IC0802;06:33:32;+29:20:00;NonEx;;;;;\n"
      "NGC0803;06:33:32;+29:20:00;G;;;;;\n"
      "NGC0224;01:30:00;+00:30:00;G;177.8;;;;\n").encode()
CLOUDS = (nebula(111, 702, 3.14) + nebula(112, 702, 15.12)
          + nebula(113, 900, 78, 24, "HII")).encode()
BRIGHT = (b"source_id,ra,dec,phot_g_mean_mag\r\n"
          b"7123456789123456789,359.9,0,5\r\n"
          b"201122334455667788,1,-2.1,8\r\n")
NORMAL = (b"201122334455667788,1.000000,-2.100000,8.0000\n"
          b"7123456789123456789,359.900000,0.000000,5.0000\n")


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.folder = Path(tmp) / "catalogues"
        self.enterContext(patch.object(packs, "directory", return_value=self.folder))
        self.enterContext(patch.object(packs, "GAIA_ROWS", 2))
        self.enterContext(patch.dict(packs.SOURCES, {
            key: replace(packs.SOURCES[key], digest=sha256(payload).hexdigest())
            for key, payload in (("nebulae", CLOUDS), ("ic", IC), ("gaia", NORMAL))
        }))
        self.stop = Event()
        self.remote = self.enterContext(patch.object(packs, "urlopen", side_effect=AssertionError("network")))

    def test_built_in_layer_has_no_dependency_on_optional_network_or_disk(self):
        self.assertTrue(catalogue().exact("M31"))
        self.assertFalse(packs.installed())
        self.assertFalse(self.folder.exists())
        self.remote.assert_not_called()
        with self.assertRaisesRegex(ValueError, "下载"):
            resolve_targets("Gaia DR3 7123456789123456789")
        with self.assertRaises(ValueError):
            packs.data_path("../invalid")

    def test_index_refresh_ambiguity_and_ic_aliases(self):
        self.assertEqual(packs.install("nebulae", CLOUDS, self.stop), 3)
        with self.assertRaisesRegex(ValueError, "@111.*@112"):
            resolve_targets("sh2-702")
        self.assertEqual(resolve_targets("sh2-0702 @111"), [("Sh2-702 @111", 3.14, 12.3)])
        self.assertEqual(resolve_targets("Sharpless 702 @112")[0][1], 15.12)
        self.assertIsNone(catalogue().extended["Sh2-702 @111"].magnitude)
        self.assertEqual(catalogue().extended["LDN 900"].magnitude, 4)
        self.assertEqual(packs.install("ic", IC, self.stop), 2)
        self.assertEqual(resolve_targets("IC0712A"), [("IC 712A", 22.5, -.5)])
        self.assertEqual(resolve_targets("IC712A"), resolve_targets("Test Cloud"))
        self.assertEqual(resolve_targets("IC801"), resolve_targets("NGC700"))
        self.assertIsNone(catalogue().exact("IC802"))
        packs.data_path("ic").unlink()
        self.assertIsNone(catalogue().exact("IC712A"))
        self.assertTrue(catalogue().exact("ldn900"))

    def test_gaia_ids_preserve_exact_digits_and_viewport_wrap(self):
        self.assertEqual(packs.install("gaia", BRIGHT, self.stop), 2)
        sky = catalogue()
        target = resolve_targets("Gaia DR3 7123456789123456789")[0]
        self.assertEqual(target, ("Gaia DR3 7123456789123456789", 359.9, 0))
        self.assertEqual(sky.exact("gaia7123456789123456789"), target)
        self.assertIsNone(sky.exact("gaia7123456789123456788"))
        self.assertEqual(len(list(sky.gaia.visible(0, 0, 10, 20))), 2)
        self.assertEqual(len(list(sky.gaia.visible(0, 0, 50, 20))), 1)
        self.assertFalse(list(sky.gaia.visible(0, 0, 100, 20)))
        for payload in (BRIGHT.replace(b"359.9", b"nan"), BRIGHT.replace(b"359.9", b"359.8"),
                        BRIGHT.splitlines()[0], BRIGHT.replace(b"-2.1,8", b"-2.1,9")):
            with self.assertRaises(ValueError):
                packs.install("gaia", payload, self.stop)
        self.assertEqual(packs.data_path("gaia").read_bytes(), BRIGHT)

    def test_type_and_angular_size_filters_preserve_existing_ngc_positions(self):
        before = resolve_targets("M31")[0]
        packs.install("ic", IC, self.stop)
        packs.install("nebulae", CLOUDS, self.stop)
        sky = catalogue()
        self.assertEqual(resolve_targets("NGC224")[0], before)
        self.assertEqual(sky.browse("星系", 120), [before])
        self.assertNotIn(sky.exact("NGC803"), sky.browse("星系", 20))
        self.assertIn("2.96°", sky.description(before))
        self.assertEqual(len(sky.browse("暗星云", 30)), 2)
        self.assertEqual(len(sky.browse("星云", 30)), 1)
        self.assertEqual(sky.browse("星云", 60), [])
        self.assertEqual(sky.browse("", 60), [before])

    def test_partial_download_or_failed_replace_preserves_previous_data(self):
        packs.install("ic", IC, self.stop)
        with self.assertRaises(ValueError):
            packs.install("ic", IC[:-1], self.stop)
        self.remote.side_effect = None
        self.remote.return_value = BytesIO(IC)
        with patch.object(packs.os, "replace", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                packs.download("ic", self.stop)
        self.stop.set()
        with self.assertRaises(Cancelled):
            packs.download("ic", self.stop)
        self.remote.assert_called_once()
        self.assertEqual(list(self.folder.iterdir()), [packs.data_path("ic")])
        self.assertEqual(packs.data_path("ic").read_bytes(), IC)
        packs.data_path("ic").write_bytes(b"broken")
        self.assertIn("重新下载", packs.installed()["ic"][1])
        self.assertIsNone(catalogue().exact("IC712A"))
        self.assertIsNotNone(catalogue().exact("M31"))

    def test_wait_retry_and_install_or_cancel(self):
        self.remote.side_effect = [HTTPError("url", 503, "", {"Retry-After": "3"}, BytesIO()), BytesIO(IC)]
        messages = []
        with patch.object(self.stop, "wait", return_value=False) as wait:
            self.assertEqual(packs.download("ic", self.stop, messages.append), 2)
            wait.assert_called_once_with(3)
        self.assertIn("503", messages[0])
        self.remote.side_effect = HTTPError("url", 429, "", {}, BytesIO())
        self.remote.reset_mock()
        with patch.object(self.stop, "wait", side_effect=lambda _: self.stop.set()):
            with self.assertRaises(Cancelled):
                packs.download("ic", self.stop)
        self.remote.assert_called_once()
        self.assertEqual(packs.data_path("ic").read_bytes(), IC)

    def test_retry_limits_and_server_requested_delays(self):
        with patch.object(packs, "time", return_value=0):
            self.assertEqual(packs.retry_delay(429, 1, "Thu, 01 Jan 1970 00:01:20 GMT"), 80)
        self.assertIsNone(packs.retry_delay(503, 0, "86400"))
        self.assertIsNone(packs.retry_delay(408, 0, "9" * 7000))
        self.assertEqual(packs.retry_delay(503, 0, "invalid"), 20)
        self.assertEqual(packs.retry_delay(502, 0, "0"), 1)
        self.remote.side_effect = HTTPError("url", 503, "", {}, BytesIO())
        with patch.object(self.stop, "wait", return_value=False) as wait:
            with self.assertRaisesRegex(OSError, "503"):
                packs.download("ic", self.stop)
            self.assertEqual(wait.call_args_list, [call(20), call(45)])
            self.assertEqual(self.remote.call_count, 3)
        self.assertFalse(self.folder.exists())

    def test_no_retries_for_invalid_files_or_permanent_errors(self):
        for response, exc in [(HTTPError("url", 404, "", {}, BytesIO()), OSError),
                              (BytesIO(IC[:-1]), ValueError), (IncompleteRead(b"cut"), OSError)]:
            self.remote.side_effect = [response]
            with patch.object(self.stop, "wait") as wait:
                with self.assertRaises(exc):
                    packs.download("ic", self.stop)
                wait.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_offline_import_detects_content_and_rejects_truncation(self):
        path = self.folder.parent / "星表备份 123.data"
        for key, data, size in (("nebulae", CLOUDS, 3), ("ic", IC, 2), ("gaia", BRIGHT, 2)):
            path.write_bytes(data)
            self.assertEqual(packs.import_pack(path, self.stop), (key, size))
            path.write_bytes(data[:-12])
            with self.assertRaises(ValueError):
                packs.import_pack(path, self.stop)
            self.assertEqual(packs.data_path(key).read_bytes(), data)
        with self.assertRaises(ValueError):
            packs.import_pack(self.folder, self.stop)
        self.stop.set()
        with self.assertRaises(Cancelled):
            packs.import_pack(path, self.stop)
        self.remote.assert_not_called()
