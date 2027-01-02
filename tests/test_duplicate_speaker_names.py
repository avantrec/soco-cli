"""Tests for speakers with the same name, e.g., in two different Sonos systems."""

from types import SimpleNamespace

import pytest

from soco_cli import action_processor, api
from soco_cli import speakers as speakers_mod
from soco_cli import utils
from soco_cli.speakers import SonosDevice, Speakers

S1_KITCHEN = "10.0.0.2"
S2_KITCHEN = "10.0.0.4"


class Zone:
    def __init__(self, name, ip_address, port=1400):
        self.player_name = name
        self.ip_address = ip_address
        self.port = port
        self.visible_zones = set()


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    monkeypatch.setattr(utils, "API", True)


def device(name, ip_address, household="H1", visible=True, port=1400):
    return SonosDevice(household, ip_address, name, visible, "One", "1", port)


@pytest.fixture
def local(monkeypatch, tmp_path):
    """The cached list of speakers, as used by '-l'"""
    monkeypatch.setattr(speakers_mod.soco, "SoCo", lambda ip, port=1400: Zone("", ip))
    speakers = Speakers(save_directory=str(tmp_path))
    speakers._speakers = [
        device("Kitchen", "10.0.0.1", visible=False),
        device("Kitchen", S1_KITCHEN),
        device("Study", "10.0.0.3"),
        device("Kitchen", S2_KITCHEN, household="H2"),
    ]
    monkeypatch.setattr(utils, "speaker_list", speakers)
    monkeypatch.setattr(api, "speaker_list_set", True)
    monkeypatch.setattr(api, "_check_for_speaker_cache", lambda: None)
    return speakers


@pytest.fixture
def cache(monkeypatch):
    """The speakers found by normal discovery, after a scan found two systems"""
    cache = utils.SpeakerCache()
    zones = [
        Zone("Kitchen", S1_KITCHEN),
        Zone("Study", "10.0.0.3"),
        Zone("Kitchen", S2_KITCHEN),
    ]
    cache.cache_speakers(zones)
    cache._scan_done = True
    monkeypatch.setattr(utils, "SPKR_CACHE", cache)
    return SimpleNamespace(cache=cache, zones=zones)


def names(speakers):
    return [(s.ip_address, s.speaker_name) for s in speakers.speakers]


@pytest.mark.parametrize("name", ["Kitchen", "kitchen", "Kit", "itch"])
@pytest.mark.parametrize("source", ["local", "cache"])
def test_duplicate_name_is_an_error(request, capsys, source, name):
    request.getfixturevalue(source)
    assert utils.get_speaker(name, local=source == "local") is None
    error = capsys.readouterr().err
    # The addresses, in order, to use instead
    assert error.index(S1_KITCHEN) < error.index(S2_KITCHEN)
    assert "10.0.0.1)" not in error  # Hidden
    assert "ambiguous" in error and "IP address" in error


def test_duplicate_name_is_reported_once(cache, capsys):
    utils.get_speaker("Kitchen")
    assert capsys.readouterr().err.count("ambiguous") == 1


def test_duplicate_name_found_indirectly_is_an_error(monkeypatch, capsys):
    cache = utils.SpeakerCache()
    studies = [Zone("Study", "10.0.0.3"), Zone("Gym", "10.0.0.5")]
    for study, address in zip(studies, (S1_KITCHEN, S2_KITCHEN)):
        study.visible_zones = {study, Zone("Kitchen", address)}
    cache.cache_speakers(studies)
    monkeypatch.setattr(utils, "SPKR_CACHE", cache)
    assert utils.get_speaker("Kitchen") is None
    error = capsys.readouterr().err
    assert S1_KITCHEN in error and S2_KITCHEN in error


@pytest.mark.parametrize("source", ["local", "cache"])
def test_other_names_and_addresses_still_work(request, monkeypatch, source):
    request.getfixturevalue(source)
    monkeypatch.setattr(utils, "create_soco", lambda ip, port: Zone("", ip))
    is_local = source == "local"
    assert utils.get_speaker("Study", is_local).ip_address == "10.0.0.3"
    assert utils.get_speaker(S2_KITCHEN, is_local).ip_address == S2_KITCHEN


def test_stereo_pair_is_not_ambiguous(local):
    local._speakers.pop()
    assert utils.get_speaker("Kitchen", local=True).ip_address == S1_KITCHEN
    speaker = local.find("Kitchen", require_visible=False)
    assert speaker.ip_address == S1_KITCHEN


def test_identical_name_is_preferred_to_a_different_case(local, cache):
    local._speakers[3] = local._speakers[3]._replace(speaker_name="kitchen")
    zone = cache.zones[2]
    cache.cache._cache.remove((zone, "Kitchen"))
    cache.cache._cache.add((zone, "kitchen"))
    for is_local in (True, False):
        for name, address in (("Kitchen", S1_KITCHEN), ("kitchen", S2_KITCHEN)):
            assert utils.get_speaker(name, is_local).ip_address == address
        assert utils.get_speaker("KITCHEN", is_local) is None


def test_players_sharing_an_address_show_their_ports(local, capsys):
    local._speakers = [
        device("Zone", "10.0.0.9", port=1400),
        device("Zone", "10.0.0.9", port=1410),
    ]
    assert utils.get_speaker("Zone", local=True) is None
    assert "10.0.0.9:1410" in capsys.readouterr().err


@pytest.mark.parametrize("json_output", [False, True])
def test_run_command_gives_the_reason(local, json_output):
    code, output, error = api.run_command(
        "Kitchen", "volume", use_local_speaker_list=True, json_output=json_output
    )
    assert (code, output) == (1, "")
    assert "ambiguous" in error and S2_KITCHEN in error and "None" not in error


def rename(ip_address, use_local):
    speaker = utils.SPKR_CACHE and next(
        (z for z, _ in utils.SPKR_CACHE._cache if z.ip_address == ip_address), None
    )
    speaker = speaker or Zone("Kitchen", ip_address)
    assert action_processor.process_action(speaker, "rename", ["Galley"], use_local)


@pytest.mark.parametrize("address", [S1_KITCHEN, S2_KITCHEN])
def test_rename_updates_the_right_speaker(local, cache, address):
    first = address == S1_KITCHEN
    rename(address, use_local=True)
    assert names(local) == [
        ("10.0.0.1", "Galley" if first else "Kitchen"),  # A stereo pair
        (S1_KITCHEN, "Galley" if first else "Kitchen"),
        ("10.0.0.3", "Study"),
        (S2_KITCHEN, "Kitchen" if first else "Galley"),
    ]


@pytest.mark.parametrize("address", [S1_KITCHEN, S2_KITCHEN])
def test_rename_updates_the_right_speaker_in_the_discovery_cache(cache, address):
    rename(address, use_local=False)
    assert utils.get_speaker("Galley").ip_address == address
    other = S2_KITCHEN if address == S1_KITCHEN else S1_KITCHEN
    assert utils.get_speaker("Kitchen").ip_address == other


def test_rename_of_an_unlisted_speaker_changes_nothing(local, cache):
    before = names(local), set(cache.cache._cache)
    rename("10.0.0.77", use_local=True)
    rename("10.0.0.78", use_local=False)
    assert (names(local), cache.cache._cache) == before
