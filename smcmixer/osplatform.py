# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Small OS integration helpers (Linux desktop / Windows) used by app, gui, config and engine.

Not named platform.py so it can never shadow the standard library module.
Functions check IS_WINDOWS at call time, so tests can exercise both variants on Linux.
"""

from __future__ import annotations

import getpass
import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

APP_NAME = "SMC Mixer Control"
APP_ID = "SMCMixerControl"  # Windows: named mutex (the installer's AppMutex) and AppUserModelID
LAUNCHER = Path(__file__).resolve().parent.parent / "smc-mixer"  # only exists in a checkout
AUTOSTART_FILE = Path.home() / ".config" / "autostart" / "smc-mixer.desktop"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # under HKEY_CURRENT_USER
RUN_VALUE = APP_NAME  # the installer's "Start at login" task writes the same value

_mutex = None  # Windows mutex handle, held for the life of the process


# ------------------------------------------------------------------ paths

def config_dir() -> Path:
    """XDG_CONFIG_HOME (also honoured on Windows, for tests), else ~/.config or %APPDATA%."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "smc-mixer"
    if IS_WINDOWS:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "smc-mixer"
    return Path.home() / ".config" / "smc-mixer"


def log_file() -> Path | None:
    """Windows only: a windowed exe has no console, so it logs here."""
    if not IS_WINDOWS:
        return None
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "smc-mixer" / "smc-mixer.log"


def setup_logging(debug: bool = False, console: bool = True):
    """console: False for pythonw.exe / the windowed exe, which have no stderr."""
    handlers: list[logging.Handler] = []
    if console:
        handlers.append(logging.StreamHandler())
    path = log_file()
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2,
                                                                 encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO, handlers=handlers or None,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


# --------------------------------------------------------- single instance

def instance_name() -> str:
    """Name of the QLocalServer that makes the app single-instance (per user)."""
    if IS_WINDOWS:
        try:
            user = getpass.getuser()
        except Exception:
            user = os.environ.get("USERNAME", "user")
        return f"smc-mixer-control-{user}"
    return f"smc-mixer-control-{os.getuid()}"


def init_process():
    """Windows: hold the named mutex the installer waits for, and set the taskbar identity."""
    global _mutex
    if not IS_WINDOWS:
        return
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.App")
    except (AttributeError, OSError):
        pass
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        _mutex = kernel32.CreateMutexW(None, False, APP_ID)
    except (AttributeError, OSError):
        _mutex = None


# --------------------------------------------------------------- autostart

def launch_command() -> list[str]:
    """How to start this copy of the app: frozen exe, checkout launcher, installed command, or -m."""
    if getattr(sys, "frozen", False):  # PyInstaller
        return [sys.executable]
    python = sys.executable
    if IS_WINDOWS:  # no console window at login
        pythonw = Path(python).with_name("pythonw.exe")
        if pythonw.exists():
            python = str(pythonw)
    if LAUNCHER.exists():
        return [python, str(LAUNCHER)]
    beside = Path(sys.executable).parent / ("smc-mixer.exe" if IS_WINDOWS else "smc-mixer")  # in a venv
    installed = str(beside) if beside.exists() else shutil.which("smc-mixer")
    if installed:
        return [installed]
    return [python, "-m", "smcmixer"]


def desktop_quote(arg: str) -> str:
    """Quote one argument for the Exec= key of a .desktop file."""
    if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'


def _reg():
    import winreg

    return winreg


def autostart_command() -> str:
    """The command line autostart runs (Windows Run value / .desktop Exec)."""
    args = [*launch_command(), "--hidden"]
    if IS_WINDOWS:
        return subprocess.list2cmdline(args)
    return " ".join(desktop_quote(a) for a in args)


def autostart_enabled() -> bool:
    if IS_WINDOWS:
        reg = _reg()
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
                reg.QueryValueEx(key, RUN_VALUE)
            return True
        except OSError:
            return False
    return AUTOSTART_FILE.exists()


def set_autostart(on: bool, icon: str = "smc-mixer"):
    if IS_WINDOWS:
        reg = _reg()
        if on:
            with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                reg.SetValueEx(key, RUN_VALUE, 0, reg.REG_SZ, autostart_command())
        else:
            try:
                with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                    reg.DeleteValue(key, RUN_VALUE)
            except OSError:
                pass  # already off
        return
    if on:
        AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART_FILE.write_text(
            f"[Desktop Entry]\nType=Application\nName={APP_NAME}\n"
            f"Exec={autostart_command()}\nIcon={icon}\n"
            "X-GNOME-Autostart-enabled=true\n")
    elif AUTOSTART_FILE.exists():
        AUTOSTART_FILE.unlink()


# ------------------------------------------------------------------- misc

def osd(text: str, tray=None, icon: str = "audio-volume-high"):
    """On-screen message: KDE Plasma's OSD on Linux, a tray notification on Windows."""
    if IS_WINDOWS:
        if tray is not None:
            from PyQt6.QtWidgets import QSystemTrayIcon

            tray.showMessage(APP_NAME, text, QSystemTrayIcon.MessageIcon.Information, 2000)
        return
    from PyQt6.QtDBus import QDBusConnection, QDBusInterface

    iface = QDBusInterface("org.kde.plasmashell", "/org/kde/osdService", "org.kde.osdService",
                           QDBusConnection.sessionBus())
    if iface.isValid():
        iface.call("showText", icon, text)


def run_command(arg: str):
    """Run a user command from a "Run command" binding, detached from this process."""
    kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(arg, shell=True, **kwargs)


def legacy_supported() -> bool:
    """The replaced Linux tools (NativMix, midi-media.sh under systemd) can only exist on Linux."""
    return not IS_WINDOWS
