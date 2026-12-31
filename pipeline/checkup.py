"""One check-up pass of the Live Model Map, run by GitHub Actions every 15 minutes.

cron-job.org starts each pass through workflow_dispatch; the workflow's own
schedule is only a fallback.

    python pipeline/checkup.py --out frontend/public/data
    python pipeline/checkup.py --out frontend/public/data --previous-url https://<user>.github.io/<repo>/data

1. Loads the previous state: from the published site (--previous-url), or from --out.
2. Collects Hugging Face (trending + lineage), OpenRouter (price, live status and
   availability) and LMArena (Elo, matched by model name).
   Every pass checks the status of every model served on OpenRouter; every
   ~6 hours it also refreshes every known model's Hugging Face data.
3. Flags a security incident when Hugging Face's scanners report an unsafe or
   suspicious file in the model repo, then applies pipeline/status_overrides.json
   (incidents reported by hand, which take precedence).
4. Writes models.json, checkups.json (history) and todo.json for the site, and
   arena.json (the LMArena leaderboard, kept for the next passes).
"""

import argparse
import json
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from sources import huggingface as hf
from sources.lmarena import fetch_ratings, normalize_name
from sources.openrouter import fetch_openrouter, fetch_status
from web import NETWORK_ERRORS, get_json

ROOT = Path(__file__).resolve().parent.parent

OVERRIDES_FILE = Path(__file__).with_name("status_overrides.json")
STATUSES = {"operational", "degraded", "down", "security_incident", "unknown"}
METRIC_KEYS = ("cost_per_1k_tokens", "context_window", "elo_score", "availability_pct")
# What a node keeps from one pass to the next, besides its metrics, usage and security scan.
CARRIED_FIELDS = (
    "id", "name", "provider", "parent_model_id", "status", "status_detail", "status_since",
    "status_pending", "status_overridden", "first_seen", "updated_at", "last_seen",
)
# Files each pass reads back from the previous one. None of them means a first
# run; only some of them cancels the pass rather than wipe the history.
STATE_FILES = ("models", "checkups")
# Read back when present, fetched again from the source otherwise.
CACHE_FILES = ("arena",)
# Pauses (s) before each retry of a previous-state file that failed with a server or network error.
PREVIOUS_STATE_RETRY_PAUSES = (5, 15)

TRENDING_LIMIT = 30
LINEAGE_DEPTH = 2
# Re-reading every known model on Hugging Face (downloads) is the expensive part,
# so it only happens every few hours; statuses are still checked every pass.
# Passes don't start exactly 15 minutes apart: the 5-minute margin lets the pass
# nearest the 6-hour mark do the refresh even when it starts a little early.
FULL_REFRESH_EVERY = timedelta(hours=6) - timedelta(minutes=5)
# Drop models that have been neither trending on Hugging Face nor served on
# OpenRouter for this long, unless a model still on the map descends from them.
FORGET_AFTER = timedelta(days=30)
NEW_MODEL_TODO_FOR = timedelta(days=3)
LOGO_REFRESH_EVERY = timedelta(days=7)
MAX_CHECKUPS = 500
# Lists kept in each check-up record, so checkups.json stays small (error_count keeps the total).
MAX_LISTED_STATUS_CHANGES = 50
MAX_LISTED_ERRORS = 20
MAX_FLAGGED_FILES_SHOWN = 3  # in the detail of an automatic security incident
WORKERS = 8  # OpenRouter status lookups
HF_WORKERS = 4  # gentler on Hugging Face's rate limit


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# --- previous state ---------------------------------------------------------

def _read_published(url: str, name: str, pause):
    """The published {name}.json, or None if the site has no such file (404).

    Server (5xx) and network errors are retried after each pause in
    PREVIOUS_STATE_RETRY_PAUSES; the last error is raised if they persist.
    """
    for wait in (*PREVIOUS_STATE_RETRY_PAUSES, None):
        try:
            return get_json(f"{url.rstrip('/')}/{name}.json?t={int(time.time())}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code < 500 or wait is None:
                raise
        except NETWORK_ERRORS:
            if wait is None:
                raise
        pause(wait)


def load_previous(out: Path, url: str | None, pause=time.sleep) -> dict:
    """The previous pass's files by name (None for a missing one), from the published site or from out.

    Exits (pass cancelled) if a state file can't be read or only some of them
    exist: starting over from an empty state would wipe the history.
    """
    previous = {}
    for name in STATE_FILES + CACHE_FILES:
        if url:
            try:
                previous[name] = _read_published(url, name, pause)
            except NETWORK_ERRORS as e:
                if name not in CACHE_FILES:
                    raise SystemExit(f"Could not read the previous state ({name}.json: {e}): pass cancelled.")
                previous[name] = None
        else:
            local = out / f"{name}.json"
            previous[name] = json.loads(local.read_text()) if local.exists() else None
    missing = [f"{name}.json" for name in STATE_FILES if previous[name] is None]
    if 0 < len(missing) < len(STATE_FILES):
        raise SystemExit(f"The previous state is incomplete ({', '.join(missing)} not found): pass cancelled.")
    return previous


def load_overrides() -> tuple[dict[str, dict], list[str]]:
    """Statuses reported by hand, by lowercase model id, and an error for each entry that can't be used."""
    if not OVERRIDES_FILE.exists():
        return {}, []
    try:
        data = json.loads(OVERRIDES_FILE.read_text())
    except ValueError as e:  # invalid JSON, or not even UTF-8
        return {}, [f"status_overrides.json is not valid JSON: {e}"]
    models = data.get("models", {}) if isinstance(data, dict) else None
    if not isinstance(models, dict):
        return {}, ['status_overrides.json: "models" must map model ids to entries']
    valid, errors = {}, []
    for model_id, entry in models.items():
        if not isinstance(entry, dict):
            errors.append(f"status_overrides.json: the entry for {model_id} is not an object")
        elif not isinstance(entry.get("status"), str) or entry["status"] not in STATUSES:
            errors.append(f"status_overrides.json: invalid status for {model_id} ({entry.get('status')})")
        elif not isinstance(entry.get("detail"), (str, type(None))):
            errors.append(f"status_overrides.json: the detail for {model_id} is not text")
        else:
            valid[model_id.lower()] = entry
    return valid, errors


# --- collection -------------------------------------------------------------

class Collected(NamedTuple):
    """What the sources returned this pass."""
    fetched: dict[str, dict]  # Hugging Face model records, by repo id
    trending: set[str]  # repo ids on Hugging Face's trending list
    context_windows: dict[str, int | None]  # from config.json (or a previous pass), by repo id
    openrouter: dict[str, dict]  # catalogue entries, by lowercase repo id ({} if it couldn't be read)
    statuses: dict[str, tuple]  # live status (see fetch_status), by lowercase repo id
    providers: dict[str, dict]  # logos: {owner: {"avatar", "checked_at"}}


def normalize(record: dict) -> dict:
    """Hugging Face record (see huggingface.to_live_map) -> the node fields it fills."""
    return {
        "id": record["id"],
        "name": record["name"],
        "provider": record["provider"],
        "parent_model_id": record.get("parent_model_id"),
        "metrics": {k: record["metrics"].get(k) for k in METRIC_KEYS},
        "usage": {"download_count_24h": record["usage_stats"].get("download_count_24h")},
    }


def collect(previous_models: dict, previous_providers: dict, full: bool, errors: list[str]) -> Collected:
    try:
        openrouter = fetch_openrouter()
    except Exception as e:  # noqa: BLE001 - one source down must not stop the pass
        openrouter = {}
        errors.append(f"OpenRouter (catalogue): {e}")

    fetched: dict[str, dict] = {}
    # Once Hugging Face answers 429 (rate limit), stop asking for this pass: what's
    # left is retried next pass and the map keeps the data it already has.
    hf_limit = {"hit": False, "postponed": 0}

    def hf_call(label: str, fn, *args):
        if hf_limit["hit"]:
            hf_limit["postponed"] += 1
            return None
        try:
            return fn(*args)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                hf_limit["hit"] = True
                hf_limit["postponed"] += 1
            else:
                errors.append(f"Hugging Face {label}: {e}")
        except Exception as e:  # noqa: BLE001 - one source down must not stop the pass
            errors.append(f"Hugging Face {label}: {e}")
        return None

    trending = hf_call("(trending)", hf.list_models, "text-generation", "trendingScore", TRENDING_LIMIT) or []
    for model in trending:
        fetched[model["id"]] = model

    def fetch_all(repo_ids):
        with ThreadPoolExecutor(max_workers=HF_WORKERS) as pool:
            found = [m for m in pool.map(lambda r: hf_call(r, hf.get_model, r), sorted(repo_ids)) if m]
        for model in found:
            fetched[model["id"]] = model
        return found

    def have() -> set[str]:
        return {k.lower() for k in fetched}

    # Lowercase id -> the id as spelled on the map, so that a repo the catalogue
    # names in lowercase isn't fetched a second time under its own spelling.
    known = {k.lower(): k for k in previous_models}
    # Open models served on OpenRouter: new ones every pass, all of them on a full refresh.
    wanted = {known.get(r, r) for r in openrouter if full or r not in known}
    if full:
        wanted |= set(previous_models)
    frontier = fetch_all({r for r in wanted if r.lower() not in have()}) + list(fetched.values())

    # Trending models come from the list endpoint, which has no security scan:
    # read them individually when they're new, and on every full refresh.
    need_scan = {
        mid for mid, m in fetched.items()
        if "securityRepoStatus" not in m and (full or mid.lower() not in known)
    }
    fetch_all(need_scan)

    # Walk up the lineage so parents exist and links can be drawn.
    for _ in range(LINEAGE_DEPTH):
        parents = {hf.base_model_of(m) for m in frontier} - {None}
        parents = {p for p in parents if p.lower() not in have() and (full or p.lower() not in known)}
        if not parents:
            break
        frontier = fetch_all(parents)

    # Context windows never change: config.json is only read for models without one yet.
    context_windows = {
        mid: m["metrics"]["context_window"] for mid, m in previous_models.items() if m["metrics"].get("context_window")
    }
    to_read = sorted(set(fetched) - set(context_windows))
    with ThreadPoolExecutor(max_workers=HF_WORKERS) as pool:
        found = pool.map(lambda r: hf_call(f"config {r}", hf.get_context_window, r), to_read)
        context_windows.update(zip(to_read, found))

    # Provider logos: looked up once, then refreshed weekly.
    providers = dict(previous_providers)
    owners = {m["provider"] for m in previous_models.values()} | {
        m.get("author") or m["id"].split("/", 1)[0] for m in fetched.values()
    }
    stale = datetime.now(timezone.utc) - LOGO_REFRESH_EVERY
    to_lookup = sorted(o for o in owners if o not in providers or parse(providers[o]["checked_at"]) < stale)
    with ThreadPoolExecutor(max_workers=HF_WORKERS) as pool:
        # Wrapped so "no logo" (None) can be told apart from "lookup failed" (hf_call's None).
        found = pool.map(lambda o: hf_call(f"logo {o}", lambda: {"avatar": hf.get_avatar(o)}), to_lookup)
        for owner, result in zip(to_lookup, found):
            if result is not None:
                providers[owner] = {**result, "checked_at": iso(datetime.now(timezone.utc))}

    if hf_limit["hit"]:
        errors.append(
            f"Hugging Face: rate limit reached, {hf_limit['postponed']} requests "
            "postponed to the next pass (add an HF_TOKEN for a larger quota)"
        )

    # Live status for every model OpenRouter serves (new and already known).
    served = {k.lower() for k in set(previous_models) | set(fetched)} & set(openrouter)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        keys = sorted(served)
        results = pool.map(lambda k: fetch_status(openrouter[k]["openrouter_id"]), keys)
        statuses = {k: s for k, s in zip(keys, results) if s}

    return Collected(fetched, {m["id"] for m in trending}, context_windows, openrouter, statuses, providers)


def load_arena(previous: dict | None, full: bool, now: datetime, errors: list[str]) -> dict | None:
    """The LMArena leaderboard: refreshed with each full pass, otherwise reused from the last one.

    If it can't be fetched, the previous one is kept (None if there is none) and the error logged.
    """
    fresh_enough = previous and now - parse(previous["fetched_at"]) < FULL_REFRESH_EVERY
    if fresh_enough and not full:
        return previous
    try:
        return {**fetch_ratings(), "fetched_at": iso(now)}
    except Exception as e:  # noqa: BLE001 - one source down must not stop the pass
        errors.append(f"LMArena: {e}")
        return previous


# --- merge, diff, outputs ---------------------------------------------------

def carry_over(node: dict) -> dict:
    """A copy of a previous pass's node for this pass to update, with only the fields a node has."""
    copy = {k: node[k] for k in CARRIED_FIELDS if k in node}
    copy["metrics"] = {k: node["metrics"].get(k) for k in METRIC_KEYS}
    copy["usage"] = {"download_count_24h": node["usage"].get("download_count_24h")}
    if node.get("security"):
        copy["security"] = {"scanned": node["security"]["scanned"], "issues": node["security"]["issues"]}
    return copy


def significant(model: dict) -> tuple:
    """Fields whose change bumps updated_at (downloads move every pass and are ignored)."""
    m = model["metrics"]
    return (model["name"], model["provider"], model.get("parent_model_id"),
            m.get("cost_per_1k_tokens"), m.get("context_window"), m.get("elo_score"))


def settle_status(previous: dict | None, observed: str, immediate: bool) -> tuple[str, dict | None]:
    """Status to publish, and the pending change to remember for the next pass.

    A new status only shows once it has been seen on two passes in a row, so a
    single bad reading doesn't flip a model back and forth. Overrides and
    security incidents (entering or leaving one) apply at once.
    """
    if (previous is None or immediate or previous.get("status_overridden")
            or previous.get("status") == "security_incident"):
        return observed, None
    current = previous.get("status")
    if observed == current:
        return current, None
    pending = previous.get("status_pending") or {}
    if pending.get("status") == observed:
        return observed, None
    return current, {"status": observed}


def build_todo(models: list[dict], now: datetime) -> list[dict]:
    titles = {
        "security_incident": "Security incident",
        "down": "Down",
        "degraded": "Degraded",
        "new_model": "New model",
    }
    items = []
    for m in models:
        status = m["status"]
        if status in ("security_incident", "down", "degraded"):
            items.append({
                "id": f"{status}:{m['id']}:{m['status_since']}",
                "kind": status, "title": titles[status], "model_id": m["id"], "model_name": m["name"],
                "detail": m.get("status_detail"), "since": m["status_since"],
            })
        if m.get("first_seen") and now - parse(m["first_seen"]) < NEW_MODEL_TODO_FOR:
            items.append({
                "id": f"new_model:{m['id']}",
                "kind": "new_model", "title": titles["new_model"], "model_id": m["id"], "model_name": m["name"],
                "detail": m["provider"], "since": m["first_seen"],
            })
    order = {"security_incident": 0, "down": 1, "degraded": 2, "new_model": 3}
    items.sort(key=lambda i: i["since"], reverse=True)
    items.sort(key=lambda i: order[i["kind"]])
    return items


def checkup(out: Path, previous_url: str | None) -> dict:
    started = datetime.now(timezone.utc)
    now = iso(started)
    errors: list[str] = []

    previous = load_previous(out, previous_url)
    previous_models = {m["id"]: m for m in (previous["models"] or {}).get("nodes", [])}
    checkups = previous["checkups"] or []
    initial = not previous_models
    last_full = next((c["ts"] for c in checkups if c.get("full")), None)
    full = initial or last_full is None or started - parse(last_full) >= FULL_REFRESH_EVERY

    previous_providers = (previous["models"] or {}).get("providers", {})
    collected = collect(previous_models, previous_providers, full, errors)
    openrouter, statuses = collected.openrouter, collected.statuses
    overrides, override_errors = load_overrides()
    errors += override_errors

    merged = {mid: carry_over(m) for mid, m in previous_models.items()}
    for mid, raw in collected.fetched.items():
        record = hf.to_live_map(raw, openrouter, collected.context_windows.get(mid))
        merged[mid] = {**merged.get(mid, {}), **normalize(record)}
        # Still of interest: trending now, or new on the map (served models are refreshed below).
        if mid in collected.trending or "last_seen" not in merged[mid]:
            merged[mid]["last_seen"] = now
        security = hf.security_of(raw)
        if security is not None:  # otherwise keep the last scan we read
            merged[mid]["security"] = security

    arena = load_arena(previous["arena"], full, started, errors)

    for mid, m in merged.items():
        previous_model = previous_models.get(mid)
        previous_metrics = (previous_model or {}).get("metrics", {})
        # A status set by an override or a security incident isn't a live reading,
        # so it isn't carried over: the checks below set it again while it holds.
        if m.pop("status_overridden", False) or m.get("status") == "security_incident":
            m["status"], m["status_detail"] = "unknown", None
        served = openrouter.get(mid.lower())
        if served:
            m["last_seen"] = now
            m["metrics"]["cost_per_1k_tokens"] = served["cost_per_1k_tokens"]
            m["metrics"]["context_window"] = m["metrics"].get("context_window") or served["context_window"]
            status = statuses.get(mid.lower())
            if status:
                m["status"], m["status_detail"], m["metrics"]["availability_pct"] = status
            else:  # lookup failed: keep the previous status and availability
                m["metrics"]["availability_pct"] = previous_metrics.get("availability_pct")
        elif openrouter:  # catalogue loaded and the model isn't on it: no price, no live status
            m["status"], m["status_detail"] = "unknown", None
            m["metrics"]["cost_per_1k_tokens"] = None
            m["metrics"]["availability_pct"] = None
        else:  # OpenRouter unreachable this pass: keep what we had
            m["metrics"]["cost_per_1k_tokens"] = previous_metrics.get("cost_per_1k_tokens")
            m["metrics"]["availability_pct"] = previous_metrics.get("availability_pct")

        # LMArena rating, matched on the model name (see pipeline/sources/lmarena.py).
        if arena is not None:
            entry = arena["ratings"].get(normalize_name(m["name"]))
            m["metrics"]["elo_score"] = entry["rating"] if entry else None
        else:
            m["metrics"]["elo_score"] = previous_metrics.get("elo_score")
        # Automatic detection: Hugging Face flagged a dangerous file in the repo.
        # Clears by itself once a later scan no longer reports it.
        issues = (m.get("security") or {}).get("issues") or []
        if issues:
            shown = issues[:MAX_FLAGGED_FILES_SHOWN]
            files = ", ".join(f"{i['path']} ({i['level']})" for i in shown)
            more = f" and {len(issues) - len(shown)} more" if len(issues) > len(shown) else ""
            m["status"] = "security_incident"
            m["status_detail"] = f"Flagged automatically by Hugging Face: {files}{more}"
        override = overrides.get(mid.lower())
        if override:
            m["status"], m["status_detail"] = override["status"], override.get("detail")
            m["status_overridden"] = True
        m["status"] = m.get("status") or "unknown"
        m.setdefault("status_detail", None)
        observed = m["status"]
        m["status"], pending = settle_status(
            previous_model, observed, immediate=bool(override) or observed == "security_incident"
        )
        if pending:
            m["status_pending"] = pending
            m["status_detail"] = previous_model.get("status_detail")  # keep the detail that matches the status shown
        else:
            m.pop("status_pending", None)

    for model_id in overrides.keys() - {k.lower() for k in merged}:
        errors.append(f"status_overrides.json: unknown model {model_id}")

    # Forget models no longer of interest (see FORGET_AFTER), unless flagged by hand.
    cutoff = started - FORGET_AFTER
    kept = {mid for mid, m in merged.items() if mid.lower() in overrides or parse(m.get("last_seen", now)) >= cutoff}
    # Their ancestors stay too, so the lineage links are still drawn.
    frontier = set(kept)
    while frontier:
        frontier = {merged[mid].get("parent_model_id") for mid in frontier} & (merged.keys() - kept)
        kept |= frontier
    merged = {mid: m for mid, m in merged.items() if mid in kept}

    added_count, status_changes, metric_changes = 0, [], 0
    for mid, m in merged.items():
        old = previous_models.get(mid)
        if old is None:
            # On the very first pass everything is "new": don't flood the to-do list.
            m["first_seen"] = None if initial else now
            m["status_since"] = now
            m["updated_at"] = now
            if not initial:
                added_count += 1
            continue
        m["first_seen"] = old.get("first_seen")
        # A status becoming known as "operational" isn't news; anything else is.
        status_changed = m["status"] != old.get("status") and not (
            old.get("status") == "unknown" and m["status"] == "operational"
        )
        before, after = significant(old), significant(m)
        if old["metrics"].get("elo_score") is None:
            # A rating showing up for the first time isn't a change worth flagging.
            before, after = before[:-1], after[:-1]
        changed = before != after
        m["status_since"] = now if m["status"] != old.get("status") else old.get("status_since", now)
        m["updated_at"] = now if (status_changed or changed) else old.get("updated_at", now)
        if status_changed:
            status_changes.append({"id": mid, "name": m["name"], "from": old.get("status"), "to": m["status"]})
        elif changed:
            metric_changes += 1

    nodes = sorted(merged.values(), key=lambda m: m["id"].lower())
    links = [
        {"source": m["parent_model_id"], "target": m["id"]}
        for m in nodes if m.get("parent_model_id") in merged
    ]
    record = {
        "ts": now,
        "duration_s": round((datetime.now(timezone.utc) - started).total_seconds(), 1),
        "full": full,
        "total": len(nodes),
        "checked_status": len(statuses),
        "added_count": added_count,
        "status_changes": status_changes[:MAX_LISTED_STATUS_CHANGES],
        "metric_changes": metric_changes,
        "errors": errors[:MAX_LISTED_ERRORS],
        "error_count": len(errors),
    }

    out.mkdir(parents=True, exist_ok=True)
    outputs = {
        "models": {
            "nodes": nodes,
            "links": links,
            # Only providers still on the map; {name: {avatar, checked_at}}.
            "providers": {
                p: collected.providers[p] for p in sorted({m["provider"] for m in nodes}) if p in collected.providers
            },
        },
        "checkups": ([record] + checkups)[:MAX_CHECKUPS],
        "todo": {"items": build_todo(nodes, started)},
        # LMArena leaderboard, refreshed every few hours; only the next passes read it.
        "arena": arena,
    }
    for name, data in outputs.items():
        (out / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=ROOT / "frontend" / "public" / "data")
    parser.add_argument("--previous-url", help="published data folder to continue from (in CI)")
    args = parser.parse_args()

    r = checkup(args.out, args.previous_url)
    print(f"Check-up {r['ts']} ({'full' if r['full'] else 'quick'}, {r['duration_s']} s): "
          f"{r['total']} models, {r['checked_status']} statuses checked, "
          f"{r['added_count']} new, {len(r['status_changes'])} status changes, "
          f"{r['error_count']} errors")
    for err in r["errors"]:
        print("  !", err)
