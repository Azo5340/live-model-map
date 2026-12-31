import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import eval_runner  # noqa: E402
from eval_problems import PROMPT, Problem  # noqa: E402
from eval_runner import (  # noqa: E402
    MAX_FAILURES, MAX_TOKENS, PROMPT_TOKENS_BOUND, RETRY_PAUSE, ClientError, FakeClient, OpenRouterClient,
    current_answers, load_answers, run, spent_so_far,
)

PROBLEMS = [Problem(f"{i}:0", f"K{i}?", float(i), f"M{i}?", float(i + 100)) for i in range(5)]
QUESTIONS = [q for p in PROBLEMS for q in p.questions()]
GOLD = {PROMPT.format(question=q.text): q.gold for q in QUESTIONS}
NO_PAUSE = {"pause": lambda seconds: None}
# worst case per call = 1e-6 * PROMPT_TOKENS_BOUND + COMPLETION * MAX_TOKENS + 0 (request fee) = 0.0300
COMPLETION = (0.0300 - 1e-6 * PROMPT_TOKENS_BOUND) / MAX_TOKENS
PRICE = {"or/a": (1e-6, COMPLETION, 0.0), "or/b": (1e-6, COMPLETION, 0.0)}
PRICE_4 = {f"or/{m}": PRICE["or/a"] for m in "abcd"}


def todo(models=("a",), problems=PROBLEMS, variants=("known", "modified")):
    return [(m, f"or/{m}", q) for m in models for p in problems for q in p.questions() if q.variant in variants]


class ScriptedClient:
    """Replies with `text`, or by default with the right answer; fails the calls chosen per test."""

    def __init__(self, cost=0.001, finish="stop", text=None, fail_for=(), fail_calls=(), error=None):
        self.cost, self.finish, self.text, self.calls = cost, finish, text, 0
        self.fail_for = fail_for  # OpenRouter ids whose every call fails
        self.fail_calls = set(fail_calls)  # call numbers (from 1) that fail, whatever the model
        self.error = error or ClientError("HTTP 429")
        self.lock = threading.Lock()

    def ask(self, openrouter_id, prompt):
        with self.lock:
            self.calls += 1
            call = self.calls
        if openrouter_id in self.fail_for or call in self.fail_calls:
            raise self.error
        text = f"Answer: {GOLD[prompt]:g}" if self.text is None else self.text
        return {"text": text, "finish_reason": self.finish, "cost": self.cost,
                "prompt_tokens": 100, "completion_tokens": 200}


class RunTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "answers.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def run_quietly(self, client, todo_list, **kwargs):
        """run() with what it prints captured: returns (result, printed text)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = run(client, todo_list, self.path, **{"budget": 10, "spent": 0.0, "price": PRICE, **kwargs})
        return result, out.getvalue()

    def test_default_reply_is_right(self):
        result = run(ScriptedClient(), todo(), self.path, budget=10, spent=0.0, price=PRICE)
        self.assertEqual([a["correct"] for a in load_answers(self.path)], [True] * 10)
        self.assertEqual((result.answered, result.failed, result.dropped), (10, 0, []))

    def test_stops_before_budget(self):
        client = ScriptedClient(cost=0.03)
        result = run(client, todo(), self.path, budget=0.1, spent=0.0, price=PRICE)
        self.assertEqual(client.calls, 3)
        self.assertEqual(len(load_answers(self.path)), 3)
        self.assertAlmostEqual(result.spent, 0.09)

    def test_resume_skips_done(self):
        run(FakeClient(1.0, 1.0, 0, QUESTIONS), todo(), self.path, budget=10, spent=0.0, price=PRICE)
        client = ScriptedClient()
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE)
        keys = [(a["model_id"], a["pid"], a["variant"]) for a in load_answers(self.path)]
        self.assertEqual(client.calls, 0)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 10)

    def test_each_answer_is_on_disk_before_the_next_call(self):
        path, on_disk = self.path, []

        class Peeking(ScriptedClient):
            def ask(self, openrouter_id, prompt):
                on_disk.append(len(load_answers(path)))
                return super().ask(openrouter_id, prompt)

        run(Peeking(), todo(problems=PROBLEMS[:3], variants=("known",)), path, budget=10, spent=0.0, price=PRICE)
        self.assertEqual(on_disk, [0, 1, 2])

    def test_missing_cost_counts_worst_case(self):
        result = run(ScriptedClient(cost=None), todo(problems=PROBLEMS[:1], variants=("known",)),
                     self.path, budget=10, spent=0.0, price=PRICE)
        self.assertAlmostEqual(result.spent, 0.0300, places=4)
        self.assertAlmostEqual(spent_so_far(load_answers(self.path)), 0.0300, places=4)

    def test_client_error_skips_model_keeps_others(self):
        client = ScriptedClient(fail_for=("or/a",))
        result, _ = self.run_quietly(client, todo(models=("a", "b")), **NO_PAUSE)
        answers = load_answers(self.path)
        self.assertEqual({a["model_id"] for a in answers}, {"b"})
        self.assertEqual(len(answers), 10)
        self.assertEqual(client.calls, MAX_FAILURES + 10)  # "a" is tried MAX_FAILURES times, then left
        self.assertEqual((result.answered, result.failed, result.dropped), (10, MAX_FAILURES, ["a"]))

    def test_dropped_model_is_reported_with_its_last_error(self):
        # One line for the model left; b's replies, which restate the problem, never reach the log.
        client = ScriptedClient(text="Janet has 16 eggs. Answer: 3", fail_for=("or/a",))
        _, printed = self.run_quietly(client, todo(models=("a", "b")), **NO_PAUSE)
        self.assertEqual(printed, f"a: left for the next run after {MAX_FAILURES} failed calls in a row "
                                  "(last error: ClientError: HTTP 429)\n")

    def test_unexpected_error_skips_model_keeps_others(self):
        client = ScriptedClient(fail_for=("or/a",), error=ConnectionResetError("reset"))
        result, printed = self.run_quietly(client, todo(models=("a", "b")), **NO_PAUSE)
        self.assertEqual({a["model_id"] for a in load_answers(self.path)}, {"b"})
        self.assertIn("(last error: ConnectionResetError: reset)", printed)

    def test_passing_error_is_retried(self):
        # One failed call (a rate limit, a timeout) doesn't drop the model for the whole run.
        pauses = []
        client = ScriptedClient(fail_calls={1})
        result = run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE, pause=pauses.append)
        self.assertEqual(len(load_answers(self.path)), 10)
        self.assertEqual(client.calls, 11)
        self.assertEqual(pauses, [RETRY_PAUSE])
        self.assertEqual((result.answered, result.failed, result.dropped), (10, 1, []))

    def test_only_failures_in_a_row_drop_a_model(self):
        # Two failures, a success, two more failures: never MAX_FAILURES in a row, and the pause grows each time.
        pauses = []
        client = ScriptedClient(fail_calls={1, 2, 4, 5})
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE, pause=pauses.append)
        self.assertEqual(len(load_answers(self.path)), 10)
        self.assertEqual(pauses, [RETRY_PAUSE, 2 * RETRY_PAUSE, RETRY_PAUSE, 2 * RETRY_PAUSE])

    def test_failed_call_gives_its_reservation_back(self):
        client = ScriptedClient(cost=0.03, fail_calls={1})
        run(client, todo(), self.path, budget=0.1, spent=0.0, price=PRICE, **NO_PAUSE)
        self.assertEqual(len(load_answers(self.path)), 3)

    def test_parallel_models_all_answered_once(self):
        run(ScriptedClient(), todo(models=("a", "b", "c", "d")), self.path, budget=10, spent=0.0, price=PRICE_4,
            workers=4)
        keys = [(a["model_id"], a["pid"], a["variant"]) for a in load_answers(self.path)]
        self.assertEqual(len(keys), 40)
        self.assertEqual(len(set(keys)), 40)

    def test_parallel_calls_keep_the_budget(self):
        # Every call is held until all 4 workers have checked the budget once (clock() runs at each
        # check), so all 4 decide while nothing is spent yet: only the amounts set aside for the calls
        # in flight can stop the 4th (4 × 0.03 > 0.1).
        checks, held = [0], threading.Condition()
        late = []

        def clock():
            with held:
                checks[0] += 1
                held.notify_all()
            return 0.0

        class Held(ScriptedClient):
            def ask(self, openrouter_id, prompt):
                with held:
                    if not held.wait_for(lambda: checks[0] >= 4, timeout=2):
                        late.append(openrouter_id)
                return super().ask(openrouter_id, prompt)

        client = Held(cost=0.03)
        result = run(client, todo(models=("a", "b", "c", "d")), self.path, budget=0.1, spent=0.0, price=PRICE_4,
                     workers=4, deadline=float("inf"), clock=clock)
        self.assertEqual(late, [])  # the 4 workers really ran at the same time
        self.assertEqual(client.calls, 3)
        self.assertLessEqual(result.spent, 0.1)

    def test_cut_off_reply_is_wrong_even_if_its_number_is_right(self):
        client = ScriptedClient(finish="length", text="Answer: 0")  # the gold of PROBLEMS[0] "known" is 0
        run(client, todo(problems=PROBLEMS[:1], variants=("known",)), self.path, budget=10, spent=0.0, price=PRICE)
        (answer,) = load_answers(self.path)
        self.assertEqual((answer["extracted"], answer["correct"], answer["truncated"]), (0.0, False, True))

    def test_reply_cut_off_by_a_lower_limit_is_asked_again(self):
        old = [  # saved before answers recorded their limit, so asked under the first one (4,000)
            {"model_id": "a", "pid": "0:0", "variant": "known", "correct": False, "truncated": True, "cost": 0.01},
            {"model_id": "a", "pid": "1:0", "variant": "known", "correct": False, "truncated": False, "cost": 0.01},
            {"model_id": "a", "pid": "2:0", "variant": "known", "correct": False, "truncated": True,
             "max_tokens": MAX_TOKENS, "cost": 0.01},
        ]
        self.path.write_text("".join(json.dumps(a) + "\n" for a in old))
        client = ScriptedClient()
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
        run(ScriptedClient(), todo(problems=PROBLEMS[:1], variants=("known",)), self.path, budget=10, spent=0.0,
            price=PRICE)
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

    def test_deadline_stops_the_run(self):
        ticks = iter(range(100))
        client = ScriptedClient()
        run(client, todo(), self.path, budget=10, spent=0.0, price=PRICE, deadline=2.5, clock=lambda: next(ticks))
        self.assertEqual(client.calls, 3)  # clock 0, 1, 2 < 2.5; stops at 3
        self.assertEqual(len(load_answers(self.path)), 3)

    def test_costlier_than_expected_raises_the_estimate(self):
        # Each call really costs 0.05 against an estimate of 0.03: the budget must still hold.
        client = ScriptedClient(cost=0.05)
        result = run(client, todo(), self.path, budget=0.14, spent=0.0, price=PRICE)
        self.assertLessEqual(result.spent, 0.14)
        self.assertEqual(client.calls, 2)

    def test_request_fee_counts_in_the_estimate(self):
        price = {"or/a": (1e-6, COMPLETION, 0.02)}  # worst case 0.05
        client = ScriptedClient(cost=None)
        result = run(client, todo(), self.path, budget=0.12, spent=0.0, price=price)
        self.assertEqual(client.calls, 2)
        self.assertAlmostEqual(result.spent, 0.10, places=4)


class OpenRouterClientTest(unittest.TestCase):
    def test_caps_the_provider_price_and_reads_the_reply(self):
        reply = {"choices": [{"message": {"content": "Answer: 4"}, "finish_reason": "stop"}],
                 "usage": {"cost": 0.002, "prompt_tokens": 50, "completion_tokens": 70}}
        with mock.patch.object(eval_runner, "fetch", return_value=json.dumps(reply).encode()) as fetch:
            out = OpenRouterClient("test-key", {"or/a": (1e-6, 4e-6, 0.0)}).ask("or/a", "What is 2 + 2?")
        body = json.loads(fetch.call_args.kwargs["data"])
        self.assertEqual(body["provider"]["max_price"], {"prompt": 1.0, "completion": 4.0, "request": 0.0})
        self.assertEqual(body["messages"][0]["content"], "What is 2 + 2?")
        self.assertEqual((body["model"], body["max_tokens"]), ("or/a", MAX_TOKENS))
        self.assertEqual(out, {"text": "Answer: 4", "finish_reason": "stop", "cost": 0.002,
                               "prompt_tokens": 50, "completion_tokens": 70})

    def test_error_reply_raises(self):
        reply = {"error": {"code": 402, "message": "Insufficient credits"}}
        with mock.patch.object(eval_runner, "fetch", return_value=json.dumps(reply).encode()):
            with self.assertRaises(ClientError):
                OpenRouterClient("test-key").ask("or/a", "Q")

    def test_network_error_raises(self):
        error = urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None)
        with mock.patch.object(eval_runner, "fetch", side_effect=error):
            with self.assertRaises(ClientError):
                OpenRouterClient("test-key").ask("or/a", "Q")


if __name__ == "__main__":
    unittest.main()
