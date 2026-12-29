"""Job script templates, and a check that names what a script leaves out.

The check advises and never blocks.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ._path_executable import find_on_path, program_command, run_bounded
from .model import JobsError

FOLDER = Path(__file__).resolve().parents[2] / "templates"
#: Template name to what it is for.
TEMPLATES = {
    "single": "one setup, one command",
    "multi": "one setup, several experiments on one machine",
    "fetch-public": "code cloned from a public repository at a fixed commit",
}
#: What every job script needs, with the pattern that shows it is there.
_NEEDED = (
    ("a GPU check before the setup: run `nvidia-smi`", re.compile(r"\bnvidia-smi\b")),
    ("a result folder: `mkdir -p` it and bring it back with --fetch", re.compile(r"\bmkdir -p\b")),
    ("one status line per experiment: print its name and exit status", re.compile(r"exit(?: status)?[=:]", re.I)),
)
#: A program the default Modal image lacks, and what installs it.
_ABSENT = {"git": "git", "free": "procps", "uv": "uv", "curl": "curl", "wget": "wget", "gcc": "build-essential"}
#: One install step, with the packages it names: what stands before ``install`` is the program that installs.
_INSTALLS = re.compile(r"\b(?:apt-get|apt|pip3?|conda)\b[^;&|\n]*?\binstall\b(?P<what>[^;&|\n]*)")


def template(name: str) -> str:
    """Return the text of one template.

    Raises:
        JobsError: There is no template of that name.
    """
    if name not in TEMPLATES:
        raise JobsError(f"no such template; choose one of {', '.join(TEMPLATES)}")
    return (FOLDER / f"{name}.sh").read_text(encoding="utf-8")


def _strict(code: str) -> bool:
    """Say whether a script turns on all three parts of strict mode, in one ``set`` or in several.

    Examples:
        >>> _strict("set -euo pipefail"), _strict("set -e; set -u && set -o pipefail"), _strict("set -eu pipefail")
        (True, True, False)
    """
    on: set[str] = set()
    for words in re.findall(r"(?:^|[;&])[ \t]*set[ \t]+([^;&|\n]*)", code, re.M):
        named = 0
        for word in words.split():
            if named:
                on.add(word)
                named -= 1
            elif re.fullmatch(r"-[a-zA-Z]+", word):
                on.update(word[1:])
                named = word.count("o")
            else:
                # What stands here is an argument of the script, whatever it is called.
                break
    return ("e" in on or "errexit" in on) and ("u" in on or "nounset" in on) and "pipefail" in on


def _unprinted(text: str) -> str:
    """Blank what a command only prints, but not the commands inside it that run; every place stays the same.

    Examples:
        >>> _unprinted('echo "a $(pip install uv)"').split()
        ['$(pip', 'install', 'uv)']
    """
    parts = r"""\\.|'[^'\n]*'(?=[^"]*$)|(\$\([^()]*\)|`[^`]*`)|."""
    return re.sub(parts, lambda part: part[1] or " " * len(part[0]), text, flags=re.S)


def _first_use(program: str, code: str) -> int | None:
    """Return where a program is first run as a command, or None when it never is."""
    before = r"(?:^|[;&|(]|\b(?:then|do|else)\b)[ \t]*(?:timeout[ \t]+(?:-\S+[ \t]+)*[\d.]+[smhd]?[ \t]+)?"
    found = re.search(rf"{before}{re.escape(program)}[ \t;\n]", code, re.M)
    return found.start() if found else None


def missing(text: str) -> list[str]:
    r"""Name what a script leaves out.

    Examples:
        >>> missing("free -m\n")[0]
        'strict mode: start with `set -euo pipefail`'
        >>> any("procps" in item for item in missing("free -m\napt-get install -y procps\n"))
        True
        >>> any("procps" in item for item in missing("apt-get install -y procps\nfree -m\n"))
        False
        >>> any("`uv`" in item for item in missing("pip install torch  # uv comes next\nuv pip install x\n"))
        True
        >>> any("`uv`" in item for item in missing("echo 'job #1'; uv run train.py\n"))
        True
        >>> any("`uv`" in item for item in missing("echo 'pip install uv'; timeout 30 uv run train.py\n"))
        True
        >>> any("`git`" in item for item in missing('echo "demo; git status"\n'))
        False
    """
    # A comment behind a command says nothing about what that command does; a "#" inside quotes starts none.
    quoted = r"""'[^'\n]*'|"(?:\\.|[^"\\\n])*\""""
    code = re.sub(rf"({quoted})|(?:^|(?<=\s))#.*$", lambda found: found[1] or "", text, flags=re.M)
    code = code.replace("\\\n", " ")
    # What a script only prints installs and runs nothing; blanks keep every place where it was.
    done = re.sub(rf"\b(?:echo|printf)\b(?:{quoted}|[^;&|\n'\"])*", lambda text: _unprinted(text[0]), code)
    found = [] if _strict(done) else ["strict mode: start with `set -euo pipefail`"]
    found += [what for what, shape in _NEEDED if not shape.search(code)]
    installs = [(match.start(), match["what"]) for match in _INSTALLS.finditer(done)]
    for program, package in _ABSENT.items():
        used = _first_use(program, done)
        if used is not None and not any(at <= used and re.search(rf"\b{package}\b", line) for at, line in installs):
            found.append(f"`{program}` is used before anything installs `{package}`; Modal's default image lacks it")
    return found


def syntax(text: str) -> str | None:
    """Return what bash says against a script, "" when it reads well and None when no bash here gave an answer.

    It is given the text a launch sends, whose line ends are plain ones whatever the file has.
    """
    if find_on_path("bash") is None:
        return None
    try:
        done = run_bounded(program_command("bash", ["-n"]), timeout=20, input=text.encode("utf-8", "replace"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return "" if done.returncode == 0 else done.stderr.decode("utf-8", "replace").strip()[:300]
