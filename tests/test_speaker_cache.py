"""Tests that problems with the local speaker cache are handled."""

import os
import pickle
import stat
import sys
from types import SimpleNamespace

import pytest

from soco_cli import api, config_dir, http_api, sonos_discover, speakers, utils
from soco_cli.speakers import SonosDevice, Speakers


def device(name, ip_address="10.0.0.1", visible=True):
    return SonosDevice("HH", ip_address, name, visible, "One", "90.0", 1400)


def network(monkeypatch, *devices):
    """Replace the speakers on the network"""
    data = {d.ip_address: d for d in devices}
    monkeypatch.setattr(
        speakers.soco.discovery,
        "scan_network",
        lambda **_: [SimpleNamespace(ip_address=ip, port=1400) for ip in data] or None,
    )
    monkeypatch.setattr(
        Speakers, "get_sonos_device_data", staticmethod(lambda ip, port: data[ip])
    )


@pytest.fixture
def cache(tmp_path):
    cache = Speakers(save_directory=str(tmp_path))
    cache._speakers = [device("Kitchen")]
    assert cache.save()
    return cache


# Loading and saving


@pytest.mark.parametrize(
    "contents", [{"a": 1}, [("HH", "10.0.0.1")], None, [], "Kitchen"]
)
def test_wrong_contents_are_not_loaded(cache, contents):
    with open(cache.save_pathname, "wb") as f:
        pickle.dump(contents, f)
    loaded = Speakers(save_directory=cache.save_directory)
    assert loaded.load() is False
    assert loaded.speakers == []


def test_failure_to_save_is_a_warning(cache, monkeypatch, capsys):
    def fail(*_):
        raise PermissionError("read-only")

    monkeypatch.setattr(speakers, "write_file", fail)
    assert cache.save() is False
    assert "Warning" in capsys.readouterr().err
    assert cache.get_all_speaker_names() == ["Kitchen"]


def test_sonos_discover_reports_failure_to_save(monkeypatch, capsys, tmp_path):
    network(monkeypatch, device("Kitchen"))
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(speakers, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(Speakers, "save", lambda self: False)
    monkeypatch.setattr(sonos_discover, "configure_logging", lambda level: None)
    monkeypatch.setattr(sys, "argv", ["sonos-discover"])
    with pytest.raises(SystemExit) as finished:
        sonos_discover.main()
    out = capsys.readouterr().out
    assert finished.value.code == 1
    assert "Kitchen" in out and "No speakers discovered" not in out


def test_names_can_include_hidden_speakers(cache):
    cache._speakers.append(device("Sub", "10.0.0.2", visible=False))
    assert cache.get_all_speaker_names() == ["Kitchen"]
    assert cache.get_all_speaker_names(include_invisible=True) == ["Kitchen", "Sub"]


# Discovery


def test_failed_discovery_keeps_the_speakers(cache, monkeypatch):
    def fail(**_):
        raise OSError("network down")

    monkeypatch.setattr(speakers.soco.discovery, "scan_network", fail)
    with pytest.raises(OSError):
        cache.discover()
    assert cache.get_all_speaker_names() == ["Kitchen"]


def test_speakers_are_available_during_discovery(cache, monkeypatch):
    network(monkeypatch, device("Study", "10.0.0.2"))
    during = []

    def get_data(*_):
        during.extend(cache.get_all_speaker_names())
        return device("Study", "10.0.0.2")

    monkeypatch.setattr(Speakers, "get_sonos_device_data", staticmethod(get_data))
    cache.discover()
    assert during == ["Kitchen"]
    assert cache.get_all_speaker_names() == ["Study"]


def test_discovery_that_finds_nothing_empties_the_list(cache, monkeypatch):
    network(monkeypatch)
    cache.discover()
    assert cache.speakers == []


# The HTTP API server


@pytest.fixture
def server(cache, monkeypatch):
    monkeypatch.setattr(http_api, "USE_LOCAL", True)
    monkeypatch.setattr(http_api, "SPEAKER_LIST", cache)
    monkeypatch.setattr(http_api, "MACROS", {})
    monkeypatch.setattr(http_api, "args_processor", lambda: None)
    monkeypatch.setattr(http_api.logging.getLogger(), "handlers", [])
    monkeypatch.setattr(http_api.uvicorn, "run", lambda *_, **__: None)
    # As if an action has already used the saved speaker list
    old = Speakers(save_directory=cache.save_directory)
    old.load()
    monkeypatch.setattr(utils, "speaker_list", old)
    monkeypatch.setattr(api, "speaker_list_set", True)
    monkeypatch.setattr(utils, "API", True)
    return cache


def address(name):
    speaker, _ = api.get_soco_object(name, use_local_speaker_list=True)
    return speaker.ip_address if speaker else None


def test_actions_use_the_rediscovered_speakers(server, monkeypatch):
    assert address("Kitchen") == "10.0.0.1"
    network(monkeypatch, device("Kitchen", "10.0.0.9"))
    assert http_api.rediscover() == {"speakers_discovered": ["Kitchen"]}
    assert address("Kitchen") == "10.0.0.9"


@pytest.mark.parametrize("cached", [True, False])
def test_server_start(server, monkeypatch, cached):
    """If there's no cache file, the speakers are discovered"""
    network(monkeypatch, device("Study", "10.0.0.2"))
    server.clear()
    if not cached:
        server.remove_save_file()
    with pytest.raises(SystemExit) as finished:
        http_api.main()
    assert finished.value.code == 0
    names = ["Kitchen"] if cached else ["Study"]
    assert http_api.speakers() == {"speakers": names}
    assert address(names[0]) is not None
    assert server.speaker_cache_file_exists


def test_server_starts_if_discovery_fails(server, monkeypatch):
    def fail(**_):
        raise OSError("network down")

    monkeypatch.setattr(speakers.soco.discovery, "scan_network", fail)
    server.clear()
    server.remove_save_file()
    with pytest.raises(SystemExit) as finished:
        http_api.main()
    assert finished.value.code == 0


# Writing files


def test_write_file_replaces_in_one_step(tmp_path, monkeypatch):
    path = tmp_path / "file"
    path.write_bytes(b"old")

    def fail(*_):
        raise OSError("disk error")

    monkeypatch.setattr(config_dir.os, "replace", fail)
    with pytest.raises(OSError):
        config_dir.write_file(str(path), b"new")
    assert path.read_bytes() == b"old"
    assert os.listdir(str(tmp_path)) == ["file"]


@pytest.mark.skipif(os.name == "nt", reason="Unix permissions")
def test_write_file_keeps_normal_permissions(tmp_path):
    """Files can be shared, e.g., with a service that runs as another user"""
    path = tmp_path / "file"
    (tmp_path / "normal").write_bytes(b"")
    config_dir.write_file(str(path), b"new")
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == stat.S_IMODE((tmp_path / "normal").stat().st_mode)
    path.chmod(0o640)
    config_dir.write_file(str(path), b"newer")
    assert path.read_bytes() == b"newer"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
