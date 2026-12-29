"""Running whole notebooks through the helper against a fake Colab."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

import colab_run
import pytest
from _colab import job as colab_job
from _colab import limits as colab_limits
from _colab import notebooks
from _colab import records as colab_records
from _colab.constants import NOTEBOOK_POLL_S
from _colab_fakes import Harness, Outcome, break_fetch_cell, fail_local_file, git, rewrite_notebooks

NOTEBOOK = "docs/demo.ipynb"
COPY = f"colab-executed/{NOTEBOOK}"


def _notebook(language: str = "python") -> str:
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"kernelspec": {"name": "python3", "language": language}},
            "cells": [{"cell_type": "code", "source": "print(1)", "metadata": {}, "outputs": []}],
        }
    )


def _commit(harness: Harness, path: str = NOTEBOOK, text: str | None = None) -> None:
    target = harness.repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text if text is not None else _notebook(), encoding="utf-8", newline="\n")
    git(harness.repo, "add", path)
    git(harness.repo, "commit", "-q", "-m", path)


def _approved(harness: Harness, *flags: str) -> str:
    """Request a notebook run, answer it and return the question."""
    outcome = harness.call("request", "--run", "demo", "--hw", "T4", "--notebook", NOTEBOOK, *flags)
    assert outcome.code == 0, outcome.text
    question = harness.newest_question()
    harness.answer(question)
    return question


def _spec(harness: Harness) -> dict:
    """Return the newest job spec the helper uploaded."""
    found = [data for path, data in harness.fake.remote.items() if "/jobs/" in path and path.endswith(".json")]
    specs = [json.loads(data) for data in found]
    return [spec for spec in specs if "command" in spec][-1]


class TestRequest:
    """What the user is asked before a notebook runs."""

    def test_question_names_notebook_and_its_time_bound(self, harness: Harness) -> None:
        """The user reads which notebook runs and for how long it may."""
        _commit(harness)

        question = _approved(harness, "--max-runtime-minutes", "90")

        assert f"Notebook (runs until done): {NOTEBOOK}" in question
        assert "90 runtime min" in question

    @pytest.mark.parametrize(
        ("path", "text", "error"),
        [
            pytest.param("docs/other.ipynb", None, "REFUSED=notebook", id="not-committed"),
            pytest.param("train.py", None, "ERROR=notebook", id="not-a-notebook"),
            pytest.param("../x.ipynb", None, "ERROR=notebook", id="outside"),
            pytest.param("docs/r.ipynb", _notebook("R"), "REFUSED=notebook", id="other-language"),
            pytest.param("docs/bad.ipynb", "{", "REFUSED=notebook", id="damaged"),
            pytest.param("docs/bom.ipynb", "\ufeff" + _notebook(), "REFUSED=notebook", id="byte-order-mark"),
        ],
    )
    def test_notebook_that_cannot_run_is_refused_before_the_question(
        self, harness: Harness, path: str, text: str | None, error: str
    ) -> None:
        """Nothing is billed to learn that a notebook is missing or is not one."""
        if text is not None:
            _commit(harness, path, text)

        outcome = harness.call("request", "--run", "demo", "--hw", "T4", "--notebook", path)

        assert error in outcome.lines
        assert not list((harness.repo / ".temp" / "colab" / "demo").glob("question-*.txt"))

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            pytest.param(".x/a.ipynb", "_x/a.ipynb", id="same-copy"),
            pytest.param("a.ipynb", "colab-executed/a.ipynb", id="copy-over-input"),
            pytest.param("docs/A.ipynb", ".docs/../docs/a.ipynb", id="outside-form"),
        ],
    )
    def test_notebooks_that_would_overwrite_each_other_are_refused(
        self, harness: Harness, first: str, second: str
    ) -> None:
        """No result replaces another, and no notebook runs from another one's copy."""
        for path in (first, second):
            if ".." not in path:
                _commit(harness, path)

        outcome = harness.call("request", "--run", "demo", "--hw", "T4", "--notebook", first, "--notebook", second)

        assert outcome.code != 0
        assert not list((harness.repo / ".temp" / "colab" / "demo").glob("question-*.txt"))

    def test_notebook_too_large_to_return_is_refused(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Outputs can be left out of a copy, sources cannot."""
        monkeypatch.setattr(notebooks, "NOTEBOOK_CAP", 3000)
        cell = {"cell_type": "code", "metadata": {}, "outputs": [], "source": "x" * 5000}
        big = json.loads(_notebook())
        _commit(harness, "docs/sources.ipynb", json.dumps({**big, "cells": [cell]}))
        shown = {**cell, "source": "1", "outputs": [{"output_type": "stream", "name": "stdout", "text": "x" * 5000}]}
        _commit(harness, "docs/outputs.ipynb", json.dumps({**big, "cells": [shown]}))
        flags = ("request", "--run", "demo", "--hw", "T4", "--notebook")

        assert "REFUSED=notebook" in harness.call(*flags, "docs/sources.ipynb").lines
        assert harness.call(*flags, "docs/outputs.ipynb").code == 0

    def test_chosen_commit_is_the_one_that_runs(self, harness: Harness) -> None:
        """The upload is the commit the question names, also when the branch has moved on."""
        _commit(harness)
        old = git(harness.repo, "rev-parse", "HEAD").strip()
        _commit(harness, text=_notebook().replace("print(1)", "print(2)"))

        question = _approved(harness, "--commit", "HEAD~1")
        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert f"Snapshot: commit {old[:12]} only." in question
        assert outcome.value("COMMIT") == old

    def test_standalone_sync_sends_the_chosen_commit(self, harness: Harness) -> None:
        """No route uploads another commit than the question names."""
        _commit(harness)
        old = git(harness.repo, "rev-parse", "HEAD").strip()
        _commit(harness, text=_notebook().replace("print(1)", "print(2)"))
        _approved(harness, "--commit", "HEAD~1")
        harness.call("up")

        other = harness.call("sync", "--commit", "HEAD")
        chosen = harness.call("sync")

        assert "DIFFERS=snapshot" in other.lines
        assert chosen.value("COMMIT") == old

    def test_chosen_commit_holds_the_notebook_that_runs(self, harness: Harness) -> None:
        """The deployed bytes are those of that commit."""
        _commit(harness)
        _commit(harness, text=_notebook().replace("print(1)", "print(2)"))
        _approved(harness, "--commit", "HEAD~1")
        harness.call("batch", "--notebook", NOTEBOOK)

        assert b"print(1)" in harness.fake.remote[f"{_spec(harness)['workdir']}/{NOTEBOOK}"]


class TestBatch:
    """One approved call runs the notebooks and brings their executed copies back."""

    def test_runs_the_runner_within_the_runtime_minutes_and_fetches_the_copy(self, harness: Harness) -> None:
        """The job is not held to the eight minutes of a command, and nobody has to name the output."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "90")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}"}
        harness.fake.job_stdout = f"NOTEBOOK_RESULT={NOTEBOOK} status=ok cells=1/1\nnoise\n".encode()

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert outcome.code == 0, outcome.text
        spec = _spec(harness)
        assert spec["kind"] == "notebook"
        assert spec["command"] == f"python /content/airig/colab_vm_runner.py notebook {NOTEBOOK}"
        # Time stays for the copy and the listed files when the notebook runs up to its limit.
        assert 480 < spec["timeout_s"] <= 90 * 60 - 180
        assert f"NOTEBOOK_RESULT={NOTEBOOK} status=ok cells=1/1" in outcome.lines
        assert "was limited to" not in outcome.text
        fetched = Path(outcome.value("FETCHED").split(" ")[0])
        assert fetched.as_posix().endswith(f"colab-executed/{NOTEBOOK}")
        assert outcome.lines[-1] == "RELEASE=verified"

    def test_copy_that_cannot_be_served_is_named_and_the_run_ends(self, harness: Harness) -> None:
        """A finished job is delivered and released; it does not bill on for a copy that never comes."""
        _commit(harness)
        _approved(harness)
        copy = f"colab-executed/{NOTEBOOK}"
        harness.fake.job_files = {copy: b"{}"}
        harness.fake.absent = {copy}

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert f"MISSING={copy}" in outcome.lines
        assert outcome.lines[-1] == "RELEASE=verified"

    def test_runtime_limit_keeps_what_the_running_notebook_has(self, harness: Harness) -> None:
        """A notebook cut off by the approved minutes still comes back as far as it got."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "20")
        harness.fake.job_mode = "pending"
        harness.call("batch", "--notebook", NOTEBOOK)
        spec = harness.fake.pending_specs[0]
        progress = str(PurePosixPath(spec["result_path"]).parent / "progress.json")
        harness.fake.remote[progress] = json.dumps({"saved": [f"colab-executed/{NOTEBOOK}", "../x"]}).encode()
        harness.fake.remote[f"{spec['workdir']}/colab-executed/{NOTEBOOK}"] = b'{"cells": []}'
        harness.clock.now += 30 * 60

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=limit" in outcome.lines
        assert len(outcome.values("FETCHED")) == 1
        copy = Path(outcome.value("FETCHED"))
        assert copy.read_bytes() == b'{"cells": []}'
        assert not harness.fake.assignments

    def test_notebook_deleted_after_approval_starts_no_job(self, harness: Harness) -> None:
        """The upload is checked again, and the runtime is released at once."""
        _commit(harness)
        _approved(harness)
        git(harness.repo, "rm", "-q", NOTEBOOK)
        git(harness.repo, "commit", "-q", "-m", "gone")

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "REFUSED=notebook" in outcome.lines
        assert harness.job_cells() == 0
        assert not harness.fake.assignments

    def test_notebook_not_in_the_question_is_refused(self, harness: Harness) -> None:
        """The approval covers the named notebooks and no other."""
        _commit(harness)
        _commit(harness, "docs/more.ipynb")
        _approved(harness)

        outcome = harness.call("batch", "--notebook", "docs/more.ipynb")

        assert "APPROVAL=scope-differs" in outcome.lines
        assert harness.job_cells() == 0

    def test_long_notebook_is_waited_for_and_says_where_it_is(self, harness: Harness) -> None:
        """A call looks again and again while it has time, then says which cell runs; a later call delivers."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "90")
        harness.fake.job_mode = "pending"
        first = harness.call("batch", "--notebook", NOTEBOOK)
        spec = harness.fake.pending_specs[0]
        progress = str(Path(spec["result_path"]).parent / "progress.json").replace("\\", "/")
        copy = f"colab-executed/{NOTEBOOK}"
        record = {"notebook": NOTEBOOK, "cell": 7, "cells": 18, "saved": [copy]}
        harness.fake.remote[progress] = json.dumps(record).encode()
        harness.fake.remote[f"{spec['workdir']}/{copy}"] = b'{"cells": [6]}'
        looked = len(harness.clock.sleeps)

        again = harness.call("batch", "--notebook", NOTEBOOK)

        assert first.value("NEXT") == again.value("NEXT") == "retry"
        assert harness.clock.sleeps[looked:].count(NOTEBOOK_POLL_S) >= 5
        assert again.value("PROGRESS") == f"{NOTEBOOK} cell 7/18"
        assert harness.job_cells() == 1
        # What ran so far is on this computer already, should Colab take the runtime away.
        kept = list((harness.repo / ".temp" / "colab" / "demo" / "logs").rglob("*.ipynb"))
        assert [path.read_bytes() for path in kept] == [b'{"cells": [6]}']

        harness.fake.finish_pending()
        done = harness.call("batch", "--notebook", NOTEBOOK)

        assert done.code == 0, done.text


def _retried(harness: Harness, args: tuple[str, ...], limit: int = 30) -> list[Outcome]:
    """Repeat a call as long as it asks for that, one after another."""
    calls = [harness.call(*args)]
    while calls[-1].value("NEXT") == "retry" and len(calls) < limit:
        calls.append(harness.call(*args))
    return calls


class TestLongRun:
    """What a notebook of many hours meets: outages, slow lines, a dead runner, a spent approval."""

    def _started(self, harness: Harness, *flags: str, minutes: str = "300") -> dict:
        """Start an approved notebook that keeps running and return its job spec."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", minutes)
        harness.fake.job_mode = "pending"
        assert harness.call("batch", "--notebook", NOTEBOOK, *flags).value("NEXT") == "retry"
        return harness.fake.pending_specs[0]

    def _saves(self, harness: Harness, spec: dict, body: bytes = b"{}") -> None:
        """Let the running notebook have saved its copy."""
        copy = f"colab-executed/{NOTEBOOK}"
        record = {"notebook": NOTEBOOK, "cell": 2, "cells": 9, "saved": [copy]}
        harness.fake.remote[f"{PurePosixPath(spec['result_path']).parent}/progress.json"] = json.dumps(record).encode()
        harness.fake.remote[f"{spec['workdir']}/{copy}"] = body

    @pytest.mark.parametrize("finished", [pytest.param(False, id="running"), pytest.param(True, id="finished")])
    def test_outage_never_stops_the_notebook(self, harness: Harness, finished: bool) -> None:
        """A runtime that does not answer for a while is asked again later, and then delivers."""
        spec = self._started(harness)
        self._saves(harness, spec)
        if finished:
            harness.fake.finish_pending()
        harness.fake.job_files = {COPY: b"{}"}
        harness.fake.failing_downloads = {"demo.ipynb" if finished else "result.json"}

        away = harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.failing_downloads = set()
        harness.fake.finish_pending()
        back = harness.call("batch", "--notebook", NOTEBOOK)

        assert (away.code, away.value("NEXT")) == (3, "retry"), away.text
        assert back.code == 0, back.text
        assert back.values("FETCHED")
        assert harness.job_cells() == 1

    def _ended_at_its_limit(self, harness: Harness, *flags: str) -> None:
        """Let a notebook run up to its limit while nobody looks; only the kept-back minutes are left."""
        spec = self._started(harness, *flags, minutes="120")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}", "best.pt": b"weights"}
        harness.fake.finish_pending()
        harness.clock.now = json.loads(harness.state_path.read_text())["colab"]["outstanding"]["deadline"] + 5
        assert 120 * 60 - 600 - 60 < spec["timeout_s"] <= 120 * 60 - 600

    @pytest.mark.parametrize("name", ["result.json", "run1.out", "manifest.json", "demo.ipynb"])
    @pytest.mark.parametrize("times", [pytest.param(1, id="once"), pytest.param(9, id="longer")])
    def test_fault_in_the_kept_back_minutes_loses_nothing(self, harness: Harness, name: str, times: int) -> None:
        """The minutes kept for the download are there to be used when the first try fails."""
        flags = ("--fetch", "best.pt")
        self._ended_at_its_limit(harness, *flags)
        harness.fake.flaky_downloads = {name: times}

        calls = _retried(harness, ("batch", "--notebook", NOTEBOOK, *flags), 6)

        assert calls[-1].code == 0, calls[-1].text
        assert harness.fake.flaky_downloads[name] < times
        named = [Path(line.split(" ")[0]) for call in calls for line in call.values("FETCHED")]
        arrived = {path.name: path.read_bytes() for path in named}
        assert arrived == {"demo.ipynb": b"{}", "best.pt": b"weights"}

    def test_unit_limit_never_costs_a_finished_copy(self, harness: Harness) -> None:
        """A download that takes the whole call leaves no time to read the balance, which is no failure."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "120", "--max-units", "50")
        harness.fake.job_mode = "pending"
        harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}"}
        harness.fake.finish_pending()
        harness.fake.slow_downloads = {"demo.ipynb": 10_000}

        slow = harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.slow_downloads = {}
        done = harness.call("batch", "--notebook", NOTEBOOK)

        assert slow.value("NEXT") == "retry", slow.text
        assert done.code == 0, done.text
        assert done.values("FETCHED")

    def test_unit_limit_binds_while_a_copy_never_arrives(self, harness: Harness) -> None:
        """Reading the balance comes before the download that could take all the time."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "600", "--max-units", "5")
        harness.fake.job_mode = "pending"
        harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}"}
        harness.fake.finish_pending()
        harness.fake.slow_downloads = {"demo.ipynb": 10_000}
        harness.fake.balance = "1.00"

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=limit" in outcome.lines
        assert not harness.fake.assignments

    def test_outage_past_the_approved_time_still_ends_the_run(self, harness: Harness) -> None:
        """Waiting for a runtime that does not answer never outlasts what the user approved."""
        self._started(harness, minutes="20")
        harness.fake.failing_downloads = {"result.json"}
        harness.clock.now += 20 * 60

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=limit" in outcome.lines
        assert not harness.fake.assignments

    def test_outage_while_fetching_keeps_the_listed_files(self, harness: Harness) -> None:
        """Weights stay on the runtime until they arrived."""
        spec = self._started(harness, "--fetch", "best.pt")
        harness.fake.finish_pending()
        harness.fake.remote[f"{spec['workdir']}/best.pt"] = b"weights"
        harness.fake.failing_downloads = {"best.pt"}
        flags = ("batch", "--notebook", NOTEBOOK, "--fetch", "best.pt")

        away = harness.call(*flags)
        harness.fake.failing_downloads = set()
        back = harness.call(*flags)

        assert away.value("NEXT") == "retry"
        assert Path(back.value("FETCHED")).read_bytes() == b"weights"
        assert harness.job_cells() == 1

    def test_large_copies_arrive_over_several_calls(self, harness: Harness) -> None:
        """Each call keeps what the one before it brought, so a slow line only takes more calls."""
        names = [f"docs/{number}.ipynb" for number in range(3)]
        for name in names:
            _commit(harness, name)
        flags = [part for name in names for part in ("--notebook", name)]
        assert harness.call("request", "--run", "demo", "--hw", "T4", *flags).code == 0
        harness.answer(harness.newest_question())
        harness.fake.job_files = {f"colab-executed/{name}": b"{}" for name in names}
        harness.fake.slow_downloads = {f"{number}.ipynb": 250 for number in range(3)}

        calls = [harness.call("batch", *flags)]
        while calls[-1].value("NEXT") == "retry" and len(calls) < 6:
            calls.append(harness.call("batch", *flags))

        assert calls[-1].code == 0, calls[-1].text
        assert len(calls) > 1
        assert len(calls[-1].values("FETCHED")) == 3
        parts = [remote for remote, _size in harness.fake.transfers if "/outgoing/" in remote and "-0" in remote]
        assert len(parts) == 3

    def test_each_call_names_the_copies_it_brought(self, harness: Harness) -> None:
        """The skills give up after five calls without a new file, so a call that brought one has to say so."""
        names = [f"docs/{number}.ipynb" for number in range(3)]
        for name in names:
            _commit(harness, name)
        flags = [part for name in names for part in ("--notebook", name)]
        assert harness.call("request", "--run", "demo", "--hw", "T4", *flags).code == 0
        harness.answer(harness.newest_question())
        harness.fake.job_files = {f"colab-executed/{name}": b"{}" for name in names}
        harness.fake.slow_downloads = {f"{number}.ipynb": 400 for number in range(3)}

        calls = _retried(harness, ("batch", *flags))

        named = [call.values("FETCHED") for call in calls]
        assert calls[-1].code == 0, calls[-1].text
        assert [len(lines) for lines in named if lines] == [1, 2, 3]
        assert all(len(lines) == len(set(lines)) for lines in named)

    def test_copies_that_never_arrive_end_with_the_approval(self, harness: Harness) -> None:
        """A finished run whose copy is too slow to download does not bill on past the approved minutes."""
        self._started(harness, "--fetch", "best.pt", minutes="60")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}"}
        harness.fake.finish_pending()
        harness.fake.slow_downloads = {"demo.ipynb": 10_000}
        flags = ("batch", "--notebook", NOTEBOOK, "--fetch", "best.pt")

        calls = [harness.call(*flags)]
        while calls[-1].value("NEXT") == "retry" and len(calls) < 30:
            calls.append(harness.call(*flags))

        assert "COLAB_FAIL=limit" in calls[-1].lines
        assert "fetch:best.pt" in calls[-1].values("UNSAVED")
        assert not harness.fake.assignments

    def test_copy_slower_than_one_call_arrives_in_parts(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A finished notebook over a slow line gets further with every call, and the listed files follow it."""
        monkeypatch.setattr(colab_job, "FETCH_PART", 1000)
        flags = ("--fetch", "best.pt")
        self._started(harness, *flags, minutes="120")
        copy = bytes(number % 251 for number in range(3500))
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": copy, "best.pt": b"weights"}
        harness.fake.finish_pending()
        harness.fake.slow_downloads = {"demo.ipynb": 600, "0-0": 5, "0-1": 250, "0-2": 250, "0-3": 250}

        calls = [harness.call("batch", "--notebook", NOTEBOOK, *flags)]
        while calls[-1].value("NEXT") == "retry" and len(calls) < 8:
            calls.append(harness.call("batch", "--notebook", NOTEBOOK, *flags))

        assert calls[-1].code == 0, calls[-1].text
        assert next(harness.repo.rglob("colab-executed/docs/demo.ipynb")).read_bytes() == copy
        assert next(harness.repo.rglob("best.pt")).read_bytes() == b"weights"
        assert not list(harness.repo.rglob("*.part"))

    def test_unread_result_never_counts_as_missing(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Past its own limit a notebook without a result is given up, but only when somebody could look for one."""
        self._started(harness, minutes="120")
        harness.clock.now = harness.block()["outstanding"]["deadline"] + 5
        fail_local_file(monkeypatch, "result.json")

        held = harness.call("batch", "--notebook", NOTEBOOK)

        assert held.value("NEXT") == "retry", held.text
        assert harness.fake.assignments

    @pytest.mark.parametrize(
        ("name", "finished", "late"),
        [
            pytest.param("result.json", False, False, id="running-result"),
            pytest.param("progress.json", False, False, id="running-progress"),
            pytest.param("demo.ipynb", False, False, id="running-copy"),
            pytest.param("result.json", True, False, id="finished-result"),
            pytest.param("run1.out", True, False, id="finished-log"),
            pytest.param("progress.json", True, False, id="finished-progress"),
            pytest.param("manifest.json", True, False, id="finished-manifest"),
            pytest.param("0-0", True, False, id="finished-copy"),
            pytest.param("result.json", True, True, id="past-deadline-result"),
            pytest.param("run1.out", True, True, id="past-deadline-log"),
            pytest.param("progress.json", True, True, id="past-deadline-progress"),
            pytest.param("manifest.json", True, True, id="past-deadline-manifest"),
            pytest.param("0-0", True, True, id="past-deadline-copy"),
        ],
    )
    def test_full_disk_keeps_the_runtime(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str, finished: bool, late: bool
    ) -> None:
        """Making room here is enough to get everything, wherever the full disk was met."""
        flags = ("--fetch", "best.pt")
        self._started(harness, *flags, minutes="120")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}", "best.pt": b"weights"}
        if finished:
            harness.fake.finish_pending()
        if late:
            harness.clock.now = harness.block()["outstanding"]["deadline"] + 5

        with monkeypatch.context() as patch:
            fail_local_file(patch, name)
            held = harness.call("batch", "--notebook", NOTEBOOK, *flags)
        harness.fake.finish_pending()
        done = harness.call("batch", "--notebook", NOTEBOOK, *flags)

        assert held.value("NEXT") == "retry", held.text
        assert held.value("RELEASE") is None
        assert done.code == 0, done.text
        assert next(harness.repo.rglob("best.pt")).read_bytes() == b"weights"
        assert harness.job_cells() == 1

    def test_full_disk_that_stays_ends_with_the_approval(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Waiting for room here never bills past what the user approved."""
        self._started(harness, minutes="20")
        harness.fake.finish_pending()
        fail_local_file(monkeypatch, "result.json")
        harness.clock.now += 20 * 60

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=limit" in outcome.lines
        assert not harness.fake.assignments

    @pytest.mark.parametrize("name", ["result.json", "demo.ipynb", "best.pt"])
    def test_lapsed_sign_in_keeps_the_runtime(self, harness: Harness, name: str) -> None:
        """Hours of training are not thrown away for a sign-in the user renews in a minute."""
        flags = ("--fetch", "best.pt")
        self._started(harness, *flags, minutes="120")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}", "best.pt": b"weights"}
        harness.fake.finish_pending()
        harness.fake.refused_downloads = {name}

        held = harness.call("batch", "--notebook", NOTEBOOK, *flags)
        harness.fake.refused_downloads = set()
        done = harness.call("batch", "--notebook", NOTEBOOK, *flags)

        assert (held.code, held.value("NEXT")) == (3, "retry"), held.text
        assert "sign in" in held.text
        assert done.code == 0, done.text
        assert next(harness.repo.rglob("best.pt")).read_bytes() == b"weights"

    def test_unit_limit_ends_the_run_also_on_a_full_disk(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cap the user approved holds, whatever else fails on the way."""
        _commit(harness)
        _approved(harness, "--max-runtime-minutes", "120", "--max-units", "5")
        harness.fake.job_mode = "pending"
        harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.balance = "1.00"

        def full(*_args: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(colab_limits, "_write_request", full)

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=limit" in outcome.lines
        assert "unit limit of 5 reached" in outcome.text
        assert not harness.fake.assignments

    def _cut_once(self, harness: Harness, takes: float) -> None:
        """Let a notebook finish and its copy be cut in the first call that downloads it."""
        self._started(harness, minutes="120")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"copy"}
        harness.fake.finish_pending()
        harness.fake.slow_downloads = {"demo.ipynb": 10_000}
        assert harness.call("batch", "--notebook", NOTEBOOK).value("NEXT") == "retry"
        harness.fake.slow_downloads = {"demo.ipynb": takes}

    @pytest.mark.parametrize("takes", [350, 430])
    def test_copy_that_needs_most_of_a_call_arrives(self, harness: Harness, takes: float) -> None:
        """A copy of one part is not started over for ever because one call was nearly over."""
        self._cut_once(harness, takes)

        calls = [harness.call("batch", "--notebook", NOTEBOOK)]
        while calls[-1].value("NEXT") == "retry" and len(calls) < 5:
            calls.append(harness.call("batch", "--notebook", NOTEBOOK))

        assert calls[-1].code == 0, calls[-1].text
        assert next(harness.repo.rglob("colab-executed/docs/demo.ipynb")).read_bytes() == b"copy"

    @pytest.mark.parametrize(
        "flags", [pytest.param((), id="copy-only"), pytest.param(("--fetch", "best.pt"), id="file")]
    )
    def test_nothing_is_waited_for_once_all_is_here(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
    ) -> None:
        """A record that cannot be written is no reason to bill on when every result arrived."""
        self._started(harness, *flags, minutes="120")
        harness.fake.job_files = {f"colab-executed/{NOTEBOOK}": b"{}", "best.pt": b"weights"}
        harness.fake.finish_pending()
        if flags:
            harness.fake.failing_downloads = {"best.pt"}
            harness.call("batch", "--notebook", NOTEBOOK, *flags)
            harness.fake.failing_downloads = set()

        def full(*_args: object, **_kwargs: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(colab_records.StateFile, "save", full)
        monkeypatch.setattr(colab_records.StateFile, "move_cursor", full)

        outcome = harness.call("batch", "--notebook", NOTEBOOK, *flags)

        assert outcome.values("FETCHED")
        assert not harness.fake.assignments, outcome.text

    def test_other_account_is_told_to_call_again(self, harness: Harness) -> None:
        """The advice of a kept runtime never ends in deleting it."""
        self._started(harness)
        harness.fake.account = "other@example.invalid"
        harness.fake.failing_downloads = {"result.json"}

        held = harness.call("batch", "--notebook", NOTEBOOK)

        assert held.value("NEXT") == "retry", held.text
        assert held.value("ACCOUNT") == "changed"
        assert "with the steps below, then call again" in held.text
        assert "then run down" not in held.text

    @pytest.mark.parametrize("hang", [pytest.param(False, id="dead"), pytest.param(True, id="hanging")])
    @pytest.mark.parametrize("late", [pytest.param(False, id="in-time"), pytest.param(True, id="past-deadline")])
    def test_finished_notebook_comes_home_without_a_kernel(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, hang: bool, late: bool
    ) -> None:
        """Parts need a working kernel and room on the runtime; the download in one piece needs neither."""
        flags = ("--fetch", "best.pt")
        self._started(harness, *flags, minutes="300")
        harness.fake.job_files = {COPY: b"copy", "best.pt": b"weights"}
        harness.fake.finish_pending()
        if late:
            # Past its own deadline a job without a result counts as hung; this one only waits for its copy.
            harness.fake.slow_downloads = {"demo.ipynb": 9999}
            harness.call("batch", "--notebook", NOTEBOOK, *flags)
            harness.fake.slow_downloads = {}
            harness.clock.now = harness.block()["outstanding"]["deadline"] + 5
        break_fetch_cell(harness, monkeypatch, hang=hang, times=2 if late else 10**6)

        calls = _retried(harness, ("batch", "--notebook", NOTEBOOK, *flags), 5)

        assert calls[-1].code == 0, calls[-1].text
        assert len(calls) == 3
        assert "RuntimeError: kernel died" in calls[0].text or hang
        assert [Path(path.split(" ")[0]).read_bytes() for path in calls[-1].values("FETCHED")] == [b"copy", b"weights"]

    def test_failed_cell_shows_its_output_in_the_first_call(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A short notebook that ends in the call that sent it says as well why its copy is not here yet."""
        _commit(harness)
        _approved(harness)
        harness.fake.job_files = {COPY: b"copy"}
        break_fetch_cell(harness, monkeypatch)

        held = harness.call("batch", "--notebook", NOTEBOOK)

        assert held.value("NEXT") == "retry"
        assert "RuntimeError: kernel died" in held.text

    def test_copy_arrives_byte_for_byte(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """The executed notebook travels like every listed file, so a checksum taken on the runtime fits it."""
        self._started(harness)
        harness.fake.job_files = {COPY: b"{}"}
        harness.fake.finish_pending()
        rewrite_notebooks(harness, monkeypatch)

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert Path(outcome.value("FETCHED")).read_bytes() == b"{}"

    def test_copy_comes_in_one_piece_when_the_cell_fails_at_the_end(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The call that passes the approved end asks the kernel no more, delivers the copy and releases the runtime."""
        flags = ("--fetch", "best.pt")
        started = harness.clock.now
        self._started(harness, *flags, minutes="60")
        harness.fake.job_files = {COPY: b"copy", "best.pt": b"weights"}
        harness.fake.finish_pending()
        break_fetch_cell(harness, monkeypatch, takes=30)
        harness.clock.now = started + 3600 - 3

        ended = harness.call("batch", "--notebook", NOTEBOOK, *flags)

        assert "COLAB_FAIL=limit" in ended.lines
        assert Path(ended.value("FETCHED").split(" ")[0]).read_bytes() == b"copy"
        assert ended.values("UNSAVED") == ["fetch:best.pt"]
        assert ended.lines[-1] == "RELEASE=verified"

    def test_stop_downloads_only_what_is_not_here(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """The seconds before a release go to the copy that is missing."""
        other = "docs/more.ipynb"
        started = harness.clock.now
        _commit(harness, other)
        _commit(harness)
        flags = ("--notebook", NOTEBOOK, "--notebook", other)
        assert harness.call("request", "--run", "demo", "--hw", "T4", *flags, "--max-runtime-minutes", "60").code == 0
        harness.answer(harness.newest_question())
        harness.fake.job_files = {COPY: b"one", f"colab-executed/{other}": b"two"}
        harness.fake.failing_downloads = {"more.ipynb"}
        assert harness.call("batch", *flags).value("NEXT") == "retry"
        harness.fake.failing_downloads = set()
        harness.clock.now = started + 3600

        ended = harness.call("batch", *flags)

        arrived = [Path(path.split(" ")[0]).read_bytes() for path in ended.values("FETCHED")]
        assert arrived == [b"one", b"two"]
        whole = [call[3].rsplit("/", 1)[1] for call in harness.fake.commands("download") if "/repo/" in call[3]]
        assert whole == ["more.ipynb"]

    @pytest.mark.parametrize("killed", [pytest.param(True, id="killed-call"), pytest.param(False, id="same-call")])
    def test_whole_result_survives_the_loss_of_the_runtime(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, killed: bool
    ) -> None:
        """Hours of training are not run again when their result is already on this computer."""
        self._started(harness)
        harness.fake.job_files = {COPY: b"{}"}
        harness.fake.finish_pending()
        if killed:
            harness.call_dying_at("RESULT=", "batch", "--notebook", NOTEBOOK)
            harness.fake.assignments.clear()
        play = harness.fake._cmd_download

        def download(args: list[str], timeout: float) -> colab_run.CliResult:
            if args[2].endswith("/alive"):
                harness.fake.assignments.clear()
            return play(args, timeout)

        monkeypatch.setattr(harness.fake, "_cmd_download", download)

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert outcome.code == 0, outcome.text
        assert Path(outcome.value("FETCHED")).read_bytes() == b"{}"

    def test_unread_approval_never_extends_the_run(self, harness: Harness) -> None:
        """Without the approval nothing says how long the runtime may bill, so it is released."""
        self._started(harness)
        harness.transcript.rename(harness.transcript.with_suffix(".away"))

        ended = harness.call("batch", "--notebook", NOTEBOOK)

        assert ended.value("NEXT") != "retry"
        assert not harness.fake.assignments

    @pytest.mark.parametrize("takes", [5, 59])
    def test_sign_in_refused_after_sending_never_runs_twice(self, harness: Harness, takes: float) -> None:
        """The cell may run although its client was turned away, so its result is waited for."""
        _commit(harness)
        _approved(harness)
        play = harness.fake._job

        def refused(spec: dict, timeout: float) -> colab_run.CliResult:
            harness.fake.job_mode = "pending"
            play(spec, timeout)
            harness.clock.now += takes
            harness.fake.job_mode = "auth"
            return play(spec, timeout)

        harness.fake._job = refused
        held = harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.finish_pending()
        done = harness.call("batch", "--notebook", NOTEBOOK)

        assert held.value("NEXT") == "retry", held.text
        assert done.code == 0, done.text
        assert harness.job_cells() == 1

    def test_job_cell_that_never_started_is_noticed(self, harness: Harness) -> None:
        """A connection that broke while the job was sent does not bill all the approved minutes."""
        self._started(harness)
        harness.fake.beating = False
        started = harness.clock.now

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=transport" in outcome.lines
        assert "never started" in outcome.text
        assert harness.clock.now - started < 600
        assert outcome.lines[-1] == "RELEASE=verified"

    def test_weights_of_an_earlier_run_are_not_named_as_new(self, harness: Harness) -> None:
        """The same commit run twice uses one folder, so a file lying there says nothing about this run."""
        _commit(harness)
        flags = ("batch", "--notebook", NOTEBOOK, "--fetch", "best.pt")
        harness.fake.job_files = {"best.pt": b"first run"}
        _approved(harness)
        first = harness.call(*flags)
        harness.fake.job_files = {"best.pt": b"second run"}
        _approved(harness)
        harness.fake.failing_downloads = {"best.pt"}

        calls = [harness.call(*flags)]
        while calls[-1].value("NEXT") == "retry" and len(calls) < 9:
            harness.clock.now += 1800
            calls.append(harness.call(*flags))

        assert Path(first.value("FETCHED")).read_bytes() == b"first run"
        assert "COLAB_FAIL=limit" in calls[-1].lines
        assert calls[-1].values("UNSAVED") == ["fetch:best.pt"]
        assert not calls[-1].values("FETCHED")

    @pytest.mark.parametrize("sign", [pytest.param("ended", id="said-so"), pytest.param("1798550000", id="silent")])
    def test_dead_runner_ends_the_run_with_what_it_saved(self, harness: Harness, sign: str) -> None:
        """A runner that is gone writes no result, so the paid runtime is not kept for one."""
        spec = self._started(harness)
        self._saves(harness, spec, b'{"cells": [2]}')
        harness.fake.remote[f"{PurePosixPath(spec['result_path']).parent}/alive"] = f"{sign:<16}".encode()

        outcome = harness.call("batch", "--notebook", NOTEBOOK)

        assert "COLAB_FAIL=transport" in outcome.lines
        assert Path(outcome.value("FETCHED")).read_bytes() == b'{"cells": [2]}'
        assert outcome.lines[-1] == "RELEASE=verified"

    def test_beating_runner_is_left_alone(self, harness: Harness) -> None:
        """A long cell writes nothing for hours; the beat alone says that it still runs."""
        spec = self._started(harness)
        alive = f"{PurePosixPath(spec['result_path']).parent}/alive"
        sleep = harness.clock.sleep

        def beat(seconds: float) -> None:
            sleep(seconds)
            harness.fake.remote[alive] = f"{harness.clock.now:<16.0f}".encode()

        harness.clock.sleep = beat

        assert harness.call("batch", "--notebook", NOTEBOOK).value("NEXT") == "retry"

    def test_copy_so_far_that_did_not_arrive_is_named(self, harness: Harness) -> None:
        """Nobody counts on a file that is not there."""
        spec = self._started(harness)
        self._saves(harness, spec)
        saved = harness.call("batch", "--notebook", NOTEBOOK)
        harness.fake.absent = {f"colab-executed/{NOTEBOOK}"}

        lost = harness.call("batch", "--notebook", NOTEBOOK)

        assert saved.value("PARTIAL").endswith("copies=1")
        assert lost.value("PARTIAL") is None
        assert any(line.startswith("WARN=not saved so far: colab-executed/") for line in lost.lines)

    def test_every_copy_of_many_notebooks_comes_back(self, harness: Harness) -> None:
        """The number of notebooks is bounded by the question alone, and a lost progress record loses none."""
        names = [f"n{number}.ipynb" for number in range(45)]
        for name in names:
            (harness.repo / name).write_text(_notebook(), encoding="utf-8", newline="\n")
        git(harness.repo, "add", *names)
        git(harness.repo, "commit", "-q", "-m", "many")
        flags = [part for name in names for part in ("--notebook", name)]
        assert harness.call("request", "--run", "demo", "--hw", "T4", *flags).code == 0
        harness.answer(harness.newest_question())
        harness.fake.job_files = {f"colab-executed/{name}": b"{}" for name in names}
        harness.fake.job_progress = False
        said = [
            f"NOTEBOOK_RESULT={name} status=failed cells=1/2\nNOTEBOOK_SAVED=colab-executed/{name}" for name in names
        ]
        harness.fake.job_stdout = "\n".join(said).encode()

        outcome = harness.call("batch", *flags)

        assert len(outcome.values("FETCHED")) == len(outcome.values("NOTEBOOK_RESULT")) == 45
