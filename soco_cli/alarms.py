"""Processing module for alarm actions."""

import logging
import time
from copy import copy
from datetime import datetime
from html import unescape
from typing import Dict  # noqa: F401

import soco  # type: ignore
import soco.alarms  # type: ignore
import tabulate  # type: ignore
from soco.alarms import Alarm, Alarms
from soco.core import SoCo
from soco.exceptions import SoCoUPnPException  # type: ignore

from soco_cli.json_output import hms_to_seconds, json_mode, report
from soco_cli.utils import (
    convert_true_false,
    error_report,
    how_to_play_favourite,
    one_parameter,
    parameter_type_error,
    two_parameters,
    zero_parameters,
)

# A change to an alarm is made through the speaker that the alarm belongs to.
# The other speakers receive it a few seconds later. A change made through one
# of them before then can be lost, or can undo the first change, so wait until
# they've received it. (In seconds.)
ALARM_SYNC_TIMEOUT = 10.0
ALARM_POLL_INTERVAL = 0.25

# The version of the alarm list after this program's latest change, for each
# Sonos household
_latest_versions = {}  # type: Dict[str, int]


def _alarm_list_version(speaker):
    """The version number goes up with every change in the Sonos household"""
    version = speaker.alarmClock.ListAlarms()["CurrentAlarmListVersion"]
    return int(version.split(":")[-1])


def _wait_for_version(speaker, version):
    """Wait until a speaker has an alarm list version. Returns False if it doesn't."""
    deadline = time.monotonic() + ALARM_SYNC_TIMEOUT
    while True:
        try:
            if _alarm_list_version(speaker) >= version:
                return True
        except OSError as e:
            logging.info("Unable to read the alarm list version: {}".format(e))
        if time.monotonic() >= deadline:
            return False
        time.sleep(ALARM_POLL_INTERVAL)


def _not_received_message(speaker):
    return (
        "Speaker '{}' hasn't received the latest alarm changes; check the alarms"
        " before making more changes".format(speaker.player_name)
    )


def _catch_up(speaker):
    """Wait until a speaker has received this program's latest alarm change."""
    version = _latest_versions.get(speaker.household_id)
    if version is not None and not _wait_for_version(speaker, version):
        # Don't wait again next time, in case the version numbers were reset
        _latest_versions.pop(speaker.household_id, None)
        raise RuntimeError(_not_received_message(speaker))


def _wait_until_received(changed_by, speakers):
    """
    After an alarm change made through the speaker 'changed_by', wait until the
    other speakers have received it. Reports an error and returns False if not.
    """
    version = _alarm_list_version(changed_by)
    _latest_versions[changed_by.household_id] = version
    for speaker in speakers:
        if speaker != changed_by and not _wait_for_version(speaker, version):
            error_report(_not_received_message(speaker))
            return False
    return True


def _change_alarms(speaker, alarms, change):
    """
    Call 'change' for each of the alarms, one room at a time. It returns False
    if there's an error. Returns True if there were no errors.
    """
    success = True
    alarms = sorted(alarms, key=lambda alarm: (alarm.zone.uid, alarm.alarm_id))
    speakers = [speaker]
    for alarm in alarms:
        if alarm.zone not in speakers:
            speakers.append(alarm.zone)
    for index, alarm in enumerate(alarms):
        zone = alarm.zone
        if not change(alarm):
            success = False
        if index + 1 < len(alarms) and alarms[index + 1].zone == zone:
            continue
        if not _wait_until_received(zone, speakers):
            return False
    return success


def _get_alarms(speaker):
    """
    Return the set of alarms for the speaker's Sonos household.

    Uses a separate SoCo alarm cache per household, so that operating on
    speakers in more than one household within the same process (chained
    commands, interactive mode, the HTTP API server) doesn't return or modify
    another household's alarms. Requires SoCo >= 0.32.4; falls back to the
    shared cache for older SoCo versions.

    The alarms are copies, so that a change that isn't saved doesn't stay in
    SoCo's cache, where a later change to the same alarm would save it.
    """
    _catch_up(speaker)
    try:
        alarms = Alarms(speaker.household_id)
    except TypeError:
        # Older SoCo: Alarms() takes no household ID
        alarms = Alarms()
    # Always read the alarms again: the cache doesn't have changes that were
    # made to the copies
    alarms._last_alarm_list_version = None
    alarms.update(speaker)
    return {copy(alarm) for alarm in alarms}


def _alarm_to_dict(
    alarm_id,
    speaker,
    start_time,
    duration,
    recurrence,
    enabled,
    title,
    play_mode,
    volume,
    include_grouped,
):
    """The JSON output for an alarm, from the fields in the text table."""
    return {
        "id": alarm_id,
        "speaker": speaker,
        "start_time": start_time,
        # 'None' if there's no limit
        "duration": hms_to_seconds(duration + ":00"),
        "recurrence": recurrence,
        "enabled": enabled == "Yes",
        "title": None if title == "Unknown" else title,
        "play_mode": play_mode,
        "volume": volume,
        "include_grouped": include_grouped == "Yes",
    }


@zero_parameters
def list_alarms(speaker, action, args, soco_function, use_local_speaker_list):
    alarms = _get_alarms(speaker)
    if not alarms:
        if json_mode():
            report([])
        return True
    details = []
    for alarm in alarms:
        # Skip this alarm if it's not for the target room
        if action == "alarms_zone":
            if alarm.zone != speaker:
                continue
        didl = alarm.program_metadata
        title_start = didl.find("<dc:title>")
        if title_start >= 0:
            title_start += len("<dc:title>")
            title_end = didl.find("</dc:title>")
            title = unescape(didl[title_start:title_end])  # It's from XML
        elif alarm.program_uri is None:
            title = "Sonos Chime"
        elif alarm.program_uri != "":
            title = alarm.program_uri
        else:
            title = "Unknown"
        time = alarm.start_time.strftime("%H:%M")
        if alarm.duration:
            duration = alarm.duration.strftime("%H:%M")
        else:
            duration = "No Limit"
        details.append([
            alarm.alarm_id,
            alarm.zone.player_name,
            time,
            duration,
            alarm.recurrence,
            convert_true_false(alarm.enabled),
            title,
            alarm.play_mode,
            alarm.volume,
            convert_true_false(alarm.include_linked_zones),
        ])

    # Sort alarms by start time, room. Apply sorts in reverse order.
    details.sort(key=lambda field: field[1])  # Room
    details.sort(key=lambda field: field[2].split(":")[1])  # Minute
    details.sort(key=lambda field: field[2].split(":")[0])  # Hour

    if json_mode():
        report([_alarm_to_dict(*fields) for fields in details])
        return True

    headers = [
        "Alarm ID",
        "Speaker",
        "1: Start Time",
        "2: Duration",
        "3: Recurrence",
        "4: Enabled",
        "5: Title",
        "6: Play Mode",
        "7: Vol.",
        "8: Incl. Grouped",
    ]
    print()
    print(tabulate.tabulate(details, headers, tablefmt="github", numalign="left"))
    print()
    return True


@zero_parameters
def list_alarms_spec(speaker, action, args, soco_function, use_local_speaker_list):
    """List alarms in 'alarm spec' format for easy copy/paste into modify_alarm or add_alarm."""
    alarms = _get_alarms(speaker)
    if not alarms:
        if json_mode():
            report([])
        return True
    # Sort before building rows so quoting doesn't corrupt time-based ordering.
    sorted_alarms = sorted(alarms, key=lambda a: (a.start_time, a.zone.player_name))

    details = []
    warned_comma = False
    for alarm in sorted_alarms:
        if action == "alarms_spec_zone":
            if alarm.zone != speaker:
                continue
        didl = alarm.program_metadata
        title_start = didl.find("<dc:title>")
        if title_start >= 0:
            title_start += len("<dc:title>")
            title_end = didl.find("</dc:title>")
            fav = unescape(didl[title_start:title_end])  # It's from XML
        elif alarm.program_uri is None:
            fav = "chime"
        elif alarm.program_uri != "":
            fav = alarm.program_uri
        else:
            fav = "chime"

        start_time = alarm.start_time.strftime("%H:%M")
        duration = alarm.duration.strftime("%H:%M") if alarm.duration else "_"
        enabled = "on" if alarm.enabled else "off"
        include_linked = "on" if alarm.include_linked_zones else "off"
        spec = "{},{},{},{},{},{},{},{}".format(
            start_time,
            duration,
            alarm.recurrence,
            enabled,
            fav,
            alarm.play_mode,
            alarm.volume,
            include_linked,
        )
        if "," in fav:
            warned_comma = True
        if " " in spec:
            spec = '"{}"'.format(spec)
        details.append([alarm.alarm_id, alarm.zone.player_name, spec])

    if json_mode():
        report([
            {"id": alarm_id, "speaker": name, "spec": spec.strip('"')}
            for alarm_id, name, spec in details
        ])
        return True

    headers = ["Alarm ID", "Speaker", "Alarm Spec"]
    print()
    print(tabulate.tabulate(details, headers, tablefmt="github", numalign="left"))
    if warned_comma:
        print(
            "\nNote: one or more favourite names contain a comma; those specs cannot"
            " be used directly with 'modify_alarm'."
        )
    print()
    return True


@one_parameter
def remove_alarms(speaker, action, args, soco_function, use_local_speaker_list):
    def remove(alarm):
        logging.info("Removing alarm ID '{}'".format(alarm.alarm_id))
        alarm.remove()
        return True

    alarms = _get_alarms(speaker)

    if args[0].lower() == "all":
        return _change_alarms(speaker, alarms, remove)

    alarm_ids_to_delete = set(args[0].split(","))
    logging.info("Attempting to delete alarm ID(s): {}".format(alarm_ids_to_delete))

    alarm_ids = {alarm.alarm_id for alarm in alarms}
    logging.info("Current alarm ID(s): {}".format(alarm_ids))

    success = _change_alarms(
        speaker,
        [alarm for alarm in alarms if alarm.alarm_id in alarm_ids_to_delete],
        remove,
    )

    alarms_invalid = alarm_ids_to_delete.difference(alarm_ids)
    if len(alarms_invalid) != 0:
        error_report("Alarm ID(s) {} not found".format(alarms_invalid))
        return False

    return success


@one_parameter
def add_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    _catch_up(speaker)
    new_alarm = Alarm(zone=speaker)
    if not _modify_alarm_object(speaker, new_alarm, args[0]):
        return False

    try:
        new_alarm.save()
    except SoCoUPnPException as e:
        error_report("Failed to create alarm: {}".format(e))
        return False

    return _wait_until_received(speaker, [])


@two_parameters
def modify_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    success = True
    alarm_ids = args[0].lower().split(",")
    all_alarms = _get_alarms(speaker)
    if alarm_ids[0] == "all":
        alarms = set(all_alarms)
    else:
        alarms = set()
        for alarm_id in alarm_ids:
            for alarm in all_alarms:
                if alarm_id == alarm.alarm_id:
                    alarms.add(alarm)
                    break
            else:
                error_report("Alarm ID '{}' not found".format(alarm_id))
                success = False

    def modify(alarm):
        if not _modify_alarm_object(speaker, alarm, args[1]):
            return False
        try:
            logging.info("Saving alarm '{}'".format(alarm.alarm_id))
            alarm.save()
        except SoCoUPnPException as e:
            error_report("Failed to modify alarm {}: {}".format(alarm.alarm_id, e))
            return False
        return True

    return _change_alarms(speaker, alarms, modify) and success


@one_parameter
def copy_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    """Copy an alarm to the target speaker."""
    return move_or_copy_alarm(speaker, args[0], copy=True)


@one_parameter
def move_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    """Move an alarm to the target speaker."""
    return move_or_copy_alarm(speaker, args[0], copy=False)


def move_or_copy_alarm(speaker, alarm_id, copy=True):
    alarms = _get_alarms(speaker)
    for alarm in alarms:
        if alarm_id == alarm.alarm_id:
            break
    else:
        error_report("Alarm ID '{}' not found".format(alarm_id))
        return False

    if alarm.zone == speaker:
        error_report("Cannot copy/move an alarm to the same speaker")
        return False

    original_speaker = alarm.zone
    alarm.zone = speaker
    if copy is True:
        alarm._alarm_id = None
    try:
        alarm.save()
    except SoCoUPnPException as e:
        error_report("Failed to copy/move alarm: {}".format(e))
        return False

    if copy is True:
        report(alarm.alarm_id, "Alarm ID '{}' created".format(alarm.alarm_id))

    return _wait_until_received(speaker, [original_speaker])


@one_parameter
def enable_alarms(speaker, action, args, soco_function, use_local_speaker_list):
    return set_alarms(speaker, args[0], enabled=True)


@one_parameter
def disable_alarms(speaker, action, args, soco_function, use_local_speaker_list):
    return set_alarms(speaker, args[0], enabled=False)


def set_alarms(speaker, alarm_ids, enabled=True):
    alarms = _get_alarms(speaker)
    alarm_ids = set(alarm_ids.lower().split(","))

    all_alarms = "all" in alarm_ids or "_all_" in alarm_ids
    alarm_ids -= {"all", "_all_"}
    not_found = alarm_ids - {alarm.alarm_id for alarm in alarms}

    def set_enabled(alarm):
        logging.info(
            "Setting alarm id '{}' to enabled = {}".format(alarm.alarm_id, enabled)
        )
        alarm.enabled = enabled
        try:
            alarm.save()
        except SoCoUPnPException as e:
            error_report(
                "Failed to change state of alarm {}: {}".format(alarm.alarm_id, e)
            )
            return False
        return True

    to_change = [
        alarm
        for alarm in alarms
        if (all_alarms or alarm.alarm_id in alarm_ids) and alarm.enabled != enabled
    ]
    success = _change_alarms(speaker, to_change, set_enabled)

    if len(not_found) != 0:
        error_report("Alarm IDs not found: {}".format(not_found))
        success = False

    return success


@one_parameter
def snooze_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    """Snooze an alarm that's currently playing"""

    duration = args[0].lower()

    # HH:MM:SS format
    h_m_s = duration.split(":")
    if len(h_m_s) == 3:
        try:
            if not (
                0 <= int(h_m_s[0]) <= 23
                and 0 <= int(h_m_s[1]) <= 59
                and 0 <= int(h_m_s[2]) <= 59
            ):
                raise ValueError
        except (ValueError, TypeError):
            logging.info("Invalid snooze duration: '{}'".format(args[0]))
            parameter_type_error(
                action,
                "A valid HH:MM:SS duration, or an integer number of minutes",
            )
            return False

    # Simple 'Nm' or 'N' for N minutes of snooze
    else:
        try:
            duration = abs(int(duration.replace("m", "")))
            minutes = str(duration % 60).zfill(2)
            hours = str(int(duration / 60)).zfill(2)
            duration = hours + ":" + minutes + ":00"
        except ValueError:
            logging.info("Invalid snooze duration: '{}'".format(args[0]))
            parameter_type_error(
                action,
                "An integer number of minutes, or HH:MM:SS format",
            )
            return False

    logging.info("Sending snooze command using duration '{}'".format(duration))
    try:
        speaker.avTransport.SnoozeAlarm([("InstanceID", 0), ("Duration", duration)])
    except SoCoUPnPException as error:
        logging.info("Exception: {}".format(error))
        if error.error_code == "701":
            error_report("Can only snooze a playing alarm")
        elif error.error_code == "402":
            error_report("Invalid snooze duration: '{}'".format(duration))
        else:
            error_report("{}".format(error))
        return False

    return True


@two_parameters
def copy_modify_alarm(speaker, action, args, soco_function, use_local_speaker_list):
    alarm_id = args[0]
    alarm_parms = args[1]

    # Find the alarm
    alarms = _get_alarms(speaker)
    for alarm in alarms:
        if alarm_id == alarm.alarm_id:
            break
    else:
        error_report(
            "Alarm ID '{}' not found; use the 'alarms' action to find the integer ID".format(
                alarm_id
            )
        )
        return False

    # Create a new alarm from the existing one
    new_alarm = copy(alarm)
    new_alarm._alarm_id = None
    new_alarm.zone = speaker

    # Apply modifications
    if not _modify_alarm_object(speaker, new_alarm, alarm_parms):
        return False

    # Save the new alarm
    try:
        new_alarm.save()
    except SoCoUPnPException as e:
        error_report(
            "Failed to copy/move alarm; did you remember to modify the start time?: {}".format(
                e
            )
        )
        return False

    return _wait_until_received(speaker, [alarm.zone])


def _modify_alarm_object(speaker: SoCo, alarm: Alarm, parms_string: str) -> bool:
    alarm_parameters = parms_string.split(",")
    if len(alarm_parameters) != 8:
        error_report(
            "8 comma-separated parameters required for alarm modification specification"
        )
        return False

    start_time = alarm_parameters[0]
    if not start_time == "_":
        try:
            alarm.start_time = datetime.strptime(start_time, "%H:%M").time()
        except ValueError:
            error_report("Invalid time format: {}".format(start_time))
            return False

    duration = alarm_parameters[1]
    if not duration == "_":
        try:
            alarm.duration = datetime.strptime(duration, "%H:%M").time()
        except ValueError:
            error_report("Invalid time format: {}".format(duration))
            return False

    recurrence = alarm_parameters[2]
    if not recurrence == "_":
        if not soco.alarms.is_valid_recurrence(recurrence):
            error_report("'{}' is not a valid recurrence string".format(recurrence))
            return False
        alarm.recurrence = recurrence

    enabled = alarm_parameters[3].lower()
    if not enabled == "_":
        if enabled in ["on", "yes"]:
            enabled = True
        elif enabled in ["off", "no"]:
            enabled = False
        else:
            error_report(
                "Alarm must be enabled 'on' or 'off', not '{}'".format(
                    alarm_parameters[3]
                )
            )
            return False
        alarm.enabled = enabled

    fav = alarm_parameters[4]
    if not fav == "_":
        if fav.lower() == "chime":
            alarm.program_uri = None
            # Clear the metadata of any previous favourite
            alarm.program_metadata = ""
        else:
            if not set_program_data(speaker, alarm, fav):
                return False

    play_mode = alarm_parameters[5].upper()
    if not play_mode == "_":
        play_mode_options = [
            "NORMAL",
            "SHUFFLE_NOREPEAT",
            "SHUFFLE",  # Note: this means SHUFFLE and REPEAT
            "REPEAT_ALL",
            "REPEAT_ONE",
            "SHUFFLE_REPEAT_ONE",
        ]
        if play_mode not in play_mode_options:
            error_report(
                "Play mode is '{}', should be one of:\n  {}".format(
                    alarm_parameters[5], play_mode_options
                )
            )
            return False
        alarm.play_mode = play_mode

    volume = alarm_parameters[6]
    if not volume == "_":
        try:
            volume = int(volume)
            if not 0 <= volume <= 100:
                error_report(
                    "Alarm volume must be between 0 and 100, not '{}'".format(
                        alarm_parameters[6]
                    )
                )
                return False
        except ValueError:
            error_report(
                "Alarm volume must be an integer between 0 and 100, not '{}'".format(
                    alarm_parameters[6]
                )
            )
            return False
        alarm.volume = volume

    include_linked = alarm_parameters[7].lower()
    if not include_linked == "_":
        if include_linked in ["on", "yes"]:
            include_linked = True
        elif include_linked in ["off", "no"]:
            include_linked = False
        else:
            error_report(
                "Linked zones must be enabled 'on' or 'off', not '{}'".format(
                    alarm_parameters[7]
                )
            )
            return False
        alarm.include_linked_zones = include_linked

    return True


def set_program_data(speaker: SoCo, alarm: Alarm, fav: str) -> bool:
    """
    Set the program URI and metadata for the alarm, using a selection
    from the list of Sonos Favourites.
    """
    s_favs = speaker.music_library.get_sonos_favorites(complete_result=True)
    for s_fav in s_favs:
        # This will pick the first, case-insensitive partial match
        if fav.lower() in s_fav.title.lower():
            logging.info(
                "Found Sonos Favourite match for '{}' = '{}'".format(fav, s_fav.title)
            )
            if how_to_play_favourite(s_fav) == "shortcut" or not s_fav.resources:
                error_report(
                    "'{}' is a shortcut, so it can't be used for an alarm".format(
                        s_fav.title
                    )
                )
                return False
            alarm.program_metadata = s_fav.resource_meta_data
            # Assume there's only one 'resources' object in the list
            logging.info("Using URI = {}".format(s_fav.resources[0].uri))
            alarm.program_uri = s_fav.resources[0].uri
            return True
    error_report("Favourite '{}' not found".format(fav))
    return False
