"""Tests for the 'if_muted' and 'if_not_muted' conditional actions."""

from unittest.mock import MagicMock

import pytest

from soco_cli import action_catalogue, interactive, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


@pytest.mark.parametrize(
    "action, muted, runs",
    [
        ("if_muted", True, True),
        ("if_muted", False, False),
        ("if_not_muted", True, False),
        ("if_not_muted", False, True),
    ],
)
def test_runs_the_action_only_if_the_condition_is_met(action, muted, runs):
    speaker = MagicMock(mute=muted, volume=20)
    # A skipped action also counts as success
    assert process_action(speaker, action, ["volume", "35"]) is True
    assert speaker.volume == (35 if runs else 20)


def test_named_speaker_is_checked_not_its_coordinator():
    speaker = MagicMock(mute=True, volume=20, is_coordinator=False)
    speaker.group.coordinator.mute = False
    process_action(speaker, "if_muted", ["volume", "35"])
    assert speaker.volume == 35


def test_result_of_the_action_is_returned():
    speaker = MagicMock(mute=True)
    assert process_action(speaker, "if_muted", ["not_an_action"]) is False


def test_an_action_is_required(capsys):
    assert process_action(MagicMock(mute=True), "if_muted", []) is False
    assert "parameter" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["if_muted", "if_not_muted"])
def test_registration(action):
    entry = action_catalogue.lookup(action)
    assert entry is not None and entry.sequence_only is True
    # So that CTRL-C ends e.g. 'if_not_muted announce', and not the shell
    assert action in interactive.ACTIONS_TO_EXEC
