# Windows version of SMC Mixer Control (installer `.exe`)

## Context
The app is Linux-only (PipeWire/pulsectl, KWin/D-Bus, playerctl, systemd, `.desktop` autostart).
The user wants a Windows build with the same features, shipped as an **Inno Setup installer**
(`SMC-Mixer-Setup-X.Y.Z.exe`, PyInstaller one-folder app inside) and built by GitHub Actions from the
same `vX.Y.Z` tag as the AUR release. One codebase: platform-specific modules behind the existing
interfaces, chosen by `sys.platform` at import time. The Linux app and the AUR package must stay unchanged.

User decisions: per-app output switching **via the undocumented Windows policy API** (EarTrumpet-style);
media via **winrt media sessions** (play LED follows playback); new Windows-only deps approved
(`pycaw`, `comtypes`, `winrt-*`; PyInstaller + Pillow build-time only). The user will test on a Windows
PC with the mixer, but development starts now with guessed port patterns.

## 0. First, and only this for now: save the plan in the repo
- `git switch -c windows-port` (from `main`).
- Copy this plan to `docs/windows-port-plan.md`; commit it alone ("Add Windows port plan").
- `git push -u origin windows-port` so the user can continue on another PC.
- **Stop there. Steps 1–5 start only when the user says so.**

## 1. Platform split (no behaviour change on Linux)
Pattern: keep the public module name and its API; move the Linux code to `*_linux.py` (or `*_pulse.py`)
unchanged; the public module selects the implementation:
```python
if sys.platform == "win32": from .audio_win import AudioBackend
else:                       from .audio_pulse import AudioBackend
```
- `smcmixer/audio.py`: keeps `Device`, `Stream`, `Snapshot`, `balanced()` (tests and engine import
  them from here), selects `AudioBackend`. Current pulsectl class → `audio_pulse.py`.
- `smcmixer/meter.py`: selects `LevelMeter`; current subprocess meter → `meter_pulse.py`
  (`meter_worker.py` stays as is, Linux only).
- `smcmixer/focus.py`: keeps `FocusedWindow`, `stream_belongs_to_window()`; `FocusTracker` and
  `process_ancestors()` come from `focus_kwin.py` / `focus_win.py`.
- `smcmixer/media.py`: selects `media_action`, `PlaybackFollower`; playerctl code → `media_playerctl.py`.
- New `smcmixer/platform.py`: small OS helpers used by gui/app/config — `config_dir()`,
  `autostart_enabled()/set_autostart()`, `osd(text)`, `instance_name()`, `run_command(arg)`,
  `legacy_supported()`. Linux bodies are moved from `gui.py` (`set_autostart`, `_desktop_quote`,
  `osd`), `app.py` (`os.getuid()` socket name) and `engine.py` (`subprocess.Popen(..., start_new_session=True)`).
- `engine.py` imports stay the same (`from .audio import AudioBackend …`), so no engine logic changes.

## 2. Windows backends
**`audio_win.py` — `AudioBackend` (pycaw/comtypes, same public methods as `audio_pulse.AudioBackend`)**
- One worker thread, `CoInitializeEx(MTA)`; reuse the existing coalescing pattern (`_pending`
  OrderedDict keyed like `("svol", index)`, `_drain()`), publish `Snapshot` via `on_snapshot`.
- Change detection: `IMMNotificationClient` (devices/default changes) + `IAudioSessionNotification`
  (new sessions) wake the loop; a 250 ms poll diff covers volume/mute/state changes made elsewhere
  (publish only when the snapshot differs).
- Mapping: render endpoints → `snap.sinks` (`name` = endpoint ID, `description` = friendly name,
  `monitor` = endpoint ID so `engine._update_meter_targets()` works unchanged); capture endpoints →
  `snap.sources`; audio sessions → `Stream` with a stable int `index` assigned per session
  instance ID, `sink` = index of the endpoint it was enumerated on, `binary` = exe stem
  (`chrome`), `name` = session DisplayName or exe file description or stem, `pid`, `corked` = not
  Active, system-sounds session → name "System sounds", `role="event"`. Pure mapping helpers kept free
  of COM so they can be unit-tested on Linux.
- Volume/mute: `ISimpleAudioVolume` + `IChannelAudioVolume` (balance) per session,
  `IAudioEndpointVolume` (+ per-channel scalar) for devices.
- `set_default`: `IPolicyConfig::SetDefaultEndpoint` (undocumented, stable since Vista) for all roles.
- `move_stream`: `IAudioPolicyConfigFactory::SetPersistedDefaultAudioEndpoint(pid, eRender, role, id)`
  (undocumented; two IIDs: Win10 1803–21H1 and Win10 21H2/Win11). It is **per process** (all sessions
  of that pid move) and persists in Windows settings; log and report failure if the interface isn't
  found so the GUI degrades gracefully. Isolated in `smcmixer/win_policy.py`.

**`meter_win.py` — `LevelMeter`** (same API: `start/stop/set_enabled/set_targets`, `on_levels` dict)
- In-process thread at 10 Hz using `IAudioMeterInformation::GetPeakValue` for sessions
  (target idx not None) and endpoints (idx None). No subprocess needed.
- Capture endpoints read 0 unless something records: open a shared-mode `IAudioClient` capture stream
  on mic targets while metered (Windows 11 will show its mic-in-use indicator then; document it).

**`focus_win.py` — `FocusTracker`** (QObject, `changed` signal, `start()->bool`, `stop()`, `active`, `current`)
- `SetWinEventHook(EVENT_SYSTEM_FOREGROUND, WINEVENT_OUTOFCONTEXT)` via ctypes on the Qt main thread
  (Qt pumps the messages); keep the callback referenced. `pid` from `GetWindowThreadProcessId`,
  `resource_class` = exe stem, `caption` = `GetWindowTextW`. UWP: if the exe is
  `ApplicationFrameHost`, use the child `CoreWindow`'s pid.
- `process_ancestors()`: parent map from `CreateToolhelp32Snapshot` (ctypes), so browser audio
  child processes still match their window.

**`media_win.py`** — winrt `GlobalSystemMediaTransportControlsSessionManager`: `media_action()` maps
`config.MEDIA_ARGS` (play-pause, next, previous, stop, play, pause) to the current session;
`PlaybackFollower` subscribes to session/playback-info changes on its own thread (asyncio loop) and
calls `on_change(playing)`. Fallback to `keybd_event(VK_MEDIA_*)` if no session/winrt unavailable.

**Platform helpers (Windows)** in `platform.py`:
- config dir: `XDG_CONFIG_HOME` if set (tests), else `%APPDATA%\smc-mixer`.
- autostart: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\SMC Mixer Control` via `winreg`;
  `gui.launch_command()` returns `[sys.executable]` when `sys.frozen`.
- OSD: `QSystemTrayIcon.showMessage` (tray exists) — `gui._message()` calls `platform.osd()`.
- single instance: socket name from `getpass.getuser()`; also create named mutex
  `SMCMixerControl` (used by the installer's `AppMutex`). `SetCurrentProcessExplicitAppUserModelID`
  for taskbar icon/notifications.
- `run_command`: `creationflags=DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP`.
- logging: windowed exe has no console → rotating log file `%LOCALAPPDATA%\smc-mixer\smc-mixer.log`.
- Hide on Windows: legacy-tools group (NativMix/systemd, `gui.legacy_status`), D-Bus imports in
  `gui.py` become lazy (Linux only).

**MIDI / config**
- `midi.py` unchanged in logic. `gui.hardware_ports()` also drops "Microsoft GS Wavetable Synth".
- `config.py` presets: Windows port patterns are unknown (WinMM names look like `SMC-Mixer 0`,
  `MIDIIN2 (SMC-Mixer) 1`, so a bare "SMC-Mixer" substring may match both ports). Start with guessed
  per-platform defaults in the preset table (editable in the Device tab), fix after the user lists
  real names. Note in README: only one app can open a WinMM port at a time; Bluetooth MIDI isn't
  visible to WinMM (USB only for now).

## 3. Dependencies
- `pyproject.toml`: `pulsectl>=23.5; sys_platform == "linux"`, `pycaw>=…; sys_platform == "win32"`,
  `comtypes; sys_platform == "win32"`, `winrt-runtime`, `winrt-Windows.Media.Control`,
  `winrt-Windows.Foundation` (win32 markers). Same markers in `requirements.txt`.
  PKGBUILD untouched (pacman deps).
- New `packaging/windows/requirements-build.txt`: `pyinstaller`, `pillow`.

## 4. Packaging
New `packaging/windows/`:
- `smc-mixer.spec` — PyInstaller one-folder, windowed, entry `smcmixer/app.py:main`, include
  `smcmixer/data/*.svg`, hidden imports for comtypes/winrt, exclude `pulsectl`/QtDBus-only bits,
  version resource from `__version__`, icon `smc-mixer.ico`.
- `make_icon.py` — renders `smcmixer/data/smc-mixer.svg` with Qt to 16–256 px PNGs, Pillow writes
  the multi-size `.ico` (build time only).
- `smc-mixer.iss` — Inno Setup 6: `PrivilegesRequired=lowest` (per-user, no admin) into
  `{localappdata}\Programs\SMC Mixer Control`; Start-menu shortcut, optional desktop icon, optional
  "Start at login" task writing the **same Run key** the app's Settings checkbox uses; uninstaller
  removes the Run value (keeps config); `AppMutex=SMCMixerControl` + `CloseApplications` so
  upgrades close the running app; version via `/DAppVersion=`; GPL licence page.
- `build.ps1` — local build: venv, deps, icon, PyInstaller, `iscc` → `packaging/windows/out/`.
- `app.py`: hidden `--check` flag that imports every backend and exits 0 (CI smoke test of the
  frozen exe, since a windowed exe has no stdout for `--version`).

## 5. CI / release
- `ci.yml`: new `test-windows` job (`windows-latest`, Python 3.13): `pip install -r requirements-dev.txt`,
  `pytest -q` (offscreen), plus PyInstaller build + `smc-mixer.exe --check` + `iscc` dry build.
- `release.yml`: new `windows` job (parallel to `build`): version check, build as above, upload
  `SMC-Mixer-Setup-X.Y.Z.exe` and `SMC-Mixer-X.Y.Z-win64.zip`; `github-release` `needs: [build, windows]`
  and attaches both. AUR job unchanged.
- Update `CLAUDE.md` (architecture table, Windows commands/pitfalls) and README (Windows install,
  SmartScreen "More info → Run anyway", limitations).

## Verification
- Linux: `ruff check .`, `QT_QPA_PLATFORM=offscreen pytest -q`, run `./smc-mixer` (restart the user's
  unit) and confirm faders/meters/focus/media still work — behaviour must be identical.
- New unit tests (run on Linux too, COM-free): session/endpoint → `Snapshot` mapping, ancestor matching
  with a fake parent map, platform selection (monkeypatched `sys.platform`), Windows autostart with a
  fake `winreg`, media arg mapping.
- Windows CI: tests + frozen `--check` + installer build pass.
- User on Windows (checklist to hand over):
  1. `python -c "import mido; print(mido.get_input_names(), mido.get_output_names())"` with the mixer
     plugged in → set real port defaults.
  2. Install the Setup exe; app starts in the tray; Start-menu entry; autostart option works both ways.
  3. Faders/knobs/mute/solo on master, an app (browser), mic; meters move; LEDs follow (DAW mode,
     LEDs on Private-equivalent port).
  4. Focused-strip follows window changes; play LED follows Spotify/browser playback; media buttons.
  5. Per-app output dropdown moves an app to another device; default-output cycling.
  6. Upgrade install while running (app closes and restarts), uninstall.
