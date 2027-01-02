"""Tests for the 'move_in_playlist' and 'sub_crossover' actions."""

from unittest.mock import MagicMock

import pytest
from soco import SoCo
from soco.core import only_on_master

from soco_cli import action_catalogue, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


@pytest.fixture
def playlist():
    p = MagicMock()
    p.title = "Party Mix"
    return p


@pytest.fixture
def speaker(playlist):
    s = MagicMock(is_coordinator=True)
    s.get_sonos_playlists.return_value = [playlist]
    s.music_library.browse.return_value.total_matches = 150
    return s


@pytest.mark.parametrize("action", ["move_in_playlist", "mip"])
@pytest.mark.parametrize("track, position", [(2, 8), (150, 1), (1, 150)])
def test_moves_a_track(speaker, playlist, action, track, position):
    args = ["party", str(track), str(position)]
    assert process_action(speaker, action, args) is True
    speaker.move_in_sonos_playlist.assert_called_once_with(
        playlist, track - 1, position - 1
    )


@pytest.mark.parametrize(
    "args, message",
    [
        (["party", "0", "1"], "between 1 and 150"),
        (["party", "1", "0"], "between 1 and 150"),
        (["party", "151", "1"], "between 1 and 150"),
        (["party", "1", "151"], "between 1 and 150"),
        (["party", "x", "1"], "parameter"),
        (["party", "1"], "parameter"),
        (["missing", "1", "2"], "Playlist 'missing' not found"),
    ],
)
def test_bad_moves_change_nothing(speaker, capsys, args, message):
    assert process_action(speaker, "move_in_playlist", args) is False
    assert message in capsys.readouterr().err
    speaker.move_in_sonos_playlist.assert_not_called()


def test_empty_playlist(speaker, capsys):
    speaker.music_library.browse.return_value.total_matches = 0
    args = ["party", "1", "1"]
    assert process_action(speaker, "move_in_playlist", args) is False
    assert "is empty" in capsys.readouterr().err


def test_coordinator_is_used_to_move(speaker):
    # SoCo refuses to change playlists using any other group member
    member = MagicMock(is_coordinator=False)
    member.group.coordinator = speaker
    assert process_action(member, "move_in_playlist", ["party", "1", "2"]) is True
    speaker.move_in_sonos_playlist.assert_called_once()


class FakeAmp:
    player_name = "Lounge"
    is_coordinator = True

    def __init__(self, crossover=80):
        self.sub_crossover = crossover


def test_reports_the_crossover(capsys):
    assert process_action(FakeAmp(), "sub_crossover", []) is True
    assert capsys.readouterr().out == "80\n"


@pytest.mark.parametrize("value", [50, 110])
def test_sets_the_crossover(value):
    amp = FakeAmp()
    assert process_action(amp, "sub_crossover", [str(value)]) is True
    assert amp.sub_crossover == value


@pytest.mark.parametrize("value", ["49", "111", "80.5", "x"])
def test_invalid_crossover(capsys, value):
    amp = FakeAmp()
    assert process_action(amp, "sub_crossover", [value]) is False
    assert "between 50 and 110" in capsys.readouterr().err
    assert amp.sub_crossover == 80


@pytest.mark.parametrize("args", [[], ["80"]])
def test_crossover_needs_an_amp(capsys, args):
    amp = FakeAmp(crossover=None)
    assert process_action(amp, "sub_crossover", args) is False
    assert "Sonos Amp" in capsys.readouterr().err
    assert amp.sub_crossover is None


def test_moving_is_classed_as_a_destructive_action():
    entry = action_catalogue.lookup("mip")
    assert entry is not None and entry.destructive == "always"


@pytest.mark.parametrize(
    "action, args, method",
    [
        ("remove_from_playlist", ["Party Mix", "1"], "reorder_sonos_playlist"),
        ("rfp", ["Party Mix", "1"], "reorder_sonos_playlist"),
        ("clear_playlist", ["Party Mix"], "clear_sonos_playlist"),
        ("delete_playlist", ["Party Mix"], "remove_sonos_playlist"),
        ("remove_playlist", ["Party Mix"], "remove_sonos_playlist"),
    ],
)
def test_playlists_can_be_changed_using_any_group_member(
    monkeypatch, capsys, playlist, action, args, method
):
    # Use SoCo's own check that the speaker is a coordinator
    coordinator = SoCo("192.0.2.1")
    member = SoCo("192.0.2.2")
    monkeypatch.setattr(SoCo, "is_coordinator", property(lambda s: s is coordinator))
    group = MagicMock(coordinator=coordinator)
    monkeypatch.setattr(SoCo, "group", property(lambda s: group))
    monkeypatch.setattr(SoCo, "player_name", "Kitchen")
    monkeypatch.setattr(
        SoCo, "get_sonos_playlists", lambda s, complete_result=False: [playlist]
    )
    monkeypatch.setattr(
        "soco.music_library.MusicLibrary.browse",
        lambda *_, **__: MagicMock(total_matches=3),
    )
    used = []
    monkeypatch.setattr(
        SoCo, method, only_on_master(lambda s, *args, **kwargs: used.append(s))
    )
    assert process_action(member, action, args) is True, capsys.readouterr().err
    assert used == [coordinator]


def test_clear_playlist(speaker, playlist):
    assert process_action(speaker, "clear_playlist", ["Party Mix"]) is True
    speaker.clear_sonos_playlist.assert_called_once_with(playlist)


@pytest.mark.parametrize("action", ["clear_playlist", "delete_playlist"])
def test_missing_playlist_is_an_error(speaker, capsys, action):
    assert process_action(speaker, action, ["missing"]) is False
    assert "Playlist 'missing' not found" in capsys.readouterr().err
    speaker.clear_sonos_playlist.assert_not_called()
    speaker.remove_sonos_playlist.assert_not_called()


CHANGES = [
    ("clear_playlist", "clear_sonos_playlist"),
    ("delete_playlist", "remove_sonos_playlist"),
    ("remove_playlist", "remove_sonos_playlist"),
]


@pytest.fixture
def jazz(speaker):
    playlists = [MagicMock(), MagicMock(), MagicMock()]
    for p, title in zip(playlists, ["Late Jazz", "Jazz Classics", "Jazz"]):
        p.title = title
    speaker.get_sonos_playlists.return_value = playlists
    return playlists


@pytest.mark.parametrize("action, method", CHANGES)
def test_ambiguous_name_is_refused(speaker, jazz, capsys, action, method):
    assert process_action(speaker, action, ["jaz"]) is False
    assert (
        "'jaz' matches more than one playlist: 'Late Jazz', 'Jazz Classics', 'Jazz'"
        in capsys.readouterr().err
    )
    getattr(speaker, method).assert_not_called()


@pytest.mark.parametrize("action, method", CHANGES)
@pytest.mark.parametrize("name, index", [("Jazz", 2), ("classics", 1)])
def test_exact_or_unique_name_is_accepted(speaker, jazz, action, method, name, index):
    assert process_action(speaker, action, [name]) is True
    getattr(speaker, method).assert_called_once_with(jazz[index])


def test_queueing_still_uses_the_first_match(speaker, jazz):
    speaker.queue_size = 0
    assert process_action(speaker, "add_playlist_to_queue", ["jaz"]) is True
    assert speaker.add_to_queue.call_args[0][0] is jazz[0]


TRACK_CHANGES = [
    ("remove_from_playlist", ["1"], "remove_from_sonos_playlist", (0,)),
    ("move_in_playlist", ["1", "2"], "move_in_sonos_playlist", (0, 1)),
]


@pytest.mark.parametrize("action, args, method, _", TRACK_CHANGES)
def test_ambiguous_name_is_refused_for_tracks(
    speaker, jazz, capsys, action, args, method, _
):
    assert process_action(speaker, action, ["jaz"] + args) is False
    assert "'jaz' matches more than one playlist" in capsys.readouterr().err
    getattr(speaker, method).assert_not_called()


@pytest.mark.parametrize("action, args, method, positions", TRACK_CHANGES)
@pytest.mark.parametrize("name, index", [("Jazz", 2), ("classics", 1)])
def test_exact_or_unique_name_is_accepted_for_tracks(
    speaker, jazz, action, args, method, positions, name, index
):
    assert process_action(speaker, action, [name] + args) is True
    getattr(speaker, method).assert_called_once_with(jazz[index], *positions)


def test_remove_from_missing_playlist(speaker, capsys):
    assert process_action(speaker, "remove_from_playlist", ["missing", "1"]) is False
    assert "Playlist 'missing' not found" in capsys.readouterr().err
