"""PostgreSQL ledger for P1. Drop-in counterpart to SQLiteLedger (billing metadata only).

Uses psycopg 3 with parameterized queries and autocommit per statement: reservations and
finalizations commit immediately and never hold a database transaction across provider calls.
Never stores API keys, messages, response content or raw provider error bodies.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .errors import AttemptAlreadyFinalizedError, DuplicateAttemptError
from .ledger import STATUS_FAILED, STATUS_IN_FLIGHT, STATUS_SUCCEEDED, to_utc_iso, utc_now_iso
from .pricing import CostBreakdown, UsageBreakdown

__all__ = ["PostgresLedger", "STATUS_IN_FLIGHT", "STATUS_SUCCEEDED", "STATUS_FAILED"]

_DEFAULT_MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "002_ledger.sql"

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
_INT_COLUMNS = _TOKEN_COLUMNS + _COST_COLUMNS

_SUMMARY_FIELDS = """
       COUNT(*) AS calls,
       COALESCE(SUM(prompt_tokens), 0)::bigint AS prompt_tokens,
       COALESCE(SUM(uncached_tokens), 0)::bigint AS uncached_tokens,
       COALESCE(SUM(cache_read_tokens), 0)::bigint AS cache_read_tokens,
       COALESCE(SUM(cache_write_tokens), 0)::bigint AS cache_write_tokens,
       COALESCE(SUM(completion_tokens), 0)::bigint AS completion_tokens,
       COALESCE(SUM(total_tokens), 0)::bigint AS total_tokens,
       COALESCE(SUM(reasoning_tokens), 0)::bigint AS reasoning_tokens,
       COALESCE(SUM(safety_tokens), 0)::bigint AS safety_tokens,
       COALESCE(SUM(cost_uncached_nano), 0)::bigint AS cost_uncached_nano,
       COALESCE(SUM(cost_cache_read_nano), 0)::bigint AS cost_cache_read_nano,
       COALESCE(SUM(cost_cache_write_nano), 0)::bigint AS cost_cache_write_nano,
       COALESCE(SUM(cost_output_nano), 0)::bigint AS cost_output_nano,
       COALESCE(SUM(total_cost_nano), 0)::bigint AS total_cost_nano,
       COALESCE(SUM(CASE WHEN total_cost_nano IS NULL THEN 1 ELSE 0 END), 0)::bigint AS unknown_count,
       COALESCE(SUM(CASE WHEN reasoning_tokens IS NULL THEN 1 ELSE 0 END), 0)::bigint AS reasoning_unknown_count,
       COALESCE(SUM(CASE WHEN safety_tokens IS NULL THEN 1 ELSE 0 END), 0)::bigint AS safety_unknown_count,
       COALESCE(SUM(CASE WHEN status = 'in_flight' THEN 1 ELSE 0 END), 0)::bigint AS in_flight_count
"""
_SUMMARY_SELECT = f"SELECT {_SUMMARY_FIELDS} FROM llm_attempts"
_SUMMARY_BY_PROVIDER_SELECT = f"SELECT provider, {_SUMMARY_FIELDS} FROM llm_attempts"

_SUMMARY_INT_FIELDS = (
    "calls",
    *_TOKEN_COLUMNS,
    *_COST_COLUMNS,
    "unknown_count",
    "reasoning_unknown_count",
    "safety_unknown_count",
    "in_flight_count",
)


def _to_utc_dt(value: datetime | str) -> datetime:
    iso = to_utc_iso(value)
    assert iso is not None
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return to_utc_iso(value)
    return to_utc_iso(value.astimezone(timezone.utc))


class PostgresLedger:
    """PostgreSQL-backed ledger on table `llm_attempts` resolved via the connection search_path.

    Schema creation is owned by migrations (migrations/002_ledger.sql). `dsn` accepts both
    libpq keyword DSN strings and postgres:// / postgresql:// URIs.
    """

    def __init__(self, dsn: str):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("dsn must be a non-blank libpq DSN or URI string")
        self._lock = threading.RLock()
        self._conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        try:
            self._conn.execute("SET TIME ZONE 'UTC'")
        except Exception:
            self._conn.close()
            raise

    def __repr__(self) -> str:
        return f"<PostgresLedger closed={self._conn.closed}>"

    def close(self) -> None:
        with self._lock:
            if not self._conn.closed:
                self._conn.close()

    def __enter__(self) -> "PostgresLedger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def ensure_schema(self, sql_path: str | Path | None = None) -> None:
        """Apply the standalone 002_ledger.sql DDL into the current search_path (idempotent)."""
        path = Path(sql_path) if sql_path is not None else _DEFAULT_MIGRATION
        ddl = path.read_text(encoding="utf-8")
        with self._lock:
            self._conn.execute(ddl)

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
        row_created = _to_utc_dt(created_at or utc_now_iso())
        with self._lock, self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO llm_attempts (
                    attempt_id, logical_id, user_id, provider, purpose,
                    request_model, status, created_at, price_version, price_tier
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (attempt_id) DO NOTHING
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
            _to_utc_dt(finished_at or utc_now_iso()),
            latency_ms,
            *(token_vals[col] for col in _TOKEN_COLUMNS),
            *(cost_vals[col] for col in _COST_COLUMNS),
            attempt_id,
            STATUS_IN_FLIGHT,
        )
        with self._lock, self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE llm_attempts SET
                    status = %s, error_code = %s, http_status = %s, response_model = %s, response_id = %s,
                    finished_at = %s, latency_ms = %s,
                    prompt_tokens = %s, uncached_tokens = %s, cache_read_tokens = %s, cache_write_tokens = %s,
                    completion_tokens = %s, total_tokens = %s, reasoning_tokens = %s, safety_tokens = %s,
                    cost_uncached_nano = %s, cost_cache_read_nano = %s, cost_cache_write_nano = %s,
                    cost_output_nano = %s, total_cost_nano = %s
                WHERE attempt_id = %s AND status = %s
                """,
                params,
            )
            if cur.rowcount != 1:
                cur.execute("SELECT 1 AS found FROM llm_attempts WHERE attempt_id = %s", (attempt_id,))
                exists = cur.fetchone()
                if exists is not None:
                    raise AttemptAlreadyFinalizedError(attempt_id)
                raise ValueError(f"unknown attempt_id: {attempt_id}")

    def get_attempt(self, attempt_id: str) -> dict[str, Any] | None:
        with self._lock, self._conn.cursor() as cur:
            cur.execute("SELECT * FROM llm_attempts WHERE attempt_id = %s", (attempt_id,))
            row = cur.fetchone()
        return self._row_dict(row) if row is not None else None

    @staticmethod
    def _row_dict(row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        out["created_at"] = _iso_or_none(out.get("created_at"))
        out["finished_at"] = _iso_or_none(out.get("finished_at"))
        for col in _INT_COLUMNS:
            val = out.get(col)
            if val is not None:
                out[col] = int(val)
        if out.get("latency_ms") is not None:
            out["latency_ms"] = int(out["latency_ms"])
        if out.get("http_status") is not None:
            out["http_status"] = int(out["http_status"])
        return out

    @staticmethod
    def _summary_dict(row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        for col in _SUMMARY_INT_FIELDS:
            out[col] = int(out[col]) if out.get(col) is not None else 0
        return out

    @staticmethod
    def _range_clause(start: datetime | str | None, end: datetime | str | None) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        s = to_utc_iso(start)
        e = to_utc_iso(end)
        if s is not None:
            clauses.append("created_at >= %s")
            params.append(datetime.fromisoformat(s.replace("Z", "+00:00")))
        if e is not None:
            clauses.append("created_at < %s")
            params.append(datetime.fromisoformat(e.replace("Z", "+00:00")))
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
        full_where = (where + " AND user_id = %s") if where else " WHERE user_id = %s"
        params.append(user_id)
        sql = f"SELECT * FROM llm_attempts{full_where} ORDER BY created_at ASC, attempt_id ASC"
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be a non-negative integer")
            sql += " LIMIT %s OFFSET %s"
            params.extend([limit, offset])
        elif offset > 0:
            sql += " OFFSET %s"
            params.append(offset)
        with self._lock, self._conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [self._row_dict(r) for r in rows]

    def get_user_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, Any]:
        where, params = self._range_clause(start, end)
        full_where = (where + " AND user_id = %s") if where else " WHERE user_id = %s"
        params.append(user_id)
        with self._lock, self._conn.cursor() as cur:
            cur.execute(_SUMMARY_SELECT + full_where, params)
            row = cur.fetchone()
        assert row is not None
        out = self._summary_dict(row)
        out["user_id"] = user_id
        return out

    def get_user_provider_summary(
        self,
        user_id: str,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        where, params = self._range_clause(start, end)
        full_where = (where + " AND user_id = %s") if where else " WHERE user_id = %s"
        params.append(user_id)
        with self._lock, self._conn.cursor() as cur:
            cur.execute(
                _SUMMARY_BY_PROVIDER_SELECT + full_where + " GROUP BY provider ORDER BY provider", params
            )
            rows = cur.fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            item = self._summary_dict(r)
            item["provider"] = r["provider"]
            item["user_id"] = user_id
            result[item["provider"]] = item
        return result

    def get_platform_provider_summary(
        self,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        where, params = self._range_clause(start, end)
        with self._lock, self._conn.cursor() as cur:
            cur.execute(_SUMMARY_BY_PROVIDER_SELECT + where + " GROUP BY provider ORDER BY provider", params)
            rows = cur.fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            item = self._summary_dict(r)
            item["provider"] = r["provider"]
            result[item["provider"]] = item
        return result
