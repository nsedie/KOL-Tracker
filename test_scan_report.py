"""Offline QA of historical reanalysis. All selected files live in a temporary directory."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from brand_rules import default_groups, new_group
from instagram_api import InstagramMedia
from scan_report import OFFLINE, Rules, saved_report


START = "2026-11-01"
END = "2026-11-30"


def audit_rows(*names):
    return [
        {"original_row": index, "username": name, "input": name, "source": {},
         "status": "PENDING", "posts_scanned": 0}
        for index, name in enumerate(names)
    ]


def media(code, day=START, caption="MT15"):
    return {"shortcode": code, "publish_date": day, "caption": caption}


class SavedReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name) / "scan_cache"
        self.cache.mkdir()
        self.cfg = {"brand_groups": default_groups(), "excluded_keywords": [], "two_wheeler_only": True}
        self.rules = Rules(self.cfg)
        guard = patch("socket.socket.connect", side_effect=AssertionError("Network access during offline review"))
        guard.start()
        self.addCleanup(guard.stop)

    def write_cache(self, name, posts, **extra):
        payload = {
            "cache_version": 2, "posts": posts, "profile": {"username": name, "followers": 1200},
            # Even broad claims must never be interpreted as proven coverage.
            "coverage_start": "2000-01-01", "coverage_end": "2099-12-31", **extra,
        }
        path = self.cache / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def report(self, *names):
        return saved_report(self.cache, audit_rows(*names), START, END, self.rules)

    def test_only_selected_files_once_and_no_changes_to_live_report(self):
        chosen = self.write_cache("chosen", [media("yes")])
        self.write_cache("unselected", [media("unrelated")])
        self.write_cache("auth", [media("ignore")])
        audit = audit_rows("@Chosen", "CHOSEN", "missing")
        audit[0].update(status="FAILED - Scan Error", error="Original failure", posts_scanned=4)
        audit.append({"original_row": 3, "username": None, "status": "SKIPPED - Non-Instagram link"})
        before = deepcopy(audit)
        opened = []
        original_open = Path.open

        def watch(path, mode="r", **kwargs):
            self.assertEqual(mode, "r")
            self.assertIn(path, [chosen, self.cache / "missing.json"])
            opened.append(path)
            return original_open(path, mode, **kwargs)

        with patch.object(Path, "open", watch), patch.object(Path, "glob", side_effect=AssertionError("Broad read")):
            report = saved_report(self.cache, audit, START, END, self.rules)
        self.assertEqual(opened, [chosen, self.cache / "missing.json"])
        self.assertEqual(audit, before)
        self.assertEqual(report.mode, OFFLINE)
        self.assertIn("unverified", report.mode)
        self.assertEqual((report.start, report.end), (START, END))
        self.assertEqual(report.totals(), (1, 1))
        self.assertEqual(report.audit[0]["posts_scanned"], 1)
        self.assertIn("Duplicate", report.audit[1]["status"])
        self.assertIn("Missing cache", report.audit[2]["status"])
        self.assertEqual(report.audit[3]["status"], audit[3]["status"])
        self.assertTrue(all(row["report_mode"] == OFFLINE for row in report.audit))
        self.assertTrue(all("SUCCESS" not in row["status"] for row in report.audit))

    def test_missing_corrupt_unsupported_and_invalid_file_shapes(self):
        (self.cache / "corrupt.json").write_text('{"posts":', encoding="utf-8")
        (self.cache / "legacy.json").write_text('{"posts": []}', encoding="utf-8")
        self.write_cache("old", [media("old")], cache_version=1)
        self.write_cache("future", [media("new")], cache_version=3)
        self.write_cache("wrongtype", [], cache_version=2.0)
        self.write_cache("badposts", {"not": "a list"})
        self.write_cache("foreign", [media("foreign")], profile={"username": "somebodyelse"})
        self.write_cache("badprofile", [], profile=[])
        self.write_cache("valid", [media("matched")])
        expected = {
            "missing": "Missing cache", "corrupt": "Unreadable cache JSON", "legacy": "Unsupported cache version",
            "old": "Unsupported cache version", "future": "Unsupported cache version",
            "wrongtype": "Unsupported cache version", "badposts": "Invalid cache structure",
            "foreign": "profile", "badprofile": "profile",
        }
        report = self.report(*expected, "valid")
        for row in report.audit[:-1]:
            with self.subTest(name=row["username"]):
                self.assertIn(expected[row["username"]], row["status"] + " " + row["error"])
                self.assertEqual((row["posts_scanned"], row["matches"]), (0, 0))
        self.assertEqual(report.totals(), (1, 1))

    def test_inclusive_boundaries_partial_data_and_prior_unmatched_caption(self):
        path = self.write_cache("panel", [
            media("before", "2026-10-31"), media("first"), media("last", END, "R2"),
            media("after", "2026-12-01"), media("bad", "2026-11-31"),
            media("wrong", "20261115"), media("none", None), {"caption": "MT15"},
            {**media("keep", caption="Weekend ride"), "all_matched_keywords": ["False"],
             "brand_matches": [{"brand_name": "Old"}], "review_flags": ["Old classification"]},
        ])
        original = path.read_bytes()
        report = saved_report(self.cache, audit_rows("panel"), START, END,
                              Rules({**self.cfg, "brand_groups": [new_group("Yamaha")]}))
        self.assertEqual((len(report.observations), report.totals()), (3, (0, 0)))
        self.assertEqual({r["shortcode"] for r in report.observations.values()}, {"first", "last", "keep"})
        for reason in ("2 outside range", "2 invalid date", "2 undated"):
            self.assertIn(reason, report.audit[0]["error"])
        with patch("scan_report.read_account_cache", side_effect=AssertionError("Unexpected cache read")):
            updated = report.reclassified(self.rules)
            again = updated.reclassified(self.rules)
        self.assertEqual([r["shortcode"] for r in updated.results], ["first", "last"])
        self.assertEqual(updated.totals(), (2, 2))
        self.assertEqual(updated.audit, again.audit)
        self.assertEqual(updated.results, again.results)
        self.assertEqual(report.totals(), (0, 0))
        self.assertEqual(updated.audit[0]["status"], report.audit[0]["status"])
        self.assertEqual(updated.audit[0]["error"], report.audit[0]["error"])
        self.assertEqual(path.read_bytes(), original)

    def test_zero_hits_empty_cache_and_rejected_records_are_distinguishable(self):
        self.write_cache("quiet", [media("ride", caption="Weekend ride")])
        self.write_cache("empty", [])
        self.write_cache("undated", [{"shortcode": "undated"}])
        self.write_cache("outside", [media("old", "2026-01-01")])
        quiet, empty, bad, outside = self.report("quiet", "empty", "undated", "outside").audit
        self.assertEqual((quiet["posts_scanned"], quiet["matches"]), (1, 0))
        self.assertIn("Stored posts", quiet["status"])
        self.assertIn("No saved posts", empty["status"])
        self.assertIn("No usable posts", bad["status"])
        self.assertIn("undated", bad["error"])
        self.assertIn("outside range", outside["error"])
        for row in (empty, bad, outside):
            self.assertEqual((row["posts_scanned"], row["matches"]), (0, 0))

    def test_malformed_fields_isolated_before_merging_overlaps(self):
        invalid = [
            {"caption": {}}, {"tagged_usernames": {}}, {"tagged_usernames": ["not a handle"]},
            {"coauthors": 12}, {"coauthors": [{"username": "intruder"}]}, {"coauthors": [[]]},
            {"likes": True}, {"comments": -1}, {"views": 2.5}, {"shares": []}, {"reposts": "5"},
            {"likes_hidden": "false"}, {"pinned": 0}, {"post_type": "Invalid"}, {"post_url": 7},
            {"post_url": "https://example.com/p/valid/"}, {"post_url": "https://instagram.com/p/other/"},
            {"shortcode": "<bad>"}, {"shortcode": True}, {"pk": -5}, {"pk": {}}, {"owner_username": 42},
            {"publish_timestamp": "yesterday"},
        ]
        posts = [{**media("valid"), **wrong} for wrong in invalid]
        posts.extend([None, {"publish_date": START}, {**media("valid"), "publish_timestamp": 1},
                      {**media("valid"), "username": "different"}, {**media("valid"), "owner_username": "other"},
                      {**media("valid"), "likes": 0, "views": None, "caption": "R2"}])
        self.write_cache("panel", posts)
        report = self.report("panel")
        self.assertEqual(report.totals(), (1, 1))
        self.assertEqual(report.results[0]["caption"], "R2")
        self.assertEqual(report.results[0]["likes"], 0)
        self.assertIsNone(report.results[0]["views"])
        reasons = report.audit[0]["error"]
        self.assertIn(f"{len(invalid) + 2} malformed", reasons)
        self.assertIn("1 inconsistent timestamp", reasons)
        self.assertIn("2 different account", reasons)

    def test_collector_shape_collaborators_and_overlapping_media(self):
        post = InstagramMedia(
            shortcode="AbC", pk="123456", caption="MT15 vs Honda", username="one", owner_username="one",
            coauthors=["two"], post_type="Reel", post_url="https://www.instagram.com/reel/AbC/",
            publish_date=END, publish_timestamp=int(datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc).timestamp()),
            views=50000, likes_hidden=True, comments=50,
        ).to_dict()
        self.write_cache("one", [
            post, {"post_url": "https://instagram.com/reels/AbC/?utm=test", "publish_date": END},
            {"pk": 123456, "publish_date": END}, media("abc"),
        ])
        self.write_cache("two", [{**post, "username": "two"}])
        report = self.report("one", "two")
        self.assertEqual(len(report.observations), 3)
        self.assertEqual(report.totals(), (2, 3))
        self.assertEqual([(r["posts_scanned"], r["unique_matched_posts"], r["matches"]) for r in report.audit],
                         [(2, 2, 3), (1, 1, 2)])
        self.assertEqual(report.results[0]["followers"], 1200)
        self.assertTrue(report.results[0]["likes_hidden"])
        self.assertEqual(report.results[0]["views"], 50000)
        self.assertEqual(report.results[0]["post_url"], post["post_url"])

    def test_anonymous_observations_are_not_merged_by_caption(self):
        self.write_cache("panel", [{"caption": "MT15", "publish_date": START}] * 2)
        report = self.report("panel")
        self.assertEqual(report.totals(), (2, 2))
        self.assertTrue(all("No stable media ID" in r["review_flags"] for r in report.results))
        self.assertEqual(report.results, report.reclassified(self.rules).results)

    def test_reversed_range_rejected_before_disk_access(self):
        with patch("scan_report.read_account_cache", side_effect=AssertionError("Unexpected cache read")):
            with self.assertRaises(ValueError):
                saved_report(self.cache, audit_rows("panel"), END, START, self.rules)
