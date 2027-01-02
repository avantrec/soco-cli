"""
Scenes: save which rooms are grouped, and their volumes and mute states, and
restore them later.

There are three parts: storing scenes in a file, planning the steps that turn
the present state into the saved one, and performing them.
"""

import json
import logging
import os
import tempfile
import threading
from collections import namedtuple
from contextlib import contextmanager
from time import monotonic, sleep
from typing import Any, Dict, List, Optional, Set, Tuple, Union  # noqa: F401

from soco import SoCo  # type: ignore

from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir
from soco_cli.file_lock import FileLock

SCENES_FILE = os.path.join(CONFIG_DIR, "scenes.json")
FILE_FORMAT = 1

# Reading, changing and writing the file must be done by one program, and one
# thread in it, at a time
_thread_lock = threading.Lock()


@contextmanager
def _file_lock():
    with _thread_lock:
        ensure_config_dir(os.path.dirname(SCENES_FILE))
        with FileLock(SCENES_FILE + ".lock", poll_interval=0.02):
            yield


# Scenes are captured and applied one at a time, so that they can't be mixed
_speakers_lock = threading.Lock()

# After a change, some speakers go on reporting the old groups for a while: about
# five seconds has been seen on S1. This is the longest wait for them to agree.
AGREEMENT_TIMEOUT = 15.0
AGREEMENT_INTERVAL = 0.5

# The state of one room. 'volume' is None if it's fixed.
Room = namedtuple("Room", ["name", "volume", "mute"])

# 'groups' is a list of lists of speaker IDs, each with its leader first.
# 'rooms' has a Room for each speaker ID.
Scene = namedtuple("Scene", ["name", "groups", "rooms"])

# A group at present. 'members' includes the leader.
LiveGroup = namedtuple("LiveGroup", ["leader", "members", "playing"])

# One change to make. 'kind' is 'leave', 'mute', 'volume' or 'join'. For
# 'join', 'value' is the ID of the group's leader.
Step = namedtuple("Step", ["kind", "speaker_id", "value"])


# A scene in the file that isn't valid, e.g., because of a mistake when editing it.
# It's kept as it is, so that it can be corrected.
DamagedScene = namedtuple("DamagedScene", ["data"])

INVALID_DATA_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


class ScenesFileError(Exception):
    pass


# Storage


def _to_data(scene: Scene) -> dict:
    return {
        "name": scene.name,
        "groups": scene.groups,
        "rooms": {i: dict(room._asdict()) for i, room in scene.rooms.items()},
    }


def _from_data(data: Any) -> Scene:
    """Raises an exception of some kind if the data isn't a valid scene."""
    rooms = {}
    for speaker_id, values in data["rooms"].items():
        room = Room(values["name"], values["volume"], values["mute"])
        if not isinstance(room.name, str) or not isinstance(room.mute, bool):
            raise ValueError("Invalid room")
        if room.volume is not None:
            if type(room.volume) is not int or not 0 <= room.volume <= 100:
                raise ValueError("Invalid volume")
        rooms[speaker_id] = room
    groups = [list(group) for group in data["groups"]]
    grouped = [speaker_id for group in groups for speaker_id in group]
    if sorted(grouped) != sorted(rooms) or not all(groups):
        raise ValueError("The groups don't match the rooms")
    if not isinstance(data["name"], str):
        raise ValueError("Invalid name")
    return Scene(data["name"], groups, rooms)


def _key(name: str) -> str:
    return name.strip().lower()


def _read_scene(key: str, data: Any) -> Tuple[str, Union[Scene, DamagedScene]]:
    try:
        scene = _from_data(data)
    except INVALID_DATA_ERRORS as e:
        logging.info("Invalid scene '{}': {!r}".format(key, e))
        return _key(key), DamagedScene(data)
    # The name is used, not the key, in case the file has been edited
    return _key(scene.name), scene


def _read_file() -> Dict[str, Dict[str, Union[Scene, DamagedScene]]]:
    """Returns the scenes for each system. Raises ScenesFileError if damaged."""
    try:
        with open(SCENES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if data["format"] != FILE_FORMAT:
            raise ValueError("Unknown format")
        return {
            system: dict(_read_scene(key, scene) for key, scene in saved.items())
            for system, saved in data["systems"].items()
        }
    except FileNotFoundError:
        return {}
    except INVALID_DATA_ERRORS as e:
        logging.info("Invalid scenes file: {!r}".format(e))
        raise ScenesFileError(
            "The scenes file '{}' is damaged; correct it or remove it".format(
                SCENES_FILE
            )
        )


def _write_file(systems: Dict[str, Dict[str, Union[Scene, DamagedScene]]]) -> None:
    """Write a new file, then swap it in, so that a failure can't damage the old one."""
    data = {
        "format": FILE_FORMAT,
        "systems": {
            system: {
                key: scene.data if isinstance(scene, DamagedScene) else _to_data(scene)
                for key, scene in saved.items()
            }
            for system, saved in systems.items()
        },
    }
    directory = os.path.dirname(SCENES_FILE)
    ensure_config_dir(directory)
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix="scenes-")
    try:
        with open(descriptor, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
        os.replace(temporary, SCENES_FILE)
    except BaseException:
        os.remove(temporary)
        raise


def load_scenes(household_id: str) -> List[Scene]:
    """All of a system's valid scenes, sorted by name."""
    saved = _read_file().get(household_id, {})
    return [scene for _, scene in sorted(saved.items()) if isinstance(scene, Scene)]


def damaged_scenes(household_id: str) -> List[str]:
    """The names of any of a system's scenes that aren't valid."""
    saved = _read_file().get(household_id, {})
    return sorted(k for k, scene in saved.items() if isinstance(scene, DamagedScene))


def find_scene(household_id: str, name: str) -> Optional[Scene]:
    """Raises ScenesFileError if the scene isn't valid."""
    scene = _read_file().get(household_id, {}).get(_key(name))
    if isinstance(scene, DamagedScene):
        raise ScenesFileError(
            "Scene '{}' in the scenes file '{}' is damaged; correct it or delete"
            " it".format(name, SCENES_FILE)
        )
    return scene


def store_scene(household_id: str, scene: Scene) -> None:
    """Save a scene, replacing any with the same name."""
    with _file_lock():
        systems = _read_file()
        systems.setdefault(household_id, {})[_key(scene.name)] = scene
        _write_file(systems)


def remove_scene(household_id: str, name: str) -> bool:
    """Delete a scene. Returns False if there isn't one with this name."""
    with _file_lock():
        systems = _read_file()
        if systems.get(household_id, {}).pop(_key(name), None) is None:
            return False
        _write_file(systems)
        return True


# Planning


def plan_steps(
    scene: Scene, live_groups: List[LiveGroup]
) -> Tuple[List[Step], List[str]]:
    """
    Work out the steps that turn the present groups into those of the scene.
    Returns the steps, and the names of any of the scene's rooms that are
    missing.

    Rooms leave their groups first, then have their volumes and mute states
    set, and only then join other groups, so that no room starts to play at the
    wrong volume.
    """
    now = {member: group for group in live_groups for member in group.members}
    missing = sorted(
        room.name for speaker_id, room in scene.rooms.items() if speaker_id not in now
    )

    leaving = []  # type: List[str]
    joining = []  # type: List[Tuple[str, str]]
    for saved_group in scene.groups:
        group = [speaker_id for speaker_id in saved_group if speaker_id in now]
        if not group or set(now[group[0]].members) == set(group):
            # It doesn't matter if a different room leads the group
            continue

        # If one of the rooms is leading a group that's playing, the others
        # join it, so that the music carries on
        playing = [i for i in group if now[i].leader == i and now[i].playing]
        leader = playing[0] if playing else group[0]
        if now[leader].leader != leader:
            leaving.append(leader)
        else:
            # Other rooms in the scene will be moved when their turn comes
            leaving += [
                member for member in now[leader].members if member not in scene.rooms
            ]
        for speaker_id in group:
            if speaker_id != leader and now[speaker_id].leader != leader:
                leaving.append(speaker_id)
                joining.append((speaker_id, leader))

    leaving = _needed_leaves(leaving, {speaker_id for speaker_id, _ in joining}, now)
    steps = [Step("leave", speaker_id, None) for speaker_id in leaving]
    for saved_group in scene.groups:
        for speaker_id in saved_group:
            if speaker_id in now:
                steps += _sound_steps(speaker_id, scene.rooms[speaker_id])
    steps += [Step("join", speaker_id, leader) for speaker_id, leader in joining]
    return steps, missing


def _needed_leaves(
    leaving: List[str], joining: Set[str], now: Dict[str, LiveGroup]
) -> List[str]:
    """
    Put the rooms in the best order, and leave out those that will already be
    on their own.

    When a leader leaves, another room takes over its music and its queue. If
    it's playing, leaders go first, so that the music carries on. Otherwise they
    go last, so that the other rooms keep their own queues.

    A room that takes over the music and is about to join another group must
    still leave: it mustn't play that music at its new volume.
    """

    def order(speaker_id):
        if now[speaker_id].leader != speaker_id:
            return 1
        return 0 if now[speaker_id].playing else 2

    needed = []  # type: List[str]
    for speaker_id in sorted(leaving, key=order):
        others = set(now[speaker_id].members) - {speaker_id}
        if speaker_id not in joining or not now[speaker_id].playing:
            others -= set(needed)
        if others:
            needed.append(speaker_id)
    return needed


def _sound_steps(speaker_id: str, room: Room) -> List[Step]:
    """Set the volume while the room is quiet, if possible."""
    steps = [Step("mute", speaker_id, room.mute)]
    if room.volume is not None:
        volume = Step("volume", speaker_id, room.volume)
        steps.insert(1 if room.mute else 0, volume)
    return steps


# Saving and applying


class SceneError(Exception):
    pass


def _visible_groups(speaker: SoCo) -> List[Tuple[SoCo, List[SoCo]]]:
    """
    The leader and rooms of each group, sorted by name, according to one
    speaker. Hidden speakers (e.g.,
    in stereo pairs) follow their visible speaker, so they're left out.
    """
    # SoCo can return groups that are a few seconds old
    if hasattr(speaker, "zone_group_state"):
        speaker.zone_group_state.clear_cache()
    else:  # SoCo v0.27.1 (Python 3.5)
        speaker._zgs_cache.clear()  # pyright: ignore[reportAttributeAccessIssue]
    groups = []
    for group in speaker.all_groups:
        members = sorted(
            (m for m in group.members if m.is_visible), key=lambda m: m.player_name
        )
        if not members:
            # E.g., a Boost
            continue
        leader = group.coordinator if group.coordinator in members else members[0]
        groups.append((leader, [leader] + [m for m in members if m != leader]))
    return sorted(groups, key=lambda group: group[0].player_name)


def _agreed_groups(speaker: SoCo) -> List[Tuple[SoCo, List[SoCo]]]:
    """
    As _visible_groups(), but waits until every room reports the same groups.
    Raises SceneError if they don't.
    """

    def compare(groups):
        return {leader.uid: {m.uid for m in members} for leader, members in groups}

    deadline = monotonic() + AGREEMENT_TIMEOUT
    # Rooms that don't answer are only asked once
    silent = set()  # type: Set[Any]
    while True:
        groups = _visible_groups(speaker)
        expected = compare(groups)
        agreed = True
        for room in [m for _, members in groups for m in members]:
            if room is speaker or room.uid in silent:
                continue
            try:
                agreed = compare(_visible_groups(room)) == expected
            except Exception as e:
                logging.info("No groups from {}: {}".format(room.ip_address, e))
                silent.add(room.uid)
            if not agreed:
                break
        if agreed:
            return groups
        if monotonic() >= deadline:
            raise SceneError(
                "The speakers don't agree about which rooms are grouped; please"
                " try again"
            )
        logging.info("Waiting for the speakers to agree about the groups")
        sleep(AGREEMENT_INTERVAL)


def capture(speaker: SoCo, name: str) -> Scene:
    """Read the state of every room in the speaker's Sonos system."""
    with _speakers_lock:
        return _capture(speaker, name)


def _capture(speaker: SoCo, name: str) -> Scene:
    groups = _agreed_groups(speaker)
    rooms = {}
    for _, members in groups:
        for member in members:
            room_name = member.player_name
            try:
                volume = None if member.fixed_volume else member.volume
                rooms[member.uid] = Room(room_name, volume, member.mute)
            except Exception as e:
                raise SceneError(
                    "Scene '{}' not saved: can't read '{}': {}".format(
                        name, room_name, e
                    )
                )
    return Scene(name, [[m.uid for m in members] for _, members in groups], rooms)


def _is_playing(speaker: SoCo) -> bool:
    try:
        state = speaker.get_current_transport_info()["current_transport_state"]
    except Exception as e:
        # It only affects which room leads the group
        logging.info("Can't read the playback state: {}".format(e))
        return False
    return state in ("PLAYING", "TRANSITIONING")


def apply(speaker: SoCo, scene: Scene) -> List[str]:
    """
    Restore a scene. A problem with one room doesn't stop the others. Returns
    a description of each problem.
    """
    with _speakers_lock:
        return _apply(speaker, scene)


def _apply(speaker: SoCo, scene: Scene) -> List[str]:
    speakers = {}
    # Read now, because SoCo can ask a speaker for its name each time, which
    # fails if the speaker has stopped responding
    names = {}
    live_groups = []
    for leader, members in _agreed_groups(speaker):
        speakers.update({member.uid: member for member in members})
        names.update({member.uid: member.player_name for member in members})
        live_groups.append(
            LiveGroup(leader.uid, [m.uid for m in members], _is_playing(leader))
        )

    steps, missing = plan_steps(scene, live_groups)
    problems = ["'{}': not found".format(name) for name in missing]
    failed = set()  # type: Set[str]
    for step in steps:
        if step.speaker_id in failed:
            # In particular, don't join a group at the wrong volume
            continue
        name = names[step.speaker_id]
        if step.kind == "join" and step.value in failed:
            problems.append(
                "'{}': not grouped with '{}'".format(name, names[step.value])
            )
            continue
        logging.info("Scene step for '{}': {}".format(name, step))
        try:
            _perform(speakers[step.speaker_id], step, speakers)
        except Exception as e:
            problems.append("'{}': {}".format(name, e))
            failed.add(step.speaker_id)
    return problems


def _perform(room: SoCo, step: Step, speakers: Dict[str, SoCo]) -> None:
    if step.kind == "leave":
        room.unjoin()
    elif step.kind == "join":
        room.join(speakers[step.value])
    elif step.kind == "mute":
        if room.mute != step.value:
            room.mute = step.value
    elif room.volume != step.value and not room.fixed_volume:
        room.volume = step.value


def one_speaker_per_system(speakers: list) -> list:
    """
    Choose a visible speaker from each Sonos system. If none of a system's
    speakers can be read, one is still included, so that its error is reported.
    """
    chosen = {}  # type: Dict[str, Any]
    unreadable = []
    for speaker in speakers:
        try:
            if speaker.is_visible:
                chosen.setdefault(speaker.household_id, speaker)
        except Exception as e:
            logging.info("Can't read {}: {}".format(speaker, e))
            unreadable.append(speaker)
    result = list(chosen.values())
    if unreadable:
        known = {zone.ip_address for speaker in result for zone in speaker.all_zones}
        result += [s for s in unreadable if s.ip_address not in known][:1]
    return result


# Output


def scene_to_dict(scene: Scene) -> dict:
    return {
        "name": scene.name,
        "groups": [
            {
                "coordinator": scene.rooms[group[0]].name,
                "members": [scene.rooms[speaker_id].name for speaker_id in group],
            }
            for group in scene.groups
        ],
        "rooms": sorted(
            (dict(room._asdict()) for room in scene.rooms.values()),
            key=lambda room: room["name"],
        ),
    }


def scene_to_text(scene: Scene) -> str:
    lines = ["  " + scene.name]
    for group in scene.groups:
        rooms = []
        for speaker_id in group:
            room = scene.rooms[speaker_id]
            volume = "fixed volume" if room.volume is None else str(room.volume)
            muted = ", muted" if room.mute else ""
            rooms.append("{} ({}{})".format(room.name, volume, muted))
        lines.append("    " + ", ".join(rooms))
    return "\n".join(lines)
