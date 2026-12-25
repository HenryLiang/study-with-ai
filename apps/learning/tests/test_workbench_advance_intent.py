"""Regression tests for explicit next/recheck intent on ask (Issues #2, #3, #4, #8).

Uses real PostgreSQL temp schemas + HTTP TestClient + real worker with in-memory FakeTransport.
Zero sockets to model providers, fake keys only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from pydantic import ValidationError  # noqa: E402

from learning.schemas import EventIn  # noqa: E402

SCHEMA_PREFIX = "wbrev_"
SCHEMA_RE = re.compile(r"^wbrev_[0-9a-f]{16}$")
FAKE_DS_KEY = "sk-test-FAKE-WBREV-DS-KEY"
FAKE_ENV_DS = {"DEEPSEEK_API_KEY": FAKE_DS_KEY}

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
except ImportError:
    psycopg = None


def dsn_guard_error(url: str | None) -> str | None:
    if psycopg is None:
        return "psycopg not installed"
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL invalid DSN"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL dbname must end with '_test'"
    return None


def schema_dsn(base_dsn: str, schema: str) -> str:
    info = conninfo_to_dict(base_dsn)
    prev = info.get("options") or ""
    opt = f'-c search_path="{schema}"'
    opts = f"{prev} {opt}".strip() if prev else opt
    return make_conninfo(base_dsn, options=opts)


class AskIntentSchemaTests(unittest.TestCase):
    def _base(self, payload: dict) -> dict:
        return {
            "event_id": "ev-intent-1",
            "type": "ask",
            "expected_learning_revision": 2,
            "task_id": "q-1",
            "task_version": 1,
            "payload": payload,
        }

    def test_accepts_explicit_intents_and_default_chat(self):
        for intent in (None, "advance", "recheck"):
            payload = {"text": "请出一道新的 K1 题检验我。"}
            if intent is not None:
                payload["intent"] = intent
            ev = EventIn.model_validate(self._base(payload))
            self.assertEqual(ev.type, "ask")

    def test_rejects_invalid_intent_and_unknown_payload_keys_and_change_goal_intent(self):
        for bad_payload in (
            {"text": "hi", "intent": "chat"},
            {"text": "hi", "intent": "unknown_intent"},
            {"text": "hi", "rogue": 1},
            {"text": ""},
        ):
            with self.assertRaises(ValidationError):
                EventIn.model_validate(self._base(bad_payload))
        with self.assertRaises(ValidationError):
            EventIn.model_validate(
                {
                    "event_id": "ev-cg",
                    "type": "change_goal",
                    "expected_learning_revision": 2,
                    "payload": {"text": "改目标", "intent": "recheck"},
                }
            )


class NoModelAllowedTransport:
    def send(self, request):
        raise AssertionError(f"model transport must not be called: {request}")


class _ScriptedLiveTransport:
    def __init__(self):
        from llm_gateway import HttpResponse

        self._http_response_cls = HttpResponse
        self.requests = []
        self.assess_script: list[dict] = []
        self.tutor_script: list[dict] = []

    def send(self, request):
        self.requests.append(request)
        user_msg = json.loads(request.payload["messages"][1]["content"])
        if "answer" in user_msg:
            item = self.assess_script.pop(0) if self.assess_script else {"result": "met", "quote": "概率"}
        else:
            item = self.tutor_script.pop(0) if self.tutor_script else {"action": "assess", "explanation": None}
        content = json.dumps(item, ensure_ascii=False)
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 100,
        }
        return self._http_response_cls(
            status_code=200,
            body={
                "id": f"fake-wbrev-{len(self.requests)}",
                "object": "chat.completion",
                "created": 1760000000,
                "model": request.payload["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": usage,
            },
        )


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_GUARD_REASON = dsn_guard_error(_BASE_DSN)


@unittest.skipIf(_GUARD_REASON is not None, _GUARD_REASON or "guarded out")
class WorkbenchAdvanceIntentPostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient
        from learning import migrate
        from learning.api import create_app

        assert _BASE_DSN is not None
        self._TestClient = TestClient
        self.admin = psycopg.connect(_BASE_DSN, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        self.assertTrue(actual_db.endswith("_test"))
        self.schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.dsn = schema_dsn(_BASE_DSN, self.schema)
        migrate.run_migrations(self.dsn)
        self.app = create_app(database_url=self.dsn)
        self.clients: list = []

    def tearDown(self) -> None:
        for c in self.clients:
            try:
                c.close()
            except Exception:
                pass
        try:
            if SCHEMA_RE.match(self.schema):
                self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.admin.close()

    def client(self):
        c = self._TestClient(self.app)
        c.__enter__()
        self.clients.append(c)
        return c

    def make_user(self, client) -> str:
        from learning import db, domain

        with db.connect(self.dsn) as conn:
            _, token = domain.create_user(conn)
        return token

    def auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def q(self, query: str, params: tuple = ()) -> list[dict]:
        from learning import db

        with db.connect(self.dsn) as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def run_replay_worker(self):
        from learning import worker

        return worker.run_once(self.dsn, lease_seconds=30.0, transport=NoModelAllowedTransport(), env={"LEARNING_MODE": "replay"})

    def run_live_worker(self, transport):
        from learning import worker

        env = {
            **FAKE_ENV_DS,
            "LEARNING_MODE": "live",
            "LEARNING_PROVIDER": "deepseek",
            "LEARNING_DEEPSEEK_TIER": "offpeak",
        }
        return worker.run_once(self.dsn, lease_seconds=30.0, transport=transport, env=env)

    def create_goal(self, client, token: str, eid: str, mode: str) -> tuple[str, dict]:
        env = {"LEARNING_MODE": mode}
        if mode == "live":
            env.update({"LEARNING_PROVIDER": "deepseek", "LEARNING_DEEPSEEK_TIER": "offpeak"})
        with mock.patch.dict(os.environ, env, clear=False):
            for k in ("LEARNING_PROVIDER", "LEARNING_DEEPSEEK_TIER"):
                if k not in env:
                    os.environ.pop(k, None)
            r = client.post("/v1/goals", json={"event_id": eid, "text": "K1 工作台回归目标"}, headers=self.auth(token))
        self.assertEqual(r.status_code, 202, r.text)
        body = r.json()
        gid = body["goal_id"]
        return gid, body

    def snap(self, client, token: str, gid: str) -> dict:
        r = client.get(f"/v1/goals/{gid}", headers=self.auth(token))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post_event(self, client, token: str, gid: str, body: dict, expected: int = 202) -> dict:
        r = client.post(f"/v1/goals/{gid}/events", json=body, headers=self.auth(token))
        self.assertEqual(r.status_code, expected, r.text[:300])
        return r.json()

    def expected_direction(self, task_id: str) -> str:
        rows = self.q("SELECT private_spec->>'expected_direction' AS d FROM learning_tasks WHERE task_id = %s", (task_id,))
        return rows[0]["d"]

    def submit_event(self, client, token, gid, s, direction, text, declared="none", eid=None):
        t = s["current_task"]
        return self.post_event(
            client,
            token,
            gid,
            {
                "event_id": eid or f"sub-{uuid.uuid4().hex[:10]}",
                "type": "submit",
                "expected_learning_revision": s["revision"],
                "task_id": t["task_id"],
                "task_version": t["task_version"],
                "payload": {"direction": direction, "text": text, "declared_help": declared},
            },
        )

    def test_replay_recheck_intent_switches_to_clean_recheck_without_help_exposure(self):
        client = self.client()
        token = self.make_user(client)
        gid, _ = self.create_goal(client, token, f"g-{uuid.uuid4().hex[:8]}", "replay")
        self.run_replay_worker()
        s0 = self.snap(client, token, gid)
        t1 = s0["current_task"]["task_id"]
        d = self.expected_direction(t1)
        wrong = "up" if d == "down" else "down"

        self.submit_event(client, token, gid, s0, wrong, "第一次方向错误的部分达到理由")
        self.run_replay_worker()
        sp = self.snap(client, token, gid)
        self.assertEqual(sp["progress"][0]["state"], "partial")
        self.assertEqual(sp["current_task"]["task_id"], t1)

        body = {
            "event_id": f"ask-recheck-{uuid.uuid4().hex[:8]}",
            "type": "ask",
            "expected_learning_revision": sp["revision"],
            "task_id": sp["current_task"]["task_id"],
            "task_version": sp["current_task"]["task_version"],
            "payload": {"text": "请出一道新的 K1 复核题检验我。", "intent": "recheck"},
        }
        r1 = self.post_event(client, token, gid, body)
        # Idempotent replay of same event_id & body returns same run
        r1_dup = self.post_event(client, token, gid, body)
        self.assertEqual(r1["run_id"], r1_dup["run_id"])

        self.run_replay_worker()
        s1 = self.snap(client, token, gid)
        nt = s1["current_task"]
        self.assertNotEqual(nt["task_id"], t1)
        self.assertEqual(nt["purpose"], "recheck")
        self.assertEqual(nt["help_state"], "none")
        self.assertEqual(nt["helps"], [])
        self.assertEqual(nt["draft"], "")
        self.assertEqual(nt["draft_revision"], 0)
        exp_cnt = self.q("SELECT count(*) AS n FROM learning_help_exposures WHERE goal_id = %s", (gid,))[0]["n"]
        self.assertEqual(exp_cnt, 0)
        task_count = self.q("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (gid,))[0]["n"]
        self.assertEqual(task_count, 2)

        # Reusing same event_id with changed intent -> 409 event_id_conflict
        clash = dict(body, payload={"text": body["payload"]["text"], "intent": "advance"})
        self.post_event(client, token, gid, clash, expected=409)

        # Submit on the new recheck task: help_state none, novel/first clean, replay pending (not polluted review/assisted)
        d_new = self.expected_direction(nt["task_id"])
        self.submit_event(client, token, gid, s1, d_new, "新题独立判断理由：概率上升损失下降")
        self.run_replay_worker()
        rows = self.q(
            "SELECT help_state, is_first, novel FROM learning_attempts WHERE task_id = %s ORDER BY seq DESC LIMIT 1",
            (nt["task_id"],),
        )
        self.assertEqual(rows[0]["help_state"], "none")
        self.assertTrue(rows[0]["is_first"])
        self.assertTrue(rows[0]["novel"])
        s2 = self.snap(client, token, gid)
        self.assertNotIn(s2["progress"][0]["state"], ("independent", "assisted", "review"))

    def test_replay_advance_intent_and_pending_navigation_no_exposure(self):
        client = self.client()
        token = self.make_user(client)
        gid, _ = self.create_goal(client, token, f"g-{uuid.uuid4().hex[:8]}", "replay")
        self.run_replay_worker()
        s0 = self.snap(client, token, gid)
        d = self.expected_direction(s0["current_task"]["task_id"])
        self.submit_event(client, token, gid, s0, d, "方向判断正确，理由按回放待核")
        self.run_replay_worker()
        sp = self.snap(client, token, gid)
        self.assertEqual(sp["progress"][0]["state"], "pending")
        t_old = sp["current_task"]["task_id"]

        # pending unified primary uses recheck intent
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"ask-adv-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": sp["revision"],
                "payload": {"text": "继续下一题/复核题", "intent": "recheck"},
            },
        )
        self.run_replay_worker()
        s1 = self.snap(client, token, gid)
        self.assertNotEqual(s1["current_task"]["task_id"], t_old)
        self.assertEqual(s1["current_task"]["purpose"], "recheck")
        self.assertEqual(s1["current_task"]["help_state"], "none")

        # explicit advance intent -> followup purpose, still zero help exposure
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"ask-adv2-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": s1["revision"],
                "payload": {"text": "换一道新题", "intent": "advance"},
            },
        )
        self.run_replay_worker()
        s2 = self.snap(client, token, gid)
        self.assertEqual(s2["current_task"]["purpose"], "followup")
        self.assertEqual(s2["current_task"]["help_state"], "none")
        self.assertEqual(self.q("SELECT count(*) AS n FROM learning_help_exposures WHERE goal_id = %s", (gid,))[0]["n"], 0)

        # Plain chat ask without intent keeps legacy replay help-exposure behavior
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"ask-chat-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": s2["revision"],
                "payload": {"text": "为什么概率升高损失反而变小？"},
            },
        )
        self.run_replay_worker()
        s_chat = self.snap(client, token, gid)
        self.assertNotEqual(s_chat["current_task"]["help_state"], "none")

    def test_live_recheck_intent_consistent_purpose_zero_model_calls_zero_exposure(self):
        env_live = {
            "LEARNING_MODE": "live",
            "LEARNING_PROVIDER": "deepseek",
            "LEARNING_DEEPSEEK_TIER": "offpeak",
        }
        cases = [
            ("assisted", "assisted", True, "correct", "none", {"result": "met", "quote": "概率上升损失下降"}),
            ("partial", "partial", False, "wrong", "none", {"result": "unmet", "quote": None}),
            ("review", "review", False, "correct", "guessed", {"result": "met", "quote": "概率上升损失下降"}),
            ("pending", "pending", False, "correct", "none", {"result": "unclear", "quote": None}),
        ]
        for name, expected_state, use_hint, dir_pref, declared, assess_out in cases:
            with self.subTest(case=name):
                client = self.client()
                token = self.make_user(client)
                transport = _ScriptedLiveTransport()
                transport.tutor_script.append({"action": "assess", "explanation": None})
                gid, _ = self.create_goal(client, token, f"g-{name}-{uuid.uuid4().hex[:8]}", "live")
                self.run_live_worker(transport)
                s0 = self.snap(client, token, gid)
                t1 = s0["current_task"]["task_id"]

                if use_hint:
                    self.post_event(
                        client,
                        token,
                        gid,
                        {
                            "event_id": f"help-{uuid.uuid4().hex[:8]}",
                            "type": "help",
                            "expected_learning_revision": s0["revision"],
                            "task_id": t1,
                            "task_version": s0["current_task"]["task_version"],
                            "payload": {"kind": "hint"},
                        },
                    )
                    self.run_live_worker(transport)
                    s0 = self.snap(client, token, gid)

                t = s0["current_task"]
                actual_d = self.expected_direction(t["task_id"])
                direction = actual_d if dir_pref == "correct" else ("up" if actual_d == "down" else "down")
                answer_text = "概率上升损失下降，交叉熵负对数关系明确。"
                if declared != "none":
                    body = {
                        "event_id": f"sub-{uuid.uuid4().hex[:8]}",
                        "type": "submit",
                        "expected_learning_revision": s0["revision"],
                        "task_id": t["task_id"],
                        "task_version": t["task_version"],
                        "payload": {"direction": direction, "text": answer_text, "declared_help": declared},
                    }
                    self.post_event(client, token, gid, body)
                else:
                    self.submit_event(client, token, gid, s0, direction, answer_text, declared)

                transport.assess_script.append(assess_out)
                transport.tutor_script.append({"action": "teach", "explanation": "导师讲解：请对照负对数公式理解方向与理由。"})
                self.run_live_worker(transport)
                sr = self.snap(client, token, gid)
                self.assertEqual(sr["progress"][0]["state"], expected_state, (name, sr["progress"]))
                self.assertEqual(sr["current_task"]["task_id"], t1, f"{name}: precondition expects same task before recheck click")

                req_before = len(transport.requests)
                ledger_before = self.q("SELECT count(*) AS n FROM llm_attempts")[0]["n"]
                exp_before = self.q("SELECT count(*) AS n FROM learning_help_exposures WHERE goal_id = %s", (gid,))[0]["n"]

                self.post_event(
                    client,
                    token,
                    gid,
                    {
                        "event_id": f"recheck-{uuid.uuid4().hex[:8]}",
                        "type": "ask",
                        "expected_learning_revision": sr["revision"],
                        "task_id": sr["current_task"]["task_id"],
                        "task_version": sr["current_task"]["task_version"],
                        "payload": {"text": "请出一道新的 K1 复核题检验我。", "intent": "recheck"},
                    },
                )
                self.run_live_worker(transport)
                s_after = self.snap(client, token, gid)
                nt = s_after["current_task"]
                self.assertIsNotNone(nt)
                self.assertNotEqual(nt["task_id"], t1)
                self.assertEqual(nt["purpose"], "recheck", f"{name} must get recheck task, got {nt['purpose']}")
                self.assertEqual(nt["help_state"], "none")
                self.assertEqual(nt["helps"], [])
                self.assertEqual(len(transport.requests), req_before, "explicit recheck task switch makes zero model calls")
                self.assertEqual(self.q("SELECT count(*) AS n FROM llm_attempts")[0]["n"], ledger_before)
                self.assertEqual(
                    self.q("SELECT count(*) AS n FROM learning_help_exposures WHERE goal_id = %s", (gid,))[0]["n"],
                    exp_before,
                    "explicit recheck switch must not add ask help exposure",
                )

    def test_live_advance_intent_followup_and_guards_and_exhaustion(self):
        client = self.client()
        token = self.make_user(client)
        transport = _ScriptedLiveTransport()
        transport.tutor_script.append({"action": "assess", "explanation": None})
        gid, _ = self.create_goal(client, token, f"g-adv-{uuid.uuid4().hex[:8]}", "live")
        self.run_live_worker(transport)
        s0 = self.snap(client, token, gid)
        d = self.expected_direction(s0["current_task"]["task_id"])

        # pause -> explicit recheck rejected 409 goal_not_active, no exposure
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"pause-{uuid.uuid4().hex[:8]}",
                "type": "pause",
                "expected_learning_revision": s0["revision"],
                "payload": {},
            },
        )
        self.run_live_worker(transport)
        sp = self.snap(client, token, gid)
        self.assertEqual(sp["status"], "paused")
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"rec-paused-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": sp["revision"],
                "payload": {"text": "换题", "intent": "recheck"},
            },
            expected=409,
        )
        self.assertEqual(self.q("SELECT count(*) AS n FROM learning_help_exposures WHERE goal_id = %s", (gid,))[0]["n"], 0)

        # resume
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"resume-{uuid.uuid4().hex[:8]}",
                "type": "resume",
                "expected_learning_revision": sp["revision"],
                "payload": {},
            },
        )
        self.run_live_worker(transport)

        # stale revision explicit intent -> 409
        s_cur = self.snap(client, token, gid)
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"rec-stale-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": max(1, s_cur["revision"] - 1),
                "payload": {"text": "换题", "intent": "advance"},
            },
            expected=409,
        )

        # independent via submit -> teach
        s_cur = self.snap(client, token, gid)
        d = self.expected_direction(s_cur["current_task"]["task_id"])
        transport.assess_script.append({"result": "met", "quote": "概率上升损失下降"})
        transport.tutor_script.append({"action": "teach", "explanation": "独立通过，需要时可换巩固题。"})
        self.submit_event(client, token, gid, s_cur, d, "概率上升损失下降，交叉熵负对数单调递减。")
        self.run_live_worker(transport)
        si = self.snap(client, token, gid)
        self.assertEqual(si["progress"][0]["state"], "independent")
        req_before = len(transport.requests)

        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"adv-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": si["revision"],
                "task_id": si["current_task"]["task_id"],
                "task_version": si["current_task"]["task_version"],
                "payload": {"text": "请出一道新的 K1 题检验我。", "intent": "advance"},
            },
        )
        self.run_live_worker(transport)
        sa = self.snap(client, token, gid)
        self.assertEqual(sa["current_task"]["purpose"], "followup")
        self.assertEqual(sa["current_task"]["help_state"], "none")
        self.assertEqual(len(transport.requests), req_before)

        # Exhaust catalog -> explicit recheck holds review without recycling
        from learning import domain
        uid = self.q("SELECT owner_id FROM learning_goals WHERE goal_id = %s", (gid,))[0]["owner_id"]
        from learning import db
        with db.connect(self.dsn) as conn, conn.transaction():
            for entry in domain.k1.CATALOG:
                domain._create_task_from_entry(conn, uid, gid, entry, "followup", source="live")
        # Point goal current_task back to an unanswered task from catalog so submit isn't needed; recheck only needs click.
        # Switch to latest created task via goal row update is internal test fixture only:
        with db.connect(self.dsn) as conn, conn.transaction():
            last_t = conn.execute(
                "SELECT task_id, version FROM learning_tasks WHERE goal_id = %s ORDER BY created_at DESC LIMIT 1",
                (gid,),
            ).fetchone()
            conn.execute(
                "UPDATE learning_goals SET current_task_id = %s, current_task_version = %s WHERE goal_id = %s",
                (last_t["task_id"], last_t["version"], gid),
            )
        s_ex = self.snap(client, token, gid)
        self.post_event(
            client,
            token,
            gid,
            {
                "event_id": f"rec-exhaust-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": s_ex["revision"],
                "payload": {"text": "再来一道复核题", "intent": "recheck"},
            },
        )
        self.run_live_worker(transport)
        s_after_ex = self.snap(client, token, gid)
        self.assertIsNone(s_after_ex["current_task"])
        cfg = self.q("SELECT hold_reason FROM learning_live_configs WHERE goal_id = %s", (gid,))[0]
        self.assertEqual(cfg["hold_reason"], "no_unseen_variant")
        self.assertEqual(s_after_ex["progress"][0]["state"], "independent", "existing _live_progress rule keeps prior independent label")
        self.assertIn("待复核", s_after_ex["message"])

        # Cross-user cannot post intent to someone else's goal (404)
        token_b = self.make_user(client)
        self.post_event(
            client,
            token_b,
            gid,
            {
                "event_id": f"rec-other-{uuid.uuid4().hex[:8]}",
                "type": "ask",
                "expected_learning_revision": s_after_ex["revision"],
                "payload": {"text": "他人目标换题", "intent": "recheck"},
            },
            expected=404,
        )


if __name__ == "__main__":
    unittest.main()
