"""Pure offline unit tests for replay rules, hashing and strict schemas."""

import math
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from learning import k1
from learning.hashing import generate_token, hash_token, request_fingerprint


class PureK1Tests(unittest.TestCase):
    def test_expected_direction_math(self):
        self.assertEqual(k1.expected_direction(0.7, 0.3), "up")
        self.assertEqual(k1.expected_direction(0.2, 0.4), "down")
        self.assertEqual(k1.expected_direction(0.15, 0.55), "down")
        self.assertEqual(k1.expected_direction(0.5, 0.1), "up")
        # Loss L = -ln(p): direction matches monotonicity of negative log.
        for before in (0.1, 0.25, 0.5, 0.8):
            for after in (0.05, 0.3, 0.6, 0.9):
                if before == after:
                    continue
                loss_up = (-math.log(after)) > (-math.log(before))
                self.assertEqual(k1.expected_direction(before, after), "up" if loss_up else "down")

    def test_expected_direction_rejects_invalid(self):
        for bad in [(0, 0.5), (1.0, 0.5), (0.5, 0.5), (-0.1, 0.4), (0.2, 1.5), (True, 0.4), ("0.2", 0.4), (float("nan"), 0.4), (float("inf"), 0.4)]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    k1.expected_direction(*bad)

    def test_catalog_public_private_separation_and_fingerprints(self):
        self.assertGreaterEqual(len(k1.CATALOG), 4)
        fps = {item["condition_fingerprint"] for item in k1.CATALOG}
        self.assertEqual(len(fps), len(k1.CATALOG))
        keys = {item["key"] for item in k1.CATALOG}
        self.assertEqual(len(keys), len(k1.CATALOG))
        for item in k1.CATALOG:
            self.assertEqual(item["skill"], "K1")
            self.assertEqual(item["kind"], "assessment")
            self.assertEqual(item["rubric_version"], "K1@1")
            self.assertIsInstance(item["prompt"], str)
            self.assertTrue(item["prompt"].strip())
            self.assertNotIn("expected_direction", item["prompt"])
            self.assertNotIn("private_spec", item["prompt"])
            ps = item["private_spec"]
            self.assertEqual(ps["expected_direction"], k1.expected_direction(ps["before"], ps["after"]))
            # Prompt must not spell out its own direction conclusion.
            for giveaway in ("损失变大，因为", "损失变小，因为", "正确答案是", "应选"):
                self.assertNotIn(giveaway, item["prompt"])

    def test_pick_catalog_entry_avoids_repeats(self):
        a = k1.pick_catalog_entry()
        b = k1.pick_catalog_entry(avoid_fingerprint=a["condition_fingerprint"])
        self.assertNotEqual(a["condition_fingerprint"], b["condition_fingerprint"])
        used = {item["condition_fingerprint"] for item in k1.CATALOG}
        fallback = k1.pick_catalog_entry(exclude_fingerprints=used, avoid_fingerprint=a["condition_fingerprint"])
        self.assertNotEqual(fallback["condition_fingerprint"], a["condition_fingerprint"])

    def test_never_grants_mastery_or_independence(self):
        item = k1.CATALOG[0]
        ps = item["private_spec"]
        correct = ps["expected_direction"]
        wrong = "up" if correct == "down" else "down"
        seen_states = set()
        for direction in (correct, wrong):
            for help_state in ("none", "hint", "example", "review", "ask", "mixed", "unknown", "external"):
                for declared in ("none", "guessed", "external", "unknown", "hint"):
                    for withdrawn in (False, True):
                        for novel in (True, False):
                            out = k1.compute_replay_assessment(
                                {
                                    "direction": direction,
                                    "help_state": help_state,
                                    "declared_help": declared,
                                    "withdrawn": withdrawn,
                                    "novel": novel,
                                },
                                ps,
                            )
                            self.assertIn(out["classification"], ("pending", "partial", "review"))
                            self.assertEqual(out["mode"], "replay")
                            seen_states.add(out["classification"])
                            self.assertEqual(out["items"][0], {"id": "direction", "result": "met" if direction == correct else "unmet"})
                            self.assertEqual(out["items"][1], {"id": "reason", "result": "unclear"})
                            self.assertNotIn("quote", out["items"][1])
        self.assertTrue({"pending", "partial", "review"}.issubset(seen_states))

    def test_help_exposure_conservative_states(self):
        self.assertEqual(k1.compute_help_state([{"kind": "hint", "delivery_status": "failed"}]), "none")
        self.assertEqual(k1.compute_help_state([{"kind": "hint", "delivery_status": "unknown"}]), "unknown")
        self.assertEqual(k1.compute_help_state([{"kind": "hint", "delivery_status": "delivered"}]), "hint")
        self.assertEqual(
            k1.compute_help_state([
                {"kind": "hint", "delivery_status": "delivered"},
                {"kind": "example", "delivery_status": "delivered"},
            ]),
            "mixed",
        )
        self.assertEqual(k1.compute_help_state([{"kind": "ask", "delivery_status": "delivered"}]), "ask")
        self.assertEqual(k1.compute_help_state([], "external_help"), "external")
        self.assertEqual(k1.compute_help_state([], "unknown"), "unknown")
        # Hint content never states loss direction outright.
        for kind in ("hint", "example", "review"):
            text = k1.help_content(kind)
            self.assertNotIn("损失变大", text)
            self.assertNotIn("损失变小", text)
        with self.assertRaises(ValueError):
            k1.help_content("answer")

    def test_hashing_and_tokens(self):
        t1 = generate_token()
        t2 = generate_token()
        self.assertNotEqual(t1, t2)
        self.assertGreaterEqual(len(t1), 40)
        self.assertEqual(hash_token(t1), hash_token(t1))
        self.assertEqual(len(hash_token(t1)), 64)
        self.assertNotEqual(hash_token(t1), t1)
        self.assertNotIn(t1, hash_token(t1))
        f1 = request_fingerprint({"a": 1, "b": {"x": [1, 2], "y": "中"}})
        f2 = request_fingerprint({"b": {"y": "中", "x": [1, 2]}, "a": 1})
        f3 = request_fingerprint({"a": 2, "b": {"x": [1, 2], "y": "中"}})
        self.assertEqual(f1, f2)
        self.assertNotEqual(f1, f3)


class StrictSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from learning import schemas  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("pydantic not installed in this interpreter") from exc

    def test_valid_envelopes(self):
        from learning.schemas import DraftIn, EventIn, GoalCreateIn

        g = GoalCreateIn.model_validate({"event_id": "e1", "text": "我想学 K1"})
        self.assertEqual(g.locale, None)
        s = EventIn.model_validate(
            {
                "event_id": "e2",
                "expected_learning_revision": 12,
                "task_id": "q-7",
                "task_version": 1,
                "type": "submit",
                "payload": {"direction": "up", "text": "理由", "declared_help": "none"},
            }
        )
        self.assertEqual(s.normalized_payload()["direction"], "up")
        for t, payload in [
            ("pause", {}),
            ("resume", {"checkpoint_ref": "stop-1"}),
            ("ask", {"text": "问个问题"}),
            ("change_goal", {"text": "改目标"}),
            ("correct", {"attempt_id": "a1", "reason": "guessed"}),
            ("help", {"kind": "hint"}),
            ("retry", {"failed_run_id": "r1"}),
        ]:
            body = {"event_id": f"id-{t}", "type": t, "expected_learning_revision": 1, "payload": payload}
            if t == "help":
                body["task_id"] = "q-7"
                body["task_version"] = 1
            obj = EventIn.model_validate(body)
            self.assertEqual(obj.type, t)
        d = DraftIn.model_validate({"event_id": "d1", "task_version": 1, "draft_revision": 0, "text": ""})
        self.assertEqual(d.text, "")

    def test_invalid_envelopes_strictly_rejected(self):
        from pydantic import ValidationError

        from learning.schemas import DraftIn, EventIn, GoalCreateIn

        bad_events = [
            {"event_id": "e", "type": "experiment", "task_id": "q", "task_version": 1, "payload": {"tool": "loss_step@1", "version": 1, "input": {}}},
            {"event_id": "e", "type": "future_event", "payload": {}},
            {"event_id": "e", "type": "", "payload": {}},
            {"event_id": "", "type": "ask", "payload": {"text": "x"}},
            {"event_id": "   ", "type": "ask", "payload": {"text": "x"}},
            {"event_id": "e\x00", "type": "ask", "payload": {"text": "x"}},
            {"event_id": "e", "type": "ask", "payload": {"text": ""}},
            {"event_id": "e", "type": "ask", "payload": {"text": "   "}},
            {"event_id": "e", "type": "ask", "payload": {"text": "x", "rogue": 1}},
            {"event_id": "e", "type": "ask", "rogue": 1, "payload": {"text": "x"}},
            {"event_id": "e", "type": "ask", "expected_learning_revision": "1", "payload": {"text": "x"}},
            {"event_id": "e", "type": "ask", "expected_learning_revision": True, "payload": {"text": "x"}},
            {"event_id": "e", "type": "ask", "expected_learning_revision": 0, "payload": {"text": "x"}},
            {"event_id": "e", "type": "submit", "task_id": "q", "task_version": 1, "payload": {"direction": "sideways", "text": "x"}},
            {"event_id": "e", "type": "submit", "task_id": "q", "task_version": 1, "payload": {"direction": "up"}},
            {"event_id": "e", "type": "submit", "task_id": "q", "payload": {"direction": "up", "text": "x"}},
            {"event_id": "e", "type": "submit", "task_id": "q", "task_version": 1, "payload": "not-dict"},
            {"event_id": "e", "type": "help", "task_id": "q", "task_version": 1, "payload": {"kind": "answer"}},
            {"event_id": "e", "type": "help", "payload": {"kind": "hint"}},
            {"event_id": "e", "type": "correct", "payload": {"attempt_id": "a"}},
            {"event_id": "e", "type": "correct", "payload": {"attempt_id": "a", "reason": "  "}},
            {"event_id": "e", "type": "pause", "payload": {"checkpoint_ref": 5}},
            {"event_id": "e", "type": "pause", "payload": {"checkpoint_ref": "a", "checkpoint_id": "b"}},
            {"event_id": "e", "type": "retry", "payload": {}},
            {"event_id": "e", "type": "ask", "task_version": 1, "payload": {"text": "x"}},
        ]
        for body in bad_events:
            with self.subTest(body=body):
                with self.assertRaises(ValidationError):
                    EventIn.model_validate(body)

        for body in [
            {"event_id": "e", "text": ""},
            {"event_id": "e", "text": "ok", "locale": "!!bad locale!!"},
            {"event_id": "e", "text": "ok", "locale": 5},
            {"event_id": "e", "text": "ok", "extra": 1},
        ]:
            with self.assertRaises(ValidationError):
                GoalCreateIn.model_validate(body)

        for body in [
            {"event_id": "d", "task_version": 1, "draft_revision": -1, "text": "x"},
            {"event_id": "d", "task_version": 1, "draft_revision": "0", "text": "x"},
            {"event_id": "d", "task_version": 1, "draft_revision": True, "text": "x"},
            {"event_id": "d", "task_version": 0, "draft_revision": 0, "text": "x"},
            {"event_id": "d", "task_version": 1, "draft_revision": 0, "text": "x", "extra": "y"},
        ]:
            with self.assertRaises(ValidationError):
                DraftIn.model_validate(body)


if __name__ == "__main__":
    unittest.main()
