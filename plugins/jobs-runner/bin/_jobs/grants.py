"""Session approvals: later jobs of one agent session on one provider, inside one total, without a question each.

The user gives one by answering ``Approve agent session`` to a question that named a total. No approval is stored: every
use looks up the session's newest question that offered one, reads its answer from the host's own transcript and adds up
what was spent from the job records. Only ends are stored, and with each question the ends there were before it: any
other one ends its approval. The clock decides neither, since it may have been wrong when one of them was written.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from . import approval, campaign, files, ledger
from .model import PRICE_SLACK, JobsError, Refused, deadline_of

#: Ends of a record whose job was never rented, so it cost nothing.
_NEVER_RENTED = ("not-asked", "create-refused")
#: The variables by which either host names its session.
_HOST_IDS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")


def _quoted_at(request: dict[str, Any]) -> int:
    """Return when a request that offers a session approval was quoted."""
    return request["session_until"] - campaign.SESSION_S


def _revocation(session: str, provider: str) -> str:
    """Return the name under which the end of a session's approval is kept; without a session it is every session's."""
    return f"revoked:{session}:{provider}"


def marks(base: Path, session: str, provider: str) -> list[float | None]:
    """Return the last end of a session, of its approvals on a provider and of every session's there.

    A question that offers a session approval stores them, so that every later end can be told from these.
    """
    names = (session, _revocation(session, provider), _revocation("", provider))
    return [ledger.ended_at(base, name) for name in names]


def ended(base: Path, request: dict[str, Any], now: float) -> str:
    """Return why the session approval a request offers no longer stands, or "" while nothing ended it."""
    if now >= request["session_until"]:
        return "the session approval is older than 24 hours"
    found, before = marks(base, request["session"], request["provider"]), request.get("session_marks")
    if before is None:
        # A request of version 0.2.0 has only its time to compare with.
        over = [mark is not None and mark >= _quoted_at(request) for mark in found]
    else:
        over = [mark == math.inf or mark != earlier for mark, earlier in zip(found, before)]
    if over[0]:
        return "the agent session ended since it was approved"
    return "the session approval was revoked" if any(over) else ""


def _latest(base: Path) -> float:
    """Return the latest time any stored question holds; what cannot be read of one ends no approval and is passed."""
    latest = 0.0
    for path in (base / "requests").glob("*.json"):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, OverflowError):
            request = ledger.read_json(path)
            times = [float(item) for item in (_quoted_at(request), *(request.get("session_marks") or ())) if item]
            latest = max([latest, *(item for item in times if math.isfinite(item))])
    return latest


def revoke(base: Path, now: float, providers: Iterable[str], session: str = "") -> None:
    """End the approvals of a session, or of every session, for good; none quoted before this counts again.

    The end is stored as later than every quote, for a clock that is behind now and for version 0.2.0, which compares
    the two times.

    Raises:
        OSError: The end could not be stored, so the approvals may still stand.
    """
    now = max(now, math.nextafter(_latest(base), math.inf))
    for provider in providers:
        ledger.mark_ended(base, _revocation(session, provider), now)


def _offers(base: Path, session: str | None = None, provider: str | None = None) -> list[dict[str, Any]]:
    """Return the stored requests whose question offers a session approval, the newest quote first.

    Raises:
        Refused: One cannot be read, so nobody can say whether it holds a newer answer than the others.
    """
    found = []
    for path in sorted((base / "requests").glob("*.json")):
        try:
            request = ledger.read_json(path)
            if "session_until" not in request:
                continue
            if session is not None and (request.get("session"), request.get("provider")) != (session, provider):
                continue
            campaign.checked(request)
            if request["id"] != path.stem:
                raise ValueError(f"it names another request: {path}")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, JobsError) as error:
            raise Refused(f"the stored request {path.stem} cannot be read or was changed") from error
        found.append(request)
    return sorted(found, key=lambda request: (request["session_until"], request.get("session_asked", 0)), reverse=True)


def standing(
    base: Path, environ: Mapping[str, str], home: Path, session: str, provider: str, now: float
) -> dict[str, Any] | None:
    """Return the request whose session approval holds for a provider now, or None when the user was never asked.

    The newest question that was put to the user decides. Any answer but the session approval ends an earlier one too:
    a refusal must not bring older terms back, and one given to an older question after the approval ends it. One that
    was ended is passed over: whatever ended it ended every earlier one as well, and under a clock set back since then a
    later one shows an earlier time.

    Raises:
        Refused: The user was asked and no approval stands; the text says why.
    """
    over, offers = "", _offers(base, session, provider) if session else []
    for place, request in enumerate(offers):
        why = ended(base, request, now)
        try:
            whole = approval.check(environ, home, campaign.question(request), session=True)
        except approval.NeverAsked as error:
            if not why and campaign.reworded(request):
                raise Refused("the newest question that offered a session approval is of another version") from error
            continue
        except (JobsError, KeyError, TypeError) as error:
            if not why:
                raise Refused(f"the newest question that offered a session approval got none: {error}") from error
            whole = False
        if why:
            over = over or why
            continue
        if not whole:
            raise Refused("the newest question that offered a session approval was approved for its own jobs only")
        given = approval.answered_at(environ, home, campaign.question(request), session=True)
        if any(_refused_after(environ, home, older, given) for older in offers[place + 1 :]):
            raise Refused("another question that offered a session approval was answered otherwise after it")
        return request
    if over:
        raise Refused(over)
    return None


def _refused_after(environ: Mapping[str, str], home: Path, request: dict[str, Any], given: int) -> bool:
    """Say whether a question was answered later than ``given``, and not with a session approval.

    A no counts whatever became of that question: also once its own offer has run out or was ended.
    """
    text = campaign.question(request)
    if approval.answered_at(environ, home, text, session=True) <= given:
        return False
    try:
        return not approval.check(environ, home, text, session=True)
    except JobsError:
        return True


def _records(base: Path, since: int) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield the name and the record of every job that may have been made since a time, open ones first.

    Raises:
        Refused: One cannot be read, so nobody can say what it spent.
    """
    for folder in ("open", "closed"):
        for path in sorted((base / folder).glob("*.json")):
            # A deadline lies after the launch, so an earlier one belongs to an earlier time.
            if deadline_of(path.stem) < since:
                continue
            try:
                record = ledger.clean(ledger.read_json(path))
            except FileNotFoundError:
                # Closed while this looked: it is read from the other folder.
                continue
            except (OSError, ValueError) as error:
                raise Refused(f"the record of {path.stem} cannot be read, so what is left is not known") from error
            if ledger.lost(record, {"grant"}):
                raise Refused(f"the record of {path.stem} is damaged, so what is left is not known")
            yield path.stem, {**record, "closed": folder == "closed"}


def _cost(record: dict[str, Any], now: float) -> float:
    """Return the most a job can have cost, or can still cost while its end is not proven.

    Raises:
        Refused: The job ended and its record no longer says for how long or at which price it ran.

    Examples:
        >>> job = {"worst_usd": 0.5, "price_hour": 3.6, "created_at": 100}
        >>> _cost({**job, "closed": False}, 110), round(_cost({**job, "closed": True, "ended_at": 200}, 900), 3)
        (0.5, 0.102)
        >>> _cost({**job, "closed": True, "state": "not-asked", "ended_at": 200}, 900)
        0.0
    """
    if record["closed"] and record.get("state") in _NEVER_RENTED:
        return 0.0
    price, began = record.get("price_hour"), record.get("created_at")
    until = record.get("ended_at") if record["closed"] else now
    # Without its estimate a job counts as everything.
    worst = record.get("worst_usd", float("inf"))
    if None in (price, began, until):
        if record["closed"]:
            raise Refused("the record of an ended job is damaged, so what is left is not known")
        return worst
    lived = price * PRICE_SLACK * (until - began) / 3600
    # A clock moved back can end a job before it began: its time is then not known.
    return lived if record["closed"] and until >= began else max(worst, lived)


def used(base: Path, request: dict[str, Any], now: float) -> float:
    """Add up what the jobs under a session approval cost at most, those still open with their worst case.

    Raises:
        Refused: A record cannot be read, or the clock was moved back so far that jobs would be missed.
    """
    if now < _quoted_at(request):
        raise Refused("this computer's clock is before the time of the quote, so what is left is not known")
    # A job that is closed while this looks may show in both folders: it counts once, as open.
    found: dict[str, float] = {}
    for name, record in _records(base, _quoted_at(request)):
        if record.get("grant") == request["id"] and name not in found:
            found[name] = _cost(record, now)
    return sum(found.values())


def _below(path: str, shown: list[str]) -> bool:
    """Say whether an upload path is, or lies below, one of those a question showed.

    A whole checkout never holds the run records and host settings that are left out of its upload.

    Examples:
        >>> _below("src/a", ["src"]), _below("src2", ["src"]), _below("a", ["."]), _below(".", ["src"])
        (True, False, True, False)
        >>> _below(".claude/a", ["."]), _below(".claude/a", [".claude"])
        (False, True)
    """
    parts = PurePosixPath(path)
    runtime = bool(parts.parts) and f"{parts.parts[0]}/" in files.RUNTIME_DIRS
    return any(
        not runtime if item == "." else parts == PurePosixPath(item) or PurePosixPath(item) in parts.parents
        for item in shown
    )


def why_ended(
    base: Path, environ: Mapping[str, str], home: Path, grant: dict[str, Any], now: Callable[[], float]
) -> str:
    """Return why a session approval a job is about to start under no longer stands, or "".

    Asked right before something is rented or sent: the user may have ended it, or answered otherwise, meanwhile.
    """
    why = ended(base, grant, now())
    if why:
        return why
    try:
        found = standing(base, environ, home, grant["session"], grant["provider"], now())
    except JobsError as error:
        return str(error)
    return "" if found and found["id"] == grant["id"] else "another question replaced this session approval"


def _unseen_script(request: dict[str, Any]) -> str:
    """Return why a script asks again, or "": the text of one git does not track is only known to who reads it."""
    unseen = any(job.get("untracked") for job in request.get("jobs") or [])
    return "it sends a script git does not track, which is asked for every time" if unseen else ""


def looser(now: bool | None, named: dict[str, Any]) -> bool:
    """Say whether a balance is less of a limit now than a question named it: surely one, nobody can say, or none.

    Examples:
        >>> looser(None, {"tops_up": False}), looser(None, {"tops_up": True}), looser(False, {})
        (True, False, False)
    """
    order = (False, None, True)
    return order.index(now) > order.index(named.get("tops_up"))


def _unseen_files(base: Path, grant: dict[str, Any], request: dict[str, Any]) -> str:
    """Return why files git does not track ask again, or "" when each of them went before as it is now.

    What a tracked file holds can be looked up in the project; what another one holds is known only from the approval of
    its upload. A session approved for packing at every launch covers files that change.
    """
    upload, shown = request.get("upload") or {}, grant.get("upload") or {}
    why = "it sends files git does not track that are new or changed since you last approved them"
    if shown.get("live"):
        return ""
    if upload.get("live") and (upload.get("include_untracked") or upload.get("data")):
        # They are packed at the launch, so what lies here now says nothing about what goes.
        return why
    if not upload.get("loose"):
        return ""
    left: set[tuple[str, str]] = set()
    with contextlib.suppress(OSError, ValueError):
        left = set(ledger.read_json(campaign.untracked_path(base, request["id"])).items())
    if not left:
        return why
    last: dict[str, tuple[int, str]] = {}
    for path in sorted((base / "requests").glob("*.untracked")):
        with contextlib.suppress(OSError, ValueError, TypeError):
            earlier = ledger.read_json(path.with_suffix(".json"))
            # A launch takes its marker only after the user's answer.
            taken = [mark.stat().st_mtime_ns for mark in path.parent.glob(f"{path.stem}.used-*")]
            if path.stem == grant["id"]:
                taken.append(path.stat().st_mtime_ns)
            # Left by the user's own answer, also when the launch then rented nothing.
            with contextlib.suppress(FileNotFoundError):
                taken.append(campaign.agreed_path(base, path.stem).stat().st_mtime_ns)
            if taken and all(earlier.get(key) == request.get(key) for key in ("checkout", "provider", "account")):
                for name, digest in ledger.read_json(path).items():
                    last[name] = max(last.get(name, (0, "")), (max(taken), digest))
    return why if any(last.get(name, (0, ""))[1] != digest for name, digest in left) else ""


def _outside(grant: dict[str, Any], request: dict[str, Any]) -> str:
    """Return what a request asks for beyond the question that was answered, or ""."""
    same = {"provider": "", "account": "account", "scope": "account scope", "checkout": "checkout"}
    for key, name in same.items():
        if grant.get(key) != request.get(key):
            return f"it is for another {name or key}"
    if not set(request["secrets"]) <= set(grant["secrets"]):
        return "it names a provider secret the question did not show"
    if looser(request.get("tops_up"), grant):
        return (
            "the account now charges you again when it runs low, or no longer says so, which the question did not say"
        )
    if request.get("private"):
        return "it sends private files to a machine of another party, which is asked for every time"
    if request.get("allowed"):
        return "it sends a file named like a credential, which is asked for every time"
    if not set(request.get("not_proven") or []) <= set(campaign.said_unproven(grant)):
        return "its project, or a repository inside its --data, is not proven public, which the question did not say"
    if request.get("copied") and not grant.get("copied"):
        return "its files go over SSH, which the question did not show"
    upload, shown = request.get("upload"), grant.get("upload")
    if upload:
        if not all(_below(item, (shown or {}).get("data") or []) for item in upload.get("data") or []):
            return "it uploads a --data path the question did not show"
        if not shown or not all(_below(item, shown["paths"]) for item in upload["paths"]):
            return "it uploads a path the question did not show"
        if upload.get("include_untracked") and not shown.get("include_untracked"):
            return "it uploads files git does not track, which the question did not include"
    return _unseen_script(request)


def judge(base: Path, grant: dict[str, Any], request: dict[str, Any], now: float) -> float | None:
    """Return what a session approval has left before a request that it covers, None where the balance is the limit.

    Raises:
        Refused: It does not cover the request; the text says why.
    """
    why = _outside(grant, request) or _unseen_files(base, grant, request)
    if why:
        raise Refused(why)
    if grant["session_usd"] is None:
        return None
    left = grant["session_usd"] - used(base, grant, now)
    worst = request["runs"] * request["worst_usd"]
    if worst > left + 1e-9:
        raise Refused(
            f"its worst case {campaign.rounded_up(worst)} USD is above the {max(0.0, left):.3f} USD the session approval has "
            "left"
        )
    return left


def judge_machine(grant: dict[str, Any], entry: dict[str, Any], request: dict[str, Any]) -> None:
    """Check that a further experiment on a machine kept warm stays inside a session approval; it rents nothing.

    Only a machine rented under the same approval counts: its account, checkout and secrets were judged when it was
    rented, and the question of any other machine said that each further command is asked for.

    Raises:
        Refused: It does not; the text says why.
    """
    if entry.get("grant") != grant["id"]:
        raise Refused("the machine was not rented under this session approval")
    why = _unseen_script(request)
    if why:
        raise Refused(why)


def hold(base: Path, grant: dict[str, Any], now: float) -> None:
    """Check the total once more, right before the provider is asked and after the job's own record was written.

    Of two launches at once each has its record in place before it looks, so the one that looks last sees both.

    Raises:
        Refused: Together they are above the total.
    """
    if grant["session_usd"] is not None and used(base, grant, now) > grant["session_usd"] + 1e-9:
        raise Refused(
            f"with this job the total of {grant['session_usd']:g} USD for the agent session would be passed; a job that "
            "still runs counts with its worst case, so launch again once it has ended, or quote anew",
            "REFUSED=session-total",
        )


def listed(base: Path, environ: Mapping[str, str], home: Path, now: float) -> Iterator[dict[str, Any]]:
    """Yield every session approval that stands, with its total and what is left, for a status report.

    Raises:
        Refused: A stored request cannot be read.
    """
    known = {(request["session"], request["provider"]) for request in _offers(base)}
    for session, provider in sorted(known):
        # Which host the session belongs to is not stored; only its own has a transcript of that name.
        for variable in _HOST_IDS:
            theirs = {**{key: value for key, value in environ.items() if key not in _HOST_IDS}, variable: session}
            try:
                request = standing(base, theirs, home, session, provider, now)
            except Refused:
                continue
            if request is None:
                continue
            left: float | None = None
            with contextlib.suppress(Refused):
                if request["session_usd"] is not None:
                    left = round(max(0.0, request["session_usd"] - used(base, request, now)), 3)
            yield {
                "provider": provider,
                "session": session,
                "request": request["id"],
                "total_usd": request["session_usd"],
                "left_usd": left,
                "until": request["session_until"],
            }
