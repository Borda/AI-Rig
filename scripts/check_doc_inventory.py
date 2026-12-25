#!/usr/bin/env python3
"""Fail when the root README, site home or llms.txt disagree with the packages and skills the repository ships.

These three files restate the package list by hand, and they drifted within a week of the last manual fix: a package
missing from one file, a skill count out of date, a skill missing from a roster. The facts are derived from files that
cannot drift: the two marketplaces and the OpenCode ``package.json`` give the packages, and the skill directories each
plugin manifest selects, or the npm package ships, give the skills. Three things are checked:

* every package is linked from ``README.md`` (its plugin README), ``docs/index.md`` (its site page) and
  ``docs/llms.txt`` (its published URL);
* the sentence "N packages serve three runtimes: A marketplace plugins for Claude Code, B for Codex, and C npm plugin"
  in ``README.md`` and ``docs/index.md`` states the derived counts;
* the skill roster row of each package in those two files names every skill the package ships, so a new skill that is
  missing from a roster is reported.

Usage: ``check_doc_inventory.py [--root DIR]``. Prints one ``path: message`` per finding and exits 1 when there is any.
Dated figures, per-package skill counts and prose claims are out of scope on purpose: a check only guards what it can
derive from shipped files.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

#: Word form of a count, as the prose spells it.
_NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}
#: Roster row label of each package, as the first table cell spells it once emoji and punctuation are removed.
ROSTER_LABELS = {
    "cc_foundry": "foundry",
    "cc_oss": "oss",
    "cc_develop": "develop",
    "cc_research": "research",
    "codemap-py": "codemap-py",
    "bridge_cc-codex": "bridge_cc-codex",
    "colab-session": "colab-session",
    "codex-rig": "codex rig",
    "opencode-rig": "opencode rig",
    "jobs-runner": "jobs-runner",
}
#: Skill directory of an npm package, which has no Claude or Codex manifest to name one.
_NPM_SKILLS = Path("src", "resources", "skills")
_SENTENCE = re.compile(
    r"(?P<total>\w+) packages serve three runtimes: (?P<claude>\w+) marketplace plugins for Claude Code, "
    r"(?P<codex>\w+) for Codex, and (?P<npm>\w+) npm plugin"
)
_SKILL_ROW_FILES = ("README.md", "docs/index.md")


def _word(count: int) -> str:
    """Return the English word for a small count, or its digits."""
    return _NUMBER_WORDS.get(count, str(count))


def _marketplace_dirs(path: Path, *, codex: bool) -> set[str]:
    """Return the plugin directory names a marketplace file lists."""
    entries = json.loads(path.read_text(encoding="utf-8"))["plugins"]
    sources = [entry["source"]["path"] if codex else entry["source"] for entry in entries]
    return {Path(source).name for source in sources}


def packages(root: Path) -> tuple[set[str], set[str], set[str]]:
    """Return the plugin directories of the Claude marketplace, the Codex marketplace and the npm packages."""
    claude = _marketplace_dirs(root / ".claude-plugin" / "marketplace.json", codex=False)
    codex = _marketplace_dirs(root / ".agents" / "plugins" / "marketplace.json", codex=True)
    npm = {path.parent.name for path in (root / "plugins").glob("*/package.json")}
    return claude, codex, npm


def skill_names(root: Path, directory: str) -> set[str]:
    """Return the skill names a package ships, from its npm skill directory and the ones its manifests select."""
    plugin = root / "plugins" / directory
    names = {path.parent.name for path in (plugin / _NPM_SKILLS).glob("*/SKILL.md")}
    for host in (".claude-plugin", ".codex-plugin"):
        manifest = plugin / host / "plugin.json"
        if not manifest.is_file():
            continue
        selected = json.loads(manifest.read_text(encoding="utf-8")).get("skills", "./skills/")
        if isinstance(selected, str):
            names |= {path.parent.name for path in (plugin / selected).glob("*/SKILL.md")}
    return names


def link_findings(root: Path, directories: set[str]) -> list[str]:
    """Report every package missing from the README, the site home or llms.txt."""
    readme = (root / "README.md").read_text(encoding="utf-8")
    home = (root / "docs" / "index.md").read_text(encoding="utf-8")
    llms = (root / "docs" / "llms.txt").read_text(encoding="utf-8")
    findings = []
    for directory in sorted(directories):
        expected = (
            ("README.md", readme, f"plugins/{directory}/README.md"),
            ("docs/index.md", home, f"({directory}.md)"),
            ("docs/llms.txt", llms, f"/AI-Rig/{directory}/"),
        )
        findings.extend(
            f"{name}: no link to package {directory} (`{needle}`)"
            for name, text, needle in expected
            if needle not in text
        )
    return findings


def count_findings(root: Path, claude: set[str], codex: set[str], npm: set[str]) -> list[str]:
    """Report a package-count sentence that disagrees with the marketplaces."""
    expected = {
        "total": _word(len(claude | codex | npm)),
        "claude": _word(len(claude)),
        "codex": _word(len(codex)),
        "npm": _word(len(npm)),
    }
    findings = []
    for name in _SKILL_ROW_FILES:
        match = _SENTENCE.search((root / name).read_text(encoding="utf-8"))
        if match is None:
            findings.append(f"{name}: missing the 'N packages serve three runtimes' sentence")
            continue
        findings.extend(
            f"{name}: states {match[key]!r} for {key}, the marketplaces give {value!r}"
            for key, value in expected.items()
            if match[key].lower() != value
        )
    return findings


def _roster_rows(text: str) -> dict[str, str]:
    """Return table rows keyed by their first cell reduced to lowercase words, emoji and backticks removed."""
    rows = {}
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        first, _, rest = line[1:].partition("|")
        key = re.sub(r"[^\w\- ]", "", first).strip().lower()
        rows.setdefault(key, rest)
    return rows


def roster_findings(root: Path, directories: set[str]) -> list[str]:
    """Report every shipped skill missing from the roster row of its package."""
    findings = []
    for name in _SKILL_ROW_FILES:
        rows = _roster_rows((root / name).read_text(encoding="utf-8"))
        for directory, label in ROSTER_LABELS.items():
            if directory not in directories:
                continue
            skills = skill_names(root, directory)
            row = rows.get(label)
            if row is None:
                findings.append(f"{name}: no skill roster row for package {directory}")
                continue
            missing = sorted(skill for skill in skills if not re.search(rf"(?<![\w-]){re.escape(skill)}(?![\w-])", row))
            findings.extend(f"{name}: roster of {directory} omits skill `{skill}`" for skill in missing)
    return findings


def main(arguments: list[str]) -> int:
    """Print every finding and return 1 when there is any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("."))
    options = parser.parse_args(arguments)
    root = options.root
    claude, codex, npm = packages(root)
    findings = [
        *link_findings(root, claude | codex | npm),
        *count_findings(root, claude, codex, npm),
        *roster_findings(root, claude | codex | npm),
    ]
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
