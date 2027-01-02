"""
Everyday tools for the SoCo-CLI MCP server: playback, volume, favourites, library, queue, grouping.

Never write to stdout in this module: with the stdio transport it carries the
protocol. These tools are exempt from the destructive-action refusal check.
"""

# The mcp imports are guarded (the module must import without them), so pyright
# sees their names as possibly unbound; they're only used when mcp is installed
# pyright: reportPossiblyUnboundVariable=false

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional, Union

from soco_cli import mcp_runner
from soco_cli.api import get_all_speakers

try:
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic import Field
except ImportError:  # pragma: no cover - depends on the environment
    ToolError = RuntimeError  # type: ignore

# The saved search is one shared file, so serialise search -> queue within this
# process. Another process (the HTTP API server, or the CLI) searching at the
# same moment can still overwrite it; that can't be prevented from here.
_SEARCH_LOCK = threading.Lock()

# When checking that playback has started: how often to check, how long it can
# be stopped before it's taken to have failed, and how long to wait in total
STATE_INTERVAL_S = 0.5
STOPPED_LIMIT_S = 3.0
STARTING_LIMIT_S = 10.0

ALL_SPEAKERS_MSG = (
    "'_all_' isn't supported by this tool; use run_sequence "
    "(e.g. '_all_ pause_all' or '_all_ stop_all') to act on every speaker"
)

LIST_ACTIONS = {
    "favourites": "list_favs",
    "radio": "favourite_radio_stations",
    "playlists": "list_playlists",
    "library_playlists": "list_library_playlists",
}
SEARCH_ACTIONS = {
    "all": "search_library",
    "tracks": "search_tracks",
    "albums": "search_albums",
    "artists": "search_artists",
}


def register_everyday(server: Any, config: Any, tool: Callable) -> None:
    """Register the everyday tools; 'tool' is mcp_server._tool."""

    def check_speaker(speaker: str) -> None:
        if speaker.strip().lower() == "_all_":
            raise ToolError(ALL_SPEAKERS_MSG)

    def run(speaker: Any, action: str, *args: str) -> Dict[str, Any]:
        """'speaker' is a speaker name or SoCo object."""
        if isinstance(speaker, str):
            check_speaker(speaker)
        return mcp_runner.run_action(speaker, action, list(args), config.use_local)

    def check_playing(speaker: str) -> None:
        """
        Raise ToolError if playback doesn't start. Sonos can accept a request to
        play tracks that it can't play, e.g., if a music service isn't authorised.
        """
        start = time.monotonic()
        last_active = start
        while True:
            state = run(speaker, "state")["result"]
            now = time.monotonic()
            if state == "PLAYING":
                return
            if state == "TRANSITIONING":
                # It can take a long time to buffer the first track
                if now - start >= STARTING_LIMIT_S:
                    return
                last_active = now
            elif now - last_active >= STOPPED_LIMIT_S:
                raise ToolError(
                    "playback didn't start; check that the music service is"
                    " available in the Sonos app"
                )
            time.sleep(STATE_INTERVAL_S)

    def all_speakers(use_scan: bool = False) -> List[Any]:
        """Only a scan is certain to find the speakers in every Sonos system."""
        if config.use_local:
            return mcp_runner.local_speakers()
        return get_all_speakers(use_scan=use_scan)

    def first_speaker() -> Any:
        """A speaker to run household-wide queries on: preferably a visible coordinator."""
        # Not its name, which a speaker in another Sonos system could also have
        # In a consistent order, in case there's more than one Sonos system
        speakers = sorted(all_speakers(), key=lambda s: getattr(s, "ip_address", ""))
        if not speakers:
            raise ToolError("No speakers found")

        def visible_coordinator(s: Any) -> bool:
            return bool(s.is_visible and s.is_coordinator)

        def visible(s: Any) -> bool:
            return bool(s.is_visible)

        for wanted in (visible_coordinator, visible):
            for s in speakers:
                try:
                    if wanted(s):
                        return s
                except Exception:  # e.g. an unreachable speaker
                    continue
        return speakers[0]

    def snapshot(speaker: Any) -> Dict[str, Any]:
        """Track, playback state and volume for a speaker name or SoCo object."""
        if isinstance(speaker, str):
            check_speaker(speaker)
            # Look the speaker up once, not once per action
            try:
                device, error_msg = mcp_runner.get_soco_object(
                    speaker, use_local_speaker_list=config.use_local
                )
            except Exception as e:
                raise ToolError("Error: {}".format(e))
            if device is None:
                raise ToolError(error_msg or "Speaker '{}' not found".format(speaker))
            speaker = device
        info = {}  # type: Dict[str, Any]
        for key in ("track", "playback", "volume"):
            result = mcp_runner.run_action(speaker, key, [], config.use_local)
            info["speaker"] = result["speaker"]
            info[key] = result["result"]
        return info

    def snapshot_or_error(device: Any) -> Dict[str, Any]:
        try:
            return snapshot(device)
        except Exception as e:
            try:
                name = device.player_name
            except Exception:
                name = getattr(device, "ip_address", "?")
            return {"speaker": name, "error": str(e) or type(e).__name__}

    @tool(server, config, read_only=True, destructive=False)
    def now_playing(
        speaker: Optional[str] = None,
    ) -> Union[Dict[str, Any], List[Dict[str, Any]]]:
        """
        Show what is playing (track, playback state, volume) on one speaker, or on every group if no speaker is
        given. Wraps the track, playback and volume actions.
        """
        if speaker is not None:
            return snapshot(speaker)
        coordinators = []  # type: List[Any]
        rows = []  # type: List[Dict[str, Any]]
        for s in all_speakers(use_scan=True):
            try:
                # A Boost, for example, isn't visible
                if s.is_coordinator and s.is_visible:
                    coordinators.append(s)
            except Exception as e:  # e.g. an unreachable speaker
                rows.append({
                    "speaker": getattr(s, "ip_address", "?"),
                    "error": str(e) or type(e).__name__,
                })
        if not coordinators:
            return rows
        # Query the groups in parallel, using the SoCo objects directly (no
        # per-action speaker lookups); results keep the speaker order
        with ThreadPoolExecutor(max_workers=min(8, len(coordinators))) as pool:
            return list(pool.map(snapshot_or_error, coordinators)) + rows

    @tool(server, config, read_only=False, destructive=False)
    def playback(
        speaker: str,
        command: Literal["play", "pause", "stop", "next", "previous", "pauseplay"],
    ) -> Dict[str, Any]:
        """
        Control playback on a speaker: play, pause, stop, next, previous, or pauseplay (toggle). Wraps the action
        of the same name.
        """
        return run(speaker, command)

    @tool(server, config, read_only=False, destructive=False)
    def set_volume(
        speaker: str,
        level: Optional[Annotated[int, Field(ge=0, le=100)]] = None,
        change: Optional[Annotated[int, Field(ge=-100, le=100)]] = None,
        group: bool = False,
    ) -> Dict[str, Any]:
        """
        Get or set a speaker's volume: 'level' (0-100) sets it, 'change' (e.g. -5) adjusts it, neither reads it.
        With group=True it applies to the whole group. Wraps volume, relative_volume, group_volume and
        group_relative_volume.
        """
        if level is not None and change is not None:
            raise ToolError("Give either 'level' or 'change', not both")
        prefix = "group_" if group else ""
        if level is not None:
            return run(speaker, prefix + "volume", str(level))
        if change is not None:
            return run(speaker, prefix + "relative_volume", str(change))
        return run(speaker, prefix + "volume")

    @tool(server, config, read_only=False, destructive=False)
    def mute(
        speaker: str, on: Optional[bool] = None, group: bool = False
    ) -> Dict[str, Any]:
        """
        Mute (on=True), unmute (on=False) or read the mute state of a speaker, or of its group with group=True.
        Wraps the mute and group_mute actions.
        """
        action = "group_mute" if group else "mute"
        if on is None:
            return run(speaker, action)
        return run(speaker, action, "on" if on else "off")

    @tool(server, config, read_only=True, destructive=False)
    def list_favourites(
        kind: Literal[
            "favourites", "radio", "playlists", "library_playlists"
        ] = "favourites",
        speaker: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        List Sonos favourites (favorites), favourite radio stations, Sonos playlists or music library playlists.
        If there's more than one Sonos system, give a speaker in the one to use.
        Wraps list_favs, favourite_radio_stations, list_playlists and list_library_playlists.
        """
        return run(speaker or first_speaker(), LIST_ACTIONS[kind])

    @tool(server, config, read_only=False, destructive=False)
    def play_favourite(speaker: str, name: str) -> Dict[str, Any]:
        """Play a Sonos favourite by name or number (Sonos favorites) on a speaker. A name has priority. Wraps play_fav and
        play_favourite_number."""
        check_speaker(speaker)
        if name.strip().isdigit() and not mcp_runner.favourite_exists(
            speaker, name.strip(), config.use_local
        ):
            return run(speaker, "play_favourite_number", name.strip())
        return run(speaker, "play_fav", name)

    @tool(server, config, read_only=False, destructive=True)
    def play_playlist(speaker: str, name: str, library: bool = False) -> Dict[str, Any]:
        """
        Play a Sonos playlist (or a music library playlist with library=True) by name. This replaces the
        speaker's queue. Wraps add_playlist_to_queue / add_library_playlist_to_queue, play_from_queue and
        remove_from_queue.
        """
        check_speaker(speaker)
        if not mcp_runner.playlist_exists(speaker, name, library, config.use_local):
            raise ToolError(
                "{} '{}' not found; the queue wasn't changed".format(
                    "Library playlist" if library else "Playlist", name
                )
            )

        def queue_length() -> int:
            length = str(run(speaker, "queue_length")["result"])
            try:
                return int(length)
            except ValueError:
                raise ToolError("Can't read the length of the queue: " + length)

        # Only remove the old tracks once the playlist has been added and is
        # playing, so that a failure doesn't lose the queue
        old_length = queue_length()
        run(
            speaker,
            "add_library_playlist_to_queue" if library else "add_playlist_to_queue",
            name,
        )
        new_length = queue_length()
        if new_length <= old_length:
            raise ToolError("Playlist '{}' is empty; nothing was added".format(name))
        try:
            result = run(speaker, "play_from_queue", str(old_length + 1))
            check_playing(speaker)
        except ToolError as e:
            message = "Playlist '{}' can't be played: {}".format(name, e)
            try:
                added = "{}-{}".format(old_length + 1, new_length)
                run(speaker, "remove_from_queue", added)
            except ToolError as e2:
                message += "; its tracks are still in the queue: {}".format(e2)
            raise ToolError(message)
        if old_length > 0:
            try:
                run(speaker, "remove_from_queue", "1-{}".format(old_length))
            except ToolError as e:
                raise ToolError(
                    "Playlist '{}' is playing, but the earlier tracks couldn't be"
                    " removed from the queue: {}".format(name, e)
                )
        return result

    @tool(server, config, read_only=True, destructive=False)
    def search_library(
        query: str,
        kind: Literal["all", "tracks", "albums", "artists"] = "all",
        speaker: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Search the music library for tracks, albums or artists (or all). If there's more than one Sonos system,
        give a speaker in the one to search. Wraps search_library, search_tracks, search_albums and search_artists.
        """
        with _SEARCH_LOCK:
            return run(speaker or first_speaker(), SEARCH_ACTIONS[kind], query)

    @tool(server, config, read_only=False, destructive=False)
    def play_from_library(
        speaker: str, query: str, kind: Literal["track", "album"] = "track"
    ) -> Dict[str, Any]:
        """
        Search the music library, add the first match to the end of the queue and play it. Doesn't clear the
        queue. Wraps search_tracks / search_albums, queue_search_result_number and play_from_queue.
        """
        with _SEARCH_LOCK:
            found = run(
                speaker, "search_tracks" if kind == "track" else "search_albums", query
            )
            # A search with no matches leaves the previous saved search in place
            if not str(found["result"]).strip():
                raise ToolError("No matches for '{}'".format(query))
            queued = run(speaker, "queue_search_result_number", "1")
        # queue_search_result_number prints the queue position of the first item added
        position = (
            str(queued["result"]).strip().splitlines()[-1].strip()
            if str(queued["result"]).strip()
            else ""
        )
        if not position.isdigit():
            raise ToolError(
                "Couldn't work out the queue position of the new item: '{}'".format(
                    queued["result"]
                )
            )
        return run(speaker, "play_from_queue", position)

    @tool(server, config, read_only=True, destructive=False)
    def get_queue(speaker: str) -> Dict[str, Any]:
        """Show a speaker's queue and the current queue position. Wraps list_queue and queue_position."""
        queue = run(speaker, "list_queue")
        position = run(speaker, "queue_position")
        return {
            "speaker": queue["speaker"],
            "queue": queue["result"],
            "queue_position": position["result"],
        }

    @tool(server, config, read_only=False, destructive=False)
    def group(speaker: str, to: str) -> Dict[str, Any]:
        """Add a speaker to the group of another speaker ('to'). Wraps the group action."""
        return run(speaker, "group", to)

    @tool(server, config, read_only=False, destructive=False)
    def ungroup(speaker: str) -> Dict[str, Any]:
        """Remove a speaker from its group. Wraps the ungroup action."""
        return run(speaker, "ungroup")

    @tool(server, config, read_only=False, destructive=False)
    def party_mode(speaker: str) -> Dict[str, Any]:
        """Group all speakers with this one. Wraps the party_mode action."""
        return run(speaker, "party_mode")

    @tool(server, config, read_only=False, destructive=False)
    def sleep_timer(speaker: str, duration: Optional[str] = None) -> Dict[str, Any]:
        """
        Get or set a speaker's sleep timer: a duration such as '30m' or '1h' sets it, 'off' cancels it, none
        reads it. Wraps the sleep_timer action.
        """
        if duration is None:
            return run(speaker, "sleep_timer")
        return run(speaker, "sleep_timer", duration)
