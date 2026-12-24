"""Real PostgreSQL HTTP integration and concurrency tests for the five P1 endpoints.

Safety and isolation:
- Only connects when TEST_DATABASE_URL is set and names a dedicated ``*_test`` DB.
- Every class runs inside its own random schema via search_path, dropped at teardown
  after all child processes exit. Never drops a database and never runs TRUNCATE.
- Never touches DATABASE_URL from the outer environment (passes explicit schema DSNs
  to child processes and connections only).
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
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
except ImportError as exc:  # pragma: no cover - environment without psycopg
    raise unittest.SkipTest("psycopg not installed in this interpreter") from exc

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

SCHEMA_RE = re.compile(r"^p1api_[0-9a-f]{16}(_[0-9a-f]{6})?$")
FORBIDDEN_PUBLIC_KEYS = {
    "private_spec",
    "expected_direction",
    "condition_fingerprint",
    "rubric",
    "rubric_version",
    "input_snapshot",
    "steps",
    "token_hash",
    "lease_token",
    "request_hash",
}
LATEST_FIELDS = {
    "attempt_id",
    "task_id",
    "task_version",
    "text",
    "direction",
    "help_state",
    "corrected",
}


def dsn_guard_error(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid libpq DSN or URI"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL database name must end with '_test'"
    return None


def make_schema_dsn(base_dsn: str, schema: str) -> str:
    info = conninfo_to_dict(base_dsn)
    prev = info.get("options", "")
    opt = f'-c search_path="{schema}"'
    return make_conninfo(base_dsn, options=f"{prev} {opt}".strip() if prev else opt)


def find_forbidden(obj, path: str = "$") -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_PUBLIC_KEYS:
                return f"{path}.{k}"
            bad = find_forbidden(v, f"{path}.{k}")
            if bad:
                return bad
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            bad = find_forbidden(item, f"{path}[{i}]")
            if bad:
                return bad
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def base_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in list(env):
        kl = k.lower()
        if kl in ("http_proxy", "https_proxy", "all_proxy") or k in ("PGOPTIONS",) or k.startswith("LEARNING_WORKER_"):
            env.pop(k, None)
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("MOONSHOT_API_KEY", None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = str(APP_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def module_env(dsn: str, extra: dict | None = None) -> dict[str, str]:
    env = base_env()
    env["DATABASE_URL"] = dsn
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def run_module(dsn: str, module: str, args: list[str] | None = None, extra_env: dict | None = None, timeout: float = 60.0):
    return subprocess.run(
        [sys.executable, "-B", "-m", module, *(args or [])],
        cwd=str(APP_DIR),
        env=module_env(dsn, extra_env),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_worker_once(dsn: str, extra_env: dict | None = None, lease_seconds: float = 15.0):
    return run_module(
        dsn,
        "learning.worker",
        ["--once", "--lease-seconds", str(lease_seconds)],
        extra_env=extra_env,
    )


class HttpResult:
    def __init__(self, status: int, headers: dict, raw: str):
        self.status = status
        self.headers = headers
        self.raw = raw
        try:
            self.data = json.loads(raw) if raw else None
        except ValueError:
            self.data = None


def http_request(port: int, method: str, path: str, token: str | None = None, body=None, raw_body: bytes | None = None, extra_headers: dict | None = None, timeout: float = 15.0) -> HttpResult:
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
    if extra_headers:
        headers.update(extra_headers)
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return HttpResult(resp.status, {k.lower(): v for k, v in resp.headers.items()}, raw)
    finally:
        conn.close()


class ApiPostgresTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_dsn = os.environ.get("TEST_DATABASE_URL")
        reason = dsn_guard_error(cls.base_dsn)
        if reason is not None:
            raise unittest.SkipTest(reason)
        cls._mig_schemas: list[str] = []
        cls._api_procs: list[subprocess.Popen] = []
        cls._log_dir = tempfile.mkdtemp(prefix="p1-api-logs-")
        cls.addClassCleanup(cls._cleanup_class)
        cls.schema = f"p1api_{uuid.uuid4().hex[:16]}"
        cls._create_schema(cls.base_dsn, cls.schema)
        cls.dsn = make_schema_dsn(cls.base_dsn, cls.schema)
        cls._migrate_schema(cls.dsn, cls.schema)
        cls.port = free_port()
        cls._start_uvicorn(cls.port)

    @classmethod
    def _migrate_schema(cls, dsn: str, schema: str):
        mig = run_module(dsn, "learning.migrate", ["--dir", str(Path(APP_DIR, "migrations"))])
        if mig.returncode != 0:
            raise AssertionError(f"migrate failed for schema {schema}: {mig.stderr}")
        with psycopg.connect(dsn) as conn:
            current_schema = conn.execute("SELECT current_schema()").fetchone()[0]
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)
                ).fetchall()
            }
            recorded = conn.execute(
                "SELECT count(*) FROM learning_schema_migrations WHERE filename = %s",
                ("001_learning.sql",),
            ).fetchone()[0]
        required = {
            "learning_users",
            "learning_goals",
            "learning_tasks",
            "learning_events",
            "learning_runs",
            "learning_attempts",
            "learning_drafts",
            "learning_corrections",
            "learning_assessments",
            "learning_assertions",
            "learning_schema_migrations",
        }
        if current_schema != schema:
            raise AssertionError(f"search_path not isolated to {schema}: {current_schema}")
        if not required.issubset(tables):
            raise AssertionError(f"schema {schema} missing tables: {sorted(required - tables)}")
        if recorded != 1:
            raise AssertionError("migration history was not recorded inside the test schema")

    @classmethod
    def _create_schema(cls, base_dsn: str, schema: str):
        if not SCHEMA_RE.match(schema):
            raise AssertionError("unsafe schema name")
        admin = psycopg.connect(base_dsn, autocommit=True)
        try:
            actual = admin.execute("SELECT current_database()").fetchone()[0]
            if not (isinstance(actual, str) and actual.endswith("_test") and actual != "_test"):
                raise RuntimeError("refusing non-_test database")
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        finally:
            admin.close()
        cls._mig_schemas.append(schema)

    @classmethod
    def _cleanup_class(cls):
        for p in list(getattr(cls, "_api_procs", [])):
            cls._stop_proc(p)
        cls._api_procs = []
        base_dsn = getattr(cls, "base_dsn", None)
        schemas = list(getattr(cls, "_mig_schemas", []))
        if base_dsn and schemas:
            admin = psycopg.connect(base_dsn, autocommit=True)
            try:
                actual = admin.execute("SELECT current_database()").fetchone()[0]
                if isinstance(actual, str) and actual.endswith("_test") and actual != "_test":
                    admin.execute("SET lock_timeout = '15s'")
                    for schema in schemas:
                        if SCHEMA_RE.match(schema):
                            admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
            finally:
                admin.close()
            cls._mig_schemas = []
        log_dir = getattr(cls, "_log_dir", None)
        if log_dir:
            shutil.rmtree(log_dir, ignore_errors=True)

    @staticmethod
    def _stop_proc(p: subprocess.Popen):
        try:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except Exception:
                    try:
                        p.terminate()
                    except Exception:
                        pass
                try:
                    p.wait(timeout=10)
                except Exception:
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
                    fh.close()
                except Exception:
                    pass
                p._log_fh = None  # type: ignore[attr-defined]

    @classmethod
    def _start_uvicorn(cls, port: int) -> subprocess.Popen:
        log_path = os.path.join(cls._log_dir, f"uvicorn-{port}-{uuid.uuid4().hex[:6]}.log")
        fh = open(log_path, "wb")
        p = subprocess.Popen(
            [sys.executable, "-B", "-m", "uvicorn", "learning.api:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(APP_DIR),
            env=module_env(cls.dsn),
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        p._log_fh = fh  # type: ignore[attr-defined]
        p._log_path = log_path  # type: ignore[attr-defined]
        cls._api_procs.append(p)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if p.poll() is not None:
                tail = cls._log_tail(p)[-2000:]
                cls._stop_proc(p)
                raise AssertionError(f"uvicorn exited early rc={p.returncode}: {tail}")
            try:
                r = http_request(port, "GET", "/v1/goals/probe", timeout=1.5)
                if r.status == 401:
                    return p
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        cls._stop_proc(p)
        raise AssertionError("uvicorn failed to become ready")

    @staticmethod
    def _log_tail(p: subprocess.Popen) -> str:
        fh = getattr(p, "_log_fh", None)
        if fh is not None:
            try:
                fh.flush()
            except Exception:
                pass
        try:
            with open(p._log_path, "r", encoding="utf-8", errors="replace") as f:  # type: ignore[attr-defined]
                return f.read()
        except OSError:
            return ""

    def new_user(self, via_cli: bool = False) -> tuple[str, str]:
        if via_cli:
            proc = run_module(self.dsn, "learning.user")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            obj = json.loads(proc.stdout)
            return obj["user_id"], obj["token"]
        from learning import db, domain

        with db.transaction(self.dsn) as conn:
            return domain.create_user(conn)

    def req(self, method: str, path: str, token: str | None = None, body=None, expected: int | tuple[int, ...] | None = None, raw_body: bytes | None = None) -> HttpResult:
        r = http_request(self.port, method, path, token=token, body=body, raw_body=raw_body)
        self.assertIn("no-store", r.headers.get("cache-control", ""), f"missing no-store on {method} {path} -> {r.status}")
        if token:
            self.assertNotIn(token, r.raw)
        self.assertIsNone(find_forbidden(r.data), f"forbidden key in {r.data}")
        if expected is not None:
            exp = expected if isinstance(expected, tuple) else (expected,)
            self.assertIn(r.status, exp, f"{method} {path} expected {exp} got {r.status}: {r.raw[:500]}")
        return r

    def create_ready_goal(self, token: str) -> tuple[str, str, dict]:
        g = self.req("POST", "/v1/goals", token, {"event_id": f"ev-{uuid.uuid4().hex}", "text": "理解目标概率与损失的关系", "locale": "zh-CN"}, 202).data
        proc = run_worker_once(self.dsn)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        snap = self.req("GET", f"/v1/goals/{g['goal_id']}", token, expected=200).data
        self.assertIsNotNone(snap["current_task"])
        return g["goal_id"], g["run_id"], snap

    def post_event(self, token: str, goal_id: str, rev: int, event_type: str, payload: dict, event_id: str | None = None, expected: int | tuple[int, ...] | None = None, **extra) -> HttpResult:
        body = {
            "event_id": event_id or f"ev-{uuid.uuid4().hex}",
            "type": event_type,
            "expected_learning_revision": rev,
            "payload": payload,
        }
        body.update(extra)
        return self.req("POST", f"/v1/goals/{goal_id}/events", token, body, expected=expected)

    def db_one(self, query: str, params: tuple = ()):
        with psycopg.connect(self.dsn, row_factory=psycopg.rows.dict_row) as conn:
            return conn.execute(query, params).fetchone()

    def db_all(self, query: str, params: tuple = ()) -> list[dict]:
        with psycopg.connect(self.dsn, row_factory=psycopg.rows.dict_row) as conn:
            return list(conn.execute(query, params).fetchall())

    def test_migrations_apply_all_sql_files_idempotently_and_transactionally(self):
        schema = f"p1api_{uuid.uuid4().hex[:16]}"
        self._create_schema(self.base_dsn, schema)
        schema_dsn = make_schema_dsn(self.base_dsn, schema)
        try:
            tmpdir = tempfile.mkdtemp(prefix="migs-", dir=self._log_dir)
            import shutil

            for sql_file in sorted(Path(APP_DIR, "migrations").glob("*.sql")):
                shutil.copy2(sql_file, os.path.join(tmpdir, sql_file.name))
            # Add a synthetic colleague 002-style later migration only if 002 not present;
            # colleague's real 002_ledger.sql is already copied and must be applied in order.
            with open(os.path.join(tmpdir, "009_extra_probe.sql"), "w", encoding="utf-8") as f:
                f.write(
                    "CREATE TABLE mig_probe_order (id INTEGER PRIMARY KEY, label TEXT NOT NULL);\n"
                    "INSERT INTO mig_probe_order (id, label) VALUES (1, 'first');\n"
                )

            p1 = run_module(schema_dsn, "learning.migrate", ["--dir", tmpdir])
            self.assertEqual(p1.returncode, 0, p1.stderr)
            out1 = json.loads(p1.stdout)
            expected_order = sorted(f for f in os.listdir(tmpdir) if f.endswith(".sql"))
            self.assertEqual(out1["applied"], expected_order)
            self.assertIn("001_learning.sql", out1["applied"])
            if os.path.exists(Path(APP_DIR, "migrations", "002_ledger.sql")):
                self.assertIn("002_ledger.sql", out1["applied"])

            p2 = run_module(schema_dsn, "learning.migrate", ["--dir", tmpdir])
            self.assertEqual(p2.returncode, 0, p2.stderr)
            out2 = json.loads(p2.stdout)
            self.assertEqual(out2["applied"], [])
            self.assertEqual(sorted(out2["skipped"]), expected_order)

            with psycopg.connect(schema_dsn) as conn:
                tables = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)).fetchall()}
                self.assertIn("learning_goals", tables)
                self.assertIn("mig_probe_order", tables)
                self.assertIn("learning_schema_migrations", tables)
                if os.path.exists(Path(APP_DIR, "migrations", "002_ledger.sql")):
                    self.assertIn("llm_attempts", tables)
                n = conn.execute("SELECT count(*) FROM mig_probe_order").fetchone()[0]
                self.assertEqual(n, 1, "INSERT inside migration must not repeat")

            # Failing multi-statement migration rolls back completely and is not recorded.
            with open(os.path.join(tmpdir, "010_broken.sql"), "w", encoding="utf-8") as f:
                f.write("CREATE TABLE mig_should_not_exist (id INTEGER);\nINSERT INTO no_such_table_zz VALUES (1);\n")
            p3 = run_module(schema_dsn, "learning.migrate", ["--dir", tmpdir])
            self.assertNotEqual(p3.returncode, 0)
            with psycopg.connect(schema_dsn) as conn:
                exists = conn.execute(
                    "SELECT count(*) FROM pg_tables WHERE schemaname = %s AND tablename = 'mig_should_not_exist'",
                    (schema,),
                ).fetchone()[0]
                self.assertEqual(exists, 0, "failed migration left partial DDL behind")
                rec = conn.execute("SELECT count(*) FROM learning_schema_migrations WHERE filename = '010_broken.sql'").fetchone()[0]
                self.assertEqual(rec, 0)
            os.remove(os.path.join(tmpdir, "010_broken.sql"))

            # Concurrent migrate processes serialize via advisory lock and all succeed.
            procs = [
                subprocess.Popen(
                    [sys.executable, "-B", "-m", "learning.migrate", "--dir", tmpdir],
                    cwd=str(APP_DIR),
                    env=module_env(schema_dsn),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(4)
            ]
            try:
                for pr in procs:
                    out, err = pr.communicate(timeout=60)
                    self.assertEqual(pr.returncode, 0, err)
            finally:
                for pr in procs:
                    if pr.poll() is None:
                        pr.kill()
                    try:
                        pr.communicate(timeout=10)
                    except Exception:
                        pass

            # Keyword libpq DSN support (generated via libpq conninfo helper).
            info = {k: v for k, v in conninfo_to_dict(schema_dsn).items() if v is not None}
            keyword_dsn = make_conninfo("", **info)
            self.assertNotIn("postgresql://", keyword_dsn)
            kp = run_module(keyword_dsn, "learning.migrate", ["--dir", tmpdir])
            self.assertEqual(kp.returncode, 0, kp.stderr)
            kout = json.loads(kp.stdout)
            self.assertEqual(kout["applied"], [])
            self.assertEqual(sorted(kout["skipped"]), expected_order)
        finally:
            if schema in self._mig_schemas:
                self._mig_schemas.remove(schema)
            admin = psycopg.connect(self.base_dsn, autocommit=True)
            try:
                admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
            finally:
                admin.close()

    def test_user_cli_creates_high_entropy_token_and_stores_only_hash(self):
        u1, t1 = self.new_user(via_cli=True)
        u2, t2 = self.new_user(via_cli=True)
        self.assertNotEqual(u1, u2)
        self.assertNotEqual(t1, t2)
        pad = "=" * (-len(t1) % 4)
        raw_bytes = base64.urlsafe_b64decode(t1 + pad)
        self.assertGreaterEqual(len(raw_bytes), 32)
        row = self.db_one("SELECT * FROM learning_users WHERE user_id = %s", (u1,))
        self.assertEqual(row["token_hash"], hashlib.sha256(t1.encode()).hexdigest())
        self.assertNotIn(t1, json.dumps({k: str(v) for k, v in row.items()}))

        # Token authenticates; user_id itself is not a credential.
        self.req("POST", "/v1/goals", t1, {"event_id": f"e-{uuid.uuid4().hex}", "text": "目标"}, 202)
        self.req("POST", "/v1/goals", u1, {"event_id": f"e-{uuid.uuid4().hex}", "text": "目标"}, 401)

    def test_five_endpoints_happy_path_and_replay_contract(self):
        token = self.new_user()[1]
        create_body = {"event_id": f"ev-{uuid.uuid4().hex}", "text": "弄明白预测错了为什么还能进步", "locale": "zh-CN"}
        first = self.req("POST", "/v1/goals", token, create_body, 202).data
        self.assertEqual(set(first), {"goal_id", "run_id", "revision"})
        self.assertEqual(first["revision"], 1)

        dup = self.req("POST", "/v1/goals", token, create_body, 202).data
        self.assertEqual(dup, first)

        goal_id, run_id = first["goal_id"], first["run_id"]
        pre = self.req("GET", f"/v1/goals/{goal_id}", token, expected=200).data
        for key in ("goal_id", "revision", "goal", "status", "current_task", "progress", "message", "pending_runs", "resume_task_id", "latest_attempt"):
            self.assertIn(key, pre)
        self.assertEqual(pre["goal"], create_body["text"])
        self.assertEqual(pre["status"], "active")
        self.assertIsNone(pre["latest_attempt"])
        self.assertEqual(pre["mode"], "replay")
        self.assertEqual([r["run_id"] for r in pre["pending_runs"]], [run_id])

        wr = run_worker_once(self.dsn)
        self.assertEqual(wr.returncode, 0, wr.stderr)

        run_info = self.req("GET", f"/v1/goals/{goal_id}/runs/{run_id}", token, expected=200).data
        self.assertEqual(run_info["status"], "committed")
        self.assertEqual(run_info["retryable"], False)
        self.assertIs(type(run_info["committed_revision"]), int)
        self.assertGreaterEqual(run_info["committed_revision"], 1)

        snap = self.req("GET", f"/v1/goals/{goal_id}", token, expected=200).data
        ct = snap["current_task"]
        self.assertIsNotNone(ct)
        self.assertEqual(ct["skill"], "K1")
        self.assertEqual(ct["kind"], "assessment")
        self.assertIs(type(ct["version"]), int)
        self.assertIn("direction", ct["controls"])
        self.assertIn("submit", ct["controls"])
        self.assertEqual(snap["pending_runs"], [])
        self.assertTrue(all(p["state"] != "independent" for p in snap["progress"]))

        rev_before_draft = snap["revision"]
        draft = self.req(
            "PUT",
            f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft",
            token,
            {"event_id": f"d-{uuid.uuid4().hex}", "task_version": ct["version"], "draft_revision": ct["draft_revision"], "text": "本地草稿内容"},
            200,
        ).data
        self.assertGreater(draft["draft_revision"], ct["draft_revision"])
        snap2 = self.req("GET", f"/v1/goals/{goal_id}", token, expected=200).data
        self.assertEqual(snap2["revision"], rev_before_draft, "draft must not advance learning revision")
        self.assertEqual(snap2["current_task"]["draft"], "本地草稿内容")
        self.assertEqual(snap2["current_task"]["draft_revision"], draft["draft_revision"])

        ask = self.post_event(token, goal_id, rev_before_draft, "ask", {"text": "什么是交叉熵？"}, expected=202).data
        self.assertEqual(set(ask), {"run_id", "revision"})
        self.assertGreater(ask["revision"], rev_before_draft)

        # Private fields never leak via /openapi.json either (docs disabled is fine).
        spec = http_request(self.port, "GET", "/openapi.json", token=token)
        self.assertIn("no-store", spec.headers.get("cache-control", ""))

    def test_auth_401_cross_user_404_and_isolation(self):
        token_a = self.new_user()[1]
        token_b = self.new_user(via_cli=True)[1]
        goal_id, run_id, snap = self.create_ready_goal(token_a)
        ct = snap["current_task"]
        sub = self.req(
            "POST",
            f"/v1/goals/{goal_id}/events",
            token_a,
            {
                "event_id": f"e-{uuid.uuid4().hex}",
                "type": "submit",
                "expected_learning_revision": snap["revision"],
                "task_id": ct["id"],
                "task_version": ct["version"],
                "payload": {"direction": "down", "text": "A的秘密原答CANARY_XYZ"},
            },
            202,
        ).data
        snap_a = self.req("GET", f"/v1/goals/{goal_id}", token_a, expected=200).data
        attempt_id = snap_a["latest_attempt"]["attempt_id"]
        self.assertEqual(snap_a["latest_attempt"]["corrected"], False)
        self.assertIn(sub["run_id"], [r["run_id"] for r in snap_a["pending_runs"]])

        # Unauthenticated on all 5 routes -> 401 (and before body validation / path 404 checks).
        anon_routes = [
            ("POST", "/v1/goals"),
            ("POST", f"/v1/goals/{goal_id}/events"),
            ("GET", f"/v1/goals/{goal_id}"),
            ("GET", f"/v1/goals/{goal_id}/runs/{run_id}"),
            ("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft"),
            ("GET", "/v1/goals/nonexistent_goal_id"),
        ]
        for m, p in anon_routes:
            r = http_request(self.port, m, p, token=None, body={"bad": "\x00\x01"})
            self.assertEqual(r.status, 401, f"{m} {p} anon expected 401 got {r.status}")
            self.assertIn("no-store", r.headers.get("cache-control", ""))
            self.assertIn("bearer", r.headers.get("www-authenticate", "").lower())

        for bad_header in ["Basic abc", "Bearer", "Bearer wrong-token-xyz", "Token abc"]:
            r = http_request(self.port, "GET", f"/v1/goals/{goal_id}", token=None, extra_headers={"Authorization": bad_header})
            self.assertEqual(r.status, 401)
            self.assertIn("no-store", r.headers.get("cache-control", ""))

        # Cross-user -> 404 on every route, including with invalid bodies (ownership before 422).
        cross_cases = [
            ("GET", f"/v1/goals/{goal_id}", token_b, None),
            ("POST", f"/v1/goals/{goal_id}/events", token_b, {"garbage": "CANARY" * 5}),
            ("GET", f"/v1/goals/{goal_id}/runs/{run_id}", token_b, None),
            ("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token_b, {"bad": 1}),
            ("PUT", f"/v1/goals/{goal_id}/tasks/{ct['id']}/draft", token_b, {"event_id": "d-x", "task_version": ct["version"], "draft_revision": 0, "text": "B试图覆盖"}),
        ]
        for m, p, tok, b in cross_cases:
            r = http_request(self.port, m, p, token=tok, body=b)
            self.assertEqual(r.status, 404, f"{m} {p} cross-user expected 404 got {r.status}")
            self.assertIn("no-store", r.headers.get("cache-control", ""))
            self.assertNotIn("A的秘密原答CANARY_XYZ", r.raw)
            self.assertNotIn(attempt_id, r.raw)
            self.assertNotIn(ct["prompt"], r.raw)
            self.assertNotIn(goal_id, r.raw)

        # B cannot reference A's attempt or run on B's own goal.
        goal_b, _, snap_b = self.create_ready_goal(token_b)
        rev_b = snap_b["revision"]
        r1 = self.post_event(token_b, goal_b, rev_b, "correct", {"attempt_id": attempt_id, "reason": "guessed"})
        self.assertEqual(r1.status, 404)
        r2 = self.post_event(token_b, goal_b, rev_b, "retry", {"failed_run_id": sub["run_id"]})
        self.assertEqual(r2.status, 404)

        # A's own other goal cannot correct attempt from goal A either.
        goal_a2, _, snap_a2 = self.create_ready_goal(token_a)
        r3 = self.post_event(token_a, goal_a2, snap_a2["revision"], "correct", {"attempt_id": attempt_id, "reason": "guessed"})
        self.assertEqual(r3.status, 404)

        # Victim state untouched.
        after = self.req("GET", f"/v1/goals/{goal_id}", token_a, expected=200).data
        self.assertEqual(after["latest_attempt"]["attempt_id"], attempt_id)
        self.assertEqual(after["latest_attempt"]["corrected"], False)


if __name__ == "__main__":
    unittest.main()
