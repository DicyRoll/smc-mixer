# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Audio level metering, delegated to a separate worker process (see meter_worker.py).

The worker samples peak levels with pulsectl; if it crashes, only the worker dies and
it is restarted here, so the mixer itself keeps running.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Hashable

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESTART_DELAY = 1.0

# target: (key, source name, sink-input index or None); key must be JSON-serialisable as a list
Target = tuple[Hashable, str, "int | None"]


class LevelMeter:
    def __init__(self, on_levels: Callable[[dict], None]):
        self._on_levels = on_levels
        self._targets: list[Target] = []
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._enabled = threading.Event()
        self._thread = threading.Thread(target=self._run, name="meter", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._enabled.set()
        self._kill()
        self._thread.join(timeout=2)

    def set_enabled(self, on: bool):
        if on:
            self._enabled.set()
        else:
            self._enabled.clear()
            self._kill()
            self._on_levels({})

    def set_targets(self, targets: list[Target]):
        with self._lock:
            if targets == self._targets:
                return
            self._targets = list(targets)
        self._send_targets()

    # -- internals ---------------------------------------------------------

    def _send_targets(self):
        with self._lock:
            proc = self._proc
            payload = json.dumps([[list(k) if isinstance(k, tuple) else k, src, idx]
                                  for k, src, idx in self._targets])
        if proc and proc.poll() is None and proc.stdin:
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

    def _kill(self):
        with self._lock:
            proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _run(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        while not self._stop.is_set():
            self._enabled.wait()
            if self._stop.is_set():
                return
            try:
                proc = subprocess.Popen([sys.executable, "-m", "smcmixer.meter_worker"], env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
            except OSError as e:
                log.warning("Cannot start level meter worker: %s", e)
                self._stop.wait(5)
                continue
            with self._lock:
                self._proc = proc
            self._send_targets()
            for line in proc.stdout:
                try:
                    pairs = json.loads(line)
                except ValueError:
                    continue
                self._on_levels({tuple(k) if isinstance(k, list) else k: v for k, v in pairs})
            code = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            if not self._stop.is_set() and self._enabled.is_set():
                log.warning("Level meter worker exited (code %s); restarting", code)
                self._on_levels({})
                self._stop.wait(RESTART_DELAY)
