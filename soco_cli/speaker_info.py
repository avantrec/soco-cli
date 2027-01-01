"""Prints a table of information about the Sonos system."""

import datetime

import tabulate  # type: ignore

from soco_cli.speakers import speaker_address

# Collect speaker information from each speaker in turn
headers = [
    "Zone Name",
    "IP Address",
    "Visible",
    "CoOrd",
    "CoOrd IP",
    "Vol.",
    "Mute",
    "State",
    "Model Name",
    "Model No.",
    "HW Version",
    "SW Version",
]


# Used in the table where there's no value
NOT_APPLICABLE = "n/a"
BONDED = "Bonded"


def collect_speakers(device):
    """
    Get the details of every speaker in the system, as a list of dictionaries
    sorted by name, and a list of error messages. A speaker that can't be read
    has only a 'name' and an 'ip_address'.
    """
    speakers = []
    errors = []

    for sco in device.all_zones:
        # Load the speaker info
        try:
            sco.get_speaker_info()
        except BaseException as e:
            name, ip_address = sco.player_name, speaker_address(sco)
            speakers.append({"name": name, "ip_address": ip_address})
            errors.append(
                "Could not get speaker_info for {}: {}\nException: {}".format(
                    name, ip_address, e
                )
            )
            continue

        # Boost and Bridge don't support some attributes
        if sco.is_bridge:
            volume = NOT_APPLICABLE
            mute = NOT_APPLICABLE
            state = NOT_APPLICABLE
        else:
            volume = sco.volume
            mute = "On" if sco.mute else "Off"
            # Bonded speakers return errors for transport and track info.
            # Wrap in an exception, and ignore.
            try:
                state = sco.get_current_transport_info()["current_transport_state"]
            except BaseException:
                # If we're here, assume the speakers are bonded
                # in a Home Theatre configuration
                state = BONDED

        # Find the coordinator IP
        coord = sco.group.coordinator
        if sco is coord:
            coord_ip = ""
        else:
            coord_ip = speaker_address(coord)
            # Overwrite the 'state'
            if state != BONDED:
                state = sco.group.coordinator.get_current_transport_info()[
                    "current_transport_state"
                ]

        # Set up the information for the speaker
        speakers.append({
            "name": sco.player_name,
            "ip_address": speaker_address(sco),
            "visible": sco.is_visible,
            "is_coordinator": sco.is_coordinator,
            "coordinator": coord.player_name,
            "coordinator_ip": coord_ip,
            "volume": volume,
            "mute": mute,
            "state": state,
            "model_name": sco.speaker_info["model_name"].replace("Sonos ", ""),
            "model_number": sco.speaker_info["model_number"],
            "hardware_version": sco.speaker_info["hardware_version"],
            "software_version": sco.speaker_info["software_version"],
            "display_version": sco.speaker_info["display_version"],
            "serial_number": sco.speaker_info.get("serial_number"),
        })

    speakers.sort(key=lambda details: (details["name"], details["ip_address"]))
    return speakers, errors


def speaker_to_dict(details, serial=False):
    """
    The JSON output for one of the speakers from collect_speakers(), with its
    serial number if requested.
    """
    result = {}
    for field in [
        "name",
        "ip_address",
        "visible",
        "coordinator",
        "volume",
        "mute",
        "state",
        "model_name",
        "model_number",
        "hardware_version",
        "software_version",
        "display_version",
    ]:
        value = details.get(field)
        if field in ("volume", "mute", "state") and value in (NOT_APPLICABLE, BONDED):
            value = None
        result[field] = value
    if result["mute"] is not None:
        result["mute"] = result["mute"] == "On"
    if serial:
        result["serial_number"] = details.get("serial_number")
    return result


def print_speaker_table(device, serial=False):
    """
    Serial numbers are only included if requested: they identify the devices,
    and the table can be shared, e.g., when reporting a problem.
    """
    all_speakers, errors = collect_speakers(device)
    details = [s for s in all_speakers if "model_number" in s]
    models = {s["model_number"] for s in details}
    speakers = [
        [
            s["name"],
            s["ip_address"],
            "Yes" if s["visible"] else "No",
            "Yes" if s["is_coordinator"] else "No",
            s["coordinator_ip"],
            s["volume"],
            s["mute"],
            s["state"],
            s["model_name"],
            s["model_number"],
            s["hardware_version"],
            "{} ({})".format(s["software_version"], s["display_version"]),
        ]
        for s in details
    ]
    table_headers = list(headers)
    if serial:
        table_headers.append("Serial No.")
        for row, s in zip(speakers, details):
            row.append(s["serial_number"])

    # Print the date and time
    print()
    print(
        "Report generated on:",
        datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC (%A)"
        ),
    )

    # Print the speaker information table in a nice format
    print()
    print(tabulate.tabulate(speakers, table_headers, numalign="center"))

    # Print the list of unique model numbers
    print("\nSonos model numbers present:", end="")
    for index, model in enumerate(sorted(models)):
        print(" " + model, end="")
        if index != len(models) - 1:
            print(",", end="")
        else:
            print(".", end="")
    print(
        "\nDevice counts: {} total Sonos device(s), {} unique model(s).".format(
            len(speakers), len(models)
        )
    )
    print()

    # List any speakers that couldn't be inspected, along with the
    # relevant exception
    if len(errors) != 0:
        for error in errors:
            print(error)
        print()
        return False
    return True
