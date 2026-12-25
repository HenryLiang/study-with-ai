"""Live K1 orchestration over LiveModels and Gateway with PostgresLedger.

Mode and provider are fixed on the goal at creation. Every model request runs outside
database transactions and locks, under a lease renewed to cover the bounded call, with
logical_id stable per logical step and a fresh physical attempt_id per model attempt.
"""

from __future__ import annotations

import math
import os
from typing import Any, Callable, Mapping

from psycopg.types.json import Jsonb

from llm_gateway.errors import (
    GatewayError,
    MissingAPIKeyError,
    ProviderHTTPError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from llm_gateway.gateway import Gateway
from llm_gateway.model_policy import (
    KIMI_FLASH_UNAVAILABLE_CODE,
    kimi_flash_unavailable_reason,
)
from llm_gateway.pg_ledger import PostgresLedger

from . import db, domain, k1
from .hashing import new_id, sha256_hex
from .live_models import LiveModels, LiveOutputError

LIVE_MODE = "live"
DEFAULT_MODEL_TIMEOUT = 20.0
LEASE_MARGIN_SECONDS = 15.0
MIN_CLAIM_LEASE_SECONDS = 60.0
VALID_CLASSIFICATIONS = ("independent", "assisted", "partial", "review", "pending")
GENERIC_RETRYABLE_MESSAGE = "本轮处理失败，进度已保存，可以重试。"


class _CommitAbort(Exception):
    def __init__(self, outcome: str, error_code: str | None = None):
        super().__init__(outcome)
        self.outcome = outcome
        self.error_code = error_code


def _env_map(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def startup_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    e = _env_map(env)

    def clean(name: str) -> str | None:
        raw = e.get(name)
        if not isinstance(raw, str):
            return None
        value = raw.strip()
        return value or None

    return {
        "mode": LIVE_MODE,
        "provider": clean("LEARNING_PROVIDER"),
        "deepseek_tier": clean("LEARNING_DEEPSEEK_TIER"),
        "kimi_cache_ttl": clean("LEARNING_KIMI_CACHE_TTL") or "5m",
    }


def model_timeout(env: Mapping[str, str] | None = None) -> float:
    raw = _env_map(env).get("LEARNING_MODEL_TIMEOUT_SECONDS")
    if raw is None or raw == "":
        return DEFAULT_MODEL_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_MODEL_TIMEOUT
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_MODEL_TIMEOUT
    return value


def validate_live_config(
    cfg: Mapping[str, Any] | None, env_map: Mapping[str, str]
) -> str | None:
    if not cfg:
        return "live_config_error"
    provider = cfg.get("provider")
    if provider not in ("deepseek", "kimi"):
        return "live_config_error"
    if provider == "deepseek" and cfg.get("deepseek_tier") not in ("peak", "offpeak"):
        return "live_config_error"
    ttl = cfg.get("kimi_cache_ttl") or "5m"
    if ttl not in ("5m", "1h"):
        return "live_config_error"
    if provider == "kimi":
        if kimi_flash_unavailable_reason(env_map, require_api_key=True) is not None:
            return KIMI_FLASH_UNAVAILABLE_CODE
        return None
    key = env_map.get("DEEPSEEK_API_KEY")
    if not isinstance(key, str) or not key.strip():
        return "live_config_error"
    return None


def build_gateway(
    dsn: str,
    *,
    transport: Any = None,
    env: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_MODEL_TIMEOUT,
) -> Gateway:
    ledger = PostgresLedger(dsn)
    try:
        return Gateway(ledger=ledger, transport=transport, timeout=timeout, env=env)
    except Exception:
        ledger.close()
        raise


def build_models(
    gateway: Gateway,
    provider: str,
    *,
    deepseek_tier: str | None = None,
    kimi_cache_ttl: str = "5m",
    timeout: float = DEFAULT_MODEL_TIMEOUT,
) -> LiveModels:
    return LiveModels(
        gateway,
        provider,
        deepseek_tier=deepseek_tier,
        kimi_cache_ttl=kimi_cache_ttl,
        timeout=timeout,
    )


def _load_live_config(conn, owner_id: str, goal_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM learning_live_configs WHERE owner_id = %s AND goal_id = %s",
        (owner_id, goal_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _find_step(steps: list | None, name: str) -> dict | None:
    for s in steps or []:
        if isinstance(s, dict) and s.get("name") == name:
            return s
    return None


def _safe_error_code(exc: Exception) -> str:
    if isinstance(exc, (ProviderTimeoutError, TimeoutError)):
        return "model_timeout"
    if isinstance(exc, ProviderUnavailableError):
        return KIMI_FLASH_UNAVAILABLE_CODE if exc.provider == "kimi" else "model_unavailable"
    if isinstance(exc, MissingAPIKeyError):
        return "live_config_error"
    if isinstance(exc, LiveOutputError):
        return "model_output_rejected"
    if isinstance(exc, ProviderHTTPError):
        return "model_request_failed"
    if isinstance(exc, GatewayError):
        return "model_request_failed"
    return "model_request_failed"


def _lock_goal_and_run(conn, run_id: str) -> tuple[dict | None, dict | None]:
    info = conn.execute(
        "SELECT owner_id, goal_id FROM learning_runs WHERE run_id = %s", (run_id,)
    ).fetchone()
    if info is None:
        return None, None
    goal = conn.execute(
        "SELECT * FROM learning_goals WHERE owner_id = %s AND goal_id = %s FOR UPDATE",
        (info["owner_id"], info["goal_id"]),
    ).fetchone()
    run = conn.execute(
        "SELECT * FROM learning_runs WHERE run_id = %s FOR UPDATE", (run_id,)
    ).fetchone()
    return (dict(goal) if goal is not None else None), (dict(run) if run is not None else None)


def _lease_valid(conn, run_id: str, claim_token: str, worker_id: str) -> bool:
    return domain._lease_still_valid(conn, run_id, claim_token, worker_id)


def _base_guard(
    conn,
    goal: dict | None,
    run: dict | None,
    claim_token: str,
    worker_id: str,
    *,
    check_revision: bool = True,
) -> bool:
    if goal is None or run is None:
        return False
    if goal["mode"] != LIVE_MODE or run["owner_id"] != goal["owner_id"]:
        return False
    if run["status"] != "running" or run["lease_token"] != claim_token or run["lease_owner"] != worker_id:
        return False
    if not _lease_valid(conn, run["run_id"], claim_token, worker_id):
        return False
    if check_revision and int(goal["revision"]) != int(run["base_revision"]):
        return False
    return True


def _kind_status_ok(goal: dict, kind: str) -> bool:
    if kind == "pause":
        return goal["status"] == "paused"
    if kind == "correct":
        return goal["status"] in ("active", "paused")
    return goal["status"] == "active"


def _task_for_run(conn, run: dict) -> dict | None:
    if run["task_id"] is None or run["task_version"] is None:
        return None
    row = conn.execute(
        """
        SELECT * FROM learning_tasks
        WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s
        """,
        (run["owner_id"], run["goal_id"], run["task_id"], run["task_version"]),
    ).fetchone()
    return dict(row) if row is not None else None


def _submit_evidence_ok(conn, goal: dict, run: dict) -> tuple[bool, dict | None, dict | None]:
    attempt, task = domain._load_attempt_and_task(conn, run["owner_id"], run["attempt_id"]) if run["attempt_id"] else (None, None)
    if attempt is None or task is None:
        return False, None, None
    if attempt["goal_id"] != run["goal_id"] or attempt["withdrawn"]:
        return False, attempt, task
    if attempt["task_id"] != run["task_id"] or int(attempt["task_version"]) != int(run["task_version"] or attempt["task_version"]):
        return False, attempt, task
    if goal["current_task_id"] != run["task_id"] or goal["current_task_version"] is None or int(goal["current_task_version"]) != int(run["task_version"]):
        return False, attempt, task
    if task["kind"] != "assessment":
        return False, attempt, task
    snap = run["input_snapshot"] or {}
    expected_knowledge = snap.get("knowledge_version", task["knowledge_version"])
    if task["knowledge_version"] != expected_knowledge:
        return False, attempt, task
    return True, attempt, task


def _supersede_locked_run(conn, run_id: str, claim_token: str) -> None:
    rows = conn.execute(
        """
        UPDATE learning_runs
        SET status = 'superseded', retryable = FALSE, finished_at = clock_timestamp(),
            lease_expires_at = NULL, updated_at = clock_timestamp()
        WHERE run_id = %s AND status = 'running' AND lease_token = %s
        RETURNING run_id
        """,
        (run_id, claim_token),
    ).fetchall()
    domain._close_superseded_ask_exposures(conn, [r["run_id"] for r in rows])


def _fail_locked_run(
    conn, run_id: str, claim_token: str, error_code: str, ask_exposure_id: str | None = None
) -> bool:
    cur = conn.execute(
        """
        UPDATE learning_runs
        SET status = 'failed', retryable = TRUE, error_code = %s,
            finished_at = clock_timestamp(), lease_expires_at = NULL, updated_at = clock_timestamp()
        WHERE run_id = %s AND status = 'running' AND lease_token = %s
          AND lease_expires_at IS NOT NULL AND lease_expires_at > clock_timestamp()
        """,
        (error_code, run_id, claim_token),
    )
    if cur.rowcount != 1:
        return False
    if ask_exposure_id:
        conn.execute(
            """
            UPDATE learning_help_exposures SET delivery_status = 'unknown'
            WHERE exposure_id = %s AND delivery_status = 'requested'
            """,
            (ask_exposure_id,),
        )
    return True


def mark_live_failed(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    error_code: str,
    *,
    ask_exposure_id: str | None = None,
) -> str:
    with db.transaction(dsn) as conn:
        goal, run = _lock_goal_and_run(conn, run_id)
        if goal is None or run is None or run["status"] != "running":
            return "superseded"
        if run["lease_token"] != claim_token or run["lease_owner"] != worker_id:
            return "superseded"
        ok = _fail_locked_run(conn, run_id, claim_token, error_code, ask_exposure_id)
        return "failed" if ok else "superseded"


def prepare_model_call(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    *,
    step_name: str,
    physical_attempt_id: str,
    call_timeout: float,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env_map = _env_map(env)
    lease_secs = max(float(call_timeout) + LEASE_MARGIN_SECONDS, 30.0)
    with db.transaction(dsn) as conn:
        goal, run = _lock_goal_and_run(conn, run_id)
        if not _base_guard(conn, goal, run, claim_token, worker_id):
            return {"ok": False, "outcome": "superseded"}
        kind = run["kind"]
        if not _kind_status_ok(goal, kind):
            _supersede_locked_run(conn, run_id, claim_token)
            return {"ok": False, "outcome": "superseded"}
        if kind == "submit":
            ok_ev, _, _ = _submit_evidence_ok(conn, goal, run)
            if not ok_ev:
                _supersede_locked_run(conn, run_id, claim_token)
                return {"ok": False, "outcome": "superseded"}

        cfg = _load_live_config(conn, goal["owner_id"], goal["goal_id"])
        cfg_error = validate_live_config(cfg, env_map)
        if cfg_error is not None:
            exposure_id = (run["input_snapshot"] or {}).get("exposure_id") if kind == "ask" else None
            failed = _fail_locked_run(conn, run_id, claim_token, cfg_error, exposure_id)
            return {"ok": False, "outcome": "failed" if failed else "superseded"}

        steps = [dict(s) if isinstance(s, dict) else s for s in (run["steps"] or [])]
        step = _find_step(steps, step_name)
        if step is None:
            step = {"name": step_name, "status": "pending", "attempt_ids": []}
            steps.append(step)
        logical_id = step.get("logical_id")
        if not isinstance(logical_id, str) or not logical_id.strip():
            logical_id = f"{goal['goal_id']}:{step_name}:{new_id('ls')}"
            step["logical_id"] = logical_id
        attempt_ids = list(step.get("attempt_ids") or [])
        attempt_ids.append(physical_attempt_id)
        step["attempt_ids"] = attempt_ids

        conn.execute(
            """
            UPDATE learning_runs
            SET steps = %s, lease_expires_at = clock_timestamp() + (%s::float8 * interval '1 second'),
                updated_at = clock_timestamp()
            WHERE run_id = %s AND status = 'running' AND lease_token = %s
            """,
            (Jsonb(steps), lease_secs, run_id, claim_token),
        )
        return {
            "ok": True,
            "logical_id": logical_id,
            "attempt_id": physical_attempt_id,
            "config": cfg,
            "goal": goal,
            "run": run,
        }


def _reason_item(items: Any) -> dict:
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get("id") == "reason":
                return it
    return {}


def _direction_item(items: Any) -> dict:
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get("id") == "direction":
                return it
    return {}


def compute_live_classification(
    attempt: dict, task: dict, model_res: Any, withdrawn: bool
) -> dict[str, Any]:
    if not isinstance(model_res, dict):
        raise LiveOutputError("assess_not_object")
    result = model_res.get("result")
    if result not in ("met", "unmet", "unclear"):
        raise LiveOutputError("assess_invalid_result")
    quote = model_res.get("quote")
    if quote is not None:
        if not isinstance(quote, str) or not quote.strip() or len(quote) > 1000 or quote not in attempt["text"]:
            raise LiveOutputError("quote_not_in_answer")
    if result == "met":
        if quote is None or len(quote) > 1000:
            raise LiveOutputError("missing_quote")
        if sum(1 for ch in quote if not ch.isspace()) < 2 or not any(ch.isalnum() for ch in quote):
            raise LiveOutputError("insubstantial_quote")

    spec = task.get("private_spec") or {}
    try:
        expected = k1.expected_direction(spec["before"], spec["after"])
    except (KeyError, ValueError, TypeError):
        expected = None
    if expected is not None and spec.get("expected_direction") not in (None, expected):
        direction_ok: bool | None = None
    elif expected is None:
        direction_ok = None
    else:
        direction_ok = attempt["direction"] == expected

    help_state = attempt.get("help_state") or "none"
    declared = attempt.get("declared_help") or "none"
    guessed = declared == "guessed"
    novel = bool(attempt.get("novel")) and bool(attempt.get("is_first", True))

    if withdrawn or guessed or help_state == "unknown" or not novel:
        classification = "review"
    elif direction_ok is False or result == "unmet":
        classification = "partial"
    elif direction_ok is None or result == "unclear":
        classification = "pending"
    elif help_state != "none":
        classification = "assisted"
    else:
        classification = "independent"

    direction_item = "met" if direction_ok else ("unmet" if direction_ok is False else "unclear")
    uncertainty = None
    if classification == "pending" and result == "unclear":
        uncertainty = "reason_unclear"
    items = [
        {"id": "direction", "result": direction_item},
        {"id": "reason", "result": result, "quote": quote},
    ]
    return {
        "classification": classification,
        "items": items,
        "uncertainty": uncertainty,
        "direction_ok": direction_ok,
        "reason_result": result,
        "quote": quote,
    }


def save_live_assessment(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    computed: dict[str, Any],
) -> tuple[bool, dict | None]:
    with db.transaction(dsn) as conn:
        goal, run = _lock_goal_and_run(conn, run_id)
        if not _base_guard(conn, goal, run, claim_token, worker_id):
            return False, None
        if not _kind_status_ok(goal, run["kind"]):
            _supersede_locked_run(conn, run_id, claim_token)
            return False, None
        if run["kind"] == "submit":
            ok_ev, attempt, task = _submit_evidence_ok(conn, goal, run)
            if not ok_ev or attempt is None or task is None:
                _supersede_locked_run(conn, run_id, claim_token)
                return False, None
        else:
            return False, None

        owner_id = run["owner_id"]
        attempt_id = attempt["attempt_id"]
        existing = conn.execute(
            "SELECT * FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s",
            (owner_id, attempt_id),
        ).fetchone()
        if existing is not None:
            if existing["mode"] != LIVE_MODE or not existing["valid"]:
                return False, None
            saved = dict(existing)
            classification = saved["classification"]
        else:
            classification = computed["classification"]
            if classification not in VALID_CLASSIFICATIONS:
                classification = "pending"
            conn.execute(
                """
                INSERT INTO learning_assessments (
                    assessment_id, owner_id, goal_id, attempt_id, rubric_version, task_version,
                    mode, items, classification, valid, uncertainty, run_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)
                """,
                (
                    new_id("as"),
                    owner_id,
                    run["goal_id"],
                    attempt_id,
                    task["rubric_version"],
                    task["version"],
                    LIVE_MODE,
                    Jsonb(computed["items"]),
                    classification,
                    computed["uncertainty"],
                    run_id,
                ),
            )
            saved = dict(
                conn.execute(
                    "SELECT * FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s",
                    (owner_id, attempt_id),
                ).fetchone()
            )

        if classification not in VALID_CLASSIFICATIONS:
            classification = "pending"
        conn.execute(
            """
            INSERT INTO learning_assertions (
                assertion_id, owner_id, goal_id, attempt_id, skill, state, basis,
                rubric_version, condition_fingerprint, valid, run_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)
            ON CONFLICT (owner_id, attempt_id, skill) DO NOTHING
            """,
            (
                new_id("asrt"),
                owner_id,
                run["goal_id"],
                attempt_id,
                task["skill"],
                classification,
                Jsonb([attempt_id]),
                task["rubric_version"],
                attempt["condition_fingerprint"],
                run_id,
            ),
        )
        steps = [dict(s) if isinstance(s, dict) else s for s in (run["steps"] or [])]
        assess_step = _find_step(steps, "assess")
        if assess_step is not None:
            assess_step["status"] = "committed"
        conn.execute(
            "UPDATE learning_runs SET steps = %s, updated_at = clock_timestamp() WHERE run_id = %s",
            (Jsonb(steps), run_id),
        )
        return True, saved


def _insert_teach_task(conn, owner_id: str, goal_id: str, explanation: str) -> tuple[str, int]:
    task_id = new_id("q")
    version = 1
    fp = sha256_hex(f"live-teach:{explanation}")
    conn.execute(
        """
        INSERT INTO learning_tasks (
            task_id, version, owner_id, goal_id, skill, kind, purpose, prompt,
            controls, condition_fingerprint, knowledge_version, rubric_version,
            private_spec, source
        ) VALUES (%s, %s, %s, %s, 'K1', 'teach', 'teach', %s, %s, %s, %s, %s, %s, 'live')
        """,
        (
            task_id,
            version,
            owner_id,
            goal_id,
            explanation,
            Jsonb([]),
            fp,
            k1.KNOWLEDGE_VERSION,
            k1.RUBRIC_VERSION,
            Jsonb({"mode": LIVE_MODE, "kind": "teach"}),
        ),
    )
    return task_id, version


def commit_live_run(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    *,
    message: str | None = None,
    new_status: str | None = None,
    hold_reason: str | None = None,
    touch_task: bool = False,
    new_task_id: str | None = None,
    new_task_ver: int | None = None,
    plan_fn: Callable[[Any, dict, dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    kind = None
    try:
        with db.transaction(dsn) as conn:
            goal, run = _lock_goal_and_run(conn, run_id)
            if goal is None or run is None:
                return {"outcome": "superseded", "committed": False}
            kind = run["kind"]
            if not _base_guard(conn, goal, run, claim_token, worker_id):
                return {"outcome": "superseded", "committed": False, "status": run["status"]}
            if not _kind_status_ok(goal, kind):
                _supersede_locked_run(conn, run_id, claim_token)
                return {"outcome": "superseded", "committed": False, "status": "superseded"}
            if kind == "submit":
                ok_ev, _, _ = _submit_evidence_ok(conn, goal, run)
                if not ok_ev:
                    _supersede_locked_run(conn, run_id, claim_token)
                    return {"outcome": "superseded", "committed": False, "status": "superseded"}
                valid_as = conn.execute(
                    "SELECT 1 AS x FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s AND mode = %s AND valid = TRUE",
                    (run["owner_id"], run["attempt_id"], LIVE_MODE),
                ).fetchone()
                if valid_as is None:
                    raise _CommitAbort("failed", "assessment_missing")

            owner_id = goal["owner_id"]
            goal_id = goal["goal_id"]
            cur_tid = goal["current_task_id"]
            cur_tver = goal["current_task_version"]
            if touch_task:
                cur_tid = new_task_id
                cur_tver = new_task_ver
            cur_message = message if message is not None else goal["message"]
            cur_status = new_status if new_status is not None else goal["status"]
            cur_hold = hold_reason

            if plan_fn is not None:
                planned = plan_fn(conn, goal, run) or {}
                if planned.get("touch_task"):
                    cur_tid = planned.get("current_task_id")
                    cur_tver = planned.get("current_task_version")
                if "message" in planned:
                    cur_message = planned["message"]
                if "status" in planned:
                    cur_status = planned["status"]
                if "hold_reason" in planned:
                    cur_hold = planned["hold_reason"]

            goal_rev = int(goal["revision"])
            new_rev = goal_rev + 1
            cur_goal = conn.execute(
                """
                UPDATE learning_goals
                SET revision = %s, message = %s, current_task_id = %s, current_task_version = %s,
                    status = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s AND revision = %s
                """,
                (new_rev, cur_message or "", cur_tid, cur_tver, cur_status, goal_id, owner_id, goal_rev),
            )
            conn.execute(
                """
                UPDATE learning_live_configs
                SET hold_reason = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s
                """,
                (cur_hold, goal_id, owner_id),
            )
            steps = [
                dict(s, status="committed") if isinstance(s, dict) else {"name": str(s), "status": "committed"}
                for s in (run["steps"] or [])
            ]
            cur_run = conn.execute(
                """
                UPDATE learning_runs
                SET status = 'committed', committed_revision = %s, retryable = FALSE,
                    error_code = NULL, steps = %s, finished_at = clock_timestamp(),
                    updated_at = clock_timestamp(), lease_expires_at = NULL
                WHERE run_id = %s AND status = 'running' AND lease_token = %s
                """,
                (new_rev, Jsonb(steps), run_id, claim_token),
            )
            if cur_goal.rowcount != 1 or cur_run.rowcount != 1:
                raise _CommitAbort("superseded")
            return {
                "outcome": "committed",
                "committed": True,
                "status": "committed",
                "committed_revision": new_rev,
                "goal_revision": new_rev,
            }
    except _CommitAbort as abort:
        if abort.outcome == "failed" and abort.error_code:
            return {
                "outcome": "failed",
                "committed": False,
                "error_code": abort.error_code,
            }
        return {"outcome": abort.outcome, "committed": False}


def _current_task_and_flags(conn, owner_id: str, goal: dict) -> tuple[dict | None, bool, str]:
    task = None
    unanswered = False
    help_state = "none"
    if goal["current_task_id"] is not None and goal["current_task_version"] is not None:
        row = conn.execute(
            """
            SELECT * FROM learning_tasks
            WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s
            """,
            (owner_id, goal["goal_id"], goal["current_task_id"], goal["current_task_version"]),
        ).fetchone()
        if row is not None:
            task = dict(row)
            if task["kind"] == "assessment":
                cnt = conn.execute(
                    "SELECT COUNT(*) AS n FROM learning_attempts WHERE owner_id = %s AND task_id = %s",
                    (owner_id, task["task_id"]),
                ).fetchone()["n"]
                unanswered = int(cnt) == 0
            exposures = list(
                conn.execute(
                    """
                    SELECT kind, delivery_status FROM learning_help_exposures
                    WHERE owner_id = %s AND (task_id = %s OR condition_fingerprint = %s)
                    ORDER BY created_at, exposure_id
                    """,
                    (owner_id, task["task_id"], task["condition_fingerprint"]),
                ).fetchall()
            )
            help_state = k1.compute_help_state(exposures)
    return task, unanswered, help_state


def _reference_direction(task: dict | None) -> str | None:
    if not task:
        return None
    spec = task.get("private_spec") or {}
    return spec.get("expected_direction") if isinstance(spec.get("expected_direction"), str) else None


def _progress_state_summary(conn, owner_id: str, goal_id: str) -> str | None:
    row = conn.execute(
        """
        SELECT a.state FROM learning_assertions a
        JOIN learning_attempts at ON at.owner_id = a.owner_id AND at.attempt_id = a.attempt_id
        JOIN learning_events e ON e.owner_id = at.owner_id AND e.event_id = at.event_id
        WHERE a.owner_id = %s AND a.goal_id = %s AND a.valid = TRUE
          AND NOT EXISTS (
              SELECT 1 FROM learning_corrections c
              WHERE c.owner_id = a.owner_id AND c.attempt_id = a.attempt_id
          )
        ORDER BY e.accepted_revision DESC NULLS LAST, a.created_at DESC
        LIMIT 1
        """,
        (owner_id, goal_id),
    ).fetchone()
    return row["state"] if row is not None else None


def _safe_submit_message(classification: str) -> str:
    if classification == "independent":
        return "上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。"
    if classification == "assisted":
        return "上一题方向与理由核对通过，但有已记录的帮助，记为辅导后表现。请换这道新题独立说明。"
    if classification == "partial":
        return "上一题的方向或理由还未完整达到要求。请核对目标概率与损失的关系，再试这道新题。"
    if classification == "pending":
        return "上一题理由依据暂记待核。请通过这道新题重新说明你的理由。"
    return "上一题按规则记为待复核，不作为独立依据。请完成这道新题重新核对。"


class _LiveModelsSession:
    """Lazily constructs one Gateway + LiveModels per run and closes ledger afterwards."""

    def __init__(
        self,
        dsn: str,
        cfg: Mapping[str, Any],
        *,
        transport: Any,
        env: Mapping[str, str] | None,
        timeout: float,
        models_factory: Callable | None,
    ):
        self._dsn = dsn
        self.cfg = cfg
        self._transport = transport
        self._env = env
        self._timeout = timeout
        self._models_factory = models_factory or build_models
        self._gateway: Gateway | None = None
        self._models: Any = None

    def get(self) -> Any:
        if self._models is None:
            self._gateway = build_gateway(
                self._dsn,
                transport=self._transport,
                env=self._env,
                timeout=self._timeout,
            )
            try:
                self._models = self._models_factory(
                    self._gateway,
                    self.cfg["provider"],
                    deepseek_tier=self.cfg.get("deepseek_tier"),
                    kimi_cache_ttl=self.cfg.get("kimi_cache_ttl") or "5m",
                    timeout=self._timeout,
                )
            except Exception:
                self._gateway.close()
                self._gateway = None
                raise
        return self._models

    def close(self) -> None:
        if self._gateway is not None:
            self._gateway.close()
            self._gateway = None


def _process_live_submit(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    settings: Any,
    transport: Any,
    env: Mapping[str, str] | None,
    models_factory: Callable | None,
) -> str:
    timeout = model_timeout(env)
    with db.reader(dsn) as conn:
        run = conn.execute("SELECT * FROM learning_runs WHERE run_id = %s", (run_id,)).fetchone()
        if run is None or run["attempt_id"] is None:
            return "superseded"
        run = dict(run)
        goal = conn.execute(
            "SELECT * FROM learning_goals WHERE owner_id = %s AND goal_id = %s",
            (run["owner_id"], run["goal_id"]),
        ).fetchone()
        if goal is None or goal["mode"] != LIVE_MODE:
            return "superseded"
        attempt, task = domain._load_attempt_and_task(conn, run["owner_id"], run["attempt_id"])
        if attempt is None or task is None:
            return mark_live_failed(dsn, run_id, claim_token, worker_id, "evidence_missing")
        saved = conn.execute(
            "SELECT * FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s AND mode = %s",
            (run["owner_id"], run["attempt_id"], LIVE_MODE),
        ).fetchone()
        saved = dict(saved) if saved is not None else None

    if settings is not None and ("*" in settings.fail_before or run_id in settings.fail_before):
        return mark_live_failed(dsn, run_id, claim_token, worker_id, "simulated_transient_error")

    session = _LiveModelsSession(
        dsn,
        {"provider": None},
        transport=transport,
        env=env,
        timeout=timeout,
        models_factory=models_factory,
    )
    try:
        if saved is None or not saved["valid"]:
            prep = prepare_model_call(
                dsn,
                run_id,
                claim_token,
                worker_id,
                step_name="assess",
                physical_attempt_id=new_id("la"),
                call_timeout=timeout,
                env=env,
            )
            if not prep["ok"]:
                return prep["outcome"]
            session.cfg = prep["config"]
            spec = task["private_spec"] or {}
            try:
                models = session.get()
            except Exception as exc:
                return mark_live_failed(dsn, run_id, claim_token, worker_id, _safe_error_code(exc))
            try:
                res = models.assess(
                    user_id=run["owner_id"],
                    logical_id=prep["logical_id"],
                    attempt_id=prep["attempt_id"],
                    prompt=task["prompt"],
                    answer=attempt["text"],
                    before=spec["before"],
                    after=spec["after"],
                )
            except Exception as exc:
                return mark_live_failed(dsn, run_id, claim_token, worker_id, _safe_error_code(exc))

            try:
                computed = compute_live_classification(attempt, task, res, False)
            except Exception as exc:
                code = _safe_error_code(exc) if isinstance(exc, LiveOutputError) else "model_output_rejected"
                return mark_live_failed(dsn, run_id, claim_token, worker_id, code)

            ok_save, saved_row = save_live_assessment(dsn, run_id, claim_token, worker_id, computed)
            if not ok_save or saved_row is None:
                return "superseded"
            saved = saved_row
        else:
            cfg = None
            with db.reader(dsn) as conn:
                cfg = _load_live_config(conn, run["owner_id"], run["goal_id"])
            cfg_err = validate_live_config(cfg, _env_map(env))
            if cfg_err is not None:
                return mark_live_failed(dsn, run_id, claim_token, worker_id, cfg_err)
            session.cfg = cfg

        if settings is not None and ("*" in settings.fail_after_assess or run_id in settings.fail_after_assess):
            return mark_live_failed(dsn, run_id, claim_token, worker_id, "simulated_post_assess_error")

        classification = saved["classification"]
        r_item = _reason_item(saved["items"])
        reason_result = r_item.get("result") or ("met" if classification in ("independent", "assisted") else "unclear")
        direction_ok = _direction_item(saved["items"]).get("result") == "met"
        outcome_ctx = {
            "classification": classification,
            "direction_ok": bool(direction_ok),
            "reason_result": reason_result,
            "help_state": attempt.get("help_state") or "none",
            "novel": bool(attempt.get("novel")),
        }
        prep_t = prepare_model_call(
            dsn,
            run_id,
            claim_token,
            worker_id,
            step_name="teach",
            physical_attempt_id=new_id("la"),
            call_timeout=timeout,
            env=env,
        )
        if not prep_t["ok"]:
            return prep_t["outcome"]
        session.cfg = prep_t["config"]
        try:
            models = session.get()
        except Exception as exc:
            return mark_live_failed(dsn, run_id, claim_token, worker_id, _safe_error_code(exc))
        try:
            tutor_res = models.tutor(
                user_id=run["owner_id"],
                logical_id=prep_t["logical_id"],
                attempt_id=prep_t["attempt_id"],
                goal=prep_t["goal"]["text"],
                event_kind="submit",
                question=task["prompt"],
                outcome=outcome_ctx,
                can_teach=True,
            )
        except Exception as exc:
            return mark_live_failed(dsn, run_id, claim_token, worker_id, _safe_error_code(exc))

        action = tutor_res.get("action") if isinstance(tutor_res, dict) else None
        explanation = tutor_res.get("explanation") if isinstance(tutor_res, dict) else None
        if action not in ("assess", "teach"):
            return mark_live_failed(dsn, run_id, claim_token, worker_id, "model_output_rejected")
        if action == "teach" and (not isinstance(explanation, str) or not explanation.strip()):
            return mark_live_failed(dsn, run_id, claim_token, worker_id, "model_output_rejected")

        if action == "teach":
            res = commit_live_run(
                dsn,
                run_id,
                claim_token,
                worker_id,
                message=explanation,
                hold_reason=None,
            )
        else:
            def plan_submit(conn, g, r, _classification=classification):
                cur_task = None
                if g["current_task_id"] is not None and g["current_task_version"] is not None:
                    row = conn.execute(
                        """
                        SELECT * FROM learning_tasks
                        WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s
                        """,
                        (g["owner_id"], g["goal_id"], g["current_task_id"], g["current_task_version"]),
                    ).fetchone()
                    cur_task = dict(row) if row is not None else None
                ref_dir = _reference_direction(cur_task)
                entry = domain.pick_unseen_catalog_entry(
                    conn,
                    g["owner_id"],
                    reference_direction=ref_dir,
                    prefer_direction_change=True,
                )
                if entry is not None:
                    purpose = "followup" if _classification == "independent" else "recheck"
                    tid, tver = domain._create_task_from_entry(
                        conn, g["owner_id"], g["goal_id"], entry, purpose, source="live"
                    )
                    return {
                        "touch_task": True,
                        "current_task_id": tid,
                        "current_task_version": tver,
                        "message": _safe_submit_message(_classification),
                        "hold_reason": None,
                    }
                return {
                    "touch_task": True,
                    "current_task_id": None,
                    "current_task_version": None,
                    "message": "当前没有未见过的新变式可出，保持待复核，不重复刷旧题。",
                    "hold_reason": "no_unseen_variant",
                }

            res = commit_live_run(dsn, run_id, claim_token, worker_id, plan_fn=plan_submit)
        return res["outcome"] if res["outcome"] != "failed" else mark_live_failed(
            dsn, run_id, claim_token, worker_id, res.get("error_code") or "model_request_failed"
        )
    finally:
        session.close()


def _process_live_tutor_step(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    settings: Any,
    transport: Any,
    env: Mapping[str, str] | None,
    models_factory: Callable | None,
) -> str:
    timeout = model_timeout(env)
    run_kind = None
    with db.reader(dsn) as conn:
        run_row = conn.execute("SELECT * FROM learning_runs WHERE run_id = %s", (run_id,)).fetchone()
        if run_row is None:
            return "skipped"
        run = dict(run_row)
        run_kind = run["kind"]
        goal = dict(conn.execute("SELECT * FROM learning_goals WHERE goal_id = %s", (run["goal_id"],)).fetchone())
        ask_intent = (run["input_snapshot"] or {}).get("ask_intent") if run_kind == "ask" else None
        if run_kind == "ask" and ask_intent in ("advance", "recheck"):
            if settings is not None and ("*" in settings.fail_before or run_id in settings.fail_before):
                return mark_live_failed(dsn, run_id, claim_token, worker_id, "simulated_transient_error")
            target_purpose = "recheck" if ask_intent == "recheck" else "followup"

            def plan_explicit_task(conn, g, r):
                cur_task, _, _ = _current_task_and_flags(conn, g["owner_id"], g)
                ref_dir = _reference_direction(cur_task)
                entry = domain.pick_unseen_catalog_entry(
                    conn,
                    g["owner_id"],
                    reference_direction=ref_dir,
                    prefer_direction_change=True,
                )
                if entry is not None:
                    tid, tver = domain._create_task_from_entry(
                        conn, g["owner_id"], g["goal_id"], entry, target_purpose, source="live"
                    )
                    msg = (
                        "已为你换了一道复核题，输入与帮助记录独立；请判断方向并说明理由。"
                        if target_purpose == "recheck"
                        else "已为你换了一道新的练习（巩固练习），输入与帮助记录独立；请判断方向并说明理由。"
                    )
                    return {
                        "touch_task": True,
                        "current_task_id": tid,
                        "current_task_version": tver,
                        "message": msg,
                        "hold_reason": None,
                        "status": "active",
                    }
                return {
                    "touch_task": True,
                    "current_task_id": None,
                    "current_task_version": None,
                    "message": "当前没有未见过的新变式可出，保持待复核。",
                    "hold_reason": "no_unseen_variant",
                    "status": "active",
                }

            res = commit_live_run(dsn, run_id, claim_token, worker_id, plan_fn=plan_explicit_task)
            return res["outcome"] if res["outcome"] != "failed" else mark_live_failed(
                dsn, run_id, claim_token, worker_id, res.get("error_code") or "model_request_failed"
            )
        task, unanswered, help_state = _current_task_and_flags(conn, run["owner_id"], goal)
        progress_state = _progress_state_summary(conn, run["owner_id"], run["goal_id"])

    if settings is not None and ("*" in settings.fail_before or run_id in settings.fail_before):
        return mark_live_failed(dsn, run_id, claim_token, worker_id, "simulated_transient_error")

    can_teach = True if run_kind in ("goal_create", "ask") else not unanswered
    question = (run["input_snapshot"] or {}).get("text") if run_kind == "ask" else None
    outcome_ctx = None
    if run_kind != "goal_create":
        outcome_ctx = {
            "progress_state": progress_state,
            "help_state": help_state if task is not None else None,
            "has_unanswered_assessment": bool(unanswered),
        }

    prep = prepare_model_call(
        dsn,
        run_id,
        claim_token,
        worker_id,
        step_name="tutor",
        physical_attempt_id=new_id("la"),
        call_timeout=timeout,
        env=env,
    )
    if not prep["ok"]:
        return prep["outcome"]

    exposure_id = (run["input_snapshot"] or {}).get("exposure_id") if run_kind == "ask" else None
    session = _LiveModelsSession(
        dsn,
        prep["config"],
        transport=transport,
        env=env,
        timeout=timeout,
        models_factory=models_factory,
    )
    try:
        try:
            models = session.get()
        except Exception as exc:
            return mark_live_failed(
                dsn, run_id, claim_token, worker_id, _safe_error_code(exc), ask_exposure_id=exposure_id
            )
        try:
            tutor_res = models.tutor(
                user_id=run["owner_id"],
                logical_id=prep["logical_id"],
                attempt_id=prep["attempt_id"],
                goal=prep["goal"]["text"],
                event_kind=run_kind,
                question=question,
                outcome=outcome_ctx,
                can_teach=can_teach,
            )
        except Exception as exc:
            return mark_live_failed(
                dsn, run_id, claim_token, worker_id, _safe_error_code(exc), ask_exposure_id=exposure_id
            )
    finally:
        session.close()

    action = tutor_res.get("action") if isinstance(tutor_res, dict) else None
    explanation = tutor_res.get("explanation") if isinstance(tutor_res, dict) else None
    if action not in ("assess", "teach"):
        return mark_live_failed(
            dsn, run_id, claim_token, worker_id, "model_output_rejected", ask_exposure_id=exposure_id
        )
    if action == "teach" and (not isinstance(explanation, str) or not explanation.strip()):
        return mark_live_failed(
            dsn, run_id, claim_token, worker_id, "model_output_rejected", ask_exposure_id=exposure_id
        )

    def plan_tutor(conn, g, r):
        cur_task, unanswered_now, _ = _current_task_and_flags(conn, g["owner_id"], g)
        if action == "teach":
            if unanswered_now and run_kind not in ("ask", "help"):
                raise _CommitAbort("failed", "tutor_action_not_allowed")
            if exposure_id:
                conn.execute(
                    """
                    UPDATE learning_help_exposures
                    SET delivery_status = 'delivered', content_text = %s, delivered_at = clock_timestamp()
                    WHERE exposure_id = %s AND owner_id = %s
                    """,
                    (explanation, exposure_id, g["owner_id"]),
                )
            if cur_task is not None:
                return {
                    "touch_task": False,
                    "message": explanation,
                    "hold_reason": None,
                    "status": "active",
                }
            tid, tver = _insert_teach_task(conn, g["owner_id"], g["goal_id"], explanation)
            return {
                "touch_task": True,
                "current_task_id": tid,
                "current_task_version": tver,
                "message": explanation,
                "hold_reason": None,
                "status": "active",
            }

        if exposure_id:
            conn.execute(
                """
                UPDATE learning_help_exposures
                SET delivery_status = 'failed', content_text = NULL
                WHERE exposure_id = %s AND owner_id = %s AND delivery_status IN ('requested', 'unknown')
                """,
                (exposure_id, g["owner_id"]),
            )
        pstate = _progress_state_summary(conn, g["owner_id"], g["goal_id"])
        ref_dir = _reference_direction(cur_task)
        entry = domain.pick_unseen_catalog_entry(
            conn,
            g["owner_id"],
            reference_direction=ref_dir,
            prefer_direction_change=True,
        )
        if entry is not None:
            if run_kind == "goal_create":
                purpose = "initial"
            elif pstate in ("review", "pending") or (cur_task and cur_task["purpose"] == "recheck"):
                purpose = "recheck"
            else:
                purpose = "followup"
            tid, tver = domain._create_task_from_entry(
                conn, g["owner_id"], g["goal_id"], entry, purpose, source="live"
            )
            return {
                "touch_task": True,
                "current_task_id": tid,
                "current_task_version": tver,
                "message": "请完成这道 K1 公开题，判断损失方向并说明理由。",
                "hold_reason": None,
                "status": "active",
            }
        return {
            "touch_task": True,
            "current_task_id": None,
            "current_task_version": None,
            "message": "当前没有未见过的新变式可出，保持待复核。",
            "hold_reason": "no_unseen_variant",
            "status": "active",
        }

    res = commit_live_run(dsn, run_id, claim_token, worker_id, plan_fn=plan_tutor)
    if res["outcome"] == "failed":
        return mark_live_failed(
            dsn,
            run_id,
            claim_token,
            worker_id,
            res.get("error_code") or "model_request_failed",
            ask_exposure_id=exposure_id if (res.get("error_code") != "tutor_action_not_allowed") else None,
        )
    return res["outcome"]


def _process_live_simple_commit(dsn: str, run_id: str, claim_token: str, worker_id: str) -> str:
    with db.reader(dsn) as conn:
        run = conn.execute("SELECT * FROM learning_runs WHERE run_id = %s", (run_id,)).fetchone()
        if run is None:
            return "skipped"
        run = dict(run)
        kind = run["kind"]
        if kind == "help":
            exp_id = (run["input_snapshot"] or {}).get("exposure_id")
            exp = None
            if exp_id:
                exp = conn.execute(
                    "SELECT content_text FROM learning_help_exposures WHERE exposure_id = %s AND owner_id = %s",
                    (exp_id, run["owner_id"]),
                ).fetchone()
            message = (exp["content_text"] if exp and exp["content_text"] else "已记录本题帮助。")
            res = commit_live_run(dsn, run_id, claim_token, worker_id, message=message, hold_reason=None)
        elif kind == "pause":
            res = commit_live_run(
                dsn,
                run_id,
                claim_token,
                worker_id,
                message="已暂停。当前任务、草稿与停点已保存。",
                new_status="paused",
            )
        elif kind == "resume":
            res = commit_live_run(
                dsn,
                run_id,
                claim_token,
                worker_id,
                message="已恢复学习，当前任务、草稿与停点已保留。",
                new_status="active",
                hold_reason=None,
            )
        elif kind == "correct":
            goal = conn.execute(
                "SELECT current_task_id, status, message FROM learning_goals WHERE goal_id = %s",
                (run["goal_id"],),
            ).fetchone()
            has_task = bool(goal and goal["current_task_id"])
            msg = "更正已生效：原答保留，相关推断已撤回。"
            msg += "请完成当前复核题。" if has_task else "当前暂无未见过的新变式，保持待复核。"
            res = commit_live_run(dsn, run_id, claim_token, worker_id, message=msg)
        else:
            return mark_live_failed(dsn, run_id, claim_token, worker_id, "unsupported_run_kind")
    return res["outcome"]


def process_live_claimed_run(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    settings: Any = None,
    *,
    transport: Any = None,
    env: Mapping[str, str] | None = None,
    models_factory: Callable | None = None,
) -> str:
    with db.reader(dsn) as conn:
        ctx = domain.load_compute_context(conn, run_id)
    if ctx is None or ctx["run"]["status"] != "running":
        return "skipped"
    if not ctx.get("goal") or ctx["goal"].get("mode") != LIVE_MODE:
        return "skipped"

    if settings is not None:
        if "*" in settings.crash_after_claim or run_id in settings.crash_after_claim:
            os._exit(1)
        if getattr(settings, "compute_delay", 0) and settings.compute_delay > 0:
            import time

            time.sleep(settings.compute_delay)

    kind = ctx["run"]["kind"]
    if kind == "submit":
        return _process_live_submit(
            dsn, run_id, claim_token, worker_id, settings, transport, env, models_factory
        )
    if kind in ("goal_create", "ask", "change_goal"):
        return _process_live_tutor_step(
            dsn, run_id, claim_token, worker_id, settings, transport, env, models_factory
        )
    return _process_live_simple_commit(dsn, run_id, claim_token, worker_id)
