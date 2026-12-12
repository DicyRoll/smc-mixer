# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Win32 process helpers via ctypes (used by audio_win and focus_win).

Importable on any OS (tests); the functions only work on Windows.
"""

from __future__ import annotations

import ctypes
import functools
import threading
import time
from ctypes import wintypes
from pathlib import PureWindowsPath

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
PARENT_MAP_TTL = 2.0  # seconds a process snapshot is reused


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),  # ULONG_PTR
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_k32 = None
_ver = None
_lock = threading.Lock()
_parents: tuple[float, dict[int, int]] = (0.0, {})


def _kernel32():
    global _k32
    if _k32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for fn in (k.Process32FirstW, k.Process32NextW):
            fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            fn.restype = wintypes.BOOL
        _k32 = k
    return _k32


def _version():
    global _ver
    if _ver is None:
        v = ctypes.WinDLL("version")
        v.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        v.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        v.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        v.GetFileVersionInfoW.restype = wintypes.BOOL
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                     ctypes.POINTER(wintypes.UINT)]
        v.VerQueryValueW.restype = wintypes.BOOL
        _ver = v
    return _ver


def exe_path(pid: int) -> str:
    """Full path of a process's executable, or "" (no access, gone, pid 0)."""
    if pid <= 0:
        return ""
    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(h)


def exe_stem(path: str) -> str:
    """r"C:\\Program Files\\App\\chrome.exe" -> "chrome"."""
    return PureWindowsPath(path).stem if path else ""


@functools.lru_cache(maxsize=256)
def file_description(path: str) -> str:
    """The FileDescription from an exe's version resource ("Google Chrome"), or ""."""
    if not path:
        return ""
    try:
        v = _version()
        size = v.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not v.GetFileVersionInfoW(path, 0, size, data):
            return ""
        ptr, length = ctypes.c_void_p(), wintypes.UINT()
        langs = []
        if v.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(length)) \
                and length.value >= 4:
            words = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD))
            langs = [(words[2 * i], words[2 * i + 1]) for i in range(length.value // 4)]
        for lang, cp in [*langs, (0x0409, 0x04B0), (0x0409, 0x04E4), (0x0000, 0x04B0)]:
            key = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileDescription"
            if v.VerQueryValueW(data, key, ctypes.byref(ptr), ctypes.byref(length)) and length.value > 1:
                text = ctypes.wstring_at(ptr, length.value).split("\0", 1)[0].strip()
                if text:
                    return text
    except OSError:
        pass
    return ""


def parent_map() -> dict[int, int]:
    """{pid: parent pid} for all processes (snapshot reused for PARENT_MAP_TTL seconds)."""
    global _parents
    with _lock:
        stamp, cached = _parents
        if time.monotonic() - stamp < PARENT_MAP_TTL:
            return cached
    k = _kernel32()
    out: dict[int, int] = {}
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap and snap != INVALID_HANDLE_VALUE:
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                ok = k.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k.CloseHandle(snap)
    with _lock:
        _parents = (time.monotonic(), out)
    return out


def ancestors(pid: int, parents: dict[int, int], depth: int = 12) -> list[int]:
    """[pid, parent, grandparent, ...] from a parent map. Windows reuses pids, so stop at cycles."""
    chain: list[int] = []
    while pid > 4 and depth > 0 and pid not in chain:  # 0 = idle, 4 = System
        chain.append(pid)
        pid = parents.get(pid, 0)
        depth -= 1
    return chain
