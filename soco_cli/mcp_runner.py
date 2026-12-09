"""Running SoCo-CLI actions and command lines for the MCP server.

Never writes to stdout: with the stdio transport it carries the protocol.
"""

import shlex
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional

from soco_cli import api, utils
from soco_cli.action_processor import get_playlist
from soco_cli.api import get_soco_object, run_command
from soco_cli.async_ops import ActiveAsyncOps
from soco_cli.speakers import speaker_address

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - depends on the environment
    ToolError = RuntimeError  # type: ignore

# Tools run on worker threads: serialise changes to the background processes
# (ActiveAsyncOps has no lock of its own), so that stop-then-start is atomic
BACKGROUND_LOCK = threading.Lock()


def run_action(
    speaker: str, action: str, args: List[str], use_local: bool
) -> Dict[str, Any]:
    """Run one action on one speaker; raise ToolError if it fails."""
    # Both the lookup and the run can raise (e.g. an unreachable speaker)
    try:
        device, error_msg = get_soco_object(speaker, use_local_speaker_list=use_local)
        if device is not None:
            speaker = device.player_name
            exit_code, result, error_msg = run_command(
                device, action, *args, use_local_speaker_list=use_local
            )
        else:
            exit_code, result = 1, ""
    except Exception as e:
        exit_code, result, error_msg = 1, "", "Error: {}".format(e)
    if exit_code != 0:
        raise ToolError(error_msg or "Error: exit code {}".format(exit_code))
    return {
        "speaker": speaker,
        "action": action,
        "args": list(args),
        "exit_code": exit_code,
        "result": result,
        "error_msg": error_msg,
    }


def local_speaker_list() -> Any:
    """Return the local speaker list (as used by '-l'), loading or discovering it if needed."""
    api._setup_local_speaker_list()
    return utils.local_speaker_list()


def local_speakers() -> List[Any]:
    """Return SoCo objects for the speakers in the local speaker list."""
    return local_speaker_list().get_all_speakers() or []


def playlist_exists(speaker: str, name: str, library: bool, use_local: bool) -> bool:
    """Return whether a Sonos (or library) playlist matches 'name', as the queueing actions match it."""
    try:
        device, error_msg = get_soco_object(speaker, use_local_speaker_list=use_local)
        if device is None:
            raise ToolError(error_msg or "Speaker '{}' not found".format(speaker))
        return get_playlist(device, name, library=library) is not None
    except ToolError:
        raise
    except Exception as e:
        raise ToolError("Error: {}".format(e))


def resolve_address(speaker: str, use_local: bool) -> str:
    """Return the IP address of a speaker; raise ToolError if it can't be found."""
    try:
        device, error_msg = get_soco_object(speaker, use_local_speaker_list=use_local)
        if device is None:
            raise ToolError(error_msg or "Speaker '{}' not found".format(speaker))
        return speaker_address(device)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError("Error: {}".format(e))


def sonos_argv(tokens: List[str], use_local: bool) -> List[str]:
    # '--no-env' ignores $SPKR; '--' makes every user token positional, so none
    # can be taken as an option (e.g. --save-aliases)
    return (
        [sys.executable, "-m", "soco_cli", "--no-env"]
        + (["-l"] if use_local else [])
        + ["--"]
        + tokens
    )


def _display(argv: List[str]) -> str:
    return " ".join(shlex.quote(t) for t in argv[argv.index("--") + 1 :])


def run_foreground(argv: List[str], timeout_s: float) -> Dict[str, Any]:
    """Run a command line to completion, with a timeout; raise ToolError on failure."""
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(
            "Timed out after {} s; use background=true for long-running commands".format(
                timeout_s
            )
        )
    except Exception as e:
        raise ToolError("Error: {}".format(e))
    output = (proc.stdout or "") + (proc.stderr or "")
    output = output.strip()
    if proc.returncode != 0:
        raise ToolError(output or "Error: exit code {}".format(proc.returncode))
    return {
        "command": _display(argv),
        "exit_code": proc.returncode,
        "output": output,
        "error_msg": "",
    }


def run_background(
    argv: List[str], key: Optional[str], ops: ActiveAsyncOps
) -> Dict[str, Any]:
    """Start a command line in the background and track its PID."""
    with BACKGROUND_LOCK:
        if key is not None:
            ops.stop_async_process(key)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            raise ToolError("Error: {}".format(e))
        if key is not None:
            ops.add_async_pid(key, proc.pid)
        else:
            ops.add_pid(proc.pid)
    return {"command": _display(argv), "pid": proc.pid}
