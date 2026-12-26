"""
Safety checks for the MCP server.

Without --allow-destructive, the general tools refuse any action that changes
stored settings (as marked in the action catalogue). Actions are matched by
canonical name or any alias, in any case.
"""

import re
from typing import List

from soco_cli import action_catalogue
from soco_cli.action_catalogue import ActionEntry

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - depends on the environment
    ToolError = RuntimeError  # type: ignore

_NUMBER = re.compile(r"^[-+]?\d+(\.\d+)?$")


def split_segments(tokens: List[str]) -> List[List[str]]:
    """Split a tokenised command line into segments on ':' tokens."""
    segments = [[]]  # type: List[List[str]]
    for token in tokens:
        if token == ":":
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _is_refused(entry: ActionEntry, has_args: bool) -> bool:
    return entry.destructive == "always" or (
        entry.destructive == "with_args" and has_args
    )


def _is_conditional(entry: ActionEntry) -> bool:
    # The 'if_*' actions run their first argument as an action
    # (action_processor: if_stopped_or_playing, if_coordinator, if_queue,
    # if_muted)
    return entry.name.startswith("if_")


def _refused_from(segment: List[str], start: int) -> List[str]:
    """Walk from 'start', following 'if_*' conditionals to the action they run."""
    refused = []  # type: List[str]
    index = start
    while index < len(segment):
        entry = action_catalogue.lookup(segment[index])
        if entry is None:
            break
        if _is_refused(entry, len(segment) > index + 1):
            refused.append(entry.name)
        if not _is_conditional(entry):
            break
        index += 1
    return refused


def refused_actions(tokens: List[str]) -> List[str]:
    """
    Return the canonical names of destructive actions in a command line.

    In each segment the action is at position 0 (no speaker, e.g. 'wait') or 1
    (after the speaker). Both positions are checked, so that a speaker named like
    an action can't hide the real action: the result errs towards refusal. The
    'if_*' conditionals run their first argument as an action, so the scan
    follows chains of them to the action finally run.
    """
    refused = []  # type: List[str]
    for segment in split_segments(tokens):
        for position in (0, 1):
            for name in _refused_from(segment, position):
                if name not in refused:
                    refused.append(name)
    return refused


def _refusal(names: List[str]) -> Exception:
    return ToolError(
        "Refused: '{}' changes stored settings or content. "
        "Start the server with --allow-destructive to permit this.".format(
            "', '".join(names)
        )
    )


def check_action(action: str, args: List[str], allow_destructive: bool) -> None:
    """Raise ToolError if 'action' with 'args' is destructive and not allowed."""
    if allow_destructive:
        return
    names = _refused_from([action] + list(args), 0)
    if names:
        raise _refusal(names)


def check_command_line(tokens: List[str], allow_destructive: bool) -> None:
    """
    Check a tokenised sequence or macro expansion; raise ToolError on refusal.

    Command-line options are never accepted (they could hide an action from the
    scan); this applies even with --allow-destructive.
    """
    for segment in split_segments(tokens):
        if segment[0].startswith("-") and not _NUMBER.match(segment[0]):
            raise ToolError(
                "Command-line options such as '{}' are not allowed here".format(
                    segment[0]
                )
            )
    if allow_destructive:
        return
    names = refused_actions(tokens)
    if names:
        raise _refusal(names)
