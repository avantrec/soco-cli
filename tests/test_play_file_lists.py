"""Tests that 'play_m3u' and 'play_directory' report failures."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import api, play_local_file_lists


@pytest.fixture
def played(monkeypatch):
    tracks = []

    class FakeSpeaker(SimpleNamespace):
        pass

    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    monkeypatch.setattr(
        play_local_file_lists,
        "play_local_file",
        lambda speaker, track: tracks.append(track) or True,
    )
    speaker = FakeSpeaker(player_name="Gym", is_coordinator=True)
    return SimpleNamespace(speaker=speaker, tracks=tracks)


@pytest.fixture
def music(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.mp3").write_bytes(b"")
    (tmp_path / "list.m3u").write_text("#EXTM3U\na.mp3\n")
    (tmp_path / "empty.m3u").write_text("#EXTM3U\n")
    (tmp_path / "gone.m3u").write_text("#EXTM3U\nb.mp3\nc.mp3\n")
    (tmp_path / "partial.m3u").write_text("#EXTM3U\nb.mp3\na.mp3\nlist.m3u\n")
    (tmp_path / "empty_dir").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    "action, name, options, message",
    [
        ("play_m3u", "missing.m3u", [], "not found"),
        ("play_m3u", "empty.m3u", [], "No tracks found"),
        ("play_m3u", "list.m3u", ["x"], "Invalid option"),
        ("play_directory", "missing", [], "not found"),
        ("play_directory", "a.mp3", [], "is not a directory"),
        ("play_directory", "empty_dir", [], "No audio files found"),
        ("play_directory", "empty_dir", ["r"], "No audio files found"),
        ("play_directory", "", ["x"], "Invalid option"),
    ],
)
@pytest.mark.parametrize("json_output", [False, True])
def test_failures(played, music, action, name, options, message, json_output):
    code, output, error = api.run_command(
        played.speaker, action, str(music / name), *options, json_output=json_output
    )
    assert (code, output) == (1, "") and message in error
    assert played.tracks == []


@pytest.mark.parametrize(
    "action, name", [("play_m3u", "list.m3u"), ("play_directory", "")]
)
def test_success(played, music, action, name):
    assert api.run_command(played.speaker, action, str(music / name)) == (0, "", "")
    assert played.tracks == [str(music / "a.mp3")]


@pytest.mark.parametrize("options", [[], ["r"], ["s"]])
@pytest.mark.parametrize("json_output", [False, True])
def test_no_files_that_can_be_played(played, music, options, json_output):
    code, _, error = api.run_command(
        played.speaker,
        "play_m3u",
        str(music / "gone.m3u"),
        *options,
        json_output=json_output,
    )
    assert code == 1
    assert "None of the files could be played" in error
    # The output isn't shown if an action fails, so the error names a file
    assert "b.mp3" in error or "c.mp3" in error
    assert played.tracks == []


def test_missing_and_unsupported_files_are_skipped(played, music):
    code, _, error = api.run_command(
        played.speaker, "play_m3u", str(music / "partial.m3u")
    )
    assert (code, error) == (0, "")
    assert played.tracks == [str(music / "a.mp3")]


def test_random_track_is_one_that_can_be_played(played, music, monkeypatch):
    monkeypatch.setattr(play_local_file_lists, "choice", lambda tracks: tracks[0])
    result = api.run_command(
        played.speaker, "play_m3u", str(music / "partial.m3u"), "r"
    )
    assert result[0] == 0
    assert played.tracks == [str(music / "a.mp3")]


def test_failure_to_play_a_file_is_a_failure(played, music, monkeypatch):
    monkeypatch.setattr(
        play_local_file_lists, "play_local_file", lambda speaker, track: False
    )
    code, _, _ = api.run_command(played.speaker, "play_m3u", str(music / "list.m3u"))
    assert code == 1


def test_m3u_in_another_directory(played, music):
    """Tracks are relative to the M3U file, and the working directory is kept."""
    (music / "sub").mkdir()
    (music / "sub" / "d.mp3").write_bytes(b"")
    (music / "sub" / "list.m3u").write_text("#EXTM3U\nd.mp3\n../a.mp3\n")
    m3u_file = os.path.join("sub", "list.m3u")
    for _ in range(2):
        assert api.run_command(played.speaker, "play_m3u", m3u_file)[0] == 0
    assert [os.path.realpath(track) for track in played.tracks] == [
        os.path.realpath(str(music / name)) for name in ("sub/d.mp3", "a.mp3")
    ] * 2
    assert os.getcwd() == os.path.realpath(str(music))


def test_interactive_option_stops_reading_keys_at_end_of_input(monkeypatch):
    speaker = MagicMock()
    # Ends the test if it carries on reading
    speaker.stop.side_effect = AssertionError("still reading keys")
    monkeypatch.setattr(play_local_file_lists, "create_soco", lambda *_: speaker)
    monkeypatch.setattr(
        play_local_file_lists, "open", lambda _: MagicMock(), raising=False
    )
    monkeypatch.setattr(play_local_file_lists.sys, "stdin", None)
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=[EOFError(), "n"]))
    play_local_file_lists.interaction_manager("10.0.0.1")
