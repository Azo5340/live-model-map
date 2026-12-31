"""OpenRouter source for the Live Model Map: price, served context window and live status.

OpenRouter's public catalogue (no API key needed) tags many open models with
their Hugging Face repo id, which is how we join the two sources
(fetch_openrouter). Each model's endpoints list gives the uptime of every
provider serving it (fetch_status).

cost_per_1k_tokens is a blended price: 3 input tokens for 1 output token,
in USD per 1,000 tokens.
"""

from web import NETWORK_ERRORS, get_json

OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"
# A provider whose uptime (%) is at least this counts as working.
OPERATIONAL_UPTIME = 95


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
    provider's uptime decides: >= 95% operational, > 0% degraded, otherwise (or
    no provider left) down. Each provider's uptime over the last 30 minutes is
    used, or over the last 5 minutes when it has no 30-minute figure (the
    5-minute figure alone flaps too much for a check every 15 minutes).
    Returns (status, human-readable detail, best uptime in %), or None if the
    lookup failed or no provider reports an uptime; it never raises.
    """
    # Keep any ":free" suffix: free-only models have no endpoints under the bare slug.
    try:
        endpoints = get_json(f"{OPENROUTER_MODELS}/{openrouter_id}/endpoints", timeout=15)["data"]["endpoints"]
    except (*NETWORK_ERRORS, KeyError, TypeError):
        return None
    if not endpoints:
        return "down", "No provider serves this model on OpenRouter", 0.0

    readings = []  # (uptime in %, window it covers) for each provider that reports one
    try:
        for e in endpoints:
            for key, window in (("uptime_last_30m", "30-min"), ("uptime_last_5m", "5-min")):
                if e.get(key) is not None:
                    readings.append((float(e[key]), window))
                    break
    except (AttributeError, TypeError, ValueError):  # a malformed reply counts as a failed lookup
        return None
    if not readings:
        return None
    best, window = max(readings, key=lambda r: r[0])
    healthy = sum(1 for uptime, _ in readings if uptime >= OPERATIONAL_UPTIME)
    availability = round(best, 1)
    detail = f"{healthy}/{len(readings)} providers OK, best {window} availability: {availability:g}%"
    if best >= OPERATIONAL_UPTIME:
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
    """Return {hugging face repo id (lowercase): {"cost_per_1k_tokens", "context_window", "openrouter_id"}}.

    Raises if the catalogue can't be read, or if it tags no model with a Hugging
    Face repo id: an empty answer must not pass for "OpenRouter serves none of them".
    """
    models = by_hf_repo(get_json(OPENROUTER_MODELS)["data"], lambda entry: {
        "cost_per_1k_tokens": _blended_cost_per_1k(entry.get("pricing") or {}),
        "context_window": entry.get("context_length"),
        "openrouter_id": entry["id"],
    })
    if not models:
        raise ValueError("the catalogue tags no model with a Hugging Face repo id")
    return models
