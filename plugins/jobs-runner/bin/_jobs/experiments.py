"""The experiments of one machine: which one a job's record means now, and what its output says about how it ended.

Every reader of a job goes through here, a waiting call and the watchdog alike, so both name the same experiment and
judge it by its own exit line. A job that is not kept warm is one experiment under the job's own name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import files, ledger
from .model import EXIT_MARKER, deadline_of, exit_code, experiment_name

#: Least time a machine must have left for a further experiment to be worth asking for or handing over.
MIN_LEFT_S = 90


@dataclass(frozen=True)
class Experiment:
    """The newest work of a job."""

    #: Counted from 1; 0 for a job whose machine ends with its command.
    number: int
    #: The name it prints its lines under.
    owner: str
    #: The approval it runs by.
    request: str
    #: The paths it was asked to bring back; None when the record no longer says.
    outputs: list[str] | None
    fetch: bool
    #: Whether the machine confirmed that it took it; the first one comes with the machine.
    taken: bool = True


@dataclass(frozen=True)
class End:
    """What a job's output says about its newest experiment and its machine."""

    #: ``done``, ``failed`` or ``timeout``; "" while the newest experiment runs.
    state: str = ""
    #: The exit status of the newest experiment; None when it printed none.
    code: int | None = None
    #: Whether the machine itself has ended.
    over: bool = False


def newest(entry: dict[str, Any]) -> Experiment:
    """Return the experiment a job was given last; number 0 when the record no longer says which one that is.

    Examples:
        >>> newest({"name": "airig-1-ab", "request": "r1", "outputs": ["a"], "fetch": True}).owner
        'airig-1-ab'
        >>> handed = [{"request": "r2", "at": "ta-1", "outputs": []}]
        >>> newest({"name": "airig-1-ab", "warm_s": 60, "request": "r1", "handed": handed})
        Experiment(number=2, owner='airig-1-ab.2', request='r2', outputs=[], fetch=False, taken=False)
        >>> newest({"name": "airig-1-ab", "warm_s": 60, "damaged": ["handed"]}).number
        0
    """
    name, handed = entry["name"], entry.get("handed") or []
    if unknown(entry):
        return Experiment(0, name, "", None, fetch=False)
    if entry.get("warm_s") and handed:
        last, number = handed[-1], len(handed) + 1
        wanted, taken = last["outputs"], bool(last.get("taken"))
        return Experiment(number, experiment_name(name, number), last["request"], wanted, bool(wanted), taken)
    first = (entry.get("request") or "", entry.get("outputs"), bool(entry.get("fetch")))
    return Experiment(1, experiment_name(name, 1), *first) if entry.get("warm_s") else Experiment(0, name, *first)


def judge(entry: dict[str, Any], logs: str) -> End:
    """Say how a job's newest experiment ended, by its own exit line only.

    A machine that ended without one leaves that experiment failed: the status the machine printed last is then an
    earlier experiment's.

    Examples:
        >>> judge({"name": "airig-1-ab"}, "AIRIG_EXIT=3 airig-1-ab")
        End(state='failed', code=3, over=True)
        >>> judge({"name": "airig-1-ab", "warm_s": 60}, "AIRIG_EXIT=0 airig-1-ab.1")
        End(state='done', code=0, over=False)
        >>> handed = [{"request": "r2", "at": "ta-1", "outputs": []}]
        >>> judge({"name": "airig-1-ab", "warm_s": 60, "handed": handed}, "AIRIG_EXIT=0 airig-1-ab")
        End(state='failed', code=None, over=True)
    """
    owner = newest(entry).owner
    code, over = exit_code(logs, owner), exit_code(logs, entry["name"]) is not None
    if code is None:
        return End("failed" if over else "", None, over)
    # The machine says when the time limit ended it; a script exiting 124 itself is a failure.
    return End("timeout" if files.timed_out(logs, owner) else "done" if code == 0 else "failed", code, over)


#: Stands for the container of a machine whose first experiment ended before anybody could say where it ran.
UNPLACED = "unplaced"


def container(entry: dict[str, Any]) -> str:
    """Return the container the machine was last known to run in, or "" when nobody looked yet.

    Examples:
        >>> container({"at": "ta-1"}), container({"at": "ta-1", "handed": [{"at": "ta-2"}]}), container({})
        ('ta-1', 'ta-2', '')
    """
    handed = entry.get("handed")
    return handed[-1]["at"] if handed else entry.get("at") or ""


def label(entry: dict[str, Any]) -> list[str]:
    """Return the lines that say whose result a report is, for a machine that has more than one.

    Examples:
        >>> label({"name": "airig-1-ab", "warm_s": 60, "request": "r1"}), label({"name": "airig-1-ab"})
        (['EXPERIMENT=1', 'REQUEST=r1'], [])
    """
    found = newest(entry)
    if not found.number:
        return []
    return [f"EXPERIMENT={found.number}", *([f"REQUEST={found.request}"] if found.request else [])]


def own_output(entry: dict[str, Any], logs: str) -> str:
    r"""Return the part of a machine's output that its newest experiment printed.

    Examples:
        >>> handed = [{"request": "r2", "at": "ta-1", "outputs": []}]
        >>> logs = "a\nAIRIG_EXIT=0 airig-1-ab.1\nb\nAIRIG_EXIT=0 airig-1-ab.2\nAIRIG_EXIT=0 airig-1-ab\n"
        >>> own_output({"name": "airig-1-ab", "warm_s": 60, "handed": handed}, logs)
        'b\nAIRIG_EXIT=0 airig-1-ab.2\n'
    """
    found = newest(entry)
    marks = list(EXIT_MARKER.finditer(logs))
    ends = [match.end() for match in marks if match[2] == found.owner]
    end = ends[-1] if ends else len(logs)
    before = experiment_name(entry["name"], found.number - 1)
    starts = [match.end() for match in marks if match[2] == before and match.end() <= end]
    own = logs[starts[-1] if starts else 0 : end].strip("\n")
    return own + "\n" if own else ""


def ends_at(entry: dict[str, Any]) -> int:
    """Return the epoch second at which the machine's own time is over.

    The deadline in its name also holds the start allowance, which a machine that started at once never uses.

    Examples:
        >>> ends_at({"name": "airig-1800002400-abcdef", "running_at": 1800000010.0, "timeout_s": 1800})
        1800001810
        >>> ends_at({"name": "airig-1800002400-abcdef"})
        1800002400
    """
    deadline = deadline_of(entry["name"])
    # Without the time its create returned, the time before that create is the safe one.
    began, seconds = entry.get("running_at") or entry.get("created_at"), entry.get("timeout_s")
    return min(deadline, int(began + seconds)) if began and seconds else deadline


def unknown(entry: dict[str, Any]) -> bool:
    """Say whether the record no longer tells which experiments the machine was given.

    That is no question for a job that was not kept warm, whatever its record lost.

    Examples:
        >>> unknown({"warm_s": 60, "damaged": ["handed"]}), unknown({"damaged": True})
        (True, True)
        >>> unknown({"damaged": ["handed"]}), unknown({"warm_s": 60, "damaged": ["gpu"]}), unknown({})
        (False, False, False)
    """
    return ledger.lost(entry, {"handed"}) and (bool(entry.get("warm_s")) or ledger.lost(entry, {"warm_s"}))


def heard(entry: dict[str, Any], logs: str) -> bool:
    r"""Say whether anything shows that the machine got its newest experiment: its confirmation, or some output.

    Examples:
        >>> handed = [{"request": "r2", "at": "ta-1", "outputs": []}]
        >>> entry = {"name": "airig-1-ab", "warm_s": 60, "handed": handed}
        >>> ended = "AIRIG_EXIT=0 airig-1-ab.1\n{}AIRIG_EXIT=0 airig-1-ab\n"
        >>> heard(entry, ended.format("")), heard(entry, ended.format("step 1\n"))
        (False, True)
    """
    return newest(entry).taken or bool(EXIT_MARKER.sub("", own_output(entry, logs)).strip())


def incomplete(entry: dict[str, Any]) -> bool:
    """Say whether the record lacks something a hand-over is judged by: the experiments so far or the time left.

    Examples:
        >>> incomplete({"timeout_s": 60, "running_at": 1.5}), incomplete({"running_at": 1.5})
        (False, True)
        >>> incomplete({"timeout_s": 60, "running_at": 1.5, "damaged": ["reported"]})
        True
    """
    timed = entry.get("timeout_s") and (entry.get("running_at") or entry.get("created_at"))
    return not timed or ledger.lost(entry, {"handed", "warm_s", "reported"})
