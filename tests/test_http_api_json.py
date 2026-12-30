"""Tests for '?json=true' in the HTTP API server."""

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from output_cases import (  # noqa: E402
    Speaker,
    make_speaker,
    now_playing_json,
    playing,
    track_info,
)

from soco_cli import api, http_api, utils  # noqa: E402


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(api, "SoCo", Speaker)
    monkeypatch.setattr(utils, "API", True)
    speaker = playing(track_info())()
    monkeypatch.setattr(
        http_api,
        "get_speaker",
        lambda name, use_local_speaker_list=False: (speaker, ""),
    )
    client = TestClient(http_api.sc_app)
    client.speaker = speaker
    return client


def test_result_is_data(server):
    assert server.get("/gym/track?json=true").json() == {
        "speaker": "Gym",
        "action": "track",
        "args": [],
        "exit_code": 0,
        "result": now_playing_json(),
        "error_msg": "",
    }


@pytest.mark.parametrize("suffix", ["", "?json=false"])
def test_text_is_the_default(server, suffix):
    response = server.get("/gym/volume" + suffix).json()
    assert response["result"] == "25"


def test_failure_has_no_result(server):
    response = server.get("/gym/volume/loud?json=true").json()
    assert (response["exit_code"], response["result"]) == (1, None)
    assert "integer 0 to 100" in response["error_msg"]


def test_speaker_not_found_has_no_result(server, monkeypatch):
    monkeypatch.setattr(
        http_api,
        "get_speaker",
        lambda name, use_local_speaker_list=False: (None, "Not found"),
    )
    response = server.get("/cellar/volume?json=true").json()
    assert (response["exit_code"], response["result"]) == (1, None)


@pytest.mark.parametrize(
    "path, args",
    [
        ("/gym/list_queue/2", ["2"]),
        ("/gym/add_uri_to_queue/http://a/b.mp3", ["http://a/b.mp3"]),
    ],
)
def test_every_route_takes_the_option(server, monkeypatch, path, args):
    calls = []

    def run(device, action, *args, **options):
        calls.append((list(args), options["json_output"]))
        return 0, '{"speaker": "Gym", "action": "x", "result": [1]}', ""

    monkeypatch.setattr(http_api, "sc_run", run)
    assert server.get(path + "?json=true").json()["result"] == [1]
    server.get(path)
    assert calls == [(args, True), (args, False)]


def test_routes_for_more_parameters_take_the_option(server):
    # Requests don't reach these routes at present: the one for paths matches first
    two = http_api.action_2("gym", "add_playlist_to_queue", "Zen", "2", True)
    assert two["result"] == 2
    three = http_api.action_3("gym", "volume", "1", "2", "3", True)
    assert (three["exit_code"], three["result"]) == (1, None)


def test_async_actions_are_refused(server, monkeypatch):
    monkeypatch.setattr(http_api, "Popen", lambda *args: pytest.fail("Started"))
    response = server.get("/gym/async_play_file/a.mp3?json=true").json()
    assert (response["exit_code"], response["result"]) == (1, None)
    assert "can't be used with JSON output" in response["error_msg"]


def test_log_shows_the_equivalent_command(server, capsys):
    server.get("/gym/volume?json=true")
    assert "Command = 'sonos --json Gym volume'" in capsys.readouterr().out


def test_requests_at_the_same_time_keep_their_own_format(server):
    together = threading.Barrier(2, timeout=5)
    get_state = server.speaker.get_current_transport_info

    def wait_for_the_other_request():
        together.wait()
        return get_state()

    server.speaker.get_current_transport_info = wait_for_the_other_request
    with ThreadPoolExecutor(2) as pool:
        for _ in range(10):
            as_json = pool.submit(server.get, "/gym/state?json=true")
            as_text = pool.submit(server.get, "/gym/track")
            assert as_json.result().json()["result"] == "PLAYING"
            assert "Playback is in progress" in as_text.result().json()["result"]


def test_python_api_by_name(monkeypatch):
    monkeypatch.setattr(api, "SoCo", Speaker)
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(api, "_get_soco_object", lambda name, local: make_speaker())
    code, output, _ = api.run_command("gym", "volume", json_output=True)
    assert (code, output) == (
        0,
        '{"speaker": "Gym", "action": "volume", "result": 25}',
    )
    monkeypatch.setattr(api, "_get_soco_object", lambda name, local: None)
    code, output, error = api.run_command("cellar", "volume", json_output=True)
    assert (code, output) == (1, "")
    assert "'cellar' not found" in error
