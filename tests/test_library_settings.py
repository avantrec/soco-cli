"""Tests for the 'features' and library actions (SoCo v0.34.0 or later)."""

import json
from datetime import time
from types import SimpleNamespace

import pytest
from soco.exceptions import SoCoUPnPException

from soco_cli import action_catalogue, api, http_api, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


class FakeLibrary:
    library_updating = False
    daily_index_refresh_time = time(3, 30)

    def __init__(self):
        self.updates = []
        self.added = []
        self.error = None

    def start_library_update(self, **options):
        self.updates.append(options)

    def add_library_share(self, name):
        if self.error:
            raise self.error
        self.added.append(name)


class FakeSpeaker:
    player_name = "Kitchen"
    is_coordinator = True

    def __init__(self):
        self.features = {"WIFI": True, "VOICE": False, "BLE": True, "HDMI_ARC": None}
        self.music_library = FakeLibrary()


def run(speaker, action, *args):
    return process_action(speaker, action, list(args))


def data(monkeypatch, speaker, action):
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    code, output, error = api.run_command(speaker, action, json_output=True)
    assert (code, error) == (0, "")
    return json.loads(output)["result"]


def test_features(capsys, monkeypatch):
    speaker = FakeSpeaker()
    assert run(speaker, "features") is True
    assert capsys.readouterr().out == "BLE\nWIFI\n"
    assert data(monkeypatch, speaker, "features") == ["BLE", "WIFI"]


def test_reindex(capsys):
    speaker = FakeSpeaker()
    assert run(speaker, "reindex") is True
    # With no options, as older SoCo versions don't have 'full'
    assert speaker.music_library.updates == [{}]
    assert run(speaker, "reindex", "Full") is True
    assert speaker.music_library.updates == [{}, {"full": True}]
    assert "Full library reindex started" in capsys.readouterr().out
    assert run(speaker, "reindex", "partial") is False
    assert "full" in capsys.readouterr().err
    speaker.music_library.library_updating = True
    assert run(speaker, "reindex", "full") is True
    assert "already in progress" in capsys.readouterr().out
    assert len(speaker.music_library.updates) == 2


def test_reindex_time(capsys, monkeypatch):
    speaker = FakeSpeaker()
    library = speaker.music_library
    assert run(speaker, "reindex_time") is True
    assert capsys.readouterr().out == "03:30\n"
    assert data(monkeypatch, speaker, "reindex_time") == "03:30"
    assert run(speaker, "reindex_time", "23:05") is True
    assert library.daily_index_refresh_time == time(23, 5)
    for value in ["24:00", "5", "noon"]:
        assert run(speaker, "reindex_time", value) is False
        assert "HH:MM" in capsys.readouterr().err
    assert library.daily_index_refresh_time == time(23, 5)
    assert run(speaker, "reindex_time", "off") is True
    assert library.daily_index_refresh_time is None
    assert run(speaker, "reindex_time") is True
    assert capsys.readouterr().out == "off\n"
    assert data(monkeypatch, speaker, "reindex_time") is None


def test_add_library_share(capsys):
    speaker = FakeSpeaker()
    assert run(speaker, "add_library_share", "//nas/My Music") is True
    assert speaker.music_library.added == ["//nas/My Music"]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "name",
    ["nas/Music", "/nas/Music", "//nas", "//nas/", "///Music", "smb://nas/M", ""],
)
def test_invalid_library_share(capsys, name):
    speaker = FakeSpeaker()
    assert run(speaker, "add_library_share", name) is False
    assert "//server/folder" in capsys.readouterr().err
    assert speaker.music_library.added == []


@pytest.mark.parametrize(
    "error, message",
    [
        (ValueError("Adding this path would replace '//nas/Music'"), "would replace"),
        (SoCoUPnPException("UPnP Error 911", "911", ""), "911"),
    ],
)
def test_library_share_that_cannot_be_added(capsys, error, message):
    speaker = FakeSpeaker()
    speaker.music_library.error = error
    assert run(speaker, "add_library_share", "//nas/Music") is False
    output = capsys.readouterr().err
    assert "Can't add '//nas/Music'" in output and message in output


@pytest.mark.parametrize(
    "action, args",
    [
        ("features", []),
        ("reindex", ["full"]),
        ("reindex_time", []),
        ("reindex_time", ["off"]),
        ("add_library_share", ["//nas/Music"]),
    ],
)
def test_older_soco_version(capsys, action, args):
    library = FakeLibrary()
    speaker = SimpleNamespace(
        player_name="Kitchen", is_coordinator=True, music_library=library
    )
    assert run(speaker, action, *args) is False
    assert "SoCo v0.34.0 or later" in capsys.readouterr().err
    assert (library.updates, library.added) == ([], [])
    assert library.daily_index_refresh_time == time(3, 30)


def test_the_http_api_accepts_a_share_with_plain_slashes():
    scope = {"path": "/Kitchen/add_library_share///nas/My Music"}
    assert http_api._split_parameters("add_library_share", scope) == ["//nas/My Music"]


@pytest.mark.parametrize(
    "action, destructive",
    [
        ("features", "never"),
        ("reindex", "always"),
        ("reindex_time", "with_args"),
        ("add_library_share", "always"),
    ],
)
def test_mcp_clients_need_permission_for_changes(action, destructive):
    entry = action_catalogue.lookup(action)
    assert entry is not None and entry.destructive == destructive
