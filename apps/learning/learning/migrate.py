"""Idempotent transactional SQL migrations ordered by filename.

Usage: python -m learning.migrate [--database-url DSN] [--dir MIGRATIONS_DIR]
Supports DATABASE_URL as libpq keyword DSN or postgresql:// URL.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path

import psycopg
from psycopg import ClientCursor

MIGRATION_LOCK_KEY = 718341001
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
_HEX_DIGITS = frozenset("0123456789abcdef")


class MigrationHistoryError(Exception):
    def __init__(self, code: str, filename: str):
        safe_name = "".join(
            ch if ch.isprintable() and ch not in "\r\n" else "_" for ch in str(filename)
        )[:120]
        super().__init__(f"{code}: {safe_name}")
        self.code = code
        self.filename = safe_name


def _valid_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in _HEX_DIGITS for c in value.lower())


def _verify_history(
    conn, files: list[Path], contents: dict[str, bytes]
) -> dict[str, str]:
    try:
        rows = conn.execute(
            "SELECT filename, sha256 FROM learning_schema_migrations"
        ).fetchall()
    except psycopg.Error:
        raise MigrationHistoryError("migration_history_invalid", "learning_schema_migrations") from None
    recorded: dict[str, str] = {}
    for name, digest in rows:
        if (
            not isinstance(name, str)
            or not name.endswith(".sql")
            or "/" in name
            or "\\" in name
            or name in ("", ".", "..")
            or name in recorded
            or not _valid_sha256(digest)
        ):
            raise MigrationHistoryError("migration_history_invalid", str(name)[:120])
        recorded[name] = str(digest).lower()

    file_names = {p.name for p in files}
    for name in sorted(recorded):
        if name not in file_names:
            raise MigrationHistoryError("migration_missing", name)
        actual = hashlib.sha256(contents[name]).hexdigest()
        if actual != recorded[name]:
            raise MigrationHistoryError("migration_checksum_mismatch", name)

    applied_names = set(recorded)
    seen_unapplied = False
    for path in files:
        if path.name in applied_names:
            if seen_unapplied:
                raise MigrationHistoryError("migration_history_invalid", path.name)
        else:
            seen_unapplied = True
    return recorded


def run_migrations(database_url: str, migrations_dir: str | Path | None = None) -> dict:
    directory = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    if not directory.is_dir():
        raise FileNotFoundError("migrations directory not found")
    files = sorted(directory.glob("*.sql"), key=lambda p: p.name)
    applied: list[str] = []
    skipped: list[str] = []
    conn = psycopg.connect(database_url, autocommit=True, cursor_factory=ClientCursor)
    try:
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS learning_schema_migrations (
                    filename TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                )
                """
            )
            try:
                contents = {p.name: p.read_bytes() for p in files}
            except OSError as exc:
                raise MigrationHistoryError("migration_missing", Path(exc.filename or "").name) from None
            recorded = _verify_history(conn, files, contents)
            for path in files:
                name = path.name
                if name in recorded:
                    skipped.append(name)
                    continue
                digest = hashlib.sha256(contents[name]).hexdigest()
                sql_text = contents[name].decode("utf-8")
                with conn.transaction():
                    conn.execute(sql_text)
                    conn.execute(
                        "INSERT INTO learning_schema_migrations (filename, sha256) VALUES (%s, %s)",
                        (name, digest),
                    )
                recorded[name] = digest
                applied.append(name)
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))
            except Exception:
                pass
    finally:
        conn.close()
    return {"applied": applied, "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m learning.migrate")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--dir", "--migrations-dir", dest="migrations_dir", default=None)
    args = parser.parse_args(argv)
    dsn = args.database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2
    try:
        result = run_migrations(dsn, args.migrations_dir)
    except MigrationHistoryError as exc:
        print(f"migration failed code={exc.code} file={exc.filename}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"migration failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    import json

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
