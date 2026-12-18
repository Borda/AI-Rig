"""Exercise planning and Kaggle instructions across fresh shells and explicit decision gates.

Run recipes in temporary projects with local command doubles, keeping credentials and network out of the tests.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from _research_marks import skip_no_symlink

_PLUGIN = Path(__file__).resolve().parents[2]


def _lines(skill: str) -> list[str]:
    """Read a skill without depending on paragraph wrapping.

    Contract checks retain individual instruction lines so paragraph boundaries cannot create accidental matches.
    """
    return (_PLUGIN / f"skills/{skill}/SKILL.md").read_text(encoding="utf-8").splitlines()


def _block(skill: str, marker: str) -> str:
    """Find the executable block containing a distinctive command.

    Shell regressions execute the shipped block verbatim instead of maintaining a second copy of its logic.
    """
    current: list[str] | None = None
    for line in _lines(skill):
        if line == "```bash":
            current = []
        elif line == "```" and current is not None:
            body = "\n".join(current)
            if marker in body:
                return body
            current = None
        elif current is not None:
            current.append(line)
    raise AssertionError(f"Missing {skill} block: {marker}")


@pytest.fixture(
    params=[
        pytest.param("bash", marks=pytest.mark.skipif(shutil.which("bash") is None, reason="bash unavailable")),
        pytest.param("zsh", marks=pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh unavailable")),
    ]
)
def shell(tmp_path: Path, request: pytest.FixtureRequest) -> tuple[Path, dict[str, str]]:
    """Prepare a fresh shell with isolated session files and the current interpreter.

    Each shell receives its own temporary project and sentinel directory, preserving normal recipe rehydration.
    """
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    env = os.environ.copy()
    env.pop(
        "KAGGLE_SLUG", None
    )  # an ambient override would leak into every block that reads it; tests set it explicitly
    env.update(
        TMPDIR=sentinels.as_posix(),
        CLAUDE_CODE_SESSION_ID="workflow-test",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        TEST_PYTHON=Path(sys.executable).as_posix(),
        TEST_SHELL=shutil.which(request.param),
    )
    return tmp_path, env


def _run(block: str, shell: tuple[Path, dict[str, str]], prelude: str = "") -> subprocess.CompletedProcess[str]:
    """Execute shipped instructions without inheriting state from an earlier Bash call.

    The selected shell starts separately for each block; command doubles replace only external tools in that invocation.
    """
    cwd, env = shell
    return subprocess.run(
        [env["TEST_SHELL"], "-c", 'python() { "$TEST_PYTHON" "$@"; }\n' + prelude + block],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.parametrize("filename", ["program.md", "notes.txt"])
def test_non_python_input_never_enters_file_profiling(shell: tuple[Path, dict[str, str]], filename: str) -> None:
    """Keep existing documents mentioning an entry point as goal text.

    A Markdown or text file containing Python-like content must not be classified as a script to execute.
    """
    cwd, env = shell
    (cwd / filename).write_text('__main__\nraise RuntimeError("document executed")\n', encoding="utf-8", newline="\n")
    env["ARGUMENTS"] = filename

    result = _run(_block("plan", "NONFLAG_TOKEN_COUNT="), shell)

    assert result.returncode == 0, result.stderr
    assert "FILE_EXISTS=false" in result.stdout
    assert "OUT_ARG=\n" in result.stdout


def test_python_input_retains_output_override(shell: tuple[Path, dict[str, str]]) -> None:
    """Preserve the supported two-token Python input form.

    An existing script followed by a Markdown output path must keep both file classification and the explicit output.
    """
    cwd, env = shell
    (cwd / "train.py").write_text('if __name__ == "__main__":\n    pass\n', encoding="utf-8", newline="\n")
    env["ARGUMENTS"] = "train.py result.md"

    result = _run(_block("plan", "NONFLAG_TOKEN_COUNT="), shell)

    assert result.returncode == 0, result.stderr
    assert "FILE_EXISTS=true OUT_ARG=result.md" in result.stdout


def test_profile_block_rejects_document_even_with_stale_file_sentinel(
    shell: tuple[Path, dict[str, str]],
) -> None:
    """Prevent a stale file sentinel from bypassing the Python-file restriction.

    The profiling block receives an executable-looking document independently and must leave its side effect absent.
    """
    cwd, env = shell
    document = cwd / "program.md"
    document.write_text(
        'if __name__ == "__main__":\n    open("EXECUTED", "w").close()\n', encoding="utf-8", newline="\n"
    )
    (Path(env["TMPDIR"]) / "research-plan-file-arg-workflow-test").write_text(
        "program.md\n", encoding="utf-8", newline="\n"
    )

    result = _run(_block("plan", "python -m cProfile"), shell)

    assert result.returncode == 0, result.stderr
    assert "PROFILE_AVAILABLE=false" in result.stdout
    assert not (cwd / "EXECUTED").exists()


def test_profile_requires_explicit_choice_before_running_script() -> None:
    """Ask about script side effects after eligibility and before profiling.

    Runnable scripts require consent; the same question accepts a free-text goal without introducing a second stop.
    """
    lines = _lines("plan")
    profile = next(i for i, line in enumerate(lines) if "python -m cProfile -s" in line)
    consent = next(i for i, line in enumerate(lines) if line.startswith("**Profiling consent**"))
    precheck = next(i for i, line in enumerate(lines) if line.startswith("**Eligibility pre-check**"))

    assert precheck < consent < profile
    assert "PROFILE_ELIGIBLE=true" in lines[consent]
    assert "AskUserQuestion" in lines[consent]
    assert "checkpoints" in lines[consent]
    assert "downloads" in lines[consent]
    assert "Only" in lines[consent]
    assert "Profile" in lines[consent]
    assert "Provide goal" in lines[consent]
    assert "Abort" in lines[consent]
    assert "Other" in lines[consent]
    assert "without another question" in lines[consent]
    assert "Supply only **Profile** and **Abort** as predefined options" in lines[consent]


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        pytest.param("train.py", 'if __name__ == "__main__": pass\n', "true", id="runnable-script"),
        pytest.param("lib.py", "VALUE = 1\n", "false", id="library-without-entry-point"),
        pytest.param("notes.md", "__main__\n", "false", id="document-with-entry-point-text"),
    ],
)
def test_profile_eligibility_is_checked_without_execution(
    shell: tuple[Path, dict[str, str]], filename: str, content: str, expected: str
) -> None:
    """Determine whether consent is needed without executing the supplied file.

    A library or document reaches goal entry without a profiling consent stop; a runnable Python script needs consent.
    """
    cwd, env = shell
    (cwd / filename).write_text(content + '\nopen("EXECUTED", "w").close()\n', encoding="utf-8", newline="\n")
    (Path(env["TMPDIR"]) / "research-plan-file-arg-workflow-test").write_text(
        filename + "\n", encoding="utf-8", newline="\n"
    )

    result = _run(_block("plan", "PROFILE_ELIGIBLE=false"), shell)

    assert result.returncode == 0, result.stderr
    assert f"PROFILE_ELIGIBLE={expected}" in result.stdout
    assert not (cwd / "EXECUTED").exists()


def test_architect_gate_counts_expanded_unique_files() -> None:
    """Count expanded scope files before deciding whether architecture review applies.

    One broad glob can cover several files, while overlapping patterns must not inflate the count of unique paths.
    """
    gate = next(line for line in _lines("plan") if line.startswith("**Architect gate**"))

    assert "Glob" in gate
    assert "deduplicate" in gate
    assert "matched files" in gate
    assert "unmatched literal" in gate
    assert "agent_strategy = arch" in gate


def test_plan_uses_shared_foundry_probe() -> None:
    """Use the shared availability decision for source and marketplace installs.

    The plan gate must retain the canonical whole-plugin probe rather than testing for one advisor's role file.
    """
    gate = next(line for line in _lines("plan") if line.startswith("**Foundry availability check**"))
    shared = (_PLUGIN / "skills/_shared/agent-resolution.md").read_text(encoding="utf-8").splitlines()
    probe = next(line for line in shared if line.startswith("> **Foundry plugin check**"))
    canonical = probe.split("`", 2)[1]

    assert canonical in gate


def test_plan_agent_templates_have_action_names_and_descriptions() -> None:
    """Give advisor dispatches distinct task identities in the host UI.

    Scope and metric reviews must have unique names and short descriptions without depending on a common naming prefix.
    """
    spawns = [line for line in _lines("plan") if line.startswith("Agent(subagent_type=")]

    assert len(spawns) == 2
    names = [re.search(r'name="([^"]+)"', line).group(1) for line in spawns]
    descriptions = [re.search(r'description="([^"]+)"', line).group(1) for line in spawns]
    assert len(set(names)) == len(spawns)
    assert all(1 <= len(description.split()) <= 5 for description in descriptions)


def test_generated_config_contains_scalar_values_without_inline_comments() -> None:
    """Keep the emitted template compatible with the line-based judge and run parsers.

    Config values remain scalar and comment-free; metric direction must come from the wizard without a silent default.
    """
    lines = _lines("plan")
    start = lines.index("### Step P-P3: Write program.md")
    config = lines.index("## Config", start)
    end = lines.index("```", config + 2)
    values = dict(line.split(":", 1) for line in lines[config + 2 : end] if ":" in line)
    metric = lines.index("## Metric", start)

    assert "direction: <metric_direction from wizard: higher or lower>" in lines[metric:config]
    assert "colab_hw" not in values
    assert values["sandbox_network"].strip() == "none"
    assert values["metric_repeats"].strip() == "1"
    assert values["min_delta_pct"].strip() == "0.1"
    assert all("#" not in value and "|" not in value for value in values.values())


def test_kaggle_loads_deadlines_without_enabling_foundry_fallback() -> None:
    """Load the shared deadline protocol while retaining the required generation specialist.

    Kaggle keeps its accepted 900-second generation deadline and cannot gain a general-purpose fallback from the table.
    """
    lines = _lines("kaggle")
    before_conflict = lines[: next(i for i, line in enumerate(lines) if line.startswith("**Flag mutual"))]
    spawn = next(line for line in lines if line.startswith("**Spawn note**"))

    assert any("--emit agent-resolution.md" in line for line in before_conflict)
    assert "Agent waits" in spawn
    assert "900" in spawn
    assert any("no fallback" in line for line in before_conflict)


def test_plan_output_preserves_literal_backslashes(shell: tuple[Path, dict[str, str]]) -> None:
    """The announced output cannot alias an unchecked file through shell escape processing."""
    cwd, env = shell
    (cwd / "README.md").write_bytes(b"existing")
    (Path(env["TMPDIR"]) / "research-plan-out-arg-workflow-test").write_bytes(b"README.md\\c.md\n")
    result = _run(_block("plan", "OUTPUT_PATH="), shell)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [r"OUTPUT_PATH=README.md\c.md"]


def _seed_competition(env: dict[str, str], name: str = "example") -> None:
    """Persist the competition name Step 1 writes, so the grounding block rehydrates it in a fresh shell."""
    (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").write_bytes(b".initial\n")
    (Path(env["TMPDIR"]) / "kaggle-competition-name-workflow-test").write_text(
        name + "\n", encoding="utf-8", newline="\n"
    )


def _grounding_stub(download: str = "return 0") -> str:
    """Return a kaggle CLI double answering ``files``, ``leaderboard`` and ``download`` for the grounding block.

    The listing rows come from ``LISTING_ROWS``; ``download`` is the shell body run for the ``download`` subcommand,
    with ``$3`` the slug, ``$5`` the selected file and ``$7`` the target directory.
    """
    return (
        "kaggle() {\n"
        'case "$2" in\n'
        'files) printf "name,size\\n%s" "$LISTING_ROWS"; printf "%s\\n" "$3" > listed-slug;;\n'
        'leaderboard) printf "rank,score\\n1,1\\n";;\n'
        f"download) {download};;\n"
        "esac\n}\n"
    )


def _grounding_block() -> str:
    """Return the single block that lists files, selects the sample and downloads it."""
    return _block("kaggle", "kaggle competitions download")


def test_sample_choice_survives_later_page(shell: tuple[Path, dict[str, str]]) -> None:
    """The first page cannot supersede the user's selection from the combined listing."""
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "sample_submission.csv,1\n" + "train.zip,2\n" * 199
    choice = cwd / ".temp/kaggle/example-workflow-test-sample-file.txt"
    choice.parent.mkdir(parents=True)
    choice.write_bytes(b"sample_submission.csv")
    stub = _grounding_stub('echo "$5" > picked; echo id > "$7/$5"')
    result = _run(_grounding_block(), shell, stub)
    assert "PARTIAL" in result.stdout
    assert not (cwd / "picked").exists()
    listing = cwd / ".temp/kaggle/example-workflow-test-files.csv"
    with listing.open("ab") as stream:
        stream.write(b"SampleSubmission2.csv,1\n")
    choice.write_bytes(b"SampleSubmission2.csv")
    retry = _run(_grounding_block(), shell, stub)
    assert retry.returncode == 0, retry.stderr
    assert "PARTIAL" not in retry.stdout
    assert (cwd / "picked").read_bytes() == b"SampleSubmission2.csv\n"


@pytest.mark.parametrize(
    ("listing_rows", "sample", "expected_output"),
    [
        pytest.param("SampleSubmission.csv,12\n", "SampleSubmission.csv", "id,target", id="mixed-case-sample"),
        pytest.param("sample_submission.csv,12\n", "sample_submission.csv", "id,target", id="standard-sample"),
        pytest.param("data/sample_submission.csv,12\n", "data/sample_submission.csv", "id,target", id="nested-sample"),
        pytest.param("train.csv,12\n", "", "no sample submission", id="no-sample"),
        pytest.param(
            "SampleSubmission.csv,12\nsample_submission.csv,13\n",
            "",
            "! AMBIGUOUS — submission format ungrounded",
            id="ambiguous-samples",
        ),
    ],
)
def test_kaggle_downloads_selected_sample_or_skips_absent_sample(
    shell: tuple[Path, dict[str, str]], listing_rows: str, sample: str, expected_output: str
) -> None:
    """Select the listed sample filename without inventing an absent or ambiguous download.

    One block lists, selects and downloads; casing, nested names, no match and ambiguity have explicit oracles.
    """
    cwd, env = shell
    _seed_competition(env)
    env["EXPECTED_SAMPLE"] = sample
    env["LISTING_ROWS"] = listing_rows
    stub = _grounding_stub(
        'printf "%s\\n" "$@" > download-args; [ "$5" = "$EXPECTED_SAMPLE" ] || return 1; '
        'printf "id,target\\n1,0\\n" > "$7/${5##*/}"'
    )

    result = _run(_grounding_block(), shell, stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "=== files ===" in result.stdout
    assert "=== leaderboard head ===" in result.stdout
    assert (cwd / "download-args").exists() == bool(sample)
    assert expected_output in result.stdout


def test_ambiguous_samples_print_all_candidates(shell: tuple[Path, dict[str, str]]) -> None:
    """Keep both candidate names visible when the listing cannot identify a single sample.

    Neither ambiguous file may be downloaded until the operator resolves the format from the displayed candidates.
    """
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\nsample_submission_alt.csv,13\n"

    result = _run(_grounding_block(), shell, _grounding_stub("touch DOWNLOADED"))

    assert result.returncode == 0, result.stderr
    assert "SampleSubmission.csv" in result.stdout
    assert "sample_submission_alt.csv" in result.stdout
    assert "! AMBIGUOUS — submission format ungrounded" in result.stdout
    assert not (cwd / "DOWNLOADED").exists()


@pytest.mark.parametrize("line_end", [pytest.param("", id="no-line-end"), pytest.param("\r\n", id="crlf")])
@pytest.mark.parametrize("filename", ["SampleSubmission.csv", "sample_submission,small.csv"])
def test_sample_override_resolves_ambiguity_whatever_line_end(
    shell: tuple[Path, dict[str, str]], filename: str, line_end: str
) -> None:
    """Resolve multiple candidates through the documented project-relative override.

    A Write-tool file without a final newline, or ending in CRLF as a Windows editor may save it, must still select its
    exact mixed-case filename on the rerun.
    """
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = f'"{filename}",12\nsample_submission_alt.csv,13\n'
    override = cwd / ".temp/kaggle/example-workflow-test-sample-file.txt"
    first = _run(_grounding_block(), shell, _grounding_stub())
    assert "! AMBIGUOUS" in first.stdout
    override.write_bytes((filename + line_end).encode("utf-8"))
    stub = _grounding_stub('printf "%s\\n" "$5" > selected-sample; printf "id,target\\n" > "$7/$5"')

    result = _run(_grounding_block(), shell, stub)

    assert result.returncode == 0, result.stderr
    assert "id,target" in result.stdout
    assert (cwd / "selected-sample").read_text(encoding="utf-8") == filename + "\n"


def test_sample_override_naming_unlisted_file_is_ignored(shell: tuple[Path, dict[str, str]]) -> None:
    """A leftover override naming the training archive never reaches the download; the listed sample is selected."""
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\ntrain.zip,999999\n"
    override = cwd / ".temp/kaggle/example-workflow-test-sample-file.txt"
    override.parent.mkdir(parents=True)
    override.write_text("train.zip\n", encoding="utf-8", newline="\n")
    stub = _grounding_stub('printf "%s\\n" "$5" > selected-sample; printf "id,target\\n" > "$7/$5"')

    result = _run(_grounding_block(), shell, stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert override.read_bytes() == b""
    assert (cwd / "selected-sample").read_text(encoding="utf-8") == "SampleSubmission.csv\n"


@pytest.mark.parametrize("slug", ["my.comp", "https://example.test/competition"])
def test_sample_download_rejects_invalid_slug(shell: tuple[Path, dict[str, str]], slug: str) -> None:
    """Reject a dotted or URL slug override before any listing, download or data-directory creation.

    The one bare-slug guard sits ahead of every kaggle call in the merged block.
    """
    cwd, env = shell
    _seed_competition(env)
    env["KAGGLE_SLUG"] = slug
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"

    result = _run(_grounding_block(), shell, _grounding_stub("touch DOWNLOADED"))

    assert result.returncode == 1, result.stderr
    assert "! BLOCKED — competition slug" in result.stdout
    assert not (cwd / "listed-slug").exists()
    assert not (cwd / "DOWNLOADED").exists()
    assert not (cwd / ".experiments").exists()


def test_grounding_blocks_without_a_competition_name(shell: tuple[Path, dict[str, str]]) -> None:
    """A lost competition sentinel stops before any kaggle call instead of listing an empty slug."""
    cwd, env = shell
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"

    result = _run(_grounding_block(), shell, _grounding_stub())

    assert result.returncode == 1
    assert "! BLOCKED — competition slug" in result.stdout
    assert not (cwd / "listed-slug").exists()


def test_sample_download_uses_the_slug_override_for_listing_and_download(shell: tuple[Path, dict[str, str]]) -> None:
    """Use the competition slug for the listing and the download when the notebook has a different local name.

    One block carries the override to both calls and persists it for the later full-data gate.
    """
    cwd, env = shell
    _seed_competition(env, "notebook")
    env["KAGGLE_SLUG"] = "actual-competition"
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"
    stub = _grounding_stub('printf "%s\\n" "$3" > downloaded-slug; printf "id,target\\n" > "$7/$5"')

    result = _run(_grounding_block(), shell, stub)

    assert result.returncode == 0, result.stderr
    assert (cwd / "listed-slug").read_text(encoding="utf-8") == "actual-competition\n"
    assert (cwd / "downloaded-slug").read_text(encoding="utf-8") == "actual-competition\n"
    persisted = Path(env["TMPDIR"]) / "kaggle-slug-workflow-test"
    assert persisted.read_text(encoding="utf-8") == "actual-competition\n"
    assert (cwd / ".experiments/kaggle/data/notebook/SampleSubmission.csv").is_file()


def test_ambiguity_retry_keeps_slug_override_from_earlier_shell(shell: tuple[Path, dict[str, str]]) -> None:
    """Reuse the persisted competition slug when the block is rerun after the sample was named.

    The rerun starts in a fresh shell without the override. Falling back to the notebook name would query another
    competition and ignore the saved selection.
    """
    cwd, env = shell
    _seed_competition(env, "local-demo")
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\nsample_submission_alt.csv,13\n"
    stub = _grounding_stub('printf "%s\\n" "$3" > downloaded-slug; printf "id,target\\n" > "$7/$5"')
    first = _run(_grounding_block(), (cwd, {**env, "KAGGLE_SLUG": "real-demo"}), stub)
    assert "! AMBIGUOUS" in first.stdout
    (cwd / ".temp/kaggle/real-demo-workflow-test-sample-file.txt").write_text(
        "SampleSubmission.csv\n", encoding="utf-8", newline="\n"
    )

    result = _run(_grounding_block(), shell, stub)

    assert result.returncode == 0, result.stderr
    assert (cwd / "listed-slug").read_text(encoding="utf-8") == "real-demo\n"
    assert (cwd / "downloaded-slug").read_text(encoding="utf-8") == "real-demo\n"


@pytest.mark.integration
@pytest.mark.parametrize(
    "lose_slug", [pytest.param(Path.unlink, id="missing"), pytest.param(lambda path: path.write_bytes(b""), id="empty")]
)
def test_ambiguity_retry_without_slug_never_queries_notebook_name(
    shell: tuple[Path, dict[str, str]], lose_slug: Callable[[Path], object]
) -> None:
    """Losing the saved competition must not silently select a different competition's unique sample."""
    cwd, env = shell
    env["ARGUMENTS"] = "titanic"
    started = _run(_block("kaggle", "parse_kaggle_args.py"), shell)
    assert started.returncode == 0, started.stderr
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\nsample_submission_alt.csv,13\n"
    stub = _grounding_stub('printf "%s\\n" "$3" > downloaded-slug; printf "id,target\\n" > "$7/$5"')
    first = _run(_grounding_block(), (cwd, {**env, "KAGGLE_SLUG": "real-demo"}), stub)
    assert "! AMBIGUOUS" in first.stdout
    choice = cwd / ".temp/kaggle/real-demo-workflow-test-sample-file.txt"
    choice.write_bytes(b"sample_submission_alt.csv\n")
    slug = Path(env["TMPDIR"]) / "kaggle-slug-workflow-test"
    lose_slug(slug)
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"

    retry = _run(_grounding_block(), shell, stub)

    assert (cwd / "listed-slug").read_bytes() == b"real-demo\n"
    assert not (cwd / "downloaded-slug").exists()
    assert choice.read_bytes() == b"sample_submission_alt.csv\n"
    assert retry.returncode == 1
    assert "! BLOCKED" in retry.stdout


def test_new_invocation_drops_slug_of_earlier_competition(shell: tuple[Path, dict[str, str]]) -> None:
    """Start from the new competition name, never from the slug an earlier notebook left in the session."""
    cwd, env = shell
    (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").write_text("earlier-comp\n", encoding="utf-8", newline="\n")
    env["ARGUMENTS"] = "fresh-comp"
    started = _run(_block("kaggle", "parse_kaggle_args.py"), shell)
    assert started.returncode == 0, started.stdout + started.stderr
    env["LISTING_ROWS"] = "train.csv,12\n"

    result = _run(_grounding_block(), shell, _grounding_stub())

    assert result.returncode == 0, result.stderr
    assert (cwd / "listed-slug").read_text(encoding="utf-8") == "fresh-comp\n"


#: Records the arguments of an approved data download, one per line.
_DOWNLOAD_STUB = 'kaggle() { printf "%s\\n" "$@" > download-args; }\n'


def test_approved_full_download_reloads_slug_and_data_directory(shell: tuple[Path, dict[str, str]]) -> None:
    """Download the approved competition in the shell that runs after the question, where no variable survives."""
    cwd, env = shell
    _seed_competition(env, "local-demo")
    (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").write_text("real-demo\n", encoding="utf-8", newline="\n")

    result = _run(_block("kaggle", "=== download all ==="), shell, _DOWNLOAD_STUB)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (cwd / "download-args").read_text(encoding="utf-8").splitlines() == [
        "competitions",
        "download",
        "real-demo",
        "-p",
        ".experiments/kaggle/data/local-demo",
    ]


@pytest.mark.parametrize("line_end", [pytest.param(b"", id="no-line-end"), pytest.param(b"\r\n", id="crlf")])
def test_approved_file_download_reloads_selected_name(shell: tuple[Path, dict[str, str]], line_end: bytes) -> None:
    """Download only the saved file, with its exact name, when the user approved one file.

    The name is saved with the Write tool, so a CRLF line end must not become part of the requested file name.
    """
    cwd, env = shell
    _seed_competition(env, "local-demo")
    (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").write_text("real-demo\n", encoding="utf-8", newline="\n")
    (cwd / ".temp/kaggle").mkdir(parents=True)
    (cwd / ".temp/kaggle/real-demo-workflow-test-data-file.txt").write_bytes(b"train images/part 1.zip" + line_end)
    (cwd / ".temp/kaggle/real-demo-data-file.txt").write_bytes(b"other.zip")
    (cwd / ".temp/kaggle/real-demo-other-data-file.txt").write_bytes(b"other.zip")

    result = _run(_block("kaggle", "=== download one file ==="), shell, _DOWNLOAD_STUB)

    assert result.returncode == 0, result.stdout + result.stderr
    # split on LF only: ``splitlines`` would also end a line at the CR the block must not pass on
    assert (cwd / "download-args").read_bytes().decode("utf-8").split("\n") == [
        "competitions",
        "download",
        "real-demo",
        "-f",
        "train images/part 1.zip",
        "-p",
        ".experiments/kaggle/data/local-demo",
        "",
    ]


@pytest.mark.parametrize(
    ("marker", "slug"),
    [
        pytest.param("=== download all ===", None, id="all-without-slug"),
        pytest.param("=== download one file ===", None, id="file-without-slug"),
        pytest.param("=== download one file ===", "real-demo", id="file-without-selection"),
    ],
)
def test_approved_download_stops_when_target_is_lost(
    shell: tuple[Path, dict[str, str]], marker: str, slug: str | None
) -> None:
    """Never widen a lost selection: without the slug or the approved file name nothing is downloaded."""
    cwd, env = shell
    _seed_competition(env, "local-demo")
    if slug is not None:
        (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").write_text(slug + "\n", encoding="utf-8", newline="\n")
    else:
        (Path(env["TMPDIR"]) / "kaggle-slug-workflow-test").unlink()

    result = _run(_block("kaggle", marker), shell, _DOWNLOAD_STUB)

    assert result.returncode == 1
    assert "! BLOCKED" in result.stdout
    assert not (cwd / "download-args").exists()


@skip_no_symlink
def test_generation_block_replaces_linked_output_sentinel(shell: tuple[Path, dict[str, str]]) -> None:
    """A link planted at the notebook-path session file is replaced by a regular file; its target stays untouched."""
    cwd, env = shell
    _seed_competition(env)
    (cwd / "plugins/cc_foundry/agents").mkdir(parents=True)
    (cwd / "plugins/cc_foundry/agents/sw-engineer.md").write_text("agent\n", encoding="utf-8")
    (cwd / ".temp/kaggle").mkdir(parents=True)
    (cwd / ".temp/kaggle/context.raw.md").write_text("context\n", encoding="utf-8")
    victim = cwd / "victim.txt"
    victim.write_text("untouched\n", encoding="utf-8")
    sentinel = Path(env["TMPDIR"]) / "kaggle-outfile-workflow-test"
    sentinel.symlink_to(victim)

    result = _run(_block("kaggle", "FOUNDRY_AVAILABLE="), shell)

    assert result.returncode == 0, result.stdout + result.stderr
    assert victim.read_text(encoding="utf-8") == "untouched\n"
    assert not sentinel.is_symlink()
    assert sentinel.read_text(encoding="utf-8").startswith(".experiments/kaggle/")


@pytest.mark.skipif(sys.platform == "win32", reason="a read-only leftover needs POSIX permissions")
def test_generation_block_replaces_unwritable_mode_sentinel_of_earlier_run(shell: tuple[Path, dict[str, str]]) -> None:
    """A read-only mode file left by a full run cannot make Step 4 verify an inference-only notebook as full."""
    cwd, env = shell
    _seed_competition(env)
    (cwd / "plugins/cc_foundry/agents").mkdir(parents=True)
    (cwd / "plugins/cc_foundry/agents/sw-engineer.md").write_text("agent\n", encoding="utf-8")
    (cwd / ".temp/kaggle").mkdir(parents=True)
    (cwd / ".temp/kaggle/context.raw.md").write_text("context\n", encoding="utf-8")
    sentinels = Path(env["TMPDIR"])
    (sentinels / "kaggle-inference-only-workflow-test").write_text("true\n", encoding="utf-8")
    stale = sentinels / "kaggle-mode-workflow-test"
    stale.write_text("full\n", encoding="utf-8")
    stale.chmod(0o400)

    result = _run(_block("kaggle", "FOUNDRY_AVAILABLE="), shell)

    assert result.returncode == 0, result.stdout + result.stderr
    assert stale.read_text(encoding="utf-8") == "inference-only\n"


def test_full_listing_page_without_a_sample_match_stops_as_partial(shell: tuple[Path, dict[str, str]]) -> None:
    """A full 200-row page with no sample match is partial, never "no sample submission".

    The sample may sit on a later page, so the block prints the partial warning and does not claim absence.
    """
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "".join(f"file_{index}.csv,1\n" for index in range(200))

    result = _run(_grounding_block(), shell, _grounding_stub("touch DOWNLOADED"))

    assert result.returncode == 0, result.stderr
    assert "! PARTIAL" in result.stdout
    assert "no sample submission identified" not in result.stdout
    assert not (cwd / "DOWNLOADED").exists()


def test_listing_one_row_short_of_a_full_page_is_not_partial(shell: tuple[Path, dict[str, str]]) -> None:
    """A 199-row listing fits the page: the header line must not make it look full.

    With no sample match the block reports the absent sample instead of a partial page, as it did before the page check
    suppressed that result.
    """
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "".join(f"file_{index}.csv,1\n" for index in range(199))

    result = _run(_grounding_block(), shell, _grounding_stub("touch DOWNLOADED"))

    assert result.returncode == 0, result.stderr
    assert "! PARTIAL" not in result.stdout
    assert "no sample submission identified" in result.stdout
    assert not (cwd / "DOWNLOADED").exists()


def test_sample_failure_keeps_cli_diagnostic_without_guessing_cause(shell: tuple[Path, dict[str, str]]) -> None:
    """Keep a failed selected-file download ungrounded without inventing an HTTP diagnosis.

    The CLI's error must survive alongside the blocked status rather than being replaced with a guessed rules error.
    """
    _, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"

    result = _run(_grounding_block(), shell, _grounding_stub('echo "download unavailable" >&2; return 1'))

    assert result.returncode == 1
    assert "download unavailable" in result.stderr
    assert "submission format as ungrounded" in result.stdout
    assert "malformed slug" not in result.stdout.split("! BLOCKED — sample download failed", 1)[-1]
    assert "rules not accepted" not in result.stdout


def test_sample_zip_is_extracted_before_reading_header(shell: tuple[Path, dict[str, str]]) -> None:
    """Extract a compressed single-file download before reading its CSV header.

    A ZIP-only payload must yield the expected file bytes and printed CSV header through the shipped extraction path.
    """
    cwd, env = shell
    _seed_competition(env)
    env["LISTING_ROWS"] = "SampleSubmission.csv,12\n"
    data = cwd / ".experiments/kaggle/data/example"
    data.mkdir(parents=True)
    with zipfile.ZipFile(data / "SampleSubmission.csv.zip", "w") as archive:
        archive.writestr("SampleSubmission.csv", "id,target\n1,0\n")

    result = _run(_grounding_block(), shell, _grounding_stub())

    assert result.returncode == 0, result.stderr
    assert "id,target\n1,0" in result.stdout
    assert (data / "SampleSubmission.csv").read_bytes() == b"id,target\n1,0\n"


#: Distinguishes the (b) resume writer from the Step 3 pre-spawn block, which only reads that sentinel.
_RESUME_WRITE = 'write_sentinel.py" "${TMPDIR:-/tmp}/kaggle-resume-'


def _seed_outfile(env: dict[str, str], path: str) -> None:
    """Persist the notebook path the Step 3 pre-spawn block writes, so later blocks reload it in a fresh shell."""
    (Path(env["TMPDIR"]) / "kaggle-outfile-workflow-test").write_text(path + "\n", encoding="utf-8", newline="\n")


@pytest.mark.parametrize("inference", ["false", "true"])
def test_editor_reloads_output_and_prints_path_without_code_cli(
    shell: tuple[Path, dict[str, str]], inference: str
) -> None:
    """Print a usable notebook path when the editor CLI is absent.

    Fresh shells reload the persisted notebook path, including the inference suffix, before reporting its location.
    """
    _, env = shell
    suffix = "-inference" if inference == "true" else ""
    _seed_outfile(env, f".experiments/kaggle/example{suffix}.py")
    stub = 'command() { case "$*" in "-v code") return 1;; *) builtin command "$@";; esac; }\n'

    result = _run(_block("kaggle", "command -v code"), shell, stub)

    assert result.returncode == 0, result.stderr
    assert f".experiments/kaggle/example{suffix}.py" in result.stdout


def test_editor_launch_receives_rehydrated_notebook_path(shell: tuple[Path, dict[str, str]]) -> None:
    """Pass the generated notebook path to an available editor in a fresh shell.

    An inference notebook's persisted path must survive the shell boundary and appear in the editor's argument.
    """
    cwd, env = shell
    _seed_outfile(env, ".experiments/kaggle/example-inference.py")

    result = _run(_block("kaggle", "command -v code"), shell, 'code() { printf "%s\\n" "$@" > editor-args; }\n')

    assert result.returncode == 0, result.stderr
    assert (cwd / "editor-args").read_text(encoding="utf-8") == ".experiments/kaggle/example-inference.py\n"


def test_resume_block_copies_the_persisted_notebook_path(shell: tuple[Path, dict[str, str]]) -> None:
    """The extend path hands the persisted notebook path to Step 3's resume reload unchanged."""
    _, env = shell
    _seed_outfile(env, ".experiments/kaggle/example-inference.py")

    result = _run(_block("kaggle", _RESUME_WRITE), shell)

    assert result.returncode == 0, result.stderr
    resume = Path(env["TMPDIR"]) / "kaggle-resume-workflow-test"
    assert resume.read_text(encoding="utf-8") == ".experiments/kaggle/example-inference.py\n"


@pytest.mark.parametrize("marker", ["command -v code", _RESUME_WRITE, "=== Cell count ==="])
def test_later_notebook_blocks_stop_when_the_path_sentinel_is_missing(
    shell: tuple[Path, dict[str, str]], marker: str
) -> None:
    """Blocks that reload the notebook path stop with a visible message when Step 3 never persisted it."""
    result = _run(_block("kaggle", marker), shell)

    assert result.returncode == 1
    assert "! BLOCKED — notebook path missing; Step 3 must run first" in result.stdout


def test_pre_spawn_block_stops_when_the_notebook_path_cannot_be_persisted(shell: tuple[Path, dict[str, str]]) -> None:
    """A failed notebook-path write stops the block before the mode line, so no stale path from an earlier run is used.

    A directory in the sentinel's place makes the redirect fail on every OS, root and Windows included.
    """
    cwd, env = shell
    _seed_competition(env)
    (cwd / "plugins/cc_foundry/agents").mkdir(parents=True)
    (cwd / "plugins/cc_foundry/agents/sw-engineer.md").write_text("agent\n", encoding="utf-8", newline="\n")
    (cwd / ".temp/kaggle").mkdir(parents=True)
    (cwd / ".temp/kaggle/context.raw.md").write_text("competition context\n", encoding="utf-8", newline="\n")
    (Path(env["TMPDIR"]) / "kaggle-outfile-workflow-test").mkdir()

    result = _run(_block("kaggle", "FOUNDRY_AVAILABLE="), shell)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "! BLOCKED — cannot write sentinel" in result.stderr
    assert "Mode:" not in result.stdout
    assert not (Path(env["TMPDIR"]) / "kaggle-mode-workflow-test").exists()


def test_context_fence_precedes_foundry_exit_and_contract_output() -> None:
    """Raw staging must be fenced and consumed even when the foundry check stops generation."""
    lines = _block("kaggle", "FOUNDRY_AVAILABLE=").splitlines()
    gate = next(i for i, line in enumerate(lines) if line.startswith('[ -z "$FOUNDRY_AVAILABLE" ]'))
    fence = next(i for i, line in enumerate(lines) if "fence_untrusted.py" in line and "context.raw.md" in line)
    first_print = next(i for i, line in enumerate(lines) if line.startswith(("echo ", "cat ")))
    assert fence < gate < first_print
    assert "|| exit 1" in lines[fence]
