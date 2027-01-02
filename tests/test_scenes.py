"""Tests for saving and applying scenes."""

import itertools
import json
import os
import threading

import pytest

from soco_cli import scenes
from soco_cli.scenes import LiveGroup, Room, Scene, ScenesFileError, plan_steps


@pytest.fixture(autouse=True)
def scenes_file(monkeypatch, tmp_path):
    path = str(tmp_path / "config" / "scenes.json")
    monkeypatch.setattr(scenes, "SCENES_FILE", path)
    return path


def make_scene(name="Evening", groups=(("A", "B"), ("C",)), volume=20):
    rooms = {
        speaker_id: Room("Room " + speaker_id, volume, False)
        for group in groups
        for speaker_id in group
    }
    return Scene(name, [list(g) for g in groups], rooms)


# Storage


def test_no_scenes_yet(scenes_file):
    assert scenes.load_scenes("S1") == []
    assert scenes.find_scene("S1", "evening") is None
    assert scenes.remove_scene("S1", "evening") is False
    assert not os.path.exists(scenes_file)


def test_save_and_load():
    scene = make_scene()
    scene.rooms["C"] = Room("Café", None, True)
    scenes.store_scene("S1", scene)
    assert scenes.load_scenes("S1") == [scene]


def test_names_ignore_case_and_saving_again_replaces():
    scenes.store_scene("S1", make_scene("Evening", volume=20))
    scenes.store_scene("S1", make_scene("EVENING", volume=30))
    (scene,) = scenes.load_scenes("S1")
    assert (scene.name, scene.rooms["A"].volume) == ("EVENING", 30)
    assert scenes.find_scene("S1", "evening") == scene
    assert scenes.find_scene("S1", "even") is None


def test_systems_are_separate():
    scenes.store_scene("S1", make_scene(volume=10))
    scenes.store_scene("S2", make_scene(volume=50))
    assert scenes.remove_scene("S1", "evening") is True
    assert scenes.load_scenes("S1") == []
    assert scenes.find_scene("S2", "evening").rooms["A"].volume == 50


def test_scenes_are_listed_by_name():
    for name in ["morning", "Evening", "party"]:
        scenes.store_scene("S1", make_scene(name))
    assert [s.name for s in scenes.load_scenes("S1")] == ["Evening", "morning", "party"]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        '{"format": 1}',
        '{"format": 2, "systems": {}}',
        '{"format": 1, "systems": {"S1": []}}',
    ],
)
def test_damaged_file_is_an_error_and_is_kept(scenes_file, content):
    os.makedirs(os.path.dirname(scenes_file))
    with open(scenes_file, "w") as f:
        f.write(content)
    with pytest.raises(ScenesFileError) as e:
        scenes.load_scenes("S1")
    assert scenes_file in str(e.value)
    with pytest.raises(ScenesFileError):
        scenes.store_scene("S1", make_scene())
    with pytest.raises(ScenesFileError):
        scenes.remove_scene("S1", "x")
    with open(scenes_file) as f:
        assert f.read() == content


def test_failure_while_writing_keeps_the_old_file(scenes_file, monkeypatch):
    scenes.store_scene("S1", make_scene())

    def fails(*args):
        raise OSError("Disk full")

    monkeypatch.setattr(scenes.os, "replace", fails)
    with pytest.raises(OSError):
        scenes.store_scene("S1", make_scene(volume=99))
    assert scenes.find_scene("S1", "evening").rooms["A"].volume == 20
    assert sorted(os.listdir(os.path.dirname(scenes_file))) == [
        "scenes.json",
        "scenes.json.lock",
    ]


def test_saves_at_the_same_time_are_all_kept():
    names = ["scene {}".format(i) for i in range(20)]
    threads = [
        threading.Thread(target=scenes.store_scene, args=("S1", make_scene(name)))
        for name in names
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(scenes.load_scenes("S1")) == 20


def test_file_can_be_edited(scenes_file):
    scenes.store_scene("S1", make_scene("Evening"))
    with open(scenes_file) as f:
        text = f.read()
    with open(scenes_file, "w") as f:
        f.write(text.replace('"name": "Evening"', '"name": "Party"'))
    assert scenes.find_scene("S1", "party").name == "Party"
    assert scenes.remove_scene("S1", "party")
    with open(scenes_file, "w") as f:
        f.write(text.replace('"volume": 20', '"volume": "20"'))
    with pytest.raises(ScenesFileError):
        scenes.find_scene("S1", "evening")


DAMAGED = [
    {},
    None,
    "text",
    {"name": "Bad", "groups": [["A"]], "rooms": {}},
    {"name": 5, "groups": [], "rooms": {}},
] + [
    {
        "name": "Bad",
        "groups": groups,
        "rooms": {"A": {"name": "a", "volume": volume, "mute": False}},
    }
    for groups, volume in [
        ([["A"]], "loud"),
        ([["A"]], 101),
        ([["A"]], True),
        ([["A"], ["A"]], 1),
    ]
]


@pytest.mark.parametrize("damaged", DAMAGED)
def test_damaged_scene_does_not_affect_the_others(scenes_file, damaged):
    def read():
        with open(scenes_file) as f:
            return json.load(f)["systems"]["S1"]

    scenes.store_scene("S1", make_scene("Good"))
    with open(scenes_file) as f:
        data = json.load(f)
    data["systems"]["S1"]["bad"] = damaged
    with open(scenes_file, "w") as f:
        json.dump(data, f)

    assert [s.name for s in scenes.load_scenes("S1")] == ["Good"]
    assert scenes.damaged_scenes("S1") == ["bad"]
    assert scenes.damaged_scenes("S2") == []
    assert scenes.find_scene("S1", "good").name == "Good"
    with pytest.raises(ScenesFileError) as e:
        scenes.find_scene("S1", "Bad")
    assert "'Bad'" in str(e.value) and scenes_file in str(e.value)

    # It's kept, so that it can be corrected, until it's deleted or replaced
    scenes.store_scene("S1", make_scene("Another"))
    assert read()["bad"] == damaged
    assert scenes.remove_scene("S1", "bad")
    assert sorted(read()) == ["another", "good"]


def test_damaged_scene_can_be_replaced(scenes_file):
    scenes.store_scene("S1", make_scene("Bad", volume=101))
    assert scenes.damaged_scenes("S1") == ["bad"]
    scenes.store_scene("S1", make_scene("Bad"))
    assert scenes.damaged_scenes("S1") == []
    assert scenes.find_scene("S1", "bad")


def test_file_is_readable(scenes_file):
    scenes.store_scene("S1", make_scene("Café"))
    with open(scenes_file, encoding="utf-8") as f:
        text = f.read()
    assert "Café" in text and "\n" in text
    assert json.loads(text)["systems"]["S1"]["café"]["groups"] == [["A", "B"], ["C"]]


# Planning. In these, 'A>BC' is a group led by A, and '*' means it's playing.


def live(text):
    groups = []
    for part in text.split():
        playing = part.endswith("*")
        leader, _, others = part.rstrip("*").partition(">")
        groups.append(LiveGroup(leader, [leader] + list(others), playing))
    return groups


def grouping_steps(scene_text, live_text):
    groups = [g.members for g in live(scene_text)]
    steps, _ = plan_steps(make_scene(groups=groups), live(live_text))
    return " ".join(
        "{}:{}".format(s.speaker_id, s.value or "leave")
        for s in steps
        if s.kind in ("leave", "join")
    )


@pytest.mark.parametrize(
    "scene, now, steps",
    [
        # Nothing to do, whoever leads
        ("A>B C", "A>B C", ""),
        ("A>B C", "B>A* C", ""),
        # Splitting
        ("A B", "A>B", "B:leave"),
        ("A B C", "A>BC", "B:leave C:leave"),
        # Merging
        ("A>BC", "A B C", "B:A C:A"),
        # A follower leaves its old group before its volume is set
        ("A>B C", "A C>B", "B:leave B:A"),
        # A leader must be on its own before joining
        ("A>B C", "B>C A", "C:leave B:A"),
        # The leader leaves first, so that B keeps the music and needn't leave
        ("B C>A", "A>B* C*", "A:leave A:C"),
        # If nothing is playing, B leaves first, so that A's queue doesn't
        # replace B's
        ("B C>A", "A>B C*", "B:leave A:C"),
        # Swapping rooms between groups
        ("A>B C>D", "A>D C>B", "B:leave D:leave B:A D:C"),
        # The new leader is following another room
        ("A>B C", "C>AB", "A:leave B:leave B:A"),
        # Join the room that's playing
        ("A>BC", "A B* C", "A:B C:B"),
        ("A>BC", "A* B* C", "B:A C:A"),
        ("A>BC", "A B* C*", "A:B C:B"),
        # Rooms outside the scene
        ("A>B", "A B Z", "B:A"),
        ("A>B", "A>BZ", "Z:leave"),
        ("A B", "A>YZ B", "Y:leave Z:leave"),
        ("A>B", "A Z>B", "B:leave B:A"),
        # Missing rooms, and a missing leader
        ("A>BC", "A B", "B:A"),
        ("A>BC", "B C", "C:B"),
        ("A>B C", "C", ""),
    ],
)
def test_grouping_steps(scene, now, steps):
    assert grouping_steps(scene, now) == steps


def test_missing_rooms_are_named():
    _, missing = plan_steps(make_scene(), live("A C"))
    assert missing == ["Room B"]


def test_volume_and_mute_order():
    scene = make_scene(groups=[["A"], ["B"], ["C"]])
    scene.rooms["A"] = Room("A", 30, True)
    scene.rooms["C"] = Room("C", None, False)
    steps, _ = plan_steps(scene, live("A B C"))
    assert [(s.kind, s.speaker_id, s.value) for s in steps] == [
        # Mute first if the room will be muted, otherwise set the volume first
        ("mute", "A", True),
        ("volume", "A", 30),
        ("volume", "B", 20),
        ("mute", "B", False),
        ("mute", "C", False),
    ]


def partitions(rooms):
    """Every way of grouping rooms."""
    if not rooms:
        yield []
        return
    first, rest = rooms[0], rooms[1:]
    for others in partitions(rest):
        yield [[first]] + others
        for i, group in enumerate(others):
            yield others[:i] + [[first] + group] + others[i + 1 :]


def with_leaders(groups):
    """Every choice of leader for each group."""
    choices = [[[x] + [y for y in g if y != x] for x in g] for g in groups]
    return itertools.product(*choices)


class Home:
    """A simple model of Sonos grouping."""

    def __init__(self, groups, promote):
        self.groups = [list(g) for g in groups]
        self.promote = promote

    def group_of(self, room):
        return next(g for g in self.groups if room in g)

    def leave(self, room):
        group = self.group_of(room)
        if len(group) == 1:
            return
        was_leader = group[0] == room
        group.remove(room)
        if was_leader and self.promote == "last":
            group.insert(0, group.pop())
        self.groups.append([room])

    def join(self, room, leader):
        old, new = self.group_of(room), self.group_of(leader)
        assert new[0] == leader, "Joined a room that isn't a leader"
        assert old[0] != room or len(old) == 1, "Took its followers along"
        assert new is not old, "Already there"
        old.remove(room)
        if not old:
            self.groups.remove(old)
        new.append(room)


def test_every_arrangement_of_rooms():
    """From every arrangement of five rooms to every one of four of them."""
    checked = 0
    targets = [list(p) for p in partitions("ABCD")]
    for now in partitions("ABCDZ"):
        for led in with_leaders(now):
            for target in targets:
                for playing in [False, True]:
                    for promote in ["first", "last"]:
                        check_arrangement(led, target, playing, promote)
                        checked += 1
    assert checked > 10000


def check_arrangement(led, target, playing, promote):
    scene = make_scene(groups=target)
    groups = [LiveGroup(g[0], list(g), playing and i == 0) for i, g in enumerate(led)]
    steps, missing = plan_steps(scene, groups)
    assert missing == []
    home = Home(led, promote)
    ready = set()
    for step in steps:
        if step.kind == "leave":
            home.leave(step.speaker_id)
        elif step.kind == "join":
            assert step.speaker_id in ready
            home.join(step.speaker_id, step.value)
        else:
            # Only in a group that's right, though it may lack some rooms
            wanted = next(g for g in target if step.speaker_id in g)
            assert set(home.group_of(step.speaker_id)) <= set(wanted)
            if step.kind == "mute":
                ready.add(step.speaker_id)
    result = [set(g) for g in home.groups if set(g) != {"Z"}]
    assert sorted(map(sorted, result)) == sorted(map(sorted, target))
    # The second time, there's nothing to regroup
    again = [LiveGroup(g[0], list(g), False) for g in home.groups]
    assert not [s for s in plan_steps(scene, again)[0] if s.kind in ("leave", "join")]
