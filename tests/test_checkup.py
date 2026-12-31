import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import checkup  # noqa: E402
from checkup import build_todo, settle_status  # noqa: E402
from sources import openrouter  # noqa: E402

T0 = "2026-12-30T00:00:00Z"
OPERATIONAL = ("operational", "1/1 providers OK", 100.0)
DEGRADED = ("degraded", "0/1 providers OK", 50.0)


def ago(**delta) -> str:
    return checkup.iso(datetime.now(timezone.utc) - timedelta(**delta))


def node(mid="org/m", **extra) -> dict:
    """A node as a previous pass published it."""
    provider, name = mid.split("/")
    return {
        "id": mid, "name": name, "provider": provider, "parent_model_id": None,
        "metrics": {"cost_per_1k_tokens": 0.1, "context_window": 1000, "elo_score": None, "availability_pct": 100.0},
        "usage": {"download_count_24h": 1},
        "security": {"scanned": True, "issues": []},
        "status": "operational", "status_detail": "1/1 providers OK", "status_since": T0,
        "first_seen": None, "updated_at": T0, "last_seen": ago(hours=1), **extra,
    }


def hf_record(mid="org/m", **extra) -> dict:
    """A model as Hugging Face's API returns it."""
    return {"id": mid, "author": mid.split("/")[0], "downloads": 30, **extra}


def served(*ids) -> dict:
    """OpenRouter's catalogue listing these models."""
    return {i.lower(): {"openrouter_id": i.lower(), "cost_per_1k_tokens": 0.1, "context_window": 1000} for i in ids}


def collected(**fields) -> checkup.Collected:
    empty = {"fetched": {}, "trending": set(), "context_windows": {}, "openrouter": {}, "statuses": {}, "providers": {}}
    return checkup.Collected(**{**empty, **fields})


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "error", {}, None)


class SettleStatusTest(unittest.TestCase):
    def test_first_observation_is_published(self):
        self.assertEqual(settle_status(None, "degraded", False), ("degraded", None))

    def test_change_waits_one_pass(self):
        self.assertEqual(
            settle_status({"status": "operational"}, "degraded", False),
            ("operational", {"status": "degraded"}),
        )

    def test_change_applies_on_second_pass(self):
        prev = {"status": "operational", "status_pending": {"status": "degraded"}}
        self.assertEqual(settle_status(prev, "degraded", False), ("degraded", None))

    def test_flip_back_cancels_pending(self):
        prev = {"status": "operational", "status_pending": {"status": "degraded"}}
        self.assertEqual(settle_status(prev, "operational", False), ("operational", None))

    def test_pending_change_to_another_status_restarts_the_wait(self):
        prev = {"status": "operational", "status_pending": {"status": "degraded"}}
        self.assertEqual(settle_status(prev, "down", False), ("operational", {"status": "down"}))

    def test_immediate_skips_the_wait(self):
        self.assertEqual(
            settle_status({"status": "operational"}, "security_incident", True),
            ("security_incident", None),
        )

    def test_leaving_an_incident_is_immediate_too(self):
        self.assertEqual(
            settle_status({"status": "security_incident"}, "operational", False),
            ("operational", None),
        )

    def test_leaving_an_override_is_immediate_too(self):
        self.assertEqual(
            settle_status({"status": "down", "status_overridden": True}, "operational", False),
            ("operational", None),
        )


class PassTest(unittest.TestCase):
    """Runs checkup.checkup() in a temporary folder, with the sources replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def write_state(self, nodes: list[dict], **models_extra):
        (self.out / "models.json").write_text(json.dumps({"nodes": nodes, "links": [], "providers": {}, **models_extra}))
        (self.out / "checkups.json").write_text(json.dumps([{"ts": ago(minutes=15), "full": True}]))

    def run_pass(self, sources: checkup.Collected, overrides: dict | None = None, arena: dict | None = None) -> dict:
        with mock.patch.object(checkup, "collect", return_value=sources), \
                mock.patch.object(checkup, "load_arena", return_value=arena), \
                mock.patch.object(checkup, "load_overrides", return_value=(overrides or {}, [])):
            return checkup.checkup(self.out, None)

    def read(self, name: str):
        return json.loads((self.out / f"{name}.json").read_text())

    def nodes(self) -> dict[str, dict]:
        return {n["id"]: n for n in self.read("models")["nodes"]}


class TwoPassRuleTest(PassTest):
    def test_a_new_status_shows_on_the_second_pass_with_its_own_detail(self):
        self.write_state([node()])
        sources = collected(openrouter=served("org/m"), statuses={"org/m": DEGRADED})
        first_record = self.run_pass(sources)
        first = self.nodes()["org/m"]
        self.assertEqual((first["status"], first["status_detail"], first["status_pending"]),
                         ("operational", "1/1 providers OK", {"status": "degraded"}))
        self.assertEqual(first_record["status_changes"], [])

        record = self.run_pass(sources)
        second = self.nodes()["org/m"]
        self.assertEqual((second["status"], second["status_detail"]), ("degraded", "0/1 providers OK"))
        self.assertNotIn("status_pending", second)
        self.assertEqual(record["status_changes"],
                         [{"id": "org/m", "name": "m", "from": "operational", "to": "degraded"}])


class SecurityIncidentTest(PassTest):
    def test_unsafe_file_is_an_incident_on_the_first_pass(self):
        self.write_state([node()])
        scan = {"scansDone": True, "filesWithIssues": [{"path": f"w{i}.pkl", "level": "unsafe"} for i in range(5)]}
        self.run_pass(collected(
            fetched={"org/m": hf_record(securityRepoStatus=scan)}, context_windows={"org/m": 1000},
            openrouter=served("org/m"), statuses={"org/m": OPERATIONAL},
        ))
        m = self.nodes()["org/m"]
        self.assertEqual(m["status"], "security_incident")
        self.assertEqual(m["status_detail"], "Flagged automatically by Hugging Face: "
                                             "w0.pkl (unsafe), w1.pkl (unsafe), w2.pkl (unsafe) and 2 more")
        self.assertEqual(self.read("todo")["items"][0]["kind"], "security_incident")

    def test_cleared_incident_does_not_stick_while_the_status_lookup_fails(self):
        self.write_state([node(status="security_incident", status_detail="Flagged automatically")])
        self.run_pass(collected(openrouter=served("org/m")))  # no status: the lookup failed
        m = self.nodes()["org/m"]
        self.assertEqual((m["status"], m["status_detail"]), ("unknown", None))

    def test_ongoing_incident_stays_while_the_status_lookup_fails(self):
        issues = [{"path": "w.pkl", "level": "unsafe"}]
        self.write_state([node(status="security_incident", security={"scanned": True, "issues": issues})])
        self.run_pass(collected(openrouter=served("org/m")))
        m = self.nodes()["org/m"]
        self.assertEqual((m["status"], m["status_since"]), ("security_incident", T0))


class OverrideTest(PassTest):
    def test_override_applies_at_once_and_its_removal_too(self):
        self.write_state([node()])
        sources = collected(openrouter=served("org/m"), statuses={"org/m": OPERATIONAL})
        self.run_pass(sources, overrides={"org/m": {"status": "down", "detail": "Reported by hand"}})
        m = self.nodes()["org/m"]
        self.assertEqual((m["status"], m["status_detail"], m["status_overridden"]), ("down", "Reported by hand", True))

        self.run_pass(sources)
        m = self.nodes()["org/m"]
        self.assertEqual((m["status"], m["status_detail"]), ("operational", "1/1 providers OK"))
        self.assertNotIn("status_overridden", m)
        self.assertNotIn("status_pending", m)

    def test_removed_override_is_not_carried_over_when_the_lookup_fails(self):
        self.write_state([node(status="down", status_detail="Reported by hand", status_overridden=True)])
        self.run_pass(collected(openrouter=served("org/m")))
        m = self.nodes()["org/m"]
        self.assertEqual((m["status"], m["status_detail"]), ("unknown", None))


class OpenRouterTest(PassTest):
    def test_catalogue_outage_keeps_prices_and_statuses(self):
        self.write_state([node(), node("org/n")])
        # openrouter={} means the catalogue couldn't be read; org/n was re-read on Hugging Face.
        record = self.run_pass(collected(fetched={"org/n": hf_record("org/n")}, context_windows={"org/n": 1000}))
        for m in self.nodes().values():
            self.assertEqual((m["metrics"]["cost_per_1k_tokens"], m["metrics"]["availability_pct"]), (0.1, 100.0))
            self.assertEqual((m["status"], m["updated_at"]), ("operational", T0))
        self.assertEqual(record["metric_changes"], 0)

    def test_model_off_the_catalogue_loses_its_price(self):
        self.write_state([node()])
        self.run_pass(collected(openrouter=served("other/x")))
        m = self.nodes()["org/m"]
        self.assertEqual((m["metrics"]["cost_per_1k_tokens"], m["metrics"]["availability_pct"]), (None, None))
        self.assertEqual(m["status_pending"], {"status": "unknown"})


class ForgetTest(PassTest):
    def test_models_neither_trending_nor_served_are_forgotten_but_ancestors_stay(self):
        month_ago = ago(days=31)
        self.write_state([
            node("org/old", last_seen=month_ago),  # re-read by the full refresh, nothing else
            node("org/base", last_seen=month_ago),
            node("org/kid", last_seen=month_ago, parent_model_id="org/base"),  # served
            node("org/trend", last_seen=month_ago),  # trending
            node("org/flagged", last_seen=month_ago),  # reported by hand
        ])
        started = checkup.iso(datetime.now(timezone.utc))
        self.run_pass(
            collected(
                fetched={"org/old": hf_record("org/old"), "org/trend": hf_record("org/trend")},
                trending={"org/trend"}, context_windows={"org/old": 1000, "org/trend": 1000},
                openrouter=served("org/kid"), statuses={"org/kid": OPERATIONAL},
            ),
            overrides={"org/flagged": {"status": "down", "detail": "Reported by hand"}},
        )
        nodes = self.nodes()
        self.assertEqual(set(nodes), {"org/base", "org/kid", "org/trend", "org/flagged"})
        self.assertGreaterEqual(nodes["org/trend"]["last_seen"], started)
        self.assertGreaterEqual(nodes["org/kid"]["last_seen"], started)
        self.assertEqual(self.read("models")["links"], [{"source": "org/base", "target": "org/kid"}])


class OutputsTest(PassTest):
    def test_files_and_fields_written(self):
        # A node and models.json as published before arena.json existed.
        old = node(
            release_date="2024-01-01",
            arena={"name": "m", "rating": 1200, "rank": 3, "votes": 10, "date": "2026-12-01"},
            metrics={**node()["metrics"], "tokens_per_sec": None, "latency_ms": None},
            usage={"download_count_24h": 1, "active_requests_est": None},
            security={"scanned": True, "issues": [], "checked_at": T0},
            status_pending={"status": "degraded", "seen": 1},
        )
        self.write_state([old], generated_at=T0, arena={"date": "2026-12-01", "ratings": {}, "fetched_at": T0})
        arena = {"date": "2026-12-20", "ratings": {"m": {"name": "M", "rating": 1250, "rank": 1, "votes": 99}},
                 "fetched_at": T0}
        record = self.run_pass(collected(openrouter=served("org/m"), statuses={"org/m": DEGRADED}), arena=arena)

        self.assertFalse((self.out / "events.json").exists())
        self.assertEqual(self.read("arena"), arena)
        self.assertEqual(set(self.read("todo")), {"items"})
        models = self.read("models")
        self.assertEqual(set(models), {"nodes", "links", "providers"})
        (m,) = models["nodes"]
        self.assertEqual(set(m), {"id", "name", "provider", "parent_model_id", "metrics", "usage", "security",
                                  "status", "status_detail", "status_since", "first_seen", "updated_at", "last_seen"})
        self.assertEqual(m["metrics"], {"cost_per_1k_tokens": 0.1, "context_window": 1000, "elo_score": 1250,
                                        "availability_pct": 50.0})
        self.assertEqual(m["usage"], {"download_count_24h": 1})
        self.assertEqual(m["security"], {"scanned": True, "issues": []})
        self.assertEqual(m["status"], "degraded")  # the pending change recorded by the previous pass
        self.assertEqual(set(record), {"ts", "duration_s", "full", "total", "checked_status", "added_count",
                                       "status_changes", "metric_changes", "errors", "error_count"})
        self.assertEqual(self.read("checkups")[0], record)

    def test_first_run(self):
        record = self.run_pass(collected(fetched={"org/m": hf_record()}, context_windows={"org/m": 4096}))
        (m,) = self.read("models")["nodes"]
        self.assertEqual((m["first_seen"], m["status"], m["metrics"]["context_window"]), (None, "unknown", 4096))
        self.assertEqual((record["added_count"], record["full"]), (0, True))
        self.assertIsNone(self.read("arena"))


class CollectTest(unittest.TestCase):
    def collect(self, previous_models, full, catalogue=None, trending=(), context=None, fetch_catalogue=None):
        self.hub = {
            "list_models": mock.Mock(return_value=list(trending)),
            "get_model": mock.Mock(side_effect=lambda r: hf_record(r, securityRepoStatus={"scansDone": True})),
            "get_avatar": mock.Mock(return_value=None),
            "get_context_window": mock.Mock(side_effect=context or (lambda r: None)),
        }
        errors = []
        with mock.patch.multiple(checkup.hf, **self.hub), \
                mock.patch.object(checkup, "fetch_openrouter", side_effect=fetch_catalogue or (lambda: catalogue or {})), \
                mock.patch.object(checkup, "fetch_status", return_value=OPERATIONAL):
            result = checkup.collect(previous_models, {}, full, errors)
        return result, errors

    def test_full_refresh_fetches_each_repo_once(self):
        result, errors = self.collect({"Org/Model": node("Org/Model")}, full=True, catalogue=served("Org/Model"))
        self.assertEqual([c.args[0] for c in self.hub["get_model"].call_args_list], ["Org/Model"])
        self.assertEqual((set(result.fetched), result.statuses), ({"Org/Model"}, {"org/model": OPERATIONAL}))
        self.assertEqual(errors, [])

    def test_rate_limit_on_config_json_stops_hugging_face_calls(self):
        def limited(repo_id):
            raise http_error(429)

        trending = [hf_record("org/a", securityRepoStatus={"scansDone": True})]
        result, errors = self.collect({}, full=False, trending=trending, context=limited)
        self.hub["get_avatar"].assert_not_called()
        self.assertEqual(len(errors), 1)
        self.assertIn("rate limit reached, 2 requests postponed", errors[0])
        self.assertEqual((result.trending, result.context_windows), ({"org/a"}, {"org/a": None}))

    def test_context_window_is_read_once(self):
        trending = [hf_record("org/new", securityRepoStatus={"scansDone": True})]
        result, _ = self.collect({"org/a": node("org/a")}, full=True, trending=trending, context=lambda r: 4096)
        self.assertEqual([c.args[0] for c in self.hub["get_context_window"].call_args_list], ["org/new"])
        self.assertEqual(result.context_windows, {"org/a": 1000, "org/new": 4096})

    def test_catalogue_without_hugging_face_ids_is_an_error(self):
        with mock.patch.object(openrouter, "get_json", return_value={"data": [{"id": "or/x", "pricing": {}}]}):
            result, errors = self.collect({}, full=False, fetch_catalogue=openrouter.fetch_openrouter)
        self.assertEqual(result.openrouter, {})
        self.assertEqual(errors, ["OpenRouter (catalogue): the catalogue tags no model with a Hugging Face repo id"])


class LoadPreviousTest(unittest.TestCase):
    def setUp(self):
        self.pauses = []

    def load(self, replies: dict[str, list]):
        """replies: {file name: answers in order, the last one repeated}; an exception is raised."""
        def get_json(url):
            answers = replies[url.rsplit("/", 1)[1].split(".json")[0]]
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(checkup, "get_json", side_effect=get_json):
            return checkup.load_previous(Path("unused"), "https://example.test/data", pause=self.pauses.append)

    def test_no_file_at_all_is_a_first_run(self):
        previous = self.load({"models": [http_error(404)], "checkups": [http_error(404)], "arena": [http_error(404)]})
        self.assertEqual(previous, {"models": None, "checkups": None, "arena": None})

    def test_missing_cache_does_not_cancel_the_pass(self):
        previous = self.load({"models": [{"nodes": []}], "checkups": [[]], "arena": [http_error(404)]})
        self.assertEqual(previous, {"models": {"nodes": []}, "checkups": [], "arena": None})

    def test_unreadable_cache_is_fetched_again(self):
        previous = self.load({"models": [{"nodes": []}], "checkups": [[]], "arena": [http_error(503)]})
        self.assertIsNone(previous["arena"])
        self.assertEqual(self.pauses, [5, 15])

    def test_some_state_files_missing_cancel_the_pass(self):
        with self.assertRaises(SystemExit):
            self.load({"models": [{"nodes": []}], "checkups": [http_error(404)], "arena": [http_error(404)]})

    def test_server_errors_are_retried(self):
        previous = self.load({"models": [http_error(503), http_error(502), {"nodes": []}],
                              "checkups": [[]], "arena": [None]})
        self.assertEqual(previous["models"], {"nodes": []})
        self.assertEqual(self.pauses, [5, 15])

    def test_network_errors_are_retried(self):
        previous = self.load({"models": [urllib.error.URLError("reset"), {"nodes": []}],
                              "checkups": [[]], "arena": [None]})
        self.assertEqual(previous["models"], {"nodes": []})
        self.assertEqual(self.pauses, [5])

    def test_persistent_server_error_cancels_the_pass(self):
        with self.assertRaises(SystemExit):
            self.load({"models": [http_error(503)], "checkups": [[]], "arena": [None]})
        self.assertEqual(self.pauses, [5, 15])

    def test_client_error_is_not_retried(self):
        with self.assertRaises(SystemExit):
            self.load({"models": [http_error(403)], "checkups": [[]], "arena": [None]})
        self.assertEqual(self.pauses, [])

    def test_local_state_with_a_missing_file_cancels_the_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "models.json").write_text('{"nodes": []}')
            with self.assertRaises(SystemExit):
                checkup.load_previous(Path(tmp), None)


class LoadOverridesTest(unittest.TestCase):
    def load(self, text: str):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status_overrides.json"
            path.write_text(text)
            with mock.patch.object(checkup, "OVERRIDES_FILE", path):
                return checkup.load_overrides()

    def test_malformed_entries_are_reported_and_skipped(self):
        valid, errors = self.load(json.dumps({"models": {
            "a/b": "down",
            "c/d": {"status": ["down"]},
            "e/f": {"status": "down", "detail": 3},
            "G/H": {"status": "security_incident", "detail": "Found a backdoor"},
        }}))
        self.assertEqual(valid, {"g/h": {"status": "security_incident", "detail": "Found a backdoor"}})
        self.assertEqual(errors, [
            "status_overrides.json: the entry for a/b is not an object",
            "status_overrides.json: invalid status for c/d (['down'])",
            "status_overrides.json: the detail for e/f is not text",
        ])

    def test_models_must_be_an_object(self):
        for text in ('{"models": []}', "[]", '{"models": null}'):
            valid, errors = self.load(text)
            self.assertEqual((valid, len(errors)), ({}, 1), text)

    def test_invalid_json_is_reported(self):
        valid, errors = self.load("{")
        self.assertEqual(valid, {})
        self.assertTrue(errors[0].startswith("status_overrides.json is not valid JSON"))


class LoadArenaTest(unittest.TestCase):
    PREVIOUS = {"date": "2026-12-01", "ratings": {"m": {"name": "M", "rating": 1200}}, "fetched_at": T0}

    def test_failed_fetch_keeps_the_previous_leaderboard(self):
        errors = []
        with mock.patch.object(checkup, "fetch_ratings", side_effect=ValueError('the leaderboard has no "overall" rating')):
            arena = checkup.load_arena(self.PREVIOUS, True, datetime.now(timezone.utc), errors)
        self.assertIs(arena, self.PREVIOUS)
        self.assertEqual(errors, ['LMArena: the leaderboard has no "overall" rating'])

    def test_recent_leaderboard_is_reused_between_full_passes(self):
        recent = {**self.PREVIOUS, "fetched_at": ago(hours=1)}
        with mock.patch.object(checkup, "fetch_ratings") as fetch:
            self.assertIs(checkup.load_arena(recent, False, datetime.now(timezone.utc), []), recent)
        fetch.assert_not_called()


class BuildTodoTest(unittest.TestCase):
    def test_incidents_then_outages_then_degraded_then_new_models(self):
        now = checkup.parse("2026-12-31T00:00:00Z")
        base = {"name": "n", "provider": "p", "status_detail": None, "first_seen": None}
        models = [
            {**base, "id": "a", "status": "degraded", "status_since": "2026-12-30T00:00:00Z"},
            {**base, "id": "b", "status": "security_incident", "status_since": "2026-12-01T00:00:00Z"},
            {**base, "id": "c", "status": "down", "status_since": "2026-12-29T00:00:00Z"},
            {**base, "id": "d", "status": "operational", "status_since": "2026-12-01T00:00:00Z",
             "first_seen": "2026-12-30T12:00:00Z"},
            {**base, "id": "e", "status": "down", "status_since": "2026-12-30T00:00:00Z"},
        ]
        self.assertEqual(
            [(i["kind"], i["model_id"]) for i in build_todo(models, now)],
            [("security_incident", "b"), ("down", "e"), ("down", "c"), ("degraded", "a"), ("new_model", "d")],
        )


if __name__ == "__main__":
    unittest.main()
