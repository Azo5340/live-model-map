import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import eval_summary  # noqa: E402
from eval_runner import MAX_TOKENS  # noqa: E402
from eval_summary import headline, summarize  # noqa: E402


def answer(model_id, pid, variant, correct, **extra):
    return {"model_id": model_id, "pid": pid, "variant": variant, "correct": correct, "truncated": False,
            "cost": 0.001, **extra}


def answers_for(model_id, known_right, modified_right, n=60):
    """n paired problems "0:0", "1:0", ...: the first known_right originals and modified_right new versions right."""
    out = []
    for i in range(n):
        out.append(answer(model_id, f"{i}:0", "known", i < known_right))
        out.append(answer(model_id, f"{i}:0", "modified", i < modified_right))
    return out


def with_tokens(answers, completion):
    return [{**a, "tokens": {"prompt": 100, "completion": completion}} for a in answers]


def node(model_id, downloads, elo=None):
    return {"id": model_id, "name": model_id.upper(), "usage": {"download_count_24h": downloads},
            "metrics": {"elo_score": elo}}


def summary(answers, models, claimed=None):
    return summarize(answers, models, claimed or {}, "2026-11-24T00:00:00Z", budget=10)


class SummaryTest(unittest.TestCase):
    def test_memorises_needs_significance(self):
        s = summary(answers_for("a", 30, 29), [node("a", 100)])
        self.assertFalse(s["models"]["a"]["memorises"])

    def test_memorises_clear_drop(self):
        s = summary(answers_for("a", 55, 35), [node("a", 100)])
        self.assertTrue(s["models"]["a"]["memorises"])
        self.assertAlmostEqual(s["models"]["a"]["drop"]["mean"], 20 / 60)

    def test_better_with_new_names_and_numbers_never_memorises(self):
        self.assertFalse(summary(answers_for("a", 35, 55), [node("a", 100)])["models"]["a"]["memorises"])

    def test_small_n_never_memorises(self):
        s = summary(answers_for("a", 10, 0, n=10), [node("a", 100)])
        self.assertFalse(s["models"]["a"]["memorises"])

    def test_memorises_corrected_for_many_models(self):
        # A 10-point drop (p = 0.002) is clear for one model, but not when 30 models are tested.
        alone = summary(answers_for("x", 55, 45), [node("x", 1)])
        self.assertTrue(alone["models"]["x"]["memorises"])
        answers = answers_for("x", 55, 45)
        for i in range(29):
            answers += answers_for(f"m{i}", 1, 1, n=1)
        with mock.patch.object(eval_summary, "_measured_quality", return_value={}):  # not under test, and slow
            crowd = summary(answers, [node("x", 1)] + [node(f"m{i}", 1) for i in range(29)])
        self.assertFalse(crowd["models"]["x"]["memorises"])

    def test_known_score_has_margin(self):
        k = summary(answers_for("a", 42, 40), [node("a", 100)])["models"]["a"]["known"]
        self.assertEqual((k["k"], k["n"], round(k["lo"], 3), round(k["hi"], 3)), (42, 60, 0.575, 0.801))

    def test_separate_scale_under_five_overlap(self):
        answers = answers_for("a", 50, 45) + answers_for("b", 30, 25)
        s = summary(answers, [node("a", 100, elo=1300), node("b", 1000, elo=1200), node("c", 5, elo=1100)])
        self.assertEqual(s["scale"], "separate")
        self.assertEqual(s["models"]["a"]["quality"]["source"], "measured")
        self.assertNotIn("c", s["models"])  # Arena-only models need the shared scale

    def test_arena_scale_with_five_overlap(self):
        answers, models = [], []
        for i, m in enumerate("abcde"):
            answers += answers_for(m, 20 + 8 * i, 15 + 8 * i)
            models.append(node(m, 100 * (i + 1), elo=1000 + 50 * i))
        models.append(node("f", 7, elo=1400))
        s = summary(answers, models)
        self.assertEqual(s["scale"], "arena")
        self.assertEqual(s["models"]["f"]["quality"]["source"], "arena")
        self.assertEqual(s["models"]["f"]["quality"]["value"], 1400)
        self.assertEqual(s["models"]["c"]["quality"]["source"], "both")

    def test_arena_mapping_values(self):
        bt = {m: (10.0 * i, 10.0 * i - 1, 10.0 * i + 1) for i, m in enumerate("abcdef")}
        elo = dict(zip("abcde", (1000, 1050, 1100, 1150, 1300)))  # least-squares line: 7 * ours + 980
        answers = [a for m in "abcdef" for a in answers_for(m, 1, 1, n=1)]
        with mock.patch.object(eval_summary, "_measured_quality", return_value=bt):
            s = summary(answers, [node(m, 1, elo=elo.get(m)) for m in "abcdef"])
        f, e = s["models"]["f"]["quality"], s["models"]["e"]["quality"]
        self.assertEqual(s["scale"], "arena")
        self.assertEqual((f["value"], f["lo"], f["hi"], f["source"]), (1330.0, 1323.0, 1337.0, "measured"))
        self.assertEqual((e["value"], e["source"]), (1280.0, "both"))  # halfway between 1260 (ours) and 1300

    def test_uncorrelated_overlap_keeps_scales_separate(self):
        # Five models with both scores, but our ranking is the reverse of LMArena's: no shared scale.
        answers, models = [], []
        for i, m in enumerate("abcde"):
            answers += answers_for(m, 20 + 8 * i, 15 + 8 * i)
            models.append(node(m, 100 * (i + 1), elo=1400 - 50 * i))
        s = summary(answers, models)
        self.assertEqual(s["scale"], "separate")

    def test_popularity_measured_with_ten_rated_models(self):
        ms = [f"m{i}" for i in range(10)]
        bt = {m: (float(i), i - 1.0, i + 1.0) for i, m in enumerate(ms)}
        with mock.patch.object(eval_summary, "_measured_quality", return_value=bt):
            s = summary([a for m in ms for a in answers_for(m, 1, 1, n=1)],
                        [node(m, 10 * (i + 1)) for i, m in enumerate(ms)])
        self.assertEqual((s["popularity"]["spearman"], s["popularity"]["n"]), (1.0, 10))

    def test_no_pairing_without_shared_problems(self):
        few = [answer("b", f"{100 + i}:0", "known", True) for i in range(3)]
        s = summary(answers_for("a", 40, 40) + answers_for("c", 30, 30) + few,
                    [node("a", 1), node("b", 10**6), node("c", 2)])
        self.assertIsNone(s["models"]["b"]["quality"])
        self.assertNotIn("b", s["models"]["a"]["tied_with"])

    def test_model_with_a_single_answer_does_not_break_the_summary(self):
        # Most resamples of the problems leave b out: its interval comes from those that keep it.
        s = summary(answers_for("a", 50, 45) + answers_for("b", 1, 1, n=1)[:1], [node("a", 1), node("b", 1)])
        b = s["models"]["b"]
        self.assertEqual(b["known"]["n"], 1)
        self.assertTrue(b["quality"]["lo"] <= b["quality"]["value"] <= b["quality"]["hi"])

    def test_tied_models(self):
        s = summary(answers_for("a", 40, 40) + answers_for("b", 41, 40), [node("a", 1), node("b", 2)])
        self.assertEqual(s["models"]["a"]["tied_with"], ["b"])

    def test_tied_counts_problems_not_answers(self):
        # 8 answers to 0 would be clear (McNemar p = 0.008), but they come from 4 problems (p = 0.125).
        s = summary(answers_for("a", 60, 60) + answers_for("b", 56, 56), [node("a", 1), node("b", 2)])
        self.assertEqual(s["models"]["a"]["tied_with"], ["b"])

    def test_harder_versions_belong_to_their_problem(self):
        # b misses all three versions of problems 0-2: 3 problems (p = 0.25), not 9 answers (p = 0.004).
        answers = []
        for m, missed in (("a", 0), ("b", 3)):
            answers += answers_for(m, 60, 60)[2 * missed:] + [answer(m, f"{i}:0", "p2", i >= missed) for i in range(60)]
            answers += [answer(m, f"{i}:0", v, False) for i in range(missed) for v in ("known", "modified")]
        s = summary(answers, [node("a", 1), node("b", 2)])
        self.assertEqual((s["models"]["b"]["known"]["k"], s["models"]["b"]["harder"]["k"]), (57, 57))
        self.assertEqual(s["models"]["a"]["tied_with"], ["b"])

    def test_claimed_is_reported(self):
        s = summary(answers_for("a", 40, 40), [node("a", 1)], claimed={"a": 0.92})
        self.assertEqual(s["models"]["a"]["claimed_gsm8k"], 0.92)

    def test_spent_is_summed(self):
        self.assertAlmostEqual(summary(answers_for("a", 1, 1), [node("a", 1)])["spent_usd"], 0.12)

    def test_question_asked_again_counts_once_with_its_newest_answer(self):
        answers = answers_for("a", 0, 0, n=1)
        answers[0]["truncated"] = True
        answers.append(answer("a", "0:0", "known", True, max_tokens=MAX_TOKENS, cost=0.003))
        e = summary(answers, [node("a", 1)])
        self.assertEqual((e["models"]["a"]["known"]["k"], e["models"]["a"]["known"]["n"]), (1, 1))
        self.assertEqual(e["models"]["a"]["truncated"], 0)
        self.assertAlmostEqual(e["spent_usd"], 0.005)  # both calls were paid for

    def test_tokens_per_answer_is_the_median(self):
        answers = with_tokens(answers_for("a", 60, 60), 300)
        answers[0]["tokens"]["completion"] = 12000  # one reply that ran out of room barely moves it
        self.assertEqual(summary(answers, [node("a", 1)])["models"]["a"]["tokens"], 300)

    def test_underrated_needs_a_clear_win_over_a_10x_more_downloaded_model(self):
        s = summary(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                    [node("small", 100), node("big", 10_000)])
        self.assertEqual(s["models"]["small"]["beats"], ["big"])
        self.assertTrue(s["models"]["small"]["underrated"])
        self.assertFalse(s["models"]["big"]["underrated"])

    def test_a_couple_more_right_answers_is_not_underrated(self):
        # 117 vs 115 right out of 120: the first evaluation's "underrated" badge rested on a gap like this.
        s = summary(answers_for("small", 59, 58) + answers_for("big", 58, 57),
                    [node("small", 100), node("big", 10_000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_underrated_corrected_for_the_number_of_contests(self):
        # 6 problems to 0 is p = 0.031: clear for one contest, not for two (0.05 / 2).
        alone = summary(answers_for("s", 60, 60) + answers_for("b1", 60, 54), [node("s", 1), node("b1", 1000)])
        self.assertTrue(alone["models"]["s"]["underrated"])
        crowd = summary(answers_for("s", 60, 60) + answers_for("b1", 60, 54) + answers_for("b2", 60, 54),
                        [node("s", 1), node("b1", 1000), node("b2", 1000)])
        self.assertFalse(crowd["models"]["s"]["underrated"])

    def test_underrated_only_against_10x_the_downloads(self):
        s = summary(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                    [node("small", 1000), node("big", 5000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_underrated_needs_enough_shared_problems(self):
        s = summary(answers_for("small", 10, 10, n=10) + answers_for("big", 0, 0, n=10),
                    [node("small", 100), node("big", 10_000)])
        self.assertFalse(s["models"]["small"]["underrated"])

    def test_harder_versions_scored_apart(self):
        harder = [answer("a", f"{i}:0", "p2", i < 20) for i in range(40)]
        s = summary(answers_for("a", 55, 54) + harder, [node("a", 1)])
        a = s["models"]["a"]
        self.assertEqual((a["known"]["n"], a["harder"]["k"], a["harder"]["n"]), (60, 20, 40))
        self.assertEqual((s["problems"], s["harder"]), (60, 40))
        self.assertFalse(a["memorises"])  # harder versions never count as new names and numbers

    def test_harder_versions_separate_models_tied_on_easy_ones(self):
        easy = answers_for("a", 58, 58) + answers_for("b", 58, 58)
        hard = [answer(m, f"{100 + i}:0", "p2", i < k) for m, k in (("a", 45), ("b", 15)) for i in range(50)]
        s = summary(easy + hard, [node("a", 1), node("b", 2)])
        self.assertEqual(s["models"]["a"]["tied_with"], [])
        self.assertGreater(s["models"]["a"]["quality"]["lo"], s["models"]["b"]["quality"]["hi"])


class EfficiencyTest(unittest.TestCase):
    def efficiency(self, *answer_sets):
        answers = [a for answers in answer_sets for a in answers]
        with mock.patch.object(eval_summary, "_measured_quality", return_value={}):  # not used here, and slow
            return summary(answers, [node(m, 1) for m in sorted({a["model_id"] for a in answers})])

    def test_no_more_accurate_several_times_the_tokens(self):
        s = self.efficiency(with_tokens(answers_for("a", 58, 58), 200), with_tokens(answers_for("b", 58, 58), 1000))
        self.assertEqual(s["efficiency"], {"lean": "a", "verbose": "b", "ratio": 5.0, "lo": 5.0, "hi": 5.0,
                                           "lean_tokens": 200, "verbose_tokens": 1000,
                                           "lean_accuracy": 116 / 120, "verbose_accuracy": 116 / 120})
        self.assertEqual(s["headline"], "No more accurate, 5.0× the tokens (95% CI 5.0–5.0×): "
                                        "B gets 97% right with 1,000 tokens per answer, A 97% with 200.")

    def test_a_less_accurate_verbose_model_tied_with_the_best_counts(self):
        # b misses 3 problems (6 answers): tied with a, and clearly no more accurate.
        s = self.efficiency(with_tokens(answers_for("a", 60, 60), 200), with_tokens(answers_for("b", 57, 57), 1000))
        eff = s["efficiency"]
        self.assertIn("b", s["models"]["a"]["tied_with"])
        self.assertEqual((eff["lean"], eff["verbose"], eff["lean_accuracy"], eff["verbose_accuracy"]),
                         ("a", "b", 1.0, 0.95))

    def test_verbose_model_clearly_behind_the_best_is_left_out(self):
        # a and d would be 20× apart, but d is clearly less accurate: the gap reported is a and b's 5×.
        s = self.efficiency(with_tokens(answers_for("a", 60, 60), 200), with_tokens(answers_for("b", 60, 60), 1000),
                            with_tokens(answers_for("d", 30, 30), 4000))
        self.assertNotIn("d", s["models"]["a"]["tied_with"])
        self.assertEqual((s["efficiency"]["verbose"], s["efficiency"]["ratio"]), ("b", 5.0))

    def test_no_gap_when_only_a_weaker_model_is_verbose(self):
        s = self.efficiency(with_tokens(answers_for("a", 60, 60), 200), with_tokens(answers_for("b", 30, 30), 1000))
        self.assertIsNone(s["efficiency"])

    def test_a_verbose_model_that_may_be_more_accurate_is_not_reported(self):
        # b is right 5 points more often: tied with a (3 problems), but its edge could be well over 2 points.
        s = self.efficiency(with_tokens(answers_for("a", 57, 57), 200), with_tokens(answers_for("b", 60, 60), 1000))
        self.assertIn("a", s["models"]["b"]["tied_with"])
        self.assertIsNone(s["efficiency"])

    def test_small_token_gap_not_claimed(self):
        s = self.efficiency(with_tokens(answers_for("a", 58, 58), 200), with_tokens(answers_for("b", 58, 58), 300))
        self.assertIsNone(s["efficiency"])

    def test_token_gap_whose_interval_dips_under_the_minimum_not_claimed(self):
        # Median 410 against 200 (2.05×), but half the problems take 300 tokens and half 520.
        verbose = [{**a, "tokens": {"prompt": 100, "completion": 300 if int(a["pid"][:-2]) % 2 else 520}}
                   for a in answers_for("b", 58, 58)]
        s = self.efficiency(with_tokens(answers_for("a", 58, 58), 200), verbose)
        self.assertEqual(s["models"]["b"]["tokens"], 410)
        self.assertIsNone(s["efficiency"])

    def test_both_models_are_among_the_most_accurate(self):
        # c writes the least and d the most, but both are clearly behind a and b.
        eff = self.efficiency(with_tokens(answers_for("a", 60, 60), 300), with_tokens(answers_for("b", 60, 60), 900),
                              with_tokens(answers_for("c", 30, 30), 50),
                              with_tokens(answers_for("d", 30, 30), 2000))["efficiency"]
        self.assertEqual((eff["lean"], eff["verbose"]), ("a", "b"))

    def test_lean_model_tied_with_the_verbose_one_but_not_the_best_is_left_out(self):
        # Ties aren't transitive: c answers exactly like b and writes a tenth as much, but only b is tied with a.
        rows = {"a": with_tokens(answers_for("a", 50, 50, n=50), 300),
                "b": with_tokens(answers_for("b", 48, 48, n=50), 1000),
                "c": with_tokens(answers_for("c", 48, 48, n=50), 100)}
        entries = {"a": {"tied_with": ["b"]}, "b": {"tied_with": ["a", "c"]}, "c": {"tied_with": ["b"]}}
        eff = eval_summary._efficiency(entries, rows)
        self.assertEqual((eff["lean"], eff["verbose"]), ("a", "b"))

    def test_lean_model_answered_every_question(self):
        # x is right every time and writes least, but skipped 10 questions.
        eff = self.efficiency(with_tokens(answers_for("x", 55, 55, n=55), 50),
                              with_tokens(answers_for("a", 58, 58), 200),
                              with_tokens(answers_for("b", 58, 58), 1000))["efficiency"]
        self.assertEqual((eff["lean"], eff["verbose"]), ("a", "b"))

    def test_needs_enough_questions(self):
        def efficiency(n):
            return self.efficiency(with_tokens(answers_for("a", n, n, n=n), 200),
                                   with_tokens(answers_for("b", n, n, n=n), 1000))["efficiency"]

        self.assertEqual(2 * 50, eval_summary.MIN_FOR_EFFICIENCY)
        self.assertIsNotNone(efficiency(50))
        self.assertIsNone(efficiency(49))


FULL = {"known": {"k": 40, "n": 60, "lo": 0.5, "hi": 0.8}, "modified": {"k": 40, "n": 60, "lo": 0.5, "hi": 0.8},
        "memorises": False, "drop": None}
EFFICIENCY = {"lean": "a", "verbose": "b", "ratio": 4.04, "lo": 3.5, "hi": 4.6, "lean_tokens": 250,
              "verbose_tokens": 1010, "lean_accuracy": 0.996, "verbose_accuracy": 0.9}


class HeadlineTest(unittest.TestCase):
    def test_headline_none_when_nothing_holds(self):
        self.assertIsNone(headline({"models": {}, "popularity": None}))

    def test_headline_efficiency_text(self):
        summary = {"models": {}, "popularity": None, "names": {"a": "Model A"}, "efficiency": EFFICIENCY}
        self.assertEqual(headline(summary), "No more accurate, 4.0× the tokens (95% CI 3.5–4.6×): "
                                            "b gets 90% right with 1,010 tokens per answer, Model A 99% with 250.")

    def test_headline_efficiency_comes_first(self):
        summary = {"popularity": None, "names": {}, "efficiency": EFFICIENCY, "models": {
            "s": {"known": {"n": 60}, "beats": ["b"], "memorises": True, "drop": {"mean": 0.3}}}}
        self.assertTrue(headline(summary).startswith("No more accurate"))

    def test_headline_beats_text(self):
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

    def test_headline_beats_from_real_answers(self):
        s = summary(answers_for("small", 60, 60) + answers_for("big", 30, 30),
                    [node("small", 100), node("big", 10_000)])
        self.assertEqual(s["headline"], "1 of the 2 most downloaded models tested reason worse than "
                                        "a model with 10× fewer downloads.")

    def test_headline_beats_comes_before_memorises(self):
        summary = {"popularity": None, "names": {}, "models": {
            "s": {"known": {"n": 60}, "beats": ["b"], "memorises": True, "drop": {"mean": 0.3}},
            "b": {"known": {"n": 60}, "beats": [], "memorises": False, "drop": None}}}
        self.assertTrue(headline(summary).startswith("1 of the 2 most downloaded"))

    def test_headline_memorises_text(self):
        summary = {"popularity": None, "names": {"a": "Model A"}, "models": {
            "a": {"downloads": 1, "quality": None, "memorises": True, "drop": {"mean": 0.153}},
        }}
        self.assertEqual(headline(summary), "Model A drops 15 points when the names and numbers change.")

    def test_headline_no_clear_link_text(self):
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

    def test_headline_reverse_link(self):
        summary = {"models": {}, "popularity": {"spearman": -0.6, "lo": -0.8, "hi": -0.3, "n": 30}}
        self.assertEqual(
            headline(summary), "Less downloaded models reason better (ρ = -0.60, 95% CI -0.80 to -0.30, 30 models)."
        )


if __name__ == "__main__":
    unittest.main()
