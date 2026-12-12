# SMC Mixer Control

> [!WARNING]
> **This program was entirely vibe coded**, and may contain bugs or break in unexpected ways.
> It changes your system's audio volumes, mutes and devices. Use it at your own discretion
> and risk: it comes with no warranty (see [License](#license)).

All-in-one Linux (PipeWire/PulseAudio) control app for the **M-Vave SMC-Mixer** MIDI
controller: per-application volume, mute and solo with button LEDs, knobs, level meters,
media keys, output routing and profiles, with a Qt GUI and tray icon. A
[Windows version](#windows-preview) is in preview.

## Install

**Arch / CachyOS (AUR):**

    paru -S smc-mixer        # or yay -S smc-mixer

**Arch package from a local checkout** (no release needed; run in a terminal, it asks for sudo):

    packaging/arch/build-local.sh -si

**From source:**

    git clone https://github.com/DicyRoll/smc-mixer && cd smc-mixer
    ./smc-mixer            # or: ./install.sh to add it to the app menu

**Windows 10 / 11 (preview):** download `SMC-Mixer-Setup-X.Y.Z.exe` from the
[releases](https://github.com/DicyRoll/smc-mixer/releases) and run it (no administrator rights
needed; see [Windows](#windows-preview)).

## Run

    smc-mixer              # (./smc-mixer from a checkout)
    smc-mixer --hidden     # start in the tray
    smc-mixer --debug      # verbose log

Requires Python ≥ 3.10 with PipeWire (or PulseAudio) and, as Arch / CachyOS package names,
`python-pyqt6 python-mido python-rtmidi python-pulsectl playerctl` (`python-pulsectl` is in the
CachyOS repositories; on plain Arch it comes from the AUR). Focused-window tracking
needs KDE Plasma 6; everything else works on any desktop. *Settings → Start automatically when
I log in* adds an autostart entry.

On first start the strips of an existing NativMix profile (labels, apps, input devices) are
imported if one is found. Stop and disable NativMix afterwards: it re-applies its own volumes to
the same apps, so faders would appear to move here while the app volume snaps back. The app shows
a warning banner while NativMix is running. When running from a checkout (not the package), note
that uninstalling NativMix with `pacman -Rs` also removes the Python packages above (they were its
dependencies too); reinstall them explicitly, e.g. on CachyOS
`sudo pacman -S --needed python-pyqt6 python-mido python-rtmidi python-pulsectl`. The `smc-mixer`
package declares them as dependencies, so this can't happen to it.

## Windows (preview)

The Windows build has the same features, on top of Windows' own audio APIs. It has not been
tested with the hardware yet: please report what works and what doesn't.

- **Install:** `SMC-Mixer-Setup-X.Y.Z.exe` installs for the current user into
  `%LOCALAPPDATA%\Programs\SMC Mixer Control`, with a Start-menu entry and an optional
  "Start at login" (the same setting as *Settings → Start automatically when I log in*).
  Upgrading closes the running app first. The installer isn't code-signed, so SmartScreen may
  warn: *More info → Run anyway*. `SMC-Mixer-X.Y.Z-win64.zip` is the same app without installer.
- **Config:** `%APPDATA%\smc-mixer\config.json`; log: `%LOCALAPPDATA%\smc-mixer\smc-mixer.log`
  (shown in the Settings tab). Uninstalling keeps both.
- **MIDI:** USB only (Windows doesn't expose Bluetooth MIDI to this kind of app), and only one
  program can open the mixer's ports at a time, so close DAWs or other MIDI tools first. The
  port names in the presets are a guess until confirmed: if the mixer isn't found, copy a name
  from *Device → Connection → Available inputs* into *Port name match* (and pick the
  *LED output port*).
- **Per-app output** (Apps tab, knob/button output switching) uses the same undocumented
  Windows interface as Windows' own volume mixer and EarTrumpet; it applies to every stream of
  that app and Windows remembers it. Choosing the default output gives the choice back to Windows.
- **Microphone meters** keep the microphone open while a strip shows its level, so Windows 11
  shows its microphone-in-use indicator for this app; turn off *Measure audio levels* to avoid it.
- **Media buttons and the play LED** use Windows' media sessions (the media overlay's players);
  without a session the buttons send media keys.
- **Focused window** strips follow the foreground window's app (no KDE needed).

Build it yourself on Windows (Python 3.12 and [Inno Setup 6](https://jrsoftware.org/isinfo.php)):
`powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1` → `packaging\windows\out\`.
From a checkout, `pip install -r requirements.txt` then `python smc-mixer` also works.

## Features

| | |
|---|---|
| **Strips (8)** | Each controls: the default output, a specific output, an input (mic), a list of apps, "other apps" (everything unassigned), or the **focused window's** app (KDE). |
| **Faders** | Volume with a configurable curve; optional soft takeover for the non-motorized faders. CC or pitch bend (DAW mode, fine resolution). |
| **Knobs** | Per strip: L/R balance, volume, or output device. Absolute or relative encoders. In the GUI: drag up/down (Shift = fine), double-click to reset, live value tooltip. |
| **Solo** | Mutes every other app strip; master and input strips are never affected. Apps that start during a solo are muted too; leaving solo (or quitting) restores them. |
| **Buttons** | Mute, solo, assign newest app to strip, cycle a strip's output, media play/next/prev, next default output, profiles, run any shell command, show/hide window, or nothing. |
| **LEDs** | Mute / solo / playing / audio-activity state mirrored on the buttons. *Device → LED finder* sweeps note numbers to find LEDs. |
| **Level meters** | Per-strip peak meters in the GUI for apps, outputs and inputs (mics are measured after their input volume, so 0 % reads as silence); audio activity lights the SELECT button LEDs (steady). The LEDs above the faders can only blink and also hold the fader (the mixer's soft-takeover indicator), so they are not used; a Mackie-meter mode is available but untested. |
| **Apps tab** | Everything playing **and anything that played in the last 10 s**, so short sounds such as notifications can be caught. Bind to a strip or move to another output. |
| **Controls tab** | Mapping table with MIDI learn, presets, and a live MIDI monitor showing what each control is mapped to. |
| **Profiles** | Separate strip layouts, switchable from the GUI, tray, or the bank buttons. |

Config: `~/.config/smc-mixer/config.json` (saved automatically; Windows: `%APPDATA%\smc-mixer\config.json`).

## Mixer modes

The app defaults to the mixer's **DAW mode** (toggle with Shift + `>`), the only mode in which
the button LEDs can be driven from the computer:

| | DAW mode (default preset) | CC mode |
|---|---|---|
| Faders | pitch bend ch1–8 (fine resolution) | CC 40–47 |
| Knobs | CC 16–23, relative | CC 30–37 (guess) |
| Buttons | notes: REC 0–7, SOLO 8–15, MUTE 16–23, SELECT 24–31 | CCs |
| Input port | `SMC-Mixer-Master` | `SMC-Mixer-Private` |
| LEDs | notes on `SMC-Mixer-Private` | not controllable |

DAW preset actions:

| Button | Action | LED |
|---|---|---|
| M | mute strip | muted |
| S | solo strip | soloed |
| R | nothing | kept off |
| SELECT | assign the most recently started app, even if it already stopped (app or empty strips only; never turns an output/input strip into an app strip) | strip has audio |
| Play / Stop | play-pause | playing |
| ⏪ / ⏩ | previous / next | playing |
| Bank ← / → | previous / next profile | – |

The **DAW mode, all LEDs off** preset maps the same controls but keeps every button LED dark
(the mixer's LEDs have no brightness control). Switch with *Controls → Load preset*. Unmapped buttons show as `(unmapped)` in the
Controls tab MIDI monitor; bind them with *Learn & add…*.

## Layout

    smcmixer/
      app.py      entry point, single instance, signals
      engine.py   MIDI → actions → audio, strip state, solo, LEDs, profiles, meters
      audio.py    audio model + the platform's backend:
        audio_pulse.py   Linux: pulsectl worker thread, coalesced commands, snapshots
        audio_win.py     Windows: Core Audio (pycaw/comtypes) worker thread
        win_policy.py    Windows: default device and per-app output (undocumented interfaces)
      meter.py    level meter of the platform:
        meter_pulse.py   Linux: supervises the meter worker process
        meter_worker.py  Linux: persistent peak-detect streams (separate process)
        meter_win.py     Windows: Core Audio peak meters
      midi.py     port discovery / auto-reconnect / LED output port
      focus.py    focused-window matching + the platform's tracker:
        focus_kwin.py    Linux: KWin script + D-Bus
        focus_win.py     Windows: foreground-window hook
      media.py    media actions and playback-state following:
        media_playerctl.py  Linux: playerctl (MPRIS)
        media_win.py     Windows: media sessions (winrt)
      osplatform.py  config dir, autostart, OSD, single instance, logging per OS
      win32util.py   Windows process helpers (ctypes)
      gui.py      Qt widgets (Mixer, Apps, Controls, Device, Settings, tray)
      config.py   defaults, presets, load/save, NativMix import
      data/       app icon (SVG)
    packaging/    desktop entry, Arch PKGBUILD, Windows installer (packaging/windows)
    tests/        headless pytest suite

## Development

```sh
pip install -r requirements-dev.txt
ruff check .
QT_QPA_PLATFORM=offscreen pytest -q
```

The tests run headless with a fake audio backend and MIDI output, so they never touch your
real apps or the mixer. The Windows backends' logic is tested with fake COM objects, so it runs
on Linux too. CI runs lint and tests on every push to `main` and pull request (Linux, and
Windows with a test build of the installer); Dependabot opens weekly update PRs for GitHub
Actions and Python requirements.

## Releasing

Each release is a git tag `vX.Y.Z`; the AUR package is always built from that tag's code.

1. Bump `__version__` in `smcmixer/__init__.py` and `pkgver` in `packaging/arch/PKGBUILD`
   (reset `pkgrel=1`); test with `packaging/arch/build-local.sh -si`.
2. Commit, then tag and push: `git tag v0.2.0 && git push origin main v0.2.0`.
3. The *Release* workflow checks that the versions match, builds and tests the package in an
   Arch container from GitHub's archive of the tag (the repository must be public), builds the
   Windows installer and zip, and creates the GitHub release with the built package, the
   ready-to-publish `PKGBUILD` / `.SRCINFO` and the Windows downloads.
4. AUR: either let the workflow push them (add the AUR account's SSH key as secret
   `AUR_SSH_PRIVATE_KEY` and repository variables `AUR_PUBLISH=true`, `AUR_USERNAME`,
   `AUR_EMAIL`), or copy the two files from the release into a clone of
   `ssh://aur@aur.archlinux.org/smc-mixer.git`, commit and push.

`packaging/arch/aur-release.sh` does step 3's build locally as well.

## Open-source attributions

This project builds on the following open-source software. On Linux none of it is bundled;
it is used through the system's installed packages. The Windows installer and zip bundle
Python, PyQt6/Qt, Mido, python-rtmidi, pycaw, comtypes and PyWinRT, each under its own
license (Qt as replaceable DLLs).

| Component | Used for | License | Project |
|---|---|---|---|
| **PyQt6** (Riverbank Computing) | GUI bindings | GPL-3.0 (or commercial) | https://riverbankcomputing.com/software/pyqt/ |
| **Qt 6** (The Qt Company and contributors) | GUI toolkit, D-Bus, local sockets | LGPL-3.0 / GPL-3.0 | https://www.qt.io |
| **Mido** (Ole Martin Bjørndalen and contributors) | MIDI messages and ports | MIT | https://github.com/mido/mido |
| **python-rtmidi** (Christopher Arndt) incl. **RtMidi** (Gary P. Scavone) | ALSA MIDI backend | MIT | https://github.com/SpotlightKid/python-rtmidi |
| **pulsectl** (Mike Kazantsev) | PulseAudio/PipeWire control and peak metering | MIT | https://github.com/mk-fg/python-pulse-control |
| **libpulse** (PulseAudio project) | client library, used via pulsectl and directly via ctypes by the meter worker | LGPL-2.1-or-later | https://www.freedesktop.org/wiki/Software/PulseAudio/ |
| **PipeWire** | audio server (via its PulseAudio compatibility) | MIT / LGPL-2.1-or-later | https://pipewire.org |
| **playerctl** | MPRIS media control (run as a command) | LGPL-3.0 | https://github.com/altdesktop/playerctl |
| **KDE KWin** | window-focus tracking via its scripting D-Bus API | GPL-2.0-or-later | https://invent.kde.org/plasma/kwin |
| **pycaw** (Andre Miras and contributors) | Windows Core Audio interfaces | MIT | https://github.com/AndreMiras/pycaw |
| **comtypes** | COM for Python (Windows) | MIT | https://github.com/enthought/comtypes |
| **PyWinRT** | Windows media sessions | MIT | https://github.com/pywinrt/pywinrt |
| **Python** (Python Software Foundation) | runtime bundled in the Windows build | PSF-2.0 | https://www.python.org |
| **PyInstaller** | freezes the Windows build (bootloader under its GPL exception) | GPL-2.0-or-later with exception | https://pyinstaller.org |
| **Inno Setup** (Jordan Russell, Martijn Laan) | Windows installer | Inno Setup License | https://jrsoftware.org/isinfo.php |

Hardware knowledge and interoperability:

- The DAW-mode MIDI layout (button note numbers, pitch-bend faders, relative encoders, LED
  notes and fader-LED behaviour) was learned from the **Mixxx** controller mapping
  `MVave-SMC-Mixer.midi.xml` / `MVave-SMC-Mixer-scripts.js` by Sam Whited
  (Mixxx, GPL-2.0-or-later, https://github.com/mixxxdj/mixxx). No Mixxx code is included.
- Factory CC-mode notes come from the Spectrasonics Omnisphere SMC-Mixer setup guide and the
  Loopy Pro wiki (https://wiki.loopypro.com/SMC-Mixer).
- The first-run import reads the configuration format of **NativMix** by knoelliX
  (https://github.com/knoelliX/NativMix). No NativMix code is included.
- The per-app output interface on Windows (`IAudioPolicyConfigFactory`) is used as documented
  by **EarTrumpet** (File-New-Project, MIT, https://github.com/File-New-Project/EarTrumpet).
  No EarTrumpet code is included.

"M-Vave", "SINCO" and "SMC-Mixer" are names of their respective owners; this project is not
affiliated with or endorsed by them.

## License

Copyright (C) 2026 SMC Mixer Control contributors.

This program is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version (SPDX: `GPL-3.0-or-later`).

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
See [LICENSE](LICENSE) for the full text.
