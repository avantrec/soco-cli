"""Matches a supplied speaker name to a stored name."""

import logging


class AmbiguousSpeakerName(Exception):
    """
    More than one speaker matches a name. 'exact' is True if they have that
    name, e.g., in different Sonos systems, and False for a partial name.
    """

    def __init__(self, message, exact):
        super().__init__(message)
        self.exact = exact


def select_speaker(name, speakers):
    """
    Find a speaker by name. Exact matches are preferred to partial matches.

    Args:
        name (str): The name supplied.
        speakers (iterable): (speaker, speaker_name, address) for each speaker.
            The same speaker can be included more than once.

    Returns:
        The speaker, or None if there isn't a match.

    Raises:
        AmbiguousSpeakerName: More than one speaker matches the name.
    """
    exact_matches = {}
    partial_matches = {}
    for speaker, speaker_name, address in speakers:
        match, exact = speaker_name_matches(name, speaker_name)
        if match:
            matches = exact_matches if exact else partial_matches
            matches[address] = (speaker, speaker_name)

    matches = exact_matches or partial_matches
    # Exact matches can differ in case, for example: prefer an identical name
    identical = {a: match for a, match in matches.items() if match[1] == name}
    if len(identical) == 1:
        matches = identical

    if len(matches) > 1:
        found = sorted((match[1], address) for address, match in matches.items())
        raise AmbiguousSpeakerName(
            "Speaker name '{}' is ambiguous: it matches {}. Use {}".format(
                name,
                " and ".join("'{}' ({})".format(*item) for item in found),
                "a full, unique name, or an IP address",
            ),
            exact=bool(exact_matches),
        )

    for speaker, _ in matches.values():
        return speaker
    return None


def speaker_name_matches(name_supplied, name_stored):
    """
    Matches speaker names.

    Returns:
        bool, bool: Returns whether a match is found, and whether
            the match is considered exact or not.
    """

    # Exact match
    name_supplied_original = name_supplied
    name_stored_original = name_stored
    if name_supplied == name_stored:
        logging.info(
            "Found exact speaker name match for '{}'".format(name_stored_original)
        )
        return True, True

    # Case insensitive match; treat as an exact match
    name_supplied = name_supplied.lower()
    name_stored = name_stored.lower()
    if name_supplied == name_stored:
        logging.info(
            "Found case-insensitive exact speaker name match for '{}' as '{}'".format(
                name_supplied_original, name_stored_original
            )
        )
        return True, True

    # Normalised apostrophe match; treat as an exact match
    name_supplied = name_supplied.replace("’", "'")
    name_stored = name_stored.replace("’", "'")
    if name_supplied == name_stored:
        logging.info(
            "Found apostrophe-normalised exact speaker name match for '{}' as '{}'".format(
                name_supplied_original, name_stored_original
            )
        )
        return True, True

    # Partial match with start of name
    if name_stored.startswith(name_supplied):
        logging.info(
            "Found partial, start-of-name match for '{}' as '{}'".format(
                name_supplied_original, name_stored_original
            )
        )
        return True, False

    # Partial match with any part of name
    if name_supplied in name_stored:
        logging.info(
            "Found partial, any-part-of-name match for '{}' as '{}'".format(
                name_supplied_original, name_stored_original
            )
        )
        return True, False

    # Not found
    return False, False
