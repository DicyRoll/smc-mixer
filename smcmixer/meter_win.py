# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Windows level metering: IAudioMeterInformation peaks, polled on a thread at 10 Hz.

Same API as meter_pulse.LevelMeter. Targets are (key, endpoint ID, session index or None);
the meter interfaces come from audio_win (SESSION_METERS / ENDPOINTS). No subprocess is
needed: reading a peak value can't crash like libpulse's record streams.

A capture endpoint (microphone) only reports levels while something records from it, so
while one is metered a shared-mode capture stream is kept open on it. Windows 11 then shows
its microphone-in-use indicator for this app.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from typing import Callable

from . import audio_win
from .meter import Target

log = logging.getLogger(__name__)

POLL_SECONDS = 0.1
CAPTURE_BUFFER = 10_000_000  # 1 s in 100 ns units


def _open_capture(dev):
    import comtypes
    from pycaw.api.audioclient import IAudioClient

    client = dev.Activate(IAudioClient._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient)
    fmt = client.GetMixFormat()
    try:
        client.Initialize(0, 0, CAPTURE_BUFFER, 0, fmt, None)  # AUDCLNT_SHAREMODE_SHARED
    finally:
        ctypes.windll.ole32.CoTaskMemFree(fmt)
    client.Start()
    return client


class LevelMeter:
    def __init__(self, on_levels: Callable[[dict], None]):
        self._on_levels = on_levels
        self._targets: list[Target] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._enabled = threading.Event()
        self._captures: dict[str, object] = {}  # endpoint ID -> started IAudioClient
        self._thread = threading.Thread(target=self._run, name="meter", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._enabled.set()
        self._thread.join(timeout=2)

    def set_enabled(self, on: bool):
        if on:
            self._enabled.set()
        else:
            self._enabled.clear()
            self._on_levels({})

    def set_targets(self, targets: list[Target]):
        with self._lock:
            self._targets = list(targets)

    # -- internals (meter thread) -------------------------------------------

    def _sync_captures(self, wanted: set[str]):
        for eid in [e for e in self._captures if e not in wanted]:
            client = self._captures.pop(eid)
            try:
                client.Stop()
            except Exception:
                pass
        for eid in wanted - set(self._captures):
            entry = audio_win.ENDPOINTS.get(eid)
            if entry is None:
                continue
            try:
                self._captures[eid] = _open_capture(entry[0])
            except Exception as e:
                log.warning("Cannot open the microphone for metering (%s): %s", eid, e)
                self._captures[eid] = None  # don't retry every 100 ms; dropped when no longer wanted

    def _sample(self, targets: list[Target]) -> dict:
        sessions, endpoints = audio_win.SESSION_METERS, audio_win.ENDPOINTS
        self._sync_captures({src for _k, src, idx in targets
                             if idx is None and endpoints.get(src, (None, None, None))[1] == audio_win.E_CAPTURE})
        out: dict = {}
        for key, src, idx in targets:
            meter = sessions.get(idx) if idx is not None else endpoints.get(src, (None, None, None))[2]
            value = 0.0
            if meter is not None:
                try:
                    value = float(meter.GetPeakValue())
                except Exception:
                    value = 0.0
            out[key] = max(out.get(key, 0.0), value)
        return out

    def _run(self):
        import comtypes

        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)  # same apartment as audio_win's objects
        while not self._stop.is_set():
            if not self._enabled.is_set():
                self._sync_captures(set())
                self._enabled.wait()
                continue
            with self._lock:
                targets = list(self._targets)
            try:
                levels = self._sample(targets)
            except Exception as e:
                log.debug("Level meter: %s", e)
                levels = {}
            if self._enabled.is_set() and not self._stop.is_set():
                self._on_levels(levels)
            self._stop.wait(POLL_SECONDS)
        self._sync_captures(set())
