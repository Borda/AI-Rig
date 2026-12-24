"""Keep what each command said and did, in the user's state folder, for later investigation and debugging.

One JSON Lines file per month under ``journal/`` shows how the jobs behaved and how the agent drove them: each command
with its host, agent session, checkout and arguments, every line it printed, every provider client call with its exit
status and seconds, how the command ended and after how long, and the traceback of a crash. Every event is one object
with ``at``, ``pid``, ``command`` and ``event``, so it can be filtered and counted later. Nothing is pruned. It is
diagnostics only: no command reads it back, so a write that fails is ignored. Every line is masked before it is written,
and the reply of a provider client is not written, because an account reply can carry keys; the one exception is the
start of a failed call's answer, masked, which the command itself prints as the reason.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from . import ledger
from .drivers import Runner
from .masking import KEY_OPTION, mask

#: Most characters one text value and one argument keep, and how many of a failed call's last error lines are kept.
MAX_LINE, MAX_ARG, ERROR_LINES = 2000, 200, 5
#: Lines that carry a job's own output; that output is already saved under ``logs/``.
_JOB_OUTPUT = "| "


def _masked_words(words: Sequence[Any], environ: Mapping[str, str]) -> list[str]:
    """Mask a command's words, also the one that follows a key option as a word of its own."""
    shown: list[str] = []
    follows = False
    for word in map(str, words):
        shown.append("[REDACTED]" if follows and not word.startswith("-") else mask(word, environ))
        follows = re.fullmatch(KEY_OPTION, word, re.IGNORECASE) is not None
    return shown


@dataclass
class Journal:
    """The diagnostics of one command."""

    base: Path
    command: str
    environ: Mapping[str, str] = field(default_factory=dict)

    def add(self, event: str, **values: object) -> None:
        """Append one event; its text is masked first, and a failure to write is ignored."""
        now = time.gmtime()
        record = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", now), "pid": os.getpid(), "command": self.command}
        record["event"] = event
        with contextlib.suppress(OSError, ValueError, TypeError):
            # An error says what went wrong in its last lines; a printed line says what it is in its first word.
            record.update({key: self._kept(value, event in ("trace", "stderr")) for key, value in values.items()})
            folder = ledger.private(self.base / "journal")
            opened = os.open(
                folder / f"{time.strftime('%Y-%m', now)}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600
            )
            with open(opened, "a", encoding="utf-8") as stream:
                # ASCII only: a lone surrogate of a provider's text is written as its escape, never a failure.
                stream.write(json.dumps(record) + "\n")

    def _kept(self, value: object, tail: bool = False) -> object:
        # Masked before it is cut, so a cut never leaves half a key that no shape matches.
        if isinstance(value, str):
            shown = mask(value, self.environ)
            return shown[-MAX_LINE:] if tail else shown[:MAX_LINE]
        if isinstance(value, list):
            return [item[:MAX_ARG] for item in _masked_words(value, self.environ)]
        return value

    def started(self, argv: Sequence[str], cwd: str) -> None:
        """Keep who ran the command, from which checkout and with which arguments."""
        claude = self.environ.get("CLAUDE_CODE_SESSION_ID") or ""
        codex = self.environ.get("CODEX_THREAD_ID") or ""
        host = "claude" if claude else "codex" if codex else "shell"
        self.add("start", host=host, session=claude or codex, checkout=cwd, argv=list(argv))

    def crashed(self, error: BaseException) -> None:
        """Keep an unexpected error: its line and last place as values of their own, then the whole trace.

        A trace can quote a start command, an over-long word that hides all that follows it.
        """
        last = traceback.extract_tb(error.__traceback__)[-1:]
        self.add(
            "trace",
            error=type(error).__name__,
            detail="".join(traceback.format_exception_only(type(error), error)).strip(),
            where="".join(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in last),
            text=traceback.format_exc(),
        )

    def recorded(self, run: Runner) -> Runner:
        """Wrap the runner of provider clients so that each call, and why it failed, is kept."""

        def call(argv: Sequence[str], timeout: float, extra_env: Mapping[str, str]) -> tuple[int, str, str]:
            # A long argument is a job script or a start command; it says nothing about the call.
            words = [str(word) for word in argv if len(str(word)) <= 80]
            began = time.monotonic()
            try:
                status, out, err = run(argv, timeout, extra_env)
            except BaseException as error:
                took = round(time.monotonic() - began, 1)
                self.add("call", argv=words, seconds=took, error=type(error).__name__, detail=str(error))
                raise
            self.add("call", argv=words, seconds=round(time.monotonic() - began, 1), exit=status)
            # One client reports a failure on its error stream and still exits 0. Its reply is never kept.
            if status != 0 or '"error"' in err:
                for line in err.strip().splitlines()[-ERROR_LINES:]:
                    self.add("stderr", text=line)
            return status, out, err

        return call

    def tee(self, stream: TextIO) -> Any:
        """Return ``stream`` wrapped so that every whole line written to it is kept as well."""
        return _Tee(stream, self)


class _Tee:
    """A text stream that keeps each whole line before it passes it on, so a closed pipe still leaves it here."""

    def __init__(self, stream: TextIO, journal: Journal) -> None:
        self._stream, self._journal, self._pending = stream, journal, ""

    def write(self, text: str) -> int:
        *whole, self._pending = (self._pending + text).split("\n")
        for line in whole:
            if not line.startswith(_JOB_OUTPUT):
                self._journal.add("line", text=line)
        return self._stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)
