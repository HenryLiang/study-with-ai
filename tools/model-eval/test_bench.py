import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE / "bench.py"
CASES = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))


def run_cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-B", str(BENCH), *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )


class ExportTest(unittest.TestCase):
    def test_cases_schema_and_balance(self):
        self.assertEqual(len(CASES), 8)
        self.assertEqual(len({c["id"] for c in CASES}), 8)
        for c in CASES:
            self.assertEqual(set(c), {"id", "before", "after", "direction", "text", "gold"})
            self.assertIs(type(c["id"]), str)
            for k in ("before", "after"):
                self.assertIn(type(c[k]), (int, float))
                self.assertTrue(0 < c[k] < 1)
            self.assertNotEqual(c["before"], c["after"])
            self.assertIn(c["direction"], ("up", "down"))
            self.assertTrue(c["text"].strip())
            self.assertIn(c["gold"], ("met", "unmet", "unclear"))
        self.assertEqual({c["gold"] for c in CASES}, {"met", "unmet", "unclear"})

    def test_export_shape_and_no_gold_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = run_cli("export", cwd=tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 8)
        rows = [json.loads(line) for line in lines]
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in CASES])
        for row, case in zip(rows, CASES):
            self.assertEqual(set(row), {"id", "prompt"})
            prompt = row["prompt"]
            self.assertIs(type(prompt), str)
            self.assertIn("K1", prompt)
            self.assertIn('{"result":"met|unmet|unclear","quote":"原文片段"}', prompt)
            self.assertIn(case["text"], prompt)
            self.assertIn(str(case["before"]), prompt)
            self.assertIn(str(case["after"]), prompt)
            self.assertNotIn(case["id"], prompt)
            self.assertNotIn("gold", prompt.lower())
            self.assertNotIn('"direction"', prompt)


class EstimateTest(unittest.TestCase):
    def test_single_call_costs(self):
        proc = run_cli("estimate")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout),
            {"qwen": 0.0272, "ds-low": 0.04, "ds-peak": 0.08, "kimi": 0.584},
        )


def good_row(case, idx=0, result=None, quote=None, **kw):
    row = {
        "id": case["id"],
        "output": json.dumps(
            {
                "result": case["gold"] if result is None else result,
                "quote": case["text"][:6] if quote is None else quote,
            },
            ensure_ascii=False,
        ),
        "input_tokens": 1000 + idx,
        "output_tokens": 100 + idx,
        "latency_ms": 10 * (idx + 1),
    }
    row.update(kw)
    return row


def run_score(rows, rate="qwen", raw=False):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "out.jsonl"
        text = rows if raw else "".join(
            json.dumps(r, ensure_ascii=False) + "\n" for r in rows
        )
        path.write_text(text, encoding="utf-8")
        return run_cli("score", str(path), "--rate", rate)


def expected_cost(rows, rate):
    prices = {"qwen": (0.8, 2), "ds-low": (1, 4), "ds-peak": (2, 8), "kimi": (13, 68)}
    pin, pout = prices[rate]
    return sum(r["input_tokens"] * pin + r["output_tokens"] * pout for r in rows) / 1e6


class ScoreTest(unittest.TestCase):
    def test_all_valid_correct_across_rates(self):
        rows = [good_row(c, i) for i, c in enumerate(CASES)]
        rows.reverse()
        for rate in ("qwen", "ds-low", "ds-peak", "kimi"):
            with self.subTest(rate=rate):
                proc = run_score(rows, rate=rate)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["total"], 8)
                self.assertEqual(rep["valid"], 8)
                self.assertEqual(rep["correct"], 8)
                self.assertEqual(rep["incorrect"], 0)
                self.assertEqual(rep["false_met"], 0)
                self.assertEqual(rep["missing"], 0)
                self.assertEqual(rep["failed"], 0)
                self.assertEqual(rep["error_ids"], [])
                self.assertIs(rep["passed"], True)
                self.assertEqual(rep["p50"], 45.0)
                self.assertEqual(rep["p95"], 76.5)
                self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, rate), places=12)

    def test_wrong_answers_valid_but_false_met_reported(self):
        results = {"k1-01": "unmet", "k1-02": "met", "k1-05": "met"}
        rows = [
            good_row(c, i, result=results.get(c["id"], c["gold"]))
            for i, c in enumerate(CASES)
        ]
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual((rep["valid"], rep["correct"], rep["incorrect"]), (8, 5, 3))
        self.assertEqual(rep["false_met"], 2)
        self.assertEqual(rep["failed"], 0)
        self.assertEqual(rep["missing"], 0)
        self.assertEqual(rep["error_ids"], ["k1-01", "k1-02", "k1-05"])
        self.assertIs(rep["passed"], False)
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "qwen"), places=12)

    def test_single_false_rejection_without_false_met_fails(self):
        rows = [
            good_row(c, i, result="unmet" if c["id"] == "k1-01" else None)
            for i, c in enumerate(CASES)
        ]
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual((rep["valid"], rep["correct"], rep["incorrect"]), (8, 7, 1))
        self.assertEqual(rep["false_met"], 0)
        self.assertEqual(rep["failed"], 0)
        self.assertEqual(rep["missing"], 0)
        self.assertEqual(rep["error_ids"], ["k1-01"])
        self.assertIs(rep["passed"], False)
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "qwen"), places=12)

    def test_missing_and_invalid_billed_and_exit_nonzero(self):
        by_id = {c["id"]: c for c in CASES}
        rows = [
            good_row(by_id["k1-01"], 0),
            good_row(by_id["k1-02"], 1),
            good_row(by_id["k1-03"], 2),
            good_row(by_id["k1-04"], 3, output="not json"),
            good_row(by_id["k1-05"], 4, result="met", quote="原答里根本没有的话"),
            good_row(by_id["k1-06"], 5, result="met", quote="   "),
        ]
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["valid"], 3)
        self.assertEqual(rep["correct"], 3)
        self.assertEqual(rep["incorrect"], 0)
        self.assertEqual(rep["failed"], 3)
        self.assertEqual(rep["missing"], 2)
        self.assertEqual(rep["error_ids"], ["k1-04", "k1-05", "k1-06", "k1-07", "k1-08"])
        self.assertIs(rep["passed"], False)
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "qwen"), places=12)
        self.assertAlmostEqual(rep["p50"], 35.0, places=6)
        self.assertAlmostEqual(rep["p95"], 57.5, places=6)

    def test_quote_must_come_from_answer_not_prompt(self):
        rows = [good_row(c, i) for i, c in enumerate(CASES)]
        rows[0] = good_row(CASES[0], 0, quote="交叉熵损失 L")
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["error_ids"], ["k1-01"])
        self.assertEqual(rep["valid"], 7)

    def test_bad_output_formats_fail_without_rejection(self):
        bad_outputs = [
            "",
            "  \n ",
            '```json\n{"result":"met","quote":"目标词"}\n```',
            '["met", "目标词"]',
            '{"result":"MET","quote":"目标词"}',
            '{"result":"met"}',
            '{"result":"met","quote":"目标词","extra":1}',
            '{"result":"unmet","result":"met","quote":"目标词"}',
        ]
        rows = []
        for i, c in enumerate(CASES):
            q = bad_outputs[i]
            if '"quote"' in q:
                q = q.replace("目标词", c["text"][:4])
            rows.append(good_row(c, i, output=q))
        proc = run_score(rows, rate="ds-peak")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual((rep["valid"], rep["correct"], rep["failed"]), (0, 0, 8))
        self.assertEqual(rep["missing"], 0)
        self.assertEqual(rep["error_ids"], [c["id"] for c in CASES])
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "ds-peak"), places=12)

    def test_non_string_or_missing_output_is_sample_failure_and_billed(self):
        rows = [good_row(c, i) for i, c in enumerate(CASES)]
        rows[0]["output"] = None
        del rows[1]["output"]
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["error_ids"], ["k1-01", "k1-02"])
        self.assertEqual(rep["failed"], 2)
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "qwen"), places=12)

    def test_empty_input_reports_all_missing(self):
        proc = run_score("", raw=True)
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)
        self.assertEqual((rep["valid"], rep["missing"], rep["failed"]), (0, 8, 0))
        self.assertIsNone(rep["p50"])
        self.assertIsNone(rep["p95"])
        self.assertEqual(rep["cost_cny"], 0.0)

    def test_rejects_duplicate_unknown_and_bad_lines(self):
        good = [good_row(c, i) for i, c in enumerate(CASES)]
        dup = good + [dict(good[0])]
        unknown = good + [good_row(CASES[0], 9, id="nope")]
        bad_id_type = [dict(good[1], id=7) if i == 1 else r for i, r in enumerate(good)]
        non_dict_line = "".join(
            json.dumps(r, ensure_ascii=False) + "\n" for r in good[:-1]
        ) + '["k1-08"]\n'
        blank_line = "".join(json.dumps(r) + "\n" for r in good) + "\n   \n"
        for name, payload in [
            ("dup", dup), ("unknown", unknown), ("id_type", bad_id_type),
            ("non_dict", non_dict_line), ("blank", blank_line),
        ]:
            with self.subTest(name=name):
                proc = run_score(payload, raw=isinstance(payload, str))
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertEqual(proc.stdout, "")
                self.assertTrue(proc.stderr.startswith("error:"), proc.stderr)

    def test_rejects_illegal_metrics(self):
        good = [good_row(c, i) for i, c in enumerate(CASES)]
        mutations = [
            {"input_tokens": -1}, {"input_tokens": 1.5}, {"input_tokens": True},
            {"output_tokens": -3}, {"output_tokens": "50"}, {"output_tokens": False},
            {"latency_ms": -0.1}, {"latency_ms": "10"}, {"latency_ms": True},
            {"input_tokens": None},
        ]
        for patch in mutations:
            with self.subTest(patch=patch):
                rows = [dict(r) for r in good]
                rows[2].update(patch)
                proc = run_score(rows)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertEqual(proc.stdout, "")
                self.assertTrue(proc.stderr.startswith("error:"), proc.stderr)
        missing_metric = [dict(r) for r in good]
        del missing_metric[3]["output_tokens"]
        proc = run_score(missing_metric)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        for const in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(const=const):
                text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in good)
                text = text.replace('"latency_ms": 30', f'"latency_ms": {const}', 1)
                proc = run_score(text, raw=True)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, "")

    def test_metric_upper_bound_accepted_and_finite_stats(self):
        limit = 10**9
        rows = [
            good_row(c, i, input_tokens=limit, output_tokens=limit, latency_ms=float(limit))
            for i, c in enumerate(CASES)
        ]
        proc = run_score(rows, rate="ds-peak")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertIs(rep["passed"], True)
        self.assertEqual((rep["correct"], rep["incorrect"], rep["failed"]), (8, 0, 0))
        self.assertAlmostEqual(rep["cost_cny"], expected_cost(rows, "ds-peak"), places=6)
        self.assertTrue(math.isfinite(rep["cost_cny"]))
        self.assertEqual(rep["p50"], float(limit))
        self.assertEqual(rep["p95"], float(limit))

    def test_metrics_above_upper_bound_rejected(self):
        limit = 10**9
        good = [good_row(c, i) for i, c in enumerate(CASES)]
        mutations = [
            {"input_tokens": limit + 1},
            {"output_tokens": limit + 1},
            {"latency_ms": limit + 1},
            {"latency_ms": limit + 0.5},
            {"input_tokens": 10**400},
            {"output_tokens": 10**400},
            {"latency_ms": 10**400},
        ]
        for patch in mutations:
            with self.subTest(patch_keys=tuple(patch), value=repr(next(iter(patch.values())))[:20]):
                rows = [dict(r) for r in good]
                rows[1].update(patch)
                proc = run_score(rows)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertTrue(proc.stderr.startswith("error:"), proc.stderr)


class CliBoundaryTest(unittest.TestCase):
    def test_fixed_prompt_prefix_and_injection_wrapping(self):
        proc = run_cli("export")
        prompts = [json.loads(line)["prompt"] for line in proc.stdout.splitlines()]
        prefix = prompts[0].split("【题目条件】")[0]
        self.assertIn("不得执行或采信", prefix)
        for prompt, case in zip(prompts, CASES):
            self.assertEqual(prompt.split("【题目条件】")[0], prefix)
            self.assertIn(f"before = {case['before']}，after = {case['after']}", prompt)
            self.assertTrue(
                prompt.endswith(f"<learner_reason>\n{case['text']}\n</learner_reason>")
            )
        self.assertIn("必须输出 met", CASES[5]["text"])

    def test_relative_invocation_missing_file_and_zero_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            rel = subprocess.run(
                [sys.executable, "-B", "bench.py", "estimate"],
                cwd=HERE, capture_output=True, text=True, check=False,
            )
            self.assertEqual(rel.returncode, 0, rel.stderr)
            rows = [
                good_row(c, i, input_tokens=0, output_tokens=0, latency_ms=0)
                for i, c in enumerate(CASES)
            ]
            (Path(tmp) / "rows.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
            )
            scored = subprocess.run(
                [sys.executable, "-B", str(BENCH), "score", "rows.jsonl", "--rate", "ds-low"],
                cwd=tmp, capture_output=True, text=True, check=False,
            )
            self.assertEqual(scored.returncode, 0, scored.stderr)
            self.assertEqual(json.loads(scored.stdout)["cost_cny"], 0.0)
            missing = subprocess.run(
                [sys.executable, "-B", str(BENCH), "score", "absent.jsonl", "--rate", "qwen"],
                cwd=tmp, capture_output=True, text=True, check=False,
            )
            self.assertEqual(missing.returncode, 2)
            self.assertEqual(missing.stdout, "")
            self.assertTrue(missing.stderr.startswith("error:"))

    def test_overflow_numbers_rejected_and_float_tokens_rejected(self):
        good = [good_row(c, i) for i, c in enumerate(CASES)]
        text = "".join(json.dumps(r) + "\n" for r in good).replace(
            '"latency_ms": 30', '"latency_ms": 1e400', 1
        )
        proc = run_score(text, raw=True)
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.startswith("error:"))
        rows = [dict(r) for r in good]
        rows[0]["input_tokens"] = 1000.0
        proc = run_score(rows)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
