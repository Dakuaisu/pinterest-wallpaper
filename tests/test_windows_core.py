import copy
import os
import runpy
import sys
import tempfile
import types
import unittest
from unittest import mock

import pinterest_wallpaper as pw


class WindowsCoreTests(unittest.TestCase):
    def setUp(self):
        self.platform = mock.patch.object(sys, "platform", "win32")
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def test_detect_screens_preserves_opaque_ids(self):
        screens = [{"id": "DISPLAY#一", "name": "Screen", "width": 800, "height": 600}]
        desktop = types.SimpleNamespace(detect_screens=lambda: screens)
        with mock.patch.dict(sys.modules, {"windows_desktop": desktop}):
            self.assertEqual(pw.detect_screens(), screens)

    def test_apply_uses_parallel_lists_and_translates_partial_failure(self):
        class ApplyError(RuntimeError):
            def __init__(self):
                self.screens = [{"id": "display-id", "ok": False}]
                super().__init__("failed")

        apply = mock.Mock(side_effect=ApplyError())
        desktop = types.SimpleNamespace(set_wallpapers=apply, ApplyError=ApplyError)
        screen = {"id": "display-id", "name": "Display", "width": 800, "height": 600}
        with mock.patch.dict(sys.modules, {"windows_desktop": desktop}), \
             self.assertRaises(pw.WallpaperTransactionError) as caught:
            pw.set_wallpapers([(screen, "path.jpg")])
        apply.assert_called_once_with([screen], ["path.jpg"])
        self.assertEqual(caught.exception.screens, [{"id": "display-id", "ok": False}])

    def test_no_arguments_dispatches_tui_on_windows(self):
        handler = mock.Mock(return_value=0)
        with mock.patch.dict(pw.COMMANDS, {"tui": handler}), \
             mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch.object(sys.stdout, "isatty", return_value=True), \
             mock.patch.object(pw.os, "makedirs"), \
             mock.patch.object(pw, "load_config", return_value=({}, [])):
            self.assertEqual(pw.main([]), 0)
        handler.assert_called_once()

    def test_scheduler_interval_is_in_minutes(self):
        scheduler = types.SimpleNamespace(interval=lambda: 15)
        config = copy.deepcopy(pw.DEFAULT_CONFIG)
        config["interval_minutes"] = 15
        with mock.patch.dict(sys.modules, {"windows_scheduler": scheduler}):
            self.assertIn("installed", pw.agent_summary(config))

    def test_windows_source_run_uses_local_app_data(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            module = runpy.run_path(pw.__file__, run_name="pinwall_path_test")
        self.assertEqual(module["BASE_DIR"], os.path.join(directory, "Pinwall"))
        self.assertEqual(module["CONFIG_FILE"], os.path.join(directory, "Pinwall", "config.json"))

    def test_first_tui_creates_config_for_adding_board(self):
        from wallpaper_tui_backend import Backend

        with tempfile.TemporaryDirectory() as root:
            data = os.path.join(root, "Pinwall")
            paths = {name: os.path.join(data, directory) for name, directory in (
                ("IMAGE_DIR", "images"), ("UPSCALED_DIR", "upscaled"), ("WALLPAPERS_DIR", "wallpapers"),
                ("CONFIG_FILE", "config.json"), ("STATE_FILE", ".state.json"), ("STATE_LOCK", ".state.lock"),
            )}
            def tui(config, args):
                return 0 if Backend(pw, config).add_board("pinterest.com/user/board")[0] == "boards" else 1

            with mock.patch.multiple(pw, **paths), mock.patch.dict(pw.COMMANDS, {"tui": tui}), \
                 mock.patch.object(sys.stdin, "isatty", return_value=True), \
                 mock.patch.object(sys.stdout, "isatty", return_value=True):
                self.assertEqual(pw.main([]), 0)

    def test_windows_lock_releases_after_exception(self):
        calls = []
        msvcrt = types.SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=lambda fd, mode, size: calls.append(mode))
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(sys.modules, {"msvcrt": msvcrt}), \
             self.assertRaisesRegex(ValueError, "failure"), pw.file_lock(os.path.join(root, "lock")):
            raise ValueError("failure")
        self.assertEqual(calls, [msvcrt.LK_NBLCK, msvcrt.LK_UNLCK])

    def test_windows_lock_reports_contention_without_waiting(self):
        import errno

        def busy(fd, mode, size):
            raise OSError(errno.EACCES, "locked")

        msvcrt = types.SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=busy)
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(sys.modules, {"msvcrt": msvcrt}), \
             pw.file_lock(os.path.join(root, "lock"), wait=False) as acquired:
            self.assertFalse(acquired)

    def test_scheduler_install_and_failures(self):
        scheduler = types.SimpleNamespace(install=mock.Mock(side_effect=RuntimeError("scheduler error")))
        with mock.patch.dict(sys.modules, {"windows_scheduler": scheduler}), mock.patch.object(pw, "log_error"):
            self.assertEqual(pw.cmd_install({"interval_minutes": 15}, []), 1)
        scheduler.install.assert_called_once_with(15)

    def test_utf8_state_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="壁紙") as root, \
             mock.patch.object(pw, "STATE_FILE", os.path.join(root, "state.json")):
            state = copy.deepcopy(pw.DEFAULT_STATE)
            state["screens"] = [{"id": "表示器#α", "name": "画面", "width": 800, "height": 600}]
            pw.save_state(state)
            self.assertEqual(pw._load_state_unlocked()["screens"], state["screens"])

    def test_help_does_not_initialize_data(self):
        with mock.patch.object(pw.os, "makedirs", side_effect=AssertionError("unexpected initialization")), \
             mock.patch("builtins.print"):
            self.assertEqual(pw.main(["--help"]), 0)

    def test_frozen_worker_dispatch_precedes_main(self):
        worker = types.SimpleNamespace(dispatch=mock.Mock(return_value=23))
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "argv", ["pinwall.exe", "--worker"]), \
             mock.patch.dict(sys.modules, {"wallpaper_workers": worker}), \
             self.assertRaises(SystemExit) as caught:
            runpy.run_path(pw.__file__, run_name="__main__")
        self.assertEqual(caught.exception.code, 23)
        worker.dispatch.assert_called_once_with(["--worker"])


if __name__ == "__main__":
    unittest.main()
