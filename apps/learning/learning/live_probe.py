"""Repeatable P2 online trial-study and real-ledger reconciliation probe.

Entry points (execute only after human review, from apps/learning):
  python -m learning.live_probe --provider deepseek --execute
  python -m learning.live_probe --provider kimi --execute --branch assisted --output /path/new.json

Contract and safety boundaries:
- Prechecks (explicit --execute, valid config/tiers, Kimi Flash explicit enablement
  ``KIMI_FLASH_API_ENABLED=1`` and product key ``MOONSHOT_PRODUCT_API_KEY`` for kimi
  or ``DEEPSEEK_API_KEY`` for deepseek, TEST_DATABASE_URL ``*_test`` guard,
  --output non-overwrite) complete BEFORE any DB connection, schema DDL, worker
  spawn or provider call. Unavailable Kimi Flash or missing key or missing
  --execute exits directly (code 2, safe JSON on stdout). Legacy MOONSHOT_API_KEY
  is never read or forwarded. Ambient DATABASE_URL is never used to select a database.
- Database target is ONLY TEST_DATABASE_URL, and only inside one fresh random
  schema ``live_probe_<16 hex>``. Schema DSN pins libpq ``options`` to
  ``-c search_path="<schema>"`` (replacing any ambient search_path; public excluded).
  Store connections verify current_database() and current_schemas(false) == [schema].
  setup_schema runs ``learning.migrate.run_migrations`` (all migrations incl. 003),
  verifies tables in that schema, and generates one local identity via
  ``learning.domain.create_user`` in that schema (Bearer token stays in memory only).
- Drives the five v1 endpoints via FastAPI TestClient (raise_server_exceptions=False)
  with LEARNING_MODE=live, LEARNING_PROVIDER, LEARNING_DEEPSEEK_TIER and
  LEARNING_KIMI_CACHE_TTL set both in-process (frozen onto goal at creation by P2
  ``startup_config``) and in worker env. Worker subprocesses run ONLY
  ``python -m learning.worker --once`` with a minimal allowlisted env carrying ONLY
  the selected provider's API key (never the other provider's key) and schema DSN.
- Flow: POST /v1/goals -> worker/poll -> at most ONE pre-submit event -> PUT draft ->
  at most ONE submit -> worker/poll. Live submit requires ``kind == "assessment"``:
  independent branch sends ONE ``ask`` trigger when tutor taught first (``teach``
  card) or no task exists (also on ``--trigger-check``); assisted branch requests ONE
  ``help`` (hint) on an initial assessment task (refuses to submit otherwise).
  Never submits non-assessment cards, never submits more than one answer sheet.
  Direction comes ONLY from public prompt percentages cross-checked with frozen P1
  public before/after inputs (never private_spec); fixed Chinese reasoning per
  direction; gold labels / expected_direction are never sent to providers.
- Budget: max 5 actual model calls per provider (``--max-calls`` can only lower to 1..5).
  High-level step/event caps + ledger count check before every worker launch, PLUS a
  BEFORE INSERT trigger on the isolated schema's llm_attempts blocking reservations
  beyond the cap. Because Gateway.chat reserves before HTTP send, blocking reservation
  blocks sends through Gateway + PostgresLedger on this schema. Report explicitly
  discloses whether the DB trigger was verified installed and what remains assumed;
  observed over-cap ledger rows fail the run with non-zero exit. Typical P2 live runs
  use 3-4 model calls (goal_create/ask: 1 tutor call; help: 0 model calls; submit:
  assess + tutor = 2 calls).
- Report JSON (stdout by default; with --output written ONLY to that exact path via
  O_CREAT|O_EXCL mode 0600, no overwrite, no temp files) is emitted BEFORE dropping
  our own random schema. Includes per-attempt provider, request/response model,
  latency_ms, response_id, UTC created/finished, token/cache/reasoning fields, price
  tier/version, estimated nano cost, status and pending-review flags; by_user,
  by_provider, by_user_provider and overall summaries cross-checked against
  PostgresLedger summary APIs and SQL row count; learning outcome checks (mode=live,
  runs committed, one answer, branch help_state, live assessment reason=met) without
  learning text bodies. Costs are real-usage list-price estimates only; billing block
  marks charged_amount_confirmed=false and manual-only same-account same-window check.
- Exceptions/tracebacks/exception bodies, DSNs, tokens, API keys are never emitted.
  Internal failures still emit a safe minimal JSON to stdout before schema cleanup.

Exit codes:
  0 = report ok=True, report emitted to requested destination, schema dropped;
  1 = learning/ledger/budget checks failed, internal error, emit failure or cleanup failure;
  2 = precheck refusal (nothing executed, no schema created).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, TextIO

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from llm_gateway.ledger import to_utc_iso as _ledger_to_utc_iso
from llm_gateway.model_policy import (
    KIMI_FLASH_ENABLE_ENV,
    KIMI_FLASH_UNAVAILABLE_CODE,
    KIMI_PRODUCT_API_KEY_ENV,
    PROVIDER_API_KEY_ENV,
    kimi_flash_enabled,
    kimi_flash_unavailable_reason,
)
from llm_gateway.pricing import (
    KIMI_FLASH_PRICE_VERSION,
    PRICE_VERSION as _PRICE_VERSION,
)

APP_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = APP_DIR / "migrations"

SCHEMA_PREFIX = "live_probe_"
SCHEMA_HEX_LEN = 16

PROVIDERS = ("deepseek", "kimi")
DEEPSEEK_TIERS = ("peak", "offpeak")
KIMI_TTLS = ("5m", "1h")
BRANCHES = ("independent", "assisted")
PROVIDER_KEY_ENV = dict(PROVIDER_API_KEY_ENV)

MAX_PROVIDER_CALLS = 5
MAX_PRE_SUBMIT_EVENTS = 1
MAX_SUBMIT_EVENTS = 1
DEFAULT_MAX_WORKER_ONCE = 10

FIXED_TRIGGER_ASK_TEXT = "请给我一道关于目标词概率变化与交叉熵损失方向关系的练习题，我想自己试着推理。"
FIXED_DRAFT_TEXT = "先核对目标词本身的概率变化，再用 L = -ln(p) 判断损失方向。"
FIXED_REASON_BY_DIRECTION = {
    "up": (
        "目标词本身的概率下降了（不以是否排第一为依据），"
        "交叉熵损失 L = -ln(p) 与目标概率反向变化，p 减小所以损失上升。"
    ),
    "down": (
        "目标词本身的概率上升了（不以是否排第一为依据），"
        "交叉熵损失 L = -ln(p) 与目标概率反向变化，p 增大所以损失下降。"
    ),
}

_PCT_PAIR_RE = re.compile(r"从\s*(\d+(?:\.\d+)?)\s*%[^0-9%]{0,16}(\d+(?:\.\d+)?)\s*%")
_PCT_ANY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")

TERMINAL_RUN_STATUSES = frozenset({"committed", "succeeded", "failed", "cancelled", "superseded"})
ARITHMETIC_REASON_CODES = frozenset(
    {
        "token_total_mismatch",
        "prompt_cache_sum_mismatch",
        "cost_component_sum_mismatch",
        "reasoning_exceeds_completion",
    }
)

DB_TRIGGER_FUNC = "live_probe_budget_guard"
DB_TRIGGER_NAME = "live_probe_budget_guard"
DB_TRIGGER_LOCK_KEY = 741852963

STRICT_CAP_DISCLOSURE_WITH_DB = (
    "已在隔离 schema 的 llm_attempts 上验证安装 BEFORE INSERT 预算触发器，超出上限的第 N+1 笔预留将被拒绝；"
    "llm_gateway.Gateway.chat 在发送 HTTP 前向账本预留 attempt_id，因此经由 Gateway + 本隔离 schema "
    "PostgresLedger 发出的实际模型调用不超过上限。脚本侧另做高层流程步数上限（仅 1 次建目标、至多 1 次提交前事件、"
    "严格 1 份合成答卷）、worker 仅以 --once 由脚本单步驱动（不启动常驻 worker、不跨供应商、失败不自动重试），"
    "且每次启动 worker 前检查账本笔数、达到预算即停止领取。前提：P2 执行器经 Gateway + PostgresLedger 并使用本工具"
    "下发的 DATABASE_URL（search_path 仅限本 schema）；worker 子进程另有墙钟超时与进程组终止兜底。"
)

STRICT_CAP_DISCLOSURE_WITHOUT_DB = (
    "未安装/未核实数据库预留触发器，严格单次实际调用上限未经硬约束核实；当前仅有高层约束：事件步数上限"
    "（1 次建目标、至多 1 次提交前事件、严格 1 份合成答卷）、worker 仅由脚本以 --once 调用、无跨供应商与脚本重试、"
    "每次 worker 前查账本笔数并在达到预算时停止后续 worker。若单次 worker 内部多次重试仍可能瞬时超出预算，"
    "脚本在观测到账本超限后立即停止后续步骤并返回非零，且预算段 cap_exceeded_observed 会如实标出。"
)

REPORT_SCHEMA_VERSION = "live-probe-report-v1"


class _CliArgumentError(Exception):
    pass


class _CliExit(Exception):
    def __init__(self, status: int):
        super().__init__(status)
        self.status = status


class _SafeArgumentParser(argparse.ArgumentParser):
    """Never echo offending argument values in error messages."""

    def error(self, message: str) -> Any:
        raise _CliArgumentError()

    def exit(self, status: int = 0, message: str | None = None) -> Any:
        raise _CliExit(int(status))


@dataclass(frozen=True)
class ProbeConfig:
    provider: str
    execute: bool = False
    branch: str = "independent"
    trigger_check: bool = False
    deepseek_tier: str | None = None
    kimi_cache_ttl: str | None = None
    max_calls: int = MAX_PROVIDER_CALLS
    max_worker_once: int = DEFAULT_MAX_WORKER_ONCE
    worker_timeout_s: float = 180.0
    poll_timeout_s: float = 240.0
    poll_interval_s: float = 0.4
    output: str | None = None
    goal_text: str = "我想弄明白大模型训练里，预测错了为什么还能进步"


@dataclass
class ProbeDependencies:
    store_factory: Callable[[str], Any] | None = None
    client_factory: Callable[[str], Any] | None = None
    worker_runner: Callable[[Mapping[str, str], float], Mapping[str, Any]] | None = None
    sleep_fn: Callable[[float], None] | None = None
    now_utc_fn: Callable[[], datetime] | None = None
    monotonic_fn: Callable[[], float] | None = None
    schema_name: str | None = None


def dsn_guard_error(url: str | None) -> str | None:
    """Return None only for a parseable libpq DSN/URI naming a ``*_test`` DB.

    Reasons are fixed constant strings and never echo ``url`` or its parts.
    """
    if not isinstance(url, str) or not url.strip():
        return "TEST_DATABASE_URL is not set"
    try:
        info = conninfo_to_dict(url)
    except Exception:
        return "TEST_DATABASE_URL is not a valid libpq DSN or URI"
    dbname = info.get("dbname")
    if not isinstance(dbname, str) or not dbname.endswith("_test") or dbname == "_test":
        return "TEST_DATABASE_URL database name must end with '_test'"
    if any(ord(ch) < 32 for ch in dbname):
        return "TEST_DATABASE_URL database name has invalid characters"
    return None


def _valid_schema_name(schema: Any) -> bool:
    if not isinstance(schema, str) or len(schema) != len(SCHEMA_PREFIX) + SCHEMA_HEX_LEN:
        return False
    if not schema.startswith(SCHEMA_PREFIX):
        return False
    suffix = schema[len(SCHEMA_PREFIX) :]
    return all(ch in "0123456789abcdef" for ch in suffix)


def dsn_for_schema(base_dsn: str, schema: str) -> str:
    """Clone TEST_DATABASE_URL with search_path pinned ONLY to ``schema``.

    Replaces any existing libpq ``options`` so an ambient search_path cannot leak in.
    """
    if dsn_guard_error(base_dsn) is not None:
        raise ValueError("base DSN must name a dedicated *_test database")
    if not _valid_schema_name(schema):
        raise ValueError("invalid probe schema name")
    base_info = conninfo_to_dict(base_dsn)
    opts = f'-c search_path="{schema}"'
    cloned = make_conninfo(base_dsn, options=opts)
    info = conninfo_to_dict(cloned)
    if info.get("dbname") != base_info.get("dbname") or dsn_guard_error(cloned) is not None:
        raise ValueError("cloned DSN failed database guard")
    return cloned


def output_path_precheck_error(path: str | None) -> str | None:
    """Return None only if ``path`` may be created as a NEW file later."""
    if path is None:
        return None
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return "invalid_output_path"
    if len(path) > 4096:
        return "invalid_output_path"
    try:
        if os.path.lexists(path):
            return "output_already_exists"
        parent = os.path.dirname(os.path.abspath(path)) or "."
        if not os.path.isdir(parent):
            return "output_parent_missing"
    except Exception:
        return "output_path_unavailable"
    return None


def resolve_tiers(config: ProbeConfig, env: Mapping[str, str]) -> tuple[str, str]:
    ds_raw = config.deepseek_tier if config.deepseek_tier is not None else env.get("LEARNING_DEEPSEEK_TIER")
    ds_tier = ds_raw if ds_raw not in (None, "") else "offpeak"
    km_raw = config.kimi_cache_ttl if config.kimi_cache_ttl is not None else env.get("LEARNING_KIMI_CACHE_TTL")
    kimi_ttl = km_raw if km_raw not in (None, "") else "5m"
    return str(ds_tier), str(kimi_ttl)


def config_precheck_error(config: ProbeConfig, env: Mapping[str, str]) -> str | None:
    if not config.execute:
        return "execute_flag_required"
    if config.provider not in PROVIDERS:
        return "invalid_config"
    if config.branch not in BRANCHES:
        return "invalid_config"
    if config.branch == "assisted" and config.trigger_check:
        return "invalid_config"
    if type(config.max_calls) is not int or not (1 <= config.max_calls <= MAX_PROVIDER_CALLS):
        return "invalid_config"
    if type(config.max_worker_once) is not int or not (1 <= config.max_worker_once <= 100):
        return "invalid_config"
    for val in (config.worker_timeout_s, config.poll_timeout_s):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return "invalid_config"
        if not math.isfinite(val) or val <= 0:
            return "invalid_config"
    if (
        isinstance(config.poll_interval_s, bool)
        or not isinstance(config.poll_interval_s, (int, float))
        or not math.isfinite(config.poll_interval_s)
        or config.poll_interval_s < 0
    ):
        return "invalid_config"
    ds_tier, kimi_ttl = resolve_tiers(config, env)
    if ds_tier not in DEEPSEEK_TIERS or kimi_ttl not in KIMI_TTLS:
        return "invalid_config"
    if config.provider == "kimi":
        if kimi_flash_unavailable_reason(env, require_api_key=True) is not None:
            return KIMI_FLASH_UNAVAILABLE_CODE
    else:
        key_env = PROVIDER_KEY_ENV[config.provider]
        key_val = env.get(key_env)
        if not isinstance(key_val, str) or not key_val.strip():
            return "missing_api_key"
    if dsn_guard_error(env.get("TEST_DATABASE_URL")) is not None:
        return "database_guard_failed"
    if output_path_precheck_error(config.output) is not None:
        return "output_precheck_failed"
    return None


def _direction_for_pct(before_pct: Decimal, after_pct: Decimal) -> str | None:
    if not (Decimal(0) < before_pct < Decimal(100) and Decimal(0) < after_pct < Decimal(100)):
        return None
    if before_pct == after_pct:
        return None
    return "up" if after_pct < before_pct else "down"


def _direction_from_prompt_percentages(prompt: str) -> str | None:
    normalized = prompt.replace("％", "%")
    try:
        pair = _PCT_PAIR_RE.search(normalized)
        if pair is not None:
            before_pct, after_pct = Decimal(pair.group(1)), Decimal(pair.group(2))
        else:
            found = _PCT_ANY_RE.findall(normalized)
            if len(found) < 2:
                return None
            before_pct, after_pct = Decimal(found[0]), Decimal(found[1])
    except InvalidOperation:
        return None
    return _direction_for_pct(before_pct, after_pct)


def _direction_from_frozen_catalog(prompt: str) -> str | None:
    from . import k1

    raw_list = getattr(k1, "_K1_RAW", None)
    if not isinstance(raw_list, (list, tuple)):
        return None
    exact = [
        e for e in raw_list
        if isinstance(e, dict) and isinstance(e.get("prompt"), str) and e.get("prompt") == prompt
    ]
    candidates = exact
    if not candidates:
        norm_target = " ".join(prompt.split())
        candidates = [
            e for e in raw_list
            if isinstance(e, dict)
            and isinstance(e.get("prompt"), str)
            and " ".join(e["prompt"].split()) == norm_target
        ]
    for entry in candidates:
        before = entry.get("before")
        after = entry.get("after")
        try:
            return k1.expected_direction(before, after)
        except Exception:
            continue
    return None


def resolve_public_direction_detail(prompt: Any) -> dict[str, Any]:
    """Resolve loss direction ONLY from public prompt / frozen P1 public inputs.

    Never reads task dicts or private_spec. Cross-checks prompt percentages against
    the frozen P1 public input list; conflicts or ambiguity return direction None.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        return {"direction": None, "source": None}
    d_prompt = _direction_from_prompt_percentages(prompt)
    d_catalog = _direction_from_frozen_catalog(prompt)
    if d_prompt is not None and d_catalog is not None:
        if d_prompt != d_catalog:
            return {"direction": None, "source": "conflict"}
        return {"direction": d_prompt, "source": "public_prompt_and_frozen_catalog"}
    if d_prompt is not None:
        return {"direction": d_prompt, "source": "public_prompt_percentages"}
    if d_catalog is not None:
        return {"direction": d_catalog, "source": "frozen_p1_catalog"}
    return {"direction": None, "source": None}


def resolve_direction_from_public(prompt: Any) -> str | None:
    return resolve_public_direction_detail(prompt)["direction"]


def _empty_summary() -> dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "uncached_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "reasoning_tokens": 0,
        "safety_tokens": 0,
        "cost_uncached_nano": 0,
        "cost_cache_read_nano": 0,
        "cost_cache_write_nano": 0,
        "cost_output_nano": 0,
        "total_cost_nano": 0,
        "estimated_cost_nano": 0,
        "estimated_cost_cny": "0.000000000",
        "unknown_count": 0,
        "reasoning_unknown_count": 0,
        "safety_unknown_count": 0,
        "in_flight_count": 0,
        "pending_review_count": 0,
    }


_SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:@+-]+$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_TOKEN_SUM_FIELDS = (
    "prompt_tokens",
    "uncached_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "completion_tokens",
    "total_tokens",
    "reasoning_tokens",
    "safety_tokens",
)
_COST_SUM_FIELDS = (
    "cost_uncached_nano",
    "cost_cache_read_nano",
    "cost_cache_write_nano",
    "cost_output_nano",
    "total_cost_nano",
)
_SUMMARY_COMPARE_FIELDS = (
    "calls",
    *_TOKEN_SUM_FIELDS,
    *_COST_SUM_FIELDS,
    "unknown_count",
    "reasoning_unknown_count",
    "safety_unknown_count",
    "in_flight_count",
)

LEDGER_COLUMNS = (
    "attempt_id",
    "logical_id",
    "user_id",
    "provider",
    "purpose",
    "request_model",
    "response_model",
    "response_id",
    "status",
    "error_code",
    "http_status",
    "created_at",
    "finished_at",
    "latency_ms",
    "price_version",
    "price_tier",
    "prompt_tokens",
    "uncached_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "completion_tokens",
    "total_tokens",
    "reasoning_tokens",
    "safety_tokens",
    "cost_uncached_nano",
    "cost_cache_read_nano",
    "cost_cache_write_nano",
    "cost_output_nano",
    "total_cost_nano",
)


def safe_label(value: Any, max_len: int = 120) -> str | None:
    """Keep only short ASCII token-like labels; drop free text, keys, JWTs, Chinese, URLs."""
    if isinstance(value, str) and 0 < len(value) <= max_len and _SAFE_LABEL_RE.fullmatch(value):
        if value.lower().startswith(("sk-", "rk-", "pk-", "bearer", "eyj")):
            return None
        return value
    return None


def safe_id(value: Any, max_len: int = 128) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= max_len and _SAFE_ID_RE.fullmatch(value):
        return value
    return None


def _opt_nonneg_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _opt_http_status(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None


def to_utc_iso_z(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return _ledger_to_utc_iso(value)
    except Exception:
        return None


def _safe_exc_type(exc: BaseException) -> str:
    name = type(exc).__name__
    if isinstance(name, str) and 0 < len(name) <= 60 and _SAFE_LABEL_RE.fullmatch(name):
        return name
    return "Error"


def _build_pending_reasons(
    *,
    status: str | None,
    total_cost_nano: int | None,
    prompt_tokens: int | None,
    uncached_tokens: int | None,
    cache_read_tokens: int | None,
    cache_write_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    reasoning_tokens: int | None,
    cost_parts: list[int | None],
    created_at: str | None,
    finished_at: str | None,
) -> list[str]:
    reasons: list[str] = []
    if total_cost_nano is None:
        reasons.append("cost_unknown")
    in_flight = status == "in_flight"
    if in_flight:
        reasons.append("in_flight")
    elif status != "succeeded":
        reasons.append("not_succeeded")
    if (
        prompt_tokens is not None
        and completion_tokens is not None
        and total_tokens is not None
        and prompt_tokens + completion_tokens != total_tokens
    ):
        reasons.append("token_total_mismatch")
    if (
        prompt_tokens is not None
        and uncached_tokens is not None
        and cache_read_tokens is not None
        and cache_write_tokens is not None
        and uncached_tokens + cache_read_tokens + cache_write_tokens != prompt_tokens
    ):
        reasons.append("prompt_cache_sum_mismatch")
    if total_cost_nano is not None and all(v is not None for v in cost_parts):
        if sum(v for v in cost_parts if v is not None) != total_cost_nano:
            reasons.append("cost_component_sum_mismatch")
    if reasoning_tokens is not None and completion_tokens is not None and reasoning_tokens > completion_tokens:
        reasons.append("reasoning_exceeds_completion")
    if created_at is None:
        reasons.append("created_at_missing")
    if status in ("succeeded", "failed") and finished_at is None:
        reasons.append("finished_at_missing")
    return reasons


def build_attempt_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    """Whitelist-project ONE llm_attempts row; never copy prompts, bodies or secrets."""
    def g(key: str) -> Any:
        return row.get(key) if isinstance(row, Mapping) else None

    status = safe_label(g("status"))
    total_cost = _opt_nonneg_int(g("total_cost_nano"))
    p_tok = _opt_nonneg_int(g("prompt_tokens"))
    u_tok = _opt_nonneg_int(g("uncached_tokens"))
    cr_tok = _opt_nonneg_int(g("cache_read_tokens"))
    cw_tok = _opt_nonneg_int(g("cache_write_tokens"))
    c_tok = _opt_nonneg_int(g("completion_tokens"))
    t_tok = _opt_nonneg_int(g("total_tokens"))
    r_tok = _opt_nonneg_int(g("reasoning_tokens"))
    created_iso = to_utc_iso_z(g("created_at"))
    finished_iso = to_utc_iso_z(g("finished_at"))
    cost_parts = [
        _opt_nonneg_int(g("cost_uncached_nano")),
        _opt_nonneg_int(g("cost_cache_read_nano")),
        _opt_nonneg_int(g("cost_cache_write_nano")),
        _opt_nonneg_int(g("cost_output_nano")),
    ]
    reasons = _build_pending_reasons(
        status=status,
        total_cost_nano=total_cost,
        prompt_tokens=p_tok,
        uncached_tokens=u_tok,
        cache_read_tokens=cr_tok,
        cache_write_tokens=cw_tok,
        completion_tokens=c_tok,
        total_tokens=t_tok,
        reasoning_tokens=r_tok,
        cost_parts=cost_parts,
        created_at=created_iso,
        finished_at=finished_iso,
    )
    response_model = safe_label(g("response_model"))
    request_model = safe_label(g("request_model"))
    return {
        "attempt_id": safe_id(g("attempt_id")),
        "logical_id": safe_label(g("logical_id"), max_len=200),
        "user_id": safe_id(g("user_id")),
        "purpose": safe_label(g("purpose")),
        "provider": safe_label(g("provider")),
        "request_model": request_model,
        "response_model": response_model,
        "model_version": response_model or request_model,
        "latency_ms": _opt_nonneg_int(g("latency_ms")),
        "response_id": safe_label(g("response_id"), max_len=200),
        "http_status": _opt_http_status(g("http_status")),
        "created_at": created_iso,
        "finished_at": finished_iso,
        "prompt_tokens": p_tok,
        "uncached_tokens": u_tok,
        "cache_read_tokens": cr_tok,
        "cache_write_tokens": cw_tok,
        "completion_tokens": c_tok,
        "total_tokens": t_tok,
        "reasoning_tokens": r_tok,
        "safety_tokens": _opt_nonneg_int(g("safety_tokens")),
        "price_tier": safe_label(g("price_tier")),
        "price_version": safe_label(g("price_version")),
        "cost_uncached_nano": cost_parts[0],
        "cost_cache_read_nano": cost_parts[1],
        "cost_cache_write_nano": cost_parts[2],
        "cost_output_nano": cost_parts[3],
        "total_cost_nano": total_cost,
        "estimated_cost_nano": total_cost,
        "status": status,
        "error_code": safe_label(g("error_code")),
        "cost_unknown": total_cost is None,
        "in_flight": status == "in_flight",
        "reasoning_unknown": r_tok is None,
        "pending_review": bool(reasons),
        "pending_reasons": reasons,
    }


def _sum_known(entries: list[Mapping[str, Any]], field: str) -> int:
    total = 0
    for e in entries:
        v = e.get(field)
        if isinstance(v, int) and not isinstance(v, bool):
            total += v
    return total


def _entry_pending(e: Mapping[str, Any]) -> bool:
    pr = e.get("pending_reasons")
    if isinstance(pr, list):
        return bool(pr)
    return e.get("total_cost_nano") is None or e.get("status") != "succeeded"


def summarize_attempt_entries(entries: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate entries with exact PostgresLedger summary semantics.

    total_cost_nano / estimated_cost_nano sum KNOWN costs only; unknown_count counts
    rows with NULL total_cost_nano (which already includes in_flight rows).
    reasoning_tokens is an output subitem and is never added to completion_tokens.
    """
    total_cost = _sum_known(entries, "total_cost_nano")
    out: dict[str, Any] = {"calls": len(entries)}
    for col in _TOKEN_SUM_FIELDS:
        out[col] = _sum_known(entries, col)
    for col in _COST_SUM_FIELDS:
        out[col] = _sum_known(entries, col)
    out["total_cost_nano"] = total_cost
    out["estimated_cost_nano"] = total_cost
    out["unknown_count"] = sum(1 for e in entries if e.get("total_cost_nano") is None)
    out["reasoning_unknown_count"] = sum(1 for e in entries if e.get("reasoning_tokens") is None)
    out["safety_unknown_count"] = sum(1 for e in entries if e.get("safety_tokens") is None)
    out["in_flight_count"] = sum(1 for e in entries if e.get("status") == "in_flight")
    out["pending_review_count"] = sum(1 for e in entries if _entry_pending(e))
    out["estimated_cost_cny"] = f"{Decimal(total_cost) / Decimal(1_000_000_000):.9f}"
    return out


def build_summaries(entries: list[Mapping[str, Any]]) -> dict[str, Any]:
    by_user_groups: dict[str, list[Mapping[str, Any]]] = {}
    by_prov_groups: dict[str, list[Mapping[str, Any]]] = {}
    by_up_groups: dict[str, dict[str, list[Mapping[str, Any]]]] = {}
    for e in entries:
        uid = e.get("user_id") if isinstance(e.get("user_id"), str) and e.get("user_id") else "unknown_user"
        prov = e.get("provider") if isinstance(e.get("provider"), str) and e.get("provider") else "unknown_provider"
        by_user_groups.setdefault(uid, []).append(e)
        by_prov_groups.setdefault(prov, []).append(e)
        by_up_groups.setdefault(uid, {}).setdefault(prov, []).append(e)

    by_user: dict[str, dict[str, Any]] = {}
    for uid, group in sorted(by_user_groups.items()):
        s = summarize_attempt_entries(group)
        s["user_id"] = uid
        by_user[uid] = s

    by_provider: dict[str, dict[str, Any]] = {}
    for prov, group in sorted(by_prov_groups.items()):
        s = summarize_attempt_entries(group)
        s["provider"] = prov
        by_provider[prov] = s

    by_up: dict[str, dict[str, dict[str, Any]]] = {}
    for uid, prov_map in sorted(by_up_groups.items()):
        by_up[uid] = {}
        for prov, group in sorted(prov_map.items()):
            s = summarize_attempt_entries(group)
            s["user_id"] = uid
            s["provider"] = prov
            by_up[uid][prov] = s

    return {
        "by_user": by_user,
        "by_provider": by_provider,
        "by_user_provider": by_up,
        "overall": summarize_attempt_entries(entries),
    }


def summary_additivity_problems(summaries: Mapping[str, Any]) -> list[str]:
    problems: list[str] = []
    overall = summaries.get("overall") or {}
    fields = (*_SUMMARY_COMPARE_FIELDS, "pending_review_count")

    def compare_groups(label: str, groups: list[Mapping[str, Any]], target: Mapping[str, Any]) -> None:
        for field in fields:
            total = sum(int(g.get(field, 0)) for g in groups if isinstance(g.get(field, 0), int))
            expected = target.get(field, 0)
            if total != expected:
                problems.append(f"{label}.{field}")

    by_user = summaries.get("by_user") or {}
    by_prov = summaries.get("by_provider") or {}
    by_up = summaries.get("by_user_provider") or {}
    compare_groups("by_user", list(by_user.values()), overall)
    compare_groups("by_provider", list(by_prov.values()), overall)
    for uid, target in by_user.items():
        prov_map = by_up.get(uid) or {}
        compare_groups(f"by_user_provider.{uid}", list(prov_map.values()), target)
    return problems[:50]


def _compare_summary_fields(ours: Mapping[str, Any], theirs: Mapping[str, Any]) -> list[str]:
    diffs: list[str] = []
    for field in _SUMMARY_COMPARE_FIELDS:
        if field not in ours or field not in theirs or ours[field] != theirs[field]:
            diffs.append(field)
    return diffs


def crosscheck_with_ledger_api(
    ledger_api: Any,
    main_user_id: str,
    summaries: Mapping[str, Any],
) -> dict[str, Any]:
    """Cross-check computed groupings against Ledger API (PostgresLedger / SQLiteLedger)."""
    mismatches: list[str] = []
    add_problems = summary_additivity_problems(summaries)
    try:
        api_user = ledger_api.get_user_summary(main_user_id)
        ours_user = (summaries.get("by_user") or {}).get(main_user_id) or _empty_summary()
        for f in _compare_summary_fields(ours_user, api_user):
            mismatches.append(f"user_summary.{f}")

        api_up = ledger_api.get_user_provider_summary(main_user_id) or {}
        ours_up = (summaries.get("by_user_provider") or {}).get(main_user_id) or {}
        if set(api_up.keys()) != set(ours_up.keys()):
            mismatches.append("user_provider.keys")
        for prov in sorted(set(api_up.keys()) & set(ours_up.keys())):
            for f in _compare_summary_fields(ours_up[prov], api_up[prov]):
                mismatches.append(f"user_provider.{safe_label(prov) or 'x'}.{f}")

        api_plat = ledger_api.get_platform_provider_summary() or {}
        ours_prov = summaries.get("by_provider") or {}
        if set(api_plat.keys()) != set(ours_prov.keys()):
            mismatches.append("platform_provider.keys")
        for prov in sorted(set(api_plat.keys()) & set(ours_prov.keys())):
            for f in _compare_summary_fields(ours_prov[prov], api_plat[prov]):
                mismatches.append(f"platform_provider.{safe_label(prov) or 'x'}.{f}")
    except Exception as exc:
        return {
            "checked": False,
            "matches": False,
            "mismatches": ["ledger_api_error"],
            "error_type": _safe_exc_type(exc),
            "additivity_problems": add_problems,
        }
    matches = not mismatches and not add_problems
    return {
        "checked": True,
        "matches": matches,
        "mismatches": mismatches[:50],
        "additivity_problems": add_problems,
    }


FORBIDDEN_REPORT_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "auth_token",
        "bearer_token",
        "local_token",
        "api_token",
        "token_hash",
        "authorization",
        "api_key",
        "apikey",
        "password",
        "passwd",
        "secret",
        "private_spec",
        "expected_direction",
        "gold",
        "rubric",
        "prompt",
        "answer",
        "messages",
        "content",
        "quote",
        "text",
        "message",
        "dsn",
        "database_url",
        "stdout",
        "stderr",
        "raw_error",
        "exception",
        "traceback",
    }
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PW_KW_RE = re.compile(r"(?i)\b(password\s*=\s*)(?:'[^']*'|\S+)")
_URI_PW_RE = re.compile(r"://([^:/@\s]+):([^@\s]+)@")
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[^\s\"']+")
_KEYLIKE_RE = re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{6,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]+)?")
_FORBIDDEN_KEY_PART_RE = re.compile(r"(^|_)(api_key|password|secret|credential|token_hash)($|_)", re.IGNORECASE)
_URI_PW_OPEN_RE = re.compile(r"://[^:/@\s]+:(?!\*\*\*@)[^@\s]+@")
_PW_ASSIGN_OPEN_RE = re.compile(r"(?i)\bpassword\s*=\s*(?!\*\*\*(?:\s|$))[^\s]+")
_BEARER_OPEN_RE = re.compile(r"(?i)\bbearer\s+(?!\*\*\*(?:\s|$))[^\s\"']+")

_WORKER_ENV_PASSTHROUGH = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "PYTHONUTF8",
)


def redact_text(text: Any, secrets: Iterable[str] = ()) -> str:
    """Remove credentials, passwords, DSN userinfo, JWTs and control characters."""
    if not isinstance(text, str):
        return ""
    s = _ANSI_RE.sub("", text)
    uniq = {sec for sec in secrets if isinstance(sec, str) and len(sec) >= 8}
    variants: set[str] = set()
    for sec in uniq:
        variants.add(sec)
        q1 = urllib.parse.quote(sec, safe="")
        q2 = urllib.parse.quote_plus(sec)
        if len(q1) >= 8:
            variants.add(q1)
        if len(q2) >= 8:
            variants.add(q2)
    for sec in sorted(variants, key=len, reverse=True):
        if sec in s:
            s = s.replace(sec, "***")
    s = _PW_KW_RE.sub(r"\1***", s)
    s = _URI_PW_RE.sub(r"://\1:***@", s)
    s = _BEARER_RE.sub(r"\1***", s)
    s = _KEYLIKE_RE.sub("***", s)
    s = _JWT_RE.sub("***", s)
    s = _CTRL_RE.sub("", s)
    return s


def collect_sensitive_values(env: Mapping[str, str], extra_secrets: Iterable[str] = ()) -> list[str]:
    found: set[str] = set()
    for key, val in env.items():
        if not isinstance(key, str) or not isinstance(val, str) or len(val) < 8:
            continue
        ku = key.upper()
        if any(tag in ku for tag in ("API_KEY", "PASSWORD", "TOKEN", "SECRET")):
            found.add(val)
        if key in ("DATABASE_URL", "TEST_DATABASE_URL"):
            try:
                info = conninfo_to_dict(val)
                pw = info.get("password")
                if isinstance(pw, str) and len(pw) >= 8:
                    found.add(pw)
            except Exception:
                pass
    for val in extra_secrets:
        if isinstance(val, str) and len(val) >= 8:
            found.add(val)
    return sorted(found, key=len, reverse=True)


def report_safety_problems(report: Any, secrets: Iterable[str] = ()) -> list[str]:
    secret_list = [s for s in secrets if isinstance(s, str) and len(s) >= 8]
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if not isinstance(k, str):
                    found.add("forbidden_key")
                else:
                    kl = k.lower()
                    if kl in FORBIDDEN_REPORT_KEYS or _FORBIDDEN_KEY_PART_RE.search(kl):
                        found.add("forbidden_key")
                walk(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            for sec in secret_list:
                if sec in node:
                    found.add("secret_leak")
                    break
            if (
                _KEYLIKE_RE.search(node)
                or _JWT_RE.search(node)
                or _URI_PW_OPEN_RE.search(node)
                or _PW_ASSIGN_OPEN_RE.search(node)
                or _BEARER_OPEN_RE.search(node)
            ):
                found.add("credential_pattern")

    walk(report)
    return sorted(found)


def _redact_tree(node: Any, secrets: list[str]) -> Any:
    if isinstance(node, Mapping):
        return {k: _redact_tree(v, secrets) for k, v in node.items() if isinstance(k, str)}
    if isinstance(node, list):
        return [_redact_tree(x, secrets) for x in node]
    if isinstance(node, str):
        return redact_text(node, secrets)
    return node


def minimal_safe_error_report(error_code: str, provider: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "tool": "learning.live_probe",
        "ok": False,
        "status": "error",
        "error_code": safe_label(error_code) or "report_safety_blocked",
        "provider": provider if provider in PROVIDERS else None,
        "attempts": [],
        "by_user": {},
        "by_provider": {},
        "by_user_provider": {},
        "checks": {"report_safe": False},
    }


def sanitize_report(report: Mapping[str, Any], secrets: Iterable[str] = ()) -> dict[str, Any]:
    secret_list = [s for s in secrets if isinstance(s, str) and len(s) >= 8]
    cleaned = _redact_tree(report, secret_list)
    if report_safety_problems(cleaned, secret_list):
        prov = report.get("provider") if isinstance(report, Mapping) else None
        return minimal_safe_error_report("report_safety_blocked", prov)
    try:
        json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
    except Exception:
        return minimal_safe_error_report("report_serialization_blocked", prov)
    return cleaned


def build_worker_env(
    env: Mapping[str, str],
    schema_dsn: str,
    provider: str,
    deepseek_tier: str,
    kimi_cache_ttl: str,
) -> dict[str, str]:
    """Minimal child env: schema-pinned DATABASE_URL, live settings, only ONE provider key."""
    if dsn_guard_error(schema_dsn) is not None or provider not in PROVIDERS:
        raise ValueError("invalid worker environment target")
    if provider == "kimi" and kimi_flash_unavailable_reason(env, require_api_key=True) is not None:
        raise ValueError("kimi flash unavailable for worker environment")
    wenv: dict[str, str] = {}
    for key in _WORKER_ENV_PASSTHROUGH:
        val = env.get(key)
        if isinstance(val, str) and val:
            wenv[key] = val
    wenv.update(
        {
            "PYTHONPATH": str(APP_DIR),
            "PYTHONUNBUFFERED": "1",
            "DATABASE_URL": schema_dsn,
            "LEARNING_MODE": "live",
            "LEARNING_PROVIDER": provider,
            "LEARNING_DEEPSEEK_TIER": deepseek_tier,
            "LEARNING_KIMI_CACHE_TTL": kimi_cache_ttl,
        }
    )
    if provider == "kimi":
        wenv[KIMI_FLASH_ENABLE_ENV] = "1"
    key_env = PROVIDER_KEY_ENV[provider]
    key_val = env.get(key_env)
    if isinstance(key_val, str) and key_val.strip():
        wenv[key_env] = key_val
    return wenv


def base_report(config: ProbeConfig, env: Mapping[str, str]) -> dict[str, Any]:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    ds_tier, kimi_ttl = resolve_tiers(config, env)
    expected_tier = ds_tier if config.provider == "deepseek" else kimi_ttl
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "tool": "learning.live_probe",
        "ok": False,
        "status": "precheck_failed",
        "error_code": None,
        "provider": config.provider if config.provider in PROVIDERS else None,
        "branch": config.branch if config.branch in BRANCHES else None,
        "mode_requested": "live",
        "config": {
            "provider": config.provider if config.provider in PROVIDERS else None,
            "deepseek_tier": ds_tier if ds_tier in DEEPSEEK_TIERS else None,
            "kimi_cache_ttl": kimi_ttl if kimi_ttl in KIMI_TTLS else None,
            "expected_price_tier": expected_tier if expected_tier in (*DEEPSEEK_TIERS, *KIMI_TTLS) else None,
            "branch": config.branch if config.branch in BRANCHES else None,
            "trigger_check": bool(config.trigger_check),
            "max_calls_per_provider": config.max_calls if type(config.max_calls) is int else None,
        },
        "window_utc": {"start_utc": now, "end_utc": now},
        "attempts": [],
        "by_user": {},
        "by_provider": {},
        "by_user_provider": {},
        "summary": _empty_summary(),
        "pending_review": {
            "unknown_cost_count": 0,
            "in_flight_count": 0,
            "failed_attempts_count": 0,
            "attempt_ids_pending": [],
            "failed_checks": [],
        },
        "billing": {},
        "learning": {},
        "budget": {},
        "ledger_crosscheck": {"checked": False, "matches": False},
        "checks": {},
        "isolation": {
            "schema": None,
            "test_database_guard": "TEST_DATABASE_URL dbname ends with _test",
            "ambient_database_url_used": False,
            "search_path_restricted_to_schema": True,
        },
        "cleanup": {"timing": "after_report_emit", "schema": None},
    }


def write_report_json(
    report: Mapping[str, Any],
    *,
    output: str | None = None,
    stdout: TextIO | None = None,
) -> None:
    """Write report as JSON to ``stdout`` (default) or a NEW file at ``output``.

    Never overwrites an existing path (O_CREAT | O_EXCL); new files get mode 0600.
    """
    text = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if output is None:
        target = stdout if stdout is not None else sys.stdout
        try:
            target.write(text)
            target.flush()
        except UnicodeEncodeError:
            ascii_text = json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False) + "\n"
            target.write(ascii_text)
            target.flush()
        return
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
    except BaseException:
        try:
            os.unlink(output)
        except OSError:
            pass
        raise


class PgProbeStore:
    """Schema-scoped PostgreSQL store for live_probe.

    Never connects on construction. All schema-scoped operations verify
    current_database() matches TEST_DATABASE_URL's ``*_test`` db and that
    current_schemas(false) is exactly [schema_name] (public excluded).
    Holds no persistent connections between calls.
    """

    def __init__(self, base_dsn: str, schema_name: str, max_calls: int = MAX_PROVIDER_CALLS):
        if dsn_guard_error(base_dsn) is not None:
            raise ValueError("base DSN must name a dedicated *_test database")
        if not _valid_schema_name(schema_name):
            raise ValueError("invalid probe schema name")
        if type(max_calls) is not int or not (1 <= max_calls <= MAX_PROVIDER_CALLS):
            raise ValueError("max_calls must be an integer in 1..5")
        self.base_dsn = base_dsn
        self.schema_name = schema_name
        self.max_calls = max_calls
        self.schema_dsn = dsn_for_schema(base_dsn, schema_name)
        self._expected_dbname = conninfo_to_dict(base_dsn).get("dbname")

    def _connect_base(self, *, autocommit: bool = True):
        conn = psycopg.connect(self.base_dsn, autocommit=autocommit, row_factory=dict_row)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database() AS db")
                row = cur.fetchone()
            db = row.get("db") if isinstance(row, dict) else None
            if (
                not isinstance(db, str)
                or db != self._expected_dbname
                or db == "_test"
                or not db.endswith("_test")
            ):
                raise RuntimeError("database_scope_mismatch")
            return conn
        except BaseException:
            try:
                conn.close()
            except Exception:
                pass
            raise

    def _connect_schema(self):
        conn = psycopg.connect(self.schema_dsn, autocommit=True, row_factory=dict_row)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database() AS db, current_schemas(false) AS schemas")
                row = cur.fetchone()
            db = row.get("db") if isinstance(row, dict) else None
            raw_schemas = row.get("schemas") if isinstance(row, dict) else None
            schemas = list(raw_schemas) if isinstance(raw_schemas, (list, tuple)) else []
            if (
                not isinstance(db, str)
                or db != self._expected_dbname
                or db == "_test"
                or not db.endswith("_test")
                or schemas != [self.schema_name]
            ):
                raise RuntimeError("schema_scope_mismatch")
            return conn
        except BaseException:
            try:
                conn.close()
            except Exception:
                pass
            raise

    def _install_budget_guard(self) -> bool:
        conn = None
        try:
            conn = self._connect_schema()
            # Inline validated integer literals so DDL needs no bound params.
            fn_sql = sql.SQL(
                "CREATE OR REPLACE FUNCTION {}.{}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN PERFORM pg_advisory_xact_lock({}); "
                "IF (SELECT count(*) FROM {}.llm_attempts) >= {} THEN "
                "RAISE EXCEPTION 'live_probe_budget_guard_tripped' USING ERRCODE = 'P0001'; "
                "END IF; RETURN NEW; END; $$"
            ).format(
                sql.Identifier(self.schema_name),
                sql.Identifier(DB_TRIGGER_FUNC),
                sql.Literal(DB_TRIGGER_LOCK_KEY),
                sql.Identifier(self.schema_name),
                sql.Literal(self.max_calls),
            )
            trigger_sql = sql.SQL(
                "CREATE TRIGGER {} BEFORE INSERT ON {}.llm_attempts "
                "FOR EACH ROW EXECUTE FUNCTION {}.{}()"
            ).format(
                sql.Identifier(DB_TRIGGER_NAME),
                sql.Identifier(self.schema_name),
                sql.Identifier(self.schema_name),
                sql.Identifier(DB_TRIGGER_FUNC),
            )
            with conn.cursor() as cur:
                cur.execute(fn_sql)
                cur.execute(trigger_sql)
                cur.execute(
                    "SELECT count(*) AS c FROM pg_trigger t "
                    "JOIN pg_class c ON t.tgrelid = c.oid "
                    "JOIN pg_namespace n ON c.relnamespace = n.oid "
                    "WHERE n.nspname = %s AND t.tgname = %s AND NOT t.tgisinternal",
                    (self.schema_name, DB_TRIGGER_NAME),
                )
                row = cur.fetchone()
            return bool(row is not None and int(row.get("c", 0)) == 1)
        except Exception:
            return False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def setup_schema(self) -> dict[str, Any]:
        from .migrate import run_migrations

        conn = self._connect_base(autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema_name)))
        finally:
            conn.close()

        mig = run_migrations(self.schema_dsn, str(MIGRATIONS_DIR))

        required_tables = {
            "learning_users",
            "learning_goals",
            "learning_tasks",
            "learning_events",
            "learning_runs",
            "learning_attempts",
            "learning_assessments",
            "llm_attempts",
        }
        conn = self._connect_schema()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                    (self.schema_name,),
                )
                rows = cur.fetchall()
            found = {r.get("table_name") for r in rows if isinstance(r, dict)}
            if not required_tables.issubset(found):
                raise RuntimeError("schema_tables_missing_in_isolated_schema")
        finally:
            conn.close()

        trigger_installed = self._install_budget_guard()
        applied = [x for x in (mig.get("applied") or []) if isinstance(x, str) and safe_label(x)]
        skipped = [x for x in (mig.get("skipped") or []) if isinstance(x, str) and safe_label(x)]
        return {
            "applied": applied[:30],
            "skipped": skipped[:30],
            "db_budget_trigger_installed": bool(trigger_installed),
        }

    def create_identity(self) -> tuple[str, str]:
        from .domain import create_user

        conn = self._connect_schema()
        try:
            user_id, token = create_user(conn)
        finally:
            conn.close()
        return user_id, token

    def ledger_count(self) -> int:
        conn = self._connect_schema()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("SELECT count(*) AS c FROM {}.llm_attempts").format(
                        sql.Identifier(self.schema_name)
                    )
                )
                row = cur.fetchone()
            return int(row["c"]) if row is not None else 0
        finally:
            conn.close()

    def read_ledger_rows(self) -> list[dict[str, Any]]:
        cols_sql = sql.SQL(", ").join(sql.Identifier(c) for c in LEDGER_COLUMNS)
        query = sql.SQL("SELECT {} FROM {}.llm_attempts ORDER BY created_at ASC, attempt_id ASC").format(
            cols_sql, sql.Identifier(self.schema_name)
        )
        conn = self._connect_schema()
        try:
            with conn.cursor() as cur:
                cur.execute(query)
                rows = cur.fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def crosscheck_user_ledger(self, user_id: str, summaries: Mapping[str, Any]) -> dict[str, Any]:
        from llm_gateway.pg_ledger import PostgresLedger

        with PostgresLedger(self.schema_dsn) as pl:
            res = crosscheck_with_ledger_api(pl, user_id, summaries)
        cnt = self.ledger_count()
        expected_calls = (summaries.get("overall") or {}).get("calls")
        row_match = cnt == expected_calls
        res["sql_row_count"] = cnt
        res["row_count_matches"] = row_match
        res["matches"] = bool(res.get("checked")) and bool(res.get("matches")) and row_match
        return res

    def read_learning_db_evidence(self, goal_id: str) -> dict[str, Any]:
        if not isinstance(goal_id, str) or not goal_id:
            return {"ok": False, "error_code": "goal_id_missing"}
        s_ident = sql.Identifier(self.schema_name)
        conn = self._connect_schema()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("SELECT mode FROM {}.learning_goals WHERE goal_id = %s").format(s_ident),
                    (goal_id,),
                )
                grow = cur.fetchone()
                goal_mode = safe_label(grow.get("mode")) if isinstance(grow, dict) else None

                cur.execute(
                    sql.SQL("SELECT count(*) AS c FROM {}.learning_attempts WHERE goal_id = %s").format(s_ident),
                    (goal_id,),
                )
                attempt_rows = int((cur.fetchone() or {}).get("c", 0))

                cur.execute(
                    sql.SQL(
                        "SELECT count(*) AS c FROM {}.learning_events "
                        "WHERE goal_id = %s AND event_type = 'submit'"
                    ).format(s_ident),
                    (goal_id,),
                )
                submit_rows = int((cur.fetchone() or {}).get("c", 0))

                cur.execute(
                    sql.SQL(
                        "SELECT count(*) AS c FROM {}.learning_help_exposures "
                        "WHERE goal_id = %s AND kind IN ('hint', 'example', 'review')"
                    ).format(s_ident),
                    (goal_id,),
                )
                help_rows = int((cur.fetchone() or {}).get("c", 0))

                cur.execute(
                    sql.SQL(
                        "SELECT mode, classification, valid, items FROM {}.learning_assessments "
                        "WHERE goal_id = %s ORDER BY created_at ASC"
                    ).format(s_ident),
                    (goal_id,),
                )
                arows = cur.fetchall()

                cur.execute(
                    sql.SQL(
                        "SELECT provider, deepseek_tier, kimi_cache_ttl, hold_reason "
                        "FROM {}.learning_live_configs WHERE goal_id = %s"
                    ).format(s_ident),
                    (goal_id,),
                )
                lrow = cur.fetchone()

            assessments = []
            for row in arows:
                if not isinstance(row, dict):
                    continue
                raw_items = row.get("items")
                items_out = []
                if isinstance(raw_items, list):
                    for it in raw_items:
                        if not isinstance(it, dict):
                            continue
                        iid = safe_label(it.get("id"))
                        if iid is None:
                            continue
                        items_out.append({"id": iid, "result": safe_label(it.get("result"))})
                valid_val = row.get("valid")
                assessments.append(
                    {
                        "mode": safe_label(row.get("mode")),
                        "classification": safe_label(row.get("classification")),
                        "valid": valid_val if isinstance(valid_val, bool) else None,
                        "items": items_out[:20],
                    }
                )
            live_config = None
            if isinstance(lrow, dict):
                live_config = {
                    "provider": safe_label(lrow.get("provider")),
                    "deepseek_tier": safe_label(lrow.get("deepseek_tier")),
                    "kimi_cache_ttl": safe_label(lrow.get("kimi_cache_ttl")),
                    "hold_reason": safe_label(lrow.get("hold_reason")),
                }
            return {
                "ok": True,
                "goal_mode": goal_mode,
                "learning_attempt_rows": attempt_rows,
                "submit_event_rows": submit_rows,
                "help_exposure_rows": help_rows,
                "assessments": assessments[:20],
                "live_config": live_config,
            }
        finally:
            conn.close()

    def drop_schema(self) -> bool:
        if not _valid_schema_name(self.schema_name):
            return False
        conn = None
        try:
            conn = self._connect_base(autocommit=True)
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema_name))
                )
            return True
        except Exception:
            return False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def default_client_factory(schema_dsn: str) -> Any:
    from fastapi.testclient import TestClient

    from .api import create_app

    app = create_app(database_url=schema_dsn)
    return TestClient(app, raise_server_exceptions=False)


def default_worker_runner(env: Mapping[str, str], timeout_s: float) -> dict[str, Any]:
    """Run exactly `python -m learning.worker --once` once; no pipes held, group-kill on timeout."""
    cmd = [sys.executable, "-B", "-m", "learning.worker", "--once"]
    proc = subprocess.Popen(
        cmd,
        cwd=str(APP_DIR),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        rc = proc.wait(timeout=timeout_s)
        return {"returncode": rc, "timed_out": False}
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            rc = proc.wait(timeout=10)
        except Exception:
            rc = None
        return {"returncode": rc, "timed_out": True}


class _FlowStop(Exception):
    """Internal control-flow stop carrying only a fixed safe code and HTTP status."""

    def __init__(self, code: str, http_status: int | None = None):
        super().__init__(code)
        self.code = safe_label(code) or "flow_stopped"
        self.http_status = _opt_http_status(http_status)


@contextlib.contextmanager
def _temporary_environ(updates: Mapping[str, str]):
    sentinel = object()
    saved: dict[str, Any] = {}
    try:
        for k, v in updates.items():
            saved[k] = os.environ.get(k, sentinel)
            os.environ[k] = v
        yield
    finally:
        for k, old in saved.items():
            try:
                if old is sentinel:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old
            except Exception:
                pass


def _close_quietly(obj: Any) -> None:
    if obj is None:
        return
    close = getattr(obj, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _resp_json_dict(resp: Any) -> dict[str, Any] | None:
    try:
        data = resp.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _resp_status(resp: Any) -> int | None:
    code = getattr(resp, "status_code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return code
    return None


def _detail_code(data: dict[str, Any] | None) -> str | None:
    if isinstance(data, dict):
        return safe_label(data.get("detail"))
    return None


def _positive_rev(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return None


def is_assessable_task(ct: Any) -> bool:
    """Live P2 accepts submit only on current tasks with kind == 'assessment'."""
    return isinstance(ct, Mapping) and ct.get("kind") == "assessment"


def _task_identifiers(ct: Any) -> tuple[str | None, int | None]:
    if not isinstance(ct, Mapping):
        return None, None
    raw_id = ct.get("task_id") if isinstance(ct.get("task_id"), str) else ct.get("id")
    task_id = safe_id(raw_id)
    raw_ver = ct.get("task_version") if ct.get("task_version") is not None else ct.get("version")
    ver = _positive_rev(raw_ver)
    return task_id, ver


def _project_latest_attempt(latest: Any) -> dict[str, Any] | None:
    if not isinstance(latest, Mapping):
        return None
    corrected = latest.get("corrected")
    tv = latest.get("task_version")
    return {
        "attempt_id": safe_id(latest.get("attempt_id")),
        "task_id": safe_id(latest.get("task_id")),
        "task_version": _positive_rev(tv) if _positive_rev(tv) is not None else None,
        "direction": safe_label(latest.get("direction")),
        "help_state": safe_label(latest.get("help_state")),
        "corrected": corrected if isinstance(corrected, bool) else None,
    }


def _project_progress(progress: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(progress, list):
        return out
    for p in progress:
        if not isinstance(p, Mapping):
            continue
        basis_raw = p.get("basis")
        basis = []
        if isinstance(basis_raw, list):
            for b in basis_raw[:20]:
                bid = safe_id(b)
                if bid is not None:
                    basis.append(bid)
        out.append(
            {
                "skill": safe_label(p.get("skill")),
                "state": safe_label(p.get("state")),
                "basis": basis,
            }
        )
    return out[:20]


def _run_learning_flow(
    *,
    client: Any,
    token: str,
    store: Any,
    worker_env: Mapping[str, str],
    worker_runner: Callable[[Mapping[str, str], float], Mapping[str, Any]],
    sleep_fn: Callable[[float], None],
    mono_fn: Callable[[], float],
    config: ProbeConfig,
    counters: dict[str, int],
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    runs: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    modes_observed: set[str] = set()
    state: dict[str, Any] = {
        "goal_id": None,
        "runs": runs,
        "events": events,
        "modes_observed": modes_observed,
        "last_snapshot": None,
        "submitted": {},
        "draft": {"attempted": False, "http_status": None, "draft_revision": None},
        "error": None,
    }

    def observe_modes(obj: Any) -> None:
        if isinstance(obj, Mapping):
            m = safe_label(obj.get("mode"))
            if m is not None:
                modes_observed.add(m)

    def drive_run(goal_id: str, run_id: str, label: str, phase_worker_cap: int) -> dict[str, Any]:
        deadline = mono_fn() + config.poll_timeout_s
        rec: dict[str, Any] = {
            "label": safe_label(label) or "run",
            "run_id": safe_id(run_id),
            "goal_id": safe_id(goal_id),
            "kind": None,
            "initial_status": None,
            "final_status": None,
            "mode": None,
            "committed_revision": None,
            "retryable": None,
            "worker_once_calls": 0,
            "ledger_count_start": None,
            "ledger_count_end": None,
            "outcome": "unknown",
            "last_http_status": None,
        }
        runs.append(rec)
        phase_cap = max(1, min(phase_worker_cap, config.max_worker_once))
        lc_start_recorded = False

        while True:
            r_resp = client.get(f"/v1/goals/{goal_id}/runs/{run_id}", headers=headers)
            s_resp = client.get(f"/v1/goals/{goal_id}", headers=headers)
            r_code = _resp_status(r_resp)
            s_code = _resp_status(s_resp)
            rec["last_http_status"] = r_code
            r_obj = _resp_json_dict(r_resp) if r_code == 200 else None
            s_obj = _resp_json_dict(s_resp) if s_code == 200 else None

            if r_obj is None or s_obj is None:
                rec["outcome"] = "poll_http_error"
                return rec

            st = safe_label(r_obj.get("status"))
            rec["final_status"] = st
            if rec["initial_status"] is None:
                rec["initial_status"] = st
            rec["kind"] = safe_label(r_obj.get("kind")) or rec["kind"]
            rec["mode"] = safe_label(r_obj.get("mode")) or rec["mode"]
            cr = _opt_nonneg_int(r_obj.get("committed_revision"))
            rec["committed_revision"] = cr
            if isinstance(r_obj.get("retryable"), bool):
                rec["retryable"] = r_obj.get("retryable")
            observe_modes(r_obj)
            observe_modes(s_obj)
            state["last_snapshot"] = s_obj

            pr = s_obj.get("pending_runs")
            pending_count = len(pr) if isinstance(pr, list) else -1

            try:
                lc = store.ledger_count()
            except Exception:
                lc = None
            if lc is not None:
                lc = int(lc)
                if not lc_start_recorded:
                    rec["ledger_count_start"] = lc
                    lc_start_recorded = True
                rec["ledger_count_end"] = lc

            if st == "committed" and pending_count == 0:
                rec["outcome"] = "committed"
                return rec
            if st in ("failed", "cancelled", "superseded") and pending_count == 0:
                rec["outcome"] = st
                return rec

            if lc is None:
                rec["outcome"] = "ledger_count_unavailable"
                return rec
            if lc >= config.max_calls:
                rec["outcome"] = "guard_budget_stop"
                return rec
            if (
                counters["worker_once_invocations"] >= config.max_worker_once
                or rec["worker_once_calls"] >= phase_cap
            ):
                rec["outcome"] = "guard_step_stop"
                return rec
            if mono_fn() > deadline:
                rec["outcome"] = "deadline_timeout"
                return rec

            counters["worker_once_invocations"] += 1
            rec["worker_once_calls"] += 1
            wres = worker_runner(worker_env, config.worker_timeout_s)
            timed_out = bool(wres.get("timed_out")) if isinstance(wres, Mapping) else True
            rc = wres.get("returncode") if isinstance(wres, Mapping) else None
            if timed_out:
                counters["worker_timeouts"] += 1
                rec["outcome"] = "worker_timeout"
                return rec
            if rc != 0:
                counters["worker_nonzero_exits"] += 1
                rec["outcome"] = "worker_nonzero_exit"
                return rec
            if config.poll_interval_s > 0:
                sleep_fn(config.poll_interval_s)

    def read_fresh_snapshot(goal_id: str) -> dict[str, Any]:
        s_resp = client.get(f"/v1/goals/{goal_id}", headers=headers)
        s_code = _resp_status(s_resp)
        s_obj = _resp_json_dict(s_resp) if s_code == 200 else None
        if s_obj is None:
            raise _FlowStop("snapshot_http_error", s_code)
        observe_modes(s_obj)
        state["last_snapshot"] = s_obj
        return s_obj

    try:
        goal_body = {
            "event_id": f"lp-goal-{secrets.token_hex(8)}",
            "text": config.goal_text,
            "locale": "zh-CN",
        }
        g_resp = client.post("/v1/goals", json=goal_body, headers=headers)
        g_code = _resp_status(g_resp)
        g_data = _resp_json_dict(g_resp) or {}
        counters["goal_create_events_sent"] += 1
        events.append(
            {
                "kind": "goal_create",
                "http_status": g_code,
                "detail_code": _detail_code(g_data),
                "accepted_run_id": safe_id(g_data.get("run_id")),
                "accepted_revision": _positive_rev(g_data.get("revision")),
                "task_id": None,
                "task_version": None,
            }
        )
        goal_id = g_data.get("goal_id")
        goal_run_id = g_data.get("run_id")
        if g_code != 202 or not isinstance(goal_id, str) or not goal_id or not isinstance(goal_run_id, str):
            raise _FlowStop("goal_create_rejected", g_code)
        state["goal_id"] = goal_id

        g_run = drive_run(goal_id, goal_run_id, "goal_create", min(4, config.max_worker_once))
        if g_run["outcome"] != "committed":
            raise _FlowStop("goal_create_run_not_committed")

        snap = read_fresh_snapshot(goal_id)
        rev = _positive_rev(snap.get("revision"))
        ct = snap.get("current_task") if isinstance(snap.get("current_task"), Mapping) else None
        if rev is None:
            raise _FlowStop("snapshot_revision_invalid")

        if config.branch == "assisted":
            if not is_assessable_task(ct):
                raise _FlowStop("assisted_assessable_task_missing")
            tid, tver = _task_identifiers(ct)
            if tid is None or tver is None:
                raise _FlowStop("task_identity_missing")
            help_body = {
                "event_id": f"lp-help-{secrets.token_hex(8)}",
                "type": "help",
                "expected_learning_revision": rev,
                "task_id": tid,
                "task_version": tver,
                "payload": {"kind": "hint"},
            }
            h_resp = client.post(f"/v1/goals/{goal_id}/events", json=help_body, headers=headers)
            h_code = _resp_status(h_resp)
            h_data = _resp_json_dict(h_resp) or {}
            counters["pre_submit_events_sent"] += 1
            counters["help_events_sent"] += 1
            events.append(
                {
                    "kind": "help",
                    "http_status": h_code,
                    "detail_code": _detail_code(h_data),
                    "accepted_run_id": safe_id(h_data.get("run_id")),
                    "accepted_revision": _positive_rev(h_data.get("revision")),
                    "task_id": safe_id(tid),
                    "task_version": tver,
                }
            )
            h_run_id = h_data.get("run_id")
            if h_code != 202 or not isinstance(h_run_id, str):
                raise _FlowStop("help_event_rejected", h_code)
            h_run = drive_run(goal_id, h_run_id, "pre_submit_help", min(3, config.max_worker_once))
            if h_run["outcome"] != "committed":
                raise _FlowStop("help_run_not_committed")
        elif config.trigger_check or not is_assessable_task(ct):
            ask_body: dict[str, Any] = {
                "event_id": f"lp-ask-{secrets.token_hex(8)}",
                "type": "ask",
                "expected_learning_revision": rev,
                "payload": {"text": FIXED_TRIGGER_ASK_TEXT},
            }
            a_resp = client.post(f"/v1/goals/{goal_id}/events", json=ask_body, headers=headers)
            a_code = _resp_status(a_resp)
            a_data = _resp_json_dict(a_resp) or {}
            counters["pre_submit_events_sent"] += 1
            events.append(
                {
                    "kind": "ask",
                    "http_status": a_code,
                    "detail_code": _detail_code(a_data),
                    "accepted_run_id": safe_id(a_data.get("run_id")),
                    "accepted_revision": _positive_rev(a_data.get("revision")),
                    "task_id": ask_body.get("task_id"),
                    "task_version": ask_body.get("task_version"),
                }
            )
            a_run_id = a_data.get("run_id")
            if a_code != 202 or not isinstance(a_run_id, str):
                raise _FlowStop("ask_event_rejected", a_code)
            a_run = drive_run(goal_id, a_run_id, "pre_submit_check", min(3, config.max_worker_once))
            if a_run["outcome"] != "committed":
                raise _FlowStop("check_run_not_committed")

        if counters["pre_submit_events_sent"] > MAX_PRE_SUBMIT_EVENTS:
            raise _FlowStop("pre_submit_cap_exceeded")

        snap = read_fresh_snapshot(goal_id)
        rev = _positive_rev(snap.get("revision"))
        ct = snap.get("current_task") if isinstance(snap.get("current_task"), Mapping) else None
        if rev is None:
            raise _FlowStop("snapshot_revision_invalid")
        if not is_assessable_task(ct):
            raise _FlowStop("assessable_task_missing_for_submit")
        task_id, task_version = _task_identifiers(ct)
        if task_id is None or task_version is None:
            raise _FlowStop("task_identity_missing")
        public_prompt = ct.get("prompt")
        if not isinstance(public_prompt, str) or not public_prompt.strip():
            raise _FlowStop("public_prompt_missing")

        dir_detail = resolve_public_direction_detail(public_prompt)
        direction = dir_detail["direction"]
        if direction not in ("up", "down"):
            raise _FlowStop("direction_unresolved_from_public")

        draft_rev_raw = ct.get("draft_revision", 0)
        draft_rev = (
            draft_rev_raw
            if isinstance(draft_rev_raw, int) and not isinstance(draft_rev_raw, bool) and draft_rev_raw >= 0
            else 0
        )
        draft_body = {
            "event_id": f"lp-draft-{secrets.token_hex(8)}",
            "task_version": task_version,
            "draft_revision": draft_rev,
            "text": FIXED_DRAFT_TEXT,
        }
        try:
            d_resp = client.put(f"/v1/goals/{goal_id}/tasks/{task_id}/draft", json=draft_body, headers=headers)
            d_code = _resp_status(d_resp)
            d_data = _resp_json_dict(d_resp) or {}
            drv = d_data.get("draft_revision")
            state["draft"] = {
                "attempted": True,
                "http_status": d_code,
                "draft_revision": drv if isinstance(drv, int) and not isinstance(drv, bool) else None,
                "detail_code": _detail_code(d_data),
            }
        except Exception:
            state["draft"] = {"attempted": True, "http_status": None, "draft_revision": None, "failed_safe": True}

        declared_help = "hint" if config.branch == "assisted" else "none"
        reason_text = FIXED_REASON_BY_DIRECTION[direction]
        submit_body = {
            "event_id": f"lp-submit-{secrets.token_hex(8)}",
            "type": "submit",
            "expected_learning_revision": rev,
            "task_id": task_id,
            "task_version": task_version,
            "payload": {"direction": direction, "text": reason_text, "declared_help": declared_help},
        }
        sub_resp = client.post(f"/v1/goals/{goal_id}/events", json=submit_body, headers=headers)
        sub_code = _resp_status(sub_resp)
        sub_data = _resp_json_dict(sub_resp) or {}
        counters["submit_events_sent"] += 1
        sub_run_id = sub_data.get("run_id")
        events.append(
            {
                "kind": "submit",
                "http_status": sub_code,
                "detail_code": _detail_code(sub_data),
                "accepted_run_id": safe_id(sub_run_id),
                "accepted_revision": _positive_rev(sub_data.get("revision")),
                "task_id": safe_id(task_id),
                "task_version": task_version,
            }
        )
        state["submitted"] = {
            "task_id": safe_id(task_id),
            "task_version": task_version,
            "direction": direction,
            "direction_source": safe_label(dir_detail.get("source")),
            "declared_help": declared_help,
            "reason_template": "fixed_zh_k1_inverse_ln_v1",
            "http_status": sub_code,
        }
        if sub_code != 202 or not isinstance(sub_run_id, str):
            raise _FlowStop("submit_rejected", sub_code)

        s_run = drive_run(goal_id, sub_run_id, "submit", min(4, config.max_worker_once))
        if s_run["outcome"] != "committed":
            raise _FlowStop("submit_run_not_committed")
        read_fresh_snapshot(goal_id)
    except _FlowStop as stop:
        state["error"] = {"code": stop.code, "http_status": stop.http_status, "error_type": "FlowStop"}
    except Exception as exc:
        state["error"] = {"code": "flow_exception", "http_status": None, "error_type": _safe_exc_type(exc)}

    state["modes_observed"] = sorted(m for m in modes_observed if m)
    return state


def _opt_int_or_none(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _project_db_evidence(db_evidence: Any) -> dict[str, Any]:
    if not isinstance(db_evidence, Mapping):
        return {"ok": False, "error_code": "invalid_learning_db_evidence"}
    raw_list = db_evidence.get("assessments")
    assessments_out: list[dict[str, Any]] = []
    if isinstance(raw_list, list):
        for a in raw_list[:20]:
            if not isinstance(a, Mapping):
                continue
            items_out: list[dict[str, Any]] = []
            raw_items = a.get("items")
            if isinstance(raw_items, list):
                for it in raw_items[:20]:
                    if not isinstance(it, Mapping):
                        continue
                    iid = safe_label(it.get("id"))
                    if iid is None:
                        continue
                    items_out.append({"id": iid, "result": safe_label(it.get("result"))})
            valid_val = a.get("valid")
            assessments_out.append(
                {
                    "mode": safe_label(a.get("mode")),
                    "classification": safe_label(a.get("classification")),
                    "valid": valid_val if isinstance(valid_val, bool) else None,
                    "items": items_out,
                }
            )
    lc_raw = db_evidence.get("live_config")
    live_config = None
    if isinstance(lc_raw, Mapping):
        live_config = {
            "provider": safe_label(lc_raw.get("provider")),
            "deepseek_tier": safe_label(lc_raw.get("deepseek_tier")),
            "kimi_cache_ttl": safe_label(lc_raw.get("kimi_cache_ttl")),
            "hold_reason": safe_label(lc_raw.get("hold_reason")),
        }
    out: dict[str, Any] = {
        "ok": db_evidence.get("ok") is True,
        "goal_mode": safe_label(db_evidence.get("goal_mode")),
        "learning_attempt_rows": _opt_int_or_none(db_evidence.get("learning_attempt_rows")),
        "submit_event_rows": _opt_int_or_none(db_evidence.get("submit_event_rows")),
        "help_exposure_rows": _opt_int_or_none(db_evidence.get("help_exposure_rows")),
        "assessments": assessments_out,
        "live_config": live_config,
    }
    if isinstance(db_evidence.get("error_code"), str):
        out["error_code"] = safe_label(db_evidence.get("error_code"))
    if isinstance(db_evidence.get("error_type"), str):
        out["error_type"] = safe_label(db_evidence.get("error_type"))
    return out


def _project_crosscheck(cc: Any) -> dict[str, Any]:
    if not isinstance(cc, Mapping):
        return {"checked": False, "matches": False}
    out: dict[str, Any] = {
        "checked": cc.get("checked") is True,
        "matches": cc.get("matches") is True,
    }
    for key in ("mismatches", "additivity_problems"):
        vals = cc.get(key)
        if isinstance(vals, list):
            cleaned = []
            for v in vals[:50]:
                sv = safe_label(v, max_len=160)
                if sv is not None:
                    cleaned.append(sv)
            out[key] = cleaned
    if _opt_int_or_none(cc.get("sql_row_count")) is not None:
        out["sql_row_count"] = cc["sql_row_count"]
    if isinstance(cc.get("row_count_matches"), bool):
        out["row_count_matches"] = cc["row_count_matches"]
    if isinstance(cc.get("error_type"), str):
        out["error_type"] = safe_label(cc.get("error_type"))
    return out


def _build_checks(
    *,
    config: ProbeConfig,
    setup_ok: bool,
    flow: dict[str, Any],
    db_evidence: Mapping[str, Any],
    ledger_rows: list[dict[str, Any]],
    ledger_read_ok: bool,
    ledger_count_end: int | None,
    summaries: Mapping[str, Any],
    crosscheck: Mapping[str, Any],
    expected_tier: str,
    counters: Mapping[str, int],
) -> dict[str, bool]:
    last_snap = flow.get("last_snapshot") if isinstance(flow.get("last_snapshot"), Mapping) else {}
    mode_snapshot = safe_label(last_snap.get("mode"))
    pending_raw = last_snap.get("pending_runs")
    pending_count = len(pending_raw) if isinstance(pending_raw, list) else None
    retryable_present = (
        bool(last_snap.get("retryable_run")) if "retryable_run" in last_snap else None
    )
    runs = flow.get("runs") if isinstance(flow.get("runs"), list) else []

    run_records_ok = (
        len(runs) > 0
        and all(isinstance(r, Mapping) and r.get("outcome") == "committed" and r.get("final_status") == "committed" for r in runs)
        and pending_count == 0
        and retryable_present is False
    )

    sub = flow.get("submitted") if isinstance(flow.get("submitted"), Mapping) else {}
    sub_tid = sub.get("task_id")
    sub_tver = sub.get("task_version")
    sub_dir = sub.get("direction")
    latest = _project_latest_attempt(last_snap.get("latest_attempt")) or {}

    single_answer = (
        counters.get("submit_events_sent") == 1
        and db_evidence.get("ok") is True
        and db_evidence.get("submit_event_rows") == 1
        and db_evidence.get("learning_attempt_rows") == 1
        and bool(latest)
        and latest.get("task_id") == sub_tid
        and latest.get("task_version") == sub_tver
        and latest.get("direction") == sub_dir
        and latest.get("corrected") is False
    )

    if config.branch == "independent":
        help_ok = (
            counters.get("help_events_sent") == 0
            and counters.get("pre_submit_events_sent", 0) <= MAX_PRE_SUBMIT_EVENTS
            and db_evidence.get("ok") is True
            and db_evidence.get("help_exposure_rows") == 0
            and latest.get("help_state") == "none"
        )
    else:
        help_ok = (
            counters.get("help_events_sent") == 1
            and counters.get("pre_submit_events_sent") == 1
            and db_evidence.get("ok") is True
            and db_evidence.get("help_exposure_rows") == 1
            and latest.get("help_state") not in (None, "none")
        )

    assessments = db_evidence.get("assessments") if isinstance(db_evidence.get("assessments"), list) else []
    valid_assessments = [a for a in assessments if isinstance(a, Mapping) and a.get("valid") is True]
    reason_met = False
    if db_evidence.get("ok") is True and assessments and valid_assessments:
        if all(a.get("mode") == "live" for a in assessments):
            target_a = valid_assessments[-1]
            items = target_a.get("items") if isinstance(target_a.get("items"), list) else []
            r_items = [it for it in items if isinstance(it, Mapping) and it.get("id") == "reason"]
            d_items = [it for it in items if isinstance(it, Mapping) and it.get("id") == "direction"]
            reason_met = (
                len(r_items) == 1
                and r_items[0].get("result") == "met"
                and all(it.get("result") == "met" for it in d_items)
            )

    overall = summaries.get("overall") or {}
    calls = int(overall.get("calls") or 0)
    arithmetic_clean = all(
        not (set(e.get("pending_reasons") or []) & ARITHMETIC_REASON_CODES) for e in ledger_rows
    )
    provider_tier_ok = (
        calls >= 1
        and all(e.get("provider") == config.provider for e in ledger_rows)
        and all(e.get("price_tier") == expected_tier for e in ledger_rows)
        and all(e.get("price_version") for e in ledger_rows)
    )

    caps_ok = (
        counters.get("goal_create_events_sent") == 1
        and counters.get("pre_submit_events_sent", 0) <= MAX_PRE_SUBMIT_EVENTS
        and counters.get("submit_events_sent") <= MAX_SUBMIT_EVENTS
        and counters.get("worker_once_invocations", 0) <= config.max_worker_once
    )

    db_ok = db_evidence.get("ok") is True
    lc = db_evidence.get("live_config") if isinstance(db_evidence.get("live_config"), Mapping) else {}
    live_cfg_ok = isinstance(lc, Mapping) and bool(lc) and lc.get("provider") == config.provider
    if live_cfg_ok and config.provider == "deepseek":
        live_cfg_ok = lc.get("deepseek_tier") == expected_tier
    elif live_cfg_ok and config.provider == "kimi":
        live_cfg_ok = lc.get("kimi_cache_ttl") == expected_tier
    checks = {
        "setup_ok": bool(setup_ok),
        "flow_completed_without_error": flow.get("error") is None,
        "snapshot_live_mode": mode_snapshot == "live",
        "db_goal_live_mode": bool(db_ok and db_evidence.get("goal_mode") == "live"),
        "live_config_matches_cli": bool(live_cfg_ok),
        "runs_committed": bool(run_records_ok),
        "single_synthetic_answer": bool(single_answer),
        "direction_publicly_resolved": sub_dir in ("up", "down"),
        "help_branch_consistent": bool(help_ok),
        "assessment_live_reason_met": bool(reason_met),
        "ledger_read_ok": bool(ledger_read_ok),
        "ledger_recorded": bool(ledger_read_ok and calls >= 1),
        "ledger_provider_and_tier_match": bool(provider_tier_ok),
        "ledger_budget_within_cap": bool(
            calls <= config.max_calls and config.max_calls <= MAX_PROVIDER_CALLS
        ),
        "ledger_no_unknown_or_in_flight_cost": bool(
            ledger_read_ok and overall.get("unknown_count") == 0 and overall.get("in_flight_count") == 0
        ),
        "ledger_usage_arithmetic_valid": bool(ledger_read_ok and arithmetic_clean),
        "ledger_crosscheck_ok": bool(
            crosscheck.get("checked") is True and crosscheck.get("matches") is True
        ),
        "ledger_row_count_matches": bool(
            ledger_read_ok and ledger_count_end is not None and ledger_count_end == calls
        ),
        "budget_event_caps_respected": bool(caps_ok),
    }
    return checks


def _build_billing_block(
    config: ProbeConfig,
    key_env_name: str,
    window_start_iso: str,
    window_end_iso: str,
    ledger_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    created_vals = sorted(e["created_at"] for e in ledger_rows if isinstance(e.get("created_at"), str))
    min_created = created_vals[0] if created_vals else None
    max_created = created_vals[-1] if created_vals else None
    is_kimi = config.provider == "kimi"
    notes = [
        "金额为账本记录的真实 usage 与对应价格版本/档位目录标价计算的估算纳元（1 元 = 10^9 纳元），不是供应商已扣费或实付金额。",
        "本工具绝不宣称已扣费；实际账单只能由人工在同一 UTC 时间窗口、同一供应商账号下对照供应商控制台/账单确认。",
        "unknown_count 大于 0 时 total_cost_nano / estimated_cost_nano 仅为已知部分之和，金额尚不完整。",
    ]
    if is_kimi:
        notes.append(
            "Kimi Flash 官方目录价尚未公开：账本仅结算并汇总真实 token 用量，费用列保持 NULL（计入 unknown_count），"
            "不借用 K3.1 Pro 费率、不填零；须待官方价格公布后按价格版本另行核账。"
        )
    return {
        "cost_basis": "real_usage_unpriced_catalog_pending" if is_kimi else "real_usage_list_price_estimate",
        "usage_source": "ledger_recorded_provider_usage",
        "currency": "CNY",
        "nano_per_cny": 1_000_000_000,
        "price_version_reference": KIMI_FLASH_PRICE_VERSION if is_kimi else _PRICE_VERSION,
        "charged_amount_confirmed": False,
        "charged_amount_nano": None,
        "notes": notes,
        "manual_bill_check": {
            "status": "manual_only_unverified",
            "provider": config.provider if config.provider in PROVIDERS else None,
            "key_env_name": key_env_name if key_env_name in PROVIDER_KEY_ENV.values() else None,
            "same_account_required": True,
            "same_window_required": True,
            "window_utc": {"start_utc": window_start_iso, "end_utc": window_end_iso},
            "attempt_span_utc": {"min_created_at": min_created, "max_created_at": max_created},
            "human_checks": [
                "use_same_provider_account_as_key_env_name",
                "convert_and_compare_same_utc_window_allowing_billing_delay_and_timezone",
                "verify_peak_offpeak_tier_or_cache_ttl_against_console_itemization",
                "account_for_discounts_credits_promotions_and_failed_attempt_usage",
            ],
        },
    }


def _ensure_window_covers(
    start_iso: str, end_iso: str, ledger_rows: list[dict[str, Any]]
) -> tuple[str, str]:
    def parse(s: str) -> datetime | None:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None

    start_dt = parse(start_iso) or datetime.now(timezone.utc)
    end_dt = parse(end_iso) or start_dt
    times = []
    for e in ledger_rows:
        c = e.get("created_at")
        if isinstance(c, str):
            dt = parse(c)
            if dt is not None:
                times.append(dt.astimezone(timezone.utc))
    if times:
        mn, mx = min(times), max(times)
        start_dt = min(start_dt, mn.astimezone(timezone.utc))
        end_dt = max(end_dt, (mx.astimezone(timezone.utc) + timedelta(seconds=1)))
    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(seconds=1)
    fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return fmt(start_dt), fmt(end_dt)


def _safe_stderr(err: TextIO | None, message: str) -> None:
    if err is None:
        return
    try:
        err.write(message)
        err.flush()
    except Exception:
        pass


def execute_probe(
    config: ProbeConfig,
    *,
    env: Mapping[str, str] | None = None,
    deps: ProbeDependencies | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run prechecks -> isolated live probe -> emit JSON BEFORE cleanup -> drop own schema.

    Returns process exit code (0 only when report ok=True and emit + cleanup succeed;
    1 for unqualified/error runs or emit/cleanup failure; 2 for precheck refusal).
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    env_map: Mapping[str, str] = env if env is not None else os.environ
    d = deps if deps is not None else ProbeDependencies()

    pre_err = config_precheck_error(config, env_map)
    if pre_err is not None:
        report = base_report(config, env_map)
        report["error_code"] = pre_err
        if pre_err == "missing_api_key":
            report["missing_key_env"] = PROVIDER_KEY_ENV[config.provider]
        elif pre_err == KIMI_FLASH_UNAVAILABLE_CODE and config.provider == "kimi":
            reason = kimi_flash_unavailable_reason(env_map, require_api_key=True)
            report["unavailable_reason"] = reason
            if reason == "missing_product_api_key":
                report["missing_key_env"] = KIMI_PRODUCT_API_KEY_ENV
        report["checks"] = {"precheck": False}
        safe = sanitize_report(report, collect_sensitive_values(env_map))
        try:
            write_report_json(safe, output=None, stdout=out)
        except Exception:
            pass
        return 2

    base_test_dsn = str(env_map.get("TEST_DATABASE_URL"))
    ds_tier, kimi_ttl = resolve_tiers(config, env_map)
    expected_tier = ds_tier if config.provider == "deepseek" else kimi_ttl
    key_env_name = PROVIDER_KEY_ENV[config.provider]

    if d.schema_name is not None:
        schema_name = d.schema_name
    else:
        schema_name = SCHEMA_PREFIX + secrets.token_hex(8)
    if not _valid_schema_name(schema_name):
        safe = minimal_safe_error_report("invalid_schema_generation", config.provider)
        try:
            write_report_json(safe, output=None, stdout=out)
        except Exception:
            pass
        return 2
    schema_dsn = dsn_for_schema(base_test_dsn, schema_name)

    now_utc = d.now_utc_fn or (lambda: datetime.now(timezone.utc))
    mono_fn = d.monotonic_fn or time.monotonic
    sleep_fn = d.sleep_fn or time.sleep
    store_factory = d.store_factory or (
        lambda base_dsn, sch: PgProbeStore(base_dsn, sch, max_calls=config.max_calls)
    )
    client_factory = d.client_factory or default_client_factory
    worker_runner = d.worker_runner or default_worker_runner

    window_start_iso = to_utc_iso_z(now_utc()) or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    extra_secrets: list[str] = []
    try:
        pw = conninfo_to_dict(base_test_dsn).get("password")
        if isinstance(pw, str):
            extra_secrets.append(pw)
    except Exception:
        pass
    kv = env_map.get(key_env_name)
    if isinstance(kv, str):
        extra_secrets.append(kv)

    store: Any = None
    setup_ok = False
    setup_info: dict[str, Any] = {}
    user_id_raw: str | None = None
    user_token: str | None = None
    setup_error: dict[str, Any] | None = None
    flow: dict[str, Any] = {
        "goal_id": None, "runs": [], "events": [], "modes_observed": [],
        "last_snapshot": None, "submitted": {}, "draft": {"attempted": False},
        "error": {"code": "flow_not_started"},
    }
    db_evidence: dict[str, Any] = {"ok": False, "error_code": "not_collected"}
    ledger_rows: list[dict[str, Any]] = []
    ledger_count_end: int | None = None
    ledger_read_ok = False
    ledger_error_type: str | None = None
    crosscheck: dict[str, Any] = {"checked": False, "matches": False}
    budget_trigger_installed = False

    counters = {
        "goal_create_events_sent": 0,
        "pre_submit_events_sent": 0,
        "help_events_sent": 0,
        "submit_events_sent": 0,
        "worker_once_invocations": 0,
        "worker_nonzero_exits": 0,
        "worker_timeouts": 0,
    }

    # Phase A: schema + migrations + identity (never touches public or non-test DB)
    try:
        store = store_factory(base_test_dsn, schema_name)
        setup_info = store.setup_schema() or {}
        budget_trigger_installed = bool(setup_info.get("db_budget_trigger_installed"))
        uid, tok = store.create_identity()
        if not isinstance(uid, str) or not uid or not isinstance(tok, str) or not tok:
            raise RuntimeError("identity_invalid")
        user_id_raw, user_token = uid, tok
        extra_secrets.append(user_token)
        setup_ok = True
    except BaseException as exc:
        setup_error = {"code": "setup_or_identity_failed", "error_type": _safe_exc_type(exc)}

    # Phase B: five v1 endpoints via TestClient (always closed before emit/cleanup)
    if setup_ok and store is not None and user_token is not None:
        client = None
        try:
            worker_env = build_worker_env(env_map, schema_dsn, config.provider, ds_tier, kimi_ttl)
            environ_updates = {
                "DATABASE_URL": schema_dsn,
                "LEARNING_MODE": "live",
                "LEARNING_PROVIDER": config.provider,
                "LEARNING_DEEPSEEK_TIER": ds_tier,
                "LEARNING_KIMI_CACHE_TTL": kimi_ttl,
            }
            if config.provider == "kimi":
                environ_updates[KIMI_FLASH_ENABLE_ENV] = "1"
            with _temporary_environ(environ_updates):
                client = client_factory(schema_dsn)
                flow = _run_learning_flow(
                    client=client,
                    token=user_token,
                    store=store,
                    worker_env=worker_env,
                    worker_runner=worker_runner,
                    sleep_fn=sleep_fn,
                    mono_fn=mono_fn,
                    config=config,
                    counters=counters,
                )
        except BaseException as exc:
            flow["error"] = {"code": "flow_orchestration_exception", "error_type": _safe_exc_type(exc)}
        finally:
            _close_quietly(client)

    # Phase C: collect evidence (best effort, each isolated so report always emitted)
    if store is not None:
        try:
            ledger_rows = [build_attempt_entry(r) for r in (store.read_ledger_rows() or []) if isinstance(r, Mapping)]
            ledger_rows.sort(key=lambda e: (e.get("created_at") or "", e.get("attempt_id") or ""))
            ledger_count_end = int(store.ledger_count())
            ledger_read_ok = True
        except BaseException as exc:
            ledger_rows = []
            ledger_read_ok = False
            ledger_error_type = _safe_exc_type(exc)

        goal_for_db = flow.get("goal_id") if isinstance(flow.get("goal_id"), str) else None
        try:
            db_evidence = store.read_learning_db_evidence(goal_for_db) if goal_for_db else {
                "ok": False, "error_code": "goal_id_not_created"
            }
            if not isinstance(db_evidence, dict):
                db_evidence = {"ok": False, "error_code": "invalid_learning_db_evidence"}
        except BaseException as exc:
            db_evidence = {"ok": False, "error_code": "learning_db_evidence_exception", "error_type": _safe_exc_type(exc)}

    all_secrets = collect_sensitive_values(env_map, extra_secrets)
    sanitized: dict[str, Any] = minimal_safe_error_report("report_build_failed", config.provider)
    primary_ok = False
    cleanup_ok = True

    try:
        try:
            summaries = build_summaries(ledger_rows)
            overall = summaries["overall"]
            if ledger_read_ok and user_id_raw is not None and store is not None:
                try:
                    crosscheck = store.crosscheck_user_ledger(user_id_raw, summaries)
                    if not isinstance(crosscheck, dict):
                        crosscheck = {"checked": False, "matches": False}
                    else:
                        add_problems = summary_additivity_problems(summaries)
                        if add_problems:
                            crosscheck["additivity_problems"] = add_problems
                            crosscheck["matches"] = False
                except BaseException as exc:
                    crosscheck = {
                        "checked": False,
                        "matches": False,
                        "mismatches": ["crosscheck_exception"],
                        "error_type": _safe_exc_type(exc),
                    }

            cap_exceeded_observed = bool(
                overall["calls"] > config.max_calls
                or (ledger_count_end is not None and ledger_count_end > config.max_calls)
            )
            raw_end_iso = to_utc_iso_z(now_utc()) or window_start_iso
            window_start_iso, window_end_iso = _ensure_window_covers(window_start_iso, raw_end_iso, ledger_rows)

            safe_db_evidence = _project_db_evidence(db_evidence)
            safe_crosscheck = _project_crosscheck(crosscheck)

            checks = _build_checks(
                config=config,
                setup_ok=setup_ok,
                flow=flow,
                db_evidence=safe_db_evidence,
                ledger_rows=ledger_rows,
                ledger_read_ok=ledger_read_ok,
                ledger_count_end=ledger_count_end,
                summaries=summaries,
                crosscheck=safe_crosscheck,
                expected_tier=expected_tier,
                counters=counters,
            )
            ok = all(checks.values())

            last_snap = flow.get("last_snapshot") if isinstance(flow.get("last_snapshot"), Mapping) else {}
            ct_final = last_snap.get("current_task") if isinstance(last_snap.get("current_task"), Mapping) else {}
            fin_tid = ct_final.get("task_id") if isinstance(ct_final.get("task_id"), str) else ct_final.get("id")
            rev_final = last_snap.get("revision")
            pending_raw = last_snap.get("pending_runs")

            if ok:
                top_error_code = None
            elif setup_error is not None:
                top_error_code = setup_error.get("code")
            elif isinstance(flow.get("error"), Mapping) and flow["error"].get("code"):
                top_error_code = flow["error"]["code"]
            elif not ledger_read_ok:
                top_error_code = "ledger_read_failed"
            else:
                top_error_code = "checks_failed"
            top_error_code = safe_label(top_error_code) if top_error_code is not None else None

            strict_disclosure = (
                STRICT_CAP_DISCLOSURE_WITH_DB if budget_trigger_installed else STRICT_CAP_DISCLOSURE_WITHOUT_DB
            )

            learning_section = {
                "goal_id": safe_id(flow.get("goal_id")),
                "mode_snapshot": safe_label(last_snap.get("mode")),
                "modes_observed": flow.get("modes_observed") if isinstance(flow.get("modes_observed"), list) else [],
                "goal_status": safe_label(last_snap.get("status")),
                "revision_final": rev_final if isinstance(rev_final, int) and not isinstance(rev_final, bool) else None,
                "pending_runs_count": len(pending_raw) if isinstance(pending_raw, list) else None,
                "retryable_run_present": bool(last_snap.get("retryable_run")) if "retryable_run" in last_snap else None,
                "final_current_task_id": safe_id(fin_tid),
                "runs": flow.get("runs") or [],
                "events": flow.get("events") or [],
                "draft": flow.get("draft") or {},
                "submitted": flow.get("submitted") or {},
                "latest_attempt": _project_latest_attempt(last_snap.get("latest_attempt")),
                "progress": _project_progress(last_snap.get("progress")),
                "db_evidence": safe_db_evidence,
                "error": flow.get("error"),
                "setup_error": setup_error,
                "ledger_error_type": ledger_error_type,
            }

            migrations_info = {
                "applied": [x for x in (setup_info.get("applied") or []) if isinstance(x, str) and safe_label(x)][:30],
                "skipped": [x for x in (setup_info.get("skipped") or []) if isinstance(x, str) and safe_label(x)][:30],
            }

            budget_section = {
                "provider": config.provider,
                "max_actual_calls_per_provider": config.max_calls,
                "hard_budget_ceiling": MAX_PROVIDER_CALLS,
                "worker_invocation_mode": "script_driven_once_only_no_background_worker_no_cross_provider_no_script_retry",
                "worker_command_shape": ["python", "-B", "-m", "learning.worker", "--once"],
                "pre_submit_event_cap": MAX_PRE_SUBMIT_EVENTS,
                "submit_event_cap": MAX_SUBMIT_EVENTS,
                "max_worker_once_invocations": config.max_worker_once,
                "ledger_checked_before_each_worker": True,
                "worker_env_only_selected_provider_key": True,
                "db_reservation_insert_guard_installed": budget_trigger_installed,
                "strict_reservation_cap_enforced": budget_trigger_installed,
                "cap_exceeded_observed": cap_exceeded_observed,
                "counters": {**counters, "ledger_attempts_at_end": overall["calls"]},
                "migrations": migrations_info,
                "strict_cap_disclosure": strict_disclosure,
            }

            failed_checks = sorted(k for k, v in checks.items() if not v)
            pending_section = {
                "unknown_cost_count": overall["unknown_count"],
                "in_flight_count": overall["in_flight_count"],
                "failed_attempts_count": sum(1 for e in ledger_rows if e.get("status") == "failed"),
                "reasoning_unreported_count": overall["reasoning_unknown_count"],
                "attempt_ids_pending": [e["attempt_id"] for e in ledger_rows if e.get("pending_review") and e.get("attempt_id")],
                "failed_checks": failed_checks,
            }

            report = base_report(config, env_map)
            report.update(
                {
                    "ok": ok,
                    "status": "ok" if ok else ("error" if (not setup_ok or flow.get("error") is not None or not ledger_read_ok) else "unqualified"),
                    "error_code": top_error_code,
                    "window_utc": {"start_utc": window_start_iso, "end_utc": window_end_iso},
                    "attempts": ledger_rows,
                    "by_user": summaries["by_user"],
                    "by_provider": summaries["by_provider"],
                    "by_user_provider": summaries["by_user_provider"],
                    "summary": overall,
                    "pending_review": pending_section,
                    "billing": _build_billing_block(config, key_env_name, window_start_iso, window_end_iso, ledger_rows),
                    "learning": learning_section,
                    "budget": budget_section,
                    "ledger_crosscheck": safe_crosscheck,
                    "checks": checks,
                    "isolation": {
                        "schema": schema_name,
                        "test_database_guard": "TEST_DATABASE_URL dbname ends with _test and != _test",
                        "ambient_database_url_used": False,
                        "search_path_restricted_to_schema": True,
                        "identity_created_in_schema": setup_ok,
                    },
                    "cleanup": {
                        "timing": "after_report_emit",
                        "schema": schema_name,
                        "note": "Report is emitted before DROP SCHEMA IF EXISTS for this random schema.",
                    },
                }
            )
            candidate = sanitize_report(report, all_secrets)
            if isinstance(candidate, dict) and isinstance(candidate.get("ok"), bool):
                sanitized = candidate
        except BaseException:
            sanitized = minimal_safe_error_report("report_build_failed", config.provider)

        # Emit evidence BEFORE cleanup. Never overwrite --output.
        try:
            write_report_json(sanitized, output=config.output, stdout=out)
            primary_ok = True
        except BaseException:
            primary_ok = False
        if not primary_ok:
            try:
                write_report_json(sanitized, output=None, stdout=out)
            except BaseException:
                pass
            _safe_stderr(err, "live_probe: primary output target failed; stdout fallback attempted\n")
    except BaseException:
        try:
            write_report_json(minimal_safe_error_report("report_emit_failed", config.provider), output=None, stdout=out)
        except BaseException:
            pass
    finally:
        # Cleanup own random schema AFTER report emission attempt, in every case.
        if store is not None:
            try:
                cleanup_ok = bool(store.drop_schema())
            except BaseException:
                cleanup_ok = False

    if not cleanup_ok and _valid_schema_name(schema_name):
        _safe_stderr(err, f"live_probe: schema cleanup failed schema={schema_name}\n")

    final_ok = bool(sanitized.get("ok")) if isinstance(sanitized, Mapping) else False
    return 0 if (final_ok and primary_ok and cleanup_ok) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = _SafeArgumentParser(prog="python -m learning.live_probe", description=__doc__.splitlines()[0])
    parser.add_argument("--provider", required=True, choices=list(PROVIDERS))
    parser.add_argument("--execute", action="store_true", help="explicitly execute online probe (required)")
    parser.add_argument("--branch", choices=list(BRANCHES), default="independent")
    parser.add_argument("--trigger-check", action="store_true", help="send at most one pre-submit check ask in independent branch")
    parser.add_argument("--deepseek-tier", choices=list(DEEPSEEK_TIERS), default=None)
    parser.add_argument("--kimi-cache-ttl", choices=list(KIMI_TTLS), default=None)
    parser.add_argument("--max-calls", type=int, default=MAX_PROVIDER_CALLS, help="per-provider call budget (1..5)")
    parser.add_argument("--max-worker-once", type=int, default=DEFAULT_MAX_WORKER_ONCE, help="high-level cap on worker --once runs")
    parser.add_argument("--timeout-seconds", type=float, default=240.0, help="overall learning flow deadline seconds")
    parser.add_argument("--output", default=None, help="write JSON report to this NEW path (never overwrite); default stdout")
    return parser


def _config_from_args(args: argparse.Namespace) -> ProbeConfig:
    return ProbeConfig(
        provider=args.provider,
        execute=bool(args.execute),
        branch=args.branch,
        trigger_check=bool(args.trigger_check),
        deepseek_tier=args.deepseek_tier,
        kimi_cache_ttl=args.kimi_cache_ttl,
        max_calls=args.max_calls,
        max_worker_once=args.max_worker_once,
        poll_timeout_s=args.timeout_seconds,
        output=args.output,
    )


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    deps: ProbeDependencies | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    env_map: Mapping[str, str] = env if env is not None else os.environ

    try:
        parser = build_parser()
        try:
            args = parser.parse_args(argv)
        except _CliArgumentError:
            cfg = ProbeConfig(provider="")
            report = base_report(cfg, env_map)
            report["error_code"] = "invalid_arguments"
            safe = sanitize_report(report, collect_sensitive_values(env_map))
            try:
                write_report_json(safe, output=None, stdout=out_stream)
            except BaseException:
                pass
            return 2
        except _CliExit as exc:
            return exc.status

        config = _config_from_args(args)
        return execute_probe(config, env=env_map, deps=deps, stdout=out_stream, stderr=err_stream)
    except BaseException:
        fallback = minimal_safe_error_report("unexpected_cli_error")
        try:
            write_report_json(fallback, output=None, stdout=out_stream)
        except BaseException:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
