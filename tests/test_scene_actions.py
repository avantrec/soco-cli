"""Tests for the scene actions, using fake speakers that can be grouped."""

import json
import sys
import threading
from types import SimpleNamespace

import pytest

from soco_cli import action_catalogue, api, json_output, scenes, sonos, utils
from soco_cli.api import run_command


class FakeSpeaker:
    """A speaker that logs each change, and fails on request."""

    def __init__(self, system, name, visible=True, volume=20):
        self.system = system
        self._name = name
        self.zone_group_state = SimpleNamespace(clear_cache=system.refresh)
        self.uid = "ID_" + name.upper() + ("" if visible else "_SUB")
        self.ip_address = "ip-" + self.uid
        self.is_visible = visible
        self.playing = False
        self.fixed = False
        self.failing = set()
        self._volume = volume
        self._mute = False

    def _check(self, what):
        if what in self.failing:
            raise OSError("Timed out")

    def _log(self, what, *value):
        self._check(what)
        self.system.log.append(" ".join([self.player_name, what] + list(value)))

    @property
    def player_name(self):
        # SoCo can ask the speaker for this at any time
        if self.system.stale_names:
            self._check("name")
        return self._name

    @property
    def household_id(self):
        self._check("household_id")
        return self.system.household_id

    @property
    def volume(self):
        self._check("read")
        return 100 if self.fixed else self._volume

    @volume.setter
    def volume(self, value):
        assert not self.fixed
        self._log("volume", str(value))
        self._volume = value

    @property
    def fixed_volume(self):
        return self.fixed

    @property
    def mute(self):
        self._check("read")
        return self._mute

    @mute.setter
    def mute(self, value):
        self._log("mute", str(value))
        self._mute = value

    @property
    def group(self):
        return next(g for g in self.all_groups if self in g.members)

    @property
    def is_coordinator(self):
        return self.group.coordinator is self

    @property
    def all_groups(self):
        self._check("groups")
        groups = self.system.cached or self.system.views.get(self._name)
        groups = groups or self.system.groups
        return {Group(coordinator=g[0], members=set(g)) for g in groups if g}

    @property
    def all_zones(self):
        return set(self.system.speakers.values())

    def unjoin(self):
        self._log("leave")
        self.system.move(self, None)

    def join(self, leader):
        self._log("join", leader.player_name)
        assert leader.is_coordinator
        self.system.move(self, leader)

    def get_current_transport_info(self):
        self._check("state")
        state = "PLAYING" if self.playing else "STOPPED"
        return {"current_transport_state": state}


class Group(SimpleNamespace):
    __hash__ = object.__hash__


class System:
    def __init__(self, household_id, *names):
        self.household_id = household_id
        self.log = []
        self.stale_names = False
        self.cached = None
        # The groups according to each speaker, if they're out of date
        self.views = {}
        self.speakers = {name: FakeSpeaker(self, name) for name in names}
        self.groups = [[s] for s in self.speakers.values()]

    def refresh(self):
        self.cached = None

    def __getitem__(self, name):
        return self.speakers[name]

    def add_hidden(self, name):
        """E.g., a Sub, bonded to a visible speaker."""
        sub = FakeSpeaker(self, name, visible=False)
        sub.failing = {"read", "volume", "mute", "leave", "join", "state"}
        self[name].group_list().append(sub)

    def move(self, speaker, leader):
        bonded = [
            s
            for s in speaker.group_list()
            if s._name == speaker._name and s is not speaker
        ]
        for s in [speaker] + bonded:
            s.group_list().remove(s)
        self.groups = [g for g in self.groups if g]
        if leader:
            leader.group_list().extend([speaker] + bonded)
        else:
            self.groups.append([speaker] + bonded)

    def arrange(self, *groups):
        self.groups = [[self[name] for name in group.split()] for group in groups]
        self.log.clear()

    def state(self):
        return sorted(
            " ".join(s.player_name for s in g if s.is_visible) for g in self.groups if g
        )


FakeSpeaker.group_list = lambda self: next(g for g in self.system.groups if self in g)


@pytest.fixture(autouse=True)
def replaced(monkeypatch, tmp_path):
    monkeypatch.setattr(scenes, "SCENES_FILE", str(tmp_path / "scenes.json"))
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    monkeypatch.setattr(utils, "API", True)


@pytest.fixture
def home():
    return System("S1", "Kitchen", "Study", "Gym")


def run(speaker, *args):
    """Runs an action that should succeed."""
    code, output, error = run_command(speaker, *args)
    assert (code, error) == (0, "")
    return output


def run_json(speaker, *args):
    code, output, error = run_command(speaker, *args, json_output=True)
    return code, json.loads(output)["result"] if output else None, error


def test_save_change_and_apply(home):
    home.arrange("Kitchen Study", "Gym")
    home["Study"].mute = True
    run(home["Gym"], "save_scene", "Evening")
    home.arrange("Gym Kitchen", "Study")
    home["Kitchen"].volume = 70
    home["Study"].mute = False
    home.log.clear()
    assert run(home["Gym"], "apply_scene", "evening") == ""
    assert home.state() == ["Gym", "Kitchen Study"]
    assert home.log == [
        "Kitchen leave",
        "Kitchen volume 20",
        "Study mute True",
        "Study join Kitchen",
    ]


def test_applying_again_changes_nothing(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.log.clear()
    run(home["Gym"], "apply_scene", "x")
    assert home.log == []


def test_music_carries_on(home):
    home.arrange("Kitchen Study Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Kitchen", "Study", "Gym")
    home["Gym"].playing = True
    run(home["Kitchen"], "apply_scene", "x")
    assert home.state() == ["Gym Kitchen Study"]


def test_room_already_alone_is_not_told_to_leave(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Study Gym", "Kitchen")
    run(home["Gym"], "apply_scene", "x")
    assert home.state() == ["Gym", "Kitchen Study"]
    assert "Kitchen leave" not in home.log


def test_hidden_speakers_are_left_alone(home):
    home.add_hidden("Kitchen")
    # A Boost has a group of its own with nothing visible in it
    home.groups.append([FakeSpeaker(home, "Boost", visible=False)])
    run(home["Gym"], "save_scene", "x")
    scene = scenes.find_scene("S1", "x")
    assert set(scene.rooms) == {"ID_KITCHEN", "ID_STUDY", "ID_GYM"}
    home["Study"].join(home["Kitchen"])
    run(home["Gym"], "apply_scene", "x")
    assert home.state() == ["", "Gym", "Kitchen", "Study"]


def test_fixed_volume_is_neither_saved_nor_set(home):
    home["Study"].fixed = True
    run(home["Gym"], "save_scene", "x")
    assert scenes.find_scene("S1", "x").rooms["ID_STUDY"].volume is None
    run(home["Gym"], "apply_scene", "x")
    # Saved with a volume, but fixed since then
    home["Study"].fixed = False
    run(home["Gym"], "save_scene", "x")
    home["Study"].fixed = True
    run(home["Gym"], "apply_scene", "x")
    assert home.log == []


def test_failed_save_keeps_the_old_scene(home):
    run(home["Gym"], "save_scene", "x")
    home["Kitchen"].volume = 50
    home["Study"].failing = {"read"}
    code, _, error = run_command(home["Gym"], "save_scene", "x")
    assert code == 1
    assert "'Study'" in error and "Timed out" in error
    assert scenes.find_scene("S1", "x").rooms["ID_KITCHEN"].volume == 20


def test_problems_do_not_stop_the_other_rooms(home):
    home.arrange("Kitchen Study Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Kitchen", "Study", "Gym")
    home["Study"].failing = {"join"}
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert code == 1
    assert home.state() == ["Kitchen Gym", "Study"]
    assert error.count("Error:") == 1
    assert "'Study': Timed out" in error


def test_room_does_not_join_if_its_volume_is_not_set(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Kitchen", "Study", "Gym")
    home["Study"].volume = 90
    home["Study"].failing = {"volume"}
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert (code, home.state()) == (1, ["Gym", "Kitchen", "Study"])
    assert error.count("Study") == 1


def test_no_room_joins_a_leader_that_could_not_leave_its_group(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Gym Kitchen", "Study")
    home["Kitchen"].failing = {"leave"}
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert (code, home.state()) == (1, ["Gym Kitchen", "Study"])
    assert "'Kitchen': Timed out" in error
    assert "'Study': not grouped with 'Kitchen'" in error


def test_room_that_stops_responding_does_not_stop_the_others(home):
    run(home["Gym"], "save_scene", "x")
    home.arrange("Study Kitchen Gym")
    home["Kitchen"]._volume = home["Gym"]._volume = 60
    everything = {"state", "leave", "read", "volume", "mute", "join", "name"}
    home["Study"].failing = everything
    move = home.move

    def move_and_expire(*args):
        move(*args)
        home.stale_names = True

    home.move = move_and_expire
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert code == 1
    assert "'Study': Timed out" in error
    assert (home["Kitchen"]._volume, home["Gym"]._volume) == (20, 20)


def test_no_room_joins_a_leader_that_does_not_respond(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Kitchen", "Study", "Gym")
    home["Kitchen"].failing = {"state", "read", "volume", "mute"}
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert (code, home.state()) == (1, ["Gym", "Kitchen", "Study"])
    assert "'Study': not grouped with 'Kitchen'" in error


@pytest.mark.parametrize("action", ["save_scene", "apply_scene"])
def test_groups_are_read_afresh(home, action):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    # The rooms are regrouped by something else, just after they were read
    home.cached = [list(g) for g in home.groups]
    home.arrange("Kitchen", "Study", "Gym")
    run(home["Gym"], action, "x")
    if action == "apply_scene":
        assert home.state() == ["Gym", "Kitchen Study"]
    else:
        assert len(scenes.find_scene("S1", "x").groups) == 3


def test_groups_are_read_afresh_with_soco_for_python_3_5(home):
    home.cached = [list(g) for g in home.groups]
    home.arrange("Kitchen Study", "Gym")
    del home["Gym"].zone_group_state
    home["Gym"]._zgs_cache = SimpleNamespace(clear=home.refresh)
    run(home["Gym"], "save_scene", "x")
    assert len(scenes.find_scene("S1", "x").groups) == 2


@pytest.fixture
def waits(home, monkeypatch):
    """The speakers catch up at the third wait. Returns the waits."""
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        if len(waited) == 3:
            home.views.clear()

    monkeypatch.setattr(scenes, "sleep", sleep)
    return waited


@pytest.mark.parametrize("behind", ["Kitchen", "Study", "Gym"])
def test_waits_until_the_speakers_agree_about_the_groups(home, waits, behind):
    run(home["Kitchen"], "save_scene", "apart")
    assert waits == []
    old = [list(g) for g in home.groups]
    home.arrange("Kitchen Study", "Gym")
    home.views[behind] = old
    run(home["Kitchen"], "save_scene", "x")
    assert len(waits) == 3
    assert len(scenes.find_scene("S1", "x").groups) == 2
    waits.clear()
    home.views[behind] = old
    run(home["Kitchen"], "apply_scene", "apart")
    assert home.state() == ["Gym", "Kitchen", "Study"]


def test_error_if_the_speakers_never_agree(home, monkeypatch):
    now = [0]
    monkeypatch.setattr(scenes, "monotonic", lambda: now[0])
    monkeypatch.setattr(scenes, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    run(home["Kitchen"], "save_scene", "x")
    home.views["Study"] = [[home["Study"], home["Gym"]], [home["Kitchen"]]]
    for action in ["save_scene", "apply_scene"]:
        code, _, error = run_command(home["Kitchen"], action, "x")
        assert code == 1
        assert "don't agree" in error
    assert home.log == []


def test_room_that_does_not_answer_is_not_waited_for(home, waits):
    run(home["Gym"], "save_scene", "x")
    home["Study"].failing = {"groups"}
    run(home["Gym"], "apply_scene", "x")
    assert waits == []


def test_scenes_are_applied_one_at_a_time(home):
    run(home["Gym"], "save_scene", "x")
    home["Study"].volume = 5
    thread = threading.Thread(
        target=run_command, args=(home["Gym"], "apply_scene", "x")
    )
    with scenes._speakers_lock:
        thread.start()
        thread.join(0.2)
        assert home["Study"].volume == 5
    thread.join()
    assert home["Study"].volume == 20


def test_several_problems_are_all_reported(home):
    run(home["Gym"], "save_scene", "x")
    for name in ["Kitchen", "Study"]:
        home[name]._volume = 5
        home[name].failing = {"volume"}
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert code == 1
    assert "'Kitchen'" in error and "'Study'" in error


def test_missing_room(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Study Gym")
    code, _, error = run_command(home["Gym"], "apply_scene", "x")
    assert code == 1
    assert "'Kitchen': not found" in error
    assert home.state() == ["Gym", "Study"]


def test_unknown_playing_state_does_not_matter(home):
    home.arrange("Kitchen Study", "Gym")
    run(home["Gym"], "save_scene", "x")
    home.arrange("Kitchen", "Study", "Gym")
    home["Study"].failing = {"state"}
    run(home["Gym"], "apply_scene", "x")
    assert home.state() == ["Gym", "Kitchen Study"]


def test_list_scenes(home):
    assert run(home["Gym"], "list_scenes") == ""
    assert run_json(home["Gym"], "list_scenes") == (0, [], "")
    home.arrange("Kitchen Study", "Gym")
    home["Study"].mute = True
    home["Gym"].fixed = True
    run(home["Gym"], "save_scene", "Evening")
    run(home["Gym"], "save_scene", "away")
    assert run(home["Gym"], "list_scenes").strip("\n").split("\n") == [
        "  away",
        "    Gym (fixed volume)",
        "    Kitchen (20), Study (20, muted)",
        "",
        "  Evening",
        "    Gym (fixed volume)",
        "    Kitchen (20), Study (20, muted)",
    ]
    code, result, _ = run_json(home["Gym"], "list_scenes")
    assert [scene["name"] for scene in result] == ["away", "Evening"]
    assert result[1] == {
        "name": "Evening",
        "groups": [
            {"coordinator": "Gym", "members": ["Gym"]},
            {"coordinator": "Kitchen", "members": ["Kitchen", "Study"]},
        ],
        "rooms": [
            {"name": "Gym", "volume": None, "mute": False},
            {"name": "Kitchen", "volume": 20, "mute": False},
            {"name": "Study", "volume": 20, "mute": True},
        ],
    }


def test_delete_scene(home):
    run(home["Gym"], "save_scene", "x")
    assert run_json(home["Gym"], "delete_scene", "X") == (0, None, "")
    assert scenes.load_scenes("S1") == []


@pytest.mark.parametrize("action", ["apply_scene", "delete_scene"])
def test_unknown_scene(home, action):
    code, output, error = run_command(home["Gym"], action, "nope")
    assert (code, output) == (1, "")
    assert "Scene 'nope' not found" in error


@pytest.mark.parametrize("action", ["save_scene", "apply_scene", "delete_scene"])
def test_name_is_needed(home, action):
    for args in [[], [" "], ["a", "b"]]:
        assert run_command(home["Gym"], action, *args)[0] == 1
    assert scenes.load_scenes("S1") == []


def test_damaged_file_is_reported(home):
    with open(scenes.SCENES_FILE, "w") as f:
        f.write("{")
    for args in [("save_scene", "x"), ("apply_scene", "x"), ("list_scenes",)]:
        code, _, error = run_command(home["Gym"], *args)
        assert code == 1
        assert "is damaged" in error


def test_damaged_scene_is_named(home):
    run(home["Gym"], "save_scene", "Good")
    with open(scenes.SCENES_FILE) as f:
        text = f.read()
    with open(scenes.SCENES_FILE, "w") as f:
        f.write(text.replace('"good": {', '"bad": {}, "good": {'))
    code, output, error = run_command(home["Gym"], "list_scenes")
    assert code == 0 and "Good" in output
    assert "Warning: scene 'bad'" in error
    code, listed, error = run_json(home["Gym"], "list_scenes")
    assert code == 0 and [s["name"] for s in listed] == ["Good"]
    assert "Warning: scene 'bad'" in error


def test_catalogue_flags():
    flags = {
        name: action_catalogue.lookup(name).destructive
        for name in ["save_scene", "apply_scene", "list_scenes", "delete_scene"]
    }
    assert flags == {
        "save_scene": "always",
        "apply_scene": "never",
        "list_scenes": "never",
        "delete_scene": "always",
    }


# With '_all_'


@pytest.fixture
def cli(monkeypatch, capsys, home):
    """Runs 'sonos' with two systems. Returns the exit code, stdout and stderr."""
    other = System("S2", "Attic", "Loft")
    everyone = list(home.speakers.values()) + list(other.speakers.values())
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)
    monkeypatch.setattr(sonos, "create_speaker_cache", lambda **kwargs: None)
    monkeypatch.setattr(sonos, "get_all_speakers", lambda use_scan=False: everyone)
    monkeypatch.setattr(json_output, "_command_line", False)

    def run_cli(*args):
        monkeypatch.setattr(sys, "argv", ["sonos", "--no-env"] + list(args))
        with pytest.raises(SystemExit) as e:
            sonos.main()
        output = capsys.readouterr()
        return e.value.code, output.out, output.err

    run_cli.other = other
    return run_cli


def test_all_saves_and_applies_once_for_each_system(cli, home, monkeypatch):
    stored = []
    store = scenes.store_scene
    monkeypatch.setattr(
        scenes, "store_scene", lambda h, s: (stored.append(h), store(h, s))
    )
    assert cli("_all_", "save_scene", "x") == (0, "Kitchen: OK\nAttic: OK\n", "")
    assert stored == ["S1", "S2"]
    home["Study"].join(home["Kitchen"])
    cli.other["Loft"].join(cli.other["Attic"])
    code, output, _ = cli("--json", "_all_", "apply_scene", "x")
    assert (code, len(output.splitlines())) == (0, 2)
    assert home.state() == ["Gym", "Kitchen", "Study"]
    assert cli.other.state() == ["Attic", "Loft"]


def test_all_with_a_scene_in_one_system(cli, home):
    run(home["Gym"], "save_scene", "x")
    home["Study"].join(home["Kitchen"])
    code, _, error = cli("_all_", "apply_scene", "x")
    assert code == 1
    assert "Scene 'x' not found" in error
    assert home.state() == ["Gym", "Kitchen", "Study"]


def test_all_uses_another_speaker_if_the_first_cannot_be_read(cli, home):
    home["Kitchen"].failing = {"household_id"}
    assert cli("_all_", "save_scene", "x")[:2] == (0, "Study: OK\nAttic: OK\n")


def test_all_reports_a_system_that_cannot_be_read(cli):
    for speaker in cli.other.speakers.values():
        speaker.failing = {"household_id"}
    code, output, error = cli("_all_", "save_scene", "x")
    assert code == 1
    assert "Kitchen: OK" in output
    assert error.count("Timed out") == 1


def test_all_reports_an_error_if_nothing_can_be_read(cli, home):
    for system in [home, cli.other]:
        for speaker in system.speakers.values():
            speaker.failing = {"household_id"}
    code, _, error = cli("_all_", "save_scene", "x")
    assert code > 0
    assert "Timed out" in error


def test_other_actions_still_run_on_every_speaker(cli):
    _, output, _ = cli("_all_", "volume")
    assert len(output.splitlines()) == 5
