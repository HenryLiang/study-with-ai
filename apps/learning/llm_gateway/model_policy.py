"""Central Flash-only model policy and provider availability checks.

Both tutor and reason-assessment calls resolve their model here per provider:
- deepseek -> deepseek-flash
- kimi     -> kimi-k3.2-flash (disabled by default until explicit ops confirmation)

Kimi product API access additionally requires a dedicated open-platform pay-as-you-go
product key in MOONSHOT_PRODUCT_API_KEY. Legacy MOONSHOT_API_KEY and coding-plan keys
are never read or treated as an enablement switch. No Pro fallback, no automatic tier
upgrade and no cross-provider fallback exist in this policy.
"""
from __future__ import annotations

from typing import Mapping

DEEPSEEK_PROVIDER = "deepseek"
KIMI_PROVIDER = "kimi"

DEEPSEEK_FLASH_MODEL = "deepseek-flash"
KIMI_FLASH_MODEL = "kimi-k3.2-flash"

PROVIDER_FLASH_MODELS: dict[str, str] = {
    DEEPSEEK_PROVIDER: DEEPSEEK_FLASH_MODEL,
    KIMI_PROVIDER: KIMI_FLASH_MODEL,
}

DEEPSEEK_API_KEY_ENV = "DEEPSEEK_API_KEY"
KIMI_FLASH_ENABLE_ENV = "KIMI_FLASH_API_ENABLED"
KIMI_PRODUCT_API_KEY_ENV = "MOONSHOT_PRODUCT_API_KEY"

PROVIDER_API_KEY_ENV: dict[str, str] = {
    DEEPSEEK_PROVIDER: DEEPSEEK_API_KEY_ENV,
    KIMI_PROVIDER: KIMI_PRODUCT_API_KEY_ENV,
}

KIMI_FLASH_UNAVAILABLE_CODE = "kimi_flash_unavailable"


def flash_model_for(provider: str) -> str | None:
    return PROVIDER_FLASH_MODELS.get(provider)


def _non_blank_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def kimi_flash_enabled(env: Mapping[str, str]) -> bool:
    raw = env.get(KIMI_FLASH_ENABLE_ENV)
    return isinstance(raw, str) and raw.strip() == "1"


def kimi_flash_unavailable_reason(
    env: Mapping[str, str], *, require_api_key: bool = True
) -> str | None:
    """Return a fixed safe reason code if Kimi Flash is unavailable, else None.

    API processes pass require_api_key=False (non-secret switch only). Workers,
    Gateway and probe pass require_api_key=True (product key required as well).
    """
    if not kimi_flash_enabled(env):
        return "flash_api_not_confirmed"
    if require_api_key and not _non_blank_str(env.get(KIMI_PRODUCT_API_KEY_ENV)):
        return "missing_product_api_key"
    return None
