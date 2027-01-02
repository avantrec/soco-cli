"""
Hand-maintained inputs to the action catalogue generator.

Each list holds canonical names (as listed in the README); the generator
applies the flags to the whole entry, so aliases inherit them.
"""

# Actions that can only be used as part of a command line sequence, not in the
# interactive shell or via the Python API/HTTP API.
COMMAND_LINE_ONLY = {
    "track_follow",
    "tf",
    "track_follow_compact",
    "tfc",
    "loop",
    "loop_for",
    "loop_until",
    "loop_to_start",
}

# Actions that change stored Sonos/speaker state, however they are called.
DESTRUCTIVE_ALWAYS = [
    # Favourites
    "add_current_to_favourites",
    "add_playlist_to_favourites",
    "add_search_result_to_favourites",
    "add_sharelink_to_favourites",
    "remove_favourite",
    "remove_favourite_number",
    "rename_favourite",
    "rename_favourite_number",
    # Playlists
    "create_playlist",
    "create_playlist_from_queue",
    "save_queue",
    "delete_playlist",
    "clear_playlist",
    "move_in_playlist",
    "remove_from_playlist",
    # Alarms
    "create_alarm",
    "modify_alarm",
    "copy_alarm",
    "copy_modify_alarm",
    "move_alarm",
    "remove_alarm",
    "enable_alarm",
    "disable_alarm",
    "snooze_alarm",
    # Queue
    "clear_queue",
    "remove_from_queue",
    "remove_current_track_from_queue",
    "remove_last_track_from_queue",
    "move_in_queue",
    "reorder_queue",
    # Scenes
    "save_scene",
    "delete_scene",
    # System
    "reset_eq",
    "pair",
    "unpair",
    "add_satellites",
    "separate_satellites",
    "rename",
    "reindex",
    "add_library_share",
    "end_session",
    "update",
]

# Actions that read a setting when called without arguments, and change it
# when called with arguments.
DESTRUCTIVE_WITH_ARGS = [
    "status_light",
    "buttons",
    "fixed_volume",
    "volume_limit",
    "reindex_time",
    "line_in_level",
    "line_in_name",
    "line_in_autoplay",
    "line_in_autoplay_group",
    "line_in_autoplay_volume",
    "tv_autoplay",
    "tv_autoplay_group",
    "tv_autoplay_volume",
    "height_channel_level",
    "sub_polarity",
    "ir_repeater",
    "ir_signal_light",
    "trueplay",
    "tv_audio_delay",
    "sub_enabled",
    "surround_enabled",
    "surround_full_volume_enabled",
]

# Actions that can block for a long time.
BLOCKING = [
    "announce",
    "announce_all",
    "play_file",
    "play_m3u",
    "play_directory",
    "wait",
    "wait_for",
    "wait_until",
    "wait_start",
    "wait_stop",
    "wait_stop_not_pause",
    "wait_end_track",
    "wait_stopped_for",
    "wait_stopped_for_not_pause",
    "update",
]

SEQUENCE_ONLY = sorted(COMMAND_LINE_ONLY) + [
    "if_coordinator",
    "if_not_coordinator",
    "if_playing",
    "if_stopped",
    "if_queue",
    "if_no_queue",
    "if_muted",
    "if_not_muted",
]

# Hand-written entries for sequencing actions that the README documents in
# prose outside the action list. Used only for names the parser doesn't find.
# Each is (name, aliases, description).
EXTRA_ENTRIES = [
    (
        "wait",
        ["wait_for"],
        "Wait for the given duration (seconds, minutes or hours, e.g. 10s, 30m, 1.5h, or HH:MM[:SS]) before moving "
        "on to the next command in a sequence. Do not supply a speaker name.",
    ),
    (
        "wait_until",
        [],
        "Pause command sequence execution until the given time, in 24hr HH:MM or HH:MM:SS format. Do not supply a "
        "speaker name.",
    ),
    (
        "wait_start",
        [],
        "Pause command sequence execution until the speaker has started playback. Proceeds immediately if the "
        "speaker is already playing.",
    ),
    (
        "wait_stop",
        [],
        "Pause command sequence execution until the speaker has stopped or paused playback. Proceeds immediately if "
        "the speaker is already stopped.",
    ),
    (
        "wait_stop_not_pause",
        ["wsnp"],
        "As wait_stop, but ignores the paused state: resumes only when the speaker enters the stopped state.",
    ),
    (
        "wait_end_track",
        [],
        "Pause command sequence execution until the current track has ended, or playback has otherwise paused or "
        "stopped.",
    ),
    (
        "wait_stopped_for",
        ["wsf"],
        "Wait until the speaker has been stopped or paused continuously for the given duration (same formats as "
        "wait). The timer resets if playback restarts.",
    ),
    (
        "wait_stopped_for_not_pause",
        ["wsfnp"],
        "As wait_stopped_for, but ignores the paused state.",
    ),
    (
        "loop",
        [],
        "Loop back to the beginning of a sequence of commands (or to just after the previous loop). With no "
        "parameter it loops indefinitely; with an integer parameter it loops that many times in total. Do not "
        "supply a speaker name.",
    ),
    (
        "loop_for",
        [],
        "Loop a sequence of commands for the given duration (same formats as wait), timed from when the loop "
        "action is reached. Do not supply a speaker name.",
    ),
    (
        "loop_until",
        [],
        "Loop a sequence of commands until the given time (same formats as wait_until). Do not supply a speaker "
        "name.",
    ),
    (
        "loop_to_start",
        [],
        "Loop back to the very start of a command sequence. Takes no parameters.",
    ),
    (
        "if_coordinator",
        [],
        "Modifier: execute the action that follows only if the target speaker is a group coordinator.",
    ),
    (
        "if_not_coordinator",
        [],
        "Modifier: execute the action that follows only if the target speaker is not a group coordinator.",
    ),
    (
        "if_playing",
        [],
        "Modifier: execute the action that follows only if the target speaker is currently playing.",
    ),
    (
        "if_stopped",
        [],
        "Modifier: execute the action that follows only if the target speaker is not currently playing.",
    ),
    (
        "if_queue",
        [],
        "Modifier: execute the action that follows only if the speaker's queue has one or more items.",
    ),
    (
        "if_no_queue",
        [],
        "Modifier: execute the action that follows only if the speaker's queue is empty.",
    ),
    (
        "if_muted",
        [],
        "Modifier: execute the action that follows only if the target speaker is muted.",
    ),
    (
        "if_not_muted",
        [],
        "Modifier: execute the action that follows only if the target speaker is not muted.",
    ),
]
