"""Targeted real-PostgreSQL regression tests for P1 recovery edges.

Run from apps/learning with a dedicated test database whose name ends in `_test`:

    TEST_DATABASE_URL=postgresql://.../study_p1_test \
        uv run --locked python -B -m unittest tests.test_recovery_edges -v

Live tests never run unless TEST_DATABASE_URL parses and names a `*_test` database;
after connecting they also verify `current_database()` before creating a random
per-test schema. Only that schema is migrated and dropped. No existing schema or
non-test database is touched.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
import uuid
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

try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None  # type: ignore[assignment]

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

SCHEMA_PREFIX = "rec_edge_"
SCHEMA_RE = re.compile(r"^rec_edge_[0-9a-f]{16}$")


def dsn_guard_error(url: str | None) -> str | None:
    """Return None only for a parseable libpq DSN naming a dedicated `*_test` DB. Never echoes url."""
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
        return "TEST_DATABASE_URL database name must end with '_test'"
    return None


def dsn_for_schema(base_dsn: str, schema: str) -> str:
    if make_conninfo is None or conninfo_to_dict is None:
        raise RuntimeError("psycopg is not installed")
    if not SCHEMA_RE.match(schema):
        raise ValueError("refusing unexpected schema name")
    info = conninfo_to_dict(base_dsn)
    existing = info.get("options") or ""
    search_opt = f'-c search_path="{schema}"'
    opts = f"{existing} {search_opt}".strip() if existing else search_opt
    return make_conninfo(base_dsn, options=opts)


class OfflineRecoveryGuardTests(unittest.TestCase):
    def test_dsn_guard_accepts_only_dedicated_test_db_without_leaking(self):
        secret = "RECOVERY_GUARD_SECRET_12345"
        self.assertIsNone(dsn_guard_error(f"postgresql://u:{secret}@127.0.0.1:5432/edge_test"))
        self.assertIsNone(dsn_guard_error("host=127.0.0.1 dbname='edge_test'"))
        for bad in (
            None,
            "",
            "not a dsn = =",
            f"postgresql://u:{secret}@127.0.0.1:5432/postgres",
            "host=127.0.0.1 dbname=study_p1",
            "host=127.0.0.1 dbname=_test",
            "host=127.0.0.1",
        ):
            reason = dsn_guard_error(bad)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, reason or "")

    def test_dsn_for_schema_pins_schema_and_validates_name(self):
        schema = SCHEMA_PREFIX + "0123456789abcdef"
        dsn = dsn_for_schema("host=127.0.0.1 dbname=edge_test user=u", schema)
        self.assertEqual(conninfo_to_dict(dsn)["dbname"], "edge_test")
        self.assertIn(f'search_path="{schema}"', conninfo_to_dict(dsn)["options"])
        for bad_schema in ("public", "rec_edge_bad", 'rec_edge_"x'):
            with self.assertRaises(ValueError):
                dsn_for_schema("dbname=edge_test", bad_schema)


@unittest.skipIf(
    psycopg is None or TestClient is None,
    "psycopg or fastapi.testclient is not installed",
)
class RecoveryEdgesPostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        base_dsn = os.environ.get("TEST_DATABASE_URL")
        reason = dsn_guard_error(base_dsn)
        if reason is not None or base_dsn is None:
            self.skipTest(reason or "TEST_DATABASE_URL missing")
        assert base_dsn is not None

        from learning import api as learning_api
        from learning import db, domain
        from learning.migrate import run_migrations

        self.db = db
        self.domain = domain
        self.learning_api = learning_api
        self.run_migrations = run_migrations

        self._expected_db = conninfo_to_dict(base_dsn)["dbname"]
        self.schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.dsn = dsn_for_schema(base_dsn, self.schema)
        self._admin: Any = None
        self._schema_created = False
        self._client: Any = None
        self.addCleanup(self._cleanup)

        self._admin = psycopg.connect(base_dsn, autocommit=True)
        actual_db = self._admin.execute("SELECT current_database()").fetchone()[0]
        if not (isinstance(actual_db, str) and actual_db.endswith("_test") and actual_db == self._expected_db):
            raise AssertionError("refusing to run against non-_test or mismatched current_database()")

        self._admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self._schema_created = True

        with self.db.connect(self.dsn) as conn:
            row = conn.execute("SELECT current_schema() AS s, current_database() AS d").fetchone()
        if row["s"] != self.schema or row["d"] != self._expected_db:
            raise AssertionError("schema-scoped DSN did not bind to the isolated test schema/database")

        self.run_migrations(self.dsn)
        self._client = TestClient(self.learning_api.create_app(database_url=self.dsn))
        self._client.__enter__()

        with self.db.transaction(self.dsn) as conn:
            _, token = self.domain.create_user(conn)
        self.headers = {"Authorization": f"Bearer {token}"}

    def _cleanup(self) -> None:
        if self._client is not None:
            try:
                self._client.__exit__(None, None, None)
            except Exception:
                pass
            self._client = None
        if self._admin is not None:
            try:
                if self._schema_created and SCHEMA_RE.match(self.schema):
                    actual_db = self._admin.execute("SELECT current_database()").fetchone()[0]
                    if actual_db == self._expected_db and actual_db.endswith("_test"):
                        self._admin.execute("SET lock_timeout = '10s'")
                        self._admin.execute(
                            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema))
                        )
            finally:
                self._admin.close()
                self._admin = None

    def _worker_once(self, fail_run_ids: list[str] | None = None) -> None:
        env = dict(os.environ)
        for key in (
            "LEARNING_WORKER_FAIL_RUN_IDS",
            "LEARNING_WORKER_FAIL_AFTER_ASSESS_RUN_IDS",
            "LEARNING_WORKER_CRASH_RUN_IDS",
            "LEARNING_WORKER_COMPUTE_DELAY_SECONDS",
            "LEARNING_WORKER_LEASE_SECONDS",
        ):
            env.pop(key, None)
        if fail_run_ids:
            env["LEARNING_WORKER_FAIL_RUN_IDS"] = ",".join(fail_run_ids)
        env["PYTHONPATH"] = str(APP_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "learning.worker", "--once", "--database-url", self.dsn],
            cwd=str(APP_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"learning.worker --once failed rc={proc.returncode}; stderr tail: {proc.stderr[-600:]}",
        )

    def _post_goal(self, text: str) -> dict[str, Any]:
        resp = self._client.post(
            "/v1/goals",
            json={"event_id": f"evt-create-{uuid.uuid4().hex[:12]}", "text": text},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        return resp.json()

    def _post_event(
        self,
        goal_id: str,
        event_type: str,
        expected_rev: int,
        payload: dict[str, Any] | None = None,
        event_id: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "event_id": event_id or f"evt-{event_type}-{uuid.uuid4().hex[:12]}",
            "type": event_type,
            "expected_learning_revision": expected_rev,
            "payload": payload or {},
        }
        body.update(extra)
        resp = self._client.post(
            f"/v1/goals/{goal_id}/events", json=body, headers=self.headers
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        return resp.json()

    def _snapshot(self, goal_id: str) -> dict[str, Any]:
        resp = self._client.get(f"/v1/goals/{goal_id}", headers=self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _run_status(self, goal_id: str, run_id: str) -> dict[str, Any]:
        resp = self._client.get(f"/v1/goals/{goal_id}/runs/{run_id}", headers=self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _task_count(self, goal_id: str) -> int:
        with self.db.reader(self.dsn) as conn:
            row = conn.execute(
                "SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (goal_id,)
            ).fetchone()
        return int(row["n"])

    def _goal_row(self, goal_id: str) -> dict[str, Any]:
        with self.db.reader(self.dsn) as conn:
            row = conn.execute(
                "SELECT original_text, text FROM learning_goals WHERE goal_id = %s", (goal_id,)
            ).fetchone()
        self.assertIsNotNone(row)
        return dict(row)

    def _assert_can_submit(self, goal_id: str, snap: dict[str, Any]) -> None:
        ct = snap["current_task"]
        self.assertIsNotNone(ct)
        submitted = self._post_event(
            goal_id,
            "submit",
            snap["revision"],
            {"direction": "up", "text": "恢复后继续作答，验证学习闭环可推进"},
            task_id=ct["id"],
            task_version=ct["version"],
        )
        self._worker_once()
        run_info = self._run_status(goal_id, submitted["run_id"])
        self.assertEqual(run_info["status"], "committed", run_info)
        after = self._snapshot(goal_id)
        self.assertEqual(after["status"], "active")
        self.assertIsNotNone(after["latest_attempt"])
        self.assertEqual(after["pending_runs"], [])

    def test_pause_before_first_question_then_resume_recovers_unique_initial_task(self):
        created = self._post_goal("首题前暂停恢复目标")
        goal_id = created["goal_id"]
        self.assertEqual(created["revision"], 1)

        paused = self._post_event(goal_id, "pause", 1, {})
        self.assertEqual(paused["revision"], 2)
        self.assertEqual(self._run_status(goal_id, created["run_id"])["status"], "superseded")

        self._worker_once()
        snap_paused = self._snapshot(goal_id)
        self.assertEqual(snap_paused["revision"], 3)
        self.assertEqual(snap_paused["status"], "paused")
        self.assertIsNone(snap_paused["current_task"])

        resumed = self._post_event(goal_id, "resume", snap_paused["revision"], {})
        self.assertEqual(resumed["revision"], 4)
        self._worker_once()

        snap = self._snapshot(goal_id)
        self.assertEqual(snap["revision"], 5)
        self.assertEqual(snap["status"], "active")
        self.assertEqual(snap["pending_runs"], [])
        self.assertIsNotNone(snap["current_task"], "resume must recover a first task after pre-task pause")
        self.assertEqual(snap["current_task"]["purpose"], "initial")
        self.assertEqual(self._task_count(goal_id), 1)

        self._worker_once()
        snap_again = self._snapshot(goal_id)
        self.assertEqual(snap_again["revision"], 5)
        self.assertEqual(snap_again["current_task"]["id"], snap["current_task"]["id"])
        self.assertEqual(self._task_count(goal_id), 1)

        self._assert_can_submit(goal_id, snap_again)

    def test_ask_before_first_question_recovers_first_task_and_can_continue(self):
        created = self._post_goal("首题前提问目标")
        goal_id = created["goal_id"]

        asked = self._post_event(goal_id, "ask", 1, {"text": "首题还没出来，先解释一下目标词概率"})
        self.assertEqual(asked["revision"], 2)
        self._worker_once()

        snap = self._snapshot(goal_id)
        self.assertEqual(snap["status"], "active")
        self.assertIsNotNone(snap["current_task"], "ask before first task must not strand the goal")
        self.assertEqual(snap["current_task"]["purpose"], "initial")
        self.assertEqual(snap["pending_runs"], [])
        self.assertEqual(self._task_count(goal_id), 1)

        self._assert_can_submit(goal_id, snap)

    def test_ask_then_pause_resume_before_any_worker_recovers_one_initial_task(self):
        created = self._post_goal("首题前连续提问暂停恢复")
        goal_id = created["goal_id"]

        self._post_event(goal_id, "ask", 1, {"text": "先问一句"})
        self._post_event(goal_id, "pause", 2, {})
        self._post_event(goal_id, "resume", 3, {})
        self._worker_once()

        snap = self._snapshot(goal_id)
        self.assertEqual(snap["revision"], 5)
        self.assertEqual(snap["status"], "active")
        self.assertIsNotNone(snap["current_task"])
        self.assertEqual(snap["current_task"]["purpose"], "initial")
        self.assertEqual(snap["pending_runs"], [])
        self.assertEqual(self._task_count(goal_id), 1)

    def test_resume_and_ask_keep_existing_task_and_draft_unchanged(self):
        created = self._post_goal("已有任务与草稿保护目标")
        goal_id = created["goal_id"]
        self._worker_once()

        snap0 = self._snapshot(goal_id)
        self.assertIsNotNone(snap0["current_task"])
        task_id = snap0["current_task"]["id"]
        task_ver = snap0["current_task"]["version"]

        draft_text = f"已有草稿-{uuid.uuid4().hex[:10]}，恢复后不得丢失或重置"
        draft_resp = self._client.put(
            f"/v1/goals/{goal_id}/tasks/{task_id}/draft",
            json={
                "event_id": f"evt-draft-{uuid.uuid4().hex[:10]}",
                "task_version": task_ver,
                "draft_revision": 0,
                "text": draft_text,
            },
            headers=self.headers,
        )
        self.assertEqual(draft_resp.status_code, 200, draft_resp.text)

        self._post_event(goal_id, "pause", snap0["revision"], {})
        self._worker_once()
        snap_paused = self._snapshot(goal_id)
        self.assertEqual(snap_paused["status"], "paused")

        self._post_event(goal_id, "resume", snap_paused["revision"], {})
        self._worker_once()
        snap_resumed = self._snapshot(goal_id)
        self.assertEqual(snap_resumed["status"], "active")
        self.assertEqual(snap_resumed["pending_runs"], [])
        self.assertEqual(snap_resumed["current_task"]["id"], task_id)
        self.assertEqual(snap_resumed["current_task"]["version"], task_ver)
        self.assertEqual(snap_resumed["current_task"]["draft"], draft_text)
        self.assertEqual(snap_resumed["current_task"]["draft_revision"], 1)
        self.assertEqual(self._task_count(goal_id), 1)

        self._post_event(goal_id, "ask", snap_resumed["revision"], {"text": "已有任务时继续提问"})
        self._worker_once()
        snap_after_ask = self._snapshot(goal_id)
        self.assertEqual(snap_after_ask["status"], "active")
        self.assertEqual(snap_after_ask["current_task"]["id"], task_id)
        self.assertEqual(snap_after_ask["current_task"]["draft"], draft_text)
        self.assertEqual(snap_after_ask["current_task"]["draft_revision"], 1)
        self.assertEqual(self._task_count(goal_id), 1)

    def test_change_goal_persists_text_immediately_keeps_original_and_dedups_replay(self):
        original_text = "原始目标：理解损失与目标词概率"
        new_text = "更新后的目标：弄清梯度下降为什么有效"
        created = self._post_goal(original_text)
        goal_id = created["goal_id"]
        self._worker_once()

        snap0 = self._snapshot(goal_id)
        self.assertEqual(snap0["goal"], original_text)
        event_id = f"evt-change-goal-{uuid.uuid4().hex[:10]}"
        body = {
            "event_id": event_id,
            "type": "change_goal",
            "expected_learning_revision": snap0["revision"],
            "payload": {"text": new_text},
        }
        resp1 = self._client.post(f"/v1/goals/{goal_id}/events", json=body, headers=self.headers)
        self.assertEqual(resp1.status_code, 202, resp1.text)
        accepted1 = resp1.json()

        snap_immediate = self._snapshot(goal_id)
        self.assertEqual(snap_immediate["goal"], new_text, "change_goal must persist text in receive tx")
        self.assertEqual(snap_immediate["revision"], accepted1["revision"])
        grow = self._goal_row(goal_id)
        self.assertEqual(grow["text"], new_text)
        self.assertEqual(grow["original_text"], original_text)

        resp_replay_before = self._client.post(f"/v1/goals/{goal_id}/events", json=body, headers=self.headers)
        self.assertEqual(resp_replay_before.status_code, 202, resp_replay_before.text)
        self.assertEqual(resp_replay_before.json(), accepted1)

        self._worker_once()
        snap_done = self._snapshot(goal_id)
        self.assertEqual(snap_done["status"], "active")
        self.assertEqual(snap_done["goal"], new_text)
        self.assertIsNotNone(snap_done["current_task"])
        self.assertEqual(snap_done["pending_runs"], [])
        committed_rev = snap_done["revision"]
        committed_task_id = snap_done["current_task"]["id"]
        task_count_after_commit = self._task_count(goal_id)

        resp_replay_after = self._client.post(f"/v1/goals/{goal_id}/events", json=body, headers=self.headers)
        self.assertEqual(resp_replay_after.status_code, 202, resp_replay_after.text)
        self.assertEqual(resp_replay_after.json(), accepted1)
        self._worker_once()

        snap_after_replay = self._snapshot(goal_id)
        self.assertEqual(snap_after_replay["revision"], committed_rev)
        self.assertEqual(snap_after_replay["goal"], new_text)
        self.assertEqual(snap_after_replay["current_task"]["id"], committed_task_id)
        self.assertEqual(self._task_count(goal_id), task_count_after_commit)
        with self.db.reader(self.dsn) as conn:
            evt_rows = conn.execute(
                "SELECT count(*) AS n FROM learning_events WHERE goal_id = %s AND event_id = %s",
                (goal_id, event_id),
            ).fetchone()
            run_rows = conn.execute(
                "SELECT count(*) AS n FROM learning_runs WHERE goal_id = %s AND event_id = %s",
                (goal_id, event_id),
            ).fetchone()
        self.assertEqual(int(evt_rows["n"]), 1)
        self.assertEqual(int(run_rows["n"]), 1)

        self._post_event(goal_id, "pause", committed_rev, {})
        self._worker_once()
        snap_paused = self._snapshot(goal_id)
        self.assertEqual(snap_paused["status"], "paused")
        self.assertEqual(snap_paused["goal"], new_text, "later pause must not lose updated goal text")
        grow_after = self._goal_row(goal_id)
        self.assertEqual(grow_after["text"], new_text)
        self.assertEqual(grow_after["original_text"], original_text)

    def test_mark_run_failed_requires_unexpired_lease(self):
        created = self._post_goal("租约过期失败标记保护")
        goal_id = created["goal_id"]
        run_id = created["run_id"]
        worker_id = "w-lease-guard"

        with self.db.transaction(self.dsn) as conn:
            claimed = self.domain.claim_runs(conn, worker_id, lease_seconds=60.0, limit=1)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["run_id"], run_id)
        token = claimed[0]["lease_token"]

        with self.db.transaction(self.dsn) as conn:
            wrong_token_ok = self.domain.mark_run_failed(conn, run_id, token + "-bad", worker_id)
            wrong_owner_ok = self.domain.mark_run_failed(conn, run_id, token, "w-other")
        self.assertFalse(wrong_token_ok)
        self.assertFalse(wrong_owner_ok)

        with self.db.transaction(self.dsn) as conn:
            conn.execute(
                "UPDATE learning_runs SET lease_expires_at = clock_timestamp() - interval '5 seconds' WHERE run_id = %s",
                (run_id,),
            )
        with self.db.transaction(self.dsn) as conn:
            expired_ok = self.domain.mark_run_failed(conn, run_id, token, worker_id, "should_not_apply", True)
        self.assertFalse(expired_ok, "expired lease token must not be allowed to mark run failed")
        with self.db.reader(self.dsn) as conn:
            row = conn.execute(
                "SELECT status, error_code FROM learning_runs WHERE run_id = %s", (run_id,)
            ).fetchone()
        self.assertEqual(row["status"], "running")
        self.assertIsNone(row["error_code"])

        with self.db.transaction(self.dsn) as conn:
            conn.execute(
                "UPDATE learning_runs SET lease_expires_at = NULL WHERE run_id = %s", (run_id,)
            )
        with self.db.transaction(self.dsn) as conn:
            null_lease_ok = self.domain.mark_run_failed(conn, run_id, token, worker_id)
        self.assertFalse(null_lease_ok)

        with self.db.transaction(self.dsn) as conn:
            conn.execute(
                "UPDATE learning_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE run_id = %s",
                (run_id,),
            )
        reclaim_worker = "w-lease-reclaim"
        with self.db.transaction(self.dsn) as conn:
            reclaimed = self.domain.claim_runs(conn, reclaim_worker, lease_seconds=60.0, limit=1)
        self.assertEqual(len(reclaimed), 1, "expired lease left running must remain reclaimable")
        self.assertEqual(reclaimed[0]["run_id"], run_id)
        new_token = reclaimed[0]["lease_token"]

        with self.db.transaction(self.dsn) as conn:
            stale_token_ok = self.domain.mark_run_failed(conn, run_id, token, worker_id)
            fresh_ok = self.domain.mark_run_failed(
                conn, run_id, new_token, reclaim_worker, "guarded_transient_failure", True
            )
        self.assertFalse(stale_token_ok)
        self.assertTrue(fresh_ok)

        with self.db.reader(self.dsn) as conn:
            final_row = conn.execute(
                "SELECT status, retryable, error_code, lease_expires_at, finished_at FROM learning_runs WHERE run_id = %s",
                (run_id,),
            ).fetchone()
        self.assertEqual(final_row["status"], "failed")
        self.assertTrue(final_row["retryable"])
        self.assertEqual(final_row["error_code"], "guarded_transient_failure")
        self.assertIsNone(final_row["lease_expires_at"])
        self.assertIsNotNone(final_row["finished_at"])

    def _post_event_raw(
        self,
        goal_id: str,
        event_type: str,
        expected_rev: int,
        payload: dict[str, Any] | None = None,
        event_id: str | None = None,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ):
        body: dict[str, Any] = {
            "event_id": event_id or f"evt-{event_type}-{uuid.uuid4().hex[:12]}",
            "type": event_type,
            "expected_learning_revision": expected_rev,
            "payload": payload or {},
        }
        body.update(extra)
        return self._client.post(
            f"/v1/goals/{goal_id}/events",
            json=body,
            headers=headers or self.headers,
        )

    def _assert_failure_message(self, message: str) -> None:
        for phrase in ("本轮处理失败", "进度已保存", "可以重试"):
            self.assertIn(phrase, message)
        self.assertNotIn("正在准备", message)
        self.assertNotIn("simulated_transient_error", message)
        self.assertNotIn("simulated_post_assess_error", message)

    def test_failed_goal_create_snapshot_exposes_retryable_run_and_recovers_idempotently(self):
        created = self._post_goal("首题失败快照恢复目标")
        goal_id = created["goal_id"]
        run_id = created["run_id"]
        self.assertEqual(created["revision"], 1)

        pre = self._snapshot(goal_id)
        self.assertIn("retryable_run", pre)
        self.assertIsNone(pre["retryable_run"])

        self._worker_once(fail_run_ids=[run_id])
        info = self._run_status(goal_id, run_id)
        self.assertEqual(info["status"], "failed")
        self.assertIs(info["retryable"], True)

        snap = self._snapshot(goal_id)
        self.assertIsNone(snap["current_task"])
        self.assertEqual(snap["pending_runs"], [])
        self.assertEqual(snap["revision"], 1)
        self.assertEqual(snap["status"], "active")
        self.assertEqual(
            snap["retryable_run"],
            {"run_id": run_id, "kind": "goal_create", "status": "failed", "retryable": True},
        )
        self._assert_failure_message(snap["message"])

        restarted_app = self.learning_api.create_app(database_url=self.dsn)
        with TestClient(restarted_app) as restarted:
            r_restart = restarted.get(f"/v1/goals/{goal_id}", headers=self.headers)
        self.assertEqual(r_restart.status_code, 200, r_restart.text)
        snap_restart = r_restart.json()
        self.assertEqual(snap_restart["retryable_run"], snap["retryable_run"])
        self.assertEqual(snap_restart["message"], snap["message"])

        retry_eid = f"evt-retry-{uuid.uuid4().hex[:12]}"
        retry_body = {
            "event_id": retry_eid,
            "type": "retry",
            "expected_learning_revision": 1,
            "payload": {"failed_run_id": run_id},
        }
        resp1 = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(resp1.status_code, 202, resp1.text)
        accepted = resp1.json()
        self.assertEqual(set(accepted), {"run_id", "revision"})
        self.assertEqual(accepted["revision"], 2)
        self.assertNotEqual(accepted["run_id"], run_id)

        snap_inflight = self._snapshot(goal_id)
        self.assertIsNone(snap_inflight["retryable_run"])
        self.assertEqual([r["run_id"] for r in snap_inflight["pending_runs"]], [accepted["run_id"]])

        resp_replay_now = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(resp_replay_now.status_code, 202, resp_replay_now.text)
        self.assertEqual(resp_replay_now.json(), accepted)

        self._worker_once()
        self.assertEqual(self._run_status(goal_id, accepted["run_id"])["status"], "committed")
        old_after = self._run_status(goal_id, run_id)
        self.assertEqual(old_after["status"], "failed")
        self.assertIs(old_after["retryable"], False)

        recovered = self._snapshot(goal_id)
        self.assertIsNone(recovered["retryable_run"])
        self.assertIsNotNone(recovered["current_task"])
        self.assertEqual(recovered["current_task"]["purpose"], "initial")
        self.assertEqual(recovered["pending_runs"], [])
        self.assertEqual(self._task_count(goal_id), 1)
        self.assertNotIn("本轮处理失败", recovered["message"])

        resp_replay_after = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(resp_replay_after.status_code, 202, resp_replay_after.text)
        self.assertEqual(resp_replay_after.json(), accepted)
        after_replay_snap = self._snapshot(goal_id)
        self.assertEqual(after_replay_snap["revision"], recovered["revision"])
        self.assertEqual(after_replay_snap["current_task"]["id"], recovered["current_task"]["id"])

        self._assert_can_submit(goal_id, after_replay_snap)

    def test_newer_ask_makes_old_failure_not_retryable_and_preserves_new_ask_run(self):
        created = self._post_goal("旧失败后被新提问推进的目标")
        goal_id = created["goal_id"]
        old_run_id = created["run_id"]
        self._worker_once(fail_run_ids=[old_run_id])
        self.assertIs(self._run_status(goal_id, old_run_id)["retryable"], True)
        self.assertIsNotNone(self._snapshot(goal_id)["retryable_run"])

        asked = self._post_event(goal_id, "ask", 1, {"text": "旧首题失败后先问一个概念问题"})
        self.assertEqual(asked["revision"], 2)
        ask_run_id = asked["run_id"]

        snap_ask = self._snapshot(goal_id)
        self.assertEqual(snap_ask["revision"], 2)
        self.assertIsNone(snap_ask["retryable_run"])
        self.assertEqual([r["run_id"] for r in snap_ask["pending_runs"]], [ask_run_id])
        old_info = self._run_status(goal_id, old_run_id)
        self.assertEqual(old_info["status"], "failed")
        self.assertIs(old_info["retryable"], False)

        retry_eid = f"evt-stale-retry-{uuid.uuid4().hex[:10]}"
        for exp_rev in (2, 2, 1):
            resp = self._post_event_raw(
                goal_id,
                "retry",
                exp_rev,
                {"failed_run_id": old_run_id},
                event_id=retry_eid,
            )
            self.assertEqual(resp.status_code, 409, resp.text)

        snap_after_409 = self._snapshot(goal_id)
        self.assertEqual(snap_after_409["revision"], 2, "409 retry must not advance goal revision")
        self.assertIsNone(snap_after_409["retryable_run"])
        self.assertEqual([r["run_id"] for r in snap_after_409["pending_runs"]], [ask_run_id])
        self.assertEqual(self._run_status(goal_id, ask_run_id)["status"], "received")

        with self.db.reader(self.dsn) as conn:
            old_db = conn.execute(
                "SELECT status, retryable, base_revision FROM learning_runs WHERE run_id = %s",
                (old_run_id,),
            ).fetchone()
            ev_count = conn.execute(
                "SELECT count(*) AS n FROM learning_events WHERE goal_id = %s AND event_id = %s",
                (goal_id, retry_eid),
            ).fetchone()
        self.assertEqual(old_db["status"], "failed")
        self.assertIs(old_db["retryable"], True)
        self.assertEqual(int(old_db["base_revision"]), 1)
        self.assertEqual(int(ev_count["n"]), 0)

        self._worker_once()
        self.assertEqual(self._run_status(goal_id, ask_run_id)["status"], "committed")
        snap_done = self._snapshot(goal_id)
        self.assertEqual(snap_done["status"], "active")
        self.assertIsNotNone(snap_done["current_task"])
        self.assertEqual(snap_done["current_task"]["purpose"], "initial")
        self.assertEqual(self._task_count(goal_id), 1)
        self.assertIsNone(snap_done["retryable_run"])
        self.assertEqual(self._run_status(goal_id, old_run_id)["status"], "failed")
        resp_late = self._post_event_raw(
            goal_id, "retry", snap_done["revision"], {"failed_run_id": old_run_id}
        )
        self.assertEqual(resp_late.status_code, 409, resp_late.text)

    def test_failed_submit_snapshot_and_retry_replay_and_no_duplicate_attempt(self):
        created = self._post_goal("交卷失败快照重试目标")
        goal_id = created["goal_id"]
        self._worker_once()
        snap0 = self._snapshot(goal_id)
        ct = snap0["current_task"]
        self.assertIsNotNone(ct)

        answer_text = "失败保留的交卷原答：目标词概率上升则损失下降"
        sub = self._post_event(
            goal_id,
            "submit",
            snap0["revision"],
            {"direction": "up", "text": answer_text},
            task_id=ct["id"],
            task_version=ct["version"],
        )
        sub_run_id = sub["run_id"]
        self._worker_once(fail_run_ids=[sub_run_id])

        info = self._run_status(goal_id, sub_run_id)
        self.assertEqual(info["status"], "failed")
        self.assertIs(info["retryable"], True)
        snap_fail = self._snapshot(goal_id)
        self.assertEqual(
            snap_fail["retryable_run"],
            {"run_id": sub_run_id, "kind": "submit", "status": "failed", "retryable": True},
        )
        self.assertEqual(snap_fail["latest_attempt"]["text"], answer_text)
        self._assert_failure_message(snap_fail["message"])

        retry_body = {
            "event_id": f"evt-retry-sub-{uuid.uuid4().hex[:10]}",
            "type": "retry",
            "expected_learning_revision": sub["revision"],
            "payload": {"failed_run_id": sub_run_id},
        }
        r1 = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(r1.status_code, 202, r1.text)
        acc1 = r1.json()
        r2 = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(r2.status_code, 202, r2.text)
        self.assertEqual(r2.json(), acc1)

        second_retry = self._post_event_raw(
            goal_id, "retry", acc1["revision"], {"failed_run_id": sub_run_id}
        )
        self.assertEqual(second_retry.status_code, 409, second_retry.text)
        self.assertEqual(self._run_status(goal_id, acc1["run_id"])["status"], "received")

        self._worker_once()
        self.assertEqual(self._run_status(goal_id, acc1["run_id"])["status"], "committed")
        self.assertEqual(self._run_status(goal_id, sub_run_id)["status"], "failed")

        done = self._snapshot(goal_id)
        self.assertIsNone(done["retryable_run"])
        self.assertEqual(done["latest_attempt"]["text"], answer_text)
        self.assertNotIn("本轮处理失败", done["message"])

        r3 = self._client.post(f"/v1/goals/{goal_id}/events", json=retry_body, headers=self.headers)
        self.assertEqual(r3.status_code, 202, r3.text)
        self.assertEqual(r3.json(), acc1)
        self.assertEqual(self._snapshot(goal_id)["revision"], done["revision"])

        with self.db.reader(self.dsn) as conn:
            attempts = conn.execute(
                "SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_id,)
            ).fetchone()
            assessments = conn.execute(
                """
                SELECT count(*) AS n FROM learning_assessments s
                JOIN learning_attempts a ON a.owner_id = s.owner_id AND a.attempt_id = s.attempt_id
                WHERE a.goal_id = %s
                """,
                (goal_id,),
            ).fetchone()
        self.assertEqual(int(attempts["n"]), 1)
        self.assertEqual(int(assessments["n"]), 1)

    def test_paused_failed_pause_and_correct_retry_stay_paused_and_others_rejected(self):
        created = self._post_goal("暂停态失败重试目标")
        goal_id = created["goal_id"]
        self._worker_once()
        snap0 = self._snapshot(goal_id)
        ct = snap0["current_task"]
        self.assertIsNotNone(ct)

        sub = self._post_event(
            goal_id,
            "submit",
            snap0["revision"],
            {"direction": "up", "text": "暂停前已保存的作答，用于后续更正"},
            task_id=ct["id"],
            task_version=ct["version"],
        )
        self.assertIsNotNone(sub)
        self._worker_once()
        snap_active = self._snapshot(goal_id)
        aid = snap_active["latest_attempt"]["attempt_id"]

        p = self._post_event(goal_id, "pause", snap_active["revision"], {})
        pause_run_id = p["run_id"]
        self._worker_once(fail_run_ids=[pause_run_id])
        self.assertEqual(self._run_status(goal_id, pause_run_id)["status"], "failed")

        snap_pfail = self._snapshot(goal_id)
        self.assertEqual(snap_pfail["status"], "paused")
        self.assertEqual(
            snap_pfail["retryable_run"],
            {"run_id": pause_run_id, "kind": "pause", "status": "failed", "retryable": True},
        )
        self.assertIs(self._run_status(goal_id, pause_run_id)["retryable"], True)

        rp = self._post_event(goal_id, "retry", snap_pfail["revision"], {"failed_run_id": pause_run_id})
        self.assertEqual(rp["revision"], snap_pfail["revision"] + 1)
        snap_r_accept = self._snapshot(goal_id)
        self.assertEqual(snap_r_accept["status"], "paused")
        self.assertIsNone(snap_r_accept["retryable_run"])
        self._worker_once()
        self.assertEqual(self._run_status(goal_id, rp["run_id"])["status"], "committed")
        snap_p_done = self._snapshot(goal_id)
        self.assertEqual(snap_p_done["status"], "paused")
        self.assertIsNone(snap_p_done["retryable_run"])
        self.assertEqual(snap_p_done["current_task"]["id"], ct["id"])

        c = self._post_event(goal_id, "correct", snap_p_done["revision"], {"attempt_id": aid, "reason": "guessed"})
        self.assertEqual(self._snapshot(goal_id)["status"], "paused")
        self._worker_once(fail_run_ids=[c["run_id"]])
        c_info = self._run_status(goal_id, c["run_id"])
        self.assertEqual(c_info["status"], "failed")
        self.assertIs(c_info["retryable"], True)

        snap_cfail = self._snapshot(goal_id)
        self.assertEqual(snap_cfail["status"], "paused")
        self.assertEqual(
            snap_cfail["retryable_run"],
            {"run_id": c["run_id"], "kind": "correct", "status": "failed", "retryable": True},
        )
        rc = self._post_event(goal_id, "retry", snap_cfail["revision"], {"failed_run_id": c["run_id"]})
        snap_rc_accept = self._snapshot(goal_id)
        self.assertEqual(snap_rc_accept["status"], "paused")
        self.assertIsNone(snap_rc_accept["retryable_run"])
        self._worker_once()
        self.assertEqual(self._run_status(goal_id, rc["run_id"])["status"], "committed")
        snap_c_done = self._snapshot(goal_id)
        self.assertEqual(snap_c_done["status"], "paused")
        self.assertIsNone(snap_c_done["retryable_run"])

        rev_now = snap_c_done["revision"]
        for bad_target in (pause_run_id, rc["run_id"]):
            r_bad = self._post_event_raw(goal_id, "retry", rev_now, {"failed_run_id": bad_target})
            self.assertEqual(r_bad.status_code, 409, r_bad.text)
        snap_still_paused = self._snapshot(goal_id)
        self.assertEqual(snap_still_paused["status"], "paused")
        self.assertEqual(snap_still_paused["revision"], rev_now)
        self.assertIsNone(snap_still_paused["retryable_run"])
        self.assertEqual(self._run_status(goal_id, pause_run_id)["status"], "failed")
        self.assertIs(self._run_status(goal_id, pause_run_id)["retryable"], False)

    def test_retry_and_run_status_unknown_cross_goal_and_cross_user_404(self):
        g1 = self._post_goal("第一个目标")
        goal1 = g1["goal_id"]
        run1 = g1["run_id"]
        self._worker_once(fail_run_ids=[run1])

        g2 = self._post_goal("第二个目标同初始版本")
        goal2 = g2["goal_id"]
        self.assertEqual(g2["revision"], 1)

        r_cross_goal = self._post_event_raw(goal2, "retry", 1, {"failed_run_id": run1})
        self.assertEqual(r_cross_goal.status_code, 404, r_cross_goal.text)
        r_missing_run = self._post_event_raw(goal1, "retry", 1, {"failed_run_id": "r_missing_unknown"})
        self.assertEqual(r_missing_run.status_code, 404, r_missing_run.text)

        self.assertEqual(self._run_status(goal1, run1)["status"], "failed")
        cross_run_resp = self._client.get(f"/v1/goals/{goal2}/runs/{run1}", headers=self.headers)
        self.assertEqual(cross_run_resp.status_code, 404, cross_run_resp.text)
        self.assertEqual(
            self._client.get(f"/v1/goals/{goal1}/runs/r_unknown_xyz", headers=self.headers).status_code,
            404,
        )

        with self.db.transaction(self.dsn) as conn:
            _, token_b = self.domain.create_user(conn)
        headers_b = {"Authorization": f"Bearer {token_b}"}
        self.assertEqual(
            self._client.get(f"/v1/goals/{goal1}/runs/{run1}", headers=headers_b).status_code, 404
        )
        rb_goal = self._client.post(
            "/v1/goals",
            json={"event_id": f"evt-b-{uuid.uuid4().hex[:10]}", "text": "B的目标"},
            headers=headers_b,
        )
        self.assertEqual(rb_goal.status_code, 202, rb_goal.text)
        bg = rb_goal.json()
        rb_retry = self._post_event_raw(
            bg["goal_id"], "retry", bg["revision"], {"failed_run_id": run1}, headers=headers_b
        )
        self.assertEqual(rb_retry.status_code, 404, rb_retry.text)

    def test_help_state_matches_submit_freeze_across_goals_and_helps_current_only(self):
        goal_a1 = self._post_goal("A的第一个目标含提示")["goal_id"]
        self._worker_once()
        snap_a1 = self._snapshot(goal_a1)
        ct_a1 = snap_a1["current_task"]
        self.assertIsNotNone(ct_a1)
        self.assertIsNone(snap_a1["retryable_run"])
        self._post_event(
            goal_a1,
            "help",
            snap_a1["revision"],
            {"kind": "hint"},
            task_id=ct_a1["id"],
            task_version=ct_a1["version"],
        )
        self._worker_once()
        snap_a1_help = self._snapshot(goal_a1)
        self.assertEqual(snap_a1_help["current_task"]["help_state"], "hint")
        hint_text = next(
            h["text"] for h in snap_a1_help["current_task"]["helps"] if h["kind"] == "hint"
        )
        self.assertTrue(hint_text)

        goal_a2 = self._post_goal("A的第二个同条件指纹目标")["goal_id"]
        self._worker_once()
        snap_a2_init = self._snapshot(goal_a2)
        ct_a2 = snap_a2_init["current_task"]
        self.assertIsNotNone(ct_a2)
        self.assertNotEqual(ct_a1["id"], ct_a2["id"])

        with self.db.reader(self.dsn) as conn:
            fp_rows = conn.execute(
                "SELECT task_id, condition_fingerprint FROM learning_tasks WHERE task_id = %s OR task_id = %s",
                (ct_a1["id"], ct_a2["id"]),
            ).fetchall()
        fp_map = {r["task_id"]: r["condition_fingerprint"] for r in fp_rows}
        self.assertEqual(fp_map[ct_a1["id"]], fp_map[ct_a2["id"]])

        resp_a2 = self._client.get(f"/v1/goals/{goal_a2}", headers=self.headers)
        self.assertEqual(resp_a2.status_code, 200, resp_a2.text)
        snap_a2 = resp_a2.json()
        self.assertEqual(snap_a2["current_task"]["help_state"], "hint")
        self.assertEqual(snap_a2["current_task"]["helps"], [])
        self.assertNotIn(hint_text, resp_a2.text)

        self._post_event(
            goal_a2,
            "help",
            snap_a2["revision"],
            {"kind": "example"},
            task_id=ct_a2["id"],
            task_version=ct_a2["version"],
        )
        self._worker_once()
        resp_a2_ex = self._client.get(f"/v1/goals/{goal_a2}", headers=self.headers)
        self.assertEqual(resp_a2_ex.status_code, 200, resp_a2_ex.text)
        snap_a2_ex = resp_a2_ex.json()
        helps_ex = snap_a2_ex["current_task"]["helps"]
        self.assertEqual([h["kind"] for h in helps_ex], ["example"])
        self.assertEqual(helps_ex[0]["status"], "delivered")
        self.assertTrue(helps_ex[0]["text"])
        self.assertEqual(snap_a2_ex["current_task"]["help_state"], "mixed")
        self.assertNotIn(hint_text, resp_a2_ex.text)

        self._post_event(
            goal_a2,
            "submit",
            snap_a2_ex["revision"],
            {"direction": "up", "text": "验证展示帮助状态与提交冻结规则一致", "declared_help": "none"},
            task_id=ct_a2["id"],
            task_version=ct_a2["version"],
        )
        self._worker_once()
        with self.db.reader(self.dsn) as conn:
            att_row = conn.execute(
                "SELECT help_state FROM learning_attempts WHERE goal_id = %s AND task_id = %s",
                (goal_a2, ct_a2["id"]),
            ).fetchone()
        self.assertIsNotNone(att_row)
        self.assertEqual(att_row["help_state"], snap_a2_ex["current_task"]["help_state"])

        with self.db.transaction(self.dsn) as conn:
            _, token_b = self.domain.create_user(conn)
        headers_b = {"Authorization": f"Bearer {token_b}"}
        rb_goal = self._client.post(
            "/v1/goals",
            json={"event_id": f"evt-b-help-{uuid.uuid4().hex[:10]}", "text": "B的同条件目标"},
            headers=headers_b,
        )
        self.assertEqual(rb_goal.status_code, 202, rb_goal.text)
        goal_b1 = rb_goal.json()["goal_id"]
        self._worker_once()

        resp_b1 = self._client.get(f"/v1/goals/{goal_b1}", headers=headers_b)
        self.assertEqual(resp_b1.status_code, 200, resp_b1.text)
        snap_b1 = resp_b1.json()
        ct_b1 = snap_b1["current_task"]
        self.assertIsNotNone(ct_b1)
        with self.db.reader(self.dsn) as conn:
            fp_b_row = conn.execute(
                "SELECT condition_fingerprint FROM learning_tasks WHERE task_id = %s AND version = %s",
                (ct_b1["id"], ct_b1["version"]),
            ).fetchone()
        self.assertEqual(fp_b_row["condition_fingerprint"], fp_map[ct_a1["id"]])
        self.assertEqual(snap_b1["current_task"]["help_state"], "none")
        self.assertEqual(snap_b1["current_task"]["helps"], [])
        self.assertNotIn(hint_text, resp_b1.text)
        self.assertNotIn(helps_ex[0]["text"], resp_b1.text)


if __name__ == "__main__":
    unittest.main()
