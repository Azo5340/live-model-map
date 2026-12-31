"""Hugging Face Hub source for the Live Model Map (used by pipeline/checkup.py).

Per model it fetches the repo id, author, downloads, the declared base model
(cardData.base_model), which becomes parent_model_id, and Hugging Face's own
security scan of the repo's files. Parents (and grandparents) are fetched too
so the lineage links show up. The context window comes from the repo's
config.json.

Price, live status and a fallback context window come from OpenRouter
(openrouter.py), and the Elo rating from LMArena (lmarena.py). The Hub's
"downloads" counter covers the last 30 days, so download_count_24h is an
estimate (downloads / 30).

Set HF_TOKEN to raise rate limits and read gated model configs.
"""

import os
import urllib.error
import urllib.parse

from web import NETWORK_ERRORS, get_json

HF_API = "https://huggingface.co/api/models"
HF_TOKEN = os.getenv("HF_TOKEN")
EXPAND = ["author", "downloads", "cardData"]


def _get_json(url: str, timeout: float = 20):
    headers = {"Accept": "application/json"}
    if HF_TOKEN:
        headers["Authorization"] = f"Bearer {HF_TOKEN}"
    return get_json(url, timeout, headers)


def _query(params: dict) -> str:
    pairs = list(params.items()) + [("expand[]", e) for e in EXPAND]
    return urllib.parse.urlencode(pairs)


def list_models(pipeline_tag: str, sort: str, limit: int) -> list[dict]:
    params = {"pipeline_tag": pipeline_tag, "sort": sort, "direction": "-1", "limit": str(limit)}
    return _get_json(f"{HF_API}?{_query(params)}")


def get_model(repo_id: str) -> dict | None:
    """One model's metadata, including Hugging Face's own security scan of its files."""
    try:
        return _get_json(f"{HF_API}/{urllib.parse.quote(repo_id)}?{_query({'securityStatus': 'true'})}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):  # gated, private or deleted
            return None
        raise


def get_avatar(owner: str) -> str | None:
    """The logo an organization (or user) set on Hugging Face, or None if it has none.

    Generated placeholder avatars (huggingface.co/avatars/...) are ignored: they
    aren't logos, and only the avatar CDN allows cross-origin texture loading.
    """
    for kind in ("organizations", "users"):
        try:
            url = _get_json(f"https://huggingface.co/api/{kind}/{urllib.parse.quote(owner)}/avatar").get("avatarUrl")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        return url if isinstance(url, str) and url.startswith("https://cdn-avatars.huggingface.co/") else None
    return None


# Levels Hugging Face's scanners assign to files. "caution" mostly flags plain
# Python scripts shipped with the model, so it isn't treated as an incident.
SECURITY_ISSUE_LEVELS = ("unsafe", "suspicious")


def security_of(hf_model: dict) -> dict | None:
    """Hugging Face's malware / unsafe-pickle scan result, or None if it wasn't fetched."""
    scan = hf_model.get("securityRepoStatus")
    if scan is None:
        return None
    issues = [
        {"path": f.get("path"), "level": f.get("level")}
        for f in scan.get("filesWithIssues") or []
        if f.get("level") in SECURITY_ISSUE_LEVELS
    ]
    return {"scanned": bool(scan.get("scansDone")), "issues": issues}


def get_context_window(repo_id: str) -> int | None:
    """max_position_embeddings (or an equivalent key) from the repo's config.json, or None.

    A rate limit (HTTP 429) is raised so the caller can stop asking; any other
    failure (no public config.json, a config that isn't a JSON object) gives None.
    """
    url = f"https://huggingface.co/{urllib.parse.quote(repo_id)}/resolve/main/config.json"
    try:
        config = _get_json(url, timeout=10)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise
        return None
    except NETWORK_ERRORS:
        return None
    if not isinstance(config, dict):
        return None
    # Multimodal models nest the language model's config.
    for cfg in (config, config.get("text_config")):
        if isinstance(cfg, dict):
            for key in ("max_position_embeddings", "n_positions", "max_sequence_length", "seq_length"):
                if isinstance(cfg.get(key), int):
                    return cfg[key]
    return None


def base_model_of(hf_model: dict) -> str | None:
    base = (hf_model.get("cardData") or {}).get("base_model")
    if isinstance(base, list):
        base = base[0] if base else None
    if not isinstance(base, str) or "/" not in base or base == hf_model["id"]:
        return None
    return base


def to_live_map(hf_model: dict, openrouter: dict[str, dict], context_window: int | None) -> dict:
    """A map record for one Hugging Face model, given the context window read from its config.json."""
    repo_id = hf_model["id"]
    downloads_30d = hf_model.get("downloads")
    served = openrouter.get(repo_id.lower(), {})
    return {
        "id": repo_id,
        "name": repo_id.split("/", 1)[1],
        "provider": hf_model.get("author") or repo_id.split("/", 1)[0],
        "parent_model_id": base_model_of(hf_model),
        "metrics": {
            # The model's own config wins; OpenRouter's served context is the fallback.
            "context_window": context_window or served.get("context_window"),
            "cost_per_1k_tokens": served.get("cost_per_1k_tokens"),
        },
        "usage_stats": {
            "download_count_24h": round(downloads_30d / 30) if downloads_30d is not None else None,
        },
    }
