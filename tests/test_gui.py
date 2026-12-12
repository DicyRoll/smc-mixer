# SPDX-License-Identifier: GPL-3.0-or-later
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QMouseEvent

from .conftest import make_snapshot, make_stream

L, NB, NM = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier


def _send(app, widget, kind, x, y, button=L, buttons=L):
    p = QPointF(x, y)
    app.sendEvent(widget, QMouseEvent(kind, p, widget.mapToGlobal(p), button, buttons, NM))


def test_knob_drags_without_jumping_and_double_click_resets(qapp):
    from smcmixer.gui import ResetDial

    dial = ResetDial(str)
    dial.setRange(-100, 100)
    dial.resize(52, 52)
    resets = []
    dial.reset.connect(lambda: (resets.append(1), dial.setValue(0)))

    _send(qapp, dial, QEvent.Type.MouseButtonPress, 40, 40)          # click off-centre: no jump
    assert dial.value() == 0
    for y in range(40, -1, -5):
        _send(qapp, dial, QEvent.Type.MouseMove, 40, y, NB, L)
    _send(qapp, dial, QEvent.Type.MouseButtonRelease, 40, 0, L, NB)
    assert dial.value() == 50                                         # 40 px up = 1/4 of 160 px span

    _send(qapp, dial, QEvent.Type.MouseButtonPress, 10, 10)
    _send(qapp, dial, QEvent.Type.MouseButtonRelease, 10, 10, L, NB)
    _send(qapp, dial, QEvent.Type.MouseButtonDblClick, 10, 10)
    _send(qapp, dial, QEvent.Type.MouseButtonRelease, 10, 10, L, NB)  # QDial used to jump back here
    assert resets == [1]
    assert dial.value() == 0


def test_main_window_builds_all_tabs(engine, qapp):
    from smcmixer.gui import MainWindow

    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    win = MainWindow(engine)
    win.show()
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        qapp.processEvents()
    mixer = win.tabs.widget(0)
    assert mixer.strips[1].desc.text() == "Helium"
    engine.toggle_solo(1)
    assert mixer.strips[1].solo.isChecked()
    assert mixer.strips[3].mute.text() == "Solo'd"
    win._quitting = True
    win.close()


def test_autostart_entry_quotes_paths(monkeypatch, tmp_path):
    from smcmixer import gui

    assert gui._desktop_quote("/usr/bin/smc-mixer") == "/usr/bin/smc-mixer"
    assert gui._desktop_quote("/home/me/My Apps/smc-mixer") == '"/home/me/My Apps/smc-mixer"'
    monkeypatch.setattr(gui, "AUTOSTART_FILE", tmp_path / "smc-mixer.desktop")
    monkeypatch.setattr(gui, "launch_command", lambda: ["/opt/x y/python", "/opt/x y/smc-mixer"])
    gui.set_autostart(True)
    text = (tmp_path / "smc-mixer.desktop").read_text()
    assert 'Exec="/opt/x y/python" "/opt/x y/smc-mixer" --hidden' in text
    assert gui.autostart_enabled()
    gui.set_autostart(False)
    assert not gui.autostart_enabled()


def test_strip_controls_editable_without_audio(engine, qapp):
    from smcmixer.gui import StripWidget

    engine._on_snapshot(make_snapshot([]))           # Spotify (strip 4) not playing
    w = StripWidget(engine, 3)
    assert w.slider.isEnabled() and w.dial.isEnabled() and w.mute.isEnabled()
    assert not w.out_combo.isEnabled()
    w.slider.setValue(250)
    engine.audio.calls.clear()
    engine._on_snapshot(make_snapshot([make_stream(9, "Spotify")]))
    assert any(c[0] == "set_stream_volume" and c[1] == 9 for c in engine.audio.calls)
