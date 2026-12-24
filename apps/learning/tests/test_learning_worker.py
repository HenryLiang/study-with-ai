"""Real PostgreSQL worker concurrency, lease, crash-takeover and retry tests.

Includes genuine OS subprocess crashes (SIGKILL via proc.kill() and injected hard
exit) after claiming a job, zombie-worker stale lease token writes, and SKIP LOCKED
parallel claiming. Runs only against TEST_DATABASE_URL ending in ``_test`` in a
random isolated schema. Never truncates or drops databases.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

try:
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
except ImportError as exc:
    raise unittest.SkipTest("psycopg not installed") from exc

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

SCHEMA_RE = re.compile(r"^p1wrk_[0-9a-f]{16}$")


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


def make_schema_dsn(base_dsn: str, schema: str) -> str:
    info = conninfo_to_dict(base_dsn)
    prev = info.get("options", "")
    opt = f'-c search_path="{schema}"'
    return make_conninfo(base_dsn, options=f"{prev} {opt}".strip() if prev else opt)


def child_env(dsn: str, extra: dict | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy") or k == "PGOPTIONS" or k.startswith("LEARNING_WORKER_"):
            env.pop(k, None)
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("MOONSHOT_API_KEY", None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    env["DATABASE_URL"] = dsn
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = str(APP_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


class WorkerPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_dsn = os.environ.get("TEST_DATABASE_URL")
        reason = dsn_guard_error(cls.base_dsn)
        if reason:
            raise unittest.SkipTest(reason)
        cls.schema = f"p1wrk_{uuid.uuid4().hex[:16]}"
        cls._procs: list[subprocess.Popen] = []
        cls._tmp = tempfile.mkdtemp(prefix="p1-worker-")
        admin = psycopg.connect(cls.base_dsn, autocommit=True)
        try:
            dbname = admin.execute("SELECT current_database()").fetchone()[0]
            assert isinstance(dbname, str) and dbname.endswith("_test") and dbname != "_test"
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        finally:
            admin.close()
        cls.dsn = make_schema_dsn(cls.base_dsn, cls.schema)
        cls.addClassCleanup(cls._cleanup_all)
        mig = subprocess.run(
            [sys.executable, "-B", "-m", "learning.migrate"],
            cwd=str(APP_DIR), env=child_env(cls.dsn), capture_output=True, text=True, timeout=60,
        )
        if mig.returncode != 0:
            raise AssertionError(f"migrate failed: {mig.stderr}")

    @classmethod
    def _cleanup_all(cls):
        for p in list(getattr(cls, "_procs", [])):
            cls._kill_proc(p)
        cls._procs = []
        if SCHEMA_RE.match(getattr(cls, "schema", "")) and getattr(cls, "base_dsn", None):
            admin = psycopg.connect(cls.base_dsn, autocommit=True)
            try:
                dbname = admin.execute("SELECT current_database()").fetchone()[0]
                if isinstance(dbname, str) and dbname.endswith("_test") and dbname != "_test":
                    admin.execute("SET lock_timeout = '15s'")
                    admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(cls.schema)))
            finally:
                admin.close()
        if getattr(cls, "_tmp", None):
            shutil.rmtree(cls._tmp, ignore_errors=True)

    @staticmethod
    def _kill_proc(p: subprocess.Popen):
        try:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
            try:
                p.wait(timeout=10)
            except Exception:
                pass
        finally:
            fh = getattr(p, "_log_fh", None)
            if fh is not None:
                try:
                    if not fh.closed:
                        fh.close()
                except Exception:
                    pass
            for stream in (getattr(p, "stdout", None), getattr(p, "stderr", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass

    def tearDown(self):
        for p in list(self._procs):
            self._kill_proc(p)
        self._procs.clear()

    # helpers
    def db_one(self, q: str, params: tuple = ()):
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            return conn.execute(q, params).fetchone()

    def db_all(self, q: str, params: tuple = ()) -> list[dict]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            return list(conn.execute(q, params).fetchall())

    def new_owner(self) -> tuple[str, str]:
        from learning import db, domain

        with db.transaction(self.dsn) as conn:
            return domain.create_user(conn)

    def domain_goal(self, owner_id: str, text: str = "worker测试目标") -> dict:
        from learning import db, domain
        from learning.schemas import GoalCreateIn

        with db.transaction(self.dsn) as conn:
            body = GoalCreateIn.model_validate({"event_id": f"g-{uuid.uuid4().hex}", "text": text})
            return domain.create_goal(conn, owner_id, body)

    def domain_event(self, owner_id: str, goal_id: str, rev: int, kind: str, payload: dict, task: dict | None = None) -> dict:
        from learning import db, domain
        from learning.schemas import EventIn

        body = {
            "event_id": f"ev-{uuid.uuid4().hex}",
            "type": kind,
            "expected_learning_revision": rev,
            "payload": payload,
        }
        if task is not None:
            body["task_id"] = task["id"]
            body["task_version"] = task["version"]
        with db.transaction(self.dsn) as conn:
            return domain.accept_event(conn, owner_id, goal_id, EventIn.model_validate(body))

    def submit_attempt_for_run(self, owner_id: str, goal_id: str, run_id: str, expected_text: str) -> dict:
        from learning import db, domain

        rows = self.db_all(
            """
            SELECT a.* FROM learning_attempts a
            JOIN learning_events e
              ON e.owner_id = a.owner_id AND e.event_id = a.event_id AND e.goal_id = a.goal_id
            JOIN learning_runs r
              ON r.owner_id = a.owner_id AND r.attempt_id = a.attempt_id AND r.goal_id = a.goal_id
            WHERE a.owner_id = %s AND a.goal_id = %s AND e.run_id = %s AND r.run_id = %s
              AND e.event_type = 'submit' AND r.kind = 'submit'
            """,
            (owner_id, goal_id, run_id, run_id),
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["text"], expected_text)
        with db.reader(self.dsn) as conn:
            snap = domain.get_snapshot(conn, owner_id, goal_id)
        self.assertIsNotNone(snap["latest_attempt"])
        self.assertEqual(snap["latest_attempt"]["attempt_id"], row["attempt_id"])
        self.assertEqual(snap["latest_attempt"]["text"], expected_text)
        return row

    def run_once_proc(self, extra_env: dict | None = None, lease_seconds: float = 10.0, timeout: float = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", "-m", "learning.worker", "--once", "--lease-seconds", str(lease_seconds)],
            cwd=str(APP_DIR), env=child_env(self.dsn, extra_env), capture_output=True, text=True, timeout=timeout,
        )

    def spawn_worker(self, args: list[str], extra_env: dict | None = None) -> subprocess.Popen:
        log = open(os.path.join(self._tmp, f"w-{uuid.uuid4().hex[:8]}.log"), "wb")
        p = subprocess.Popen(
            [sys.executable, "-B", "-m", "learning.worker", *args],
            cwd=str(APP_DIR), env=child_env(self.dsn, extra_env), stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        p._log_fh = log  # type: ignore[attr-defined]
        self._procs.append(p)
        return p

    def wait_run_running(self, run_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.db_one("SELECT *, extract(epoch FROM (lease_expires_at - clock_timestamp())) AS rem_lease FROM learning_runs WHERE run_id = %s", (run_id,))
            if row and row["status"] == "running" and row["lease_token"]:
                return row
            time.sleep(0.03)
        raise AssertionError(f"run {run_id} was not claimed within {timeout}s")

    def ready_task(self, owner_id: str) -> tuple[str, dict]:
        g = self.domain_goal(owner_id)
        r = self.run_once_proc()
        self.assertEqual(r.returncode, 0, r.stderr)
        grow = self.db_one("SELECT current_task_id, current_task_version FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))
        self.assertIsNotNone(grow["current_task_id"])
        trow = self.db_one("SELECT task_id, version, condition_fingerprint FROM learning_tasks WHERE task_id = %s", (grow["current_task_id"],))
        return g["goal_id"], {"id": trow["task_id"], "version": trow["version"], "fingerprint": trow["condition_fingerprint"]}

    # ---- tests ----

    def test_parallel_workers_skip_locked_single_claim_and_single_commit(self):
        owners = [self.new_owner()[0] for _ in range(12)]
        goals = [self.domain_goal(uid, f"并发目标{i}") for i, uid in enumerate(owners)]
        procs = [
            subprocess.Popen(
                [sys.executable, "-B", "-m", "learning.worker", "--once"],
                cwd=str(APP_DIR), env=child_env(self.dsn), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            for _ in range(6)
        ]
        self._procs.extend(procs)
        for p in procs:
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err.decode("utf-8", errors="replace")[-1000:])
        self._procs.clear()

        for uid, g in zip(owners, goals):
            gid = g["goal_id"]
            rrow = self.db_one("SELECT status, claim_count, committed_revision FROM learning_runs WHERE run_id = %s", (g["run_id"],))
            self.assertEqual(rrow["status"], "committed")
            self.assertEqual(rrow["claim_count"], 1, "SKIP LOCKED failed: run claimed more than once concurrently")
            self.assertIsNotNone(rrow["committed_revision"])
            grow = self.db_one("SELECT revision, current_task_id, owner_id FROM learning_goals WHERE goal_id = %s", (gid,))
            self.assertEqual(grow["revision"], 2, "goal revision should be 1 (create) + 1 (worker commit)")
            self.assertIsNotNone(grow["current_task_id"])
            self.assertEqual(grow["owner_id"], uid)
            tcnt = self.db_one("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (gid,))["n"]
            self.assertEqual(tcnt, 1, "duplicate task created for goal")

    def test_injected_crash_after_claim_then_takeover_same_run_id(self):
        uid = self.new_owner()[0]
        g = self.domain_goal(uid)
        run_id = g["run_id"]

        # Real child process dies hard right after claiming (env-injected crash).
        crash_proc = subprocess.run(
            [sys.executable, "-B", "-m", "learning.worker", "--once", "--lease-seconds", "1.0"],
            cwd=str(APP_DIR), env=child_env(self.dsn, {"LEARNING_WORKER_CRASH_RUN_IDS": run_id}),
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(crash_proc.returncode, 1, f"expected injected crash exit 1, got {crash_proc.returncode}")
        row_after_crash = self.db_one("SELECT status, lease_token, claim_count, committed_revision FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(row_after_crash["status"], "running")
        self.assertIsNotNone(row_after_crash["lease_token"])
        self.assertEqual(row_after_crash["claim_count"], 1)
        self.assertIsNone(row_after_crash["committed_revision"])
        token_dead = row_after_crash["lease_token"]

        # Before lease expires, another worker must not steal the unexpired lease.
        r_early = self.run_once_proc(lease_seconds=5.0)
        self.assertEqual(r_early.returncode, 0, r_early.stderr)
        row_still = self.db_one("SELECT status, lease_token, claim_count FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(row_still["status"], "running")
        self.assertEqual(row_still["lease_token"], token_dead)
        self.assertEqual(row_still["claim_count"], 1)

        # Wait until DB clock passes lease expiry, then fresh worker takes over same run_id.
        rem = self.db_one("SELECT GREATEST(0, extract(epoch FROM (lease_expires_at - clock_timestamp()))) AS r FROM learning_runs WHERE run_id = %s", (run_id,))["r"]
        if float(rem) > 0:
            time.sleep(float(rem) + 0.2)

        r_takeover = self.run_once_proc(lease_seconds=10.0)
        self.assertEqual(r_takeover.returncode, 0, r_takeover.stderr)
        row_after = self.db_one("SELECT status, claim_count, committed_revision, lease_token FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(row_after["status"], "committed")
        self.assertEqual(row_after["claim_count"], 2)
        self.assertIsNotNone(row_after["committed_revision"])

        grow = self.db_one("SELECT revision, current_task_id FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))
        self.assertEqual(grow["revision"], 2)
        tcnt = self.db_one("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (g["goal_id"],))["n"]
        self.assertEqual(tcnt, 1)

        # Stale token from the dead worker must not overwrite committed state.
        from learning import db, domain

        with db.transaction(self.dsn) as conn:
            stale = domain.commit_run_step(conn, run_id, token_dead, "dead-worker-id")
        self.assertFalse(stale["committed"])
        grow2 = self.db_one("SELECT revision, current_task_id FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))
        self.assertEqual(grow2["revision"], 2)
        self.assertEqual(grow2["current_task_id"], grow["current_task_id"])

    def test_real_sigkill_during_compute_outside_db_lock_then_restart_takeover(self):
        uid = self.new_owner()[0]
        g = self.domain_goal(uid)
        run_id = g["run_id"]

        # Worker claims run and sleeps in compute phase (outside DB locks).
        p = self.spawn_worker(["--once", "--lease-seconds", "1.2"], {"LEARNING_WORKER_COMPUTE_DELAY_SECONDS": "30"})
        claimed = self.wait_run_running(run_id, timeout=10)
        token_a = claimed["lease_token"]

        # Prove worker holds NO row lock on the claimed run while computing:
        # another connection can lock the row NOWAIT immediately.
        locker = psycopg.connect(self.dsn, row_factory=dict_row)
        try:
            with locker.transaction():
                locked = locker.execute(
                    "SELECT run_id FROM learning_runs WHERE run_id = %s FOR UPDATE NOWAIT", (run_id,)
                ).fetchone()
                self.assertIsNotNone(locked)
        finally:
            locker.rollback()
            locker.close()

        # Hard-kill the real OS process (SIGKILL) after it has claimed the job.
        p.kill()
        rc = p.wait(timeout=10)
        self.assertEqual(rc, -9, f"expected SIGKILL returncode -9, got {rc}")
        if p._log_fh and not p._log_fh.closed:  # type: ignore[attr-defined]
            p._log_fh.close()

        still = self.db_one("SELECT status, lease_token, claim_count FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(still["status"], "running")
        self.assertEqual(still["lease_token"], token_a)
        self.assertEqual(still["claim_count"], 1)

        rem = self.db_one("SELECT GREATEST(0, extract(epoch FROM (lease_expires_at - clock_timestamp()))) AS r FROM learning_runs WHERE run_id = %s", (run_id,))["r"]
        if float(rem) > 0:
            time.sleep(float(rem) + 0.15)

        # Restart a new worker process -> recovers and commits the SAME run_id.
        r_new = self.run_once_proc(lease_seconds=10.0)
        self.assertEqual(r_new.returncode, 0, r_new.stderr)
        done = self.db_one("SELECT status, claim_count, committed_revision FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(done["status"], "committed")
        self.assertEqual(done["claim_count"], 2)
        self.assertIsNotNone(done["committed_revision"])
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (g["goal_id"],))["n"], 1)
        self.assertEqual(self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))["revision"], 2)

    def test_zombie_slow_worker_old_lease_token_cannot_overwrite_new_owner(self):
        uid = self.new_owner()[0]
        goal_id, task = self.ready_task(uid)
        grow = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))
        sub = self.domain_event(
            uid, goal_id, grow["revision"], "submit",
            {"direction": "up", "text": "僵尸测试原答"},
            task={"id": task["id"], "version": task["version"]},
        )
        submit_run = sub["run_id"]

        # Zombie worker A: slow compute (1.6s) with very short lease (0.4s).
        pa = self.spawn_worker(
            ["--once", "--lease-seconds", "0.4"],
            {"LEARNING_WORKER_COMPUTE_DELAY_SECONDS": "1.6"},
        )
        claimed = self.wait_run_running(submit_run, timeout=10)
        self.assertEqual(claimed["run_id"], submit_run)
        token_a = claimed["lease_token"]
        t0 = time.monotonic()

        # Let lease expire while zombie A is still sleeping/computing.
        rem = claimed["rem_lease"]
        if rem and float(rem) > 0:
            time.sleep(float(rem) + 0.15)

        # Worker B claims via expired lease and commits cleanly.
        rb = self.run_once_proc(lease_seconds=10.0)
        self.assertEqual(rb.returncode, 0, rb.stderr)
        row_b = self.db_one("SELECT status, claim_count, committed_revision FROM learning_runs WHERE run_id = %s", (submit_run,))
        self.assertEqual(row_b["status"], "committed")
        self.assertEqual(row_b["claim_count"], 2)
        committed_rev_b = row_b["committed_revision"]
        grow_b = self.db_one("SELECT revision, message, current_task_id FROM learning_goals WHERE goal_id = %s", (goal_id,))

        # Now let zombie A finish its 1.6s compute and attempt Step A / Step B.
        elapsed = time.monotonic() - t0
        if elapsed < 2.0:
            time.sleep(2.0 - elapsed)
        pa_rc = pa.wait(timeout=10)
        self.assertEqual(pa_rc, 0, "zombie --once worker should exit cleanly after failing fencing")
        if pa._log_fh and not pa._log_fh.closed:  # type: ignore[attr-defined]
            pa._log_fh.close()

        row_after = self.db_one("SELECT status, committed_revision FROM learning_runs WHERE run_id = %s", (submit_run,))
        self.assertEqual(row_after["status"], "committed")
        self.assertEqual(row_after["committed_revision"], committed_rev_b)
        grow_after = self.db_one("SELECT revision, message, current_task_id FROM learning_goals WHERE goal_id = %s", (goal_id,))
        self.assertEqual(grow_after["revision"], grow_b["revision"])
        self.assertEqual(grow_after["message"], grow_b["message"])
        self.assertEqual(grow_after["current_task_id"], grow_b["current_task_id"])
        self.assertIsNot(token_a, None)

    def test_newer_correct_supersedes_inflight_old_run_and_late_result_cannot_revive(self):
        uid = self.new_owner()[0]
        goal_id, task = self.ready_task(uid)
        grow = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))

        # Submit and let it fully assess/commit first so there IS an independent-looking basis row (pending in P1).
        s1 = self.domain_event(uid, goal_id, grow["revision"], "submit", {"direction": "up", "text": "先前通过的作答"}, task={"id": task["id"], "version": task["version"]})
        r1 = self.run_once_proc()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        aid1 = self.submit_attempt_for_run(uid, goal_id, s1["run_id"], "先前通过的作答")["attempt_id"]
        self.assertGreaterEqual(self.db_one("SELECT count(*) AS n FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (aid1,))["n"], 1)

        # Submit a second time to have a fresh in-flight submit run? Use another goal's fresh task for clean run.
        goal2, task2 = self.ready_task(uid)
        gr2 = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal2,))["revision"]
        s2 = self.domain_event(uid, goal2, gr2, "submit", {"direction": "up", "text": "运行中将被更正的作答"}, task={"id": task2["id"], "version": task2["version"]})
        sub_run2 = s2["run_id"]

        # Start slow worker with LONG lease so supersede comes from version/context, not lease expiry.
        pa = self.spawn_worker(["--once", "--lease-seconds", "20"], {"LEARNING_WORKER_COMPUTE_DELAY_SECONDS": "1.5"})
        claimed = self.wait_run_running(sub_run2, timeout=10)
        token_old = claimed["lease_token"]
        self.assertEqual(claimed["base_revision"], s2["revision"])
        t0 = time.monotonic()

        # Correct while old worker is computing -> immediate withdrawal + revision bump + supersede old run.
        snap_rev_now = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal2,))["revision"]
        aid2 = self.submit_attempt_for_run(uid, goal2, sub_run2, "运行中将被更正的作答")["attempt_id"]
        cres = self.domain_event(uid, goal2, snap_rev_now, "correct", {"attempt_id": aid2, "reason": "guessed"})
        rev_after_correct = cres["revision"]
        recheck_tid = self.db_one("SELECT current_task_id FROM learning_goals WHERE goal_id = %s", (goal2,))["current_task_id"]

        r_old_now = self.db_one("SELECT status FROM learning_runs WHERE run_id = %s", (sub_run2,))
        self.assertEqual(r_old_now["status"], "superseded")

        # Also evaluate via backfill -> withdrawn attempt still never gets valid assertion.
        from learning import db, domain
        with db.transaction(self.dsn) as conn:
            domain.recover_unassessed_attempts(conn, uid, goal2)
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (aid2,))["n"], 0)

        # Let slow old worker finish its compute and exit after failing stale commit.
        pa_rc = pa.wait(timeout=20)
        self.assertEqual(pa_rc, 0)
        if pa._log_fh and not pa._log_fh.closed:  # type: ignore[attr-defined]
            pa._log_fh.close()

        r_old_after = self.db_one("SELECT status, committed_revision FROM learning_runs WHERE run_id = %s", (sub_run2,))
        self.assertEqual(r_old_after["status"], "superseded")
        self.assertIsNone(r_old_after["committed_revision"])
        grow_after = self.db_one("SELECT revision, current_task_id FROM learning_goals WHERE goal_id = %s", (goal2,))
        self.assertGreaterEqual(grow_after["revision"], rev_after_correct)
        self.assertEqual(grow_after["current_task_id"], recheck_tid)

        # Direct late commit with old token -> rejected.
        with db.transaction(self.dsn) as conn:
            late = domain.commit_run_step(conn, sub_run2, token_old, "late-worker")
        self.assertFalse(late["committed"])
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (aid2,))["n"], 0)

    def test_retry_failed_steps_and_reuse_saved_assessment_and_answer(self):
        uid = self.new_owner()[0]
        goal_id, task = self.ready_task(uid)
        rev0 = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))["revision"]
        original_text = "失败重试沿用这段原答CANARY_RETRY"
        s = self.domain_event(uid, goal_id, rev0, "submit", {"direction": "down", "text": original_text}, task={"id": task["id"], "version": task["version"]})
        run_id = s["run_id"]

        # Non-retryable run (committed goal_create) rejected by retry.
        g_runs = self.db_all("SELECT run_id, status FROM learning_runs WHERE goal_id = %s", (goal_id,))
        committed_gid = next(r["run_id"] for r in g_runs if r["status"] == "committed")
        from learning import db, domain
        from learning.errors import DomainError
        with db.transaction(self.dsn) as conn:
            with self.assertRaises(DomainError) as ctx:
                domain.accept_event(conn, uid, goal_id, self._retry_model(self._retry_body(s["revision"], committed_gid)))
            self.assertEqual(ctx.exception.status_code, 409)

        # Worker fails this run BEFORE assessment.
        rf = self.run_once_proc({"LEARNING_WORKER_FAIL_RUN_IDS": run_id})
        self.assertEqual(rf.returncode, 0, rf.stderr)
        rrow = self.db_one("SELECT status, retryable, committed_revision, error_code FROM learning_runs WHERE run_id = %s", (run_id,))
        self.assertEqual(rrow["status"], "failed")
        self.assertIs(rrow["retryable"], True)
        self.assertIsNone(rrow["committed_revision"])
        self.assertNotIn(original_text, str(rrow["error_code"]))
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id IN (SELECT attempt_id FROM learning_attempts WHERE goal_id = %s)", (goal_id,))["n"], 0)

        # Answer fact was already persisted at receive and is not lost on failure.
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s AND text = %s", (goal_id, original_text))["n"], 1)

        # Retry creates a new run; same retry event_id idempotent.
        rev_fail = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))["revision"]
        retry_body = self._retry_body(rev_fail, run_id)
        with db.transaction(self.dsn) as conn:
            retry1 = domain.accept_event(conn, uid, goal_id, self._retry_model(retry_body))
        with db.transaction(self.dsn) as conn:
            retry_replay = domain.accept_event(conn, uid, goal_id, self._retry_model(retry_body))
        self.assertEqual(retry1, retry_replay)
        retry_run_id = retry1["run_id"]
        self.assertNotEqual(retry_run_id, run_id)

        rr = self.run_once_proc()
        self.assertEqual(rr.returncode, 0, rr.stderr)
        self.assertEqual(self.db_one("SELECT status FROM learning_runs WHERE run_id = %s", (retry_run_id,))["status"], "committed")
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_id,))["n"], 1, "retry duplicated attempt")

        # Post-assessment failure -> saved assessment reused by retry (no re-scoring, one assessment).
        task_now = self.db_one("SELECT current_task_id, current_task_version FROM learning_goals WHERE goal_id = %s", (goal_id,))
        task_row = self.db_one("SELECT task_id, version FROM learning_tasks WHERE task_id = %s AND version = %s", (task_now["current_task_id"], task_now["current_task_version"]))
        rev_now = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))["revision"]
        s2 = self.domain_event(uid, goal_id, rev_now, "submit", {"direction": "up", "text": "第二次提交评过一次后失败"}, task={"id": task_row["task_id"], "version": task_row["version"]})
        run2 = s2["run_id"]
        rfa = self.run_once_proc({"LEARNING_WORKER_FAIL_AFTER_ASSESS_RUN_IDS": run2})
        self.assertEqual(rfa.returncode, 0, rfa.stderr)
        self.assertEqual(self.db_one("SELECT status FROM learning_runs WHERE run_id = %s", (run2,))["status"], "failed")
        aid2 = self.submit_attempt_for_run(uid, goal_id, run2, "第二次提交评过一次后失败")["attempt_id"]
        before_retry_a = self.db_one("SELECT assessment_id FROM learning_assessments WHERE attempt_id = %s", (aid2,))
        self.assertIsNotNone(before_retry_a, "assessment step should have committed before injected post-assess failure")
        self.assertEqual(self.db_one("SELECT message FROM learning_goals WHERE goal_id = %s", (goal_id,))["message"], "回答已保存，正在核对。")

        rev_after_fail2 = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (goal_id,))["revision"]
        retry2 = self.domain_event(uid, goal_id, rev_after_fail2, "retry", {"failed_run_id": run2})
        rr2 = self.run_once_proc()
        self.assertEqual(rr2.returncode, 0, rr2.stderr)
        self.assertEqual(self.db_one("SELECT status FROM learning_runs WHERE run_id = %s", (retry2["run_id"],))["status"], "committed")
        after_retry_a = self.db_one("SELECT assessment_id FROM learning_assessments WHERE attempt_id = %s", (aid2,))
        self.assertEqual(after_retry_a["assessment_id"], before_retry_a["assessment_id"], "saved assessment must be reused")
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid2,))["n"], 1)

    def _retry_body(self, rev: int, failed_run_id: str) -> dict:
        return {"event_id": f"retry-{uuid.uuid4().hex}", "type": "retry", "expected_learning_revision": rev, "payload": {"failed_run_id": failed_run_id}}

    def _retry_model(self, body: dict):
        from learning.schemas import EventIn

        return EventIn.model_validate(body)

    def test_superseded_submit_unassessed_attempt_backfilled_once_and_goal_create_retry(self):
        from learning import db, domain

        uid = self.new_owner()[0]
        # 1. goal_create fails -> current_task None -> retry creates initial task once.
        g = self.domain_goal(uid)
        rf = self.run_once_proc({"LEARNING_WORKER_FAIL_RUN_IDS": g["run_id"]})
        self.assertEqual(rf.returncode, 0)
        self.assertIsNone(self.db_one("SELECT current_task_id FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))["current_task_id"])
        rev_fail = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))["revision"]
        self.domain_event(uid, g["goal_id"], rev_fail, "retry", {"failed_run_id": g["run_id"]})
        rr = self.run_once_proc()
        self.assertEqual(rr.returncode, 0, rr.stderr)
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (g["goal_id"],))["n"], 1)

        # 2. Submit A, then ask before worker runs -> submit run superseded, unassessed attempt backfilled once.
        grow_t = self.db_one("SELECT current_task_id, current_task_version FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))
        task = {"id": grow_t["current_task_id"], "version": grow_t["current_task_version"]}
        rev1 = self.db_one("SELECT revision FROM learning_goals WHERE goal_id = %s", (g["goal_id"],))["revision"]
        sa = self.domain_event(uid, g["goal_id"], rev1, "submit", {"direction": "down", "text": "未评提交后紧接提问"}, task=task)
        rev2 = sa["revision"]
        self.domain_event(uid, g["goal_id"], rev2, "ask", {"text": "补充提问"})
        self.assertEqual(self.db_one("SELECT status FROM learning_runs WHERE run_id = %s", (sa["run_id"],))["status"], "superseded")
        rw = self.run_once_proc()
        self.assertEqual(rw.returncode, 0, rw.stderr)
        aid = self.submit_attempt_for_run(uid, g["goal_id"], sa["run_id"], "未评提交后紧接提问")["attempt_id"]
        self.assertEqual(self.db_one("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid,))["n"], 1)
        self.assertTrue(all(a["state"] != "independent" for a in self.db_all("SELECT state FROM learning_assertions WHERE attempt_id = %s", (aid,))))
        with db.transaction(self.dsn) as conn:
            n_again = domain.recover_unassessed_attempts(conn, uid, g["goal_id"])
        self.assertEqual(n_again, 0)


if __name__ == "__main__":
    unittest.main()
