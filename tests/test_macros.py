import shlex

import pytest

from soco_cli.macros import load_macros, substitute_variables


def test_substitute_variables_quotes_spaces_and_logs_to_callable():
    lines = []
    out = substitute_variables("%1 volume %2", ("Living Room", "30"), log=lines.append)
    assert out == '"Living Room" volume 30'
    assert any("Parameter variables used" in line for line in lines)


def test_load_macros_missing_file_returns_false_and_keeps_generic(tmp_path):
    macros = {}
    assert load_macros(macros, str(tmp_path / "nope.txt"), log=lambda s: None) is False
    assert macros["__"] == "%1 %2 %3 %4 %5 %6 %7 %8 %9 %10 %11 %12"


def test_load_macros_parses_file(tmp_path):
    f = tmp_path / "m.txt"
    f.write_text("# c\n\nv = Kitchen volume %1\nbad line\n")
    macros = {}
    assert load_macros(macros, str(f), log=lambda s: None) is True
    assert macros["v"] == "Kitchen volume %1"


def test_http_api_reexports_shared_names():
    from soco_cli import async_ops, http_api, macros

    assert http_api.ActiveAsyncOps is async_ops.ActiveAsyncOps
    assert http_api._substitute_variables(
        "a %1", ("b",)
    ) == macros.substitute_variables("a %1", ("b",))


# substitute_speaker_ips


def _fake_lookup(devices):
    """A get_speaker stand-in: exact-or-partial name lookups against 'devices'."""
    calls = []

    def get_speaker(name, use_local_speaker_list=False):
        calls.append((name, use_local_speaker_list))
        for d in devices:
            if name.lower() in d.player_name.lower():
                return d, ""
        return None, "not found"

    return get_speaker, calls


def _device(name, ip, port=1400):
    from types import SimpleNamespace

    return SimpleNamespace(player_name=name, ip_address=ip, port=port)


def test_substitute_speaker_ips_replaces_exact_names_and_logs():
    from soco_cli.macros import substitute_speaker_ips

    get_speaker, calls = _fake_lookup([_device("Living Room", "192.168.0.10")])
    lines = []
    out = substitute_speaker_ips(
        '"Living Room" volume 30', log=lines.append, get_speaker=get_speaker
    )
    assert out == "192.168.0.10 volume 30"
    assert any("Substituting speaker name 'Living Room'" in line for line in lines)


def test_substitute_speaker_ips_keeps_partial_matches_and_unknowns_quoted():
    from soco_cli.macros import substitute_speaker_ips

    # 'Living' only partially matches 'Living Room', so it isn't substituted
    get_speaker, _ = _fake_lookup([_device("Living Room", "192.168.0.10")])
    out = substitute_speaker_ips(
        'Living play_fav "Radio 4"', log=lambda s: None, get_speaker=get_speaker
    )
    assert out == 'Living play_fav "Radio 4"'


def test_substitute_speaker_ips_keeps_non_default_port():
    from soco_cli.macros import substitute_speaker_ips

    get_speaker, _ = _fake_lookup([_device("Amp", "192.168.0.20", port=1500)])
    out = substitute_speaker_ips(
        "Amp pause", log=lambda s: None, get_speaker=get_speaker
    )
    assert out == "192.168.0.20:1500 pause"


def test_substitute_speaker_ips_lookup_errors_leave_element_unchanged():
    from soco_cli.macros import substitute_speaker_ips

    def get_speaker(name, use_local_speaker_list=False):
        raise OSError("network down")

    out = substitute_speaker_ips(
        "Kitchen pause", log=lambda s: None, get_speaker=get_speaker
    )
    assert out == "Kitchen pause"


def test_substitute_speaker_ips_passes_use_local_and_defaults_to_api(monkeypatch):
    from soco_cli import api
    from soco_cli.macros import substitute_speaker_ips

    get_speaker, calls = _fake_lookup([])
    monkeypatch.setattr(api, "get_soco_object", get_speaker)
    substitute_speaker_ips("Kitchen pause", use_local=True, log=lambda s: None)
    assert calls == [("Kitchen", True)]


@pytest.mark.parametrize(
    "line, expected",
    [
        # A favourite with the same name as a room isn't a speaker
        ("Study play_fav Kitchen", "10.0.0.1 play_fav Kitchen"),
        ("Study pause : Kitchen play", "10.0.0.1 pause : 10.0.0.2 play"),
        ("Study group Kitchen", "10.0.0.1 group 10.0.0.2"),
        ("Study if_playing g Kitchen", "10.0.0.1 if_playing g 10.0.0.2"),
        ("Gym multi_group Study Kitchen", "Gym multi_group 10.0.0.1 10.0.0.2"),
        ("Study line_in Kitchen", "10.0.0.1 line_in 10.0.0.2"),
    ],
)
def test_only_speakers_are_replaced_by_ip_addresses(line, expected):
    from soco_cli.macros import substitute_speaker_ips

    get_speaker, _ = _fake_lookup([
        _device("Study", "10.0.0.1"),
        _device("Kitchen", "10.0.0.2"),
    ])
    out = substitute_speaker_ips(line, log=lambda s: None, get_speaker=get_speaker)
    assert out == expected


@pytest.mark.parametrize(
    "value", ["Don't", "Don't Stop", '7" Mix', '7"', "a\\b", "$HOME", "R&B", "#1"]
)
def test_special_characters_in_macros(value):
    from soco_cli.macros import substitute_speaker_ips

    def no_log(text):
        pass

    line = substitute_variables("Study play_fav %1", (value,), log=no_log)
    assert shlex.split(line) == ["Study", "play_fav", value]
    get_speaker, _ = _fake_lookup([])
    line = substitute_speaker_ips(line, log=no_log, get_speaker=get_speaker)
    assert shlex.split(line) == ["Study", "play_fav", value]
