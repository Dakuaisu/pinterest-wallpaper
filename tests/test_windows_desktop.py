import contextlib
import unittest
from unittest import mock

import windows_desktop as desktop


class FakeWallpaper:
    def __init__(self):
        self.paths = {"a": "old-a", "b": "old-b"}
        self.calls = []
        self.fail = set()

    def monitors(self):
        return [("b", (1920, 0, 3840, 1080)), ("a", (0, 0, 1920, 1080))]

    def get(self, monitor):
        return self.paths[monitor]

    def set(self, monitor, path):
        self.calls.append((monitor, path))
        if (monitor, path) in self.fail:
            raise OSError("setter failed")
        self.paths[monitor] = path


class WindowsDesktopTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeWallpaper()
        self.connection = mock.patch.object(desktop, "_wallpaper", lambda: contextlib.nullcontext(self.api))
        self.connection.start()
        self.addCleanup(self.connection.stop)
        self.files = mock.patch.object(desktop.os.path, "isfile", return_value=True)
        self.files.start()
        self.addCleanup(self.files.stop)
        self.dpi = mock.patch.object(desktop, "_physical_coordinates", contextlib.nullcontext)
        self.dpi.start()
        self.addCleanup(self.dpi.stop)

    def test_detection_primary_first(self):
        with mock.patch.object(desktop, "_monitor_info", side_effect=lambda rect: (rect[0] == 0, "Screen")):
            screens = desktop.detect_screens()
        self.assertEqual([s["id"] for s in screens], ["a", "b"])
        self.assertEqual((screens[0]["width"], screens[0]["height"]), (1920, 1080))

    def test_preflight_missing_monitor_never_mutates(self):
        with self.assertRaises(RuntimeError):
            desktop.set_wallpapers([{"id": "a"}, {"id": "missing"}], ["one", "two"])
        self.assertEqual(self.api.calls, [])

    def test_preflight_missing_file_never_mutates(self):
        with mock.patch.object(desktop.os.path, "isfile", side_effect=[True, False]), self.assertRaises(RuntimeError):
            desktop.set_wallpapers([{"id": "a"}, {"id": "b"}], ["one", "two"])
        self.assertEqual(self.api.calls, [])

    def test_partial_failure_reports_actual_paths_after_failed_rollback(self):
        first = desktop.os.path.abspath("one")
        second = desktop.os.path.abspath("two")
        self.api.fail = {("b", second), ("a", "old-a")}
        with self.assertRaises(desktop.ApplyError) as caught:
            desktop.set_wallpapers([{"id": "a"}, {"id": "b"}], ["one", "two"])
        self.assertEqual(caught.exception.screens, [{"id": "a", "path": first}, {"id": "b", "path": "old-b"}])

    def test_length_mismatch_does_not_mutate(self):
        with self.assertRaises(RuntimeError):
            desktop.set_wallpapers([{"id": "a"}], [])
        self.assertEqual(self.api.calls, [])

    def test_success_applies_each_requested_display(self):
        desktop.set_wallpapers([{"id": "b"}, {"id": "a"}], ["one", "two"])
        self.assertEqual(self.api.calls, [("b", desktop.os.path.abspath("one")),
                                          ("a", desktop.os.path.abspath("two"))])

    def test_preflight_readback_failure_never_mutates(self):
        with mock.patch.object(self.api, "get", side_effect=OSError), self.assertRaises(OSError):
            desktop.set_wallpapers([{"id": "a"}], ["one"])
        self.assertEqual(self.api.calls, [])

    def test_duplicate_monitor_is_rejected(self):
        with self.assertRaises(RuntimeError):
            desktop.set_wallpapers([{"id": "a"}, {"id": "a"}], ["one", "two"])
        self.assertEqual(self.api.calls, [])

    def test_successful_rollback_reports_original_paths(self):
        self.api.fail = {("b", desktop.os.path.abspath("two"))}
        with self.assertRaises(desktop.ApplyError) as caught:
            desktop.set_wallpapers([{"id": "a"}, {"id": "b"}], ["one", "two"])
        self.assertEqual(caught.exception.screens, [{"id": "a", "path": "old-a"},
                                                    {"id": "b", "path": "old-b"}])

    def test_lock_success_reflects_session_state(self):
        with mock.patch.object(desktop, "_session_unlocked", return_value=True):
            self.assertFalse(desktop.screen_locked())

    def test_dark_mode_defaults_to_light_without_registry(self):
        with mock.patch.dict("sys.modules", {"winreg": None}):
            self.assertFalse(desktop.dark_mode())

    def test_lock_failure_is_conservative(self):
        with mock.patch.object(desktop, "_session_unlocked", side_effect=OSError):
            self.assertTrue(desktop.screen_locked())

    def test_notification_is_best_effort(self):
        with mock.patch.object(desktop.os, "name", "nt"), mock.patch.object(desktop, "_notify", side_effect=OSError):
            self.assertIsNone(desktop.notify("title", "message"))
