"""Local brand and keyword editor. Only Save returns a draft to the caller."""
from __future__ import annotations

from copy import deepcopy
import re
from tkinter import messagebox, ttk

import customtkinter as ctk

from brand_rules import (
    PROFILE_NAME_LIMIT, TERM_KINDS, GroupMatcher, add_terms, default_groups, new_group, new_term, parse_context,
    term_key, validate_groups,
)
from ui_theme import (
    ACCENT_AMBER, ACCENT_CYAN, ACCENT_CYAN_SOFT, ACCENT_IG_PINK, ACCENT_IG_PINK_HOVER,
    ACCENT_ROSE, BORDER_STRONG, BORDER_SUBTLE, SURFACE_CANVAS, SURFACE_CARD,
    SURFACE_CARD_ELEVATED, SURFACE_SIDEBAR, TEXT_PRIMARY, TEXT_SECONDARY, UI_FONT,
)


def _button(parent, text, command, *, width=74, primary=False, color=TEXT_PRIMARY):
    return ctk.CTkButton(
        parent, text=text, width=width, height=28, command=command, font=(UI_FONT, 12, "bold"),
        fg_color=ACCENT_IG_PINK if primary else SURFACE_CARD_ELEVATED,
        hover_color=ACCENT_IG_PINK_HOVER if primary else BORDER_STRONG,
        text_color=color, text_color_disabled=TEXT_SECONDARY,
    )


def _label(parent, text, *, strong=False, color=TEXT_SECONDARY):
    return ctk.CTkLabel(
        parent, text=text, height=20, width=1, anchor="w", text_color=color,
        font=(UI_FONT, 15, "bold") if strong else (UI_FONT, 12),
    )


def _entry(parent, placeholder=""):
    return ctk.CTkEntry(
        parent, width=100, height=28, font=(UI_FONT, 12), placeholder_text=placeholder,
        placeholder_text_color=TEXT_SECONDARY, fg_color=SURFACE_SIDEBAR,
        border_width=1, border_color=BORDER_STRONG,
    )


def _textbox(parent, height):
    return ctk.CTkTextbox(
        parent, wrap="word", font=(UI_FONT, 13), height=height, width=100,
        border_width=1, border_color=BORDER_STRONG, fg_color=SURFACE_SIDEBAR,
    )


def _display(box, text):
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("1.0", text)
    box.configure(state="disabled")
    box.yview_moveto(0)


def _tree(parent, columns):
    """Use native scrollable rows so large term lists stay inexpensive."""
    frame = ctk.CTkFrame(parent, fg_color=SURFACE_SIDEBAR)
    frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
    scale = frame._get_widget_scaling()
    style = ttk.Style(parent)
    style.layout("Rules.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure(
        "Rules.Treeview", font=(UI_FONT, -round(12 * scale)), rowheight=round(23 * scale),
        foreground=TEXT_PRIMARY, fieldbackground=SURFACE_SIDEBAR, background=SURFACE_SIDEBAR,
        borderwidth=0,
    )
    style.configure(
        "Rules.Treeview.Heading", font=(UI_FONT, -round(11 * scale), "bold"), padding=3,
        foreground=TEXT_SECONDARY, background=SURFACE_CARD_ELEVATED, borderwidth=0,
    )
    style.map("Rules.Treeview", background=[("selected", ACCENT_CYAN_SOFT)],
              foreground=[("selected", ACCENT_CYAN)])
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], height=2, show="headings",
                        selectmode="browse", style="Rules.Treeview")
    for name, width in columns:
        tree.heading(name, text=name, anchor="w")
        tree.column(name, width=round(width * scale), minwidth=round(34 * scale),
                    stretch=name == columns[0][0])
    tree.tag_configure("off", foreground=TEXT_SECONDARY)
    scroll = ctk.CTkScrollbar(frame, width=12, command=tree.yview, height=32)
    scroll.pack(side="right", fill="y")
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side="left", expand=True, fill="both")
    return tree


def _focus_row(tree, key):
    if key:
        tree.selection_set(key)
        tree.focus(key)
        tree.see(key)


class _Modal(ctk.CTkToplevel):
    def __init__(self, parent, title):
        super().__init__(parent, fg_color=SURFACE_CANVAS)
        self.title(title)
        self.transient(parent)
        self.bind("<Escape>", lambda _: self.destroy())

    def _open(self, width, height, minimum):
        # Tk reports pixels, but CTk scales the size (not the position) in geometry().
        self.update_idletasks()
        scale = self._get_window_scaling()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        width = min(width, int(sw / scale) - 26)
        height = min(height, int(sh / scale) - 80)
        self.minsize(min(width, minimum[0]), min(height, minimum[1]))
        room_x, room_y = sw - round(width * scale), sh - round(height * scale)
        parent = self.master
        x = parent.winfo_rootx() + (parent.winfo_width() - round(width * scale)) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - round(height * scale)) // 2
        x = max(0, min(x, room_x - 8))
        y = max(round(28 * scale), min(y, room_y - round(48 * scale)))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.grab_set()
        self.focus_set()

    def _wait_for(self, child):
        self.wait_window(child)
        self.grab_set()
        self.focus_set()

    def _details(self, title, lines):
        child = _Modal(self, title)
        _label(child, title, strong=True, color=TEXT_PRIMARY).pack(fill="x", padx=14, pady=12)
        _button(child, "Close", child.destroy).pack(side="bottom", anchor="e", padx=14, pady=12)
        output = _textbox(child, 180)
        output.pack(fill="both", expand=True, padx=14)
        _display(output, "\n\n".join(lines))
        child._open(560, 340, (360, 230))
        self._wait_for(child)


def _test_report(outcome):
    matches = outcome["brand_matches"]
    reasons = []
    if outcome["excluded_terms"]:
        reasons.append("Excluded by " + ", ".join(outcome["excluded_terms"]))
    if outcome["car_only"]:
        reasons.append("Car-only context filter")
    if outcome["off_context"]:
        reasons.append("No context word")
    if reasons:
        lines = ["No credit  ·  " + "  ·  ".join(reasons)]
    elif matches:
        lines = ["Credited  ·  " + ", ".join(m["brand_name"] for m in matches)]
    else:
        lines = ["No matching brand"]
    lines.extend("Review  ·  " + flag for flag in outcome["review_flags"])
    for match in matches:
        prefix = "Suppressed  ·  " if reasons else ""
        lines.append(f"\n{prefix}{match['brand_name']}  ·  {', '.join(match['matched_terms'])}")
        for hit in match["evidence"]:
            lines.append(f"  {hit['term']}  →  “{hit['observed']}”  ·  {hit['source']}")
    return "\n".join(lines)


class _CaptionTest(_Modal):
    def __init__(self, parent, matcher, caption, tags):
        super().__init__(parent, "Test a caption")
        self.matcher = matcher
        self.saved_text = (caption, tags)
        _label(self, "Test a caption", strong=True, color=TEXT_PRIMARY).pack(fill="x", padx=14, pady=(12, 0))
        _label(self, "Uses draft rules and current exclusions. A hit is a candidate reference.").pack(
            fill="x", padx=14, pady=(2, 6)
        )
        self.caption = _textbox(self, 82)
        self.caption.pack(fill="x", padx=14)
        self.caption.insert("1.0", caption)
        inputs = ctk.CTkFrame(self, fg_color="transparent")
        inputs.pack(fill="x", padx=14, pady=8)
        self.tags = _entry(inputs, "Optional tagged handles, separated by commas or spaces")
        self.tags.pack(side="left", fill="x", expand=True, padx=(0, 6))
        if tags:
            self.tags.insert(0, tags)
        _button(inputs, "Test", self._run, primary=True).pack(side="right")
        self.output = _textbox(self, 120)
        self.output.pack(fill="both", expand=True, padx=14)
        _display(self.output, "Paste a caption or enter tagged handles, then choose Test.")
        _button(self, "Close", self._close).pack(anchor="e", padx=14, pady=10)
        self.bind("<Control-Return>", self._run)
        self.bind("<Escape>", self._close)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._open(640, 500, (480, 365))
        self.caption.focus_set()

    def _inputs(self):
        return self.caption.get("1.0", "end-1c"), self.tags.get()

    def _run(self, _event=None):
        caption, tags = self._inputs()
        handles = [s.lstrip("@") for s in re.split(r"[,;\s]+", tags) if s.lstrip("@")]
        result = self.matcher.match({"caption": caption, "tagged_usernames": handles})
        _display(self.output, _test_report(result))
        return "break"

    def _close(self, _event=None):
        self.saved_text = self._inputs()
        self.destroy()


class ProfileDialog(_Modal):
    """Name a profile. build(name, copy) returns the new settings or raises ValueError."""

    def __init__(self, parent, title, build, *, initial="", copy_from=None):
        super().__init__(parent, title)
        self.result = None
        self.build = build
        _label(self, title, strong=True, color=TEXT_PRIMARY).pack(fill="x", padx=14, pady=(12, 6))
        self.name = _entry(self, f"e.g. Passenger Cars, up to {PROFILE_NAME_LIMIT} characters")
        self.name.pack(fill="x", padx=14)
        if initial:
            self.name.insert(0, initial)
        self.copy = None
        if copy_from:
            self.copy = ctk.CTkCheckBox(self, text="Start with a copy of the current profile", font=(UI_FONT, 12))
            self.copy.pack(anchor="w", padx=14, pady=(10, 0))
            hint = f"Leave this off to start empty. A copy includes every brand and exclusion in {copy_from}."
        else:
            hint = "Brands, keywords and exclusions stay the same."
        _label(self, hint).pack(fill="x", padx=14, pady=6)
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", side="bottom", padx=14, pady=12)
        _button(actions, "Create" if copy_from else "Rename", self._accept, primary=True).pack(side="right")
        _button(actions, "Cancel", self.destroy).pack(side="right", padx=6)
        self.name.bind("<Return>", self._accept)
        height = 194 if copy_from else 158
        self._open(560, height, (460, height))
        self.name.focus_set()
        if initial:
            self.name.select_range(0, "end")

    def _accept(self, _event=None):
        try:
            self.result = self.build(self.name.get(), bool(self.copy and self.copy.get()))
        except ValueError as error:
            messagebox.showwarning(self.title(), str(error), parent=self)
            return
        self.destroy()


class ContextDialog(_Modal):
    """Edit the words a post must also mention. Only Save returns a list."""

    def __init__(self, parent, entries, profile):
        super().__init__(parent, "Context words")
        self.result = None
        _label(self, f"Context words · {profile}", strong=True, color=TEXT_PRIMARY).pack(
            fill="x", padx=14, pady=(12, 0))
        _label(self, "With the filter on, a post counts only if it also mentions one of these.").pack(
            fill="x", padx=14, pady=(2, 6))
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(side="bottom", fill="x", padx=14, pady=12)
        _button(actions, "Save", self._save, primary=True).pack(side="right")
        _button(actions, "Cancel", self.destroy).pack(side="right", padx=6)
        _label(self, "One per line. bank* also finds longer words. -power bank stops that phrase counting.").pack(
            side="bottom", fill="x", padx=14, pady=(6, 0))
        self.words = _textbox(self, 200)
        self.words.pack(fill="both", expand=True, padx=14)
        self.words.insert("1.0", "\n".join(entries))
        self._open(600, 480, (480, 320))
        self.words.focus_set()

    def _save(self):
        try:
            self.result = parse_context(self.words.get("1.0", "end-1c"))
        except ValueError as error:
            messagebox.showwarning(self.title(), str(error), parent=self)
            return
        self.destroy()


class ImportDialog(_Modal):
    """Preview an import. result is "add", "replace" or None."""

    def __init__(self, parent, file_name, profile, add, replace):
        super().__init__(parent, "Import keywords")
        self.result = None
        _label(self, f"Import into {profile}", strong=True, color=TEXT_PRIMARY).pack(fill="x", padx=14, pady=(12, 0))
        _label(self, file_name).pack(fill="x", padx=14, pady=(2, 6))
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(side="bottom", fill="x", padx=14, pady=12)
        _button(actions, "Add", lambda: self._choose("add"), primary=True).pack(side="right")
        _button(actions, "Replace", lambda: self._choose("replace"), color=ACCENT_ROSE).pack(side="right", padx=6)
        _button(actions, "Cancel", self.destroy).pack(side="right")
        lines = [f"Add  ·  {add.added:,} new, {add.unchanged:,} already there. Nothing is removed.",
                 f"Replace  ·  {replace.added:,} new, {replace.unchanged:,} kept, {replace.removed:,} removed. "
                 "Export first if you want a copy of the current list.",
                 "Counts include excluded keywords and context words. Sheets missing from the file are left alone."]
        notes = list(dict.fromkeys([*add.skipped, *replace.skipped]))
        if notes:
            lines += [f"Skipped, please check  ·  {len(notes):,}",
                      "\n".join(notes)]
        self.report = _textbox(self, 160)
        self.report.pack(fill="both", expand=True, padx=14)
        _display(self.report, "\n\n".join(lines))
        self._open(620, 400, (460, 280))

    def _choose(self, choice):
        self.result = choice
        self.destroy()


class BrandManager(_Modal):
    """Manage a private copy of the rules, leaving persistence to the app."""

    def __init__(self, parent, groups, excluded_keywords, ignore_four_wheeler, *, notes=(), profile="",
                 two_wheeler_defaults=True, context=()):
        super().__init__(parent, "Manage brands & keywords" + (f" · {profile}" if profile else ""))
        self.result = None
        # The Yamaha starter set and the reset list only suit the original profile.
        self.two_wheeler_defaults = two_wheeler_defaults
        self.groups = deepcopy(groups)
        self.excluded_keywords = tuple(excluded_keywords)
        self.ignore_four_wheeler = ignore_four_wheeler
        self.context = tuple(context)
        self.current = None
        self.pending = {}
        self.test_text = ("", "")
        self._build(notes)
        self._refresh_brands()
        self._open(960, 610, (735, 390))
        (self.term_input if self.current else self.brand_query).focus_set()

    def _build(self, notes):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=9)
        heading = "Review brand migration" if notes else "Brands & keywords"
        _label(head, heading, strong=True, color=TEXT_PRIMARY).pack(side="left")
        _button(head, "Test a caption", self._test_caption, width=114, color=ACCENT_CYAN).pack(side="right")
        if notes:
            _button(head, "Migration notes", lambda: self._details("Migration notes", notes),
                    width=120, color=ACCENT_AMBER).pack(side="right", padx=8)

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(side="bottom", fill="x", padx=14, pady=10)
        if self.two_wheeler_defaults:
            _button(foot, "Reset all brands", self._reset, width=117).pack(side="left")
        hint = "Save creates a dated settings backup." if notes else "Changes stay in this draft until you save."
        _label(foot, hint).pack(side="left", padx=12)
        _button(foot, "Save", self._save, primary=True).pack(side="right")
        _button(foot, "Cancel", self.destroy).pack(side="right", padx=6)

        left = ctk.CTkFrame(self, fg_color=SURFACE_CARD, width=236)
        left.pack(fill="y", side="left", padx=(12, 8))
        left.pack_propagate(False)
        top = ctk.CTkFrame(left, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=9)
        _label(top, "Brands", strong=True, color=TEXT_PRIMARY).pack(side="left")
        _button(top, "+ New brand", self._create_brand, width=96).pack(side="right")
        self.brand_query = _entry(left, "Search brands")
        self.brand_query.pack(fill="x", padx=10, pady=(0, 8))
        self.brand_query.bind("<KeyRelease>", lambda _: self._refresh_brands())
        self.starter = _button(left, "Add Yamaha starter set", self._starter, color=ACCENT_CYAN)
        self.brands = _tree(left, [("Brand", 108), ("Active", 46), ("State", 46)])
        self.brands.bind("<<TreeviewSelect>>", self._brand_changed)

        right = ctk.CTkFrame(self, fg_color=SURFACE_CARD)
        right.pack(fill="both", expand=True, side="left", padx=(0, 12))
        top = ctk.CTkFrame(right, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=9)
        remove = _button(top, "Remove", self._remove_brand, width=68, color=ACCENT_ROSE)
        rename = _button(top, "Rename", self._rename_brand, width=68)
        self.brand_toggle = _button(top, "Disable", self._toggle_brand, width=68)
        for button in (remove, rename, self.brand_toggle):
            button.pack(side="right", padx=(5, 0))
        self.selected_name = _label(top, "", strong=True, color=TEXT_PRIMARY)
        self.selected_name.pack(side="left", fill="x", expand=True)

        add_row = ctk.CTkFrame(right, fg_color="transparent")
        add_row.pack(fill="x", padx=10)
        self.term_input = _textbox(add_row, 56)
        self.term_input.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.term_input.bind("<Return>", self._add_terms)
        add = _button(add_row, "Add terms", self._add_terms, width=86, color=ACCENT_CYAN)
        add.pack(side="right")
        self.brand_actions = [remove, rename, self.brand_toggle, add]
        self.feedback = _label(right, "")
        self.feedback.pack(fill="x", padx=10, pady=(2, 6))
        edit_row = ctk.CTkFrame(right, fg_color="transparent")
        edit_row.pack(fill="x", padx=10, pady=(0, 8))
        self.term_query = _entry(edit_row, "Search keywords")
        self.term_query.pack(side="left", fill="x", expand=True)
        self.term_query.bind("<KeyRelease>", lambda _: self._refresh_terms())
        self.term_toggle = _button(edit_row, "Disable", self._toggle_term, width=64)
        self.term_actions = [
            _button(edit_row, "Edit", self._edit_term, width=44), self.term_toggle,
            _button(edit_row, "Move…", self._move_term, width=62),
            _button(edit_row, "Remove", self._remove_term, width=68, color=ACCENT_ROSE),
        ]
        for button in self.term_actions:
            button.pack(side="left", padx=(5, 0))
        self.terms = _tree(right, [("Keyword", 170), ("Matching", 85), ("State", 74)])
        self.terms.bind("<<TreeviewSelect>>", lambda _: self._term_changed())
        self.terms.bind("<Double-Button-1>", lambda e: self._edit_term() if self.terms.identify_row(e.y) else None)

    def _remember_input(self):
        if self.current:
            key = self.current["id"]
            value = self.term_input.get("1.0", "end-1c")
            if value.strip():
                self.pending[key] = value
            else:
                self.pending.pop(key, None)

    def _brand_changed(self, _event):
        selected = self.brands.selection()
        if selected and (not self.current or selected[0] != self.current["id"]):
            self._select_brand(selected[0])

    def _select_brand(self, group_id):
        self._remember_input()
        self.current = next((g for g in self.groups if g["id"] == group_id), None)
        _focus_row(self.brands, group_id)
        self.term_input.configure(state="normal")
        self.term_input.delete("1.0", "end")
        self.term_input.insert("1.0", self.pending.get(group_id, ""))
        if self.term_query.get():
            self.term_query.delete(0, "end")
        self._refresh_header()
        self._refresh_terms()

    def _refresh_header(self):
        group = self.current
        state = "normal" if group else "disabled"
        for button in self.brand_actions:
            button.configure(state=state)
        self.term_input.configure(state=state)
        self.brand_toggle.configure(text="Enable" if group and not group["enabled"] else "Disable")
        self.selected_name.configure(text=group["name"] if group else "Choose a brand")
        if not group:
            hint = "Add a brand or clear your search to see more brands."
        elif not group["enabled"]:
            hint = "This brand is disabled. None of its keywords will match."
        else:
            hint = "Separate terms with commas or lines. Enter adds them. Shift+Enter starts a line."
        self.feedback.configure(text=hint, text_color=TEXT_SECONDARY)

    def _refresh_brands(self, select=None):
        if select and self.brand_query.get():
            self.brand_query.delete(0, "end")
        query = self.brand_query.get().strip().casefold()
        self.brands.delete(*self.brands.get_children())
        for group in self.groups:
            if query not in group["name"].casefold():
                continue
            count = sum(t["enabled"] for t in group["terms"]) if group["enabled"] else 0
            state = "On" if group["enabled"] else "Off"
            self.brands.insert("", "end", iid=group["id"], values=(group["name"], count, state),
                               tags=() if count else ("off",))
        if not self.two_wheeler_defaults or any(term_key(g["name"]) == "yamaha" for g in self.groups):
            self.starter.pack_forget()
        elif not self.starter.winfo_manager():
            self.starter.pack(before=self.brands.master, side="bottom", fill="x", padx=10, pady=(0, 10))
        current = self.current["id"] if self.current else None
        keys = self.brands.get_children()
        group_id = select or (current if current in keys else next(iter(keys), None))
        if not group_id or group_id != current:
            self._select_brand(group_id)
        else:
            _focus_row(self.brands, group_id)
            self._refresh_header()

    def _selected_term(self):
        selected = self.terms.selection()
        if selected and self.current:
            return next((t for t in self.current["terms"] if t["id"] == selected[0]), None)
        return None

    def _term_changed(self):
        term = self._selected_term()
        for button in self.term_actions:
            button.configure(state="normal" if term else "disabled")
        self.term_toggle.configure(text="Enable" if term and not term["enabled"] else "Disable")

    def _refresh_terms(self, select=None):
        query = term_key(self.term_query.get())
        self.terms.delete(*self.terms.get_children())
        for term in self.current["terms"] if self.current else []:
            if query not in term_key(term["text"]):
                continue
            state = "On" if term["enabled"] else "Off"
            values = (term["text"], term.get("kind", "auto").capitalize(), state)
            self.terms.insert("", "end", iid=term["id"], values=values,
                              tags=() if term["enabled"] else ("off",))
        keys = self.terms.get_children()
        _focus_row(self.terms, select if select in keys else next(iter(keys), None))
        self._term_changed()

    def _add_terms(self, event=None):
        if event and event.state & 1:  # Allow Shift+Enter to insert a newline.
            return None
        if not self.current:
            return "break"
        raw = self.term_input.get("1.0", "end-1c")
        count, duplicates, conflicts = add_terms(self.groups, self.current["id"], raw)
        self.term_input.delete("1.0", "end")
        self._remember_input()
        if count:
            if self.term_query.get():
                self.term_query.delete(0, "end")
            self._refresh_terms(self.current["terms"][-1]["id"])
            self._refresh_brands()
        summary = f"Added {count}  ·  Duplicates skipped {len(duplicates)}  ·  Conflicts {len(conflicts)}"
        self.feedback.configure(text=summary, text_color=ACCENT_AMBER if conflicts else ACCENT_CYAN)
        if duplicates or conflicts:
            self._details(summary, [*conflicts, *duplicates, "Use Move to change a keyword’s owner."])
        self.term_input.focus_set()
        return "break"

    def _toggle_brand(self):
        self.current["enabled"] = not self.current["enabled"]
        self._refresh_brands()

    def _toggle_term(self):
        term = self._selected_term()
        term["enabled"] = not term["enabled"]
        self._refresh_terms(term["id"])
        self._refresh_brands()

    def _remove_term(self):
        term = self._selected_term()
        if messagebox.askyesno("Remove keyword", f"Remove “{term['text']}” from {self.current['name']}? "
                               "You can disable it instead.", parent=self, default="no"):
            self.current["terms"].remove(term)
            self._refresh_terms()
            self._refresh_brands()

    def _remove_brand(self):
        group = self.current
        self._remember_input()
        prompt = (f"Remove “{group['name']}” and all {len(group['terms'])} of its keywords? "
                  "Disable the brand to keep its keywords for later.")
        if group["id"] in self.pending:
            prompt += "\n\nThis will also discard the unadded text for this brand."
        if messagebox.askyesno("Remove brand", prompt, parent=self, default="no"):
            self.groups.remove(group)
            self.pending.pop(group["id"], None)
            self.current = None
            self._refresh_brands()

    def _editor(self, title, prompt, initial, commit, *, kind=None, rename=False):
        """Keep invalid or conflicting changes in the dialog until corrected."""
        child = _Modal(self, title)
        _label(child, prompt, strong=True, color=TEXT_PRIMARY).pack(fill="x", padx=14, pady=(12, 6))
        entry = _entry(child)
        entry.pack(fill="x", padx=14)
        entry.insert(0, initial)
        if kind:
            option = ctk.CTkOptionMenu(child, values=list(TERM_KINDS), fg_color=SURFACE_CARD_ELEVATED,
                                       button_color=BORDER_STRONG, button_hover_color=ACCENT_CYAN_SOFT)
            option.set(kind)
            option.pack(anchor="w", padx=14, pady=8)
            hint = "Auto works for most models and phrases. Brand also finds name variants."
        elif rename:
            option = ctk.CTkCheckBox(child, text="Also add the new name as a keyword", font=(UI_FONT, 12))
            option.pack(anchor="w", padx=14, pady=8)
            hint = "All existing keywords and their settings will stay in place."
        else:
            hint = "The new name will also be the first searchable keyword."
        _label(child, hint).pack(fill="x", padx=14, pady=6)

        def accept(_event=None):
            try:
                commit(entry.get().strip(), option.get() if kind or rename else None)
            except ValueError as error:
                messagebox.showwarning(title, str(error), parent=child)
                return
            child.destroy()

        actions = ctk.CTkFrame(child, fg_color="transparent")
        actions.pack(fill="x", side="bottom", padx=14, pady=12)
        _button(actions, "Apply", accept, primary=True).pack(side="right")
        _button(actions, "Cancel", child.destroy).pack(side="right", padx=6)
        entry.bind("<Return>", accept)
        height = 194 if kind or rename else 148
        child._open(474, height, (460, height))
        entry.focus_set()
        entry.select_range(0, "end")
        self._wait_for(child)

    def _check_name(self, group):
        # Check only the edited brand so an unrelated migration conflict remains fixable.
        validate_groups([group])
        for other in self.groups:
            if other["id"] != group["id"]:
                validate_groups([{**other, "terms": []}, group])

    def _check_term(self, text, skip=None):
        for group in self.groups:
            for term in group["terms"]:
                if term is not skip and term_key(term["text"]) == term_key(text):
                    raise ValueError(f"“{text}” already belongs to {group['name']} as “{term['text']}”. "
                                     "Use Move to change its owner.")

    def _create_brand(self):
        def create(name, _option):
            group = new_group(name)
            self._check_name(group)
            self._check_term(name)
            self.groups.append(group)
            self._refresh_brands(group["id"])

        self._editor("Create brand", "New brand name", "", create)

    def _rename_brand(self):
        group = self.current

        def rename(name, add_name):
            candidate = {**group, "name": name}
            if add_name and not any(term_key(t["text"]) == term_key(name) for t in group["terms"]):
                self._check_term(name)
                candidate["terms"] = group["terms"] + [new_term(name, "brand")]
            self._check_name(candidate)
            group.update(candidate)
            self._refresh_brands(group["id"])
            self._refresh_terms()

        self._editor("Rename brand", "New display name", group["name"], rename, rename=True)

    def _edit_term(self):
        term = self._selected_term()
        if not term:
            return

        def edit(text, kind):
            candidate = new_term(text, kind)
            self._check_term(text, skip=term)
            term.update(text=candidate["text"], kind=candidate["kind"])
            if self.term_query.get():
                self.term_query.delete(0, "end")
            self._refresh_terms(term["id"])

        self._editor("Edit keyword", f"Keyword under {self.current['name']}", term["text"], edit,
                     kind=term.get("kind", "auto"))

    def _move_term(self):
        source, term = self.current, self._selected_term()
        targets = [g for g in self.groups if g is not source]
        if not targets:
            messagebox.showinfo("Move keyword", "Create another brand first, then select the keyword to move.",
                                parent=self)
            return
        child = _Modal(self, "Move keyword")
        _label(child, f"Move “{term['text']}” from {source['name']}", strong=True,
               color=TEXT_PRIMARY).pack(fill="x", padx=12, pady=10)
        query = _entry(child, "Find the destination brand")
        query.pack(fill="x", padx=10, pady=(0, 6))
        actions = ctk.CTkFrame(child, fg_color="transparent")
        actions.pack(side="bottom", fill="x", padx=12, pady=10)
        retire = ctk.CTkCheckBox(child, text="Remove the original brand once empty", font=(UI_FONT, 12))
        if len(source["terms"]) == 1:
            retire.pack(side="bottom", anchor="w", padx=12)
        destinations = _tree(child, [("Destination", 200), ("State", 75)])

        def refresh(_event=None):
            destinations.delete(*destinations.get_children())
            for g in targets:
                if query.get().casefold().strip() in g["name"].casefold():
                    destinations.insert("", "end", iid=g["id"], values=(g["name"], "On" if g["enabled"] else "Off"))

        def move():
            selected = destinations.selection()
            if not selected:
                messagebox.showinfo("Move keyword", "Select a destination brand.", parent=child)
                return
            target = next(g for g in targets if g["id"] == selected[0])
            self._remember_input()
            if retire.get() and source["id"] in self.pending:
                messagebox.showwarning("Unadded keywords", "Add or clear the pending text first, or leave the "
                                       "original brand in place.", parent=child)
                return
            duplicate = next((t for t in target["terms"] if term_key(t["text"]) == term_key(term["text"])), None)
            if duplicate:
                prompt = (f"“{term['text']}” already belongs to {target['name']} as “{duplicate['text']}”. "
                          "Merge the two spellings and keep the destination keyword’s settings?")
                if not messagebox.askyesno("Merge equivalent keywords", prompt, parent=child, default="no"):
                    return
                spellings = [duplicate["text"], *duplicate.get("legacy_spellings", []),
                             term["text"], *term.get("legacy_spellings", [])]
                duplicate["legacy_spellings"] = list(dict.fromkeys(spellings))
            else:
                target["terms"].append(term)
            source["terms"].remove(term)
            if retire.get() and not source["terms"]:
                self.groups.remove(source)
            self._refresh_brands(target["id"])
            self._refresh_terms((duplicate or term)["id"])
            child.destroy()

        query.bind("<KeyRelease>", refresh)
        refresh()
        _button(actions, "Move here", move, width=98, primary=True).pack(side="right")
        _button(actions, "Cancel", child.destroy).pack(side="right", padx=6)
        child._open(440, 395, (340, 285))
        query.focus_set()
        self._wait_for(child)

    def _starter(self):
        # New IDs keep a renamed original Yamaha group and its terms distinct.
        starter = new_group("Yamaha")
        try:
            self._check_term("Yamaha")
        except ValueError as error:
            messagebox.showwarning("Yamaha starter set", str(error), parent=self)
            return
        skipped = []
        for model in default_groups()[0]["terms"][1:]:
            try:
                self._check_term(model["text"])
                starter["terms"].append(new_term(model["text"], model["kind"]))
            except ValueError as error:
                skipped.append(str(error))
        terms = ", ".join(t["text"] for t in starter["terms"])
        prompt = "\n\n".join([f"Add a Yamaha brand with these searchable keywords?\n{terms}", *skipped])
        if messagebox.askyesno("Yamaha starter set", prompt, parent=self):
            self.groups.append(starter)
            self._refresh_brands(starter["id"])

    def _reset(self):
        if not messagebox.askyesno(
            "Reset all brands",
            "Replace every brand and keyword in this draft with the original defaults, including Yamaha, "
            "MT15 and R2? This also clears unadded text. Global exclusions and other settings stay unchanged.",
            parent=self, default="no",
        ):
            return
        self.groups = default_groups()
        self.pending.clear()
        self.current = None
        self._refresh_brands(self.groups[0]["id"])

    def _ready(self):
        self._remember_input()
        if self.pending:
            key = next(iter(self.pending))
            self._refresh_brands(key)
            self.term_input.focus_set()
            self.feedback.configure(text="Add or clear these pending terms before testing or saving.",
                                    text_color=ACCENT_AMBER)
            return False
        try:
            validate_groups(self.groups)
        except ValueError as error:
            messagebox.showwarning("Review your brands", str(error), parent=self)
            return False
        return True

    def _test_caption(self):
        if self._ready():
            matcher = GroupMatcher(self.groups, self.excluded_keywords, self.ignore_four_wheeler, self.context)
            dialog = _CaptionTest(self, matcher, *self.test_text)
            self._wait_for(dialog)
            self.test_text = dialog.saved_text

    def _save(self):
        if self._ready():
            self.result = self.groups
            self.destroy()
