"""Token usage validation and exact integer nano-CNY pricing (price table version 2026-12-23).

1 nano-CNY = 1e-9 CNY. A rate of P CNY per 1M tokens is exactly P * 1000 nano-CNY per token.
Costs are pure integer arithmetic; component costs are kept alongside the total.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

PRICE_VERSION = "2026-12-23"
# Independent version marker for Kimi K3.2 Flash: catalog price unpublished, costs stay NULL/unknown.
KIMI_FLASH_PRICE_VERSION = "unpriced-kimi-k3.2-flash-2026-12-24"
MAX_TOKENS = 100_000_000

DS_TIERS = ("peak", "offpeak")
KIMI_TTLS = ("5m", "1h")

# CNY per 1,000,000 tokens (strings avoid binary float rounding).
PRICES_CNY_PER_MILLION: dict[str, dict[str, dict[str, str]]] = {
    "deepseek": {
        "peak": {"uncached": "2", "cache_read": "0.04", "cache_write": "0", "output": "8"},
        "offpeak": {"uncached": "1", "cache_read": "0.02", "cache_write": "0", "output": "4"},
    },
    "kimi": {
        "5m": {"uncached": "13", "cache_read": "1.3", "cache_write": "13", "output": "68"},
        "1h": {"uncached": "13", "cache_read": "1.3", "cache_write": "26", "output": "68"},
    },
}


def _to_nano_rates(table: dict[str, dict[str, dict[str, str]]]) -> dict[str, dict[str, dict[str, int]]]:
    result: dict[str, dict[str, dict[str, int]]] = {}
    for provider, tiers in table.items():
        result[provider] = {}
        for tier, rates in tiers.items():
            result[provider][tier] = {}
            for part, cny_per_m in rates.items():
                nano = Decimal(cny_per_m) * Decimal(1000)
                if nano != nano.to_integral_value():
                    raise ValueError(f"non-integral nano rate for {provider}/{tier}/{part}")
                result[provider][tier][part] = int(nano)
    return result


PRICES_NANO_PER_TOKEN = _to_nano_rates(PRICES_CNY_PER_MILLION)


class UsageValidationError(Exception):
    """Internal validation failure carrying only fixed safe code/field identifiers."""

    def __init__(self, code: str, field: str = ""):
        super().__init__(f"{code}:{field}" if field else code)
        self.code = code
        self.field = field


@dataclass(frozen=True)
class UsageBreakdown:
    prompt_tokens: int
    uncached_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    completion_tokens: int
    total_tokens: int
    reasoning_tokens: int | None
    safety_tokens: int | None

    def as_dict(self) -> dict[str, int | None]:
        return asdict(self)


@dataclass(frozen=True)
class CostBreakdown:
    cost_uncached_nano: int
    cost_cache_read_nano: int
    cost_cache_write_nano: int
    cost_output_nano: int
    total_cost_nano: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def _opt_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    return _token_int(value, field)


def _token_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageValidationError("non_integer", field)
    if value < 0 or value > MAX_TOKENS:
        raise UsageValidationError("out_of_range", field)
    return value


def _costs(uncached: int, read: int, write: int, completion: int, rates: dict[str, int]) -> CostBreakdown:
    c_uncached = uncached * rates["uncached"]
    c_read = read * rates["cache_read"]
    c_write = write * rates["cache_write"]
    c_output = completion * rates["output"]
    return CostBreakdown(
        cost_uncached_nano=c_uncached,
        cost_cache_read_nano=c_read,
        cost_cache_write_nano=c_write,
        cost_output_nano=c_output,
        total_cost_nano=c_uncached + c_read + c_write + c_output,
    )


def _base_usage(usage: Any) -> tuple[int, int, int, int | None, int | None]:
    if not isinstance(usage, dict):
        raise UsageValidationError("usage_not_object", "usage")
    values: dict[str, int] = {}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if usage.get(field) is None:
            raise UsageValidationError("missing_field", field)
        values[field] = _token_int(usage[field], field)
    p = values["prompt_tokens"]
    c = values["completion_tokens"]
    t = values["total_tokens"]
    if p + c != t:
        raise UsageValidationError("total_mismatch", "total_tokens")

    out_details = usage.get("completion_tokens_details")
    if out_details is not None and not isinstance(out_details, dict):
        raise UsageValidationError("details_not_object", "completion_tokens_details")
    reasoning = safety = None
    if out_details is not None:
        reasoning = _opt_int(out_details.get("reasoning_tokens"), "reasoning_tokens")
        safety = _opt_int(out_details.get("safety_tokens"), "safety_tokens")
        for name, val in (("reasoning_tokens", reasoning), ("safety_tokens", safety)):
            if val is not None and val > c:
                raise UsageValidationError("subitem_exceeds_completion", name)
    return p, c, t, reasoning, safety


def parse_deepseek_usage(usage: dict[str, Any], tier: str) -> tuple[UsageBreakdown, CostBreakdown]:
    """DeepSeek: prompt_cache_hit_tokens (cache read) and prompt_cache_miss_tokens (uncached input).

    The two fields are disjoint and normally returned together: both must be non-negative
    integers with hit + miss == prompt_tokens. prompt_tokens_details.cached_tokens, when
    present, must equal prompt_cache_hit_tokens. Single-field responses remain compatible
    when self-consistent; contradictions or missing breakdown are never guessed.
    """
    if tier not in DS_TIERS:
        raise UsageValidationError("unknown_tier", "price_tier")
    p, c, t, reasoning, safety = _base_usage(usage)

    hit_raw = usage.get("prompt_cache_hit_tokens")
    miss_raw = usage.get("prompt_cache_miss_tokens")
    hit = _token_int(hit_raw, "prompt_cache_hit_tokens") if hit_raw is not None else None
    miss = _token_int(miss_raw, "prompt_cache_miss_tokens") if miss_raw is not None else None

    p_details = usage.get("prompt_tokens_details")
    if p_details is not None and not isinstance(p_details, dict):
        raise UsageValidationError("details_not_object", "prompt_tokens_details")
    cached = _opt_int(p_details.get("cached_tokens"), "cached_tokens") if p_details is not None else None
    if cached is not None and cached > p:
        raise UsageValidationError("cache_exceeds_prompt", "cached_tokens")

    if hit is not None and miss is not None:
        if hit + miss != p:
            raise UsageValidationError("prompt_breakdown_mismatch", "prompt_cache_miss_tokens")
        read = hit
        uncached = miss
        if cached is not None and cached != read:
            raise UsageValidationError("cache_breakdown_conflict", "cached_tokens")
    elif hit is not None:
        if hit > p:
            raise UsageValidationError("cache_exceeds_prompt", "prompt_cache_hit_tokens")
        read = hit
        uncached = p - hit
        if cached is not None and cached != read:
            raise UsageValidationError("cache_breakdown_conflict", "cached_tokens")
    elif miss is not None:
        if miss > p:
            raise UsageValidationError("cache_exceeds_prompt", "prompt_cache_miss_tokens")
        uncached = miss
        read = p - miss
        if cached is not None and cached != read:
            raise UsageValidationError("cache_breakdown_conflict", "cached_tokens")
    elif cached is not None:
        read = cached
        uncached = p - read
    else:
        raise UsageValidationError("cache_breakdown_missing", "prompt_cache_hit_tokens")

    write = 0
    breakdown = UsageBreakdown(p, uncached, read, write, c, t, reasoning, safety)
    costs = _costs(uncached, read, write, c, PRICES_NANO_PER_TOKEN["deepseek"][tier])
    return breakdown, costs


def _kimi_usage_breakdown(usage: dict[str, Any], tier: str) -> UsageBreakdown:
    if tier not in KIMI_TTLS:
        raise UsageValidationError("unknown_tier", "price_tier")
    p, c, t, reasoning, safety = _base_usage(usage)

    top_cached = _opt_int(usage.get("cached_tokens"), "cached_tokens")
    p_details = usage.get("prompt_tokens_details")
    if p_details is not None and not isinstance(p_details, dict):
        raise UsageValidationError("details_not_object", "prompt_tokens_details")
    nested_cached = None
    write = 0
    if p_details is not None:
        nested_cached = _opt_int(p_details.get("cached_tokens"), "cached_tokens")
        w_val = _opt_int(p_details.get("cache_write_tokens"), "cache_write_tokens")
        write = 0 if w_val is None else w_val

    if top_cached is not None and nested_cached is not None and top_cached != nested_cached:
        raise UsageValidationError("cache_breakdown_conflict", "cached_tokens")
    r_val = top_cached if top_cached is not None else nested_cached
    read = 0 if r_val is None else r_val

    uncached = p - read - write
    if uncached < 0:
        raise UsageValidationError("cache_exceeds_prompt", "uncached_tokens")
    if uncached + read + write != p:
        raise UsageValidationError("prompt_breakdown_mismatch", "prompt_tokens")

    return UsageBreakdown(p, uncached, read, write, c, t, reasoning, safety)


def parse_kimi_usage(usage: dict[str, Any], tier: str) -> tuple[UsageBreakdown, CostBreakdown]:
    """Historical Kimi K3.1 Pro pricing (PRICE_VERSION rates, cache_ttl tier 5m/1h).

    Retained unchanged for historical rows and offline historical pricing checks;
    production KIMI_SPEC no longer calls this for new requests.
    """
    breakdown = _kimi_usage_breakdown(usage, tier)
    costs = _costs(
        breakdown.uncached_tokens,
        breakdown.cache_read_tokens,
        breakdown.cache_write_tokens,
        breakdown.completion_tokens,
        PRICES_NANO_PER_TOKEN["kimi"][tier],
    )
    return breakdown, costs


def parse_kimi_flash_usage(usage: dict[str, Any], tier: str) -> tuple[UsageBreakdown, None]:
    """Kimi K3.2 Flash usage normalization with unpriced costs (None -> NULL/unknown).

    Catalog prices for this model are not published; never reuse K3.1 Pro rates or zero.
    """
    return _kimi_usage_breakdown(usage, tier), None
