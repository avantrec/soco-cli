import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.action_catalogue_overrides import COMMAND_LINE_ONLY  # noqa: E402
from soco_cli import action_catalogue as ac  # noqa: E402
from soco_cli.action_processor import actions  # noqa: E402


def test_every_action_is_catalogued():
    missing = sorted(set(actions) - ac.all_names())
    assert missing == []


def test_every_catalogued_name_is_real():
    unknown = sorted(ac.all_names() - set(actions) - COMMAND_LINE_ONLY)
    assert unknown == []


def test_alias_lookup_shares_flags():
    assert ac.lookup("cq").name == ac.lookup("clear_queue").name
    assert ac.lookup("CQ").destructive == "always"
    assert ac.lookup("remove_favorite").destructive == "always"
    assert ac.lookup("status_light").destructive == "with_args"
    assert ac.lookup("volume").destructive == "never"
    assert ac.lookup("wsf").blocking is True
    assert ac.lookup("tf").sequence_only is True
    assert ac.lookup("no_such_action") is None


def test_every_entry_has_description_and_category():
    for e in ac.entries():
        assert e.description.strip() and e.category in ac.categories()


def test_entries_filter_by_category():
    cat = ac.categories()[0]
    assert ac.entries(cat) and all(e.category == cat for e in ac.entries(cat))


def test_committed_catalogue_is_fresh():
    from scripts.gen_action_catalogue import main

    assert main(["--check"]) == 0
