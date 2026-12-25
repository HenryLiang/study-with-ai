"""Provider registry and built-in DeepSeek / Kimi adapters."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .model_policy import (
    DEEPSEEK_API_KEY_ENV,
    DEEPSEEK_FLASH_MODEL,
    KIMI_FLASH_MODEL,
    KIMI_PRODUCT_API_KEY_ENV,
)
from .pricing import (
    DS_TIERS,
    KIMI_FLASH_PRICE_VERSION,
    KIMI_TTLS,
    PRICE_VERSION,
    CostBreakdown,
    UsageBreakdown,
    parse_deepseek_usage,
    parse_kimi_flash_usage,
)

_RESERVED_BODY_KEYS = frozenset({
    "model",
    "messages",
    "stream",
    "prompt_cache_options",
    "provider",
    "tier",
    "price_tier",
    "cache_ttl",
})


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    url: str
    model: str
    api_key_env: str
    resolve_tier: Callable[[str | None, str | None], str]
    build_payload: Callable[[str, list[dict[str, Any]], dict[str, Any] | None, str], dict[str, Any]]
    parse_usage: Callable[[dict[str, Any], str], tuple[UsageBreakdown, CostBreakdown | None]]
    price_version: str = PRICE_VERSION


def _merge_extra(base: dict[str, Any], extra_body: dict[str, Any] | None) -> dict[str, Any]:
    if extra_body:
        overlap = _RESERVED_BODY_KEYS.intersection(extra_body)
        if overlap:
            raise ValueError(f"extra_body cannot override reserved keys: {sorted(overlap)}")
        base.update(extra_body)
    return base


def _deepseek_tier(tier: str | None, cache_ttl: str | None) -> str:
    if tier not in DS_TIERS:
        raise ValueError("deepseek requires explicit tier='peak' or tier='offpeak'")
    return tier


def _kimi_tier(tier: str | None, cache_ttl: str | None) -> str:
    ttl = cache_ttl if cache_ttl is not None else "5m"
    if ttl not in KIMI_TTLS:
        raise ValueError("kimi cache_ttl must be '5m' or '1h'")
    return ttl


def _deepseek_payload(
    model: str, messages: list[dict[str, Any]], extra_body: dict[str, Any] | None, price_tier: str
) -> dict[str, Any]:
    return _merge_extra({"model": model, "messages": messages, "stream": False}, extra_body)


def _kimi_payload(
    model: str, messages: list[dict[str, Any]], extra_body: dict[str, Any] | None, price_tier: str
) -> dict[str, Any]:
    base = {
        "model": model,
        "messages": messages,
        "stream": False,
        "prompt_cache_options": {"mode": "implicit", "ttl": price_tier},
    }
    return _merge_extra(base, extra_body)


DEEPSEEK_SPEC = ProviderSpec(
    name="deepseek",
    url="https://api.deepseek.com/chat/completions",
    model=DEEPSEEK_FLASH_MODEL,
    api_key_env=DEEPSEEK_API_KEY_ENV,
    resolve_tier=_deepseek_tier,
    build_payload=_deepseek_payload,
    parse_usage=parse_deepseek_usage,
)

KIMI_SPEC = ProviderSpec(
    name="kimi",
    url="https://api.moonshot.cn/v1/chat/completions",
    model=KIMI_FLASH_MODEL,
    api_key_env=KIMI_PRODUCT_API_KEY_ENV,
    resolve_tier=_kimi_tier,
    build_payload=_kimi_payload,
    parse_usage=parse_kimi_flash_usage,
    price_version=KIMI_FLASH_PRICE_VERSION,
)

# Frozen reference to the official Kimi product adapter; mutating DEFAULT_PROVIDERS or
# rebinding names cannot substitute endpoint, parser/rates or price_version.
OFFICIAL_KIMI_SPEC: ProviderSpec = KIMI_SPEC

DEFAULT_PROVIDERS: dict[str, ProviderSpec] = {
    DEEPSEEK_SPEC.name: DEEPSEEK_SPEC,
    KIMI_SPEC.name: KIMI_SPEC,
}


def register_provider(spec: ProviderSpec, registry: dict[str, ProviderSpec] | None = None) -> None:
    target = DEFAULT_PROVIDERS if registry is None else registry
    if not spec.name or not spec.url or not spec.model or not spec.api_key_env:
        raise ValueError("provider spec requires non-empty name, url, model and api_key_env")
    target[spec.name] = spec
