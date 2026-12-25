"""Recoverable lease-based worker (P1 deterministic K1 replay substitute).

Claims use FOR UPDATE SKIP LOCKED in a short transaction, then compute runs with
no DB transaction/lock open, then write back in short conditional transactions
guarded by lease token and learning revision.

Usage:
  python -m learning.worker            # continuous loop until SIGTERM/SIGINT
  python -m learning.worker --once     # drain immediately claimable runs and exit
"""

import argparse
import math
import os
import signal
import sys
import threading
import time

from . import db, domain
from .hashing import new_id


class _Settings:
    def __init__(
        self,
        lease_seconds: float = 15.0,
        poll_interval: float = 0.2,
        batch_size: int = 4,
        compute_delay: float = 0.0,
        fail_before: set[str] | None = None,
        fail_after_assess: set[str] | None = None,
        crash_after_claim: set[str] | None = None,
    ):
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval
        self.batch_size = batch_size
        self.compute_delay = compute_delay
        self.fail_before = fail_before or set()
        self.fail_after_assess = fail_after_assess or set()
        self.crash_after_claim = crash_after_claim or set()


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"invalid numeric setting {name}") from exc
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"invalid numeric setting {name}")
    return value


def _env_set(name: str) -> set[str]:
    raw = os.environ.get(name, "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def settings_from_env(lease_seconds: float | None = None) -> _Settings:
    ls = lease_seconds if lease_seconds is not None else _env_float("LEARNING_WORKER_LEASE_SECONDS", 15.0, 0.05)
    if not math.isfinite(ls) or ls < 0.05:
        raise ValueError("lease_seconds must be a finite number >= 0.05")
    return _Settings(
        lease_seconds=ls,
        poll_interval=_env_float("LEARNING_WORKER_POLL_INTERVAL", 0.2, 0.01),
        batch_size=4,
        compute_delay=_env_float("LEARNING_WORKER_COMPUTE_DELAY_SECONDS", 0.0, 0.0),
        fail_before=_env_set("LEARNING_WORKER_FAIL_RUN_IDS"),
        fail_after_assess=_env_set("LEARNING_WORKER_FAIL_AFTER_ASSESS_RUN_IDS"),
        crash_after_claim=_env_set("LEARNING_WORKER_CRASH_RUN_IDS"),
    )


def _pure_replay_plan(ctx: dict) -> dict:
    run = ctx["run"]
    return {"run_id": run["run_id"], "kind": run["kind"], "mode": "replay"}


def process_claimed_run(
    dsn: str,
    run_id: str,
    claim_token: str,
    worker_id: str,
    settings: _Settings,
    *,
    transport=None,
    env=None,
    models_factory=None,
) -> str:
    with db.reader(dsn) as conn:
        ctx = domain.load_compute_context(conn, run_id)
    if ctx is None or ctx["run"]["status"] != "running":
        return "skipped"

    if ctx.get("goal") and ctx["goal"].get("mode") == "live":
        from . import live_runtime

        return live_runtime.process_live_claimed_run(
            dsn,
            run_id,
            claim_token,
            worker_id,
            settings,
            transport=transport,
            env=env,
            models_factory=models_factory,
        )

    plan = _pure_replay_plan(ctx)

    if "*" in settings.crash_after_claim or run_id in settings.crash_after_claim:
        os._exit(1)

    if settings.compute_delay > 0:
        time.sleep(settings.compute_delay)

    if "*" in settings.fail_before or plan["run_id"] in settings.fail_before:
        with db.transaction(dsn) as conn:
            domain.mark_run_failed(
                conn, run_id, claim_token, worker_id, "simulated_transient_error", True
            )
        return "failed"

    if plan["kind"] == "submit":
        with db.transaction(dsn) as conn:
            ok = domain.save_assessment_step(conn, run_id, claim_token, worker_id)
        if not ok:
            return "superseded"

    if "*" in settings.fail_after_assess or plan["run_id"] in settings.fail_after_assess:
        with db.transaction(dsn) as conn:
            domain.mark_run_failed(
                conn, run_id, claim_token, worker_id, "simulated_post_assess_error", True
            )
        return "failed"

    with db.transaction(dsn) as conn:
        result = domain.commit_run_step(conn, run_id, claim_token, worker_id)
    return result["outcome"]


def run_batch(
    dsn: str,
    worker_id: str,
    settings: _Settings,
    stop_event: threading.Event | None = None,
    *,
    transport=None,
    env=None,
    models_factory=None,
) -> tuple[int, dict[str, int]]:
    live_env = (os.environ if env is None else env).get("LEARNING_MODE") == "live"
    limit = 1 if live_env else max(1, settings.batch_size)
    with db.transaction(dsn) as conn:
        claimed = domain.claim_runs(
            conn, worker_id, settings.lease_seconds, limit=limit
        )
    outcomes: dict[str, int] = {}
    for item in claimed:
        outcome = process_claimed_run(
            dsn,
            item["run_id"],
            item["lease_token"],
            worker_id,
            settings,
            transport=transport,
            env=env,
            models_factory=models_factory,
        )
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        if stop_event is not None and stop_event.is_set():
            break
    return len(claimed), outcomes


def run_once(
    dsn: str,
    lease_seconds: float = 15.0,
    max_runs: int = 1000,
    *,
    transport=None,
    env=None,
    models_factory=None,
) -> dict:
    worker_id = new_id("w")
    settings = settings_from_env(lease_seconds)
    if (os.environ if env is None else env).get("LEARNING_MODE") == "live":
        settings.batch_size = 1
    total = 0
    totals: dict[str, int] = {}
    while total < max_runs:
        claimed_n, outcomes = run_batch(
            dsn, worker_id, settings, transport=transport, env=env, models_factory=models_factory
        )
        if claimed_n == 0:
            break
        total += claimed_n
        for k, v in outcomes.items():
            totals[k] = totals.get(k, 0) + v
    return {"claimed": total, "outcomes": totals}


def run_forever(
    dsn: str,
    settings: _Settings,
    stop_event: threading.Event,
    *,
    transport=None,
    env=None,
    models_factory=None,
) -> int:
    worker_id = new_id("w")
    if (os.environ if env is None else env).get("LEARNING_MODE") == "live":
        settings.batch_size = 1
    while not stop_event.is_set():
        try:
            claimed_n, _ = run_batch(
                dsn, worker_id, settings, stop_event, transport=transport, env=env, models_factory=models_factory
            )
        except Exception as exc:
            print(f"worker batch error ({type(exc).__name__})", file=sys.stderr, flush=True)
            claimed_n = 0
        if claimed_n == 0 and not stop_event.is_set():
            stop_event.wait(settings.poll_interval)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m learning.worker")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--lease-seconds", type=float, default=None)
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--batch-size", type=int, default=4)
    args = parser.parse_args(argv)

    dsn = args.database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2

    stop_event = threading.Event()

    def _handle_signal(signum, frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        settings = settings_from_env(args.lease_seconds)
        settings.batch_size = max(1, args.batch_size)
        if args.poll_interval is not None:
            if not math.isfinite(args.poll_interval) or args.poll_interval < 0.01:
                raise ValueError("invalid poll interval")
            settings.poll_interval = args.poll_interval
        if args.once:
            run_once(dsn, settings.lease_seconds)
            return 0
        return run_forever(dsn, settings, stop_event)
    except Exception as exc:
        print(f"worker stopped with error ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
