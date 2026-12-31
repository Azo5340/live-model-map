"""LMArena (Chatbot Arena) Elo ratings for the Live Model Map.

Reads the public leaderboard dataset lmarena-ai/leaderboard-dataset (config
"text", split "latest", category "overall") through the Hugging Face
datasets-server API. Ratings are matched to models by name only when the names
are identical once case and punctuation are ignored ("Llama 3.1 8B Instruct" ↔
"Llama-3.1-8B-Instruct"); variants such as "(Thinking)" are not attached to the
base model, so some models stay without a rating rather than get a wrong one.
"""

import re

from web import get_json

ROWS_URL = (
    "https://datasets-server.huggingface.co/rows?dataset=lmarena-ai/leaderboard-dataset"
    "&config=text&split=latest&offset={offset}&length={length}"
)
PAGE_SIZE = 100  # rows per request, the most the API returns
MAX_PAGES = 120  # the whole split is ~11.6k rows; "overall" comes first


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", name.lower())


def fetch_ratings() -> dict:
    """{"date": leaderboard date, "ratings": {normalized name: {...}}} for the overall text arena.

    Raises if the leaderboard can't be read or holds no "overall" rating.
    """
    overall = []
    for page in range(MAX_PAGES):
        data = get_json(ROWS_URL.format(offset=page * PAGE_SIZE, length=PAGE_SIZE), timeout=60)
        rows = [r["row"] for r in data["rows"]]
        page_overall = [r for r in rows if r.get("category") == "overall"]
        overall += page_overall
        # Rows are grouped by category with "overall" first: stop at the first page
        # that holds anything else (the very first one, if "overall" is missing).
        if not rows or len(page_overall) < len(rows) or (page + 1) * PAGE_SIZE >= data["num_rows_total"]:
            break

    ratings: dict[str, dict] = {}
    for r in overall:
        key = normalize_name(r["model_name"])
        entry = {
            "name": r["model_name"],
            "rating": round(r["rating"]),
            "rank": int(r["rank"]) if r.get("rank") is not None else None,
            "votes": int(r["vote_count"]) if r.get("vote_count") is not None else None,
        }
        # Same normalized name twice: keep the better-supported rating.
        if key not in ratings or (entry["votes"] or 0) > (ratings[key]["votes"] or 0):
            ratings[key] = entry
    if not ratings:
        raise ValueError('the leaderboard has no "overall" rating')
    dates = sorted({r.get("leaderboard_publish_date") for r in overall if r.get("leaderboard_publish_date")})
    return {"date": dates[-1] if dates else None, "ratings": ratings}
