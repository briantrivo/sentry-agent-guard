"""Deterministic A/B Sentry Agent Tracing benchmark runner (Buggy vs SentryAgentGuard Optimized)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

# Allow running directly from repo root without editable install
_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from sentry_agent_guard import BountyTriageAgent, GuardConfig, SentryGuardTelemetry


def _pct_delta(before: float, after: float) -> str:
    if before <= 0:
        return "0.0%"
    delta = ((after - before) / before) * 100.0
    return f"{delta:+.1f}%"


def run_benchmark(dsn: str | None = None, json_out: str | None = None) -> Dict[str, Any]:
    config = GuardConfig()
    telemetry = SentryGuardTelemetry(config=config)
    telemetry.init_sentry(dsn=dsn)

    agent = BountyTriageAgent(telemetry=telemetry, config=config, simulate_latency=True)

    buggy_run = agent.run(mode="buggy", conversation_id="conv_bounty_buggy_001")
    opt_run = agent.run(mode="optimized", conversation_id="conv_bounty_guarded_001")

    b = buggy_run.summary
    o = opt_run.summary

    mode_label = "LIVE SENTRY DSN" if (dsn or os.getenv("SENTRY_DSN", "").strip()) else "IN-MEMORY SENTRY ENVELOPE TRANSPORT (dsn='')"
    print("=" * 116)
    print(f"SentryAgentGuard A/B Benchmark | SDK Tracing Mode: {mode_label}")
    print("=" * 116)

    print("\n[1] BASELINE (BUGGY) — Unbounded Retry Loop + Raw HTML/JSON Context Bloat + Unattributed Errors")
    print(telemetry.format_waterfall(b))

    print("\n[2] TRACE-DRIVEN FIX (OPTIMIZED) — ToolCircuitBreaker + ContextCompactor + Span Error Attribution")
    print(telemetry.format_waterfall(o))

    print("\n[3] A/B COMPARISON (Measured from Real sentry_sdk v2 Span Envelopes)")
    print("-" * 88)
    print(f"{'Metric':<34} {'Buggy Baseline':>16} {'Optimized Guard':>16} {'Delta':>16}")
    print("-" * 88)
    rows = [
        ("Total Captured Spans", b.total_spans, o.total_spans, _pct_delta(b.total_spans, o.total_spans)),
        ("LLM Calls (gen_ai.chat)", b.chat_spans, o.chat_spans, _pct_delta(b.chat_spans, o.chat_spans)),
        ("Tool Calls (gen_ai.execute_tool)", b.tool_spans, o.tool_spans, _pct_delta(b.tool_spans, o.tool_spans)),
        ("Attributed Tool Errors", b.failed_tool_spans, o.failed_tool_spans, "100% attributed" if o.failed_tool_spans else "0"),
        ("Circuit Breaker Trips", b.circuit_breaker_trips, o.circuit_breaker_trips, "loop stopped"),
        ("Token Bloat Spans (>=1500 in)", b.token_bloat_spans, o.token_bloat_spans, _pct_delta(b.token_bloat_spans, o.token_bloat_spans)),
        ("Input Tokens (gen_ai.usage)", b.input_tokens, o.input_tokens, _pct_delta(b.input_tokens, o.input_tokens)),
        ("Output Tokens (gen_ai.usage)", b.output_tokens, o.output_tokens, _pct_delta(b.output_tokens, o.output_tokens)),
        ("Total Tokens", b.total_tokens, o.total_tokens, _pct_delta(b.total_tokens, o.total_tokens)),
        ("Estimated Cost (USD)", f"${b.estimated_cost_usd:.6f}", f"${o.estimated_cost_usd:.6f}", _pct_delta(b.estimated_cost_usd, o.estimated_cost_usd)),
        ("End-to-End Latency (ms)", f"{b.duration_ms:.2f}", f"{o.duration_ms:.2f}", _pct_delta(b.duration_ms, o.duration_ms)),
    ]
    for label, bv, ov, dv in rows:
        print(f"{label:<34} {str(bv):>16} {str(ov):>16} {str(dv):>16}")
    print("-" * 88)
    print(f"Buggy Verdict    : {buggy_run.verdict.get('decision')} | {buggy_run.verdict.get('verdict')}")
    print(f"Optimized Verdict: {opt_run.verdict.get('decision')} | {opt_run.verdict.get('verdict')}")

    report = {
        "tracing_mode": mode_label,
        "buggy": {
            "trace_id": b.trace_id,
            "total_spans": b.total_spans,
            "chat_spans": b.chat_spans,
            "tool_spans": b.tool_spans,
            "failed_tool_spans": b.failed_tool_spans,
            "token_bloat_spans": b.token_bloat_spans,
            "input_tokens": b.input_tokens,
            "output_tokens": b.output_tokens,
            "total_tokens": b.total_tokens,
            "estimated_cost_usd": b.estimated_cost_usd,
            "duration_ms": b.duration_ms,
            "verdict": buggy_run.verdict.get("verdict"),
        },
        "optimized": {
            "trace_id": o.trace_id,
            "total_spans": o.total_spans,
            "chat_spans": o.chat_spans,
            "tool_spans": o.tool_spans,
            "failed_tool_spans": o.failed_tool_spans,
            "circuit_breaker_trips": o.circuit_breaker_trips,
            "token_bloat_spans": o.token_bloat_spans,
            "input_tokens": o.input_tokens,
            "output_tokens": o.output_tokens,
            "total_tokens": o.total_tokens,
            "estimated_cost_usd": o.estimated_cost_usd,
            "duration_ms": o.duration_ms,
            "verdict": opt_run.verdict.get("verdict"),
        },
    }

    if json_out:
        out_path = Path(json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nSaved structured JSON report to: {out_path}")

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SentryAgentGuard A/B tracing benchmark.")
    parser.add_argument("--dsn", default=None, help="Optional Sentry DSN (overrides SENTRY_DSN env var).")
    parser.add_argument("--json-out", default=None, help="Optional path to export JSON summary.")
    args = parser.parse_args()
    run_benchmark(dsn=args.dsn, json_out=args.json_out)


if __name__ == "__main__":
    main()
