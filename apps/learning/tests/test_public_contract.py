"""Public HTTP contract tests (EventIn revision guard + snapshot latest_attempt).

Offline schema/DSN-guard tests always run. Real-PostgreSQL tests run only when
TEST_DATABASE_URL names a dedicated ``*_test`` database, each test in its own random
schema created via ``python -m learning.migrate`` and exercised through
``learning.api:app`` (FastAPI TestClient) and ``python -m learning.worker --once``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from typing import Any

import pydantic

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

from learning.schemas import EventIn, SnapshotOut  # noqa: E402

SCHEMA_PREFIX = "pc_test_"
LATEST_ATTEMPT_FIELDS = {
    "attempt_id",
    "task_id",
    "task_version",
    "text",
    "direction",
    "help_state",
    "corrected",
}


def dsn_guard_error(url: str | None) -> str | None:
    """Allow only parseable DSNs naming a ``*_test`` DB; never echo the DSN."""
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    if conninfo_to_dict is None:
        return "psycopg is not installed"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid libpq DSN or URI"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL database name must end with '_test'"
    return None


def dsn_for_schema(base_dsn: str, schema: str) -> str:
    info = conninfo_to_dict(base_dsn)
    existing = info.get("options", "")
    search_opt = f'-c search_path="{schema}"'
    opts = f"{existing} {search_opt}".strip() if existing else search_opt
    return make_conninfo(base_dsn, options=opts)


class OfflinePublicContractTests(unittest.TestCase):
    def test_dsn_guard_only_accepts_test_db_without_leaking_dsn(self):
        for good in (
            "postgresql://u:pw@127.0.0.1:55433/study_p1_test",
            "host=127.0.0.1 user=u password=pw dbname=my_contract_test",
        ):
            self.assertIsNone(dsn_guard_error(good))
        secret = "TOPSECRET_SHOULD_NOT_APPEAR_123"
        for bad in (
            None,
            "",
            "postgresql://u:pw@127.0.0.1:55433/postgres",
            f"postgresql://u:{secret}@127.0.0.1:55433/study_p1",
            "host=127.0.0.1 dbname=test_study",
            "host=127.0.0.1 dbname=_test",
            "host=127.0.0.1",
        ):
            reason = dsn_guard_error(bad)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, str(reason))

    def test_event_in_requires_strict_positive_revision(self):
        base = {
            "event_id": "e-offline-1",
            "type": "correct",
            "payload": {"attempt_id": "a-1", "reason": "guessed"},
        }
        for bad_body in (
            dict(base),
            {**base, "expected_learning_revision": None},
            {**base, "expected_learning_revision": 0},
            {**base, "expected_learning_revision": -2},
            {**base, "expected_learning_revision": True},
            {**base, "expected_learning_revision": "1"},
            {**base, "expected_learning_revision": 1.5},
        ):
            with self.subTest(body=bad_body):
                with self.assertRaises(pydantic.ValidationError):
                    EventIn.model_validate(bad_body)
        ok = EventIn.model_validate({**base, "expected_learning_revision": 3})
        self.assertEqual(ok.expected_learning_revision, 3)

    def test_snapshot_out_whitelists_latest_attempt_default_none(self):
        snap = SnapshotOut.model_validate(
            {
                "goal_id": "g-1",
                "revision": 2,
                "goal": "g",
                "status": "active",
                "current_task": None,
            }
        )
        self.assertIsNone(snap.latest_attempt)
        snap2 = SnapshotOut.model_validate(
            {
                "goal_id": "g-1",
                "revision": 3,
                "goal": "g",
                "status": "active",
                "latest_attempt": {
                    "attempt_id": "a-1",
                    "task_id": "q-1",
                    "task_version": 1,
                    "text": "原答",
                    "direction": "up",
                    "help_state": "none",
                    "corrected": False,
                    "classification": "met",
                    "private_spec": {"expected_direction": "up"},
                },
            }
        )
        dumped = snap2.model_dump()["latest_attempt"]
        self.assertEqual(set(dumped), LATEST_ATTEMPT_FIELDS)


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_GUARD_REASON = dsn_guard_error(_BASE_DSN)
_PG_READY = psycopg is not None and TestClient is not None


@unittest.skipIf(
    not _PG_READY or _GUARD_REASON is not None,
    _GUARD_REASON if _GUARD_REASON is not None else "psycopg/fastapi not installed",
)
class PublicContractPostgresTests(unittest.TestCase):
    def setUp(self):
        if _BASE_DSN is None or dsn_guard_error(_BASE_DSN) is not None:
            raise AssertionError("refusing to run without a *_test TEST_DATABASE_URL")
        from learning import db, domain
        from learning import api as learning_api

        self.db = db
        self.domain = domain
        self.learning_api = learning_api
        self._clients: list[Any] = []
        self.admin = psycopg.connect(_BASE_DSN, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        if not (isinstance(actual_db, str) and actual_db.endswith("_test")):
            self.admin.close()
            raise AssertionError("connected database is not a _test database")

        self.schema = f"{SCHEMA_PREFIX}{uuid.uuid4().hex}"
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.dsn = dsn_for_schema(_BASE_DSN, self.schema)
        with db.connect(self.dsn) as conn:
            current_schema = conn.execute("SELECT current_schema() AS s").fetchone()["s"]
        if current_schema != self.schema:
            self._drop_schema()
            raise AssertionError("schema-scoped DSN did not select the isolated schema")

        self._old_database_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.dsn
        self._run_module("learning.migrate")

    def tearDown(self):
        for client in self._clients:
            try:
                client.close()
            except Exception:
                pass
        if self._old_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = self._old_database_url
        self._drop_schema()
        self.admin.close()

    def _drop_schema(self):
        if not self.schema.startswith(SCHEMA_PREFIX):
            raise AssertionError("refusing to drop unexpected schema name")
        self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))

    def _subprocess_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["DATABASE_URL"] = self.dsn
        env["PYTHONPATH"] = str(APP_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        return env

    def _run_module(self, module: str, *args: str) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [sys.executable, "-m", module, *args],
            cwd=str(APP_DIR),
            env=self._subprocess_env(),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"{module} failed (rc={proc.returncode}): {proc.stdout}\n{proc.stderr}",
        )
        return proc

    def _worker_once(self):
        self._run_module("learning.worker", "--once")

    def _client(self, app=None):
        client = TestClient(app or self.learning_api.app)
        client.__enter__()
        self._clients.append(client)
        return client

    def _new_user(self) -> tuple[str, dict[str, str]]:
        with self.db.connect(self.dsn) as conn:
            uid, token = self.domain.create_user(conn)
        return uid, {"Authorization": f"Bearer {token}"}

    def _get_snapshot(self, client, headers: dict[str, str], goal_id: str) -> dict:
        resp = client.get(f"/v1/goals/{goal_id}", headers=headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _create_ready_goal(self, client, headers: dict[str, str]) -> tuple[str, dict]:
        resp = client.post(
            "/v1/goals",
            json={"event_id": f"e-{uuid.uuid4().hex}", "text": "理解损失与目标词概率变化"},
            headers=headers,
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        goal_id = resp.json()["goal_id"]
        self._worker_once()
        snap = self._get_snapshot(client, headers, goal_id)
        self.assertIsNotNone(snap["current_task"])
        self.assertIn("latest_attempt", snap)
        self.assertIsNone(snap["latest_attempt"])
        return goal_id, snap

    def test_missing_and_null_expected_revision_422_and_idempotency_first(self):
        client = self._client()
        _, headers = self._new_user()
        goal_id, snap = self._create_ready_goal(client, headers)
        rev = snap["revision"]
        task = snap["current_task"]
        body = {
            "event_id": f"e-{uuid.uuid4().hex}",
            "type": "submit",
            "task_id": task["task_id"],
            "task_version": task["task_version"],
            "payload": {"direction": "up", "text": "概率下降则损失上升", "declared_help": "none"},
        }
        url = f"/v1/goals/{goal_id}/events"

        for invalid in (
            dict(body),
            {**body, "expected_learning_revision": None},
            {**body, "expected_learning_revision": 0},
            {**body, "expected_learning_revision": True},
        ):
            with self.subTest(revision=invalid.get("expected_learning_revision", "<missing>")):
                resp = client.post(url, json=invalid, headers=headers)
                self.assertEqual(resp.status_code, 422, resp.text)

        after_invalid = self._get_snapshot(client, headers, goal_id)
        self.assertEqual(after_invalid["revision"], rev)
        self.assertIsNone(after_invalid["latest_attempt"])

        accepted = client.post(url, json={**body, "expected_learning_revision": rev}, headers=headers)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        accepted_body = accepted.json()

        replay = client.post(url, json={**body, "expected_learning_revision": rev}, headers=headers)
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.json(), accepted_body)

        stale_new = client.post(
            url,
            json={
                **body,
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": rev,
            },
            headers=headers,
        )
        self.assertEqual(stale_new.status_code, 409, stale_new.text)

    def test_unscored_submit_correct_immediately_and_visible_after_restart(self):
        client = self._client()
        uid, headers = self._new_user()
        goal_id, snap = self._create_ready_goal(client, headers)
        task = snap["current_task"]
        answer_text = "未评分原答：概率从低变高，损失应变小（猜的）"

        submit_resp = client.post(
            f"/v1/goals/{goal_id}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap["revision"],
                "type": "submit",
                "task_id": task["task_id"],
                "task_version": task["task_version"],
                "payload": {"direction": "up", "text": answer_text, "declared_help": "none"},
            },
            headers=headers,
        )
        self.assertEqual(submit_resp.status_code, 202, submit_resp.text)
        submit_run_id = submit_resp.json()["run_id"]

        pre_snap = self._get_snapshot(client, headers, goal_id)
        self.assertIn(submit_run_id, [r["run_id"] for r in pre_snap["pending_runs"]])
        latest = pre_snap.get("latest_attempt")
        self.assertIsNotNone(latest)
        self.assertEqual(set(latest), LATEST_ATTEMPT_FIELDS)
        self.assertTrue(isinstance(latest["attempt_id"], str) and latest["attempt_id"])
        self.assertEqual(latest["task_id"], task["task_id"])
        self.assertEqual(latest["task_version"], task["task_version"])
        self.assertEqual(latest["text"], answer_text)
        self.assertEqual(latest["direction"], "up")
        self.assertIsInstance(latest["help_state"], str)
        self.assertIs(latest["corrected"], False)
        with self.db.connect(self.dsn) as conn:
            assessed = conn.execute(
                "SELECT COUNT(*) AS n FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s",
                (uid, latest["attempt_id"]),
            ).fetchone()["n"]
        self.assertEqual(assessed, 0, "precondition failed: attempt already assessed")

        correct_resp = client.post(
            f"/v1/goals/{goal_id}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": pre_snap["revision"],
                "type": "correct",
                "payload": {"attempt_id": latest["attempt_id"], "reason": "guessed"},
            },
            headers=headers,
        )
        self.assertEqual(correct_resp.status_code, 202, correct_resp.text)
        self.assertIn("run_id", correct_resp.json())

        post_correct = self._get_snapshot(client, headers, goal_id)
        self.assertEqual(post_correct["latest_attempt"]["attempt_id"], latest["attempt_id"])
        self.assertIs(post_correct["latest_attempt"]["corrected"], True)

        client.close()
        self._clients.remove(client)
        self._worker_once()
        from learning.api import create_app

        restarted_app = create_app(database_url=self.dsn)
        restarted_client = self._client(restarted_app)
        after_restart = self._get_snapshot(restarted_client, headers, goal_id)
        after_latest = after_restart["latest_attempt"]
        self.assertIsNotNone(after_latest)
        self.assertEqual(set(after_latest), LATEST_ATTEMPT_FIELDS)
        self.assertEqual(after_latest["attempt_id"], latest["attempt_id"])
        self.assertEqual(after_latest["text"], answer_text)
        self.assertEqual(after_latest["task_id"], task["task_id"])
        self.assertEqual(after_latest["task_version"], task["task_version"])
        self.assertIs(after_latest["corrected"], True)

    def test_cross_account_cannot_read_or_correct_and_latest_attempt_owner_filtered(self):
        client = self._client()
        _, headers_a = self._new_user()
        _, headers_b = self._new_user()
        goal_a, snap_a = self._create_ready_goal(client, headers_a)
        task_a = snap_a["current_task"]
        text_a = "账号A的原答CANARY_不得跨账号泄露"

        resp_a = client.post(
            f"/v1/goals/{goal_a}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap_a["revision"],
                "type": "submit",
                "task_id": task_a["task_id"],
                "task_version": task_a["task_version"],
                "payload": {"direction": "down", "text": text_a},
            },
            headers=headers_a,
        )
        self.assertEqual(resp_a.status_code, 202, resp_a.text)
        snap_a = self._get_snapshot(client, headers_a, goal_a)
        attempt_a = snap_a["latest_attempt"]["attempt_id"]

        read_b = client.get(f"/v1/goals/{goal_a}", headers=headers_b)
        self.assertEqual(read_b.status_code, 404, read_b.text)
        self.assertNotIn(text_a, read_b.text)
        self.assertNotIn(attempt_a, read_b.text)

        steal_on_a = client.post(
            f"/v1/goals/{goal_a}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap_a["revision"],
                "type": "correct",
                "payload": {"attempt_id": attempt_a, "reason": "guessed"},
            },
            headers=headers_b,
        )
        self.assertEqual(steal_on_a.status_code, 404, steal_on_a.text)

        goal_b, snap_b = self._create_ready_goal(client, headers_b)
        steal_on_b_goal = client.post(
            f"/v1/goals/{goal_b}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap_b["revision"],
                "type": "correct",
                "payload": {"attempt_id": attempt_a, "reason": "guessed"},
            },
            headers=headers_b,
        )
        self.assertEqual(steal_on_b_goal.status_code, 404, steal_on_b_goal.text)

        snap_b_ready = self._get_snapshot(client, headers_b, goal_b)
        task_b = snap_b_ready["current_task"]
        text_b = "账号B自己的原答"
        submit_b = client.post(
            f"/v1/goals/{goal_b}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap_b_ready["revision"],
                "type": "submit",
                "task_id": task_b["task_id"],
                "task_version": task_b["task_version"],
                "payload": {"direction": "up", "text": text_b},
            },
            headers=headers_b,
        )
        self.assertEqual(submit_b.status_code, 202, submit_b.text)

        snap_b_after = self._get_snapshot(client, headers_b, goal_b)
        self.assertEqual(snap_b_after["latest_attempt"]["text"], text_b)
        self.assertNotEqual(snap_b_after["latest_attempt"]["attempt_id"], attempt_a)

        snap_a_after = self._get_snapshot(client, headers_a, goal_a)
        self.assertEqual(snap_a_after["latest_attempt"]["attempt_id"], attempt_a)
        self.assertEqual(snap_a_after["latest_attempt"]["text"], text_a)
        self.assertIs(snap_a_after["latest_attempt"]["corrected"], False)

    def _submit_answer(self, client, headers: dict[str, str], goal_id: str, snap: dict, text: str, direction: str) -> dict:
        task = snap["current_task"]
        resp = client.post(
            f"/v1/goals/{goal_id}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap["revision"],
                "type": "submit",
                "task_id": task["task_id"],
                "task_version": task["task_version"],
                "payload": {"direction": direction, "text": text, "declared_help": "none"},
            },
            headers=headers,
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        return resp.json()

    def _assert_latest_matches(self, latest: dict, *, attempt_id: str, task_id: str, task_version: int, text: str, direction: str):
        self.assertIsNotNone(latest)
        self.assertEqual(set(latest), LATEST_ATTEMPT_FIELDS)
        self.assertEqual(latest["attempt_id"], attempt_id)
        self.assertEqual(latest["task_id"], task_id)
        self.assertEqual(latest["task_version"], task_version)
        self.assertEqual(latest["text"], text)
        self.assertEqual(latest["direction"], direction)
        self.assertIsInstance(latest["help_state"], str)
        self.assertIs(latest["corrected"], False)

    def test_latest_attempt_two_submits_same_and_reversed_created_at(self):
        from datetime import datetime

        client = self._client()
        uid, headers = self._new_user()
        goal_id, snap = self._create_ready_goal(client, headers)
        task_id = snap["current_task"]["task_id"]
        task_ver = snap["current_task"]["task_version"]
        text1 = "同任务第一次原答：概率下降损失上升"
        text2 = "同任务第二次原答：真正最新接受的原答"

        self._submit_answer(client, headers, goal_id, snap, text1, "up")
        snap1 = self._get_snapshot(client, headers, goal_id)
        self.assertEqual(snap1["latest_attempt"]["text"], text1)
        self._submit_answer(client, headers, goal_id, snap1, text2, "down")

        with self.db.connect(self.dsn) as conn:
            rows = conn.execute(
                "SELECT a.attempt_id, a.event_id, a.text, e.accepted_revision "
                "FROM learning_attempts a "
                "JOIN learning_events e ON e.owner_id = a.owner_id AND e.goal_id = a.goal_id AND e.event_id = a.event_id "
                "WHERE a.owner_id = %s AND a.goal_id = %s",
                (uid, goal_id),
            ).fetchall()
        self.assertEqual(len(rows), 2)
        by_text = {r["text"]: r for r in rows}
        r1, r2 = by_text[text1], by_text[text2]
        self.assertLess(int(r1["accepted_revision"]), int(r2["accepted_revision"]))

        t_same = datetime.fromisoformat("2026-03-01T08:00:00+00:00")
        with self.db.transaction(self.dsn) as conn:
            conn.execute(
                "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND goal_id = %s",
                (t_same, uid, goal_id),
            )
            conn.execute(
                "UPDATE learning_events SET created_at = %s WHERE owner_id = %s AND goal_id = %s",
                (t_same, uid, goal_id),
            )
        self._assert_latest_matches(
            self._get_snapshot(client, headers, goal_id)["latest_attempt"],
            attempt_id=r2["attempt_id"],
            task_id=task_id,
            task_version=task_ver,
            text=text2,
            direction="down",
        )

        with self.db.transaction(self.dsn) as conn:
            for aid, eid, ts in (
                (r1["attempt_id"], r1["event_id"], datetime.fromisoformat("2026-03-09T08:00:00+00:00")),
                (r2["attempt_id"], r2["event_id"], datetime.fromisoformat("2026-03-02T08:00:00+00:00")),
            ):
                conn.execute(
                    "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND attempt_id = %s",
                    (ts, uid, aid),
                )
                conn.execute(
                    "UPDATE learning_events SET created_at = %s WHERE owner_id = %s AND event_id = %s",
                    (ts, uid, eid),
                )
        self._assert_latest_matches(
            self._get_snapshot(client, headers, goal_id)["latest_attempt"],
            attempt_id=r2["attempt_id"],
            task_id=task_id,
            task_version=task_ver,
            text=text2,
            direction="down",
        )
        with self.db.connect(self.dsn) as conn:
            kept = conn.execute(
                "SELECT text FROM learning_attempts WHERE owner_id = %s AND attempt_id = %s",
                (uid, r1["attempt_id"]),
            ).fetchone()
        self.assertEqual(kept["text"], text1)

    def test_latest_attempt_across_tasks_uses_accepted_revision(self):
        client = self._client()
        uid, headers = self._new_user()
        goal_id, snap = self._create_ready_goal(client, headers)
        text1 = "任务一原答：需要更正的旧方向"
        text2 = "跨任务新题原答：按已接受revision最新"

        self._submit_answer(client, headers, goal_id, snap, text1, "down")
        snap1 = self._get_snapshot(client, headers, goal_id)
        first = snap1["latest_attempt"]
        task_a_id = first["task_id"]

        corr = client.post(
            f"/v1/goals/{goal_id}/events",
            json={
                "event_id": f"e-{uuid.uuid4().hex}",
                "expected_learning_revision": snap1["revision"],
                "type": "correct",
                "payload": {"attempt_id": first["attempt_id"], "reason": "guessed"},
            },
            headers=headers,
        )
        self.assertEqual(corr.status_code, 202, corr.text)
        snap2 = self._get_snapshot(client, headers, goal_id)
        task_b = snap2["current_task"]
        self.assertIsNotNone(task_b)
        self.assertNotEqual(task_b["task_id"], task_a_id)

        self._submit_answer(client, headers, goal_id, snap2, text2, "up")
        snap3 = self._get_snapshot(client, headers, goal_id)
        second = snap3["latest_attempt"]
        self.assertEqual(second["task_id"], task_b["task_id"])
        self.assertEqual(second["text"], text2)

        from datetime import datetime

        with self.db.transaction(self.dsn) as conn:
            t_same = datetime.fromisoformat("2026-04-01T00:00:00+00:00")
            conn.execute(
                "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND goal_id = %s",
                (t_same, uid, goal_id),
            )
            conn.execute(
                "UPDATE learning_events SET created_at = %s WHERE owner_id = %s AND goal_id = %s",
                (t_same, uid, goal_id),
            )
        self._assert_latest_matches(
            self._get_snapshot(client, headers, goal_id)["latest_attempt"],
            attempt_id=second["attempt_id"],
            task_id=task_b["task_id"],
            task_version=int(task_b["task_version"]),
            text=text2,
            direction="up",
        )

        with self.db.transaction(self.dsn) as conn:
            for aid, ts in (
                (first["attempt_id"], datetime.fromisoformat("2026-04-20T00:00:00+00:00")),
                (second["attempt_id"], datetime.fromisoformat("2026-04-02T00:00:00+00:00")),
            ):
                conn.execute(
                    "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND attempt_id = %s",
                    (ts, uid, aid),
                )
                conn.execute(
                    "UPDATE learning_events SET created_at = %s WHERE owner_id = %s "
                    "AND event_id = (SELECT event_id FROM learning_attempts WHERE owner_id = %s AND attempt_id = %s)",
                    (ts, uid, uid, aid),
                )
        self._assert_latest_matches(
            self._get_snapshot(client, headers, goal_id)["latest_attempt"],
            attempt_id=second["attempt_id"],
            task_id=task_b["task_id"],
            task_version=int(task_b["task_version"]),
            text=text2,
            direction="up",
        )
        with self.db.connect(self.dsn) as conn:
            via_domain = self.domain.get_snapshot(conn, uid, goal_id)["latest_attempt"]
        self.assertEqual(via_domain["attempt_id"], second["attempt_id"])


if __name__ == "__main__":
    unittest.main()
