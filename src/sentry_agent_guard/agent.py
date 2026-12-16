"""Multi-step AI Research & Bounty Triage Agent instrumented with real Sentry Agent Tracing."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.traces import SpanStatus

from .config import GuardConfig
from .guardrails import (
    ContextCompactor,
    PromptHistoryManager,
    ToolCircuitBreaker,
    estimate_tokens,
)
from .telemetry import SentryGuardTelemetry, TraceSummary
from .tools import BountyTriageToolkit, ToolExecutionError

_SYSTEM_PROMPT = (
    "You are BountyTriageAgent. Inspect program eligibility, verify live submission status if available, "
    "compute expected value (EV), and output a structured GO/NO-GO engineering verdict."
)


@dataclass
class AgentRunResult:
    mode: str
    verdict: Dict[str, Any]
    summary: TraceSummary


class _DeterministicPlannerLLM:
    """Deterministic step-by-step agent policy simulating tool-calling LLM turns."""

    def __init__(self, simulate_latency: bool = True) -> None:
        self.simulate_latency = simulate_latency

    def decide_next(
        self,
        *,
        mode: str,
        step_index: int,
        messages: List[Dict[str, str]],
        state: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], int, int]:
        """Return (model_decision_payload, input_tokens, output_tokens)."""
        if self.simulate_latency:
            # Slightly higher latency when processing bloated raw prompts
            in_tok_est = estimate_tokens(messages)
            time.sleep(0.012 + min(0.025, in_tok_est / 250000.0))

        input_tokens = estimate_tokens(messages)

        if mode == "buggy":
            decision = self._buggy_policy(step_index, state)
        else:
            decision = self._optimized_policy(step_index, state)

        output_tokens = estimate_tokens(decision)
        return decision, input_tokens, output_tokens

    @staticmethod
    def _buggy_policy(step_index: int, state: Dict[str, Any]) -> Dict[str, Any]:
        # Step 0: fetch metadata
        if step_index == 0:
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_program_metadata", "args": {"program_id": "sentry-2026-12-02"}},
            }
        # Step 1: redundant duplicate metadata fetch because raw HTML drowned out earlier tool state
        if step_index == 1:
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_program_metadata", "args": {"program_id": "sentry-2026-12-02"}},
            }
        # Steps 2..6: unbounded retry loop on flaky/rate-limited feed endpoint (5 duplicate retries!)
        if 2 <= step_index <= 6:
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_live_submissions_feed", "args": {"tag": "sentrychallenge", "page": 1}},
            }
        # Step 7: finally compute EV
        if step_index == 7:
            meta = state.get("metadata", {})
            return {
                "finish_reason": "tool_calls",
                "tool_call": {
                    "name": "evaluate_submission_ev",
                    "args": {
                        "prize_pool_usd": meta.get("prize_pool_usd", 3000),
                        "winner_slots": meta.get("winner_slots", 3),
                        "entry_cost_usd": meta.get("entry_cost_usd", 0),
                    },
                },
            }
        # Step 8: final answer
        return {
            "finish_reason": "stop",
            "final_verdict": state.get("ev", {"decision": "GO", "verdict": "HIGH_PRIORITY_BUILD"}),
        }

    @staticmethod
    def _optimized_policy(step_index: int, state: Dict[str, Any]) -> Dict[str, Any]:
        if "metadata" not in state:
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_program_metadata", "args": {"program_id": "sentry-2026-12-02"}},
            }
        if not state.get("feed_checked"):
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_live_submissions_feed", "args": {"tag": "sentrychallenge", "page": 1}},
            }
        # Even if the planner tries to retry once after failure, circuit breaker intercepts immediately!
        if state.get("feed_retry_attempted") is False:
            return {
                "finish_reason": "tool_calls",
                "tool_call": {"name": "fetch_live_submissions_feed", "args": {"tag": "sentrychallenge", "page": 1}},
            }
        if "ev" not in state:
            meta = state["metadata"]
            return {
                "finish_reason": "tool_calls",
                "tool_call": {
                    "name": "evaluate_submission_ev",
                    "args": {
                        "prize_pool_usd": meta.get("prize_pool_usd", 3000),
                        "winner_slots": meta.get("winner_slots", 3),
                        "entry_cost_usd": meta.get("entry_cost_usd", 0),
                    },
                },
            }
        return {
            "finish_reason": "stop",
            "final_verdict": state["ev"],
        }


class BountyTriageAgent:
    """Bounty Triage AI Agent supporting unoptimized ('buggy') and guarded ('optimized') modes."""

    def __init__(
        self,
        telemetry: Optional[SentryGuardTelemetry] = None,
        config: Optional[GuardConfig] = None,
        simulate_latency: bool = True,
    ) -> None:
        self.config = config or GuardConfig()
        self.telemetry = telemetry or SentryGuardTelemetry(self.config)
        self.toolkit = BountyTriageToolkit(simulate_latency=simulate_latency)
        self.planner = _DeterministicPlannerLLM(simulate_latency=simulate_latency)

    def _dispatch_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "fetch_program_metadata":
            return self.toolkit.fetch_program_metadata(**args)
        if tool_name == "fetch_live_submissions_feed":
            return self.toolkit.fetch_live_submissions_feed(**args)
        if tool_name == "evaluate_submission_ev":
            return self.toolkit.evaluate_submission_ev(**args)
        raise ToolExecutionError(f"Unknown tool: {tool_name}", error_type="UnknownToolError")

    def run(
        self,
        mode: str = "optimized",
        target_goal: str = "Evaluate DEV Sentry Agent Tracing Challenge (sentry-2026-12-02) for solo VN builder.",
        conversation_id: Optional[str] = None,
    ) -> AgentRunResult:
        if mode not in ("buggy", "optimized"):
            raise ValueError(f"Unsupported mode: {mode!r}. Expected 'buggy' or 'optimized'.")

        conv_id = conversation_id or f"conv_{mode}_{uuid.uuid4().hex[:8]}"
        is_optimized = mode == "optimized"

        sentry_sdk.new_trace()
        sentry_sdk.ai.set_conversation_id(conv_id)

        history = PromptHistoryManager(
            system_prompt=_SYSTEM_PROMPT,
            user_goal=target_goal,
            max_turns=self.config.max_history_turns if is_optimized else None,
        )
        breaker = ToolCircuitBreaker(
            max_consecutive_failures=self.config.max_consecutive_tool_failures,
            max_identical_calls=self.config.max_identical_tool_calls,
        )
        compactor = ContextCompactor(max_tool_output_tokens=self.config.max_tool_output_tokens)

        state: Dict[str, Any] = {}
        final_verdict: Dict[str, Any] = {}
        trace_id = ""

        with sentry_sdk.start_span(
            name=f"invoke_agent {self.config.agent_name} ({mode})",
            attributes={
                "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                "sentry.origin": "manual",
                SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
                SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
                SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
                "guard.mode": mode,
            },
        ) as agent_span:
            trace_id = agent_span.trace_id

            for step_index in range(self.config.max_agent_steps):
                messages = history.build_messages()

                # 1. Model decision turn — always closed BEFORE executing any tool!
                with sentry_sdk.start_span(
                    name=f"chat {self.config.model_name}",
                    attributes={
                        "sentry.op": OP.GEN_AI_CHAT,
                        "sentry.origin": "manual",
                        SPANDATA.GEN_AI_OPERATION_NAME: "chat",
                        SPANDATA.GEN_AI_PROVIDER_NAME: self.config.provider_name,
                        SPANDATA.GEN_AI_REQUEST_MODEL: self.config.model_name,
                        SPANDATA.GEN_AI_RESPONSE_MODEL: self.config.model_name,
                        SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
                        SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
                        "guard.step": step_index,
                    },
                ) as chat_span:
                    decision, in_tokens, out_tokens = self.planner.decide_next(
                        mode=mode,
                        step_index=step_index,
                        messages=messages,
                        state=state,
                    )
                    chat_span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, in_tokens)
                    chat_span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, out_tokens)
                    chat_span.set_attribute(SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, in_tokens + out_tokens)
                    chat_span.set_attribute(
                        SPANDATA.GEN_AI_RESPONSE_FINISH_REASONS,
                        [decision.get("finish_reason", "stop")],
                    )
                    chat_span.set_attribute(
                        SPANDATA.GEN_AI_REQUEST_MESSAGES,
                        json.dumps(messages[-2:], ensure_ascii=False)[:1200],
                    )
                    chat_span.set_attribute(
                        SPANDATA.GEN_AI_OUTPUT_MESSAGES,
                        json.dumps(decision, ensure_ascii=False)[:800],
                    )

                if decision.get("finish_reason") == "stop":
                    final_verdict = decision.get("final_verdict", {})
                    break

                tool_call = decision["tool_call"]
                tool_name = tool_call["name"]
                tool_args = tool_call["args"]

                # 2. Guardrail check (only active in optimized mode)
                if is_optimized:
                    cb = breaker.check(tool_name, tool_args)
                    if not cb.allowed:
                        with sentry_sdk.start_span(
                            name=f"execute_tool {tool_name} [GUARDED]",
                            attributes={
                                "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
                                "sentry.origin": "manual",
                                SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
                                SPANDATA.GEN_AI_TOOL_NAME: tool_name,
                                SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
                                SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
                                SPANDATA.GEN_AI_TOOL_CALL_ARGUMENTS: json.dumps(tool_args),
                                "guard.circuit_breaker.tripped": True,
                                "guard.circuit_breaker.reason": cb.reason,
                                "guard.circuit_breaker.fingerprint": cb.fingerprint,
                            },
                        ) as guard_span:
                            guard_span.set_attribute(
                                SPANDATA.GEN_AI_TOOL_CALL_RESULT,
                                json.dumps(cb.fallback_payload, ensure_ascii=False),
                            )
                        if tool_name == "fetch_live_submissions_feed":
                            state["feed_retry_attempted"] = True
                        history.add_message("tool", cb.fallback_payload)
                        continue

                # 3. Actual tool execution span (sibling to gen_ai.chat)
                with sentry_sdk.start_span(
                    name=f"execute_tool {tool_name}",
                    attributes={
                        "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
                        "sentry.origin": "manual",
                        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
                        SPANDATA.GEN_AI_TOOL_NAME: tool_name,
                        SPANDATA.GEN_AI_AGENT_NAME: self.config.agent_name,
                        SPANDATA.GEN_AI_CONVERSATION_ID: conv_id,
                        SPANDATA.GEN_AI_TOOL_CALL_ARGUMENTS: json.dumps(tool_args),
                    },
                ) as tool_span:
                    try:
                        raw_output = self._dispatch_tool(tool_name, tool_args)
                        if is_optimized:
                            breaker.record_success(tool_name, tool_args, raw_output)
                            compacted_output, stats = compactor.compact(raw_output)
                            tool_span.set_attribute("guard.compacted", True)
                            tool_span.set_attribute("guard.raw_tokens", stats["raw_tokens"])
                            tool_span.set_attribute("guard.compacted_tokens", stats["compacted_tokens"])
                            tool_span.set_attribute("guard.saved_tokens", stats["saved_tokens"])
                            observed = compacted_output
                        else:
                            observed = raw_output

                        tool_span.set_attribute(
                            SPANDATA.GEN_AI_TOOL_CALL_RESULT,
                            json.dumps(observed, ensure_ascii=False)[:1500],
                        )

                        if tool_name == "fetch_program_metadata":
                            state["metadata"] = observed
                        elif tool_name == "evaluate_submission_ev":
                            state["ev"] = observed

                        history.add_message("tool", observed)

                    except ToolExecutionError as exc:
                        if is_optimized:
                            # Proper Sentry error attribution + circuit breaker tracking
                            tool_span.status = SpanStatus.ERROR.value
                            tool_span.set_attribute("error.type", exc.error_type)
                            tool_span.set_attribute("guard.error_attributed", True)
                            breaker.record_failure(tool_name, tool_args, str(exc))
                            state["feed_checked"] = True
                            state["feed_retry_attempted"] = False
                            err_payload = {
                                "status": "tool_error",
                                "tool": tool_name,
                                "error_type": exc.error_type,
                                "message": str(exc),
                            }
                        else:
                            # Buggy baseline: swallows error as string without setting SpanStatus.ERROR
                            tool_span.set_attribute("guard.error_attributed", False)
                            err_payload = {
                                "error": str(exc),
                                "retry_hint": "Please retry the exact same tool call with full payload.",
                                "raw_request_echo": {"tool": tool_name, "args": tool_args, "history_len": len(messages)},
                            }

                        tool_span.set_attribute(
                            SPANDATA.GEN_AI_TOOL_CALL_RESULT,
                            json.dumps(err_payload, ensure_ascii=False),
                        )
                        history.add_message("tool", err_payload)

            agent_span.set_attribute(
                SPANDATA.GEN_AI_RESPONSE_TEXT,
                json.dumps(final_verdict, ensure_ascii=False)[:800],
            )

        summary = self.telemetry.summarize_trace(trace_id)
        return AgentRunResult(mode=mode, verdict=final_verdict, summary=summary)
