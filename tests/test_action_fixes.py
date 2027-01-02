"""Tests for actions that could affect the wrong thing, fail, or give the wrong result."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree

import pytest
from soco.data_structures import SearchResult

from soco_cli import action_catalogue, action_processor, utils
from soco_cli.action_processor import actions, process_action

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


# Failures, and actions that used the wrong speaker


@pytest.mark.parametrize("metadata", ["", "NOT_IMPLEMENTED", None, "<not xml"])
@pytest.mark.parametrize("json_output", [False, True])
def test_track_without_a_title_or_metadata(monkeypatch, capsys, metadata, json_output):
    speaker = make_speaker(source="http://10.0.0.9/two.mp3", is_playing_line_in=False)
    speaker.is_playing_tv = False
    speaker.get_current_track_info.return_value.update(
        metadata=metadata, artist="Artist", album="", album_art=""
    )
    monkeypatch.setattr(action_processor, "json_mode", lambda: json_output)
    monkeypatch.setattr(action_processor, "report", lambda value: print(value))
    assert process_action(speaker, "track", [])
    assert "Artist" in capsys.readouterr().out


@pytest.mark.parametrize(
    "action, results", [("search_tracks", "tracks"), ("search_albums", "albums")]
)
def test_last_search_after_a_strict_search(capsys, action, results):
    speaker = make_speaker()
    library(speaker, **{results: ["Help", "Help Me"]})
    assert process_action(speaker, action, ["help", "strict"])
    capsys.readouterr()
    assert process_action(speaker, "last_search", [])
    output = capsys.readouterr().out
    assert "Help" in output and "Help Me" not in output
    assert ("Album: Help" in output) == (results == "albums")


@pytest.mark.parametrize(
    "item_class, expected",
    [
        ("object.item.audioItem.musicTrack", "Title: Help"),
        ("object.container.album.musicAlbum", "Album: Help"),
    ],
)
def test_last_search_saved_by_an_older_version(capsys, item_class, expected):
    utils.save_search([item("Help", item_class)])
    assert process_action(make_speaker(), "last_search", [])
    assert expected in capsys.readouterr().out


def test_artist_without_albums(capsys):
    speaker = make_speaker()
    library(speaker, artists=["Abba"])
    assert process_action(speaker, "search_artists", ["abba"])


def test_artists_in_the_heading(capsys):
    speaker = make_speaker()
    library(speaker, artists=["Abba Tribute", "Abba"], albums_of=["All", "Gold"])
    assert process_action(speaker, "search_artists", ["abba", "strict"])
    assert "Artist(s): Abba\n" in capsys.readouterr().out
    assert process_action(speaker, "search_artists", ["abba"])
    assert "Artist(s): Abba Tribute, Abba\n" in capsys.readouterr().out


def grouped(**member):
    coordinator = make_speaker("Kitchen", is_soundbar=False)
    speaker = make_speaker("Lounge", **member)
    speaker.is_coordinator = False
    speaker.group.coordinator = coordinator
    return speaker, coordinator


def test_soundbar_grouped_with_another_coordinator(capsys):
    soundbar, _ = grouped(is_soundbar=True, audio_delay=3)
    soundbar.soundbar_audio_input_format = "Dolby 5.1"
    assert process_action(soundbar, "tv_audio_delay", [])
    assert process_action(soundbar, "audio_format", [])
    assert capsys.readouterr().out.split("\n")[:2] == ["3", "Dolby 5.1"]
    assert process_action(soundbar, "tv_audio_delay", ["4"])
    assert soundbar.audio_delay == 4


STATION_ACTIONS = [
    "play_favourite_radio_station",
    "play_favorite_radio_station",
    "pfrs",
]


@pytest.mark.parametrize("action", STATION_ACTIONS)
def test_radio_station_is_played_by_the_coordinator(action):
    speaker, coordinator = grouped()
    station = SimpleNamespace(title="R&B <FM>", get_uri=lambda: RADIO_URI)
    for s in (speaker, coordinator):
        s.music_library.get_favorite_radio_stations.return_value = [station]
    assert process_action(speaker, action, ["R&B"])
    speaker.play_uri.assert_not_called()
    played = coordinator.play_uri.call_args[1]
    # SoCo escapes the URI
    assert played["uri"] == RADIO_URI
    metadata = ElementTree.fromstring(played["meta"])
    title = metadata.find(".//{http://purl.org/dc/elements/1.1/}title")
    assert title is not None and title.text == "R&B <FM>"


@pytest.mark.parametrize("action", ["add_uri_to_queue", "auq"])
@pytest.mark.parametrize("args, position", [([], 6), (["first"], 1), (["3"], 3)])
def test_uri_queue_position(capsys, action, args, position):
    speaker = make_speaker()
    assert process_action(speaker, action, ["http://10.0.0.9/two.mp3"] + args)
    assert speaker.add_uri_to_queue.call_args[1]["position"] == position
    assert utils.read_queue_insertion_position() == position
    assert capsys.readouterr().out.strip() == str(position)


@pytest.mark.parametrize("action", ["multi_group", "mg"])
def test_multi_group_does_not_look_up_its_own_speaker(monkeypatch, action):
    # Another speaker can have the same name
    study = make_speaker("Study")
    monkeypatch.setattr(
        action_processor, "get_speaker", lambda name, _: {"Study": study}.get(name)
    )
    kitchen = make_speaker("Kitchen")
    assert process_action(kitchen, action, ["Study"])
    study.join.assert_called_once_with(kitchen)


def test_multi_group_with_itself(monkeypatch, capsys):
    kitchen = make_speaker("Kitchen")
    monkeypatch.setattr(action_processor, "get_speaker", lambda *_: kitchen)
    assert process_action(kitchen, "multi_group", ["Kitchen"]) is False
    assert "Speakers are the same" in capsys.readouterr().err


def test_aliases_do_the_same_as_their_actions():
    for entry in action_catalogue.entries():
        functions = {
            (f.processing_function, f.soco_function, f.switch_to_coordinator)
            for f in map(actions.get, [entry.name] + list(entry.aliases))
            if f is not None
        }
        assert len(functions) <= 1, entry.name


# Misleading results


def test_grouped_with_a_stereo_pair_is_not_bonded(capsys):
    gym = make_speaker("Gym")
    left = make_speaker("Study")
    right = make_speaker("Study")
    left.is_coordinator = right.is_coordinator = right.is_visible = False
    for speaker in (gym, left, right):
        speaker.group = SimpleNamespace(members=[gym, left, right], coordinator=gym)
    assert process_action(gym, "groupstatus", [])
    assert capsys.readouterr().out == "Grouped, coordinator\n"


def test_stereo_pair_is_bonded(capsys):
    left = make_speaker("Study")
    right = make_speaker("Study")
    right.is_coordinator = right.is_visible = False
    for speaker in (left, right):
        speaker.group = SimpleNamespace(members=[left, right], coordinator=left)
    assert process_action(left, "groupstatus", [])
    assert capsys.readouterr().out == "Paired or bonded, coordinator\n"


@pytest.mark.parametrize("action", ["wait_stopped_for", "wait_stopped_for_not_pause"])
def test_failure_to_subscribe_is_a_failure(capsys, action):
    speaker = make_speaker(state="STOPPED")
    speaker.avTransport.subscribe.side_effect = OSError("No route to host")
    assert process_action(speaker, action, ["0.01s"]) is False
    assert "No route to host" in capsys.readouterr().err


@pytest.mark.parametrize(
    "action, args",
    [
        ("play_favourite", [""]),
        ("play_favourite_number", [""]),
        ("play_favourite_radio_station", [""]),
        ("add_favourite_to_queue", [""]),
        ("remove_favourite", [""]),
        ("remove_favourite_number", [""]),
        ("rename_favourite", ["", "New"]),
        ("add_playlist_to_queue", [""]),
        ("delete_playlist", [""]),
    ],
)
def test_empty_name_matches_nothing(capsys, action, args):
    speaker = make_speaker()
    only = [SimpleNamespace(title="Only", item_id="1", reference=None)]
    speaker.music_library.get_sonos_favorites.return_value = only
    speaker.music_library.get_favorite_radio_stations.return_value = only
    speaker.get_sonos_playlists.return_value = only
    assert process_action(speaker, action, args) is False
    error = capsys.readouterr().err
    assert ("must be integer" if "number" in action else "not found") in error
    for method in (
        speaker.play_uri,
        speaker.add_to_queue,
        speaker.remove_sonos_playlist,
        speaker.favorites.remove,
        speaker.favorites.rename,
    ):
        method.assert_not_called()


def test_play_mode_error_is_readable(capsys):
    assert process_action(make_speaker(), "play_mode", ["x"]) is False
    assert "parameter(s): normal, repeat_all, repeat_one" in capsys.readouterr().err
