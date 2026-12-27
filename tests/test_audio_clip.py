"""Tests for audio_clip.py, using a fake WebSocket."""

import json
import ssl
from types import SimpleNamespace

import pytest
import websocket

from soco_cli import audio_clip
from soco_cli.audio_clip import AudioClip, ClipError, ClipUnsupported

URL = "http://192.168.0.2:54000/bell.mp3"


def make_speaker(get_attributes):
    return SimpleNamespace(
        ip_address="192.168.0.42",
        uid="RINCON_1",
        household_id="Sonos_HH",
        player_name="K",
        zoneGroupTopology=SimpleNamespace(GetZoneGroupAttributes=get_attributes),
    )


SPEAKER = make_speaker(lambda: {"CurrentMuseHouseholdId": "Sonos_HH.full"})


def reply(command, success=True, body=None):
    return [{"response": command, "success": success}, body or {}]


def loaded():
    return reply("loadAudioClip", body={"id": "ours", "status": "INACTIVE"})


def status(*clips):
    return [
        {"name": "audioClipStatus", "type": "audioClipStatus"},
        {"audioClips": [{"id": i, "status": s} for i, s in clips]},
    ]


class FakeSocket:
    """Replays messages. An exception in the list is raised."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []
        self.timeouts = []
        self.pings = 0
        self.closed = False

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def send(self, data):
        self.sent.append(json.loads(data))

    def ping(self):
        self.pings += 1

    def recv_data(self, control_frame=False):
        if not self.messages:
            raise AssertionError("Read past the last message")
        message = self.messages.pop(0)
        if isinstance(message, BaseException):
            raise message
        if isinstance(message, tuple):
            return message
        return websocket.ABNF.OPCODE_TEXT, json.dumps(message).encode()

    def close(self):
        self.closed = True


@pytest.fixture
def connect(monkeypatch):
    """Returns a function that sets the messages of the next connection."""
    calls = []

    def set_messages(*messages):
        sock = FakeSocket(messages)

        def create_connection(url, **kwargs):
            calls.append((url, kwargs))
            return sock

        monkeypatch.setattr(
            audio_clip.websocket, "create_connection", create_connection
        )
        sock.calls = calls
        return sock

    return set_messages


def test_returns_when_clip_is_done(connect):
    sock = connect(
        reply("subscribe"),
        loaded(),
        status(("ours", "ACTIVE")),
        status(("ours", "DONE")),
    )
    AudioClip(SPEAKER).play(URL, None)
    assert sock.messages == []
    assert sock.closed


def test_requests_name_the_player_and_household(connect):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    AudioClip(SPEAKER).play(URL, None)
    assert [h["command"] for h, _ in sock.sent] == ["subscribe", "loadAudioClip"]
    for header, _ in sock.sent:
        assert header["namespace"] == "audioClip:1"
        assert header["playerId"] == "RINCON_1"
        assert header["householdId"] == "Sonos_HH.full"
    assert sock.sent[1][1]["streamUrl"] == URL


def test_connects_without_verifying_the_self_signed_certificate(connect):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    AudioClip(SPEAKER).play(URL, None)
    url, kwargs = sock.calls[0]
    assert url == "wss://192.168.0.42:1443/websocket/api"
    assert kwargs["sslopt"] == {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}


@pytest.mark.parametrize("volume", [0, 30])
def test_volume_is_sent_if_given(connect, volume):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    AudioClip(SPEAKER).play(URL, volume)
    assert sock.sent[1][1]["volume"] == volume


def test_volume_is_omitted_if_not_given(connect):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    AudioClip(SPEAKER).play(URL, None)
    assert "volume" not in sock.sent[1][1]


def no_attributes():
    raise RuntimeError("Unknown action")


@pytest.mark.parametrize(
    "get_attributes", [dict, lambda: {"CurrentMuseHouseholdId": ""}, no_attributes]
)
def test_short_household_id_is_used_if_there_is_no_full_one(connect, get_attributes):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    AudioClip(make_speaker(get_attributes)).play(URL, None)
    assert {h["householdId"] for h, _ in sock.sent} == {"Sonos_HH"}


@pytest.mark.parametrize("code", ["ERROR_UNSUPPORTED_NAMESPACE", "ERROR_NOT_CAPABLE"])
@pytest.mark.parametrize("command", ["subscribe", "loadAudioClip"])
def test_speakers_without_clip_support(connect, command, code):
    refused = reply(command, False, {"errorCode": code})
    first = [] if command == "subscribe" else [reply("subscribe")]
    sock = connect(*(first + [refused]))
    with pytest.raises(ClipUnsupported):
        AudioClip(SPEAKER).play(URL, None)
    assert sock.closed


def test_connection_refused_is_unsupported(monkeypatch):
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError()

    monkeypatch.setattr(audio_clip.websocket, "create_connection", refuse)
    with pytest.raises(ClipUnsupported):
        AudioClip(SPEAKER).play(URL, None)


@pytest.mark.parametrize(
    "error", [TimeoutError(), websocket.WebSocketBadStatusException("%s %s", 403)]
)
def test_other_connection_failures_are_errors(monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(audio_clip.websocket, "create_connection", fail)
    with pytest.raises(ClipError):
        AudioClip(SPEAKER).play(URL, None)


def test_other_error_codes_are_reported(connect):
    connect(
        reply("subscribe"),
        reply("loadAudioClip", False, {"errorCode": "ERROR_X", "reason": "Bad URL"}),
    )
    with pytest.raises(ClipError, match="ERROR_X.*Bad URL"):
        AudioClip(SPEAKER).play(URL, None)


@pytest.mark.parametrize("final", ["ERROR", "DISMISSED", "INTERRUPTED"])
def test_clip_that_does_not_complete_is_an_error(connect, final):
    connect(reply("subscribe"), loaded(), status(("ours", final)))
    with pytest.raises(ClipError, match=final):
        AudioClip(SPEAKER).play(URL, None)


def test_other_apps_clips_are_ignored(connect):
    sock = connect(
        reply("subscribe"),
        status(("theirs", "ERROR")),
        loaded(),
        status(("theirs", "DONE")),
        status(("theirs", "ERROR"), ("ours", "ACTIVE")),
        status(("ours", "DONE")),
    )
    AudioClip(SPEAKER).play(URL, None)
    assert sock.messages == []


def test_clip_must_start_within_ten_seconds(connect, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(audio_clip.time, "monotonic", lambda: now[0])
    sock = connect(
        reply("subscribe"),
        loaded(),
        status(("theirs", "ACTIVE")),
        websocket.WebSocketTimeoutException(),
    )
    with pytest.raises(ClipError, match="10 seconds"):
        AudioClip(SPEAKER).play(URL, None)
    assert max(sock.timeouts) <= 10


def test_unrelated_messages_do_not_extend_the_start_limit(connect, monkeypatch):
    now = [100.0]

    def monotonic():
        now[0] += 3
        return now[0]

    monkeypatch.setattr(audio_clip.time, "monotonic", monotonic)
    connect(reply("subscribe"), loaded(), *[status(("theirs", "ACTIVE"))] * 20)
    with pytest.raises(ClipError, match="10 seconds"):
        AudioClip(SPEAKER).play(URL, None)


@pytest.mark.parametrize(
    "drop",
    [
        websocket.WebSocketConnectionClosedException("closed"),
        ConnectionResetError(),
        (websocket.ABNF.OPCODE_CLOSE, b""),
    ],
)
def test_dropped_connection_is_an_error(connect, drop):
    connect(reply("subscribe"), loaded(), status(("ours", "ACTIVE")), drop)
    with pytest.raises(ClipError):
        AudioClip(SPEAKER).play(URL, None)


def test_long_clip_is_kept_alive_with_pings(connect):
    sock = connect(
        reply("subscribe"),
        loaded(),
        status(("ours", "ACTIVE")),
        websocket.WebSocketTimeoutException(),
        (websocket.ABNF.OPCODE_PONG, b""),
        websocket.WebSocketTimeoutException(),
        (websocket.ABNF.OPCODE_PONG, b""),
        status(("ours", "DONE")),
    )
    AudioClip(SPEAKER).play(URL, None)
    assert sock.pings == 2


def test_silent_connection_is_an_error(connect):
    connect(
        reply("subscribe"),
        loaded(),
        status(("ours", "ACTIVE")),
        websocket.WebSocketTimeoutException(),
        websocket.WebSocketTimeoutException(),
    )
    with pytest.raises(ClipError):
        AudioClip(SPEAKER).play(URL, None)


def test_cancel_uses_its_own_connection(connect):
    clip = AudioClip(SPEAKER)
    connect(reply("subscribe"), loaded(), status(("ours", "INTERRUPTED")))
    with pytest.raises(ClipError):
        clip.play(URL, None)
    sock = connect(reply("cancelAudioClip"))
    clip.cancel()
    assert sock.sent[0][0]["command"] == "cancelAudioClip"
    assert sock.sent[0][1] == {"id": "ours"}
    assert sock.closed


def test_cancel_before_a_clip_is_loaded_does_nothing(connect):
    sock = connect()
    AudioClip(SPEAKER).cancel()
    assert sock.calls == []


def test_prepare_subscribes_without_loading_a_clip(connect):
    sock = connect(reply("subscribe"))
    AudioClip(SPEAKER).prepare()
    assert [h["command"] for h, _ in sock.sent] == ["subscribe"]
    assert not sock.closed


def test_play_uses_the_prepared_connection(connect):
    sock = connect(reply("subscribe"), loaded(), status(("ours", "DONE")))
    clip = AudioClip(SPEAKER)
    clip.prepare()
    clip.play(URL, None)
    assert len(sock.calls) == 1
    assert [h["command"] for h, _ in sock.sent] == ["subscribe", "loadAudioClip"]
    assert sock.closed


def test_failed_prepare_closes_the_connection(connect):
    sock = connect(
        reply("subscribe", False, {"errorCode": "ERROR_UNSUPPORTED_NAMESPACE"})
    )
    with pytest.raises(ClipUnsupported):
        AudioClip(SPEAKER).prepare()
    assert sock.closed


def test_lost_connection_in_prepare_is_a_clip_error(connect):
    sock = connect(ConnectionResetError("reset"))
    with pytest.raises(ClipError):
        AudioClip(SPEAKER).prepare()
    assert sock.closed


def test_close_after_prepare(connect):
    sock = connect(reply("subscribe"))
    clip = AudioClip(SPEAKER)
    clip.prepare()
    clip.close()
    clip.close()
    assert sock.closed


def test_close_without_prepare():
    AudioClip(SPEAKER).close()
