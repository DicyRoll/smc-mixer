# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""MIDI I/O: finds the controller by port-name pattern, auto-reconnects, sends LED feedback."""

from __future__ import annotations

import logging
import re
import threading
from typing import Callable

import mido

log = logging.getLogger(__name__)

CLIENT_NAME = "SMC Mixer Control"
POLL_SECONDS = 2.0
_PORT_NUMBER = re.compile(r"\s+\d+(:\d+)?$")


def port_base(name: str) -> str:
    """Port name without its number and ALSA client prefix.

    ALSA "SMC-Mixer:SMC-Mixer-Private 28:0" -> "SMC-Mixer-Private";
    Windows "MIDIIN2 (SMC-Mixer) 1" -> "MIDIIN2 (SMC-Mixer)".
    """
    return _PORT_NUMBER.sub("", name).split(":", 1)[-1]


def match_port(names: list[str], pattern: str) -> str | None:
    """First port whose base name equals `pattern`, else the first containing it (case-insensitive)."""
    pat = pattern.strip().lower()
    if not pat:
        return None
    exact = next((n for n in names if port_base(n).lower() == pat), None)
    return exact or next((n for n in names if pat in n.lower()), None)


def normalize(msg: mido.Message):
    """Map a mido message to (type, ch, num, value, max) or None for things we ignore."""
    t = msg.type
    if t == "control_change":
        return ("cc", msg.channel, msg.control, msg.value, 127)
    if t == "note_on":
        return ("note", msg.channel, msg.note, msg.velocity, 127)
    if t == "note_off":
        return ("note", msg.channel, msg.note, 0, 127)
    if t == "pitchwheel":
        return ("pb", msg.channel, 0, msg.pitch + 8192, 16383)
    return None


def describe(ev) -> str:
    t, ch, num, val, _ = ev
    if t == "pb":
        return f"Pitch bend  ch{ch + 1:<2}       value {val}"
    name = "CC  " if t == "cc" else "Note"
    return f"{name}  ch{ch + 1:<2} #{num:<3}  value {val}"


def control_label(c: dict) -> str:
    t = c.get("type")
    ch = int(c.get("ch", 0)) + 1
    if t == "pb":
        return f"Pitch bend ch{ch}"
    return f"{'CC' if t == 'cc' else 'Note'} {c.get('num')} ch{ch}"


def led_message(led: dict, on: bool) -> mido.Message:
    value = int(led["on"] if on else led["off"])
    ch = int(led.get("ch", 0))
    if led.get("type") == "cc":
        return mido.Message("control_change", channel=ch, control=int(led["num"]), value=value)
    # Mackie-style: "off" is note_on with velocity 0, not a 0x80 note_off.
    return mido.Message("note_on", channel=ch, note=int(led["num"]), velocity=value)


class MidiIO:
    def __init__(self, on_message: Callable[[mido.Message], None],
                 on_status: Callable[[str, bool], None]):
        self._on_message = on_message
        self._on_status = on_status
        self._patterns: list[str] = []
        self._led_pattern = ""
        self._inport = None
        self._outport = None
        self.port_name: str | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._force = False
        self._thread = threading.Thread(target=self._run, name="midi", daemon=True)

    def start(self, patterns: list[str], led_pattern: str = ""):
        self._patterns = list(patterns)
        self._led_pattern = led_pattern.strip()
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=3)
        self._close()

    def set_patterns(self, patterns: list[str]):
        self._patterns = list(patterns)
        self.reconnect()

    def reconnect(self):
        self._force = True
        self._wake.set()

    @property
    def connected(self) -> bool:
        return self._inport is not None

    def send(self, msg: mido.Message) -> bool:
        with self._lock:
            if self._outport is None:
                return False
            try:
                self._outport.send(msg)
                return True
            except Exception as e:  # rtmidi raises various errors on unplug
                log.debug("MIDI send failed: %s", e)
                return False

    # -- internals ---------------------------------------------------------

    def _find(self) -> str | None:
        names = [n for n in mido.get_input_names() if CLIENT_NAME.lower() not in n.lower()]
        for pat in self._patterns:
            match = match_port(names, pat)
            if match:
                return match
        return None

    def set_led_pattern(self, pattern: str):
        self._led_pattern = pattern.strip()
        self.reconnect()

    def _find_output(self, input_name: str) -> str | None:
        outs = mido.get_output_names()
        if self._led_pattern:
            match = match_port(outs, self._led_pattern)
            if match:
                return match
            # e.g. on Bluetooth there is only one port: fall back to it
        return input_name if input_name in outs else None

    def _open(self, name: str):
        # Note: no client_name here. With mido's rtmidi backend, client_name turns the
        # port into a *virtual* port with that name instead of connecting to the device.
        inport = mido.open_input(name, callback=self._callback)
        outport = None
        try:
            out_name = self._find_output(name)
            if out_name:
                outport = mido.open_output(out_name)
                log.info("MIDI LED output: %s", out_name)
        except Exception as e:
            log.warning("No MIDI output for %s (%s): LEDs disabled", name, e)
        with self._lock:
            self._inport, self._outport, self.port_name = inport, outport, name
        log.info("MIDI connected: %s", name)
        self._on_status(name, True)

    def _close(self):
        with self._lock:
            ports = (self._inport, self._outport)
            self._inport = self._outport = None
            self.port_name = None
        for p in ports:
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass

    def _callback(self, msg):
        try:
            self._on_message(msg)
        except Exception:
            log.exception("MIDI handler failed")

    def _run(self):
        last_status = None
        while not self._stop.is_set():
            try:
                want = self._find()
                if want != self.port_name or self._force:
                    self._force = False
                    if self.port_name:
                        log.info("MIDI port changed/lost: %s", self.port_name)
                    self._close()
                    if want:
                        self._open(want)
                if not want and last_status != "waiting":
                    self._on_status("Waiting for controller…", False)
                last_status = "connected" if want else "waiting"
            except Exception as e:
                log.warning("MIDI error: %s", e)
                self._close()
                self._on_status(f"MIDI error: {e}", False)
                last_status = "error"
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()
