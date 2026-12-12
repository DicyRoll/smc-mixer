# SPDX-License-Identifier: GPL-3.0-or-later
"""OS helpers and platform selection. Windows variants run on Linux with fakes (no COM, no registry)."""

import importlib
import sys
import types
from pathlib import Path

import pytest

from smcmixer import osplatform
from smcmixer.midi import match_port, port_base


def test_desktop_autostart_quotes_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(osplatform, "IS_WINDOWS", False)
    assert osplatform.desktop_quote("/usr/bin/smc-mixer") == "/usr/bin/smc-mixer"
    assert osplatform.desktop_quote("/home/me/My Apps/smc-mixer") == '"/home/me/My Apps/smc-mixer"'
    monkeypatch.setattr(osplatform, "AUTOSTART_FILE", tmp_path / "smc-mixer.desktop")
    monkeypatch.setattr(osplatform, "launch_command", lambda: ["/opt/x y/python", "/opt/x y/smc-mixer"])
    osplatform.set_autostart(True, "/icons/smc.svg")
    text = (tmp_path / "smc-mixer.desktop").read_text()
    assert 'Exec="/opt/x y/python" "/opt/x y/smc-mixer" --hidden' in text
    assert "Icon=/icons/smc.svg" in text
    assert osplatform.autostart_enabled()
    osplatform.set_autostart(False)
    assert not osplatform.autostart_enabled()


class FakeWinreg(types.SimpleNamespace):
    """Just enough of winreg for the Run key."""

    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = "HKCU", 2, 1

    def __init__(self):
        super().__init__(values={})

    class _Key:
        def __init__(self, reg, path):
            self.reg, self.path = reg, path

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path, reserved=0, access=0):  # noqa: N802
        return self._Key(self, path)

    def CreateKeyEx(self, root, path, reserved=0, access=0):  # noqa: N802
        return self._Key(self, path)

    def QueryValueEx(self, key, name):  # noqa: N802
        if (key.path, name) not in self.values:
            raise FileNotFoundError(name)
        return self.values[(key.path, name)], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.values[(key.path, name)] = value

    def DeleteValue(self, key, name):  # noqa: N802
        if self.values.pop((key.path, name), None) is None:
            raise FileNotFoundError(name)


def test_windows_autostart_uses_run_key(monkeypatch):
    reg = FakeWinreg()
    monkeypatch.setattr(osplatform, "IS_WINDOWS", True)
    monkeypatch.setattr(osplatform, "_reg", lambda: reg)
    monkeypatch.setattr(osplatform, "launch_command",
                        lambda: [r"C:\Users\Me\AppData\Local\Programs\SMC Mixer Control\smc-mixer.exe"])
    assert not osplatform.autostart_enabled()
    osplatform.set_autostart(True)
    assert reg.values[(osplatform.RUN_KEY, "SMC Mixer Control")] == \
        r'"C:\Users\Me\AppData\Local\Programs\SMC Mixer Control\smc-mixer.exe" --hidden'
    assert osplatform.autostart_enabled()
    osplatform.set_autostart(False)
    osplatform.set_autostart(False)  # already off: no error
    assert not osplatform.autostart_enabled()


def test_launch_command_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\smc-mixer.exe")
    assert osplatform.launch_command() == [r"C:\Apps\smc-mixer.exe"]


def test_config_dir_and_instance_name(monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/xdg")
    assert osplatform.config_dir() == Path("/tmp/xdg") / "smc-mixer"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setattr(osplatform, "IS_WINDOWS", True)
    monkeypatch.setenv("APPDATA", "/appdata")
    assert osplatform.config_dir() == Path("/appdata") / "smc-mixer"
    monkeypatch.setattr(osplatform.getpass, "getuser", lambda: "me")
    assert osplatform.instance_name() == "smc-mixer-control-me"
    assert not osplatform.legacy_supported()


def test_port_matching_prefers_exact_names():
    assert port_base("SMC-Mixer:SMC-Mixer-Private 28:0") == "SMC-Mixer-Private"
    assert port_base("MIDIIN2 (SMC-Mixer) 1") == "MIDIIN2 (SMC-Mixer)"
    assert port_base("SMC-Mixer") == "SMC-Mixer"
    linux = ["Midi Through:Midi Through Port-0 14:0", "SMC-Mixer:SMC-Mixer-Private 28:0",
             "SMC-Mixer:SMC-Mixer-Master 28:1"]
    assert match_port(linux, "SMC-Mixer-Master") == linux[2]
    assert match_port(linux, "smc-mixer-private") == linux[1]
    assert match_port(linux, "  ") is None
    # Legacy WinMM names: "SMC-Mixer" must pick the plain port, not "MIDIOUT2 (SMC-Mixer)"
    win_out = ["Microsoft GS Wavetable Synth 0", "MIDIOUT2 (SMC-Mixer) 1", "SMC-Mixer 2"]
    assert match_port(win_out, "SMC-Mixer") == "SMC-Mixer 2"
    assert match_port(win_out, "MIDIOUT2 (SMC-Mixer)") == "MIDIOUT2 (SMC-Mixer) 1"
    assert match_port(["SMC-Mixer-Private 1", "SMC-Mixer-Master 2"], "SMC-Mixer") == "SMC-Mixer-Private 1"


@pytest.mark.parametrize("module, impl, names", [
    ("smcmixer.media", "smcmixer.media_win", ["media_action", "PlaybackFollower"]),
    ("smcmixer.meter", "smcmixer.meter_win", ["LevelMeter"]),
])
def test_windows_backends_are_selected_on_win32(monkeypatch, module, impl, names):
    fake = types.ModuleType(impl)
    for n in names:
        setattr(fake, n, object())
    mod = importlib.import_module(module)
    monkeypatch.setitem(sys.modules, impl, fake)
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        importlib.reload(mod)
        for n in names:
            assert getattr(mod, n) is getattr(fake, n)
    finally:
        monkeypatch.undo()
        importlib.reload(mod)
    assert getattr(mod, names[0]) is not getattr(fake, names[0])
