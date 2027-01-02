"""Tests for reading single keystrokes, and for restoring the terminal."""

import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from soco_cli import keystroke_capture

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Needs a Unix terminal")


@pytest.fixture
def terminal(monkeypatch):
    """Returns a function that types into a simulated terminal"""
    import pty

    master, slave = pty.openpty()
    stdin = os.fdopen(slave, "r", encoding="utf-8", closefd=False)
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(keystroke_capture, "_typed", bytearray(), raising=False)
    # Unprocessed, so that what's typed can be read before get_keystroke() starts
    import tty

    tty.setcbreak(slave)
    yield lambda text: os.write(master, text)
    os.close(master)
    os.close(slave)


def keys(number):
    return [keystroke_capture.get_keystroke() for _ in range(number)]


def test_each_key_is_returned_in_order(terminal):
    terminal("aé日 1".encode("utf-8"))
    assert keys(5) == ["a", "é", "日", " ", "1"]


@pytest.mark.parametrize(
    "sequence", [b"\x1b[A", b"\x1bOP", b"\x1b[15~", b"\x1b[1;5C", b"\x1b[[A"]
)
def test_special_key_is_one_keystroke(terminal, sequence):
    terminal(sequence + b"p")
    special, letter = keys(2)
    assert special.startswith("\x1b")
    assert letter == "p"


def test_escape_key(terminal):
    terminal(b"\x1b")
    assert keys(1) == ["\x1b"]


def test_ctrl_d_is_the_end_of_input(terminal):
    terminal(b"\x04")
    assert keys(1) == [""]


def test_invalid_text_is_not_an_error(terminal):
    terminal(b"\xffp")
    assert keys(2)[1] == "p"


def test_special_key_on_windows(monkeypatch):
    typed = [b"\xe0", b"H", b"p"]
    windows = SimpleNamespace(
        getch=lambda: typed.pop(0), kbhit=lambda: typed and typed != [b"p"]
    )
    monkeypatch.setattr(keystroke_capture, "os_name", "nt")
    monkeypatch.setattr(keystroke_capture, "msvcrt", windows, raising=False)
    special, letter = keys(2)
    assert special.startswith("\x1b")
    assert letter == "p"


SHELL = """
import signal
from soco_cli import interactive, utils
interactive._get_speaker_names = lambda **_: []
interactive._set_actions_and_commands_list = lambda **_: None
signal.signal(signal.SIGTERM, utils.sig_handler)
interactive.interactive_loop(None, "none", single_keystroke=True)
"""


def test_terminal_is_restored_by_sigterm(tmp_path):
    import pty
    import termios

    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    process = subprocess.Popen(
        [sys.executable, "-c", SHELL],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=dict(os.environ, HOME=str(tmp_path)),
    )
    try:
        deadline = time.time() + 15
        while termios.tcgetattr(slave)[3] & termios.ECHO and time.time() < deadline:
            time.sleep(0.05)
        assert not termios.tcgetattr(slave)[3] & termios.ECHO
        process.send_signal(signal.SIGTERM)
        assert process.wait(15) == -signal.SIGTERM
        # The system can change other flags
        flags = termios.ECHO | termios.ICANON
        assert termios.tcgetattr(slave)[3] & flags == before[3] & flags == flags
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
        os.close(slave)
