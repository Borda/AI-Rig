"""Read-only account listings and the checkout's recorded holdings."""

from __future__ import annotations

import io
import sys
from unittest import mock

import colab_run
import pytest
from _colab import status
from _colab_fakes import Harness, entry_record, own_sibling, write_entry


def test_optional_resources_preserve_assignment_identity() -> None:
    """Read both row forms without changing the identity used to compare assignments for release."""
    row = "[train] gpu-l4-s-demo | Hardware: L4"
    plain = colab_run.parse_sessions(row)
    rich = colab_run.parse_sessions(row + " | Shape: High-RAM | Variant: GPU")
    assert plain == rich == (colab_run.Assignment("train", "gpu-l4-s-demo", "L4"),)
    assert (plain[0].shape, plain[0].variant) == (None, None)
    assert (rich[0].shape, rich[0].variant) == ("High-RAM", "GPU")
    assert colab_run.parse_sessions(row + "\n[bad] ep;cmd | Hardware: L4") is None
    assert colab_run.parse_sessions(row + " | Shape: https://example.invalid/") is None


def test_empty_account_without_state_file(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Report a counted empty listing from a checkout subdirectory without creating a registry."""
    nested = harness.repo / "nested"
    nested.mkdir()
    monkeypatch.chdir(nested)
    lines: list[str] = []
    assert colab_run.main(["status"], harness.host(lines)) == 0, lines
    assert lines[:5] + lines[-1:] == [
        "STATUS=ok",
        "BALANCE=100.00",
        "RATE=0.16",
        "ACTIVE=0",
        "HELD=0",
        "NEXT=report-and-stop",
    ]
    assert lines[5:7] == ["TABLE=begin", "Colab status"]
    assert lines[-3:-1] == ["No active runtimes.", "TABLE=end"]
    assert not any("Session" in line for line in lines)
    assert not (harness.repo / ".temp").exists()


def test_named_and_unknown_sessions(harness: Harness) -> None:
    """List each assignment with hardware and preserve the CLI's missing-name marker."""
    first = harness.fake.assign("training", "A100")
    second = harness.fake.assign("?")
    result = harness.call("status")
    assert result.code == 0, result.text
    assert (result.value("BALANCE"), result.value("RATE"), result.value("ACTIVE")) == ("100.00", "0.16", "2")
    assert result.values("SESSION") == [
        f"training endpoint={first} hardware=A100",
        f"? endpoint={second} hardware=T4",
    ]
    assert result.value("HELD") == "0"


def test_status_matches_endpoint_and_shows_only_local_stop(harness: Harness) -> None:
    """Use the recorded run and clock even if Colab lost its local name and another runtime shares it."""
    name = "airig-demo-2-x012abc"
    local = own_sibling(harness, name)
    harness.fake.assignments[local] = ("?", "L4")
    other = harness.fake.assign(name, "A100")
    harness.clock.now += 4500
    result = harness.call("status")
    assert result.code == 0, result.text
    assert result.values("TABLE") == ["begin", "end"]
    assert result.lines[-2:] == ["TABLE=end", "NEXT=colab-session orphans"]
    block = result.lines[result.lines.index("TABLE=begin") + 1 : -2]
    rows = [line.strip(" │").split("│") for line in block if line.startswith(" │")]
    assert [[cell.strip() for cell in row] for row in rows] == [
        ["Balance", "Rate", "Runway", "Active", "Held here"],
        ["100.00 units", "0.16 /h", "≈ 625 h", "2 runtimes", "1 record"],
        ["Session", "Accel", "Shape", "Variant", "Age", "Owner"],
        ["?", "L4", "Standard", "GPU", "1h 15m", "this checkout"],
        [name, "A100", "Standard", "GPU", "", "not recorded here"],
    ]
    body = "\n".join(block)
    assert "run  demo (state/state.json)" in body
    assert f"endpoint  {other}" in body
    assert body.count("stop -s") == 1
    assert result.value("ORPHAN").split(" stop=")[1] in body
    assert max(map(len, block)) <= 100
    assert harness.fake.calls == [["whoami"], ["usage"], ["sessions"], ["usage"], ["whoami"]]


@pytest.mark.parametrize(
    ("balance", "rate", "omitted"),
    [
        pytest.param(None, "0.16", "Balance", id="missing-balance"),
        pytest.param("94.00", None, "Rate", id="missing-rate"),
        pytest.param("94.00", "0", "Runway", id="zero-rate"),
        pytest.param("-3", "0.16", "Runway", id="negative-balance"),
    ],
)
def test_no_runway_without_positive_figures(balance: str | None, rate: str | None, omitted: str) -> None:
    """Retain available figures without estimating hours from missing or nonpositive inputs."""
    body = "\n".join(status.render_status([], balance=balance, rate=rate, now=0))
    assert "Runway" not in body
    assert omitted not in body
    assert "Held" not in body
    assert ("Balance" in body) == (balance is not None)
    assert ("Rate" in body) == (rate is not None)


@pytest.mark.parametrize(
    ("ascii_only", "border", "marker"),
    [pytest.param(False, "┌", "…", id="unicode"), pytest.param(True, "+", "...", id="ascii")],
)
def test_table_bounds_and_escapes(ascii_only: bool, border: str, marker: str) -> None:
    """Shorten the session cell, keep the full endpoint and escape controls in every presentation."""
    name = "trial\x1b\nNEXT=bad" + "x" * 140
    endpoint = "gpu-" + "y" * 80
    lines = status.render_status(
        [colab_run.Assignment(name, endpoint, "T4")], balance="94.00", rate="0.16", now=0, ascii_only=ascii_only
    )
    body = "\n".join(lines)
    assert f" {border}" in body
    assert marker in body
    assert endpoint in body
    assert r"trial\u001b\u000a" in body
    assert "\x1b" not in body
    assert "\nNEXT=" not in body
    assert max(map(len, lines)) <= 100
    assert body.isascii() == ascii_only
    assert "587 h" in body
    assert "Standard" not in body
    assert "GPU" not in body


def test_session_text_cannot_disclose_cli_secrets(harness: Harness) -> None:
    """Hide tokens and URLs even when the CLI echoes them inside a session name."""
    harness.fake.assign("trial https://example.invalid/ eyJfake.payload.sig")
    result = harness.call("status")
    assert result.code == 0
    assert result.value("ACTIVE") == "1"
    assert "eyJ" not in result.text
    assert "https://" not in result.text


@mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
def test_ascii_stdout_keeps_session_fields_separate(harness: Harness) -> None:
    """Choose ASCII on a limited stream and keep redaction of labels separate from adjacent fields."""
    endpoint = harness.fake.assign("trial-é Bearer")
    result = harness.call("status")
    assert result.code == 0
    assert result.text.isascii()
    assert "+---" in result.text
    assert result.value("SESSION") == rf"trial-\xe9 Bearer endpoint={endpoint} hardware=T4"


def test_long_endpoint_wraps_but_stop_command_stays_on_one_line(harness: Harness) -> None:
    """Wrap the longest accepted endpoint, and keep its stop command on one line so that a copy of it runs."""
    endpoint = "gpu-" + "z" * 196
    harness.environ["COLAB_AUTH"] = "adc"
    harness.fake.assignments[endpoint] = ("train", "T4")
    record = entry_record("airig-demo-1", harness.state_path, harness.clock.now, state="active", endpoint=endpoint)
    write_entry(harness, record)
    result = harness.call("status")
    assert result.code == 0, result.text
    block = result.lines[result.lines.index("TABLE=begin") + 1 : -2]
    command = f"  {colab_run.CLI_COMMAND} --auth adc stop -s {endpoint}"
    assert block.count(command) == 1
    others = [line for line in block if line != command]
    assert max(map(len, others)) <= 100
    assert "".join(line.lstrip() for line in others).count(endpoint) == 1


def test_held_record_survives_empty_listing(harness: Harness) -> None:
    """An absent endpoint still has a stop command until a separate scan reconciles the record."""
    endpoint = own_sibling(harness)
    harness.fake.assignments.clear()
    harness.state_path.parent.mkdir()
    harness.state_path.write_bytes(b'{"other": true}\n')
    registry = harness.repo / ".temp" / "colab" / "registry"
    before = {path: path.read_bytes() for path in registry.iterdir()}
    result = harness.call("status")
    assert result.code == 0, result.text
    assert (result.value("ACTIVE"), result.value("HELD")) == ("0", "1")
    assert result.value("ORPHAN") == f"airig-demo-2 endpoint={endpoint} stop={colab_run.CLI_COMMAND} stop -s {endpoint}"
    assert result.lines[-1] == "NEXT=colab-session orphans"
    assert {path: path.read_bytes() for path in registry.iterdir()} == before
    assert harness.state_path.read_bytes() == b'{"other": true}\n'
    assert harness.fake.calls == [["whoami"], ["usage"], ["sessions"], ["usage"], ["whoami"]]


@pytest.mark.parametrize(
    ("fail_usage_from", "sessions_text"),
    [
        pytest.param(0, None, id="usage-failed"),
        pytest.param(None, "[training] unexpected session format", id="sessions-unreadable"),
    ],
)
def test_uncounted_listing_preserves_stop_guidance(
    harness: Harness, fail_usage_from: int | None, sessions_text: str | None
) -> None:
    """An uncounted listing names the failure and recorded endpoint without claiming an empty account."""
    endpoint = own_sibling(harness)
    harness.fake.fail_usage_from = fail_usage_from
    harness.fake.sessions_text = sessions_text
    result = harness.call("status")
    assert result.code == colab_run.Exit.INFRA, result.text
    assert result.lines[0] == "COLAB_FAIL=transport"
    assert result.value("ACTIVE") is result.value("STATUS") is None
    assert result.value("TABLE") is None
    assert "No active runtimes." not in result.text
    assert f"stop={colab_run.CLI_COMMAND} stop -s {endpoint}" in result.text
    assert result.lines[-1] == "NEXT=report-and-stop"


def test_expired_sign_in(harness: Harness) -> None:
    """Pass through the existing sign-in guidance when the account cannot be listed."""
    harness.fake.usage_failures.extend(["Response: 401 Unauthorized"] * 20)
    result = harness.call("status")
    assert (result.code, result.value("COLAB_FAIL"), result.value("GUIDANCE")) == (colab_run.Exit.INFRA, "auth", "auth")


def test_missing_uvx(harness: Harness) -> None:
    """Refuse before contacting the CLI and show installation guidance."""
    harness.uvx = False
    result = harness.call("status")
    assert (result.code, result.value("REFUSED"), result.value("GUIDANCE")) == (
        colab_run.Exit.REFUSED,
        "no-uvx",
        "no-uvx",
    )
    assert not harness.fake.calls


def test_outside_checkout(harness: Harness) -> None:
    """Keep the account listing without claiming the registry was empty."""
    harness.fake.assign("training")
    harness.fake.balance = "unavailable"
    result = harness.call("status", "--repo", str(harness.root))
    assert result.code == 0, result.text
    assert (result.value("ACTIVE"), result.value("BALANCE"), result.value("RATE")) == ("1", None, "0.16")
    assert result.value("HELD") is None
    assert result.value("REGISTRY") == "not-read reason=not-a-repository"
