"""General LLM gateway with atomic billing ledger (SQLite by default; injectable ledger)."""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .errors import (
    InvalidResponseError,
    InvalidUsageError,
    MissingAPIKeyError,
    MissingUsageError,
    ProviderHTTPError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    TransportError,
    UnknownProviderError,
)
from .ledger import STATUS_FAILED, STATUS_SUCCEEDED, SQLiteLedger, to_utc_iso, utc_now_iso
from .model_policy import (
    KIMI_FLASH_UNAVAILABLE_CODE,
    KIMI_PROVIDER,
    PROVIDER_API_KEY_ENV,
    flash_model_for,
    kimi_flash_unavailable_reason,
)
from .pricing import CostBreakdown, UsageBreakdown, UsageValidationError
from .providers import (
    DEFAULT_PROVIDERS,
    OFFICIAL_KIMI_SPEC,
    ProviderSpec,
    register_provider,
)

DEFAULT_TIMEOUT = 60.0


@dataclass(frozen=True)
class HttpRequest:
    url: str
    headers: dict[str, str] = field(repr=False)
    payload: dict[str, Any] = field(repr=False)
    timeout: float

    @property
    def body(self) -> bytes:
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    body: bytes | str | dict[str, Any] | Any


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


class UrllibTransport:
    """Stdlib non-streaming JSON POST transport: redirects forbidden, no retries."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def send(self, request: HttpRequest) -> HttpResponse:
        req = urllib.request.Request(
            request.url,
            data=request.body,
            headers=dict(request.headers),
            method="POST",
        )
        try:
            resp = self._opener.open(req, timeout=request.timeout)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            finally:
                exc.close()
            return HttpResponse(status_code=int(exc.code), body=body)
        with resp:
            body = resp.read()
            status = getattr(resp, "status", None) or resp.getcode()
            return HttpResponse(status_code=int(status), body=body)


@dataclass(frozen=True)
class ChatResult:
    attempt_id: str
    logical_id: str
    provider: str
    model: str
    response_model: str | None
    response_id: str | None
    status: str
    response: dict[str, Any] = field(repr=False)
    usage: UsageBreakdown
    costs: CostBreakdown | None
    total_cost_nano: int | None
    latency_ms: int
    price_version: str
    price_tier: str

    @property
    def cost_nano(self) -> int | None:
        return self.total_cost_nano

    def __getitem__(self, key: str) -> Any:
        return self.response[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.response.get(key, default)


def _safe_label(value: Any) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 200:
        return value
    return None


def _require_id(value: Any, name: str, max_len: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ValueError(f"{name} must be a non-blank string of length <= {max_len}")
    return value


class Gateway:
    """Importable gateway. Inject `transport` (callable(HttpRequest)->HttpResponse or .send) for offline tests."""

    def __init__(
        self,
        db_path: str | Path = "llm_ledger.sqlite3",
        *,
        ledger: Any = None,
        transport: Any = None,
        timeout: float = DEFAULT_TIMEOUT,
        providers: Mapping[str, ProviderSpec] | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self._ledger = ledger if ledger is not None else SQLiteLedger(db_path)
        self._transport = transport if transport is not None else UrllibTransport()
        self._timeout = float(timeout)
        self._providers: dict[str, ProviderSpec] = dict(DEFAULT_PROVIDERS if providers is None else providers)
        self._env = env
        self._clock = clock

    @property
    def ledger(self) -> Any:
        return self._ledger

    def close(self) -> None:
        self._ledger.close()

    def __enter__(self) -> "Gateway":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def register_provider(self, spec: ProviderSpec) -> None:
        register_provider(spec, self._providers)

    def _now_iso(self) -> str:
        if self._clock is not None:
            return to_utc_iso(self._clock())  # type: ignore[return-value]
        return utc_now_iso()

    def _send(self, request: HttpRequest) -> HttpResponse:
        t = self._transport
        if hasattr(t, "send"):
            raw = t.send(request)
        elif callable(t):
            raw = t(request)
        else:
            raise TypeError("transport must be callable or expose send(request)")
        if isinstance(raw, HttpResponse):
            return raw
        if isinstance(raw, dict):
            return HttpResponse(status_code=200, body=raw)
        if isinstance(raw, tuple) and len(raw) == 2:
            return HttpResponse(status_code=int(raw[0]), body=raw[1])
        raise TypeError("unsupported transport return type")

    def chat(
        self,
        user_id: str,
        provider: str,
        purpose: str,
        logical_id: str,
        attempt_id: str,
        messages: list[dict[str, Any]],
        *,
        tier: str | None = None,
        price_tier: str | None = None,
        cache_ttl: str | None = "5m",
        timeout: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ChatResult:
        """Send one non-streaming chat attempt.

        tier (alias price_tier): required for deepseek ('peak' or 'offpeak').
        cache_ttl: kimi '5m' or '1h'. No implicit retries; retry manually with a new
        attempt_id and the same logical_id.
        """
        if tier is not None and price_tier is not None and tier != price_tier:
            raise ValueError("tier and price_tier disagree")
        if tier is None:
            tier = price_tier
        spec = self._providers.get(provider)
        if spec is None:
            raise UnknownProviderError(f"unknown provider: {provider}")
        if provider == KIMI_PROVIDER and spec is not OFFICIAL_KIMI_SPEC:
            raise ValueError("kimi requires the official built-in adapter; overriding it is not allowed")
        _require_id(user_id, "user_id")
        _require_id(purpose, "purpose", max_len=100)
        _require_id(logical_id, "logical_id")
        _require_id(attempt_id, "attempt_id")
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            raise ValueError("messages must be a list of dicts")
        if extra_body is not None and not isinstance(extra_body, dict):
            raise ValueError("extra_body must be a dict or None")
        eff_timeout = self._timeout if timeout is None else timeout
        if isinstance(eff_timeout, bool) or not isinstance(eff_timeout, (int, float)) or not math.isfinite(eff_timeout) or eff_timeout <= 0:
            raise ValueError("timeout must be a positive finite number")

        model_name = flash_model_for(provider) or spec.model
        price_tier = spec.resolve_tier(tier, cache_ttl)
        payload = spec.build_payload(model_name, messages, extra_body, price_tier)
        if not isinstance(payload, dict) or payload.get("model") != model_name or payload.get("stream") is not False:
            raise ValueError("request payload must use the policy model and non-streaming mode")

        env_map = self._env if self._env is not None else os.environ
        if provider == KIMI_PROVIDER:
            unavailable_reason = kimi_flash_unavailable_reason(env_map, require_api_key=True)
            if unavailable_reason is not None:
                raise ProviderUnavailableError(
                    provider, attempt_id, KIMI_FLASH_UNAVAILABLE_CODE, unavailable_reason
                )

        self._ledger.reserve(
            attempt_id=attempt_id,
            logical_id=logical_id,
            user_id=user_id,
            provider=provider,
            purpose=purpose,
            request_model=model_name,
            price_version=spec.price_version,
            price_tier=price_tier,
            created_at=self._now_iso(),
        )
        start_mono = time.monotonic()

        def elapsed_ms() -> int:
            return max(0, int(round((time.monotonic() - start_mono) * 1000)))

        key_env = PROVIDER_API_KEY_ENV.get(provider, spec.api_key_env)
        api_key = env_map.get(key_env)
        if not api_key or not isinstance(api_key, str):
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="missing_api_key",
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise MissingAPIKeyError(provider, attempt_id)

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        http_req = HttpRequest(url=spec.url, headers=headers, payload=payload, timeout=float(eff_timeout))

        try:
            resp = self._send(http_req)
        except TimeoutError:
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="timeout",
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise ProviderTimeoutError(attempt_id) from None
        except Exception:
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="transport_error",
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise TransportError(attempt_id) from None

        status_code = int(resp.status_code)
        latency_ms = elapsed_ms()
        if not (200 <= status_code < 300):
            err_usage: UsageBreakdown | None = None
            err_costs: CostBreakdown | None = None
            err_parsed: Any = None
            if isinstance(resp.body, (bytes, bytearray, str)):
                try:
                    err_parsed = json.loads(resp.body)
                except ValueError:
                    err_parsed = None
            elif isinstance(resp.body, dict):
                err_parsed = resp.body
            if isinstance(err_parsed, dict) and err_parsed.get("usage") is not None:
                try:
                    err_usage, err_costs = spec.parse_usage(err_parsed["usage"], price_tier)
                except UsageValidationError:
                    err_usage = err_costs = None
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="http_error",
                http_status=status_code,
                latency_ms=latency_ms,
                finished_at=self._now_iso(),
                usage=err_usage,
                costs=err_costs,
            )
            raise ProviderHTTPError(status_code, attempt_id)

        parsed: Any
        if isinstance(resp.body, (bytes, bytearray, str)):
            try:
                parsed = json.loads(resp.body)
            except ValueError:
                self._ledger.finalize(
                    attempt_id,
                    status=STATUS_FAILED,
                    error_code="invalid_json",
                    http_status=status_code,
                    latency_ms=elapsed_ms(),
                    finished_at=self._now_iso(),
                )
                raise InvalidResponseError(attempt_id, "invalid_json") from None
        elif isinstance(resp.body, dict):
            parsed = resp.body
        else:
            parsed = None

        if not isinstance(parsed, dict):
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="invalid_response",
                http_status=status_code,
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise InvalidResponseError(attempt_id, "invalid_response")

        response_model = _safe_label(parsed.get("model"))
        response_id = _safe_label(parsed.get("id"))
        usage_raw = parsed.get("usage")

        if usage_raw is None:
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="missing_usage",
                http_status=status_code,
                response_model=response_model,
                response_id=response_id,
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise MissingUsageError(attempt_id)

        try:
            breakdown, costs = spec.parse_usage(usage_raw, price_tier)
        except UsageValidationError as exc:
            self._ledger.finalize(
                attempt_id,
                status=STATUS_FAILED,
                error_code="invalid_usage",
                http_status=status_code,
                response_model=response_model,
                response_id=response_id,
                latency_ms=elapsed_ms(),
                finished_at=self._now_iso(),
            )
            raise InvalidUsageError(attempt_id, exc.code) from None

        latency_ms = elapsed_ms()
        self._ledger.finalize(
            attempt_id,
            status=STATUS_SUCCEEDED,
            error_code=None,
            http_status=status_code,
            response_model=response_model,
            response_id=response_id,
            latency_ms=latency_ms,
            finished_at=self._now_iso(),
            usage=breakdown,
            costs=costs,
        )
        return ChatResult(
            attempt_id=attempt_id,
            logical_id=logical_id,
            provider=provider,
            model=model_name,
            response_model=response_model,
            response_id=response_id,
            status=STATUS_SUCCEEDED,
            response=parsed,
            usage=breakdown,
            costs=costs,
            total_cost_nano=costs.total_cost_nano if costs is not None else None,
            latency_ms=latency_ms,
            price_version=spec.price_version,
            price_tier=price_tier,
        )

    def get_user_attempts(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """按用户查明细（start/end 为 UTC 时间，左闭右开区间 [start, end)，支持 limit/offset 分页）。"""
        return self._ledger.get_user_attempts(user_id, start, end, limit=limit, offset=offset)

    def get_user_provider_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """按用户×provider 汇总，返回 {provider: summary}。"""
        return self._ledger.get_user_provider_summary(user_id, start, end)

    def get_platform_provider_summary(
        self,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """按全平台 provider 汇总，返回 {provider: summary}。"""
        return self._ledger.get_platform_provider_summary(start, end)

    def get_user_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, Any]:
        """按用户汇总（跨 provider），含调用次数、各类 token、分项/总费用、未知费用次数。"""
        return self._ledger.get_user_summary(user_id, start, end)
