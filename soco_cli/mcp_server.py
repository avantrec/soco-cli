"""
MCP (Model Context Protocol) server for SoCo-CLI.

Requires Python 3.10+ and the 'mcp' extra: pip install 'soco-cli[mcp]'.
The module imports cleanly without 'mcp'; main() then prints an install hint.

Never write to stdout in this module: with the stdio transport it carries the
protocol. Log to stderr.
"""

# The mcp imports are guarded (the module must import without them), so pyright
# sees their names as possibly unbound; they're only used when mcp is installed
# pyright: reportPossiblyUnboundVariable=false

import argparse
import atexit
import inspect
import logging
import os
import re
import shlex
import signal
import sys
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from soco_cli import __version__, api
from soco_cli.api import get_all_speakers
from soco_cli.config_dir import get_config_dir

if TYPE_CHECKING:  # pragma: no cover
    from soco_cli.async_ops import ActiveAsyncOps

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    MCP_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    MCP_AVAILABLE = False
except KeyboardInterrupt:  # pragma: no cover - CTRL-C while importing (slow-ish)
    sys.exit(130)

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

INSTALL_HINT = "The MCP server requires Python 3.10+ and the 'mcp' extra: pip install 'soco-cli[mcp]'"

# Every read-only tool, across all tool groups. Under --read-only, only tools
# registered with read_only=True are exposed (see _tool()).
READ_ONLY_TOOLS = {
    "list_speakers",
    "rediscover_speakers",
    "list_actions",
    "describe_action",
    "list_macros",
    "now_playing",
    "list_favourites",
    "search_library",
    "get_queue",
}

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
SoCo-CLI controls Sonos speakers on the local network.
Speakers are identified by their name (a unique partial name or an IP address also works).
Start with the everyday tools; they cover most requests.
For anything else, use list_actions and describe_action to find an action, then run_action to run it.
Actions that wait or block are run with run_background; multi-step sequences with run_sequence.
"""


class ServerConfig(object):
    """Server settings (a plain class: this module must compile on old Pythons)."""

    def __init__(
        self,
        use_local=False,
        subnets=None,
        allow_destructive=False,
        read_only=False,
        macro_file=None,
        timeout_cap_s=600,
    ):
        self.use_local = use_local
        self.subnets = subnets
        self.allow_destructive = allow_destructive
        self.read_only = read_only
        self.macro_file = (
            macro_file
            if macro_file is not None
            else os.path.join(get_config_dir(), "macros.txt")
        )
        self.timeout_cap_s = timeout_cap_s

    def __repr__(self):
        return "ServerConfig({})".format(self.__dict__)


def _tool(
    server: "MCPServer", config: ServerConfig, *, read_only: bool, destructive: bool
) -> Callable:
    """
    Return a decorator that registers a function as a tool on 'server'.

    Sets ToolAnnotations from 'read_only' and 'destructive'. If config.read_only
    is set and the tool isn't read-only, the function is not registered. The
    tool name and description come from the function name and docstring (with
    its indentation and surrounding blank lines removed).
    Usage: @_tool(server, config, read_only=True, destructive=False)
    """
    if config.read_only and not read_only:
        return lambda fn: fn
    annotations = ToolAnnotations(
        read_only_hint=read_only, destructive_hint=destructive
    )

    def register(fn: Callable) -> Callable:
        description = inspect.cleandoc(fn.__doc__) if fn.__doc__ else None
        return server.tool(description=description, annotations=annotations)(fn)

    return register


def _first_sentence(text: str) -> str:
    idx = text.find(". ")
    return text[: idx + 1] if idx != -1 else text


def _how_to_run(entry: Any) -> str:
    if entry.sequence_only:
        return "run_sequence"
    if entry.blocking:
        return "run_background"
    return "run_action"


def _all_speakers(config: ServerConfig) -> List[Any]:
    """
    The speakers on the network: from the local speaker list with '-l',
    otherwise from a network scan, which finds the speakers in every Sonos
    system. The results of the scan are kept.
    """
    from soco_cli import mcp_runner

    if config.use_local:
        return mcp_runner.local_speakers()
    return get_all_speakers(use_scan=True)


def _register_discovery(server: "MCPServer", config: ServerConfig) -> None:
    from soco_cli import action_catalogue, mcp_runner

    @_tool(server, config, read_only=True, destructive=False)
    def list_speakers() -> List[Dict[str, Any]]:
        """List the Sonos speakers on the network, with model, group coordinator and household."""
        rows = []
        for speaker in _all_speakers(config):
            row = {  # type: Dict[str, Any]
                "name": None,
                "ip_address": speaker.ip_address,
            }
            try:
                row["name"] = speaker.player_name
                if not speaker.is_visible:
                    # E.g., the second speaker in a stereo pair
                    continue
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
                # As the HTTP API server does: rediscover and save the local list
                speaker_list = mcp_runner.local_speaker_list()
                speaker_list.discover()
                speaker_list.save()
            else:
                api.rescan_speakers()
        except Exception as e:
            raise ToolError("Speaker discovery failed: {}".format(e))
        return {"speakers_found": len(_all_speakers(config))}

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


def _register_general(
    server: "MCPServer", config: ServerConfig, ops: "Optional[ActiveAsyncOps]" = None
) -> None:
    from soco_cli import action_catalogue, macros, mcp_runner
    from soco_cli.async_ops import ActiveAsyncOps
    from soco_cli.mcp_safety import check_action, check_command_line

    if ops is None:
        ops = ActiveAsyncOps()

    def known_action(action: str) -> Any:
        return action_catalogue.lookup(action)

    @_tool(server, config, read_only=False, destructive=True)
    def run_action(
        speaker: str, action: str, args: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Run one action on one speaker (see describe_action). Not for blocking/sequence-only actions."""
        args = list(args or [])
        entry = known_action(action)
        if speaker.strip().lower() == "_all_" or (entry and entry.sequence_only):
            raise ToolError(
                "'_all_' and sequence-only actions can't be used with run_action; use run_sequence"
            )
        if entry and entry.blocking:
            raise ToolError(
                "'{}' blocks until it completes; use run_background".format(entry.name)
            )
        check_action(action, args, config.allow_destructive)
        return mcp_runner.run_action(speaker, action, args, config.use_local)

    @_tool(server, config, read_only=False, destructive=True)
    def run_background(
        speaker: str, action: str, args: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Start a blocking action (e.g. wait_stopped_for) in the background; replaces an earlier one."""
        args = list(args or [])
        entry = known_action(action)
        if entry is None:
            raise ToolError(
                "Unknown action '{}'. Use list_actions to see the available actions.".format(
                    action
                )
            )
        if entry.sequence_only:
            raise ToolError(
                "'{}' is sequence-only; use run_sequence".format(entry.name)
            )
        if not entry.blocking:
            raise ToolError("'{}' doesn't block; use run_action".format(entry.name))
        if ":" in args:
            raise ToolError(
                "':' (the command separator) isn't allowed in args; use run_sequence"
            )
        address = mcp_runner.resolve_address(speaker, config.use_local)
        tokens = [address, action] + args
        # Check the whole command line, as the sonos CLI will run it
        check_command_line(tokens, config.allow_destructive)
        mcp_runner.check_background_args(entry.name, args)
        argv = mcp_runner.sonos_argv(tokens, config.use_local)
        return mcp_runner.run_background(argv, address, ops)

    @_tool(server, config, read_only=False, destructive=False)
    def stop_background(speaker: Optional[str] = None) -> Dict[str, Any]:
        """Stop the background command for a speaker, or all background commands if no speaker is given."""
        if speaker is None:
            with mcp_runner.BACKGROUND_LOCK:
                return {"stopped": ops.stop_all_processes()}
        address = mcp_runner.resolve_address(speaker, config.use_local)
        with mcp_runner.BACKGROUND_LOCK:
            stopped = ops.stop_async_process(address)
        return {"stopped": 0 if stopped is None else 1}

    def run_tokens(
        tokens: List[str], timeout_s: int, background: bool
    ) -> Dict[str, Any]:
        if not tokens:
            raise ToolError("Empty command line")
        check_command_line(tokens, config.allow_destructive)
        argv = mcp_runner.sonos_argv(tokens, config.use_local)
        if background:
            return mcp_runner.run_background(argv, None, ops)
        return mcp_runner.run_foreground(
            argv, max(1, min(timeout_s, config.timeout_cap_s))
        )

    def split_command_line(command_line: str) -> List[str]:
        try:
            return shlex.split(command_line)
        except ValueError as e:
            raise ToolError("Can't parse command line: {}".format(e))

    @_tool(server, config, read_only=False, destructive=True)
    def run_sequence(
        command_line: str, timeout_s: int = 60, background: bool = False
    ) -> Dict[str, Any]:
        """Run a SoCo-CLI command line, e.g. 'Kitchen volume 20 : wait 5s : Kitchen pause' (':' separates steps)."""
        return run_tokens(split_command_line(command_line), timeout_s, background)

    def load_macro_file() -> Dict[str, str]:
        found = {}  # type: Dict[str, str]
        macros.load_macros(found, config.macro_file, log=logger.info)
        return found

    @_tool(server, config, read_only=True, destructive=False)
    def list_macros() -> List[Dict[str, Any]]:
        """List the macros defined in the macro file (reloaded on each call)."""
        rows = []
        for name, definition in load_macro_file().items():
            if name == "__":
                continue
            numbers = [int(n) for n in re.findall(r"%(\d+)", definition)]
            rows.append({
                "name": name,
                "definition": definition,
                "arg_count": max(numbers, default=0),
            })
        return rows

    @_tool(server, config, read_only=False, destructive=True)
    def run_macro(
        name: str,
        args: Optional[List[str]] = None,
        timeout_s: int = 60,
        background: bool = False,
    ) -> Dict[str, Any]:
        """Run a macro by name with positional arguments (see list_macros)."""
        found = load_macro_file()
        if name not in found:
            raise ToolError(
                "Unknown macro '{}'. Use list_macros to see the available macros.".format(
                    name
                )
            )
        line = macros.substitute_variables(
            found[name], tuple(args or []), log=logger.info
        )
        # Check the expanded command line before any speaker lookups
        check_command_line(split_command_line(line), config.allow_destructive)
        line = macros.substitute_speaker_ips(
            line, use_local=config.use_local, log=logger.info
        )
        return run_tokens(split_command_line(line), timeout_s, background)


def build_server(
    config: ServerConfig, ops: "Optional[ActiveAsyncOps]" = None
) -> "MCPServer":
    """
    Build the MCP server, registering tools as closures over 'config'.

    'ops' tracks background processes; the caller stops them at exit (see main()).
    """
    from soco_cli.mcp_everyday import register_everyday

    server = MCPServer("soco-cli", instructions=INSTRUCTIONS, version=__version__)
    _register_discovery(server, config)
    register_everyday(server, config, _tool)
    _register_general(server, config, ops)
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
    # Stop api._setup_local_speaker_list() replacing this list on first use
    api.speaker_list_set = True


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
        "--log-level",
        default="WARNING",
        type=str.upper,
        choices=LOG_LEVELS,
        help="Logging level (logs go to stderr)",
    )
    parser.add_argument(
        "--version", action="store_true", help="Print the version and exit"
    )
    return parser.parse_args(argv)


def _exit_on_signals(ops):
    """
    On SIGTERM or SIGINT (CTRL-C), stop the background commands, then exit.

    A normal exit isn't enough: with the stdio transport, shutdown would wait
    for the thread that is blocked reading stdin, and KeyboardInterrupt
    produces a traceback from the event loop. So exit immediately and quietly.
    """

    def handler(signum, frame):
        try:
            ops.stop_all_processes()
        finally:
            os._exit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, handler)


def main(argv: Optional[List[str]] = None) -> None:
    # Once the server is running, the signal handlers deal with CTRL-C; this
    # covers startup (e.g. speaker discovery), before they're installed
    try:
        _main(argv)
    except KeyboardInterrupt:
        sys.exit(130)


def _main(argv: Optional[List[str]]) -> None:
    args = _parse_args(argv)
    if args.version:
        print(__version__)
        sys.exit(0)

    if not MCP_AVAILABLE:
        print(INSTALL_HINT, file=sys.stderr)
        sys.exit(1)

    logging.basicConfig(level=args.log_level, stream=sys.stderr)
    # API mode: errors are reported, not handled by exiting the process
    from soco_cli.utils import set_api

    set_api()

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

    from soco_cli.async_ops import ActiveAsyncOps

    ops = ActiveAsyncOps()
    # MCPServer's lifespan is per session on some transports; use atexit instead
    atexit.register(ops.stop_all_processes)
    _exit_on_signals(ops)
    server = build_server(config, ops)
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
