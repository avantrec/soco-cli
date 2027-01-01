"""Checks GitHub for a later version of SoCo-CLI"""

import logging
import re
from typing import List, Union
from urllib.request import urlopen

from soco_cli.__init__ import __version__  # type: ignore
from soco_cli.utils import error_report

init_file_url = (
    "https://raw.githubusercontent.com/avantrec/soco-cli/master/soco_cli/__init__.py"
)


def get_latest_version() -> Union[str, None]:
    try:
        with urlopen(init_file_url, timeout=3.0) as file:
            lines = [line.decode("utf-8") for line in file]
    except Exception as e:
        error_report(
            "Unable to get latest version information from GitHub: {}".format(e)
        )
        return None

    for line in lines:
        if "__version__" in line:
            latest_version = (
                line.replace("__version__ = ", "").replace('"', "").replace("\n", "")
            )
            logging.info("Latest version is v{}".format(latest_version))
            return latest_version

    error_report("Unable to find the latest version in the information from GitHub")
    return None


def _version_numbers(version: str) -> List[int]:
    """The numbers in a version, for comparison: '0.7.10' is after '0.7.9'."""
    match = re.match(r"\d+(\.\d+)*", version)
    numbers = [int(n) for n in match.group().split(".")] if match else []
    while numbers and numbers[-1] == 0:  # '1.0' is the same as '1.0.0'
        numbers.pop()
    return numbers


def print_update_status() -> bool:
    latest_version = get_latest_version()
    if latest_version is None:
        return False
    installed = _version_numbers(__version__)
    latest = _version_numbers(latest_version)
    if latest > installed:
        print("An update is available: v" + latest_version)
    elif latest < installed:
        print(
            "SoCo-CLI is up to date (v{} is later than the latest release, v{})".format(
                __version__, latest_version
            )
        )
    else:
        print("SoCo-CLI is up to date")
    return True


def update_available() -> bool:
    """Returns False if the latest version can't be found."""
    latest_version = get_latest_version()
    if latest_version is None:
        return False
    return _version_numbers(latest_version) > _version_numbers(__version__)
