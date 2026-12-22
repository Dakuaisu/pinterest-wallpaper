import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import wallpaper_refresh
import wallpaper_tui_actions
from helpers import BOARD, Sandbox, image_bytes, image_session, make_listing, pw
from wallpaper_tui_backend import Backend, Draft


class TinyPinTests(Sandbox):

    def sync(self, listing):

        with mock.patch.object(pw, "fetch_board", return_value=listing):
            return pw.sync_boards(self.config, self.state())

    def test_pin_listed_as_too_small_is_neither_downloaded_nor_retried(self):

        with mock.patch.object(pw, "try_download") as download:
            result = self.sync(make_listing(["1"], width=536, height=268))

        download.assert_not_called()
        self.assertFalse(result["retry"])
        self.assertEqual(result["retained"], [])

    def test_pin_found_too_small_after_download_does_not_force_hourly_refreshes(self):

        with mock.patch.object(pw, "worker_session", return_value=image_session(image_bytes((536, 268)))):
            result = self.sync(make_listing(["1"]))

        self.assertFalse(result["retry"])
        self.assertEqual(result["retained"], [])

    def test_other_download_failures_are_still_retried(self):

        with mock.patch.object(pw, "try_download", return_value=(None, OSError("connection reset"))):
            result = self.sync(make_listing(["1"]))

        self.assertTrue(result["retry"])
        self.assertEqual(result["retained"], ["1"])


class DesktopTimeoutTests(Sandbox):

    def test_hung_osascript_is_reported_by_pinwall_instead_of_crashing_it(self):

        self.add_pin("1")
        pw.save_json(pw.CONFIG_FILE, self.config)
        backend = Backend(pw, self.config)
        pin = backend.pins()[0]

        def hang(assignment):
            pw.osascript(["-e", "x"])

        with mock.patch.object(pw, "set_wallpapers", hang), \
             mock.patch.object(pw.subprocess, "run", side_effect=subprocess.TimeoutExpired("osascript", 30)), \
             self.assertRaisesRegex(ValueError, "timed out"):
            backend.apply(pin, Draft())


class StateSafetyTests(Sandbox):

    def test_io_error_never_discards_saved_favorites_and_bans(self):

        self.add_pin("1")
        real_open = open

        def denied(path, *args, **kwargs):
            if path == pw.STATE_FILE:
                raise PermissionError(13, "in use")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", denied), self.assertRaisesRegex(ValueError, "unreadable"):
            pw.load_state()

        self.assertIn("1", self.state()["pins"])

    def test_windows_save_waits_for_a_reader_to_close_the_file(self):

        path = os.path.join(self.root, "x.json")
        real_replace = os.replace
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(pw.time, "sleep"), \
             mock.patch.object(pw.os, "replace", side_effect=[PermissionError(13, "in use"), None]) as replace:
            pw.save_json(path, {"a": 1})
        self.assertEqual(replace.call_count, 2)
        real_replace(replace.call_args[0][0], path)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"a": 1})

    def test_windows_cleanup_leaves_a_file_that_is_in_use(self):

        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(pw.os, "remove", side_effect=PermissionError(13, "in use")):
            pw.remove_quietly("preview.jpg")

    def test_config_saved_with_a_byte_order_mark_is_read(self):

        self.config["interval_minutes"] = 42
        with open(pw.CONFIG_FILE, "w", encoding="utf-8-sig") as handle:
            json.dump(self.config, handle)

        loaded, problems = pw.load_config()
        self.assertEqual((loaded["interval_minutes"], problems), (42, []))
        backend = Backend(pw, loaded)
        self.assertIn(("interval_minutes", "42"), backend.settings())
        self.assertIn("other", backend.add_board("pinterest.com/me/other")[1])
        wallpaper_tui_actions.edit_config(pw, ("interval_minutes", "20", "42"))
        self.assertEqual(pw.load_config()[0]["interval_minutes"], 20)


class WindowsProcessTests(unittest.TestCase):

    def test_pinwall_actions_run_in_a_hidden_console_their_workers_can_inherit(self):

        process = mock.Mock(wait=mock.Mock(return_value=0))
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
             mock.patch.object(subprocess, "DETACHED_PROCESS", 0x8, create=True), \
             mock.patch.object(wallpaper_tui_actions.subprocess, "Popen", return_value=process) as launch:
            wallpaper_tui_actions.run_action(None, "status", ())

        flags = launch.call_args[1]["creationflags"]
        self.assertTrue(flags & 0x08000000)
        self.assertFalse(flags & 0x8)

    def test_redirected_windows_output_accepts_any_board_name(self):

        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252")
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(sys, "stdout", stream), \
             mock.patch.object(sys, "stderr", stream):
            wallpaper_refresh.utf8_output()
            print("猫 😺", flush=True)
        self.assertEqual(raw.getvalue().decode("utf-8").strip(), "猫 😺")


class WindowsTickLogTests(Sandbox):

    def test_scheduled_tick_writes_the_documented_log_files(self):

        def tick(config, args):
            print("changed 猫")
            print("problem", file=sys.stderr)
            self.assertEqual(args, [])
            return 0

        opened = []
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(sys, "stdout", sys.stdout), \
             mock.patch.object(sys, "stderr", sys.stderr), mock.patch.object(pw.os, "dup2") as dup2, \
             mock.patch.dict(pw.COMMANDS, {"tick": tick}):
            self.assertEqual(pw.main(["tick", "--log"]), 0)
            opened = [sys.stdout, sys.stderr]
        for handle in opened:
            handle.close()

        self.assertEqual([call.args[1] for call in dup2.call_args_list], [1, 2])
        for name, text in (("agent.log", "changed 猫"), ("agent.err", "problem")):
            with open(os.path.join(self.root, name), encoding="utf-8") as handle:
                self.assertIn(text, handle.read())

    def test_windows_task_asks_for_the_log(self):

        import windows_scheduler

        with tempfile.TemporaryDirectory() as local, mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), \
             mock.patch.object(windows_scheduler, "_invoke") as invoke:
            windows_scheduler.install(15)
            with open(invoke.call_args[0][0]["launcher"], encoding="utf-16") as handle:
                self.assertIn("tick --log", handle.read())


class DoctorTests(Sandbox):

    def test_enlargement_warning_uses_the_detected_rotation(self):

        self.add_pin("1", size=(300, 480))
        self.screens = [{"id": 1, "name": "A", "width": 480, "height": 300}]
        with mock.patch.object(pw, "effective_angle", return_value=90), \
             mock.patch.object(pw, "DOCTOR_ENLARGEMENT_WARNING", 1.2), \
             mock.patch.object(pw, "fetch_board", return_value=make_listing(["1"], BOARD)), \
             mock.patch.object(pw, "osascript", return_value="/x.jpg"), \
             mock.patch.object(pw, "agent_summary", return_value="installed"):
            _, text = self.printed(pw.cmd_doctor)
        self.assertIn("No pin needs more than", text)


if __name__ == "__main__":
    unittest.main()
