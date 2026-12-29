"""The VM runner's notebook mode, run here with stand-ins for the two packages only a Colab image has."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import importlib.util
import io
import json
import sys
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "colab_vm_runner.py"
_spec = importlib.util.spec_from_file_location("airig_vm_runner_notebook", _SCRIPT)
runner = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules[_spec.name] = runner  # type: ignore[union-attr]
_spec.loader.exec_module(runner)  # type: ignore[union-attr]


class _Node(dict):
    """A notebook or cell that reads by key and by attribute, as nbformat's does."""

    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__


def _code(source: str) -> _Node:
    return _Node(cell_type="code", source=source, metadata={}, outputs=[])


class _CellError(Exception):
    def __init__(self, ename: str, evalue: str) -> None:
        super().__init__(f"{ename}: {evalue}")
        self.ename, self.evalue = ename, evalue


class CellTimeoutError(Exception):
    """Stands for nbclient's error of the same name."""


class _Client:
    """Runs each cell with ``exec`` and keeps what it printed, one output per write."""

    def __init__(self, notebook: _Node, **settings: object) -> None:
        self.notebook = notebook
        self.namespace: dict = {}
        self.timeout_func = settings["timeout_func"]
        self.widget_state: dict = {}
        self.counted = 0

    @contextlib.contextmanager
    def setup_kernel(self) -> Iterator[None]:
        yield

    def set_widgets_metadata(self) -> None:
        """Store the widgets' state in the notebook, as nbclient does."""
        if self.widget_state:
            self.notebook["metadata"]["widgets"] = self.widget_state

    def execute_cell(self, cell: _Node, index: int, store_history: bool = True) -> None:
        self.counted += store_history
        cell["execution_count"] = self.counted
        if cell["source"] == runner.NOTEBOOK_SHIM:
            return
        limit = self.timeout_func(cell)
        if cell["source"] == "# slow":
            raise CellTimeoutError(f"a cell timed out after {limit} seconds")
        written: list[str] = []
        stream = io.StringIO()
        stream.write = written.append  # type: ignore[method-assign,assignment]
        try:
            with contextlib.redirect_stdout(stream):
                exec(cell["source"], self.namespace)  # noqa: S102 - the stand-in kernel runs the test's own cells
        except Exception as error:
            cell["outputs"] = [{"output_type": "error", "ename": type(error).__name__, "evalue": str(error)}]
            raise _CellError(type(error).__name__, str(error)) from error
        cell["outputs"] = [{"output_type": "stream", "name": "stdout", "text": part} for part in written]


class _SecretNotFoundError(Exception):
    """Puts its own words around the key, as the error of Colab's library does."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Secret {key} does not exist.")


@pytest.fixture
def notebooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand in for nbformat and nbclient and run in an empty tree."""

    def read(path: str, as_version: int) -> _Node:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return _Node(raw, cells=[_code(source) for source in raw["cells"]], metadata=_Node(raw["metadata"]))

    nbformat = types.ModuleType("nbformat")
    nbformat.read = read  # type: ignore[attr-defined]
    nbformat.v4 = types.SimpleNamespace(new_code_cell=_code)  # type: ignore[attr-defined]
    nbclient = types.ModuleType("nbclient")
    nbclient.NotebookClient = _Client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nbformat", nbformat)
    monkeypatch.setitem(sys.modules, "nbclient", nbclient)
    monkeypatch.chdir(tmp_path)
    for name in (runner.ENV_RUN_LIMIT, runner.ENV_JOB_DIR):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _write(folder: Path, name: str, *sources: str) -> str:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nbformat": 4, "metadata": {}, "cells": list(sources)}), encoding="utf-8")
    return name


def _saved(folder: Path, name: str) -> list[dict]:
    return json.loads((folder / "colab-executed" / name).read_text(encoding="utf-8"))["cells"]


def test_every_cell_runs_and_the_executed_copy_is_kept(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The copy holds the notebook's own cells with their outputs, and nothing the runner added."""
    name = _write(notebooks, "docs/a.ipynb", "x = 2", "print(x * 3)")

    code = runner.main(["notebook", name])

    said = capsys.readouterr().out
    cells = _saved(notebooks, name)
    assert code == 0
    assert f"NOTEBOOK_RESULT={name} status=ok cells=2/2" in said
    assert [cell["source"] for cell in cells] == ["x = 2", "print(x * 3)"]
    assert "".join(cells[1]["outputs"][0]["text"]) == "6\n"
    assert [cell["execution_count"] for cell in cells] == [1, 2]


def test_failing_cell_is_named_and_the_next_notebook_still_runs(
    notebooks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The user learns which cell failed and why, keeps what ran, and loses no other notebook."""
    bad = _write(notebooks, "a.ipynb", "print('first')", "raise ValueError('boom')", "print('never')")
    good = _write(notebooks, "b.ipynb", "print('ok')")

    code = runner.main(["notebook", bad, good])

    said = capsys.readouterr().out
    assert code == 1
    assert f"NOTEBOOK_RESULT={bad} status=failed cells=1/3" in said
    assert f"NOTEBOOK_ERROR={bad} cell=2 ValueError: boom" in said
    assert f"NOTEBOOK_RESULT={good} status=ok cells=1/1" in said
    assert _saved(notebooks, bad)[2]["outputs"] == []


def test_results_of_earlier_run_are_gone_from_cells_that_never_ran(
    notebooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped notebook does not pass off the outputs it was committed with as its own."""
    read = sys.modules["nbformat"].read

    def read_with_outputs(path: str, as_version: int) -> _Node:
        notebook = read(path, as_version)
        for cell in notebook["cells"]:
            cell.update(outputs=[{"output_type": "stream", "name": "stdout", "text": "OLD 0.99"}], execution_count=9)
            cell["metadata"] = {
                "id": "kept",
                "outputId": "1a2b",
                "execution": {"iopub.execute_input": "2020-01-01T00:00:00Z"},
                "executionInfo": {"status": "ok", "elapsed": 7200000, "user": {"displayName": "Someone"}},
            }
        return notebook

    monkeypatch.setattr(sys.modules["nbformat"], "read", read_with_outputs)
    name = _write(notebooks, "a.ipynb", "raise ValueError('boom')", "print('never')")

    runner.main(["notebook", name])

    never = _saved(notebooks, name)[1]
    assert (never["outputs"], never["execution_count"]) == ([], None)
    assert never["metadata"] == {"id": "kept"}


#: Cells that put a folder where the copy is written, so that saving it fails, and that take it away again.
_BLOCK = "import os; os.makedirs('colab-executed/a.ipynb.part')"
_FREE = "import os; os.rmdir('colab-executed/a.ipynb.part')"


def test_failed_save_between_cells_costs_that_save_only(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A disk that is full for a while ends no training: the next cell runs and the finished copy is whole."""
    name = _write(notebooks, "a.ipynb", _BLOCK, "print('epoch 9')", f"{_FREE}; print('accuracy 0.9')")

    code = runner.main(["notebook", name])

    said = capsys.readouterr().out
    assert code == 0
    assert f"NOTEBOOK_RESULT={name} status=ok cells=3/3" in said
    assert "NOTEBOOK_ERROR=" not in said
    assert [cell["outputs"][0]["text"] for cell in _saved(notebooks, name)[1:]] == ["epoch 9\n", "accuracy 0.9\n"]


def test_failed_last_save_keeps_reason_the_notebook_ended(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A checkpoint that fills the disk fails its cell and the copy; the cell and its error are still named."""
    bad = _write(notebooks, "a.ipynb", "print('epoch 1')", f"{_BLOCK}; raise ValueError('boom')", "print('never')")
    good = _write(notebooks, "b.ipynb", "print('ok')")

    code = runner.main(["notebook", bad, good])

    said = capsys.readouterr().out
    assert code == 1
    assert f"NOTEBOOK_RESULT={bad} status=failed cells=1/3" in said
    assert f"NOTEBOOK_ERROR={bad} cell=2 ValueError: boom; the copy lacks the last results: " in said
    assert f"NOTEBOOK_RESULT={good} status=ok cells=1/1" in said
    assert _saved(notebooks, bad)[0]["outputs"][0]["text"] == "epoch 1\n"


def test_failed_last_save_of_finished_notebook_is_told(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A notebook that ran to its end stays ok, no cell is blamed, and the user learns what the copy lacks."""
    name = _write(notebooks, "a.ipynb", _BLOCK)

    code = runner.main(["notebook", name])

    said = capsys.readouterr().out
    assert code == 0
    assert f"NOTEBOOK_RESULT={name} status=ok cells=1/1" in said
    assert f"NOTEBOOK_ERROR={name} cell=0 the copy lacks the last results: " in said


def test_progress_note_that_cannot_be_written_stops_nothing(
    notebooks: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The note is for the host only: without it the notebook runs to its end and its copy is kept."""
    (notebooks / "job" / "progress.json").mkdir(parents=True)
    monkeypatch.setenv(runner.ENV_JOB_DIR, str(notebooks / "job"))
    name = _write(notebooks, "a.ipynb", "print(1)", "print(2)")

    code = runner.main(["notebook", name])

    assert code == 0
    assert f"NOTEBOOK_RESULT={name} status=ok cells=2/2" in capsys.readouterr().out
    assert _saved(notebooks, name)[1]["outputs"][0]["text"] == "2\n"


class _LogOnFullDisk(io.RawIOBase):
    """The job's output file, on a disk that takes nothing while the file ``full`` exists."""

    def __init__(self) -> None:
        super().__init__()
        self.taken = bytearray()

    def writable(self) -> bool:
        """Say that this file is open for writing."""
        return True

    def write(self, data: bytes) -> int:  # type: ignore[override]
        """Take the bytes, or fail as a full disk does."""
        if Path("full").exists():
            raise OSError(errno.ENOSPC, "No space left on device")
        self.taken += data
        return len(data)


def test_line_that_cannot_be_written_stops_nothing(notebooks: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's own lines go to the same full disk; they are written late and the notebook goes on."""
    log = _LogOnFullDisk()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BufferedWriter(log), encoding="utf-8", newline="\n"))
    name = _write(notebooks, "a.ipynb", "open('full', 'w').close()", "print(2)", "import os; os.remove('full')")

    code = runner.main(["notebook", name])

    said = log.taken.decode("utf-8")
    assert code == 0
    assert f"NOTEBOOK={name} cell=3/3" in said
    assert f"NOTEBOOK_RESULT={name} status=ok cells=3/3" in said


def test_save_cut_by_full_disk_gives_back_its_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A half-written copy does not stay and take the last free bytes from the cells that follow."""
    copy = tmp_path / "a.ipynb"
    copy.write_bytes(b"older")
    monkeypatch.setattr(runner.os, "replace", mock.Mock(side_effect=OSError(errno.ENOSPC, "No space left on device")))

    with pytest.raises(OSError, match="No space left"):
        runner._write_whole(copy, b"newer")

    assert [path.name for path in tmp_path.iterdir()] == ["a.ipynb"]
    assert copy.read_bytes() == b"older"


def test_result_line_starts_its_own_line_after_unfinished_output(
    notebooks: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A program started by a cell writes into the job's output too and may leave its last line open."""
    name = _write(notebooks, "a.ipynb", "import os; os.write(1, b'step 9/10')")

    runner.main(["notebook", name])

    assert f"NOTEBOOK_RESULT={name} status=ok cells=1/1" in capfd.readouterr().out.splitlines()


def test_copy_of_notebook_in_dot_folder_gets_visible_name(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The file service of the runtime does not serve hidden names, so the copy has none."""
    name = _write(notebooks, ".examples/a.ipynb", "print(1)")

    runner.main(["notebook", name])

    assert "NOTEBOOK_SAVED=colab-executed/_examples/a.ipynb" in capsys.readouterr().out
    assert (notebooks / "colab-executed" / "_examples" / "a.ipynb").is_file()


def test_long_error_is_cut_to_one_short_line(notebooks: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A cell's error, colours and line breaks removed, takes one line of the job's output."""
    name = _write(notebooks, "a.ipynb", "raise ValueError('\\x1b[31mfirst\\nsecond ' + 'x' * 5000)")

    runner.main(["notebook", name])

    [line] = [line for line in capsys.readouterr().out.splitlines() if line.startswith("NOTEBOOK_ERROR=")]
    error = line.removeprefix(f"NOTEBOOK_ERROR={name} cell=1 ")
    assert error.startswith("ValueError: first second xxx")
    assert len(error) == runner.NOTEBOOK_ERROR_CHARS


def test_half_character_pair_stops_neither_the_copy_nor_the_next_notebook(
    notebooks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Text that UTF-8 cannot hold is replaced, both in the line printed and in the copy."""
    bad = _write(notebooks, "a.ipynb", "print('half \\ud83d')", "raise ValueError('half \\ud83d')")
    good = _write(notebooks, "b.ipynb", "print('ok')")

    runner.main(["notebook", bad, good])

    said = capsys.readouterr().out
    assert f"NOTEBOOK_ERROR={bad} cell=2 ValueError: half \ufffd" in said
    assert f"NOTEBOOK_RESULT={good} status=ok cells=1/1" in said
    assert _saved(notebooks, bad)[0]["outputs"][0]["text"] == "half \ufffd\ufffd\ufffd\n"


def test_notebook_over_the_cap_drops_outputs_and_stays_whole(notebooks: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large copy loses its biggest outputs, never its middle."""
    monkeypatch.setattr(runner, "NOTEBOOK_CAP_BYTES", 4000)
    name = _write(notebooks, "a.ipynb", "print('small')", "print('z' * 5000)", "print('\u2588' * 200)")

    runner.main(["notebook", name])

    cells = _saved(notebooks, name)
    assert cells[0]["outputs"][0]["text"] == "small\n"
    assert "dropped" in cells[1]["outputs"][0]["text"]
    assert "\u2588" in cells[2]["outputs"][0]["text"]
    data = (notebooks / "colab-executed" / name).read_bytes()
    # The pinned CLI writes a downloaded notebook with exactly this call; any other form could grow past the cap.
    assert data == json.dumps(json.loads(data), indent=2).encode()
    assert len(data) <= 4000


def test_slow_saves_are_spaced_out_and_last_cell_is_kept(notebooks: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large copy is not written after every short cell, and the finished one is whole."""
    seconds = iter(range(1000))
    monkeypatch.setattr(runner.time, "perf_counter", lambda: float(next(seconds)))
    written: list[int] = []
    save = runner._write_whole
    monkeypatch.setattr(
        runner, "_write_whole", lambda path, data: (written.append(len(data)), save(path, data)) and None
    )
    name = _write(notebooks, "a.ipynb", *(f"print({number})" for number in range(12)))

    runner.main(["notebook", name])

    assert len(written) <= 3
    assert _saved(notebooks, name)[-1]["outputs"][0]["text"] == "11\n"


def test_failing_saves_are_spaced_out_too(notebooks: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Writing until the disk is full again takes as long as a save, so it is not tried after every short cell."""
    seconds = iter(range(1000))
    monkeypatch.setattr(runner.time, "perf_counter", lambda: float(next(seconds)))
    write = mock.Mock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
    monkeypatch.setattr(runner, "_write_whole", write)
    name = _write(notebooks, "a.ipynb", *(f"print({number})" for number in range(12)))

    runner.main(["notebook", name])

    assert 2 <= write.call_count <= 3


def test_progress_bar_of_a_long_training_saves_in_no_time() -> None:
    """Tens of thousands of small writes are one text in the copy, joined in time that grows with their number."""
    step = [
        {"output_type": "stream", "name": "stderr", "text": f"\r{number}/50000 " + "#" * 120}
        for number in range(50_000)
    ]
    picture = {"output_type": "display_data", "data": {}, "metadata": {}}
    began = time.perf_counter()

    data = runner._saved_bytes({"cells": [{"outputs": [*step, picture, *step[:2]]}]}, 100_000_000)

    outputs = json.loads(data)["cells"][0]["outputs"]
    assert [output["output_type"] for output in outputs] == ["stream", "display_data", "stream"]
    assert outputs[0]["text"].endswith("49999/50000 " + "#" * 120)
    # Adding the pieces up one by one took minutes for a third of these.
    assert time.perf_counter() - began < 20


def test_many_small_writes_over_the_cap_are_dropped_as_one_output() -> None:
    """A long progress bar gives way as a whole, so the copy and its result are kept."""
    steps = [{"output_type": "stream", "name": "stderr", "text": f"\r{number}"} for number in range(500)]
    result = [{"output_type": "stream", "name": "stdout", "text": "accuracy 0.9"}]

    data = runner._saved_bytes({"cells": [{"outputs": steps}, {"outputs": result}]}, 1500)

    bar, kept = (cell["outputs"] for cell in json.loads(data)["cells"])
    assert (len(bar), "dropped" in bar[0]["text"]) == (1, True)
    assert kept == result


def test_large_widget_state_gives_way_to_the_notebook() -> None:
    """Pictures held in widgets are dropped before the results in the outputs are."""
    outputs = [{"output_type": "stream", "name": "stdout", "text": "accuracy 0.9"}]
    notebook = {"metadata": {"widgets": {"state": "x" * 5000}}, "cells": [{"outputs": outputs}]}

    kept = json.loads(runner._saved_bytes(notebook, 2000))

    assert kept["cells"][0]["outputs"][0]["text"] == "accuracy 0.9"
    assert "widgets was dropped" in kept["metadata"]["colab_session"]


def test_copy_holds_the_widget_state_of_this_run_only(notebooks: Path) -> None:
    """Widgets saved in the uploaded notebook are not shown as this run's."""
    name = _write(notebooks, "a.ipynb", "print(1)")
    raw = json.loads((notebooks / name).read_text(encoding="utf-8"))
    raw["metadata"]["widgets"] = {"state": "OLD 0.99"}
    (notebooks / name).write_text(json.dumps(raw), encoding="utf-8")

    runner.main(["notebook", name])

    assert "OLD" not in (notebooks / "colab-executed" / name).read_text(encoding="utf-8")


#: A command that ends only once it has read two different beats of the runner that started it.
_TWO_BEATS = """\
import os, pathlib, time
beat, seen = pathlib.Path(os.environ["AIRIG_JOB_DIR"], "alive"), set()
while len(seen) < 2:
    if beat.exists():
        seen.update(beat.read_text(encoding="ascii").split())
    time.sleep(0.05)
"""


def _notebook_job(root: Path, command: str) -> runner.JobSpec:
    job = root / "job"
    return runner.JobSpec(
        "j", runner.Kind.NOTEBOOK, "s", "r", command, 1, 60.0, root, job / "logs", job / "result.json", 0.2
    )


def test_beat_moves_on_while_the_command_runs(tmp_path: Path) -> None:
    """The host drops a job whose beat stands still, so one beat at the start is not enough."""
    script = tmp_path / "two_beats.py"
    script.write_text(_TWO_BEATS, encoding="utf-8")

    runner.run_job(_notebook_job(tmp_path, f'"{sys.executable}" "{script}"'))

    result = json.loads((tmp_path / "job" / "result.json").read_text(encoding="utf-8"))
    assert result["runs"] == [{"exit": 0, "timed_out": False}]


#: A command that says how many bytes the runner holds in the job directory while it runs.
_HELD = """\
import os, pathlib
files = pathlib.Path(os.environ["AIRIG_JOB_DIR"]).rglob("*")
print(sum(path.stat().st_size for path in files if path.is_file()))
"""


@pytest.mark.parametrize(
    ("kind", "held"), [pytest.param("notebook", True, id="notebook"), pytest.param("metric", False, id="metric")]
)
def test_notebook_that_fills_the_disk_leaves_room_for_log_and_result(tmp_path: Path, kind: str, held: bool) -> None:
    """Without them the reason is lost and the host runs the notebook again; a measurement is not disturbed."""
    script = tmp_path / "held.py"
    script.write_text(_HELD, encoding="utf-8")
    spec = _notebook_job(tmp_path, f'"{sys.executable}" "{script}"')

    runner.run_job(dataclasses.replace(spec, kind=runner.Kind(kind)))

    said = int((tmp_path / "job" / "logs" / "run1.out").read_text(encoding="utf-8"))
    assert (said > runner.LOG_CAP_BYTES) is held
    assert sum(path.stat().st_size for path in (tmp_path / "job").rglob("*") if path.is_file()) < 10_000


def test_notebook_gives_the_room_back_before_its_process_ends(notebooks: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its last lines, held back by the full disk, then still reach the log when the process ends."""
    monkeypatch.setenv(runner.ENV_JOB_DIR, str(notebooks))
    room = notebooks / runner.ROOM_FILE
    room.write_bytes(b"held")
    seen = "import pathlib; print(pathlib.Path('" + runner.ROOM_FILE + "').exists())"
    name = _write(notebooks, "a.ipynb", seen)

    runner.main(["notebook", name])

    assert _saved(notebooks, name)[0]["outputs"][0]["text"] == "True\n"
    assert not room.exists()


def test_runner_that_fails_says_that_it_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The host reads it from the file of the beats, whoever started the job."""
    spec = _notebook_job(tmp_path, "exit 0")
    monkeypatch.setattr(runner, "load_spec", lambda *_args: spec)
    monkeypatch.setattr(runner, "_budget_left", lambda *_args: None)
    monkeypatch.setattr(runner, "_publish_logs", mock.Mock(side_effect=OSError("disk full")))

    code = runner.main(["job", str(tmp_path / "spec.json")])

    assert code == runner.ExitCode.FAILED
    assert (tmp_path / "job" / "alive").read_text(encoding="ascii").strip() == "ended"


def test_time_limit_ends_the_notebook_and_keeps_what_ran(
    notebooks: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner stops by itself before the job is killed, so the copy and the reason survive."""
    ticks = iter([0.0, 0.0, 1.0, 100.0])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(ticks, 100.0))
    monkeypatch.setenv(runner.ENV_RUN_LIMIT, "100")
    name = _write(notebooks, "a.ipynb", "print(1)", "print(2)")

    code = runner.main(["notebook", name])

    assert code == 1
    assert f"NOTEBOOK_RESULT={name} status=timeout cells=1/2" in capsys.readouterr().out
    assert (notebooks / "colab-executed" / name).is_file()


def test_cell_stopped_by_its_time_limit_reads_as_timeout(
    notebooks: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A cell the kernel cut for time is not reported as a failure of the notebook's own code."""
    monkeypatch.setenv(runner.ENV_RUN_LIMIT, "600")
    name = _write(notebooks, "a.ipynb", "print(1)", "# slow")

    code = runner.main(["notebook", name])

    said = capsys.readouterr().out
    assert code == 1
    assert f"NOTEBOOK_RESULT={name} status=timeout cells=1/2" in said
    assert "time limit" in said


def test_job_tells_its_command_where_and_how_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A notebook job learns its progress folder and its limit from the runner."""
    logs, result = tmp_path / "logs", tmp_path / "job" / "result.json"
    command = f'"{sys.executable}" -c "import os; [print(k, os.environ[k]) for k in sorted(os.environ) if k.startswith(\'AIRIG_\')]"'
    spec = runner.JobSpec("j", runner.Kind.NOTEBOOK, "snap", "rt", command, 1, 60.0, tmp_path, logs, result, 30.0)

    runner.run_job(spec)

    said = (logs / "run1.out").read_text(encoding="utf-8").splitlines()
    assert f"AIRIG_JOB_DIR {result.parent}" in said
    assert "AIRIG_RUN_LIMIT_S 60.0" in said


@pytest.mark.parametrize(
    ("library", "error", "text"),
    [
        pytest.param({"SecretNotFoundError": _SecretNotFoundError}, _SecretNotFoundError, str, id="library-error"),
        pytest.param({}, KeyError, repr, id="library-without-error"),
    ],
)
def test_shim_answers_for_the_browser(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    library: dict[str, type[Exception]],
    error: type[Exception],
    text: Callable[[str], str],
) -> None:
    """A key raises at once, one set in the environment too, and a browser step fails instead of waiting."""

    def wait_forever(*_args: object) -> None:
        raise AssertionError("asked the browser")

    colab = types.ModuleType("google.colab")
    parts = {
        "userdata": types.SimpleNamespace(get=wait_forever, **library),
        "drive": types.SimpleNamespace(mount=wait_forever),
        "files": types.SimpleNamespace(upload=wait_forever, download=wait_forever),
        "auth": types.SimpleNamespace(authenticate_user=wait_forever),
        "_message": types.SimpleNamespace(read_reply_from_input=wait_forever),
    }
    google = types.ModuleType("google")
    google.colab = colab  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.colab", colab)
    for name, part in parts.items():
        setattr(colab, name, part)
        monkeypatch.setitem(sys.modules, f"google.colab.{name}", part)  # type: ignore[arg-type]
    monkeypatch.setenv("NAME", "value")

    exec(runner.NOTEBOOK_SHIM, {})  # noqa: S102 - the shipped startup cell is what is under test

    with pytest.raises(error) as caught:
        parts["userdata"].get("NAME")
    assert str(caught.value) == text("colab-session sends no secrets: NAME is not available")
    with pytest.raises(RuntimeError, match="browser"):
        parts["drive"].mount("/content/drive")
    with pytest.raises(RuntimeError, match="browser"):
        parts["_message"].read_reply_from_input(1)
    # With a limit of its own the library goes on without an answer, so such a call gets none, at once.
    assert parts["_message"].read_reply_from_input(1, 5) is None
    parts["files"].download("model.pt")
    assert "model.pt" in capsys.readouterr().out


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param({}, id="library-without-message-module"),
        pytest.param({"_message": types.SimpleNamespace()}, id="message-module-without-function"),
    ],
)
def test_shim_adds_nothing_to_library_without_the_reply_function(
    monkeypatch: pytest.MonkeyPatch, parts: dict[str, types.SimpleNamespace]
) -> None:
    """Another version of Colab's library starts the notebook all the same."""
    colab = types.ModuleType("google.colab")
    google = types.ModuleType("google")
    google.colab = colab  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.colab", colab)
    vars(colab).update(parts)

    exec(runner.NOTEBOOK_SHIM, {})  # noqa: S102 - the shipped startup cell is what is under test

    assert not any(vars(part) for part in parts.values())
