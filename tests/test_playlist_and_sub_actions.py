"""Tests for the 'move_in_playlist' and 'sub_crossover' actions."""

from unittest.mock import MagicMock

import pytest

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
    """As in SoCo, the model must have been fetched before using the setting."""

    player_name = "Lounge"
    is_coordinator = True

    def __init__(self, crossover=80):
        self._crossover = crossover
        self._fetched = False

    def get_speaker_info(self):
        self._fetched = True

    @property
    def sub_crossover(self):
        if not self._fetched:
            raise KeyError("model_name")
        return self._crossover

    @sub_crossover.setter
    def sub_crossover(self, value):
        self._crossover = value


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
