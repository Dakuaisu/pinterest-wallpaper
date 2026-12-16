from __future__ import annotations

import ctypes
import importlib
import io
import os
import subprocess
import sys
import unittest
from collections import deque
from dataclasses import replace
from unittest import mock

from PIL import Image

from wallpaper_tui_backend import Backend, Draft, Pin


class KeyRecord(ctypes.Structure):
    _fields_ = [("down", ctypes.c_int32), ("repeat", ctypes.c_uint16),
                ("virtual_key", ctypes.c_uint16), ("scan_code", ctypes.c_uint16),
                ("character", ctypes.c_uint16), ("control_state", ctypes.c_uint32)]


class RecordData(ctypes.Union):
    _fields_ = [("key", KeyRecord), ("other", ctypes.c_uint32 * 4)]


class InputRecord(ctypes.Structure):
    _fields_ = [("event_type", ctypes.c_uint16), ("event", RecordData)]


def key_record(virtual_key=0, character=0, repeat=1, down=True):
    record = InputRecord()
    record.event_type = 1
    record.event.key = KeyRecord(down, repeat, virtual_key, 0, character, 0)
    return record


class FakeKernel:
    def __init__(self):
        self.modes = {10: 0x2C7, 11: 0x2}
        self.original_modes = self.modes.copy()
        self.records = deque()
        self.fail_handle: int | None = None
        self.fail_write = False
        self.output = ""
        self.write_limit: int | None = None

    def GetConsoleMode(self, handle, mode):
        mode._obj.value = self.modes[handle]
        return 1

    def SetConsoleMode(self, handle, mode):
        if self.fail_handle == handle:
            self.fail_handle = None
            return 0
        self.modes[handle] = mode
        return 1

    def WaitForSingleObject(self, handle, milliseconds):
        return 0 if self.records else 0x102

    def ReadConsoleInputW(self, handle, destination, length, count):
        record = self.records.popleft()
        ctypes.memmove(destination, ctypes.byref(record), ctypes.sizeof(record))
        count._obj.value = 1
        return 1

    def WriteConsoleW(self, handle, data, length, count, reserved):
        if self.fail_write:
            self.fail_write = False
            return 0
        if self.write_limit is not None:
            length = min(length, self.write_limit)
        self.output += ctypes.string_at(data, length * 2).decode("utf-16-le")
        count._obj.value = length
        return 1


class ConsoleStream(io.StringIO):
    def __init__(self, fd):
        super().__init__()
        self.fd = fd

    def fileno(self):
        return self.fd

    def isatty(self):
        return True


class PreviewBackend(Backend):
    def __init__(self):
        self.pin = Pin("one", "800x600", 0, False)
        self.saved: Draft | None = None

    def overview(self):
        return False, "", 1

    @property
    def action_busy(self):
        return False

    def take_action(self):
        return None

    def close_actions(self):
        pass

    def pins(self):
        return [self.pin]

    def preview_task(self, pin, draft, original, bounds, *, display=1, focus_editor=False):
        return lambda: Image.new("RGB", (8, 4), (32, 128, 240))

    def save(self, pin, draft):
        self.saved = draft
        self.pin = replace(pin, focus=draft.focus, framing=draft.framing)
        return self.pin


class WindowsTerminalTests(unittest.TestCase):
    def test_terminal_imports_without_posix_terminal_modules(self):
        script = """
import builtins
import sys
import PIL.Image
import wallpaper_tui_graphics
import wallpaper_tui_keys

original_import = builtins.__import__
def windows_import(name, *args, **kwargs):
    if name in {'fcntl', 'termios', 'tty'}:
        raise ModuleNotFoundError(name)
    return original_import(name, *args, **kwargs)

builtins.__import__ = windows_import
sys.platform = 'win32'
import wallpaper_tui_terminal
"""
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


class NativeConsoleTests(unittest.TestCase):
    def setUp(self):
        self.windows = importlib.import_module("windows_terminal")
        self.kernel = FakeKernel()
        kernel_patch = mock.patch.object(self.windows, "_kernel32", return_value=self.kernel)
        handle_patch = mock.patch.object(self.windows, "_get_osfhandle", side_effect=lambda fd: fd)
        kernel_patch.start()
        handle_patch.start()
        self.addCleanup(kernel_patch.stop)
        self.addCleanup(handle_patch.stop)
        self.console = self.windows.WindowsConsole(10, 11)

    def test_console_records_use_the_win32_abi_layout(self):
        self.assertEqual(ctypes.sizeof(InputRecord), 20)
        self.assertEqual(ctypes.sizeof(self.windows.INPUT_RECORD), 20)

    def test_console_modes_are_restored_after_exit(self):
        self.console.start()
        input_mode, output_mode = self.kernel.modes[10], self.kernel.modes[11]
        self.assertTrue(input_mode & 0x0001)
        self.assertTrue(input_mode & 0x0008)
        self.assertTrue(input_mode & 0x0080)
        self.assertFalse(input_mode & (0x0040 | 0x0200))
        self.assertEqual(output_mode & 0x0005, 0x0005)
        self.console.restore()
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)

    def test_partial_console_setup_failure_restores_output(self):
        self.kernel.fail_handle = 10
        with mock.patch.object(self.windows, "_win_error", return_value=OSError("console failure")), \
             self.assertRaises(OSError):
            self.console.start()
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)

    def test_failed_screen_entry_restores_console_modes(self):
        import wallpaper_tui_terminal

        self.kernel.fail_write = True
        with mock.patch.object(wallpaper_tui_terminal, "WINDOWS", True), \
             mock.patch.object(self.windows, "WindowsConsole", return_value=self.console), \
             mock.patch.object(self.windows, "_win_error", return_value=OSError("write failure")), \
             mock.patch.object(sys, "stdin", ConsoleStream(10)), \
             mock.patch.object(sys, "stdout", ConsoleStream(11)), \
             self.assertRaises(OSError), wallpaper_tui_terminal.Terminal():
            self.fail("screen entry should fail")
        self.assertIn("\x1b[?25h\x1b[?1049l", self.kernel.output)
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)

    def test_navigation_and_text_records_decode_to_existing_keys(self):
        cases = [(0x25, 0, "left"), (0x26, 0, "up"), (0x27, 0, "right"),
                 (0x28, 0, "down"), (0x24, 0, "home"), (0x23, 0, "end"),
                 (0x21, 0, "pgup"), (0x22, 0, "pgdn"), (0x0D, 13, "enter"),
                 (0x1B, 27, "esc"), (0x08, 8, "backspace"), (0x09, 9, "tab"),
                 (0, 21, "ctrl-u"), (0, 16, "ctrl-p"), (0x51, ord("Q"), "Q"),
                 (0, ord("界"), "界")]
        for virtual_key, character, expected in cases:
            with self.subTest(expected=expected):
                self.kernel.records.append(key_record(virtual_key, character))
                self.assertEqual(self.console.read_key(0.1), expected)

    def test_repeated_key_records_are_not_lost(self):
        self.kernel.records.append(key_record(0x28, repeat=3))
        self.assertEqual([self.console.read_key(0.1) for _ in range(3)], ["down"] * 3)

    def test_utf16_surrogates_are_combined_across_reads(self):
        self.kernel.records.append(key_record(character=0xD83D))
        self.assertIsNone(self.console.read_key(0))
        self.kernel.records.append(key_record(character=0xDE00))
        self.assertEqual(self.console.read_key(0.1), "😀")

    def test_navigation_discards_a_stale_high_surrogate(self):
        self.kernel.records.extend([key_record(character=0xD83D), key_record(0x27),
                                    key_record(character=0xDE00), key_record(character=ord("x"))])
        self.assertEqual(self.console.read_key(0.1), "right")
        self.assertEqual(self.console.read_key(0.1), "x")

    def test_key_release_and_nonkeyboard_records_do_not_hide_the_next_key(self):
        self.kernel.records.extend([key_record(0x28, down=False), InputRecord(2), key_record(0x28)])
        self.assertEqual(self.console.read_key(0.1), "down")

    def test_resize_record_returns_to_the_render_loop(self):
        self.kernel.records.append(InputRecord(4))
        self.assertIsNone(self.console.read_key(0.1))

    def test_control_c_record_interrupts_the_session(self):
        self.kernel.records.append(key_record(character=3))
        with self.assertRaises(KeyboardInterrupt):
            self.console.read_key(0.1)

    def test_console_writes_unicode_without_splitting_a_surrogate_pair(self):
        text = "x" * 16383 + "😀界"
        self.console.write(text)
        self.assertEqual(self.kernel.output, text)

    def test_console_retries_partial_writes(self):
        self.kernel.write_limit = 2
        self.console.write("abcdef")
        self.assertEqual(self.kernel.output, "abcdef")

    def test_resize_record_redraws_using_the_new_viewport(self):
        import wallpaper_tui
        import wallpaper_tui_terminal

        self.kernel.records.extend([InputRecord(4), key_record(character=ord("q"))])
        sizes = [os.terminal_size((30, 8)), os.terminal_size((80, 24))]
        with mock.patch.object(wallpaper_tui_terminal, "WINDOWS", True), \
             mock.patch.object(sys, "stdin", ConsoleStream(10)), \
             mock.patch.object(sys, "stdout", ConsoleStream(11)), \
             mock.patch.object(os, "get_terminal_size", side_effect=sizes):
            result = wallpaper_tui.run(PreviewBackend())
        self.assertEqual(result, 0)
        self.assertIn("Resize 36x10", self.kernel.output)
        self.assertIn("Pinwall", self.kernel.output)
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)

    def test_control_c_restores_console_and_returns_130(self):
        import wallpaper_tui
        import wallpaper_tui_terminal

        self.kernel.records.append(key_record(character=3))
        with mock.patch.object(wallpaper_tui_terminal, "WINDOWS", True), \
             mock.patch.object(sys, "stdin", ConsoleStream(10)), \
             mock.patch.object(sys, "stdout", ConsoleStream(11)), \
             mock.patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))):
            result = wallpaper_tui.run(PreviewBackend())
        self.assertEqual(result, 130)
        self.assertIn("\x1b[?25h\x1b[?1049l", self.kernel.output)
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)

    def test_windows_tui_focus_framing_block_preview_and_quit(self):
        import wallpaper_tui
        import wallpaper_tui_terminal

        sequence = [(0, ord("c")), (0x27, 0), (0x0D, 13), (0, ord("f")),
                    (0x26, 0), (0x0D, 13), (0, ord("s")), (0, ord("q"))]
        self.kernel.records.extend(key_record(key, character) for key, character in sequence)
        backend = PreviewBackend()
        output = ConsoleStream(11)
        with mock.patch.object(wallpaper_tui_terminal, "WINDOWS", True), \
             mock.patch.object(sys, "stdin", ConsoleStream(10)), \
             mock.patch.object(sys, "stdout", output), \
             mock.patch.object(os, "get_terminal_size", return_value=os.terminal_size((80, 24))):
            result = wallpaper_tui.run(backend)
        self.assertEqual(result, 0)
        assert backend.saved is not None
        assert backend.saved.framing is not None
        self.assertEqual(backend.saved.focus, (0.55, 0.5))
        self.assertEqual(backend.saved.framing.zoom, 105)
        self.assertIn("\x1b[38;2;", self.kernel.output)
        self.assertIn("\x1b[?1049l", self.kernel.output)
        self.assertEqual(self.kernel.modes, self.kernel.original_modes)


if __name__ == "__main__":
    unittest.main()
