"""Offline design checks. No model, HTTP server or production database."""
import json
import math
import unittest


def sigmoid(w):
    return 1 / (1 + math.exp(-w))


def loss_step(p, rate):
    for x, low, high in ((p, 0.001, 0.999), (rate, 0, 2)):
        if type(x) not in (float, int) or not low <= x <= high:
            raise ValueError("invalid experiment input")
    w = math.log(p / (1 - p))
    gradient = p - 1
    new_w = w - rate * gradient
    new_p = sigmoid(new_w)
    return dict(before=[w, p, -math.log(p)], gradient=gradient,
                after=[new_w, new_p, -math.log(new_p)])


# Reproduce the toy classifier from the interactive prototype.
ORDERS = {"A101": (1, 1), "A102": (1, 1), "A103": (0, 0), "A104": (0, 0),
          "A105": (1, 0), "A106": (0, 1)}
TEST = [(1, 1), (0, 0), (1, 0), (0, 1)]


def order_fit(ids):
    if (not isinstance(ids, list) or not ids or len(ids) > len(ORDERS)
            or any(type(i) is not str or i not in ORDERS for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("invalid training set")
    weights = [0., 0., 0.]

    def predict(paid, verified):
        return sigmoid(weights[0] + paid * weights[1] + verified * weights[2])

    for _ in range(500):
        gradient = [0., 0., 0.]
        for key in sorted(ids):
            paid, verified = ORDERS[key]
            error = predict(paid, verified) - verified
            for i, feature in enumerate((1, paid, verified)):
                gradient[i] += error * feature / len(ids)
        weights = [w - 0.7 * g for w, g in zip(weights, gradient)]
    results = [int(predict(*row) >= .5) for row in TEST]
    return dict(ids=sorted(ids), weights=weights, predictions=results,
                correct=sum(pred == row[1] for pred, row in zip(results, TEST)))


def classify(items, help_state="none", fresh=True, guessed=False):
    """Items are already validated criterion results, not user input."""
    if not items or any(value not in ("met", "unmet") for value in items):
        return "pending"
    if "unmet" in items:
        return "partial"
    if guessed or not fresh or help_state not in ("none", "hint", "example", "external", "review"):
        return "review"
    if help_state != "none":
        return "assisted"
    return "independent"


def evaluate_k1(task, answer, assessment, **conditions):
    """Evaluate direction deterministically. Semantic assessment is supplied by a fixture."""
    before, after = task["before"], task["after"]
    quote = assessment.get("quote")
    if (not 0 < before <= 1 or not 0 < after <= 1 or before == after
            or not isinstance(quote, str) or not quote.strip() or quote not in answer["text"]):
        return "pending"
    direction = "up" if after < before else "down"
    return classify(["met" if answer["direction"] == direction else "unmet",
                     assessment.get("result")], **conditions)


def apply_event(state, event_id, revision, kind, data):
    """Small deterministic replay of one correction branch, with JSON state."""
    request = [revision, kind, data]
    if event_id in state["events"]:
        if state["events"][event_id] != request:
            raise ValueError("id conflict")
        return state
    if revision != state["revision"]:
        raise ValueError("stale revision")
    if kind == "correct":
        attempt = state["attempts"][data["attempt_id"]]
        attempt["guessed"] = True
        if not any(not a.get("guessed") and a["result"] == "independent"
                   for a in state["attempts"].values()):
            if state["active"] != "recheck":
                state["return_to"] = state["active"]
            state["active"] = "recheck"
    elif kind == "evaluated" and state["active"] == "recheck":
        state["attempts"][event_id] = data
        if data["result"] == "independent":
            state["active"] = state.pop("return_to")
    else:
        raise ValueError("unexpected event")
    state["revision"] += 1
    state["events"][event_id] = request
    return state


class FirstLoop(unittest.TestCase):
    task = dict(before=.7, after=.3)
    answer = dict(direction="up", text="给正确词的概率降低了，所以损失变大。")
    reason = dict(result="met", quote="给正确词的概率降低了")

    def test_update(self):
        run = loss_step(.2, .8)
        self.assertAlmostEqual(run["gradient"], -.8)
        self.assertAlmostEqual(run["before"][2], 1.609438, places=6)
        for x, expected in zip(run["after"], [-.746294, .321629, 1.134356]):
            self.assertAlmostEqual(x, expected, places=6)

    def test_zero_rate(self):
        run = loss_step(.2, 0)
        self.assertEqual(run["before"], run["after"])

    def test_orders(self):
        baseline, expanded = order_fit(list(ORDERS)[:4]), order_fit(list(ORDERS))
        self.assertEqual([baseline["correct"], expanded["correct"]], [3, 4])
        self.assertEqual(expanded["predictions"], [1, 0, 0, 1])
        self.assertEqual(set(TEST), set(ORDERS.values()))

    def test_invalid_input(self):
        for args in [(0, .8), (.2, -1), (.2, math.nan), (.2, True)]:
            with self.assertRaises(ValueError):
                loss_step(*args)
        for ids in [[], ["B201"], ["A101", "A101"]]:
            with self.assertRaises(ValueError):
                order_fit(ids)

    def test_same_answer(self):
        for hint, expected in [("none", "independent"), ("hint", "assisted"),
                               ("review", "assisted"), ("external", "assisted"),
                               ("unknown", "review")]:
            self.assertEqual(evaluate_k1(self.task, self.answer, self.reason,
                                         help_state=hint), expected)

    def test_no_upgrade(self):
        self.assertEqual(classify(["met"], fresh=False), "review")
        self.assertEqual(classify(["met"], guessed=True), "review")
        self.assertEqual(classify(["met", "unmet"]), "partial")
        self.assertEqual(classify(["met", "unclear"]), "pending")

    def test_bad_quote_or_wrong_direction(self):
        self.assertEqual(evaluate_k1(self.task, self.answer, dict(self.reason, quote="虚构")), "pending")
        self.assertEqual(evaluate_k1(self.task, dict(self.answer, direction="down"),
                                     self.reason), "partial")

    def project(self):
        return dict(revision=8, active="project", events={},
                    attempts={"a1": dict(result="independent", answer=self.answer)},
                    project=dict(draft="先只改变付款条件", run_id="x-1",
                                 result=order_fit(list(ORDERS)[:4])))

    def test_correction_and_restore(self):
        state = self.project()
        original = json.dumps(state["project"])
        correction = ("e1", 8, "correct", dict(attempt_id="a1"))
        apply_event(state, *correction)
        state = json.loads(json.dumps(state))
        apply_event(state, *correction)
        self.assertEqual(state["revision"], 9)
        self.assertEqual(state["attempts"]["a1"]["answer"], self.answer)
        with self.assertRaisesRegex(ValueError, "id conflict"):
            apply_event(state, "e1", 8, "correct", dict(attempt_id="a2"))
        with self.assertRaisesRegex(ValueError, "stale revision"):
            apply_event(state, "old", 8, "evaluated", dict(result="independent"))
        apply_event(state, "e2", 9, "evaluated", dict(result="assisted"))
        self.assertEqual(state["active"], "recheck")
        apply_event(state, "e3", 10, "evaluated", dict(result="independent"))
        self.assertEqual(state["active"], "project")
        self.assertEqual(json.dumps(state["project"]), original)

    def test_other_support_survives(self):
        state = self.project()
        state["attempts"]["a2"] = dict(result="independent")
        apply_event(state, "e1", 8, "correct", dict(attempt_id="a1"))
        self.assertEqual(state["active"], "project")


if __name__ == "__main__":
    unittest.main(verbosity=2)
