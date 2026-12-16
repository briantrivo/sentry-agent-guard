"""Integration tests verifying real sentry-sdk (>=3.1.0) GenAI span emission and attributes."""

from sentry_sdk.consts import OP, SPANDATA

from sentry_agent_guard import BountyTriageAgent, GuardConfig, SentryGuardTelemetry


def test_real_sentry_sdk_emits_genai_span_hierarchy_and_attributes() -> None:
    config = GuardConfig()
    telemetry = SentryGuardTelemetry(config=config)
    telemetry.init_sentry(dsn="")

    agent = BountyTriageAgent(telemetry=telemetry, config=config, simulate_latency=False)
    result = agent.run(mode="optimized", conversation_id="conv_test_telemetry")

    assert result.verdict["decision"] == "GO"
    assert len(telemetry.transport.envelopes) >= 1

    spans = result.summary.spans
    assert len(spans) >= 7

    root_spans = [s for s in spans if s.is_segment]
    assert len(root_spans) == 1
    root = root_spans[0]
    assert root.op == OP.GEN_AI_INVOKE_AGENT
    assert root.attributes[SPANDATA.GEN_AI_OPERATION_NAME] == "invoke_agent"
    assert root.attributes[SPANDATA.GEN_AI_AGENT_NAME] == config.agent_name
    assert root.attributes[SPANDATA.GEN_AI_CONVERSATION_ID] == "conv_test_telemetry"

    chat_spans = [s for s in spans if s.op == OP.GEN_AI_CHAT]
    assert len(chat_spans) >= 3
    for cs in chat_spans:
        assert cs.parent_span_id == root.span_id
        assert cs.attributes[SPANDATA.GEN_AI_USAGE_INPUT_TOKENS] > 0
        assert cs.attributes[SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS] > 0
        assert cs.attributes[SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS] == (
            cs.attributes[SPANDATA.GEN_AI_USAGE_INPUT_TOKENS]
            + cs.attributes[SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS]
        )
        assert "guard.estimated_cost_usd" in cs.attributes

    tool_spans = [s for s in spans if s.op == OP.GEN_AI_EXECUTE_TOOL]
    assert len(tool_spans) >= 3
    for ts in tool_spans:
        assert ts.parent_span_id == root.span_id
        assert ts.attributes[SPANDATA.GEN_AI_TOOL_NAME]


def test_optimized_mode_attributes_tool_errors_while_buggy_swallows_them() -> None:
    config = GuardConfig()
    telemetry = SentryGuardTelemetry(config=config)
    telemetry.init_sentry(dsn="")
    agent = BountyTriageAgent(telemetry=telemetry, config=config, simulate_latency=False)

    buggy = agent.run(mode="buggy", conversation_id="conv_err_buggy")
    opt = agent.run(mode="optimized", conversation_id="conv_err_opt")

    # Buggy mode fails to set SpanStatus.ERROR on the 5 failing feed calls
    buggy_feed_spans = [
        s for s in buggy.summary.spans if s.tool_name == "fetch_live_submissions_feed"
    ]
    assert len(buggy_feed_spans) == 5
    assert all(s.status == "ok" for s in buggy_feed_spans)
    assert all(s.attributes.get("guard.error_attributed") is False for s in buggy_feed_spans)

    # Optimized mode executes once with SpanStatus.ERROR and then trips circuit breaker
    opt_feed_spans = [
        s for s in opt.summary.spans if s.tool_name == "fetch_live_submissions_feed"
    ]
    assert len(opt_feed_spans) == 2
    assert opt_feed_spans[0].status == "error"
    assert opt_feed_spans[0].attributes.get("error.type") == "RateLimitError"
    assert opt_feed_spans[1].attributes.get("guard.circuit_breaker.tripped") is True
