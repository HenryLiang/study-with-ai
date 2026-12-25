"""Live/replay boundary regression tests (mode, live config, ask task binding).

Uses only a dedicated ``*_test`` database from TEST_DATABASE_URL, each test in its own
random schema dropped at teardown. Outbound HTTP is forbidden and worker model calls
use an in-memory FakeTransport with scripted responses.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
except ImportError:
    psycopg = None  # type: ignore[assignment]
    sql = None  # type: ignore[assignment]
    conninfo_to_dict = None  # type: ignore[assignment]
    make_conninfo = None  # type: ignore[assignment]

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None  # type: ignore[assignment]

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from learning import db, domain, k1, worker  # noqa: E402
from learning.api import create_app  # noqa: E402
from learning.migrate import run_migrations  # noqa: E402
from llm_gateway import HttpResponse  # noqa: E402
from llm_gateway.gateway import Gateway, UrllibTransport  # noqa: E402

SCHEMA_PREFIX = "livebnd_test_"
MANAGED_ENV_KEYS = (
    "LEARNING_MODE",
    "LEARNING_PROVIDER",
    "LEARNING_DEEPSEEK_TIER",
    "LEARNING_KIMI_CACHE_TTL",
    "DEEPSEEK_API_KEY",
    "MOONSHOT_API_KEY",
    "MOONSHOT_PRODUCT_API_KEY",
    "KIMI_FLASH_API_ENABLED",
)


def dsn_guard_error(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    if conninfo_to_dict is None:
        return "psycopg is not installed"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid DSN"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL database name must end with '_test'"
    return None


def dsn_for_schema(base_dsn: str, schema: str) -> str:
    existing = conninfo_to_dict(base_dsn).get("options", "")
    search_opt = f'-c search_path="{schema}"'
    opts = f"{existing} {search_opt}".strip() if existing else search_opt
    return make_conninfo(base_dsn, options=opts)


def _forbid_external_http(*args, **kwargs):
    raise AssertionError("external HTTP is forbidden in live boundary tests")


_NET_PATCHERS: list = []


def setUpModule():
    p_http = mock.patch.object(UrllibTransport, "send", side_effect=_forbid_external_http)
    p_http.start()
    _NET_PATCHERS.append(p_http)
    for target in ("socket.create_connection", "socket.getaddrinfo"):
        p = mock.patch(target, side_effect=_forbid_external_http)
        p.start()
        _NET_PATCHERS.append(p)


def tearDownModule():
    while _NET_PATCHERS:
        _NET_PATCHERS.pop().stop()


class ExplodingTransport:
    def send(self, request):
        raise AssertionError("unexpected outbound HTTP call")


class FakeTransport:
    def __init__(self):
        self.queue = []
        self.calls = []

    def push_tutor(self, provider: str, action: str, explanation: str | None):
        content = json.dumps({"action": action, "explanation": explanation}, ensure_ascii=False)
        if provider == "deepseek":
            usage = {
                "prompt_tokens": 40,
                "completion_tokens": 20,
                "total_tokens": 60,
                "prompt_cache_hit_tokens": 10,
                "prompt_cache_miss_tokens": 30,
            }
            model = "deepseek-flash"
        else:
            usage = {
                "prompt_tokens": 40,
                "completion_tokens": 20,
                "total_tokens": 60,
                "prompt_tokens_details": {"cached_tokens": 10, "cache_write_tokens": 5},
                "completion_tokens_details": {"reasoning_tokens": 2},
            }
            model = "kimi-k3.2-flash"
        body = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": 1798000000,
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": usage,
        }
        self.queue.append(HttpResponse(status_code=200, body=body))

    def send(self, request):
        self.calls.append(request)
        if not self.queue:
            raise AssertionError("unexpected extra HTTP call")
        return self.queue.pop(0)


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_SKIP_REASON = dsn_guard_error(_BASE_DSN)
if _SKIP_REASON is None and (psycopg is None or TestClient is None):
    _SKIP_REASON = "psycopg/fastapi testclient not installed"


@unittest.skipIf(_SKIP_REASON is not None, _SKIP_REASON or "postgres unavailable")
class LiveBoundariesPostgresTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(_BASE_DSN)
        self.assertIsNone(dsn_guard_error(_BASE_DSN))
        self._saved_env = {k: os.environ.get(k) for k in MANAGED_ENV_KEYS}
        for k in (
            "LEARNING_MODE", "LEARNING_PROVIDER", "LEARNING_DEEPSEEK_TIER", "LEARNING_KIMI_CACHE_TTL",
            "KIMI_FLASH_API_ENABLED", "MOONSHOT_PRODUCT_API_KEY",
        ):
            os.environ.pop(k, None)

        self.admin = psycopg.connect(_BASE_DSN, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        if not (isinstance(actual_db, str) and actual_db.endswith("_test")):
            self.admin.close()
            raise AssertionError("connected database is not a _test database")
        self.schema = f"{SCHEMA_PREFIX}{uuid.uuid4().hex}"
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.dsn = dsn_for_schema(_BASE_DSN, self.schema)
        self._client = None
        try:
            with db.connect(self.dsn) as conn:
                cur = conn.execute("SELECT current_schema() AS s, current_database() AS d").fetchone()
                self.assertEqual(cur["s"], self.schema)
                self.assertTrue(cur["d"].endswith("_test"))
            run_migrations(self.dsn)
            self._client = TestClient(create_app(self.dsn))
            self._client.__enter__()
        except Exception:
            self._drop_schema()
            self.admin.close()
            raise

    def tearDown(self):
        if self._client is not None:
            self._client.close()
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._drop_schema()
        self.admin.close()

    def _drop_schema(self):
        if not self.schema.startswith(SCHEMA_PREFIX):
            raise AssertionError("refusing to drop unexpected schema")
        self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))

    def _qall(self, query: str, params: tuple = ()) -> list[dict]:
        with db.connect(self.dsn) as conn:
            return list(conn.execute(query, params).fetchall())

    def _qone(self, query: str, params: tuple = ()) -> dict | None:
        rows = self._qall(query, params)
        return rows[0] if rows else None

    def _exec(self, query: str, params: tuple = ()) -> None:
        with db.connect(self.dsn) as conn:
            conn.execute(query, params)

    def _new_user(self) -> dict[str, str]:
        with db.connect(self.dsn) as conn:
            _, token = domain.create_user(conn)
        return {"Authorization": f"Bearer {token}"}

    def _create_goal(self, headers: dict, event_id: str | None = None, text: str = "理解目标词概率变化与损失"):
        return self._client.post(
            "/v1/goals",
            json={"event_id": event_id or f"e-{uuid.uuid4().hex}", "text": text},
            headers=headers,
        )

    def _snap(self, headers: dict, goal_id: str) -> dict:
        r = self._client.get(f"/v1/goals/{goal_id}", headers=headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _post_ask(self, headers: dict, goal_id: str, rev: int, text: str = "为什么？", task_id=None, task_version=None, event_id=None):
        body = {
            "event_id": event_id or f"e-{uuid.uuid4().hex}",
            "type": "ask",
            "expected_learning_revision": rev,
            "payload": {"text": text},
        }
        if task_id is not None:
            body["task_id"] = task_id
        if task_version is not None:
            body["task_version"] = task_version
        return self._client.post(f"/v1/goals/{goal_id}/events", json=body, headers=headers), body["event_id"]

    def _set_live_env(self, provider="deepseek", tier="offpeak", ttl="5m"):
        os.environ["LEARNING_MODE"] = "live"
        for key, val in (("LEARNING_PROVIDER", provider), ("LEARNING_DEEPSEEK_TIER", tier), ("LEARNING_KIMI_CACHE_TTL", ttl)):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def _worker_env(self, with_key: bool = True, provider: str = "deepseek") -> dict:
        env = {
            "LEARNING_MODE": "live",
            "LEARNING_PROVIDER": provider,
            "LEARNING_DEEPSEEK_TIER": "offpeak",
            "LEARNING_KIMI_CACHE_TTL": "5m",
        }
        if with_key:
            env["DEEPSEEK_API_KEY"] = "sk-test-FAKE-DS-BOUNDARY-KEY"
            env["MOONSHOT_PRODUCT_API_KEY"] = "sk-test-FAKE-KM-PRODUCT-BOUNDARY-KEY"
            env["MOONSHOT_API_KEY"] = "sk-test-FAKE-KM-LEGACY-BOUNDARY-KEY"
            env["KIMI_FLASH_API_ENABLED"] = "1"
        return env

    def _live_goal_with_current_task(self, headers: dict, provider: str = "deepseek", text: str = "先讲解") -> tuple[str, dict]:
        self._set_live_env(
            provider=provider,
            tier="offpeak" if provider == "deepseek" else None,
            ttl="5m",
        )
        r = self._create_goal(headers)
        self.assertEqual(r.status_code, 202, r.text)
        goal_id = r.json()["goal_id"]
        transport = FakeTransport()
        transport.push_tutor(provider, "teach", text)
        worker.run_once(self.dsn, env=self._worker_env(with_key=True, provider=provider), transport=transport)
        self.assertEqual(len(transport.calls), 1)
        snap = self._snap(headers, goal_id)
        self.assertIsNotNone(snap["current_task"])
        return goal_id, snap

    def _assert_no_ask_side_effects(self, goal_id: str, event_id: str, prev_rev: int):
        self.assertIsNone(self._qone("SELECT 1 AS x FROM learning_events WHERE goal_id = %s AND event_id = %s", (goal_id, event_id)))
        self.assertIsNone(self._qone("SELECT 1 AS x FROM learning_help_exposures WHERE goal_id = %s AND event_id = %s", (goal_id, event_id)))
        grow = self._qone("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))
        self.assertEqual(int(grow["revision"]), prev_rev)

    def test_replay_ask_persists_exposures_without_500(self):
        os.environ.pop("LEARNING_MODE", None)
        headers = self._new_user()
        r = self._create_goal(headers)
        self.assertEqual(r.status_code, 202, r.text)
        goal_id = r.json()["goal_id"]
        worker.run_once(self.dsn, env={"LEARNING_MODE": "replay"}, transport=ExplodingTransport())
        snap = self._snap(headers, goal_id)
        ct = snap["current_task"]
        self.assertIsNotNone(ct)

        r1, eid1 = self._post_ask(headers, goal_id, snap["revision"], text="自然提问不绑题号")
        self.assertEqual(r1.status_code, 202, r1.text)
        snap = self._snap(headers, goal_id)
        r2, eid2 = self._post_ask(
            headers, goal_id, snap["revision"], text="显式当前题提问", task_id=ct["task_id"], task_version=ct["task_version"]
        )
        self.assertEqual(r2.status_code, 202, r2.text)

        for eid in (eid1, eid2):
            exp = self._qone("SELECT * FROM learning_help_exposures WHERE goal_id = %s AND event_id = %s", (goal_id, eid))
            self.assertIsNotNone(exp, f"missing exposure for {eid}")
            self.assertEqual(exp["kind"], "ask")
            self.assertEqual(exp["origin"], "ask")
            self.assertEqual(exp["delivery_status"], "delivered")
            self.assertEqual(exp["task_id"], ct["task_id"])
            self.assertEqual(int(exp["task_version"]), int(ct["task_version"]))
            self.assertEqual(exp["content_text"], k1.ASK_REPLAY_MESSAGE)
        after = self._qone("SELECT message, mode FROM learning_goals WHERE goal_id = %s", (goal_id,))
        self.assertEqual(after["mode"], "replay")
        self.assertEqual(after["message"], k1.ASK_REPLAY_MESSAGE)

    def test_live_ask_rejects_historical_version_mismatch_and_cross_owner(self):
        headers_a = self._new_user()
        goal_a, snap_a = self._live_goal_with_current_task(headers_a)
        cur = snap_a["current_task"]
        cur_id, cur_ver = cur["task_id"], int(cur["task_version"])

        owner_a = self._owner_of(goal_a)
        with db.connect(self.dsn) as conn:
            entry = k1.CATALOG[0]
            hist_id, hist_ver = domain._create_task_from_entry(conn, owner_a, goal_a, entry, "followup", source="live")

        rev = int(self._qone("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_a,))["revision"])

        r_hist, eid = self._post_ask(headers_a, goal_a, rev, task_id=hist_id, task_version=hist_ver)
        self.assertEqual(r_hist.status_code, 409, r_hist.text)
        self.assertEqual(r_hist.json()["detail"], "task_not_current")
        self._assert_no_ask_side_effects(goal_a, eid, rev)

        r_hver, eid = self._post_ask(headers_a, goal_a, rev, task_id=hist_id, task_version=hist_ver + 10)
        self.assertEqual(r_hver.status_code, 409, r_hver.text)
        self._assert_no_ask_side_effects(goal_a, eid, rev)

        r_cver, eid = self._post_ask(headers_a, goal_a, rev, task_id=cur_id, task_version=cur_ver + 1)
        self.assertEqual(r_cver.status_code, 409, r_cver.text)
        self.assertEqual(r_cver.json()["detail"], "task_version_conflict")
        self._assert_no_ask_side_effects(goal_a, eid, rev)

        self._exec("UPDATE learning_goals SET current_task_version = %s WHERE goal_id = %s", (cur_ver + 7, goal_a))
        try:
            r_desync, eid = self._post_ask(headers_a, goal_a, rev, task_id=cur_id, task_version=cur_ver)
            self.assertEqual(r_desync.status_code, 409, r_desync.text)
            self.assertEqual(r_desync.json()["detail"], "task_version_conflict")
            self._assert_no_ask_side_effects(goal_a, eid, rev)
        finally:
            self._exec("UPDATE learning_goals SET current_task_version = %s WHERE goal_id = %s", (cur_ver, goal_a))

        # Cross-goal (same owner) and cross-owner task references must be 404.
        goal_a2, snap_a2 = self._live_goal_with_current_task(headers_a, text="第二目标当前讲解")
        task_other_same_owner = snap_a2["current_task"]["task_id"]
        r_cross_goal, eid = self._post_ask(headers_a, goal_a, rev, task_id=task_other_same_owner, task_version=1)
        self.assertEqual(r_cross_goal.status_code, 404, r_cross_goal.text)
        self._assert_no_ask_side_effects(goal_a, eid, rev)

        headers_b = self._new_user()
        goal_b, snap_b = self._live_goal_with_current_task(headers_b, text="账号B当前讲解")
        task_b = snap_b["current_task"]["task_id"]
        r_cross_owner, eid = self._post_ask(headers_a, goal_a, rev, task_id=task_b, task_version=1)
        self.assertEqual(r_cross_owner.status_code, 404, r_cross_owner.text)
        self._assert_no_ask_side_effects(goal_a, eid, rev)
        self.assertIsNone(self._qone("SELECT 1 AS x FROM learning_help_exposures WHERE task_id = %s AND origin = 'ask'", (task_b,)))

        r_b_on_a, eid_b = self._post_ask(headers_b, goal_b, snap_b["revision"], task_id=cur_id, task_version=cur_ver)
        self.assertEqual(r_b_on_a.status_code, 404, r_b_on_a.text)
        self.assertIsNone(self._qone("SELECT 1 AS x FROM learning_events WHERE event_id = %s", (eid_b,)))
        self.assertIsNotNone(self._snap(headers_a, goal_a)["current_task"])
        self.assertEqual(self._qone("SELECT current_task_id FROM learning_goals WHERE goal_id = %s", (goal_a,))["current_task_id"], cur_id)

        # Explicit current task with matching version still works.
        r_ok, eid_ok = self._post_ask(headers_a, goal_a, rev, text="当前题显式提问", task_id=cur_id, task_version=cur_ver)
        self.assertEqual(r_ok.status_code, 202, r_ok.text)
        exp_ok = self._qone("SELECT * FROM learning_help_exposures WHERE event_id = %s", (eid_ok,))
        self.assertEqual(exp_ok["task_id"], cur_id)
        self.assertEqual(int(exp_ok["task_version"]), cur_ver)

        # Natural unbound ask is accepted and help lands on the current task after tutor commit.
        rev_now = int(self._qone("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_a,))["revision"])
        r_nat, eid_nat = self._post_ask(headers_a, goal_a, rev_now, text="未显式绑定的自然追问")
        self.assertEqual(r_nat.status_code, 202, r_nat.text)
        t = FakeTransport()
        t.push_tutor("deepseek", "teach", "目标概率越高，负对数损失越小。")
        worker.run_once(self.dsn, env=self._worker_env(with_key=True), transport=t)
        self.assertEqual(len(t.calls), 1)
        exp_nat = self._qone("SELECT * FROM learning_help_exposures WHERE event_id = %s", (eid_nat,))
        self.assertEqual(exp_nat["task_id"], cur_id)
        self.assertEqual(int(exp_nat["task_version"]), cur_ver)
        self.assertEqual(exp_nat["delivery_status"], "delivered")
        self.assertEqual(exp_nat["content_text"], "目标概率越高，负对数损失越小。")
        snap_after = self._snap(headers_a, goal_a)
        self.assertEqual(snap_after["current_task"]["task_id"], cur_id)
        self.assertEqual(snap_after["message"], "目标概率越高，负对数损失越小。")
        self.assertEqual(self._qone("SELECT current_task_id FROM learning_goals WHERE goal_id = %s", (goal_a2,))["current_task_id"], task_other_same_owner)
        self.assertIsNotNone(self._qone("SELECT 1 AS x FROM learning_goals WHERE goal_id = %s", (goal_b,)))

    def _owner_of(self, goal_id: str) -> str:
        return self._qone("SELECT owner_id FROM learning_goals WHERE goal_id = %s", (goal_id,))["owner_id"]

    def test_invalid_learning_mode_503_and_accepted_duplicate_wins(self):
        headers = self._new_user()
        for bad in ("shadow", "LIVE", "invalid-mode"):
            with self.subTest(mode=bad):
                os.environ["LEARNING_MODE"] = bad
                before = int(self._qone("SELECT count(*) AS n FROM learning_goals")["n"])
                r = self._create_goal(headers)
                self.assertEqual(r.status_code, 503, r.text)
                self.assertEqual(r.json()["detail"], "service_unavailable")
                after = int(self._qone("SELECT count(*) AS n FROM learning_goals")["n"])
                self.assertEqual(after, before)

        for mode, expected in ((None, "replay"), ("replay", "replay")):
            if mode is None:
                os.environ.pop("LEARNING_MODE", None)
            else:
                os.environ["LEARNING_MODE"] = mode
            r = self._create_goal(headers)
            self.assertEqual(r.status_code, 202, r.text)
            gid = r.json()["goal_id"]
            self.assertEqual(self._qone("SELECT mode FROM learning_goals WHERE goal_id = %s", (gid,))["mode"], expected)

        self._set_live_env("deepseek", "peak", "1h")
        eid = f"e-{uuid.uuid4().hex}"
        r_first = self._create_goal(headers, event_id=eid, text="幂等目标原文")
        self.assertEqual(r_first.status_code, 202, r_first.text)
        gid = r_first.json()["goal_id"]
        self.assertEqual(self._qone("SELECT mode FROM learning_goals WHERE goal_id = %s", (gid,))["mode"], "live")

        os.environ["LEARNING_MODE"] = "not-a-mode"
        os.environ["LEARNING_PROVIDER"] = "not-a-provider"
        r_dup = self._create_goal(headers, event_id=eid, text="幂等目标原文")
        self.assertEqual(r_dup.status_code, 202, r_dup.text)
        self.assertEqual(r_dup.json(), r_first.json())

        r_conflict = self._create_goal(headers, event_id=eid, text="不同目标原文")
        self.assertEqual(r_conflict.status_code, 409, r_conflict.text)
        self.assertEqual(r_conflict.json()["detail"], "event_id_conflict")
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_goals WHERE owner_id = %s", (self._owner_of(gid),))["n"]), 3)

    def test_live_create_validates_provider_tier_ttl_not_key_and_dedup_first(self):
        headers = self._new_user()
        self._set_live_env(None, None, None)

        bad_configs = [
            {},
            {"LEARNING_PROVIDER": "openai"},
            {"LEARNING_PROVIDER": "deepseek"},
            {"LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "off_peak"},
            {"LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak", "LEARNING_KIMI_CACHE_TTL": "2h"},
            {"LEARNING_PROVIDER": "kimi", "LEARNING_KIMI_CACHE_TTL": "30m"},
        ]
        for cfg in bad_configs:
            with self.subTest(cfg=cfg):
                os.environ.pop("LEARNING_PROVIDER", None)
                os.environ.pop("LEARNING_DEEPSEEK_TIER", None)
                os.environ.pop("LEARNING_KIMI_CACHE_TTL", None)
                os.environ.update(cfg)
                r = self._create_goal(headers)
                self.assertEqual(r.status_code, 503, r.text)
                self.assertEqual(r.json()["detail"], "service_unavailable")

        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_goals")["n"]), 0)
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_live_configs")["n"]), 0)
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_runs")["n"]), 0)

        # Kimi valid config without explicit ops switch: 503 distinguishable Kimi Flash unavailable,
        # even if legacy MOONSHOT_API_KEY or product key is present in API env; zero rows created.
        self._set_live_env("kimi", None, "1h")
        os.environ.pop("MOONSHOT_API_KEY", None)
        os.environ.pop("MOONSHOT_PRODUCT_API_KEY", None)
        os.environ.pop("KIMI_FLASH_API_ENABLED", None)
        os.environ.pop("DEEPSEEK_API_KEY", None)
        for extra_env in (
            {},
            {"MOONSHOT_API_KEY": "sk-test-legacy-coding-plan-only"},
            {"MOONSHOT_PRODUCT_API_KEY": "sk-test-product-key-without-switch"},
            {"KIMI_FLASH_API_ENABLED": "0", "MOONSHOT_PRODUCT_API_KEY": "sk-test-product-key"},
        ):
            with self.subTest(kimi_disabled_env=sorted(extra_env)), mock.patch.object(
                Gateway, "chat", side_effect=AssertionError("disabled create_goal must not call model")
            ):
                os.environ.update(extra_env)
                if "KIMI_FLASH_API_ENABLED" not in extra_env:
                    os.environ.pop("KIMI_FLASH_API_ENABLED", None)
                r_off = self._create_goal(headers)
                self.assertEqual(r_off.status_code, 503, r_off.text)
                self.assertEqual(r_off.json(), {"detail": "kimi_flash_unavailable"})
                for k in ("MOONSHOT_API_KEY", "MOONSHOT_PRODUCT_API_KEY", "KIMI_FLASH_API_ENABLED"):
                    os.environ.pop(k, None)
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_goals")["n"]), 0)
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_live_configs")["n"]), 0)
        self.assertEqual(int(self._qone("SELECT count(*) AS n FROM learning_runs")["n"]), 0)

        # Kimi explicitly enabled by non-secret switch only (no key in API env) -> accepted without model call.
        self._set_live_env("kimi", None, "1h")
        os.environ["KIMI_FLASH_API_ENABLED"] = "1"
        os.environ.pop("MOONSHOT_API_KEY", None)
        os.environ.pop("MOONSHOT_PRODUCT_API_KEY", None)
        with mock.patch.object(Gateway, "chat", side_effect=AssertionError("create_goal must not call model")):
            r_kimi = self._create_goal(headers)
        self.assertEqual(r_kimi.status_code, 202, r_kimi.text)
        kimi_cfg = self._qone("SELECT * FROM learning_live_configs WHERE goal_id = %s", (r_kimi.json()["goal_id"],))
        self.assertEqual(kimi_cfg["provider"], "kimi")
        self.assertIsNone(kimi_cfg["deepseek_tier"])
        self.assertEqual(kimi_cfg["kimi_cache_ttl"], "1h")
        os.environ.pop("KIMI_FLASH_API_ENABLED", None)

        # DeepSeek valid config with missing DEEPSEEK_API_KEY -> 202 at create, worker marks retryable failure.
        self._set_live_env("deepseek", "offpeak", None)
        os.environ.pop("DEEPSEEK_API_KEY", None)
        eid = f"e-{uuid.uuid4().hex}"
        with mock.patch.object(Gateway, "chat", side_effect=AssertionError("create_goal must not probe model")):
            r_ds = self._create_goal(headers, event_id=eid, text="缺key也先受理")
        self.assertEqual(r_ds.status_code, 202, r_ds.text)
        ds_goal = r_ds.json()["goal_id"]
        ds_cfg = self._qone("SELECT * FROM learning_live_configs WHERE goal_id = %s", (ds_goal,))
        self.assertEqual(ds_cfg["provider"], "deepseek")
        self.assertEqual(ds_cfg["deepseek_tier"], "offpeak")
        self.assertEqual(ds_cfg["kimi_cache_ttl"], "5m")

        t = FakeTransport()
        worker.run_once(self.dsn, env=self._worker_env(with_key=False, provider="deepseek"), transport=t)
        self.assertEqual(len(t.calls), 0)
        run_row = self._qone("SELECT * FROM learning_runs WHERE run_id = %s", (r_ds.json()["run_id"],))
        self.assertEqual(run_row["status"], "failed")
        self.assertIs(run_row["retryable"], True)
        self.assertEqual(run_row["error_code"], "live_config_error")
        snap = self._snap(headers, ds_goal)
        self.assertIsNotNone(snap["retryable_run"])
        self.assertEqual(snap["retryable_run"]["run_id"], r_ds.json()["run_id"])
        self.assertIs(snap["retryable_run"]["retryable"], True)

        # Replaying an already accepted event succeeds even though current env config is now invalid.
        os.environ["LEARNING_PROVIDER"] = "broken-provider"
        r_replay = self._create_goal(headers, event_id=eid, text="缺key也先受理")
        self.assertEqual(r_replay.status_code, 202, r_replay.text)
        self.assertEqual(r_replay.json(), r_ds.json())


if __name__ == "__main__":
    unittest.main()
