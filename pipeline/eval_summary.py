"""Turns raw answers into the numbers the site shows (eval.json).

Only claims the statistics support are made: "memorises" needs a score with new
names and numbers clearly below the score on the originals, "tied" means the gap
could be luck, "underrated" needs a clear win over a model downloaded 10× more,
and the headline is only written when one of its rules actually holds. Both
"memorises" and "underrated" tighten their threshold for the number of tests
made (Bonferroni), so testing many models doesn't produce flags by luck.

The versions of one problem aren't independent evidence (see cluster_of): two
models are compared with an exact sign-flip test on their per-problem
differences, and the intervals that compare models (accuracy edge, token ratio,
combined score) resample whole problems. A single model's score keeps a Wilson
interval over its answers.

Efficiency: how many tokens a model writes per answer (median, hidden
reasoning included). For anyone running a model, that is waiting time and
compute. A token gap is only reported between two models that answered every
question and are both among the most accurate (the best model or tied with it),
when the verbose one is no more accurate (the 95% upper bound of its accuracy
edge over the lean one is at most MAX_ACCURACY_EDGE), and both the token ratio
and its 95% lower bound are at least MIN_TOKEN_RATIO.
"""

import random
from collections import Counter

from eval_runner import MAX_TOKENS, current_answers
from eval_stats import (
    bootstrap_spearman, bradley_terry, cluster_bootstrap_diff, cluster_bootstrap_ratio, fit_linear, mcnemar_p, median,
    percentiles, sign_flip_p, spearman, wilson,
)

MIN_FOR_MEMORISES = 30  # answers per set before a drop can be called
MIN_ARENA_OVERLAP = 5  # models with both scores before putting them on one scale
MIN_ARENA_AGREEMENT = 0.5  # rank correlation between the two scales needed to merge them
MIN_FOR_POPULARITY = 10  # models with a quality score before correlating with downloads
MIN_SHARED_FOR_BEATS = 30  # questions both models answered before one can clearly beat the other
DOWNLOAD_GAP = 10  # "underrated": clearly beats a model with at least this many times its downloads
PAIRED = ("known", "modified")
HARDER = ("p1", "p2")
QUALITY_RESAMPLES = 1000
MIN_TOKEN_RATIO = 2.0  # "N× the tokens" only when the ratio and its 95% lower bound are at least this
MAX_ACCURACY_EDGE = 0.02  # "no more accurate": the verbose model's edge has a 95% upper bound at most this
MIN_FOR_EFFICIENCY = 100  # questions in the full set before token use is compared


def cluster_of(pid: str) -> str:
    """The unit the tests and intervals treat as independent: one GSM8K problem.

    A pid is "<GSM8K problem id>:<instance>". The original ("known"), the same
    problem with new names and numbers ("modified") and its harder versions ("p1",
    "p2") all come from that GSM8K problem, so a model that gets one right tends
    to get the others right. Their answers are tested as one cluster and
    resampled together.
    """
    return pid.split(":")[0]


def _score(answers: list[dict]) -> dict:
    k, n = sum(a["correct"] for a in answers), len(answers)
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "lo": lo, "hi": hi}


def _compare(x: dict[tuple, bool], y: dict[tuple, bool]) -> tuple[int, list[int]]:
    """Questions both models answered, and per cluster how many more of them x got right than y."""
    shared = x.keys() & y.keys()
    net: dict[str, int] = {}
    for item in shared:
        cluster = cluster_of(item[0])
        net[cluster] = net.get(cluster, 0) + x[item] - y[item]
    return len(shared), list(net.values())


def _wins(correct: dict[str, dict[tuple, bool]], items: list[tuple]) -> dict[tuple[str, str], int]:
    wins: dict[tuple[str, str], int] = {}
    models = sorted(correct)
    for i, a in enumerate(models):
        for b in models[i + 1:]:
            ab = ba = shared = 0
            for item in items:
                x, y = correct[a].get(item), correct[b].get(item)
                if x is None or y is None:
                    continue
                shared += 1
                ab += x and not y
                ba += y and not x
            if shared:  # models that never answered the same problem aren't compared
                wins[(a, b)] = ab
                wins[(b, a)] = ba
    return wins


def _measured_quality(correct: dict[str, dict[tuple, bool]]) -> dict[str, tuple[float, float, float]]:
    """Bradley-Terry score per model, with a 95% interval from resampling problems (see cluster_of)."""
    if len(correct) < 2:
        return {}
    items = sorted({item for c in correct.values() for item in c})
    point = bradley_terry(_wins(correct, items))
    by_cluster: dict[str, list[tuple]] = {}
    for item in items:
        by_cluster.setdefault(cluster_of(item[0]), []).append(item)
    # Head-to-head counts per cluster, worked out once: a resample only adds them up.
    per_cluster = [_wins(correct, group) for group in by_cluster.values()]
    nonzero = [[(pair, count) for pair, count in w.items() if count] for w in per_cluster]
    # Pairs that answered a common question in every cluster meet in every resample;
    # the others meet only when a cluster they share is drawn.
    met = set().union(*per_cluster)
    always = {pair for pair in met if all(pair in w for w in per_cluster)}
    sometimes = met - always
    rng = random.Random(0)
    samples: dict[str, list[float]] = {m: [] for m in point}
    for _ in range(QUALITY_RESAMPLES):
        drawn = Counter(rng.randrange(len(per_cluster)) for _ in per_cluster)
        wins = dict.fromkeys(always, 0)
        wins.update((pair, 0) for pair in sometimes if any(pair in per_cluster[c] for c in drawn))
        for c, times in drawn.items():
            for pair, count in nonzero[c]:
                wins[pair] += times * count
        # A model none of whose problems was drawn has no score in this resample.
        for m, v in bradley_terry(wins).items():
            samples[m].append(v)
    return {m: (v, *percentiles(samples[m])) for m, v in point.items()}


def summarize(answers: list[dict], models: list[dict], claimed: dict[str, float | None], now: str,
              budget: float = 10) -> dict:
    nodes = {m["id"]: m for m in models}
    downloads = {mid: (m.get("usage") or {}).get("download_count_24h") or 0 for mid, m in nodes.items()}
    arena = {mid: (m.get("metrics") or {}).get("elo_score") for mid, m in nodes.items()}
    arena = {mid: v for mid, v in arena.items() if v is not None}

    by_model: dict[str, list[dict]] = {}
    for a in current_answers(answers):  # a question asked again counts once, with its newest answer
        by_model.setdefault(a["model_id"], []).append(a)
    correct = {mid: {(a["pid"], a["variant"]): bool(a["correct"]) for a in rows} for mid, rows in by_model.items()}

    # "Memorises" is tested once per model, so the threshold is corrected
    # for the number of models (Bonferroni): with 30 models, p < 0.05 / 30.
    memorise_alpha = 0.05 / max(1, len(by_model))
    entries: dict[str, dict] = {}
    for mid, rows in by_model.items():
        known = [a for a in rows if a["variant"] == "known"]
        modified = [a for a in rows if a["variant"] == "modified"]
        harder = [a for a in rows if a["variant"] in HARDER]
        k_by, m_by = {a["pid"]: a["correct"] for a in known}, {a["pid"]: a["correct"] for a in modified}
        paired = sorted(k_by.keys() & m_by.keys())
        drop = None
        clear_drop = False
        if paired:
            # One known and one modified answer per problem: each problem is its own cluster.
            mean, lo, hi = cluster_bootstrap_diff([k_by[p] for p in paired], [m_by[p] for p in paired],
                                                  [cluster_of(p) for p in paired])
            drop = {"mean": mean, "lo": lo, "hi": hi}
            only_known = sum(k_by[p] and not m_by[p] for p in paired)
            only_modified = sum(m_by[p] and not k_by[p] for p in paired)
            clear_drop = only_known > only_modified and mcnemar_p(only_known, only_modified) < memorise_alpha
        entries[mid] = {
            "known": _score(known),
            "modified": _score(modified),
            "harder": _score(harder) if harder else None,
            "drop": drop,
            "memorises": clear_drop and len(known) >= MIN_FOR_MEMORISES and len(modified) >= MIN_FOR_MEMORISES,
            "truncated": sum(bool(a.get("truncated")) for a in rows),
            "tokens": round(median([_tokens(a) for a in rows])) if any("tokens" in a for a in rows) else None,
            "claimed_gsm8k": claimed.get(mid),
            "quality": None,
            "underrated": False,
            "beats": [],
            "tied_with": [],
            "downloads": downloads.get(mid, 0),
        }

    # Tied = the gap between two models could be luck (sign-flip test on every question both answered).
    measured = sorted(entries)
    for i, a in enumerate(measured):
        for b in measured[i + 1:]:
            shared, diffs = _compare(correct[a], correct[b])
            if shared and sign_flip_p(diffs) >= 0.05:
                entries[a]["tied_with"].append(b)
                entries[b]["tied_with"].append(a)

    # Underrated = clearly out-reasons a model downloaded at least 10× more, on the same questions.
    # Every such pair is one test, so the threshold is divided by their number (Bonferroni).
    contests = []
    for a in measured:
        for b in measured:
            if a == b or entries[b]["downloads"] < DOWNLOAD_GAP * max(1, entries[a]["downloads"]):
                continue
            shared, diffs = _compare(correct[a], correct[b])
            if shared >= MIN_SHARED_FOR_BEATS:
                contests.append((a, b, diffs))
    beats_alpha = 0.05 / max(1, len(contests))
    for a, b, diffs in contests:
        if sum(diffs) > 0 and sign_flip_p(diffs) < beats_alpha:
            entries[a]["beats"].append(b)
            entries[a]["underrated"] = True

    # One quality scale: Bradley-Terry on our answers, mapped onto LMArena when enough models have both.
    bt = _measured_quality(correct)
    overlap = [m for m in bt if m in arena]
    # Only merge when both scales rank the shared models in roughly the same order;
    # otherwise the conversion would squash every score onto one value.
    agree = len(overlap) >= MIN_ARENA_OVERLAP and spearman(
        [bt[m][0] for m in overlap], [arena[m] for m in overlap]
    ) >= MIN_ARENA_AGREEMENT
    scale = "arena" if agree else "separate"
    if scale == "arena":
        slope, intercept = fit_linear([bt[m][0] for m in overlap], [arena[m] for m in overlap])
        for mid, (v, lo, hi) in bt.items():
            mapped = [slope * x + intercept for x in (v, lo, hi)]
            value, lo2, hi2 = mapped[0], min(mapped[1:]), max(mapped[1:])
            source = "measured"
            if mid in arena:  # both: average the two, keep the width of our measurement
                shift = (arena[mid] - value) / 2
                value, lo2, hi2, source = value + shift, lo2 + shift, hi2 + shift, "both"
            entries[mid]["quality"] = {"value": value, "lo": lo2, "hi": hi2, "source": source}
        for mid, rating in arena.items():
            if mid not in entries:
                entries[mid] = {
                    "known": None, "modified": None, "harder": None, "drop": None, "memorises": False,
                    "truncated": 0, "tokens": None, "claimed_gsm8k": claimed.get(mid), "underrated": False, "beats": [],
                    "tied_with": [],
                    "downloads": downloads.get(mid, 0),
                    "quality": {"value": rating, "lo": None, "hi": None, "source": "arena"},
                }
    else:
        for mid, (v, lo, hi) in bt.items():
            entries[mid]["quality"] = {"value": v, "lo": lo, "hi": hi, "source": "measured"}

    rated = [m for m, e in entries.items() if e["quality"]]
    popularity = None
    if len(rated) >= MIN_FOR_POPULARITY:
        rho, lo, hi = bootstrap_spearman([entries[m]["downloads"] for m in rated],
                                         [entries[m]["quality"]["value"] for m in rated])
        popularity = {"spearman": rho, "lo": lo, "hi": hi, "n": len(rated)}

    summary = {
        "generated_at": now,
        "budget_usd": budget,
        "spent_usd": round(sum(a.get("cost") or 0 for a in answers), 6),  # every call, replaced answers too
        "problems": len({a["pid"] for a in answers if a["variant"] in PAIRED}),
        "harder": len({(a["pid"], a["variant"]) for a in answers if a["variant"] in HARDER}),
        "max_tokens": MAX_TOKENS,
        "scale": scale,
        "popularity": popularity,
        "efficiency": _efficiency(entries, by_model),
        "names": {mid: nodes[mid]["name"] for mid in entries if mid in nodes},
        "models": entries,
    }
    summary["headline"] = headline(summary)
    return summary


def _tokens(answer: dict) -> int:
    return (answer.get("tokens") or {}).get("completion") or 0


def _efficiency(entries: dict[str, dict], by_model: dict[str, list[dict]]) -> dict | None:
    """The widest token gap among the most accurate models, the verbose one being no more accurate.

    Only models that answered the full question set (every question any model was
    asked), with token counts on every answer, take part. "Among the most accurate"
    = the most accurate of them and those tied with it (see "tied_with"); both models
    must be. "No more accurate" = the verbose model's accuracy edge over the lean one
    has a 95% upper bound of at most MAX_ACCURACY_EDGE. The gap is the ratio of their
    median tokens per answer, reported when it and its 95% lower bound are at least
    MIN_TOKEN_RATIO. Both intervals resample problems (see cluster_of).
    """
    questions = sorted({(a["pid"], a["variant"]) for rows in by_model.values() for a in rows})
    if len(questions) < MIN_FOR_EFFICIENCY:
        return None
    full = {m: {(a["pid"], a["variant"]): a for a in rows} for m, rows in sorted(by_model.items())
            if len(rows) == len(questions) and all("tokens" in a for a in rows)}
    if len(full) < 2:
        return None
    correct = {m: [bool(answers[q]["correct"]) for q in questions] for m, answers in full.items()}
    tokens = {m: [_tokens(answers[q]) for q in questions] for m, answers in full.items()}
    accuracy = {m: sum(c) / len(questions) for m, c in correct.items()}
    typical = {m: median(t) for m, t in tokens.items()}
    best = max(full, key=lambda m: (accuracy[m], -typical[m]))
    top = [best] + [m for m in entries[best]["tied_with"] if m in full]
    pairs = sorted(((typical[v] / typical[lean], lean, v) for lean in top for v in top
                    if v != lean and typical[lean] > 0 and typical[v] >= MIN_TOKEN_RATIO * typical[lean]),
                   reverse=True)
    clusters = [cluster_of(pid) for pid, _ in questions]
    for _, lean, verbose in pairs:
        _, _, edge_hi = cluster_bootstrap_diff(correct[verbose], correct[lean], clusters)
        if edge_hi > MAX_ACCURACY_EDGE:
            continue
        ratio, lo, hi = cluster_bootstrap_ratio(tokens[lean], tokens[verbose], clusters)
        if lo < MIN_TOKEN_RATIO:
            continue
        return {"lean": lean, "verbose": verbose, "ratio": ratio, "lo": lo, "hi": hi,
                "lean_tokens": round(typical[lean]), "verbose_tokens": round(typical[verbose]),
                "lean_accuracy": accuracy[lean], "verbose_accuracy": accuracy[verbose]}
    return None


def _percent(fraction: float) -> str:
    """A share as a whole percentage that never rounds up to 100% unless every answer was right."""
    value = round(100 * fraction)
    return f"{min(value, 99) if fraction < 1 else value}%"


def headline(summary: dict) -> str | None:
    models = summary.get("models") or {}
    names = summary.get("names") or {}

    # 1. Among the most accurate models, one writing several times the tokens of another for no more accuracy.
    eff = summary.get("efficiency")
    if eff:
        verbose, lean = names.get(eff["verbose"], eff["verbose"]), names.get(eff["lean"], eff["lean"])
        return (f"No more accurate, {eff['ratio']:.1f}× the tokens (95% CI {eff['lo']:.1f}–{eff['hi']:.1f}×): "
                f"{verbose} gets {_percent(eff['verbose_accuracy'])} right with {eff['verbose_tokens']:,} tokens "
                f"per answer, {lean} {_percent(eff['lean_accuracy'])} with {eff['lean_tokens']:,}.")

    # 2. Popular models clearly out-reasoned by a model with 10× fewer downloads (see "beats").
    beaten = {b for e in models.values() for b in e.get("beats") or []}
    if beaten:
        tested = sum(1 for e in models.values() if e.get("known"))
        return (f"{len(beaten)} of the {tested} most downloaded models tested reason worse than "
                f"a model with 10× fewer downloads.")

    # 3. The largest drop with new names and numbers among the models flagged "memorises".
    memorising = [(e["drop"]["mean"], m) for m, e in models.items() if e.get("memorises")]
    if memorising:
        mean, m = max(memorising)
        return f"{names.get(m, m)} drops {round(100 * mean)} points when the names and numbers change."

    # 4. How downloads and quality relate: only called a link when the interval excludes zero.
    p = summary.get("popularity")
    if not p:
        return None
    rho = f"ρ = {p['spearman']:.2f}, 95% CI {p['lo']:.2f} to {p['hi']:.2f}, {p['n']} models"
    if p["lo"] > 0:
        return f"More downloaded models do reason better ({rho})."
    if p["hi"] < 0:
        return f"Less downloaded models reason better ({rho})."
    return f"No clear link between downloads and reasoning yet ({rho})."
