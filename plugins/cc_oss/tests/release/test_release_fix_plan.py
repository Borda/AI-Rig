"""Run the release fix record against real repositories: ownership, bases, resume, pull requests and landing proof."""

from __future__ import annotations

import json
import os
import shlex
import shutil
from pathlib import Path
from typing import Any

import pytest
import release_fix_plan as rfp
from _review_repo_builder import commit, git, init_repo

_PR_URL = "https://github.com/acme/demo/pull/7"
_IO = {"slug": "io", "findings": ["R1"], "files": ["src/io.py"]}
_DOCS = {"slug": "docs", "findings": ["P1"], "files": ["README.md"]}

Result = tuple[int, list[str]]


def _row(issue: str, kind: str = "release") -> dict[str, Any]:
    """Return a complete new finding."""
    return {"class": kind, "severity": "high", "issue": issue, "location": "setup.cfg:1", "sources": "review"}


class ReleaseRun:
    """A repository with a ``main`` branch, a release branch cut from it and one new set of fixes."""

    def __init__(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys = capsys
        self.repo = init_repo(tmp_path / "repo")
        self.fork = commit(self.repo, {"src/io.py": "old\n", "README.md": "old\n", ".gitignore": "*.local\n"})
        git(self.repo, "branch", "-M", "main")
        remote = (tmp_path / "acme" / "demo.git").as_posix()
        git(self.repo, "clone", "--quiet", "--bare", ".", remote)
        git(self.repo, "remote", "add", "upstream", remote)
        git(self.repo, "fetch", "--quiet", "upstream")
        git(self.repo, "checkout", "--quiet", "-b", "release")
        self.end = commit(self.repo, {"notes.txt": "release preparation\n"})
        self.pin()
        assert self.save(*map(_row, ("one", "two", "three")), _row("old", "pre-existing")) == ["R1", "R2", "R3", "P1"]
        self.set = self.add()

    @property
    def record(self) -> Path:
        """Return the record directory of the release branch."""
        return self.set.parent

    def pin_again(self) -> None:
        """Pin the same head a second time in one run."""
        assert self.run("pin", "--end", self.end)[0] == 0

    def phase(self, mode: str, phase: str) -> None:
        """Put the run into one part without the commands that lead there."""
        path = self.record / "run.json"
        values = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**values, "mode": mode, "phase": phase}), encoding="utf-8")

    def add(self) -> Path:
        """Create a set of fixes for the pinned head and return its directory."""
        code, lines = self.run("add")
        assert code == 0, lines
        return Path(lines[-1].removeprefix("SET="))

    def begin(self, mode: str = "prepare") -> None:
        """Begin a run unless one is about to pin its head."""
        if ("begun" if mode == "prepare" else "") not in self.lines("RUN=phase\t"):
            assert self.run("begin", f"mode={mode}")[0] == 0

    def pin(self, mode: str = "prepare", *extra: str) -> list[str]:
        """Audit the current head, the way a later run would, and return what landed since that run began."""
        self.begin(mode)
        self.end = git(self.repo, "rev-parse", "release")
        code, lines = self.run("pin", "version=v1.3.0", "--end", self.end, *extra)
        assert (code, lines[0]) == (0, f"AUDITED_END={self.end}"), lines
        return lines[1:]

    def save(self, *rows: dict[str, Any]) -> list[str]:
        """Save findings and return their IDs."""
        path = self.repo.parent / "rows.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        code, lines = self.run("save", "--findings", str(path))
        assert code == 0, lines
        return [line.split("\t")[0].removeprefix("ID=") for line in lines]

    def resolve(self, *ids: str) -> None:
        """Save findings as solved, every one of them unless some are named."""
        self.save(*({"id": one, "state": "resolved", "reason": "gone"} for one in ids or ("R1", "R2", "R3", "P1")))

    def checks(self) -> list[str]:
        """Return the findings the audit still has to look at again."""
        return [row.split("\t")[0] for row in self.lines("CHECK=")]

    def table(self, *extra: str) -> list[str]:
        """Return the rendered findings."""
        return self.run("table", *extra)[1]

    def plan(self, **changes: Any) -> None:
        """Write ``plan.json`` for two in-place packages, with the given fields replaced."""
        plan = {
            "version": "v1.3.0",
            "route": "in-place",
            "end": self.end,
            "target": "main",
            "remote": "upstream",
            "selected": ["R1", "P1"],
            "lead": [],
            "packages": [_IO, _DOCS],
        }
        (self.set / "plan.json").write_text(json.dumps({**plan, **changes}), encoding="utf-8")

    def run(self, command: str, *extra: str) -> Result:
        """Run one command for the release branch and return its exit code and report lines."""
        code = rfp.main([command, "--branch", "release", "--repo-root", str(self.repo), *extra])
        return code, self.capsys.readouterr().out.splitlines()

    def states(self) -> dict[str, str]:
        """Return the state column of every package that ``show`` reports."""
        code, lines = self.run("show")
        assert code == 0, lines
        rows = [line.split("\t") for line in lines if line.startswith("STATE=")]
        return {row[0].removeprefix("STATE="): row[1] for row in rows}

    def lines(self, start: str, new_run: str = "") -> list[str]:
        """Return what follows a prefix in the lines of ``show``."""
        if new_run:
            self.begin(new_run)
        code, lines = self.run("show")
        assert code == 0, lines
        return [line.removeprefix(start) for line in lines if line.startswith(start)]

    def steps(self, new_run: str = "") -> dict[str, list[str]]:
        """Return the next step of every package with its reason or command."""
        rows = [row.split("\t") for row in self.lines("NEXT=", new_run)]
        return {row[0]: row[1:] for row in rows}

    def answer(self, word: str, *extra: str, slug: str = "io") -> Result:
        """Save what the user decided about a package."""
        return self.run("answer", "--slug", slug, "--reason", "my words", *extra, word)

    def take_over(self, slug: str = "io") -> None:
        """Run the step that hands a merge on the branch to the audit."""
        step, merge, _ = self.steps()[slug]
        assert step == "here"
        assert self.answer("here", "--commit", merge, slug=slug)[0] == 0

    def gate(self) -> str:
        """Return what the whole run has to do next."""
        return self.lines("GATE=")[0]

    def verify(self, slug: str) -> Result:
        """Accept the current head of a fix branch as the checked commit."""
        tip = git(self.repo, "rev-parse", self.trees()[slug]["branch"])
        return self.run("verify", "--slug", slug, "--commit", tip)

    def trees(self) -> dict[str, dict[str, str]]:
        """Return the recorded branch, worktree and base of each package of the newest set."""
        return json.loads((self.set / "state.json").read_text(encoding="utf-8"))

    def fix(self, slug: str, path: str, text: str = "fixed\n") -> str:
        """Commit one change in a package worktree."""
        return commit(Path(self.trees()[slug]["worktree"]), {path: text}, f"fix {slug}")

    def land(self, slug: str, new_run: str = "") -> None:
        """Run the Git command that ``show`` prints as the next step of a package."""
        step, command = self.steps(new_run)[slug]
        program, *args = shlex.split(command)
        assert (step, program) == ("run", "git")
        git(self.repo, *args)


@pytest.fixture
def run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> ReleaseRun:
    """Provide a release run with nothing started."""
    return ReleaseRun(tmp_path, capsys)


class GitHub:
    """Answer ``gh`` per repository and pull request while Git keeps running for real."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pulls: dict[str, dict[str, Any]] = {}
        self.repository: dict[str, Any] = {}
        self.error = "network down"
        real = rfp._run
        monkeypatch.setattr(
            rfp, "_run", lambda name, args, *rest: self._gh(args) if name == "gh" else real(name, args, *rest)
        )

    def _gh(self, args: list[str]) -> tuple[int, str, str]:
        """Return the requested fields of a known object, or fail like ``gh`` does for an unknown one."""
        known = self.repository if args[:2] == ["repo", "view"] else self.pulls.get(args[2])
        if not known:
            return 1, "", self.error
        return 0, json.dumps({field: known[field] for field in args[args.index("--json") + 1].split(",")}), ""


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    """Provide GitHub without any object."""
    return GitHub(monkeypatch)


class TestPlan:
    """Refusing a plan that could lose a finding or mix two fixes."""

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            pytest.param({"selected": ["R1", "P1", "R2"]}, "finding R2 has no owner", id="unowned-finding"),
            pytest.param({"lead": ["R1"]}, "finding R1 has more than one owner", id="finding-owned-twice"),
            pytest.param({"selected": ["R1"]}, "finding P1 was not selected", id="unselected-finding"),
            pytest.param(
                {"packages": [_IO, {**_DOCS, "files": ["SRC/io.py"]}]},
                "src/io.py is owned by more than one package",
                id="shared-file-ignoring-case",
            ),
            pytest.param(
                {"packages": [_IO, {**_DOCS, "files": ["docs/CHANGELOG.md"]}]},
                "docs/CHANGELOG.md belongs to release preparation",
                id="changelog",
            ),
            pytest.param(
                {"packages": [_IO, {**_DOCS, "files": ["../other.md"]}]},
                "not a plain repository path",
                id="outside-repo",
            ),
            pytest.param({"route": "one-pr"}, "takes at most 1", id="one-pr-with-two-packages"),
            pytest.param(
                {"route": "focused-prs", "target": ""}, "needs its target branch and remote", id="pr-without-target"
            ),
            pytest.param(
                {"route": "focused-prs", "remote": ""}, "needs its target branch and remote", id="pr-without-remote"
            ),
            pytest.param({"route": "elsewhere"}, "route must be one of", id="unknown-route"),
            pytest.param({"end": "HEAD"}, "end is not a full commit id", id="unpinned-end"),
            pytest.param({"selected": ["R1", "P1", "R9"], "lead": ["R9"]}, "R9 is not saved", id="unknown-finding"),
        ],
    )
    def test_unusable_plan_is_refused(self, run: ReleaseRun, changes: dict[str, Any], reason: str) -> None:
        """Each plan defect blocks with its reason before anything is created."""
        run.plan(**changes)
        code, lines = run.run("start")
        assert code == 1
        assert any(line.startswith("! BLOCKED — ") and reason in line for line in lines)

    def test_dependency_manifest_can_be_fixed(self, run: ReleaseRun) -> None:
        """The file holding the version stamp also holds dependencies, so a vulnerable pin stays fixable."""
        run.plan(packages=[_IO, {**_DOCS, "files": ["pyproject.toml"]}])
        assert run.run("start")[0] == 0

    @pytest.mark.parametrize(
        ("package", "reason"),
        [
            pytest.param({"slug": "again", "findings": ["R2"], "files": ["src/io.py"]}, "src/io.py already", id="file"),
            pytest.param({"slug": "again", "findings": ["R1"], "files": ["b.py"]}, "finding R1 already", id="finding"),
            pytest.param({"slug": "io", "findings": ["R2"], "files": ["b.py"]}, "slug io is used in two", id="slug"),
        ],
    )
    def test_second_set_cannot_claim_open_fix(self, run: ReleaseRun, package: dict[str, Any], reason: str) -> None:
        """While a fix is out, a later audit cannot start a second one for the same file or finding."""
        run.plan(selected=["R1"], packages=[_IO])
        assert run.run("start")[0] == 0
        run.set = run.add()
        run.plan(selected=package["findings"], packages=[package])
        code, lines = run.run("start")
        assert code == 1
        assert reason in lines[0]


class TestStart:
    """Creating worktrees on the right base without disturbing anything."""

    @pytest.mark.parametrize(
        ("route", "base", "release_file_present"),
        [
            pytest.param("in-place", "end", True, id="in-place"),
            pytest.param("focused-prs", "fork", False, id="pull-requests"),
        ],
    )
    def test_base_follows_route(self, run: ReleaseRun, route: str, base: str, release_file_present: bool) -> None:
        """Pull-request fixes start at the fork point, without the commits that prepared the release."""
        run.plan(route=route)
        code, lines = run.run("start")
        assert (code, {line.split("\t")[3] for line in lines}) == (0, {getattr(run, base)})
        trees = [Path(entry["worktree"]) for entry in run.trees().values()]
        assert [(tree / "notes.txt").exists() for tree in trees] == [release_file_present] * 2
        assert git(run.repo, "status", "--porcelain", "--untracked-files=no") == ""

    def test_unpushed_target_commits_stay_out_of_pr(self, run: ReleaseRun) -> None:
        """A release prepared on the target branch itself forks from what the remote has, not from the local branch."""
        git(run.repo, "checkout", "--quiet", "main")
        git(run.repo, "merge", "--quiet", "--ff-only", "release")
        run.plan(route="focused-prs")
        assert run.run("start")[1][0].endswith(run.fork)

    def test_unknown_target_creates_nothing(self, run: ReleaseRun) -> None:
        """An unknown remote branch blocks before any worktree or branch exists."""
        run.plan(route="focused-prs", remote="origin")
        assert run.run("start") == (1, ["! BLOCKED — origin/main not found; fetch it first"])
        assert git(run.repo, "branch", "--list", "release-fix-*") == ""

    def test_target_without_common_history_is_named(self, run: ReleaseRun) -> None:
        """A target that shares no commit with the release points to the route that still works."""
        git(run.repo, "checkout", "--quiet", "--orphan", "pages")
        git(run.repo, "commit", "--quiet", "-m", "site")
        git(run.repo, "push", "--quiet", "upstream", "pages")
        git(run.repo, "checkout", "--quiet", "release")
        run.plan(route="focused-prs", target="pages")
        assert run.run("start") == (1, ["! BLOCKED — no common history with upstream/pages; fix it in place"])

    def test_repeated_start_keeps_worker_edits(self, run: ReleaseRun) -> None:
        """A repeated start reports the same worktrees and leaves the work in them alone."""
        run.plan()
        first = run.run("start")
        edited = Path(run.trees()["io"]["worktree"], "src/io.py")
        edited.write_text("half done\n", encoding="utf-8")
        assert (first[0], run.run("start")) == (0, first)
        assert edited.read_text(encoding="utf-8") == "half done\n"

    def test_interrupted_start_is_picked_up(self, run: ReleaseRun, monkeypatch: pytest.MonkeyPatch) -> None:
        """A tree that could not be created is still on record, and the next start creates that one."""
        run.plan(selected=["R1"], packages=[_IO])
        with monkeypatch.context() as patch:
            patch.setattr(rfp, "_create_worktree", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
            assert run.run("start") == (1, ["! BLOCKED — disk full"])
        branch = run.trees()["io"]["branch"]
        git(run.repo, "branch", branch, run.end)
        assert run.run("start")[0] == 0
        assert run.trees()["io"]["branch"] == branch
        assert Path(run.trees()["io"]["worktree"], "src/io.py").is_file()

    @pytest.mark.parametrize("route", ["in-place", "focused-prs"])
    def test_pending_edits_are_named(self, run: ReleaseRun, route: str) -> None:
        """Uncommitted work that would block landing is named before a worker starts; other edits are no obstacle."""
        run.plan(route=route)
        (run.repo / "notes.txt").write_text("unrelated\n", encoding="utf-8")
        (run.repo / "README.md").write_text("mine\n", encoding="utf-8")
        code, lines = run.run("start")
        assert (code, len(lines)) == (1, 1)
        assert "copies of files to fix: README.md" in lines[0]

        git(run.repo, "add", "README.md")
        assert any("staged changes" in line for line in run.run("start")[1])

        git(run.repo, "reset", "--quiet", "--", "README.md")
        git(run.repo, "checkout", "--quiet", "--", "README.md")
        assert run.run("start")[0] == 0

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(("branch", "release-fix-v1.3.0-io"), id="local"),
            pytest.param(("push", "--quiet", "upstream", "HEAD:refs/heads/release-fix-v1.3.0-io"), id="remote"),
        ],
    )
    def test_taken_branch_name_is_numbered(self, run: ReleaseRun, command: tuple[str, ...]) -> None:
        """A fix branch left by an earlier release, here or on the remote, never gets a second history."""
        git(run.repo, *command)
        run.plan(route="focused-prs")
        assert run.run("start")[0] == 0
        assert run.trees()["io"]["branch"] == "release-fix-v1.3.0-io-2"

    def test_file_names_are_literal(self, run: ReleaseRun) -> None:
        """Brackets in an owned file name match only that file, not a similar one changed for the release."""
        commit(run.repo, {"pages/i.tsx": "changed for the release\n"})
        run.pin()
        page = {"slug": "page", "findings": ["R1"], "files": ["pages/[id].tsx"]}
        run.plan(route="one-pr", selected=["R1"], packages=[page])
        assert run.run("start")[0] == 0

    def test_set_keeps_its_route(self, run: ReleaseRun) -> None:
        """Switching from in-place to pull requests never reuses trees that hold the release commits."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.plan(route="focused-prs")
        code, lines = run.run("start")
        assert code == 1
        assert "started from another base" in lines[0]

    def test_code_only_on_release_branch_needs_in_place(self, run: ReleaseRun) -> None:
        """A file the release branch changed cannot be fixed from the fork point."""
        commit(run.repo, {"src/io.py": "changed for release\n"})
        run.pin()
        run.plan(route="focused-prs")
        reason = "package io: src/io.py changed on the release branch only; fix it in place"
        assert run.run("start") == (1, [f"! BLOCKED — {reason}"])

    @pytest.mark.parametrize("audited", [pytest.param(False, id="not-audited"), pytest.param(True, id="audited")])
    def test_moved_release_branch_is_refused(self, run: ReleaseRun, audited: bool) -> None:
        """In-place fixes need the head their findings were judged on."""
        run.plan()
        commit(run.repo, {"other.txt": "later\n"})
        if audited:
            run.pin()
        code, lines = run.run("start")
        assert code == 1
        assert ("not the head this run audited" if audited else "moved past the pinned head") in lines[0]

    def test_worktrees_go_where_the_host_wants_them(self, run: ReleaseRun) -> None:
        """Another host can keep the trees in its own ignored directory."""
        run.plan(selected=["R1"], packages=[_IO])
        assert run.run("start", "--worktrees", ".reports/trees")[0] == 0
        assert Path(run.trees()["io"]["worktree"]).parent == run.repo.resolve() / ".reports" / "trees"
        assert git(run.repo, "status", "--porcelain") == ""


class TestVerify:
    """Accepting the commit whose checks passed, and no other."""

    def test_accepted_work_names_its_commit(self, run: ReleaseRun) -> None:
        """Committed work inside the owned files passes; files a run left behind are named and do not matter."""
        run.plan()
        run.run("start")
        tip = run.fix("io", "src/io.py")
        Path(run.trees()["io"]["worktree"], "uv.lock").write_text("{}\n", encoding="utf-8")
        assert run.verify("io") == (0, [f"VERIFIED=io\t{tip}", "RESIDUE=io\tuv.lock"])
        assert run.states() == {"io": "ready", "docs": "in-work"}

    def test_commit_nobody_checked_is_not_accepted(self, run: ReleaseRun) -> None:
        """A commit added after the checks is neither accepted nor landed, and it is named."""
        tip = _start_and_verify(run)
        later = run.fix("io", "src/io.py", "by hand\n")
        code, lines = run.run("verify", "--slug", "io", "--commit", tip)
        assert (code, lines[0].split(" is at ")[1]) == (1, f"{later}, not at the checked commit {tip}")
        assert f"MOVED=io\t{later}\tnot checked; only the verified commit counts" in run.run("show")[1]
        run.land("io")
        assert git(run.repo, "show", "HEAD:src/io.py") == 'x = "ab"'

    def test_unfinished_and_foreign_work_is_named(self, run: ReleaseRun) -> None:
        """Uncommitted edits and a change outside the owned files are reported in one pass."""
        run.plan()
        run.run("start")
        run.fix("io", "setup.cfg")
        Path(run.trees()["io"]["worktree"], "src/io.py").write_text("draft\n", encoding="utf-8")
        code, lines = run.verify("io")
        assert (code, len(lines)) == (1, 2)
        assert lines[0].endswith("src/io.py")
        assert lines[1].endswith("does not own: setup.cfg")

    def test_reverted_foreign_change_is_seen(self, run: ReleaseRun) -> None:
        """A stray edit stays in the history that lands, so reverting it does not hide it."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.fix("io", "src/io.py")
        run.fix("io", "README.md", "stray\n")
        run.fix("io", "README.md", "old\n")
        code, lines = run.verify("io")
        assert code == 1
        assert "does not own: README.md" in lines[0]

    def test_merge_commit_is_refused(self, run: ReleaseRun) -> None:
        """Files brought in by a merge are not listed per commit, so a merge never counts as verified work."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.fix("io", "src/io.py")
        git(run.repo, "checkout", "--quiet", "-b", "side", run.end)
        commit(run.repo, {"setup.cfg": "foreign\n"})
        git(run.repo, "checkout", "--quiet", "release")
        git(Path(run.trees()["io"]["worktree"]), "merge", "--quiet", "--no-edit", "side")
        code, lines = run.verify("io")
        assert code == 1
        assert any("contains a merge commit" in line for line in lines)

    def test_branch_behind_its_base_is_refused(self, run: ReleaseRun) -> None:
        """A branch reset one commit too far differs from its base but holds no fix."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        git(Path(run.trees()["io"]["worktree"]), "reset", "--quiet", "--hard", run.fork)
        assert run.verify("io") == (
            1,
            ["! BLOCKED — package io: no committed change on top of the commit the fix started from"],
        )

    def test_file_added_later_must_fit_the_route(self, run: ReleaseRun) -> None:
        """A file the release branch changed cannot join a pull-request package after the start either."""
        run.plan(route="one-pr", selected=["R1"], packages=[_IO])
        run.run("start")
        run.plan(route="one-pr", selected=["R1"], packages=[{**_IO, "files": ["src/io.py", "notes.txt"]}])
        assert run.steps()["io"] == ["drop", "notes.txt changed on the release branch only; fix it in place"]
        run.fix("io", "notes.txt")
        assert "changed on the release branch only" in run.verify("io")[1][0]

    def test_verified_fix_outlives_branch_and_worktree(self, run: ReleaseRun) -> None:
        """Cleaning up after a merge, garbage collection included, takes no accepted commit away."""
        _start_and_verify(run)
        entry = run.trees()["io"]
        git(run.repo, "worktree", "remove", "--force", entry["worktree"])
        git(run.repo, "branch", "-D", entry["branch"])
        git(run.repo, "reflog", "expire", "--expire=now", "--all")
        git(run.repo, "gc", "--quiet", "--prune=now")
        assert run.run("start")[0] == 0
        assert run.states() == {"io": "ready"}

    def test_lost_commit_concerns_only_its_package(self, run: ReleaseRun) -> None:
        """A commit that is gone for good leads to a step for that package and leaves the others readable."""
        run.plan()
        run.run("start")
        run.fix("docs", "README.md")
        run.verify("docs")
        state = run.trees()
        state["io"]["tip"] = "a" * 40
        (run.set / "state.json").write_text(json.dumps(state), encoding="utf-8")
        assert {slug: step[0] for slug, step in run.steps().items()} == {"io": "drop", "docs": "run"}


def _start_and_verify(run: ReleaseRun, **plan: Any) -> str:
    """Start the ``io`` package alone, fix it in two commits, verify it and return the accepted tip."""
    run.plan(selected=["R1"], packages=[{**_IO, "files": ["src/io.py", "tests/test_io.py"]}], **plan)
    run.run("start")
    run.fix("io", "tests/test_io.py", "check\n")
    tip = run.fix("io", "src/io.py", 'x = "ab"\n')
    assert run.verify("io") == (0, [f"VERIFIED=io\t{tip}"])
    return tip


def _merge_on_github(run: ReleaseRun, github: GitHub, target: str, strategy: str = "squash") -> str:
    """Merge the ``io`` pull request into a target that moved on, the way GitHub or its user would."""
    branch = run.trees()["io"]["branch"]
    (run.set / "prs.tsv").write_text(f"io\t{_PR_URL}\ndropped\t{_PR_URL}8\n", encoding="utf-8")
    git(run.repo, "checkout", "--quiet", "--detach", target)
    if strategy != "alone":
        commit(run.repo, {"other.txt": "target work\n"}, "target work")
    head, moved = branch, git(run.repo, "rev-parse", "HEAD")
    if strategy.startswith(("late-", "updated-", "rewritten")):
        git(run.repo, "checkout", "--quiet", "--detach", branch)
        if strategy == "updated-branch":
            git(run.repo, "merge", "--quiet", "--no-edit", moved)
        else:
            late = "extra.txt" if strategy == "late-file" else "src/io.py"
            commit(run.repo, {late: 'x = "changed again"\n'}, "late push")
        if strategy == "rewritten":
            git(run.repo, "rebase", "--quiet", "--force-rebase", "--onto", moved, run.trees()["io"]["base"])
        head = git(run.repo, "rev-parse", "HEAD")
        git(run.repo, "checkout", "--quiet", "--detach", moved)
    span = f"{git(run.repo, 'merge-base', moved, head)}..{head}"
    listing = git(run.repo, "log", "--reverse", "--format=%H %s", span).splitlines()
    commits = [{"oid": one.split(" ", 1)[0], "messageHeadline": one.split(" ", 1)[1]} for one in listing]
    files = git(run.repo, "diff", "--name-only", f"{moved}...{head}").splitlines()
    if strategy.endswith("rebase"):
        git(run.repo, "cherry-pick", span)
    elif strategy.endswith("squash") or strategy in ("alone", "rewritten"):
        git(run.repo, "merge", "--quiet", "--squash", head)
        git(run.repo, "commit", "--quiet", "-m", "squashed")
    else:
        git(run.repo, "merge", "--quiet", "--no-ff", "--no-commit", head)
        if strategy == "edited-merge":
            (run.repo / "README.md").write_text("edited in the merge\n", encoding="utf-8")
            git(run.repo, "add", "README.md")
        git(run.repo, "commit", "--quiet", "-m", "merged")
    merge = git(run.repo, "rev-parse", "HEAD")
    head = git(run.repo, "rev-parse", head)
    git(run.repo, "checkout", "--quiet", "release")
    github.pulls[_PR_URL] = {
        "state": "MERGED",
        "mergeCommit": {"oid": merge},
        "headRefName": branch,
        "baseRefName": target,
        "headRefOid": head,
        "commits": commits,
        "files": [{"path": path} for path in files],
    }
    return merge


class TestVerifiedFiles:
    """Binding a verdict to exactly the files the checks ran with."""

    def test_ignored_owned_file_is_named(self, run: ReleaseRun) -> None:
        """A file the checks used but the commit lacks refuses the fix, although Git ignores it."""
        run.plan(selected=["R1"], packages=[{**_IO, "files": ["src/io.py", "settings.local"]}])
        run.run("start")
        Path(run.trees()["io"]["worktree"], "settings.local").write_text("x\n", encoding="utf-8")
        run.fix("io", "src/io.py")
        code, lines = run.verify("io")
        assert (code, lines[0].endswith(": settings.local")) == (1, True)

    @pytest.mark.skipif(os.name == "nt", reason="Windows allows no line break in a file name")
    def test_name_with_a_line_break_is_another_file(self, run: ReleaseRun) -> None:
        """Only the exact owned path counts."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.fix("io", "src/io.py\n")
        code, lines = run.verify("io")
        assert (code, "changed files it does not own" in lines[0]) == (1, True)


class TestFindings:
    """Keeping every finding with its ID, details and state."""

    @pytest.mark.parametrize("kind", ["other-clone", "by-hand", "edited", "two-origins"])
    def test_list_from_elsewhere_is_left_to_the_audit(self, run: ReleaseRun, tmp_path: Path, kind: str) -> None:
        """A list this record did not write is named, not matched row by row, and its IDs are never given away."""
        listed = tmp_path / "open-findings.md"
        run.run("table", "--public", "--out", str(listed))
        own = listed.read_text(encoding="utf-8")
        row = "| R7 | release | critical | somebody else's problem | a.py:1 | open |\n"
        texts = {
            "other-clone": f"{row}\n<!-- findings record abc123 0123456789abcdef -->\n",
            "by-hand": row,
            "edited": own.replace("| R1 |", f"{row}| R1 |"),
            "two-origins": f"{own}{row}<!-- findings record abc123 0123456789abcdef -->\n",
        }
        listed.write_text(texts[kind], encoding="utf-8")
        assert run.pin("prepare", "--open-findings", str(listed)) == [f"OTHER_LIST={listed}"]
        assert [line.split("\t")[0] for line in run.lines("FINDING=")] == ["R1", "R2", "R3", "P1"]
        assert run.save(_row("new")) == ["R8"]

    @pytest.mark.parametrize("closed", [pytest.param(False, id="open-record"), pytest.param(True, id="closed-record")])
    def test_own_list_is_recognised(self, run: ReleaseRun, tmp_path: Path, closed: bool) -> None:
        """A list written here brings no finding back, not even after its record was closed or a formatter ran."""
        listed = tmp_path / "open-findings.md"
        run.run("table", "--public", "--out", str(listed))
        wide = listed.read_text(encoding="utf-8").replace("| -- |", "| ------ |").replace("| R1 |", "| R1     |")
        listed.write_text(wide, encoding="utf-8")
        run.resolve()
        if closed:
            git(run.repo, "tag", "v1.3.0")
            run.run("landed")
            assert run.run("close")[1][0].startswith("CLOSED=")
        assert run.pin("prepare", "--open-findings", str(listed)) == []
        assert len(run.lines("FINDING=")) == (0 if closed else 4)
        assert run.save(_row("new")) == ["R4"]

    def test_missing_list_is_refused(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A list that is named but not there never passes for an empty one."""
        run.begin()
        code, lines = run.run("pin", "--end", run.end, "--open-findings", str(tmp_path / "gone.md"))
        assert (code, lines[0].startswith("! BLOCKED — ")) == (1, True)
        assert run.lines("RUN=phase\t") == ["begun"]

    def test_list_to_read_is_named_until_it_was_read(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A run that lost its context after the pin still learns about the other list, and starts at no old step."""
        listed = tmp_path / "open-findings.md"
        listed.write_text("| R7 | release | critical | x | a.py:1 | open |\n", encoding="utf-8")
        run.begin()
        run.run("note", "next_step=before the pin")
        run.pin("prepare", "--open-findings", str(listed))
        assert (run.lines("RUN=other_list\t"), run.lines("RUN=next_step\t")) == ([str(listed)], [])
        run.run("note", "other_list=")
        assert run.lines("RUN=other_list\t") == []

    @pytest.mark.parametrize("location", ["src/io.py:3", "src/io.py::read", "docs/my file.md", "CI workflow"])
    def test_resolved_finding_gets_a_second_look_when_the_release_changes(self, run: ReleaseRun, location: str) -> None:
        """A closing proof holds for its head only, wherever the finding was and however the proof was worded."""
        run.save({"id": "R1", "location": location, "state": "resolved", "reason": "merged into main as abc"})
        assert run.pin() == []
        head = run.end
        commit(run.repo, {"src/io.py": "changed\n"}, "more work")
        assert run.pin() == [f"CHECK=R1\t{head[:12]}\tmerged into main as abc"]
        assert {row.split("\t")[3] for row in run.lines("FINDING=R1")} == {"resolved"}
        reason = "R1: resolved at an older head; judge again at the audited one and save it"
        assert run.run("landed") == (1, [f"! BLOCKED — {reason}"])
        assert run.lines("RUN=phase\t") == ["pinned"]
        run.resolve("R1")
        assert run.checks() == []
        assert run.run("landed")[0] == 0

    def test_verdict_belongs_to_the_audited_head(self, run: ReleaseRun) -> None:
        """A commit made while the audit runs is not covered by what the audit found solved."""
        commit(run.repo, {"src/io.py": "broken again\n"})
        run.resolve("R1")
        run.pin()
        assert run.checks() == ["R1"]

    def test_verdict_after_the_gate_belongs_to_the_proved_head(self, run: ReleaseRun) -> None:
        """What the landing solved needs no second look at the same release."""
        _start_and_verify(run)
        run.land("io")
        run.run("landed")
        run.resolve("R1")
        assert run.checks() == []
        assert run.pin() == []

    def test_released_finding_needs_no_second_look(self, run: ReleaseRun) -> None:
        """Once a tag holds a fix, later work on the branch no longer concerns its finding."""
        run.resolve("R1")
        git(run.repo, "tag", "v1.3.0")
        commit(run.repo, {"src/io.py": "changed\n"})
        run.pin()
        assert run.checks() == []

    def test_closing_evidence_is_given_with_the_state(self, run: ReleaseRun) -> None:
        """The reason that kept a finding open does not close it."""
        run.save({"id": "R1", "reason": "your action: rerun CI"})
        path = run.repo.parent / "rows.json"
        path.write_text('[{"id": "R1", "state": "resolved"}]', encoding="utf-8")
        code, lines = run.run("save", "--findings", str(path))
        refused = (1, ["! BLOCKED — R1: give the reason together with the state resolved"])
        assert (code, lines) == refused
        run.resolve("R1")
        path.write_text('[{"id": "R1", "state": "resolved"}]', encoding="utf-8")
        assert run.run("save", "--findings", str(path)) == refused

    def test_ids_continue_after_a_closed_record(self, run: ReleaseRun) -> None:
        """A new record of the same branch never gives an old ID to another finding."""
        run.resolve()
        git(run.repo, "tag", "v1.3.0")
        run.run("landed")
        assert run.run("close")[1][0].startswith("CLOSED=")
        run.run("begin", "mode=audit")
        assert run.save(_row("new"), _row("older", "pre-existing")) == ["R4", "P2"]

    def test_saving_one_row_keeps_the_others(self, run: ReleaseRun) -> None:
        """A change names only what changes; nothing else is rewritten or lost."""
        run.save({"id": "R1", "severity": "low"})
        rows = {line.split("\t")[0]: line.split("\t")[2] for line in run.lines("FINDING=")}
        assert rows == {"R1": "low", "R2": "high", "R3": "high", "P1": "high"}

    @pytest.mark.parametrize(
        ("row", "reason"),
        [
            pytest.param({"id": "R1", "state": "waived"}, "R1: a waived finding needs the user's answer", id="waiver"),
            pytest.param({"id": "R1", "state": "resolved"}, "needs its evidence as reason", id="no-evidence"),
            pytest.param({"id": "R4", **_row("x")}, "R4 is not in this record; leave out the id", id="unknown-id"),
            pytest.param({"issue": "x", "class": "mine"}, "class must be one of", id="class"),
            pytest.param({"id": "R1", "status": "open"}, "unknown field status", id="misspelt-field"),
            pytest.param({"id": "one"}, "'one' is not a finding ID", id="invalid-id"),
        ],
    )
    def test_unusable_row_changes_nothing(self, run: ReleaseRun, row: dict[str, Any], reason: str) -> None:
        """One bad row refuses the whole save, so no half of it is kept."""
        before = (run.record / "findings.json").read_bytes()
        path = run.record / "rows.json"
        path.write_text(json.dumps([_row("fine"), row]), encoding="utf-8")
        code, lines = run.run("save", "--findings", str(path))
        assert code == 1
        assert any(reason in line for line in lines)
        assert (run.record / "findings.json").read_bytes() == before

    def test_one_call_changes_a_finding_once(self, run: ReleaseRun) -> None:
        """Two rows with one ID would leave only the last of them."""
        path = run.repo.parent / "rows.json"
        path.write_text('[{"id": "R1", "issue": "a"}, {"id": "R1", "issue": "b"}]', encoding="utf-8")
        assert run.run("save", "--findings", str(path)) == (1, ["! BLOCKED — R1 is changed twice in one call"])

    def test_new_run_takes_answers_back(self, run: ReleaseRun) -> None:
        """A waiver of an earlier run is remembered as history but no longer closes the finding."""
        run.save({"id": "R1", "state": "waived", "answer": "fine for now"}, {"id": "P1", "state": "deferred"})
        run.pin()
        assert "| open: waived in an earlier run: fine for now |" in run.table()[2]
        assert {line.split("\t")[3] for line in run.lines("FINDING=")} == {"open"}

    def test_answer_holds_while_release_and_cited_file_stay(self, run: ReleaseRun) -> None:
        """A waiver and a deferral are not asked about again when a later run audits the same code."""
        run.save(
            {"id": "R1", "location": "src/io.py:1 (load)", "state": "waived", "answer": "fine"},
            {"id": "P1", "location": "README.md:1", "state": "deferred"},
        )
        commit(run.repo, {"src/other.py": "new\n"})
        run.begin()
        held = ["ANSWERED=R1\twaived", "ANSWERED=P1\tdeferred"]
        assert run.run("pin", "version=v1.3.0", "--end", git(run.repo, "rev-parse", "release"))[1][1:] == held
        assert [f"ANSWERED={line}" for line in run.lines("ANSWERED=")] == held
        assert 'user-waived: "fine"' in run.table()[2]

    @pytest.mark.parametrize(
        ("files", "version", "location"),
        [
            pytest.param({"src/io.py": "newer\n"}, "v1.3.0", "src/io.py:1", id="cited-file-changed"),
            pytest.param({"src/io.py": "newer\n"}, "v1.3.0", "io.py:1", id="cited-by-its-name-alone"),
            pytest.param({"src/io.py": "newer\n"}, "v1.3.0", "src", id="cited-by-its-directory"),
            pytest.param({}, "v1.4.0", "src/io.py:1", id="other-version"),
            pytest.param({}, "v1.3.0", "the reader", id="no-file-named"),
            pytest.param({}, "v1.3.0", "src/io.py:1, src/missing.py", id="unknown-file-named"),
            pytest.param({}, "v1.3.0", "src/io.py:1, ./missing.py", id="unknown-file-in-the-current-directory"),
            pytest.param({"src/late.py": "new\n"}, "v1.3.0", "src/io.py:1, src/late.py", id="named-file-created"),
        ],
    )
    def test_answer_ends_with_the_code_or_version_it_was_given_for(
        self, run: ReleaseRun, files: dict[str, str], version: str, location: str
    ) -> None:
        """A waiver never covers code or a release the user did not answer about."""
        run.save({"id": "R1", "location": location, "state": "waived", "answer": "fine"})
        commit(run.repo, {"notes.txt": "more\n", **files})
        run.begin()
        code, lines = run.run("pin", f"version={version}", "--end", git(run.repo, "rev-parse", "release"))
        assert (code, [line for line in lines if line.startswith("ANSWERED=")]) == (0, [])
        assert "| open: waived in an earlier run: fine |" in run.table()[2]

    @pytest.mark.parametrize(
        "location",
        [
            pytest.param("io.py:1", id="name-alone"),
            pytest.param("src", id="directory"),
            pytest.param("src/io.py:1 (Config.txt)", id="symbol-that-looks-like-a-file"),
            pytest.param("README.md:1, ./src/io.py:2", id="path-from-the-current-directory"),
        ],
    )
    def test_answer_holds_for_a_short_location(self, run: ReleaseRun, location: str) -> None:
        """A location without a full path still names its file, so unrelated commits ask nothing again."""
        run.save({"id": "R1", "location": location, "state": "waived", "answer": "fine"})
        commit(run.repo, {"notes.txt": "more\n"})
        assert "ANSWERED=R1\twaived" in run.pin()

    @pytest.mark.parametrize(
        ("path", "location"),
        [
            pytest.param("src/old util.py", "src/old util.py:1", id="space-in-the-name"),
            pytest.param("src/parse(v2).py", "src/io.py:1, src/parse(v2).py:4", id="brackets-in-the-name"),
            pytest.param("lib/[id].tsx", "src/io.py:1, [id].tsx", id="bracketed-name-alone"),
            pytest.param("app/[id]/page.tsx", "src/io.py:1, app/[id]/page.tsx:3", id="bracketed-directory"),
            pytest.param("src/pkg/utils/a.py", "src/io.py:1, pkg/utils", id="inner-directory"),
            pytest.param("src/pkg/utils/a.py", "src/io.py:1, utils/", id="directory-by-its-last-name"),
        ],
    )
    def test_answer_ends_when_a_loosely_named_file_changes(self, run: ReleaseRun, path: str, location: str) -> None:
        """A second file of the same short name, or a known file beside it, never hides the changed one."""
        commit(run.repo, {path: "old\n", "util.py": "other\n"})
        run.pin()
        run.save({"id": "R1", "location": location, "state": "waived", "answer": "fine"})
        commit(run.repo, {path: "new\n"})
        assert not [line for line in run.pin() if line.startswith("ANSWERED=")]

    def test_answer_survives_rewritten_commits_with_same_content(self, run: ReleaseRun) -> None:
        """An answer is about code, so an amended message or a rebase asks nothing again."""
        run.save({"id": "R1", "location": "src/io.py:1", "state": "waived", "answer": "fine"})
        git(run.repo, "commit", "--quiet", "--amend", "--message", "rewritten")
        assert "ANSWERED=R1\twaived" in run.pin()

    def test_leading_v_names_no_other_release(self, run: ReleaseRun) -> None:
        """``1.3.0`` and ``v1.3.0`` are one release, however the user typed it."""
        run.pin("audit", "version=1.3.0")
        run.save({"id": "R1", "location": "src/io.py:1", "state": "deferred", "answer": "next release"})
        assert "ANSWERED=R1\tdeferred" in run.pin("prepare", "version=v1.3.0")

    @pytest.mark.parametrize("version", [pytest.param("v1.3.0", id="named"), pytest.param("next", id="unnamed")])
    @pytest.mark.parametrize(
        ("baseline", "held"),
        [pytest.param("main", True, id="same-release"), pytest.param("release", False, id="later")],
    )
    def test_answer_of_an_audit_without_version_holds_for_its_release(
        self, run: ReleaseRun, baseline: str, held: bool, version: str
    ) -> None:
        """``audit`` records ``next``; any later run from the same published baseline is the same release."""
        head = git(run.repo, "rev-parse", "release")
        assert run.run("begin", "mode=audit", "version=next", "start=main")[0] == 0
        assert run.run("pin", f"range=main..{head}", "--end", head)[0] == 0
        run.save({"id": "R1", "location": "src/io.py:1", "state": "deferred", "answer": "next release"})
        assert run.run("begin", "mode=prepare", f"version={version}", f"start={baseline}")[0] == 0
        assert ("ANSWERED=R1\tdeferred" in run.run("pin", "--end", head)[1]) is held

    @pytest.mark.parametrize(
        ("change", "state"),
        [
            pytest.param({"id": "R1", "severity": "critical"}, "open", id="higher-severity"),
            pytest.param({"id": "R1", "severity": "critical", "state": "deferred"}, "open", id="old-state-repeated"),
            pytest.param(
                {"id": "R1", "severity": "critical", "state": "deferred", "answer": ""}, "open", id="empty-answer"
            ),
            pytest.param({"id": "P1", "class": "release"}, "open", id="caused-by-the-release"),
            pytest.param({"id": "P1", "class": "release", "severity": "low"}, "deferred", id="low-never-asks"),
            pytest.param(
                {"id": "R1", "severity": "critical", "state": "waived", "answer": "ship it"}, "waived", id="new-answer"
            ),
            pytest.param({"id": "R1", "severity": "low"}, "deferred", id="lower-severity"),
            pytest.param({"id": "P1", "severity": "critical"}, "deferred", id="old-defect-never-asks"),
        ],
    )
    def test_answer_ends_when_the_finding_gets_worse(self, run: ReleaseRun, change: dict[str, str], state: str) -> None:
        """An answer about a small problem of the release never covers what later turns out to be a bigger one."""
        run.save(*({"id": one, "severity": "medium", "state": "deferred", "answer": "later"} for one in ("R1", "P1")))
        run.save(change)
        row = next(line.split("\t") for line in run.lines("FINDING=") if line.startswith(f"{change['id']}\t"))
        assert row[3] == state

    def test_prerelease_tag_keeps_the_answer(self, run: ReleaseRun) -> None:
        """A release candidate publishes nothing, so an audit without a version does not ask again after it."""
        head = git(run.repo, "rev-parse", "release")
        for held in ([], ["ANSWERED=R1\tdeferred"]):
            assert run.run("begin", "mode=audit", "version=next", "start=main")[0] == 0
            lines = run.run("pin", "--end", head)[1]
            assert [line for line in lines if line.startswith("ANSWERED=")] == held
            run.save({"id": "R1", "location": "src/io.py:1", "state": "deferred", "answer": "next release"})
            git(run.repo, "tag", "--force", "v1.3.0rc1", "release")

    def test_answer_given_in_this_run_is_not_listed_as_an_earlier_one(self, run: ReleaseRun) -> None:
        """The reply names earlier answers; one that the user gave again in this run is none."""
        run.save({"id": "R1", "location": "src/io.py:1", "state": "waived", "answer": "fine"})
        assert "ANSWERED=R1\twaived" in run.pin()
        run.save({"id": "R1", "severity": "critical", "state": "waived", "answer": "ship it"})
        assert run.lines("ANSWERED=") == []
        run.pin_again()
        assert run.lines("ANSWERED=") == []

    @pytest.mark.parametrize(
        ("added", "held"),
        [pytest.param("README.md", True, id="unchanged-file"), pytest.param("src/other.py", False, id="changed-file")],
    )
    def test_earlier_answer_ends_when_the_finding_reaches_changed_code(
        self, run: ReleaseRun, added: str, held: bool
    ) -> None:
        """A waiver from an earlier run never covers a file that changed since the user answered."""
        run.save({"id": "R1", "location": "src/io.py:1", "state": "waived", "answer": "fine"})
        commit(run.repo, {"src/other.py": "new\n"})
        assert "ANSWERED=R1\twaived" in run.pin()
        run.save({"id": "R1", "location": f"src/io.py:1, {added}:1"})
        assert run.lines("ANSWERED=") == (["R1\twaived"] if held else [])

    def test_repeated_answer_covers_no_new_code(self, run: ReleaseRun) -> None:
        """Saving the old state with the old words again is no new answer of the user."""
        old = {"id": "R1", "state": "waived", "answer": "fine"}
        run.save({**old, "location": "src/io.py:1"})
        commit(run.repo, {"src/other.py": "new\n"})
        assert "ANSWERED=R1\twaived" in run.pin()
        run.save({**old, "location": "src/io.py:1, src/other.py:1"})
        assert run.lines("ANSWERED=") == []
        assert next(line for line in run.lines("FINDING=") if line.startswith("R1")).split("\t")[3] == "open"

    def test_only_the_user_defers_a_release_finding(self, run: ReleaseRun) -> None:
        """A deferral without an answer is accepted for old and low findings, never for a regression that counts."""
        path = run.repo.parent / "rows.json"
        path.write_text(
            '[{"id": "R1", "severity": "medium", "state": "deferred", "reason": "later"}]', encoding="utf-8"
        )
        code, lines = run.run("save", "--findings", str(path))
        assert (code, len(lines)) == (1, 1)
        run.save({"id": "R1", "severity": "low", "state": "deferred", "reason": "low, not blocking"})
        run.save({"id": "P1", "severity": "critical", "state": "deferred", "reason": "pre-existing, recorded"})

    def test_answer_that_was_taken_back_defers_nothing(self, run: ReleaseRun) -> None:
        """Words the user gave for an earlier state do not decide a later one."""
        run.save({"id": "R1", "severity": "high", "state": "waived", "answer": "fine"})
        run.save({"id": "R1", "state": "open"})
        path = run.repo.parent / "rows.json"
        path.write_text('[{"id": "R1", "state": "deferred", "reason": "recorded"}]', encoding="utf-8")
        assert run.run("save", "--findings", str(path))[0] == 1

    def test_recorded_deferral_without_an_answer_is_asked_about(self, run: ReleaseRun) -> None:
        """A record can hold a deferral of a regression that no user gave; the next run opens it."""
        run.save({"id": "R1", "location": "src/io.py:1", "state": "deferred", "answer": "next release"})
        path = next(run.repo.rglob("findings.json"))
        path.write_text(path.read_text(encoding="utf-8").replace('"next release"', '""'), encoding="utf-8")
        assert not [line for line in run.pin() if line.startswith("ANSWERED=")]

    def test_unnamed_audit_of_a_later_release_asks_again(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A release published from another branch ends the answers although the range starts at the same commit."""
        published = tmp_path / "published.txt"
        head = git(run.repo, "rev-parse", "release")
        for name, held in (("main", False), ("main", True), ("release", False)):
            published.write_text(git(run.repo, "rev-parse", name), encoding="utf-8")
            begun = run.run("begin", "mode=audit", "version=next", "start=main", f"baseline_file={published}")
            assert begun[0] == 0
            assert ("ANSWERED=R1\twaived" in run.run("pin", "--end", head)[1]) is held
            run.save({"id": "R1", "location": "src/io.py:1", "state": "waived", "answer": "fine"})

    def test_full_path_with_brackets_names_one_file(self, run: ReleaseRun) -> None:
        """Another file of the same bracketed name does not end the answer about this one."""
        commit(run.repo, {"src/[id].tsx": "one\n", "lib/[id].tsx": "two\n"})
        run.pin()
        run.save({"id": "R1", "location": "src/[id].tsx:1", "state": "waived", "answer": "fine"})
        commit(run.repo, {"lib/[id].tsx": "new\n"})
        assert "ANSWERED=R1\twaived" in run.pin()

    def test_files_that_differ_only_in_case_are_two_findings(self, run: ReleaseRun) -> None:
        """One defect in ``Parser.py`` and one in ``parser.py`` keep their own states."""
        ids = run.save(*({**_row("same words"), "location": f"src/{name}.py:1"} for name in ("Parser", "parser")))
        assert len(set(ids)) == 2

    @pytest.mark.parametrize("extra", [pytest.param({}, id="no-id"), pytest.param({"id": ""}, id="empty-id")])
    def test_same_problem_is_not_saved_twice(self, run: ReleaseRun, extra: dict[str, str]) -> None:
        """A rerun that lists a known problem as new is sent to the ID it already has, and nothing is saved."""
        path = run.repo.parent / "rows.json"
        path.write_text(json.dumps([_row("four"), {**_row("  ONE "), **extra}]), encoding="utf-8")
        code, lines = run.run("save", "--findings", str(path))
        assert (code, len(lines)) == (1, 1)
        assert "R1 already names this issue at this location; save the change under that id" in lines[0]
        assert len(run.lines("FINDING=")) == 4

    def test_resolved_problem_that_returns_is_open(self, run: ReleaseRun) -> None:
        """A solved finding that is reported again cannot stay solved by leaving out its state."""
        run.resolve("R1")
        path = run.repo.parent / "rows.json"
        path.write_text(json.dumps([{**_row("one"), "id": "R1"}]), encoding="utf-8")
        code, lines = run.run("save", "--findings", str(path))
        assert (code, "R1 is resolved; give state open when it is back" in lines[0]) == (1, True)
        run.save({**_row("one"), "id": "R1", "state": "open"})
        assert run.lines("FINDING=R1\t")[0].split("\t")[2] == "open"

    def test_audited_range_names_commits(self, run: ReleaseRun, tmp_path: Path) -> None:
        """The committed list still says what was audited after the branch it was given has moved."""
        head = git(run.repo, "rev-parse", "release")
        assert run.run("pin", "range=main..release", "--end", head)[0] == 0
        out = tmp_path / "open-findings.md"
        run.run("table", "--public", "--out", str(out))
        base = git(run.repo, "rev-parse", "main")
        assert f"`{base}..{head}`" in out.read_text(encoding="utf-8")

    def test_report_of_an_earlier_run_is_marked_until_the_pin(self, run: ReleaseRun) -> None:
        """A resumed release never reads the head an earlier run proved as its own."""
        _start_and_verify(run)
        run.land("io")
        run.run("landed")
        run.run("close")
        run.begin()
        assert run.lines("HEAD_SHA=") == []
        assert run.lines("EARLIER_RUN\tHEAD_SHA=")
        run.pin()
        assert run.lines("EARLIER_RUN\t") == []

    def test_new_answer_drops_the_reason_of_the_old_state(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A finding deferred again is not explained by what an earlier run answered, in the public list either."""
        run.save({"id": "P1", "state": "deferred", "answer": "Resolve release scope"})
        run.pin()
        run.save({"id": "P1", "state": "deferred", "answer": "Waive and record all"})
        out = tmp_path / "open-findings.md"
        run.run("table", "--public", "--out", str(out))
        row = next(line for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("| P1 "))
        assert row.endswith("| deferred |")

    def test_nothing_public_points_to_a_vulnerability(self, run: ReleaseRun, tmp_path: Path) -> None:
        """Whatever was typed, dropped or committed, a list written beside a vulnerability holds only safe fields."""
        mark = "zebra"
        files = [f"src/{mark}.py", f"tests/{mark}.py"]
        run.save({"id": "R1", "private": True, "issue": mark, "location": files[0], "evidence": mark, "sources": mark})
        run.save({"id": "R2", "state": "waived", "answer": f"waive R1, {mark}, and R2"})
        run.save({"id": "R3", "state": "deferred", "answer": mark, "reason": mark}, {"id": "P1", "reason": mark})
        run.plan(selected=["R1"], packages=[{"slug": "r1", "findings": ["R1"], "files": files}])
        run.run("start")
        tree = Path(run.trees()["r1"]["worktree"])
        for path in files:
            commit(tree, {path: "fixed\n"}, mark)
        run.verify("r1")
        out = tmp_path / "open-findings.md"

        def public() -> str:
            """Render the list that ships."""
            assert run.run("table", "--public", "--out", str(out))[0] == 0
            return out.read_text(encoding="utf-8")

        texts = [public()]
        git(run.repo, "cherry-pick", f"{run.end}..{run.trees()['r1']['branch']}~1")
        other = commit(run.repo, {f"{mark}.txt": "x\n"}, mark)
        run.run("landed")
        texts.append(public())
        run.begin()
        run.run("drop", "--slug", "r1", "--reason", mark)
        texts.append(public())
        assert not [text for text in texts if mark in text]
        assert "| R1 | release | high | details withheld, report privately | — | open, fix under way |" in texts[0]
        assert "| R2 | release | high | two | setup.cfg:1 | user-waived |" in texts[0]
        assert "- Landed only in part: fix of R1\n" in texts[1]
        run.save({"id": "R1", "state": "resolved", "reason": mark})
        assert mark not in public()
        git(run.repo, "tag", "v1.3.0")
        assert mark in public()
        assert f"- Commit after the audit: {other}\n" in texts[1]
        assert "- Not audited: 2 files" in texts[1]
        assert mark in "\n".join(run.table())

    def test_running_fix_keeps_the_reason_beside_it(self, run: ReleaseRun, tmp_path: Path) -> None:
        """The public list tells who has to act on a fix that has not landed, not only its private name."""
        _start_and_verify(run)
        run.save({"id": "R1", "reason": "Owner: maintainer. Next: merge the fix"})
        out = tmp_path / "open-findings.md"
        run.run("table", "--public", "--out", str(out))
        row = next(line for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("| R1 "))
        assert "fix under way: io" in row
        assert row.endswith("; Owner: maintainer. Next: merge the fix |")

    def test_answers_are_public_without_a_vulnerability(self, run: ReleaseRun) -> None:
        """Without a private finding the list keeps the user's words."""
        run.save({"id": "R2", "state": "waived", "answer": "ship it"}, {"id": "R3", "state": "resolved", "reason": "x"})
        text = "\n".join(run.table("--public"))
        assert 'user-waived: "ship it"' in text
        assert "| R3 |" not in text

    def test_run_can_be_recognised_after_context_is_lost(self, run: ReleaseRun) -> None:
        """Mode, position and answers are on disk after every command, and a new run starts without them."""
        assert run.run("begin", "mode=prepare", "session=s1")[0] == 0
        assert run.lines("RUN=phase\t") == ["begun"]
        run.pin()
        run.run("note", "next_step=Phase 3", "gate=Finish without them")
        header = dict(line.split("\t") for line in run.lines("RUN="))
        expected = {"mode": "prepare", "version": "v1.3.0", "next_step": "Phase 3", "session": "s1", "phase": "pinned"}
        assert {**header, **expected, "gate": "Finish without them"} == header
        run.run("landed")
        assert run.lines("RUN=phase\t") == ["proved"]
        run.run("close")
        assert (run.lines("RUN=phase\t"), run.lines("RUN=gate\t")) == (["closed"], ["Finish without them"])
        run.run("begin", "mode=audit")
        assert (run.lines("RUN=mode\t"), run.lines("RUN=gate\t")) == (["audit"], [])

    @pytest.mark.parametrize(
        ("command", "reason"),
        [
            pytest.param(["begin", "session=s1"], "begin needs mode=audit or mode=prepare", id="begin-without-mode"),
            pytest.param(["note", "phase=proved"], "phase is kept by the script", id="phase-by-hand"),
            pytest.param(["add"], "run pin first", id="fixes-before-pin"),
            pytest.param(["landed"], "after it pinned its head", id="proof-before-pin"),
        ],
    )
    def test_position_changes_only_through_its_commands(self, run: ReleaseRun, command: list[str], reason: str) -> None:
        """No step runs before the one it builds on."""
        run.begin()
        code, lines = run.run(*command)
        assert (code, reason in lines[0]) == (1, True)

    def test_audit_on_its_own_proves_no_landing(self, run: ReleaseRun) -> None:
        """Only prepare has a release gate."""
        run.pin("audit")
        code, lines = run.run("landed")
        assert (code, "only prepare proves a landing" in lines[0]) == (1, True)
        assert run.lines("RUN=phase\t") == ["pinned"]

    def test_closed_run_takes_no_more_answers(self, run: ReleaseRun) -> None:
        """What is saved after the end would belong to no run."""
        run.run("close")
        assert run.run("note", "next_step=x") == (
            1,
            ["! BLOCKED — no run is under way on this record; run begin first"],
        )

    def test_record_stays_writable_when_history_is_rewritten(self, run: ReleaseRun) -> None:
        """Rewording a release commit costs neither the answers nor the public list."""
        run.run("note", "range=v1.2.0..abc")
        git(run.repo, "commit", "--quiet", "--amend", "-m", "reworded")
        assert run.save({"id": "R1", "state": "waived", "answer": "fine"}) == ["R1"]
        assert run.run("note", "next_step=x")[0] == 0
        assert "- Audited range: `v1.2.0..abc`" in run.table("--public")

    def test_dropped_finding_is_open_with_its_reason(self, run: ReleaseRun) -> None:
        """Taking a finding or a package out of the plan opens it again and keeps the work on disk."""
        run.plan(selected=["R1", "R2", "P1"], packages=[{**_IO, "findings": ["R1", "R2"]}, _DOCS])
        run.run("start")
        assert run.run("drop", "--slug", "io", "R2", "--reason", "needs an API") == (0, ["OPEN=R2\tneeds an API"])
        assert "PACKAGE=io\tR1\t1" in run.run("show")[1]
        entry = run.trees()["docs"]
        assert run.run("drop", "--slug", "docs", "--reason", "timed out")[0] == 0
        assert f"DROPPED=docs\t{entry['branch']}\t{entry['worktree']}" in run.run("show")[1]
        assert "open: timed out" in "\n".join(run.table())
        assert run.run("drop", "--slug", "io", "P1", "--reason", "x")[0] == 1

    def test_fix_of_a_solved_finding_leaves_the_plan(self, run: ReleaseRun) -> None:
        """When the audit finds a problem solved another way, its fix neither lands nor opens the finding again."""
        _start_and_verify(run)
        run.resolve("R1")
        assert run.steps()["io"] == ["drop", "its findings are resolved without it"]
        assert run.run("drop", "--slug", "io", "--reason", "not needed") == (0, [])
        assert [row.split("\t")[3] for row in run.lines("FINDING=R1")] == ["resolved"]
        assert run.gate() == "prove"


class TestReviewRange:
    """Reading every commit once: a rerun reviews what came after the last complete review."""

    def _pin(self, run: ReleaseRun, start: str = "main") -> str:
        """Begin a run with a published baseline, pin the head and return its ``REVIEW=`` line."""
        assert run.run("begin", "mode=prepare", "version=v1.3.0", f"start={start}")[0] == 0
        lines = run.run("pin", "--end", git(run.repo, "rev-parse", "release"))[1]
        return next(line for line in lines if line.startswith("REVIEW="))

    def test_newer_published_release_needs_a_full_review(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A release tagged elsewhere moves the comparison although the range still starts at the old tag."""
        published = tmp_path / "published.txt"
        for name, expected in (("main", "full"), ("main", "none"), ("release", "full"), ("release", "none")):
            published.write_text(git(run.repo, "rev-parse", name), encoding="utf-8")
            begun = run.run("begin", "mode=prepare", "version=v1.3.0", "start=main", f"baseline_file={published}")
            assert begun[0] == 0
            assert run.run("pin", "--end", git(run.repo, "rev-parse", "release"))[0] == 0
            assert run.lines("REVIEW=")[0].startswith(expected)
            assert run.run("reviewed")[0] == 0

    def test_later_run_reviews_only_new_commits(self, run: ReleaseRun) -> None:
        """After a complete review only later commits are left, and none when the branch did not move."""
        base, first = (git(run.repo, "rev-parse", name) for name in ("main", "release"))
        assert self._pin(run) == f"REVIEW=full\t{base}..{first}"
        assert run.run("reviewed") == (0, [f"REVIEWED={base}..{first}"])
        assert run.lines("REVIEW=") == [f"none\t{first}"]
        second = commit(run.repo, {"src/io.py": "fixed\n"})
        assert self._pin(run) == f"REVIEW=delta\t{first}..{second}"

    def test_baseline_is_read_from_the_pinned_range(self, run: ReleaseRun) -> None:
        """A run that names only its range, as the Codex skill does, can finish its review too."""
        base, head = (git(run.repo, "rev-parse", name) for name in ("main", "release"))
        assert run.run("begin", "mode=audit", "version=1.3.0", "run_dir=run")[0] == 0
        assert f"REVIEW=full\t{base}..{head}" in run.run("pin", f"range=main..{head}", "--end", head)[1]
        assert run.run("reviewed") == (0, [f"REVIEWED={base}..{head}"])

    def test_clean_review_survives_the_end_of_its_record(self, run: ReleaseRun) -> None:
        """A run without a finding left archives its record, and the next run still knows what was read."""
        self._pin(run)
        run.resolve()
        assert run.run("reviewed")[0] == 0
        git(run.repo, "tag", "released", "release")
        assert run.run("close")[1][0].startswith("CLOSED=")
        assert self._pin(run).startswith("REVIEW=none")

    def test_unfinished_review_is_repeated(self, run: ReleaseRun) -> None:
        """Commits stay due until a run says that its reviewers finished."""
        base = git(run.repo, "rev-parse", "main")
        self._pin(run)
        second = commit(run.repo, {"src/io.py": "fixed\n"})
        assert self._pin(run) == f"REVIEW=full\t{base}..{second}"

    @pytest.mark.parametrize("changed", [pytest.param("rebase", id="rebase"), pytest.param("start", id="baseline")])
    def test_full_review_after_rebase_or_other_baseline(self, run: ReleaseRun, changed: str) -> None:
        """A head that left the branch, or a review against another release, proves nothing for this one."""
        self._pin(run)
        assert run.run("reviewed")[0] == 0
        if changed == "rebase":
            git(run.repo, "commit", "--quiet", "--amend", "--message", "rewritten")
        assert self._pin(run, "main" if changed == "rebase" else "release~0").startswith("REVIEW=full")

    def _fix_round(
        self,
        run: ReleaseRun,
        number: int,
        version: str,
        start: str,
        *,
        tag: str = "",
        squash: bool = False,
        text: str = "",
        gate: bool = False,
    ) -> None:
        """Plan, verify and land one fix of ``src/io.py``; ``tag`` publishes the branch once it landed, before any
        run."""
        run.set = run.add()
        files = ["src/io.py", "src/untouched.py", "tests/test_io.py", "README.md"]
        slug = f"io-{number}"
        run.plan(
            version=version,
            selected=[f"R{number}"],
            packages=[{"slug": slug, "findings": [f"R{number}"], "files": files}],
        )
        assert run.run("start")[0] == 0
        entry = json.loads((run.set / "state.json").read_text(encoding="utf-8"))[slug]
        tip = commit(
            Path(entry["worktree"]), {"src/io.py": text or f"fix {number}\n", "tests/test_io.py": f"{number}\n"}
        )
        assert run.run("verify", "--slug", slug, "--commit", tip)[0] == 0
        if gate:
            run.save({"id": f"R{number}", "state": "resolved", "reason": "fixed"})
            git(run.repo, "merge", "--quiet", "--no-edit", entry["branch"])
            assert f"LANDED={slug}" in run.run("landed")[1]
            return
        run.land(slug)
        if tag:
            git(run.repo, "tag", tag, self._squash(run) if squash else "release")
        run.pin("prepare", f"start={start}")

    def _squash(self, run: ReleaseRun) -> str:
        """Return one commit on ``main`` that holds everything on the release branch, the way a squash merge does."""
        return git(run.repo, "commit-tree", "-p", "main", "-m", "squash", "release^{tree}")

    @pytest.mark.parametrize(
        "first", [pytest.param("v1.3.0", id="same-version"), pytest.param("next", id="audit-first")]
    )
    def test_file_fixed_in_two_sets_is_settled_by_the_user(self, run: ReleaseRun, first: str) -> None:
        """A source file that two landed sets changed is named; tests, documents and files left alone are not."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, first, "main")
        assert run.lines("SETTLE=") == []
        self._fix_round(run, 2, "v1.3.0", "main")
        assert run.lines("SETTLE=") == ["src/io.py\t2"]

    @pytest.mark.parametrize("version", [pytest.param("next", id="unnamed"), pytest.param("v1.4.0", id="named")])
    @pytest.mark.parametrize("squashed", [pytest.param(False, id="tagged-branch"), pytest.param(True, id="squashed")])
    @pytest.mark.parametrize("edited", [pytest.param(False, id="as-fixed"), pytest.param(True, id="edited-later")])
    def test_published_fixes_are_not_counted(self, run: ReleaseRun, version: str, squashed: bool, edited: bool) -> None:
        """Once a release holds the fixes, a later one starts at zero, whatever the history of that release looks
        like."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "next", "main")
        self._fix_round(run, 2, "next", "main")
        if edited:
            commit(run.repo, {"src/io.py": "ordinary change\n"})
        git(run.repo, "tag", "released", self._squash(run) if squashed else "release")
        head = commit(run.repo, {"src/later.py": "new\n"})
        assert run.run("begin", "mode=audit", f"version={version}", "start=released")[0] == 0
        assert run.run("pin", "--end", head)[0] == 0
        assert run.lines("SETTLE=") == []

    def test_fix_that_restores_the_released_file_counts(self, run: ReleaseRun) -> None:
        """Equal content proves no publication for a fix that landed after the release."""
        start = commit(run.repo, {"src/io.py": "released\n"})
        run.pin("prepare", f"start={start}")
        self._fix_round(run, 1, "v1.3.0", start)
        self._fix_round(run, 2, "v1.3.0", start, text="released\n")
        assert run.lines("SETTLE=") == ["src/io.py\t2"]

    def test_fix_first_seen_after_a_squash_release_is_published(self, run: ReleaseRun) -> None:
        """A fix that no run saw before its release is recognised by the content the release holds."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main")
        self._fix_round(run, 2, "v1.3.0", "released", tag="released", squash=True)
        self._fix_round(run, 3, "v1.4.0", "released")
        assert run.lines("SETTLE=") == []

    def test_fix_landed_at_the_gate_belongs_to_that_release(self, run: ReleaseRun) -> None:
        """The release gate records the baseline too, so a later edit and a squash hide nothing."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main", gate=True)
        commit(run.repo, {"src/io.py": "ordinary change\n"})
        git(run.repo, "tag", "released", self._squash(run))
        run.pin("prepare", "start=released")
        self._fix_round(run, 2, "v1.4.0", "released")
        assert run.lines("SETTLE=") == []

    def test_fix_brought_in_by_hand_is_published_by_a_squash(self, run: ReleaseRun) -> None:
        """What the branch received by hand is compared, not only the version that was verified."""
        run.pin("prepare", "start=main")
        run.set = run.add()
        files = ["src/io.py"]
        run.plan(version="v1.3.0", selected=["R1"], packages=[{"slug": "io-1", "findings": ["R1"], "files": files}])
        assert run.run("start")[0] == 0
        entry = json.loads((run.set / "state.json").read_text(encoding="utf-8"))["io-1"]
        tip = commit(Path(entry["worktree"]), {"src/io.py": "verified\n"})
        assert run.run("verify", "--slug", "io-1", "--commit", tip)[0] == 0
        run.begin()
        hand = commit(run.repo, {"src/io.py": "by hand\n"})
        assert run.answer("here", "--commit", hand, slug="io-1")[0] == 0
        git(run.repo, "tag", "released", self._squash(run))
        run.pin("prepare", "start=released")
        self._fix_round(run, 2, "v1.4.0", "released")
        assert run.lines("SETTLE=") == []

    def test_answer_after_a_refused_gate_survives(self, run: ReleaseRun) -> None:
        """A commit beside the finding forces another run, which does not ask the same question again."""
        run.pin("prepare", "start=main")
        commit(run.repo, {"src/late.py": "late\n"})
        assert any(line.startswith("RERUN=") for line in run.run("landed")[1])
        run.save({"id": "R1", "location": "src/io.py:1", "state": "waived", "answer": "fine"})
        run.pin("prepare", "start=main")
        assert run.lines("ANSWERED=") == ["R1\twaived"]

    def test_earlier_answer_does_not_cover_what_a_fix_of_this_run_changed(self, run: ReleaseRun) -> None:
        """After the release gate a new location is compared with the head that holds the landed fixes."""
        run.pin("prepare", "start=main")
        run.save({"id": "R2", "location": "README.md:1", "state": "waived", "answer": "fine"})
        assert "ANSWERED=R2\twaived" in run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main", gate=True)
        run.save({"id": "R2", "location": "README.md:1, src/io.py:1"})
        assert run.lines("ANSWERED=") == []

    def test_answer_stays_when_another_finding_is_saved(self, run: ReleaseRun) -> None:
        """A fix that lands at the release gate ends no answer by itself; only a new location does."""
        run.pin("prepare", "start=main")
        run.save({"id": "R2", "location": "src/io.py:1", "state": "waived", "answer": "fine"})
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main", gate=True)
        run.save({"id": "R3", "location": "README.md:1"})
        assert run.lines("ANSWERED=") == ["R2\twaived"]

    def test_lost_range_start_does_not_stop_the_run(self, run: ReleaseRun) -> None:
        """Git may drop a release commit whose tag was replaced; the content of the new one still decides."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main")
        self._fix_round(run, 2, "v1.3.0", "main")
        for state in run.record.rglob("state.json"):
            data = json.loads(state.read_text(encoding="utf-8"))
            lost = {slug: {**entry, "start": "0" * 40} for slug, entry in data.items()}
            state.write_text(json.dumps(lost), encoding="utf-8")
        git(run.repo, "tag", "released", self._squash(run))
        run.pin("prepare", "start=released")
        assert run.lines("SETTLE=") == []

    def test_release_without_the_fixes_does_not_publish_them(self, run: ReleaseRun) -> None:
        """A hotfix tagged elsewhere becomes the baseline, but the two fixes are still due for a decision."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.4.0", "main")
        self._fix_round(run, 2, "v1.4.0", "main")
        git(run.repo, "tag", "hotfix", git(run.repo, "commit-tree", "-p", "main", "-m", "hotfix", "main^{tree}"))
        run.pin("prepare", "start=hotfix")
        assert run.lines("SETTLE=") == ["src/io.py\t2"]

    def test_only_fixes_after_the_last_release_count(self, run: ReleaseRun) -> None:
        """One fix in each of three releases is no repeated fix of the same release."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main")
        for number, version in ((2, "v1.4.0"), (3, "v1.5.0")):
            git(run.repo, "tag", f"before-{number}", "release")
            self._fix_round(run, number, version, f"before-{number}")
        assert run.lines("SETTLE=") == []

    @pytest.mark.parametrize(
        ("version", "settled"),
        [pytest.param("v1.3.0", ["src/io.py\t2"], id="same-version"), pytest.param("v1.4.0", [], id="later-version")],
    )
    def test_version_decides_when_no_baseline_is_named(self, run: ReleaseRun, version: str, settled: list[str]) -> None:
        """Without a published baseline only the sets planned for the version of this run count."""
        run.pin("prepare", "start=main")
        self._fix_round(run, 1, "v1.3.0", "main")
        self._fix_round(run, 2, "v1.3.0", "main")
        assert run.run("begin", "mode=audit", f"version={version}")[0] == 0
        assert run.run("pin", "--end", git(run.repo, "rev-parse", "release"))[0] == 0
        assert run.lines("SETTLE=") == settled

    @pytest.mark.parametrize(
        ("landed_first", "settled"),
        [pytest.param(True, [], id="in-the-release"), pytest.param(False, ["src/io.py\t2"], id="after-the-release")],
    )
    def test_fix_counts_for_the_release_that_holds_it(
        self, run: ReleaseRun, landed_first: bool, settled: list[str]
    ) -> None:
        """A tag that nobody audited in between decides where a fix belongs, not the version its set was planned for."""
        run.pin("prepare", "start=main")
        if not landed_first:
            git(run.repo, "tag", "released", "release")
        self._fix_round(run, 1, "v1.2.9", "released", tag="released" if landed_first else "")
        self._fix_round(run, 2, "v1.3.0", "released")
        assert run.lines("SETTLE=") == settled


class TestOneRound:
    """One round of finding and fixing per release: what comes later never starts a second one by itself."""

    @pytest.fixture(autouse=True)
    def _compare_with_last_release(self, run: ReleaseRun) -> None:
        """Run every case against a published release, as every run but the one of a first release does."""
        self._begin(run)

    def _begin(self, run: ReleaseRun, version: str = "v1.3.0", start: str = "main") -> list[str]:
        """Begin a run, pin the branch head and return the printed lines."""
        assert run.run("begin", "mode=prepare", f"version={version}", f"start={start}")[0] == 0
        run.end = git(run.repo, "rev-parse", "release")
        code, lines = run.run("pin", "--end", run.end)
        assert code == 0, lines
        return lines

    def _found(self, run: ReleaseRun, issue: str, severity: str = "medium", **fields: Any) -> tuple[str, str]:
        """Save a finding a reviewer just reported and return its ID and state."""
        one = run.save({**_row(issue), "severity": severity, **fields})[0]
        return one, self._state(run, one)

    def _state(self, run: ReleaseRun, one: str) -> str:
        """Return the recorded state of a finding."""
        return next(row.split("\t")[3] for row in run.lines("FINDING=") if row.startswith(f"{one}\t"))

    @pytest.mark.parametrize(
        ("severity", "state"),
        [
            pytest.param("critical", "open", id="critical"),
            pytest.param("high", "open", id="high"),
            pytest.param("medium", "deferred", id="medium"),
        ],
    )
    def test_only_serious_late_finding_stays_open(self, run: ReleaseRun, severity: str, state: str) -> None:
        """Before the answer every finding is open; after it, and in every later run, a medium one waits."""
        assert self._found(run, "before", severity)[1] == "open"
        assert run.run("note", "triage=Resolve release scope")[0] == 0
        assert self._found(run, "same run", severity)[1] == state
        run.run("close")
        assert "ROUND=closing" in self._begin(run)
        assert self._found(run, "later run", severity)[1] == state

    def test_late_finding_is_named_and_waits_through_every_rerun(self, run: ReleaseRun) -> None:
        """A change of the cited file asks nothing again; only the next release does."""
        run.run("note", "triage=none")
        path = run.repo.parent / "late.json"
        path.write_text(json.dumps([{**_row("late"), "severity": "medium"}]), encoding="utf-8")
        assert run.run("save", "--findings", str(path))[1] == ["ID=R4\tlate", "LATE=R4"]
        commit(run.repo, {"setup.cfg": "changed\n"})
        assert "LATE=R4" in self._begin(run)
        assert run.lines("LATE=") == ["R4"]
        assert "LATE=R4" in self._begin(run, "v1.4.0")
        git(run.repo, "tag", "v1.3.0", "release")
        assert "ROUND=closing" not in self._begin(run, "v1.4.0", "v1.3.0")
        assert self._state(run, "R4") == "open"
        assert self._found(run, "new release")[1] == "open"

    def test_finding_of_first_round_is_still_asked_about(self, run: ReleaseRun) -> None:
        """A rerun does not put off what the user was asked about and left open."""
        one, _ = self._found(run, "asked")
        run.run("note", "triage=Record only")
        assert "ROUND=closing" in self._begin(run)
        assert self._state(run, one) == "open"

    def test_late_finding_that_gets_worse_is_open(self, run: ReleaseRun) -> None:
        """The rule covers the severity it was applied to, and the user can still pick the finding for a fix."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late")
        run.save({"id": one, "severity": "high"})
        assert self._state(run, one) == "open"
        two, _ = self._found(run, "wanted")
        run.save({"id": two, "state": "open", "reason": "still there"})
        assert self._state(run, two) == "deferred"
        run.save({"id": two, "state": "open", "answer": "fix that one too"})
        assert self._state(run, two) == "open"

    @pytest.mark.parametrize(
        "steps",
        [
            pytest.param([{"state": "deferred", "answer": "it can wait"}], id="put-off-before"),
            pytest.param([{"state": "resolved", "reason": "gone"}], id="resolved-before"),
            pytest.param([{"severity": "low", "state": "deferred"}, {"severity": "medium"}], id="regarded"),
        ],
    )
    def test_user_can_always_take_a_late_finding_in(self, run: ReleaseRun, steps: list[dict[str, str]]) -> None:
        """The words of the user decide, whatever happened to the finding before."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late")
        for step in steps:
            run.save({"id": one, **step})
        run.save({"id": one, "state": "open", "answer": "no, fix it now"})
        assert self._state(run, one) == "open"

    def test_planned_late_finding_is_open(self, run: ReleaseRun) -> None:
        """Choosing it for a fix is a pick, also when nobody saved one."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late", location="src/io.py:9")
        run.plan(selected=[one], packages=[{**_IO, "findings": [one]}])
        run.save({"id": one, "evidence": "seen again"})
        assert self._state(run, one) == "open"

    def test_picked_late_finding_counts_like_any_other(self, run: ReleaseRun) -> None:
        """Once the user wants it fixed, only the user puts it off, also after its fix failed."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late", location="src/io.py:9")
        run.save({"id": one, "state": "open", "answer": "fix that one too"})
        path = run.repo.parent / "rows.json"
        path.write_text(json.dumps([{"id": one, "state": "deferred", "reason": "no time"}]), encoding="utf-8")
        assert run.run("save", "--findings", str(path))[0] == 1
        run.plan(selected=[one], packages=[{**_IO, "findings": [one]}])
        run.run("start")
        run.run("drop", "--slug", "io", "--reason", "it broke more")
        assert self._state(run, one) == "open"

    def test_late_finding_with_a_fix_under_way_stays(self, run: ReleaseRun) -> None:
        """A high one the user chose to fix is not put off because it proves less severe."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late", "high", location="src/io.py:9")
        run.plan(selected=[one], packages=[{**_IO, "findings": [one]}])
        run.run("start")
        run.run("drop", "--slug", "io", "--reason", "wrong approach")
        run.save({"id": one, "severity": "medium"})
        assert self._state(run, one) == "open"

    def test_late_finding_that_comes_back_waits_again(self, run: ReleaseRun) -> None:
        """Nobody picked it, so it still blocks nothing."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late")
        run.save({"id": one, "state": "resolved", "reason": "gone"})
        run.save({"id": one, "state": "open", "reason": "back"})
        assert self._state(run, one) == "deferred"

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param({"severity": "high"}, {"severity": "medium"}, id="less-severe"),
            pytest.param({"severity": "low", "state": "deferred"}, {"severity": "medium"}, id="more-severe"),
            pytest.param({"class": "pre-existing"}, {"class": "release", "state": "open"}, id="release-owns-it"),
        ],
    )
    def test_late_finding_that_becomes_medium_waits(
        self, run: ReleaseRun, before: dict[str, str], after: dict[str, str]
    ) -> None:
        """However a late finding gets to be a medium one of the release, it is put off, not asked about."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late", **before)
        run.save({"id": one, **after})
        assert self._state(run, one) == "deferred"

    def test_finding_of_first_round_moved_into_the_release_is_open(self, run: ReleaseRun) -> None:
        """The user never answered about it as a problem of this release, and it did not come late."""
        run.run("note", "triage=none")
        run.save({"id": "P1", "class": "release", "severity": "medium"})
        assert self._state(run, "P1") == "open"

    def test_failed_required_gate_is_never_put_off(self, run: ReleaseRun) -> None:
        """Only a passing run closes it, whenever it failed and whatever the reason says."""
        run.run("note", "triage=none")
        one, state = self._found(run, "CI fails", gate=True, reason="your action: rerun the failed run")
        assert state == "open"
        two, _ = self._found(run, "flaky job")
        three, _ = self._found(run, "old job", **{"class": "pre-existing"})
        run.save({"id": two, "gate": True}, {"id": three, "class": "release", "gate": True, "reason": "CI failed"})
        self._begin(run)
        assert [self._state(run, name) for name in (one, two, three)] == ["open"] * 3
        assert run.lines("LATE=") == []
        assert next(row for row in run.lines("FINDING=") if row.startswith(one)).endswith("\tgate")

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"state": "deferred", "reason": "later", "answer": "Next release"}, id="deferred"),
            pytest.param({"state": "waived", "answer": "Waive"}, id="waived"),
            pytest.param({"class": "pre-existing"}, id="not-of-this-release"),
            pytest.param({"gate": False, "state": "waived", "answer": "Waive"}, id="mark-taken-back"),
        ],
    )
    def test_failed_required_gate_takes_no_answer(self, run: ReleaseRun, change: dict[str, str]) -> None:
        """No answer of the user replaces a passing run."""
        one, _ = self._found(run, "CI fails", gate=True)
        path = run.repo.parent / "rows.json"
        path.write_text(json.dumps([{"id": one, **change}]), encoding="utf-8")
        code, lines = run.run("save", "--findings", str(path))
        assert (code, "required gate" in lines[0]) == (1, True)

    @pytest.mark.parametrize("fixes", [pytest.param(False, id="only-looked"), pytest.param(True, id="fixed")])
    def test_audit_ends_the_round_only_with_fixes(self, run: ReleaseRun, fixes: bool) -> None:
        """A look at the branch, or a fix that could not start, does not use up the round of the release."""
        assert run.run("begin", "mode=audit", "version=next", "start=main")[0] == 0
        run.pin_again()
        run.run("note", "triage=Resolve release scope" if fixes else "triage=Record only")
        run.plan()
        if fixes:
            assert run.run("start")[0] == 0
        else:
            (run.repo / "src/io.py").write_text("in the way\n", encoding="utf-8")
            assert run.run("start")[0] == 1
            git(run.repo, "checkout", "--", "src/io.py")
        run.run("close")
        assert ("ROUND=closing" in self._begin(run)) is fixes
        assert self._found(run, "new")[1] == ("deferred" if fixes else "open")

    def test_round_survives_archived_record(self, run: ReleaseRun) -> None:
        """A finished record is put away, and a rerun of the same release still knows about its round."""
        run.run("note", "triage=none")
        run.resolve()
        git(run.repo, "tag", "v1.3.0rc1", "release")
        assert run.run("close")[1][0].startswith("CLOSED=")
        assert "ROUND=closing" in self._begin(run)

    @pytest.mark.parametrize("left", [pytest.param(False, id="nothing-left"), pytest.param(True, id="late-finding")])
    def test_release_without_a_tag_ends_its_round(self, run: ReleaseRun, left: bool) -> None:
        """The words that end a record publish the release, so the next one searches again and asks what waited."""
        run.run("note", "triage=none")
        run.resolve()
        if left:
            assert self._found(run, "late") == ("R4", "deferred")
        assert run.run("close", "--reason", "published, this project sets no tags")[0] == 0
        assert not [line for line in self._begin(run, "v1.4.0") if line.startswith(("ROUND=", "LATE="))]
        assert not left or self._state(run, "R4") == "open"
        assert self._found(run, "found in the next release")[1] == "open"

    def test_publication_can_be_named_after_a_clean_run(self, run: ReleaseRun) -> None:
        """A clean run puts its record away at once, before the user could say that the release is out."""
        run.run("note", "triage=none")
        run.resolve()
        git(run.repo, "tag", "v1.3.0rc1", "release")
        assert run.run("close")[1][0].startswith("CLOSED=")
        assert run.run("close", "--reason", "published, no tag")[1] == ["RECORD=none"]
        assert "ROUND=closing" not in self._begin(run, "v1.4.0")

    def test_answer_ends_with_the_release_it_was_given_for(self, run: ReleaseRun) -> None:
        """What was put off to the next release is asked about there, also when nobody set a tag."""
        run.save({"id": "R1", "state": "deferred", "answer": "next release"})
        run.run("note", "triage=Next release")
        run.run("close", "--reason", "published, no tag")
        assert not [line for line in self._begin(run) if line.startswith("ANSWERED=")]
        assert self._state(run, "R1") == "open"

    def test_failed_gate_closes_with_its_own_evidence(self, run: ReleaseRun) -> None:
        """The reason the record fills in says why a gate is open, never why it is gone."""
        run.run("note", "triage=none")
        one, state = self._found(run, "late")
        assert state == "deferred"
        path = run.repo.parent / "gate.json"
        path.write_text(json.dumps([{"id": one, "gate": True, "state": "resolved"}]), encoding="utf-8")
        assert run.run("save", "--findings", str(path))[0] == 1

    def test_late_finding_whose_answer_lapsed_waits_again(self, run: ReleaseRun) -> None:
        """An answer that no longer fits the code leaves the finding where the rule had put it."""
        run.run("note", "triage=none")
        one, _ = self._found(run, "late", location="src/io.py:1")
        run.save({"id": one, "state": "deferred", "answer": "yes, the next release"})
        commit(run.repo, {"src/io.py": "changed\n"})
        assert f"LATE={one}" in self._begin(run)
        assert self._state(run, one) == "deferred"

    def test_record_of_older_version_knows_its_round(self, run: ReleaseRun) -> None:
        """A record written before rounds were kept holds the answer in its header alone."""
        run.run("note", "triage=Resolve release scope")
        path = run.record / "findings.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        known = [(row["id"], row["state"]) for row in data["rows"]]
        data["rows"] = [
            {key: value for key, value in row.items() if key not in ("late", "gate")} for row in data["rows"]
        ]
        path.write_text(json.dumps(data), encoding="utf-8")
        assert "ROUND=closing" in self._begin(run)
        assert [(one, self._state(run, one)) for one, _ in known] == known

    def test_answer_about_release_file_outlives_its_rewrite(self, run: ReleaseRun) -> None:
        """Every run writes the changelog, so an accepted version number is not asked about again."""
        commit(run.repo, {"CHANGELOG.md": "old\n"})
        self._begin(run)
        one, _ = self._found(run, "minor release expected", "high", location="CHANGELOG.md:1")
        run.save({"id": one, "state": "waived", "answer": "keep the version"})
        commit(run.repo, {"CHANGELOG.md": "new\n"})
        assert f"ANSWERED={one}\twaived" in self._begin(run)

    @pytest.mark.parametrize("proved", [pytest.param(False, id="before-proof"), pytest.param(True, id="after-proof")])
    @pytest.mark.parametrize("path", ["CHANGELOG.md", "releases/v1.3.0/DRAFT.md", "releases/1.3.0/demo.py"])
    def test_release_files_need_no_second_run(self, run: ReleaseRun, proved: bool, path: str) -> None:
        """Committing what the run itself wrote is listed, and the release can still be ready."""
        if proved:
            run.run("landed")
        head = commit(run.repo, {path: "written by the run\n"}, "docs: release files")
        lines = run.run("landed")[1]
        assert set(lines) == {f"COMMIT={head} docs: release files", f"AUDITED_END={run.end}", f"HEAD_SHA={head}"}
        assert run.gate() == "go on"
        commit(run.repo, {path: "again\n", "src/io.py": "code\n"})
        assert "UNAUDITED=src/io.py" in run.run("landed")[1]
        head = commit(run.repo, {path: "and again\n"})
        lines = run.run("landed")[1]
        assert (len([line for line in lines if line.startswith("RERUN=")]), lines[-1]) == (1, f"HEAD_SHA={head}")

    @pytest.mark.parametrize(
        "path",
        [
            "releases/backend.py",
            "releases/v1.3.0/setup.py",
            "releases/v1.2.0/DRAFT.md",
            "Releases/1.3.0/io.py",
            "bin/changelog",
            "docs/CHANGELOG-en",
        ],
    )
    def test_other_files_are_audited_whatever_their_name(self, run: ReleaseRun, path: str) -> None:
        """Only what this run writes escapes the audit, not code or releases with a similar name."""
        commit(run.repo, {path: "code\n"})
        lines = run.run("landed")[1]
        assert f"UNAUDITED={path}" in lines
        assert [line for line in lines if line.startswith("RERUN=")]

    def test_changelog_with_an_unusual_name_is_a_release_file(self, run: ReleaseRun) -> None:
        """The run names the changelog it writes, so committing it needs no second run."""
        run.run("note", "changelog=docs/CHANGELOG-en")
        commit(run.repo, {"docs/CHANGELOG-en": "v1.3.0\n"})
        assert not [line for line in run.run("landed")[1] if line.startswith("RERUN=")]

    def test_fix_with_a_dropped_finding_is_checked_again(self, run: ReleaseRun) -> None:
        """The verified commit still holds the change nobody wants, so it must not land."""
        both = {**_IO, "findings": ["R1", "R2"], "files": ["src/io.py", "src/extra.py"]}
        run.plan(selected=["R1", "R2"], packages=[both])
        run.run("start")
        run.fix("io", "src/extra.py")
        run.fix("io", "src/io.py")
        run.verify("io")
        assert run.steps()["io"][0] == "run"
        old = run.trees()["io"]["tip"]
        run.run("drop", "--slug", "io", "--reason", "it broke more", "R2")
        assert run.steps()["io"][0] in ("fix", "collect")
        code, lines = run.run("verify", "--slug", "io", "--commit", old)
        assert (code, "still holds the fix for a dropped finding" in lines[0]) == (1, True)
        run.fix("io", "src/extra.py", "taken out\n")
        run.verify("io")
        assert run.steps()["io"][0] == "run"

    def test_landed_fix_stays_verified_after_a_drop(self, run: ReleaseRun) -> None:
        """Content that is on the branch already was checked, so losing a finding costs no second run."""
        run.plan(selected=["R1", "R2"], packages=[{**_IO, "findings": ["R1", "R2"]}])
        run.run("start")
        run.fix("io", "src/io.py")
        run.verify("io")
        run.land("io")
        run.run("drop", "--slug", "io", "--reason", "not closed", "R2")
        assert run.run("landed")[1][0] == "LANDED=io"

    def test_round_outlives_its_baseline_file(self, run: ReleaseRun, tmp_path: Path) -> None:
        """The file can be gone when a run goes on days later, and the release is still the same one."""
        baseline = tmp_path / "baseline.txt"
        baseline.write_text(git(run.repo, "rev-parse", "upstream/main"), encoding="utf-8")
        notes = ("mode=prepare", "version=v1.3.0", "start=release~1", f"baseline_file={baseline}")
        assert run.run("begin", *notes)[0] == 0
        baseline.rename(tmp_path / "moved.txt")
        run.pin_again()
        known = git(run.repo, "rev-parse", "upstream/main")
        assert f"published\t{known}" in run.lines("RUN=")
        run.run("note", "triage=none")
        run.run("close")
        (tmp_path / "moved.txt").rename(baseline)
        assert run.run("begin", *notes)[0] == 0
        assert "ROUND=closing" in run.run("pin", "--end", run.end)[1]

    def test_waiver_about_code_ends_when_the_code_changes(self, run: ReleaseRun) -> None:
        """Only the changelog changes without touching an answer."""
        path = "releases/v1.3.0/demo.py"
        commit(run.repo, {path: "old\n"})
        self._begin(run)
        one, _ = self._found(run, "demo fails", location=f"{path}:1")
        run.save({"id": one, "state": "waived", "answer": "ship it"})
        commit(run.repo, {path: "new\n"})
        self._begin(run)
        assert self._state(run, one) == "open"

    def test_round_is_known_before_the_pin(self, run: ReleaseRun) -> None:
        """What a review of an earlier fix finds before the audit starts comes after the round as well."""
        run.run("note", "triage=none")
        assert run.run("begin", "mode=prepare", "version=v1.3.0", "start=main")[0] == 0
        assert self._found(run, "early")[1] == "deferred"

    @pytest.mark.parametrize("adapted", ["late-file", "late-push", "rewritten"])
    def test_changed_pull_request_needs_one_short_run(self, run: ReleaseRun, github: GitHub, adapted: str) -> None:
        """What a review added to a fix is read by the next run, which reads nothing else and asks nothing again."""
        run.resolve("R2", "R3")
        assert run.run("reviewed")[0] == 0
        run.run("note", "triage=Resolve release scope")
        audited = run.end
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", adapted)
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
        assert (run.steps()["io"][0], run.gate()) == ("prove", "prove")
        assert [line for line in run.run("landed")[1] if line.startswith("RERUN=")]
        run.run("close")
        lines = self._begin(run)
        assert ("ROUND=closing" in lines, f"REVIEW=delta\t{audited}..{run.end}" in lines) == (True, True)
        assert self._found(run, "seen in the adapted fix")[1] == "deferred"
        run.resolve("R1", "R2", "R3")
        if adapted != "late-file":
            # Its finding is gone already, and the merge still counts as a landed fix of this release.
            assert run.steps()["io"][0] == "here"
            run.take_over()
        assert run.run("reviewed")[0] == 0
        run.run("note", "triage=none")
        assert (run.states()["io"], run.gate()) in (("landed", "prove"), ("present", "prove"))
        assert not [line for line in run.run("landed")[1] if line.startswith(("RERUN=", "UNAUDITED="))]
        commit(run.repo, {"CHANGELOG.md": "v1.3.0\n"}, "docs: changelog")
        assert not [line for line in run.run("landed")[1] if line.startswith("RERUN=")]
        assert not [row for row in run.lines("FINDING=") if row.split("\t")[1:4:2] == ["release", "open"]]

    def test_rejected_part_of_a_merged_fix_never_lands_by_itself(self, run: ReleaseRun, github: GitHub) -> None:
        """A pull request can be merged after one of its findings was dropped; its commit then waits for a check."""
        both = {**_IO, "findings": ["R1", "R2"]}
        _publish_release_branch(run)
        run.plan(selected=["R1", "R2"], packages=[both], route="one-pr", target="main")
        run.run("start")
        run.fix("io", "src/io.py")
        run.verify("io")
        _merge_on_github(run, github, "main", "merge")
        assert run.steps()["io"][0] == "run"
        run.run("drop", "--slug", "io", "--reason", "the change for R2 is wrong", "R2")
        assert run.steps()["io"][0] in ("fix", "collect")

    def test_unchanged_rerun_has_nothing_to_find(self, run: ReleaseRun) -> None:
        """Running the same release again reads no code and asks no question."""
        self._begin(run)
        run.resolve()
        run.run("reviewed")
        run.run("note", "triage=none")
        assert run.run("landed")[0] == 0
        run.run("close")
        lines = self._begin(run)
        assert lines[1:] == ["ROUND=closing", f"REVIEW=none\t{run.end}"]


class TestShow:
    """Telling a run without memory what is recorded and what comes next."""

    def test_branch_without_record(self, run: ReleaseRun) -> None:
        """A release branch nobody audited yet gets a plain answer."""
        git(run.repo, "branch", "other")
        assert rfp.main(["show", "--branch", "other", "--repo-root", str(run.repo)]) == 0
        assert run.capsys.readouterr().out.splitlines() == ["RECORD=none"]

    def test_everything_recorded_is_repeated(self, run: ReleaseRun, github: GitHub) -> None:
        """A later session reads every branch, worktree, base, verified tip and pull request from disk."""
        run.plan(route="focused-prs", selected=["R1", "P1", "R3"], lead=["R3"])
        run.run("start")
        tip = run.fix("io", "src/io.py")
        run.verify("io")
        (run.set / "prs.tsv").write_text(f"io\t{_PR_URL}\n", encoding="utf-8")
        io, docs = (run.trees()[slug] for slug in ("io", "docs"))
        lines = run.run("show")[1]
        assert lines[lines.index(f"SET={run.set.as_posix()}\tv1.3.0\tfocused-prs\tmain") :] == [
            f"SET={run.set.as_posix()}\tv1.3.0\tfocused-prs\tmain",
            "LEAD=R3",
            "PACKAGE=io\tR1\t1",
            f"WORKTREE=io\t{io['branch']}\t{io['worktree']}\t{run.fork}\t{tip}",
            f"PR=io\t{_PR_URL}",
            f"STATE=io\tunknown\t{_PR_URL} could not be read: network down",
            f"NEXT=io\task\t{_PR_URL} could not be read: network down",
            "PACKAGE=docs\tP1\t1",
            f"WORKTREE=docs\t{docs['branch']}\t{docs['worktree']}\t{run.fork}\t-",
            f"STATE=docs\tin-work\t{docs['worktree']}",
            f"NEXT=docs\tfix\t{docs['worktree']}",
            "GATE=work",
        ]

    def test_private_finding_is_marked(self, run: ReleaseRun) -> None:
        """A resumed run sees which findings no public text may describe."""
        run.save({"id": "R2", "private": True})
        marks = {row.split("\t")[0]: row.split("\t")[-1] for row in run.lines("FINDING=")}
        assert marks == {"R1": "-", "R2": "private", "R3": "-", "P1": "-"}

    def test_long_github_error_stays_on_its_line(self, run: ReleaseRun, github: GitHub) -> None:
        """An error of several lines cannot pass for further report lines."""
        _state(run, github, "unknown")
        github.error = "network down\n\nGATE=go on\n"
        assert run.lines("STATE=io\t") == [f"unknown\t{_PR_URL} could not be read: network down GATE=go on"]
        assert len(run.lines("GATE=")) == 1

    def test_record_is_found_from_a_linked_checkout(self, run: ReleaseRun, tmp_path: Path) -> None:
        """The record belongs to the branch, not to the checkout that started the fixes."""
        run.plan()
        git(run.repo, "worktree", "add", "--quiet", "--detach", str(tmp_path / "linked"))
        assert rfp.main(["show", "--branch", "release", "--repo-root", str(tmp_path / "linked")]) == 0
        assert run.capsys.readouterr().out.splitlines()[0] == f"RECORD={run.record.as_posix()}"

    def test_other_checkout_or_branch_is_named(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A resumed run learns from one line whether it stands where it began."""
        assert run.lines("HERE=")[0].split("\t")[::2] == ["yes", "release"]
        linked = tmp_path / "linked"
        git(run.repo, "worktree", "add", "--quiet", "--detach", str(linked))
        assert rfp.main(["show", "--branch", "release", "--repo-root", str(linked)]) == 0
        assert run.capsys.readouterr().out.splitlines()[1].split("\t")[::2] == ["HERE=no", "a detached HEAD"]
        git(run.repo, "checkout", "--quiet", "main")
        assert run.lines("HERE=")[0].split("\t")[::2] == ["no", "main"]

    def test_record_is_readable_after_an_amended_release(self, run: ReleaseRun) -> None:
        """A package that never started does not hide the record when the audited head left the branch."""
        run.plan(selected=["R1"], packages=[_IO])
        git(run.repo, "commit", "--quiet", "--amend", "-m", "reworded")
        assert run.steps()["io"][0] == "start"

    def test_record_stays_out_of_git(self, run: ReleaseRun) -> None:
        """A repository that does not ignore plans still sees no new file."""
        assert run.record.is_dir()
        assert git(run.repo, "status", "--porcelain", "--untracked-files=all") == ""

    def test_similar_branch_names_do_not_share_a_record(self, run: ReleaseRun) -> None:
        """A slash and a dash in a branch name lead to different records."""
        paths = {rfp.Record(rfp.Repo(run.repo, name)).path for name in ("release/1.3", "release-1.3")}
        assert len(paths) == 2

    def test_old_git_is_named(self, run: ReleaseRun, monkeypatch: pytest.MonkeyPatch) -> None:
        """A Git that cannot keep the record is refused by version before anything is offered."""
        real = rfp._run
        monkeypatch.setattr(
            rfp,
            "_run",
            lambda name, args, *rest: (
                (0, "git version 2.35.1", "") if args[-1] == "version" else real(name, args, *rest)
            ),
        )
        assert run.run("checkout") == (1, ["! BLOCKED — release fixes need Git 2.36 or newer, found 2.35"])


def _state(run: ReleaseRun, github: GitHub, state: str) -> None:
    """Bring the ``io`` package into the given state."""
    target = "release" if state in ("changed", "brought") else "main"
    if target == "release":
        _publish_release_branch(run)
    route = {} if state in ("ready", "present", "blocked", "landed") else {"route": "one-pr", "target": target}
    run.plan(selected=["R1"], packages=[_IO], **route)
    if state == "not-started":
        return
    run.run("start")
    if state == "finished":
        (run.set / "result-io.md").write_text("done\n", encoding="utf-8")
    if state in ("in-work", "finished"):
        return
    run.fix("io", "src/io.py")
    run.verify("io")
    if state in ("ready", "present", "blocked", "landed"):
        if state in ("present", "landed"):
            run.land("io")
        if state == "landed":
            run.run("landed")
        if state == "blocked":
            (run.repo / "src/io.py").write_text("mine\n", encoding="utf-8")
        return
    (run.set / "prs.tsv").write_text("io\t-\n" if state == "unnamed" else "", encoding="utf-8")
    if state not in ("unpublished", "unnamed"):
        merge = _merge_on_github(run, github, target, "late-push" if target == "release" else "squash")
    if state == "brought":
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
    if state == "unfetched":
        github.pulls[_PR_URL]["mergeCommit"] = {"oid": "f" * 40}
    if state in ("closed", "waiting"):
        github.pulls[_PR_URL].update(state="CLOSED" if state == "closed" else "OPEN", mergeCommit=None)
    if state == "unknown":
        github.pulls.clear()


class TestNextStep:
    """Giving each fix exactly one next step in every part of a run."""

    @pytest.mark.parametrize(
        ("state", "steps"),
        [
            # new prepare, new audit, audit on its own, prepare after its audit, after the release gate
            pytest.param("not-started", ("drop", "drop", "start", "start", "leave"), id="not-started"),
            pytest.param("in-work", ("ask", "ask", "fix", "fix", "leave"), id="in-work"),
            pytest.param("finished", ("collect", "collect", "collect", "collect", "leave"), id="finished"),
            pytest.param("unpublished", ("publish", "publish", "publish", "publish", "leave"), id="unpublished"),
            pytest.param("unnamed", ("ask", "leave", "leave", "ask", "leave"), id="address-not-known"),
            pytest.param("waiting", ("leave", "leave", "leave", "ask", "leave"), id="open-pull-request"),
            pytest.param("unknown", ("ask", "leave", "leave", "ask", "leave"), id="github-unreadable"),
            pytest.param("unfetched", ("run", "leave", "leave", "run", "leave"), id="merge-not-fetched"),
            pytest.param("blocked", ("ask", "leave", "leave", "ask", "leave"), id="local-file-in-the-way"),
            pytest.param("ready", ("run", "leave", "leave", "run", "leave"), id="ready"),
            pytest.param("changed", ("ask", "leave", "leave", "ask", "leave"), id="changed-during-review"),
            pytest.param("brought", ("here", "here", "leave", "prove", "leave"), id="changed-and-pulled"),
            pytest.param("present", ("leave", "leave", "leave", "prove", "leave"), id="present"),
            pytest.param("closed", ("ask", "leave", "leave", "ask", "leave"), id="closed-pull-request"),
            pytest.param("landed", ("done", "done", "done", "done", "done"), id="landed"),
        ],
    )
    def test_step_follows_state_and_part_of_run(
        self, run: ReleaseRun, github: GitHub, state: str, steps: tuple[str, ...]
    ) -> None:
        """No state is left without a step, whichever part of the run asks."""
        _state(run, github, state)
        run.phase("prepare", "pinned")
        assert run.states() == {"io": "unclear" if state in ("unnamed", "closed") else state}
        found = []
        for part in ("prepare begun", "audit begun", "audit pinned", "prepare pinned", "prepare proved"):
            run.phase(*part.split())
            found.append(run.steps()["io"][0])
        assert tuple(found) == steps

    def test_every_state_has_a_step_for_every_part(self) -> None:
        """The table names one known step per part of a run."""
        known = {"drop", "start", "fix", "collect", "publish", "run", "ask", "prove", "leave", "done", "here"}
        assert {len(steps) for steps in rfp._NEXT.values()} == {len(rfp.Phase)}
        assert {step for steps in rfp._NEXT.values() for step in steps} <= known
        gate = list(rfp.Phase).index(rfp.Phase.GATE)
        assert "leave" not in {steps[gate] for steps in rfp._NEXT.values()}

    def test_unfinished_work_of_an_earlier_run_is_asked_about(
        self, run: ReleaseRun, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only the user knows whether another session still works on a fix, so its age decides nothing."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        now = rfp._now()
        monkeypatch.setattr(rfp, "_now", lambda: now + 600)
        step, reason = run.steps("prepare")["io"]
        assert (step, reason.split(",")[0]) == ("ask", "started 10 min ago in an earlier run")
        run.pin()
        assert (run.steps()["io"][0], run.gate()) == ("ask", "ask")
        assert run.answer("later") == (0, ["ANSWER=io\tlater\tmy words"])
        assert (run.steps()["io"], run.gate()) == (["leave", "decided for this run: my words"], "prove")
        run.pin("audit")
        assert run.steps()["io"][0] == "leave"

    def test_unread_pull_request_is_asked_about_at_the_gate(self, run: ReleaseRun, github: GitHub) -> None:
        """A run that must stay offline still says which fix it could not look at."""
        _state(run, github, "unknown")
        lines = run.run("show", "--offline")[1]
        assert f"NEXT=io\task\t{_PR_URL} was not read" in lines
        assert lines[-1] == "GATE=ask"

    def test_nothing_lands_after_the_gate(self, run: ReleaseRun, github: GitHub) -> None:
        """A pull request merged while the release is written waits for the next prepare."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        merged = dict(github.pulls[_PR_URL])
        github.pulls[_PR_URL].update(state="OPEN", mergeCommit=None)
        run.run("landed")
        github.pulls[_PR_URL] = merged
        assert (run.states(), run.steps()["io"][0], run.gate()) == ({"io": "ready"}, "leave", "go on")

    def test_missing_worktree_is_created_again(self, run: ReleaseRun) -> None:
        """A start that was interrupted before it made the tree leaves the package to be started."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        entry = run.trees()["io"]
        shutil.rmtree(entry["worktree"])
        assert run.steps()["io"][0] == "start"
        assert run.run("start")[0] == 0
        assert run.steps() == {"io": ["fix", entry["worktree"]]}

    def test_pull_request_counts_only_by_its_address(self, run: ReleaseRun, github: GitHub) -> None:
        """A pull request with the same branch name is never taken for this fix; the user names the right one."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        (run.set / "prs.tsv").write_text("io\t-\n", encoding="utf-8")
        for mode in ("", "prepare"):
            step, reason = run.steps(mode)["io"]
            assert (step, reason.startswith("the address of the pull request from release-fix-")) == ("ask", True)
            assert run.gate() == "ask"
        (run.set / "prs.tsv").write_text(f"io\t{_PR_URL}\n", encoding="utf-8")
        run.land("io")
        assert run.pin()[0] == "LANDED=io"

    def test_one_answer_covers_every_named_package(self, run: ReleaseRun) -> None:
        """The answer to one question is on disk as a whole, or not at all."""
        run.plan()
        run.run("start")
        code, lines = run.answer("later", slug="io,docs")
        assert (code, lines) == (0, ["ANSWER=io\tlater\tmy words", "ANSWER=docs\tlater\tmy words"])
        run.begin()
        assert run.answer("later", slug="io,gone")[0] == 1
        assert run.trees()["io"]["answer"] == ""

    def test_answer_holds_for_verified_files_that_arrive_later(self, run: ReleaseRun) -> None:
        """What the user left out of the run is not counted as landed, so it needs an audit of its own."""
        _start_and_verify(run)
        _, command = run.steps()["io"]
        run.answer("later")
        git(run.repo, *shlex.split(command)[1:])
        lines = run.run("landed")[1]
        assert lines[0] == "NOT_LANDED=io\tdecided for this run: my words"
        assert [line for line in lines if line.startswith("RERUN=")]
        assert run.pin()[0] == "LANDED=io"

    def test_answer_before_the_pin_holds_when_the_files_arrive(self, run: ReleaseRun) -> None:
        """A fix left out before the audit is not reported as landed by that run; the next one counts it."""
        _start_and_verify(run)
        run.begin()
        _, command = run.steps()["io"]
        run.answer("later")
        git(run.repo, *shlex.split(command)[1:])
        assert "LANDED=io" not in run.pin()
        assert run.pin()[0] == "LANDED=io"

    def test_answer_ends_the_questions_of_this_run(self, run: ReleaseRun, github: GitHub) -> None:
        """A fix the user left out is not landed when its pull request is merged a moment later."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        merged = dict(github.pulls[_PR_URL])
        github.pulls[_PR_URL].update(state="OPEN", mergeCommit=None)
        assert run.gate() == "ask"
        run.answer("later")
        github.pulls[_PR_URL] = merged
        assert (run.steps()["io"][0], run.gate()) == ("leave", "prove")
        assert run.run("landed")[1][0].startswith("NOT_LANDED=io\t")
        assert run.steps("prepare")["io"][0] == "run"

    def test_only_audited_content_is_taken_over_after_the_pin(self, run: ReleaseRun, github: GitHub) -> None:
        """What was pulled before the pin counts, although GitHub could not be read then; anything later does not."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", "late-push")
        code, lines = run.answer("here")
        assert (code, "does not cover" in lines[0]) == (1, True)
        code, lines = run.answer("here", "--commit", merge)
        assert (code, "is not on the audited head" in lines[0]) == (1, True)
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
        assert run.steps()["io"][0] == "prove"
        run.pin()
        run.take_over()
        assert run.states() == {"io": "landed"}
        assert run.run("landed")[1] == [f"AUDITED_END={run.end}", f"HEAD_SHA={run.end}"]
        assert run.answer("later")[0] == 1

    def test_gate_goes_on_after_the_proof(self, run: ReleaseRun) -> None:
        """The gate is passed only for the head that was proved."""
        _start_and_verify(run)
        assert run.gate() == "work"
        run.land("io")
        assert run.gate() == "prove"
        run.run("landed")
        assert run.gate() == "go on"
        commit(run.repo, {"other.txt": "later\n"})
        assert run.gate() == "prove"

    def test_branch_that_moved_after_the_proof_needs_another_prepare(self, run: ReleaseRun) -> None:
        """A fix merged late, or an empty commit, is never covered by documents written for the older head."""
        _start_and_verify(run)
        assert run.run("landed")[1][0].startswith("NOT_LANDED=io\t")
        tip = run.trees()["io"]["tip"]
        git(run.repo, "cherry-pick", f"{run.end}..{tip}")
        lines = run.run("landed")[1]
        assert lines[-2:] == [
            "RERUN=the release branch moved after its landing was proved",
            f"HEAD_SHA={git(run.repo, 'rev-parse', 'HEAD')}",
        ]
        assert {"UNAUDITED=src/io.py", "UNAUDITED=tests/test_io.py"} <= set(lines)
        assert (run.run("landed")[1], run.gate()) == (lines, "go on")
        git(run.repo, "commit", "--quiet", "--allow-empty", "-m", "rerun CI")
        assert run.gate() == "prove"
        assert len([line for line in run.run("landed")[1] if line.startswith("RERUN=")]) == 1
        assert "another prepare has to audit the branch" in run.run("close")[1][1]
        assert run.pin()[0] == "LANDED=io"

    def test_worktree_can_be_made_again_after_a_sibling_landed(self, run: ReleaseRun) -> None:
        """A lost directory does not force out the fixes of the set that are on the release branch already."""
        run.plan()
        run.run("start")
        run.fix("io", "src/io.py")
        run.verify("io")
        run.land("io")
        shutil.rmtree(run.trees()["docs"]["worktree"])
        assert run.steps()["docs"][0] == "start"
        assert run.run("start")[0] == 0
        run.fix("docs", "README.md")
        run.verify("docs")
        run.land("docs")
        assert run.run("landed")[1][:2] == ["LANDED=io", "LANDED=docs"]


class TestReadiness:
    """Offering a landing command only when it can finish and loses nothing."""

    @pytest.mark.parametrize("slug", ["io", "docs"])
    def test_finished_package_is_ready_while_other_is_out(self, run: ReleaseRun, slug: str) -> None:
        """One unfinished package does not hold back the other."""
        run.plan()
        run.run("start")
        run.fix(slug, {"io": "src/io.py", "docs": "README.md"}[slug])
        run.verify(slug)
        assert run.states() == {"io": "in-work", "docs": "in-work", slug: "ready"}
        run.land(slug)
        assert run.states()[slug] == "present"

    @pytest.mark.parametrize("ignored", [pytest.param(True, id="ignored"), pytest.param(False, id="untracked")])
    def test_local_file_is_never_overwritten(self, run: ReleaseRun, ignored: bool) -> None:
        """A local file at a path the fix adds is named, although Git would replace an ignored one silently."""
        name = "settings.local" if ignored else "settings.txt"
        _start_and_add(run, name, "shipped\n")
        run.verify("io")
        (run.repo / name).write_text("mine\n", encoding="utf-8")
        assert run.states() == {"io": "blocked"}
        assert run.steps()["io"][1].endswith(name)

    def test_file_of_a_single_commit_is_protected(self, run: ReleaseRun) -> None:
        """A file one commit adds and the next removes would still replace the user's ignored copy on the way."""
        _start_and_add(run, "tmp.local", "scratch\n")
        tree = Path(run.trees()["io"]["worktree"])
        git(tree, "rm", "--quiet", "tmp.local")
        commit(tree, {"src/io.py": "fixed\n"})
        run.verify("io")
        (run.repo / "tmp.local").write_text("mine\n", encoding="utf-8")
        assert run.steps()["io"] == ["ask", "commit these files or move them away first: tmp.local"]

    @pytest.mark.parametrize("kind", ["file", "link"])
    def test_ignored_entry_at_a_parent_path_is_protected(self, run: ReleaseRun, kind: str) -> None:
        """A file or a link where a fix needs a directory would be replaced, a linked data directory included."""
        _start_and_add(run, "data.local/x.py", "new\n")
        run.verify("io")
        place = run.repo / "data.local"
        if kind == "file":
            place.write_text("mine\n", encoding="utf-8")
        else:
            (run.repo.parent / "elsewhere").mkdir()
            try:
                place.symlink_to(run.repo.parent / "elsewhere", target_is_directory=True)
            except OSError:
                pytest.xfail("this host does not allow links")
        assert run.steps()["io"] == ["ask", "commit these files or move them away first: data.local"]

    def test_file_brought_along_by_a_merge_is_protected(self, run: ReleaseRun, github: GitHub) -> None:
        """A local file is in the way of everything a merge brings, not only of the fix itself."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release")
        (run.repo / "other.txt").write_text("mine\n", encoding="utf-8")
        assert run.steps("prepare")["io"] == ["ask", "commit these files or move them away first: other.txt"]

    def test_merge_that_has_to_wait_asks_for_no_free_files(self, run: ReleaseRun, github: GitHub) -> None:
        """Nobody is asked to commit a file for a merge that this run will not make."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release")
        (run.repo / "other.txt").write_text("mine\n", encoding="utf-8")
        step, reason = run.steps()["io"]
        assert (step, "this audit did not cover" in reason) == ("ask", True)
        assert run.lines("BRINGS=") == ["io\tother.txt"]

    @pytest.mark.parametrize("folder", ["", "src"])
    def test_changed_release_file_refuses_fix(self, run: ReleaseRun, folder: str) -> None:
        """A fix made for an older version of a file is not offered, wherever in the checkout the session started."""
        _start_and_verify(run)
        commit(run.repo, {"src/io.py": "changed meanwhile\n"})
        assert rfp.main(["show", "--branch", "release", "--repo-root", str(run.repo / folder)]) == 0
        assert "NEXT=io\tdrop\tchanged on the release branch since the fix started" in run.capsys.readouterr().out

    @pytest.mark.parametrize(
        ("changes", "state", "reason"),
        [
            pytest.param({"state": "OPEN", "mergeCommit": None}, "waiting", "is not merged (state OPEN)", id="open"),
            pytest.param({"state": "CLOSED", "mergeCommit": None}, "unclear", "(state CLOSED)", id="closed-unmerged"),
            pytest.param({"headRefName": "someone-else"}, "unclear", "goes from someone-else into", id="other-branch"),
            pytest.param({"baseRefName": "develop"}, "unclear", "into develop, not from", id="other-target"),
            pytest.param(
                {"headRefOid": "a" * 40, "commits": [{"oid": "a" * 40}]},
                "changed",
                "in another version than the checked one",
                id="without-verified-commit",
            ),
        ],
    )
    def test_pull_request_needs_proof(
        self, run: ReleaseRun, github: GitHub, changes: dict[str, Any], state: str, reason: str
    ) -> None:
        """Only a merged pull request that ends with the verified commit and has the recorded target gets a command."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        github.pulls[_PR_URL].update(changes)
        assert run.states() == {"io": state}
        step, text = run.steps()["io"]
        assert (step, reason in text) == ("ask", True)

    def test_pull_request_of_another_repository_is_refused(self, run: ReleaseRun, github: GitHub) -> None:
        """A wrong address never leads to a landing command, although the branch names match."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        url = "https://github.com/somebody/demo/pull/3"
        github.pulls[url] = github.pulls[_PR_URL]
        (run.set / "prs.tsv").write_text(f"io\t{url}\n", encoding="utf-8")
        assert run.steps()["io"] == ["ask", f"{url} is not a pull request of acme/demo"]

    def test_rewritten_open_pull_request_waits(self, run: ReleaseRun, github: GitHub) -> None:
        """A branch rebased during its review is not given up before its merge, and the user brings it in then."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", "rewritten")
        github.pulls[_PR_URL].update(state="OPEN", mergeCommit=None)
        assert run.steps("prepare")["io"][0] == "leave"
        assert "does not hold the verified commit" in run.steps()["io"][1]
        github.pulls[_PR_URL].update(state="MERGED", mergeCommit={"oid": merge})
        assert run.steps()["io"][0] == "ask"
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
        step, _, reason = run.steps("prepare")["io"]
        assert (step, "the verified commit was never part of it" in reason) == ("here", True)
        assert run.answer("here", "--commit", merge)[0] == 0
        assert run.pin()[0].startswith("HANDED=io\t")

    def test_later_verified_commit_is_named_until_it_is_pushed(self, run: ReleaseRun, github: GitHub) -> None:
        """A pull request that lacks the last checked commit is asked about with that commit, not worked on forever."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        github.pulls[_PR_URL].update(state="OPEN", mergeCommit=None)
        tip = run.fix("io", "src/io.py", "better\n")
        run.verify("io")
        step, reason = run.steps()["io"]
        assert (step, reason.endswith(f"it does not hold the verified commit {tip}"), run.gate()) == (
            "ask",
            True,
            "ask",
        )

    def test_addition_of_a_review_is_named_beside_the_verified_files(self, run: ReleaseRun, github: GitHub) -> None:
        """Verified files copied early do not hide what the merged pull request gained since."""
        tip = _start_and_verify(run, route="one-pr")
        merge = _merge_on_github(run, github, "main")
        git(run.repo, "cherry-pick", f"{run.fork}..{tip}")
        assert run.states() == {"io": "present"}
        github.pulls[_PR_URL]["headRefOid"] = "a" * 40
        github.pulls[_PR_URL]["files"].append({"path": "src/more.py"})
        step, reason = run.steps("prepare")["io"]
        assert (step, merge in reason, reason.endswith(": src/more.py")) == ("ask", True, True)

    @pytest.mark.parametrize("mode", ["prepare", "audit"])
    def test_other_merged_version_stays_out_until_it_is_settled(
        self, run: ReleaseRun, github: GitHub, mode: str
    ) -> None:
        """Verified files copied early do not end the matter when the pull request was merged with more."""
        tip = _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main", "late-file")
        git(run.repo, "cherry-pick", f"{run.fork}..{tip}")
        assert run.steps(mode)["io"][0] == ("ask" if mode == "prepare" else "leave")
        github.pulls.clear()
        assert not [line for line in run.pin(mode) if line.startswith("LANDED=")]
        assert run.states()["io"] != "landed"

    def test_merged_fix_whose_file_moved_on_is_asked_about(self, run: ReleaseRun, github: GitHub) -> None:
        """A checked and merged fix is not given up because the release branch changed the same file."""
        _start_and_verify(run, route="one-pr")
        merge = _merge_on_github(run, github, "main")
        commit(run.repo, {"src/io.py": "changed meanwhile\n"})
        step, reason = run.steps("prepare")["io"]
        assert (step, merge in reason, reason.endswith("changed src/io.py too")) == ("ask", True, True)

    def test_merge_over_a_changed_release_file_is_asked_about(self, run: ReleaseRun, github: GitHub) -> None:
        """Git could combine both edits of a file into a version nobody checked."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release", "alone")
        commit(run.repo, {"src/io.py": "old\nand more\n"})
        step, reason = run.steps("prepare")["io"]
        assert (step, reason.endswith("the release branch changed src/io.py too")) == ("ask", True)

    def test_fix_copied_by_hand_needs_no_merge(self, run: ReleaseRun, github: GitHub) -> None:
        """Verified content that already is on the release branch counts, although the merge commit is missing there."""
        _publish_release_branch(run)
        tip = _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release")
        git(run.repo, "cherry-pick", f"{run.trees()['io']['base']}..{tip}")
        assert run.states() == {"io": "present"}
        assert run.pin()[0] == "LANDED=io"

    def test_unfetched_merge_can_be_fetched(self, run: ReleaseRun, github: GitHub) -> None:
        """The printed fetch gets exactly the missing merge, also when the target branch has moved on or is gone."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        other = run.repo.parent / "other"
        git(run.repo, "clone", "--quiet", str(run.repo.parent / "acme" / "demo.git"), str(other))
        merge = commit(other, {"src/io.py": 'x = "ab"\n', "tests/test_io.py": "check\n"}, "squashed elsewhere")
        git(other, "push", "--quiet", "origin", "HEAD:refs/heads/gone")
        github.pulls[_PR_URL]["mergeCommit"] = {"oid": merge}
        assert run.steps()["io"] == ["run", f"git fetch upstream {merge}"]
        run.land("io")
        assert run.steps()["io"][1].startswith("git cherry-pick ")

    @pytest.mark.parametrize(
        ("files", "changes"),
        [
            pytest.param(["README.md", "readme.md"], {"readme.md": "new\n"}, id="case-of-a-name"),
            pytest.param(["src", "src/io.py"], {"src": "new\n"}, id="directory-becomes-a-file"),
        ],
    )
    def test_renamed_entry_can_be_fixed(self, run: ReleaseRun, files: list[str], changes: dict[str, str]) -> None:
        """Tracked content that only changes its name or kind is not in the way of its own fix."""
        run.plan(selected=["R1"], packages=[{**_IO, "files": files}])
        assert run.run("start")[0] == 0
        tree = Path(run.trees()["io"]["worktree"])
        gone = next(name for name in files if name not in changes)
        git(tree, "rm", "--quiet", gone)
        commit(tree, changes)
        assert run.verify("io")[0] == 0
        assert run.steps()["io"][0] == "run"

    @pytest.mark.parametrize("folder", ["", "src"])
    def test_unfinished_operation_blocks_checkout(self, run: ReleaseRun, folder: str) -> None:
        """A pending cherry-pick is found from any directory, even when nothing is staged or changed."""
        command = ["checkout", "--branch", "release", "--repo-root", str(run.repo / folder), "--end", run.end]
        assert rfp.main(command) == 0
        assert run.capsys.readouterr().out == "CHECKOUT=ready\n"
        (run.repo / ".git" / "CHERRY_PICK_HEAD").write_text(f"{run.end}\n", encoding="utf-8")
        assert rfp.main(command) == 1
        assert "unfinished in the release checkout (CHERRY_PICK_HEAD)" in run.capsys.readouterr().out

    def test_fixes_need_a_primary_checkout(self, run: ReleaseRun, tmp_path: Path) -> None:
        """A bare repository with linked worktrees has no place for the fixes, which is said before they are offered."""
        bare, tree = tmp_path / "bare.git", tmp_path / "tree"
        git(run.repo, "clone", "--quiet", "--bare", ".", str(bare))
        git(bare, "worktree", "add", "--quiet", str(tree), "release")
        assert rfp.main(["checkout", "--branch", "release", "--repo-root", str(tree)]) == 1
        assert "primary checkout unavailable" in run.capsys.readouterr().out

    def test_checkout_names_other_branch_and_staged_file(self, run: ReleaseRun) -> None:
        """Everything that has to be cleared is named in one answer, and no fix is offered before."""
        _start_and_verify(run)
        git(run.repo, "checkout", "--quiet", "--detach")
        (run.repo / "notes.txt").write_text("staged\n", encoding="utf-8")
        git(run.repo, "add", "notes.txt")
        code, lines = run.run("checkout")
        assert (code, len(lines)) == (1, 2)
        assert "a detached HEAD, not on release" in lines[0]
        assert run.states() == {"io": "blocked"}


def _start_and_add(run: ReleaseRun, name: str, text: str) -> None:
    """Start the ``io`` package and commit a file there that the repository may ignore."""
    run.plan(selected=["R1"], packages=[{**_IO, "files": ["src/io.py", name]}])
    run.run("start")
    tree = Path(run.trees()["io"]["worktree"])
    (tree / name).parent.mkdir(exist_ok=True)
    (tree / name).write_text(text, encoding="utf-8")
    git(tree, "add", "--force", "--", name)
    git(tree, "commit", "--quiet", "-m", "add file")


def _publish_release_branch(run: ReleaseRun) -> None:
    """Put the release branch on the remote, so that a pull request can target it."""
    git(run.repo, "push", "--quiet", "upstream", "release")
    git(run.repo, "fetch", "--quiet", "upstream")


class TestLanded:
    """Proving what the release branch holds."""

    def test_each_package_gets_its_own_result(self, run: ReleaseRun) -> None:
        """A commit nobody audited is named with its files, whatever landed beside it."""
        run.plan()
        run.run("start")
        run.fix("io", "src/io.py")
        run.fix("docs", "README.md")
        run.verify("io")
        run.verify("docs")
        run.land("io")
        other = commit(run.repo, {"other.txt": "unrelated\n"}, "unrelated work")
        expected = [
            "LANDED=io",
            "NOT_LANDED=docs\tREADME.md on the release branch is not the verified version",
            "UNAUDITED=other.txt",
            f"COMMIT={other} unrelated work",
            f"COMMIT={git(run.repo, 'rev-parse', 'HEAD~1')} fix io",
            "RERUN=the release branch holds content that this audit did not cover",
            f"AUDITED_END={run.end}",
            f"HEAD_SHA={git(run.repo, 'rev-parse', 'HEAD')}",
        ]
        assert run.run("landed") == (0, expected)
        assert (run.record / "landing.txt").read_text(encoding="utf-8").splitlines() == expected

    def test_line_endings_converted_on_checkout_are_no_change(self, run: ReleaseRun) -> None:
        """With the default of Git for Windows a tree holds CRLF, yet only the edited file counts as changed."""
        convert = ("-c", "core.autocrlf=true")
        git(run.repo, "config", "core.autocrlf", "true")
        run.plan(selected=["R1"], packages=[_IO])
        assert run.run("start")[0] == 0
        tree = Path(run.trees()["io"]["worktree"])
        assert (tree / "README.md").read_bytes() == b"old\r\n"
        (tree / "src/io.py").write_bytes(b"fixed\r\n")
        git(tree, *convert, "add", "--all")
        git(tree, *convert, "commit", "--quiet", "-m", "fix io")
        assert run.verify("io")[0] == 0
        step, command = run.steps()["io"]
        assert step == "run"
        git(run.repo, *convert, *shlex.split(command)[1:])
        assert run.run("landed")[1][0] == "LANDED=io"

    def test_other_checked_out_branch_changes_no_verdict(self, run: ReleaseRun) -> None:
        """A fix merged into another branch has not landed, although that branch is checked out."""
        tip = _start_and_verify(run)
        git(run.repo, "checkout", "--quiet", "-b", "other")
        git(run.repo, "cherry-pick", f"{run.end}..{tip}")
        assert run.states() == {"io": "blocked"}
        assert run.run("landed")[1][0].startswith("NOT_LANDED=io\t")

    @pytest.mark.parametrize("path", ["other.txt", "src/io.py"])
    def test_reverted_commit_is_reported(self, run: ReleaseRun, path: str) -> None:
        """Work that was reverted again changes no file, but the report still names every commit that ships."""
        _start_and_verify(run)
        commit(run.repo, {path: "x\n"}, "unreviewed work")
        git(run.repo, "revert", "--no-edit", "HEAD")
        run.land("io")
        lines = run.run("landed")[1]
        assert lines[0] == "LANDED=io"
        titles = [line.split(" ", 1)[1] for line in lines if line.startswith("COMMIT=")]
        assert titles == ["fix io", "fix io", 'Revert "unreviewed work"', "unreviewed work"]
        assert not [line for line in lines if line.startswith(("UNAUDITED=", "RERUN="))]

    def test_fix_that_did_not_stay_is_looked_at_again(self, run: ReleaseRun) -> None:
        """A revert after the proof keeps the release from being ready and brings the finding back to the audit."""
        _start_and_verify(run)
        run.land("io")
        run.run("landed")
        run.resolve("R1")
        git(run.repo, "revert", "--no-edit", f"{run.end}..HEAD")
        assert run.run("close") == (
            1,
            ["! BLOCKED — release moved after its landing was proved; run landed again"],
        )
        assert "RERUN=the release branch moved after its landing was proved" in run.run("landed")[1]
        assert run.run("close")[1][1].startswith("KEPT=findings unresolved: R2, R3, P1; another prepare has to audit")
        run.pin()
        assert run.checks() == ["R1"]
        assert run.steps()["io"][0] == "done"

    def test_one_report_judges_one_head(self, run: ReleaseRun, monkeypatch: pytest.MonkeyPatch) -> None:
        """A commit made while the proof runs is left to the next proof, which the gate then asks for."""
        _start_and_verify(run)
        run.land("io")
        head, real = git(run.repo, "rev-parse", "HEAD"), rfp._landing
        monkeypatch.setattr(rfp, "_landing", lambda *a, **k: (real(*a, **k), commit(run.repo, {"late.txt": "x\n"}))[0])
        assert run.run("landed")[1][-1] == f"HEAD_SHA={head}"
        assert run.gate() == "prove"

    def test_half_landed_fix_is_not_audited_content(self, run: ReleaseRun) -> None:
        """When only one commit of a fix was picked, the part that ships is named and nobody audited it."""
        tip = _start_and_verify(run)
        git(run.repo, "cherry-pick", f"{tip}~1")
        lines = run.run("landed")[1]
        assert lines[0] == "NOT_LANDED=io\tsrc/io.py on the release branch is not the verified version"
        assert lines[1] == f"PARTIAL=io\ttests/test_io.py\t{git(run.repo, 'rev-parse', '--short', 'HEAD')}"
        assert "UNAUDITED=tests/test_io.py" in lines

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param('x = "ab"\ny = 1\n', id="edited-after-landing"),
            pytest.param('x = "a b"\n', id="whitespace-only"),
        ],
    )
    def test_altered_fix_is_refused(self, run: ReleaseRun, text: str) -> None:
        """A fix somebody changed on the release branch is not the verified one, and its commits are named."""
        _start_and_verify(run)
        run.land("io")
        altered = commit(run.repo, {"src/io.py": text}, "touch up")
        lines = run.run("landed")[1]
        assert lines[0].startswith("NOT_LANDED=io\tsrc/io.py on the release branch")
        assert git(run.repo, "rev-parse", "--short", altered) in lines[0]
        assert "UNAUDITED=src/io.py" in lines

    def test_changed_file_mode_is_not_the_verified_fix(self, run: ReleaseRun) -> None:
        """Equal text with another mode is another file."""
        _start_and_verify(run)
        run.land("io")
        git(run.repo, "update-index", "--chmod=+x", "src/io.py")
        git(run.repo, "commit", "--quiet", "-m", "mode")
        assert run.run("landed")[1][0].startswith("NOT_LANDED=io\tsrc/io.py ")

    def test_unverified_work_never_counts(self, run: ReleaseRun) -> None:
        """A worker whose commit was not accepted has not landed."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        assert run.run("landed")[1][0] == "NOT_LANDED=io\tno verified commit"

    @pytest.mark.parametrize(
        "strategy",
        [
            pytest.param("squash", id="squash"),
            pytest.param("no-ff", id="merge-commit"),
            pytest.param("rebase", id="rebase"),
            pytest.param("updated-branch", id="updated-branch"),
        ],
    )
    def test_other_target_gives_only_verified_fix(self, run: ReleaseRun, github: GitHub, strategy: str) -> None:
        """However the pull request was merged, the release gets the verified commits and nothing else of the target."""
        _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main", strategy)
        run.land("io")
        code, lines = run.run("landed")
        assert (code, lines[0]) == (0, "LANDED=io")
        assert not [line for line in lines if line.startswith(("UNAUDITED=", "RERUN="))]

    def test_release_rebased_by_the_user_holds_the_fix(self, run: ReleaseRun, github: GitHub) -> None:
        """A run that begins after the user replayed the release on the merged pull request lands nothing."""
        _start_and_verify(run, route="one-pr")
        merge = _merge_on_github(run, github, "main")
        git(run.repo, "rebase", "--quiet", merge)

        assert run.steps("prepare")["io"][0] == "leave"
        assert run.states() == {"io": "present"}
        assert run.pin()[0] == "LANDED=io"
        assert run.states() == {"io": "landed"}

    def test_merge_never_stashes_local_edits(self, run: ReleaseRun, github: GitHub) -> None:
        """A user who lets Git stash on every merge still keeps the edits in place during a landing."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", "alone")
        assert run.steps()["io"] == ["run", f"git merge --no-autostash --no-edit {merge}"]

    def test_verdict_given_before_a_rebase_is_looked_at_again(self, run: ReleaseRun) -> None:
        """A judged commit that a rebase left behind gets a second look, or no tag would ever release its finding."""
        run.resolve()
        git(run.repo, "commit", "--quiet", "--amend", "-m", "same content, new history")
        run.pin()
        assert run.checks() == ["R1", "R2", "R3", "P1"]

    @pytest.mark.parametrize("strategy", ["late-push", "late-squash", "late-rebase", "rewritten"])
    def test_version_changed_in_review_is_brought_in_by_the_user(
        self, run: ReleaseRun, github: GitHub, strategy: str
    ) -> None:
        """No command is printed for content nobody checked; the user's adapted copy ends the matter."""
        _start_and_verify(run, route="one-pr")
        merge = _merge_on_github(run, github, "main", strategy)
        text = f"{_PR_URL} was merged as {merge} in another version than the checked one: src/io.py"
        assert run.steps() == {"io": ["ask", text]}
        assert run.steps("prepare") == {"io": ["ask", text]}
        commit(run.repo, {"src/io.py": "adapted\n"}, "by hand")
        assert run.answer("here")[0] == 0
        report = run.pin()
        assert report[0] == "HANDED=io\tmy words"
        assert report[1].endswith(" by hand")
        assert (run.states(), run.steps()["io"][0]) == ({"io": "landed"}, "done")
        assert run.run("landed")[1] == [f"AUDITED_END={run.end}", f"HEAD_SHA={run.end}"]

    def test_file_added_in_review_needs_no_question_once_merged(self, run: ReleaseRun, github: GitHub) -> None:
        """A pull request that gained a file waits for the user only until its merge is on the release branch."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", "late-file")
        assert (run.states()["io"], run.steps()["io"][0]) == ("changed", "ask")
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
        assert (run.states()["io"], run.steps()["io"][0]) == ("present", "prove")
        lines = run.run("landed")[1]
        assert lines[0] == "LANDED=io"
        assert "UNAUDITED=extra.txt" in lines

    def test_older_version_of_another_fix_waits(self, run: ReleaseRun, github: GitHub) -> None:
        """At the gate a merge may bring no part of another fix, although each commit of it was verified."""
        _publish_release_branch(run)
        run.plan(route="focused-prs", target="release")
        run.run("start")
        first = run.fix("docs", "README.md", "draft\n")
        run.fix("docs", "README.md")
        run.fix("io", "src/io.py")
        for slug in ("io", "docs"):
            run.verify(slug)
        git(run.repo, "checkout", "--quiet", "--detach", "release")
        git(run.repo, "cherry-pick", first)
        git(run.repo, "branch", "company")
        git(run.repo, "checkout", "--quiet", "release")
        _merge_on_github(run, github, "company")
        github.pulls[_PR_URL]["baseRefName"] = "release"
        assert "io\tREADME.md" in run.lines("BRINGS=")
        assert run.steps()["io"][0] == "ask"

    def test_release_target_alone_brings_nothing_else(self, run: ReleaseRun, github: GitHub) -> None:
        """A merge that holds only the fix is offered without a warning."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release", "alone")
        assert run.lines("BRINGS=") == []
        run.land("io")
        lines = run.run("landed")[1]
        assert (lines[0], lines[-2]) == ("LANDED=io", f"AUDITED_END={run.end}")
        assert not [line for line in lines if line.startswith("UNAUDITED=")]

    @pytest.mark.parametrize(
        ("strategy", "brought"),
        [
            pytest.param("squash", ["other.txt"], id="target-moved-on"),
            pytest.param("edited-merge", ["README.md", "other.txt"], id="edited-while-merging"),
        ],
    )
    def test_company_of_a_merge_waits_for_an_audit(
        self, run: ReleaseRun, github: GitHub, strategy: str, brought: list[str]
    ) -> None:
        """A merge that brings other work is asked about at the gate; the next prepare lands and audits it."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        _merge_on_github(run, github, "release", strategy)
        assert run.lines("BRINGS=") == [f"io\t{path}" for path in brought]
        assert (run.steps()["io"][0], run.gate()) == ("ask", "ask")

        run.land("io", "prepare")
        lines = run.pin()
        assert lines[0] == "LANDED=io"
        assert not [line for line in lines if line.startswith("RERUN=")]
        assert any(row.endswith(" target work") for row in run.lines("BEFORE_AUDIT\tCOMMIT="))
        assert run.states() == {"io": "landed"}

    @pytest.mark.parametrize("copied", [pytest.param(False, id="not-there"), pytest.param(True, id="copied-by-hand")])
    def test_proof_needs_only_the_branch(self, run: ReleaseRun, github: GitHub, copied: bool) -> None:
        """Equal content proves a landing, so a run without GitHub can finish; a pull request alone proves nothing."""
        tip = _start_and_verify(run, route="one-pr")
        _merge_on_github(run, github, "main")
        if copied:
            git(run.repo, "cherry-pick", f"{run.fork}..{tip}")
        github.pulls.clear()
        code, lines = run.run("landed")
        assert (code, lines[0].split("\t")[0]) == (0, "LANDED=io" if copied else "NOT_LANDED=io")
        assert not [line for line in lines if line.startswith("RERUN=")]


class TestLaterRun:
    """Carrying findings and fixes from one run of a release to the next."""

    def test_pull_request_merged_after_the_run_lands_in_the_next(self, run: ReleaseRun, github: GitHub) -> None:
        """A later run lands the merged fix, audits the new head and closes the record once all is resolved."""
        _start_and_verify(run, route="one-pr")
        merge = _merge_on_github(run, github, "main")
        github.pulls[_PR_URL].update(state="OPEN", mergeCommit=None)
        assert run.run("landed")[1][0].startswith("NOT_LANDED=io\t")
        assert run.run("close")[1][1] == "KEPT=fixes out: io; findings unresolved: R1, R2, R3, P1"

        github.pulls[_PR_URL].update(state="MERGED", mergeCommit={"oid": merge})
        run.land("io", "prepare")
        assert run.pin()[0] == "LANDED=io"
        assert run.run("landed") == (0, [f"AUDITED_END={run.end}", f"HEAD_SHA={run.end}"])
        run.resolve()
        assert run.run("close")[1][1] == "KEPT=no tag holds the fixes yet: R1, R2, R3, P1"
        git(run.repo, "tag", "v1.3.0")
        closed = Path(run.run("close")[1][0].removeprefix("CLOSED="))
        assert (closed / "1" / "plan.json").is_file()
        lines = run.run("show")[1]
        assert lines[:2] == ["RECORD=none", f"CLOSED={closed.as_posix()}"]
        assert "RUN=phase\tclosed" in lines
        assert git(run.repo, "for-each-ref", "refs/release-fixes") == ""

    def test_record_stays_while_a_fix_is_out(self, run: ReleaseRun) -> None:
        """Resolved findings do not archive a record whose worker may still commit."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.resolve()
        run.run("landed")
        assert run.run("close")[1][1] == "KEPT=fixes out: io"

    def test_record_stays_while_the_branch_needs_another_audit(self, run: ReleaseRun) -> None:
        """Resolving every finding does not archive a record whose branch holds content nobody audited."""
        run.resolve()
        commit(run.repo, {"other.txt": "late\n"})
        run.run("landed")
        assert run.run("close")[1][1].startswith("KEPT=another prepare has to audit the branch: ")
        run.pin()
        assert run.checks() == ["R1", "R2", "R3", "P1"]
        run.resolve()
        run.run("landed")
        assert run.run("close")[1][1].startswith("KEPT=no tag holds the fixes yet: ")

    def test_solved_vulnerability_guards_the_list_until_its_release(self, run: ReleaseRun) -> None:
        """A second prepare before the tag still knows what its public list must not point to."""
        run.save({"id": "R1", "private": True})
        run.resolve()
        run.run("landed")
        run.run("close")
        other = commit(run.repo, {"other.txt": "x\n"}, "tell about the hole")
        run.pin()
        run.resolve()
        commit(run.repo, {"other.txt": "y\n"}, "tell about the hole")
        run.run("landed")
        text = "\n".join(run.table("--public"))
        assert ("hole" in text, other[:12] in text, "- Not audited: 1 file" in text) == (False, False, True)

    def test_released_record_is_put_away_by_the_next_run(self, run: ReleaseRun) -> None:
        """The first run after the release starts with an empty list and goes on with the numbering."""
        run.resolve()
        run.run("landed")
        run.run("close")
        run.begin("audit")
        assert len(run.lines("FINDING=")) == 4
        git(run.repo, "tag", "v1.3.0")
        assert run.run("begin", "mode=prepare")[0] == 0
        assert run.lines("FINDING=") == []
        assert run.save(_row("new")) == ["R4"]

    def test_user_can_end_a_record_without_a_tag(self, run: ReleaseRun) -> None:
        """A project that releases without tags is not left with a record forever, but nothing open is lost."""
        run.resolve("R1", "R2", "R3")
        assert run.run("close", "--reason", "we never tag")[1][1] == "KEPT=findings unresolved: P1"
        run.pin()
        run.resolve()
        assert run.run("close", "--reason", "we never tag")[1][0].startswith("CLOSED=")
        assert run.lines("RUN=ended\t") == ["we never tag"]

    def test_new_findings_join_an_open_record(self, run: ReleaseRun) -> None:
        """A second audit adds its fixes to a new head while the first fix is still out."""
        run.plan(selected=["R1"], packages=[_IO])
        run.run("start")
        run.fix("io", "src/io.py")
        run.verify("io")
        commit(run.repo, {"more.txt": "release work\n"})
        run.pin()
        run.set = run.add()
        run.plan(selected=["P1"], packages=[_DOCS])
        assert run.run("start")[0] == 0
        run.fix("docs", "README.md")
        run.verify("docs")
        for slug in ("io", "docs"):
            run.land(slug)
        lines = run.run("landed")[1]
        assert lines[:2] == ["LANDED=io", "LANDED=docs"]
        assert not [line for line in lines if line.startswith("UNAUDITED=")]

    def test_reverted_fix_is_looked_at_again_in_the_next_run(self, run: ReleaseRun) -> None:
        """Taking back one file of an audited fix brings its finding back, also when everything was resolved."""
        tip = _start_and_verify(run)
        run.land("io")
        run.run("landed")
        run.resolve()
        assert run.run("close")[1][1].startswith("KEPT=no tag holds the fixes yet: ")
        git(run.repo, "revert", "--no-edit", git(run.repo, "rev-parse", "HEAD"))
        run.pin()
        assert run.checks() == ["R1", "R2", "R3", "P1"]
        assert (run.steps()["io"][0], run.trees()["io"]["tip"]) == ("done", tip)

    def test_reset_brings_the_finding_back(self, run: ReleaseRun) -> None:
        """A fix that was thrown away with a reset proves nothing about the branch as it is now."""
        _start_and_verify(run)
        end = run.end
        run.land("io")
        run.run("landed")
        run.resolve()
        run.run("close")
        git(run.repo, "reset", "--quiet", "--hard", end)
        run.pin()
        assert run.checks() == ["R1", "R2", "R3", "P1"]
        assert run.run("landed")[0] == 1

    @pytest.mark.parametrize("reset", [pytest.param(True, id="taken-back"), pytest.param(False, id="kept")])
    def test_verdict_on_unaudited_content_gets_a_second_look(self, run: ReleaseRun, reset: bool) -> None:
        """What was judged after the gate asked for another audit counts neither for that content nor for the older
        one."""
        end = run.end
        commit(run.repo, {"src/io.py": "by hand\n"})
        assert [line for line in run.run("landed")[1] if line.startswith("RERUN=")]
        run.resolve("R1")
        run.run("close")
        if reset:
            git(run.repo, "reset", "--quiet", "--hard", end)
        assert run.pin()[-1] == "CHECK=R1\t-\tgone"

    def test_verdict_after_the_branch_moved_gets_a_second_look(self, run: ReleaseRun) -> None:
        """A fix committed after a clean gate is not credited to the head the gate proved."""
        end = run.end
        run.run("landed")
        commit(run.repo, {"src/io.py": "by hand\n"})
        run.resolve("R1")
        git(run.repo, "reset", "--quiet", "--hard", end)
        assert run.pin()[-1] == "CHECK=R1\t-\tgone"

    def test_tag_on_the_audited_head_does_not_release_a_later_fix(self, run: ReleaseRun) -> None:
        """A release candidate tagged before the fix landed does not make the public list tell about it."""
        _start_and_verify(run)
        run.save({"id": "R1", "private": True})
        git(run.repo, "tag", "v1.3.0rc1")
        run.land("io")
        commit(run.repo, {"other.txt": "x\n"}, "telling title")
        run.run("landed")
        run.resolve("R1")
        text = "\n".join(run.table("--public"))
        assert ("telling title" in text, "fix of R1" in text) == (False, True)

    def test_public_list_names_no_fix_of_a_vulnerability(self, run: ReleaseRun) -> None:
        """A finding can turn out to be a vulnerability after its fix got a telling name."""
        _start_and_verify(run)
        run.save({"id": "R1", "private": True})
        run.land("io")
        run.run("landed")
        lines = [line for line in run.table("--public") if line.startswith("- Landed after the audit: ")]
        assert lines == ["- Landed after the audit: fix of R1"]

    def test_file_taken_back_in_review_leaves_the_fix_finished(self, run: ReleaseRun, github: GitHub) -> None:
        """The audit answers for a fix of which the review undid a part, and its finding stays resolved."""
        _publish_release_branch(run)
        _start_and_verify(run, route="one-pr", target="release")
        merge = _merge_on_github(run, github, "release", "no-ff")
        git(run.repo, "checkout", "--quiet", "--detach", merge)
        git(run.repo, "rm", "--quiet", "tests/test_io.py")
        git(run.repo, "commit", "--quiet", "--amend", "-m", "merged without the test")
        merge = git(run.repo, "rev-parse", "HEAD")
        github.pulls[_PR_URL]["mergeCommit"] = {"oid": merge}
        git(run.repo, "checkout", "--quiet", "release")
        assert run.steps("prepare")["io"][0] == "ask"
        git(run.repo, "merge", "--quiet", "--no-edit", merge)
        run.take_over()
        assert run.pin()[0].startswith("HANDED=io\t")
        run.save({"id": "R1", "state": "resolved", "reason": "gone"})
        assert not [line for line in run.run("landed")[1] if line.startswith("NOT_LANDED=")]
        run.run("close")
        assert run.pin() == []

    def test_unreadable_pull_request_holds_back_no_other_fix(self, run: ReleaseRun, github: GitHub) -> None:
        """Before an audit one package that cannot be judged does not cost the others their landing."""
        run.plan(route="focused-prs")
        run.run("start")
        for slug, path in (("io", "src/io.py"), ("docs", "README.md")):
            run.fix(slug, path)
            run.verify(slug)
        (run.set / "prs.tsv").write_text(f"io\t{_PR_URL}\ndocs\t{_PR_URL}8\n", encoding="utf-8")
        git(run.repo, "cherry-pick", f"{run.fork}..{run.trees()['io']['tip']}")
        assert run.pin()[0] == "LANDED=io"
        assert run.states() == {"io": "landed", "docs": "unknown"}

    def test_audited_fix_stays_landed_when_history_and_file_move_on(self, run: ReleaseRun) -> None:
        """Squashing the release branch and changing the file again does not open a settled fix."""
        _start_and_verify(run)
        run.land("io")
        run.run("landed")
        run.pin()
        git(run.repo, "reset", "--quiet", "--soft", run.fork)
        git(run.repo, "commit", "--quiet", "-m", "squashed release")
        commit(run.repo, {"src/io.py": "a later audited change\n"})
        run.pin()
        assert run.states() == {"io": "landed"}
        assert not [line for line in run.run("landed")[1] if line.startswith("NOT_LANDED=")]

    def test_landing_before_an_earlier_audit_is_forgotten(self, run: ReleaseRun) -> None:
        """A landing report never describes another run."""
        _start_and_verify(run)
        run.land("io", "prepare")
        run.pin()
        assert run.lines("BEFORE_AUDIT\tLANDED=") == ["io"]
        run.pin_again()
        assert run.lines("BEFORE_AUDIT\tLANDED=") == ["io"]
        commit(run.repo, {"more.txt": "later\n"})
        run.pin()
        assert run.lines("BEFORE_AUDIT\t") == []

    def test_rewritten_release_branch_is_refused(self, run: ReleaseRun) -> None:
        """Once the audited head is no longer on the branch, no landing verdict is given after an audit."""
        _start_and_verify(run)
        git(run.repo, "reset", "--quiet", "--hard", run.fork)
        reason = "the audited release head is no longer on the release branch"
        assert run.run("landed") == (1, [f"! BLOCKED — {reason}"])
        saved = (run.record / "landing.txt").read_text(encoding="utf-8").splitlines()
        assert [line.split("=")[0] for line in saved] == ["UNPROVEN", "RERUN"]
        assert f"- Landing not proved: {reason}" in run.table("--public")
        assert run.run("begin", "mode=prepare")[0] == 0
        run.pin()

    def test_directory_without_plan_is_reused(self, run: ReleaseRun) -> None:
        """An audit interrupted before it wrote a plan leaves no gap behind."""
        assert run.add() == run.set
        run.plan(selected=["R1"], packages=[_IO])
        assert run.add() != run.set


class TestTargets:
    """Listing the branches a fix pull request could go to."""

    @pytest.fixture(autouse=True)
    def _repository(self, run: ReleaseRun, github: GitHub) -> None:
        """Let GitHub name the repository that the ``upstream`` remote of the checkout points at."""
        github.repository = {
            "nameWithOwner": "Acme/Demo",
            "defaultBranchRef": {"name": "main"},
            "url": "https://github.com/Acme/Demo",
        }

    @staticmethod
    def _targets(run: ReleaseRun, branch: str) -> list[list[str]]:
        """Return the printed candidates of the current commit, one list of columns per line."""
        git(run.repo, "fetch", "--quiet", "upstream")
        end = git(run.repo, "rev-parse", "HEAD")
        code = rfp.main(["targets", "--end", end, "--branch", branch, "--repo-root", str(run.repo)])
        lines = run.capsys.readouterr().out.splitlines()
        assert (code, lines[:2]) == (0, ["REPO=Acme/Demo", "REMOTE=upstream"])
        return [line.removeprefix("TARGET=").split("\t") for line in lines[2:]]

    def test_default_branch_release_has_one_target(self, run: ReleaseRun) -> None:
        """A release prepared on the default branch leaves nothing to choose."""
        git(run.repo, "checkout", "--quiet", "main")
        assert self._targets(run, "main") == [["main", run.fork, "0", "default"]]

    def test_tagged_maintenance_branch_is_offered(self, run: ReleaseRun) -> None:
        """A maintenance branch with a tag of its own stays a choice beside the default branch."""
        git(run.repo, "tag", "v1.2.1")
        git(run.repo, "push", "--quiet", "upstream", "release")
        assert self._targets(run, "release") == [
            ["main", run.fork, "1", "default"],
            ["release", run.end, "0", "release"],
        ]

    def test_development_branch_is_offered(self, run: ReleaseRun) -> None:
        """A release cut from a development branch lists it; a branch as close as the default one is only named."""
        git(run.repo, "push", "--quiet", "upstream", f"{run.fork}:refs/heads/topic")
        git(run.repo, "push", "--quiet", "upstream", f"{run.end}:refs/heads/develop")
        commit(run.repo, {"notes.txt": "more preparation\n"})
        assert self._targets(run, "release") == [
            ["main", run.fork, "2", "default"],
            ["develop", run.end, "1", "closer"],
            ["MORE=topic"],
        ]

    def test_unrelated_default_branch_is_not_offered(self, run: ReleaseRun, github: GitHub) -> None:
        """A branch without common history cannot take a fix, so it is no choice."""
        git(run.repo, "checkout", "--quiet", "--orphan", "pages")
        git(run.repo, "commit", "--quiet", "-m", "site")
        git(run.repo, "push", "--quiet", "upstream", "pages")
        git(run.repo, "checkout", "--quiet", "release")
        github.repository["defaultBranchRef"] = {"name": "pages"}
        assert [row[0] for row in self._targets(run, "release")] == ["main"]

    @pytest.mark.parametrize(
        "url",
        [
            "https://github.com/acme/demo.git",
            "git@github-work:acme/demo.git",
            "ssh://git@github.com:22/acme/demo",
        ],
    )
    def test_remote_is_found_by_push_address(self, run: ReleaseRun, url: str) -> None:
        """Every address form leads to the remote that pushes to the repository, wherever it fetches from."""
        fork = run.repo.parent / "someone" / "fork.git"
        git(run.repo, "clone", "--quiet", "--bare", ".", str(fork))
        git(run.repo, "remote", "add", "a-fork", "https://github.com/acme/demo.git")
        git(run.repo, "remote", "set-url", "--push", "a-fork", "https://github.com/someone/demo.git")
        git(run.repo, "remote", "set-url", "upstream", str(fork))
        git(run.repo, "remote", "set-url", "--push", "upstream", url)
        code, lines = run.run("targets", "--end", run.end)
        assert (code, lines[1]) == (0, "REMOTE=upstream")

    def test_enterprise_host_stays_in_the_repository_name(self, run: ReleaseRun, github: GitHub) -> None:
        """A repository on another host is addressed there, not on the default one."""
        github.repository["url"] = "https://git.example.com/Acme/Demo"
        assert run.run("targets", "--end", run.end)[1][0] == "REPO=git.example.com/Acme/Demo"

    def test_branch_the_others_were_cut_from_comes_first(self, run: ReleaseRun) -> None:
        """Newer topic branches do not hide the development branch both they and the release come from."""
        git(run.repo, "push", "--quiet", "upstream", f"{run.end}:refs/heads/develop")
        git(run.repo, "checkout", "--quiet", "--detach")
        for number in range(4):
            commit(run.repo, {"develop.txt": f"{number}\n"}, "development")
            git(run.repo, "push", "--quiet", "upstream", "HEAD:refs/heads/develop")
            shared = git(run.repo, "rev-parse", "HEAD")
            commit(run.repo, {f"topic-{number}.txt": "x\n"}, "topic")
            git(run.repo, "push", "--quiet", "upstream", f"HEAD:refs/heads/topic-{number}")
            git(run.repo, "checkout", "--quiet", "--detach", shared)
        git(run.repo, "checkout", "--quiet", "release")
        *rows, more = self._targets(run, "release")
        assert [row[0] for row in rows][:2] == ["main", "develop"]
        assert len(more[0].removeprefix("MORE=").split(", ")) == 3

    def test_remote_on_the_right_host_is_preferred(self, run: ReleaseRun) -> None:
        """A mirror with the same repository name never receives the fixes."""
        git(run.repo, "remote", "add", "backup", "https://git.mirror.invalid/acme/demo.git")
        git(run.repo, "remote", "set-url", "--push", "upstream", "https://github.com/acme/demo.git")
        assert run.run("targets", "--end", run.end)[1][1] == "REMOTE=upstream"
        git(run.repo, "remote", "set-url", "--push", "upstream", "git@work:acme/demo.git")
        assert run.run("targets", "--end", run.end)[1][1] == "REMOTE=upstream"
        git(run.repo, "remote", "set-url", "--push", "backup", "git@mirror:acme/demo.git")
        code, lines = run.run("targets", "--end", run.end)
        assert (code, "several remotes could be" in lines[0]) == (1, True)

    def test_remote_that_also_pushes_elsewhere_is_not_offered(self, run: ReleaseRun) -> None:
        """One push goes to every address of a remote, so a second repository rules it out."""
        git(run.repo, "remote", "set-url", "--push", "upstream", "https://github.com/acme/demo.git")
        git(run.repo, "remote", "set-url", "--push", "--add", "upstream", "https://git.mirror.invalid/acme/demo.git")
        assert run.run("targets", "--end", run.end) == (1, ["! BLOCKED — no Git remote pushes to Acme/Demo"])

    def test_branches_that_do_not_fit_are_counted(self, run: ReleaseRun) -> None:
        """Equally close branches beyond the listed names are never left out without a word."""
        git(run.repo, "branch", "develop", run.end)
        for number in range(17):
            git(run.repo, "branch", f"topic-{number}", run.end)
        git(run.repo, "push", "--quiet", "upstream", "--all")
        git(run.repo, "fetch", "--quiet", "upstream")
        code, lines = run.run("targets", "--end", run.end)
        assert (code, lines[-1].endswith(", and 4 more")) == (0, True)

    def test_cut_comparison_is_said(self, run: ReleaseRun, monkeypatch: pytest.MonkeyPatch) -> None:
        """A list of branches that was not compared completely never passes for a complete one."""
        monkeypatch.setattr(rfp, "_BRANCH_SCAN", 1)
        assert self._targets(run, "release")[-1] == ["MORE=older branches, not compared"]

    @pytest.mark.parametrize(
        ("host", "code"),
        [pytest.param("git.other.invalid", 1, id="other-server"), pytest.param("github.com-work", 0, id="alias")],
    )
    def test_ssh_address_of_another_server_is_not_offered(self, run: ReleaseRun, host: str, code: int) -> None:
        """An approved push never goes to a server the pull request does not belong to."""
        git(run.repo, "remote", "set-url", "--push", "upstream", f"git@{host}:acme/demo.git")
        assert run.run("targets", "--end", run.end)[0] == code

    def test_unknown_repository_offers_nothing(self, run: ReleaseRun, github: GitHub) -> None:
        """Without a remote of the GitHub repository there is no pull-request route."""
        github.repository["nameWithOwner"] = "acme/elsewhere"
        assert run.run("targets", "--end", run.end) == (1, ["! BLOCKED — no Git remote pushes to acme/elsewhere"])
