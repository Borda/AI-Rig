"""Hide values of credential variables and anything shaped like a key in text that is shown or kept.

Every shape reads the same text and everything any of them finds is hidden. A shape can therefore only be added: a
later, narrower one never makes text readable again that another one hides. The price is that a few ordinary words and
settings that look like a key are hidden too, as the last example shows.

Several shapes take far longer the longer an unbroken word is, so a word longer than ``MAX_WORD``, counted after the
values of credential variables are replaced, is not read: it and all that follows it are hidden. Hiding only the word
could drop a label whose value stands after it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from .remote.supervisor import URL_PASSWORD, secret_values

#: Longest unbroken word the shapes read; a longer one is hidden with all that follows it.
MAX_WORD = 1000
#: Tried at the start of a word only, so finding one takes one pass over the text.
_LONG_WORD = re.compile(rf"(?<!\S)\S{{{MAX_WORD + 1},}}")
#: A label that says what follows it is a key, with any suffix, up to the quote that may close it.
_LABEL = (
    r"(?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|password|passwd|authorization|cookie|signature)"
    r"[A-Za-z0-9_-]*\\*[\"']?"
)
#: Between a label and its value: ``=``, ``:`` or the comma of a header tuple, then the quote of the value.
_BETWEEN = r"\s*[=:,]\s*b?\\*[\"']?"
#: Options whose next word is a value to hide, written apart from it as in ``--api-key <value>``.
#: Each looks ahead for the word that makes it a key option, then takes the whole name at once and never gives a part of
#: it back: giving it back bit by bit made the time grow with the cube of the name's length.
_PLAIN_OPTION = r"-(?=[A-Za-z-]*?(?:key|token|password|passwd))(?=(?P<plain>[A-Za-z-]*))(?P=plain)"
_JOINED_OPTION = r"-(?=[A-Za-z_-]*?(?:key|token(?!s)|password|passwd))(?=(?P<joined>[A-Za-z_-]*))(?P=joined)"
KEY_OPTION = rf"(?:{_PLAIN_OPTION}|{_JOINED_OPTION})"

#: Shapes a key takes in an error text or a traceback; the plugin cannot know the keys a provider client reads itself.
#: Where a shape has a group, the group is the part to keep and what follows it is the key.
_SHAPES = (
    re.compile(r"(?i)((?:bearer|basic)\s+)\S+"),
    # A label's value even when it is, or starts like, a scheme word other than "bearer".
    re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|password|passwd|authorization|cookie"
        r"|signature)[A-Za-z0-9_-]*[\"']?\s*[=:]\s*[\"']?)(?!\[REDACTED\]|bearer\b)[^\s\"'&,;]+"
    ),
    re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|password|passwd|authorization|cookie"
        r"|signature)[A-Za-z0-9_-]*\\*[\"']?\s*[=:]\s*\\*[\"']?)(?!\[REDACTED\]|bearer\b|basic\b)[^\s\"'&,;\\]+"
    ),
    re.compile(r"\b(?:rpa|hf|sk|ak|as|wk)[-_](?=[A-Za-z_-]*[0-9])[A-Za-z0-9_-]{16,}"),
    # A long unbroken run with a digit in it: a key, or a digest that is no loss here.
    re.compile(r"(?<![A-Za-z0-9+=_])(?=[A-Za-z+=_]*[0-9])[A-Za-z0-9+=_]{32,}"),
    # Tried at the first dash of a run only: from a later one it finds the same key.
    re.compile(rf"(?i)((?<!-){KEY_OPTION}[ \t]+)(?!-|\[REDACTED\])[^\s\"',;]+"),
    # A scheme behind a label, header tuples included.
    re.compile(rf"(?i)({_LABEL}{_BETWEEN}basic\s+)[^\s\"'&,;)]+"),
    re.compile(rf"(?i)(authorization[A-Za-z0-9_-]*\\*[\"']?{_BETWEEN}(?:token|key|apikey)\s+)[^\s\"'&,;)]{{8,}}"),
    # The value of a label, a backslash inside it included, also one that only starts like a scheme.
    re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|password|passwd|authorization|cookie"
        r"|signature)[A-Za-z0-9_-]*\\*[\"']?\s*[=:]\s*\\*[\"']?)(?!\[REDACTED\]|(?:bearer|basic)\s)[^\s\"'&,;]+"
    ),
    # A token made of letters only.
    re.compile(r"\b(?:rpa|hf|sk|ak|as|wk)[-_][A-Za-z0-9]{16,}"),
)


def _keys(text: str) -> Iterator[tuple[int, int]]:
    """Return where each shape finds a key in ``text``."""
    for shape in _SHAPES:
        at = 0
        while found := shape.search(text, at):
            start = found.end(1) if shape.groups else found.start()
            yield start, found.end()
            # On from where the key starts, not where it ends: what was taken for a key may be the scheme or option
            # word that names the real one behind it.
            at = start if shape.groups else found.end()


def mask(text: str, environ: Mapping[str, str]) -> str:
    """Return ``text`` without the values of this machine's credential variables or anything shaped like a key.

    Examples:
        >>> mask("GET /v0?api_key=0f1e2d failed", {})
        'GET /v0?api_key=[REDACTED] failed'
        >>> mask("Authorization: Bearer abc.def", {})
        'Authorization: Bearer [REDACTED]'
        >>> mask("JOB=airig-1797986960-45d1ad for hunter2-value", {"DB_PASSWORD": "hunter2-value"})
        'JOB=airig-1797986960-45d1ad for [REDACTED]'
        >>> mask("basic setup failed", {})
        'basic [REDACTED] failed'
    """
    for value in secret_values(environ):
        text = text.replace(value.decode("utf-8", "surrogateescape"), "[REDACTED]")
    if long_word := _LONG_WORD.search(text):
        text = f"{text[: long_word.start()]}[REDACTED]"
    text = URL_PASSWORD.sub(lambda found: found.group(0).replace(found.group(1), "[REDACTED]"), text)
    spans: list[list[int]] = []
    for start, end in sorted(_keys(text)):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    shown, at = [], 0
    for start, end in spans:
        shown += [text[at:start], "[REDACTED]"]
        at = end
    return "".join([*shown, text[at:]])
