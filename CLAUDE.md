# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

SMC Mixer Control: a PyQt6 desktop app that turns the **M-Vave SMC-Mixer** (USB/BLE MIDI
controller, USB name "SINCO") into a per-application volume mixer for PipeWire/PulseAudio
on Linux (developed on CachyOS, KDE Plasma 6 Wayland). Single process; no build step.
A Windows port (Core Audio, installer) lives alongside it: see "Windows" below. One codebase:
platform modules are chosen by `sys.platform` at import time; Linux behaviour must not change.

## Commands

```sh
./smc-mixer [--hidden] [--debug]          # run from the checkout
python3 -m py_compile smcmixer/*.py       # quick syntax check
./install.sh                              # app-menu launcher (~/.local/share/applications)
packaging/arch/build-local.sh [-si]       # Arch package from the working tree → packaging/arch/out/
packaging\windows\build.ps1               # Windows (PowerShell, Python 3.12 + Inno Setup 6) → packaging\windows\out\
```

Packaging: `pyproject.toml` (entry point `smc-mixer = smcmixer.app:main`, version from
`smcmixer.__version__`), `packaging/smc-mixer.desktop`, icon `smcmixer/data/smc-mixer.svg`
(package data, also used for the window/tray icon), `packaging/arch/PKGBUILD`. The project is
distributed **only via the AUR** (no PyPI): the PKGBUILD builds a wheel from GitHub's tag archive
`vX.Y.Z`. Pushing that tag runs `.github/workflows/release.yml`: `packaging/arch/aur-release.sh`
(checksum, `.SRCINFO`, makepkg + tests) in an Arch container → GitHub release with the PKGBUILD,
`.SRCINFO` and package → AUR push when `vars.AUR_PUBLISH`. A parallel `windows` job builds
`SMC-Mixer-Setup-X.Y.Z.exe` + `SMC-Mixer-X.Y.Z-win64.zip` with `packaging/windows/build.ps1`, also
attached to the release. Keep `__version__` and PKGBUILD
`pkgver` in step (CI and the release workflow check). Don't push tags or create releases unless
the user asks. The app must work both from the checkout
(`./smc-mixer`) and installed: `osplatform.launch_command()` picks the right autostart command.

The user's running instance is either the login autostart unit `app-smc\x2dmixer@autostart.service`
(restart with `systemctl --user restart 'app-smc\x2dmixer@autostart.service'`) or a transient unit:

```sh
systemctl --user stop app-smc-mixer.service
systemd-run --user --collect --unit=app-smc-mixer --description="SMC Mixer Control" "$PWD/smc-mixer"
journalctl --user -u app-smc-mixer -f      # logs
aconnect -l                                # verify RtMidi clients show "Connected From/To"
```

Real config: `~/.config/smc-mixer/config.json` (edit only while the app is stopped, it
saves on change/exit).

## Testing

```sh
pip install -r requirements-dev.txt
ruff check .                              # lint (config in pyproject.toml)
QT_QPA_PLATFORM=offscreen pytest -q       # tests/ — headless, fake audio + MIDI (fixtures in conftest.py)
```

GitHub Actions (`.github/workflows/ci.yml`) runs both on Python 3.10/3.12/3.14, plus a `windows`
job (Python 3.12: tests, PyInstaller build, `smc-mixer.exe --check`, installer); Dependabot keeps
actions and pip requirements current. CI runs on pushes to `main` and on pull requests only. For ad-hoc checks, test headless:

- `QT_QPA_PLATFORM=offscreen` and `XDG_CONFIG_HOME=<scratch dir>` so the real config is untouched.
- For logic tests, replace `engine.audio` with a stub that records calls and `engine.midi.send`
  with a list appender, then feed `engine._on_snapshot(Snapshot(...))`, `engine._handle_midi(mido.Message(...))`,
  `engine._on_levels({...})`. This avoids muting or changing the user's real apps.
- An unhandled exception inside a PyQt slot aborts the process (core dump, often no traceback):
  wrap test bodies in `try/except: traceback.print_exc()`.
- QTest mouse helpers are unreliable offscreen; send `QMouseEvent`s with `app.sendEvent` instead.
- Hardware behaviour (LEDs, which port sends what) can only be confirmed by the user at the device.

## Architecture (`smcmixer/`)

| Module | Role |
|---|---|
| `app.py` | entry point, single instance (QLocalServer: "show"/"quit"), SIGTERM → clean quit; hidden `--check` (import all backends, exit code) and `--quit` |
| `engine.py` | Qt-main-thread core: MIDI event → binding → action; strip state; solo; soft takeover; LED sync; profiles; meters → fader LEDs |
| `audio.py` | shared model (`Device`, `Stream`, `Snapshot`, `balanced`) + selects `AudioBackend` |
| `audio_pulse.py` | Linux `AudioBackend`: one pulsectl connection on a worker thread; commands coalesced by key; publishes `Snapshot` (sinks, sources, sink-inputs) after events |
| `meter.py` | `Target` type + selects `LevelMeter` |
| `meter_pulse.py` | Linux `LevelMeter`: runs and restarts the meter worker process, JSON lines over stdin/stdout |
| `meter_worker.py` | Linux, separate process: one persistent PEAK_DETECT record stream per target (pavucontrol-style) |
| `midi.py` | `MidiIO`: port discovery by name pattern (exact `port_base()` name before substring), reconnect poll, separate LED output port |
| `focus.py` | `FocusedWindow`, `stream_belongs_to_window()` + selects `FocusTracker`/`process_ancestors` |
| `focus_kwin.py` | Linux: KWin script + D-Bus callback (`io.github.smcmixer`) for focused-window tracking |
| `media.py` | selects `media_action`/`PlaybackFollower`; `media_playerctl.py` (Linux): `playerctl` actions + `playerctl --follow status` for play LEDs |
| `osplatform.py` | per-OS helpers: config dir, logging, instance name, Windows mutex/AppUserModelID, autostart (.desktop / Run key), OSD, `run_command`, `legacy_supported` (not `platform.py`: never shadow the stdlib) |
| `audio_win.py`, `meter_win.py`, `focus_win.py`, `media_win.py`, `win_policy.py`, `win32util.py` | Windows backends, see "Windows" |
| `gui.py` | all widgets: Mixer / Apps / Controls / Device / Settings tabs, dialogs, tray |
| `config.py` | defaults, presets (DAW / DAW without LEDs / CC; port patterns per platform), JSON load/save, first-run NativMix strip import |

Threads never touch Qt objects: they emit private `pyqtSignal`s (`_snap_in`, `_midi_in`, …)
that the engine handles on the main thread.

Strips are per profile (`cfg.profiles[n].strips`, always 8); bindings are global
(`cfg.bindings`). Strip targets: `master`, `sink`, `source`, `apps`, `other`, `focused`, `none`.

## Hardware facts (verified unless noted)

- Two USB MIDI ports: `SMC-Mixer-Private` (28:0) and `SMC-Mixer-Master` (28:1); plus a BLE
  port `SMC-Mixer Bluetooth` from bluetoothd. ALSA client numbers change on replug: match by name.
- **DAW mode** (the default; Shift + `>` toggles): input arrives on **Master**, LEDs are driven
  by notes sent to **Private**. Faders = pitch bend ch1–8; knobs = CC 16–23 relative
  (Mackie 1..63 / 65..127); buttons = notes REC 0–7, SOLO 8–15, MUTE 16–23, SELECT 24–31,
  rewind 91, forward 92, stop 93, play 94, record 95, bank ←/→ 46/47. LED on = note_on vel 127,
  off = note_on vel 0. Velocities 1–126 don't change brightness (user-tested): LEDs are on/off only.
- **CC mode**: everything on Private, faders CC 40–47, mutes CC 20–27, transport CC 52–56;
  the device ignores LED messages.
- Fader LEDs (confirmed by the user): the LED above a fader **blinks while the last pitch-bend
  value sent to that fader's channel differs from the physical fader**, and the mixer then
  **holds that fader** (no more messages) until it reaches the sent value: it is the mixer's
  soft-takeover indicator, so it can't be used as an activity light (removed after it froze
  fader 2). **Never send pitch bend to the mixer automatically**: sending the saved positions
  (`cfg.device.fader_positions`) on connect made every fader blink and hold at boot, because a
  powered-up mixer's faders rarely match them exactly. `Engine.release_faders()` is only behind
  Device → "Release all faders" (for after LED tests). Steady activity is shown on the
  SELECT button LEDs instead. Mackie channel-pressure meters: untested.

## Pitfalls already hit

- **Never pass `client_name=` to `mido.open_input/open_output`** with the rtmidi backend: it
  creates a *virtual* port with that name instead of connecting to the device.
- `QDial` sets its value from the pointer on mouse release; `ResetDial` bypasses QDial's mouse
  handling (drag to turn, double-click reset).
- Solo mutes are applied to streams but are not the user's mute: `_observe()` must not copy a
  solo-forced mute back into strip state; `shutdown()` and profile switches clear solo first.
  `AudioBackend` drains queued commands before exiting so un-solo reaches the server.
- **Don't use `pulsectl.Pulse.get_peak_sample()`**: it frees its ctypes read callback while
  libpulse may still call it (segfault, seen in this app), and per-call stream churn ends in
  BADSTATE (-15) errors. `meter_worker.py` keeps persistent streams, clears callbacks before
  disconnecting and keeps them referenced; metering stays in a subprocess so native crashes
  can't take the GUI down.
- Input (mic) meter streams omit `DONT_INHIBIT_AUTO_SUSPEND` so the source stays running and
  can be measured (levels are after the input's volume: 0 % reads as silence). They are tagged
  `application.id=org.PulseAudio.pavucontrol`, which KDE's pulseaudio-qt marks as virtual.
- `assign_latest` (SELECT) refuses strips whose target isn't `apps`/`none`, so a press can't
  turn Master or a mic strip into an app strip.
- Notification sounds are sink-inputs with `media.role=event`; they are included (not filtered)
  and kept in `engine.recent` for `RECENT_APP_SECONDS` so they can be assigned.

## Windows (preview, not yet tested on Windows hardware)

Plan: `docs/windows-port-plan.md`. Packaging in `packaging/windows/` (`build.ps1`, PyInstaller
`smc-mixer.spec`, Inno Setup `smc-mixer.iss`, `make_icon.py`). Windows-only deps (`pycaw`,
`comtypes`, `winrt-*`) are marked `sys_platform == "win32"`; `pulsectl` is Linux-only.

- **Python 3.12** for Windows builds: python-rtmidi has no Windows wheels for newer versions.
- `audio_win`: one MTA worker thread; endpoint ID = `Device.name` = `Device.monitor`; sessions →
  `Stream` with stable indexes (`IndexMap`); notifications wake the loop, a 250 ms poll catches
  outside changes, only differing snapshots are published. Session volume = master ×
  per-channel scalar (`split_volumes`). It publishes `SESSION_METERS`/`ENDPOINTS` for `meter_win`
  (same MTA). Worker threads never `CoUninitialize` (comtypes releases pointers at GC time).
- `win_policy`: `IPolicyConfig` (default device) and the undocumented `IAudioPolicyConfigFactory`
  (per-app output, per *process*, persisted by Windows; two IIDs; vtable = 3 IInspectable + 19
  unused + Set/Get/ClearPersisted…). Moving to the default output passes NULL (follow default).
  `ctypes.HRESULT` only exists on Windows: import it lazily so modules import on Linux.
- Keep COM/winrt imports inside functions; the pure helpers and command logic are unit-tested
  on Linux with fakes (`tests/test_windows.py`). Only `focus_win` touches the Qt main thread.
- Mic meters open a shared capture `IAudioClient` while metered (Windows 11 mic indicator).
- Port names are guesses (`config.DAW_PORTS`/`CC_PORTS`): legacy WinMM "SMC-Mixer" /
  "MIDIIN2 (SMC-Mixer)"; Windows MIDI Services may use the ALSA-style names. Ask the user for
  `mido.get_input_names()` / `get_output_names()` output to fix them. No BLE MIDI in WinMM; one
  app per port.
- Installer closes the app with `smc-mixer.exe --quit` and waits on mutex `SMCMixerControl`
  (`osplatform.APP_ID`); Run value "SMC Mixer Control" must match `osplatform.RUN_VALUE`.
- Windowed exe: no stdout/stderr (replaced by devnull in `app.main`), log in
  `%LOCALAPPDATA%\smc-mixer\smc-mixer.log`; config in `%APPDATA%\smc-mixer`.
- Windows hides the legacy-tools (NativMix/systemd) UI (`osplatform.legacy_supported()`).

## Conventions

- Python 3.14, standard library + PyQt6, mido, python-rtmidi, pulsectl (Windows: + pycaw,
  comtypes, winrt; PyInstaller/Pillow at build time). No new dependencies without asking.
- Keep config backward compatible: new keys get defaults in `config.default_settings()` /
  `_normalize()`.
- The user's previous tools (NativMix `app-nativmix.service`, `midi-media.service` →
  `~/.local/bin/midi-media.sh`) were replaced by this app. **If either runs, NativMix re-applies its own
  volume to Helium etc. within ~0.2 s**, so faders appear to move in the UI but the app volume snaps
  back. The app shows an orange banner when they run (`gui.legacy_status`). Stopping/disabling them
  is the user's call (their button, or `systemctl --user disable --now ...`); don't re-enable them.
- From the checkout the app runs on the system Python with pacman packages (`python-pyqt6 python-mido python-rtmidi
  python-pulsectl`). `pacman -Rs nativmix` removed them as orphaned NativMix deps (2026-12-03);
  they must be installed explicitly. Tests can use a venv with `pip install -r requirements-dev.txt`.
- `python-pulsectl` is **not in the official Arch repos** (CachyOS has it; plain Arch: AUR). The
  release workflow's Arch container builds it from the AUR before building this package.
