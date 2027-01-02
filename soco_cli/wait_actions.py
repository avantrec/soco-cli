"""Process the speaker-independent 'wait' actions."""

import logging
import time
from typing import List

from soco_cli.utils import convert_to_seconds, error_report, seconds_until


def process_wait(sequence: List) -> bool:
    """Wait as requested. Returns False, without waiting, if there's an error."""
    wait_action = sequence[0].lower()
    if wait_action in ["wait", "wait_for"]:
        if len(sequence) != 2:
            error_report(
                "Action 'wait' requires 1 parameter (check spaces around the ':'"
                " separator?)"
            )
            return False
        action = sequence[1].lower()
        try:
            duration = convert_to_seconds(action)
            if duration < 0:
                raise ValueError
        except ValueError:
            error_report(
                "Action 'wait' requires positive number of hours, seconds or minutes +"
                " 'h/m/s', or HH:MM(:SS)"
            )
            return False
        logging.info("Waiting for {}s".format(duration))
        time.sleep(duration)

    # Special case: the 'wait_until' action
    elif wait_action == "wait_until":
        if len(sequence) != 2:
            error_report(
                "'wait_until' requires 1 parameter (check spaces around the ':'"
                " separator?)"
            )
            return False
        try:
            action = sequence[1].lower()
            duration = seconds_until(action)
            logging.info("Waiting for {}s".format(duration))
            time.sleep(duration)
        except ValueError:
            error_report(
                "'wait_until' requires parameter: time in 24hr HH:MM(:SS) format"
            )
            return False
    return True
