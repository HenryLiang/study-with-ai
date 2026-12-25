from __future__ import annotations

import http.client
import io
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import unittest
import urllib.error
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llm_gateway import (  # noqa: E402
    KIMI_FLASH_PRICE_VERSION,
    KIMI_SPEC,
    MAX_TOKENS,
    PRICE_VERSION,
    AttemptAlreadyFinalizedError,
    DuplicateAttemptError,
    Gateway,
    HttpRequest,
    HttpResponse,
    InvalidResponseError,
    InvalidUsageError,
    MissingAPIKeyError,
    MissingUsageError,
    ProviderHTTPError,
    ProviderSpec,
    ProviderTimeoutError,
    ProviderUnavailableError,
    SQLiteLedger,
    TransportError,
    UnknownProviderError,
    UrllibTransport,
    UsageError,
)
from llm_gateway.gateway import _NoRedirectHandler  # noqa: E402
from llm_gateway.ledger import _SUMMARY_BY_PROVIDER_SELECT, to_utc_iso  # noqa: E402
from llm_gateway.providers import DEFAULT_PROVIDERS, OFFICIAL_KIMI_SPEC  # noqa: E402
from llm_gateway.pricing import (  # noqa: E402
    CostBreakdown,
    UsageBreakdown,
    parse_kimi_flash_usage,
    parse_kimi_usage,
)  # noqa: E402

FAKE_DS_KEY = "sk-test-FAKE-DS-KEY-111111"
FAKE_KIMI_KEY = "sk-test-FAKE-KIMI-KEY-222222"
FAKE_KIMI_PRODUCT_KEY = "sk-test-FAKE-KIMI-PRODUCT-KEY-333333"
TEST_ENV = {
    "DEEPSEEK_API_KEY": FAKE_DS_KEY,
    "MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY,
    "KIMI_FLASH_API_ENABLED": "1",
    "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
}

MSGS = [{"role": "user", "content": "hello"}]

_MODULE_NET_PATCHERS: list = []


def _blocked_network(*args, **kwargs):
    raise AssertionError("network/DNS access is forbidden in gateway tests")


def setUpModule():
    for target in (
        "socket.create_connection",
        "socket.socket.connect",
        "socket.socket.connect_ex",
        "socket.getaddrinfo",
        "socket.socket.sendto",
    ):
        patcher = mock.patch(target, side_effect=_blocked_network)
        patcher.start()
        _MODULE_NET_PATCHERS.append(patcher)
    assert len(_MODULE_NET_PATCHERS) == 5
    assert isinstance(socket.create_connection, mock.Mock)
    assert isinstance(socket.getaddrinfo, mock.Mock)
    assert isinstance(socket.socket.connect, mock.Mock)


def tearDownModule():
    while _MODULE_NET_PATCHERS:
        _MODULE_NET_PATCHERS.pop().stop()


def ds_usage(p=100, c=20, hit=None, miss=None, cached=None, reasoning=None, safety=None, include_details=True):
    u = {
        "prompt_tokens": p,
        "completion_tokens": c,
        "total_tokens": p + c,
    }
    if hit is not None:
        u["prompt_cache_hit_tokens"] = hit
    if miss is not None:
        u["prompt_cache_miss_tokens"] = miss
    if cached is not None:
        u["prompt_tokens_details"] = {"cached_tokens": cached}
    out_d = {}
    if reasoning is not None:
        out_d["reasoning_tokens"] = reasoning
    if safety is not None:
        out_d["safety_tokens"] = safety
    if include_details and out_d:
        u["completion_tokens_details"] = out_d
    return u


def kimi_usage(p=100, c=50, cached=None, write=None, reasoning=None, safety=None, include_details=True):
    u = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
    pd = {}
    if cached is not None:
        pd["cached_tokens"] = cached
    if write is not None:
        pd["cache_write_tokens"] = write
    if include_details:
        u["prompt_tokens_details"] = pd
    cd = {}
    if reasoning is not None:
        cd["reasoning_tokens"] = reasoning
    if safety is not None:
        cd["safety_tokens"] = safety
    if cd:
        u["completion_tokens_details"] = cd
    return u


def seed_historical_kimi_pro_row(
    ledger,
    *,
    attempt_id: str,
    logical_id: str,
    user_id: str,
    usage: dict,
    tier: str,
    created_at: datetime | str,
    finished_at: datetime | str | None = None,
    response_id: str | None = None,
    price_tier_label: str | None = None,
) -> dict:
    """Offline-only historical Kimi K3.1 Pro ledger record (never via Gateway)."""
    u_b, u_c = parse_kimi_usage(usage, tier)
    ledger.reserve(
        attempt_id=attempt_id,
        logical_id=logical_id,
        user_id=user_id,
        provider="kimi",
        purpose="tutor",
        request_model="kimi-k3.1-pro",
        price_version=PRICE_VERSION,
        price_tier=price_tier_label or tier,
        created_at=to_utc_iso(created_at),
    )
    ledger.finalize(
        attempt_id,
        status="succeeded",
        error_code=None,
        http_status=200,
        response_model="kimi-k3.1-pro",
        response_id=response_id or f"hist-{attempt_id}",
        latency_ms=12,
        finished_at=to_utc_iso(finished_at or created_at),
        usage=u_b,
        costs=u_c,
    )
    row = ledger.get_attempt(attempt_id)
    assert row is not None
    return row


def ok_body(usage, *, content="assistant-text", model="deepseek-flash", resp_id="chatcmpl-1", extra_msg=None):
    msg = {"role": "assistant", "content": content}
    if extra_msg:
        msg.update(extra_msg)
    return {
        "id": resp_id,
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        "usage": usage,
    }


class FakeTransport:
    def __init__(self):
        self.calls: list[HttpRequest] = []
        self.queue: list = []
        self.handler = None
        self._lock = threading.Lock()

    def push(self, status: int = 200, body=None):
        self.queue.append(HttpResponse(status_code=status, body=body if body is not None else {}))

    def __call__(self, req: HttpRequest) -> HttpResponse:
        with self._lock:
            self.calls.append(req)
        if self.handler is not None:
            return self.handler(req)
        with self._lock:
            item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class GatewayTestBase(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._net_patches = [
            mock.patch("socket.socket.connect", side_effect=AssertionError("network forbidden in tests")),
            mock.patch("socket.socket.connect_ex", side_effect=AssertionError("network forbidden in tests")),
            mock.patch("socket.create_connection", side_effect=AssertionError("network forbidden in tests")),
        ]
        for p in self._net_patches:
            p.start()

        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = str(self.tmp_dir / "ledger.sqlite3")
        self._gateways: list[Gateway] = []

    def tearDown(self):
        for gw in self._gateways:
            try:
                gw.close()
            except Exception:
                pass
        self._tmp.cleanup()
        for p in reversed(self._net_patches):
            p.stop()

    def make_gw(self, transport=None, db_path=None, **kwargs) -> Gateway:
        transport = transport if transport is not None else FakeTransport()
        kwargs.setdefault("env", dict(TEST_ENV))
        gw = Gateway(db_path or self.db_path, transport=transport, **kwargs)
        self._gateways.append(gw)
        return gw


class RequestConstructionTests(GatewayTestBase):
    def test_deepseek_request_exact(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(hit=60), model="deepseek-flash-2026"))
        gw = self.make_gw(t)
        res = gw.chat(
            "u1", "deepseek", "tutor_reply", "log-1", "att-1", MSGS,
            tier="offpeak", timeout=12.5, extra_body={"temperature": 0.2},
        )
        self.assertEqual(len(t.calls), 1)
        req = t.calls[0]
        self.assertEqual(req.url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(req.headers["Authorization"], f"Bearer {FAKE_DS_KEY}")
        self.assertEqual(req.headers["Content-Type"], "application/json")
        self.assertEqual(req.timeout, 12.5)
        self.assertEqual(req.payload["model"], "deepseek-flash")
        self.assertIs(req.payload["stream"], False)
        self.assertEqual(req.payload["messages"], MSGS)
        self.assertEqual(req.payload["temperature"], 0.2)
        self.assertNotIn("prompt_cache_options", req.payload)
        self.assertNotIn("user_id", req.payload)
        self.assertNotIn("purpose", req.payload)
        self.assertEqual(res.response_model, "deepseek-flash-2026")
        self.assertEqual(res.response_id, "chatcmpl-1")
        self.assertEqual(res.price_version, PRICE_VERSION)
        self.assertEqual(res.price_tier, "offpeak")
        self.assertEqual(json.loads(req.body)["model"], "deepseek-flash")

    def test_kimi_request_cache_options_5m_and_1h(self):
        t = FakeTransport()
        t.push(200, ok_body(kimi_usage(cached=10), model="kimi-k3.2-flash"))
        t.push(200, ok_body(kimi_usage(cached=10, write=5), model="kimi-k3.2-flash"))
        gw = self.make_gw(t, timeout=30.0)
        gw.chat("u1", "kimi", "tutor", "log-a", "att-a", MSGS)
        gw.chat("u1", "kimi", "tutor", "log-b", "att-b", MSGS, cache_ttl="1h")

        self.assertEqual(t.calls[0].url, "https://api.moonshot.cn/v1/chat/completions")
        self.assertEqual(t.calls[0].headers["Authorization"], f"Bearer {FAKE_KIMI_PRODUCT_KEY}")
        self.assertEqual(t.calls[0].payload["model"], "kimi-k3.2-flash")
        self.assertEqual(t.calls[1].payload["model"], "kimi-k3.2-flash")
        self.assertIs(t.calls[0].payload["stream"], False)
        self.assertEqual(t.calls[0].payload["prompt_cache_options"], {"mode": "implicit", "ttl": "5m"})
        self.assertEqual(t.calls[1].payload["prompt_cache_options"], {"mode": "implicit", "ttl": "1h"})
        self.assertEqual(t.calls[0].timeout, 30.0)
        self.assertEqual(gw.ledger.get_attempt("att-a")["price_tier"], "5m")
        self.assertEqual(gw.ledger.get_attempt("att-b")["price_tier"], "1h")
        self.assertEqual(gw.ledger.get_attempt("att-a")["request_model"], "kimi-k3.2-flash")
        self.assertEqual(gw.ledger.get_attempt("att-a")["price_version"], KIMI_FLASH_PRICE_VERSION)

    def test_default_env_lookup_used_only_at_send_time(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(miss=100)))
        with mock.patch.dict(os.environ, TEST_ENV, clear=True):
            gw = Gateway(self.db_path, transport=t)
            self._gateways.append(gw)
            gw.chat("u1", "deepseek", "p", "l1", "a1", MSGS, tier="peak")
        self.assertEqual(t.calls[0].headers["Authorization"], f"Bearer {FAKE_DS_KEY}")


class ExtraBodyGuardTests(GatewayTestBase):
    def test_extra_body_cannot_override_cache_options_model_or_pricing_fields(self):
        t = FakeTransport()
        gw = self.make_gw(t)
        forbidden_payloads = [
            ("kimi", {"prompt_cache_options": {"mode": "implicit", "ttl": "5m"}}, {}),
            ("kimi", {"prompt_cache_options": {"mode": "explicit", "ttl": "5m"}}, {"cache_ttl": "1h"}),
            ("deepseek", {"prompt_cache_options": {"ttl": "1h"}}, {"tier": "peak"}),
            ("kimi", {"model": "kimi-k3-other-model"}, {}),
            ("kimi", {"model": "kimi-k3.1-pro"}, {}),
            ("deepseek", {"model": "deepseek-other"}, {"tier": "peak"}),
            ("kimi", {"stream": True}, {}),
            ("kimi", {"provider": "other"}, {}),
            ("kimi", {"tier": "offpeak"}, {}),
            ("kimi", {"price_tier": "5m"}, {}),
            ("kimi", {"cache_ttl": "5m"}, {"cache_ttl": "1h"}),
        ]
        for i, (provider, extra, kw) in enumerate(forbidden_payloads):
            with self.subTest(i=i, extra=extra):
                kwargs = dict(kw)
                if provider == "deepseek":
                    kwargs.setdefault("tier", "peak")
                with self.assertRaises(ValueError):
                    gw.chat("u1", provider, "p", f"lg-{i}", f"eb-{i}", MSGS, extra_body=extra, **kwargs)
        self.assertEqual(len(t.calls), 0)
        self.assertEqual(gw.get_user_attempts("u1"), [])

        # Allowed tuning parameters still pass and never alter the resolved cache tier.
        t.push(200, ok_body(kimi_usage(cached=0), model="kimi-k3.2-flash"))
        gw.chat("u1", "kimi", "p", "lg-ok", "eb-ok", MSGS, cache_ttl="1h",
                extra_body={"temperature": 0.3, "max_tokens": 256})
        self.assertEqual(t.calls[0].payload["model"], "kimi-k3.2-flash")
        self.assertEqual(t.calls[0].payload["prompt_cache_options"], {"mode": "implicit", "ttl": "1h"})
        self.assertEqual(t.calls[0].payload["temperature"], 0.3)
        self.assertEqual(gw.ledger.get_attempt("eb-ok")["price_tier"], "1h")

    def test_custom_build_payload_cannot_switch_registered_model(self):
        def build_wrong_model(model, messages, extra_body, price_tier):
            return {"model": "unregistered-pricier-model", "messages": messages, "stream": False}

        spec = ProviderSpec(
            name="deepseek",
            url="https://api.deepseek.com/chat/completions",
            model="deepseek-flash",
            api_key_env="DEEPSEEK_API_KEY",
            resolve_tier=lambda tier, ttl: tier or "peak",
            build_payload=build_wrong_model,
            parse_usage=lambda usage, tier: (None, None),
        )
        providers = {"deepseek": spec}
        t = FakeTransport()
        gw = self.make_gw(t, providers=providers)
        with self.assertRaises(ValueError):
            gw.chat("u1", "deepseek", "p", "l", "model-swap", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 0)
        self.assertIsNone(gw.ledger.get_attempt("model-swap"))


class PricingAndUsageTests(GatewayTestBase):
    def test_ds_offpeak_hit_and_reasoning_not_double_counted(self):
        t = FakeTransport()
        u = ds_usage(p=100, c=20, hit=80, reasoning=10, safety=2)
        t.push(200, ok_body(u))
        gw = self.make_gw(t)
        res = gw.chat("u1", "deepseek", "p", "l1", "a1", MSGS, tier="offpeak")
        self.assertEqual(res.usage.uncached_tokens, 20)
        self.assertEqual(res.usage.cache_read_tokens, 80)
        self.assertEqual(res.usage.cache_write_tokens, 0)
        self.assertEqual(res.usage.reasoning_tokens, 10)
        self.assertEqual(res.usage.safety_tokens, 2)
        self.assertEqual(res.usage.total_tokens, 120)
        # 20*1000 + 80*20 + 20*4000; reasoning/safety NOT added on top of completion
        self.assertEqual(res.costs.cost_uncached_nano, 20000)
        self.assertEqual(res.costs.cost_cache_read_nano, 1600)
        self.assertEqual(res.costs.cost_cache_write_nano, 0)
        self.assertEqual(res.costs.cost_output_nano, 80000)
        self.assertEqual(res.total_cost_nano, 101600)
        row = gw.ledger.get_attempt("a1")
        self.assertEqual(row["total_cost_nano"], 101600)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["price_tier"], "offpeak")
        self.assertEqual(row["price_version"], "2026-12-23")
        self.assertIsNotNone(row["finished_at"])
        self.assertIsInstance(row["latency_ms"], int)
        self.assertTrue(row["created_at"].endswith("Z"))

    def test_ds_peak_pricing(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=80)))
        gw = self.make_gw(t)
        res = gw.chat("u1", "deepseek", "p", "l1", "a1", MSGS, tier="peak")
        # 20*2000 + 80*40 + 20*8000 = 40000 + 3200 + 160000
        self.assertEqual(res.total_cost_nano, 203200)
        self.assertEqual(res.price_tier, "peak")

    def test_ds_miss_only_and_cached_tokens_compat_and_consistency(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=100, c=10, miss=30)))
        t.push(200, ok_body(ds_usage(p=100, c=10, cached=60)))
        t.push(200, ok_body(ds_usage(p=100, c=10, hit=70, cached=70)))
        gw = self.make_gw(t)
        r1 = gw.chat("u1", "deepseek", "p", "l1", "a1", MSGS, tier="offpeak")
        self.assertEqual((r1.usage.uncached_tokens, r1.usage.cache_read_tokens), (30, 70))
        self.assertEqual(r1.total_cost_nano, 30 * 1000 + 70 * 20 + 10 * 4000)

        r2 = gw.chat("u1", "deepseek", "p", "l2", "a2", MSGS, tier="peak")
        self.assertEqual((r2.usage.uncached_tokens, r2.usage.cache_read_tokens), (40, 60))
        self.assertEqual(r2.total_cost_nano, 40 * 2000 + 60 * 40 + 10 * 8000)

        r3 = gw.chat("u1", "deepseek", "p", "l3", "a3", MSGS, tier="offpeak")
        self.assertEqual((r3.usage.uncached_tokens, r3.usage.cache_read_tokens), (30, 70))

    def test_ds_official_hit_and_miss_returned_together(self):
        official = ds_usage(p=7, c=11, hit=0, miss=7, cached=0)
        self.assertEqual(official["prompt_tokens"] + official["completion_tokens"], 18)
        t = FakeTransport()
        t.push(200, ok_body(official, model="deepseek-flash", resp_id="official-1"))
        t.push(200, ok_body(ds_usage(p=7, c=11, hit=3, miss=4, cached=3), resp_id="nz-cached"))
        t.push(200, ok_body(ds_usage(p=7, c=11, hit=3, miss=4), resp_id="nz-no-cached"))
        t.push(200, ok_body(ds_usage(p=100, c=10, hit=60, miss=40, cached=60), resp_id="nz-large"))
        gw = self.make_gw(t)

        r0 = gw.chat("u1", "deepseek", "p", "l0", "ds-official", MSGS, tier="offpeak")
        self.assertEqual(
            (r0.usage.prompt_tokens, r0.usage.cache_read_tokens, r0.usage.uncached_tokens,
             r0.usage.cache_write_tokens, r0.usage.completion_tokens, r0.usage.total_tokens),
            (7, 0, 7, 0, 11, 18),
        )
        self.assertEqual(r0.total_cost_nano, 7 * 1000 + 0 * 20 + 11 * 4000)
        self.assertEqual(r0.total_cost_nano, 51_000)

        r1 = gw.chat("u1", "deepseek", "p", "l1", "ds-nz1", MSGS, tier="peak")
        self.assertEqual((r1.usage.uncached_tokens, r1.usage.cache_read_tokens), (4, 3))
        self.assertEqual(r1.total_cost_nano, 4 * 2000 + 3 * 40 + 11 * 8000)

        r2 = gw.chat("u1", "deepseek", "p", "l2", "ds-nz2", MSGS, tier="offpeak")
        self.assertEqual((r2.usage.uncached_tokens, r2.usage.cache_read_tokens), (4, 3))

        r3 = gw.chat("u1", "deepseek", "p", "l3", "ds-nz3", MSGS, tier="offpeak")
        self.assertEqual((r3.usage.uncached_tokens, r3.usage.cache_read_tokens), (40, 60))
        self.assertEqual(r3.total_cost_nano, 40 * 1000 + 60 * 20 + 10 * 4000)

        summary = gw.get_user_summary("u1")
        self.assertEqual(summary["unknown_count"], 0)
        self.assertEqual(summary["total_cost_nano"], sum([51_000, r1.total_cost_nano, r2.total_cost_nano, r3.total_cost_nano]))

    def test_ds_cache_contradictions_and_missing_breakdown_unknown_price(self):
        bad_cases = [
            ds_usage(p=100, c=10, hit=60, miss=50),             # hit + miss != prompt_tokens (110 != 100)
            ds_usage(p=100, c=10, hit=40, miss=40),             # hit + miss != prompt_tokens (80 != 100)
            ds_usage(p=100, c=10, hit=60, miss=40, cached=50),  # cached_tokens != hit (50 != 60)
            ds_usage(p=100, c=10),                              # missing breakdown -> never guess
            ds_usage(p=100, c=10, hit=60, cached=50),           # conflicting cached_tokens
            ds_usage(p=100, c=10, miss=40, cached=50),          # conflicting cached_tokens with miss
            ds_usage(p=100, c=10, hit=101),                     # hit > prompt
            ds_usage(p=100, c=10, miss=120),                    # miss > prompt
            ds_usage(p=100, c=10, cached=-1),                   # negative cached
            ds_usage(p=100, c=10, hit=-1, miss=101),            # negative hit
            ds_usage(p=100, c=10, hit=60, miss=-10),            # negative miss
            ds_usage(p=100, c=10, hit=True, miss=99),           # bool hit is not an int
            ds_usage(p=100, c=10, hit=60.0, miss=40),           # float hit is not an int
            ds_usage(p=100, c=10, hit="60", miss=40),           # string hit is not an int
            ds_usage(p=7, c=11, hit=0, miss=8, cached=0),       # official-shaped but sum 8 != 7
            ds_usage(p=7, c=11, hit=0, miss=7, cached=1),       # official-shaped but cached 1 != hit 0
        ]
        for i, u in enumerate(bad_cases):
            t = FakeTransport()
            t.push(200, ok_body(u, resp_id=f"r{i}"))
            with self.subTest(i=i):
                gw = self.make_gw(t, db_path=str(self.tmp_dir / f"ds-bad-{i}.sqlite3"))
                with self.assertRaises(InvalidUsageError) as ctx:
                    gw.chat("u1", "deepseek", "p", "l", f"bad-{i}", MSGS, tier="offpeak")
                self.assertIsInstance(ctx.exception, UsageError)
                row = gw.ledger.get_attempt(f"bad-{i}")
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["error_code"], "invalid_usage")
                self.assertIsNone(row["total_cost_nano"])
                self.assertIsNone(row["cost_uncached_nano"])
                self.assertIsNone(row["prompt_tokens"])
                self.assertEqual(row["response_id"], f"r{i}")
                s = gw.get_user_summary("u1")
                self.assertEqual(s["unknown_count"], 1)
                self.assertEqual(s["calls"], 1)
                self.assertEqual(s["total_cost_nano"], 0)
                self.assertEqual(len(t.calls), 1)

    def test_kimi_historical_cache_pricing_5m_1h_and_omitted_defaults_offline_parser(self):
        # Historical Kimi K3.1 Pro pricing verified purely offline on parse_kimi_usage.
        u_full = kimi_usage(p=100, c=50, cached=40, write=20, reasoning=30)
        u_5 = parse_kimi_usage(u_full, "5m")
        u_1 = parse_kimi_usage(u_full, "1h")
        b5, c5 = u_5
        b1, c1 = u_1

        # 5m: uncached=40, read=40, write=20, output=50
        self.assertEqual(b5.uncached_tokens, 40)
        self.assertEqual(c5.cost_uncached_nano, 40 * 13000)
        self.assertEqual(c5.cost_cache_read_nano, 40 * 1300)
        self.assertEqual(c5.cost_cache_write_nano, 20 * 13000)
        self.assertEqual(c5.cost_output_nano, 50 * 68000)
        self.assertEqual(c5.total_cost_nano, 520000 + 52000 + 260000 + 3400000)
        self.assertIsNone(b5.safety_tokens)

        # 1h: write rate doubles 13 -> 26
        self.assertEqual(c1.total_cost_nano, 520000 + 52000 + 20 * 26000 + 3400000)
        self.assertEqual(c1.total_cost_nano - c5.total_cost_nano, 20 * (26000 - 13000))

        u_op = kimi_usage(p=100, c=20, cached=25)
        b_op, c_op = parse_kimi_usage(u_op, "5m")
        self.assertEqual((b_op.uncached_tokens, b_op.cache_write_tokens), (75, 0))
        self.assertEqual(c_op.total_cost_nano, 75 * 13000 + 25 * 1300 + 20 * 68000)

        u_oa = kimi_usage(p=100, c=20, include_details=False)
        b_oa, _ = parse_kimi_usage(u_oa, "5m")
        self.assertEqual((b_oa.uncached_tokens, b_oa.cache_read_tokens), (100, 0))

        # Flash uses identical usage normalization but never Pro prices.
        for raw in (u_full, u_op, u_oa):
            fb, fc = parse_kimi_flash_usage(raw, "1h")
            pb, _ = parse_kimi_usage(raw, "1h")
            self.assertEqual(fb.as_dict(), pb.as_dict())
            self.assertIsNone(fc)

    def test_kimi_flash_cache_options_usage_recorded_cost_unknown(self):
        t = FakeTransport()
        t.push(200, ok_body(kimi_usage(p=100, c=50, cached=40, write=20, reasoning=30), model="kimi-k3.2-flash"))
        t.push(200, ok_body(kimi_usage(p=100, c=50, cached=40, write=20), model="kimi-k3.2-flash"))
        gw = self.make_gw(t)
        r5 = gw.chat("u1", "kimi", "p", "l1", "k1", MSGS, cache_ttl="5m")
        r1 = gw.chat("u1", "kimi", "p", "l2", "k2", MSGS, cache_ttl="1h")
        self.assertIsNone(r5.costs)
        self.assertIsNone(r5.total_cost_nano)
        self.assertIsNone(r5.cost_nano)
        self.assertEqual(r5.price_version, KIMI_FLASH_PRICE_VERSION)
        self.assertEqual(r5.price_tier, "5m")
        self.assertEqual(r1.price_tier, "1h")
        self.assertIsNone(r1.total_cost_nano)
        for r in (r5, r1):
            self.assertEqual(r.usage.prompt_tokens, 100)
            self.assertEqual(r.usage.uncached_tokens, 40)
            self.assertEqual(r.usage.cache_read_tokens, 40)
            self.assertEqual(r.usage.cache_write_tokens, 20)
            self.assertEqual(r.usage.completion_tokens, 50)
        self.assertEqual(gw.get_user_summary("u1")["unknown_count"], 2)

    def test_kimi_top_level_cached_tokens_and_both_equal_exact_cost(self):
        top_only_no_details = kimi_usage(p=100, c=50, include_details=False)
        top_only_no_details["cached_tokens"] = 40

        top_only_with_details = kimi_usage(p=200, c=50, write=20)
        top_only_with_details["cached_tokens"] = 30
        top_only_with_details["cache_write_tokens"] = 99

        both_equal = kimi_usage(p=200, c=50, cached=40, write=10)
        both_equal["cached_tokens"] = 40

        top_write_ignored = kimi_usage(p=100, c=10, include_details=False)
        top_write_ignored["cached_tokens"] = 20
        top_write_ignored["cache_write_tokens"] = 50

        raw_cases = (top_only_no_details, top_only_with_details, both_equal, top_write_ignored)
        cases = [
            # (attempt_id, cache_ttl, p, uncached, read, write, c, total_tokens,
            #  c_uncached, c_read, c_write, c_output, total_cost)
            ("km-top-0", "5m", 100, 60, 40, 0, 50, 150, 780_000, 52_000, 0, 3_400_000, 4_232_000),
            ("km-top-1", "1h", 200, 150, 30, 20, 50, 250, 1_950_000, 39_000, 520_000, 3_400_000, 5_909_000),
            ("km-top-2", "5m", 200, 150, 40, 10, 50, 250, 1_950_000, 52_000, 130_000, 3_400_000, 5_532_000),
            ("km-top-3", "5m", 100, 80, 20, 0, 10, 110, 1_040_000, 26_000, 0, 680_000, 1_746_000),
        ]
        # Historical Pro exact cost tuples verified offline via parse_kimi_usage.
        for raw_u, case in zip(raw_cases, cases):
            ttl = case[1]
            _, costs = parse_kimi_usage(raw_u, ttl)
            self.assertEqual(
                (costs.cost_uncached_nano, costs.cost_cache_read_nano, costs.cost_cache_write_nano,
                 costs.cost_output_nano, costs.total_cost_nano),
                case[8:13],
            )

        t = FakeTransport()
        for i, u in enumerate(raw_cases):
            t.push(200, ok_body(u, model="kimi-k3.2-flash", resp_id=f"km-top-{i}"))
        gw = self.make_gw(t)

        for case in cases:
            aid, ttl, p, uncached, read, write, c, t_tokens = case[:8]
            with self.subTest(aid=aid):
                res = gw.chat("u1", "kimi", "p", f"log-{aid}", aid, MSGS, cache_ttl=ttl)
                self.assertEqual(
                    (res.usage.prompt_tokens, res.usage.uncached_tokens, res.usage.cache_read_tokens,
                     res.usage.cache_write_tokens, res.usage.completion_tokens, res.usage.total_tokens),
                    (p, uncached, read, write, c, t_tokens),
                )
                self.assertIsNone(res.costs)
                self.assertIsNone(res.total_cost_nano)
                row = gw.ledger.get_attempt(aid)
                self.assertEqual(row["status"], "succeeded")
                self.assertEqual(row["cache_read_tokens"], read)
                self.assertEqual(row["cache_write_tokens"], write)
                self.assertIsNone(row["total_cost_nano"])

        self.assertEqual(len(t.calls), 4)
        summary = gw.get_user_summary("u1")
        self.assertEqual(
            (summary["calls"], summary["unknown_count"], summary["prompt_tokens"],
             summary["uncached_tokens"], summary["cache_read_tokens"], summary["cache_write_tokens"],
             summary["total_cost_nano"]),
            (4, 4, 600, 440, 130, 30, 0),
        )

    def test_kimi_cached_tokens_conflict_and_over_prompt_unknown_in_ledger(self):
        conflict_40_30 = kimi_usage(p=100, c=10, cached=30)
        conflict_40_30["cached_tokens"] = 40
        conflict_0_40 = kimi_usage(p=100, c=10, cached=40)
        conflict_0_40["cached_tokens"] = 0
        conflict_40_0 = kimi_usage(p=100, c=10, cached=0)
        conflict_40_0["cached_tokens"] = 40

        equal_but_over = kimi_usage(p=100, c=10, cached=60, write=50)
        equal_but_over["cached_tokens"] = 60

        top_only_over = kimi_usage(p=100, c=10, include_details=False)
        top_only_over["cached_tokens"] = 101

        top_and_write_over = kimi_usage(p=100, c=10, write=30)
        top_and_write_over["cached_tokens"] = 80

        bad_cases = [conflict_40_30, conflict_0_40, conflict_40_0, equal_but_over, top_only_over, top_and_write_over]
        t = FakeTransport()
        for i, u in enumerate(bad_cases):
            t.push(200, ok_body(u, model="kimi-k3.1-pro", resp_id=f"km-bad-{i}"))
        gw = self.make_gw(t)

        for i in range(len(bad_cases)):
            aid = f"km-bad-{i}"
            with self.subTest(aid=aid), self.assertRaises(InvalidUsageError):
                gw.chat("u1", "kimi", "p", f"log-{i}", aid, MSGS, cache_ttl="5m")
            row = gw.ledger.get_attempt(aid)
            self.assertEqual((row["status"], row["error_code"]), ("failed", "invalid_usage"))
            self.assertIsNone(row["total_cost_nano"])
            self.assertIsNone(row["cost_uncached_nano"])
            self.assertIsNone(row["prompt_tokens"])
            self.assertIsNone(row["cache_read_tokens"])
            self.assertEqual(row["response_id"], f"km-bad-{i}")

        self.assertEqual(len(t.calls), len(bad_cases))
        summary = gw.get_user_summary("u1")
        self.assertEqual(
            (summary["calls"], summary["unknown_count"], summary["prompt_tokens"], summary["total_cost_nano"]),
            (len(bad_cases), len(bad_cases), 0, 0),
        )

    def test_kimi_top_level_cached_tokens_non_integer_rejected(self):
        invalid_top_values = [True, False, 40.0, "40", -1, MAX_TOKENS + 1]
        t = FakeTransport()
        expected = []
        for i, val in enumerate(invalid_top_values):
            u = kimi_usage(p=100, c=10, include_details=False)
            u["cached_tokens"] = val
            t.push(200, ok_body(u, model="kimi-k3.1-pro", resp_id=f"km-nonint-{i}"))
            expected.append(f"km-nonint-{i}")

        nested_bad_with_top_ok = kimi_usage(p=100, c=10)
        nested_bad_with_top_ok["cached_tokens"] = 40
        nested_bad_with_top_ok["prompt_tokens_details"]["cached_tokens"] = True
        t.push(200, ok_body(nested_bad_with_top_ok, model="kimi-k3.1-pro", resp_id="km-nonint-nested"))
        expected.append("km-nonint-nested")

        gw = self.make_gw(t)
        for aid in expected:
            with self.subTest(aid=aid), self.assertRaises(InvalidUsageError):
                gw.chat("u1", "kimi", "p", f"log-{aid}", aid, MSGS)
            row = gw.ledger.get_attempt(aid)
            self.assertEqual((row["status"], row["error_code"]), ("failed", "invalid_usage"))
            self.assertIsNone(row["total_cost_nano"])
        self.assertEqual(gw.get_user_summary("u1")["unknown_count"], len(expected))

    def test_kimi_cache_exceeding_prompt_is_unknown(self):
        t = FakeTransport()
        t.push(200, ok_body(kimi_usage(p=100, c=10, cached=80, write=30)))
        gw = self.make_gw(t)
        with self.assertRaises(InvalidUsageError):
            gw.chat("u1", "kimi", "p", "l1", "k1", MSGS)
        row = gw.ledger.get_attempt("k1")
        self.assertEqual(row["error_code"], "invalid_usage")
        self.assertIsNone(row["total_cost_nano"])
        self.assertEqual(gw.get_user_summary("u1")["unknown_count"], 1)

    def test_invalid_token_values_and_reconciliation(self):
        invalid_usages = [
            {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 101, "prompt_cache_hit_tokens": 0},
            {"prompt_tokens": -1, "completion_tokens": 1, "total_tokens": 0, "prompt_cache_hit_tokens": 0},
            {"prompt_tokens": True, "completion_tokens": 1, "total_tokens": 2, "prompt_cache_hit_tokens": 0},
            {"prompt_tokens": 10.5, "completion_tokens": 1, "total_tokens": 11.5, "prompt_cache_hit_tokens": 0},
            {"prompt_tokens": MAX_TOKENS + 1, "completion_tokens": 1, "total_tokens": MAX_TOKENS + 2, "prompt_cache_hit_tokens": 0},
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
             "prompt_cache_hit_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 6}},
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
             "prompt_cache_hit_tokens": 10, "completion_tokens_details": {"safety_tokens": -2}},
            {"prompt_tokens": 10, "completion_tokens": 5},  # missing total_tokens
            "not-a-dict",
        ]
        t = FakeTransport()
        for i, u in enumerate(invalid_usages):
            body = ok_body(u) if isinstance(u, dict) else {"id": "x", "model": "m", "usage": u}
            t.push(200, body)
        gw = self.make_gw(t)
        for i in range(len(invalid_usages)):
            with self.subTest(i=i), self.assertRaises(InvalidUsageError):
                gw.chat("u1", "deepseek", "p", "l", f"inv-{i}", MSGS, tier="peak")
        s = gw.get_user_summary("u1")
        self.assertEqual(s["calls"], len(invalid_usages))
        self.assertEqual(s["unknown_count"], len(invalid_usages))
        self.assertEqual(s["total_cost_nano"], 0)
        self.assertEqual(s["prompt_tokens"], 0)

    def test_missing_usage_unknown_and_tracked(self):
        t = FakeTransport()
        body = ok_body(ds_usage(hit=1))
        del body["usage"]
        t.push(200, body)
        body2 = ok_body(ds_usage(hit=1))
        body2["usage"] = None
        t.push(200, body2)
        gw = self.make_gw(t)
        for i in (1, 2):
            with self.assertRaises(MissingUsageError):
                gw.chat("u1", "deepseek", "p", "l", f"m{i}", MSGS, tier="peak")
        for i in (1, 2):
            row = gw.ledger.get_attempt(f"m{i}")
            self.assertEqual(row["status"], "failed")
            self.assertEqual(row["error_code"], "missing_usage")
            self.assertIsNone(row["total_cost_nano"])
            self.assertEqual(row["response_model"], "deepseek-flash")
        s = gw.get_user_summary("u1")
        self.assertEqual((s["calls"], s["unknown_count"]), (2, 2))

    def test_empty_content_with_valid_usage_accounted(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=10, c=5, hit=4), content="", resp_id="empty-1"))
        b2 = ok_body(kimi_usage(p=10, c=3, cached=2), content=None, model="kimi-k3.2-flash", resp_id="empty-2")
        b2["choices"][0]["finish_reason"] = "length"
        t.push(200, b2)
        gw = self.make_gw(t)
        r1 = gw.chat("u1", "deepseek", "p", "l1", "e1", MSGS, tier="peak")
        r2 = gw.chat("u1", "kimi", "p", "l2", "e2", MSGS)
        self.assertEqual(r1[ "choices" ][0]["message"]["content"], "")
        self.assertIsNone(r2.get("choices")[0]["message"]["content"])
        self.assertEqual(r1.total_cost_nano, 6 * 2000 + 4 * 40 + 5 * 8000)
        self.assertIsNone(r2.total_cost_nano)
        self.assertEqual(r2.usage.completion_tokens, 3)
        self.assertEqual(r2.usage.total_tokens, 13)
        s = gw.get_user_summary("u1")
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["unknown_count"], 1)
        self.assertEqual(s["total_cost_nano"], r1.total_cost_nano)


class FailureRetryIdempotencyTests(GatewayTestBase):
    def test_http_error_timeout_transport_error_no_retry_unknown_cost(self):
        t = FakeTransport()
        t.push(500, {"error": {"message": "SECRET_RAW_PROVIDER_ERROR"}})
        t.push(429, b"rate limited")
        t.push(302, b"redirect not followed")
        t.queue.append(TimeoutError("socket timeout with sk-test-FAKE-DS-KEY-111111"))
        t.queue.append(RuntimeError("connection reset by peer with prompt payload"))
        gw = self.make_gw(t, timeout=3.0)

        for aid, expected_exc in [
            ("f1", ProviderHTTPError),
            ("f2", ProviderHTTPError),
            ("f3", ProviderHTTPError),
            ("f4", ProviderTimeoutError),
            ("f5", TransportError),
        ]:
            with self.assertRaises(expected_exc) as ctx:
                gw.chat("u1", "deepseek", "p", "log-shared", aid, MSGS, tier="offpeak")
            self.assertNotIn(FAKE_DS_KEY, str(ctx.exception))
            self.assertNotIn("SECRET_RAW_PROVIDER_ERROR", str(ctx.exception))

        self.assertEqual(len(t.calls), 5)  # no implicit retries
        self.assertEqual(t.calls[2].payload["stream"], False)

        expected_codes = ["http_error", "http_error", "http_error", "timeout", "transport_error"]
        for i, aid in enumerate(["f1", "f2", "f3", "f4", "f5"]):
            row = gw.ledger.get_attempt(aid)
            self.assertEqual(row["status"], "failed")
            self.assertEqual(row["error_code"], expected_codes[i])
            self.assertIsNone(row["total_cost_nano"])
            self.assertIsNone(row["response_id"])
            self.assertIsNotNone(row["finished_at"])
            self.assertIsInstance(row["latency_ms"], int)
        self.assertEqual(gw.ledger.get_attempt("f1")["http_status"], 500)
        self.assertEqual(gw.ledger.get_attempt("f2")["http_status"], 429)
        self.assertEqual(gw.ledger.get_attempt("f3")["http_status"], 302)
        s = gw.get_user_summary("u1")
        self.assertEqual((s["calls"], s["unknown_count"], s["in_flight_count"]), (5, 5, 0))
        self.assertEqual(s["total_cost_nano"], 0)

    def test_invalid_json_and_non_dict_response(self):
        t = FakeTransport()
        t.push(200, b"<html>not json</html>")
        t.push(200, [1, 2, 3])
        gw = self.make_gw(t)
        with self.assertRaises(InvalidResponseError):
            gw.chat("u1", "deepseek", "p", "l", "j1", MSGS, tier="peak")
        with self.assertRaises(InvalidResponseError):
            gw.chat("u1", "deepseek", "p", "l", "j2", MSGS, tier="peak")
        rows = gw.get_user_attempts("u1")
        self.assertEqual([r["error_code"] for r in rows], ["invalid_json", "invalid_response"])
        self.assertTrue(all(r["total_cost_nano"] is None for r in rows))

    def test_missing_api_key_no_request_and_failed_tracked(self):
        t = FakeTransport()
        gw = self.make_gw(t, env={})
        with self.assertRaises(MissingAPIKeyError):
            gw.chat("u1", "deepseek", "p", "l", "nk1", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 0)
        row = gw.ledger.get_attempt("nk1")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_code"], "missing_api_key")
        self.assertIsNone(row["total_cost_nano"])
        with self.assertRaises(DuplicateAttemptError):
            gw.chat("u1", "deepseek", "p", "l", "nk1", MSGS, tier="peak")

    def test_duplicate_attempt_rejected_and_logical_retry_allowed(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=10, c=5, miss=10)))
        t.push(200, ok_body(ds_usage(p=10, c=6, miss=10)))
        gw = self.make_gw(t)
        r1 = gw.chat("u1", "deepseek", "p", "logical-1", "att-1", MSGS, tier="offpeak")
        with self.assertRaises(DuplicateAttemptError):
            gw.chat("u1", "deepseek", "p", "logical-1", "att-1", MSGS, tier="offpeak")
        self.assertEqual(len(t.calls), 1)

        # Retry uses a NEW attempt_id with the SAME logical_id.
        r2 = gw.chat("u1", "deepseek", "p", "logical-1", "att-2", MSGS, tier="offpeak")
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(r1.logical_id, r2.logical_id)
        self.assertEqual(r2.total_cost_nano, 10 * 1000 + 6 * 4000)
        s = gw.get_user_summary("u1")
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["completion_tokens"], 11)
        self.assertEqual(s["unknown_count"], 0)

    def test_validation_errors_do_not_consume_attempt_id(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=10, c=1, hit=0)))
        gw = self.make_gw(t)
        with self.assertRaises(ValueError):
            gw.chat("u1", "deepseek", "p", "l", "v1", MSGS)  # missing explicit tier
        with self.assertRaises(ValueError):
            gw.chat("u1", "deepseek", "p", "l", "v1", MSGS, tier="midnight")
        with self.assertRaises(ValueError):
            gw.chat("u1", "kimi", "p", "l", "v2", MSGS, cache_ttl="2h")
        with self.assertRaises(UnknownProviderError):
            gw.chat("u1", "openai", "p", "l", "v3", MSGS)
        with self.assertRaises(ValueError):
            gw.chat("u1", "deepseek", "p", "l", "v1", MSGS, tier="peak", extra_body={"model": "hack"})
        self.assertEqual(len(t.calls), 0)
        self.assertEqual(gw.get_user_attempts("u1"), [])
        # attempt_id still usable after client-side validation failure
        gw.chat("u1", "deepseek", "p", "l", "v1", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 1)


class QuerySummaryIsolationTests(GatewayTestBase):
    def test_two_users_two_providers_isolation_and_summaries(self):
        t = FakeTransport()
        # u1 deepseek offpeak: p=100(hit=60), c=20 -> uncached 40, read 60
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=60, reasoning=8)))
        # u1 kimi 5m: p=100(cached=40, write=10), c=30 -> uncached 50
        t.push(200, ok_body(kimi_usage(p=100, c=30, cached=40, write=10), model="kimi-k3.2-flash"))
        # u2 deepseek peak: p=50(miss=50), c=10
        t.push(200, ok_body(ds_usage(p=50, c=10, miss=50), resp_id="u2-ds"))
        # u2 kimi 1h: fails HTTP 503 -> unknown
        t.push(503, {"error": "down"})

        gw = self.make_gw(t)
        r1d = gw.chat("u1", "deepseek", "p", "l1", "u1-ds", MSGS, tier="offpeak")
        r1k = gw.chat("u1", "kimi", "p", "l2", "u1-km", MSGS, cache_ttl="5m")
        r2d = gw.chat("u2", "deepseek", "p", "l3", "u2-ds", MSGS, tier="peak")
        with self.assertRaises(ProviderHTTPError):
            gw.chat("u2", "kimi", "p", "l4", "u2-km", MSGS, cache_ttl="1h")

        # Global uniqueness across users too
        with self.assertRaises(DuplicateAttemptError):
            gw.chat("u2", "deepseek", "p", "l5", "u1-ds", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 4)

        u1_rows = gw.get_user_attempts("u1")
        self.assertEqual({r["attempt_id"] for r in u1_rows}, {"u1-ds", "u1-km"})
        self.assertTrue(all(r["user_id"] == "u1" for r in u1_rows))
        u2_rows = gw.get_user_attempts("u2")
        self.assertEqual({r["attempt_id"] for r in u2_rows}, {"u2-ds", "u2-km"})

        self.assertIsNone(r1k.total_cost_nano)
        self.assertEqual(r1k.usage.uncached_tokens, 50)
        # 按用户汇总
        s1 = gw.get_user_summary("u1")
        self.assertEqual(s1["user_id"], "u1")
        self.assertEqual(s1["calls"], 2)
        self.assertEqual(s1["unknown_count"], 1)
        self.assertEqual(s1["prompt_tokens"], 200)
        self.assertEqual(s1["completion_tokens"], 50)
        self.assertEqual(s1["total_tokens"], 250)
        self.assertEqual(s1["uncached_tokens"], 40 + 50)
        self.assertEqual(s1["cache_read_tokens"], 60 + 40)
        self.assertEqual(s1["cache_write_tokens"], 10)
        self.assertEqual(s1["reasoning_tokens"], 8)
        self.assertEqual(s1["total_cost_nano"], r1d.total_cost_nano)

        s2 = gw.get_user_summary("u2")
        self.assertEqual(s2["calls"], 2)
        self.assertEqual(s2["unknown_count"], 1)
        self.assertEqual(s2["total_cost_nano"], r2d.total_cost_nano)
        self.assertEqual(s2["cost_output_nano"], r2d.costs.cost_output_nano)

        # 按用户×provider
        up1 = gw.get_user_provider_summary("u1")
        self.assertEqual(set(up1), {"deepseek", "kimi"})
        self.assertEqual(up1["deepseek"]["total_cost_nano"], r1d.total_cost_nano)
        self.assertEqual(up1["kimi"]["total_cost_nano"], 0)
        self.assertEqual(up1["kimi"]["unknown_count"], 1)
        self.assertEqual(up1["deepseek"]["user_id"], "u1")

        up2 = gw.get_user_provider_summary("u2")
        self.assertEqual(up2["kimi"]["unknown_count"], 1)
        self.assertEqual(up2["kimi"]["total_cost_nano"], 0)
        self.assertEqual(up2["deepseek"]["unknown_count"], 0)

        # 按全平台 provider
        plat = gw.get_platform_provider_summary()
        self.assertEqual(set(plat), {"deepseek", "kimi"})
        self.assertEqual(plat["deepseek"]["calls"], 2)
        self.assertEqual(plat["deepseek"]["total_cost_nano"], r1d.total_cost_nano + r2d.total_cost_nano)
        self.assertEqual(plat["kimi"]["calls"], 2)
        self.assertEqual(plat["kimi"]["unknown_count"], 2)
        self.assertEqual(plat["kimi"]["total_cost_nano"], 0)
        self.assertEqual(plat["kimi"]["prompt_tokens"], 100)
        # component sums never exceed total and reconcile on fully known groups
        ds_p = plat["deepseek"]
        self.assertEqual(
            ds_p["total_cost_nano"],
            ds_p["cost_uncached_nano"] + ds_p["cost_cache_read_nano"]
            + ds_p["cost_cache_write_nano"] + ds_p["cost_output_nano"],
        )

    def test_time_range_filter_datetime_and_iso_with_timezone(self):
        t0 = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
        current = [t0]

        t = FakeTransport()
        for i in range(4):
            t.push(200, ok_body(ds_usage(p=10, c=5, miss=10), resp_id=f"t{i}"))
        gw = self.make_gw(t, clock=lambda: current[0])
        for i in range(4):
            current[0] = t0 + timedelta(minutes=10 * i)
            gw.chat("u1", "deepseek", "p", f"l{i}", f"a{i}", MSGS, tier="offpeak")

        # Half-open [start, end): includes 10:10, excludes 10:20
        s_half = gw.get_user_summary(
            "u1",
            start=datetime(2026, 12, 23, 10, 10, tzinfo=timezone.utc),
            end="2026-12-23T10:20:00Z",
        )
        self.assertEqual(s_half["calls"], 1)
        self.assertEqual(s_half["completion_tokens"], 5)

        s_mid = gw.get_user_summary(
            "u1",
            start=datetime(2026, 12, 23, 10, 10, tzinfo=timezone.utc),
            end="2026-12-23T10:30:00Z",
        )
        self.assertEqual(s_mid["calls"], 2)
        self.assertEqual(s_mid["completion_tokens"], 10)
        self.assertEqual(s_mid["total_cost_nano"], 2 * (10 * 1000 + 5 * 4000))

        # Non-UTC offset string: 18:10 +08:00 == 10:10 UTC
        rows = gw.get_user_attempts("u1", start="2026-12-23T18:10:00+08:00", end="2026-12-23T10:20:00Z")
        self.assertEqual([r["attempt_id"] for r in rows], ["a1"])
        self.assertEqual([r["attempt_id"] for r in gw.get_user_attempts("u1", limit=2, offset=1)], ["a1", "a2"])
        self.assertEqual([r["attempt_id"] for r in gw.get_user_attempts("u1", offset=3)], ["a3"])

    def test_mixed_outcomes_summary_unknown_and_in_flight_counts(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=50, reasoning=10)))   # ok priced
        t.push(500, b"err")                                                 # failed http
        b3 = ok_body(ds_usage(p=100, c=20))                                 # missing cache breakdown
        t.push(200, b3)                                                     # invalid usage
        gw = self.make_gw(t)
        gw.chat("u1", "deepseek", "p", "l1", "ok1", MSGS, tier="peak")
        with self.assertRaises(ProviderHTTPError):
            gw.chat("u1", "deepseek", "p", "l2", "err1", MSGS, tier="peak")
        with self.assertRaises(InvalidUsageError):
            gw.chat("u1", "deepseek", "p", "l3", "iu1", MSGS, tier="peak")

        # Leave one attempt genuinely in_flight via blocking transport event.
        started = threading.Event()
        release = threading.Event()

        def blocking(req):
            started.set()
            release.wait(5)
            return HttpResponse(200, ok_body(ds_usage(p=10, c=5, miss=10)))

        t2 = FakeTransport()
        t2.handler = blocking
        gw2 = self.make_gw(t2)
        worker_result = {}

        def run_bg():
            worker_result["res"] = gw2.chat("u1", "deepseek", "p", "l4", "inflight1", MSGS, tier="peak")

        th = threading.Thread(target=run_bg)
        th.start()
        try:
            self.assertTrue(started.wait(3))
            # Both ledgers share same SQLite file: query via gw (first gateway's ledger) for u1
            s = gw.get_user_summary("u1")
            self.assertEqual(s["calls"], 4)
            self.assertEqual(s["in_flight_count"], 1)
            self.assertEqual(s["unknown_count"], 3)  # http + invalid_usage + in_flight
            self.assertEqual(s["prompt_tokens"], 100)  # only valid usage counted in token sums
            self.assertEqual(s["reasoning_tokens"], 10)
            self.assertEqual(s["completion_tokens"], 20)
            row_if = gw.ledger.get_attempt("inflight1")
            self.assertEqual(row_if["status"], "in_flight")
            self.assertIsNone(row_if["finished_at"])
            self.assertIsNone(row_if["latency_ms"])
        finally:
            release.set()
            th.join(5)
        self.assertEqual(gw.get_user_summary("u1")["unknown_count"], 2)


class PersistenceAndConcurrencyTests(GatewayTestBase):
    def test_cross_restart_persistence_and_duplicate_guard(self):
        t1 = FakeTransport()
        t1.push(200, ok_body(ds_usage(p=100, c=10, hit=20)))
        gw1 = self.make_gw(t1)
        r1 = gw1.chat("u1", "deepseek", "p", "logical-x", "restart-a1", MSGS, tier="offpeak")
        gw1.close()

        # Fresh transport & fresh Gateway instance on the SAME SQLite file
        t2 = FakeTransport()
        t2.push(200, ok_body(ds_usage(p=100, c=10, hit=20)))
        gw2 = self.make_gw(t2)
        with self.assertRaises(DuplicateAttemptError):
            gw2.chat("u1", "deepseek", "p", "logical-x", "restart-a1", MSGS, tier="offpeak")
        self.assertEqual(len(t2.calls), 0)
        # Retry with new attempt_id on same logical_id after restart
        gw2.chat("u1", "deepseek", "p", "logical-x", "restart-a2", MSGS, tier="offpeak")
        self.assertEqual(len(t2.calls), 1)
        s = gw2.get_user_summary("u1")
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["unknown_count"], 0)
        self.assertEqual(s["total_cost_nano"], 2 * r1.total_cost_nano)

    def test_concurrent_same_attempt_id_across_connections_exactly_once(self):
        n = 8
        t = FakeTransport()

        def slow_ok(req):
            time.sleep(0.03)
            return HttpResponse(200, ok_body(ds_usage(p=50, c=10, hit=10)))

        t.handler = slow_ok
        gateways = [self.make_gw(t) for _ in range(n)]
        barrier = threading.Barrier(n)
        outcomes = []
        out_lock = threading.Lock()

        def worker(i):
            barrier.wait(5)
            try:
                r = gateways[i].chat("u1", "deepseek", "p", "l1", "race-attempt", MSGS, tier="peak")
                with out_lock:
                    outcomes.append(("ok", r.total_cost_nano))
            except DuplicateAttemptError:
                with out_lock:
                    outcomes.append(("dup", None))
            except Exception as e:  # pragma: no cover
                with out_lock:
                    outcomes.append(("err", repr(e)))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(10)

        kinds = [k for k, _ in outcomes]
        self.assertEqual(kinds.count("ok"), 1, outcomes)
        self.assertEqual(kinds.count("dup"), n - 1, outcomes)
        self.assertEqual(len(t.calls), 1)
        rows = gateways[0].get_user_attempts("u1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "succeeded")

    def test_in_flight_visible_to_other_connection_and_crash_stays_in_flight(self):
        observed = {}

        def crashy(req):
            with SQLiteLedger(self.db_path) as other:
                row = other.get_attempt("crash-1")
                observed["status_during"] = row["status"]
                observed["cost_during"] = row["total_cost_nano"]
                s = other.get_user_summary("u1")
                observed["in_flight_during"] = s["in_flight_count"]
            raise KeyboardInterrupt("simulated process kill")

        t = FakeTransport()
        t.handler = crashy
        gw = self.make_gw(t)
        with self.assertRaises(KeyboardInterrupt):
            gw.chat("u1", "deepseek", "p", "l1", "crash-1", MSGS, tier="peak")
        self.assertEqual(observed, {"status_during": "in_flight", "cost_during": None, "in_flight_during": 1})
        gw.close()

        t2 = FakeTransport()
        gw2 = self.make_gw(t2)
        row = gw2.ledger.get_attempt("crash-1")
        self.assertEqual(row["status"], "in_flight")
        with self.assertRaises(DuplicateAttemptError):
            gw2.chat("u1", "deepseek", "p", "l1", "crash-1", MSGS, tier="peak")
        self.assertEqual(len(t2.calls), 0)
        s = gw2.get_user_summary("u1")
        self.assertEqual((s["in_flight_count"], s["unknown_count"]), (1, 1))


class TransportAndPrivacyTests(GatewayTestBase):
    def test_urllib_transport_non_stream_post_timeout_and_no_redirect(self):
        captured = {}

        class FakeHTTPResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"id": "r1"}'

            def getcode(self):
                return 200

        fake_opener = mock.Mock()
        fake_opener.open.return_value = FakeHTTPResp()

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return fake_opener

        with mock.patch("urllib.request.build_opener", side_effect=fake_build_opener):
            transport = UrllibTransport()

        req = HttpRequest(
            url="https://api.deepseek.com/chat/completions",
            headers={"Content-Type": "application/json", "Authorization": "Bearer k"},
            payload={"model": "deepseek-flash", "messages": MSGS, "stream": False},
            timeout=8.5,
        )
        resp = transport.send(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(fake_opener.open.call_count, 1)
        args, kwargs = fake_opener.open.call_args
        ureq = args[0]
        self.assertEqual(kwargs["timeout"], 8.5)
        self.assertEqual(ureq.get_method(), "POST")
        self.assertEqual(ureq.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(json.loads(ureq.data.decode("utf-8"))["stream"], False)
        self.assertEqual(ureq.get_header("Authorization"), "Bearer k")

        redirect_handlers = [h for h in captured["handlers"] if isinstance(h, _NoRedirectHandler)]
        self.assertEqual(len(redirect_handlers), 1)
        rh = redirect_handlers[0]
        self.assertIsNone(rh.redirect_request(ureq, None, 302, "Found", {}, "https://other.example/x"))
        mock_fp = mock.Mock()
        self.assertIsNone(rh.http_error_302(ureq, mock_fp, 302, "Found", {"location": "https://other.example/x"}))
        mock_fp.close.assert_not_called()  # never read/closed for follow-up; new URL never opened

        # Simulate opener raising HTTPError(302): returned as response without second open
        err = urllib.error.HTTPError(
            req.url, 302, "Found", {"Location": "https://other.example/x"}, io.BytesIO(b"redirect")
        )
        fake_opener.open.side_effect = err
        r302 = transport.send(req)
        self.assertEqual(r302.status_code, 302)
        self.assertEqual(fake_opener.open.call_count, 2)

    def test_real_opener_pipeline_never_follows_redirect_offline(self):
        opened_urls = []
        https_calls = []

        class Fake302Resp(io.BytesIO):
            status = 302
            code = 302
            msg = "Found"
            url = "https://api.deepseek.com/chat/completions"
            headers = {"location": "https://evil.example/steal"}

            def getcode(self):
                return self.status

            def geturl(self):
                return self.url

            def info(self):
                return self.headers

        class StubHTTPSHandler(urllib.request.HTTPSHandler):
            def http_open(self, req):
                raise AssertionError(f"unexpected plain HTTP open: {req.full_url}")

            def https_open(self, req):
                https_calls.append(req.full_url)
                opened_urls.append(req.full_url)
                return Fake302Resp(b"redirecting")

        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), StubHTTPSHandler(), _NoRedirectHandler()
        )
        transport = UrllibTransport()
        transport._opener = opener

        gw = Gateway(":memory:", transport=transport, env={"DEEPSEEK_API_KEY": FAKE_DS_KEY})
        self._gateways.append(gw)
        with mock.patch.object(http.client, "HTTPSConnection", side_effect=AssertionError("real HTTPS forbidden")), \
                mock.patch.object(http.client, "HTTPConnection", side_effect=AssertionError("real HTTP forbidden")):
            with self.assertRaises(ProviderHTTPError) as ctx:
                gw.chat("u1", "deepseek", "p", "l1", "redir-1", MSGS, tier="peak")
        self.assertEqual(ctx.exception.status_code, 302)
        # HTTPS was handled solely by our stub; only original URL opened once, redirect target untouched.
        self.assertEqual(https_calls, ["https://api.deepseek.com/chat/completions"])
        self.assertEqual(opened_urls, ["https://api.deepseek.com/chat/completions"])
        self.assertNotIn("https://evil.example/steal", opened_urls)
        row = gw.ledger.get_attempt("redir-1")
        self.assertEqual((row["status"], row["error_code"], row["http_status"]), ("failed", "http_error", 302))
        self.assertIsNone(row["total_cost_nano"])
        self.assertEqual(gw.get_user_summary("u1")["unknown_count"], 1)

    def test_no_secrets_messages_reasoning_or_raw_errors_persisted(self):
        canary_prompt = "SECRET_USER_PROMPT_7f3a9c"
        canary_answer = "SECRET_ASSISTANT_REPLY_2b8e1d"
        canary_cot = "SECRET_CHAIN_OF_THOUGHT_9c4f"
        canary_raw_err = "SECRET_RAW_TRANSPORT_ERROR_5d6e"
        canary_http_body = "SECRET_HTTP_BODY_8a2b"

        t = FakeTransport()
        t.push(200, ok_body(
            ds_usage(p=100, c=20, hit=50, reasoning=15),
            content=canary_answer,
            extra_msg={"reasoning_content": canary_cot},
        ))
        t.push(500, canary_http_body)
        t.queue.append(RuntimeError(f"boom {canary_raw_err} {FAKE_DS_KEY}"))
        t.push(200, ok_body(ds_usage(p=100, c=20), content=canary_answer))

        gw = self.make_gw(t)
        sensitive_msgs = [{"role": "user", "content": canary_prompt}]
        gw.chat("u1", "deepseek", "p", "l1", "p1", sensitive_msgs, tier="peak")
        with self.assertRaises(ProviderHTTPError):
            gw.chat("u1", "deepseek", "p", "l2", "p2", sensitive_msgs, tier="peak")
        with self.assertRaises(TransportError):
            gw.chat("u1", "deepseek", "p", "l3", "p3", sensitive_msgs, tier="peak")
        with self.assertRaises(InvalidUsageError):
            gw.chat("u1", "deepseek", "p", "l4", "p4", sensitive_msgs, tier="peak")
        gw.close()

        forbidden = [
            FAKE_DS_KEY, FAKE_KIMI_KEY, canary_prompt, canary_answer, canary_cot,
            canary_raw_err, canary_http_body, "reasoning_content", "Bearer",
        ]
        raw_bytes = Path(self.db_path).read_bytes()
        for f in forbidden:
            self.assertNotIn(f.encode("utf-8"), raw_bytes, f"leaked in raw sqlite file: {f}")

        conn = sqlite3.connect(self.db_path)
        try:
            dump_text = "\n".join(conn.iterdump())
        finally:
            conn.close()
        for f in forbidden:
            self.assertNotIn(f, dump_text, f"leaked in sqlite dump: {f}")


class ExtensibilityTests(GatewayTestBase):
    def test_register_custom_provider(self):
        def resolve_tier(tier, cache_ttl):
            return tier or "standard"

        def build(model, messages, extra_body, price_tier):
            return {"model": model, "messages": messages, "stream": False, "tier": price_tier}

        def parse_usage(usage, price_tier):
            b = UsageBreakdown(usage["p"], usage["p"], 0, 0, usage["c"], usage["p"] + usage["c"], None, None)
            c = CostBreakdown(usage["p"] * 10, 0, 0, usage["c"] * 20, usage["p"] * 10 + usage["c"] * 20)
            return b, c

        spec = ProviderSpec(
            name="custom",
            url="https://llm.internal.example/v1/chat",
            model="custom-model-v1",
            api_key_env="CUSTOM_API_KEY",
            resolve_tier=resolve_tier,
            build_payload=build,
            parse_usage=parse_usage,
        )
        t = FakeTransport()
        t.push(200, {"id": "c1", "model": "custom-model-v1", "usage": {"p": 12, "c": 3}})
        env = dict(TEST_ENV)
        env["CUSTOM_API_KEY"] = "fake-custom-key"
        gw = self.make_gw(t, env=env)
        gw.register_provider(spec)

        res = gw.chat("u1", "custom", "internal_eval", "l1", "c-att-1", MSGS)
        self.assertEqual(t.calls[0].url, "https://llm.internal.example/v1/chat")
        self.assertEqual(t.calls[0].headers["Authorization"], "Bearer fake-custom-key")
        self.assertEqual(res.total_cost_nano, 12 * 10 + 3 * 20)
        self.assertEqual(gw.get_platform_provider_summary()["custom"]["total_cost_nano"], 180)

        # Module-level helper registration into a custom registry
        from llm_gateway import register_provider
        registry: dict[str, ProviderSpec] = {}
        register_provider(spec, registry)
        self.assertIs(registry["custom"], spec)
        t.push(200, {"id": "c2", "model": "custom-model-v1", "usage": {"p": 12, "c": 3}})
        gw2 = Gateway(":memory:", transport=t, providers=registry, env=env)
        self._gateways.append(gw2)
        res2 = gw2.chat("u1", "custom", "p", "l2", "c-att-2", MSGS, tier="custom-tier")
        self.assertEqual(res2.price_tier, "custom-tier")

    def test_kimi_builtin_adapter_override_rejected_before_payload_ledger_or_network(self):
        def wrong_rates(usage, price_tier):
            b = UsageBreakdown(100, 100, 0, 0, 50, 150, None, None)
            return b, CostBreakdown(1, 2, 3, 4, 10)

        bad_specs = [
            # Audit repro: historical Pro parser, legacy key env, Pro model and Pro price version.
            replace(
                KIMI_SPEC, model="kimi-k3.1-pro", api_key_env="MOONSHOT_API_KEY",
                parse_usage=parse_kimi_usage, price_version=PRICE_VERSION,
            ),
            # Same Flash model, but historical Pro rate parser (and mismatched price_version retained).
            replace(KIMI_SPEC, parse_usage=parse_kimi_usage),
            # Same Flash model, but custom parser returning non-zero rates.
            replace(KIMI_SPEC, parse_usage=wrong_rates, price_version="bogus-price-v"),
            # Same Flash model and parser, but wrong endpoint URL.
            replace(KIMI_SPEC, url="https://evil-kimi-endpoint.invalid/v1/chat/completions"),
            # Hand-built spec named kimi with Flash model but Pro parser and legacy key env.
            ProviderSpec(
                name="kimi", url=KIMI_SPEC.url, model="kimi-k3.2-flash",
                api_key_env="MOONSHOT_API_KEY", resolve_tier=lambda tier, ttl: "5m",
                build_payload=lambda m, msgs, eb, pt: {"model": m, "messages": msgs, "stream": False},
                parse_usage=parse_kimi_usage, price_version=KIMI_FLASH_PRICE_VERSION,
            ),
        ]

        for i, bad in enumerate(bad_specs):
            with self.subTest(case=i, via="constructor"):
                t = FakeTransport()
                t.push(200, ok_body(kimi_usage(p=100, c=50, cached=40, write=20), model="kimi-k3.2-flash"))
                gw = self.make_gw(t, db_path=":memory:", providers={"kimi": bad}, env=dict(TEST_ENV))
                aid = f"inj-ctor-{i}"
                with self.assertRaises(ValueError):
                    gw.chat("u1", "kimi", "k1_tutor", f"lg-{aid}", aid, MSGS, cache_ttl="5m")
                self.assertEqual(len(t.calls), 0)
                self.assertIsNone(gw.ledger.get_attempt(aid))
                self.assertEqual(gw.get_user_attempts("u1"), [])
                self.assertEqual(gw.get_platform_provider_summary(), {})

            with self.subTest(case=i, via="register_provider"):
                t2 = FakeTransport()
                t2.push(200, ok_body(kimi_usage(p=100, c=50, cached=40, write=20), model="kimi-k3.2-flash"))
                gw2 = self.make_gw(t2, db_path=":memory:", env=dict(TEST_ENV))
                gw2.register_provider(bad)
                aid2 = f"inj-reg-{i}"
                with self.assertRaises(ValueError):
                    gw2.chat("u1", "kimi", "k1_tutor", f"lg-{aid2}", aid2, MSGS, cache_ttl="5m")
                self.assertEqual(len(t2.calls), 0)
                self.assertIsNone(gw2.ledger.get_attempt(aid2))
                self.assertEqual(gw2.get_user_attempts("u1"), [])

        # Mutating DEFAULT_PROVIDERS['kimi'] also cannot bypass the official constant check.
        t3 = FakeTransport()
        t3.push(200, ok_body(kimi_usage(), model="kimi-k3.2-flash"))
        with mock.patch.dict(DEFAULT_PROVIDERS, {"kimi": bad_specs[0]}):
            gw3 = self.make_gw(t3, db_path=":memory:", env=dict(TEST_ENV))
            with self.assertRaises(ValueError):
                gw3.chat("u1", "kimi", "k1_tutor", "lg-mut", "inj-mut", MSGS, cache_ttl="5m")
        self.assertEqual(t3.calls, [])
        self.assertIsNone(gw3.ledger.get_attempt("inj-mut"))

        # Default built-in adapter still resolves to the untouched official object and works.
        gw_ok = self.make_gw(FakeTransport(), db_path=":memory:", env=dict(TEST_ENV))
        self.assertIs(gw_ok._providers["kimi"], OFFICIAL_KIMI_SPEC)

    def test_kimi_direct_call_blocked_without_switch_or_product_key_zero_network_or_reservation(self):
        blocked_envs = [
            {},
            {"MOONSHOT_API_KEY": FAKE_KIMI_KEY},
            {"MOONSHOT_API_KEY": FAKE_KIMI_KEY, "DEEPSEEK_API_KEY": FAKE_DS_KEY},
            {"MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY},
            {"KIMI_FLASH_API_ENABLED": "1", "MOONSHOT_API_KEY": FAKE_KIMI_KEY},
        ]
        for i, env in enumerate(blocked_envs):
            with self.subTest(env=env):
                t = FakeTransport()
                t.push(200, ok_body(kimi_usage(), model="kimi-k3.2-flash"))
                gw = self.make_gw(t, db_path=":memory:", env=env)
                aid = f"blocked-km-{i}"
                with self.assertRaises(ProviderUnavailableError) as ctx:
                    gw.chat("u-block", "kimi", "k1_tutor", f"lg-{aid}", aid, MSGS)
                self.assertEqual(ctx.exception.code, "kimi_flash_unavailable")
                self.assertNotIn(FAKE_KIMI_KEY, str(ctx.exception))
                self.assertEqual(len(t.calls), 0)
                self.assertIsNone(gw.ledger.get_attempt(aid))
                self.assertEqual(gw.get_user_attempts("u-block"), [])


class CrossChecksTests(GatewayTestBase):
    def test_price_tier_alias_zero_subitems_and_cross_summary_consistency(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=50, c=10, miss=50, reasoning=0, safety=0)))
        t.push(200, ok_body(kimi_usage(p=20, c=5), model="kimi-k3.2-flash"))
        t.push(500, b"fail")
        gw = self.make_gw(t)
        r_ds = gw.chat("u1", "deepseek", "p", "l1", "a-ds", MSGS, price_tier="peak")
        r_km = gw.chat("u1", "kimi", "p", "l2", "a-km", MSGS)
        with self.assertRaises(ProviderHTTPError):
            gw.chat("u2", "kimi", "p", "l3", "b-km", MSGS, cache_ttl="1h")

        row_ds = gw.ledger.get_attempt("a-ds")
        self.assertEqual(row_ds["reasoning_tokens"], 0)
        self.assertEqual(row_ds["safety_tokens"], 0)
        row_km = gw.ledger.get_attempt("a-km")
        self.assertIsNone(row_km["reasoning_tokens"])
        self.assertIsNone(row_km["safety_tokens"])
        self.assertEqual(r_km.usage.cache_read_tokens, 0)
        self.assertEqual(r_km.usage.cache_write_tokens, 0)
        self.assertIsNone(r_km.total_cost_nano)

        with self.assertRaises(ValueError):
            gw.chat("u1", "deepseek", "p", "l4", "bad-tier", MSGS, tier="peak", price_tier="offpeak")

        u1 = gw.get_user_summary("u1")
        u1_up = gw.get_user_provider_summary("u1")
        self.assertEqual(sum(v["calls"] for v in u1_up.values()), u1["calls"])
        self.assertEqual(sum(v["total_cost_nano"] for v in u1_up.values()), u1["total_cost_nano"])
        self.assertEqual(sum(v["unknown_count"] for v in u1_up.values()), u1["unknown_count"])
        self.assertEqual(u1["unknown_count"], 1)

        plat = gw.get_platform_provider_summary()
        u1_plus_u2 = gw.get_user_summary("u1")["total_cost_nano"] + gw.get_user_summary("u2")["total_cost_nano"]
        self.assertEqual(sum(v["total_cost_nano"] for v in plat.values()), u1_plus_u2)
        self.assertEqual(sum(v["unknown_count"] for v in plat.values()), 2)

    def test_design_doc_hand_calculated_reconciliation_example(self):
        # Offline historical fixture for the historical Pro row; live path below is Flash.
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=10_000, c=1_000, hit=4_000), model="deepseek-flash"))
        t.push(200, ok_body(ds_usage(p=2_000, c=500, miss=2_000), model="deepseek-flash"))
        t.queue.append(TimeoutError("kimi timeout, no usage"))

        gw = self.make_gw(t)
        gw.chat("A", "deepseek", "tutor", "l-a1", "a-1", MSGS, tier="peak")
        hist_a2 = seed_historical_kimi_pro_row(
            gw.ledger,
            attempt_id="a-2",
            logical_id="l-a2",
            user_id="A",
            usage=kimi_usage(p=1_000, c=100, cached=400, write=200, reasoning=60),
            tier="1h",
            created_at=datetime(2026, 12, 23, 1, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(hist_a2["request_model"], "kimi-k3.1-pro")
        self.assertEqual(hist_a2["price_version"], PRICE_VERSION)
        gw.chat("B", "deepseek", "tutor", "l-b1", "b-1", MSGS, tier="offpeak")
        with self.assertRaises(ProviderTimeoutError):
            gw.chat("B", "kimi", "tutor", "l-b2", "b-2", MSGS)
        self.assertEqual(gw.ledger.get_attempt("b-2")["request_model"], "kimi-k3.2-flash")

        self.assertEqual(gw.ledger.get_attempt("a-1")["total_cost_nano"], 20_160_000)  # ¥0.02016
        self.assertEqual(gw.ledger.get_attempt("a-2")["total_cost_nano"], 17_720_000)  # ¥0.01772
        self.assertEqual(gw.ledger.get_attempt("b-1")["total_cost_nano"], 4_000_000)    # ¥0.00400
        self.assertIsNone(gw.ledger.get_attempt("b-2")["total_cost_nano"])

        ua = gw.get_user_summary("A")
        self.assertEqual((ua["calls"], ua["total_tokens"], ua["total_cost_nano"], ua["unknown_count"]),
                         (2, 12_100, 37_880_000, 0))
        self.assertEqual(ua["reasoning_tokens"], 60)

        ub = gw.get_user_summary("B")
        self.assertEqual((ub["calls"], ub["total_tokens"], ub["total_cost_nano"], ub["unknown_count"]),
                         (2, 2_500, 4_000_000, 1))

        plat = gw.get_platform_provider_summary()
        self.assertEqual((plat["deepseek"]["calls"], plat["deepseek"]["total_tokens"],
                          plat["deepseek"]["total_cost_nano"], plat["deepseek"]["unknown_count"]),
                         (2, 13_500, 24_160_000, 0))
        self.assertEqual((plat["kimi"]["calls"], plat["kimi"]["total_tokens"],
                          plat["kimi"]["total_cost_nano"], plat["kimi"]["unknown_count"]),
                         (2, 1_100, 17_720_000, 1))
        self.assertEqual(sum(v["total_cost_nano"] for v in plat.values()), 41_880_000)
        self.assertEqual(ua["total_cost_nano"] + ub["total_cost_nano"], 41_880_000)


class AuditRegressionTests(GatewayTestBase):
    def test_network_guard_blocks_connect_and_dns(self):
        self.assertGreaterEqual(len(_MODULE_NET_PATCHERS), 5)
        self.assertIsInstance(socket.create_connection, mock.Mock)
        self.assertIsInstance(socket.socket.connect, mock.Mock)
        self.assertIsInstance(socket.socket.connect_ex, mock.Mock)
        self.assertIsInstance(socket.getaddrinfo, mock.Mock)
        with self.assertRaises(AssertionError):
            socket.create_connection(("api.deepseek.com", 443), timeout=0.5)
        with self.assertRaises(AssertionError):
            socket.getaddrinfo("api.deepseek.com", 443)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with self.assertRaises(AssertionError):
                s.connect(("127.0.0.1", 9))
            with self.assertRaises(AssertionError):
                s.connect_ex(("127.0.0.1", 9))
        finally:
            s.close()

    def test_section4_exact_case_reopen_and_half_open_ranges_and_finalize_once(self):
        t = FakeTransport()
        t.push(200, ok_body(
            ds_usage(p=10_000, c=1_000, hit=4_000, miss=6_000, cached=4_000),
            model="deepseek-flash", resp_id="ds-a",
        ))
        t.push(200, ok_body(
            ds_usage(p=2_000, c=500, hit=0, miss=2_000, cached=0),
            model="deepseek-flash", resp_id="ds-b",
        ))
        t.queue.append(TimeoutError("simulated timeout without usage"))

        times = [
            datetime(2026, 12, 23, 1, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 23, 1, 10, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 23, 1, 20, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 23, 1, 30, 0, tzinfo=timezone.utc),
        ]
        current = [times[0]]
        gw = self.make_gw(t, clock=lambda: current[0])

        current[0] = times[0]
        gw.chat("A", "deepseek", "tutor", "log-a-ds", "att-a-ds", MSGS, tier="peak")
        seed_historical_kimi_pro_row(
            gw.ledger,
            attempt_id="att-a-km",
            logical_id="log-a-km",
            user_id="A",
            usage=kimi_usage(p=1_000, c=100, cached=400, write=200, reasoning=60),
            tier="1h",
            created_at=times[1],
            finished_at=times[1] + timedelta(milliseconds=15),
            response_id="km-a",
        )
        current[0] = times[2]
        gw.chat("B", "deepseek", "tutor", "log-b-ds", "att-b-ds", MSGS, tier="offpeak")
        current[0] = times[3]
        with self.assertRaises(ProviderTimeoutError):
            gw.chat("B", "kimi", "tutor", "log-b-km", "att-b-km", MSGS, cache_ttl="5m")

        self.assertEqual(len(t.calls), 3)
        self.assertEqual(t.calls[0].payload["model"], "deepseek-flash")
        self.assertEqual(t.calls[2].payload["model"], "kimi-k3.2-flash")
        self.assertEqual(t.calls[2].payload["prompt_cache_options"], {"mode": "implicit", "ttl": "5m"})

        gw.close()
        gw2 = self.make_gw(FakeTransport(), db_path=self.db_path)

        ua = gw2.get_user_summary("A")
        self.assertEqual((ua["calls"], ua["total_tokens"], ua["total_cost_nano"], ua["unknown_count"]),
                         (2, 12_100, 37_880_000, 0))
        ub = gw2.get_user_summary("B")
        self.assertEqual((ub["calls"], ub["total_tokens"], ub["total_cost_nano"], ub["unknown_count"]),
                         (2, 2_500, 4_000_000, 1))

        upa = gw2.get_user_provider_summary("A")
        self.assertEqual(set(upa), {"deepseek", "kimi"})
        for name, item in upa.items():
            self.assertEqual(item["provider"], name)
            self.assertEqual(item["user_id"], "A")
        self.assertEqual(upa["deepseek"]["total_cost_nano"], 20_160_000)
        self.assertEqual(upa["deepseek"]["total_tokens"], 11_000)
        self.assertEqual(upa["kimi"]["total_cost_nano"], 17_720_000)
        self.assertEqual(upa["kimi"]["total_tokens"], 1_100)

        upb = gw2.get_user_provider_summary("B")
        self.assertEqual(upb["deepseek"]["total_cost_nano"], 4_000_000)
        self.assertEqual(upb["kimi"]["unknown_count"], 1)
        self.assertIsNone(gw2.ledger.get_attempt("att-b-km")["total_cost_nano"])
        for name, item in upb.items():
            self.assertEqual(item["provider"], name)

        self.assertTrue(_SUMMARY_BY_PROVIDER_SELECT.lstrip().upper().startswith("SELECT PROVIDER,"))
        plat = gw2.get_platform_provider_summary()
        self.assertEqual(set(plat), {"deepseek", "kimi"})
        for name, item in plat.items():
            self.assertEqual(item["provider"], name)
        self.assertEqual((plat["deepseek"]["calls"], plat["deepseek"]["total_tokens"],
                          plat["deepseek"]["total_cost_nano"], plat["deepseek"]["unknown_count"]),
                         (2, 13_500, 24_160_000, 0))
        self.assertEqual((plat["kimi"]["calls"], plat["kimi"]["total_tokens"],
                          plat["kimi"]["total_cost_nano"], plat["kimi"]["unknown_count"]),
                         (2, 1_100, 17_720_000, 1))

        self.assertEqual(ua["total_tokens"] + ub["total_tokens"], 14_600)
        self.assertEqual(sum(v["total_tokens"] for v in plat.values()), 14_600)
        self.assertEqual(ua["total_cost_nano"] + ub["total_cost_nano"], 41_880_000)
        self.assertEqual(sum(v["total_cost_nano"] for v in plat.values()), 41_880_000)
        self.assertEqual(sum(v["unknown_count"] for v in plat.values()), 1)

        full_start = "2026-12-23T01:00:00Z"
        full_end = "2026-12-23T01:40:00Z"
        full = gw2.get_platform_provider_summary(start=full_start, end=full_end)
        self.assertEqual(sum(v["total_tokens"] for v in full.values()), 14_600)
        self.assertEqual(sum(v["total_cost_nano"] for v in full.values()), 41_880_000)
        self.assertEqual(sum(v["unknown_count"] for v in full.values()), 1)
        self.assertEqual(len(gw2.get_user_attempts("A", full_start, full_end)), 2)
        self.assertEqual(len(gw2.get_user_attempts("B", full_start, full_end)), 2)

        # 相邻左闭右开区间 [01:00, 01:20) 与 [01:20, 01:40)：01:20 边界记录只算一次
        left = gw2.get_platform_provider_summary("2026-12-23T01:00:00Z", "2026-12-23T01:20:00Z")
        right = gw2.get_platform_provider_summary("2026-12-23T01:20:00Z", "2026-12-23T01:40:00Z")
        self.assertEqual((sum(v["calls"] for v in left.values()), sum(v["calls"] for v in right.values())), (2, 2))
        self.assertEqual(sum(v["total_tokens"] for v in left.values()), 12_100)
        self.assertEqual(sum(v["total_tokens"] for v in right.values()), 2_500)
        self.assertEqual(sum(v["total_cost_nano"] for v in left.values()), 37_880_000)
        self.assertEqual(sum(v["total_cost_nano"] for v in right.values()), 4_000_000)
        left_ids = {r["attempt_id"] for r in gw2.get_user_attempts("A", "2026-12-23T01:00:00Z", "2026-12-23T01:20:00Z")}
        left_ids |= {r["attempt_id"] for r in gw2.get_user_attempts("B", "2026-12-23T01:00:00Z", "2026-12-23T01:20:00Z")}
        self.assertEqual(left_ids, {"att-a-ds", "att-a-km"})
        b_at_start = gw2.get_user_attempts("B", "2026-12-23T01:30:00Z", "2026-12-23T01:40:00Z")
        self.assertEqual([r["attempt_id"] for r in b_at_start], ["att-b-km"])
        b_left = gw2.get_user_summary("B", "2026-12-23T01:00:00Z", "2026-12-23T01:20:00Z")
        self.assertEqual((b_left["calls"], b_left["total_tokens"], b_left["total_cost_nano"]), (0, 0, 0))
        self.assertEqual(b_left["unknown_count"], 0)
        b_right = gw2.get_user_summary("B", "2026-12-23T01:20:00Z", "2026-12-23T01:40:00Z")
        self.assertEqual((b_right["calls"], b_right["total_tokens"], b_right["total_cost_nano"]), (2, 2_500, 4_000_000))
        self.assertEqual(b_right["unknown_count"], 1)
        b_exact_boundary = gw2.get_user_attempts("B", "2026-12-23T01:20:00Z", "2026-12-23T01:20:00.001Z")
        self.assertEqual([r["attempt_id"] for r in b_exact_boundary], ["att-b-ds"])
        empty = gw2.get_platform_provider_summary("2026-12-23T01:20:00Z", "2026-12-23T01:20:00Z")
        self.assertEqual(sum(v["calls"] for v in empty.values()), 0)
        self.assertEqual(gw2.get_user_attempts("B", "2026-12-23T01:20:00Z", "2026-12-23T01:20:00Z"), [])

        row_before = gw2.ledger.get_attempt("att-a-ds")
        with self.assertRaises(AttemptAlreadyFinalizedError):
            gw2.ledger.finalize("att-a-ds", status="failed", error_code="overwrite_attempt", http_status=500)
        with self.assertRaises(ValueError):
            gw2.ledger.finalize("att-a-ds", status="succeeded")
        self.assertEqual(gw2.ledger.get_attempt("att-a-ds"), row_before)

        row_timeout_before = gw2.ledger.get_attempt("att-b-km")
        fake_u = UsageBreakdown(1, 1, 0, 0, 1, 2, None, None)
        fake_c = CostBreakdown(2_000, 0, 0, 8_000, 10_000)
        with self.assertRaises(AttemptAlreadyFinalizedError):
            gw2.ledger.finalize("att-b-km", status="succeeded", usage=fake_u, costs=fake_c)
        self.assertEqual(gw2.ledger.get_attempt("att-b-km"), row_timeout_before)

    def test_ledger_finalize_guards_status_and_unknown_attempt(self):
        with SQLiteLedger(str(self.tmp_dir / "finalize.sqlite3")) as ledger:
            ledger.reserve(
                attempt_id="fa-1", logical_id="l1", user_id="u1", provider="deepseek",
                purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
            )
            with self.assertRaises(ValueError):
                ledger.finalize("fa-1", status="in_flight")
            self.assertEqual(ledger.get_attempt("fa-1")["status"], "in_flight")
            u = UsageBreakdown(10, 10, 0, 0, 2, 12, None, None)
            c = CostBreakdown(20_000, 0, 0, 16_000, 36_000)
            ledger.finalize("fa-1", status="succeeded", usage=u, costs=c)
            done = ledger.get_attempt("fa-1")
            self.assertEqual(done["total_cost_nano"], 36_000)
            with self.assertRaises(AttemptAlreadyFinalizedError):
                ledger.finalize("fa-1", status="failed", error_code="late_error")
            self.assertEqual(ledger.get_attempt("fa-1"), done)
            with self.assertRaises(ValueError):
                ledger.finalize("missing-attempt", status="failed")
            with self.assertRaises(ValueError):
                ledger.reserve(
                    attempt_id="fa-blank", logical_id="l1", user_id="  ", provider="deepseek",
                    purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
                )

    def test_non_2xx_valid_usage_billed_failed_no_error_body_persisted(self):
        canary1 = "SECRET_HTTP_ERR_BODY_CANARY_001"
        canary2 = "SECRET_HTTP_ERR_BODY_CANARY_002"
        canary3 = "SECRET_HTTP_NO_USAGE_CANARY_003"
        ds_u = ds_usage(p=100, c=20, hit=40, miss=60, cached=40)
        km_u = kimi_usage(p=50, c=5, cached=10, write=5)
        b1 = ok_body(ds_u, content=canary1, model="deepseek-error-model-canary", resp_id="err-id-canary-1")
        b1["error"] = {"message": canary1, "type": "rate_limit"}
        b2 = ok_body(km_u, content=canary2, model="kimi-error-model-canary", resp_id="err-id-canary-2")
        b2["error"] = {"message": canary2}
        b3 = {"error": {"message": canary3}}
        b4 = ok_body(ds_usage(p=100, c=10, hit=60, miss=50), content=canary2, resp_id="err-id-canary-4")

        t = FakeTransport()
        t.push(429, json.dumps(b1).encode("utf-8"))
        t.push(503, b2)
        t.push(500, b3)
        t.push(502, b4)
        gw = self.make_gw(t)

        cases = [
            ("h1", "deepseek", 429, {"tier": "offpeak"}),
            ("h2", "kimi", 503, {"cache_ttl": "5m"}),
            ("h3", "deepseek", 500, {"tier": "offpeak"}),
            ("h4", "deepseek", 502, {"tier": "offpeak"}),
        ]
        for aid, provider, code, kw in cases:
            with self.assertRaises(ProviderHTTPError) as ctx:
                gw.chat("u1", provider, "p", f"log-{aid}", aid, MSGS, **kw)
            self.assertEqual(ctx.exception.status_code, code)
            for c in (canary1, canary2, canary3, FAKE_DS_KEY, FAKE_KIMI_KEY):
                self.assertNotIn(c, str(ctx.exception))

        r1 = gw.ledger.get_attempt("h1")
        self.assertEqual((r1["status"], r1["error_code"], r1["http_status"]), ("failed", "http_error", 429))
        self.assertEqual((r1["prompt_tokens"], r1["cache_read_tokens"], r1["uncached_tokens"],
                          r1["completion_tokens"], r1["total_tokens"]), (100, 40, 60, 20, 120))
        self.assertEqual(r1["total_cost_nano"], 60 * 1000 + 40 * 20 + 20 * 4000)
        self.assertIsNone(r1["response_model"])
        self.assertIsNone(r1["response_id"])

        r2 = gw.ledger.get_attempt("h2")
        self.assertEqual((r2["status"], r2["error_code"], r2["http_status"]), ("failed", "http_error", 503))
        self.assertEqual((r2["prompt_tokens"], r2["cache_read_tokens"], r2["cache_write_tokens"],
                          r2["uncached_tokens"], r2["completion_tokens"]), (50, 10, 5, 35, 5))
        self.assertIsNone(r2["total_cost_nano"])
        self.assertEqual(r2["price_version"], KIMI_FLASH_PRICE_VERSION)
        self.assertIsNone(r2["response_model"])
        self.assertIsNone(r2["response_id"])

        for aid, code in (("h3", 500), ("h4", 502)):
            r = gw.ledger.get_attempt(aid)
            self.assertEqual((r["status"], r["error_code"], r["http_status"]), ("failed", "http_error", code))
            self.assertIsNone(r["prompt_tokens"])
            self.assertIsNone(r["total_cost_nano"])
            self.assertIsNone(r["response_id"])

        s = gw.get_user_summary("u1")
        self.assertEqual((s["calls"], s["unknown_count"]), (4, 3))
        self.assertEqual(s["total_cost_nano"], r1["total_cost_nano"])
        self.assertEqual(s["prompt_tokens"], 150)
        self.assertEqual(s["total_tokens"], 175)
        plat = gw.get_platform_provider_summary()
        self.assertEqual(plat["deepseek"]["unknown_count"], 2)
        self.assertEqual(plat["deepseek"]["total_cost_nano"], r1["total_cost_nano"])
        self.assertEqual(plat["kimi"]["unknown_count"], 1)
        self.assertEqual(plat["kimi"]["total_cost_nano"], 0)
        self.assertEqual(plat["kimi"]["prompt_tokens"], 50)

        gw.close()
        blob = Path(self.db_path).read_bytes()
        for suffix in ("-wal", "-shm"):
            p = Path(self.db_path + suffix)
            if p.exists():
                blob += p.read_bytes()
        conn = sqlite3.connect(self.db_path)
        try:
            dump = "\n".join(conn.iterdump())
        finally:
            conn.close()
        for forbidden in (
            canary1, canary2, canary3, "deepseek-error-model-canary", "kimi-error-model-canary",
            "err-id-canary", FAKE_DS_KEY, FAKE_KIMI_KEY, FAKE_KIMI_PRODUCT_KEY, "Bearer",
        ):
            self.assertNotIn(forbidden.encode("utf-8"), blob)
            self.assertNotIn(forbidden, dump)

    def test_repr_redacts_headers_payload_and_response(self):
        req = HttpRequest(
            url="https://api.deepseek.com/chat/completions",
            headers={"Authorization": "Bearer sk-canary-repr-key", "Content-Type": "application/json"},
            payload={"model": "deepseek-flash", "messages": [{"role": "user", "content": "SECRET_PROMPT_REPR_CANARY"}]},
            timeout=10.0,
        )
        s = repr(req)
        self.assertNotIn("sk-canary-repr-key", s)
        self.assertNotIn("Bearer", s)
        self.assertNotIn("SECRET_PROMPT_REPR_CANARY", s)
        self.assertNotIn("headers=", s)
        self.assertNotIn("payload=", s)

        t = FakeTransport()
        canary_resp = "SECRET_RESPONSE_REPR_CANARY_XYZ"
        t.push(200, ok_body(ds_usage(p=7, c=11, hit=0, miss=7, cached=0), content=canary_resp, resp_id="repr-1"))
        gw = self.make_gw(t)
        res = gw.chat("u1", "deepseek", "p", "l-repr", "att-repr", MSGS, tier="offpeak")
        rs = repr(res)
        self.assertNotIn(canary_resp, rs)
        self.assertNotIn("response=", rs)
        self.assertNotIn(FAKE_DS_KEY, rs)
        self.assertEqual(res["choices"][0]["message"]["content"], canary_resp)
        self.assertEqual(res.get("id"), "repr-1")

    def test_blank_identifiers_rejected_before_reservation(self):
        t = FakeTransport()
        gw = self.make_gw(t)
        base = dict(user_id="u1", provider="deepseek", purpose="p", logical_id="lg", attempt_id="at", messages=MSGS)
        blanks = ["", " ", "   ", "\t\n", " \u3000\t"]
        count = 0
        for field_name in ("user_id", "purpose", "logical_id", "attempt_id"):
            for blank in blanks:
                count += 1
                kw = dict(base)
                kw[field_name] = blank
                with self.subTest(field=field_name, blank=blank):
                    with self.assertRaises(ValueError):
                        gw.chat(**kw, tier="peak")
        self.assertEqual(count, 20)
        self.assertEqual(len(t.calls), 0)
        self.assertEqual(gw.get_user_attempts("u1"), [])
        t.push(200, ok_body(ds_usage(p=7, c=1, hit=0, miss=7)))
        gw.chat("u 1", "deepseek", "p", "lg", "at", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 1)

    def test_grouped_queries_select_provider_and_subitem_unknown_counts(self):
        self.assertTrue(_SUMMARY_BY_PROVIDER_SELECT.lstrip().upper().startswith("SELECT PROVIDER,"))
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=40, miss=60, reasoning=5), resp_id="r1"))
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=40, miss=60, safety=3), resp_id="r2"))
        t.push(200, ok_body(kimi_usage(p=50, c=10, cached=0, write=0), model="kimi-k3.2-flash", resp_id="r3"))
        t.queue.append(TimeoutError("no usage"))
        t.push(200, ok_body(ds_usage(p=10, c=2, hit=0, miss=10, reasoning=0, safety=0), resp_id="r5"))
        gw = self.make_gw(t)
        gw.chat("u1", "deepseek", "p", "l1", "s1", MSGS, tier="offpeak")
        gw.chat("u1", "deepseek", "p", "l2", "s2", MSGS, tier="offpeak")
        gw.chat("u2", "kimi", "p", "l3", "s3", MSGS)
        with self.assertRaises(ProviderTimeoutError):
            gw.chat("u2", "deepseek", "p", "l4", "s4", MSGS, tier="peak")
        gw.chat("u1", "deepseek", "p", "l5", "s5", MSGS, tier="offpeak")

        s1 = gw.get_user_summary("u1")
        self.assertEqual((s1["calls"], s1["reasoning_tokens"], s1["reasoning_unknown_count"]), (3, 5, 1))
        self.assertEqual((s1["safety_tokens"], s1["safety_unknown_count"]), (3, 1))
        s2 = gw.get_user_summary("u2")
        self.assertEqual((s2["reasoning_tokens"], s2["reasoning_unknown_count"]), (0, 2))
        self.assertEqual((s2["safety_tokens"], s2["safety_unknown_count"]), (0, 2))

        plat = gw.get_platform_provider_summary()
        self.assertEqual(set(plat), {"deepseek", "kimi"})
        for key, item in plat.items():
            self.assertEqual(item["provider"], key)
        self.assertEqual(plat["deepseek"]["reasoning_tokens"], 5)
        self.assertEqual(plat["deepseek"]["reasoning_unknown_count"], 2)
        self.assertEqual(plat["deepseek"]["safety_tokens"], 3)
        self.assertEqual(plat["deepseek"]["safety_unknown_count"], 2)
        self.assertEqual(plat["kimi"]["reasoning_unknown_count"], 1)
        self.assertEqual(plat["kimi"]["safety_unknown_count"], 1)

        up1 = gw.get_user_provider_summary("u1")
        up2 = gw.get_user_provider_summary("u2")
        for uid, grouped in (("u1", up1), ("u2", up2)):
            for key, item in grouped.items():
                self.assertEqual(item["provider"], key)
                self.assertEqual(item["user_id"], uid)


if __name__ == "__main__":
    unittest.main()
