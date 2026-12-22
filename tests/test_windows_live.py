"""Real Windows calls. They change the wallpaper and register a task, so they only run when asked to."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

import pinterest_wallpaper as pw
import windows_desktop
import windows_scheduler


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("PINWALL_LIVE_WINDOWS") == "1", "needs a disposable Windows session")
class LiveWindowsTests(unittest.TestCase):

    def test_wallpaper_is_applied_to_every_display(self):

        screens = windows_desktop.detect_screens()
        self.assertTrue(screens)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = os.path.join(root, "wallpaper.jpg")
            Image.new("RGB", (320, 200), "red").save(path)
            windows_desktop.set_wallpapers(screens, [path] * len(screens))
            with windows_desktop._wallpaper() as api:
                for screen in screens:
                    self.assertEqual(os.path.normcase(api.get(screen["id"])), os.path.normcase(path))

    def test_task_can_be_installed_updated_and_removed(self):

        with tempfile.TemporaryDirectory() as local, mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            self.addCleanup(windows_scheduler.uninstall)
            windows_scheduler.install(1440)
            self.assertEqual(windows_scheduler.interval(), 1440)
            windows_scheduler.install(60)
            self.assertEqual(windows_scheduler.interval(), 60)
            windows_scheduler.uninstall()
            self.assertIsNone(windows_scheduler.interval())

    def test_lock_is_exclusive_between_processes(self):

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "lock")
            code = ("import sys, pinterest_wallpaper as pw\n"
                    "with pw.file_lock(sys.argv[1], wait=False) as acquired: print(acquired)")
            command = [sys.executable, "-c", code, path]
            with pw.file_lock(path):
                held = subprocess.run(command, capture_output=True, text=True, check=True)
            free = subprocess.run(command, capture_output=True, text=True, check=True)
        self.assertEqual((held.stdout.strip(), free.stdout.strip()), ("False", "True"))


if __name__ == "__main__":
    unittest.main()
