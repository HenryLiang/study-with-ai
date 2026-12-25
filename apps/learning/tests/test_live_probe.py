"""Offline tests for learning.live_probe (no network, no real model, no real secrets).

All secrets below are fixed synthetic canaries. Network sockets are blocked for
every test in this module so a regression cannot reach a provider or database.
"""

from __future__ import annotations

import copy
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from learning import live_probe as lp  # noqa: E402
from llm_gateway.pricing import KIMI_FLASH_PRICE_VERSION  # noqa: E402

FAKE_DS_KEY = "sk-test-CANARY-DEEPSEEK-KEY-0123456789"
FAKE_KIMI_KEY = "sk-test-CANARY-MOONSHOT-KEY-9876543210"
FAKE_KIMI_PRODUCT_KEY = "sk-test-CANARY-MOONSHOT-PRODUCT-KEY-555566667777"
FAKE_DB_PW = "CANARY_DB_PASSWORD_abcdef0123456789"
VALID_TEST_DSN = f"postgresql://study_p1_test:{FAKE_DB_PW}@127.0.0.1:55433/study_p1_test"


def _no_network(*args, **kwargs):
    raise AssertionError("network access is forbidden in live_probe offline tests")


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        patches = [
            mock.patch.object(socket, "create_connection", _no_network),
            mock.patch.object(socket.socket, "connect", _no_network),
            mock.patch.object(socket.socket, "connect_ex", _no_network),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class DsnAndPrecheckTests(OfflineTestCase):
    def test_dsn_guard_accepts_only_dedicated_test_db_without_echoing_input(self):
        good = [
            VALID_TEST_DSN,
            "host=127.0.0.1 port=55433 user=study_p1_test dbname=study_p1_test",
            f"postgres://u:{FAKE_DB_PW}@127.0.0.1:5432/custom_test?sslmode=disable",
        ]
        for dsn in good:
            self.assertIsNone(lp.dsn_guard_error(dsn), msg="valid *_test DSN should pass")

        bad = [
            None,
            "",
            "   ",
            f"postgresql://u:{FAKE_DB_PW}@127.0.0.1:55433/study_p1_dev",
            f"postgresql://u:{FAKE_DB_PW}@127.0.0.1:55433/postgres",
            "host=127.0.0.1 dbname=_test",
            "host=127.0.0.1 dbname=test_study",
            "host=127.0.0.1",
            f"not-a-dsn = {FAKE_DB_PW} =",
        ]
        for dsn in bad:
            reason = lp.dsn_guard_error(dsn)
            self.assertIsNotNone(reason, msg=f"should reject {type(dsn).__name__}")
            self.assertIsInstance(reason, str)
            self.assertNotIn(FAKE_DB_PW, reason or "")

    def test_dsn_for_schema_sets_single_schema_search_path_and_rejects_bad_schema(self):
        base = f"{VALID_TEST_DSN}?sslmode=disable&options=-c%20statement_timeout%3D1000"
        schema = "live_probe_0123456789abcdef"
        cloned = lp.dsn_for_schema(base, schema)
        self.assertIsNone(lp.dsn_guard_error(cloned))
        from psycopg.conninfo import conninfo_to_dict

        info = conninfo_to_dict(cloned)
        self.assertEqual(info["dbname"], "study_p1_test")
        self.assertEqual(info["password"], FAKE_DB_PW)
        self.assertEqual(info["sslmode"], "disable")
        self.assertEqual(info["options"], f'-c search_path="{schema}"')
        self.assertNotIn("statement_timeout", info["options"])

        for bad_schema in (
            "public",
            "study_p1_test",
            "live_probe_short",
            "live_probe_0123456789abcdef; DROP TABLE x",
            "live_probe_0123456789ABCDEG",
        ):
            with self.assertRaises(ValueError):
                lp.dsn_for_schema(VALID_TEST_DSN, bad_schema)
        with self.assertRaises(ValueError):
            lp.dsn_for_schema("postgresql://u:p@127.0.0.1/study_p1_dev", schema)

    def _run_main(self, argv, env, deps=None):
        out = io.StringIO()
        err = io.StringIO()
        code = lp.main(argv, env=env, deps=deps, stdout=out, stderr=err)
        raw = out.getvalue()
        report = json.loads(raw) if raw.strip() else None
        return code, report, raw, err.getvalue()

    def test_execute_flag_is_required_before_any_side_effect(self):
        def forbidden_factory(dsn):
            raise AssertionError("store must not be created without --execute")

        deps = lp.ProbeDependencies(store_factory=forbidden_factory)
        env = {"DEEPSEEK_API_KEY": FAKE_DS_KEY, "TEST_DATABASE_URL": VALID_TEST_DSN}
        code, report, raw, err = self._run_main(["--provider", "deepseek"], env, deps)
        self.assertNotEqual(code, 0)
        self.assertEqual(report["ok"], False)
        self.assertEqual(report["error_code"], "execute_flag_required")
        self.assertNotIn(FAKE_DS_KEY, raw + err)
        self.assertNotIn(FAKE_DB_PW, raw + err)

    def test_missing_api_key_exits_directly_with_safe_json(self):
        calls = []

        def forbidden_factory(dsn):
            calls.append(dsn)
            raise AssertionError("store must not be created when API key missing")

        deps = lp.ProbeDependencies(store_factory=forbidden_factory)
        cases = [
            (["--provider", "deepseek", "--execute"], {"TEST_DATABASE_URL": VALID_TEST_DSN}, "DEEPSEEK_API_KEY"),
            (
                ["--provider", "deepseek", "--execute"],
                {"TEST_DATABASE_URL": VALID_TEST_DSN, "DEEPSEEK_API_KEY": "   "},
                "DEEPSEEK_API_KEY",
            ),
        ]
        for argv, env, expected_env in cases:
            code, report, raw, err = self._run_main(argv, dict(env), deps)
            self.assertEqual(code, 2)
            self.assertIs(report["ok"], False)
            self.assertEqual(report["error_code"], "missing_api_key")
            self.assertEqual(report.get("missing_key_env"), expected_env)
            self.assertEqual(calls, [])
            self.assertNotIn(FAKE_DS_KEY, raw + err)
            self.assertNotIn(FAKE_DB_PW, raw + err)
            self.assertEqual(report["attempts"], [])

    def test_kimi_precheck_disabled_or_legacy_key_only_blocks_before_db(self):
        calls = []

        def forbidden_factory(*args, **kwargs):
            calls.append(args)
            raise AssertionError("store must not be created when Kimi Flash unavailable")

        deps = lp.ProbeDependencies(store_factory=forbidden_factory)
        base = {"TEST_DATABASE_URL": VALID_TEST_DSN, "DEEPSEEK_API_KEY": FAKE_DS_KEY}
        blocked_cases = [
            (dict(base)),
            (dict(base, MOONSHOT_API_KEY=FAKE_KIMI_KEY)),
            (dict(base, MOONSHOT_PRODUCT_API_KEY=FAKE_KIMI_PRODUCT_KEY)),
            (dict(base, KIMI_FLASH_API_ENABLED="0", MOONSHOT_PRODUCT_API_KEY=FAKE_KIMI_PRODUCT_KEY)),
            (dict(base, KIMI_FLASH_API_ENABLED="true", MOONSHOT_PRODUCT_API_KEY=FAKE_KIMI_PRODUCT_KEY)),
            (dict(base, KIMI_FLASH_API_ENABLED="yes", MOONSHOT_API_KEY=FAKE_KIMI_KEY)),
        ]
        for env in blocked_cases:
            with self.subTest(env_keys=sorted(env)):
                code, report, raw, err = self._run_main(["--provider", "kimi", "--execute"], dict(env), deps)
                self.assertEqual(code, 2)
                self.assertIs(report["ok"], False)
                self.assertEqual(report["status"], "precheck_failed")
                self.assertEqual(report["error_code"], "kimi_flash_unavailable")
                self.assertEqual(report.get("unavailable_reason"), "flash_api_not_confirmed")
                self.assertEqual(calls, [])
                self.assertNotIn(FAKE_DS_KEY, raw + err)
                self.assertNotIn(FAKE_KIMI_KEY, raw + err)
                self.assertNotIn(FAKE_KIMI_PRODUCT_KEY, raw + err)
                self.assertEqual(report["attempts"], [])

        # Switch explicitly "1" but only legacy key: still blocked before DB with missing product key reason.
        env_legacy = dict(base, KIMI_FLASH_API_ENABLED="1", MOONSHOT_API_KEY=FAKE_KIMI_KEY)
        code, report, raw, err = self._run_main(["--provider", "kimi", "--execute"], env_legacy, deps)
        self.assertEqual(code, 2)
        self.assertEqual(report["error_code"], "kimi_flash_unavailable")
        self.assertEqual(report["unavailable_reason"], "missing_product_api_key")
        self.assertEqual(report["missing_key_env"], "MOONSHOT_PRODUCT_API_KEY")
        self.assertNotIn(FAKE_KIMI_KEY, raw + err)
        self.assertEqual(calls, [])

        # Switch "1" + product key passes Kimi gate and reaches DB guard (no DB touched when DSN invalid).
        env_enabled = {"KIMI_FLASH_API_ENABLED": "1", "MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY}
        code_ok_gate, report_ok_gate, _, _ = self._run_main(
            ["--provider", "kimi", "--execute"], env_enabled, deps
        )
        self.assertEqual(code_ok_gate, 2)
        self.assertEqual(report_ok_gate["error_code"], "database_guard_failed")
        self.assertEqual(calls, [])

    def test_database_guard_never_falls_back_to_database_url(self):
        def forbidden_factory(dsn):
            raise AssertionError("store must not be created for invalid TEST_DATABASE_URL")

        deps = lp.ProbeDependencies(store_factory=forbidden_factory)
        envs = [
            {"DEEPSEEK_API_KEY": FAKE_DS_KEY, "DATABASE_URL": VALID_TEST_DSN},
            {
                "DEEPSEEK_API_KEY": FAKE_DS_KEY,
                "TEST_DATABASE_URL": "postgresql://u:pw@127.0.0.1/study_p1_dev",
                "DATABASE_URL": VALID_TEST_DSN,
            },
            {
                "DEEPSEEK_API_KEY": FAKE_DS_KEY,
                "TEST_DATABASE_URL": f"postgresql://u:{FAKE_DB_PW}@127.0.0.1/postgres",
            },
        ]
        for env in envs:
            code, report, raw, err = self._run_main(["--provider", "deepseek", "--execute"], env, deps)
            self.assertNotEqual(code, 0)
            self.assertIs(report["ok"], False)
            self.assertEqual(report["error_code"], "database_guard_failed")
            self.assertNotIn(FAKE_DB_PW, raw + err)
            self.assertNotIn(FAKE_DS_KEY, raw + err)
            self.assertNotIn("postgresql://", raw + err)

    def test_env_tier_validation_and_argparse_never_echo_offending_value(self):
        env = {
            "DEEPSEEK_API_KEY": FAKE_DS_KEY,
            "TEST_DATABASE_URL": VALID_TEST_DSN,
            "LEARNING_DEEPSEEK_TIER": "super-offpeak-bad",
        }
        code, report, raw, err = self._run_main(["--provider", "deepseek", "--execute"], env)
        self.assertNotEqual(code, 0)
        self.assertEqual(report["error_code"], "invalid_config")
        self.assertNotIn("super-offpeak-bad", raw + err)

        canary = "sk-live-CANARY-ARG-VALUE-99999999"
        code, report, raw, err = self._run_main(["--provider", canary, "--execute"], dict(env))
        self.assertEqual(code, 2)
        self.assertEqual(report["error_code"], "invalid_arguments")
        self.assertNotIn(canary, raw + err)

    def test_output_existing_path_refused_before_run_and_never_overwritten(self):
        def forbidden_factory(dsn):
            raise AssertionError("store must not run when --output already exists")

        deps = lp.ProbeDependencies(store_factory=forbidden_factory)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "existing-report.json"
            target.write_text("SENTINEL_ORIGINAL_CONTENT", encoding="utf-8")
            env = {"DEEPSEEK_API_KEY": FAKE_DS_KEY, "TEST_DATABASE_URL": VALID_TEST_DSN}
            code, report, raw, err = self._run_main(
                ["--provider", "deepseek", "--execute", "--output", str(target)], env, deps
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(report["error_code"], "output_precheck_failed")
            self.assertEqual(target.read_text(encoding="utf-8"), "SENTINEL_ORIGINAL_CONTENT")
            self.assertNotIn(str(target), raw + err)


class PublicDirectionTests(OfflineTestCase):
    def test_all_frozen_p1_prompts_resolve_expected_direction(self):
        from learning import k1

        for raw in k1._K1_RAW:
            expected = k1.expected_direction(raw["before"], raw["after"])
            self.assertEqual(lp.resolve_direction_from_public(raw["prompt"]), expected)
        for item in k1.CATALOG:
            self.assertIn(lp.resolve_direction_from_public(item["prompt"]), ("up", "down"))

    def test_custom_public_prompts_and_ambiguity_and_trap_dict(self):
        self.assertEqual(lp.resolve_direction_from_public("题面：概率从 12.5% 升到 25%。损失怎样变？"), "down")
        self.assertEqual(lp.resolve_direction_from_public("题面：概率从 80％ 降到 45％。"), "up")
        self.assertEqual(lp.resolve_direction_from_public("目标概率从 30% 变成 60%，其他无关数字 5%"), "down")
        self.assertIsNone(lp.resolve_direction_from_public("从 20% 到 20%"))
        self.assertIsNone(lp.resolve_direction_from_public("从 0% 到 120%"))
        self.assertIsNone(lp.resolve_direction_from_public("没有数字的题面"))
        self.assertIsNone(lp.resolve_direction_from_public(""))

        class TrapDict(dict):
            def get(self, key, *args):
                if key == "private_spec":
                    raise AssertionError("private_spec must never be read")
                return super().get(key, *args)

        trap = TrapDict(private_spec={"expected_direction": "up", "before": 0.1, "after": 0.2}, prompt="x")
        self.assertIsNone(lp.resolve_direction_from_public(trap))

    def test_conflict_between_prompt_and_frozen_catalog_refuses_direction(self):
        from learning import k1

        fake_raw = [
            {"key": "x", "target": "测试", "before": 0.8, "after": 0.2, "prompt": "概率从 20% 变成 40%。"}
        ]
        with mock.patch.object(k1, "_K1_RAW", fake_raw):
            detail = lp.resolve_public_direction_detail("概率从 20% 变成 40%。")
            self.assertIsNone(detail["direction"])
            self.assertEqual(detail["source"], "conflict")

    def test_fixed_reasoning_is_chinese_correct_and_free_of_gold_labels(self):
        reasons = lp.FIXED_REASON_BY_DIRECTION
        self.assertEqual(set(reasons), {"up", "down"})
        for key, text in reasons.items():
            self.assertIsInstance(text, str)
            self.assertGreaterEqual(len(text), 24)
            self.assertIn("概率", text)
            self.assertIn("ln", text)
            self.assertIn("目标词本身", text)
            self.assertNotIn("met", text)
            self.assertNotIn("unmet", text)
            self.assertNotIn("gold", text.lower())
        self.assertIn("上升", reasons["up"])
        self.assertIn("下降", reasons["up"])
        self.assertIn("下降", reasons["down"])
        self.assertIn("上升", reasons["down"])


class LedgerSummaryTests(OfflineTestCase):
    def test_attempt_entry_projects_only_safe_fields_and_flags_pending(self):
        canary_text = "CANARY_学习正文绝不出现在报告_9f8e"
        row = {
            "attempt_id": "at-001",
            "logical_id": "lg-001",
            "user_id": "u_test1",
            "provider": "deepseek",
            "purpose": "k1_assessment",
            "request_model": "deepseek-flash",
            "response_model": "deepseek-flash-2026",
            "response_id": "chatcmpl-abc123",
            "status": "succeeded",
            "error_code": None,
            "http_status": 200,
            "created_at": "2026-12-24T02:03:04.123456+00:00",
            "finished_at": "2026-12-24T02:03:05.123456Z",
            "latency_ms": 1000,
            "price_version": "2026-12-23",
            "price_tier": "peak",
            "prompt_tokens": 100,
            "uncached_tokens": 80,
            "cache_read_tokens": 20,
            "cache_write_tokens": 0,
            "completion_tokens": 30,
            "total_tokens": 130,
            "reasoning_tokens": None,
            "safety_tokens": None,
            "cost_uncached_nano": 160000,
            "cost_cache_read_nano": 800,
            "cost_cache_write_nano": 0,
            "cost_output_nano": 240000,
            "total_cost_nano": 400800,
            "extra_prompt_dump": canary_text,
            "messages": [{"role": "user", "content": canary_text}],
        }
        entry = lp.build_attempt_entry(row)
        serialized = json.dumps(entry, ensure_ascii=False)
        self.assertNotIn(canary_text, serialized)
        self.assertNotIn("extra_prompt_dump", serialized)
        self.assertNotIn("messages", serialized)
        self.assertEqual(entry["provider"], "deepseek")
        self.assertEqual(entry["model_version"], "deepseek-flash-2026")
        self.assertEqual(entry["response_model"], "deepseek-flash-2026")
        self.assertEqual(entry["latency_ms"], 1000)
        self.assertEqual(entry["response_id"], "chatcmpl-abc123")
        self.assertTrue(entry["created_at"].endswith("Z"))
        self.assertTrue(entry["finished_at"].endswith("Z"))
        self.assertEqual(entry["prompt_tokens"], 100)
        self.assertEqual(entry["cache_read_tokens"], 20)
        self.assertIsNone(entry["reasoning_tokens"])
        self.assertEqual(entry["price_tier"], "peak")
        self.assertEqual(entry["price_version"], "2026-12-23")
        self.assertEqual(entry["estimated_cost_nano"], 400800)
        self.assertEqual(entry["total_cost_nano"], 400800)
        self.assertEqual(entry["status"], "succeeded")
        self.assertIs(entry["cost_unknown"], False)
        self.assertIs(entry["pending_review"], False)

        # Hostile free-text in enum/label columns is dropped, not echoed.
        bad_row = dict(row, response_model=f"model {canary_text}", error_code=f"sk-{FAKE_DS_KEY}")
        bad_entry = lp.build_attempt_entry(bad_row)
        self.assertIsNone(bad_entry["response_model"])
        self.assertIsNone(bad_entry["error_code"])
        self.assertNotIn(canary_text, json.dumps(bad_entry, ensure_ascii=False))

    def test_failed_and_in_flight_entries_mark_pending_and_never_zero_cost(self):
        base = {
            "attempt_id": "at-x", "logical_id": "lg-x", "user_id": "u1", "provider": "kimi",
            "purpose": "k1_tutor", "request_model": "kimi-k3.1-pro", "created_at": "2026-12-24T00:00:00Z",
            "price_version": "2026-12-23", "price_tier": "5m",
            "prompt_tokens": None, "uncached_tokens": None, "cache_read_tokens": None, "cache_write_tokens": None,
            "completion_tokens": None, "total_tokens": None, "reasoning_tokens": None, "safety_tokens": None,
            "cost_uncached_nano": None, "cost_cache_read_nano": None, "cost_cache_write_nano": None,
            "cost_output_nano": None, "total_cost_nano": None,
        }
        e_failed = lp.build_attempt_entry(dict(base, status="failed", error_code="missing_usage", latency_ms=500))
        e_flight = lp.build_attempt_entry(dict(base, attempt_id="at-y", status="in_flight", latency_ms=None))
        self.assertIsNone(e_failed["total_cost_nano"])
        self.assertIsNone(e_failed["estimated_cost_nano"])
        self.assertIs(e_failed["cost_unknown"], True)
        self.assertIs(e_failed["pending_review"], True)
        self.assertIn("cost_unknown", e_failed["pending_reasons"])
        self.assertIs(e_flight["in_flight"], True)
        self.assertIs(e_flight["pending_review"], True)
        self.assertIn("in_flight", e_flight["pending_reasons"])

        s = lp.summarize_attempt_entries([e_failed, e_flight])
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["unknown_count"], 2)
        self.assertEqual(s["in_flight_count"], 1)
        self.assertEqual(s["total_cost_nano"], 0)
        self.assertEqual(s["estimated_cost_nano"], 0)
        self.assertEqual(s["pending_review_count"], 2)

    def test_real_gateway_ledger_rows_match_summaries_costs_and_crosscheck(self):
        from llm_gateway import Gateway, HttpResponse, MissingUsageError, ProviderHTTPError, SQLiteLedger

        ds_usage = {
            "prompt_tokens": 1000,
            "prompt_cache_hit_tokens": 400,
            "prompt_cache_miss_tokens": 600,
            "completion_tokens": 100,
            "total_tokens": 1100,
            "completion_tokens_details": {"reasoning_tokens": 60},
        }
        km_usage = {
            "prompt_tokens": 1000,
            "completion_tokens": 100,
            "total_tokens": 1100,
            "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 200},
            "completion_tokens_details": {"reasoning_tokens": 30},
        }

        sent_reqs = []

        def fake_transport(req):
            sent_reqs.append(req)
            if "deepseek" in req.url:
                if "MISS_USAGE_TRIGGER" in str(req.payload.get("messages")):
                    return HttpResponse(200, {"id": "ds-nousage", "model": "deepseek-flash", "choices": []})
                if "HTTP500_TRIGGER" in str(req.payload.get("messages")):
                    return HttpResponse(
                        500,
                        {"id": "ds-err500", "model": "deepseek-flash", "usage": ds_usage, "error": "CANARY_RAW_ERR_BODY"},
                    )
                return HttpResponse(200, {"id": "ds-resp-1", "model": "deepseek-flash-vX", "usage": ds_usage, "choices": []})
            return HttpResponse(200, {"id": "km-resp-1", "model": "kimi-k3.2-flash-vY", "usage": km_usage, "choices": []})

        env = {
            "DEEPSEEK_API_KEY": FAKE_DS_KEY,
            "MOONSHOT_PRODUCT_API_KEY": FAKE_KIMI_PRODUCT_KEY,
            "KIMI_FLASH_API_ENABLED": "1",
            "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
        }
        ledger = SQLiteLedger(":memory:")
        gw = Gateway(ledger=ledger, transport=fake_transport, env=env)
        self.addCleanup(gw.close)

        r1 = gw.chat(
            user_id="u1", provider="deepseek", purpose="k1_assessment", logical_id="lg-1", attempt_id="at-ds1",
            messages=[{"role": "user", "content": "hello"}], tier="peak",
        )
        self.assertEqual(r1.costs.total_cost_nano, 2_016_000)
        r2 = gw.chat(
            user_id="u1", provider="kimi", purpose="k1_tutor", logical_id="lg-2", attempt_id="at-km1",
            messages=[{"role": "user", "content": "hello"}], cache_ttl="5m",
        )
        self.assertIsNone(r2.costs)
        self.assertIsNone(r2.total_cost_nano)
        self.assertEqual(r2.price_version, KIMI_FLASH_PRICE_VERSION)
        r3 = gw.chat(
            user_id="u2", provider="kimi", purpose="k1_tutor", logical_id="lg-3", attempt_id="at-km2",
            messages=[{"role": "user", "content": "hello"}], cache_ttl="1h",
        )
        self.assertIsNone(r3.costs)
        self.assertIsNone(r3.total_cost_nano)
        for req in sent_reqs:
            if "moonshot" in req.url:
                self.assertEqual(req.payload["model"], "kimi-k3.2-flash")
                self.assertEqual(req.headers["Authorization"], f"Bearer {FAKE_KIMI_PRODUCT_KEY}")
        with self.assertRaises(ProviderHTTPError):
            gw.chat(
                user_id="u1", provider="deepseek", purpose="k1_assessment", logical_id="lg-4", attempt_id="at-ds2",
                messages=[{"role": "user", "content": "HTTP500_TRIGGER"}], tier="peak",
            )
        with self.assertRaises(MissingUsageError):
            gw.chat(
                user_id="u2", provider="deepseek", purpose="k1_tutor", logical_id="lg-5", attempt_id="at-ds3",
                messages=[{"role": "user", "content": "MISS_USAGE_TRIGGER"}], tier="offpeak",
            )

        rows = ledger.get_user_attempts("u1") + ledger.get_user_attempts("u2")
        self.assertEqual(len(rows), 5)
        rows_sorted = sorted(rows, key=lambda r: (r["created_at"], r["attempt_id"]))
        entries = [lp.build_attempt_entry(r) for r in rows_sorted]
        summaries = lp.build_summaries(entries)

        # DeepSeek priced rows (at-ds1, at-ds2) keep exact costs; Kimi Flash rows record usage with NULL cost.
        u1_sum = summaries["by_user"]["u1"]
        self.assertEqual(u1_sum["calls"], 3)
        self.assertEqual(u1_sum["total_cost_nano"], 2_016_000 + 2_016_000)
        self.assertEqual(u1_sum["unknown_count"], 1)
        self.assertEqual(summaries["by_user"]["u2"]["unknown_count"], 2)
        self.assertEqual(summaries["by_user"]["u2"]["total_cost_nano"], 0)
        self.assertEqual(summaries["overall"]["calls"], 5)
        self.assertEqual(summaries["overall"]["unknown_count"], 3)
        self.assertEqual(summaries["overall"]["total_cost_nano"], 2_016_000 * 2)
        self.assertEqual(sum(1 for e in entries if e["cost_unknown"]), 3)
        # reasoning_tokens must NOT be added again on top of completion_tokens; unpriced Flash still sums tokens
        self.assertEqual(summaries["overall"]["completion_tokens"], 400)
        self.assertEqual(summaries["overall"]["total_tokens"], 4400)
        self.assertEqual(summaries["overall"]["prompt_tokens"], 4000)

        cross = lp.crosscheck_with_ledger_api(ledger, "u1", summaries)
        self.assertIs(cross["checked"], True)
        self.assertEqual(cross["mismatches"], [])
        self.assertIs(cross["matches"], True)
        self.assertEqual(lp.summary_additivity_problems(summaries), [])

        serialized = json.dumps({"entries": entries, "summaries": summaries}, ensure_ascii=False)
        self.assertNotIn("CANARY_RAW_ERR_BODY", serialized)
        self.assertNotIn(FAKE_DS_KEY, serialized)
        self.assertNotIn(FAKE_KIMI_PRODUCT_KEY, serialized)
        self.assertNotIn("hello", serialized)

    def test_crosscheck_detects_ledger_discrepancy(self):
        class FakeLedgerApi:
            def get_user_summary(self, user_id, *a, **kw):
                return dict(self_summary, total_cost_nano=123, user_id=user_id)

            def get_user_provider_summary(self, user_id, *a, **kw):
                return {prov: dict(s, user_id=user_id, provider=prov) for prov, s in self_by_prov.items()}

            def get_platform_provider_summary(self, *a, **kw):
                return {prov: dict(s, provider=prov) for prov, s in self_by_prov.items()}

        entries = [
            lp.build_attempt_entry(
                {
                    "attempt_id": "a1", "logical_id": "l1", "user_id": "u1", "provider": "deepseek",
                    "status": "succeeded", "total_cost_nano": 500, "cost_uncached_nano": 500,
                    "cost_cache_read_nano": 0, "cost_cache_write_nano": 0, "cost_output_nano": 0,
                    "prompt_tokens": 5, "uncached_tokens": 5, "cache_read_tokens": 0, "cache_write_tokens": 0,
                    "completion_tokens": 2, "total_tokens": 7, "reasoning_tokens": None, "safety_tokens": None,
                }
            )
        ]
        summaries = lp.build_summaries(entries)
        self_summary = summaries["by_user"]["u1"]
        self_by_prov = summaries["by_provider"]
        cross = lp.crosscheck_with_ledger_api(FakeLedgerApi(), "u1", summaries)
        self.assertIs(cross["matches"], False)
        self.assertTrue(any("total_cost_nano" in m for m in cross["mismatches"]))


class RedactionAndOutputTests(OfflineTestCase):
    def test_redact_text_removes_keys_tokens_passwords_and_dsn_userinfo(self):
        secrets_list = [FAKE_DS_KEY, "tok_user_secret_1234567890", FAKE_DB_PW]
        text = (
            f"Bearer tok_user_secret_1234567890 password={FAKE_DB_PW} "
            f"postgresql://u:{FAKE_DB_PW}@127.0.0.1/db "
            f"postgresql://u:{urllib.parse.quote(FAKE_DB_PW, safe='')}@h/db "
            f"key={FAKE_DS_KEY} jwt=eyJhbGciOiJIUzI1NiIs.abcdef123456.signaturepart"
        )
        cleaned = lp.redact_text(text, secrets_list)
        for s in secrets_list:
            self.assertNotIn(s, cleaned)
        self.assertNotIn("CANARY_DB_PASSWORD", cleaned)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIs", cleaned)
        self.assertIn("***", cleaned)

    def test_report_safety_gate_blocks_forbidden_keys_and_secret_values(self):
        clean = {
            "ok": True,
            "provider": "deepseek",
            "prompt_tokens": 10,
            "summary": {"total_cost_nano": 123, "estimated_cost_cny": "0.000000123"},
        }
        self.assertEqual(lp.report_safety_problems(clean, [FAKE_DS_KEY]), [])

        bad_key = {"ok": True, "nested": [{"private_spec": {"x": 1}}]}
        self.assertIn("forbidden_key", lp.report_safety_problems(bad_key, []))
        bad_text_key = {"prompt": "公开题面正文也不能进报告"}
        self.assertIn("forbidden_key", lp.report_safety_problems(bad_text_key, []))
        bad_secret = {"note": f"leaked {FAKE_DS_KEY} here"}
        problems = lp.report_safety_problems(bad_secret, [FAKE_DS_KEY])
        self.assertIn("secret_leak", problems)
        joined = json.dumps(problems)
        self.assertNotIn(FAKE_DS_KEY, joined)

    def test_sanitize_report_redacts_or_replaces_with_minimal_safe_report(self):
        dirty = {
            "ok": True,
            "provider": "deepseek",
            "note": f"api key was {FAKE_DS_KEY} and password={FAKE_DB_PW}",
            "attempts": [],
        }
        clean = lp.sanitize_report(dirty, [FAKE_DS_KEY, FAKE_DB_PW])
        serialized = json.dumps(clean, ensure_ascii=False)
        self.assertNotIn(FAKE_DS_KEY, serialized)
        self.assertNotIn(FAKE_DB_PW, serialized)
        self.assertEqual(lp.report_safety_problems(clean, [FAKE_DS_KEY, FAKE_DB_PW]), [])

        evil = {"ok": True, "private_spec": {"expected_direction": "up", "text": FAKE_DS_KEY}}
        replaced = lp.sanitize_report(evil, [FAKE_DS_KEY])
        self.assertNotIn("private_spec", json.dumps(replaced))
        self.assertIs(replaced["ok"], False)
        self.assertEqual(replaced["error_code"], "report_safety_blocked")

    def test_write_report_json_non_overwrite_0600_and_nan_guard(self):
        import stat

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "report.json"
            report = {"ok": True, "attempts": [], "provider": "kimi"}
            lp.write_report_json(report, output=str(p))
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), report)
            mode = stat.S_IMODE(p.stat().st_mode)
            self.assertEqual(mode, 0o600)
            original = p.read_text(encoding="utf-8")
            with self.assertRaises(FileExistsError):
                lp.write_report_json({"ok": False}, output=str(p))
            self.assertEqual(p.read_text(encoding="utf-8"), original)

            nan_path = Path(tmp) / "nan.json"
            with self.assertRaises(ValueError):
                lp.write_report_json({"bad": float("nan")}, output=str(nan_path))
            self.assertFalse(nan_path.exists())

        out = io.StringIO()
        lp.write_report_json({"ok": True}, output=None, stdout=out)
        self.assertEqual(json.loads(out.getvalue()), {"ok": True})

        import io as _io

        raw_buf = _io.BytesIO()
        ascii_stream = _io.TextIOWrapper(raw_buf, encoding="ascii", errors="strict")
        lp.write_report_json({"note": "中文估算说明"}, output=None, stdout=ascii_stream)
        self.assertEqual(json.loads(raw_buf.getvalue().decode("ascii")), {"note": "中文估算说明"})

    def test_build_worker_env_pins_live_schema_dsn_and_isolates_other_provider_key(self):
        schema_dsn = lp.dsn_for_schema(VALID_TEST_DSN, "live_probe_aaaaaaaaaaaaaaaa")
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp/fakehome",
            "DEEPSEEK_API_KEY": FAKE_DS_KEY,
            "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
            "DATABASE_URL": "postgresql://u:pw@127.0.0.1/study_p1_dev",
            "PGPASSWORD": "ambient-pg-password",
            "PGOPTIONS": "-c search_path=public",
            "SOME_OTHER_SECRET": "should-not-propagate-12345",
        }
        wenv = lp.build_worker_env(env, schema_dsn, "deepseek", "offpeak", "5m")
        self.assertEqual(wenv["DATABASE_URL"], schema_dsn)
        self.assertEqual(wenv["LEARNING_MODE"], "live")
        self.assertEqual(wenv["LEARNING_PROVIDER"], "deepseek")
        self.assertEqual(wenv["LEARNING_DEEPSEEK_TIER"], "offpeak")
        self.assertEqual(wenv["LEARNING_KIMI_CACHE_TTL"], "5m")
        self.assertEqual(wenv["DEEPSEEK_API_KEY"], FAKE_DS_KEY)
        self.assertNotIn("MOONSHOT_API_KEY", wenv)
        self.assertNotIn("PGPASSWORD", wenv)
        self.assertNotIn("PGOPTIONS", wenv)
        self.assertNotIn("SOME_OTHER_SECRET", wenv)

        # Legacy MOONSHOT_API_KEY alone cannot build a Kimi worker env.
        with self.assertRaises(ValueError):
            lp.build_worker_env(env, schema_dsn, "kimi", "peak", "1h")

        env_km_ok = dict(env, KIMI_FLASH_API_ENABLED="1", MOONSHOT_PRODUCT_API_KEY=FAKE_KIMI_PRODUCT_KEY)
        wenv_km = lp.build_worker_env(env_km_ok, schema_dsn, "kimi", "peak", "1h")
        self.assertNotIn("MOONSHOT_API_KEY", wenv_km)
        self.assertNotIn(FAKE_KIMI_KEY, json.dumps(wenv_km))
        self.assertEqual(wenv_km["MOONSHOT_PRODUCT_API_KEY"], FAKE_KIMI_PRODUCT_KEY)
        self.assertEqual(wenv_km["KIMI_FLASH_API_ENABLED"], "1")
        self.assertNotIn("DEEPSEEK_API_KEY", wenv_km)
        self.assertEqual(wenv_km["LEARNING_PROVIDER"], "kimi")
        self.assertEqual(wenv_km["LEARNING_KIMI_CACHE_TTL"], "1h")
        # DeepSeek worker env also never carries Kimi product key or switch requirement.
        self.assertNotIn("MOONSHOT_PRODUCT_API_KEY", wenv)


CANARY_PROMPT = "CANARY_PROMPT_BODY_不应进报告_退款记录中，目标词为「到账」。它的概率从 15% 升到 55%。损失怎样变化？写下你的理由。"
CANARY_MESSAGE = "CANARY_SNAPSHOT_MESSAGE_BODY_不得出现在报告"
USER_TOKEN = "tok_CANARY_LOCAL_USER_TOKEN_abcdef0123456789"
USER_ID = "u_liveprobe001"


def make_fake_ledger_row(aid, provider, tier, *, user_id=USER_ID, seq=0, status="succeeded", cost_unknown=False):
    from llm_gateway.pricing import (
        KIMI_FLASH_PRICE_VERSION,
        PRICE_VERSION,
        parse_deepseek_usage,
        parse_kimi_flash_usage,
    )

    if provider == "deepseek":
        u = {
            "prompt_tokens": 200,
            "prompt_cache_hit_tokens": 50,
            "prompt_cache_miss_tokens": 150,
            "completion_tokens": 40,
            "total_tokens": 240,
            "completion_tokens_details": {"reasoning_tokens": 10},
        }
        usage, costs = parse_deepseek_usage(u, tier)
        req_model, resp_model = "deepseek-flash", "deepseek-flash-20261224"
        pv = PRICE_VERSION
    else:
        u = {
            "prompt_tokens": 200,
            "completion_tokens": 40,
            "total_tokens": 240,
            "prompt_tokens_details": {"cached_tokens": 50, "cache_write_tokens": 30},
            "completion_tokens_details": {"reasoning_tokens": 10},
        }
        usage, costs = parse_kimi_flash_usage(u, tier)
        req_model, resp_model = "kimi-k3.2-flash", "kimi-k3.2-flash"
        pv = KIMI_FLASH_PRICE_VERSION

    row = dict(usage.as_dict())
    cost_cols = (
        "cost_uncached_nano", "cost_cache_read_nano", "cost_cache_write_nano",
        "cost_output_nano", "total_cost_nano",
    )
    if costs is not None:
        row.update(costs.as_dict())
    else:
        for col in cost_cols:
            row[col] = None
    created = datetime(2026, 12, 24, 1, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seq)
    row.update(
        {
            "attempt_id": aid,
            "logical_id": f"lg-{aid}",
            "user_id": user_id,
            "provider": provider,
            "purpose": "k1_assessment" if seq % 2 else "k1_tutor",
            "request_model": req_model,
            "response_model": resp_model,
            "response_id": f"resp-{aid}",
            "status": status,
            "error_code": None,
            "http_status": 200,
            "created_at": created,
            "finished_at": created + timedelta(milliseconds=120),
            "latency_ms": 120,
            "price_version": pv,
            "price_tier": tier,
        }
    )
    if cost_unknown:
        for k in (
            "prompt_tokens", "uncached_tokens", "cache_read_tokens", "cache_write_tokens",
            "completion_tokens", "total_tokens", "reasoning_tokens", "safety_tokens",
            "cost_uncached_nano", "cost_cache_read_nano", "cost_cache_write_nano",
            "cost_output_nano", "total_cost_nano",
        ):
            row[k] = None
        row["status"] = "failed"
        row["error_code"] = "timeout"
        row["http_status"] = None
        row["finished_at"] = created + timedelta(milliseconds=120)
    return row


class _Resp:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self._data = data

    def json(self):
        return copy.deepcopy(self._data)


class FakeStore:
    def __init__(self, timeline, *, db_trigger=True, crosscheck_ok=True, fail_setup=None, raise_on_read_ledger=None):
        self.timeline = timeline
        self.base_dsn = None
        self.schema_name = None
        self.db_trigger = db_trigger
        self.crosscheck_ok = crosscheck_ok
        self.fail_setup = fail_setup
        self.raise_on_read_ledger = raise_on_read_ledger
        self.ledger_rows = []
        self.dropped = []
        self.count_script = []
        self.api = None
        self.goal_mode_override = None
        self.output_file_to_check = None
        self.output_existed_at_drop = None
        self.custom_items = None

    def setup_schema(self):
        self.timeline.append("setup_schema")
        if self.fail_setup is not None:
            raise self.fail_setup
        return {
            "applied": ["001_learning.sql", "002_ledger.sql"],
            "skipped": [],
            "db_budget_trigger_installed": self.db_trigger,
        }

    def create_identity(self):
        self.timeline.append("create_identity")
        return USER_ID, USER_TOKEN

    def ledger_count(self):
        if self.count_script:
            return self.count_script.pop(0)
        return len(self.ledger_rows)

    def read_ledger_rows(self):
        if self.raise_on_read_ledger is not None:
            raise self.raise_on_read_ledger
        return [dict(r) for r in self.ledger_rows]

    def crosscheck_user_ledger(self, user_id, summaries):
        add = lp.summary_additivity_problems(summaries)
        ok = self.crosscheck_ok and not add
        return {
            "checked": True,
            "matches": ok,
            "mismatches": [] if self.crosscheck_ok else ["simulated_mismatch"],
            "additivity_problems": add,
        }

    def read_learning_db_evidence(self, goal_id):
        api = self.api
        assessments = []
        if api is not None and api.assessed_attempt:
            if self.custom_items is not None:
                items_val = self.custom_items
            else:
                items_val = [
                    {"id": "direction", "result": "met"},
                    {"id": "reason", "result": api.reason_result},
                ]
            assessments.append(
                {
                    "mode": self.mode_for_db(),
                    "classification": "assisted" if api.help_exposures else "independent",
                    "valid": True,
                    "items": items_val,
                }
            )
        live_cfg = None
        if api is not None and getattr(api, "frozen_cfg", None) is not None:
            live_cfg = dict(api.frozen_cfg)
            live_cfg["hold_reason"] = None
        return {
            "ok": True,
            "goal_mode": self.goal_mode_override or (api.mode if api is not None else None),
            "learning_attempt_rows": api.learning_attempts_rows_count if api else 0,
            "submit_event_rows": sum(1 for e in (api.events_log if api else []) if e.get("type") == "submit"),
            "help_exposure_rows": api.help_exposures if api else 0,
            "assessments": assessments,
            "live_config": live_cfg,
        }

    def mode_for_db(self):
        return self.goal_mode_override or (self.api.mode if self.api else "live")

    def drop_schema(self):
        self.timeline.append("drop_schema")
        self.dropped.append(self.schema_name)
        if self.output_file_to_check is not None:
            self.output_existed_at_drop = os.path.exists(self.output_file_to_check)
        return True


class FakeApiClient:
    def __init__(self, schema_dsn, *, store, timeline, mode="live", initial_has_task=True,
                 reason_result="met", switch_task_after_submit=True, ask_action="assess"):
        self.schema_dsn = schema_dsn
        self.store = store
        self.timeline = timeline
        self.mode = mode
        self.initial_has_task = initial_has_task
        self.reason_result = reason_result
        self.switch_task_after_submit = switch_task_after_submit
        self.ask_action = ask_action
        self.goal_id = None
        self.revision = 0
        self.current_task = None
        self.runs = {}
        self._run_seq = 0
        self._task_seq = 0
        self.sent_requests = []
        self.events_log = []
        self.draft_bodies = []
        self.help_exposures = 0
        self.latest_attempt = None
        self.progress_state = None
        self.learning_attempts_rows_count = 0
        self.assessed_attempt = False
        self.closed = False
        self.goal_text_received = None
        self.raise_on_submit = None
        store.api = self

    def _make_task(self, kind="assessment"):
        self._task_seq += 1
        tid = f"t_{self._task_seq}"
        if kind == "assessment":
            prompt = CANARY_PROMPT
            controls = ["direction", "text", "help", "submit"]
        else:
            prompt = "导师讲解：交叉熵损失与目标词概率反向变化，请理解概念。"
            controls = []
        return {
            "id": tid, "task_id": tid, "version": 1, "task_version": 1, "kind": kind,
            "prompt": prompt, "controls": controls,
            "mode": self.mode, "help_state": "none", "helps": [], "draft_revision": 0, "draft": "",
        }

    def _new_run(self, kind, body):
        self._run_seq += 1
        rid = f"r_{self._run_seq}"
        self.runs[rid] = {"run_id": rid, "goal_id": self.goal_id, "kind": kind, "status": "received",
                          "body": copy.deepcopy(body), "committed_revision": None}
        return rid

    def post(self, path, json=None, headers=None):
        self.sent_requests.append(("POST", path, copy.deepcopy(json)))
        if headers != {"Authorization": f"Bearer {USER_TOKEN}"}:
            return _Resp(401, {"detail": "unauthenticated"})
        if path == "/v1/goals":
            self.goal_text_received = json.get("text")
            self.frozen_cfg = {
                "provider": os.environ.get("LEARNING_PROVIDER"),
                "deepseek_tier": os.environ.get("LEARNING_DEEPSEEK_TIER"),
                "kimi_cache_ttl": os.environ.get("LEARNING_KIMI_CACHE_TTL"),
            }
            self.goal_id = "g_liveprobe1"
            self.revision = 1
            rid = self._new_run("goal_create", json)
            return _Resp(202, {"goal_id": self.goal_id, "run_id": rid, "revision": 1})
        if self.goal_id and path == f"/v1/goals/{self.goal_id}/events":
            if json.get("type") == "submit" and self.raise_on_submit is not None:
                raise self.raise_on_submit
            if json.get("expected_learning_revision") != self.revision:
                return _Resp(409, {"detail": "revision_conflict"})
            if json.get("type") == "submit":
                if (
                    self.current_task is None
                    or self.current_task["id"] != json.get("task_id")
                    or self.current_task["version"] != json.get("task_version")
                ):
                    return _Resp(409, {"detail": "task_not_current"})
                if self.current_task["kind"] != "assessment":
                    return _Resp(409, {"detail": "task_not_assessable"})
            self.revision += 1
            etype = json["type"]
            rid = self._new_run(etype, json)
            self.events_log.append(copy.deepcopy(json))
            return _Resp(202, {"run_id": rid, "revision": self.revision})
        return _Resp(404, {"detail": "not_found"})

    def get(self, path, headers=None):
        if headers != {"Authorization": f"Bearer {USER_TOKEN}"}:
            return _Resp(401, {"detail": "unauthenticated"})
        if self.goal_id and path.startswith(f"/v1/goals/{self.goal_id}/runs/"):
            rid = path.rsplit("/", 1)[-1]
            run = self.runs.get(rid)
            if run is None:
                return _Resp(404, {"detail": "not_found"})
            return _Resp(
                200,
                {
                    "run_id": rid, "goal_id": self.goal_id, "kind": run["kind"], "status": run["status"],
                    "retryable": False, "committed_revision": run["committed_revision"],
                    "committed_version": run["committed_revision"], "mode": self.mode,
                },
            )
        if self.goal_id and path == f"/v1/goals/{self.goal_id}":
            pending = [
                {"run_id": r["run_id"], "status": r["status"], "kind": r["kind"]}
                for r in self.runs.values() if r["status"] in ("received", "running")
            ]
            progress = (
                [{"skill": "K1", "state": self.progress_state, "basis": [self.latest_attempt["attempt_id"]]}]
                if self.latest_attempt else []
            )
            return _Resp(
                200,
                {
                    "goal_id": self.goal_id, "revision": self.revision, "goal": self.goal_text_received or "",
                    "status": "active", "mode": self.mode,
                    "current_task": copy.deepcopy(self.current_task),
                    "latest_attempt": copy.deepcopy(self.latest_attempt),
                    "progress": progress, "message": CANARY_MESSAGE, "pending_runs": pending,
                    "resume_task_id": None, "retryable_run": None,
                },
            )
        return _Resp(404, {"detail": "not_found"})

    def put(self, path, json=None, headers=None):
        self.sent_requests.append(("PUT", path, copy.deepcopy(json)))
        if headers != {"Authorization": f"Bearer {USER_TOKEN}"}:
            return _Resp(401, {"detail": "unauthenticated"})
        if self.goal_id and self.current_task and path.endswith("/draft"):
            self.draft_bodies.append(copy.deepcopy(json))
            self.current_task["draft_revision"] = int(json["draft_revision"]) + 1
            return _Resp(
                200,
                {
                    "draft_revision": self.current_task["draft_revision"],
                    "task_version": self.current_task["version"],
                    "task_id": self.current_task["id"], "goal_id": self.goal_id,
                },
            )
        return _Resp(404, {"detail": "not_found"})

    def close(self):
        if not self.closed:
            self.closed = True
            self.timeline.append("client_closed")


class FakeWorker:
    def __init__(self, store, *, never_commit=False, worker_returncode=0, extra_rows_per_run=0):
        self.store = store
        self.never_commit = never_commit
        self.worker_returncode = worker_returncode
        self.extra_rows_per_run = extra_rows_per_run
        self.observations = []
        self._seq = 0

    def __call__(self, env, timeout_s):
        self.observations.append(
            {
                "DATABASE_URL": env.get("DATABASE_URL"),
                "LEARNING_MODE": env.get("LEARNING_MODE"),
                "LEARNING_PROVIDER": env.get("LEARNING_PROVIDER"),
                "LEARNING_DEEPSEEK_TIER": env.get("LEARNING_DEEPSEEK_TIER"),
                "LEARNING_KIMI_CACHE_TTL": env.get("LEARNING_KIMI_CACHE_TTL"),
                "has_ds_key": "DEEPSEEK_API_KEY" in env,
                "has_kimi_key": "MOONSHOT_API_KEY" in env,
                "has_kimi_product_key": "MOONSHOT_PRODUCT_API_KEY" in env,
                "kimi_switch": env.get("KIMI_FLASH_API_ENABLED"),
            }
        )
        api = self.store.api
        provider = env.get("LEARNING_PROVIDER")
        tier = env.get("LEARNING_DEEPSEEK_TIER") if provider == "deepseek" else env.get("LEARNING_KIMI_CACHE_TTL")
        for run in list(api.runs.values()):
            if run["status"] != "received":
                continue
            n_rows = 1 + self.extra_rows_per_run
            for _ in range(n_rows):
                self._seq += 1
                self.store.ledger_rows.append(
                    make_fake_ledger_row(f"at_{self._seq}", provider, tier, seq=self._seq)
                )
            if self.never_commit:
                run["status"] = "running"
                continue
            kind = run["kind"]
            if kind == "goal_create":
                api.current_task = api._make_task("assessment") if api.initial_has_task else api._make_task("teach")
            elif kind == "ask":
                if api.ask_action == "assess":
                    api.current_task = api._make_task("assessment")
                elif api.current_task is None:
                    api.current_task = api._make_task("teach")
            elif kind == "help":
                api.help_exposures += 1
                if api.current_task is not None:
                    api.current_task["help_state"] = "hint"
            elif kind == "submit":
                body = run["body"]
                if api.current_task is None or api.current_task["kind"] != "assessment":
                    run["status"] = "committed"
                    run["committed_revision"] = api.revision
                    continue
                api.learning_attempts_rows_count += 1
                api.latest_attempt = {
                    "attempt_id": f"la_{api.learning_attempts_rows_count}",
                    "task_id": body["task_id"],
                    "task_version": body["task_version"],
                    "text": body["payload"]["text"],
                    "direction": body["payload"]["direction"],
                    "help_state": "hint" if api.help_exposures else "none",
                    "corrected": False,
                }
                api.assessed_attempt = True
                api.progress_state = "assisted" if api.help_exposures else "independent"
                if api.switch_task_after_submit:
                    api.current_task = api._make_task()
            api.revision += 1
            run["status"] = "committed"
            run["committed_revision"] = api.revision
        return {"returncode": self.worker_returncode, "timed_out": False}


def build_harness(*, mode="live", initial_has_task=True, db_trigger=True, reason_result="met",
                  switch_task_after_submit=True, never_commit=False, crosscheck_ok=True,
                  fail_setup=None, raise_on_read_ledger=None, ask_action="assess"):
    timeline = []
    holder = {}
    store = FakeStore(
        timeline, db_trigger=db_trigger, crosscheck_ok=crosscheck_ok,
        fail_setup=fail_setup, raise_on_read_ledger=raise_on_read_ledger,
    )
    worker = FakeWorker(store, never_commit=never_commit)

    def store_factory(base_dsn, schema_name):
        store.base_dsn = base_dsn
        store.schema_name = schema_name
        return store

    def client_factory(schema_dsn):
        c = FakeApiClient(
            schema_dsn, store=store, timeline=timeline, mode=mode,
            initial_has_task=initial_has_task, reason_result=reason_result,
            switch_task_after_submit=switch_task_after_submit, ask_action=ask_action,
        )
        holder["client"] = c
        return c

    deps = lp.ProbeDependencies(
        store_factory=store_factory,
        client_factory=client_factory,
        worker_runner=worker,
        sleep_fn=lambda s: None,
    )
    return deps, store, worker, holder, timeline


class _TimelineStdout(io.StringIO):
    def __init__(self, timeline):
        super().__init__()
        self._timeline = timeline

    def write(self, s):
        self._timeline.append("report_emitted")
        return super().write(s)


def _assert_no_gold_or_secrets(testcase, blob, extra_forbidden=()):
    forbidden_substrings = (
        FAKE_DS_KEY, FAKE_KIMI_KEY, FAKE_KIMI_PRODUCT_KEY, FAKE_DB_PW, USER_TOKEN,
        CANARY_PROMPT_BODY, CANARY_MESSAGE, USER_TEXT_ANSWER_FRAGMENT,
        "private_spec", "expected_direction", '"gold"', "CANARY_LOCAL_USER_TOKEN",
    ) + tuple(extra_forbidden)
    for item in forbidden_substrings:
        testcase.assertNotIn(item, blob, msg=f"sensitive fragment leaked: {item[:24]}")


CANARY_PROMPT_BODY = "CANARY_PROMPT_BODY_不应进报告"
USER_TEXT_ANSWER_FRAGMENT = "目标词本身的概率上升了"


def base_test_env(**extra):
    env = {
        "DEEPSEEK_API_KEY": FAKE_DS_KEY,
        "MOONSHOT_API_KEY": FAKE_KIMI_KEY,
        "TEST_DATABASE_URL": VALID_TEST_DSN,
        "DATABASE_URL": "postgresql://should:neveruse@127.0.0.1/study_p1_dev",
        "PATH": "/usr/bin:/bin",
    }
    env.update(extra)
    return env


class FullFlowOfflineTests(OfflineTestCase):
    def _env(self, **extra):
        return base_test_env(**extra)

    def test_happy_independent_full_flow_via_main(self):
        deps, store, worker, holder, timeline = build_harness()
        out = _TimelineStdout(timeline)
        err = io.StringIO()
        env = self._env()

        code = lp.main(["--provider", "deepseek", "--deepseek-tier", "offpeak", "--execute"], env=env, deps=deps, stdout=out, stderr=err)
        self.assertEqual(code, 0, msg=out.getvalue()[:600])
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(timeline.count("report_emitted"), 1)
        report = json.loads(out.getvalue())

        self.assertIs(report["ok"], True)
        self.assertEqual(report["status"], "ok")
        self.assertIsNone(report["error_code"])
        self.assertEqual(report["provider"], "deepseek")
        self.assertTrue(all(report["checks"].values()), msg=str(report["checks"]))

        # Required per-attempt fields
        self.assertEqual(len(report["attempts"]), 2)
        for att in report["attempts"]:
            self.assertEqual(att["provider"], "deepseek")
            self.assertTrue(att["model_version"])
            self.assertIsInstance(att["latency_ms"], int)
            self.assertTrue(att["response_id"])
            self.assertTrue(att["created_at"].endswith("Z"))
            self.assertTrue(att["finished_at"].endswith("Z"))
            self.assertIsInstance(att["prompt_tokens"], int)
            self.assertIsInstance(att["completion_tokens"], int)
            self.assertIsInstance(att["cache_read_tokens"], int)
            self.assertIsInstance(att["cache_write_tokens"], int)
            self.assertIsInstance(att["reasoning_tokens"], int)
            self.assertEqual(att["price_tier"], "offpeak")
            self.assertTrue(att["price_version"])
            self.assertIsInstance(att["estimated_cost_nano"], int)
            self.assertEqual(att["status"], "succeeded")
            self.assertIs(att["pending_review"], False)

        self.assertIn(USER_ID, report["by_user"])
        self.assertIn("deepseek", report["by_provider"])
        self.assertEqual(report["by_user"][USER_ID]["calls"], report["summary"]["calls"])
        self.assertEqual(lp.summary_additivity_problems({
            "overall": report["summary"],
            "by_user": report["by_user"],
            "by_provider": report["by_provider"],
            "by_user_provider": report["by_user_provider"],
        }), [])
        self.assertEqual(report["by_provider"]["deepseek"]["total_cost_nano"], report["summary"]["total_cost_nano"])
        self.assertEqual(report["summary"]["estimated_cost_nano"], report["summary"]["total_cost_nano"])

        # Worker only script-driven with live env, schema DSN, and ONLY selected provider key
        self.assertEqual(len(worker.observations), 2)
        for obs in worker.observations:
            self.assertEqual(obs["LEARNING_MODE"], "live")
            self.assertEqual(obs["LEARNING_PROVIDER"], "deepseek")
            self.assertEqual(obs["LEARNING_DEEPSEEK_TIER"], "offpeak")
            from psycopg.conninfo import conninfo_to_dict

            winfo = conninfo_to_dict(obs["DATABASE_URL"])
            self.assertIsNone(lp.dsn_guard_error(obs["DATABASE_URL"]))
            self.assertEqual(winfo["dbname"], "study_p1_test")
            self.assertEqual(winfo["options"], f'-c search_path="{report["isolation"]["schema"]}"')
            self.assertNotIn("study_p1_dev", obs["DATABASE_URL"])
            self.assertIs(obs["has_ds_key"], True)
            self.assertIs(obs["has_kimi_key"], False)

        # Exactly 1 synthetic answer sheet, 0 pre-submit help events, 1 draft via v1 PUT
        client = holder["client"]
        submit_posts = [
            b for m, p, b in client.sent_requests
            if m == "POST" and p.endswith("/events") and b.get("type") == "submit"
        ]
        self.assertEqual(len(submit_posts), 1)
        self.assertEqual(submit_posts[0]["payload"]["direction"], "down")
        self.assertEqual(submit_posts[0]["payload"]["declared_help"], "none")
        self.assertEqual(len(client.draft_bodies), 1)
        self.assertEqual(len(client.sent_requests), 3)  # mutating calls only: POST goals + PUT draft + POST submit

        # Gold labels must never be sent to supplier via API payloads
        for method, path, body in client.sent_requests:
            raw = json.dumps(body, ensure_ascii=False)
            self.assertNotIn("expected_direction", raw)
            self.assertNotIn("private_spec", raw)
            self.assertNotIn('"gold"', raw)
            self.assertNotIn('"met"', raw)
            self.assertNotIn('"unmet"', raw)

        # Privacy: no learning body, credentials, or exception text anywhere in report
        raw_out = out.getvalue()
        _assert_no_gold_or_secrets(self, raw_out)
        self.assertNotIn("CANARY_PROMPT", raw_out)
        self.assertNotIn("CANARY_SNAPSHOT_MESSAGE", raw_out)
        self.assertEqual(lp.report_safety_problems(report, [FAKE_DS_KEY, USER_TOKEN, FAKE_DB_PW]), [])
        self.assertNotIn(CANARY_MESSAGE, json.dumps(report, ensure_ascii=False))
        self.assertNotIn(lp.FIXED_REASON_BY_DIRECTION["down"], raw_out)

        # Schema & cleanup ordering: client closed -> report emitted -> schema dropped
        self.assertRegex(report["isolation"]["schema"], r"^live_probe_[0-9a-f]{16}$")
        self.assertEqual(store.dropped, [report["isolation"]["schema"]])
        self.assertIs(client.closed, True)
        i_close = timeline.index("client_closed")
        i_emit = timeline.index("report_emitted")
        i_drop = timeline.index("drop_schema")
        self.assertLess(i_close, i_emit)
        self.assertLess(i_emit, i_drop)

        # Billing semantics: estimate only, never claimed charged
        billing = report["billing"]
        self.assertIs(billing["charged_amount_confirmed"], False)
        self.assertIsNone(billing["charged_amount_nano"])
        self.assertEqual(billing["manual_bill_check"]["status"], "manual_only_unverified")
        self.assertEqual(billing["manual_bill_check"]["key_env_name"], "DEEPSEEK_API_KEY")
        self.assertTrue(billing["manual_bill_check"]["window_utc"]["start_utc"].endswith("Z"))

        # Budget guard disclosure & caps
        budget = report["budget"]
        self.assertEqual(budget["max_actual_calls_per_provider"], 5)
        self.assertLessEqual(budget["max_actual_calls_per_provider"], 5)
        self.assertEqual(budget["counters"]["submit_events_sent"], 1)
        self.assertLessEqual(budget["counters"]["pre_submit_events_sent"], 1)
        self.assertIs(budget["db_reservation_insert_guard_installed"], True)
        self.assertTrue(budget["strict_cap_disclosure"])
        self.assertIs(report["ledger_crosscheck"]["matches"], True)
        self.assertEqual(report["learning"]["db_evidence"]["live_config"]["provider"], "deepseek")
        self.assertEqual(report["learning"]["db_evidence"]["live_config"]["deepseek_tier"], "offpeak")
        self.assertIs(report["checks"]["live_config_matches_cli"], True)

    def test_kimi_flash_assisted_unpriced_reports_teaching_ok_and_cost_pending(self):
        deps, store, worker, holder, timeline = build_harness()
        out = io.StringIO()
        err = io.StringIO()
        env = self._env(
            LEARNING_KIMI_CACHE_TTL="1h",
            KIMI_FLASH_API_ENABLED="1",
            MOONSHOT_PRODUCT_API_KEY=FAKE_KIMI_PRODUCT_KEY,
        )

        code = lp.main(["--provider", "kimi", "--branch", "assisted", "--execute"], env=env, deps=deps, stdout=out, stderr=err)
        # Teaching chain and usage collection succeed; strict unknown-cost check keeps overall unqualified (exit 1).
        self.assertEqual(code, 1, msg=out.getvalue()[:800])
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertEqual(report["status"], "unqualified")
        self.assertEqual(report["error_code"], "checks_failed")
        self.assertEqual(report["branch"], "assisted")
        self.assertEqual(report["pending_review"]["failed_checks"], ["ledger_no_unknown_or_in_flight_cost"])
        for name, val in report["checks"].items():
            if name == "ledger_no_unknown_or_in_flight_cost":
                self.assertIs(val, False, name)
            else:
                self.assertIs(val, True, name)

        self.assertEqual(len(report["attempts"]), 3)
        self.assertEqual(len(worker.observations), 3)
        for obs in worker.observations:
            self.assertEqual(obs["LEARNING_KIMI_CACHE_TTL"], "1h")
            self.assertIs(obs["has_kimi_key"], False, "legacy MOONSHOT_API_KEY must never reach worker env")
            self.assertIs(obs["has_kimi_product_key"], True)
            self.assertEqual(obs["kimi_switch"], "1")
            self.assertIs(obs["has_ds_key"], False)
        for att in report["attempts"]:
            self.assertEqual(att["provider"], "kimi")
            self.assertEqual(att["price_tier"], "1h")
            self.assertEqual(att["price_version"], KIMI_FLASH_PRICE_VERSION)
            self.assertEqual(att["request_model"], "kimi-k3.2-flash")
            self.assertEqual(att["status"], "succeeded")
            self.assertIs(att["cost_unknown"], True)
            self.assertIsNone(att["total_cost_nano"])
            self.assertIsNone(att["estimated_cost_nano"])
            self.assertIsNone(att["cost_uncached_nano"])
            self.assertTrue(att["response_id"])
            for col in (
                "prompt_tokens", "uncached_tokens", "cache_read_tokens", "cache_write_tokens",
                "completion_tokens", "total_tokens", "reasoning_tokens",
            ):
                self.assertIsInstance(att[col], int, col)
            self.assertEqual(att["prompt_tokens"] + att["completion_tokens"], att["total_tokens"])
            self.assertEqual(
                att["uncached_tokens"] + att["cache_read_tokens"] + att["cache_write_tokens"],
                att["prompt_tokens"],
            )
            self.assertEqual(att["pending_reasons"], ["cost_unknown"])
            self.assertIs(att["pending_review"], True)

        overall = report["summary"]
        self.assertEqual(overall["unknown_count"], 3)
        self.assertEqual(overall["in_flight_count"], 0)
        self.assertEqual(overall["total_cost_nano"], 0)
        self.assertEqual(overall["prompt_tokens"], 600)
        self.assertEqual(overall["total_tokens"], 720)
        self.assertEqual(report["pending_review"]["unknown_cost_count"], 3)
        self.assertEqual(len(report["pending_review"]["attempt_ids_pending"]), 3)
        self.assertIs(report["ledger_crosscheck"]["matches"], True)
        self.assertEqual(lp.summary_additivity_problems({
            "overall": overall,
            "by_user": report["by_user"],
            "by_provider": report["by_provider"],
            "by_user_provider": report["by_user_provider"],
        }), [])

        billing = report["billing"]
        self.assertEqual(billing["cost_basis"], "real_usage_unpriced_catalog_pending")
        self.assertEqual(billing["price_version_reference"], KIMI_FLASH_PRICE_VERSION)
        self.assertEqual(billing["manual_bill_check"]["key_env_name"], "MOONSHOT_PRODUCT_API_KEY")
        self.assertIs(billing["charged_amount_confirmed"], False)

        # Post-submit current_task switched to a new task; verification used latest_attempt binding
        self.assertNotEqual(report["learning"]["latest_attempt"]["task_id"], report["learning"]["final_current_task_id"])
        self.assertEqual(report["learning"]["latest_attempt"]["help_state"], "hint")
        self.assertEqual(report["budget"]["counters"]["help_events_sent"], 1)
        self.assertEqual(report["budget"]["counters"]["pre_submit_events_sent"], 1)
        self.assertEqual(report["budget"]["counters"]["submit_events_sent"], 1)
        self.assertEqual(lp.report_safety_problems(report, [FAKE_KIMI_PRODUCT_KEY, FAKE_KIMI_KEY, FAKE_DS_KEY]), [])
        _assert_no_gold_or_secrets(self, out.getvalue())
        self.assertNotIn("目标词本身的概率下降了", out.getvalue())

    def test_tutor_teach_first_triggers_at_most_one_check_before_submit(self):
        deps, store, worker, holder, timeline = build_harness(initial_has_task=False)
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps, stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 0, msg=out.getvalue()[:800])
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], True)
        self.assertIsNone(report["error_code"])
        client = holder["client"]
        asks = [b for m, p, b in client.sent_requests if m == "POST" and p.endswith("/events") and b.get("type") == "ask"]
        self.assertEqual(len(asks), 1)
        self.assertEqual(asks[0]["payload"]["text"], lp.FIXED_TRIGGER_ASK_TEXT)
        self.assertEqual(report["budget"]["counters"]["pre_submit_events_sent"], 1)
        self.assertEqual(report["budget"]["counters"]["help_events_sent"], 0)
        self.assertEqual(report["budget"]["counters"]["submit_events_sent"], 1)

    def test_assessable_task_helper_and_never_submit_teach_card(self):
        self.assertTrue(lp.is_assessable_task({"kind": "assessment", "id": "t1"}))
        self.assertFalse(lp.is_assessable_task({"kind": "teach", "id": "t1", "prompt": "讲解"}))
        self.assertFalse(lp.is_assessable_task(None))

        # ask after teach still yields teach -> never submit non-assessment card
        deps, store, worker, holder, timeline = build_harness(initial_has_task=False, ask_action="teach")
        out = _TimelineStdout(timeline)
        code = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 1)
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertEqual(report["budget"]["counters"]["submit_events_sent"], 0)
        client = holder["client"]
        submits = [b for m, p, b in client.sent_requests if m == "POST" and p.endswith("/events") and b.get("type") == "submit"]
        self.assertEqual(submits, [])
        self.assertEqual(store.dropped, [report["isolation"]["schema"]])
        self.assertLess(timeline.index("report_emitted"), timeline.index("drop_schema"))

        # Assisted branch on teach card refuses cleanly without spending help/submit on non-assessment
        deps2, store2, _, holder2, _ = build_harness(initial_has_task=False)
        out2 = io.StringIO()
        code2 = lp.main(["--provider", "deepseek", "--branch", "assisted", "--execute"], env=self._env(), deps=deps2, stdout=out2, stderr=io.StringIO())
        self.assertEqual(code2, 1)
        rep2 = json.loads(out2.getvalue())
        self.assertEqual(rep2["error_code"], "assisted_assessable_task_missing")
        submits2 = [b for m, p, b in holder2["client"].sent_requests if m == "POST" and p.endswith("/events") and b.get("type") == "submit"]
        self.assertEqual(submits2, [])
        self.assertEqual(rep2["budget"]["counters"]["submit_events_sent"], 0)

    def test_incompatible_assisted_plus_trigger_check_rejected_precheck(self):
        deps, store, worker, holder, timeline = build_harness()
        out = io.StringIO()
        code = lp.main(
            ["--provider", "deepseek", "--branch", "assisted", "--trigger-check", "--execute"],
            env=self._env(), deps=deps, stdout=out, stderr=io.StringIO(),
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["error_code"], "invalid_config")
        self.assertEqual(timeline, [])
        self.assertEqual(store.dropped, [])

    def test_replay_mode_is_unqualified_and_nonzero_but_still_reports_and_cleans(self):
        deps, store, worker, holder, timeline = build_harness(mode="replay")
        out = _TimelineStdout(timeline)
        code = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 1)
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertIs(report["checks"]["snapshot_live_mode"], False)
        self.assertIn("snapshot_live_mode", report["pending_review"]["failed_checks"])
        self.assertEqual(store.dropped, [report["isolation"]["schema"]])
        self.assertLess(timeline.index("report_emitted"), timeline.index("drop_schema"))

    def test_ledger_cross_provider_tier_unknown_cost_and_crosscheck_failures_fail_closed(self):
        # 1) cross-provider row injected into ledger
        deps, store, worker, holder, timeline = build_harness()
        orig_worker = worker

        def worker_with_cross(env_map, timeout_s):
            res = orig_worker(env_map, timeout_s)
            if not any(r["provider"] == "kimi" for r in store.ledger_rows):
                store.ledger_rows.append(
                    make_fake_ledger_row("at_cross", "kimi", "5m", seq=99)
                )
            return res

        deps.worker_runner = worker_with_cross
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertIs(report["ok"], False)
        self.assertIs(report["checks"]["ledger_provider_and_tier_match"], False)
        self.assertEqual(store.dropped, [report["isolation"]["schema"]])

        # 2) price tier mismatch
        deps2, store2, worker2, _, _ = build_harness()

        def worker_bad_tier(env_map, timeout_s):
            res = worker2(env_map, timeout_s)
            for r in store2.ledger_rows:
                r["price_tier"] = "peak"
            return res

        deps2.worker_runner = worker_bad_tier
        out2 = io.StringIO()
        code2 = lp.main(["--provider", "deepseek", "--deepseek-tier", "offpeak", "--execute"], env=self._env(), deps=deps2, stdout=out2, stderr=io.StringIO())
        self.assertEqual(code2, 1)
        self.assertIs(json.loads(out2.getvalue())["checks"]["ledger_provider_and_tier_match"], False)

        # 3) unknown usage -> unknown_count=1, cost stays None not 0, pending_review reports it
        deps3, store3, worker3, _, _ = build_harness()

        def worker_unknown(env_map, timeout_s):
            res = worker3(env_map, timeout_s)
            for r in store3.ledger_rows:
                r["total_cost_nano"] = None
                r["status"] = "failed"
                r["error_code"] = "missing_usage"
            return res

        deps3.worker_runner = worker_unknown
        out3 = io.StringIO()
        code3 = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps3, stdout=out3, stderr=io.StringIO())
        rep3 = json.loads(out3.getvalue())
        self.assertEqual(code3, 1)
        self.assertEqual(rep3["summary"]["unknown_count"], len(rep3["attempts"]))
        self.assertEqual(rep3["pending_review"]["unknown_cost_count"], len(rep3["attempts"]))
        self.assertTrue(all(a["estimated_cost_nano"] is None for a in rep3["attempts"]))
        self.assertIs(rep3["checks"]["ledger_no_unknown_or_in_flight_cost"], False)

        # 4) crosscheck mismatch from ledger API
        deps4, store4, _, _, _ = build_harness(crosscheck_ok=False)
        out4 = io.StringIO()
        code4 = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps4, stdout=out4, stderr=io.StringIO())
        self.assertEqual(code4, 1)
        self.assertIs(json.loads(out4.getvalue())["checks"]["ledger_crosscheck_ok"], False)

        # 5) assessment reason not met -> unqualified
        deps5, _, _, _, _ = build_harness(reason_result="unclear")
        out5 = io.StringIO()
        code5 = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps5, stdout=out5, stderr=io.StringIO())
        self.assertEqual(code5, 1)
        self.assertIs(json.loads(out5.getvalue())["checks"]["assessment_live_reason_met"], False)

    def test_budget_guard_stops_worker_before_exceeding_cap_and_discloses_unverified_hard_cap(self):
        deps, store, worker, holder, timeline = build_harness(never_commit=True)
        # First ledger_count check allows worker (returns 0); second returns 5 -> stop before 2nd worker
        store.count_script = [0, 5]
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--max-calls", "5", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 1)
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertEqual(len(worker.observations), 1, "budget guard must prevent second worker launch")
        self.assertTrue(any(r["outcome"] == "guard_budget_stop" for r in report["learning"]["runs"]))

        # Non-trigger store -> strict cap disclosed as not installed
        deps2, store2, _, _, _ = build_harness(db_trigger=False)
        out2 = io.StringIO()
        lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps2, stdout=out2, stderr=io.StringIO())
        rep2 = json.loads(out2.getvalue())
        self.assertIs(rep2["budget"]["db_reservation_insert_guard_installed"], False)
        self.assertIs(rep2["budget"]["strict_reservation_cap_enforced"], False)
        self.assertIn("高层", rep2["budget"]["strict_cap_disclosure"])

    def test_budget_exceeded_observed_rows_fails_and_never_claims_ok(self):
        deps, store, worker, holder, timeline = build_harness()
        # Simulate worker producing 6 rows total (e.g. internal retries) > budget 5
        orig = worker.__call__

        def wrapped(env_map, timeout_s):
            before = len(store.ledger_rows)
            res = orig(env_map, timeout_s)
            if len(store.ledger_rows) == before:
                return res
            while len(store.ledger_rows) < 6:
                store.ledger_rows.append(
                    make_fake_ledger_row(f"at_extra_{len(store.ledger_rows)}", "deepseek", "offpeak", seq=50 + len(store.ledger_rows))
                )
            return res

        deps.worker_runner = wrapped
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--deepseek-tier", "offpeak", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertIs(report["ok"], False)
        self.assertIs(report["budget"]["cap_exceeded_observed"], True)
        self.assertIs(report["checks"]["ledger_budget_within_cap"], False)

    def test_unexpected_exception_never_leaks_body_and_still_emits_then_cleans(self):
        deps, store, worker, holder, timeline = build_harness()

        # Raise on first POST /v1/goals inside flow with sensitive message
        orig_factory = deps.client_factory

        def wrapped_client_factory(schema_dsn):
            c = orig_factory(schema_dsn)
            orig_post = c.post

            def bad_post(path, json=None, headers=None):
                if path == "/v1/goals":
                    raise RuntimeError(f"DB exploded password={FAKE_DB_PW} key={FAKE_DS_KEY} CANARY_EXC_BODY 学习正文秘密")
                return orig_post(path, json=json, headers=headers)

            c.post = bad_post
            return c

        deps.client_factory = wrapped_client_factory
        out = _TimelineStdout(timeline)
        err = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=err)
        self.assertEqual(code, 1)
        combined = out.getvalue() + err.getvalue()
        for bad in (FAKE_DB_PW, FAKE_DS_KEY, "CANARY_EXC_BODY", "学习正文秘密", "DB exploded", "Traceback"):
            self.assertNotIn(bad, combined)
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertLess(timeline.index("report_emitted"), timeline.index("drop_schema"))
        self.assertEqual(store.dropped, [report["isolation"]["schema"]])

        # Ledger read failure also safe and non-zero
        deps2, store2, _, _, timeline2 = build_harness(
            raise_on_read_ledger=RuntimeError(f"select failed {FAKE_DS_KEY} CANARY_SQL_ERR")
        )
        out2 = _TimelineStdout(timeline2)
        err2 = io.StringIO()
        code2 = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps2, stdout=out2, stderr=err2)
        self.assertEqual(code2, 1)
        self.assertNotIn(FAKE_DS_KEY, out2.getvalue() + err2.getvalue())
        self.assertNotIn("CANARY_SQL_ERR", out2.getvalue() + err2.getvalue())
        json.loads(out2.getvalue())
        self.assertEqual(store2.dropped, [json.loads(out2.getvalue())["isolation"]["schema"]])

    def test_output_flag_writes_only_new_explicit_path_before_schema_drop_and_stdout_stays_clean(self):
        deps, store, worker, holder, timeline = build_harness()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "probe-report.json"
            store.output_file_to_check = str(target)
            out = io.StringIO()
            err = io.StringIO()
            code = lp.main(
                ["--provider", "deepseek", "--execute", "--output", str(target)],
                env=self._env(), deps=deps, stdout=out, stderr=err,
            )
            self.assertEqual(code, 0, msg=target.read_text(encoding="utf-8")[:500] if target.exists() else err.getvalue())
            self.assertEqual(out.getvalue(), "")
            self.assertIs(store.output_existed_at_drop, True, "output file must be written before schema drop")
            report = json.loads(target.read_text(encoding="utf-8"))
            self.assertIs(report["ok"], True)
            self.assertIsNone(report["error_code"])
            self.assertEqual(store.dropped, [report["isolation"]["schema"]])

        # Precheck failure with --output: nothing created on disk, safe JSON on stdout
        with tempfile.TemporaryDirectory() as tmp:
            target2 = Path(tmp) / "should-not-exist.json"
            env = self._env()
            env.pop("DEEPSEEK_API_KEY")
            out2 = io.StringIO()
            code2 = lp.main(
                ["--provider", "deepseek", "--execute", "--output", str(target2)],
                env=env, deps=lp.ProbeDependencies(store_factory=lambda *a: (_ for _ in ()).throw(AssertionError("no"))),
                stdout=out2, stderr=io.StringIO(),
            )
            self.assertEqual(code2, 2)
            self.assertFalse(target2.exists())
            self.assertEqual(json.loads(out2.getvalue())["error_code"], "missing_api_key")

    def test_two_runs_use_distinct_random_schemas(self):
        schemas = []
        for _ in range(2):
            deps, store, worker, holder, timeline = build_harness()
            out = io.StringIO()
            code = lp.main(["--provider", "deepseek", "--execute"], env=self._env(), deps=deps, stdout=out, stderr=io.StringIO())
            self.assertEqual(code, 0)
            rep = json.loads(out.getvalue())
            self.assertIs(rep["ok"], True)
            self.assertIsNone(rep["error_code"])
            schemas.append(rep["isolation"]["schema"])
        self.assertEqual(len(set(schemas)), 2)


class DeepContractTests(OfflineTestCase):
    def test_logical_id_with_colons_preserved_and_dirty_substore_sanitized(self):
        row = {
            "attempt_id": "la_abc123", "logical_id": "g_abc123:assess:0123456789abcdef",
            "user_id": "u_1", "provider": "deepseek", "status": "succeeded",
            "total_cost_nano": 100, "created_at": "2026-12-24T00:00:00Z",
        }
        entry = lp.build_attempt_entry(row)
        self.assertEqual(entry["logical_id"], "g_abc123:assess:0123456789abcdef")

        deps, store, worker, holder, timeline = build_harness()
        orig_cross = store.crosscheck_user_ledger
        quote_canary = "CANARY_QUOTE_FRAGMENT_不应出现在报告"

        def dirty_cross(user_id, summaries):
            d = orig_cross(user_id, summaries)
            d["rogue_token_field"] = FAKE_DS_KEY
            return d

        store.crosscheck_user_ledger = dirty_cross
        orig_read = store.read_learning_db_evidence

        def dirty_read(goal_id):
            d = orig_read(goal_id)
            if d["assessments"]:
                d["assessments"][0]["items"] = [
                    {"id": "direction", "result": "met"},
                    {"id": "reason", "result": "met", "quote": quote_canary},
                ]
                d["assessments"][0]["rogue"] = "CANARY_ROGUE_DB_FIELD"
            return d

        store.read_learning_db_evidence = dirty_read
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps, stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 0, msg=out.getvalue()[:800])
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], True)
        self.assertIsNone(report["error_code"])
        self.assertNotIn(quote_canary, out.getvalue())
        self.assertNotIn("CANARY_ROGUE_DB_FIELD", out.getvalue())
        self.assertNotIn(FAKE_DS_KEY, out.getvalue())
        self.assertNotIn("rogue", out.getvalue())
        self.assertEqual(lp.report_safety_problems(report, [FAKE_DS_KEY]), [])

        # Real P2 compute_live_classification items shape (contains quote) -> checks read id/result cleanly
        from learning import live_runtime

        reason = lp.FIXED_REASON_BY_DIRECTION["down"]
        computed = live_runtime.compute_live_classification(
            {"text": reason, "direction": "down", "help_state": "none", "declared_help": "none", "novel": True, "is_first": True},
            {"private_spec": {"before": 0.15, "after": 0.55}},
            {"result": "met", "quote": reason[:12]},
            False,
        )
        store2_items = computed["items"]

        # Use fresh harness to attach real P2 items
        deps3, store3, _, _, _ = build_harness()
        orig_r3 = store3.read_learning_db_evidence

        def read3(goal_id):
            d = orig_r3(goal_id)
            if d["assessments"]:
                d["assessments"][0]["items"] = store2_items
            return d

        store3.read_learning_db_evidence = read3
        out3 = io.StringIO()
        code3 = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps3, stdout=out3, stderr=io.StringIO())
        self.assertEqual(code3, 0, msg=out3.getvalue()[-800:])
        rep3 = json.loads(out3.getvalue())
        self.assertIs(rep3["ok"], True)
        self.assertIsNone(rep3["error_code"])
        self.assertNotIn(reason[:12], out3.getvalue())

    def test_live_config_mismatch_with_cli_fails_check(self):
        deps, store, worker, holder, timeline = build_harness()
        orig_factory = deps.client_factory

        def factory(schema_dsn):
            c = orig_factory(schema_dsn)
            orig_post = c.post

            def post(path, json=None, headers=None):
                resp = orig_post(path, json=json, headers=headers)
                if path == "/v1/goals":
                    c.frozen_cfg["provider"] = "kimi"
                    c.frozen_cfg["kimi_cache_ttl"] = "1h"
                return resp

            c.post = post
            return c

        deps.client_factory = factory
        out = io.StringIO()
        code = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps, stdout=out, stderr=io.StringIO())
        report = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertIs(report["ok"], False)
        self.assertIs(report["checks"]["live_config_matches_cli"], False)


class PgProbeStoreSqlTests(OfflineTestCase):
    def _make_fake_pg(self, schema_name, fail_trigger=False):
        dbname = "study_p1_test"
        state = {"connections": [], "executed": [], "trigger_calls": 0}

        required = [
            "learning_users", "learning_goals", "learning_tasks", "learning_events",
            "learning_runs", "learning_attempts", "learning_assessments", "llm_attempts",
        ]
        sample_row = make_fake_ledger_row("at_pg1", "deepseek", "peak", seq=1)

        class Cur:
            def __init__(self, conn):
                self.conn = conn
                self.rows = []

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, q, params=None):
                rendered = q.as_string(None) if hasattr(q, "as_string") else str(q)
                if "%s" in rendered:
                    state["executed"].append((rendered, list(params or ())))
                    expected_ph = rendered.count("%s")
                    if expected_ph != len(params or ()):
                        raise AssertionError(f"placeholder mismatch: {expected_ph} vs {len(params or ())}")
                else:
                    state["executed"].append((rendered, None))
                if fail_trigger and ("CREATE TRIGGER" in rendered or "CREATE OR REPLACE FUNCTION" in rendered):
                    raise RuntimeError("CANARY_SQL_TRIGGER_PERMISSION_DENIED")
                if "current_database()" in rendered:
                    self.rows = [{"db": dbname, "schemas": [schema_name]}]
                elif "information_schema.tables" in rendered:
                    self.rows = [{"table_name": t} for t in required]
                elif "FROM pg_trigger" in rendered:
                    self.rows = [{"c": 1}]
                elif ".learning_assessments" in rendered:
                    self.rows = [
                        {
                            "mode": "live", "classification": "independent", "valid": True,
                            "items": [
                                {"id": "direction", "result": "met"},
                                {"id": "reason", "result": "met", "quote": "CANARY_SQL_QUOTE_SECRET"},
                            ],
                        }
                    ]
                elif ".learning_goals WHERE goal_id" in rendered:
                    self.rows = [{"mode": "live"}]
                elif "count(*) AS c FROM" in rendered:
                    self.rows = [{"c": 3}]
                elif ".learning_live_configs" in rendered:
                    self.rows = [
                        {"provider": "deepseek", "deepseek_tier": "peak", "kimi_cache_ttl": "5m", "hold_reason": None}
                    ]
                elif ".llm_attempts ORDER BY" in rendered:
                    self.rows = [dict(sample_row)]
                else:
                    self.rows = []
                return self

            def fetchone(self):
                return self.rows[0] if self.rows else None

            def fetchall(self):
                return list(self.rows)

        class Conn:
            def __init__(self):
                self.closed = False
                state["connections"].append(self)

            def cursor(self):
                return Cur(self)

            def close(self):
                self.closed = True

        def connect_factory(*args, **kwargs):
            return Conn()

        return connect_factory, state

    def test_pg_store_sql_schema_qualified_params_matched_and_no_quote_leak(self):
        schema = "live_probe_0123456789abcdef"
        connect_factory, state = self._make_fake_pg(schema)
        store = lp.PgProbeStore(VALID_TEST_DSN, schema, max_calls=5)

        with mock.patch.object(lp.psycopg, "connect", side_effect=connect_factory):
            with mock.patch("learning.migrate.run_migrations", return_value={"applied": ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql"], "skipped": []}) as mig_mock:
                info = store.setup_schema()
            self.assertIs(info["db_budget_trigger_installed"], True)
            self.assertEqual(info["applied"], ["001_learning.sql", "002_ledger.sql", "003_live_k1.sql"])
            mig_args, _ = mig_mock.call_args
            self.assertEqual(mig_args[0], store.schema_dsn)
            from psycopg.conninfo import conninfo_to_dict

            self.assertEqual(conninfo_to_dict(mig_args[0])["options"], f'-c search_path="{schema}"')

            self.assertEqual(store.ledger_count(), 3)
            rows = store.read_ledger_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["attempt_id"], "at_pg1")
            ev = store.read_learning_db_evidence("g_1")
            self.assertIs(ev["ok"], True)
            self.assertEqual(ev["goal_mode"], "live")
            self.assertEqual(ev["live_config"]["provider"], "deepseek")
            self.assertNotIn("CANARY_SQL_QUOTE_SECRET", json.dumps(ev, ensure_ascii=False))
            for a in ev["assessments"]:
                for it in a["items"]:
                    self.assertEqual(set(it.keys()), {"id", "result"})

        self.assertTrue(state["executed"])
        for rendered, params in state["executed"]:
            self.assertNotIn("public.", rendered)
            if "llm_attempts" in rendered or "learning_assessments" in rendered or "learning_events" in rendered:
                if rendered.startswith("SELECT") or rendered.startswith("CREATE TRIGGER"):
                    self.assertIn(schema, rendered)
            if "information_schema.tables" in rendered:
                self.assertEqual(params, [schema])

        # Every fake connection must be closed
        self.assertTrue(all(c.closed for c in state["connections"]))

        # Trigger permission failure -> setup still succeeds with db flag False
        connect2, state2 = self._make_fake_pg(schema, fail_trigger=True)
        store2 = lp.PgProbeStore(VALID_TEST_DSN, schema, max_calls=5)
        with mock.patch.object(lp.psycopg, "connect", side_effect=connect2):
            with mock.patch("learning.migrate.run_migrations", return_value={"applied": ["001_learning.sql"], "skipped": []}):
                info2 = store2.setup_schema()
        self.assertIs(info2["db_budget_trigger_installed"], False)
        self.assertTrue(all(c.closed for c in state2["connections"]))

    def test_drop_schema_sql_is_schema_qualified_and_safe(self):
        schema = "live_probe_fedcba9876543210"
        connect_factory, state = self._make_fake_pg(schema)
        store = lp.PgProbeStore(VALID_TEST_DSN, schema)
        with mock.patch.object(lp.psycopg, "connect", side_effect=connect_factory):
            self.assertIs(store.drop_schema(), True)
        drops = [q for q, _ in state["executed"] if "DROP SCHEMA" in q]
        self.assertEqual(len(drops), 1)
        self.assertIn(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE', drops[0])


class HardeningAndCliEntryTests(OfflineTestCase):
    def test_precheck_order_missing_key_before_db_guard_and_no_db_touch(self):
        # When both missing, explicit flag -> missing key precheck fires immediately.
        out = io.StringIO()
        code = lp.main(
            ["--provider", "deepseek", "--execute"],
            env={},
            deps=lp.ProbeDependencies(store_factory=lambda *a: (_ for _ in ()).throw(AssertionError("no store"))),
            stdout=out,
            stderr=io.StringIO(),
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["error_code"], "missing_api_key")

    def test_internal_report_assembly_bug_still_emits_safe_json_then_cleans_schema(self):
        deps, store, worker, holder, timeline = build_harness()
        out = _TimelineStdout(timeline)
        err = io.StringIO()
        leak_msg = f"INTERNAL_BUG_BODY_{FAKE_DS_KEY}_{FAKE_DB_PW}_CANARY_TRACE"

        with mock.patch.object(lp, "_build_checks", side_effect=RuntimeError(leak_msg)):
            code = lp.main(["--provider", "deepseek", "--execute"], env=base_test_env(), deps=deps, stdout=out, stderr=err)

        self.assertNotEqual(code, 0)
        combined = out.getvalue() + err.getvalue()
        for bad in (FAKE_DS_KEY, FAKE_DB_PW, "INTERNAL_BUG_BODY", "CANARY_TRACE", "Traceback", "RuntimeError"):
            self.assertNotIn(bad, combined)
        report = json.loads(out.getvalue())
        self.assertIs(report["ok"], False)
        self.assertIn("drop_schema", timeline)
        self.assertIn("report_emitted", timeline)
        self.assertLess(timeline.index("report_emitted"), timeline.index("drop_schema"), "emit must precede cleanup even on internal crash")
        self.assertEqual(store.dropped, [store.schema_name])
        self.assertEqual(len(store.dropped), 1)

    def test_ledger_columns_match_002_migration_columns(self):
        ddl = (lp.MIGRATIONS_DIR / "002_ledger.sql").read_text(encoding="utf-8")
        m = re.search(r"CREATE TABLE IF NOT EXISTS llm_attempts\s*\((.*?)\);", ddl, re.S)
        self.assertIsNotNone(m)
        cols = set()
        for line in m.group(1).splitlines():
            line = line.strip()
            if not line or line.upper().startswith("CONSTRAINT") or line.upper().startswith("PRIMARY"):
                continue
            cols.add(line.split()[0].strip('",'))
        self.assertTrue(set(lp.LEDGER_COLUMNS).issubset(cols), msg=f"missing: {set(lp.LEDGER_COLUMNS) - cols}")

    def test_subprocess_module_help_and_precheck_missing_key(self):
        app_dir = str(APP_DIR)
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": app_dir}
        r_help = subprocess.run(
            [sys.executable, "-B", "-m", "learning.live_probe", "--help"],
            cwd=app_dir, env=clean_env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(r_help.returncode, 0)
        self.assertIn("--execute", r_help.stdout)
        self.assertIn("--provider", r_help.stdout)
        self.assertIn("--output", r_help.stdout)

        r_missing = subprocess.run(
            [sys.executable, "-B", "-m", "learning.live_probe", "--provider", "deepseek", "--execute"],
            cwd=app_dir, env=clean_env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(r_missing.returncode, 2)
        rep = json.loads(r_missing.stdout)
        self.assertIs(rep["ok"], False)
        self.assertEqual(rep["error_code"], "missing_api_key")
        self.assertEqual(r_missing.stderr, "")

        # Without --execute but WITH fake key present -> still refuses and never touches network/DB
        env_with_fake_key = dict(clean_env)
        env_with_fake_key["DEEPSEEK_API_KEY"] = FAKE_DS_KEY
        r_no_exec = subprocess.run(
            [sys.executable, "-B", "-m", "learning.live_probe", "--provider", "deepseek"],
            cwd=app_dir, env=env_with_fake_key, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(r_no_exec.returncode, 2)
        rep2 = json.loads(r_no_exec.stdout)
        self.assertEqual(rep2["error_code"], "execute_flag_required")
        self.assertNotIn(FAKE_DS_KEY, r_no_exec.stdout + r_no_exec.stderr)


class DefaultAdaptersTests(OfflineTestCase):
    def test_default_worker_runner_uses_module_once_devnull_and_group_kill_on_timeout(self):
        fake_proc = mock.Mock()
        fake_proc.pid = 43210
        fake_proc.wait.return_value = 0
        with mock.patch.object(subprocess, "Popen", return_value=fake_proc) as popen_mock:
            res = lp.default_worker_runner({"DATABASE_URL": "dummy"}, 12.5)
        self.assertEqual(res, {"returncode": 0, "timed_out": False})
        args, kwargs = popen_mock.call_args
        cmd = args[0]
        self.assertIsInstance(cmd, list)
        self.assertIn("-m", cmd)
        self.assertIn("learning.worker", cmd)
        self.assertIn("--once", cmd)
        self.assertEqual(cmd[-3:], ["-m", "learning.worker", "--once"])
        self.assertEqual(kwargs.get("stdout"), subprocess.DEVNULL)
        self.assertEqual(kwargs.get("stderr"), subprocess.DEVNULL)
        self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertIsNot(kwargs.get("shell"), True)
        self.assertEqual(kwargs.get("cwd"), str(lp.APP_DIR))

        fake_proc2 = mock.Mock()
        fake_proc2.pid = 54321
        fake_proc2.wait.side_effect = [subprocess.TimeoutExpired(cmd="x", timeout=1), -9]
        with mock.patch.object(subprocess, "Popen", return_value=fake_proc2), mock.patch.object(os, "killpg") as kg:
            res2 = lp.default_worker_runner({"DATABASE_URL": "dummy"}, 1.0)
        self.assertIs(res2["timed_out"], True)
        kg.assert_called_once_with(54321, lp.signal.SIGKILL)

    def test_pg_probe_store_constructor_lazy_and_drop_schema_db_guarded(self):
        with mock.patch.object(lp.psycopg, "connect") as conn_mock:
            store = lp.PgProbeStore(VALID_TEST_DSN, "live_probe_0123456789abcdef")
            self.assertEqual(conn_mock.call_count, 0, "constructor must not connect")
            with self.assertRaises(ValueError):
                lp.PgProbeStore("postgresql://u:p@127.0.0.1/study_p1_dev", "live_probe_0123456789abcdef")
            with self.assertRaises(ValueError):
                lp.PgProbeStore(VALID_TEST_DSN, "public")
            self.assertEqual(conn_mock.call_count, 0)

        class FakePGCursor:
            def __init__(self, conn):
                self.conn = conn
                self._rows = []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, q, params=None):
                rendered = q.as_string(None) if hasattr(q, "as_string") else str(q)
                self.conn.queries.append(rendered)
                self._rows = [{"db": self.conn.dbname}] if "current_database()" in rendered else []
                return self

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

        class FakePGConn:
            def __init__(self, dbname):
                self.dbname = dbname
                self.queries = []
                self.closed = False

            def cursor(self):
                return FakePGCursor(self)

            def close(self):
                self.closed = True

        good_conn = FakePGConn("study_p1_test")
        with mock.patch.object(lp.psycopg, "connect", return_value=good_conn):
            store = lp.PgProbeStore(VALID_TEST_DSN, "live_probe_0123456789abcdef")
            self.assertIs(store.drop_schema(), True)
        self.assertIs(good_conn.closed, True)
        self.assertTrue(any('DROP SCHEMA IF EXISTS "live_probe_0123456789abcdef" CASCADE' in q for q in good_conn.queries))
        self.assertFalse(any("DROP SCHEMA" in q and "public" in q for q in good_conn.queries))

        wrong_conn = FakePGConn("study_p1_other_test")
        with mock.patch.object(lp.psycopg, "connect", return_value=wrong_conn):
            store2 = lp.PgProbeStore(VALID_TEST_DSN, "live_probe_0123456789abcdef")
            self.assertIs(store2.drop_schema(), False)
        self.assertIs(wrong_conn.closed, True)
        self.assertFalse(any("DROP SCHEMA" in q for q in wrong_conn.queries))


if __name__ == "__main__":
    unittest.main()
