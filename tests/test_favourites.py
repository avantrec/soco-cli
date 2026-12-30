"""Tests for playing, queueing and listing the different types of favourite."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import action_processor, alarms, api, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(
        action_processor, "save_queue_insertion_position", lambda position: None
    )


def favourite(title, kind):
    fav = SimpleNamespace(
        title=title,
        item_id="FV:2/" + title,
        kind=kind,
        reference="item:" + title,
        resource_meta_data="meta:" + title,
        resources=[SimpleNamespace(uri="uri:" + title)],
        get_uri=lambda: "uri:" + title,
        is_playable=kind != "shortcuts",
        is_queueable=kind in ("albums", "tracks", "playlists"),
    )
    if kind == "shortcuts":
        fav.resources = []
    return fav


FAVOURITES = [
    favourite("Radio 4", "stations"),
    favourite("Kind of Blue", "albums"),
    favourite("Trending Now", "shortcuts"),
    favourite("Classic FM", "stations"),
]


def make_speaker(favourites=FAVOURITES):
    def get_sonos_favorites(complete_result=False, category=None):
        # Without 'complete_result', only the first 100 are returned
        found = [f for f in favourites if category in (None, f.kind)]
        return found if complete_result else found[:100]

    speaker = MagicMock(is_coordinator=True, player_name="Gym", queue_size=4)
    speaker.music_library.get_sonos_favorites = get_sonos_favorites
    speaker.add_to_queue.return_value = 5
    return speaker


# Playing


def test_a_station_plays_directly():
    speaker = make_speaker()
    assert process_action(speaker, "play_favourite", ["Radio 4"]) is True
    speaker.play_uri.assert_called_once_with(uri="uri:Radio 4", meta="meta:Radio 4")
    speaker.add_to_queue.assert_not_called()


def test_an_album_plays_from_the_queue():
    speaker = make_speaker()
    assert process_action(speaker, "play_favourite", ["Kind of Blue"]) is True
    speaker.play_uri.assert_not_called()
    speaker.add_to_queue.assert_called_once_with("item:Kind of Blue", as_next=True)
    speaker.play_from_queue.assert_called_once_with(4, start=True)


@pytest.mark.parametrize(
    "action, name", [("play_favourite", "Trending"), ("play_favourite_number", "4")]
)
def test_a_shortcut_cannot_be_played(capsys, action, name):
    speaker = make_speaker()
    assert process_action(speaker, action, [name]) is False
    assert "'Trending Now' is a shortcut" in capsys.readouterr().err
    speaker.play_uri.assert_not_called()
    speaker.add_to_queue.assert_not_called()


def test_a_failure_does_not_try_the_other_way(capsys):
    speaker = make_speaker()
    speaker.play_uri.side_effect = Exception("No such station")
    assert process_action(speaker, "play_favourite", ["Radio 4"]) is False
    assert "No such station" in capsys.readouterr().err
    speaker.add_to_queue.assert_not_called()


class UnreadableFavourite(SimpleNamespace):
    is_playable = True

    @property
    def is_queueable(self):
        raise ValueError("No metadata")


def test_both_ways_are_tried_if_the_type_is_unknown():
    older_soco = favourite("Old", "albums")
    del older_soco.is_playable, older_soco.is_queueable
    details = vars(favourite("Odd", "albums"))
    del details["is_playable"], details["is_queueable"]
    for fav in [older_soco, UnreadableFavourite(**details)]:
        speaker = make_speaker([fav])
        speaker.play_uri.side_effect = Exception("Illegal MIME type")
        assert process_action(speaker, "play_favourite", [fav.title]) is True
        speaker.play_uri.assert_called_once()
        speaker.play_from_queue.assert_called_once_with(4, start=True)


# Queueing


def test_every_favourite_can_be_queued():
    many = [favourite("Album {}".format(n), "albums") for n in range(150)]
    speaker = make_speaker(many)
    assert process_action(speaker, "add_favourite_to_queue", ["Album 149"]) is True
    speaker.add_to_queue.assert_called_once_with("item:Album 149", position=5)


@pytest.mark.parametrize("name", ["Radio 4", "Trending Now"])
def test_only_queueable_favourites_can_be_queued(capsys, name):
    speaker = make_speaker()
    assert process_action(speaker, "add_favourite_to_queue", [name]) is False
    assert "'{}' can't be added to the queue".format(name) in capsys.readouterr().err
    speaker.add_to_queue.assert_not_called()


# Listing


def listed(speaker, *args):
    code, output, error = api.run_command(
        speaker, "list_favourites", *args, json_output=True
    )
    assert (code, error) == (0, "")
    return [(f["position"], f["title"]) for f in json.loads(output)["result"]]


def test_a_type_keeps_the_numbers_from_the_full_list(monkeypatch):
    monkeypatch.setattr(api, "SoCo", MagicMock)
    speaker = make_speaker()
    assert listed(speaker) == [
        (1, "Classic FM"),
        (2, "Kind of Blue"),
        (3, "Radio 4"),
        (4, "Trending Now"),
    ]
    assert listed(speaker, "stations") == [(1, "Classic FM"), (3, "Radio 4")]
    assert listed(speaker, "Albums") == [(2, "Kind of Blue")]
    assert listed(speaker, "shows") == []


def test_listing_a_type_as_text(capsys):
    assert process_action(make_speaker(), "lf", ["stations"]) is True
    assert capsys.readouterr().out == "\n    1: Classic FM\n    3: Radio 4\n\n"


def test_unknown_type(capsys):
    assert process_action(make_speaker(), "list_favourites", ["artists"]) is False
    error = capsys.readouterr().err
    assert "stations" in error and "albums" in error


def test_listing_a_type_with_an_older_soco_version(capsys):
    speaker = make_speaker()
    speaker.music_library.get_sonos_favorites = lambda complete_result=False: []
    assert process_action(speaker, "list_favourites", ["stations"]) is False
    assert "SoCo v0.34.0 or later" in capsys.readouterr().err


# Alarms


def test_an_alarm_cannot_use_a_shortcut(capsys):
    alarm = SimpleNamespace(program_uri="old", program_metadata="old")
    assert alarms.set_program_data(make_speaker(), alarm, "Trending") is False
    assert "'Trending Now' is a shortcut" in capsys.readouterr().err
    assert (alarm.program_uri, alarm.program_metadata) == ("old", "old")
