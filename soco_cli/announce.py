"""Plays a local audio file as an announcement, leaving playback as it was."""

import copy
import logging
import os
import sys
import time
import urllib.parse
from os import path
from typing import Any, List, Optional

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from soco import SoCo  # type: ignore
from soco.snapshot import Snapshot  # type: ignore

from soco_cli.audio_clip import START_TIMEOUT, AudioClip, ClipError, ClipUnsupported
from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir
from soco_cli.play_local_file import get_mime_type, get_server_ip, http_server
from soco_cli.utils import error_report, set_exit_cleanup

# The file types that Sonos can play as audio clips. Used for all speakers, so
# that the action behaves in the same way everywhere.
ANNOUNCEMENT_TYPES = ["MP3", "OGG", "WAV"]

POLL_INTERVAL = 0.2


def announce_file(speaker: SoCo, pathname: str, volume: Optional[int]) -> bool:
    if not path.isfile(pathname):
        error_report("File '{}' not found".format(pathname))
        return False

    directory, filename = path.split(path.abspath(pathname))

    if path.splitext(filename)[1][1:].upper() not in ANNOUNCEMENT_TYPES:
        error_report(
            "Unsupported file type for announcements; must be one of: {}".format(
                ", ".join(ANNOUNCEMENT_TYPES)
            )
        )
        return False

    if volume is not None and not 0 <= volume <= 100:
        error_report("Announcement volume must be from 0 to 100")
        return False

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
        error = _announce_with_restore(speaker, uri, title, mime_type, volume)
    except ClipError as e:
        error = "Announcement failed on '{}': {}".format(speaker.player_name, e)
    finally:
        set_exit_cleanup(None)
        httpd.shutdown()

    if error:
        error_report(error)
        return False
    return True


class _GroupLock:
    """
    Ensures that announcements to a group take turns. Otherwise, a second
    announcement would save the first one as what was playing.

    Works between threads and processes. The lock is released by the operating
    system if the program exits.
    """

    def __init__(self, coordinator: SoCo):
        self._path = path.join(CONFIG_DIR, "announce-{}.lock".format(coordinator.uid))
        self._file = None  # type: Any

    def acquire(self, blocking: bool = True) -> bool:
        try:
            ensure_config_dir()
            lock_file = open(self._path, "a")
        except OSError as e:
            # Better to announce without the lock than not at all
            logging.info("Can't open the lock file: {}".format(e))
            return True
        while True:
            try:
                self._lock(lock_file)
                self._file = lock_file
                return True
            except OSError:
                if not blocking:
                    lock_file.close()
                    return False
            logging.info("Waiting for another announcement to finish")
            time.sleep(POLL_INTERVAL)

    def release(self) -> None:
        # Closing the file releases the lock
        if self._file:
            self._file.close()
            self._file = None

    @staticmethod
    def _lock(lock_file: Any) -> None:
        if fcntl:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            lock_file.seek(0)
            msvcrt.locking(  # pyright: ignore
                lock_file.fileno(), msvcrt.LK_NBLCK, 1  # pyright: ignore
            )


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
                    # Use a copy, as a snapshot can't be restored twice
                    copy.copy(snapshot).restore()
                elif self._volume is not None and not speaker.fixed_volume:
                    speaker.volume = snapshot.volume
            except Exception as e:
                logging.info("Can't restore '{}': {}".format(name, e))
                failed.append(name)
        return failed


def _announce_with_restore(
    speaker: SoCo, uri: str, title: str, mime_type: str, volume: Optional[int]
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
        return _announce_to_group(speaker, uri, title, mime_type, volume, failed)
    finally:
        lock.release()


def _announce_to_group(
    speaker: SoCo,
    uri: str,
    title: str,
    mime_type: str,
    volume: Optional[int],
    failed: str,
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
        _wait_until_finished(coordinator, uri)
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


def _wait_until_finished(coordinator: SoCo, uri: str) -> None:
    """
    Return when the announcement ends, is stopped or paused, or is replaced.
    Polls, because play_local_file.wait_until_stopped() can exit the program.
    """
    deadline = time.monotonic() + START_TIMEOUT
    started = False
    while _current_uri(coordinator) == uri:
        state = coordinator.get_current_transport_info()["current_transport_state"]
        if state == "PLAYING":
            started = True
        elif started and state != "TRANSITIONING":
            return
        elif not started and time.monotonic() > deadline:
            raise RuntimeError(
                "it didn't start within {:.0f} seconds".format(START_TIMEOUT)
            )
        time.sleep(POLL_INTERVAL)
