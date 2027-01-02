"""Tests for play_local_file.py — testable portions only."""

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import play_local_file, utils
from soco_cli.play_local_file import (
    MIME_TYPES,
    SUPPORTED_TYPES,
    get_mime_type,
    get_uri_title_and_mime_type,
    http_server,
    is_supported_type,
)


class TestIsSupportedType:
    # --- supported types ---

    def test_all_supported_types_recognised(self):
        for ext in SUPPORTED_TYPES:
            assert is_supported_type("track." + ext.lower()), ext
            assert is_supported_type("track." + ext.upper()), ext

    def test_mp3_lowercase(self):
        assert is_supported_type("song.mp3") is True

    def test_flac_uppercase(self):
        assert is_supported_type("song.FLAC") is True

    def test_wav_mixed_case(self):
        assert is_supported_type("song.Wav") is True

    def test_path_with_directories(self):
        assert is_supported_type("/home/user/music/song.mp3") is True

    def test_path_with_spaces(self):
        assert is_supported_type("/home/user/my music/song.flac") is True

    # --- unsupported types ---

    def test_txt_not_supported(self):
        assert is_supported_type("file.txt") is False

    def test_mp4_is_supported(self):
        assert is_supported_type("video.mp4") is True

    def test_avi_not_supported(self):
        assert is_supported_type("video.avi") is False

    def test_no_extension(self):
        assert is_supported_type("noextension") is False

    def test_dot_only(self):
        assert is_supported_type("file.") is False

    def test_extension_only_dot(self):
        assert is_supported_type(".mp3") is True

    def test_multiple_dots_uses_last_extension(self):
        # The function checks the whole uppercased filename for endings
        assert is_supported_type("my.song.mp3") is True

    def test_empty_string(self):
        assert is_supported_type("") is False


class TestGetMimeType:
    def test_every_supported_type_has_mime_type(self):
        for ext in SUPPORTED_TYPES:
            assert get_mime_type("track." + ext.lower()) == MIME_TYPES[ext], ext

    def test_unsupported(self):
        assert get_mime_type("file.txt") is None
        assert get_mime_type("noextension") is None


class TestGetUriTitleAndMimeType:
    def test_http_flac(self):
        assert get_uri_title_and_mime_type("http://host:8000/music/Song.flac") == (
            "Song",
            "audio/flac",
        )

    def test_https_mp3(self):
        assert get_uri_title_and_mime_type("https://host/a/b/track.MP3") == (
            "track",
            "audio/mpeg",
        )

    def test_url_encoded_filename(self):
        assert get_uri_title_and_mime_type("http://host/My%20Song.m4a") == (
            "My Song",
            "audio/mp4",
        )

    def test_query_string_ignored(self):
        assert get_uri_title_and_mime_type("http://host/song.ogg?token=abc") == (
            "song",
            "audio/ogg",
        )

    def test_unknown_extension(self):
        assert get_uri_title_and_mime_type("http://host/stream") == ("", None)
        assert get_uri_title_and_mime_type("http://host/playlist.m3u") == ("", None)

    def test_non_http_scheme(self):
        assert get_uri_title_and_mime_type("x-file-cifs://server/share/song.mp3") == (
            "",
            None,
        )
        assert get_uri_title_and_mime_type("x-sonos-spotify:spotify%3atrack%3a123") == (
            "",
            None,
        )


def test_reachability_check_lets_the_system_choose_the_port(monkeypatch):
    # With a fixed port, simultaneous checks of several speakers would clash
    ip = MagicMock(is_IPv4=True, ip="10.0.0.5", network_prefix=24)
    monkeypatch.setattr(
        play_local_file.ifaddr, "get_adapters", lambda: [MagicMock(ips=[ip])]
    )
    connection = MagicMock()
    connection.return_value.getresponse.return_value.status = 200
    monkeypatch.setattr(play_local_file.http.client, "HTTPConnection", connection)
    speaker = MagicMock(ip_address="192.168.0.42", port=1400)
    assert play_local_file.get_server_ip(speaker) == "10.0.0.5"
    assert connection.call_args[1]["source_address"] == ("10.0.0.5", 0)


# The file server


@pytest.fixture
def playing(monkeypatch, tmp_path):
    """A speaker that can play a file, with the server replaced"""
    (tmp_path / "a.mp3").write_bytes(b"sound")
    server = MagicMock(server_port=54000)
    monkeypatch.setattr(play_local_file, "http_server", lambda *_: server)
    monkeypatch.setattr(play_local_file, "get_server_ip", lambda _: "10.0.0.5")
    monkeypatch.setattr(play_local_file, "is_s2", lambda _: True)
    monkeypatch.setattr(play_local_file, "wait_until_stopped", lambda *_: None)
    monkeypatch.setattr(play_local_file.time, "sleep", lambda _: None)
    remove = MagicMock()
    monkeypatch.setattr(play_local_file, "remove_queue_entry", remove)
    speaker = MagicMock(all_zones=set())
    speaker.add_uri_to_queue.return_value = 5
    return SimpleNamespace(
        speaker=speaker, server=server, remove=remove, path=str(tmp_path / "a.mp3")
    )


@pytest.mark.parametrize(
    "fails, removed",
    [("stop", 0), ("add_uri_to_queue", 0), ("play_from_queue", 1), (None, 1)],
)
def test_server_is_stopped_and_queue_tidied_after_an_error(playing, fails, removed):
    if fails:
        getattr(playing.speaker, fails).side_effect = OSError("No")
        with pytest.raises(OSError):
            play_local_file.play_local_file(playing.speaker, playing.path)
    else:
        assert play_local_file.play_local_file(playing.speaker, playing.path)
    playing.server.shutdown.assert_called_once_with()
    assert playing.remove.call_count == removed
    assert utils.speaker_playing_local_file is None


STALLED = """
import socket, sys
from soco_cli.play_local_file import http_server
server = http_server("127.0.0.1", sys.argv[1], "a.mp3", ["127.0.0.1"])
client = socket.create_connection(("127.0.0.1", server.server_port))
client.sendall(b"GET /a.mp3 HTTP/1.0\\r\\n\\r\\n")
client.recv(10)
server.shutdown()
"""


def test_stalled_download_does_not_prevent_exit(tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"x" * 20000000)
    subprocess.run(
        [sys.executable, "-c", STALLED, str(tmp_path)], timeout=15, check=True
    )


def test_servers_cannot_share_a_port_on_windows():
    # There, SO_REUSEADDR lets a second program use a port that's in use
    shares = play_local_file.ThreadedHTTPServer.allow_reuse_address
    assert bool(shares) == (os.name != "nt")


def test_each_server_has_its_own_port(tmp_path):
    servers = [http_server("127.0.0.1", str(tmp_path), "a", []) for _ in range(2)]
    try:
        assert servers[0].server_port != servers[1].server_port
    finally:
        for server in servers:
            server.shutdown()


def test_server_does_not_look_up_its_name(tmp_path, monkeypatch):
    # That can take a long time, and the name isn't used
    lookup = MagicMock(return_value="name")
    monkeypatch.setattr("socket.getfqdn", lookup)
    server = http_server("127.0.0.1", str(tmp_path), "a", [])
    server.shutdown()
    lookup.assert_not_called()
    assert server.server_port == server.server_address[1]
