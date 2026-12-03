# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared fixtures. Everything runs headless and never touches real audio or MIDI hardware."""

import os
import sys
import tempfile
from pathlib import Path

# Must happen before smcmixer.config is imported (it reads XDG_CONFIG_HOME at import time).
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="smc-mixer-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from smcmixer import config as cfgmod  # noqa: E402
from smcmixer.audio import Device, Snapshot, Stream  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


class FakeAudio:
    """Records every command the engine would send to the audio server."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, *args))

    def mutes(self):
        return {(c[1], c[2]) for c in self.calls if c[0] == "set_stream_mute"}


def make_stream(index, name, sink=1, corked=False, muted=False):
    return Stream(index=index, name=name, binary=name.lower(), pid=1000 + index, media="", icon="",
                  sink=sink, volumes=[0.5, 0.5], muted=muted, corked=corked)


SINKS = [Device(1, "out", "Speakers", [1.0, 1.0], False, "out.monitor"),
         Device(2, "hdmi", "HDMI", [1.0, 1.0], False, "hdmi.monitor")]
SOURCES = [Device(10, "mic", "Microphone", [1.0], False)]


def make_snapshot(streams):
    return Snapshot(sinks=list(SINKS), sources=list(SOURCES), streams=list(streams),
                    default_sink="out", default_source="mic")


@pytest.fixture
def engine(qapp):
    from smcmixer.engine import Engine

    cfg = cfgmod._normalize(cfgmod.default_config())
    cfg["settings"]["focus_tracking"] = False
    strips = cfg["profiles"][0]["strips"]
    strips[0].update(label="Master", target="master")
    strips[1].update(label="Browser", target="apps", apps=["Helium"])
    strips[2].update(label="Other", target="other")
    strips[3].update(label="Music", target="apps", apps=["Spotify"])
    strips[7].update(label="Mic", target="source", device="mic")
    eng = Engine(cfg)
    eng.audio = FakeAudio()
    eng.sent = []
    eng.midi.send = lambda msg: (eng.sent.append(msg), True)[1]
    eng.midi_connected = True
    eng.save_now = lambda: None  # never write config files from tests
    eng.schedule_save = lambda: None
    return eng
