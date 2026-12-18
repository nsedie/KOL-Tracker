"""Offline reporting acceptance tests using generated posts, settings and workbooks."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from openpyxl import load_workbook

from brand_rules import new_group, new_term
from excel_handler import save_results
from reporting import post_id, read_account_cache, resolve_observations
from scan_report import Report, Rules, input_rows, prepare_batch
from ui_theme import compute_kpis, filter_audit_rows, filter_mentions, summarize_brand_matrix


def _rules():
    groups = []
    for name, terms in [
        ("Yamaha", ["MT15", "R2"]), ("KTM", ["KTM India", "Duke 200"]),
        ("TVS", ["Apache RTR 125"]), ("Hero", ["Xpulse 450"]), ("Royal Enfield", []),
    ]:
        group = new_group(name)
        group["terms"].extend(new_term(t) for t in terms)
        groups.append(group)
    groups[0]["terms"].extend(new_term(f"TestCode{i}") for i in range(100))
    groups.append(dict(new_group("Disabled"), enabled=False, terms=[]))
    return Rules({"brand_groups": groups, "excluded_keywords": [], "two_wheeler_only": True})


def _report(*names):
    audit = input_rows([{
        "original_row": i, "input": "@" + name, "username": name,
        "url": f"https://www.instagram.com/{name}/", "posts_scanned": 0,
        "status": "PENDING", "source": {"Publication": name, "Panel": "A"},
    } for i, name in enumerate(names)])
    report = Report(audit)
    report.bind(_rules(), "2026-01-01", "2026-01-31")
    return report


def _batch(report, index, posts, status="SUCCESS", cache=None):
    row = report.audit[index]
    previous = [r for r in report.observations.values() if r["username"] == row["username"]]
    report.accept(prepare_batch(row, {"posts": posts, "status": status}, previous, report.rules, cache))


def _kpis(report):
    return compute_kpis(report.audit, report.audit, report.results, 1.0, "Fast", 500, False,
                        observations=report.observations)


def _rows(sheet):
    headers, *rows = sheet.values
    return [dict(zip(headers, row)) for row in rows]


class ReportingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def export(self, report):
        frame = pd.DataFrame([r.get("source", {}) for r in report.audit])
        path = save_results(report.results, frame, str(self.folder / "input.xlsx"),
                            report.audit, report.rules.names)
        wb = load_workbook(path)
        self.addCleanup(wb.close)
        return wb

    def test_four_posts_from_matcher_to_ui_and_workbook(self):
        report = _report("creator")
        captions = ["Yamaha MT15 R2", "R2 vs Duke 200", "KTM", "Weekend ride"]
        _batch(report, 0, [
            {"shortcode": f"P{i}", "caption": text, "post_type": "Reel",
             "views": i * 100, "likes": i * 10, "comments": i + 1, "reposts": 88}
            for i, text in enumerate(captions, 1)
        ])
        report.reconcile()
        kpis = _kpis(report)
        self.assertEqual([kpis[k] for k in ("scanned_pairs", "matched_posts", "total_mentions",
                                           "hit_rate", "total_views", "total_engagement")],
                         [4, 3, 4, 75, 600, 69])
        matrix = summarize_brand_matrix(report.results, report.audit, report.rules.names)[0]
        self.assertEqual(list(matrix["counts"].values()), [2, 2, 0, 0, 0])
        self.assertEqual(matrix["total_mentions"], sum(matrix["counts"].values()))
        self.assertEqual(matrix["total_views"], 600)
        self.assertEqual(matrix["total_engagement"], 69)
        self.assertEqual(matrix["unique_matched_posts"], 3)
        self.assertEqual(len(filter_mentions(report.results, brand="Yamaha")), 2)
        self.assertEqual(filter_mentions(report.results, brand="KTM", search="DUKE 200",
                                         post_type="Reel", account="@Creator")[0]["matched_terms"], "Duke 200")
        self.assertEqual(len(filter_mentions(report.results, post_type="Carousel")), 0)
        self.assertEqual(filter_audit_rows(report.audit, matches_only=True)[0]["matches"], 4)

        wb = self.export(report)
        self.assertEqual(wb.sheetnames, ["Brand Mentions", "Brand Summary", "Scan Log"])
        for sheet in wb:
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual(sheet.auto_filter.ref, sheet.dimensions)
        detail = _rows(wb["Brand Mentions"])
        self.assertEqual([r["Matched Terms"] for r in detail], ["Yamaha, MT15, R2", "R2", "Duke 200", "KTM"])
        self.assertEqual([r["Matched Keyword"] for r in detail], ["Yamaha", "Yamaha", "KTM", "KTM"])
        self.assertTrue(all(r["Matched Keyword"] == r["Brand"] for r in detail))
        self.assertEqual(detail[1]["All Matched Keywords"], "Yamaha, KTM")
        self.assertEqual(detail[2]["All Matched Brands"], "Yamaha, KTM")
        self.assertEqual([sum(r[k] for r in detail) for k in (
            "Unique Post", "Unique Brand Mention", "Views Counted Once", "Engagement Counted Once",
        )], [3, 4, 600, 69])
        summary, audit = _rows(wb["Brand Summary"])[0], _rows(wb["Scan Log"])[0]
        self.assertEqual(list(summary)[2:-6], report.rules.names)
        self.assertEqual([summary[k] for k in ("Yamaha", "KTM", "Total Mentions", "Unique Matched Posts",
                                              "Total Views", "Total Engagement (Likes+Comments)", "Hit Rate")],
                         [2, 2, 4, 3, 600, 69, .75])
        self.assertEqual([audit[k] for k in ("Posts Scanned in Date Range", "Unique Matched Posts", "Matches", "Hit Rate")],
                         [4, 3, 4, .75])
        self.assertEqual(audit["Rule Version"], report.rules.version)

    def test_resume_collaboration_and_case_sensitive_ids(self):
        report = _report("A", "b", "a")
        post = {"caption": "MT–15 vs R2 #MT15", "post_type": "Reel", "pk": "123",
                "tagged_usernames": ["ktm_india"], "views": 50_000, "likes": 1000, "comments": 50}
        _batch(report, 0, [dict(post, shortcode="Xyz")], "PAUSED")
        _batch(report, 0, [dict(post, post_url=f"https://www.instagram.com/{seg}/Xyz/?igsh=1")
                           for seg in ("p", "reel", "reels")])
        _batch(report, 1, [dict(post, shortcode="Xyz", views=60_000)])
        report.reconcile()
        self.assertEqual([r["posts_scanned"] for r in report.audit], [1, 1, 0])
        kpis = _kpis(report)
        self.assertEqual(kpis["accounts_value"], "2 / 2")
        self.assertEqual([kpis[k] for k in ("matched_pairs", "matched_posts", "total_mentions",
                                           "hit_rate", "total_views", "total_engagement")],
                         [2, 1, 2, 100, 50_000, 1050])
        hits = filter_mentions(report.results, search="MT15", account="A", brand="Yamaha")
        self.assertEqual(len(hits), 1)
        self.assertIn("MT–15", hits[0]["observed"])
        self.assertIn("Hashtag", hits[0]["context"])
        self.assertIn("Caption", hits[0]["context"])
        self.assertIn("Conflicting metrics", hits[0]["review_flag"])
        self.assertEqual(filter_mentions(report.results, brand="KTM")[0]["context"], "Tagged")
        wb = self.export(report)
        summary = _rows(wb["Brand Summary"])
        self.assertEqual(len(summary), 2)
        self.assertTrue(all(r["Total Views"] == 50_000 and r["Total Mentions"] == 2 for r in summary))
        self.assertEqual(_rows(wb["Scan Log"])[2]["Matches"], 0)
        detail = _rows(wb["Brand Mentions"])
        self.assertEqual(len(detail), 4)
        self.assertEqual([sum(r[k] for r in detail) for k in (
            "Unique Post", "Unique Brand Mention", "Views Counted Once", "Engagement Counted Once",
        )], [1, 2, 50_000, 1050])
        self.assertEqual(len(resolve_observations([
            {"username": "A", "media_id": 123}, {"username": "a", "pk": "123_456", "shortcode": "Xyz"},
            {"username": "a", "post_url": "/reel/xyz/"},
        ])), 2)
        anonymous = [{"caption": "same"}, {"caption": "same"}]
        ids = [p["post_id"] for p in resolve_observations(anonymous)]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(ids, [post_id(p) for p in anonymous])

    def test_unavailable_hidden_cached_and_nonvideo_metrics(self):
        report = _report("creator", "failed", "unrelated")
        (self.folder / "creator.json").write_text(json.dumps({
            "cache_version": 2, "posts": [
                {"shortcode": "A", "likes": 888, "comments": 4, "views": 900, "reposts": 9},
                {"shortcode": "B", "likes": 10, "comments": 6},
            ],
        }), encoding="utf-8")
        _batch(report, 0, [
            {"shortcode": "A", "post_type": "Reel", "caption": "MT15", "likes_hidden": True, "reposts": 0},
            {"shortcode": "B", "post_type": "Post", "caption": "R2", "comments": 0},
            {"shortcode": "C", "post_type": "Video", "caption": "KTM"},
        ], cache=self.folder)
        _batch(report, 1, [], "FAILED - Private Account")
        _batch(report, 2, [{"shortcode": "D", "caption": "Just a weekend ride"}])
        self.assertEqual(_kpis(report)["total_engagement"], 14)
        self.assertEqual(_kpis(report)["total_views"], 900)
        self.assertEqual(len(summarize_brand_matrix(report.results, report.audit, report.rules.names, matches_only=True)), 1)
        wb = self.export(report)
        first, second, third = _rows(wb["Brand Mentions"])
        self.assertEqual((first["Likes"], first["Reposts"], first["Views"]), ("Hidden by author", 0, 900))
        self.assertEqual((second["Likes"], second["Comments"], second["Views"]), (10, 0, "N/A - non-video post"))
        self.assertIn("Ambiguous", second["Review Flag"])
        self.assertEqual(third["Views"], "Unavailable in Instagram response")
        summary = _rows(wb["Brand Summary"])
        self.assertEqual([s["Total Mentions"] for s in summary], [3, 0, 0])
        self.assertEqual(summary[0]["Total Engagement (Likes+Comments)"], 14)
        self.assertEqual(summary[0]["Total Views"], 900)
        self.assertIn("Hidden likes", summary[0]["Metric Notes"])
        self.assertEqual(_rows(wb["Scan Log"])[1]["Status"], "FAILED - Private Account")
        self.assertIsNone(summary[1]["Hit Rate"])
        self.assertEqual(summary[2]["Hit Rate"], 0)
        self.assertIsNone(compute_kpis(report.audit, report.audit, report.results, 0, "", 500, False)["hit_rate"])

    def test_literal_excel_text_fresh_names_and_safe_links(self):
        creator = "=2+2"
        frame = pd.DataFrame([{"Panel": "=9+9", "Brand": "#N/A", "Source Date": date(2026, 1, 15)}])
        result = {
            "username": "creator", "original_row": 0, "account_label": creator,
            "post_url": "https://www.instagram.com/p/AaB/?test=1",
            "account_url": "https://www.instagram.com.evil.example/creator/",
            "post_type": "Reel", "caption": "=MT–15 vs Duke 200", "publish_date": "2026-01-15",
            "brand_matches": [{"brand_name": "=Brand", "brand_id": "b", "matched_terms": ["=MT15"]}],
        }
        paths = [save_results([result], frame, str(self.folder / "input.xlsx"), [], ["=Brand"]) for _ in range(2)]
        self.assertNotEqual(*paths)
        wb = load_workbook(paths[0], data_only=False)
        self.addCleanup(wb.close)
        ws = wb["Brand Mentions"]
        row = {k.value: v for k, v in zip(ws[1], ws[2])}
        for key, expected in [
            ("Account Name / Input", creator), ("Panel", "=9+9"), ("Caption", result["caption"]),
            ("Brand", "=Brand"), ("Source Brand", "#N/A"), ("Matched Terms", "=MT15"),
        ]:
            self.assertEqual((row[key].value, row[key].data_type), (expected, "s"))
        self.assertEqual(row["Source Date"].data_type, "d")
        self.assertEqual(row["Post Date"].value, "2026-01-15")
        self.assertEqual(row["Post URL"].hyperlink.target, result["post_url"])
        self.assertIsNone(row["Account URL"].hyperlink)
        self.assertEqual(wb["Brand Summary"].cell(1, 3).data_type, "s")
        self.assertEqual(wb["Brand Summary"].cell(2, 3).data_type, "n")
        self.assertFalse(any(c.data_type == "f" for sheet in wb for cells in sheet for c in cells))

    def test_cache_path_validation_and_selected_handles_only(self):
        for username in ("../other", "..", "", "x/y", r"..\auth", "C:auth", "NUL", "CON.test"):
            with self.subTest(username=username), self.assertRaises(ValueError):
                read_account_cache(self.folder, username)
        (self.folder / "creator.json").write_text('{"cache_version":1,"posts":[]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported cache version"):
            read_account_cache(self.folder, "creator")
        original = Path.open
        opened = []
        def track(path, *args, **kwargs):
            opened.append(path.name)
            return original(path, *args, **kwargs)
        with patch.object(Path, "open", track):
            resolve_observations([{"username": "@Creator", "shortcode": "A"}], self.folder)
        self.assertEqual(opened, ["creator.json"])


if __name__ == "__main__":
    unittest.main()
