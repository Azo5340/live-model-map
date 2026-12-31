import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import eval_problems  # noqa: E402
from eval_problems import extract_answer, load_harder, load_problems, parse_gold  # noqa: E402

FAKE_ROWS = [
    {"id": str(i), "instance": 0, "question": f"Q{i}?", "answer": f"work\n#### {i * 10}",
     "original_id": str(100 + i), "original_question": f"O{i}?", "original_answer": f"w\n#### {i}"}
    for i in range(5)
]


class AnswerTest(unittest.TestCase):
    def test_answer_line_wins(self):
        self.assertEqual(extract_answer("so 3+4=7\nAnswer: 12"), 12.0)

    def test_last_answer_line_wins(self):
        self.assertEqual(extract_answer("Answer: 5\nWait, I misread.\nAnswer: 7"), 7.0)

    def test_last_number_without_an_answer_line(self):
        self.assertEqual(extract_answer("3 apples plus 4 apples make 7"), 7.0)

    def test_money_and_commas(self):
        self.assertEqual(extract_answer("The total is $1,250.50."), 1250.5)

    def test_no_number(self):
        self.assertIsNone(extract_answer("I cannot solve this"))

    def test_negative_and_percent(self):
        self.assertEqual(extract_answer("Answer: -15%"), -15.0)

    def test_bold_answer_line(self):
        self.assertEqual(extract_answer("steps 2 and 3\n**Answer:** 42"), 42.0)

    def test_empty_reply(self):
        self.assertIsNone(extract_answer(""))

    def test_parse_gold(self):
        self.assertEqual(parse_gold("He has 5 left.\n#### 1,200"), 1200.0)


class LoadProblemsTest(unittest.TestCase):
    def test_sample_never_changes(self):
        # Pinned: a change to the sampling would silently swap the problems every model was asked.
        self.assertEqual([p.pid for p in load_problems(3, rows=FAKE_ROWS)], ["101:0", "102:0", "103:0"])

    def test_pairs_known_and_modified(self):
        p = next(p for p in load_problems(5, 7, rows=FAKE_ROWS) if p.pid == "102:0")
        self.assertEqual((p.known_q, p.known_a, p.modified_q, p.modified_a), ("O2?", 2.0, "Q2?", 20.0))

    def test_numeric_ids_from_the_real_dataset(self):
        rows = [{**r, "original_id": int(r["original_id"])} for r in FAKE_ROWS]
        self.assertEqual(len(load_problems(3, 7, rows=rows)), 3)

    def test_questions_are_the_two_versions(self):
        p = next(p for p in load_problems(5, 7, rows=FAKE_ROWS) if p.pid == "102:0")
        self.assertEqual([(q.variant, q.text, q.gold) for q in p.questions()],
                         [("known", "O2?", 2.0), ("modified", "Q2?", 20.0)])


class FetchTest(unittest.TestCase):
    def test_server_error_is_retried(self):
        error = urllib.error.HTTPError("u", 500, "Internal Server Error", {}, None)
        pauses = []
        with mock.patch.object(eval_problems, "fetch", side_effect=[error, b'{"id": 1}\n']):
            self.assertEqual(eval_problems._get_with_retries("https://x", pause=pauses.append), '{"id": 1}\n')
        self.assertEqual(len(pauses), 1)

    def test_only_the_first_version_of_each_problem_is_kept(self):
        lines = [json.dumps({"original_id": i // 2, "instance": i % 2}) for i in range(6)]
        with mock.patch.object(eval_problems, "_get_with_retries", return_value="\n".join(lines) + "\n") as get:
            rows = eval_problems._fetch_rows("p1")
        self.assertEqual([(r["original_id"], r["instance"]) for r in rows], [(0, 0), (1, 0), (2, 0)])
        self.assertIn("/p1/test.jsonl", get.call_args.args[0])

    def test_gives_up_after_the_last_attempt(self):
        error = urllib.error.HTTPError("u", 500, "Internal Server Error", {}, None)
        with mock.patch.object(eval_problems, "fetch", side_effect=[error] * 2):
            with self.assertRaises(urllib.error.HTTPError):
                eval_problems._get_with_retries("https://x", attempts=2, pause=lambda s: None)


class LoadHarderTest(unittest.TestCase):
    def test_both_levels_hardest_first_and_never_changing(self):
        questions = load_harder(2, rows={"p1": FAKE_ROWS, "p2": FAKE_ROWS[:3]})
        self.assertEqual([(q.pid, q.variant) for q in questions],
                         [("100:0", "p2"), ("101:0", "p2"), ("101:0", "p1"), ("102:0", "p1")])

    def test_harder_version_is_asked_with_its_own_answer(self):
        q = next(q for q in load_harder(5, 7, rows={"p1": FAKE_ROWS}) if q.pid == "103:0")
        self.assertEqual((q.variant, q.text, q.gold), ("p1", "Q3?", 30.0))

    def test_level_with_fewer_problems_than_asked(self):
        self.assertEqual(len(load_harder(50, 7, rows={"p2": FAKE_ROWS})), 5)


if __name__ == "__main__":
    unittest.main()
