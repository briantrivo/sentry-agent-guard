"""Configuration models and pricing constants for SentryAgentGuard."""

from dataclasses import dataclass
from typing import Dict, Tuple


# Approximate public per-1M token pricing (input, output) in USD.
MODEL_PRICING_PER_1M: Dict[str, Tuple[float, float]] = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "claude-3-5-sonnet": (3.00, 15.00),
}

DEFAULT_MODEL = "gpt-4o"


@dataclass(frozen=True)
class GuardConfig:
    """Configuration controlling SentryAgentGuard telemetry and optimization rules."""

    agent_name: str = "BountyTriageAgent"
    provider_name: str = "openai"
    model_name: str = DEFAULT_MODEL
    release: str = "sentry-agent-guard@0.1.0"
    environment: str = "benchmark"
    max_consecutive_tool_failures: int = 1
    max_identical_tool_calls: int = 1
    max_tool_output_tokens: int = 220
    max_history_turns: int = 4
    token_bloat_threshold: int = 1500
    max_agent_steps: int = 12


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate USD inference cost from input/output token counts."""
    in_price, out_price = MODEL_PRICING_PER_1M.get(model, (2.50, 10.00))
    return round((input_tokens * in_price + output_tokens * out_price) / 1_000_000.0, 6)
