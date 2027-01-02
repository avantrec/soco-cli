import io
import json
import os
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402
from mcp.client import Client  # noqa: E402

from soco_cli import mcp_server  # noqa: E402
from soco_cli.config_dir import get_config_dir  # noqa: E402
from soco_cli.mcp_server import (  # noqa: E402
    READ_ONLY_TOOLS,
    ServerConfig,
    build_server,
)


def _run(server, fn):
    async def go():
        async with Client(server) as client:
            return await fn(client)

    return anyio.run(go)


def tool_names(server):
    async def fn(c):
        return {t.name for t in (await c.list_tools()).tools}

    return _run(server, fn)


def call_raw(server, name, args=None):
    async def fn(c):
        return await c.call_tool(name, args or {})

    return _run(server, fn)


def call(server, name, args=None):
    res = call_raw(server, name, args)
    assert not res.is_error, res.content[0].text
    if res.structured_content is not None:
        sc = res.structured_content
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def test_tool_names_full_and_read_only():
    names = tool_names(build_server(ServerConfig()))
    assert {
        "list_speakers",
        "rediscover_speakers",
        "list_actions",
        "describe_action",
    } <= names
    ro = tool_names(build_server(ServerConfig(read_only=True)))
    assert ro <= READ_ONLY_TOOLS
    assert "list_speakers" in ro


def test_describe_action_accepts_alias_and_reports_how_to_run():
    r = call(build_server(ServerConfig()), "describe_action", {"action": "wsf"})
    assert r["name"] == "wait_stopped_for" and r["how_to_run"] == "run_background"


def test_describe_unknown_action_is_tool_error():
    res = call_raw(build_server(ServerConfig()), "describe_action", {"action": "nope"})
    assert res.is_error and "list_actions" in res.content[0].text


def test_list_actions_categories_and_one_category():
    server = build_server(ServerConfig())
    cats = call(server, "list_actions")["categories"]
    assert cats and {"name", "count"} == set(cats[0])
    r = call(server, "list_actions", {"category": cats[0]["name"]})
    assert r["category"] == cats[0]["name"] and len(r["actions"]) == cats[0]["count"]
    assert {"name", "aliases", "summary"} == set(r["actions"][0])
    res = call_raw(server, "list_actions", {"category": "Bogus"})
    assert res.is_error and cats[0]["name"] in res.content[0].text


def test_list_speakers_reports_per_speaker_errors(monkeypatch):
    good = SimpleNamespace(
        player_name="Kitchen",
        ip_address="10.0.0.1",
        is_visible=True,
        is_coordinator=True,
        household_id="HH1",
        get_speaker_info=lambda: {"model_name": "Sonos One"},
    )
    good.group = SimpleNamespace(coordinator=good)

    def boom():
        raise OSError("unreachable")

    bad = SimpleNamespace(
        player_name="Den",
        ip_address="10.0.0.2",
        is_visible=True,
        get_speaker_info=boom,
    )

    class Unreachable(object):
        ip_address = "10.0.0.3"

        @property
        def player_name(self):
            raise OSError("no route")

    monkeypatch.setattr(
        mcp_server,
        "get_all_speakers",
        # A scan is needed to find the speakers in every Sonos system
        lambda use_scan=False: [good, bad, Unreachable()] if use_scan else [],
    )
    rows = call(build_server(ServerConfig()), "list_speakers")
    assert rows[0] == {
        "name": "Kitchen",
        "ip_address": "10.0.0.1",
        "model_name": "Sonos One",
        "is_coordinator": True,
        "coordinator": "Kitchen",
        "household_id": "HH1",
    }
    assert rows[1]["name"] == "Den" and rows[1]["error"]
    assert rows[2] == {"name": None, "ip_address": "10.0.0.3", "error": "no route"}


def test_rediscover_speakers_scans_for_every_system(monkeypatch):
    from soco_cli import api

    calls = []
    monkeypatch.setattr(api, "rescan_speakers", lambda: calls.append("rescan"))
    monkeypatch.setattr(
        mcp_server, "get_all_speakers", lambda use_scan=False: ["a", "b"]
    )
    assert call(build_server(ServerConfig()), "rediscover_speakers") == {
        "speakers_found": 2
    }
    assert calls == ["rescan"]


def test_main_without_mcp_prints_install_hint(monkeypatch, capsys):
    monkeypatch.setattr(mcp_server, "MCP_AVAILABLE", False)
    with pytest.raises(SystemExit) as e:
        mcp_server.main([])
    assert e.value.code == 1 and "soco-cli[mcp]" in capsys.readouterr().err


def test_default_macro_file_is_in_config_dir():
    assert ServerConfig().macro_file == os.path.join(get_config_dir(), "macros.txt")


def test_default_port_is_8001():
    assert mcp_server._parse_args([]).port == 8001


def test_version_works_without_mcp(monkeypatch, capsys):
    monkeypatch.setattr(mcp_server, "MCP_AVAILABLE", False)
    with pytest.raises(SystemExit) as e:
        mcp_server.main(["--version"])
    out = capsys.readouterr()
    assert e.value.code == 0 and "soco-cli[mcp]" not in out.err and out.out.strip()


# General tools

import subprocess  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

from soco_cli import mcp_runner  # noqa: E402
from soco_cli.async_ops import ActiveAsyncOps  # noqa: E402


@pytest.fixture
def fake_run(monkeypatch):
    device = SimpleNamespace(player_name="Kitchen", ip_address="192.168.0.10")
    monkeypatch.setattr(mcp_runner, "get_soco_object", lambda *a, **k: (device, ""))
    monkeypatch.setattr(mcp_runner, "speaker_address", lambda d: d.ip_address)
    fake = MagicMock(return_value=(0, "done", ""))
    monkeypatch.setattr(mcp_runner, "run_command", fake)
    return fake


def test_run_action_destructive_refused_by_default_and_allowed_with_flag(fake_run):
    res = call_raw(
        build_server(ServerConfig()),
        "run_action",
        {"speaker": "Kitchen", "action": "cq"},
    )
    assert (
        res.is_error
        and "--allow-destructive" in res.content[0].text
        and not fake_run.called
    )
    res = call_raw(
        build_server(ServerConfig(allow_destructive=True)),
        "run_action",
        {"speaker": "Kitchen", "action": "cq"},
    )
    assert not res.is_error and fake_run.called


def test_run_action_success_result(fake_run):
    r = call(
        build_server(ServerConfig()),
        "run_action",
        {"speaker": "Kitchen", "action": "volume", "args": ["20"]},
    )
    assert r["result"] == "done" and r["args"] == ["20"] and r["exit_code"] == 0


def test_run_action_unknown_speaker_is_tool_error(fake_run):
    fake_run.return_value = (1, "", "Error: speaker 'Kitchn' not found")
    res = call_raw(
        build_server(ServerConfig()),
        "run_action",
        {"speaker": "Kitchn", "action": "volume"},
    )
    assert res.is_error and "not found" in res.content[0].text


def test_run_action_exception_is_tool_error(fake_run):
    fake_run.side_effect = OSError("boom")
    res = call_raw(
        build_server(ServerConfig()),
        "run_action",
        {"speaker": "Kitchen", "action": "volume"},
    )
    assert res.is_error and "boom" in res.content[0].text


def test_run_action_points_blocking_and_sequence_only_elsewhere():
    s = build_server(ServerConfig())
    assert (
        "run_background"
        in call_raw(
            s, "run_action", {"speaker": "K", "action": "play_file", "args": ["a.mp3"]}
        )
        .content[0]
        .text
    )
    assert (
        "run_sequence"
        in call_raw(s, "run_action", {"speaker": "K", "action": "tf"}).content[0].text
    )
    assert (
        "run_sequence"
        in call_raw(s, "run_action", {"speaker": "_all_", "action": "pause"})
        .content[0]
        .text
    )
    assert (
        "run_sequence"
        in call_raw(s, "run_action", {"speaker": "_ALL_", "action": "pause"})
        .content[0]
        .text
    )


def test_run_sequence_passes_argv_without_shell(monkeypatch):
    fake = MagicMock(return_value=subprocess.CompletedProcess([], 0, "ok\n", ""))
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    r = call(
        build_server(ServerConfig()),
        "run_sequence",
        {"command_line": '"Test\'s Room" volume 20 : Kitchen pause'},
    )
    argv = fake.call_args[0][0]
    assert argv[-6:] == ["Test's Room", "volume", "20", ":", "Kitchen", "pause"]
    assert fake.call_args[1].get("shell") is None
    assert fake.call_args[1]["stdin"] == subprocess.DEVNULL
    assert r["output"] == "ok"


def test_run_sequence_refuses_destructive_segment(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    res = call_raw(
        build_server(ServerConfig()),
        "run_sequence",
        {"command_line": "Kitchen pause : Kitchen cq"},
    )
    assert res.is_error and "clear_queue" in res.content[0].text and not fake.called
    res = call_raw(
        build_server(ServerConfig()), "run_sequence", {"command_line": "-l Kitchen cq"}
    )
    assert res.is_error and not fake.called


def test_run_sequence_failure_includes_output(monkeypatch):
    fake = MagicMock(
        return_value=subprocess.CompletedProcess([], 1, "", "Error: nope\n")
    )
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    res = call_raw(
        build_server(ServerConfig()), "run_sequence", {"command_line": "Kitchen pause"}
    )
    assert res.is_error and "nope" in res.content[0].text


def test_run_sequence_timeout_kills_and_reports():
    res = call_raw(
        build_server(ServerConfig()),
        "run_sequence",
        {"command_line": "wait 10s", "timeout_s": 1},
    )
    assert res.is_error and "Timed out" in res.content[0].text


def test_run_sequence_timeout_is_capped(monkeypatch):
    fake = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    call(
        build_server(ServerConfig(timeout_cap_s=5)),
        "run_sequence",
        {"command_line": "wait 1s", "timeout_s": 500},
    )
    assert fake.call_args[1]["timeout"] == 5


class FakeProc(object):
    """A Popen stand-in: still running after the startup check, unless 'returncode' is given."""

    def __init__(self, pid, returncode=None, err=""):
        self.pid = pid
        self.returncode = returncode
        self.stderr = io.StringIO(err)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("sonos", timeout)
        return self.returncode


def _background_setup(monkeypatch, fake_run, pids):
    ops = ActiveAsyncOps()
    popen = MagicMock(side_effect=[FakeProc(p) for p in pids])
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", popen)
    kill = MagicMock()
    monkeypatch.setattr("soco_cli.async_ops.kill", kill)
    return ops, popen, kill


def test_second_background_for_same_speaker_stops_first(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101, 102])
    server = build_server(ServerConfig(), ops)
    args = {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["10s"]}
    call(server, "run_background", args)
    call(server, "run_background", args)
    assert kill.call_args[0][0] == 101
    assert ops.get_async_pid("192.168.0.10") == 102


def test_background_popen_uses_devnull_and_captures_stderr(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101])
    r = call(
        build_server(ServerConfig(), ops),
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["10s"]},
    )
    kw = popen.call_args[1]
    assert kw["stdin"] == kw["stdout"] == subprocess.DEVNULL
    assert kw["stderr"] == subprocess.PIPE
    assert popen.call_args[0][0][-3:] == ["192.168.0.10", "wait_stopped_for", "10s"]
    assert r["pid"] == 101 and r["running"] is True
    assert ops.get_async_pid("192.168.0.10") == 101


def test_background_immediate_failure_is_reported(monkeypatch, fake_run):
    ops = ActiveAsyncOps()
    proc = FakeProc(101, returncode=1, err="Error: action needs a duration\n")
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", MagicMock(return_value=proc))
    res = call_raw(
        build_server(ServerConfig(), ops),
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["bad"]},
    )
    assert res.is_error and "action needs a duration" in res.content[0].text
    assert ops.get_async_pid("192.168.0.10") is None


def test_background_immediate_success_is_reported_finished(monkeypatch, fake_run):
    ops = ActiveAsyncOps()
    proc = FakeProc(101, returncode=0)
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", MagicMock(return_value=proc))
    r = call(
        build_server(ServerConfig(), ops),
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stop", "args": []},
    )
    assert r["running"] is False
    assert ops.get_async_pid("192.168.0.10") is None


def test_background_failure_without_stderr_names_exit_code(monkeypatch, fake_run):
    ops = ActiveAsyncOps()
    proc = FakeProc(101, returncode=3)
    monkeypatch.setattr(mcp_runner.subprocess, "Popen", MagicMock(return_value=proc))
    res = call_raw(
        build_server(ServerConfig(), ops),
        "run_sequence",
        {"command_line": "wait 10s", "background": True},
    )
    assert res.is_error and "exited with code 3" in res.content[0].text


def test_run_background_rejects_non_blocking(fake_run):
    res = call_raw(
        build_server(ServerConfig()),
        "run_background",
        {"speaker": "Kitchen", "action": "volume"},
    )
    assert res.is_error and "run_action" in res.content[0].text


def test_stop_background(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101])
    server = build_server(ServerConfig(), ops)
    call(
        server,
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["10s"]},
    )
    r = call(server, "stop_background", {"speaker": "Kitchen"})
    assert r["stopped"] == 1 and kill.call_args[0][0] == 101
    assert call(server, "stop_background", {"speaker": "Kitchen"})["stopped"] == 0


def test_list_macros_missing_file_is_empty(tmp_path):
    assert (
        call(
            build_server(ServerConfig(macro_file=str(tmp_path / "none.txt"))),
            "list_macros",
            {},
        )
        == []
    )


def test_list_macros_reloads_each_call(tmp_path):
    f = tmp_path / "m.txt"
    f.write_text("a = %1 pause\n")
    server = build_server(ServerConfig(macro_file=str(f)))
    assert call(server, "list_macros", {}) == [
        {"name": "a", "definition": "%1 pause", "arg_count": 1}
    ]
    f.write_text("a = %1 pause\nb = Kitchen play\n")
    assert [m["name"] for m in call(server, "list_macros", {})] == ["a", "b"]


def test_run_macro_refuses_destructive_expansion(tmp_path, monkeypatch):
    (tmp_path / "m.txt").write_text("wipe = %1 clear_queue\n")
    fake = MagicMock()
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    monkeypatch.setattr(
        "soco_cli.macros.substitute_speaker_ips",
        MagicMock(side_effect=AssertionError("no lookups")),
    )
    res = call_raw(
        build_server(ServerConfig(macro_file=str(tmp_path / "m.txt"))),
        "run_macro",
        {"name": "wipe", "args": ["Kitchen"]},
    )
    assert res.is_error and "clear_queue" in res.content[0].text and not fake.called


def test_run_macro_separator_argument_cannot_smuggle_destructive_action(tmp_path):
    (tmp_path / "m.txt").write_text("m = %1 pause %2 %3 %4\n")
    res = call_raw(
        build_server(ServerConfig(macro_file=str(tmp_path / "m.txt"))),
        "run_macro",
        {"name": "m", "args": ["Kitchen", ":", "Kitchen", "cq"]},
    )
    assert res.is_error and "clear_queue" in res.content[0].text


def test_run_macro_runs_expansion(tmp_path, monkeypatch):
    (tmp_path / "m.txt").write_text("quiet = %1 volume 5\n")
    fake = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    monkeypatch.setattr(
        "soco_cli.macros.substitute_speaker_ips", lambda line, **k: line
    )
    call(
        build_server(ServerConfig(macro_file=str(tmp_path / "m.txt"))),
        "run_macro",
        {"name": "quiet", "args": ["Kitchen"]},
    )
    assert fake.call_args[0][0][-3:] == ["Kitchen", "volume", "5"]


def test_run_macro_unknown_name(tmp_path):
    (tmp_path / "m.txt").write_text("a = Kitchen play\n")
    res = call_raw(
        build_server(ServerConfig(macro_file=str(tmp_path / "m.txt"))),
        "run_macro",
        {"name": "zzz"},
    )
    assert res.is_error and "list_macros" in res.content[0].text


def test_read_only_mode_exposes_only_list_macros():
    names = tool_names(build_server(ServerConfig(read_only=True)))
    assert "list_macros" in names and names <= READ_ONLY_TOOLS
    assert "run_action" not in names


def test_general_tool_annotations():
    async def fn(c):
        return {t.name: t.annotations for t in (await c.list_tools()).tools}

    ann = _run(build_server(ServerConfig()), fn)
    for n in ("run_action", "run_background", "run_sequence", "run_macro"):
        assert ann[n].destructive_hint is True
    assert ann["stop_background"].destructive_hint is False
    assert ann["list_macros"].read_only_hint is True


def test_sonos_argv_ignores_env_and_ends_options():
    argv = mcp_runner.sonos_argv(["Kitchen", "pause"], True)
    assert argv[3:] == ["--no-env", "-l", "--", "Kitchen", "pause"]
    assert mcp_runner.sonos_argv(["x"], False)[3:] == ["--no-env", "--", "x"]


def test_run_sequence_conditional_cannot_hide_destructive_action(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    for line in ("Kitchen if_stopped cq", "Kitchen if_stopped if_queue clear_queue"):
        res = call_raw(
            build_server(ServerConfig()), "run_sequence", {"command_line": line}
        )
        assert res.is_error and "clear_queue" in res.content[0].text
    assert not fake.called


def test_run_macro_conditional_cannot_hide_destructive_action(tmp_path):
    (tmp_path / "m.txt").write_text("m = %1 if_playing %2\n")
    res = call_raw(
        build_server(ServerConfig(macro_file=str(tmp_path / "m.txt"))),
        "run_macro",
        {"name": "m", "args": ["Kitchen", "cq"]},
    )
    assert res.is_error and "clear_queue" in res.content[0].text


def test_mid_segment_option_reaches_cli_only_after_double_dash(monkeypatch):
    fake = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    call(
        build_server(ServerConfig()),
        "run_sequence",
        {"command_line": "Kitchen pause --save-aliases /tmp/x"},
    )
    argv = fake.call_args[0][0]
    assert (
        argv.index("--") < argv.index("--save-aliases")
        and "--no-env" in argv[: argv.index("--")]
    )


def test_background_option_in_args_is_after_double_dash(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101])
    call(
        build_server(ServerConfig(), ops),
        "run_background",
        {
            "speaker": "Kitchen",
            "action": "wait_stopped_for",
            "args": ["--save-aliases", "/tmp/x"],
        },
    )
    argv = popen.call_args[0][0]
    assert "--no-env" in argv and argv.index("--") < argv.index("--save-aliases")


def test_run_sequence_timeout_has_minimum_of_one(monkeypatch):
    fake = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(mcp_runner.subprocess, "run", fake)
    call(
        build_server(ServerConfig()),
        "run_sequence",
        {"command_line": "wait 1s", "timeout_s": 0},
    )
    assert fake.call_args[1]["timeout"] == 1


# Everyday tools

from soco_cli import mcp_everyday  # noqa: E402


def list_tools(server):
    async def fn(c):
        return {t.name: t for t in (await c.list_tools()).tools}

    return _run(server, fn)


def actions(fake):
    return [c.args[1] for c in fake.call_args_list]


@pytest.fixture
def playlists(monkeypatch):
    """Fake playlist lookup: records (device, name, library) and finds 'Pilates' only."""
    calls = []

    def fake(device, name, library=False):
        calls.append((device.player_name, name, library))
        return SimpleNamespace(title="Pilates") if name == "Pilates" else None

    monkeypatch.setattr(mcp_runner, "get_playlist", fake)
    return calls


def test_play_playlist_clears_then_queues_then_plays_even_without_flag(
    fake_run, playlists
):
    call(
        build_server(ServerConfig()),
        "play_playlist",
        {"speaker": "Kitchen", "name": "Pilates"},
    )
    assert actions(fake_run) == [
        "clear_queue",
        "add_playlist_to_queue",
        "play_from_queue",
    ]
    assert fake_run.call_args.args[2:] == ("1",)


def test_play_playlist_library_flag(fake_run, playlists):
    call(
        build_server(ServerConfig()),
        "play_playlist",
        {"speaker": "Kitchen", "name": "Pilates", "library": True},
    )
    assert actions(fake_run)[1] == "add_library_playlist_to_queue"
    assert playlists == [("Kitchen", "Pilates", True)]


def test_play_playlist_unknown_name_leaves_queue_alone(fake_run, playlists):
    # The add step would fail ('Playlist not found'): the queue must not be cleared
    fake_run.side_effect = lambda dev, action, *a, **k: (
        (1, "", "Error: Playlist 'Pilatez' not found")
        if action == "add_playlist_to_queue"
        else (0, "", "")
    )
    res = call_raw(
        build_server(ServerConfig()),
        "play_playlist",
        {"speaker": "Kitchen", "name": "Pilatez"},
    )
    assert res.is_error and "'Pilatez' not found" in res.content[0].text
    assert "clear_queue" not in actions(fake_run)
    assert actions(fake_run) == []


def test_play_playlist_lookup_error_is_tool_error(fake_run, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("unreachable")

    monkeypatch.setattr(mcp_runner, "get_playlist", boom)
    res = call_raw(
        build_server(ServerConfig()),
        "play_playlist",
        {"speaker": "Kitchen", "name": "Pilates"},
    )
    assert res.is_error and "unreachable" in res.content[0].text
    assert actions(fake_run) == []


def test_set_volume_routes(fake_run):
    s = build_server(ServerConfig())
    call(s, "set_volume", {"speaker": "K", "level": 20})
    assert fake_run.call_args.args[1:] == ("volume", "20")
    call(s, "set_volume", {"speaker": "K", "change": -5, "group": True})
    assert fake_run.call_args.args[1:] == ("group_relative_volume", "-5")
    call(s, "set_volume", {"speaker": "K"})
    assert fake_run.call_args.args[1:] == ("volume",)
    assert call_raw(s, "set_volume", {"speaker": "K", "level": 101}).is_error
    assert call_raw(s, "set_volume", {"speaker": "K", "level": 5, "change": 1}).is_error


def test_mute_routes(fake_run):
    s = build_server(ServerConfig())
    call(s, "mute", {"speaker": "K", "on": False, "group": True})
    assert fake_run.call_args.args[1:] == ("group_mute", "off")
    call(s, "mute", {"speaker": "K"})
    assert fake_run.call_args.args[1:] == ("mute",)


def test_playback_unreachable_speaker_is_tool_error(fake_run):
    fake_run.return_value = (1, "", "Error: speaker 'Attic' not found")
    assert call_raw(
        build_server(ServerConfig()),
        "playback",
        {"speaker": "Attic", "command": "pause"},
    ).is_error


def test_everyday_tools_reject_all_speaker(fake_run):
    s = build_server(ServerConfig())
    for _all in ("_all_", "_ALL_"):
        res = call_raw(s, "playback", {"speaker": _all, "command": "pause"})
        assert res.is_error and "run_sequence" in res.content[0].text
    assert call_raw(s, "get_queue", {"speaker": "_all_"}).is_error
    assert not fake_run.called


def test_read_only_mode_has_only_read_tools():
    names = tool_names(build_server(ServerConfig(read_only=True)))
    assert "play_playlist" not in names and "now_playing" in names
    assert "run_action" not in names and names <= READ_ONLY_TOOLS
    assert {"now_playing", "list_favourites", "search_library", "get_queue"} <= names


def test_favourite_descriptions_mention_favorites():
    tools = list_tools(build_server(ServerConfig()))
    assert "favorites" in tools["list_favourites"].description
    assert "favorites" in tools["play_favourite"].description


def test_annotations():
    tools = list_tools(build_server(ServerConfig()))
    assert tools["now_playing"].annotations.read_only_hint is True
    assert tools["play_playlist"].annotations.destructive_hint is True
    assert tools["playback"].annotations.destructive_hint is False
    assert "replaces" in tools["play_playlist"].description


def test_play_from_library_call_sequence(fake_run):
    results = {"search_tracks": "1 track", "queue_search_result_number": "7\n"}
    fake_run.side_effect = lambda dev, action, *a, **k: (
        0,
        results.get(action, ""),
        "",
    )
    call(
        build_server(ServerConfig()),
        "play_from_library",
        {"speaker": "Kitchen", "query": "Yesterday"},
    )
    assert actions(fake_run) == [
        "search_tracks",
        "queue_search_result_number",
        "play_from_queue",
    ]
    assert fake_run.call_args.args[2:] == ("7",)
    assert "clear_queue" not in actions(fake_run)


def test_play_from_library_album(fake_run):
    fake_run.return_value = (0, "3", "")
    call(
        build_server(ServerConfig()),
        "play_from_library",
        {"speaker": "Kitchen", "query": "Abbey Road", "kind": "album"},
    )
    assert actions(fake_run)[0] == "search_albums"


def test_now_playing_all_coordinators_with_inline_errors(fake_run, monkeypatch):
    ok = SimpleNamespace(player_name="Kitchen", is_coordinator=True, is_visible=True)
    bad = SimpleNamespace(player_name="Den", is_coordinator=True, is_visible=True)
    boost = SimpleNamespace(player_name="Boost", is_coordinator=True, is_visible=False)
    member = SimpleNamespace(player_name="Bath", is_coordinator=False)
    monkeypatch.setattr(
        mcp_everyday,
        "get_all_speakers",
        lambda use_scan=False: [ok, bad, boost, member] if use_scan else [],
    )

    def fake(dev, action, *a, **k):
        if dev is bad:
            return (1, "", "Error: Den unreachable")
        return (0, action + "!", "")

    fake_run.side_effect = fake
    lookups = []
    monkeypatch.setattr(
        mcp_runner, "get_soco_object", lambda *a, **k: lookups.append(a) or (None, "")
    )
    rows = call(build_server(ServerConfig()), "now_playing")
    assert rows[0] == {
        "speaker": "Kitchen",
        "track": "track!",
        "playback": "playback!",
        "volume": "volume!",
    }
    assert rows[1] == {"speaker": "Den", "error": "Error: Den unreachable"}
    assert len(rows) == 2
    # The SoCo objects are used directly: no per-action speaker lookups
    assert lookups == []


def test_now_playing_all_runs_groups_in_parallel(fake_run, monkeypatch):
    import threading

    names = ["A", "B", "C"]
    speakers = [
        SimpleNamespace(player_name=n, is_coordinator=True, is_visible=True)
        for n in names
    ]
    monkeypatch.setattr(
        mcp_everyday, "get_all_speakers", lambda use_scan=False: speakers
    )
    barrier = threading.Barrier(len(names), timeout=5)
    first_call = set()

    def fake(dev, action, *a, **k):
        # Each group's first action waits for all three: only passes if they run at once
        if dev.player_name not in first_call:
            first_call.add(dev.player_name)
            barrier.wait()
        return (0, "x", "")

    fake_run.side_effect = fake
    rows = call(build_server(ServerConfig()), "now_playing")
    assert [r["speaker"] for r in rows] == names


def test_now_playing_one_speaker_looks_up_once(fake_run, monkeypatch):
    lookups = []
    device = SimpleNamespace(player_name="Kitchen", ip_address="192.168.0.10")
    monkeypatch.setattr(
        mcp_runner,
        "get_soco_object",
        lambda *a, **k: lookups.append(a) or (device, ""),
    )
    call(build_server(ServerConfig()), "now_playing", {"speaker": "Kitchen"})
    assert len(lookups) == 1


def test_now_playing_one_speaker(fake_run):
    r = call(build_server(ServerConfig()), "now_playing", {"speaker": "Kitchen"})
    assert r["speaker"] == "Kitchen" and r["volume"] == "done"


def test_list_favourites_uses_first_speaker_and_errors_without_one(
    fake_run, monkeypatch
):
    s = build_server(ServerConfig())
    monkeypatch.setattr(mcp_everyday, "get_all_speakers", lambda use_scan=False: [])
    res = call_raw(s, "list_favourites")
    assert res.is_error and "No speakers found" in res.content[0].text
    monkeypatch.setattr(
        mcp_everyday,
        "get_all_speakers",
        lambda use_scan=False: [SimpleNamespace(player_name="Kitchen")],
    )
    call(s, "list_favourites", {"kind": "radio"})
    assert fake_run.call_args.args[1] == "favourite_radio_stations"
    call(s, "search_library", {"query": "abba", "kind": "albums"})
    assert fake_run.call_args.args[1:] == ("search_albums", "abba")


def test_household_wide_tools_can_name_a_speaker(fake_run, monkeypatch):
    # E.g., if there's more than one Sonos system
    def no_discovery(use_scan=False):
        raise AssertionError("not needed")

    monkeypatch.setattr(mcp_everyday, "get_all_speakers", no_discovery)
    s = build_server(ServerConfig())
    call(s, "list_favourites", {"speaker": "Gym"})
    assert fake_run.call_args.args[1:] == ("list_favs",)
    call(s, "search_library", {"query": "abba", "speaker": "Gym"})
    assert fake_run.call_args.args[1:] == ("search_library", "abba")


def test_play_favourite_by_name_or_number(fake_run):
    s = build_server(ServerConfig())
    call(s, "play_favourite", {"speaker": "Gym", "name": "Radio 4"})
    assert fake_run.call_args.args[1:] == ("play_fav", "Radio 4")
    call(s, "play_favourite", {"speaker": "Gym", "name": "4"})
    assert fake_run.call_args.args[1:] == ("play_favourite_number", "4")


def test_stop_background_ignores_a_finished_command(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [])
    proc = FakeProc(101)
    popen.side_effect = [proc]
    s = build_server(ServerConfig(), ops)
    call(s, "run_background", {"speaker": "Kitchen", "action": "wait_stop"})
    proc.returncode = 0
    assert call(s, "stop_background", {"speaker": "Kitchen"}) == {"stopped": 0}
    kill.assert_not_called()


def test_play_from_library_no_matches_queues_nothing(fake_run):
    fake_run.return_value = (0, "", "")
    res = call_raw(
        build_server(ServerConfig()),
        "play_from_library",
        {"speaker": "Kitchen", "query": "Zzzz"},
    )
    assert res.is_error and "No matches for 'Zzzz'" in res.content[0].text
    assert actions(fake_run) == ["search_tracks"]


def test_play_from_library_holds_lock_across_search_and_queue(fake_run):
    held = []

    def fake(dev, action, *a, **k):
        held.append((action, mcp_everyday._SEARCH_LOCK.locked()))
        return (0, "5", "")

    fake_run.side_effect = fake
    call(
        build_server(ServerConfig()),
        "play_from_library",
        {"speaker": "Kitchen", "query": "x"},
    )
    assert ("search_tracks", True) in held
    assert ("queue_search_result_number", True) in held
    assert not mcp_everyday._SEARCH_LOCK.locked()


def test_search_library_holds_lock(fake_run, monkeypatch):
    monkeypatch.setattr(
        mcp_everyday,
        "get_all_speakers",
        lambda use_scan=False: [SimpleNamespace(player_name="Kitchen")],
    )
    states = []
    fake_run.side_effect = lambda *a, **k: (
        states.append(mcp_everyday._SEARCH_LOCK.locked()) or (0, "x", "")
    )
    call(build_server(ServerConfig()), "search_library", {"query": "x"})
    assert states == [True]


def test_set_volume_change_is_bounded(fake_run):
    s = build_server(ServerConfig())
    assert call_raw(s, "set_volume", {"speaker": "K", "change": 101}).is_error
    assert call_raw(s, "set_volume", {"speaker": "K", "change": -101}).is_error
    assert not call_raw(s, "set_volume", {"speaker": "K", "change": -100}).is_error


# Final review fixes


def test_run_background_refuses_separator_in_args(monkeypatch, fake_run):
    # ':' in args would make the sonos CLI run a second (destructive) command
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101])
    for allow in (False, True):
        res = call_raw(
            build_server(ServerConfig(allow_destructive=allow), ops),
            "run_background",
            {
                "speaker": "Kitchen",
                "action": "wait_stop",
                "args": [":", "Kitchen", "clear_queue"],
            },
        )
        assert res.is_error and "run_sequence" in res.content[0].text
    popen.assert_not_called()


def test_run_background_checks_whole_command_line(monkeypatch, fake_run):
    ops, popen, kill = _background_setup(monkeypatch, fake_run, [101])
    seen = []

    def fake_check(tokens, allow_destructive):
        seen.append((list(tokens), allow_destructive))

    monkeypatch.setattr("soco_cli.mcp_safety.check_command_line", fake_check)
    call(
        build_server(ServerConfig(), ops),
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["10s"]},
    )
    assert seen == [(["192.168.0.10", "wait_stopped_for", "10s"], False)]


def test_run_background_holds_lock_while_starting(monkeypatch, fake_run):
    ops = ActiveAsyncOps()
    held = []

    def popen(*a, **k):
        held.append(mcp_runner.BACKGROUND_LOCK.locked())
        return FakeProc(101)

    monkeypatch.setattr(mcp_runner.subprocess, "Popen", popen)
    call(
        build_server(ServerConfig(), ops),
        "run_background",
        {"speaker": "Kitchen", "action": "wait_stopped_for", "args": ["10s"]},
    )
    assert held == [True]
    assert not mcp_runner.BACKGROUND_LOCK.locked()


class FakeSpeakerList(object):
    def __init__(self, speakers):
        self.speakers = speakers
        self.calls = []

    def get_all_speakers(self):
        return list(self.speakers) or None

    def discover(self):
        self.calls.append("discover")
        self.speakers.append(SimpleNamespace(player_name="New"))

    def save(self):
        self.calls.append("save")
        return True


def _speaker(name, visible=True, coordinator=True):
    return SimpleNamespace(
        player_name=name,
        ip_address="10.0.0.1",
        is_visible=visible,
        is_coordinator=coordinator,
        household_id="H",
        group=SimpleNamespace(coordinator=SimpleNamespace(player_name=name)),
        get_speaker_info=lambda: {"model_name": "One"},
    )


@pytest.fixture
def local_list(monkeypatch):
    from soco_cli import api, utils

    fake = FakeSpeakerList([_speaker("Kitchen")])
    monkeypatch.setattr(api, "speaker_list_set", True)
    monkeypatch.setattr(utils, "speaker_list", fake)

    def no_discovery(*a, **k):
        raise AssertionError("discovery/cache must not be used with -l")

    monkeypatch.setattr(mcp_server, "get_all_speakers", no_discovery)
    monkeypatch.setattr(mcp_everyday, "get_all_speakers", no_discovery)
    monkeypatch.setattr(api, "rescan_speakers", no_discovery)
    monkeypatch.setattr(api, "rediscover_speakers", no_discovery)
    return fake


def test_local_list_speakers_and_rediscover(local_list):
    server = build_server(ServerConfig(use_local=True))
    rows = call(server, "list_speakers")
    assert [r["name"] for r in rows] == ["Kitchen"]
    assert call(server, "rediscover_speakers") == {"speakers_found": 2}
    assert local_list.calls == ["discover", "save"]


def test_local_list_speakers_leaves_out_hidden_speakers(local_list):
    local_list.speakers.append(_speaker("Kitchen", visible=False))
    rows = call(build_server(ServerConfig(use_local=True)), "list_speakers")
    assert [r["name"] for r in rows] == ["Kitchen"]


def test_local_everyday_tools_use_local_list(local_list, fake_run):
    server = build_server(ServerConfig(use_local=True))
    call(server, "list_favourites")
    assert fake_run.call_args.args[0].player_name == "Kitchen"
    rows = call(server, "now_playing")
    assert rows[0]["speaker"] == "Kitchen"


def test_local_empty_list_has_no_speakers(local_list):
    local_list.speakers = []
    res = call_raw(build_server(ServerConfig(use_local=True)), "list_favourites")
    assert res.is_error and "No speakers found" in res.content[0].text
    assert call(build_server(ServerConfig(use_local=True)), "list_speakers") == []


def test_setup_local_speakers_uses_subnets_and_marks_list_set(monkeypatch):
    from soco_cli import api, speakers, utils

    created = []

    class FakeSpeakers(object):
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.calls = []
            created.append(self)

        def set_subnets_no_check(self, subnets):
            self.calls.append(("subnets", subnets))

        def load(self):
            self.calls.append("load")
            return False

        def discover(self):
            self.calls.append("discover")

        def save(self):
            self.calls.append("save")

    monkeypatch.setattr(speakers, "Speakers", FakeSpeakers)
    monkeypatch.setattr(api, "speaker_list_set", False)
    monkeypatch.setattr(utils, "speaker_list", None)
    mcp_server._setup_local_speakers(
        ServerConfig(use_local=True, subnets=["192.168.0.0/24"])
    )
    (made,) = created
    assert made.calls == [("subnets", ["192.168.0.0/24"]), "load", "discover", "save"]
    assert utils.local_speaker_list() is made
    assert api.speaker_list_set is True
    # The api module's lazy set-up must keep the subnet-configured list
    api._setup_local_speaker_list()
    assert utils.local_speaker_list() is made and len(created) == 1


def test_first_speaker_prefers_visible_coordinator(fake_run, monkeypatch):
    class Unreachable(object):
        player_name = "Gone"

        @property
        def is_visible(self):
            raise OSError("timeout")

    sub = _speaker("Sub", visible=False)
    member = _speaker("Bath", coordinator=False)
    lounge = _speaker("Lounge")
    devices = {}

    def lookup(name, **k):
        devices[name] = SimpleNamespace(player_name=name, ip_address="1")
        return devices[name], ""

    monkeypatch.setattr(mcp_runner, "get_soco_object", lookup)
    server = build_server(ServerConfig())
    for speakers, expected in (
        ([Unreachable(), sub, member, lounge], "Lounge"),
        ([sub, member], "Bath"),
        ([Unreachable(), sub], "Gone"),
    ):
        monkeypatch.setattr(
            mcp_everyday, "get_all_speakers", lambda use_scan=False, s=speakers: s
        )
        call(server, "list_favourites")
        assert fake_run.call_args.args[0].player_name == expected


def _main_with_fake_server(monkeypatch, argv):
    from soco_cli import utils

    ran = []
    monkeypatch.setattr(utils, "API", False)
    monkeypatch.setattr(
        mcp_server,
        "build_server",
        lambda config, ops: SimpleNamespace(run=lambda *a, **k: ran.append(a)),
    )
    monkeypatch.setattr(mcp_server.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mcp_server.logging, "basicConfig", lambda **k: None)
    mcp_server.main(argv)
    return ran


def test_main_sets_api_mode_before_serving(monkeypatch):
    from soco_cli import utils

    ran = _main_with_fake_server(monkeypatch, [])
    assert ran == [("stdio",)] and utils.API is True


def test_log_level_is_validated(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        mcp_server._parse_args(["--log-level", "bogus"])
    assert e.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert mcp_server._parse_args(["--log-level", "debug"]).log_level == "DEBUG"
    assert mcp_server._parse_args([]).log_level == "WARNING"


def test_sigterm_stops_background_commands_then_exits(monkeypatch):
    import signal

    installed = {}
    monkeypatch.setattr(
        mcp_server.signal, "signal", lambda sig, h: installed.update({sig: h})
    )
    exits = []
    monkeypatch.setattr(mcp_server.os, "_exit", exits.append)
    ops = MagicMock()
    mcp_server._exit_on_signals(ops)
    installed[signal.SIGTERM](signal.SIGTERM, None)
    ops.stop_all_processes.assert_called_once_with()
    assert exits == [128 + signal.SIGTERM]


def test_ctrl_c_stops_background_commands_then_exits_quietly(monkeypatch):
    import signal

    installed = {}
    monkeypatch.setattr(
        mcp_server.signal, "signal", lambda sig, h: installed.update({sig: h})
    )
    exits = []
    monkeypatch.setattr(mcp_server.os, "_exit", exits.append)
    ops = MagicMock()
    mcp_server._exit_on_signals(ops)
    installed[signal.SIGINT](signal.SIGINT, None)
    ops.stop_all_processes.assert_called_once_with()
    assert exits == [128 + signal.SIGINT]


def test_sigterm_exits_even_if_cleanup_fails(monkeypatch):
    import signal

    installed = {}
    monkeypatch.setattr(
        mcp_server.signal, "signal", lambda sig, h: installed.update({sig: h})
    )
    exits = []
    monkeypatch.setattr(mcp_server.os, "_exit", exits.append)
    ops = MagicMock()
    ops.stop_all_processes.side_effect = OSError("boom")
    mcp_server._exit_on_signals(ops)
    with pytest.raises(OSError):
        installed[signal.SIGTERM](signal.SIGTERM, None)
    assert exits == [128 + signal.SIGTERM]


def test_ctrl_c_during_startup_exits_quietly(monkeypatch, capsys):
    # Before the signal handlers are installed (e.g. during speaker discovery
    # with -l --subnets), CTRL-C raises KeyboardInterrupt: exit quietly
    def interrupted(config):
        raise KeyboardInterrupt

    monkeypatch.setattr(mcp_server, "_setup_local_speakers", interrupted)
    with pytest.raises(SystemExit) as e:
        mcp_server.main(["-l", "--subnets", "192.168.0.0/24"])
    assert e.value.code == 130
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err and captured.out == ""


def test_tool_descriptions_have_no_docstring_layout():
    # Multi-line docstrings put the quotes on their own lines: the tool
    # descriptions must not carry the resulting newlines and indentation
    s = build_server(ServerConfig())
    tools = _run(s, lambda c: c.list_tools()).tools
    for t in tools:
        assert t.description and t.description == t.description.strip(), t.name
        assert "\n        " not in t.description, t.name


def test_first_speaker_is_not_looked_up_again_by_name(fake_run, monkeypatch):
    # Another Sonos system can have a speaker with the same name
    def lookup(name, **_):
        raise AssertionError("looked up " + name)

    lounge = _speaker("Lounge")
    monkeypatch.setattr(mcp_runner, "get_soco_object", lookup)
    monkeypatch.setattr(
        mcp_everyday, "get_all_speakers", lambda use_scan=False: [lounge]
    )
    server = build_server(ServerConfig())
    call(server, "list_favourites")
    assert fake_run.call_args.args[0] is lounge
