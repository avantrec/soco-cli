"""Plays a local audio file as an announcement, leaving playback as it was."""

import copy
import logging
import os
import sys
import time
import urllib.parse
from collections import namedtuple
from os import path
from threading import Condition, Event, Lock, Thread
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from soco import SoCo  # type: ignore
from soco.exceptions import SoCoUPnPException  # type: ignore
from soco.snapshot import Snapshot  # type: ignore

from soco_cli.audio_clip import START_TIMEOUT, AudioClip, ClipError, ClipUnsupported
from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir
from soco_cli.file_lock import FileLock
from soco_cli.json_output import json_mode, report_despite_failure
from soco_cli.play_local_file import get_mime_type, get_server_ip, http_server
from soco_cli.utils import (
    error_report,
    parameter_number_error,
    parameter_type_error,
    set_exit_cleanup,
)

# The file types that Sonos can play as audio clips. Used for all speakers, so
# that the action behaves in the same way everywhere.
ANNOUNCEMENT_TYPES = ["MP3", "OGG", "WAV"]

POLL_INTERVAL = 0.2

# A sound can be too short to be seen playing. If the speaker has fetched it, and
# has then been stopped for this long, it has finished.
FINISHED_WAIT = 1.0

# When announcing to several speakers, how long to wait for them all to be ready
# before starting, and for a clip that's still loading to become cancellable
START_WAIT = 2.0
CANCEL_WAIT = 2.0

NONE_SUPPORTED = "No speakers support announcements over music"

PLAYED = "played"
SKIPPED = "skipped"
FAILED = "failed"

# The outcome for one speaker, when announcing to several
AnnounceResult = namedtuple("AnnounceResult", ["name", "status", "message"])


def check_announcement(pathname: str, volume: Optional[int]) -> Optional[str]:
    """Return an error message if the parameters can't be used, or None."""
    if not path.isfile(pathname):
        return "File '{}' not found".format(pathname)
    if path.splitext(pathname)[1][1:].upper() not in ANNOUNCEMENT_TYPES:
        return "Unsupported file type for announcements; must be one of: {}".format(
            ", ".join(ANNOUNCEMENT_TYPES)
        )
    if volume is not None and not 0 <= volume <= 100:
        return "Announcement volume must be from 0 to 100"
    return None


def announce_file(speaker: SoCo, pathname: str, volume: Optional[int]) -> bool:
    problem = check_announcement(pathname, volume)
    if problem:
        error_report(problem)
        return False

    directory, filename = path.split(path.abspath(pathname))

    server_ip = get_server_ip(speaker)
    if not server_ip:
        error_report("Can't determine an IP address for web server")
        return False

    url_filename = urllib.parse.quote(filename)
    speaker_ips = [zone.ip_address for zone in speaker.all_zones]
    httpd = http_server(server_ip, directory, url_filename, speaker_ips)
    if not httpd:
        error_report("Cannot create HTTP server")
        return False

    uri = "http://{}:{}/{}".format(server_ip, httpd.server_port, url_filename)
    logging.info("Announcement URI: {}".format(uri))

    # Errors are reported once the web server has been stopped, because
    # error_report() can exit the program
    error = None
    clip = AudioClip(speaker)
    set_exit_cleanup(clip.cancel)
    try:
        clip.play(uri, volume)
    except ClipUnsupported:
        logging.info("Audio clips not supported ... using save and restore")
        title = path.splitext(filename)[0]
        mime_type = get_mime_type(filename) or "audio/mpeg"
        error = _announce_with_restore(
            speaker, uri, title, mime_type, volume, lambda: httpd.file_sent
        )
    except ClipError as e:
        error = "Announcement failed on '{}': {}".format(speaker.player_name, e)
    finally:
        set_exit_cleanup(None)
        httpd.shutdown()

    if error:
        error_report(error)
        return False
    return True


def announce_to_speakers(
    speakers: List[SoCo], pathname: str, volume: Optional[int]
) -> List[AnnounceResult]:
    """
    Play a file on several speakers at about the same time, returning when all
    have finished. Speakers that don't support audio clips are skipped, and
    hidden speakers (e.g., in stereo pairs) are left out of the results.

    The parameters must already have been checked. Nothing is printed here.
    """
    announcement = _MultiAnnouncement(speakers, pathname, volume)
    set_exit_cleanup(announcement.cancel)
    try:
        announcement.run()
    finally:
        set_exit_cleanup(None)
        announcement.stop_servers()
    return sorted(announcement.results, key=lambda r: r.name)


def parse_announcement(
    action: str, args: List[str]
) -> Optional[Tuple[str, Optional[int]]]:
    """
    Return the filename and volume from an action's parameters. If they can't
    be parsed, report the error and return None.
    """
    if len(args) not in [1, 2]:
        parameter_number_error(action, "1 or 2")
        return None
    volume = None
    if len(args) == 2:
        try:
            volume = int(args[1])
        except ValueError:
            parameter_type_error(action, "filename and integer volume (0 to 100)")
            return None
    return args[0], volume


def _parse_and_check(
    action: str, args: List[str]
) -> Optional[Tuple[str, Optional[int]]]:
    announcement = parse_announcement(action, args)
    if announcement:
        problem = check_announcement(*announcement)
        if problem:
            error_report(problem)
            return None
    return announcement


def _report_results(results: List[AnnounceResult]) -> None:
    """In JSON mode, report the result for each speaker, even if some failed."""
    report_despite_failure([
        {"speaker": r.name, "status": r.status, "message": r.message or None}
        for r in results
    ])


def announce_to_system(speaker: SoCo, action: str, args: List[str]) -> bool:
    """
    Announce on every speaker in the same system as 'speaker'. Prints only
    errors.
    """
    announcement = _parse_and_check(action, args)
    if not announcement:
        return False
    results = announce_to_speakers(list(speaker.visible_zones), *announcement)
    _report_results(results)
    failures = [
        "'{}': {}".format(r.name, r.message) for r in results if r.status == FAILED
    ]
    if failures:
        error_report("Announcement failed on {}".format("; ".join(failures)))
        return False
    if not any(r.status == PLAYED for r in results):
        error_report(NONE_SUPPORTED)
        return False
    return True


def announce_everywhere(speakers: List[SoCo], args: List[str]) -> int:
    """
    Announce on all of the speakers given, for the '_all_' speaker name.
    Prints a line for each speaker, and returns the exit code.
    """
    announcement = _parse_and_check("announce", args)
    if not announcement:
        return 1
    results = announce_to_speakers(speakers, *announcement)
    if not results:
        error_report("No speakers found")
        return 1
    _report_results(results)
    for result in results:
        if json_mode() and result.status != FAILED:
            continue
        if result.status == PLAYED:
            print("{}: OK".format(result.name), flush=True)
        elif result.status == SKIPPED:
            print(
                "{}: skipped (doesn't support announcements over music)".format(
                    result.name
                ),
                flush=True,
            )
        else:
            print(
                "{}: Error: announcement failed: {}".format(
                    result.name, result.message
                ),
                file=sys.stderr,
                flush=True,
            )
    if all(r.status == SKIPPED for r in results):
        error_report(NONE_SUPPORTED)
        return 1
    return 1 if any(r.status == FAILED for r in results) else 0


class _MultiAnnouncement:
    """
    One announcement on several speakers, with a thread for each.

    The threads must not print or call error_report(): output is captured per
    thread, and error_report() can exit the program.
    """

    def __init__(self, speakers: List[SoCo], pathname: str, volume: Optional[int]):
        self.results = []  # type: List[AnnounceResult]
        self._speakers = speakers
        self._directory, filename = path.split(path.abspath(pathname))
        self._url_filename = urllib.parse.quote(filename)
        self._volume = volume
        self._cancelled = Event()
        self._playing = []  # type: List[AudioClip]
        # Shared with the web servers, and extended as speakers are contacted
        self._permitted_ips = []  # type: List[str]
        self._servers = {}  # type: Dict[str, Any]
        self._servers_lock = Lock()
        self._preparing = len(speakers)
        self._all_ready = Condition()
        self._start_deadline = 0.0

    def run(self) -> None:
        self._start_deadline = time.monotonic() + START_WAIT
        threads = [
            Thread(target=self._announce, args=(speaker,), daemon=True)
            for speaker in self._speakers
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            # On Windows, signals aren't handled during a join() with no timeout
            while thread.is_alive():
                thread.join(POLL_INTERVAL)

    def cancel(self) -> None:
        """Stop all of the clips. Can be called from a signal handler."""
        self._cancelled.set()
        threads = [
            Thread(target=self._cancel_clip, args=(clip,), daemon=True)
            for clip in list(self._playing)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def stop_servers(self) -> None:
        for server in self._servers.values():
            server.shutdown()

    def _announce(self, speaker: SoCo) -> None:
        name = speaker.ip_address
        status, message = PLAYED, ""
        clip = AudioClip(speaker)
        try:
            try:
                # These can fail or be slow, so mustn't be done in advance
                if not speaker.is_visible:
                    return
                name = speaker.player_name
                clip.prepare()
                url = self._get_url(speaker)
            finally:
                self._set_ready()
            self._wait_for_others()
            # Add the clip before checking, so that cancel() can't miss it
            self._playing.append(clip)
            if self._cancelled.is_set():
                raise ClipError("Cancelled")
            clip.play(url, self._volume)
        except ClipUnsupported as e:
            logging.info("Audio clips not supported on '{}': {}".format(name, e))
            status = SKIPPED
        except Exception as e:
            logging.info("Announcement failed on '{}': {}".format(name, e))
            status, message = FAILED, str(e)
        finally:
            if clip in self._playing:
                self._playing.remove(clip)
            clip.close()
        self.results.append(AnnounceResult(name, status, message))

    def _get_url(self, speaker: SoCo) -> str:
        server_ip = get_server_ip(speaker)
        if not server_ip:
            raise ClipError("Can't determine an IP address for web server")
        # Include hidden speakers (e.g., in stereo pairs)
        ips = {zone.ip_address for zone in speaker.all_zones}  # type: Set[str]
        with self._servers_lock:
            self._permitted_ips.extend(ips.difference(self._permitted_ips))
            if server_ip not in self._servers:
                server = http_server(
                    server_ip, self._directory, self._url_filename, self._permitted_ips
                )
                if not server:
                    raise ClipError("Cannot create HTTP server")
                self._servers[server_ip] = server
            port = self._servers[server_ip].server_port
        return "http://{}:{}/{}".format(server_ip, port, self._url_filename)

    def _set_ready(self) -> None:
        with self._all_ready:
            self._preparing -= 1
            self._all_ready.notify_all()

    def _wait_for_others(self) -> None:
        with self._all_ready:
            self._all_ready.wait_for(
                lambda: self._preparing == 0,
                timeout=max(0.0, self._start_deadline - time.monotonic()),
            )

    def _cancel_clip(self, clip: AudioClip) -> None:
        # A clip that has been requested, but not yet accepted, has no ID
        deadline = time.monotonic() + CANCEL_WAIT
        while (
            clip in self._playing and not clip.is_loaded and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        try:
            clip.cancel()
        except Exception as e:
            logging.info("Can't cancel a clip: {}".format(e))


class _GroupLock(FileLock):
    """
    Ensures that announcements to a group take turns. Otherwise, a second
    announcement would save the first one as what was playing.
    """

    def __init__(self, coordinator: SoCo):
        super().__init__(
            path.join(CONFIG_DIR, "announce-{}.lock".format(coordinator.uid)),
            POLL_INTERVAL,
        )

    def acquire(self, blocking: bool = True) -> bool:
        ensure_config_dir()
        return super().acquire(blocking)


class _SavedState:
    """What a group was playing, and its volumes, before an announcement."""

    def __init__(
        self, coordinator: SoCo, members: List[SoCo], uri: str, volume: Optional[int]
    ):
        self._coordinator = coordinator
        self._uri = uri
        self._volume = volume
        self._replaced = None  # type: Optional[bool]
        self._snapshots = [Snapshot(m) for m in members]  # type: List[Any]
        for snapshot in self._snapshots:
            snapshot.snapshot()
            # Music that's still buffering must also be resumed
            if snapshot.transport_state == "TRANSITIONING":
                snapshot.transport_state = "PLAYING"
        # Getting a name can need a network request, so do it in advance
        self._names = [m.player_name for m in members]

    def can_resume(self) -> bool:
        return not any(
            s.transport_state == "PLAYING"
            and (s.is_playing_external_source or s.is_playing_cloud_queue)
            for s in self._snapshots
        )

    def restore(self) -> List[str]:
        """
        Restore everything, returning the names of any speakers that failed.

        If something else has been started since the announcement, leave it
        playing and restore only the volumes. That's decided on the first
        call only, because this can be interrupted by a signal and run again.
        """
        if self._replaced is None:
            try:
                self._replaced = _current_uri(self._coordinator) != self._uri
            except Exception as e:
                logging.info("Can't get the current URI: {}".format(e))
                self._replaced = False

        failed = []
        for snapshot, name in zip(self._snapshots, self._names):
            speaker = snapshot.device
            try:
                if not self._replaced:
                    _restore_snapshot(snapshot)
                    if speaker is self._coordinator and not snapshot.media_uri:
                        self._unload()
                elif self._volume is not None and not speaker.fixed_volume:
                    speaker.volume = snapshot.volume
            except Exception as e:
                logging.info("Can't restore '{}': {}".format(name, e))
                failed.append(name)
        return failed

    def _unload(self) -> None:
        """
        If nothing was loaded before, select the speaker's own queue. Otherwise,
        'play' would try to play the announcement, which is no longer available.
        """
        queue = "x-rincon-queue:{}#0".format(self._coordinator.uid)
        try:
            self._coordinator.avTransport.SetAVTransportURI([
                ("InstanceID", 0),
                ("CurrentURI", queue),
                ("CurrentURIMetaData", ""),
            ])
        except Exception as e:
            # Nothing that was there has been lost
            logging.info("Can't unload the announcement: {}".format(e))


def _restore_snapshot(snapshot: Any) -> None:
    # Use copies, as a snapshot can't be restored twice
    try:
        copy.copy(snapshot).restore()
    except (SoCoUPnPException, ValueError) as e:
        if not (snapshot.is_playing_queue and snapshot.track_position):
            raise
        # Some tracks don't have a position, or can't be started part of the way
        # through, so start from the beginning
        logging.info("Restoring without the position in the track: {}".format(e))
        again = copy.copy(snapshot)
        again.track_position = None
        again.restore()


def _announce_with_restore(
    speaker: SoCo,
    uri: str,
    title: str,
    mime_type: str,
    volume: Optional[int],
    was_fetched: Callable[[], bool] = lambda: False,
) -> Optional[str]:
    """
    Stop what's playing, play the announcement, then restore what was playing.
    The whole of the speaker's group plays the announcement.

    Returns an error message, or None. Errors aren't reported here, because
    error_report() can exit the program.
    """
    failed = "Announcement failed on '{}': ".format(speaker.player_name)
    try:
        lock = _GroupLock(speaker.group.coordinator)  # type: ignore
        lock.acquire()
    except Exception as e:
        return failed + str(e)
    try:
        return _announce_to_group(
            speaker, uri, title, mime_type, volume, failed, was_fetched
        )
    finally:
        lock.release()


def _announce_to_group(
    speaker: SoCo,
    uri: str,
    title: str,
    mime_type: str,
    volume: Optional[int],
    failed: str,
    was_fetched: Callable[[], bool],
) -> Optional[str]:
    try:
        group = speaker.group  # type: Any
        coordinator = group.coordinator
        members = [m for m in group.members if m.is_visible]
        # The coordinator is last, so that when restoring, the music starts
        # after the volumes of the other speakers have been restored
        members.sort(key=lambda m: m is coordinator)
        saved = _SavedState(coordinator, members, uri, volume)
    except Exception as e:
        return failed + str(e)

    if not saved.can_resume():
        print(
            "Warning: what's playing on '{}' can't be resumed after the"
            " announcement".format(coordinator.player_name),
            file=sys.stderr,
            flush=True,
        )

    error = None

    def cleanup() -> None:
        saved.restore()

    set_exit_cleanup(cleanup)
    try:
        # This stops the music, so set the volume before starting to play
        coordinator.play_uri(uri, title=title, mime_type=mime_type, start=False)
        if volume is not None:
            for member in members:
                if not member.fixed_volume:
                    member.volume = volume
        coordinator.play()
        _wait_until_finished(coordinator, uri, was_fetched)
    except Exception as e:
        error = failed + str(e)
    finally:
        not_restored = saved.restore()

    if not_restored:
        message = "Can't fully restore: {}".format(", ".join(not_restored))
        error = "{}. {}".format(error, message) if error else message
    return error


def _current_uri(speaker: SoCo) -> str:
    return speaker.avTransport.GetMediaInfo([("InstanceID", 0)])["CurrentURI"]


def _wait_until_finished(
    coordinator: SoCo, uri: str, was_fetched: Callable[[], bool]
) -> None:
    """
    Return when the announcement ends, is stopped or paused, or is replaced.
    Polls, because play_local_file.wait_until_stopped() can exit the program.
    """
    deadline = time.monotonic() + START_TIMEOUT
    started = False
    stopped_since = None  # type: Optional[float]
    while _current_uri(coordinator) == uri:
        info = coordinator.get_current_transport_info()
        state = info["current_transport_state"]
        if state == "PLAYING":
            started = True
        elif started and state != "TRANSITIONING":
            return
        elif state == "STOPPED" and was_fetched():
            if stopped_since is None:
                stopped_since = time.monotonic()
            elif time.monotonic() - stopped_since >= FINISHED_WAIT:
                if info.get("current_transport_status", "OK") != "OK":
                    raise RuntimeError("the speaker can't play the file")
                return
        else:
            stopped_since = None
        if not started and time.monotonic() > deadline:
            raise RuntimeError(
                "it didn't start within {:.0f} seconds".format(START_TIMEOUT)
            )
        time.sleep(POLL_INTERVAL)
