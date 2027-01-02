"""
Actions for the line-in, TV autoplay, sound, infrared and music library settings.

These need SoCo v0.34.0 or later. With older versions, setting one of SoCo's
properties would appear to work but do nothing, so each action checks first.
"""

import re
from datetime import datetime
from typing import Any, Optional

from soco.exceptions import SoCoUPnPException  # type: ignore

from soco_cli.json_output import report
from soco_cli.utils import (
    error_report,
    get_speaker,
    one_parameter,
    parameter_type_error,
    zero_one_or_two_parameters,
    zero_or_one_parameter,
    zero_parameters,
)

LINE_IN_FEATURES = ["RCA_LINE_IN", "35MM_LINE_IN", "USB_LINEIN", "INTERNAL_LINEIN"]


def soco_is_supported(speaker: Any, action: str) -> bool:
    # SoCo's 'features' property was added in v0.34.0
    if getattr(speaker, "features", None) is None:
        error_report("Action '{}' requires SoCo v0.34.0 or later".format(action))
        return False
    return True


def _autoplay_source(action: str) -> str:
    """SoCo's name for the input that an action is for."""
    return "TV" if action.lower().startswith("tv_") else "Line"


def _has_input(speaker: Any, action: str) -> bool:
    if not soco_is_supported(speaker, action):
        return False
    if _autoplay_source(action) == "TV":
        if not speaker.is_soundbar:
            error_report("Speaker '{}' has no TV input".format(speaker.player_name))
            return False
        return True
    # A feature is None if the speaker doesn't say whether it has it
    if all(speaker.features[feature] is False for feature in LINE_IN_FEATURES):
        error_report("Speaker '{}' has no line-in".format(speaker.player_name))
        return False
    return True


def _integer(value: str, minimum: int, maximum: int) -> Optional[int]:
    try:
        number = int(value)
    except ValueError:
        return None
    return number if minimum <= number <= maximum else None


@zero_one_or_two_parameters
def line_in_level(speaker, action, args, soco_function, use_local_speaker_list):
    if not _has_input(speaker, action):
        return False
    if len(args) == 0:
        left, right = speaker.line_in_level
        report(
            {"left": left, "right": right},
            str(left) if left == right else "{} {}".format(left, right),
        )
        return True
    levels = [_integer(arg, 0, 12) for arg in args]
    if None in levels:
        parameter_type_error(action, "integer 0 to 12")
        return False
    speaker.line_in_level = (levels[0], levels[-1])
    return True


@zero_or_one_parameter
def line_in_name(speaker, action, args, soco_function, use_local_speaker_list):
    if not _has_input(speaker, action):
        return False
    name, icon = speaker.line_in_attributes
    if len(args) == 0:
        report(name)
        return True
    if args[0].strip() == "":
        error_report("The line-in name cannot be empty")
        return False
    speaker.line_in_attributes = (args[0], icon)
    return True


@zero_or_one_parameter
def autoplay(speaker, action, args, soco_function, use_local_speaker_list):
    """The room that starts playing when a source is connected to the input"""
    if not _has_input(speaker, action):
        return False
    source = _autoplay_source(action)
    if len(args) == 0:
        uid = speaker.get_autoplay_room_uuid(source)
        if not uid:
            report(None, "off")
            return True
        for zone in speaker.all_zones:
            if zone.uid == uid:
                report(zone.player_name)
                return True
        # The room is no longer in the system, or is offline
        report(uid)
        return True
    if args[0].lower() == "off":
        speaker.set_autoplay_room_uuid(source, "")
        return True
    if args[0].lower() == "on":
        speaker.set_autoplay_room_uuid(source, speaker.uid)
        return True
    room = get_speaker(args[0], use_local_speaker_list)
    if not room:
        error_report("Speaker '{}' not found".format(args[0]))
        return False
    if room.uid not in {zone.uid for zone in speaker.all_zones}:
        error_report(
            "Speaker '{}' isn't in the same Sonos system as '{}'".format(
                room.player_name, speaker.player_name
            )
        )
        return False
    speaker.set_autoplay_room_uuid(source, room.uid)
    return True


@zero_or_one_parameter
def autoplay_group(speaker, action, args, soco_function, use_local_speaker_list):
    if not _has_input(speaker, action):
        return False
    source = _autoplay_source(action)
    if len(args) == 0:
        enabled = speaker.get_autoplay_linked_zones(source)
        report(enabled, "on" if enabled else "off")
        return True
    if args[0].lower() not in ["on", "off"]:
        parameter_type_error(action, "on|off")
        return False
    speaker.set_autoplay_linked_zones(source, args[0].lower() == "on")
    return True


@zero_or_one_parameter
def autoplay_volume(speaker, action, args, soco_function, use_local_speaker_list):
    if not _has_input(speaker, action):
        return False
    source = _autoplay_source(action)
    if len(args) == 0:
        if speaker.get_use_autoplay_volume(source):
            report(speaker.get_autoplay_volume(source))
        else:
            report(None, "off")
        return True
    if args[0].lower() == "off":
        speaker.set_use_autoplay_volume(source, False)
        return True
    volume = _integer(args[0], 0, 100)
    if volume is None:
        parameter_type_error(action, "integer 0 to 100, or off")
        return False
    speaker.set_autoplay_volume(source, volume)
    speaker.set_use_autoplay_volume(source, True)
    return True


@zero_parameters
def reset_eq(speaker, action, args, soco_function, use_local_speaker_list):
    if not soco_is_supported(speaker, action):
        return False
    speaker.reset_basic_eq()
    return True


@zero_or_one_parameter
def height_channel_level(speaker, action, args, soco_function, use_local_speaker_list):
    if not soco_is_supported(speaker, action):
        return False
    level = speaker.height_channel_level
    if level is None:
        error_report(
            "Speaker '{}' has no height channel setting".format(speaker.player_name)
        )
        return False
    if len(args) == 0:
        report(level)
        return True
    level = _integer(args[0], -10, 10)
    if level is None:
        parameter_type_error(action, "integer -10 to 10")
        return False
    speaker.height_channel_level = level
    return True


@zero_or_one_parameter
def sub_polarity(speaker, action, args, soco_function, use_local_speaker_list):
    if not soco_is_supported(speaker, action):
        return False
    inverted = speaker.sub_polarity
    if inverted is None:
        error_report("Speaker '{}' has no Sub".format(speaker.player_name))
        return False
    if len(args) == 0:
        report("inverted" if inverted else "normal")
        return True
    if args[0].lower() not in ["normal", "inverted"]:
        parameter_type_error(action, "normal|inverted")
        return False
    if speaker.trueplay:
        error_report("The Sub polarity can't be changed while Trueplay is on")
        return False
    speaker.sub_polarity = args[0].lower() == "inverted"
    return True


@zero_or_one_parameter
def infrared(speaker, action, args, soco_function, use_local_speaker_list):
    """
    The infrared remote control settings of a soundbar. 'soco_function' is the
    name of SoCo's property.
    """
    if not soco_is_supported(speaker, action):
        return False
    if not speaker.has_ht_control:
        error_report(
            "Speaker '{}' has no infrared settings".format(speaker.player_name)
        )
        return False
    enabled = getattr(speaker, soco_function)
    if len(args) == 0:
        if enabled is None:
            report(None, "unavailable")
        else:
            report(enabled, "on" if enabled else "off")
        return True
    if args[0].lower() not in ["on", "off"]:
        parameter_type_error(action, "on|off")
        return False
    if enabled is None:
        # The soundbar would refuse the change
        error_report(
            "Action '{}' is unavailable on speaker '{}'".format(
                action, speaker.player_name
            )
        )
        return False
    setattr(speaker, soco_function, args[0].lower() == "on")
    return True


@zero_parameters
def features(speaker, action, args, soco_function, use_local_speaker_list):
    if not soco_is_supported(speaker, action):
        return False
    names = sorted(name for name, present in speaker.features.items() if present)
    report(names, "\n".join(names))
    return True


@zero_or_one_parameter
def reindex_time(speaker, action, args, soco_function, use_local_speaker_list):
    """The time of the daily update of the music library"""
    if not soco_is_supported(speaker, action):
        return False
    library = speaker.music_library
    if len(args) == 0:
        daily = library.daily_index_refresh_time
        if daily is None:
            report(None, "off")
        else:
            report(daily.strftime("%H:%M"))
        return True
    if args[0].lower() == "off":
        library.daily_index_refresh_time = None
        return True
    try:
        daily = datetime.strptime(args[0], "%H:%M").time()
    except ValueError:
        parameter_type_error(action, "HH:MM, or off")
        return False
    library.daily_index_refresh_time = daily
    return True


@one_parameter
def add_library_share(speaker, action, args, soco_function, use_local_speaker_list):
    if not soco_is_supported(speaker, action):
        return False
    share = args[0]
    if not re.match("//[^/]+/[^/]", share):
        parameter_type_error(action, "a shared folder, as //server/folder")
        return False
    try:
        speaker.music_library.add_library_share(share)
    except (ValueError, SoCoUPnPException) as e:
        error_report("Can't add '{}' to the music library: {}".format(share, e))
        return False
    return True
