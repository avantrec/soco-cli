"""Tests for the 'serial' parameter of 'sysinfo'."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from output_cases import SYSINFO_JSON, Speaker, home_with_problems  # noqa: E402

from soco_cli import api, utils  # noqa: E402

UNREADABLE = "Loft"


@pytest.fixture
def run(monkeypatch):
    """Run 'sysinfo' in a home where each speaker has its own serial number"""
    monkeypatch.setattr(api, "SoCo", Speaker)
    monkeypatch.setattr(utils, "API", True)
    speaker = home_with_problems()
    for zone in speaker.all_zones:
        zone.speaker_info["serial_number"] = serial(zone.ip_address)

    def _run(*args, **kwargs):
        return api.run_command(speaker, "sysinfo", *args, **kwargs)

    return _run


def serial(ip_address):
    return "SERIAL-" + ip_address.split(".")[-1]


@pytest.mark.parametrize("parameter", ["serial", "SERIAL"])
def test_table_has_serial_numbers(run, parameter):
    code, output, _ = run(parameter)
    assert code == 0
    assert "Serial No." in output
    # The second column is the speaker's IP address, and the last is the serial
    # number. Hidden speakers and bridges are included.
    rows = [line.split() for line in output.splitlines()]
    serials = {row[1]: row[-1] for row in rows if row and row[-1].startswith("SERIAL-")}
    assert serials == {
        speaker["ip_address"]: serial(speaker["ip_address"])
        for speaker in SYSINFO_JSON
        if speaker["name"] != UNREADABLE
    }


def test_table_only_has_serial_numbers_on_request(run):
    code, output, _ = run()
    assert code == 0
    assert "Serial" not in output and "SERIAL" not in output


def test_speaker_without_a_serial_number(run):
    speaker = home_with_problems()
    for zone in speaker.all_zones:
        zone.speaker_info.pop("serial_number", None)
    assert api.run_command(speaker, "sysinfo", "serial")[0] == 0
    _, output, _ = api.run_command(speaker, "sysinfo", "serial", json_output=True)
    assert {s["serial_number"] for s in json.loads(output)["result"]} == {None}


def test_json(run):
    _, output, _ = run("serial", json_output=True)
    expected = [
        dict(
            speaker,
            serial_number=(
                None if speaker["name"] == UNREADABLE else serial(speaker["ip_address"])
            ),
        )
        for speaker in SYSINFO_JSON
    ]
    assert json.loads(output)["result"] == expected


def test_json_only_has_serial_numbers_on_request(run):
    _, output, _ = run(json_output=True)
    assert json.loads(output)["result"] == SYSINFO_JSON


@pytest.mark.parametrize(
    "args, message", [(["model"], "serial"), (["serial", "x"], "0 or 1 parameter")]
)
def test_invalid_parameters(run, args, message):
    code, output, error = run(*args)
    assert (code, output) == (1, "")
    assert error.count("Error:") == 1 and message in error
