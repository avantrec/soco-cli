"""Captures single keystrokes."""

import codecs
import re
import select
import sys
from os import name as os_name
from os import read

if os_name == "nt":
    import msvcrt

    termios = None
else:
    try:
        import termios
    except ImportError:
        termios = None

ESCAPE = "\x1b"
CTRL_D = "\x04"

# What the special keys send, e.g., the arrow and function keys
ESCAPE_SEQUENCE = re.compile(
    rb"\x1b(\[\[.|\[[0-?]*[ -/]*[@-~]|O.|[^\x1b\[O])", re.DOTALL
)

# How long to wait for the rest of an escape sequence, in seconds
SEQUENCE_TIMEOUT = 0.05

# What's been typed, but not yet returned
_typed = bytearray()

# The terminal's settings when save_terminal() was called
_saved_terminal = None


def save_terminal() -> None:
    """Save the terminal's settings, for restore_terminal()."""
    global _saved_terminal
    if termios is None:
        return
    try:
        fd = sys.stdin.fileno()
        _saved_terminal = (fd, termios.tcgetattr(fd))
    except Exception:  # E.g., the input isn't a terminal
        _saved_terminal = None


def restore_terminal() -> None:
    """For when the program is about to end while it's waiting for input."""
    if termios is None or _saved_terminal is None:
        return
    fd, settings = _saved_terminal
    try:
        termios.tcsetattr(fd, termios.TCSANOW, settings)
    except Exception:  # E.g., the terminal has been closed
        pass


def discard_keystrokes() -> None:
    """Forget anything that's been typed, but not yet returned."""
    _typed.clear()


def get_keystroke() -> str:
    """
    Wait for a keypress, then return it. Returns an empty string at the end of
    the input, including CTRL-D (except on Windows). A special key, such as an
    arrow key, is a string that starts with ESCAPE.
    """

    # Windows
    if os_name == "nt":
        key = msvcrt.getch()  # type: ignore
        # These start a special key, unless they're a letter, e.g., 'à'
        if key in (b"\x00", b"\xe0") and msvcrt.kbhit():  # type: ignore
            msvcrt.getch()  # type: ignore
            return ESCAPE
        return key.decode()

    # Unix
    if termios is None:
        raise RuntimeError("Single keystroke capture isn't available here")
    fd = sys.stdin.fileno()
    oldterm = termios.tcgetattr(fd)
    newattr = termios.tcgetattr(fd)
    newattr[3] = newattr[3] & ~termios.ICANON & ~termios.ECHO
    termios.tcsetattr(fd, termios.TCSANOW, newattr)
    try:
        key = _next_key(fd)
    except IOError:
        key = ""
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, oldterm)
    return "" if key == CTRL_D else key


def _next_key(fd: int) -> str:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        if not _typed:
            data = read(fd, 1024)
            if not data:
                return ""
            _typed.extend(data)
        if _typed.startswith(ESCAPE.encode()):
            return _next_escape_sequence(fd)
        # A character can be more than one byte
        character = decoder.decode(bytes([_typed.pop(0)]))
        if character:
            return character[0]


def _next_escape_sequence(fd: int) -> str:
    while True:
        sequence = ESCAPE_SEQUENCE.match(_typed)
        if sequence:
            length = sequence.end()
            break
        # It's incomplete, or it's the escape key
        if not select.select([fd], [], [], SEQUENCE_TIMEOUT)[0]:
            length = 1 if _typed[1:2] == ESCAPE.encode() else len(_typed)
            break
        data = read(fd, 1024)
        if not data:
            length = len(_typed)
            break
        _typed.extend(data)
    result = bytes(_typed[:length]).decode("utf-8", "replace")
    del _typed[:length]
    return result
