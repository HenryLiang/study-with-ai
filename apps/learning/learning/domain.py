"""Shared domain state machine for the HTTP API and the background worker.

Lock order everywhere is users -> goals -> runs -> derived fact tables.
Transactions never span model/compute work; worker compute happens outside DB locks.
"""

import os
import secrets
from typing import Any

from psycopg.types.json import Jsonb

from . import k1
from .errors import DomainError
from .hashing import generate_token, hash_token, new_id, request_fingerprint
from .schemas import DraftIn, EventIn, GoalCreateIn

TERMINAL_RUN_STATUSES = ("committed", "failed", "cancelled", "superseded")
ACTIVE_RUN_STATUSES = ("received", "running")
LIVE_MODE = "live"
LIVE_CLASSIFICATIONS = ("independent", "assisted", "partial", "review", "pending")


def _startup_goal_mode() -> str:
    raw = os.environ.get("LEARNING_MODE")
    if raw is None:
        return k1.REPLAY_MODE
    mode = raw.strip()
    if mode not in (k1.REPLAY_MODE, LIVE_MODE):
        raise DomainError(503, "service_unavailable")
    return mode


def _new_logical_id(goal_id: str, step_kind: str) -> str:
    return f"{goal_id}:{step_kind}:{secrets.token_hex(8)}"


def create_user(conn, user_id: str | None = None) -> tuple[str, str]:
    uid = user_id or new_id("u")
    token = generate_token()
    with conn.transaction():
        conn.execute(
            "INSERT INTO learning_users (user_id, token_hash) VALUES (%s, %s)",
            (uid, hash_token(token)),
        )
    return uid, token


def authenticate_token(conn, token: str) -> str:
    if not token or len(token) > 512 or any(c.isspace() for c in token):
        raise DomainError(401, "unauthenticated")
    row = conn.execute(
        "SELECT user_id FROM learning_users WHERE token_hash = %s",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        raise DomainError(401, "unauthenticated")
    return row["user_id"]


def get_owned_goal(conn, owner_id: str, goal_id: str, lock: bool = False) -> dict:
    sql = "SELECT * FROM learning_goals WHERE owner_id = %s AND goal_id = %s"
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(sql, (owner_id, goal_id)).fetchone()
    if row is None:
        raise DomainError(404, "not_found")
    return row


def _lock_user(conn, owner_id: str) -> None:
    row = conn.execute(
        "SELECT user_id FROM learning_users WHERE user_id = %s FOR UPDATE", (owner_id,)
    ).fetchone()
    if row is None:
        raise DomainError(401, "unauthenticated")


def _dedup_lookup(conn, owner_id: str, event_id: str, req_hash: str, goal_id: str | None) -> dict | None:
    row = conn.execute(
        "SELECT goal_id, request_hash, response_body FROM learning_events WHERE owner_id = %s AND event_id = %s",
        (owner_id, event_id),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != req_hash:
        extra: dict[str, Any] = {}
        gid = goal_id or row["goal_id"]
        if gid:
            g = conn.execute(
                "SELECT revision FROM learning_goals WHERE owner_id = %s AND goal_id = %s",
                (owner_id, gid),
            ).fetchone()
            if g is not None:
                extra["revision"] = int(g["revision"])
        raise DomainError(409, "event_id_conflict", extra)
    return dict(row["response_body"])


def _insert_event(
    conn,
    owner_id: str,
    goal_id: str,
    event_id: str,
    route: str,
    event_type: str,
    req_hash: str,
    payload: dict,
    expected_revision: int | None,
    accepted_revision: int,
    run_id: str | None,
    response_status: int,
    response_body: dict,
) -> None:
    conn.execute(
        """
        INSERT INTO learning_events (
            owner_id, event_id, goal_id, route, event_type, request_hash, payload,
            expected_revision, accepted_revision, run_id, response_status, response_body
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            owner_id,
            event_id,
            goal_id,
            route,
            event_type,
            req_hash,
            Jsonb(payload),
            expected_revision,
            accepted_revision,
            run_id,
            response_status,
            Jsonb(response_body),
        ),
    )


def _insert_run(
    conn,
    owner_id: str,
    goal_id: str,
    event_id: str,
    kind: str,
    base_revision: int,
    task_id: str | None = None,
    task_version: int | None = None,
    attempt_id: str | None = None,
    retry_of_run_id: str | None = None,
    input_snapshot: dict | None = None,
    steps: list | None = None,
) -> str:
    run_id = new_id("r")
    conn.execute(
        """
        INSERT INTO learning_runs (
            run_id, owner_id, goal_id, event_id, kind, status, base_revision,
            task_id, task_version, attempt_id, retry_of_run_id, input_snapshot, steps
        ) VALUES (%s, %s, %s, %s, %s, 'received', %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            run_id,
            owner_id,
            goal_id,
            event_id,
            kind,
            base_revision,
            task_id,
            task_version,
            attempt_id,
            retry_of_run_id,
            Jsonb(input_snapshot or {}),
            Jsonb(steps or []),
        ),
    )
    return run_id


def _close_superseded_ask_exposures(conn, run_ids: list[str]) -> None:
    if not run_ids:
        return
    conn.execute(
        """
        UPDATE learning_help_exposures AS h
        SET delivery_status = 'failed'
        FROM learning_runs AS r
        WHERE r.run_id = ANY(%s)
          AND r.kind = 'ask'
          AND r.status = 'superseded'
          AND h.owner_id = r.owner_id
          AND h.goal_id = r.goal_id
          AND h.exposure_id = r.input_snapshot->>'exposure_id'
          AND h.delivery_status = 'requested'
        """,
        (run_ids,),
    )


def _supersede_active_runs(conn, owner_id: str, goal_id: str) -> None:
    rows = conn.execute(
        """
        UPDATE learning_runs
        SET status = 'superseded', retryable = FALSE,
            finished_at = clock_timestamp(), updated_at = clock_timestamp(),
            lease_expires_at = NULL
        WHERE owner_id = %s AND goal_id = %s AND status IN ('received', 'running')
        RETURNING run_id
        """,
        (owner_id, goal_id),
    ).fetchall()
    _close_superseded_ask_exposures(conn, [r["run_id"] for r in rows])


def _task_rows(conn, owner_id: str, goal_id: str, task_id: str) -> list[dict]:
    return list(
        conn.execute(
            """
            SELECT * FROM learning_tasks
            WHERE owner_id = %s AND goal_id = %s AND task_id = %s
            ORDER BY version DESC
            """,
            (owner_id, goal_id, task_id),
        ).fetchall()
    )


def _check_context_task(
    conn,
    owner_id: str,
    goal: dict,
    task_id: str | None,
    task_version: int | None,
) -> dict | None:
    if task_id is None:
        return None
    rows = _task_rows(conn, owner_id, goal["goal_id"], task_id)
    if not rows:
        raise DomainError(404, "not_found")
    rev = int(goal["revision"])
    latest = rows[0]
    if task_version is not None:
        match = next((r for r in rows if int(r["version"]) == int(task_version)), None)
        if match is None:
            raise DomainError(
                409,
                "task_version_conflict",
                {
                    "task_version": int(latest["version"]),
                    "current_task_version": int(latest["version"]),
                    "revision": rev,
                },
            )
        return match
    return latest


def _check_activity_task(conn, owner_id: str, goal: dict, task_id: str, task_version: int) -> dict:
    rev = int(goal["revision"])
    if goal["status"] != "active":
        raise DomainError(409, "goal_not_active", {"status": goal["status"], "revision": rev})
    rows = _task_rows(conn, owner_id, goal["goal_id"], task_id)
    if not rows:
        raise DomainError(404, "not_found")
    current_id = goal["current_task_id"]
    current_ver = int(goal["current_task_version"]) if goal["current_task_version"] is not None else None
    if current_id != task_id:
        raise DomainError(
            409,
            "task_not_current",
            {
                "task_id": current_id,
                "task_version": current_ver,
                "current_task_id": current_id,
                "current_task_version": current_ver,
                "revision": rev,
            },
        )
    if current_ver != task_version:
        raise DomainError(
            409,
            "task_version_conflict",
            {
                "task_id": current_id,
                "task_version": current_ver,
                "current_task_id": current_id,
                "current_task_version": current_ver,
                "revision": rev,
            },
        )
    match = next((r for r in rows if int(r["version"]) == int(task_version)), None)
    if match is None:
        raise DomainError(409, "task_version_conflict", {"revision": rev, "task_version": current_ver})
    return match


def _draft_snapshot(conn, owner_id: str, goal_id: str, task_id: str | None) -> tuple[int, str]:
    if task_id is None:
        return 0, ""
    row = conn.execute(
        "SELECT draft_revision, text FROM learning_drafts WHERE owner_id = %s AND goal_id = %s AND task_id = %s",
        (owner_id, goal_id, task_id),
    ).fetchone()
    if row is None:
        return 0, ""
    return int(row["draft_revision"]), row["text"]


def _insert_checkpoint(
    conn,
    owner_id: str,
    goal: dict,
    event_id: str,
    ref: str | None,
    context: dict,
) -> str:
    draft_rev, draft_text = _draft_snapshot(conn, owner_id, goal["goal_id"], goal["current_task_id"])
    checkpoint_id = new_id("cp")
    conn.execute(
        """
        INSERT INTO learning_checkpoints (
            checkpoint_id, owner_id, goal_id, ref, task_id, task_version,
            draft_revision, draft_text, return_task_id, context, event_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            checkpoint_id,
            owner_id,
            goal["goal_id"],
            ref,
            goal["current_task_id"],
            goal["current_task_version"],
            draft_rev,
            draft_text,
            goal["current_task_id"],
            Jsonb(context),
            event_id,
        ),
    )
    return checkpoint_id


def _create_task_from_entry(
    conn, owner_id: str, goal_id: str, entry: dict, purpose: str, source: str = "replay"
) -> tuple[str, int]:
    task_id = new_id("q")
    version = 1
    private_spec = dict(entry["private_spec"])
    private_spec["mode"] = source
    conn.execute(
        """
        INSERT INTO learning_tasks (
            task_id, version, owner_id, goal_id, skill, kind, purpose, prompt,
            controls, condition_fingerprint, knowledge_version, rubric_version,
            private_spec, source
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            task_id,
            version,
            owner_id,
            goal_id,
            entry["skill"],
            entry["kind"],
            purpose,
            entry["prompt"],
            Jsonb(list(entry["controls"])),
            entry["condition_fingerprint"],
            entry["knowledge_version"],
            entry["rubric_version"],
            Jsonb(private_spec),
            source,
        ),
    )
    return task_id, version


def pick_unseen_catalog_entry(
    conn,
    owner_id: str,
    *,
    reference_direction: str | None = None,
    exclude_fingerprints: set[str] | None = None,
    prefer_direction_change: bool = True,
) -> dict | None:
    seen = {
        r["condition_fingerprint"]
        for r in conn.execute(
            "SELECT DISTINCT condition_fingerprint FROM learning_tasks WHERE owner_id = %s",
            (owner_id,),
        ).fetchall()
    }
    seen.update(
        r["condition_fingerprint"]
        for r in conn.execute(
            "SELECT DISTINCT condition_fingerprint FROM learning_attempts WHERE owner_id = %s",
            (owner_id,),
        ).fetchall()
    )
    if exclude_fingerprints:
        seen.update(exclude_fingerprints)
    candidates = [e for e in k1.CATALOG if e["condition_fingerprint"] not in seen]
    if prefer_direction_change and reference_direction in ("up", "down"):
        diff = [
            e
            for e in candidates
            if (e["private_spec"] or {}).get("expected_direction") != reference_direction
        ]
        if diff:
            candidates = diff
    return dict(candidates[0]) if candidates else None


def _pick_next_entry(conn, owner_id: str, goal_id: str, avoid_fingerprint: str | None = None) -> dict:
    used = {
        r["condition_fingerprint"]
        for r in conn.execute(
            "SELECT DISTINCT condition_fingerprint FROM learning_tasks WHERE owner_id = %s AND goal_id = %s",
            (owner_id, goal_id),
        ).fetchall()
    }
    return k1.pick_catalog_entry(exclude_fingerprints=used, avoid_fingerprint=avoid_fingerprint)


def _current_task_purpose(conn, owner_id: str, goal: dict) -> str | None:
    if goal["current_task_id"] is None or goal["current_task_version"] is None:
        return None
    row = conn.execute(
        "SELECT purpose FROM learning_tasks WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s",
        (owner_id, goal["goal_id"], goal["current_task_id"], goal["current_task_version"]),
    ).fetchone()
    return row["purpose"] if row else None


def create_goal(conn, owner_id: str, body: GoalCreateIn) -> dict:
    locale = body.locale or "zh-CN"
    req_hash = request_fingerprint(
        {"route": "goals.create", "event_id": body.event_id, "text": body.text, "locale": locale}
    )
    with conn.transaction():
        _lock_user(conn, owner_id)
        existing = _dedup_lookup(conn, owner_id, body.event_id, req_hash, None)
        if existing is not None:
            return existing
        goal_id = new_id("g")
        goal_mode = _startup_goal_mode()
        is_live = goal_mode == LIVE_MODE
        message = "已接收目标，正在准备学习活动。" if is_live else "已接收目标，正在准备首题（P1 固定回放）。"
        conn.execute(
            """
            INSERT INTO learning_goals (
                goal_id, owner_id, original_text, text, locale, status, revision, message, mode
            ) VALUES (%s, %s, %s, %s, %s, 'active', 1, %s, %s)
            """,
            (goal_id, owner_id, body.text, body.text, locale, message, goal_mode),
        )
        if is_live:
            from . import live_runtime

            cfg = live_runtime.startup_config()
            provider = cfg["provider"]
            deepseek_tier = cfg["deepseek_tier"]
            kimi_cache_ttl = cfg["kimi_cache_ttl"] or "5m"
            if (
                provider not in ("deepseek", "kimi")
                or kimi_cache_ttl not in ("5m", "1h")
                or (provider == "deepseek" and deepseek_tier not in ("peak", "offpeak"))
            ):
                raise DomainError(503, "service_unavailable")
            if provider == "kimi":
                from llm_gateway.model_policy import (
                    KIMI_FLASH_UNAVAILABLE_CODE,
                    kimi_flash_unavailable_reason,
                )

                if kimi_flash_unavailable_reason(os.environ, require_api_key=False) is not None:
                    raise DomainError(503, KIMI_FLASH_UNAVAILABLE_CODE)
            conn.execute(
                """
                INSERT INTO learning_live_configs (
                    goal_id, owner_id, provider, deepseek_tier, kimi_cache_ttl
                ) VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    goal_id,
                    owner_id,
                    provider,
                    deepseek_tier,
                    kimi_cache_ttl,
                ),
            )
            steps = [
                {
                    "name": "tutor",
                    "status": "pending",
                    "logical_id": _new_logical_id(goal_id, "tutor"),
                    "attempt_ids": [],
                }
            ]
        else:
            steps = [{"name": "prepare", "status": "pending"}]
        run_id = _insert_run(
            conn,
            owner_id,
            goal_id,
            body.event_id,
            "goal_create",
            base_revision=1,
            input_snapshot={"locale": locale},
            steps=steps,
        )
        response = {"goal_id": goal_id, "run_id": run_id, "revision": 1}
        _insert_event(
            conn,
            owner_id,
            goal_id,
            body.event_id,
            "goals.create",
            "goal_create",
            req_hash,
            {"event_id": body.event_id, "text": body.text, "locale": locale},
            None,
            1,
            run_id,
            202,
            response,
        )
        return response


def accept_event(conn, owner_id: str, goal_id: str, body: EventIn) -> dict:
    normalized = body.normalized_payload()
    req_hash = request_fingerprint(
        {
            "route": "goals.events",
            "goal_id": goal_id,
            "event_id": body.event_id,
            "type": body.type,
            "expected_learning_revision": body.expected_learning_revision,
            "task_id": body.task_id,
            "task_version": body.task_version,
            "payload": normalized,
        }
    )
    with conn.transaction():
        _lock_user(conn, owner_id)
        goal = get_owned_goal(conn, owner_id, goal_id, lock=True)
        existing = _dedup_lookup(conn, owner_id, body.event_id, req_hash, goal_id)
        if existing is not None:
            return existing
        rev = int(goal["revision"])
        if body.expected_learning_revision != rev:
            raise DomainError(409, "revision_conflict", {"revision": rev, "current_revision": rev})

        is_live = goal["mode"] == LIVE_MODE
        hold_reason = None
        event_type = body.type
        run_kind = event_type
        run_kwargs: dict[str, Any] = {}
        message = goal["message"]
        status = goal["status"]
        current_task_id = goal["current_task_id"]
        current_task_version = goal["current_task_version"]
        return_stack = list(goal["return_stack"] or [])
        resume_task_id = goal["resume_task_id"]
        last_checkpoint_id = goal["last_checkpoint_id"]
        touch_task_fields = False

        if event_type == "submit":
            task = _check_activity_task(conn, owner_id, goal, body.task_id, body.task_version)
            if is_live and task["kind"] != "assessment":
                raise DomainError(409, "task_not_assessable", {"revision": rev})
            _supersede_active_runs(conn, owner_id, goal_id)
            exposures = list(
                conn.execute(
                    """
                    SELECT exposure_id, kind, delivery_status FROM learning_help_exposures
                    WHERE owner_id = %s AND (task_id = %s OR condition_fingerprint = %s)
                    ORDER BY created_at, exposure_id
                    """,
                    (owner_id, task["task_id"], task["condition_fingerprint"]),
                ).fetchall()
            )
            declared_help = normalized.get("declared_help") or "none"
            help_state = k1.compute_help_state(exposures, declared_help)
            active_exposure_ids = [
                e["exposure_id"]
                for e in exposures
                if e["delivery_status"] in ("delivered", "unknown", "requested")
            ]
            max_seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM learning_attempts WHERE owner_id = %s AND task_id = %s",
                (owner_id, task["task_id"]),
            ).fetchone()
            seq = int(max_seq_row["max_seq"]) + 1
            prior_cond = conn.execute(
                "SELECT 1 AS x FROM learning_attempts WHERE owner_id = %s AND condition_fingerprint = %s LIMIT 1",
                (owner_id, task["condition_fingerprint"]),
            ).fetchone()
            is_first = seq == 1
            novel = is_first and prior_cond is None
            attempt_id = new_id("a")
            conn.execute(
                """
                INSERT INTO learning_attempts (
                    attempt_id, owner_id, goal_id, task_id, task_version, event_id,
                    seq, is_first, direction, text, declared_help, help_state,
                    help_exposure_ids, condition_fingerprint, novel, rubric_version, knowledge_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    attempt_id,
                    owner_id,
                    goal_id,
                    task["task_id"],
                    task["version"],
                    body.event_id,
                    seq,
                    is_first,
                    normalized["direction"],
                    normalized["text"],
                    declared_help,
                    help_state,
                    Jsonb(active_exposure_ids),
                    task["condition_fingerprint"],
                    novel,
                    task["rubric_version"],
                    task["knowledge_version"],
                ),
            )
            message = "回答已保存，正在核对。"
            run_kwargs = dict(
                task_id=task["task_id"],
                task_version=task["version"],
                attempt_id=attempt_id,
                input_snapshot={
                    "attempt_id": attempt_id,
                    "task_id": task["task_id"],
                    "task_version": task["version"],
                    "condition_fingerprint": task["condition_fingerprint"],
                    "knowledge_version": task["knowledge_version"],
                },
                steps=(
                    [
                        {
                            "name": "assess",
                            "status": "pending",
                            "logical_id": f"{goal_id}:assess:{attempt_id}",
                            "attempt_ids": [],
                        },
                        {
                            "name": "teach",
                            "status": "pending",
                            "logical_id": f"{goal_id}:teach:{attempt_id}",
                            "attempt_ids": [],
                        },
                    ]
                    if is_live
                    else [
                        {"name": "assess", "status": "pending"},
                        {"name": "teach", "status": "pending"},
                    ]
                ),
            )

        elif event_type == "help":
            task = _check_activity_task(conn, owner_id, goal, body.task_id, body.task_version)
            kind = normalized["kind"]
            content = k1.help_content(kind)
            exposure_id = new_id("h")
            conn.execute(
                """
                INSERT INTO learning_help_exposures (
                    exposure_id, owner_id, goal_id, task_id, task_version,
                    condition_fingerprint, event_id, kind, origin, delivery_status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'help', 'requested')
                """,
                (
                    exposure_id,
                    owner_id,
                    goal_id,
                    task["task_id"],
                    task["version"],
                    task["condition_fingerprint"],
                    body.event_id,
                    kind,
                ),
            )
            conn.execute(
                """
                UPDATE learning_help_exposures
                SET delivery_status = 'delivered', content_text = %s, delivered_at = clock_timestamp()
                WHERE exposure_id = %s
                """,
                (content, exposure_id),
            )
            message = content
            run_kwargs = dict(
                task_id=task["task_id"],
                task_version=task["version"],
                input_snapshot={
                    "exposure_id": exposure_id,
                    "task_id": task["task_id"],
                    "task_version": task["version"],
                    "kind": kind,
                },
                steps=[{"name": "deliver_help", "status": "pending"}],
            )

        elif event_type == "correct":
            attempt_ref = normalized["attempt_id"]
            reason = normalized["reason"]
            attempt = conn.execute(
                "SELECT * FROM learning_attempts WHERE owner_id = %s AND attempt_id = %s",
                (owner_id, attempt_ref),
            ).fetchone()
            if attempt is None or attempt["goal_id"] != goal_id:
                raise DomainError(404, "not_found")
            if body.task_id is not None:
                _check_context_task(conn, owner_id, goal, body.task_id, body.task_version)
            conn.execute(
                """
                INSERT INTO learning_corrections (
                    correction_id, owner_id, goal_id, attempt_id, event_id, reason
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (new_id("c"), owner_id, goal_id, attempt_ref, body.event_id, reason),
            )
            conn.execute(
                """
                UPDATE learning_assertions
                SET valid = FALSE, withdrawn_at = clock_timestamp()
                WHERE owner_id = %s AND attempt_id = %s AND valid = TRUE
                """,
                (owner_id, attempt_ref),
            )
            conn.execute(
                """
                UPDATE learning_assessments
                SET valid = FALSE
                WHERE owner_id = %s AND attempt_id = %s
                """,
                (owner_id, attempt_ref),
            )
            last_checkpoint_id = _insert_checkpoint(
                conn,
                owner_id,
                goal,
                body.event_id,
                None,
                {"reason": "correct", "corrected_attempt_id": attempt_ref, "tool_refs": []},
            )
            purpose = _current_task_purpose(conn, owner_id, goal)
            if is_live:
                if goal["current_task_id"] is not None:
                    if not return_stack or return_stack[-1].get("task_id") != goal["current_task_id"]:
                        return_stack.append(
                            {
                                "task_id": goal["current_task_id"],
                                "task_version": goal["current_task_version"],
                                "checkpoint_id": last_checkpoint_id,
                            }
                        )
                    if return_stack:
                        resume_task_id = return_stack[0]["task_id"]
                ref_task = conn.execute(
                    "SELECT private_spec FROM learning_tasks WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s",
                    (owner_id, goal_id, attempt["task_id"], attempt["task_version"]),
                ).fetchone()
                ref_dir = ((ref_task["private_spec"] or {}).get("expected_direction")) if ref_task else None
                entry = pick_unseen_catalog_entry(
                    conn,
                    owner_id,
                    reference_direction=ref_dir,
                    exclude_fingerprints={attempt["condition_fingerprint"]},
                )
                if entry is not None:
                    new_tid, new_ver = _create_task_from_entry(
                        conn, owner_id, goal_id, entry, "recheck", source="live"
                    )
                    current_task_id = new_tid
                    current_task_version = new_ver
                    touch_task_fields = True
                else:
                    cur_open = None
                    if goal["current_task_id"] is not None and goal["current_task_version"] is not None:
                        row = conn.execute(
                            """
                            SELECT t.* FROM learning_tasks t
                            WHERE t.owner_id = %s AND t.goal_id = %s AND t.task_id = %s AND t.version = %s
                              AND t.kind = 'assessment'
                              AND NOT EXISTS (
                                  SELECT 1 FROM learning_attempts a
                                  WHERE a.owner_id = t.owner_id AND a.task_id = t.task_id
                              )
                            """,
                            (owner_id, goal_id, goal["current_task_id"], goal["current_task_version"]),
                        ).fetchone()
                        cur_open = dict(row) if row is not None else None
                    if cur_open is not None and cur_open["condition_fingerprint"] != attempt["condition_fingerprint"]:
                        current_task_id = cur_open["task_id"]
                        current_task_version = cur_open["version"]
                        touch_task_fields = True
                        hold_reason = None
                    else:
                        current_task_id = None
                        current_task_version = None
                        touch_task_fields = True
                        hold_reason = "no_unseen_variant"
            elif goal["current_task_id"] is None or purpose != "recheck":
                if goal["current_task_id"] is not None:
                    if not return_stack or return_stack[-1].get("task_id") != goal["current_task_id"]:
                        return_stack.append(
                            {
                                "task_id": goal["current_task_id"],
                                "task_version": goal["current_task_version"],
                                "checkpoint_id": last_checkpoint_id,
                            }
                        )
                    if return_stack:
                        resume_task_id = return_stack[0]["task_id"]
                entry = _pick_next_entry(conn, owner_id, goal_id, attempt["condition_fingerprint"])
                new_tid, new_ver = _create_task_from_entry(conn, owner_id, goal_id, entry, "recheck")
                current_task_id = new_tid
                current_task_version = new_ver
                touch_task_fields = True
            if resume_task_id is None:
                resume_task_id = attempt["task_id"]
            message = "已记录更正：原答保持不变，相关推断已撤回，待复核。"
            run_kwargs = dict(
                input_snapshot={
                    "corrected_attempt_id": attempt_ref,
                    "correction_event_id": body.event_id,
                    "reason": reason,
                },
                steps=[{"name": "replan_recheck", "status": "pending"}],
            )

        elif event_type == "pause":
            if body.task_id is not None:
                _check_context_task(conn, owner_id, goal, body.task_id, body.task_version)
            ref = body.stop_point_ref()
            pending_runs = [
                r["run_id"]
                for r in conn.execute(
                    "SELECT run_id FROM learning_runs WHERE owner_id = %s AND goal_id = %s AND status IN ('received', 'running') ORDER BY created_at, run_id",
                    (owner_id, goal_id),
                ).fetchall()
            ]
            last_checkpoint_id = _insert_checkpoint(
                conn,
                owner_id,
                goal,
                body.event_id,
                ref,
                {"tool_refs": [], "pending_runs": pending_runs},
            )
            status = "paused"
            message = "已暂停。当前任务、草稿与停点已保存。"
            run_kwargs = dict(
                task_id=goal["current_task_id"],
                task_version=goal["current_task_version"],
                input_snapshot={"checkpoint_id": last_checkpoint_id, "ref": ref},
                steps=[{"name": "save_checkpoint", "status": "committed_at_receive"}, {"name": "confirm_pause", "status": "pending"}],
            )

        elif event_type == "resume":
            if body.task_id is not None:
                _check_context_task(conn, owner_id, goal, body.task_id, body.task_version)
            ref = body.stop_point_ref()
            checkpoint = None
            if ref is not None:
                checkpoint = conn.execute(
                    """
                    SELECT * FROM learning_checkpoints
                    WHERE owner_id = %s AND goal_id = %s AND (ref = %s OR checkpoint_id = %s)
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (owner_id, goal_id, ref, ref),
                ).fetchone()
                if checkpoint is None:
                    raise DomainError(404, "not_found")
            elif goal["last_checkpoint_id"]:
                checkpoint = conn.execute(
                    "SELECT * FROM learning_checkpoints WHERE owner_id = %s AND goal_id = %s AND checkpoint_id = %s",
                    (owner_id, goal_id, goal["last_checkpoint_id"]),
                ).fetchone()
            if ref is not None and checkpoint is not None and checkpoint["task_id"] is not None:
                trows = _task_rows(conn, owner_id, goal_id, checkpoint["task_id"])
                if trows:
                    current_task_id = checkpoint["task_id"]
                    current_task_version = checkpoint["task_version"]
                    touch_task_fields = True
                    if return_stack and return_stack[0].get("task_id") == current_task_id:
                        return_stack.pop(0)
                    resume_task_id = return_stack[0]["task_id"] if return_stack else None
            status = "active"
            message = "已恢复学习，正在确认当前进度。" if is_live else "已恢复学习，正在重新确认依赖（回放）。"
            run_kwargs = dict(
                task_id=current_task_id,
                task_version=current_task_version,
                input_snapshot={"checkpoint_id": checkpoint["checkpoint_id"] if checkpoint else None},
                steps=[{"name": "reconfirm_dependencies", "status": "pending"}],
            )

        elif event_type == "ask":
            ask_task_id = body.task_id or goal["current_task_id"]
            ask_task_ver = body.task_version or goal["current_task_version"]
            task = None
            if body.task_id is not None:
                task = _check_context_task(conn, owner_id, goal, body.task_id, body.task_version)
                if is_live:
                    rev = int(goal["revision"])
                    current_id = goal["current_task_id"]
                    current_ver = int(goal["current_task_version"]) if goal["current_task_version"] is not None else None
                    if task["task_id"] != current_id:
                        raise DomainError(
                            409,
                            "task_not_current",
                            {
                                "task_id": current_id,
                                "task_version": current_ver,
                                "current_task_id": current_id,
                                "current_task_version": current_ver,
                                "revision": rev,
                            },
                        )
                    if current_ver is None or int(task["version"]) != current_ver or (
                        body.task_version is not None and int(body.task_version) != current_ver
                    ):
                        raise DomainError(
                            409,
                            "task_version_conflict",
                            {
                                "task_id": current_id,
                                "task_version": current_ver,
                                "current_task_id": current_id,
                                "current_task_version": current_ver,
                                "revision": rev,
                            },
                        )
                ask_task_id = task["task_id"]
                ask_task_ver = task["version"]
            if ask_task_id is not None and ask_task_ver is not None and task is None:
                trows = _task_rows(conn, owner_id, goal_id, ask_task_id)
                task = next((r for r in trows if int(r["version"]) == int(ask_task_ver)), trows[0] if trows else None)
            ask_intent = normalized.get("intent") or "chat"
            if ask_intent in ("advance", "recheck"):
                if goal["status"] != "active":
                    raise DomainError(
                        409,
                        "goal_not_active",
                        {"status": goal["status"], "revision": int(goal["revision"])},
                    )
                if (
                    task is None
                    or goal["current_task_id"] is None
                    or task["task_id"] != goal["current_task_id"]
                    or goal["current_task_version"] is None
                    or int(task["version"]) != int(goal["current_task_version"])
                ):
                    raise DomainError(
                        409,
                        "task_not_current",
                        {
                            "task_id": goal["current_task_id"],
                            "current_task_id": goal["current_task_id"],
                            "current_task_version": int(goal["current_task_version"]) if goal["current_task_version"] is not None else None,
                            "revision": int(goal["revision"]),
                        },
                    )
            if is_live:
                if ask_intent in ("advance", "recheck"):
                    exposure_id = None
                    message = (
                        "复核换题请求已记录，正在安排复核题。"
                        if ask_intent == "recheck"
                        else "换题请求已记录，正在安排新题。"
                    )
                    run_kwargs = dict(
                        task_id=ask_task_id,
                        task_version=ask_task_ver,
                        input_snapshot={"text": normalized["text"], "exposure_id": None, "ask_intent": ask_intent},
                        steps=[
                            {
                                "name": "tutor",
                                "status": "pending",
                                "logical_id": _new_logical_id(goal_id, "tutor"),
                                "attempt_ids": [],
                            }
                        ],
                    )
                else:
                    exposure_id = None
                    if task is not None:
                        exposure_id = new_id("h")
                        conn.execute(
                            """
                            INSERT INTO learning_help_exposures (
                            exposure_id, owner_id, goal_id, task_id, task_version,
                            condition_fingerprint, event_id, kind, origin, delivery_status
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'ask', 'ask', 'requested')
                        """,
                            (
                                exposure_id,
                                owner_id,
                                goal_id,
                                task["task_id"],
                                task["version"],
                                task["condition_fingerprint"],
                                body.event_id,
                            ),
                        )
                    message = "问题已记录，正在处理。"
                    run_kwargs = dict(
                        task_id=ask_task_id,
                        task_version=ask_task_ver,
                        input_snapshot={"text": normalized["text"], "exposure_id": exposure_id},
                        steps=[
                            {
                                "name": "tutor",
                                "status": "pending",
                                "logical_id": _new_logical_id(goal_id, "tutor"),
                                "attempt_ids": [],
                            }
                        ],
                    )
            else:
                if ask_intent in ("advance", "recheck"):
                    message = (
                        "正在安排复核新题（回放）。"
                        if ask_intent == "recheck"
                        else "正在安排下一道新题（回放）。"
                    )
                    run_kwargs = dict(
                        task_id=ask_task_id,
                        task_version=ask_task_ver,
                        input_snapshot={"text": normalized["text"], "ask_intent": ask_intent},
                        steps=[
                            {
                                "name": "replan_recheck" if ask_intent == "recheck" else "replan",
                                "status": "pending",
                            }
                        ],
                    )
                else:
                    if task is not None:
                        conn.execute(
                            """
                            INSERT INTO learning_help_exposures (
                            exposure_id, owner_id, goal_id, task_id, task_version,
                            condition_fingerprint, event_id, kind, origin, delivery_status,
                            content_text, delivered_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'ask', 'ask', 'delivered', %s, clock_timestamp())
                        """,
                            (
                                new_id("h"),
                                owner_id,
                                goal_id,
                                task["task_id"],
                                task["version"],
                                task["condition_fingerprint"],
                                body.event_id,
                                k1.ASK_REPLAY_MESSAGE,
                            ),
                        )
                    message = k1.ASK_REPLAY_MESSAGE
                    run_kwargs = dict(
                        task_id=ask_task_id,
                        task_version=ask_task_ver,
                        input_snapshot={"text": normalized["text"]},
                        steps=[{"name": "reply", "status": "pending"}],
                    )

        elif event_type == "change_goal":
            if body.task_id is not None:
                _check_context_task(conn, owner_id, goal, body.task_id, body.task_version)
            conn.execute(
                """
                UPDATE learning_goals
                SET text = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s
                """,
                (normalized["text"], goal_id, owner_id),
            )
            last_checkpoint_id = _insert_checkpoint(
                conn,
                owner_id,
                goal,
                body.event_id,
                None,
                {"reason": "change_goal", "tool_refs": []},
            )
            if goal["current_task_id"] is not None:
                if not return_stack or return_stack[-1].get("task_id") != goal["current_task_id"]:
                    return_stack.append(
                        {
                            "task_id": goal["current_task_id"],
                            "task_version": goal["current_task_version"],
                            "checkpoint_id": last_checkpoint_id,
                        }
                    )
                resume_task_id = return_stack[0]["task_id"] if return_stack else resume_task_id
            status = "active"
            message = "已更新目标，正在按最新目标安排。" if is_live else "已更新目标，正在按最新目标安排（回放）。"
            run_kwargs = dict(
                task_id=goal["current_task_id"],
                task_version=goal["current_task_version"],
                input_snapshot={"text": normalized["text"]},
                steps=(
                    [
                        {
                            "name": "tutor",
                            "status": "pending",
                            "logical_id": _new_logical_id(goal_id, "tutor"),
                            "attempt_ids": [],
                        }
                    ]
                    if is_live
                    else [{"name": "replan", "status": "pending"}]
                ),
            )

        elif event_type == "retry":
            failed_id = normalized["failed_run_id"]
            failed_run = conn.execute(
                "SELECT * FROM learning_runs WHERE owner_id = %s AND run_id = %s",
                (owner_id, failed_id),
            ).fetchone()
            if failed_run is None or failed_run["goal_id"] != goal_id:
                raise DomainError(404, "not_found")
            if not _run_retryable_now(conn, goal, failed_run):
                raise DomainError(
                    409,
                    "run_not_retryable",
                    {
                        "status": failed_run["status"],
                        "retryable": False,
                        "revision": rev,
                    },
                )
            existing_retry = conn.execute(
                """
                SELECT run_id FROM learning_runs
                WHERE owner_id = %s AND retry_of_run_id = %s AND status IN ('received', 'running', 'committed')
                LIMIT 1
                """,
                (owner_id, failed_id),
            ).fetchone()
            if existing_retry is not None:
                raise DomainError(409, "retry_already_scheduled", {"revision": rev})
            message = "已受理重试，沿用已保存的事实继续。" if is_live else "已受理重试，沿用已保存的事实继续（回放）。"
            status = goal["status"]
            run_kwargs = dict(
                task_id=failed_run["task_id"],
                task_version=failed_run["task_version"],
                attempt_id=failed_run["attempt_id"],
                retry_of_run_id=failed_id,
                input_snapshot=dict(failed_run["input_snapshot"] or {}),
                steps=[dict(s) if isinstance(s, dict) else s for s in (failed_run["steps"] or [])],
            )
            run_kind = failed_run["kind"]
        else:
            raise DomainError(422, "invalid_event")

        new_rev = rev + 1
        _supersede_active_runs(conn, owner_id, goal_id)
        if touch_task_fields:
            conn.execute(
                """
                UPDATE learning_goals
                SET revision = %s, message = %s, status = %s, current_task_id = %s,
                    current_task_version = %s, return_stack = %s, resume_task_id = %s,
                    last_checkpoint_id = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s AND revision = %s
                """,
                (
                    new_rev,
                    message,
                    status,
                    current_task_id,
                    current_task_version,
                    Jsonb(return_stack),
                    resume_task_id,
                    last_checkpoint_id,
                    goal_id,
                    owner_id,
                    rev,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE learning_goals
                SET revision = %s, message = %s, status = %s,
                    return_stack = %s, resume_task_id = %s,
                    last_checkpoint_id = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s AND revision = %s
                """,
                (
                    new_rev,
                    message,
                    status,
                    Jsonb(return_stack),
                    resume_task_id,
                    last_checkpoint_id,
                    goal_id,
                    owner_id,
                    rev,
                ),
            )
        if is_live:
            conn.execute(
                """
                UPDATE learning_live_configs
                SET hold_reason = %s, updated_at = clock_timestamp()
                WHERE goal_id = %s AND owner_id = %s
                """,
                (hold_reason, goal_id, owner_id),
            )
        run_id = _insert_run(
            conn,
            owner_id,
            goal_id,
            body.event_id,
            run_kind,
            base_revision=new_rev,
            **run_kwargs,
        )
        response = {"run_id": run_id, "revision": new_rev}
        _insert_event(
            conn,
            owner_id,
            goal_id,
            body.event_id,
            "goals.events",
            body.type,
            req_hash,
            body.model_dump(),
            body.expected_learning_revision,
            new_rev,
            run_id,
            202,
            response,
        )
        return response


def put_draft(conn, owner_id: str, goal_id: str, task_id: str, body: DraftIn) -> dict:
    req_hash = request_fingerprint(
        {
            "route": "goals.draft",
            "goal_id": goal_id,
            "task_id": task_id,
            "event_id": body.event_id,
            "task_version": body.task_version,
            "draft_revision": body.draft_revision,
            "text": body.text,
        }
    )
    with conn.transaction():
        _lock_user(conn, owner_id)
        goal = get_owned_goal(conn, owner_id, goal_id, lock=True)
        existing = _dedup_lookup(conn, owner_id, body.event_id, req_hash, goal_id)
        if existing is not None:
            return existing
        rows = _task_rows(conn, owner_id, goal_id, task_id)
        if not rows:
            raise DomainError(404, "not_found")
        latest_ver = int(rows[0]["version"])
        if body.task_version != latest_ver:
            raise DomainError(
                409,
                "task_version_conflict",
                {
                    "task_version": latest_ver,
                    "current_task_version": latest_ver,
                    "revision": int(goal["revision"]),
                },
            )
        draft = conn.execute(
            """
            SELECT * FROM learning_drafts
            WHERE owner_id = %s AND goal_id = %s AND task_id = %s
            FOR UPDATE
            """,
            (owner_id, goal_id, task_id),
        ).fetchone()
        cur_rev = int(draft["draft_revision"]) if draft else 0
        cur_text = draft["text"] if draft else ""
        if body.draft_revision != cur_rev:
            raise DomainError(
                409,
                "draft_revision_conflict",
                {
                    "draft_revision": cur_rev,
                    "current_draft_revision": cur_rev,
                    "text": cur_text,
                    "current_text": cur_text,
                    "task_version": latest_ver,
                },
            )
        new_draft_rev = cur_rev + 1
        conn.execute(
            """
            INSERT INTO learning_drafts (
                owner_id, goal_id, task_id, task_version, draft_revision, text, last_event_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (owner_id, goal_id, task_id) DO UPDATE SET
                draft_revision = EXCLUDED.draft_revision,
                text = EXCLUDED.text,
                task_version = EXCLUDED.task_version,
                last_event_id = EXCLUDED.last_event_id,
                updated_at = clock_timestamp()
            """,
            (owner_id, goal_id, task_id, latest_ver, new_draft_rev, body.text, body.event_id),
        )
        response = {
            "draft_revision": new_draft_rev,
            "task_version": latest_ver,
            "task_id": task_id,
            "goal_id": goal_id,
        }
        _insert_event(
            conn,
            owner_id,
            goal_id,
            body.event_id,
            "goals.draft",
            "draft",
            req_hash,
            body.model_dump(),
            None,
            int(goal["revision"]),
            None,
            200,
            response,
        )
        return response


def _run_retryable_now(conn, goal: dict, run: dict) -> bool:
    if run["status"] != "failed" or not run["retryable"]:
        return False
    if run["owner_id"] != goal["owner_id"] or run["goal_id"] != goal["goal_id"]:
        return False
    if int(run["base_revision"]) != int(goal["revision"]):
        return False

    kind = run["kind"]
    if kind == "pause":
        status_ok = goal["status"] == "paused"
    elif kind == "correct":
        status_ok = goal["status"] in ("active", "paused")
    else:
        status_ok = goal["status"] == "active"
    if not status_ok:
        return False

    if kind in ("submit", "help", "resume") and run["task_id"] is not None:
        task_ok = (
            goal["current_task_id"] == run["task_id"]
            and goal["current_task_version"] is not None
            and int(goal["current_task_version"]) == int(run["task_version"])
        )
        if not task_ok:
            return False

    if kind == "submit" and run["attempt_id"]:
        attempt, task_row = _load_attempt_and_task(conn, run["owner_id"], run["attempt_id"])
        if attempt is None or task_row is None or attempt["goal_id"] != goal["goal_id"]:
            return False
        snap = run["input_snapshot"] or {}
        expected_knowledge = snap.get("knowledge_version", task_row["knowledge_version"])
        if not (
            not attempt["withdrawn"]
            and attempt["task_id"] == run["task_id"]
            and int(attempt["task_version"]) == int(run["task_version"] or attempt["task_version"])
            and task_row["knowledge_version"] == expected_knowledge
        ):
            return False

    return True


def get_run_status(conn, owner_id: str, goal_id: str, run_id: str) -> dict:
    goal = get_owned_goal(conn, owner_id, goal_id, lock=False)
    row = conn.execute(
        """
        SELECT * FROM learning_runs
        WHERE owner_id = %s AND goal_id = %s AND run_id = %s
        """,
        (owner_id, goal_id, run_id),
    ).fetchone()
    if row is None:
        raise DomainError(404, "not_found")
    committed_rev = int(row["committed_revision"]) if row["committed_revision"] is not None else None
    return {
        "run_id": row["run_id"],
        "goal_id": row["goal_id"],
        "kind": row["kind"],
        "status": row["status"],
        "retryable": _run_retryable_now(conn, goal, row),
        "committed_revision": committed_rev,
        "committed_version": committed_rev,
        "mode": goal["mode"],
    }


def get_snapshot(conn, owner_id: str, goal_id: str) -> dict:
    with conn.transaction():
        goal = conn.execute(
            "SELECT * FROM learning_goals WHERE owner_id = %s AND goal_id = %s FOR SHARE",
            (owner_id, goal_id),
        ).fetchone()
        if goal is None:
            raise DomainError(404, "not_found")
        return _snapshot_payload(conn, owner_id, goal_id, goal)


def _live_progress(conn, owner_id: str, goal_id: str) -> list[dict]:
    cfg = conn.execute(
        "SELECT hold_reason FROM learning_live_configs WHERE owner_id = %s AND goal_id = %s",
        (owner_id, goal_id),
    ).fetchone()
    hold_reason = cfg["hold_reason"] if cfg is not None else None
    valid_rows = list(
        conn.execute(
            """
            SELECT a.attempt_id, a.state, s.items, at.text AS answer_text
            FROM learning_assertions a
            JOIN learning_attempts at ON at.owner_id = a.owner_id AND at.attempt_id = a.attempt_id
            JOIN learning_events e
              ON e.owner_id = a.owner_id AND e.goal_id = a.goal_id AND e.event_id = at.event_id
            LEFT JOIN learning_assessments s
              ON s.owner_id = a.owner_id AND s.attempt_id = a.attempt_id
             AND s.mode = 'live' AND s.valid = TRUE
            WHERE a.owner_id = %s AND a.goal_id = %s AND a.skill = 'K1' AND a.valid = TRUE
              AND NOT EXISTS (
                  SELECT 1 FROM learning_corrections c
                  WHERE c.owner_id = a.owner_id AND c.attempt_id = a.attempt_id
              )
            ORDER BY e.accepted_revision ASC NULLS LAST, a.created_at ASC, a.assertion_id ASC
            """,
            (owner_id, goal_id),
        ).fetchall()
    )
    if valid_rows:
        basis: list[str] = []
        for r in valid_rows:
            if r["attempt_id"] not in basis:
                basis.append(r["attempt_id"])
        last = valid_rows[-1]
        state = last["state"] if last["state"] in LIVE_CLASSIFICATIONS else "pending"
        quote = None
        if isinstance(last["items"], list):
            for item in last["items"]:
                if isinstance(item, dict) and item.get("id") == "reason":
                    q = item.get("quote")
                    if isinstance(q, str) and q.strip() and q in (last["answer_text"] or ""):
                        quote = q
                    break
        if hold_reason == "no_unseen_variant" and state != "independent":
            state = "review"
        return [{"skill": "K1", "state": state, "basis": basis, "quote": quote}]
    any_row = conn.execute(
        """
        SELECT (
            EXISTS(SELECT 1 FROM learning_assertions WHERE owner_id = %s AND goal_id = %s)
            OR EXISTS(SELECT 1 FROM learning_corrections WHERE owner_id = %s AND goal_id = %s)
        ) AS present
        """,
        (owner_id, goal_id, owner_id, goal_id),
    ).fetchone()
    if (any_row and any_row["present"]) or hold_reason == "no_unseen_variant":
        return [{"skill": "K1", "state": "review", "basis": [], "quote": None}]
    return []


def _snapshot_payload(conn, owner_id: str, goal_id: str, goal: dict) -> dict:
    current_task = None
    if goal["current_task_id"] is not None and goal["current_task_version"] is not None:
        task = conn.execute(
            """
            SELECT * FROM learning_tasks
            WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s
            """,
            (owner_id, goal_id, goal["current_task_id"], goal["current_task_version"]),
        ).fetchone()
        if task is not None:
            exposures = list(
                conn.execute(
                    """
                    SELECT task_id, kind, delivery_status, content_text FROM learning_help_exposures
                    WHERE owner_id = %s AND (task_id = %s OR condition_fingerprint = %s)
                    ORDER BY created_at, exposure_id
                    """,
                    (owner_id, task["task_id"], task["condition_fingerprint"]),
                ).fetchall()
            )
            helps = [
                {
                    "kind": e["kind"],
                    "status": e["delivery_status"],
                    "text": e["content_text"] if e["delivery_status"] == "delivered" else None,
                }
                for e in exposures
                if e["task_id"] == task["task_id"] and e["delivery_status"] in ("delivered", "unknown")
            ]
            help_state = k1.compute_help_state(exposures)
            draft_rev, draft_text = _draft_snapshot(conn, owner_id, goal_id, task["task_id"])
            current_task = {
                "id": task["task_id"],
                "version": int(task["version"]),
                "kind": task["kind"],
                "prompt": task["prompt"],
                "controls": list(task["controls"]),
                "skill": task["skill"],
                "task_id": task["task_id"],
                "task_version": int(task["version"]),
                "purpose": task["purpose"],
                "mode": goal["mode"],
                "help_state": help_state,
                "helps": helps,
                "draft_revision": draft_rev,
                "draft": draft_text,
            }

    if goal["mode"] == LIVE_MODE:
        progress = _live_progress(conn, owner_id, goal_id)
    else:
        valid_rows = list(
            conn.execute(
                """
                SELECT a.skill, a.state, a.attempt_id
                FROM learning_assertions a
                WHERE a.owner_id = %s AND a.goal_id = %s AND a.valid = TRUE
                  AND NOT EXISTS (
                      SELECT 1 FROM learning_corrections c
                      WHERE c.owner_id = a.owner_id AND c.attempt_id = a.attempt_id
                  )
                ORDER BY a.created_at, a.assertion_id
                """,
                (owner_id, goal_id),
            ).fetchall()
        )
        if valid_rows:
            basis: list[str] = []
            for r in valid_rows:
                if r["attempt_id"] not in basis:
                    basis.append(r["attempt_id"])
            progress = [{"skill": "K1", "state": valid_rows[-1]["state"], "basis": basis}]
        else:
            any_assertion = conn.execute(
                "SELECT 1 AS x FROM learning_assertions WHERE owner_id = %s AND goal_id = %s LIMIT 1",
                (owner_id, goal_id),
            ).fetchone()
            if any_assertion is not None:
                progress = [{"skill": "K1", "state": "review", "basis": []}]
            else:
                progress = []

    pending_runs = [
        {"run_id": r["run_id"], "status": r["status"], "kind": r["kind"]}
        for r in conn.execute(
            """
            SELECT run_id, status, kind FROM learning_runs
            WHERE owner_id = %s AND goal_id = %s AND status IN ('received', 'running')
            ORDER BY created_at, run_id
            """,
            (owner_id, goal_id),
        ).fetchall()
    ]
    latest_row = conn.execute(
        """
        SELECT a.attempt_id, a.task_id, a.task_version, a.text, a.direction, a.help_state,
               EXISTS(
                   SELECT 1 FROM learning_corrections c
                   WHERE c.owner_id = a.owner_id AND c.attempt_id = a.attempt_id
               ) AS corrected
        FROM learning_attempts a
        JOIN learning_events e
          ON e.owner_id = a.owner_id AND e.goal_id = a.goal_id AND e.event_id = a.event_id
        WHERE a.owner_id = %s AND a.goal_id = %s
        ORDER BY e.accepted_revision DESC NULLS LAST, a.attempt_id DESC
        LIMIT 1
        """,
        (owner_id, goal_id),
    ).fetchone()
    latest_attempt = None
    if latest_row is not None:
        latest_attempt = {
            "attempt_id": latest_row["attempt_id"],
            "task_id": latest_row["task_id"],
            "task_version": int(latest_row["task_version"]),
            "text": latest_row["text"],
            "direction": latest_row["direction"],
            "help_state": latest_row["help_state"],
            "corrected": bool(latest_row["corrected"]),
        }
    retryable_run = None
    failed_rows = conn.execute(
        """
        SELECT * FROM learning_runs
        WHERE owner_id = %s AND goal_id = %s AND status = 'failed'
        ORDER BY base_revision DESC, created_at DESC, run_id DESC
        """,
        (owner_id, goal_id),
    ).fetchall()
    for failed_row in failed_rows:
        if _run_retryable_now(conn, goal, failed_row):
            retryable_run = {
                "run_id": failed_row["run_id"],
                "kind": failed_row["kind"],
                "status": "failed",
                "retryable": True,
            }
            break
    message = goal["message"]
    if retryable_run is not None:
        message = "本轮处理失败，进度已保存，可以重试。"
    return {
        "goal_id": goal_id,
        "revision": int(goal["revision"]),
        "goal": goal["text"],
        "status": goal["status"],
        "mode": goal["mode"],
        "current_task": current_task,
        "latest_attempt": latest_attempt,
        "progress": progress,
        "message": message,
        "pending_runs": pending_runs,
        "resume_task_id": goal["resume_task_id"],
        "retryable_run": retryable_run,
    }


def claim_runs(conn, worker_id: str, lease_seconds: float, limit: int = 4) -> list[dict]:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    claimed: list[dict] = []
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT run_id, status, claim_count, max_claims
            FROM learning_runs
            WHERE (status = 'received' AND lease_expires_at IS NULL)
               OR (status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at < clock_timestamp())
            ORDER BY created_at, run_id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (int(limit),),
        ).fetchall()
        for row in rows:
            if row["status"] == "running" and int(row["claim_count"]) >= int(row["max_claims"]):
                conn.execute(
                    """
                    UPDATE learning_runs
                    SET status = 'failed', retryable = TRUE, error_code = 'lease_exhausted',
                        lease_expires_at = NULL, finished_at = clock_timestamp(),
                        updated_at = clock_timestamp()
                    WHERE run_id = %s
                    """,
                    (row["run_id"],),
                )
                continue
            token = secrets.token_hex(24)
            conn.execute(
                """
                UPDATE learning_runs
                SET status = 'running', lease_owner = %s, lease_token = %s,
                    lease_expires_at = clock_timestamp() + (%s::float8 * interval '1 second'),
                    claim_count = claim_count + 1,
                    started_at = COALESCE(started_at, clock_timestamp()),
                    updated_at = clock_timestamp(), retryable = FALSE, error_code = NULL
                WHERE run_id = %s
                """,
                (worker_id, token, float(lease_seconds), row["run_id"]),
            )
            claimed.append({"run_id": row["run_id"], "lease_token": token})
    return claimed


def load_compute_context(conn, run_id: str) -> dict | None:
    run = conn.execute("SELECT * FROM learning_runs WHERE run_id = %s", (run_id,)).fetchone()
    if run is None:
        return None
    goal = conn.execute(
        "SELECT goal_id, owner_id, status, revision, current_task_id, current_task_version, mode FROM learning_goals WHERE goal_id = %s AND owner_id = %s",
        (run["goal_id"], run["owner_id"]),
    ).fetchone()
    return {"run": dict(run), "goal": dict(goal) if goal else None}


def _load_attempt_and_task(conn, owner_id: str, attempt_id: str) -> tuple[dict | None, dict | None]:
    attempt = conn.execute(
        "SELECT * FROM learning_attempts WHERE owner_id = %s AND attempt_id = %s",
        (owner_id, attempt_id),
    ).fetchone()
    if attempt is None:
        return None, None
    task = conn.execute(
        """
        SELECT * FROM learning_tasks
        WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s
        """,
        (owner_id, attempt["goal_id"], attempt["task_id"], attempt["task_version"]),
    ).fetchone()
    attempt_dict = dict(attempt)
    attempt_dict["withdrawn"] = _is_withdrawn(conn, owner_id, attempt_id)
    return attempt_dict, dict(task) if task else None


def _is_withdrawn(conn, owner_id: str, attempt_id: str) -> bool:
    row = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM learning_corrections WHERE owner_id = %s AND attempt_id = %s) AS ok",
        (owner_id, attempt_id),
    ).fetchone()
    return bool(row["ok"])


def _save_assessment_rows(
    conn,
    owner_id: str,
    goal_id: str,
    attempt: dict,
    task: dict,
    run_id: str | None,
) -> bool:
    if (task.get("private_spec") or {}).get("mode", "replay") != k1.REPLAY_MODE:
        return False
    attempt_with_flag = dict(attempt)
    attempt_with_flag["withdrawn"] = _is_withdrawn(conn, owner_id, attempt["attempt_id"])
    result = k1.compute_replay_assessment(attempt_with_flag, task["private_spec"])
    classification = result["classification"]
    if classification not in ("pending", "partial", "review"):
        classification = "pending"
    conn.execute(
        """
        INSERT INTO learning_assessments (
            assessment_id, owner_id, goal_id, attempt_id, rubric_version, task_version,
            mode, items, classification, valid, uncertainty, run_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (owner_id, attempt_id) DO NOTHING
        """,
        (
            new_id("as"),
            owner_id,
            goal_id,
            attempt["attempt_id"],
            task["rubric_version"],
            task["version"],
            k1.REPLAY_MODE,
            Jsonb(result["items"]),
            classification,
            not attempt_with_flag["withdrawn"],
            result["uncertainty"],
            run_id,
        ),
    )
    saved = conn.execute(
        "SELECT classification, valid FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s",
        (owner_id, attempt["attempt_id"]),
    ).fetchone()
    if saved is not None and saved["valid"] and not attempt_with_flag["withdrawn"]:
        state = saved["classification"]
        if state not in ("pending", "partial", "review"):
            state = "pending"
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
                goal_id,
                attempt["attempt_id"],
                task["skill"],
                state,
                Jsonb([attempt["attempt_id"]]),
                task["rubric_version"],
                attempt["condition_fingerprint"],
                run_id,
            ),
        )
        return True
    return False


def _backfill_goal_attempts(conn, owner_id: str, goal_id: str, run_id: str | None) -> int:
    g = conn.execute(
        "SELECT mode FROM learning_goals WHERE owner_id = %s AND goal_id = %s",
        (owner_id, goal_id),
    ).fetchone()
    if g is not None and g["mode"] != k1.REPLAY_MODE:
        return 0
    rows = list(
        conn.execute(
            """
            SELECT a.attempt_id FROM learning_attempts a
            WHERE a.owner_id = %s AND a.goal_id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM learning_assessments s
                  WHERE s.owner_id = a.owner_id AND s.attempt_id = a.attempt_id
              )
            ORDER BY a.created_at, a.attempt_id
            """,
            (owner_id, goal_id),
        ).fetchall()
    )
    added = 0
    for r in rows:
        attempt, task = _load_attempt_and_task(conn, owner_id, r["attempt_id"])
        if attempt is None or task is None:
            continue
        if _is_withdrawn(conn, owner_id, attempt["attempt_id"]):
            continue
        if _save_assessment_rows(conn, owner_id, goal_id, attempt, task, run_id):
            added += 1
    return added


def recover_unassessed_attempts(conn, owner_id: str, goal_id: str) -> int:
    with conn.transaction():
        locked = conn.execute(
            "SELECT goal_id FROM learning_goals WHERE owner_id = %s AND goal_id = %s FOR UPDATE",
            (owner_id, goal_id),
        ).fetchone()
        if locked is None:
            raise DomainError(404, "not_found")
        return _backfill_goal_attempts(conn, owner_id, goal_id, None)


def _lease_still_valid(conn, run_id: str, claim_token: str, worker_id: str) -> bool:
    row = conn.execute(
        """
        SELECT EXISTS(
            SELECT 1 FROM learning_runs
            WHERE run_id = %s AND status = 'running'
              AND lease_token = %s AND lease_owner = %s
              AND lease_expires_at IS NOT NULL AND lease_expires_at > clock_timestamp()
        ) AS ok
        """,
        (run_id, claim_token, worker_id),
    ).fetchone()
    return bool(row["ok"])


def save_assessment_step(conn, run_id: str, claim_token: str, worker_id: str) -> bool:
    with conn.transaction():
        info = conn.execute(
            "SELECT owner_id, goal_id, kind, attempt_id FROM learning_runs WHERE run_id = %s",
            (run_id,),
        ).fetchone()
        if info is None:
            return False
        goal = conn.execute(
            "SELECT goal_id, mode FROM learning_goals WHERE owner_id = %s AND goal_id = %s FOR UPDATE",
            (info["owner_id"], info["goal_id"]),
        ).fetchone()
        if goal is None:
            return False
        run = conn.execute(
            "SELECT * FROM learning_runs WHERE run_id = %s FOR UPDATE",
            (run_id,),
        ).fetchone()
        if run is None or run["status"] != "running" or run["lease_token"] != claim_token or run["lease_owner"] != worker_id:
            return False
        if not _lease_still_valid(conn, run_id, claim_token, worker_id):
            return False
        if goal is None or goal.get("mode", k1.REPLAY_MODE) != k1.REPLAY_MODE:
            return False
        if run["kind"] == "submit" and run["attempt_id"]:
            attempt, task = _load_attempt_and_task(conn, run["owner_id"], run["attempt_id"])
            if attempt is not None and task is not None and attempt["goal_id"] == run["goal_id"]:
                if not _is_withdrawn(conn, run["owner_id"], run["attempt_id"]):
                    _save_assessment_rows(conn, run["owner_id"], run["goal_id"], attempt, task, run_id)
        steps = [
            dict(s, status="committed") if isinstance(s, dict) and s.get("name") == "assess" else s
            for s in (run["steps"] or [])
        ]
        conn.execute(
            """
            UPDATE learning_runs SET steps = %s, updated_at = clock_timestamp()
            WHERE run_id = %s AND status = 'running' AND lease_token = %s
            """,
            (Jsonb(steps), run_id, claim_token),
        )
        return True


def mark_run_failed(
    conn,
    run_id: str,
    claim_token: str,
    worker_id: str,
    error_code: str = "transient_compute_error",
    retryable: bool = True,
) -> bool:
    with conn.transaction():
        cur = conn.execute(
            """
            UPDATE learning_runs
            SET status = 'failed', retryable = %s, error_code = %s,
                finished_at = clock_timestamp(), updated_at = clock_timestamp(),
                lease_expires_at = NULL
            WHERE run_id = %s AND status = 'running' AND lease_token = %s AND lease_owner = %s
              AND lease_expires_at IS NOT NULL AND lease_expires_at > clock_timestamp()
            """,
            (bool(retryable), error_code, run_id, claim_token, worker_id),
        )
        return cur.rowcount == 1


def commit_run_step(conn, run_id: str, claim_token: str, worker_id: str) -> dict:
    with conn.transaction():
        info = conn.execute(
            "SELECT owner_id, goal_id FROM learning_runs WHERE run_id = %s", (run_id,)
        ).fetchone()
        if info is None:
            raise DomainError(404, "not_found")
        owner_id = info["owner_id"]
        goal_id = info["goal_id"]
        goal = get_owned_goal(conn, owner_id, goal_id, lock=True)
        run = conn.execute(
            "SELECT * FROM learning_runs WHERE run_id = %s FOR UPDATE", (run_id,)
        ).fetchone()
        if run is None:
            raise DomainError(404, "not_found")
        goal_rev = int(goal["revision"])
        if goal["mode"] != k1.REPLAY_MODE:
            return {
                "outcome": "wrong_mode",
                "committed": False,
                "status": run["status"],
                "goal_revision": goal_rev,
            }

        if run["status"] != "running" or run["lease_token"] != claim_token or run["lease_owner"] != worker_id:
            return {
                "outcome": "superseded",
                "committed": False,
                "status": run["status"],
                "goal_revision": goal_rev,
            }
        if not _lease_still_valid(conn, run_id, claim_token, worker_id):
            return {
                "outcome": "lease_expired",
                "committed": False,
                "status": "running",
                "goal_revision": goal_rev,
            }

        kind = run["kind"]
        version_ok = goal_rev == int(run["base_revision"])
        if kind == "pause":
            status_ok = goal["status"] == "paused"
        elif kind == "correct":
            status_ok = goal["status"] in ("active", "paused")
        else:
            status_ok = goal["status"] == "active"

        task_ok = True
        evidence_ok = True
        if kind in ("submit", "help", "resume") and run["task_id"] is not None:
            task_ok = (
                goal["current_task_id"] == run["task_id"]
                and goal["current_task_version"] is not None
                and int(goal["current_task_version"]) == int(run["task_version"])
            )

        attempt = None
        task_row = None
        if kind == "submit" and run["attempt_id"]:
            attempt, task_row = _load_attempt_and_task(conn, owner_id, run["attempt_id"])
            if attempt is None or task_row is None:
                evidence_ok = False
            else:
                withdrawn = _is_withdrawn(conn, owner_id, run["attempt_id"])
                snap = run["input_snapshot"] or {}
                expected_knowledge = snap.get("knowledge_version", task_row["knowledge_version"])
                evidence_ok = (
                    not withdrawn
                    and attempt["task_id"] == run["task_id"]
                    and int(attempt["task_version"]) == int(run["task_version"] or attempt["task_version"])
                    and task_row["knowledge_version"] == expected_knowledge
                )

        if not (version_ok and status_ok and task_ok and evidence_ok):
            conn.execute(
                """
                UPDATE learning_runs
                SET status = 'superseded', retryable = FALSE,
                    finished_at = clock_timestamp(), updated_at = clock_timestamp(),
                    lease_expires_at = NULL
                WHERE run_id = %s AND status = 'running' AND lease_token = %s
                """,
                (run_id, claim_token),
            )
            return {
                "outcome": "superseded",
                "committed": False,
                "status": "superseded",
                "goal_revision": goal_rev,
            }

        _backfill_goal_attempts(conn, owner_id, goal_id, run_id)
        new_task_id = goal["current_task_id"]
        new_task_ver = goal["current_task_version"]
        new_status = goal["status"]
        message = goal["message"]

        if kind == "goal_create":
            if new_task_id is None:
                entry = _pick_next_entry(conn, owner_id, goal_id)
                new_task_id, new_task_ver = _create_task_from_entry(
                    conn, owner_id, goal_id, entry, "initial"
                )
            new_status = "active"
            message = "（回放模式，非真实模型评分，不授予掌握）请完成这道 K1 公开题，判断损失方向并说明理由。"
        elif kind == "submit":
            _save_assessment_rows(conn, owner_id, goal_id, attempt, task_row, run_id)
            saved = conn.execute(
                "SELECT items, classification, valid FROM learning_assessments WHERE owner_id = %s AND attempt_id = %s",
                (owner_id, attempt["attempt_id"]),
            ).fetchone()
            assessment_view = {
                "items": saved["items"] if saved else [{"id": "direction", "result": "unmet"}],
                "classification": saved["classification"] if saved else "pending",
            }
            message = k1.submit_feedback_message(assessment_view, attempt)
            if attempt.get("help_state", "none") != "none" or assessment_view["classification"] == "review":
                entry = _pick_next_entry(conn, owner_id, goal_id, attempt["condition_fingerprint"])
                new_task_id, new_task_ver = _create_task_from_entry(
                    conn, owner_id, goal_id, entry, "recheck"
                )
            new_status = "active"
        elif kind == "help":
            snap = run["input_snapshot"] or {}
            exposure_id = snap.get("exposure_id")
            if exposure_id:
                exp = conn.execute(
                    "SELECT content_text, delivery_status FROM learning_help_exposures WHERE exposure_id = %s AND owner_id = %s",
                    (exposure_id, owner_id),
                ).fetchone()
                if exp and exp["content_text"] and exp["delivery_status"] == "delivered":
                    message = exp["content_text"]
        elif kind == "correct":
            message = "（回放）更正已生效：原答保留，相关推断已撤回，请完成当前复核题。"
        elif kind == "ask":
            ask_intent = (run["input_snapshot"] or {}).get("ask_intent") or "chat"
            if ask_intent in ("advance", "recheck"):
                avoid_fp = None
                if goal["current_task_id"] is not None and goal["current_task_version"] is not None:
                    cur_trow = conn.execute(
                        "SELECT condition_fingerprint FROM learning_tasks WHERE owner_id = %s AND goal_id = %s AND task_id = %s AND version = %s",
                        (owner_id, goal_id, goal["current_task_id"], goal["current_task_version"]),
                    ).fetchone()
                    avoid_fp = cur_trow["condition_fingerprint"] if cur_trow else None
                entry = _pick_next_entry(conn, owner_id, goal_id, avoid_fp)
                purpose = "recheck" if ask_intent == "recheck" else "followup"
                new_task_id, new_task_ver = _create_task_from_entry(
                    conn, owner_id, goal_id, entry, purpose, source="replay"
                )
                new_status = "active"
                if ask_intent == "recheck":
                    message = "（回放）已安排一道复核新题，输入与帮助记录独立；回放仍只核对方向、理由暂缓判定，不授予掌握结论。"
                else:
                    message = "（回放）已安排下一道 K1 新题，输入与帮助记录独立；回放仍只核对方向、理由暂缓判定，不授予掌握结论。"
            else:
                if new_task_id is None:
                    entry = _pick_next_entry(conn, owner_id, goal_id)
                    new_task_id, new_task_ver = _create_task_from_entry(
                        conn, owner_id, goal_id, entry, "initial"
                    )
                message = k1.ASK_REPLAY_MESSAGE
        elif kind == "change_goal":
            entry = _pick_next_entry(conn, owner_id, goal_id)
            new_task_id, new_task_ver = _create_task_from_entry(
                conn, owner_id, goal_id, entry, "followup"
            )
            new_status = "active"
            message = "（回放）已按最新目标继续；原目标与返回入口已保留，P1 回放不授予掌握。"
        elif kind == "pause":
            new_status = "paused"
            message = "已暂停。当前任务、草稿与停点已保存。"
        elif kind == "resume":
            if new_task_id is None:
                entry = _pick_next_entry(conn, owner_id, goal_id)
                new_task_id, new_task_ver = _create_task_from_entry(
                    conn, owner_id, goal_id, entry, "initial"
                )
            new_status = "active"
            message = "（回放）已恢复学习，当前任务、草稿与停点依赖已确认。"
        else:
            raise RuntimeError("unknown run kind")

        new_rev = goal_rev + 1
        cur_goal = conn.execute(
            """
            UPDATE learning_goals
            SET revision = %s, message = %s, current_task_id = %s, current_task_version = %s,
                status = %s, updated_at = clock_timestamp()
            WHERE goal_id = %s AND owner_id = %s AND revision = %s
            """,
            (new_rev, message, new_task_id, new_task_ver, new_status, goal_id, owner_id, goal_rev),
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
            raise RuntimeError("conditional commit failed")
        return {
            "outcome": "committed",
            "committed": True,
            "status": "committed",
            "committed_revision": new_rev,
            "goal_revision": new_rev,
        }
