"""Turns raw answers into the numbers the site shows (eval.json).

Only claims the statistics support are made: "remembers answers" needs a drop
that is clearly more than chance, "tied" means the gap could be luck,
"underrated" needs a clear win over a model downloaded 10x more, and the
headline is only written when one of its rules actually holds. Both "remembers"
and "underrated" tighten their threshold for the number of tests made
(Bonferroni), so testing many models doesn't produce flags by luck.

Efficiency: how many tokens a model writes per answer (median, hidden
reasoning included). For anyone running a model, that is waiting time and
compute. Two models only count as equally accurate when the gap between them
could be luck, and a token gap is only reported when its 95 % interval is
clearly above MIN_TOKEN_RATIO.
"""

import random

from eval_runner import MAX_TOKENS, current_answers
from eval_stats import (
    bootstrap_spearman, bradley_terry, fit_linear, mcnemar_p, median, paired_bootstrap_diff, paired_bootstrap_ratio,
    spearman, wilson,
)

MIN_FOR_MEMORISES = 30  # answers per set before a drop can be called
MIN_ARENA_OVERLAP = 5  # models with both scores before putting them on one scale
MIN_ARENA_AGREEMENT = 0.5  # rank correlation between the two scales needed to merge them
MIN_FOR_POPULARITY = 10  # models with a quality score before correlating with downloads
MIN_SHARED_FOR_BEATS = 30  # problems both models answered before one can clearly beat the other
DOWNLOAD_GAP = 10  # "underrated": clearly beats a model with at least this many times its downloads
PAIRED = ("known", "modified")
HARDER = ("p1", "p2")
QUALITY_RESAMPLES = 200
MIN_TOKEN_RATIO = 2.0  # "same accuracy, N× the tokens" only when the interval is above this
MIN_FOR_EFFICIENCY = 100  # answers a model needs before its token use is compared


def _score(answers: list[dict]) -> dict:
    k, n = sum(a["correct"] for a in answers), len(answers)
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "lo": lo, "hi": hi}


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
    """Bradley-Terry score per model, with a 95 % interval from resampling problems."""
    if len(correct) < 2:
        return {}
    items = sorted({item for c in correct.values() for item in c})
    point = bradley_terry(_wins(correct, items))
    pids = sorted({pid for pid, _ in items})
    by_pid = {pid: [it for it in items if it[0] == pid] for pid in pids}
    rng = random.Random(0)
    samples: dict[str, list[float]] = {m: [] for m in point}
    for _ in range(QUALITY_RESAMPLES):
        resampled = [it for _ in pids for it in by_pid[pids[rng.randrange(len(pids))]]]
        for m, v in bradley_terry(_wins(correct, resampled), iters=200).items():
            samples[m].append(v)
    out = {}
    for m, v in point.items():
        s = sorted(samples[m])
        out[m] = (v, s[round(0.025 * (len(s) - 1))], s[round(0.975 * (len(s) - 1))])
    return out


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

    # "Remembers answers" is tested once per model, so the threshold is corrected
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
            mean, lo, hi = paired_bootstrap_diff([k_by[p] for p in paired], [m_by[p] for p in paired])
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

    # Tied = the gap between two models could be luck (McNemar, all answers pooled).
    measured = sorted(entries)
    for i, a in enumerate(measured):
        for b in measured[i + 1:]:
            shared = correct[a].keys() & correct[b].keys()
            if not shared:
                continue
            ab = sum(correct[a][i] and not correct[b][i] for i in shared)
            ba = sum(correct[b][i] and not correct[a][i] for i in shared)
            if mcnemar_p(ab, ba) >= 0.05:
                entries[a]["tied_with"].append(b)
                entries[b]["tied_with"].append(a)

    # Underrated = clearly out-reasons a model downloaded at least 10x more, on the same problems.
    # Every such pair is one test, so the threshold is divided by their number (Bonferroni).
    contests = []
    for a in measured:
        for b in measured:
            if a == b or entries[b]["downloads"] < DOWNLOAD_GAP * max(1, entries[a]["downloads"]):
                continue
            shared = correct[a].keys() & correct[b].keys()
            if len(shared) < MIN_SHARED_FOR_BEATS:
                continue
            ab = sum(correct[a][i] and not correct[b][i] for i in shared)
            ba = sum(correct[b][i] and not correct[a][i] for i in shared)
            contests.append((a, b, ab, ba))
    beats_alpha = 0.05 / max(1, len(contests))
    for a, b, ab, ba in contests:
        if ab > ba and mcnemar_p(ab, ba) < beats_alpha:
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
    """The widest token gap between two models that are equally accurate and among the most accurate.

    "Among the most accurate" = the best model and those tied with it; "equally accurate" =
    tied with each other (McNemar, see "tied_with"). The gap is the ratio of their median
    tokens per answer on the questions both answered, with a 95 % interval from resampling them.
    """
    scored = {m: e for m, e in entries.items() if len(by_model.get(m, [])) >= MIN_FOR_EFFICIENCY and e.get("tokens")}
    if len(scored) < 2:
        return None
    accuracy = {m: sum(a["correct"] for a in by_model[m]) / len(by_model[m]) for m in scored}
    best = max(scored, key=lambda m: (accuracy[m], -scored[m]["tokens"]))
    top = [best] + [m for m in scored[best]["tied_with"] if m in scored]
    pairs = [(scored[b]["tokens"] / scored[a]["tokens"], a, b) for a in top for b in top
             if a != b and b in scored[a]["tied_with"] and scored[b]["tokens"] > scored[a]["tokens"]]
    if not pairs:
        return None
    _, lean, verbose = max(pairs)
    a_by = {(x["pid"], x["variant"]): _tokens(x) for x in by_model[lean]}
    b_by = {(x["pid"], x["variant"]): _tokens(x) for x in by_model[verbose]}
    shared = sorted(a_by.keys() & b_by.keys())
    ratio, lo, hi = paired_bootstrap_ratio([a_by[k] for k in shared], [b_by[k] for k in shared])
    if lo < MIN_TOKEN_RATIO:
        return None
    return {"lean": lean, "verbose": verbose, "ratio": ratio, "lo": lo, "hi": hi,
            "lean_tokens": scored[lean]["tokens"], "verbose_tokens": scored[verbose]["tokens"]}


def headline(summary: dict) -> str | None:
    models = summary.get("models") or {}
    names = summary.get("names") or {}

    # 1. Equally accurate models, one writing several times more tokens per answer (see "efficiency").
    eff = summary.get("efficiency")
    if eff:
        return (f"Same accuracy, {eff['ratio']:.1f}× the tokens (95% CI {eff['lo']:.1f}–{eff['hi']:.1f}×): "
                f"{names.get(eff['verbose'], eff['verbose'])} writes {eff['verbose_tokens']:,} per answer, "
                f"{names.get(eff['lean'], eff['lean'])} {eff['lean_tokens']:,}.")

    # 2. Popular models clearly out-reasoned by a model with 10x fewer downloads (see "beats").
    beaten = {b for e in models.values() for b in e.get("beats") or []}
    if beaten:
        tested = sum(1 for e in models.values() if e.get("known"))
        return (f"{len(beaten)} of the {tested} most downloaded models tested reason worse than "
                f"a model with 10× fewer downloads.")

    # 3. The clearest case of remembering answers.
    remembering = [(e["drop"]["mean"], m) for m, e in models.items() if e.get("memorises")]
    if remembering:
        mean, m = max(remembering)
        return f"{names.get(m, m)} drops {round(100 * mean)} points when only the numbers change."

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
