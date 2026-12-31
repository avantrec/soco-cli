"""Tests for finding speakers, the saved speaker list, and locks between programs."""

import errno
import http.client
import subprocess
import sys
from types import SimpleNamespace

import pytest
import soco

from soco_cli import announce, scenes, sonos_discover, utils
from soco_cli.play_local_file import http_server
from soco_cli.speakers import SonosDevice, Speakers


class Zone:
    def __init__(self, name, ip_address):
        self._name = name
        self.ip_address = ip_address
        self.system = []
        self.offline = False

    def _check(self):
        if self.offline:
            raise OSError("No route to host")

    @property
    def player_name(self):
        self._check()
        return self._name

    @property
    def visible_zones(self):
        self._check()
        return set(self.system)


@pytest.fixture
def network(monkeypatch):
    """Two Sonos systems. Discovery finds the first, and a scan finds both."""
    s1 = [Zone("Study", "10.0.0.1"), Zone("Kitchen", "10.0.0.2")]
    s2 = [Zone("Gym", "10.0.0.3")]
    for system in (s1, s2):
        for zone in system:
            zone.system = system
    net = SimpleNamespace(s1=s1, s2=s2, calls=[], found=True)

    def discover(**kwargs):
        net.calls.append("discover")
        return set(s1) if net.found else None

    def scan_network(**kwargs):
        net.calls.append("scan")
        return set(s1 + s2) if net.found else None

    monkeypatch.setattr(soco.discovery, "discover", discover)
    monkeypatch.setattr(soco.discovery, "scan_network", scan_network)
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(utils, "SPKR_CACHE", utils.SpeakerCache())
    return net


def test_other_systems_can_be_found_after_rediscovery(network):
    assert utils.get_speaker("Gym") is network.s2[0]
    utils.speaker_cache().discover(reset=True)
    assert utils.get_speaker("Gym") is network.s2[0]


def test_discovery_does_not_replace_the_results_of_a_scan(network):
    cache = utils.speaker_cache()
    assert len(cache.get_all_speakers(use_scan=True)) == 3
    assert len(cache.get_all_speakers()) == 3
    assert network.calls == ["scan"]


def test_scans_again_after_a_rescan_that_found_nothing(network):
    cache = utils.speaker_cache()
    cache.scan()
    network.found = False
    cache.scan(reset=True)
    network.found = True
    assert utils.get_speaker("Gym") is network.s2[0]


def test_an_offline_speaker_does_not_stop_others_being_found(network):
    utils.speaker_cache().discover()
    for zone in network.s1:
        zone.offline = True
    assert utils.get_speaker("Gym") is network.s2[0]


def device(name, ip_address, visible=True, household="H1"):
    return SonosDevice(household, ip_address, name, visible, "One", "1", 1400)


def test_renaming_a_stereo_pair_renames_both_speakers(tmp_path):
    speakers = Speakers(save_directory=str(tmp_path))
    speakers._speakers = [
        device("Bedroom", "10.0.0.5", visible=False),
        device("Bedroom", "10.0.0.4"),
        device("Bedroom", "10.0.0.9", household="H2"),
    ]
    assert speakers.rename("Bedroom", "Loft") is True
    assert speakers.find("Loft").ip_address == "10.0.0.4"
    assert [s.speaker_name for s in speakers.speakers] == ["Loft", "Loft", "Bedroom"]


def run_discover(monkeypatch, subnets):
    def exit_now(code):
        raise SystemExit(code)

    used = []
    monkeypatch.setattr(utils.os, "_exit", exit_now)
    monkeypatch.setattr(utils, "API", False)
    monkeypatch.setattr(utils, "INTERACTIVE", False)
    monkeypatch.setattr(sys, "argv", ["sonos-discover", "--subnets", subnets])
    monkeypatch.setattr(Speakers, "discover", lambda self: used.append(self.subnets))
    monkeypatch.setattr(Speakers, "save", lambda self: False)
    sonos_discover.main()
    return used


def test_subnets_can_have_spaces_after_the_commas(monkeypatch):
    used = run_discover(monkeypatch, "10.0.0.0/24, 10.0.1.0/24")
    assert used == [["10.0.0.0/24", "10.0.1.0/24"]]


@pytest.mark.parametrize("subnets", ["10.0.0.0/24,10.0.1.0/33", "rubbish", ""])
def test_invalid_subnets_are_an_error(monkeypatch, capsys, subnets):
    with pytest.raises(SystemExit) as error:
        run_discover(monkeypatch, subnets)
    assert error.value.code == 1
    assert "Invalid" in capsys.readouterr().err


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_web_server_only_answers_speakers_about_the_file(tmp_path, method):
    for name in ("chime.mp3", "private.txt"):
        (tmp_path / name).write_bytes(b"12345")

    def status(path, permitted):
        server = http_server("127.0.0.1", str(tmp_path), "chime.mp3", [permitted])
        try:
            connection = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=5
            )
            connection.request(method, path)
            return connection.getresponse().status
        finally:
            connection.close()
            server.shutdown()
            server.server_close()

    assert status("/chime.mp3", "127.0.0.1") == 200
    assert status("/private.txt", "127.0.0.1") == 403
    assert status("/chime.mp3", "10.0.0.1") == 403


def test_announces_without_a_lock_if_locks_are_not_supported(monkeypatch, tmp_path):
    def unsupported(*args):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(announce, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(announce._GroupLock, "_lock", staticmethod(unsupported))
    monkeypatch.setattr(announce.time, "sleep", lambda s: pytest.fail("It waited"))
    lock = announce._GroupLock(SimpleNamespace(uid="U1"))
    assert lock.acquire() is True
    lock.release()


SAVE_SCENES = """
import sys
from soco_cli import scenes
scenes.SCENES_FILE = sys.argv[1]
for n in range(15):
    room = scenes.Room("Gym", 5, False)
    scenes.store_scene("H", scenes.Scene(sys.argv[2] + str(n), [["U"]], {"U": room}))
"""


def test_programs_saving_scenes_at_the_same_time(monkeypatch, tmp_path):
    path = str(tmp_path / "scenes.json")
    programs = [
        subprocess.Popen([sys.executable, "-c", SAVE_SCENES, path, name])
        for name in "abc"
    ]
    assert [program.wait(timeout=60) for program in programs] == [0, 0, 0]
    monkeypatch.setattr(scenes, "SCENES_FILE", path)
    assert len(scenes.load_scenes("H")) == 45
