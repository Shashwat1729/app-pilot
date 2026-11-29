"""Moss Inference prices on the Moss key, USD per 1M tokens: (input, cached input, cache write, output).

Copied from https://docs.moss.dev/docs/inference/models.md ("prices as of 2026-11-05"). The result is an estimate for
budget caps and reports, not a bill: uncached input is priced at the higher of the input and cache-write rates (the usage
object we read does not say which tokens were cache writes), so for vendor models it errs high. The Portal's Usage page
and the account balance are the record of what was charged.
"""
from __future__ import annotations

PRICES: dict[str, tuple[float, float, float, float]] = {
    "moss/fastlane-1": (0.25, 0.03, 0.25, 1.75),
    "openai/gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
    "openai/gpt-6.1-terra": (1.00, 0.05, 1.25, 5.00),
    "openai/gpt-6.1-sol": (2.00, 0.10, 2.50, 10.00),
    "openai/gpt-6-astra": (10.00, 1.00, 12.50, 50.00),
    "anthropic/claude-haiku-5.5": (0.10, 0.01, 0.125, 0.50),
    "anthropic/claude-sonnet-5.5": (2.00, 0.10, 2.50, 10.00),
    "anthropic/claude-opus-5.5": (4.00, 0.20, 5.00, 20.00),
    "anthropic/claude-fable-5.1": (10.00, 0.25, 12.50, 50.00),
    "google/gemini-3.8-flash": (0.75, 0.075, 0.75, 3.75),
    "google/gemini-3.5-flash-lite": (0.30, 0.03, 0.30, 2.50),
    "google/gemini-4-argon": (2.00, 0.10, 2.00, 10.00),
    "z-ai/glm-5.3": (0.084, 0.083, 0.084, 1.68),
    "z-ai/glm-5.3-flash": (0.18, 0.036, 0.18, 0.60),
    "moonshotai/kimi-k3": (0.29, 0.25, 0.29, 12.96),
    "deepseek/deepseek-v4.1-flash": (0.054, 0.0072, 0.054, 0.60),
    "deepseek/deepseek-v4.1-flash-1017": (0.18, 0.0036, 0.18, 0.72),
    "minimax/minimax-m3.1-flash": (0.09, 0.009, 0.09, 0.36),
    "qwen/qwen3.8-flash": (0.18, 0.019, 0.18, 0.56),
}


def estimate_cost(model: str, usage: dict[str, object]) -> float | None:
    """Estimated USD for a /responses `usage` object, or None when the model or the token counts are unknown."""
    price = PRICES.get(model)
    tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
    if price is None or not isinstance(tin, int) or not isinstance(tout, int):
        return None
    details = usage.get("input_tokens_details")
    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    p_in, p_cached, p_write, p_out = price
    return round(((tin - cached) * max(p_in, p_write) + cached * p_cached + tout * p_out) / 1_000_000, 8)
