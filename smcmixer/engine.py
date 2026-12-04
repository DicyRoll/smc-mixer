# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Core engine: maps MIDI events to audio actions, tracks strip state, drives LEDs.

Everything here runs on the Qt main thread; worker threads hand data over via
queued signals.
"""

from __future__ import annotations

import copy
import logging
import math
import os
import subprocess
import time
from dataclasses import dataclass, field

import mido
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import config as cfgmod
from .audio import AudioBackend, Device, Snapshot, Stream
from .focus import FocusedWindow, FocusTracker, stream_belongs_to_window
from .media import PlaybackFollower, media_action
from .meter import LevelMeter
from .midi import MidiIO, led_message, normalize

log = logging.getLogger(__name__)

STREAM_TARGETS = ("apps", "other", "focused")
LOCAL_HOLD = 0.6        # seconds during which our own writes win over server echoes
PICKUP_WINDOW = 0.03    # soft-takeover catch distance (fader position units)
AUDIBLE_PEAK = 0.003    # ~ -50 dBFS: counts as "audio activity"
AUDIBLE_HOLD = 0.6      # keep activity on this long after the last audible sample


def level_to_mcu(peak: float) -> int:
    """Peak 0..1 -> Mackie meter level 0..12 (-60..0 dBFS)."""
    if peak <= 0.001:
        return 0
    db = 20 * math.log10(peak)
    return max(0, min(12, round((db + 60) / 5)))


@dataclass
class StripState:
    streams: list[Stream] = field(default_factory=list)
    device: Device | None = None
    volume: float = 1.0
    muted: bool = False
    balance: float = 0.0
    available: bool = False
    active: bool = False
    desc: str = ""
    output: str = ""
    local_ts: float = 0.0
    picked: bool = True
    fader_prev: float | None = None
    knob_acc: int = 0
    known: set[int] = field(default_factory=set)
    level: float = 0.0
    audible: bool = False
    audible_until: float = 0.0


def decode_relative(value: int, mode: str) -> int:
    if mode == "relative_mcu":
        if 1 <= value <= 63:
            return value
        if value >= 65:
            return -(value - 64)
        return 0
    if mode == "relative_twos":
        return value if value < 64 else value - 128
    if mode == "relative_64":
        return value - 64
    return 0


def balance_from(volumes: list[float]) -> float:
    if len(volumes) != 2:
        return 0.0
    left, right = volumes
    if max(left, right) <= 0.0001:
        return 0.0
    if right >= left:
        return 1.0 - left / right
    return right / left - 1.0


class Engine(QObject):
    snapshot_updated = pyqtSignal()
    strip_updated = pyqtSignal(int)
    midi_status = pyqtSignal(str, bool)
    audio_status = pyqtSignal(str, bool)
    midi_event = pyqtSignal(object)
    profiles_changed = pyqtSignal()
    config_changed = pyqtSignal()
    toggle_window_requested = pyqtSignal()
    message = pyqtSignal(str)
    levels_updated = pyqtSignal()

    _levels_in = pyqtSignal(object)
    _midi_in = pyqtSignal(object)
    _snap_in = pyqtSignal(object)
    _midi_status_in = pyqtSignal(str, bool)
    _audio_status_in = pyqtSignal(str, bool)
    _playing_in = pyqtSignal(bool)

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.snap = Snapshot()
        self.state = [StripState() for _ in range(cfgmod.NUM_STRIPS)]
        self._load_strip_state()
        self.playing = False
        self.midi_connected = False
        self.midi_port = ""
        self.focus_last: FocusedWindow | None = None
        self.focus_audio: FocusedWindow | None = None
        self._suppress_enforce = True  # don't stomp on existing streams at startup
        self._learn_cb = None
        self._index: dict[tuple, list[dict]] = {}
        self._led_sent: dict[tuple, bool] = {}
        self.soloed: set[int] = set()
        # recently seen apps, by lower-case name: (stream, last_seen, first_seen)
        self.recent: dict[str, tuple[Stream, float, float]] = {}
        self._first_seen: dict[int, float] = {}
        # pitch-bend channel -> last hardware fader value; persisted, because the mixer only
        # reports a fader when it moves and the fader LED can only be cleared with this value
        self._fader_raw: dict[int, int] = {int(k): int(v) for k, v in
                                           (cfg["device"].get("fader_positions") or {}).items()}
        self._pb_strip: dict[int, int] = {}
        self._fader_led_on: dict[int, bool] = {}

        self._save_timer = QTimer(self, singleShot=True, interval=800)
        self._save_timer.timeout.connect(self.save_now)
        self._led_timer = QTimer(self, singleShot=True, interval=80)
        self._led_timer.timeout.connect(lambda: self.sync_leds(force=True))

        self._midi_in.connect(self._handle_midi)
        self._snap_in.connect(self._on_snapshot)
        self._midi_status_in.connect(self._on_midi_status)
        self._audio_status_in.connect(self.audio_status)
        self._playing_in.connect(self._on_playing)
        self._levels_in.connect(self._on_levels)

        self.midi = MidiIO(self._midi_in.emit, self._midi_status_in.emit)
        self.audio = AudioBackend(self._snap_in.emit, self._audio_status_in.emit)
        self.playback = PlaybackFollower(self._playing_in.emit)
        self.focus = FocusTracker(self)
        self.focus.changed.connect(self._on_focus)
        self.meter = LevelMeter(self._levels_in.emit)
        self.rebuild_index()

    # ------------------------------------------------------------------ setup

    def _load_strip_state(self):
        for st, s in zip(self.state, self.strips, strict=True):
            st.volume = float(s.get("volume", 1.0))
            st.muted = bool(s.get("muted", False))
            st.balance = float(s.get("balance", 0.0))
            st.picked = False

    def start(self):
        self.audio.start()
        self.midi.start(self.cfg["device"]["ports"], self.cfg["device"].get("led_port", ""))
        self.playback.start()
        self.meter.start()
        self.meter.set_enabled(bool(self.settings.get("level_meters", True)))
        if self.settings.get("focus_tracking", True):
            self.focus.start()

    def shutdown(self):
        if self.soloed:  # never leave apps muted by a solo behind
            self.soloed.clear()
            self._apply_solo()
        for b in self.cfg["bindings"]:
            if b.get("led"):
                self.midi.send(led_message(b["led"], False))
        for i in range(cfgmod.NUM_STRIPS):
            if self._fader_led_on.get(i):
                self.send_fader_led(i, False, self.settings.get("fader_led", "off"))
        self.save_now()
        self.meter.stop()
        self.focus.stop()
        self.playback.stop()
        self.midi.stop()
        self.audio.stop()

    @property
    def settings(self) -> dict:
        return self.cfg["settings"]

    @property
    def profile(self) -> dict:
        return self.cfg["profiles"][self.cfg["active_profile"]]

    @property
    def strips(self) -> list[dict]:
        return self.profile["strips"]

    def schedule_save(self):
        self._save_timer.start()

    def save_now(self):
        self._save_timer.stop()
        try:
            cfgmod.save(self.cfg)
        except OSError as e:
            log.error("Saving config failed: %s", e)

    def rebuild_index(self):
        idx: dict[tuple, list[dict]] = {}
        for b in self.cfg["bindings"]:
            c = b["control"]
            key = (c["type"], int(c.get("ch", 0)), 0 if c["type"] == "pb" else int(c.get("num", 0)))
            idx.setdefault(key, []).append(b)
        self._index = idx
        self._pb_strip = {int(b["control"].get("ch", 0)): b["strip"] for b in self.cfg["bindings"]
                          if b["action"] == "volume" and b["control"]["type"] == "pb" and b.get("strip") is not None}

    # --------------------------------------------------------------- status

    def _on_midi_status(self, text: str, ok: bool):
        self.midi_connected = ok
        self.midi_port = text if ok else ""
        self._led_sent.clear()
        if ok:
            # Never send fader positions here: a freshly powered mixer's faders rarely sit exactly at
            # the saved values, and any mismatch makes it blink that fader's LED and hold the fader.
            QTimer.singleShot(300, lambda: self.sync_leds(force=True))
        self.midi_status.emit(text, ok)

    def _on_playing(self, playing: bool):
        self.playing = playing
        self.sync_leds()

    def _on_focus(self, win: FocusedWindow):
        if win.pid == os.getpid():
            return
        self.focus_last = win
        self._resolve()

    # ------------------------------------------------------------ snapshot

    def _on_snapshot(self, snap: Snapshot):
        self.snap = snap
        now = time.monotonic()
        for x in snap.streams:
            first = self._first_seen.setdefault(x.index, now)
            self.recent[x.name.lower()] = (x, now, first)
        live = {x.index for x in snap.streams}
        for key, (x, seen, _first) in list(self.recent.items()):
            if x.index not in live and now - seen > cfgmod.RECENT_APP_SECONDS:
                del self.recent[key]
        keep = {x.index for x, _, _ in self.recent.values()}
        self._first_seen = {k: v for k, v in self._first_seen.items() if k in keep}
        self._resolve()

    def recent_streams(self) -> list[tuple[Stream, float, bool]]:
        """Playing apps plus apps that stopped in the last few seconds: (stream, age, live)."""
        now = time.monotonic()
        live = {x.index for x in self.snap.streams}
        rows = [(x, now - seen, x.index in live, first) for x, seen, first in self.recent.values()
                if x.index in live or now - seen <= cfgmod.RECENT_APP_SECONDS]
        rows.sort(key=lambda r: (not r[2], -r[3]))
        return [(x, age, is_live) for x, age, is_live, _ in rows]

    def ignored(self) -> set[str]:
        return {a.lower() for a in self.settings.get("ignored_apps", [])}

    def app_sets(self) -> list[set[str]]:
        return [{a.lower() for a in s["apps"]} if s["target"] == "apps" else set() for s in self.strips]

    def strip_for_stream(self, stream: Stream) -> int | None:
        for i, names in enumerate(self.app_sets()):
            if names and stream.matches(names):
                return i
        return None

    def _focused_streams(self) -> list[Stream]:
        if self.focus_last:
            mine = [s for s in self.snap.streams if stream_belongs_to_window(s, self.focus_last)]
            if mine:
                self.focus_audio = self.focus_last
                return mine
        if self.focus_audio:
            return [s for s in self.snap.streams if stream_belongs_to_window(s, self.focus_audio)]
        return []

    def _resolve(self):
        snap, now = self.snap, time.monotonic()
        sets = self.app_sets()
        claimed = {st.index for st in snap.streams for names in sets if names and st.matches(names)}
        ignored = self.ignored()
        focused = self._focused_streams()
        enforce = self.settings.get("enforce_volume", True) and not self._suppress_enforce
        sink_desc = {d.index: d.description for d in snap.sinks}

        for i, s in enumerate(self.strips):
            st = self.state[i]
            t = s["target"]
            recent = now - st.local_ts < LOCAL_HOLD
            st.streams, st.device = [], None
            if t in STREAM_TARGETS:
                if t == "apps":
                    streams = [x for x in snap.streams if x.matches(sets[i])]
                elif t == "other":
                    streams = [x for x in snap.streams if x.index not in claimed and not x.matches(ignored)]
                else:
                    streams = focused
                st.streams = streams
                idxs = {x.index for x in streams}
                new = (idxs - st.known) if t != "focused" else set()
                if self._suppress_enforce:
                    new = set()
                solo_muted = self.solo_muted(i)
                if new and (enforce or solo_muted):
                    for x in streams:
                        if x.index in new:
                            if enforce:
                                self.audio.set_stream_volume(x.index, st.volume, st.balance)
                            self.audio.set_stream_mute(x.index, self.effective_mute(i))
                st.known = idxs
                ref = [x for x in streams if x.index not in new] if enforce else streams
                if ref and not recent:
                    muted = None if solo_muted else all(x.muted for x in ref)
                    self._observe(i, ref[0].volume, muted, balance_from(ref[0].volumes))
                st.available = bool(streams)
                st.active = any(not x.corked for x in streams)
                names = list(dict.fromkeys(x.name for x in streams))
                if t == "focused":
                    who = (self.focus_audio.resource_class if self.focus_audio else "") or "—"
                    st.desc = ", ".join(names) if names else f"(no audio: {who})"
                else:
                    st.desc = ", ".join(names) if names else "(nothing playing)"
                st.output = sink_desc.get(streams[0].sink, "") if streams else ""
            elif t in ("master", "sink", "source"):
                if t == "master":
                    dev = snap.sink(snap.default_sink)
                elif t == "sink":
                    dev = snap.sink(s["device"])
                else:
                    dev = snap.source(s["device"])
                st.device = dev
                if dev and not recent:
                    self._observe(i, dev.volume, dev.muted, balance_from(dev.volumes))
                st.available = dev is not None
                st.active = dev is not None and not dev.muted
                st.desc = dev.description if dev else f"(missing) {s['device']}"
                st.output = dev.description if dev and t != "source" else ""
            else:
                st.available = st.active = False
                st.desc, st.output = "", ""
        self._suppress_enforce = False
        self._update_meter_targets()
        self.snapshot_updated.emit()
        self.sync_leds()

    def _observe(self, i: int, vol: float, muted: bool | None, balance: float):
        s, st = self.strips[i], self.state[i]
        if muted is None:  # stream mute is owned by an active solo; keep the user's own mute
            muted = st.muted
        if abs(vol - st.volume) > 0.02:
            st.picked = False
        changed = (abs(vol - s["volume"]) > 0.001 or muted != s["muted"] or abs(balance - s["balance"]) > 0.01)
        st.volume, st.muted, st.balance = vol, muted, balance
        if changed:
            s["volume"], s["muted"], s["balance"] = round(vol, 4), muted, round(balance, 3)
            self.schedule_save()

    # ---------------------------------------------------------- strip ops

    def _device_kind(self, i: int) -> str:
        return "source" if self.strips[i]["target"] == "source" else "sink"

    def _apply(self, i: int, volume=True, mute=False):
        st = self.state[i]
        t = self.strips[i]["target"]
        if t in STREAM_TARGETS:
            for x in st.streams:
                if volume:
                    self.audio.set_stream_volume(x.index, st.volume, st.balance)
                if mute:
                    self.audio.set_stream_mute(x.index, self.effective_mute(i))
        elif st.device is not None:
            if volume:
                self.audio.set_device_volume(self._device_kind(i), st.device.name, st.volume, st.balance)
            if mute:
                self.audio.set_device_mute(self._device_kind(i), st.device.name, st.muted)

    def _touch(self, i: int):
        s, st = self.strips[i], self.state[i]
        st.local_ts = time.monotonic()
        s["volume"], s["muted"], s["balance"] = round(st.volume, 4), st.muted, round(st.balance, 3)
        self.strip_updated.emit(i)
        self.schedule_save()

    def curve(self) -> float:
        return max(0.2, float(self.settings.get("curve", 1.0)))

    def pos_to_volume(self, pos: float) -> float:
        return max(0.0, min(1.0, pos)) ** self.curve()

    def volume_to_pos(self, vol: float) -> float:
        return max(0.0, min(1.0, vol)) ** (1.0 / self.curve())

    def set_strip_volume(self, i: int, vol: float):
        st = self.state[i]
        st.volume = max(0.0, min(1.0, vol))
        st.picked = True
        self._apply(i, volume=True)
        self._touch(i)

    def set_strip_balance(self, i: int, bal: float):
        st = self.state[i]
        st.balance = max(-1.0, min(1.0, bal))
        self._apply(i, volume=True)
        self._touch(i)

    def set_strip_mute(self, i: int, muted: bool):
        st = self.state[i]
        st.muted = muted
        self._apply(i, volume=False, mute=True)
        self._touch(i)
        self.sync_leds()

    def toggle_mute(self, i: int):
        self.set_strip_mute(i, not self.state[i].muted)

    # Solo: while any app strip is soloed, every other app strip is muted
    # (master, output-device and input strips are never affected).
    def solo_eligible(self, i: int) -> bool:
        return self.strips[i]["target"] in STREAM_TARGETS

    def solo_muted(self, i: int) -> bool:
        return bool(self.soloed) and i not in self.soloed and self.solo_eligible(i)

    def effective_mute(self, i: int) -> bool:
        return self.state[i].muted or self.solo_muted(i)

    def toggle_solo(self, i: int):
        if not self.solo_eligible(i):
            self.message.emit("Solo only works on app strips")
            return
        self.soloed ^= {i}
        self._apply_solo()
        names = ", ".join(self.strips[j]["label"] for j in sorted(self.soloed))
        self.message.emit(f"Solo: {names}" if names else "Solo off")

    def _apply_solo(self):
        for j in range(cfgmod.NUM_STRIPS):
            if self.solo_eligible(j):
                self._apply(j, volume=False, mute=True)
                self.strip_updated.emit(j)
        self.sync_leds()

    def current_output(self, i: int) -> str:
        t, st = self.strips[i]["target"], self.state[i]
        if t == "master":
            return self.snap.default_sink
        if t in STREAM_TARGETS and st.streams:
            d = self.snap.sink_by_index(st.streams[0].sink)
            return d.name if d else ""
        return ""

    def set_strip_output(self, i: int, sink_name: str):
        t, st = self.strips[i]["target"], self.state[i]
        if t == "master":
            self.audio.set_default("sink", sink_name)
        elif t in STREAM_TARGETS:
            for x in st.streams:
                self.audio.move_stream(x.index, sink_name)
        else:
            return
        d = self.snap.sink(sink_name)
        self.message.emit(f"{self.strips[i]['label']} → {d.description if d else sink_name}")

    def _next_sink(self, current: str, step: int) -> str | None:
        sinks = [d.name for d in self.snap.sinks]
        if not sinks:
            return None
        pos = sinks.index(current) if current in sinks else -1
        return sinks[(pos + step) % len(sinks)]

    def cycle_output(self, i: int, step: int = 1):
        nxt = self._next_sink(self.current_output(i), step)
        if nxt:
            self.set_strip_output(i, nxt)

    def default_output_next(self, step: int = 1):
        nxt = self._next_sink(self.snap.default_sink, step)
        if nxt:
            self.audio.set_default("sink", nxt)
            d = self.snap.sink(nxt)
            self.message.emit(f"Default output → {d.description if d else nxt}")

    def assign_app(self, app_name: str, strip: int | None):
        """Move an application (by name) to a strip, or unassign with strip=None."""
        low = app_name.lower()
        for s in self.strips:
            if s["target"] == "apps":
                s["apps"] = [a for a in s["apps"] if a.lower() != low]
        if strip is not None:
            s = self.strips[strip]
            if s["target"] != "apps":
                s["target"], s["apps"], s["device"] = "apps", [], ""
            s["apps"].append(app_name)
            if s["label"].startswith("Strip ") or not s["label"]:
                s["label"] = app_name
        self.strip_config_changed()

    def assign_latest(self, i: int):
        if self.strips[i]["target"] not in ("apps", "none"):
            # Never turn an output/input/"other"/"focused" strip into an app strip by accident.
            self.message.emit(f"{self.strips[i]['label']}: SELECT assigns apps only on app or empty strips")
            return
        names = self.app_sets()[i]
        ignored = self.ignored()
        cands = [(first, x) for x, _seen, first in self.recent.values()
                 if not x.matches(names) and not x.matches(ignored)]
        if not cands:
            self.message.emit(f"No app played in the last {cfgmod.RECENT_APP_SECONDS} s")
            return
        best = max(cands, key=lambda c: c[0])[1]  # most recently started (may have stopped already)
        self.assign_app(best.name, i)
        self.message.emit(f"{best.name} assigned to strip {i + 1}")

    def move_stream(self, index: int, sink_name: str):
        self.audio.move_stream(index, sink_name)

    def update_strip(self, i: int, values: dict):
        self.strips[i].update(values)
        self.strip_config_changed()

    def strip_config_changed(self):
        self._suppress_enforce = True
        for st in self.state:
            st.known = set()
            st.local_ts = 0.0
        self.schedule_save()
        self.config_changed.emit()
        self._resolve()

    # ----------------------------------------------------------- profiles

    def switch_profile(self, n: int):
        n %= len(self.cfg["profiles"])
        if n == self.cfg["active_profile"]:
            return
        if self.soloed:
            self.soloed.clear()
            self._apply_solo()
        self.cfg["active_profile"] = n
        self.state = [StripState() for _ in range(cfgmod.NUM_STRIPS)]
        self._load_strip_state()
        self.message.emit(f"Profile: {self.profile['name']}")
        self.profiles_changed.emit()
        self.strip_config_changed()

    def add_profile(self, name: str, copy_current: bool = True):
        strips = (copy.deepcopy(self.strips) if copy_current
                  else [cfgmod.default_strip(i) for i in range(cfgmod.NUM_STRIPS)])
        self.cfg["profiles"].append({"name": name, "strips": strips})
        self.schedule_save()
        self.switch_profile(len(self.cfg["profiles"]) - 1)

    def rename_profile(self, name: str):
        self.profile["name"] = name
        self.schedule_save()
        self.profiles_changed.emit()

    def delete_profile(self):
        if len(self.cfg["profiles"]) <= 1:
            return
        del self.cfg["profiles"][self.cfg["active_profile"]]
        self.cfg["active_profile"] = -1
        self.switch_profile(0)

    # ---------------------------------------------------------- bindings

    def set_bindings(self, bindings: list[dict]):
        for b in self.cfg["bindings"]:
            if b.get("led"):
                self.midi.send(led_message(b["led"], False))
        self.cfg["bindings"] = bindings
        self.rebuild_index()
        self._led_sent.clear()
        self.sync_leds(force=True)
        self.schedule_save()
        self.config_changed.emit()

    def set_ports(self, ports: list[str]):
        self.cfg["device"]["ports"] = ports
        self.midi.set_patterns(ports)
        self.schedule_save()

    def set_led_port(self, pattern: str):
        self.cfg["device"]["led_port"] = pattern
        self.midi.set_led_pattern(pattern)
        self.schedule_save()

    def update_settings(self, values: dict):
        old_focus = self.settings.get("focus_tracking", True)
        old_led = self.settings.get("fader_led", "off")
        self.settings.update(values)
        if "level_meters" in values:
            self.meter.set_enabled(bool(values["level_meters"]))
            self._update_meter_targets()
        if self.settings.get("fader_led", "off") != old_led:
            for i in range(cfgmod.NUM_STRIPS):
                self.send_fader_led(i, False, old_led)
            self._fader_led_on.clear()
        if self.settings.get("focus_tracking", True) and not old_focus and not self.focus.active:
            self.focus.start()
        elif not self.settings.get("focus_tracking", True) and old_focus:
            self.focus.stop()
        self.schedule_save()
        self._resolve()

    def start_learn(self, callback):
        self._learn_cb = callback

    def cancel_learn(self):
        self._learn_cb = None

    # --------------------------------------------------------------- MIDI

    def _handle_midi(self, msg):
        ev = normalize(msg)
        if ev is None:
            return
        self.midi_event.emit(ev)
        t, ch, num, val, mx = ev
        if t == "pb":
            self._fader_raw[ch] = val
            self.cfg["device"].setdefault("fader_positions", {})[str(ch)] = val
            self.schedule_save()
            self._echo_fader(ch, val)
        if self._learn_cb is not None:
            if t == "note" and val == 0:
                return
            cb, self._learn_cb = self._learn_cb, None
            cb(ev)
            return
        for b in self._index.get((t, ch, num), ()):
            try:
                self._dispatch(b, ev)
            except Exception:
                log.exception("Action %s failed", b.get("action"))

    def _dispatch(self, b: dict, ev):
        _, _, _, val, mx = ev
        action = b["action"]
        i = b.get("strip")
        needs_strip = cfgmod.ACTIONS.get(action, ("", False, ""))[1]
        if needs_strip and (i is None or not 0 <= i < cfgmod.NUM_STRIPS):
            return

        if action == "volume":
            self._fader(i, val / mx)
            return
        if action == "knob":
            self._knob(i, b, val, mx)
            return

        if b.get("trigger", "press") == "press" and val == 0:
            return
        arg = (b.get("arg") or "").strip()
        if action == "mute":
            self.toggle_mute(i)
        elif action == "solo":
            self.toggle_solo(i)
        elif action == "none":
            pass
        elif action == "assign_latest":
            self.assign_latest(i)
        elif action == "cycle_output":
            self.cycle_output(i)
        elif action == "media":
            media_action(arg or "play-pause")
        elif action == "default_output_next":
            self.default_output_next()
        elif action == "profile_next":
            self.switch_profile(self.cfg["active_profile"] + 1)
        elif action == "profile_prev":
            self.switch_profile(self.cfg["active_profile"] - 1)
        elif action == "profile":
            try:
                self.switch_profile(int(arg) - 1)
            except ValueError:
                pass
        elif action == "command" and arg:
            subprocess.Popen(arg, shell=True, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action == "show_window":
            self.toggle_window_requested.emit()
        # The SMC-Mixer may toggle its own LED on press; re-assert ours shortly after.
        self._led_timer.start()

    def _fader(self, i: int, pos: float):
        st = self.state[i]
        if self.settings.get("soft_takeover") and not st.picked:
            cur = self.volume_to_pos(st.volume)
            prev = st.fader_prev
            crossed = prev is not None and (prev - cur) * (pos - cur) <= 0
            st.fader_prev = pos
            if abs(pos - cur) <= PICKUP_WINDOW or crossed:
                st.picked = True
            else:
                self.strip_updated.emit(i)
                return
        st.fader_prev = pos
        self.set_strip_volume(i, self.pos_to_volume(pos))

    def _knob(self, i: int, b: dict, val: int, mx: int):
        func = self.strips[i].get("knob", "none")
        st = self.state[i]
        mode = b.get("encoder", "absolute")
        rel = None if mode == "absolute" else decode_relative(val, mode)
        x = val / mx
        if func == "balance":
            if rel is None:
                bal = x * 2 - 1
                bal = 0.0 if abs(bal) < 0.05 else bal
            else:
                bal = st.balance + rel * 0.02
            self.set_strip_balance(i, bal)
        elif func == "volume":
            vol = self.pos_to_volume(x) if rel is None else st.volume + rel * 0.01
            self.set_strip_volume(i, vol)
        elif func == "output":
            sinks = self.snap.sinks
            if not sinks:
                return
            if rel is None:
                target = sinks[min(int(x * len(sinks)), len(sinks) - 1)].name
                if target != self.current_output(i):
                    self.set_strip_output(i, target)
            else:
                st.knob_acc += rel
                if abs(st.knob_acc) >= 2:
                    self.cycle_output(i, 1 if st.knob_acc > 0 else -1)
                    st.knob_acc = 0

    # --------------------------------------------------------------- LEDs

    def led_state(self, b: dict) -> bool:
        a, i = b["action"], b.get("strip")
        if i is not None and 0 <= i < cfgmod.NUM_STRIPS:
            st = self.state[i]
            if a == "mute":
                return st.muted
            if a == "solo":
                return i in self.soloed
            if a == "assign_latest":
                return st.audible if self.settings.get("level_meters", True) else st.active
            if a in ("volume", "knob", "cycle_output"):
                return st.active
        if a == "media":
            return self.playing
        if a == "profile":
            try:
                return int(b.get("arg") or 0) - 1 == self.cfg["active_profile"]
            except ValueError:
                return False
        return False

    def sync_leds(self, force: bool = False):
        if not self.midi_connected:
            return
        for b in self.cfg["bindings"]:
            led = b.get("led")
            if not led:
                continue
            key = (led.get("type"), int(led.get("ch", 0)), int(led.get("num", 0)))
            want = self.led_state(b)
            if force or self._led_sent.get(key) != want:
                if self.midi.send(led_message(led, want)):
                    self._led_sent[key] = want

    def send_raw_led(self, led: dict, on: bool) -> bool:
        return self.midi.send(led_message(led, on))

    # ------------------------------------------------------ levels / meters

    def _update_meter_targets(self):
        if not self.settings.get("level_meters", True):
            self.meter.set_targets([])
            return
        monitors = {d.index: d.monitor for d in self.snap.sinks}
        targets = []
        for i, (s, st) in enumerate(zip(self.strips, self.state, strict=True)):
            if s["target"] in STREAM_TARGETS:
                for x in st.streams:
                    if monitors.get(x.sink):
                        targets.append(((i, x.index), monitors[x.sink], x.index))
            elif st.device is not None:
                source = st.device.name if s["target"] == "source" else st.device.monitor
                if source:
                    targets.append(((i, "dev"), source, None))
        self.meter.set_targets(targets)

    def _on_levels(self, levels: dict):
        now = time.monotonic()
        per = [0.0] * cfgmod.NUM_STRIPS
        for (i, _key), v in levels.items():
            if 0 <= i < cfgmod.NUM_STRIPS:
                per[i] = max(per[i], v)
        for i, st in enumerate(self.state):
            st.level = per[i]
            if per[i] > AUDIBLE_PEAK:
                st.audible_until = now + AUDIBLE_HOLD
            st.audible = now < st.audible_until
        self.levels_updated.emit()
        self.sync_leds()
        self._drive_fader_leds()

    def fader_channel(self, i: int) -> int | None:
        for b in self.cfg["bindings"]:
            if b["action"] == "volume" and b.get("strip") == i and b["control"]["type"] == "pb":
                return int(b["control"].get("ch", 0))
        return None

    def send_fader_led(self, i: int, on: bool, mode: str, level: int = 12) -> bool:
        """Experimental: drive the LED above fader i. Returns False if not sendable."""
        if mode == "pressure":
            return self.midi.send(mido.Message("aftertouch", channel=0, value=(i << 4) | (level if on else 0)))
        if mode == "pitchbend":
            ch = self.fader_channel(i)
            if ch is None:
                return False
            raw = self._fader_raw.get(ch)
            if raw is None:
                raw = round(self.volume_to_pos(self.state[i].volume) * 16383)
            # Mixxx: the LED blinks while the software position differs from the fader.
            value = (0 if raw > 8192 else 16383) if on else raw
            return self.midi.send(mido.Message("pitchwheel", channel=ch, pitch=value - 8192))
        return False

    def _echo_fader(self, ch: int, val: int):
        """Pitch-bend LED mode: the mixer blinks a fader's LED while the last value it received
        differs from the physical fader, so echo moves back while that LED should be off."""
        if self.settings.get("fader_led", "off") != "pitchbend" or self._learn_cb is not None:
            return
        i = self._pb_strip.get(ch)
        if i is not None and not self._fader_led_on.get(i, False):
            self.midi.send(mido.Message("pitchwheel", channel=ch, pitch=val - 8192))

    def release_faders(self):
        """Send each fader its own last known position: clears a pitch-bend LED blink / fader hold
        left over from a Device-tab test. Manual only (see _on_midi_status)."""
        for ch, val in self._fader_raw.items():
            self.midi.send(mido.Message("pitchwheel", channel=ch, pitch=val - 8192))
        self._fader_led_on.clear()

    def fader_position_known(self, i: int) -> bool:
        ch = self.fader_channel(i)
        return ch is not None and ch in self._fader_raw

    def _drive_fader_leds(self):
        mode = self.settings.get("fader_led", "off")
        if mode == "off" or not self.midi_connected:
            return
        for i, st in enumerate(self.state):
            if mode == "pressure":
                self.send_fader_led(i, st.audible, mode, level_to_mcu(st.level))
            elif self._fader_led_on.get(i) != st.audible:
                if self._fader_led_on.get(i) is None and not st.audible:
                    self._fader_led_on[i] = False  # LEDs start off; don't send a guessed position
                elif self.send_fader_led(i, st.audible, mode):
                    self._fader_led_on[i] = st.audible
