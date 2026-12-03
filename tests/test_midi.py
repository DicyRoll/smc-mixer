# SPDX-License-Identifier: GPL-3.0-or-later
import mido

from smcmixer.midi import control_label, led_message, normalize


def test_normalize_messages():
    assert normalize(mido.Message("control_change", channel=2, control=40, value=99)) == ("cc", 2, 40, 99, 127)
    assert normalize(mido.Message("note_on", note=16, velocity=127)) == ("note", 0, 16, 127, 127)
    assert normalize(mido.Message("note_off", note=16)) == ("note", 0, 16, 0, 127)
    assert normalize(mido.Message("pitchwheel", channel=3, pitch=-8192)) == ("pb", 3, 0, 0, 16383)
    assert normalize(mido.Message("pitchwheel", pitch=8191)) == ("pb", 0, 0, 16383, 16383)
    assert normalize(mido.Message("program_change", program=1)) is None


def test_led_messages_are_mackie_style():
    led = {"type": "note", "ch": 0, "num": 16, "on": 127, "off": 0}
    on, off = led_message(led, True), led_message(led, False)
    assert (on.type, on.note, on.velocity) == ("note_on", 16, 127)
    # "off" must be note_on with velocity 0: the SMC-Mixer ignores 0x80 note-off for LEDs
    assert (off.type, off.note, off.velocity) == ("note_on", 16, 0)
    cc = led_message({"type": "cc", "ch": 1, "num": 5, "on": 100, "off": 1}, True)
    assert (cc.type, cc.channel, cc.control, cc.value) == ("control_change", 1, 5, 100)


def test_control_label():
    assert control_label({"type": "cc", "ch": 0, "num": 40}) == "CC 40 ch1"
    assert control_label({"type": "note", "ch": 1, "num": 8}) == "Note 8 ch2"
    assert control_label({"type": "pb", "ch": 7, "num": 0}) == "Pitch bend ch8"
