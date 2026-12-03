# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Focused-window tracking on KDE Plasma (Wayland or X11) via a tiny KWin script.

The KWin script calls back into this process over D-Bus whenever the active
window changes. Other desktops are simply unsupported (the feature stays idle).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtClassInfo, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage

from .config import CONFIG_DIR

log = logging.getLogger(__name__)

SERVICE = "io.github.smcmixer"
OBJECT_PATH = "/Focus"
INTERFACE = "io.github.smcmixer.Focus"
PLUGIN_NAME = "smc-mixer-focus"

KWIN_SCRIPT = f"""
function report(w) {{
    callDBus("{SERVICE}", "{OBJECT_PATH}", "{INTERFACE}", "activeWindow",
             w ? String(w.pid) : "0",
             w ? String(w.resourceClass) : "",
             w ? String(w.caption) : "");
}}
workspace.windowActivated.connect(report);
report(workspace.activeWindow);
"""


@dataclass
class FocusedWindow:
    pid: int
    resource_class: str
    caption: str


@pyqtClassInfo("D-Bus Interface", INTERFACE)
class _Receiver(QObject):
    received = pyqtSignal(int, str, str)

    @pyqtSlot(str, str, str)
    def activeWindow(self, pid: str, resource_class: str, caption: str):  # noqa: N802 (D-Bus name)
        try:
            p = int(float(pid))
        except ValueError:
            p = 0
        self.received.emit(p, resource_class, caption)


class FocusTracker(QObject):
    changed = pyqtSignal(object)  # FocusedWindow

    def __init__(self, parent=None):
        super().__init__(parent)
        self._receiver = _Receiver(self)
        self._receiver.received.connect(self._on_received)
        self.current: FocusedWindow | None = None
        self.active = False

    def start(self) -> bool:
        if "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
            log.info("Focus tracking: not a KDE session, disabled")
            return False
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return False
        if not bus.registerService(SERVICE):
            log.warning("Focus tracking: D-Bus name %s already taken", SERVICE)
            return False
        if not bus.registerObject(OBJECT_PATH, self._receiver, QDBusConnection.RegisterOption.ExportAllSlots):
            log.warning("Focus tracking: could not export D-Bus object")
            return False
        script = CONFIG_DIR / "kwin-focus.js"
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        script.write_text(KWIN_SCRIPT)
        kwin = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if not kwin.isValid():
            log.warning("Focus tracking: KWin scripting interface unavailable")
            return False
        kwin.call("unloadScript", PLUGIN_NAME)
        reply = kwin.call("loadScript", str(script), PLUGIN_NAME)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            log.warning("Focus tracking: loadScript failed: %s", reply.errorMessage())
            return False
        kwin.call("start")
        self.active = True
        log.info("Focus tracking active (KWin script %s)", PLUGIN_NAME)
        return True

    def stop(self):
        if not self.active:
            return
        bus = QDBusConnection.sessionBus()
        kwin = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if kwin.isValid():
            kwin.call("unloadScript", PLUGIN_NAME)
        bus.unregisterObject(OBJECT_PATH)
        bus.unregisterService(SERVICE)
        self.active = False

    def _on_received(self, pid: int, resource_class: str, caption: str):
        self.current = FocusedWindow(pid, resource_class, caption)
        self.changed.emit(self.current)


def process_ancestors(pid: int, depth: int = 12) -> list[int]:
    """[pid, parent, grandparent, ...] using /proc."""
    chain = []
    while pid > 1 and depth > 0:
        chain.append(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        depth -= 1
    return chain


def stream_belongs_to_window(stream, win: FocusedWindow) -> bool:
    if win.pid and stream.pid and win.pid in process_ancestors(stream.pid):
        return True
    rc = win.resource_class.lower()
    if not rc:
        return False
    names = {stream.name.lower(), (stream.binary or "").lower()}
    names.discard("")
    return any(rc == n or rc.split(".")[-1] == n or n in rc for n in names)
