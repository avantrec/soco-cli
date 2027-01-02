"""Tests for bug fixes in the HTTP API server."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from soco_cli import http_api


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
    assert after_options(command) == ["--save_aliases=x", "Kitchen", "volume"]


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
