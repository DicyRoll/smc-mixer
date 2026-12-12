# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Configuration: load/save JSON, defaults, and first-run import from NativMix."""

from __future__ import annotations

import copy
import json
import logging
import sys
from pathlib import Path

from . import osplatform

log = logging.getLogger(__name__)

CONFIG_DIR = osplatform.config_dir()
CONFIG_FILE = CONFIG_DIR / "config.json"
NATIVMIX_DIR = Path.home() / ".config" / "nativmix"

NUM_STRIPS = 8

# Strip target types (value -> human label)
TARGETS = {
    "none": "Unassigned",
    "master": "Default output",
    "sink": "Output device",
    "source": "Input device",
    "apps": "Applications",
    "other": "Other apps",
    "focused": "Focused window",
}

KNOB_FUNCS = {
    "none": "Nothing",
    "balance": "Balance (L/R)",
    "volume": "Volume",
    "output": "Output device",
}

# Binding actions: value -> (label, needs_strip, kind) ; kind: "continuous" or "button"
ACTIONS = {
    "volume": ("Strip volume (fader)", True, "continuous"),
    "knob": ("Strip knob function", True, "continuous"),
    "mute": ("Strip mute toggle", True, "button"),
    "solo": ("Strip solo (mute all other app strips)", True, "button"),
    "assign_latest": ("Assign newest app to strip", True, "button"),
    "cycle_output": ("Strip: next output device", True, "button"),
    "media": ("Media control", False, "button"),
    "default_output_next": ("Next default output device", False, "button"),
    "profile_next": ("Next profile", False, "button"),
    "profile_prev": ("Previous profile", False, "button"),
    "profile": ("Switch to profile #", False, "button"),
    "command": ("Run command", False, "button"),
    "show_window": ("Show/hide window", False, "button"),
    "none": ("Do nothing (keeps its LED off)", False, "button"),
}

# The fader LEDs can only *blink*, via pitch-bend feedback, and that feedback also makes the
# mixer hold the fader until it reaches the sent position, so it is not offered as an
# activity mode (the SELECT button LEDs show activity steadily instead).
FADER_LED_MODES = {
    "off": "Off",
    "pressure": "Mackie level meter (channel pressure, untested)",
}

RECENT_APP_SECONDS = 10  # stopped apps stay selectable this long

MEDIA_ARGS = ["play-pause", "next", "previous", "stop", "play", "pause"]

ENCODER_MODES = {
    "absolute": "Absolute (0-127)",
    "relative_mcu": "Relative: 1..63 up / 65..127 down (Mackie)",
    "relative_twos": "Relative: 1.. up / 127.. down (two's complement)",
    "relative_64": "Relative: 65.. up / 63.. down (offset 64)",
}

TRIGGERS = {
    "press": "On press (value > 0)",
    "any": "On every message (toggle-type buttons)",
}

# Mackie-style LED note numbers, used as a starting guess for the SMC-Mixer.
MCU_LED_MUTE_BASE = 16


def default_settings() -> dict:
    return {
        "curve": 1.0,
        "soft_takeover": False,
        "enforce_volume": True,
        "start_hidden": False,
        "close_to_tray": True,
        "focus_tracking": True,
        "osd": True,
        "level_meters": True,
        "fader_led": "off",
        "ignored_apps": ["EasyEffects"],
    }


def default_strip(i: int) -> dict:
    return {
        "label": f"Strip {i + 1}",
        "target": "none",
        "device": "",
        "apps": [],
        "knob": "balance",
        "volume": 1.0,
        "muted": False,
        "balance": 0.0,
    }


def make_binding(ctype: str, num: int, action: str, strip: int | None = None, ch: int = 0, **kw) -> dict:
    b = {
        "control": {"type": ctype, "ch": ch, "num": num},
        "action": action,
        "strip": strip,
        "arg": "",
        "encoder": "absolute",
        "trigger": "press",
        "led": None,
    }
    b.update(kw)
    return b


def make_led(num: int, ctype: str = "note", ch: int = 0, on: int = 127, off: int = 0) -> dict:
    return {"type": ctype, "ch": ch, "num": num, "on": on, "off": off}


def default_bindings() -> list[dict]:
    b = []
    for i in range(NUM_STRIPS):
        b.append(make_binding("cc", 40 + i, "volume", i))
    for i in range(NUM_STRIPS):
        b.append(make_binding("cc", 30 + i, "knob", i))
    for i in range(NUM_STRIPS):
        b.append(make_binding("cc", 20 + i, "mute", i, led=make_led(MCU_LED_MUTE_BASE + i)))
    b.append(make_binding("cc", 52, "media", arg="play-pause"))
    b.append(make_binding("cc", 53, "media", arg="play-pause"))
    b.append(make_binding("cc", 55, "media", arg="next"))
    b.append(make_binding("cc", 56, "media", arg="previous"))
    return b


# DAW (Mackie-style) mode layout, as used by Mixxx's SMC-Mixer mapping:
#   faders: pitch bend ch1-8 · knobs: CC 16-23 relative · buttons: notes
#   REC 0-7, SOLO 8-15, MUTE 16-23, SELECT 24-31; LEDs answer on the same notes.
#   M = mute, S = solo, R = unused (LED held off), SELECT = assign newest app.
DAW_NOTES = {
    "rewind": 0x5B, "forward": 0x5C, "stop": 0x5D, "play": 0x5E, "record": 0x5F,
    "bank_left": 0x2E, "bank_right": 0x2F,
}


def daw_bindings() -> list[dict]:
    b = []
    for i in range(NUM_STRIPS):
        b.append(make_binding("pb", 0, "volume", i, ch=i))
    for i in range(NUM_STRIPS):
        b.append(make_binding("cc", 16 + i, "knob", i, encoder="relative_mcu"))
    for i in range(NUM_STRIPS):
        b.append(make_binding("note", 16 + i, "mute", i, led=make_led(16 + i)))
    for i in range(NUM_STRIPS):
        b.append(make_binding("note", 8 + i, "solo", i, led=make_led(8 + i)))
    for i in range(NUM_STRIPS):
        b.append(make_binding("note", 0 + i, "none", led=make_led(0 + i)))
    for i in range(NUM_STRIPS):
        b.append(make_binding("note", 24 + i, "assign_latest", i, led=make_led(24 + i)))
    n = DAW_NOTES
    b.append(make_binding("note", n["play"], "media", arg="play-pause", led=make_led(n["play"])))
    b.append(make_binding("note", n["stop"], "media", arg="play-pause", led=make_led(n["stop"])))
    b.append(make_binding("note", n["forward"], "media", arg="next", led=make_led(n["forward"])))
    b.append(make_binding("note", n["rewind"], "media", arg="previous", led=make_led(n["rewind"])))
    b.append(make_binding("note", n["bank_left"], "profile_prev"))
    b.append(make_binding("note", n["bank_right"], "profile_next"))
    return b


def daw_bindings_dark() -> list[dict]:
    """DAW preset with every LED held off (LED messages still go out, with "on" = velocity 0)."""
    b = daw_bindings()
    for x in b:
        if x.get("led"):
            x["led"]["on"] = 0
    return b


# In DAW mode the mixer sends on its "Master" port and takes LED notes on "Private";
# in CC mode everything is on "Private". Bluetooth (single port) is the fallback.
# Patterns match port names case-insensitively, an exact name (midi.port_base) before a substring.
if sys.platform == "win32":
    # Unconfirmed guesses (no Windows hardware test yet). Legacy WinMM names the two USB ports
    # "SMC-Mixer" (Private) and "MIDIIN2 (SMC-Mixer)" / "MIDIOUT2 (SMC-Mixer)" (Master); the newer
    # Windows MIDI Services may use the USB port names, as ALSA does. Bluetooth MIDI isn't in WinMM.
    DAW_PORTS = {"ports": ["SMC-Mixer-Master", "MIDIIN2 (SMC-Mixer)"], "led_port": "SMC-Mixer"}
    CC_PORTS = {"ports": ["SMC-Mixer-Private", "SMC-Mixer"], "led_port": ""}
else:
    DAW_PORTS = {"ports": ["SMC-Mixer-Master", "SMC-Mixer Bluetooth"], "led_port": "SMC-Mixer-Private"}
    CC_PORTS = {"ports": ["SMC-Mixer-Private", "SMC-Mixer Bluetooth"], "led_port": ""}

PRESETS = {
    "daw": ("DAW mode (Mackie: pitch-bend faders, working LEDs)", daw_bindings, DAW_PORTS),
    "daw_dark": ("DAW mode, all LEDs off", daw_bindings_dark, DAW_PORTS),
    "cc": ("Factory CC mode (faders CC 40-47, no LED control)", default_bindings, CC_PORTS),
}


def default_config() -> dict:
    strips = [default_strip(i) for i in range(NUM_STRIPS)]
    return {
        "version": 1,
        "device": copy.deepcopy(PRESETS["daw"][2]),
        "settings": default_settings(),
        "bindings": daw_bindings(),
        "profiles": [{"name": "Default", "strips": strips}],
        "active_profile": 0,
    }


def import_nativmix(cfg: dict) -> bool:
    """Seed strips (labels, apps, devices, volumes) from the active NativMix profile.

    Hardware mappings are not imported: NativMix used CC mode, the app defaults to DAW mode.
    """
    try:
        nm = json.loads((NATIVMIX_DIR / "config.json").read_text())
        prof_id = nm.get("active_profile", "profile-1")
        prof = json.loads((NATIVMIX_DIR / "profiles" / f"{prof_id}.json").read_text())
    except (OSError, ValueError):
        return False

    chans = [c for c in prof.get("channels", []) if c.get("is_midi") and c.get("midi_cc") is not None]
    chans.sort(key=lambda c: c["midi_cc"])
    if not chans:
        return False

    strips = []
    for i, c in enumerate(chans[:NUM_STRIPS]):
        s = default_strip(i)
        apps = [a for a in c.get("app_names", []) if a]
        hw = c.get("hardware_id") or ""
        if c.get("label"):
            s["label"] = c["label"]
        if c.get("mode") == "hardware" and ":" in hw:
            kind, name = hw.split(":", 1)
            s["target"] = "source" if kind == "source" else "sink"
            s["device"] = name
        elif "System Master" in apps:
            s["target"] = "master"
        elif "Other Apps" in apps:
            s["target"] = "other"
            rest = [a for a in apps if a != "Other Apps"]
            if rest:
                s["target"], s["apps"] = "apps", rest
        elif apps:
            s["target"], s["apps"] = "apps", apps
        s["volume"] = float(c.get("volume", 1.0))
        if s["label"] == f"Strip {i + 1}" and s["apps"]:
            s["label"] = s["apps"][0]
        strips.append(s)
    while len(strips) < NUM_STRIPS:
        strips.append(default_strip(len(strips)))

    cfg["profiles"] = [{"name": "Default", "strips": strips}]
    log.info("Imported %d strips from NativMix profile %s", len(chans), prof_id)
    return True


def _normalize(cfg: dict) -> dict:
    base = default_config()
    for key in ("device", "settings"):
        merged = copy.deepcopy(base[key])
        merged.update(cfg.get(key) or {})
        cfg[key] = merged
    cfg.setdefault("bindings", base["bindings"])
    cfg.setdefault("profiles", base["profiles"])
    if not cfg["profiles"]:
        cfg["profiles"] = base["profiles"]
    for p in cfg["profiles"]:
        p.setdefault("name", "Profile")
        strips = p.setdefault("strips", [])
        for i in range(NUM_STRIPS):
            if i >= len(strips):
                strips.append(default_strip(i))
            else:
                full = default_strip(i)
                full.update(strips[i])
                strips[i] = full
        del strips[NUM_STRIPS:]
    for b in cfg["bindings"]:
        full = make_binding("cc", 0, "media")
        full.update(b)
        b.clear()
        b.update(full)
    if cfg["settings"].get("fader_led") not in FADER_LED_MODES:
        cfg["settings"]["fader_led"] = "off"
    ap = cfg.get("active_profile", 0)
    cfg["active_profile"] = ap if isinstance(ap, int) and 0 <= ap < len(cfg["profiles"]) else 0
    return cfg


def load() -> tuple[dict, bool]:
    """Return (config, first_run)."""
    if CONFIG_FILE.exists():
        try:
            return _normalize(json.loads(CONFIG_FILE.read_text())), False
        except (OSError, ValueError) as e:
            log.error("Config unreadable (%s); backing up and starting fresh", e)
            CONFIG_FILE.rename(CONFIG_FILE.with_suffix(".broken.json"))
    cfg = default_config()
    import_nativmix(cfg)
    return _normalize(cfg), True


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.replace(CONFIG_FILE)
