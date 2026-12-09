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
        is_coordinator=True,
        household_id="HH1",
        get_speaker_info=lambda: {"model_name": "Sonos One"},
    )
    good.group = SimpleNamespace(coordinator=good)

    def boom():
        raise OSError("unreachable")

    bad = SimpleNamespace(
        player_name="Den", ip_address="10.0.0.2", get_speaker_info=boom
    )
    monkeypatch.setattr(
        mcp_server, "get_all_speakers", lambda use_scan=False: [good, bad]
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
