"""
Running SoCo-CLI actions and command lines for the MCP server.

Never writes to stdout: with the stdio transport it carries the protocol.
"""

import os
import shlex
import signal
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional

from soco_cli import api, utils
from soco_cli.action_processor import get_playlist
from soco_cli.announce import check_announcement
from soco_cli.api import get_soco_object, run_command
from soco_cli.async_ops import ActiveAsyncOps
from soco_cli.play_local_file import SUPPORTED_TYPES, is_supported_type
from soco_cli.speakers import speaker_address

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - depends on the environment
    ToolError = RuntimeError  # type: ignore

# Tools run on worker threads: serialise changes to the background processes
# (ActiveAsyncOps has no lock of its own), so that stop-then-start is atomic
BACKGROUND_LOCK = threading.Lock()


def run_action(
    speaker: Any, action: str, args: List[str], use_local: bool
) -> Dict[str, Any]:
    """
    Run one action on one speaker; raise ToolError if it fails.

    'speaker' is a speaker name or IP address, or a SoCo object (which skips
    the lookup).
    """
    # Both the lookup and the run can raise (e.g. an unreachable speaker)
    try:
        if isinstance(speaker, str):
            device, error_msg = get_soco_object(
                speaker, use_local_speaker_list=use_local
            )
        else:
            device, error_msg = speaker, ""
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


# How long a command that has timed out can take to clean up, e.g., to restore
# the volumes after an announcement
CLEAN_UP_TIME_S = 10.0


def _interrupt(process: Any) -> None:
    """
    Interrupt a command, as CTRL-C does, so that it can clean up. End it if that
    takes too long.
    """
    try:
        process.send_signal(signal.SIGINT)
    except ValueError:  # Not possible on Windows
        process.terminate()
    try:
        process.communicate(timeout=CLEAN_UP_TIME_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_process(argv: List[str], timeout: float) -> "subprocess.CompletedProcess[str]":
    """
    As subprocess.run(), capturing the output, but a command that times out is
    interrupted instead of being killed.
    """
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    ) as process:
        try:
            output, error = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _interrupt(process)
            raise
        except BaseException:
            process.kill()
            raise
    return subprocess.CompletedProcess(argv, process.returncode, output, error)


def run_foreground(argv: List[str], timeout_s: float) -> Dict[str, Any]:
    """Run a command line to completion, with a timeout; raise ToolError on failure."""
    try:
        proc = run_process(argv, timeout=timeout_s)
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


def _drain(stream: Any, tail: List[str], keep: int = 4096) -> None:
    """Read 'stream' to EOF, keeping about the last 'keep' characters in 'tail'."""
    try:
        for line in stream:
            tail.append(line)
            while len(tail) > 1 and sum(len(t) for t in tail) > keep:
                tail.pop(0)
    except Exception:
        pass


# The blocking actions, by the parameters that they take
_NO_PARAMETERS = ["wait_start", "wait_stop", "wait_stop_not_pause", "wait_end_track"]
_DURATION = ["wait", "wait_stopped_for", "wait_stopped_for_not_pause"]
_ANNOUNCEMENTS = ["announce", "announce_all"]
_FILE_LISTS = ["play_m3u", "play_directory"]


def _find_problem(action: str, args: List[str]) -> Optional[str]:
    takes = "Action '{}' takes ".format(action)
    if action in _NO_PARAMETERS:
        return takes + "no parameters" if args else None

    if action in _DURATION or action == "wait_until":
        if len(args) != 1:
            return takes + "1 parameter"
        try:
            if action == "wait_until":
                utils.seconds_until(args[0])
            elif utils.convert_to_seconds(args[0]) < 0:
                raise ValueError
        except ValueError:
            times = "Time h/m/s or HH:MM:SS"
            if action == "wait_until":
                times = "time in 24hr HH:MM(:SS) format"
            return takes + "parameter(s): " + times

    elif action in _ANNOUNCEMENTS:
        if len(args) not in [1, 2]:
            return takes + "1 or 2 parameter(s)"
        try:
            volume = int(args[1]) if len(args) == 2 else None
        except ValueError:
            return takes + "parameter(s): filename and integer volume (0 to 100)"
        return check_announcement(args[0], volume)

    elif action in _FILE_LISTS:
        if len(args) not in [1, 2]:
            return takes + "1 or 2 parameter(s)"
        if not os.path.exists(args[0]):
            return "'{}' not found".format(args[0])

    elif action == "play_file":
        files = [arg for arg in args if arg != "_end_on_pause_"]
        if not files:
            return takes + "1 or more parameter(s)"
        for file in files:
            if not os.path.exists(file):
                return "File '{}' not found".format(file)
            if not is_supported_type(file):
                return "Unsupported file type; must be one of: {}".format(
                    ", ".join(SUPPORTED_TYPES)
                )
    return None


def check_background_args(action: str, args: List[str]) -> None:
    """
    Raise ToolError if a blocking action, given by its full name, would fail
    because of its parameters. Starting a command stops the speaker's earlier
    one, so this must be known first.
    """
    problem = _find_problem(action, args)
    if problem:
        raise ToolError("Error: " + problem)


# How long to watch a background command for an immediate failure (bad
# arguments, speaker not found) before reporting it as started
BACKGROUND_STARTUP_CHECK_S = 1.0


def run_background(
    argv: List[str], key: Optional[str], ops: ActiveAsyncOps
) -> Dict[str, Any]:
    """
    Start a command line in the background and track its PID.

    A command that fails within BACKGROUND_STARTUP_CHECK_S is reported as a
    ToolError; one that finishes successfully in that time is reported as
    finished.
    """
    with BACKGROUND_LOCK:
        if key is not None:
            ops.stop_async_process(key)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                universal_newlines=True,
            )
        except Exception as e:
            raise ToolError("Error: {}".format(e))
        if key is not None:
            ops.add_async_pid(key, proc.pid, proc)
        else:
            ops.add_pid(proc.pid, proc)

    command = _display(argv)
    # Drain stderr on a daemon thread for the life of the process (keeping only
    # the tail), so the pipe can never fill up and block the command
    tail = []  # type: List[str]
    reader = threading.Thread(target=_drain, args=(proc.stderr, tail), daemon=True)
    reader.start()
    try:
        proc.wait(timeout=BACKGROUND_STARTUP_CHECK_S)
    except subprocess.TimeoutExpired:
        return {"command": command, "pid": proc.pid, "running": True}

    # It has already finished
    reader.join(timeout=1.0)
    error = "".join(tail)
    with BACKGROUND_LOCK:
        if key is not None and ops.get_async_pid(key) == proc.pid:
            ops.remove_async_pid(key)
    if proc.returncode != 0:
        raise ToolError(
            (error or "").strip()
            or "Error: '{}' exited with code {}".format(command, proc.returncode)
        )
    return {"command": command, "pid": proc.pid, "running": False}
