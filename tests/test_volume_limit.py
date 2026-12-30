"""Tests for the 'volume_limit' action."""

import pytest
from soco.exceptions import SoCoUPnPException

from soco_cli import action_catalogue, utils
from soco_cli.action_processor import process_action


@pytest.fixture(autouse=True)
def api_mode(monkeypatch):
    # Prevents error_report() from exiting
    monkeypatch.setattr(utils, "API", True)


class FakeSpeaker:
    player_name = "Kitchen"
    is_coordinator = True

    def __init__(self, limit=80):
        self.volume_limit = limit


class FakeSpeakerWithOlderSoCo:
    player_name = "Kitchen"
    is_coordinator = True


class FakeUnsupportedSpeaker(FakeSpeakerWithOlderSoCo):
    @property
    def volume_limit(self):
        raise SoCoUPnPException("UPnP Error 402", "402", "")


def test_reports_the_limit(capsys):
    assert process_action(FakeSpeaker(), "volume_limit", []) is True
    assert capsys.readouterr().out == "80\n"


@pytest.mark.parametrize("value", [1, 100])
def test_sets_the_limit(capsys, value):
    speaker = FakeSpeaker()
    assert process_action(speaker, "volume_limit", [str(value)]) is True
    assert speaker.volume_limit == value
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("value", ["0", "101", "-5", "50.5", "off"])
def test_invalid_limit(capsys, value):
    speaker = FakeSpeaker()
    assert process_action(speaker, "volume_limit", [value]) is False
    assert "between 1 and 100" in capsys.readouterr().err
    assert speaker.volume_limit == 80


@pytest.mark.parametrize("args", [[], ["50"]])
def test_older_soco_version(capsys, args):
    # Setting the attribute would appear to work, but do nothing
    speaker = FakeSpeakerWithOlderSoCo()
    assert process_action(speaker, "volume_limit", args) is False
    assert "SoCo v0.34.0 or later" in capsys.readouterr().err
    assert not hasattr(speaker, "volume_limit")


@pytest.mark.parametrize("args", [[], ["50"]])
def test_unsupported_speaker(capsys, args):
    assert process_action(FakeUnsupportedSpeaker(), "volume_limit", args) is False
    assert "'Kitchen' doesn't support a volume limit" in capsys.readouterr().err


def test_mcp_clients_need_permission_to_change_the_limit():
    entry = action_catalogue.lookup("volume_limit")
    assert entry is not None and entry.destructive == "with_args"
