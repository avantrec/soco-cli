"""Tests for announce.py."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soco_cli import action_catalogue, action_processor, announce, interactive, utils
from soco_cli.audio_clip import ClipError, ClipUnsupported


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


@pytest.fixture
def speaker():
    s = MagicMock(ip_address="192.168.0.42", player_name="Kitchen")
    s.all_zones = {s}
    return s


@pytest.fixture
def bell(tmp_path):
    f = tmp_path / "bell.mp3"
    f.write_bytes(b"mp3")
    return str(f)


@pytest.fixture
def env(monkeypatch):
    """Replaces the file server and the audio clip."""
    server = MagicMock(server_port=54000)
    e = SimpleNamespace(
        server=server,
        http_server=MagicMock(return_value=server),
        get_server_ip=MagicMock(return_value="192.168.0.2"),
        clip_class=MagicMock(),
    )
    monkeypatch.setattr(announce, "http_server", e.http_server)
    monkeypatch.setattr(announce, "get_server_ip", e.get_server_ip)
    monkeypatch.setattr(announce, "AudioClip", e.clip_class)
    e.play = e.clip_class.return_value.play
    return e


def test_plays_the_file_as_a_clip(env, speaker, bell):
    assert announce.announce_file(speaker, bell, 30) is True
    env.clip_class.assert_called_once_with(speaker)
    env.play.assert_called_once_with("http://192.168.0.2:54000/bell.mp3", 30)
    env.server.shutdown.assert_called_once_with()


def test_filename_with_spaces_and_accents_is_quoted(env, speaker, tmp_path):
    f = tmp_path / "caf\u00e9 bell.mp3"
    f.write_bytes(b"mp3")
    assert announce.announce_file(speaker, str(f), None) is True
    quoted = "caf%C3%A9%20bell.mp3"
    assert env.play.call_args[0][0].endswith("/" + quoted)
    assert env.http_server.call_args[0][1:3] == (str(tmp_path), quoted)


@pytest.mark.parametrize("name", ["missing.mp3", "notes.txt", "folder.mp3"])
def test_unusable_file_fails_before_contacting_speaker(
    env, speaker, tmp_path, capsys, name
):
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "folder.mp3").mkdir()
    assert announce.announce_file(speaker, str(tmp_path / name), None) is False
    assert "Error:" in capsys.readouterr().err
    env.get_server_ip.assert_not_called()
    env.clip_class.assert_not_called()


@pytest.mark.parametrize("volume", [-1, 101])
def test_volume_out_of_range(env, speaker, bell, capsys, volume):
    assert announce.announce_file(speaker, bell, volume) is False
    assert "0 to 100" in capsys.readouterr().err
    env.clip_class.assert_not_called()


def test_clip_failure_is_reported(env, speaker, bell, capsys):
    env.play.side_effect = ClipError("Bad URL")
    # In CLI mode error_report() exits, so the server must be stopped first
    assert announce.announce_file(speaker, bell, None) is False
    assert "Bad URL" in capsys.readouterr().err
    env.server.shutdown.assert_called_once_with()


@pytest.mark.parametrize("error", [None, "Announcement failed"])
def test_falls_back_if_clips_are_unsupported(
    env, speaker, bell, monkeypatch, capsys, error
):
    env.play.side_effect = ClipUnsupported("x")

    def fallback(*args):
        assert args[:-1] == (
            speaker,
            "http://192.168.0.2:54000/bell.mp3",
            "bell",
            "audio/mpeg",
            30,
        )
        assert args[-1]() is env.server.file_sent
        env.server.shutdown.assert_not_called()
        return error

    monkeypatch.setattr(announce, "_announce_with_restore", fallback)
    assert announce.announce_file(speaker, bell, 30) is (error is None)
    assert (error or "") in capsys.readouterr().err
    env.server.shutdown.assert_called_once_with()


def test_playback_is_untouched_by_a_failed_clip(env, speaker, bell):
    env.play.side_effect = ClipError("x")
    announce.announce_file(speaker, bell, None)
    speaker.stop.assert_not_called()
    speaker.play_uri.assert_not_called()


def test_server_is_stopped_after_an_unexpected_error(env, speaker, bell):
    env.play.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        announce.announce_file(speaker, bell, None)
    env.server.shutdown.assert_called_once_with()


def test_no_server_address(env, speaker, bell, capsys):
    env.get_server_ip.return_value = None
    assert announce.announce_file(speaker, bell, None) is False
    assert "IP address" in capsys.readouterr().err


def test_no_server_port(env, speaker, bell, capsys):
    env.http_server.return_value = None
    assert announce.announce_file(speaker, bell, None) is False
    assert "HTTP server" in capsys.readouterr().err


class TestAction:
    def run(self, monkeypatch, speaker, args):
        announce_file = MagicMock(return_value=True)
        monkeypatch.setattr(action_processor, "announce_file", announce_file)
        result = action_processor.process_action(speaker, "announce", args)
        return result, announce_file

    def test_named_speaker_is_used_not_its_coordinator(self, monkeypatch, speaker):
        speaker.is_coordinator = False
        result, announce_file = self.run(monkeypatch, speaker, ["bell.mp3", "30"])
        assert result is True
        announce_file.assert_called_once_with(speaker, "bell.mp3", 30)

    def test_volume_is_optional(self, monkeypatch, speaker):
        _, announce_file = self.run(monkeypatch, speaker, ["bell.mp3"])
        announce_file.assert_called_once_with(speaker, "bell.mp3", None)

    def test_volume_must_be_an_integer(self, monkeypatch, speaker, capsys):
        result, announce_file = self.run(monkeypatch, speaker, ["bell.mp3", "loud"])
        assert result is False
        assert "volume" in capsys.readouterr().err
        announce_file.assert_not_called()


@pytest.mark.parametrize("ext", ["mp3", "ogg", "wav", "WAV"])
def test_types_that_clips_can_play(env, speaker, tmp_path, ext):
    f = tmp_path / ("bell." + ext)
    f.write_bytes(b"x")
    assert announce.announce_file(speaker, str(f), None) is True


@pytest.mark.parametrize("ext", ["m4a", "mp4", "aac", "flac", "wma", "aiff"])
def test_types_that_clips_cannot_play(env, speaker, tmp_path, capsys, ext):
    f = tmp_path / ("bell." + ext)
    f.write_bytes(b"x")
    assert announce.announce_file(speaker, str(f), None) is False
    assert "must be one of: MP3, OGG, WAV" in capsys.readouterr().err
    env.get_server_ip.assert_not_called()


def test_interactive_shell_runs_it_in_a_subprocess():
    # So that CTRL-C ends the announcement and not the shell
    assert "announce" in interactive.ACTIONS_TO_EXEC


def test_catalogue_entry():
    entry = action_catalogue.lookup("announce")
    assert entry is not None
    assert entry.blocking is True
    assert entry.destructive == "never"


@pytest.mark.parametrize("error", [None, ClipError("x")])
def test_clip_is_cancelled_on_exit_only_while_playing(
    env, speaker, bell, monkeypatch, error
):
    hooks = []
    monkeypatch.setattr(announce, "set_exit_cleanup", hooks.append)

    def play(uri, volume):
        assert hooks == [env.clip_class.return_value.cancel]
        if error:
            raise error

    env.play.side_effect = play
    announce.announce_file(speaker, bell, None)
    assert hooks == [env.clip_class.return_value.cancel, None]
