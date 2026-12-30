"""Command-line queue round-trips without access to devices or external services."""

from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from astroweave.cli import parser, plan_command, settings_for, update
from astroweave.cli_completion import completion_choices
from astroweave.observing import rig_settings
from astroweave.sequence import parse_json_plan


class PlanTerminalTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = settings_for(self.folder / "schedule.ini")
        update(self.cfg, {"site/latitude": 39.9, "site/longitude": 116.4, "site/elevation": 50.})
        self.commands = parser()
        self.start = int(datetime.fromisoformat("2022-12-29T20:00:00+08:00").timestamp())
        self.enterContext(patch("astroweave.cli.time", return_value=self.start))

    def plan(self, *words):
        args = self.commands.parse_args(["plan", *words, "--json"])
        output = StringIO()
        with redirect_stdout(output):
            plan_command(args, self.cfg, rig_settings(self.cfg), Event())
        return json.loads(output.getvalue())

    def test_mixed_file_and_coordinates_can_be_saved_as_one_sequence(self):
        path = self.folder / "观测列表.txt"
        path.write_text("M31\n#skip\ngalactic 0 0 银心\nM45\n", encoding="utf-8-sig")
        request = ("M31", "--targets-file", str(path), "--hms", "05:35:16.48", "-05:23:22.8",
                   "--altaz", "45", "90", "--radec", "10.6847", "41.2691", "--min-alt", "30.25",
                   "--count", "4", "--exposure", "150", "--guide", "--adaptive", "--park")
        preview = self.plan(*request)
        self.assertFalse(self.cfg.contains("sequence/steps"))
        self.assertFalse(preview["saved"])
        self.assertEqual(preview["as_of"], self.start)
        self.assertEqual(len(preview["duplicates"]), 2)
        self.assertEqual(len(preview["targets"]), 5)
        self.assertEqual([r["target"] for r in preview["targets"] if not r["scheduled"]], ["银心"])
        saved = self.plan(*request, "--save")
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["steps"], preview["steps"])
        self.assertEqual(saved["steps"], parse_json_plan(self.cfg.value("sequence/steps")))
        self.assertTrue(all(s["min_altitude"] == 30.25 and s["guided"] and s["adaptive"]
                            for s in saved["steps"] if s["kind"] == "timed_target"))
        self.assertEqual(saved["steps"][-1], {"kind": "park"})

    def test_docx_list_and_failed_save_leave_previous_steps_intact(self):
        path = self.folder / "星区.docx"
        word = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        word += '<w:p><w:r><w:t>M31, M42</w:t></w:r></w:p><w:tbl><w:tr>'
        word += "".join(f"<w:tc><w:p><w:r><w:t>{s}</w:t></w:r></w:p></w:tc>"
                        for s in ("altaz", "45", "90", "东部"))
        with ZipFile(path, "w") as z:
            z.writestr("word/document.xml", word + "</w:tr></w:tbl></w:body></w:document>")
        result = self.plan("--targets-file", str(path), "--save")
        self.assertEqual(len(result["targets"]), 3)
        saved = self.cfg.value("sequence/steps")
        for invalid in ((), ("M42", "wrong-id"), ("--galactic", "0", "0"), ("--altaz", "91", "300"),
                        ("M31", "--count", "0"), ("M31", "--adaptive"), ("M31", "--min-alt", "nan"),
                        ("M31", "--object-type", "galaxy"), ("M31", "--min-size", "10")):
            with self.subTest(invalid), self.assertRaises(ValueError):
                self.plan(*invalid, "--save")
            self.assertEqual(self.cfg.value("sequence/steps"), saved)

    def test_recommendations_and_tab_completions(self):
        reply = self.plan("--hours", "6", "--exposure", "10", "--count", "3")
        self.assertTrue(reply["suggestions"])
        self.assertFalse(self.cfg.contains("sequence/steps"))
        self.assertEqual(completion_choices(self.commands, "plan ", "--ga"), ["--gain ", "--galactic "])
        self.assertEqual(completion_choices(self.commands, "astrow catalog download ", "g"), ["gaia "])
        self.assertEqual(completion_choices(self.commands, "plan --twilight ", "-1"), ["-12 ", "-18 "])
        filtered = self.plan("--object-type", "galaxy", "--min-size", "0", "--count", "2")
        self.assertTrue(filtered["suggestions"])
        self.assertTrue(all(item["category"] == "星系" for item in filtered["suggestions"]))
        self.assertIn("angular_size_arcmin", filtered["suggestions"][0])
        with self.assertRaises(ValueError):
            self.plan("--min-size", "-1")
