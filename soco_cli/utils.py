"""Common utilities used across multiple modules."""

import datetime
import locale
import logging
import math
import os
import pickle
import signal

try:
    import readline
except ImportError:  # e.g. Windows
    readline = None
import sys
import threading
from collections.abc import Sequence
from platform import python_version
from time import sleep
from typing import Callable, List, Optional

import soco  # type: ignore

from soco_cli import json_output
from soco_cli.__init__ import __version__  # type: ignore
from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir
from soco_cli.match_speaker_names import AmbiguousSpeakerName, select_speaker
from soco_cli.speakers import create_soco, parse_speaker_address, speaker_address


def event_unsubscribe(sub):
    """
    Unsubscribe from events, with a try/catch wrapper, and a pause
    introduced to yield the thread.
    """

    logging.info("Unsubscribing '{}'".format(sub))
    try:
        sleep(0.2)
        sub.unsubscribe()
    except Exception as e:
        logging.info("Failed to unsubscribe: {}".format(e))
    logging.info("Unsubscribed")


INTERACTIVE = False
API = False
SINGLE_KEYSTROKE = False


def set_interactive():
    global INTERACTIVE
    INTERACTIVE = True


def set_api():
    global API
    API = True


def set_single_keystroke(sk):
    global SINGLE_KEYSTROKE
    SINGLE_KEYSTROKE = sk


# Error handling
def error_report(msg):
    # Print to stderr
    print("Error:", msg, file=sys.stderr, flush=True)
    json_output.set_failed()
    # Use os._exit() to avoid the catch-all 'except'
    if not (INTERACTIVE or API):
        logging.info("Exiting program using os._exit(1)")
        os._exit(1)


def parameter_type_error(action, required_params):
    msg = "Action '{}' takes parameter(s): {}".format(action, required_params)
    error_report(msg)


def parameter_number_error(action, parameter_number):
    msg = "Action '{}' takes {} parameter(s)".format(action, parameter_number)
    error_report(msg)


# Parameter count checking
def zero_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) != 0:
            parameter_number_error(args[1], "no")
            return False

        return f(*args, **kwargs)

    return wrapper


def one_parameter(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) != 1:
            parameter_number_error(args[1], "1")
            return False
        return f(*args, **kwargs)

    return wrapper


def zero_or_one_parameter(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) not in [0, 1]:
            parameter_number_error(args[1], "0 or 1")
            return False
        return f(*args, **kwargs)

    return wrapper


def one_or_two_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) not in [1, 2]:
            parameter_number_error(args[1], "1 or 2")
            return False
        return f(*args, **kwargs)

    return wrapper


def three_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) != 3:
            parameter_number_error(args[1], "3")
            return False
        return f(*args, **kwargs)

    return wrapper


def two_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) != 2:
            parameter_number_error(args[1], "2")
            return False
        return f(*args, **kwargs)

    return wrapper


def zero_one_or_two_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) > 2:
            parameter_number_error(args[1], "zero, one or two")
            return False
        return f(*args, **kwargs)

    return wrapper


def one_or_more_parameters(f):
    def wrapper(*args, **kwargs):
        if len(args[2]) < 1:
            parameter_number_error(args[1], "1 or more")
            return False
        return f(*args, **kwargs)

    return wrapper


# Time manipulation
def seconds_until(time_str):
    # target_time = datetime.time.fromisoformat(time_str)
    target_time = create_time_from_str(time_str)
    now_time = datetime.datetime.now().time()
    delta_target = datetime.timedelta(
        hours=target_time.hour, minutes=target_time.minute, seconds=target_time.second
    )
    delta_now = datetime.timedelta(
        hours=now_time.hour, minutes=now_time.minute, seconds=now_time.second
    )
    diff = int((delta_target - delta_now).total_seconds())
    # Ensure 'past' times are treated as future times by adding 24hr
    return diff if diff > 0 else diff + 24 * 60 * 60


def create_time_from_str(time_str):
    """Process times in HH:MM(:SS) format. Return a 'time' object."""
    if ":" not in time_str:
        raise ValueError
    parts = time_str.split(":")
    if len(parts) not in [2, 3]:
        raise ValueError
    hours = int(parts[0])
    minutes = int(parts[1])
    if len(parts) == 3:
        seconds = int(parts[2])
    else:
        seconds = 0
    # Accept time strings from 00:00:00 to 23:59:59
    if 0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59:
        return datetime.time(hour=hours, minute=minutes, second=seconds)

    raise ValueError


def convert_to_seconds(time_str):
    """
    Convert a time string to seconds.
    time_str can be one of Nh, Nm or Ns, or of the form HH:MM(:SS)
    :raises ValueError
    """
    logging.info("Converting '{}' to a number of seconds".format(time_str))
    time_str = time_str.lower()
    try:
        if ":" in time_str:  # Assume form is HH:MM:SS or HH:MM
            parts = [int(part) for part in time_str.split(":")]
            if len(parts) not in [2, 3] or min(parts) < 0:
                raise ValueError
            if len(parts) == 2:  # HH:MM
                parts.append(0)
            return parts[0] * 60 * 60 + parts[1] * 60 + parts[2]

        if time_str.endswith("s"):  # Seconds (explicit)
            duration = float(time_str[:-1])
        elif time_str.endswith("m"):  # Minutes
            duration = float(time_str[:-1]) * 60
        elif time_str.endswith("h"):  # Hours
            duration = float(time_str[:-1]) * 60 * 60
        else:  # Seconds (default)
            duration = float(time_str)
        if not math.isfinite(duration):  # 'nan' and 'inf' are valid floats
            raise ValueError
        return duration
    except (ValueError, TypeError):
        raise ValueError


# Miscellaneous
def convert_true_false(true_or_false, conversion="YesOrNo"):
    if conversion == "YesOrNo":
        return "Yes" if true_or_false is True else "No"
    if conversion == "onoroff":
        return "on" if true_or_false is True else "off"
    return None


def version():
    print("soco-cli version:   {}".format(__version__), flush=True)
    print("soco version:       {}".format(soco.__version__), flush=True)
    print("python version:     {}".format(python_version()), flush=True)
    print("command path:       {}".format(sys.argv[0]), flush=True)


def docs():
    version = "v{}".format(__version__)
    if __version__.endswith("+"):
        url = "https://github.com/avantrec/soco-cli/blob/next_version/README.md"
    else:
        url = "https://github.com/avantrec/soco-cli/blob/{}/README.md".format(version)
    print("Online documentation for {}: {}".format(version, url), flush=True)


def logo():
    version = "v{}".format(__version__)
    if __version__.endswith("+"):
        url = "https://raw.githubusercontent.com/avantrec/soco-cli/next_version/assets/soco-cli-logo-01-large.png"
    else:
        url = "https://raw.githubusercontent.com/avantrec/soco-cli/{}/assets/soco-cli-logo-01-large.png".format(
            version
        )
    print("SoCo-CLI Logo: {}".format(url), flush=True)


# Suspend signal handling processing for 'exec' in interactive shell
suspend_sighandling = False


def set_suspend_sighandling(suspend=True):
    global suspend_sighandling
    logging.info("Setting 'suspend_sighandling' to '{}'".format(suspend))
    suspend_sighandling = suspend


# Flag set when CTRL-C interrupts a suspended-sighandling subprocess
_ctrl_c_interrupted = False


def set_ctrl_c_interrupted(value=True):
    global _ctrl_c_interrupted
    _ctrl_c_interrupted = value


def get_ctrl_c_interrupted():
    return _ctrl_c_interrupted


# Stop a stream if playing a local file, and remove its queue entry
speaker_playing_local_file = None
local_file_queue_index = None
local_file_uri = None


def set_speaker_playing_local_file(speaker, queue_index=None, uri=None):
    global speaker_playing_local_file, local_file_queue_index, local_file_uri
    if speaker:
        logging.info(
            "Setting speaker playing local file to '{}'".format(speaker.player_name)
        )
    else:
        logging.info("No speaker playing local file")
    speaker_playing_local_file = speaker
    local_file_queue_index = queue_index
    local_file_uri = uri


# Called once if a signal ends the program, because os._exit() is used and
# 'finally' blocks don't run
_exit_cleanup = None  # type: Optional[Callable[[], None]]


def set_exit_cleanup(func: Optional[Callable[[], None]]) -> None:
    global _exit_cleanup
    _exit_cleanup = func


def _run_exit_cleanup() -> None:
    func = _exit_cleanup
    # Clear it first, so that a second signal exits immediately
    set_exit_cleanup(None)
    if func is None:
        return
    logging.info("Running cleanup before exit")
    try:
        func()
    except Exception as e:
        logging.info("Exception ignored: {}".format(e))


def _queue_entry_has_uri(speaker, index, uri):
    queue = speaker.get_queue(start=index, max_items=1)
    return len(queue) == 1 and queue[0].resources and queue[0].resources[0].uri == uri


def remove_queue_entry(speaker, queue_index, uri):
    """
    Remove the queue entry for 'uri'. It's expected at 'queue_index', but
    the queue may have changed meanwhile, in which case search for it.
    """
    try:
        if not _queue_entry_has_uri(speaker, queue_index, uri):
            logging.info("Queue entry at index {} has changed".format(queue_index))
            queue_index = None
            start = 0
            while queue_index is None:
                queue = speaker.get_queue(start=start, max_items=100)
                if len(queue) == 0:
                    logging.info("No queue entry found for '{}'".format(uri))
                    return
                for offset, item in enumerate(queue):
                    if item.resources and item.resources[0].uri == uri:
                        queue_index = start + offset
                        break
                start += len(queue)
        logging.info("Removing queue entry at index {}".format(queue_index))
        speaker.remove_from_queue(queue_index)
    except Exception as e:
        logging.info("Exception ignored: {}".format(e))


def _end_program(signal_received):
    """
    End the program as the signal would have done without a handler. This is how
    a shell knows that a script should also stop. It gives the exit code as 130
    for CTRL-C, or 143 for SIGTERM.
    """
    logging.info("Ending the program due to signal {}".format(signal_received))
    if os.name != "nt":
        signal.signal(signal_received, signal.SIG_DFL)
        os.kill(os.getpid(), signal_received)
    os._exit(128 + signal_received)


def allow_any_output():
    """
    Escape any characters that the output can't show, e.g., on Windows if it goes
    to a file. Otherwise, printing them is an error.
    """
    for stream in (sys.stdout, sys.stderr):
        # Not possible with Python 3.6 and earlier
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure and getattr(stream, "errors", None) == "strict":
            reconfigure(errors="backslashreplace")


def sig_handler(signal_received, frame):
    logging.info("Caught signal: {}".format(signal_received))

    if suspend_sighandling:
        if signal_received == signal.SIGINT:
            set_ctrl_c_interrupted(True)
        logging.info("Signal handling suspended ... ignoring")
        return

    # Restore stdout and stderr ... these have been redirected if
    # api.run_command() was used. Only this thread's capture is ended.
    # Imported here because the api module imports this one.
    from soco_cli.api import _end_thread_capture

    _end_thread_capture()

    # Prevent SIGINT (CTRL-C) exit: untidy exit from readline can leave
    # some terminals in a broken state
    if signal_received == signal.SIGINT:
        if SINGLE_KEYSTROKE:
            logging.info("SINGLE_KEYSTROKE set ... preventing exit")
            print("\nPlease use 'x' to exit >> ", end="", flush=True)
            return

        if INTERACTIVE:
            logging.info("INTERACTIVE set ... preventing exit")
            print("\nPlease use 'exit' to terminate the shell > ", end="", flush=True)
            if os.name == "nt":
                print(flush=True)
            return

    # Allow SIGTERM termination, but issue warning if interactive
    if signal_received == signal.SIGTERM and INTERACTIVE:
        print("\nSoCo-CLI process terminating ...", flush=True)
        print(
            "This can leave some terminals in a misconfigured state.",
            flush=True,
        )

    if speaker_playing_local_file:
        logging.info(
            "Speaker '{}': 'play_file' active ... stopping".format(
                speaker_playing_local_file.player_name
            )
        )
        speaker_playing_local_file.stop()
        if local_file_queue_index is not None:
            remove_queue_entry(
                speaker_playing_local_file, local_file_queue_index, local_file_uri
            )

    _run_exit_cleanup()

    logging.info("Unsubscribing from event notifications")
    unsub_all_remembered_event_subs()

    print("", file=json_output.message_stream(), flush=True)
    _end_program(signal_received)


class RewindableList(Sequence):
    """
    This is a just-enough-implementation class to provide a list
    that can be rewound during iteration.
    """

    def __init__(self, items=[]):
        self._items = items
        self._index = 0

    def __iter__(self):
        self.rewind()
        return self

    def __getitem__(self, item):
        return self._items[item]

    def __len__(self):
        return len(self._items)

    def __next__(self):
        if self._index < len(self._items):
            item = self._items[self._index]
            self._index += 1
            return item
        raise StopIteration

    def rewind(self):
        self._index = 0

    def rewind_to(self, index):
        if len(self._items) == 0 and index == 0:
            self._index = 0
        elif 0 <= index < len(self._items):
            self._index = index
        else:
            raise IndexError

    def __str__(self):
        return str(self._items)

    def index(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        # The current position (not Sequence.index(value))
        return self._index

    def insert(self, index, element):
        self._items.insert(index, element)
        if index <= self._index:
            self._index += 1

    def pop_next(self):
        item = self._items.pop(0)
        if self._index != 0:
            self._index -= 1
        return item


# Set up logging
LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


def set_logging(log_level: str) -> None:
    """Raises ValueError if the level isn't valid. Can be used more than once."""
    log_level = log_level.lower()
    if log_level == "none":
        # Disables all logging (i.e., CRITICAL and below)
        logging.disable(logging.CRITICAL)
        return
    if log_level not in LOG_LEVELS:
        raise ValueError("Invalid log level: '{}'".format(log_level))
    logging.disable(logging.NOTSET)
    # This does nothing if logging has already been used
    logging.basicConfig(
        format="%(asctime)s %(filename)s:%(lineno)s - %(funcName)s() - %(message)s"
    )
    logging.getLogger().setLevel(LOG_LEVELS[log_level])


def configure_logging(log_level: str) -> None:
    try:
        set_logging(log_level)
    except ValueError:
        error_report(
            "--log takes one of: NONE, DEBUG, INFO, WARN(ING), ERROR, CRITICAL"
        )


# Local speaker list operations
speaker_list = None


def set_speaker_list(s):
    global speaker_list
    speaker_list = s


class SpeakerCache:
    def __init__(self, max_threads=256, scan_timeout=0.1, min_netmask=24):
        # _cache contains (soco_instance, speaker_name) tuples
        self._cache = set()
        self._scan_done = False
        self._discovery_done = False
        self._max_threads = max_threads
        self._scan_timeout = scan_timeout
        self._min_netmask = min_netmask

    @property
    def exists(self):
        return bool(self._cache)

    def cache_speakers(self, speakers):
        logging.info("Adding speakers to cache: {}".format(speakers))
        for speaker in speakers:
            try:
                self._cache.add((speaker, speaker.player_name))
            except Exception as e:
                logging.info("Can't get the name of {}: {}".format(speaker, e))

    def discover(self, reset=False):
        if self._scan_done and not reset:
            # Discovery only finds one Sonos system, but a scan finds them all
            logging.info("Full discovery scan already done, and reset not requested")
            return
        if not self._discovery_done or reset:
            # Clear the current cache
            self._cache = set()
            self._scan_done = False
            speakers = soco.discovery.discover(
                allow_network_scan=True,
                max_threads=self._max_threads,
                scan_timeout=self._scan_timeout,
                min_netmask=self._min_netmask,
            )
            if speakers:
                self.cache_speakers(speakers)
            else:
                logging.info("No speakers found to cache")
            self._discovery_done = True

    def scan(self, reset=False, scan_timeout_override=None):
        if not self._scan_done or reset:
            # Clear the current cache
            self._cache = set()
            self._scan_done = False
            scan_timeout = (
                scan_timeout_override if scan_timeout_override else self._scan_timeout
            )
            logging.info(
                "Performing full discovery scan with timeout = {}s".format(scan_timeout)
            )
            speakers = soco.discovery.scan_network(
                multi_household=True,
                max_threads=self._max_threads,
                scan_timeout=scan_timeout,
                min_netmask=self._min_netmask,
            )
            if speakers:
                self.cache_speakers(speakers)
                self._scan_done = True
            else:
                logging.info("No speakers found to cache")
        else:
            logging.info("Full discovery scan already done, and reset not requested")

    def add(self, speaker):
        logging.info("Adding speaker to cache")
        self._cache.add((speaker, speaker.player_name))

    @staticmethod
    def _select(name, speakers):
        """
        Find a speaker by name, from (speaker, speaker_name) tuples. Raises
        AmbiguousSpeakerName if more than one speaker has exactly this name.
        """
        try:
            return select_speaker(
                name, [(s, s_name, speaker_address(s)) for s, s_name in speakers]
            )
        except AmbiguousSpeakerName as e:
            if e.exact:
                raise
            error_report(str(e))
            return None

    def find_indirect(self, name):
        found = []
        for cached, _ in self._cache:
            try:
                zones = [(zone, zone.player_name) for zone in cached.visible_zones]
            except Exception as e:
                logging.info("Can't get the zones from {}: {}".format(cached, e))
                continue
            found.extend(zones)
        return self._select(name, found)

    def find(self, name):
        return self._select(name, self._cache)

    def get_all_speakers(self, use_scan=False):
        if use_scan:
            self.scan()
        else:
            self.discover()
        return self._cache

    def get_all_speaker_names(self, use_scan=False):
        if use_scan:
            self.scan()
        else:
            self.discover()
        names = [speaker[1] for speaker in self._cache]
        names.sort()
        return names

    def rename_speaker(self, old_name, new_name, renamed=None):
        """
        Update the name of a speaker in the cache. Other Sonos systems can have
        a speaker with the same name, so 'renamed' is the speaker, if supplied.
        """
        for speaker in self._cache:
            if speaker[1] == old_name and renamed in (None, speaker[0]):
                logging.info("Updating speaker cache with new name")
                self._cache.remove(speaker)
                self._cache.add((speaker[0], new_name))
                return True
        logging.info("Speaker with name '{}' not found".format(old_name))
        return False


SPKR_CACHE = None


# Single instance of the speaker cache
def create_speaker_cache(max_threads=256, scan_timeout=1.0, min_netmask=24):
    global SPKR_CACHE
    SPKR_CACHE = SpeakerCache(
        max_threads=max_threads, scan_timeout=scan_timeout, min_netmask=min_netmask
    )


def speaker_cache():
    """Return the global speaker cache object"""
    return SPKR_CACHE


def ensure_speaker_cache():
    """Return the global speaker cache, creating it if it hasn't been yet."""
    if SPKR_CACHE is None:
        create_speaker_cache()
    assert SPKR_CACHE is not None
    return SPKR_CACHE


def require_local_speaker_list():
    """Return the local speaker list; it must have been set up already."""
    if speaker_list is None:
        raise RuntimeError("The local speaker list hasn't been set up")
    return speaker_list


def local_speaker_list():
    """Return the global speaker list object"""
    return speaker_list


def get_speaker(name, local=False):
    # Use an IP address, optionally with a port: 'ip_address:port'
    # (Allow the use of an IP address even if 'local' is specified)
    address = parse_speaker_address(name)
    if address:
        logging.info("Using IP address instead of speaker name")
        return create_soco(*address)

    # Use the local speaker list
    if local:
        logging.info("Using local speaker list")
        return require_local_speaker_list().find(name)

    # Use discovery
    # Try various lookup methods in order of expense,
    # and cache results where possible
    try:
        return _discover_speaker(name)
    except AmbiguousSpeakerName as e:
        # Looking further can only find more speakers with the name
        error_report(str(e))
        return None


def _discover_speaker(name):
    cache = ensure_speaker_cache()
    logging.info("Trying direct cache lookup")
    speaker = cache.find(name)
    if not speaker:
        logging.info("Trying indirect cache lookup")
        speaker = cache.find_indirect(name)
    if not speaker:
        logging.info("Trying standard discovery with network scan fallback")
        cache.discover()
        speaker = cache.find(name)
    if not speaker:
        logging.info("Trying network scan discovery")
        cache.scan()
        speaker = cache.find(name)
    if speaker:
        logging.info("Successful speaker discovery")
    else:
        logging.info("Failed to discover speaker")
    return speaker


def get_right_hand_speaker(left_hand_speaker):
    # Get the right-hand speaker of a stereo pair when the
    # left-hand speaker is supplied
    if not left_hand_speaker.is_visible:
        # If not visible, this is not a left-hand speaker
        logging.info("Speaker is not visible: not a left-hand speaker")
        return None

    # Find the speaker which is not visible, for which the
    # left-hand speaker is the coordinator, and not a Sub
    for rh_speaker in left_hand_speaker.all_zones:
        if (
            speaker_address(rh_speaker.group.coordinator)
            == speaker_address(left_hand_speaker)
            and not rh_speaker.is_visible
            and "sub" not in rh_speaker.get_speaker_info()["model_name"].lower()
        ):
            logging.info(
                "Found right-hand speaker: {} / {}".format(
                    rh_speaker.player_name, rh_speaker.ip_address
                )
            )
            return rh_speaker
    logging.info("Right-hand speaker not found")
    return None


def rename_speaker_in_cache(speaker, old_name, new_name, use_local_speaker_list=True):
    if use_local_speaker_list:
        return require_local_speaker_list().rename(
            old_name, new_name, speaker_address(speaker)
        )
    return ensure_speaker_cache().rename_speaker(old_name, new_name, speaker)


# Argument processing
def configure_common_args(parser):
    """Set up the optional arguments common across the command line programs"""
    parser.add_argument(
        "--network-discovery-threads",
        "-t",
        type=int,
        default=256,
        help="Maximum number of threads for Sonos network discovery",
    )
    parser.add_argument(
        "--network-discovery-timeout",
        "-n",
        type=float,
        default=1.0,
        help="Network timeout for Sonos device scan (seconds)",
    )
    parser.add_argument(
        "--min_netmask",
        "--min-netmask",
        "-m",
        type=int,
        default=24,
        help="Minimum netmask for Sonos device scan (integer 0-32)",
    )
    parser.add_argument(
        "--version",
        "-v",
        action="store_true",
        default=False,
        help="Print the SoCo-CLI and SoCo versions and exit",
    )
    parser.add_argument(
        "--log",
        type=str,
        default="NONE",
        help=(
            "Set the logging level: 'NONE' (default) |'CRITICAL' | 'ERROR' | 'WARN'|"
            " 'INFO' | 'DEBUG'"
        ),
    )
    parser.add_argument(
        "--docs",
        action="store_true",
        default=False,
        help="Print the URL to the online documentation",
    )
    parser.add_argument(
        "--logo",
        action="store_true",
        default=False,
        help="Print the URL to the SoCo-CLI logo",
    )
    parser.add_argument(
        "--check_for_update",
        "--check-for-update",
        action="store_true",
        default=False,
        help="Check for a more recent version of SoCo-CLI",
    )


def check_args(args):
    """Check values of parameters. Returns None, or an error message."""
    message = ""
    if not 0 <= args.min_netmask <= 32:
        message = (
            message + "\n    Option 'min_netmask' must be an integer between 0 and 32"
        )
    if not 0.0 <= args.network_discovery_timeout <= 60.0:
        message = message + "\n    Option 'network_timeout' must be between 0.0 and 60s"
    if not 1 <= args.network_discovery_threads <= 32000:
        message = message + "\n    Option 'threads' must be between 1 and 32000"
    if message == "":
        return None
    return message


def read_text_lines(filename: str) -> List[str]:
    """
    Read the lines of a file that's probably UTF-8, with or without a byte
    order mark, but could use the system's encoding, or an older Windows one.
    """
    for encoding in ["utf-8-sig", locale.getpreferredencoding(False)]:
        try:
            with open(filename, "r", encoding=encoding) as f:
                return f.readlines()
        except UnicodeDecodeError:
            logging.info("File '{}' is not in {}".format(filename, encoding))
    with open(filename, "r", encoding="cp1252", errors="replace") as f:
        return f.readlines()


pathname = os.path.join(CONFIG_DIR, "saved_search.pickle")


def save_search(result):
    ensure_config_dir(os.path.dirname(pathname))
    with open(pathname, "wb") as f:
        pickle.dump(result, f)
    logging.info("Saved search results at {}".format(pathname))
    return True


def read_search():
    if os.path.exists(pathname):
        logging.info("Loading search results from {}".format(pathname))
        try:
            with open(pathname, "rb") as f:
                return pickle.load(f)
        except Exception as e:
            logging.info("Failed to load search results: %s", e)
    return None


queue_pathname = os.path.join(CONFIG_DIR, "queue_insertion_position.pickle")


def save_queue_insertion_position(queue_position: int):
    ensure_config_dir(os.path.dirname(queue_pathname))
    with open(queue_pathname, "wb") as f:
        pickle.dump(queue_position, f)
    logging.info("Saved queue position at {}".format(queue_pathname))
    return True


def read_queue_insertion_position() -> int:
    if os.path.exists(queue_pathname):
        logging.info("Loading queue_position from {}".format(queue_pathname))
        try:
            with open(queue_pathname, "rb") as f:
                return pickle.load(f)
        except Exception as e:
            logging.info("Failed to load queue_position: %s", e)
            raise e
    else:
        logging.info("No saved queue_position")
        raise FileNotFoundError


# Interactive shell history file
SOCO_CLI_DIR = CONFIG_DIR
HIST_FILE = os.path.join(SOCO_CLI_DIR, "shell-history.txt")
HIST_LEN = 50


def save_readline_history():
    if readline is None:
        return
    if not _confirm_soco_cli_dir():
        return
    logging.info("Saving shell history file: {}".format(HIST_FILE))
    try:
        readline.write_history_file(HIST_FILE)
    except Exception as e:
        logging.info("Error saving shell history file: {}".format(e))


def get_readline_history():
    if readline is None:
        return
    if not os.path.exists(HIST_FILE):
        logging.info("No shell history file found: {}".format(HIST_FILE))
        return

    logging.info("Reading shell history file: {}".format(HIST_FILE))
    try:
        readline.read_history_file(HIST_FILE)
        readline.set_history_length(HIST_LEN)
    except Exception as e:
        logging.info("Error reading shell history file: {}".format(e))


def pretty_print_values(items, indent=2, separator=":", spacing=3, sort_by_key=False):
    """
    Print a list of keys and values.

    Args:
        items (dict): The keys and values to print.
        indent (int): Number of spaces to use as initial indentation.
        separator (str): The separator character(s) between the key and value.
        spacing (int): The minimum gap between the separator and
            the value.
        sort_by_key (bool): Whether to sort by item key.

    Example:
        One:     First
        Two:     Second
        Three:   Third
    """
    if len(items) == 0:
        return
    longest = max(len(key) for key in items)
    prefix = " " * indent
    key_vals = items.items()
    if sort_by_key:
        key_vals = sorted(key_vals)
    for key, value in key_vals:
        spacer = " " * (spacing + longest - len(key))
        print("{}{}{}{}{}".format(prefix, key, separator, spacer, value))


def playback_state(state):
    """
    Generate user-friendly playback states.

    Args:
        state (str): The Sonos-supplied state string.

    Returns:
        str: A user-friendly playback state description.
    """
    playback_mapping = {
        "STOPPED": "stopped",
        "PAUSED_PLAYBACK": "paused",
        "PLAYING": "in progress",
        "TRANSITIONING": "in a transitioning state",
    }
    try:
        return playback_mapping[state]
    except KeyError:
        return "unknown"


# Ensure that event subscriptions are cleared on CTRL-C. Actions can run on
# several threads at once (HTTP API server, MCP server), so guard the set.
SUBS_LIST = set()
SUBS_LOCK = threading.Lock()


def _confirm_soco_cli_dir() -> bool:
    if ensure_config_dir(SOCO_CLI_DIR):
        return True
    error_report("Failed to create directory '{}'".format(SOCO_CLI_DIR))
    return False


def remember_event_sub(sub):
    logging.info("Adding event subscription record: '{}'".format(sub))
    with SUBS_LOCK:
        SUBS_LIST.add(sub)


def forget_event_sub(sub):
    """Forget a subscription record; return whether it was remembered."""
    logging.info("Removing event subscription record: '{}'".format(sub))
    with SUBS_LOCK:
        try:
            SUBS_LIST.remove(sub)
            return True
        except KeyError:
            return False


def unsub_remembered_event_sub(sub):
    """
    Unsubscribe from one subscription, if it's still remembered.

    Use this (not unsub_all_remembered_event_subs()) to clean up after an
    action: other threads may have subscriptions of their own.
    """
    if sub is not None and forget_event_sub(sub):
        event_unsubscribe(sub)


def unsub_all_remembered_event_subs():
    with SUBS_LOCK:
        subs = list(SUBS_LIST)
        SUBS_LIST.clear()
    for sub in subs:
        try:
            event_unsubscribe(sub)
        except Exception:
            break


def find_by_name(items, name):
    """
    Find an item by strict then fuzzy match on its .title attribute.

    Returns the first matched item, or None if not found.
    """
    for item in items:
        if name == item.title:
            logging.info("Strict match '{}' found".format(item.title))
            return item
    if not name.strip():  # Would match everything
        return None
    name_lower = name.lower()
    for item in items:
        if name_lower in item.title.lower():
            logging.info("Fuzzy match '{}' found".format(item.title))
            return item
    return None


def how_to_play_favourite(favourite):
    """
    Find out how a Sonos favourite is played.

    Returns "direct" (e.g., a radio station), "queue" (e.g., an album) or
    "shortcut" (it can only be browsed, not played). Returns None if this isn't
    known, which includes all favourites with SoCo versions before v0.34.0.
    """
    try:
        if not favourite.is_playable:
            return "shortcut"
        return "queue" if favourite.is_queueable else "direct"
    except Exception as e:
        logging.info("Can't tell how to play '{}': {}".format(favourite.title, e))
        return None


def find_unique_by_name(items, name, description):
    """
    Find an item by its .title attribute, for actions that change or delete it.
    Unlike find_by_name(), a fuzzy match must be unique.

    Returns an (item, error_message) tuple. The 'description' says what the
    items are (e.g., 'playlist'), for use in the message.
    """
    for item in items:
        if name == item.title:
            logging.info("Strict match '{}' found".format(item.title))
            return item, ""
    matches = []
    if name.strip():  # Otherwise, it would match everything
        matches = [item for item in items if name.lower() in item.title.lower()]
    if len(matches) == 1:
        logging.info("Fuzzy match '{}' found".format(matches[0].title))
        return matches[0], ""
    if len(matches) > 1:
        return None, "'{}' matches more than one {}: {}".format(
            name, description, ", ".join("'{}'".format(m.title) for m in matches)
        )
    return None, "{} '{}' not found".format(description.capitalize(), name)


def queue_is_empty(speaker):
    """Return True and report error if the queue is empty, otherwise False."""
    if speaker.queue_size == 0:
        error_report("Queue is empty")
        return True
    return False


def create_list_of_items_from_range(range_definition: str, upper_limit: int):
    """
    Take a range string and generate a set of items defined by the
    range.
    """
    if "all" in range_definition.lower():
        return [item for item in range(1, upper_limit + 1)]
    items_set = set()
    for range_element in range_definition.split(","):
        # Check for a range ('x-y') instead of a single integer
        if "-" in range_element:
            rng = range_element.split("-")
            if len(rng) != 2:
                raise IndexError(
                    "Invalid range specification '{}'".format(range_element)
                )
            index_1 = int(rng[0])
            index_2 = int(rng[1])
            if index_1 > index_2:  # Reverse the indices
                index_2, index_1 = index_1, index_2
            if not (0 < index_1 <= upper_limit and index_1 <= index_2 <= upper_limit):
                raise IndexError("Item(s) out of range in '{}'".format(range_element))
            for i in range(index_1, index_2 + 1):
                items_set.add(i)
        else:
            index = int(range_element)
            if not 0 < index <= upper_limit:
                raise IndexError("Item out of range '{}'".format(range_element))
            items_set.add(index)
    return sorted(list(items_set))
