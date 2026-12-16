import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import windows_scheduler as scheduler


class WindowsSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.environment = patch.dict("os.environ", {"LOCALAPPDATA": self.temp.name, "SystemRoot": str(self.directory / "Windows")})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_install_creates_interactive_nonoverlapping_repeating_task(self):
        executable = self.directory / "Python dir" / "python.exe"
        result = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(sys, "executable", str(executable)), patch.object(scheduler.subprocess, "run", return_value=result) as run:
            scheduler.install(37)
        payload = json.loads(run.call_args.kwargs["input"])
        root = ET.fromstring(payload["xml"])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertEqual(root.findtext(".//t:LogonType", namespaces=ns), "InteractiveToken")
        self.assertEqual(root.findtext(".//t:RunLevel", namespaces=ns), "LeastPrivilege")
        self.assertEqual(root.findtext(".//t:MultipleInstancesPolicy", namespaces=ns), "IgnoreNew")
        self.assertEqual(root.findtext(".//t:Interval", namespaces=ns), "PT37M")
        self.assertIsNone(root.find(".//t:Duration", ns))
        trigger = root.find(".//t:TimeTrigger", ns)
        self.assertIsNotNone(trigger)
        self.assertEqual([child.tag.rsplit("}", 1)[-1] for child in trigger], ["Enabled", "StartBoundary", "Repetition"])
        launcher = Path(payload["launcher"])
        content = launcher.read_text(encoding="utf-16")
        self.assertIn(str(executable.resolve()), content)
        self.assertIn(str(Path(scheduler.__file__).resolve().with_name("pinterest_wallpaper.py")), content)
        self.assertIn("tick", content)
        self.assertIn(", 0, True", content)
        self.assertEqual(launcher.parent, self.directory / "Pinwall")

    def test_install_uses_frozen_executable_not_source(self):
        executable = self.directory / "Program Files" / "pinwall.exe"
        result = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(sys, "executable", str(executable)), patch.object(sys, "frozen", True, create=True), patch.object(scheduler.subprocess, "run", return_value=result) as run:
            scheduler.install(10)
        launcher = Path(json.loads(run.call_args.kwargs["input"])["launcher"])
        content = launcher.read_text(encoding="utf-16")
        self.assertIn(str(executable.resolve()), content)
        self.assertNotIn("pinterest_wallpaper.py", content)

    def test_install_uses_offset_aware_local_start_boundary(self):
        now = datetime(2026, 3, 8, 6, 59, 50, tzinfo=timezone.utc)
        result = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(scheduler, "datetime", wraps=datetime) as clock, patch.object(scheduler.subprocess, "run", return_value=result) as run:
            clock.now.return_value = now
            scheduler.install(10)
        root = ET.fromstring(json.loads(run.call_args.kwargs["input"])["xml"])
        boundary = root.findtext(".//{http://schemas.microsoft.com/windows/2004/02/mit/task}StartBoundary")
        self.assertEqual(boundary, (now + timedelta(seconds=15)).astimezone().isoformat(timespec="seconds"))
        clock.now.assert_called_once_with(timezone.utc)

    def test_install_rejects_invalid_intervals(self):
        for value in (0, -1, 44641, True, 1.5):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                scheduler.install(value)

    def test_install_rejects_percent_sign_in_launcher_path(self):
        with patch.dict("os.environ", {"LOCALAPPDATA": str(self.directory / "%TEMP%")}), self.assertRaises(RuntimeError):
            scheduler.install(10)

    def test_interval_reports_scheduler_state(self):
        for output, expected in (("missing", None), ("PT37M", 37), ("PT2H", 120), ("P1D", 1440)):
            with self.subTest(output=output), patch.object(scheduler.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")):
                self.assertEqual(scheduler.interval(), expected)

    def test_interval_rejects_unusable_scheduler_state(self):
        for output in ("", "disabled", "PT30S", "PT0M", "nonsense"):
            with self.subTest(output=output), patch.object(scheduler.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")), self.assertRaises(RuntimeError):
                scheduler.interval()

    def test_uninstall_succeeds_when_task_missing(self):
        with patch.object(scheduler.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "missing", "")):
            scheduler.uninstall()

    def test_scheduler_failures_are_runtime_errors(self):
        for operation in (lambda: scheduler.install(5), scheduler.uninstall, scheduler.interval):
            with self.subTest(operation=operation), patch.object(scheduler.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "access denied")), self.assertRaisesRegex(RuntimeError, "access denied"):
                operation()

    def test_process_launch_failures_are_runtime_errors(self):
        for error in (OSError("failure"), subprocess.TimeoutExpired("powershell", 30)):
            with self.subTest(error=error), patch.object(scheduler.subprocess, "run", side_effect=error), self.assertRaises(RuntimeError):
                scheduler.interval()


if __name__ == "__main__":
    unittest.main()
