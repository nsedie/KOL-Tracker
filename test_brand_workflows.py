"""Exercise the real application queue, filters, rule changes and Excel writer offline."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from openpyxl import load_workbook

from app import App, VIEW_AUDIT, VIEW_DETAILED, VIEW_SUMMARY
from brand_rules import add_terms, new_group
from scan_report import LIVE, OFFLINE
from test_brand_rules import fixture_groups
from test_tracker_helpers import _close_test_app


def media(code, caption, i=1):
    return dict(shortcode=code, post_url=f"https://www.instagram.com/reel/{code}/",
                caption=caption, post_type="Reel", publish_date="2026-04-15",
                likes=10*i, comments=i+1, views=100*i, reposts=i)


def sheet_rows(sheet):
    rows = sheet.values
    headers = next(rows)
    return [dict(zip(headers, row)) for row in rows]


class DesktopWorkflows(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.settings = self.folder / "config.json"
        self.source = self.folder / "synthetic.xlsx"
        mock = patch("app.IgScraper")
        self.scanner = mock.start()
        self.addCleanup(mock.stop)
        error = patch("app.messagebox.showerror", side_effect=AssertionError("Unexpected UI error"))
        error.start()
        self.addCleanup(error.stop)

    def start(self, groups=None, names=("creator",)):
        app = App(check_session_on_start=False, base_dir=self.folder)
        self.addCleanup(_close_test_app, app)
        app.withdraw()
        if groups is not None:
            self.assertTrue(app._save_config({**app.config, "brand_groups": groups}))
        pd.DataFrame([{"Publication": "Test " + name, "Instagram": "@" + name}
                      for name in names]).to_excel(self.source, index=False)
        with patch("app.filedialog.askopenfilename", return_value=str(self.source)):
            app._on_upload()
        app.start_date.cget("textvariable").set("2026-04-01")
        app.end_date.cget("textvariable").set("2026-04-30")
        self.app = app
        return app

    def scan(self, *responses):
        app = self.app
        app.is_logged_in = True
        self.scanner.return_value.check_login.return_value = (True, "demo")
        self.scanner.return_value.scan_profile.side_effect = responses
        with patch("app.threading.Thread") as thread, patch("app.time.sleep"):
            app._start_scan()
            self.assertEqual(app.export_btn.cget("state"), "disabled")
            self.assertEqual(app.manage_btn.cget("state"), "disabled")
            self.assertEqual(app.reapply_btn.cget("state"), "disabled")
            with patch("app.save_results") as save:
                app._on_export()
                save.assert_not_called()
            worker = thread.call_args.kwargs
            worker["target"](*worker["args"], **worker["kwargs"])
            self.assertEqual(self.scanner.return_value.scan_profile.call_count, len(responses))
            app._check_queue()
        self.scanner.reset_mock()

    def export(self):
        before = set(self.folder.glob("*.xlsx"))
        with patch("app.messagebox.showinfo"):
            self.app._on_export()
        paths = set(self.folder.glob("*.xlsx")) - before
        self.assertEqual(len(paths), 1)
        book = load_workbook(paths.pop(), data_only=False)
        self.addCleanup(book.close)
        return book

    def edit(self, groups, answer=True):
        with patch("app.messagebox.askyesnocancel", return_value=answer):
            return self.app._save_config({**self.app.config, "brand_groups": groups}, offer_reapply=True)

    def test_migration_preview_cancel_then_save_and_failed_update(self):
        legacy = dict(tracked_keywords=["Yamaha", "MT 15", "KTM"], excluded_keywords=["test"],
                      two_wheeler_only=False, untouched={"option": 345})
        self.settings.write_text(json.dumps(legacy), encoding="utf-8")
        initial = self.settings.read_bytes()
        app = self.start()
        self.assertTrue(app.migration_notes)
        self.assertEqual(app.local_btn.cget("state"), "disabled")
        with patch.object(app, "wait_window", side_effect=lambda dialog: dialog.destroy()):
            app._startup(offline=True)
        self.assertEqual(self.settings.read_bytes(), initial)
        self.assertFalse(list(self.folder.glob("config.pre*")))
        with patch.object(app, "wait_window", side_effect=lambda dialog: dialog._save()):
            app._startup(offline=True)
        self.assertEqual(app._report_names(), ["Yamaha", "KTM"])
        self.assertEqual(next(self.folder.glob("config.pre*")).read_bytes(), initial)
        saved = self.settings.read_bytes()
        self.assertEqual(json.loads(saved)["untouched"], legacy["untouched"])
        self.assertEqual(app.local_btn.cget("state"), "normal")
        with patch("app.save_settings", side_effect=PermissionError("blocked")), \
                patch("app.messagebox.showerror") as error:
            self.assertFalse(self.edit([new_group("Other")]))
            error.assert_called_once()
        self.assertEqual(self.settings.read_bytes(), saved)
        self.assertEqual(app._report_names(), ["Yamaha", "KTM"])
        self.scanner.assert_not_called()

    def test_reapply_recovers_unmatched_and_removed_and_deferred_versions(self):
        app = self.start([new_group("Yamaha")])
        posts = [media(str(i), c) for i, c in enumerate(("MT15", "R2", "Yamaha R2", "Weekend ride"))]
        self.scan(dict(status="SUCCESS", posts=posts))
        self.assertEqual(app.report.totals(), (1, 1))
        self.assertEqual(len(app.report.observations), 4)
        draft = deepcopy(app.config["brand_groups"])
        add_terms(draft, draft[0]["id"], "MT15, R2")
        self.assertTrue(self.edit(draft))
        self.assertEqual(app.report.totals(), (3, 3))
        self.assertIn("1 → 3", app.report_label.cget("text"))
        draft = deepcopy(draft)
        del draft[0]["terms"][1]
        self.assertTrue(self.edit(draft))
        self.assertEqual(app.report.totals(), (2, 2))
        before = deepcopy(app.results)
        app._reapply_rules()
        app._reapply_rules()
        self.assertEqual(app.results, before)
        previous = app.report.rules.version
        draft = deepcopy(draft)
        draft[0]["name"] = "Renamed"
        saved = self.settings.read_bytes()
        self.assertFalse(self.edit(draft, None))
        self.assertEqual(self.settings.read_bytes(), saved)
        self.assertTrue(self.edit(draft, False))
        self.assertIn("pending", app.report_label.cget("text"))
        self.assertEqual(app.brand_menu.cget("values"), ["All Brands", "Yamaha"])
        old = self.export()
        self.assertEqual(old["Brand Summary"]["C1"].value, "Yamaha")
        self.assertEqual(sheet_rows(old["Scan Log"])[0]["Rule Version"], previous)
        app._reapply_rules()
        self.assertEqual(app._report_names(), ["Renamed"])
        report = self.export()
        self.assertEqual(report["Brand Summary"]["C1"].value, "Renamed")
        self.assertEqual(sheet_rows(report["Brand Mentions"])[0]["Brand"], "Renamed")
        self.assertNotEqual(app.report.rules.version, previous)
        self.scanner.assert_not_called()

    def test_many_aliases_one_scan_per_creator_and_background_reapply(self):
        groups = fixture_groups()
        add_terms(groups, groups[0]["id"], ",".join(f"Code{i}" for i in range(50)))
        app = self.start(groups)
        records = [media(f"S{i}", "Code20") for i in range(100)]
        records.append(media("S100", "New alias"))
        self.scan(dict(status="SUCCESS", posts=records))
        self.assertEqual(app.report.totals(), (100, 100))
        draft = deepcopy(groups)
        add_terms(draft, draft[1]["id"], "New alias")
        with patch("app.threading.Thread") as thread:
            self.assertTrue(self.edit(draft))
            self.assertTrue(app.local_busy)
            self.assertEqual(app.export_btn.cget("state"), "disabled")
            thread.call_args.kwargs["target"]()
            self.assertEqual(app.report.totals(), (100, 100))
            app._check_queue()
        self.assertFalse(app.local_busy)
        self.assertEqual(app.report.totals(), (101, 101))
        self.assertEqual(app.export_btn.cget("state"), "normal")
        self.scanner.assert_not_called()

    def test_all_suppressed_records_can_be_recovered(self):
        app = self.start([new_group("Suzuki"), new_group("Yamaha")])
        app._set_keywords(["paid partnership"], excluded=True)
        self.scan(dict(status="SUCCESS", posts=[media("A", "Maruti Suzuki SUV"),
                                               media("B", "Yamaha paid partnership")]))
        self.assertEqual(app.report.totals(), (0, 0))
        self.assertEqual(len(app.report.observations), 2)
        app._reset_keywords(excluded=True)
        self.assertEqual(app.report.totals(), (1, 1))
        app.two_wheeler_var.set(False)
        app._on_toggle_two_wheeler()
        self.assertEqual(app.report.totals(), (2, 2))
        app.two_wheeler_var.set(True)
        app._on_toggle_two_wheeler()
        self.assertEqual(app.report.totals(), (1, 1))
        self.scanner.assert_not_called()

    def test_four_posts_ui_and_workbook_agree(self):
        app = self.start(fixture_groups())
        posts = [media(str(i), caption, i) for i, caption in enumerate(
            ("Yamaha MT15 R2", "R2 vs Duke 200", "KTM", "Weekend ride"), start=1)]
        self.scan(dict(status="SUCCESS", posts=posts))
        self.assertEqual(app.kpi_widgets["posts"]["value"].cget("text"), "3")
        self.assertEqual(app.kpi_widgets["mentions"]["value"].cget("text"), "4")
        self.assertIn("4 scanned", app.kpi_widgets["posts"]["sub"].cget("text"))
        self.assertIn("75.0%", app.kpi_widgets["mentions"]["sub"].cget("text"))
        self.assertIn("600", app.report_label.cget("text"))
        self.assertIn("69", app.report_label.cget("text"))
        self.assertEqual(len(app.tree.get_children()), 4)
        self.assertEqual([r["matched_terms"] for r in app._detail_rows], ["Yamaha, MT15, R2", "R2", "Duke 200", "KTM"])
        self.assertIn("Ambiguous", app._detail_rows[1]["review_flag"])
        self.assertFalse(app._detail_rows[2]["review_flag"])
        app.brand_filter_var.set("Yamaha")
        app.search_var.set("R2")
        self.assertEqual(len(app.tree.get_children()), 2)
        app._on_view_change(VIEW_SUMMARY)
        app._reset_filters()
        row = app.tree.get_children()[0]
        self.assertEqual([app.tree.set(row, k) for k in ("kw_0", "kw_1", "mentions", "matched", "views", "engagement")],
                         ["2", "2", "4", "3", "600", "69"])
        app._on_view_change(VIEW_AUDIT)
        row = app.tree.get_children()[0]
        self.assertEqual([app.tree.set(row, k) for k in ("posts", "matched", "matches")], ["4", "3", "4"])
        app._on_view_change(VIEW_DETAILED)
        app.search_var.set("No rows")
        self.assertFalse(app.tree.get_children())
        book = self.export()
        detail = sheet_rows(book["Brand Mentions"])
        summary = sheet_rows(book["Brand Summary"])[0]
        audit = sheet_rows(book["Scan Log"])[0]
        self.assertEqual([sum(r[k] for r in detail) for k in (
            "Unique Post", "Unique Brand Mention", "Views Counted Once", "Engagement Counted Once")], [3, 4, 600, 69])
        self.assertEqual([summary[k] for k in ("Yamaha", "KTM", "Total Mentions", "Unique Matched Posts",
                         "Total Views", "Total Engagement (Likes+Comments)", "Hit Rate")], [2, 2, 4, 3, 600, 69, .75])
        self.assertEqual([audit[k] for k in ("Posts Scanned in Date Range", "Matches", "Unique Matched Posts",
                                             "Hit Rate")], [4, 4, 3, .75])
        self.assertNotIn("MT15", summary)
        self.assertNotIn("R2", summary)

    def test_pause_resume_collaboration_and_case_sensitive_shortcodes(self):
        app = self.start(fixture_groups(), names=("creator", "Creator", "partner"))
        self.assertEqual(len(app.accounts), 2)
        caption = "MT15 vs R2, which one would you buy?"
        first = media("Same", caption)
        self.scan(dict(status="PAUSED", posts=[first], seen_shortcodes=["Same"]))
        version = app.report.rules.version
        self.assertFalse(self.edit([new_group("New")]))
        self.assertEqual(app.manage_btn.cget("state"), "disabled")
        self.assertEqual(app.start_date.cget("state"), "disabled")
        self.assertEqual(app.export_btn.cget("state"), "normal")
        self.assertEqual(app.report.totals(), (1, 1))
        book = self.export()
        rows = sheet_rows(book["Brand Mentions"])
        self.assertEqual(len(rows), 1)
        self.assertEqual([rows[0][k] for k in ("Brand", "Matched Terms", "Caption")], ["Yamaha", "MT15, R2", caption])
        alternate = dict(first, shortcode=None, post_url="https://www.instagram.com/p/Same/?utm_source=x")
        self.scan(dict(status="SUCCESS", posts=[alternate, media("same", "R2")]),
                  dict(status="SUCCESS", posts=[first]))
        self.assertEqual(app.report.rules.version, version)
        self.assertEqual(app.report.totals(), (2, 2))
        self.assertEqual(len(app.report.observations), 3)
        self.assertEqual([r.get("matches", 0) for r in app.scan_log], [2, 0, 1])
        self.assertEqual(len(app.results), 3)
        self.assertIn("views 200", app.report_label.cget("text"))
        self.assertEqual(app.manage_btn.cget("state"), "normal")
        self.assertEqual(app.start_date.cget("state"), "normal")

    def test_saved_view_does_not_replace_live_failure_or_dates(self):
        app = self.start([new_group("Yamaha")], names=("creator", "missing"))
        self.scan(dict(status="SUCCESS", posts=[media("A", "Yamaha")]),
                  dict(status="FAILED - Private", posts=[], error="Private"))
        app.is_logged_in = False
        before = deepcopy(app.scan_log)
        app.start_date.cget("textvariable").set("2026-04-15")
        cache = self.folder / "user_data" / "scan_cache"
        cache.mkdir(parents=True, exist_ok=True)
        data = dict(cache_version=2, posts=[media("B", "MT15")])
        path = cache / "creator.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch("app.threading.Thread") as thread:
            app._reanalyse_saved()
            self.assertTrue(app.local_busy)
            self.assertEqual(app.export_btn.cget("state"), "disabled")
            thread.call_args.kwargs["target"]()
            app._check_queue()
        self.assertEqual(app.report.mode, OFFLINE)
        self.assertEqual(app.kpi_widgets["accounts"]["value"].cget("text"), "1 / 2")
        self.assertEqual(app.kpi_widgets["accounts"]["heading"].cget("text"), "ACCOUNTS WITH DATA")
        self.assertEqual(app.report.totals(), (0, 0))
        self.assertIn("1/2 accounts", app.report_label.cget("text"))
        self.assertIn("coverage unverified", app.report_label.cget("text"))
        self.assertIn("Missing cache", app.scan_log[1]["status"])
        self.assertTrue(self.edit(fixture_groups()))
        self.assertEqual(app.report.totals(), (1, 1))
        self.assertEqual(sheet_rows(self.export()["Scan Log"])[0]["Report Mode"], OFFLINE)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), data)
        app._return_live()
        self.assertEqual(app.report.mode, LIVE)
        self.assertEqual(app.scan_log, before)
        self.assertEqual(app.report.start, "2026-04-01")
        self.assertEqual(app.results[0]["shortcode"], "A")
        app._reapply_rules()
        self.assertEqual(app.scan_log[1]["status"], "FAILED - Private")
        self.assertEqual(app.scan_log[1]["error"], "Private")
        self.scanner.assert_not_called()
