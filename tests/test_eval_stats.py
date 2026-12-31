import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from eval_stats import (  # noqa: E402
    bootstrap_spearman, bradley_terry, cluster_bootstrap_diff, cluster_bootstrap_ratio, fit_linear, mcnemar_p, median,
    sign_flip_p, spearman, wilson,
)


class BasicStatsTest(unittest.TestCase):
    def test_median_odd_and_even(self):
        self.assertEqual((median([3, 1, 2]), median([4, 1, 3, 2])), (2.0, 2.5))

    def test_wilson_known_value(self):  # 42/60
        lo, hi = wilson(42, 60)
        self.assertEqual((round(lo, 3), round(hi, 3)), (0.575, 0.801))

    def test_wilson_zero_n(self):
        self.assertEqual(wilson(0, 0), (0.0, 1.0))

    def test_mcnemar_no_discordance(self):
        self.assertEqual(mcnemar_p(0, 0), 1.0)

    def test_mcnemar_known_value(self):
        self.assertEqual(round(mcnemar_p(10, 2), 4), 0.0386)

    def test_mcnemar_is_symmetric(self):
        self.assertEqual(mcnemar_p(2, 10), mcnemar_p(10, 2))

    def test_spearman_perfect_and_ties(self):
        self.assertEqual(spearman([1, 2, 3], [10, 20, 30]), 1.0)
        self.assertEqual(round(spearman([1, 2, 2, 3], [1, 3, 2, 4]), 3), 0.949)

    def test_bootstrap_spearman_brackets_estimate(self):
        x = list(range(20))
        y = [v + (3 if v % 2 else -3) for v in x]
        rho, lo, hi = bootstrap_spearman(x, y)
        self.assertTrue(lo < rho < hi)

    def test_fit_linear(self):
        self.assertEqual(fit_linear([0, 1, 2], [1, 3, 5]), (2.0, 1.0))


class SignFlipTest(unittest.TestCase):
    def test_one_answer_per_cluster_is_exact_mcnemar(self):
        for b, c in [(0, 0), (1, 0), (10, 2), (2, 10), (5, 5), (30, 12), (0, 7)]:
            self.assertEqual(sign_flip_p([1] * b + [0] * 3 + [-1] * c), mcnemar_p(b, c), (b, c))

    def test_hand_counted_clusters(self):
        # Signs of (2, 1, 1): totals 4, 2, 2, 0, 0, -2, -2, -4; two of the eight reach |4|.
        self.assertEqual(sign_flip_p([2, 1, 1]), 0.25)
        # Signs of (3, -1): totals 4, 2, -2, -4; all four reach |2|.
        self.assertEqual(sign_flip_p([3, -1]), 1.0)

    def test_a_cluster_counts_once(self):
        # Six answers from one problem are one piece of evidence, not six coin flips.
        self.assertEqual(sign_flip_p([6]), 1.0)
        self.assertEqual(mcnemar_p(6, 0), 0.03125)

    def test_no_difference(self):
        self.assertEqual(sign_flip_p([]), 1.0)
        self.assertEqual(sign_flip_p([0, 0]), 1.0)


class ClusterBootstrapTest(unittest.TestCase):
    def test_diff_identical(self):
        a = [True, False] * 30
        self.assertEqual(cluster_bootstrap_diff(a, a, list(range(60))), (0.0, 0.0, 0.0))

    def test_diff_clear_gap(self):
        a, b = [True] * 55 + [False] * 5, [True] * 35 + [False] * 25
        mean, lo, hi = cluster_bootstrap_diff(a, b, list(range(60)))
        self.assertAlmostEqual(mean, 20 / 60)
        self.assertTrue(0 < lo < mean < hi)

    def test_diff_cluster_of_copies_counts_once(self):
        a, b = [True] * 50 + [False] * 10, [True] * 40 + [False] * 20
        alone = cluster_bootstrap_diff(a, b, list(range(60)))
        copies = [x for x in a for _ in (0, 1)], [x for x in b for _ in (0, 1)]
        self.assertEqual(cluster_bootstrap_diff(*copies, [i // 2 for i in range(120)]), alone)
        _, lo, hi = cluster_bootstrap_diff(*copies, list(range(120)))  # copies taken as independent
        self.assertLess(hi - lo, alone[2] - alone[1])

    def test_ratio_of_medians_with_interval(self):
        lean = [100 + i for i in range(50)]
        ratio, lo, hi = cluster_bootstrap_ratio(lean, [3 * x for x in lean], list(range(50)))
        self.assertAlmostEqual(ratio, 3.0)
        self.assertTrue(lo <= 3.0 <= hi and hi - lo < 0.01)

    def test_ratio_cluster_of_copies_counts_once(self):
        lean = [100 + 7 * i % 50 for i in range(40)]
        verbose = [300 + 13 * i % 200 for i in range(40)]
        alone = cluster_bootstrap_ratio(lean, verbose, list(range(40)))
        copies = [x for x in lean for _ in (0, 1)], [x for x in verbose for _ in (0, 1)]
        self.assertEqual(cluster_bootstrap_ratio(*copies, [i // 2 for i in range(80)]), alone)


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

    def test_bt_two_models_exact(self):
        # 8.5 wins to 2.5 with the half win each way: strengths 3.4 : 1, centred on 0.
        s = bradley_terry({("a", "b"): 8, ("b", "a"): 2})
        self.assertAlmostEqual(s["a"], 200 * 0.5314789170422551, places=6)  # 400 * log10(3.4) / 2
        self.assertAlmostEqual(s["b"], -s["a"], places=6)

    def test_bt_is_the_maximum_likelihood_fit(self):
        wins = {("a", "b"): 7, ("b", "a"): 3, ("b", "c"): 6, ("c", "b"): 4, ("a", "c"): 9, ("c", "a"): 1}
        s = bradley_terry(wins)
        strength = {p: 10 ** (v / 400) for p, v in s.items()}
        for p in "abc":  # each model's wins equal the wins the fitted strengths expect
            won = sum(n + 0.5 for (x, _), n in wins.items() if x == p)
            expected = sum((wins[(p, o)] + wins[(o, p)] + 1) * strength[p] / (strength[p] + strength[o])
                           for o in "abc" if o != p)
            self.assertAlmostEqual(won, expected, places=6)
        self.assertAlmostEqual(sum(s.values()), 0.0, places=6)

    def test_bt_nobody_met(self):
        self.assertEqual(bradley_terry({}), {})


if __name__ == "__main__":
    unittest.main()
