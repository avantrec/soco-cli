"""Tests for announcements to several speakers at once."""

import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock

import pytest

from soco_cli import action_catalogue, announce, api, interactive, sonos, utils
from soco_cli.action_processor import process_action
from soco_cli.announce import FAILED, PLAYED, SKIPPED, announce_to_speakers
from soco_cli.audio_clip import ClipError, ClipUnsupported

WAIT = 5  # Seconds; only reached if a test fails


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


@pytest.fixture
def bell(tmp_path):
    f = tmp_path / "bell.mp3"
    f.write_bytes(b"mp3")
    return str(f)


class FakeClip:
    """An audio clip that can be told how to behave."""

    def __init__(self):
        self.on_prepare = lambda: None
        self.on_play = lambda: None
        self.on_cancel = lambda: None
        self.played = []
        self.cancelled = threading.Event()
        self.closed = False
        self.is_loaded = False

    def prepare(self):
        self.on_prepare()

    def play(self, url, volume):
        self.played.append((url, volume))
        self.is_loaded = True
        self.on_play()

    def cancel(self):
        self.on_cancel()
        self.cancelled.set()

    def close(self):
        self.closed = True


def raiser(error):
    def func():
        raise error

    return func


@pytest.fixture
def home(monkeypatch):
    """Gym, Kitchen and Study, with the file server and clips replaced."""
    speakers = [
        MagicMock(ip_address="192.168.0.{}".format(i), player_name=name)
        for i, name in enumerate(["Study", "Gym", "Kitchen"], start=1)
    ]
    for s in speakers:
        s.all_zones = set(speakers)
    clips = {s.player_name: FakeClip() for s in speakers}
    servers = []

    def http_server(ip, directory, filename, speaker_ips):
        server = MagicMock(server_port=54000, ip=ip, speaker_ips=speaker_ips)
        servers.append(server)
        return server

    cleanups = []
    monkeypatch.setattr(announce, "AudioClip", lambda s: clips[s.player_name])
    monkeypatch.setattr(announce, "http_server", http_server)
    monkeypatch.setattr(announce, "get_server_ip", lambda s: "192.168.0.100")
    monkeypatch.setattr(announce, "set_exit_cleanup", cleanups.append)
    monkeypatch.setattr(
        announce,
        "_announce_with_restore",
        MagicMock(side_effect=AssertionError("Must not be used")),
    )
    return SimpleNamespace(
        speakers=speakers, clips=clips, servers=servers, cleanups=cleanups
    )


def statuses(results):
    return [(r.name, r.status) for r in results]


def in_background(func):
    """Run func() in a thread. Returns a function that waits for its result."""
    result = []
    thread = threading.Thread(target=lambda: result.append(func()), daemon=True)
    thread.start()

    def wait():
        thread.join(WAIT)
        assert result, "Didn't finish"
        return result[0]

    return wait


def wait_for(condition):
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, "Timed out"
        time.sleep(0.005)


def test_all_speakers_play_at_once(home, bell):
    barrier = threading.Barrier(3, timeout=WAIT)
    for clip in home.clips.values():
        clip.on_play = barrier.wait
    results = announce_to_speakers(home.speakers, bell, 30)
    assert statuses(results) == [
        ("Gym", PLAYED),
        ("Kitchen", PLAYED),
        ("Study", PLAYED),
    ]
    for clip in home.clips.values():
        assert clip.played == [("http://192.168.0.100:54000/bell.mp3", 30)]


def test_no_clip_starts_before_every_speaker_is_ready(home, bell):
    release = threading.Event()
    home.clips["Study"].on_prepare = lambda: release.wait(WAIT)
    wait = in_background(lambda: announce_to_speakers(home.speakers, bell, None))
    wait_for(lambda: home.cleanups)
    time.sleep(0.1)
    assert not home.clips["Gym"].played
    release.set()
    assert {r.status for r in wait()} == {PLAYED}


def test_unsupported_speaker_is_skipped(home, bell):
    home.clips["Study"].on_prepare = raiser(ClipUnsupported("x"))
    results = announce_to_speakers(home.speakers, bell, None)
    assert statuses(results) == [
        ("Gym", PLAYED),
        ("Kitchen", PLAYED),
        ("Study", SKIPPED),
    ]


@pytest.mark.parametrize("error", [ClipError("Bad"), RuntimeError("Bad")])
@pytest.mark.parametrize("stage", ["on_prepare", "on_play"])
def test_one_failure_does_not_stop_the_others(home, bell, error, stage):
    setattr(home.clips["Gym"], stage, raiser(error))
    results = announce_to_speakers(home.speakers, bell, None)
    assert statuses(results) == [
        ("Gym", FAILED),
        ("Kitchen", PLAYED),
        ("Study", PLAYED),
    ]
    assert results[0].message == "Bad"


def test_slow_speaker_does_not_hold_up_the_others(home, bell, monkeypatch):
    monkeypatch.setattr(announce, "START_WAIT", 0.1)
    release = threading.Event()
    slow = home.clips["Study"]
    slow.on_prepare = lambda: release.wait(WAIT)
    wait = in_background(lambda: announce_to_speakers(home.speakers, bell, None))
    wait_for(lambda: home.clips["Gym"].played and home.clips["Kitchen"].played)
    assert not slow.played
    release.set()
    assert {r.status for r in wait()} == {PLAYED}


def test_cleanup_cancels_every_clip(home, bell):
    for clip in home.clips.values():
        clip.on_play = lambda c=clip: c.cancelled.wait(WAIT)
    # An error from one speaker must not leave the others playing
    home.clips["Gym"].on_cancel = lambda: (
        home.clips["Gym"].cancelled.set(),
        raiser(ClipError("x"))(),
    )
    wait = in_background(lambda: announce_to_speakers(home.speakers, bell, None))
    wait_for(lambda: all(c.played for c in home.clips.values()))
    home.cleanups[0]()
    assert all(c.cancelled.is_set() for c in home.clips.values())
    wait()


def test_cleanup_waits_for_a_clip_that_is_being_loaded(home, bell):
    clip = home.clips["Gym"]
    loading = threading.Event()

    def load():
        clip.is_loaded = False
        loading.set()
        time.sleep(0.1)
        clip.is_loaded = True
        clip.cancelled.wait(WAIT)

    clip.on_play = load
    loaded_at_cancel = []
    clip.on_cancel = lambda: loaded_at_cancel.append(clip.is_loaded)
    wait = in_background(lambda: announce_to_speakers(home.speakers, bell, None))
    assert loading.wait(WAIT)
    home.cleanups[0]()
    assert loaded_at_cancel == [True]
    wait()


def test_clips_do_not_start_after_cleanup(home, bell):
    release = threading.Event()
    home.clips["Study"].on_prepare = lambda: release.wait(WAIT)
    wait = in_background(lambda: announce_to_speakers(home.speakers, bell, None))
    wait_for(lambda: home.cleanups)
    home.cleanups[0]()
    release.set()
    assert {r.status for r in wait()} == {FAILED}
    assert not any(c.played for c in home.clips.values())
    assert all(c.closed for c in home.clips.values())


def test_one_server_per_local_address(home, bell, monkeypatch):
    monkeypatch.setattr(
        announce,
        "get_server_ip",
        lambda s: "10.0.0.1" if s.player_name == "Study" else "192.168.0.100",
    )
    announce_to_speakers(home.speakers, bell, None)
    assert sorted(s.ip for s in home.servers) == ["10.0.0.1", "192.168.0.100"]
    assert home.clips["Study"].played[0][0] == "http://10.0.0.1:54000/bell.mp3"
    assert home.clips["Gym"].played[0][0] == "http://192.168.0.100:54000/bell.mp3"


def test_hidden_speakers_can_fetch_the_file(home, bell):
    hidden = MagicMock(ip_address="192.168.0.9")
    home.speakers[0].all_zones = {home.speakers[0], hidden}
    announce_to_speakers(home.speakers, bell, None)
    assert set(home.servers[0].speaker_ips) == {
        "192.168.0.1",
        "192.168.0.2",
        "192.168.0.3",
        "192.168.0.9",
    }


@pytest.mark.parametrize("error", [None, ClipError("x")])
def test_servers_and_cleanup_are_removed(home, bell, error):
    if error:
        home.clips["Gym"].on_play = raiser(error)
    announce_to_speakers(home.speakers, bell, None)
    assert len(home.servers) == 1
    home.servers[0].shutdown.assert_called_once_with()
    assert home.cleanups[-1] is None


def test_no_server_address(home, bell, monkeypatch):
    monkeypatch.setattr(announce, "get_server_ip", lambda s: None)
    results = announce_to_speakers(home.speakers, bell, None)
    assert {r.status for r in results} == {FAILED}
    assert "IP address" in results[0].message


NOT_SUPPORTED = "doesn't support announcements over music"


def announce_all(home, *args):
    speaker = home.speakers[0]
    speaker.visible_zones = set(home.speakers)
    return process_action(speaker, "announce_all", list(args))


def test_action_plays_on_all_visible_speakers_quietly(home, bell, capsys):
    home.clips["Study"].on_prepare = raiser(ClipUnsupported("x"))
    assert announce_all(home, bell, "30") is True
    assert home.clips["Gym"].played[0][1] == 30
    assert home.clips["Kitchen"].played
    assert capsys.readouterr() == ("", "")


def test_action_reports_all_failures_in_one_error(home, bell, capsys):
    home.clips["Gym"].on_play = raiser(ClipError("Bad"))
    home.clips["Study"].on_play = raiser(ClipError("Worse"))
    assert announce_all(home, bell) is False
    err = capsys.readouterr().err
    assert err.count("Error:") == 1
    assert "'Gym': Bad" in err and "'Study': Worse" in err


def test_action_fails_if_no_speaker_supports_clips(home, bell, capsys):
    for clip in home.clips.values():
        clip.on_prepare = raiser(ClipUnsupported("x"))
    assert announce_all(home, bell) is False
    assert "No speakers support announcements over music" in capsys.readouterr().err


def test_everywhere_prints_a_line_for_each_speaker(home, bell, capsys):
    home.clips["Study"].on_prepare = raiser(ClipUnsupported("x"))
    assert announce.announce_everywhere(home.speakers, [bell, "30"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        "Gym: OK",
        "Kitchen: OK",
        "Study: skipped ({})".format(NOT_SUPPORTED),
    ]
    assert err == ""


def test_everywhere_reports_a_failure(home, bell, capsys):
    home.clips["Gym"].on_play = raiser(ClipError("Bad"))
    assert announce.announce_everywhere(home.speakers, [bell]) == 1
    out, err = capsys.readouterr()
    assert "Kitchen: OK" in out and "Gym" not in out
    assert "Gym" in err and "Bad" in err


def test_everywhere_fails_if_no_speaker_supports_clips(home, bell, capsys):
    for clip in home.clips.values():
        clip.on_prepare = raiser(ClipUnsupported("x"))
    assert announce.announce_everywhere(home.speakers, [bell]) == 1
    assert "No speakers support" in capsys.readouterr().err


def test_everywhere_fails_if_there_are_no_speakers(home, bell, capsys):
    assert announce.announce_everywhere([], [bell]) == 1
    assert "No speakers found" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [["missing.mp3"], ["BELL", "101"], ["BELL", "loud"], ["BELL", "1", "2"], []],
)
@pytest.mark.parametrize("everywhere", [True, False])
def test_bad_parameters_give_one_error(home, bell, capsys, args, everywhere):
    args = [bell if a == "BELL" else a for a in args]
    if everywhere:
        assert announce.announce_everywhere(home.speakers, args) == 1
    else:
        assert announce_all(home, *args) is False
    assert capsys.readouterr().err.count("Error:") == 1
    assert home.cleanups == []


@pytest.fixture
def run_main(monkeypatch, home):
    """Runs sonos.main(), returning the exit code and the replaced functions."""
    calls = SimpleNamespace(
        everywhere=MagicMock(return_value=0),
        run_command=MagicMock(return_value=(0, "", "")),
    )
    hidden = MagicMock(is_visible=False)
    monkeypatch.setattr(sonos, "announce_everywhere", calls.everywhere)
    monkeypatch.setattr(sonos, "run_command", calls.run_command)
    # main() disables logging for the whole process
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(
        sonos, "get_all_speakers", lambda use_scan=False: home.speakers + [hidden]
    )

    def run(*args, env=False):
        options = [] if env else ["--no-env"]
        monkeypatch.setattr(sonos.sys, "argv", ["sonos"] + options + list(args))
        with pytest.raises(SystemExit) as e:
            sonos.main()
        return e.value.code, calls

    return run


@pytest.mark.parametrize("action", ["announce", "announce_all", "ANNOUNCE"])
def test_all_speakers_announce_together(run_main, home, action):
    code, calls = run_main("_all_", action, "bell.mp3", "30")
    assert code == 0
    speakers, args = calls.everywhere.call_args[0]
    assert speakers[:3] == home.speakers and args == ["bell.mp3", "30"]
    assert calls.everywhere.call_count == 1
    calls.run_command.assert_not_called()


def test_other_actions_still_run_on_each_speaker(run_main, home):
    _, calls = run_main("_all_", "volume")
    calls.everywhere.assert_not_called()
    assert calls.run_command.call_count == len(home.speakers)


def test_registration():
    entry = action_catalogue.lookup("announce_all")
    assert entry is not None and entry.blocking is True
    assert "announce_all" in interactive.ACTIONS_TO_EXEC


def test_offline_speaker_does_not_stop_the_others(home, bell):
    class Offline(MagicMock):
        is_visible = PropertyMock(side_effect=OSError("Timed out"))

    offline = Offline(ip_address="192.168.0.8", player_name="Attic")
    home.clips["Attic"] = FakeClip()
    results = announce_to_speakers(home.speakers + [offline], bell, None)
    assert statuses(results) == [
        ("192.168.0.8", FAILED),
        ("Gym", PLAYED),
        ("Kitchen", PLAYED),
        ("Study", PLAYED),
    ]


def test_hidden_speakers_are_left_out(home, bell):
    home.speakers[0].is_visible = False
    results = announce_to_speakers(home.speakers, bell, None)
    assert statuses(results) == [("Gym", PLAYED), ("Kitchen", PLAYED)]
    assert not home.clips["Study"].played


def test_loops_work_after_announcing_on_all_speakers(run_main):
    command = "_all_ announce b.mp3 : loop 2 : _all_ volume : loop 2"
    _, calls = run_main(*command.split())
    assert calls.everywhere.call_count == 2
    # Three speakers, twice
    assert calls.run_command.call_count == 6


def test_speaker_from_environment_is_used_after_announcing(run_main, monkeypatch):
    monkeypatch.setenv("SPKR", "_all_")
    _, calls = run_main("announce", "b.mp3", ":", "volume", env=True)
    assert calls.everywhere.call_count == 1
    assert calls.run_command.call_count == 3


def test_sequence_continues_after_an_error(run_main, home, monkeypatch, capsys):
    monkeypatch.setattr(utils, "API", False)
    exited = MagicMock(side_effect=AssertionError("Exited early"))
    monkeypatch.setattr(utils.os, "_exit", exited)
    monkeypatch.setattr(sonos, "announce_everywhere", announce.announce_everywhere)
    code, calls = run_main("_all_", "announce", "missing.mp3", ":", "_all_", "volume")
    assert code == 1
    exited.assert_not_called()
    assert calls.run_command.call_count == 3
    assert "missing.mp3" in capsys.readouterr().err


# With '--json'


def lines_from(capsys):
    output = capsys.readouterr()
    return [json.loads(line) for line in output.out.splitlines()], output.err


@pytest.fixture
def mixed(home):
    """Gym plays, Kitchen fails and Study isn't supported."""
    home.clips["Study"].on_prepare = raiser(ClipUnsupported("x"))
    home.clips["Kitchen"].on_play = raiser(ClipError("Too busy"))
    return [
        {"speaker": "Gym", "status": "played", "message": None},
        {"speaker": "Kitchen", "status": "failed", "message": "Too busy"},
        {"speaker": "Study", "status": "skipped", "message": None},
    ]


def test_json_everywhere(run_main, home, mixed, bell, monkeypatch, capsys):
    monkeypatch.setattr(sonos, "announce_everywhere", announce.announce_everywhere)
    monkeypatch.setattr(sonos, "get_all_speakers", lambda use_scan: home.speakers)
    code, _ = run_main("--json", "_all_", "announce", bell)
    lines, error = lines_from(capsys)
    assert code == 1
    assert lines == [{"speaker": "_all_", "action": "announce", "result": mixed}]
    assert error == "Kitchen: Error: announcement failed: Too busy\n"


def test_json_everywhere_with_a_bad_parameter(run_main, home, monkeypatch, capsys):
    monkeypatch.setattr(sonos, "announce_everywhere", announce.announce_everywhere)
    code, _ = run_main("--json", "_all_", "announce", "missing.mp3")
    lines, error = lines_from(capsys)
    assert (code, lines) == (1, [])
    assert "missing.mp3" in error


@pytest.mark.parametrize("one_fails", [True, False])
def test_json_announce_all(home, mixed, bell, monkeypatch, one_fails):
    if not one_fails:
        home.clips["Kitchen"].on_play = lambda: None
        mixed[1] = {"speaker": "Kitchen", "status": "played", "message": None}
    monkeypatch.setattr(api, "SoCo", MagicMock)
    speaker = home.speakers[0]
    speaker.visible_zones = set(home.speakers)
    code, output, error = api.run_command(
        speaker, "announce_all", bell, json_output=True
    )
    assert code == int(one_fails)
    expected = {"speaker": "Study", "action": "announce_all", "result": mixed}
    assert json.loads(output) == expected
    assert ("Too busy" in error) is one_fails
