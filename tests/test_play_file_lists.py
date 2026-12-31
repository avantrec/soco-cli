"""Tests that 'play_m3u' and 'play_directory' report failures."""

from types import SimpleNamespace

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
    # 'play_m3u' changes the working directory; this restores it afterwards
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.mp3").write_bytes(b"")
    (tmp_path / "list.m3u").write_text("#EXTM3U\na.mp3\n")
    (tmp_path / "empty.m3u").write_text("#EXTM3U\n")
    return tmp_path


@pytest.mark.parametrize(
    "action, name, options, message",
    [
        ("play_m3u", "missing.m3u", [], "not found"),
        ("play_m3u", "empty.m3u", [], "No tracks found"),
        ("play_m3u", "list.m3u", ["x"], "Invalid option"),
        ("play_directory", "missing", [], "not found"),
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
