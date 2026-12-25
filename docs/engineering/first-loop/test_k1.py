import unittest

from verify import evaluate_k1


class EvaluateK1Test(unittest.TestCase):
    def setUp(self):
        self.task = {"before": 0.15, "after": 0.55}
        self.answer = {
            "direction": "down",
            "text": "目标概率从 0.15 上升到 0.55，交叉熵损失下降。",
        }
        self.assessment = {"result": "met", "quote": "目标概率从 0.15 上升到 0.55"}

    def test_valid_quote_and_down_is_independent(self):
        self.assertEqual(
            evaluate_k1(self.task, self.answer, self.assessment), "independent"
        )

    def test_same_answer_after_hint_is_assisted(self):
        self.assertEqual(
            evaluate_k1(self.task, self.answer, self.assessment, help_state="hint"),
            "assisted",
        )

    def test_direction_up_is_partial(self):
        answer = dict(self.answer, direction="up")
        self.assertEqual(
            evaluate_k1(self.task, answer, self.assessment), "partial"
        )

    def test_nonexistent_quote_is_pending(self):
        assessment = dict(self.assessment, quote="交叉熵损失上升")
        self.assertEqual(
            evaluate_k1(self.task, self.answer, assessment), "pending"
        )


if __name__ == "__main__":
    unittest.main()
