"""
Plays Sonos audio clips, which are mixed over whatever a speaker is playing.

Clips use the speaker's local WebSocket API, which isn't covered by SoCo.
Some older speakers don't support them (e.g., the Play:1 and Connect).
"""

import json
import logging
import ssl
import time
from typing import Any, Dict, Optional, Tuple

import websocket  # type: ignore
from soco import SoCo  # type: ignore

PORT = 1443
NAMESPACE = "audioClip:1"
SUBPROTOCOL = "v1.api.smartspeaker.audio"
# Speakers require a key, but accept this placeholder
API_KEY = "123e4567-e89b-12d3-a456-426655440000"
APP_ID = "com.avantrec.soco-cli"

# Timeouts, in seconds
CONNECT_TIMEOUT = 5.0
START_TIMEOUT = 10.0
PING_INTERVAL = 15.0

UNSUPPORTED_ERRORS = ["ERROR_UNSUPPORTED_NAMESPACE", "ERROR_NOT_CAPABLE"]
FAILED_STATUSES = ["ERROR", "DISMISSED", "INTERRUPTED"]


class ClipUnsupported(Exception):
    """The speaker doesn't support audio clips."""


class ClipError(Exception):
    """The clip couldn't be played, or didn't complete."""


class AudioClip:
    """A single audio clip on a single speaker."""

    def __init__(self, speaker: SoCo):
        self._speaker = speaker
        self._ws = None  # type: Any
        self._clip_id = None  # type: Optional[str]
        self._household_id = None  # type: Optional[str]

    @property
    def is_loaded(self) -> bool:
        """Whether the speaker has accepted the clip, so it can be cancelled."""
        return self._clip_id is not None

    def prepare(self) -> None:
        """
        Connect to the speaker, so that play() can start the clip promptly.

        Raises ClipUnsupported if the speaker can't play clips, or ClipError
        for any other failure.
        """
        self._ws = self._connect()
        try:
            self._command(self._ws, "subscribe", {})
        except (OSError, ValueError, websocket.WebSocketException) as e:
            self.close()
            raise ClipError("Lost contact with the speaker: {}".format(e)) from e
        except BaseException:
            self.close()
            raise

    def play(self, url: str, volume: Optional[int]) -> None:
        """
        Play the clip at 'url', returning when it has finished. Calls
        prepare() if that hasn't been done, and raises the same exceptions.
        """
        options = {
            "name": "SoCo-CLI",
            "appId": APP_ID,
            "streamUrl": url,
        }  # type: Dict[str, Any]
        if volume is not None:
            options["volume"] = volume

        if self._ws is None:
            self.prepare()
        try:
            self._clip_id = self._command(self._ws, "loadAudioClip", options).get("id")
            logging.info("Audio clip loaded: id = '{}'".format(self._clip_id))
            self._wait_until_done(self._ws)
        except (OSError, ValueError, websocket.WebSocketException) as e:
            raise ClipError("Lost contact with the speaker: {}".format(e)) from e
        finally:
            self.close()

    def close(self) -> None:
        """Close the connection, if there is one."""
        ws, self._ws = self._ws, None
        if ws is not None:
            ws.close()

    def cancel(self) -> None:
        """
        Stop the clip, if there is one.

        Uses its own connection, so that it can be called from a signal
        handler that has interrupted play().
        """
        if self._clip_id is None:
            return
        ws = self._connect()
        try:
            self._command(ws, "cancelAudioClip", {"id": self._clip_id})
        finally:
            ws.close()

    def _get_household_id(self) -> str:
        """
        Return the full household ID, which has a suffix that isn't included
        in SoCo's 'household_id'. S1 systems reject the ID without it.
        """
        if self._household_id is None:
            full_id = None
            try:
                attributes = self._speaker.zoneGroupTopology.GetZoneGroupAttributes()
                full_id = attributes.get("CurrentMuseHouseholdId")
            except Exception as e:
                logging.info("Can't get the full household ID: {}".format(e))
            self._household_id = str(full_id or self._speaker.household_id)
        return self._household_id

    def _connect(self) -> Any:
        url = "wss://{}:{}/websocket/api".format(self._speaker.ip_address, PORT)
        try:
            return websocket.create_connection(
                url,
                timeout=CONNECT_TIMEOUT,
                # Speakers use self-signed certificates
                sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False},
                header=["X-Sonos-Api-Key: " + API_KEY],
                subprotocols=[SUBPROTOCOL],
            )
        except ConnectionRefusedError as e:
            raise ClipUnsupported("Connection refused") from e
        except (OSError, websocket.WebSocketException) as e:
            raise ClipError("Can't connect to the speaker: {}".format(e)) from e

    def _command(self, ws: Any, command: str, options: Dict[str, Any]) -> Dict:
        header = {
            "namespace": NAMESPACE,
            "command": command,
            "playerId": self._speaker.uid,
            "householdId": self._get_household_id(),
        }
        ws.send(json.dumps([header, options]))
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            header, body = self._receive(ws, deadline)
            if header.get("response") != command:
                continue
            if header.get("success"):
                return body
            code = body.get("errorCode")
            if code in UNSUPPORTED_ERRORS:
                raise ClipUnsupported(code)
            raise ClipError("{} ({})".format(code, body.get("reason")))

    @staticmethod
    def _receive(ws: Any, deadline: Optional[float]) -> Tuple[Dict, Dict]:
        """
        Return the next message. If there's a deadline, it must arrive by
        then. Otherwise, wait for as long as the speaker answers pings.
        """
        pinged = False
        while True:
            timeout = PING_INTERVAL
            if deadline is not None:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise ClipError(
                        "No response within {:.0f} seconds".format(START_TIMEOUT)
                    )
            ws.settimeout(timeout)
            try:
                opcode, data = ws.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException:
                if deadline is not None:
                    raise ClipError(
                        "No response within {:.0f} seconds".format(START_TIMEOUT)
                    )
                if pinged:
                    raise
                ws.ping()
                pinged = True
                continue
            pinged = False
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                raise ClipError("The speaker closed the connection")
            if opcode == websocket.ABNF.OPCODE_TEXT:
                header, body = json.loads(data.decode("utf-8"))
                return header, body

    def _wait_until_done(self, ws: Any) -> None:
        # The clip must start in good time, but can then be of any length
        deadline = time.monotonic() + START_TIMEOUT  # type: Optional[float]
        while True:
            _, body = self._receive(ws, deadline)
            for clip in body.get("audioClips", []):
                if clip.get("id") != self._clip_id:
                    continue
                status = clip.get("status")
                logging.info("Audio clip status: '{}'".format(status))
                if status == "DONE":
                    return
                if status in FAILED_STATUSES:
                    raise ClipError("The clip didn't complete: {}".format(status))
                if status == "ACTIVE":
                    deadline = None
