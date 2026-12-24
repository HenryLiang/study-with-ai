"""End-to-end black-box HTTP smoke test for the P1 learning loop.

Run from apps/learning with a dedicated local PostgreSQL database whose name ends
with `_test`:

    TEST_DATABASE_URL=postgresql://study_p1_test:***@127.0.0.1:55433/study_p1_test \
        uv run --locked python -B -m unittest tests.test_http_smoke -v

Only Python stdlib is used for HTTP/CLI/assertions (`http.client` with no proxy and
no redirect handling); `psycopg` (already a project dependency) is used solely for
schema lifecycle and read-only/identity setup checks against TEST_DATABASE_URL.
Each run creates one random schema, passes a cloned DATABASE_URL carrying
`options=-c search_path="<schema>"` to child processes, and drops only that schema.
Missing or non-`_test` TEST_DATABASE_URL skips the live test without connecting.
"""

from __future__ import annotations

import ast
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict
except ImportError:
    psycopg = None  # type: ignore[assignment]
    sql = None  # type: ignore[assignment]
    conninfo_to_dict = None  # type: ignore[assignment]

APP_DIR = Path(__file__).resolve().parents[1]
SCHEMA_PREFIX = "http_smoke_"
SCHEMA_RE = re.compile(r"^http_smoke_[0-9a-f]{16}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
BEARER_RE = re.compile(r"(?i)\bbearer[ \t]+([A-Za-z0-9._~+/=-]{8,512})")
KEY_TOKEN_RE = re.compile(
    r"(?im)^\s*(?:export\s+)?[\"']?([a-z0-9_]*token[a-z0-9_]*|authorization|credential)[\"']?\s*[:=]\s*(.+?)\s*$"
)
INLINE_TOKEN_RE = re.compile(
    r"(?i)(?<![a-z0-9_])(?:token|access_token|bearer_token|credential|authorization)\s*[:=]\s*"
    r"[\"']?(?:bearer\s+)?([^\s\"'<>;,]{8,512})"
)
FORBIDDEN_PUBLIC_KEYS = frozenset(
    {
        "private_spec",
        "expected_direction",
        "condition_fingerprint",
        "rubric",
        "rubric_version",
        "input_snapshot",
        "steps",
        "token_hash",
    }
)
PRIORITY_TOKEN_KEYS = (
    "token",
    "access_token",
    "bearer_token",
    "auth_token",
    "local_token",
    "bearer",
    "authorization",
    "credential",
    "api_token",
)


def _dsn_parts(url: str) -> dict[str, str]:
    return conninfo_to_dict(url)


def dsn_guard_error(url: str | None) -> str | None:
    """Return None only for a libpq DSN/URI naming a dedicated `*_test` DB. Never echoes url."""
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


def dsn_for_schema(base_dsn: str, schema: str) -> str:
    """Clone base_dsn as a postgresql:// URI with libpq options setting search_path to schema."""
    if conninfo_to_dict is None:
        raise RuntimeError("psycopg is not installed")
    if not SCHEMA_RE.match(schema):
        raise ValueError("refusing unexpected schema name")
    info = dict(conninfo_to_dict(base_dsn))
    host = info.pop("host", None)
    port = info.pop("port", None)
    user = info.pop("user", None)
    password = info.pop("password", None)
    dbname = info.pop("dbname", None) or ""
    prev_opts = info.pop("options", None)
    opts = f'-c search_path="{schema}"'
    info["options"] = f"{prev_opts} {opts}" if prev_opts else opts

    socket_host = host is not None and host.startswith("/")
    if socket_host:
        info["host"] = host
        if port is not None:
            info["port"] = str(port)
        hostpart = ""
        portpart = ""
    else:
        hostpart = ""
        if host:
            hostpart = f"[{host}]" if ":" in host and not host.startswith("[") else host
        portpart = f":{port}" if port else ""

    userinfo = ""
    if user is not None:
        userinfo = urllib.parse.quote(user, safe="")
        if password is not None:
            userinfo += ":" + urllib.parse.quote(password, safe="")
        userinfo += "@"
    elif password is not None:
        userinfo = ":" + urllib.parse.quote(password, safe="") + "@"

    query = "&".join(
        f"{urllib.parse.quote(str(k), safe='')}={urllib.parse.quote(str(v), safe='')}"
        for k, v in sorted(info.items())
        if v is not None
    )
    uri = f"postgresql://{userinfo}{hostpart}{portpart}/{urllib.parse.quote(dbname, safe='')}"
    return f"{uri}?{query}" if query else uri


def _clean_token_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    v = ANSI_RE.sub("", value).strip().strip("\"'").strip()
    if v.lower().startswith("bearer "):
        v = v[7:].strip().strip("\"'").strip()
    if not v or ":" in v or len(v) < 8 or len(v) > 512 or any(c.isspace() for c in v):
        return None
    if v.lower() == "bearer":
        return None
    return v


def extract_token_candidates(stdout: str) -> list[str]:
    """Extract plausible Bearer token strings from learning.user output (JSON, KV, Bearer, plain)."""
    text = ANSI_RE.sub("", stdout or "").strip()
    out: list[str] = []

    def add(val: Any) -> None:
        v = _clean_token_value(val)
        if v is not None and v not in out:
            out.append(v)

    def from_obj(obj: Any) -> None:
        if isinstance(obj, dict):
            lowered = {str(k).lower(): v for k, v in obj.items()}
            for key in PRIORITY_TOKEN_KEYS:
                if key in lowered:
                    add(lowered[key])
            for k, v in obj.items():
                if str(k).lower() not in PRIORITY_TOKEN_KEYS and isinstance(v, (dict, list)):
                    from_obj(v)
        elif isinstance(obj, list):
            for item in obj:
                from_obj(item)

    parsed = False
    if text:
        try:
            from_obj(json.loads(text))
            parsed = True
        except Exception:
            pass
        if not parsed and text[0] in "{[":
            try:
                from_obj(ast.literal_eval(text))
            except Exception:
                pass
        if not parsed:
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    try:
                        from_obj(json.loads(line))
                    except Exception:
                        pass

    for m in BEARER_RE.finditer(text):
        add(m.group(1))

    for m in KEY_TOKEN_RE.finditer(text):
        key = m.group(1).lower()
        if key.endswith("token_type") or key == "token_type":
            continue
        add(m.group(2))

    for m in INLINE_TOKEN_RE.finditer(text):
        add(m.group(1))

    bare: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip().strip("\"'").strip()
        if not line or " " in line or "\t" in line:
            continue
        if line.lower().startswith("bearer "):
            add(line)
            continue
        if ":" in line or "=" in line or "/" in line:
            continue
        v = _clean_token_value(line)
        if v is not None and not re.fullmatch(r"u_[0-9a-f]{24}", v):
            bare.append(v)
    for v in reversed(bare):
        add(v)
    return out


def redact_text(text: str, secrets_list: list[str] | tuple[str, ...] = (), passwords: list[str] | None = None) -> str:
    s = str(text)
    for pw in passwords or []:
        if pw:
            s = s.replace(pw, "***")
            s = s.replace(urllib.parse.quote(pw, safe=""), "***")
            s = s.replace(urllib.parse.quote_plus(pw), "***")
    s = re.sub(r"(?i)(password\s*=\s*)(?:'[^']*'|\S+)", r"\1***", s)
    s = re.sub(r"://([^:/@\s]+):([^@\s]+)@", r"://\1:***@", s)
    s = re.sub(r"(?i)\b(bearer\s+)[^\s\"']+", r"\1***", s)
    for tok in sorted(secrets_list, key=len, reverse=True):
        if tok:
            s = s.replace(tok, "***")
    return s


def find_forbidden_key(obj: Any, forbidden: frozenset[str] = FORBIDDEN_PUBLIC_KEYS, prefix: str = "$") -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}"
            if isinstance(k, str) and k.lower() in forbidden:
                return path
            found = find_forbidden_key(v, forbidden, path)
            if found:
                return found
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            found = find_forbidden_key(item, forbidden, f"{prefix}[{i}]")
            if found:
                return found
    return None


class OfflineHttpSmokeHelperTests(unittest.TestCase):
    @unittest.skipIf(conninfo_to_dict is None, "psycopg not installed")
    def test_dsn_guard_only_accepts_dedicated_test_db_without_leaking_secret(self):
        secret = "SUPER_SECRET_PW_NEVER_LEAK_987"
        good = [
            "host=127.0.0.1 port=55433 user=study_p1_test dbname=study_p1_test",
            f"postgresql://study_p1_test:{secret}@127.0.0.1:55433/study_p1_test",
            "postgres://u:p%40ss@127.0.0.1:5432/my_test?sslmode=disable",
            "host=127.0.0.1 dbname='custom_test'",
        ]
        for dsn in good:
            self.assertIsNone(dsn_guard_error(dsn), msg="expected valid _test DSN")
        bad = [
            None,
            "",
            "   ",
            "host=127.0.0.1 dbname=study_p1_dev",
            "host=127.0.0.1 dbname=postgres",
            "host=127.0.0.1 dbname=_test",
            "host=127.0.0.1",
            "not a dsn = =",
        ]
        for dsn in bad:
            reason = dsn_guard_error(dsn)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, reason or "")

    @unittest.skipIf(conninfo_to_dict is None, "psycopg not installed")
    def test_dsn_for_schema_preserves_auth_db_and_sets_search_path_option(self):
        schema = SCHEMA_PREFIX + "0123456789abcdef"
        base = "postgresql://u%40ser:p%40ss%3Aword%2F%25@127.0.0.1:55433/study_p1_test?sslmode=disable"
        cloned = dsn_for_schema(base, schema)
        info = _dsn_parts(cloned)
        self.assertEqual(info["user"], "u@ser")
        self.assertEqual(info["password"], "p@ss:word/%")
        self.assertEqual(info["dbname"], "study_p1_test")
        self.assertEqual(info["port"], "55433")
        self.assertEqual(info["sslmode"], "disable")
        self.assertEqual(info["options"], f'-c search_path="{schema}"')
        self.assertIsNone(dsn_guard_error(cloned))

        kw = dsn_for_schema("host=127.0.0.1 port=5432 user=u dbname=db_test password='a b%2c'", schema)
        kw_info = _dsn_parts(kw)
        self.assertEqual(kw_info["password"], "a b%2c")
        self.assertEqual(kw_info["dbname"], "db_test")
        self.assertEqual(kw_info["options"], f'-c search_path="{schema}"')
        with self.assertRaises(ValueError):
            dsn_for_schema(base, "public")

    def test_extract_token_candidates_formats(self):
        tok = "tok_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789"
        uid = "u_0123456789abcdef01234567"
        formats = [
            tok,
            f"Bearer {tok}\n",
            f"user_id: {uid}\ntoken: {tok}\n",
            f"{uid}\n{tok}\n",
            json.dumps({"user_id": uid, "token": tok, "token_type": "bearer"}),
            json.dumps({"access_token": tok, "token_type": "bearer"}),
            json.dumps({"authorization": f"Bearer {tok}"}),
            json.dumps({"data": {"credentials": {"bearer_token": tok}}}),
            str({"user_id": uid, "token": tok}),
            f"Bearer token: {tok}\n",
            f"local token = {tok}",
        ]
        for text in formats:
            cands = extract_token_candidates(text)
            self.assertIn(tok, cands, msg=f"token not found for format {type(text).__name__}")
            self.assertNotIn("bearer", [c.lower() for c in cands])
        cands_json = extract_token_candidates(formats[4])
        self.assertEqual(cands_json[0], tok)
        self.assertEqual(extract_token_candidates("token_type: bearer\nuser_id: u_x\n"), [])

    def test_redact_and_forbidden_key_scanner(self):
        tok = "tok_secret_value_123456789"
        pw = "p@ss word/123"
        text = f"Bearer {tok} password={pw} postgresql://u:{urllib.parse.quote(pw, safe='')}@h/db {tok}"
        red = redact_text(text, [tok], [pw])
        self.assertNotIn(tok, red)
        self.assertNotIn(pw, red)
        self.assertNotIn(urllib.parse.quote(pw, safe=""), red)

        payload = {"current_task": {"id": "q1", "meta": [{"ok": 1, "private_spec": {"x": 1}}]}}
        found = find_forbidden_key(payload)
        self.assertIsNotNone(found)
        self.assertIn("private_spec", found or "")
        self.assertIsNone(find_forbidden_key({"current_task": {"id": "q1", "prompt": "公开题面"}}))


class HttpSmokeLiveTests(unittest.TestCase):
    def setUp(self) -> None:
        if psycopg is None or conninfo_to_dict is None:
            self.skipTest("psycopg is not installed")
        self._base_dsn = os.environ.get("TEST_DATABASE_URL")
        reason = dsn_guard_error(self._base_dsn)
        if reason is not None or self._base_dsn is None:
            self.skipTest(reason or "TEST_DATABASE_URL missing")

        info = _dsn_parts(self._base_dsn)
        self._expected_db = info["dbname"]
        self._db_passwords = [info["password"]] if info.get("password") else []
        self._secrets: list[str] = []
        self._procs: list[subprocess.Popen[str]] = []
        self._log_handles: list[Any] = []
        self._log_paths: list[str] = []
        self._extra_conns: list[Any] = []
        self._api: dict[str, Any] | None = None
        self._api_port: int = 0
        self._admin: Any = None
        self._schema_created = False
        self.schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self._tmp_dir = tempfile.mkdtemp(prefix="p1-http-smoke-")
        self.addCleanup(self._cleanup_all)

        self._admin = psycopg.connect(self._base_dsn, autocommit=True)
        actual_db = self._admin.execute("SELECT current_database()").fetchone()[0]
        self.assertIsInstance(actual_db, str)
        self.assertTrue(actual_db.endswith("_test") and actual_db != "_test", "connected DB is not a _test DB")
        self.assertEqual(actual_db, self._expected_db, "actual current_database() differs from DSN dbname")

        self._admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self._schema_created = True
        self._dsn = dsn_for_schema(self._base_dsn, self.schema)

        conn = psycopg.connect(self._dsn)
        try:
            row = conn.execute("SELECT current_schema(), current_database()").fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], self.schema, "cloned DATABASE_URL search_path did not select test schema")
        self.assertEqual(row[1], self._expected_db)

    # ---------- cleanup and process lifecycle ----------

    def _cleanup_all(self) -> None:
        errors: list[str] = []
        for proc in list(self._procs):
            self._terminate_proc_group(proc, errors)
        self._procs.clear()
        self._api = None

        for fh in self._log_handles:
            try:
                fh.close()
            except Exception:
                pass
        self._log_handles.clear()

        for conn in self._extra_conns:
            try:
                conn.close()
            except Exception:
                pass
        self._extra_conns.clear()

        try:
            if self._admin is not None and not self._admin.closed and self._schema_created:
                dbname = self._admin.execute("SELECT current_database()").fetchone()[0]
                if (
                    isinstance(dbname, str)
                    and dbname.endswith("_test")
                    and dbname == self._expected_db
                    and SCHEMA_RE.match(self.schema)
                ):
                    self._admin.execute("SET lock_timeout = '10s'")
                    self._admin.execute(
                        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema))
                    )
                else:
                    errors.append("refused DROP SCHEMA: database/schema guard failed")
        except Exception as exc:
            errors.append(f"drop schema failed: {self._redact(str(exc))}")
        finally:
            if self._admin is not None:
                try:
                    self._admin.close()
                except Exception:
                    pass

        shutil.rmtree(self._tmp_dir, ignore_errors=True)
        if errors:
            raise AssertionError("; ".join(errors))

    def _terminate_proc_group(self, proc: subprocess.Popen[Any], errors: list[str]) -> None:
        if proc.poll() is not None:
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception as exc:
            errors.append(f"SIGTERM failed: {exc!r}")
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    proc.kill()
                except Exception as exc:
                    errors.append(f"SIGKILL failed: {exc!r}")
            try:
                proc.wait(timeout=10)
            except Exception as exc:
                errors.append(f"process did not reap: {exc!r}")

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for k in list(env):
            if (
                k.lower() in ("http_proxy", "https_proxy", "all_proxy")
                or k == "PGOPTIONS"
                or k.startswith("LEARNING_WORKER_")
            ):
                env.pop(k, None)
        # Replay mode never calls a model; drop external API keys so no external call can authenticate.
        env.pop("DEEPSEEK_API_KEY", None)
        env.pop("MOONSHOT_API_KEY", None)
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        env["DATABASE_URL"] = self._dsn
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        prev_py = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(APP_DIR) + (os.pathsep + prev_py if prev_py else "")
        return env

    def _redact(self, text: str) -> str:
        return redact_text(text, self._secrets, self._db_passwords)

    def _run_module(self, module: str, args: list[str] | None = None, timeout: float = 60.0, label: str = "") -> tuple[str, str]:
        cmd = [sys.executable, "-B", "-m", module, *(args or [])]
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP_DIR),
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        self._procs.append(proc)
        timed_out = False
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate(timeout=15)
        finally:
            if proc in self._procs:
                self._procs.remove(proc)

        name = label or module
        if timed_out:
            raise AssertionError(f"{name} timed out after {timeout}s; stderr: {self._redact(err)[-1500:]}")
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"{name} exited rc={proc.returncode}; stderr: {self._redact(err)[-1500:]} "
            f"stdout(redacted): {self._redact(out)[-1000:]}",
        )
        return out, err

    def _start_api(self) -> None:
        self.assertIsNone(self._api, "API already running")
        port = self._free_port()
        fd, log_path = tempfile.mkstemp(prefix=f"uvicorn-{port}-", suffix=".log", dir=self._tmp_dir)
        fh = os.fdopen(fd, "wb")
        self._log_handles.append(fh)
        self._log_paths.append(log_path)
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "uvicorn",
            "learning.api:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP_DIR),
            env=self._child_env(),
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self._procs.append(proc)
        self._api = {"proc": proc, "port": port, "log_path": log_path, "fh": fh}
        self._api_port = port

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self._stop_api()
                raise AssertionError(
                    f"uvicorn exited during startup rc={proc.returncode}; log tail: {self._log_tail(log_path)}"
                )
            try:
                status, _, _ = self._http("GET", "/openapi.json", timeout=1.5)
                if isinstance(status, int) and 100 <= status < 600:
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        self._stop_api()
        raise AssertionError(f"uvicorn did not become ready in 30s; log tail: {self._log_tail(log_path)}")

    def _stop_api(self) -> None:
        api = self._api
        self._api = None
        if api is None:
            return
        proc = api["proc"]
        errors: list[str] = []
        self._terminate_proc_group(proc, errors)
        if proc in self._procs:
            self._procs.remove(proc)
        try:
            api["fh"].close()
        except Exception:
            pass
        if api["fh"] in self._log_handles:
            self._log_handles.remove(api["fh"])
        self.assertEqual(errors, [], msg=f"API stop errors: {errors}")

    def _restart_api(self) -> None:
        self._stop_api()
        self._start_api()

    @staticmethod
    def _log_tail(path: str, limit: int = 2500) -> str:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return "<log unreadable>"
        return text[-limit:]

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    # ---------- HTTP and DB helpers ----------

    def _http(
        self, method: str, path: str, token: str | None = None, body: dict[str, Any] | None = None, timeout: float = 10.0
    ) -> tuple[int, str, Any]:
        port = self._api_port
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        headers = {"Accept": "application/json", "Connection": "close"}
        payload: bytes | None = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
        finally:
            conn.close()
        data = None
        if raw.strip():
            try:
                data = json.loads(raw)
            except ValueError:
                data = None
        return status, raw, data

    def _expect_json(
        self,
        method: str,
        path: str,
        token: str | None,
        expected_status: int,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        status, raw, data = self._http(method, path, token=token, body=body)
        self.assertEqual(
            status,
            expected_status,
            msg=f"{method} {path} expected {expected_status} got {status}: {self._redact(raw[:600])}",
        )
        self.assertIsInstance(data, dict, msg=f"{method} {path} did not return JSON object: {self._redact(raw[:300])}")
        return data

    def _query_db(self, query: sql.Composed, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        cur = self._admin.execute(query, params)
        return list(cur.fetchall())

    def _user_id_for_token(self, token: str) -> str | None:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        q = sql.SQL("SELECT user_id FROM {}.{} WHERE token_hash = %s").format(
            sql.Identifier(self.schema), sql.Identifier("learning_users")
        )
        rows = self._query_db(q, (digest,))
        return str(rows[0][0]) if rows else None

    def _count_in_schema(self, table: str, goal_id: str) -> int:
        q = sql.SQL("SELECT count(*) FROM {}.{} WHERE goal_id = %s").format(
            sql.Identifier(self.schema), sql.Identifier(table)
        )
        return int(self._query_db(q, (goal_id,))[0][0])

    def _issue_token_via_cli(self, label: str) -> str:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "learning.user"],
            cwd=str(APP_DIR),
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        self._procs.append(proc)
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate(timeout=15)
            raise AssertionError(f"{label}: learning.user timed out")
        finally:
            if proc in self._procs:
                self._procs.remove(proc)
        if proc.returncode != 0:
            raise AssertionError(
                f"{label}: learning.user exited rc={proc.returncode}; stderr: {self._redact(err)[-1500:]}"
            )
        cands = extract_token_candidates(out)
        for tok in cands:
            self._secrets.append(tok)
        for tok in cands:
            if self._user_id_for_token(tok) is not None:
                return tok
        raise AssertionError(
            f"{label}: could not find a DB-backed Bearer token in learning.user output "
            f"({len(out)} bytes stdout, {len(cands)} candidates, none matching learning_users.token_hash)"
        )

    def _ensure_distinct_second_user(self, token_a: str) -> str:
        uid_a = self._user_id_for_token(token_a)
        self.assertIsNotNone(uid_a, "token A is not stored in learning_users")
        token_b: str | None = None
        try:
            cand = self._issue_token_via_cli("user B")
            uid_b = self._user_id_for_token(cand)
            if uid_b is not None and uid_b != uid_a:
                token_b = cand
        except AssertionError:
            token_b = None

        if token_b is None:
            token_b = secrets.token_urlsafe(32)
            uid_fallback = "u_smoke_" + uuid.uuid4().hex[:12]
            digest = hashlib.sha256(token_b.encode("utf-8")).hexdigest()
            q = sql.SQL("INSERT INTO {}.{} (user_id, token_hash) VALUES (%s, %s)").format(
                sql.Identifier(self.schema), sql.Identifier("learning_users")
            )
            self._admin.execute(q, (uid_fallback, digest))
        self._secrets.append(token_b)
        self.assertNotEqual(self._user_id_for_token(token_b), uid_a, "token B must map to a different user")
        return token_b

    def _assert_public_no_leak(self, obj: Any, raw: str, label: str) -> None:
        bad = find_forbidden_key(obj)
        self.assertIsNone(bad, msg=f"{label} leaked forbidden key at {bad}")
        self.assertNotIn("private_spec", raw, msg=f"{label} raw body contains private_spec")
        for tok in self._secrets:
            self.assertNotIn(tok, raw, msg=f"{label} response echoed a credential")

    # ---------- the smoke flow ----------

    def test_first_loop_http_smoke(self) -> None:
        # 1. Migrate isolated schema and issue local test identity A, then start API.
        self._run_module("learning.migrate", timeout=60, label="learning.migrate")
        token_a = self._issue_token_via_cli("user A")
        uid_a = self._user_id_for_token(token_a)
        self.assertIsNotNone(uid_a)
        self._start_api()

        create_body = {
            "event_id": f"evt-create-{uuid.uuid4().hex[:12]}",
            "text": "我想弄明白大模型训练里预测错了为什么还能进步",
            "locale": "zh-CN",
        }
        st, raw, _ = self._http("POST", "/v1/goals", token=None, body=create_body)
        self.assertEqual(st, 401, msg=f"unauthenticated POST /v1/goals must be 401, got {st}")

        # 2. Same goal creation twice -> same goal, same run, revision 1.
        first = self._expect_json("POST", "/v1/goals", token_a, 202, body=create_body)
        goal_id = first.get("goal_id")
        run_id = first.get("run_id")
        self.assertIsInstance(goal_id, str)
        self.assertTrue(goal_id)
        self.assertIsInstance(run_id, str)
        self.assertTrue(run_id)
        self.assertEqual(first.get("revision"), 1)

        dup = self._expect_json("POST", "/v1/goals", token_a, 202, body=create_body)
        self.assertEqual(dup.get("goal_id"), goal_id)
        self.assertEqual(dup.get("run_id"), run_id)
        self.assertEqual(dup.get("revision"), 1)

        # 3. Restart API process before worker runs; then independent worker --once.
        self._restart_api()
        self._run_module("learning.worker", ["--once"], timeout=60, label="learning.worker --once")

        run_path = f"/v1/goals/{goal_id}/runs/{run_id}"
        deadline = time.monotonic() + 10.0
        run_info: dict[str, Any] = {}
        run_raw = ""
        while True:
            st, run_raw, data = self._http("GET", run_path, token=token_a)
            self.assertEqual(st, 200, msg=f"GET run failed status={st}: {self._redact(run_raw[:400])}")
            self.assertIsInstance(data, dict)
            run_info = data
            if run_info.get("status") in ("committed", "failed", "cancelled", "superseded") or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        self.assertEqual(run_info.get("run_id"), run_id)
        self.assertEqual(run_info.get("goal_id"), goal_id)
        self.assertEqual(run_info.get("status"), "committed", msg=f"run status: {self._redact(run_raw[:400])}")
        self.assertIs(type(run_info.get("retryable")), bool)
        committed_rev = run_info.get("committed_revision")
        self.assertIs(type(committed_rev), int)
        self.assertGreaterEqual(committed_rev, 1)
        self._assert_public_no_leak(run_info, run_raw, "run status")

        # 4. Snapshot matches goal and exposes public K1 task without private fields.
        goal_path = f"/v1/goals/{goal_id}"
        snap = self._expect_json("GET", goal_path, token_a, 200)
        self.assertEqual(snap.get("goal_id"), goal_id)
        self.assertEqual(snap.get("goal"), create_body["text"])
        self.assertIs(type(snap.get("revision")), int)
        self.assertGreaterEqual(snap["revision"], 1)
        self.assertEqual(snap.get("status"), "active")
        self.assertEqual(snap.get("pending_runs"), [])
        ct = snap.get("current_task")
        self.assertIsInstance(ct, dict, msg="current_task must exist after goal_create worker commit")
        task_id = ct.get("id")
        task_ver = ct.get("version")
        self.assertIsInstance(task_id, str)
        self.assertTrue(task_id)
        self.assertIs(type(task_ver), int)
        self.assertGreaterEqual(task_ver, 1)
        self.assertEqual(ct.get("skill"), "K1")
        self.assertEqual(ct.get("kind"), "assessment")
        self.assertIsInstance(ct.get("prompt"), str)
        self.assertTrue(ct.get("prompt"))
        self.assertIsInstance(ct.get("controls"), list)
        self.assertIn("direction", ct["controls"])
        self.assertIn("submit", ct["controls"])
        self._assert_public_no_leak(snap, json.dumps(snap, ensure_ascii=False), "snapshot")

        # 5. PUT draft -> independent draft revision, learning revision not advanced.
        rev_after_worker = snap["revision"]
        cur_draft_rev = ct.get("draft_revision", 0)
        self.assertIs(type(cur_draft_rev), int)
        draft_text = f"本机草稿恢复标记-{uuid.uuid4().hex[:12]}：先比较目标概率前后变化。"
        draft_body = {
            "event_id": f"evt-draft-{uuid.uuid4().hex[:12]}",
            "task_version": task_ver,
            "draft_revision": cur_draft_rev,
            "text": draft_text,
        }
        draft_path = f"{goal_path}/tasks/{task_id}/draft"
        draft_out = self._expect_json("PUT", draft_path, token_a, 200, body=draft_body)
        saved_draft_rev = draft_out.get("draft_revision")
        self.assertIs(type(saved_draft_rev), int)
        self.assertGreater(saved_draft_rev, cur_draft_rev)
        self.assertEqual(draft_out.get("task_version"), task_ver)

        snap_after_draft = self._expect_json("GET", goal_path, token_a, 200)
        self.assertEqual(snap_after_draft.get("revision"), rev_after_worker, "draft must not advance learning revision")
        self.assertEqual(snap_after_draft["current_task"].get("draft"), draft_text)
        self.assertEqual(snap_after_draft["current_task"].get("draft_revision"), saved_draft_rev)

        # 6. Cross-user and unauthenticated isolation (B cannot read or overwrite A's objects).
        token_b = self._ensure_distinct_second_user(token_a)
        cross_requests = [
            ("GET", goal_path, None),
            ("GET", goal_path, token_b),
            ("GET", run_path, token_b),
            ("POST", f"{goal_path}/events", token_b),
        ]
        for method, path, tok in cross_requests:
            body = None
            if method == "POST":
                body = {
                    "event_id": f"evt-cross-{uuid.uuid4().hex[:12]}",
                    "type": "pause",
                    "expected_learning_revision": 1,
                    "payload": {},
                }
            st, raw_b, data_b = self._http(method, path, token=tok, body=body)
            expected = 401 if tok is None else 404
            self.assertEqual(
                st,
                expected,
                msg=f"{method} {path} token_kind={'anon' if tok is None else 'B'} expected {expected}, got {st}",
            )
            self.assertNotIn(draft_text, raw_b, msg="cross-user response leaked draft text")
            self.assertNotIn(ct["prompt"], raw_b, msg="cross-user response leaked task prompt")
            if isinstance(data_b, dict):
                self.assertIsNone(find_forbidden_key(data_b))

        st_put, raw_put, _ = self._http("PUT", draft_path, token=token_b, body=draft_body)
        self.assertEqual(st_put, 404, msg="user B PUT on A draft must return 404")
        self.assertNotIn(draft_text, raw_put)
        st_put_anon, _, _ = self._http("PUT", draft_path, token=None, body=draft_body)
        self.assertEqual(st_put_anon, 401)

        b_create_body = {
            "event_id": f"evt-b-{uuid.uuid4().hex[:12]}",
            "text": "B 自己的回放学习目标",
            "locale": "zh-CN",
        }
        b_goal = self._expect_json("POST", "/v1/goals", token_b, 202, body=b_create_body)
        self.assertNotEqual(b_goal.get("goal_id"), goal_id)
        b_snap = self._expect_json("GET", f"/v1/goals/{b_goal['goal_id']}", token_b, 200)
        self.assertEqual(b_snap.get("goal_id"), b_goal["goal_id"])
        b_snap_raw = json.dumps(b_snap, ensure_ascii=False)
        self.assertNotIn(goal_id, b_snap_raw)
        self.assertNotIn(draft_text, b_snap_raw)
        self.assertNotIn(create_body["text"], b_snap_raw)
        self._assert_public_no_leak(b_snap, b_snap_raw, "user B snapshot")

        # A's draft and revision survived B's attempts.
        snap_mid = self._expect_json("GET", goal_path, token_a, 200)
        self.assertEqual(snap_mid.get("revision"), rev_after_worker)
        self.assertEqual(snap_mid["current_task"].get("draft"), draft_text)
        self.assertEqual(snap_mid["current_task"].get("draft_revision"), saved_draft_rev)

        # 7. Restart API after draft save -> recover draft, original goal/run/version not re-advanced.
        self._restart_api()
        snap_after_restart = self._expect_json("GET", goal_path, token_a, 200)
        self.assertEqual(snap_after_restart.get("goal_id"), goal_id)
        self.assertEqual(snap_after_restart.get("goal"), create_body["text"])
        self.assertEqual(snap_after_restart.get("revision"), rev_after_worker)
        self.assertEqual(snap_after_restart.get("pending_runs"), [])
        ct2 = snap_after_restart.get("current_task")
        self.assertIsInstance(ct2, dict)
        self.assertEqual(ct2.get("id"), task_id)
        self.assertEqual(ct2.get("version"), task_ver)
        self.assertEqual(ct2.get("draft"), draft_text)
        self.assertEqual(ct2.get("draft_revision"), saved_draft_rev)
        self._assert_public_no_leak(snap_after_restart, json.dumps(snap_after_restart, ensure_ascii=False), "recovered snapshot")

        run_after = self._expect_json("GET", run_path, token_a, 200)
        self.assertEqual(run_after.get("status"), "committed")
        self.assertEqual(run_after.get("committed_revision"), committed_rev)

        replay_after_restart = self._expect_json("POST", "/v1/goals", token_a, 202, body=create_body)
        self.assertEqual(replay_after_restart.get("goal_id"), goal_id)
        self.assertEqual(replay_after_restart.get("run_id"), run_id)
        self.assertEqual(replay_after_restart.get("revision"), 1)

        snap_final = self._expect_json("GET", goal_path, token_a, 200)
        self.assertEqual(snap_final.get("revision"), rev_after_worker)
        self.assertEqual(snap_final["current_task"].get("draft"), draft_text)

        st_b_final, _, _ = self._http("GET", goal_path, token=token_b)
        self.assertEqual(st_b_final, 404)

        # DB-level confirmation inside our own schema only: no duplicate run, no evaluation triggered.
        self.assertEqual(self._count_in_schema("learning_runs", goal_id), 1)
        self.assertEqual(self._count_in_schema("learning_attempts", goal_id), 0)
        self.assertEqual(self._count_in_schema("learning_assessments", goal_id), 0)


if __name__ == "__main__":
    unittest.main()
