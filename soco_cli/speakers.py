"""Manages speaker information for Cached Discovery mode."""

import ipaddress
import logging
import os
import pickle
import sys
from collections import namedtuple

import soco  # type: ignore
import tabulate  # type: ignore

from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir, write_file
from soco_cli.match_speaker_names import AmbiguousSpeakerName, select_speaker

# Type for holding speaker details
SonosDevice = namedtuple(
    "SonosDevice",
    [
        "household_id",
        "ip_address",
        "speaker_name",
        "is_visible",
        "model_name",
        "display_version",
        "port",
    ],
    rename=False,
)
# Speaker caches saved before 'port' was added unpickle with the default port
SonosDevice.__new__.__defaults__ = (1400,)

DEFAULT_PORT = 1400


def speaker_address(speaker):
    """
    Return the address of a speaker as 'ip_address', or as
    'ip_address:port' if the speaker doesn't use the default port. Players
    such as the Sonos Amp Multi share an IP address, using different ports.
    Works for both SoCo and SonosDevice objects.
    """
    port = getattr(speaker, "port", DEFAULT_PORT)
    if port == DEFAULT_PORT:
        return speaker.ip_address
    return "{}:{}".format(speaker.ip_address, port)


def parse_speaker_address(address):
    """
    Parse a speaker address of the form 'ip_address' or
    'ip_address:port'. Returns an (ip_address, port) tuple, or None if
    'address' is not a valid speaker address.
    """
    ip_address = address
    port = DEFAULT_PORT  # type: int
    if ":" in address:
        ip_address, port_str = address.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            return None
        if not 1 <= port <= 65535:
            return None
    if not Speakers.is_ipv4_address(ip_address):
        return None
    return ip_address, port


def create_soco(ip_address, port=DEFAULT_PORT):
    """
    Create a SoCo object, only supplying the port if it's not the default
    (older SoCo versions don't accept a port argument).
    """
    if port == DEFAULT_PORT:
        return soco.SoCo(ip_address)
    return soco.SoCo(ip_address, port)


class Speakers:
    """
    A class for discovering Sonos speakers, saving and loading speaker data,
    and finding speakers by name. An alternative to using SoCo discovery.
    """

    def __init__(
        self,
        save_directory=None,
        save_file=None,
        network_threads=256,
        network_timeout=0.1,
        min_netmask=24,
        subnets=None,
    ):
        self._save_directory = save_directory if save_directory else CONFIG_DIR
        self._save_file = save_file if save_file else "speakers_v2.pickle"
        self.remove_deprecated_pickle_files()
        self._network_threads = network_threads
        self._network_timeout = network_timeout
        self._min_netmask = min_netmask
        self._speakers = []
        self.subnets = subnets  # Calls the setter

    def remove_deprecated_pickle_files(self):
        """Remove any older, incompatible versions of the pickle file"""
        for old_file in ["speakers.pickle"]:
            pathname = os.path.join(self._save_directory, old_file)
            if os.path.exists(pathname):
                logging.info("Removing old local speaker cache {}".format(pathname))
                # print("Removing deprecated local speaker file:", pathname)
                os.remove(pathname)

    @property
    def speaker_cache_loaded(self):
        return bool(self._speakers)

    @property
    def speaker_cache_file_exists(self):
        return os.path.exists(self.save_pathname)

    @property
    def speakers(self):
        return self._speakers

    @property
    def save_directory(self):
        return self._save_directory

    @save_directory.setter
    def save_directory(self, directory):
        self._save_directory = directory

    @property
    def save_file(self):
        return self._save_file

    @save_file.setter
    def save_file(self, file):
        self._save_file = file

    @property
    def save_pathname(self):
        return os.path.join(self._save_directory, self._save_file)

    @property
    def network_threads(self):
        return self._network_threads

    @network_threads.setter
    def network_threads(self, threads):
        self._network_threads = threads

    @property
    def network_timeout(self):
        return self._network_timeout

    @network_timeout.setter
    def network_timeout(self, timeout):
        self._network_timeout = timeout

    @property
    def min_netmask(self):
        return self._min_netmask

    @min_netmask.setter
    def min_netmask(self, min_netmask):
        self._min_netmask = min_netmask

    @property
    def subnets(self):
        return self._subnets

    @subnets.setter
    def subnets(self, subnets, check_valid=True):
        # Check for valid networks
        if subnets is not None:
            subnets = [subnet.strip() for subnet in subnets]
            self._subnets_arg = True  # True if subnets has been set
            invalid = []
            for subnet in subnets:
                try:
                    _ = ipaddress.IPv4Network(subnet, strict=False)
                except (ipaddress.AddressValueError, ValueError):
                    logging.info("Invalid network/subnet: {}".format(subnet))
                    invalid.append(subnet)
            for subnet in invalid:
                subnets.remove(subnet)
            logging.info("Setting search subnets to: {}".format(subnets))
        else:
            self._subnets_arg = False
        self._subnets = subnets

    def set_subnets_no_check(self, subnets):
        if subnets is not None:
            subnets = [subnet.strip() for subnet in subnets]
            self._subnets_arg = True
        else:
            self._subnets_arg = False
        self._subnets = subnets

    def save(self):
        """
        Saves the speaker list as a pickle file. Returns False if there are no
        speakers, or if the file can't be written: the list can still be used.
        """
        if not self._speakers:
            return False
        ensure_config_dir(self._save_directory)
        try:
            write_file(self.save_pathname, pickle.dumps(self._speakers))
        except OSError as e:
            print(
                "Warning: can't save the local speaker list: {}".format(e),
                file=sys.stderr,
                flush=True,
            )
            return False
        return True

    def load(self):
        """Loads a saved speaker list"""
        if os.path.exists(self.save_pathname):
            try:
                with open(self.save_pathname, "rb") as f:
                    speakers = pickle.load(f)
            except Exception as e:
                logging.info("Can't load the local speaker list: {}".format(e))
                return False
            if (
                not isinstance(speakers, list)
                or not speakers
                or not all(isinstance(speaker, SonosDevice) for speaker in speakers)
            ):
                logging.info("Invalid local speaker list")
                return False
            self._speakers = speakers
            return True
        return False

    def clear(self):
        """Clears the in-memory speaker list"""
        self._speakers = []

    def remove_save_file(self):
        """Removes the saved speaker list file"""
        os.remove(self.save_pathname)
        return self.save_pathname

    def rename(self, old_name, new_name, address=None):
        """
        Rename a speaker in the list, and any others in its room. Other Sonos
        systems can have a speaker with the same name, so 'address' (from
        speaker_address()) identifies the speaker, if supplied.
        """
        household_id = None
        if address is not None:
            for speaker in self._speakers:
                if speaker_address(speaker) == address:
                    household_id = speaker.household_id
            if household_id is None:
                logging.info("Speaker at {} is not in the list".format(address))
                return False
        renamed = False
        for index, speaker in enumerate(self._speakers):
            if old_name.replace("’", "'") != speaker.speaker_name.replace("’", "'"):
                continue
            # The speakers in a stereo pair, for example, have the same name
            if household_id is None:
                household_id = speaker.household_id
            if speaker.household_id == household_id:
                self._speakers[index] = speaker._replace(speaker_name=new_name)
                renamed = True
        if not renamed:
            logging.info("Failed to find speaker '{}' for rename".format(old_name))
            return False
        logging.info(
            "Renamed speaker in cache: '{}' to '{}'".format(old_name, new_name)
        )
        self.save()
        logging.info("Saved updated cache file")
        return True

    @staticmethod
    def is_ipv4_address(ip_address):
        """Tests for an IPv4 address"""
        try:
            ipaddress.IPv4Network(ip_address)
            return True
        except ValueError:
            return False

    @staticmethod
    def get_sonos_device_data(ip_addr, port=DEFAULT_PORT):
        """Get information from a Sonos device"""
        try:
            speaker = create_soco(str(ip_addr), port)
            logging.info("Querying device at {}".format(speaker_address(speaker)))
            info = speaker.get_speaker_info(refresh=True, timeout=3.0)
            if info is not None:
                return SonosDevice(
                    speaker.household_id,
                    str(ip_addr),
                    info["zone_name"],
                    speaker.is_visible,
                    info["model_name"],
                    info["display_version"],
                    port,
                )
            else:
                raise Exception
        except:
            logging.info("Not a Sonos device: '{}' (port {})".format(ip_addr, port))
            return None

    def discover(self):
        """
        Discover the Sonos speakers on the network(s) to which
        this host is attached. The present list is kept until this is
        complete, or if it fails.
        """
        speakers = []
        devices = None
        if not (self._subnets_arg and not self.subnets):
            devices = soco.discovery.scan_network(
                include_invisible=True,
                multi_household=True,
                scan_timeout=self._network_timeout,
                max_threads=self._network_threads,
                min_netmask=self._min_netmask,
                networks_to_scan=self._subnets,
            )

        if devices is None:
            logging.info("No devices discovered")
        else:
            # Populate the device information for each speaker
            for device in devices:
                speaker_data = self.get_sonos_device_data(
                    device.ip_address, getattr(device, "port", DEFAULT_PORT)
                )
                if speaker_data is not None:
                    speakers.append(speaker_data)
        self._speakers = speakers

    def find(self, speaker_name, require_visible=True):
        """Find a speaker by name and return its SoCo object."""

        def select(visible):
            return select_speaker(
                speaker_name,
                [
                    (speaker, speaker.speaker_name, speaker_address(speaker))
                    for speaker in self._speakers
                    if speaker.is_visible == visible
                ],
            )

        try:
            # A hidden speaker can have the same name as a visible one, e.g., in
            # a stereo pair
            speaker = select(True)
            if speaker is None and not require_visible:
                speaker = select(False)
        except AmbiguousSpeakerName as e:
            # stderr, like the other speaker lookup errors (so that callers such
            # as the Python API and the MCP server report it)
            print("Error: {}".format(e), file=sys.stderr, flush=True)
            return None

        if speaker is None:
            return None
        return create_soco(speaker.ip_address, speaker.port)

    def get_all_speakers(self):
        soco_speakers = []
        for speaker in self._speakers:
            soco_speakers.append(create_soco(speaker.ip_address, speaker.port))
        if soco_speakers:
            return soco_speakers
        return None

    def get_all_speaker_names(self, include_invisible=False):
        soco_speaker_names = []
        for speaker in self._speakers:
            if speaker.is_visible or include_invisible:
                soco_speaker_names.append(speaker.speaker_name)
        soco_speaker_names.sort()
        return soco_speaker_names

    def print(self):
        if not self._speakers:
            return
        households = {}
        num_devices = 0
        for device in self._speakers:
            if device.household_id not in households:
                households[device.household_id] = []
            if device.is_visible:
                visible = "Visible"
            else:
                visible = "Hidden"
            households[device.household_id].append((
                device.speaker_name,
                speaker_address(device),
                device.model_name.replace("Sonos ", ""),
                visible,
                device.display_version,
            ))
            num_devices += 1

        headers = [
            "Room/Zone Name",
            "IP Address",
            "Device Model",
            "Visibility",
            "SW Version",
        ]
        for household in households:
            print()
            print("Sonos Household: {}\n".format(household))
            print(
                tabulate.tabulate(
                    sorted(households[household]),
                    headers,
                    numalign="left",
                    disable_numparse=True,
                )
            )
            print()

        print("{} Sonos Household(s) found".format(len(households)))
        print("{} Sonos device(s) found".format(num_devices))
        print()
