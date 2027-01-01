"""Tests for the '--json' option and its equivalent in the Python API."""

import io
import json
import os
import signal
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from output_cases import Speaker, make_home, make_speaker  # noqa: E402

from soco_cli import (  # noqa: E402
    action_processor,
    api,
    json_output,
    play_local_file_lists,
    sonos,
    utils,
)
from soco_cli.api import run_command  # noqa: E402

PAUSED = {"speaker": "Gym", "action": "pause", "result": None}


@pytest.fixture(autouse=True)
def fake_soco(monkeypatch):
    """Let run_command() take the fake speakers."""
    monkeypatch.setattr(api, "SoCo", Speaker)
    # run_command() turns this on for good
    monkeypatch.setattr(utils, "API", True)


def run_json(speaker, action, *args):
    exit_code, output, error = run_command(speaker, action, *args, json_output=True)
    return exit_code, json.loads(output) if output else None, error


# The helper functions


def test_line_format():
    line = json_output.to_json_line("Gym", "volume", 25)
    assert line == '{"speaker": "Gym", "action": "volume", "result": 25}'


def test_line_keeps_non_ascii_text_and_stays_on_one_line():
    title = "Café\u2028a\u2029b\x85c\nd"
    line = json_output.to_json_line("Gym", "get_channel", title)
    assert "Café" in line
    assert len(line.splitlines()) == 1
    assert json.loads(line)["result"] == title


def test_line_accepts_values_that_json_does_not_know():
    line = json_output.to_json_line("Gym", "info", {"x": SimpleNamespace(a=1)})
    assert json.loads(line)["result"]["x"] == "namespace(a=1)"


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("0:03:25", 205),
        ("1:00:00", 3600),
        ("0:00:00", 0),
        ("NOT_IMPLEMENTED", None),
        ("", None),
        (None, None),
    ],
)
def test_hms_to_seconds(text, seconds):
    assert json_output.hms_to_seconds(text) == seconds


def test_print_line_escapes_what_the_terminal_cannot_show(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    json_output.print_line('{"a": "Café"}')
    json_output.print_line('{"a": "日本"}')
    lines = raw.getvalue().decode("cp1252").splitlines()
    assert lines[0] == '{"a": "Café"}'
    assert lines[1] == '{"a": "\\u65e5\\u672c"}'


def test_report_prints_text_only_in_text_mode(capsys):
    json_output.report(True, "on")
    json_output.report(25)
    assert capsys.readouterr().out == "on\n25\n"
    with json_output.collecting() as collected:
        assert json_output.json_mode()
        json_output.report(True, "on")
    assert not json_output.json_mode()
    assert collected.result is True
    assert capsys.readouterr().out == ""


def test_json_mode_is_per_thread():
    seen = []
    with json_output.collecting():
        thread = threading.Thread(target=lambda: seen.append(json_output.json_mode()))
        thread.start()
        thread.join()
    assert seen == [False]


# run_command()


def test_action_with_nothing_to_report():
    assert run_json(make_speaker(), "pause") == (0, PAUSED, "")


def test_text_mode_is_unchanged():
    assert run_command(make_speaker(), "volume") == (0, "25", "")


def test_speaker_is_the_one_named_not_its_coordinator():
    study = make_home()[1]
    code, output, _ = run_json(study, "pause")
    assert (code, output["speaker"]) == (0, "Study")


def test_speaker_keeps_the_name_used_in_the_command():
    speaker = make_speaker()
    speaker.pause = lambda: setattr(speaker, "player_name", "Garage")
    assert run_json(speaker, "pause")[1] == PAUSED


def test_alias_reports_the_full_action_name():
    speaker = make_speaker(stop=lambda: None, next=lambda: None)
    names = {a: run_json(speaker, a, *x)[1]["action"] for a, x in ALIASES}
    assert names == {"vol": "volume", "NEXT".lower(): "next", "ug": "ungroup"}


ALIASES = [("vol", ["10"]), ("next", []), ("ug", [])]


@pytest.fixture(autouse=True)
def allow_ungroup(monkeypatch):
    monkeypatch.setattr(Speaker, "unjoin", lambda self: None, raising=False)


def test_condition_met_reports_the_inner_action():
    assert run_json(make_speaker(), "if_playing", "pause") == (0, PAUSED, "")


def test_condition_not_met():
    expected = {"speaker": "Gym", "action": "if_stopped", "result": None}
    assert run_json(make_speaker(), "if_stopped", "pause") == (0, expected, "")


@pytest.mark.parametrize(
    "args, message",
    [
        (["volume", "loud"], "integer 0 to 100"),
        (["no_such_action"], "not recognised"),
        (["pause", "now"], "takes no parameter"),
        (["update"], "'update' can't be used with JSON output"),
        (["if_playing", "update"], "'update' can't be used with JSON output"),
    ],
)
def test_failure_gives_no_output(args, message):
    code, output, error = run_json(make_speaker(), *args)
    assert code == 1
    assert output is None
    assert message in error


def test_exception_gives_no_output():
    def fails():
        raise OSError("Timed out")

    code, output, error = run_json(make_speaker(pause=fails), "pause")
    assert (code, output) == (1, None)
    assert "Timed out" in error


def test_stray_prints_go_to_the_error_output():
    speaker = make_speaker(pause=lambda: print("Something\nodd"))
    assert run_json(speaker, "pause") == (0, PAUSED, "Something\nodd")


def test_output_is_captured_even_without_redirection(capsys):
    result = run_command(make_speaker(), "pause", json_output=True, redirect_io=False)
    assert json.loads(result[1]) == PAUSED
    assert capsys.readouterr().out == ""


def test_json_mode_ends_with_the_command():
    run_json(make_speaker(), "pause")
    assert not json_output.json_mode()


@pytest.mark.parametrize("options", ["p", "i", "sp"])
def test_playlist_options_that_print_are_refused(options, monkeypatch, tmp_path):
    played = []
    monkeypatch.setattr(
        play_local_file_lists, "play_local_file", lambda s, t: played.append(t)
    )
    (tmp_path / "a.mp3").write_text("")
    code, output, error = run_json(
        make_speaker(), "play_directory", str(tmp_path), options
    )
    assert (code, output, played) == (1, None, [])
    assert "can't be used with JSON output" in error


def test_shuffled_playlist_keeps_its_messages_off_stdout(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(play_local_file_lists, "play_local_file", lambda s, t: True)
    playlist = tmp_path / "list.txt"
    playlist.write_text("missing.mp3\nfound.mp3\n")
    (tmp_path / "found.mp3").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    code, output, error = run_json(make_speaker(), "play_m3u", str(playlist), "s")
    assert (code, output["result"]) == (0, None)
    assert "file not found" in error
    assert capsys.readouterr().out == ""


# Checking the command line


@pytest.mark.parametrize(
    "command",
    [
        "gym pause",
        "gym pause : gym track",
        "gym track : wait 1 : wait_for 1 : wait_until 10:00 : loop 2",
        "gym track : loop_for 1m : gym mute : loop_until 10:00 : loop_to_start",
        "_all_ volume : _all_ announce x.mp3",
        "gym if_playing volume 10",
        "gym no_such_action",
    ],
)
def test_allowed_sequences(command):
    assert json_output.check_sequences(split(command), None) is None


@pytest.mark.parametrize(
    "command, action",
    [
        ("gym track_follow", "track_follow"),
        ("gym pause : gym TFC", "TFC"),
        ("gym tf", "tf"),
        ("gym pause : gym update", "update"),
        ("gym if_playing if_muted update", "update"),
    ],
)
def test_refused_sequences(command, action):
    message = json_output.check_sequences(split(command), None)
    assert message == "Action '{}' can't be used with JSON output".format(action)


def test_missing_action_is_refused():
    assert "'gym'" in json_output.check_sequences([["gym"]], None)
    assert "no action" in json_output.check_sequences([[]], "gym").lower()


def test_check_allows_for_the_speaker_environment_variable():
    assert json_output.check_sequences([["pause"], ["wait", "1"]], "gym") is None
    assert "update" in json_output.check_sequences([["update"]], "gym")


def split(command):
    return [part.split() for part in command.split(" : ")]


# The command line


@pytest.fixture
def cli(monkeypatch, capsys):
    """Runs 'sonos', returning the exit code, the JSON objects and stderr."""
    home = make_home()
    speakers = {s.player_name.lower(): s for s in home[:-1]}
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)
    monkeypatch.setattr(sonos, "create_speaker_cache", lambda **kwargs: None)
    monkeypatch.setattr(sonos, "get_speaker", lambda name, local: speakers.get(name))
    monkeypatch.setattr(sonos, "get_all_speakers", lambda use_scan=False: list(home))
    monkeypatch.setattr(json_output, "_command_line", False)

    def exit_now(code):
        raise SystemExit(code)

    monkeypatch.setattr(utils.os, "_exit", exit_now)

    def run(*args, env=False):
        # As in a new process
        monkeypatch.setattr(utils, "API", False)
        options = ["--json"] + ([] if env else ["--no-env"])
        monkeypatch.setattr(sys, "argv", ["sonos"] + options + list(args))
        with pytest.raises(SystemExit) as e:
            sonos.main()
        output = capsys.readouterr()
        lines = [json.loads(line) for line in output.out.splitlines()]
        return e.value.code, lines, output.err

    run.speakers = speakers
    return run


def test_one_line_for_each_action(cli):
    code, lines, error = cli("gym", "pause", ":", "study", "mute", "on")
    assert (code, error) == (0, "")
    assert lines == [PAUSED, {"speaker": "Study", "action": "mute", "result": None}]


def test_loops_and_waits_print_nothing(cli):
    code, lines, _ = cli("gym", "pause", ":", "wait", "0", ":", "loop", "3")
    assert (code, lines) == (0, [PAUSED] * 3)


def test_speaker_environment_variable(cli, monkeypatch):
    monkeypatch.setenv("SPKR", "gym")
    assert cli("pause", env=True)[:2] == (0, [PAUSED])


def test_all_speakers_have_a_line_each(cli):
    def fails():
        raise OSError("Timed out")

    cli.speakers["study"].is_coordinator = True
    cli.speakers["study"].pause = fails
    code, lines, error = cli("_all_", "pause")
    assert code == 1
    assert [line["speaker"] for line in lines] == ["Gym", "Attic", "Kitchen"]
    assert error == "Study: Error: Timed out\n"


def test_warnings_are_shown_when_the_action_succeeds(cli):
    cli.speakers["gym"].pause = lambda: print("Careful", file=sys.stderr)
    assert cli("gym", "pause") == (0, [PAUSED], "Careful\n")


def test_refused_command_does_nothing(cli):
    paused = []
    cli.speakers["gym"].pause = lambda: paused.append(True)
    code, lines, error = cli("gym", "pause", ":", "gym", "update")
    assert (code, lines, paused) == (1, [], [])
    assert "'update' can't be used with JSON output" in error


@pytest.mark.parametrize("args", [["-i"], ["-i", "gym"], [], ["gym"]])
def test_an_action_is_needed(cli, args):
    code, lines, error = cli(*args)
    assert (code, lines) == (1, [])
    assert error != ""


def test_unknown_speaker(cli):
    code, lines, error = cli("cellar", "pause")
    assert (code, lines) == (1, [])
    assert "'cellar' not found" in error


def test_unexpected_exception_goes_to_stderr(cli, monkeypatch):
    def fails(name, local):
        raise OSError("No network")

    monkeypatch.setattr(sonos, "get_speaker", fails)
    assert cli("gym", "pause") == (1, [], "Error: No network\n")


def test_ctrl_c_prints_nothing_on_stdout(monkeypatch, capsys):
    monkeypatch.setattr(utils.os, "_exit", lambda code: None)
    monkeypatch.setattr(utils, "INTERACTIVE", False)
    monkeypatch.setattr(json_output, "_command_line", True)
    utils.sig_handler(signal.SIGINT, None)
    assert capsys.readouterr().out == ""


def test_text_exception_still_goes_to_stdout(cli, monkeypatch, capsys):
    def fails(name, local):
        raise OSError("No network")

    monkeypatch.setattr(sonos, "get_speaker", fails)
    monkeypatch.setattr(sys, "argv", ["sonos", "--no-env", "gym", "pause"])
    with pytest.raises(SystemExit):
        sonos.main()
    assert capsys.readouterr().out == "Error: No network\n"
