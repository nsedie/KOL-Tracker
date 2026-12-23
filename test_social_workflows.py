"""End-to-end desktop checks with separate synthetic Instagram and Facebook sessions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from app import App, FB, IG, VIEW_AUDIT, VIEW_DETAILED, VIEW_SUMMARY
from scan_report import LIVE, OFFLINE
from test_tracker_helpers import _close_test_app
from ui_theme import facebook_scan_feedback


def post(network, ident="123", caption="Yamaha MT15"):
    url = (f"https://www.facebook.com/demo/posts/{ident}/" if network == FB
           else f"https://www.instagram.com/p/{ident}/")
    return dict(platform=network, username="demo", post_url=url, caption=caption,
                post_type="Post", publish_date="2026-11-05", likes=8, comments=3,
                shares=4 if network == FB else None)


class SocialWorkflows(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.sessions = {}
        for cls, network in [("IgScraper", IG), ("FacebookScraper", FB)]:
            mock = patch("app." + cls)
            self.sessions[network] = mock.start()
            self.addCleanup(mock.stop)
            scraper = self.sessions[network].return_value
            scraper.check_login.return_value = (True, network)
            scraper.wait_for_login.return_value = network
            scraper.scan_profile.return_value = {"posts": [post(network)], "status": "SUCCESS"}
        self.app = App(check_session_on_start=False, base_dir=self.folder)
        self.app.withdraw()
        self.addCleanup(_close_test_app, self.app)
        self.app.start_date.cget("textvariable").set("2026-11-01")
        self.app.end_date.cget("textvariable").set("2026-11-30")
        self.source = self.folder / "accounts.xlsx"
        error = patch("app.messagebox.showerror", side_effect=AssertionError("Unexpected UI error"))
        error.start()
        self.addCleanup(error.stop)

    def load(self, columns=(IG, FB)):
        wb = Workbook()
        wb.active.append(["Publication", *columns])
        wb.active.append(["Test", *(["@demo"] * len(columns))])
        wb.save(self.source)
        with patch("app.filedialog.askopenfilename", return_value=str(self.source)):
            self.app._on_upload()

    def run_job(self, callback, *args):
        with patch("app.threading.Thread") as thread, patch("app.time.sleep"):
            callback(*args)
            thread.assert_called_once()
            job = thread.call_args.kwargs
            job["target"](*job.get("args", ()), **job.get("kwargs", {}))
            self.app._check_queue()

    def test_mixed_scan_filters_and_complete_export(self):
        app = self.app
        self.load()
        self.assertEqual(len(app.accounts), 2)
        self.assertEqual(app._missing_sessions(), [IG, FB])
        self.run_job(app._on_login, FB)
        self.assertEqual(app._missing_sessions(), [IG])
        self.assertEqual(app.start_btn.cget("state"), "disabled")
        self.run_job(app._on_login, IG)
        self.assertEqual(app.start_btn.cget("state"), "normal")
        self.run_job(app._start_scan)
        self.assertEqual(app.report.totals(), (2, 2))
        self.assertEqual(app.kpi_widgets["accounts"]["value"].cget("text"), "2 / 2")
        self.assertNotEqual(self.sessions[IG].call_args.args[0], self.sessions[FB].call_args.args[0])
        for network in (IG, FB):
            self.assertEqual(self.sessions[network].return_value.scan_profile.call_args.args[:3],
                             ("demo", "2026-11-01", "2026-11-30"))
        for view in [VIEW_SUMMARY, VIEW_AUDIT, VIEW_DETAILED]:
            app._on_view_change(view)
            app._reset_filters()
            self.assertEqual(len(app.tree.get_children()), 2)
            app.account_filter_var.set("FB · demo")
            app._refresh_table()
            rows = app.tree.get_children()
            self.assertEqual([app.tree.set(r, "platform") for r in rows], [FB])
            app.network_filter_var.set(IG)
            app._on_network_filter(IG)
            self.assertEqual([app.tree.set(r, "platform") for r in app.tree.get_children()], [IG])
        with patch("app.messagebox.showinfo"):
            app._on_export()
        book = load_workbook(next(self.folder.glob("Social_Brand_Mentions_*.xlsx")))
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, ["Brand Mentions", "Brand Summary", "Scan Log"])
        for sheet in book:
            headers, *rows = sheet.values
            self.assertCountEqual([row[headers.index("Platform")] for row in rows], [IG, FB])

    def test_facebook_only_offline_and_reapply(self):
        app = self.app
        self.load((FB,))
        self.assertEqual(app._missing_sessions(), [FB])
        self.run_job(app._on_login, FB)
        self.sessions[FB].return_value.scan_profile.return_value = {
            "status": "PARTIAL", "error": "End of visible feed",
            "posts": [post(FB), post(FB, "124", "Other subject"), post(FB, "125", "Yamaha giveaway")]}
        app._set_keywords(["giveaway"], excluded=True)
        self.run_job(app._start_scan)
        self.assertEqual(app.report.totals(), (1, 1))
        self.assertEqual(app.scan_log[0]["posts_scanned"], 3)
        self.assertEqual(app.scan_log[0]["status"], "PARTIAL")
        self.assertEqual(app.active_view, VIEW_DETAILED)
        self.assertIn("1 partial", app.kpi_widgets["accounts"]["sub"].cget("text"))
        self.assertIn("3 posts collected in range", app.report_label.cget("text"))
        self.assertIn("End of visible feed", app.report_label.cget("text"))
        app._sync_session_card(FB, "disconnected")
        self.run_job(app._reanalyse_saved)
        self.assertEqual(app.report.mode, OFFLINE)
        self.assertEqual(app.kpi_widgets["accounts"]["sub"].cget("text"), "Coverage unverified")
        self.assertNotIn("End of visible feed", app.report_label.cget("text"))
        self.assertEqual(app.report.totals(), (1, 1))
        app._reset_keywords(excluded=True)
        self.assertEqual(app.report.totals(), (2, 2))
        app._return_live()
        self.assertEqual(app.report.mode, LIVE)
        self.assertEqual(app.report.totals(), (1, 1))
        self.assertIn("End of visible feed", app.report_label.cget("text"))
        self.sessions[IG].assert_not_called()
        self.sessions[FB].return_value.scan_profile.assert_called_once()

    def test_zero_facebook_coverage_opens_unfiltered_audit_and_keeps_instagram_hits(self):
        app = self.app
        self.load()
        self.run_job(app._on_login, IG)
        self.run_job(app._on_login, FB)
        reason = "No attributable feed posts found. Check visibility and page layout."
        self.sessions[FB].return_value.scan_profile.return_value = {
            "status": "PARTIAL", "posts": [], "error": reason,
        }
        app.network_filter_var.set(IG)
        app.account_filter_var.set("@demo")
        app.search_var.set("missing")
        app.type_filter_var.set("Reel")
        app.brand_filter_var.set("Yamaha")
        app.matches_only_var.set(True)
        self.run_job(app._start_scan)

        self.assertEqual(app.report.totals(), (1, 1))
        self.assertEqual((app.active_view, app.view_tabs.get()), (VIEW_AUDIT, VIEW_AUDIT))
        self.assertEqual(app.network_filter_var.get(), "All platforms")
        self.assertEqual(app.account_filter_var.get(), "All Accounts")
        self.assertEqual(app.brand_filter_var.get(), "All Brands")
        self.assertEqual(app.type_filter_var.get(), "All Types")
        self.assertFalse(app.matches_only_var.get())
        self.assertEqual(app.search_var.get(), "")
        self.assertEqual(len(app.tree.get_children()), 2)
        item, = app.tree.selection()
        self.assertEqual(app.tree.set(item, "platform"), FB)
        self.assertEqual(app.tree.set(item, "error"), reason)
        label = app.report_label.cget("text")
        self.assertIn("0 posts collected in range", label)
        self.assertIn("Scan Audit", label)
        self.assertIn(reason, label)
        self.assertNotIn("0 matches", label)
        self.assertNotIn("100% complete", app.kpi_widgets["accounts"]["sub"].cget("text"))
        # The user can switch back and filter, even when refreshing the same report.
        app._on_view_change(VIEW_DETAILED)
        app.network_filter_var.set(IG)
        app._refresh_workspace()
        self.assertEqual(app.active_view, VIEW_DETAILED)
        self.assertEqual(app.network_filter_var.get(), IG)

    def test_facebook_failure_uses_status_when_no_error_text(self):
        app = self.app
        self.load((FB,))
        self.run_job(app._on_login, FB)
        self.sessions[FB].return_value.scan_profile.return_value = {
            "status": "FAILED - Private Account", "posts": [],
        }
        self.run_job(app._start_scan)
        self.assertEqual(app.active_view, VIEW_AUDIT)
        self.assertIn("Private Account", app.report_label.cget("text"))
        self.assertIn("1 failed", app.kpi_widgets["accounts"]["sub"].cget("text"))
        self.assertEqual(app.kpi_widgets["mentions"]["sub"].cget("text"), "Hit rate unavailable")

    def test_readable_posts_without_matches_preserve_display_choices(self):
        app = self.app
        self.load((FB,))
        self.run_job(app._on_login, FB)
        self.sessions[FB].return_value.scan_profile.return_value = {
            "status": "SUCCESS", "posts": [post(FB, caption="Weekend ride")],
        }
        app._on_view_change(VIEW_SUMMARY)
        app.network_filter_var.set(FB)
        app.search_var.set("demo")
        self.run_job(app._start_scan)
        self.assertEqual(app.active_view, VIEW_SUMMARY)
        self.assertEqual(app.network_filter_var.get(), FB)
        self.assertEqual(app.search_var.get(), "demo")
        self.assertIn("1 post collected in range · 0 matches", app.report_label.cget("text"))
        self.assertNotIn("partial", app.report_label.cget("text"))
        self.assertEqual(app.kpi_widgets["mentions"]["sub"].cget("text"), "0.0% hit rate")

    def test_facebook_issue_counts_ignore_pending_duplicates_and_other_platforms(self):
        rows = [dict(platform=FB, username=f"page{i}", status=status) for i, status in enumerate((
            "FAILED - Timeout", "PARTIAL", "PENDING - Sign in again", "SKIPPED - Duplicate account",
            "OFFLINE - Missing cache", "SUCCESS - 0 matches",
        ))]
        rows.append(dict(platform=IG, username="ignored", status="FAILED - Timeout", posts_scanned=2))
        feedback = facebook_scan_feedback(rows)
        self.assertEqual(feedback.issues, "1 partial · 1 failed")
        self.assertEqual(feedback.audit_index, 0)
        self.assertIsNone(facebook_scan_feedback(rows[2:]).audit_index)

    def test_scope_is_separate_from_display_filters(self):
        app = self.app
        self.load()
        app.scope_menu.set(FB)
        app._choose_scope(FB)
        self.assertEqual([a["platform"] for a in app.accounts], [FB])
        self.run_job(app._on_login, FB)
        self.run_job(app._start_scan)
        # CTkSegmentedButton sets state on its segments but does not expose cget("state").
        self.assertEqual([button.cget("state") for button in app.scope_menu.winfo_children()],
                         ["disabled"] * len(app.scope_menu.cget("values")))
        self.assertEqual(app.report.totals(), (1, 1))
        self.sessions[IG].assert_not_called()
        self.run_job(app._reanalyse_saved)
        self.assertEqual([a["platform"] for a in app.scan_log], [FB])
        self.assertEqual(app.report.totals(), (1, 1))

    def test_generated_template_preserves_both_platforms_and_blank_alternatives(self):
        with patch("app.filedialog.asksaveasfilename", return_value=str(self.source)):
            self.app._save_template()
        wb = load_workbook(self.source)
        self.assertEqual(wb.sheetnames, ["Creators", "Instructions"])
        self.assertEqual([c.value for c in wb.active[1]], ["Publication", IG, FB])
        wb.active["B2"] = "@demo"
        wb.active["C2"] = "https://www.facebook.com/demo/"
        wb.active["C3"] = "https://www.facebook.com/profile.php?id=1234567890123456"
        wb.save(self.source)
        wb.close()
        with patch("app.filedialog.askopenfilename", return_value=str(self.source)):
            self.app._on_upload()
        self.assertEqual([row["platform"] for row in self.app.scan_log], [IG, FB, FB])
        self.assertEqual(self.app.accounts[-1]["username"], "1234567890123456")

    def test_cancel_login_releases_other_platform(self):
        app = self.app
        self.sessions[FB].return_value.wait_for_login.side_effect = RuntimeError("Closed")
        self.run_job(app._on_login, FB)
        self.assertFalse(app.login_pending)
        self.assertEqual(app.session_widgets[IG][1].cget("state"), "normal")
        self.run_job(app._on_login, IG)
        self.assertTrue(app.sessions[IG])
        self.assertFalse(app.sessions[FB])

    def test_expired_facebook_session_keeps_instagram_and_retries_last_page(self):
        app = self.app
        self.load()
        self.run_job(app._on_login, IG)
        self.run_job(app._on_login, FB)
        self.sessions[FB].return_value.scan_profile.side_effect = [
            {"status": "FAILED - Login Expired", "posts": [post(FB)]},
            {"status": "SUCCESS", "posts": [post(FB), post(FB, "456")]}]
        with patch.object(app, "_show_session_expired_modal") as expired:
            self.run_job(app._start_scan)
            expired.assert_called_once_with(FB)
        self.assertTrue(app.sessions[IG])
        self.assertFalse(app.sessions[FB])
        self.assertTrue(app._has_pending_accounts())
        self.assertEqual(app.report.totals(), (2, 2))
        self.run_job(app._on_login, FB)
        self.run_job(app._start_scan)
        self.assertEqual(app.report.totals(), (3, 3))
        self.assertFalse(app._has_pending_accounts())
        self.sessions[IG].return_value.scan_profile.assert_called_once()
        self.assertEqual(self.sessions[FB].return_value.scan_profile.call_count, 2)
