"""Plays files from the local filesystem."""

import functools
import http.client
import logging
import sys
import time
import urllib.parse
from http.server import HTTPServer
from ipaddress import IPv4Address, IPv4Network
from os import chdir, name, path
from socketserver import TCPServer, ThreadingMixIn
from threading import Thread
from typing import List, Optional, Tuple

import ifaddr  # type: ignore
from RangeHTTPServer import RangeRequestHandler  # type: ignore
from soco import SoCo  # type: ignore

from soco_cli.utils import (
    error_report,
    event_unsubscribe,
    forget_event_sub,
    remember_event_sub,
    remove_queue_entry,
    set_speaker_playing_local_file,
)

# The HTTP server port range to use
PORT_START = 54000
PORT_END = 54099

SUPPORTED_TYPES = ["MP3", "M4A", "MP4", "FLAC", "OGG", "WMA", "WAV", "AIFF", "AAC"]

MIME_TYPES = {
    "MP3": "audio/mpeg",
    "M4A": "audio/mp4",
    "MP4": "audio/mp4",
    "FLAC": "audio/flac",
    "OGG": "audio/ogg",
    "WMA": "audio/x-ms-wma",
    "WAV": "audio/wav",
    "AIFF": "audio/aiff",
    "AAC": "audio/aac",
}


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """
    Handle requests in separate threads.

    Use the MixIn approach instead of the core ThreadingHTTPServer
    class for backwards compatibility with Python 3.5+
    """

    # Downloads that are still in progress don't stop the program from exiting
    daemon_threads = True

    # On Windows, this would let two programs use the same port
    allow_reuse_address = name != "nt"

    # Whether any of the file has been sent to a speaker
    file_sent = False

    def server_bind(self) -> None:
        # HTTPServer also looks up the computer's name, which isn't needed, and
        # can take a long time
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]  # type: ignore


class MyHTTPHandler(RangeRequestHandler):
    # Handle the change to the SimpleHTTPRequestHandler __init__() in Python 3.7+
    if sys.version_info >= (3, 7):

        def __init__(self, *args, filename=None, speaker_ips=None, **kwargs):
            self.filename = filename
            self.speaker_ips = speaker_ips
            super().__init__(*args, **kwargs)

    else:

        def __init__(
            self, *args, filename=None, speaker_ips=None, directory="", **kwargs
        ):
            self.filename = filename
            self.speaker_ips = speaker_ips
            try:
                chdir(directory)
            except:
                pass
            super().__init__(*args, **kwargs)

    def _refuse(self) -> bool:
        # Only serve the specific file requested on the command line,
        # and only to Sonos speakers in the Sonos system
        error = False
        if self.path.replace("/", "") != self.filename:
            logging.info("Access to file '{}' forbidden".format(self.path))
            error = True
        if self.client_address[0] not in self.speaker_ips:
            logging.info("Access from IP '{}' forbidden".format(self.client_address[0]))
            error = True
        if error:
            RangeRequestHandler.send_error(
                self, code=403, message="SoCo-CLI HTTP Server: Access forbidden"
            )
        return error

    def do_HEAD(self) -> None:
        logging.info("Head request received by HTTP server")
        if not self._refuse():
            super().do_HEAD()

    def do_GET(self) -> None:
        logging.info("Get request received by HTTP server")
        if self._refuse():
            return

        # Forward the GET request
        try:
            super().do_GET()
        except Exception as e:
            # It's normal to hit some exceptions with Sonos
            logging.info("Exception ignored: {}".format(e))

    def copyfile(self, source, outputfile) -> None:
        super().copyfile(source, outputfile)
        self.server.file_sent = True  # type: ignore

    def guess_type(self, path):  # type: ignore
        # Use a consistent Content-Type, independent of the host's mime.types
        return get_mime_type(path) or super().guess_type(path)

    def log_message(self, format, *args) -> None:
        # Suppress HTTP logging
        return


def http_server(
    server_ip: str, directory: str, filename: str, speaker_ips: List[str]
) -> Optional[ThreadedHTTPServer]:
    # Set the directory from which to serve files, in the handler
    # Set the specific filename and client IP that are authorised
    handler = functools.partial(
        MyHTTPHandler, filename=filename, speaker_ips=speaker_ips, directory=directory
    )

    # Find an available port by trying ports in sequence
    for port in range(PORT_START, PORT_END + 1):
        try:
            httpd = ThreadedHTTPServer((server_ip, port), handler)
            logging.info("Using {}:{} for web server".format(server_ip, port))
            httpd_thread = Thread(target=httpd.serve_forever, daemon=True)
            httpd_thread.start()
            logging.info("Web server started")
            return httpd
        except OSError:
            # Assume this means that the port is in use
            logging.info(
                "Port {}:{} already in use ... trying next".format(server_ip, port)
            )
            continue
    return None


def get_server_ip(speaker: SoCo) -> Optional[str]:
    # Get the host IP address to use as a server IP for Sonos
    # on this host.

    adapters = ifaddr.get_adapters()

    # First, try to find a host IP address in the same network as the speaker
    for adapter in adapters:
        for ip in adapter.ips:
            if ip.is_IPv4 and ip.ip != "127.0.0.1":
                address = str(ip.ip)  # A string, for IPv4 addresses
                logging.info(
                    "Checking if IP address '{}' is in target speaker's network".format(
                        address
                    )
                )
                network = IPv4Network(
                    address + "/" + str(ip.network_prefix), strict=False
                )
                if IPv4Address(speaker.ip_address) in network:
                    return address

    # If that fails, try to find a host IP address that can reach the target speaker
    for adapter in adapters:
        for ip in adapter.ips:
            if ip.is_IPv4 and ip.ip != "127.0.0.1":
                address = str(ip.ip)  # A string, for IPv4 addresses
                try:
                    logging.info(
                        "Checking target speaker's reachability from IP address '{}'".format(
                            ip.ip
                        )
                    )
                    http_connection = http.client.HTTPConnection(
                        speaker.ip_address,
                        port=getattr(speaker, "port", 1400),
                        timeout=5.0,
                        # Let the system choose the port, so that several
                        # speakers can be checked at the same time
                        source_address=(address, 0),
                    )
                    http_connection.request("GET", "/status/info")
                    response = http_connection.getresponse()
                    http_connection.close()
                    if response.status == 200:
                        return address
                except:
                    continue

    return None


def wait_until_stopped(speaker: SoCo, uri: str, end_on_pause: bool):
    playing_states = ["PLAYING", "TRANSITIONING"]
    if not end_on_pause:
        playing_states.append("PAUSED_PLAYBACK")
    logging.info("Playing states = {}".format(playing_states))

    try:
        sub = speaker.avTransport.subscribe(auto_renew=True)
        remember_event_sub(sub)
    except Exception as e:
        error_report("Exception {}".format(e))
        return

    while True:
        try:
            event = sub.events.get(timeout=1.0)
            state = event.variables["transport_state"]
            logging.info("Event received: playback state = '{}'".format(state))

            if state not in playing_states:
                logging.info(
                    "Speaker '{}' in state '{}'".format(
                        speaker.player_name, event.variables["transport_state"]
                    )
                )
                break

            # Check that the expected URI is still playing
            try:
                current_uri = event.variables["current_track_meta_data"].get_uri()
            except:
                # Can only call get_uri() on certain datatypes
                current_uri = ""
            if current_uri != uri:
                logging.info("Playback URI changed: exit event wait loop")
                break

        except:
            pass

    event_unsubscribe(sub)
    forget_event_sub(sub)
    return


def is_supported_type(filename: str) -> bool:
    file_upper = filename.upper()
    for file_type in SUPPORTED_TYPES:
        if file_upper.endswith("." + file_type):
            return True
    return False


def get_mime_type(filename: str) -> Optional[str]:
    # Return the MIME type for a supported audio filename, or None
    extension = path.splitext(filename)[1]
    return MIME_TYPES.get(extension[1:].upper())


def get_uri_title_and_mime_type(uri: str) -> Tuple[str, Optional[str]]:
    # For an HTTP(S) URI ending in a supported audio file extension, return
    # a title derived from the filename and the file's MIME type. Otherwise,
    # return an empty title and None.
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme.lower() not in ["http", "https"]:
        return "", None
    filename = path.basename(urllib.parse.unquote(parsed.path))
    mime_type = get_mime_type(filename)
    if mime_type is None:
        return "", None
    return path.splitext(filename)[0], mime_type


def is_s2(speaker: SoCo) -> bool:
    # S1 systems use software versions 11.x and below; S2 uses 12.x and above
    try:
        display_version = (speaker.get_speaker_info() or {})["display_version"]
        logging.info("Speaker display version is '{}'".format(display_version))
        return int(display_version.split(".")[0]) >= 12
    except Exception as e:
        logging.info("Can't determine S1/S2 ({}) ... assuming S2".format(e))
        return True


def play_local_file(speaker: SoCo, pathname: str, end_on_pause: bool = False) -> bool:
    if not path.exists(pathname):
        error_report("File '{}' not found".format(pathname))
        return False

    directory, filename = path.split(pathname)

    if not is_supported_type(filename):
        error_report(
            "Unsupported file type; must be one of: {}".format(SUPPORTED_TYPES)
        )
        return False

    # Make filename compatible with URL naming
    url_filename = urllib.parse.quote(filename)

    server_ip = get_server_ip(speaker)
    if not server_ip:
        error_report("Can't determine an IP address for web server")
        return False
    logging.info("Using server IP address: {}".format(server_ip))

    # Start the webserver (runs in a daemon thread)
    speaker_ips = []
    for zone in speaker.all_zones:
        speaker_ips.append(zone.ip_address)
    httpd = http_server(server_ip, directory, url_filename, speaker_ips)
    if not httpd:
        error_report("Cannot create HTTP server")
        return False

    # Assemble the URI
    uri = "http://" + server_ip + ":" + str(httpd.server_port) + "/" + url_filename
    queue_index = None
    try:
        # This ensures that other running invocations of 'play_file'
        # receive their stop events, and terminate.
        logging.info("Stopping speaker '{}'".format(speaker.player_name))
        speaker.stop()

        logging.info(
            "Playing file '{}' from directory '{}'".format(filename, directory)
        )
        logging.info("Playback URI: {}".format(uri))

        # Supplying the MIME type causes SoCo to generate track metadata. This is
        # required for the S2 app to display the track (with progress), and for
        # Sonos to accept file types it doesn't infer from the extension (AAC).
        title = path.splitext(filename)[0]
        mime_type = get_mime_type(filename) or "audio/mpeg"

        if is_s2(speaker):
            # On S2, add the file to the end of the queue and play it from there.
            # add_uri_to_queue() returns a 1-based position; play/remove are 0-based.
            logging.info(
                "Add URI to queue for '{}' with title '{}', MIME type '{}'".format(
                    speaker.player_name, title, mime_type
                )
            )
            queue_index = (
                speaker.add_uri_to_queue(uri, title=title, mime_type=mime_type) - 1
            )
            logging.info("Playing file from queue index {}".format(queue_index))
            speaker.play_from_queue(queue_index)
        else:
            logging.info(
                "Send URI to '{}' for playback with title '{}', MIME type '{}'".format(
                    speaker.player_name, title, mime_type
                )
            )
            speaker.play_uri(uri, title=title, mime_type=mime_type)

        logging.info("Setting flag to stop playback on CTRL-C")
        set_speaker_playing_local_file(speaker, queue_index, uri)

        logging.info("Waiting 1s for playback to start")
        time.sleep(1.0)
        logging.info("Waiting for playback to stop")
        wait_until_stopped(speaker, uri, end_on_pause)
    finally:
        logging.info("Playback ended ... terminating web server")
        httpd.shutdown()
        logging.info("Web server terminated")
        if queue_index is not None:
            remove_queue_entry(speaker, queue_index, uri)
        set_speaker_playing_local_file(None)

    return True
