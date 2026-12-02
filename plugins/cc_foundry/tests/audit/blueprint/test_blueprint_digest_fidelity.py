"""The blueprint generator admits only forms whose effect the reviewed text fixes, and digests keep quoted data.

* Danger check: a block whose program could run code or write files the reviewed text does not fix gets no entry —
  a ``python -c`` literal joined with a quoted expansion, ``node --require`` before ``-e``, ``unlink`` of a variable,
  ``curl --libcurl``.
* Digest: two commands that differ only in whitespace inside quotes are different commands, so normalization keeps
  that whitespace and their digests differ.
"""

import build_blueprint_manifest as bbm
import pytest


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("python -c 'import os; print(1)'\"$EXTRA\"", id="python-literal-joined-with-expansion"),
        pytest.param("node --require ./x.js -e 'console.log(1)'", id="node-require-before-eval"),
        pytest.param('F=/etc/hosts; unlink "$F"', id="unlink-of-variable"),
        pytest.param('unlink "$F"', id="unlink-of-unknown-variable"),
        pytest.param("curl --libcurl out.c https://example.invalid/", id="curl-libcurl-writes-source"),
    ],
)
def test_forms_with_unfixed_effect_get_no_entry(block: str) -> None:
    """A block whose effect the reviewed text does not fix is dropped by the danger check."""
    entries, _ = bbm.block_entries(bbm.normalize(block), "corpus")
    assert entries == {}


def test_quoted_whitespace_survives_normalization() -> None:
    """Commands differing only in whitespace inside quotes normalize differently."""
    assert bbm.normalize("printf '%s\\n' 'a  b'") != bbm.normalize("printf '%s\\n' 'a b'")
