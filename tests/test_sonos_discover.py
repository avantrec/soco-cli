"""Tests for the results and errors of the 'sonos-discover' command."""

import os
import signal
import subprocess
import sys

import pytest

DISCOVER = """
import sys
import soco
from types import SimpleNamespace
from soco_cli import sonos_discover, speakers
found = sys.argv.pop(1)
def scan(**_):
    if found == "ctrl-c":
        import os, signal
        os.kill(os.getpid(), signal.SIGINT)
    return [SimpleNamespace(ip_address="10.0.0.1", port=1400)] if found == "yes" else None
soco.discovery.scan_network = scan
speakers.Speakers.get_sonos_device_data = staticmethod(
    lambda ip, port: speakers.SonosDevice("HH", ip, "K\\u00fcche", True, "One", "1", port)
)
sonos_discover.main()
"""


@pytest.fixture
def discover(tmp_path):
    def _discover(*args, found="yes", setup="", **env):
        process = subprocess.Popen(
            # Libraries can issue warnings, e.g., urllib3 on macOS with Python 3.9
            [sys.executable, "-W", "ignore", "-c", setup + DISCOVER, found]
            + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), **env),
        )
        output, error = process.communicate(timeout=30)
        return process.returncode, output, error

    return _discover


def test_no_speakers_is_an_error(discover):
    code, output, error = discover(found="no")
    assert (code, output) == (1, "")
    assert error.startswith("Error: No speakers discovered")


@pytest.mark.skipif(sys.version_info < (3, 7), reason="Can't reconfigure the output")
def test_speaker_name_that_cannot_be_encoded(discover):
    code, output, error = discover(PYTHONIOENCODING="ascii")
    assert (code, error) == (0, "")
    assert "K\\xfcche" in output


@pytest.mark.skipif(os.name == "nt", reason="Signals are different on Windows")
def test_ctrl_c(discover):
    code, _, error = discover(found="ctrl-c")
    assert (code, error) == (-signal.SIGINT, "")


def test_cache_is_deleted(discover):
    assert discover()[0] == 0
    code, output, _ = discover("-d")
    assert code == 0 and "Removed file" in output
    code, _, error = discover("-d")
    assert code == 1 and "No current speaker data file" in error


def test_cache_that_cannot_be_deleted(discover):
    fail = """
import os
def remove(path):
    raise PermissionError(13, "Permission denied", path)
os.remove = remove
"""
    code, _, error = discover("-d", setup=fail)
    assert code == 1
    assert "Permission denied" in error and "No current" not in error
