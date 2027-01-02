"""
Tests that the HTTP API server reports failures in its responses, instead of
returning 'HTTP 500: Internal Server Error', and how it runs 'sonos' commands.
"""

import sys
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from soco_cli import http_api


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(http_api, "MACROS", {"vol": "Kitchen volume %1"})
    monkeypatch.setattr(http_api, "USE_LOCAL", False)
    monkeypatch.setattr(http_api, "ASYNC_OPS", http_api.ActiveAsyncOps())
    monkeypatch.setattr(http_api, "_substitute_speaker_ips", lambda macro: macro)
    return TestClient(http_api.sc_app, raise_server_exceptions=False)


def get(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.json()


def raiser(exception):
    return MagicMock(side_effect=exception)


# Macros


@pytest.mark.parametrize("prefix", ["", "async_"])
def test_macro_with_an_unbalanced_quote(client, prefix):
    http_api.MACROS["bad"] = 'Kitchen play_favourite "Radio 4'
    result = get(client, "/macro/{}bad".format(prefix))["result"]
    assert result.startswith("Error: macro 'bad'") and "quotation" in result


@pytest.mark.parametrize(
    "prefix, function", [("", "check_output"), ("async_", "Popen")]
)
def test_macro_command_cannot_be_started(client, monkeypatch, prefix, function):
    monkeypatch.setattr(http_api, function, raiser(OSError("can't start")))
    response = get(client, "/macro/{}vol/10".format(prefix))
    assert response == {
        "command": "sonos Kitchen volume 10",
        "result": "Error: can't start",
        "exit_code": 1,
    }


def test_macro_output_that_is_not_utf_8(client, monkeypatch):
    monkeypatch.setattr(http_api, "check_output", lambda *_, **__: b"Bj\xf6rk\n")
    assert get(client, "/macro/vol")["result"] == "Bj\ufffdrk"


# 'sonos' commands run with this Python installation, as 'sonos' might not be
# on the PATH of a service, or might be another version


def test_macro_does_not_need_sonos_on_the_path(client, monkeypatch):
    """This really runs a command: 'sonos --version'"""
    monkeypatch.setenv("PATH", "")
    http_api.MACROS["version"] = "--version"
    response = get(client, "/macro/version")
    assert response["command"] == "sonos --version"
    assert "soco-cli version" in response["result"]


@pytest.mark.parametrize(
    "url, parameters",
    [
        ("/macro/async_vol/10", ["Kitchen", "volume", "10"]),
        ("/Kitchen/async_volume/10", ["10.0.0.1", "volume", "10"]),
    ],
)
def test_async_commands_do_not_need_sonos_on_the_path(
    client, monkeypatch, url, parameters
):
    speaker = MagicMock(player_name="Kitchen", ip_address="10.0.0.1", port=1400)
    monkeypatch.setattr(http_api, "get_speaker", lambda *_, **__: (speaker, ""))
    popen = MagicMock(return_value=MagicMock(pid=1))
    monkeypatch.setattr(http_api, "Popen", popen)
    get(client, url)
    popen.assert_called_once()
    assert popen.call_args[0][0] == (
        [sys.executable, "-m", "soco_cli", "--no-env", "--"] + parameters
    )


# Listing speakers


@pytest.mark.parametrize(
    "url, function, key",
    [
        ("/speakers", "get_all_speaker_names", "speakers"),
        ("/rediscover", "rescan_speakers", "speakers_discovered"),
    ],
)
def test_speaker_discovery_fails(client, monkeypatch, url, function, key):
    monkeypatch.setattr(http_api, function, raiser(OSError("network down")))
    assert get(client, url) == {key: [], "error_msg": "Error: network down"}


def test_local_speaker_discovery_fails(client, monkeypatch):
    monkeypatch.setattr(http_api, "USE_LOCAL", True)
    monkeypatch.setattr(
        http_api, "SPEAKER_LIST", MagicMock(discover=raiser(OSError("network down")))
    )
    response = get(client, "/rediscover")
    assert response == {"speakers_discovered": [], "error_msg": "Error: network down"}


# Listing audio files


def test_list_audio_files(client, tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"")
    (tmp_path / "b.txt").write_bytes(b"")
    assert get(client, "/list_audio_files/{}".format(tmp_path)) == ["a.mp3"]


def test_list_audio_files_of_a_file(client, tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"")
    assert get(client, "/list_audio_files/{}/a.mp3".format(tmp_path)) == []


def test_list_audio_files_of_an_unreadable_directory(client, monkeypatch):
    monkeypatch.setattr(http_api, "scandir", raiser(PermissionError("denied")))
    assert get(client, "/list_audio_files/private") == []


def test_list_audio_files_of_an_invalid_name(client):
    assert get(client, "/list_audio_files/a%00b") == []
