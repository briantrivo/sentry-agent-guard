> **[TRẠNG THÁI BÀI SENTRY: ĐÃ BẮN TRACE THẬT & NHÚNG ĐỦ 3 ẢNH SENTRY DASHBOARD — SẴN SÀNG PUBLISH TRÊN DEV.TO]**
>
> - Đã bắn trực tiếp cả 2 trace lên `briantrivo.sentry.io` (`sentry-agent-guard` Python SDK `3.1.0`): Buggy `92fa05a6138c4322bd5f760cf58a0ea8` (`628.74ms`, `74,971` tokens) vs Guarded `8a22a06237874dc5a92981b6701a82b0` (`139.63ms`, `1,772` tokens, `-97.6%`).
> - Xóa khung ghi chú đầu này khi dán lên [dev.to/new](https://dev.to/new), giữ tag `#devchallenge` và `#sentrychallenge` rồi bấm **Publish** trước **`2026-12-28 14:59 VN`** (`2026-12-27 23:59 PST`).

---

```yaml
---
title: "How Sentry Agent Tracing Caught a 97.6% Token Waste Loop in My AI Bounty Triage Agent"
published: false
tags: devchallenge, sentrychallenge, ai, python
---
```

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).*

## What is the Agent?

I built **[SentryAgentGuard](https://github.com/briantrivo/sentry-agent-guard)**, a multi-step **AI Research & Bounty Triage Agent** (`BountyTriageAgent`) in Python designed to evaluate open-source bounties and developer challenges automatically before spending engineering hours on them.

Given a target program, the agent orchestrates three tools in a multi-turn loop:

1. `fetch_program_metadata(program_id)` — retrieves prize pool, eligibility rules, deadlines, and the full page HTML/JSON payload.
2. `fetch_live_submissions_feed(tag, page)` — checks live submission volume on a rate-limited pagination endpoint.
3. `evaluate_submission_ev(prize_pool_usd, winner_slots, entry_cost_usd)` — computes expected value and emits a structured `GO / NO-GO` decision (`HIGH_PRIORITY_BUILD`).

The catch? My initial naive agent loop looked completely fine in standard stdout logs—it returned `GO | HIGH_PRIORITY_BUILD` every run—yet quietly burned **74,971 tokens** (`$0.201`) and **628.74 ms** for a single 3-tool triage!

---

## Integration with Sentry Agent Tracing (`sentry-sdk 3.1.0`)

I instrumented the agent directly with **Sentry Python SDK `3.1.0`** Span Streaming (`sentry_sdk.start_span`, `sentry_sdk.ai.set_conversation_id`, `OP.GEN_AI_*`, and `SPANDATA.GEN_AI_*`) following Sentry's GenAI OpenTelemetry hierarchy:

- **Root container span:** `sentry.op = "gen_ai.invoke_agent"`, `gen_ai.operation.name = "invoke_agent"`, `gen_ai.agent.name = "BountyTriageAgent"`, `gen_ai.conversation.id`
- **Model spans (sibling):** `sentry.op = "gen_ai.chat"`, recording `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.total_tokens`, and `gen_ai.response.finish_reasons`
- **Tool spans (sibling):** `sentry.op = "gen_ai.execute_tool"`, recording `gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`, and `SpanStatus.ERROR` on failures
- **`before_send_span` guardrail hook:** calculates `guard.estimated_cost_usd` per `gen_ai.chat` span, flags `guard.token_bloat_detected` whenever a turn crosses `1,500` input tokens, and sanitizes accidental secret tokens.

Critically, each `gen_ai.chat` context manager is closed **before** starting the subsequent `gen_ai.execute_tool` span so LLM latency measurements never absorb external API execution time:

```python
with sentry_sdk.start_span(
    name=f"invoke_agent {self.config.agent_name} ({mode})",
    attributes={
        "sentry.op": OP.GEN_AI_INVOKE_AGENT,
        SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
        SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
        SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
    },
) as agent_span:
    with sentry_sdk.start_span(
        name=f"chat {self.config.model_name}",
        attributes={
            "sentry.op": OP.GEN_AI_CHAT,
            SPANDATA.GEN_AI_OPERATION_NAME: "chat",
            SPANDATA.GEN_AI_REQUEST_MODEL: self.config.model_name,
            SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
            SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
        },
    ) as chat_span:
        decision, in_tokens, out_tokens = self.planner.decide_next(...)
        chat_span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, in_tokens)
        chat_span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, out_tokens)

    # Chat span is finished BEFORE tool execution begins
    with sentry_sdk.start_span(
        name=f"execute_tool {tool_name}",
        attributes={
            "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
            SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
            SPANDATA.GEN_AI_TOOL_NAME: tool_name,
            SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
            SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
        },
    ) as tool_span:
        ...
```

![Sentry Explore AI Agents Dashboard showing BountyTriageAgent Estimated Cost $0.207, 2 Agent Runs, 12 Tool Calls, and conv_bounty_buggy_001 vs conv_bounty_guarded_001](https://raw.githubusercontent.com/briantrivo/sentry-agent-guard/main/docs/screenshots/01_sentry_ai_agents.png)

---

## Agent Performance Metrics & What Went Wrong (Caught by Sentry Traces)

When I inspected the baseline (`conv_bounty_buggy_001`) trace waterfall, three hidden bugs jumped off the screen immediately—none of which raised an unhandled exception in stdout:

```text
Trace: 92fa05a6138c4322bd5f760cf58a0ea8 | Agent: BountyTriageAgent | Conv: conv_bounty_buggy_001
Hierarchy / Span                               Op                   Status   Dur(ms)   InTok  OutTok Flags
--------------------------------------------------------------------------------------------------------------------
invoke_agent BountyTriageAgent (buggy)         gen_ai.invoke_agent  ok        628.74       -       -
  |- chat gpt-4o                               gen_ai.chat          ok         20.33      93      35
  |- execute_tool fetch_program_metadata       gen_ai.execute_tool  ok         29.99       -       -
  |- chat gpt-4o                               gen_ai.chat          ok         46.48    4665      35 TOKEN_BLOAT
  |- execute_tool fetch_program_metadata       gen_ai.execute_tool  ok         29.86       -       -
  |- chat gpt-4o                               gen_ai.chat          ok         48.44    9237      37 TOKEN_BLOAT
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok         28.68       -       - UNATTRIBUTED_ERR
  |- chat gpt-4o                               gen_ai.chat          ok         46.02    9339      37 TOKEN_BLOAT
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok         29.96       -       - UNATTRIBUTED_ERR
  |- chat gpt-4o                               gen_ai.chat          ok         46.97    9442      37 TOKEN_BLOAT
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok         29.09       -       - UNATTRIBUTED_ERR
  |- chat gpt-4o                               gen_ai.chat          ok         46.05    9544      37 TOKEN_BLOAT
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok         30.54       -       - UNATTRIBUTED_ERR
  |- chat gpt-4o                               gen_ai.chat          ok         47.55    9647      37 TOKEN_BLOAT
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok         30.65       -       - UNATTRIBUTED_ERR
  |- chat gpt-4o                               gen_ai.chat          ok         47.79    9749      43 TOKEN_BLOAT
  |- execute_tool evaluate_submission_ev       gen_ai.execute_tool  ok         14.13       -       -
  |- chat gpt-4o                               gen_ai.chat          ok         47.06   11410    1547 TOKEN_BLOAT
```

### Root Causes Exposed by the Trace Waterfall

1. **Unbounded Raw HTML/JSON Context Injection (`93 -> 4,665 -> 9,237 -> 11,410` input tokens):**
   `fetch_program_metadata` returned raw HTML (`<nav>`, `<style>`, `<script>`, 40 comments) plus 55 navigation links and 28 sidebar widgets. Because the agent appended raw tool payloads verbatim—and even re-called `fetch_program_metadata` once—every subsequent `gen_ai.chat` turn re-paid thousands of wasted tokens (`8` out of `9` LLM spans triggered `TOKEN_BLOAT`).
2. **Duplicate Failing Tool Retry Loop (`fetch_live_submissions_feed` × 5):**
   The submissions feed returned `HTTP 429 Too Many Requests`. Without semantic deduplication or a circuit breaker, the agent retried the exact same `(tool_name, args)` **5 times in a row**, multiplying both latency and quadratic token re-reads (`9,339 -> 9,749` tokens per retry turn).
3. **Silent Unattributed Tool Errors (`status = "ok"` on failures):**
   Because the baseline caught the `HTTP 429` exception and returned an error dictionary as text, Sentry's tool spans stayed `status = "ok"`. Without inspecting the trace waterfall, error-rate dashboards looked 100% healthy!

![Sentry Trace Waterfall for conv_bounty_buggy_001 showing 18 spans, 628.74ms total, HTTP 429 retry loop, and 9.7K tokens on chat gpt-4o](https://raw.githubusercontent.com/briantrivo/sentry-agent-guard/main/docs/screenshots/02_sentry_trace_buggy.png)

---

## How I Fixed It (Trace-Driven `SentryAgentGuard`)

Using the exact span evidence from Sentry, I added three composable guardrails in `src/sentry_agent_guard/guardrails.py`:

1. **`ToolCircuitBreaker` (SHA-256 Semantic Deduplication & Failure Circuit Breaker):**
   Canonicalizes `(tool_name, args)` into a deterministic SHA-256 fingerprint. When `fetch_live_submissions_feed` fails once, the span is properly marked `tool_span.status = SpanStatus.ERROR.value` with `error.type = "RateLimitError"`. On the very next retry attempt, `ToolCircuitBreaker.check()` trips in **`0.11 ms`** (`guard.circuit_breaker.tripped = True`) and feeds a compact fallback hint back to the planner instead of hitting the rate-limited endpoint 4 more times.
2. **`ContextCompactor` (Extractive HTML/JSON Compaction):**
   Strips `<script>`, `<style>`, `<nav>`, `<footer>`, and noisy boilerplate fields (`raw_html`, `navigation_links`, `sidebar_widgets`, `debug_headers`, `full_comments_dump`), capping each tool observation to `<= 220` high-signal tokens.
3. **`PromptHistoryManager` (Sliding-Window Compaction):**
   Maintains a compact rolling summary + latest `4` observations instead of growing context quadratically across turns.

### Post-Fix Sentry Waterfall (`conv_bounty_guarded_001`)

```text
Trace: 8a22a06237874dc5a92981b6701a82b0 | Agent: BountyTriageAgent | Conv: conv_bounty_guarded_001
Hierarchy / Span                               Op                   Status   Dur(ms)   InTok  OutTok Flags
--------------------------------------------------------------------------------------------------------------------
invoke_agent BountyTriageAgent (optimized)     gen_ai.invoke_agent  ok        139.63       -       -
  |- chat gpt-4o                               gen_ai.chat          ok         13.73      93      35
  |- execute_tool fetch_program_metadata       gen_ai.execute_tool  ok         16.36       -       - COMPACTED
  |- chat gpt-4o                               gen_ai.chat          ok         14.47     236      37
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  error      30.37       -       - SPAN_ERROR
  |- chat gpt-4o                               gen_ai.chat          ok         14.82     308      37
  |- execute_tool fetch_live_submissions_feed  gen_ai.execute_tool  ok          0.11       -       - CIRCUIT_BREAKER
  |- chat gpt-4o                               gen_ai.chat          ok         14.22     409      43
  |- execute_tool evaluate_submission_ev       gen_ai.execute_tool  ok         15.76       -       - COMPACTED
  |- chat gpt-4o                               gen_ai.chat          ok         15.67     492      82
```

### Before vs. After Benchmark Results

| Metric | Buggy Baseline | Optimized (`SentryAgentGuard`) | Delta |
| :--- | :---: | :---: | :---: |
| **Total Captured Spans** | `18` | `10` | **`-44.4%`** |
| **LLM Calls (`gen_ai.chat`)** | `9` | `5` | **`-44.4%`** |
| **Tool Calls (`gen_ai.execute_tool`)** | `8` | `4` | **`-50.0%`** |
| **Attributed Tool Errors** | `0` | `1` | **`100% attributed`** |
| **Circuit Breaker Trips** | `0` | `1` | **Loop stopped** |
| **Token Bloat Spans (`>=1500` in)** | `8` | `0` | **`-100.0%`** |
| **Input Tokens (`gen_ai.usage`)** | `73,126` | `1,538` | **`-97.9%`** |
| **Output Tokens (`gen_ai.usage`)** | `1,845` | `234` | **`-87.3%`** |
| **Total Tokens** | `74,971` | `1,772` | **`-97.6%`** |
| **Estimated Cost (`gpt-4o`)** | `$0.201266` | `$0.006186` | **`-96.9%`** |
| **End-to-End Latency** | `628.74 ms` | `139.63 ms` | **`-77.8%`** |

![Sentry Trace Waterfall for conv_bounty_guarded_001 showing 10 spans, 139.63ms, and guard.circuit_breaker.tripped=true in 0.11ms](https://raw.githubusercontent.com/briantrivo/sentry-agent-guard/main/docs/screenshots/03_sentry_trace_guarded.png)

---

## Bonus: Deterministic Local Envelope Verification + Conversations

Two extras that made debugging effortless:

- **Sentry Conversations Grouping:** By calling `sentry_sdk.ai.set_conversation_id(conv_id)` and setting `gen_ai.conversation.id` across every root, chat, and tool span, Sentry groups the entire multi-turn decision trail into one replayable thread (`conv_bounty_buggy_001` vs `conv_bounty_guarded_001`).
- **Zero-Secret Reproducible CI Verification:** Using a custom `InMemorySpanTransport` when `SENTRY_DSN=""` alongside `before_send_span`, our `pytest` suite (`8/8` passing) asserts against **real `sentry-sdk` v2 span envelopes**—guaranteeing `gen_ai.*` attribute compliance, error attribution, circuit breaker trips, and `>75%` token reduction on every commit before pushing live traces to Sentry Cloud.

---

## Demo & Resources

- **Live Interactive Trace Replay (GitHub Pages):** [briantrivo.github.io/sentry-agent-guard](https://briantrivo.github.io/sentry-agent-guard/) — click any captured `sentry-sdk 3.1.0` span in `conv_bounty_buggy_001` or `conv_bounty_guarded_001` to inspect raw `gen_ai.*` and `guard.*` attributes side-by-side.
- **GitHub Repository:** [github.com/briantrivo/sentry-agent-guard](https://github.com/briantrivo/sentry-agent-guard)
- **Reproduce Locally in 10 Seconds:**
  ```bash
  git clone https://github.com/briantrivo/sentry-agent-guard.git
  cd sentry-agent-guard
  pip install "sentry-sdk>=3.1.0" pytest
  python -m pytest -v
  python scripts/benchmark_trace.py
  ```
