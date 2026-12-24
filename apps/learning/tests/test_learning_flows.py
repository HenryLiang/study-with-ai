"""Real PostgreSQL state-flow, idempotency, conflict and 422 tests over HTTP."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import os
import re
import shutil
import signal
import socket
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
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
except ImportError as exc:
    raise unittest.SkipTest("psycopg not installed") from exc

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

SCHEMA_RE = re.compile(r"^p1flw_[0-9a-f]{16}$")
FORBIDDEN_KEYS = {
    "private_spec", "expected_direction", "condition_fingerprint", "rubric",
    "rubric_version", "input_snapshot", "steps", "token_hash", "lease_token", "request_hash",
}
LATEST_FIELDS = {
    "attempt_id", "task_id", "task_version", "text", "direction", "help_state", "corrected",
}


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


def find_forbidden(obj) -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_KEYS:
                return k
            if find_forbidden(v):
                return find_forbidden(v)
    elif isinstance(obj, list):
        for item in obj:
            if find_forbidden(item):
                return find_forbidden(item)
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def child_env(dsn: str) -> dict[str, str]:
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
    env["PYTHONPATH"] = str(APP_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def run_worker_once(dsn: str, extra_env: dict | None = None, lease_seconds: float = 15.0) -> subprocess.CompletedProcess:
    env = child_env(dsn)
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    return subprocess.run(
        [sys.executable, "-B", "-m", "learning.worker", "--once", "--lease-seconds", str(lease_seconds)],
        cwd=str(APP_DIR), env=env, capture_output=True, text=True, timeout=60,
    )


def http_req(port: int, method: str, path: str, token: str | None = None, body=None, raw_body: bytes | None = None, timeout: float = 20.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Accept": "application/json", "Connection": "close"}
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif raw_body is not None:
        payload = raw_body
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        st = resp.status
    finally:
        conn.close()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = None
    return st, hdrs, data, raw


class LearningFlowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_dsn = os.environ.get("TEST_DATABASE_URL")
        reason = dsn_guard_error(cls.base_dsn)
        if reason:
            raise unittest.SkipTest(reason)
        cls.schema = f"p1flw_{uuid.uuid4().hex[:16]}"
        cls._procs: list[subprocess.Popen] = []
        cls._api = None
        cls._tmp = tempfile.mkdtemp(prefix="p1-flows-")
        cls.port = free_port()
        cls._cleanup_ready = False
        cls.addClassCleanup(cls._cleanup_all)

        admin = psycopg.connect(cls.base_dsn, autocommit=True)
        try:
            dbname = admin.execute("SELECT current_database()").fetchone()[0]
            assert isinstance(dbname, str) and dbname.endswith("_test") and dbname != "_test"
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        finally:
            admin.close()
        cls.dsn = make_schema_dsn(cls.base_dsn, cls.schema)
        mig = subprocess.run(
            [sys.executable, "-B", "-m", "learning.migrate"], cwd=str(APP_DIR),
            env=child_env(cls.dsn), capture_output=True, text=True, timeout=60,
        )
        if mig.returncode != 0:
            raise AssertionError(f"migrate failed: {mig.stderr}")
        cls._start_api()

    @classmethod
    def _start_api(cls):
        fh = open(os.path.join(cls._tmp, f"uvicorn-{uuid.uuid4().hex[:8]}.log"), "wb")
        try:
            p = subprocess.Popen(
                [sys.executable, "-B", "-m", "uvicorn", "learning.api:app", "--host", "127.0.0.1", "--port", str(cls.port), "--log-level", "warning"],
                cwd=str(APP_DIR), env=child_env(cls.dsn), stdout=fh, stderr=subprocess.STDOUT, start_new_session=True,
            )
        except Exception:
            fh.close()
            raise
        cls._procs.append(p)
        cls._api = (p, fh)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if p.poll() is not None:
                cls._stop_api()
                raise AssertionError(f"uvicorn exited rc={p.returncode}")
            try:
                st, _, _, _ = http_req(cls.port, "GET", "/v1/goals/probe", timeout=1.5)
                if st == 401:
                    return
            except Exception:
                pass
            time.sleep(0.1)
        cls._stop_api()
        raise AssertionError("uvicorn not ready")

    @classmethod
    def _stop_api(cls):
        if cls._api is None:
            return
        p, fh = cls._api
        cls._api = None
        try:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except Exception:
                    p.terminate()
                try:
                    p.wait(timeout=10)
                except Exception:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except Exception:
                        p.kill()
                    p.wait(timeout=10)
            if p.poll() is None:
                p.wait(timeout=5)
        finally:
            if p in cls._procs:
                cls._procs.remove(p)
            fh.close()

    @classmethod
    def _cleanup_all(cls):
        cls._stop_api()
        for p in list(cls._procs):
            try:
                if p.poll() is None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except Exception:
                        p.kill()
                p.wait(timeout=5)
            except Exception:
                pass
            fh = getattr(p, "_log_fh", None)
            if fh is not None and not fh.closed:
                fh.close()
        cls._procs.clear()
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

    def setUp(self):
        self.assertIsNotNone(self._api, "API process should be running")
        self.assertIsNone(self._api[0].poll(), "API process died")

    # helpers
    def new_token(self) -> str:
        from learning import db, domain

        with db.transaction(self.dsn) as conn:
            _, token = domain.create_user(conn)
        return token

    def call(self, method: str, path: str, token: str | None = None, body=None, expect=None, raw_body: bytes | None = None):
        st, hdrs, data, raw = http_req(self.port, method, path, token=token, body=body, raw_body=raw_body)
        self.assertIn("no-store", hdrs.get("cache-control", ""))
        self.assertIsNone(find_forbidden(data), f"forbidden key in response: {raw[:300]}")
        if token:
            self.assertNotIn(token, raw)
        if expect is not None:
            exp = (expect,) if isinstance(expect, int) else expect
            self.assertIn(st, exp, f"{method} {path} -> {st}: {raw[:500]}")
        return st, data, raw

    def ready_goal(self, token: str) -> tuple[str, dict]:
        g = self.call("POST", "/v1/goals", token, {"event_id": f"e-{uuid.uuid4().hex}", "text": "理解 K1 损失变化"}, 202)[1]
        wr = run_worker_once(self.dsn)
        self.assertEqual(wr.returncode, 0, wr.stderr)
        snap = self.call("GET", f"/v1/goals/{g['goal_id']}", token, expect=200)[1]
        return g["goal_id"], snap

    def event(self, token: str, goal_id: str, rev: int, kind: str, payload: dict, task: dict | None = None, event_id: str | None = None, expect=202):
        body = {
            "event_id": event_id or f"e-{uuid.uuid4().hex}",
            "type": kind,
            "expected_learning_revision": rev,
            "payload": payload,
        }
        if task is not None:
            body["task_id"] = task["id"]
            body["task_version"] = task["version"]
        return self.call("POST", f"/v1/goals/{goal_id}/events", token, body, expect)

    def db_query(self, q: str, params: tuple = ()) -> list[dict]:
        with psycopg.connect(self.dsn, row_factory=psycopg.rows.dict_row) as conn:
            return list(conn.execute(q, params).fetchall())

    # ---- tests ----

    def test_strict_422_unsupported_and_no_input_echo_or_partial_writes(self):
        token = self.new_token()
        goal_id, snap = self.ready_goal(token)
        ct = snap["current_task"]
        rev = snap["revision"]
        MARKER = "SECRET_CANARY_INPUT_9f31a7_DO_NOT_ECHO"
        url = f"/v1/goals/{goal_id}/events"

        invalid_bodies = [
            # Unsupported in P1 / unknown events must be explicitly rejected (422).
            {"event_id": "x1", "type": "experiment", "expected_learning_revision": rev, "task_id": ct["id"], "task_version": ct["version"], "payload": {"tool": "loss_step@1", "version": 1, "input": {"text": MARKER}}},
            {"event_id": "x2", "type": MARKER, "expected_learning_revision": rev, "payload": {}},
            # Missing / null / wrong typed expected_learning_revision.
            {"event_id": "x3", "type": "ask", "payload": {"text": MARKER}},
            {**{"event_id": "x4", "type": "ask", "payload": {"text": "ok"}}, "expected_learning_revision": None},
            {"event_id": "x5", "type": "ask", "expected_learning_revision": "1", "payload": {"text": "ok"}},
            {"event_id": "x6", "type": "ask", "expected_learning_revision": True, "payload": {"text": "ok"}},
            {"event_id": "x7", "type": "ask", "expected_learning_revision": 1.5, "payload": {"text": "ok"}},
            {"event_id": "x8", "type": "ask", "expected_learning_revision": 0, "payload": {"text": "ok"}},
            # Payload errors with marker embedded in values or extra keys.
            {"event_id": "x9", "type": "ask", "expected_learning_revision": rev, "payload": {"text": MARKER, MARKER: "1"}},
            {"event_id": "x10", "type": "ask", "expected_learning_revision": rev, "payload": {"text": ""}},
            {"event_id": "x11", "type": "ask", "expected_learning_revision": rev, "payload": {"text": "bad\x00nul"}},
            {"event_id": "x12", "type": "submit", "expected_learning_revision": rev, "task_id": ct["id"], "task_version": ct["version"], "payload": {"direction": MARKER, "text": "x"}},
            {"event_id": "x13", "type": "submit", "expected_learning_revision": rev, "task_id": ct["id"], "task_version": ct["version"], "payload": {"direction": "up"}},
            {"event_id": "x14", "type": "submit", "expected_learning_revision": rev, "task_version": ct["version"], "payload": {"direction": "up", "text": "x"}},
            {"event_id": "x15", "type": "submit", "expected_learning_revision": rev, "task_id": ct["id"], "task_version": str(ct["version"]), "payload": {"direction": "up", "text": "x"}},
            {"event_id": "x16", "type": "help", "task_id": ct["id"], "task_version": ct["version"], "expected_learning_revision": rev, "payload": {"kind": MARKER}},
            {"event_id": "x17", "type": "help", "expected_learning_revision": rev, "payload": {"kind": "hint"}},
            {"event_id": "x18", "type": "correct", "expected_learning_revision": rev, "payload": {"attempt_id": "a-none"}},
            {"event_id": "x19", "type": "correct", "expected_learning_revision": rev, "payload": {"attempt_id": "a-none", "reason": "  "}},
            {"event_id": "x20", "type": "pause", "expected_learning_revision": rev, "payload": {"checkpoint_ref": 123}},
            {"event_id": "x21", "type": "retry", "expected_learning_revision": rev, "payload": {}},
            {"event_id": "x22", "type": "ask", "expected_learning_revision": rev, "rogue": MARKER, "payload": {"text": "ok"}},
            {"event_id": "", "type": "ask", "expected_learning_revision": rev, "payload": {"text": "ok"}},
        ]
        for body in invalid_bodies:
            st, _, raw = self.call("POST", url, token, body)
            self.assertEqual(st, 422, f"expected 422 got {st}: {raw[:200]}")
            self.assertNotIn(MARKER, raw, "422 response echoed raw input/marker")

        # Draft 422s.
        draft_url = f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft"
        for bad in [
            {"event_id": "d-b1", "task_version": ct["version"], "draft_revision": -1, "text": MARKER},
            {"event_id": "d-b2", "task_version": ct["version"], "draft_revision": "0", "text": MARKER},
            {"event_id": "d-b3", "task_version": ct["version"], "draft_revision": True, "text": MARKER},
            {"event_id": "d-b4", "task_version": "1", "draft_revision": 0, "text": MARKER},
            {"event_id": "d-b5", "task_version": ct["version"], "draft_revision": 0, "text": MARKER, MARKER: 1},
        ]:
            st, _, raw = self.call("PUT", draft_url, token, bad)
            self.assertEqual(st, 422)
            self.assertNotIn(MARKER, raw)

        # Goal create 422s.
        for bad in [
            {"event_id": f"e-{uuid.uuid4().hex}", "text": MARKER, "locale": "not a locale!!"},
            {"event_id": "e-bad", "text": ""},
            {"text": MARKER},
        ]:
            st, _, raw = self.call("POST", "/v1/goals", token, bad)
            self.assertEqual(st, 422)
            self.assertNotIn(MARKER, raw)

        # Malformed JSON -> 4xx (400 or 422) without echo or no-store loss.
        st, _, raw = self.call("POST", url, token, raw_body=b'{"event_id": "' + MARKER.encode() + b'", broken')
        self.assertIn(st, (400, 422))
        self.assertNotIn(MARKER, raw)

        # No facts, runs or revision changes from rejected inputs.
        after = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertEqual(after["revision"], rev)
        self.assertIsNone(after["latest_attempt"])
        self.assertEqual(self.db_query("SELECT attempt_id FROM learning_attempts WHERE goal_id = %s", (goal_id,)), [])
        self.assertEqual(self.db_query("SELECT draft_revision FROM learning_drafts WHERE goal_id = %s", (goal_id,)), [])
        runs_n = self.db_query("SELECT count(*) AS n FROM learning_runs WHERE goal_id = %s", (goal_id,))[0]["n"]
        self.assertEqual(runs_n, 1)

    def test_event_id_idempotency_across_routes_and_conflicts(self):
        token = self.new_token()
        eid = f"ev-shared-{uuid.uuid4().hex[:10]}"
        create_body = {"event_id": eid, "text": "幂等测试目标", "locale": "zh-CN"}
        r1 = self.call("POST", "/v1/goals", token, create_body, 202)[1]
        r2 = self.call("POST", "/v1/goals", token, create_body, 202)[1]
        self.assertEqual(r1, r2)
        goal_id = r1["goal_id"]

        # Prepare current task via worker, then verify same event_id on another route -> 409.
        run_worker_once(self.dsn)
        snap = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        ct = snap["current_task"]

        # Cross-route reuse with valid draft body on real task -> 409 (route differs in fingerprint).
        self.call(
            "PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token,
            {"event_id": eid, "task_version": ct["version"], "draft_revision": 0, "text": "跨路由"}, expect=409,
        )

        # Submit event idempotency: replay returns original run/revision even after goal advances.
        sub_eid = f"sub-{uuid.uuid4().hex[:10]}"
        sub_payload = {"direction": "up", "text": "原答文本冻结检查"}
        s1 = self.event(token, goal_id, snap["revision"], "submit", sub_payload, task=ct, event_id=sub_eid, expect=202)[1]
        s_replay = self.event(token, goal_id, snap["revision"], "submit", sub_payload, task=ct, event_id=sub_eid, expect=202)[1]
        self.assertEqual(s1, s_replay)
        run_worker_once(self.dsn)
        s_replay_after = self.event(token, goal_id, snap["revision"], "submit", sub_payload, task=ct, event_id=sub_eid, expect=202)[1]
        self.assertEqual(s_replay_after, s1, "replay after state advanced must return original run and revision")

        # Same event_id different body -> 409.
        for mod in (
            {"payload": {"direction": "up", "text": "改了文本"}},
            {"payload": {"direction": "down", "text": "原答文本冻结检查"}},
            {"expected_learning_revision": snap["revision"] + 99},
        ):
            body = {
                "event_id": sub_eid, "type": "submit", "expected_learning_revision": snap["revision"],
                "task_id": ct["id"], "task_version": ct["version"], "payload": sub_payload,
            }
            body.update(mod)
            self.call("POST", f"/v1/goals/{goal_id}/events", token, body, expect=409)

        # Only one attempt fact for sub_eid.
        rows = self.db_query("SELECT text, direction FROM learning_attempts WHERE event_id = %s", (sub_eid,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "原答文本冻结检查")

        # Draft idempotency and independent draft revision conflicts.
        d_eid = f"dr-{uuid.uuid4().hex[:10]}"
        d1 = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": d_eid, "task_version": ct["version"], "draft_revision": 0, "text": "草稿第一版"}, expect=200)[1]
        d1_again = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": d_eid, "task_version": ct["version"], "draft_revision": 0, "text": "草稿第一版"}, expect=200)[1]
        self.assertEqual(d1, d1_again)
        d2 = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": f"dr-{uuid.uuid4().hex}", "task_version": ct["version"], "draft_revision": d1["draft_revision"], "text": "草稿第二版"}, expect=200)[1]
        self.assertGreater(d2["draft_revision"], d1["draft_revision"])

        # Stale draft_revision -> 409 carrying readable current version & current content for reconciliation.
        _, conflict_body, _ = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": f"dr-{uuid.uuid4().hex}", "task_version": ct["version"], "draft_revision": d1["draft_revision"], "text": "旧版本写入"}, expect=409)
        self.assertEqual(conflict_body.get("draft_revision"), d2["draft_revision"])
        self.assertEqual(conflict_body.get("text"), "草稿第二版")

        # Replaying original draft event_id returns original response and does NOT overwrite newer draft.
        d1_replay = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": d_eid, "task_version": ct["version"], "draft_revision": 0, "text": "草稿第一版"}, expect=200)[1]
        self.assertEqual(d1_replay, d1)
        self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": d_eid, "task_version": ct["version"], "draft_revision": 0, "text": "不同内容"}, expect=409)
        snap_after = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertEqual(snap_after["current_task"]["draft"], "草稿第二版")

        # Stale expected_learning_revision on new event -> 409 with current revision readable.
        _, rev_conf, _ = self.post_stale_rev(token, goal_id, snap_after, ct)
        self.assertEqual(rev_conf.get("revision"), snap_after["revision"])

        # Cross-goal event_id reuse by same user -> 409.
        other_goal = self.call("POST", "/v1/goals", token, {"event_id": f"e-{uuid.uuid4().hex}", "text": "第二个目标"}, 202)[1]
        self.event(token, other_goal["goal_id"], 1, "ask", {"text": "跨目标复用"}, event_id=sub_eid, expect=409)

    def post_stale_rev(self, token: str, goal_id: str, snap: dict, ct: dict):
        return self.call(
            "POST", f"/v1/goals/{goal_id}/events", token,
            {
                "event_id": f"stale-{uuid.uuid4().hex}",
                "type": "submit",
                "expected_learning_revision": snap["revision"] + 5,
                "task_id": ct["id"],
                "task_version": ct["version"],
                "payload": {"direction": "up", "text": "过期版本"},
            },
            expect=409,
        )

    def test_concurrent_http_same_event_conflict_and_draft_race(self):
        token = self.new_token()
        # 16 concurrent POST /v1/goals with same event_id and identical body.
        create_body = {"event_id": f"conc-{uuid.uuid4().hex[:12]}", "text": "并发幂等目标"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            results = list(ex.map(lambda _: http_req(self.port, "POST", "/v1/goals", token=token, body=create_body), range(16)))
        for st, hdrs, data, _ in results:
            self.assertEqual(st, 202)
            self.assertIn("no-store", hdrs.get("cache-control", ""))
        goals = {r[2]["goal_id"] for r in results}
        run_ids = {r[2]["run_id"] for r in results}
        self.assertEqual(len(goals), 1)
        self.assertEqual(len(run_ids), 1)
        goal_id = next(iter(goals))

        run_worker_once(self.dsn)
        snap = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        ct = snap["current_task"]

        # 16 concurrent same submit event_id & body -> 1 attempt, identical run_id.
        sub_body = {
            "event_id": f"subc-{uuid.uuid4().hex[:12]}",
            "type": "submit",
            "expected_learning_revision": snap["revision"],
            "task_id": ct["id"],
            "task_version": ct["version"],
            "payload": {"direction": "up", "text": "并发同一提交"},
        }
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            sres = list(ex.map(lambda _: http_req(self.port, "POST", f"/v1/goals/{goal_id}/events", token=token, body=sub_body), range(16)))
        self.assertTrue(all(r[0] == 202 for r in sres), [r[0] for r in sres])
        self.assertEqual(len({r[2]["run_id"] for r in sres}), 1)
        attempts_n = self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_id,))[0]["n"]
        self.assertEqual(attempts_n, 1, "same event_id produced multiple attempts")

        # New goal for conflicting same-event-id race and version race.
        goal_id2, snap2 = self.ready_goal(token)
        ct2 = snap2["current_task"]

        same_eid = f"same-id-race-{uuid.uuid4().hex[:8]}"
        def submit_same_id_diff_body(i: int):
            body = {
                "event_id": same_eid,
                "type": "submit",
                "expected_learning_revision": snap2["revision"],
                "task_id": ct2["id"],
                "task_version": ct2["version"],
                "payload": {"direction": "up", "text": f"竞争内容{i}"},
            }
            return http_req(self.port, "POST", f"/v1/goals/{goal_id2}/events", token=token, body=body)

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            race1 = list(ex.map(submit_same_id_diff_body, range(12)))
        statuses1 = [r[0] for r in race1]
        self.assertEqual(statuses1.count(202), 1, statuses1)
        self.assertEqual(statuses1.count(409), 11, statuses1)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_id2,))[0]["n"], 1)

        # Different event_ids, all same expected_learning_revision -> one wins, rest 409.
        snap_mid = self.call("GET", f"/v1/goals/{goal_id2}", token, expect=200)[1]
        def submit_rev_race(i: int):
            body = {
                "event_id": f"rev-race-{uuid.uuid4().hex[:10]}",
                "type": "submit",
                "expected_learning_revision": snap_mid["revision"],
                "task_id": ct2["id"],
                "task_version": ct2["version"],
                "payload": {"direction": "up", "text": f"版本竞争{i}"},
            }
            return http_req(self.port, "POST", f"/v1/goals/{goal_id2}/events", token=token, body=body)
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            race2 = list(ex.map(submit_rev_race, range(10)))
        st2 = [r[0] for r in race2]
        self.assertEqual(st2.count(202), 1, st2)
        self.assertEqual(st2.count(409), 9, st2)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_id2,))[0]["n"], 2)

        # Draft race: all pass draft_revision=0 with distinct event_ids -> exactly one 200.
        draft_path = f"/v1/goals/{goal_id2}/tasks/{ct2['id']}/draft"
        def draft_race(i: int):
            return http_req(self.port, "PUT", draft_path, token=token, body={"event_id": f"drace-{uuid.uuid4().hex[:10]}", "task_version": ct2["version"], "draft_revision": 0, "text": f"草稿{i}"})
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            dres = list(ex.map(draft_race, range(10)))
        dst = [r[0] for r in dres]
        self.assertEqual(dst.count(200), 1, dst)
        self.assertEqual(dst.count(409), 9, dst)
        for st, _, data, _ in dres:
            if st == 409:
                self.assertIsInstance(data, dict)
                self.assertEqual(data.get("draft_revision"), 1)
                self.assertIn("text", data)
        final_draft = self.call("GET", f"/v1/goals/{goal_id2}", token, expect=200)[1]["current_task"]
        self.assertEqual(final_draft["draft_revision"], 1)
        self.assertIn(final_draft["draft"], {f"草稿{i}" for i in range(10)})

    def test_freeze_submit_help_correct_withdraw_pause_resume_ask_change_goal(self):
        token = self.new_token()
        goal_id, snap = self.ready_goal(token)
        ct = snap["current_task"]
        rev = snap["revision"]

        # 1. Submit: original answer visible immediately, NOT assessed until worker runs.
        sub_text = "第一次提交的原话：概率降低时损失增大"
        s = self.event(token, goal_id, rev, "submit", {"direction": "up", "text": sub_text}, task=ct, expect=202)[1]
        snap1 = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertEqual(snap1["revision"], s["revision"])
        la = snap1["latest_attempt"]
        self.assertEqual(set(la), LATEST_FIELDS)
        self.assertEqual(la["text"], sub_text)
        self.assertEqual(la["direction"], "up")
        self.assertIs(la["corrected"], False)
        self.assertIn(s["run_id"], [r["run_id"] for r in snap1["pending_runs"]])
        aid = la["attempt_id"]
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid,))[0]["n"], 0)
        self.assertEqual(snap1["message"], "回答已保存，正在核对。")

        # Draft save during pending submit does NOT supersede run or bump goal revision.
        rev_mid = snap1["revision"]
        d = self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": f"d-{uuid.uuid4().hex}", "task_version": ct["version"], "draft_revision": 0, "text": "作答时的草稿"}, expect=200)[1]
        snap_after_draft = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertEqual(snap_after_draft["revision"], rev_mid)
        r_still = self.call("GET", f"/v1/goals/{goal_id}/runs/{s['run_id']}", token, expect=200)[1]
        self.assertEqual(r_still["status"], "received")

        run_worker_once(self.dsn)
        r_done = self.call("GET", f"/v1/goals/{goal_id}/runs/{s['run_id']}", token, expect=200)[1]
        self.assertEqual(r_done["status"], "committed")
        self.assertIs(type(r_done["committed_revision"]), int)
        snap2 = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertTrue(all(p["state"] != "independent" for p in snap2["progress"]), snap2["progress"])
        self.assertIn(aid, [b for p in snap2["progress"] for b in p["basis"]])
        # Worker commit preserved draft (it belongs to same task if still current).
        self.assertEqual(self.db_query("SELECT text FROM learning_drafts WHERE goal_id = %s AND draft_revision = %s", (goal_id, d["draft_revision"]))[0]["text"], "作答时的草稿")

        # Second submission on same task freezes first (both attempts retained, seq 1/2).
        snap2_rev = snap2["revision"]
        ct_now = snap2["current_task"]
        self.event(token, goal_id, snap2_rev, "submit", {"direction": "down", "text": "第二次修改后的原答"}, task=ct_now, expect=202)[1]
        first_row = self.db_query("SELECT text, direction, seq FROM learning_attempts WHERE attempt_id = %s", (aid,))[0]
        self.assertEqual(first_row["text"], sub_text)
        self.assertEqual(first_row["direction"], "up")
        self.assertEqual(first_row["seq"], 1)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE task_id = %s", (ct_now["id"],))[0]["n"], 2)
        # Repeated empty worker --once does not create extra assessments for already assessed attempts.
        a1_assess = self.db_query("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid,))[0]["n"]
        run_worker_once(self.dsn)
        run_worker_once(self.dsn)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_assessments WHERE attempt_id = %s", (aid,))[0]["n"], a1_assess)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE attempt_id = %s", (aid,))[0]["n"], 1)

        # 2. correct withdraws synchronously, freezes original answer, inserts recheck task, worker idempotent.
        snap_before_c = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        latest_before = snap_before_c["latest_attempt"]
        corrected_aid = latest_before["attempt_id"]
        corrected_text = latest_before["text"]
        c_eid = f"c-{uuid.uuid4().hex[:10]}"
        c_res = self.event(token, goal_id, snap_before_c["revision"], "correct", {"attempt_id": corrected_aid, "reason": "guessed"}, event_id=c_eid, expect=202)[1]
        self.assertIn("run_id", c_res)
        snap_c = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertIs(snap_c["latest_attempt"]["corrected"], True)
        self.assertEqual(snap_c["latest_attempt"]["attempt_id"], corrected_aid)
        self.assertEqual(snap_c["latest_attempt"]["text"], corrected_text)
        self.assertNotIn(corrected_aid, [b for p in snap_c["progress"] for b in p["basis"]])
        self.assertTrue(all(p["state"] != "independent" for p in snap_c["progress"]))
        self.assertIsNotNone(snap_c["current_task"])
        self.assertEqual(snap_c["current_task"]["purpose"], "recheck")
        self.assertIsNotNone(snap_c["resume_task_id"])

        c_orig = self.db_query("SELECT text, direction FROM learning_attempts WHERE attempt_id = %s", (corrected_aid,))[0]
        self.assertEqual(c_orig["text"], corrected_text)
        bad_valid = self.db_query("SELECT count(*) AS n FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (corrected_aid,))[0]["n"]
        self.assertEqual(bad_valid, 0)

        # Replay correct event -> same response, no duplicate correction row.
        c_res2 = self.event(token, goal_id, snap_before_c["revision"], "correct", {"attempt_id": corrected_aid, "reason": "guessed"}, event_id=c_eid, expect=202)[1]
        self.assertEqual(c_res, c_res2)
        cn = self.db_query("SELECT count(*) AS n FROM learning_corrections WHERE attempt_id = %s AND reason = 'guessed'", (corrected_aid,))[0]["n"]
        self.assertGreaterEqual(cn, 1)
        tasks_before_worker = self.db_query("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (goal_id,))[0]["n"]
        run_worker_once(self.dsn)
        # Correct worker commit must not duplicate recheck tasks on restart/replay.
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_tasks WHERE goal_id = %s", (goal_id,))[0]["n"], tasks_before_worker)
        snap_c_after_w = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertNotIn(corrected_aid, [b for p in snap_c_after_w["progress"] for b in p["basis"]])
        self.assertIs(snap_c_after_w["latest_attempt"]["corrected"], True)

        # Late assessment recovery never revives withdrawn attempt.
        from learning import db, domain
        with db.transaction(self.dsn) as conn:
            domain.recover_unassessed_attempts(conn, self.db_query("SELECT owner_id FROM learning_goals WHERE goal_id = %s", (goal_id,))[0]["owner_id"], goal_id)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_assertions WHERE attempt_id = %s AND valid = TRUE", (corrected_aid,))[0]["n"], 0)

        # 3. help exposure conservative + failure vs unknown distinction + helped submit -> fresh condition.
        goal_h, snap_h = self.ready_goal(token)
        ct_h = snap_h["current_task"]
        self.event(token, goal_h, snap_h["revision"], "help", {"kind": "hint"}, task=ct_h, expect=202)
        snap_help = self.call("GET", f"/v1/goals/{goal_h}", token, expect=200)[1]
        self.assertNotEqual(snap_help["current_task"]["help_state"], "none")
        self.assertTrue(any(h["kind"] == "hint" and h["status"] == "delivered" and h["text"] for h in snap_help["current_task"]["helps"]))
        old_fp = self.db_query("SELECT condition_fingerprint FROM learning_tasks WHERE task_id = %s", (ct_h["id"],))[0]["condition_fingerprint"]
        # Submit helped answer with correct direction.
        priv = self.db_query("SELECT private_spec FROM learning_tasks WHERE task_id = %s", (ct_h["id"],))[0]["private_spec"]
        corr_dir = priv["expected_direction"]
        self.event(token, goal_h, snap_help["revision"], "submit", {"direction": corr_dir, "text": "提示后答对的方向"}, task=ct_h, expect=202)
        run_worker_once(self.dsn)
        snap_helped = self.call("GET", f"/v1/goals/{goal_h}", token, expect=200)[1]
        self.assertTrue(all(p["state"] != "independent" for p in snap_helped["progress"]))
        self.assertNotEqual(snap_helped["current_task"]["id"], ct_h["id"], "helped submit should present a fresh task")
        new_fp = self.db_query("SELECT condition_fingerprint FROM learning_tasks WHERE task_id = %s", (snap_helped["current_task"]["id"],))[0]["condition_fingerprint"]
        self.assertNotEqual(old_fp, new_fp, "new task must differ in substantive condition fingerprint")

        # Fresh task with failed-only exposure -> help_state remains 'none' and helps empty.
        token_f = self.new_token()
        goal_f, snap_f = self.ready_goal(token_f)
        ct_f = snap_f["current_task"]
        s_before_f = self.call("GET", f"/v1/goals/{goal_f}", token_f, expect=200)[1]
        self.assertEqual(s_before_f["current_task"]["help_state"], "none")
        self.assertEqual(s_before_f["current_task"]["helps"], [])
        frow = self.db_query("SELECT * FROM learning_tasks WHERE task_id = %s", (ct_f["id"],))[0]
        with psycopg.connect(self.dsn) as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO learning_help_exposures (exposure_id, owner_id, goal_id, task_id, task_version, condition_fingerprint, event_id, kind, origin, delivery_status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'hint', 'help', 'failed')",
                    (f"h_fail_{uuid.uuid4().hex[:8]}", frow["owner_id"], goal_f, ct_f["id"], ct_f["version"], frow["condition_fingerprint"], f"hf-{uuid.uuid4().hex[:8]}"),
                )
        s_failed = self.call("GET", f"/v1/goals/{goal_f}", token_f, expect=200)[1]
        self.assertEqual(s_failed["current_task"]["help_state"], "none")
        self.assertEqual(s_failed["current_task"]["helps"], [])
        with psycopg.connect(self.dsn) as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO learning_help_exposures (exposure_id, owner_id, goal_id, task_id, task_version, condition_fingerprint, event_id, kind, origin, delivery_status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'hint', 'help', 'unknown')",
                    (f"h_unk_{uuid.uuid4().hex[:8]}", frow["owner_id"], goal_f, ct_f["id"], ct_f["version"], frow["condition_fingerprint"], f"hu-{uuid.uuid4().hex[:8]}"),
                )
        s_unknown = self.call("GET", f"/v1/goals/{goal_f}", token_f, expect=200)[1]
        self.assertEqual(s_unknown["current_task"]["help_state"], "unknown")
        self.assertTrue(all(h["status"] != "unknown" or h["text"] is None for h in s_unknown["current_task"]["helps"]))

        # 4. pause/resume with draft preservation and stale submit rejection.
        goal_p, snap_p = self.ready_goal(token)
        ct_p = snap_p["current_task"]
        self.call("PUT", f"/v1/goals/{goal_p}/tasks/{ct_p['id']}/draft", token, {"event_id": f"dp-{uuid.uuid4().hex}", "task_version": ct_p["version"], "draft_revision": 0, "text": "暂停前的草稿"}, expect=200)
        snap_p1 = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        # Pending run before pause.
        ask_pending = self.event(token, goal_p, snap_p1["revision"], "ask", {"text": "暂停前发出的提问"}, expect=202)[1]
        snap_p2 = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.event(token, goal_p, snap_p2["revision"], "pause", {"checkpoint_ref": "stop-alpha"}, expect=202)
        snap_paused = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.assertEqual(snap_paused["status"], "paused")
        self.assertEqual(snap_paused["current_task"]["id"], ct_p["id"])
        self.assertEqual(snap_paused["current_task"]["draft"], "暂停前的草稿")
        self.assertEqual(self.call("GET", f"/v1/goals/{goal_p}/runs/{ask_pending['run_id']}", token, expect=200)[1]["status"], "superseded")
        cps = self.db_query("SELECT draft_text, ref, task_id FROM learning_checkpoints WHERE goal_id = %s AND ref = 'stop-alpha'", (goal_p,))
        self.assertEqual(len(cps), 1)
        self.assertEqual(cps[0]["draft_text"], "暂停前的草稿")

        # Submit while paused -> 409, no new attempt.
        self.event(token, goal_p, snap_paused["revision"], "submit", {"direction": "up", "text": "暂停时交卷"}, task=ct_p, expect=409)
        self.assertEqual(self.db_query("SELECT count(*) AS n FROM learning_attempts WHERE goal_id = %s", (goal_p,))[0]["n"], 0)
        run_worker_once(self.dsn)
        self.assertEqual(self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]["status"], "paused")

        # Resume -> active, current task & draft preserved, unknown checkpoint_ref -> 404.
        snap_paused2 = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.event(token, goal_p, snap_paused2["revision"], "resume", {"checkpoint_ref": "does-not-exist"}, expect=404)
        self.event(token, goal_p, snap_paused2["revision"], "resume", {"checkpoint_ref": "stop-alpha"}, expect=202)
        snap_res = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.assertEqual(snap_res["status"], "active")
        self.assertEqual(snap_res["current_task"]["id"], ct_p["id"])
        self.assertEqual(snap_res["current_task"]["draft"], "暂停前的草稿")
        run_worker_once(self.dsn)
        self.assertEqual(self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]["status"], "active")

        # 5. ask original text preserved + conservative help on task; change_goal updates text, keeps original_text.
        ask_text = "我想追问：概率最高词不变为什么损失会变？原话标记Q789"
        snap_q = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.event(token, goal_p, snap_q["revision"], "ask", {"text": ask_text}, expect=202)
        ev_rows = self.db_query("SELECT payload FROM learning_events WHERE goal_id = %s AND event_type = 'ask'", (goal_p,))
        self.assertTrue(any(r["payload"]["payload"]["text"] == ask_text for r in ev_rows))
        snap_ask = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.assertNotEqual(snap_ask["current_task"]["help_state"], "none", "ask during task conservatively records help")

        new_goal_text = "改为：只用 5 分钟弄懂目标概率和损失方向关系"
        snap_before_cg = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.event(token, goal_p, snap_before_cg["revision"], "change_goal", {"text": new_goal_text}, expect=202)
        run_worker_once(self.dsn)
        snap_cg = self.call("GET", f"/v1/goals/{goal_p}", token, expect=200)[1]
        self.assertEqual(snap_cg["goal"], new_goal_text)
        self.assertEqual(snap_cg["status"], "active")
        self.assertIsNotNone(snap_cg["current_task"])
        grow = self.db_query("SELECT original_text FROM learning_goals WHERE goal_id = %s", (goal_p,))[0]
        self.assertEqual(grow["original_text"], "理解 K1 损失变化")
        self.assertTrue(all(p["state"] != "independent" for p in snap_cg["progress"]))

    def test_api_restart_preserves_state_and_idempotent_replay(self):
        token = self.new_token()
        create_body = {"event_id": f"boot-{uuid.uuid4().hex}", "text": "重启恢复验证目标"}
        g = self.call("POST", "/v1/goals", token, create_body, 202)[1]
        goal_id = g["goal_id"]
        run_worker_once(self.dsn)
        snap1 = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        ct = snap1["current_task"]
        self.call("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token, {"event_id": f"bootd-{uuid.uuid4().hex}", "task_version": ct["version"], "draft_revision": 0, "text": "跨进程恢复草稿"}, expect=200)
        self.event(token, goal_id, snap1["revision"], "help", {"kind": "hint"}, task=ct, expect=202)
        snap_before_stop = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]

        self._stop_api()
        self._start_api()
        self.assertIsNone(self._api[0].poll())

        snap_after = self.call("GET", f"/v1/goals/{goal_id}", token, expect=200)[1]
        self.assertEqual(snap_after["revision"], snap_before_stop["revision"])
        self.assertEqual(snap_after["current_task"]["id"], ct["id"])
        self.assertEqual(snap_after["current_task"]["draft"], "跨进程恢复草稿")
        self.assertNotEqual(snap_after["current_task"]["help_state"], "none", "help state lost across restart")

        replay = self.call("POST", "/v1/goals", token, create_body, 202)[1]
        self.assertEqual(replay, g)
        runs_n = self.db_query("SELECT count(*) AS n FROM learning_runs WHERE goal_id = %s", (goal_id,))[0]["n"]
        self.assertEqual(runs_n, 2, "create + help only; restart must not add runs")


if __name__ == "__main__":
    unittest.main()
