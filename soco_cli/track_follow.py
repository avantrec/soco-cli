import logging
import time
from datetime import datetime, timezone

from soco import SoCo  # type: ignore

from soco_cli.api import run_command

# The time (in seconds) to wait before trying again, if there's an error
RETRY_INTERVAL = 5

# What's shown in 'compact' mode, in this order
COMPACT_KEYS = [
    "Channel",
    "Radio Show",
    "Artist",
    "Creator(s)",
    "Book Title",
    "Chapter",
    "Album",
    "Podcast",
    "Title",
    "Episode",
    "Release Date",
    "Narrator(s)",
]


def track_follow(
    speaker: SoCo,
    use_local_speaker_list: bool = False,
    break_on_pause: bool = True,
    compact: bool = False,
):
    """
    Print out the 'track' details each time the track changes.

    Args:
        speaker (SoCo): The speaker to follow.
        use_local_speaker_list (bool, optional): Use cached discovery.
        break_on_pause (bool, optional): Whether to return control if the
            speaker enters the paused or stopped playback states.
        compact (bool, optional): Whether to use 'compact' output mode.

    This function operates as if 'outside' the main program logic, because
    it needs to output intermediate results as it executes. Hence, the
    'run_command()' API call is used.
    """

    def timestamp(short=False):
        local_tz = datetime.now(timezone.utc).astimezone().tzinfo
        if not short:
            return datetime.now(tz=local_tz).strftime("%H:%M:%S (%Z) %d-%b-%Y")
        else:
            return datetime.now(tz=local_tz).strftime("%H:%M")

    def retry_later(error_msg):
        """Report an error, unless it follows another one, and wait."""
        nonlocal counter, error_reported
        if not error_reported:
            print(
                "{:5d}: [{}] {}".format(counter, timestamp(short=True), error_msg),
                flush=True,
            )
            counter += 1
            error_reported = True
        time.sleep(RETRY_INTERVAL)

    counter = 1
    error_reported = False
    print(flush=True)
    while True:
        # If stopped, wait for the speaker to start playback
        exit_code, state, error_msg = run_command(
            speaker, "state", use_local_speaker_list=use_local_speaker_list
        )
        if exit_code != 0:
            retry_later(error_msg)
            continue
        if state in [
            "STOPPED",
            "PAUSED_PLAYBACK",
        ]:
            if not compact:
                print(
                    " [{}] Playback is stopped or paused at {}\n".format(
                        speaker.player_name, timestamp()
                    ),
                    flush=True,
                )
            else:
                print(
                    "{:5d}: [{}] Playback is stopped or paused".format(
                        counter, timestamp(short=True)
                    ),
                    flush=True,
                )
                counter += 1
            if break_on_pause:
                logging.info("Playback is paused/stopped; returning")
                break
            logging.info("Playback is paused/stopped; waiting for start")
            exit_code, _, error_msg = run_command(
                speaker, "wait_start", use_local_speaker_list=use_local_speaker_list
            )
            if exit_code != 0:
                retry_later(error_msg)
                continue
            error_reported = False
            logging.info("Speaker has started playback")

        # Print the track info
        exit_code, output, error_msg = run_command(
            speaker, "track", use_local_speaker_list=use_local_speaker_list
        )
        if exit_code == 0:
            line_in = output.startswith("Using Line In")
            # The first line is the playback state
            lines = [] if line_in else output.splitlines()[1:]
            elements = {}
            details = []
            for line in lines:
                key, _, value = line.strip().partition(":")
                if key.upper() != "URI":
                    elements[key] = value.strip()
                    details.append(line)

            if not compact:
                # Prefix speaker name and timestamp
                print(
                    " [{}] Playing at {}:".format(speaker.player_name, timestamp()),
                    flush=True,
                )
                if line_in:
                    output = "   Playing from Line In\n"
                elif details:
                    output = "\n".join(details)
                else:
                    output = "   No track details available"
            else:  # Compact (one line) output
                # Prune fields for audio books
                if "Book Title" in elements:
                    elements.pop("Title", None)
                    elements.pop("Narrator(s)", None)
                if line_in:
                    output = "Playing from Line In"
                else:
                    output = " | ".join(
                        "{}: {}".format(key, elements[key])
                        for key in COMPACT_KEYS
                        if elements.get(key)
                    )
                output = "{:5d}: [{}] {}".format(
                    counter,
                    timestamp(short=True),
                    output or "No track details available",
                )
            print(output, flush=True)
            counter += 1
        else:
            retry_later(error_msg)
            continue

        logging.info("Waiting for end of track")
        exit_code, _, error_msg = run_command(
            speaker, "wait_end_track", use_local_speaker_list=use_local_speaker_list
        )
        if exit_code != 0:
            retry_later(error_msg)
            continue
        error_reported = False
