from __future__ import annotations

import ctypes
import time
from collections import deque
from importlib import import_module

ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_LINE_INPUT = 0x0002
ENABLE_ECHO_INPUT = 0x0004
ENABLE_WINDOW_INPUT = 0x0008
ENABLE_MOUSE_INPUT = 0x0010
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
ENABLE_PROCESSED_OUTPUT = 0x0001
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("key_down", ctypes.c_int32), ("repeat", ctypes.c_uint16),
                ("virtual_key", ctypes.c_uint16), ("scan_code", ctypes.c_uint16),
                ("character", ctypes.c_uint16), ("control_state", ctypes.c_uint32)]


class EVENT_DATA(ctypes.Union):
    _fields_ = [("key", KEY_EVENT_RECORD), ("other", ctypes.c_uint32 * 4)]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("event_type", ctypes.c_uint16), ("event", EVENT_DATA)]


def _kernel32():
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise OSError("Windows console APIs are unavailable")
    kernel = loader("kernel32", use_last_error=True)
    handle, word = ctypes.c_void_p, ctypes.c_uint32
    kernel.GetConsoleMode.argtypes = [handle, ctypes.POINTER(word)]
    kernel.GetConsoleMode.restype = ctypes.c_int32
    kernel.SetConsoleMode.argtypes = [handle, word]
    kernel.SetConsoleMode.restype = ctypes.c_int32
    kernel.WaitForSingleObject.argtypes = [handle, word]
    kernel.WaitForSingleObject.restype = word
    kernel.ReadConsoleInputW.argtypes = [handle, ctypes.POINTER(INPUT_RECORD), word, ctypes.POINTER(word)]
    kernel.ReadConsoleInputW.restype = ctypes.c_int32
    kernel.WriteConsoleW.argtypes = [handle, ctypes.c_void_p, word, ctypes.POINTER(word), ctypes.c_void_p]
    kernel.WriteConsoleW.restype = ctypes.c_int32
    return kernel


def _get_osfhandle(fd: int) -> int:
    return import_module("msvcrt").get_osfhandle(fd)


def _win_error() -> OSError:
    factory = getattr(ctypes, "WinError", None)
    get_last_error = getattr(ctypes, "get_last_error", None)
    if factory is None or get_last_error is None:
        return OSError("Windows console APIs are unavailable")
    return factory(get_last_error())


class WindowsConsole:
    """Own native console modes and translate input records into TUI keys."""

    def __init__(self, input_fd: int, output_fd: int) -> None:
        self.kernel = _kernel32()
        self.input = _get_osfhandle(input_fd)
        self.output = _get_osfhandle(output_fd)
        self.saved_modes: tuple[int, int] | None = None
        self.pending: deque[str] = deque()
        self.high_surrogate: int | None = None

    def start(self) -> None:
        input_mode, output_mode = ctypes.c_uint32(), ctypes.c_uint32()
        if not self.kernel.GetConsoleMode(self.input, ctypes.byref(input_mode)):
            raise _win_error()
        if not self.kernel.GetConsoleMode(self.output, ctypes.byref(output_mode)):
            raise _win_error()
        self.saved_modes = (input_mode.value, output_mode.value)
        ready = False
        try:
            output_flags = ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING
            if not self.kernel.SetConsoleMode(self.output, output_mode.value | output_flags):
                raise _win_error()
            input_flags = ENABLE_PROCESSED_INPUT | ENABLE_WINDOW_INPUT | ENABLE_EXTENDED_FLAGS
            cleared_flags = (ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT | ENABLE_MOUSE_INPUT
                             | ENABLE_QUICK_EDIT_MODE | ENABLE_VIRTUAL_TERMINAL_INPUT)
            mode = (input_mode.value | input_flags) & ~cleared_flags
            if not self.kernel.SetConsoleMode(self.input, mode):
                raise _win_error()
            ready = True
        finally:
            if not ready:
                self.restore()

    def restore(self) -> None:
        if self.saved_modes is None:
            return
        modes, self.saved_modes = self.saved_modes, None
        try:
            if not self.kernel.SetConsoleMode(self.input, modes[0]):
                raise _win_error()
        finally:
            if not self.kernel.SetConsoleMode(self.output, modes[1]):
                raise _win_error()

    def write(self, text: str) -> None:
        data = text.encode("utf-16-le")
        while data:
            units = min(len(data) // 2, 16384)
            if units * 2 < len(data) and 0xD800 <= int.from_bytes(data[units * 2 - 2:units * 2], "little") <= 0xDBFF:
                units -= 1
            buffer = ctypes.create_string_buffer(data[:units * 2])
            written = ctypes.c_uint32()
            if not self.kernel.WriteConsoleW(self.output, buffer, units, ctypes.byref(written), None):
                raise _win_error()
            if not written.value:
                raise OSError("Windows console write made no progress")
            data = data[written.value * 2:]

    def _key(self, event: KEY_EVENT_RECORD) -> str | None:
        if not event.key_down:
            return None
        character = event.character
        if character == 3:
            raise KeyboardInterrupt
        controls = {8: "backspace", 9: "tab", 10: "enter", 13: "enter", 16: "ctrl-p", 21: "ctrl-u", 27: "esc"}
        keys = {0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x1B: "esc",
                0x21: "pgup", 0x22: "pgdn", 0x23: "end", 0x24: "home",
                0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down"}
        if character in controls:
            self.high_surrogate = None
            return controls[character]
        if not character:
            self.high_surrogate = None
            return keys.get(event.virtual_key)
        if 0xD800 <= character <= 0xDBFF:
            self.high_surrogate = character
            return None
        if 0xDC00 <= character <= 0xDFFF:
            if self.high_surrogate is None:
                return None
            character = 0x10000 + ((self.high_surrogate - 0xD800) << 10) + character - 0xDC00
        self.high_surrogate = None
        text = chr(character)
        return text if text.isprintable() else None

    def read_key(self, timeout: float) -> str | None:
        if self.pending:
            return self.pending.popleft()
        deadline = time.monotonic() + max(0.0, timeout)
        first_wait = True
        while first_wait or time.monotonic() < deadline:
            first_wait = False
            milliseconds = max(0, int((deadline - time.monotonic()) * 1000))
            state = self.kernel.WaitForSingleObject(self.input, milliseconds)
            if state == 0x102:
                return None
            if state != 0:
                raise _win_error()
            record, count = INPUT_RECORD(), ctypes.c_uint32()
            if not self.kernel.ReadConsoleInputW(self.input, ctypes.byref(record), 1, ctypes.byref(count)):
                raise _win_error()
            if record.event_type == 4:
                return None
            if record.event_type != 1 or not count.value:
                continue
            key = self._key(record.event.key)
            if key is not None:
                self.pending.extend([key] * max(1, record.event.key.repeat))
                return self.pending.popleft()
        return None
