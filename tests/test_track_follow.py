"""Tests for what 'track_follow' prints. See also test_small_fixes.py."""

import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from soco_cli import track_follow


class Finished(BaseException):
    pass


@pytest.fixture
def follow(monkeypatch, capsys):
    """Returns what's printed for one track"""

    def _follow(track, compact=False):
        results = [("state", "PLAYING"), ("track", track)]

        def run_command(speaker, action, **kwargs):
            if not results:
                raise Finished
            expected, output = results.pop(0)
            assert action == expected
            return 0, output, ""

        monkeypatch.setattr(track_follow, "run_command", run_command)
        with pytest.raises(Finished):
            track_follow.track_follow(
                SimpleNamespace(player_name="Gym"),
                break_on_pause=False,
                compact=compact,
            )
        return capsys.readouterr().out

    return _follow


def track(**elements):
    lines = ["   {}:     {}".format(key, value) for key, value in elements.items()]
    return "\n".join([" Playback is in progress:"] + lines)


@pytest.mark.parametrize("text", ["Uriah Heep", "MERCURIAL URI", "Playback Time"])
def test_any_text_is_shown(follow, text):
    output = follow(track(Artist=text, Title="Song", Album="B"))
    assert output.splitlines()[2:] == [
        "   Artist:     " + text,
        "   Title:     Song",
        "   Album:     B",
    ]


def test_addresses_are_not_shown(follow):
    output = follow(track(Title="Song", URI="x-file://a", Uri="x-file://b", Album="B"))
    assert "x-file" not in output
    assert "Song" in output and "Album" in output


@pytest.mark.parametrize("compact", [True, False])
def test_line_in(follow, compact):
    output = follow("Using Line In (state: PLAYING)", compact)
    assert "Playing from Line In" in output


@pytest.mark.parametrize("compact", [True, False])
def test_title_that_mentions_line_in(follow, compact):
    output = follow(track(Artist="A", Title="Using Line In"), compact)
    assert "Using Line In" in output
    assert "Playing from Line In" not in output


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("output", [" Playback is in progress:", ""])
def test_no_details(follow, output, compact):
    assert "No track details" in follow(output, compact)


def test_compact_values_can_look_like_names(follow):
    output = follow(track(Artist="A", Title="Song", Album="Title: The Album"), True)
    assert output.strip().endswith("Artist: A | Album: Title: The Album | Title: Song")


PIPED = """
import time
from types import SimpleNamespace
from soco_cli import track_follow
def run_command(speaker, action, **kwargs):
    if action == "wait_end_track":
        time.sleep(60)
    return 0, "PLAYING" if action == "state" else " Playback:\\n   Title: Song", ""
track_follow.run_command = run_command
track_follow.track_follow(SimpleNamespace(player_name="Gym"), compact=True)
"""


def test_piped_output_is_not_delayed():
    process = subprocess.Popen(
        [sys.executable, "-c", PIPED],
        stdout=subprocess.PIPE,
        universal_newlines=True,
    )
    timer = threading.Timer(15, process.kill)
    timer.start()
    try:
        assert process.stdout.readline() == "\n"
        assert "Title: Song" in process.stdout.readline()
    finally:
        timer.cancel()
        process.kill()
        process.communicate()
