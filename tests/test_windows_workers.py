import subprocess
import sys
import unittest
from unittest import mock

import wallpaper_orientation
import wallpaper_refresh
import wallpaper_tui_actions
import wallpaper_workers


class WindowsWorkerTests(unittest.TestCase):
    def test_frozen_refresh_launches_worker_flag(self):
        calls = []
        paths = dict.fromkeys(("BASE_DIR", "IMAGE_DIR", "UPSCALED_DIR", "WALLPAPERS_DIR"), "path")
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            wallpaper_refresh, "supervise", side_effect=lambda command, payload, timeout: calls.append(command)
        ):
            wallpaper_refresh.run_sync({}, {}, paths)
        self.assertEqual(calls, [[sys.executable, "--refresh-worker"]])

    def test_frozen_orientation_launches_worker_flag(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, b"[null]", b"")

        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            wallpaper_orientation.subprocess, "run", side_effect=run
        ):
            self.assertEqual(wallpaper_orientation.predict("model", ["image"]), [None])
        self.assertEqual(calls, [[sys.executable, "--orientation-worker"]])

    def test_windows_action_uses_python_entrypoint(self):
        with mock.patch.object(wallpaper_tui_actions.sys, "platform", "win32"):
            self.assertEqual(wallpaper_tui_actions.action_command("status", ()), [
                sys.executable, "-B", wallpaper_tui_actions.CORE, "status"
            ])

    def test_dispatch_ignores_normal_cli(self):
        self.assertIsNone(wallpaper_workers.dispatch(["status"]))

    def test_dispatch_runs_matching_worker(self):
        for flag, module in (("--refresh-worker", wallpaper_refresh),
                             ("--orientation-worker", wallpaper_orientation)):
            with self.subTest(flag=flag), mock.patch.object(module, "_worker") as worker:
                self.assertEqual(wallpaper_workers.dispatch([flag]), 0)
                worker.assert_called_once_with()

    def test_refresh_binary_request_round_trip(self):
        code = (
            "import json,sys; request=json.load(sys.stdin.buffer); "
            "json.dump({'status':'ok','result':request['value']}, "
            "open(request['result_path'],'w',encoding='utf-8'),ensure_ascii=False)"
        )
        self.assertEqual(wallpaper_refresh.supervise([sys.executable, "-c", code], {"value": "壁紙"}, 5), "壁紙")

    def test_refresh_timeout_terminates_worker(self):
        with self.assertRaises(wallpaper_refresh.RefreshTimeout):
            wallpaper_refresh.supervise([sys.executable, "-c", "import time; time.sleep(10)"], {}, 0.1)

    def test_frozen_action_uses_executable(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(wallpaper_tui_actions.action_command("orient", ("scan",)),
                             [sys.executable, "orient", "scan"])

    def test_windows_source_action_runs_real_cli(self):
        with mock.patch.object(sys, "platform", "win32"):
            command = wallpaper_tui_actions.action_command("help", ())
            result = subprocess.run(command, capture_output=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"usage:", result.stdout.lower())

    def test_frozen_action_resets_environment(self):
        calls = []

        class Process:
            def wait(self):
                return 0

        def launch(command, **kwargs):
            calls.append((command, kwargs))
            return Process()

        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            wallpaper_tui_actions.subprocess, "Popen", side_effect=launch
        ):
            self.assertTrue(wallpaper_tui_actions.run_action(None, "status", ())[0])
        self.assertEqual(calls[0][1]["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
