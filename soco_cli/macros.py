"""Macro handling shared by the HTTP API and MCP servers."""

import pprint
import shlex
from typing import Callable, Optional, Tuple

from soco_cli import action_catalogue
from soco_cli.speakers import speaker_address
from soco_cli.utils import read_text_lines

PREFIX_MACRO = "SoCo-CLI: Macro: "

# The number of arguments that a macro can use: %1 to %12
MAX_ARGUMENTS = 12

# These take the place of a speaker name
NOT_SPEAKERS = [
    "_all_",
    "loop",
    "loop_for",
    "loop_to_start",
    "loop_until",
    "wait",
    "wait_for",
    "wait_until",
]

# The actions with parameters that can be speaker names
SPEAKER_ACTIONS = [
    "add_satellite_speakers",
    "cue_line_in",
    "group",
    "line_in",
    "multi_group",
    "pair",
    "transfer_playback",
]


def quote_if_contains_space(text: str) -> str:
    """Quote if necessary, so that shlex.split() returns the original text."""
    try:
        if shlex.split(text) == [text]:
            return text
    except ValueError:  # E.g., an apostrophe
        pass
    if '"' in text or "\\" in text:
        return shlex.quote(text)
    return '"' + text + '"'


def substitute_variables(
    macro: str, args: Tuple[str, ...], log: Callable[[str], None] = print
) -> str:
    """Substitute positional parameters with supplied variables."""
    parameters_list = ["%{}".format(i) for i in range(1, MAX_ARGUMENTS + 1)]
    supplied_parameters = set(parameters_list[: len(args)])
    parameters = set(parameters_list)
    used_parameters = []
    unsatisfied_parameters = set()
    variables_used = []

    elements = shlex.split(macro)
    sonos_command_line_terms = []
    for element in elements:
        if element in parameters:
            try:
                arg_sub = quote_if_contains_space(args[int(element[1:]) - 1])
                if arg_sub == "_":
                    # If the supplied argument is an underscore, ignore it
                    raise IndexError
                sonos_command_line_terms.append(arg_sub)
                used_parameters.append(element)
                variables_used.append(arg_sub)
            except IndexError:
                # Omit unsatisfied arguments and continue
                unsatisfied_parameters.add(element)
        else:
            sonos_command_line_terms.append(quote_if_contains_space(element))

    used_parameters_set = set(used_parameters)

    # Log parameter usage
    if len(args) > 0:
        log(PREFIX_MACRO + "Parameter variables supplied: {}".format(list(args)))
    if len(used_parameters) > 0:
        log(
            PREFIX_MACRO
            + "Parameter variables used: {} -> {}".format(
                used_parameters, variables_used
            )
        )
    if len(unsatisfied_parameters) > 0:
        log(
            PREFIX_MACRO
            + "Parameter variables ignored or not supplied for: {}".format(
                sorted(list(unsatisfied_parameters))
            )
        )
    if len(supplied_parameters - used_parameters_set) > 0:
        unused_list = sorted(list(supplied_parameters - used_parameters_set))
        unused_variables = []
        for unused in unused_list:
            unused_variables.append(quote_if_contains_space(args[int(unused[1:]) - 1]))
        log(
            PREFIX_MACRO
            + "Parameter variables supplied but ignored or not used: {} -> {}".format(
                sorted(list(supplied_parameters - used_parameters_set)),
                unused_variables,
            )
        )

    # Return the substituted command line
    return " ".join(sonos_command_line_terms)


def substitute_speaker_ips(
    command_line: str,
    use_local: bool = False,
    log: Callable[[str], None] = print,
    get_speaker: Optional[Callable] = None,
) -> str:
    """
    Substitute speaker names for IP addresses, for efficiency.
    Speaker names must be exact. Only substitutes the target speaker of each
    action, and the parameters of actions that take the names of speakers.
    """
    if get_speaker is None:
        from soco_cli.api import get_soco_object

        get_speaker = get_soco_object

    elements = shlex.split(command_line)
    new_macro_list = []
    position = 0  # In the present action sequence
    takes_speakers = False
    for element in elements:
        if element == ":":
            position = 0
            takes_speakers = False
            new_macro_list.append(element)
            continue
        if position == 0 and element.startswith("-"):
            # An option of the 'sonos' command
            new_macro_list.append(quote_if_contains_space(element))
            continue
        is_target = position == 0
        position += 1
        if is_target and element.lower() in NOT_SPEAKERS:
            # Looking for a speaker with this name could search the network
            new_macro_list.append(element)
            continue
        if not is_target and not takes_speakers:
            entry = action_catalogue.lookup(element) if position == 2 else None
            if entry is not None and entry.name.startswith("if_"):
                # The next element is also an action
                position = 1
            elif entry is not None:
                takes_speakers = entry.name in SPEAKER_ACTIONS
            new_macro_list.append(quote_if_contains_space(element))
            continue
        # If the speaker can't be reached, leave the element as it is
        try:
            device, error_msg = get_speaker(element, use_local_speaker_list=use_local)
            name = device.player_name if device is not None else None
        except Exception:
            device, name = None, None
        if device is not None and name == element:
            address = speaker_address(device)
            new_macro_list.append(address)
            log(
                PREFIX_MACRO
                + "Substituting speaker name '{}' by IP address '{}'".format(
                    name, address
                )
            )
        else:
            new_macro_list.append(quote_if_contains_space(element))
    return " ".join(new_macro_list)


def load_macros(
    macros: dict, filename: str, log: Callable[[str], None] = print
) -> bool:
    log(PREFIX_MACRO + "Attempting to (re)load macros from '{}'".format(filename))
    # Create the 'generic' macro
    macros["__"] = "%1 %2 %3 %4 %5 %6 %7 %8 %9 %10 %11 %12"
    try:
        for line in read_text_lines(filename):
            line = line.strip()
            if line == "" or line.startswith("#"):
                continue
            if "=" not in line:
                log(PREFIX_MACRO + "Malformed macro '{}'... ignored".format(line))
            else:
                name, _, value = line.partition("=")
                macros[name.strip()] = value.strip()
        log(PREFIX_MACRO + "Loaded macros:")
        log(pprint.pformat(macros, indent=len(PREFIX_MACRO)))
        return True
    except Exception as e:
        log(PREFIX_MACRO + "Failed to load macro file: {}".format(e))
        return False
