"""Price and served context window for open models listed on OpenRouter.

OpenRouter's public catalogue (no API key needed) tags many open models with
their Hugging Face repo id, which is how we join the two sources.

cost_per_1k_tokens is a blended price: 3 input tokens for 1 output token,
in USD per 1,000 tokens.
"""

from web import NETWORK_ERRORS, get_json

OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"


def _blended_cost_per_1k(pricing: dict) -> float | None:
    try:
        prompt = float(pricing["prompt"])
        completion = float(pricing["completion"])
    except (KeyError, TypeError, ValueError):
        return None
    if prompt < 0 or completion < 0:  # routers with variable pricing report -1
        return None
    return round((3 * prompt + completion) / 4 * 1000, 6)


def fetch_status(openrouter_id: str) -> tuple[str, str, float] | None:
    """Availability of a model across the providers serving it on OpenRouter.

    The model counts as usable if at least one provider serves it, so the best
    provider's uptime over the last 30 minutes decides (the 5-minute figure
    flaps too much for a check every 10 minutes):
    >= 95% operational, > 0% degraded, otherwise (or no provider left) down.
    Returns (status, human-readable detail, best uptime in %), or None if the lookup failed.
    """
    # Keep any ":free" suffix: free-only models have no endpoints under the bare slug.
    try:
        endpoints = get_json(f"{OPENROUTER_MODELS}/{openrouter_id}/endpoints", timeout=15)["data"]["endpoints"]
    except (*NETWORK_ERRORS, KeyError, TypeError):
        return None
    if not endpoints:
        return "down", "No provider serves this model on OpenRouter", 0.0

    uptimes = [
        e.get("uptime_last_30m") if e.get("uptime_last_30m") is not None else e.get("uptime_last_5m")
        for e in endpoints
    ]
    uptimes = [u for u in uptimes if u is not None]
    if not uptimes:
        return None
    best = max(uptimes)
    healthy = sum(1 for u in uptimes if u >= 95)
    detail = f"{healthy}/{len(endpoints)} providers OK, best 30-min availability: {best:.0f}%"
    availability = round(float(best), 1)
    if best >= 95:
        return "operational", detail, availability
    if best > 0:
        return "degraded", detail, availability
    return "down", detail, availability


def by_hf_repo(catalogue: list[dict], describe) -> dict[str, dict]:
    """{hugging face repo id (lowercase): describe(entry)} for the catalogue's open models.

    describe returns a dict with "openrouter_id", or None to skip the entry. A model
    can be listed twice ("x/y" and "x/y:free"): the paid listing wins, so a free
    tier with tight rate limits never stands for the model.
    """
    by_repo: dict[str, dict] = {}
    for entry in catalogue:
        repo = entry.get("hugging_face_id")
        info = describe(entry) if repo else None
        if info is None:
            continue
        current = by_repo.get(repo.lower())
        if current is None or current["openrouter_id"].endswith(":free"):
            by_repo[repo.lower()] = info
    return by_repo


def fetch_openrouter() -> dict[str, dict]:
    """Return {hugging face repo id (lowercase): {"cost_per_1k_tokens", "context_window", "openrouter_id"}}."""
    return by_hf_repo(get_json(OPENROUTER_MODELS)["data"], lambda entry: {
        "cost_per_1k_tokens": _blended_cost_per_1k(entry.get("pricing") or {}),
        "context_window": entry.get("context_length"),
        "openrouter_id": entry["id"],
    })
