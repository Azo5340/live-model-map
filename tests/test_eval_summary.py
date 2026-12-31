import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from eval_stats import bradley_terry  # noqa: E402
from eval_summary import headline, summarize  # noqa: E402


def answers_for(model_id, known_right, modified_right, n=60):
    out = []
    for i in range(n):
        out.append({"model_id": model_id, "pid": f"{i}:0", "variant": "known", "correct": i < known_right,
                    "truncated": False, "cost": 0.001})
        out.append({"model_id": model_id, "pid": f"{i}:0", "variant": "modified", "correct": i < modified_right,
                    "truncated": False, "cost": 0.001})
    return out


def with_tokens(answers, completion):
    return [{**a, "tokens": {"prompt": 100, "completion": completion}} for a in answers]


def node(model_id, downloads, elo=None):
    return {"id": model_id, "name": model_id.upper(), "usage": {"download_count_24h": downloads},
            "metrics": {"elo_score": elo}}


class BradleyTerryTest(unittest.TestCase):
    def test_bt_orders_by_wins(self):
        s = bradley_terry({("a", "b"): 8, ("b", "a"): 2, ("b", "c"): 8, ("c", "b"): 2})
        self.assertTrue(s["a"] > s["b"] > s["c"])

    def test_bt_symmetric_is_tied(self):
        s = bradley_terry({("a", "b"): 5, ("b", "a"): 5})
        self.assertAlmostEqual(s["a"], s["b"], places=6)

    def test_bt_model_with_no_wins_stays_finite(self):
        s = bradley_terry({("a", "b"): 10})
        self.assertTrue(s["a"] > s["b"] > float("-inf"))


class SummaryTest(unittest.TestCase):
    def summary(self, answers, models, claimed=None):
        return summarize(answers, models, claimed or {}, "2026-11-24T00:00:00Z", budget=10)

    def test_memorises_needs_significance(self):
        s = self.summary(answers_for("a", 30, 29), [node("a", 100)])
        self.assertFalse(s["models"]["a"]["memorises"])

    def test_memorises_clear_drop(self):
        s = self.summary(answers_for("a", 55, 35), [node("a", 100)])
        self.assertTrue(s["models"]["a"]["memorises"])
        self.assertAlmostEqual(s["models"]["a"]["drop"]["mean"], 20 / 60)

    def test_small_n_never_memorises(self):
        s = self.summary(answers_for("a", 10, 0, n=10), [node("a", 100)])
        self.assertFalse(s["models"]["a"]["memorises"])

    def test_known_score_has_margin(self):
        k = self.summary(answers_for("a", 42, 40), [node("a", 100)])["models"]["a"]["known"]
        self.assertEqual((k["k"], k["n"], round(k["lo"], 3), round(k["hi"], 3)), (42, 60, 0.575, 0.801))

    def test_separate_scale_under_five_overlap(self):
        answers = answers_for("a", 50, 45) + answers_for("b", 30, 25)
        s = self.summary(answers, [node("a", 100, elo=1300), node("b", 1000, elo=1200), node("c", 5, elo=1100)])
        self.assertEqual(s["scale"], "separate")
        self.assertEqual(s["models"]["a"]["quality"]["source"], "measured")
        self.assertNotIn("c", s["models"])  # Arena-only models need the shared scale

    def test_arena_scale_with_five_overlap(self):
        answers, models = [], []
        for i, m in enumerate("abcde"):
            answers += answers_for(m, 20 + 8 * i, 15 + 8 * i)
            models.append(node(m, 100 * (i + 1), elo=1000 + 50 * i))
        models.append(node("f", 7, elo=1400))
        s = self.summary(answers, models)
        self.assertEqual(s["scale"], "arena")
        self.assertEqual(s["models"]["f"]["quality"]["source"], "arena")
        self.assertEqual(s["models"]["f"]["quality"]["value"], 1400)
        self.assertEqual(s["models"]["c"]["quality"]["source"], "both")

    def test_uncorrelated_overlap_keeps_scales_separate(self):
        # Five models with both scores, but our ranking is the reverse of LMArena's: no shared scale.
        answers, models = [], []
        for i, m in enumerate("abcde"):
            answers += answers_for(m, 20 + 8 * i, 15 + 8 * i)
            models.append(node(m, 100 * (i + 1), elo=1400 - 50 * i))
        s = self.summary(answers, models)
        self.assertEqual(s["scale"], "separate")

    def test_no_pairing_without_shared_problems(self):
        few = [{"model_id": "b", "pid": f"{100 + i}:0", "variant": "known", "correct": True, "truncated": False,
                "cost": 0.001} for i in range(3)]
        s = self.summary(answers_for("a", 40, 40) + answers_for("c", 30, 30) + few,
                         [node("a", 1), node("b", 10**6), node("c", 2)])
        self.assertIsNone(s["models"]["b"]["quality"])
        self.assertNotIn("b", s["models"]["a"]["tied_with"])

    def test_memorises_corrected_for_many_models(self):
        # A 10-point drop (p = 0.002) is clear for one model, but not when 30 models are tested.
        alone = self.summary(answers_for("x", 55, 45), [node("x", 1)])
        self.assertTrue(alone["models"]["x"]["memorises"])
        answers = answers_for("x", 55, 45)
        for i in range(29):
            answers += answers_for(f"m{i}", 40, 40)
        crowd = self.summary(answers, [node("x", 1)] + [node(f"m{i}", 1) for i in range(29)])
        self.assertFalse(crowd["models"]["x"]["memorises"])

    def test_tied_models(self):
        s = self.summary(answers_for("a", 40, 40) + answers_for("b", 41, 40), [node("a", 1), node("b", 2)])
        self.assertEqual(s["models"]["a"]["tied_with"], ["b"])

    def test_claimed_is_reported(self):
        s = self.summary(answers_for("a", 40, 40), [node("a", 1)], claimed={"a": 0.92})
        self.assertEqual(s["models"]["a"]["claimed_gsm8k"], 0.92)

    def test_spent_is_summed(self):
        self.assertAlmostEqual(self.summary(answers_for("a", 1, 1), [node("a", 1)])["spent_usd"], 0.12)

    def test_question_asked_again_counts_once_with_its_newest_answer(self):
        answers = answers_for("a", 0, 0, n=1)
        answers[0]["truncated"] = True
        answers.append({"model_id": "a", "pid": "0:0", "variant": "known", "correct": True, "truncated": False,
                        "max_tokens": 12000, "cost": 0.003})
        e = self.summary(answers, [node("a", 1)])
        self.assertEqual((e["models"]["a"]["known"]["k"], e["models"]["a"]["known"]["n"]), (1, 1))
        self.assertEqual(e["models"]["a"]["truncated"], 0)
        self.assertAlmostEqual(e["spent_usd"], 0.005)  # both calls were paid for

    def test_tokens_per_answer_is_the_median(self):
        answers = with_tokens(answers_for("a", 60, 60), 300)
        answers[0]["tokens"]["completion"] = 12000  # one reply that ran out of room barely moves it
        self.assertEqual(self.summary(answers, [node("a", 1)])["models"]["a"]["tokens"], 300)

    def test_same_accuracy_several_times_the_tokens(self):
        answers = with_tokens(answers_for("a", 58, 58), 200) + with_tokens(answers_for("b", 58, 58), 1000)
        s = self.summary(answers, [node("a", 1), node("b", 1)])
        eff = s["efficiency"]
        self.assertEqual((eff["lean"], eff["verbose"], eff["lean_tokens"], eff["verbose_tokens"]), ("a", "b", 200, 1000))
        self.assertAlmostEqual(eff["ratio"], 5.0)
        self.assertEqual(s["headline"], "Same accuracy, 5.0× the tokens (95% CI 5.0–5.0×): B writes 1,000 per answer, A 200.")

    def test_no_token_gap_claimed_between_unequal_models(self):
        answers = with_tokens(answers_for("a", 60, 60), 200) + with_tokens(answers_for("b", 30, 30), 1000)
        self.assertIsNone(self.summary(answers, [node("a", 1), node("b", 1)])["efficiency"])

    def test_small_token_gap_not_claimed(self):
        answers = with_tokens(answers_for("a", 58, 58), 200) + with_tokens(answers_for("b", 58, 58), 300)
        self.assertIsNone(self.summary(answers, [node("a", 1), node("b", 1)])["efficiency"])

    def test_token_gap_only_among_the_most_accurate(self):
        # c and d are tied with each other (20× apart) but clearly behind a and b (3× apart).
        answers = (with_tokens(answers_for("a", 60, 60), 100) + with_tokens(answers_for("b", 60, 60), 300)
                   + with_tokens(answers_for("c", 30, 30), 100) + with_tokens(answers_for("d", 30, 30), 2000))
        eff = self.summary(answers, [node(m, 1) for m in "abcd"])["efficiency"]
        self.assertEqual((eff["lean"], eff["verbose"]), ("a", "b"))

    def test_underrated_needs_a_clear_win_over_a_10x_more_downloaded_model(self):
        s = self.summary(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                         [node("small", 100), node("big", 10_000)])
        self.assertEqual(s["models"]["small"]["beats"], ["big"])
        self.assertTrue(s["models"]["small"]["underrated"])
        self.assertFalse(s["models"]["big"]["underrated"])

    def test_a_couple_more_right_answers_is_not_underrated(self):
        # 117 vs 115 right out of 120: the first evaluation's "underrated" badge rested on a gap like this.
        s = self.summary(answers_for("small", 59, 58) + answers_for("big", 58, 57),
                         [node("small", 100), node("big", 10_000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_underrated_only_against_10x_the_downloads(self):
        s = self.summary(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                         [node("small", 1000), node("big", 5000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_underrated_needs_enough_shared_problems(self):
        s = self.summary(answers_for("small", 10, 10, n=10) + answers_for("big", 0, 0, n=10),
                         [node("small", 100), node("big", 10_000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_harder_versions_scored_apart(self):
        harder = [{"model_id": "a", "pid": f"{i}:0", "variant": "p2", "correct": i < 20, "truncated": False,
                   "cost": 0.001} for i in range(40)]
        s = self.summary(answers_for("a", 55, 54) + harder, [node("a", 1)])
        a = s["models"]["a"]
        self.assertEqual((a["known"]["n"], a["harder"]["k"], a["harder"]["n"]), (60, 20, 40))
        self.assertEqual((s["problems"], s["harder"]), (60, 40))
        self.assertFalse(a["memorises"])  # harder versions never count as "new numbers"

    def test_harder_versions_separate_models_tied_on_easy_ones(self):
        easy = answers_for("a", 58, 58) + answers_for("b", 58, 58)
        hard = [{"model_id": m, "pid": f"{i}:0", "variant": "p2", "correct": i < k, "truncated": False,
                 "cost": 0.001} for m, k in (("a", 45), ("b", 15)) for i in range(50)]
        s = self.summary(easy + hard, [node("a", 1), node("b", 2)])
        self.assertEqual(s["models"]["a"]["tied_with"], [])
        self.assertGreater(s["models"]["a"]["quality"]["lo"], s["models"]["b"]["quality"]["hi"])


FULL = {"known": {"k": 40, "n": 60, "lo": 0.5, "hi": 0.8}, "modified": {"k": 40, "n": 60, "lo": 0.5, "hi": 0.8},
        "memorises": False, "drop": None}


class HeadlineTest(unittest.TestCase):
    def test_headline_none_when_nothing_holds(self):
        self.assertIsNone(headline({"models": {}, "popularity": None}))

    def test_headline_rule_1_text(self):
        summary = {
            "popularity": None,
            "models": {
                "big": {"downloads": 10000, "beats": [], **FULL},
                "mid": {"downloads": 5000, "beats": [], **FULL},
                "small": {"downloads": 500, "beats": ["big", "mid"], **FULL},
            },
        }
        self.assertEqual(
            headline(summary),
            "2 of the 3 most downloaded models tested reason worse than a model with 10× fewer downloads.",
        )

    def test_headline_rule_1_from_real_answers(self):
        s = summarize(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                      [node("small", 100), node("big", 10_000)], {}, "2026-11-24T00:00:00Z")
        self.assertEqual(
            s["headline"], "1 of the 2 most downloaded models tested reason worse than a model with 10× fewer downloads."
        )

    def test_headline_rule_2_text(self):
        summary = {"popularity": None, "names": {"a": "Model A"}, "models": {
            "a": {"downloads": 1, "quality": None, "memorises": True, "drop": {"mean": 0.153}},
        }}
        self.assertEqual(headline(summary), "Model A drops 15 points when only the numbers change.")

    def test_headline_rule_3_text(self):
        summary = {"models": {}, "popularity": {"spearman": 0.12, "lo": -0.2, "hi": 0.41, "n": 30}}
        self.assertEqual(
            headline(summary),
            "No clear link between downloads and reasoning yet (ρ = 0.12, 95% CI -0.20 to 0.41, 30 models).",
        )

    def test_headline_clear_link(self):
        summary = {"models": {}, "popularity": {"spearman": 0.62, "lo": 0.31, "hi": 0.82, "n": 30}}
        self.assertEqual(
            headline(summary), "More downloaded models do reason better (ρ = 0.62, 95% CI 0.31 to 0.82, 30 models)."
        )


if __name__ == "__main__":
    unittest.main()
