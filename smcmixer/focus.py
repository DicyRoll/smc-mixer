# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Focused-window tracking: the platform's FocusTracker, and matching streams to a window.

FocusTracker(parent) is a QObject with a `changed(FocusedWindow)` signal, `start() -> bool`,
`stop()`, `active` and `current`. process_ancestors(pid) returns [pid, parent, ...].
Linux: KWin script + D-Bus (focus_kwin.py). Windows: SetWinEventHook (focus_win.py).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass


@dataclass
class FocusedWindow:
    pid: int
    resource_class: str  # KWin resource class / Windows exe name without ".exe"
    caption: str


def stream_belongs_to_window(stream, win: FocusedWindow) -> bool:
    if win.pid and stream.pid and win.pid in process_ancestors(stream.pid):
        return True
    rc = win.resource_class.lower()
    if not rc:
        return False
    names = {stream.name.lower(), (stream.binary or "").lower()}
    names.discard("")
    return any(rc == n or rc.split(".")[-1] == n or n in rc for n in names)


# Imported last: the backends import FocusedWindow from this module.
if sys.platform == "win32":
    from .focus_win import FocusTracker, process_ancestors  # noqa: E402
else:
    from .focus_kwin import FocusTracker, process_ancestors  # noqa: E402

__all__ = ["FocusTracker", "FocusedWindow", "process_ancestors", "stream_belongs_to_window"]
