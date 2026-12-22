"""Windows per-monitor wallpaper integration; safe to import on other platforms."""

import contextlib
import ctypes
import os
import subprocess
import uuid
from typing import TypedDict

CLSCTX_ALL = 23


class Screen(TypedDict):
    id: str
    name: str
    width: int
    height: int


class Readback(TypedDict):
    id: str
    path: str


class ApplyError(RuntimeError):
    def __init__(self, errors, screens):
        super().__init__("; ".join(str(error) for error in errors))
        self.screens = screens


class _GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, value):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


class _Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int32) for name in ("left", "top", "right", "bottom")]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("monitor", _Rect), ("work", _Rect),
                ("flags", ctypes.c_uint32), ("device", ctypes.c_wchar * 32)]


def _check(result):
    if result < 0:
        raise OSError("Windows HRESULT 0x%08X" % (result & 0xFFFFFFFF))
    return result


class _DesktopWallpaper:
    def __init__(self, ole, pointer):
        self.ole = ole
        self.pointer = pointer

    def call(self, index, types, *args):
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        method = ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, *types)(table[index])
        return _check(method(self.pointer, *args))

    def string(self, index, argtype, arg):
        value = ctypes.c_void_p()
        try:
            self.call(index, (argtype, ctypes.POINTER(ctypes.c_void_p)), arg, ctypes.byref(value))
            return ctypes.wstring_at(value.value) if value.value else ""
        finally:
            self.ole.CoTaskMemFree(value)

    def get(self, monitor):
        return self.string(4, ctypes.c_wchar_p, monitor)

    def set(self, monitor, path):
        self.call(3, (ctypes.c_wchar_p, ctypes.c_wchar_p), monitor, path)

    def monitors(self):
        count = ctypes.c_uint32()
        self.call(6, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count))
        result = []
        for index in range(count.value):
            monitor = self.string(5, ctypes.c_uint32, index)
            rect = _Rect()
            status = self.call(7, (ctypes.c_wchar_p, ctypes.POINTER(_Rect)), monitor, ctypes.byref(rect))
            if status == 0:
                result.append((monitor, (rect.left, rect.top, rect.right, rect.bottom)))
        return result


@contextlib.contextmanager
def _wallpaper():
    if os.name != "nt":
        raise OSError("Windows desktop is unavailable")
    ole = ctypes.WinDLL("ole32")
    ole.CoInitializeEx.restype = ctypes.c_int32
    ole.CoCreateInstance.restype = ctypes.c_int32
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    status = ole.CoInitializeEx(None, 2)
    initialized = status >= 0
    if not initialized and status != -2147417850:  # RPC_E_CHANGED_MODE: already initialized
        _check(status)
    pointer = ctypes.c_void_p()
    try:
        clsid = _GUID("C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD")
        iid = _GUID("B92B56A9-8B55-4E14-9A89-0199BBB6F93B")
        _check(ole.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(pointer)))
        api = _DesktopWallpaper(ole, pointer)
        try:
            yield api
        finally:
            api.call(2, ())
    finally:
        if initialized:
            ole.CoUninitialize()


@contextlib.contextmanager
def _physical_coordinates():
    user = ctypes.WinDLL("user32", use_last_error=True)
    change = user.SetThreadDpiAwarenessContext
    change.argtypes = [ctypes.c_void_p]
    change.restype = ctypes.c_void_p
    previous = change(ctypes.c_void_p(-3))
    if not previous:
        raise OSError("Unable to enable per-monitor DPI awareness")
    try:
        yield
    finally:
        change(previous)


def _monitor_info(rect):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.MonitorFromRect.argtypes = [ctypes.POINTER(_Rect), ctypes.c_uint32]
    user.MonitorFromRect.restype = ctypes.c_void_p
    user.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
    bounds = _Rect(*rect)
    handle = user.MonitorFromRect(ctypes.byref(bounds), 0)
    info = _MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not handle or not user.GetMonitorInfoW(handle, ctypes.byref(info)):
        raise OSError("Unable to identify display")
    return bool(info.flags & 1), info.device


def detect_screens() -> list[Screen]:
    with _physical_coordinates(), _wallpaper() as api:
        screens = []
        for monitor, rect in api.monitors():
            primary, name = _monitor_info(rect)
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            if width <= 0 or height <= 0:
                raise RuntimeError("Invalid display dimensions")
            screens.append((primary, Screen(id=monitor, name=name, width=width, height=height)))
        screens.sort(key=lambda item: not item[0])
        return [screen for _, screen in screens]


def set_wallpapers(screens, paths):
    if len(screens) != len(paths):
        raise RuntimeError("Screen and path counts differ")
    if not screens:
        return
    ids = [screen.get("id") for screen in screens]
    if any(not isinstance(monitor, str) or not monitor for monitor in ids) or len(set(ids)) != len(ids):
        raise RuntimeError("Screen IDs must be unique nonempty strings")
    absolute = [os.path.abspath(os.fspath(path)) for path in paths]
    if not all(os.path.isfile(path) for path in absolute):
        raise RuntimeError("Wallpaper file is missing")
    with _wallpaper() as api:
        available = {monitor for monitor, _ in api.monitors()}
        if any(monitor not in available for monitor in ids):
            raise RuntimeError("A requested display is no longer attached")
        previous = {monitor: api.get(monitor) for monitor in ids}
        changed = []
        try:
            for monitor, path in zip(ids, absolute):
                changed.append(monitor)
                api.set(monitor, path)
        except (OSError, RuntimeError) as error:
            errors = [error]
            for monitor in reversed(changed):
                try:
                    api.set(monitor, previous[monitor])
                except (OSError, RuntimeError) as rollback_error:
                    errors.append(rollback_error)
            readback = []
            for monitor in ids:
                try:
                    readback.append(Readback(id=monitor, path=api.get(monitor)))
                except (OSError, RuntimeError) as read_error:
                    errors.append(read_error)
            raise ApplyError(errors, readback) from error


def _session_unlocked():
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    buffer = ctypes.c_void_p()
    size = ctypes.c_uint32()
    wts.WTSQuerySessionInformationW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)]
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(buffer), ctypes.byref(size)):
        raise OSError("Unable to query session")
    try:
        if not buffer.value or size.value < 20:
            raise OSError("Invalid session information")
        # The level-one union is 8-byte aligned because it contains LARGE_INTEGER fields.
        fields = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_uint32))
        return fields[0] == 1 and fields[3] == 0 and fields[4] == 1
    finally:
        wts.WTSFreeMemory(buffer)


def screen_locked() -> bool:
    try:
        return not _session_unlocked()
    except (OSError, AttributeError):
        return True


def dark_mode() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        return False


def _notify(title, message):
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n=New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon=[System.Drawing.SystemIcons]::Information; $n.Visible=$true; "
        "$n.ShowBalloonTip(5000,$env:PINWALL_TITLE,$env:PINWALL_MESSAGE,"
        "[System.Windows.Forms.ToolTipIcon]::Info); Start-Sleep -Seconds 6; $n.Dispose()"
    )
    env = os.environ.copy()
    env.update(PINWALL_TITLE=title, PINWALL_MESSAGE=message)
    subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                     env=env, creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def notify(title: str, message: str) -> None:
    try:
        if os.name == "nt":
            _notify(title, message)
    except (OSError, ValueError):
        return
