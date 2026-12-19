import json
import os
from pathlib import Path
from socket import socket
from subprocess import run
from sys import executable
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from PyQt6.QtCore import QSettings


class TerminalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.settings = self.path / "shared.ini"

    def cli(self, *args, input=None):
        env = {key: value for key, value in os.environ.items() if key not in {"DISPLAY", "WAYLAND_DISPLAY"}}
        env["HOME"] = str(self.path)
        return run([executable, "-m", "astroweave", "--terminal", "--config", str(self.settings), *args],
                   input=input, capture_output=True, text=True, env=env, timeout=15)

    def test_shell_and_desktop_settings_share_data_without_display(self):
        result = self.cli(input="server 127.0.0.1 17624\nstatus\nexit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("127.0.0.1:17624", result.stdout)
        settings = QSettings(str(self.settings), QSettings.Format.IniFormat)
        self.assertEqual(settings.value("connection/port", type=int), 17624)

    def test_saved_json_retains_explicit_center_override(self):
        file = self.path / "sequence.json"
        file.write_text('[{"kind":"goto","ra":12.25,"dec":-30,"center":false}]')
        result = self.cli("sequence", "load", str(file))
        self.assertEqual(result.returncode, 0, result.stderr)
        shown = self.cli("sequence", "show")
        self.assertEqual(json.loads(shown.stdout)[0]["center"], False)
        file.write_text('[{"kind":[]}]')
        self.assertNotEqual(self.cli("sequence", "load", str(file)).returncode, 0)
        self.assertEqual(self.cli("sequence", "show").stdout, shown.stdout)

    def test_usage_errors_and_coordinate_lookup(self):
        result = self.cli("capture", "--exposure", "nan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("参数", result.stderr)
        result = self.cli("target", "M42")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ICRS", result.stdout)

    def test_short_help_matches_interactive_help_and_exit_stops_input(self):
        direct = self.cli("-h")
        terminal = self.cli(input="help\n退出\ninvalid-command\n")
        self.assertEqual(direct.returncode, 0)
        self.assertEqual(terminal.returncode, 0, terminal.stderr)
        self.assertEqual(direct.stdout, terminal.stdout)
        self.assertIn("按 Tab", direct.stdout)
        self.assertIn("guide-connect", self.cli("commands").stdout)

    def test_interactive_shell_accepts_pasted_terminal_commands_and_continuations(self):
        result = self.cli(input="astrow server 127.0.0.1 \\\n17624\nstatus\nastrow status\nastrow exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("INDI 127.0.0.1:17624"), 2)

    def test_doctor_and_direct_scan_explain_missing_indi_service(self):
        with socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            port = occupied.getsockname()[1]
            self.assertEqual(self.cli("server", "127.0.0.1", str(port)).returncode, 0)
            report = self.cli("doctor", "--json")
            indi = next(item for item in json.loads(report.stdout)["checks"] if item["name"] == "INDI")
            self.assertEqual(indi["state"], "warning")
            self.assertIn("尚未启动", indi["detail"])
            scan = self.cli("scan")
            self.assertEqual(scan.returncode, 1)
            self.assertIn("未启动", scan.stderr)
            self.assertNotIn("Errno 111", scan.stderr)

    def test_text_plan_is_validated_before_any_step_runs(self):
        file = self.path / "目标计划.txt"
        file.write_text("# 注释\n转向 M42\n拍摄 1.5 2 --guided\n等待 0\n", encoding="utf-8-sig")
        preview = self.cli("sequence", "check", str(file))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("2 张 × 1.5 s", preview.stdout)
        loaded = self.cli("sequence", "load", str(file))
        self.assertEqual(loaded.returncode, 0, loaded.stderr)
        shown = self.cli("sequence", "show").stdout
        first, exposure, _ = json.loads(shown)
        self.assertEqual(first["target"], exposure["target"])
        self.assertTrue(exposure["guided"])
        file.write_text("等待 30\n退出\n", encoding="utf-8")
        result = self.cli("sequence", "run", str(file))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("第 2 行", result.stderr)
        self.assertNotIn("步骤 1/", result.stderr)
        self.assertNotEqual(self.cli("sequence", "load", str(file)).returncode, 0)
        self.assertEqual(self.cli("sequence", "show").stdout, shown)

    def test_word_plan_supports_paragraphs_table_rows_and_direct_execution(self):
        file = self.path / "实际观测计划.docx"
        with ZipFile(file, "w") as document:
            document.writestr("word/document.xml", """<w:document
                xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
                <w:p><w:r><w:t>拍摄计划</w:t></w:r></w:p>
                <w:p><w:r><w:t>等待</w:t></w:r><w:r><w:t xml:space="preserve"> 0</w:t></w:r></w:p>
                <w:tbl><w:tr><w:tc><w:p><w:r><w:t>wait</w:t></w:r></w:p></w:tc>
                <w:tc><w:p><w:r><w:t>0</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
                </w:body></w:document>""")
        result = self.cli("sequence", "run", str(file), "--no-save")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("完成 2 个步骤", result.stdout)

    def test_completion_uses_command_options_and_subcommands(self):
        from astroweave.cli import parser
        from astroweave.cli_completion import completion_choices

        root = parser()
        self.assertEqual(completion_choices(root, "sequence ", "ch"), ["check "])
        self.assertEqual(completion_choices(root, "connect ", "ca"), ["camera "])
        self.assertEqual(completion_choices(root, "capture ", "--expo"), ["--exposure "])

    def test_dry_run_reports_effective_actions_and_never_creates_output(self):
        file = self.path / "plan.txt"
        products = self.path / "images"
        file.write_text("拍摄 2 3 --delay 1\n等待 5\n", encoding="utf-8")
        unknown_camera = self.cli("sequence", "check", str(file), "--json")
        info = json.loads(unknown_camera.stdout)
        self.assertIsNone(info["required_devices"]["camera"])
        self.assertEqual(info["frames"], 3)
        self.assertEqual(info["explicit_wait_seconds"], 7)
        result = self.cli("sequence", "run", str(file), "--dry-run", "--json", "--output", str(products))
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])
        settings = QSettings(str(self.settings), QSettings.Format.IniFormat)
        settings.setValue("connection/camera", "Test Camera")
        settings.sync()
        result = self.cli("sequence", "run", str(file), "--dry-run", "--json", "--output", str(products))
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["exposure_seconds"], 6)
        self.assertEqual(info["actions"][0]["kind"], "expose")
        self.assertGreater(info["output"]["available_bytes"], 0)
        self.assertFalse(products.exists())

    def test_execution_log_preserves_results_and_preexisting_file(self):
        file = self.path / "plan.txt"
        log = self.path / "observation.jsonl"
        file.write_text("等待 0\n", encoding="utf-8")
        result = self.cli("sequence", "run", str(file), "--log", str(log))
        self.assertEqual(result.returncode, 0, result.stderr)
        before = log.read_text()
        records = [json.loads(line) for line in before.splitlines()]
        self.assertEqual(records[0]["event"], "run_started")
        self.assertIn("plan_sha256", records[0])
        self.assertIn("action_started", [record["event"] for record in records])
        report = self.cli("sequence", "report", str(log), "--json")
        self.assertEqual(json.loads(report.stdout)["status"], "completed")
        self.assertNotEqual(self.cli("sequence", "run", str(file), "--log", str(log)).returncode, 0)
        self.assertEqual(log.read_text(), before)
        log.write_text(before[:before.rfind("\n", 0, -1) + 1] + '{"event":"run_')
        report = self.cli("sequence", "report", str(log), "--json")
        self.assertEqual(json.loads(report.stdout)["status"], "incomplete")
