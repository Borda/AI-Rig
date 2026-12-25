"""Tests for ``bin/cost_analyzer.py`` — dedupe, bucketing, session load, CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import cost_analyzer as ca
import pytest


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    """Write rows as JSONL to *path* and return it.

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as directory:
        ...     _write_jsonl(Path(directory) / "rows.jsonl", [{"n": 1}]).read_text()
        '{"n": 1}\\n'
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _usage_row(
    message_id: str,
    *,
    ts: str = "2030-01-01T00:00:00Z",
    sidechain: bool = False,
    model: str = "claude-opus-5",
    **usage,
) -> dict:
    """Build one transcript row carrying a usage object.

    Examples:
        >>> _usage_row("m1", output_tokens=7)["message"]["usage"]
        {'output_tokens': 7}
    """
    return {
        "timestamp": ts,
        "isSidechain": sidechain,
        "message": {"id": message_id, "model": model, "usage": usage, "content": []},
    }


class TestDedupeByMessageId:
    """Guards the 3x-inflation bug: one message repeats its usage across content-block rows."""

    def test_three_rows_same_message_id_counted_once(self, tmp_path: Path):
        """Same message_id across 3 rows (one per content block) must not triple-count."""
        path = _write_jsonl(
            tmp_path / "s1.jsonl",
            [
                _usage_row("m1", output_tokens=10),
                _usage_row("m1", output_tokens=10),
                _usage_row("m1", output_tokens=10),
            ],
        )
        calls, _, _, _ = ca._parse_rows(path)
        assert len(calls) == 1
        assert calls["m1"].output == 10

    def test_distinct_message_ids_both_counted(self, tmp_path: Path):
        """Two distinct message ids each keep their own usage."""
        path = _write_jsonl(
            tmp_path / "s1.jsonl",
            [_usage_row("m1", output_tokens=10), _usage_row("m2", output_tokens=5)],
        )
        calls, _, _, _ = ca._parse_rows(path)
        assert {c.output for c in calls.values()} == {10, 5}


class TestTierAndCost:
    """Covers tier fallback and USD pricing beyond the module doctests."""

    def test_overlong_model_version_prices_as_unknown(self):
        """A model id with an absurd version run prices at the unknown rate instead of overflowing int conversion.

        The digits sit inside a JSON string, so the decoder's integer digit limit never applies to them.
        """
        model = "claude-opus-" + "9" * 5_000
        assert (ca.tier(model), ca.cost({"input_tokens": 100}, model) > 0) == (ca.UNKNOWN_TIER, True)

    def test_unrecognised_model_is_unknown_tier(self):
        """A model id naming no known family reports as its own ``unknown`` tier, never folded into a known one."""
        assert ca.tier("some-future-model") == ca.UNKNOWN_TIER

    @pytest.mark.parametrize(
        ("future_id", "newest_known_id"),
        [
            pytest.param("claude-opus-6", "claude-opus-5-5", id="opus"),
            pytest.param("claude-sonnet-6-1", "claude-sonnet-5-5", id="sonnet"),
            pytest.param("claude-haiku-6", "claude-haiku-5-5", id="haiku"),
            pytest.param("claude-fable-6", "claude-fable-5-2", id="fable"),
        ],
    )
    def test_future_model_prices_as_newest_of_its_family(self, future_id: str, newest_known_id: str):
        """A release newer than the table prices exactly like its family's newest known model — never zero.

        Pricing it at the global maximum would inflate every row of a newly released model several-fold; dropping or
        zeroing it would hide real spend. The family's latest price is the closest known estimate.
        """
        usage = {"input_tokens": 1_000, "output_tokens": 1_000, "cache_read_input_tokens": 200_000}
        assert ca.tier(future_id) == ca.tier(newest_known_id)
        assert ca.cost(usage, future_id) == ca.cost(usage, newest_known_id) > 0

    @pytest.mark.parametrize(
        "retired_id",
        [
            pytest.param("claude-3-5-haiku-20241022", id="legacy-order-haiku"),
            pytest.param("claude-3-opus-20240229", id="legacy-order-opus"),
            pytest.param("claude-3-7-sonnet-20250219", id="legacy-order-sonnet"),
            pytest.param("claude-opus-4-3", id="below-family-newest"),
        ],
    )
    def test_retired_model_without_a_row_prices_at_unknown_rate(self, retired_id: str):
        """A retired id with no row of its own prices at the maximum known rates, never at the family's newest.

        Mapping it to the newest model of its family priced an older, dearer generation at the 5.5 family's much lower
        rates — the under-statement the module's overstate-never-hide principle forbids.
        """
        usage = {"input_tokens": 1_000, "output_tokens": 1_000, "cache_read_input_tokens": 1_000}
        priced = [ca.cost(usage, f"claude-{key.replace('.', '-')}") for key in ca.PRICES]
        assert ca.tier(retired_id) == ca.UNKNOWN_TIER
        assert ca.cost(usage, retired_id) >= max(priced)

    def test_retired_model_warns_maximum_known_rates(self, capsys):
        """A retired id's stderr warning names the maximum known rates, not a newest-of-family price."""
        ca._warn_unpriced([ca.Call("m1", "claude-3-5-haiku-20241022", {"output_tokens": 5})])

        assert "priced as maximum known rates" in capsys.readouterr().err

    def test_unknown_rate_is_most_expensive_on_every_field(self):
        """Unknown ids price at or above every known band on each field — overstate, don't hide.

        Taking any single model as the fallback understates whichever field another model prices higher (Fable 5 has the
        dearest cache read of the current models, the retired Opus 4.1 the dearest input and output).
        """
        rates = [p.base for p in ca.PRICES.values()] + [p.long_prompt[1] for p in ca.PRICES.values() if p.long_prompt]
        assert all(all(u >= r for u, r in zip(ca.UNKNOWN_RATE, rate)) for rate in rates)

    def test_unknown_model_costs_more_than_any_priced_model(self):
        """The same usage costs most under an unknown id, so a missing price entry surfaces as an inflated row."""
        usage = {"input_tokens": 10, "output_tokens": 10, "cache_read_input_tokens": 10}
        priced = [ca.cost(usage, f"claude-{key.replace('.', '-')}") for key in ca.PRICES]
        assert ca.cost(usage, "some-future-model") >= max(priced)

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            pytest.param("claude-opus-5-5", 25.0, id="opus-5.5-reads-at-5pct"),
            pytest.param("claude-sonnet-5-5", 25.0, id="sonnet-5.5-reads-at-5pct"),
            pytest.param("claude-opus-5", 12.5, id="opus-5-reads-at-10pct"),
            pytest.param("claude-fable-5-1", 50.0, id="fable-5.1-reads-at-2.5pct"),
            pytest.param("claude-haiku-4-5-20251001", 12.5, id="haiku-4.5-reads-at-10pct"),
        ],
    )
    def test_cache_write_to_read_ratio_per_model(self, model: str, expected: float):
        """A 5-minute cache write costs 12.5x-50x a cache read depending on the model's read multiplier.

        The flat 12.5x of the old three-tier table understated a rebuild on the 5.5 models by half, which is the figure
        that justifies never ``/clear``-ing mid-run.
        """
        w = ca.cost({"cache_creation_input_tokens": 1}, model)
        r = ca.cost({"cache_read_input_tokens": 1}, model)
        assert round(w / r, 3) == expected

    def test_one_hour_cache_write_prices_at_twice_input(self):
        """A 1-hour write prices at 2x input, a 5-minute write at 1.25x — the split comes from ``cache_creation``.

        Claude Code's main loop writes the 1-hour cache; pricing those tokens at the 5-minute rate understated every
        main-loop rebuild by 37.5%.
        """
        split = {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000}
        usage = {"cache_creation_input_tokens": 2_000_000, "cache_creation": split}
        assert ca.cost(usage, "claude-opus-5-5") == 4.0 * 1.25 + 4.0 * 2.0

    @pytest.mark.parametrize(
        ("usage", "expected_input_rate"),
        [
            pytest.param({"input_tokens": 100_000}, 0.10, id="input-at-threshold-low-band"),
            pytest.param({"input_tokens": 100_001}, 0.50, id="input-over-threshold-high-band"),
            pytest.param(
                {"input_tokens": 1, "cache_read_input_tokens": 90_000, "cache_creation_input_tokens": 10_000},
                0.50,
                id="cache-tokens-count-toward-prompt",
            ),
        ],
    )
    def test_haiku_5_5_band_follows_prompt_size(self, usage: dict, expected_input_rate: float):
        """Haiku 5.5 bands on input + cache read + cache write; over 100,000 prompt tokens is the higher band.

        Counting only ``input_tokens`` would put nearly every cached Claude Code request (a few input tokens, the rest
        cache) in the cheaper band — subagent spawns alone carry ~120K tokens of fixed context.
        """
        assert ca.rate_for("claude-haiku-5-5", ca.prompt_tokens(usage)).input == expected_input_rate


class TestBucket:
    """Covers bucket() splitting main/sidechain x tier."""

    def test_main_and_sidechain_separated(self):
        """A main-loop opus call and a sidechain haiku call land in distinct buckets."""
        calls = [
            ca.Call("m1", "claude-opus-5", {"output_tokens": 100}),
            ca.Call("m2", "claude-haiku-4-5", {"output_tokens": 7}, sidechain=True),
        ]
        got = ca.bucket(calls)
        assert got[("main", "opus")].output == 100
        assert got[("sidechain", "haiku")].output == 7

    def test_cost_summed_per_call_across_haiku_5_5_bands(self):
        """A bucket mixing short and long Haiku 5.5 prompts carries the sum of per-call costs.

        Re-pricing the bucket's summed tokens would put both requests in the >100K band and overstate the short one
        five-fold — the reason buckets accumulate cost per call.
        """
        short = ca.Call("m1", "claude-haiku-5-5", {"input_tokens": 60_000})
        long = ca.Call("m2", "claude-haiku-5-5", {"input_tokens": 60_000, "cache_read_input_tokens": 60_000})
        got = ca.bucket([short, long])[("main", "haiku")]
        assert got.cost_usd == ca.cost(short.usage, short.model) + ca.cost(long.usage, long.model)
        assert round(got.cost_usd, 6) == round((60_000 * 0.10 + 60_000 * 0.50 + 60_000 * 0.05) / 1_000_000, 6)

    def test_empty_calls_yields_empty_buckets(self):
        """No calls means no buckets — not a KeyError."""
        assert ca.bucket([]) == {}


class TestColdStartShare:
    """Covers cold_start_share() cache-rebuild attribution."""

    def test_no_cache_writes_returns_zero(self):
        """Division-by-zero guard: zero cache writes reports 0.0, not an error."""
        assert ca.cold_start_share([]) == 0.0

    def test_mixed_cold_and_warm_calls(self):
        """A cold start (no cache read) and a warm rebuild split proportionally."""
        cold = ca.Call("m1", "opus", {"cache_creation_input_tokens": 180_000})
        warm = ca.Call("m2", "opus", {"cache_creation_input_tokens": 20_000, "cache_read_input_tokens": 150_000})
        assert round(ca.cold_start_share([cold, warm]), 2) == 0.9


class TestAggregateCommands:
    """Covers aggregate_commands() upper-bound attribution."""

    def test_session_cost_attributed_to_every_command_it_ran(self, tmp_path: Path):
        """A session running two commands attributes its full cost to each — ranks, not sums."""
        s1 = ca.Session(tmp_path / "s1.jsonl", [], {"/oss:review": 1, "/oss:resolve": 2}, [])
        s2 = ca.Session(tmp_path / "s2.jsonl", [], {"/oss:resolve": 1}, [])
        got = ca.aggregate_commands([s1, s2])
        assert sorted(got) == ["/oss:resolve", "/oss:review"]
        assert got["/oss:resolve"]["runs"] == 3

    def test_builtin_commands_without_colon_are_dropped(self, tmp_path: Path):
        """Only `/plugin:skill` style entries are ranked — `/clear` etc. drop out."""
        s1 = ca.Session(tmp_path / "s1.jsonl", [], {"/clear": 5, "/oss:review": 1}, [])
        got = ca.aggregate_commands([s1])
        assert list(got) == ["/oss:review"]


class TestProjectLabel:
    """``_project_label()`` home-prefix stripping, with no hardcoded user path."""

    @pytest.mark.parametrize(
        ("dirname", "expected"),
        [
            pytest.param("{home}-Workspace-demo", "Workspace-demo", id="strips-home"),
            pytest.param("-some-other-slug", "-some-other-slug", id="non-matching-prefix-unchanged"),
        ],
    )
    def test_strips_home_prefix_only(self, dirname: str, expected: str) -> None:
        """The real ``Path.home()`` slug is stripped to a short portable label; any other directory name passes through.

        The home slug is computed when the test runs, from the home the function itself reads, so the test carries no
        user-specific path and stays correct when a fixture changes ``HOME`` after collection.
        """
        home_slug = str(Path.home()).replace("/", "-").replace("\\", "-")
        assert ca._project_label(dirname.format(home=home_slug)) == expected


class TestDiscoverSessions:
    """Covers discover_sessions() depth-1 scoping."""

    def test_subagent_files_not_double_counted_as_sessions(self, tmp_path: Path):
        """A `<sid>/subagents/agent-*.jsonl` file must not appear as its own session."""
        root = tmp_path / "projects"
        project = root / "-slug-a"
        main = _write_jsonl(project / "sid1.jsonl", [_usage_row("m1", output_tokens=1)])
        _write_jsonl(project / "sid1" / "subagents" / "agent-x.jsonl", [_usage_row("m2", output_tokens=1)])
        found = ca.discover_sessions(root)
        assert found == [main]

    def test_missing_root_returns_empty(self, tmp_path: Path):
        """A nonexistent root yields an empty list, not an error."""
        assert ca.discover_sessions(tmp_path / "nope") == []


@pytest.fixture
def session_tree(tmp_path: Path) -> Path:
    """Return a main transcript that has one subagent transcript with sidecar metadata."""
    project = tmp_path / "projects" / "-slug-a"
    main = _write_jsonl(project / "sid1.jsonl", [_usage_row("main1", output_tokens=100)])
    _write_jsonl(
        project / "sid1" / "subagents" / "agent-x1.jsonl", [_usage_row("sub1", sidechain=True, output_tokens=50)]
    )
    meta = project / "sid1" / "subagents" / "agent-x1.meta.json"
    meta.write_text(json.dumps({"agentType": "foundry:sw-engineer", "description": "fix bug"}), encoding="utf-8")
    return main


class TestLoadSession:
    """``load_session()`` merging subagent transcripts into one Session."""

    def test_merges_main_and_subagent_calls(self, session_tree: Path):
        """Session.calls includes both the main-loop call and the subagent's call."""
        session = ca.load_session(session_tree)
        assert len(session.calls) == 2
        assert {c.output for c in session.calls} == {100, 50}

    def test_agent_roster_carries_meta_type_and_description(self, session_tree: Path):
        """The agent roster reads agentType/description from the sibling meta.json."""
        session = ca.load_session(session_tree)
        assert len(session.agent_spends) == 1
        spend = session.agent_spends[0]
        assert spend.agent_type == "foundry:sw-engineer"
        assert spend.description == "fix bug"
        assert spend.calls == 1

    @pytest.mark.parametrize(
        "meta",
        [pytest.param([], id="list-meta"), pytest.param({"agentType": ["x"], "description": 3}, id="wrong-types")],
    )
    def test_malformed_meta_keeps_placeholders(self, session_tree: Path, meta: object):
        """Malformed sidecar metadata keeps the roster placeholders instead of aborting the session load."""
        (session_tree.parent / "sid1" / "subagents" / "agent-x1.meta.json").write_text(
            json.dumps(meta), encoding="utf-8"
        )
        spend = ca.load_session(session_tree).agent_spends[0]
        assert (spend.agent_type, spend.description) == ("?", "")

    def test_non_string_tool_name_row_is_skipped(self, tmp_path: Path):
        """A tool_use block whose name is not a string is rejected whole, keeping later valid usage."""
        bad = _usage_row("bad", input_tokens=1)
        bad["message"]["content"] = [{"type": "tool_use", "id": "t", "name": {}}]
        path = _write_jsonl(tmp_path / "s.jsonl", [bad, _usage_row("good", input_tokens=1)])
        calls, _, _, _ = ca._parse_rows(path)
        assert list(calls) == ["good"]

    def test_session_with_no_subagents_dir(self, tmp_path: Path):
        """A session with no subagents/ directory loads cleanly with an empty roster."""
        main = _write_jsonl(tmp_path / "projects" / "-slug-a" / "sid2.jsonl", [_usage_row("m1", output_tokens=1)])
        session = ca.load_session(main)
        assert len(session.calls) == 1
        assert session.agent_spends == []


def _tool_row(message_id: str, tool_ids: list[str], *, model: str = "claude-opus-5", **usage) -> list[dict]:
    """Build one message split into one row per tool_use block, as Claude Code writes it.

    Examples:
        >>> [r["message"]["content"][0]["id"] for r in _tool_row("m", ["a", "b"], output_tokens=1)]
        ['a', 'b']
    """
    return [
        {
            "timestamp": "2030-01-01T00:00:00Z",
            "isSidechain": True,
            "message": {
                "id": message_id,
                "model": model,
                "usage": usage,
                "content": [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {}}],
            },
        }
        for tool_id in tool_ids
    ]


def _agent_tree(tmp_path: Path, agents: dict[str, dict]) -> Path:
    """Write a main transcript plus one subagent transcript and sidecar per entry of *agents*.

    Each value carries ``meta`` (sidecar dict) and ``tools`` (tool_use ids the agent's single message holds).
    """
    project = tmp_path / "projects" / "-slug-a"
    main = _write_jsonl(project / "sid1.jsonl", [_usage_row("main1", output_tokens=100)])
    for key, spec in agents.items():
        _write_jsonl(
            project / "sid1" / "subagents" / f"agent-{key}.jsonl",
            _tool_row(f"msg-{key}", spec["tools"], output_tokens=1_000_000),
        )
        (project / "sid1" / "subagents" / f"agent-{key}.meta.json").write_text(json.dumps(spec["meta"]), "utf-8")
    return main


class TestPerAgentSpend:
    """Per-agent rows: tool-call count, dominant model, agent type, flags and phase split."""

    def test_tool_calls_count_every_block_of_a_split_message(self, tmp_path: Path):
        """A message written as one row per tool_use block counts all its blocks, not only the first row's."""
        main = _agent_tree(tmp_path, {"a": {"meta": {"agentType": "t", "name": "impl-x"}, "tools": ["t1", "t2", "t3"]}})
        spend = ca.load_session(main).agent_spends[0]
        assert (spend.calls, spend.tool_calls) == (1, 3)

    def test_repeated_tool_use_id_counted_once(self, tmp_path: Path):
        """The same tool_use id repeated across rows is one call."""
        main = _agent_tree(tmp_path, {"a": {"meta": {"agentType": "t"}, "tools": ["t1", "t1"]}})
        assert ca.load_session(main).agent_spends[0].tool_calls == 1

    def test_roster_carries_name_and_dominant_model(self, tmp_path: Path):
        """The sidecar name is kept beside the model that carried most of the agent's cost."""
        meta = {"agentType": "foundry:sw-engineer", "name": "impl-alpha", "description": "alpha fixes"}
        main = _agent_tree(tmp_path, {"a": {"meta": meta, "tools": ["t1"]}})
        spend = ca.load_session(main).agent_spends[0]
        assert (spend.name, spend.model) == ("impl-alpha", "claude-opus-5")

    @pytest.mark.parametrize(
        ("meta", "expected"),
        [
            pytest.param({"agentType": "foundry:sw-engineer"}, "foundry:sw-engineer", id="plain-spawn"),
            pytest.param(
                {"agentType": "review-lead", "spawnedAgentType": "foundry:challenger"},
                "foundry:challenger",
                id="named-teammate-reports-spawned-type",
            ),
            pytest.param({"agentType": "", "name": "x"}, "?", id="missing-type-placeholder"),
        ],
    )
    def test_agent_type_is_the_spawned_type(self, tmp_path: Path, meta: dict[str, str], expected: str):
        """The type column names the agent type, not the teammate name a named spawn records as ``agentType``."""
        main = _agent_tree(tmp_path, {"a": {"meta": meta, "tools": ["t1"]}})
        assert ca.load_session(main).agent_spends[0].agent_type == expected

    @pytest.mark.parametrize(
        ("name", "description", "tool_calls", "expected"),
        [
            pytest.param("impl-alpha", "alpha fixes", 10, [], id="plain"),
            pytest.param("impl-alpha", "alpha fixes", 61, ["long"], id="over-the-call-bound"),
            pytest.param("impl-alpha", "alpha fixes", 60, [], id="at-the-call-bound"),
            pytest.param("impl-beta", "fix dead link 404", 5, [], id="description-never-flags-link"),
            pytest.param("impl-parser-link4", "parser", 5, ["link"], id="chain-link-in-name"),
            pytest.param("challenge-alpha", "five items", 5, ["challenge"], id="challenge-chunk"),
            pytest.param("challenge-alpha-retry-x", "single item", 5, ["challenge-retry"], id="challenge-retry"),
            pytest.param("impl-beta-link3", "beta retry 9", 5, ["link"], id="impl-retry-is-not-challenge"),
            pytest.param("challenge-retry-logic", "five items", 5, ["challenge"], id="domain-slug-starting-with-retry"),
            pytest.param("challenge-net-retry-2", "single item", 5, ["challenge-retry"], id="retry-after-a-domain"),
            pytest.param("plan-review", "challenge the plan", 5, [], id="description-never-flags-challenge"),
            pytest.param("challenger-pass", "scan", 5, [], id="challenge-needs-the-dash"),
            pytest.param("unlinked", "hyperlink 2 words", 5, [], id="link-needs-terminal-suffix"),
            pytest.param(
                "challenge-link-1", "link docs chunk", 5, ["challenge"], id="domain-named-link-is-not-a-chain"
            ),
            pytest.param("impl-link-2", "link docs", 5, [], id="link-domain-group-is-not-a-chain"),
        ],
    )
    def test_agent_flags(self, name: str, description: str, tool_calls: int, expected: list[str]):
        """Flags mark long agents, chain links and challenge-phase spawns, with retries kept separate."""
        spend = ca.AgentSpend("t", description, 1, 1.0, name=name, tool_calls=tool_calls)
        assert ca.agent_flags(spend) == expected

    def test_session_detail_lists_agents_and_phase_split(self, tmp_path: Path):
        """The deep-dive prints one row per agent and a phase table that keeps challenge retries separate."""
        agents = {
            "a": {"meta": {"agentType": "foundry:sw-engineer", "name": "impl-alpha"}, "tools": ["t1"]},
            "b": {"meta": {"agentType": "foundry:sw-engineer", "name": "challenge-alpha"}, "tools": ["t2"]},
            "c": {"meta": {"agentType": "foundry:sw-engineer", "name": "challenge-alpha-retry-1"}, "tools": ["t3"]},
        }
        lines = ca.render_session_detail(ca.load_session(_agent_tree(tmp_path, agents)), top_n=3)
        text = "\n".join(lines)
        phase_rows = {
            line.split("|")[1].strip(): line for line in lines if line.startswith("| ") and "phase" not in line
        }
        assert "### Per-agent spend" in text
        assert "impl-alpha" in text
        assert "challenge-alpha-retry-1" in text
        assert "### Agent phases" in text
        assert "challenge-* retries" in phase_rows
        assert phase_rows["challenge-* retries"].split("|")[2].strip() == "1"

    def test_agent_row_cells_escape_pipes_and_line_breaks(self):
        """Sidecar free text with a pipe or newline stays inside its own table cell."""
        spend = ca.AgentSpend("foundry:x|y", "fix dead link 404 | pipes\nnext", 1, 1.0, name="", tool_calls=1)
        row = next(line for line in ca.render_agent_detail([spend]) if "pipes" in line)
        assert len(row.replace("\\|", "").split("|")) == 11
        assert "fix dead link 404 \\| pipes next" in row
        assert "`foundry:x\\|y`" in row

    def test_roster_carries_the_sidecar_effort(self, tmp_path: Path):
        """The effort a spawn recorded in its sidecar reaches the roster; a missing or non-string value stays empty."""
        agents = {
            "a": {"meta": {"agentType": "t", "name": "with", "effort": "high"}, "tools": ["t1"]},
            "b": {"meta": {"agentType": "t", "name": "without"}, "tools": ["t2"]},
            "c": {"meta": {"agentType": "t", "name": "odd", "effort": 3}, "tools": ["t3"]},
        }
        efforts = {s.name: s.effort for s in ca.load_session(_agent_tree(tmp_path, agents)).agent_spends}
        assert efforts == {"with": "high", "without": "", "odd": ""}

    def test_agent_table_shows_effort_and_a_dash_when_absent(self):
        """The effort column prints the recorded level, or a dash when the sidecar had none."""
        spends = [
            ca.AgentSpend("t", "d", 1, 2.0, name="set", effort="high"),
            ca.AgentSpend("t", "d", 1, 1.0, name="unset"),
        ]
        rows = [line.split("|") for line in ca.render_agent_detail(spends) if line.startswith(("| set", "| unset"))]
        assert {cells[1].strip(): cells[4].strip() for cells in rows} == {"set": "high", "unset": "-"}

    def test_agent_rows_beyond_the_limit_collapse_but_phases_count_all(self):
        """Rows past the limit fold into one overflow row with their count and cost; the phase table still sees them."""
        spends = [
            ca.AgentSpend("t", "d", 1, cost_usd, name=f"challenge-{key}", tool_calls=1)
            for key, cost_usd in (("a", 5.0), ("b", 3.0), ("c", 2.0))
        ]
        lines = ca.render_agent_detail(spends, limit=1)
        text = "\n".join(lines)
        header = next(line for line in lines if line.startswith("| agent"))
        assert next(line for line in lines if "more agents" in line).count("|") == header.count("|")
        assert "challenge-a" in text
        assert "challenge-b" not in text
        assert "… 2 more agents, $5.00" in text
        phase = next(line for line in text.splitlines() if line.startswith("| challenge-* spawns"))
        assert phase.split("|")[2].strip() == "3"

    def test_session_without_agents_prints_no_agent_sections(self, tmp_path: Path):
        """A session with no subagents prints neither per-agent table."""
        main = _write_jsonl(tmp_path / "projects" / "-slug-a" / "sid2.jsonl", [_usage_row("m1", output_tokens=1)])
        text = "\n".join(ca.render_session_detail(ca.load_session(main), top_n=3))
        assert "Per-agent spend" not in text
        assert "Agent phases" not in text


@pytest.fixture
def projects_root(tmp_path: Path) -> Path:
    """Return the isolated projects-root path for one CLI test."""
    return tmp_path / "projects"


@pytest.fixture
def window_end(monkeypatch: pytest.MonkeyPatch) -> float:
    """Freeze the CLI's measurement end after the in-window fixture calls."""
    end = ca.parse_ts("2025-01-01T00:01:00Z")
    monkeypatch.setattr(ca, "time", SimpleNamespace(time=lambda: end))
    return end


class TestWindowClipping:
    """A session older than the window prices only its in-window calls."""

    def _tree(self, tmp_path: Path) -> Path:
        """Write a session with one old and one recent main call, plus an old-only and a recent subagent."""
        project = tmp_path / "projects" / "-slug-a"
        main = _write_jsonl(
            project / "sid1.jsonl",
            [
                _usage_row("old", ts="2020-01-01T00:00:00Z", output_tokens=1_000_000),
                _usage_row("new", ts="2025-01-01T00:00:00Z", output_tokens=1_000_000),
            ],
        )
        for key, ts in (("old", "2020-01-01T00:00:00Z"), ("new", "2025-01-01T00:00:00Z")):
            _write_jsonl(
                project / "sid1" / "subagents" / f"agent-{key}.jsonl",
                [_usage_row(f"sub-{key}", ts=ts, sidechain=True, output_tokens=1_000_000)],
            )
        return main

    def test_cutoff_drops_older_main_and_subagent_calls(self, tmp_path: Path):
        """Only calls at or after the cutoff are priced; an agent with none left leaves the roster."""
        cutoff = ca.parse_ts("2025-01-01T00:00:00Z")
        session = ca.load_session(self._tree(tmp_path), cutoff)
        assert sorted(c.message_id for c in session.calls) == ["new", "sub-new"]
        assert len(session.agent_spends) == 1

    def test_no_cutoff_keeps_the_whole_session(self, tmp_path: Path):
        """Without a cutoff every call is kept, as the ``--session-id`` deep-dive needs."""
        session = ca.load_session(self._tree(tmp_path))
        assert len(session.calls) == 4
        assert len(session.agent_spends) == 2

    def test_row_without_timestamp_is_kept(self, tmp_path: Path):
        """A call with no valid timestamp cannot be placed outside the window, so it stays."""
        row = _usage_row("m1", output_tokens=5)
        del row["timestamp"]
        path = _write_jsonl(tmp_path / "s.jsonl", [row])
        assert [c.message_id for c in ca.load_session(path, 1e12).calls] == ["m1"]

    def test_window_report_prices_only_in_window_spend(self, tmp_path: Path, projects_root: Path, window_end: float):
        """The reported bounds cover only the usage counted for dollars and tokens."""
        main = self._tree(tmp_path)
        _write_jsonl(
            main.parent / "sid1" / "subagents" / "agent-later.jsonl",
            [_usage_row("sub-later", ts="2025-01-01T00:01:00Z", sidechain=True, output_tokens=1_000_000)],
        )
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--since", "1h", "--output", str(out)])
        assert rc == 0
        lines = out.read_text(encoding="utf-8").splitlines()
        assert f"Cost window (UTC epoch seconds): {window_end - 3600} to {window_end}" in lines
        assert "**Window total: $50.00** across all 1 session(s) above." in lines
        assert "**Total tokens: 2,000,000**" in lines

    def test_window_report_keeps_an_active_subagent_of_an_old_parent(
        self, tmp_path: Path, projects_root: Path, window_end: float
    ) -> None:
        """A recent subagent keeps the session in the window even when its parent and other agents are old."""
        main = _write_jsonl(
            projects_root / "-slug-a" / "sid1.jsonl",
            [_usage_row("old-main", ts="2020-01-01T00:00:00Z", output_tokens=100)],
        )
        subagents = main.parent / main.stem / "subagents"
        old = _write_jsonl(
            subagents / "agent-a-old.jsonl",
            [_usage_row("old-side", ts="2020-01-01T00:00:00Z", sidechain=True, output_tokens=200)],
        )
        recent = _write_jsonl(
            subagents / "agent-z-recent.jsonl",
            [_usage_row("recent-side", ts="2025-01-01T00:00:00Z", sidechain=True, output_tokens=1_000_000)],
        )
        os.utime(main, (window_end - 7200, window_end - 7200))
        os.utime(old, (window_end - 7200, window_end - 7200))
        os.utime(recent, (window_end - 60, window_end - 60))

        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--since", "1h", "--output", str(out)]) == 0
        lines = out.read_text(encoding="utf-8").splitlines()
        assert "**Window total: $25.00** across all 1 session(s) above." in lines
        assert "**Total tokens: 1,000,000**" in lines


class TestCostByClass:
    """Dollars split by token class, main loop versus subagents."""

    def test_parts_sum_to_cost(self):
        """The class split is a partition of ``cost()``."""
        usage = {
            "input_tokens": 1000,
            "output_tokens": 2000,
            "cache_read_input_tokens": 30_000,
            "cache_creation_input_tokens": 9000,
            "cache_creation": {"ephemeral_5m_input_tokens": 4000, "ephemeral_1h_input_tokens": 5000},
        }
        parts = ca.cost_parts(usage, "claude-opus-5-5")
        assert sum(parts.values()) == pytest.approx(ca.cost(usage, "claude-opus-5-5"))
        assert parts["write_5m"] > 0
        assert parts["write_1h"] > parts["write_5m"] * 5 / 4 * 0.99

    def test_report_lists_every_class_with_scope_split(self, tmp_path: Path, projects_root: Path):
        """The section names each token class and keeps main and subagent dollars apart."""
        _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", [_usage_row("m1", output_tokens=1_000_000)])
        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--session-id", "sid1", "--output", str(out)]) == 0
        body = out.read_text(encoding="utf-8")
        assert "### Cost by token class" in body
        rows = {line.split("|")[1].strip(): line for line in body.splitlines() if line.startswith("| ")}
        assert all(name in rows for name in ca.COST_CLASSES)
        assert rows["output"].split("|")[2].strip() == "$25.00"
        assert rows["output"].split("|")[3].strip() == "$0.00"


class TestSubagentWriteSplit:
    """5-minute cache-write dollars, first-call prefix versus later rewrites, per agent type."""

    def test_first_call_prefix_is_separated_from_rewrites(self, tmp_path: Path):
        """An agent's first call is its prefix; its second call's write counts as a rewrite."""
        project = tmp_path / "projects" / "-slug-a"
        main = _write_jsonl(project / "sid1.jsonl", [_usage_row("main1", output_tokens=1)])
        rows = [
            _usage_row("a1", sidechain=True, cache_creation_input_tokens=1_000_000),
            _usage_row("a2", sidechain=True, cache_creation_input_tokens=3_000_000),
        ]
        _write_jsonl(project / "sid1" / "subagents" / "agent-x.jsonl", rows)
        (project / "sid1" / "subagents" / "agent-x.meta.json").write_text(json.dumps({"agentType": "t"}), "utf-8")
        spend = ca.load_session(main).agent_spends[0]
        assert spend.write_5m_usd == pytest.approx(4 * spend.first_write_5m_usd)
        table = "\n".join(ca.render_subagent_writes([spend]))
        assert "| `t` | 1 |" in table

    def test_no_5m_writes_renders_nothing(self):
        """Agents that wrote no 5-minute cache add no table."""
        assert ca.render_subagent_writes([ca.AgentSpend("t", "d", 1, 1.0)]) == []


class TestRebuildCause:
    """Main-loop cache rebuilds named by cause, in precedence order."""

    @staticmethod
    def _call(message_id: str, ts: float, *, read: int = 0, write: int = 0, model: str = "claude-opus-5") -> ca.Call:
        """Build a main-loop call with the given cache counters."""
        usage = {"cache_read_input_tokens": read, "cache_creation_input_tokens": write}
        return ca.Call(message_id, model, usage, ts=ts)

    @pytest.mark.parametrize(
        ("prev", "call", "expected"),
        [
            pytest.param((0, 300_000, 0, "o"), (60, 0, 100_000, "o"), "compaction", id="prompt-fell-below-70pct"),
            pytest.param((0, 100_000, 0, "o"), (60, 0, 100_000, "s"), "model switch", id="other-model"),
            pytest.param((0, 100_000, 0, "o"), (7_200, 0, 100_000, "o"), "idle over 1h", id="gap-past-ttl"),
            pytest.param((0, 100_000, 0, "o"), (600, 0, 100_000, "o"), "other", id="rebuild-without-cause"),
            pytest.param((0, 100_000, 0, "o"), (7_200, 90_000, 10_000, "o"), None, id="mostly-read-is-warm"),
            pytest.param((0, 10_000, 0, "o"), (7_200, 0, 10_000, "o"), None, id="small-prompt-ignored"),
        ],
    )
    def test_cause_precedence(self, prev: tuple, call: tuple, expected: str | None):
        """Compaction beats model switch beats idle gap; warm or small prompts are not rebuilds."""
        names = {"o": "claude-opus-5", "s": "claude-sonnet-5"}
        before = self._call("a", prev[0], read=prev[1], write=prev[2], model=names[prev[3]])
        after = self._call("b", call[0], read=call[1], write=call[2], model=names[call[3]])
        assert ca.rebuild_cause(before, after) == expected

    def test_first_in_window_call_uses_the_pre_window_lead(self, tmp_path: Path):
        """A rebuild right after a long idle gap that straddles the cutoff is still attributed to the gap."""
        main = _write_jsonl(
            tmp_path / "s.jsonl",
            [
                _usage_row("old", ts="2020-01-01T00:00:00Z", cache_read_input_tokens=100_000),
                _usage_row("new", ts="2030-01-01T00:00:00Z", cache_creation_input_tokens=100_000),
            ],
        )
        session = ca.load_session(main, ca.parse_ts("2025-01-01T00:00:00Z"))
        assert session.lead is not None
        rows, spend = ca.rebuild_breakdown([session])
        assert rows["idle over 1h"].rebuilds == 1
        assert rows["idle over 1h"].write_usd > 0
        assert spend >= rows["idle over 1h"].write_usd

    def test_without_a_predecessor_nothing_is_attributed(self, tmp_path: Path):
        """A session's very first call has no predecessor, so it is not called a rebuild."""
        main = _write_jsonl(tmp_path / "s.jsonl", [_usage_row("m1", cache_creation_input_tokens=100_000)])
        rows, _ = ca.rebuild_breakdown([ca.load_session(main)])
        assert sum(row.rebuilds for row in rows.values()) == 0
        assert ca.render_rebuild_causes([ca.load_session(main)]) == []

    @pytest.mark.parametrize(
        ("cutoff", "model", "output"),
        [
            pytest.param(0.0, "<synthetic>", 0, id="synthetic-inside-window"),
            pytest.param(3_000.0, "<synthetic>", 0, id="synthetic-before-window"),
            pytest.param(0.0, "claude-sonnet-5", 100, id="output-only-inside-window"),
            pytest.param(3_000.0, "claude-sonnet-5", 100, id="output-only-before-window"),
        ],
    )
    def test_cache_rebuild_skips_requests_without_prompt(self, tmp_path: Path, cutoff: float, model: str, output: int):
        """Rows without prompt tokens cannot replace the preceding cache-bearing request."""
        main = _write_jsonl(
            tmp_path / "s.jsonl",
            [
                _usage_row("warm", ts="1970-01-01T00:00:01Z", cache_read_input_tokens=100_000),
                _usage_row("unrelated", ts="1970-01-01T00:45:00Z", model=model, output_tokens=output),
                _usage_row("rebuild", ts="1970-01-01T01:00:02Z", cache_creation_input_tokens=100_000),
            ],
        )
        rows, _ = ca.rebuild_breakdown([ca.load_session(main, cutoff)])
        assert rows["idle over 1h"].rebuilds == 1
        assert rows["model switch"].rebuilds == 0

    def test_window_report_lists_the_causes(self, tmp_path: Path, projects_root: Path, window_end: float):
        """The window report carries the rebuild-cause table when a rebuild occurred."""
        _write_jsonl(
            projects_root / "-slug-a" / "sid1.jsonl",
            [
                _usage_row("old", ts="2024-12-31T00:00:00Z", cache_read_input_tokens=100_000),
                _usage_row("new", ts="2025-01-01T00:00:00Z", cache_creation_input_tokens=100_000),
            ],
        )
        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--since", "1h", "--output", str(out)]) == 0
        body = out.read_text(encoding="utf-8")
        assert "### Main-loop cache rebuilds by cause" in body
        assert "| idle over 1h | 1 |" in body


class TestMainCli:
    """The CLI entry point: session-id drill-down and window ranking."""

    def test_session_mode_writes_detail_report(self, tmp_path: Path, projects_root: Path, capsys):
        """Render the single-session deep-dive section."""
        calls = [_usage_row("m1", input_tokens=1, output_tokens=100, cache_read_input_tokens=2_000)]
        main = _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", calls + calls)
        _write_jsonl(
            main.parent / main.stem / "subagents" / "agent-one.jsonl",
            [_usage_row("sub", sidechain=True, cache_creation_input_tokens=300)],
        )
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--session-id", "sid1", "--output", str(out)])
        assert rc == 0
        assert str(out) in capsys.readouterr().out
        body = out.read_text(encoding="utf-8")
        assert "## Tokens & cost" in body
        assert "Session `sid1`" in body
        assert "Cost session (UTC epoch seconds): 1893456000.0 to 1893456000.0" in body.splitlines()
        assert "**Total tokens: 2,401**" in body

    def test_session_mode_cost_bounds_span_the_parent_and_subagents(self, tmp_path: Path, projects_root: Path) -> None:
        """Whole-session cost bounds include transcript rows on both sides of the main call."""
        main = _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", [_usage_row("main", output_tokens=5)])
        subagents = main.parent / main.stem / "subagents"
        _write_jsonl(
            subagents / "agent-one.jsonl",
            [
                {"timestamp": "2029-12-31T23:59:58Z"},
                _usage_row("side", ts="2030-01-01T00:00:05Z", sidechain=True, output_tokens=7),
            ],
        )
        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--session-id", "sid1", "--output", str(out)]) == 0
        lines = out.read_text(encoding="utf-8").splitlines()
        assert "Cost session (UTC epoch seconds): 1893455998.0 to 1893456005.0" in lines
        assert "**Total tokens: 12**" in lines

    @pytest.mark.parametrize("sidechain", [True, False])
    def test_session_mode_qualifies_undated_usage(self, tmp_path: Path, projects_root: Path, sidechain: bool) -> None:
        """Whole-session totals with undated main or subagent usage cannot certify their bounds."""
        main = _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", [_usage_row("dated", output_tokens=5)])
        scope = main.parent / main.stem / "subagents" / "agent-one.jsonl" if sidechain else main
        scope.parent.mkdir(parents=True, exist_ok=True)
        row = _usage_row("undated", ts="", sidechain=sidechain, output_tokens=7)
        with scope.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--session-id", "sid1", "--output", str(out)]) == 0
        body = out.read_text(encoding="utf-8")
        assert "**Total tokens: 12**" in body
        assert "Cost session (UTC epoch seconds):" not in body
        assert "usage has no timestamp" in body

    def test_session_mode_unknown_id_returns_1(self, tmp_path: Path, projects_root: Path, capsys):
        """An unmatched ``--session-id`` exits 1 with a stderr message, no report written."""
        _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", [_usage_row("m1", output_tokens=100)])
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--session-id", "does-not-exist", "--output", str(out)])
        assert rc == 1
        assert "no session matching" in capsys.readouterr().err
        assert not out.exists()

    def test_window_mode_ranks_sessions_by_cost(self, tmp_path: Path, projects_root: Path, capsys, window_end: float):
        """Default (no ``--session-id``) mode ranks every session in the window by cost."""
        ts = "2025-01-01T00:00:00Z"
        _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", [_usage_row("m1", ts=ts, output_tokens=100)])
        _write_jsonl(projects_root / "-slug-b" / "sid2.jsonl", [_usage_row("m2", ts=ts, output_tokens=1)])
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--since", "30d", "--output", str(out)])
        assert rc == 0
        assert str(out) in capsys.readouterr().out
        body = out.read_text(encoding="utf-8")
        assert "Sessions ranked by cost" in body
        assert "sid1" in body
        assert "sid2" in body

    def test_window_mode_qualifies_undated_usage(self, tmp_path: Path, projects_root: Path, window_end: float):
        """A report can describe retained undated usage but cannot certify the interval of those totals."""
        rows = [_usage_row("dated", ts="2025-01-01T00:00:00Z", output_tokens=5), _usage_row("undated", output_tokens=7)]
        del rows[1]["timestamp"]
        _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", rows)
        out = tmp_path / "cost.md"
        assert ca.main(["--projects-root", str(projects_root), "--since", "1h", "--output", str(out)]) == 0
        body = out.read_text(encoding="utf-8")
        assert "**Total tokens: 12**" in body
        assert "Cost window (UTC epoch seconds):" not in body
        assert "usage has no timestamp" in body

    def test_window_mode_empty_returns_1(self, tmp_path: Path, projects_root: Path, capsys):
        """No sessions with usage in the projects root exits 1 with a stderr message."""
        projects_root.mkdir(parents=True)
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--since", "1h", "--output", str(out)])
        assert rc == 1
        assert "no sessions" in capsys.readouterr().err

    def test_unpriced_model_warns_once_and_stays_in_report(self, tmp_path: Path, projects_root: Path, capsys):
        """A future model id prints one stderr warning and still lands in its family's row with a nonzero cost.

        Two calls of the same unpriced id must not repeat the warning; the report must not lose the spend.
        """
        rows = [_usage_row(m, model="claude-opus-6", output_tokens=1_000) for m in ("m1", "m2")]
        _write_jsonl(projects_root / "-slug-a" / "sid1.jsonl", rows)
        out = tmp_path / "cost.md"
        rc = ca.main(["--projects-root", str(projects_root), "--session-id", "sid1", "--output", str(out)])
        err = capsys.readouterr().err
        assert rc == 0
        assert err.count("warning: no list price for model 'claude-opus-6'") == 1
        assert "newest known opus (opus-5.5)" in err
        assert "| main | opus | 0 | 2,000 |" in out.read_text(encoding="utf-8")


def _advisor_row(message_id: str, *, ts: str = "2030-01-01T00:00:00Z", sidechain: bool = False) -> dict:
    """Build a row whose call consulted the advisor: two own passes around one advisor pass.

    Examples:
        >>> len(_advisor_row("m1")["message"]["usage"]["iterations"])
        3
    """
    own = {"type": "message", "cache_read_input_tokens": 100_000}
    advisor = {"type": "advisor_message", "model": "claude-fable-5-1", "input_tokens": 100_000, "output_tokens": 1_000}
    return _usage_row(
        message_id,
        ts=ts,
        sidechain=sidechain,
        model="claude-sonnet-5-5",
        cache_read_input_tokens=200_000,
        iterations=[own, advisor, own],
    )


class TestAdvisorIterations:
    """An advisor pass is billed spend that top-level usage omits, and top-level prompt counters sum both own passes."""

    def test_advisor_pass_is_priced_at_its_own_model(self, tmp_path: Path):
        """Session cost adds the advisor tokens at the advisor model's rate."""
        session = ca.load_session(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1")]))
        # sonnet-5.5 reads 200k at $0.10/M; fable-5.1 takes 100k input at $10/M and 1k output at $50/M
        assert session.total_cost == pytest.approx(0.02 + 1.0 + 0.05)

    def test_context_is_the_last_own_pass_not_the_sum(self, tmp_path: Path):
        """The conversation held 100k tokens, although top-level counters say 200k."""
        calls, _, _, _ = ca._parse_rows(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1")]))
        assert ca.context_tokens(calls["m1"].usage) == 100_000

    def test_next_call_is_not_read_as_a_compaction(self, tmp_path: Path):
        """A rebuild after an advisor call at unchanged size is not attributed to compaction."""
        rebuilt = _usage_row("m2", model="claude-sonnet-5-5", cache_creation_input_tokens=101_000)
        calls, _, _, _ = ca._parse_rows(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1"), rebuilt]))
        assert ca.rebuild_cause(calls["m1"], calls["m2"]) == "other"

    def test_agent_spend_includes_advisor_cost_but_keeps_agent_model(self, tmp_path: Path):
        """The dearer advisor pass raises the agent's cost without relabelling its model or call count."""
        main = _write_jsonl(tmp_path / "s1.jsonl", [_usage_row("m0", output_tokens=1)])
        _write_jsonl(tmp_path / "s1" / "subagents" / "agent-a.jsonl", [_advisor_row("a1", sidechain=True)])
        (spend,) = ca.load_session(main).agent_spends
        assert (spend.model, spend.calls, spend.cost_usd) == ("claude-sonnet-5-5", 1, pytest.approx(1.07))

    def test_session_report_names_advisor_spend(self, tmp_path: Path):
        """The session report states advisor calls and cost on their own line."""
        session = ca.load_session(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1")]))
        report = "\n".join(ca.render_session_detail(session, top_n=3))
        assert "Advisor: 1 call(s), $1.05" in report

    def test_malformed_iteration_counter_rejects_the_row(self):
        """A non-integer advisor counter is a malformed row, like any other counter."""
        row = {"message": {"usage": {"iterations": [{"type": "advisor_message", "input_tokens": "1"}]}}}
        assert ca.row_shape_error(row) == "usage counters must be non-negative integers"


def _passes_usage(first: dict, last: dict) -> dict:
    """Build the usage of an advisor-consulting call from its two own passes; top-level counters are their sum.

    Examples:
        >>> _passes_usage({"output_tokens": 1}, {"output_tokens": 2})["output_tokens"]
        3
    """
    total = {key: first.get(key, 0) + last.get(key, 0) for key in {*first, *last}}
    passes = [{"type": "message", **first}, {"type": "advisor_message"}, {"type": "message", **last}]
    return {**total, "iterations": passes}


class TestAdvisorTwoPassFacts:
    """Per-request facts come from one pass, never from the two-pass sum."""

    def test_cold_first_pass_is_still_a_cold_start_and_a_rebuild(self):
        """The second pass reading the fresh cache must not hide that the call began cold."""
        warm = ca.Call("a", "claude-sonnet-5-5", {"cache_read_input_tokens": 100_000}, ts=0.0)
        usage = _passes_usage({"cache_creation_input_tokens": 100_000}, {"cache_read_input_tokens": 101_000})
        cold = ca.Call("b", "claude-sonnet-5-5", usage, ts=7_200.0)
        assert (ca.cold_start_share([cold]), ca.rebuild_cause(warm, cold)) == (1.0, "idle over 1h")

    def test_post_call_size_counts_the_last_pass_only(self):
        """The first pass's output already sits in the last pass's prompt."""
        first = {"cache_read_input_tokens": 100, "output_tokens": 10}
        last = {"cache_read_input_tokens": 150, "output_tokens": 5}
        assert ca.post_call_tokens(_passes_usage(first, last)) == 155

    def test_haiku_price_band_follows_one_request_not_the_sum(self):
        """Two 60k passes stay in the short-prompt band."""
        usage = _passes_usage({"input_tokens": 60_000}, {"input_tokens": 60_000})
        assert ca.cost(usage, "claude-haiku-5-5") == pytest.approx(0.012)
        assert sum(ca.cost_parts(usage, "claude-haiku-5-5").values()) == pytest.approx(0.012)

    def test_session_report_counts_and_ranks_conversation_calls_only(self, tmp_path: Path):
        """Advisor passes are neither extra calls nor rows in the rebuild ranking."""
        session = ca.load_session(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1")]))
        report = ca.render_session_detail(session, top_n=5)
        assert any("across 1 deduplicated calls" in line for line in report)
        start = report.index("| cache_write | cache_read | output | tools |")
        assert sum(line.startswith("| ") for line in report[start + 2 :]) == 1


class TestPassNormalisationAndAttribution:
    """Passes are cleaned leaf data; price band and rebuild size belong to one request."""

    def test_each_pass_is_priced_in_its_own_haiku_band(self):
        """A 90k pass stays in the short band although the other pass is long."""
        usage = _passes_usage({"input_tokens": 90_000}, {"input_tokens": 110_000})
        assert ca.cost(usage, "claude-haiku-5-5") == pytest.approx(0.009 + 0.055)

    @pytest.mark.parametrize(
        "iterations",
        [
            pytest.param([{"type": "message", "cache_read_input_tokens": None}], id="null-own-counter"),
            pytest.param(
                [{"type": "message", "input_tokens": 1}, {"type": "advisor_message", "iterations": [None]}],
                id="nested-advisor-iterations",
            ),
        ],
    )
    def test_accepted_pass_fields_never_crash_a_report(self, tmp_path: Path, iterations: list):
        """Whatever validation accepts inside a pass, the report renders."""
        path = _write_jsonl(tmp_path / "s1.jsonl", [_usage_row("m1", input_tokens=1, iterations=iterations)])
        assert ca.render_session_detail(ca.load_session(path), top_n=3)

    def test_rebuild_size_and_dollars_ignore_the_later_pass_write(self):
        """Only the opening request rebuilt the cache; the later write is ordinary growth."""
        usage = _passes_usage({"cache_creation_input_tokens": 100_000}, {"cache_creation_input_tokens": 15_000})
        warm = ca.Call("a", "claude-sonnet-5-5", {"cache_read_input_tokens": 100_000}, ts=1.0)
        cold = ca.Call("b", "claude-sonnet-5-5", usage, ts=7_200.0)
        rows, _ = ca.rebuild_breakdown([ca.Session(Path("s"), [warm, cold], {}, [], 1.0, 7_200.0)])
        assert rows["idle over 1h"].write_usd == pytest.approx(0.25)
        assert ca.cold_start_share([cold]) == pytest.approx(100 / 115)

    def test_message_id_shaped_like_an_advisor_key_keeps_both_calls(self, tmp_path: Path):
        """A transcript id can never replace, or be replaced by, a synthetic advisor entry."""
        rows = [_advisor_row("m1"), _usage_row("m1#advisor1", output_tokens=7)]
        calls, _, _, _ = ca._parse_rows(_write_jsonl(tmp_path / "s1.jsonl", rows))
        assert sorted((c.advisor, c.output) for c in calls.values()) == [(False, 0), (False, 7), (True, 1_000)]

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param([], id="advisor-only"),
            pytest.param([{"type": []}], id="unreadable-type"),
            pytest.param([{"input_tokens": 1}], id="no-type"),
        ],
    )
    def test_advisor_pass_without_a_message_pass_is_rejected(self, other: list):
        """No request of this conversation is recorded, so the row never reaches a reader as a turn."""
        passes = [{"type": "advisor_message", "input_tokens": 5}, *other]
        row = {"message": {"usage": {"iterations": passes}}}
        assert ca.row_shape_error(row) == "usage.iterations holds an advisor pass without a message pass"

    def test_lone_pass_never_disagrees_with_the_billed_counters(self):
        """With one request there is one source: the top-level counters, for price and for rebuild facts."""
        usage = {"input_tokens": 110_000, "iterations": [{"type": "message", "input_tokens": 90_000}]}
        assert ca.cost(ca.opening_usage(usage), "claude-haiku-5-5") == ca.cost(usage, "claude-haiku-5-5")
        assert ca.context_tokens(usage) == 110_000

    def test_pass_without_a_prompt_never_reads_as_an_empty_conversation(self):
        """An incomplete breakdown falls back to the top-level counters."""
        passes = [{"type": "message", "input_tokens": 200_000}, {"type": "message", "output_tokens": 5}]
        assert ca.context_tokens({"input_tokens": 200_000, "iterations": passes}) == 200_000

    def test_passes_that_do_not_add_up_to_the_billed_counters_are_not_used(self):
        """Price and token columns must come from one source."""
        passes = [{"type": "message", "input_tokens": 10_000}, {"type": "message", "input_tokens": 10_000}]
        usage = {"input_tokens": 20_000, "cache_read_input_tokens": 160_000, "iterations": passes}
        assert ca.context_tokens(usage) == 180_000

    @pytest.mark.parametrize(
        ("billed", "first_pass"),
        [
            pytest.param({"cache_creation": {"ephemeral_1h_input_tokens": 100}}, {}, id="split-only-on-the-bill"),
            pytest.param({}, {"cache_creation": {"ephemeral_1h_input_tokens": 100}}, id="split-only-on-a-pass"),
        ],
    )
    def test_passes_that_disagree_on_cache_lifetime_are_not_used(self, billed: dict, first_pass: dict):
        """Every priced quantity must match the bill, or the bill alone is priced."""
        top = {"input_tokens": 2, "cache_creation_input_tokens": 100, **billed}
        own = {"type": "message", "input_tokens": 1, "cache_creation_input_tokens": 100, **first_pass}
        usage = {**top, "iterations": [own, {"type": "message", "input_tokens": 1}]}
        assert ca.cost(usage, "claude-opus-5-5") == ca.cost(top, "claude-opus-5-5")

    def test_cost_without_iterations_keeps_its_exact_value(self):
        """Dividing once keeps half-cent amounts printing as they did."""
        assert ca.cost({"input_tokens": 30, "output_tokens": 744}, "claude-opus-5-5") == 0.015

    def test_rebuild_ranking_row_describes_one_request(self, tmp_path: Path):
        """Write, read and output in the row all come from the opening request."""
        usage = _passes_usage(
            {"cache_creation_input_tokens": 100, "output_tokens": 7},
            {"cache_read_input_tokens": 100, "output_tokens": 9},
        )
        session = ca.load_session(_write_jsonl(tmp_path / "s1.jsonl", [_usage_row("m1", **usage)]))
        assert "| 100 | 0 | 7 | - |" in ca.render_session_detail(session, top_n=3)

    def test_fable_5_2_has_its_own_list_price(self):
        """The advisor model is priced from its own entry, not the dearer 5.1 one."""
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000}
        assert ca.price_key("claude-fable-5-2") == "fable-5.2"
        assert ca.cost(usage, "claude-fable-5-2") == pytest.approx(8.0 + 40.0 + 0.20)

    def test_totals_line_leaves_advisor_tokens_to_the_advisor_line(self, tmp_path: Path):
        """The totals printed beside the call count cover those calls."""
        session = ca.load_session(_write_jsonl(tmp_path / "s1.jsonl", [_advisor_row("m1")]))
        report = "\n".join(ca.render_session_detail(session, top_n=3))
        assert "output 0 tok across 1 deduplicated calls" in report
