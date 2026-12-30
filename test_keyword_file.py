"""Keyword workbooks: faithful round trips, safe merges and clear reports of skipped rows."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from brand_manager import ImportDialog
from brand_rules import PROFILE_KEYS, add_profile, add_terms, load_settings, new_group, new_term
from keyword_file import export_name, plan_import, read_keywords, write_keywords
import test_brand_workflows as desktop


def texts(settings):
    return {g["name"]: [t["text"] for t in g["terms"]] for g in settings["brand_groups"]}


class KeywordFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "keywords.xlsx"
        cfg = add_profile(load_settings(Path(directory.name) / "none.json")[0], "Security")
        bank, empty = new_group("Bank"), new_group("Empty")
        add_terms([bank], bank["id"], "साइबर सुरक्षा, 1930, 007, =SUM(A1), @handle, 1-2")
        bank["terms"].append({**new_term("Data Leak", "literal"), "enabled": False, "legacy_spellings": ["data-leak"]})
        empty.update(terms=[], enabled=False)
        self.cfg = {**cfg, "brand_groups": [bank, empty], "excluded_keywords": ["OTP", "@spam", "ओटीपी"],
                    "context_keywords": ["bank*", "-power bank"], "context_only": True}

    def book(self, **sheets):
        workbook = Workbook()
        workbook.remove(workbook.active)
        for title, rows in sheets.items():
            ws = workbook.create_sheet(title.replace("_", " "))
            for row in rows:
                ws.append(row)
        workbook.save(self.path)
        return read_keywords(self.path)

    def test_round_trip_is_exact_and_opens_as_text(self):
        original = deepcopy(self.cfg)
        write_keywords(self.path, self.cfg)
        data = read_keywords(self.path)
        for replace in (True, False):
            plan = plan_import(self.cfg, data, replace=replace)
            self.assertEqual({k: plan.settings[k] for k in PROFILE_KEYS}, {k: original[k] for k in PROFILE_KEYS})
            self.assertEqual((plan.added, plan.removed, plan.skipped), (0, 0, []))
        self.assertEqual(self.cfg, original)
        sheet = load_workbook(self.path)["Keywords"]
        cell = next(c for c in sheet["B"] if c.value == "=SUM(A1)")
        self.assertEqual((cell.data_type, cell.number_format), ("s", "@"))

    def test_add_keeps_existing_and_replace_removes(self):
        data = self.book(Keywords=[("Keyword", "brand"), ("Data-Leak", "bank"), ("phishing, malware", "Bank"), (1930, "Bank"),
                                   ("ransomware", "New")])
        add = plan_import(self.cfg, data, replace=False)
        self.assertEqual((add.added, add.unchanged, add.removed, add.skipped), (3, 2, 0, []))
        self.assertEqual(texts(add.settings)["Bank"], texts(self.cfg)["Bank"] + ["phishing", "malware"])
        self.assertEqual(texts(add.settings)["New"], ["ransomware"])
        self.assertFalse(add.settings["brand_groups"][0]["terms"][-3]["enabled"])
        swap = plan_import(self.cfg, data, replace=True)
        self.assertEqual(texts(swap.settings), {"bank": ["Data-Leak", "phishing", "malware", "1930"], "New": ["ransomware"]})
        self.assertEqual((swap.added, swap.unchanged, swap.removed), (3, 2, 6))
        # Sheets that are absent leave their settings alone, even when replacing.
        for key in ("excluded_keywords", "context_keywords", "context_only"):
            self.assertEqual(swap.settings[key], self.cfg[key])

    def test_problem_rows_are_named_and_the_rest_still_load(self):
        data = self.book(
            Keywords=[("Brand", "Keyword", "Matching", "Status"), ("", "orphan"), ("Bank", "x1", "Fuzzy"), ("Bank", "x2", "", "maybe"),
                      ("Bank", date(2026, 1, 2)), ("Bank", "!!!"), ("Bank", "good", "Model", "off"), ("Other", "good"), (None, None)],
            Excluded_Keywords=[("Excluded Keyword",), ("spam",), ("SPAM",)], Context_Words=[("Context Word",), ("*",), ("upi",)])
        plan = plan_import(self.cfg, data, replace=True)
        report = "\n".join(plan.skipped)
        for expected in ("row 2: “orphan” has no brand", "row 3", "row 4", "row 5: Excel changed it to a date", "Bank: Keyword needs",
                         "“good” under Other already belongs to Bank", "Context Words, row 2"):
            self.assertIn(expected, report)
        self.assertEqual(len(plan.skipped), 7)
        self.assertEqual(texts(plan.settings), {"Bank": ["good"], "Other": []})
        self.assertFalse(plan.settings["brand_groups"][0]["terms"][0]["enabled"])
        self.assertEqual((plan.settings["excluded_keywords"], plan.settings["context_keywords"]), (["spam"], ["upi"]))

    def test_unusable_files_and_reserved_names(self):
        self.path.write_text("not a workbook", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "could not be read"):
            read_keywords(self.path)
        with self.assertRaisesRegex(ValueError, "No keywords found"):
            self.book(Creators=[("Publication", "Instagram"), ("Demo", "@demo")])
        with self.assertRaisesRegex(ValueError, "Brand and Keyword"):
            self.book(Keywords=[("Name",), ("x",)])
        with self.assertRaisesRegex(ValueError, "reserved"):
            plan_import(self.cfg, self.book(Keywords=[("Brand", "Keyword"), ("Total Views", "x")]), replace=False)
        only_ignored = self.book(Context_Words=[("Context Word",), ("-power bank",)])
        with self.assertRaisesRegex(ValueError, "at least one"):
            plan_import(self.cfg, only_ignored, replace=True)

    def test_file_name(self):
        self.assertEqual(export_name('Cars: "EV"/ICE?', date(2026, 12, 30)), "Cars EV ICE Keywords 2026-12-30.xlsx")
        self.assertEqual(export_name("///", date(2026, 12, 30)), "Profile Keywords 2026-12-30.xlsx")


class KeywordFileWorkflow(unittest.TestCase):
    setUp, start, scan = desktop.DesktopWorkflows.setUp, desktop.DesktopWorkflows.start, desktop.DesktopWorkflows.scan

    def load(self, path, choice, seen=None):
        def interact(dialog):
            self.assertIsInstance(dialog, ImportDialog)
            if seen is not None:
                seen.append(dialog.report.get("1.0", "end"))
            dialog._choose(choice) if choice else dialog.destroy()

        with patch("app.filedialog.askopenfilename", return_value=str(path)), \
                patch.object(self.app, "wait_window", side_effect=interact), \
                patch("app.messagebox.askyesnocancel", return_value=True):
            self.app._import_keywords()

    def test_export_edit_and_import_updates_the_open_report(self):
        app = self.start([new_group("Yamaha")])
        self.scan(dict(status="SUCCESS", posts=[desktop.media("A", "Yamaha"), desktop.media("B", "Fazer ride")]))
        path = self.folder / "list.xlsx"
        with patch("app.filedialog.asksaveasfilename", return_value=str(path)), patch("app.messagebox.showinfo") as done:
            app._export_keywords()
            done.assert_called_once()
        workbook = load_workbook(path)
        workbook["Keywords"].append(("Yamaha", "Fazer"))
        workbook["Keywords"].append(("", "orphan"))
        workbook.save(path)
        workbook.close()
        before, seen = self.settings.read_bytes(), []
        self.load(path, None, seen)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertIn("orphan", seen[0])
        self.load(path, "add")
        self.assertEqual(texts(app.config), {"Yamaha": ["Yamaha", "Fazer"]})
        self.assertEqual(app.report.totals(), (2, 2))
        self.assertEqual(texts(load_settings(self.settings)[0]), texts(app.config))
        with patch("app.save_settings", side_effect=PermissionError("blocked")), patch("app.messagebox.showerror") as error:
            workbook = load_workbook(path)
            workbook["Keywords"].delete_rows(2)
            workbook.save(path)
            workbook.close()
            self.load(path, "replace")
            error.assert_called_once()
        self.assertEqual(texts(app.config), {"Yamaha": ["Yamaha", "Fazer"]})
        path.write_text("broken", encoding="utf-8")
        with patch("app.messagebox.showerror") as error:
            self.load(path, "add")
            error.assert_called_once()

    def test_import_is_locked_during_a_paused_scan_but_export_is_not(self):
        app = self.start([new_group("Yamaha")])
        self.scan(dict(status="PAUSED", posts=[desktop.media("A", "Yamaha")], seen_shortcodes=["A"]))
        self.assertEqual(app.import_keywords_btn.cget("state"), "disabled")
        self.assertEqual(app.export_keywords_btn.cget("state"), "normal")
        with patch("app.filedialog.askopenfilename") as choose:
            app._import_keywords()
            choose.assert_not_called()


if __name__ == "__main__":
    unittest.main()
