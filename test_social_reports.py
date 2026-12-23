"""Mixed Instagram/Facebook observations, audit totals and isolated local caches."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from brand_rules import default_groups, new_group
from reporting import (
    account_key, account_summaries, global_summary, post_id, read_account_cache,
    resolve_observations, write_facebook_cache,
)
from scan_report import OFFLINE, Report, Rules, input_rows, prepare_batch, saved_report


START, END = "2026-03-01", "2026-03-31"


def _row(platform, handle="team_example", index=0):
    return {
        "platform": platform, "username": handle, "original_row": index, "input": handle,
        "source": {"Publication": "Sample channel"}, "status": "PENDING", "posts_scanned": 0,
    }


def _facebook(code="101", caption="R2", **updates):
    return {
        "platform": "Facebook", "username": "team_example",
        "post_url": f"https://www.facebook.com/team_example/posts/{code}/",
        "post_id": "fb:" + code, "post_type": "Post", "caption": caption,
        "publish_date": START, "likes": 11, "comments": 2, "shares": 18, **updates,
    }


def _instagram():
    return {
        "shortcode": "101", "username": "team_example", "publish_date": END,
        "caption": "MT15 vs Honda", "likes": 20, "comments": 3, "reposts": 5,
    }


class SocialReportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name) / "scan_cache"
        self.audit = [_row("Instagram"), _row("Facebook"), _row("Facebook", "@TEAM_EXAMPLE", 1)]
        self.config = {"brand_groups": default_groups(), "excluded_keywords": [], "two_wheeler_only": True}
        self.rules = Rules(self.config)
        guard = patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_shared_worksheet_row_pause_reconcile_and_reclassification(self):
        report = Report(input_rows(self.audit))
        report.bind(self.rules, START, END)
        ig, fb, skipped = report.audit
        self.assertEqual(account_key(ig), "team_example")
        self.assertEqual(account_key(fb), "fb:team_example")
        self.assertTrue(skipped["duplicate"])
        report.accept(prepare_batch(ig, {"status": "SUCCESS", "posts": [_instagram()]}, [], self.rules, self.cache))
        report.accept(prepare_batch(fb, {"status": "PAUSED", "posts": [_facebook()]}, [], self.rules, self.cache))
        self.assertEqual(fb["status"], "PENDING - Paused")
        self.assertEqual(ig["matches"], 2)

        resumed = _facebook(post_url="https://m.facebook.com/story.php?story_fbid=101&id=42")
        scan = {"status": "SUCCESS", "posts": [resumed, _facebook("102", "Weekend ride")]}
        report.accept(prepare_batch(fb, scan, report.observations.values(), self.rules, self.cache))
        report.reconcile()
        self.assertEqual(set(report.observations), {
            ("team_example", "sc:101"), ("fb:team_example", "fb:101"), ("fb:team_example", "fb:102"),
        })
        self.assertEqual(report.totals(), (2, 3))
        self.assertEqual([r["matches"] for r in report.audit[:2]], [2, 1])
        self.assertEqual(global_summary(report.results)["total_engagement"], 36)
        summaries = account_summaries(report.results, report.audit, report.rules.names)
        self.assertEqual([(r["platform"], r["username"], r["total_engagement"]) for r in summaries],
                         [("Instagram", "team_example", 23), ("Facebook", "team_example", 13)])
        self.assertEqual([(s["total_reactions"], s["total_shares"]) for s in summaries], [(None, None), (11, 18)])
        updated_rules = Rules({**self.config, "brand_groups": [new_group("Weekend ride")]})
        updated = report.reclassified(updated_rules)
        self.assertEqual([(r["posts_scanned"], r["matches"]) for r in updated.audit], [(1, 0), (2, 1), (0, 0)])
        self.assertEqual(updated.results[0]["platform"], "Facebook")
        self.assertEqual(report.totals(), (2, 3))

    def test_facebook_permalink_identity_and_disputed_metrics(self):
        first = _facebook("pfbidAbC", views=500)
        alternate = _facebook("pfbidAbC", post_url="https://www.facebook.com/permalink.php?story_fbid=pfbidAbC&id=42")
        other = dict(alternate, username="other", views=700)
        self.assertEqual(post_id(first), post_id(alternate))
        self.assertNotEqual(post_id(first), post_id(_facebook("pfbidabc")))
        records = resolve_observations([first, alternate, other])
        self.assertEqual(len(records), 2)
        self.assertEqual([r["views"] for r in records], [500, 500])
        self.assertIn("Conflicting metrics", records[0]["review_flags"][0])
        hits = [self.rules.classify(r) for r in records]
        self.assertEqual(global_summary(hits)["total_mentions"], 1)
        self.assertEqual(global_summary(hits)["total_views"], 500)
        self.assertEqual(global_summary(hits)["total_reactions"], 11)
        self.assertEqual(global_summary(hits)["total_shares"], 18)
        self.assertEqual(len(account_summaries(hits, [], self.rules.names)), 2)

    def test_reel_view_precision_follows_the_selected_metric(self):
        note = "Facebook displays rounded Reel views (2.5K)."
        reel = _facebook(post_type="Reel", post_url="https://www.facebook.com/reel/101/")
        rounded = dict(reel, views=2500, review_flags=[note])
        write_facebook_cache(self.cache, "team_example", [rounded])
        write_facebook_cache(self.cache, "team_example", [reel])
        cached = read_account_cache(self.cache, "team_example", "Facebook")["posts"][0]
        self.assertIn(note, cached["review_flags"])
        live = resolve_observations([reel], self.cache)[0]
        self.assertEqual(live["views"], 2500)
        self.assertIn(note, live["review_flags"])
        summary = global_summary([self.rules.classify(live)])
        self.assertIn("rounded Reel views", summary["metric_note"])
        refreshed = resolve_observations([dict(reel, views=2519), rounded], self.cache)[0]
        self.assertEqual(refreshed["views"], 2519)
        self.assertNotIn(note, refreshed["review_flags"])

    def test_facebook_cache_merge_preserves_instagram_and_filters_dates_offline(self):
        self.cache.mkdir()
        ig_path = self.cache / "team_example.json"
        ig_path.write_text(json.dumps({"cache_version": 2, "posts": [_instagram()]}), encoding="utf-8")
        original = ig_path.read_bytes()
        timestamp = int(datetime(2026, 3, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
        path = write_facebook_cache(self.cache, "@TEAM_EXAMPLE", [
            _facebook(source={"Column": "private"}, brand_matches=["old"]),
            _facebook("102", "Weekend ride", publish_date=END, publish_timestamp=timestamp),
            _facebook("103", "MT15", publish_date="2026-04-01"),
        ], followers=200)
        self.assertEqual(path, self.cache / "facebook" / "team_example.json")
        write_facebook_cache(self.cache, "team_example", [_facebook(likes=0, comments=None)])
        data = read_account_cache(self.cache, "team_example", "Facebook")
        self.assertEqual(len(data["posts"]), 3)
        self.assertEqual(data["profile"]["followers"], 200)
        self.assertEqual(data["platform"], "Facebook")
        self.assertNotIn("source", data["posts"][0])
        self.assertNotIn("brand_matches", data["posts"][0])
        self.assertEqual(ig_path.read_bytes(), original)
        records = resolve_observations([
            dict(_instagram(), likes=None), _facebook(likes=None, comments=None, shares=None),
        ], self.cache)
        self.assertEqual([r["likes"] for r in records], [20, 0])
        self.assertEqual((records[1]["comments"], records[1]["shares"]), (2, 18))
        self.assertIsNone(records[1]["reposts"])
        before = path.read_bytes()
        with patch.object(Path, "glob", side_effect=AssertionError("Cache enumeration")):
            report = saved_report(self.cache, self.audit, START, END, self.rules)
        self.assertEqual(report.mode, OFFLINE)
        self.assertEqual(report.totals(), (2, 3))
        self.assertEqual([r["posts_scanned"] for r in report.audit], [1, 2, 0])
        self.assertIn("1 outside range", report.audit[1]["error"])
        self.assertEqual(report.observations["fb:team_example", "fb:102"]["followers"], 200)
        self.assertEqual(path.read_bytes(), before)

    def test_facebook_cache_rejects_foreign_malformed_and_unsafe_inputs(self):
        for name in ("../team_example", "NUL", "CON.json", "bad/slug", "", "bad..slug"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                write_facebook_cache(self.cache, name, [])
        path = write_facebook_cache(self.cache, "team_example", [_facebook()])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"].extend([
            _facebook(platform="Instagram"), _facebook(username="different"),
            _facebook(post_url="https://www.instagram.com/p/101/"), _facebook(post_id="fb:999"),
            _facebook(likes=True), _facebook(shares=-3), _facebook(publish_date=None),
        ])
        path.write_text(json.dumps(data), encoding="utf-8")
        report = saved_report(self.cache, self.audit, START, END, self.rules)
        self.assertIn("Missing cache", report.audit[0]["status"])
        self.assertEqual(report.totals(), (1, 1))
        for reason in ("5 malformed", "1 different account", "1 undated"):
            self.assertIn(reason, report.audit[1]["error"])
        data["platform"] = "Instagram"
        path.write_text(json.dumps(data), encoding="utf-8")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "different platform"):
            write_facebook_cache(self.cache, "team_example", [_facebook()])
        self.assertEqual(path.read_bytes(), original)

    def test_failed_atomic_replacement_leaves_original_intact(self):
        path = write_facebook_cache(self.cache, "team_example", [_facebook()])
        before = path.read_bytes()
        with patch("reporting.os.replace", side_effect=OSError("Cannot replace")), self.assertRaises(OSError):
            write_facebook_cache(self.cache, "team_example", [_facebook("102")])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
