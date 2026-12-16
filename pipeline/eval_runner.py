"""Asks models the problems through OpenRouter, without ever going over budget.

Every answer is appended to a JSONL file as soon as it arrives, so a run that
stops (budget reached, error, timeout) loses nothing, and the next run picks
up where it left off. A reply cut off by a lower token limit than today's is
asked again; the newest answer to a question is the one that counts. Several models are asked at once (one question at a
time each); the worst-case cost of every call in flight is set aside first,
so the budget holds however many run together.
"""

import json
import random
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from eval_problems import PROMPT, Question, extract_answer

try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()

CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_TOKENS = 12000  # room for "thinking" models to finish; most replies use far less
FIRST_MAX_TOKENS = 4000  # the limit of answers saved before each answer recorded its own
PROMPT_TOKENS_BOUND = 600  # our longest prompt is well under this
MAX_FAILURES = 3  # failed calls in a row before a model is left for the next run
RETRY_PAUSE = 10.0  # seconds, times the number of failures so far


class ClientError(Exception):
    pass


class Client(Protocol):
    def ask(self, openrouter_id: str, prompt: str) -> dict: ...


class OpenRouterClient:
    def __init__(self, api_key: str, prices: dict[str, tuple[float, float, float]] | None = None):
        self.api_key = api_key
        self.prices = prices or {}

    def ask(self, openrouter_id: str, prompt: str) -> dict:
        body = {
            "model": openrouter_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": MAX_TOKENS,
            "usage": {"include": True},
            "provider": {"sort": "price"},
        }
        if openrouter_id in self.prices:
            # Never fall back to a provider pricier than the catalogue price ($ per million tokens).
            prompt, completion, request = self.prices[openrouter_id]
            body["provider"]["max_price"] = {"prompt": prompt * 1e6, "completion": completion * 1e6, "request": request}
        request = urllib.request.Request(
            CHAT_URL,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "live-model-map/0.1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=300, context=SSL_CONTEXT) as resp:
                data = json.load(resp)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            raise ClientError(str(e)) from e
        if "error" in data or not data.get("choices"):
            raise ClientError(str(data.get("error") or "no reply"))
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        return {
            "text": (choice.get("message") or {}).get("content") or "",
            "finish_reason": choice.get("finish_reason") or "",
            "cost": usage.get("cost"),
            "prompt_tokens": usage.get("prompt_tokens") or 0,
            "completion_tokens": usage.get("completion_tokens") or 0,
        }


class FakeClient:
    """Stand-in for tests and dry runs: right with a set probability, costs 0.001 $ a call."""

    def __init__(self, accuracy_known: float, accuracy_modified: float, seed: int, questions: list[Question],
                 accuracy_harder: float | None = None):
        harder = accuracy_modified - 0.15 if accuracy_harder is None else accuracy_harder
        self.accuracy = {"known": accuracy_known, "modified": accuracy_modified, "p1": harder, "p2": harder}
        self.rng = random.Random(seed)
        self.lock = threading.Lock()
        self.gold = {PROMPT.format(question=q.text): (q.gold, q.variant) for q in questions}

    def ask(self, openrouter_id: str, prompt: str) -> dict:
        gold, variant = self.gold[prompt]
        with self.lock:
            right = self.rng.random() < self.accuracy[variant]
        answer = gold if right else gold + 1
        return {"text": f"Working...\nAnswer: {answer:g}", "finish_reason": "stop", "cost": 0.001,
                "prompt_tokens": 100, "completion_tokens": 50}


def load_answers(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def current_answers(answers: list[dict]) -> list[dict]:
    """The answer that counts for each (model, question): the newest one."""
    latest = {(a["model_id"], a["pid"], a["variant"]): a for a in answers}
    return list(latest.values())


def cut_short(answer: dict) -> bool:
    """Cut off by a lower token limit than today's, so worth asking again."""
    return bool(answer.get("truncated")) and answer.get("max_tokens", FIRST_MAX_TOKENS) < MAX_TOKENS


def spent_so_far(answers: list[dict]) -> float:
    return sum(a.get("cost") or 0 for a in answers)


def run(
    client: Client,
    todo: list[tuple[str, str, Question]],
    answers_path: Path,
    budget: float,
    spent: float,
    price: dict[str, tuple[float, float, float]],
    deadline: float | None = None,
    clock=time.monotonic,
    workers: int = 1,
    pause=time.sleep,
) -> float:
    """Ask each (model, question) not answered yet, or cut short by a lower token limit;
    stop before the budget could be crossed.

    todo = [(map model id, openrouter id, question)], in the order each model should be asked.
    price[openrouter_id] = ($ per prompt token, $ per completion token, $ per request).
    Up to `workers` models are asked at the same time. A failed call is retried after a
    pause; after MAX_FAILURES failures in a row the model is left for the next run.
    Stops at `deadline` (a `clock()` value) so the job always has time to save.
    Scores go to answers_path (public); the reply text, which often restates the
    problem, goes to replies.jsonl next to it (git-ignored, never published). Returns the new total spent.
    """
    done = {(a["model_id"], a["pid"], a["variant"]) for a in current_answers(load_answers(answers_path))
            if not cut_short(a)}
    queues: dict[str, list[tuple[str, Question]]] = {}
    for model_id, openrouter_id, q in todo:
        if (model_id, q.pid, q.variant) not in done:
            queues.setdefault(model_id, []).append((openrouter_id, q))

    lock = threading.Lock()
    state = {"spent": spent, "reserved": 0.0, "stop": False}
    worst_seen: dict[str, float] = {}  # a model that costs more than estimated raises its own estimate
    answers_path.parent.mkdir(parents=True, exist_ok=True)

    with answers_path.open("a") as out, answers_path.with_name("replies.jsonl").open("a") as replies:

        def save(model_id: str, q: Question, reply: dict, cost: float) -> None:
            extracted = extract_answer(reply["text"])
            truncated = reply["finish_reason"] == "length"
            replies.write(json.dumps({"model_id": model_id, "pid": q.pid, "variant": q.variant,
                                      "reply": reply["text"]}) + "\n")
            replies.flush()
            out.write(json.dumps({
                "model_id": model_id,
                "pid": q.pid,
                "variant": q.variant,
                "extracted": extracted,
                "gold": q.gold,
                "correct": extracted is not None and abs(extracted - q.gold) < 1e-6 and not truncated,
                "truncated": truncated,
                "max_tokens": MAX_TOKENS,
                "cost": cost,
                "tokens": {"prompt": reply["prompt_tokens"], "completion": reply["completion_tokens"]},
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }) + "\n")
            out.flush()

        def ask_model(model_id: str) -> None:
            failures = 0
            for openrouter_id, q in queues[model_id]:
                while True:
                    with lock:
                        if state["stop"] or (deadline is not None and clock() >= deadline):
                            state["stop"] = True
                            return
                        prompt_price, completion_price, request_price = price[openrouter_id]
                        estimate = prompt_price * PROMPT_TOKENS_BOUND + completion_price * MAX_TOKENS + request_price
                        worst = max(estimate, worst_seen.get(openrouter_id, 0.0))
                        if state["spent"] + state["reserved"] + worst > budget:
                            state["stop"] = True
                            return
                        state["reserved"] += worst
                    try:
                        reply = client.ask(openrouter_id, PROMPT.format(question=q.text))
                    except Exception:  # noqa: BLE001 — retried, then only this model waits for the next run
                        with lock:
                            state["reserved"] -= worst
                        failures += 1
                        if failures >= MAX_FAILURES:
                            return
                        pause(RETRY_PAUSE * failures)
                        continue
                    failures = 0
                    cost = reply["cost"] if reply.get("cost") is not None else worst
                    with lock:
                        state["reserved"] -= worst
                        state["spent"] += cost
                        worst_seen[openrouter_id] = max(worst_seen.get(openrouter_id, 0.0), cost)
                        save(model_id, q, reply, cost)
                    break

        if workers <= 1:
            for model_id in queues:
                ask_model(model_id)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for future in [pool.submit(ask_model, m) for m in queues]:
                    future.result()  # re-raises a bug in a worker instead of hiding it
    return state["spent"]
