# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Audio model shared by all backends, and the platform's AudioBackend.

AudioBackend (same public API on every platform) runs on a worker thread: commands are
coalesced by key so a fader storm only applies the latest value, and a fresh Snapshot
is published after changes. Linux: pulsectl (PipeWire-Pulse), see audio_pulse.py.
Windows: Core Audio (pycaw/comtypes), see audio_win.py.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field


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


# Imported last: the backends import the types above from this module.
if sys.platform == "win32":
    from .audio_win import AudioBackend  # noqa: E402
else:
    from .audio_pulse import AudioBackend  # noqa: E402

__all__ = ["AudioBackend", "Device", "Snapshot", "Stream", "balanced"]
