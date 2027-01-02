"""Tests for bug fixes in the HTTP API server."""

import io
import itertools
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from subprocess import CalledProcessError
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from soco_cli import async_ops, http_api, macros, utils


@pytest.fixture
def server(monkeypatch):
    """A test client, which records the commands run in subprocesses"""
    speaker = SimpleNamespace(player_name="Kitchen", ip_address="10.0.0.1", port=1400)

    def get_speaker(name, use_local_speaker_list=False):
        client.lookups.append(name)
        if name in ("Kitchen", "Kitchen/Diner"):
            return speaker, ""
        return None, "Error: Speaker not found"

    def popen(argv, **_):
        client.commands.append(argv[3:])
        return MagicMock(pid=1)

    def check_output(argv, **_):
        client.commands.append(argv[3:])
        return b"done\n"

    def run(device, action, *args, **_):
        client.actions.append([action, *args])
        return 0, "", ""

    monkeypatch.setattr(http_api, "MACROS", {"vol": "Kitchen volume %1"})
    monkeypatch.setattr(http_api, "USE_LOCAL", False)
    monkeypatch.setattr(http_api, "ASYNC_OPS", http_api.ActiveAsyncOps())
    monkeypatch.setattr(http_api, "get_speaker", get_speaker)
    monkeypatch.setattr(http_api, "Popen", popen)
    monkeypatch.setattr(http_api, "check_output", check_output)
    monkeypatch.setattr(http_api, "sc_run", run)
    client = TestClient(http_api.sc_app, raise_server_exceptions=False)
    client.lookups, client.commands, client.actions = [], [], []
    return client


def after_options(command):
    return command[command.index("--") + 1 :]


# Requests can't use the options of the 'sonos' command, some of which write
# files


@pytest.mark.parametrize(
    "url", ["/Kitchen/async_volume/{}", "/macro/vol/{}", "/macro/async_vol/{}"]
)
@pytest.mark.parametrize("option", ["--save_aliases=x", "--overwrite_aliases=x", "-i"])
def test_parameters_are_not_options(server, url, option):
    assert server.get(url.format(option)).status_code == 200
    (command,) = server.commands
    assert after_options(command) == ["10.0.0.1", "volume", option]


def test_generic_macro_arguments_are_not_options(server):
    http_api.MACROS["__"] = "%1 %2 %3"
    server.get("/macro/__/--save_aliases=x/Kitchen/volume")
    (command,) = server.commands
    assert after_options(command) == ["--save_aliases=x", "10.0.0.1", "volume"]


def test_macro_definitions_can_start_with_options(server):
    http_api.MACROS["now"] = "--json --log=info Kitchen seek %1"
    server.get("/macro/now/--version")
    (command,) = server.commands
    assert command[-6:-3] == ["--json", "--log=info", "--"]
    assert command[-2:] == ["seek", "--version"]


def test_sonos_does_not_see_options(monkeypatch):
    """This really runs a command. Nothing listens on the speaker's address."""
    monkeypatch.setattr(http_api, "MACROS", {"any": "127.0.0.1:1 volume %1"})
    monkeypatch.setattr(http_api, "USE_LOCAL", False)
    monkeypatch.setattr(http_api, "_substitute_speaker_ips", lambda macro: macro)
    client = TestClient(http_api.sc_app)
    result = client.get("/macro/any/--version").json()["result"]
    assert "Error" in result and sys.version.split()[0] not in result


# Wrong or missing results


def options(command):
    return command[: command.index("--")]


@pytest.mark.parametrize("url", ["/Kitchen/async_mute/on", "/macro/vol/5"])
@pytest.mark.parametrize("use_local", [False, True])
def test_commands_use_the_options_of_the_server(server, monkeypatch, url, use_local):
    """$SPKR is ignored, and the local speaker list is used if the server does"""
    monkeypatch.setattr(http_api, "USE_LOCAL", use_local)
    server.get(url)
    (command,) = server.commands
    assert options(command) == ["--no-env"] + (["-l"] if use_local else [])


def test_one_async_action_at_a_time(server, monkeypatch):
    """However close together the requests are"""
    running = set()

    class Process:
        def __init__(self, *_, **__):
            time.sleep(0.02)
            self.pid = next(pids)
            running.add(self.pid)

        def poll(self):
            return None if self.pid in running else 0

    pids = itertools.count(1)
    monkeypatch.setattr(http_api, "Popen", Process)
    monkeypatch.setattr(async_ops, "kill", lambda pid, _: running.discard(pid))
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda _: http_api.command_core("Kitchen", "async_play_file", "a.mp3"),
                range(8),
            )
        )
    assert len(running) == 1
    assert server.get("/cancel_async").json() == {"cancelled": 1}


@pytest.mark.parametrize(
    "url, expected",
    [
        ("/macro/fav/AC%2FDC", ["AC/DC"]),
        ("/macro/fav/AC%2FDC/Rock%2FPop", ["AC/DC", "Rock/Pop"]),
        ("/macro/fav/AC%252FDC", ["AC%2FDC"]),
        ("/macro/fav/_/b", ["b"]),
    ],
)
def test_macro_arguments_can_contain_slashes(server, url, expected):
    http_api.MACROS["fav"] = "Kitchen play_fav %1 %2"
    response = server.get(url).json()
    assert response["result"] == "done"
    assert after_options(server.commands[0]) == ["10.0.0.1", "play_fav"] + expected


def test_speaker_names_can_contain_slashes(server):
    response = server.get("/Kitchen%2FDiner/play_fav/AC%2FDC").json()
    assert (response["exit_code"], response["args"]) == (0, ["AC/DC"])
    assert server.lookups == ["Kitchen/Diner"]
    assert server.actions == [["play_fav", "AC/DC"]]


def test_reload_forgets_deleted_macros(server, monkeypatch, tmp_path):
    path = tmp_path / "macros.txt"
    monkeypatch.setattr(http_api, "MACRO_FILE", str(path))
    path.write_text("old = Kitchen pause\nkeep = Kitchen volume 1\n")
    assert set(server.get("/macros/reload").json()) == {"__", "old", "keep"}
    path.write_text("keep = Kitchen volume 2\n")
    macros = server.get("/macros/reload").json()
    assert set(macros) == {"__", "keep"} and macros["keep"] == "Kitchen volume 2"
    assert server.get("/macros/list").json() == macros


def test_reload_failure_is_reported(server, monkeypatch, tmp_path):
    """The macros are then kept"""
    monkeypatch.setattr(http_api, "MACRO_FILE", str(tmp_path / "missing.txt"))
    macros = server.get("/macros/reload").json()
    assert macros["vol"] == "Kitchen volume %1"
    assert "missing.txt" in macros["error_msg"]
    assert "error_msg" not in server.get("/macros/list").json()


def test_empty_macro_parameters_are_kept(server):
    http_api.MACROS["scene"] = 'Kitchen some_action "" %1'
    server.get("/macro/scene/b")
    assert after_options(server.commands[0]) == ["10.0.0.1", "some_action", "", "b"]


TRACK = "https://music.apple.com/gb/album/x/123?i=456"


@pytest.mark.parametrize(
    "path, expected",
    [
        ("sharelink/" + TRACK, [TRACK]),
        ("play_uri/http://h/a.mp3?a=1&b=x%26y", ["http://h/a.mp3?a=1&b=x%26y"]),
        # The '?json=true' option isn't part of the link
        ("sharelink/" + TRACK + "&json=false", [TRACK]),
        ("sharelink/https://h/x/1?json=false", ["https://h/x/1"]),
        # Only links have queries
        ("volume/10?x=1", ["10"]),
        ("play_directory//home/me?x=1", ["/home/me"]),
        ("auq/http%3A%2F%2Fh%2Fa.mp3%3Fi=4/1?json=false", ["http://h/a.mp3?i=4", "1"]),
    ],
)
def test_links_keep_their_queries(server, path, expected):
    server.get("/Kitchen/" + path)
    assert server.actions == [[path.split("/")[0]] + expected]


# Errors and clean-up


def test_output_that_cannot_be_encoded(server, monkeypatch):
    """E.g., on Windows, if the output goes to a file"""
    output = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", output)
    http_api._allow_any_output()
    response = server.get("/Kitchen/play_fav/%E6%97%A5%E6%9C%AC")
    assert response.status_code == 200
    output.flush()
    assert b"play_fav \\u65e5\\u672c" in output.buffer.getvalue()


def test_output_that_cannot_be_configured(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", None)
    http_api._allow_any_output()


def test_macro_output_is_utf_8(monkeypatch):
    """This really runs a command"""
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    monkeypatch.setattr(http_api, "MACROS", {"any": "127.0.0.1:1 k\u00fcche\u65e5"})
    monkeypatch.setattr(http_api, "USE_LOCAL", False)
    monkeypatch.setattr(http_api, "_substitute_speaker_ips", lambda macro: macro)
    result = TestClient(http_api.sc_app).get("/macro/any").json()["result"]
    assert "k\u00fcche\u65e5" in result


def test_audio_file_names_that_are_not_utf_8(server, monkeypatch):
    files = MagicMock()
    files.__enter__.return_value = [SimpleNamespace(name="Bj\udcf6rk.mp3")]
    monkeypatch.setattr(http_api, "scandir", lambda _: files)
    response = server.get("/list_audio_files//music")
    assert response.status_code == 200
    assert response.json() == ["Bj\ufffdrk.mp3"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252"])
def test_macro_file_encodings(tmp_path, monkeypatch, encoding):
    monkeypatch.setattr(utils.locale, "getpreferredencoding", lambda _: "cp1252")
    path = tmp_path / "macros.txt"
    path.write_bytes("low = K\u00fcche volume 10\n".encode(encoding))
    found = {}
    assert macros.load_macros(found, str(path), log=lambda _: None)
    assert found["low"] == "K\u00fcche volume 10"


def test_indented_comments_and_blank_lines_in_macro_files(tmp_path):
    path = tmp_path / "macros.txt"
    path.write_text("  # a = b\n   \n\t\n low = Kitchen volume 10\n")
    found, lines = {}, []
    macros.load_macros(found, str(path), log=lines.append)
    assert set(found) == {"__", "low"}
    assert not any("Malformed" in line for line in lines)


def test_stopping_the_server_stops_background_actions(server):
    with server:
        server.get("/Kitchen/async_play_file/a.mp3")
        operations = http_api.ASYNC_OPS
        operations.stop_all_processes = MagicMock(return_value=1)
    operations.stop_all_processes.assert_called_once_with()


@pytest.mark.parametrize(
    "path, expected",
    [
        ("volume/", []),
        ("volume/30/", ["30"]),
        ("play_directory//home/me/", ["/home/me/"]),
        ("play_uri/http://h/stream/", ["http://h/stream/"]),
    ],
)
def test_trailing_slash(server, path, expected):
    """It's only part of a path or a link"""
    server.get("/Kitchen/" + path)
    assert server.actions == [[path.split("/")[0]] + expected]


def test_trailing_slash_after_a_macro(server):
    assert server.get("/macro/vol/").json()["result"] == "done"
    assert server.get("/macro/vol/5/").json()["result"] == "done"
    assert [after_options(c) for c in server.commands] == [
        ["10.0.0.1", "volume"],
        ["10.0.0.1", "volume", "5"],
    ]


def test_too_many_macro_arguments(server):
    url = "/macro/vol/" + "/".join(str(i) for i in range(1, 13))
    assert server.get(url).json()["exit_code"] == 0
    response = server.get(url + "/13").json()
    assert response["exit_code"] == 1 and "12 arguments" in response["result"]
    assert len(server.commands) == 1


def test_only_speakers_are_looked_up(server):
    http_api.MACROS["nap"] = "Kitchen pause : wait 5 : _all_ mute on : loop_for 1m"
    server.get("/macro/nap")
    assert server.lookups == ["Kitchen"]
    server.lookups.clear()
    http_api.MACROS["now"] = "--json Kitchen track"
    server.get("/macro/now")
    assert server.lookups == ["Kitchen"]
    assert after_options(server.commands[-1]) == ["10.0.0.1", "track"]


def test_macro_exit_codes(server, monkeypatch):
    def exit_code(name):
        return server.get("/macro/" + name).json()["exit_code"]

    http_api.MACROS["bad"] = 'Kitchen "'
    assert [exit_code(n) for n in ("vol", "async_vol", "none", "bad")] == [0, 0, 1, 1]
    failure = CalledProcessError(2, "sonos", output=b"Error: no")
    monkeypatch.setattr(http_api, "check_output", MagicMock(side_effect=failure))
    assert exit_code("vol") == 2
    monkeypatch.setattr(http_api, "Popen", MagicMock(side_effect=OSError("no")))
    assert exit_code("async_vol") == 1
