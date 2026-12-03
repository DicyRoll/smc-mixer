# SPDX-License-Identifier: GPL-3.0-or-later
import json

from smcmixer import config as cfgmod


def test_default_config_uses_daw_preset():
    cfg = cfgmod.default_config()
    assert cfg["device"]["ports"][0] == "SMC-Mixer-Master"
    assert cfg["device"]["led_port"] == "SMC-Mixer-Private"
    faders = [b for b in cfg["bindings"] if b["action"] == "volume"]
    assert [b["control"]["type"] for b in faders] == ["pb"] * cfgmod.NUM_STRIPS
    assert [b["control"]["ch"] for b in faders] == list(range(cfgmod.NUM_STRIPS))


def test_presets_only_use_known_actions_and_strips():
    for _label, make, device in cfgmod.PRESETS.values():
        assert set(device) == {"ports", "led_port"}
        for b in make():
            assert b["action"] in cfgmod.ACTIONS
            needs_strip = cfgmod.ACTIONS[b["action"]][1]
            assert (b["strip"] is not None) == needs_strip
            assert b["encoder"] in cfgmod.ENCODER_MODES


def test_daw_button_rows():
    by_note = {b["control"]["num"]: b for b in cfgmod.daw_bindings() if b["control"]["type"] == "note"}
    assert by_note[16]["action"] == "mute" and by_note[16]["led"]["num"] == 16    # M
    assert by_note[8]["action"] == "solo" and by_note[8]["led"]["num"] == 8       # S
    assert by_note[0]["action"] == "none" and by_note[0]["led"]                   # R: LED held off
    assert by_note[24]["action"] == "assign_latest"                               # SELECT
    assert all(by_note[n]["led"] for n in (91, 92, 93, 94))                       # transport LEDs


def test_normalize_fills_missing_and_migrates():
    cfg = cfgmod._normalize({"settings": {"fader_led": "pitchbend"},
                             "profiles": [{"name": "P", "strips": [{"label": "A"}]}],
                             "active_profile": 7})
    assert cfg["settings"]["fader_led"] == "off"            # removed mode falls back
    assert cfg["settings"]["level_meters"] is True           # new keys get defaults
    assert len(cfg["profiles"][0]["strips"]) == cfgmod.NUM_STRIPS
    assert cfg["profiles"][0]["strips"][0]["label"] == "A"
    assert cfg["profiles"][0]["strips"][0]["knob"] == "balance"
    assert cfg["active_profile"] == 0


def test_save_load_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", tmp_path / "config.json")
    cfg = cfgmod._normalize(cfgmod.default_config())
    cfg["profiles"][0]["strips"][2]["label"] = "Games"
    cfgmod.save(cfg)
    loaded, first_run = cfgmod.load()
    assert not first_run
    assert loaded["profiles"][0]["strips"][2]["label"] == "Games"
    assert json.loads((tmp_path / "config.json").read_text())["version"] == 1


def test_broken_config_is_backed_up(tmp_path, monkeypatch):
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(cfgmod, "NATIVMIX_DIR", tmp_path / "no-nativmix")
    (tmp_path / "config.json").write_text("{not json")
    cfg, first_run = cfgmod.load()
    assert first_run
    assert (tmp_path / "config.broken.json").exists()
    assert len(cfg["profiles"][0]["strips"]) == cfgmod.NUM_STRIPS


def test_dark_daw_preset_matches_daw_but_keeps_leds_off():
    daw, dark = cfgmod.daw_bindings(), cfgmod.daw_bindings_dark()
    strip = lambda bs: [{k: v for k, v in b.items() if k != "led"} for b in bs]  # noqa: E731
    assert strip(daw) == strip(dark)
    leds = [b["led"] for b in dark if b.get("led")]
    assert leds and all(led["on"] == 0 and led["off"] == 0 for led in leds)


def test_dark_preset_switch_turns_lit_leds_off(engine):
    from .conftest import make_snapshot, make_stream

    engine._on_snapshot(make_snapshot([make_stream(5, "Helium")]))
    engine.toggle_mute(1)
    engine.sent.clear()
    engine.set_bindings(cfgmod.daw_bindings_dark())
    engine.toggle_mute(1)
    engine.toggle_mute(1)
    assert engine.sent and all(m.velocity == 0 for m in engine.sent if m.type == "note_on")
