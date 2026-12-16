# SentryAgentGuard

**Trace-driven reliability and token-waste optimization for AI agents instrumented with Sentry Agent Tracing (`sentry-sdk >= 3.1.0`).**

Built for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02) on DEV Community.

- **Live Interactive Trace Replay Demo:** [https://briantrivo.github.io/sentry-agent-guard/](https://briantrivo.github.io/sentry-agent-guard/) (interactive before/after span waterfall & JSON attribute inspector built from real `sentry-sdk 3.1.0` `InMemorySpanTransport` envelopes)

---

## Why This Exists

Traditional application logs tell you *that* an agent ran. They rarely show *why* a single triage task burned **74,971 tokens** and **610 ms** across **18 spans** while silently swallowing `HTTP 429` errors inside stringified tool results.

`SentryAgentGuard` pairs **Sentry Agent Tracing** (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, `gen_ai.usage.*`, `gen_ai.conversation.id`, and `before_send_span`) with three lightweight runtime guardrails:

1. **Semantic Tool Deduplication & Circuit Breaker (`ToolCircuitBreaker`)** — Canonicalizes `(tool_name, args)` via SHA-256 fingerprints, attributes real `SpanStatus.ERROR` + `error.type` on failing tools, and trips immediately when an agent attempts duplicate failing retries.
2. **Extractive Context Compaction (`ContextCompactor`)** — Strips raw HTML (`<script>`, `<style>`, `<nav>`, `<footer>`) and verbose boilerplate keys (`navigation_links`, `sidebar_widgets`, `debug_headers`, `full_comments_dump`) before injecting tool results back into LLM history.
3. **Sliding-Window Prompt History (`PromptHistoryManager`) + `before_send_span` Telemetry Hook** — Prevents quadratic `O(N²)` prompt growth, tags token-bloat anomalies (`guard.token_bloat_detected`), computes per-span USD cost (`guard.estimated_cost_usd`), and redacts leaked secret patterns.

---

## Measured A/B Benchmark (Real `sentry-sdk 3.1.0` Span Envelopes)

Running `python scripts/benchmark_trace.py` captures real Sentry v2 span envelopes via `InMemorySpanTransport` (when `SENTRY_DSN` is unset) or streams them directly to Sentry Cloud (when `SENTRY_DSN` is set):

| Metric | Buggy Baseline | Optimized (`SentryAgentGuard`) | Delta |
| :--- | :---: | :---: | :---: |
| **Total Captured Spans** | `18` | `10` | **`-44.4%`** |
| **LLM Calls (`gen_ai.chat`)** | `9` | `5` | **`-44.4%`** |
| **Tool Calls (`gen_ai.execute_tool`)** | `8` | `4` | **`-50.0%`** |
| **Attributed Tool Errors (`status=error`)** | `0` | `1` | **`100% attributed`** |
| **Circuit Breaker Trips** | `0` | `1` | **Loop stopped (`0.07 ms`)** |
| **Token Bloat Spans (`>=1500` input tokens)** | `8` | `0` | **`-100.0%`** |
| **Input Tokens (`gen_ai.usage.input_tokens`)** | `73,126` | `1,538` | **`-97.9%`** |
| **Output Tokens (`gen_ai.usage.output_tokens`)** | `1,845` | `234` | **`-87.3%`** |
| **Total Tokens** | `74,971` | `1,772` | **`-97.6%`** |
| **Estimated Cost (`gpt-4o` USD)** | `$0.201266` | `$0.006186` | **`-96.9%`** |
| **End-to-End Latency (ms)** | `610.31` | `152.46` | **`-75.0%`** |

Both modes produce the identical final triage verdict (`GO | HIGH_PRIORITY_BUILD`).

---

## Project Structure

```text
sentry-agent-guard/
├── pyproject.toml
├── .env.example
├── README.md
├── DEVTO_SUBMISSION_DRAFT.md
├── docs/
│   └── index.html      # Self-contained interactive Before/After Trace Replay demo (GitHub Pages)
├── src/sentry_agent_guard/
│   ├── config.py       # GuardConfig and per-1M token pricing helpers
│   ├── telemetry.py    # sentry-sdk 3.1.0 Span Streaming, InMemorySpanTransport, before_send_span, waterfall
│   ├── guardrails.py   # ToolCircuitBreaker, ContextCompactor, PromptHistoryManager, estimate_tokens
│   ├── tools.py        # Deterministic Bounty Triage tools with raw HTML/JSON bloat & simulated 429 faults
│   └── agent.py        # BountyTriageAgent (buggy vs optimized) with full gen_ai.* instrumentation
├── scripts/
│   └── benchmark_trace.py  # Local & live-DSN A/B benchmark + ASCII waterfall printer
└── tests/
    ├── test_guardrails.py
    ├── test_telemetry.py
    └── test_benchmark.py
```

---

## Quickstart

### 1. Install Dependencies

```bash
pip install -e ".[dev]"
# or:
pip install "sentry-sdk>=3.1.0" pytest
```

### 2. Run the A/B Trace Benchmark Locally (`$0`, No Keys Required)

```bash
python scripts/benchmark_trace.py
```

### 3. Stream Live Traces to Your Free Sentry Developer Dashboard

```bash
# PowerShell
$env:SENTRY_DSN="https://<key>@o<org>.ingest.us.sentry.io/<project>"
python scripts/benchmark_trace.py

# Bash
SENTRY_DSN="https://<key>@o<org>.ingest.us.sentry.io/<project>" python scripts/benchmark_trace.py
```

Then open Sentry -> **Insights -> AI Agents / AI Spans / Conversations** to inspect the `BountyTriageAgent` waterfall (`conv_bounty_buggy_001` vs `conv_bounty_guarded_001`).

### 4. Run Tests

```bash
python -m pytest -v
```

---

## License

MIT
