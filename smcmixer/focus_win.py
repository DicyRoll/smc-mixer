# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Windows focused-window tracking: SetWinEventHook(EVENT_SYSTEM_FOREGROUND).

The out-of-context hook is installed on the Qt main thread, whose event loop pumps the
Windows messages that deliver it, so the callback runs on the main thread too.
resource_class is the exe name without ".exe" (e.g. "chrome"). UWP apps run inside
ApplicationFrameHost.exe: their real process owns the child CoreWindow.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

from PyQt6.QtCore import QObject, pyqtSignal

from . import win32util
from .focus import FocusedWindow

log = logging.getLogger(__name__)

EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
FRAME_HOST = "applicationframehost"

WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
                                  wintypes.LONG, wintypes.DWORD, wintypes.DWORD) \
    if hasattr(ctypes, "WINFUNCTYPE") else None
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) \
    if hasattr(ctypes, "WINFUNCTYPE") else None

_u32 = None


def _user32():
    global _u32
    if _u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, WINEVENTPROC,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        u.SetWinEventHook.restype = wintypes.HANDLE
        u.UnhookWinEvent.argtypes = [wintypes.HANDLE]
        u.UnhookWinEvent.restype = wintypes.BOOL
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
        u.EnumChildWindows.restype = wintypes.BOOL
        _u32 = u
    return _u32


def _window_pid(hwnd) -> int:
    pid = wintypes.DWORD(0)
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _window_text(hwnd) -> str:
    u = _user32()
    n = u.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _uwp_child_pid(hwnd, host_pid: int) -> int:
    """The pid of a UWP app hosted in an ApplicationFrameHost window (0 if none yet)."""
    found = []

    def cb(child, _lparam):
        pid = _window_pid(child)
        if pid and pid != host_pid:
            found.append(pid)
            return False
        return True

    _user32().EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return found[0] if found else 0


def describe_window(hwnd) -> FocusedWindow | None:
    if not hwnd:
        return None
    pid = _window_pid(hwnd)
    stem = win32util.exe_stem(win32util.exe_path(pid))
    if stem.lower() == FRAME_HOST:
        child = _uwp_child_pid(hwnd, pid)
        if child:
            pid, stem = child, win32util.exe_stem(win32util.exe_path(child))
    return FocusedWindow(pid, stem, _window_text(hwnd))


class FocusTracker(QObject):
    changed = pyqtSignal(object)  # FocusedWindow

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current: FocusedWindow | None = None
        self.active = False
        self._hook = None
        self._proc = None  # keep the ctypes callback alive while hooked

    def start(self) -> bool:
        if self.active:
            return True
        try:
            self._proc = WINEVENTPROC(self._on_event)
            self._hook = _user32().SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None,
                                                   self._proc, 0, 0,
                                                   WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
        except (AttributeError, OSError) as e:
            log.warning("Focus tracking unavailable: %s", e)
            return False
        if not self._hook:
            log.warning("Focus tracking: SetWinEventHook failed (error %s)", ctypes.get_last_error())
            self._proc = None
            return False
        self.active = True
        log.info("Focus tracking active (foreground window hook)")
        self._report(_user32().GetForegroundWindow())
        return True

    def stop(self):
        if not self.active:
            return
        try:
            _user32().UnhookWinEvent(self._hook)
        except OSError:
            pass
        self._hook = None
        self._proc = None
        self.active = False

    def _on_event(self, _hook, _event, hwnd, id_object, _id_child, _thread, _time):
        if id_object != 0:  # OBJID_WINDOW only
            return
        try:
            self._report(hwnd)
        except Exception:
            log.exception("Focus tracking callback failed")  # never let an exception escape into ctypes

    def _report(self, hwnd):
        win = describe_window(hwnd)
        if win is not None:
            self.current = win
            self.changed.emit(win)


def process_ancestors(pid: int, depth: int = 12) -> list[int]:
    """[pid, parent, grandparent, ...] from a (cached) Toolhelp process snapshot."""
    return win32util.ancestors(pid, win32util.parent_map(), depth)
