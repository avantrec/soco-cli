"""
Tests for the input loop of the interactive shell. The input, the speakers and
the actions are replaced, so no Sonos system is needed.
"""

from unittest.mock import MagicMock, patch

import pytest

import soco_cli.interactive as interactive_mod
import soco_cli.utils as utils


class Shell:
    """Runs the shell with the supplied input, and records what it does."""

    def __init__(self):
        self.actions = []  # (speaker name, action) for each action performed
        self.prompts = []
        self.history_saved = 0
        self.failures = {}  # Exceptions to raise, by action
        self.exec_action = MagicMock(return_value=False)
        self.exec_command_line = MagicMock()
        self.get_speaker = MagicMock(side_effect=self._speaker)
        self.get_keystroke = MagicMock()

    @staticmethod
    def _speaker(name, _use_local=False):
        speaker = MagicMock(port=1400, ip_address="address-of-" + name)
        speaker.player_name = name
        return speaker

    def _run_command(self, speaker, action, *_args, **_kwargs):
        self.actions.append((speaker.player_name, action))
        if action in self.failures:
            raise self.failures[action]
        return 0, "", ""

    def _save_history(self):
        self.history_saved += 1

    def run(self, *lines, **kwargs):
        # The final 'exit's end the shell if it doesn't end when it should
        remaining = iter(list(lines) + ["exit"] * 2)

        def read_line(prompt=""):
            self.prompts.append(prompt)
            line = next(remaining)
            if isinstance(line, BaseException):
                raise line
            return line

        with patch("builtins.input", read_line), patch.multiple(
            interactive_mod,
            am=MagicMock(alias_names=lambda: []),
            run_command=self._run_command,
            get_speaker=self.get_speaker,
            get_keystroke=self.get_keystroke,
            _exec_action=self.exec_action,
            _exec_command_line=self.exec_command_line,
            _get_speaker_names=lambda **_: ["Bathroom", "Kitchen"],
            _get_readline_history=lambda: None,
            _save_readline_history=self._save_history,
        ):
            return interactive_mod.interactive_loop(None, "NONE", **kwargs)


@pytest.fixture
def shell(monkeypatch):
    monkeypatch.setattr(utils, "INTERACTIVE", False)
    monkeypatch.setattr(utils, "SINGLE_KEYSTROKE", False)
    return Shell()


class TestEndOfInput:
    def test_ends_the_shell(self, shell):
        assert shell.run(EOFError()) is True
        assert len(shell.prompts) == 1

    def test_saves_the_history(self, shell):
        shell.run(EOFError())
        assert shell.history_saved == 1

    def test_unreadable_input_ends_the_shell(self, shell, capsys):
        shell.run(OSError("input lost"))
        assert len(shell.prompts) == 1
        assert "input lost" in capsys.readouterr().out

    def test_ctrl_c_does_not_end_the_shell(self, shell):
        """On Windows, input() raises this after the signal handler returns"""
        shell.run(KeyboardInterrupt(), "Kitchen play")
        assert shell.actions == [("Kitchen", "play")]

    def test_undecodable_input_does_not_end_the_shell(self, shell):
        error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        shell.run(error, "Kitchen play")
        assert shell.actions == [("Kitchen", "play")]


class TestSingleKeystrokeInput:
    def test_end_of_input_ends_the_shell(self, shell):
        shell.get_keystroke.side_effect = ["", "x"]
        assert shell.run(single_keystroke=True) is True
        assert shell.get_keystroke.call_count == 1

    def test_without_a_terminal_returns_to_normal_input(self, shell, capsys):
        shell.get_keystroke.side_effect = [RuntimeError("not a terminal"), "x"]
        shell.run("Kitchen play", single_keystroke=True)
        assert shell.get_keystroke.call_count == 1
        assert shell.actions == [("Kitchen", "play")]
        assert "not a terminal" in capsys.readouterr().out
        assert utils.SINGLE_KEYSTROKE is False

    def test_undecodable_key_is_ignored(self, shell):
        """E.g., the arrow keys on Windows"""
        error = UnicodeDecodeError("utf-8", b"\xe0", 0, 1, "invalid")
        shell.get_keystroke.side_effect = [error, "x"]
        shell.run(single_keystroke=True)
        assert shell.get_keystroke.call_count == 2

    @pytest.mark.parametrize("key", ["\x1b[A", "\x1b", "\x00", "\x7f"])
    def test_special_key_is_not_a_command(self, shell, key):
        shell.get_keystroke.side_effect = [key, "x"]
        shell.run(single_keystroke=True)
        assert shell.get_keystroke.call_count == 2
        shell.get_speaker.assert_not_called()

    def test_ordinary_keys_are_still_commands(self, shell):
        shell.get_keystroke.side_effect = ["\n", " ", "é", "x"]
        shell.run(single_keystroke=True)
        assert [call[0][0] for call in shell.get_speaker.call_args_list] == ["é"]


class TestTemporarySpeaker:
    def test_unset_after_an_action(self, shell):
        shell.run("Kitchen play")
        assert shell.prompts[-1] == "Sonos [] > "

    def test_unset_after_an_exception(self, shell):
        shell.failures["play"] = RuntimeError("unreachable")
        shell.run("Kitchen play")
        assert shell.prompts[-1] == "Sonos [] > "

    def test_unset_for_the_next_action_after_an_exception(self, shell):
        shell.failures["play"] = RuntimeError("unreachable")
        shell.run("Kitchen play : Bathroom stop")
        assert shell.actions == [("Kitchen", "play"), ("Bathroom", "stop")]

    def test_unset_after_ctrl_c(self, shell):
        shell.exec_action.return_value = True
        shell.run("Kitchen wait_stop")
        assert shell.prompts[-1] == "Sonos [] > "

    def test_unset_after_a_shell_command(self, shell):
        shell.run("Kitchen version")
        assert shell.prompts[-1] == "Sonos [] > "

    def test_not_kept_if_there_is_no_action(self, shell):
        shell.run("Kitchen", "Bathroom play : loop 2")
        command_line = shell.exec_command_line.call_args[0][0]
        assert "SPKR" not in command_line

    @pytest.mark.parametrize("command", ["set Bathroom", "1"])
    def test_choosing_a_speaker_after_it_is_kept(self, shell, command):
        shell.run("Kitchen " + command, "play", "stop")
        assert shell.actions == [("Bathroom", "play"), ("Bathroom", "stop")]


class TestActiveSpeaker:
    def test_kept_after_an_exception(self, shell):
        shell.failures["play"] = RuntimeError("unreachable")
        shell.run("set Kitchen", "play")
        assert shell.prompts[-1] == "Sonos [Kitchen] > "


class TestErrorMessages:
    def test_exception_in_an_action(self, shell, capsys):
        shell.failures["play"] = RuntimeError("speaker unreachable")
        shell.run("Kitchen play")
        assert "Error: speaker unreachable" in capsys.readouterr().out

    def test_exception_without_a_message(self, shell, capsys):
        shell.failures["play"] = TimeoutError()
        shell.run("Kitchen play")
        assert "Error: TimeoutError" in capsys.readouterr().out

    def test_exception_in_a_shell_command(self, shell, capsys):
        shell.get_speaker.side_effect = RuntimeError("network down")
        shell.run("1")
        assert "Error: network down" in capsys.readouterr().out


def test_choosing_a_speaker_number_that_is_not_found(shell, capsys):
    # E.g., because two speakers have the same name
    shell.get_speaker.side_effect = lambda *_: None
    shell.run("2")
    assert "Error: Speaker 'Kitchen' not found" in capsys.readouterr().out
    assert "Kitchen" not in shell.prompts[-1]
