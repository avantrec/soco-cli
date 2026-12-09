"""MCP (Model Context Protocol) server for SoCo-CLI.

Requires Python 3.10+ and the 'mcp' extra: pip install 'soco-cli[mcp]'.
The module imports cleanly without 'mcp'; main() then prints an install hint.

Never write to stdout in this module: with the stdio transport it carries the
protocol. Log to stderr.
"""

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from soco_cli import __version__, action_catalogue, api
from soco_cli.api import get_all_speakers
from soco_cli.config_dir import get_config_dir

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    MCP_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    MCP_AVAILABLE = False

INSTALL_HINT = "The MCP server requires Python 3.10+ and the 'mcp' extra: pip install 'soco-cli[mcp]'"

# Every read-only tool, across all tool groups. Under --read-only, only tools
# registered with read_only=True are exposed (see _tool()).
READ_ONLY_TOOLS = {
    "list_speakers",
    "rediscover_speakers",
    "list_actions",
    "describe_action",
}

INSTRUCTIONS = """\
SoCo-CLI controls Sonos speakers on the local network.
Speakers are identified by their name (a unique partial name or an IP address also works).
Start with the everyday tools; they cover most requests.
For anything else, use list_actions and describe_action to find an action, then run_action to run it.
Actions that wait or block are run with run_background; multi-step sequences with run_sequence.
"""


@dataclass
class ServerConfig:
    use_local: bool = False
    subnets: Optional[List[str]] = None
    allow_destructive: bool = False
    read_only: bool = False
    macro_file: str = field(
        default_factory=lambda: os.path.join(get_config_dir(), "macros.txt")
    )
    timeout_cap_s: int = 600


def _tool(
    server: "MCPServer", config: ServerConfig, *, read_only: bool, destructive: bool
) -> Callable:
    """Return a decorator that registers a function as a tool on 'server'.

    Sets ToolAnnotations from 'read_only' and 'destructive'. If config.read_only
    is set and the tool isn't read-only, the function is not registered. The
    tool name and description come from the function name and docstring.
    Usage: @_tool(server, config, read_only=True, destructive=False)
    """
    if config.read_only and not read_only:
        return lambda fn: fn
    annotations = ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive)
    return server.tool(annotations=annotations)


def _first_sentence(text: str) -> str:
    idx = text.find(". ")
    return text[: idx + 1] if idx != -1 else text


def _how_to_run(entry: Any) -> str:
    if entry.sequence_only:
        return "run_sequence"
    if entry.blocking:
        return "run_background"
    return "run_action"


def _register_discovery(server: "MCPServer", config: ServerConfig) -> None:
    @_tool(server, config, read_only=True, destructive=False)
    def list_speakers() -> List[Dict[str, Any]]:
        """List the Sonos speakers on the network, with model, group coordinator and household."""
        rows = []
        for speaker in get_all_speakers(use_scan=config.use_local):
            row: Dict[str, Any] = {
                "name": speaker.player_name,
                "ip_address": speaker.ip_address,
            }
            try:
                row["model_name"] = speaker.get_speaker_info()["model_name"]
                row["is_coordinator"] = speaker.is_coordinator
                row["coordinator"] = speaker.group.coordinator.player_name
                row["household_id"] = speaker.household_id
            except Exception as e:
                row = {
                    "name": row["name"],
                    "ip_address": row["ip_address"],
                    "error": str(e) or type(e).__name__,
                }
            rows.append(row)
        return rows

    @_tool(server, config, read_only=True, destructive=False)
    def rediscover_speakers() -> Dict[str, Any]:
        """Refresh the list of speakers (run if speakers were added, renamed or are missing)."""
        try:
            if config.use_local:
                api.rescan_speakers()
            else:
                api.rediscover_speakers()
        except Exception as e:
            raise ToolError("Speaker discovery failed: {}".format(e))
        return {"speakers_found": len(get_all_speakers(use_scan=config.use_local))}

    @_tool(server, config, read_only=True, destructive=False)
    def list_actions(category: Optional[str] = None) -> Dict[str, Any]:
        """List action categories, or the actions in one category (names, aliases, one-line summaries)."""
        if category is None:
            return {
                "categories": [
                    {"name": c, "count": len(action_catalogue.entries(c))}
                    for c in action_catalogue.categories()
                ]
            }
        valid = action_catalogue.categories()
        match = next((c for c in valid if c.lower() == category.strip().lower()), None)
        if match is None:
            raise ToolError(
                "Unknown category '{}'. Valid categories: {}".format(
                    category, "; ".join(valid)
                )
            )
        return {
            "category": match,
            "actions": [
                {
                    "name": e.name,
                    "aliases": list(e.aliases),
                    "summary": _first_sentence(e.description),
                }
                for e in action_catalogue.entries(match)
            ],
        }

    @_tool(server, config, read_only=True, destructive=False)
    def describe_action(action: str) -> Dict[str, Any]:
        """Describe an action (aliases accepted): its category, description, flags, and how to run it."""
        entry = action_catalogue.lookup(action)
        if entry is None:
            raise ToolError(
                "Unknown action '{}'. Use list_actions to see the available actions.".format(
                    action
                )
            )
        result = dict(entry._asdict())
        result["aliases"] = list(entry.aliases)
        result["how_to_run"] = _how_to_run(entry)
        return result


def build_server(config: ServerConfig) -> "MCPServer":
    """Build the MCP server, registering tools as closures over 'config'."""
    server = MCPServer("soco-cli", instructions=INSTRUCTIONS, version=__version__)
    _register_discovery(server, config)
    return server


def _setup_local_speakers(config: ServerConfig) -> None:
    """With -l/--subnets, make the local speaker list use the given subnets (as http_api does)."""
    from soco_cli.speakers import Speakers

    speaker_list = Speakers(network_timeout=1.0)
    speaker_list.set_subnets_no_check(config.subnets)
    if not speaker_list.load():
        speaker_list.discover()
        speaker_list.save()
    api.set_speaker_list(speaker_list)


def _parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sonos-mcp-server", description="MCP server for SoCo-CLI"
    )
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument(
        "--host", default="127.0.0.1", help="HTTP transport: host to bind to"
    )
    parser.add_argument("--port", type=int, default=8001, help="HTTP transport: port")
    parser.add_argument("--path", default="/mcp", help="HTTP transport: URL path")
    parser.add_argument(
        "-l",
        "--use-local-speaker-list",
        action="store_true",
        help="Use the local speaker list",
    )
    parser.add_argument(
        "--subnets",
        help="With '-l': comma-separated networks or IP addresses to search",
    )
    parser.add_argument(
        "--macros",
        default=None,
        help="Macro file (default: macros.txt in the config directory)",
    )
    parser.add_argument(
        "--allow-destructive", action="store_true", help="Allow destructive actions"
    )
    parser.add_argument(
        "--read-only", action="store_true", help="Only expose read-only tools"
    )
    parser.add_argument(
        "--log-level", default="WARNING", help="Logging level (logs go to stderr)"
    )
    parser.add_argument(
        "--version", action="store_true", help="Print the version and exit"
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = _parse_args(argv)
    if args.version:
        print(__version__)
        sys.exit(0)

    if not MCP_AVAILABLE:
        print(INSTALL_HINT, file=sys.stderr)
        sys.exit(1)

    logging.basicConfig(level=args.log_level.upper(), stream=sys.stderr)

    config = ServerConfig(
        use_local=args.use_local_speaker_list,
        subnets=args.subnets.split(",") if args.subnets else None,
        allow_destructive=args.allow_destructive,
        read_only=args.read_only,
    )
    if args.macros:
        config.macro_file = os.path.abspath(args.macros)
    if config.subnets and not config.use_local:
        print("Option '--subnets' ignored; only valid with '-l'", file=sys.stderr)
        config.subnets = None
    if config.use_local and config.subnets:
        _setup_local_speakers(config)

    server = build_server(config)
    if args.transport == "http":
        server.run(
            "streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
        )
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
