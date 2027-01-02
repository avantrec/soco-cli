"""
JSON output, for the '--json' option and its HTTP and Python API equivalents.

Actions call report() instead of print(). Normally this prints the text. In
JSON mode it keeps the data instead, and run_command() turns that into one line
of JSON: {"speaker": ..., "action": ..., "result": ...}.
"""

import json
import sys
import threading
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional

from soco_cli import action_catalogue

# Actions that never end, or that print their progress
REFUSED_ACTIONS = ("track_follow", "tf", "track_follow_compact", "tfc", "update")

# Actions in a command line that have no speaker name, and print nothing
WAIT_ACTIONS = ("wait", "wait_for", "wait_until")
LOOP_ACTIONS = ("loop", "loop_for", "loop_until", "loop_to_start")

# JSON's own line breaks are always escaped, but some programs also end lines
# at these characters
OTHER_LINE_BREAKS = ("\x85", "\u2028", "\u2029")

# JSON mode applies to one command. It's per thread, because the HTTP API
# server runs commands at the same time on different threads.
_state = threading.local()

# Set if 'sonos --json' was used, for messages printed outside of any action
_command_line = False


class Collected:
    """What an action reported in JSON mode."""

    def __init__(self) -> None:
        self.action = None  # type: Optional[str]
        self.result = None  # type: Any
        # Whether an error was reported. Some actions report an error, but don't
        # return False.
        self.failed = False
        # Whether to output the result even if the action failed
        self.keep_on_failure = False


def set_command_line_json(enabled: bool) -> None:
    global _command_line
    _command_line = enabled


def message_stream() -> Any:
    """Where to print messages that normally go to stdout but aren't results."""
    return sys.stderr if _command_line else sys.stdout


@contextmanager
def collecting() -> Iterator[Collected]:
    """Turn on JSON mode for this thread, and collect what's reported."""
    previous = getattr(_state, "collected", None)
    collected = Collected()
    _state.collected = collected
    try:
        yield collected
    finally:
        _state.collected = previous
        if previous is not None and collected.failed:
            previous.failed = True


def json_mode() -> bool:
    return getattr(_state, "collected", None) is not None


def report(data: Any, text: Optional[str] = None) -> None:
    """
    Report the result of an action: 'data' in JSON mode, otherwise 'text',
    which is str(data) if not supplied.
    """
    if json_mode():
        _state.collected.result = data
    else:
        print(data if text is None else text)


def report_despite_failure(data: Any) -> None:
    """
    Report a result, in JSON mode only, that's output even if the action fails.
    """
    if json_mode():
        _state.collected.result = data
        _state.collected.keep_on_failure = True


def set_failed() -> None:
    """Record that an error was reported, so the action has failed."""
    if json_mode():
        _state.collected.failed = True


def set_action(action: str) -> None:
    """Record the action being performed. An 'if_...' action is replaced by its inner one."""
    if json_mode():
        _state.collected.action = action


def full_action_name(action: str) -> str:
    """The name that the README lists first, given any alias."""
    entry = action_catalogue.lookup(action)
    return entry.name if entry else action


def refused_message(action: str) -> str:
    return "Action '{}' can't be used with JSON output".format(action)


def check_sequences(
    sequences: List[List[str]], env_speaker: Optional[str]
) -> Optional[str]:
    """
    Check that every action in a command line can be used with '--json'.
    Returns an error message, or None. If 'env_speaker' is set, the sequences
    don't include speaker names.
    """
    for sequence in sequences:
        if sequence and (
            sequence[0].lower() in WAIT_ACTIONS or sequence[0].lower() in LOOP_ACTIONS
        ):
            continue
        words = sequence if env_speaker else sequence[1:]
        # The action to perform follows any conditions
        while len(words) > 1 and words[0].lower().startswith("if_"):
            words = words[1:]
        if not words:
            return "No action supplied in '{}'".format(" ".join(sequence))
        if words[0].lower() in REFUSED_ACTIONS:
            return refused_message(words[0])
    return None


def to_json_line(speaker: str, action: str, result: Any) -> str:
    data = {}
    data["speaker"] = speaker
    data["action"] = action
    data["result"] = result
    line = json.dumps(data, ensure_ascii=False, default=str)
    for character in OTHER_LINE_BREAKS:
        line = line.replace(character, "\\u{:04x}".format(ord(character)))
    return line


def print_line(line: str) -> None:
    """Print a line of JSON, escaping any characters that stdout can't show."""
    try:
        line.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except UnicodeEncodeError:
        line = json.dumps(json.loads(line))
    print(line, flush=True)


def hms_to_seconds(text: Optional[str]) -> Optional[int]:
    """Convert a Sonos duration, 'H:MM:SS', to seconds. None if it isn't one."""
    try:
        hours, minutes, seconds = [int(part) for part in str(text).split(":")]
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds
