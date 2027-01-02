"""Tests for actions that could affect the wrong thing, fail, or give the wrong result."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from soco.data_structures import SearchResult

from soco_cli import action_processor, utils
from soco_cli.action_processor import process_action

QUEUE_URI = "x-rincon-queue:RINCON_1#0"
RADIO_URI = "x-sonosapi-stream:s1?sid=254&flags=32"


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    monkeypatch.setattr(utils, "API", True)


@pytest.fixture(autouse=True)
def saved(monkeypatch, tmp_path):
    """The saved search and the saved queue position, in temporary files"""
    monkeypatch.setattr(utils, "pathname", str(tmp_path / "search.pickle"))
    monkeypatch.setattr(utils, "queue_pathname", str(tmp_path / "queue.pickle"))


def make_speaker(name="Gym", source=QUEUE_URI, position="2", state="PLAYING", **extra):
    speaker = MagicMock(
        player_name=name,
        ip_address="10.0.0.1",
        is_coordinator=True,
        is_visible=True,
        queue_size=5,
        **extra,
    )
    speaker.get_current_media_info.return_value = {"uri": source, "channel": ""}
    speaker.get_current_transport_info.return_value = {"current_transport_state": state}
    speaker.get_current_track_info.return_value = {
        "playlist_position": position,
        "position": "0:00:10",
        "duration": "0:03:00",
        "title": "",
        "uri": source,
    }
    return speaker


def item(title, item_class="object.item.audioItem.musicTrack"):
    return SimpleNamespace(
        title=title, creator="Artist", album="", item_class=item_class, resources=[]
    )


def result(*titles, search_type="tracks"):
    items = [item(title) for title in titles]
    return SearchResult(items, search_type, len(items), len(items), 1)


def library(speaker, **results):
    """Set the results of searching the music library, by type"""

    def search(search_type, subcategories=None, **_):
        found = results.get("albums_of" if subcategories else search_type, ())
        return result(*found, search_type=search_type)

    speaker.music_library.get_music_library_information.side_effect = search


# Changing the wrong playlist or queue entry


@pytest.mark.parametrize(
    "action", ["delete_playlist", "remove_playlist", "clear_playlist"]
)
def test_unquoted_playlist_name_is_refused(capsys, action):
    speaker = make_speaker()
    speaker.get_sonos_playlists.return_value = [item("Rock Anthems")]
    assert process_action(speaker, action, ["Rock", "Classics"]) is False
    assert "takes 1 parameter" in capsys.readouterr().err
    speaker.remove_sonos_playlist.assert_not_called()
    speaker.clear_sonos_playlist.assert_not_called()


def test_unquoted_name_of_a_new_playlist_is_refused():
    speaker = make_speaker()
    assert process_action(speaker, "create_playlist", ["Rock", "Classics"]) is False
    speaker.create_sonos_playlist.assert_not_called()


@pytest.mark.parametrize("action", ["remove_current_track_from_queue", "rctfq"])
@pytest.mark.parametrize("source", [RADIO_URI, "http://10.0.0.9/two.mp3", ""])
def test_current_track_is_not_in_the_queue(capsys, action, source):
    # Speakers give the position as 1 in this case
    speaker = make_speaker(source=source, position="1")
    assert process_action(speaker, action, []) is False
    assert "not using the queue" in capsys.readouterr().err
    speaker.remove_from_queue.assert_not_called()


@pytest.mark.parametrize("state", ["PLAYING", "STOPPED"])
def test_current_track_is_removed_from_the_queue(state):
    speaker = make_speaker(position="3", state=state)
    assert process_action(speaker, "rctfq", [])
    speaker.remove_from_queue.assert_called_once_with(2)


def test_no_current_track_to_remove():
    speaker = make_speaker(position="0", state="STOPPED")
    assert process_action(speaker, "rctfq", []) is False
    speaker.remove_from_queue.assert_not_called()


@pytest.mark.parametrize(
    "source, state, position, expected",
    [
        (QUEUE_URI, "PLAYING", "2", 3),
        (QUEUE_URI, "STOPPED", "2", 2),
        (RADIO_URI, "PLAYING", "1", 1),
        (QUEUE_URI, "STOPPED", "0", 6),
        (QUEUE_URI, "PLAYING", "9", 6),  # No further than the end
    ],
)
def test_next_queue_position(source, state, position, expected):
    speaker = make_speaker(source=source, state=state, position=position)
    actual = action_processor.get_queue_insertion_position(speaker, "next", "qt")
    assert actual == expected


@pytest.mark.parametrize("number", ["0", "-1", "4"])
def test_playlist_track_out_of_range(capsys, number):
    speaker = make_speaker()
    speaker.get_sonos_playlists.return_value = [item("Jazz")]
    speaker.music_library.browse.return_value.total_matches = 3
    assert process_action(speaker, "remove_from_playlist", ["Jazz", number]) is False
    assert "between 1 and 3" in capsys.readouterr().err
    speaker.remove_from_sonos_playlist.assert_not_called()


# Searches that find nothing


@pytest.mark.parametrize(
    "action, args",
    [
        ("search_tracks", ["zzz"]),
        ("search_tracks", ["Hel", "strict"]),
        ("search_albums", ["zzz"]),
        ("search_artists", ["zzz"]),
        ("search_library", ["zzz"]),
        ("tracks_in_album", ["zzz"]),
    ],
)
def test_finding_nothing_clears_the_saved_search(capsys, action, args):
    speaker = make_speaker()
    library(speaker, tracks=["Help"])
    assert process_action(speaker, "search_tracks", ["Help"])
    if "strict" not in args:
        library(speaker)
    assert process_action(speaker, action, args)
    capsys.readouterr()
    for next_action, next_args in (("queue_search_results", ["all"]), ("ls", [])):
        assert process_action(speaker, next_action, next_args) is False
        assert "No saved search" in capsys.readouterr().err
    speaker.add_to_queue.assert_not_called()


def test_invalid_search_keeps_the_saved_search():
    speaker = make_speaker()
    library(speaker, tracks=["Help"])
    assert process_action(speaker, "search_tracks", ["Help"])
    for action in ("search_tracks", "search_library", "tracks_in_album"):
        assert process_action(speaker, action, ["x", "y"]) is False
    assert [i.title for i in utils.read_search()] == ["Help"]


@pytest.mark.parametrize(
    "found, saved_titles",
    [
        ({"albums": ["A"], "tracks": ["T"]}, ["T"]),
        ({"albums": ["A"]}, ["A"]),
        ({"artists": ["B"], "albums_of": ["All", "C"]}, ["C"]),
    ],
)
def test_search_library_saves_the_last_results_found(found, saved_titles):
    speaker = make_speaker()
    library(speaker, **found)
    assert process_action(speaker, "search_library", ["x"])
    assert [i.title for i in utils.read_search()] == saved_titles
