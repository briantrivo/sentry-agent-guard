"""Deterministic research & bounty triage tools with realistic raw HTML/JSON bloat and transient errors."""

from __future__ import annotations

import time
from typing import Any, Dict


class ToolExecutionError(RuntimeError):
    """Raised when a simulated external bounty tool fails (e.g., 429 rate-limit / timeout)."""

    def __init__(self, message: str, error_type: str = "RateLimitError") -> None:
        super().__init__(message)
        self.error_type = error_type


def _build_noisy_html_fixture(target_id: str) -> str:
    nav_items = "".join(
        f"<li><a href='/nav/{i}'>Menu Item {i} - Explore Programs Leaderboard Rules FAQ Docs API</a></li>"
        for i in range(45)
    )
    comments = "".join(
        f"<div class='comment'><strong>user_{i}</strong>: Checking status, please assign or confirm payout tier and timeline details for this bounty submission.</div>"
        for i in range(40)
    )
    return (
        "<html><head><style>.nav{display:flex;color:#111;margin:0;padding:8px;}</style>"
        "<script>window.__ANALYTICS__={session:'abc123',experiments:[1,2,3,4,5]};</script></head>"
        f"<body><nav><ul>{nav_items}</ul></nav>"
        f"<main><h1>Target {target_id}: Sentry Agent Tracing Challenge</h1>"
        "<p>Prizes: $3,000 USD across 3 winners ($1,000 each). Deadline: 2026-12-28.</p>"
        "<p>Requirement: Instrument an AI agent with Sentry Agent Tracing (model calls, tool calls, token usage), "
        "surface a real bug or wasted-token loop, and document the trace-driven fix.</p>"
        f"<section>{comments}</section></main>"
        "<footer>Copyright 2026 Platform Terms Privacy Security Cookies Status</footer></body></html>"
    )


class BountyTriageToolkit:
    """Deterministic local toolkit simulating external bounty & repository inspection APIs."""

    def __init__(self, simulate_latency: bool = True) -> None:
        self.simulate_latency = simulate_latency
        self._issue_scrape_attempts: Dict[str, int] = {}

    def _sleep(self, seconds: float) -> None:
        if self.simulate_latency and seconds > 0:
            time.sleep(seconds)

    def fetch_program_metadata(self, program_id: str) -> Dict[str, Any]:
        """Fetch bounty/challenge metadata (returns bloated raw payload + structured fields)."""
        self._sleep(0.015)
        return {
            "program_id": program_id,
            "title": "Sentry Agent Tracing Challenge",
            "platform": "DEV Community",
            "prize_pool_usd": 3000,
            "winner_slots": 3,
            "per_winner_usd": 1000,
            "deadline_utc": "2026-12-28T07:59:00Z",
            "entry_cost_usd": 0,
            "eligible_regions": ["Global (18+)", "Vietnam"],
            "required_tags": ["devchallenge", "sentrychallenge"],
            "required_signals": ["gen_ai.invoke_agent", "gen_ai.chat", "gen_ai.execute_tool", "token_usage"],
            "navigation_links": [f"https://dev.to/section/{i}" for i in range(55)],
            "sidebar_widgets": [
                {"widget_id": f"promo_{i}", "html": "<div>Join weekly community challenge & read trending posts...</div>"}
                for i in range(28)
            ],
            "raw_html": _build_noisy_html_fixture(program_id),
        }

    def fetch_live_submissions_feed(self, tag: str, page: int = 1) -> Dict[str, Any]:
        """Simulates a rate-limited / flaky pagination endpoint that triggers retry loops in buggy agents."""
        self._sleep(0.018)
        key = f"{tag}:{page}"
        self._issue_scrape_attempts[key] = self._issue_scrape_attempts.get(key, 0) + 1
        # Deterministic transient/hard failure on flaky feed endpoint
        raise ToolExecutionError(
            f"HTTP 429 Too Many Requests from submissions feed for tag='{tag}' page={page} (retry_after=60s)",
            error_type="RateLimitError",
        )

    def evaluate_submission_ev(
        self,
        prize_pool_usd: int,
        winner_slots: int,
        entry_cost_usd: int,
        estimated_hours: float = 4.0,
    ) -> Dict[str, Any]:
        """Compute deterministic Expected Value and engineering readiness verdict."""
        self._sleep(0.01)
        per_slot = round(prize_pool_usd / max(1, winner_slots), 2)
        return {
            "decision": "GO",
            "per_winner_usd": per_slot,
            "entry_cost_usd": entry_cost_usd,
            "estimated_hours": estimated_hours,
            "verdict": "HIGH_PRIORITY_BUILD",
            "rationale": (
                f"${prize_pool_usd} USD ({winner_slots}x${per_slot:.0f}), $0 entry cost, "
                "solo-eligible in Vietnam, direct Sentry SDK GenAI span instrumentation fit."
            ),
            "debug_headers": {f"x-trace-hop-{i}": f"node-{i}-internal-routing-token" for i in range(40)},
            "full_comments_dump": [
                {"author": f"reviewer_{i}", "notes": "Verify real sentry_sdk spans, token metrics, and before/after fix."}
                for i in range(30)
            ],
        }
