"""Unit tests for SentryAgentGuard guardrails (circuit breaker, dedupe, compaction)."""

from sentry_agent_guard.guardrails import (
    ContextCompactor,
    PromptHistoryManager,
    ToolCircuitBreaker,
    canonical_tool_fingerprint,
    estimate_tokens,
)
from sentry_agent_guard.tools import BountyTriageToolkit


def test_canonical_fingerprint_is_order_and_whitespace_insensitive() -> None:
    fp1 = canonical_tool_fingerprint(" fetch_program_metadata ", {"b": "2 ", "a": "1"})
    fp2 = canonical_tool_fingerprint("FETCH_PROGRAM_METADATA", {"a": "1", "b": "2"})
    assert fp1 == fp2


def test_circuit_breaker_trips_on_repeated_failure() -> None:
    cb = ToolCircuitBreaker(max_consecutive_failures=1, max_identical_calls=1)
    args = {"tag": "sentrychallenge", "page": 1}

    first = cb.check("fetch_live_submissions_feed", args)
    assert first.allowed is True

    cb.record_failure("fetch_live_submissions_feed", args, "HTTP 429")
    second = cb.check("fetch_live_submissions_feed", args)
    assert second.allowed is False
    assert second.reason == "circuit_open_repeated_failure"
    assert second.fallback_payload is not None
    assert second.fallback_payload["status"] == "circuit_open"


def test_circuit_breaker_deduplicates_identical_success_calls() -> None:
    cb = ToolCircuitBreaker(max_consecutive_failures=1, max_identical_calls=1)
    args = {"program_id": "sentry-2026-12-02"}

    assert cb.check("fetch_program_metadata", args).allowed is True
    cb.record_success("fetch_program_metadata", args, {"title": "Sentry Challenge"})

    repeat = cb.check("fetch_program_metadata", args)
    assert repeat.allowed is False
    assert repeat.reason == "semantic_dedup_cache_hit"
    assert repeat.fallback_payload is not None
    assert repeat.fallback_payload["cached_result"]["title"] == "Sentry Challenge"


def test_context_compactor_eliminates_html_and_boilerplate_bloat() -> None:
    toolkit = BountyTriageToolkit(simulate_latency=False)
    raw = toolkit.fetch_program_metadata("sentry-2026-12-02")
    raw_tokens = estimate_tokens(raw)

    compactor = ContextCompactor(max_tool_output_tokens=220)
    compacted, stats = compactor.compact(raw)

    assert "raw_html" not in compacted
    assert "navigation_links" not in compacted
    assert "sidebar_widgets" not in compacted
    assert compacted["prize_pool_usd"] == 3000
    assert stats["compacted_tokens"] <= 220
    assert stats["reduction_pct"] >= 85.0
    assert raw_tokens > 1500


def test_prompt_history_manager_sliding_window() -> None:
    mgr = PromptHistoryManager("sys", "goal", max_turns=2)
    for i in range(5):
        mgr.add_message("tool", {"step": i})

    msgs = mgr.build_messages()
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "user"
    assert "earlier steps summarized" in msgs[2]["content"]
    assert len(msgs) == 5  # system + user + summary + last 2 turns
