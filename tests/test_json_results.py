"""
Checks the '--json' result of every action.

RESULTS gives the kind of result for each action in the catalogue. A new action
must be added to it, and have a case in output_cases.py if it has a result.
"""

import json
import os
import sys
from datetime import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from output_cases import (  # noqa: E402
    AUDIOBOOK,
    CASES,
    Speaker,
    alarm,
    make_speaker,
    playing,
)
from test_text_output import replaced  # noqa: E402,F401

from soco_cli import (  # noqa: E402
    action_catalogue,
    action_processor,
    alarms,
    api,
    json_output,
    utils,
)

# Actions that always report null
NO_RESULT = """
add_current_to_favourites add_playlist_to_favourites
add_satellite_speakers add_search_result_to_favourites
add_sharelink_to_favourites announce clear_playlist clear_queue
copy_modify_alarm create_alarm create_playlist cue_favourite
cue_favourite_radio_station cue_line_in delete_playlist disable_alarm
enable_alarm end_session group group_relative_volume group_volume_equalize
if_coordinator if_muted if_no_queue if_not_coordinator if_not_muted if_playing
if_queue if_stopped modify_alarm move_alarm move_in_playlist
move_in_queue multi_group next pair party_mode pause pause_all pauseplay play
play_directory play_fav_radio_station_no play_favourite play_favourite_number
play_favourite_radio_station play_file play_from_queue play_m3u play_sharelink
play_uri previous relative_bass relative_sub_gain relative_treble
relative_volume remove_alarm remove_current_track_from_queue
remove_favourite remove_favourite_number remove_from_playlist remove_from_queue
remove_last_track_from_queue rename rename_favourite rename_favourite_number
reorder_queue save_queue seek seek_back seek_forward
separate_satellite_speakers set_queue_position sleep_at snooze_alarm stop
stop_all switch_to_tv transfer_playback ungroup ungroup_all
ungroup_all_in_group unpair wait_end_track wait_start wait_stop
wait_stop_not_pause wait_stopped_for wait_stopped_for_not_pause
""".split()

# Tested separately, below and in test_announce_all.py
# and in test_scene_actions.py
TESTED_ELSEWHERE = [
    "add_sharelink_to_queue",
    "announce_all",
    "apply_scene",
    "copy_alarm",
    "delete_scene",
    "list_scenes",
    "save_scene",
]

# No speaker name in a command line, so no output
SEQUENCE_ACTIONS = json_output.WAIT_ACTIONS + json_output.LOOP_ACTIONS


def test_every_action_is_covered():
    actions = {e.name for e in action_catalogue.entries()}
    skipped = set(json_output.REFUSED_ACTIONS) | set(SEQUENCE_ACTIONS)
    with_cases = {json_output.full_action_name(c.action) for c in CASES}
    covered = with_cases | set(NO_RESULT) | set(TESTED_ELSEWHERE)
    assert sorted(actions - skipped - covered) == []
    assert sorted(covered - actions) == []


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_json_result(case, replaced, monkeypatch):  # noqa: F811
    replaced(case)
    monkeypatch.setattr(api, "SoCo", Speaker)
    monkeypatch.setattr(utils, "API", True)
    speaker = case.speaker()
    code, output, error = api.run_command(
        speaker, case.action, *case.args, json_output=True
    )
    assert code == 0
    if case.id == "sysinfo":
        assert "Could not get speaker_info for Loft" in error
    else:
        # Anything that an action prints ends up here
        assert error == ""
    assert json.loads(output) == {
        "speaker": speaker.player_name,
        "action": json_output.full_action_name(case.action),
        "result": case.result,
    }


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(api, "SoCo", Speaker)
    monkeypatch.setattr(utils, "API", True)

    def run_json(speaker, *args):
        code, output, error = api.run_command(speaker, *args, json_output=True)
        return code, json.loads(output)["result"] if output else None, error

    return run_json


def test_sharelink_position(run, monkeypatch):
    plugin = SimpleNamespace(
        is_share_link=lambda uri: True,
        add_share_link_to_queue=lambda uri, position: position,
    )
    monkeypatch.setattr(action_processor, "ShareLinkPlugin", lambda speaker: plugin)
    monkeypatch.setattr(
        action_processor, "save_queue_insertion_position", lambda position: None
    )
    assert run(make_speaker(), "add_sharelink_to_queue", "x") == (0, 6, "")


def test_copied_alarm_id(run, monkeypatch):
    copied = alarm("3", make_speaker("Study"), time(6, 45))
    copied.save = lambda: setattr(copied, "alarm_id", "9")
    monkeypatch.setattr(alarms, "_get_alarms", lambda speaker: [copied])
    assert run(make_speaker(), "copy_alarm", "3") == (0, "9", "")


def test_missing_alarm_is_reported_on_stderr(run, monkeypatch):
    monkeypatch.setattr(alarms, "_get_alarms", lambda speaker: [])
    speaker = make_speaker()
    for args in [("remove_alarm", "3"), ("modify_alarm", "3", "_,_,_,_,_,_,_,_")]:
        code, output, error = api.run_command(speaker, *args, json_output=True)
        assert (code, output) == (1, "")
        assert "not found" in error
        assert api.run_command(speaker, *args)[0] == 0


@pytest.mark.parametrize(
    "args",
    [
        ["play_mode", "rubbish"],
        ["buttons", "maybe"],
        ["play_m3u", "/no/such/file.m3u"],
        ["play_directory", "/no/such/directory"],
        ["search_library", "x", "not_strict"],
        ["if_playing", "buttons", "maybe"],
    ],
)
def test_reported_error_is_a_failure(run, args):
    code, output, error = api.run_command(make_speaker(), *args, json_output=True)
    assert (code, output) == (1, "")
    assert "Error:" in error
    # The exit code for text output is unchanged
    assert api.run_command(make_speaker(), *args)[0] == 0


def test_failure_does_not_affect_the_next_command(run):
    run(make_speaker(), "buttons", "maybe")
    assert run(make_speaker(), "buttons") == (0, True, "")


@pytest.mark.parametrize(
    "action", ["list_playlist_tracks", "list_library_playlist_tracks"]
)
def test_text_header_comes_before_the_tracks_are_fetched(run, action):
    def fails(*args, **kwargs):
        raise OSError("Timed out")

    speaker = make_speaker()
    speaker.music_library.browse_by_idstring = fails
    name = "Zen" if action == "list_playlist_tracks" else "Radio 3"
    _, output, _ = api.run_command(speaker, action, name)
    assert "Playlist: " + name in output


def test_alarm_title_that_is_a_uri_is_unchanged(run, monkeypatch):
    uri = "http://h/p?a=1&copy=2&section=3"
    speaker = make_speaker()
    monkeypatch.setattr(
        alarms, "_get_alarms", lambda s: [alarm("3", speaker, time(6, 45), uri=uri)]
    )
    assert run(speaker, "alarms")[1][0]["title"] == uri


def test_speaker_can_have_any_name(run):
    speaker = make_speaker("Bonded")
    speaker.all_zones = [speaker]
    result = run(speaker, "sysinfo")[1][0]
    assert (result["name"], result["coordinator"]) == ("Bonded", "Bonded")


@pytest.mark.parametrize(
    "narrators, expected",
    [
        ("<r:narrator>Ann</r:narrator><r:narrator>Bob</r:narrator>", "Ann, Bob"),
        ('<r:narrator id="3">Ann</r:narrator>', "Ann"),
    ],
)
def test_metadata_is_always_text(run, narrators, expected):
    metadata = AUDIOBOOK["metadata"].replace(
        "<r:narrator>Reader</r:narrator>", narrators
    )
    _, result, _ = run(playing(dict(AUDIOBOOK, metadata=metadata))(), "track")
    assert result["narrator"] == expected


def test_audiobook_without_a_narrator_keeps_its_title(run):
    info = dict(
        AUDIOBOOK, metadata=AUDIOBOOK["metadata"].replace("r:narrator", "r:other")
    )
    _, result, _ = run(playing(info, channel="The Book")(), "track")
    assert (result["title"], result["book"]) == ("Chapter 1", "The Book")
    assert result["narrator"] is None
