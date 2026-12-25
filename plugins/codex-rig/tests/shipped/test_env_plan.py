"""The shared declaration reader reads requirements as the installer does and refuses what it cannot model.

Every provisioner and the contributor-code guard read requirement strings and requirements files through this one
module. A requirement whose name is followed by further name characters and no comparison operator must never be read as
that name, a requirements file must yield the lines, options and includes pip reads, and a source credential must never
reach a receipt. The Codex gate also keeps planning a plain default-index requirement the base declares.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from _modules import load_module_scoped
from packaging.requirements import InvalidRequirement, Requirement

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SHARED = PLUGIN_ROOT / "shared"


@pytest.fixture
def env_plan(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the canonical shared reader."""
    monkeypatch.syspath_prepend(str(SHARED))
    return load_module_scoped("env_plan_under_test", SHARED / "_env_plan.py", monkeypatch)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the gate provisioner with its sibling reader and guard importable."""
    monkeypatch.syspath_prepend(str(SHARED))
    return load_module_scoped("gate_env_provision_trusted_name", SHARED / "gate_env_provision.py", monkeypatch)


class _LenientRequirement:
    """Stand-in for an installer-side parser that accepts any text and keeps its first word as the name."""

    def __init__(self, text: str) -> None:
        """Keep the first word as the name and report no direct reference."""
        self.name = text.split()[0]
        self.url = None


@pytest.mark.parametrize(
    ("text", "name", "specifier", "url"),
    [
        pytest.param("requests==2.32.3", "requests", "==2.32.3", "", id="pinned"),
        pytest.param("Opencv_Python[Contrib] (>=4.8, <5)", "opencv-python", ">=4.8,<5", "", id="parenthesized-extras"),
        pytest.param("numpy ; python_version >= '3.10'", "numpy", "", "", id="marker-only"),
        pytest.param("demo @ git+https://example.invalid/d.git#subdirectory=b", "demo", "", "", id="direct-fragment"),
    ],
)
def test_requirement_grammar_reads_name_specifier_and_source(
    env_plan: ModuleType, text: str, name: str, specifier: str, url: str
) -> None:
    """A PEP 508 requirement keeps its name, its operator-led specifier and the whole direct URL with its fragment."""
    parsed = env_plan.parse_requirement(text)

    assert parsed is not None
    assert (parsed.name, parsed.specifier) == (name, specifier)
    assert parsed.url == (text.split("@", 1)[1].strip() if "@" in text else url)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("requests x", id="trailing-name-characters"),
        pytest.param("requests 2.32.3", id="operator-less-version"),
        pytest.param("requests ==2.32.3 x", id="trailing-word-after-clause"),
        pytest.param("requests[", id="unclosed-extras"),
        pytest.param("requests==1;", id="empty-marker"),
        pytest.param("requests @ https://a.invalid/x y", id="url-with-space"),
    ],
)
def test_requirement_with_trailing_name_characters_is_refused(env_plan: ModuleType, text: str) -> None:
    """Text that is not a name followed by an operator-led specifier is refused, never read as its leading name."""
    assert env_plan.parse_requirement(text) is None
    assert not env_plan.plain_requirement(text, "requests")


def test_installed_name_equals_trusted_name(env_plan: ModuleType) -> None:
    """Only the exact base-declared distribution, after normalization, passes the trust question."""
    assert env_plan.plain_requirement("Requests==2.32.3", "requests")
    assert not env_plan.plain_requirement("requests-x==2.32.3", "requests")
    assert not env_plan.plain_requirement("requests @ https://example.invalid/requests.whl", "requests")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(
            b"\xef\xbb\xbf--index-url https://p.invalid/simple\n", "--index-url https://p.invalid/simple\n", id="bom"
        ),
        pytest.param(b"# -*- coding: utf-8 -*-\nnumpy\n", "# -*- coding: utf-8 -*-\nnumpy\n", id="utf8-coding"),
        pytest.param(b"# -*- coding: latin-1 -*-\nnumpy\n", None, id="latin1-coding"),
        pytest.param(b"# coding=no-such-codec\nnumpy\n", None, id="unknown-coding"),
        pytest.param(b"numpy\xe9\n", None, id="not-utf8"),
        pytest.param(b"\xff\xfen\x00u\x00", None, id="utf16"),
        pytest.param(b"numpy\x00\n", None, id="nul"),
    ],
)
def test_requirements_file_decoded_as_pip_decodes_it(env_plan: ModuleType, data: bytes, expected: str | None) -> None:
    """A byte-order mark is stripped as pip strips it; an encoding pip would pick by host or version is refused."""
    assert env_plan.decode_requirements(data) == expected


def test_requirements_file_read_as_pip_reads_it(env_plan: ModuleType) -> None:
    """A continued line ending at a comment drops the comment, and quoted option tokens are read without quotes."""
    assert env_plan.logical_lines("requests==2.32.3 \\\n# pinned for CI\nidna\n") == ["requests==2.32.3", "idna"]
    assert env_plan.line_options("--pre '--index-url' \"https://p.invalid/simple\"") == [
        ("--pre", "neutral", ""),
        ("--index-url", "route", "https://p.invalid/simple"),
    ]
    assert env_plan.line_options("-r 'shared reqs.in'") == [("--requirement", "include", "shared reqs.in")]
    assert env_plan.line_options("--index-url 'unbalanced") == [("", "route", "")]


def test_provisioning_receipt_redacts_routing_credentials(env_plan: ModuleType) -> None:
    """User information in a source URL never survives into receipt or log text."""
    redacted = env_plan.redact_credentials("--extra-index-url https://user:token@index.invalid/simple")

    assert "token" not in redacted
    assert redacted == "--extra-index-url https://***@index.invalid/simple"


def test_redaction_preserves_diagnostics_without_url_credentials(env_plan: ModuleType) -> None:
    """Hide userinfo through the last at sign and known query secrets while retaining the source host."""
    output = (
        "fetch `https://alice:part1@part2@index.invalid/simple?format=zip&access_token=secret&%61pi-key=other#egg=demo`"
    )
    assert env_plan.redact_credentials(output) == (
        "fetch `https://***@index.invalid/simple?format=zip&access_token=***&%61pi-key=***#egg=demo`"
    )


def test_redaction_masks_query_value_containing_an_apostrophe(env_plan: ModuleType) -> None:
    """Mask the whole query value while preserving quotes around the diagnostic URL."""
    output = "fetch 'https://proxy.invalid/simple?token=part1'part2', retrying"
    assert env_plan.redact_credentials(output) == "fetch 'https://proxy.invalid/simple?token=***', retrying"


@pytest.mark.parametrize(
    "text",
    [
        "demo\u00a0==1",
        "demo>=1,\u00a0<2",
        "demo[\u2003extra]",
        "demo\u00a0; os_name == 'nt'",
        "demo;\u00a0os_name == 'nt'",
        "demo; os_name\u00a0== 'nt'",
    ],
)
def test_requirement_grammar_rejects_non_pep_508_whitespace(env_plan: ModuleType, text: str) -> None:
    """Match packaging's space and tab grammar at each requirement boundary."""
    with pytest.raises(InvalidRequirement):
        Requirement(text)
    assert env_plan.parse_requirement(text) is None


def test_requirement_marker_preserves_whitespace_inside_literals(env_plan: ModuleType) -> None:
    """Keep Unicode whitespace as data in a quoted marker value."""
    marker = "os_name == 'some\u00a0name'"
    assert env_plan.parse_requirement(f"demo; {marker}").marker == marker


@pytest.mark.parametrize(
    "suffix", ["zip", "whl", "tar", "tar.gz", "tgz", "tar.bz2", "tbz", "tar.xz", "txz", "tlz", "tar.lz", "tar.lzma"]
)
def test_archive_requirement_is_a_direct_reference(env_plan: ModuleType, suffix: str) -> None:
    """Treat pip archive paths with markers as direct references even when their spelling resembles a name."""
    filename = f"demo.{suffix}"
    name = env_plan.normalize_name(filename)
    assert env_plan.trust_verdict(f"{filename} ; os_name == 'nt'", name).cause == "direct-reference"
    assert env_plan.trust_verdict(f"{filename}[extra]", name).cause == "direct-reference"
    assert env_plan.trust_verdict(f"{filename}==1", name).trusted


def test_requirement_part_refuses_unmodeled_per_requirement_options(env_plan: ModuleType) -> None:
    """An unknown trailing option cannot declare the name that precedes it."""
    assert env_plan.requirement_part("demo --frobnicate") == ""


def test_build_constraint_is_a_route_in_pip_requirements(env_plan: ModuleType) -> None:
    """Treat a CLI-only build constraint as an unknown route in a pip requirements file."""
    assert env_plan.line_options("--build-constraint bounds.txt") == [("--build-constraint", "route", "")]


@pytest.mark.parametrize(
    "lenient", [pytest.param(False, id="installed-parser"), pytest.param(True, id="lenient-parser")]
)
def test_gate_never_renders_trailing_name_characters(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, lenient: bool
) -> None:
    """The gate refuses the probe even when the installer-side parser would accept it, and keeps plain pins."""
    if lenient:
        monkeypatch.setattr(gate, "Requirement", _LenientRequirement)
    if gate.Requirement is None:
        pytest.fail("the gate needs a PEP 508 parser to render a plain requirement")

    assert gate.requirement_text("requests", "x") is None
    assert gate.requirement_text("requests", "==2.32.3") == "requests==2.32.3"


def _git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` with a fixed identity and no user or system configuration."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def _gate_plan(gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head_dependency: str) -> dict:
    """Plan a gate environment for a base pinning ``requests`` and a head declaring ``head_dependency``."""
    for name in tuple(os.environ):
        if name.startswith(("UV_", "PIP_")):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE", "APPDATA", "PROGRAMDATA"):
        monkeypatch.setenv(name, str(home))
    for name, child in (("XDG_CONFIG_HOME", ".config"), ("XDG_CONFIG_DIRS", "system"), ("XDG_DATA_DIRS", "data")):
        monkeypatch.setenv(name, str(home / child))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    shas = []
    for dependency in ("requests==2.32.3", head_dependency):
        (repo / "pyproject.toml").write_text(
            f'[project]\nname = "demo"\nversion = "0"\ndependencies = ["{dependency}"]\n', encoding="utf-8"
        )
        _git(repo, "add", "pyproject.toml")
        _git(repo, "commit", "-qm", dependency, "--allow-empty")
        shas.append(_git(repo, "rev-parse", "HEAD").strip())
    env_root = tmp_path / "envs"
    env_root.mkdir(mode=0o700)
    arguments = SimpleNamespace(
        repo=repo, base=shas[0], head=shas[1], python=Path(sys.executable), env_root=env_root,
        group=[], extra=[], requirements=[], exclude=[],
    )  # fmt: skip
    return gate.build_plan(arguments, dict(os.environ))


@pytest.mark.parametrize(
    "lenient", [pytest.param(False, id="installed-parser"), pytest.param(True, id="lenient-parser")]
)
def test_gate_plan_never_installs_trailing_name_characters(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lenient: bool
) -> None:
    """Through the plan entry point the probe reaches neither the planned requirements nor any install command."""
    if lenient:
        monkeypatch.setattr(gate, "Requirement", _LenientRequirement)
    plan = _gate_plan(gate, tmp_path, monkeypatch, "requests x")

    assert plan["requirements"] == []
    assert not [command for command in plan["commands"] if command["id"] == "install"]


def test_gate_plan_keeps_plain_default_index_pin(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unchanged plain pin the base declares is still installed from the default index."""
    plan = _gate_plan(gate, tmp_path, monkeypatch, "requests==2.32.3")

    assert plan["blocked"] is None
    install = next(command for command in plan["commands"] if command["id"] == "install")
    assert install["argv"][-1] == "requests==2.32.3"


def _uv_settings(indexes: list[str], flat: str = "[]", no_index: str = "false") -> str:
    """Render the index-locations block of ``uv --show-settings`` output for the given resolved indexes."""
    entries = "".join(
        f'                Index {{\n                    given: Some(\n                        "{url}",\n                    ),\n                }},\n'
        for url in indexes
    )
    return (
        "    settings: PipSettings {\n        index_locations: IndexLocations {\n            indexes: [\n"
        f"{entries}            ],\n            flat_index: {flat},\n            no_index: {no_index},\n        }},\n"
    )


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param(_uv_settings(["https://pypi.org/simple"]), [], id="default-index-only"),
        pytest.param(_uv_settings([]), [], id="no-index-entries"),
        pytest.param(_uv_settings([]).replace("indexes: [\n            ],", "indexes: [],"), [], id="uv-empty-list"),
        pytest.param(_uv_settings(["https://mirror.invalid/simple"]), ["indexes"], id="private-index"),
        pytest.param(
            _uv_settings(["https://pypi.org/simple", "https://mirror.invalid/simple"]), ["indexes"], id="extra-index"
        ),
        pytest.param(
            _uv_settings([], flat="[\n                FlatIndex,\n            ]"), ["flat_index"], id="find-links"
        ),
        pytest.param(_uv_settings([], no_index="true"), ["no_index"], id="no-index"),
        pytest.param(
            _uv_settings(["https://pypi.org/simple"]).replace(
                'given: Some(\n                        "https://pypi.org/simple",\n                    ),',
                "given: None,",
            ),
            None,
            id="index-without-given-url",
        ),
        pytest.param(
            _uv_settings([]).replace(
                "indexes: [\n            ],", 'indexes: [Index { given: Some("https://mirror.invalid/simple") }],'
            ),
            None,
            id="inline-index-entry",
        ),
        pytest.param(
            _uv_settings([]).replace("indexes: [", "indexes: [\n                OtherIndex("),
            None,
            id="unknown-index-entry",
        ),
        pytest.param(
            _uv_settings(["https://pypi.org/simple"]).replace("given: Some(", "unknown: Some("),
            None,
            id="default-url-under-unrecognized-field",
        ),
        pytest.param(
            _uv_settings(["https://pypi.org/simple"]).replace("            ],", "                },"),
            None,
            id="missing-index-list-closure",
        ),
        pytest.param(_uv_settings([]) * 2, None, id="two-blocks"),
        pytest.param("error: unexpected argument '--show-settings'\n", None, id="unknown-uv-output"),
        pytest.param(
            _uv_settings(["https://pypi.org/simple"]).replace("index_locations:", "index_options:"),
            [],
            id="renamed-field-default-index",
        ),
        pytest.param(
            _uv_settings(["https://mirror.invalid/simple"]).replace("index_locations:", "index_options:"),
            ["indexes"],
            id="renamed-field-private-index",
        ),
        pytest.param(
            _uv_settings([], flat="[\n                FlatIndex,\n            ]").replace(
                "index_locations:", "index_options:"
            ),
            ["flat_index"],
            id="renamed-field-find-links",
        ),
        pytest.param(
            _uv_settings([], no_index="true").replace("index_locations:", "index_options:"),
            ["no_index"],
            id="renamed-field-no-index",
        ),
        pytest.param(_uv_settings([]).replace("index_locations:", "index_settings:"), None, id="unknown-field-name"),
        pytest.param(
            _uv_settings([]) + _uv_settings([]).replace("index_locations:", "index_options:"),
            None,
            id="both-field-names",
        ),
    ],
)
def test_uv_effective_configuration_reads_only_the_default_index(
    env_plan: ModuleType, settings: str, expected: list[str] | None
) -> None:
    """Uv's resolved indexes pass only when every one is the default index; an unreadable report is undetermined."""
    assert env_plan.uv_index_routing(settings, "https://pypi.org/simple") == expected


def test_uv_probe_runs_the_install_step_exactly(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings probe receives the install command's argv and environment, so it reports what install would use."""
    calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(gate, "find_on_path", lambda name: str(tmp_path / "uv") if name == "uv" else None)
    monkeypatch.setattr(gate, "_uv_effective_routing", lambda argv, env: calls.append((argv, env)))
    plan = _gate_plan(gate, tmp_path, monkeypatch, "requests==2.32.3")

    install = next(command for command in plan["commands"] if command["id"] == "install")
    assert calls == [(install["argv"], gate.installer_environment(dict(os.environ), install["env"]))]


def test_unknown_uv_index_layout_reports_named_cause(gate: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate translates an unrecognized successful uv probe into an undetermined configuration."""
    settings = _uv_settings([]).replace("indexes: [\n            ],", "indexes: OtherLayout,")
    result = subprocess.CompletedProcess([], 0, stdout=settings)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    assert gate._uv_effective_routing(["uv"], {}) == "uv effective configuration undetermined"


@pytest.mark.parametrize(
    "detail",
    ["uv effective configuration: indexes", "uv effective configuration undetermined"],
    ids=["uv-routes", "uv-undetermined"],
)
def test_uv_effective_configuration_refuses_with_named_cause(
    gate: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    """A uv that would route the install, or whose settings cannot be read, blocks the plan before any install runs."""
    monkeypatch.setattr(gate, "find_on_path", lambda name: str(tmp_path / "uv") if name == "uv" else None)
    monkeypatch.setattr(gate, "_uv_effective_routing", lambda argv, env: detail)
    plan = _gate_plan(gate, tmp_path, monkeypatch, "requests==2.32.3")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": detail}
    assert plan["requirements"] == []
    assert not [command for command in plan["commands"] if command["id"] == "install"]
