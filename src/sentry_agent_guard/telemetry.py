"""Real sentry-sdk (>=3.1.0) GenAI span instrumentation, capture transport, and waterfall reporting."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.traces import SpanStatus
from sentry_sdk.transport import Transport

from .config import GuardConfig, estimate_cost_usd

_SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9]{12,}|Bearer\s+[A-Za-z0-9\-._~+/]+=*)")


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return _SECRET_PATTERN.sub("[REDACTED]", value)
    return value


def _unwrap_envelope_attr(attr_val: Any) -> Any:
    """Unwrap Sentry v2 typed envelope attribute objects {'value': ..., 'type': ...}."""
    if isinstance(attr_val, dict) and "value" in attr_val and "type" in attr_val:
        return attr_val["value"]
    return attr_val


class InMemorySpanTransport(Transport):
    """Captures Sentry v2 span envelopes locally when running without a remote DSN."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: List[Dict[str, Any]] = []
        self.span_items: List[Dict[str, Any]] = []

    def capture_envelope(self, envelope: Any) -> None:
        for item in envelope:
            if item.type == "span":
                payload = (
                    item.payload.json
                    if item.payload.json is not None
                    else json.loads(item.get_bytes().decode("utf-8"))
                )
                self.envelopes.append(payload)
                for span_item in payload.get("items", []):
                    self.span_items.append(span_item)

    def clear(self) -> None:
        self.envelopes.clear()
        self.span_items.clear()


@dataclass
class CapturedSpan:
    """Normalized representation of a captured Sentry GenAI span."""

    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    name: str
    op: str
    status: str
    is_segment: bool
    start_timestamp: float
    end_timestamp: float
    duration_ms: float
    attributes: Dict[str, Any] = field(default_factory=dict)

    @property
    def input_tokens(self) -> int:
        return int(self.attributes.get(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, 0) or 0)

    @property
    def output_tokens(self) -> int:
        return int(self.attributes.get(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, 0) or 0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def tool_name(self) -> Optional[str]:
        val = self.attributes.get(SPANDATA.GEN_AI_TOOL_NAME)
        return str(val) if val is not None else None


@dataclass
class TraceSummary:
    """Aggregated telemetry metrics computed from captured Sentry spans for one trace."""

    trace_id: str
    agent_name: str
    conversation_id: str
    total_spans: int
    chat_spans: int
    tool_spans: int
    failed_tool_spans: int
    circuit_breaker_trips: int
    token_bloat_spans: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    duration_ms: float
    spans: List[CapturedSpan]


class SentryGuardTelemetry:
    """Manages Sentry SDK 3.x initialization, before_send_span enrichment, and span inspection."""

    def __init__(self, config: Optional[GuardConfig] = None) -> None:
        self.config = config or GuardConfig()
        self.transport = InMemorySpanTransport()
        self._hook_spans: List[Dict[str, Any]] = []
        self._initialized = False
        self._live_dsn: str = ""

    def init_sentry(self, dsn: Optional[str] = None) -> None:
        """Initialize sentry_sdk with AI Agent data collection and before_send_span hook."""
        resolved_dsn = os.getenv("SENTRY_DSN", "") if dsn is None else dsn
        self._live_dsn = resolved_dsn.strip()
        self.reset()

        init_kwargs: Dict[str, Any] = {
            "dsn": self._live_dsn,
            "traces_sample_rate": 1.0,
            "release": self.config.release,
            "environment": self.config.environment,
            "server_name": "sentry-agent-guard-runner",
            "data_collection": {
                "gen_ai": {"inputs": True, "outputs": True},
            },
            "before_send_span": self.before_send_span,
        }
        if not self._live_dsn:
            init_kwargs["transport"] = self.transport

        sentry_sdk.init(**init_kwargs)
        self._initialized = True

    def reset(self) -> None:
        self.transport.clear()
        self._hook_spans.clear()

    def before_send_span(self, span: Dict[str, Any], _hint: Dict[str, Any]) -> Dict[str, Any]:
        """Enrich and sanitize every outgoing Sentry span before envelope batching."""
        attrs = dict(span.get("attributes") or {})
        op = attrs.get("sentry.op", "")

        for key in (
            SPANDATA.GEN_AI_REQUEST_MESSAGES,
            SPANDATA.GEN_AI_OUTPUT_MESSAGES,
            SPANDATA.GEN_AI_TOOL_INPUT,
            SPANDATA.GEN_AI_TOOL_OUTPUT,
            SPANDATA.GEN_AI_TOOL_CALL_ARGUMENTS,
            SPANDATA.GEN_AI_TOOL_CALL_RESULT,
        ):
            if key in attrs:
                attrs[key] = _sanitize_value(attrs[key])

        if op == OP.GEN_AI_CHAT:
            in_tok = int(attrs.get(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, 0) or 0)
            out_tok = int(attrs.get(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, 0) or 0)
            model = str(attrs.get(SPANDATA.GEN_AI_REQUEST_MODEL, self.config.model_name))
            attrs[SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS] = in_tok + out_tok
            attrs["guard.estimated_cost_usd"] = estimate_cost_usd(model, in_tok, out_tok)
            if in_tok >= self.config.token_bloat_threshold:
                attrs["guard.token_bloat_detected"] = True

        span["attributes"] = attrs
        self._hook_spans.append(dict(span))
        return span

    def flush(self) -> None:
        if self._initialized:
            sentry_sdk.flush(timeout=5.0)

    def get_captured_spans(self, trace_id: Optional[str] = None) -> List[CapturedSpan]:
        """Return captured spans from the real Sentry envelope transport (or hook in live DSN mode)."""
        self.flush()

        raw_items = (
            self.transport.span_items
            if (not self._live_dsn and self.transport.span_items)
            else self._hook_spans
        )

        parsed: List[CapturedSpan] = []
        for item in raw_items:
            raw_attrs = item.get("attributes") or {}
            attrs = {k: _unwrap_envelope_attr(v) for k, v in raw_attrs.items()}
            start_ts = float(item.get("start_timestamp", 0.0) or 0.0)
            end_ts = float(item.get("end_timestamp", start_ts) or start_ts)
            duration_ms = max(0.0, (end_ts - start_ts) * 1000.0)
            span_trace_id = str(item.get("trace_id", ""))
            if trace_id and span_trace_id != trace_id:
                continue

            parsed.append(
                CapturedSpan(
                    trace_id=span_trace_id,
                    span_id=str(item.get("span_id", "")),
                    parent_span_id=item.get("parent_span_id"),
                    name=str(item.get("name", "")),
                    op=str(attrs.get("sentry.op", "")),
                    status=str(item.get("status", SpanStatus.OK.value)),
                    is_segment=bool(item.get("is_segment", False)),
                    start_timestamp=start_ts,
                    end_timestamp=end_ts,
                    duration_ms=round(duration_ms, 3),
                    attributes=attrs,
                )
            )

        parsed.sort(key=lambda s: (s.start_timestamp, 0 if s.is_segment else 1))
        return parsed

    def summarize_trace(self, trace_id: str) -> TraceSummary:
        spans = self.get_captured_spans(trace_id=trace_id)
        if not spans:
            raise ValueError(f"No Sentry spans captured for trace_id={trace_id}")

        root = next((s for s in spans if s.is_segment), spans[0])
        chat_spans = [s for s in spans if s.op == OP.GEN_AI_CHAT]
        tool_spans = [s for s in spans if s.op == OP.GEN_AI_EXECUTE_TOOL]
        failed_tools = [
            s for s in tool_spans if s.status == SpanStatus.ERROR.value or s.attributes.get("guard.tool_error")
        ]
        cb_trips = sum(
            1 for s in spans if s.attributes.get("guard.circuit_breaker.tripped") is True
        )
        bloat_spans = sum(
            1 for s in chat_spans if s.attributes.get("guard.token_bloat_detected") is True
        )

        in_tokens = sum(s.input_tokens for s in chat_spans)
        out_tokens = sum(s.output_tokens for s in chat_spans)
        cost = round(
            sum(float(s.attributes.get("guard.estimated_cost_usd", 0.0) or 0.0) for s in chat_spans),
            6,
        )

        return TraceSummary(
            trace_id=trace_id,
            agent_name=str(root.attributes.get(SPANDATA.GEN_AI_AGENT_NAME, self.config.agent_name)),
            conversation_id=str(root.attributes.get(SPANDATA.GEN_AI_CONVERSATION_ID, "")),
            total_spans=len(spans),
            chat_spans=len(chat_spans),
            tool_spans=len(tool_spans),
            failed_tool_spans=len(failed_tools),
            circuit_breaker_trips=cb_trips,
            token_bloat_spans=bloat_spans,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            total_tokens=in_tokens + out_tokens,
            estimated_cost_usd=cost,
            duration_ms=round(root.duration_ms, 2),
            spans=spans,
        )

    def format_waterfall(self, summary: TraceSummary) -> str:
        """Render a deterministic ASCII Sentry Agent Tracing waterfall."""
        lines = [
            f"Trace: {summary.trace_id} | Agent: {summary.agent_name} | Conv: {summary.conversation_id}",
            f"{'Hierarchy / Span':<46} {'Op':<20} {'Status':<7} {'Dur(ms)':>8} {'InTok':>7} {'OutTok':>7} {'Flags'}",
            "-" * 116,
        ]
        for s in summary.spans:
            indent = "" if s.is_segment else "  |- "
            label = f"{indent}{s.name}"[:45]
            flags: List[str] = []
            if s.attributes.get("guard.token_bloat_detected"):
                flags.append("TOKEN_BLOAT")
            if s.attributes.get("guard.circuit_breaker.tripped"):
                flags.append("CIRCUIT_BREAKER")
            if s.attributes.get("guard.compacted"):
                flags.append("COMPACTED")
            if s.attributes.get("guard.error_attributed") is False:
                flags.append("UNATTRIBUTED_ERR")
            if s.status == SpanStatus.ERROR.value:
                flags.append("SPAN_ERROR")
            in_tok = str(s.input_tokens) if s.op == OP.GEN_AI_CHAT else "-"
            out_tok = str(s.output_tokens) if s.op == OP.GEN_AI_CHAT else "-"
            lines.append(
                f"{label:<46} {s.op:<20} {s.status:<7} {s.duration_ms:>8.2f} {in_tok:>7} {out_tok:>7} {', '.join(flags)}"
            )
        return "\n".join(lines)
