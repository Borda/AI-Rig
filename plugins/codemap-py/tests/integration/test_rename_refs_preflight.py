"""Execute rename skill recipes against source files and saved structural answers."""

from __future__ import annotations

import json
import os
import runpy
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from _codemap_shell_plugin import render_shell
from _host_skips import needs_git_and_bash, skip_file_symlink_unavailable

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "claude-skills/rename-refs/SKILL.md"
_SYMBOL = _SKILL.parent / "modes/symbol.md"


def _block(path: Path, marker: str) -> str:
    """Extract a fenced recipe by a distinctive line without depending on prose wrapping."""
    current: list[str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() == "```bash":
            current = []
        elif line.strip() == "```" and current is not None:
            result = "\n".join(current)
            if marker in result:
                return result
            current = None
        elif current is not None:
            current.append(line)
    raise AssertionError(f"Recipe not found: {marker}")


@pytest.fixture
def recipe_env(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """Provide isolated sources and sentinels without writing any Git state."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "subdir").mkdir()
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    env = {
        **os.environ,
        "TMPDIR": str(sentinels),
        "CLAUDE_CODE_SESSION_ID": "recipe",
        "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        "RENAME_TEST_ROOT": str(root),
        "CODEMAP_INDEX_DIR": str(tmp_path / "indexes"),
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), str(_PLUGIN / "bin"), os.environ.get("PATH", ""))),
    }
    return root, sentinels, env


def _save(sentinels: Path, values: dict[str, object], project: str = "proj") -> None:
    """Write the exact sentinel values consumed by a recipe."""
    for key, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value)
        (sentinels / f"codemap-{project}-{key}-recipe").write_text(text + "\n", encoding="utf-8")


def _run(recipe: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Supply only Git's root lookup while keeping query and reference helpers real."""
    recipe = recipe.replace("git rev-parse --show-toplevel", "printf '%s\\n' \"$RENAME_TEST_ROOT\"")
    return subprocess.run(
        ["bash", "-c", render_shell(recipe, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "codemap-py")],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("symbol_type", ["function", "class", "method"])
def test_wrapper_recipe_prints_generated_alias(recipe_env, symbol_type: str) -> None:
    """The recipe exposes the real generator's decorator, version values and import line."""
    root, sentinels, env = recipe_env
    _save(
        sentinels,
        {
            "rename-DEPRECATE": "true",
            "sym-type": symbol_type,
            "rename-OLD_NAME": "Old",
            "rename-NEW_NAME": "New",
            "rename-SINCE_VER": "1.2",
            "rename-REMOVED_IN_VER": "2.0",
        },
    )

    result = _run(_block(_SYMBOL, "DEPRECATION_CODE=$("), env, root)

    assert result.returncode == 0, result.stderr
    assert "from deprecate import deprecated" in result.stdout
    assert "target=New" in result.stdout
    assert 'deprecated_in="1.2"' in result.stdout
    assert 'remove_in="2.0"' in result.stdout
    assert "def Old(" in result.stdout or "class Old: ..." in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_module_overloads_ignore_previous_method_range(recipe_env) -> None:
    """Only a method selection can consume a class range."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_bytes(b"@overload\ndef old(): ...\n")
    _save(sentinels, {"sym-qname": "old", "rename-OLD_NAME": "old", "sym-path": "provider.py", "cls-range": "4 9"})
    result = _run(_block(_SYMBOL, "--kind overload"), env, root)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "provider.py:2:def old(): ...\n"


@needs_git_and_bash
@pytest.mark.integration
def test_importer_batch_streams_ancestor_queries(recipe_env) -> None:
    """Batch size can exceed a single argument even when the module fits in a path."""
    root, sentinels, env = recipe_env
    module = ".".join(["m" * 38] * 90)
    _save(sentinels, {"sym-module": module, "rename-OLD_NAME": "old"})
    lines = _block(_SKILL, "REF_SITES=").splitlines()
    writer = next(line for line in lines if "ref-batch-in-" in line and "write_sentinel.py" in line)
    result = _run("\n".join(lines[: lines.index(writer) + 1]), env, root)
    assert result.returncode == 0, result.stderr
    batch = json.loads((sentinels / "codemap-proj-ref-batch-in-recipe").read_bytes())
    assert [item["args"][0] for item in batch[1:]] == [".".join(module.split(".")[:n]) for n in range(90, 0, -1)]
    assert writer.partition("|")[2].strip().endswith(" - || exit $?")


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("bounded", [False, True])
def test_overload_recipe_finds_definition_lines(recipe_env, bounded: bool) -> None:
    """Overload discovery covers the renamed method's class in the file and its stub, by range or by class name."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text(
        "class Other:\n    @overload\n    def old(self): ...\nclass Selected:\n"
        "    @overload\n    def old(self, x: int): ...\n    @typing.overload\n"
        "    def old(self, x: str): ...\n    def old(self, x): return x\n",
        encoding="utf-8",
    )
    (root / "provider.pyi").write_text(
        "class Other:\n    @overload\n    def old(self): ...\nclass Selected:\n    @overload\n    def old(x: int): ...\n",
        encoding="utf-8",
    )
    _save(
        sentinels,
        {
            "rename-OLD_REF": "old",
            "sym-qname": "Selected.old",
            "rename-OLD_NAME": "old",
            "sym-path": "provider.py",
            "cls-range": "4 9" if bounded else "",
        },
    )

    result = _run(_block(_SYMBOL, "--kind overload"), env, root)

    assert result.returncode == 0, result.stderr
    assert "provider.py:6:    def old(self, x: int): ..." in result.stdout
    assert "provider.py:8:    def old(self, x: str): ..." in result.stdout
    assert "provider.pyi:6:    def old(x: int): ..." in result.stdout
    assert ":3:    def old(self): ..." not in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("bounded", [False, True])
def test_property_recipe_finds_setter_and_deleter_lines(recipe_env, bounded: bool) -> None:
    """Descriptor discovery reports the class's setter and deleter lines, by range or by class name, never others'."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text(
        "class Other:\n    @old.setter\n    def old(self, v): ...\nclass Selected:\n"
        "    def old(self): ...\n    @old.setter\n    def old(self, v): ...\n    @old.deleter\n    def old(self): ...\n",
        encoding="utf-8",
    )
    _save(
        sentinels,
        {
            "rename-OLD_REF": "old",
            "sym-qname": "Selected.old",
            "rename-OLD_NAME": "old",
            "sym-path": "provider.py",
            "cls-range": "4 9" if bounded else "",
        },
    )

    result = _run(_block(_SYMBOL, "--kind property"), env, root)

    assert result.returncode == 0, result.stderr
    assert "provider.py:6:    @old.setter" in result.stdout
    assert "provider.py:8:    @old.deleter" in result.stdout
    assert "provider.py:2:    @old.setter" not in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["property", "overload"])
def test_decorated_recipes_stop_on_missing_definition_path(recipe_env, kind: str) -> None:
    """Without the definition-file sentinel both recipes print the routed stop and never search."""
    root, sentinels, env = recipe_env
    _save(sentinels, {"rename-OLD_NAME": "old"})

    result = _run(_block(_SYMBOL, f"--kind {kind}"), env, root)

    assert result.returncode == 1
    assert "! BLOCKED \u2014 sym-path sentinel missing" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["discovery", "delete-guard", "residual"])
def test_reference_recipes_search_from_repository_root(recipe_env, kind: str) -> None:
    """A run from a subdirectory still sees root-relative providers and non-call imports elsewhere."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text("def old(): pass\n", encoding="utf-8")
    (root / "consumer.py").write_text("from provider import old\ncallback = old\n", encoding="utf-8")
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "rename-OLD_NAME": "old",
            "sym-module": "provider",
            "sym-path": "provider.py",
            "sym-type": "function",
            "rdeps-json": {"called_by": []},
            "find-symbol-json": {"matches": [{"path": "provider.py"}]},
            "ref-batch-json": {
                "batch": [
                    {
                        "ok": True,
                        "cmd": "list",
                        "result": {
                            "modules": [
                                {"name": "provider", "path": "provider.py"},
                                {"name": "consumer", "path": "consumer.py"},
                            ]
                        },
                    },
                    {"ok": True, "cmd": "rdeps", "result": {"module": "provider", "imported_by": ["consumer"]}},
                ]
            },
        },
    )
    markers = {"discovery": "REF_SITES=", "delete-guard": "grep -rnw", "residual": "printf 'RESIDUAL_COUNT="}
    recipe = _block(_SKILL, markers[kind])
    # Discovery's saved query answers are the input boundary; the reference helper stays real.
    recipe = "\n".join(
        line for line in recipe.splitlines() if "codemap-py query" not in line and '"$_BATCH_JSON"' not in line
    )

    result = _run(recipe, env, root / "subdir")

    assert result.returncode == 0, result.stderr
    assert "consumer.py:1:from provider import old" in result.stdout
    assert "consumer.py:2:callback = old" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("reference", ["old", "Selected.old"])
def test_decorators_follow_selected_file_and_scope(recipe_env, reference: str) -> None:
    """Duplicate class names and bare arguments retain the selected method's source and stub scope."""
    root, sentinels, env = recipe_env
    (root / "second.py").write_bytes(
        b"@overload\ndef old(): ...\nclass Selected:\n    @property\n    def old(self): ...\n"
        b"    @old.setter\n    def old(self, value): ...\n"
        b"    @overload\n    def old(self): ...\n"
    )
    (root / "second.pyi").write_bytes(b"class Selected:\n    @overload\n    def old(self): ...\n")
    _save(
        sentinels,
        {"rename-OLD_REF": reference, "rename-OLD_NAME": "old", "sym-path": "second.py", "sym-qname": "Selected.old"},
    )
    match = {"type": "class", "qualified_name": "Selected"}
    env["CLASS_QUERY"] = json.dumps(
        {
            "matches": [
                {**match, "path": "first.py", "start_line": 1, "end_line": 12},
                {**match, "path": "second.py", "start_line": 3, "end_line": 9},
            ]
        }
    )
    query = 'codemap-py() { printf "%s\\n" "$CLASS_QUERY"; }\n'
    bound = _run(query + _block(_SYMBOL, "class-range --input"), env, root)
    assert bound.returncode == 0, bound.stderr
    descriptor = _run(_block(_SYMBOL, "--kind property"), env, root)
    overload = _run(_block(_SYMBOL, "--kind overload"), env, root)
    assert descriptor.returncode == 0, descriptor.stderr
    assert descriptor.stdout.splitlines() == ["second.py:6:    @old.setter"]
    assert overload.returncode == 0, overload.stderr
    assert overload.stdout.splitlines() == ["second.py:9:    def old(self): ...", "second.pyi:3:    def old(self): ..."]
    assert (sentinels / "codemap-proj-cls-range-recipe").read_bytes() == b"3 9\n"


@needs_git_and_bash
@pytest.mark.integration
def test_preflight_saves_all_caller_ranges_before_apply(recipe_env) -> None:
    """A real symbols query resolves two callers and saves their source ranges before mutation."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text(
        "from provider import old\n\ndef first():\n    old()\n\ndef second():\n    old()\n", encoding="utf-8"
    )
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "sym-module": "provider",
            "sym-qname": "old",
            "rdeps-json": {
                "qname": "provider::old",
                "resolved_qname": "provider::old",
                "called_by": [
                    {"caller": "consumer::first", "module": "consumer", "path": "consumer.py"},
                    {"caller": "consumer::second", "module": "consumer", "path": "consumer.py"},
                ],
                "count": 2,
            },
        },
    )

    result = _run(_block(_SKILL, "rename_caller_preflight.py"), env, root / "subdir")

    assert result.returncode == 0, result.stderr
    rows = json.loads((sentinels / "codemap-proj-caller-ranges-recipe").read_text(encoding="utf-8"))
    assert [(row["caller"], row["path"], row["start_line"], row["end_line"]) for row in rows] == [
        ("consumer::first", "consumer.py", 3, 4),
        ("consumer::second", "consumer.py", 6, 7),
    ]
    assert rows[1]["source"] == "def second():\n    old()"


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "source",
    [
        "def other(): pass\n",
        "class C:\n    @property\n    def old(self): ...\n    @old.setter\n    def old(self, value): ...\n",
    ],
)
def test_preflight_rejects_missing_or_ambiguous_callers(recipe_env, source: str) -> None:
    """An unresolved caller cannot leave an old preflight sentinel eligible for apply."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text(source, encoding="utf-8")
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "sym-module": "provider",
            "sym-qname": "old",
            "caller-ranges": "stale",
            "rdeps-json": {
                "qname": "provider::old",
                "called_by": [{"caller": "consumer::C.old", "module": "consumer", "path": "consumer.py"}],
                "count": 1,
            },
        },
    )

    result = _run(_block(_SKILL, "rename_caller_preflight.py"), env, root)

    assert result.returncode != 0
    assert not (sentinels / "codemap-proj-caller-ranges-recipe").exists()
    assert "consumer::C.old" in result.stderr


@needs_git_and_bash
@pytest.mark.integration
def test_module_residual_recipe_includes_string_imports_and_config(recipe_env) -> None:
    """The module residual search reports dotted string targets beyond static import edges."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text(
        'importlib.import_module("pkg.old")\nmock.patch("pkg.old.fn")\n', encoding="utf-8"
    )
    (root / "pyproject.toml").write_text('target = "pkg.old:main"\n', encoding="utf-8")
    (root / "guide.rst").write_text(":mod:`pkg.old`\n", encoding="utf-8")
    _save(sentinels, {"rename-OLD_REF": "pkg.old", "rename-SUBCOMMAND": "module"})

    result = _run(_block(_SKILL, "MODULE_RESIDUAL_COUNT="), env, root / "subdir")

    assert result.returncode == 0, result.stderr
    assert "MODULE_RESIDUAL_COUNT=4" in result.stdout
    assert 'consumer.py:1:importlib.import_module("pkg.old")' in result.stdout
    assert 'consumer.py:2:mock.patch("pkg.old.fn")' in result.stdout
    assert 'pyproject.toml:1:target = "pkg.old:main"' in result.stdout
    assert "guide.rst:1::mod:`pkg.old`" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_module_residual_recipe_accepts_no_hits(recipe_env) -> None:
    """Grep's no-match exit is a completed search rather than unavailable verification."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text('importlib.import_module("pkg.new")\n', encoding="utf-8")
    _save(sentinels, {"rename-OLD_REF": "pkg.old", "rename-SUBCOMMAND": "module"})

    result = _run(_block(_SKILL, "MODULE_RESIDUAL_COUNT="), env, root)

    assert result.returncode == 0, result.stderr
    assert "MODULE_RESIDUAL_COUNT=0" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_project_validation_leaves_missing_index_to_query_preparation(recipe_env) -> None:
    """Project validation accepts Python sources before the canonical index exists."""
    root, _, env = recipe_env
    (root / "provider.py").write_text("def old(): pass\n", encoding="utf-8")

    recipe = _block(_SKILL, "resolve_index_env.py").replace("$ARGUMENTS", "symbol old new")

    result = _run(recipe, env, root)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "scan-codebase first" not in result.stdout
    assert not list(Path(env["CODEMAP_INDEX_DIR"]).glob("*.json"))


@needs_git_and_bash
@pytest.mark.integration
def test_fifth_candidate_is_reachable_through_saved_index(recipe_env) -> None:
    """Candidate selection exposes free-text indices and narrows the saved fifth match without re-querying."""
    root, sentinels, env = recipe_env
    candidates = [{"qualified_name": "old", "module": f"module_{i}", "path": f"module_{i}.py"} for i in range(6)]
    _save(sentinels, {"find-symbol-json": {"matches": candidates}})
    prompt = next(line for line in _SKILL.read_text(encoding="utf-8").splitlines() if line.startswith("- Multiple →"))
    recipe = _block(_SKILL, "CHOSEN_IDX=").replace("<0-based index of the match selected via AskUserQuestion>", "4")

    result = _run(recipe, env, root)

    assert "free-text answer" in prompt
    assert "any in-range index" in prompt
    assert "Abort — keep code unchanged" in prompt
    assert "Select another index" not in prompt
    assert result.returncode == 0, result.stderr
    answer = json.loads((sentinels / "codemap-proj-find-symbol-json-recipe").read_text(encoding="utf-8"))
    assert answer["matches"] == [candidates[4]]


@needs_git_and_bash
@pytest.mark.integration
def test_symbol_residual_preserves_non_git_project_support(recipe_env) -> None:
    """A symbol rename can still verify Python sources when no Git root exists."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text("callback = old\n", encoding="utf-8")
    project = subprocess.run(
        [
            "bash",
            "-c",
            render_shell(
                "git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo cm",
                _PLUGIN,
                "codemap-py",
            ),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    _save(sentinels, {"rename-SUBCOMMAND": "symbol", "rename-OLD_NAME": "old", "sym-type": "function"}, project=project)

    result = subprocess.run(
        [
            "bash",
            "-c",
            render_shell(
                _block(_SKILL, "printf 'RESIDUAL_COUNT="),
                Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))),
                "codemap-py",
            ),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "consumer.py:1:callback = old" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_module_residual_excludes_new_names_caches_and_history(recipe_env) -> None:
    """Longer module names and historical text do not block a completed migration."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text("import pkg.old_v2\nimport pkg.old_extra\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text("Moved pkg.old\n", encoding="utf-8")
    (root / ".reports").mkdir()
    (root / ".reports" / "note.md").write_text("pkg.old\n", encoding="utf-8")
    (root / ".tox").mkdir()
    (root / ".tox" / "cached.py").write_text("import pkg.old\n", encoding="utf-8")
    _save(sentinels, {"rename-SUBCOMMAND": "module", "rename-OLD_REF": "pkg.old", "rename-NEW_REF": "pkg.old_v2"})

    result = _run(_block(_SKILL, "MODULE_RESIDUAL_COUNT="), env, root)

    assert result.returncode == 0, result.stderr
    assert "MODULE_RESIDUAL_COUNT=0" in result.stdout
    assert "MODULE_HISTORY_ADVISORY=" in result.stdout
    assert "CHANGELOG.md:1:Moved pkg.old" in result.stdout
    assert "cached.py" not in result.stdout
    assert "note.md" not in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("filename", ["history.py", "changes.py", "changelog_helpers.py"])
def test_module_residual_does_not_classify_python_consumers_as_history(recipe_env, filename) -> None:
    """History-like Python module names remain current consumers whose old imports block completion."""
    root, sentinels, env = recipe_env
    (root / filename).write_text("import pkg.old\n", encoding="utf-8")
    _save(sentinels, {"rename-SUBCOMMAND": "module", "rename-OLD_REF": "pkg.old", "rename-NEW_REF": "pkg.new"})

    result = _run(_block(_SKILL, "MODULE_RESIDUAL_COUNT="), env, root)

    assert result.returncode == 0, result.stderr
    assert "MODULE_RESIDUAL_COUNT=1" in result.stdout
    assert "MODULE_HISTORY_ADVISORY=0" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "marker", ["REF_SITES=", "printf 'RESIDUAL_COUNT=", "--kind all-exports", "--kind sphinx-symbol"]
)
def test_reference_recipes_preserve_invoking_directory(recipe_env, marker: str) -> None:
    """Reference scans find root files without changing the invoking shell's working directory."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text("old()\n", encoding="utf-8")
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "rename-OLD_NAME": "old",
            "sym-module": "consumer",
            "sym-path": "consumer.py",
            "sym-type": "function",
            "rdeps-json": {"called_by": []},
            "find-symbol-json": {"matches": [{"path": "consumer.py"}]},
            "ref-batch-json": {},
        },
    )
    path = _SYMBOL if marker.startswith("--kind") else _SKILL
    recipe = "\n".join(line for line in _block(path, marker).splitlines() if not line.startswith("codemap-py query"))

    result = _run(recipe + '\nprintf "FINAL_CWD=%s\\n" "$PWD"', env, root / "subdir")

    assert result.returncode == 0, result.stderr
    assert f"FINAL_CWD={root / 'subdir'}" in result.stdout


def _comparison_python() -> str:
    """Extract the new-target comparison recipe's Python body."""
    recipe = _block(_SKILL, "MATCHED_IDENTITIES=").splitlines()
    start = next(i for i, line in enumerate(recipe) if "<<'PY'" in line)
    return "\n".join(recipe[start + 1 : recipe.index("PY", start)])


def _compare_symbol(
    recipe_env, monkeypatch, *, before, after, exhaustive="false", on_query=None, qualified="old"
) -> None:
    """Run the shipped identity comparison with controlled external query JSON.

    ``on_query`` runs when the recipe calls the query, after its stale-output removal and before it publishes.
    """
    root, sentinels, _ = recipe_env
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "rename-OLD_REF": "old",
            "rename-NEW_REF": "new",
            "rename-REMOVE_IF_ZERO": "false",
            "sym-module": "provider",
            "sym-qname": qualified,
            "rename-EXHAUSTIVE": exhaustive,
            "caller-ranges": before,
            "rdeps-json": {"called_by": before, "count": len(before)},
        },
    )
    monkeypatch.setattr(sys, "argv", ["-", str(sentinels / "codemap-proj"), "recipe", str(root), str(_PLUGIN / "bin")])
    monkeypatch.setattr(sys, "path", list(sys.path))  # the recipe prepends its bin directory

    def answer(*_args, **_kwargs) -> subprocess.CompletedProcess[str]:
        """Return the controlled query answer, first running the caller's hook."""
        if on_query is not None:
            on_query()
        return subprocess.CompletedProcess([], 0, json.dumps(after), "")

    with (
        mock.patch("codemap_py._process.find_on_path", return_value="codemap-py.cmd", autospec=True),
        mock.patch("codemap_py._process.run_text", side_effect=answer, autospec=True),
    ):
        recipe = sentinels / "compare.py"
        recipe.write_text(_comparison_python(), encoding="utf-8")
        runpy.run_path(str(recipe))


def _plant(kind: str, target: Path, victim: Path) -> None:
    """Put a symbolic or hard link to ``victim`` at ``target``, the entry a plain text write would follow."""
    if kind == "symlink":
        target.symlink_to(victim)
    else:
        os.link(victim, target)


_LINK_KINDS = [
    pytest.param("symlink", marks=skip_file_symlink_unavailable, id="symlink"),
    pytest.param("hardlink", id="hardlink"),
]


def _published_beside(target: Path, victim: Path) -> str:
    """Return the target's text after checking the victim kept its bytes and the target is a fresh regular file."""
    assert victim.read_text(encoding="utf-8") == "victim\n"
    assert not target.is_symlink()
    status = target.lstat()
    assert stat.S_ISREG(status.st_mode)
    assert status.st_nlink == 1
    return target.read_bytes().decode("utf-8")


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("kind", _LINK_KINDS)
@pytest.mark.parametrize(
    ("source", "placeholder", "name", "path"),
    [
        pytest.param(_SKILL, "<exact path just edited or moved>", "edited-files", "pkg/my file.py", id="edited-path"),
        pytest.param(_SYMBOL, "<caller_path>", "processed-import-files", "pkg/my file.py", id="import-path"),
        pytest.param(_SYMBOL, "<caller_path>", "processed-import-files", "victim", id="linked-false-duplicate"),
    ],
)
def test_recorded_path_replaces_link_without_copying_target(
    recipe_env, tmp_path, kind, source, placeholder, name, path
) -> None:
    """A planted link is replaced, never written through; only a hard link to the user's own file keeps its records."""
    root, sentinels, env = recipe_env
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"victim\n")
    target = sentinels / f"codemap-proj-{name}-recipe"
    _plant(kind, target, victim)
    recipe = _block(source, placeholder).replace(placeholder, path)
    result = _run(recipe, env, root)
    assert result.returncode == 0, result.stderr
    kept = "victim\n" if kind == "hardlink" and path != "victim" else ""
    assert _published_beside(target, victim) == kept + path + "\n"


@needs_git_and_bash
@pytest.mark.integration
def test_repeated_import_skips_append_without_failing(recipe_env) -> None:
    """A second caller in one file leaves the recorded list intact and allows the loop to continue."""
    root, sentinels, env = recipe_env
    target = sentinels / "codemap-proj-processed-import-files-recipe"
    target.write_bytes(b"first.py\ncaller.py\n")
    recipe = _block(_SYMBOL, 'TARGET_FILE="<caller_path>"').replace("<caller_path>", "caller.py")
    result = _run(recipe, env, root)
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == b"first.py\ncaller.py\n"


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("kind", _LINK_KINDS)
def test_module_residual_replaces_planted_link_without_writing_through(recipe_env, tmp_path, kind) -> None:
    """A link left at the residual file name is replaced; the file it points to keeps its content."""
    root, sentinels, env = recipe_env
    (root / "consumer.py").write_text("import pkg.old\n", encoding="utf-8")
    _save(sentinels, {"rename-SUBCOMMAND": "module", "rename-OLD_REF": "pkg.old", "rename-NEW_REF": "pkg.new"})
    victim = tmp_path / "victim.txt"
    victim.write_text("victim\n", encoding="utf-8")
    target = sentinels / "codemap-proj-module-residual-recipe"
    _plant(kind, target, victim)

    result = _run(_block(_SKILL, "MODULE_RESIDUAL_COUNT="), env, root)

    assert result.returncode == 0, result.stderr
    assert "MODULE_RESIDUAL_COUNT=1" in result.stdout
    published = _published_beside(target, victim)
    assert published.endswith("consumer.py:1:import pkg.old\n")
    assert published.count("\n") == 1


@pytest.mark.parametrize("kind", _LINK_KINDS)
def test_identity_comparison_replaces_link_planted_before_publish(recipe_env, monkeypatch, tmp_path, kind) -> None:
    """A link that appears at the output name while the query runs is replaced, never written through."""
    _, sentinels, _ = recipe_env
    victim = tmp_path / "victim.txt"
    victim.write_text("victim\n", encoding="utf-8")
    target = sentinels / "codemap-proj-new-rdeps-json-recipe"
    before = [{"caller": "consumer::use", "path": "consumer.py"}]
    after = {"called_by": before, "count": 1, "index": {}}

    _compare_symbol(recipe_env, monkeypatch, before=before, after=after, on_query=lambda: _plant(kind, target, victim))

    assert _published_beside(target, victim) == json.dumps(after) + "\n"


def test_identity_comparison_rejects_same_count_wrong_caller(recipe_env, monkeypatch, capsys) -> None:
    """Equal reverse-call counts cannot conceal a missing caller replaced by another identity."""
    before = [{"caller": "consumer::use", "path": "consumer.py"}]
    after = {"called_by": [{"caller": "consumer::other", "path": "consumer.py"}], "count": 1, "index": {}}

    with pytest.raises(SystemExit, match=r"!.*identity"):
        _compare_symbol(recipe_env, monkeypatch, before=before, after=after)

    output = capsys.readouterr().out
    assert 'MISSING_IDENTITIES=[["consumer::use", "consumer.py"]]' in output
    assert 'EXTRA_IDENTITIES=[["consumer::other", "consumer.py"]]' in output


def test_identity_comparison_accepts_matching_nonexhaustive_coverage(recipe_env, monkeypatch, capsys) -> None:
    """An initially non-exhaustive rename still verifies matching known consumers."""
    before = [{"caller": "consumer::use", "path": "consumer.py"}]
    after = {"called_by": before, "count": 1, "index": {"query_complete": False, "stale": False}}

    _compare_symbol(recipe_env, monkeypatch, before=before, after=after)

    assert "⚠ Index non-exhaustive" in capsys.readouterr().out


def test_identity_comparison_rejects_coverage_regression(recipe_env, monkeypatch) -> None:
    """An initially exhaustive rename cannot pass after losing coverage."""
    before = [{"caller": "consumer::use", "path": "consumer.py"}]
    after = {"called_by": before, "count": 1, "index": {"query_complete": False, "stale": False}}

    with pytest.raises(SystemExit, match=r"!.*coverage"):
        _compare_symbol(recipe_env, monkeypatch, before=before, after=after, exhaustive="true")


def test_identity_comparison_transforms_only_provider_prefix(recipe_env, monkeypatch, capsys) -> None:
    """Recursive provider callers and nested members transform while neighboring names retain identity."""
    before = [
        {"caller": "provider::old.inner", "path": "provider.py"},
        {"caller": "provider::older", "path": "provider.py"},
        {"caller": "other::old", "path": "other.py"},
    ]
    after = {
        "called_by": [{**before[0], "caller": "provider::new.inner"}, *before[1:]],
        "count": 3,
        "index": {"query_complete": True, "stale": False},
    }

    _compare_symbol(recipe_env, monkeypatch, before=before, after=after, exhaustive="true")

    assert "MISSING_IDENTITIES=[]" in capsys.readouterr().out
    _, sentinels, _ = recipe_env
    assert json.loads((sentinels / "codemap-proj-new-rdeps-json-recipe").read_text()) == after


def test_identity_comparison_accepts_renamed_override(recipe_env, monkeypatch, capsys) -> None:
    """A subclass override renamed with its base method still matches, and is listed for review.

    ``Child.old`` calls ``super().old()``. Renaming both leaves the caller in place under its new name.
    """
    before = [
        {"caller": "shapes::Child.old", "path": "shapes.py"},
        {"caller": "shapes::go", "path": "shapes.py"},
    ]
    after = {"called_by": [{**before[0], "caller": "shapes::Child.new"}, before[1]], "count": 2, "index": {}}

    _compare_symbol(recipe_env, monkeypatch, before=before, after=after, qualified="Base.old")

    output = capsys.readouterr().out
    assert "MISSING_IDENTITIES=[]" in output
    assert 'RENAMED_OVERRIDES=[["shapes::Child.old", "shapes::Child.new", "shapes.py"]]' in output


@pytest.mark.parametrize(
    ("qualified", "caller", "moved"),
    [
        pytest.param("Base.old", "shapes::Child.old", "shapes::Child.other", id="other-new-name"),
        pytest.param("Base.old", "shapes::Child.use", "shapes::Child.new", id="caller-had-another-name"),
        pytest.param("Base.old", "shapes::old", "shapes::new", id="plain-function"),
        pytest.param("old", "shapes::Child.old", "shapes::Child.new", id="renamed-symbol-is-a-function"),
    ],
)
def test_identity_comparison_rejects_unrelated_name_change(recipe_env, monkeypatch, qualified, caller, moved) -> None:
    """Only a method that swaps the old method name for the new one counts as a renamed override."""
    before = [{"caller": caller, "path": "shapes.py"}]
    after = {"called_by": [{"caller": moved, "path": "shapes.py"}], "count": 1, "index": {}}

    with pytest.raises(SystemExit, match="identity mismatch"):
        _compare_symbol(recipe_env, monkeypatch, before=before, after=after, qualified=qualified)


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize("mode", ["symbol", "module"])
def test_first_query_prints_freshness_and_completeness(recipe_env, mode) -> None:
    """Both target modes expose the actual first answer's freshness without a model-derived value."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text("def old(): return 1\n", encoding="utf-8")
    _save(sentinels, {"rename-SUBCOMMAND": mode, "rename-OLD_REF": "old" if mode == "symbol" else "provider"})
    marker = "_FS_SENTINEL=" if mode == "symbol" else "rdeps-summary --kind module"

    result = _run(_block(_SKILL, marker), env, root)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "STALE=false" in result.stdout
    assert "QUERY_COMPLETE=true" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_recorded_stale_decision_is_consumable_by_preflight(recipe_env) -> None:
    """The fixed decision block persists the explicit true value in the sentinel the preflight reads."""
    root, sentinels, env = recipe_env
    recipe = _block(_SKILL, 'PROCEED_STALE="<').replace("<true for Proceed anyway; false otherwise>", "true")

    result = _run(recipe, env, root)

    assert result.returncode == 0, result.stderr
    assert (sentinels / "codemap-proj-rename-PROCEED_STALE-recipe").read_text() == "true\n"


@needs_git_and_bash
@pytest.mark.integration
def test_import_smoke_passes_without_covering_test(recipe_env) -> None:
    """Every provider/consumer imports once and a missing runtime test remains an advisory."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text("def new(): return 1\n", encoding="utf-8")
    (root / "consumer.py").write_text("from provider import new\ndef use(): return new()\n", encoding="utf-8")
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "rename-NEW_REF": "new",
            "sym-module": "provider",
            "sym-qname": "old",
            "rdeps-json": {"called_by": [{"module": "consumer"}, {"module": "consumer"}]},
            "ref-batch-json": {"batch": []},
        },
    )

    result = _run(_block(_SKILL, "IMPORT_SMOKE="), env, root)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("IMPORT_SMOKE=consumer EXIT=0") == 1
    assert result.stdout.count("IMPORT_SMOKE=provider EXIT=0") == 1
    assert "ADVISORY pytest command: no covering test" in result.stdout


@needs_git_and_bash
@pytest.mark.integration
def test_import_smoke_reports_failing_consumer_and_continues(recipe_env) -> None:
    """One broken consumer fails the check after the other inventoried modules are still checked."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text("def new(): return 1\n", encoding="utf-8")
    (root / "broken.py").write_text("from provider import old\n", encoding="utf-8")
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "module",
            "rename-OLD_REF": "old_provider",
            "rename-NEW_REF": "provider",
            "rdeps-json": {"imported_by": ["broken"], "dynamic_imported_by": []},
        },
    )

    result = _run(_block(_SKILL, "IMPORT_SMOKE="), env, root)

    assert result.returncode == 1
    assert "IMPORT_SMOKE=broken EXIT=1" in result.stdout
    assert "IMPORT_SMOKE=provider EXIT=0" in result.stdout
    assert "! import smoke failed: broken" in result.stderr


@needs_git_and_bash
@pytest.mark.integration
def test_edited_file_summary_includes_partial_edits_and_move_paths(recipe_env) -> None:
    """The actual journal plus import-edited consumers survive a failure and include both move endpoints."""
    root, sentinels, env = recipe_env
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "module",
            "processed-import-files": "consumer.py",
            "edited-files": "pkg/old.py\npkg/new.py",
            "sym-path": "unrelated_prior_symbol.py",
        },
    )
    record = _block(_SKILL, 'EDITED_PATH="<').replace("<exact path just edited or moved>", "config.toml")

    recorded = _run(record, env, root)
    result = _run(_block(_SKILL, 'print("Files edited:")'), env, root)

    assert recorded.returncode == result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Files edited:",
        "  config.toml",
        "  consumer.py",
        "  pkg/new.py",
        "  pkg/old.py",
    ]


def _compare_module(recipe_env, monkeypatch, before, after) -> None:
    """Run the real module comparison against controlled external reverse-import answers."""
    root, sentinels, _ = recipe_env
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "module",
            "rename-OLD_REF": "pkg.old",
            "rename-NEW_REF": "pkg.new",
            "rename-EXHAUSTIVE": "false",
            "rdeps-json": before,
        },
    )
    monkeypatch.setattr(sys, "argv", ["-", str(sentinels / "codemap-proj"), "recipe", str(root), str(_PLUGIN / "bin")])
    monkeypatch.setattr(sys, "path", list(sys.path))  # the recipe prepends its bin directory
    with (
        mock.patch("codemap_py._process.find_on_path", return_value="codemap-py.cmd", autospec=True),
        mock.patch(
            "codemap_py._process.run_text",
            return_value=subprocess.CompletedProcess([], 0, json.dumps(after), ""),
            autospec=True,
        ) as query,
    ):
        recipe = sentinels / "compare.py"
        recipe.write_text(_comparison_python(), encoding="utf-8")
        runpy.run_path(str(recipe))
    assert query.call_args.args[0][-2:] == ["rdeps", "pkg.new"]


def test_module_comparison_retains_static_dynamic_and_config_locations(recipe_env, monkeypatch, capsys) -> None:
    """Target/context changes do not obscure the same importer and configuration source locations."""
    before = {
        "imported_by": ["consumer"],
        "dynamic_imported_by": [{"importer": "dynamic", "path": "dynamic.py", "line": 3, "literal": "pkg.old"}],
        "config_refs": [{"file": "pyproject.toml", "line": 2, "context": 'target = "pkg.old"'}],
    }
    after = {
        **before,
        "config_refs": [{**before["config_refs"][0], "context": 'target = "pkg.new"'}],
        "dynamic_imported_by": [{**before["dynamic_imported_by"][0], "literal": "pkg.new"}],
        "index": {},
    }

    _compare_module(recipe_env, monkeypatch, before, after)

    output = capsys.readouterr().out
    assert '"static", "consumer"' in output
    assert '"dynamic", "dynamic", "dynamic.py", 3' in output
    assert '"config", "pyproject.toml", 2' in output
    assert "MISSING_IDENTITIES=[]" in output


@pytest.mark.parametrize("field", ["imported_by", "dynamic_imported_by", "config_refs"])
def test_module_comparison_rejects_missing_consumer_location(recipe_env, monkeypatch, field) -> None:
    """Losing any inventoried consumer kind fails even when metadata remains non-exhaustive."""
    before = {
        "imported_by": ["consumer"],
        "dynamic_imported_by": [{"importer": "dynamic", "path": "dynamic.py", "line": 3}],
        "config_refs": [{"file": "pyproject.toml", "line": 2}],
    }
    after = {**before, field: [], "index": {}}

    with pytest.raises(SystemExit, match="! consumer identity mismatch"):
        _compare_module(recipe_env, monkeypatch, before, after)


@needs_git_and_bash
@pytest.mark.integration
def test_import_smoke_prints_covering_pytest_command_without_running_it(recipe_env) -> None:
    """A real test-impact answer supplies the advisory selector while its test body stays unexecuted."""
    root, sentinels, env = recipe_env
    (root / "provider.py").write_text("def new(): return 1\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_provider.py").write_text(
        "from provider import new\nfrom pathlib import Path\ndef test_new():\n"
        '    Path("test_was_run").write_text("yes")\n    assert new() == 1\n',
        encoding="utf-8",
    )
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "rename-NEW_REF": "new",
            "sym-module": "provider",
            "sym-qname": "old",
            "rdeps-json": {"called_by": []},
            "ref-batch-json": {"batch": []},
        },
    )

    result = _run(_block(_SKILL, "IMPORT_SMOKE="), env, root)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "ADVISORY pytest command:" in result.stdout
    assert "test_provider.py" in result.stdout
    assert not (root / "test_was_run").exists()


@needs_git_and_bash
@pytest.mark.integration
def test_symbol_edited_summary_includes_definition_and_consumers(recipe_env) -> None:
    """A failed symbol apply still lists its provider, import-edited consumer and other successful edits."""
    root, sentinels, env = recipe_env
    _save(
        sentinels,
        {
            "rename-SUBCOMMAND": "symbol",
            "sym-path": "provider.py",
            "processed-import-files": "consumer.py",
            "edited-files": "guide.rst\nprovider.py",
        },
    )

    result = _run(_block(_SKILL, 'print("Files edited:")'), env, root)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["Files edited:", "  consumer.py", "  guide.rst", "  provider.py"]
