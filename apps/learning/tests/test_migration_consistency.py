"""Migration history consistency and legacy-001 upgrade regression tests.

Offline guard/hash checks always run. Live tests require a dedicated ``*_test``
TEST_DATABASE_URL and use only random isolated schemas created and dropped here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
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

MIGRATIONS_DIR = APP_DIR / "migrations"
EXPECTED_001_SHA256 = "f124b3fbb59aea2845bf6a9371a286c624d158f641b10fef2a245ad57e860637"
SCHEMA_PREFIX = "migcon_"
SCHEMA_RE = re.compile(r"^migcon_[0-9a-f]{16}$")


def dsn_guard_error(url: str | None) -> str | None:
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
    if not SCHEMA_RE.match(schema):
        raise ValueError("refusing unexpected schema name")
    info = conninfo_to_dict(base_dsn)
    existing = info.get("options") or ""
    search_opt = f'-c search_path="{schema}"'
    opts = f"{existing} {search_opt}".strip() if existing else search_opt
    return make_conninfo(base_dsn, options=opts)


class OfflineMigrationConsistencyTests(unittest.TestCase):
    def test_001_restored_exact_sha_and_no_insert_seq(self):
        raw = (MIGRATIONS_DIR / "001_learning.sql").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), EXPECTED_001_SHA256)
        self.assertNotIn(b"insert_seq", raw)

    def test_dsn_guard_and_schema_dsn_never_leak_or_accept_non_test(self):
        secret = "MIGCON_SECRET_PW_SHOULD_NOT_LEAK_123"
        self.assertIsNone(dsn_guard_error(f"postgresql://u:{secret}@127.0.0.1:5432/mig_test"))
        for bad in (
            None,
            "",
            "not a dsn = =",
            f"postgresql://u:{secret}@127.0.0.1:5432/study_p1",
            "host=127.0.0.1 dbname=test_mig",
            "host=127.0.0.1 dbname=_test",
        ):
            reason = dsn_guard_error(bad)
            self.assertIsNotNone(reason)
            self.assertNotIn(secret, reason or "")
        if make_conninfo is not None:
            schema = SCHEMA_PREFIX + "0123456789abcdef"
            scoped = dsn_for_schema("host=127.0.0.1 dbname=mig_test user=u", schema)
            self.assertIn(f'search_path="{schema}"', conninfo_to_dict(scoped)["options"])
            for bad_schema in ("public", "migcon_bad", 'migcon_"x'):
                with self.assertRaises(ValueError):
                    dsn_for_schema("dbname=mig_test", bad_schema)


_BASE_DSN = os.environ.get("TEST_DATABASE_URL")
_GUARD_REASON = dsn_guard_error(_BASE_DSN)


@unittest.skipIf(
    psycopg is None or _GUARD_REASON is not None,
    _GUARD_REASON if _GUARD_REASON is not None else "psycopg not installed",
)
class MigrationConsistencyPostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        assert _BASE_DSN is not None
        self._base_dsn = _BASE_DSN
        self._expected_db = conninfo_to_dict(self._base_dsn).get("dbname")
        self._schemas: list[str] = []
        self._tmpdirs: list[str] = []
        self.admin = psycopg.connect(self._base_dsn, autocommit=True)
        actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
        if not (isinstance(actual_db, str) and actual_db.endswith("_test")):
            self.admin.close()
            raise AssertionError("refusing non-_test database")
        if self._expected_db is not None and actual_db != self._expected_db:
            self.admin.close()
            raise AssertionError("current_database() differs from guarded TEST_DATABASE_URL")
        self.addCleanup(self._cleanup)
        self.schema, self.dsn = self._new_schema()
        self.dir = self._new_tmpdir()

    def _cleanup(self) -> None:
        for d in self._tmpdirs:
            shutil.rmtree(d, ignore_errors=True)
        try:
            actual_db = self.admin.execute("SELECT current_database()").fetchone()[0]
            if actual_db == self._expected_db and str(actual_db).endswith("_test"):
                self.admin.execute("SET lock_timeout = '10s'")
                for schema in self._schemas:
                    if not SCHEMA_RE.match(schema):
                        raise AssertionError("refusing to drop unexpected schema")
                    self.admin.execute(
                        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
                    )
        finally:
            self.admin.close()

    def _new_schema(self) -> tuple[str, str]:
        schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self._schemas.append(schema)
        dsn = dsn_for_schema(self._base_dsn, schema)
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SELECT current_schema() AS s, current_database() AS d").fetchone()
            if row[0] != schema or row[1] != self._expected_db:
                raise AssertionError("schema-scoped DSN failed isolation check")
        return schema, dsn

    def _new_tmpdir(self) -> str:
        d = tempfile.mkdtemp(prefix="migcon_migs_")
        self._tmpdirs.append(d)
        return d

    def _copy_sql(self, directory: str, *names: str) -> None:
        for name in names:
            shutil.copyfile(MIGRATIONS_DIR / name, Path(directory) / name)

    def _run_cli(self, dsn: str, directory: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["DATABASE_URL"] = dsn
        env["PYTHONPATH"] = str(APP_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, "-B", "-m", "learning.migrate", "--dir", str(directory)],
            cwd=str(APP_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _assert_no_secret_leak(self, text: str, extra_forbidden: tuple[str, ...] = ()) -> None:
        self.assertNotIn(self._base_dsn, text)
        pw = conninfo_to_dict(self._base_dsn).get("password") or os.environ.get("PGPASSWORD")
        if pw and len(pw) >= 4:
            self.assertNotIn(pw, text)
        for item in extra_forbidden:
            if item:
                self.assertNotIn(item, text)

    def _ok_json(self, proc: subprocess.CompletedProcess) -> dict[str, Any]:
        self._assert_no_secret_leak(proc.stderr)
        self.assertEqual(proc.returncode, 0, f"rc={proc.returncode} stderr={proc.stderr}")
        return json.loads(proc.stdout)

    def _tables(self, dsn: str | None = None) -> set[str]:
        with psycopg.connect(dsn or self.dsn) as conn:
            return {
                r[0]
                for r in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                ).fetchall()
            }

    def _history(self, dsn: str | None = None) -> list[tuple]:
        with psycopg.connect(dsn or self.dsn) as conn:
            return list(
                conn.execute(
                    "SELECT filename, sha256, applied_at FROM learning_schema_migrations ORDER BY filename"
                ).fetchall()
            )

    def _column_names(self, table: str, dsn: str | None = None) -> list[str]:
        with psycopg.connect(dsn or self.dsn) as conn:
            return [
                r[0]
                for r in conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = %s "
                    "ORDER BY ordinal_position",
                    (table,),
                ).fetchall()
            ]

    def test_fresh_db_first_second_and_repeat_runs(self):
        self._copy_sql(self.dir, "001_learning.sql", "002_ledger.sql")
        out1 = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(out1["applied"], ["001_learning.sql", "002_ledger.sql"])
        self.assertEqual(out1["skipped"], [])

        for _ in range(2):
            out = self._ok_json(self._run_cli(self.dsn, self.dir))
            self.assertEqual(out["applied"], [])
            self.assertEqual(out["skipped"], ["001_learning.sql", "002_ledger.sql"])

        tables = self._tables()
        self.assertIn("learning_attempts", tables)
        self.assertIn("llm_attempts", tables)
        self.assertNotIn("insert_seq", self._column_names("learning_attempts"))
        hist = self._history()
        self.assertEqual([h[0] for h in hist], ["001_learning.sql", "002_ledger.sql"])
        for name, digest, _ in hist:
            expected = hashlib.sha256((Path(self.dir) / name).read_bytes()).hexdigest()
            self.assertEqual(digest, expected)

    def test_modified_applied_sql_plus_new_migration_neither_executes_then_recovers(self):
        self._copy_sql(self.dir, "001_learning.sql")
        self._ok_json(self._run_cli(self.dsn, self.dir))
        hist_before = self._history()

        original_001 = (MIGRATIONS_DIR / "001_learning.sql").read_bytes()
        tamper_canary = "SQL_TAMPER_CANARY_CONTENT_8d31"
        tamper_table = "mig_tamper_ddl_canary_tbl"
        tampered = original_001 + (
            f"\nCREATE TABLE {tamper_table} (id INTEGER);\n-- {tamper_canary}\n"
        ).encode("utf-8")
        (Path(self.dir) / "001_learning.sql").write_bytes(tampered)
        self._copy_sql(self.dir, "002_ledger.sql")

        proc = self._run_cli(self.dsn, self.dir)
        self._assert_no_secret_leak(proc.stderr, (tamper_canary, tamper_table, "CREATE TABLE"))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("migration_checksum_mismatch", proc.stderr)
        self.assertIn("001_learning.sql", proc.stderr)
        self.assertLessEqual(len(proc.stderr.strip().splitlines()), 2)

        tables = self._tables()
        self.assertNotIn(tamper_table, tables)
        self.assertNotIn("llm_attempts", tables)
        self.assertEqual(self._history(), hist_before, "history rows must not be rewritten")

        from learning.migrate import MigrationHistoryError, run_migrations

        with self.assertRaises(MigrationHistoryError) as ctx:
            run_migrations(self.dsn, self.dir)
        self.assertEqual(ctx.exception.code, "migration_checksum_mismatch")
        self.assertEqual(ctx.exception.filename, "001_learning.sql")

        (Path(self.dir) / "001_learning.sql").write_bytes(original_001)
        recovered = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(recovered["applied"], ["002_ledger.sql"])
        self.assertEqual(recovered["skipped"], ["001_learning.sql"])
        self.assertIn("llm_attempts", self._tables())
        self.assertNotIn(tamper_table, self._tables())
        after_hist = self._history()
        self.assertEqual(after_hist[0][:2], hist_before[0][:2])
        self.assertEqual(after_hist[0][2], hist_before[0][2])

        original_002 = (MIGRATIONS_DIR / "002_ledger.sql").read_bytes()
        (Path(self.dir) / "002_ledger.sql").write_bytes(original_002 + b"\n-- tamper 002\n")
        Path(self.dir, "003_extra.sql").write_text(
            "CREATE TABLE mig_after_002_probe (id INTEGER);\n", encoding="utf-8"
        )
        hist_12 = self._history()
        p2 = self._run_cli(self.dsn, self.dir)
        self._assert_no_secret_leak(p2.stderr)
        self.assertEqual(p2.returncode, 1)
        self.assertIn("migration_checksum_mismatch", p2.stderr)
        self.assertIn("002_ledger.sql", p2.stderr)
        self.assertNotIn("mig_after_002_probe", self._tables())
        self.assertEqual(self._history(), hist_12)

        (Path(self.dir) / "002_ledger.sql").write_bytes(original_002)
        rec2 = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(rec2["applied"], ["003_extra.sql"])
        self.assertEqual(rec2["skipped"], ["001_learning.sql", "002_ledger.sql"])
        self.assertIn("mig_after_002_probe", self._tables())

    def test_missing_applied_file_blocks_new_migration_then_restore_succeeds(self):
        self._copy_sql(self.dir, "001_learning.sql", "002_ledger.sql")
        self._ok_json(self._run_cli(self.dsn, self.dir))
        hist_before = self._history()

        missing_bytes = (Path(self.dir) / "001_learning.sql").read_bytes()
        (Path(self.dir) / "001_learning.sql").unlink()
        Path(self.dir, "003_after_missing.sql").write_text(
            "CREATE TABLE mig_after_missing_tbl (id INTEGER);\n", encoding="utf-8"
        )

        proc = self._run_cli(self.dsn, self.dir)
        self._assert_no_secret_leak(proc.stderr)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("migration_missing", proc.stderr)
        self.assertIn("001_learning.sql", proc.stderr)
        self.assertNotIn("mig_after_missing_tbl", self._tables())
        self.assertIn("learning_goals", self._tables())
        self.assertEqual(self._history(), hist_before)

        (Path(self.dir) / "001_learning.sql").write_bytes(missing_bytes)
        recovered = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(recovered["applied"], ["003_after_missing.sql"])
        self.assertEqual(recovered["skipped"], ["001_learning.sql", "002_ledger.sql"])
        self.assertIn("mig_after_missing_tbl", self._tables())

    def test_abnormal_history_rejected_before_any_new_migration(self):
        schema_a, dsn_a = self._new_schema()
        dir_a = self._new_tmpdir()
        self._copy_sql(dir_a, "001_learning.sql")
        self._ok_json(self._run_cli(dsn_a, dir_a))
        with psycopg.connect(dsn_a, autocommit=True) as conn:
            conn.execute(
                "UPDATE learning_schema_migrations SET sha256 = %s WHERE filename = %s",
                ("not-a-valid-sha", "001_learning.sql"),
            )
        Path(dir_a, "002_ledger.sql").write_bytes((MIGRATIONS_DIR / "002_ledger.sql").read_bytes())
        pa = self._run_cli(dsn_a, dir_a)
        self._assert_no_secret_leak(pa.stderr, ("not-a-valid-sha",))
        self.assertEqual(pa.returncode, 1)
        self.assertIn("migration_history_invalid", pa.stderr)
        self.assertIn("001_learning.sql", pa.stderr)
        self.assertNotIn("llm_attempts", self._tables(dsn_a))

        schema_b, dsn_b = self._new_schema()
        dir_b = self._new_tmpdir()
        self._copy_sql(dir_b, "001_learning.sql")
        Path(dir_b, "009_later.sql").write_text(
            "CREATE TABLE mig_009_later (id INTEGER);\n", encoding="utf-8"
        )
        self._ok_json(self._run_cli(dsn_b, dir_b))
        self._copy_sql(dir_b, "002_ledger.sql")
        Path(dir_b, "010_never.sql").write_text(
            "CREATE TABLE mig_010_never (id INTEGER);\n", encoding="utf-8"
        )
        pb = self._run_cli(dsn_b, dir_b)
        self._assert_no_secret_leak(pb.stderr)
        self.assertEqual(pb.returncode, 1, pb.stderr)
        self.assertIn("migration_history_invalid", pb.stderr)
        self.assertIn("file=009_later.sql", pb.stderr)
        self.assertNotIn("llm_attempts", self._tables(dsn_b))
        self.assertNotIn("mig_010_never", self._tables(dsn_b))

        schema_c, dsn_c = self._new_schema()
        dir_c = self._new_tmpdir()
        self._copy_sql(dir_c, "001_learning.sql")
        self._ok_json(self._run_cli(dsn_c, dir_c))
        with psycopg.connect(dsn_c, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO learning_schema_migrations (filename, sha256) VALUES (%s, %s)",
                ("../escape.sql", "0" * 64),
            )
        Path(dir_c, "002_ledger.sql").write_bytes((MIGRATIONS_DIR / "002_ledger.sql").read_bytes())
        pc = self._run_cli(dsn_c, dir_c)
        self._assert_no_secret_leak(pc.stderr)
        self.assertEqual(pc.returncode, 1)
        self.assertIn("migration_history_invalid", pc.stderr)
        self.assertIn("escape.sql", pc.stderr)
        self.assertNotIn("llm_attempts", self._tables(dsn_c))

    def test_transaction_rollback_and_per_migration_order_preserved(self):
        self._copy_sql(self.dir, "001_learning.sql", "002_ledger.sql")
        Path(self.dir, "003_ok.sql").write_text(
            "CREATE TABLE mig_tx_ok_tbl (id INTEGER PRIMARY KEY);\n"
            "INSERT INTO mig_tx_ok_tbl (id) VALUES (1);\n",
            encoding="utf-8",
        )
        sql_canary = "no_such_table_canary_77"
        Path(self.dir, "004_broken.sql").write_text(
            f"CREATE TABLE mig_tx_partial_tbl (id INTEGER);\n"
            f"INSERT INTO {sql_canary} (id) VALUES (1);\n",
            encoding="utf-8",
        )
        proc = self._run_cli(self.dsn, self.dir)
        self._assert_no_secret_leak(proc.stderr, (sql_canary, "mig_tx_partial_tbl", "INSERT INTO"))
        self.assertEqual(proc.returncode, 1, proc.stderr)

        tables = self._tables()
        self.assertIn("mig_tx_ok_tbl", tables)
        self.assertNotIn("mig_tx_partial_tbl", tables)
        hist_names = [h[0] for h in self._history()]
        self.assertEqual(
            hist_names, ["001_learning.sql", "002_ledger.sql", "003_ok.sql"]
        )
        with psycopg.connect(self.dsn) as conn:
            n = conn.execute("SELECT count(*) FROM mig_tx_ok_tbl").fetchone()[0]
        self.assertEqual(n, 1)

        Path(self.dir, "004_broken.sql").write_text(
            "INSERT INTO mig_tx_ok_tbl (id) VALUES (2);\n", encoding="utf-8"
        )
        retry = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(retry["applied"], ["004_broken.sql"])
        self.assertEqual(
            retry["skipped"], ["001_learning.sql", "002_ledger.sql", "003_ok.sql"]
        )
        with psycopg.connect(self.dsn) as conn:
            vals = [r[0] for r in conn.execute("SELECT id FROM mig_tx_ok_tbl ORDER BY id").fetchall()]
        self.assertEqual(vals, [1, 2])

    def test_concurrent_processes_serialize_and_apply_each_file_once(self):
        self._copy_sql(self.dir, "001_learning.sql", "002_ledger.sql")
        Path(self.dir, "003_once.sql").write_text(
            "CREATE TABLE mig_once_probe (id INTEGER PRIMARY KEY);\n"
            "INSERT INTO mig_once_probe (id) VALUES (1);\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["DATABASE_URL"] = self.dsn
        env["PYTHONPATH"] = str(APP_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        procs = [
            subprocess.Popen(
                [sys.executable, "-B", "-m", "learning.migrate", "--dir", self.dir],
                cwd=str(APP_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]
        results = []
        for pr in procs:
            out, err = pr.communicate(timeout=60)
            self._assert_no_secret_leak(err)
            self.assertEqual(pr.returncode, 0, f"rc={pr.returncode} stderr={err}")
            results.append(json.loads(out))

        expected_names = ["001_learning.sql", "002_ledger.sql", "003_once.sql"]
        union_applied: set[str] = set()
        for r in results:
            self.assertFalse(union_applied & set(r["applied"]), results)
            union_applied |= set(r["applied"])
            self.assertEqual(sorted(r["skipped"] + r["applied"]), expected_names)
        self.assertEqual(union_applied, set(expected_names))
        self.assertEqual(len(self._history()), 3)
        with psycopg.connect(self.dsn) as conn:
            n = conn.execute("SELECT count(*) FROM mig_once_probe").fetchone()[0]
        self.assertEqual(n, 1)

    @unittest.skipIf(TestClient is None, "fastapi.testclient is not installed")
    def test_initial_001_deploy_with_legacy_attempts_upgrades_code_without_data_change(self):
        from learning import db, domain
        from learning.api import create_app
        from learning.schemas import EventIn, GoalCreateIn

        self._copy_sql(self.dir, "001_learning.sql")
        first = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(first["applied"], ["001_learning.sql"])
        self.assertNotIn("llm_attempts", self._tables())
        cols_before = self._column_names("learning_attempts")
        self.assertNotIn("insert_seq", cols_before)

        with db.connect(self.dsn) as conn:
            uid, token = domain.create_user(conn)
            other_uid, other_token = domain.create_user(conn)
            created = domain.create_goal(
                conn, uid, GoalCreateIn(event_id="legacy-create-1", text="最初001部署的旧学习目标")
            )
            goal_id = created["goal_id"]
            claimed = domain.claim_runs(conn, "legacy-worker", 60.0, 4)
            self.assertEqual(len(claimed), 1)
            committed = domain.commit_run_step(
                conn, claimed[0]["run_id"], claimed[0]["lease_token"], "legacy-worker"
            )
            self.assertTrue(committed["committed"])
            snap0 = domain.get_snapshot(conn, uid, goal_id)
            task = snap0["current_task"]
            self.assertIsNotNone(task)

            s1 = domain.accept_event(
                conn,
                uid,
                goal_id,
                EventIn(
                    event_id="legacy-submit-1",
                    type="submit",
                    expected_learning_revision=snap0["revision"],
                    task_id=task["task_id"],
                    task_version=task["task_version"],
                    payload={"direction": "up", "text": "旧作答一：概率下降时损失上升"},
                ),
            )
            snap1 = domain.get_snapshot(conn, uid, goal_id)
            s2 = domain.accept_event(
                conn,
                uid,
                goal_id,
                EventIn(
                    event_id="legacy-submit-2",
                    type="submit",
                    expected_learning_revision=snap1["revision"],
                    task_id=task["task_id"],
                    task_version=task["task_version"],
                    payload={"direction": "down", "text": "旧作答二：真正最新被接受的原答"},
                ),
            )
            self.assertLess(s1["revision"], s2["revision"])

            attempts_before_ts = conn.execute(
                "SELECT attempt_id, text FROM learning_attempts WHERE owner_id = %s AND goal_id = %s",
                (uid, goal_id),
            ).fetchall()
            aid_by_text = {r["text"]: r["attempt_id"] for r in attempts_before_ts}
            aid1 = aid_by_text["旧作答一：概率下降时损失上升"]
            aid2 = aid_by_text["旧作答二：真正最新被接受的原答"]

            conn.execute(
                "UPDATE learning_attempts SET created_at = TIMESTAMPTZ '2026-05-01 12:00:00+00' "
                "WHERE owner_id = %s AND goal_id = %s",
                (uid, goal_id),
            )
            conn.execute(
                "UPDATE learning_events SET created_at = TIMESTAMPTZ '2026-05-01 12:00:00+00' "
                "WHERE owner_id = %s AND goal_id = %s",
                (uid, goal_id),
            )
            self.assertEqual(domain.get_snapshot(conn, uid, goal_id)["latest_attempt"]["attempt_id"], aid2)

            t_later = datetime.fromisoformat("2026-05-09T12:00:00+00:00")
            t_earlier = datetime.fromisoformat("2026-05-02T12:00:00+00:00")
            conn.execute(
                "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND attempt_id = %s",
                (t_later, uid, aid1),
            )
            conn.execute(
                "UPDATE learning_events SET created_at = %s WHERE owner_id = %s AND event_id = %s",
                (t_later, uid, "legacy-submit-1"),
            )
            conn.execute(
                "UPDATE learning_attempts SET created_at = %s WHERE owner_id = %s AND attempt_id = %s",
                (t_earlier, uid, aid2),
            )
            conn.execute(
                "UPDATE learning_events SET created_at = %s WHERE owner_id = %s AND event_id = %s",
                (t_earlier, uid, "legacy-submit-2"),
            )
            legacy_snap = domain.get_snapshot(conn, uid, goal_id)
            self.assertEqual(legacy_snap["latest_attempt"]["attempt_id"], aid2)

        def table_rows(table: str) -> list[dict]:
            with db.connect(self.dsn) as conn:
                rows = conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
            return [dict(r) for r in rows]

        attempts_data_before = table_rows("learning_attempts")
        events_data_before = table_rows("learning_events")
        goals_data_before = table_rows("learning_goals")

        self._copy_sql(self.dir, "002_ledger.sql")
        upgraded = self._ok_json(self._run_cli(self.dsn, self.dir))
        self.assertEqual(upgraded["applied"], ["002_ledger.sql"])
        self.assertEqual(upgraded["skipped"], ["001_learning.sql"])

        self.assertIn("llm_attempts", self._tables())
        self.assertEqual(self._column_names("learning_attempts"), cols_before)
        hist = {h[0]: h[1] for h in self._history()}
        self.assertEqual(hist["001_learning.sql"], EXPECTED_001_SHA256)
        self.assertEqual(table_rows("learning_attempts"), attempts_data_before)
        self.assertEqual(table_rows("learning_events"), events_data_before)
        self.assertEqual(table_rows("learning_goals"), goals_data_before)

        app = create_app(database_url=self.dsn)
        client = TestClient(app)
        client.__enter__()
        try:
            headers = {"Authorization": f"Bearer {token}"}
            resp = client.get(f"/v1/goals/{goal_id}", headers=headers)
            self.assertEqual(resp.status_code, 200, resp.text)
            latest = resp.json()["latest_attempt"]
            self.assertEqual(
                set(latest),
                {
                    "attempt_id",
                    "task_id",
                    "task_version",
                    "text",
                    "direction",
                    "help_state",
                    "corrected",
                },
            )
            self.assertEqual(latest["attempt_id"], aid2)
            self.assertEqual(latest["text"], "旧作答二：真正最新被接受的原答")
            self.assertEqual(latest["direction"], "down")
            self.assertIs(latest["corrected"], False)
            other_resp = client.get(
                f"/v1/goals/{goal_id}", headers={"Authorization": f"Bearer {other_token}"}
            )
            self.assertEqual(other_resp.status_code, 404)
            self.assertNotIn(aid2, other_resp.text)
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
