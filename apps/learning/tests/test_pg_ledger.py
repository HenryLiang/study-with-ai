"""PostgreSQL P1 ledger regression tests.

Offline tests always run (DSN guard, pure DDL shape, SQLite works without psycopg).
Real-PostgreSQL tests run only when TEST_DATABASE_URL is set and its database name ends
with `_test` (both libpq keyword DSN and postgres:// / postgresql:// URIs are accepted).
Each real-DB test creates its own unique schema and drops only that schema afterwards.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
except ImportError:
    psycopg = None  # type: ignore[assignment]
    sql = None  # type: ignore[assignment]
    conninfo_to_dict = None  # type: ignore[assignment]
    make_conninfo = None  # type: ignore[assignment]

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from llm_gateway import (  # noqa: E402
    KIMI_FLASH_PRICE_VERSION,
    PRICE_VERSION,
    AttemptAlreadyFinalizedError,
    DuplicateAttemptError,
    Gateway,
    HttpResponse,
    InvalidUsageError,
    MissingAPIKeyError,
    MissingUsageError,
    ProviderHTTPError,
    ProviderTimeoutError,
)
from llm_gateway.ledger import to_utc_iso  # noqa: E402
from llm_gateway.pricing import (  # noqa: E402
    CostBreakdown,
    UsageBreakdown,
    parse_kimi_usage,
)  # noqa: E402

if psycopg is not None:
    from llm_gateway.pg_ledger import PostgresLedger  # noqa: E402
else:
    PostgresLedger = None  # type: ignore[assignment]

_PSYCOPG_AVAILABLE = psycopg is not None and PostgresLedger is not None

DDL_PATH = APP_DIR / "migrations" / "002_ledger.sql"
SCHEMA_PREFIX = "pgl_test_"

FAKE_DS_KEY = "sk-test-PG-FAKE-DS-KEY-9999"
FAKE_KIMI_KEY = "sk-test-PG-FAKE-KIMI-KEY-8888"
FAKE_KIMI_PRODUCT_KEY = "sk-test-PG-FAKE-KIMI-PRODUCT-KEY-7777"
TEST_ENV = {
    "DEEPSEEK_API_KEY": FAKE_DS_KEY,
    "MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY,
    "KIMI_FLASH_API_ENABLED": "1",
    "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
}
MSGS = [{"role": "user", "content": "CANARY_PROMPT_内容_不得入库_7f31"}]


def dsn_guard_error(url: str | None) -> str | None:
    """Return None only if `url` is a parseable libpq DSN/URI naming a `*_test` database.

    Never echoes `url` back (it may carry a password).
    """
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    if conninfo_to_dict is None:
        return "psycopg is not installed"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid libpq keyword DSN or URI"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL database name must end with '_test' (dedicated test DB only)"
    return None


def _build_uri_from_info(info: dict[str, str], extra_params: dict[str, str] | None = None) -> str:
    user = info.get("user")
    password = info.get("password")
    host = info.get("host", "localhost")
    port = info.get("port")
    dbname = info.get("dbname", "")
    userinfo = ""
    if user is not None:
        userinfo = urllib.parse.quote(user, safe="")
        if password is not None:
            userinfo += ":" + urllib.parse.quote(password, safe="")
        userinfo += "@"
    hostpart = f"[{host}]" if ":" in host and not host.startswith("[") else host
    portpart = f":{port}" if port else ""
    params = {
        k: v
        for k, v in info.items()
        if k in ("sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout", "application_name", "gssencmode")
    }
    if extra_params:
        params.update(extra_params)
    query = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}" for k, v in params.items()
    )
    return f"postgresql://{userinfo}{hostpart}{portpart}/{urllib.parse.quote(dbname, safe='')}" + (
        f"?{query}" if query else ""
    )


def dsn_for_schema(base_dsn: str, schema: str, *, style: str = "keyword") -> str:
    opts = f'-c search_path="{schema}"'
    if style == "keyword":
        return make_conninfo(base_dsn, options=opts)
    if style == "uri":
        info = conninfo_to_dict(base_dsn)
        return _build_uri_from_info(info, {"options": opts})
    raise ValueError(f"unknown dsn style: {style}")


def ds_usage(p=100, c=20, hit=None, miss=None, cached=None, reasoning=None, safety=None):
    u: dict[str, Any] = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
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
    if out_d:
        u["completion_tokens_details"] = out_d
    return u


def kimi_usage(p=100, c=50, cached=None, write=None, reasoning=None):
    u: dict[str, Any] = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
    pd = {}
    if cached is not None:
        pd["cached_tokens"] = cached
    if write is not None:
        pd["cache_write_tokens"] = write
    u["prompt_tokens_details"] = pd
    if reasoning is not None:
        u["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return u


def ok_body(usage, *, content="assistant-ok", model="deepseek-flash", resp_id="chatcmpl-pg-1", reasoning_text=None):
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning_text is not None:
        msg["reasoning_content"] = reasoning_text
    return {
        "id": resp_id,
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        "usage": usage,
    }


class FakeTransport:
    def __init__(self):
        self.calls: list[Any] = []
        self.queue: list[Any] = []
        self.handler = None
        self._lock = threading.Lock()

    def push(self, status: int = 200, body: Any = None):
        self.queue.append(HttpResponse(status_code=status, body=body if body is not None else {}))

    def __call__(self, req: Any) -> HttpResponse:
        with self._lock:
            self.calls.append(req)
            if self.handler is not None:
                handler = self.handler
                item = None
            else:
                handler = None
                item = self.queue.pop(0)
        if handler is not None:
            return handler(req)
        if isinstance(item, BaseException):
            raise item
        return item


class OfflineGuardAndSQLiteTests(unittest.TestCase):
    """Run with or without PostgreSQL; never connect to any database."""

    @unittest.skipIf(conninfo_to_dict is None, "psycopg not installed")
    def test_dsn_guard_accepts_keyword_and_uri_only_when_test_db(self):
        good = [
            "host=127.0.0.1 port=5432 user=tester dbname=ledger_test",
            "dbname=ledger_test",
            "postgresql://tester@127.0.0.1:5432/ledger_test",
            "postgres://tester:pw%40x@127.0.0.1:5432/ledger_test?sslmode=disable",
            "host=/tmp dbname='my pg_test'",
        ]
        for dsn in good:
            with self.subTest(dsn_kind="good"):
                self.assertIsNone(dsn_guard_error(dsn))

        bad = [
            None,
            "",
            "   ",
            "host=127.0.0.1 user=tester",
            "host=127.0.0.1 dbname=ledger",
            "host=127.0.0.1 dbname=test_ledger",
            "host=127.0.0.1 dbname=_test",
            "postgresql://tester@127.0.0.1:5432/postgres",
            "postgresql://tester@127.0.0.1:5432/ledger",
            "not a dsn = =",
        ]
        secret = "TOPSECRET_PASSWORD_SHOULD_NEVER_LEAK_123"
        for dsn in bad:
            reason = dsn_guard_error(dsn)
            self.assertIsNotNone(reason, msg=f"expected rejection for {dsn!r}")
            self.assertNotIn(secret, str(reason))

        for bad_with_secret in (
            f"host=x user=u password={secret} dbname=prod",
            f"postgresql://u:{urllib.parse.quote(secret, safe='')}@x/prod",
        ):
            reason = dsn_guard_error(bad_with_secret)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, str(reason))

    def test_migration_002_is_standalone_pure_idempotent_ddl(self):
        text = DDL_PATH.read_text(encoding="utf-8")
        statements = [s.strip() for s in text.split(";") if s.strip()]
        self.assertEqual(len(statements), 4, statements)
        for stmt in statements:
            self.assertRegex(stmt.upper(), r"^CREATE (TABLE|INDEX) IF NOT EXISTS ")
        upper = text.upper()
        for forbidden in ("DROP ", "TRUNCATE", "INSERT ", "UPDATE ", "DELETE ", "ALTER ", "GRANT ", "SET "):
            self.assertNotIn(forbidden, upper)
        self.assertIn("attempt_id TEXT PRIMARY KEY", text)
        self.assertIn("(user_id, created_at)", text)
        self.assertIn("(provider, created_at)", text)
        self.assertNotIn("REFERENCES", upper)

    def test_sqlite_gateway_runs_offline_without_psycopg_importable(self):
        code = r'''
import sys
class BlockPsycopg:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "psycopg" or fullname.startswith("psycopg."):
            raise ImportError("psycopg blocked for offline test")
        return None
sys.meta_path.insert(0, BlockPsycopg())
import llm_gateway
from llm_gateway import Gateway
assert not any(m == "psycopg" or m.startswith("psycopg.") for m in sys.modules)

def transport(req):
    return {"id": "r1", "model": "deepseek-flash", "choices": [], "usage": {
        "prompt_tokens": 7, "completion_tokens": 11, "total_tokens": 18,
        "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 7}}

with Gateway(":memory:", transport=transport, env={"DEEPSEEK_API_KEY": "fake"}) as gw:
    res = gw.chat("u1", "deepseek", "p", "l1", "a1", [{"role": "user", "content": "hi"}], tier="offpeak")
    assert res.total_cost_nano == 7 * 1000 + 11 * 4000, res.total_cost_nano
    assert gw.get_user_summary("u1")["total_cost_nano"] == 51000
print("OK")
'''
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)

    @unittest.skipIf(PostgresLedger is None, "psycopg not installed")
    def test_postgres_ledger_rejects_blank_dsn_and_redacts_repr(self):
        for bad in ("", "   ", None):
            with self.assertRaises(ValueError):
                PostgresLedger(bad)  # type: ignore[arg-type]
        self.assertNotIn("password", repr(PostgresLedger).lower())


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_GUARD_REASON = dsn_guard_error(_BASE_DSN)


@unittest.skipIf(
    (not _PSYCOPG_AVAILABLE) or (_GUARD_REASON is not None),
    _GUARD_REASON if _GUARD_REASON is not None else "psycopg not installed",
)
class PostgresLedgerRealDBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Hard safety check before opening any connection: dedicated *_test database only.
        if _BASE_DSN is None or dsn_guard_error(_BASE_DSN) is not None:
            raise AssertionError("refusing to run PG tests against non-test database")

    def setUp(self):
        self._closables: list[Any] = []
        self._schemas: list[str] = []
        self.admin = psycopg.connect(_BASE_DSN, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        self.assertIsInstance(actual_db, str)
        self.assertTrue(actual_db.endswith("_test"), f"connected DB {actual_db} is not a _test DB")
        self.ddl_text = DDL_PATH.read_text(encoding="utf-8")
        self.schema = self._new_isolated_schema()
        self.apply_migration_directly(self.schema)

    def tearDown(self):
        for obj in reversed(self._closables):
            try:
                obj.close()
            except Exception:
                pass
        admin = self.admin
        try:
            if not admin.closed:
                dbname = admin.execute("SELECT current_database()").fetchone()[0]
                assert isinstance(dbname, str) and dbname.endswith("_test")
                for schema in self._schemas:
                    if not schema.startswith(SCHEMA_PREFIX):
                        raise AssertionError(f"refusing to drop unexpected schema {schema!r}")
                    admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        finally:
            admin.close()

    def _new_isolated_schema(self) -> str:
        schema = f"{SCHEMA_PREFIX}{uuid.uuid4().hex}"
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self._schemas.append(schema)
        return schema

    def dsn(self, schema: str | None = None, style: str = "keyword") -> str:
        assert _BASE_DSN is not None
        return dsn_for_schema(_BASE_DSN, schema or self.schema, style=style)

    def make_ledger(self, dsn: str | None = None) -> PostgresLedger:
        ledger = PostgresLedger(dsn if dsn is not None else self.dsn())
        self._closables.append(ledger)
        return ledger

    def make_gw(self, transport: FakeTransport, dsn: str | None = None, **kw) -> Gateway:
        ledger = self.make_ledger(dsn)
        kw.setdefault("env", dict(TEST_ENV))
        gw = Gateway(ledger=ledger, transport=transport, **kw)
        self._closables.append(gw)
        return gw

    def apply_migration_directly(self, schema: str, times: int = 2) -> None:
        with psycopg.connect(self.dsn(schema), autocommit=True) as conn:
            cur_schema = conn.execute("SELECT current_schema()").fetchone()[0]
            self.assertEqual(cur_schema, schema)
            for _ in range(times):
                conn.execute(self.ddl_text)

    def test_migration_creates_isolated_table_indexes_and_runs_twice(self):
        # Raw DDL execution without PostgresLedger (as colleague's filename-ordered runner does).
        self.apply_migration_directly(self.schema, times=2)
        row = self.admin.execute(
            """
            SELECT t.schemaname, c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_tables t ON t.tablename = c.relname AND t.schemaname = n.nspname
            WHERE c.oid = %s::regclass
            """,
            (f'"{self.schema}".llm_attempts',),
        ).fetchone()
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row[0], self.schema)
        self.assertEqual(row[1], "llm_attempts")

        idx = self.admin.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s",
            (self.schema, "llm_attempts"),
        ).fetchall()
        by_name = {r[0]: r[1] for r in idx}
        self.assertIn("llm_attempts_pkey", by_name)
        self.assertIn("idx_llm_attempts_user_created", by_name)
        self.assertIn("idx_llm_attempts_provider_created", by_name)
        self.assertIn("idx_llm_attempts_logical", by_name)
        self.assertTrue(by_name["llm_attempts_pkey"].startswith("CREATE UNIQUE INDEX"))
        self.assertIn("(user_id, created_at)", by_name["idx_llm_attempts_user_created"])
        self.assertIn("(provider, created_at)", by_name["idx_llm_attempts_provider_created"])

        # ensure_schema() on PostgresLedger is also idempotent in the same search_path.
        ledger = self.make_ledger()
        ledger.ensure_schema()
        ledger.ensure_schema()
        self.assertEqual(ledger.get_platform_provider_summary(), {})
        s = ledger.get_user_summary("nobody")
        self.assertEqual(s["calls"], 0)
        self.assertEqual(s["total_cost_nano"], 0)
        self.assertEqual(s["unknown_count"], 0)
        self.assertTrue(all(type(v) is int for k, v in s.items() if k != "user_id"))
        self.assertIsNone(ledger.get_attempt("missing"))
        self.assertEqual(ledger.get_user_attempts("nobody"), [])
        self.assertEqual(ledger.get_user_provider_summary("nobody"), {})
        ledger.close()
        ledger.close()  # idempotent close

    def test_keyword_dsn_and_uri_both_supported_and_share_schema(self):
        self.apply_migration_directly(self.schema)
        kw_dsn = self.dsn(style="keyword")
        uri_dsn = self.dsn(style="uri")
        self.assertIn("search_path", kw_dsn)
        self.assertIn("search_path", conninfo_to_dict(uri_dsn).get("options", ""))
        for dsn in (kw_dsn, uri_dsn):
            self.assertIsNone(dsn_guard_error(dsn))

        l_kw = self.make_ledger(kw_dsn)
        l_uri = self.make_ledger(uri_dsn)
        self.assertNotIn(self.schema[:4], repr(l_kw))
        self.assertNotIn(_BASE_DSN or "", repr(l_uri))

        l_kw.reserve(
            attempt_id="fmt-1", logical_id="lg-1", user_id="u-fmt", provider="deepseek",
            purpose="tutor", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
        )
        # Visible immediately on a different connection type without commit calls.
        seen = l_uri.get_attempt("fmt-1")
        self.assertIsNotNone(seen)
        assert seen is not None
        self.assertEqual(seen["status"], "in_flight")
        self.assertIsNone(seen["finished_at"])
        self.assertTrue(seen["created_at"].endswith("Z"))
        self.assertEqual(l_uri.get_attempt("fmt-1"), l_kw.get_attempt("fmt-1"))

    def _seed_historical_kimi_row(self, ledger, *, attempt_id, logical_id, user_id, usage, tier,
                                  created_at, finished_at=None, price_tier=None):
        u_b, u_c = parse_kimi_usage(usage, tier)
        ledger.reserve(
            attempt_id=attempt_id, logical_id=logical_id, user_id=user_id, provider="kimi",
            purpose="tutor", request_model="kimi-k3.1-pro", price_version=PRICE_VERSION,
            price_tier=price_tier or tier, created_at=to_utc_iso(created_at),
        )
        ledger.finalize(
            attempt_id, status="succeeded", error_code=None, http_status=200,
            response_model="kimi-k3.1-pro", response_id=f"resp-{attempt_id}", latency_ms=10,
            finished_at=to_utc_iso(finished_at or created_at), usage=u_b, costs=u_c,
        )
        return ledger.get_attempt(attempt_id)

    def test_doc_section4_reconciliation_restart_and_half_open_ranges(self):
        # Historical Pro row written directly as an offline historical ledger record.
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=10_000, c=1_000, hit=4_000, miss=6_000, cached=4_000),
                            model="deepseek-flash", resp_id="ds-a"))
        t.push(200, ok_body(ds_usage(p=2_000, c=500, hit=0, miss=2_000, cached=0),
                            model="deepseek-flash", resp_id="ds-b"))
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
        self._seed_historical_kimi_row(
            gw.ledger, attempt_id="att-a-km", logical_id="log-a-km", user_id="A",
            usage=kimi_usage(p=1_000, c=100, cached=400, write=200, reasoning=60),
            tier="1h", created_at=times[1], finished_at=times[1] + timedelta(milliseconds=20),
        )
        current[0] = times[2]
        gw.chat("B", "deepseek", "tutor", "log-b-ds", "att-b-ds", MSGS, tier="offpeak")
        current[0] = times[3]
        with self.assertRaises(ProviderTimeoutError):
            gw.chat("B", "kimi", "tutor", "log-b-km", "att-b-km", MSGS, cache_ttl="5m")
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(t.calls[2].payload["model"], "kimi-k3.2-flash")

        row_a = gw.ledger.get_attempt("att-a-ds")
        self.assertIsNotNone(row_a)
        assert row_a is not None
        self.assertTrue(row_a["created_at"].endswith("Z"))
        self.assertTrue(row_a["finished_at"].endswith("Z"))
        self.assertIs(type(row_a["total_cost_nano"]), int)

        gw.close()
        # Fresh objects simulate process restart on the same DSN/schema.
        t2 = FakeTransport()
        gw2 = self.make_gw(t2, clock=lambda: times[0])
        self.assertEqual(gw2.ledger.get_attempt("att-a-ds"), row_a)

        with self.assertRaises(DuplicateAttemptError):
            gw2.chat("A", "deepseek", "tutor", "log-a-ds", "att-a-ds", MSGS, tier="peak")
        self.assertEqual(len(t2.calls), 0)

        ua = gw2.get_user_summary("A")
        self.assertEqual((ua["calls"], ua["total_tokens"], ua["total_cost_nano"], ua["unknown_count"]),
                         (2, 12_100, 37_880_000, 0))
        ub = gw2.get_user_summary("B")
        self.assertEqual((ub["calls"], ub["total_tokens"], ub["total_cost_nano"], ub["unknown_count"]),
                         (2, 2_500, 4_000_000, 1))
        self.assertEqual(ub["in_flight_count"], 0)
        for val in ua.values():
            if isinstance(val, int):
                self.assertIs(type(val), int)

        upa = gw2.get_user_provider_summary("A")
        self.assertEqual(set(upa), {"deepseek", "kimi"})
        self.assertEqual(upa["deepseek"]["total_cost_nano"], 20_160_000)
        self.assertEqual(upa["deepseek"]["total_tokens"], 11_000)
        self.assertEqual(upa["kimi"]["total_cost_nano"], 17_720_000)
        self.assertEqual(upa["kimi"]["total_tokens"], 1_100)
        for k, v in upa.items():
            self.assertEqual(v["provider"], k)
            self.assertEqual(v["user_id"], "A")

        upb = gw2.get_user_provider_summary("B")
        self.assertEqual(upb["kimi"]["unknown_count"], 1)
        self.assertEqual(upb["kimi"]["total_cost_nano"], 0)
        self.assertIsNone(gw2.ledger.get_attempt("att-b-km")["total_cost_nano"])

        plat = gw2.get_platform_provider_summary()
        self.assertEqual(set(plat), {"deepseek", "kimi"})
        self.assertEqual((plat["deepseek"]["calls"], plat["deepseek"]["total_tokens"],
                          plat["deepseek"]["total_cost_nano"], plat["deepseek"]["unknown_count"]),
                         (2, 13_500, 24_160_000, 0))
        self.assertEqual((plat["kimi"]["calls"], plat["kimi"]["total_tokens"],
                          plat["kimi"]["total_cost_nano"], plat["kimi"]["unknown_count"]),
                         (2, 1_100, 17_720_000, 1))
        self.assertEqual(sum(v["total_tokens"] for v in plat.values()), 14_600)
        self.assertEqual(sum(v["total_cost_nano"] for v in plat.values()), 41_880_000)
        self.assertEqual(ua["total_cost_nano"] + ub["total_cost_nano"], 41_880_000)

        left = gw2.get_platform_provider_summary("2026-12-23T01:00:00Z", "2026-12-23T01:20:00Z")
        right = gw2.get_platform_provider_summary("2026-12-23T01:20:00Z", "2026-12-23T01:40:00Z")
        self.assertEqual(sum(v["calls"] for v in left.values()), 2)
        self.assertEqual(sum(v["calls"] for v in right.values()), 2)
        self.assertEqual(sum(v["total_tokens"] for v in left.values()), 12_100)
        self.assertEqual(sum(v["total_tokens"] for v in right.values()), 2_500)
        self.assertEqual(sum(v["total_cost_nano"] for v in right.values()), 4_000_000)

        rows_boundary = gw2.get_user_attempts("B", "2026-12-23T01:20:00Z", "2026-12-23T01:20:00.001Z")
        self.assertEqual([r["attempt_id"] for r in rows_boundary], ["att-b-ds"])
        self.assertEqual(gw2.get_user_attempts("B", "2026-12-23T01:20:00Z", "2026-12-23T01:20:00Z"), [])
        self.assertEqual(gw2.get_platform_provider_summary("2026-12-23T01:20:00Z", "2026-12-23T01:20:00Z"), {})

        # Timezone offsets and non-UTC datetimes normalize identically to SQLite semantics.
        shifted = gw2.get_user_attempts("A", start="2026-12-23T09:10:00+08:00")
        self.assertEqual({r["attempt_id"] for r in shifted}, {"att-a-km"})
        sh_tz = gw2.get_user_attempts(
            "A", start=datetime(2026, 12, 23, 9, 10, tzinfo=timezone(timedelta(hours=8)))
        )
        self.assertEqual({r["attempt_id"] for r in sh_tz}, {"att-a-km"})
        # Naive datetime follows to_utc_iso convention: interpreted as UTC.
        sh_naive = gw2.get_user_attempts("A", start=datetime(2026, 12, 23, 1, 10))
        self.assertEqual({r["attempt_id"] for r in sh_naive}, {"att-a-km"})

        # Pagination: limit/offset and offset-only (no LIMIT in SQL), limit=0.
        all_a = gw2.get_user_attempts("A")
        self.assertEqual([r["attempt_id"] for r in all_a], ["att-a-ds", "att-a-km"])
        self.assertEqual(gw2.get_user_attempts("A", limit=1), [all_a[0]])
        self.assertEqual(gw2.get_user_attempts("A", limit=5, offset=1), [all_a[1]])
        self.assertEqual(gw2.get_user_attempts("A", offset=1), [all_a[1]])
        self.assertEqual(gw2.get_user_attempts("A", limit=0), [])
        for bad_offset in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                gw2.get_user_attempts("A", offset=bad_offset)  # type: ignore[arg-type]
        for bad_limit in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                gw2.get_user_attempts("A", limit=bad_limit)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            gw2.get_user_summary("A", start=12345)  # type: ignore[arg-type]

    def test_finalize_once_unknown_attempt_guards_and_late_reconciliation(self):
        ledger = self.make_ledger()
        u = UsageBreakdown(10, 10, 0, 0, 2, 12, None, None)
        c = CostBreakdown(20_000, 0, 0, 16_000, 36_000)
        ledger.reserve(
            attempt_id="fa-1", logical_id="l1", user_id="u1", provider="deepseek",
            purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
        )
        for kw in (
            {"status": "in_flight"},
            {"status": "succeeded", "costs": c},
            {"status": "failed", "costs": c},
        ):
            with self.assertRaises(ValueError):
                ledger.finalize("fa-1", **kw)  # type: ignore[arg-type]
        self.assertEqual(ledger.get_attempt("fa-1")["status"], "in_flight")

        # usage-without-costs is allowed for unpriced models: tokens settle, costs stay NULL/unknown.
        ledger.reserve(
            attempt_id="fa-unpriced", logical_id="l-unp", user_id="u-unpriced", provider="kimi",
            purpose="p", request_model="kimi-k3.2-flash", price_version=KIMI_FLASH_PRICE_VERSION,
            price_tier="5m",
        )
        ledger.finalize("fa-unpriced", status="succeeded", usage=u)
        unpriced_row = ledger.get_attempt("fa-unpriced")
        assert unpriced_row is not None
        self.assertEqual(unpriced_row["status"], "succeeded")
        self.assertIsNone(unpriced_row["total_cost_nano"])
        for col in ("cost_uncached_nano", "cost_cache_read_nano", "cost_cache_write_nano", "cost_output_nano"):
            self.assertIsNone(unpriced_row[col])
        self.assertEqual(
            (unpriced_row["prompt_tokens"], unpriced_row["completion_tokens"], unpriced_row["total_tokens"]),
            (10, 2, 12),
        )
        us = ledger.get_user_summary("u-unpriced")
        self.assertEqual(
            (us["calls"], us["unknown_count"], us["in_flight_count"], us["total_cost_nano"],
             us["prompt_tokens"], us["total_tokens"]),
            (1, 1, 0, 0, 10, 12),
        )
        with self.assertRaises(AttemptAlreadyFinalizedError):
            ledger.finalize("fa-unpriced", status="succeeded", usage=u, costs=c)
        self.assertEqual(ledger.get_attempt("fa-unpriced"), unpriced_row)

        ledger.finalize("fa-1", status="succeeded", usage=u, costs=c, finished_at="2026-12-23T02:00:00Z")
        done = ledger.get_attempt("fa-1")
        self.assertEqual(done["total_cost_nano"], 36_000)
        self.assertEqual(done["finished_at"], "2026-12-23T02:00:00.000000Z")
        for status in ("failed", "succeeded"):
            with self.assertRaises(AttemptAlreadyFinalizedError):
                ledger.finalize("fa-1", status=status, error_code="late", usage=u if status == "succeeded" else None,
                                costs=c if status == "succeeded" else None)
        self.assertEqual(ledger.get_attempt("fa-1"), done)

        with self.assertRaises(ValueError):
            ledger.finalize("missing-attempt", status="failed")
        for field in ("attempt_id", "logical_id", "user_id", "purpose"):
            kw: dict[str, Any] = dict(
                attempt_id="blank-1", logical_id="l1", user_id="u1", provider="deepseek",
                purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
            )
            kw[field] = " \t "
            with self.assertRaises(ValueError):
                ledger.reserve(**kw)
        self.assertIsNone(ledger.get_attempt("blank-1"))

        # Late response arrives after a crash left the attempt in_flight: settles once.
        ledger.reserve(
            attempt_id="late-1", logical_id="l1", user_id="u1", provider="deepseek",
            purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
        )
        self.assertEqual(ledger.get_user_summary("u1")["in_flight_count"], 1)
        self.assertEqual(ledger.get_user_summary("u1")["unknown_count"], 1)
        ledger.finalize("late-1", status="succeeded", usage=u, costs=c)
        s = ledger.get_user_summary("u1")
        self.assertEqual((s["in_flight_count"], s["unknown_count"], s["total_cost_nano"]), (0, 0, 2 * 36_000))
        with self.assertRaises(AttemptAlreadyFinalizedError):
            ledger.finalize("late-1", status="succeeded", usage=u, costs=c)

    def test_crash_in_flight_visible_cross_connection_and_survives_restart(self):
        observed: dict[str, Any] = {}

        def crashy(req):
            with PostgresLedger(self.dsn()) as other:
                row = other.get_attempt("crash-1")
                s = other.get_user_summary("u1")
                observed["status"] = row["status"]
                observed["cost"] = row["total_cost_nano"]
                observed["in_flight"] = s["in_flight_count"]
                observed["unknown"] = s["unknown_count"]
            raise KeyboardInterrupt("simulated worker kill")

        t = FakeTransport()
        t.handler = crashy
        gw = self.make_gw(t)
        with self.assertRaises(KeyboardInterrupt):
            gw.chat("u1", "deepseek", "p", "l1", "crash-1", MSGS, tier="peak")
        self.assertEqual(observed, {"status": "in_flight", "cost": None, "in_flight": 1, "unknown": 1})
        gw.close()

        t2 = FakeTransport()
        gw2 = self.make_gw(t2)
        self.assertEqual(gw2.ledger.get_attempt("crash-1")["status"], "in_flight")
        with self.assertRaises(DuplicateAttemptError):
            gw2.chat("u1", "deepseek", "p", "l1", "crash-1", MSGS, tier="peak")
        self.assertEqual(len(t2.calls), 0)

    def test_concurrent_same_attempt_id_exactly_once_across_users_and_connections(self):
        n = 16
        users = [f"race-user-{i % 2}" for i in range(n)]
        barrier = threading.Barrier(n)
        lock = threading.Lock()
        outcomes: list[tuple[str, Any]] = []
        transport_calls = 0
        tlock = threading.Lock()

        def slow_transport(req):
            nonlocal transport_calls
            with tlock:
                transport_calls += 1
            time.sleep(0.05)
            return HttpResponse(200, ok_body(ds_usage(p=50, c=10, hit=10, miss=40)))

        def worker(i: int):
            barrier.wait(timeout=15)
            try:
                with Gateway(
                    ledger=PostgresLedger(self.dsn()),
                    transport=slow_transport,
                    env=dict(TEST_ENV),
                ) as gw:
                    r = gw.chat(users[i], "deepseek", "p", f"log-{i}", "race-global-id", MSGS, tier="peak")
                    res = ("ok", r.total_cost_nano, users[i])
            except DuplicateAttemptError:
                res = ("dup", None, users[i])
            except Exception as exc:
                res = ("err", repr(exc), users[i])
            with lock:
                outcomes.append(res)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)
        self.assertFalse(any(th.is_alive() for th in threads))

        kinds = [o[0] for o in outcomes]
        self.assertEqual(kinds.count("ok"), 1, outcomes)
        self.assertEqual(kinds.count("dup"), n - 1, outcomes)
        self.assertEqual(transport_calls, 1)

        ledger = self.make_ledger()
        # Exactly one row globally for this attempt_id across both users.
        total_in_schema = self.admin.execute(
            sql.SQL("SELECT COUNT(*) FROM {} WHERE attempt_id = %s").format(
                sql.Identifier(self.schema, "llm_attempts")
            ),
            ("race-global-id",),
        ).fetchone()[0]
        self.assertEqual(total_in_schema, 1)
        u0 = ledger.get_user_summary("race-user-0")
        u1 = ledger.get_user_summary("race-user-1")
        self.assertEqual(u0["calls"] + u1["calls"], 1)
        ok_cost = next(o[1] for o in outcomes if o[0] == "ok")
        self.assertEqual(u0["total_cost_nano"] + u1["total_cost_nano"], ok_cost)

    def test_concurrent_finalize_settles_exactly_once(self):
        ledger = self.make_ledger()
        ledger.reserve(
            attempt_id="fin-race", logical_id="l", user_id="u1", provider="deepseek",
            purpose="p", request_model="deepseek-flash", price_version=PRICE_VERSION, price_tier="peak",
        )
        n = 12
        barrier = threading.Barrier(n)
        payloads = []
        for i in range(n):
            u = UsageBreakdown(10 * (i + 1), 10 * (i + 1), 0, 0, 5, 10 * (i + 1) + 5, None, None)
            c = CostBreakdown(1000 * (i + 1), 0, 0, 2000, 3000 * (i + 1))
            payloads.append((u, c))

        def worker(i: int) -> str:
            barrier.wait(timeout=15)
            with PostgresLedger(self.dsn()) as local:
                try:
                    u, c = payloads[i]
                    local.finalize("fin-race", status="succeeded", usage=u, costs=c)
                    return "ok"
                except AttemptAlreadyFinalizedError:
                    return "already"

        with ThreadPoolExecutor(max_workers=n) as pool:
            results = list(pool.map(worker, range(n)))
        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("already"), n - 1, results)
        row = ledger.get_attempt("fin-race")
        self.assertEqual(row["status"], "succeeded")
        matching = [
            i for i, (u, c) in enumerate(payloads)
            if row["prompt_tokens"] == u.prompt_tokens and row["total_cost_nano"] == c.total_cost_nano
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(ledger.get_user_summary("u1")["total_cost_nano"], row["total_cost_nano"])

    def test_concurrent_distinct_chats_multi_user_and_schema_isolation(self):
        # Ledger 1 (self.schema) has users A, B plus a system principal; Ledger 2 is a separate schema scope.
        other_schema = self._new_isolated_schema()
        self.apply_migration_directly(other_schema)

        def make_transport() -> FakeTransport:
            t = FakeTransport()
            t.handler = lambda req: HttpResponse(
                200, ok_body(ds_usage(p=100, c=20, hit=40, miss=60), content="ok-content")
            )
            return t

        # Shared PostgresLedger instance across threads (exercises internal locking too).
        shared_ledger = self.make_ledger()
        shared_gw = Gateway(ledger=shared_ledger, transport=make_transport(), env=dict(TEST_ENV))
        self._closables.append(shared_gw)

        jobs = [("A", f"a-{i}") for i in range(10)] + [("B", f"b-{i}") for i in range(10)]
        def run_one(args):
            uid, aid = args
            return shared_gw.chat(uid, "deepseek", "p", f"log-{aid}", aid, MSGS, tier="offpeak").total_cost_nano

        with ThreadPoolExecutor(max_workers=8) as pool:
            costs = list(pool.map(run_one, jobs))
        unit_cost = costs[0]
        self.assertEqual(shared_gw.get_user_summary("A")["total_cost_nano"], 10 * unit_cost)
        self.assertEqual(shared_gw.get_user_summary("B")["total_cost_nano"], 10 * unit_cost)

        # System principal in the same ledger scope: included in platform, excluded from person reports.
        sys_t = make_transport()
        sys_gw = self.make_gw(sys_t)
        sys_gw.chat("system-internal", "deepseek", "knowledge_build", "sys-l1", "sys-a1", MSGS, tier="offpeak")
        self.assertEqual(shared_gw.get_user_summary("system-internal")["calls"], 1)
        self.assertEqual(shared_gw.get_user_summary("A")["calls"], 10)
        self.assertTrue(all(r["user_id"] == "A" for r in shared_gw.get_user_attempts("A")))
        self.assertNotIn("system-internal", shared_gw.get_user_provider_summary("A"))
        plat = shared_gw.get_platform_provider_summary()
        self.assertEqual(plat["deepseek"]["calls"], 21)

        # Separate schema = separate ledger scope; nothing leaks between schemas.
        ledger2 = self.make_ledger(self.dsn(other_schema, style="uri"))
        self.assertEqual(ledger2.get_platform_provider_summary(), {})
        self.assertEqual(ledger2.get_user_summary("A")["calls"], 0)
        gw2 = Gateway(ledger=ledger2, transport=make_transport(), env=dict(TEST_ENV))
        self._closables.append(gw2)
        gw2.chat("A", "deepseek", "p", "other-log", "a-0", MSGS, tier="offpeak")
        self.assertEqual(ledger2.get_user_summary("A")["calls"], 1)
        # Same attempt_id 'a-0' is allowed in the other ledger scope because table is schema-local.
        self.assertEqual(shared_gw.get_user_summary("A")["calls"], 10)

    def test_unknown_usage_invalid_usage_http_error_with_and_without_usage(self):
        t = FakeTransport()
        # missing usage -> failed, unknown cost
        t.push(200, {"id": "r-nou", "model": "deepseek-flash", "choices": []})
        # invalid usage (hit+miss != prompt) -> failed, unknown cost
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=40, miss=30)))
        # timeout -> failed, unknown cost, no retry
        t.queue.append(TimeoutError("boom"))
        # non-2xx WITH valid usage -> failed but billed
        t.push(429, ok_body(ds_usage(p=100, c=20, hit=40, miss=60, cached=40), content="err-canary"))
        # non-2xx without usage -> failed unknown, no error body persisted
        t.push(503, {"error": {"message": "HTTP_ERR_BODY_CANARY_991", "type": "server_error"}})

        gw = self.make_gw(t)
        with self.assertRaises(MissingUsageError):
            gw.chat("u1", "deepseek", "p", "l1", "e1", MSGS, tier="peak")
        with self.assertRaises(InvalidUsageError):
            gw.chat("u1", "deepseek", "p", "l2", "e2", MSGS, tier="peak")
        with self.assertRaises(ProviderTimeoutError):
            gw.chat("u1", "deepseek", "p", "l3", "e3", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 3)  # no implicit retries

        with self.assertRaises(ProviderHTTPError):
            gw.chat("u1", "deepseek", "p", "l4", "e4", MSGS, tier="peak")
        with self.assertRaises(ProviderHTTPError):
            gw.chat("u1", "deepseek", "p", "l5", "e5", MSGS, tier="peak")
        self.assertEqual(len(t.calls), 5)

        r4 = gw.ledger.get_attempt("e4")
        self.assertEqual(r4["status"], "failed")
        self.assertEqual(r4["error_code"], "http_error")
        self.assertEqual(r4["http_status"], 429)
        self.assertIsNotNone(r4["total_cost_nano"])
        self.assertIsNone(r4["response_model"])

        s = gw.get_user_summary("u1")
        self.assertEqual((s["calls"], s["unknown_count"], s["in_flight_count"]), (5, 4, 0))
        self.assertEqual(s["total_cost_nano"], r4["total_cost_nano"])
        self.assertEqual(s["prompt_tokens"], 100)
        self.assertEqual(s["total_tokens"], 120)
        # reasoning/safety never reported in these payloads
        self.assertEqual((s["reasoning_tokens"], s["reasoning_unknown_count"]), (0, 5))
        self.assertEqual((s["safety_tokens"], s["safety_unknown_count"]), (0, 5))

        # Missing API key path on DeepSeek: fails before transport, still reserves and finalizes once.
        gw_nokey = self.make_gw(FakeTransport(), env={})
        with self.assertRaises(MissingAPIKeyError) as ctx:
            gw_nokey.chat("u2", "deepseek", "p", "lk", "k-nokey", MSGS, tier="peak")
        self.assertNotIn(FAKE_KIMI_KEY, str(ctx.exception))
        self.assertEqual(len(gw_nokey._transport.calls), 0)  # type: ignore[attr-defined]
        self.assertEqual(gw_nokey.get_user_summary("u2")["calls"], 1)
        self.assertEqual(gw_nokey.get_user_summary("u2")["unknown_count"], 1)
        self.assertEqual(gw_nokey.ledger.get_attempt("k-nokey")["error_code"], "missing_api_key")

    def test_reasoning_and_safety_unknown_counts_and_subitems_not_double_counted(self):
        t = FakeTransport()
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=40, miss=60, reasoning=5)))
        t.push(200, ok_body(ds_usage(p=100, c=20, hit=40, miss=60, safety=3)))
        t.push(200, ok_body(kimi_usage(p=50, c=10), model="kimi-k3.2-flash"))
        t.push(200, ok_body(ds_usage(p=10, c=2, hit=0, miss=10, reasoning=0, safety=0)))
        gw = self.make_gw(t)
        r1 = gw.chat("u1", "deepseek", "p", "l1", "s1", MSGS, tier="offpeak")
        gw.chat("u1", "deepseek", "p", "l2", "s2", MSGS, tier="offpeak")
        gw.chat("u2", "kimi", "p", "l3", "s3", MSGS)
        gw.chat("u1", "deepseek", "p", "l5", "s5", MSGS, tier="offpeak")

        self.assertEqual(r1.usage.completion_tokens, 20)
        self.assertEqual(r1.usage.total_tokens, 120)
        s1 = gw.get_user_summary("u1")
        self.assertEqual((s1["calls"], s1["reasoning_tokens"], s1["reasoning_unknown_count"]), (3, 5, 1))
        self.assertEqual((s1["safety_tokens"], s1["safety_unknown_count"]), (3, 1))
        self.assertEqual(s1["total_tokens"], 120 + 120 + 12)
        s2 = gw.get_user_summary("u2")
        self.assertEqual((s2["reasoning_tokens"], s2["reasoning_unknown_count"]), (0, 1))
        plat = gw.get_platform_provider_summary()
        self.assertEqual(plat["deepseek"]["calls"], 3)
        self.assertEqual(plat["deepseek"]["reasoning_unknown_count"], 1)
        self.assertEqual(plat["deepseek"]["safety_unknown_count"], 1)
        self.assertEqual(plat["deepseek"]["safety_tokens"], 3)
        self.assertEqual(plat["kimi"]["safety_unknown_count"], 1)

    def test_large_costs_sum_exact_and_price_version_pinned(self):
        # Historical K3.1 Pro large sums exercised on PostgresLedger via offline historical rows.
        ledger = self.make_ledger()
        expected = 0
        for i, ttl in enumerate(("5m", "1h", "5m")):
            row = self._seed_historical_kimi_row(
                ledger, attempt_id=f"big-a{i}", logical_id=f"big-l{i}", user_id="big",
                usage=kimi_usage(p=1_000_000, c=1_000_000), tier=ttl,
                created_at=datetime(2026, 12, 23, 2, i, tzinfo=timezone.utc), price_tier=ttl,
            )
            self.assertGreater(row["total_cost_nano"], 2**31)
            expected += row["total_cost_nano"]
        s = ledger.get_user_summary("big")
        self.assertIs(type(s["total_cost_nano"]), int)
        self.assertEqual(s["total_cost_nano"], expected)
        rows = ledger.get_user_attempts("big")
        self.assertEqual({r["price_version"] for r in rows}, {PRICE_VERSION})
        self.assertEqual({r["price_tier"] for r in rows}, {"5m", "1h"})
        self.assertEqual({r["request_model"] for r in rows}, {"kimi-k3.1-pro"})

    def test_parameterized_queries_and_no_secret_message_or_raw_error_persistence(self):
        t = FakeTransport()
        content_canary = "ASSISTANT_CONTENT_CANARY_44dd"
        reasoning_canary = "REASONING_TRACE_CANARY_55ee"
        http_err_canary = "HTTP_RAW_ERROR_CANARY_66ff"
        t.push(200, ok_body(
            ds_usage(p=7, c=11, hit=0, miss=7),
            content=content_canary,
            reasoning_text=reasoning_canary,
            resp_id="resp-ok-1",
        ))
        t.push(400, {"error": {"message": http_err_canary}})
        gw = self.make_gw(t)

        evil_id = "u1'); DROP TABLE llm_attempts; -- % _ '"
        gw.chat(evil_id, "deepseek", "p", "lg-1", "att-sql-1", MSGS, tier="offpeak")
        with self.assertRaises(ProviderHTTPError):
            gw.chat(evil_id, "deepseek", "p", "lg-2", "att-sql-2", MSGS, tier="offpeak")

        # Literal equality: no wildcard or SQL injection behavior.
        rows = gw.get_user_attempts(evil_id)
        self.assertEqual(len(rows), 2)
        self.assertEqual(gw.get_user_attempts("u1"), [])
        self.assertEqual(gw.get_user_attempts("%"), [])
        self.assertEqual(gw.get_user_attempts("u1' OR '1'='1"), [])
        self.assertEqual(gw.get_user_summary(evil_id)["calls"], 2)
        self.assertEqual(gw.get_user_summary("u1")["calls"], 0)
        self.assertIsNotNone(gw.ledger.get_attempt("att-sql-1"))
        self.assertIsNone(gw.ledger.get_attempt("x' OR 1=1 --"))
        # Table still intact after injection attempts.
        self.assertEqual(gw.get_platform_provider_summary()["deepseek"]["calls"], 2)

        # Only metadata columns exist; never messages/keys/raw bodies.
        cols = {
            r[0]
            for r in self.admin.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
                (self.schema, "llm_attempts"),
            ).fetchall()
        }
        for forbidden_col in ("messages", "prompt", "content", "response", "response_body", "api_key", "authorization", "error_body"):
            self.assertNotIn(forbidden_col, cols)

        all_rows = self.admin.execute(
            sql.SQL("SELECT * FROM {}").format(sql.Identifier(self.schema, "llm_attempts"))
        ).fetchall()
        serialized = json.dumps(all_rows, default=str, ensure_ascii=False)
        for forbidden in (
            content_canary,
            reasoning_canary,
            http_err_canary,
            FAKE_DS_KEY,
            FAKE_KIMI_KEY,
            "Bearer",
            "CANARY_PROMPT_",
        ):
            self.assertNotIn(forbidden, serialized)
        # Logical ids / attempt ids / response ids remain queryable metadata.
        self.assertEqual(gw.ledger.get_attempt("att-sql-1")["response_id"], "resp-ok-1")
        self.assertIsNone(gw.ledger.get_attempt("att-sql-2")["response_id"])


if __name__ == "__main__":
    unittest.main()
