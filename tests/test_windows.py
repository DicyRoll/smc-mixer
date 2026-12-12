# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows backends, tested on any OS: the COM-free mapping helpers, and the command and
metering logic with fake COM objects."""

import pytest

from smcmixer import audio_win, config, media_win, meter_win, win32util, win_policy
from smcmixer.audio import balanced
from smcmixer.audio_win import IndexMap, SessionInfo, make_device, make_stream, session_name


def test_index_map_is_stable_and_forgets():
    m = IndexMap(1)
    assert (m.get("a"), m.get("b"), m.get("a")) == (1, 2, 1)
    m.retain({"b"})
    assert m.get("b") == 2
    assert m.get("a") == 3  # a new session instance never reuses an old index


@pytest.mark.parametrize("volume, balance", [(0.8, 0.0), (0.5, -0.4), (1.0, 0.7), (0.0, 0.3)])
def test_session_volume_split_round_trips(volume, balance):
    vals = balanced(volume, balance, 2)
    master, scalars = audio_win.split_volumes(vals)
    assert master == pytest.approx(max(vals))
    assert all(0.0 <= c <= 1.0 for c in scalars)
    if master > 0:
        assert audio_win.session_volumes(master, scalars) == pytest.approx(vals)
    assert audio_win.session_volumes(0.7, []) == [0.7]


def test_session_names():
    info = SessionInfo("id", 1234, exe=r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    assert session_name(info) == "chrome"
    info.description = "Google Chrome"
    assert session_name(info) == "Google Chrome"
    info.display_name = "@%SystemRoot%\\System32\\AudioSrv.Dll,-202"  # unresolved resource string
    assert session_name(info) == "Google Chrome"
    info.display_name = "Meeting audio"
    assert session_name(info) == "Meeting audio"
    assert session_name(SessionInfo("id", 0, system=True, display_name="@x")) == "System sounds"
    assert session_name(SessionInfo("id", 99)) == "PID 99"


def test_make_stream_and_device():
    info = SessionInfo("id", 4321, exe=r"C:\Apps\Spotify.exe", description="Spotify", state=1,
                       master=0.5, channels=[1.0, 0.5], muted=True)
    s = make_stream(info, 7, 2)
    assert (s.index, s.name, s.binary, s.pid, s.sink, s.muted, s.corked) == (7, "Spotify", "Spotify", 4321, 2, True,
                                                                             False)
    assert s.volumes == [0.5, 0.25] and s.icon == r"C:\Apps\Spotify.exe"
    assert s.matches({"spotify"})
    assert make_stream(SessionInfo("id", 0, system=True, state=0), 1, 1).role == "event"
    assert make_stream(SessionInfo("id", 5, state=0), 1, 1).corked
    sink = make_device(1, "{0.0.0.00000000}.{abc}", "Speakers", [0.5, 0.5], False, render=True)
    mic = make_device(2, "{0.0.1.00000000}.{def}", "", [0.9], False, render=False)
    assert sink.monitor == sink.name == "{0.0.0.00000000}.{abc}"
    assert mic.monitor == "" and mic.description == mic.name


def test_persisted_device_id():
    assert win_policy.persisted_device_id("{0.0.0.00000000}.{abc}") == \
        "\\\\?\\SWD#MMDEVAPI#{0.0.0.00000000}.{abc}#{e6327cad-dcec-4949-ae8a-991e976a79d2}"
    assert win_policy.persisted_device_id("x", win_policy.E_CAPTURE).endswith("#{2eef81be-33fa-4800-9670-1cd474972c3f}")


def test_ancestors_follow_parents_and_stop_at_cycles():
    parents = {5000: 4000, 4000: 3000, 3000: 4, 6000: 6001, 6001: 6000}
    assert win32util.ancestors(5000, parents) == [5000, 4000, 3000]
    assert win32util.ancestors(6000, parents) == [6000, 6001]  # pid reuse made a loop
    assert win32util.ancestors(0, parents) == []
    assert win32util.exe_stem(r"C:\Windows\explorer.exe") == "explorer"


class FakeVolume:
    def __init__(self, n=2):
        self.calls, self.n = [], n

    def __getattr__(self, name):
        if name == "GetChannelCount":
            return lambda: self.n
        return lambda *args: self.calls.append((name, *args))


class FakeSession:
    def __init__(self, pid=100, channels=2):
        self.pid, self.simple, self.channel = pid, FakeVolume(), FakeVolume(channels)


def make_backend():
    return audio_win.AudioBackend(lambda snap: None, lambda text, ok: None)


def test_stream_volume_with_balance_sets_master_and_channels():
    be = make_backend()
    s = FakeSession()
    be._by_index = {3: s}
    be.set_stream_volume(3, 0.8, 0.0)
    be.set_stream_volume(3, 0.8, 0.5)   # coalesced: only the last value is applied
    be.set_stream_mute(3, True)
    be.set_stream_volume(99, 1.0)      # vanished stream: ignored
    be._drain()
    assert s.simple.calls == [("SetMasterVolume", pytest.approx(0.8), None), ("SetMute", True, None)]
    assert s.channel.calls == [("SetChannelVolume", 0, pytest.approx(0.5), None),
                               ("SetChannelVolume", 1, pytest.approx(1.0), None)]


def test_move_stream_uses_per_app_endpoint(monkeypatch):
    moves = []
    monkeypatch.setattr(win_policy, "set_app_endpoint", lambda pid, eid: moves.append((pid, eid)))
    be = make_backend()
    be._by_index = {1: FakeSession(pid=111), 2: FakeSession(pid=0)}
    be._default_sink = "default-id"
    be.move_stream(1, "hdmi-id")
    be._drain()
    be.move_stream(1, "default-id")  # back to the default output: clear the app's own choice
    be.move_stream(2, "hdmi-id")     # system sounds (pid 0) can't be moved
    be._drain()
    assert moves == [(111, "hdmi-id"), (111, None)]


def test_move_stream_survives_missing_policy_interface(monkeypatch):
    def unavailable(pid, eid):
        raise win_policy.PerAppUnavailable("no factory")

    monkeypatch.setattr(win_policy, "set_app_endpoint", unavailable)
    be = make_backend()
    be._by_index = {1: FakeSession(pid=111)}
    be.move_stream(1, "hdmi-id")
    be._drain()  # no exception


def test_device_volume_uses_channels_for_stereo():
    be = make_backend()
    stereo, mono = type("E", (), {})(), type("E", (), {})()
    stereo.volume, mono.volume = FakeVolume(2), FakeVolume(1)
    be._endpoints = {"spk": stereo, "mic": mono}
    be.set_device_volume("sink", "spk", 0.6, -0.5)
    be.set_device_volume("source", "mic", 0.4)
    be.set_device_mute("source", "mic", True)
    be._drain()
    assert stereo.volume.calls == [("SetChannelVolumeLevelScalar", 0, pytest.approx(0.6), None),
                                   ("SetChannelVolumeLevelScalar", 1, pytest.approx(0.3), None)]
    assert mono.volume.calls == [("SetMasterVolumeLevelScalar", pytest.approx(0.4), None), ("SetMute", True, None)]


class FakeMeter:
    def __init__(self, value):
        self.value = value

    def GetPeakValue(self):  # noqa: N802
        return self.value


def test_meter_samples_sessions_and_endpoints(monkeypatch):
    monkeypatch.setattr(audio_win, "SESSION_METERS", {5: FakeMeter(0.2), 6: FakeMeter(0.6)})
    monkeypatch.setattr(audio_win, "ENDPOINTS", {"spk": (None, audio_win.E_RENDER, FakeMeter(0.9))})
    meter = meter_win.LevelMeter(lambda levels: None)
    levels = meter._sample([((1, 5), "spk", 5), ((1, 6), "spk", 6), ((0, "dev"), "spk", None),
                            ((2, 7), "spk", 7)])
    assert levels == {(1, 5): 0.2, (1, 6): 0.6, (0, "dev"): 0.9, (2, 7): 0.0}


def test_meter_opens_capture_only_for_metered_mics(monkeypatch):
    opened, stopped = [], []

    class Client:
        def __init__(self, dev):
            opened.append(dev)

        def Stop(self):  # noqa: N802
            stopped.append(1)

    monkeypatch.setattr(meter_win, "_open_capture", Client)
    monkeypatch.setattr(audio_win, "SESSION_METERS", {})
    monkeypatch.setattr(audio_win, "ENDPOINTS", {"mic": ("mic-dev", audio_win.E_CAPTURE, FakeMeter(0.3)),
                                                 "spk": ("spk-dev", audio_win.E_RENDER, FakeMeter(0.1))})
    meter = meter_win.LevelMeter(lambda levels: None)
    assert meter._sample([((7, "dev"), "mic", None), ((0, "dev"), "spk", None)]) == {(7, "dev"): 0.3,
                                                                                    (0, "dev"): 0.1}
    meter._sample([((7, "dev"), "mic", None)])
    assert opened == ["mic-dev"]
    meter._sample([])
    assert stopped == [1]


def test_media_actions_cover_config_and_detect_playing():
    assert set(config.MEDIA_ARGS) <= set(media_win.ACTIONS)

    class Info:
        def __init__(self, status):
            self.playback_status = status

    class Session:
        def __init__(self, status):
            self.status = status

        def get_playback_info(self):
            return Info(self.status)

    assert media_win.any_playing([Session(5), Session(media_win.PLAYING)])
    assert not media_win.any_playing([Session(5)])
    assert not media_win.any_playing([])
