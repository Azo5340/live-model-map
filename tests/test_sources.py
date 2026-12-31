import re
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from sources import huggingface, lmarena, openrouter  # noqa: E402


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "error", {}, None)


class FetchStatusTest(unittest.TestCase):
    def status(self, endpoints):
        with mock.patch.object(openrouter, "get_json", return_value={"data": {"endpoints": endpoints}}):
            return openrouter.fetch_status("or/a")

    def test_thresholds(self):
        self.assertEqual(self.status([{"uptime_last_30m": 95}])[0], "operational")
        self.assertEqual(self.status([{"uptime_last_30m": 94.9}, {"uptime_last_30m": 10}])[0], "degraded")
        self.assertEqual(self.status([{"uptime_last_30m": 0}])[0], "down")
        self.assertEqual(self.status([]), ("down", "No provider serves this model on OpenRouter", 0.0))

    def test_30_minute_uptime_is_preferred(self):
        self.assertEqual(self.status([{"uptime_last_30m": 50, "uptime_last_5m": 100}]),
                         ("degraded", "0/1 providers OK, best 30-min availability: 50%", 50.0))

    def test_detail_names_the_window_used_and_counts_providers_with_data(self):
        endpoints = [{"uptime_last_30m": None, "uptime_last_5m": 99.5}, {"uptime_last_30m": None}]
        self.assertEqual(self.status(endpoints),
                         ("operational", "1/1 providers OK, best 5-min availability: 99.5%", 99.5))

    def test_no_uptime_or_failed_lookup_gives_none(self):
        self.assertIsNone(self.status([{"uptime_last_30m": None}]))
        with mock.patch.object(openrouter, "get_json", side_effect=urllib.error.URLError("reset")):
            self.assertIsNone(openrouter.fetch_status("or/a"))

    def test_malformed_reply_gives_none(self):
        self.assertIsNone(self.status([{"uptime_last_30m": "n/a"}]))
        self.assertIsNone(self.status(["not an endpoint"]))
        self.assertIsNone(self.status({"endpoint": {}}))
        self.assertEqual(self.status([{"uptime_last_30m": "99.5"}])[0], "operational")


class CatalogueTest(unittest.TestCase):
    def test_paid_listing_wins_and_ids_are_lowercase(self):
        data = {"data": [
            {"id": "org/a:free", "hugging_face_id": "Org/A", "pricing": {"prompt": "0", "completion": "0"},
             "context_length": 8192},
            {"id": "org/a", "hugging_face_id": "Org/A", "pricing": {"prompt": "0.000001", "completion": "0.000002"},
             "context_length": 8192},
            {"id": "router/x", "pricing": {"prompt": "-1", "completion": "-1"}},
        ]}
        with mock.patch.object(openrouter, "get_json", return_value=data):
            self.assertEqual(openrouter.fetch_openrouter(),
                             {"org/a": {"cost_per_1k_tokens": 0.00125, "context_window": 8192, "openrouter_id": "org/a"}})

    def test_catalogue_without_hugging_face_ids_raises(self):
        with mock.patch.object(openrouter, "get_json", return_value={"data": [{"id": "or/x"}]}):
            with self.assertRaises(ValueError):
                openrouter.fetch_openrouter()


def leaderboard_rows(categories, start=0):
    return [
        {"row": {"model_name": f"Model {start + i}", "rating": 1200.4 + i, "rank": i + 1, "vote_count": 100,
                 "category": category, "leaderboard_publish_date": "2026-12-20"}}
        for i, category in enumerate(categories)
    ]


class FetchRatingsTest(unittest.TestCase):
    def fetch(self, pages, total):
        self.urls = []

        def get_json(url, timeout):
            self.urls.append(url)
            offset = int(re.search(r"offset=(\d+)", url)[1])
            return {"rows": pages[offset // lmarena.PAGE_SIZE], "num_rows_total": total}

        with mock.patch.object(lmarena, "get_json", side_effect=get_json):
            return lmarena.fetch_ratings()

    def test_stops_once_overall_is_behind(self):
        size = lmarena.PAGE_SIZE
        pages = [
            leaderboard_rows(["overall"] * size),
            leaderboard_rows(["overall"] * 30 + ["coding"] * (size - 30), start=size),
            leaderboard_rows(["coding"] * size, start=2 * size),
        ]
        result = self.fetch(pages, total=10 * size)
        self.assertEqual(len(self.urls), 2)
        self.assertIn(f"offset={size}&length={size}", self.urls[1])
        self.assertEqual((len(result["ratings"]), result["date"]), (size + 30, "2026-12-20"))
        self.assertEqual(result["ratings"]["model0"], {"name": "Model 0", "rating": 1200, "rank": 1, "votes": 100})

    def test_no_overall_rating_raises_after_the_first_page(self):
        pages = [leaderboard_rows(["coding"] * lmarena.PAGE_SIZE)] * 3
        with self.assertRaises(ValueError):
            self.fetch(pages, total=10 * lmarena.PAGE_SIZE)
        self.assertEqual(len(self.urls), 1)

    def test_same_name_keeps_the_better_supported_rating(self):
        rows = leaderboard_rows(["overall", "overall"])
        rows[0]["row"].update(model_name="Llama 3.1 8B", rating=1100, vote_count=10)
        rows[1]["row"].update(model_name="llama-3.1-8b", rating=1150, vote_count=50)
        self.assertEqual(self.fetch([rows], total=2)["ratings"]["llama3.18b"]["rating"], 1150)


class HuggingFaceTest(unittest.TestCase):
    def test_caution_files_are_not_incidents(self):
        scan = {"securityRepoStatus": {"scansDone": True, "filesWithIssues": [
            {"path": "run.py", "level": "caution"}, {"path": "w.pkl", "level": "unsafe"}]}}
        self.assertEqual(huggingface.security_of(scan),
                         {"scanned": True, "issues": [{"path": "w.pkl", "level": "unsafe"}]})

    def test_context_window_from_a_nested_config(self):
        config = {"architectures": ["X"], "text_config": {"max_position_embeddings": 32768}}
        with mock.patch.object(huggingface, "get_json", return_value=config):
            self.assertEqual(huggingface.get_context_window("org/m"), 32768)

    def test_context_window_without_a_readable_config_is_none(self):
        with mock.patch.object(huggingface, "get_json", side_effect=http_error(404)):
            self.assertIsNone(huggingface.get_context_window("org/m"))
        with mock.patch.object(huggingface, "get_json", return_value=["not", "an", "object"]):
            self.assertIsNone(huggingface.get_context_window("org/m"))

    def test_context_window_rate_limit_is_raised(self):
        with mock.patch.object(huggingface, "get_json", side_effect=http_error(429)):
            with self.assertRaises(urllib.error.HTTPError):
                huggingface.get_context_window("org/m")

    def test_to_live_map(self):
        served = {"org/m": {"cost_per_1k_tokens": 0.1, "context_window": 8192, "openrouter_id": "org/m"}}
        raw = {"id": "Org/M", "author": "Org", "downloads": 300, "cardData": {"base_model": ["org/base"]}}
        self.assertEqual(huggingface.to_live_map(raw, served, 32768), {
            "id": "Org/M", "name": "M", "provider": "Org", "parent_model_id": "org/base",
            "metrics": {"context_window": 32768, "cost_per_1k_tokens": 0.1},
            "usage_stats": {"download_count_24h": 10},
        })
        self.assertEqual(huggingface.to_live_map(raw, served, None)["metrics"]["context_window"], 8192)


if __name__ == "__main__":
    unittest.main()
