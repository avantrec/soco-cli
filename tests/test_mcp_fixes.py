"""Tests for bug fixes in the MCP server."""

import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("mcp")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_mcp_server import FakeProc, call, call_raw  # noqa: E402

from soco_cli import mcp_runner  # noqa: E402
from soco_cli.async_ops import ActiveAsyncOps  # noqa: E402
from soco_cli.mcp_server import ServerConfig, build_server  # noqa: E402


class FakeSpeaker:
    """Performs the queue actions"""

    player_name = "Kitchen"
    ip_address = "10.0.0.1"
    port = 1400

    def __init__(self, *queue):
        self.queue = list(queue)
        self.playing = None
        self.fails = ()
        self.added = ["new 1", "new 2"]
        self.actions = []

    def run(self, _, action, *args, **__):
        self.actions.append((action,) + args)
        if action in self.fails:
            return 1, "", "Error: {} failed".format(action)
        if action == "queue_length":
            return 0, str(len(self.queue)), ""
        if action in ("add_playlist_to_queue", "add_library_playlist_to_queue"):
            self.queue += self.added
        elif action == "play_from_queue":
            self.playing = self.queue[int(args[0]) - 1]
        elif action == "remove_from_queue":
            first, last = args[0].split("-")
            del self.queue[int(first) - 1 : int(last)]
        return 0, "", ""


@pytest.fixture
def speaker(monkeypatch):
    speaker = FakeSpeaker("old 1", "old 2", "old 3")
    monkeypatch.setattr(mcp_runner, "get_soco_object", lambda *_, **__: (speaker, ""))
    monkeypatch.setattr(mcp_runner, "run_command", speaker.run)
    monkeypatch.setattr(mcp_runner, "playlist_exists", lambda *_: True)
    return speaker


@pytest.fixture
def mp3(tmp_path):
    path = tmp_path / "a.mp3"
    path.touch()
    return str(path)


def error(name, args, server=None):
    result = call_raw(server or build_server(ServerConfig()), name, args)
    assert result.is_error
    return result.content[0].text


# Commands that could leave the speakers in the wrong state

PLAYLIST = {"speaker": "Kitchen", "name": "Zen"}


@pytest.mark.parametrize("queue", [[], ["old 1"], ["old 1", "old 2", "old 3"]])
def test_play_playlist_replaces_the_queue(speaker, queue):
    speaker.queue = queue
    call(build_server(ServerConfig()), "play_playlist", PLAYLIST)
    assert speaker.queue == ["new 1", "new 2"]
    assert speaker.playing == "new 1"


def test_queue_is_kept_if_a_playlist_cannot_be_added(speaker):
    speaker.fails = ("add_playlist_to_queue",)
    assert "add_playlist_to_queue failed" in error("play_playlist", PLAYLIST)
    assert speaker.queue == ["old 1", "old 2", "old 3"] and not speaker.playing


def test_queue_is_kept_if_a_playlist_is_empty(speaker):
    speaker.added = []
    assert "'Zen' is empty" in error("play_playlist", PLAYLIST)
    assert speaker.queue == ["old 1", "old 2", "old 3"] and not speaker.playing


def test_old_tracks_that_cannot_be_removed_are_reported(speaker):
    speaker.fails = ("remove_from_queue",)
    text = error("play_playlist", PLAYLIST)
    assert "playing" in text and "couldn't be removed" in text
    assert speaker.playing == "new 1"


# Stands in for a 'sonos' command, which cleans up when it's interrupted
COMMAND = """
import signal, sys, time
def clean_up(*_):
    with open(sys.argv[1], "w") as f:
        f.write("cleaned up")
    sys.exit(0)
signal.signal(signal.SIGINT, {})
print("started", flush=True)
time.sleep(30)
"""


@pytest.mark.skipif(os.name == "nt", reason="Windows can only end a process")
def test_command_that_times_out_can_clean_up(tmp_path):
    path = tmp_path / "result"
    argv = [sys.executable, "-c", COMMAND.format("clean_up"), str(path), "--", "x"]
    with pytest.raises(mcp_runner.ToolError, match="Timed out after 2 s"):
        mcp_runner.run_foreground(argv, 2)
    assert path.read_text() == "cleaned up"


def test_command_that_ignores_an_interrupt_is_ended(monkeypatch):
    monkeypatch.setattr(mcp_runner, "CLEAN_UP_TIME_S", 0.5)
    argv = [sys.executable, "-c", COMMAND.format("signal.SIG_IGN"), "--", "x"]
    start = time.time()
    with pytest.raises(mcp_runner.ToolError, match="Timed out"):
        mcp_runner.run_foreground(argv, 2)
    assert time.time() - start < 10


def test_foreground_commands_cannot_read_the_protocol():
    argv = [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"]
    assert mcp_runner.run_process(argv, timeout=20).stdout.strip() == "''"


@pytest.mark.parametrize(
    "action, args, message",
    [
        ("wait_stopped_for", ["bogus"], "Time h/m/s or HH:MM:SS"),
        ("wsf", [], "takes 1 parameter"),
        ("wait_start", ["10s"], "takes no parameters"),
        ("wait_for", ["-5"], "Time h/m/s or HH:MM:SS"),
        ("wait_until", ["25:00"], "24hr HH:MM"),
        ("play_file", ["/no/such.mp3"], "'/no/such.mp3' not found"),
        ("play_file", [], "takes 1 or more"),
        ("play_dir", ["/no/such"], "'/no/such' not found"),
        ("play_m3u", ["a", "b", "c"], "takes 1 or 2"),
        ("announce", ["/no/such.mp3", "20"], "'/no/such.mp3' not found"),
        ("announce", ["MP3", "loud"], "volume"),
        ("announce_all", ["MP3", "101"], "volume"),
        ("play_file", [__file__], "Unsupported file type"),
    ],
)
def test_invalid_command_leaves_the_earlier_one_running(
    speaker, monkeypatch, mp3, action, args, message
):
    args = [mp3 if arg == "MP3" else arg for arg in args]
    popen = MagicMock(return_value=FakeProc(101))
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", popen)
    operations = ActiveAsyncOps()
    server = build_server(ServerConfig(), operations)
    call(server, "run_background", {"speaker": "Kitchen", "action": "wait_start"})
    text = error(
        "run_background", {"speaker": "Kitchen", "action": action, "args": args}, server
    )
    assert message in text
    assert operations.get_async_pid("10.0.0.1") == 101
    assert popen.call_count == 1


@pytest.mark.parametrize(
    "action, args",
    [
        ("wait_stopped_for", ["1h"]),
        ("wait", ["00:10"]),
        ("wait_until", ["22:00"]),
        ("wait_end_track", []),
        ("play_file", ["MP3", "MP3", "_end_on_pause_"]),
        ("play_m3u", [__file__, "s"]),
        ("play_directory", [os.path.dirname(__file__)]),
        ("announce", ["MP3", "20"]),
        ("announce_all", ["MP3"]),
    ],
)
def test_valid_background_commands_are_started(speaker, monkeypatch, mp3, action, args):
    args = [mp3 if arg == "MP3" else arg for arg in args]
    popen = MagicMock(return_value=FakeProc(101))
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", popen)
    arguments = {"speaker": "Kitchen", "action": action, "args": args}
    call(build_server(ServerConfig(), ActiveAsyncOps()), "run_background", arguments)
    assert popen.call_args[0][0][-len(args) - 2 :] == ["10.0.0.1", action] + args
