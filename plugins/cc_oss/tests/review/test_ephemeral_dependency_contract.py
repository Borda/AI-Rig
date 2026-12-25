"""Guard the oss:review rule that closes a missing-package evidence gap with an ephemeral overlay run.

A real review reported "hotcoco 1.1.0 not installed, so the parity claims were never run" as a confidence gap while the
PR's own ``pyproject.toml`` declared ``hotcoco>=1.1.0,<1.2`` and a matching wheel existed for the host. These tests pin
the replacement contract: only packages the base branch already declares, wheel-only on the default index, a non-
executing fetch into a run-local directory followed by a separate test run, an overlay that never touches the project
environment. A name the base or the user routes off the default index, or whose routing cannot be determined, is never
fetched from PyPI.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import pytest

_TEMPLATES = Path(__file__).resolve().parents[2] / "skills/review/templates"


@cache
def _template(name: str) -> str:
    """Read one review template as the orchestrator loads it; the shipped text is immutable during a run."""
    return (_TEMPLATES / name).read_text(encoding="utf-8")


def _procedure() -> str:
    """Return the missing-package procedure block from the agent prompts."""
    text = _template("agent-prompts.md")
    start = text.index("**Missing-package evidence gap")
    return text[start : text.index("**Spawn slots", start)]


@pytest.mark.parametrize(
    "marker",
    [
        # The overlay runs only where the review already executes PR code; a read-only reviewer keeps the gap.
        pytest.param("(every agent)", id="scope-applies-to-every-agent"),
        pytest.param("Agent 2's targeted tests also execute PR code", id="scope-gate-is-existing-pr-code-run"),
        pytest.param("read-only sandbox) keeps the gap with that reason", id="scope-read-only-reviewer-keeps-gap"),
        # Each command is approved at its own prompt; earlier wording read as licence to allow-list `uv run`.
        pytest.param(
            "the harness permission prompt for each exact command is the approval", id="approval-prompt-is-approval"
        ),
        pytest.param(
            "never add a reusable `uv pip install`, `uv run` or `pip` allow entry",
            id="approval-no-reusable-allow-entry",
        ),
        pytest.param("a denial keeps the gap with the denial as evidence", id="approval-denial-keeps-gap"),
        # Names come from the base branch, so a contributor cannot choose what the reviewer downloads and runs.
        pytest.param(
            "only a name the PR's base already declares (`git show <base sha>:<file>`)", id="trusted-name-base-declared"
        ),
        pytest.param("`pyproject.toml` (`[project]` dependencies / optional-dependencies", id="trusted-name-pyproject"),
        pytest.param("`requirements*.txt`", id="trusted-name-requirements"),
        pytest.param("use PR-head's spec; cite base + head `file:line`", id="trusted-name-head-spec-with-citations"),
        pytest.param(
            "Never a name, version, or index taken from PR body, comments, commit messages, or code strings",
            id="trusted-name-never-from-untrusted-pr-text",
        ),
        # A name only the PR head declares has no base-branch trust: report it, never install it.
        pytest.param("Name only PR-head declares = new dependency", id="new-dependency-head-only-name-is-new"),
        pytest.param(
            "finding `new dependency <pkg> — verify provenance`, never fetched", id="new-dependency-finding-not-fetch"
        ),
        pytest.param("reason `new dependency, not overlaid`", id="new-dependency-gap-reason"),
        # A source build runs code during the fetch, and another index can serve a squatted name.
        pytest.param(
            "uv pip install --dry-run --only-binary :all: --no-config --no-cache --default-index https://pypi.org/simple "
            "--python <env-python> '<pkg><spec>'`",
            id="default-index-support-check-wheel-only-default-index",
        ),
        pytest.param("its `+ <name>==<ver>` lines = overlay set", id="default-index-dry-run-lists-overlay-set"),
        pytest.param("--only-binary :all: --no-deps", id="default-index-pip-fallback-wheel-only"),
        pytest.param(
            "-m pip download --isolated --index-url https://pypi.org/simple",
            id="default-index-pip-download-default-index-only",
        ),
        pytest.param(
            "-m pip install --isolated --index-url https://pypi.org/simple",
            id="default-index-pip-install-default-index-only",
        ),
        # A direct reference picks the download host; a quote in a marker ends the shell word early.
        pytest.param(
            "PR-head spec = untrusted text → enters a command only as a pure version range", id="head-spec-range-only"
        ),
        pytest.param("only letters, digits, spaces, `. , * + ! - _ = < > ~`", id="head-spec-character-gate"),
        pytest.param("extras + env marker never passed", id="head-spec-no-extras-or-marker"),
        pytest.param(
            "finding `non-index dependency reference <pkg>`, never fetched", id="head-spec-direct-reference-finding"
        ),
        pytest.param("gap reason `head specifier not a version range`", id="head-spec-gap-reason"),
        pytest.param("`'<pkg><spec>'` stays one shell word", id="head-spec-single-shell-word"),
        # A name routed to a private index is never fetched from PyPI, where a same-named squat may exist.
        pytest.param("**Index routing + `uv` env (fail closed, before any index read)**", id="routing-step"),
        pytest.param(
            "Check requested name before step 3, every other overlay-set name before step 4",
            id="routing-every-overlay-name",
        ),
        pytest.param(
            "`pyproject.toml` `[[tool.uv.index]]`, `[tool.uv.sources]`, `[tool.uv]` `index-url`/`extra-index-url`/"
            "`find-links`, `[tool.uv.pip]`",
            id="routing-base-uv-routing",
        ),
        pytest.param(
            "other tools' source tables (`[[tool.poetry.source]]`, `[[tool.pdm.source]]`)", id="routing-other-tools"
        ),
        pytest.param(
            "`requirements*.txt`/`constraints*.txt` + every file they include", id="routing-requirements-options"
        ),
        pytest.param('(`uv.lock` must say `registry = "https://pypi.org/simple"`)', id="routing-lock-source"),
        pytest.param(
            "`PIP_INDEX_URL`, `PIP_EXTRA_INDEX_URL`, `PIP_FIND_LINKS`, `PIP_NO_INDEX`, `PIP_CONFIG_FILE` set (even empty)",
            id="routing-user-index-variables",
        ),
        pytest.param("index/find-links setting in user or system `uv.toml`", id="routing-user-uv-config"),
        pytest.param("key in `<env-python> -m pip config list`", id="routing-user-pip-config"),
        pytest.param("`[[tool.uv.index]]` without `explicit = true`", id="routing-global-index-routes-all"),
        pytest.param("or routing undeterminable", id="routing-undetermined-fails-closed"),
        pytest.param("never fetched; gap stays, reason `non-default index dependency <pkg>`", id="routing-routed-gap"),
        pytest.param("never its value (may hold credentials)", id="routing-no-credential-values"),
        pytest.param("Never strip, override or replace a user index setting to reach PyPI", id="routing-never-strip"),
        # Routing set only in a CI workflow once passed every filename check, so a public squat was fetched and run.
        pytest.param("project's own + its uv workspace root", id="routing-scan-workspace-root-pyproject"),
        pytest.param(
            "every other requirements-format file (`*.in`, files under `requirements/`) + every "
            "`-r`/`--requirement`/`-c`/`--constraint` target, recursively",
            id="routing-scan-requirements-directories-and-nested-includes",
        ),
        pytest.param(
            "`Pipfile` `[[source]]` + package `index` key, `Pipfile.lock` `_meta.sources` + package `index`",
            id="routing-scan-pipfile-sources",
        ),
        pytest.param(
            "Base content scan (parsed list names files; routing set elsewhere goes unseen)", id="routing-scan-scan"
        ),
        pytest.param(
            "git grep -n -I -i -E -e 'index[-_]?url|find[-_]links|no[-_]index|", id="routing-scan-scan-command"
        ),
        pytest.param(
            "any other hit (CI workflow or Dockerfile `PIP_INDEX_URL`/`UV_INDEX_URL`",
            id="routing-scan-ci-and-docker-hits-count",
        ),
        pytest.param(
            "→ every name's routing undetermined. Scan can't run → undetermined", id="routing-scan-scan-fails-closed"
        ),
        pytest.param(
            "Pip or not, read every pip config file directly for those keys", id="routing-scan-pip-config-without-pip"
        ),
        pytest.param("legacy `~/.pip/pip.conf`", id="routing-scan-legacy-user-pip-config"),
        pytest.param(
            "`C:\\ProgramData\\pip\\pip.ini`, `%APPDATA%\\pip\\pip.ini`", id="routing-scan-windows-pip-config"
        ),
        pytest.param(
            "content-scan hit outside parsed sources) → never fetched", id="routing-scan-scan-hit-routes-name"
        ),
        # Clearing a fixed list missed `UV_OVERRIDE` and `UV_CONSTRAINT`; pip still loads global and site config.
        pytest.param(
            "any beyond `UV_CACHE_DIR`, `UV_NO_CACHE`, `UV_NO_PROGRESS`, `UV_NO_CONFIG`, `UV_LINK_MODE`, `UV_PYTHON`, "
            "`UV_MANAGED_PYTHON`, `UV_NO_MANAGED_PYTHON`",
            id="resolver-env-allow-list",
        ),
        pytest.param("gap stays, reason `uv environment overrides set: <names>`", id="resolver-env-override-gap"),
        pytest.param(
            "`UV_OVERRIDE`, `UV_CONSTRAINT`, `UV_EXCLUDE`, `UV_TORCH_BACKEND`, `UV_INSECURE_HOST`",
            id="resolver-env-names",
        ),
        pytest.param("never unset or empty them to force a run", id="resolver-env-never-cleared"),
        pytest.param("Step 2 passed + `--no-config`", id="resolver-env-default-index-only-after-checks"),
        pytest.param(
            "PIP_CONFIG_FILE=/dev/null <env-python> -m pip download --isolated",
            id="resolver-env-pip-download-no-config",
        ),
        pytest.param(
            "PIP_CONFIG_FILE=/dev/null <env-python> -m pip install --isolated", id="resolver-env-pip-install-no-config"
        ),
        pytest.param("global + site `pip.conf` still load under it", id="resolver-env-isolated-limit-stated"),
        pytest.param(
            "step 2 routing check first (its `pip config list` covers", id="resolver-env-pip-fallback-routing-first"
        ),
        # The fetch runs no code; the run has no network. Neither approval carries the other's risk.
        pytest.param("**Fetch (no code runs)**", id="fetch-run-fetch-step"),
        pytest.param(
            "`uv pip install --only-binary :all: --no-deps --no-config --no-cache --default-index https://pypi.org/simple "
            "--python <env-python> --target \"$RUN_DIR/dep-overlay\" '<name>==<ver>' …`",
            id="fetch-run-fetch-into-run-local-target",
        ),
        pytest.param("**Run (separate command, no network)**", id="fetch-run-run-step"),
        pytest.param(
            '`PYTHONPATH="$RUN_DIR/dep-overlay" <env-python> -m pytest <tests> -p no:cacheprovider`',
            id="fetch-run-run-over-overlay",
        ),
        pytest.param("Never fetch and run in one command (`uv run --with …`)", id="fetch-run-no-combined-command"),
        # A review never changes the project environment.
        pytest.param(
            "`uv pip list --python <env-python>` before fetch and after run must be identical",
            id="write-scope-env-identity-check",
        ),
        pytest.param(
            'Never `uv pip install` without `--dry-run` or `--target "$RUN_DIR/dep-overlay"`',
            id="write-scope-no-project-env-install",
        ),
        pytest.param("Never `uv sync`, `uv add`", id="write-scope-no-project-env-sync"),
        pytest.param(
            "`pip install` into project or global env, sdist build, or `--extra-index-url`",
            id="write-scope-no-global-or-index",
        ),
        # An editable install of another tree would test the wrong checkout.
        pytest.param("path must be the reviewed checkout", id="origin-proof"),
        # The provisioning record is read first; it never widens what may be fetched or run.
        pytest.param(
            "is a contribution finding `<pkg>: gated (<gate_reason>)` and is never fetched", id="record-gated"
        ),
        pytest.param(
            "their per-command permission prompt stays that fallback's approval", id="record-overlay-approval"
        ),
    ],
)
def test_procedure_states_the_rule(marker: str) -> None:
    """The procedure keeps each approval, trust, routing and write-scope rule; the comment above a group says why.

    These statements are the only control: an agent follows the text, and no script checks the commands it composes.
    """
    assert marker in _procedure()


@pytest.mark.parametrize(
    "superseded",
    [
        pytest.param("needs no extra approval", id="blanket-no-approval-claim"),
        pytest.param("env -u UV_CONFIG_FILE", id="env-unset-prefix"),
        pytest.param("`not on default index`", id="absence-only-reason"),
        pytest.param("uv run --no-project", id="combined-download-and-execute"),
    ],
)
def test_superseded_wording_is_gone(superseded: str) -> None:
    """Retired procedure wording stays removed: blanket no-approval, silent index clearing, combined fetch-and-run.

    Each phrase once licensed an unsafe shortcut (allow-listing `uv run`, stripping a user's index settings so PyPI
    answered, or downloading and executing in one command), so its reappearance is a regression.
    """
    assert superseded not in _procedure()
