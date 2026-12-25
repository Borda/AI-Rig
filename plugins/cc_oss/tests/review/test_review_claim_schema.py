"""Exercise the shipped claim record validator against frozen PR evidence."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "review_claim_repro.py"
CLAIM_MODE = SCRIPT.parents[1] / "skills/review/modes/claim-repro.md"


def _extract(
    tmp_path: Path, body: str, record: dict | list, count: int = 1, title: str = ""
) -> subprocess.CompletedProcess:
    """Run extraction on a model record and the unchanged source it cites."""
    meta = tmp_path / "pr-meta.json"
    meta.write_text(json.dumps({"title": title, "body": body}), encoding="utf-8")
    records = tmp_path / "records.json"
    values = record if isinstance(record, list) else [record]
    records.write_text(json.dumps({"schema": 1, "claim_count": count, "claims": values}), encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "extract",
            "--pr-meta",
            str(meta),
            "--records",
            str(records),
            "--out",
            str(tmp_path / "claims.json"),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )


def _table_record(span: str, metric: str, quantity: str, columns: list[int]) -> dict:
    """Declare one claim and the columns from which its quantities come."""
    return {
        "id": "c1",
        "metric_id": metric,
        "assertion": "performance",
        "quantity": quantity,
        "subject": "Decoder",
        "source": {"index": 1, "span": span},
        "comparison": {"kind": "table", "row": 2, "columns": columns},
    }


@pytest.mark.parametrize(
    ("metric", "expected"),
    [
        pytest.param("peak_rss_mb", (0, None, "peak_rss_mb", -0.4), id="total-rss"),
        pytest.param("rss_growth_mb", (2, "not-run", None, None), id="rss-growth-is-a-different-metric"),
    ],
)
def test_closed_claim_metric_identifies_the_named_sample(
    tmp_path: Path, metric: str, expected: tuple[int, str | None, str | None, float | None]
) -> None:
    """Only total process peak RSS can measure the stated peak RSS comparison."""
    span = "| Case | Peak RSS (MB) Before | Peak RSS (MB) After |\n|---|---|---|\n| Decoder | 500 | 300 |"
    done = _extract(tmp_path, span, _table_record(span, metric, "Peak RSS", [1, 2]))
    data = json.loads(done.stdout)
    claim = next(iter(data.get("claims") or []), {})
    assert (done.returncode, data.get("verdict"), claim.get("metric_id"), claim.get("claimed_relative")) == expected


@pytest.mark.parametrize(
    ("heading", "relative"),
    [
        pytest.param("Latency Before/After (ms)", 1.0, id="revision-transition"),
        pytest.param("Latency range (ms)", None, id="range-endpoints"),
    ],
)
def test_closed_claim_uses_only_revision_bound_pair(tmp_path: Path, heading: str, relative: float | None) -> None:
    """The same endpoints establish a delta only under a revision transition."""
    span = f"| Case | {heading} |\n|---|---|\n| Decoder | 10 to 20 |"
    done = _extract(tmp_path, span, _table_record(span, "time_s", "Latency", [1]))
    claim = json.loads(done.stdout)["claims"][0]
    assert (done.returncode, claim["claimed_relative"]) == (0, relative)
    assert (claim.get("verdict") == "not-run") is (relative is None)


@pytest.mark.parametrize(
    ("unit", "relative"),
    [
        pytest.param("ms/request", -0.2, id="same-denominator"),
        pytest.param("ms/batch", None, id="different-denominator"),
    ],
)
def test_closed_claim_derives_effect_from_compatible_units(tmp_path: Path, unit: str, relative: float | None) -> None:
    """The runner derives the effect from the cited values with intact denominators."""
    span = f"| Case | Latency Before (ms/request) | Latency After ({unit}) |\n|---|---|---|\n| Decoder | 100 | 80 |"
    done = _extract(tmp_path, span, _table_record(span, "time_s", "Latency", [1, 2]))
    claim = json.loads(done.stdout)["claims"][0]
    assert (done.returncode, claim["claimed_relative"]) == (0, relative)
    assert (claim.get("verdict") == "not-run") is (relative is None)


@pytest.mark.parametrize("count", [1, 2])
def test_closed_claim_count_covers_the_cited_spans(tmp_path: Path, count: int) -> None:
    """The declared count must equal the number of records submitted by the extractor."""
    span = "| Case | Latency Before (ms) | Latency After (ms) |\n|---|---|---|\n| Decoder | 100 | 80 |"
    done = _extract(tmp_path, span, _table_record(span, "time_s", "Latency", [1, 2]), count)
    data = json.loads(done.stdout)
    assert done.returncode == (0 if count == 1 else 2)
    assert (data["claim_count"] == 1) if count == 1 else (data["verdict"] == "not-run")


@pytest.mark.parametrize(
    ("kind", "status"),
    [pytest.param("performance", 0, id="measured-effect"), pytest.param("configuration", 2, id="configuration")],
)
def test_closed_claim_refuses_nonperformance_record(tmp_path: Path, kind: str, status: int) -> None:
    """A comparison classified as configuration cannot become a performance record."""
    span = "Decoder latency -20%." if kind == "performance" else "Decoder timeout was set 20% lower."
    record = {
        "id": "c1",
        "metric_id": "time_s",
        "quantity": "latency" if kind == "performance" else "timeout",
        "subject": "Decoder",
        "source": {"index": 1, "span": span},
        "comparison": {"kind": "relative", "value": "-20%", "direction": "decrease"},
        "assertion": kind,
    }
    done = _extract(tmp_path, span, record)
    data = json.loads(done.stdout)
    assert done.returncode == status
    assert (data["claims"][0]["claimed_relative"] == -0.2) if status == 0 else (data["verdict"] == "not-run")


def test_closed_claim_checks_full_metric_heading(tmp_path: Path) -> None:
    """A substring of a metric heading cannot turn peak RSS into RSS growth."""
    span = "| Case | Peak RSS (MB) Before | Peak RSS (MB) After |\n|---|---|---|\n| Decoder | 500 | 300 |"
    done = _extract(tmp_path, span, _table_record(span, "rss_growth_mb", "RSS", [1, 2]))
    assert (done.returncode, json.loads(done.stdout).get("verdict")) == (2, "not-run")


def test_relative_value_cannot_come_from_another_effect(tmp_path: Path) -> None:
    """A timeout percentage in the span cannot supply a latency effect."""
    span = "Decoder latency fell 20%; timeout fell 90%."
    record = {
        "id": "c1",
        "metric_id": "time_s",
        "quantity": "latency",
        "subject": "Decoder",
        "source": {"index": 1, "span": span},
        "assertion": "performance",
        "comparison": {"kind": "relative", "value": "90%", "direction": "increase"},
    }
    done = _extract(tmp_path, span, record)
    assert (done.returncode, json.loads(done.stdout).get("verdict")) == (2, "not-run")


@pytest.mark.parametrize(
    ("span", "quantity", "metric", "comparison", "expected"),
    [
        pytest.param("Decoder latency 100 ms -> 80 ms", "latency", "time_s", ("100 ms", "80 ms"), -0.2, id="time-pair"),
        pytest.param(
            "Decoder latency 100 -> 80, allocations 5000 -> 1000",
            "latency",
            "time_s",
            ("5000", "1000"),
            None,
            id="unrelated-pair",
        ),
        pytest.param(
            "Decoder latency 100 ms -> 80 ms, peak RSS 500 MB -> 300 MB",
            "latency",
            "peak_rss_mb",
            ("500 MB", "300 MB"),
            None,
            id="unrelated-units",
        ),
        pytest.param(
            "Decoder latency was unchanged while its timeout fell 90%.",
            "latency",
            "time_s",
            ("90%",),
            None,
            id="unrelated-percentage",
        ),
        pytest.param("Decoder latency -30%", "latency", "time_s", ("-30%",), -0.3, id="signed-percentage"),
        pytest.param("Decoder latency rose 30%", "latency", "time_s", ("30%",), None, id="unsigned-percentage"),
        pytest.param(
            "We did not observe a 50% decrease in Decoder latency",
            "latency",
            "time_s",
            ("50%",),
            None,
            id="negated-percentage",
        ),
        pytest.param(
            "Decoder latency went from 100 ms to 80 ms in v1.2 last year",
            "latency",
            "time_s",
            ("100 ms", "80 ms"),
            None,
            id="historical-pair",
        ),
        pytest.param(
            "Decoder latency was unchanged; timeout -90%",
            "latency",
            "time_s",
            ("-90%",),
            None,
            id="unrelated-signed-percentage",
        ),
        pytest.param(
            "Decoder latency did not fall -30%",
            "latency did not fall",
            "time_s",
            ("-30%",),
            None,
            id="prose-cannot-be-the-metric-label",
        ),
        pytest.param(
            "Decoder: peak RSS = 100 MB -> 80 MB",
            "peak RSS",
            "peak_rss_mb",
            ("100 MB", "80 MB"),
            -0.2,
            id="delimited-multiword-metric",
        ),
        pytest.param(
            "Decoder p99 latency 100 ms -> 80 ms",
            "p99 latency",
            "time_s",
            ("100 ms", "80 ms"),
            None,
            id="percentile-is-not-median",
        ),
        pytest.param(
            "Decoder mean latency 100 ms -> 80 ms",
            "mean latency",
            "time_s",
            ("100 ms", "80 ms"),
            None,
            id="mean-is-not-median",
        ),
        pytest.param(
            "Decoder device memory 100 -> 80",
            "device memory",
            "time_s",
            ("100", "80"),
            None,
            id="device-memory-is-not-time",
        ),
    ],
)
def test_closed_claim_requires_bound_arithmetic(
    tmp_path: Path, span: str, quantity: str, metric: str, comparison: tuple, expected: float | None
) -> None:
    """Only arithmetic adjacent to the cited metric and case can supply a measurable effect."""
    record = _table_record(span, metric, quantity, [1, 2])
    record["comparison"] = (
        {"kind": "pair", "before": comparison[0], "after": comparison[1]}
        if len(comparison) == 2
        else {"kind": "relative", "value": comparison[0], "direction": "decrease"}
    )
    done = _extract(tmp_path, span, record)
    document = json.loads(done.stdout)
    claim = document["claims"][0] if done.returncode == 0 else document
    assert claim.get("claimed_relative") == expected
    assert (claim.get("verdict") == "not-run") is (expected is None)
    assert expected is not None or claim.get("reason")


@pytest.mark.parametrize("quantity", ["Latency", "allocations"])
def test_table_row_statistic_matches_the_sample(tmp_path: Path, quantity: str) -> None:
    """A table row cannot label allocation counts as elapsed time."""
    span = f"| Metric | Before | After |\n|---|---|---|\n| Decoder {quantity} | 100 ms | 80 ms |"
    done = _extract(tmp_path, span, _table_record(span, "time_s", quantity, [1, 2]))
    document = json.loads(done.stdout)
    assert (done.returncode, document.get("verdict")) == ((2, "not-run") if quantity == "allocations" else (0, None))


@pytest.mark.parametrize("include_second", [True, False])
def test_frozen_table_reports_structurally_visible_omissions(tmp_path: Path, include_second: bool) -> None:
    """A self-consistent count cannot conceal a second numeric revision row."""
    header = "| Case | Latency Before (ms) | Latency After (ms) |\n|---|---|---|"
    first, second = "| Decoder | 100 | 80 |", "| Encoder | 10 | 8 |"
    body = "\n".join((header, first, second))
    one = _table_record(body, "time_s", "Latency", [1, 2])
    two = {**one, "id": "c2", "subject": "Encoder", "comparison": {"kind": "table", "row": 3, "columns": [1, 2]}}
    records = [one, two] if include_second else [one]
    done = _extract(tmp_path, body, records, len(records))
    data = json.loads(done.stdout)
    assert done.returncode == 0
    expected = [] if include_second else ["not extracted: 1 structurally comparable effect missing from body"]
    assert data["coverage_gaps"] == expected


@pytest.mark.parametrize("variant", ["table-only", "pair-alias", "trimmed-alias", "repeated-span"])
def test_effect_identity_uses_source_occurrence(tmp_path: Path, variant: str) -> None:
    """One row cannot acquire a second claim ID through a new comparison kind or a shortened span."""
    row = "| Decoder | 100 ms -> 80 ms |"
    span = f"| Case | Latency Transition |\n|---|---|\n{row}"
    one = _table_record(span, "time_s", "Latency", [1])
    if variant == "table-only":
        body, records = span, [one]
    elif variant == "repeated-span":
        body, records = f"{span}\n\n{span}", [one]
    else:
        two = {**one, "id": "c2", "comparison": {"kind": "pair", "before": "100 ms", "after": "80 ms"}}
        two["source"] = {**one["source"], "span": span if variant == "pair-alias" else span[:-1]}
        body, records = span, [one, two]
    done = _extract(tmp_path, body, records, len(records))
    assert done.returncode == (0 if variant == "table-only" else 2)


@pytest.mark.parametrize("citation", ["current", "stale", "wrong-index"])
def test_citation_must_exist_at_its_frozen_source_index(tmp_path: Path, citation: str) -> None:
    """A current body citation compiles, while a stale span or title index refuses it."""
    body = "Decoder latency 100 ms -> 80 ms"
    span = body if citation != "stale" else "Decoder latency 110 ms -> 80 ms"
    record = _table_record(span, "time_s", "latency", [])
    record["source"]["index"] = 0 if citation == "wrong-index" else 1
    record["comparison"] = {"kind": "pair", "before": "100 ms" if citation != "stale" else "110 ms", "after": "80 ms"}
    done = _extract(tmp_path, body, record)
    data = json.loads(done.stdout)
    assert done.returncode == (0 if citation == "current" else 2)
    assert citation == "current" or "absent from the frozen source" in data["reason"]
    stored = json.loads((tmp_path / "claims.json").read_bytes())
    assert stored == (data if citation == "current" else {"extracted": False, "reason": data["reason"]})


@pytest.mark.parametrize("source_index", [0, 1])
def test_title_is_source_zero_even_with_a_body(tmp_path: Path, source_index: int) -> None:
    """Only the title index can resolve evidence that appears solely in the title."""
    title = "Decoder latency -20%"
    record = _table_record(title, "time_s", "latency", [])
    record["source"]["index"] = source_index
    record["comparison"] = {"kind": "relative", "value": "-20%", "direction": "decrease"}
    done = _extract(tmp_path, "Refactor.\r\nAdditional context.", record, title=title)
    data = json.loads(done.stdout)
    assert done.returncode == (0 if source_index == 0 else 2)
    assert (data["claims"][0]["source"] == "title") if source_index == 0 else data["verdict"] == "not-run"


def _pair_record(span: str, metric: str, quantity: str, before: str, after: str) -> dict:
    """Declare one prose comparison with its verbatim endpoints."""
    record = _table_record(span, metric, quantity, [])
    record["comparison"] = {"kind": "pair", "before": before, "after": after}
    return record


def _relative_record(span: str, value: str, subject: str = "Decoder", index: int = 1, claim_id: str = "c1") -> dict:
    """Declare one signed latency change at its frozen source index."""
    record = _table_record(span, "time_s", "latency", [])
    record.update(id=claim_id, subject=subject, source={"index": index, "span": span})
    record["comparison"] = {
        "kind": "relative",
        "value": value,
        "direction": "increase" if value.startswith("+") else "decrease",
    }
    return record


@pytest.mark.parametrize(
    ("quantity", "metric", "accepted"),
    [
        pytest.param("RSS", "tracemalloc_peak_mb", False, id="rss-is-not-heap"),
        pytest.param("heap", "peak_rss_mb", False, id="heap-is-not-peak-rss"),
        pytest.param("memory", "peak_rss_mb", False, id="unqualified-memory-is-not-peak-rss"),
        pytest.param("RSS", "rss_growth_mb", True, id="rss-growth"),
        pytest.param("heap", "tracemalloc_peak_mb", True, id="python-heap"),
        pytest.param("memory", "rss_growth_mb", True, id="unqualified-memory"),
    ],
)
def test_memory_pair_binds_the_named_sample(tmp_path: Path, quantity: str, metric: str, accepted: bool) -> None:
    """Only the sample that measures the quoted memory kind can bind the comparison."""
    span = f"Decoder {quantity} 500 MB -> 300 MB"
    done = _extract(tmp_path, span, _pair_record(span, metric, quantity, "500 MB", "300 MB"))
    data = json.loads(done.stdout)
    assert done.returncode == (0 if accepted else 2)
    claim = data["claims"][0] if accepted else data
    assert (claim.get("verdict"), claim.get("claimed_relative")) == ((None, -0.4) if accepted else ("not-run", None))
    assert accepted or f"the record identifies {metric}" in claim["reason"]


@pytest.mark.parametrize(
    ("subject", "quantity", "metric"),
    [
        pytest.param("Model", "disk size", "rss_growth_mb", id="disk-size"),
        pytest.param("Decoder", "working set", "tracemalloc_peak_mb", id="working-set"),
        pytest.param("Decoder", "cache capacity", "peak_rss_mb", id="cache-capacity"),
    ],
)
def test_byte_quantity_must_name_a_memory_measurement(tmp_path: Path, subject: str, quantity: str, metric: str) -> None:
    """Byte units on a non-memory comparison cannot identify a sampled memory metric."""
    span = f"{subject}: {quantity} = 500 MB -> 300 MB"
    record = _pair_record(span, metric, quantity, "500 MB", "300 MB")
    record["subject"] = subject
    done = _extract(tmp_path, span, record)
    data = json.loads(done.stdout)
    assert (done.returncode, data.get("verdict"), data.get("reason")) == (
        2,
        "not-run",
        "quantity names no memory measurement",
    )


def test_import_time_statistic_depends_on_extraction(tmp_path: Path) -> None:
    """Document that an unlisted statistic can bind when the extractor labels it as median wall time."""
    span = "Decoder: import time = 100 ms -> 80 ms"
    done = _extract(tmp_path, span, _pair_record(span, "time_s", "import time", "100 ms", "80 ms"))
    assert (done.returncode, json.loads(done.stdout)["claims"][0]["claimed_relative"]) == (0, -0.2)
    instructions = CLAIM_MODE.read_text(encoding="utf-8")
    refusals = (
        "It refuses incompatible memory kinds and rate quantities, and refuses percentile, mean, average, maximum, "
        "minimum, tail, worst-case, CPU-time, and startup-time labels for the median wall-time sample."
    )
    sentence = "The extractor must identify other statistic qualifiers, such as import time."
    assert any(sentence in line for line in instructions.splitlines())
    assert f"{refusals} {sentence}" in instructions
    assert "A sampled memory metric requires a quantity or row label that names a memory measurement." in instructions


@pytest.mark.parametrize(
    ("metric", "accepted"),
    [
        pytest.param("tracemalloc_peak_mb", False, id="rss-is-not-heap"),
        pytest.param("rss_growth_mb", True, id="rss-growth"),
    ],
)
def test_memory_table_binds_the_named_sample(tmp_path: Path, metric: str, accepted: bool) -> None:
    """Apply the memory kind check to table row labels as well as prose."""
    span = "| Metric | Before | After |\n|---|---|---|\n| Decoder RSS | 500 MB | 300 MB |"
    done = _extract(tmp_path, span, _table_record(span, metric, "RSS", [1, 2]))
    data = json.loads(done.stdout)
    assert done.returncode == (0 if accepted else 2)
    claim = data["claims"][0] if accepted else data
    assert (claim.get("verdict"), claim.get("claimed_relative")) == ((None, -0.4) if accepted else ("not-run", None))


@pytest.mark.parametrize(
    "quantity", ["max latency", "min latency", "tail latency", "worst latency", "CPU time", "startup time"]
)
def test_other_timing_statistics_cannot_bind_median_wall_time(tmp_path: Path, quantity: str) -> None:
    """Refuse a different timing statistic even when the quantities carry time units."""
    span = f"Decoder {quantity} 100 ms -> 80 ms"
    record = _pair_record(span, "time_s", quantity, "100 ms", "80 ms")
    done = _extract(tmp_path, span, record)
    data = json.loads(done.stdout)
    assert (done.returncode, data.get("verdict")) == (2, "not-run")
    assert "identifies metric timing_statistic" in data["reason"]


@pytest.mark.parametrize(
    ("quantity", "before", "after"),
    [
        pytest.param("QPS", "100", "200", id="qps-label"),
        pytest.param("latency", "100 ops per second", "200 ops per second", id="operations-per-second-unit"),
        pytest.param("latency", "100 requests per second", "200 requests per second", id="requests-per-second-unit"),
    ],
)
def test_rate_cannot_bind_a_wall_time_sample(tmp_path: Path, quantity: str, before: str, after: str) -> None:
    """Throughput cannot produce a relative wall-time claim."""
    subject = "Server" if quantity == "QPS" else "Decoder"
    span = f"{subject} {quantity} {before} -> {after}"
    record = _pair_record(span, "time_s", quantity, before, after)
    record["subject"] = subject
    done = _extract(tmp_path, span, record)
    data = json.loads(done.stdout)
    claim = data["claims"][0] if done.returncode == 0 else data
    assert claim.get("verdict") == "not-run"
    assert claim.get("claimed_relative") is None


@pytest.mark.parametrize(
    ("quantity", "metric"),
    [pytest.param("latency", "time_s", id="time"), pytest.param("RSS", "rss_growth_mb", id="memory")],
)
@pytest.mark.parametrize("kind", ["pair", "table"])
def test_sampled_pair_requires_a_unit(tmp_path: Path, kind: str, quantity: str, metric: str) -> None:
    """Both comparison shapes require a unit before binding a sampled dimension."""
    prose = f"Decoder {quantity} 100 -> 80"
    table = f"| Metric | Before | After |\n|---|---|---|\n| Decoder {quantity} | 100 | 80 |"
    span = prose if kind == "pair" else table
    record = (
        _pair_record(span, metric, quantity, "100", "80")
        if kind == "pair"
        else _table_record(span, metric, quantity, [1, 2])
    )
    done = _extract(tmp_path, span, record)
    claim = json.loads(done.stdout)["claims"][0]
    assert (done.returncode, claim.get("verdict"), claim.get("reason")) == (
        0,
        "not-run",
        "unit required to bind the measured dimension",
    )


@pytest.mark.parametrize(
    ("lead", "marker", "comparison", "relative"),
    [
        pytest.param("Not achieved in this PR (target only):\n", "", "-50%", None, id="target-continuation"),
        pytest.param("Before this PR, in v1.2 last year:\n", "", "100 ms -> 80 ms", None, id="history-continuation"),
        pytest.param("Context.\r\n\r\n", "", "-50%", -0.5, id="paragraph-start"),
        pytest.param("Results\n", "- ", "-50%", -0.5, id="list-item"),
        pytest.param("Results\n", "1. ", "-50%", -0.5, id="ordered-list-item"),
        pytest.param("Results\n", "## ", "-50%", -0.5, id="heading"),
    ],
)
def test_prose_evidence_starts_a_block(
    tmp_path: Path, lead: str, marker: str, comparison: str, relative: float | None
) -> None:
    """A continuation cannot hide its preceding qualifier from the arithmetic binder."""
    span = f"{marker}Decoder latency {comparison}"
    record = (
        _relative_record(span, comparison)
        if comparison == "-50%"
        else _pair_record(span, "time_s", "latency", "100 ms", "80 ms")
    )
    done = _extract(tmp_path, lead + span, record)
    claim = json.loads(done.stdout)["claims"][0]
    assert (done.returncode, claim["claimed_relative"]) == (0, relative)
    assert (claim.get("verdict"), claim.get("reason")) == (
        ("not-run", "evidence line continues a preceding statement") if relative is None else (None, None)
    )


def test_negated_list_lead_in_depends_on_extraction(tmp_path: Path) -> None:
    """A signed list item binds structurally, so the extractor must mark its negated claim unresolved."""
    span = "- Decoder latency -50%"
    done = _extract(tmp_path, "Not achieved in this PR (target only):\n" + span, _relative_record(span, "-50%"))
    assert (done.returncode, json.loads(done.stdout)["claims"][0]["claimed_relative"]) == (0, -0.5)


def test_evidence_table_row_starts_a_block(tmp_path: Path) -> None:
    """The selected table row remains independent of the preceding table lines."""
    span = "| Metric | Before | After |\n|---|---|---|\n| Decoder latency | 100 ms | 80 ms |"
    done = _extract(tmp_path, "Results\n" + span, _table_record(span, "time_s", "latency", [1, 2]))
    assert (done.returncode, json.loads(done.stdout)["claims"][0]["claimed_relative"]) == (0, -0.2)


@pytest.mark.parametrize(
    ("body", "title", "include", "expected"),
    [
        pytest.param("Decoder latency -30%\n\nEncoder latency -20%", "", (1,), "body", id="omitted-relative"),
        pytest.param("Decoder latency -30%", "", (), "body", id="empty-inventory"),
        pytest.param("", "Decoder latency -30%", (), "title", id="omitted-title"),
        pytest.param("Decoder latency -30%", "Encoder latency +20%", (0, 1), "", id="all-covered"),
        pytest.param("Decoder latency improved by 30%", "", (), "", id="unsigned-prose"),
    ],
)
def test_extraction_reports_omitted_signed_relatives(
    tmp_path: Path, body: str, title: str, include: tuple[int, ...], expected: str
) -> None:
    """Signed arithmetic is inventoried independently in the body and title."""
    lines = (title, body.partition("\n")[0])
    records = [
        _relative_record(lines[index], lines[index].split()[-1], lines[index].split()[0], index, f"c{ordinal}")
        for ordinal, index in enumerate(include, 1)
    ]
    done = _extract(tmp_path, body, records, len(records), title)
    data = json.loads(done.stdout)
    gaps = [f"not extracted: 1 structurally comparable effect missing from {expected}"] if expected else []
    assert (done.returncode, data["coverage_gaps"]) == (0, gaps)


@pytest.mark.parametrize("kind", [pytest.param("pair", id="prose-pair"), pytest.param("table", id="table-row")])
@pytest.mark.parametrize(
    ("suffix", "expected"),
    [
        pytest.param("", [], id="complete"),
        pytest.param(
            "\n\nEncoder latency -30%",
            ["not extracted: 1 structurally comparable effect missing from body"],
            id="omitted-relative",
        ),
        pytest.param(
            "\n\nEncoder latency 100 ms -> 70 ms",
            ["not extracted: 1 structurally comparable effect missing from body"],
            id="omitted-pair",
        ),
        pytest.param(
            "\n\n| Metric | Before | After |\n|---|---|---|\n| Encoder latency | 100 ms | 70 ms |",
            ["not extracted: 1 structurally comparable effect missing from body"],
            id="omitted-table-row",
        ),
    ],
)
def test_extraction_counts_pair_and_relative_restatement_once(
    tmp_path: Path, kind: str, suffix: str, expected: list[str]
) -> None:
    """A restatement creates no extra slot, while a separately omitted effect still creates a gap."""
    pair = "Decoder latency 100 ms -> 80 ms (-20%)"
    table = "| Metric | Before | After | Change |\n|---|---|---|---|\n| Decoder latency | 100 ms | 80 ms | -20% |"
    span = pair if kind == "pair" else table
    record = (
        _pair_record(span, "time_s", "latency", "100 ms", "80 ms")
        if kind == "pair"
        else _table_record(span, "time_s", "latency", [1, 2])
    )
    done = _extract(tmp_path, span + suffix, record)
    data = json.loads(done.stdout)
    assert (done.returncode, data["coverage_gaps"]) == (0, expected)
