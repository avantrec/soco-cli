"""Tests that mistakes in loop actions end the program, instead of looping forever."""

from types import SimpleNamespace

import pytest

from soco_cli import sonos, utils


class StillLooping(BaseException):
    """Not an Exception, so that main() doesn't catch it"""


@pytest.mark.parametrize(
    "loop_action, message",
    [
        ("loop 3 4", "'loop' takes no parameters, or a number"),
        ("loop soon", "'loop' takes no parameters, or a number"),
        ("loop 0", "'loop' takes no parameters, or a number"),
        ("loop_to_start 1", "'loop_to_start' takes no parameters"),
        ("loop_for", "'loop_for' requires one parameter"),
        ("loop_for 1 2", "'loop_for' requires one parameter"),
        ("loop_for soon", "'loop_for' requires one parameter"),
        ("loop_until", "'loop_until' requires one parameter"),
        ("loop_until 10:00 11:00", "'loop_until' requires one parameter"),
        ("loop_until soon", "'loop_until' requires one parameter"),
    ],
)
def test_loop_error_after_another_action(monkeypatch, capsys, loop_action, message):
    calls = []

    def run_command(speaker, action, *args, **kwargs):
        # As in the real function, errors no longer exit the program after this
        utils.set_api()
        calls.append(action)
        if len(calls) > 3:
            raise StillLooping
        return 0, "", ""

    monkeypatch.setattr(utils, "API", False)
    monkeypatch.delenv("SPKR", raising=False)
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)
    monkeypatch.setattr(sonos, "run_command", run_command)
    monkeypatch.setattr(
        sonos, "get_speaker", lambda *args: SimpleNamespace(player_name="Gym")
    )
    command = "sonos gym play : {} : gym stop".format(loop_action)
    monkeypatch.setattr("sys.argv", command.split())
    with pytest.raises(SystemExit) as finished:
        sonos.main()
    assert finished.value.code == 1
    assert calls == ["play"]
    errors = capsys.readouterr().err
    assert errors.count("Error:") == 1 and message in errors
