"""
Access to the packaged catalogue of SoCo-CLI actions.

The catalogue (action_catalogue.json) is generated from the README by
scripts/gen_action_catalogue.py.
"""

import json
import os
from collections import namedtuple

# Dict is used only in a type comment, which flake8 does not see
from typing import Dict, List, Optional, Set  # noqa: F401

ActionEntry = namedtuple(
    "ActionEntry",
    "name aliases category description destructive blocking sequence_only",
)

_CATALOGUE_FILE = os.path.join(os.path.dirname(__file__), "action_catalogue.json")
_data = None  # type: Optional[dict]
_entries = []  # type: List[ActionEntry]
_by_name = {}  # type: Dict[str, ActionEntry]


def _load() -> None:
    global _data, _entries, _by_name
    if _data is not None:
        return
    with open(_CATALOGUE_FILE, encoding="utf-8") as f:
        data = json.load(f)
    entries = [
        ActionEntry(
            name=a["name"],
            aliases=list(a["aliases"]),
            category=a["category"],
            description=a["description"],
            destructive=a["destructive"],
            blocking=a["blocking"],
            sequence_only=a["sequence_only"],
        )
        for a in data["actions"]
    ]
    by_name = {}
    for entry in entries:
        for name in [entry.name] + entry.aliases:
            by_name[name.lower()] = entry
    _entries, _by_name, _data = entries, by_name, data


def lookup(name: str) -> Optional[ActionEntry]:
    """Find an entry by canonical name or any alias (case-insensitive)."""
    _load()
    return _by_name.get(name.lower())


def entries(category: Optional[str] = None) -> List[ActionEntry]:
    """Canonical entries in README order, optionally for one category."""
    _load()
    return [e for e in _entries if category is None or e.category == category]


def categories() -> List[str]:
    _load()
    return list(_data["categories"])  # type: ignore


def all_names() -> Set[str]:
    """Every canonical name and alias."""
    _load()
    return {n for e in _entries for n in [e.name] + e.aliases}
