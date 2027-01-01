"""Tests for how the HTTP API server splits a request's URL into parameters."""

import json
import os
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from soco_cli import http_api

CATALOGUE = os.path.join(os.path.dirname(http_api.__file__), "action_catalogue.json")


@pytest.fixture
def parameters(monkeypatch):
    """Returns the parameters that the action receives for a request."""
    device = MagicMock(player_name="Kitchen", ip_address="192.168.0.10")
    received = []

    def run(device, action, *args, **options):
        received.append(list(args))
        return 0, "", ""

    monkeypatch.setattr(
        http_api, "get_speaker", lambda name, use_local_speaker_list=False: (device, "")
    )
    monkeypatch.setattr(http_api, "sc_run", run)
    client = TestClient(http_api.sc_app)

    def get(path):
        received.clear()
        assert client.get("/Kitchen/" + path).json()["exit_code"] == 0
        assert len(received) == 1
        return received[0]

    return get


@pytest.mark.parametrize(
    "path, expected",
    [
        ("pause", []),
        ("volume/30", ["30"]),
        ("line_in/Lounge/right_input", ["Lounge", "right_input"]),
        ("add_playlist_to_queue/My%20List/2", ["My List", "2"]),
        ("move_in_playlist/Zen/5/1", ["Zen", "5", "1"]),
        ("multi_group/Study/Hall/Den/Attic", ["Study", "Hall", "Den", "Attic"]),
        # An encoded slash is part of a parameter
        ("play_favourite/AC%2FDC", ["AC/DC"]),
        ("rename_favourite/AC%2FDC/Rock%2fPop", ["AC/DC", "Rock/Pop"]),
        # A doubly-encoded slash is only decoded once
        ("play_favourite/AC%252FDC", ["AC%2FDC"]),
    ],
)
def test_each_part_is_a_parameter(parameters, path, expected):
    assert parameters(path) == expected


@pytest.mark.parametrize(
    "path, expected",
    [
        ("play_file/a.mp3", ["a.mp3"]),
        ("play_file/music/a.mp3", ["music/a.mp3"]),
        ("play_file//Users/me/My%20Music/a.mp3", ["/Users/me/My Music/a.mp3"]),
        ("play_directory//music/album", ["/music/album"]),
        ("play_cd/music/2", ["music/2"]),
        ("play_uri/http://host:8000/live/1", ["http://host:8000/live/1"]),
        ("auq/http%3A//host/a.mp3", ["http://host/a.mp3"]),
        ("auq/http://host/a%2Fb.mp3", ["http://host/a/b.mp3"]),
        (
            "sharelink/https://www.deezer.com/en/playlist/5390258182",
            ["https://www.deezer.com/en/playlist/5390258182"],
        ),
        # A directory that's named like a file
        ("play_file/Live.mp3/a.mp3", ["Live.mp3/a.mp3"]),
    ],
)
def test_paths_and_urls_can_have_plain_slashes(parameters, path, expected):
    assert parameters(path) == expected


@pytest.mark.parametrize(
    "path, expected",
    [
        ("announce/ding.mp3/30", ["ding.mp3", "30"]),
        ("announce_all//sounds/ding.WAV/30", ["/sounds/ding.WAV", "30"]),
        ("play_m3u/lists/a.m3u8/sp", ["lists/a.m3u8", "sp"]),
        ("play_file/music/a.mp3/_end_on_pause_", ["music/a.mp3", "_end_on_pause_"]),
    ],
)
def test_parameter_after_a_filename(parameters, path, expected):
    assert parameters(path) == expected


@pytest.mark.parametrize(
    "path, expected",
    [
        ("play_file/%2Fm%2Fa.mp3/%2Fm%2Fb.mp3", ["/m/a.mp3", "/m/b.mp3"]),
        ("play_directory/%2Fmusic%2Falbum/s", ["/music/album", "s"]),
        (
            "play_uri/http%3A%2F%2Fhost%2Flive/My%20Radio",
            ["http://host/live", "My Radio"],
        ),
        ("auq/http%3A%2F%2Fhost%2Fa.mp3/1", ["http://host/a.mp3", "1"]),
    ],
)
def test_encoded_paths_and_urls_can_have_more_parameters(parameters, path, expected):
    assert parameters(path) == expected


def test_async_actions_split_in_the_same_way(parameters, monkeypatch):
    commands = []

    def popen(command):
        commands.append(command[command.index("soco_cli") + 2 :])
        return MagicMock(pid=1)

    monkeypatch.setattr(http_api, "Popen", popen)
    client = TestClient(http_api.sc_app)
    client.get("/Kitchen/async_play_file//music/a.mp3")
    client.get("/Kitchen/async_ramp_to_volume/30")
    client.get("/Kitchen/async_line_in/Lounge/right_input")
    assert commands == [
        ["play_file", "/music/a.mp3"],
        ["ramp_to_volume", "30"],
        ["line_in", "Lounge", "right_input"],
    ]


def test_server_without_the_undecoded_url():
    # 'raw_path' is optional for ASGI servers
    scope = {"path": "/Kitchen/line_in/Lounge/right_input"}
    assert http_api._split_parameters("line_in", scope) == ["Lounge", "right_input"]


def test_all_the_names_of_path_actions_are_listed():
    with open(CATALOGUE, encoding="utf-8") as f:
        catalogue = json.load(f)["actions"]
    listed = http_api.FILE_ACTIONS | http_api.PATH_ACTIONS
    known = set()
    for action in catalogue:
        names = {action["name"], *action["aliases"]}
        known |= names
        assert not names & listed or names <= listed
    assert listed <= known
