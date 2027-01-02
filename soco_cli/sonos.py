"""The main entry point into the 'sonos' command."""

import argparse
import logging
import pprint
import sys
import time
from os import environ as env
from signal import SIGINT, SIGTERM, signal

from soco_cli import json_output
from soco_cli.action_processor import list_actions
from soco_cli.aliases import AliasManager
from soco_cli.announce import announce_everywhere
from soco_cli.api import get_all_speakers, run_command
from soco_cli.check_for_update import print_update_status
from soco_cli.cmd_parser import CLIParser
from soco_cli.interactive import interactive_loop
from soco_cli.scenes import one_speaker_per_system
from soco_cli.speakers import Speakers
from soco_cli.track_follow import track_follow
from soco_cli.utils import (
    RewindableList,
    allow_any_output,
    check_args,
    configure_common_args,
    configure_logging,
    convert_to_seconds,
    create_speaker_cache,
    docs,
    error_report,
    get_speaker,
    logo,
    require_local_speaker_list,
    seconds_until,
    set_api,
    set_speaker_list,
    sig_handler,
    version,
)

from .wait_actions import process_wait

# Globals
pp = pprint.PrettyPrinter(width=100)


# Speaker name environment variable
ENV_SPKR = "SPKR"

# Local speaker cache environment variable
ENV_LOCAL = "USE_LOCAL_CACHE"

# With '_all_', these are performed once for each Sonos system
SCENE_ACTIONS = ["save_scene", "apply_scene", "list_scenes", "delete_scene"]


def loop_error(message: str) -> SystemExit:
    """
    Report a mistake in a loop action, and return the exception that ends the
    program. It must be raised, because error_report() returns once an action
    has run, and the loop would then never end.
    """
    error_report(message)
    return SystemExit(1)


def print_error(message: object, speaker_name: str = "") -> None:
    """Print an error without ending the program, as error_report() can."""
    prefix = speaker_name + ": " if speaker_name else ""
    print("{}Error: {}".format(prefix, message), file=sys.stderr, flush=True)


def main():
    # Create the argument parser
    parser = argparse.ArgumentParser(
        prog="sonos",
        usage="%(prog)s <options> SPEAKER_NAME_OR_IP ACTION <parameters> < : ...>",
        description="Command line utility for controlling Sonos speakers",
    )
    # A variable number of arguments depending on the action
    parser.add_argument(
        "parameters", nargs="*", help="Sequences of SPEAKER ACTION <parameters> : ..."
    )
    # Optional arguments
    parser.add_argument(
        "--use-local-speaker-list",
        "-l",
        action="store_true",
        default=False,
        help="Use the local speaker list instead of SoCo discovery",
    )
    parser.add_argument(
        "--refresh-local-speaker-list",
        "-r",
        action="store_true",
        default=False,
        help="Refresh the local speaker list",
    )
    parser.add_argument(
        "--actions",
        action="store_true",
        default=False,
        help="Print the list of available actions",
    )
    parser.add_argument(
        "--commands",
        action="store_true",
        default=False,
        help="Print the list of available actions",
    )
    parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        default=False,
        help="Enter interactive mode",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Print the result of each action as a line of JSON",
    )
    parser.add_argument(
        "--no-env",
        action="store_true",
        default=False,
        help="Ignore the 'SPKR' environment variable, if set",
    )
    parser.add_argument(
        "--sk",
        action="store_true",
        default=False,
        help="Enter single keystroke mode in the interactive shell",
    )
    parser.add_argument(
        "--save_aliases",
        "--save-aliases",
        type=str,
        help="Save the current shell aliases to the supplied filename and exit",
    )
    parser.add_argument(
        "--load_aliases",
        "--load-aliases",
        type=str,
        help=(
            "Load shell aliases from the supplied filename and exit (aliases are"
            " merged)"
        ),
    )
    parser.add_argument(
        "--overwrite_aliases",
        "--overwrite-aliases",
        type=str,
        help=(
            "Overwrite current shell aliases with those from the supplied filename and"
            " exit"
        ),
    )
    # The rest of the optional args are common
    configure_common_args(parser)

    # Parse the command line
    args = parser.parse_args()

    allow_any_output()
    configure_logging(args.log)
    use_json = args.json
    json_output.set_command_line_json(use_json)

    signals = [SIGINT, SIGTERM]
    logging.info("Setting up handlers for: {}".format(signals))
    for sig in signals:
        signal(sig, sig_handler)

    if args.version:
        version()
        exit(0)

    if args.docs:
        docs()
        exit(0)

    if args.logo:
        logo()
        exit(0)

    if args.check_for_update:
        print_update_status()
        exit(0)

    if args.actions or args.commands:
        list_actions()
        exit(0)

    if args.save_aliases:
        am = AliasManager()
        am.load_aliases()
        if am.save_aliases_to_file(args.save_aliases):
            print("Saved shell aliases to '{}'".format(args.save_aliases), flush=True)
        else:
            error_report(
                "Failed to save shell aliases to '{}': {}".format(
                    args.save_aliases, am.last_error
                )
            )
            exit(1)
        exit(0)

    if args.load_aliases:
        am = AliasManager()
        am.load_aliases()
        if am.load_aliases_from_file(args.load_aliases):
            print(
                "Loaded and merged shell aliases from '{}'".format(args.load_aliases),
                flush=True,
            )
        else:
            error_report(
                "Failed to load shell aliases from '{}': {}".format(
                    args.load_aliases, am.last_error
                )
            )
            exit(1)
        exit(0)

    if args.overwrite_aliases:
        am = AliasManager()
        if am.load_aliases_from_file(args.overwrite_aliases):
            print(
                "Loaded and saved shell aliases from '{}'".format(
                    args.overwrite_aliases
                ),
                flush=True,
            )
        else:
            error_report(
                "Failed to load shell aliases from '{}': {}".format(
                    args.overwrite_aliases, am.last_error
                )
            )
            exit(1)
        exit(0)

    if len(args.parameters) == 0 and not args.interactive:
        print(
            "No parameters supplied. Use 'sonos --help' for usage information.",
            file=sys.stderr,
            flush=True,
        )
        exit(1)

    message = check_args(args)
    if message:
        error_report(message)
    if use_json and args.interactive:
        error_report("Option '--json' can't be used with the interactive shell")

    use_local_speaker_list = args.use_local_speaker_list
    env_local = env.get(ENV_LOCAL)
    if env_local is not None:
        if env_local.lower() == "true" and not args.no_env:
            logging.info(
                "Env. var. '{}' set to 'TRUE ... using local speaker list".format(
                    ENV_LOCAL
                )
            )
            use_local_speaker_list = True
    if use_local_speaker_list:
        speaker_list = Speakers(
            network_threads=args.network_discovery_threads,
            network_timeout=args.network_discovery_timeout,
            min_netmask=args.min_netmask,
        )
        if args.refresh_local_speaker_list or not speaker_list.load():
            logging.info("Start speaker discovery")
            speaker_list.discover()
            speaker_list.save()
        set_speaker_list(speaker_list)
    else:
        # Create the local speaker cache in the utils module
        create_speaker_cache(
            max_threads=args.network_discovery_threads,
            scan_timeout=args.network_discovery_timeout,
            min_netmask=args.min_netmask,
        )

    # Is $SPKR set in the environment?
    env_speaker = None
    if not args.no_env:
        env_speaker = env.get(ENV_SPKR)
        if env_speaker:
            logging.info("Found 'SPKR' environment variable: '{}'".format(env_speaker))
        else:
            logging.info("No 'SPKR' environment variable set")

    if args.interactive:
        sk = bool(args.sk)
        speaker_name = None
        if len(args.parameters):
            speaker_name = args.parameters[0]
        interactive_loop(
            speaker_name,
            args.log,
            use_local_speaker_list=use_local_speaker_list,
            no_env=args.no_env,
            single_keystroke=sk,
        )
        exit(0)

    cli_parser = CLIParser()
    cli_parser.parse(args.parameters)
    sequences = cli_parser.get_sequences()
    if use_json:
        message = json_output.check_sequences(sequences, env_speaker)
        if message:
            error_report(message)

    cumulative_exit_code = 0

    # Loop through processing command sequences
    logging.info("Found {} action sequence(s): {}".format(len(sequences), sequences))
    rewindable_sequences = RewindableList(sequences)
    loop_iterator = None

    # There is a notional 'loop' action before the first command sequence
    loop_pointer = -1

    loop_start_time = None
    loop_duration = None

    # Keep track of SPKR environment label insertions, to avoid repeats
    # when looping
    env_spkr_inserted = [False for i in range(len(rewindable_sequences))]

    for sequence in rewindable_sequences:
        sequence_pointer = rewindable_sequences.index() - 1
        try:
            if not sequence:
                print_error("Empty command: check the ':' separators")
                cumulative_exit_code += 1
                continue
            speaker_name = sequence[0]

            # Special case: the 'loop_to_start' action
            if speaker_name.lower() == "loop_to_start":
                if len(sequence) != 1:
                    raise loop_error("Action 'loop_to_start' takes no parameters")
                # Reset pointers, rewind and continue
                loop_pointer = -1
                logging.info("Rewind to start of command sequences")
                rewindable_sequences.rewind()
                continue

            # Special case: the 'loop' action
            if speaker_name.lower() == "loop":
                if len(sequence) > 2:
                    raise loop_error(
                        "Action 'loop' takes no parameters, or a number of"
                        " iterations (> 0)"
                    )
                if len(sequence) == 2:
                    if loop_iterator is None:
                        try:
                            loop_iterator = int(sequence[1])
                            if loop_iterator <= 0:
                                raise ValueError
                            logging.info(
                                "Looping for {} iteration(s)".format(loop_iterator)
                            )
                        except ValueError:
                            raise loop_error(
                                "Action 'loop' takes no parameters, or a number of"
                                " iterations (> 0)"
                            )
                    loop_iterator -= 1
                    logging.info("Loop iterator countdown = {}".format(loop_iterator))
                    if loop_iterator <= 0:
                        # Reset variables, stop iteration and continue
                        loop_iterator = None
                        loop_pointer = sequence_pointer
                        continue
                logging.info("Rewinding to command number {}".format(loop_pointer + 2))
                rewindable_sequences.rewind_to(loop_pointer + 1)
                continue

            # Special case: the 'loop_for' action
            if speaker_name.lower() == "loop_for":
                if len(sequence) != 2:
                    raise loop_error(
                        "Action 'loop_for' requires one parameter (check spaces around"
                        " the ':' separator)"
                    )
                if loop_start_time is None:
                    loop_start_time = time.time()
                    try:
                        loop_duration = convert_to_seconds(sequence[1])
                    except ValueError:
                        raise loop_error(
                            "Action 'loop_for' requires one parameter (duration >= 0)"
                        )
                    logging.info(
                        "Starting action 'loop_for' for duration {}s".format(
                            loop_duration
                        )
                    )
                else:
                    if (
                        loop_duration is not None
                        and time.time() - loop_start_time >= loop_duration
                    ):
                        logging.info(
                            "Ending action 'loop_for' after duration {}s".format(
                                loop_duration
                            )
                        )
                        loop_start_time = None
                        loop_pointer = sequence_pointer
                        continue
                logging.info("Rewinding to command number {}".format(loop_pointer + 2))
                rewindable_sequences.rewind_to(loop_pointer + 1)
                continue

            # Special case: the 'loop_until' action
            if speaker_name.lower() == "loop_until":
                if len(sequence) != 2:
                    raise loop_error(
                        "Action 'loop_until' requires one parameter (check spaces"
                        " around the ':' separator)"
                    )
                if loop_start_time is None:
                    loop_start_time = time.time()
                    try:
                        loop_duration = seconds_until(sequence[1])
                    except Exception:
                        raise loop_error(
                            "Action 'loop_until' requires one parameter (stop time)"
                        )
                    logging.info(
                        "Starting action 'loop_until' for duration {}s".format(
                            loop_duration
                        )
                    )
                else:
                    if (
                        loop_duration is not None
                        and time.time() - loop_start_time >= loop_duration
                    ):
                        logging.info(
                            "Ending action 'loop_until' after duration {}s".format(
                                loop_duration
                            )
                        )
                        loop_start_time = None
                        loop_pointer = sequence_pointer
                        continue
                logging.info("Rewinding to command number {}".format(loop_pointer + 2))
                rewindable_sequences.rewind_to(loop_pointer + 1)
                continue

            # Special case: the 'wait' actions
            if speaker_name.lower() in ["wait", "wait_for", "wait_until"]:
                if not process_wait(sequence):
                    # Don't perform the next action without waiting
                    raise SystemExit(1)
                continue

            # Use the speaker name from the environment?
            if env_speaker:
                if env_spkr_inserted[sequence_pointer] is False:
                    logging.info(
                        "Getting speaker name '{}' from the $SPKR environment variable".format(
                            env_speaker
                        )
                    )
                    sequence.insert(0, env_speaker)
                    speaker_name = env_speaker
                    env_spkr_inserted[sequence_pointer] = True

            # General action processing
            if len(sequence) < 2:
                print_error(
                    "At least 2 parameters required in action sequence '{}'; did you"
                    " supply a speaker name?".format(sequence)
                )
                cumulative_exit_code += 1
                continue
            action = sequence[1].lower()
            args = sequence[2:]
            if speaker_name.lower() == "_all_":
                if use_local_speaker_list:
                    speakers = require_local_speaker_list().get_all_speakers() or []
                else:
                    speakers = get_all_speakers(use_scan=True)
                if action in ["announce", "announce_all"]:
                    # Announcements are made on all speakers at the same time.
                    # As in run_command(), errors mustn't end the program.
                    set_api()
                    if use_json:
                        with json_output.collecting() as collected:
                            cumulative_exit_code += announce_everywhere(speakers, args)
                        if collected.keep_on_failure:
                            json_output.print_line(
                                json_output.to_json_line(
                                    "_all_", action, collected.result
                                )
                            )
                    else:
                        cumulative_exit_code += announce_everywhere(speakers, args)
                    continue
                if action in SCENE_ACTIONS:
                    # These act on a whole Sonos system
                    speakers = one_speaker_per_system(speakers)
                if not speakers:
                    print_error("No speakers found")
                    cumulative_exit_code += 1
                logging.info(
                    "Performing action '{}' on all visible speakers".format(action)
                )
                last_line_was_single_line = False
                for speaker in speakers:
                    try:
                        visible = speaker.is_visible
                        name = speaker.player_name
                    except Exception as e:
                        # Carry on with the other speakers
                        print_error(e, speaker.ip_address)
                        cumulative_exit_code += 1
                        continue
                    if visible:
                        logging.info(
                            "Performing action '{}' on speaker '{}'".format(
                                action, name
                            )
                        )
                        exit_code, output_msg, error_msg = run_command(
                            speaker,
                            action,
                            *args,
                            use_local_speaker_list=use_local_speaker_list,
                            json_output=use_json,
                        )
                        if use_json:
                            if output_msg:
                                json_output.print_line(output_msg)
                        elif exit_code == 0:
                            if len(output_msg) != 0:
                                num_lines = len(output_msg.splitlines())
                                if num_lines > 1 and last_line_was_single_line:
                                    print()
                                    last_line_was_single_line = False
                                if num_lines == 1:
                                    last_line_was_single_line = True
                            elif len(error_msg) == 0:
                                output_msg = "OK"
                            if len(output_msg) != 0:
                                print("{}: {}".format(name, output_msg), flush=True)
                        if error_msg:
                            print(
                                "{}: {}".format(name, error_msg),
                                file=sys.stderr,
                                flush=True,
                            )
                        cumulative_exit_code += exit_code
            else:
                speaker = get_speaker(speaker_name, use_local_speaker_list)
                if not speaker:
                    print(
                        "Error: Speaker '{}' not found".format(speaker_name),
                        file=sys.stderr,
                        flush=True,
                    )
                    cumulative_exit_code += 1
                else:
                    # Special case of 'track_follow' action
                    if action in ["track_follow", "tf", "track_follow_compact", "tfc"]:
                        if len(args) > 0:
                            print(
                                "Error: Action '{}' takes no parameters".format(action),
                                file=sys.stderr,
                                flush=True,
                            )
                            cumulative_exit_code += 1
                            continue
                        # Does not return
                        compact = action in ["track_follow_compact", "tfc"]
                        track_follow(
                            speaker,
                            use_local_speaker_list=use_local_speaker_list,
                            break_on_pause=False,
                            compact=compact,
                        )
                    # Standard action processing
                    logging.info(
                        "Invoking 'run_command' with '{} {} ...'".format(
                            speaker, action
                        )
                    )
                    exit_code, output_msg, error_msg = run_command(
                        speaker,
                        action,
                        *args,
                        use_local_speaker_list=use_local_speaker_list,
                        json_output=use_json,
                    )
                    if use_json:
                        if output_msg:
                            json_output.print_line(output_msg)
                        if error_msg:
                            print(error_msg, file=sys.stderr, flush=True)
                    else:
                        if exit_code == 0 and len(output_msg) != 0:
                            print(output_msg, flush=True)
                        if len(error_msg) != 0:
                            print(error_msg, file=sys.stderr, flush=True)
                    cumulative_exit_code += exit_code

        except Exception as e:
            print_error(e)
            cumulative_exit_code += 1

    # Larger exit codes wrap around, so 256 would become 0
    exit(min(cumulative_exit_code, 255))


if __name__ == "__main__":
    # Catch all untrapped exceptions
    try:
        main()
        exit(0)
    except Exception as error:
        error_report(str(error))
        exit(1)
