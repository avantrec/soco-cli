"""
Checks the text output of every action that prints something.

The expected text is in text_output.json. To record it again after a deliberate
change, set RECORD_TEXT_OUTPUT=1, run these tests, and check the differences.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from output_cases import CASES  # noqa: E402

from soco_cli import action_processor, alarms  # noqa: E402

EXPECTED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "text_output.json")


@pytest.fixture
def replaced(monkeypatch):
    """Keep the actions away from saved files and the network."""

    def replace(case):
        monkeypatch.setattr(action_processor, "read_search", lambda: case.search)
        monkeypatch.setattr(action_processor, "save_search", lambda items: True)
        monkeypatch.setattr(
            action_processor, "save_queue_insertion_position", lambda position: None
        )
        monkeypatch.setattr(
            action_processor, "get_uri_title_and_mime_type", lambda uri: ("b", "audio")
        )
        monkeypatch.setattr(alarms, "_get_alarms", lambda speaker: speaker.fake_alarms)

    return replace


def run_text(case, capsys):
    result = action_processor.process_action(case.speaker(), case.action, case.args)
    # Only False means failure
    assert result is not False
    output = capsys.readouterr()
    assert output.err == ""
    # The date line in 'sysinfo' changes
    return [
        line for line in output.out.split("\n") if not line.startswith("Report gen")
    ]


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_text_is_unchanged(case, replaced, capsys):
    replaced(case)
    actual = run_text(case, capsys)
    if os.environ.get("RECORD_TEXT_OUTPUT"):
        recorded = {}
        if os.path.exists(EXPECTED):
            with open(EXPECTED, encoding="utf-8") as f:
                recorded = json.load(f)
        recorded[case.id] = actual
        with open(EXPECTED, "w", encoding="utf-8") as f:
            json.dump(recorded, f, indent=1, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        return
    with open(EXPECTED, encoding="utf-8") as f:
        assert actual == json.load(f)[case.id]


def test_case_names_are_unique():
    assert len({c.id for c in CASES}) == len(CASES)
