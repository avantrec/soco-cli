"""Tests for a set of smaller fixes to actions, error messages and 'track_follow'."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import action_processor, api, track_follow, utils


class FakeSpeaker(MagicMock):
    pass


@pytest.fixture
def speaker(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(utils, "queue_pathname", str(tmp_path / "position.pickle"))
    monkeypatch.setattr(action_processor, "get_speaker", lambda name, local: None)
    monkeypatch.setattr(action_processor, "read_search", lambda: ["a", "b"])
    speaker = FakeSpeaker(
        player_name="Gym", is_coordinator=True, queue_size=0, sub_gain=None
    )
    speaker.get_queue.return_value = []
    speaker.get_current_transport_info.return_value = {
        "current_transport_state": "STOPPED"
    }
    speaker.get_current_track_info.return_value = {
        "position": "NOT_IMPLEMENTED",
        "playlist_position": "0",
    }
    return speaker


@pytest.mark.parametrize(
    "args, message",
    [
        (["seek_forward", "abc"], "'seek_forward' takes parameter(s): a valid time"),
        (["seek_back", "abc"], "'seek_back' takes parameter(s): a valid time"),
        (["seek_forward", "10"], "on a seekable source"),
        (["seek_back", "10"], "on a seekable source"),
        (["line_in", "Nowhere", "right_input"], "'Nowhere' not found"),
        (["cue_line_in", "Nowhere", "right_input"], "'Nowhere' not found"),
        (["play_from_queue", "random"], "Queue is empty"),
        (["play_from_queue", "last"], "Queue is empty"),
        (["relative_sub_gain", "2"], "'Gym' doesn't include a Sub"),
        (["queue_search_results", "abc"], "takes parameter(s): integer"),
        (["queue_search_results", "3"], "must be between 1 and 2"),
    ],
)
def test_error_message(speaker, args, message):
    code, output, error = api.run_command(speaker, *args)
    assert (code, output) == (1, "")
    assert error.count("Error:") == 1 and message in error


def test_action_names_ignore_case(speaker):
    speaker.volume = 7
    assert api.run_command(speaker, "Volume") == (0, "7", "")
    speaker.mute = False
    assert api.run_command(speaker, "IF_not_muted", "VOLUME") == (0, "7", "")


def test_no_saved_queue_position(speaker):
    speaker.queue_size = 3
    result = api.run_command(speaker, "play_from_queue", "last_added")
    assert result == (1, "", "Error: No saved queue position")


def test_an_exception_without_a_message_is_named(speaker):
    speaker.play.side_effect = TimeoutError()
    assert api.run_command(speaker, "play") == (1, "", "Error: TimeoutError")


def test_all_the_tracks_of_every_playlist_are_listed(speaker):
    tracks = [
        SimpleNamespace(title="Track {}".format(n), item_class="", creator="", album="")
        for n in range(1, 251)
    ]
    speaker.get_sonos_playlists.return_value = [
        SimpleNamespace(title="Long", item_id="SQ:1")
    ]
    speaker.music_library.browse_by_idstring.side_effect = (
        lambda kind, item, start=0, max_items=100: tracks[start : start + max_items]
    )
    code, output, _ = api.run_command(speaker, "list_all_playlist_tracks")
    assert code == 0 and "250: Title: Track 250" in output


@pytest.mark.parametrize("queue_size, position", [(0, 1), (5, 6)])
def test_next_without_a_current_track_is_the_end_of_the_queue(
    speaker, queue_size, position
):
    # Sonos adds at the end if the position is zero
    speaker.queue_size = queue_size
    speaker.get_sonos_playlists.return_value = [SimpleNamespace(title="Mix")]
    assert api.run_command(speaker, "add_playlist_to_queue", "Mix", "next")[0] == 0
    assert speaker.add_to_queue.call_args[1]["position"] == position
    speaker.queue_size = queue_size + 10
    assert api.run_command(speaker, "play_from_queue", "last_added") == (0, "", "")
    speaker.play_from_queue.assert_called_once_with(position - 1)


class Finished(Exception):
    pass


@pytest.fixture
def follow(monkeypatch, capsys):
    """Run 'track_follow' with a list of (action, exit code, output) results"""

    def _follow(*results):
        results = list(results)
        sleeps = []

        def run_command(speaker, action, **kwargs):
            if not results:
                raise Finished
            expected, code, output = results.pop(0)
            assert action == expected
            # Real messages can be different each time
            error = "Error: offline {}".format(len(results)) if code else ""
            return code, output, error

        monkeypatch.setattr(track_follow, "run_command", run_command)
        monkeypatch.setattr(
            track_follow, "time", SimpleNamespace(sleep=sleeps.append), raising=False
        )
        with pytest.raises(Finished):
            track_follow.track_follow(
                SimpleNamespace(player_name="Gym"), break_on_pause=False, compact=True
            )
        return capsys.readouterr().out, len(sleeps)

    return _follow


PLAYING = [
    ("state", 0, "PLAYING"),
    ("track", 0, "Playback is in progress:\n  Title: Song"),
]
OFFLINE = ("state", 1, "")


def test_track_follow_reports_an_offline_speaker_once_and_resumes(follow):
    output, sleeps = follow(
        *PLAYING, ("wait_end_track", 1, ""), OFFLINE, OFFLINE, OFFLINE, *PLAYING
    )
    assert output.count("offline") == 1 and output.count("Song") == 2
    assert sleeps == 4


def test_track_follow_reports_each_time_the_speaker_goes_offline(follow):
    output, _ = follow(OFFLINE, OFFLINE, *PLAYING, ("wait_end_track", 0, ""), OFFLINE)
    assert output.count("offline") == 2


def test_track_follow_when_waiting_for_playback_fails(follow):
    output, sleeps = follow(("state", 0, "STOPPED"), ("wait_start", 1, ""), OFFLINE)
    assert output.count("offline") == 1 and sleeps == 2


def test_track_follow_does_not_wait_between_tracks(follow):
    _, sleeps = follow(*PLAYING, ("wait_end_track", 0, ""), *PLAYING)
    assert sleeps == 0
