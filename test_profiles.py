"""Industry profiles: isolated settings, safe switching and labelled reports."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import customtkinter as ctk

from brand_manager import BrandManager, ContextDialog, ProfileDialog
from brand_rules import (
    DEFAULT_PROFILE, PROFILE_KEYS, GroupMatcher, active_profile, add_profile, add_terms, load_settings, new_group,
    parse_context, remove_profile,
    rename_profile, save_settings, switch_profile,
)
from test_brand_manager import _widget
import test_brand_workflows as desktop
from test_brand_workflows import media, sheet_rows


def rules(cfg):
    return {key: cfg[key] for key in PROFILE_KEYS}


class ProfileSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"
        self.cfg = load_settings(self.path)[0]
        self.cfg["excluded_keywords"] = ["giveaway"]

    def test_existing_settings_become_first_profile_without_a_write(self):
        old = {k: v for k, v in self.cfg.items() if k not in ("profiles", "active_profile")}
        old["timing"] = {"custom": 1}
        self.path.write_text(json.dumps(old), encoding="utf-8")
        before = self.path.read_bytes()
        cfg, notes = load_settings(self.path)
        self.assertEqual(notes, [])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(active_profile(cfg), DEFAULT_PROFILE)
        self.assertEqual({k: cfg[k] for k in old}, old)

    def test_switching_round_trip_keeps_each_profile_separate(self):
        original = deepcopy(self.cfg)
        cars = add_profile(self.cfg, "  Passenger   Cars ")
        self.assertEqual(self.cfg, original)
        self.assertEqual(rules(cars), {"brand_groups": [], "excluded_keywords": [], "two_wheeler_only": False,
                                       "context_keywords": [], "context_only": False})
        cars["brand_groups"] = [new_group("Hyundai")]
        cars["excluded_keywords"] = ["diecast"]
        save_settings(self.path, cars)
        cars = load_settings(self.path)[0]
        self.assertEqual(active_profile(cars)["name"], "Passenger Cars")
        self.assertEqual(cars["tracked_keywords"], ["Hyundai"])
        # Only one copy of the active settings exists.
        self.assertEqual(set(active_profile(cars)), {"id", "name"})
        bikes = switch_profile(cars, DEFAULT_PROFILE["id"])
        save_settings(self.path, bikes)
        bikes = load_settings(self.path)[0]
        self.assertEqual(rules(bikes), rules(original))
        self.assertEqual(rules(switch_profile(bikes, cars["active_profile"])), rules(cars))

    def test_copy_is_independent(self):
        copied = add_profile(self.cfg, "Copy", copy_current=True)
        self.assertEqual(rules(copied), rules(self.cfg))
        copied["brand_groups"][0]["terms"].clear()
        copied["excluded_keywords"].append("changed")
        self.assertEqual(rules(switch_profile(copied, DEFAULT_PROFILE["id"])), rules(self.cfg))

    def test_names_rename_and_removal(self):
        for name in ("", " ", "indian 2-wheelers", "x" * 41, "a\nb"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                add_profile(self.cfg, name)
        cars = add_profile(self.cfg, "Cars")
        with self.assertRaisesRegex(ValueError, "already exists"):
            rename_profile(cars, DEFAULT_PROFILE["name"])
        self.assertEqual(active_profile(rename_profile(cars, "CARS"))["name"], "CARS")
        left = remove_profile(cars)
        self.assertEqual(rules(left), rules(self.cfg))
        self.assertEqual(left["profiles"], [DEFAULT_PROFILE])
        with self.assertRaisesRegex(ValueError, "at least one"):
            remove_profile(left)
        # The original profile is not special and can go too.
        first_gone = remove_profile(switch_profile(cars, DEFAULT_PROFILE["id"]))
        save_settings(self.path, first_gone)
        self.assertEqual([p["name"] for p in load_settings(self.path)[0]["profiles"]], ["Cars"])

    def test_damaged_profiles_are_rejected_and_never_overwritten(self):
        good = add_profile(self.cfg, "Cars")
        parked = good["profiles"][0]

        def damaged(**change):
            return {**good, "profiles": [{**parked, **change}, good["profiles"][1]]}

        for bad in ({**good, "active_profile": "missing"}, {**good, "profiles": "x"}, {**good, "profiles": []},
                    damaged(excluded_keywords=None), damaged(two_wheeler_only="yes"), damaged(brand_groups=None),
                    damaged(context_keywords="bank"), damaged(context_keywords=["*"]), damaged(context_only=1),
                    damaged(name="cars"), damaged(id=good["active_profile"])):
            self.path.write_text(json.dumps(bad), encoding="utf-8")
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                load_settings(self.path)
            with self.assertRaises(ValueError):
                save_settings(self.path, good)
            self.assertEqual(self.path.read_bytes(), before)


class ContextFilterTests(unittest.TestCase):
    def test_context_words_endings_ignored_phrases_and_tags(self):
        group = new_group("Security")
        add_terms([group], group["id"], "data breach, bank data leak, साइबर ठगी, சைபர் மோசடி")
        context = parse_context("bank, HDFC*, बैंक*, -बैंकॉक*, வங்கி*, -power bank*, -west bank")
        matcher = GroupMatcher([group], (), False, context)
        for caption, kept in (
            ("Bank data breach", True), ("Hospital data breach", False), ("Data breach: bankrupt firm", False),
            ("#DataBreach #MyBankNews", True), ("#databreach @hdfcbank_cares", True), ("#bankdataleak", True),
            ("data breach https://example.com/bank", False),
            ("Data breach at power bank maker", False), ("Power banks and your bank: data breach tips", True),
            ("Data breach in the West Bank", False),
            ("बैंकों में साइबर ठगी", True), ("बैंकॉक में साइबर ठगी", False), ("साइबर ठगी से बचें", False),
            ("வங்கியில் சைபர் மோசடி", True),
        ):
            with self.subTest(caption=caption):
                outcome = matcher.match({"caption": caption})
                self.assertTrue(outcome["brand_matches"])
                self.assertEqual(outcome["off_context"], not kept)
        self.assertFalse(matcher.match({"caption": "data breach", "tagged_usernames": ["hdfcbank"]})["off_context"])
        self.assertFalse(GroupMatcher([group]).match({"caption": "data breach"})["off_context"])

    def test_parse_rejects_unusable_lists(self):
        self.assertEqual(parse_context(" bank ,BANK\n\n-power  bank*"), ["bank", "-power bank*"])
        self.assertEqual(parse_context(" \n"), [])
        for raw in ("*", "-", "bank, -*", "-power bank"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_context(raw)


class ProfileWorkflows(unittest.TestCase):
    # Borrow the helpers without collecting that module's tests again.
    setUp, start = desktop.DesktopWorkflows.setUp, desktop.DesktopWorkflows.start
    scan, export = desktop.DesktopWorkflows.scan, desktop.DesktopWorkflows.export

    def create(self, name, *, copy=False, groups=()):
        """Create through the real dialog, then fill the brand manager it opens."""
        def interact(dialog):
            if isinstance(dialog, ProfileDialog):
                dialog.name.insert(0, name)
                if copy:
                    dialog.copy.select()
                _widget(dialog, ctk.CTkButton, "Create").invoke()
            else:
                self.assertIsInstance(dialog, BrandManager)
                self.assertFalse(dialog.starter.winfo_manager())
                with self.assertRaises(AssertionError):
                    _widget(dialog, ctk.CTkButton, "Reset all brands")
                dialog.groups = list(groups)
                dialog._save()

        with patch.object(self.app, "wait_window", side_effect=interact), \
                patch("app.messagebox.askyesnocancel", return_value=True):
            self.app._new_profile()

    def saved(self):
        return load_settings(self.settings)[0]

    def test_switching_reclassifies_the_open_report_and_labels_the_export(self):
        app = self.start([new_group("Yamaha")])
        self.assertEqual(app.profile_buttons[-1].cget("state"), "disabled")
        self.scan(dict(status="SUCCESS", posts=[media("A", "Yamaha ride"), media("B", "New Hyundai SUV")]))
        self.assertEqual(app.report.totals(), (1, 1))
        self.create("Passenger Cars", groups=[new_group("Hyundai")])
        self.assertEqual(app.profile_menu.get(), "Passenger Cars")
        self.assertFalse(app.two_wheeler_var.get())
        # The car post would have been hidden by the 2-wheeler filter.
        self.assertEqual([r["shortcode"] for r in app.results], ["B"])
        self.assertEqual(app.brand_menu.cget("values"), ["All Brands", "Hyundai"])
        self.assertIn("Passenger Cars", app.report_label.cget("text"))
        self.assertEqual(sheet_rows(self.export()["Scan Log"])[0]["Industry Profile"], "Passenger Cars")

        # Cancel keeps the profile and file. No switches but keeps the old report.
        before = self.settings.read_bytes()
        with patch("app.messagebox.askyesnocancel", return_value=None):
            app._on_profile_selected("Indian 2-Wheelers")
        self.assertEqual(app.profile_menu.get(), "Passenger Cars")
        self.assertEqual(self.settings.read_bytes(), before)
        with patch("app.messagebox.askyesnocancel", return_value=False):
            app._on_profile_selected("Indian 2-Wheelers")
        self.assertEqual(app.profile_menu.get(), "Indian 2-Wheelers")
        self.assertTrue(app.two_wheeler_var.get())
        self.assertIn("pending", app.report_label.cget("text"))
        self.assertEqual(sheet_rows(self.export()["Scan Log"])[0]["Industry Profile"], "Passenger Cars")
        app._reapply_rules()
        self.assertEqual([r["shortcode"] for r in app.results], ["A"])
        self.assertEqual(self.saved()["tracked_keywords"], ["Yamaha"])
        self.scanner.assert_not_called()

    def test_edits_stay_in_the_active_profile(self):
        app = self.start([new_group("Yamaha")])
        self.create("Cars", groups=[new_group("Kia")])
        app._set_keywords(["diecast"])
        app.two_wheeler_var.set(True)
        app._on_toggle_two_wheeler()
        app.start_date.cget("textvariable").set("2026-04-02")
        app._remember_date_range()
        app._on_profile_selected("Indian 2-Wheelers")
        self.assertEqual((app.config["tracked_keywords"], app.config["excluded_keywords"]), (["Yamaha"], []))
        app._on_profile_selected("Cars")
        saved = self.saved()
        self.assertEqual((saved["tracked_keywords"], saved["excluded_keywords"], saved["two_wheeler_only"]),
                         (["Kia"], ["diecast"], True))
        self.assertEqual(saved["last_date_range"]["start"], "2026-04-02")

    def test_identical_copy_still_labels_new_scans_correctly(self):
        app = self.start([new_group("Yamaha")])
        first = app._rules(app.config)
        self.create("E-scooters", copy=True)
        self.assertEqual(app._rules(app.config).version, first.version)
        self.scan(dict(status="SUCCESS", posts=[media("A", "Yamaha")]))
        self.assertEqual(app.report.rules.profile, "E-scooters")

    def test_context_filter_updates_the_open_report_and_stays_in_its_profile(self):
        app = self.start([new_group("Yamaha")])
        self.create("Security", groups=[new_group("Breach")])
        self.scan(dict(status="SUCCESS", posts=[media("A", "Bank breach"), media("B", "Hospital breach")]))
        self.assertEqual(app.report.totals(), (2, 2))

        def edit(raw):
            def interact(dialog):
                self.assertIsInstance(dialog, ContextDialog)
                dialog.words.delete("1.0", "end")
                dialog.words.insert("1.0", raw)
                dialog._save()
            return patch.object(app, "wait_window", side_effect=interact)

        with edit("bank"):  # Turning on an empty filter asks for its words.
            app.context_switch.toggle()
        self.assertTrue(app.context_var.get())
        self.assertEqual([r["shortcode"] for r in app.results], ["A"])
        app.context_switch.toggle()
        self.assertEqual(app.report.totals(), (2, 2))
        with edit("hospital"):  # Editing words does not switch a disabled filter on.
            app._edit_context()
        self.assertFalse(app.config["context_only"])
        app.context_switch.toggle()
        self.assertEqual([r["shortcode"] for r in app.results], ["B"])
        with patch("app.messagebox.askyesnocancel", return_value=False):
            app._on_profile_selected("Indian 2-Wheelers")
        self.assertFalse(app.context_var.get())
        self.assertEqual(app.config["context_keywords"], [])
        with patch("app.messagebox.askyesnocancel", return_value=False):
            app._on_profile_selected("Security")
        self.assertTrue(app.context_var.get())
        with edit(""):
            app._edit_context()
        self.assertEqual((self.saved()["context_keywords"], self.saved()["context_only"]), ([], False))

    def test_locked_while_a_scan_is_paused(self):
        app = self.start([new_group("Yamaha")])
        self.create("Cars", groups=[new_group("Kia")])
        self.scan(dict(status="PAUSED", posts=[media("A", "Kia")], seen_shortcodes=["A"]))
        before = self.settings.read_bytes()
        for widget in (app.profile_menu, *app.profile_buttons, app.context_switch, app.context_edit):
            self.assertEqual(widget.cget("state"), "disabled")
        app._on_profile_selected("Indian 2-Wheelers")
        app._delete_profile()
        self.assertEqual(app.profile_menu.get(), "Cars")
        self.assertEqual(self.settings.read_bytes(), before)

    def test_rename_delete_and_failed_save(self):
        app = self.start([new_group("Yamaha")])
        self.create("Cars", groups=[new_group("Kia")])

        def rename(dialog):
            dialog.name.delete(0, "end")
            dialog.name.insert(0, "Indian 2-Wheelers")
            with patch("brand_manager.messagebox.showwarning") as warning:
                dialog._accept()
                warning.assert_called_once()
            self.assertTrue(dialog.winfo_exists())
            dialog.name.delete(0, "end")
            dialog.name.insert(0, "SUVs")
            dialog._accept()

        with patch.object(app, "wait_window", side_effect=rename):
            app._rename_profile()
        self.assertEqual(app.profile_menu.cget("values"), ["Indian 2-Wheelers", "SUVs"])
        with patch("app.save_settings", side_effect=PermissionError("blocked")), \
                patch("app.messagebox.showerror") as error:
            app._on_profile_selected("Indian 2-Wheelers")
            error.assert_called_once()
        self.assertEqual(app.profile_menu.get(), "SUVs")
        with patch("app.messagebox.askyesno", return_value=False):
            app._delete_profile()
        self.assertEqual(len(self.saved()["profiles"]), 2)
        with patch("app.messagebox.askyesno", return_value=True):
            app._delete_profile()
        self.assertEqual(self.saved()["profiles"], [DEFAULT_PROFILE])
        self.assertEqual(app.config["tracked_keywords"], ["Yamaha"])
        self.assertEqual(app.profile_buttons[-1].cget("state"), "disabled")


if __name__ == "__main__":
    unittest.main()
