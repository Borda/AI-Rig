"""Prove the batched codemap supplement blocks stage the same text as the per-module loops they replaced.

oss:review appends two query families per changed module to the staged structural context. The old blocks spawned one
``codemap-py`` process per query; the new ones run ``bin/codemap_batch.py supplement``, which checks the reviewed record
and sends a single ``codemap-py query batch``. The staged text is what every dimension agent reads, so the equivalence
tests run both shapes against one stand-in ``codemap-py`` and compare the appended bytes. The batch is a whole-process
alarm, so the fallback tests make it fail and require the single-query calls to stage what the old loops staged. The
stand-in is a launcher file on ``PATH``: the helper resolves ``codemap-py`` in its own child process, where a Bash
function would be invisible.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import codemap_batch  # type: ignore[import-not-found]
import pytest
from _codemap_launcher import install_launcher, path_with

_PLUGIN = Path(__file__).resolve().parents[2]
_CONTEXT_MODE = _PLUGIN / "skills/review/modes/codemap-context.md"
_skip_shell_unavailable = pytest.mark.skipif(shutil.which("bash") is None, reason="The review blocks require Bash.")

#: Stand-in for ``codemap-py``: one answer table serves both the single-query and the batch entry point.
#: ``SHIM_BATCH`` makes the batch call fail like the real alarm (``timeout``: stderr line, exit 2, no stdout), answer
#: all but its last item (``drop-last``), print text after a valid batch (``trailing``) or print brackets nested too
#: deeply to decode (``nested``); ``SHIM_SLOW_MODULE`` makes single queries for that module fail the same way;
#: ``SHIM_LOG`` collects one JSON argv line per call.
_SHIM = """
import json
import os
import sys


def answer(cmd, args):
    module = args[-1]
    if os.environ.get("SHIM_STALE_NAN"):
        return {"index": {"stale": True}, "count": float("nan")}
    if os.environ.get("SHIM_STALE"):
        return {"cmd": cmd, "module": module, "index": {"stale": True}}
    if os.environ.get("SHIM_ROOT_MISMATCH"):
        return {"cmd": cmd, "module": module, "index": {"root_mismatch": True}}
    if module == "missing.mod":
        return {"error": "module not indexed", "module": module, "suggestions": []}
    return {"cmd": cmd, "module": module, "flags": args[:-1], "names": [module, "calf\\u00e9"]}


def alarm(seconds):
    print(f"scan-query: timed out after {seconds}s", file=sys.stderr)
    sys.exit(2)


sys.stdout.reconfigure(encoding="utf-8-sig" if os.environ.get("SHIM_BOM") else "utf-8", newline="\\n")
rest = sys.argv[1:]
if os.environ.get("SHIM_LOG"):
    with open(os.environ["SHIM_LOG"], "a", encoding="utf-8", newline="\\n") as handle:
        handle.write(json.dumps(rest) + "\\n")
if os.environ.get("SHIM_ENV_LOG"):
    seen = [os.environ.get(name, "<unset>") for name in ("CODEMAP_INDEX_DIR", "SCAN_NO_AUTOBUILD")]
    with open(os.environ["SHIM_ENV_LOG"], "a", encoding="utf-8", newline="\\n") as handle:
        handle.write("|".join(seen) + "\\n")
assert rest[0] == "query", rest
rest = rest[1:]
while rest[0] in {"--index", "--root", "--timeout", "--no-heal"}:
    rest = rest[1 if rest[0] == "--no-heal" else 2:]
if rest[0] == "batch":
    items = json.load(sys.stdin)
    if os.environ.get("SHIM_REQUESTS"):
        with open(os.environ["SHIM_REQUESTS"], "a", encoding="utf-8", newline="\\n") as handle:
            handle.write(json.dumps(items) + "\\n")
    if len(items) > 1 and os.environ.get("SHIM_BATCH") == "timeout":
        alarm(20)
    out = []
    for position, item in enumerate(items):
        if len(items) == 1 and item["args"][-1] == os.environ.get("SHIM_SLOW_MODULE"):
            alarm(5)
        result = answer(item["cmd"], item["args"])
        out.append({"ok": "error" not in result, "index": position, "cmd": item["cmd"], "result": result})
    if len(items) > 1 and os.environ.get("SHIM_BATCH") == "drop-last":
        out = out[:-1]
    if len(items) > 1 and os.environ.get("SHIM_BATCH") == "nested":
        print("[" * 200000)
        sys.exit(0)
    print(json.dumps({"batch": out, "count": len(out), "index": {"query_complete": True}}))
    if len(items) > 1 and os.environ.get("SHIM_BATCH") == "trailing":
        print("half a second answer {")
else:
    if rest[-1] == os.environ.get("SHIM_SLOW_MODULE"):
        alarm(5)
    print(json.dumps(answer(rest[0], rest[1:])))
"""

#: What ``render --fallback qa`` stages for module ``pkg.a`` when the batch answered nothing, one shim answer per line.
_FALLBACK_QA_PKG_A = "".join(
    (
        "### QA queries: pkg.a\n",
        '{"cmd": "mock-rdeps", "module": "pkg.a", "flags": [], "names": ["pkg.a", "calf\\u00e9"]}\n',
        '{"cmd": "uncovered", "module": "pkg.a", "flags": ["--top", "20"], "names": ["pkg.a", "calf\\u00e9"]}\n',
        "\n",
    )
)

#: The pre-batch loops, kept verbatim as the oracle (head of the audit's O11 change).
_OLD_QA_LOOP = r"""export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r CODEMAP_CONTEXT_STAGE < "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS}-${CSID}" 2>/dev/null || CODEMAP_CONTEXT_STAGE=""
[ -n "$CODEMAP_CONTEXT_STAGE" ] && [ -f "$CODEMAP_CONTEXT_STAGE" ] && while IFS= read -r mod; do
    [ -n "$mod" ] || continue
    echo "### QA queries: $mod"
    codemap-py query --timeout 5 mock-rdeps "$mod" 2>/dev/null
    codemap-py query --timeout 5 uncovered --top 20 "$mod" 2>/dev/null
    echo
done < "${TMPDIR:-/tmp}/oss-review-changed-mods-${CLEAN_ARGS}-${CSID}" >> "$CODEMAP_CONTEXT_STAGE"
"""

_OLD_DOCS_LOOP = r"""export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r CODEMAP_CONTEXT_STAGE < "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS}-${CSID}" 2>/dev/null || CODEMAP_CONTEXT_STAGE=""
[ -n "$CODEMAP_CONTEXT_STAGE" ] && [ -f "$CODEMAP_CONTEXT_STAGE" ] && while IFS= read -r mod; do
    [ -n "$mod" ] || continue
    echo "### Docs queries: $mod"
    codemap-py query --timeout 5 xrefs --broken "$mod" 2>/dev/null
    codemap-py query --timeout 5 undocumented "$mod" 2>/dev/null
    echo
done < "${TMPDIR:-/tmp}/oss-review-changed-mods-${CLEAN_ARGS}-${CSID}" >> "$CODEMAP_CONTEXT_STAGE"
"""

# Module-level constants, not dict values: docformatter re-wraps a triple-quoted string that follows `:`.
_OLD_LOOPS = {"qa": _OLD_QA_LOOP, "docs": _OLD_DOCS_LOOP}


def _new_block(family: str) -> str:
    """Return the shipped bash block that stages one supplement family through the batch helper."""
    blocks = re.findall(r"```bash\n(.*?)```", _CONTEXT_MODE.read_text(encoding="utf-8"), re.DOTALL)
    return next(block for block in blocks if f'codemap_batch.py" supplement {family} ' in block)


@pytest.fixture
def shim(tmp_path: Path) -> Path:
    """Write the stand-in ``codemap-py`` script once per test and return its path."""
    path = tmp_path / "shim.py"
    path.write_text(_SHIM, encoding="utf-8", newline="\n")
    return path


def _stage(work: Path, modules: str) -> Path:
    """Create the sentinels the supplement blocks reload and return the pre-seeded stage file."""
    work.mkdir()
    stage = work / "stage.md"
    stage.write_text("## Structural Context\n", encoding="utf-8", newline="\n")
    (work / "review-codemap-enabled-t").write_text("true\n", encoding="utf-8", newline="\n")
    (work / "review-codemap-currency-t").write_text("current\n", encoding="utf-8", newline="\n")
    (work / "oss-review-pr-tag-t").write_text("pr7\n", encoding="utf-8", newline="\n")
    (work / "oss-review-codemap-context-stage-pr7-t").write_text(
        f"{stage.as_posix()}\n", encoding="utf-8", newline="\n"
    )
    (work / "oss-review-changed-mods-pr7-t").write_text(modules, encoding="utf-8", newline="\n")
    head = "a" * 40
    (work / "oss-review-snap-dir-t").write_text(f"{work.as_posix()}\n", encoding="utf-8", newline="\n")
    (work / "pr-meta.json").write_text(json.dumps({"headRefOid": head}), encoding="utf-8")
    context = {
        "schema": "codemap-py.structural-context",
        "status": "available",
        "head": head,
        "expected_head": head,
        "index": {"path": (work / "index/project.json").as_posix(), "dir": (work / "index").as_posix()},
        "root": work.as_posix(),
        "diff_impact": {"changed_modules": [{"module": module} for module in modules.splitlines() if module]},
    }
    (work / "oss-review-codemap-structural-pr7-t.json").write_text(json.dumps(context), encoding="utf-8")
    return stage


def _reviewed_query(work: Path) -> list[str]:
    """Return the common argv bound to the fixture's reviewed index and root."""
    return ["query", "--index", (work / "index/project.json").as_posix(), "--root", work.as_posix(), "--no-heal"]


def _stage_pair(tmp_path: Path, modules: str) -> tuple[Path, Path]:
    """Create the old-loop and new-block sentinel sets side by side and return both pre-seeded stage files."""
    return _stage(tmp_path / "old", modules), _stage(tmp_path / "new", modules)


def _close_gate_disabled(work: Path) -> None:
    """Persist an explicit ``false`` codemap gate decision."""
    (work / "review-codemap-enabled-t").write_text("false\n", encoding="utf-8", newline="\n")
    (work / "review-codemap-currency-t").write_text("off\n", encoding="utf-8", newline="\n")


def _close_gate_unresolved(work: Path) -> None:
    """Remove the gate decision sentinel, as when Gate A never ran."""
    (work / "review-codemap-enabled-t").unlink()
    (work / "review-codemap-currency-t").write_text("off\n", encoding="utf-8", newline="\n")


def _environment(work: Path, shim: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build the child environment: sentinels in ``work``, the launcher first on ``PATH``, calls logged to ``work``."""
    install_launcher(work / "bin", shim)
    environment = os.environ.copy()
    environment.update(
        {
            "TMPDIR": str(work),
            "CLAUDE_CODE_SESSION_ID": "t",
            "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
            "PATH": path_with(work / "bin", environment.get("PATH", "")),
            "SHIM_LOG": str(work / "calls.jsonl"),
            "SHIM_REQUESTS": str(work / "requests.jsonl"),
        }
    )
    environment.update(extra or {})
    return environment


def _calls(work: Path) -> list[list[str]]:
    """Return the argv of every stand-in ``codemap-py`` call made under ``work``, in order."""
    log = work / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _run(block: str, work: Path, shim: Path, extra: dict[str, str] | None = None, *, shell: str = "bash") -> None:
    """Execute a block with Codemap and Python bound to the test interpreter."""
    prelude = (
        f'codemap-py() {{ "{Path(sys.executable).as_posix()}" "{shim.as_posix()}" "$@"; }}\n'
        f'python() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    completed = subprocess.run(
        [shutil.which(shell), "-c", prelude + block],
        cwd=work,
        env=_environment(work, shim, extra),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr


@_skip_shell_unavailable
@pytest.mark.parametrize("family", ["qa", "docs"])
@pytest.mark.parametrize("batch", ["complete", "timeout"])
@pytest.mark.parametrize(
    "shell",
    ["bash", pytest.param("zsh", marks=pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh is unavailable"))],
)
def test_supplement_never_heals_index(tmp_path: Path, shim: Path, family: str, batch: str, shell: str) -> None:
    """With a current index and freeze off, the batch and each fallback must still pass no-heal."""
    stage = _stage(tmp_path / "stage", "pkg.alpha\n")
    _run(_new_block(family), stage.parent, shim, {"SHIM_BATCH": batch, "SCAN_NO_AUTOBUILD": "0"}, shell=shell)
    queries = _calls(stage.parent)
    assert len(queries) == (3 if batch == "timeout" else 1)
    assert all("--no-heal" in query for query in queries)
    assert '"module": "pkg.alpha"' in stage.read_text(encoding="utf-8")


@_skip_shell_unavailable
@pytest.mark.parametrize("family", ["qa", "docs"])
@pytest.mark.parametrize("batch", ["complete", "timeout"])
def test_stale_supplement_reports_unavailable(tmp_path: Path, shim: Path, family: str, batch: str) -> None:
    """Report a stale answer as unavailable whether it came from the batch or a fallback."""
    stage = _stage(tmp_path / "stage", "pkg.alpha\n")
    _run(_new_block(family), stage.parent, shim, {"SHIM_BATCH": batch, "SHIM_STALE": "1"})
    assert stage.read_text(encoding="utf-8").count("evidence unavailable: index stale") == 2


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize("family", ["qa", "docs"])
@pytest.mark.parametrize(
    "modules",
    [
        pytest.param("pkg.alpha\npkg.beta\n", id="two-modules"),
        pytest.param("missing.mod\npkg.alpha\n", id="error-payload-for-unindexed-module"),
        pytest.param(".github.scripts.x\nplugins.codemap-py.bin.foo\n", id="index-style-names"),
        pytest.param("", id="no-modules"),
    ],
)
def test_batched_block_stages_the_same_bytes_as_the_old_loop(tmp_path: Path, shim: Path, family: str, modules: str):
    """The batched supplement block appends byte-identical text to the stage file as the per-module loop did.

    One stand-in ``codemap-py`` answers both the single-query and the batch entry point from one table, including a non-
    ASCII value and the error payload a failing single query prints on stdout. Both shapes run under Bash against their
    own copy of the sentinels; only the appended text is compared. The stand-in keeps one key order for both entry
    points, so this proves headers, blank lines, positions, encoding and error payloads; the real tool's differing key
    order for two queries is recorded in ``codemap_batch.py`` and is equal after parsing.
    """
    old_stage, new_stage = _stage_pair(tmp_path, modules)

    _run(_OLD_LOOPS[family], old_stage.parent, shim)
    _run(_new_block(family), new_stage.parent, shim)

    assert new_stage.read_bytes() == old_stage.read_bytes()
    assert new_stage.read_bytes().startswith(b"## Structural Context\n")


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize("family", ["qa", "docs"])
def test_complete_batch_issues_no_single_query(tmp_path: Path, shim: Path, family: str) -> None:
    """A batch that answers every query is the only ``codemap-py`` call the block makes.

    The fallback exists for the failure path. Healthy runs must keep the one-process cost that motivated batching, so
    the call log of the shipped block holds just the batch call.
    """
    stage = _stage(tmp_path / "new", "pkg.alpha\npkg.beta\n")

    _run(_new_block(family), stage.parent, shim)

    assert _calls(stage.parent) == [[*_reviewed_query(stage.parent), "--timeout", "20", "batch", "-"]]


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize("family", ["qa", "docs"])
@pytest.mark.parametrize(
    "close_gate",
    [pytest.param(_close_gate_disabled, id="disabled"), pytest.param(_close_gate_unresolved, id="unresolved")],
)
def test_closed_gate_runs_no_supplement(tmp_path: Path, shim: Path, family: str, close_gate) -> None:
    """A disabled or never-resolved codemap gate makes no query and leaves the stage file untouched.

    The sentinel fixtures default to a healthy gate, which would hide a regression that queries despite an explicit
    ``false`` decision or a missing one. Each case closes the gate its own way, then checks the calls and stage bytes.
    """
    stage = _stage(tmp_path / "new", "pkg.alpha\npkg.beta\n")
    before = stage.read_bytes()
    close_gate(stage.parent)

    _run(_new_block(family), stage.parent, shim)

    assert _calls(stage.parent) == []
    assert stage.read_bytes() == before


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize("family", ["qa", "docs"])
@pytest.mark.parametrize(
    ("batch_failure", "rerun"),
    [
        pytest.param("timeout", slice(None), id="whole-batch-alarm"),
        pytest.param("drop-last", slice(-1, None), id="last-item-dropped"),
    ],
)
def test_failed_batch_reruns_only_unanswered_queries(
    tmp_path: Path, shim: Path, family: str, batch_failure: str, rerun: slice
) -> None:
    """A dead or short batch reruns just the unanswered queries and stages the old bytes.

    The real tool exits 2 from its SIGALRM handler before it prints, so a whole-batch alarm leaves stdout empty and the
    pipe hides the status. Each retry carries one original query, with its exact subcommand and arguments, against the
    reviewed index. A batch missing only its last item reruns exactly that query, since answered positions are never
    repeated.
    """
    old_stage, new_stage = _stage_pair(tmp_path, "pkg.alpha\npkg.beta\n")

    _run(_OLD_LOOPS[family], old_stage.parent, shim)
    _run(_new_block(family), new_stage.parent, shim, {"SHIM_BATCH": batch_failure})

    assert new_stage.read_bytes() == old_stage.read_bytes()
    query = _reviewed_query(new_stage.parent)
    requests = [{"cmd": call[3], "args": call[4:]} for call in _calls(old_stage.parent)]
    expected = [[*query, "--timeout", "5", "batch", "-"]] * len(requests[rerun])
    assert _calls(new_stage.parent) == [[*query, "--timeout", "20", "batch", "-"], *expected]
    sent = (new_stage.parent / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in sent] == [requests, *([item] for item in requests[rerun])]


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize("family", ["qa", "docs"])
def test_one_failing_single_query_loses_only_its_own_section(tmp_path: Path, shim: Path, family: str) -> None:
    """With the batch dead and one module's queries timing out, every other module still stages its lines.

    Only the slow module gains unanswered markers. Both neighbouring modules keep their original answers.
    """
    modules = "pkg.alpha\nslow.mod\npkg.beta\n"
    environment = {"SHIM_BATCH": "timeout", "SHIM_SLOW_MODULE": "slow.mod"}
    old_stage, new_stage = _stage_pair(tmp_path, modules)

    _run(_OLD_LOOPS[family], old_stage.parent, shim, environment)
    _run(_new_block(family), new_stage.parent, shim, environment)

    staged = new_stage.read_text(encoding="utf-8")
    heading = f"### {codemap_batch.HEADINGS[family]}: slow.mod\n"
    missing = {
        "qa": "unanswered: mock-rdeps\nunanswered: uncovered\n",
        "docs": "unanswered: xrefs\nunanswered: undocumented\n",
    }
    assert staged == old_stage.read_text(encoding="utf-8").replace(heading, heading + missing[family])
    assert [staged.count(f'"module": "{module}"') for module in ("pkg.alpha", "slow.mod", "pkg.beta")] == [2, 0, 2]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param({}, _FALLBACK_QA_PKG_A, id="ordinary"),
        pytest.param(
            {"SHIM_STALE": "1", "SHIM_BOM": "1"},
            "### QA queries: pkg.a\n" + "evidence unavailable: index stale\n" * 2 + "\n",
            id="stale-with-bom",
        ),
        pytest.param(
            {"SHIM_STALE_NAN": "1"},
            "### QA queries: pkg.a\n" + "evidence unavailable: index stale\n" * 2 + "\n",
            id="stale-with-nan",
        ),
    ],
)
def test_cli_fallback_preserves_fresh_answers_only(
    tmp_path: Path, shim: Path, extra: dict[str, str], expected: str
) -> None:
    """``render --fallback`` over an empty batch stages one single-query answer per request item.

    Runs the script directly with the stand-in on ``PATH``, so it covers the fallback on hosts without Bash: the batch
    stage is simulated by empty stdin, as the real alarm leaves it.
    """
    modules = tmp_path / "mods"
    modules.write_text("pkg.a\n", encoding="utf-8", newline="\n")

    rendered = subprocess.run(
        [sys.executable, str(_PLUGIN / "bin/codemap_batch.py"), "render", "--fallback", "qa", str(modules)],
        input=b"",
        capture_output=True,
        env=_environment(tmp_path, shim, extra),
        check=False,
        timeout=60,
    )

    assert rendered.returncode == 0, rendered.stderr
    assert rendered.stdout.decode("utf-8") == expected
    assert _calls(tmp_path) == [
        ["query", "--timeout", "5", "--no-heal", "mock-rdeps", "pkg.a"],
        ["query", "--timeout", "5", "--no-heal", "uncovered", "--top", "20", "pkg.a"],
    ]


def test_fallback_without_codemap_py_keeps_headers_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no ``codemap-py`` on ``PATH`` the fallback adds nothing and the headers-only text is unchanged.

    The old loops printed headers and blank lines when every call failed to start; the fallback must not raise or spawn
    anything in that case.
    """
    monkeypatch.setenv("PATH", str(tmp_path))
    assert codemap_batch.render("qa", ["m"], "", fallback=True) == "### QA queries: m\n\n"


def test_build_request_orders_items_module_major_with_flags_before_module() -> None:
    """Each module's queries stay adjacent, with flags ahead of the module exactly as the old argv had them.

    The docs family carries ``--broken`` on its first query, so a swapped order would show up as a different argv.
    """
    request = codemap_batch.build_request("docs", ["a.b", "c.d"])
    assert request == [
        {"cmd": "xrefs", "args": ["--broken", "a.b"]},
        {"cmd": "undocumented", "args": ["a.b"]},
        {"cmd": "xrefs", "args": ["--broken", "c.d"]},
        {"cmd": "undocumented", "args": ["c.d"]},
    ]


def test_load_modules_skips_unsafe_names_and_keeps_order(tmp_path: Path) -> None:
    """A name that could parse as a flag or escape a path is dropped before it reaches a batch item.

    The module list is derived from changed file names in a pull request, so option-shaped, traversal and whitespace
    names must never become a ``codemap-py`` argument; safe names keep their order.
    """
    source = tmp_path / "mods"
    source.write_text("pkg.a\n--top\n../etc\nspace name\n\npkg.b\n", encoding="utf-8", newline="\n")
    assert codemap_batch.load_modules(source) == ["pkg.a", "pkg.b"]


@pytest.mark.parametrize(
    "batch_text",
    [
        pytest.param("", id="empty"),
        pytest.param("Traceback (most recent call last)", id="not-json"),
        pytest.param('{"error": "no batch"}', id="object-without-batch"),
        pytest.param('{"batch": "oops"}', id="batch-not-a-list"),
    ],
)
def test_render_on_unusable_batch_output_keeps_headers_only(batch_text: str) -> None:
    """Unusable batch output renders headers and blank lines only, as the old loop did when every call printed nothing.

    Covers empty output, a traceback, a JSON object without a ``batch`` key and a ``batch`` that is not a list.
    """
    assert codemap_batch.render("qa", ["m1", "m2"], batch_text) == "### QA queries: m1\n\n### QA queries: m2\n\n"


def test_render_short_batch_fills_by_position_and_leaves_the_tail_out() -> None:
    """A batch shorter than the request still renders the modules it covers, in position order.

    Three answers for two modules (two queries each) fill the first module fully and the second module's first slot; the
    missing tail is left out rather than guessed.
    """
    batch_text = '{"batch": [{"result": {"n": 1}}, {"result": {"n": 2}}, {"result": {"n": 3}}]}'
    assert codemap_batch.render("qa", ["m1", "m2"], batch_text) == (
        '### QA queries: m1\n{"n": 1}\n{"n": 2}\n\n### QA queries: m2\n{"n": 3}\n\n'
    )


@pytest.mark.parametrize(
    ("command", "stdin", "expected"),
    [
        pytest.param(
            "build",
            b"",
            b'[{"cmd": "mock-rdeps", "args": ["pkg.a"]}, {"cmd": "uncovered", "args": ["--top", "20", "pkg.a"]}]',
            id="build-request",
        ),
        pytest.param(
            "render",
            b'\xef\xbb\xbf{"batch": [{"result": {"ok": true}}]}',
            b'### QA queries: pkg.a\n{"ok": true}\n\n',
            id="render-bom",
        ),
        pytest.param(
            "render",
            b'{"batch": [{"result": {"ok": true}}]}',
            b'### QA queries: pkg.a\n{"ok": true}\n\n',
            id="render-batch",
        ),
    ],
)
def test_cli_writes_lf_bytes(tmp_path: Path, command: str, stdin: bytes, expected: bytes) -> None:
    """The script emits LF-only bytes on every OS, because the staged file is byte-compared downstream.

    Runs ``build`` and ``render`` through the real command line for one module; the byte-for-byte output must not pick
    up CRLF or a different JSON separator on Windows.
    """
    source = tmp_path / "mods"
    source.write_text("pkg.a\n", encoding="utf-8", newline="\n")
    script = _PLUGIN / "bin/codemap_batch.py"

    completed = subprocess.run(
        [sys.executable, str(script), command, "qa", str(source)],
        input=stdin,
        capture_output=True,
        check=True,
        timeout=60,
    )

    assert completed.stdout == expected


@pytest.mark.parametrize("command", ["build", "render"])
def test_invalid_module_encoding_reports_failure(tmp_path: Path, command: str) -> None:
    """Malformed module bytes must never produce a successful empty request or stage."""
    source = tmp_path / "modules"
    source.write_bytes(b"pkg.a\n\xff\n")
    done = subprocess.run(
        [sys.executable, "-I", str(_PLUGIN / "bin/codemap_batch.py"), command, "qa", str(source)],
        input=b"",
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 1
    assert done.stdout == b""
    assert b"UTF-8" in done.stderr
    assert b"modules" in done.stderr


_CONTEXT_FILE = "oss-review-codemap-structural-pr7-t.json"
#: Marks a record or snapshot key the case removes instead of replacing.
_DROP = object()
_STAGED_QA = "### QA queries: pkg.alpha\n"


def _rewrite(path: Path, patch: dict[str, object]) -> None:
    """Merge ``patch`` into a JSON object file at the top level; a ``_DROP`` value removes the key."""
    merged = {**json.loads(path.read_text(encoding="utf-8")), **patch}
    path.write_text(json.dumps({key: value for key, value in merged.items() if value is not _DROP}), encoding="utf-8")


def _supplement(
    work: Path, shim: Path, family: str = "qa", extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run ``codemap_batch.py supplement`` over the fixture files of ``work``, isolated as the shipped blocks are."""
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(_PLUGIN / "bin/codemap_batch.py"),
            "supplement",
            family,
            "--context",
            str(work / _CONTEXT_FILE),
            "--snapshot",
            str(work / "pr-meta.json"),
            "--stage",
            str(work / "stage.md"),
        ],
        capture_output=True,
        env=_environment(work, shim, extra),
        check=False,
        timeout=60,
    )


def _sent_requests(work: Path) -> list[list[dict[str, object]]]:
    """Return every batch request the stand-in received under ``work``, in order."""
    log = work / "requests.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.mark.parametrize(
    ("context_patch", "snapshot_patch"),
    [
        pytest.param({"schema": "other"}, {}, id="wrong-schema"),
        pytest.param({"head": "b" * 40}, {}, id="record-head-differs-from-snapshot"),
        pytest.param({"expected_head": "b" * 40}, {}, id="expected-head-differs"),
        pytest.param({"head": "b" * 40, "expected_head": "b" * 40}, {}, id="consistent-record-of-other-head"),
        pytest.param({"expected_head": _DROP}, {}, id="provider-did-not-verify-head"),
        pytest.param({"status": "unavailable"}, {}, id="status-unavailable"),
        pytest.param({"status": ["available"]}, {}, id="status-not-a-string"),
        pytest.param({"index": {"dir": "x"}}, {}, id="index-path-missing"),
        pytest.param({"index": {"path": ""}}, {}, id="index-path-empty"),
        pytest.param({"index": _DROP}, {}, id="index-missing"),
        pytest.param({"root": ""}, {}, id="root-empty"),
        pytest.param({"root": _DROP}, {}, id="root-missing"),
        pytest.param({"diff_impact": {"changed_modules": {}}}, {}, id="changed-modules-not-a-list"),
        pytest.param({"diff_impact": _DROP}, {}, id="diff-impact-missing"),
        pytest.param({"head": "abc1234", "expected_head": "abc1234"}, {"headRefOid": "abc1234"}, id="abbreviated-head"),
        pytest.param({"head": "A" * 40, "expected_head": "A" * 40}, {"headRefOid": "A" * 40}, id="upper-case-head"),
        pytest.param({}, {"headRefOid": _DROP}, id="snapshot-has-no-head"),
        pytest.param({}, {"headRefOid": 7}, id="snapshot-head-not-a-string"),
    ],
)
def test_record_not_bound_to_reviewed_head_stages_unavailable_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, context_patch: dict, snapshot_patch: dict
) -> None:
    """A record that is not provably the reviewed head's runs no query and stages the unavailable line exactly once.

    ``PATH`` holds no ``codemap-py``, so a regression that queried anyway would stage module headers instead. The second
    call sees the line already staged and prints nothing, which keeps a resumed step from stacking copies.
    """
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    work = stage.parent
    _rewrite(work / _CONTEXT_FILE, context_patch)
    _rewrite(work / "pr-meta.json", snapshot_patch)
    monkeypatch.setenv("PATH", str(tmp_path))
    args = ("qa", work / _CONTEXT_FILE, work / "pr-meta.json", stage)

    first = codemap_batch.supplement(*args)
    stage.write_text(stage.read_text(encoding="utf-8") + first, encoding="utf-8", newline="\n")

    assert first == f"{codemap_batch.UNAVAILABLE_LINE}\n"
    assert codemap_batch.supplement(*args) == ""


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param("context-missing", id="context-missing"),
        pytest.param("context-not-json", id="context-not-json"),
        pytest.param("context-not-an-object", id="context-not-an-object"),
        pytest.param("snapshot-missing", id="snapshot-missing"),
        pytest.param("snapshot-not-json", id="snapshot-not-json"),
    ],
)
def test_unreadable_inputs_stage_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    """A missing or undecodable record or snapshot is the same refusal as a mismatched head, never a traceback."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    work = stage.parent
    target = work / (_CONTEXT_FILE if damage.startswith("context") else "pr-meta.json")
    if damage.endswith("missing"):
        target.unlink()
    else:
        target.write_text("[1, 2]" if damage.endswith("object") else "{not json", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))

    text = codemap_batch.supplement("docs", work / _CONTEXT_FILE, work / "pr-meta.json", stage)

    assert text == f"{codemap_batch.UNAVAILABLE_LINE}\n"


def test_missing_stage_file_is_treated_as_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper never creates or requires the stage; an absent one only means nothing is staged yet."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    work = stage.parent
    _rewrite(work / _CONTEXT_FILE, {"schema": "other"})
    stage.unlink()
    monkeypatch.setenv("PATH", str(tmp_path))
    assert codemap_batch.supplement("qa", work / _CONTEXT_FILE, work / "pr-meta.json", stage) == (
        f"{codemap_batch.UNAVAILABLE_LINE}\n"
    )
    assert not stage.exists()


def test_bom_batch_retains_answers_and_retries_only_missing_item(tmp_path: Path, shim: Path) -> None:
    """A provider prefixing every answer with a BOM retains both the initial result and the retry."""
    work = _stage(tmp_path / "work", "pkg.a\n").parent
    done = _supplement(work, shim, extra={"SHIM_BOM": "1", "SHIM_BATCH": "drop-last"})
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8") == _FALLBACK_QA_PKG_A
    requests = _sent_requests(work)
    assert [len(batch) for batch in requests] == [2, 1]
    assert requests[1] == requests[0][1:]


@pytest.mark.parametrize("status", ["available", "degraded"])
def test_usable_record_status_is_queried(tmp_path: Path, shim: Path, status: str) -> None:
    """Both statuses the structural context reports for a usable record reach the index."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    _rewrite(stage.parent / _CONTEXT_FILE, {"status": status})

    done = _supplement(stage.parent, shim)

    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8").startswith(_STAGED_QA)
    assert len(_calls(stage.parent)) == 1


def test_only_first_ten_changed_modules_are_queried(tmp_path: Path, shim: Path) -> None:
    """Eleven changed modules query ten, two items each, and the dropped one never reaches the output.

    The warning line the caller-evidence block prints for a capped battery belongs to that block, not to this path.
    """
    names = [f"pkg.m{number}" for number in range(11)]
    stage = _stage(tmp_path / "work", "".join(f"{name}\n" for name in names))

    done = _supplement(stage.parent, shim)

    text = done.stdout.decode("utf-8")
    assert [len(request) for request in _sent_requests(stage.parent)] == [20]
    assert [line for line in text.splitlines() if line.startswith("### ")] == [
        f"### QA queries: {n}" for n in names[:10]
    ]
    assert "capped" not in text
    assert _calls(stage.parent)[0][-4:] == ["--timeout", "100", "batch", "-"]


def test_module_cap_applies_before_invalid_names_are_dropped(tmp_path: Path, shim: Path) -> None:
    """Unsafe names use up the ten slots, as the shell's ``[:10]`` did, so an eleventh valid name stays out."""
    unsafe = ["--top", "a b", "../x"]
    valid = [f"pkg.m{number}" for number in range(8)]
    stage = _stage(tmp_path / "work", "".join(f"{name}\n" for name in [*unsafe, *valid, "pkg.late"]))

    done = _supplement(stage.parent, shim)

    headers = [line for line in done.stdout.decode("utf-8").splitlines() if line.startswith("### ")]
    assert headers == [f"### QA queries: {name}" for name in valid[:7]]


def test_batch_alarm_grows_with_the_module_count(tmp_path: Path, shim: Path) -> None:
    """The whole-batch alarm is ten seconds per queried module, as the shell's ``$((_N * 10))`` was."""
    stage = _stage(tmp_path / "work", "pkg.a\npkg.b\npkg.c\n")
    _supplement(stage.parent, shim)
    assert _calls(stage.parent)[0][-4:] == ["--timeout", "30", "batch", "-"]


def test_nothing_is_staged_or_queried_without_named_modules(tmp_path: Path, shim: Path) -> None:
    """A record with no usable module prints nothing and makes no call."""
    stage = _stage(tmp_path / "work", "")
    _rewrite(
        stage.parent / _CONTEXT_FILE, {"diff_impact": {"changed_modules": [{"module": ""}, {"path": "x.py"}, None]}}
    )

    done = _supplement(stage.parent, shim)

    assert (done.returncode, done.stdout, _calls(stage.parent)) == (0, b"", [])


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param("pkg.beta", id="string"),
        pytest.param(5, id="number"),
        pytest.param(False, id="boolean"),
        pytest.param(["pkg.beta"], id="list"),
    ],
)
def test_damaged_changed_module_list_stops_the_step(tmp_path: Path, shim: Path, entry: object) -> None:
    """A list entry no name can be read from fails the step instead of being skipped beside the readable ones."""
    stage = _stage(tmp_path / "work", "")
    _rewrite(stage.parent / _CONTEXT_FILE, {"diff_impact": {"changed_modules": [{"module": "pkg.alpha"}, entry]}})

    done = _supplement(stage.parent, shim)

    assert (done.returncode, done.stdout, _calls(stage.parent)) == (1, b"", [])
    assert b"changed_modules entry 1 is not an object" in done.stderr
    assert b"Traceback" not in done.stderr


@pytest.mark.parametrize("batch", ["trailing", "nested"])
def test_malformed_batch_output_is_retried_per_query(tmp_path: Path, shim: Path, batch: str) -> None:
    """Output that is not exactly one JSON value answers nothing, so every query runs again on its own."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    complete = _supplement(_stage(tmp_path / "complete", "pkg.alpha\n").parent, shim)

    done = _supplement(stage.parent, shim, extra={"SHIM_BATCH": batch})

    assert done.returncode == 0, done.stderr
    assert done.stdout == complete.stdout
    assert [len(request) for request in _sent_requests(stage.parent)] == [2, 1, 1]


def test_render_survives_batch_text_nested_too_deeply() -> None:
    """Undecodable nesting is unusable batch output like any other: headers only, no crash."""
    assert codemap_batch.render("qa", ["pkg.a"], "[" * 200_000) == "### QA queries: pkg.a\n\n"


def test_batch_alarm_counts_names_the_filter_refused(tmp_path: Path, shim: Path) -> None:
    """The alarm covers every named module within the cap, as the shell counted its unfiltered module file."""
    stage = _stage(tmp_path / "work", "ok\na b\n")
    _supplement(stage.parent, shim)
    assert _calls(stage.parent)[0][-4:] == ["--timeout", "20", "batch", "-"]


@pytest.mark.parametrize("family", ["qa", "docs"])
@mock.patch.object(codemap_batch, "find_on_path", autospec=True, return_value="C:/bin/codemap-py.cmd")
def test_batch_checkout_with_exclamation_preserves_queries(
    mock_find_on_path: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, family: str
) -> None:
    """Batch and retries reach the reviewed root and index even when cmd cannot quote the checkout path."""
    checkout = tmp_path / "review!"
    checkout.mkdir()
    stage = _stage(checkout / "repo", "pkg.alpha\n")
    work = stage.parent
    monkeypatch.chdir(work)
    calls = []

    def run(command: str, **options: object) -> subprocess.CompletedProcess[bytes]:
        """Simulate a batch timeout and answer each retry at the Windows process boundary."""
        assert command.startswith(
            '"C:/bin/codemap-py.cmd" "query" "--index" "index/project.json" "--root" "." "--no-heal"'
        )
        items = json.loads(options["input"])
        calls.append(len(items))
        if len(items) > 1:
            return subprocess.CompletedProcess(command, 2, b"")
        result = {"ok": True, "index": 0, "result": {"answer": items[0]["cmd"]}}
        return subprocess.CompletedProcess(command, 0, json.dumps({"batch": [result]}).encode())

    monkeypatch.setattr(codemap_batch, "run_bounded", run)
    text = codemap_batch.supplement(family, work / _CONTEXT_FILE, work / "pr-meta.json", stage)
    assert calls == [2, 1, 1]
    assert text.count('"answer"') == 2


@pytest.mark.parametrize(
    ("root", "started"),
    [pytest.param("C:/R&D/repo", True, id="separator-quoted"), pytest.param("C:/%TEMP%", False, id="percent-refused")],
)
@mock.patch.object(codemap_batch, "find_on_path", autospec=True, return_value="C:/bin/codemap-py.cmd")
def test_batch_launcher_never_reads_recorded_paths_as_commands(
    mock_find_on_path: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: str, started: bool
) -> None:
    """A Windows ``.cmd`` launcher gets the recorded root quoted, or is not started when quoting cannot protect it."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    _rewrite(stage.parent / _CONTEXT_FILE, {"root": root})
    commands: list[object] = []

    def run(command: object, **_options: object) -> subprocess.CompletedProcess[bytes]:
        """Record what would be started and answer nothing."""
        commands.append(command)
        return subprocess.CompletedProcess([], 2, b"", b"")

    monkeypatch.setattr(codemap_batch, "run_bounded", run)

    text = codemap_batch.supplement("qa", stage.parent / _CONTEXT_FILE, stage.parent / "pr-meta.json", stage)

    assert text == "### QA queries: pkg.alpha\nunanswered: mock-rdeps\nunanswered: uncovered\n\n"
    assert [f'"--root" "{root}" "--no-heal"' in str(command) for command in commands] == [True] * (3 if started else 0)


@_skip_shell_unavailable
@pytest.mark.parametrize("family", ["qa", "docs"])
def test_supplement_never_appends_through_linked_stage(tmp_path: Path, shim: Path, family: str) -> None:
    """Only the stage name receives the supplement when another file shares its original inode."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    other = tmp_path / "other"
    other.hardlink_to(stage)
    _run(_new_block(family), stage.parent, shim, {})
    assert other.read_bytes() == b"## Structural Context\n"
    heading = f"### {codemap_batch.HEADINGS[family]}: pkg.alpha\n"
    assert stage.read_bytes().startswith(b"## Structural Context\n" + heading.encode())


@pytest.mark.parametrize("ending", [pytest.param(b"\n", id="lf"), pytest.param(b"\r\n", id="crlf")])
def test_second_run_stages_nothing_and_queries_nothing(tmp_path: Path, shim: Path, ending: bytes) -> None:
    """With the family's heading already staged, a resumed step neither queries nor appends again."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    first = _supplement(stage.parent, shim)
    stage.write_bytes(stage.read_bytes() + first.stdout.replace(b"\n", ending))
    before, calls = stage.read_bytes(), len(_calls(stage.parent))

    second = _supplement(stage.parent, shim)

    assert (second.returncode, second.stdout) == (0, b"")
    assert (stage.read_bytes(), len(_calls(stage.parent))) == (before, calls)


def test_other_family_heading_does_not_block_this_family(tmp_path: Path, shim: Path) -> None:
    """The qa heading already staged leaves the docs family free to run, so the two blocks stay independent."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    stage.write_text(stage.read_text(encoding="utf-8") + _STAGED_QA, encoding="utf-8", newline="\n")

    done = _supplement(stage.parent, shim, family="docs")

    assert done.stdout.decode("utf-8").startswith("### Docs queries: pkg.alpha\n")


def test_helper_never_writes_the_stage(tmp_path: Path, shim: Path) -> None:
    """Only the caller's redirect appends: the helper leaves the stage bytes alone on every outcome."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    before = stage.read_bytes()
    _supplement(stage.parent, shim)
    _rewrite(stage.parent / _CONTEXT_FILE, {"schema": "other"})
    _supplement(stage.parent, shim)
    assert stage.read_bytes() == before


def test_no_codemap_py_on_path_marks_queries_unanswered(tmp_path: Path, shim: Path) -> None:
    """Without the CLI every staged position names the query that could not run."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    environment = _environment(stage.parent, shim)
    environment["PATH"] = str(tmp_path / "empty")

    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(_PLUGIN / "bin/codemap_batch.py"),
            "supplement",
            "qa",
            "--context",
            str(stage.parent / _CONTEXT_FILE),
            "--snapshot",
            str(stage.parent / "pr-meta.json"),
            "--stage",
            str(stage),
        ],
        capture_output=True,
        env=environment,
        check=False,
        timeout=60,
    )

    assert (done.returncode, done.stdout) == (
        0,
        b"### QA queries: pkg.alpha\nunanswered: mock-rdeps\nunanswered: uncovered\n\n",
    )
    assert _calls(stage.parent) == []


@pytest.mark.parametrize(
    ("index", "inherited", "expected"),
    [
        pytest.param({"path": "p.json", "dir": "recorded-dir"}, "inherited-dir", "recorded-dir", id="record-dir-wins"),
        pytest.param({"path": "p.json"}, "inherited-dir", "", id="no-record-dir-hides-inherited"),
    ],
)
def test_index_directory_comes_from_the_record_only(
    tmp_path: Path, shim: Path, index: dict[str, str], inherited: str, expected: str
) -> None:
    """``CODEMAP_INDEX_DIR`` is the record's directory, empty when it names none, whatever the caller inherited."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    work = stage.parent
    _rewrite(work / _CONTEXT_FILE, {"index": index})
    log = work / "env.log"

    _supplement(work, shim, extra={"CODEMAP_INDEX_DIR": inherited, "SHIM_ENV_LOG": str(log), "SHIM_BATCH": "timeout"})

    seen = [line.split("|")[0] for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(seen) == 3
    assert {value if value != "<unset>" else "" for value in seen} == {expected}


def test_retries_keep_the_reviewed_index_root_and_freeze(tmp_path: Path, shim: Path) -> None:
    """A dead batch reruns each query alone against the same index and root, with an inherited freeze intact."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    work = stage.parent
    log = work / "env.log"

    done = _supplement(work, shim, extra={"SHIM_BATCH": "timeout", "SHIM_ENV_LOG": str(log), "SCAN_NO_AUTOBUILD": "1"})

    query = _reviewed_query(work)
    assert _calls(work) == [
        [*query, "--timeout", "10", "batch", "-"],
        [*query, "--timeout", "5", "batch", "-"],
        [*query, "--timeout", "5", "batch", "-"],
    ]
    assert {line.split("|")[1] for line in log.read_text(encoding="utf-8").splitlines()} == {"1"}
    assert done.stdout.decode("utf-8").count("\n") == 4


@pytest.mark.parametrize("batch", ["complete", "timeout"])
def test_root_mismatch_answer_is_staged_as_unavailable_evidence(tmp_path: Path, shim: Path, batch: str) -> None:
    """An answer from an index of another root never reaches the stage, from the batch or from a retry."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    mismatch = "evidence unavailable: index root mismatch\n"

    done = _supplement(stage.parent, shim, extra={"SHIM_ROOT_MISMATCH": "1", "SHIM_BATCH": batch})

    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8") == f"{_STAGED_QA}{mismatch}{mismatch}\n"
    assert len(_calls(stage.parent)) == (3 if batch == "timeout" else 1)


@pytest.mark.parametrize(
    "patch",
    [
        pytest.param({"index": {"path": "project\0.json", "dir": "index"}}, id="nul-in-index-path"),
        pytest.param({"index": {"path": "project.json", "dir": "index\0"}}, id="nul-in-index-dir"),
        pytest.param({"root": "work\0"}, id="nul-in-root"),
    ],
)
def test_nul_in_record_stages_unavailable_without_query(tmp_path: Path, shim: Path, patch: dict[str, object]) -> None:
    """A record no process can be started with is unavailable evidence: exit 0, no traceback and no query."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    _rewrite(stage.parent / _CONTEXT_FILE, patch)

    done = _supplement(stage.parent, shim)

    assert (done.returncode, done.stdout) == (0, f"{codemap_batch.UNAVAILABLE_LINE}\n".encode())
    assert b"Traceback" not in done.stderr
    assert _calls(stage.parent) == []


@pytest.mark.parametrize(
    "patch",
    [
        pytest.param({"index": {"path": "project\ud800.json", "dir": "index"}}, id="surrogate-in-index-path"),
        pytest.param({"index": {"path": "project.json", "dir": "index\ud800"}}, id="surrogate-in-index-dir"),
    ],
)
def test_unencodable_record_never_crashes(tmp_path: Path, shim: Path, patch: dict[str, object]) -> None:
    """A lone surrogate the platform cannot encode for a process ends as missing evidence, never a traceback."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    _rewrite(stage.parent / _CONTEXT_FILE, patch)

    done = _supplement(stage.parent, shim)

    assert done.returncode == 0, done.stderr
    assert b"Traceback" not in done.stderr


def test_supplement_output_is_lf_only(tmp_path: Path, shim: Path) -> None:
    """Staged bytes carry no carriage return on any OS, because the stage is byte-compared downstream."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    assert b"\r" not in _supplement(stage.parent, shim).stdout


def test_supplement_arguments_are_required(tmp_path: Path) -> None:
    """A call without the record, snapshot or stage is argparse's exit 2, so the blocks cannot half-run."""
    done = subprocess.run(
        [sys.executable, "-I", str(_PLUGIN / "bin/codemap_batch.py"), "supplement", "qa"],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert (done.returncode, done.stdout) == (2, b"")
    assert b"--context" in done.stderr


def _section_start(text: bytes, module: str) -> int:
    """Return the offset of ``module``'s qa heading in rendered supplement text."""
    return text.index(f"### QA queries: {module}\n".encode())


@pytest.mark.parametrize(
    "cut",
    [
        pytest.param("heading-only", id="heading-only"),
        pytest.param("mid-line", id="mid-line"),
        pytest.param("first-module-complete", id="first-module-complete"),
    ],
)
def test_resume_after_cut_append_stages_lost_modules(tmp_path: Path, shim: Path, cut: str) -> None:
    """An append cut short is recovered: only modules without a complete section are queried and appended again."""
    stage = _stage(tmp_path / "work", "pkg.alpha\npkg.beta\n")
    original = stage.read_bytes()
    full = _supplement(stage.parent, shim).stdout
    beta = _section_start(full, "pkg.beta")
    heading_end = full.index(b"\n") + 1
    kept = {
        "heading-only": full[:heading_end],
        "mid-line": full[: heading_end + 3],
        "first-module-complete": full[:beta],
    }
    stage.write_bytes(original + kept[cut])

    resumed = _supplement(stage.parent, shim)

    expected = {"heading-only": full, "mid-line": b"\n" + full, "first-module-complete": full[beta:]}
    assert (resumed.returncode, resumed.stdout) == (0, expected[cut])


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this OS has no named pipes")
@pytest.mark.parametrize(
    "name", [pytest.param(_CONTEXT_FILE, id="context"), pytest.param("pr-meta.json", id="snapshot")]
)
def test_fifo_input_stages_unavailable_without_waiting(tmp_path: Path, shim: Path, name: str) -> None:
    """A record or snapshot path holding a FIFO with no writer is an unusable record, never a hang."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    (stage.parent / name).unlink()
    os.mkfifo(stage.parent / name)

    done = _supplement(stage.parent, shim)

    assert (done.returncode, done.stdout) == (0, f"{codemap_batch.UNAVAILABLE_LINE}\n".encode())


@pytest.mark.parametrize(
    "name", [pytest.param(_CONTEXT_FILE, id="context"), pytest.param("pr-meta.json", id="snapshot")]
)
def test_bom_prefixed_input_is_read(tmp_path: Path, shim: Path, name: str) -> None:
    """A UTF-8 byte-order mark before the JSON is ignored, as the former jq reader ignored it."""
    stage = _stage(tmp_path / "work", "pkg.alpha\n")
    target = stage.parent / name
    target.write_bytes(b"\xef\xbb\xbf" + target.read_bytes())

    done = _supplement(stage.parent, shim)

    assert done.stdout.decode("utf-8").startswith("### QA queries: pkg.alpha\n")


@pytest.mark.parametrize(
    "number",
    [
        pytest.param("NaN", id="nan"),
        pytest.param("-Infinity", id="infinity"),
        pytest.param("1e999", id="huge"),
        pytest.param("1" + "0" * 309, id="integer-overflow"),
    ],
)
def test_nonstandard_number_leaves_position_unanswered(number: str) -> None:
    """Output carrying a value JSON cannot encode is no answer: supplement retries it and render stages no line."""
    batch = f'{{"batch": [{{"result": {{"count": {number}}}}}, {{"result": {{"count": 1}}}}]}}'
    assert codemap_batch._batch_items(batch, whole=True) == []
    assert codemap_batch.render("qa", ["m"], batch) == "### QA queries: m\n\n"
