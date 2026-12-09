"""
Generate soco_cli/action_catalogue.json from the README action list.

Usage: python scripts/gen_action_catalogue.py [--check] [--output PATH]
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
README = ROOT / "README.md"
DEFAULT_OUTPUT = ROOT / "soco_cli" / "action_catalogue.json"

sys.path.insert(0, str(HERE))
import action_catalogue_overrides as ov  # noqa: E402

START = "## Complete List of Available Actions"
END = "## Multiple Sequential Commands"
EXTRA_CATEGORY = "Sequencing"

# "- **`name ...`** (or **`alias`**): description"; the header runs up to the
# first "**:" or "):".
BULLET = re.compile(r"^-\s+\*\*`(.*?(?:\*\*|\)))\s*:\s*(.*)$")
BULLET_START = re.compile(r"^-\s+\*\*`")
BACKTICKED = re.compile(r"`([^`]+)`")


def parse_readme(text: str) -> List[dict]:
    """Return one dict per action bullet: name, aliases, category, usage, description."""
    start = text.index(START)
    end = text.index(END, start)
    category = None
    items = []  # type: List[dict]
    current = None
    for raw in text[start:end].splitlines():
        line = raw.strip()
        if raw.startswith("### "):
            category = raw[4:].strip()
            current = None
            continue
        if category is None:
            continue
        if BULLET_START.match(line):
            m = BULLET.match(line)
            if not m:
                raise ValueError("Unparseable action line: {}".format(line))
            header, description = m.groups()
            header = "`" + header
            tokens = [t.split()[0] for t in BACKTICKED.findall(header)]
            current = {
                "name": tokens[0],
                "aliases": tokens[1:],
                "category": category,
                "usage": BACKTICKED.search(header).group(1),
                "description": description.strip(),
            }
            items.append(current)
        elif line.startswith("- ") or not line:
            current = None
        elif current is not None and raw.startswith(" "):
            current["description"] += " " + line
        else:
            current = None
    return items


def _merge(items: List[dict]) -> List[dict]:
    """Merge bullets for the same action (e.g. get and set forms) into one entry."""
    merged = []  # type: List[dict]
    by_name = {}
    for item in items:
        names = [item["name"]] + item["aliases"]
        target = next((by_name[n] for n in names if n in by_name), None)
        if target is None:
            target = {
                "name": item["name"],
                "aliases": [],
                "category": item["category"],
                "parts": [],
            }
            merged.append(target)
        for n in names:
            if n != target["name"] and n not in target["aliases"]:
                target["aliases"].append(n)
            by_name[n] = target
        target["parts"].append((item["usage"], item["description"]))
    for entry in merged:
        parts = entry.pop("parts")
        if len(parts) == 1:
            entry["description"] = parts[0][1]
        else:
            entry["description"] = " ".join("`{}`: {}".format(u, d) for u, d in parts)
    return merged


def _flag(entries: List[dict], names: List[str], key: str, value, what: str) -> None:
    for name in names:
        matches = [e for e in entries if name == e["name"] or name in e["aliases"]]
        if not matches:
            raise SystemExit(
                "{} lists '{}', which is not an action in the catalogue".format(
                    what, name
                )
            )
        for e in matches:
            e[key] = value


def build_catalogue(readme_text: str) -> dict:
    entries = _merge(parse_readme(readme_text))
    categories = []
    for e in entries:
        if e["category"] not in categories:
            categories.append(e["category"])
    known = {n for e in entries for n in [e["name"]] + e["aliases"]}
    for name, aliases, description in ov.EXTRA_ENTRIES:
        if name in known:
            continue
        entries.append({
            "name": name,
            "aliases": aliases,
            "category": EXTRA_CATEGORY,
            "description": description,
        })
        known.update([name] + aliases)
    if any(e["category"] == EXTRA_CATEGORY for e in entries):
        categories.append(EXTRA_CATEGORY)
    for e in entries:
        e.update(destructive="never", blocking=False, sequence_only=False)
    _flag(entries, ov.DESTRUCTIVE_ALWAYS, "destructive", "always", "DESTRUCTIVE_ALWAYS")
    _flag(
        entries,
        ov.DESTRUCTIVE_WITH_ARGS,
        "destructive",
        "with_args",
        "DESTRUCTIVE_WITH_ARGS",
    )
    _flag(entries, ov.BLOCKING, "blocking", True, "BLOCKING")
    _flag(entries, ov.SEQUENCE_ONLY, "sequence_only", True, "SEQUENCE_ONLY")
    return {"format": 1, "categories": categories, "actions": entries}


def render(catalogue: dict) -> str:
    return json.dumps(catalogue, indent=2, sort_keys=True) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the SoCo-CLI action catalogue from the README."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the committed JSON is out of date",
    )
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="output path")
    args = parser.parse_args(argv)

    new = render(build_catalogue(README.read_text(encoding="utf-8")))
    out = Path(args.output)
    if args.check:
        old = out.read_text(encoding="utf-8") if out.exists() else ""
        if old == new:
            return 0
        diff = list(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                "committed",
                "generated",
                lineterm="",
            )
        )
        print(
            "{} is out of date; run 'make catalogue'. {} diff lines:".format(
                out, len(diff)
            )
        )
        print("\n".join(diff[:40]))
        return 1
    out.write_text(new, encoding="utf-8")
    print("Wrote {}".format(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
