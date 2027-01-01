"""
Tests for the alias files: the saved aliases, and the files used by the
'--save-aliases', '--load-aliases' and '--overwrite-aliases' options.
"""

import pickle

import pytest

from soco_cli import aliases, sonos, utils
from soco_cli.aliases import AliasManager

SAVED = {"m": "mute on"}


@pytest.fixture(autouse=True)
def alias_file(tmp_path, monkeypatch):
    """Use temporary saved aliases, instead of the real ones"""
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(aliases, "CONFIG_DIR", str(directory))
    monkeypatch.setattr(aliases, "ALIAS_FILE", str(directory / "aliases.pickle"))
    path = directory / "aliases.pickle"
    path.write_bytes(pickle.dumps(SAVED))
    return path


@pytest.fixture
def run(monkeypatch, capsys):
    """Run 'sonos' with the supplied options"""
    monkeypatch.setattr(sonos, "configure_logging", lambda level: None)
    monkeypatch.setattr(sonos, "signal", lambda *args: None)

    def _run(*options):
        # Prevents error_report() from using os._exit()
        monkeypatch.setattr(utils, "API", True)
        monkeypatch.setattr("sys.argv", ["sonos"] + [str(o) for o in options])
        with pytest.raises(SystemExit) as exit_info:
            sonos.main()
        captured = capsys.readouterr()
        return exit_info.value.code, captured.out, captured.err

    return _run


def saved(alias_file):
    return pickle.loads(alias_file.read_bytes())


# The command line options


def test_save(run, tmp_path):
    code, out, err = run("--save-aliases", tmp_path / "a.txt")
    assert (code, err) == (0, "") and "Saved" in out
    assert "m = mute on\n" in (tmp_path / "a.txt").read_text()


def test_save_without_aliases_keeps_the_file(run, tmp_path, alias_file):
    alias_file.unlink()
    (tmp_path / "a.txt").write_text("precious = play\n")
    code, out, err = run("--save-aliases", tmp_path / "a.txt")
    assert (code, out) == (1, "") and "no aliases to save" in err
    assert (tmp_path / "a.txt").read_text() == "precious = play\n"


def test_save_fails(run, tmp_path):
    code, out, err = run("--save-aliases", tmp_path / "missing" / "a.txt")
    assert (code, out) == (1, "")
    assert "Failed to save" in err and "No such file" in err


def test_load_merges(run, tmp_path, alias_file):
    (tmp_path / "a.txt").write_text("v = volume 10\n")
    assert run("--load-aliases", tmp_path / "a.txt")[0] == 0
    assert saved(alias_file) == {"m": "mute on", "v": "volume 10"}


def test_overwrite_replaces(run, tmp_path, alias_file):
    (tmp_path / "a.txt").write_text("v = volume 10\n")
    assert run("--overwrite-aliases", tmp_path / "a.txt")[0] == 0
    assert saved(alias_file) == {"v": "volume 10"}


@pytest.mark.parametrize("option", ["--load-aliases", "--overwrite-aliases"])
def test_load_of_a_missing_file(run, tmp_path, alias_file, option):
    code, out, err = run(option, tmp_path / "missing.txt")
    assert (code, out) == (1, "")
    assert "Failed to load" in err and "No such file" in err
    assert saved(alias_file) == SAVED


@pytest.mark.parametrize("option", ["--load-aliases", "--overwrite-aliases"])
@pytest.mark.parametrize("content", ["", "# Nothing\n\n", "not an alias\n"])
def test_load_of_a_file_without_aliases(run, tmp_path, alias_file, option, content):
    (tmp_path / "a.txt").write_text(content)
    code, _, err = run(option, tmp_path / "a.txt")
    assert code == 1 and "no aliases found" in err
    assert saved(alias_file) == SAVED


# The contents of the files


def test_names_with_any_characters(tmp_path):
    manager = AliasManager()
    manager.create_alias("caf\u00e9", 'pf "\u65e5\u672c"')
    assert manager.save_aliases_to_file(str(tmp_path / "a.txt"))
    assert "caf\u00e9" in (tmp_path / "a.txt").read_bytes().decode("utf-8")
    loaded = AliasManager()
    assert loaded.load_aliases_from_file(str(tmp_path / "a.txt"))
    assert loaded.action("caf\u00e9") == 'pf "\u65e5\u672c"'


@pytest.mark.parametrize(
    "content",
    [
        b"\xef\xbb\xbfv = pf Bj\xc3\xb6rk\r\n",  # With a byte order mark
        b"v = pf Bj\xf6rk\r\n",  # An older Windows encoding
    ],
)
def test_files_written_on_windows(tmp_path, content):
    (tmp_path / "a.txt").write_bytes(content)
    manager = AliasManager()
    assert manager.load_aliases_from_file(str(tmp_path / "a.txt"))
    assert manager.alias_names() == ["v"]
    assert manager.action("v") == "pf Bj\u00f6rk"


def test_indented_comments_and_lines_of_spaces_are_ignored(tmp_path, capsys):
    (tmp_path / "a.txt").write_text("  # x = y\n   \nv = vol\n")
    manager = AliasManager()
    assert manager.load_aliases_from_file(str(tmp_path / "a.txt"))
    assert manager.alias_names() == ["v"]
    assert capsys.readouterr().out == ""


def test_alias_without_a_name_is_malformed(tmp_path, capsys):
    (tmp_path / "a.txt").write_text(" = volume 10\nv = vol\n")
    manager = AliasManager()
    assert manager.load_aliases_from_file(str(tmp_path / "a.txt"))
    assert manager.alias_names() == ["v"]
    assert "Malformed" in capsys.readouterr().out


# The saved aliases


def test_failure_to_save_keeps_the_saved_aliases(alias_file):
    manager = AliasManager()
    manager._aliases = {"bad": lambda: None}  # Can't be pickled
    with pytest.raises(Exception):
        manager.save_aliases()
    assert saved(alias_file) == SAVED
    assert [f.name for f in alias_file.parent.iterdir()] == ["aliases.pickle"]


def test_saving_keeps_a_symbolic_link(alias_file, tmp_path):
    target = tmp_path / "target.pickle"
    alias_file.rename(target)
    try:
        alias_file.symlink_to(target)
    except OSError:
        pytest.skip("Symbolic links aren't available")
    manager = AliasManager()
    manager.create_alias("v", "vol")
    manager.save_aliases()
    assert alias_file.is_symlink() and saved(target) == {"v": "vol"}


@pytest.mark.parametrize("content", [b"rubbish", pickle.dumps(["a list"])])
def test_unreadable_saved_aliases_are_reported_and_kept(alias_file, capsys, content):
    alias_file.write_bytes(content)
    manager = AliasManager()
    manager.load_aliases()
    assert manager.alias_names() == []
    backup = alias_file.parent / "aliases.pickle.unreadable"
    assert str(backup) in capsys.readouterr().err
    assert backup.read_bytes() == content


def test_no_saved_aliases_is_not_reported(alias_file, capsys):
    alias_file.unlink()
    AliasManager().load_aliases()
    assert capsys.readouterr().err == ""
