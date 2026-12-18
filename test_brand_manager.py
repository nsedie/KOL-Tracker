"""Offline desktop workflows with in-memory groups and no application session."""
from copy import deepcopy
from tkinter import ttk
import unittest
from unittest.mock import patch

import customtkinter as ctk

from brand_manager import BrandManager
from brand_rules import default_groups, new_group
from test_tracker_helpers import _close_test_app


def _widget(parent, widget_type, text=None):
    """Find one control in a modal without driving the desktop or keyboard."""
    widgets = list(parent.winfo_children())
    while widgets:
        widget = widgets.pop()
        if isinstance(widget, widget_type) and (text is None or widget.cget("text") == text):
            return widget
        widgets.extend(widget.winfo_children())
    raise AssertionError(f"Control unavailable: {widget_type.__name__} {text or ''}")


class BrandManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ctk.CTk()
        cls.root.withdraw()
        cls.addClassCleanup(_close_test_app, cls.root)

    def manager(self, groups):
        manager = BrandManager(self.root, groups, ["paid partnership"], True)
        self.addCleanup(lambda: manager.destroy() if manager.winfo_exists() else None)
        return manager

    def _edit(self, manager, command, text, *, check=False):
        def interact(dialog):
            field = _widget(dialog, ctk.CTkEntry)
            field.delete(0, "end")
            field.insert(0, text)
            if check:
                _widget(dialog, ctk.CTkCheckBox).select()
            _widget(dialog, ctk.CTkButton, "Apply").invoke()
            self.assertFalse(dialog.winfo_exists())

        with patch.object(manager, "_wait_for", side_effect=interact):
            command()

    def _move(self, manager, target, *, retire):
        def interact(dialog):
            _widget(dialog, ttk.Treeview).selection_set(target["id"])
            if retire:
                _widget(dialog, ctk.CTkCheckBox).select()
            _widget(dialog, ctk.CTkButton, "Move here").invoke()
            self.assertFalse(dialog.winfo_exists())

        with patch.object(manager, "_wait_for", side_effect=interact):
            manager._move_term()

    def test_bulk_draft_search_switch_conflict_and_save(self):
        groups = [new_group("Yamaha"), new_group("KTM")]
        original = deepcopy(groups)
        manager = self.manager(groups)
        manager.term_input.insert("1.0", "MT15, mt-15\r\n MT 15\n R2\n\n")
        manager.brand_query.insert(0, "kt")
        manager._refresh_brands()
        self.assertEqual(manager.current["name"], "KTM")
        self.assertFalse(manager.term_input.get("1.0", "end-1c"))
        manager.term_input.insert("1.0", "Duke 200")
        manager._add_terms()
        manager._save()
        self.assertIsNone(manager.result)
        self.assertEqual(manager.current["name"], "Yamaha")
        self.assertIn("mt-15", manager.term_input.get("1.0", "end-1c"))
        with patch.object(manager, "_details") as report:
            manager._add_terms()
            self.assertIn("Duplicates skipped 2", report.call_args.args[0])
            manager._select_brand(groups[1]["id"])
            manager.term_input.insert("1.0", "MT-15")
            manager._add_terms()
            self.assertIn("Conflicts 1", report.call_args.args[0])
            self.assertIn("Yamaha", report.call_args.args[1][0])
        manager.term_query.insert(0, "duke")
        manager._refresh_terms()
        self.assertEqual(manager._selected_term()["text"], "Duke 200")
        manager._save()
        self.assertEqual(groups, original)
        self.assertEqual([[t["text"] for t in g["terms"]] for g in manager.result],
                         [["Yamaha", "MT15", "R2"], ["KTM", "Duke 200"]])

    def test_edit_disable_rename_and_cancel_preserve_ids(self):
        groups = [new_group("KTM India")]
        manager = self.manager(groups)
        manager._toggle_term()
        self._edit(manager, manager._rename_brand, "KTM", check=True)
        self.assertEqual(manager.current["id"], groups[0]["id"])
        self.assertEqual([(t["text"], t["enabled"]) for t in manager.current["terms"]],
                         [("KTM India", False), ("KTM", True)])
        self._edit(manager, manager._edit_term, "KTM IN")
        term = manager._selected_term()
        self.assertEqual(term["id"], groups[0]["terms"][0]["id"])
        self.assertFalse(term["enabled"])
        self._edit(manager, manager._create_brand, "Royal Enfield")
        self.assertEqual(manager.current["terms"][0]["text"], "Royal Enfield")
        manager._toggle_brand()
        self.assertFalse(manager.current["enabled"])
        _widget(manager, ctk.CTkButton, "Cancel").invoke()
        self.assertIsNone(manager.result)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "KTM India")
        self.assertTrue(groups[0]["terms"][0]["enabled"])

    def test_move_standalone_and_explicitly_merge_conflicting_legacy_spellings(self):
        groups = [new_group(name) for name in ("Duke 200", "KTM", "Duke-200")]
        manager = self.manager(groups)
        with patch("brand_manager.messagebox.showwarning") as warning:
            manager._save()
            self.assertTrue(warning.called)
            self.assertIsNone(manager.result)
        self._move(manager, groups[1], retire=True)
        self.assertEqual(manager.current["name"], "KTM")
        self.assertEqual(manager._selected_term()["id"], groups[0]["terms"][0]["id"])
        manager._select_brand(groups[2]["id"])
        with patch("brand_manager.messagebox.askyesno", return_value=True) as confirm:
            self._move(manager, groups[1], retire=True)
            self.assertIn("Merge", confirm.call_args.args[0])
        manager._save()
        self.assertEqual(len(manager.result), 1)
        self.assertEqual(manager.result[0]["terms"][1]["legacy_spellings"], ["Duke 200", "Duke-200"])
        self.assertEqual(len(groups), 3)

    def test_empty_draft_starter_confirmed_reset_and_removal(self):
        manager = self.manager([])
        self.assertTrue(all(b.cget("state") == "disabled" for b in manager.term_actions))
        with patch("brand_manager.messagebox.askyesno", return_value=False):
            manager._starter()
            manager._reset()
        self.assertEqual(manager.groups, [])
        with patch("brand_manager.messagebox.askyesno", return_value=True) as confirm:
            manager._starter()
            self.assertEqual([t["text"] for t in manager.current["terms"]], ["Yamaha", "MT15", "R2"])
            manager._remove_term()
            manager._remove_brand()
            self.assertIn("2 of its keywords", confirm.call_args.args[1])
            self.assertEqual(manager.groups, [])
            manager._reset()
        self.assertEqual(manager.groups, default_groups())
        self.assertEqual(manager.excluded_keywords, ("paid partnership",))

    def test_caption_preview_uses_current_draft_and_shows_evidence_and_suppression(self):
        groups = [new_group("Yamaha"), new_group("KTM"), new_group("Suzuki")]
        manager = self.manager(groups)
        manager.term_input.insert("1.0", "MT15, R2")
        manager._add_terms()

        def interact(dialog):
            def result(text, handles=""):
                dialog.caption.delete("1.0", "end")
                dialog.caption.insert("1.0", text)
                dialog.tags.delete(0, "end")
                dialog.tags.insert(0, handles)
                dialog._run()
                return dialog.output.get("1.0", "end-1c")

            preview = result("MT-15 vs #R2", "@ktm")
            for expected in ("Credited  ·  Yamaha, KTM", "MT-15", "Caption", "#R2", "Hashtag", "Tagged"):
                self.assertIn(expected, preview)
            self.assertIn("Ambiguous", result("r2"))
            self.assertIn("Car-only", result("Maruti Suzuki SUV"))
            self.assertIn("Excluded by paid partnership", result("MT15 paid partnership"))
            dialog._close()

        with patch.object(manager, "_wait_for", side_effect=interact):
            manager._test_caption()
        self.assertIsNone(manager.result)
        self.assertEqual(len(groups[0]["terms"]), 1)


if __name__ == "__main__":
    unittest.main()
