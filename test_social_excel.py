"""Offline profile routing and cross-platform workbook regressions."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook, load_workbook

from brand_rules import default_groups
from excel_handler import AmbiguousColumnError, load_excel, normalize_account, save_results
from scan_report import Report, Rules, input_rows, prepare_batch
from social_urls import (
    canonical_facebook_post_url, facebook_post_id, facebook_profile_url, normalize_facebook_account,
    valid_facebook_url, valid_social_url,
)


class SocialURLTests(unittest.TestCase):
    def test_page_tabs_legacy_urls_and_titled_posts(self):
        base = "https://www.facebook.com"
        for tab in ("posts", "photos", "videos", "reels", "about"):
            url = f"{base}/AutocarIndiaMag/{tab}/?ref=page_internal"
            with self.subTest(tab=tab):
                self.assertEqual(normalize_facebook_account(url), ("autocarindiamag", f"{base}/autocarindiamag/"))
                self.assertTrue(valid_facebook_url(url))
                self.assertEqual(facebook_post_id(url), "")
        for path in ("pages/Autocar-India/123456/", "p/Autocar-India-123456/", "p/Autocar-India-123456/posts/"):
            with self.subTest(path=path):
                self.assertEqual(normalize_facebook_account(f"{base}/{path}"), ("123456", f"{base}/profile.php?id=123456"))
        route = "/autocarindiamag/posts/example-slug/pfbidABC/"
        self.assertEqual(canonical_facebook_post_url(route + "?ref=feed"), base + route)
        self.assertEqual(facebook_post_id(route), "fb:pfbidABC")
        self.assertTrue(valid_facebook_url(base + route))
        for path in (route, "/autocarindiamag/posts/pfbidABC/", "/autocarindiamag/videos/123/",
                     "/autocarindiamag/reels/123/", "/autocarindiamag/photos/a.1/123/"):
            self.assertIsNone(normalize_facebook_account(base + path)[0])
        self.assertFalse(valid_social_url("https://facebook.com.evil.example" + route))
        self.assertEqual(facebook_post_id("/autocarindiamag/posts/123/comments/"), "")

    def test_facebook_profiles_and_pages(self):
        for raw in ("@News.Page", "fb.com/News.Page", "https://m.facebook.com/news.page/?ref=foo",
                    "www.facebook.com/NEWS.PAGE"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_facebook_account(raw), ("news.page", "https://www.facebook.com/news.page/"))
        for raw in ("12345678", 12345678, "https://facebook.com/12345678/",
                    "https://www.facebook.com/profile.php?id=12345678&ref=foo",
                    "https://facebook.com/people/A-Name/12345678/"):
            with self.subTest(raw=raw):
                name, link = normalize_facebook_account(raw)
                self.assertEqual(name, "12345678")
                self.assertEqual(link, "https://www.facebook.com/profile.php?id=12345678")
                self.assertTrue(valid_facebook_url(link))
                self.assertEqual(facebook_profile_url(name), link)
                self.assertEqual(facebook_post_id(link), "")
        self.assertEqual(normalize_account("https://instagram.com/Name/reels/")[0], "name")
        self.assertIsNone(normalize_account("https://instagram.com/Name/p/abcdef/")[0])

    def test_facebook_media_id_and_cleanup(self):
        for path in ("/News.Page/posts/123/", "/News.Page/videos/123/", "/News.Page/videos/my-video/123/",
                     "/reel/123/", "/watch/?v=123", "/video.php?v=123", "/photo.php?fbid=123",
                     "/photo/?fbid=123", "/News.Page/photos/a.444/123/", "/permalink.php?story_fbid=123&id=42",
                     "/story.php?story_fbid=123&id=42", "/profile.php?id=42&story_fbid=123"):
            with self.subTest(path=path):
                raw = "https://m.facebook.com" + path + ("&" if "?" in path else "?") + "tracking=ignored"
                self.assertEqual(facebook_post_id(path), "fb:123")
                self.assertEqual(facebook_post_id(raw), "fb:123")
                self.assertTrue(valid_social_url(raw))
                self.assertIsNone(normalize_facebook_account(raw)[0])
                canonical = canonical_facebook_post_url(raw)
                self.assertTrue(canonical.startswith("https://www.facebook.com/"))
                self.assertNotIn("tracking", canonical)
                self.assertEqual(facebook_post_id(canonical), "fb:123")
        self.assertEqual(facebook_post_id("/page/posts/pfbidAbC/"), "fb:pfbidAbC")
        self.assertNotEqual(facebook_post_id("/page/posts/pfbidABC"), facebook_post_id("/page/posts/pfbidabc"))

    def test_reject_offsite_redirects_malformed_and_non_profile_routes(self):
        for url in (
            "https://facebook.com.evil.example/page", "https://evil.example/facebook.com/news",
            "https://user@facebook.com/page", "https://facebook.com@evil.example/page",
            "https://facebook.com:1234/name", "javascript:alert(1)", "https://facebook.com/sharer.php?u=evil",
            "https://facebook.com/login", "https://facebook.com/groups/name/", "https://facebook.com/share/p/123",
            "https://facebook.com/l.php?u=https://evil.example", "https://facebook.com/profile.php?id=1&id=2",
            "https://facebook.com/story.php?story_fbid=123&story_fbid=42", "https://facebook.com/../name",
            "https://facebook.com/people/%2e%2e/12", "https://facebook.com/name\\posts\\1", "fb.watch/unresolved",
        ):
            with self.subTest(url=url):
                self.assertFalse(valid_social_url(url))
                self.assertEqual(facebook_post_id(url), "")
                self.assertIsNone(normalize_facebook_account(url)[0])
        self.assertFalse(valid_social_url("/page/posts/123"))
        self.assertTrue(valid_social_url("https://www.instagram.com/reel/AbC/?test=1"))
        self.assertFalse(valid_social_url("https://instagram.com.evil.example/p/AbC/"))


def rows(sheet):
    header, *records = sheet.values
    return [dict(zip(header, record)) for record in records]


class SocialWorkbookTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "input.xlsx"

    def workbook(self, table):
        workbook = Workbook()
        for row in table:
            workbook.active.append(row)
        workbook.save(self.path)
        workbook.close()
        return load_excel(self.path)

    def test_native_hyperlink_labels_without_following_links_or_formulas(self):
        book = Workbook()
        sheet = book.active
        sheet.append(["Publication", "Instagram", "Facebook"])
        sheet.append(["Auto", "IG page", "Autocar India"])
        sheet["B2"].hyperlink = "https://www.instagram.com/auto_india/"
        sheet["C2"].hyperlink = "https://www.facebook.com/AutocarIndiaMag/videos/"
        sheet.append(["Legacy", None, "label"])
        sheet["C3"].hyperlink = "https://www.facebook.com/pages/Autocar-India/123456/"
        sheet.append(["External", None, "slug"])
        sheet["C4"].hyperlink = "https://facebook.com.evil.example/slug/"
        sheet.append(["Post", None, "post"])
        sheet["C5"].hyperlink = "https://www.facebook.com/autocarindiamag/posts/example-slug/pfbidABC/"
        sheet.append(["Formula", None, '=HYPERLINK("https://www.facebook.com/example/", "Untrusted")'])
        sheet.append(["Wrong platform", None, "label"])
        sheet["C7"].hyperlink = "https://instagram.com/creator/"
        sheet.append(["Local file", None, "file"])
        sheet["C8"].hyperlink = "file:///C:/local.xlsx"
        book.save(self.path)
        book.close()
        original = self.path.read_bytes()
        accounts, frame, meta = load_excel(self.path)
        self.assertEqual([(r["platform"], r["username"]) for r in accounts], [
            ("Instagram", "auto_india"), ("Facebook", "autocarindiamag"), ("Facebook", "123456"),
        ])
        self.assertEqual(frame.loc[0, "Facebook"], "Autocar India")
        self.assertEqual(accounts[1]["input"], "Autocar India")
        self.assertEqual(accounts[1]["source"]["Facebook"], "Autocar India")
        self.assertEqual(accounts[1]["url"], "https://www.facebook.com/autocarindiamag/")
        self.assertEqual(meta["skipped_count"], 5)
        errors = [r["error"] for r in meta["audit"] if not r["username"]]
        for error, part in zip(errors, ("Unsupported hyperlink", "Not a Facebook page", "Formula cell",
                                       "Instagram URL in Facebook field", "Unsupported hyperlink")):
            self.assertIn(part, error)
        self.assertEqual(self.path.read_bytes(), original)

    def test_mixed_url_and_platform_routing(self):
        accounts, _, meta = self.workbook([
            ["Publication", "Link", "Platform"],
            ["Creator", "@Creator", ""],
            ["Creator", "https://facebook.com/Creator", ""],
            ["Channel", "Same.Page", "FB"],
            ["News", "instagram.com/News", "IG"],
            ["Profile", "10001234567890123", "Facebook"],
            ["Bad platform", "Other", "TikTok"],
            ["Mismatch", "https://www.facebook.com/wrong/", "Instagram"],
            ["Personal post", "https://facebook.com/name/posts/123", ""],
            ["Wrong domain", "https://facebook.com.evil.example/page", "Facebook"],
            ["Unknown", "https://example.com/profile", ""],
        ])
        self.assertEqual([(a["platform"], a["username"]) for a in accounts], [
            ("Instagram", "creator"), ("Facebook", "creator"), ("Facebook", "same.page"),
            ("Instagram", "news"), ("Facebook", "10001234567890123"),
        ])
        self.assertEqual((meta["instagram_count"], meta["facebook_count"], meta["skipped_count"]), (2, 3, 5))
        self.assertTrue(all(r["status"].startswith("SKIPPED") and r["error"] for r in meta["audit"][5:]))
        self.assertEqual(meta["account_columns"], ["Link"])

    def test_dedicated_columns_and_missing_alternative(self):
        accounts, _, meta = self.workbook([
            ["Publication", "IG Username", "Facebook Page URL", "Facebook Followers"],
            ["Both", "@same", "https://www.facebook.com/same/", 2000],
            ["IG only", "@first", None, None],
            ["FB only", None, "second-page", 1000],
            ["Wrong", "https://facebook.com/wrong", "instagram.com/notfb", None],
            ["No profiles", None, None, None],
        ])
        self.assertEqual(meta["account_columns"], ["IG Username", "Facebook Page URL"])
        self.assertEqual([(a["original_row"], a["platform"], a["username"]) for a in accounts], [
            (0, "Instagram", "same"), (0, "Facebook", "same"), (1, "Instagram", "first"),
            (2, "Facebook", "second-page"),
        ])
        self.assertEqual(len(meta["audit"]), 7)
        self.assertEqual(meta["skipped_count"], 3)
        self.assertEqual(accounts[0]["source"], accounts[1]["source"])
        self.assertNotEqual(accounts[0]["source_column"], accounts[1]["source_column"])

    def test_same_platform_conflict_still_requests_mapping(self):
        with self.assertRaises(AmbiguousColumnError) as caught:
            self.workbook([["Facebook Link", "FB Profile"], ["@one", "@two"]])
        self.assertEqual(caught.exception.columns, ["Facebook Link", "FB Profile"])
        selected, _, _ = load_excel(self.path, "FB Profile")
        self.assertEqual([(r["username"], r["platform"]) for r in selected], [("two", "Facebook")])

    def test_mobile_links_without_a_platform_column(self):
        accounts, _, meta = self.workbook([
            ["Link"],
            ["https://m.instagram.com/DEMO/?source=profile"],
            ["https://m.facebook.com/DEMO/?ref=feed"],
            ["https://mbasic.facebook.com/profile.php?id=123456789"],
            ["https://m.facebook.com/people/Example-Name/123456789/"],
            ["https://m.facebook.com/demo/videos/12345"],
        ])
        self.assertEqual([(a["platform"], a["username"]) for a in accounts], [
            ("Instagram", "demo"), ("Facebook", "demo"), ("Facebook", "123456789"), ("Facebook", "123456789"),
        ])
        self.assertEqual(accounts[2]["url"], accounts[3]["url"])
        self.assertTrue(input_rows(meta["audit"])[3]["duplicate"])
        self.assertIn("Not a Facebook page", meta["audit"][4]["error"])

    def test_single_platform_upload_exports_platform_and_unavailable_values(self):
        for network in ("Instagram", "Facebook"):
            with self.subTest(network=network):
                _, frame, meta = self.workbook([["Platform", "Username"], [network, "creator"]])
                report = Report(input_rows(meta["audit"]))
                rules = Rules({"brand_groups": default_groups(), "excluded_keywords": [], "two_wheeler_only": True})
                report.bind(rules, "2026-01-01", "2026-01-31")
                link = ("https://m.facebook.com/reel/42/" if network == "Facebook"
                        else "https://m.instagram.com/reel/42/")
                scanned = {"status": "SUCCESS", "posts": [{"caption": "MT15", "post_url": link, "post_type": "Reel"}]}
                report.accept(prepare_batch(report.audit[0], scanned, [], rules, None))
                path = save_results(report.results, frame, str(self.path), report.audit, rules.names)
                book = load_workbook(path)
                self.addCleanup(book.close)
                for sheet in book:
                    self.assertEqual(rows(sheet)[0]["Platform"], network)
                detail = book["Brand Mentions"]
                post_column = next(c.column for c in detail[1] if c.value == "Post URL")
                self.assertEqual(detail.cell(2, post_column).hyperlink.target, link)
                self.assertEqual(rows(book["Brand Mentions"])[0]["Views"], f"Unavailable in {network} response")
                engagement = ("Total Engagement (Likes/Reactions+Comments)" if network == "Facebook"
                              else "Total Engagement (Likes+Comments)")
                self.assertIsNone(rows(book["Brand Summary"])[0][engagement])

    def test_platform_specific_summary_metrics_and_safe_links(self):
        _, frame, meta = self.workbook([
            ["Publication", "Instagram", "Facebook", "Panel"],
            ["Rides", "@same", "@same", "A"],
            ["Second", None, "unknown", "B"],
        ])
        report = Report(input_rows(meta["audit"]))
        rules = Rules({"brand_groups": default_groups(), "excluded_keywords": [], "two_wheeler_only": True})
        report.bind(rules, "2026-01-01", "2026-01-31")
        posts = [
            [{"caption": "MT15", "shortcode": "123", "post_url": "https://www.instagram.com/p/123/",
              "likes": 10, "comments": 2, "reposts": 1, "views": 100}],
            [{"caption": "Yamaha vs Hero", "post_url": "https://www.facebook.com/same/posts/123/",
              "likes": 25, "comments": 5, "shares": 7, "views": 140},
             {"caption": "Weekend ride", "post_url": "https://www.facebook.com/same/posts/124/"}],
            [{"caption": "Honda", "post_url": "https://facebook.com.evil.example/unknown/posts/5",
              "likes": 0, "comments": 0, "shares": 0}],
        ]
        for item, records in zip(report.audit, posts):
            report.accept(prepare_batch(item, {"status": "SUCCESS", "posts": records}, [], rules, None))
        report = report.reclassified(rules)
        self.assertEqual(report.totals(), (3, 4))
        path = save_results(report.results, frame, str(self.path), report.audit, rules.names)
        book = load_workbook(path)
        self.addCleanup(book.close)
        detail, summary, audit = [rows(sheet) for sheet in book]
        for table in (detail, summary, audit):
            self.assertEqual([r["Platform"] for r in table if r["Username"] == "same"][:2], ["Instagram", "Facebook"])
        self.assertEqual([r["Post ID"] for r in detail[:3]], ["sc:123", "fb:123", "fb:123"])
        self.assertEqual([(r["Likes"], r["Reactions"], r["Reposts"], r["Shares"]) for r in detail], [
            (10, None, 1, None), (None, 25, None, 7), (None, 25, None, 7), (None, 0, None, 0),
        ])
        self.assertEqual([r["Panel"] for r in detail], ["A", "A", "A", "B"])
        self.assertEqual(sum(r["Engagement Counted Once"] for r in detail), 42)
        self.assertEqual(sum(r["Shares Counted Once"] or 0 for r in detail), 7)
        self.assertEqual([r["Total Engagement (Likes/Reactions+Comments)"] for r in summary], [12, 30, 0])
        self.assertEqual([r["Total Reactions"] for r in summary], [None, 25, 0])
        self.assertEqual([r["Total Shares"] for r in summary], [None, 7, 0])
        self.assertEqual([r["Hit Rate"] for r in summary], [1, 0.5, 1])
        self.assertEqual([r["Matches"] for r in audit], [1, 2, 1])
        self.assertEqual([r["Source Column"] for r in audit], ["Instagram", "Facebook", "Facebook"])
        sheet = book["Brand Mentions"]
        self.assertEqual(sheet["B1"].value, "Platform")
        self.assertEqual(sheet.freeze_panes, "C2")
        self.assertEqual(sheet["J3"].hyperlink.target, posts[1][0]["post_url"])
        self.assertEqual(sheet["D3"].hyperlink.target, "https://www.facebook.com/same/")
        self.assertIsNone(sheet["J5"].hyperlink)
        self.assertNotEqual(Path(path), self.path)
