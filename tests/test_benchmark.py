"""End-to-end A/B benchmark assertions verifying >75% token reduction and loop prevention."""

from sentry_agent_guard import BountyTriageAgent, GuardConfig, SentryGuardTelemetry


def test_optimized_agent_cuts_tokens_over_75_percent_and_prevents_retry_loops() -> None:
    config = GuardConfig()
    telemetry = SentryGuardTelemetry(config=config)
    telemetry.init_sentry(dsn="")
    agent = BountyTriageAgent(telemetry=telemetry, config=config, simulate_latency=True)

    buggy = agent.run(mode="buggy", conversation_id="conv_ab_buggy")
    opt = agent.run(mode="optimized", conversation_id="conv_ab_opt")

    assert buggy.verdict["decision"] == opt.verdict["decision"] == "GO"
    assert buggy.verdict["verdict"] == opt.verdict["verdict"] == "HIGH_PRIORITY_BUILD"

    token_reduction_pct = (
        (buggy.summary.total_tokens - opt.summary.total_tokens) / buggy.summary.total_tokens
    ) * 100.0
    assert token_reduction_pct > 75.0, f"Expected >75% token reduction, got {token_reduction_pct:.2f}%"

    assert opt.summary.total_spans < buggy.summary.total_spans
    assert opt.summary.chat_spans < buggy.summary.chat_spans
    assert opt.summary.circuit_breaker_trips == 1
    assert opt.summary.token_bloat_spans == 0
    assert buggy.summary.token_bloat_spans > 0
    assert opt.summary.estimated_cost_usd < buggy.summary.estimated_cost_usd
    assert opt.summary.duration_ms < buggy.summary.duration_ms
