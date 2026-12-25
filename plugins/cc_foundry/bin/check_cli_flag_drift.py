#!/usr/bin/env python
"""check_cli_flag_drift.py — detect documented flags that drifted from a bin/ script's argparse.

For every ``bin/*.py`` script that defines an ``argparse`` parser, extract the exact
set of option strings it registers (via static AST parsing — the target script is
never imported or executed). Two documents are then checked against that set:

1. **Skill docs** — scan every ``skills/*/SKILL.md`` for a literal
   ``python .../bin/<script>.py`` invocation and collect the ``--long-flag`` tokens on
   that same shell command (following ``\\`` line-continuations, stopping at a
   pipe/``;``/``&&``/``$(`` boundary).
2. **The script's own module docstring** — collect the flags on invocation lines inside
   its ``Usage:`` block. A script documenting its own CLI is the doc a reader trusts
   most, and it drifted unwatched: a phantom flag advertised there survived being
   copied into four separate documents because nothing validated the source.

A documented ``--long-flag`` that the script's argparse does NOT define is a finding:
the doc drifted (flag renamed, removed, or typo'd). This is a flag-ACCURACY check, not
an enumeration-completeness one — a real flag the docs never mention is fine.

The docstring scan is deliberately confined to ``Usage:`` invocation lines anchored on
the script's own basename, for the same reason the SKILL.md scan requires a literal
invocation: a bin/ docstring's prose legitimately names flags that are not its own.
Summary lines describe a wrapped tool's flags, such as ``run pytest --tb=short``, or flags
a script extracts from ``$ARGUMENTS``. A ``Usage:`` line may also pipe another command's flags into this one
(``codemap-py query central --top 100000 | resolve_centrality.py --files a.py``).
Measured over the live tree, scanning whole docstrings reports 25 such files and every
one is a false positive; anchoring as described reports none. Since a false positive in
an unowned plugin cannot be fixed from here, a policy that produced them would have to
be suppressed rather than obeyed.

Only ``--long-flag`` tokens are checked. Single-dash short options (``-f``, ``-z``)
are ignored because they collide with bash test operators and other shell short flags
that legitimately share a script's command line.

Only literal invocation syntax anchors a flag to a script — a bare basename mention in
prose (e.g. a backtick reference) contributes nothing, and a skill's own CLI flags
(documented in ``argument-hint``, prose bullets, or flag tables, never inside a
``python .../bin/<script>.py`` command) are structurally excluded.

Scripts with no ``add_argument`` calls (not yet argparse-converted, or module-only
helpers) are skipped. Underscore-prefixed scripts are skipped (private modules).

Usage:
    check_cli_flag_drift.py [--plugins-dir DIR]

Output (stdout):
    One finding line per drifted flag + hint line, naming whether the flag was
    documented by a SKILL.md or by the script's own docstring; one line per file that
    cannot be read; or a single pass line.

Exit codes:
    0 — every documented flag matches a real argparse flag
    1 — one or more documented flags drifted from the script's argparse, or a file could not be read
    2 — bad/missing required argument (argparse default) or invalid ``--plugins-dir``
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Guard against pathological inputs that would exhaust heap memory when read in one
# shot. 10 MB is well above any realistic Markdown / Python source file.
#: Scripts larger than this many bytes (10 MiB) are skipped when reading documented flags.
_MAX_FILE_SIZE = 10 * 1024 * 1024
#: A --long-flag token within a command. Single-dash short options (-f, -z, -n) are
#: deliberately NOT matched: they collide with bash test operators ([ -z "$X" ]) and
#: other shell short flags that legitimately appear on a script's command line, so
#: treating them as documented CLI flags produces false positives. Drift on a renamed
#: short option is rare and not worth that noise; long flags carry the real signal.
_FLAG_RE = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*\b")
#: Shell boundaries that end the command owning the flags — a piped/chained command
#: (grep, printf, git) past one of these contributes its own flags, not the script's. A standalone ``--`` ends the
#: script's own options: what follows is the wrapped command's arguments (``dev_run_tests.py pytest -- --tb=short``).
_CMD_BOUNDARY_RE = re.compile(r"\||;|&&|\|\||\$\(|`|>&|2>|(?<=\s)--(?=\s)")
#: Default plugins root used by the command line when none is given.
_DEFAULT_PLUGINS_DIR = "plugins"
#: Opens a module docstring's invocation block. Everything until the block dedents is
#: treated as the script's self-documented command line.
_USAGE_HEADING_RE = re.compile(r"^\s*Usage:(?P<inline>.*)$")

#: Documents that can advertise a flag, named in the finding so a reader knows where to look.
ORIGIN_SKILL_MD = "SKILL.md"
#: Origin label for a finding sourced from a script's own module docstring.
ORIGIN_DOCSTRING = "module docstring"


@dataclass
class DriftFinding:
    """A documented flag, on an invocation of a script, that the script's argparse lacks."""

    document: str
    script: str
    flag: str
    origin: str = ORIGIN_SKILL_MD


def _accepts_passthrough(node: ast.Call) -> bool:
    """Return True if an ``add_argument`` call declares a flag-swallowing positional.

    A ``nargs=argparse.REMAINDER`` or ``nargs="..."`` positional captures arbitrary
    trailing tokens including ``--flags``, so any flag documented for such a script is
    validly handled and must not be reported as drift.

    Args:
        node: An ``add_argument`` Call node.

    Returns:
        True when the call sets ``nargs`` to REMAINDER / ``"..."``.
    """
    for kw in node.keywords:
        if kw.arg != "nargs":
            continue
        val = kw.value
        if isinstance(val, ast.Attribute) and val.attr == "REMAINDER":
            return True
        if isinstance(val, ast.Constant) and val.value == "...":
            return True
    return False


def extract_argparse_flags(source: str) -> set[str] | None:
    """Return the set of flag strings registered by ``add_argument`` calls, or None.

    Statically walks the AST for ``*.add_argument("--foo", "-f", ...)`` calls and
    collects every string literal argument that starts with ``-`` (the option strings).
    Returns None when the source has no ``add_argument`` call at all — signalling the
    script is not argparse-based and should be skipped, distinct from an empty set.
    Also returns None when a ``nargs=argparse.REMAINDER`` passthrough positional is
    present, since such a script accepts arbitrary trailing flags and cannot drift.
    The ``-h`` / ``--help`` pair argparse registers on its own is included unless every parser the
    script builds passes ``add_help=False``: a help-less parent parser shared through ``parents=[…]``
    does not take ``--help`` away from the parser that uses it.

    Args:
        source: Python source text of a bin/ script.

    Returns:
        Set of registered flag strings (e.g. ``{"--foo", "-f"}``), or None if the
        script registers no arguments or accepts arbitrary passthrough flags.

    Examples:
        >>> src = 'p.add_argument("--foo"); p.add_argument("-b", "--bar")'
        >>> sorted(extract_argparse_flags(src))
        ['--bar', '--foo', '--help', '-b', '-h']
        >>> extract_argparse_flags("x = 1") is None
        True
        >>> extract_argparse_flags('p.add_argument("x", nargs=argparse.REMAINDER)') is None
        True
        >>> sorted(extract_argparse_flags('p = P(add_help=False); p.add_argument("pos"); p.add_argument("--f")'))
        ['--f']
        >>> src = 'c = ArgumentParser(add_help=False); p = ArgumentParser(parents=[c]); c.add_argument("--f")'
        >>> sorted(extract_argparse_flags(src))
        ['--f', '--help', '-h']
    """
    tree = ast.parse(source)
    flags: set[str] = set()
    saw_add_argument = False
    parsers_with_help: list[bool] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _builds_parser(node):
            parsers_with_help.append(not _disables_help(node))
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"):
            continue
        saw_add_argument = True
        if _accepts_passthrough(node):
            return None
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                flags.add(arg.value)
    if not saw_add_argument:
        return None
    help_defined = any(parsers_with_help) if parsers_with_help else True
    return flags | {"-h", "--help"} if help_defined else flags


#: Calls that build an argparse parser: the class itself and ``add_subparsers().add_parser``.
_PARSER_FACTORIES = frozenset({"ArgumentParser", "add_parser"})


def _disables_help(node: ast.Call) -> bool:
    """Return True when the call passes ``add_help=False``."""
    return any(
        kw.arg == "add_help" and isinstance(kw.value, ast.Constant) and kw.value.value is False for kw in node.keywords
    )


def _builds_parser(node: ast.Call) -> bool:
    """Return True for a call that builds a parser: a known factory, or any call (a subclass) passing ``add_help``.

    Examples:
        >>> _builds_parser(ast.parse("argparse.ArgumentParser()").body[0].value)
        True
        >>> _builds_parser(ast.parse("_Parser(add_help=False)").body[0].value)
        True
        >>> _builds_parser(ast.parse("p.add_argument('--x')").body[0].value)
        False
    """
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    return name in _PARSER_FACTORIES or any(kw.arg == "add_help" for kw in node.keywords)


def iter_argparse_script_sources(
    plugins_dir: Path, unreadable: list[str] | None = None
) -> list[tuple[Path, str, set[str]]]:
    """Return every argparse-based bin/ script with its source text and registered flags.

    Discovers ``plugins/*/bin/*.py`` scripts, skipping underscore-prefixed private
    modules. Each script is read and AST-parsed (never imported/executed). Scripts
    that register no argparse arguments are omitted, as are unreadable and unparsable
    ones. The source is returned alongside the flags so a caller needing the docstring
    does not re-read the file.

    Args:
        plugins_dir: Root directory containing plugin subdirectories.
        unreadable: Receives one ``<path> — cannot read: <reason>`` entry per script that exists but cannot be read.

    Returns:
        List of ``(path, source, flags)`` in discovery order.

    No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    found: list[tuple[Path, str, set[str]]] = []
    for plugin_dir in sorted(plugins_dir.iterdir()):
        bin_dir = plugin_dir / "bin"
        if not (plugin_dir.is_dir() and bin_dir.is_dir()):
            continue
        for script in sorted(bin_dir.iterdir()):
            if script.suffix != ".py" or script.name.startswith("_") or not script.is_file():
                continue
            if script.stat().st_size > _MAX_FILE_SIZE:
                continue
            try:
                source = script.read_text(encoding="utf-8", errors="replace")
                flags = extract_argparse_flags(source)
            except (FileNotFoundError, SyntaxError, RecursionError):
                continue
            except OSError as error:
                if unreadable is not None:
                    unreadable.append(f"{script.as_posix()} — cannot read: {error}")
                continue
            if flags is not None:
                found.append((script, source, flags))
    return found


def iter_argparse_scripts(plugins_dir: Path) -> dict[str, set[str]]:
    """Map each argparse-based bin/ script basename to its registered flag set.

    Args:
        plugins_dir: Root directory containing plugin subdirectories.

    Returns:
        Mapping of ``script_basename -> {flags}`` for every argparse-based script.
        Basenames are stored without extension collision handling — duplicates across
        plugins merge their flag sets (a doc flag matching any is accepted).

    No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    scripts: dict[str, set[str]] = {}
    for script, _source, flags in iter_argparse_script_sources(plugins_dir):
        scripts.setdefault(script.name, set()).update(flags)
    return scripts


def usage_block_lines(source: str) -> list[str]:
    """Return the lines of a module docstring's ``Usage:`` block, or an empty list.

    The block runs from the ``Usage:`` heading to the first non-indented line, which is
    where the next docstring section begins. Text on the heading line itself is kept, so
    a one-line ``Usage: script.py --flag`` is covered too.

    Args:
        source: Python source text of a bin/ script.

    Returns:
        The block's lines, heading text first; empty when there is no docstring or no
        ``Usage:`` section.

    Examples:
        >>> src = "'''Summary.\\n\\nUsage:\\n    t.py --a\\n\\nNotes:\\n    --b\\n'''"
        >>> usage_block_lines(src)
        ['', '    t.py --a', '']
        >>> usage_block_lines("x = 1")
        []
    """
    try:
        docstring = ast.get_docstring(ast.parse(source))
    except (SyntaxError, RecursionError):
        return []
    if not docstring:
        return []
    block: list[str] = []
    inside = False
    for line in docstring.splitlines():
        heading = _USAGE_HEADING_RE.match(line)
        if heading:
            inside = True
            block.append(heading.group("inline"))
            continue
        if not inside:
            continue
        # A line at column zero starts the next section; blank lines stay inside the block
        # so a multi-paragraph usage example is not truncated at its first empty line.
        if line.strip() and not line.startswith((" ", "\t")):
            break
        block.append(line)
    return block


def _basename_invocation_pattern(script: str) -> re.Pattern[str]:
    """Return a regex matching this script's own basename used as a command.

    Unlike :func:`_invocation_pattern` this does not require a ``bin/`` prefix, because a
    script's own ``Usage:`` block usually invokes it by bare basename. A path prefix is
    still matched, since ``/`` does not close the preceding word boundary.

    Args:
        script: Script basename with ``.py``.

    Returns:
        Compiled pattern matching at the end of the basename token.

    Examples:
        >>> p = _basename_invocation_pattern("foo.py")
        >>> bool(p.search("    foo.py --x")), bool(p.search('python "$ROOT/bin/foo.py" --x'))
        (True, True)
        >>> bool(p.search("    barfoo.py --x"))
        False
    """
    return re.compile(rf"(?<![\w.-]){re.escape(script)}(?![\w.-])")


def find_docstring_drift(script: Path, source: str, flags: set[str]) -> list[DriftFinding]:
    """Return every flag on this script's own ``Usage:`` invocations that its argparse lacks.

    Only lines invoking the script by its own basename are read, and only from that token
    to the next shell boundary — so a piped producer's flags and prose naming another
    tool's flags are both excluded. See the module docstring for why that narrowing is
    required rather than merely convenient.

    Args:
        script: Path of the bin/ script.
        source: Its source text.
        flags: The option strings its argparse registers.

    Returns:
        List of DriftFinding attributed to the script's own docstring.

    No doctest — multi-arg orchestration; covered by pytest with tmp_path.
    """
    lines = usage_block_lines(source)
    if not lines:
        return []
    pattern = _basename_invocation_pattern(script.name)
    findings: list[DriftFinding] = []
    seen: set[str] = set()
    for idx, line in enumerate(lines):
        match = pattern.search(line)
        if not match:
            continue
        for flag in _FLAG_RE.findall(command_scope(lines, idx, match.end())):
            if flag in flags or flag in seen:
                continue
            seen.add(flag)
            findings.append(
                DriftFinding(document=script.as_posix(), script=script.name, flag=flag, origin=ORIGIN_DOCSTRING)
            )
    return findings


def _invocation_pattern(script: str) -> re.Pattern[str]:
    """Return a regex matching a literal ``python .../bin/<script>`` invocation.

    Anchors on the ``bin/`` path segment so a bare backtick prose mention (no path
    prefix) never matches — only an actual command invocation does.

    Args:
        script: Script basename with ``.py`` (e.g. ``resolve_preflight.py``).

    Returns:
        Compiled pattern that matches at the end of the invocation token.

    Examples:
        >>> p = _invocation_pattern("foo.py")
        >>> bool(p.search('python "${CLAUDE_PLUGIN_ROOT}/bin/foo.py" --x'))
        True
        >>> bool(p.search("`foo.py` delegates to bar"))
        False
        >>> bool(p.search("python bin/barfoo.py --x"))
        False
    """
    return re.compile(rf"/bin/{re.escape(script)}(?![\w.-])")


def _shell_quotes(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """Read ``text`` the way a POSIX shell pairs quotes, returning the escape-masked text and the quoted spans.

    Outside quotes and inside double quotes a backslash escapes the next character; both are masked with ``_`` so an
    escaped quote, space or ``$`` is never read as syntax. Inside single quotes a backslash is a literal character and
    only the next single quote closes the value. An ANSI-C ``$'…'`` value is single-quoted but honours backslash
    escapes, so ``$'it\\'s'`` closes at its last quote. A quote left open at the end of ``text`` starts no span.

    Args:
        text: One logical command line.

    Returns:
        ``(masked, spans)`` where ``masked`` has the same length as ``text`` and each span is
        ``(start, end, quote_char)`` with ``end`` just past the closing quote.

    Examples:
        >>> _shell_quotes("a 'C:" + chr(92) + "' b")
        ("a 'C:\\\\' b", [(2, 7, "'")])
        >>> _shell_quotes('x ' + chr(92) + '"y" "z"')
        ('x __y" "z"', [(5, 8, '"')])
        >>> _shell_quotes("$'it" + chr(92) + "'s -- t' b")[1]
        [(0, 13, "'")]
    """
    masked = list(text)
    spans: list[tuple[int, int, str]] = []
    quote, opened, index = "", 0, 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                spans.append((opened, index + 1, quote))
                quote = ""
        elif char == "\\" and index + 1 < len(text):
            masked[index] = masked[index + 1] = "_"
            index += 2
            continue
        elif quote:
            # a double quote, or the single quote closing an ANSI-C ``$'…'`` value
            if char == quote[-1]:
                spans.append((opened, index + 1, quote[-1]))
                quote = ""
        elif char == "$" and text[index + 1 : index + 2] == "'":
            quote, opened = "$'", index
            index += 2
            continue
        elif char in "'\"":
            quote, opened = char, index
        index += 1
    return "".join(masked), spans


def _first_boundary(text: str, start: int = 0) -> int | None:
    """Return the offset of the first shell boundary at or after ``start``, or None.

    A boundary inside a quoted value is part of the value, except ``$(`` and a backtick inside double quotes, which
    still start a command substitution. Quoted values are found over the whole of ``text``, so a scan that starts
    inside a quoted path pairs its quotes correctly. Quotes and escapes are read the way the shell reads them (see
    :func:`_shell_quotes`): an escaped quote opens or closes nothing, an escaped space is not whitespace, and a
    backslash inside single quotes is a literal character.

    Examples:
        >>> _first_boundary(" --a | grep")
        5
        >>> _first_boundary(' --label "a -- b" --c')
        >>> _first_boundary(' --label "a -- b" -- --c')
        18
        >>> _first_boundary('"/bin/x.py" --a -- --b', 10)
        16
        >>> _first_boundary(' --label "$(probe --child)" --valid')
        10
        >>> _first_boundary(" --label a" + chr(92) + " -- --phantom")
        >>> _first_boundary(" --root 'C:" + chr(92) + "' --label 'a -- b' --phantom")
    """
    masked, quoted = _shell_quotes(text)
    for boundary in _CMD_BOUNDARY_RE.finditer(masked, start):
        quote = next((char for left, right, char in quoted if left <= boundary.start() < right), None)
        if quote is None or (quote == '"' and boundary.group() in ("$(", "`")):
            return boundary.start()
    return None


def command_scope(lines: list[str], start_idx: int, match_end: int) -> str:
    """Return the shell-command text owning the flags after an invocation match.

    Starts at ``match_end`` on line ``start_idx`` and follows ``\\`` line-continuations
    onto subsequent lines. Truncates at the first shell boundary outside a quoted value (pipe, ``;``, ``&&``,
    ``$(``, backtick, redirect, standalone ``--``) so flags from a chained command are not captured.

    Args:
        lines: All lines of the SKILL.md.
        start_idx: Index of the line where the invocation matched.
        match_end: Character offset just past the matched invocation token.

    Returns:
        The joined command text from the invocation to its shell boundary or end.

    Examples:
        >>> command_scope(['x --a \\\\', '  --b | grep --c'], 0, 1)
        ' --a    --b '
        >>> command_scope(['x --a', 'unrelated --b'], 0, 1)
        ' --a'
        >>> command_scope(['x --a -- --tb=short -v'], 0, 1)
        ' --a '
        >>> command_scope(['x --label "a \\\\', '  -- b" --phantom'], 0, 1)
        ' --label "a    -- b" --phantom'
    """
    # Join the continued lines before looking for a boundary: a quoted value may open on one physical line and close
    # on the next, and a per-line scan would read a ``--`` inside it as the end of the command.
    bodies: list[str] = []
    for line in lines[start_idx:]:
        continued = line.rstrip().endswith("\\")
        bodies.append(line.rstrip()[:-1] if continued else line)
        if not continued:
            break
    joined = " ".join(bodies)
    return joined[match_end : _first_boundary(joined, match_end)]


def find_drift(plugins_dir: Path, unreadable: list[str] | None = None) -> list[DriftFinding]:
    """Return every documented flag, in a SKILL.md or a script's own docstring, that drifted.

    Args:
        plugins_dir: Root directory containing plugin subdirectories.
        unreadable: Receives one ``<path> — cannot read: <reason>`` entry per script or skill that exists but cannot be
            read, so the caller can tell an incomplete check from a clean one.

    Returns:
        List of DriftFinding objects (empty when all documented flags are accurate).

    No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    sources = iter_argparse_script_sources(plugins_dir, unreadable)
    scripts = iter_argparse_scripts(plugins_dir)
    patterns = {name: _invocation_pattern(name) for name in scripts}
    findings: list[DriftFinding] = []
    for skill_md in sorted(plugins_dir.glob("*/skills/*/SKILL.md")):
        try:
            lines = skill_md.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            continue
        except OSError as error:
            if unreadable is not None:
                unreadable.append(f"{skill_md.as_posix()} — cannot read: {error}")
            continue
        findings.extend(_scan_skill_lines(lines, skill_md.as_posix(), scripts, patterns))
    # A script's docstring is checked against that file's own argparse, not the basename-merged
    # set: two plugins sharing a basename each document their own copy, so merging would let one
    # copy's flag excuse a phantom in the other.
    for script, source, flags in sources:
        findings.extend(find_docstring_drift(script, source, flags))
    return findings


def _scan_skill_lines(
    lines: list[str],
    skill_md: str,
    scripts: dict[str, set[str]],
    patterns: dict[str, re.Pattern[str]],
) -> list[DriftFinding]:
    """Scan one SKILL.md for invocation flags a script's argparse does not define.

    Args:
        lines: The SKILL.md content split into lines.
        skill_md: POSIX path of the SKILL.md (for finding attribution).
        scripts: Mapping of script basename to its real flag set.
        patterns: Mapping of script basename to its precompiled invocation regex.

    Returns:
        List of DriftFinding for this file (deduped per script+flag pair).

    No doctest — multi-arg orchestration; covered by pytest via find_drift.
    """
    findings: list[DriftFinding] = []
    seen: set[tuple[str, str]] = set()
    for idx, line in enumerate(lines):
        for name, pattern in patterns.items():
            match = pattern.search(line)
            if not match:
                continue
            command = command_scope(lines, idx, match.end())
            for flag in _FLAG_RE.findall(command):
                if flag in scripts[name] or (name, flag) in seen:
                    continue
                seen.add((name, flag))
                findings.append(DriftFinding(document=skill_md, script=name, flag=flag))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan plugin documentation for CLI flag drift and return the process status.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` when clean, ``1`` when drifted flags or unreadable files exist; argparse exits ``2`` on bad
        args and this returns ``2`` when ``--plugins-dir`` escapes or is not a directory.

    No doctest — argv/filesystem-dependent; covered by pytest with tmp_path.
    """
    parser = argparse.ArgumentParser(
        prog="check_cli_flag_drift.py",
        description="Detect SKILL.md flags that drifted from a bin/ script's argparse.",
    )
    parser.add_argument(
        "--plugins-dir",
        default=_DEFAULT_PLUGINS_DIR,
        metavar="DIR",
        help=f"Root dir containing plugin subdirs (default: {_DEFAULT_PLUGINS_DIR}/).",
    )
    args = parser.parse_args(argv)

    # Normalise --plugins-dir so ``..`` cannot escape the project tree (CWE-22 guard).
    plugins_dir = Path(args.plugins_dir).resolve()
    project_root = Path.cwd().resolve()
    try:
        plugins_dir.relative_to(project_root)
    except ValueError:
        print(f"! SECURITY: --plugins-dir must be within project root: {args.plugins_dir}", file=sys.stderr)
        return 2
    if not plugins_dir.is_dir():
        print(f"check_cli_flag_drift: {args.plugins_dir!r} is not a directory", file=sys.stderr)
        return 2

    unreadable: list[str] = []
    findings = find_drift(plugins_dir, unreadable)
    if findings or unreadable:
        for entry in unreadable:
            print(f"⚠ 42: {entry}")
        for f in findings:
            print(
                f"⚠ 42: {f.document}"
                f" — {f.origin} documents {f.flag} near {f.script}, which its argparse does not define"
                f"\n  hint: fix the flag name in that {f.origin}, or add {f.flag} to {f.script}'s parser"
            )
        return 1

    print("✓: Check 42 — all documented bin/ flags match their script's argparse")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
