"""Tests for the line-in, TV autoplay and sound settings (SoCo v0.34.0 or later)."""

import json
from types import SimpleNamespace

import pytest

from soco_cli import action_catalogue, api, speaker_settings, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


class FakeSpeaker:
    """Keeps settings in the same form as SoCo."""

    is_coordinator = True

    def __init__(self, name="Kitchen", line_in=True, soundbar=False, height=True):
        self.player_name = name
        self.uid = "RINCON_" + name
        self.features = {
            "RCA_LINE_IN": False,
            "35MM_LINE_IN": line_in,
            "USB_LINEIN": False,
            "INTERNAL_LINEIN": False,
            "HEIGHT_CHANNEL_TUNING": height,
        }
        self.is_soundbar = soundbar
        self.all_zones = [self]
        self.line_in_level = (4, 4)
        self.line_in_attributes = ("CD Player", "AudioComponent")
        self.height_channel_level = 0 if height else None
        self.sub_polarity = False
        self.trueplay = False
        self.has_ht_control = soundbar
        self.ir_repeater_enabled = False if soundbar else None
        self.ir_signal_light = True if soundbar else None
        self.eq_resets = 0
        self.autoplay = {
            source: {"room": "", "linked": False, "volume": 50, "use": False}
            for source in ("Line", "TV")
        }

    def reset_basic_eq(self):
        self.eq_resets += 1

    def get_autoplay_room_uuid(self, source):
        return self.autoplay[source]["room"]

    def set_autoplay_room_uuid(self, source, uid):
        self.autoplay[source]["room"] = uid

    def get_autoplay_linked_zones(self, source):
        return self.autoplay[source]["linked"]

    def set_autoplay_linked_zones(self, source, enabled):
        self.autoplay[source]["linked"] = enabled

    def get_autoplay_volume(self, source):
        return self.autoplay[source]["volume"]

    def set_autoplay_volume(self, source, volume):
        self.autoplay[source]["volume"] = volume

    def get_use_autoplay_volume(self, source):
        return self.autoplay[source]["use"]

    def set_use_autoplay_volume(self, source, enabled):
        self.autoplay[source]["use"] = enabled


def run(speaker, action, *args):
    return process_action(speaker, action, list(args))


def text(capsys, speaker, action):
    assert run(speaker, action) is True
    return capsys.readouterr().out


def data(monkeypatch, speaker, action):
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    code, output, error = api.run_command(speaker, action, json_output=True)
    assert (code, error) == (0, "")
    return json.loads(output)["result"]


def refused(capsys, speaker, action, *args):
    assert run(speaker, action, *args) is False
    return capsys.readouterr().err


# Line-in


def test_line_in_level(capsys, monkeypatch):
    speaker = FakeSpeaker()
    assert text(capsys, speaker, "line_in_level") == "4\n"
    assert run(speaker, "line_in_level", "12") is True
    assert speaker.line_in_level == (12, 12)
    assert run(speaker, "line_in_level", "0", "7") is True
    assert speaker.line_in_level == (0, 7)
    assert text(capsys, speaker, "line_in_level") == "0 7\n"
    assert data(monkeypatch, speaker, "line_in_level") == {"left": 0, "right": 7}


@pytest.mark.parametrize("args", [["-1"], ["13"], ["x"], ["5", "13"], ["5.5"]])
def test_invalid_line_in_level(capsys, args):
    speaker = FakeSpeaker()
    assert "0 to 12" in refused(capsys, speaker, "line_in_level", *args)
    assert speaker.line_in_level == (4, 4)


def test_line_in_name_keeps_the_icon(capsys):
    speaker = FakeSpeaker()
    assert text(capsys, speaker, "line_in_name") == "CD Player\n"
    assert run(speaker, "line_in_name", "Turntable") is True
    assert speaker.line_in_attributes == ("Turntable", "AudioComponent")
    assert "empty" in refused(capsys, speaker, "line_in_name", " ")
    assert speaker.line_in_attributes == ("Turntable", "AudioComponent")


# Autoplay

BOTH_INPUTS = pytest.mark.parametrize(
    "prefix, source", [("line_in_autoplay", "Line"), ("tv_autoplay", "TV")]
)


@BOTH_INPUTS
def test_autoplay_room(capsys, monkeypatch, prefix, source):
    speaker = FakeSpeaker(soundbar=True)
    bedroom = FakeSpeaker("Bedroom")
    speaker.all_zones = [speaker, bedroom]
    monkeypatch.setattr(
        speaker_settings,
        "get_speaker",
        lambda name, local: bedroom if name == "bed" else None,
    )
    assert text(capsys, speaker, prefix) == "off\n"
    assert data(monkeypatch, speaker, prefix) is None
    assert run(speaker, prefix, "ON") is True
    assert speaker.autoplay[source]["room"] == speaker.uid
    assert text(capsys, speaker, prefix) == "Kitchen\n"
    assert run(speaker, prefix, "bed") is True
    assert text(capsys, speaker, prefix) == "Bedroom\n"
    assert data(monkeypatch, speaker, prefix) == "Bedroom"
    assert "'cellar' not found" in refused(capsys, speaker, prefix, "cellar")
    assert run(speaker, prefix, "off") is True
    assert speaker.autoplay[source]["room"] == ""
    # Only this input has changed
    other = "TV" if source == "Line" else "Line"
    assert speaker.autoplay[other] == FakeSpeaker().autoplay[other]


def test_autoplay_room_must_be_in_the_same_system(capsys, monkeypatch):
    speaker = FakeSpeaker()
    elsewhere = FakeSpeaker("Study")
    monkeypatch.setattr(speaker_settings, "get_speaker", lambda *args: elsewhere)
    error = refused(capsys, speaker, "line_in_autoplay", "Study")
    assert "'Study' isn't in the same Sonos system as 'Kitchen'" in error
    assert speaker.autoplay["Line"]["room"] == ""


def test_autoplay_room_that_has_gone(capsys):
    speaker = FakeSpeaker()
    speaker.autoplay["Line"]["room"] = "RINCON_SOLD"
    assert text(capsys, speaker, "line_in_autoplay") == "RINCON_SOLD\n"


@BOTH_INPUTS
def test_autoplay_group(capsys, monkeypatch, prefix, source):
    speaker = FakeSpeaker(soundbar=True)
    assert text(capsys, speaker, prefix + "_group") == "off\n"
    assert run(speaker, prefix + "_group", "on") is True
    assert speaker.autoplay[source]["linked"] is True
    assert data(monkeypatch, speaker, prefix + "_group") is True
    assert "on|off" in refused(capsys, speaker, prefix + "_group", "maybe")


@BOTH_INPUTS
def test_autoplay_volume(capsys, monkeypatch, prefix, source):
    speaker = FakeSpeaker(soundbar=True)
    action = prefix + "_volume"
    assert text(capsys, speaker, action) == "off\n"
    assert data(monkeypatch, speaker, action) is None
    assert run(speaker, action, "20") is True
    assert (speaker.autoplay[source]["volume"], speaker.autoplay[source]["use"]) == (
        20,
        True,
    )
    assert text(capsys, speaker, action) == "20\n"
    assert data(monkeypatch, speaker, action) == 20
    assert run(speaker, action, "off") is True
    assert speaker.autoplay[source]["use"] is False
    for value in ["101", "-1", "loud"]:
        assert "0 to 100" in refused(capsys, speaker, action, value)
    assert speaker.autoplay[source]["use"] is False


# Sound


def test_reset_eq(capsys):
    speaker = FakeSpeaker()
    assert text(capsys, speaker, "reset_eq") == ""
    assert speaker.eq_resets == 1


def test_height_channel_level(capsys):
    speaker = FakeSpeaker()
    assert text(capsys, speaker, "height_channel_level") == "0\n"
    assert run(speaker, "height_channel_level", "-10") is True
    assert speaker.height_channel_level == -10
    for value in ["-11", "11", "x"]:
        assert "-10 to 10" in refused(capsys, speaker, "height_channel_level", value)
    assert speaker.height_channel_level == -10
    without = FakeSpeaker(height=False)
    for args in [[], ["1"]]:
        error = refused(capsys, without, "height_channel_level", *args)
        assert "no height channel" in error


def test_sub_polarity(capsys):
    speaker = FakeSpeaker()
    assert text(capsys, speaker, "sub_polarity") == "normal\n"
    assert run(speaker, "sub_polarity", "Inverted") is True
    assert speaker.sub_polarity is True
    assert text(capsys, speaker, "sub_polarity") == "inverted\n"
    assert "normal|inverted" in refused(capsys, speaker, "sub_polarity", "on")
    speaker.trueplay = True
    assert "Trueplay" in refused(capsys, speaker, "sub_polarity", "normal")
    assert speaker.sub_polarity is True
    speaker.sub_polarity = None
    for args in [[], ["normal"]]:
        assert "no Sub" in refused(capsys, speaker, "sub_polarity", *args)


# Infrared remote control


@pytest.mark.parametrize(
    "action, setting",
    [("ir_repeater", "ir_repeater_enabled"), ("ir_signal_light", "ir_signal_light")],
)
def test_infrared_settings(capsys, monkeypatch, action, setting):
    speaker = FakeSpeaker(soundbar=True)
    for value, enabled in [("on", True), ("OFF", False)]:
        assert run(speaker, action, value) is True
        assert getattr(speaker, setting) is enabled
        assert text(capsys, speaker, action) == value.lower() + "\n"
        assert data(monkeypatch, speaker, action) is enabled
    assert "on|off" in refused(capsys, speaker, action, "yes")
    assert getattr(speaker, setting) is False


@pytest.mark.parametrize("action", ["ir_repeater", "ir_signal_light"])
def test_speaker_without_infrared_settings(capsys, action):
    speaker = FakeSpeaker()
    before = dict(vars(speaker))
    for args in [[], ["on"]]:
        error = refused(capsys, speaker, action, *args)
        assert "Speaker 'Kitchen' has no infrared settings" in error
    assert vars(speaker) == before


def test_infrared_repeater_unavailable(capsys, monkeypatch):
    # The soundbar would refuse the change
    speaker = FakeSpeaker(soundbar=True)
    speaker.ir_repeater_enabled = None
    assert text(capsys, speaker, "ir_repeater") == "unavailable\n"
    assert data(monkeypatch, speaker, "ir_repeater") is None
    assert "unavailable" in refused(capsys, speaker, "ir_repeater", "on")
    assert speaker.ir_repeater_enabled is None
    assert run(speaker, "ir_signal_light", "off") is True


# All of them

LINE_IN = (
    ["line_in_level", "line_in_name"]
    + ["line_in_autoplay" + suffix for suffix in ("", "_group", "_volume")]
)
TV = ["tv_autoplay", "tv_autoplay_group", "tv_autoplay_volume"]
INFRARED = ["ir_repeater", "ir_signal_light"]
SETTINGS = LINE_IN + TV + INFRARED + ["height_channel_level", "sub_polarity"]


@pytest.mark.parametrize("action", LINE_IN + TV)
def test_speaker_without_the_input(capsys, action):
    # Speakers can report autoplay settings for an input that they don't have
    speaker = FakeSpeaker(line_in=False)
    expected = "no line-in" if action in LINE_IN else "no TV input"
    for args in [[], ["5"]]:
        assert expected in refused(capsys, speaker, action, *args)


def test_speaker_that_does_not_report_its_inputs():
    speaker = FakeSpeaker()
    speaker.features = dict.fromkeys(speaker.features)
    assert run(speaker, "line_in_level") is True


@pytest.mark.parametrize("action", SETTINGS + ["reset_eq"])
def test_older_soco_version(capsys, action):
    speaker = SimpleNamespace(player_name="Kitchen", is_coordinator=True)
    before = dict(vars(speaker))
    for args in [[], ["5"]] if action != "reset_eq" else [[]]:
        assert "SoCo v0.34.0 or later" in refused(capsys, speaker, action, *args)
    assert vars(speaker) == before


def test_mcp_clients_need_permission_to_change_settings():
    for action in SETTINGS:
        entry = action_catalogue.lookup(action)
        assert entry is not None and entry.destructive == "with_args", action
    entry = action_catalogue.lookup("reset_eq")
    assert entry is not None and entry.destructive == "always"
