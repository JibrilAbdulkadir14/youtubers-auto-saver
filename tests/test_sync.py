from datetime import datetime, timedelta, timezone
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import COLLECTION_NAME, CREATORS, MAX_SAVES_PER_RUN, RATE_LIMIT_COOLDOWN_HOURS
from ig_client import (
    InstagramCollectionSync,
    Post,
    RateLimitStop,
    SafetyStop,
    ScanBudgetReached,
    SyncCache,
    account_sha256,
    login,
    safe_exception,
    stable_device_uuids,
)
from main import apply_batch, plan_missing_posts, run


T0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
TEST_ACCOUNT = "test_owner"


def dt(days: int) -> datetime:
    return T0 + timedelta(days=days)


class FakeInstagrapiClient:
    instances = []
    account = TEST_ACCOUNT

    def __init__(self):
        self.calls = []
        self.settings = {}
        self.retry_statuses = None
        self.two_factor_code_handler = None
        FakeInstagrapiClient.instances.append(self)

    def set_settings(self, settings):
        self.calls.append(("settings", settings))

    def set_retry_config(self, session_retry_statuses=None, **_kwargs):
        self.retry_statuses = list(session_retry_statuses or [])

    def login_by_sessionid(self, sessionid):
        # Record snapshot of settings['uuids'] AT the time login_by_sessionid is called
        # because real instagrapi calls self.init() inside login_by_sessionid().
        self.calls.append(("sessionid", sessionid, dict(self.settings.get("uuids") or {})))

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def account_info(self):
        return types.SimpleNamespace(username=self.account)


class YouTubersSyncTests(unittest.TestCase):
    def test_exact_creators_and_collection_name(self):
        self.assertEqual(COLLECTION_NAME, "YouTubers")
        self.assertEqual(
            CREATORS,
            [
                "elenataber",
                "sage_taber",
                "mylenesmind",
                "helgiijons",
                "birtahlin",
                "nataliebarbu",
                "bigbooklady",
                "nilsani",
                "vanessatiiu",
                "katarinakrebs",
                "iris.wellen",
                "haileysani",
                "juanmarcelandrhylan",
                "claudiabhimra",
                "copatkakat",
                "graymatsen",
                "wasselpa",
                "sarahlysander",
                "kristinervb",
                "sarahli.mp3",
                "julia.fei",
                "oksarahpan",
                "gabbbyle",
                "juliageezy",
            ],
        )

    def test_plans_oldest_missing_first_and_deduplicates_collection_and_collabs(self):
        creator_posts = {u: [] for u in CREATORS}
        creator_posts["elenataber"] = [
            Post("400", dt(40), "elenataber"),
            Post("200", dt(20), "elenataber"),
            Post("300", dt(30), "elenataber"),
        ]
        creator_posts["sage_taber"] = [
            Post("200", dt(20), "sage_taber"),
            Post("100", dt(10), "sage_taber"),
        ]
        existing = [
            Post("999", dt(5), "someone_else"),
            Post("300", dt(30), "elenataber"),
        ]

        planned = plan_missing_posts(creator_posts, existing)
        self.assertEqual([p.pk for p in planned], ["100", "200", "400"])

    def test_batches_resume_until_newest_is_saved_last_on_top(self):
        creator_posts = {u: [] for u in CREATORS}
        creator_posts["mylenesmind"] = [
            Post("50", dt(50), "mylenesmind"),
            Post("10", dt(10), "mylenesmind"),
            Post("30", dt(30), "mylenesmind"),
            Post("20", dt(20), "mylenesmind"),
            Post("40", dt(40), "mylenesmind"),
        ]
        collection_top_to_bottom: list[Post] = []

        def save_to_top(post: Post) -> bool:
            collection_top_to_bottom.insert(0, post)
            return True

        plan1 = plan_missing_posts(creator_posts, collection_top_to_bottom)
        self.assertEqual(apply_batch(plan1, collection_top_to_bottom, save_to_top, limit=2), 2)
        plan2 = plan_missing_posts(creator_posts, collection_top_to_bottom)
        self.assertEqual(apply_batch(plan2, collection_top_to_bottom, save_to_top, limit=2), 2)
        plan3 = plan_missing_posts(creator_posts, collection_top_to_bottom)
        self.assertEqual(apply_batch(plan3, collection_top_to_bottom, save_to_top, limit=2), 1)

        self.assertEqual([p.pk for p in collection_top_to_bottom], ["50", "40", "30", "20", "10"])
        self.assertEqual(plan_missing_posts(creator_posts, collection_top_to_bottom), [])

    def test_paginates_all_feed_and_reels_pages_and_deduplicates_reel_on_grid(self):
        routes = {
            ("users/elenataber/usernameinfo/", None): {"status": "ok", "user": {"pk": "77"}},
            ("feed/user/77/", ""): {
                "status": "ok",
                "items": [{"pk": "101", "media_type": 1, "taken_at": int(dt(1).timestamp())}],
                "next_max_id": "p2",
                "more_available": True,
            },
            ("feed/user/77/", "p2"): {
                "status": "ok",
                "items": [{"pk": "102", "media_type": 2, "taken_at": int(dt(2).timestamp())}],
                "next_max_id": None,
                "more_available": False,
            },
            ("clips/user/", ""): {
                "status": "ok",
                "items": [
                    {"media": {"pk": "102", "media_type": 2, "taken_at": int(dt(2).timestamp())}},
                    {"media": {"pk": "103", "media_type": 2, "taken_at": int(dt(3).timestamp())}},
                ],
                "paging_info": {"max_id": None, "more_available": False},
            },
        }

        class DummyAPI:
            rank_token = None

            def private_request(self, endpoint, params=None, data=None):
                cursor = (params or {}).get("max_id", "") if params is not None else (data or {}).get("max_id", "")
                key = (endpoint, None if endpoint.startswith("users/") else cursor)
                return routes[key]

        sync = InstagramCollectionSync(DummyAPI(), sleep_fn=lambda _s: None)
        posts = sync.user_posts_and_reels("elenataber")
        self.assertEqual(sorted(p.pk for p in posts), ["101", "102", "103"])

    def test_incomplete_pagination_stops_before_planning(self):
        class BrokenAPI:
            rank_token = None

            def private_request(self, endpoint, params=None, data=None):
                if endpoint.startswith("users/"):
                    return {"status": "ok", "user": {"pk": "77"}}
                return {
                    "status": "ok",
                    "items": [{"pk": "1", "media_type": 1, "taken_at": 1700000000}],
                    "next_max_id": None,
                    "more_available": True,
                }

        sync = InstagramCollectionSync(BrokenAPI(), sleep_fn=lambda _s: None)
        with self.assertRaises(SafetyStop):
            sync.user_posts_and_reels("elenataber")

    def test_session_json_and_urlencoded_sessionid_pin_uuids_and_disable_429_retries(self):
        FakeInstagrapiClient.instances = []
        FakeInstagrapiClient.account = TEST_ACCOUNT
        pkg = types.ModuleType("instagrapi")
        pkg.Client = FakeInstagrapiClient
        with patch("ig_client.EXPECTED_ACCOUNT_SHA256", account_sha256(TEST_ACCOUNT)), patch.dict(
            sys.modules, {"instagrapi": pkg}
        ):
            with patch.dict(os.environ, {"IG_USERNAME": TEST_ACCOUNT, "IG_SESSION": json.dumps({"uuids": {}})}, clear=True):
                cl1 = login()
            self.assertEqual(FakeInstagrapiClient.instances[-1].calls, [("settings", {"uuids": {}, "tls_verify": True})])
            self.assertEqual(cl1.retry_statuses, [500, 502, 503, 504])

            encoded = "123456789%3A" + "a" * 35
            with patch.dict(os.environ, {"IG_USERNAME": TEST_ACCOUNT, "IG_SESSION": encoded}, clear=True):
                cl2 = login()
            expected_uuids = stable_device_uuids(TEST_ACCOUNT)
            self.assertEqual(
                FakeInstagrapiClient.instances[-1].calls,
                [("sessionid", "123456789:" + "a" * 35, expected_uuids)],
            )
            self.assertEqual(cl2.delay_range, [])
            self.assertEqual(cl2.retry_statuses, [500, 502, 503, 504])

    def test_legacy_plaintext_account_cache_loads_seamlessly(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            legacy_payload = {
                "version": 1,
                "account": TEST_ACCOUNT,
                "creators": {"elenataber": {"posts": {"10": dt(1).isoformat()}, "feed_complete": True, "reels_complete": True}},
            }
            cache_path.write_text(json.dumps(legacy_payload), encoding="utf-8")
            with patch("ig_client.EXPECTED_ACCOUNT_SHA256", account_sha256(TEST_ACCOUNT)):
                loaded = SyncCache(cache_path)
                self.assertIn("10", loaded.creator_entry("elenataber")["posts"])
                loaded.save()
            saved_raw = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertNotIn("account", saved_raw)
            self.assertEqual(saved_raw["account_sha256"], account_sha256(TEST_ACCOUNT))

    def test_resumable_backfill_and_one_page_incremental_scan(self):
        # 2 feed pages (with pinned posts + 6 older posts on page 1) + 1 reels page
        p1_items = [
            {"pk": str(200 - i), "media_type": 1, "taken_at": int(dt(200 - i).timestamp())}
            for i in range(10)
        ]
        p2_items = [
            {"pk": str(100 - i), "media_type": 1, "taken_at": int(dt(100 - i).timestamp())}
            for i in range(5)
        ]
        calls = []

        class PagedAPI:
            rank_token = None

            def __init__(self):
                self.include_new_post = False

            def private_request(self, endpoint, params=None, data=None):
                cursor = (params or {}).get("max_id", "") if params is not None else (data or {}).get("max_id", "")
                calls.append((endpoint, cursor))
                if endpoint.startswith("users/"):
                    return {"status": "ok", "user": {"pk": "77"}}
                if endpoint == "feed/user/77/":
                    if cursor == "":
                        head = list(p1_items)
                        if self.include_new_post:
                            # Pinned old post 195 at slot 0, brand new post 999 at slot 1, then known history
                            head = [
                                p1_items[5],
                                {"pk": "999", "media_type": 1, "taken_at": int(dt(250).timestamp())},
                            ] + p1_items[:8]
                        return {"status": "ok", "items": head, "next_max_id": "p2", "more_available": True}
                    if cursor == "p2":
                        return {"status": "ok", "items": p2_items, "next_max_id": None, "more_available": False}
                if endpoint == "clips/user/":
                    return {
                        "status": "ok",
                        "items": [{"media": {"pk": "50", "media_type": 2, "taken_at": int(dt(50).timestamp())}}],
                        "paging_info": {"max_id": None, "more_available": False},
                    }
                raise AssertionError(f"Unexpected call {(endpoint, cursor)}")

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            api = PagedAPI()

            # Run 1: budget of 1 page -> reads feed page 1, saves cursor 'p2', stops cleanly
            cache1 = SyncCache(cache_path)
            sync1 = InstagramCollectionSync(api, sleep_fn=lambda _s: None, cache=cache1, max_scan_pages=1)
            with self.assertRaises(ScanBudgetReached):
                sync1.user_posts_and_reels("elenataber")
            self.assertEqual(cache1.creator_entry("elenataber")["feed_cursor"], "p2")
            self.assertFalse(cache1.creator_entry("elenataber")["feed_complete"])

            # Run 2: resumes directly from 'p2' (without re-fetching page 1 or usernameinfo!) + reels
            calls.clear()
            cache2 = SyncCache(cache_path)
            sync2 = InstagramCollectionSync(api, sleep_fn=lambda _s: None, cache=cache2, max_scan_pages=10)
            posts = sync2.user_posts_and_reels("elenataber")
            self.assertEqual(calls, [("feed/user/77/", "p2"), ("clips/user/", "")])
            self.assertEqual(len(posts), 16)
            self.assertTrue(cache2.creator_entry("elenataber")["feed_complete"])
            self.assertTrue(cache2.creator_entry("elenataber")["reels_complete"])

            # Run 3: incremental steady-state scan catches new post 999 in just 1 feed page + 1 reels page!
            api.include_new_post = True
            calls.clear()
            cache3 = SyncCache(cache_path)
            sync3 = InstagramCollectionSync(api, sleep_fn=lambda _s: None, cache=cache3)
            posts3 = sync3.user_posts_and_reels("elenataber")
            self.assertEqual(calls, [("feed/user/77/", ""), ("clips/user/", "")])
            self.assertIn("999", {p.pk for p in posts3})
            self.assertEqual(len(posts3), 17)

    def test_incremental_collection_check_and_unsave_fallback(self):
        calls = []

        class ColAPI:
            rank_token = None
            mode = "initial"

            def private_request(self, endpoint, params=None, data=None):
                cursor = (params or {}).get("max_id", "")
                calls.append((endpoint, cursor))
                if self.mode == "initial":
                    if cursor == "":
                        return {
                            "status": "ok",
                            "items": [{"pk": "30", "taken_at": int(dt(30).timestamp())}],
                            "next_max_id": "c2",
                            "more_available": True,
                        }
                    return {
                        "status": "ok",
                        "items": [
                            {"pk": "20", "taken_at": int(dt(20).timestamp())},
                            {"pk": "10", "taken_at": int(dt(10).timestamp())},
                        ],
                        "next_max_id": None,
                        "more_available": False,
                    }
                if self.mode == "head_added":
                    # New post 40 added at top, anchored on 30 -> only page 1 needed!
                    return {
                        "status": "ok",
                        "items": [
                            {"pk": "40", "taken_at": int(dt(40).timestamp())},
                            {"pk": "30", "taken_at": int(dt(30).timestamp())},
                        ],
                        "next_max_id": "c2",
                        "more_available": True,
                    }
                if self.mode == "unsaved_deep":
                    # Post 10 was unsaved on page 2, so reported_count=3 disagrees with merged=4 -> triggers full rescan
                    if cursor == "":
                        return {
                            "status": "ok",
                            "items": [
                                {"pk": "40", "taken_at": int(dt(40).timestamp())},
                                {"pk": "30", "taken_at": int(dt(30).timestamp())},
                            ],
                            "next_max_id": "c2",
                            "more_available": True,
                        }
                    return {
                        "status": "ok",
                        "items": [{"pk": "20", "taken_at": int(dt(20).timestamp())}],
                        "next_max_id": None,
                        "more_available": False,
                    }
                raise AssertionError(self.mode)

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            api = ColAPI()
            cache = SyncCache(cache_path)
            sync = InstagramCollectionSync(api, sleep_fn=lambda _s: None, cache=cache)

            initial = sync.collection_posts("555", "YouTubers", reported_count=3)
            self.assertEqual([p.pk for p in initial], ["30", "20", "10"])
            self.assertEqual(len(calls), 2)

            # Incremental: reads ONLY page 1 when reported_count == 4
            calls.clear()
            api.mode = "head_added"
            updated = sync.collection_posts("555", "YouTubers", reported_count=4)
            self.assertEqual([p.pk for p in updated], ["40", "30", "20", "10"])
            self.assertEqual(calls, [("feed/collection/555/", "")])

            # Deep unsave: reported_count drops to 3 -> detects mismatch and rescans full collection
            calls.clear()
            api.mode = "unsaved_deep"
            reconciled = sync.collection_posts("555", "YouTubers", reported_count=3)
            self.assertEqual([p.pk for p in reconciled], ["40", "30", "20"])

    def test_cooldown_skips_login_and_429_sets_automatic_6h_cooldown(self):
        self.assertEqual(RATE_LIMIT_COOLDOWN_HOURS, 6)
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = str(Path(tmp) / "cache.json")
            future = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
            with patch.dict(os.environ, {"IG_COOLDOWN_UNTIL": future}, clear=False):
                with patch("main.login", side_effect=AssertionError("Should not log in during cooldown")):
                    run(["--dry-run", "--cache-file", cache_path])

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("IG_COOLDOWN_UNTIL", None)
                with patch("main.login", side_effect=RateLimitStop("HTTP 429")):
                    with self.assertRaises(RateLimitStop):
                        run(["--dry-run", "--cache-file", cache_path, "--ignore-cooldown"])

            now = datetime.now(timezone.utc)
            saved_cache = SyncCache(cache_path)
            active = saved_cache.active_cooldown(now=now)
            self.assertIsNotNone(active)
            remaining_hours = (active - now).total_seconds() / 3600.0
            self.assertGreater(remaining_hours, 5.9)
            self.assertLessEqual(remaining_hours, 6.01)

            # Even if an old cache file has an 18h cooldown_until, it is capped to 6h
            saved_cache.data["cooldown_until"] = (now + timedelta(hours=18)).isoformat()
            saved_cache.save()
            capped = SyncCache(cache_path).active_cooldown(now=now)
            self.assertAlmostEqual((capped - now).total_seconds(), 6 * 3600, delta=2.0)

    def test_incomplete_creators_are_scanned_before_completed_creators(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = str(Path(tmp) / "cache.json")
            c = SyncCache(cache_path)
            done_entry = c.creator_entry("elenataber")
            done_entry["feed_complete"] = True
            done_entry["reels_complete"] = True
            c.save()

            scanned_order = []

            class FakeSync:
                def __init__(self, *_a, **_kw):
                    pass

                def find_collection_meta(self, _name):
                    return {"collection_id": "555", "collection_media_count": 0}

                def user_posts_and_reels(self, username):
                    scanned_order.append(username)
                    return [Post("1", dt(1), username)] if username == "elenataber" else []

                def collection_posts(self, *_a, **_kw):
                    return [Post("1", dt(1), "elenataber")]

            with patch("main.login", return_value=object()), patch("main.InstagramCollectionSync", FakeSync):
                run(["--dry-run", "--cache-file", cache_path])

            self.assertEqual(scanned_order[-1], "elenataber")
            self.assertEqual(scanned_order[:-1], [u for u in CREATORS if u != "elenataber"])

    def test_compound_id_fallback_and_skipping_confirmed_invalid_media(self):
        class InvalidMediaId(Exception):
            code = 400

        class UnknownError(Exception):
            pass

        class LegacyAPI:
            def __init__(self):
                self.saved_endpoints = []

            def with_action_data(self, data):
                return dict(data)

            def media_save(self, media_id, collection_pk=None):
                if media_id in {"125002310", "999999999"}:
                    raise UnknownError("Cannot save media")
                self.saved_endpoints.append(f"media/{media_id}/save/")
                return True

            def private_request(self, endpoint, data=None, params=None):
                if endpoint == "media/125002310_77/save/":
                    raise UnknownError("Invalid media")
                if endpoint in {"media/125002310_77/info/", "media/125002310/info/"}:
                    raise InvalidMediaId("Invalid media_id")
                if endpoint == "media/999999999_77/save/":
                    self.saved_endpoints.append(endpoint)
                    return {"status": "ok"}
                raise AssertionError(f"Unexpected endpoint {endpoint}")

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            cache = SyncCache(cache_path)
            cache.creator_entry("elenataber")["user_id"] = "77"
            cache.save()

            api = LegacyAPI()
            sync = InstagramCollectionSync(api, sleep_fn=lambda _s: None, cache=cache)
            pending = [
                Post("125002310", dt(1), "elenataber"),  # dead invalid ID -> skipped & cached
                Post("999999999", dt(2), "elenataber"),  # legacy ID -> saved via compound 999999999_77
                Post("3000000000000000000", dt(3), "elenataber"),  # modern ID -> saved normally
            ]
            added = apply_batch(pending, [], lambda p: sync.save_to_collection("555", p), limit=2)
            self.assertEqual(added, 2)
            self.assertEqual(api.saved_endpoints, ["media/999999999_77/save/", "media/3000000000000000000/save/"])
            self.assertEqual(SyncCache(cache_path).unsaveable_ids(), {"125002310"})

    def test_rescan_collection_and_legacy_collection_schema_preserve_creator_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            c = SyncCache(cache_path)
            entry = c.creator_entry("elenataber")
            entry["user_id"] = "77"
            entry["posts"] = {"101": dt(1).isoformat()}
            entry["feed_complete"] = True
            entry["reels_complete"] = True
            c.mark_unsaveable("999")
            c.data["collection"] = {
                "schema_version": 2,
                "collection_id": "555",
                "complete": True,
                "cursor": "",
                "items": [{"pk": "101", "taken_at": dt(1).isoformat(), "username": "elenataber"}],
            }
            c.save()

            # 1) Legacy collection schema (without schema_version=2) invalidates ONLY collection on load
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            del raw["collection"]["schema_version"]
            cache_path.write_text(json.dumps(raw), encoding="utf-8")

            reloaded = SyncCache(cache_path)
            self.assertTrue(reloaded.creator_entry("elenataber")["feed_complete"])
            self.assertEqual(reloaded.unsaveable_ids(), {"999"})
            self.assertFalse(reloaded.data["collection"]["complete"])
            self.assertEqual(reloaded.data["collection"]["items"], [])

            # 2) --rescan-collection resets ONLY collection while preserving creators & unsaveable
            reloaded.data["collection"].update(
                {
                    "schema_version": 2,
                    "collection_id": "555",
                    "complete": True,
                    "items": [{"pk": "101", "taken_at": dt(1).isoformat(), "username": "elenataber"}],
                }
            )
            reloaded.save()

            class FakeSync:
                def __init__(self, _cl, cache=None, **_kw):
                    self.cache = cache

                def find_collection_meta(self, _name):
                    return {"collection_id": "555", "collection_media_count": 0}

                def user_posts_and_reels(self, username):
                    return [Post("101", dt(1), username)] if username == "elenataber" else []

                def collection_posts(self, *_a, **_kw):
                    # Verify collection cache was cleared before collection_posts ran
                    assert not self.cache.data["collection"]["complete"]
                    assert self.cache.creator_entry("elenataber")["feed_complete"]
                    return []

            with patch("main.login", return_value=object()), patch("main.InstagramCollectionSync", FakeSync):
                run(["--dry-run", "--cache-file", str(cache_path), "--rescan-collection"])

            after = SyncCache(cache_path)
            self.assertTrue(after.creator_entry("elenataber")["feed_complete"])
            self.assertEqual(after.unsaveable_ids(), {"999"})

    def test_offline_cache_report_never_logs_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            c = SyncCache(cache_path)
            c.creator_entry("elenataber")["posts"] = {"2": dt(20).isoformat()}
            c.creator_entry("nataliebarbu")["posts"] = {"1": dt(5).isoformat()}
            c.save()
            with patch("main.login", side_effect=AssertionError("Must not touch Instagram")):
                run(["--cache-file", str(cache_path), "--cache-report"])

    def test_safe_exception_redacts_secrets(self):
        self.assertEqual(safe_exception(RuntimeError("sessionid=secret123")), "RuntimeError")
        self.assertEqual(MAX_SAVES_PER_RUN, 60)


if __name__ == "__main__":
    unittest.main()
