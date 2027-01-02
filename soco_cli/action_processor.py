"""
The main command processing module.

This module requires refactoring, improvements to its argument handling,
and needs to be converted to a Class.
"""

import copy
import logging
import pprint
import re
import sys
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from os import get_terminal_size
from random import randint
from xml.sax.saxutils import escape

import soco  # type: ignore
from soco.data_structures import DidlResource, didl_class_to_soco_class  # type: ignore
from soco.data_structures_entry import from_didl_string  # type: ignore
from soco.exceptions import NotSupportedException, SoCoUPnPException  # type: ignore
from soco.plugins.sharelink import ShareLinkPlugin  # type: ignore
from xmltodict import parse  # type: ignore

from soco_cli import alarms, json_output, scenes, speaker_settings
from soco_cli.announce import announce_file, announce_to_system, parse_announcement
from soco_cli.json_output import collecting, hms_to_seconds, json_mode, report
from soco_cli.play_local_file import get_uri_title_and_mime_type, play_local_file
from soco_cli.play_local_file_lists import play_directory_files, play_m3u_file
from soco_cli.speaker_info import (
    collect_speakers,
    print_speaker_table,
    speaker_to_dict,
)
from soco_cli.speakers import speaker_address
from soco_cli.utils import (
    convert_to_seconds,
    create_list_of_items_from_range,
    error_report,
    event_unsubscribe,
    find_by_name,
    find_unique_by_name,
    forget_event_sub,
    get_right_hand_speaker,
    get_speaker,
    how_to_play_favourite,
    one_or_more_parameters,
    one_or_two_parameters,
    one_parameter,
    parameter_number_error,
    parameter_type_error,
    playback_state,
    pretty_print_values,
    queue_is_empty,
    read_queue_insertion_position,
    read_search,
    remember_event_sub,
    rename_speaker_in_cache,
    save_queue_insertion_position,
    save_search,
    seconds_until,
    three_parameters,
    two_parameters,
    unsub_remembered_event_sub,
    zero_one_or_two_parameters,
    zero_or_one_parameter,
    zero_parameters,
)
from soco_cli.wait_actions import process_wait

try:
    # pyright reports these as clashing with the fallback classes below
    # isort: off
    from soco.exceptions import (  # type: ignore
        FavoritesAlreadyAddedError,  # pyright: ignore[reportAssignmentType]
        FavoritesFullError,  # pyright: ignore[reportAssignmentType]
    )

    # isort: on
except ImportError:  # SoCo < v0.32.0 (Python < 3.6)

    class FavoritesAlreadyAddedError(Exception):  # type: ignore
        pass

    class FavoritesFullError(Exception):  # type: ignore
        pass


pp = pprint.PrettyPrinter(width=120)
SONOS_MAX_ITEMS = 66000


# Music service details that SoCo v0.34.0 adds to the track info. They're not
# useful in the output of 'track', so they're never shown.
HIDDEN_TRACK_INFO_FIELDS = ("account_serial", "service_id")


def filter_track_info(track_info, excluded_fields):
    """Return a capitalised-key dict of track_info entries, excluding specified fields."""
    return {
        item.capitalize(): track_info[item]
        for item in sorted(track_info)
        if item not in excluded_fields and item not in HIDDEN_TRACK_INFO_FIELDS
    }


def _get_track_position_timedelta(speaker):
    """Return the current track position as a timedelta, or None if there isn't one."""
    current_position = speaker.get_current_track_info()["position"]
    logging.info("Current playback position is '{}'".format(current_position))
    try:
        h, m, s = [int(x) for x in current_position.split(":")]
    except ValueError:  # 'NOT_IMPLEMENTED', e.g., for a radio stream
        return None
    return timedelta(hours=h, minutes=m, seconds=s)


def _get_time_increment(action, time_str):
    """Return a whole number of seconds, or None (with an error report) if invalid."""
    try:
        increment = int(convert_to_seconds(time_str))
    except ValueError:
        parameter_type_error(action, "a valid time format")
        return None
    if increment < 0:
        parameter_type_error(action, "a positive time increment")
        return None
    return increment


def get_playlist(speaker, name, library=False):
    """Returns the playlist object with 'name' otherwise None."""
    if library:
        playlists = speaker.music_library.get_playlists(complete_result=True)
    else:
        playlists = speaker.get_sonos_playlists(complete_result=True)
    return find_by_name(playlists, name)


def find_playlist_to_modify(speaker, name):
    """
    Find a single Sonos playlist by name, for actions that modify playlists.
    Unlike get_playlist(), a fuzzy name match must be unique.
    Returns a (playlist, error_message) tuple.
    """
    playlists = speaker.get_sonos_playlists(complete_result=True)
    return find_unique_by_name(playlists, name, "playlist")


def print_list_header(prefix, name):
    spacer = "  "
    title = "{} {}".format(prefix, name)
    underline = "=" * len(title)
    print(spacer + title)
    print(spacer + underline)


def queue_is_source(speaker):
    """
    Whether the speaker is playing from its queue, or will when it starts. If
    it isn't (e.g., for a radio station), it gives its queue position as 1.
    """
    uri = speaker.get_current_media_info()["uri"] or ""
    return bool(uri.startswith("x-rincon-queue:"))


def get_current_queue_position(speaker, tracks=None):
    """
    Find the current queue position and whether a speaker is playing
    from the queue.

    'is_playing' will be reported correctly in most, but not all, cases.
    """
    qp = 0
    is_playing = False
    track_title = None

    try:
        track_info = speaker.get_current_track_info()
        qp = int(track_info["playlist_position"])
        track_title = track_info["title"]
    except Exception:
        qp = 0

    try:
        cts = speaker.get_current_transport_info()["current_transport_state"]
        if cts == "PLAYING":
            if tracks is not None:
                try:
                    if tracks[qp - 1].title == track_title:
                        is_playing = True
                    else:
                        is_playing = False
                        qp = 1
                except (IndexError, AttributeError):
                    is_playing = False
                    qp = 1
            else:
                is_playing = True
        else:
            is_playing = False
    except Exception:
        is_playing = False

    return qp, is_playing


def print_tracks(
    tracks, speaker=None, single_track=False, track_number=None, queue=None
):
    """
    Print a list of tracks. If 'speaker' is supplied, mark its current track.
    That needs the whole queue, in 'queue', if 'tracks' is only part of it.
    """
    qp = None
    is_playing = None
    if speaker:
        qp, is_playing = get_current_queue_position(
            speaker, tracks if queue is None else queue
        )
    if single_track and track_number is not None:
        item_number = track_number
    else:
        item_number = 1

    for track in tracks:
        # Assemble available track data
        info_items = OrderedDict()
        # Skip an artist or album that is unset or empty
        artist = getattr(track, "creator", None)
        if artist:
            info_items["Artist"] = artist
        album = getattr(track, "album", None)
        if album:
            info_items["Album"] = album
        try:
            info_items["Title"] = track.title
        except AttributeError:
            pass
        try:
            if track.item_class == "object.item.audioItem.podcast":
                info_items["Podcast Episode"] = info_items.pop("Title")
        except (AttributeError, KeyError):
            pass

        # Assemble the info string to be printed
        info_string = ""
        first = True
        for item, info in info_items.items():
            if first:
                first = False
            else:
                info_string += " | "
            info_string += "{}: {}".format(item, info)

        # Print the information; show position and play state if available
        prefix = "    "
        if qp == item_number:
            if is_playing:
                prefix = " *> "
            else:
                prefix = " *  "
        print("{}{:3d}: {}".format(prefix, item_number, info_string))

        item_number += 1

    return True


def _item_type(item):
    item_class = getattr(item, "item_class", None) or ""
    if "audioItem.podcast" in item_class:
        return "podcast"
    if "audioItem.audioBook" in item_class:
        return "audiobook"
    return "track"


def track_to_dict(item, position):
    """The JSON output for a track in a list."""
    resources = getattr(item, "resources", None)
    return {
        "position": position,
        "type": _item_type(item),
        "title": getattr(item, "title", None) or None,
        "artist": getattr(item, "creator", None) or None,
        "album": getattr(item, "album", None) or None,
        "uri": (resources[0].uri or None) if resources else None,
    }


def album_to_dict(item, position):
    """The JSON output for an album in a list."""
    return {
        "position": position,
        "title": getattr(item, "title", None) or None,
        "artist": getattr(item, "creator", None) or None,
    }


def artist_to_dict(item, position):
    """The JSON output for an artist in a list."""
    return {"position": position, "name": item.title}


def to_dicts(items, item_to_dict):
    return [item_to_dict(item, index) for index, item in enumerate(items, start=1)]


def report_list(prefix, name, items, item_to_dict, print_items):
    """Report a list of items, with a header made from 'prefix' and 'name' in the text."""
    if json_mode():
        report(to_dicts(items, item_to_dict))
        return
    print()
    print_list_header(prefix, name)
    print_items(items)
    print()


def print_albums(albums, omit_first=False):
    item_number = 1
    for album in albums:
        artist = getattr(album, "creator", None) or ""
        try:
            title = album.title
        except AttributeError:
            title = ""
        if item_number == 1 and omit_first:
            omit_first = False
        else:
            print("{:7d}: Album: {} | Artist: {}".format(item_number, title, artist))
            item_number += 1
    return True


def print_artists(artists):
    item_number = 1
    for artist in artists:
        artist_name = artist.title
        print("{:7d}: {}".format(item_number, artist_name))
        item_number += 1
    return True


# Action processing functions
@zero_or_one_parameter
def on_off_action(speaker, action, args, soco_function, use_local_speaker_list):
    """Method to deal with actions that have 'on|off semantics"""
    if action == "group_mute":
        speaker = speaker.group
        soco_function = "mute"
    np = len(args)
    if np == 0:
        state = bool(getattr(speaker, soco_function))
        report(state, "on" if state else "off")
    elif np == 1:
        arg = args[0].lower()
        if arg == "on":
            setattr(speaker, soco_function, True)
        elif arg == "off":
            setattr(speaker, soco_function, False)
        else:
            parameter_type_error(action, "on|off")
            return False
    return True


@zero_parameters
def true_false_action(speaker, action, args, soco_function, use_local_speaker_list):
    """Method to deal with status actions that have 'true|false semantics"""
    state = bool(getattr(speaker, soco_function))
    report(state, "yes" if state else "no")
    return True


@zero_parameters
def no_args_no_output(speaker, action, args, soco_function, use_local_speaker_list):
    getattr(speaker, soco_function)()
    return True


@zero_parameters
def no_args_one_output(speaker, action, args, soco_function, use_local_speaker_list):
    result = getattr(speaker, soco_function)
    if callable(result):
        report(getattr(speaker, soco_function)())
    else:
        report(result)
    return True


@zero_or_one_parameter
def list_queue(speaker, action, args, soco_function, use_local_speaker_list):
    queue = speaker.get_queue(max_items=SONOS_MAX_ITEMS)
    if len(queue) == 0:
        # No text output if the queue is empty
        if json_mode():
            report([])
        return True
    track_number = None
    tracks = queue
    if len(args) == 1:
        try:
            track_number = int(args[0])
            if not 0 < track_number <= len(queue):
                error_report(
                    "Track number {} is out of queue range".format(track_number)
                )
                return False
            tracks = [queue[track_number - 1]]
        except ValueError:
            parameter_type_error(action, "integer")
            return False
    if json_mode():
        current, _ = get_current_queue_position(speaker, queue)
        results = []
        for position, item in enumerate(tracks, start=track_number or 1):
            result = track_to_dict(item, position)
            result["current"] = position == current
            results.append(result)
        report(results)
        return True
    print()
    if len(args) == 1:
        print_tracks(
            tracks, speaker, single_track=True, track_number=track_number, queue=queue
        )
    else:
        print_tracks(tracks, speaker)
    print()
    return True


@zero_parameters
def list_numbered_things(speaker, action, args, soco_function, use_local_speaker_list):
    if soco_function in [
        "get_favorite_radio_stations",
        "get_playlists",
        # "get_tracks",
    ]:
        things = getattr(speaker.music_library, soco_function)(complete_result=True)
    else:
        things = getattr(speaker, soco_function)(complete_result=True)
    things_list = [thing.title for thing in things]
    things_list.sort()
    _print_numbered_list(enumerate(things_list, start=1))
    return True


def _print_numbered_list(numbered_titles):
    if json_mode():
        report(
            [{"position": number, "title": title} for number, title in numbered_titles]
        )
        return
    print()
    for number, title in numbered_titles:
        print("{:5d}: {}".format(number, title))
    print()


FAVOURITE_TYPES = [
    "stations",
    "playlists",
    "albums",
    "tracks",
    "audiobooks",
    "shows",
    "shortcuts",
    "misc",
]


@zero_or_one_parameter
def list_favourites(speaker, action, args, soco_function, use_local_speaker_list):
    favourites = speaker.music_library.get_sonos_favorites(complete_result=True)
    # The order must be the same as for the 'play_favourite_number' action
    numbered = list(enumerate(sorted(favourites, key=lambda f: f.title), start=1))
    if len(args) == 1:
        favourite_type = args[0].lower()
        if favourite_type not in FAVOURITE_TYPES:
            parameter_type_error(action, "one of: " + ", ".join(FAVOURITE_TYPES))
            return False
        try:
            wanted = speaker.music_library.get_sonos_favorites(
                complete_result=True, category=favourite_type
            )
        except TypeError:
            error_report("Listing favourites by type requires SoCo v0.34.0 or later")
            return False
        wanted_ids = {f.item_id for f in wanted}
        numbered = [(n, f) for n, f in numbered if f.item_id in wanted_ids]
    _print_numbered_list([(n, f.title) for n, f in numbered])
    return True


@zero_or_one_parameter
def volume_actions(speaker, action, args, soco_function, use_local_speaker_list):
    if soco_function == "group_volume":
        logging.info("Using speaker group instead of speaker")
        speaker = speaker.group

    np = len(args)
    if np == 0:
        report(speaker.volume)
        return True
    if np == 1:
        try:
            vol = int(args[0])
            if not (0 <= vol <= 100):
                raise ValueError
        except ValueError:
            parameter_type_error(action, "integer 0 to 100")
            return False
        if soco_function == "ramp_to_volume":
            logging.info("Ramping to volume {}".format(vol))
            report(speaker.ramp_to_volume(vol))
        else:
            logging.info("Setting volume to {}".format(vol))
            speaker.volume = vol
        return True


@one_parameter
def relative_volume(speaker, action, args, soco_function, use_local_speaker_list):
    if soco_function == "group_relative_volume":
        logging.info("Using speaker group instead of speaker")
        speaker = speaker.group
    try:
        vol = int(args[0])
        if not -100 <= vol <= 100:
            raise ValueError
    except ValueError:
        parameter_type_error(action, "integer from -100 to 100")
        return False

    logging.info("Adjusting relative volume by {}".format(vol))
    speaker.set_relative_volume(vol)
    return True


@zero_parameters
def print_info(speaker, action, args, soco_function, use_local_speaker_list):
    output = getattr(speaker, soco_function)()
    for item in sorted(output):
        if item not in ["metadata", "uri", "album_art"]:
            print("  {}: {}".format(item.capitalize(), output[item]))
    return True


def _collect_track_elements(speaker):
    """
    Find out what's playing. Returns the track info, the kind of item ('track',
    'radio', 'podcast' or 'audiobook'), and an ordered dictionary of the
    elements that describe it, named as in the text output of 'track'.
    """

    def title_not_useful(title):
        indicators = ["m3u", "stream", "sonos", "http", "=", "ZPSTR_"]
        for indicator in indicators:
            if indicator in title:
                return True
        return False

    stream = False
    kind = "track"

    track_info = speaker.get_current_track_info()
    logging.info("Current track info:\n{}".format(track_info))

    # Accumulate info elements to be printed
    elements = {"Channel": speaker.get_current_media_info()["channel"]}

    # Stream
    if track_info["duration"] in ["0:00:00", "NOT_IMPLEMENTED"]:
        logging.info("Track is a radio stream")
        stream = True
        kind = "radio"
        elements.update(
            filter_track_info(
                track_info,
                ["metadata", "album_art", "duration", "playlist_position", "uri"],
            )
        )

        try:
            metadata = parse(track_info["metadata"])
            if elements["Artist"] == "":
                logging.info("Attempting to find 'Artist' from metadata")
                try:
                    elements["Artist"] = metadata["DIDL-Lite"]["item"]["dc:creator"]
                except (KeyError, TypeError):
                    logging.info("Unable to find 'Artist'")
            if elements["Title"] == "":
                logging.info("Attempting to find 'Title' from metadata")
                try:
                    elements["Title"] = metadata["DIDL-Lite"]["item"]["dc:title"]
                except (KeyError, TypeError):
                    logging.info("Unable to find 'Title'")
        except Exception:
            pass

        sub = None
        try:
            logging.info("Attempting to find 'Radio Show' using events")
            sub = speaker.avTransport.subscribe()
            remember_event_sub(sub)
            event = sub.events.get(timeout=0.5)
            elements["Radio Show"] = event.variables[
                "current_track_meta_data"
            ].radio_show.rpartition(",")[0]
        except Exception as e:
            logging.info("Unable to find 'Radio Show': {}".format(e))
        finally:
            # Only this action's subscription: others may belong to other threads
            unsub_remembered_event_sub(sub)

    # Podcast, Audio Book, or normal track
    else:
        logging.info("Track has a non-zero duration")
        try:
            metadata = parse(track_info["metadata"])
            logging.info("Track metadata: {}".format(metadata))
        except Exception:
            logging.info("No usable metadata available")
            metadata = None

        # Podcast
        if (
            metadata
            and metadata["DIDL-Lite"]["item"]["upnp:class"]
            == "object.item.audioItem.podcast"
        ):
            logging.info("Track is a podcast")
            kind = "podcast"
            try:
                elements["Podcast"] = metadata["DIDL-Lite"]["item"]["r:podcast"]
                elements["Release Date"] = metadata["DIDL-Lite"]["item"][
                    "r:releaseDate"
                ][:10]
            except (KeyError, TypeError):
                logging.info("Failed to find 'Podcast' and/or 'Release Date'")
            elements.update(
                filter_track_info(
                    track_info, ["metadata", "uri", "album_art", "album", "artist"]
                )
            )
            try:
                elements["Episode"] = elements.pop("Title")
            except KeyError:
                pass

        # Audio book
        elif (
            metadata
            and "object.item.audioItem.audioBook" in metadata["DIDL-Lite"]["item"][
                "upnp:class"
            ]
        ):
            logging.info("Track is an audio book")
            kind = "audiobook"
            try:
                elements["Book Title"] = elements.pop("Channel", "")
                elements["Creator(s)"] = track_info["artist"]
                elements["Narrator(s)"] = metadata["DIDL-Lite"]["item"]["r:narrator"]
                elements["Chapter"] = metadata["DIDL-Lite"]["item"]["dc:title"]
            except (KeyError, TypeError):
                logging.info("Failed to find book details")
            elements.update(
                filter_track_info(
                    track_info,
                    [
                        "metadata",
                        "uri",
                        "album_art",
                        "album",
                        "artist",
                        "title",
                        "playlist_position",
                    ],
                )
            )

        # Regular track
        else:
            logging.info("Track is a normal audio track")
            elements.update(
                filter_track_info(track_info, ["metadata", "uri", "album_art"])
            )
            # If there's no title, look in the metadata
            try:
                if elements["Title"] == "" or title_not_useful(elements["Title"]):
                    metadata = parse(track_info["metadata"])
                    elements["Title"] = metadata["DIDL-Lite"]["item"]["dc:title"]
                    logging.info(
                        "Found title in metadata: {}".format(elements["Title"])
                    )
            except Exception as e:  # E.g., there's no metadata
                logging.info("No title in metadata: {}".format(e))

    # Remove blank and 'None' items
    elements = {
        key: value
        for key, value in elements.items()
        if value != "" and value is not None and value != "NOT_IMPLEMENTED"
    }

    # Deduplicate 'Channel' and 'Title'
    # Remove 'Title' if it looks unuseful
    try:
        if (elements["Channel"] == elements["Title"]) or (
            stream and title_not_useful(elements["Title"])
        ):
            logging.info("Removing Title: '{}'".format(elements["Title"]))
            elements.pop("Title", None)
    except KeyError:
        pass

    # Rename 'Playlist_position' and 'Position'
    try:
        if int(elements["Playlist_position"]) != 0:
            elements["Playlist Position"] = elements["Playlist_position"]
        elements.pop("Playlist_position", None)
    except KeyError:
        pass
    try:
        elements["Elapsed"] = elements["Position"]
        elements.pop("Position", None)
    except KeyError:
        pass

    # Reorder the elements
    element_order = [
        "Channel",
        "Radio Show",
        "Podcast",
        "Artist",
        "Creator(s)",
        "Narrator(s)",
        "Book Title",
        "Chapter",
        "Album",
        "Title",
        "Episode",
        "Release Date",
        "Playlist Position",
        "Duration",
        "Elapsed",
    ]
    ordered_elements = OrderedDict()
    for element in element_order:
        try:
            ordered_elements[element] = elements.pop(element)
        except KeyError:
            pass
    # Add any elements we've missed
    ordered_elements.update(elements)

    return track_info, kind, ordered_elements


def _as_text(value):
    """Convert a value from parsed XML, which can be a list or a dictionary, to text."""
    if isinstance(value, list):
        return ", ".join(text for text in map(_as_text, value) if text) or None
    if isinstance(value, dict):
        return value.get("#text")
    return value


def _track_to_dict(speaker, state):
    """The JSON output for 'track'."""
    result = {
        "state": state,
        "type": None,
        "title": None,
        "artist": None,
        "album": None,
        "channel": None,
        "position": None,
        "duration": None,
        "elapsed": None,
        "uri": None,
        "album_art": None,
    }
    if speaker.is_playing_line_in:
        result["type"] = "line_in"
        return result

    track_info, kind, elements = _collect_track_elements(speaker)
    elements = {name: _as_text(value) for name, value in elements.items()}
    uri = track_info["uri"]
    if not uri:
        # Nothing is loaded
        return result
    result["uri"] = uri
    if kind == "radio":
        if speaker.is_playing_tv:
            result["type"] = "tv"
            return result
        # Some files have no duration either
        if uri.startswith(("http:", "https:", "x-file-cifs:")):
            kind = "track"

    def info(field):
        value = track_info.get(field)
        return None if value in ("", "NOT_IMPLEMENTED") else value

    result.update(
        type=kind,
        title=elements.get("Title")
        or elements.get("Episode")
        or elements.get("Chapter"),
        artist=elements.get("Artist") or info("artist"),
        album=info("album"),
        channel=elements.get("Channel"),
        duration=hms_to_seconds(info("duration")) or None,
        elapsed=hms_to_seconds(info("position")),
        album_art=info("album_art"),
    )
    if kind != "radio" and not result["title"]:
        result["title"] = info("title")
    if kind == "radio":
        result["radio_show"] = elements.get("Radio Show")
    else:
        result["position"] = int(info("playlist_position") or 0) or None
    if kind == "podcast":
        result["podcast"] = elements.get("Podcast")
        result["release_date"] = elements.get("Release Date")
    elif kind == "audiobook":
        result["book"] = elements.get("Book Title")
        result["narrator"] = elements.get("Narrator(s)")
    return result


@zero_parameters
def track(speaker, action, args, soco_function, use_local_speaker_list):
    state = speaker.get_current_transport_info()["current_transport_state"]

    if json_mode():
        report(_track_to_dict(speaker, state))
        return True

    if speaker.is_playing_line_in:
        print("Using Line In (state: {})".format(state))
        return True

    print(" Playback is {}:".format(playback_state(state)))
    _, _, elements = _collect_track_elements(speaker)
    logging.info("Items to be printed: {}".format(elements))
    pretty_print_values(elements, indent=3, spacing=5, sort_by_key=False)
    return True


@zero_or_one_parameter
def playback_mode(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    possible_args = [
        "normal",
        "repeat_all",
        "repeat_one",
        "shuffle",
        "shuffle_norepeat",
        "shuffle_repeat_one",
    ]
    if np == 0:
        report(speaker.play_mode)
    elif np == 1:
        if args[0].lower() in possible_args:
            speaker.play_mode = args[0]
        else:
            parameter_type_error(action, ", ".join(possible_args))
            return False
    return True


@zero_or_one_parameter
def shuffle(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    if np == 0:
        state = speaker.shuffle is True
        report(state, "on" if state else "off")
    elif np == 1:
        if args[0].lower() == "on":
            speaker.shuffle = True
        elif args[0].lower() == "off":
            speaker.shuffle = False
        else:
            error_report("Action '{}' takes parameter 'on' or 'off'".format(action))
            return False
    return True


@zero_or_one_parameter
def repeat(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    if np == 0:
        if speaker.repeat is True:
            report("all")
        elif speaker.repeat is False:
            report("off")
        else:
            report("one")
    elif np == 1:
        if args[0].lower() in ["off", "none"]:
            speaker.repeat = False
        elif args[0].lower() == "one":
            speaker.repeat = "ONE"
        elif args[0].lower() == "all":
            speaker.repeat = True
        else:
            error_report(
                "Action '{}' takes parameter 'off', 'one', or 'all'".format(action)
            )
            return False
    return True


@zero_parameters
def transport_state(speaker, action, args, soco_function, use_local_speaker_list):
    report(speaker.get_current_transport_info()["current_transport_state"])
    return True


def play_favourite_core(speaker, favourite, favourite_number=None):
    """Core of the play_favourite action, but doesn't exit on failure"""

    fs = speaker.music_library.get_sonos_favorites(complete_result=True)

    if favourite_number is not None:
        err_msg = "Favourite number must be integer between 1 and {}".format(len(fs))
        try:
            favourite_number = int(favourite_number)
        except ValueError:
            return False, err_msg
        if not 0 < favourite_number <= len(fs):
            return False, err_msg

        # List must be sorted by title to match the output of 'list_favourites'
        fs.sort(key=lambda x: x.title)
        the_fav = fs[favourite_number - 1]
        logging.info(
            "Favourite number {} is '{}'".format(favourite_number, the_fav.title)
        )

    else:
        the_fav = find_by_name(fs, favourite)

    if the_fav:
        route = how_to_play_favourite(the_fav)
        if route == "shortcut":
            return False, "'{}' is a shortcut, so it can't be played".format(
                the_fav.title
            )

        # Try both ways if the right one isn't known
        errors = []
        if route in ["direct", None]:
            try:
                uri = the_fav.get_uri()
                metadata = the_fav.resource_meta_data
                logging.info(
                    "Trying 'play_uri()': URI={}, Metadata={}".format(uri, metadata)
                )
                speaker.play_uri(uri=uri, meta=metadata)
                return True, ""
            except Exception as e:
                errors.append(str(e))

        if route in ["queue", None]:
            try:
                # Add to the end of the current queue and play
                logging.info("Trying 'add_to_queue()'")
                # (Speakers reject the favourite itself)
                position = speaker.add_to_queue(the_fav.reference, as_next=True)
                speaker.play_from_queue(position - 1, start=True)
                return True, ""
            except Exception as e:
                errors.append(str(e))

        if len(errors) == 1:
            return False, errors[0]
        return False, "1: {} | 2: {}".format(*errors)

    msg = "Favourite '{}' not found".format(favourite)
    return False, msg


@one_parameter
def play_favourite(speaker, action, args, soco_function, use_local_speaker_list):
    result, msg = play_favourite_core(speaker, args[0])
    if not result:
        error_report(msg)
        return False

    return True


@one_parameter
def play_favourite_number(speaker, action, args, soco_function, use_local_speaker_list):
    logging.info("Playing favourite number {}".format(args[0]))
    result, msg = play_favourite_core(speaker, "", args[0])
    if not result:
        error_report(msg)
        return False

    return True


def find_favourite_to_modify(speaker, favourite, favourite_number=None):
    """
    Find a single favourite by name or by number, for actions that modify
    favourites. Unlike 'play_favourite', a fuzzy name match must be unique.
    Returns a (favourite, error_message) tuple.
    """

    fs = speaker.music_library.get_sonos_favorites(complete_result=True)

    if favourite_number is not None:
        err_msg = "Favourite number must be integer between 1 and {}".format(len(fs))
        try:
            favourite_number = int(favourite_number)
        except ValueError:
            return None, err_msg
        if not 0 < favourite_number <= len(fs):
            return None, err_msg
        # List must be sorted by title to match the output of 'list_favourites'
        fs.sort(key=lambda x: x.title)
        return fs[favourite_number - 1], ""

    return find_unique_by_name(fs, favourite, "favourite")


@one_parameter
def remove_favourite(speaker, action, args, soco_function, use_local_speaker_list):
    if action in ["remove_favourite_number", "remove_favorite_number", "rmfn"]:
        the_fav, msg = find_favourite_to_modify(speaker, "", args[0])
    else:
        the_fav, msg = find_favourite_to_modify(speaker, args[0])
    if not the_fav:
        error_report(msg)
        return False
    logging.info("Removing favourite '{}' ({})".format(the_fav.title, the_fav.item_id))
    speaker.favorites.remove(the_fav)
    return True


@two_parameters
def rename_favourite(speaker, action, args, soco_function, use_local_speaker_list):
    if args[1] == "":
        error_report("New favourite name cannot be empty")
        return False
    if action in ["rename_favourite_number", "rename_favorite_number", "rnfn"]:
        the_fav, msg = find_favourite_to_modify(speaker, "", args[0])
    else:
        the_fav, msg = find_favourite_to_modify(speaker, args[0])
    if not the_fav:
        error_report(msg)
        return False
    logging.info("Renaming favourite '{}' to '{}'".format(the_fav.title, args[1]))
    speaker.favorites.rename(the_fav, args[1])
    return True


def add_to_favourites_core(speaker, item, title=None):
    """
    Add a DIDL item to the Sonos favourites. Returns a (success,
    error_message) tuple. Raises FavoritesFullError if the favourites list
    is full.
    """
    try:
        favourite = speaker.favorites.add(item, title=title)
    except FavoritesAlreadyAddedError:
        return False, "'{}' is already a favourite".format(item.title)
    except (TypeError, ValueError) as e:
        return False, "Cannot add '{}' as a favourite: {}".format(item.title, e)
    logging.info("Added favourite '{}' ({})".format(favourite.title, favourite.item_id))
    return True, ""


@one_or_two_parameters
def add_search_result_to_favourites(
    speaker, action, args, soco_function, use_local_speaker_list
):
    items = read_search()
    if not items:
        error_report("No saved search")
        return False
    try:
        item_numbers = create_list_of_items_from_range(args[0], len(items))
    except (ValueError, IndexError):
        parameter_type_error(
            action,
            "search result number(s) between 1 and {}".format(len(items)),
        )
        return False
    title = args[1] if len(args) == 2 else None
    if title is not None and len(item_numbers) != 1:
        error_report("A title can only be supplied when adding a single favourite")
        return False
    if title == "":
        error_report("Favourite title cannot be empty")
        return False

    success = True
    for item_number in item_numbers:
        try:
            result, msg = add_to_favourites_core(speaker, items[item_number - 1], title)
        except FavoritesFullError:
            error_report("The Sonos favourites list is full")
            return False
        if not result:
            error_report(msg)
            success = False
    return success


@one_or_two_parameters
def add_playlist_to_favourites(
    speaker, action, args, soco_function, use_local_speaker_list
):
    title = args[1] if len(args) == 2 else None
    if title == "":
        error_report("Favourite title cannot be empty")
        return False
    playlist = get_playlist(speaker, args[0])
    if not playlist:
        error_report("Playlist '{}' not found".format(args[0]))
        return False
    try:
        result, msg = add_to_favourites_core(speaker, playlist, title)
    except FavoritesFullError:
        error_report("The Sonos favourites list is full")
        return False
    if not result:
        error_report(msg)
    return result


# URI schemes for sources that can't be saved as favourites
UNFAVOURITABLE_URI_PREFIXES = ("x-rincon-stream:", "x-sonos-htastream:", "x-rincon:")


def _protocol_info_for_uri(uri):
    """Return a generic UPnP protocolInfo string for a URI."""
    scheme = uri.split(":", 1)[0]
    if scheme in ["http", "https"]:
        return "http-get:*:*:*"
    return "{}:*:*:*".format(scheme)


def _item_with_resource(metadata, uri):
    """
    Create a DIDL item from a metadata string, adding a resource for 'uri'
    if the metadata doesn't include a playable one. Returns None if the
    metadata can't be parsed.
    """
    try:
        item = from_didl_string(metadata)[0]
    except Exception as e:
        logging.info("Failed to parse metadata '{}': {}".format(metadata, e))
        return None
    if not (item.resources and item.resources[0].uri):
        # from_didl_string() caches its results, so don't modify its item
        item = copy.copy(item)
        item.resources = [DidlResource(uri, _protocol_info_for_uri(uri))]
    return item


def get_current_item(speaker):
    """
    Return a DIDL item for what the speaker is playing, suitable for adding
    as a favourite. Returns an (item, error_message) tuple.
    """
    media_info = speaker.avTransport.GetMediaInfo([("InstanceID", 0)])
    current_uri = media_info["CurrentURI"]
    logging.info("Current URI: '{}'".format(current_uri))
    if not current_uri:
        return None, "Nothing is playing"
    if current_uri.startswith(UNFAVOURITABLE_URI_PREFIXES):
        return None, "Line-in and TV audio cannot be added as favourites"
    if current_uri.startswith("x-rincon-queue:"):
        # Playing from the queue: use the current track
        track = speaker.get_current_track_info()
        if not track["uri"]:
            return None, "Nothing is playing"
        metadata, uri = track["metadata"], track["uri"]
    else:
        # Playing a stream or container directly, e.g., a radio station
        metadata, uri = media_info["CurrentURIMetaData"], current_uri
    if not metadata or metadata == "NOT_IMPLEMENTED":
        return None, "No information is available for what's playing"
    item = _item_with_resource(metadata, uri)
    if item is None:
        return None, "Cannot read the information for what's playing"
    return item, ""


@zero_or_one_parameter
def add_current_to_favourites(
    speaker, action, args, soco_function, use_local_speaker_list
):
    title = args[0] if len(args) == 1 else None
    if title == "":
        error_report("Favourite title cannot be empty")
        return False
    item, msg = get_current_item(speaker)
    if item is None:
        error_report(msg)
        return False
    try:
        result, msg = add_to_favourites_core(speaker, item, title)
    except FavoritesFullError:
        error_report("The Sonos favourites list is full")
        return False
    if not result:
        error_report(msg)
    return result


def get_sharelink_item(speaker, sharelink, title):
    """
    Return a DIDL item for a music service sharelink, suitable for adding
    as a favourite. Only containers (albums, playlists, shows) are supported.
    Returns an (item, error_message) tuple.
    """
    container_prefix = "x-rincon-cpcontainer:"
    for service in ShareLinkPlugin(speaker).services:
        if not service.canonical_uri(sharelink):
            continue
        share_type, encoded_uri = service.extract(sharelink)
        magic = service.magic()[share_type]
        if not magic["prefix"].startswith(container_prefix):
            return None, "Sharelinks for a {} cannot be added as favourites".format(
                share_type
            )
        # Use the item id from the prefix that's used when queueing the
        # sharelink, so the favourite's URI matches the one used for the queue
        item_id = magic["prefix"][len(container_prefix) :] + encoded_uri
        sn = service.service_number()
        item = didl_class_to_soco_class(magic["class"])(
            title,
            parent_id="-1",
            item_id=item_id,
            desc="SA_RINCON{0}_X_#Svc{0}-0-Token".format(sn),
        )
        logging.info(
            "Sharelink item: id='{}', class='{}', service={}".format(
                item_id, magic["class"], sn
            )
        )
        return item, ""
    return None, "'{}' is not a supported sharelink".format(sharelink)


@two_parameters
def add_sharelink_to_favourites(
    speaker, action, args, soco_function, use_local_speaker_list
):
    sharelink, title = args
    if title == "":
        error_report("Favourite title cannot be empty")
        return False
    item, msg = get_sharelink_item(speaker, sharelink, title)
    if item is None:
        error_report(msg)
        return False
    try:
        result, msg = add_to_favourites_core(speaker, item)
    except FavoritesFullError:
        error_report("The Sonos favourites list is full")
        return False
    if not result:
        error_report(msg)
    return result


@one_or_two_parameters
def add_favourite_to_queue(
    speaker, action, args, soco_function, use_local_speaker_list
):
    favourite = args[0]
    fs = speaker.music_library.get_sonos_favorites(complete_result=True)
    the_fav = find_by_name(fs, favourite)
    if the_fav:
        if how_to_play_favourite(the_fav) in ["direct", "shortcut"]:
            error_report(
                "'{}' can't be added to the queue: only tracks, albums and playlists can".format(
                    the_fav.title
                )
            )
            return False
        if len(args) == 2:
            position = get_queue_insertion_position(speaker, args[1], action)
        else:
            position = speaker.queue_size + 1
        try:
            # Print the queue position and return
            speaker.add_to_queue(the_fav.reference, position=position)
            save_queue_insertion_position(position)
            report(position)
            return True
        except Exception as e:
            error_report("{}".format(str(e)))
            return False
    error_report("Favourite '{}' not found".format(args[0]))
    return False


@one_parameter
def play_favourite_radio_number(
    speaker, action, args, soco_function, use_local_speaker_list
):
    preset = 0
    limit = 99
    stations = speaker.music_library.get_favorite_radio_stations(preset, limit)

    station_titles = sorted([s.title for s in stations])
    logging.info("Sorted station titles are: {}".format(station_titles))

    try:
        fav_no = int(args[0])
        if not 1 <= fav_no <= len(station_titles):
            raise ValueError
    except ValueError:
        parameter_type_error(
            action, "integer between 1 and {}".format(len(station_titles))
        )
        return False

    logging.info("Playing favourite radio station no. {}".format(fav_no))
    station_title = station_titles[fav_no - 1]
    logging.info("Requested station is '{}'".format(station_title))

    return play_favourite_radio(
        speaker, action, [station_title], soco_function, use_local_speaker_list
    )


@one_parameter
def play_favourite_radio(speaker, action, args, soco_function, use_local_speaker_list):
    favourite = args[0]
    preset = 0
    limit = 99
    fs = speaker.music_library.get_favorite_radio_stations(preset, limit)
    the_fav = find_by_name(fs, favourite)
    if the_fav:
        uri = the_fav.get_uri()
        meta_template = """
        <DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/"
            xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"
            xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/"
            xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">
            <item id="R:0/0/0" parentID="R:0/0" restricted="true">
                <dc:title>{title}</dc:title>
                <upnp:class>object.item.audioItem.audioBroadcast</upnp:class>
                <desc id="cdudn" nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">
                    {service}
                </desc>
            </item>
        </DIDL-Lite>"""
        tunein_service = "SA_RINCON65031_"
        metadata = meta_template.strip().format(
            title=escape(the_fav.title), service=tunein_service
        )
        logging.info("Trying 'play_uri()': URI={}, Metadata={}".format(uri, metadata))
        speaker.play_uri(uri=uri, meta=metadata)
        return True

    error_report("Favourite '{}' not found".format(args[0]))
    return False


@one_or_two_parameters
def play_uri(speaker, action, args, soco_function, use_local_speaker_list):
    uri = args[0]
    title = "" if len(args) == 1 else args[1]
    for radio in [False, True]:
        try:
            speaker.play_uri(uri, title=title, force_radio=radio)
            return True
        except Exception:
            continue

    error_report("Failed to play URI: '{}'".format(uri))
    return False


@zero_or_one_parameter
def sleep_timer(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    if np == 0:
        st = speaker.get_sleep_timer()
        if st is not None:
            time_now = datetime.now()
            remaining_seconds = timedelta(0, st)
            expiry_time = time_now + remaining_seconds
            report(
                st,
                "Sleep timer expires in {} at {}".format(
                    remaining_seconds, expiry_time.strftime("%H:%M")
                ),
            )
        else:
            report(0, "0 (No sleep timer set)")
    elif np == 1:
        if args[0].lower() in ["off", "cancel"]:
            logging.info("Cancelling sleep timer")
            speaker.set_sleep_timer(None)
        else:
            try:
                duration = convert_to_seconds(args[0])
            except ValueError:
                parameter_type_error(
                    action,
                    "number of hours, seconds or minutes + 'h/m/s', or off|cancel",
                )
                return False
            if 0 <= duration <= 86399:
                logging.info("Setting sleep timer to {}s".format(duration))
                speaker.set_sleep_timer(duration)
            else:
                parameter_type_error(action, "maximum duration is 23.999hrs")
                return False
    return True


@one_parameter
def sleep_at(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        duration = seconds_until(args[0])
    except ValueError:
        parameter_type_error(action, "a time in 24hr 'HH:MM' or 'HH:MM:SS' format")
        return False
    if 0 <= duration <= 86399:
        logging.info("Setting sleep timer to {}s".format(duration))
        speaker.set_sleep_timer(duration)
    else:
        parameter_type_error(action, "maximum duration is 23.999hrs")
        return False
    return True


@one_parameter
def group_or_pair(speaker, action, args, soco_function, use_local_speaker_list):
    speaker2 = get_speaker(args[0], use_local_speaker_list)
    if not speaker2:
        error_report("Speaker '{}' not found".format(args[0]))
        return False
    return _group_or_pair(speaker, speaker2, soco_function)


def _group_or_pair(speaker, speaker2, soco_function):
    if speaker == speaker2:
        error_report("Speakers are the same")
        return False
    logging.info(
        "Executing '{}' on speakers '{}', '{}'".format(
            soco_function, speaker.player_name, speaker2.player_name
        )
    )
    getattr(speaker, soco_function)(speaker2)
    return True


@two_parameters
def add_satellite_speakers(
    speaker, action, args, soco_function, use_local_speaker_list
):
    left_rear = get_speaker(args[0], use_local_speaker_list)
    if not left_rear:
        error_report("Speaker '{}' not found".format(args[0]))
        return False
    right_rear = get_speaker(args[1], use_local_speaker_list)
    if not right_rear:
        error_report("Speaker '{}' not found".format(args[1]))
        return False
    getattr(speaker, soco_function)(left_rear, right_rear)
    return True


@one_or_more_parameters
def multi_group(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Group one or more speakers with a coordinator speaker. Note: reverses the usual
    order; the target speaker is the coordinator, not the speaker to be grouped.
    """
    logging.info("Grouping speakers '{}' with '{}'".format(args, speaker.player_name))
    success = True
    for speaker_name in args:
        target_speaker = get_speaker(speaker_name, use_local_speaker_list)
        if not target_speaker:
            error_report("Speaker '{}' not found".format(speaker_name))
            success = False
            continue
        logging.info(
            "Grouping speaker '{}' with coordinator '{}'".format(
                target_speaker.player_name, speaker.player_name
            )
        )
        if not _group_or_pair(target_speaker, speaker, soco_function):
            success = False
    return success


@zero_parameters
def operate_on_all(speaker, action, args, soco_function, use_local_speaker_list):
    zones = speaker.all_zones
    for zone in zones:
        if zone.is_visible:
            try:
                logging.info(
                    "Executing '{}' on speaker '{}'".format(
                        soco_function, zone.player_name
                    )
                )
                getattr(zone, soco_function)()
            except Exception:
                logging.info("Operation failed ... continuing")
                # Ignore errors here; don't want to halt on
                # a failed pause (e.g., if speaker isn't playing)
                continue
    return True


@zero_parameters
def zones(speaker, action, args, soco_function, use_local_speaker_list):
    zones = speaker.all_zones if "all" in action else speaker.visible_zones
    if json_mode():
        # Sorted, as the order can be different every time
        report(sorted(zone.player_name for zone in zones))
        return True
    count = 1
    for zone in zones:
        if 1 < count < len(zones) + 1:
            print(", ", end="")
        print('"{}"'.format(zone.player_name), end="")
        count += 1
    print()
    return True


@zero_or_one_parameter
def play_from_queue(speaker, action, args, soco_function, use_local_speaker_list):
    if queue_is_empty(speaker):
        return False
    np = len(args)
    if np == 0:
        speaker.play_from_queue(0)
        return True
    if args[0] in ["current", "cp", "current_position"]:
        index, _ = get_current_queue_position(speaker)
    elif args[0] in ["last", "lp", "last_position"]:
        index = len(speaker.get_queue(max_items=SONOS_MAX_ITEMS))
    elif args[0] in ["random", "rand", "r"]:
        index = randint(1, len(speaker.get_queue(max_items=SONOS_MAX_ITEMS)))
    elif args[0] in ["last_added", "la"]:
        try:
            index = read_queue_insertion_position()
        except FileNotFoundError:
            error_report("No saved queue position")
            return False
        except Exception as e:
            error_report("Can't read the saved queue position: {}".format(e))
            return False
    else:
        try:
            index = int(args[0])
        except ValueError:
            parameter_type_error(
                action,
                "integer, 'current', 'last', or 'random'",
            )
            return False
    if 1 <= index <= speaker.queue_size:
        speaker.play_from_queue(index - 1)
    else:
        error_report("Queue index '{}' is out of range".format(index))
        return False
    return True


@one_parameter
def remove_from_queue(speaker, action, args, soco_function, use_local_speaker_list):
    if queue_is_empty(speaker):
        return False
    queue_size = speaker.queue_size
    try:
        track_numbers = create_list_of_items_from_range(args[0], queue_size)
    except ValueError:
        parameter_type_error(
            action,
            "integer, or comma-separated integers without spaces (e.g., 3,7,4)",
        )
        return False
    except IndexError as e:
        error_report(
            "{}: queue positions must be between 1 and {} (inclusive)".format(
                e, queue_size
            )
        )
        return False
    logging.info("Queue items to remove: {}".format(track_numbers))
    # Remove each contiguous block of tracks using a single request,
    # working backwards from the end of the queue so that removals don't
    # shift the positions of blocks still to be removed
    for start, num_tracks in reversed(_contiguous_blocks(track_numbers)):
        logging.info(
            "Removing {} queue item(s) starting at position {}".format(
                num_tracks, start
            )
        )
        speaker.remove_range_from_queue(start - 1, num_tracks)
    return True


def _contiguous_blocks(numbers):
    """
    Return a list of (start, length) tuples, one for each run of
    consecutive integers in the sorted list 'numbers'.
    """
    blocks = []
    for number in numbers:
        if blocks and number == blocks[-1][0] + blocks[-1][1]:
            blocks[-1] = (blocks[-1][0], blocks[-1][1] + 1)
        else:
            blocks.append((number, 1))
    return blocks


@two_parameters
def move_in_queue(speaker, action, args, soco_function, use_local_speaker_list):
    if queue_is_empty(speaker):
        return False
    queue_size = speaker.queue_size
    try:
        track = int(args[0])
        new_position = int(args[1])
    except ValueError:
        parameter_type_error(action, "two integers (track number, new position)")
        return False
    if not (1 <= track <= queue_size and 1 <= new_position <= queue_size):
        error_report(
            "Queue positions must be between 1 and {} (inclusive)".format(queue_size)
        )
        return False
    speaker.move_in_queue(track - 1, new_position - 1)
    return True


@two_parameters
def reorder_queue(speaker, action, args, soco_function, use_local_speaker_list):
    if queue_is_empty(speaker):
        return False
    queue_size = speaker.queue_size
    try:
        rng = args[0].split("-")
        if len(rng) not in [1, 2]:
            raise ValueError
        first = int(rng[0])
        last = int(rng[-1])
        if first > last:
            first, last = last, first
        if args[1].lower() == "end":
            insert_before = queue_size + 1
        else:
            insert_before = int(args[1])
    except ValueError:
        parameter_type_error(
            action,
            "track number or range (e.g., '3-7'), then a track number or 'end'",
        )
        return False
    if not (1 <= first and last <= queue_size and 1 <= insert_before <= queue_size + 1):
        error_report(
            "Queue positions must be between 1 and {} (inclusive)".format(queue_size)
        )
        return False
    if first < insert_before <= last:
        error_report("Cannot move tracks to a position within the tracks being moved")
        return False
    speaker.reorder_queue(first - 1, last - first + 1, insert_before - 1)
    return True


@zero_parameters
def remove_current_track_from_queue(
    speaker, action, args, soco_function, use_local_speaker_list
):
    if queue_is_empty(speaker):
        return False
    if not queue_is_source(speaker):
        error_report("The speaker is not using the queue, so has no current track")
        return False
    current_track = int(speaker.get_current_track_info()["playlist_position"])
    if current_track < 1:
        error_report("There is no current track in the queue")
        return False
    logging.info("Removing track {}".format(current_track))
    speaker.remove_from_queue(current_track - 1)
    return True


@zero_or_one_parameter
def remove_last_track_from_queue(
    speaker, action, args, soco_function, use_local_speaker_list
):
    queue_size = speaker.queue_size
    logging.info("Queue size is {}".format(queue_size))
    if queue_is_empty(speaker):
        return False
    if len(args) == 1:
        try:
            count = int(args[0])
        except ValueError:
            parameter_type_error(action, "an integer > 1")
            return False
        if not 1 <= count <= queue_size:
            error_report("parameter must be between 1 and {}".format(queue_size))
            return False
    else:
        count = 1
    logging.info("Removing the last {} tracks from the queue".format(count))
    while count > 0:
        logging.info("Removing track {}".format(queue_size))
        speaker.remove_from_queue(queue_size - 1)
        queue_size -= 1
        count -= 1
    return True


@one_parameter
def save_queue(speaker, action, args, soco_function, use_local_speaker_list):
    if queue_is_empty(speaker):
        return False
    speaker.create_sonos_playlist_from_queue(args[0])
    return True


@one_parameter
def seek(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        seconds = convert_to_seconds(args[0])
    except ValueError:
        parameter_type_error(action, "a valid time format")
        return False
    if seconds < 0:
        parameter_type_error(action, "cannot seek to before start of track")
        return False
    seek_point = str(timedelta(seconds=seconds))
    logging.info("Seek point is {}".format(seek_point))
    try:
        # seek() will handle out-of-bounds
        speaker.seek(seek_point)
    except SoCoUPnPException:
        parameter_type_error(action, "valid time value on a seekable source")
        return False
    return True


@one_parameter
def seek_forward(speaker, action, args, soco_function, use_local_speaker_list):
    increment = _get_time_increment(action, args[0])
    if increment is None:
        return False
    logging.info("Seeking forward by {}s".format(increment))

    td_current = _get_track_position_timedelta(speaker)
    if td_current is None:
        parameter_type_error(action, "time increment on a seekable source")
        return False
    td_increment = timedelta(seconds=increment)
    td_new_str = str(td_current + td_increment)
    logging.info(
        "Seeking forward to position '{}' ... note: might hit end of track".format(
            td_new_str
        )
    )
    try:
        speaker.seek(td_new_str)
    except SoCoUPnPException:
        parameter_type_error(action, "time increment on a seekable source")
        return False
    return True


@one_parameter
def seek_back(speaker, action, args, soco_function, use_local_speaker_list):
    increment = _get_time_increment(action, args[0])
    if increment is None:
        return False
    logging.info("Seeking backward by {}s".format(increment))

    td_current = _get_track_position_timedelta(speaker)
    if td_current is None:
        parameter_type_error(action, "time increment on a seekable source")
        return False
    td_increment = timedelta(seconds=increment)
    if td_current - td_increment < timedelta():
        logging.info("Cannot seek beyond start of track ... seek to start instead")
        td_new_str = "00:00:00"
    else:
        td_new_str = str(td_current - td_increment)
    logging.info("Seeking backward to position '{}'".format(td_new_str))
    try:
        speaker.seek(td_new_str)
    except SoCoUPnPException:
        parameter_type_error(action, "time increment on a seekable source")
        return False
    return True


@one_or_two_parameters
def playlist_operations(speaker, action, args, soco_function, use_local_speaker_list):
    name = args[0]
    if len(args) == 2 and soco_function in [
        "create_sonos_playlist",
        "clear_sonos_playlist",
        "remove_sonos_playlist",
    ]:
        # E.g., a name with a space, without quotes
        parameter_number_error(action, "1")
        return False
    if soco_function == "create_sonos_playlist":
        getattr(speaker, soco_function)(name)
        return True

    if soco_function in ["clear_sonos_playlist", "remove_sonos_playlist"]:
        playlist, msg = find_playlist_to_modify(speaker, name)
        if not playlist:
            error_report(msg)
            return False
        getattr(speaker, soco_function)(playlist)
        return True

    library = soco_function == "add_library_playlist_to_queue"
    playlist = get_playlist(speaker, name, library=library)

    if playlist is not None:
        if len(args) == 2:
            position = get_queue_insertion_position(speaker, args[1], action)
        else:
            position = speaker.queue_size + 1
        result = speaker.add_to_queue(playlist, position=position)
        save_queue_insertion_position(position)
        report(result)
    else:
        error_report("Playlist '{}' not found".format(args[0]))
        return False
    return True


@one_parameter
def list_playlist_tracks(speaker, action, args, soco_function, use_local_speaker_list):
    playlist = get_playlist(speaker, args[0])
    if playlist:
        if not json_mode():
            print()
            print_list_header("Sonos Playlist:", playlist.title)
        tracks = speaker.music_library.browse_by_idstring(
            "sonos_playlists", playlist.item_id, max_items=SONOS_MAX_ITEMS
        )
        if json_mode():
            report(to_dicts(tracks, track_to_dict))
        else:
            print_tracks(tracks)
            print()
        save_search(tracks)
        return True

    error_report("Playlist '{}' not found".format(args[0]))
    return False


@one_parameter
def list_library_playlist_tracks(
    speaker, action, args, soco_function, use_local_speaker_list
):
    playlist = get_playlist(speaker, args[0], library=True)
    if playlist:
        if not json_mode():
            print()
            print_list_header("Library Playlist:", playlist.title)
        tracks = speaker.music_library.browse_by_idstring(
            "playlists", playlist.item_id, max_items=SONOS_MAX_ITEMS
        )
        if json_mode():
            report(to_dicts(tracks, track_to_dict))
        else:
            print_tracks(tracks)
            print()
        save_search(tracks)
        return True

    error_report("Playlist '{}' not found".format(args[0]))
    return False


@two_parameters
def remove_from_playlist(speaker, action, args, soco_function, use_local_speaker_list):
    name = args[0]
    try:
        track_number = int(args[1])
    except ValueError:
        parameter_type_error(action, "integer (track number)")
        return False
    playlist, msg = find_playlist_to_modify(speaker, name)
    if not playlist:
        error_report(msg)
        return False
    size = speaker.music_library.browse(ml_item=playlist, max_items=1).total_matches
    if size == 0:
        error_report("Playlist '{}' is empty".format(playlist.title))
        return False
    if not 1 <= track_number <= size:
        error_report(
            "Playlist positions must be between 1 and {} (inclusive)".format(size)
        )
        return False
    speaker.remove_from_sonos_playlist(playlist, track_number - 1)
    return True


@three_parameters
def move_in_playlist(speaker, action, args, soco_function, use_local_speaker_list):
    name = args[0]
    try:
        track = int(args[1])
        new_position = int(args[2])
    except ValueError:
        parameter_type_error(
            action, "playlist name, and two integers (track number, new position)"
        )
        return False
    playlist, msg = find_playlist_to_modify(speaker, name)
    if not playlist:
        error_report(msg)
        return False
    size = speaker.music_library.browse(ml_item=playlist, max_items=1).total_matches
    if size == 0:
        error_report("Playlist '{}' is empty".format(playlist.title))
        return False
    if not (1 <= track <= size and 1 <= new_position <= size):
        error_report(
            "Playlist positions must be between 1 and {} (inclusive)".format(size)
        )
        return False
    speaker.move_in_sonos_playlist(playlist, track - 1, new_position - 1)
    return True


@zero_one_or_two_parameters
def line_in(speaker, action, args, soco_function, use_local_speaker_list):
    return line_in_core(speaker, action, args, True, use_local_speaker_list)


@zero_one_or_two_parameters
def cue_line_in(speaker, action, args, soco_function, use_local_speaker_list):
    if len(args) == 0:
        logging.info("'cue_line_in' invoked without parameters; insert 'on'")
        new_args = ("on",)
    else:
        new_args = args
    return line_in_core(speaker, action, new_args, False, use_local_speaker_list)


def line_in_core(speaker, action, args, start_playback, use_local_speaker_list):
    np = len(args)
    if np == 0:
        line_in_on = bool(speaker.is_playing_line_in)
        state = speaker.get_current_transport_info()["current_transport_state"]
        report(
            {"line_in": line_in_on, "state": state},
            "{} ({})".format("on" if line_in_on else "off", state),
        )
    else:
        source = args[0]
        if source.lower() == "off":
            logging.info("Stopping playback")
            speaker.stop()
        elif source.lower() in ["on", "left_input"]:
            # Switch to the speaker's own line_in
            logging.info("Switching to the speaker's own Line-In")
            try:
                speaker.switch_to_line_in()
                if start_playback:
                    logging.info("Starting playback")
                    speaker.play()
                else:
                    logging.info("Stopping playback")
                    speaker.stop()
            except SoCoUPnPException:
                error_report("Line In operation failed ... not supported?")
                return False
        else:
            if source.lower() == "right_input":
                # We want the right-hand speaker of the stereo pair
                logging.info("Looking for right-hand speaker")
                line_in_source = get_right_hand_speaker(speaker)
            else:
                # We want to use another speaker's input
                if np == 2:  # Want to select the input of a stereo pair
                    the_input = args[1].lower()
                    if the_input == "right_input":
                        logging.info("Using right-hand speaker's input")
                        logging.info("Looking for right-hand speaker")
                        left_speaker = get_speaker(source, use_local_speaker_list)
                        line_in_source = (
                            get_right_hand_speaker(left_speaker)
                            if left_speaker
                            else None
                        )
                    elif the_input == "left_input":
                        logging.info("Using left-hand speaker's input")
                        line_in_source = get_speaker(source, use_local_speaker_list)
                    else:
                        parameter_type_error(
                            action,
                            "second parameter (if present) must be 'left_input' or"
                            " 'right_input'",
                        )
                        return False
                else:
                    logging.info("Using left-hand speaker's input")
                    line_in_source = get_speaker(source, use_local_speaker_list)
            if not line_in_source:
                error_report("Speaker or input '{}' not found".format(source))
                return False
            logging.info("Switching to Line-In")
            try:
                speaker.switch_to_line_in(line_in_source)
                if start_playback:
                    logging.info("Starting playback")
                    speaker.play()
                else:
                    logging.info("Stopping playback")
                    speaker.stop()
            except SoCoUPnPException:
                error_report("Line In operation failed ... not supported?")
                return False
    return True


@zero_or_one_parameter
def eq(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    if np == 0:
        report(getattr(speaker, soco_function))
    elif np == 1:
        try:
            setting = int(args[0])
        except ValueError:
            parameter_type_error(action, "integer from -10 to 10")
            return False
        if -10 <= setting <= 10:
            setattr(speaker, soco_function, setting)
        else:
            parameter_type_error(action, "integer from -10 to 10")
            return False
    return True


@one_parameter
def eq_relative(speaker, action, args, soco_function, use_local_speaker_list):
    """Set an EQ value by a relative amount"""
    upper_limit = 15 if soco_function == "sub_gain" else 10
    lower_limit = upper_limit * -1
    try:
        delta = int(args[0])
    except ValueError:
        parameter_type_error(
            action, "integer from {} to {}".format(lower_limit, upper_limit)
        )
        return False
    current = getattr(speaker, soco_function)
    if current is None:  # Only for 'sub_gain'
        error_report("Speaker '{}' doesn't include a Sub".format(speaker.player_name))
        return False
    new_value = current + delta
    new_value = (
        lower_limit
        if new_value < lower_limit
        else upper_limit if new_value > upper_limit else new_value
    )
    logging.info("Requested delta = '{}', new_value = '{}'".format(delta, new_value))
    setattr(speaker, soco_function, new_value)
    return True


@zero_or_one_parameter
def balance(speaker, action, args, soco_function, use_local_speaker_list):
    np = len(args)
    if np == 0:
        left, right = getattr(speaker, soco_function)
        # Convert to something more intelligible than a 2-tuple
        # Use range from -100 (full left) to +100 (full right)
        report(right - left)
    elif np == 1:
        try:
            setting = int(args[0])
        except ValueError:
            parameter_type_error(action, "integer from -100 to 100")
            return False
        if -100 <= setting <= 100:
            if setting >= 0:
                left = 100 - setting
                right = 100
            else:
                left = 100
                right = 100 + setting
            setattr(speaker, soco_function, (left, right))
        else:
            parameter_type_error(action, "integer from -100 to 100")
            return False
    return True


@zero_or_one_parameter
def reindex(speaker, action, args, soco_function, use_local_speaker_list):
    full = len(args) == 1
    if full:
        if args[0].lower() != "full":
            parameter_type_error(action, "full")
            return False
        if not speaker_settings.soco_is_supported(speaker, "reindex full"):
            return False
    if not speaker.music_library.library_updating:
        if full:
            speaker.music_library.start_library_update(full=True)
            report("started", "Full library reindex started")
        else:
            speaker.music_library.start_library_update()
            report("started", "Library reindex started")
    else:
        report("in_progress", "A library reindex is already in progress")
    return True


@zero_parameters
def is_indexing(speaker, action, args, soco_function, use_local_speaker_list):
    updating = bool(speaker.music_library.library_updating)
    report(updating, "yes" if updating else "no")
    return True


@zero_parameters
def info(speaker, action, args, soco_function, use_local_speaker_list):
    info = speaker.get_speaker_info()
    model = info["model_name"].lower()
    if not ("boost" in model or "bridge" in model):
        info["volume"] = speaker.volume
        info["mute"] = speaker.mute
        info["title"] = speaker.get_current_track_info()["title"]
        info["player_name"] = speaker.player_name
        info["ip_address"] = speaker.ip_address
        info["port"] = getattr(speaker, "port", 1400)
        info["household_id"] = speaker.household_id
        info["status_light"] = speaker.status_light
        info["is_coordinator"] = speaker.is_coordinator
        info["grouped_or_paired"] = len(speaker.group.members) > 1
        info["loudness"] = speaker.loudness
        info["treble"] = speaker.treble
        info["bass"] = speaker.bass
        info["is_coordinator"] = speaker.is_coordinator
        if speaker.is_coordinator:
            info["cross_fade"] = speaker.cross_fade
            info["state"] = speaker.get_current_transport_info()[
                "current_transport_state"
            ]
        else:
            info["cross_fade"] = speaker.group.coordinator.cross_fade
            info["state"] = speaker.group.coordinator.get_current_transport_info()[
                "current_transport_state"
            ]
        info["balance"] = speaker.balance
        info["night_mode"] = speaker.night_mode
        info["is_soundbar"] = speaker.is_soundbar
        info["is_playing_line_in"] = speaker.is_playing_line_in
        info["is_playing_radio"] = speaker.is_playing_radio
        info["is_playing_tv"] = speaker.is_playing_tv
        info["is_visible"] = speaker.is_visible
        info["sub_gain"] = speaker.sub_gain
    if json_mode():
        report(dict(info))
        return True
    for item in sorted(info):
        print("  {} = {}".format(item, info[item]))
    return True


def groups_to_dicts(all_groups):
    results = []
    for group in all_groups:
        if group.coordinator.is_visible:
            others = [
                member.player_name
                for member in group.members
                if member != group.coordinator and member.is_visible
            ]
            name = group.coordinator.player_name
            results.append({"coordinator": name, "members": [name] + sorted(others)})
    results.sort(key=lambda group: group["coordinator"])
    return results


@zero_parameters
def groups(speaker, action, args, soco_function, use_local_speaker_list):
    if json_mode():
        report(groups_to_dicts(speaker.all_groups))
        return True
    for group in speaker.all_groups:
        if group.coordinator.is_visible:
            print("{}: ".format(group.coordinator.player_name), end="")
            first = True
            for member in group.members:
                if member != group.coordinator:
                    if member.is_visible:
                        if not first:
                            print(", ", end="")
                        print("{}".format(member.player_name), end="")
                        first = False
            print()
    return True


@zero_parameters
def list_libraries(speaker, action, args, soco_function, use_local_speaker_list):
    shares = speaker.music_library.list_library_shares()
    if json_mode():
        report(sorted(shares))
        return True
    index = 0
    for share in sorted(shares):
        index += 1
        print("{:2d}: {}".format(index, share))
    return True


@zero_or_one_parameter
def system_info(speaker, action, args, soco_function, use_local_speaker_list):
    serial = len(args) == 1
    if serial and args[0].lower() != "serial":
        parameter_type_error(action, "serial")
        return False
    if json_mode():
        speakers, errors = collect_speakers(speaker)
        for error in errors:
            print(error, file=sys.stderr, flush=True)
        report([speaker_to_dict(details, serial) for details in speakers])
        return True
    print_speaker_table(speaker, serial)
    return True


@zero_parameters
def list_all_playlist_tracks(
    speaker, action, args, soco_function, use_local_speaker_list
):
    playlists = speaker.get_sonos_playlists(complete_result=True)
    results = []
    if not json_mode():
        print()
    for playlist in playlists:
        if not json_mode():
            print_list_header("Sonos Playlist:", playlist.title)
        tracks = speaker.music_library.browse_by_idstring(
            "sonos_playlists", playlist.item_id, max_items=SONOS_MAX_ITEMS
        )
        if json_mode():
            results.append({
                "playlist": playlist.title,
                "tracks": to_dicts(tracks, track_to_dict),
            })
        else:
            print_tracks(tracks)
            print()
    if json_mode():
        report(results)
    return True


def wait_stop_core(speaker, not_paused=False):
    playing_states = ["PLAYING", "TRANSITIONING"]
    if not_paused:
        # Also treat 'paused' as a playing state
        playing_states.append("PAUSED_PLAYBACK")

    try:
        sub = speaker.avTransport.subscribe(auto_renew=True)
        remember_event_sub(sub)
    except Exception as e:
        error_report("Exception {}".format(e))
        return False

    while True:
        try:
            event = sub.events.get(timeout=1.0)
            if event.variables["transport_state"] not in playing_states:
                logging.info(
                    "Speaker '{}' in state '{}'".format(
                        speaker.player_name, event.variables["transport_state"]
                    )
                )
                event_unsubscribe(sub)
                forget_event_sub(sub)
                return True
        except Exception:
            pass


@zero_parameters
def wait_stop(speaker, action, args, soco_function, use_local_speaker_list):
    return wait_stop_core(speaker)


@zero_parameters
def wait_stop_not_pause(speaker, action, args, soco_function, use_local_speaker_list):
    return wait_stop_core(speaker, not_paused=True)


def wait_stopped_for_core(speaker, action, duration_arg, not_paused=False):
    try:
        duration = convert_to_seconds(duration_arg)
    except ValueError:
        parameter_type_error(action, "Time h/m/s or HH:MM:SS")
        return False

    logging.info("Waiting until playback stopped for {}s".format(duration))

    if not wait_stop_core(speaker, not_paused=not_paused):
        return False

    playing_states = ["PLAYING", "TRANSITIONING"]
    if not_paused:
        # Also treat 'paused' as a playing state
        playing_states.append("PAUSED_PLAYBACK")

    # Poll for changes; count down reset timer
    # TODO: Polling is not ideal; should be redesigned using events
    original_start_time = start_time = current_time = time.time()
    poll_interval = 10
    logging.info(
        "Checking for not {}, poll interval = {}s".format(playing_states, poll_interval)
    )
    while (current_time - start_time) < duration:
        state = speaker.get_current_transport_info()["current_transport_state"]
        logging.info("Transport state = '{}'".format(state))
        if state in playing_states:
            # Restart the timer
            logging.info("Restarting the timer")
            start_time = current_time
        remaining_time = duration - (current_time - start_time)
        logging.info(
            "Elapsed since last 'STOPPED' = {}s | total elapsed = {}s | remaining = {}s".format(
                int(current_time - start_time),
                int(current_time - original_start_time),
                int(remaining_time),
            )
        )
        if remaining_time <= poll_interval:
            time.sleep(remaining_time)
        else:
            time.sleep(poll_interval)
        current_time = time.time()
    logging.info(
        "Timer expired after 'STOPPED' for {}s | total elapsed = {}s".format(
            int(current_time - start_time),
            int(current_time - original_start_time),
        )
    )
    return True


@one_parameter
def wait_stopped_for(speaker, action, args, soco_function, use_local_speaker_list):
    return wait_stopped_for_core(speaker, action, args[0], not_paused=False)


@one_parameter
def wait_stopped_for_not_pause(
    speaker, action, args, soco_function, use_local_speaker_list
):
    return wait_stopped_for_core(speaker, action, args[0], not_paused=True)


@zero_parameters
def wait_start(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        sub = speaker.avTransport.subscribe(auto_renew=True)
        remember_event_sub(sub)
    except Exception as e:
        error_report("Exception {}".format(e))
        return False
    while True:
        try:
            event = sub.events.get(timeout=1.0)
            if event.variables["transport_state"] == "PLAYING":
                logging.info(
                    "Speaker '{}' in state '{}'".format(
                        speaker.player_name, event.variables["transport_state"]
                    )
                )
                event_unsubscribe(sub)
                forget_event_sub(sub)
                return True
        except Exception:
            pass


def _strict_is_valid(args):
    """Check the optional second parameter of a search"""
    if len(args) == 2 and args[1].lower() != "strict":
        error_report("Second parameter must be 'strict' not '{}'".format(args[1]))
        return False
    return True


def _strict_matches(items, name):
    """Only keep the items with exactly this name, ignoring case"""
    # Change the list in place, as it also holds details of the search
    items[:] = [item for item in items if item.title.lower() == name.lower()]
    return items


def _save_last_found(results):
    """
    Save the last of these lists of search results that isn't empty. If they
    all are, clear the saved search: using an older one would be unexpected.
    """
    save_search(next((found for found in reversed(results) if found), []))


@one_or_two_parameters
def search_artists(speaker, action, args, soco_function, use_local_speaker_list):
    if not _strict_is_valid(args):
        return False
    _save_last_found([_search_artists(speaker, args)])
    return True


def _search_artists(speaker, args):
    """
    Report the albums featuring the specified artist, and return them
    """
    ml = speaker.music_library
    name = args[0]
    artists = ml.get_music_library_information(
        "artists", search_term=name, complete_result=True
    )

    # Accumulate search results & artist names
    all_search_results = None
    all_artists = []
    for artist in artists:
        if len(args) == 2 and name.lower() != artist.title.lower():  # Strict
            continue
        search_result = ml.get_music_library_information(
            "artists", subcategories=[artist.title], max_items=SONOS_MAX_ITEMS
        )
        # Remove the first, unnecessary element from the list
        if search_result:
            search_result.pop(0)
        if search_result:
            all_artists.append(artist.title)
        if all_search_results is None:
            all_search_results = search_result
        else:
            # The SearchResult class is a subclass of List
            all_search_results += search_result

    if all_search_results is None:
        if json_mode():
            report([])
        return []

    report_list(
        "Sonos Music Library Albums including Artist(s):",
        ", ".join(all_artists),
        all_search_results,
        album_to_dict,
        print_albums,
    )
    return all_search_results


@zero_parameters
def list_artists(speaker, action, args, soco_function, use_local_speaker_list):
    ml = speaker.music_library
    artists = ml.get_artists(complete_result=True)
    report_list(
        "Sonos Music Library Artists", "", artists, artist_to_dict, print_artists
    )
    return True


@zero_parameters
def list_albums(speaker, action, args, soco_function, use_local_speaker_list):
    ml = speaker.music_library
    artists = ml.get_albums(complete_result=True)
    report_list("Sonos Music Library Albums", "", artists, album_to_dict, print_albums)
    save_search(artists)
    return True


@one_or_two_parameters
def search_albums(speaker, action, args, soco_function, use_local_speaker_list):
    if not _strict_is_valid(args):
        return False
    _save_last_found([_search_albums(speaker, args)])
    return True


def _search_albums(speaker, args):
    """Report the albums that match the name, and return them"""
    ml = speaker.music_library
    name = args[0]
    albums = ml.get_music_library_information(
        "albums", search_term=name, complete_result=True
    )

    if len(args) == 2:  # Strict
        albums = _strict_matches(albums, name)

    if len(albums) > 0:
        report_list(
            "Sonos Music Library Album Search:",
            name,
            albums,
            album_to_dict,
            print_albums,
        )
    elif json_mode():
        report([])
    return albums


@one_or_two_parameters
def search_tracks(speaker, action, args, soco_function, use_local_speaker_list):
    if not _strict_is_valid(args):
        return False
    _save_last_found([_search_tracks(speaker, args)])
    return True


def _search_tracks(speaker, args):
    """Report the tracks that match the name, and return them"""
    ml = speaker.music_library
    name = args[0]
    tracks = ml.get_music_library_information(
        "tracks", search_term=name, complete_result=True
    )

    if len(args) == 2:  # Strict
        tracks = _strict_matches(tracks, name)

    if len(tracks) > 0:
        report_list(
            "Sonos Music Library Track Search:",
            name,
            tracks,
            track_to_dict,
            print_tracks,
        )
    elif json_mode():
        report([])
    return tracks


@one_or_two_parameters
def search_library(speaker, action, args, soco_function, use_local_speaker_list):
    if not _strict_is_valid(args):
        return False
    results = {}
    found = []
    for name, search in [
        ("albums_by_artist", _search_artists),
        ("albums", _search_albums),
        ("tracks", _search_tracks),
    ]:
        if json_mode():
            with collecting() as collected:
                found.append(search(speaker, args))
            results[name] = collected.result
        else:
            found.append(search(speaker, args))
    _save_last_found(found)
    if json_mode():
        report(results)
    return True


@one_or_two_parameters
def tracks_in_album(speaker, action, args, soco_function, use_local_speaker_list):
    if not _strict_is_valid(args):
        return False
    ml = speaker.music_library
    name = args[0]
    albums = ml.get_music_library_information(
        "albums", search_term=name, complete_result=True
    )

    if len(args) == 2:  # Strict
        albums = _strict_matches(albums, name)

    logging.info("Found {} album(s) matching '{}'".format(len(albums), name))

    results = []
    found = []
    for album in albums:
        tracks = ml.get_music_library_information(
            "artists", subcategories=["", album.title], complete_result=True
        )
        if json_mode():
            results.append(
                {"album": album.title, "tracks": to_dicts(tracks, track_to_dict)}
            )
        else:
            print()
            print_list_header("Sonos Music Library Tracks in Album:", album.title)
            print_tracks(tracks)
            print()
        found.append(tracks)
    _save_last_found(found)

    if json_mode():
        report(results)
    return True


def queue_item_core(speaker, action, args, info_type):
    name = args[0]
    items = speaker.music_library.get_music_library_information(
        info_type, search_term=name, complete_result=True
    )
    if len(items) > 0:
        if len(args) == 2:
            position = get_queue_insertion_position(speaker, args[1], action)
        else:
            position = speaker.queue_size + 1
        # Select a random entry from the list, in case there's more than one
        item = items[randint(0, len(items) - 1)]
        queue_position = speaker.add_to_queue(item, position=position)
        save_queue_insertion_position(queue_position)
        report(queue_position)
        return True

    error_report("'{}' not found".format(name))
    return False


@one_or_two_parameters
def queue_album(speaker, action, args, soco_function, use_local_speaker_list):
    return queue_item_core(speaker, action, args, "albums")


@one_or_two_parameters
def queue_track(speaker, action, args, soco_function, use_local_speaker_list):
    return queue_item_core(speaker, action, args, "tracks")


@one_or_more_parameters
def if_stopped_or_playing(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Perform the action only if the speaker is currently in the desired playback state
    """
    # If this is not the coordinator speaker, we need to check the state
    # of the coordinator instead
    state_speaker = speaker if speaker.is_coordinator else speaker.group.coordinator
    logging.info(
        "Checking playback state of coordinator speaker: '{}'".format(
            state_speaker.player_name
        )
    )
    state = state_speaker.get_current_transport_info()["current_transport_state"]
    logging.info(
        "Condition: '{}': Speaker '{}' is in state '{}'".format(
            action, state_speaker.player_name, state
        )
    )
    if (state != "PLAYING" and action == "if_playing") or (
        state == "PLAYING" and action == "if_stopped"
    ):
        logging.info("Action suppressed")
        return True

    action = args[0]
    args = args[1:]
    logging.info(
        "Action invoked: '{} {} {}'".format(speaker.player_name, action, " ".join(args))
    )
    return process_action(
        speaker, action, args, use_local_speaker_list=use_local_speaker_list
    )


@one_or_more_parameters
def if_coordinator(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Perform the action only if the target speaker is (or is not) a coordinator.
    """

    if (speaker.is_coordinator and action == "if_not_coordinator") or (
        not speaker.is_coordinator and action == "if_coordinator"
    ):
        logging.info("Action suppressed")
        return True

    action = args[0]
    args = args[1:]
    logging.info(
        "Action invoked: '{} {} {}'".format(speaker.player_name, action, " ".join(args))
    )
    return process_action(
        speaker, action, args, use_local_speaker_list=use_local_speaker_list
    )


@one_or_more_parameters
def if_muted(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Perform the action only if the target speaker is (or is not) muted.
    """
    muted = speaker.mute
    logging.info(
        "Condition: '{}': Speaker '{}' mute state is {}".format(
            action, speaker.player_name, muted
        )
    )
    if muted != (action == "if_muted"):
        logging.info("Action suppressed")
        return True

    action = args[0]
    args = args[1:]
    logging.info(
        "Action invoked: '{} {} {}'".format(speaker.player_name, action, " ".join(args))
    )
    return process_action(
        speaker, action, args, use_local_speaker_list=use_local_speaker_list
    )


@one_or_more_parameters
def if_queue(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Perform the action only if the queue is empty or non-empty
    """
    # If this is not the coordinator speaker, we need to check the state
    # of the coordinator instead
    queue_speaker = speaker if speaker.is_coordinator else speaker.group.coordinator
    logging.info(
        "Checking queue of coordinator speaker: '{}'".format(queue_speaker.player_name)
    )
    logging.info(
        "Condition: '{}': Speaker '{}' has {} item(s) in the queue".format(
            action, queue_speaker.player_name, queue_speaker.queue_size
        )
    )
    if (queue_speaker.queue_size == 0 and action == "if_queue") or (
        queue_speaker.queue_size > 0 and action == "if_no_queue"
    ):
        logging.info("Action suppressed")
        return True

    action = args[0]
    args = args[1:]
    logging.info(
        "Action invoked: '{} {} {}'".format(speaker.player_name, action, " ".join(args))
    )
    return process_action(
        speaker, action, args, use_local_speaker_list=use_local_speaker_list
    )


@one_parameter
def cue_favourite(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Shortcut to mute, play favourite, stop favourite, and unmute.
    Preserve the mute state
    """
    if not speaker.is_coordinator:
        error_report("Action '{}' can only be applied to a coordinator".format(action))
        return False
    unmute = False
    unmute_group = False
    if not speaker.mute:
        speaker.mute = True
        unmute = True
    if not speaker.group.mute:
        speaker.group.mute = True
        unmute_group = True
    msg = ""
    try:
        if action in [
            "cfrs",
            "cue_favourite_radio_station",
            "cue_favorite_radio_station",
        ]:
            # This reports its own errors
            result = play_favourite_radio(
                speaker, action, args, soco_function, use_local_speaker_list
            )
        else:
            result, msg = play_favourite_core(speaker, args[0])
        speaker.stop()
    finally:
        # Don't leave the speaker muted if there's an error
        if unmute:
            speaker.mute = False
        if unmute_group:
            speaker.group.mute = False
    if msg:
        error_report(msg)
    return result


@one_parameter
def transfer_playback(speaker, action, args, soco_function, use_local_speaker_list):
    """Transfer playback from one speaker to another, by grouping and ungrouping."""
    if not speaker.is_coordinator:
        error_report("Speaker '{}' is not a coordinator".format(speaker.player_name))
        return False
    speaker2 = get_speaker(args[0], use_local_speaker_list)
    if speaker == speaker2:
        error_report("Source and target speakers are the same")
        return False
    if speaker2:
        speaker2.join(speaker)
        speaker.unjoin()
        return True

    error_report("Speaker '{}' not found".format(args[0]))
    return False


@zero_parameters
def queue_position(speaker, action, args, soco_function, use_local_speaker_list):
    position, _ = get_current_queue_position(speaker)
    report(position)
    return True


@zero_parameters
def last_search(speaker, action, args, soco_function, use_local_speaker_list):
    items = read_search()
    # Earlier versions saved 'strict' searches without a type
    search_type = getattr(items, "search_type", None)
    if items and json_mode():
        # 'search_artists' finds albums, but its search type is 'artists'
        if search_type == "albums" or "object.container.album" in (
            getattr(items[0], "item_class", None) or ""
        ):
            report(to_dicts(items, album_to_dict))
        else:
            report(to_dicts(items, track_to_dict))
    elif items:
        if len(items) > 0:
            print()
            print_list_header("Sonos Music Library: Saved Search", "")
            if search_type == "albums" or (
                search_type is None
                and "object.container.album" in (
                    getattr(items[0], "item_class", None) or ""
                )
            ):
                print_albums(items)
            # 'artists' search_type is used for tracks when 'tracks_in_album' has
            #  been used for the search
            elif search_type in ["tracks", "artists", "browse", None]:
                print_tracks(items)
            print()
    else:
        error_report("No saved search")
        return False
    return True


def get_queue_insertion_position(speaker, insertion_point, action):
    """
    Helper function to find out where to insert something in the queue.
    Position is 1-based.
    Options:
       - integer queue position
       - first/start
       - next/play_next
       - last/end
    """
    try:
        position = int(insertion_point)
        if not 1 <= position <= speaker.queue_size + 1:
            logging.info(
                "Position {} is out of range ... will be constrained".format(
                    insertion_point
                )
            )
        if position < 1:
            position = 1
        elif position > speaker.queue_size + 1:
            position = speaker.queue_size + 1
        logging.info("Setting position to {}".format(position))
        return position
    except ValueError:
        pass

    if insertion_point.lower() in ["play_next", "next"]:
        # Check if currently playing from the queue
        # If so, add at the next track position
        state = speaker.get_current_transport_info()["current_transport_state"]
        if state == "PLAYING" and queue_is_source(speaker):
            logging.info("Currently playing from queue; add as next track")
            offset = 1
        # Otherwise use the current position
        else:
            logging.info(
                "Not currently playing from queue; add at current queue position"
            )
            offset = 0
        position = int(speaker.get_current_track_info()["playlist_position"]) + offset
        if position < 1:
            # There's no current track, e.g., if the queue is empty
            position = speaker.queue_size + 1
        position = min(position, speaker.queue_size + 1)
    elif insertion_point.lower() in ["first", "start"]:
        position = 1
    elif insertion_point.lower() in ["last", "end"]:
        position = speaker.queue_size + 1
    else:
        raise Exception(
            "Additional parameter for '{}' must be 'first/start', 'next/play_next',"
            " 'last/end', or an integer queue position".format(action)
        )
    logging.info("Setting position to {}".format(position))
    return position


@one_or_two_parameters
def queue_search_results(speaker, action, args, soco_function, use_local_speaker_list):
    """
    Queue one or more items from the last saved search.
    """
    items = read_search()
    if not items:
        error_report("No saved search")
        return False
    logging.info("Loaded saved search")

    try:
        item_numbers = create_list_of_items_from_range(args[0], len(items))
    except ValueError:
        parameter_type_error(
            action,
            "integer, or comma-separated integers without spaces (e.g., 3,7,4)",
        )
        return False
    except IndexError as e:
        error_report(
            "{}: item numbers must be between 1 and {} (inclusive)".format(
                e, len(items)
            )
        )
        return False
    logging.info("Search items to add to queue: {}".format(item_numbers))

    if len(args) == 2:
        insertion_position = get_queue_insertion_position(speaker, args[1], action)
    else:
        insertion_position = speaker.queue_size + 1
    save_queue_insertion_position(insertion_position)
    logging.info("Inserting at queue position: {}".format(insertion_position))

    current_position = insertion_position
    for index, item_number in enumerate(item_numbers):
        current_queue_size = speaker.queue_size
        speaker.add_to_queue(items[item_number - 1], current_position)
        if index + 1 != len(item_numbers):
            current_position += speaker.queue_size - current_queue_size
            logging.info(
                "Advancing queue insertion point to: {}".format(current_position)
            )

    report(insertion_position)
    return True


def cue_favourite_radio_station(
    speaker, action, args, soco_function, use_local_speaker_list
):
    return cue_favourite(speaker, action, args, soco_function, use_local_speaker_list)


@zero_parameters
def battery(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        battery_status = speaker.get_battery_info()
    except NotSupportedException:
        error_report("Battery status not supported by '{}'".format(speaker.player_name))
        return False
    except Exception:
        error_report("Unable to retrieve battery status")
        return False

    if json_mode():
        # E.g., 'PowerSource' becomes 'power_source'
        report({
            re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower(): value
            for key, value in battery_status.items()
        })
        return True

    for key, value in battery_status.items():
        if key == "Level":
            value = str(value) + "%"
        print("  " + key + ": " + str(value))

    return True


@one_parameter
def rename(speaker, action, args, soco_function, use_local_speaker_list):
    old_name = speaker.player_name
    new_name = args[0]
    if old_name == new_name:
        error_report("Current and new names are identical")
        return False
    speaker.player_name = new_name
    rename_speaker_in_cache(
        speaker, old_name, new_name, use_local_speaker_list=use_local_speaker_list
    )
    return True


@zero_parameters
def album_art(speaker, action, args, soco_function, use_local_speaker_list):
    """Get a URL for the current album art"""

    # Normal approach using track_info
    try:
        info = speaker.get_current_track_info()
        album_art_uri = info["album_art"]
        if album_art_uri == "":
            metadata = info["metadata"]
            data = parse(metadata)
            album_art_uri = data["DIDL-Lite"]["item"]["upnp:albumArtURI"]
        logging.info("Found album art directly: '{}'".format(album_art_uri))
    except Exception:
        logging.info("Unable to find album art directly")
        album_art_uri = None

    # Try using transport events
    if not album_art_uri:
        sub = None
        try:
            sub = speaker.avTransport.subscribe()
            remember_event_sub(sub)
            event = sub.events.get(timeout=0.5)
            album_art_uri = event.variables["current_track_meta_data"].album_art_uri
            logging.info("Found album art using events: '{}'".format(album_art_uri))
        except Exception as e:
            logging.info("Unable to find album art using events: {}".format(e))
            album_art_uri = None
        finally:
            # Only this action's subscription: others may belong to other threads
            unsub_remembered_event_sub(sub)

    if not album_art_uri:
        logging.info("Album art not available: '{}'".format(album_art_uri))
        error_report("Album art not available")
        return False

    if not album_art_uri.startswith("http"):
        album_art_uri = "http://{}:{}{}".format(
            speaker.ip_address, getattr(speaker, "port", 1400), album_art_uri
        )
        logging.info("Prefixed HTTP: '{}'".format(album_art_uri))

    report(album_art_uri)
    return True


@one_or_two_parameters
def add_uri_to_queue(speaker, action, args, soco_function, use_local_speaker_list):
    uri = args[0]
    if len(args) == 2:
        position = get_queue_insertion_position(speaker, args[1], action)
    else:
        position = speaker.queue_size + 1

    title, mime_type = get_uri_title_and_mime_type(uri)
    speaker.add_uri_to_queue(uri, position=position, title=title, mime_type=mime_type)
    save_queue_insertion_position(position)
    report(position)
    return True


@one_or_more_parameters
def play_file(speaker, action, args, soco_function, use_local_speaker_list):
    end_on_pause = True if "_end_on_pause_" in args else False
    for audio_file in args:
        if audio_file == "_end_on_pause_":
            continue
        result = play_local_file(speaker, audio_file, end_on_pause=end_on_pause)
        if not result:
            return False
    return True


@one_or_two_parameters
def announce(speaker, action, args, soco_function, use_local_speaker_list):
    """Play a local file as an announcement, leaving playback as it was"""
    announcement = parse_announcement(action, args)
    if not announcement:
        return False
    return announce_file(speaker, *announcement)


@one_or_two_parameters
def announce_all(speaker, action, args, soco_function, use_local_speaker_list):
    """Play an announcement on every speaker in the system, at the same time"""
    return announce_to_system(speaker, action, args)


def _options_refused_for_json(action, options):
    """The 'p' and 'i' playlist options print while playing, so can't be used for JSON."""
    if json_output.json_mode() and set(options) & set("pi"):
        error_report(
            "Options 'p' and 'i' of '{}' can't be used with JSON output".format(action)
        )
        return True
    return False


@one_or_two_parameters
def play_m3u(speaker, action, args, soco_function, use_local_speaker_list):
    m3u_file = args[0]
    options = "" if len(args) == 1 else args[1]
    options = options.lower()
    if _options_refused_for_json(action, options):
        return False

    return play_m3u_file(speaker, m3u_file, options=options)


@one_or_two_parameters
def play_directory(speaker, action, args, soco_function, use_local_speaker_list):
    directory = args[0]
    options = "" if len(args) == 1 else args[1]
    options = options.lower()
    if _options_refused_for_json(action, options):
        return False

    return play_directory_files(speaker, directory, options=options)


@zero_or_one_parameter
def buttons(speaker, action, args, soco_function, use_local_speaker_list):
    """Enable or disable a speaker's buttons"""
    np = len(args)
    if np == 0:
        state = bool(speaker.buttons_enabled)
        report(state, "on" if state else "off")
    elif np == 1:
        arg = args[0].lower()
        if arg == "on":
            speaker.buttons_enabled = True
        elif arg == "off":
            speaker.buttons_enabled = False
        else:
            parameter_type_error(action, "on|off")
            return False
    return True


@zero_or_one_parameter
def fixed_volume(speaker, action, args, soco_function, use_local_speaker_list):
    """Enable or disable whether a Connect or Port has its Fixed Volume set"""
    np = len(args)
    if np == 0:
        state = bool(speaker.fixed_volume)
        report(state, "on" if state else "off")
    elif np == 1:
        arg = args[0].lower()
        try:
            if arg == "on":
                speaker.fixed_volume = True
            elif arg == "off":
                speaker.fixed_volume = False
            else:
                parameter_type_error(action, "on|off")
                return False
        except SoCoUPnPException:
            error_report(
                "Fixed Volume feature not supported by '{}'".format(speaker.player_name)
            )
            return False
    return True


@zero_or_one_parameter
def trueplay(speaker, action, args, soco_function, use_local_speaker_list):
    """Enable or disable whether a Trueplay profile is enabled"""
    np = len(args)
    if np == 0:
        state = bool(speaker.trueplay)
        report(state, "on" if state else "off")
    elif np == 1:
        arg = args[0].lower()
        try:
            if arg == "on":
                speaker.trueplay = True
            elif arg == "off":
                speaker.trueplay = False
            else:
                parameter_type_error(action, "on|off")
                return False
        except SoCoUPnPException:
            error_report(
                "No Trueplay profile available for '{}' (or Trueplay not supported)".format(
                    speaker.player_name
                )
            )
            return False
    return True


@zero_parameters
def groupstatus(speaker, action, args, soco_function, use_local_speaker_list):
    """Determine the grouped/paired/bonded status of a speaker."""

    visible_speakers = False
    invisible_speakers = False
    coordinator = None

    for grouped_speaker in speaker.group.members:
        if speaker is grouped_speaker:
            continue
        if grouped_speaker.is_visible:
            visible_speakers = True
        if not grouped_speaker.is_visible:
            invisible_speakers = True
        if grouped_speaker.is_coordinator:
            coordinator = grouped_speaker
    if coordinator is None:
        coordinator = speaker.group.coordinator

    logging.info(
        "Visible = {}, Coordinator = {}, Speakers in Group = {}, Other Visible Speakers"
        " = {}, Other Invisible Speakers = {}".format(
            speaker.is_visible,
            speaker.is_coordinator,
            len(speaker.group.members),
            visible_speakers,
            invisible_speakers,
        )
    )

    members = speaker.group.members
    # A bonded speaker is hidden, and has the name of the visible one. Hidden
    # speakers in the group can also belong to other rooms.
    bonded = not speaker.is_visible or any(
        not m.is_visible and m.player_name == speaker.player_name for m in members
    )

    if json_mode():
        report({
            "grouped": len([m for m in members if m.is_visible]) > 1,
            "bonded": bonded,
            "is_coordinator": speaker.is_coordinator,
            "coordinator": coordinator.player_name,
            "coordinator_ip": speaker_address(coordinator),
        })
        return True

    if len(speaker.group.members) == 1:
        print("Standalone")

    if speaker.is_visible and speaker.is_coordinator and bonded:
        print("Paired or bonded, coordinator")

    if not speaker.is_visible:
        print(
            "Paired or bonded, not coordinator [coordinator = {} @ {}]".format(
                coordinator.player_name, speaker_address(coordinator)
            )
        )

    if speaker.is_visible and speaker.is_coordinator and visible_speakers:
        print("Grouped, coordinator")

    if speaker.is_visible and not speaker.is_coordinator:
        print(
            "Grouped, not coordinator [coordinator = {} @ {}]".format(
                coordinator.player_name, speaker_address(coordinator)
            )
        )

    return True


@zero_parameters
def pauseplay(speaker, action, args, soco_function, use_local_speaker_list):
    """Invert a STOPPED or PAUSED STATE."""

    state = speaker.get_current_transport_info()["current_transport_state"]
    logging.info("Speaker '{}' is in a '{}' state".format(speaker.player_name, state))

    if state in ["PLAYING"]:
        try:
            logging.info("Trying 'pause'")
            speaker.pause()
        except SoCoUPnPException:
            logging.info("'Pause' failed ... using 'stop'")
            speaker.stop()

    elif state in ["STOPPED", "PAUSED_PLAYBACK"]:
        logging.info("Trying 'play'")
        speaker.play()

    return True


@zero_parameters
def available_actions(speaker, action, args, soco_function, use_local_speaker_list):
    """Determine the currently available playback control options."""
    options = speaker.available_actions
    report(options, "Currently available playback actions: {}".format(options))
    return True


@zero_parameters
def end_control_session(speaker, action, args, soco_function, use_local_speaker_list):
    """Ends a direct control session (e.g., Spotify Connect)."""
    try:
        speaker.end_direct_control_session()
    except SoCoUPnPException:
        error_report("Invalid operation")
        return False
    return True


@zero_parameters
def wait_end_track(speaker, action, args, soco_function, use_local_speaker_list):
    """Wait for the end of the current track, or until playback stops/pauses."""

    try:
        sub = speaker.avTransport.subscribe(auto_renew=True)
        logging.info(
            "Subscribing to transport events from {}".format(speaker.player_name)
        )
        remember_event_sub(sub)
    except Exception as e:
        error_report("Exception {}".format(e))
        return False

    initial_title = None
    initial_duration = None
    initial_radio_show = None

    while True:
        try:
            event = sub.events.get(timeout=1.0)
            logging.info("Transport event received")

            if event.variables["transport_state"] not in ["PLAYING", "TRANSITIONING"]:
                logging.info("Speaker is not playing")
                event_unsubscribe(sub)
                forget_event_sub(sub)
                return True

            if initial_title is None:
                track_info = speaker.get_current_track_info()
                initial_title = track_info.pop("title", None)
                initial_duration = track_info.pop("duration", None)
                try:
                    initial_radio_show = event.variables[
                        "current_track_meta_data"
                    ].radio_show
                except AttributeError:
                    pass
                logging.info(
                    "Initial title = '{}', initial duration = '{}', initial radio show"
                    " = '{}'".format(
                        initial_title, initial_duration, initial_radio_show
                    )
                )

            else:
                track_info = speaker.get_current_track_info()
                current_title = track_info.pop("title", None)
                current_duration = track_info.pop("duration", None)
                try:
                    current_radio_show = event.variables[
                        "current_track_meta_data"
                    ].radio_show
                except AttributeError:
                    current_radio_show = None
                logging.info(
                    "Current title = '{}', current duration = '{}', current radio show"
                    " = '{}'".format(
                        current_title, current_duration, current_radio_show
                    )
                )
                # Check whether track title, duration or radio show name have changed
                if (
                    current_title != initial_title
                    or current_duration != initial_duration
                    or current_radio_show != initial_radio_show
                ):
                    logging.info("Track/show has changed")
                    logging.info("Unsubscribing from events")
                    event_unsubscribe(sub)
                    forget_event_sub(sub)
                    return True
        except Exception:
            pass


@zero_parameters
def get_uri(speaker, action, args, soco_function, use_local_speaker_list):
    track_info = speaker.get_current_track_info()
    report(track_info["uri"] or None, track_info["uri"])
    return True


@zero_parameters
def get_channel(speaker, action, args, soco_function, use_local_speaker_list):
    media_info = speaker.get_current_media_info()
    report(media_info["channel"] or None, str(media_info["channel"]))
    return True


def _is_queue_position(arg):
    """Return True if arg is a recognised queue insertion position."""
    try:
        int(arg)
        return True
    except ValueError:
        return arg.lower() in {"first", "start", "next", "play_next", "last", "end"}


@one_or_more_parameters
def add_sharelink_to_queue(
    speaker, action, args, soco_function, use_local_speaker_list
):
    share_link = ShareLinkPlugin(speaker)

    # If the last arg is not a sharelink, treat it as a queue position
    if len(args) > 1 and _is_queue_position(args[-1]):
        uris = args[:-1]
        first_position = get_queue_insertion_position(speaker, args[-1], action)
    else:
        uris = args
        first_position = None  # will use queue_size + 1 for each

    # Validate all URIs before adding any
    for uri in uris:
        if not share_link.is_share_link(uri):
            error_report("Invalid sharelink: '{}'".format(uri))
            return False

    first_queue_position = None
    for uri in uris:
        position = (
            first_position if first_queue_position is None else speaker.queue_size + 1
        )
        if position is None:
            position = speaker.queue_size + 1
        try:
            queue_position = share_link.add_share_link_to_queue(uri, position)
            if first_queue_position is None:
                first_queue_position = queue_position
                save_queue_insertion_position(queue_position)
        except SoCoUPnPException as e:
            error_report("Unable to add sharelink to queue: {}".format(e))
            return False

    report(first_queue_position)
    return True


@one_or_more_parameters
def play_sharelink(speaker, action, args, soco_function, use_local_speaker_list):
    share_link = ShareLinkPlugin(speaker)

    # If the last arg is not a sharelink, treat it as a queue position
    if len(args) > 1 and _is_queue_position(args[-1]):
        uris = args[:-1]
        first_position = get_queue_insertion_position(speaker, args[-1], action)
    else:
        uris = args
        first_position = None  # will use queue_size + 1 for each

    # Validate all URIs before adding any
    for uri in uris:
        if not share_link.is_share_link(uri):
            error_report("Invalid sharelink: '{}'".format(uri))
            return False

    first_queue_position = None
    for uri in uris:
        position = (
            first_position if first_queue_position is None else speaker.queue_size + 1
        )
        if position is None:
            position = speaker.queue_size + 1
        try:
            queue_position = share_link.add_share_link_to_queue(uri, position)
            if first_queue_position is None:
                first_queue_position = queue_position
                save_queue_insertion_position(queue_position)
        except SoCoUPnPException as e:
            error_report("Unable to play sharelink: {}".format(e))
            return False

    if first_queue_position is None:
        error_report("No sharelinks to play")
        return False
    speaker.play_from_queue(first_queue_position - 1)
    return True


@zero_parameters
def reboot_count(speaker, action, args, soco_function, use_local_speaker_list):
    report(speaker.boot_seqnum)
    return True


# How long to wait for a speaker to come back with its new software version
# after an update, and how often to check
UPDATE_CONFIRM_TIMEOUT = 300
UPDATE_CONFIRM_INTERVAL = 5


def _get_update_status(speaker, cached_only=False):
    """
    Get a speaker's software update status, reporting any error.

    Returns the UpdateStatus, or None if there's an error.
    """
    try:
        status = speaker.check_for_update(cached_only=cached_only)
    except AttributeError:
        error_report("Software updates require SoCo v0.33.0 or later")
        return None
    except Exception as e:
        error_report(
            "Unable to check for a software update for '{}': {}".format(
                speaker.player_name, e
            )
        )
        return None
    if status is None:
        error_report(
            "Speaker '{}' did not provide software update information".format(
                speaker.player_name
            )
        )
    return status


@zero_or_one_parameter
def update_status(speaker, action, args, soco_function, use_local_speaker_list):
    if len(args) == 1 and args[0].lower() != "cached":
        parameter_type_error(action, "'cached' (optional)")
        return False
    status = _get_update_status(speaker, cached_only=len(args) == 1)
    if status is None:
        return False
    if json_mode():
        report({
            "installed_version": status.installed_version,
            "latest_version": status.latest_version,
            "update_available": bool(status.update_available),
        })
        return True
    print("Installed version: {}".format(status.installed_version))
    print("Latest version:    {}".format(status.latest_version))
    print("Update available:  {}".format("yes" if status.update_available else "no"))
    return True


def _confirm_update(speaker, version):
    """
    Wait for a speaker to come back after an update, and check its version.
    """
    deadline = time.monotonic() + UPDATE_CONFIRM_TIMEOUT
    installed = None
    while True:
        try:
            installed = speaker.get_speaker_info(
                refresh=True, timeout=UPDATE_CONFIRM_INTERVAL
            )["software_version"]
            if installed == version:
                print("Updated to version {}".format(version))
                return True
        except Exception as e:
            logging.info("Speaker not yet available after update: {}".format(e))
        if time.monotonic() >= deadline:
            break
        time.sleep(UPDATE_CONFIRM_INTERVAL)

    if installed is None:
        error_report(
            "Speaker '{}' did not come back after the update".format(
                speaker.player_name
            )
        )
    else:
        error_report(
            "Speaker '{}' reports version {}, not {}".format(
                speaker.player_name, installed, version
            )
        )
    return False


@zero_or_one_parameter
def update(speaker, action, args, soco_function, use_local_speaker_list):
    if len(args) == 1 and args[0].lower() != "nowait":
        parameter_type_error(action, "'nowait' (optional)")
        return False
    wait = len(args) == 0

    status = _get_update_status(speaker)
    if status is None:
        return False
    if not status.update_available:
        print(
            "Speaker '{}' is up to date (version {})".format(
                speaker.player_name, status.installed_version
            )
        )
        return True

    from soco.update import SoftwareUpdateError, monitor_update  # type: ignore

    try:
        speaker.begin_software_update(status.update_url)
    except Exception as e:
        error_report(
            "Unable to start the software update for '{}': {}".format(
                speaker.player_name, e
            )
        )
        return False
    print(
        "Updating '{}' from version {} to {}".format(
            speaker.player_name, status.installed_version, status.latest_version
        ),
        flush=True,
    )

    if not wait:
        return True
    if not status.supports_progress:
        print("This speaker does not report update progress", flush=True)
        return _confirm_update(speaker, status.latest_version)

    # Report each phase, and progress in steps of 10%
    last_reported = None
    try:
        for progress in monitor_update(speaker.ip_address):
            reported = (progress.phase, progress.percent // 10)
            if reported != last_reported:
                last_reported = reported
                print(
                    "{:<12}{:>3}%".format(progress.phase, progress.percent), flush=True
                )
    except SoftwareUpdateError as e:
        error_report(
            "Software update of '{}' failed: {}".format(speaker.player_name, e)
        )
        return False
    except OSError as e:
        # The update carries on if progress monitoring fails
        logging.info("Unable to monitor update progress: {}".format(e))

    return _confirm_update(speaker, status.latest_version)


@zero_parameters
def switch_to_tv(speaker, action, args, soco_function, use_local_speaker_list):
    if speaker.is_soundbar:
        speaker.switch_to_tv()
        return True

    error_report("Speaker '{}' is not a soundbar".format(speaker.player_name))
    return False


@zero_parameters
def audio_format(speaker, action, args, soco_function, use_local_speaker_list):
    if speaker.is_soundbar:
        audio_format = speaker.soundbar_audio_input_format
        if audio_format is None:
            report(None, "No audio format information is available")
        else:
            report(audio_format)
        return True

    error_report("Speaker '{}' is not a soundbar".format(speaker.player_name))
    return False


@zero_parameters
def mic_enabled(
    speaker: soco.SoCo, action, args, soco_function, use_local_speaker_list
):
    if speaker.mic_enabled is None:
        error_report(
            "Speaker '{}' has no microphone, or voice services are not enabled".format(
                speaker.player_name
            )
        )
        return False

    report(speaker.mic_enabled)
    return True


@zero_or_one_parameter
def tv_audio_delay(speaker, action, args, soco_function, use_local_speaker_list):
    if not speaker.is_soundbar:
        error_report("Speaker '{}' has no TV input".format(speaker.player_name))
        return False

    if len(args) == 0:
        report(speaker.audio_delay)
        return True
    else:
        try:
            speaker.audio_delay = int(args[0])
            return True
        except ValueError:
            error_report("TV audio delay must be an integer from 0 to 5")
            return False


@one_parameter
def group_volume_equalise(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        vol = int(args[0])
        if not (0 <= vol <= 100):
            raise ValueError
    except ValueError:
        parameter_type_error(action, "integer 0 to 100")
        return False

    for member in speaker.group.members:
        if member.is_visible:
            member.volume = vol
            logging.info(
                "Setting volume of speaker '{}' to {}".format(member.player_name, vol)
            )
    return True


@zero_parameters
def ungroup_all_in_group(speaker, action, args, soco_function, use_local_speaker_list):
    for member in speaker.group.members:
        if member.is_visible:
            if member.is_coordinator:
                logging.info(
                    "Not ungrouping coordinator speaker '{}'".format(member.player_name)
                )
            else:
                member.unjoin()
                logging.info("Ungrouped speaker '{}'".format(member.player_name))
    return True


def _scene_name(action, args):
    name = args[0].strip()
    if not name:
        parameter_type_error(action, "a scene name")
    return name


def _scene_not_found(name):
    error_report("Scene '{}' not found".format(name))
    return False


@one_parameter
def save_scene(speaker, action, args, soco_function, use_local_speaker_list):
    name = _scene_name(action, args)
    if not name:
        return False
    scenes.store_scene(speaker.household_id, scenes.capture(speaker, name))
    return True


@one_parameter
def apply_scene(speaker, action, args, soco_function, use_local_speaker_list):
    name = _scene_name(action, args)
    if not name:
        return False
    scene = scenes.find_scene(speaker.household_id, name)
    if scene is None:
        return _scene_not_found(name)
    problems = scenes.apply(speaker, scene)
    if problems:
        error_report(
            "Scene '{}' was only partly applied: {}".format(
                scene.name, "; ".join(problems)
            )
        )
        return False
    return True


@zero_parameters
def list_scenes(speaker, action, args, soco_function, use_local_speaker_list):
    saved = scenes.load_scenes(speaker.household_id)
    for name in scenes.damaged_scenes(speaker.household_id):
        print(
            "Warning: scene '{}' in the scenes file '{}' is damaged; correct it or"
            " delete it".format(name, scenes.SCENES_FILE),
            file=sys.stderr,
            flush=True,
        )
    if json_mode():
        report([scenes.scene_to_dict(scene) for scene in saved])
    elif saved:
        print()
        print("\n\n".join(scenes.scene_to_text(scene) for scene in saved))
        print()
    return True


@one_parameter
def delete_scene(speaker, action, args, soco_function, use_local_speaker_list):
    name = _scene_name(action, args)
    if not name:
        return False
    if not scenes.remove_scene(speaker.household_id, name):
        return _scene_not_found(name)
    return True


@zero_or_one_parameter
def sub_gain(speaker, action, args, soco_function, use_local_speaker_list):
    if speaker.sub_gain is None:
        error_report("Speaker '{}' doesn't include a Sub".format(speaker.player_name))
        return False
    if len(args) == 0:
        report(speaker.sub_gain)
        return True
    try:
        gain = int(args[0])
        if not -15 <= gain <= 15:
            raise ValueError
        speaker.sub_gain = gain
        return True
    except ValueError:
        error_report("Sub gain must be an integer between -15 and 15")
        return False


@zero_or_one_parameter
def sub_crossover(speaker, action, args, soco_function, use_local_speaker_list):
    crossover = speaker.sub_crossover
    if crossover is None:
        error_report(
            "Speaker '{}' isn't a Sonos Amp, so has no Sub crossover setting".format(
                speaker.player_name
            )
        )
        return False
    if len(args) == 0:
        report(crossover)
        return True
    try:
        frequency = int(args[0])
        if not 50 <= frequency <= 110:
            raise ValueError
    except ValueError:
        error_report("Sub crossover must be an integer between 50 and 110 (Hz)")
        return False
    speaker.sub_crossover = frequency
    return True


@zero_or_one_parameter
def volume_limit(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        # Without the property, setting it would appear to work but do nothing
        limit = getattr(speaker, "volume_limit", None)
    except SoCoUPnPException as e:
        logging.info("Reading the volume limit failed: {}".format(e))
        error_report(
            "Speaker '{}' doesn't support a volume limit".format(speaker.player_name)
        )
        return False
    if limit is None:
        error_report("Action '{}' requires SoCo v0.34.0 or later".format(action))
        return False
    if len(args) == 0:
        report(limit)
        return True
    try:
        limit = int(args[0])
        if not 1 <= limit <= 100:
            raise ValueError
    except ValueError:
        error_report("Volume limit must be an integer between 1 and 100")
        return False
    speaker.volume_limit = limit
    return True


@zero_or_one_parameter
def speech_enhance_level(speaker, action, args, soco_function, use_local_speaker_list):
    level = speaker.speech_enhance_level
    if level is None:
        error_report(
            "Speaker '{}' doesn't support speech enhancement levels".format(
                speaker.player_name
            )
        )
        return False
    if len(args) == 0:
        report(level)
        return True
    try:
        level = int(args[0])
        if not 0 <= level <= 4:
            raise ValueError
    except ValueError:
        error_report("Speech enhancement level must be an integer between 0 and 4")
        return False
    speaker.speech_enhance_level = level
    return True


@one_parameter
def set_queue_position(speaker, action, args, soco_function, use_local_speaker_list):
    try:
        qp = int(args[0])
    except ValueError:
        parameter_type_error(action, "integer")
        return False
    if 1 <= qp <= speaker.queue_size:
        speaker.stop()
        speaker.play_from_queue(index=qp - 1, start=False)
    else:
        error_report(
            "Queue position '{}' is out of range (queue length = {})".format(
                qp, speaker.queue_size
            )
        )
        return False
    return True


@zero_or_one_parameter
def surround_volume(speaker, action, args, soco_function, use_local_speaker_list):
    if getattr(speaker, soco_function) is None:
        error_report(
            "Speaker '{}' doesn't include surround speakers".format(speaker.player_name)
        )
        return False
    if len(args) == 0:
        report(getattr(speaker, soco_function))
        return True
    try:
        gain = int(args[0])
        if not -15 <= gain <= 15:
            raise ValueError
        setattr(speaker, soco_function, gain)
        return True
    except ValueError:
        error_report("Argument must be an integer between -15 and 15")
        return False


@one_parameter
def process_wait_action(speaker, action, args, soco_function, use_local_speaker_list):
    sequence = [action, args[0]]
    logging.info("Processing wait: {}".format(sequence))
    process_wait(sequence)
    return True


def process_action(speaker, action, args, use_local_speaker_list=False) -> bool:
    action = action.lower()
    sonos_function = actions.get(action, None)
    if sonos_function:
        json_output.set_action(action)
        if json_output.json_mode() and action in json_output.REFUSED_ACTIONS:
            error_report(json_output.refused_message(action))
            return False
        if sonos_function.switch_to_coordinator:
            if not speaker.is_coordinator:
                speaker = speaker.group.coordinator
                logging.info(
                    "Switching to coordinator speaker '{}'".format(speaker.player_name)
                )
        return sonos_function.processing_function(
            speaker,
            action,
            args,
            sonos_function.soco_function,
            use_local_speaker_list,
        )
    return False


class SonosFunction:
    """Maps actions into processing functions."""

    def __init__(self, function, soco_function=None, switch_to_coordinator=False):
        self._function = function
        self._soco_function = soco_function
        self._switch_to_coordinator = switch_to_coordinator

    @property
    def processing_function(self):
        return self._function

    @property
    def soco_function(self):
        return self._soco_function

    @property
    def switch_to_coordinator(self):
        return self._switch_to_coordinator


def get_actions(
    include_loop_actions=True,
    include_wait_actions=False,
    include_track_follow_actions=True,
):
    action_list = list(actions.keys())
    if include_loop_actions:
        loop_actions = [
            "loop",
            "loop_until",
            "loop_for",
            "loop_to_start",
        ]
        action_list += loop_actions
    if include_wait_actions:
        wait_actions = ["wait", "wait_for", "wait_until"]
        action_list += wait_actions
    if include_track_follow_actions:
        action_list += ["track_follow", "tf", "track_follow_compact", "tfc"]
    return sorted(action_list)


def list_actions(
    include_loop_actions=True,
    include_wait_actions=False,
    include_track_follow_actions=True,
):
    action_list = get_actions(
        include_loop_actions=include_loop_actions,
        include_wait_actions=include_wait_actions,
        include_track_follow_actions=include_track_follow_actions,
    )

    longest_command = len(max(action_list, key=len))
    item_spacing = longest_command + 2
    try:
        items_per_line = get_terminal_size().columns // item_spacing
    except OSError:
        logging.info("Can't determine terminal width; printing simple list")
        action_list = sorted(action_list)
        for action in action_list:
            print(action)
        return

    action_list = sorted(action_list, reverse=True)

    current_line_position = 1
    while True:
        try:
            command = action_list.pop()
        except IndexError:
            break
        if current_line_position == items_per_line:
            ending = "\n"
            current_line_position = 1
        else:
            ending = " " * (item_spacing - len(command))
            current_line_position += 1
        print(command, end=ending)
    if current_line_position != 1:
        print()


# Actions and associated processing functions
actions = {
    "mute": SonosFunction(on_off_action, "mute"),
    "cross_fade": SonosFunction(on_off_action, "cross_fade"),
    "crossfade": SonosFunction(on_off_action, "cross_fade"),
    "fade": SonosFunction(on_off_action, "cross_fade"),
    "loudness": SonosFunction(on_off_action, "loudness"),
    "status_light": SonosFunction(on_off_action, "status_light"),
    "light": SonosFunction(on_off_action, "status_light"),
    "night_mode": SonosFunction(on_off_action, "night_mode"),
    "night": SonosFunction(on_off_action, "night_mode"),
    "dialog_mode": SonosFunction(on_off_action, "dialog_mode"),
    "dialog": SonosFunction(on_off_action, "dialog_mode"),
    "dialogue_mode": SonosFunction(on_off_action, "dialog_mode"),
    "dialogue": SonosFunction(on_off_action, "dialog_mode"),
    "play": SonosFunction(no_args_no_output, "play", True),
    "start": SonosFunction(no_args_no_output, "play", True),
    "stop": SonosFunction(no_args_no_output, "stop", True),
    "pause": SonosFunction(no_args_no_output, "pause", True),
    "next": SonosFunction(no_args_no_output, "next", True),
    "previous": SonosFunction(no_args_no_output, "previous", True),
    "prev": SonosFunction(no_args_no_output, "previous", True),
    "list_queue": SonosFunction(list_queue, "get_queue", True),
    "lq": SonosFunction(list_queue, "get_queue", True),
    "queue": SonosFunction(list_queue, "get_queue", True),
    "q": SonosFunction(list_queue, "get_queue", True),
    "list_playlists": SonosFunction(list_numbered_things, "get_sonos_playlists"),
    "playlists": SonosFunction(list_numbered_things, "get_sonos_playlists"),
    "lp": SonosFunction(list_numbered_things, "get_sonos_playlists"),
    "list_favourites": SonosFunction(list_favourites, ""),
    "list_favorites": SonosFunction(list_favourites, ""),
    "list_favs": SonosFunction(list_favourites, ""),
    "lf": SonosFunction(list_favourites, ""),
    "volume": SonosFunction(volume_actions, "volume"),
    "vol": SonosFunction(volume_actions, "volume"),
    "v": SonosFunction(volume_actions, "volume"),
    "group_volume": SonosFunction(volume_actions, "group_volume"),
    "group_vol": SonosFunction(volume_actions, "group_volume"),
    "gv": SonosFunction(volume_actions, "group_volume"),
    "ramp_to_volume": SonosFunction(volume_actions, "ramp_to_volume"),
    "ramp": SonosFunction(volume_actions, "ramp_to_volume"),
    "relative_volume": SonosFunction(relative_volume, "relative_volume"),
    "rel_vol": SonosFunction(relative_volume, "relative_volume"),
    "rv": SonosFunction(relative_volume, "relative_volume"),
    "group_relative_volume": SonosFunction(relative_volume, "group_relative_volume"),
    "group_rel_vol": SonosFunction(relative_volume, "group_relative_volume"),
    "grv": SonosFunction(relative_volume, "group_relative_volume"),
    "track": SonosFunction(track, "", True),
    "play_mode": SonosFunction(playback_mode, "play_mode", True),
    "mode": SonosFunction(playback_mode, "play_mode", True),
    "playback_state": SonosFunction(
        transport_state, "get_current_transport_info", True
    ),
    "playback": SonosFunction(transport_state, "get_current_transport_info", True),
    "state": SonosFunction(transport_state, "get_current_transport_info", True),
    "status": SonosFunction(transport_state, "get_current_transport_info", True),
    "play_favourite": SonosFunction(play_favourite, "play_favorite", True),
    "play_favorite": SonosFunction(play_favourite, "play_favorite", True),
    "favourite": SonosFunction(play_favourite, "play_favorite", True),
    "favorite": SonosFunction(play_favourite, "play_favorite", True),
    "play_fav": SonosFunction(play_favourite, "play_favorite", True),
    "fav": SonosFunction(play_favourite, "play_favorite", True),
    "pf": SonosFunction(play_favourite, "play_favorite", True),
    "play_uri": SonosFunction(play_uri, "play_uri", True),
    "uri": SonosFunction(play_uri, "play_uri", True),
    "pu": SonosFunction(play_uri, "play_uri", True),
    "sleep_timer": SonosFunction(sleep_timer, "sleep_timer", True),
    "sleep": SonosFunction(sleep_timer, "sleep_timer", True),
    "group": SonosFunction(group_or_pair, "join"),
    "g": SonosFunction(group_or_pair, "join"),
    "multi_group": SonosFunction(multi_group, "join"),
    "mg": SonosFunction(multi_group, "join"),
    "ungroup": SonosFunction(no_args_no_output, "unjoin"),
    "ug": SonosFunction(no_args_no_output, "unjoin"),
    "u": SonosFunction(no_args_no_output, "unjoin"),
    "party_mode": SonosFunction(no_args_no_output, "partymode"),
    "party": SonosFunction(no_args_no_output, "partymode"),
    "ungroup_all": SonosFunction(operate_on_all, "unjoin"),
    "zones": SonosFunction(zones, "zones"),
    "all_zones": SonosFunction(zones, "zones"),
    "rooms": SonosFunction(zones, "zones"),
    "all_rooms": SonosFunction(zones, "zones"),
    "visible_zones": SonosFunction(zones, "zones"),
    "visible_rooms": SonosFunction(zones, "zones"),
    "play_from_queue": SonosFunction(play_from_queue, "play_from_queue", True),
    "play_queue": SonosFunction(play_from_queue, "play_from_queue", True),
    "pfq": SonosFunction(play_from_queue, "play_from_queue", True),
    "pq": SonosFunction(play_from_queue, "play_from_queue", True),
    "remove_from_queue": SonosFunction(remove_from_queue, "remove_from_queue", True),
    "rfq": SonosFunction(remove_from_queue, "remove_from_queue", True),
    "rq": SonosFunction(remove_from_queue, "remove_from_queue", True),
    "move_in_queue": SonosFunction(move_in_queue, "move_in_queue", True),
    "miq": SonosFunction(move_in_queue, "move_in_queue", True),
    "reorder_queue": SonosFunction(reorder_queue, "reorder_queue", True),
    "roq": SonosFunction(reorder_queue, "reorder_queue", True),
    "clear_queue": SonosFunction(no_args_no_output, "clear_queue", True),
    "cq": SonosFunction(no_args_no_output, "clear_queue", True),
    "group_mute": SonosFunction(on_off_action, "group_mute"),
    "save_queue": SonosFunction(save_queue, "create_sonos_playlist_from_queue", True),
    "sq": SonosFunction(save_queue, "create_sonos_playlist_from_queue", True),
    "create_playlist_from_queue": SonosFunction(
        save_queue, "create_sonos_playlist_from_queue", True
    ),
    "queue_length": SonosFunction(no_args_one_output, "queue_size", True),
    "ql": SonosFunction(no_args_one_output, "queue_size", True),
    "add_playlist_to_queue": SonosFunction(playlist_operations, "add_to_queue", True),
    "add_pl_to_queue": SonosFunction(playlist_operations, "add_to_queue", True),
    "queue_playlist": SonosFunction(playlist_operations, "add_to_queue", True),
    "apq": SonosFunction(playlist_operations, "add_to_queue", True),
    "pause_all": SonosFunction(operate_on_all, "pause"),
    "seek": SonosFunction(seek, "seek", True),
    "seek_to": SonosFunction(seek, "seek", True),
    "seek_forward": SonosFunction(seek_forward, "seek_forward", True),
    "sf": SonosFunction(seek_forward, "seek_forward", True),
    "seek_back": SonosFunction(seek_back, "seek_back", True),
    "sb": SonosFunction(seek_back, "seek_back", True),
    "line_in": SonosFunction(line_in, ""),
    "cue_line_in": SonosFunction(cue_line_in, ""),
    "bass": SonosFunction(eq, "bass"),
    "treble": SonosFunction(eq, "treble"),
    "balance": SonosFunction(balance, "balance"),
    "reindex": SonosFunction(reindex, "start_library_update"),
    "reindex_time": SonosFunction(speaker_settings.reindex_time, "", False),
    "add_library_share": SonosFunction(speaker_settings.add_library_share, "", False),
    "features": SonosFunction(speaker_settings.features, "", False),
    "info": SonosFunction(info, "get_info"),
    "groups": SonosFunction(groups, "groups"),
    "pair": SonosFunction(group_or_pair, "create_stereo_pair"),
    "unpair": SonosFunction(no_args_no_output, "separate_stereo_pair"),
    "add_satellite_speakers": SonosFunction(
        add_satellite_speakers, "add_satellite_speakers"
    ),
    "add_satellites": SonosFunction(add_satellite_speakers, "add_satellite_speakers"),
    "separate_satellite_speakers": SonosFunction(
        no_args_no_output, "separate_satellite_speakers"
    ),
    "separate_satellites": SonosFunction(
        no_args_no_output, "separate_satellite_speakers"
    ),
    "delete_playlist": SonosFunction(
        playlist_operations, "remove_sonos_playlist", True
    ),
    "remove_playlist": SonosFunction(
        playlist_operations, "remove_sonos_playlist", True
    ),
    "clear_playlist": SonosFunction(playlist_operations, "clear_sonos_playlist", True),
    "create_playlist": SonosFunction(playlist_operations, "create_sonos_playlist"),
    "auq": SonosFunction(add_uri_to_queue, "", True),
    "remove_from_playlist": SonosFunction(
        remove_from_playlist, "remove_from_sonos_playlist", True
    ),
    "rfp": SonosFunction(remove_from_playlist, "remove_from_sonos_playlist", True),
    "move_in_playlist": SonosFunction(move_in_playlist, "", True),
    "mip": SonosFunction(move_in_playlist, "", True),
    "favorite_radio_stations": SonosFunction(
        list_numbered_things, "get_favorite_radio_stations"
    ),
    "favourite_radio_stations": SonosFunction(
        list_numbered_things, "get_favorite_radio_stations"
    ),
    "frs": SonosFunction(list_numbered_things, "get_favorite_radio_stations"),
    "lfrs": SonosFunction(list_numbered_things, "get_favorite_radio_stations"),
    "play_favourite_radio_station": SonosFunction(
        play_favourite_radio, "play_uri", True
    ),
    "play_favorite_radio_station": SonosFunction(
        play_favourite_radio, "play_uri", True
    ),
    "pfrs": SonosFunction(play_favourite_radio, "play_uri", True),
    # "tracks": SonosFunction(list_numbered_things, "get_tracks"),
    "libraries": SonosFunction(list_libraries, "list_library_shares"),
    "shares": SonosFunction(list_libraries, "list_library_shares"),
    "sysinfo": SonosFunction(system_info, ""),
    "sleep_at": SonosFunction(sleep_at, "", True),
    "add_favourite_to_queue": SonosFunction(
        add_favourite_to_queue, "add_to_queue", True
    ),
    "add_favorite_to_queue": SonosFunction(
        add_favourite_to_queue, "add_to_queue", True
    ),
    "add_fav_to_queue": SonosFunction(add_favourite_to_queue, "add_to_queue", True),
    "afq": SonosFunction(add_favourite_to_queue, "add_to_queue", True),
    "list_playlist_tracks": SonosFunction(list_playlist_tracks, "list_tracks"),
    "lpt": SonosFunction(list_playlist_tracks, "list_tracks"),
    "list_all_playlist_tracks": SonosFunction(list_all_playlist_tracks, ""),
    "lapt": SonosFunction(list_all_playlist_tracks, ""),
    "wait_stop": SonosFunction(wait_stop, "", True),
    "wait_start": SonosFunction(wait_start, "", True),
    "wait_stopped_for": SonosFunction(wait_stopped_for, "", True),
    "wsf": SonosFunction(wait_stopped_for, "", True),
    "if_stopped": SonosFunction(if_stopped_or_playing, ""),
    "if_playing": SonosFunction(if_stopped_or_playing, ""),
    "if_coordinator": SonosFunction(if_coordinator, ""),
    "if_not_coordinator": SonosFunction(if_coordinator, ""),
    "if_queue": SonosFunction(if_queue, ""),
    "if_no_queue": SonosFunction(if_queue, ""),
    "if_muted": SonosFunction(if_muted, ""),
    "if_not_muted": SonosFunction(if_muted, ""),
    "wait": SonosFunction(process_wait_action, ""),
    "wait_for": SonosFunction(process_wait_action, ""),
    "wait_until": SonosFunction(process_wait_action, ""),
    "search_library": SonosFunction(search_library, ""),
    "sl": SonosFunction(search_library, ""),
    "search_artists": SonosFunction(search_artists, ""),
    "search_artist": SonosFunction(search_artists, ""),
    "sart": SonosFunction(search_artists, ""),
    "search_albums": SonosFunction(search_albums, ""),
    "search_album": SonosFunction(search_albums, ""),
    "salb": SonosFunction(search_albums, ""),
    "search_tracks": SonosFunction(search_tracks, ""),
    "search_track": SonosFunction(search_tracks, ""),
    "st": SonosFunction(search_tracks, ""),
    "tracks_in_album": SonosFunction(tracks_in_album, ""),
    "tia": SonosFunction(tracks_in_album, ""),
    "lta": SonosFunction(tracks_in_album, ""),
    "list_albums": SonosFunction(list_albums, ""),
    "albums": SonosFunction(list_albums, ""),
    "list_artists": SonosFunction(list_artists, ""),
    "artists": SonosFunction(list_artists, ""),
    "queue_album": SonosFunction(queue_album, "", True),
    "qa": SonosFunction(queue_album, "", True),
    "queue_track": SonosFunction(queue_track, "", True),
    "qt": SonosFunction(queue_track, "", True),
    "cue_favourite": SonosFunction(cue_favourite, "", True),
    "cue_favorite": SonosFunction(cue_favourite, "", True),
    "cue_fav": SonosFunction(cue_favourite, "", True),
    "cf": SonosFunction(cue_favourite, "", True),
    "transfer_playback": SonosFunction(transfer_playback, "", True),
    "transfer_to": SonosFunction(transfer_playback, "", True),
    "transfer": SonosFunction(transfer_playback, "", True),
    "shuffle": SonosFunction(shuffle, "", True),
    "sh": SonosFunction(shuffle, "", True),
    "repeat": SonosFunction(repeat, "", True),
    "rpt": SonosFunction(repeat, "", True),
    "remove_current_track_from_queue": SonosFunction(
        remove_current_track_from_queue, "", True
    ),
    "rctfq": SonosFunction(remove_current_track_from_queue, "", True),
    "remove_last_track_from_queue": SonosFunction(
        remove_last_track_from_queue, "", True
    ),
    "rltfq": SonosFunction(remove_last_track_from_queue, "", True),
    "queue_position": SonosFunction(queue_position, "", True),
    "qp": SonosFunction(queue_position, "", True),
    "last_search": SonosFunction(last_search, "", True),
    "ls": SonosFunction(last_search, "", True),
    "queue_search_results": SonosFunction(queue_search_results, "", True),
    "qsr": SonosFunction(queue_search_results, "", True),
    "queue_search_result_number": SonosFunction(
        queue_search_results, "", True
    ),  # Legacy
    "queue_search_number": SonosFunction(queue_search_results, "", True),  # Legacy
    "qsn": SonosFunction(queue_search_results, "", True),  # Legacy
    "queue_multiple_search_results": SonosFunction(
        queue_search_results, "", True
    ),  # Legacy
    "qmsr": SonosFunction(queue_search_results, "", True),  # Legacy
    "cue_favourite_radio_station": SonosFunction(cue_favourite_radio_station, "", True),
    "cue_favorite_radio_station": SonosFunction(cue_favourite_radio_station, "", True),
    "cfrs": SonosFunction(cue_favourite_radio_station, "", True),
    "battery": SonosFunction(battery, ""),
    "rename": SonosFunction(rename, ""),
    "play_file": SonosFunction(play_file, "", True),
    "play_local_file": SonosFunction(play_file, "", True),
    "announce": SonosFunction(announce, "", False),
    "announce_all": SonosFunction(announce_all, "", False),
    "play_m3u": SonosFunction(play_m3u, "", True),
    "play_local_m3u": SonosFunction(play_m3u, "", True),
    "add_uri_to_queue": SonosFunction(add_uri_to_queue, "", True),
    "wait_stop_not_pause": SonosFunction(wait_stop_not_pause, "", True),
    "wsnp": SonosFunction(wait_stop_not_pause, "", True),
    "wait_stopped_for_not_pause": SonosFunction(wait_stopped_for_not_pause, "", True),
    "wsfnp": SonosFunction(wait_stopped_for_not_pause, "", True),
    "buttons": SonosFunction(buttons, ""),
    "fixed_volume": SonosFunction(fixed_volume, ""),
    "trueplay": SonosFunction(trueplay, ""),
    "play_favourite_number": SonosFunction(play_favourite_number, "", True),
    "play_favorite_number": SonosFunction(play_favourite_number, "", True),
    "pfn": SonosFunction(play_favourite_number, "", True),
    "remove_favourite": SonosFunction(remove_favourite, ""),
    "remove_favorite": SonosFunction(remove_favourite, ""),
    "rmf": SonosFunction(remove_favourite, ""),
    "remove_favourite_number": SonosFunction(remove_favourite, ""),
    "remove_favorite_number": SonosFunction(remove_favourite, ""),
    "rmfn": SonosFunction(remove_favourite, ""),
    "rename_favourite": SonosFunction(rename_favourite, ""),
    "rename_favorite": SonosFunction(rename_favourite, ""),
    "rnf": SonosFunction(rename_favourite, ""),
    "rename_favourite_number": SonosFunction(rename_favourite, ""),
    "rename_favorite_number": SonosFunction(rename_favourite, ""),
    "rnfn": SonosFunction(rename_favourite, ""),
    "add_search_result_to_favourites": SonosFunction(
        add_search_result_to_favourites, ""
    ),
    "add_search_result_to_favorites": SonosFunction(
        add_search_result_to_favourites, ""
    ),
    "asrf": SonosFunction(add_search_result_to_favourites, ""),
    "add_playlist_to_favourites": SonosFunction(add_playlist_to_favourites, ""),
    "add_playlist_to_favorites": SonosFunction(add_playlist_to_favourites, ""),
    "aptf": SonosFunction(add_playlist_to_favourites, ""),
    "add_current_to_favourites": SonosFunction(add_current_to_favourites, "", True),
    "add_current_to_favorites": SonosFunction(add_current_to_favourites, "", True),
    "actf": SonosFunction(add_current_to_favourites, "", True),
    "add_sharelink_to_favourites": SonosFunction(add_sharelink_to_favourites, ""),
    "add_sharelink_to_favorites": SonosFunction(add_sharelink_to_favourites, ""),
    "asltf": SonosFunction(add_sharelink_to_favourites, ""),
    "play_fav_radio_station_no": SonosFunction(play_favourite_radio_number, "", True),
    "pfrsn": SonosFunction(play_favourite_radio_number, "", True),
    "album_art": SonosFunction(album_art, "", True),
    "groupstatus": SonosFunction(groupstatus),
    "pauseplay": SonosFunction(pauseplay, "", True),
    "playpause": SonosFunction(pauseplay, "", True),
    "available_actions": SonosFunction(available_actions, "", True),
    "wait_end_track": SonosFunction(wait_end_track, "", True),
    "alarms": SonosFunction(alarms.list_alarms, "get_alarms"),
    "list_alarms": SonosFunction(alarms.list_alarms, "get_alarms"),
    "remove_alarms": SonosFunction(alarms.remove_alarms, "", False),
    "remove_alarm": SonosFunction(alarms.remove_alarms, "", False),
    "add_alarm": SonosFunction(alarms.add_alarm, "", False),
    "create_alarm": SonosFunction(alarms.add_alarm, "", False),
    "enable_alarm": SonosFunction(alarms.enable_alarms, "", False),
    "enable_alarms": SonosFunction(alarms.enable_alarms, "", False),
    "disable_alarm": SonosFunction(alarms.disable_alarms, "", False),
    "disable_alarms": SonosFunction(alarms.disable_alarms, "", False),
    "modify_alarm": SonosFunction(alarms.modify_alarm, "", False),
    "modify_alarms": SonosFunction(alarms.modify_alarm, "", False),
    "copy_alarm": SonosFunction(alarms.copy_alarm, "", False),
    "move_alarm": SonosFunction(alarms.move_alarm, "", False),
    "snooze_alarm": SonosFunction(alarms.snooze_alarm, "", True),
    "relative_bass": SonosFunction(eq_relative, "bass", False),
    "rel_bass": SonosFunction(eq_relative, "bass", False),
    "rb": SonosFunction(eq_relative, "bass", False),
    "relative_treble": SonosFunction(eq_relative, "treble", False),
    "rel_treble": SonosFunction(eq_relative, "treble", False),
    "rt": SonosFunction(eq_relative, "treble", False),
    "list_library_playlists": SonosFunction(
        list_numbered_things, "get_playlists", False
    ),
    "llp": SonosFunction(list_numbered_things, "get_playlists", False),
    "list_library_playlist_tracks": SonosFunction(
        list_library_playlist_tracks, "", False
    ),
    "llpt": SonosFunction(list_library_playlist_tracks, "", False),
    "add_library_playlist_to_queue": SonosFunction(
        playlist_operations, "add_library_playlist_to_queue", True
    ),
    "alpq": SonosFunction(playlist_operations, "add_library_playlist_to_queue", True),
    "get_uri": SonosFunction(get_uri, "", True),
    "end_session": SonosFunction(end_control_session, "", True),
    "get_channel": SonosFunction(get_channel, "", True),
    "channel": SonosFunction(get_channel, "", True),
    "add_sharelink_to_queue": SonosFunction(add_sharelink_to_queue, "", True),
    "sharelink": SonosFunction(add_sharelink_to_queue, "", True),
    "play_sharelink": SonosFunction(play_sharelink, "", True),
    "is_indexing": SonosFunction(is_indexing, "", False),
    "reboot_count": SonosFunction(reboot_count, "", False),
    "update_status": SonosFunction(update_status, "", False),
    "update": SonosFunction(update, "", False),
    "play_directory": SonosFunction(play_directory, "", True),
    "play_dir": SonosFunction(play_directory, "", True),
    "play_cd": SonosFunction(play_directory, "", True),  # Undocumented
    "switch_to_tv": SonosFunction(switch_to_tv, "", False),
    "has_subwoofer": SonosFunction(true_false_action, "has_subwoofer", False),
    "is_subwoofer": SonosFunction(true_false_action, "is_subwoofer", False),
    "has_satellites": SonosFunction(true_false_action, "has_satellites", False),
    "is_satellite": SonosFunction(true_false_action, "is_satellite", False),
    "sub_enabled": SonosFunction(on_off_action, "sub_enabled", False),
    "surround_enabled": SonosFunction(on_off_action, "surround_enabled", False),
    "audio_format": SonosFunction(audio_format, "", False),
    "copy_modify_alarm": SonosFunction(alarms.copy_modify_alarm, "", False),
    "tv_audio_delay": SonosFunction(tv_audio_delay, "", False),
    "alarms_zone": SonosFunction(alarms.list_alarms, "", False),
    "alarms_spec": SonosFunction(alarms.list_alarms_spec, "", False),
    "alarms_spec_zone": SonosFunction(alarms.list_alarms_spec, "", False),
    "mic_enabled": SonosFunction(mic_enabled, "", False),
    "group_volume_equalise": SonosFunction(group_volume_equalise, "", True),
    "group_volume_equalize": SonosFunction(group_volume_equalise, "", True),
    "gve": SonosFunction(group_volume_equalise, "", True),
    "save_scene": SonosFunction(save_scene, "", False),
    "apply_scene": SonosFunction(apply_scene, "", False),
    "list_scenes": SonosFunction(list_scenes, "", False),
    "delete_scene": SonosFunction(delete_scene, "", False),
    "ungroup_all_in_group": SonosFunction(ungroup_all_in_group, "", True),
    "ugaig": SonosFunction(ungroup_all_in_group, "", True),
    "sub_crossover": SonosFunction(sub_crossover, "", False),
    "volume_limit": SonosFunction(volume_limit, "", False),
    "line_in_level": SonosFunction(speaker_settings.line_in_level, "", False),
    "line_in_name": SonosFunction(speaker_settings.line_in_name, "", False),
    "line_in_autoplay": SonosFunction(speaker_settings.autoplay, "", False),
    "line_in_autoplay_group": SonosFunction(speaker_settings.autoplay_group, "", False),
    "line_in_autoplay_volume": SonosFunction(
        speaker_settings.autoplay_volume, "", False
    ),
    "tv_autoplay": SonosFunction(speaker_settings.autoplay, "", False),
    "tv_autoplay_group": SonosFunction(speaker_settings.autoplay_group, "", False),
    "tv_autoplay_volume": SonosFunction(speaker_settings.autoplay_volume, "", False),
    "reset_eq": SonosFunction(speaker_settings.reset_eq, "", False),
    "height_channel_level": SonosFunction(
        speaker_settings.height_channel_level, "", False
    ),
    "sub_polarity": SonosFunction(speaker_settings.sub_polarity, "", False),
    "ir_repeater": SonosFunction(
        speaker_settings.infrared, "ir_repeater_enabled", False
    ),
    "ir_signal_light": SonosFunction(
        speaker_settings.infrared, "ir_signal_light", False
    ),
    "sub_gain": SonosFunction(sub_gain, "", False),
    "speech_enhance_level": SonosFunction(speech_enhance_level, "", False),
    "speech_level": SonosFunction(speech_enhance_level, "", False),
    "relative_sub_gain": SonosFunction(eq_relative, "sub_gain", False),
    "rel_sub_gain": SonosFunction(eq_relative, "sub_gain", False),
    "rsg": SonosFunction(eq_relative, "sub_gain", False),
    "surround_volume_tv": SonosFunction(surround_volume, "surround_volume_tv", False),
    "surround_volume_music": SonosFunction(
        surround_volume, "surround_volume_music", False
    ),
    "surround_full_volume_enabled": SonosFunction(
        on_off_action, "surround_full_volume_enabled", False
    ),
    "playing_tv": SonosFunction(true_false_action, "is_playing_tv", True),
    "is_playing_tv": SonosFunction(true_false_action, "is_playing_tv", True),
    "stop_all": SonosFunction(operate_on_all, "stop", False),
    "set_queue_position": SonosFunction(set_queue_position, "", True),
    "sqp": SonosFunction(set_queue_position, "", True),
}
