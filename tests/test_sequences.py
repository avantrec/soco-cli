"""Tests of command sequences: loops, waits, and errors that must be reported."""

import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import sonos, utils


@pytest.fixture
def run(monkeypatch, capsys):
    """Runs 'sonos', returning the exit code, the actions performed, and stderr"""
    calls = []

    def run_command(speaker, action, *args, **kwargs):
        utils.set_api()
        calls.append(" ".join([action] + list(args)))
        assert len(calls) < 50, "Still looping"
        return 0, "", ""

    # Each look at the clock takes a second
    clock = SimpleNamespace(now=0)

    def tick():
        clock.now += 1
        return clock.now

    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)
    monkeypatch.setattr(sonos, "run_command", run_command)
    monkeypatch.setattr(sonos, "seconds_until", lambda text: 2)
    monkeypatch.setattr(
        sonos, "get_speaker", lambda *args: SimpleNamespace(player_name="Gym")
    )

    def run_sonos(command, spkr=None):
        monkeypatch.setattr(utils, "API", False)
        monkeypatch.delenv("SPKR", raising=False)
        if spkr:
            monkeypatch.setenv("SPKR", spkr)
        monkeypatch.setattr("sys.argv", ["sonos"] + command.split())
        with monkeypatch.context() as m:
            m.setattr(sonos, "time", SimpleNamespace(time=tick))
            with pytest.raises(SystemExit) as finished:
                sonos.main()
        return finished.value.code, " ".join(calls), capsys.readouterr().err

    return run_sonos


@pytest.mark.parametrize(
    "command, expected",
    [
        ("g a : loop 2 : g b : loop 2", "a a b b"),
        ("g a : wait 0 : loop 2 : g b : loop 2", "a a b b"),
        ("g a : wait 0 : wait 0 : loop 2 : g b : wait 0 : loop 2", "a a b b"),
        ("g a : loop_for 2s : g b : loop 2", "a a a b b"),
        ("g a : loop_until 10:00 : g b : loop 2", "a a a b b"),
        ("g a : loop 1 : g b : loop 2 : g c : loop 2", "a b b c c"),
    ],
)
def test_a_loop_goes_back_to_the_previous_loop(run, command, expected):
    assert run(command) == (0, expected, "")


def test_the_spkr_variable_is_used_once_for_each_action(run):
    result = run("a : wait 0 : loop 2 : b : wait 0 : loop 2", spkr="Gym")
    assert result == (0, "a a b b", "")


@pytest.mark.parametrize(
    "wait", ["wait", "wait soon", "wait -5", "wait_for 1 2", "wait_until soon"]
)
def test_an_invalid_wait_ends_the_program(run, wait):
    code, actions, error = run("g a : {} : g b".format(wait))
    assert (code, actions) == (1, "a")
    assert error.count("Error:") == 1 and "requires" in error


def test_track_follow_with_a_parameter_is_an_error(run):
    code, actions, error = run("g a : g track_follow x : g b")
    assert (code, actions) == (1, "a b")
    assert "takes no parameters" in error


def test_messages_from_successful_actions_are_shown(monkeypatch, capsys):
    speaker = SimpleNamespace(player_name="Gym", is_visible=True)
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)
    monkeypatch.setattr(sonos, "get_speaker", lambda *args: speaker)
    monkeypatch.setattr(sonos, "get_all_speakers", lambda **kwargs: [speaker])
    monkeypatch.setattr(sonos, "run_command", lambda *a, **k: (0, "", "Error: Oh"))
    monkeypatch.setattr("sys.argv", ["sonos", "--no-env", "_all_", "a"])
    with pytest.raises(SystemExit):
        sonos.main()
    output = capsys.readouterr()
    assert "OK" not in output.out and "Error: Oh" in output.err

    monkeypatch.setattr(sonos, "run_command", lambda *a, **k: (0, "Out", "Error: Oh"))
    monkeypatch.setattr("sys.argv", ["sonos", "--no-env", "gym", "a"])
    with pytest.raises(SystemExit):
        sonos.main()
    assert capsys.readouterr() == ("Out\n", "Error: Oh\n")


# Every speaker, and mistakes in the command line


class Speaker:
    def __init__(self, name, offline=False):
        self._name = name
        self._offline = offline
        self.ip_address = "ip-" + name

    def _get(self, value):
        if self._offline:
            raise OSError("No route to host")
        return value

    is_visible = property(lambda self: self._get(True))
    player_name = property(lambda self: self._get(self._name))


@pytest.fixture
def run_all(run, monkeypatch, capsys):
    """Runs 'sonos' with the speakers supplied. Returns the code, stdout and stderr"""

    def run_sonos(command, speakers, results=(0, "", "")):

        def run_command(speaker, *args, **kwargs):
            utils.set_api()
            return results

        monkeypatch.setattr(sonos, "run_command", run_command)
        monkeypatch.setattr(sonos, "get_all_speakers", lambda use_scan: speakers)
        monkeypatch.setattr(utils, "API", True)
        monkeypatch.delenv("SPKR", raising=False)
        monkeypatch.setattr("sys.argv", ["sonos"] + command.split())
        with pytest.raises(SystemExit) as finished:
            sonos.main()
        captured = capsys.readouterr()
        return finished.value.code, captured.out, captured.err

    return run_sonos


@pytest.mark.parametrize("option", ["", "--json "])
def test_an_unreachable_speaker_does_not_stop_the_others(run_all, option):
    speakers = [Speaker("Gym"), Speaker("Attic", offline=True), Speaker("Study")]
    results = (0, "20", "")
    code, output, error = run_all(option + "_all_ volume", speakers, results)
    assert code == 1
    assert len(output.splitlines()) == 2
    assert error == "ip-Attic: Error: No route to host\n"


@pytest.mark.parametrize("option", ["", "--json "])
def test_no_speakers_is_an_error(run_all, option):
    assert run_all(option + "_all_ volume", []) == (1, "", "Error: No speakers found\n")


def test_an_error_and_its_speaker_are_on_the_same_stream(run_all):
    result = run_all("_all_ volume x", [Speaker("Gym")], (1, "", "Error: No"))
    assert result == (1, "", "Gym: Error: No\n")


def test_exceptions_are_reported_on_stderr(run_all, monkeypatch):
    monkeypatch.setattr(sonos, "get_speaker", MagicMock(side_effect=OSError("No")))
    assert run_all("gym volume", []) == (1, "", "Error: No\n")


def test_no_parameters_is_reported_on_stderr(run_all):
    code, output, error = run_all("", [])
    assert (code, output) == (1, "") and "No parameters supplied" in error


@pytest.mark.parametrize("command", ["g a : : g b", ": g a : g b", "g a : g b : :"])
def test_an_empty_command_is_an_error(run, command):
    code, actions, error = run(command)
    assert code == 1
    assert error.count("Error:") == 1 and "empty command" in error.lower()
    assert "index" not in error
    assert actions == "a b"


def test_a_missing_action_is_one_error(run):
    code, actions, error = run("g a : g : g b")
    assert (code, actions) == (1, "a b")
    assert error.count("Error:") == 1 and "At least 2 parameters" in error


def test_many_failures_are_not_success(run_all):
    results = (1, "", "Error: No")
    assert run_all("gym a : loop 256", [], results)[0] == 255


def test_wait_ignores_case(run):
    assert run("g a : WAIT 0 : Wait_For 0 : g b") == (0, "a b", "")


@pytest.mark.skipif(
    sys.version_info < (3, 7), reason="The output can't be reconfigured"
)
def test_output_can_be_any_text():
    code = (
        "from soco_cli import sonos\n"
        "sonos.get_speaker = lambda *_: object()\n"
        "sonos.run_command = lambda *_, **__: (0, 'K\\u00fcche', '')\n"
        "sonos.main()\n"
    )
    env = dict(os.environ, PYTHONIOENCODING="ascii")
    argv = [sys.executable, "-c", code, "--no-env", "gym", "track"]
    result = subprocess.run(argv, env=env, stdout=subprocess.PIPE, timeout=30)
    assert (result.returncode, result.stdout.strip()) == (0, b"K\\xfcche")


@pytest.mark.skipif(os.name == "nt", reason="Windows can't send these signals")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupted_program_has_not_succeeded(sig):
    argv = [sys.executable, "-m", "soco_cli", "--no-env", "--log=info", "wait", "30"]
    process = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True
    )
    for line in process.stderr:
        if "Waiting for" in line:
            break
    # If a signal arrives just before the wait starts, Python 3.7 and earlier don't
    # handle it until the wait ends
    time.sleep(0.5)
    process.send_signal(sig)
    process.communicate(timeout=20)
    # Ended by the signal, so that a shell script also stops
    assert process.returncode == -sig
