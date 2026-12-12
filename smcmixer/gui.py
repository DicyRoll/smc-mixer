# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""PyQt6 user interface."""

from __future__ import annotations

import copy
import os
import shutil
import subprocess
import sys
from pathlib import Path

import mido
from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtDBus import QDBusConnection, QDBusInterface
from PyQt6.QtGui import QAction, QCloseEvent, QCursor, QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDial, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTabWidget, QToolButton, QToolTip, QVBoxLayout, QWidget,
)

from . import config as cfgmod
from .engine import STREAM_TARGETS, Engine, level_to_mcu
from .midi import CLIENT_NAME, control_label, describe

APP_NAME = "SMC Mixer Control"
LAUNCHER = Path(__file__).resolve().parent.parent / "smc-mixer"
AUTOSTART_FILE = Path.home() / ".config" / "autostart" / "smc-mixer.desktop"
LEGACY_SERVICES = ["app-nativmix.service", "midi-media.service"]


ICON_FILE = Path(__file__).resolve().parent / "data" / "smc-mixer.svg"


def app_icon() -> QIcon:
    if ICON_FILE.exists():
        return QIcon(str(ICON_FILE))
    for name in ("smc-mixer", "audio-volume-high", "multimedia-volume-control", "audio-card"):
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
    return QApplication.style().standardIcon(QApplication.style().StandardPixmap.SP_MediaVolume)


def small(label: QLabel) -> QLabel:
    f = label.font()
    f.setPointSizeF(max(7.0, f.pointSizeF() * 0.85))
    label.setFont(f)
    return label


def fill_combo(combo: QComboBox, items: list[tuple[str, object]], current=None):
    combo.blockSignals(True)
    combo.clear()
    for text, data in items:
        combo.addItem(text, data)
    if current is not None:
        idx = combo.findData(current)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    combo.blockSignals(False)


def sink_items(engine: Engine) -> list[tuple[str, str]]:
    return [(d.description, d.name) for d in engine.snap.sinks]


def hardware_ports(names: list[str]) -> list[str]:
    """Drop our own rtmidi clients and the ALSA loopback from a port list."""
    return [n for n in names if not n.startswith(("RtMidi", "Midi Through", CLIENT_NAME))]


def osd(text: str, icon: str = "audio-volume-high"):
    iface = QDBusInterface("org.kde.plasmashell", "/org/kde/osdService", "org.kde.osdService",
                           QDBusConnection.sessionBus())
    if iface.isValid():
        iface.call("showText", icon, text)


# ============================================================== Mixer tab

class ResetDial(QDial):
    """Knob turned by dragging up/down (no jump-to-click), with a live value tooltip.

    Double-click emits `reset`. QDial's own mouse handling is bypassed because it
    sets the value from the pointer position on release, which undid the reset.
    """
    reset = pyqtSignal()
    DRAG_PIXELS = 160  # vertical drag distance for the full range

    def __init__(self, fmt=None, parent=None):
        super().__init__(parent)
        self.fmt = fmt or str
        self._drag_y: float | None = None
        self._drag_v = 0
        self.valueChanged.connect(self._value_changed)
        self.setCursor(Qt.CursorShape.SizeVerCursor)

    def show_value(self):
        QToolTip.showText(QCursor.pos(), self.fmt(self.value()), self)

    def _value_changed(self, _v):
        if self.isSliderDown() or self.underMouse():
            self.show_value()

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(ev)
        self._drag_y, self._drag_v = ev.position().y(), self.value()
        self.setSliderDown(True)
        self.show_value()
        ev.accept()

    def mouseMoveEvent(self, ev):
        if self._drag_y is None:
            return
        span = self.maximum() - self.minimum()
        fine = 0.25 if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
        delta = (self._drag_y - ev.position().y()) * span / self.DRAG_PIXELS * fine
        self.setValue(round(self._drag_v + delta))
        ev.accept()

    def mouseReleaseEvent(self, ev):
        if self._drag_y is not None:
            self._drag_y = None
            self.setSliderDown(False)
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        self._drag_y = None
        self.setSliderDown(False)
        self.reset.emit()
        self.show_value()
        ev.accept()

    def wheelEvent(self, ev):
        super().wheelEvent(ev)
        self.show_value()


class StripWidget(QFrame):
    def __init__(self, engine: Engine, i: int, parent=None):
        super().__init__(parent)
        self.engine, self.i = engine, i
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(118)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        self.title = QLabel()
        f = self.title.font()
        f.setWeight(QFont.Weight.Bold)
        self.title.setFont(f)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kind = small(QLabel())
        self.kind.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.desc = small(QLabel())
        self.desc.setAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignTop)
        self.desc.setWordWrap(True)
        self.desc.setFixedHeight(self.desc.fontMetrics().lineSpacing() * 2 + 2)

        self.knob_caption = small(QLabel())
        self.knob_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dial = ResetDial(self._format_knob)
        self.dial.setFixedSize(QSize(52, 52))
        self.dial.setNotchesVisible(True)
        self.dial.valueChanged.connect(self._dial_moved)
        self.dial.reset.connect(self._dial_reset)
        self.out_combo = QComboBox()
        self.out_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.out_combo.setMinimumContentsLength(8)
        self.out_combo.activated.connect(self._output_chosen)

        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setRange(0, 1000)
        self.slider.setMinimumHeight(170)
        self.slider.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.slider.valueChanged.connect(self._slider_moved)
        self.vol = QLabel()
        self.vol.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.mute = QPushButton("Mute")
        self.mute.setCheckable(True)
        self.mute.setStyleSheet("QPushButton:checked { background-color: #c0392b; color: white; }")
        self.mute.clicked.connect(lambda: engine.toggle_mute(i))
        self.solo = QPushButton("Solo")
        self.solo.setCheckable(True)
        self.solo.setToolTip("Mute every other app strip (master and inputs are not affected)")
        self.solo.setStyleSheet("QPushButton:checked { background-color: #f1c40f; color: black; }")
        self.solo.clicked.connect(lambda: engine.toggle_solo(i))
        self.meter = QProgressBar()
        self.meter.setOrientation(Qt.Orientation.Vertical)
        self.meter.setRange(0, 120)
        self.meter.setTextVisible(False)
        self.meter.setFixedWidth(8)
        self.meter.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.meter.setStyleSheet("QProgressBar { border: 1px solid palette(mid); border-radius: 2px; }"
                                 "QProgressBar::chunk { background-color: #27ae60; }")
        self.edit = QPushButton("Edit…")
        self.edit.clicked.connect(self._edit)

        lay.addWidget(self.title)
        lay.addWidget(self.kind)
        lay.addWidget(self.desc)
        lay.addWidget(self.knob_caption)
        dial_row = QHBoxLayout()
        dial_row.addStretch()
        dial_row.addWidget(self.dial)
        dial_row.addStretch()
        lay.addLayout(dial_row)
        lay.addWidget(self.out_combo)
        slider_row = QHBoxLayout()
        slider_row.addStretch()
        slider_row.addWidget(self.slider)
        slider_row.addWidget(self.meter)
        slider_row.addStretch()
        lay.addLayout(slider_row, 1)
        lay.addWidget(self.vol)
        mrow = QHBoxLayout()
        mrow.setSpacing(4)
        mrow.addWidget(self.mute)
        mrow.addWidget(self.solo)
        lay.addLayout(mrow)
        lay.addWidget(self.edit)
        self.refresh()

    def refresh(self):
        e, i = self.engine, self.i
        s, st = e.strips[i], e.state[i]
        dot = "● " if st.active else ""
        self.title.setText(f"{dot}{s['label']}")
        self.title.setStyleSheet("color: #27ae60;" if st.active else "")
        self.title.setToolTip(s["label"])
        self.kind.setText(f"{i + 1} · {cfgmod.TARGETS.get(s['target'], s['target'])}")
        fm = self.desc.fontMetrics()
        self.desc.setText(fm.elidedText(st.desc, Qt.TextElideMode.ElideRight, max(60, self.desc.width() - 8) * 2 - 20))
        self.desc.setToolTip(st.desc + (f"\nOutput: {st.output}" if st.output else ""))
        enabled = s["target"] != "none"
        # Volume, balance and mute are kept per strip and applied when audio appears, so they stay
        # editable while nothing plays; the output picker needs something to move.
        for w in (self.slider, self.mute, self.dial):
            w.setEnabled(enabled)
        self.out_combo.setEnabled(enabled and st.available)

        self.slider.blockSignals(True)
        self.slider.setValue(round(e.volume_to_pos(st.volume) * 1000))
        self.slider.blockSignals(False)
        hint = "  ⇕" if e.settings.get("soft_takeover") and not st.picked and st.available else ""
        self.vol.setText(f"{round(st.volume * 100)}%{hint}")
        self.vol.setToolTip("Soft takeover: move the hardware fader to the current level to pick it up" if hint else "")
        self.mute.blockSignals(True)
        self.mute.setChecked(st.muted)
        self.mute.blockSignals(False)
        solo_muted = e.solo_muted(i)
        self.mute.setText("Solo'd" if solo_muted and not st.muted else "Mute")
        self.mute.setToolTip("Muted because another strip is soloed" if solo_muted else "")
        self.solo.setVisible(e.solo_eligible(i))
        self.solo.setChecked(i in e.soloed)
        self.solo.setEnabled(enabled)
        self.meter.setVisible(bool(e.settings.get("level_meters", True)))
        self.refresh_level()

        func = s.get("knob", "none")
        self.knob_caption.setText(f"Knob: {cfgmod.KNOB_FUNCS.get(func, func)}")
        show_dial = func in ("balance", "volume")
        self.dial.setVisible(show_dial)
        self.out_combo.setVisible(func == "output" and s["target"] in STREAM_TARGETS + ("master",))
        self.dial.blockSignals(True)
        if func == "balance":
            self.dial.setRange(-100, 100)
            self.dial.setValue(round(st.balance * 100))
            self.dial.setToolTip("Drag up/down (Shift = fine) · double-click: center")
        elif func == "volume":
            self.dial.setRange(0, 100)
            self.dial.setValue(round(e.volume_to_pos(st.volume) * 100))
            self.dial.setToolTip("Drag up/down (Shift = fine) · double-click: 100%")
        self.dial.blockSignals(False)
        if self.out_combo.isVisible():
            fill_combo(self.out_combo, sink_items(e), e.current_output(i))

    def refresh_level(self):
        st = self.engine.state[self.i]
        self.meter.setValue(level_to_mcu(st.level) * 10)

    def _slider_moved(self, v: int):
        self.engine.set_strip_volume(self.i, self.engine.pos_to_volume(v / 1000))

    def _dial_moved(self, v: int):
        func = self.engine.strips[self.i].get("knob")
        if func == "balance":
            self.engine.set_strip_balance(self.i, 0.0 if abs(v) < 4 else v / 100)
        elif func == "volume":
            self.engine.set_strip_volume(self.i, self.engine.pos_to_volume(v / 100))

    def _format_knob(self, v: int) -> str:
        func = self.engine.strips[self.i].get("knob")
        if func == "balance":
            if abs(v) < 4:
                return "Balance: center"
            return f"Balance: {'L' if v < 0 else 'R'} {abs(v)}%"
        if func == "volume":
            return f"Volume: {round(self.engine.pos_to_volume(v / 100) * 100)}%"
        return str(v)

    def _dial_reset(self):
        func = self.engine.strips[self.i].get("knob")
        if func == "balance":
            self.engine.set_strip_balance(self.i, 0.0)
        elif func == "volume":
            self.engine.set_strip_volume(self.i, 1.0)
        self.refresh()

    def _output_chosen(self, idx: int):
        name = self.out_combo.itemData(idx)
        if name:
            self.engine.set_strip_output(self.i, name)

    def _edit(self):
        dlg = StripDialog(self.engine, self.i, self)
        if dlg.exec():
            self.engine.update_strip(self.i, dlg.values())


class StripDialog(QDialog):
    def __init__(self, engine: Engine, i: int, parent=None):
        super().__init__(parent)
        self.engine, self.i = engine, i
        s = engine.strips[i]
        self.setWindowTitle(f"Strip {i + 1}")
        self.setMinimumWidth(440)
        form = QFormLayout(self)

        self.label = QLineEdit(s["label"])
        self.target = QComboBox()
        fill_combo(self.target, [(v, k) for k, v in cfgmod.TARGETS.items()], s["target"])
        self.target.currentIndexChanged.connect(self._update_visibility)

        self.device = QComboBox()
        self.device.setEditable(False)
        self._device_value = s["device"]

        self.apps = QListWidget()
        self.apps.addItems(s["apps"])
        self.apps.setMaximumHeight(120)
        self.app_pick = QComboBox()
        self.app_pick.setEditable(True)
        self.app_pick.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        recent = [x for x, _age, _live in engine.recent_streams()]
        running = sorted({x.name for x in recent} | {x.binary for x in recent if x.binary})
        self.app_pick.addItems(running)
        self.app_pick.setCurrentText("")
        self.app_pick.lineEdit().setPlaceholderText("App name or process (from list or type)")
        add = QPushButton("Add")
        add.clicked.connect(self._add_app)
        rm = QPushButton("Remove")
        rm.clicked.connect(lambda: [self.apps.takeItem(self.apps.row(it)) for it in self.apps.selectedItems()])
        app_row = QHBoxLayout()
        app_row.addWidget(self.app_pick, 1)
        app_row.addWidget(add)
        app_row.addWidget(rm)
        self.apps_box = QWidget()
        ab = QVBoxLayout(self.apps_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.addWidget(self.apps)
        ab.addLayout(app_row)

        self.knob = QComboBox()
        fill_combo(self.knob, [(v, k) for k, v in cfgmod.KNOB_FUNCS.items()], s.get("knob", "balance"))

        self.hint = small(QLabel())
        self.hint.setWordWrap(True)

        form.addRow("Label", self.label)
        form.addRow("Controls", self.target)
        form.addRow("Device", self.device)
        form.addRow("Applications", self.apps_box)
        form.addRow("Knob", self.knob)
        form.addRow(self.hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self._form = form
        self._update_visibility()

    def _add_app(self):
        name = self.app_pick.currentText().strip()
        if name and not self.apps.findItems(name, Qt.MatchFlag.MatchFixedString):
            self.apps.addItem(name)
        self.app_pick.setCurrentText("")

    def _update_visibility(self):
        t = self.target.currentData()
        self._form.setRowVisible(self.device, t in ("sink", "source"))
        self._form.setRowVisible(self.apps_box, t == "apps")
        if t in ("sink", "source"):
            devs = self.engine.snap.sinks if t == "sink" else self.engine.snap.sources
            items = [(d.description, d.name) for d in devs]
            if self._device_value and all(n != self._device_value for _, n in items):
                items.append((f"(not connected) {self._device_value}", self._device_value))
            fill_combo(self.device, items, self._device_value)
        hints = {
            "master": "Follows whatever output is currently the system default.",
            "other": "Every playing app that is not assigned to another strip (and not in Settings → Ignored apps).",
            "focused": "The app of the window you focus last that is producing audio (KDE only).",
            "apps": "Matched case-insensitively against the app name or process binary.",
            "source": "A microphone / input. Mute acts as a mic-mute.",
        }
        self.hint.setText(hints.get(t, ""))

    def values(self) -> dict:
        t = self.target.currentData()
        return {
            "label": self.label.text().strip() or f"Strip {self.i + 1}",
            "target": t,
            "device": (self.device.currentData() or "") if t in ("sink", "source") else "",
            "apps": [self.apps.item(r).text() for r in range(self.apps.count())] if t == "apps" else [],
            "knob": self.knob.currentData(),
        }


class MixerTab(QWidget):
    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        lay = QHBoxLayout(self)
        lay.setSpacing(6)
        self.strips = [StripWidget(engine, i) for i in range(cfgmod.NUM_STRIPS)]
        for w in self.strips:
            lay.addWidget(w)
        engine.snapshot_updated.connect(self.refresh)
        engine.config_changed.connect(self.refresh)
        engine.strip_updated.connect(lambda i: self.strips[i].refresh())
        engine.levels_updated.connect(lambda: [w.refresh_level() for w in self.strips])

    def refresh(self):
        for w in self.strips:
            w.refresh()


# =============================================================== Apps tab

class AppsTab(QWidget):
    COLS = ["Application", "Process", "Status", "Volume", "Output", "Strip"]

    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._key = None
        lay = QVBoxLayout(self)
        info = small(QLabel(f"Everything playing now or in the last {cfgmod.RECENT_APP_SECONDS} s (so short sounds "
                            "like notifications can be caught). Pick a strip to bind an app to a fader (stored by "
                            "app name, so it sticks when the app restarts), or move it to another output."))
        info.setWordWrap(True)
        lay.addWidget(info)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table)
        engine.snapshot_updated.connect(self.refresh)
        engine.config_changed.connect(self.refresh)
        self._tick = QTimer(self, interval=1000)
        self._tick.timeout.connect(self.refresh)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._tick.stop()

    def refresh(self):
        if not self.isVisible():
            self._key = None
            return
        e = self.engine
        rows = e.recent_streams()
        streams = [x for x, _age, _live in rows]
        live = {x.index for x, _age, is_live in rows if is_live}
        labels = tuple(f"{i + 1}: {s['label']}" for i, s in enumerate(e.strips))
        key = (tuple((x.index, x.name, x.sink, x.index in live, e.strip_for_stream(x)) for x in streams),
               tuple(d.name for d in e.snap.sinks), labels)
        if key != self._key:
            self._key = key
            self._rebuild(streams, labels, live)
        for r, (x, age, is_live) in enumerate(rows):
            if is_live:
                status = "Muted" if x.muted else ("Paused" if x.corked else "Playing")
            else:
                status = f"Stopped {int(age)} s ago"
            self.table.item(r, 2).setText(status)
            self.table.item(r, 3).setText(f"{round(x.volume * 100)}%")

    def _rebuild(self, streams, labels, live):
        e = self.engine
        self.table.setRowCount(len(streams))
        for r, x in enumerate(streams):
            icon = QIcon.fromTheme(x.icon or x.binary or x.name.lower())
            name = QTableWidgetItem(icon, x.name)
            name.setToolTip(x.media + (f"\nrole: {x.role}" if x.role else ""))
            self.table.setItem(r, 0, name)
            self.table.setItem(r, 1, QTableWidgetItem(f"{x.binary} ({x.pid})" if x.pid else x.binary))
            self.table.setItem(r, 2, QTableWidgetItem())
            self.table.setItem(r, 3, QTableWidgetItem())
            out = QComboBox()
            fill_combo(out, sink_items(e), next((d.name for d in e.snap.sinks if d.index == x.sink), None))
            out.activated.connect(lambda _i, c=out, idx=x.index: e.move_stream(idx, c.currentData()))
            out.setEnabled(x.index in live)
            self.table.setCellWidget(r, 4, out)
            strip = QComboBox()
            fill_combo(strip, [("— (Other apps)", None)] + [(lab, i) for i, lab in enumerate(labels)],
                       e.strip_for_stream(x))
            strip.activated.connect(lambda _i, c=strip, n=x.name: e.assign_app(n, c.currentData()))
            self.table.setCellWidget(r, 5, strip)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._key = None
        self._tick.start()
        self.refresh()


# =========================================================== Controls tab

class BindingDialog(QDialog):
    def __init__(self, engine: Engine, binding: dict | None, parent=None, learned=None):
        super().__init__(parent)
        self.engine = engine
        b = copy.deepcopy(binding) if binding else cfgmod.make_binding("cc", 0, "mute", 0)
        self.setWindowTitle("Control mapping")
        self.setMinimumWidth(460)
        form = QFormLayout(self)

        self.ctype = QComboBox()
        fill_combo(self.ctype, [("Control Change (CC)", "cc"), ("Note", "note"), ("Pitch bend", "pb")],
                   b["control"]["type"])
        self.ch = QSpinBox()
        self.ch.setRange(1, 16)
        self.ch.setValue(int(b["control"].get("ch", 0)) + 1)
        self.num = QSpinBox()
        self.num.setRange(0, 127)
        self.num.setValue(int(b["control"].get("num", 0)))
        self.learn = QPushButton("Learn")
        self.learn.setCheckable(True)
        self.learn.toggled.connect(self._learn_toggled)
        crow = QHBoxLayout()
        crow.addWidget(self.ctype, 1)
        crow.addWidget(QLabel("Ch"))
        crow.addWidget(self.ch)
        crow.addWidget(QLabel("#"))
        crow.addWidget(self.num)
        crow.addWidget(self.learn)
        self.ctype.currentIndexChanged.connect(self._update)

        self.action = QComboBox()
        fill_combo(self.action, [(v[0], k) for k, v in cfgmod.ACTIONS.items()], b["action"])
        self.action.currentIndexChanged.connect(self._update)
        self.strip = QComboBox()
        fill_combo(self.strip, [(f"{i + 1}: {s['label']}", i) for i, s in enumerate(engine.strips)],
                   b.get("strip") if b.get("strip") is not None else 0)
        self.arg = QComboBox()
        self.arg.setEditable(True)
        self._arg_value = b.get("arg", "")
        self.encoder = QComboBox()
        fill_combo(self.encoder, [(v, k) for k, v in cfgmod.ENCODER_MODES.items()], b.get("encoder", "absolute"))
        self.trigger = QComboBox()
        fill_combo(self.trigger, [(v, k) for k, v in cfgmod.TRIGGERS.items()], b.get("trigger", "press"))

        led = b.get("led") or cfgmod.make_led(0)
        self.led_box = QGroupBox("LED feedback (light this button's LED from app state)")
        self.led_box.setCheckable(True)
        self.led_box.setChecked(bool(b.get("led")))
        lg = QGridLayout(self.led_box)
        self.led_type = QComboBox()
        fill_combo(self.led_type, [("Note", "note"), ("CC", "cc")], led.get("type", "note"))
        self.led_ch = QSpinBox()
        self.led_ch.setRange(1, 16)
        self.led_ch.setValue(int(led.get("ch", 0)) + 1)
        self.led_num = QSpinBox()
        self.led_num.setRange(0, 127)
        self.led_num.setValue(int(led.get("num", 0)))
        self.led_on = QSpinBox()
        self.led_on.setRange(0, 127)
        self.led_on.setValue(int(led.get("on", 127)))
        self.led_off = QSpinBox()
        self.led_off.setRange(0, 127)
        self.led_off.setValue(int(led.get("off", 0)))
        test = QPushButton("Test (1 s)")
        test.clicked.connect(self._test_led)
        lg.addWidget(QLabel("Type"), 0, 0)
        lg.addWidget(self.led_type, 0, 1)
        lg.addWidget(QLabel("Ch"), 0, 2)
        lg.addWidget(self.led_ch, 0, 3)
        lg.addWidget(QLabel("#"), 0, 4)
        lg.addWidget(self.led_num, 0, 5)
        lg.addWidget(QLabel("On value"), 1, 0)
        lg.addWidget(self.led_on, 1, 1)
        lg.addWidget(QLabel("Off value"), 1, 2)
        lg.addWidget(self.led_off, 1, 3)
        lg.addWidget(test, 1, 4, 1, 2)
        self.led_hint = small(QLabel())
        self.led_hint.setWordWrap(True)
        lg.addWidget(self.led_hint, 2, 0, 1, 6)

        form.addRow("Control", crow)
        form.addRow("Action", self.action)
        form.addRow("Strip", self.strip)
        form.addRow("Argument", self.arg)
        form.addRow("Knob type", self.encoder)
        form.addRow("Trigger", self.trigger)
        form.addRow(self.led_box)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self._form = form
        if learned:
            self._apply_learned(learned)
        self._update()

    def _update(self):
        a = self.action.currentData()
        _, needs_strip, kind = cfgmod.ACTIONS[a]
        self._form.setRowVisible(self.strip, needs_strip)
        self._form.setRowVisible(self.encoder, a == "knob")
        self._form.setRowVisible(self.trigger, kind == "button")
        self.num.setEnabled(self.ctype.currentData() != "pb")
        args = {"media": cfgmod.MEDIA_ARGS,
                "profile": [str(n + 1) for n in range(len(self.engine.cfg["profiles"]))],
                "command": []}
        self._form.setRowVisible(self.arg, a in args)
        if a in args:
            cur = self.arg.currentText() or self._arg_value
            self.arg.clear()
            self.arg.addItems(args[a])
            self.arg.setCurrentText(cur if cur else (args[a][0] if args[a] else ""))
            hint = "Shell command, e.g. easyeffects -l Gaming" if a == "command" else ""
            self.arg.lineEdit().setPlaceholderText(hint)
        state = {"mute": "on while the strip is muted", "media": "on while media is playing",
                 "solo": "on while the strip is soloed", "none": "kept off",
                 "profile": "on while that profile is active",
                 "assign_latest": "on while the strip has audio activity (apps, outputs and inputs)",
                 "cycle_output": "on while the strip has a playing app"}.get(a, "on while the strip is active")
        self.led_hint.setText(f"LED is {state}. Find LED numbers with Device → LED finder.")

    def _learn_toggled(self, on: bool):
        if on:
            self.learn.setText("Move a control…")
            self.engine.start_learn(self._learned)
        else:
            self.learn.setText("Learn")
            self.engine.cancel_learn()

    def _learned(self, ev):
        self._apply_learned(ev)
        self.learn.blockSignals(True)
        self.learn.setChecked(False)
        self.learn.setText("Learn")
        self.learn.blockSignals(False)

    def _apply_learned(self, ev):
        t, ch, num, _, _ = ev
        fill_combo(self.ctype, [("Control Change (CC)", "cc"), ("Note", "note"), ("Pitch bend", "pb")], t)
        self.ch.setValue(ch + 1)
        self.num.setValue(num)
        self._update()

    def _led(self) -> dict:
        return cfgmod.make_led(self.led_num.value(), self.led_type.currentData(), self.led_ch.value() - 1,
                               self.led_on.value(), self.led_off.value())

    def _test_led(self):
        led = self._led()
        if not self.engine.send_raw_led(led, True):
            QMessageBox.warning(self, APP_NAME, "Controller not connected (or it has no MIDI output).")
            return
        QTimer.singleShot(1000, lambda: (self.engine.send_raw_led(led, False), self.engine.sync_leds(force=True)))

    def done(self, r):
        self.engine.cancel_learn()
        super().done(r)

    def value(self) -> dict:
        a = self.action.currentData()
        _, needs_strip, _ = cfgmod.ACTIONS[a]
        t = self.ctype.currentData()
        return {
            "control": {"type": t, "ch": self.ch.value() - 1, "num": 0 if t == "pb" else self.num.value()},
            "action": a,
            "strip": self.strip.currentData() if needs_strip else None,
            "arg": self.arg.currentText().strip() if self._form.isRowVisible(self.arg) else "",
            "encoder": self.encoder.currentData(),
            "trigger": self.trigger.currentData(),
            "led": self._led() if self.led_box.isChecked() else None,
        }


class ControlsTab(QWidget):
    COLS = ["Control", "Action", "Strip", "Argument", "LED"]

    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        lay = QHBoxLayout(self)

        left = QVBoxLayout()
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._edit)
        left.addWidget(self.table)
        btns = QHBoxLayout()
        for text, fn in (("Learn && add…", self._learn_add), ("Add…", self._add), ("Edit…", self._edit),
                         ("Duplicate", self._dup), ("Delete", self._delete)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            btns.addWidget(b)
        presets = QPushButton("Load preset ▾")
        pmenu = QMenu(presets)
        for key, (label, *_rest) in cfgmod.PRESETS.items():
            pmenu.addAction(label, lambda k=key: self._load_preset(k))
        presets.setMenu(pmenu)
        btns.addWidget(presets)
        btns.addStretch()
        left.addLayout(btns)
        lay.addLayout(left, 3)

        right = QVBoxLayout()
        right.addWidget(QLabel("MIDI monitor"))
        self.monitor = QPlainTextEdit()
        self.monitor.setReadOnly(True)
        self.monitor.setMaximumBlockCount(400)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.monitor.setFont(mono)
        right.addWidget(self.monitor)
        mrow = QHBoxLayout()
        self.pause = QCheckBox("Pause")
        clear = QPushButton("Clear")
        clear.clicked.connect(self.monitor.clear)
        mrow.addWidget(self.pause)
        mrow.addStretch()
        mrow.addWidget(clear)
        right.addLayout(mrow)
        hint = small(QLabel("Press any button / move any control to see what it sends and what it is mapped to."))
        hint.setWordWrap(True)
        right.addWidget(hint)
        lay.addLayout(right, 2)

        self._learn_wait: QMessageBox | None = None
        engine.midi_event.connect(self._on_event)
        engine.config_changed.connect(self.refresh)
        self.refresh()

    def _strip_name(self, i):
        if i is None:
            return ""
        return f"{i + 1}: {self.engine.strips[i]['label']}"

    def refresh(self):
        bs = self.engine.cfg["bindings"]
        self.table.setRowCount(len(bs))
        for r, b in enumerate(bs):
            led = b.get("led")
            cells = [control_label(b["control"]), cfgmod.ACTIONS.get(b["action"], (b["action"],))[0],
                     self._strip_name(b.get("strip")), b.get("arg", ""),
                     f"{control_label(led)} ({led['on']}/{led['off']})" if led else ""]
            for c, text in enumerate(cells):
                self.table.setItem(r, c, QTableWidgetItem(text))

    def _on_event(self, ev):
        if self.pause.isChecked() or not self.isVisible():
            return
        t, ch, num, _, _ = ev
        hits = self.engine._index.get((t, ch, num), [])
        mapped = ", ".join(cfgmod.ACTIONS.get(b["action"], (b["action"],))[0] +
                           (f" [{b['strip'] + 1}]" if b.get("strip") is not None else "") for b in hits)
        self.monitor.appendPlainText(f"{describe(ev)}  → {mapped or '(unmapped)'}")

    def _set(self, bindings):
        self.engine.set_bindings(bindings)

    def _row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _add(self, learned=None):
        dlg = BindingDialog(self.engine, None, self, learned=learned if isinstance(learned, tuple) else None)
        if dlg.exec():
            self._set(self.engine.cfg["bindings"] + [dlg.value()])
            self.table.selectRow(self.table.rowCount() - 1)

    def _learn_add(self):
        box = QMessageBox(QMessageBox.Icon.Information, APP_NAME,
                          "Move a fader / knob or press a button on the mixer…",
                          QMessageBox.StandardButton.Cancel, self)
        self._learn_wait = box

        def got(ev):
            box.done(1)
            QTimer.singleShot(0, lambda: self._add(ev))

        self.engine.start_learn(got)
        if box.exec() != 1:
            self.engine.cancel_learn()

    def _edit(self, *_):
        r = self._row()
        if r < 0:
            return
        bs = copy.deepcopy(self.engine.cfg["bindings"])
        dlg = BindingDialog(self.engine, bs[r], self)
        if dlg.exec():
            bs[r] = dlg.value()
            self._set(bs)
            self.table.selectRow(r)

    def _dup(self):
        r = self._row()
        if r >= 0:
            bs = copy.deepcopy(self.engine.cfg["bindings"])
            bs.insert(r + 1, copy.deepcopy(bs[r]))
            self._set(bs)
            self.table.selectRow(r + 1)

    def _delete(self):
        r = self._row()
        if r >= 0:
            bs = copy.deepcopy(self.engine.cfg["bindings"])
            del bs[r]
            self._set(bs)

    def _load_preset(self, key: str):
        label, fn, device = cfgmod.PRESETS[key]
        if QMessageBox.question(self, APP_NAME, f"Replace all control mappings with:\n{label}?\n\n"
                                "Strips (apps, devices) are kept; the hardware mapping and the MIDI "
                                "port settings change.") == QMessageBox.StandardButton.Yes:
            self._set(fn())
            self.engine.set_ports(device["ports"])
            self.engine.set_led_port(device["led_port"])


# ============================================================= Device tab

class DeviceTab(QWidget):
    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        lay = QVBoxLayout(self)

        conn = QGroupBox("Connection")
        cf = QFormLayout(conn)
        self.status = QLabel()
        self.ports = QLineEdit(", ".join(engine.cfg["device"]["ports"]))
        apply = QPushButton("Apply")
        apply.clicked.connect(self._apply_ports)
        reconnect = QPushButton("Reconnect")
        reconnect.clicked.connect(engine.midi.reconnect)
        default = QPushButton("Default")
        default.setToolTip("Restore the default port match (USB first, then Bluetooth)")
        default.clicked.connect(self._default_ports)
        prow = QHBoxLayout()
        prow.addWidget(self.ports, 1)
        prow.addWidget(default)
        prow.addWidget(apply)
        prow.addWidget(reconnect)
        self.available = small(QLabel())
        self.available.setWordWrap(True)
        self.available.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cf.addRow("Status", self.status)
        cf.addRow("Port name match\n(first found wins)", prow)
        self.led_port = QComboBox()
        self.led_port.activated.connect(self._led_port_chosen)
        cf.addRow("LED output port", self.led_port)
        cf.addRow("Available inputs", self.available)
        lay.addWidget(conn)

        ledg = QGroupBox("LED finder")
        lg = QGridLayout(ledg)
        info = small(QLabel(
            "In DAW mode the SMC-Mixer sends on its 'Master' port and lights its LEDs from notes on "
            "channel 1 received on its 'Private' port (REC 0–7, SOLO 8–15, MUTE 16–23, SELECT 24–31, "
            "play 94). In CC mode it handles the LEDs itself. The sweep lights one number at a time so "
            "you can find other LEDs."))
        info.setWordWrap(True)
        lg.addWidget(info, 0, 0, 1, 8)
        self.ltype = QComboBox()
        fill_combo(self.ltype, [("Note", "note"), ("CC", "cc")])
        self.lch = QSpinBox()
        self.lch.setRange(1, 16)
        self.lnum = QSpinBox()
        self.lnum.setRange(0, 127)
        self.lnum.setValue(16)
        self.lval = QSpinBox()
        self.lval.setRange(0, 127)
        self.lval.setValue(127)
        on = QPushButton("Send ON")
        on.clicked.connect(lambda: self._send(True))
        off = QPushButton("Send OFF")
        off.clicked.connect(lambda: self._send(False))
        for col, w in enumerate((QLabel("Type"), self.ltype, QLabel("Ch"), self.lch, QLabel("#"), self.lnum,
                                 QLabel("Value"), self.lval)):
            lg.addWidget(w, 1, col)
        lg.addWidget(on, 2, 0, 1, 2)
        lg.addWidget(off, 2, 2, 1, 2)
        self.sweep_btn = QPushButton("Start sweep")
        self.sweep_btn.setCheckable(True)
        self.sweep_btn.toggled.connect(self._sweep_toggled)
        self.sweep_speed = QSpinBox()
        self.sweep_speed.setRange(100, 3000)
        self.sweep_speed.setSingleStep(100)
        self.sweep_speed.setValue(700)
        self.sweep_speed.setSuffix(" ms")
        alloff = QPushButton("All off")
        alloff.clicked.connect(self._all_off)
        lg.addWidget(self.sweep_btn, 2, 4, 1, 2)
        lg.addWidget(self.sweep_speed, 2, 6)
        lg.addWidget(alloff, 2, 7)
        self.sweep_label = QLabel()
        f = self.sweep_label.font()
        f.setPointSizeF(f.pointSizeF() * 1.6)
        f.setWeight(QFont.Weight.Bold)
        self.sweep_label.setFont(f)
        lg.addWidget(self.sweep_label, 3, 0, 1, 8)
        lay.addWidget(ledg)

        fled = QGroupBox("Fader LEDs (audio activity) — experimental")
        fg = QGridLayout(fled)
        finfo = small(QLabel(
            "Diagnostics. Pitch-bend feedback makes the LED above a fader blink, but the mixer then also holds "
            "that fader until it reaches the sent position (soft takeover), so it is not used for activity: "
            "the SELECT button LEDs show audio activity steadily instead. 'Pitch-bend: OFF' releases a fader."))
        finfo.setWordWrap(True)
        fg.addWidget(finfo, 0, 0, 1, 6)
        self.fstrip = QSpinBox()
        self.fstrip.setRange(1, cfgmod.NUM_STRIPS)
        fg.addWidget(QLabel("Fader"), 1, 0)
        fg.addWidget(self.fstrip, 1, 1)
        for col, (text, mode, on) in enumerate((("Pitch-bend: ON", "pitchbend", True),
                                                ("Pitch-bend: OFF", "pitchbend", False),
                                                ("Meter: full", "pressure", True),
                                                ("Meter: zero", "pressure", False))):
            b = QPushButton(text)
            b.clicked.connect(lambda _c, m=mode, o=on: self._fader_led_test(m, o))
            fg.addWidget(b, 2 + col // 2, 2 * (col % 2), 1, 2)
        self.fmode = QComboBox()
        fill_combo(self.fmode, [(v, k) for k, v in cfgmod.FADER_LED_MODES.items()],
                   engine.settings.get("fader_led", "off"))
        self.fmode.activated.connect(lambda _i: engine.update_settings({"fader_led": self.fmode.currentData()}))
        fg.addWidget(QLabel("Show audio activity with"), 4, 0, 1, 2)
        fg.addWidget(self.fmode, 4, 2, 1, 4)
        release = QPushButton("Release all faders")
        release.setToolTip("Send every fader its last reported position, to stop blinking left over from "
                           "these tests (a fader you moved since then keeps blinking until moved again)")
        release.clicked.connect(self._release_faders)
        fg.addWidget(release, 2, 4, 2, 2)
        self.fresult = small(QLabel())
        fg.addWidget(self.fresult, 5, 0, 1, 6)
        lay.addWidget(fled)
        lay.addStretch()

        self._sweep = QTimer(self)
        self._sweep.timeout.connect(self._sweep_step)
        self._sweep_n = 0
        engine.midi_status.connect(self._status)
        self._status(engine.midi_port or "Waiting for controller…", engine.midi_connected)

    def showEvent(self, ev):
        super().showEvent(ev)
        try:
            names = hardware_ports(mido.get_input_names())
        except Exception as e:
            names = [f"error: {e}"]
        self.available.setText("\n".join(names) or "(none)")
        self._fill_led_ports()

    def _fill_led_ports(self):
        try:
            outs = hardware_ports(mido.get_output_names())
        except Exception:
            outs = []
        cur = self.engine.cfg["device"].get("led_port", "")
        items = [("Same port as input", "")]
        for n in outs:
            pattern = n.rsplit(" ", 1)[0].split(":", 1)[-1]  # drop client prefix and "28:1" suffix
            if all(pattern != d for _, d in items):
                items.append((pattern, pattern))
        if cur and all(cur != d for _, d in items):
            items.append((f"{cur} (not connected)", cur))
        fill_combo(self.led_port, items, cur)

    def _led_port_chosen(self, idx: int):
        self.engine.set_led_port(self.led_port.itemData(idx) or "")

    def _status(self, text, ok):
        self.status.setText(("🟢 " if ok else "🔴 ") + text)

    def _apply_ports(self):
        ports = [p.strip() for p in self.ports.text().split(",") if p.strip()]
        if ports:
            self.engine.set_ports(ports)

    def _release_faders(self):
        if not self.engine.midi_connected:
            self.fresult.setText("Not sent: controller not connected")
            return
        self.engine.release_faders()
        self.fresult.setText("Sent every fader its last reported position")

    def _fader_led_test(self, mode: str, on: bool):
        i = self.fstrip.value() - 1
        ok = self.engine.send_fader_led(i, on, mode)
        text = (f"Sent {mode} {'ON' if on else 'OFF'} to fader {i + 1}" if ok else
                "Not sent: controller not connected, or fader is not a pitch-bend control (DAW mode)")
        if ok and mode == "pitchbend" and not on and not self.engine.fader_position_known(i):
            text += (" — position of this fader not known yet (guessed from its volume): "
                     "move the fader once, then OFF will work")
        self.fresult.setText(text)

    def _default_ports(self):
        daw = any(b["control"]["type"] == "pb" for b in self.engine.cfg["bindings"])
        device = cfgmod.PRESETS["daw" if daw else "cc"][2]
        self.ports.setText(", ".join(device["ports"]))
        self._apply_ports()
        self.engine.set_led_port(device["led_port"])
        self._fill_led_ports()

    def _led(self, num=None, val=None):
        return {"type": self.ltype.currentData(), "ch": self.lch.value() - 1,
                "num": self.lnum.value() if num is None else num,
                "on": self.lval.value() if val is None else val, "off": 0}

    def _send(self, on: bool):
        if not self.engine.send_raw_led(self._led(), on):
            self.sweep_label.setText("Controller not connected")

    def _all_off(self):
        for n in range(128):
            self.engine.send_raw_led(self._led(num=n), False)
        self.engine.sync_leds(force=True)

    def _sweep_toggled(self, on: bool):
        if on:
            self._sweep_n = 0
            self.sweep_btn.setText("Stop sweep")
            for n in range(128):
                self.engine.send_raw_led(self._led(num=n), False)
            self._sweep.start(self.sweep_speed.value())
            self._sweep_step()
        else:
            self._sweep.stop()
            self.sweep_btn.setText("Start sweep")
            self.engine.send_raw_led(self._led(num=max(0, self._sweep_n - 1)), False)
            self.engine.sync_leds(force=True)

    def _sweep_step(self):
        n = self._sweep_n
        if n > 0:
            self.engine.send_raw_led(self._led(num=n - 1), False)
        if n > 127:
            self.sweep_btn.setChecked(False)
            self.sweep_label.setText("Sweep finished")
            return
        self.engine.send_raw_led(self._led(num=n), True)
        kind = "Note" if self.ltype.currentData() == "note" else "CC"
        self.sweep_label.setText(f"Lit: {kind} {n}")
        self.lnum.setValue(n)
        self._sweep_n += 1

    def hideEvent(self, ev):
        super().hideEvent(ev)
        if self.sweep_btn.isChecked():
            self.sweep_btn.setChecked(False)


# =========================================================== Settings tab

def autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def _desktop_quote(arg: str) -> str:
    if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'


def launch_command() -> list[str]:
    """How to start this copy of the app: the checkout launcher, the installed command, or -m."""
    if LAUNCHER.exists():
        return [sys.executable, str(LAUNCHER)]
    beside = Path(sys.executable).parent / "smc-mixer"  # installed into a venv
    installed = str(beside) if beside.exists() else shutil.which("smc-mixer")
    if installed:
        return [installed]
    return [sys.executable, "-m", "smcmixer"]


def set_autostart(on: bool):
    if on:
        exec_line = " ".join(_desktop_quote(a) for a in [*launch_command(), "--hidden"])
        AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART_FILE.write_text(
            "[Desktop Entry]\nType=Application\nName=SMC Mixer Control\n"
            f"Exec={exec_line}\nIcon={ICON_FILE if ICON_FILE.exists() else 'smc-mixer'}\n"
            "X-GNOME-Autostart-enabled=true\n")
    elif AUTOSTART_FILE.exists():
        AUTOSTART_FILE.unlink()


# Tools this app replaced. While they run they fight over the same app volumes
# (NativMix re-applies its own volume to Helium etc. within milliseconds).
LEGACY_TOOLS = {"app-nativmix.service": ("NativMix", "nativmix"),
                "midi-media.service": ("midi-media.sh", "midi-media.sh")}


def _process_running(name: str) -> bool:
    """True if a process runs `name` as its program or as the script given to an interpreter."""
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = cmdline.read_bytes().decode(errors="ignore").split("\0")[:2]
        except OSError:
            continue
        if any(os.path.basename(a) == name for a in argv):
            return True
    return False


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def legacy_status() -> dict[str, dict]:
    """{service: {"name", "running", "enabled"}} for replaced tools that are running or enabled."""
    out = {}
    have_systemctl = bool(shutil.which("systemctl"))
    for svc, (name, needle) in LEGACY_TOOLS.items():
        running = _process_running(needle)
        enabled = have_systemctl and _systemctl("is-enabled", svc).stdout.strip() == "enabled"
        if running or enabled:
            out[svc] = {"name": name, "running": running, "enabled": enabled}
    return out


def legacy_running() -> list[str]:
    return [svc for svc, st in legacy_status().items() if st["running"]]


def disable_legacy() -> list[str]:
    """Stop + disable the replaced tools; returns human-readable problems (empty = success)."""
    problems = []
    for svc in legacy_status():
        r = _systemctl("disable", "--now", svc)
        if r.returncode != 0:
            problems.append(f"{svc}: {r.stderr.strip() or r.stdout.strip()}")
    for st in legacy_status().values():
        what = " and ".join(x for x, on in (("still running", st["running"]), ("still enabled", st["enabled"])) if on)
        problems.append(f"{st['name']} is {what}" + (" (started outside systemd? close it manually)"
                                                     if st["running"] and not st["enabled"] else ""))
    return problems


def describe_legacy(status: dict[str, dict]) -> str:
    parts = []
    for st in status.values():
        flags = [x for x, on in (("running", st["running"]), ("starts at login", st["enabled"])) if on]
        parts.append(f"{st['name']} ({', '.join(flags)})")
    return ", ".join(parts)


class SettingsTab(QWidget):
    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        s = engine.settings
        lay = QVBoxLayout(self)

        self.legacy = QGroupBox("Previous tools still active")
        lgl = QVBoxLayout(self.legacy)
        self.legacy_label = QLabel()
        self.legacy_label.setWordWrap(True)
        legacy_btn = QPushButton("Stop and disable them")
        legacy_btn.clicked.connect(self._disable_legacy)
        lgl.addWidget(self.legacy_label)
        lgl.addWidget(legacy_btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.legacy)
        self._check_legacy()

        beh = QGroupBox("Behaviour")
        form = QFormLayout(beh)
        self.curve = QDoubleSpinBox()
        self.curve.setRange(0.5, 3.0)
        self.curve.setSingleStep(0.1)
        self.curve.setValue(float(s.get("curve", 1.0)))
        self.curve.valueChanged.connect(lambda v: self._set("curve", round(v, 2)))
        form.addRow("Fader curve (1.0 = same as KDE volume slider, >1 = finer at low volume)", self.curve)
        self.soft = self._check(form, "soft_takeover",
                                "Soft takeover: ignore a fader until it reaches the current volume "
                                "(prevents jumps after volume changed elsewhere)")
        self.enforce = self._check(form, "enforce_volume",
                                   "Apply the strip's volume/mute to apps when they start playing")
        self.focus = self._check(form, "focus_tracking", "Track focused window (for 'Focused window' strips, KDE)")
        self.osd = self._check(form, "osd", "Show on-screen messages (profile / output changes)", default=True)
        self._check(form, "level_meters", "Measure audio levels (strip meters, activity LEDs)", default=True)
        self.ignored = QLineEdit(", ".join(s.get("ignored_apps", [])))
        self.ignored.editingFinished.connect(
            lambda: self._set("ignored_apps", [a.strip() for a in self.ignored.text().split(",") if a.strip()]))
        form.addRow("Ignored apps (never in 'Other apps')", self.ignored)
        lay.addWidget(beh)

        win = QGroupBox("Window && startup")
        wf = QFormLayout(win)
        self._check(wf, "start_hidden", "Start hidden in the system tray")
        self._check(wf, "close_to_tray", "Closing the window keeps the mixer running in the tray")
        self.autostart = QCheckBox("Start automatically when I log in")
        self.autostart.setChecked(autostart_enabled())
        self.autostart.toggled.connect(set_autostart)
        wf.addRow(self.autostart)
        lay.addWidget(win)

        path = small(QLabel(f"Config file: {cfgmod.CONFIG_FILE}"))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(path)
        lay.addStretch()

    def _check(self, form, key, text, default=False) -> QCheckBox:
        cb = QCheckBox(text)
        cb.setChecked(bool(self.engine.settings.get(key, default)))
        cb.toggled.connect(lambda v: self._set(key, v))
        form.addRow(cb)
        return cb

    def _set(self, key, value):
        self.engine.update_settings({key: value})
        if key in ("curve", "soft_takeover", "level_meters"):
            self.engine.snapshot_updated.emit()

    def _check_legacy(self):
        status = legacy_status()
        self.legacy.setVisible(bool(status))
        self.legacy_label.setText(
            "These tools also control app volumes and the mixer, and override what this app sets: "
            + describe_legacy(status) + ".")

    def _disable_legacy(self):
        problems = disable_legacy()
        if problems:
            QMessageBox.warning(self, APP_NAME, "Could not fully disable the previous tools:\n\n" +
                                "\n".join(problems))
        self._check_legacy()


# ============================================================ Main window

class MainWindow(QMainWindow):
    def __init__(self, engine: Engine):
        super().__init__()
        self.engine = engine
        self._quitting = False
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1120, 600)

        central = QWidget()
        v = QVBoxLayout(central)
        top = QHBoxLayout()
        top.addWidget(QLabel("Profile"))
        self.profile = QComboBox()
        self.profile.setMinimumWidth(160)
        self.profile.activated.connect(lambda i: engine.switch_profile(i))
        top.addWidget(self.profile)
        for text, tip, fn in (("+", "New profile (copy of current)", self._new_profile),
                              ("✎", "Rename profile", self._rename_profile),
                              ("🗑", "Delete profile", self._delete_profile)):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            top.addWidget(b)
        top.addStretch()
        self.midi_label = QLabel()
        self.audio_label = QLabel()
        top.addWidget(self.midi_label)
        top.addSpacing(12)
        top.addWidget(self.audio_label)
        v.addLayout(top)

        self.legacy_banner = QFrame()
        self.legacy_banner.setStyleSheet("QFrame { background-color: #e67e22; border-radius: 4px; }"
                                         "QLabel { color: black; }")
        bl = QHBoxLayout(self.legacy_banner)
        bl.setContentsMargins(8, 4, 8, 4)
        self.legacy_text = QLabel()
        self.legacy_text.setWordWrap(True)
        fix = QPushButton("Stop and disable them")
        fix.clicked.connect(self._fix_legacy)
        bl.addWidget(self.legacy_text, 1)
        bl.addWidget(fix)
        self.legacy_banner.hide()
        v.addWidget(self.legacy_banner)
        self._legacy_timer = QTimer(self, interval=30000)
        self._legacy_timer.timeout.connect(self._check_legacy)
        self._legacy_timer.start()
        QTimer.singleShot(1500, self._check_legacy)

        self.tabs = QTabWidget()
        self.tabs.addTab(MixerTab(engine), "Mixer")
        self.tabs.addTab(AppsTab(engine), "Apps")
        self.tabs.addTab(ControlsTab(engine), "Controls")
        self.tabs.addTab(DeviceTab(engine), "Device")
        self.tabs.addTab(SettingsTab(engine), "Settings")
        v.addWidget(self.tabs)
        self.setCentralWidget(central)

        engine.profiles_changed.connect(self._fill_profiles)
        engine.midi_status.connect(self._midi_status)
        engine.audio_status.connect(self._audio_status)
        engine.message.connect(self._message)
        engine.toggle_window_requested.connect(self.toggle_visible)
        engine.midi_event.connect(self._mode_hint)
        self._last_hint = 0.0
        self._fill_profiles()
        self._midi_status("Waiting for controller…", False)
        self._audio_status("Connecting to audio…", False)

        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            self.tray.setToolTip(APP_NAME)
            self.tray_menu = QMenu()
            self.tray_menu.aboutToShow.connect(self._build_tray_menu)
            self.tray.setContextMenu(self.tray_menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()

    # -- replaced tools
    def _check_legacy(self):
        status = legacy_status()
        running = {k: v for k, v in status.items() if v["running"]}
        self.legacy_banner.setVisible(bool(running))
        if running:
            self.legacy_text.setText("⚠ " + describe_legacy(status) + " — these override the volumes set "
                                     "here (faders move in this window but the app volume snaps back).")

    def _fix_legacy(self):
        problems = disable_legacy()
        if problems:
            QMessageBox.warning(self, APP_NAME, "Could not fully disable the previous tools:\n\n" +
                                "\n".join(problems))
        self._check_legacy()

    # -- profiles
    def _fill_profiles(self):
        fill_combo(self.profile, [(p["name"], i) for i, p in enumerate(self.engine.cfg["profiles"])],
                   self.engine.cfg["active_profile"])

    def _new_profile(self):
        name, ok = QInputDialog.getText(self, APP_NAME, "New profile name (copies the current one):")
        if ok and name.strip():
            self.engine.add_profile(name.strip())

    def _rename_profile(self):
        name, ok = QInputDialog.getText(self, APP_NAME, "Profile name:", text=self.engine.profile["name"])
        if ok and name.strip():
            self.engine.rename_profile(name.strip())

    def _delete_profile(self):
        if len(self.engine.cfg["profiles"]) <= 1:
            return
        if QMessageBox.question(self, APP_NAME, f"Delete profile '{self.engine.profile['name']}'?") \
                == QMessageBox.StandardButton.Yes:
            self.engine.delete_profile()

    # -- status
    def _midi_status(self, text, ok):
        short = text.rsplit(" ", 1)[0].split(":", 1)[-1] if ok else text
        self.midi_label.setText(("🟢 Mixer: " if ok else "🔴 ") + short)
        self.midi_label.setToolTip(text)

    def _audio_status(self, text, ok):
        self.audio_label.setText(("🟢 " if ok else "🔴 ") + ("Audio" if ok else text))

    def _mode_hint(self, ev):
        import time
        t, ch, num, _, _ = ev
        if self.engine._index.get((t, ch, num)) or time.monotonic() - self._last_hint < 30:
            return
        kinds = {b["control"]["type"] for b in self.engine.cfg["bindings"] if b["action"] == "volume"}
        if t == "pb" and "pb" not in kinds:
            text = "The mixer is in DAW mode: load Controls → Load preset → DAW mode"
        elif t == "cc" and 40 <= num <= 47 and "cc" not in kinds:
            text = "The mixer is in CC mode: load Controls → Load preset → Factory CC mode"
        else:
            return
        self._last_hint = time.monotonic()
        self.statusBar().showMessage(text, 10000)

    def _message(self, text):
        self.statusBar().showMessage(text, 4000)
        if self.engine.settings.get("osd", True) and not self.isActiveWindow():
            osd(text)

    # -- tray / window
    def _build_tray_menu(self):
        m = self.tray_menu
        m.clear()
        m.addAction("Show / hide", self.toggle_visible)
        pm = m.addMenu("Profile")
        for i, p in enumerate(self.engine.cfg["profiles"]):
            act = QAction(p["name"], pm, checkable=True, checked=i == self.engine.cfg["active_profile"])
            act.triggered.connect(lambda _c, n=i: self.engine.switch_profile(n))
            pm.addAction(act)
        m.addSeparator()
        m.addAction("Quit", self.quit)

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_visible()

    def toggle_visible(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_and_raise()

    def show_and_raise(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit(self):
        self._quitting = True
        QApplication.instance().quit()

    def closeEvent(self, ev: QCloseEvent):
        if not self._quitting and self.tray and self.engine.settings.get("close_to_tray", True):
            self.hide()
            ev.ignore()
            return
        self._quitting = True
        ev.accept()
        QApplication.instance().quit()
