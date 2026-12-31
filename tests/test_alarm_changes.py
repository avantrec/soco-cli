"""Tests of alarm changes, using SoCo's own alarm classes and a fake Sonos system."""

import copy
import json

import pytest
from soco.exceptions import SoCoUPnPException

from soco_cli import alarms, api, utils

NO_CHANGES = "_,_,_,_,_,_,_,_"


class FakeAlarmClock:
    """
    Keeps a speaker's list of the alarms. As on a real system, the other
    speakers don't see a change immediately, and a change that's made through
    a speaker that hasn't seen the previous one replaces it.
    """

    def __init__(self):
        self.version = 1
        self.fails = False
        self.others = []
        self.received = None
        self.delay = 0
        self.never_updates = False
        self.alarms = {}
        self.add("1", "U1", "07:00:00", 10)

    def changed(self):
        self.version += 1
        self.received = None
        for other in self.others:
            if not other.never_updates:
                other.received = (self.version, copy.deepcopy(self.alarms))
                other.delay = 3

    def receive(self):
        if self.received:
            self.delay -= 1
            if self.delay <= 0:
                self.version, self.alarms = self.received
                self.received = None

    def add(self, alarm_id, uid, start, volume, enabled="1"):
        self.alarms[alarm_id] = {
            "ID": alarm_id,
            "StartTime": start,
            "Duration": "01:00:00",
            "Recurrence": "DAILY",
            "Enabled": enabled,
            "RoomUUID": uid,
            "ProgramURI": "x-rincon-buzzer:0",
            "ProgramMetaData": "",
            "PlayMode": "NORMAL",
            "Volume": str(volume),
            "IncludeLinkedZones": "0",
        }

    def ListAlarms(self, *args, **kwargs):
        self.receive()
        elements = [
            "<Alarm {}/>".format(" ".join('{}="{}"'.format(*i) for i in a.items()))
            for a in self.alarms.values()
        ]
        return {
            "CurrentAlarmListVersion": "U1:{}".format(self.version),
            "CurrentAlarmList": "<Alarms>{}</Alarms>".format("".join(elements)),
        }

    def _save(self, alarm_id, args):
        if self.fails:
            raise SoCoUPnPException("UPnP Error 801", "801", "")
        new = dict(args)
        self.add(
            alarm_id,
            new["RoomUUID"],
            new["StartLocalTime"],
            new["Volume"],
            new["Enabled"],
        )

    def UpdateAlarm(self, args):
        self._save(dict(args)["ID"], args)
        self.changed()

    def CreateAlarm(self, args):
        alarm_id = str(self.version + 1)
        self._save(alarm_id, args)
        self.changed()
        return {"AssignedID": alarm_id}

    def DestroyAlarm(self, args):
        del self.alarms[dict(args)["ID"]]
        self.changed()


class FakeSpeaker:
    is_coordinator = True

    def __init__(self, uid, name, clock, household):
        self.uid = uid
        self.player_name = name
        self.alarmClock = clock
        self.household_id = household


class System:
    count = 0

    def __init__(self):
        System.count += 1
        household = "alarm_changes_{}".format(System.count)
        self.clock = FakeAlarmClock()
        self.study_clock = FakeAlarmClock()
        self.clock.others = [self.study_clock]
        self.study_clock.others = [self.clock]
        self.gym = FakeSpeaker("U1", "Gym", self.clock, household)
        self.study = FakeSpeaker("U2", "Study", self.study_clock, household)
        self.gym.all_zones = self.study.all_zones = {self.gym, self.study}

    def add_alarms(self):
        """Gym has alarms 1 and 3, and Study has 2 and 4"""
        for clock in (self.clock, self.study_clock):
            clock.add("2", "U2", "07:00:00", 10)
            clock.add("3", "U1", "08:00:00", 10)
            clock.add("4", "U2", "08:00:00", 10)
            clock.version = 4

    def saved(self):
        # Let every speaker receive the latest change
        for _ in range(5):
            self.clock.receive()
            self.study_clock.receive()
        assert self.clock.alarms == self.study_clock.alarms
        return {
            i: (a["RoomUUID"], a["StartTime"], a["Volume"])
            for i, a in self.clock.alarms.items()
        }

    def listed(self):
        code, output, _ = api.run_command(self.gym, "alarms", json_output=True)
        assert code == 0
        result = json.loads(output)["result"]
        return [(a["id"], a["speaker"], a["start_time"], a["volume"]) for a in result]


@pytest.fixture
def system(monkeypatch):
    monkeypatch.setattr(api, "SoCo", FakeSpeaker)
    monkeypatch.setattr(utils, "API", True)
    monkeypatch.setattr(alarms, "ALARM_POLL_INTERVAL", 0, raising=False)
    system = System()
    # So that SoCo remembers the alarms, as in the shell and the HTTP API
    assert system.listed() == [("1", "Gym", "07:00", 10)]
    return system


def test_a_change_that_cannot_be_saved_is_forgotten(system):
    system.clock.fails = True
    code, _, error = api.run_command(
        system.gym, "modify_alarm", "1", "_,_,_,_,_,_,50,_"
    )
    assert code == 1 and "Failed to modify alarm 1" in error
    assert system.listed() == [("1", "Gym", "07:00", 10)]
    system.clock.fails = False
    assert api.run_command(system.gym, "modify_alarm", "1", "08:00,_,_,_,_,_,_,_") == (
        0,
        "",
        "",
    )
    assert system.saved() == {"1": ("U1", "08:00:00", "10")}


def test_an_invalid_change_is_forgotten(system):
    code, _, error = api.run_command(
        system.gym, "modify_alarm", "1", "09:00,_,_,_,_,_,500,_"
    )
    assert code == 1 and "between 0 and 100" in error
    assert api.run_command(system.gym, "modify_alarm", "1", "_,_,_,_,_,_,20,_")[0] == 0
    assert system.saved() == {"1": ("U1", "07:00:00", "20")}


def test_a_saved_change_is_listed(system):
    assert api.run_command(system.gym, "modify_alarm", "1", "_,_,_,_,_,_,20,_")[0] == 0
    assert system.listed() == [("1", "Gym", "07:00", 20)]


def test_copying_an_alarm_keeps_the_original(system):
    result = api.run_command(system.study, "copy_alarm", "1")
    assert result == (0, "Alarm ID '2' created", "")
    expected = [("1", "Gym", "07:00", 10), ("2", "Study", "07:00", 10)]
    assert system.listed() == expected
    assert system.saved() == {
        "1": ("U1", "07:00:00", "10"),
        "2": ("U2", "07:00:00", "10"),
    }


def test_a_failed_move_is_forgotten(system):
    system.study_clock.fails = True
    assert api.run_command(system.study, "move_alarm", "1")[0] == 1
    assert system.listed() == [("1", "Gym", "07:00", 10)]


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "args",
    [
        ["remove_alarm", "9"],
        ["enable_alarm", "9"],
        ["disable_alarm", "9"],
        ["modify_alarm", "9", NO_CHANGES],
    ],
)
def test_unknown_alarm_is_an_error(system, args, json_output):
    code, output, error = api.run_command(system.gym, *args, json_output=json_output)
    assert (code, output) == (1, "")
    assert "9" in error and "not found" in error


def test_known_alarms_are_changed_when_others_are_unknown(system):
    spec = "_,_,_,_,_,_,20,_"
    assert api.run_command(system.gym, "modify_alarm", "9,1", spec)[0] == 1
    assert system.saved()["1"][2] == "20"
    assert api.run_command(system.gym, "disable_alarm", "9,1")[0] == 1
    assert system.clock.alarms["1"]["Enabled"] == "0"
    assert api.run_command(system.gym, "remove_alarm", "9,1")[0] == 1
    assert system.saved() == {}


def test_alarm_that_cannot_be_disabled(system):
    system.clock.fails = True
    code, _, error = api.run_command(system.gym, "disable_alarm", "1")
    assert code == 1 and "Failed to change state of alarm 1" in error


ROOMS = {"1": "U1", "2": "U2", "3": "U1", "4": "U2"}


@pytest.mark.parametrize("alarm_ids", ["1,2,3,4", "all"])
def test_removing_alarms_in_different_rooms(system, alarm_ids):
    system.add_alarms()
    result = api.run_command(system.gym, "remove_alarm", alarm_ids)
    assert result == (0, "", "")
    assert system.saved() == {}


@pytest.mark.parametrize("alarm_ids", ["1,2,3,4", "all"])
def test_changing_alarms_in_different_rooms(system, alarm_ids):
    system.add_alarms()
    spec = "_,_,_,_,_,_,20,_"
    result = api.run_command(system.study, "modify_alarm", alarm_ids, spec)
    assert result == (0, "", "")
    assert (
        {i: (a[0], a[2]) for i, a in system.saved().items()}
        == {i: (uid, "20") for i, uid in ROOMS.items()}
    )
    assert api.run_command(system.gym, "disable_alarm", alarm_ids) == (0, "", "")
    system.saved()
    assert {a["Enabled"] for a in system.clock.alarms.values()} == {"0"}


def test_the_next_command_can_use_another_speaker(system):
    spec = "{},01:00,DAILY,off,chime,NORMAL,5,off"
    for speaker, start in [
        (system.study, "09:00"),
        (system.gym, "10:00"),
        (system.study, "11:00"),
    ]:
        result = api.run_command(speaker, "add_alarm", spec.format(start))
        assert result == (0, "", "")
    assert api.run_command(system.gym, "copy_alarm", "2")[0] == 0
    assert api.run_command(system.study, "remove_alarm", "1")[0] == 0
    assert sorted(system.saved()) == ["2", "3", "4", "5"]


@pytest.mark.parametrize("action", ["copy_alarm", "move_alarm"])
def test_the_original_speaker_sees_the_change(system, action):
    assert api.run_command(system.study, action, "1")[0] == 0
    # Without reading Gym's alarms again, in case a different program is next
    assert "U2" in {a["RoomUUID"] for a in system.clock.alarms.values()}


def test_a_speaker_that_does_not_see_the_change(system, monkeypatch):
    monkeypatch.setattr(alarms, "ALARM_SYNC_TIMEOUT", 0.05, raising=False)
    system.add_alarms()
    system.study_clock.never_updates = True
    code, _, error = api.run_command(system.gym, "remove_alarm", "1,2")
    assert code == 1 and "'Study' hasn't received" in error
    # It stops, instead of making a change that would undo the first
    assert sorted(system.clock.alarms) == ["2", "3", "4"]
    # A speaker isn't refused for ever, e.g., if it's now in another system
    assert api.run_command(system.study, "alarms")[0] == 1
    assert api.run_command(system.study, "alarms")[0] == 0
