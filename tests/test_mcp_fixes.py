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

from soco_cli import mcp_everyday, mcp_runner, mcp_server  # noqa: E402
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
        # Successive playback states; the last one is repeated
        self.states = ["TRANSITIONING", "PLAYING"]
        self.added = ["new 1", "new 2"]
        self.actions = []

    def run(self, _, action, *args, **__):
        self.actions.append((action,) + args)
        if action in self.fails:
            return 1, "", "Error: {} failed".format(action)
        if action == "queue_length":
            return 0, str(len(self.queue)), ""
        if action == "state":
            states = self.states
            return 0, states.pop(0) if len(states) > 1 else states[0], ""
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


@pytest.fixture
def quick(monkeypatch):
    for name in ("STATE_INTERVAL_S", "STOPPED_LIMIT_S", "STARTING_LIMIT_S"):
        monkeypatch.setattr(mcp_everyday, name, 0.01)


@pytest.mark.parametrize("old", [[], ["old 1"], ["old 1", "old 2"]])
@pytest.mark.parametrize("fails, state", [("play_from_queue", ""), ("", "STOPPED")])
def test_queue_is_kept_if_a_playlist_cannot_be_played(
    speaker, quick, old, fails, state
):
    speaker.queue = list(old)
    speaker.fails = (fails,)
    speaker.states = [state]
    text = error("play_playlist", PLAYLIST)
    assert "'Zen' can't be played" in text
    assert speaker.queue == old


def test_new_tracks_that_cannot_be_removed_are_reported(speaker, quick):
    speaker.states = ["STOPPED"]
    speaker.fails = ("remove_from_queue",)
    text = error("play_playlist", PLAYLIST)
    assert "can't be played" in text and "still in the queue" in text


@pytest.mark.parametrize(
    "states", [["STOPPED", "TRANSITIONING", "PLAYING"], ["TRANSITIONING"]]
)
def test_playlist_that_is_slow_to_start_is_kept(speaker, monkeypatch, states):
    monkeypatch.setattr(mcp_everyday, "STATE_INTERVAL_S", 0.01)
    monkeypatch.setattr(mcp_everyday, "STARTING_LIMIT_S", 0.1)
    speaker.states = states
    call(build_server(ServerConfig()), "play_playlist", PLAYLIST)
    assert speaker.queue == ["new 1", "new 2"]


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


# Wrong or missing results


@pytest.mark.parametrize(
    "name, expected",
    [
        ("1989", ("play_fav", "1989")),
        ("3", ("play_favourite_number", "3")),
        ("Radio 4", ("play_fav", "Radio 4")),
    ],
)
def test_favourites_with_numeric_names(speaker, name, expected):
    favourites = [SimpleNamespace(title=t) for t in ("1989", "Radio 4")]
    speaker.music_library = MagicMock()
    speaker.music_library.get_sonos_favorites.return_value = favourites
    arguments = {"speaker": "Kitchen", "name": name}
    call(build_server(ServerConfig()), "play_favourite", arguments)
    assert speaker.actions == [expected]


@pytest.fixture
def background(monkeypatch):
    """A server with simulated processes, and speakers Kitchen and Study"""
    addresses = {"kitchen": "10.0.0.1", "study": "10.0.0.2"}
    addresses.update({address: address for address in addresses.values()})

    def resolve(name, _):
        if name.lower() not in addresses:
            raise mcp_runner.ToolError("not found")
        return addresses[name.lower()]

    def popen(*_, **__):
        processes.append(FakeProc(101 + len(processes)))
        return processes[-1]

    def kill(pid, _):
        processes[pid - 101].returncode = 0

    processes = []
    monkeypatch.setattr(mcp_runner, "resolve_address", resolve)
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", popen)
    monkeypatch.setattr("soco_cli.async_ops.kill", kill)
    server = build_server(ServerConfig(), ActiveAsyncOps())

    def start(line):
        arguments = {"command_line": line, "background": True}
        return call(server, "run_sequence", arguments)["pid"]

    return SimpleNamespace(server=server, processes=processes, start=start)


@pytest.mark.parametrize(
    "line, stopped",
    [
        ("Study wait_end_track : Study stop", 1),
        ("wait 1h : study pause", 1),
        ("10.0.0.2 wait_stop", 1),
        ("_all_ wait_stop", 1),
        ("wait 1h : Kitchen pause", 0),
        ("Nowhere pause : loop", 0),
        # A favourite called 'Study'
        ("Kitchen play_fav Study", 0),
    ],
)
def test_stop_background_includes_sequences(background, line, stopped):
    background.start(line)
    arguments = {"speaker": "Study"}
    assert call(background.server, "stop_background", arguments)["stopped"] == stopped
    assert (background.processes[0].poll() is not None) == bool(stopped)


def test_list_background(background):
    server = background.server
    assert call(server, "list_background") == []
    for line in ("Study wait_stop", "Kitchen wait_stop", "wait 1h", "wait 2h"):
        background.start(line)
    background.processes[0].returncode = 0
    background.processes[1].returncode = 3
    call(server, "run_background", {"speaker": "Study", "action": "wait_start"})
    call(server, "stop_background", {"speaker": "Study"})
    rows = call(server, "list_background")
    assert [(r["command"], r["status"]) for r in rows] == [
        ("Study wait_stop", "finished"),
        ("Kitchen wait_stop", "failed"),
        ("wait 1h", "running"),
        ("wait 2h", "running"),
        ("10.0.0.2 wait_start", "stopped"),
    ]
    assert rows[1]["exit_code"] == 3 and rows[2]["exit_code"] is None
    assert rows[0]["pid"] == 101 and rows[0]["started"]


def test_command_that_has_not_stopped_yet(background, monkeypatch):
    """It can take a while to clean up"""
    monkeypatch.setattr("soco_cli.async_ops.kill", lambda *_: None)
    background.start("Study wait_stop")
    assert call(background.server, "stop_background")["stopped"] == 1
    (row,) = call(background.server, "list_background")
    assert row["status"] == "stopping"
    background.processes[0].returncode = 0
    (row,) = call(background.server, "list_background")
    assert row["status"] == "stopped"


def test_list_background_gives_the_error(monkeypatch):
    """This really runs a command, which fails after the startup check"""
    monkeypatch.setattr(mcp_runner, "BACKGROUND_STARTUP_CHECK_S", 0.01)
    code = "import sys, time; time.sleep(1); sys.exit('Error: no \u65e5')"
    monkeypatch.setattr(
        mcp_runner, "sonos_argv", lambda t, _: [sys.executable, "-c", code, "--"] + t
    )
    server = build_server(ServerConfig(), ActiveAsyncOps())
    call(server, "run_sequence", {"command_line": "wait 1", "background": True})
    for _ in range(100):
        (row,) = call(server, "list_background")
        if row["status"] != "running" and row["error"]:
            break
        time.sleep(0.1)
    assert (row["status"], row["error"]) == ("failed", "Error: no \u65e5")


def test_list_background_forgets_old_commands(background):
    for i in range(60):
        background.start("wait {}".format(i + 1))
        if i:
            background.processes[i].returncode = 0
    rows = call(background.server, "list_background")
    assert len(rows) == 1 + mcp_runner.FINISHED_COMMANDS_KEPT
    assert rows[0]["command"] == "wait 1" and rows[-1]["command"] == "wait 60"


def test_macro_file_that_cannot_be_read(tmp_path):
    server = build_server(ServerConfig(macro_file=str(tmp_path / "none.txt")))
    for name, arguments in (("list_macros", {}), ("run_macro", {"name": "x"})):
        assert "none.txt" in error(name, arguments, server)


def test_foreground_output_can_be_any_text(monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    argv = [sys.executable, "-c", r"print('K\u00fcche \u65e5')", "--", "x"]
    assert mcp_runner.run_foreground(argv, 20)["output"] == "K\u00fcche \u65e5"


# Smaller points


def test_parameters_can_be_numbers(speaker, monkeypatch, tmp_path):
    server = build_server(ServerConfig(macro_file=str(tmp_path / "m.txt")))
    for value, text in ((30, "30"), (-5, "-5"), (2.5, "2.5"), (30.0, "30"), ("7", "7")):
        arguments = {"speaker": "Kitchen", "action": "volume", "args": [value]}
        call(server, "run_action", arguments)
        assert speaker.actions[-1] == ("volume", text)
    arguments = {"speaker": "Kitchen", "action": "mute", "args": [True]}
    call(server, "run_action", arguments)
    assert speaker.actions[-1] == ("mute", "on")

    run = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(mcp_runner, "run_process", run)
    (tmp_path / "m.txt").write_text("vol = Kitchen volume %1\n")
    call(server, "run_macro", {"name": "vol", "args": [15]})
    assert run.call_args[0][0][-1] == "15"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("One. Two.", "One."),
        ("Waits, e.g. 10s or 5m. Then more.", "Waits, e.g. 10s or 5m."),
        ("Ends it, i.e. stops. More.", "Ends it, i.e. stops."),
        ("Only one", "Only one"),
        ("Name, port, etc. More.", "Name, port, etc."),
    ],
)
def test_first_sentence(text, expected):
    assert mcp_server._first_sentence(text) == expected


@pytest.mark.parametrize(
    "origin, status",
    [
        (None, 200),
        ("http://localhost:3000", 200),
        ("http://127.0.0.1", 200),
        ("http://[::1]:80", 200),
        ("http://evil.com", 403),
        ("http://localhost.evil.com", 403),
        ("null", 403),
        ("http://[bad", 403),
    ],
)
def test_requests_from_other_websites_are_refused(origin, status):
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route
    from starlette.testclient import TestClient

    routes = [Route("/mcp", lambda _: Response("ok"), methods=["POST"])]
    app = mcp_server._refuse_other_origins(Starlette(routes=routes))
    headers = {"Origin": origin} if origin else {}
    assert TestClient(app).post("/mcp", headers=headers).status_code == status
