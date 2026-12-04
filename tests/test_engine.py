# SPDX-License-Identifier: GPL-3.0-or-later
import mido
import pytest

from smcmixer.engine import balance_from, decode_relative, level_to_mcu

from .conftest import make_snapshot, make_stream


# ---------------------------------------------------------------- helpers

def test_decode_relative():
    assert decode_relative(1, "relative_mcu") == 1
    assert decode_relative(65, "relative_mcu") == -1
    assert decode_relative(127, "relative_twos") == -1
    assert decode_relative(63, "relative_64") == -1
    assert decode_relative(5, "absolute") == 0


@pytest.mark.parametrize("vols,expected", [([1.0, 1.0], 0.0), ([0.5, 1.0], 0.5), ([1.0, 0.25], -0.75),
                                           ([0.0, 0.0], 0.0), ([0.7], 0.0)])
def test_balance_from(vols, expected):
    assert balance_from(vols) == pytest.approx(expected)


def test_level_to_mcu():
    assert level_to_mcu(0.0) == 0
    assert level_to_mcu(1.0) == 12
    assert 0 < level_to_mcu(0.05) < 12


# ---------------------------------------------------------------- faders

def test_pitch_bend_fader_sets_app_volume(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine.audio.calls.clear()
    engine._handle_midi(mido.Message("pitchwheel", channel=1, pitch=0))  # fader 2, middle
    vol = [c for c in engine.audio.calls if c[0] == "set_stream_volume"]
    assert vol and vol[-1][1] == 5
    assert vol[-1][2] == pytest.approx(0.5, abs=0.001)


def test_fader_without_stream_keeps_volume_for_later(engine):
    engine._on_snapshot(make_snapshot([]))
    engine._handle_midi(mido.Message("pitchwheel", channel=3, pitch=-8192 + 4096))  # fader 4 → 25 %
    assert engine.state[3].volume == pytest.approx(0.25, abs=0.001)
    engine.audio.calls.clear()
    engine._on_snapshot(make_snapshot([make_stream(9, "Spotify")]))  # app starts: strip volume applied
    assert ("set_stream_volume", 9, pytest.approx(0.25, abs=0.001), 0.0) in [c[:4] for c in engine.audio.calls]


def test_soft_takeover_ignores_fader_until_it_reaches_level(engine):
    engine.settings["soft_takeover"] = True
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    st = engine.state[1]
    st.volume, st.picked = 0.5, False
    engine._handle_midi(mido.Message("pitchwheel", channel=1, pitch=-8192))  # fader at 0 → ignored
    assert st.volume == 0.5
    engine._handle_midi(mido.Message("pitchwheel", channel=1, pitch=8191))   # crosses 50 % → picked up
    assert st.picked and st.volume == pytest.approx(1.0)


# ---------------------------------------------------------------- solo

def test_solo_mutes_other_app_strips_only(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium"), make_stream(6, "Spotify"),
                                       make_stream(7, "Discord")]))
    engine.audio.calls.clear()
    engine.toggle_solo(1)
    assert engine.audio.mutes() == {(5, False), (6, True), (7, True)}   # Discord is in "Other"
    assert not any(c[0] == "set_device_mute" for c in engine.audio.calls)  # master/mic untouched
    assert not engine.state[3].muted and engine.effective_mute(3)       # user mute unchanged


def test_solo_mutes_apps_that_start_later_and_unsolo_restores(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine.toggle_solo(1)
    engine.audio.calls.clear()
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium"), make_stream(8, "Game")]))
    assert (8, True) in engine.audio.mutes()
    engine.audio.calls.clear()
    engine.toggle_solo(1)
    assert (8, False) in engine.audio.mutes()


def test_solo_refused_on_device_strips(engine):
    engine.toggle_solo(0)
    engine.toggle_solo(7)
    assert engine.soloed == set()


def test_shutdown_releases_solo(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium"), make_stream(6, "Spotify")]))
    engine.toggle_solo(1)
    engine.audio.calls.clear()
    for part in ("meter", "focus", "playback", "midi"):
        getattr(engine, part).stop = lambda: None
    engine.shutdown()
    assert (6, False) in engine.audio.mutes()


# ---------------------------------------------------------------- recent apps / SELECT

def test_select_assigns_recently_stopped_app(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium"), make_stream(20, "Notifier")]))
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))  # notification sound ended
    assert [(x.name, live) for x, _age, live in engine.recent_streams()] == [("Helium", True), ("Notifier", False)]
    engine.assign_latest(4)
    assert engine.strips[4]["target"] == "apps"
    assert engine.strips[4]["apps"] == ["Notifier"]


def test_select_never_converts_device_strips(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium"), make_stream(6, "Discord")]))
    engine.assign_latest(0)
    engine.assign_latest(7)
    assert engine.strips[0]["target"] == "master"
    assert engine.strips[7]["target"] == "source"


# ---------------------------------------------------------------- LEDs

def test_mute_button_toggles_and_lights_led(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine.sent.clear()
    engine._handle_midi(mido.Message("note_on", note=17, velocity=127))  # M on strip 2
    assert engine.state[1].muted
    assert (5, True) in engine.audio.mutes()
    leds = {(m.note, m.velocity) for m in engine.sent if m.type == "note_on"}
    assert (17, 127) in leds
    engine._handle_midi(mido.Message("note_on", note=17, velocity=0))    # release: no toggle
    assert engine.state[1].muted


def test_activity_led_follows_levels(engine):
    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine.sent.clear()
    engine._on_levels({(1, 5): 0.5})
    assert engine.state[1].audible
    assert ("note_on", 25, 127) in {(m.type, m.note, m.velocity) for m in engine.sent}  # SELECT 2


def test_fader_positions_are_remembered(engine):
    engine._handle_midi(mido.Message("pitchwheel", channel=0, pitch=1000 - 8192))
    assert engine._fader_raw[0] == 1000
    assert engine.cfg["device"]["fader_positions"]["0"] == 1000
    engine.sent.clear()
    engine.release_faders()
    assert [(m.channel, m.pitch + 8192) for m in engine.sent if m.type == "pitchwheel"] == [(0, 1000)]


def test_connecting_never_sends_fader_positions(engine, qapp):
    """Sending saved positions on connect made the mixer blink and hold every fader at boot."""
    from PyQt6.QtCore import QEventLoop, QTimer

    engine._handle_midi(mido.Message("pitchwheel", channel=0, pitch=1000 - 8192))
    engine.sent.clear()
    engine._on_midi_status("SMC-Mixer-Master", True)
    loop = QEventLoop()
    QTimer.singleShot(400, loop.quit)
    loop.exec()
    assert not [m for m in engine.sent if m.type == "pitchwheel"]
    assert [m for m in engine.sent if m.type == "note_on"]  # LEDs are still synced
