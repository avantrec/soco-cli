"""Parse M3U files."""

# Derived from https://github.com/dvndrsn/M3uParser ... thanks!
#
# more info on the M3U file format available here:
# http://n4k3d.com/the-m3u-file-format/

import locale
import logging
from typing import List, Union

from soco_cli.utils import error_report


class Track:
    def __init__(
        self, length: Union[str, None], title: Union[str, None], path: Union[str, None]
    ) -> None:
        self.length = length
        self.title = title
        self.path = path


# song info lines are formatted like:
# EXTINF:419,Alice In Chains - Rotten Apple
# length (seconds)
# Song title
# file name - relative or absolute path of file


def _read_lines(m3u_file: str) -> List[str]:
    """
    Read the lines of a file that's probably UTF-8, with or without a byte
    order mark, but could use the system's encoding, or an older Windows one.
    """
    for encoding in ["utf-8-sig", locale.getpreferredencoding(False)]:
        try:
            with open(m3u_file, "r", encoding=encoding) as infile:
                return infile.readlines()
        except UnicodeDecodeError:
            logging.info("File '{}' is not in {}".format(m3u_file, encoding))
    with open(m3u_file, "r", encoding="cp1252", errors="replace") as infile:
        return infile.readlines()


def parse_m3u(m3u_file: str) -> List[Track]:
    lines = _read_lines(m3u_file)

    # Files with an M3U/M3U8 extension must follow conventions
    if m3u_file.lower().endswith((".m3u", ".m3u8")):
        if not lines or not lines[0].startswith("#EXTM3U"):
            error_report("File '{}' lacks '#EXTM3U' as first line".format(m3u_file))
            return []

    playlist = []
    song = Track(None, None, None)
    for line in lines:
        line = line.strip()
        if line.startswith("#EXTINF:"):
            # pull length and title from #EXTINF line; a malformed
            # line without a comma keeps its length and has no title
            # instead of crashing the whole playlist parse
            length, separator, title = line[len("#EXTINF:") :].partition(",")
            song = Track(length or None, title if separator else None, None)
        elif line.startswith("#"):
            # Comment line
            pass
        elif len(line) != 0:
            # pull song path from all other, non-blank lines
            song.path = line
            playlist.append(song)
            # reset the song variable so it doesn't use the same EXTINF more than once
            song = Track(None, None, None)

    return playlist
