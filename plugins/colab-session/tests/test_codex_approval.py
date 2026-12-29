"""Exercise Codex approval with local rollout files and no Colab calls."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "codex_approval", Path(__file__).resolve().parents[1] / "bin" / "codex_approval.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
_APPROVAL = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _APPROVAL
_SPEC.loader.exec_module(_APPROVAL)

_THREAD_ID = "01912abc-56ab-7abc-8000-0123456789ab"
_ENV = {"CODEX_THREAD_ID": _THREAD_ID}
_QUESTION = "Approve Colab use?\nRequest 1, scope 9bc0."
_OPTIONS = ("Approve", "Decline")
_TOOL = "request_user_input_async"
_REPLY_TAG = "send_user_message_question_reply"


def _item(kind: str, **fields: Any) -> dict[str, Any]:
    """Wrap an item in the rollout response envelope."""
    return {"type": "response_item", "payload": {"type": kind, **fields}}


def _call(
    call_id: str = "call-1", *, title: str = _QUESTION, options: tuple[str, ...] = _OPTIONS, name: str = _TOOL
) -> dict[str, Any]:
    """Encode a question as Codex records tool arguments."""
    arguments = json.dumps({"questions": [{"title": title, "options": options}]})
    return _item("function_call", name=name, call_id=call_id, arguments=arguments)


def _reply_text(
    answer: Any = "Approve", *, call_id: str = "call-1", question: str = _QUESTION, index: int = 0, name: str = _TOOL
) -> str:
    """Encode a user reply with the tool, call, and index in its item ID."""
    reply = {"answer": answer, "question": question, "questionItemId": json.dumps([name, call_id, index])}
    return f"<{_REPLY_TAG}>{json.dumps([reply])}</{_REPLY_TAG}>"


def _message(text: str, *, role: str = "user") -> dict[str, Any]:
    """Wrap the reply text in the message envelope."""
    return _item("message", role=role, content=[{"type": "input_text", "text": text}])


def _write_rollout(codex_home: Path, *rows: dict[str, Any] | bytes, suffix: str = "") -> Path:
    """Write recorded rows and optional malformed bytes into a dated sessions directory."""
    path = codex_home / "sessions" / "2026" / "12" / "10" / f"rollout-2026-12-10-{_THREAD_ID}{suffix}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join((row if isinstance(row, bytes) else json.dumps(row).encode()) + b"\n" for row in rows))
    return path


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param("Approve", "approved", id="approved"),
        pytest.param("Decline", "declined", id="declined"),
        pytest.param("approve", "invalid", id="case-sensitive"),
        pytest.param("Approve ", "invalid", id="answer-is-not-trimmed"),
        pytest.param("Other", "invalid", id="alternate-answer"),
        pytest.param(None, "missing", id="answer-wrong-type"),
    ],
)
def test_reads_exact_user_answer(tmp_path: Path, answer: Any, expected: str) -> None:
    """Trim wrapper whitespace and match the actual answer value exactly."""
    _write_rollout(tmp_path / ".codex", _call(), _message(f" \n{_reply_text(answer)}\n "))

    result = _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION)

    assert result.state == expected
    assert result.reason.endswith(".")


#: Longer than the 512 bytes Codex repeats; a two-byte letter stands across that limit, and the command comes last.
_LONG_QUESTION = "Approve?\nRequest 1\r\n" + "x" * 490 + "\u00e9" * 20 + "\nCommand 1: bash train.sh\nAllow this?"
#: The words of `_LONG_QUESTION` as the Codex terminal repeats them beside the answer.
_SHORT_ECHO = "Approve? Request 1  " + "x" * 490 + "\u00e9"


@pytest.mark.parametrize(
    ("question", "echo"),
    [
        pytest.param(_LONG_QUESTION, _SHORT_ECHO, id="cut-to-512-bytes"),
        pytest.param(_LONG_QUESTION, _LONG_QUESTION, id="whole"),
        pytest.param(_QUESTION, _QUESTION.replace("\n", " "), id="short-with-line-breaks-as-spaces"),
    ],
)
@pytest.mark.parametrize(("answer", "expected"), [("Approve", "approved"), ("Decline", "declined")])
def test_question_repeated_as_codex_shortens_it_counts(
    tmp_path: Path, question: str, echo: str, answer: str, expected: str
) -> None:
    """The Codex terminal repeats only the start of a question on one line; the call ID says which one was answered."""
    _write_rollout(tmp_path / ".codex", _call(title=question), _message(_reply_text(answer, question=echo)))

    assert _APPROVAL.read_answer(_ENV, tmp_path, question).state == expected


@pytest.mark.parametrize(
    ("asked", "echo"),
    [
        pytest.param(_LONG_QUESTION, _SHORT_ECHO[:-1], id="cut-shorter"),
        pytest.param(_LONG_QUESTION, _SHORT_ECHO + "\u00e9", id="cut-later"),
        pytest.param(_LONG_QUESTION, "", id="empty"),
        pytest.param(_LONG_QUESTION.replace("train.sh", "other.sh"), _SHORT_ECHO, id="other-command-same-start"),
    ],
)
def test_shortened_words_alone_never_approve(tmp_path: Path, asked: str, echo: str) -> None:
    """Any other cut is no echo of Codex, and the question asked must still be the whole expected one."""
    _write_rollout(tmp_path / ".codex", _call(title=asked), _message(_reply_text(question=echo)))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _LONG_QUESTION).state == "missing"


def test_missing_thread_id_returns_no_session(tmp_path: Path) -> None:
    """Require a thread ID even when a rollout contains an approval."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text()))

    assert _APPROVAL.read_answer({}, tmp_path, _QUESTION).state == "no-session"


@pytest.mark.parametrize("thread_id", ["../escape", "a*b", "a[bc]", "a/b", "a\\b", "a\nb"])
def test_unsafe_thread_id_returns_no_session(tmp_path: Path, thread_id: str) -> None:
    """Reject IDs that could change the filename glob or its directory."""
    assert _APPROVAL.read_answer({"CODEX_THREAD_ID": thread_id}, tmp_path, _QUESTION).state == "no-session"


def test_missing_rollout_returns_no_transcript(tmp_path: Path) -> None:
    """Keep a missing rollout distinct from an unanswered question."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text())).rename(tmp_path / "unrelated.jsonl")

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "no-transcript"


def test_uses_newest_rollout_in_custom_codex_home(tmp_path: Path) -> None:
    """Use the configured home and modification time, with no fall back to another transcript."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text()))
    custom = tmp_path / "custom codex home"
    old = _write_rollout(custom, _call(), _message(_reply_text()), suffix="-z")
    new = _write_rollout(custom, _call(), _message(_reply_text("Decline")), suffix="-a")
    os.utime(old, (10, 10))
    os.utime(new, (20, 20))

    assert _APPROVAL.read_answer({**_ENV, "CODEX_HOME": str(custom)}, tmp_path, _QUESTION).state == "declined"


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(
            [_call(), _item("function_call_output", call_id="call-1", output='{"accepted":true}')],
            id="display-acknowledgment",
        ),
        pytest.param([_message(_reply_text()), _call()], id="reply-before-call"),
        pytest.param([_call(), _message(_reply_text()), _call(title="Different question")], id="reused-call-id"),
        pytest.param(
            [_call(), _message(_reply_text()), _call("call-2"), _call("call-2", title="Unrelated")],
            id="reused-call-id-beside-newer-ask",
        ),
    ],
)
def test_evidence_not_bound_to_one_answered_ask_leaves_question_unanswered(
    tmp_path: Path, rows: list[dict[str, Any]]
) -> None:
    """Only a reply after an ask with an unambiguous call ID counts, and it never hides a newer pending ask."""
    _write_rollout(tmp_path / ".codex", *rows)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "missing"


@pytest.mark.parametrize(
    ("rows", "asked"),
    [
        pytest.param([_call()], True, id="waiting-for-answer"),
        pytest.param([_call(), _message(_reply_text()), _call("call-2")], True, id="asked-again"),
        pytest.param([_call(title="Something else?")], False, id="never-asked"),
    ],
)
def test_missing_answer_says_whether_user_was_asked(tmp_path: Path, rows: list[dict[str, Any]], asked: bool) -> None:
    """A caller can tell a question still waiting for its answer from one the user never saw."""
    _write_rollout(tmp_path / ".codex", *rows)

    answer = _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION)

    assert (answer.state, answer.asked) == ("missing", asked)


def test_unanswered_twin_in_same_call_voids_approval(tmp_path: Path) -> None:
    """Two matching questions in one call hold one line number, so the one left pending still voids the other's
    reply."""
    arguments = json.dumps({"questions": [{"title": _QUESTION, "options": _OPTIONS}] * 2})
    twin = _item("function_call", name=_TOOL, call_id="call-1", arguments=arguments)
    _write_rollout(tmp_path / ".codex", twin, _message(_reply_text(index=0)))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "missing"


@pytest.mark.parametrize(
    ("order", "state"),
    [
        pytest.param(("Approve", "Decline"), "declined", id="approve-first"),
        pytest.param(("Decline", "Approve"), "declined", id="decline-first"),
        pytest.param(("No, do not run it", "Approve"), "declined", id="free-text-first"),
        pytest.param(("Approve", "No, do not run it"), "invalid", id="free-text-last"),
    ],
)
def test_twin_not_approved_beside_approve_refuses_whatever_order(
    tmp_path: Path, order: tuple[str, str], state: str
) -> None:
    """Two matching questions in one call answered in one reply refuse when either is not Approve, in any order."""
    arguments = json.dumps({"questions": [{"title": _QUESTION, "options": _OPTIONS}] * 2})
    twin = _item("function_call", name=_TOOL, call_id="call-1", arguments=arguments)
    replies = [
        {"answer": answer, "question": _QUESTION, "questionItemId": json.dumps([_TOOL, "call-1", index])}
        for index, answer in enumerate(order)
    ]
    text = f"<{_REPLY_TAG}>{json.dumps(replies)}</{_REPLY_TAG}>"
    _write_rollout(tmp_path / ".codex", twin, _message(text))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == state


def test_newest_reply_decides_when_both_calls_are_answered(tmp_path: Path) -> None:
    """Choose by user reply order even when questions are answered out of call order."""
    approve_second = _message(_reply_text(call_id="call-2"))
    decline_first = _message(_reply_text("Decline"))
    _write_rollout(tmp_path / ".codex", _call(), _call("call-2"), approve_second, decline_first)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "declined"


@pytest.mark.parametrize(
    ("call", "reply"),
    [
        pytest.param(_call(), _reply_text(call_id="other"), id="different-call-id"),
        pytest.param(_call(), _reply_text(question=_QUESTION + " "), id="different-reply-question"),
        pytest.param(_call(title="Different question"), _reply_text(), id="different-call-question"),
        pytest.param(_call(), _reply_text(index=1), id="wrong-question-index"),
        pytest.param(_call(), _reply_text(index=False), id="boolean-index"),
        pytest.param(_call(name="request_user_input"), _reply_text(), id="different-question-tool"),
        pytest.param(_call(), _reply_text(name="request_user_input"), id="different-reply-tool"),
    ],
)
def test_unbound_reply_is_ignored(tmp_path: Path, call: dict[str, Any], reply: str) -> None:
    """Bind the reply to its exact question, tool, call ID and position."""
    _write_rollout(tmp_path / ".codex", call, _message(reply))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "missing"


def test_reply_can_bind_to_noninitial_question_index(tmp_path: Path) -> None:
    """Keep the original question index before filtering for the exact title."""
    questions = [{"title": "Other question", "options": _OPTIONS}, {"title": _QUESTION, "options": _OPTIONS}]
    call = _item("function_call", name=_TOOL, call_id="call-1", arguments=json.dumps({"questions": questions}))
    _write_rollout(tmp_path / ".codex", call, _message(_reply_text(index=1)))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "approved"


@pytest.mark.parametrize(
    "options",
    [pytest.param(("Decline", "Approve"), id="wrong-order"), pytest.param(("Approve", "Cancel"), id="wrong-label")],
)
def test_changed_options_make_bound_reply_invalid(tmp_path: Path, options: tuple[str, ...]) -> None:
    """Require the exact ordered option labels even when the reply is Approve."""
    _write_rollout(tmp_path / ".codex", _call(options=options), _message(_reply_text()))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "invalid"


@pytest.mark.parametrize(
    "options",
    [pytest.param(None, id="no-options"), pytest.param(["Approve", {"x": 1}], id="non-text-option")],
)
def test_reply_to_malformed_reask_replaces_older_approval(tmp_path: Path, options: Any) -> None:
    """A Decline given to a re-asked question counts even when the re-ask recorded broken options."""
    _write_rollout(
        tmp_path / ".codex",
        _call(),
        _message(_reply_text()),
        _call("call-2", options=options),
        _message(_reply_text("Decline", call_id="call-2")),
    )

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "invalid"


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(_message(_reply_text(), role="assistant"), id="assistant-message"),
        pytest.param(_item("function_call_output", call_id="call-1", output=_reply_text()), id="tool-output"),
        pytest.param(_item("function_call", name="other", call_id="call-2", arguments=_reply_text()), id="tool-input"),
        pytest.param(_message(f"Quoted {_reply_text()} as an example"), id="quoted-user-text"),
        pytest.param(
            _item(
                "message",
                role="user",
                content=[{"type": "input_text", "text": "Example"}, {"type": "input_text", "text": _reply_text()}],
            ),
            id="reply-is-only-part-of-message",
        ),
    ],
)
def test_reply_tag_only_counts_as_whole_user_message(tmp_path: Path, row: dict[str, Any]) -> None:
    """Skip reply-shaped text outside the one user response envelope."""
    _write_rollout(tmp_path / ".codex", _call(), row)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "missing"


def test_malformed_records_are_ignored(tmp_path: Path) -> None:
    """Skip malformed bytes, non-object JSON, bad nested JSON, and incomplete records."""
    _write_rollout(
        tmp_path / ".codex",
        b"{",
        b"\xff",
        b"[1,2,3]",
        _call(),
        _item("function_call", name=_TOOL, call_id="broken", arguments="{"),
        _message(f"<{_REPLY_TAG}>[{{}}]</{_REPLY_TAG}>"),
        _message(_reply_text()),
    )

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "approved"


def test_malformed_evidence_cannot_approve(tmp_path: Path) -> None:
    """An Approve reply to a question with malformed options grants nothing."""
    arguments = json.dumps({"questions": [{"title": _QUESTION, "options": [{"label": "Approve"}, "Decline"]}]})
    call = _item("function_call", name=_TOOL, call_id="call-1", arguments=arguments)
    _write_rollout(tmp_path / ".codex", b"{bad", call, _message(_reply_text()))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "invalid"


def test_spawned_thread_cannot_approve(tmp_path: Path) -> None:
    """Reject a spawned-thread rollout even when it contains a matching approval."""
    meta = {
        "type": "session_meta",
        "payload": {"id": _THREAD_ID, "source": {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}}},
    }
    _write_rollout(tmp_path / ".codex", meta, _call(), _message(_reply_text()))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == "no-session"


_THREE = ("Approve", "Approve agent session", "Decline")


@pytest.mark.parametrize(
    ("asked", "answer", "expected"),
    [
        pytest.param(_THREE, "Approve agent session", "approved-session", id="session"),
        pytest.param(_THREE, "Approve", "approved", id="once"),
        pytest.param(_THREE, "Decline", "declined", id="declined"),
        pytest.param(_OPTIONS, "Approve agent session", "invalid", id="option-not-offered"),
    ],
)
def test_reader_asked_for_three_options_tells_them_apart(
    tmp_path: Path, asked: tuple[str, ...], answer: str, expected: str
) -> None:
    """A caller that offers a session approval learns which approval was given."""
    _write_rollout(tmp_path / ".codex", _call(options=asked), _message(_reply_text(answer)))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION, _THREE).state.value == expected


def test_session_answer_never_approves_two_option_question(tmp_path: Path) -> None:
    """Callers without a session approval read a question with a third option as invalid."""
    _write_rollout(tmp_path / ".codex", _call(options=_THREE), _message(_reply_text("Approve agent session")))

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state.value == "invalid"


def test_two_different_approvals_in_one_call_give_narrower_one(tmp_path: Path) -> None:
    """The same question answered both ways at once approves only what both answers allow."""
    arguments = json.dumps({"questions": [{"title": _QUESTION, "options": _THREE}] * 2})
    call = _item("function_call", name=_TOOL, call_id="call-1", arguments=arguments)
    replies = [
        _message(_reply_text(answer, index=at)) for at, answer in enumerate(("Approve", "Approve agent session"))
    ]
    _write_rollout(tmp_path / ".codex", call, *replies)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION, _THREE).state.value == "approved"


def _single(answer: str, item_id: str | None = None) -> dict[str, Any]:
    """Encode one answer without the list around it, as Codex accepts it too."""
    reply = {"answer": answer, "question": _QUESTION, "questionItemId": item_id or json.dumps([_TOOL, "call-1", 0])}
    return _message(f"<{_REPLY_TAG}>{json.dumps(reply)}</{_REPLY_TAG}>")


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        pytest.param([_single("Approve")], "approved", id="approve"),
        pytest.param([_single("Decline")], "declined", id="decline"),
        pytest.param([_message(_reply_text()), _single("Decline")], "invalid", id="decline-after-approve-in-list"),
        pytest.param([_single("Approve", "call-1")], "missing", id="approve-that-names-only-call"),
        pytest.param(
            [_message(_reply_text()), _single("Decline", "call-1")], "invalid", id="decline-that-names-only-call"
        ),
        pytest.param([_message(_reply_text()), _single("Decline", "call-9")], "approved", id="decline-of-other-call"),
    ],
)
def test_answer_without_list_is_heard(tmp_path: Path, rows: list[dict[str, Any]], expected: str) -> None:
    """Codex takes one answer alone as well; an id that names only the call can refuse and never approve."""
    _write_rollout(tmp_path / ".codex", _call(), *rows)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == expected


@pytest.mark.parametrize(
    ("cut", "expected"),
    [
        pytest.param(
            b'{"timestamp":"t","type":"response_item","payload":{"type":"message","role":"us', "invalid", id="message"
        ),
        pytest.param(
            b'{"timestamp":"t","ordinal":7,"type":"response_item","payload":{"type":"function_call","na',
            "invalid",
            id="call",
        ),
        pytest.param(b'{"timestamp":"t","type":"response_i', "invalid", id="kind-unknown"),
        pytest.param(
            b'{"timestamp":"t","ordinal":7,"type":"event_msg","payload":{"type":"token_co', "approved", id="event"
        ),
        pytest.param(
            b'{"timestamp":"t","type":"response_item","payload":{"type":"reasoning","id":"r', "approved", id="reasoning"
        ),
        pytest.param(b"  ", "approved", id="empty"),
    ],
)
def test_cut_later_line_counts_as_possible_answer(tmp_path: Path, cut: bytes, expected: str) -> None:
    """A line cut before anything shows what it holds may be a Decline, unless its kind never holds one."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text()), cut)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state == expected


def test_answer_has_its_place(tmp_path: Path) -> None:
    """Of two questions, the one answered later has the later place, whichever was asked first."""
    other = "Approve something else?"
    rows = [
        _call(),
        _call("call-2", title=other),
        _message(_reply_text(question=other, call_id="call-2")),
        _message(_reply_text()),
    ]
    _write_rollout(tmp_path / ".codex", *rows)

    places = [_APPROVAL.read_answer(_ENV, tmp_path, text).line for text in (_QUESTION, other, "Never asked?")]

    assert places == [3, 2, -1]


def _twins(call_id: str) -> dict[str, Any]:
    """One call that asks the same words twice."""
    asked = {"title": _QUESTION, "options": _OPTIONS}
    return _item("function_call", name=_TOOL, call_id=call_id, arguments=json.dumps({"questions": [asked, asked]}))


@pytest.mark.parametrize(
    ("later", "call"),
    [
        pytest.param(_single("Decline", "12345"), _call("12345"), id="number-as-id"),
        pytest.param(_single("Decline", "call-2"), _twins("call-2"), id="same-words-twice"),
        pytest.param(_message(f'<{_REPLY_TAG}>[{{"answer":"Decl'), _call("call-2", title="Other?"), id="envelope-cut"),
    ],
)
def test_later_no_is_heard_in_any_form(tmp_path: Path, later: dict[str, Any], call: dict[str, Any]) -> None:
    """The user approved, was asked again and said no; how the client wrote that down does not matter."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text()), call, later)

    assert _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION).state in ("declined", "invalid")


def test_open_ask_keeps_place_of_last_answer(tmp_path: Path) -> None:
    """Asked again without an answer, the question still tells when it was last answered."""
    _write_rollout(tmp_path / ".codex", _call(), _message(_reply_text()), _call("call-2"))

    answer = _APPROVAL.read_answer(_ENV, tmp_path, _QUESTION)

    assert (answer.state, answer.line) == ("missing", 1)
