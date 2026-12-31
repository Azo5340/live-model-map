import contextlib
import functools
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import eval_runner  # noqa: E402
import evaluate  # noqa: E402
from eval_problems import Problem, Question  # noqa: E402
from eval_runner import MAX_TOKENS, ClientError, FakeClient  # noqa: E402

PROBLEMS = [Problem(f"{i}:0", f"K{i}?", float(i), f"M{i}?", float(i + 50)) for i in range(4)]
HARDER = [Question(f"{i}:0", "p2", f"H{i}?", float(i + 90)) for i in range(3)]
PER_MODEL = 4 * 2 + 3  # questions each model is asked
# Models 0-4 are on OpenRouter; model 5 (the most downloaded) is not.
CATALOGUE = {f"org/model-{i}": {"openrouter_id": f"org/m{i}", "price": (1e-7, 4e-7, 0.0)} for i in range(5)}


def map_node(i, downloads):
    return {"id": f"org/model-{i}", "name": f"model-{i}", "usage": {"download_count_24h": downloads},
            "metrics": {"elo_score": None}}


def flaky(failing):
    """The fake model, except that every call to the listed OpenRouter ids fails."""
    class Flaky(FakeClient):
        def ask(self, openrouter_id, prompt):
            if openrouter_id in failing:
                raise ClientError("HTTP 503")
            return super().ask(openrouter_id, prompt)
    return Flaky


class EvaluateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        tmp = Path(self.dir.name)
        models_file = tmp / "models.json"
        models_file.write_text(json.dumps({"nodes": [map_node(i, 1000 * (i + 1)) for i in range(6)]}))
        self.models_url = models_file.as_uri()
        self.out = tmp / "eval"

    def tearDown(self):
        self.dir.cleanup()

    def answers(self):
        return [json.loads(line) for line in (self.out / "answers.jsonl").read_text().splitlines()]

    def run_main(self, *args, budget="10", client=FakeClient):
        """A dry run on the fake problems and catalogue, with no pause between retries; returns what it printed."""
        printed = io.StringIO()
        with mock.patch.object(evaluate, "load_problems", return_value=PROBLEMS), \
                mock.patch.object(evaluate, "load_harder", return_value=HARDER), \
                mock.patch.object(evaluate, "fetch_catalogue", return_value=CATALOGUE), \
                mock.patch.object(evaluate, "fetch_claimed", return_value={}), \
                mock.patch.object(evaluate, "FakeClient", client), \
                mock.patch.object(evaluate, "run", functools.partial(eval_runner.run, pause=lambda seconds: None)), \
                contextlib.redirect_stdout(printed):
            evaluate.main(["--models-url", self.models_url, "--out", str(self.out), "--dry-run",
                           "--budget", budget, *args])
        return printed.getvalue()

    def test_dry_run_end_to_end(self):
        printed = self.run_main("--top", "3")
        summary = json.loads((self.out / "eval.json").read_text())
        self.assertEqual(len(self.answers()), 3 * PER_MODEL)
        self.assertEqual(sorted(summary["models"]), ["org/model-2", "org/model-3", "org/model-4"])
        self.assertEqual((summary["problems"], summary["harder"]), (4, 3))
        self.assertIn(f"3 models, {3 * PER_MODEL} answers ({3 * PER_MODEL} new), $0.03 spent of $10.00", printed)

    def test_model_out_of_the_top_gets_only_its_cut_off_replies_asked_again(self):
        self.out.mkdir()
        # Tested earlier, now below the top 3: model-0 is still served, model-5 never was.
        old = [{"model_id": m, "pid": "1:0", "variant": "known", "correct": False, "truncated": True,
                "cost": 0.01} for m in ("org/model-0", "org/model-5")]
        (self.out / "answers.jsonl").write_text("".join(json.dumps(a) + "\n" for a in old))
        self.run_main("--top", "3")
        lines = self.answers()
        new = [a for a in lines[2:] if a["model_id"] in ("org/model-0", "org/model-5")]
        self.assertEqual([(a["model_id"], a["pid"], a["variant"]) for a in new], [("org/model-0", "1:0", "known")])
        self.assertEqual(len(lines), 2 + 3 * PER_MODEL + 1)

    def test_earlier_runs_count_against_the_budget(self):
        self.out.mkdir()
        old = {"model_id": "org/model-0", "pid": "0:0", "variant": "known", "correct": True, "truncated": False,
               "max_tokens": MAX_TOKENS, "cost": 0.999}
        (self.out / "answers.jsonl").write_text(json.dumps(old) + "\n")
        self.run_main(budget="1")
        self.assertEqual(len(self.answers()), 1)  # $0.999 already spent: no call's worst case ($0.005) fits in $1

    def test_some_failed_calls_leave_the_run_green_but_logged(self):
        printed = self.run_main("--top", "3", client=flaky({"org/m4"}))
        self.assertEqual(sorted({a["model_id"] for a in self.answers()}), ["org/model-2", "org/model-3"])
        self.assertIn("org/model-4: left for the next run after 3 failed calls in a row "
                      "(last error: ClientError: HTTP 503)", printed)

    def test_every_call_failing_fails_the_run(self):
        with self.assertRaises(SystemExit) as stop:
            self.run_main("--top", "3", client=flaky({"org/m2", "org/m3", "org/m4"}))
        self.assertEqual(stop.exception.code, "Every call failed (9 calls): see the errors above.")
        self.assertTrue((self.out / "eval.json").exists())  # the summary is still written first

    def test_nothing_to_ask_is_not_a_failure(self):
        self.run_main("--top", "3")
        self.run_main("--top", "3", client=flaky({"org/m2", "org/m3", "org/m4"}))  # every question already answered
        self.assertEqual(len(self.answers()), 3 * PER_MODEL)

    def test_catalogue_prefers_paid_listings_and_skips_unusable_ones(self):
        listing = {"data": [
            {"id": "org/a", "hugging_face_id": "Org/A", "pricing": {
                "prompt": "0.000001", "completion": "0.000002", "internal_reasoning": "0.000005", "request": "0.01"}},
            {"id": "org/a:free", "hugging_face_id": "Org/A", "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "router/x", "hugging_face_id": "x/y", "pricing": {"prompt": "-1", "completion": "-1"}},
            {"id": "org/no-hf", "pricing": {"prompt": "0", "completion": "0"}},
        ]}
        with mock.patch.object(evaluate, "get_json", return_value=listing):
            self.assertEqual(evaluate.fetch_catalogue(),
                             {"org/a": {"openrouter_id": "org/a", "price": (1e-6, 5e-6, 0.01)}})

    def test_claimed_gsm8k_from_model_index(self):
        card = {"model-index": [{"results": [
            {"dataset": {"name": "MMLU", "type": "mmlu"}, "metrics": [{"type": "acc", "value": 70}]},
            {"dataset": {"name": "GSM8K (5-shot)", "type": "gsm8k"}, "metrics": [{"type": "acc", "value": 92.5}]},
        ]}]}
        self.assertEqual(evaluate.claimed_gsm8k(card), 0.925)

    def test_claimed_gsm8k_missing(self):
        self.assertIsNone(evaluate.claimed_gsm8k({}))
        self.assertIsNone(evaluate.claimed_gsm8k({"model-index": [{"results": [{"dataset": "bad"}]}]}))

    def test_budget_falls_back_to_env_then_default(self):
        with mock.patch.dict("os.environ", {"EVAL_BUDGET_USD": "4"}):
            self.assertEqual(evaluate.budget_from(None), 4.0)
        with mock.patch.dict("os.environ", {"EVAL_BUDGET_USD": ""}):
            self.assertEqual(evaluate.budget_from(None), 10.0)
        self.assertEqual(evaluate.budget_from(2.5), 2.5)


if __name__ == "__main__":
    unittest.main()
