# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Audio backend: one pulsectl connection (PipeWire-Pulse) on a worker thread.

Commands are coalesced by key so a fader storm only applies the latest value.
After any server event a fresh Snapshot is published (throttled).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable

import pulsectl

log = logging.getLogger(__name__)

SNAPSHOT_MIN_INTERVAL = 0.05
LISTEN_TIMEOUT = 0.1


@dataclass
class Device:
    index: int
    name: str
    description: str
    volumes: list[float]
    muted: bool
    monitor: str = ""  # monitor source name (sinks only), used for level metering

    @property
    def volume(self) -> float:
        return max(self.volumes) if self.volumes else 0.0


@dataclass
class Stream:
    index: int
    name: str
    binary: str
    pid: int
    media: str
    icon: str
    sink: int
    volumes: list[float]
    muted: bool
    corked: bool
    role: str = ""

    @property
    def volume(self) -> float:
        return max(self.volumes) if self.volumes else 0.0

    def matches(self, names_lower: set[str]) -> bool:
        return self.name.lower() in names_lower or (self.binary and self.binary.lower() in names_lower)


@dataclass
class Snapshot:
    sinks: list[Device] = field(default_factory=list)
    sources: list[Device] = field(default_factory=list)
    streams: list[Stream] = field(default_factory=list)
    default_sink: str = ""
    default_source: str = ""

    def sink(self, name: str) -> Device | None:
        return next((d for d in self.sinks if d.name == name), None)

    def sink_by_index(self, index: int) -> Device | None:
        return next((d for d in self.sinks if d.index == index), None)

    def source(self, name: str) -> Device | None:
        return next((d for d in self.sources if d.name == name), None)


def balanced(volume: float, balance: float, channels: int) -> list[float]:
    volume = max(0.0, min(1.0, volume))
    if channels == 2:
        return [volume * min(1.0, 1.0 - balance), volume * min(1.0, 1.0 + balance)]
    return [volume] * max(1, channels)


class AudioBackend:
    def __init__(self, on_snapshot: Callable[[Snapshot], None], on_status: Callable[[str, bool], None]):
        self._on_snapshot = on_snapshot
        self._on_status = on_status
        self._pending: OrderedDict[tuple, Callable] = OrderedDict()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._dirty = True
        self._pulse: pulsectl.Pulse | None = None
        self._thread = threading.Thread(target=self._run, name="audio", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake()
        self._thread.join(timeout=3)

    # -- public commands (thread-safe) -------------------------------------

    def set_stream_volume(self, index: int, volume: float, balance: float = 0.0):
        def fn(p: pulsectl.Pulse):
            si = p.sink_input_info(index)
            p.sink_input_volume_set(index, pulsectl.PulseVolumeInfo(balanced(volume, balance, len(si.volume.values))))
        self._submit(("svol", index), fn)

    def set_stream_mute(self, index: int, mute: bool):
        self._submit(("smute", index), lambda p: p.sink_input_mute(index, mute))

    def move_stream(self, index: int, sink_name: str):
        def fn(p: pulsectl.Pulse):
            p.sink_input_move(index, p.get_sink_by_name(sink_name).index)
        self._submit(("move", index), fn)

    def set_device_volume(self, kind: str, name: str, volume: float, balance: float = 0.0):
        def fn(p: pulsectl.Pulse):
            dev = p.get_sink_by_name(name) if kind == "sink" else p.get_source_by_name(name)
            vol = pulsectl.PulseVolumeInfo(balanced(volume, balance, len(dev.volume.values)))
            (p.sink_volume_set if kind == "sink" else p.source_volume_set)(dev.index, vol)
        self._submit(("dvol", kind, name), fn)

    def set_device_mute(self, kind: str, name: str, mute: bool):
        def fn(p: pulsectl.Pulse):
            dev = p.get_sink_by_name(name) if kind == "sink" else p.get_source_by_name(name)
            (p.sink_mute if kind == "sink" else p.source_mute)(dev.index, mute)
        self._submit(("dmute", kind, name), fn)

    def set_default(self, kind: str, name: str):
        def fn(p: pulsectl.Pulse):
            dev = p.get_sink_by_name(name) if kind == "sink" else p.get_source_by_name(name)
            p.default_set(dev)
        self._submit(("default", kind), fn)

    # -- internals ---------------------------------------------------------

    def _submit(self, key: tuple, fn: Callable):
        with self._lock:
            self._pending.pop(key, None)
            self._pending[key] = fn
        self._wake()

    def _wake(self):
        p = self._pulse
        if p is not None:
            try:
                p.event_listen_stop()
            except Exception:
                pass

    def _on_event(self, ev):
        self._dirty = True
        raise pulsectl.PulseLoopStop

    def _drain(self, pulse: pulsectl.Pulse):
        while True:
            with self._lock:
                if not self._pending:
                    return
                _, fn = self._pending.popitem(last=False)
            try:
                fn(pulse)
            except pulsectl.PulseIndexError:
                pass  # stream/device vanished
            except pulsectl.PulseOperationFailed as e:
                log.debug("Pulse op failed: %s", e)
            self._dirty = True

    def _snapshot(self, p: pulsectl.Pulse) -> Snapshot:
        info = p.server_info()
        snap = Snapshot(default_sink=info.default_sink_name or "", default_source=info.default_source_name or "")
        for s in p.sink_list():
            snap.sinks.append(Device(s.index, s.name, s.description, list(s.volume.values), bool(s.mute),
                                     s.monitor_source_name or ""))
        for s in p.source_list():
            if s.name.endswith(".monitor"):
                continue
            snap.sources.append(Device(s.index, s.name, s.description, list(s.volume.values), bool(s.mute)))
        for si in p.sink_input_list():
            pr = si.proplist
            if str(pr.get("node.passive", "")) == "true":
                continue
            binary = pr.get("application.process.binary", "") or ""
            name = pr.get("application.name") or binary or pr.get("media.name") or "Unknown"
            try:
                pid = int(pr.get("application.process.id", 0) or 0)
            except ValueError:
                pid = 0
            snap.streams.append(Stream(
                index=si.index, name=name, binary=binary, pid=pid,
                media=pr.get("media.name", "") or "",
                icon=pr.get("application.icon_name", "") or "",
                sink=si.sink, volumes=list(si.volume.values), muted=bool(si.mute),
                corked=bool(si.corked), role=pr.get("media.role", "") or "",
            ))
        return snap

    def _run(self):
        while not self._stop.is_set():
            try:
                with pulsectl.Pulse("smc-mixer-control") as pulse:
                    pulse.event_mask_set("sink", "source", "sink_input", "server")
                    pulse.event_callback_set(self._on_event)
                    self._pulse = pulse
                    self._dirty = True
                    self._on_status("Audio server connected", True)
                    last = 0.0
                    while not self._stop.is_set():
                        self._drain(pulse)
                        now = time.monotonic()
                        if self._dirty and now - last >= SNAPSHOT_MIN_INTERVAL:
                            self._dirty = False
                            last = now
                            self._on_snapshot(self._snapshot(pulse))
                        timeout = LISTEN_TIMEOUT
                        if self._dirty:
                            timeout = max(0.005, SNAPSHOT_MIN_INTERVAL - (time.monotonic() - last))
                        pulse.event_listen(timeout=timeout)
                    self._drain(pulse)  # apply last commands (e.g. un-solo) before exiting
            except Exception as e:
                self._pulse = None
                log.warning("Audio backend error: %s", e)
                self._on_status(f"Audio server unavailable: {e}", False)
                self._stop.wait(2.0)
            finally:
                self._pulse = None
