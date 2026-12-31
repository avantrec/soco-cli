"""Tests that actions which report an error also fail, and don't do the wrong thing."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from soco.exceptions import SoCoUPnPException

from soco_cli import action_processor, api, utils
from soco_cli.utils import convert_to_seconds


class FakeSpeaker(MagicMock):
    pass


@pytest.fixture
def speaker(monkeypatch):
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(action_processor, "save_search", lambda items: None)
    speaker = FakeSpeaker(player_name="Gym", is_coordinator=True, mute=False)
    speaker.music_library.get_music_library_information.return_value = []
    speaker.music_library.get_favorite_radio_stations.return_value = [
        SimpleNamespace(title=title, get_uri=lambda title=title: "uri:" + title)
        for title in ("Jazz", "Blues", "News")
    ]
    return speaker


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "args, message",
    [
        (["play_mode", "rubbish"], "takes parameter(s)"),
        (["buttons", "maybe"], "on|off"),
        (["fixed_volume", "maybe"], "on|off"),
        (["trueplay", "maybe"], "on|off"),
        (["search_library", "x", "not_strict"], "must be 'strict'"),
        (["search_artists", "x", "not_strict"], "must be 'strict'"),
        (["if_not_muted", "buttons", "maybe"], "on|off"),
    ],
)
def test_invalid_parameter_is_an_error(speaker, args, message, json_output):
    code, output, error = api.run_command(speaker, *args, json_output=json_output)
    assert (code, output) == (1, "")
    assert error.count("Error:") == 1 and message in error


def test_valid_search_still_works(speaker):
    assert api.run_command(speaker, "search_library", "x", "Strict") == (0, "", "")


def test_grouping_with_an_unknown_speaker(speaker, monkeypatch):
    study = FakeSpeaker(player_name="Study")
    rooms = {"Study": study, "Gym": speaker}
    monkeypatch.setattr(
        action_processor, "get_speaker", lambda name, local: rooms.get(name)
    )
    code, _, error = api.run_command(speaker, "multi_group", "Nowhere", "Study")
    assert code == 1 and "'Nowhere' not found" in error
    # The others are still grouped
    study.join.assert_called_once_with(speaker)
    assert api.run_command(speaker, "multi_group", "Gym")[0] == 1
    assert api.run_command(speaker, "multi_group", "Study") == (0, "", "")


@pytest.mark.parametrize("number", ["0", "-1", "4", "x"])
def test_invalid_radio_station_number(speaker, number):
    code, _, error = api.run_command(speaker, "play_fav_radio_station_no", number)
    assert code == 1 and "integer between 1 and 3" in error
    speaker.play_uri.assert_not_called()


def test_radio_station_number(speaker):
    assert api.run_command(speaker, "play_fav_radio_station_no", "3")[0] == 0
    assert speaker.play_uri.call_args[1]["uri"] == "uri:News"


@pytest.mark.parametrize("failing", ["play_uri", "stop"])
def test_cueing_a_station_that_fails_restores_mute(speaker, failing):
    getattr(speaker, failing).side_effect = SoCoUPnPException("UPnP Error", "7", "")
    code, _, error = api.run_command(speaker, "cue_favourite_radio_station", "Jazz")
    assert (code, error) == (1, "Error: UPnP Error")
    assert speaker.mute is False


def test_cueing_an_unknown_station_gives_one_error(speaker):
    result = api.run_command(speaker, "cue_favourite_radio_station", "Rock")
    assert result == (1, "", "Error: Favourite 'Rock' not found")


def test_long_times():
    assert convert_to_seconds("24:00:00") == 24 * 60 * 60
    assert convert_to_seconds("25:30") == 25.5 * 60 * 60


@pytest.mark.parametrize("text", ["1:2:3:4", "-1:00", "1:-5", "nan", "inf", "infm"])
def test_invalid_times(text):
    with pytest.raises(ValueError):
        convert_to_seconds(text)


def test_sleep_timer_does_not_accept_a_day(speaker):
    code, _, error = api.run_command(speaker, "sleep_timer", "24:00:00")
    assert code == 1 and "maximum duration" in error
    speaker.set_sleep_timer.assert_not_called()
