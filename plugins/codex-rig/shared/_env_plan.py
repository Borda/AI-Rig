"""Read Python dependency declarations and installer settings for provisioners and the contributor-code guard.

## Purpose

    Decide whether a whole requirement can be fetched from the default index as the declared distribution.

    Compare PEP 503-normalized names and account for direct references and installer routing.

## Scope

    Parse PEP 508 requirements and pip requirements files, including encodings, continuations, comments and options.

    Interpret interpreter probes and pip and uv settings, and enumerate host configuration paths.

## Usage

    Import the sibling ``_env_plan`` module. It provides no CLI. Callers run subprocesses and handle installation.

    ``propagate_shared.py`` copies the canonical module byte-identically into each consumer plugin.

## Outputs

    Return parsed requirements, options, configuration paths and routing fields.

    ``trust_verdict`` returns the normalized name, redacted requirement, trust boolean and any refusal cause.

    ``redact_credentials`` masks URL userinfo and known credential query values in diagnostic text.

## Failure

    Refuse unsupported syntax, non-UTF-8 requirement encodings and unrecognized settings shapes.

    For example, trailing text in ``requests x`` prevents it from being trusted as ``requests``.

## Used by

    - ``dev_env_provision.py`` for Develop local retries.
    - ``review_env_provision.py`` for OSS review environments.
    - ``gate_env_provision.py`` for Codex gate environments.
    - ``untrusted_code_guard.py`` for contributor-code checks.
"""

from __future__ import annotations

import codecs
import json
import os
import re
import shlex
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

#: pip's requirements-file options by canonical long spelling: the class each gets and whether it takes a value.
#: ``route`` sends names to another index or source (or trusts another host), ``include`` reads another file,
#: ``editable`` names a local or direct project, ``neutral`` only picks wheels, pre-releases or hashes. An option
#: outside this table is classed ``route`` by :func:`line_options`, so an unmodelled spelling never passes as harmless.
REQUIREMENTS_OPTIONS: dict[str, tuple[str, bool]] = {
    "--index-url": ("route", True), "--pypi-url": ("route", True), "--extra-index-url": ("route", True),
    "--find-links": ("route", True), "--trusted-host": ("route", True), "--no-index": ("route", False),
    "--requirement": ("include", True), "--constraint": ("include", True), "--editable": ("editable", True),
    "--no-binary": ("neutral", True), "--only-binary": ("neutral", True), "--prefer-binary": ("neutral", False),
    "--require-hashes": ("neutral", False), "--no-require-hashes": ("neutral", False), "--pre": ("neutral", False),
    "--all-releases": ("neutral", True), "--only-final": ("neutral", True), "--use-feature": ("neutral", True),
    "--hash": ("neutral", True), "--config-settings": ("neutral", True), "--global-option": ("neutral", True),
}  # fmt: skip
#: Short spellings pip accepts in a requirements file; every one takes a value, attached (``-iURL``) or separate.
SHORT_OPTIONS: dict[str, str] = {
    "-i": "--index-url", "-f": "--find-links", "-r": "--requirement", "-c": "--constraint", "-e": "--editable",
    "-C": "--config-settings",
}  # fmt: skip

#: A distribution name as PEP 508 defines it: letters and digits at both ends, ``.``, ``_`` or ``-`` inside.
_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
#: One version clause: a comparison operator, then a version (``===`` takes any non-space, non-comma string).
_CLAUSE = re.compile(r"[ \t]*(?:(===)[ \t]*([^\s,;]+)|(~=|==|!=|<=|>=|<|>)[ \t]*([A-Za-z0-9.*+!_-]+))[ \t]*")
_MARKER_SPACING = re.compile(r"""(?:'[^']*'|"[^"]*"|[^'"\s]|[ \t])*""")
#: A comment as pip strips it: ``#`` at the line start or after whitespace (a URL fragment keeps its ``#``).
_COMMENT = re.compile(r"(^|\s+)#.*$")
#: The PEP 263 coding declaration pip honours in the first two lines of a requirements file.
_CODING = re.compile(rb"coding[:=]\s*([-\w.]+)")
#: Archive suffixes pip treats as local paths, even when the file does not exist.
_ARCHIVE_EXTENSIONS = (
    ".zip", ".whl", ".tar.bz2", ".tbz", ".tar.gz", ".tgz", ".tar", ".tar.xz", ".txz", ".tlz", ".tar.lz", ".tar.lzma",
)  # fmt: skip
_ARCHIVE_EXTRAS = re.compile(r"\[[^\]]+\]$")
_URL = re.compile(r"""(')?([A-Za-z][A-Za-z0-9+.-]*://)([^\s"`<>]+)""")
_URL_AUTHORITY_END = re.compile(r"(?=[/?#])")
_URL_CLOSING_QUOTE = re.compile(r"'[.,:;)\]}]*$")
_QUERY_PARAMETER = re.compile(r"(^|[&;])([^&;=]+)=([^&;]*)")
_QUERY_CREDENTIALS = {
    "access_token", "api_key", "apikey", "auth", "auth_token", "client_secret", "credential", "key", "password",
    "refresh_token", "secret", "sig", "signature", "token", "x_amz_credential", "x_amz_security_token",
    "x_amz_signature", "x_goog_credential", "x_goog_signature",
}  # fmt: skip


@dataclass(frozen=True)
class ParsedRequirement:
    """One PEP 508 requirement, split into the parts an installer reads.

    ``name`` is normalized (PEP 503), ``extras`` are normalized and sorted, ``specifier`` holds the operator-led clauses
    without spaces (empty when the requirement names no version), ``url`` is the direct reference after ``@`` (empty for
    an index requirement) and ``marker`` is the environment marker after ``;`` (empty when absent).
    """

    name: str
    extras: tuple[str, ...]
    specifier: str
    url: str
    marker: str


def normalize_name(name: str) -> str:
    """Normalize a distribution name as PEP 503 does, so ``Foo_Bar`` and ``foo-bar`` compare equal.

    Examples:
        >>> normalize_name("Opencv_Python.Headless")
        'opencv-python-headless'
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def _specifier(text: str) -> str | None:
    """Return the comma-joined operator-led clauses of ``text``, or ``None`` when any part is not one.

    Examples:
        >>> _specifier(">=1.21, <3")
        '>=1.21,<3'
        >>> _specifier("x") is None
        True
    """
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    clauses = []
    for part in text.split(","):
        match = _CLAUSE.fullmatch(part)
        if match is None:
            return None
        operator, version = (match[1], match[2]) if match[1] else (match[3], match[4])
        clauses.append(operator + version)
    return ",".join(clauses)


def parse_requirement(text: str) -> ParsedRequirement | None:
    """Parse one PEP 508 requirement; ``None`` when the whole text is not one.

    The text after the name and extras must be empty, a direct ``@ URL``, or a specifier whose every clause starts with
    a comparison operator, each optionally followed by ``; marker``. Anything else is refused rather than guessed, so a
    name followed by further name characters cannot be read as that name with an odd version.

    Examples:
        >>> parse_requirement("numpy>=1.21 ; python_version>='3.10'")
        ParsedRequirement(name='numpy', extras=(), specifier='>=1.21', url='', marker="python_version>='3.10'")
        >>> parse_requirement("Opencv_Python[Contrib] (>=4.8)").extras
        ('contrib',)
        >>> parse_requirement("demo @ git+https://example.invalid/demo.git#subdirectory=pkg").url
        'git+https://example.invalid/demo.git#subdirectory=pkg'
        >>> parse_requirement("requests x") is None
        True
        >>> parse_requirement("requests 2.32") is None
        True
    """
    text = text.strip(" \t")
    name = _NAME.match(text)
    if name is None:
        return None
    rest = text[name.end() :].lstrip(" \t")
    extras: tuple[str, ...] = ()
    if rest.startswith("["):
        close = rest.find("]")
        listed = [item.strip(" \t") for item in rest[1:close].split(",")] if close > 0 else [""]
        if close < 0 or any(not _NAME.fullmatch(item) for item in listed if item) or not any(listed):
            return None
        extras = tuple(sorted(normalize_name(item) for item in listed if item))
        rest = rest[close + 1 :].lstrip(" \t")
    url = ""
    if rest.startswith("@"):
        url, *markers = re.split(r"[ \t]+;", rest[1:].strip(" \t"), maxsplit=1)
        if not url or any(character.isspace() for character in url):
            return None
        specifier = ""
    else:
        version, *markers = rest.split(";", maxsplit=1)
        version = version.strip(" \t")
        specifier = _specifier(version) if version else ""
    marker = markers[0].strip(" \t") if markers else ""
    if specifier is None or (markers and (not marker or not _MARKER_SPACING.fullmatch(marker))):
        return None
    return ParsedRequirement(normalize_name(name[0]), extras, specifier, url, marker)


def is_archive_requirement(text: str) -> bool:
    """Detect an archive filename before a marker or trailing extras, as pip does for local paths."""
    filename = text.partition(";")[0].strip(" \t")
    return _ARCHIVE_EXTRAS.sub("", filename).lower().endswith(_ARCHIVE_EXTENSIONS)


def plain_requirement(text: str, name: str) -> bool:
    """Return whether the whole ``text`` names exactly the distribution ``name`` from an index, with no direct URL.

    This is the trust question every provisioner asks before sending a head requirement to the default index: the name
    the base declared must be the name the installer receives, after normalization and nothing else.

    Examples:
        >>> plain_requirement("Requests==2.32.3", "requests")
        True
        >>> plain_requirement("requests x", "requests")
        False
        >>> plain_requirement("requests @ https://example.invalid/requests.whl", "requests")
        False
    """
    return trust_verdict(text, name).trusted


def decode_requirements(data: bytes) -> str | None:
    r"""Decode a requirements file as pip does, or return ``None`` for an encoding this reader cannot model.

    pip strips a byte-order mark and decodes with its encoding, then honours a PEP 263 ``coding`` comment in the first
    two lines, then reads UTF-8 and finally the locale encoding. Only UTF-8 is modeled: the UTF-8 byte-order mark is
    stripped (it overrides any coding comment, as in pip), while a UTF-16 or UTF-32 file, a declared non-UTF-8 or
    unknown coding, bytes that are not UTF-8 and a NUL byte are refused, because pip's choice among them depends on its
    version and the host locale.

    Examples:
        >>> decode_requirements(b"\xef\xbb\xbf--index-url https://mirror.invalid/simple\n")
        '--index-url https://mirror.invalid/simple\n'
        >>> decode_requirements("# -*- coding: latin-1 -*-\nnumpy\n".encode()) is None
        True
        >>> decode_requirements(b"numpy\xff\n") is None
        True
        >>> decode_requirements(b"\xff\xfen\x00u\x00m\x00") is None
        True
    """
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8) :]
    elif any(_coding(line) not in {None, "utf-8"} for line in data.split(b"\n")[:2]):
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def _coding(line: bytes) -> str | None:
    """Return the codec a PEP 263 comment line declares (``""`` for an unknown one), or ``None`` for any other line.

    Examples:
        >>> _coding(b"# -*- coding: UTF8 -*-"), _coding(b"# coding=no-such-codec"), _coding(b"numpy")
        ('utf-8', '', None)
    """
    coding = _CODING.search(line) if line.lstrip()[:1] == b"#" else None
    if coding is None:
        return None
    try:
        return codecs.lookup(coding[1].decode("ascii")).name
    except (LookupError, UnicodeDecodeError):
        return ""


def logical_lines(text: str) -> list[str]:
    r"""Return a requirements file's logical lines as pip reads them: continuations joined, comments and blanks dropped.

    A line ending in a backslash continues on the next physical line unless it is a comment line, which ends the
    continuation and is itself dropped; so the ``--hash`` options a pip-compile file puts on continuation lines belong
    to the requirement above them.

    Examples:
        >>> logical_lines("requests==2.32.3 \\\n    --hash=sha256:aa\n# note\nidna==3.7  # pinned\n")
        ['requests==2.32.3     --hash=sha256:aa', 'idna==3.7']
        >>> logical_lines("requests==2.32.3 \\\n# trailing comment\nidna\n")
        ['requests==2.32.3', 'idna']
    """
    lines: list[str] = []
    pending = ""
    for raw in text.removeprefix("﻿").splitlines():
        comment = _COMMENT.match(raw)
        if raw.endswith("\\") and not comment:
            pending += raw.strip("\\")
            continue
        line = _COMMENT.sub("", pending + (" " if comment else "") + raw).strip()
        pending = ""
        if line:
            lines.append(line)
    tail = _COMMENT.sub("", pending).strip()
    return lines + ([tail] if tail else [])


def _canonical_option(token: str) -> tuple[str, str | None]:
    """Return a token's canonical option and its attached value (``None`` when the value is the next token).

    A long option resolves by exact name or, as Python's option parser does, by a prefix that names one option; an
    unknown or ambiguous one is returned unchanged (without any ``=value``).
    """
    if token.startswith("--"):
        name, equals, value = token.partition("=")
        if name not in REQUIREMENTS_OPTIONS:
            matches = [option for option in REQUIREMENTS_OPTIONS if option.startswith(name)]
            name = matches[0] if len(matches) == 1 and len(name) > 2 else name
        return name, (value if equals else None)
    short = SHORT_OPTIONS.get(token[:2])
    return (short, token[2:] or None) if short else (token, None)


def line_options(line: str) -> list[tuple[str, str, str]]:
    """Return ``(option, kind, value)`` for each option on one requirements-file option line, as pip reads them.

    pip tokenizes an option line with ``shlex``, so a quoted option or value is read without its quotes. ``option`` is
    the canonical long spelling for every form pip's option parser accepts: a short option with an attached or separate
    value (``-iURL``, ``-i URL``), a long option with ``=`` or a separate value, or a long-option prefix that names one
    option (``--extra-index``). ``kind`` is ``route``, ``include``, ``editable`` or ``neutral``. An option pip does not
    define, or an ambiguous prefix, keeps its own spelling and is ``route``; a line ``shlex`` cannot split is one
    ``("", "route", "")`` entry, so unmodelled input is never read as harmless.

    Examples:
        >>> line_options("-ihttps://mirror.invalid/simple")
        [('--index-url', 'route', 'https://mirror.invalid/simple')]
        >>> line_options("--pre '--extra-index=https://mirror.invalid/simple'")
        [('--pre', 'neutral', ''), ('--extra-index-url', 'route', 'https://mirror.invalid/simple')]
        >>> line_options("-r 'base reqs.txt'")
        [('--requirement', 'include', 'base reqs.txt')]
        >>> line_options("--frobnicate")
        [('--frobnicate', 'route', '')]
        >>> line_options("--index-url 'https://mirror.invalid")
        [('', 'route', '')]
    """
    try:
        tokens = shlex.split(line)
    except ValueError:
        return [("", "route", "")]
    options: list[tuple[str, str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token.startswith("-"):
            continue  # a stray value; its option, if any, was already classified
        option, value = _canonical_option(token)
        kind, takes_value = REQUIREMENTS_OPTIONS.get(option, ("route", False))
        if takes_value and value is None and index < len(tokens):
            value, index = tokens[index], index + 1
        options.append((option, kind, value or ""))
    return options


def requirement_part(line: str) -> str:
    """Return the requirement portion, or an empty string when its options cannot be treated as neutral.

    pip splits such a line at the first token that starts with ``-``: what precedes it is the requirement, and the
    ``--hash`` or ``--config-settings`` options that follow apply only to that requirement.

    Examples:
        >>> requirement_part("idna==3.7 --hash=sha256:cc --hash=sha256:dd")
        'idna==3.7'
        >>> requirement_part("numpy>=1.21; python_version >= '3.10'")
        "numpy>=1.21; python_version >= '3.10'"
    """
    requirement, *trailing = re.split(r"(\s+)(?=-)", line, maxsplit=1)
    if trailing:
        separator, options = trailing
        if not separator.endswith(" ") or any(kind != "neutral" for _, kind, _ in line_options(options)):
            return ""
    return requirement.strip(" \t")


def redact_credentials(text: str) -> str:
    """Mask userinfo and known secret query values in diagnostic URLs while preserving the host and path.

    Examples:
        >>> redact_credentials("--extra-index-url https://user:token@index.invalid/simple")
        '--extra-index-url https://***@index.invalid/simple'
        >>> redact_credentials("numpy>=1.21")
        'numpy>=1.21'
    """

    def redact_parameter(match: re.Match[str]) -> str:
        """Mask the value for a recognized query key regardless of its URL encoding."""
        separator, name, _ = match.groups()
        if unquote(name).lower().replace("-", "_") in _QUERY_CREDENTIALS:
            return f"{separator}{name}=***"
        return match[0]

    def redact_url(match: re.Match[str]) -> str:
        """Redact through the final authority delimiter and limit query matching to the query."""
        quote, scheme, url = match.groups()
        closing = _URL_CLOSING_QUOTE.search(url) if quote else None
        if closing:
            url = url[: closing.start()]
        authority, *suffix_parts = _URL_AUTHORITY_END.split(url, maxsplit=1)
        suffix = suffix_parts[0] if suffix_parts else ""
        _, at, host = authority.rpartition("@")
        target, hash_mark, fragment = suffix.partition("#")
        path, question, query = target.partition("?")
        params = _QUERY_PARAMETER.sub(redact_parameter, query)
        return f"{quote or ''}{scheme}{'***@' if at else ''}{host}{path}{question}{params}{hash_mark}{fragment}{closing[0] if closing else ''}"

    return _URL.sub(redact_url, text)


# ---------------------------------------------------------------------------------------------------------------------
# trust verdict
# ---------------------------------------------------------------------------------------------------------------------

#: Why a head requirement may not be fetched from the default index under the name the base declared.
TRUST_CAUSES = ("unparsed-requirement", "name-mismatch", "direct-reference", "routed-name")


@dataclass(frozen=True)
class TrustVerdict:
    """Whether one requirement may be fetched from the default index as the distribution the base declared.

    ``name`` is the normalized declared name, ``requirement`` the requirement text with any URL credential redacted,
    ``trusted`` the answer and ``cause`` one of :data:`TRUST_CAUSES` when the answer is no (empty when it is yes). Each
    consumer maps the cause onto its own gate or skip reason; the reading behind the answer is the same everywhere.
    """

    name: str
    requirement: str
    trusted: bool
    cause: str


def trust_verdict(text: str, name: str, routed: Collection[str] = ()) -> TrustVerdict:
    """Decide whether ``text`` may be installed from the default index as the declared distribution ``name``.

    The whole text must parse as one requirement (:func:`parse_requirement`), name exactly ``name`` after
    normalization, carry no direct reference, and the name must not be bound to another source (``routed`` holds the
    normalized names project or host configuration sends elsewhere).

    Examples:
        >>> trust_verdict("Requests==2.32.3", "requests").trusted
        True
        >>> trust_verdict("requests x", "requests").cause
        'unparsed-requirement'
        >>> trust_verdict("requests-x==1", "requests").cause
        'name-mismatch'
        >>> verdict = trust_verdict("requests @ https://user:token@example.invalid/r.whl", "requests")
        >>> verdict.cause, verdict.requirement
        ('direct-reference', 'requests @ https://***@example.invalid/r.whl')
        >>> trust_verdict("requests==2.32.3", "requests", routed={"requests"}).cause
        'routed-name'
    """
    declared = normalize_name(name)
    parsed = parse_requirement(text)
    if parsed is None:
        cause = "unparsed-requirement"
    elif parsed.name != declared:
        cause = "name-mismatch"
    elif parsed.url or is_archive_requirement(text):
        cause = "direct-reference"
    elif declared in routed:
        cause = "routed-name"
    else:
        cause = ""
    return TrustVerdict(declared, redact_credentials(text.strip()), not cause, cause)


# ---------------------------------------------------------------------------------------------------------------------
# interpreter routing
# ---------------------------------------------------------------------------------------------------------------------

#: Run as ``python -I -S -c INTERPRETER_PROBE``: prints the version, active prefix, launcher and base binary of an
#: interpreter as one JSON list, without running its site startup hooks.
INTERPRETER_PROBE = (
    "import json, sys\nprint(json.dumps([sys.version.split()[0], sys.prefix, sys.executable, sys._base_executable]))\n"
)


@dataclass(frozen=True)
class InterpreterIdentity:
    """Identify the base Python binary an environment is built from, even when the launcher path stays the same.

    A version manager's shim keeps one path while the interpreter behind it changes, so a reusable environment is keyed
    by the probed version and the resolved base binary's file identity, never by the launcher path alone.
    """

    version: str
    base_executable: str
    device: int
    inode: int
    size: int
    mtime_ns: int

    @classmethod
    def from_stat(cls, version: str, executable: Path, binary: os.stat_result) -> InterpreterIdentity:
        """Build the identity from a probed version, the resolved base binary and its ``stat`` result."""
        return cls(version, executable.as_posix(), binary.st_dev, binary.st_ino, binary.st_size, binary.st_mtime_ns)


def parse_interpreter_probe(output: str) -> tuple[str, str, str, str] | None:
    """Read the first line :data:`INTERPRETER_PROBE` printed: ``(version, prefix, launcher, base)``, or ``None``.

    Every path must be absolute and the version non-empty; anything else is refused rather than guessed.

    Examples:
        >>> parse_interpreter_probe('["3.12.1", "/opt/py", "/opt/py/bin/python3", "/opt/py/bin/python3.12"]\\n')
        ('3.12.1', '/opt/py', '/opt/py/bin/python3', '/opt/py/bin/python3.12')
        >>> parse_interpreter_probe('["3.12.1", "py", "python3", "python3.12"]') is None
        True
    """
    try:
        values = json.loads(output.partition("\n")[0])
    except ValueError:
        return None
    if not isinstance(values, list) or len(values) != 4 or not all(isinstance(value, str) for value in values):
        return None
    version, prefix, launcher, base = values
    if not version or not all(_absolute(path) for path in (prefix, launcher, base)):
        return None
    return version, prefix, launcher, base


def _absolute(path: str) -> bool:
    """Return whether ``path`` is absolute on POSIX or Windows, so a probe answer reads the same on every host."""
    return path.startswith("/") or bool(re.match(r"[A-Za-z]:[\\/]|\\\\", path))


# ---------------------------------------------------------------------------------------------------------------------
# host index routing
# ---------------------------------------------------------------------------------------------------------------------


def host_config_files(environment: Mapping[str, str], home: Path, system: str, prefix: Path | None) -> list[Path]:
    """List every user, system and site uv and pip configuration file the installers can read on this host.

    ``system`` is the ``platform.system()`` name (``Windows``, ``Darwin``, anything else is read as Linux) and
    ``prefix`` the selected interpreter's site prefix (``None`` when it is unknown; the caller then reports routing as
    undetermined). The list is the union of the uv and pip lookup rules, so a location one installer reads is never
    missed; pip's own interpreter-specific locations come from :data:`PIP_CONFIG_PROBE`.

    Examples:
        >>> files = host_config_files({"XDG_CONFIG_DIRS": "/etc/xdg"}, Path("/srv/u"), "Linux", None)
        >>> Path("/etc/xdg/uv/uv.toml") in files and Path("/etc/pip.conf") in files
        True
    """
    xdg = Path(environment.get("XDG_CONFIG_HOME") or home / ".config")
    files = [xdg / "uv" / "uv.toml", xdg / "pip" / "pip.conf", home / ".pip" / "pip.conf"]
    if prefix is not None:
        files.append(prefix / ("pip.ini" if system == "Windows" else "pip.conf"))
    if system == "Windows":
        appdata = Path(environment.get("APPDATA") or home / "AppData" / "Roaming")
        drive = environment.get("SystemDrive") or environment.get("SYSTEMDRIVE") or "C:"
        programdata = Path(
            environment.get("PROGRAMDATA") or environment.get("ALLUSERSPROFILE") or f"{drive}/ProgramData"
        )
        files += [home / "pip" / "pip.ini"]
        for directory in (appdata, programdata):
            files += [directory / "uv" / "uv.toml", directory / "pip" / "pip.ini"]
        return files
    config_dirs = [Path(root) for root in (environment.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(os.pathsep) if root]
    files += [root / "uv" / "uv.toml" for root in config_dirs] + [Path("/etc/uv/uv.toml")]
    # Listed even when XDG_CONFIG_HOME points elsewhere, as the per-reader lists did; an absent file costs nothing.
    files.append(home / ".config" / "pip" / "pip.conf")
    if system == "Darwin":
        data_roots = [environment.get("XDG_DATA_HOME", ""), *environment.get("XDG_DATA_DIRS", "").split(os.pathsep)]
        files += [
            home / "Library" / "Application Support" / "pip" / "pip.conf",
            Path("/Library/Application Support/pip/pip.conf"),
            *(Path(root) / "pip" / "pip.conf" for root in data_roots if root),
        ]
        return files
    return [*files, Path("/etc/pip.conf"), *(root / "pip" / "pip.conf" for root in config_dirs)]


#: Run as ``python -I -S -c PIP_CONFIG_PROBE <prefix> <checkout>``: asks the selected interpreter's own pip for every
#: configuration file it reads, for the active, base and install prefixes, and prints them as one JSON list. It refuses
#: (exit non-zero) when pip itself would be imported from the reviewed checkout, so that code never runs here.
PIP_CONFIG_PROBE = """\
import json, site, sys, sysconfig
from pathlib import Path
active = sys.argv[1]
checkout = Path(sys.argv[2]).resolve()
install = sysconfig.get_config_var('prefix') or sys.base_prefix
roots = [*site.getsitepackages([active, sys.base_prefix]), sysconfig.get_path('purelib')]
base_data = sysconfig.get_path('data', vars={'base': sys.base_prefix})
paths = [root for root in roots if root and (Path(root) / 'pip').is_dir()]
def trusted(path):
    path = Path(path)
    if path.absolute().is_relative_to(checkout) or path.resolve().is_relative_to(checkout):
        raise ValueError('pip configuration discovery would load code from the reviewed tree')

for root in paths:
    for child in ('', 'pip', 'pip/__init__.py', 'pip/_internal', 'pip/_internal/configuration.py', 'pip/_vendor'):
        trusted(Path(root) / child)
if not paths:
    import ensurepip
    wheel_root = Path(sysconfig.get_config_var('WHEEL_PKG_DIR') or Path(ensurepip.__file__).parent / '_bundled')
    paths = [str(path) for path in sorted(wheel_root.glob('pip-*.whl'), reverse=True)]
    for path in paths:
        trusted(path)
sys.path.extend(paths)
from pip._internal.configuration import get_configuration_files
files = set()
for sys.prefix in (active, sys.base_prefix, install):
    for sources in get_configuration_files().values():
        files.update(sources)
if sys.platform == 'darwin':
    for root in (base_data, sysconfig.get_path('data')):
        files.add(str(Path(root) / 'share' / 'pip' / 'pip.conf'))
print(json.dumps(sorted(files)))
"""


def pip_config_paths(output: str) -> list[Path]:
    """Read the JSON list :data:`PIP_CONFIG_PROBE` printed; raise ``ValueError`` unless every entry is an absolute path.

    Examples:
        >>> [path.as_posix() for path in pip_config_paths('["/etc/pip.conf"]')]
        ['/etc/pip.conf']
        >>> pip_config_paths('["pip.conf"]')
        Traceback (most recent call last):
        ...
        ValueError: pip did not report absolute configuration paths
    """
    paths = json.loads(output)
    if not isinstance(paths, list) or not all(isinstance(path, str) and _absolute(path) for path in paths):
        raise ValueError("pip did not report absolute configuration paths")
    return [Path(path) for path in paths]


#: The uv ``--show-settings`` block that holds the resolved index locations, and its closing ``no_index`` field. uv
#: names the field ``index_locations`` up to 0.13.12 and ``index_options`` from 0.13.13; only these two are read.
_UV_INDEX_LOCATIONS = re.compile(r"( *)(?:index_locations|index_options): IndexLocations \{")
_UV_GIVEN_URL = re.compile(r'( *)"([A-Za-z][A-Za-z0-9+.-]*://[^"\s]+)",')


def _uv_index_urls(lines: list[str], indent: str) -> list[str] | None:
    """Read exactly one given URL per complete, indented uv Index record."""
    urls: list[str] = []
    remaining = iter(lines)
    for line in remaining:
        if line != indent + "Index {":
            return None
        url = None
        for field in remaining:
            if field == indent + "},":
                break
            if not field.startswith(indent + "    "):
                return None
            name = field.lstrip(" ")
            if not name.startswith("given:"):
                continue
            padding = field[: -len(name)]
            if url is not None or name != "given: Some(":
                return None
            value = _UV_GIVEN_URL.fullmatch(next(remaining, ""))
            if not value or value[1] != padding + "    " or next(remaining, "") != padding + "),":
                return None
            url = value[2]
        else:
            return None
        if url is None:
            return None
        urls.append(url)
    return urls


def uv_index_routing(settings: str, default_index: str) -> list[str] | None:
    """Read uv's own effective index settings from ``uv ... --show-settings`` output.

    Returns ``[]`` when every resolved index is ``default_index`` and there are no flat (find-links) indexes and no
    ``--no-index``; otherwise the names of the routing fields (``indexes``, ``flat_index``, ``no_index``). Returns
    ``None`` when the output does not hold exactly one index-locations block in the shape this reader models, so an
    unknown uv version is refused with a named cause instead of being trusted.

    Examples:
        >>> block = '''    index_locations: IndexLocations {
        ...         indexes: [
        ...             Index {
        ...                 given: Some(
        ...                     "https://pypi.org/simple",
        ...                 ),
        ...             },
        ...         ],
        ...         flat_index: [],
        ...         no_index: false,
        ...     },'''
        >>> uv_index_routing(block, "https://pypi.org/simple")
        []
        >>> uv_index_routing(block.replace("pypi.org", "mirror.invalid"), "https://pypi.org/simple")
        ['indexes']
        >>> uv_index_routing(block.replace("index_locations:", "index_options:"), "https://pypi.org/simple")
        []
        >>> uv_index_routing("no settings here", "https://pypi.org/simple") is None
        True
    """
    lines = [line.rstrip() for line in settings.splitlines() if line.strip()]
    starts = [(number, match[1]) for number, line in enumerate(lines) if (match := _UV_INDEX_LOCATIONS.fullmatch(line))]
    if len(starts) != 1:
        return None
    start, indent = starts[0]
    field_indent = indent + "    "
    list_end = field_indent + "],"
    try:
        end = lines.index(indent + "},", start + 1)
        block = lines[start + 1 : end]
        if block[0] == field_indent + "indexes: [":
            index_end = block.index(list_end, 1)
            urls = _uv_index_urls(block[1:index_end], field_indent + "    ")
            flat_start = index_end + 1
        elif block[0] == field_indent + "indexes: [],":
            urls, flat_start = [], 1
        else:
            return None
        flat = block[flat_start] == field_indent + "flat_index: ["
        if flat:
            flat_end = block.index(list_end, flat_start + 1)
        elif block[flat_start] == field_indent + "flat_index: [],":
            flat_end = flat_start
        else:
            return None
    except (IndexError, ValueError):
        return None
    no_index = block[flat_end + 1 :]
    enabled = [field_indent + "no_index: true,"]
    if urls is None or no_index not in (enabled, [field_indent + "no_index: false,"]):
        return None
    routing = []
    if any(url.rstrip("/") != default_index.rstrip("/") for url in urls):
        routing.append("indexes")
    if flat:
        routing.append("flat_index")
    if no_index == enabled:
        routing.append("no_index")
    return routing
