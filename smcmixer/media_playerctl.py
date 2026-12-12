# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Linux media player control via playerctl (MPRIS), plus playback-state following for LEDs."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from typing import Callable

log = logging.getLogger(__name__)

PLAYERCTL = shutil.which("playerctl")


def media_action(action: str):
    if not PLAYERCTL:
        log.warning("playerctl not installed; media buttons disabled")
        return
    subprocess.Popen([PLAYERCTL, action], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class PlaybackFollower:
    """Runs `playerctl --follow status` and reports whether anything is playing."""

    def __init__(self, on_change: Callable[[bool], None]):
        self._on_change = on_change
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self.playing = False

    def start(self):
        if PLAYERCTL:
            threading.Thread(target=self._run, name="playerctl", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self):
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen([PLAYERCTL, "--follow", "status"], stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, text=True)
                for line in self._proc.stdout:
                    playing = line.strip() == "Playing"
                    if playing != self.playing:
                        self.playing = playing
                        self._on_change(playing)
                self._proc.wait()
            except OSError as e:
                log.warning("playerctl follow failed: %s", e)
            self._stop.wait(2.0)
