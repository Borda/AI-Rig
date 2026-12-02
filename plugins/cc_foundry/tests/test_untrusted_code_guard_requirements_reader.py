"""The guard reads requirement strings and requirements files through the shared reader, as pip reads them.

A name followed by further name characters and no operator is unmodeled input, never that name. A byte-order-marked
routing option, a quoted routing token and a continuation that ends at a comment line are read as pip reads them, and a
changed file reached through an unchanged include is reported as a dependency source the report did not compare.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import _env_plan as env_plan
import pytest
import untrusted_code_guard as guard

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}  # fmt: skip


def _commit(repo: Path, files: dict[str, str]) -> str:
    """Write ``files`` into ``repo``, commit them and return the commit id."""
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    env = {**os.environ, **_GIT_ENV}
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "c"], check=True, env=env)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, env=env, capture_output=True, text=True
    ).stdout.strip()


def test_installed_name_equals_trusted_name() -> None:
    """Trailing name characters after a requirement name make the line unmodeled input, not a declaration of it."""
    declarations, marks = guard._requirements_file("requests x\nidna==3.7\n")

    assert [name for name, _, _ in declarations] == ["idna"]
    assert "unmodeled requirements input: requests x" in marks


def _repo(tmp_path: Path) -> Path:
    """Create an empty repository with a fixed identity."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env={**os.environ, **_GIT_ENV})
    return repo


def test_requirements_file_read_as_pip_reads_it(tmp_path: Path) -> None:
    """BOM-prefixed routing, quoted routing tokens and a continuation ending at a comment all read as pip reads them."""
    repo = _repo(tmp_path)
    base = _commit(repo, {"requirements.txt": "requests==2.32.3\n"})
    head = _commit(repo, {"requirements.txt": "﻿--index-url https://p.invalid/simple\nrequests==2.32.3\n"})
    tree = sorted(guard._tree_entries(str(repo), head))
    report, _ = guard._dependency_report(str(repo), base, head, tree, guard._changed_paths(str(repo), base, head))

    assert report["index_overrides"] == ["requirements option --index-url"]
    assert guard.requirements_line_kinds("--pre '--index-url' https://p.invalid/simple") == {"neutral", "route"}
    assert guard.requirements_logical_lines("requests==2.32.3 \\\n# pinned\nidna\n") == ["requests==2.32.3", "idna"]


def test_unmodeled_build_constraint_option_stays_routing() -> None:
    """An option outside the shared table, such as ``--build-constraint``, keeps routing so no reader follows it."""
    assert guard.requirements_line_options("--build-constraint bc.txt") == [("--build-constraint", "route", "")]
    assert env_plan.line_options("--build-constraint bc.txt") == [("--build-constraint", "route", "")]


def test_dependency_report_detects_source_replacement(tmp_path: Path) -> None:
    """A changed include target and a changed VCS fragment are visible in the contributor-code risk report."""
    repo = _repo(tmp_path)
    base = _commit(repo, {"requirements.txt": "-r deps/base.in\n", "deps/base.in": "requests==2.32.3\n"})
    head = _commit(repo, {"deps/base.in": "requests @ https://p.invalid/requests-2.32.3-py3-none-any.whl\n"})
    tree = sorted(guard._tree_entries(str(repo), head))
    _, findings = guard._dependency_report(str(repo), base, head, tree, guard._changed_paths(str(repo), base, head))

    assert ("dependency_source_unchecked", "deps/base.in") in {(f["category"], f["path"]) for f in findings}
    assert guard._requirement("demo @ git+https://x.invalid/r.git#subdirectory=a") != guard._requirement(
        "demo @ git+https://x.invalid/r.git#subdirectory=b"
    )


def test_present_manifest_read_failure_is_reported_by_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Distinguish a failed read of the head manifest from a manifest removed from the head."""
    repo = _repo(tmp_path)
    base = _commit(repo, {"uv.toml": "index = []\n", "setup.cfg": "[options]\n"})
    (repo / "setup.cfg").unlink()
    head = _commit(repo, {"uv.toml": "[pip]\nno-index = true\n"})
    git = guard._git

    def unreadable(repo: str, *args: str) -> bytes:
        """Fail only the read of the present head manifest."""
        if args == ("cat-file", "blob", f"{head}:uv.toml"):
            raise guard.GuardError("object read failed")
        return git(repo, *args)

    monkeypatch.setattr(guard, "_git", unreadable)
    report = guard.build_report(str(repo), head, base, False)

    assert report["dependencies"]["unparsed"] == ["uv.toml"]
    assert report["dependencies"]["index_overrides"] == []
    assert any("git-blob-read-failed" in item["excerpt"] for item in report["findings"])


@pytest.mark.parametrize(
    "filename",
    [
        pytest.param("demo.zip ; os_name == 'nt'", id="archive-with-marker"),
        pytest.param("demo.TXZ", id="compressed-tar"),
        pytest.param("demo.whl[extra]", id="archive-with-extras"),
    ],
)
def test_archive_is_not_counted_as_an_index_requirement(filename: str) -> None:
    """A local archive never supplies a name for dependency trust."""
    declarations, marks = guard._requirements_file(f"{filename}\nplain>=1\n")

    assert declarations == [("plain", ">=1", False)]
    assert marks == [f"unmodeled requirements input: {filename}"]


def test_bom_wins_over_the_requirements_encoding_cookie(tmp_path: Path) -> None:
    """A UTF-8 BOM makes the cookie a comment and preserves the dependency declaration."""
    repo = _repo(tmp_path)
    content = "\ufeff# coding: latin-1\nidna==3.7\n"
    head = _commit(repo, {"requirements.txt": content})

    report = guard.build_report(str(repo), head, None, True)

    assert report["dependencies"]["added"] == ["idna"]
    assert report["dependencies"]["index_overrides"] == []


def test_guard_redacts_credentials_before_shortening_findings(tmp_path: Path) -> None:
    """Keep the useful host and path in a finding while removing its URL credentials."""
    repo = _repo(tmp_path)
    url = f"https://{'u' * 400}:first@second@proxy.invalid/simple?token=other"
    head = _commit(repo, {"setup.py": f"import subprocess\nsubprocess.run('curl {url}', shell=True)\n"})

    report = guard.build_report(str(repo), head, None, True)

    excerpts = [item["excerpt"] for item in report["findings"]]
    assert any("https://***@proxy.invalid/simple?token=***" in excerpt for excerpt in excerpts)
    assert all(secret not in str(report) for secret in ("u" * 20, "first@second", "token=other"))
