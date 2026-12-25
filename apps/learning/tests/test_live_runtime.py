"""P2 live K1 integration tests: real PostgreSQL temp schemas, real LiveModels/Gateway/PostgresLedger,
and fake Gateway transport (no network, no real API keys, replay regression untouched).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

APP_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = APP_DIR / "migrations"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from fastapi.testclient import TestClient  # noqa: E402

from learning import db, domain, k1, migrate, worker  # noqa: E402
from learning.api import create_app  # noqa: E402
from learning.errors import DomainError  # noqa: E402
from learning.live_models import LiveOutputError  # noqa: E402
from learning.schemas import GoalCreateIn  # noqa: E402
from llm_gateway import Gateway, HttpResponse  # noqa: E402
from llm_gateway.pg_ledger import PostgresLedger  # noqa: E402

SCHEMA_RE = re.compile(r"^p2live_[0-9a-f]{16}$")
SCHEMA_PREFIX = "p2live_"
EXPECTED_001_SHA256 = "f124b3fbb59aea2845bf6a9371a286c624d158f641b10fef2a245ad57e860637"
PRICE_VERSION = "2026-12-23"

FAKE_DS_KEY = "sk-fake-p2-ds-key-NOT-REAL-0001"
FAKE_KIMI_KEY = "sk-fake-p2-kimi-legacy-key-NOT-REAL-0002"
FAKE_KIMI_PRODUCT_KEY = "sk-fake-p2-kimi-product-key-NOT-REAL-0003"
FAKE_ENV_DS = {"DEEPSEEK_API_KEY": FAKE_DS_KEY}
FAKE_ENV_KIMI = {
    "KIMI_FLASH_API_ENABLED": "1",
    "MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY,
}
FAKE_ENV_ALL = {
    "DEEPSEEK_API_KEY": FAKE_DS_KEY,
    **FAKE_ENV_KIMI,
    "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
}

FORBIDDEN_PUBLIC_KEYS = {
    "private_spec",
    "expected_direction",
    "condition_fingerprint",
    "rubric",
    "rubric_version",
    "knowledge_version",
    "input_snapshot",
    "steps",
    "token_hash",
    "lease_token",
    "request_hash",
    "classification",
    "uncertainty",
    "error_code",
    "items",
    "total_cost_nano",
    "prompt_tokens",
    "completion_tokens",
    "price_tier",
    "raw",
    "model_output",
}
LATEST_ATTEMPT_FIELDS = {
    "attempt_id",
    "task_id",
    "task_version",
    "text",
    "direction",
    "help_state",
    "corrected",
}

ENV_KEYS_TO_CLEAR = [
    "LEARNING_MODE",
    "LEARNING_PROVIDER",
    "LEARNING_DEEPSEEK_TIER",
    "LEARNING_KIMI_CACHE_TTL",
    "LEARNING_MODEL_TIMEOUT_SECONDS",
    "LEARNING_WORKER_FAIL_RUN_IDS",
    "LEARNING_WORKER_FAIL_AFTER_ASSESS_RUN_IDS",
    "LEARNING_WORKER_CRASH_RUN_IDS",
    "LEARNING_WORKER_COMPUTE_DELAY_SECONDS",
    "LEARNING_WORKER_LEASE_SECONDS",
    "DEEPSEEK_API_KEY",
    "MOONSHOT_API_KEY",
    "MOONSHOT_PRODUCT_API_KEY",
    "KIMI_FLASH_API_ENABLED",
]


def dsn_guard_error(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid DSN"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL dbname must end with '_test'"
    return None


def schema_dsn(base_dsn: str, schema: str) -> str:
    if not SCHEMA_RE.match(schema):
        raise ValueError("refusing unexpected schema name")
    info = conninfo_to_dict(base_dsn)
    prev = info.get("options") or ""
    opt = f'-c search_path="{schema}"'
    opts = f"{prev} {opt}".strip() if prev else opt
    return make_conninfo(base_dsn, options=opts)


def default_quote(answer: str) -> str:
    compact = answer.strip()
    for i in range(len(compact)):
        sub = compact[i : i + 10]
        if len(sub) >= 2 and sum(1 for c in sub if not c.isspace()) >= 2 and any(c.isalnum() for c in sub):
            return sub
    return compact[:4] if compact else "概率"


class FakeTransport:
    """Callable-style send(request) transport for Gateway; zero sockets, full request log."""

    def __init__(self):
        self.requests = []
        self.assess_script: list[Any] = []
        self.tutor_script: list[Any] = []
        self.assess_default: Any = lambda u, r: {"result": "met", "quote": default_quote(u["answer"])}
        self.tutor_default: Any = lambda u, r: {"action": "assess", "explanation": None}
        self._lock = threading.Lock()

    def send(self, request) -> HttpResponse:
        with self._lock:
            self.requests.append(request)
            idx = len(self.requests) - 1
        user_msg = json.loads(request.payload["messages"][1]["content"])
        if "answer" in user_msg:
            script, default = self.assess_script, self.assess_default
        elif "event_kind" in user_msg:
            script, default = self.tutor_script, self.tutor_default
        else:
            raise AssertionError("unrecognized model request payload")

        item = script.pop(0) if script else default
        if callable(item):
            item = item(user_msg, request)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, HttpResponse):
            return item
        if isinstance(item, tuple) and len(item) == 2:
            status, body = item
            if isinstance(body, dict):
                return HttpResponse(status_code=status, body=body)
            raw = body if isinstance(body, (bytes, str)) else json.dumps(body, ensure_ascii=False)
            return HttpResponse(status_code=status, body=raw)
        content = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        usage: dict[str, Any] = {
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
        }
        if "deepseek" in request.url:
            usage["prompt_cache_hit_tokens"] = 10
            usage["prompt_cache_miss_tokens"] = 110
        else:
            usage["cached_tokens"] = 10
        return HttpResponse(
            status_code=200,
            body={
                "id": f"chatcmpl-fake-{idx + 1}",
                "object": "chat.completion",
                "created": 1760000000,
                "model": request.payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            },
        )


class OfflineGuardTests(unittest.TestCase):
    def test_dsn_guard_only_allows_test_db(self):
        self.assertIsNone(dsn_guard_error("postgresql://u:pw@127.0.0.1:55433/study_p1_test"))
        secret = "P2_SECRET_SHOULD_NOT_LEAK_999"
        for bad in (
            None,
            "",
            "not a dsn",
            f"postgresql://u:{secret}@127.0.0.1:55433/study_p1_dev",
            "postgresql://u:pw@127.0.0.1:5432/postgres",
            "host=127.0.0.1 dbname=_test",
        ):
            reason = dsn_guard_error(bad)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, str(reason))

    def test_live_models_import_surface(self):
        from learning.live_models import LiveModels as LM

        self.assertEqual(LM, __import__("learning.live_runtime", fromlist=["LiveModels"]).LiveModels)
        self.assertIsInstance(LiveOutputError("x"), Exception)


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_GUARD_REASON = dsn_guard_error(_BASE_DSN)


@unittest.skipIf(_GUARD_REASON is not None, _GUARD_REASON or "guarded out")
class LiveK1PostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        assert _BASE_DSN is not None
        self._base_dsn = _BASE_DSN
        self._expected_db = conninfo_to_dict(_BASE_DSN).get("dbname")
        self.admin = psycopg.connect(self._base_dsn, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        if not (isinstance(actual_db, str) and actual_db.endswith("_test")) or actual_db != self._expected_db:
            self.admin.close()
            raise AssertionError("refusing non-test database")
        self.schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.dsn = schema_dsn(self._base_dsn, self.schema)
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute("SELECT current_schema(), current_database()").fetchone()
            if row[0] != self.schema or row[1] != self._expected_db:
                raise AssertionError("schema isolation check failed")
        migrate.run_migrations(self.dsn)

        self._env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patcher.start()
        for k in ENV_KEYS_TO_CLEAR:
            os.environ.pop(k, None)

        self._clients: list[TestClient] = []
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        for c in self._clients:
            try:
                c.close()
            except Exception:
                pass
        self._env_patcher.stop()
        try:
            self.admin.execute("SET lock_timeout = '10s'")
            if SCHEMA_RE.match(self.schema):
                self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.admin.close()

    def client(self) -> TestClient:
        app = create_app(database_url=self.dsn)
        c = TestClient(app)
        c.__enter__()
        self._clients.append(c)
        return c

    def make_user(self) -> tuple[str, str]:
        with db.connect(self.dsn) as conn:
            return domain.create_user(conn)

    def auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def q(self, query: str, params: tuple = ()) -> list[dict]:
        with db.connect(self.dsn) as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def post_goal(self, client: TestClient, token: str, event_id: str, text: str, env: dict, expected: int = 202, extra: dict | None = None) -> dict:
        body = {"event_id": event_id, "text": text}
        if extra:
            body.update(extra)
        with mock.patch.dict(os.environ, env, clear=False):
            for k in ("LEARNING_PROVIDER", "LEARNING_DEEPSEEK_TIER", "LEARNING_KIMI_CACHE_TTL", "KIMI_FLASH_API_ENABLED"):
                if k not in env:
                    os.environ.pop(k, None)
            r = client.post("/v1/goals", json=body, headers=self.auth(token))
        self.assertEqual(r.status_code, expected, r.text[:300])
        return r.json()

    def post_event(self, client: TestClient, token: str, goal_id: str, body: dict, expected: int = 202) -> dict:
        r = client.post(f"/v1/goals/{goal_id}/events", json=body, headers=self.auth(token))
        self.assertEqual(r.status_code, expected, r.text[:300])
        return r.json()

    def snap(self, client: TestClient, token: str, goal_id: str) -> dict:
        r = client.get(f"/v1/goals/{goal_id}", headers=self.auth(token))
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.json()

    def run_info(self, client: TestClient, token: str, goal_id: str, run_id: str) -> dict:
        r = client.get(f"/v1/goals/{goal_id}/runs/{run_id}", headers=self.auth(token))
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.json()

    def run_worker(self, transport, env: dict | None = None, lease_seconds: float = 30.0) -> dict:
        return worker.run_once(
            self.dsn,
            lease_seconds=lease_seconds,
            transport=transport,
            env=FAKE_ENV_ALL if env is None else env,
        )

    def assert_public_clean(self, payload: Any, extra_forbidden_text: tuple[str, ...] = ()) -> None:
        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    self.assertNotIn(str(k).lower(), FORBIDDEN_PUBLIC_KEYS, f"forbidden key leaked: {k}")
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(payload)
        text = json.dumps(payload, ensure_ascii=False)
        for bad in (FAKE_DS_KEY, FAKE_KIMI_KEY, FAKE_KIMI_PRODUCT_KEY, "missing_api_key", "Traceback", "quote_not_in_answer", "LIVE_FAKE_INTERNAL") + extra_forbidden_text:
            self.assertNotIn(bad, text)

    def submit_body(self, event_id: str, rev: int, task: dict, direction: str, text: str, declared_help: str = "none") -> dict:
        return {
            "event_id": event_id,
            "type": "submit",
            "expected_learning_revision": rev,
            "task_id": task["task_id"],
            "task_version": task["task_version"],
            "payload": {"direction": direction, "text": text, "declared_help": declared_help},
        }

    # 1. Live migrations are additive, upgrade-safe and leave 001/002 untouched.
    def test_live_migrations_upgrade_and_idempotency(self):
        second = migrate.run_migrations(self.dsn)
        self.assertEqual(second["applied"], [])
        self.assertEqual(second["skipped"], ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql", "004_superseded_ask_exposures.sql"])
        hist = self.q("SELECT filename, sha256 FROM learning_schema_migrations ORDER BY filename")
        self.assertEqual([h["filename"] for h in hist], ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql", "004_superseded_ask_exposures.sql"])
        self.assertEqual(hist[0]["sha256"], EXPECTED_001_SHA256)
        raw_002_sha = __import__("hashlib").sha256((MIGRATIONS_DIR / "002_ledger.sql").read_bytes()).hexdigest()
        self.assertEqual(hist[1]["sha256"], raw_002_sha)

        legacy_schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(legacy_schema)))
        legacy_dsn = schema_dsn(self._base_dsn, legacy_schema)
        tmpdir = tempfile.mkdtemp(prefix="p2live_migs_")
        try:
            for name in ("001_learning.sql", "002_ledger.sql"):
                shutil.copyfile(MIGRATIONS_DIR / name, Path(tmpdir) / name)
            first = migrate.run_migrations(legacy_dsn, tmpdir)
            self.assertEqual(first["applied"], ["001_learning.sql", "002_ledger.sql"])
            uid, _ = self._user_on(legacy_dsn)
            with mock.patch.dict(os.environ, {"LEARNING_MODE": "replay"}, clear=False):
                with db.connect(legacy_dsn) as conn:
                    g = domain.create_goal(conn, uid, GoalCreateIn(event_id="leg-e1", text="旧库目标"))
            migrated = migrate.run_migrations(legacy_dsn)
            self.assertEqual(migrated["applied"], ["003_live_k1.sql", "004_superseded_ask_exposures.sql"])
            with db.connect(legacy_dsn) as conn:
                snap = domain.get_snapshot(conn, uid, g["goal_id"])
                self.assertEqual(snap["mode"], "replay")
                self.assertIsNotNone(snap["goal"])
            cols = {
                r[0]
                for r in self.admin.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'learning_goals'",
                    (legacy_schema,),
                ).fetchall()
            }
            self.assertIn("mode", cols)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(legacy_schema)))

    def test_migration_004_repairs_stranded_exposures_without_rewriting_attempt_history(self):
        legacy_schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(legacy_schema)))
        legacy_dsn = schema_dsn(self._base_dsn, legacy_schema)
        tmpdir = tempfile.mkdtemp(prefix="p2live_exposure_repair_")
        legacy_client = TestClient(create_app(database_url=legacy_dsn))
        try:
            for name in ("001_learning.sql", "002_ledger.sql", "003_live_k1.sql"):
                shutil.copyfile(MIGRATIONS_DIR / name, Path(tmpdir) / name)
            self.assertEqual(
                migrate.run_migrations(legacy_dsn, tmpdir)["applied"],
                ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql"],
            )
            uid, token = self._user_on(legacy_dsn)
            with legacy_client:
                env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
                transport = FakeTransport()
                g = self.post_goal(legacy_client, token, "legacy-exposure-goal", "历史滞留暴露修复", env)
                gid = g["goal_id"]
                worker.run_once(legacy_dsn, transport=transport, env=FAKE_ENV_DS)
                s1 = self.snap(legacy_client, token, gid)
                task = s1["current_task"]

                def ask_body(event_id: str, revision: int, text: str) -> dict:
                    return {
                        "event_id": event_id,
                        "type": "ask",
                        "expected_learning_revision": revision,
                        "task_id": task["task_id"],
                        "task_version": task["task_version"],
                        "payload": {"text": text},
                    }

                delivered_ask = self.post_event(legacy_client, token, gid, ask_body("legacy-delivered-ask", s1["revision"], "需要讲解"))
                transport.tutor_script.append({"action": "teach", "explanation": "已经交付给用户的讲解。"})
                worker.run_once(legacy_dsn, transport=transport, env=FAKE_ENV_DS)
                s_delivered = self.snap(legacy_client, token, gid)
                stranded_ask = self.post_event(legacy_client, token, gid, ask_body("legacy-stranded-ask", s_delivered["revision"], "尚未交付的换题"))
                s_stranded = self.snap(legacy_client, token, gid)
                self.post_event(
                    legacy_client,
                    token,
                    gid,
                    {"event_id": "legacy-change", "type": "change_goal", "expected_learning_revision": s_stranded["revision"], "payload": {"text": "新事件取代未交付提问"}},
                )
                s_changed = self.snap(legacy_client, token, gid)
                answer = "目标概率上升时交叉熵损失下降，历史答卷原文保持不变。"
                submit = self.submit_body("legacy-submit", s_changed["revision"], task, "down", answer)
                transport.assess_script.append({"result": "met", "quote": "历史答卷原文保持不变"})
                transport.tutor_script.append({"action": "teach", "explanation": "保留当前题的讲解。"})
                self.post_event(legacy_client, token, gid, submit)
                worker.run_once(legacy_dsn, transport=transport, env=FAKE_ENV_DS)

            with db.transaction(legacy_dsn) as conn:
                ids = {
                    r["event_id"]: r["exposure_id"]
                    for r in conn.execute(
                        "SELECT event_id, exposure_id FROM learning_help_exposures WHERE owner_id = %s",
                        (uid,),
                    ).fetchall()
                }
                conn.execute(
                    "UPDATE learning_runs SET status = 'superseded' WHERE run_id IN (%s, %s)",
                    (delivered_ask["run_id"], stranded_ask["run_id"]),
                )
                conn.execute(
                    "UPDATE learning_help_exposures SET delivery_status = 'requested', content_text = NULL, delivered_at = NULL WHERE exposure_id = %s",
                    (ids["legacy-stranded-ask"],),
                )
                conn.execute(
                    "UPDATE learning_attempts SET help_state = 'unknown', help_exposure_ids = %s::jsonb WHERE owner_id = %s AND event_id = %s",
                    (json.dumps([ids["legacy-delivered-ask"], ids["legacy-stranded-ask"]]), uid, "legacy-submit"),
                )
                conn.execute(
                    "UPDATE learning_assessments SET classification = 'review' WHERE owner_id = %s",
                    (uid,),
                )
                conn.execute(
                    "UPDATE learning_assertions SET state = 'review' WHERE owner_id = %s",
                    (uid,),
                )
                before = dict(
                    conn.execute(
                        "SELECT help_state, help_exposure_ids FROM learning_attempts WHERE owner_id = %s AND event_id = %s",
                        (uid, "legacy-submit"),
                    ).fetchone()
                )

            migrated = migrate.run_migrations(legacy_dsn)
            self.assertEqual(migrated["applied"], ["004_superseded_ask_exposures.sql"])
            with db.connect(legacy_dsn) as conn:
                rows = conn.execute(
                    "SELECT event_id, delivery_status, content_text FROM learning_help_exposures WHERE owner_id = %s ORDER BY event_id",
                    (uid,),
                ).fetchall()
                self.assertEqual(
                    [dict(r) for r in rows],
                    [
                        {"event_id": "legacy-delivered-ask", "delivery_status": "delivered", "content_text": "已经交付给用户的讲解。"},
                        {"event_id": "legacy-stranded-ask", "delivery_status": "failed", "content_text": None},
                    ],
                )
                after = dict(
                    conn.execute(
                        "SELECT help_state, help_exposure_ids FROM learning_attempts WHERE owner_id = %s AND event_id = %s",
                        (uid, "legacy-submit"),
                    ).fetchone()
                )
                self.assertEqual(after, before)
                self.assertEqual(conn.execute("SELECT classification FROM learning_assessments WHERE owner_id = %s", (uid,)).fetchone()["classification"], "review")
                self.assertEqual(conn.execute("SELECT state FROM learning_assertions WHERE owner_id = %s", (uid,)).fetchone()["state"], "review")
                snap = domain.get_snapshot(conn, uid, gid)
                self.assertEqual(snap["current_task"]["help_state"], "ask")
                self.assertEqual(snap["current_task"]["helps"], [{"kind": "ask", "status": "delivered", "text": "已经交付给用户的讲解。"}])
                self.assertEqual(snap["latest_attempt"]["help_state"], "unknown")
                self.assertEqual(snap["progress"][0]["state"], "review")
            self.assertEqual(
                migrate.run_migrations(legacy_dsn),
                {"applied": [], "skipped": ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql", "004_superseded_ask_exposures.sql"]},
            )
        finally:
            legacy_client.close()
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(legacy_schema)))

    def _user_on(self, dsn: str) -> tuple[str, str]:
        with db.connect(dsn) as conn:
            return domain.create_user(conn)

    # 2. Mode and provider persisted at goal creation; client cannot pick model; no fallback.
    def test_mode_and_provider_fixed_at_creation_and_client_cannot_override(self):
        client = self.client()
        uid, token = self.make_user()

        for bad_extra in (
            {"provider": "kimi"},
            {"model": "some-model"},
            {"mode": "replay"},
            {"tier": "peak"},
        ):
            self.post_goal(client, token, f"bad-{next(iter(bad_extra))}", "目标", {"LEARNING_MODE": "live"}, expected=422, extra=bad_extra)

        create_env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "kimi", "KIMI_FLASH_API_ENABLED": "1"}
        g = self.post_goal(client, token, "g-live-1", "想弄懂预测错了为什么还能进步", create_env)
        goal_id = g["goal_id"]
        s0 = self.snap(client, token, goal_id)
        self.assertEqual(s0["mode"], "live")

        # Switch ambient startup env completely before worker runs: stored goal must stay kimi live.
        os.environ["LEARNING_MODE"] = "replay"
        os.environ["LEARNING_PROVIDER"] = "deepseek"
        os.environ["LEARNING_DEEPSEEK_TIER"] = "peak"
        transport = FakeTransport()
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        out = self.run_worker(transport, env=FAKE_ENV_ALL)
        self.assertEqual(out["outcomes"].get("committed"), 1, out)
        self.assertEqual(len(transport.requests), 1)
        req0 = transport.requests[0]
        self.assertIn("moonshot", req0.url)
        self.assertEqual(req0.payload["model"], "kimi-k3.2-flash")
        self.assertEqual(req0.headers["Authorization"], f"Bearer {FAKE_KIMI_PRODUCT_KEY}")
        self.assertEqual(req0.payload["prompt_cache_options"]["ttl"], "5m")

        s1 = self.snap(client, token, goal_id)
        self.assertEqual(s1["mode"], "live")
        self.assertEqual(s1["current_task"]["mode"], "live")
        self.assertEqual(s1["current_task"]["kind"], "assessment")
        self.assert_public_clean(s1)

        rinfo = self.run_info(client, token, goal_id, g["run_id"])
        self.assertEqual(rinfo["mode"], "live")
        self.assertEqual(rinfo["status"], "committed")

        # Event payload cannot choose provider/mode either.
        t = s1["current_task"]
        bad_ev = self.submit_body("bad-ev-provider", s1["revision"], t, "down", "概率上升损失下降")
        bad_ev["payload"]["provider"] = "deepseek"
        self.post_event(client, token, goal_id, bad_ev, expected=422)
        self.post_event(
            client,
            token,
            goal_id,
            {**bad_ev, "event_id": "bad-ev-top", "payload": {"direction": "down", "text": "理由"}, "provider": "deepseek"},
            expected=422,
        )

        # Stored goal keeps kimi even when events accepted under deepseek/replay env.
        t = s1["current_task"]
        ev = self.submit_body("ev-ask-live", s1["revision"], t, "down", "占位", declared_help="none")
        ask_ev = {
            "event_id": "ev-ask-live",
            "type": "ask",
            "expected_learning_revision": s1["revision"],
            "task_id": t["task_id"],
            "task_version": t["task_version"],
            "payload": {"text": "为什么目标概率变了损失就变？"},
        }
        self.post_event(client, token, goal_id, ask_ev)
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        self.run_worker(transport, env=FAKE_ENV_ALL)
        rows = self.q("SELECT DISTINCT provider, price_tier FROM llm_attempts")
        self.assertTrue(rows)
        self.assertEqual(rows, [{"provider": "kimi", "price_tier": "5m"}])

        # Replay goal stays replay and never calls model even under live worker env.
        uid2, token2 = self.make_user()
        rg = self.post_goal(client, token2, "g-replay-1", "回放目标", {"LEARNING_MODE": "replay"})
        before_reqs = len(transport.requests)
        with mock.patch.dict(os.environ, {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek"}, clear=False):
            out2 = self.run_worker(transport, env=FAKE_ENV_ALL)
        self.assertIn("committed", out2["outcomes"])
        self.assertEqual(len(transport.requests), before_reqs, "replay goal must never invoke model")
        rs = self.snap(client, token2, rg["goal_id"])
        self.assertEqual(rs["mode"], "replay")
        self.assertTrue(all(p["state"] not in ("independent", "assisted") for p in rs["progress"]))
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s", (uid2,))[0]["n"], 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_live_configs WHERE goal_id = %s", (rg["goal_id"],))[0]["n"], 0)

    # 3. Tutor chooses short teach vs assess on goal; teach separated from new independent question.
    def test_tutor_teach_then_assess_and_pre_answer_no_solution_text(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"}
        transport = FakeTransport()
        teach_text = "先记住一点：目标词分到的概率越高，负对数交叉熵损失越小；这和它有没有排第一是两回事。"
        transport.tutor_script.append({"action": "teach", "explanation": teach_text})

        g = self.post_goal(client, token, "g-teach-1", "我想弄明白大模型预测错了为什么还能进步", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        self.assertEqual(s1["mode"], "live")
        self.assertEqual(s1["message"], teach_text)
        self.assertIsNotNone(s1["current_task"])
        self.assertEqual(s1["current_task"]["kind"], "teach", "teach must not bundle a new independent question")
        self.assertEqual(s1["progress"], [])

        # Cannot submit an assessment answer onto a teach activity.
        ct = s1["current_task"]
        self.post_event(client, token, gid, self.submit_body("sub-on-teach", s1["revision"], ct, "down", "概率升损失降"), expected=409)

        # User asks for a question -> tutor chooses assess -> server supplies catalog variant, no AI explanation attached.
        s_before_ask = self.snap(client, token, gid)
        ask_body = {
            "event_id": "ask-try-q",
            "type": "ask",
            "expected_learning_revision": s_before_ask["revision"],
            "task_id": ct["task_id"],
            "task_version": ct["task_version"],
            "payload": {"text": "我大概懂了，直接给我一道新题测一下"},
        }
        self.post_event(client, token, gid, ask_body)
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.run_worker(transport, env=FAKE_ENV_DS)
        s2 = self.snap(client, token, gid)
        self.assertEqual(s2["current_task"]["kind"], "assessment")
        self.assertEqual(s2["current_task"]["purpose"], "followup")
        cat_prompts = {item["prompt"] for item in k1.CATALOG}
        self.assertIn(s2["current_task"]["prompt"], cat_prompts)
        self.assertNotIn(teach_text, json.dumps(s2, ensure_ascii=False), "old explanation must not accompany new question")
        self.assert_public_clean(s2)

    # 4. Program guard blocks AI solution text before answering even if model layer misbehaves.
    def test_program_blocks_unsolicited_teach_with_open_assessment(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-open-1", "想学会 K1 判断", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        self.assertEqual(s1["current_task"]["kind"], "assessment")

        # Inject a misbehaving tutor model layer that returns teach text despite can_teach=False.
        secret_solution = "LIVE_FAKE_INTERNAL 这题损失选 down，因为 -ln(0.4)<-ln(0.2)"
        can_teach_seen = []

        class StubModels:
            def __init__(self, *a, **kw):
                pass

            def tutor(self, **kw):
                can_teach_seen.append(kw["can_teach"])
                return {"action": "teach", "explanation": secret_solution}

            def assess(self, **kw):
                return {"result": "met", "quote": kw["answer"][:8]}

        s_rev = s1["revision"]
        self.post_event(
            client,
            token,
            self.q("SELECT goal_id FROM learning_goals")[0]["goal_id"],
            {
                "event_id": "cg-block-teach",
                "type": "change_goal",
                "expected_learning_revision": s_rev,
                "payload": {"text": "换个角度继续"},
            },
        )
        # Worker with models_factory returning teach bypassing LiveModels: can_teach False + commit guard must block.
        with mock.patch("learning.live_runtime.build_models", lambda gateway, provider, **kw: StubModels()):
            self.run_worker(transport, env=FAKE_ENV_DS)
        self.assertEqual(can_teach_seen, [False], "change_goal with open unanswered assessment must pass can_teach=False")
        s_after = self.snap(client, token, gid)
        self.assertNotIn(secret_solution, json.dumps(s_after, ensure_ascii=False))
        self.assertEqual(s_after["current_task"]["task_id"], s1["current_task"]["task_id"])
        self.assertIsNotNone(s_after["retryable_run"])
        self.assertTrue(s_after["retryable_run"]["retryable"])
        self.assertEqual(s_after["message"], "本轮处理失败，进度已保存，可以重试。")

        # Also verify LiveModels itself rejects model-returned teach when can_teach=False via real transport.
        transport.tutor_script.append({"action": "teach", "explanation": "另一段AI解题文本公式"})
        self.post_event(
            client,
            token,
            gid,
            {"event_id": "cg-block-teach-2", "type": "change_goal", "expected_learning_revision": s_after["revision"], "payload": {"text": "再换"}},
        )
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_after2 = self.snap(client, token, gid)
        self.assertNotIn("另一段AI解题文本公式", json.dumps(s_after2, ensure_ascii=False))
        self.assertIsNotNone(s_after2["retryable_run"])

    # 5. Verified closed loop: independent + original-text quote + next step + strict public whitelist.
    def test_closed_loop_independent_quote_and_public_whitelist(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        g = self.post_goal(client, token, "g-loop-1", "能解释目标词概率变化对损失的影响", env)
        gid = g["goal_id"]
        transport = FakeTransport()
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        self.assertEqual(t1["kind"], "assessment")
        self.assertIn(t1["purpose"], ("initial",))

        answer = "目标概率从20%升到40%，p变大所以交叉熵损失变小，不是看有没有排第一。"
        quote = "p变大所以交叉熵损失变小"
        transport.assess_script.append({"result": "met", "quote": quote})
        transport.tutor_script.append({"action": "assess", "explanation": None})
        accepted = self.post_event(client, token, gid, self.submit_body("sub-loop-1", s1["revision"], t1, "down", answer))
        s_pending = self.snap(client, token, gid)
        self.assertEqual(s_pending["message"], "回答已保存，正在核对。")
        self.assertTrue(s_pending["pending_runs"])

        self.run_worker(transport, env=FAKE_ENV_DS)
        s2 = self.snap(client, token, gid)
        self.assertEqual(s2["mode"], "live")
        self.assertEqual(len(s2["progress"]), 1)
        prog = s2["progress"][0]
        self.assertEqual(prog["state"], "independent")
        self.assertEqual(prog["quote"], quote)
        self.assertIn(quote, s2["latest_attempt"]["text"])
        aid = self.q("SELECT attempt_id FROM learning_attempts WHERE owner_id=%s", (uid,))[0]["attempt_id"]
        self.assertIn(aid, prog["basis"])
        self.assertEqual(set(s2["latest_attempt"]), LATEST_ATTEMPT_FIELDS)
        self.assertIsNotNone(s2["current_task"])
        self.assertEqual(s2["current_task"]["kind"], "assessment")
        self.assertNotEqual(s2["current_task"]["prompt"], t1["prompt"], "next independent step uses a fresh variant")
        self.assertTrue(s2["message"])

        r = self.run_info(client, token, gid, accepted["run_id"])
        self.assertEqual(r["status"], "committed")
        self.assertEqual(r["mode"], "live")
        self.assertFalse(r["retryable"])
        self.assertIsInstance(r["committed_revision"], int)
        self.assert_public_clean(s2)
        self.assert_public_clean(r)

        # Cross-check private_spec expected_direction never appears in HTTP responses.
        raw_goal = client.get(f"/v1/goals/{gid}", headers=self.auth(token)).text
        self.assertNotIn("expected_direction", raw_goal)
        self.assertNotIn("private_spec", raw_goal)

    # 6. Same answer with hint vs without hint; ask-for-solution counts as help exposure (L02).
    def test_same_answer_help_vs_no_help_and_ask_solution(self):
        client = self.client()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        answer = "目标词概率上升了，交叉熵损失会下降，因为损失是目标概率的负对数。"

        # User A: no help -> independent on first unseen variant.
        _, tok_a = self.make_user()
        ga = self.post_goal(client, tok_a, "ha-1", "K1 目标A", env)
        self.run_worker(transport, env=FAKE_ENV_DS)
        sa = self.snap(client, tok_a, ga["goal_id"])
        ta = sa["current_task"]
        transport.assess_default = lambda u, r: {"result": "met", "quote": "交叉熵损失会下降"}
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        self.post_event(client, tok_a, ga["goal_id"], self.submit_body("sa-1", sa["revision"], ta, "down", answer))
        self.run_worker(transport, env=FAKE_ENV_DS)
        sa_after = self.snap(client, tok_a, ga["goal_id"])
        self.assertEqual(sa_after["progress"][0]["state"], "independent")
        self.assertEqual(sa_after["progress"][0]["quote"], "交叉熵损失会下降")
        self.assertIn("交叉熵损失会下降", sa_after["latest_attempt"]["text"])

        # User B: requests hint first (help itself uses no model call) -> same answer & reason -> assisted, new question.
        _, tok_b = self.make_user()
        gb = self.post_goal(client, tok_b, "hb-1", "K1 目标B", env)
        self.run_worker(transport, env=FAKE_ENV_DS)
        sb = self.snap(client, tok_b, gb["goal_id"])
        tb = sb["current_task"]
        self.assertEqual(tb["prompt"], ta["prompt"], "fresh users start on same catalog variant")
        reqs_before_help = len(transport.requests)
        self.post_event(
            client,
            tok_b,
            gb["goal_id"],
            {
                "event_id": "hb-help",
                "type": "help",
                "expected_learning_revision": sb["revision"],
                "task_id": tb["task_id"],
                "task_version": tb["task_version"],
                "payload": {"kind": "hint"},
            },
        )
        self.run_worker(transport, env=FAKE_ENV_DS)
        self.assertEqual(len(transport.requests), reqs_before_help, "catalog help delivery makes no model call")
        sb_helped = self.snap(client, tok_b, gb["goal_id"])
        self.assertEqual(sb_helped["current_task"]["task_id"], tb["task_id"], "help keeps current question open")
        self.assertEqual(sb_helped["current_task"]["help_state"], "hint")

        self.post_event(client, tok_b, gb["goal_id"], self.submit_body("sb-1", sb_helped["revision"], tb, "down", answer))
        self.run_worker(transport, env=FAKE_ENV_DS)
        sb_after = self.snap(client, tok_b, gb["goal_id"])
        self.assertEqual(sb_after["latest_attempt"]["help_state"], "hint")
        self.assertEqual(sb_after["progress"][0]["state"], "assisted")
        self.assertEqual(sb_after["progress"][0]["quote"], "交叉熵损失会下降")
        self.assertIsNotNone(sb_after["current_task"])
        self.assertEqual(sb_after["current_task"]["kind"], "assessment")
        self.assertNotEqual(sb_after["current_task"]["prompt"], tb["prompt"], "assisted result must get a new question")
        self.assertEqual(sb_after["current_task"]["purpose"], "recheck")
        self.assert_public_clean(sb_after)

        # User C: ask for solution on open question -> delivered AI explanation -> later correct submit is assisted.
        _, tok_c = self.make_user()
        gc = self.post_goal(client, tok_c, "hc-1", "K1 目标C", env)
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.run_worker(transport, env=FAKE_ENV_DS)
        sc = self.snap(client, tok_c, gc["goal_id"])
        tc = sc["current_task"]
        transport.tutor_script.append({"action": "teach", "explanation": "损失看的是目标词概率而非排名，目标概率升则交叉熵损失降。"})
        self.post_event(
            client,
            tok_c,
            gc["goal_id"],
            {
                "event_id": "hc-ask",
                "type": "ask",
                "expected_learning_revision": sc["revision"],
                "task_id": tc["task_id"],
                "task_version": tc["task_version"],
                "payload": {"text": "这题到底怎么看？是不是看排名？"},
            },
        )
        self.run_worker(transport, env=FAKE_ENV_DS)
        sc_asked = self.snap(client, tok_c, gc["goal_id"])
        self.assertEqual(sc_asked["current_task"]["task_id"], tc["task_id"], "teach explanation stays separate from any new question")
        self.assertIn("目标词概率", sc_asked["message"])
        self.post_event(client, tok_c, gc["goal_id"], self.submit_body("sc-1", sc_asked["revision"], tc, "down", answer))
        self.run_worker(transport, env=FAKE_ENV_DS)
        sc_after = self.snap(client, tok_c, gc["goal_id"])
        self.assertEqual(sc_after["progress"][0]["state"], "assisted")

    # 7. Program combination of reason, direction, help, guess, novelty.
    def test_classifications_partial_unclear_guessed_repeat(self):
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"}
        cases = [
            ("unmet_reason", "down", "none", {"result": "unmet", "quote": None}, "partial", {"action": "assess", "explanation": None}),
            ("wrong_direction_met_reason", "up", "none", {"result": "met", "quote": "交叉熵损失下降"}, "partial", {"action": "assess", "explanation": None}),
            ("unclear_reason", "down", "none", {"result": "unclear", "quote": None}, "pending", {"action": "assess", "explanation": None}),
            ("guessed", "down", "guessed", {"result": "met", "quote": "交叉熵损失下降"}, "review", {"action": "assess", "explanation": None}),
            ("repeat_same_task", "down", "none", {"result": "unmet", "quote": None}, "partial", {"action": "teach", "explanation": "再比较一次目标概率前后大小。"}),
        ]
        for name, direction, declared, assess_out, expected_state, tutor_out in cases:
            with self.subTest(case=name):
                transport = FakeTransport()
                client = self.client()
                _, token = self.make_user()
                g = self.post_goal(client, token, f"g-{name}", f"分类测试 {name}", env)
                gid = g["goal_id"]
                transport.tutor_script.append({"action": "assess", "explanation": None})
                self.run_worker(transport, env=FAKE_ENV_DS)
                s1 = self.snap(client, token, gid)
                t1 = s1["current_task"]
                answer = "这里给出交叉熵损失下降的理由说明，含概率与损失关系措辞。"
                transport.assess_script.append(assess_out)
                transport.tutor_script.append(tutor_out)
                self.post_event(client, token, gid, self.submit_body(f"sub-{name}-1", s1["revision"], t1, direction, answer, declared))
                self.run_worker(transport, env=FAKE_ENV_DS)
                s2 = self.snap(client, token, gid)
                self.assertEqual(s2["progress"][0]["state"], expected_state, s2["progress"])
                self.assert_public_clean(s2)

                if name == "unclear_reason":
                    self.assertEqual(s2["progress"][0]["state"], "pending")
                    self.assertIsNone(s2["progress"][0]["quote"])
                    sub_runs = self.q("SELECT status FROM learning_runs WHERE goal_id = %s AND kind = 'submit'", (gid,))
                    self.assertEqual(len(sub_runs), 1)
                    self.assertEqual(sub_runs[0]["status"], "committed")
                if name == "wrong_direction_met_reason":
                    self.assertNotIn("expected_direction", json.dumps(s2))

                if name == "repeat_same_task":
                    self.assertEqual(s2["current_task"]["task_id"], t1["task_id"])
                    self.assertEqual(s2["message"], "再比较一次目标概率前后大小。")
                    answer2 = "概率上升时损失下降，交叉熵损失下降的理由这次完整写出。"
                    transport.assess_script.append({"result": "met", "quote": "交叉熵损失下降"})
                    transport.tutor_script.append({"action": "assess", "explanation": None})
                    self.post_event(client, token, gid, self.submit_body(f"sub-{name}-2", s2["revision"], s2["current_task"], "down", answer2, "none"))
                    self.run_worker(transport, env=FAKE_ENV_DS)
                    s3 = self.snap(client, token, gid)
                    self.assertEqual(s3["progress"][0]["state"], "review", "repeated submission on same task must be review, never independent")

    # 8. Recheck prefers unseen direction change and never leaks; holds review when no new variant.
    def test_recheck_direction_change_and_exhaustion_hold(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        transport.assess_default = lambda u, r: {"result": "met", "quote": default_quote(u["answer"])}

        g = self.post_goal(client, token, "g-recheck", "复核测试", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        spec1 = self.q("SELECT private_spec FROM learning_tasks WHERE task_id = %s", (t1["task_id"],))[0]["private_spec"]
        dir1 = spec1["expected_direction"]

        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "help-recheck",
                "type": "help",
                "expected_learning_revision": s1["revision"],
                "task_id": t1["task_id"],
                "task_version": t1["task_version"],
                "payload": {"kind": "hint"},
            },
        )
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_help = self.snap(client, token, gid)
        self.post_event(client, token, gid, self.submit_body("sub-recheck-1", s_help["revision"], t1, dir1, "目标概率上升时损失下降，交叉熵损失变化。"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        s2 = self.snap(client, token, gid)
        self.assertEqual(s2["progress"][0]["state"], "assisted")
        t2 = s2["current_task"]
        self.assertNotEqual(t2["task_id"], t1["task_id"])
        self.assertNotEqual(t2["prompt"], t1["prompt"])
        spec2 = self.q("SELECT private_spec FROM learning_tasks WHERE task_id = %s", (t2["task_id"],))[0]["private_spec"]
        self.assertEqual(spec2["expected_direction"] != dir1, True, "recheck prefers changed direction")
        self.assertEqual(s2["current_task"]["purpose"], "recheck")
        self.assert_public_clean(s2)

        # Exhaust all catalog fingerprints for this user so no unseen substantive variant remains.
        with db.connect(self.dsn) as conn, conn.transaction():
            for entry in k1.CATALOG:
                domain._create_task_from_entry(conn, uid, gid, entry, "followup", source="live")
        s3 = self.snap(client, token, gid)
        t3 = s3["current_task"]
        tasks_before = self.q("SELECT COUNT(*) AS n FROM learning_tasks WHERE owner_id = %s AND goal_id = %s", (uid, gid))[0]["n"]
        # Submit guessed (review) on current task; tutor wants assess but no unseen variant exists.
        cur_t3 = self.q("SELECT task_id, version FROM learning_tasks WHERE task_id = %s", (t3["task_id"],))[0]
        t3_for_submit = {**t3, "task_version": cur_t3["version"]}
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.post_event(client, token, gid, self.submit_body("sub-exhaust", s3["revision"], t3_for_submit, "down", "猜一个方向", declared_help="guessed"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        s4 = self.snap(client, token, gid)
        tasks_after = self.q("SELECT COUNT(*) AS n FROM learning_tasks WHERE owner_id = %s AND goal_id = %s", (uid, gid))[0]["n"]
        self.assertIsNone(s4["current_task"], "no unseen variant must not recycle an old question")
        self.assertEqual(tasks_after, tasks_before)
        self.assertTrue(s4["progress"])
        self.assertEqual(s4["progress"][0]["state"], "review")
        self.assertIn("待复核", s4["message"])
        cfg = self.q("SELECT hold_reason FROM learning_live_configs WHERE goal_id = %s", (gid,))[0]
        self.assertEqual(cfg["hold_reason"], "no_unseen_variant")

        # Submitting against old task_id is rejected because current_task is held None.
        self.post_event(client, token, gid, self.submit_body("sub-old-again", s4["revision"], t3_for_submit, "down", "再刷一次旧题"), expected=409)

    # 9. Correct immediately withdraws inference; in-flight late result cannot overwrite; restart safe.
    def test_correct_immediate_withdraw_and_late_result_cannot_overwrite(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        g = self.post_goal(client, token, "g-corr", "更正恢复测试", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]

        # First pass independent, then correct it -> immediate withdrawal even before worker runs.
        transport.assess_script.append({"result": "met", "quote": "概率上升损失下降"})
        self.post_event(client, token, gid, self.submit_body("sub-corr-1", s1["revision"], t1, "down", "概率上升损失下降，交叉熵反向。"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_indep = self.snap(client, token, gid)
        self.assertEqual(s_indep["progress"][0]["state"], "independent")
        first_aid = s_indep["latest_attempt"]["attempt_id"]

        c1 = self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "correct-1",
                "type": "correct",
                "expected_learning_revision": s_indep["revision"],
                "payload": {"attempt_id": first_aid, "reason": "external_help"},
            },
        )
        s_c1 = self.snap(client, token, gid)
        self.assertEqual(s_c1["progress"][0]["state"], "review")
        self.assertEqual(s_c1["progress"][0]["basis"], [])
        self.assertTrue(s_c1["latest_attempt"]["corrected"])
        self.assertIsNotNone(s_c1["current_task"])
        self.assertEqual(s_c1["current_task"]["purpose"], "recheck")
        self.assertIsNotNone(s_c1["resume_task_id"])

        # Commit the first correct run, then start a fresh submit on the new recheck task.
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_base = self.snap(client, token, gid)
        self.assertEqual(s_base["progress"][0]["state"], "review")
        t_cur = s_base["current_task"]
        self.assertEqual(t_cur["kind"], "assessment")

        self.post_event(client, token, gid, self.submit_body("sub-corr-2", s_base["revision"], t_cur, "down", "第二次作答：概率上升损失下降的理由。"))
        s_sub = self.snap(client, token, gid)
        second_aid = s_sub["latest_attempt"]["attempt_id"]
        sub_run_id = self.q("SELECT run_id FROM learning_runs WHERE owner_id = %s AND attempt_id = %s", (uid, second_aid))[0]["run_id"]
        with db.transaction(self.dsn) as conn:
            claimed = domain.claim_runs(conn, "w-late", 60.0, 1)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["run_id"], sub_run_id)

        started = threading.Event()
        release = threading.Event()

        def slow_assess(u, r):
            started.set()
            release.wait(8.0)
            return {"result": "met", "quote": "概率上升损失下降"}

        late_transport = FakeTransport()
        late_transport.assess_script.append(slow_assess)
        outcomes: list[str] = []

        def run_late():
            settings = worker.settings_from_env(60.0)
            outcomes.append(
                worker.process_claimed_run(
                    self.dsn, sub_run_id, claimed[0]["lease_token"], "w-late", settings, transport=late_transport, env=FAKE_ENV_DS
                )
            )

        th = threading.Thread(target=run_late)
        th.start()
        self.assertTrue(started.wait(5.0), "late assess call should have started")

        s_pre_corr = self.snap(client, token, gid)
        corr = self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "correct-2",
                "type": "correct",
                "expected_learning_revision": s_pre_corr["revision"],
                "payload": {"attempt_id": second_aid, "reason": "guessed"},
            },
        )
        s_corr = self.snap(client, token, gid)
        self.assertEqual(s_corr["revision"], corr["revision"])
        self.assertIsNotNone(s_corr["current_task"])
        self.assertEqual(s_corr["current_task"]["purpose"], "recheck")
        self.assertNotEqual(s_corr["current_task"]["prompt"], t_cur["prompt"])
        self.assertTrue(s_corr["latest_attempt"]["corrected"])
        self.assertEqual(s_corr["progress"][0]["state"], "review")
        self.assertEqual(s_corr["progress"][0]["basis"], [])
        self.assertEqual(self.q("SELECT valid FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (second_aid,)), [])

        release.set()
        th.join(timeout=15.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(outcomes, ["superseded"], outcomes)

        s_after_late = self.snap(client, token, gid)
        self.assertEqual(s_after_late["revision"], s_corr["revision"], "late result must not bump goal revision")
        self.assertEqual(s_after_late["current_task"]["task_id"], s_corr["current_task"]["task_id"])
        self.assertEqual(s_after_late["progress"][0]["state"], "review")
        for row in self.q("SELECT valid FROM learning_assessments WHERE attempt_id = %s", (second_aid,)):
            self.assertFalse(row["valid"])
        late_ledger = self.q("SELECT status, total_cost_nano FROM llm_attempts WHERE logical_id = %s", (f"{gid}:assess:{second_aid}",))
        self.assertEqual(len(late_ledger), 1)
        self.assertEqual(late_ledger[0]["status"], "succeeded")
        self.assertIsNotNone(late_ledger[0]["total_cost_nano"])

        # Restart and drain: correct run commits without any model call; ability stays withdrawn.
        before_reqs = len(transport.requests) + len(late_transport.requests)
        client2 = self.client()
        self.run_worker(transport, env=FAKE_ENV_DS)
        after_reqs = len(transport.requests) + len(late_transport.requests)
        self.assertEqual(after_reqs, before_reqs, "correct commit and restart recovery make zero model calls")
        s_restart = self.snap(client2, token, gid)
        self.assertEqual(s_restart["current_task"]["task_id"], s_corr["current_task"]["task_id"])
        self.assertEqual(s_restart["progress"][0]["state"], "review")
        self.assert_public_clean(s_restart)

    # 10. pause/resume/reads/draft never call model; pause cancels in-flight model result.
    def test_pause_resume_reads_no_calls_and_pause_cancels_inflight(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "kimi", "KIMI_FLASH_API_ENABLED": "1"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-pause", "暂停恢复目标", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_KIMI)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        reqs = len(transport.requests)
        self.assertEqual(reqs, 1)

        # Save draft and read repeatedly -> zero model calls.
        r = client.put(
            f"/v1/goals/{gid}/tasks/{t1['task_id']}/draft",
            json={"event_id": "draft-1", "task_version": t1["task_version"], "draft_revision": 0, "text": "未发送草稿内容"},
            headers=self.auth(token),
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(transport.requests), reqs)

        # Pause -> worker commits without model call.
        p1 = self.post_event(
            client,
            token,
            gid,
            {"event_id": "pause-1", "type": "pause", "expected_learning_revision": s1["revision"], "payload": {"checkpoint_ref": "cp-a"}},
        )
        self.run_worker(transport, env=FAKE_ENV_KIMI)
        sp = self.snap(client, token, gid)
        self.assertEqual(sp["status"], "paused")
        self.assertEqual(sp["current_task"]["task_id"], t1["task_id"])
        self.assertEqual(sp["current_task"]["draft"], "未发送草稿内容")
        self.assertEqual(len(transport.requests), reqs)
        for _ in range(3):
            self.assertEqual(self.snap(client, token, gid)["status"], "paused")
            self.assertEqual(self.run_info(client, token, gid, p1["run_id"])["status"], "committed")
        self.assertEqual(len(transport.requests), reqs)

        # Resume -> worker commits without model call; task/draft preserved.
        self.post_event(
            client,
            token,
            gid,
            {"event_id": "resume-1", "type": "resume", "expected_learning_revision": sp["revision"], "payload": {"checkpoint_ref": "cp-a"}},
        )
        self.run_worker(transport, env=FAKE_ENV_KIMI)
        sr = self.snap(client, token, gid)
        self.assertEqual(sr["status"], "active")
        self.assertEqual(sr["current_task"]["draft"], "未发送草稿内容")
        self.assertEqual(len(transport.requests), reqs)

        # In-flight submit interrupted by pause -> late model response must not overwrite pause or grant ability.
        started = threading.Event()
        release = threading.Event()

        def slow_assess(u, req):
            started.set()
            release.wait(8.0)
            return {"result": "met", "quote": default_quote(u["answer"])}

        tpt2 = FakeTransport()
        tpt2.assess_script.append(slow_assess)
        tpt2.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        self.post_event(client, token, gid, self.submit_body("sub-pause-race", sr["revision"], sr["current_task"], "down", "暂停前提交的答案理由文本。"))
        s_sub = self.snap(client, token, gid)
        aid = s_sub["latest_attempt"]["attempt_id"]
        sub_run_id = self.q("SELECT run_id FROM learning_runs WHERE owner_id = %s AND attempt_id = %s", (uid, aid))[0]["run_id"]
        with db.transaction(self.dsn) as conn:
            claimed = domain.claim_runs(conn, "w-inflight", 60.0, 1)
        self.assertEqual(claimed[0]["run_id"], sub_run_id)

        outcomes: list[str] = []

        def run_inflight():
            settings = worker.settings_from_env(60.0)
            outcomes.append(
                worker.process_claimed_run(
                    self.dsn, sub_run_id, claimed[0]["lease_token"], "w-inflight", settings, transport=tpt2, env=FAKE_ENV_KIMI
                )
            )

        th = threading.Thread(target=run_inflight)
        th.start()
        self.assertTrue(started.wait(5.0))

        s_for_pause = self.snap(client, token, gid)
        self.post_event(
            client,
            token,
            gid,
            {"event_id": "pause-2", "type": "pause", "expected_learning_revision": s_for_pause["revision"], "payload": {}},
        )
        release.set()
        th.join(timeout=15.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(outcomes, ["superseded"], outcomes)

        # Drain pause run (no model calls); restart reads keep paused state and no new assertion.
        reqs_all_before = len(transport.requests) + len(tpt2.requests)
        self.run_worker(transport, env=FAKE_ENV_KIMI)
        self.run_worker(tpt2, env=FAKE_ENV_KIMI)
        self.assertEqual(len(transport.requests) + len(tpt2.requests), reqs_all_before)
        s_paused_end = self.snap(self.client(), token, gid)
        self.assertEqual(s_paused_end["status"], "paused")
        self.assertEqual(s_paused_end["message"], "已暂停。当前任务、草稿与停点已保存。")
        self.assertEqual(s_paused_end["progress"], [])
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid,))[0]["n"], 0)

    # 11. Tutor failure preserves validated assessment; retry reuses assessment and only re-runs tutor.
    def test_tutor_failure_preserves_assessment_and_retry_only_tutor(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-tfail", "导师失败保留评分", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]

        quote = "目标概率上升损失下降"
        transport.assess_script.append({"result": "met", "quote": quote})
        transport.tutor_script.append(TimeoutError("simulated tutor timeout"))

        accepted = self.post_event(client, token, gid, self.submit_body("sub-tf-1", s1["revision"], t1, "down", f"我的理由是{quote}，因为交叉熵反向。"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        sub_run_id = accepted["run_id"]
        rinfo = self.run_info(client, token, gid, sub_run_id)
        self.assertEqual(rinfo["status"], "failed")
        self.assertTrue(rinfo["retryable"])
        self.assert_public_clean(rinfo, extra_forbidden_text=("simulated tutor timeout",))

        # Saved assessment and assertion survive tutor failure and are visible on progress.
        sub_attempt_id = self.q("SELECT attempt_id FROM learning_runs WHERE run_id=%s", (sub_run_id,))[0]["attempt_id"]
        saved_rows = self.q("SELECT classification, valid, mode FROM learning_assessments WHERE attempt_id = %s", (sub_attempt_id,))
        self.assertEqual(len(saved_rows), 1)
        self.assertEqual(saved_rows[0]["classification"], "independent")
        self.assertTrue(saved_rows[0]["valid"])
        self.assertEqual(saved_rows[0]["mode"], "live")
        sf = self.snap(client, token, gid)
        self.assertEqual(sf["progress"][0]["state"], "independent")
        self.assertEqual(sf["progress"][0]["quote"], quote)
        self.assertIsNotNone(sf["retryable_run"])
        self.assertEqual(sf["retryable_run"]["run_id"], sub_run_id)
        self.assertEqual(sf["retryable_run"]["retryable"], True)
        self.assertEqual(sf["message"], "本轮处理失败，进度已保存，可以重试。")
        self.assert_public_clean(sf, extra_forbidden_text=("simulated tutor timeout", "model_timeout"))

        ledger_before = self.q("SELECT * FROM llm_attempts WHERE user_id = %s ORDER BY created_at, attempt_id", (uid,))
        assess_rows_before = [r for r in ledger_before if r["purpose"] == "k1_assessment"]
        self.assertEqual(len(assess_rows_before), 1)
        self.assertEqual(len(transport.requests), 3)  # goal_create tutor + assess + failed tutor

        # Retry event with new event_id: new run, reuses saved assessment, only tutor called.
        ret = self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "retry-tf-1",
                "type": "retry",
                "expected_learning_revision": sf["revision"],
                "payload": {"failed_run_id": sub_run_id},
            },
        )
        # Same retry event twice -> idempotent.
        ret2 = self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "retry-tf-1",
                "type": "retry",
                "expected_learning_revision": sf["revision"],
                "payload": {"failed_run_id": sub_run_id},
            },
        )
        self.assertEqual(ret, ret2)
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.run_worker(transport, env=FAKE_ENV_DS)
        r2 = self.run_info(client, token, gid, ret["run_id"])
        self.assertEqual(r2["status"], "committed", r2)
        self.assertEqual(len(transport.requests), 4, "retry must only make the missing tutor call")
        self.assertIn("chat/completions", transport.requests[-1].url)

        ledger_after = self.q("SELECT * FROM llm_attempts WHERE user_id = %s", (uid,))
        assess_rows_after = [r for r in ledger_after if r["purpose"] == "k1_assessment"]
        self.assertEqual(len(assess_rows_after), 1, "assessment logical call must not be repeated")
        tutor_submit_rows = [
            r for r in ledger_after
            if r["purpose"] == "k1_tutor" and r["logical_id"] != ledger_before[0]["logical_id"]
        ]
        self.assertEqual(len(tutor_submit_rows), 2)
        self.assertEqual(tutor_submit_rows[0]["logical_id"], tutor_submit_rows[1]["logical_id"], "logical_id preserved across retry")
        self.assertNotEqual(tutor_submit_rows[0]["attempt_id"], tutor_submit_rows[1]["attempt_id"], "physical attempt_id must be fresh")
        statuses = sorted(r["status"] for r in tutor_submit_rows)
        self.assertEqual(statuses, ["failed", "succeeded"])

        # Also test fault-injection AFTER assessment persisted (simulated process failure between steps).
        s_next = self.snap(client, token, gid)
        t_next = s_next["current_task"]
        sub2 = self.post_event(client, token, gid, self.submit_body("sub-fa-1", s_next["revision"], t_next, "up", "概率下降时损失上升，目标概率变低。"))
        transport.assess_script.append({"result": "met", "quote": "损失上升"})
        # Direction of current task: check expected direction from DB to pick matching direction if needed for independent.
        with mock.patch.dict(os.environ, {"LEARNING_WORKER_FAIL_AFTER_ASSESS_RUN_IDS": sub2["run_id"]}, clear=False):
            self.run_worker(transport, env=FAKE_ENV_DS)
        r_fa = self.run_info(client, token, gid, sub2["run_id"])
        self.assertEqual(r_fa["status"], "failed")
        self.assertTrue(r_fa["retryable"])
        assess_count_before_retry = self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s AND purpose = 'k1_assessment'", (uid,))[0]["n"]
        sf2 = self.snap(client, token, gid)
        self.assertIsNotNone(sf2["retryable_run"])
        ret3 = self.post_event(
            client,
            token,
            gid,
            {"event_id": "retry-fa-1", "type": "retry", "expected_learning_revision": sf2["revision"], "payload": {"failed_run_id": sub2["run_id"]}},
        )
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.run_worker(transport, env=FAKE_ENV_DS)
        self.assertEqual(self.run_info(client, token, gid, ret3["run_id"])["status"], "committed")
        assess_count_after_retry = self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s AND purpose = 'k1_assessment'", (uid,))[0]["n"]
        self.assertEqual(assess_count_after_retry, assess_count_before_retry, "fail-after-assess retry reuses persisted assessment")

    def test_kimi_saved_assessment_unconfirmed_tutor_stage_blocks_then_recovers_without_reassess(self):
        client = self.client()
        uid, token = self.make_user()
        g = self.post_goal(client, token, "km-guard-g", "Kimi 评估保存后权限未确认", {
            "LEARNING_MODE": "live", "LEARNING_PROVIDER": "kimi", "KIMI_FLASH_API_ENABLED": "1",
        })
        gid = g["goal_id"]
        t = FakeTransport()
        self.run_worker(t, env=FAKE_ENV_KIMI)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        self.assertEqual(t1["kind"], "assessment")

        answer = "目标概率上升时负对数交叉熵损失 L = -ln(p) 下降，二者反向。"
        quote = default_quote(answer)
        t.assess_script.append({"result": "met", "quote": quote})
        t.tutor_script.append(TimeoutError("simulated kimi tutor timeout"))
        sub = self.post_event(client, token, gid, self.submit_body("km-guard-sub", s1["revision"], t1, "down", answer))
        self.run_worker(t, env=FAKE_ENV_KIMI)
        self.assertEqual(self.run_info(client, token, gid, sub["run_id"])["status"], "failed")
        assess_rows_before = self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s AND purpose = 'k1_assessment'", (uid,))[0]["n"]
        self.assertEqual(assess_rows_before, 1)
        reqs_before = len(t.requests)

        unconfirmed_envs = [
            {"MOONSHOT_API_KEY": FAKE_KIMI_KEY},
            {"KIMI_FLASH_API_ENABLED": "1", "MOONSHOT_API_KEY": FAKE_KIMI_KEY},
        ]
        prev_failed = sub["run_id"]
        for i, bad_env in enumerate(unconfirmed_envs):
            sf = self.snap(client, token, gid)
            ret = self.post_event(client, token, gid, {
                "event_id": f"km-guard-retry-{i}", "type": "retry", "expected_learning_revision": sf["revision"],
                "payload": {"failed_run_id": prev_failed},
            })
            out = self.run_worker(t, env=bad_env)
            self.assertEqual(out["outcomes"].get("failed"), 1)
            self.assertEqual(len(t.requests), reqs_before, "unconfirmed retry must send zero HTTP (no tutor, no re-assess)")
            r_row = self.q("SELECT status, error_code, retryable FROM learning_runs WHERE run_id = %s", (ret["run_id"],))[0]
            self.assertEqual(r_row, {"status": "failed", "error_code": "kimi_flash_unavailable", "retryable": True})
            prev_failed = ret["run_id"]

        sf2 = self.snap(client, token, gid)
        ret_ok = self.post_event(client, token, gid, {
            "event_id": "km-guard-retry-ok", "type": "retry", "expected_learning_revision": sf2["revision"],
            "payload": {"failed_run_id": prev_failed},
        })
        self.run_worker(t, env=FAKE_ENV_KIMI)
        self.assertEqual(self.run_info(client, token, gid, ret_ok["run_id"])["status"], "committed")
        self.assertEqual(len(t.requests), reqs_before + 1, "confirmed recovery sends only the pending tutor call")
        last_req = t.requests[-1]
        last_user = json.loads(last_req.payload["messages"][1]["content"])
        self.assertIn("event_kind", last_user)
        self.assertNotIn("answer", last_user)
        self.assertEqual(last_req.payload["model"], "kimi-k3.2-flash")
        assess_rows_after = self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s AND purpose = 'k1_assessment'", (uid,))[0]["n"]
        self.assertEqual(assess_rows_after, assess_rows_before, "recovery must reuse saved assessment without re-assess")
        self.assert_public_clean(self.snap(client, token, gid))

    # 12. Missing quote, fabricated quote, blank output, timeout -> retryable failure, not learning errors.
    def test_missing_quote_blank_timeout_retryable_not_learning_error(self):
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        answer = "因为目标概率上升了，负对数交叉熵损失变小，这是我自己的完整理由。"
        cases = [
            ("missing_quote", {"result": "met", "quote": None}, False),
            ("fabricated_quote", {"result": "met", "quote": "原答里根本没有的虚构片段文字"}, False),
            ("blank_output", "   ", False),
            ("timeout", TimeoutError("simulated transport timeout"), True),
        ]
        for name, bad_item, cost_unknown in cases:
            with self.subTest(case=name):
                client = self.client()
                uid, token = self.make_user()
                transport = FakeTransport()
                g = self.post_goal(client, token, f"g-bad-{name}", f"异常测试 {name}", env)
                gid = g["goal_id"]
                transport.tutor_script.append({"action": "assess", "explanation": None})
                self.run_worker(transport, env=FAKE_ENV_DS)
                s1 = self.snap(client, token, gid)
                t1 = s1["current_task"]
                transport.assess_script.append(bad_item)
                sub = self.post_event(client, token, gid, self.submit_body(f"sub-bad-{name}", s1["revision"], t1, "down", answer))
                self.run_worker(transport, env=FAKE_ENV_DS)

                rinfo = self.run_info(client, token, gid, sub["run_id"])
                self.assertEqual(rinfo["status"], "failed", rinfo)
                self.assertTrue(rinfo["retryable"])
                self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_assessments WHERE attempt_id IN (SELECT attempt_id FROM learning_attempts WHERE goal_id = %s AND text = %s)", (gid, answer))[0]["n"], 0, "model fault must not write assessment")
                self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_assertions WHERE goal_id = %s", (gid,))[0]["n"], 0, "model fault must not write learning assertion")

                sf = self.snap(client, token, gid)
                self.assertIsNotNone(sf["retryable_run"])
                self.assertTrue(sf["retryable_run"]["retryable"])
                self.assertEqual(sf["message"], "本轮处理失败，进度已保存，可以重试。")
                self.assertTrue(all(p["state"] != "partial" for p in sf["progress"]), "exception is not a learning partial error")
                self.assert_public_clean(sf)
                self.assert_public_clean(rinfo)

                rows = self.q("SELECT status, error_code, total_cost_nano, logical_id FROM llm_attempts WHERE purpose = 'k1_assessment' AND user_id = %s", (uid,))
                self.assertEqual(len(rows), 1)
                if cost_unknown:
                    self.assertEqual(rows[0]["status"], "failed")
                    self.assertIsNone(rows[0]["total_cost_nano"])
                else:
                    self.assertEqual(rows[0]["status"], "succeeded")
                    self.assertIsNotNone(rows[0]["total_cost_nano"], "returned usage must stay billed even when output rejected")
                orig_logical = rows[0]["logical_id"]

                # Explicit retry succeeds with new physical attempt_id and same logical_id.
                ret = self.post_event(
                    client,
                    token,
                    gid,
                    {"event_id": f"retry-{name}", "type": "retry", "expected_learning_revision": sf["revision"], "payload": {"failed_run_id": sub["run_id"]}},
                )
                transport.assess_script.append({"result": "met", "quote": "负对数交叉熵损失变小"})
                transport.tutor_script.append({"action": "assess", "explanation": None})
                self.run_worker(transport, env=FAKE_ENV_DS)
                self.assertEqual(self.run_info(client, token, gid, ret["run_id"])["status"], "committed")
                rows_after = self.q("SELECT status, logical_id, attempt_id FROM llm_attempts WHERE purpose = 'k1_assessment' AND user_id = %s ORDER BY created_at, attempt_id", (uid,))
                self.assertEqual(len(rows_after), 2, "original failed physical attempt retained in ledger")
                self.assertEqual({r["logical_id"] for r in rows_after}, {orig_logical})
                self.assertEqual(len({r["attempt_id"] for r in rows_after}), 2)
                s_ok = self.snap(client, token, gid)
                self.assertEqual(s_ok["progress"][0]["state"], "independent")
                self.assertIsNone(s_ok["retryable_run"])

    # 13. Missing API key or bad config -> generic retryable failure with zero model calls.
    def test_missing_key_and_bad_config_retryable_zero_extra_calls(self):
        client = self.client()
        # 1) Kimi default TTL 5m: goal created with non-secret switch only; worker without switch or with
        # legacy key fails retryable with distinguishable code and zero calls; explicit env enables retry.
        uid, token = self.make_user()
        g = self.post_goal(client, token, "g-nokey", "无key测试", {
            "LEARNING_MODE": "live", "LEARNING_PROVIDER": "kimi", "KIMI_FLASH_API_ENABLED": "1",
        })
        gid = g["goal_id"]
        cfg = self.q("SELECT provider, kimi_cache_ttl FROM learning_live_configs WHERE goal_id = %s", (gid,))[0]
        self.assertEqual(cfg, {"provider": "kimi", "kimi_cache_ttl": "5m"})
        tpt = FakeTransport()
        out = self.run_worker(tpt, env={})
        self.assertIn("failed", out["outcomes"])
        self.assertEqual(len(tpt.requests), 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts")[0]["n"], 0)
        run_err = self.q("SELECT error_code, status, retryable FROM learning_runs WHERE run_id = %s", (g["run_id"],))[0]
        self.assertEqual(run_err, {"error_code": "kimi_flash_unavailable", "status": "failed", "retryable": True})
        s_fail = self.snap(client, token, gid)
        self.assertIsNotNone(s_fail["retryable_run"])
        self.assertTrue(s_fail["retryable_run"]["retryable"])
        self.assertEqual(s_fail["message"], "本轮处理失败，进度已保存，可以重试。")
        self.assertNotIn("MOONSHOT", json.dumps(s_fail))
        self.assertNotIn("API_KEY", json.dumps(s_fail))
        self.assert_public_clean(s_fail)

        # Legacy MOONSHOT_API_KEY alone never enables or unlocks Kimi worker.
        ret_legacy = self.post_event(
            client, token, gid,
            {"event_id": "retry-legacy-only", "type": "retry", "expected_learning_revision": s_fail["revision"], "payload": {"failed_run_id": s_fail["retryable_run"]["run_id"]}},
        )
        self.run_worker(tpt, env={"MOONSHOT_API_KEY": FAKE_KIMI_KEY})
        self.assertEqual(len(tpt.requests), 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts")[0]["n"], 0)
        legacy_fail_run = self.q("SELECT error_code FROM learning_runs WHERE run_id = %s", (ret_legacy["run_id"],))[0]
        self.assertEqual(legacy_fail_run["error_code"], "kimi_flash_unavailable")

        s_fail2 = self.snap(client, token, gid)
        self.post_event(
            client, token, gid,
            {"event_id": "retry-nokey", "type": "retry", "expected_learning_revision": s_fail2["revision"], "payload": {"failed_run_id": s_fail2["retryable_run"]["run_id"]}},
        )
        self.run_worker(tpt, env=FAKE_ENV_KIMI)
        s_ok = self.snap(client, token, gid)
        self.assertEqual(s_ok["mode"], "live")
        self.assertIsNotNone(s_ok["current_task"])
        self.assertIsNone(s_ok["retryable_run"])
        rows = self.q("SELECT provider, price_tier, request_model, total_cost_nano FROM llm_attempts")
        self.assertTrue(rows)
        self.assertTrue(all(r == {"provider": "kimi", "price_tier": "5m", "request_model": "kimi-k3.2-flash", "total_cost_nano": None} for r in rows))
        self.assertEqual(tpt.requests[0].payload["prompt_cache_options"]["ttl"], "5m")
        self.assertEqual(tpt.requests[0].payload["model"], "kimi-k3.2-flash")
        self.assertEqual(tpt.requests[0].headers["Authorization"], f"Bearer {FAKE_KIMI_PRODUCT_KEY}")

        # 2) Bad provider/tier/ttl configs rejected with generic 503 at creation: zero runs, zero model/ledger calls.
        bad_configs = [
            ("bad_provider", {"LEARNING_PROVIDER": "other"}),
            ("missing_ds_tier", {"LEARNING_PROVIDER": "deepseek"}),
            ("bad_ds_tier", {"LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "midnight"}),
            ("bad_kimi_ttl", {"LEARNING_PROVIDER": "kimi", "LEARNING_KIMI_CACHE_TTL": "2h"}),
        ]
        for name, partial_env in bad_configs:
            with self.subTest(case=name):
                uid_bad, tk = self.make_user()
                cfg_env = {"LEARNING_MODE": "live", **partial_env}
                r_body = self.post_goal(client, tk, f"g-{name}", "配置错误目标", cfg_env, expected=503)
                self.assertEqual(r_body, {"detail": "service_unavailable"})
                tpt_bad = FakeTransport()
                self.run_worker(tpt_bad, env=FAKE_ENV_ALL)
                self.assertEqual(len(tpt_bad.requests), 0)
                self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_goals WHERE owner_id = %s", (uid_bad,))[0]["n"], 0)
                self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_runs WHERE owner_id = %s", (uid_bad,))[0]["n"], 0)
                self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s", (uid_bad,))[0]["n"], 0)

        # 3) Valid config but wrong/missing product key on existing goal: retryable run failure, never falls back to a keyed provider.
        uid_ds, tk_ds = self.make_user()
        g_ds = self.post_goal(client, tk_ds, "g-missing-ds-key", "DS缺key不fallback", {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"})
        gid_ds = g_ds["goal_id"]
        tpt_only_kimi = FakeTransport()
        # Worker env only has a valid Kimi key: deepseek goal must fail retryable with 0 calls rather than use Kimi.
        self.run_worker(tpt_only_kimi, env=FAKE_ENV_KIMI)
        self.assertEqual(len(tpt_only_kimi.requests), 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s", (uid_ds,))[0]["n"], 0)
        s_ds_fail = self.snap(client, tk_ds, gid_ds)
        self.assertIsNotNone(s_ds_fail["retryable_run"])
        self.assertTrue(s_ds_fail["retryable_run"]["retryable"])
        self.assertEqual(s_ds_fail["message"], "本轮处理失败，进度已保存，可以重试。")
        self.assert_public_clean(s_ds_fail)

        # Retry with still only Kimi key -> still 0 calls, still deepseek persisted, still failed retryable.
        self.post_event(
            client, tk_ds, gid_ds,
            {"event_id": "retry-ds-still-no-key", "type": "retry", "expected_learning_revision": s_ds_fail["revision"], "payload": {"failed_run_id": s_ds_fail["retryable_run"]["run_id"]}},
        )
        with mock.patch.dict(os.environ, {"LEARNING_PROVIDER": "kimi", "LEARNING_KIMI_CACHE_TTL": "1h"}, clear=False):
            self.run_worker(tpt_only_kimi, env=FAKE_ENV_KIMI)
        self.assertEqual(len(tpt_only_kimi.requests), 0)
        cfg_ds = self.q("SELECT provider, deepseek_tier FROM learning_live_configs WHERE goal_id = %s", (gid_ds,))[0]
        self.assertEqual(cfg_ds, {"provider": "deepseek", "deepseek_tier": "peak"})
        s_ds_still = self.snap(client, tk_ds, gid_ds)
        self.assertEqual(s_ds_still["mode"], "live")
        self.assertIsNotNone(s_ds_still["retryable_run"])
        self.assertTrue(s_ds_still["retryable_run"]["retryable"])

        # Now provide real (fake) DeepSeek product key -> retry succeeds on deepseek peak with default TTL irrelevant.
        self.post_event(
            client, tk_ds, gid_ds,
            {"event_id": "retry-ds-with-key", "type": "retry", "expected_learning_revision": s_ds_still["revision"], "payload": {"failed_run_id": s_ds_still["retryable_run"]["run_id"]}},
        )
        tpt_ds = FakeTransport()
        self.run_worker(tpt_ds, env=FAKE_ENV_DS)
        self.assertEqual(len(tpt_ds.requests), 1)
        self.assertIn("deepseek", tpt_ds.requests[0].url)
        self.assertEqual(tpt_ds.requests[0].payload.get("prompt_cache_options"), None)
        s_ds_ok = self.snap(client, tk_ds, gid_ds)
        self.assertIsNone(s_ds_ok["retryable_run"])
        rows_ds = self.q("SELECT provider, price_tier FROM llm_attempts WHERE user_id = (SELECT owner_id FROM learning_goals WHERE goal_id = %s)", (gid_ds,))
        self.assertEqual(rows_ds, [{"provider": "deepseek", "price_tier": "peak"}])

    # 14. Lease fencing: expired lease cannot prepare/save/commit; expired running job reclaimed once.
    def test_lease_fencing_and_expired_claim_reclaim(self):
        from learning import live_runtime

        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        tpt = FakeTransport()
        tpt.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        g = self.post_goal(client, token, "g-lease", "租约测试", env)
        gid = g["goal_id"]
        self.run_worker(tpt, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        self.post_event(client, token, gid, self.submit_body("sub-lease-1", s1["revision"], t1, "down", "目标概率上升所以损失下降的理由。"))
        sub_run = self.q("SELECT run_id FROM learning_runs WHERE owner_id = %s AND kind = 'submit'", (uid,))[0]["run_id"]

        with db.transaction(self.dsn) as conn:
            claimed = domain.claim_runs(conn, "wA", 60.0, 1)
        self.assertEqual(claimed[0]["run_id"], sub_run)
        token_a = claimed[0]["lease_token"]

        # Simulate hung worker whose lease has now expired.
        with db.transaction(self.dsn) as conn:
            conn.execute(
                "UPDATE learning_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE run_id = %s",
                (sub_run,),
            )

        prep_stale = live_runtime.prepare_model_call(
            self.dsn, sub_run, token_a, "wA", step_name="assess", physical_attempt_id=new_phys_id(), call_timeout=20.0, env=FAKE_ENV_DS
        )
        self.assertFalse(prep_stale["ok"])
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE purpose = 'k1_assessment'")[0]["n"], 0)
        self.assertEqual(live_runtime.mark_live_failed(self.dsn, sub_run, token_a, "wA", "stale_write"), "superseded")

        # New worker claims expired run and completes cleanly.
        t_b = FakeTransport()
        t_b.assess_default = lambda u, r: {"result": "met", "quote": "损失下降"}
        t_b.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        out_b = worker.run_once(self.dsn, lease_seconds=30.0, transport=t_b, env=FAKE_ENV_DS)
        self.assertEqual(out_b["outcomes"].get("committed"), 1, out_b)
        run_row = self.q("SELECT claim_count, status FROM learning_runs WHERE run_id = %s", (sub_run,))[0]
        self.assertEqual(run_row["claim_count"], 2)
        self.assertEqual(run_row["status"], "committed")
        s_b = self.snap(client, token, gid)
        self.assertEqual(s_b["progress"][0]["state"], "independent")
        rev_b = s_b["revision"]
        msg_b = s_b["message"]

        # Old worker A wakes up and tries to write with stale token: rejected, zero effect.
        computed_fake = {
            "classification": "partial",
            "items": [{"id": "direction", "result": "unmet"}, {"id": "reason", "result": "unmet", "quote": None}],
            "uncertainty": None,
        }
        ok_save, _ = live_runtime.save_live_assessment(self.dsn, sub_run, token_a, "wA", computed_fake)
        self.assertFalse(ok_save)
        res_commit = live_runtime.commit_live_run(self.dsn, sub_run, token_a, "wA", message="STALE_OVERWRITE")
        self.assertFalse(res_commit["committed"])
        s_after_stale = self.snap(client, token, gid)
        self.assertEqual(s_after_stale["revision"], rev_b)
        self.assertEqual(s_after_stale["message"], msg_b)
        self.assertEqual(s_after_stale["progress"][0]["state"], "independent")

        # max_claims exhaustion marks run failed retryable without granting ability.
        t1_next = s_after_stale["current_task"]
        self.post_event(client, token, gid, self.submit_body("sub-lease-2", s_after_stale["revision"], t1_next, "down", "第二次作答理由文本。"))
        sub2 = self.q("SELECT run_id FROM learning_runs WHERE owner_id = %s AND kind = 'submit' ORDER BY created_at DESC LIMIT 1", (uid,))[0]["run_id"]
        with db.transaction(self.dsn) as conn:
            domain.claim_runs(conn, "wX", 60.0, 1)
            conn.execute(
                "UPDATE learning_runs SET max_claims = 1, lease_expires_at = clock_timestamp() - interval '1 second' WHERE run_id = %s",
                (sub2,),
            )
            reclaimed = domain.claim_runs(conn, "wY", 60.0, 1)
        self.assertEqual(reclaimed, [])
        r2 = self.q("SELECT status, retryable, error_code FROM learning_runs WHERE run_id = %s", (sub2,))[0]
        self.assertEqual(r2["status"], "failed")
        self.assertTrue(r2["retryable"])
        s_exh = self.snap(client, token, gid)
        self.assertIsNotNone(s_exh["retryable_run"])
        self.assertTrue(s_exh["retryable_run"]["retryable"])

    # 15. Event idempotency, conflicts, cross-user 404 and no cross-user leakage.
    def test_event_idempotency_and_cross_user_isolation(self):
        client = self.client()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        _, tok_a = self.make_user()
        _, tok_b = self.make_user()

        g1 = self.post_goal(client, tok_a, "dup-goal", "幂等目标", env)
        g2 = self.post_goal(client, tok_a, "dup-goal", "幂等目标", env)
        self.assertEqual(g1, g2)
        self.post_goal(client, tok_a, "dup-goal", "不同内容复用同事件号", env, expected=409)

        gid = g1["goal_id"]
        transport = FakeTransport()
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, tok_a, gid)
        t1 = s1["current_task"]

        # Another user cannot read or act on this goal/run/task/draft.
        r = client.get(f"/v1/goals/{gid}", headers=self.auth(tok_b))
        self.assertEqual(r.status_code, 404)
        r = client.get(f"/v1/goals/{gid}/runs/{g1['run_id']}", headers=self.auth(tok_b))
        self.assertEqual(r.status_code, 404)
        r = client.get(f"/v1/goals/{gid}", headers={"Authorization": "Bearer invalid-token"})
        self.assertEqual(r.status_code, 401)
        sub_b = self.submit_body("cross-sub", s1["revision"], t1, "down", "越权提交")
        r = client.post(f"/v1/goals/{gid}/events", json=sub_b, headers=self.auth(tok_b))
        self.assertEqual(r.status_code, 404)
        r = client.put(
            f"/v1/goals/{gid}/tasks/{t1['task_id']}/draft",
            json={"event_id": "d-cross", "task_version": t1["task_version"], "draft_revision": 0, "text": "x"},
            headers=self.auth(tok_b),
        )
        self.assertEqual(r.status_code, 404)

        sub_a = self.submit_body("same-submit-ev", s1["revision"], t1, "down", "同一次提交的原始理由内容。")
        a1 = self.post_event(client, tok_a, gid, sub_a)
        a2 = self.post_event(client, tok_a, gid, sub_a)
        self.assertEqual(a1, a2)
        # Same event_id with different content -> 409.
        sub_conflict = dict(sub_a, payload={"direction": "down", "text": "改动后的内容", "declared_help": "none"})
        self.post_event(client, tok_a, gid, sub_conflict, expected=409)
        # New event_id with stale expected_learning_revision -> 409 revision_conflict.
        stale_ev = self.submit_body("stale-rev-ev", s1["revision"], t1, "down", "过期版本提交")
        r = client.post(f"/v1/goals/{gid}/events", json=stale_ev, headers=self.auth(tok_a))
        self.assertEqual(r.status_code, 409)
        self.assertIn("revision", r.json())

        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_attempts WHERE goal_id = %s", (gid,))[0]["n"], 1)
        self.run_worker(transport, env=FAKE_ENV_DS)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM llm_attempts WHERE user_id = %s AND purpose = 'k1_assessment'", (self.q("SELECT owner_id FROM learning_goals WHERE goal_id=%s", (gid,))[0]["owner_id"],))[0]["n"], 1)

        # correct with another goal's attempt_id -> 404, and client-supplied mode/provider in correct -> 422/404 safe.
        g_other = self.post_goal(client, tok_a, "goal-other", "另一个目标", env)
        self.run_worker(transport, env=FAKE_ENV_DS)
        other_attempt = self.q("SELECT attempt_id FROM learning_attempts WHERE goal_id = %s", (g_other["goal_id"],))
        r = client.post(
            f"/v1/goals/{gid}/events",
            json={
                "event_id": "corr-other-goal",
                "type": "correct",
                "expected_learning_revision": self.snap(client, tok_a, gid)["revision"],
                "payload": {"attempt_id": other_attempt[0]["attempt_id"] if other_attempt else "a_missing", "reason": "guessed"},
            },
            headers=self.auth(tok_a),
        )
        self.assertEqual(r.status_code, 404)
        self.assert_public_clean(self.snap(client, tok_a, gid))

    # 16. Ledger reconciliation across user/provider/platform, failed/timeout accounting and privacy.
    def test_ledger_reconciliation_and_privacy(self):
        client = self.client()
        transport = FakeTransport()
        uid_a, tok_a = self.make_user()
        uid_b, tok_b = self.make_user()

        ga = self.post_goal(client, tok_a, "ga-1", "对账A目标", {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"})
        self.run_worker(transport, env=FAKE_ENV_ALL)
        sa = self.snap(client, tok_a, ga["goal_id"])
        ta = sa["current_task"]
        dir_a = self.q("SELECT private_spec FROM learning_tasks WHERE task_id=%s", (ta["task_id"],))[0]["private_spec"]["expected_direction"]

        answer_a = "用户A原答标记A7：目标概率上升时交叉熵损失下降"
        transport.assess_script.append({"result": "met", "quote": "交叉熵损失下降"})
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.post_event(client, tok_a, ga["goal_id"], self.submit_body("sa-sub-1", sa["revision"], ta, dir_a, answer_a))
        self.run_worker(transport, env=FAKE_ENV_ALL)

        # Second submit on A: first assess attempt times out, retry succeeds.
        sa2 = self.snap(client, tok_a, ga["goal_id"])
        ta2 = sa2["current_task"]
        dir_a2 = self.q("SELECT private_spec FROM learning_tasks WHERE task_id=%s", (ta2["task_id"],))[0]["private_spec"]["expected_direction"]
        transport.assess_script.append(TimeoutError("reconcile timeout"))
        sub_a2 = self.post_event(client, tok_a, ga["goal_id"], self.submit_body("sa-sub-2", sa2["revision"], ta2, dir_a2, "A第二次作答的概率与损失关系理由。"))
        self.run_worker(transport, env=FAKE_ENV_ALL)
        s_af = self.snap(client, tok_a, ga["goal_id"])
        self.assertIsNotNone(s_af["retryable_run"])
        transport.assess_script.append({"result": "met", "quote": "概率"})
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.post_event(client, tok_a, ga["goal_id"], {"event_id": "ra-retry-2", "type": "retry", "expected_learning_revision": s_af["revision"], "payload": {"failed_run_id": sub_a2["run_id"]}})
        self.run_worker(transport, env=FAKE_ENV_ALL)

        # User B on Kimi 1h: goal_create + submit1 ok + submit2 blank assess output (HTTP 200 usage billed, output rejected).
        gb = self.post_goal(client, tok_b, "gb-1", "对账B目标", {
            "LEARNING_MODE": "live", "LEARNING_PROVIDER": "kimi", "LEARNING_KIMI_CACHE_TTL": "1h",
            "KIMI_FLASH_API_ENABLED": "1",
        })
        self.run_worker(transport, env=FAKE_ENV_ALL)
        sb = self.snap(client, tok_b, gb["goal_id"])
        tb = sb["current_task"]
        dir_b = self.q("SELECT private_spec FROM learning_tasks WHERE task_id=%s", (tb["task_id"],))[0]["private_spec"]["expected_direction"]
        transport.assess_script.append({"result": "met", "quote": default_quote("B第一次作答理由：概率变化决定损失")})
        # Provide an explicit valid quote from B's answer text.
        answer_b1 = "B第一次作答理由：目标概率变化决定交叉熵损失"
        transport.assess_script.clear()
        transport.assess_script.append({"result": "met", "quote": "目标概率变化决定交叉熵损失"})
        transport.tutor_script.append({"action": "assess", "explanation": None})
        self.post_event(client, tok_b, gb["goal_id"], self.submit_body("sb-sub-1", sb["revision"], tb, dir_b, answer_b1))
        self.run_worker(transport, env=FAKE_ENV_ALL)

        sb2 = self.snap(client, tok_b, gb["goal_id"])
        tb2 = sb2["current_task"]
        dir_b2 = self.q("SELECT private_spec FROM learning_tasks WHERE task_id=%s", (tb2["task_id"],))[0]["private_spec"]["expected_direction"]
        transport.assess_script.append("")
        self.post_event(client, tok_b, gb["goal_id"], self.submit_body("sb-sub-2", sb2["revision"], tb2, dir_b2, "B第二次作答理由文字。"))
        self.run_worker(transport, env=FAKE_ENV_ALL)

        self.assertEqual(len(transport.requests), 10, "expected exact physical HTTP calls through fake transport")

        ledger = PostgresLedger(self.dsn)
        gw = Gateway(ledger=ledger)
        try:
            rows_a = gw.get_user_attempts(uid_a)
            rows_b = gw.get_user_attempts(uid_b)
            self.assertEqual(len(rows_a), 6)
            self.assertEqual(len(rows_b), 4)
            all_rows = rows_a + rows_b
            self.assertEqual(len({r["attempt_id"] for r in all_rows}), 10, "every physical attempt has unique attempt_id")

            for r in rows_a:
                self.assertEqual(r["provider"], "deepseek")
                self.assertEqual(r["price_tier"], "peak")
                self.assertEqual(r["price_version"], PRICE_VERSION)
                self.assertEqual(r["request_model"], "deepseek-flash")
            for r in rows_b:
                self.assertEqual(r["provider"], "kimi")
                self.assertEqual(r["price_tier"], "1h")
                self.assertEqual(r["request_model"], "kimi-k3.2-flash")
                self.assertEqual(r["price_version"], "unpriced-kimi-k3.2-flash-2026-12-24")
                self.assertEqual(r["status"], "succeeded")
                self.assertIsNone(r["total_cost_nano"])
                self.assertTrue(r["response_id"])

            self.assertEqual(sum(r["purpose"] == "k1_assessment" for r in rows_a), 3)
            self.assertEqual(sum(r["purpose"] == "k1_tutor" for r in rows_a), 3)
            self.assertEqual(sum(r["purpose"] == "k1_assessment" for r in rows_b), 2)
            self.assertEqual(sum(r["purpose"] == "k1_tutor" for r in rows_b), 2)

            ua = gw.get_user_summary(uid_a)
            ub = gw.get_user_summary(uid_b)
            self.assertEqual(ua["calls"], 6)
            self.assertEqual(ua["unknown_count"], 1)
            self.assertEqual(ua["in_flight_count"], 0)
            self.assertEqual(ub["calls"], 4)
            self.assertEqual(ub["unknown_count"], 4, "unpriced Kimi Flash rows settle tokens with NULL cost and count as unknown")
            self.assertEqual(ub["in_flight_count"], 0)

            self.assertEqual(ua["total_cost_nano"], sum(r["total_cost_nano"] for r in rows_a if r["total_cost_nano"] is not None))
            self.assertEqual(ub["total_cost_nano"], sum(r["total_cost_nano"] for r in rows_b if r["total_cost_nano"] is not None))
            self.assertEqual(ua["prompt_tokens"], sum(r["prompt_tokens"] for r in rows_a if r["prompt_tokens"] is not None))
            self.assertEqual(ub["prompt_tokens"], sum(r["prompt_tokens"] for r in rows_b if r["prompt_tokens"] is not None))
            self.assertEqual(ub["prompt_tokens"], 120 * 4)
            self.assertEqual(ua["total_tokens"], ua["prompt_tokens"] + ua["completion_tokens"])
            self.assertEqual(ub["total_tokens"], 150 * 4)

            for r in all_rows:
                if r["total_cost_nano"] is not None:
                    self.assertEqual(
                        r["cost_uncached_nano"] + r["cost_cache_read_nano"] + r["cost_cache_write_nano"] + r["cost_output_nano"],
                        r["total_cost_nano"],
                    )
                if r["prompt_tokens"] is not None:
                    self.assertEqual(r["uncached_tokens"] + r["cache_read_tokens"] + r["cache_write_tokens"], r["prompt_tokens"])
                self.assertNotIn("messages", r)
                self.assertNotIn("response", r)
            blob = str(all_rows)
            self.assertNotIn("用户A原答标记A7", blob)
            self.assertNotIn(FAKE_DS_KEY, blob)
            self.assertNotIn(FAKE_KIMI_KEY, blob)
            self.assertNotIn(FAKE_KIMI_PRODUCT_KEY, blob)

            by_pa = gw.get_user_provider_summary(uid_a)
            by_pb = gw.get_user_provider_summary(uid_b)
            self.assertEqual(by_pa["deepseek"]["calls"], 6)
            self.assertEqual(by_pb["kimi"]["calls"], 4)
            plat = gw.get_platform_provider_summary()
            self.assertEqual(set(plat), {"deepseek", "kimi"})
            self.assertEqual(plat["deepseek"]["calls"], 6)
            self.assertEqual(plat["kimi"]["calls"], 4)
            self.assertEqual(plat["deepseek"]["total_cost_nano"], by_pa["deepseek"]["total_cost_nano"])
            self.assertEqual(plat["kimi"]["total_cost_nano"], by_pb["kimi"]["total_cost_nano"])
            self.assertEqual(plat["deepseek"]["calls"] + plat["kimi"]["calls"], len(transport.requests))
        finally:
            gw.close()

        # Public snapshot never exposes ledger costs/tokens or platform details.
        self.assert_public_clean(self.snap(client, tok_a, ga["goal_id"]))
        self.assert_public_clean(self.snap(client, tok_b, gb["goal_id"]))

    # 17. Restart persistence for live goal; P1 replay via CLI subprocess never calls models.
    def test_restart_persistence_and_p1_replay_subprocess_zero_model_calls(self):
        client1 = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        g = self.post_goal(client1, token, "g-restart", "重启恢复目标", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client1, token, gid)
        t1 = s1["current_task"]
        transport.assess_script.append({"result": "met", "quote": "目标概率决定损失"})
        transport.tutor_script.append({"action": "teach", "explanation": "你已经在未见题上正确说明了反向关系，可以回顾原答。"})
        self.post_event(client1, token, gid, self.submit_body("sr-sub-1", s1["revision"], t1, "down", "目标概率决定损失的反向关系，概率升则损失降。"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_committed = self.snap(client1, token, gid)
        self.assertEqual(s_committed["progress"][0]["state"], "independent")
        cur_task = s_committed["current_task"]
        r = client1.put(
            f"/v1/goals/{gid}/tasks/{cur_task['task_id']}/draft",
            json={"event_id": "sr-draft", "task_version": cur_task["task_version"], "draft_revision": 0, "text": "重启后仍在的草稿"},
            headers=self.auth(token),
        )
        self.assertEqual(r.status_code, 200)
        reqs_before_restart = len(transport.requests)
        client1.close()

        # Fresh app instance and fresh worker over same DB -> state restored, no re-scoring on read.
        client2 = self.client()
        s_re = self.snap(client2, token, gid)
        self.assertEqual(s_re["mode"], "live")
        self.assertEqual(s_re["progress"][0]["state"], "independent")
        self.assertEqual(s_re["progress"][0]["quote"], "目标概率决定损失")
        self.assertEqual(s_re["current_task"]["draft"], "重启后仍在的草稿")
        self.assertEqual(s_re["current_task"]["draft_revision"], 1)
        self.assertEqual(s_re["latest_attempt"]["text"], "目标概率决定损失的反向关系，概率升则损失降。")
        self.assert_public_clean(s_re)
        self.run_worker(transport, env=FAKE_ENV_DS)
        self.assertEqual(len(transport.requests), reqs_before_restart, "restart and pure reads make no model calls")

        # P1 replay through real CLI migrate + worker --once subprocess with zero API keys: zero model calls.
        replay_schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(replay_schema)))
        replay_dsn = schema_dsn(self._base_dsn, replay_schema)
        try:
            child_base = {
                k: v
                for k, v in os.environ.items()
                if k.lower() not in ("http_proxy", "https_proxy", "all_proxy") and k not in ("DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "MOONSHOT_PRODUCT_API_KEY", "KIMI_FLASH_API_ENABLED") and not k.startswith("LEARNING_")
            }
            child_base["PYTHONDONTWRITEBYTECODE"] = "1"
            child_base["PYTHONPATH"] = str(APP_DIR)
            child_base["NO_PROXY"] = "*"
            child_base["no_proxy"] = "*"
            m = subprocess.run(
                [sys.executable, "-B", "-m", "learning.migrate", "--database-url", replay_dsn],
                cwd=str(APP_DIR), env=child_base, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(m.returncode, 0, m.stderr[-300:])
            uid_r, _ = self._user_on(replay_dsn)
            with db.connect(replay_dsn) as conn:
                rg = domain.create_goal(conn, uid_r, GoalCreateIn(event_id="rep-g1", text="回放目标子进程"))
            w_env = dict(child_base, DATABASE_URL=replay_dsn, LEARNING_MODE="replay")
            w1 = subprocess.run(
                [sys.executable, "-B", "-m", "learning.worker", "--once"],
                cwd=str(APP_DIR), env=w_env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(w1.returncode, 0, w1.stderr[-300:])
            with db.connect(replay_dsn) as conn:
                snap = domain.get_snapshot(conn, uid_r, rg["goal_id"])
                t = snap["current_task"]
                self.assertIsNotNone(t)
                domain.accept_event(
                    conn,
                    uid_r,
                    rg["goal_id"],
                    __import__("learning.schemas", fromlist=["EventIn"]).EventIn(
                        event_id="rep-sub-1",
                        type="submit",
                        expected_learning_revision=snap["revision"],
                        task_id=t["task_id"],
                        task_version=t["task_version"],
                        payload={"direction": "down", "text": "概率变化的理由"},
                    ),
                )
            w2 = subprocess.run(
                [sys.executable, "-B", "-m", "learning.worker", "--once"],
                cwd=str(APP_DIR), env=w_env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(w2.returncode, 0, w2.stderr[-300:])
            with db.connect(replay_dsn) as conn:
                final = domain.get_snapshot(conn, uid_r, rg["goal_id"])
                self.assertEqual(final["mode"], "replay")
                self.assertTrue(all(p["state"] not in ("independent", "assisted") for p in final["progress"]))
                self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM llm_attempts").fetchone()["n"], 0)
                modes = {r["mode"] for r in conn.execute("SELECT mode FROM learning_assessments").fetchall()}
                self.assertEqual(modes, {"replay"})
        finally:
            self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(replay_schema)))


    def test_superseded_ask_first_submit_is_independent_and_public_help_consistent(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-superseded-ask", "被取代提问后的独立评估", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        task = s1["current_task"]
        ask_body = {
            "event_id": "ask-superseded-before-submit",
            "type": "ask",
            "expected_learning_revision": s1["revision"],
            "task_id": task["task_id"],
            "task_version": task["task_version"],
            "payload": {"text": "请出一道新的 K1 题检验我。"},
        }
        accepted_ask = self.post_event(client, token, gid, ask_body)
        s_after_ask = self.snap(client, token, gid)
        answer = "目标词概率上升时交叉熵损失下降，因为损失是目标概率的负对数。"
        submit_body = self.submit_body("submit-after-superseded-ask", s_after_ask["revision"], task, "down", answer)
        transport.assess_script.append({"result": "met", "quote": "交叉熵损失下降"})
        transport.tutor_script.append({"action": "teach", "explanation": "目标概率升高时，负对数损失减小。"})
        accepted_submit = self.post_event(client, token, gid, submit_body)

        old_run = self.q("SELECT status FROM learning_runs WHERE run_id = %s", (accepted_ask["run_id"],))[0]
        exposure = self.q("SELECT delivery_status, content_text FROM learning_help_exposures WHERE owner_id = %s AND event_id = %s", (uid, ask_body["event_id"]))[0]
        attempt = self.q("SELECT help_state, help_exposure_ids FROM learning_attempts WHERE owner_id = %s AND event_id = %s", (uid, submit_body["event_id"]))[0]
        pending = self.snap(client, token, gid)
        self.assertEqual(
            {
                "run": old_run["status"],
                "delivery": exposure["delivery_status"],
                "content": exposure["content_text"],
                "attempt_help": attempt["help_state"],
                "attempt_exposures": attempt["help_exposure_ids"],
                "snapshot_help": pending["current_task"]["help_state"],
                "snapshot_helps": pending["current_task"]["helps"],
            },
            {
                "run": "superseded",
                "delivery": "failed",
                "content": None,
                "attempt_help": "none",
                "attempt_exposures": [],
                "snapshot_help": "none",
                "snapshot_helps": [],
            },
        )

        self.run_worker(transport, env=FAKE_ENV_DS)
        completed = self.snap(client, token, gid)
        self.assertEqual(completed["current_task"]["task_id"], task["task_id"])
        self.assertEqual(completed["latest_attempt"]["help_state"], "none")
        self.assertEqual(completed["progress"][0]["state"], "independent")
        self.assertEqual(completed["current_task"]["helps"], [])
        self.assertEqual(self.run_info(client, token, gid, accepted_ask["run_id"])["status"], "superseded")

        self.assertEqual(self.post_event(client, token, gid, submit_body), accepted_submit)
        self.assertEqual(self.post_event(client, token, gid, ask_body), accepted_ask)
        refreshed = self.snap(self.client(), token, gid)
        self.assertEqual(refreshed, completed)
        self.assertEqual(self.run_worker(transport, env=FAKE_ENV_DS), {"claimed": 0, "outcomes": {}})
        self.assertEqual(len(transport.requests), 3)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_attempts WHERE owner_id = %s", (uid,))[0]["n"], 1)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_help_exposures WHERE owner_id = %s", (uid,))[0]["n"], 1)

    def test_superseded_ask_does_not_spread_to_same_fingerprint(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        g1 = self.post_goal(client, token, "g-fingerprint-source", "同指纹来源目标", env)
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, g1["goal_id"])
        task1 = s1["current_task"]
        self.post_event(
            client,
            token,
            g1["goal_id"],
            {
                "event_id": "ask-fingerprint-source",
                "type": "ask",
                "expected_learning_revision": s1["revision"],
                "task_id": task1["task_id"],
                "task_version": task1["task_version"],
                "payload": {"text": "先换一题"},
            },
        )
        s_asked = self.snap(client, token, g1["goal_id"])
        self.post_event(
            client,
            token,
            g1["goal_id"],
            {"event_id": "change-after-ask", "type": "change_goal", "expected_learning_revision": s_asked["revision"], "payload": {"text": "调整后的学习目标"}},
        )
        source = self.q("SELECT condition_fingerprint FROM learning_tasks WHERE owner_id = %s AND task_id = %s", (uid, task1["task_id"]))[0]
        entry = next(item for item in k1.CATALOG if item["condition_fingerprint"] == source["condition_fingerprint"])

        g2 = self.post_goal(client, token, "g-fingerprint-target", "同指纹后续目标", env)
        with db.transaction(self.dsn) as conn:
            domain._supersede_active_runs(conn, uid, g2["goal_id"])
            task2_id, task2_ver = domain._create_task_from_entry(conn, uid, g2["goal_id"], entry, "followup", source="live")
            conn.execute(
                "UPDATE learning_goals SET revision = revision + 1, current_task_id = %s, current_task_version = %s WHERE owner_id = %s AND goal_id = %s",
                (task2_id, task2_ver, uid, g2["goal_id"]),
            )
        s2 = self.snap(client, token, g2["goal_id"])
        task2 = s2["current_task"]
        self.assertEqual(
            self.q("SELECT condition_fingerprint FROM learning_tasks WHERE owner_id = %s AND task_id = %s", (uid, task2_id))[0]["condition_fingerprint"],
            source["condition_fingerprint"],
        )
        self.assertEqual((s2["current_task"]["help_state"], s2["current_task"]["helps"]), ("none", []))
        submit2 = self.submit_body("submit-fingerprint-target", s2["revision"], task2, "down", "同指纹后续题的独立作答理由。")
        accepted2 = self.post_event(client, token, g2["goal_id"], submit2)
        attempt2 = self.q("SELECT help_state, help_exposure_ids FROM learning_attempts WHERE owner_id = %s AND event_id = %s", (uid, submit2["event_id"]))[0]
        self.assertEqual(attempt2, {"help_state": "none", "help_exposure_ids": []})
        self.assertEqual(self.post_event(client, token, g2["goal_id"], submit2), accepted2)
        self.assertEqual(self.snap(client, token, g2["goal_id"])["latest_attempt"]["help_state"], "none")

    def test_running_ask_supersede_closes_only_old_exposure_and_ignores_late_delivery(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-running-ask", "运行中提问取代", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        task = s1["current_task"]

        def ask_body(event_id: str, revision: int, text: str) -> dict:
            return {
                "event_id": event_id,
                "type": "ask",
                "expected_learning_revision": revision,
                "task_id": task["task_id"],
                "task_version": task["task_version"],
                "payload": {"text": text},
            }

        first_body = ask_body("ask-running-old", s1["revision"], "第一个尚未交付的问题")
        first = self.post_event(client, token, gid, first_body)
        with db.transaction(self.dsn) as conn:
            claimed = domain.claim_runs(conn, "w-old-ask", 60.0, 1)
        self.assertEqual([r["run_id"] for r in claimed], [first["run_id"]])
        started = threading.Event()
        release = threading.Event()

        def slow_tutor(u, r):
            started.set()
            release.wait(8.0)
            return {"action": "teach", "explanation": "旧运行的迟到讲解不能交付。"}

        late_transport = FakeTransport()
        late_transport.tutor_script.append(slow_tutor)
        outcomes: list[str] = []

        def run_old():
            settings = worker.settings_from_env(60.0)
            outcomes.append(
                worker.process_claimed_run(
                    self.dsn, first["run_id"], claimed[0]["lease_token"], "w-old-ask", settings, transport=late_transport, env=FAKE_ENV_DS
                )
            )

        th = threading.Thread(target=run_old)
        th.start()
        self.assertTrue(started.wait(5.0))
        s_before_second = self.snap(client, token, gid)
        second = self.post_event(client, token, gid, ask_body("ask-running-new", s_before_second["revision"], "第二个问题"))
        release.set()
        th.join(timeout=15.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(outcomes, ["superseded"])

        rows = self.q(
            "SELECT event_id, delivery_status, content_text FROM learning_help_exposures WHERE owner_id = %s AND goal_id = %s ORDER BY created_at, event_id",
            (uid, gid),
        )
        self.assertEqual(
            rows,
            [
                {"event_id": "ask-running-old", "delivery_status": "failed", "content_text": None},
                {"event_id": "ask-running-new", "delivery_status": "requested", "content_text": None},
            ],
        )
        transport.tutor_script.append({"action": "teach", "explanation": "第二个问题的有效讲解。"})
        self.run_worker(transport, env=FAKE_ENV_DS)
        final = self.snap(client, token, gid)
        self.assertEqual(self.run_info(client, token, gid, second["run_id"])["status"], "committed")
        self.assertEqual(final["current_task"]["help_state"], "ask")
        self.assertEqual(final["current_task"]["helps"], [{"kind": "ask", "status": "delivered", "text": "第二个问题的有效讲解。"}])
        old = self.q("SELECT delivery_status, content_text, delivered_at FROM learning_help_exposures WHERE owner_id = %s AND event_id = %s", (uid, first_body["event_id"]))[0]
        self.assertEqual(old, {"delivery_status": "failed", "content_text": None, "delivered_at": None})

    # 18. Unknown help state (declared or undelivered ask exposure) yields review, never independent.
    def test_unknown_help_state_review_after_failed_ask_delivery(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"}
        transport = FakeTransport()
        transport.tutor_default = lambda u, r: {"action": "assess", "explanation": None}
        g = self.post_goal(client, token, "g-unkhelp", "帮助未知复核测试", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]

        # User asks on the open question; tutor times out -> delivery uncertain -> exposure unknown.
        transport.tutor_script.append(TimeoutError("ask tutor timeout"))
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": "ask-timeout-1",
                "type": "ask",
                "expected_learning_revision": s1["revision"],
                "task_id": t1["task_id"],
                "task_version": t1["task_version"],
                "payload": {"text": "能提示一下怎么看吗"},
            },
        )
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_after_ask_fail = self.snap(client, token, gid)
        self.assertEqual(s_after_ask_fail["current_task"]["help_state"], "unknown")
        for h in s_after_ask_fail["current_task"]["helps"]:
            self.assertIsNone(h["text"], "undelivered help text must never be exposed")

        # Now submit a direction-correct, model-met answer -> help unknown forces review.
        transport.assess_script.append({"result": "met", "quote": "交叉熵损失下降"})
        self.post_event(client, token, gid, self.submit_body("sub-after-unk", s_after_ask_fail["revision"], t1, "down", "概率上升时交叉熵损失下降。"))
        # submit supersedes failed ask run; current_task unchanged.
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_after_sub = self.snap(client, token, gid)
        self.assertEqual(s_after_sub["progress"][0]["state"], "review")
        self.assertNotEqual(s_after_sub["progress"][0]["state"], "independent")

        # Also declared_help='unknown' on another user -> review.
        _, tok2 = self.make_user()
        g2 = self.post_goal(client, tok2, "g-unkdecl", "声明帮助未知", env)
        self.run_worker(transport, env=FAKE_ENV_DS)
        s2 = self.snap(client, tok2, g2["goal_id"])
        t2 = s2["current_task"]
        transport.assess_script.append({"result": "met", "quote": "交叉熵损失下降"})
        self.post_event(client, tok2, g2["goal_id"], self.submit_body("sub-unkdecl", s2["revision"], t2, "down", "目标概率升则交叉熵损失下降", declared_help="unknown"))
        self.run_worker(transport, env=FAKE_ENV_DS)
        s2_after = self.snap(client, tok2, g2["goal_id"])
        self.assertEqual(s2_after["latest_attempt"]["help_state"], "unknown")
        self.assertEqual(s2_after["progress"][0]["state"], "review")

    # 19. Restart/backfill on suspended unassessed live submit never writes replay inference or grants ability.
    def test_suspended_unassessed_recovery_no_replay_backfill(self):
        client = self.client()
        uid, token = self.make_user()
        env = {"LEARNING_MODE": "live", "LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "peak"}
        transport = FakeTransport()
        g = self.post_goal(client, token, "g-susp", "挂起恢复保护", env)
        gid = g["goal_id"]
        self.run_worker(transport, env=FAKE_ENV_DS)
        s1 = self.snap(client, token, gid)
        t1 = s1["current_task"]
        self.post_event(client, token, gid, self.submit_body("sub-susp-1", s1["revision"], t1, "down", "挂起时未评的原答理由。"))

        # Simulate restart without executing the pending run; P1 backfill helper must not touch live goal.
        with db.connect(self.dsn) as conn:
            added = domain.recover_unassessed_attempts(conn, uid, gid)
        self.assertEqual(added, 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM learning_assessments WHERE goal_id = %s", (gid,))[0]["n"], 0)
        s_before = self.snap(self.client(), token, gid)
        self.assertEqual(s_before["progress"], [])
        self.assertIsNone(s_before["latest_attempt"]["corrected"] or None)

        # Running the real worker processes the pending submit exactly once through live path.
        transport.assess_script.append({"result": "met", "quote": "未评的原答理由"})
        self.run_worker(transport, env=FAKE_ENV_DS)
        s_after = self.snap(client, token, gid)
        self.assertEqual(s_after["progress"][0]["state"], "independent")
        modes = {r["mode"] for r in self.q("SELECT mode FROM learning_assessments WHERE goal_id = %s", (gid,))}
        self.assertEqual(modes, {"live"})


def new_phys_id() -> str:
    return f"la_{uuid.uuid4().hex}"


if __name__ == "__main__":
    unittest.main()
