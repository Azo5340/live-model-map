"""The problems the models are asked, and how their answers are read.

From Apple's GSM-Symbolic dataset, each paired problem comes in two versions:
- "known": the original GSM8K word problem, which models may have seen;
- "modified": the same problem with names and numbers changed.
Comparing the two tests for remembered answers.

Most recent models score above 90 % on those, so they can't be told apart.
The harder versions ("p1": one extra step, "p2": two) spread them out and
drive the quality ranking.

The dataset's licence (CC BY-NC-ND 4.0) doesn't allow sharing the text, so
only problem IDs are stored; the text is downloaded when the job runs, from
the dataset's own files at one fixed revision, so the problems never change.
"""

import http.client
import json
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

try:
    import certifi
    import ssl
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = None

# The dataset's files, pinned to one revision (the Hub's file CDN, not the flaky dataset server).
DATA_URL = ("https://huggingface.co/datasets/apple/GSM-Symbolic/resolve/"
            "93b5b3758d9d9841ffe81d6cd2ae2b030685b078/{config}/test.jsonl")

PROMPT = (
    "Solve the problem. Think step by step, then write the final answer on the last line as: "
    "Answer: <number>\n\nProblem: {question}"
)

_NUMBER = r"-?\$?\d[\d,]*(?:\.\d+)?"


@dataclass(frozen=True)
class Question:
    """One thing a model is asked: (pid, variant) identifies it in answers.jsonl."""

    pid: str
    variant: str  # "known", "modified", "p1" or "p2"
    text: str
    gold: float


@dataclass
class Problem:
    pid: str
    known_q: str
    known_a: float
    modified_q: str
    modified_a: float

    def questions(self) -> list[Question]:
        return [
            Question(self.pid, "known", self.known_q, self.known_a),
            Question(self.pid, "modified", self.modified_q, self.modified_a),
        ]


def _to_float(text: str) -> float:
    return float(text.replace("$", "").replace(",", "").rstrip("."))


def parse_gold(answer: str) -> float:
    """The reference answer: the number after '####'."""
    return _to_float(answer.split("####")[-1].strip())


def extract_answer(reply: str) -> float | None:
    """The model's final answer: its last 'Answer:' line, else the last number it wrote."""
    lines = re.findall(r"answer\W*?:?\**\s*(" + _NUMBER + ")", reply or "", flags=re.IGNORECASE)
    if lines:
        return _to_float(lines[-1])
    numbers = re.findall(_NUMBER, reply or "")
    return _to_float(numbers[-1]) if numbers else None


def _get_with_retries(url: str, attempts: int = 4, pause=time.sleep) -> str:
    """A download that fails for a moment is tried again after a pause."""
    request = urllib.request.Request(url, headers={"User-Agent": "live-model-map/0.1"})

    def get() -> str:
        with urllib.request.urlopen(request, timeout=60, context=SSL_CONTEXT) as resp:
            return resp.read().decode("utf-8")

    for attempt in range(1, attempts):
        try:
            return get()
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, UnicodeDecodeError):
            pause(15 * attempt)
    return get()  # last attempt: its error, if any, stops the run


def _fetch_rows(config: str = "main") -> list[dict]:
    """One version of each base problem (instance 0): 100 in "main" and "p1", 50 in "p2"."""
    text = _get_with_retries(DATA_URL.format(config=config))
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [r for r in rows if int(r["instance"]) == 0]


def _sample(rows: list[dict], n: int, seed: int) -> list[tuple[str, dict]]:
    """A fixed sample of n base problems (same seed, same problems, every run), one row each."""
    by_original: dict[str, dict] = {}
    for row in rows:
        oid = str(row["original_id"])
        current = by_original.get(oid)
        if current is None or int(row["instance"]) < int(current["instance"]):
            by_original[oid] = row
    ids = sorted(by_original, key=lambda x: (len(x), x))
    picked = sorted(random.Random(seed).sample(ids, min(n, len(ids))), key=lambda x: (len(x), x))
    return [(oid, by_original[oid]) for oid in picked]


def load_problems(n: int = 60, seed: int = 7, rows: list[dict] | None = None) -> list[Problem]:
    """n paired problems: the original and the same problem with new names and numbers."""
    rows = _fetch_rows() if rows is None else rows
    return [
        Problem(
            pid=f"{oid}:{row['instance']}",
            known_q=row["original_question"],
            known_a=parse_gold(row["original_answer"]),
            modified_q=row["question"],
            modified_a=parse_gold(row["answer"]),
        )
        for oid, row in _sample(rows, n, seed)
    ]


HARDER_LEVELS = ("p2", "p1")  # hardest first, so a run cut short still has the most telling answers


def load_harder(n: int = 50, seed: int = 7, rows: dict[str, list[dict]] | None = None) -> list[Question]:
    """n problems from each harder level ("p1": one extra step, "p2": two); p2 only has 50."""
    out = []
    for level in HARDER_LEVELS:
        level_rows = _fetch_rows(level) if rows is None else rows.get(level, [])
        out += [
            Question(f"{oid}:{row['instance']}", level, row["question"], parse_gold(row["answer"]))
            for oid, row in _sample(level_rows, n, seed)
        ]
    return out
