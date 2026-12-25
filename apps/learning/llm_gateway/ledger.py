"""SQLite ledger. Stores billing metadata only; never keys, messages, content or raw errors."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import AttemptAlreadyFinalizedError, DuplicateAttemptError
from .pricing import CostBreakdown, UsageBreakdown

STATUS_IN_FLIGHT = "in_flight"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"

_TOKEN_COLUMNS = (
    "prompt_tokens",
    "uncached_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "completion_tokens",
    "total_tokens",
    "reasoning_tokens",
    "safety_tokens",
)
_COST_COLUMNS = (
    "cost_uncached_nano",
    "cost_cache_read_nano",
    "cost_cache_write_nano",
    "cost_output_nano",
    "total_cost_nano",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_attempts (
    attempt_id TEXT PRIMARY KEY,
    logical_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    purpose TEXT NOT NULL,
    request_model TEXT NOT NULL,
    response_model TEXT,
    response_id TEXT,
    status TEXT NOT NULL,
    error_code TEXT,
    http_status INTEGER,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    latency_ms INTEGER,
    price_version TEXT NOT NULL,
    price_tier TEXT NOT NULL,
    prompt_tokens INTEGER,
    uncached_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    reasoning_tokens INTEGER,
    safety_tokens INTEGER,
    cost_uncached_nano INTEGER,
    cost_cache_read_nano INTEGER,
    cost_cache_write_nano INTEGER,
    cost_output_nano INTEGER,
    total_cost_nano INTEGER
);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_user_created ON llm_attempts(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_provider_created ON llm_attempts(provider, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_logical ON llm_attempts(logical_id);
"""

_SUMMARY_FIELDS = """
       COUNT(*) AS calls,
       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
       COALESCE(SUM(uncached_tokens), 0) AS uncached_tokens,
       COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
       COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens,
       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
       COALESCE(SUM(total_tokens), 0) AS total_tokens,
       COALESCE(SUM(reasoning_tokens), 0) AS reasoning_tokens,
       COALESCE(SUM(safety_tokens), 0) AS safety_tokens,
       COALESCE(SUM(cost_uncached_nano), 0) AS cost_uncached_nano,
       COALESCE(SUM(cost_cache_read_nano), 0) AS cost_cache_read_nano,
       COALESCE(SUM(cost_cache_write_nano), 0) AS cost_cache_write_nano,
       COALESCE(SUM(cost_output_nano), 0) AS cost_output_nano,
       COALESCE(SUM(total_cost_nano), 0) AS total_cost_nano,
       COALESCE(SUM(CASE WHEN total_cost_nano IS NULL THEN 1 ELSE 0 END), 0) AS unknown_count,
       COALESCE(SUM(CASE WHEN reasoning_tokens IS NULL THEN 1 ELSE 0 END), 0) AS reasoning_unknown_count,
       COALESCE(SUM(CASE WHEN safety_tokens IS NULL THEN 1 ELSE 0 END), 0) AS safety_unknown_count,
       COALESCE(SUM(CASE WHEN status = 'in_flight' THEN 1 ELSE 0 END), 0) AS in_flight_count
"""
_SUMMARY_SELECT = f"SELECT {_SUMMARY_FIELDS} FROM llm_attempts"
_SUMMARY_BY_PROVIDER_SELECT = f"SELECT provider, {_SUMMARY_FIELDS} FROM llm_attempts"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def to_utc_iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    else:
        raise TypeError("start/end must be datetime, ISO-8601 string or None")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class SQLiteLedger:
    """File-backed (or ':memory:') ledger with atomic attempt_id reservation."""

    def __init__(self, db_path: str | Path = "llm_ledger.sqlite3"):
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 30000")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = FULL")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SQLiteLedger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def reserve(
        self,
        *,
        attempt_id: str,
        logical_id: str,
        user_id: str,
        provider: str,
        purpose: str,
        request_model: str,
        price_version: str,
        price_tier: str,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        for name, val in (
            ("attempt_id", attempt_id),
            ("logical_id", logical_id),
            ("user_id", user_id),
            ("purpose", purpose),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{name} must be a non-blank string")
        row_created = created_at or utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO llm_attempts (
                    attempt_id, logical_id, user_id, provider, purpose,
                    request_model, status, created_at, price_version, price_tier
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(attempt_id) DO NOTHING
                """,
                (
                    attempt_id,
                    logical_id,
                    user_id,
                    provider,
                    purpose,
                    request_model,
                    STATUS_IN_FLIGHT,
                    row_created,
                    price_version,
                    price_tier,
                ),
            )
            inserted = cur.rowcount == 1
        if not inserted:
            raise DuplicateAttemptError(attempt_id)
        row = self.get_attempt(attempt_id)
        assert row is not None
        return row

    def finalize(
        self,
        attempt_id: str,
        *,
        status: str,
        error_code: str | None = None,
        http_status: int | None = None,
        response_model: str | None = None,
        response_id: str | None = None,
        latency_ms: int | None = None,
        finished_at: str | None = None,
        usage: UsageBreakdown | None = None,
        costs: CostBreakdown | None = None,
    ) -> None:
        if status not in (STATUS_SUCCEEDED, STATUS_FAILED):
            raise ValueError("finalize status must be 'succeeded' or 'failed'")
        if costs is not None and usage is None:
            raise ValueError("costs cannot be provided without usage")
        token_vals = {col: None for col in _TOKEN_COLUMNS}
        cost_vals = {col: None for col in _COST_COLUMNS}
        if usage is not None:
            token_vals = usage.as_dict()
            if costs is not None:
                cost_vals = costs.as_dict()
        params = (
            status,
            error_code,
            http_status,
            response_model,
            response_id,
            finished_at or utc_now_iso(),
            latency_ms,
            *(token_vals[col] for col in _TOKEN_COLUMNS),
            *(cost_vals[col] for col in _COST_COLUMNS),
            attempt_id,
            STATUS_IN_FLIGHT,
        )
        with self._lock:
            cur = self._conn.execute(
                f"""
                UPDATE llm_attempts SET
                    status = ?, error_code = ?, http_status = ?, response_model = ?, response_id = ?,
                    finished_at = ?, latency_ms = ?,
                    prompt_tokens = ?, uncached_tokens = ?, cache_read_tokens = ?, cache_write_tokens = ?,
                    completion_tokens = ?, total_tokens = ?, reasoning_tokens = ?, safety_tokens = ?,
                    cost_uncached_nano = ?, cost_cache_read_nano = ?, cost_cache_write_nano = ?,
                    cost_output_nano = ?, total_cost_nano = ?
                WHERE attempt_id = ? AND status = ?
                """,
                params,
            )
            if cur.rowcount != 1:
                exists = self._conn.execute(
                    "SELECT 1 FROM llm_attempts WHERE attempt_id = ?", (attempt_id,)
                ).fetchone()
                if exists is not None:
                    raise AttemptAlreadyFinalizedError(attempt_id)
                raise ValueError(f"unknown attempt_id: {attempt_id}")

    def get_attempt(self, attempt_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM llm_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _range_clause(start: datetime | str | None, end: datetime | str | None) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        s = to_utc_iso(start)
        e = to_utc_iso(end)
        if s is not None:
            clauses.append("created_at >= ?")
            params.append(s)
        if e is not None:
            clauses.append("created_at < ?")
            params.append(e)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def get_user_attempts(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where, params = self._range_clause(start, end)
        full_where = (where + " AND user_id = ?") if where else " WHERE user_id = ?"
        params.append(user_id)
        sql = f"SELECT * FROM llm_attempts{full_where} ORDER BY created_at ASC, rowid ASC"
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be a non-negative integer")
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset > 0:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_user_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, Any]:
        where, params = self._range_clause(start, end)
        full_where = (where + " AND user_id = ?") if where else " WHERE user_id = ?"
        params.append(user_id)
        with self._lock:
            row = self._conn.execute(_SUMMARY_SELECT + full_where, params).fetchone()
        out = dict(row)
        out["user_id"] = user_id
        return out

    def get_user_provider_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        where, params = self._range_clause(start, end)
        full_where = (where + " AND user_id = ?") if where else " WHERE user_id = ?"
        params.append(user_id)
        with self._lock:
            rows = self._conn.execute(
                _SUMMARY_BY_PROVIDER_SELECT + full_where + " GROUP BY provider ORDER BY provider", params
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            item = dict(r)
            item["user_id"] = user_id
            result[item["provider"]] = item
        return result

    def get_platform_provider_summary(
        self,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        where, params = self._range_clause(start, end)
        with self._lock:
            rows = self._conn.execute(
                _SUMMARY_BY_PROVIDER_SELECT + where + " GROUP BY provider ORDER BY provider", params
            ).fetchall()
        return {r["provider"]: dict(r) for r in rows}
