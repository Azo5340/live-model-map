"""Statistics for the reasoning evaluation, in plain Python (no numpy).

Everything a score on the map is shown with: margins of error, "is this gap
real or luck?", rank correlation between downloads and quality, and the
Bradley-Terry scale that puts our results next to LMArena's.

Answers to versions of one problem depend on each other, so the tests and
intervals that compare answers take cluster labels (one per answer) and treat
each cluster, not each answer, as one independent piece of evidence.
"""

import math
import random


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% margin of error for k right answers out of n (Wilson interval)."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value.

    b = problems only model A got right, c = only model B. Under "no real
    difference" each of those b + c problems is a coin flip.
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def sign_flip_p(diffs: list[int]) -> float:
    """Exact two-sided p-value of a cluster sign-flip test.

    diffs[c] = in cluster c, answers model A got right and B wrong, minus the
    reverse. Under "no real difference" A and B are interchangeable within a
    cluster, so each cluster's difference is as likely to be negative as
    positive: the observed total is compared with all 2^n sign choices of the n
    non-zero differences, counted exactly by dynamic programming over their
    sums. With one answer per cluster this is the exact McNemar test.
    """
    sizes = [abs(d) for d in diffs if d]
    total = sum(sizes)
    observed = abs(sum(diffs))
    ways = [1] + [0] * total  # ways[t]: sign choices whose positive differences add up to t
    for size in sizes:
        ways = [w + (ways[t - size] if t >= size else 0) for t, w in enumerate(ways)]
    # A choice with positive part t has total t - (total - t) = 2t - total.
    extreme = sum(w for t, w in enumerate(ways) if abs(2 * t - total) >= observed)
    return extreme / 2 ** len(sizes)


def percentiles(values: list[float]) -> tuple[float, float]:
    """The 2.5th and 97.5th percentiles: a 95% interval from bootstrap samples."""
    values = sorted(values)
    last = len(values) - 1
    return values[round(0.025 * last)], values[round(0.975 * last)]


def _groups(clusters: list) -> list[list[int]]:
    """Answer indices grouped by cluster label, in order of first appearance."""
    groups: dict = {}
    for i, label in enumerate(clusters):
        groups.setdefault(label, []).append(i)
    return list(groups.values())


def cluster_bootstrap_diff(
    a: list[bool], b: list[bool], clusters: list, iters: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    """mean(a) - mean(b) on the same answers, with a 95% interval from resampling whole clusters.

    clusters[i] labels answer i's cluster. Each resample draws as many clusters as
    there are, with replacement, and divides their summed differences by their
    number of answers.
    """
    if not a:
        return 0.0, 0.0, 0.0
    groups = _groups(clusters)
    sums = [sum(int(a[i]) - int(b[i]) for i in g) for g in groups]
    sizes = [len(g) for g in groups]
    k = len(groups)
    rng = random.Random(seed)
    samples = []
    for _ in range(iters):
        picks = [rng.randrange(k) for _ in range(k)]
        samples.append(sum(sums[c] for c in picks) / sum(sizes[c] for c in picks))
    lo, hi = percentiles(samples)
    return sum(sums) / len(a), lo, hi


def median(values: list[float]) -> float:
    s = sorted(values)
    mid = len(s) // 2
    return float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def cluster_bootstrap_ratio(
    a: list[float], b: list[float], clusters: list, iters: int = 1000, seed: int = 0
) -> tuple[float, float, float]:
    """median(b) / median(a) on the same answers, with a 95% interval from resampling whole clusters."""
    if not a or median(a) <= 0:
        return 0.0, 0.0, 0.0
    groups = _groups(clusters)
    a_groups = [[a[i] for i in g] for g in groups]
    b_groups = [[b[i] for i in g] for g in groups]
    k = len(groups)
    rng = random.Random(seed)
    samples = []
    for _ in range(iters):
        picks = [rng.randrange(k) for _ in range(k)]
        lean = median([v for c in picks for v in a_groups[c]])
        verbose = median([v for c in picks for v in b_groups[c]])
        samples.append(verbose / lean if lean > 0 else float("inf"))
    lo, hi = percentiles(samples)
    return median(b) / median(a), lo, hi


def _ranks(values: list[float]) -> list[float]:
    """1-based ranks, ties get the average of their ranks."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for t in range(i, j + 1):
            ranks[order[t]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def _pearson(x: list[float], y: list[float]) -> float:
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx == 0 or syy == 0:
        return 0.0
    return sxy / math.sqrt(sxx * syy)


def spearman(x: list[float], y: list[float]) -> float:
    """Do the two rankings agree? 1 = same order, 0 = unrelated, -1 = reversed."""
    return _pearson(_ranks(x), _ranks(y))


def bootstrap_spearman(
    x: list[float], y: list[float], iters: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    rho = spearman(x, y)
    n = len(x)
    rng = random.Random(seed)
    samples = []
    for _ in range(iters):
        idx = [rng.randrange(n) for _ in range(n)]
        samples.append(spearman([x[i] for i in idx], [y[i] for i in idx]))
    lo, hi = percentiles(samples)
    return rho, lo, hi


def fit_linear(x: list[float], y: list[float]) -> tuple[float, float]:
    """Least-squares line y = slope * x + intercept."""
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    slope = 0.0 if sxx == 0 else sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx
    return slope, my - slope * mx


def bradley_terry(wins: dict[tuple[str, str], int], iters: int = 500) -> dict[str, float]:
    """Strength of each model from head-to-head wins, on an Elo-like scale centred on 0.

    wins[(a, b)] = problems a got right and b got wrong; a listed pair has met,
    even with 0 wins. Every pair that met gets half a win each way, so a model
    that never won still gets a finite score. Solved with the iteration of
    Newman (2023), which reaches the same maximum-likelihood strengths as the
    minorise-maximise updates of Hunter (2004) in far fewer steps.
    """
    players = sorted({p for pair in wins for p in pair})
    if not players:
        return {}
    n = len(players)
    index = {p: i for i, p in enumerate(players)}
    w = [[0.0] * n for _ in range(n)]
    met = set()
    for (a, b), count in wins.items():
        i, j = index[a], index[b]
        w[i][j] += count
        met.add((min(i, j), max(i, j)))
    for i, j in met:
        w[i][j] += 0.5
        w[j][i] += 0.5
    opponents = [[j for j in range(n) if (min(i, j), max(i, j)) in met] for i in range(n)]
    won = [[w[i][j] for j in opponents[i]] for i in range(n)]
    lost = [[w[j][i] for j in opponents[i]] for i in range(n)]
    strength = [1.0] * n
    for _ in range(iters):
        before = strength[:]
        # One model at a time, each update using the others' newest strengths: updating them
        # all at once can swing back and forth for ever (two models never settle).
        for i in range(n):
            si = strength[i]
            num = den = 0.0
            for j, w_ij, w_ji in zip(opponents[i], won[i], lost[i]):
                sj = strength[j]
                num += w_ij * sj / (si + sj)
                den += w_ji / (si + sj)
            strength[i] = num / den
        scale = math.exp(sum(math.log(v) for v in strength) / n)
        strength = [v / scale for v in strength]
        if max(abs(x - y) for x, y in zip(strength, before)) < 1e-9:
            break
    return {p: 400 * math.log10(strength[index[p]]) for p in players}
