"""Tests for the save-and-restore fallback in announce.py."""

import subprocess
import sys
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from soco.exceptions import SoCoUPnPException

from soco_cli import announce
from soco_cli.play_local_file import http_server

URI = "http://192.168.0.2:54000/bell.mp3"
QUEUE = "x-rincon-queue:RINCON_1#0"


class FakeSpeaker:
    """A speaker that logs what's done to it."""

    def __init__(self, name, log, volume=20, fixed=False):
        self.name = name
        self.offline = False
        self.log = log
        self._volume = volume
        self.fixed_volume = fixed
        self.uri = QUEUE
        self.states = ["TRANSITIONING", "PLAYING", "STOPPED"]
        self.on_play = lambda: None
        self.avTransport = SimpleNamespace(
            GetMediaInfo=lambda args: {"CurrentURI": self.uri}
        )

    @property
    def player_name(self):
        # In SoCo, this can be a network request
        if self.offline:
            raise RuntimeError("offline")
        return self.name

    @property
    def volume(self):
        return self._volume

    @volume.setter
    def volume(self, volume):
        self.log.append((self.name, "volume", volume))
        self._volume = volume

    def play_uri(self, uri, **kwargs):
        self.log.append((self.name, "play_uri", uri, kwargs))
        self.uri = uri

    def play(self):
        self.log.append((self.name, "play"))
        self.on_play()

    def get_current_transport_info(self):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if isinstance(state, Exception):
            raise state
        return {"current_transport_state": state}


class FakeSnapshot:
    external = False
    cloud = False
    transport_state = "PLAYING"
    is_playing_queue = False
    track_position = None
    fail_restore = ()

    def __init__(self, device):
        self.device = device
        self.restores = 0

    def snapshot(self):
        self.device.log.append((self.device.name, "snapshot"))
        self.volume = self.device.volume
        self.media_uri = self.device.uri
        self.is_playing_external_source = self.external
        self.is_playing_cloud_queue = self.cloud

    def restore(self):
        # Like the real one, this can't be used twice
        self.restores += 1
        assert self.restores == 1
        self.device.log.append((self.device.name, "restore"))
        self.device.uri = self.media_uri
        if self.device.name in self.fail_restore:
            raise RuntimeError("x")


@pytest.fixture
def home(monkeypatch, tmp_path):
    log = []
    monkeypatch.setattr(announce, "CONFIG_DIR", str(tmp_path))
    coordinator = FakeSpeaker("Study", log, volume=20)
    member = FakeSpeaker("Kitchen", log, volume=30)
    group = SimpleNamespace(coordinator=coordinator, members={coordinator, member})
    for s in (coordinator, member):
        s.group = group
        s.is_visible = True
        s.uid = "RINCON_" + s.player_name
    now = [0.0]
    monkeypatch.setattr(announce, "Snapshot", type("S", (FakeSnapshot,), {}))
    monkeypatch.setattr(announce.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        announce.time, "sleep", lambda s: now.__setitem__(0, now[0] + s)
    )
    hooks = []
    monkeypatch.setattr(announce, "set_exit_cleanup", hooks.append)
    return SimpleNamespace(
        log=log, coordinator=coordinator, member=member, group=group, hooks=hooks
    )


def run(speaker, volume=None):
    return announce._announce_with_restore(speaker, URI, "bell", "audio/mpeg", volume)


def events(home, name):
    return [e[0] for e in home.log if e[1] == name]


def test_coordinator_plays_and_everything_is_restored(home):
    assert run(home.member) is None
    plays = [e for e in home.log if e[1] == "play_uri"]
    kwargs = {"title": "bell", "mime_type": "audio/mpeg", "start": False}
    assert plays == [("Study", "play_uri", URI, kwargs)]
    assert events(home, "play") == ["Study"]
    # The coordinator is last, so that music resumes at the right volumes
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_everyone_is_snapshotted_before_anything_changes(home):
    run(home.coordinator, 10)
    assert [e[1] for e in home.log[:3]] == ["snapshot", "snapshot", "play_uri"]


def test_volume_is_set_on_everyone_between_stopping_the_music_and_playing(home):
    run(home.coordinator, 10)
    names = [e[1] for e in home.log]
    assert names[2:6] == ["play_uri", "volume", "volume", "play"]
    assert {e for e in home.log if e[1] == "volume"} == {
        ("Study", "volume", 10),
        ("Kitchen", "volume", 10),
    }


def test_volume_is_untouched_if_not_given(home):
    run(home.coordinator)
    assert events(home, "volume") == []


def test_fixed_volume_speakers_are_skipped(home):
    home.member.fixed_volume = True
    run(home.coordinator, 10)
    assert events(home, "volume") == ["Study"]


def test_hidden_speakers_are_left_alone(home):
    home.member.is_visible = False
    run(home.coordinator, 10)
    assert {e[0] for e in home.log} == {"Study"}


@pytest.mark.parametrize(
    "states", [[RuntimeError("gone")], ["PLAYING", RuntimeError("gone")]]
)
def test_restored_after_an_error(home, states):
    home.coordinator.states = states
    assert "gone" in run(home.coordinator)
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_restored_if_playback_cannot_be_started(home):
    def fail():
        raise RuntimeError("refused")

    home.coordinator.on_play = fail
    assert "refused" in run(home.coordinator)
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_announcement_that_never_starts(home):
    home.coordinator.states = ["TRANSITIONING", "STOPPED"]
    assert "10 seconds" in run(home.coordinator)
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_restored_on_exit(home):
    def ctrl_c():
        # The signal handler runs the cleanup, then exits
        home.hooks[-1]()
        assert events(home, "restore") == ["Kitchen", "Study"]

    home.coordinator.on_play = ctrl_c
    run(home.coordinator)


def test_restore_can_be_repeated_if_interrupted(home):
    # CTRL-C during the normal restore: the cleanup restores from the start
    run(home.coordinator)
    home.log.clear()
    home.hooks[0]()
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_only_volumes_are_restored_if_something_else_was_started(home):
    def switch():
        home.coordinator.uri = "x-sonosapi-stream:radio"

    home.coordinator.on_play = switch
    assert run(home.coordinator, 10) is None
    assert events(home, "restore") == []
    assert (home.coordinator.volume, home.member.volume) == (20, 30)


def test_restarting_the_same_queue_is_not_overridden(home):
    def switch():
        home.coordinator.uri = QUEUE

    home.coordinator.on_play = switch
    assert run(home.coordinator, 10) is None
    assert events(home, "restore") == []
    assert (home.coordinator.volume, home.member.volume) == (20, 30)


def test_one_failed_restore_does_not_stop_the_others(home):
    announce.Snapshot.fail_restore = ("Kitchen",)
    error = run(home.coordinator)
    assert "Kitchen" in error and "Study" not in error
    assert events(home, "restore") == ["Kitchen", "Study"]


@pytest.mark.parametrize("source", ["external", "cloud"])
def test_warns_if_source_cannot_be_resumed(home, capsys, source):
    setattr(announce.Snapshot, source, True)
    assert run(home.coordinator) is None
    assert "can't be resumed" in capsys.readouterr().err


def test_no_warning_if_nothing_was_playing(home, capsys):
    announce.Snapshot.external = True
    announce.Snapshot.transport_state = "STOPPED"
    run(home.coordinator)
    assert capsys.readouterr().err == ""


def test_snapshot_failure_leaves_playback_alone(home, monkeypatch):
    def fail(self):
        raise RuntimeError("offline")

    monkeypatch.setattr(announce.Snapshot, "snapshot", fail)
    assert "offline" in run(home.coordinator)
    assert home.log == []


def test_offline_speaker_does_not_stop_the_others_being_restored(home):
    announce.Snapshot.fail_restore = ("Kitchen",)
    home.coordinator.on_play = lambda: setattr(home.member, "offline", True)
    error = run(home.coordinator)
    assert "Kitchen" in error
    assert events(home, "restore") == ["Kitchen", "Study"]


def test_music_that_is_buffering_is_resumed(home, monkeypatch):
    states = []
    monkeypatch.setattr(announce.Snapshot, "transport_state", "TRANSITIONING")
    restore = announce.Snapshot.restore

    def record(self):
        states.append(self.transport_state)
        restore(self)

    monkeypatch.setattr(announce.Snapshot, "restore", record)
    run(home.coordinator)
    assert states == ["PLAYING", "PLAYING"]


def test_overlapping_announcement_waits_for_the_first(home):
    """The second must not save the first one as what was playing."""
    second = announce._GroupLock(home.coordinator)

    def check():
        assert second.acquire(blocking=False) is False

    home.coordinator.on_play = check
    assert run(home.coordinator) is None
    # Released afterwards
    assert second.acquire(blocking=False) is True
    second.release()


def test_lock_is_released_after_an_error(home):
    home.coordinator.states = [RuntimeError("gone")]
    run(home.coordinator)
    lock = announce._GroupLock(home.coordinator)
    assert lock.acquire(blocking=False) is True
    lock.release()


def test_waits_until_the_lock_is_free(home, monkeypatch):
    first = announce._GroupLock(home.coordinator)
    assert first.acquire() is True
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        assert home.log == []
        first.release()

    monkeypatch.setattr(announce.time, "sleep", sleep)
    second = announce._GroupLock(home.coordinator)
    assert second.acquire() is True
    assert len(waits) == 1
    second.release()


def test_lock_works_between_processes(home):
    code = (
        "import sys, types; from soco_cli import announce;"
        "announce.CONFIG_DIR = sys.argv[1];"
        "s = types.SimpleNamespace(uid=sys.argv[2]);"
        "print(announce._GroupLock(s).acquire(blocking=False))"
    )
    command = [sys.executable, "-c", code, announce.CONFIG_DIR, home.coordinator.uid]
    lock = announce._GroupLock(home.coordinator)
    lock.acquire()
    assert subprocess.check_output(command).strip() == b"False"
    lock.release()
    assert subprocess.check_output(command).strip() == b"True"


def test_announces_anyway_if_the_lock_file_cannot_be_used(home, monkeypatch, tmp_path):
    monkeypatch.setattr(announce, "CONFIG_DIR", str(tmp_path / "missing" / "dir"))
    monkeypatch.setattr(announce, "ensure_config_dir", lambda: None)
    assert run(home.coordinator) is None
    assert events(home, "play") == ["Study"]


# Resuming when it isn't straightforward


@pytest.mark.parametrize(
    "error",
    [SoCoUPnPException("No", "701", ""), ValueError("invalid timestamp")],
)
def test_track_restarts_if_its_position_cannot_be_restored(home, error):
    def restore(snapshot):
        home.log.append(("restore", snapshot.device.name, snapshot.track_position))
        if snapshot.track_position:
            raise error
        snapshot.device.uri = snapshot.media_uri

    announce.Snapshot.is_playing_queue = True
    announce.Snapshot.track_position = "0:01:00"
    announce.Snapshot.restore = restore
    assert run(home.coordinator) is None
    restores = [e for e in home.log if e[0] == "restore" and e[1] == "Study"]
    assert restores == [("restore", "Study", "0:01:00"), ("restore", "Study", None)]
    assert home.coordinator.uri == QUEUE


def test_other_restore_errors_are_not_retried(home):
    announce.Snapshot.fail_restore = ("Study",)
    announce.Snapshot.is_playing_queue = True
    announce.Snapshot.track_position = "0:01:00"
    assert run(home.coordinator) == "Can't fully restore: Study"
    assert home.log.count(("Study", "restore")) == 1


def _nothing_loaded(home):
    home.coordinator.uri = ""
    # The real one can't unload the announcement
    announce.Snapshot.restore = lambda _: None


def test_announcement_does_not_stay_loaded(home):
    _nothing_loaded(home)

    def load(arguments):
        home.coordinator.uri = dict(arguments)["CurrentURI"]

    home.coordinator.avTransport.SetAVTransportURI = load
    assert run(home.coordinator) is None
    assert home.coordinator.uri == "x-rincon-queue:RINCON_Study#0"


def test_failure_to_unload_the_announcement_is_not_an_error(home):
    _nothing_loaded(home)
    home.coordinator.avTransport.SetAVTransportURI = MagicMock(side_effect=OSError)
    assert run(home.coordinator) is None


def _run_with(home, sent):
    return announce._announce_with_restore(
        home.coordinator, URI, "bell", "audio/mpeg", None, lambda: sent
    )


def test_very_short_sound_can_finish_unseen(home):
    home.coordinator.states = ["TRANSITIONING", "STOPPED"]
    assert _run_with(home, True) is None
    assert announce.time.monotonic() < 3


def test_file_that_cannot_be_played_is_an_error(home):
    status = {
        "current_transport_state": "STOPPED",
        "current_transport_status": "ERROR_OCCURRED",
    }
    home.coordinator.get_current_transport_info = lambda: status
    assert "can't play the file" in _run_with(home, True)


def test_file_that_is_never_fetched_did_not_play(home):
    home.coordinator.states = ["STOPPED"]
    assert "didn't start" in _run_with(home, False)


def test_slow_start_is_not_taken_for_the_end(home):
    plays = ["STOPPED"] * 3 + ["TRANSITIONING"] * 20 + ["PLAYING"] * 5
    home.coordinator.states = plays + ["STOPPED"]
    assert _run_with(home, True) is None
    assert len(home.coordinator.states) == 1


def test_server_records_that_the_file_was_sent(tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"sound")
    server = http_server("127.0.0.1", str(tmp_path), "a.mp3", ["127.0.0.1"])
    url = "http://127.0.0.1:{}/".format(server.server_port)
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(url + "b.mp3", timeout=5)
        assert not server.file_sent
        assert urllib.request.urlopen(url + "a.mp3", timeout=5).read() == b"sound"
        for _ in range(100):
            if server.file_sent:
                break
            threading.Event().wait(0.02)
        assert server.file_sent
    finally:
        server.shutdown()
