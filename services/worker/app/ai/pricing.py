"""Versioned LLM token pricing table (USD per 1M tokens) for FinOps cost tracking."""

from decimal import Decimal

# Update prices explicitly when changing models so eval cost comparisons remain reproducible.
MODEL_PRICING_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    # model_name: (input_usd_per_1m, output_usd_per_1m)
    "gemini-3.5-flash-lite": (Decimal("0.10"), Decimal("0.40")),
    "gemini-2.5-flash": (Decimal("0.30"), Decimal("2.50")),
    "gemini-2.0-flash": (Decimal("0.10"), Decimal("0.40")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    "gpt-4o": (Decimal("2.50"), Decimal("10.00")),
    "claude-3-5-sonnet-latest": (Decimal("3.00"), Decimal("15.00")),
    "mock-triage-v1": (Decimal("0.00"), Decimal("0.00")),
}


def compute_cost_usd(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> Decimal:
    """Calculate exact request cost in USD rounded to 6 decimal places."""
    in_price, out_price = MODEL_PRICING_PER_1M.get(
        model_name,
        (Decimal("0.30"), Decimal("2.50")),
    )
    cost = (
        Decimal(max(prompt_tokens, 0)) * in_price
        + Decimal(max(completion_tokens, 0)) * out_price
    ) / Decimal("1_000_000")
    return cost.quantize(Decimal("0.000001"))


def project_cost_per_1k_usd(avg_cost_usd: float) -> float:
    return round(avg_cost_usd * 1000.0, 4)
