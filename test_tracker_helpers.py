import os
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

import pandas as pd
from openpyxl import Workbook, load_workbook

from app import App, DEFAULT_KEYWORDS, VIEW_AUDIT, VIEW_DETAILED, VIEW_SUMMARY
from brand_rules import new_group
from excel_handler import AmbiguousColumnError, load_excel, normalize_account, save_results
from instagram_api import estimate_timestamp_from_pk, is_ad_or_injected, normalize_media_item
from keyword_matcher import is_four_wheeler_only, match_keywords, match_post
from scraper import CACHE_VERSION, IgScraper
from ui_dialogs import ColumnMapperModal, DateRangePicker, SessionExpiredModal, date_presets
from ui_theme import compute_kpis, filter_audit_rows, filter_mentions, summarize_brand_matrix


def _test_app(case):
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    return App(check_session_on_start=False, base_dir=folder.name)


def _close_test_app(app):
    # Cancel pending Tk timers before the next test creates a fresh root window.
    for timer in app.tk.splitlist(app.tk.call("after", "info")):
        app.tk.call("after", "cancel", timer)
    app.destroy()


class KeywordMatcherTests(unittest.TestCase):
    def test_boundaries_and_case(self):
        self.assertEqual(match_keywords("Ride the HERO today", ["Hero"]), ["Hero"])
        self.assertEqual(match_keywords("superhero and heroic", ["Hero"]), [])
        self.assertEqual(match_keywords("Best TV show and heroes on #tvseries", ["Hero", "TVS"]), [])

    def test_hashtag_and_handle_compounds(self):
        text = "#YamahaR15 #RoyalEnfieldClassic350 #KTMIndia #BajajPulsar #HeroMotoCorp #TVSApache @yamahamotorindia @royalenfield @ktm_india"
        self.assertEqual(match_keywords(text, ["Yamaha", "Royal Enfield", "KTM India", "Bajaj", "Hero", "TVS"]),
                         ["Yamaha", "Royal Enfield", "KTM India", "Bajaj", "Hero", "TVS"])
        self.assertEqual(match_keywords("#TVSApache and #KTMIndia", ["TVS", "KTM India"]), ["TVS", "KTM India"])

    def test_lowercase_compounds_matched(self):
        text = (
            "Ride check @tvsmotorcompany @tvseurogrip @suzuki2wheelers "
            "@yamaharacingcomofficial @honda2wheelerin @bajajdominar "
            "#royalenfieldclassic350 #herobike @autoworldheromotorcorp"
        )
        matched = match_keywords(text, ["Yamaha", "Bajaj", "Hero", "Honda", "Royal Enfield", "Suzuki", "TVS"])
        self.assertEqual(matched, ["Yamaha", "Bajaj", "Hero", "Honda", "Royal Enfield", "Suzuki", "TVS"])

    def test_match_context(self):
        self.assertEqual(match_post({"caption": "#YamahaR15"}, ["Yamaha"]), (["Yamaha"], "Hashtag"))
        self.assertEqual(match_post({"caption": "Great ride", "tagged_usernames": ["ktm_india"]}, ["KTM India"]), (["KTM India"], "Mention"))

    def test_any_exclusion_suppresses_all_brands_independent_of_vehicle_filter(self):
        post = {"caption": "Yamaha vs Honda in a PAID Partnership"}
        for vehicle_filter in (True, False):
            self.assertEqual(
                match_post(post, ["Yamaha", "Honda"], vehicle_filter, ["giveaway", "paid partnership"]),
                ([], ""),
            )
        self.assertEqual(match_post(post, ["Yamaha", "Honda"], excluded_keywords=["honda"]), ([], ""))

    def test_exclusions_cover_hashtags_handles_and_tagged_collaborators(self):
        for post in (
            {"caption": "Yamaha vs #royalenfieldclassic350"},
            {"caption": "Yamaha with @royal_enfield"},
            {"caption": "Yamaha", "tagged_usernames": ["RoyalEnfield"]},
            {"caption": "Royal Enfield", "tagged_usernames": "yamahamotorindia"},
        ):
            with self.subTest(post=post):
                self.assertEqual(match_post(post, ["Yamaha"])[0], ["Yamaha"])
                self.assertEqual(match_post(post, ["Yamaha"], excluded_keywords=["Royal Enfield"]), ([], ""))

    def test_exclusions_respect_word_boundaries_and_preserve_context(self):
        post = {"caption": "A superhero on the road #YamahaR15"}
        for exclusions in ([], ["hero", "ad"]):
            self.assertEqual(match_post(post, ["Yamaha"], excluded_keywords=exclusions), (["Yamaha"], "Hashtag"))

    def test_exclusion_phrases_with_punctuation_and_spacing(self):
        for caption, exclusion in [("Yamaha ex-showroom", "ex-showroom"), ("Yamaha PAID\n partnership", "paid partnership")]:
            self.assertEqual(match_post({"caption": caption}, ["Yamaha"], excluded_keywords=[exclusion]), ([], ""))
        unrelated = {"caption": "Yamaha #paid ride, new #partnership"}
        self.assertEqual(match_post(unrelated, ["Yamaha"], excluded_keywords=["paid partnership"])[0], ["Yamaha"])

    def test_four_wheeler_posts_filtered_but_two_wheeler_posts_kept(self):
        self.assertEqual(match_post({"caption": "Maruti Suzuki Victoris #SUVComparison"}, ["Suzuki"]), ([], ""))
        self.assertEqual(match_post({"caption": "Maruti Suzuki Victoris unveiled today"}, ["Suzuki"]), ([], ""))
        self.assertEqual(match_post({"caption": "Suzuki Access scooter vs car, bike review"}, ["Suzuki"])[0], ["Suzuki"])
        self.assertEqual(
            match_post({"caption": "Hero Xtreme 160R 4V launched at Rs. 1.27 lakh (ex-showroom, Delhi)."}, ["Hero"])[0],
            ["Hero"],
        )
        self.assertEqual(
            match_post({"caption": "Royal Enfield Classic 650 priced at Rs. 4,25,589 (ex-showroom)."}, ["Royal Enfield"])[0],
            ["Royal Enfield"],
        )
        self.assertEqual(
            match_post({"caption": "New 2027 KTM 200 Duke launched at Rs. 2.07 lakh."}, ["KTM"])[0],
            ["KTM"],
        )
        self.assertTrue(is_four_wheeler_only("Hyundai Creta #CarReview #SUVDesign"))


class DateRangeTests(unittest.TestCase):
    def test_picker_apply_persists_immediately_and_cancel_keeps_saved_range(self):
        import json

        app = _test_app(self)
        self.addCleanup(_close_test_app, app)
        app.withdraw()
        path = os.path.join(app.base_dir, "config.json")
        expected = {"start": "2024-02-01", "end": "2024-02-29"}

        def apply(picker):
            picker._preset((date(2024, 2, 1), date(2024, 2, 29)))
            picker._apply()

        def cancel(picker):
            picker._preset((date(2024, 3, 1), date(2024, 3, 31)))
            picker.destroy()

        for action in (apply, cancel):
            with patch.object(app, "wait_window", side_effect=action):
                app._open_date_picker()
            self.assertEqual(app._date_bounds(), ("2024-02-01", "2024-02-29"))
            with open(path, encoding="utf-8") as settings:
                self.assertEqual(json.load(settings)["last_date_range"], expected)

    def test_typed_dates_saved_on_close_and_restored_as_iso(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            original = {
                "brand_groups_version": 1, "brand_groups": [new_group("Example")],
                "excluded_keywords": ["giveaway"], "two_wheeler_only": False,
                "custom_setting": {"keep": True},
            }
            with open(path, "w", encoding="utf-8") as settings:
                json.dump(original, settings)
            app = App(check_session_on_start=False, base_dir=tmp)
            try:
                app.withdraw()
                app.start_date.cget("textvariable").set("27/12/2024")
                app.end_date.cget("textvariable").set("04/01/2025")
            finally:
                _close_test_app(app)

            with open(path, encoding="utf-8") as settings:
                saved = json.load(settings)
            self.assertEqual(saved["last_date_range"], {"start": "2024-12-27", "end": "2025-01-04"})
            for key, value in original.items():
                self.assertEqual(saved[key], value)
            reopened = App(check_session_on_start=False, base_dir=tmp)
            try:
                reopened.withdraw()
                self.assertEqual((reopened.start_date.get(), reopened.end_date.get()), ("2024-12-27", "2025-01-04"))
            finally:
                _close_test_app(reopened)

    def test_invalid_or_reversed_edits_do_not_replace_last_valid_range(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            saved = {"start": "2024-02-01", "end": "2024-02-29"}
            with open(path, "w", encoding="utf-8") as settings:
                json.dump({"brand_groups_version": 1, "brand_groups": [], "last_date_range": saved}, settings)
            for invalid_start in ("2024-02-30", "2024-03-01"):
                with self.subTest(start=invalid_start):
                    app = App(check_session_on_start=False, base_dir=tmp)
                    try:
                        app.withdraw()
                        app.start_date.cget("textvariable").set(invalid_start)
                        with self.assertRaises(ValueError):
                            app._date_bounds()
                    finally:
                        _close_test_app(app)
                    with open(path, encoding="utf-8") as settings:
                        self.assertEqual(json.load(settings)["last_date_range"], saved)

    def test_inclusive_presets(self):
        today = date(2024, 3, 1)
        ranges = date_presets(today)
        self.assertEqual(ranges["Today"], (today, today))
        self.assertEqual(ranges["This month"], (today, today))
        self.assertEqual(ranges["Last month"], (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(ranges["Yesterday"], (date(2024, 2, 29),) * 2)
        self.assertEqual(ranges["This year"], (date(2024, 1, 1), today))
        for days in (7, 30, 90):
            start, end = ranges[f"Last {days} days"]
            self.assertEqual((end - start).days + 1, days)
            self.assertEqual(end, today)
        self.assertEqual(date_presets(date(2025, 1, 1))["Last month"], (date(2024, 12, 1), date(2024, 12, 31)))

    def test_picker_navigation_apply_cancel_and_typed_dates(self):
        app = _test_app(self)
        self.addCleanup(_close_test_app, app)
        app.withdraw()
        start = app.start_date.cget("textvariable")
        end = app.end_date.cget("textvariable")
        start.set("29/02/2024")
        end.set("2024-02-29")
        self.assertEqual(app._date_bounds(), ("2024-02-29", "2024-02-29"))
        self.assertIn("1 day ·", app.date_feedback.cget("text"))
        start.set("2024-03-01")
        with self.assertRaisesRegex(ValueError, "on or before"):
            app._date_bounds()
        start.set("2023-02-29")
        with self.assertRaisesRegex(ValueError, "Start Date"):
            app._date_bounds()
        self.assertIn("DD/MM/YYYY", app.date_feedback.cget("text"))

        def choose_dates(picker):
            picker._preset((date(2023, 12, 1), date(2023, 12, 31)))
            picker._move_month(1)
            picker.days[0].invoke()  # Monday 1 January 2024
            picker._move_month(1)
            picker.days[31].invoke()  # Thursday 29 February
            picker._apply()

        with patch.object(app, "wait_window", side_effect=choose_dates):
            app._open_date_picker()
        self.assertEqual(app._date_bounds(), ("2024-01-01", "2024-02-29"))
        picker = DateRangePicker(app, *app._selected_dates(), edit_end=True)
        self.assertEqual(picker.month, date(2024, 2, 1))
        picker._select(date(2023, 12, 15))
        self.assertEqual(picker.start, picker.end)
        picker.destroy()
        self.assertIsNone(picker.result)
        self.assertEqual(app._date_bounds(), ("2024-01-01", "2024-02-29"))


class ExcelInputTests(unittest.TestCase):
    def test_normalization_and_platform_filtering(self):
        self.assertEqual(normalize_account("https://www.instagram.com/91wheels/?hl=en"), ("91wheels", "https://www.instagram.com/91wheels/"))
        self.assertEqual(normalize_account("@Some.Handle")[0], "some.handle")
        self.assertEqual(normalize_account("fb.watch/abc")[1], "Facebook URL")
        self.assertEqual(normalize_account("https://example.com/name")[1], "Non-Instagram link")

    def test_excel_metadata_and_skips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "input.xlsx")
            wb = Workbook(); ws = wb.active
            ws.append(["Publication", "Link", "Platform"])
            ws.append(["Creator", "@creator", "Instagram"])
            ws.append(["Facebook", "https://facebook.com/page", "Instagram"])
            ws.append(["Other", "https://example.com/profile", "Instagram"])
            wb.save(path)
            accounts, df, meta = load_excel(path)
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["source"]["Publication"], "Creator")
            self.assertEqual(meta["skipped_facebook"], 1)
            self.assertEqual(meta["skipped_non_ig"], 1)

    def test_ambiguous_account_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ambiguous.xlsx")
            wb = Workbook(); ws = wb.active
            ws.append(["Instagram Link", "Creator Profile"])
            ws.append(["@creatorone", "@creatortwo"])
            wb.save(path)
            with self.assertRaises(AmbiguousColumnError): load_excel(path)

    def test_three_sheet_export_and_keyword_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "input.xlsx")
            wb = Workbook(); ws = wb.active
            ws.append(["Publication", "Link"]); ws.append(["Creator", "@creator"]); wb.save(path)
            accounts, df, meta = load_excel(path)
            result = {"username": "creator", "account_url": "https://www.instagram.com/creator/", "account_label": "Creator",
                      "post_url": "https://www.instagram.com/p/abc/", "publish_date": "2026-10-12", "post_type": "Reel",
                      "all_matched_keywords": ["Yamaha", "Bajaj"], "likes": 10, "comments": 2, "views": 100, "caption": "Yamaha vs Bajaj"}
            audit = [{"username": "creator", "url": "https://www.instagram.com/creator/", "input": "@creator", "account_label": "Creator", "status": "SUCCESS - 2 matches", "posts_scanned": 1, "matches": 2}]
            output = save_results([result], df, path, audit, ["Yamaha", "Bajaj"])
            report = load_workbook(output, read_only=True, data_only=True)
            self.assertEqual([s.title for s in report.worksheets], ["Brand Mentions", "Brand Summary", "Scan Log"])
            self.assertEqual(report["Brand Mentions"].max_row, 3)
            headers = [c.value for c in report["Brand Mentions"][1]]
            self.assertNotIn("Publication", headers)
            self.assertNotIn("Sr no", headers)
            self.assertIsNotNone(report["Brand Mentions"][2][9].value)
            self.assertEqual(report["Brand Summary"].cell(2, 3).value, 1)
            report.close()

    def test_export_backfills_metrics_from_cache_by_shortcode(self):
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "source.xlsx")
            cache = os.path.join(folder, "cache")
            os.makedirs(cache)
            wb = Workbook(); ws = wb.active
            ws.append(["Publication", "Link"]); ws.append(["Creator", "@creator"]); wb.save(source)
            _, df, _ = load_excel(source)
            with open(os.path.join(cache, "another_username.json"), "w", encoding="utf-8") as f:
                import json
                json.dump({"posts": [{"shortcode": "abc123", "likes": 12, "comments": 3, "views": 99, "reposts": 1}]}, f)
            res = {"username": "creator", "shortcode": "abc123", "post_url": "https://www.instagram.com/p/abc123/",
                   "publish_date": "2026-10-01", "post_type": "Reel", "all_matched_keywords": ["Yamaha"]}
            output = save_results([res], df, source, [], ["Yamaha"], cache)
            report = load_workbook(output, read_only=True, data_only=True)
            row = next(report["Brand Mentions"].iter_rows(min_row=2, values_only=True))
            self.assertEqual((row[9], row[10], row[11], row[12]), (12, 3, 99, 1))
            report.close()


class MetricNormalizationTests(unittest.TestCase):
    def test_graphql_nested_metrics(self):
        scraper = object.__new__(IgScraper)
        post = scraper._api_media_item({"code": "abc123", "taken_at": 1792800000, "media_type": 2,
                                        "edge_media_preview_like": {"count": 52},
                                        "edge_media_to_parent_comment": {"count": 7},
                                        "video_view_count": 900, "reshare_count": 3}, "creator")
        self.assertEqual((post["likes"], post["comments"], post["views"], post["reposts"]), (52, 7, 900, 3))

    def test_repost_vs_reshare_and_hidden_likes(self):
        item = {
            "code": "DgFDeaUIVl2",
            "pk": "4036647924986370422",
            "taken_at": 1795426187,
            "media_type": 2,
            "product_type": "clips",
            "user": {"username": "autocar_india", "pk": "100"},
            "coauthor_producers": [{"username": "sohamthakur95"}],
            "like_count": 3,
            "like_and_view_counts_disabled": True,
            "comment_count": 52,
            "play_count": 98000,
            "media_repost_count": 47,
            "reshare_count": 2373,
            "share_count_disabled": False,
        }
        norm = normalize_media_item(item, "autocar_india", target_user_id="100")
        self.assertIsNotNone(norm)
        self.assertIsNone(norm.likes)
        self.assertTrue(norm.likes_hidden)
        self.assertEqual(norm.comments, 52)
        self.assertEqual(norm.views, 98000)
        self.assertEqual(norm.reposts, 47)
        self.assertEqual(norm.shares, 2373)
        self.assertEqual(norm.post_type, "Reel")
        self.assertIn("sohamthakur95", norm.tagged_usernames)

    def test_carousel_usertags_collab_and_ad_rejection(self):
        ad_item = {"code": "AdPost1", "taken_at": 1795455832, "product_type": "ad", "user": {"username": "vittamfin"}}
        self.assertTrue(is_ad_or_injected(ad_item))
        self.assertIsNone(normalize_media_item(ad_item, "autocar_india"))

        foreign_item = {"code": "Foreign1", "taken_at": 1795455832, "user": {"username": "scoopwhoop"}, "like_count": 10}
        self.assertIsNone(normalize_media_item(foreign_item, "fakirariders"))

        collab_carousel = {
            "code": "Df7LvWTEx3D",
            "taken_at": 1795094741,
            "media_type": 8,
            "product_type": "carousel_container",
            "user": {"username": "cardekhoindia"},
            "coauthor_producers": [{"username": "bikedekho"}],
            "usertags": {"in": [{"user": {"username": "bikedekho"}}]},
            "carousel_media": [
                {"usertags": {"in": [{"user": {"username": "yamahamotorindia"}}]}},
            ],
            "like_count": 1070,
            "comment_count": 3,
            "media_repost_count": None,
            "share_count_disabled": False,
            "timeline_pinned_user_ids": ["999999"],
        }
        norm = normalize_media_item(collab_carousel, "bikedekho", target_user_id="2217443326")
        self.assertIsNotNone(norm)
        self.assertEqual(norm.post_type, "Carousel")
        self.assertEqual(norm.reposts, 0)
        self.assertFalse(norm.pinned)
        self.assertEqual(norm.tagged_usernames, ["yamahamotorindia"])

    def test_snowflake_timestamp_and_v2_cache_contract(self):
        est = estimate_timestamp_from_pk("4040968653515420656_2217443326")
        self.assertLess(abs(est - 1795941005), 120)
        self.assertEqual(CACHE_VERSION, 2)

    def test_hidden_likes_export_label(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "input.xlsx")
            wb = Workbook(); ws = wb.active
            ws.append(["Publication", "Link"]); ws.append(["Creator", "@creator"]); wb.save(path)
            _, df, _ = load_excel(path)
            res = {
                "username": "creator", "account_url": "https://www.instagram.com/creator/", "account_label": "Creator",
                "post_url": "https://www.instagram.com/reel/xyz/", "publish_date": "2026-11-24", "post_type": "Reel",
                "all_matched_keywords": ["Yamaha"], "likes": None, "likes_hidden": True,
                "comments": 5, "views": 1200, "reposts": 0, "caption": "Yamaha R15",
            }
            out = save_results([res], df, path, [], ["Yamaha"])
            report = load_workbook(out, read_only=True, data_only=True)
            row = next(report["Brand Mentions"].iter_rows(min_row=2, values_only=True))
            self.assertEqual((row[9], row[10], row[11], row[12]), ("Hidden by author", 5, 1200, 0))
            report.close()


class UIHelpersAndWorkspaceTests(unittest.TestCase):
    def test_coffee_button_opens_only_on_click_and_handles_browser_failure(self):
        url = "https://buymeacoffee.com/nsedie"
        with patch("app.webbrowser.open", return_value=True) as launch, patch("app.messagebox.showwarning") as warn:
            app = _test_app(self)
            self.addCleanup(_close_test_app, app)
            app.withdraw()
            launch.assert_not_called()
            app.coffee_btn.invoke()
            launch.assert_called_once_with(url)
            warn.assert_not_called()
            launch.side_effect = [False, OSError("No browser")]
            for _ in range(2):
                app.coffee_btn.invoke()
                warn.assert_called_once()
                self.assertIn(url, warn.call_args.args[1])
                warn.reset_mock()

    def test_saved_exclusions_in_scan_export_and_loaded_results(self):
        app = _test_app(self)
        self.addCleanup(_close_test_app, app)
        app.withdraw()
        with tempfile.TemporaryDirectory() as tmp:
            app.base_dir = app.session_dir = tmp
            self.assertEqual(app._load_config()["excluded_keywords"], [])
            self.assertTrue(app._save_config({**app.config, "brand_groups": [new_group("Yamaha"), new_group("Honda")]}))
            app._reset_keywords(excluded=True)
            app.excluded_entry.insert(0, " giveaway, GIVEAWAY, paid partnership, ")
            app._add_keywords(excluded=True)
            self.assertEqual(app._load_config()["excluded_keywords"], ["giveaway", "paid partnership"])
            self.assertEqual(app._load_config()["tracked_keywords"], ["Yamaha", "Honda"])
            source = os.path.join(tmp, "accounts.xlsx")
            pd.DataFrame([{"Publication": "Creator", "Link": "@creator"}]).to_excel(source, index=False)
            with patch("app.filedialog.askopenfilename", return_value=source):
                app._on_upload()
            app.is_logged_in = True
            app.start_date.cget("textvariable").set("01/02/2024")
            app.end_date.cget("textvariable").set("29/02/2024")
            posts = [
                {"shortcode": "A", "caption": "Yamaha #giveaway"},
                {"shortcode": "B", "caption": "Honda and Yamaha", "tagged_usernames": ["paid_partnership"]},
                {"shortcode": "C", "caption": "Honda ride"},
                {"shortcode": "D", "caption": "Unrelated content"},
            ]
            with patch("app.IgScraper") as scraper, patch("app.threading.Thread") as thread, patch("app.time.sleep"):
                scanner = scraper.return_value
                scanner.check_login.return_value = (True, "tester")
                scanner.scan_profile.return_value = {"posts": posts, "posts_scanned": len(posts), "status": "SUCCESS"}
                app._start_scan()
                self.assertEqual(app.excluded_entry.cget("state"), "disabled")
                worker = thread.call_args.kwargs
                worker["target"](*worker["args"], **worker["kwargs"])
                self.assertEqual(scanner.scan_profile.call_args.args[:3], ("creator", "2024-02-01", "2024-02-29"))
                app._check_queue()
            self.assertEqual(app.excluded_entry.cget("state"), "normal")
            self.assertEqual([post["shortcode"] for post in app.results], ["C"])
            self.assertEqual(app.scan_log[0]["matches"], 1)
            self.assertEqual(app.scan_log[0]["posts_scanned"], 4)
            self.assertEqual(app.kpi_widgets["mentions"]["value"].cget("text"), "1")
            with patch("app.messagebox.showinfo"), patch("app.messagebox.showerror") as error:
                app._on_export()
                error.assert_not_called()
            report = next(name for name in os.listdir(tmp) if name.startswith("IG_Brand_Mentions_"))
            sheets = pd.read_excel(os.path.join(tmp, report), sheet_name=None)
            self.assertEqual(sheets["Brand Mentions"]["Caption"].tolist(), ["Honda ride"])
            self.assertEqual(sheets["Brand Summary"]["Total Mentions"].tolist(), [1])
            self.assertEqual(sheets["Scan Log"]["Matches"].tolist(), [1])

            # The previously excluded posts remain available without another scan.
            app._remove_keyword_value("paid partnership", excluded=True)
            self.assertEqual(len(app.tree.get_children()), 3)
            self.assertEqual(app.scan_log[0]["status"], "SUCCESS - 3 matches")
            app._reset_keywords(excluded=True)
            self.assertEqual(app.scan_log[0]["matches"], 4)
            self.assertEqual(app._load_config()["excluded_keywords"], [])
            app._set_keywords(["Yamaha", "Honda"], excluded=True)
            self.assertEqual(app.results, [])
            self.assertEqual(app.scan_log[0]["matches"], 0)
            with patch("app.filedialog.askopenfilename", return_value=source):
                app._on_upload()
            app._reset_keywords(excluded=True)
            self.assertEqual(app.results, [])

    def test_two_wheeler_filter_toggle_flag(self):
        car_post = {"caption": "Maruti Suzuki Victoris #SUVComparison"}
        self.assertEqual(match_post(car_post, ["Suzuki"], ignore_four_wheeler=True), ([], ""))
        self.assertEqual(match_post(car_post, ["Suzuki"], ignore_four_wheeler=False), (["Suzuki"], "Caption"))

    def test_kpi_summary_matrix_and_filters(self):
        accounts = [
            {"original_row": 0, "username": "91wheels", "input": "@91wheels", "url": "https://www.instagram.com/91wheels/"},
            {"original_row": 1, "username": "powerdrift", "input": "@powerdrift", "url": "https://www.instagram.com/powerdrift/"},
        ]
        scan_log = [
            {"username": "91wheels", "account_label": "91Wheels", "status": "SUCCESS - 2 matches", "posts_scanned": 50, "matches": 2, "url": "https://www.instagram.com/91wheels/"},
            {"username": "powerdrift", "account_label": "PowerDrift", "status": "PENDING", "posts_scanned": 0, "matches": 0, "url": "https://www.instagram.com/powerdrift/"},
            {"username": None, "input": "https://facebook.com/bike", "status": "SKIPPED - Facebook URL", "posts_scanned": 0, "matches": 0, "error": "Facebook URL"},
        ]
        results = [
            {
                "username": "91wheels",
                "account_label": "91Wheels",
                "post_type": "Reel",
                "publish_date": "2026-11-24",
                "likes": 1200,
                "comments": 45,
                "views": 40000,
                "followers": 684000,
                "all_matched_keywords": ["Yamaha", "TVS"],
                "match_context": "Caption",
                "caption": "Yamaha R15 vs TVS Apache RR310",
                "post_url": "https://www.instagram.com/reel/xyz/",
            }
        ]
        kpis = compute_kpis(accounts, scan_log, results, elapsed_seconds=65, speed="Balanced", max_posts=500, is_scraping=True)
        self.assertEqual(kpis["accounts_value"], "1 / 2")
        self.assertEqual(kpis["posts_value"], "50")
        self.assertEqual(kpis["mentions_value"], "2")
        self.assertEqual(kpis["runtime_value"], "01m 05s")

        self.assertEqual(len(filter_mentions(results, brand="Yamaha")), 1)
        self.assertEqual(len(filter_mentions(results, search="Apache")), 2)
        self.assertEqual(len(filter_audit_rows(scan_log, matches_only=True)), 1)

        matrix = summarize_brand_matrix(results, scan_log, ["Yamaha", "TVS"], matches_only=True)
        self.assertEqual(len(matrix), 1)
        self.assertEqual(matrix[0]["counts"]["Yamaha"], 1)
        self.assertEqual(matrix[0]["counts"]["TVS"], 1)
        self.assertEqual(matrix[0]["total_engagement"], 1245)

    def test_redesigned_app_smoke_lifecycle(self):
        app = _test_app(self)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                app.base_dir = tmp
                app.withdraw()
                app.update_idletasks()
                self.assertIsNotNone(app.brand_logo_image)

                # The flat positive input was retired. Add and remove whole groups instead.
                groups = [*app.config["brand_groups"], new_group("Aprilia"), new_group("Ducati")]
                self.assertTrue(app._save_config({**app.config, "brand_groups": groups}))
                self.assertIn("Aprilia", app._report_names())
                groups = [g for g in groups if g["name"] != "Aprilia"]
                self.assertTrue(app._save_config({**app.config, "brand_groups": groups}))
                self.assertNotIn("Aprilia", app._report_names())

                # Load mock workbook state and test all 3 workspace views + filters
                app.accounts = [{"original_row": 0, "username": "91wheels", "input": "@91wheels", "url": "https://www.instagram.com/91wheels/", "source": {"Publication": "91Wheels"}}]
                app.original_df = pd.DataFrame([{"Publication": "91Wheels", "Link": "@91wheels"}])
                app.original_path = os.path.join(tmp, "creators.xlsx")
                app.report.audit = [{"original_row": 0, "username": "91wheels", "account_label": "91Wheels", "input": "@91wheels", "url": "https://www.instagram.com/91wheels/", "status": "SUCCESS - 1 matches", "posts_scanned": 40, "matches": 1, "error": ""}]
                app.report.results = [{"username": "91wheels", "account_label": "91Wheels", "post_type": "Reel", "publish_date": "2026-11-24", "likes": 100, "comments": 10, "views": 5000, "followers": 90000, "all_matched_keywords": ["Yamaha"], "match_context": "Caption", "caption": "Yamaha R15 review", "post_url": "https://www.instagram.com/reel/test/"}]
                app._refresh_filter_options()
                app._refresh_kpis()
                app._sync_action_controls()
                app._sync_workspace_view()

                self.assertEqual(len(app.tree.get_children()), 1)
                app._on_view_change(VIEW_SUMMARY)
                self.assertEqual(len(app.tree.get_children()), 1)
                app._on_view_change(VIEW_AUDIT)
                self.assertEqual(len(app.tree.get_children()), 1)
                app._on_view_change(VIEW_DETAILED)

                app.search_var.set("NoMatchText")
                self.assertEqual(len(app.tree.get_children()), 0)
                app.search_var.set("")
                self.assertEqual(len(app.tree.get_children()), 1)

                # Terminal collapse & expand + modal instantiation
                initial = app.terminal_expanded
                app._toggle_terminal()
                self.assertNotEqual(initial, app.terminal_expanded)
                app._toggle_terminal()
                self.assertEqual(initial, app.terminal_expanded)

                modal = ColumnMapperModal(app, "creators.xlsx", ["Instagram Link", "Handle"], {"Instagram Link": "@91wheels"})
                modal._on_apply()
                self.assertEqual(modal.result, "Instagram Link")

                exp_modal = SessionExpiredModal(app, 1, 2, 1)
                exp_modal._on_relogin()
                self.assertEqual(exp_modal.action, "relogin")
                self.assertIn("Yamaha", DEFAULT_KEYWORDS)
        finally:
            _close_test_app(app)


if __name__ == "__main__":
    unittest.main()
