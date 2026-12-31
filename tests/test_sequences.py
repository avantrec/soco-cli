"""Tests of command sequences: loops, waits, and errors that must be reported."""

from types import SimpleNamespace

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
