import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from eval_problems import Problem  # noqa: E402
from eval_runner import (  # noqa: E402
    MAX_FAILURES, MAX_TOKENS, PROMPT_TOKENS_BOUND, ClientError, FakeClient, current_answers, load_answers, run,
    spent_so_far,
)

PROBLEMS = [Problem(f"{i}:0", f"K{i}?", float(i), f"M{i}?", float(i + 100)) for i in range(5)]
QUESTIONS = [q for p in PROBLEMS for q in p.questions()]
NO_PAUSE = {"pause": lambda seconds: None}
# worst case per call = 1e-6 * PROMPT_TOKENS_BOUND + COMPLETION * MAX_TOKENS + 0 (request fee) = 0.0300
COMPLETION = (0.0300 - 1e-6 * PROMPT_TOKENS_BOUND) / MAX_TOKENS
PRICE = {"or/a": (1e-6, COMPLETION, 0.0), "or/b": (1e-6, COMPLETION, 0.0)}


def todo(models=("a",), problems=PROBLEMS, variants=("known", "modified")):
    return [(m, f"or/{m}", q) for m in models for p in problems for q in p.questions() if q.variant in variants]


class ScriptedClient:
    """Answers correctly, with a fixed reply shape chosen per test."""

    def __init__(self, cost=0.001, finish="stop", text="Answer: {a}", fail_for=(), error=None, fail_first=0):
        self.cost, self.finish, self.text, self.fail_for, self.calls = cost, finish, text, fail_for, 0
        self.error = error or ClientError("HTTP 429")
        self.fail_first = fail_first  # the first n calls fail, whatever the model
        self.lock = threading.Lock()

    def ask(self, openrouter_id, prompt):
        with self.lock:
            self.calls += 1
            calls = self.calls
        if openrouter_id in self.fail_for or calls <= self.fail_first:
            raise self.error
        return {"text": self.text, "finish_reason": self.finish, "cost": self.cost,
                "prompt_tokens": 100, "completion_tokens": 200}


class RunTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "answers.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def test_stops_before_budget(self):
        client = ScriptedClient(cost=0.03)
        spent = run(client, todo(), self.path, budget=0.1, spent=0.0, price=PRICE)
        self.assertEqual(client.calls, 3)
        self.assertEqual(len(load_answers(self.path)), 3)
        self.assertAlmostEqual(spent, 0.09)

    def test_resume_skips_done(self):
        run(FakeClient(1.0, 1.0, 0, QUESTIONS), todo(), self.path, budget=10, spent=0.0, price=PRICE)
        client = ScriptedClient()
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE)
        keys = [(a["model_id"], a["pid"], a["variant"]) for a in load_answers(self.path)]
        self.assertEqual(client.calls, 0)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 10)

    def test_missing_cost_counts_worst_case(self):
        spent = run(ScriptedClient(cost=None), todo(problems=PROBLEMS[:1], variants=("known",)),
                    self.path, budget=10, spent=0.0, price=PRICE)
        self.assertAlmostEqual(spent, 0.0300, places=4)
        self.assertAlmostEqual(spent_so_far(load_answers(self.path)), 0.0300, places=4)

    def test_client_error_skips_model_keeps_others(self):
        client = ScriptedClient(fail_for=("or/a",))
        run(client, todo(models=("a", "b")), self.path, budget=10, spent=0.0, price=PRICE, **NO_PAUSE)
        answers = load_answers(self.path)
        self.assertEqual({a["model_id"] for a in answers}, {"b"})
        self.assertEqual(len(answers), 10)
        self.assertEqual(client.calls, MAX_FAILURES + 10)  # "a" is tried MAX_FAILURES times, then left

    def test_passing_error_is_retried(self):
        # One failed call (a rate limit, a timeout) no longer drops the model for the whole run.
        pauses = []
        client = ScriptedClient(fail_first=1)
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE, pause=pauses.append)
        self.assertEqual(len(load_answers(self.path)), 10)
        self.assertEqual(client.calls, 11)
        self.assertEqual(len(pauses), 1)

    def test_parallel_models_all_answered_once(self):
        client = ScriptedClient()
        run(client, todo(models=("a", "b", "c", "d")), self.path, budget=10, spent=0.0,
            price={f"or/{m}": PRICE["or/a"] for m in "abcd"}, workers=4)
        keys = [(a["model_id"], a["pid"], a["variant"]) for a in load_answers(self.path)]
        self.assertEqual(len(keys), 40)
        self.assertEqual(len(set(keys)), 40)

    def test_parallel_calls_keep_the_budget(self):
        # Each call may cost 0.03: with 4 models at once, the 4th call must not start (0.12 > 0.1).
        client = ScriptedClient(cost=0.03)
        spent = run(client, todo(models=("a", "b", "c", "d")), self.path, budget=0.1, spent=0.0,
                    price={f"or/{m}": PRICE["or/a"] for m in "abcd"}, workers=4)
        self.assertEqual(client.calls, 3)
        self.assertLessEqual(spent, 0.1)

    def test_truncated_reply_is_wrong(self):
        client = ScriptedClient(finish="length", text="Let me think step by step about")
        run(client, todo(problems=PROBLEMS[:1], variants=("known",)), self.path, budget=10, spent=0.0, price=PRICE)
        (answer,) = load_answers(self.path)
        self.assertEqual((answer["correct"], answer["truncated"], answer["extracted"]), (False, True, None))

    def test_reply_cut_off_by_a_lower_limit_is_asked_again(self):
        old = [  # saved before answers recorded their limit, so asked under the first one (4,000)
            {"model_id": "a", "pid": "0:0", "variant": "known", "correct": False, "truncated": True, "cost": 0.01},
            {"model_id": "a", "pid": "1:0", "variant": "known", "correct": False, "truncated": False, "cost": 0.01},
            {"model_id": "a", "pid": "2:0", "variant": "known", "correct": False, "truncated": True,
             "max_tokens": MAX_TOKENS, "cost": 0.01},
        ]
        self.path.write_text("".join(json.dumps(a) + "\n" for a in old))
        client = ScriptedClient(text="Answer: 0")
        run(client, todo(problems=PROBLEMS[:3], variants=("known",)), self.path, budget=10, spent=0.03, price=PRICE)
        self.assertEqual(client.calls, 1)  # only the reply cut off under the lower limit
        answers = load_answers(self.path)
        self.assertEqual(len(answers), 4)
        self.assertAlmostEqual(spent_so_far(answers), 0.031)  # the replaced call still counts
        current = {a["pid"]: a for a in current_answers(answers)}
        self.assertEqual((current["0:0"]["correct"], current["0:0"]["max_tokens"]), (True, MAX_TOKENS))
        run(client, todo(problems=PROBLEMS[:3], variants=("known",)), self.path, budget=10, spent=0.031, price=PRICE)
        self.assertEqual(client.calls, 1)  # never asked a third time

    def test_fake_client_grades_against_gold(self):
        run(FakeClient(1.0, 0.0, 0, QUESTIONS), todo(), self.path, budget=10, spent=0.0, price=PRICE)
        by_variant = {}
        for a in load_answers(self.path):
            by_variant.setdefault(a["variant"], []).append(a["correct"])
        self.assertEqual((all(by_variant["known"]), any(by_variant["modified"])), (True, False))

    def test_saved_line_has_every_field(self):
        run(ScriptedClient(), todo(problems=PROBLEMS[:1], variants=("known",)), self.path, budget=10, spent=0.0, price=PRICE)
        line = json.loads(self.path.read_text().splitlines()[0])
        self.assertEqual(set(line), {"model_id", "pid", "variant", "extracted", "gold", "correct",
                                     "truncated", "max_tokens", "cost", "tokens", "ts"})

    def test_reply_text_kept_out_of_the_public_file(self):
        # Replies often restate the problem, whose licence forbids sharing it.
        run(ScriptedClient(text="Janet has 16 eggs. Answer: 3"), todo(problems=PROBLEMS[:1], variants=("known",)),
            self.path, budget=10, spent=0.0, price=PRICE)
        self.assertNotIn("Janet", self.path.read_text())
        replies = self.path.with_name("replies.jsonl").read_text()
        self.assertIn("Janet", replies)

    def test_unexpected_error_skips_model_keeps_others(self):
        client = ScriptedClient(fail_for=("or/a",), error=ConnectionResetError("reset"))
        run(client, todo(models=("a", "b")), self.path, budget=10, spent=0.0, price=PRICE, **NO_PAUSE)
        self.assertEqual({a["model_id"] for a in load_answers(self.path)}, {"b"})

    def test_deadline_stops_the_run(self):
        ticks = iter(range(100))
        client = ScriptedClient()
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE, deadline=2.5, clock=lambda: next(ticks))
        self.assertEqual(client.calls, 3)  # clock 0, 1, 2 < 2.5; stops at 3
        self.assertEqual(len(load_answers(self.path)), 3)

    def test_costlier_than_expected_raises_the_estimate(self):
        # Each call really costs 0.05 against an estimate of 0.03: the budget must still hold.
        client = ScriptedClient(cost=0.05)
        spent = run(client, todo(), self.path, budget=0.14, spent=0.0, price=PRICE)
        self.assertLessEqual(spent, 0.14)
        self.assertEqual(client.calls, 2)

    def test_request_fee_counts_in_the_estimate(self):
        price = {"or/a": (1e-6, COMPLETION, 0.02)}  # worst case 0.05
        client = ScriptedClient(cost=None)
        spent = run(client, todo(), self.path, budget=0.12, spent=0.0, price=price)
        self.assertEqual(client.calls, 2)
        self.assertAlmostEqual(spent, 0.10, places=4)


if __name__ == "__main__":
    unittest.main()
