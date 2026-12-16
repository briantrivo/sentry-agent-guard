"""SentryAgentGuard: Trace-driven AI agent reliability & token optimization toolkit."""

from .agent import AgentRunResult, BountyTriageAgent
from .config import GuardConfig, estimate_cost_usd
from .guardrails import (
    ContextCompactor,
    PromptHistoryManager,
    ToolCircuitBreaker,
    canonical_tool_fingerprint,
    estimate_tokens,
)
from .telemetry import CapturedSpan, InMemorySpanTransport, SentryGuardTelemetry, TraceSummary
from .tools import BountyTriageToolkit, ToolExecutionError

__all__ = [
    "AgentRunResult",
    "BountyTriageAgent",
    "CapturedSpan",
    "ContextCompactor",
    "GuardConfig",
    "InMemorySpanTransport",
    "PromptHistoryManager",
    "SentryGuardTelemetry",
    "ToolCircuitBreaker",
    "ToolExecutionError",
    "TraceSummary",
    "BountyTriageToolkit",
    "canonical_tool_fingerprint",
    "estimate_cost_usd",
    "estimate_tokens",
]
