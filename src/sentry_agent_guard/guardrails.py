"""Trace-driven guardrails: token estimation, semantic tool deduplication, circuit breaker, and context compaction."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

_HTML_NOISE_RE = re.compile(r"<(script|style|nav|footer|header|svg)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_BOILERPLATE_KEYS = {
    "raw_html",
    "navigation_links",
    "sidebar_widgets",
    "full_comments_dump",
    "css_classes",
    "tracking_pixels",
    "debug_headers",
    "raw_markdown_body",
}


def estimate_tokens(payload: Any) -> int:
    """Deterministic subword-aligned token estimator for strings, dicts, and message lists."""
    if payload is None:
        return 0
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if not text:
        return 0
    # ~3.6 chars/token mirrors GPT-4o / cl100k_base density on mixed English + JSON/HTML
    return max(1, math.ceil(len(text) / 3.6))


def canonical_tool_fingerprint(tool_name: str, args: Dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 fingerprint for semantic tool call deduplication."""
    normalized = {
        "tool": tool_name.strip().lower(),
        "args": {k: (v.strip() if isinstance(v, str) else v) for k, v in sorted(args.items())},
    }
    raw = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class CircuitBreakerDecision:
    allowed: bool
    reason: str
    fingerprint: str
    fallback_payload: Optional[Dict[str, Any]] = None


@dataclass
class ToolCircuitBreaker:
    """Prevents infinite/duplicate tool retry loops via fingerprinting and failure thresholds."""

    max_consecutive_failures: int = 1
    max_identical_calls: int = 1
    _call_counts: Dict[str, int] = field(default_factory=dict)
    _failure_counts: Dict[str, int] = field(default_factory=dict)
    _cached_success: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _last_error: Dict[str, str] = field(default_factory=dict)

    def check(self, tool_name: str, args: Dict[str, Any]) -> CircuitBreakerDecision:
        fp = canonical_tool_fingerprint(tool_name, args)
        failures = self._failure_counts.get(fp, 0)
        calls = self._call_counts.get(fp, 0)

        if failures >= self.max_consecutive_failures:
            return CircuitBreakerDecision(
                allowed=False,
                reason="circuit_open_repeated_failure",
                fingerprint=fp,
                fallback_payload={
                    "status": "circuit_open",
                    "tool": tool_name,
                    "fingerprint": fp,
                    "last_error": self._last_error.get(fp, "repeated tool failure"),
                    "guard_action": "Stopped duplicate failing retry; synthesize verdict using verified data.",
                },
            )

        if fp in self._cached_success and calls >= self.max_identical_calls:
            return CircuitBreakerDecision(
                allowed=False,
                reason="semantic_dedup_cache_hit",
                fingerprint=fp,
                fallback_payload={
                    "status": "dedup_cache_hit",
                    "tool": tool_name,
                    "fingerprint": fp,
                    "cached_result": self._cached_success[fp],
                },
            )

        return CircuitBreakerDecision(allowed=True, reason="allowed", fingerprint=fp)

    def record_success(self, tool_name: str, args: Dict[str, Any], result: Dict[str, Any]) -> None:
        fp = canonical_tool_fingerprint(tool_name, args)
        self._call_counts[fp] = self._call_counts.get(fp, 0) + 1
        self._failure_counts[fp] = 0
        self._cached_success[fp] = result

    def record_failure(self, tool_name: str, args: Dict[str, Any], error_msg: str) -> None:
        fp = canonical_tool_fingerprint(tool_name, args)
        self._call_counts[fp] = self._call_counts.get(fp, 0) + 1
        self._failure_counts[fp] = self._failure_counts.get(fp, 0) + 1
        self._last_error[fp] = error_msg


def strip_html_noise(raw_html: str) -> str:
    """Remove scripts, styles, nav/footer boilerplate, and collapse whitespace."""
    cleaned = _HTML_NOISE_RE.sub(" ", raw_html)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


class ContextCompactor:
    """Extractive compactor that eliminates raw HTML/JSON bloat before LLM prompt injection."""

    def __init__(self, max_tool_output_tokens: int = 220) -> None:
        self.max_tool_output_tokens = max_tool_output_tokens

    def compact(self, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        raw_tokens = estimate_tokens(payload)
        compacted: Dict[str, Any] = {}

        for key, value in payload.items():
            if key in _BOILERPLATE_KEYS:
                continue
            if isinstance(value, str) and ("<" in value and ">" in value):
                text = strip_html_noise(value)
                if text:
                    compacted[f"{key}_excerpt"] = text[:280]
            elif isinstance(value, list):
                compacted[key] = value[:6]
            else:
                compacted[key] = value

        # Enforce hard token budget on compacted output
        while estimate_tokens(compacted) > self.max_tool_output_tokens and len(compacted) > 2:
            largest_key = max(compacted.keys(), key=lambda k: estimate_tokens(compacted[k]))
            val = compacted[largest_key]
            if isinstance(val, str) and len(val) > 100:
                compacted[largest_key] = val[:100] + "..."
            elif isinstance(val, list) and len(val) > 2:
                compacted[largest_key] = val[:2]
            else:
                compacted.pop(largest_key)

        compacted_tokens = estimate_tokens(compacted)
        saved = max(0, raw_tokens - compacted_tokens)
        reduction_pct = round((saved / raw_tokens) * 100.0, 1) if raw_tokens > 0 else 0.0
        return compacted, {
            "raw_tokens": raw_tokens,
            "compacted_tokens": compacted_tokens,
            "saved_tokens": saved,
            "reduction_pct": reduction_pct,
        }


class PromptHistoryManager:
    """Manages LLM message history with optional sliding-window compaction."""

    def __init__(self, system_prompt: str, user_goal: str, max_turns: Optional[int] = None) -> None:
        self.system_prompt = system_prompt
        self.user_goal = user_goal
        self.max_turns = max_turns
        self.turns: List[Dict[str, str]] = []

    def add_message(self, role: str, content: Any) -> None:
        serialized = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        self.turns.append({"role": role, "content": serialized})

    def build_messages(self) -> List[Dict[str, str]]:
        base = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self.user_goal},
        ]
        if self.max_turns is None or len(self.turns) <= self.max_turns:
            return base + list(self.turns)

        older_count = len(self.turns) - self.max_turns
        summary_msg = {
            "role": "system",
            "content": f"[Guard Compaction] {older_count} earlier steps summarized; retaining latest {self.max_turns} observations.",
        }
        return base + [summary_msg] + self.turns[-self.max_turns :]
