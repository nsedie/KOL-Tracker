"""KOL Tracker for Instagram and Facebook."""
from __future__ import annotations

from pathlib import Path
import logging
import os
import queue
import random
import sys
import threading
import time
import webbrowser
from datetime import date, datetime
from tkinter import filedialog, font as tkfont, messagebox, ttk

import customtkinter as ctk
import pandas as pd
from PIL import Image

from excel_handler import AmbiguousColumnError, load_excel, save_creator_template, save_results
from brand_manager import BrandManager, ContextDialog, ImportDialog, ProfileDialog
from brand_rules import (
    DEFAULT_KEYWORDS, DEFAULT_PROFILE, active_context, active_profile, add_profile, load_settings, remove_profile,
    rename_profile, save_settings, switch_profile,
)
from keyword_file import export_name, plan_import, read_keywords, write_keywords
from reporting import account_key, write_facebook_cache
from social_urls import valid_social_url
from facebook_scraper import FacebookScraper
from scan_report import LIVE, OFFLINE, Report, Rules, input_rows, prepare_batch, rule_version, saved_report
from scraper import IgScraper
from ui_dialogs import ColumnMapperModal, DateRangePicker, SessionExpiredModal
from ui_theme import (
    ACCENT_AMBER,
    ACCENT_AMBER_SOFT,
    ACCENT_BLUE,
    ACCENT_CYAN,
    ACCENT_CYAN_SOFT,
    ACCENT_EMERALD,
    ACCENT_EMERALD_HOVER,
    ACCENT_IG_PINK,
    ACCENT_IG_PINK_HOVER,
    ACCENT_ROSE,
    ACCENT_ROSE_HOVER,
    ACCENT_ROSE_SOFT,
    BORDER_STRONG,
    BORDER_SUBTLE,
    MONO_FONT,
    SURFACE_CANVAS,
    SURFACE_CARD,
    SURFACE_CARD_ELEVATED,
    SURFACE_ROW_ALT,
    SURFACE_SIDEBAR,
    SURFACE_TERMINAL,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    UI_FONT,
    brand_color,
    compute_kpis,
    facebook_scan_feedback,
    filter_audit_rows,
    filter_mentions,
    format_compact,
    format_duration,
    summarize_brand_matrix,
)

IG, FB = "Instagram", "Facebook"
NETWORKS = (IG, FB)
NETWORK_COLORS = {IG: (ACCENT_IG_PINK, ACCENT_IG_PINK_HOVER), FB: ("#2464D2", "#1D52B2")}

VIEW_DETAILED = "Detailed Log"
VIEW_SUMMARY = "Summary Matrix"
VIEW_AUDIT = "Scan Audit"
COFFEE_URL = "https://buymeacoffee.com/nsedie"


def _default_base_dir() -> Path:
    """Keep installed profiles and settings outside the replaceable app files."""
    if getattr(sys, "frozen", False):
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / "KOL Tracker" / "Data"
    return Path(__file__).resolve().parent


def _unique_keywords(values: list[str]) -> list[str]:
    """Keep the first spelling of each term, in input order."""
    terms = {}
    for value in values:
        term = str(value).strip()
        if term:
            terms.setdefault(term.casefold(), term)
    return list(terms.values())


def _parse_scan_date(raw: str, label: str) -> date:
    value = raw.strip()
    try:
        if "/" in value:
            return datetime.strptime(value, "%d/%m/%Y").date()
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} must be a valid date in YYYY-MM-DD or DD/MM/YYYY format.") from None


def _initial_scan_dates(config: dict) -> tuple[date, date]:
    """Restore the exact range, including dates chosen through a relative preset."""
    saved = config.get("last_date_range")
    if isinstance(saved, dict):
        try:
            start = date.fromisoformat(saved.get("start", ""))
            end = date.fromisoformat(saved.get("end", ""))
            if start <= end:
                return start, end
        except (TypeError, ValueError):
            pass
    today = date.today()
    return date(today.year if today.month >= 10 else today.year - 1, 10, 1), today


def _extract_column_samples(path: str, columns: list[str]) -> dict[str, str]:
    """Read compact preview samples for ambiguous workbook columns."""
    samples: dict[str, str] = {}
    try:
        preview_df = pd.read_excel(path, nrows=10)
    except Exception:
        return samples
    for col in columns:
        if col not in preview_df.columns:
            continue
        vals = [str(v).strip() for v in preview_df[col].dropna().tolist() if str(v).strip()]
        if vals:
            sample = vals[0]
            samples[col] = sample if len(sample) <= 28 else f"{sample[:25]}..."
    return samples


class App(ctk.CTk):
    """Track Instagram and Facebook in one report with separate browser profiles."""

    def __init__(self, check_session_on_start: bool = True, *, base_dir=None):
        super().__init__(fg_color=SURFACE_CANVAS)
        self.title("KOL Tracker · Instagram and Facebook")
        # Leave room for the title bar and taskbar on high-DPI laptop displays.
        scale = self._get_window_scaling()
        width = min(1400, int(self.winfo_vrootwidth() / scale) - 24)
        height = min(880, int(self.winfo_vrootheight() / scale) - 90)
        self.compact_layout = height < 700
        self.narrow_layout = width < 1060
        self.geometry(f"{width}x{height}+{round(12 * scale)}+{round(8 * scale)}")
        self.minsize(min(1160, width), min(740, height))
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.base_dir = base_dir or str(_default_base_dir())
        self._date_save_timer = None
        self.brand_logo_image: ctk.CTkImage | None = None
        self._set_window_icon()
        try:
            self.config = self._load_config()
        except (ValueError, OSError, RecursionError):
            self.destroy()
            raise
        self._compiled_rules = None
        self.report = Report([])
        self._live_report = None
        self.local_busy = False
        self._runtime_timer = None
        self._date_buttons = []
        self._comparison = ""
        self._detail_rows = []
        self.session_dir = os.path.join(self.base_dir, "user_data")

        self.scraper = None
        self.accounts: list[dict] = []
        self.original_df = None
        self.input_meta: dict | None = None
        self.original_path: str | None = None
        self.sessions = {network: None for network in NETWORKS}
        self.login_pending = None
        self.pending_auto_resume = False
        self.session_widgets = {}
        self.onboard_buttons = {}

        self.is_scraping = False
        self.pause_requested = False
        self.terminal_expanded = True
        self.elapsed_seconds = 0.0
        self.scan_started_at: float | None = None

        self.active_view = VIEW_DETAILED
        self.search_var = ctk.StringVar(value="")
        self.network_filter_var = ctk.StringVar(value="All platforms")
        self.brand_filter_var = ctk.StringVar(value="All Brands")
        self.account_filter_var = ctk.StringVar(value="All Accounts")
        self.type_filter_var = ctk.StringVar(value="All Types")
        self.matches_only_var = ctk.BooleanVar(value=False)
        self.context_var = ctk.BooleanVar(value=self.config["context_only"])
        self.two_wheeler_var = ctk.BooleanVar(value=bool(self.config.get("two_wheeler_only", True)))

        self.browser_lock = threading.Lock()
        self.queue: queue.Queue = queue.Queue()

        self._configure_table_styles()
        self._build_ui()
        self._refresh_profiles()
        self._refresh_keywords()
        self._refresh_keywords(excluded=True)
        self._refresh_filter_options()
        self._refresh_kpis()
        self._sync_action_controls()
        self._sync_workspace_view()

        self.after(100, self._check_queue)
        if self.compact_layout:
            self._toggle_terminal()
        if check_session_on_start:
            self.after(500, self._startup)

    def _startup(self, offline=False):
        if self.migration_notes:
            self._manage_brands()
        if not offline:
            self._check_saved_session()

    def destroy(self):
        # A user may close the window immediately after typing the last digit.
        if self._date_save_timer is not None:
            self._remember_date_range()
        super().destroy()

    @property
    def is_logged_in(self):
        """Legacy Instagram session flag for single-platform callers."""
        return bool(self.sessions[IG])

    @is_logged_in.setter
    def is_logged_in(self, value):
        self.sessions[IG] = (self.sessions[IG] or IG) if value else None

    @property
    def results(self):
        return self.report.results

    @property
    def scan_log(self):
        return self.report.audit

    def _load_config(self) -> dict:
        path = Path(self.base_dir) / "config.json"
        if getattr(sys, "frozen", False) and not path.exists():
            seed = Path(sys._MEIPASS) / "installer" / "team-defaults.json"
            if not seed.is_file():
                raise FileNotFoundError("Missing team defaults. Reinstall KOL Tracker.")
            initial, _ = load_settings(seed)
            save_settings(path, initial)
        cfg, self.migration_notes = load_settings(path)
        return cfg

    def _rules(self, cfg):
        # Two profiles can hold identical rules, so the name is part of the identity.
        key = (rule_version(cfg), active_profile(cfg)["name"])
        if self._compiled_rules is None or key != (self._compiled_rules.version, self._compiled_rules.profile):
            self._compiled_rules = Rules(cfg)
        return self._compiled_rules

    def _report_names(self):
        if self.report.rules:
            return self.report.rules.names
        return [g["name"] for g in self.config["brand_groups"] if g["enabled"]]

    def _busy(self):
        return self.is_scraping or self.pause_requested or self.local_busy

    def _rules_locked(self):
        return self._busy() or bool(self.report.rules and self._has_pending_accounts())

    def _manage_brands(self):
        if self._rules_locked():
            return
        dialog = BrandManager(self, self.config["brand_groups"], self.config["excluded_keywords"],
                              self.config["two_wheeler_only"], notes=self.migration_notes,
                              profile=active_profile(self.config)["name"], context=active_context(self.config),
                              two_wheeler_defaults=self.config["active_profile"] == DEFAULT_PROFILE["id"])
        self.wait_window(dialog)
        if dialog.result is not None:
            self._save_config({**self.config, "brand_groups": dialog.result}, offer_reapply=True)

    def _refresh_profiles(self) -> None:
        """Show the saved profile, including after a cancelled or failed switch."""
        self.profile_menu.configure(values=[p["name"] for p in self.config["profiles"]])
        self.profile_menu.set(active_profile(self.config)["name"])
        self.two_wheeler_var.set(self.config["two_wheeler_only"])
        self._refresh_context()

    def _refresh_context(self) -> None:
        self.context_var.set(self.config["context_only"])
        count = len(self.config["context_keywords"])
        self.context_edit.configure(text=f"Edit words ({count})" if count else "Add words")

    def _profiles_locked(self):
        return self._rules_locked() or bool(self.migration_notes)

    def _save_profile(self, candidate, message, *, switching=True) -> bool:
        saved = self._save_config(candidate, offer_reapply=True, switching=switching)
        if saved:
            self._log(message)
        self._refresh_profiles()
        return saved

    def _on_profile_selected(self, name) -> None:
        target = next((p for p in self.config["profiles"] if p["name"] == name), None)
        if self._profiles_locked() or target is None or target["id"] == self.config["active_profile"]:
            self._refresh_profiles()
            return
        self._save_profile(switch_profile(self.config, target["id"]), f"Switched to the {name} profile.")

    def _new_profile(self) -> None:
        if self._profiles_locked():
            return
        dialog = ProfileDialog(self, "New industry profile",
                               lambda name, copy: add_profile(self.config, name, copy_current=copy),
                               copy_from=active_profile(self.config)["name"])
        self.wait_window(dialog)
        if dialog.result is None:
            return
        name = active_profile(dialog.result)["name"]
        if self._save_profile(dialog.result, f"Created the {name} profile.") and not self.config["brand_groups"]:
            self._manage_brands()

    def _rename_profile(self) -> None:
        if self._profiles_locked():
            return
        dialog = ProfileDialog(self, "Rename profile", lambda name, _copy: rename_profile(self.config, name),
                               initial=active_profile(self.config)["name"])
        self.wait_window(dialog)
        if dialog.result is not None:
            self._save_profile(dialog.result, f"Profile renamed to {active_profile(dialog.result)['name']}.")

    def _delete_profile(self) -> None:
        if self._profiles_locked() or len(self.config["profiles"]) < 2:
            return
        name = active_profile(self.config)["name"]
        candidate = remove_profile(self.config)
        if messagebox.askyesno(
            "Delete profile",
            f"Delete “{name}” with its {len(self.config['brand_groups'])} brands and "
            f"{len(self.config['excluded_keywords'])} exclusions? This cannot be undone.\n\n"
            f"The tracker will switch to “{active_profile(candidate)['name']}”. Saved posts and exported "
            "reports stay in place.", parent=self, default="no", icon="warning",
        ):
            self._save_profile(candidate, f"Deleted the {name} profile.")

    def _export_keywords(self) -> None:
        """Write the active profile's brands, exclusions and context words to Excel."""
        name = active_profile(self.config)["name"]
        path = filedialog.asksaveasfilename(
            title=f"Export keywords from {name}", initialfile=export_name(name, date.today()),
            defaultextension=".xlsx", filetypes=[("Excel workbook", "*.xlsx")])
        if not path:
            return
        try:
            write_keywords(path, self.config)
        except OSError as exc:
            messagebox.showerror("Cannot export keywords", f"{exc}\n\nIf the file is open in Excel, close it and retry.",
                                 parent=self)
            return
        self._log(f"Exported {name} keywords: {path}")
        messagebox.showinfo("Keywords exported", f"{name} keywords saved to:\n{path}", parent=self)

    def _import_keywords(self) -> None:
        """Preview a keyword workbook, then add it to the active profile or replace its lists."""
        if self._profiles_locked():
            return
        path = filedialog.askopenfilename(title="Import keywords", filetypes=[("Excel workbook", "*.xlsx")])
        if not path:
            return
        try:
            data = read_keywords(path)
            plans = {"add": plan_import(self.config, data, replace=False),
                     "replace": plan_import(self.config, data, replace=True)}
        except (OSError, ValueError) as exc:
            messagebox.showerror("Cannot import keywords", str(exc), parent=self)
            return
        name = active_profile(self.config)["name"]
        dialog = ImportDialog(self, os.path.basename(path), name, plans["add"], plans["replace"])
        self.wait_window(dialog)
        if dialog.result:
            plan = plans[dialog.result]
            self._save_profile(plan.settings, f"Imported keywords into {name} · {plan.added} new, {plan.removed} removed.",
                               switching=False)

    def _save_config(self, candidate, *, offer_reapply=False, switching=False) -> bool:
        """Validate a draft and commit settings before exposing any report changes."""
        if self._rules_locked() or (self.migration_notes and not offer_reapply):
            return False
        try:
            rules = self._rules(candidate)
            reapply = bool(self.report.rules and self.report.rules.version != rules.version)
            if switching and not rules.names:
                reapply = False  # A profile with no brands yet would only empty the report.
            if reapply and (offer_reapply or self.report.rules.groups != candidate["brand_groups"]):
                reapply = messagebox.askyesnocancel(
                    "Update this report?",
                    (f"Check all posts in the visible report against the {rules.profile} profile now?\n\n"
                     if switching else "Reapply saved rules to all posts in the visible report now?\n\n") +
                    "Yes updates results. No saves settings but keeps this report and its original Excel "
                    "columns until you click Reapply brand rules. Cancel leaves both unchanged.", parent=self,
                )
                if reapply is None:
                    return False
            candidate["tracked_keywords"] = rules.names.copy()
            backup = save_settings(Path(self.base_dir) / "config.json", candidate)
        except (ValueError, OSError, RecursionError) as exc:
            messagebox.showerror("Settings unchanged", f"{exc}\n\nCheck the settings and folder permissions. "
                                 "Restore a valid config.json backup if needed, then retry.", parent=self)
            return False
        self.config = candidate
        self.migration_notes = []
        if backup:
            self._log(f"Original settings backed up to {backup}")
        self._refresh_keywords()
        self._refresh_keywords(excluded=True)
        if reapply:
            self._reapply_rules()
        else:
            self._comparison = ""
            self._refresh_workspace()
        return True

    def _configure_table_styles(self) -> None:
        """Configure flat dark ttk.Treeview styles aligned with Figma surface tokens."""
        style = ttk.Style()
        style.theme_use("clam")
        style.layout("Dark.Treeview", [("Dark.Treeview.treearea", {"sticky": "nswe"})])
        style.configure(
            "Dark.Treeview",
            background=SURFACE_CARD,
            foreground=TEXT_PRIMARY,
            fieldbackground=SURFACE_CARD,
            bordercolor=SURFACE_CARD,
            borderwidth=0,
            rowheight=32,
            font=(UI_FONT, 10),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=SURFACE_CARD_ELEVATED,
            foreground=TEXT_SECONDARY,
            bordercolor=BORDER_SUBTLE,
            darkcolor=BORDER_SUBTLE,
            lightcolor=BORDER_SUBTLE,
            relief="flat",
            font=(UI_FONT, 9, "bold"),
            padding=(8, 7),
        )
        style.map("Dark.Treeview.Heading", background=[("active", BORDER_SUBTLE)])
        style.map(
            "Dark.Treeview",
            background=[("selected", BORDER_STRONG)],
            foreground=[("selected", TEXT_PRIMARY)],
        )

    def _build_ui(self) -> None:
        """Assemble the 2-column workspace: 320px dark sidebar + analytics workspace."""
        self.grid_columnconfigure(0, weight=0, minsize=320)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        sidebar_shell = ctk.CTkFrame(self, width=320, fg_color=SURFACE_SIDEBAR, corner_radius=0)
        sidebar_shell.grid(row=0, column=0, sticky="nsew")
        sidebar_shell.grid_propagate(False)
        sidebar_shell.grid_columnconfigure(0, weight=1)
        sidebar_shell.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkScrollableFrame(
            sidebar_shell,
            fg_color=SURFACE_SIDEBAR,
            scrollbar_button_color=BORDER_SUBTLE,
            scrollbar_button_hover_color=BORDER_STRONG,
            corner_radius=0,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew", padx=(10, 4), pady=8)
        ctk.CTkFrame(sidebar_shell, width=1, fg_color=BORDER_SUBTLE, corner_radius=0).grid(
            row=0, column=1, rowspan=2, sticky="ns"
        )

        self._build_sidebar_header()
        self._build_profile_card()
        self._build_session_card()
        self._build_workbook_card()
        self._build_scan_settings_panel()
        self._build_keyword_panel()
        self._build_scan_actions_panel()

        self.coffee_btn = ctk.CTkButton(
            sidebar_shell, text="☕  Buy me a coffee  ↗", command=self._open_coffee_page,
            width=168, height=32, corner_radius=8, font=(UI_FONT, 12, "bold"),
            fg_color="transparent", hover_color=ACCENT_AMBER_SOFT, text_color="#FFDD00",
        )
        self.coffee_btn.grid(row=1, column=0, pady=(0, 8))

        main = ctk.CTkFrame(self, fg_color=SURFACE_CANVAS, corner_radius=0)
        main.grid(row=0, column=1, sticky="nsew", padx=12 if self.compact_layout else 22,
                  pady=8 if self.compact_layout else 18)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(2, weight=1)

        self._build_kpi_strip(main)
        self._build_filter_toolbar(main)
        self._build_workspace_body(main)
        self._build_terminal_drawer(main)

    def _open_coffee_page(self) -> None:
        try:
            if webbrowser.open(COFFEE_URL):
                return
        except (OSError, webbrowser.Error):
            pass
        messagebox.showwarning(
            "Buy me a coffee", f"Couldn’t open your browser. You can visit\n{COFFEE_URL}", parent=self
        )

    def _asset_path(self, *parts: str) -> str:
        """Resolve bundled or workspace asset paths cleanly."""
        root = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        candidate = os.path.join(root, "assets", *parts)
        return candidate if os.path.exists(candidate) else os.path.join(self.base_dir, "assets", *parts)

    def _set_window_icon(self) -> None:
        """Apply the Locobuzz application icon to the desktop titlebar/taskbar."""
        ico = self._asset_path("icon.ico")
        if os.path.exists(ico):
            try:
                self.iconbitmap(ico)
            except Exception:
                pass

    def _build_sidebar_header(self) -> None:
        """Build the `Header / Brand Logo` identity block with Locobuzz icon."""
        row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=(4, 12))

        logo_path = self._asset_path("locobuzz_icon.png")
        if os.path.exists(logo_path):
            pil_logo = Image.open(logo_path).convert("RGBA")
            self.brand_logo_image = ctk.CTkImage(light_image=pil_logo, dark_image=pil_logo, size=(36, 36))
            self.header_logo_label = ctk.CTkLabel(row, text="", image=self.brand_logo_image, width=36, height=36)
            self.header_logo_label.pack(side="left")
        else:
            badge = ctk.CTkFrame(row, width=36, height=36, fg_color="#09A0FF", corner_radius=9)
            badge.pack(side="left")
            badge.pack_propagate(False)
            self.header_logo_label = ctk.CTkLabel(badge, text="L", font=(UI_FONT, 14, "bold"), text_color=TEXT_PRIMARY)
            self.header_logo_label.place(relx=0.5, rely=0.5, anchor="center")

        titles = ctk.CTkFrame(row, fg_color="transparent")
        titles.pack(side="left", padx=(10, 0), fill="x", expand=True)
        ctk.CTkLabel(
            titles,
            text="KOL Tracker",
            font=(UI_FONT, 16, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            titles,
            text="Instagram  ·  Facebook",
            font=(UI_FONT, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        ).pack(fill="x")

    def _build_profile_card(self) -> None:
        """Switch between industries. Each profile has its own brands, exclusions and filter."""
        card = ctk.CTkFrame(self.sidebar, fg_color=SURFACE_CARD, border_width=1,
                            border_color=BORDER_SUBTLE, corner_radius=10)
        card.pack(fill="x", padx=4, pady=(0, 10))
        ctk.CTkLabel(card, text="INDUSTRY PROFILE", font=(UI_FONT, 10, "bold"), height=18,
                     text_color=TEXT_MUTED, anchor="w").pack(fill="x", padx=12, pady=(8, 4))
        self.profile_menu = ctk.CTkOptionMenu(
            card, values=[""], command=self._on_profile_selected, height=32, dynamic_resizing=False,
            fg_color=SURFACE_CARD_ELEVATED, button_color=BORDER_STRONG, button_hover_color=ACCENT_CYAN_SOFT,
            text_color=TEXT_PRIMARY, dropdown_fg_color=SURFACE_CARD_ELEVATED, dropdown_text_color=TEXT_PRIMARY,
            dropdown_hover_color=BORDER_STRONG, font=(UI_FONT, 12, "bold"), dropdown_font=(UI_FONT, 12),
        )
        self.profile_menu.pack(fill="x", padx=12)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=(4, 6))
        self.profile_buttons = []
        for text, command, color in (("+ New", self._new_profile, ACCENT_CYAN),
                                     ("Rename", self._rename_profile, TEXT_SECONDARY),
                                     ("Delete", self._delete_profile, ACCENT_ROSE)):
            button = ctk.CTkButton(row, text=text, command=command, width=62, height=24, fg_color="transparent",
                                   hover_color=SURFACE_CARD_ELEVATED, text_color=color, font=(UI_FONT, 11))
            button.pack(side="left", padx=(0, 4))
            self.profile_buttons.append(button)
        row.pack_configure(pady=(4, 0))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=(0, 6))
        self.import_keywords_btn, self.export_keywords_btn = (
            ctk.CTkButton(row, text=text, command=command, width=112, height=24, fg_color="transparent",
                          hover_color=SURFACE_CARD_ELEVATED, text_color=TEXT_SECONDARY, font=(UI_FONT, 11))
            for text, command in (("Import keywords", self._import_keywords), ("Export keywords", self._export_keywords)))
        self.import_keywords_btn.pack(side="left", padx=(0, 4))
        self.export_keywords_btn.pack(side="left")

    def _build_session_card(self) -> None:
        self.session_card = ctk.CTkFrame(self.sidebar, fg_color=SURFACE_CARD, border_width=1,
                                         border_color=BORDER_SUBTLE, corner_radius=10)
        self.session_card.pack(fill="x", padx=4, pady=(0, 10))
        for network in NETWORKS:
            line = ctk.CTkFrame(self.session_card, fg_color="transparent")
            line.pack(fill="x", padx=12, pady=8)
            color, hover = NETWORK_COLORS[network]
            button = ctk.CTkButton(line, text="Sign in", command=lambda n=network: self._on_login(n),
                                   fg_color=color, hover_color=hover, text_color=TEXT_PRIMARY,
                                   font=(UI_FONT, 11, "bold"), height=30, width=86, corner_radius=7)
            button.pack(side="right")
            ctk.CTkLabel(line, text=network, font=(UI_FONT, 12, "bold"), height=18,
                         text_color=TEXT_PRIMARY, anchor="w").pack(fill="x")
            status = ctk.CTkLabel(line, text="Signed out", font=(UI_FONT, 11), height=17,
                                  text_color=TEXT_SECONDARY, anchor="w")
            status.pack(fill="x")
            self.session_widgets[network] = (status, button)
            if network == IG:
                ctk.CTkFrame(self.session_card, height=1, fg_color=BORDER_SUBTLE).pack(fill="x", padx=12)

    def _build_workbook_card(self) -> None:
        """Build `Card / Source Workbook` with Empty and Loaded feedback."""
        self.workbook_card = ctk.CTkFrame(
            self.sidebar,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        self.workbook_card.pack(fill="x", padx=4, pady=(0, 10))

        header = ctk.CTkFrame(self.workbook_card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            header,
            text="SOURCE WORKBOOK",
            font=(UI_FONT, 10, "bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        ).pack(side="left")

        self.upload_btn = ctk.CTkButton(
            header,
            text="Upload Excel",
            width=96,
            height=26,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 11, "bold"),
            command=self._on_upload,
        )
        self.upload_btn.pack(side="right")

        self.file_label = ctk.CTkLabel(
            self.workbook_card,
            text="No workbook selected",
            font=(UI_FONT, 12, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.file_label.pack(fill="x", padx=12)

        self.upload_count = ctk.CTkLabel(
            self.workbook_card,
            text="Excel · Instagram or Facebook profiles",
            font=(UI_FONT, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.upload_count.pack(fill="x", padx=12, pady=(2, 0))
        ctk.CTkButton(
            self.workbook_card, text="Save blank Excel template", height=24,
            anchor="w", width=160, fg_color="transparent", hover_color=SURFACE_CARD_ELEVATED,
            font=(UI_FONT, 11), text_color=ACCENT_CYAN, command=self._save_template,
        ).pack(anchor="w", padx=8, pady=(0, 6))
        self.scope_menu = ctk.CTkSegmentedButton(
            self.workbook_card, values=["Both", IG, FB], command=self._choose_scope, height=28,
            fg_color=SURFACE_SIDEBAR, selected_color="#264D78", selected_hover_color="#305F91",
            unselected_color=SURFACE_SIDEBAR, unselected_hover_color=SURFACE_CARD_ELEVATED,
            font=(UI_FONT, 11, "bold"),
        )

    def _build_scan_settings_panel(self) -> None:
        """Build `Panel / Scan Settings` with dates, Scan Speed, and Max Posts."""
        panel = ctk.CTkFrame(
            self.sidebar,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        panel.pack(fill="x", padx=4, pady=(0, 10))

        header = ctk.CTkFrame(panel, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 6))
        ctk.CTkLabel(header, text="Scan Settings", font=(UI_FONT, 13, "bold"), text_color=TEXT_PRIMARY).pack(
            side="left"
        )
        pick = ctk.CTkButton(
            header, text="Pick dates", command=self._open_date_picker, width=76, height=24,
            fg_color="transparent", text_color=ACCENT_CYAN, hover_color=SURFACE_CARD_ELEVATED,
            font=(UI_FONT, 11),
        )
        pick.pack(side="right")
        self._date_buttons.append(pick)

        dates = ctk.CTkFrame(panel, fg_color="transparent")
        dates.pack(fill="x", padx=12)
        dates.grid_columnconfigure((0, 1), weight=1, uniform="dates")

        default_start, default_end = _initial_scan_dates(self.config)
        self.start_date = self._date_field(dates, "Start Date", default_start, edit_end=False)
        self.end_date = self._date_field(dates, "End Date", default_end, edit_end=True)
        self.date_feedback = ctk.CTkLabel(
            panel, text="", height=18, font=(UI_FONT, 10), anchor="w", justify="left", wraplength=240,
        )
        self.date_feedback.pack(fill="x", padx=12, pady=(2, 4))
        for field in (self.start_date, self.end_date):
            field.cget("textvariable").trace_add("write", self._show_date_feedback)
        self._show_date_feedback()

        ctk.CTkLabel(panel, text="Scan Speed", height=18, font=(UI_FONT, 10), text_color=TEXT_SECONDARY, anchor="w").pack(
            fill="x", padx=12, pady=(0, 4)
        )
        self.speed_combo = ctk.CTkSegmentedButton(
            panel,
            values=["Fast", "Balanced", "Safe"],
            height=30,
            fg_color=SURFACE_SIDEBAR,
            selected_color=SURFACE_CARD_ELEVATED,
            selected_hover_color=BORDER_STRONG,
            unselected_color=SURFACE_SIDEBAR,
            unselected_hover_color=SURFACE_ROW_ALT,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 11, "bold"),
            command=lambda _v: self._refresh_kpis(),
        )
        self.speed_combo.set("Balanced")
        self.speed_combo.pack(fill="x", padx=12, pady=(0, 8))

        ctk.CTkLabel(panel, text="Max Posts", height=18, font=(UI_FONT, 10), text_color=TEXT_SECONDARY, anchor="w").pack(
            fill="x", padx=12, pady=(0, 4)
        )
        self.max_posts_combo = ctk.CTkSegmentedButton(
            panel,
            values=["250", "500", "1000", "3000"],
            height=30,
            fg_color=SURFACE_SIDEBAR,
            selected_color=SURFACE_CARD_ELEVATED,
            selected_hover_color=BORDER_STRONG,
            unselected_color=SURFACE_SIDEBAR,
            unselected_hover_color=SURFACE_ROW_ALT,
            text_color=TEXT_PRIMARY,
            font=(MONO_FONT, 11, "bold"),
            command=lambda _v: self._refresh_kpis(),
        )
        self.max_posts_combo.set("500")
        self.max_posts_combo.pack(fill="x", padx=12, pady=(0, 12))

    def _date_field(self, parent, label: str, initial: date, *, edit_end: bool) -> ctk.CTkEntry:
        column = ctk.CTkFrame(parent, fg_color="transparent")
        column.grid(row=0, column=int(edit_end), sticky="ew", padx=(4, 0) if edit_end else (0, 4))
        ctk.CTkLabel(column, text=label, height=18, font=(UI_FONT, 11), text_color=TEXT_SECONDARY,
                     anchor="w").pack(fill="x", pady=(0, 3))
        box = ctk.CTkFrame(column, fg_color=SURFACE_SIDEBAR, border_width=1, border_color=BORDER_STRONG)
        box.pack(fill="x")
        entry = ctk.CTkEntry(
            box, width=80, height=26, textvariable=ctk.StringVar(value=initial.isoformat()),
            fg_color=SURFACE_SIDEBAR, border_width=0, text_color=TEXT_PRIMARY, font=(MONO_FONT, 12),
        )
        entry.pack(side="left", expand=True, fill="x", padx=(2, 0), pady=2)

        def open_calendar(_event=None):
            self._open_date_picker(edit_end=edit_end)

        entry.bind("<Alt-Down>", open_calendar)
        entry.bind("<Double-Button-1>", open_calendar)
        icon, font = ("\uE787", ("Segoe MDL2 Assets", 13)) if sys.platform == "win32" else ("▾", (UI_FONT, 15))
        pick = ctk.CTkButton(
            box, text=icon, font=font, command=open_calendar, width=26, height=26, fg_color="transparent",
            hover_color=BORDER_STRONG, text_color=ACCENT_CYAN,
        )
        pick.pack(side="right", padx=(0, 2))
        self._date_buttons.append(pick)
        return entry

    def _build_keyword_panel(self) -> None:
        """Only brand names and counts live here. All positive edits share one draft."""
        panel = ctk.CTkFrame(
            self.sidebar, fg_color=SURFACE_CARD, border_width=1, border_color=BORDER_SUBTLE, corner_radius=10,
        )
        panel.pack(fill="x", padx=4, pady=(0, 10))
        self.keywords_title_label = ctk.CTkLabel(
            panel, text="Tracked Brands", font=(UI_FONT, 13, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.keywords_title_label.pack(fill="x", padx=12, pady=(6, 2))
        self.manage_btn = ctk.CTkButton(
            panel, text="Manage brands & keywords", command=self._manage_brands, height=32,
            fg_color=ACCENT_CYAN_SOFT, hover_color="#164E63", text_color=ACCENT_CYAN,
            font=(UI_FONT, 12, "bold"),
        )
        self.manage_btn.pack(fill="x", padx=12, pady=(0, 6))
        self.rule_hint = ctk.CTkLabel(
            panel, text="", height=16, text_color=TEXT_SECONDARY, font=(UI_FONT, 11),
            justify="left", wraplength=244, anchor="w",
        )
        self.rule_hint.pack(fill="x", padx=12)
        self.brand_counts = ctk.CTkFrame(panel, fg_color="transparent")
        self.brand_counts.pack(fill="x", padx=12, pady=(4, 8))
        self.brand_counts.grid_columnconfigure((0, 1), weight=1, uniform="brands")
        ctk.CTkFrame(panel, height=1, fg_color=BORDER_SUBTLE).pack(fill="x", padx=12)
        top = ctk.CTkFrame(panel, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(6, 4))
        self.excluded_title = ctk.CTkLabel(top, text="", font=(UI_FONT, 13, "bold"), text_color=TEXT_PRIMARY)
        self.excluded_title.pack(side="left")
        reset = ctk.CTkButton(
            top, text="Clear all", width=54, height=22, fg_color="transparent",
            hover_color=SURFACE_CARD_ELEVATED, text_color=ACCENT_CYAN, font=(UI_FONT, 11),
            command=self._reset_keywords,
        )
        reset.pack(side="right")
        add_row = ctk.CTkFrame(panel, fg_color="transparent")
        add_row.pack(fill="x", padx=12)
        self.excluded_entry = ctk.CTkEntry(
            add_row, height=30, fg_color=SURFACE_SIDEBAR, border_width=1, border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY, placeholder_text="e.g. giveaway, paid partnership", font=(UI_FONT, 11),
        )
        self.excluded_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.excluded_entry.bind("<Return>", lambda _e: self._add_keywords())
        add = ctk.CTkButton(
            add_row, text="Exclude", width=60, height=30, fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG, border_width=1, border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY, font=(UI_FONT, 11, "bold"), command=self._add_keywords,
        )
        add.pack(side="right")
        self._exclusion_controls = [self.excluded_entry, add, reset]
        self._show_exclusions = False
        self.exclusion_toggle = ctk.CTkButton(
            panel, text="", height=24, fg_color="transparent", hover_color=SURFACE_CARD_ELEVATED,
            text_color=TEXT_SECONDARY, font=(UI_FONT, 11), anchor="w", command=self._toggle_exclusions,
        )
        self.exclusion_toggle.pack(fill="x", padx=10, pady=(2, 0))
        self.excluded_chips = ctk.CTkFrame(panel, fg_color="transparent", height=1)
        self.excluded_chips.pack(fill="x", padx=12, pady=(0, 6))
        ctk.CTkFrame(panel, height=1, fg_color=BORDER_SUBTLE).pack(fill="x", padx=12, pady=(0, 6))

        filter_row = ctk.CTkFrame(panel, fg_color="transparent")
        filter_row.pack(fill="x", padx=12, pady=(2, 12))
        labels = ctk.CTkFrame(filter_row, fg_color="transparent")
        labels.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            labels,
            text="2-Wheeler Context Filter",
            height=18,
            font=(UI_FONT, 11, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            labels,
            text="Ignore car/SUV-only posts",
            height=16,
            font=(UI_FONT, 10),
            text_color=TEXT_MUTED,
            anchor="w",
        ).pack(fill="x")

        self.two_wheeler_switch = ctk.CTkSwitch(
            filter_row,
            text="",
            width=42,
            switch_width=38,
            switch_height=20,
            variable=self.two_wheeler_var,
            fg_color=SURFACE_CARD_ELEVATED,
            progress_color=ACCENT_EMERALD,
            button_color=TEXT_PRIMARY,
            button_hover_color=TEXT_SECONDARY,
            command=self._on_toggle_two_wheeler,
        )
        self.two_wheeler_switch.pack(side="right")

        context_row = ctk.CTkFrame(panel, fg_color="transparent")
        context_row.pack(fill="x", padx=12, pady=(0, 12))
        labels = ctk.CTkFrame(context_row, fg_color="transparent")
        labels.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(labels, text="Context Words Filter", height=18, font=(UI_FONT, 11, "bold"),
                     text_color=TEXT_PRIMARY, anchor="w").pack(fill="x")
        ctk.CTkLabel(labels, text="Post must also mention one", height=16, font=(UI_FONT, 10),
                     text_color=TEXT_MUTED, anchor="w").pack(fill="x")
        self.context_edit = ctk.CTkButton(
            labels, text="Add words", command=self._edit_context, width=60, height=20, anchor="w",
            fg_color="transparent", hover_color=SURFACE_CARD_ELEVATED, text_color=ACCENT_CYAN, font=(UI_FONT, 11),
        )
        self.context_edit.pack(anchor="w")
        self.context_switch = ctk.CTkSwitch(
            context_row, text="", width=42, switch_width=38, switch_height=20, variable=self.context_var,
            fg_color=SURFACE_CARD_ELEVATED, progress_color=ACCENT_EMERALD, button_color=TEXT_PRIMARY,
            button_hover_color=TEXT_SECONDARY, command=self._on_toggle_context,
        )
        self.context_switch.pack(side="right")

    def _build_scan_actions_panel(self) -> None:
        """Build `Panel / Scan Actions` with Start/Stop, Pause/Resume, and Export."""
        panel = ctk.CTkFrame(
            self.sidebar,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        panel.pack(fill="x", padx=4, pady=(0, 8))

        ctk.CTkLabel(
            panel,
            text="Scan Actions",
            font=(UI_FONT, 13, "bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=12, pady=(10, 8))

        self.start_btn = ctk.CTkButton(
            panel,
            text="Start Scan",
            height=36,
            fg_color=ACCENT_IG_PINK,
            hover_color=ACCENT_IG_PINK_HOVER,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 12, "bold"),
            corner_radius=8,
            state="disabled",
            command=self._toggle_scan,
        )
        self.start_btn.pack(fill="x", padx=12, pady=(0, 8))

        mid = ctk.CTkFrame(panel, fg_color="transparent")
        mid.pack(fill="x", padx=12, pady=(0, 8))
        mid.grid_columnconfigure((0, 1), weight=1, uniform="actions")

        self.pause_btn = ctk.CTkButton(
            mid,
            text="Pause",
            height=32,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 11, "bold"),
            state="disabled",
            command=self._on_pause_click,
        )
        self.pause_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.resume_btn = ctk.CTkButton(
            mid,
            text="Resume",
            height=32,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 11, "bold"),
            state="disabled",
            command=self._on_resume_click,
        )
        self.resume_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self.export_btn = ctk.CTkButton(
            panel,
            text="Export .xlsx",
            height=34,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=ACCENT_CYAN_SOFT,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 12, "bold"),
            state="disabled",
            command=self._on_export,
        )
        self.export_btn.pack(fill="x", padx=12, pady=(0, 12))

    def _build_kpi_strip(self, parent: ctk.CTkFrame) -> None:
        """Build the 4-card header KPI strip matching the Figma workspace header."""
        strip = ctk.CTkFrame(parent, fg_color="transparent")
        compact = self.compact_layout
        strip.grid(row=0, column=0, sticky="ew", pady=(0, 6 if compact else 12))
        strip.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="kpi")

        specs = [
            ("accounts", "ACCOUNTS SCANNED", True),
            ("posts", "MATCHED POSTS", False),
            ("mentions", "BRAND MENTIONS", False),
            ("runtime", "SCAN RUNTIME", False),
        ]
        self.kpi_widgets: dict[str, dict] = {}
        for idx, (key, title, has_progress) in enumerate(specs):
            card = ctk.CTkFrame(
                strip,
                fg_color=SURFACE_CARD,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=10,
            )
            gap = 4 if compact else 8
            pad = (0 if idx == 0 else gap, 0 if idx == 3 else gap)
            card.grid(row=0, column=idx, sticky="nsew", padx=pad)

            heading = ctk.CTkLabel(
                card,
                text=title,
                height=16 if compact else 28,
                font=(UI_FONT, 10, "bold"),
                text_color=TEXT_MUTED,
                anchor="w",
            )
            heading.pack(fill="x", padx=10, pady=(6, 0) if compact else (12, 4))

            val = ctk.CTkLabel(
                card,
                text="--" if key == "runtime" else ("0 / 0" if key == "accounts" else "0"),
                font=(UI_FONT, 19 if compact else 24, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            val.pack(fill="x", padx=10, pady=(0, 2) if compact else (0, 6 if has_progress else 10))

            pbar = None
            if has_progress:
                pbar = ctk.CTkProgressBar(
                    card,
                    height=6,
                    corner_radius=3,
                    fg_color=SURFACE_CARD_ELEVATED,
                    progress_color=ACCENT_EMERALD,
                )
                pbar.set(0)
                pbar.pack(fill="x", padx=10, pady=(0, 2 if compact else 6))

            sub = ctk.CTkLabel(
                card,
                text="",
                height=16 if compact else 28,
                font=(UI_FONT, 10),
                text_color=TEXT_MUTED,
                anchor="w",
            )
            sub.pack(fill="x", padx=10, pady=(0, 6 if compact else 12))
            self.kpi_widgets[key] = {"heading": heading, "value": val, "sub": sub, "bar": pbar}

    def _build_filter_toolbar(self, parent: ctk.CTkFrame) -> None:
        """Build `Toolbar / Table Filters` with view tabs, search, facets, and toggle."""
        bar = ctk.CTkFrame(
            parent,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        bar.grid(row=1, column=0, sticky="ew", pady=(0, 6 if self.compact_layout else 12))

        top_row = ctk.CTkFrame(bar, fg_color="transparent")
        top_row.pack(fill="x", padx=10, pady=(8, 4))

        self.view_tabs = ctk.CTkSegmentedButton(
            top_row,
            values=[VIEW_DETAILED, VIEW_SUMMARY, VIEW_AUDIT],
            height=30,
            fg_color=SURFACE_SIDEBAR,
            selected_color=SURFACE_CARD_ELEVATED,
            selected_hover_color=BORDER_STRONG,
            unselected_color=SURFACE_SIDEBAR,
            unselected_hover_color=SURFACE_ROW_ALT,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 11, "bold"),
            command=self._on_view_change,
        )
        self.view_tabs.set(VIEW_DETAILED)
        self.view_tabs.pack(side="left", padx=(0, 10))

        self.search_entry = ctk.CTkEntry(
            top_row,
            height=30,
            textvariable=self.search_var,
            placeholder_text="Search account, handle, caption, or URL...",
            fg_color=SURFACE_SIDEBAR,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 11),
        )
        self.search_entry.pack(side="left", fill="x", expand=True)

        bottom_row = ctk.CTkFrame(bar, fg_color="transparent")
        bottom_row.pack(fill="x", padx=10, pady=(2, 8))

        self.network_menu = ctk.CTkOptionMenu(
            top_row, values=["All platforms", IG, FB], variable=self.network_filter_var,
            width=116, height=28, dynamic_resizing=False, fg_color=SURFACE_SIDEBAR,
            button_color=SURFACE_CARD_ELEVATED, button_hover_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY, font=(UI_FONT, 11), command=self._on_network_filter,
        )
        self.network_menu.pack(side="right", padx=(6, 0))

        self.brand_menu = ctk.CTkOptionMenu(
            bottom_row,
            values=["All Brands"],
            variable=self.brand_filter_var,
            width=100 if self.narrow_layout else 122, dynamic_resizing=False,
            height=28,
            fg_color=SURFACE_SIDEBAR,
            button_color=SURFACE_CARD_ELEVATED,
            button_hover_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 11),
            command=lambda _v: self._refresh_table(),
        )
        self.brand_menu.pack(side="left", padx=(0, 6))

        self.account_menu = ctk.CTkOptionMenu(
            bottom_row,
            values=["All Accounts"],
            variable=self.account_filter_var,
            width=112 if self.narrow_layout else 136, dynamic_resizing=False,
            height=28,
            fg_color=SURFACE_SIDEBAR,
            button_color=SURFACE_CARD_ELEVATED,
            button_hover_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 11),
            command=lambda _v: self._refresh_table(),
        )
        self.account_menu.pack(side="left", padx=(0, 6))

        self.type_menu = ctk.CTkOptionMenu(
            bottom_row,
            values=["All Types", "Reel", "Post", "Carousel", "Video"],
            variable=self.type_filter_var,
            width=92 if self.narrow_layout else 108,
            height=28,
            fg_color=SURFACE_SIDEBAR,
            button_color=SURFACE_CARD_ELEVATED,
            button_hover_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 11),
            command=lambda _v: self._refresh_table(),
        )
        self.type_menu.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            bottom_row,
            text="Clear",
            width=46 if self.narrow_layout else 62,
            height=28,
            fg_color="transparent",
            hover_color=SURFACE_CARD_ELEVATED,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 10, "bold"),
            command=self._reset_filters,
        ).pack(side="left")

        self.matches_only_switch = ctk.CTkSwitch(
            bottom_row,
            text="",
            width=40,
            switch_width=36,
            switch_height=18,
            variable=self.matches_only_var,
            fg_color=SURFACE_SIDEBAR,
            progress_color=ACCENT_EMERALD,
            button_color=TEXT_PRIMARY,
            command=self._refresh_table,
        )
        self.matches_only_switch.pack(side="right")
        ctk.CTkLabel(bottom_row, text="Matches only", font=(UI_FONT, 11), text_color=TEXT_SECONDARY).pack(
            side="right", padx=(0, 6)
        )

        self.search_var.trace_add("write", lambda *_args: self._refresh_table())

    def _reset_filters(self) -> None:
        """Reset table search, facet dropdowns, and Matches-only toggle."""
        self.search_var.set("")
        self.network_filter_var.set("All platforms")
        self.brand_filter_var.set("All Brands")
        self.account_filter_var.set("All Accounts")
        self._refresh_filter_options()
        self.type_filter_var.set("All Types")
        self.matches_only_var.set(False)
        self._refresh_table()

    def _build_workspace_body(self, parent: ctk.CTkFrame) -> None:
        """Show a consistent report scope above all three table views."""
        self.workspace_container = ctk.CTkFrame(parent, fg_color="transparent")
        self.workspace_container.grid(row=2, column=0, sticky="nsew", pady=(0, 12))
        self.workspace_container.grid_columnconfigure(0, weight=1)
        self.workspace_container.grid_rowconfigure(0, weight=1)

        # Onboarding state (`02 · Empty / Onboarding State`)
        self.onboarding_card = ctk.CTkFrame(
            self.workspace_container,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=12,
        )
        inner = ctk.CTkFrame(self.onboarding_card, fg_color="transparent")
        inner.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.92)

        ctk.CTkLabel(
            inner,
            text="Track brand mentions across platforms",
            font=(UI_FONT, 20, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(pady=(0, 6))
        ctk.CTkLabel(
            inner,
            text="Start with an Excel list of Instagram profiles, Facebook Pages or both.",
            font=(UI_FONT, 12),
            text_color=TEXT_SECONDARY,
        ).pack(pady=(0, 20))

        steps_grid = ctk.CTkFrame(inner, fg_color="transparent")
        steps_grid.pack(fill="x", padx=16, pady=(0, 20))
        steps_grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="steps")

        step_items = [
            ("1. Upload Excel", "Use a profile link per row or separate Instagram and Facebook columns."),
            ("2. Sign in", "Connect the platforms you want to scan. Saved posts work offline."),
            ("3. Run a scan", "Choose dates and keywords, then export results to Excel."),
        ]
        for idx, (heading, desc) in enumerate(step_items):
            box = ctk.CTkFrame(
                steps_grid,
                fg_color=SURFACE_SIDEBAR,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=10,
            )
            box.grid(row=0, column=idx, sticky="nsew", padx=6)
            ctk.CTkLabel(
                box,
                text=heading,
                font=(UI_FONT, 13, "bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(fill="x", padx=14, pady=(14, 4))
            ctk.CTkLabel(
                box,
                text=desc,
                font=(UI_FONT, 11),
                text_color=TEXT_SECONDARY,
                wraplength=180,
                justify="left",
                anchor="w",
            ).pack(fill="x", padx=14, pady=(0, 14))

        ctas = ctk.CTkFrame(inner, fg_color="transparent")
        ctas.pack()
        ctk.CTkButton(
            ctas,
            text="Upload Excel",
            width=125 if self.narrow_layout else 156,
            height=36,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 12, "bold"),
            command=self._on_upload,
        ).pack(side="left", padx=6)
        for network in NETWORKS:
            color, hover = NETWORK_COLORS[network]
            button = ctk.CTkButton(
                ctas, text=f"Sign in to {network}", width=135 if self.narrow_layout else 156, height=36, fg_color=color,
                hover_color=hover, text_color=TEXT_PRIMARY, font=(UI_FONT, 12, "bold"),
                command=lambda n=network: self._on_login(n),
            )
            button.pack(side="left", padx=6)
            self.onboard_buttons[network] = button

        # Data table card (`Detailed Log` / `Summary Matrix` / `Scan Audit`)
        self.table_card = ctk.CTkFrame(
            self.workspace_container,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        self.table_card.grid_columnconfigure(0, weight=1)
        self.table_card.grid_rowconfigure(1, weight=1)

        meta_bar = ctk.CTkFrame(self.table_card, fg_color="transparent")
        meta_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 4))
        self.table_status_label = ctk.CTkLabel(
            meta_bar,
            text="Showing 0 rows",
            font=(UI_FONT, 11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.table_status_label.pack(side="top" if self.narrow_layout else "left", anchor="w")

        def action(label, command):
            button = ctk.CTkButton(
                meta_bar, text=label, command=command, width=88, height=26,
                fg_color=SURFACE_CARD_ELEVATED, hover_color=BORDER_STRONG,
                text_color=ACCENT_CYAN, font=(UI_FONT, 11, "bold"),
            )
            button.pack(side="right", padx=(4, 0))
            return button

        self.local_btn = action("Reanalyse saved posts", self._reanalyse_saved)
        self.reapply_btn = action("Reapply brand rules", self._reapply_rules)
        self.return_btn = action("Back to live report", self._return_live)
        self.return_btn.pack_forget()
        self.details_btn = action("View evidence", self._show_evidence)
        self.report_label = ctk.CTkLabel(
            self.table_card, text="", anchor="w", justify="left", text_color=TEXT_SECONDARY,
            height=18, font=(UI_FONT, 11),
        )
        self.report_label.grid(row=3, column=0, columnspan=2, sticky="ew", padx=12, pady=(2, 6))
        self.table_card.bind("<Configure>", lambda event: self.report_label.configure(
            wraplength=max(240, int(event.width / self.report_label._get_widget_scaling()) - 30)
        ))

        self.tree = ttk.Treeview(self.table_card, show="headings", style="Dark.Treeview")
        self.tree.grid(row=1, column=0, sticky="nsew", padx=(8, 0), pady=(0, 6))
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Return>", lambda _event: self._show_evidence())

        self.tree_vscroll = ttk.Scrollbar(self.table_card, orient="vertical", command=self.tree.yview)
        self.tree_vscroll.grid(row=1, column=1, sticky="ns", padx=(0, 6), pady=(0, 6))
        self.tree_hscroll = ttk.Scrollbar(self.table_card, orient="horizontal", command=self.tree.xview)
        self.tree_hscroll.grid(row=2, column=0, sticky="ew", padx=(8, 0), pady=(0, 6))
        self.tree.configure(yscrollcommand=self.tree_vscroll.set, xscrollcommand=self.tree_hscroll.set)

        self.tree.tag_configure("even", background=SURFACE_CARD, foreground=TEXT_PRIMARY)
        self.tree.tag_configure("odd", background=SURFACE_ROW_ALT, foreground=TEXT_PRIMARY)
        self.tree.tag_configure("audit_success", background=SURFACE_CARD, foreground=ACCENT_EMERALD)
        self.tree.tag_configure("audit_warn", background=SURFACE_ROW_ALT, foreground=ACCENT_AMBER)
        self.tree.tag_configure("audit_error", background=SURFACE_CARD, foreground=ACCENT_ROSE)
        self.tree.tag_configure("audit_pending", background=SURFACE_ROW_ALT, foreground=TEXT_SECONDARY)

    def _build_terminal_drawer(self, parent: ctk.CTkFrame) -> None:
        """Build the collapsible `Activity Logs` dark terminal drawer."""
        self.terminal_card = ctk.CTkFrame(
            parent,
            fg_color=SURFACE_TERMINAL,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
        )
        self.terminal_card.grid(row=3, column=0, sticky="ew")

        bar = ctk.CTkFrame(self.terminal_card, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=(6, 4))
        ctk.CTkLabel(
            bar,
            text=">_ Activity Logs",
            font=(MONO_FONT, 11, "bold"),
            text_color=TEXT_SECONDARY,
        ).pack(side="left")

        self.terminal_summary_label = ctk.CTkLabel(
            bar,
            text="Ready",
            font=(MONO_FONT, 10),
            text_color=TEXT_MUTED,
        )
        self.terminal_summary_label.pack(side="left", padx=(10, 0))

        self.terminal_toggle_btn = ctk.CTkButton(
            bar,
            text="Collapse ▾",
            width=84,
            height=22,
            fg_color=SURFACE_CARD,
            hover_color=SURFACE_CARD_ELEVATED,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 10, "bold"),
            command=self._toggle_terminal,
        )
        self.terminal_toggle_btn.pack(side="right")

        self.log_box = ctk.CTkTextbox(
            self.terminal_card,
            height=42 if self.compact_layout else 96,
            fg_color=SURFACE_TERMINAL,
            border_width=0,
            text_color=TEXT_SECONDARY,
            font=(MONO_FONT, 11),
            state="disabled",
        )
        self.log_box.pack(fill="x", padx=8, pady=(0, 8))
        self.log_box._textbox.tag_config("INFO", foreground=TEXT_SECONDARY)
        self.log_box._textbox.tag_config("MATCH", foreground=ACCENT_EMERALD)
        self.log_box._textbox.tag_config("WARN", foreground=ACCENT_AMBER)
        self.log_box._textbox.tag_config("ERR", foreground=ACCENT_ROSE)

    def _toggle_terminal(self) -> None:
        """Toggle visibility of the monospace Activity Logs drawer."""
        self.terminal_expanded = not self.terminal_expanded
        if self.terminal_expanded:
            self.log_box.pack(fill="x", padx=8, pady=(0, 8))
            self.terminal_toggle_btn.configure(text="Collapse ▾")
        else:
            self.log_box.pack_forget()
            self.terminal_toggle_btn.configure(text="Expand ▸")

    def _toggle_exclusions(self):
        self._show_exclusions = not self._show_exclusions
        self._refresh_keywords(excluded=True)
        self._sync_action_controls()

    def _refresh_keywords(self, *, excluded: bool = False) -> None:
        if not excluded:
            groups = self.config["brand_groups"]
            self.keywords_title_label.configure(text=f"Tracked Brands ({len(groups)})")
            for child in self.brand_counts.winfo_children():
                child.destroy()
            for idx, group in enumerate(groups):
                count = sum(term["enabled"] for term in group["terms"]) if group["enabled"] else 0
                note = str(count) if group["enabled"] else "off"
                name = group["name"]
                ctk.CTkLabel(
                    self.brand_counts, text=f"{name}  ·  {note}", height=20, font=(UI_FONT, 11, "bold"),
                    text_color=brand_color(name) if count else TEXT_MUTED, anchor="w", justify="left",
                    wraplength=119,
                ).grid(row=idx // 2, column=idx % 2, sticky="ew", padx=2)
            return
        keywords = self.config["excluded_keywords"]
        self.excluded_title.configure(text=f"Excluded Keywords ({len(keywords)})")
        self.exclusion_toggle.configure(text=("Hide exclusions ▴" if self._show_exclusions else "Show exclusions ▾")
                                        if keywords else "Matching posts are skipped entirely.")
        container = self.excluded_chips
        self._exclude_remove_buttons = []
        for child in container.winfo_children():
            child.destroy()
        if not keywords or not self._show_exclusions:
            container.configure(height=1)
            return
        scaling = container._get_widget_scaling()
        measurer = tkfont.Font(family=UI_FONT, size=-round(11 * scaling), weight="bold")
        available = container.winfo_width() / scaling
        if available < 40:
            available = 248
        used = 0
        for kw in keywords:
            width = measurer.measure(kw) / scaling + 54
            if not used or used + width > available:
                row = ctk.CTkFrame(container, fg_color="transparent")
                row.pack(fill="x", pady=2)
                used = 0
            pill = ctk.CTkFrame(
                row, fg_color=ACCENT_ROSE_SOFT,
                border_width=1, border_color=BORDER_STRONG, corner_radius=8,
            )
            pill.pack(side="left", padx=(0, 5))
            ctk.CTkLabel(
                pill, text="●", height=18, font=(UI_FONT, 9),
                text_color=ACCENT_ROSE,
            ).pack(side="left", padx=(8, 4), pady=3)
            ctk.CTkLabel(
                pill, text=kw, height=18, font=(UI_FONT, 11, "bold"), text_color=TEXT_PRIMARY,
                wraplength=max(60, int(available - 56)),
            ).pack(side="left", pady=3)
            remove = ctk.CTkButton(
                pill, text="×", width=18, height=18, fg_color="transparent",
                hover_color=BORDER_STRONG, text_color=TEXT_SECONDARY, font=(UI_FONT, 12, "bold"),
                command=lambda target=kw: self._remove_keyword_value(target),
            )
            remove.pack(side="left", padx=(2, 4), pady=2)
            self._exclude_remove_buttons.append(remove)
            used += width

    def _set_keywords(self, values: list[str], *, excluded: bool = True) -> bool:
        """Retain the global exclusions workflow without a second list of positive rules."""
        if not excluded:
            raise ValueError("Edit positive rules in Manage brands & keywords.")
        return self._save_config({**self.config, "excluded_keywords": _unique_keywords(values)})

    def _add_keywords(self, *, excluded: bool = True) -> None:
        added = _unique_keywords(self.excluded_entry.get().split(","))
        if not added or self.excluded_entry.cget("state") == "disabled":
            return
        if self._set_keywords(self.config["excluded_keywords"] + added, excluded=excluded):
            self.excluded_entry.delete(0, "end")
            self._show_exclusions = True
            self._refresh_keywords(excluded=True)

    def _remove_keyword_value(self, keyword: str, *, excluded: bool = True) -> None:
        self._set_keywords([k for k in self.config["excluded_keywords"] if k.casefold() != keyword.casefold()],
                           excluded=excluded)

    def _reset_keywords(self, *, excluded: bool = True) -> None:
        self._set_keywords([], excluded=excluded)

    def _on_toggle_two_wheeler(self) -> None:
        enabled = bool(self.two_wheeler_var.get())
        if not self._save_config({**self.config, "two_wheeler_only": enabled}):
            self.two_wheeler_var.set(self.config["two_wheeler_only"])
        else:
            self._log("2-Wheeler Context Filter " + ("enabled." if enabled else "disabled."))

    def _on_toggle_context(self) -> None:
        enabled = bool(self.context_var.get())
        if enabled and not self.config["context_keywords"]:
            self._edit_context()  # Nothing to filter by yet. Saving words also turns it on.
        elif self._save_config({**self.config, "context_only": enabled}):
            self._log("Context Words Filter " + ("enabled." if enabled else "disabled."))
        self._refresh_context()

    def _edit_context(self) -> None:
        if self._profiles_locked():
            return
        words = self.config["context_keywords"]
        dialog = ContextDialog(self, words, active_profile(self.config)["name"])
        self.wait_window(dialog)
        if dialog.result is not None:
            # The first list turns the filter on, and an empty one turns it off.
            enabled = bool(dialog.result) and (self.config["context_only"] or not words)
            if self._save_config({**self.config, "context_keywords": dialog.result, "context_only": enabled}):
                self._log(f"Saved {len(dialog.result)} context words. Filter {'on' if enabled else 'off'}.")
        self._refresh_context()

    def _log(self, message: str, level: str | None = None) -> None:
        """Append a timestamped entry to the Activity Logs drawer with tag color."""
        if level is None:
            low = message.lower()
            if "expired" in low or "error" in low or "failed" in low:
                level = "ERR"
            elif "matched" in low or "match:" in low:
                level = "MATCH"
            elif "skip" in low or "pause" in low or "warn" in low:
                level = "WARN"
            else:
                level = "INFO"
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] [{level:<5}] {message}\n"
        self.log_box.configure(state="normal")
        self.log_box._textbox.insert("end", line, level)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")
        preview = message if len(message) <= 68 else f"{message[:65]}..."
        self.terminal_summary_label.configure(text=preview)

    def _on_network_filter(self, _network):
        self.account_filter_var.set("All Accounts")
        self._refresh_filter_options()
        self._refresh_table()

    def _refresh_filter_options(self) -> None:
        """Synchronize Brand and Account filter menus with current workspace state."""
        brands = ["All Brands", *self._report_names()]
        self.brand_menu.configure(values=brands)
        if self.brand_filter_var.get() not in brands:
            self.brand_filter_var.set("All Brands")

        platform = self.network_filter_var.get()
        account_opts = ["All Accounts"]
        for item in self.accounts:
            network = item.get("platform", IG)
            if item.get("username") and platform in ("All platforms", network):
                prefix = "FB · " if network == FB else "@"
                account_opts.append(prefix + item["username"])
        self.account_menu.configure(values=account_opts)
        if self.account_filter_var.get() not in account_opts:
            self.account_filter_var.set("All Accounts")

    def _refresh_kpis(self) -> None:
        """Recompute and paint all 4 header KPI cards."""
        live_elapsed = self.elapsed_seconds
        if self.is_scraping and self.scan_started_at is not None:
            live_elapsed += max(0.0, time.monotonic() - self.scan_started_at)
        kpis = compute_kpis(
            self.accounts,
            self.scan_log,
            self.results,
            live_elapsed,
            self.speed_combo.get(),
            self.max_posts_combo.get(),
            self.is_scraping,
            observations=self.report.observations if self.report.rules else None,
        )
        offline = self.report.mode == OFFLINE
        facebook = kpis["facebook_feedback"]
        self.kpi_widgets["accounts"]["heading"].configure(
            text="ACCOUNTS WITH DATA" if offline else ("ACCOUNTS CHECKED" if facebook.issues else "ACCOUNTS SCANNED")
        )
        self.kpi_widgets["accounts"]["value"].configure(text=kpis["accounts_value"])
        self.kpi_widgets["accounts"]["sub"].configure(
            text=kpis["accounts_sub"], text_color=ACCENT_AMBER if facebook.issues else TEXT_MUTED
        )
        bar = self.kpi_widgets["accounts"]["bar"]
        if bar is not None:
            bar.configure(progress_color=ACCENT_AMBER if facebook.issues else ACCENT_EMERALD)
            bar.set(kpis["progress"])

        rate = kpis["hit_rate"]
        rate_text = "Hit rate unavailable" if rate is None else f"{rate:.1f}% hit rate"
        self.kpi_widgets["posts"]["value"].configure(text=f"{kpis['matched_posts']:,}")
        self.kpi_widgets["posts"]["sub"].configure(text=f"{kpis['posts_value']} scanned pairs")
        self.kpi_widgets["mentions"]["value"].configure(text=kpis["mentions_value"])
        self.kpi_widgets["mentions"]["sub"].configure(text=rate_text)
        self.kpi_widgets["runtime"]["value"].configure(text="Offline" if offline else kpis["runtime_value"])
        self.kpi_widgets["runtime"]["sub"].configure(text="Saved posts" if offline else kpis["runtime_sub"])
        if not self.report.rules:
            missing = self._missing_sessions()
            tip = ("Sign in to " + " and ".join(missing) + " for a live scan. Saved posts work offline."
                   if missing else "Choose dates, then start a scan or reanalyse saved posts.")
            self.report_label.configure(text=tip, text_color=ACCENT_AMBER if missing else TEXT_SECONDARY)
            return
        pending = self.report.rules.version != rule_version(self.config)
        scope = f"{self.report.rules.profile}  ·  {self.report.mode}  ·  {self.report.start} to {self.report.end}  ·  Rules {self.report.rules.version}"
        if pending:
            scope += "  ·  New settings pending. Reapply to update."
        if offline:
            usable = sum(bool(r.get("posts_scanned")) for r in self.scan_log)
            count = len({r["post_id"] for r in self.report.observations.values()})
            scope += f"  ·  Usable data for {usable}/{len(self.accounts)} accounts, {count} posts. See Scan Audit."
        metrics = kpis["global_summary"]
        info = (f"Global matched views {format_compact(kpis['total_views'])}  ·  "
                f"Likes or reactions + comments {format_compact(kpis['total_engagement'])}  ·  "
                "Shared posts count once globally and once per creator.")
        if not offline and not facebook.notice and any(a.get("platform") == FB for a in self.accounts):
            scope += "  ·  Facebook covers visible feed posts only."
        if metrics.get("metric_note"):
            info += "  " + metrics["metric_note"]
        lines = [scope, info]
        if facebook.notice:
            lines.insert(0 if facebook.issues else 1, facebook.notice)
        if self._comparison:
            lines.append(self._comparison)
        self.report_label.configure(text="\n".join(lines),
                                    text_color=ACCENT_AMBER if offline or pending or facebook.issues else TEXT_SECONDARY)

    def _refresh_workspace(self):
        self._refresh_filter_options()
        self._refresh_kpis()
        self._sync_action_controls()
        self._sync_workspace_view()

    def _sync_workspace_view(self) -> None:
        """Toggle between Empty Onboarding state and the active Data Table card."""
        has_data = bool(self.accounts or self.results or self.scan_log)
        if has_data:
            self.onboarding_card.grid_forget()
            self.table_card.grid(row=0, column=0, sticky="nsew")
            self._refresh_table()
        else:
            self.table_card.grid_forget()
            self.onboarding_card.grid(row=0, column=0, sticky="nsew")

    def _on_view_change(self, selected_view: str) -> None:
        """Switch the main table mode (`Detailed Log`, `Summary Matrix`, `Scan Audit`)."""
        self.active_view = selected_view
        if bool(self.accounts or self.results or self.scan_log):
            self._refresh_table()

    def _configure_tree_columns(self, columns: list[tuple[str, str, int, bool, str]]) -> None:
        """Reconfigure Treeview columns for the active tab."""
        col_ids = [c[0] for c in columns]
        self.tree.configure(columns=col_ids)
        for col_id, heading, width, stretch, anchor in columns:
            self.tree.heading(col_id, text=heading)
            self.tree.column(col_id, width=width, minwidth=min(160 if stretch else 55, width),
                             stretch=stretch, anchor=anchor)

    def _refresh_table(self) -> None:
        """Render the active table tab using live filters and alternating row tags."""
        self.tree.delete(*self.tree.get_children())

        network = self.network_filter_var.get()
        search = self.search_var.get()
        brand = self.brand_filter_var.get()
        account = self.account_filter_var.get()
        post_type = self.type_filter_var.get()
        matches_only = bool(self.matches_only_var.get())

        self.details_btn.configure(state="normal" if self.active_view == VIEW_DETAILED else "disabled")
        self._detail_rows = []
        if self.active_view == VIEW_DETAILED:
            self._configure_tree_columns([
                ("platform", "PLATFORM", 92, False, "w"),
                ("account", "ACCOUNT", 130, False, "w"),
                ("brand", "BRAND", 110, False, "w"),
                ("matched_terms", "MATCHED KEYWORDS", 160, False, "w"),
                ("context", "MATCH CONTEXT", 144, False, "w"),
                ("observed", "OBSERVED", 154, False, "w"),
                ("review_flag", "REVIEW FLAG", 170, False, "w"),
                ("type", "TYPE", 84, False, "center"),
                ("date", "DATE", 92, False, "center"),
                ("likes", "LIKES / REACTIONS", 140, False, "e"),
                ("comments", "COMMENTS", 96, False, "e"),
                ("views", "VIEWS", 84, False, "e"),
                ("followers", "FOLLOWERS", 86, False, "e"),
                ("reposts", "REPOSTS", 80, False, "e"),
                ("shares", "SHARES", 76, False, "e"),
                ("caption", "CAPTION PREVIEW", 260, True, "w"),
                ("url", "POST URL", 210, True, "w"),
            ])
            rows = filter_mentions(self.results, search=search, brand=brand, account=account, post_type=post_type, network=network)
            self._detail_rows = rows
            for idx, r in enumerate(rows):
                caption_preview = " ".join(str(r.get("caption") or "").split())[:130]
                tag = "even" if idx % 2 == 0 else "odd"
                self.tree.insert(
                    "",
                    "end",
                    tags=(tag,),
                    values=(
                        r.get("platform", IG),
                        r.get("account"),
                        r.get("brand"),
                        r.get("matched_terms"),
                        r.get("context"),
                        r.get("observed"),
                        r.get("review_flag") or "",
                        r.get("post_type"),
                        r.get("publish_date"),
                        format_compact(r.get("likes")),
                        format_compact(r.get("comments")),
                        format_compact(r.get("views")),
                        format_compact(r.get("followers")),
                        format_compact(r.get("reposts")),
                        format_compact(r.get("shares")),
                        caption_preview,
                        r.get("post_url"),
                    ),
                )
            self.table_status_label.configure(text=f"{len(rows)} mention row" + ("" if len(rows) == 1 else "s"))

        elif self.active_view == VIEW_SUMMARY:
            keywords = self._report_names()
            cols = [
                ("platform", "PLATFORM", 92, False, "w"),
                ("account", "ACCOUNT", 140, True, "w"),
                ("username", "USERNAME / ID", 115, False, "w"),
            ]
            for idx, kw in enumerate(keywords):
                cols.append((f"kw_{idx}", kw, max(65, min(200, len(kw) * 9 + 20)), False, "e"))
            cols.extend([
                ("mentions", "MENTIONS", 88, False, "e"),
                ("matched", "MATCHED POSTS", 125, False, "e"),
                ("engagement", "ENGAGEMENT", 96, False, "e"),
                ("views", "TOTAL VIEWS", 96, False, "e"),
                ("note", "METRIC NOTES", 240, True, "w"),
            ])
            self._configure_tree_columns(cols)
            rows = summarize_brand_matrix(
                self.results, self.scan_log, keywords, search=search, account=account, matches_only=matches_only, network=network
            )
            for idx, r in enumerate(rows):
                tag = "even" if idx % 2 == 0 else "odd"
                kw_vals = [r["counts"].get(kw, 0) for kw in keywords]
                self.tree.insert(
                    "",
                    "end",
                    tags=(tag,),
                    values=(
                        r.get("platform", IG),
                        r["account"],
                        r["username"] if r.get("platform") == FB else f"@{r['username']}",
                        *kw_vals,
                        r["total_mentions"],
                        r["unique_matched_posts"],
                        format_compact(r["total_engagement"]),
                        format_compact(r["total_views"]),
                        r["metric_note"],
                    ),
                )
            self.table_status_label.configure(text=f"Accounts {len(rows)} · Brands {len(keywords)}")

        else:
            self._configure_tree_columns([
                ("platform", "PLATFORM", 92, False, "w"),
                ("account", "ACCOUNT NAME / INPUT", 170, True, "w"),
                ("username", "USERNAME / ID", 120, False, "w"),
                ("status", "STATUS", 185, False, "w"),
                ("posts", "POSTS SCANNED", 105, False, "e"),
                ("matches", "MENTIONS", 88, False, "e"),
                ("matched", "MATCHED POSTS", 125, False, "e"),
                ("error", "DETAILS / ERRORS", 260, True, "w"),
                ("url", "ACCOUNT URL", 210, True, "w"),
            ])
            rows = filter_audit_rows(self.scan_log, search=search, account=account, matches_only=matches_only, network=network)
            for r in rows:
                status = str(r.get("status") or "")
                if status.startswith("SUCCESS"):
                    tag = "audit_success"
                elif status.startswith(("SKIPPED", "PARTIAL")) or "Paused" in status:
                    tag = "audit_warn"
                elif status.startswith("FAILED"):
                    tag = "audit_error"
                else:
                    tag = "audit_pending"
                uname = r.get("username")
                self.tree.insert(
                    "",
                    "end",
                    tags=(tag,),
                    values=(
                        r.get("platform") or "—",
                        r.get("account_label") or r.get("input") or "—",
                        (uname if r.get("platform") == FB else f"@{uname}") if uname else "—",
                        status,
                        r.get("posts_scanned", 0),
                        r.get("matches", 0),
                        r.get("unique_matched_posts", 0),
                        r.get("error") or ("Completed" if status.startswith("SUCCESS") else ""),
                        r.get("url") or "",
                    ),
                )
            self.table_status_label.configure(text=f"Scan Audit · {len(rows)} rows")

    def _show_evidence(self):
        if self.active_view != VIEW_DETAILED or not self._detail_rows:
            return
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("View evidence", "Select a row in Detailed Log first.", parent=self)
            return
        row = self._detail_rows[self.tree.index(selection[0])]
        window = ctk.CTkToplevel(self, fg_color=SURFACE_CANVAS)
        window.title(f"{row['platform']} · {row['brand']} · {row['account']} · {row['post_id']}")
        window.transient(self)
        window.geometry(f"{min(640, int(self.winfo_width()/self._get_window_scaling())-32)}x"
                        f"{min(400, int(self.winfo_height()/self._get_window_scaling())-48)}")
        box = ctk.CTkTextbox(window, font=(UI_FONT, 13), wrap="word", fg_color=SURFACE_CARD)
        box.pack(fill="both", expand=True, padx=12, pady=12)
        parts = [f"{row['brand']}  ·  {row['matched_terms']}", row["evidence"] or row["match_sources"], row["review_flag"],
                 "Caption\n" + (row.get("caption") or "—"), row.get("post_url")]
        box.insert("1.0", "\n\n".join(part for part in parts if part))
        box.configure(state="disabled")
        window.bind("<Escape>", lambda _event: window.destroy())

    def _on_tree_double_click(self, _event) -> None:
        """Never treat arbitrary caption, brand or input text as a URL."""
        selected = self.tree.selection()
        if selected and self.active_view != VIEW_SUMMARY:
            url = self.tree.set(selected[0], "url")
            if valid_social_url(url):
                webbrowser.open(url)

    def _has_pending_accounts(self) -> bool:
        """Return True if valid loaded accounts still have PENDING audit rows."""
        return any(
            row.get("username") and str(row.get("status", "")).startswith("PENDING")
            for row in self.scan_log
        )

    def _has_paused_progress(self) -> bool:
        """Return True if scanning already started on some rows while others remain pending."""
        return bool(self.report.rules and self._has_pending_accounts())

    def _missing_sessions(self):
        needed = {r.get("platform", IG) for r in self.scan_log
                  if r.get("username") and str(r.get("status", "")).startswith("PENDING")}
        return [n for n in NETWORKS if n in needed and not self.sessions[n]]

    def _sync_session_card(self, network, state, username=None):
        status, button = self.session_widgets[network]
        connected = state == "connected"
        self.sessions[network] = (username or network) if connected else None
        if connected:
            text = f"@{username}" if username and username != network else "Connected"
            color = ACCENT_EMERALD
        elif state == "expired":
            text, color = "Session expired", ACCENT_ROSE
        elif state == "opening":
            text, color = "Sign in using Chrome", ACCENT_AMBER
        else:
            text, color = "Signed out", TEXT_SECONDARY
        status.configure(text=text, text_color=color)
        bg, hover = NETWORK_COLORS[network]
        button.configure(text="Re-login" if connected else "Sign in",
                         fg_color=SURFACE_CARD_ELEVATED if connected else bg,
                         hover_color=BORDER_STRONG if connected else hover)
        self.onboard_buttons[network].configure(
            text=f"✓ {network} connected" if connected else f"Sign in to {network}",
            fg_color=ACCENT_EMERALD if connected else bg, hover_color=ACCENT_EMERALD_HOVER if connected else hover)

    def _sync_action_controls(self) -> None:
        """Synchronize sidebar Start/Stop, Pause/Resume, Upload, and Export button states."""
        busy = self.is_scraping or self.pause_requested
        locked = self._rules_locked()
        offline = self.report.mode == OFFLINE
        state = "disabled" if locked else "normal"
        self.manage_btn.configure(state=state)
        profile_state = "disabled" if self._profiles_locked() else "normal"
        for widget in (self.profile_menu, *self.profile_buttons, self.import_keywords_btn):
            widget.configure(state=profile_state)
        if len(self.config["profiles"]) < 2:
            self.profile_buttons[-1].configure(state="disabled")
        for widget in [*self._date_buttons, self.start_date, self.end_date]:
            widget.configure(state=state)
        for widget in [*self._exclusion_controls, *self._exclude_remove_buttons, self.two_wheeler_switch,
                       self.context_switch, self.context_edit]:
            widget.configure(state="disabled" if self.migration_notes else state)
        if self.local_busy:
            hint = "Updating report locally…"
        elif locked:
            hint = "Profile, rules and dates are locked until the live scan finishes or you replace the workbook."
        elif self.migration_notes:
            hint = "Review and save the migration in Manage brands & keywords before scanning."
        else:
            hint = "Active keywords per brand"
        self.rule_hint.configure(text=hint, text_color=ACCENT_AMBER if locked or self.migration_notes else TEXT_SECONDARY)
        available = not (locked or self.migration_notes)
        self.local_btn.configure(state="normal" if available and self.accounts and self.input_meta else "disabled")
        self.reapply_btn.configure(state="normal" if available and self.report.rules else "disabled")
        if offline:
            if not self.return_btn.winfo_manager():
                self.return_btn.pack(side="right", padx=(4, 0))
            self.return_btn.configure(state=state)
        else:
            self.return_btn.pack_forget()
        self.scope_menu.configure(state="disabled" if self._busy() or self.report.rules or self.login_pending else "normal")
        for network in NETWORKS:
            login_state = "disabled" if self.login_pending or self._busy() else "normal"
            self.session_widgets[network][1].configure(state=login_state)
            self.onboard_buttons[network].configure(state=login_state)
        missing = self._missing_sessions()
        ready_to_scan = (not self.login_pending and not missing and self._has_pending_accounts()
                         and not offline and not self.local_busy and not self.migration_notes)
        has_exportable = bool(not self._busy() and self.original_df is not None and self.original_path
                              and self.report.rules and (self.results or any(
                                  row.get("username") and not row.get("duplicate")
                                  and not str(row.get("status", "")).startswith("PENDING") for row in self.scan_log
                              )))
        paused_mode = not self.is_scraping and self._has_paused_progress()

        if busy:
            if self.pause_requested:
                self.start_btn.configure(
                    text="Pausing…",
                    fg_color=SURFACE_CARD_ELEVATED,
                    hover_color=SURFACE_CARD_ELEVATED,
                    text_color=ACCENT_AMBER,
                    state="disabled",
                )
            else:
                self.start_btn.configure(
                    text="Stop Scan",
                    fg_color=ACCENT_ROSE,
                    hover_color=ACCENT_ROSE_HOVER,
                    text_color=TEXT_PRIMARY,
                    state="normal",
                )
            self.pause_btn.configure(state="disabled" if self.pause_requested else "normal", text_color=TEXT_PRIMARY)
            self.resume_btn.configure(state="disabled", text_color=TEXT_MUTED)
            self.upload_btn.configure(state="disabled")
        else:
            self.upload_btn.configure(state="disabled" if self.local_busy else "normal")
            self.pause_btn.configure(state="disabled", text_color=TEXT_MUTED)
            if paused_mode and ready_to_scan:
                self.start_btn.configure(
                    text="Resume Scan",
                    fg_color=ACCENT_EMERALD,
                    hover_color=ACCENT_EMERALD_HOVER,
                    text_color=SURFACE_CANVAS,
                    state="normal",
                )
                self.resume_btn.configure(state="normal", text_color=TEXT_PRIMARY)
            elif ready_to_scan:
                self.start_btn.configure(
                    text="Start Scan",
                    fg_color=NETWORK_COLORS[self.accounts[0].get("platform", IG)][0],
                    hover_color=NETWORK_COLORS[self.accounts[0].get("platform", IG)][1],
                    text_color=TEXT_PRIMARY,
                    state="normal",
                )
                self.resume_btn.configure(state="disabled", text_color=TEXT_MUTED)
            else:
                self.start_btn.configure(
                    text=("Sign in to " + " and ".join(missing)) if missing and not offline else "Start Scan",
                    fg_color=SURFACE_CARD_ELEVATED,
                    hover_color=SURFACE_CARD_ELEVATED,
                    text_color=TEXT_MUTED,
                    state="disabled",
                )
                self.resume_btn.configure(state="disabled", text_color=TEXT_MUTED)

        if has_exportable:
            self.export_btn.configure(
                state="normal",
                fg_color=ACCENT_CYAN_SOFT,
                hover_color="#164E63",
                border_color=ACCENT_CYAN,
                text_color=ACCENT_CYAN,
            )
        else:
            self.export_btn.configure(
                state="disabled",
                fg_color=SURFACE_CARD_ELEVATED,
                hover_color=SURFACE_CARD_ELEVATED,
                border_color=BORDER_STRONG,
                text_color=TEXT_MUTED,
            )

    def _session_path(self, network):
        if network == IG:
            return self.session_dir
        if network == FB:
            return os.path.join(self.base_dir, "facebook_user_data")
        raise ValueError("Unsupported platform")

    def _collector(self, network, *, headless):
        cls = {IG: IgScraper, FB: FacebookScraper}[network]
        return cls(self._session_path(network), self.config, headless=headless,
                   on_log=lambda msg: self.queue.put(("LOG", f"{network} · {msg}")))

    def _on_login(self, network=IG, auto_resume=False):
        """Ask the user to sign in in a browser profile dedicated to this service."""
        if self.login_pending or self._busy():
            return
        self.login_pending = network
        self.pending_auto_resume = auto_resume
        self._sync_session_card(network, "opening")
        self._sync_action_controls()

        def worker():
            with self.browser_lock:
                scraper = None
                try:
                    scraper = self._collector(network, headless=False)
                    scraper.launch()
                    page = scraper.open_login_page()
                    self.queue.put(("LOG", f"Complete {network} login in the Chrome window."))
                    username = scraper.wait_for_login(page)
                    if not username:
                        raise ValueError("No active session found.")
                    self.queue.put(("LOGIN_SUCCESS", network, username))
                except Exception as exc:
                    self.queue.put(("LOG", f"{network} login did not finish ({type(exc).__name__}). "
                                    "Check Chrome and try again.", "ERR"))
                    self.queue.put(("LOGIN_FAILED", network))
                finally:
                    if scraper:
                        scraper.close()

        threading.Thread(target=worker, daemon=True).start()

    def _check_saved_session(self):
        """Only check existing profiles. A new Facebook user never needs an Instagram login."""
        def worker():
            for network in NETWORKS:
                if not os.path.isdir(self._session_path(network)):
                    continue
                with self.browser_lock:
                    if self.login_pending == network or self.is_scraping or self.sessions[network]:
                        continue
                    scraper = None
                    try:
                        scraper = self._collector(network, headless=True)
                        scraper.launch()
                        logged_in, username = scraper.check_login()
                        if logged_in:
                            self.queue.put(("SESSION_CHECK", network, username))
                    except Exception as exc:
                        self.queue.put(("LOG", f"Could not check {network} session ({type(exc).__name__}).", "WARN"))
                    finally:
                        if scraper:
                            scraper.close()

        threading.Thread(target=worker, daemon=True).start()

    def _selected_inputs(self):
        network = self.scope_menu.get()
        return [r for r in self.input_meta["audit"] if network == "Both" or r.get("platform", IG) == network]

    def _choose_scope(self, _choice):
        """Select which accounts to collect. The toolbar filter only controls visibility."""
        if not self.input_meta or self._busy() or self.report.rules:
            return
        rows = input_rows(self._selected_inputs())
        self.accounts = [r for r in rows if r.get("username") and not r.get("duplicate")]
        self.report = Report(rows)
        counts = {n: sum(r.get("platform", IG) == n for r in self.accounts) for n in NETWORKS}
        skipped = len(rows) - len(self.accounts)
        summary = f"{counts[IG]} Instagram · {counts[FB]} Facebook · {skipped} skipped"
        self.upload_count.configure(text=summary, text_color=TEXT_SECONDARY)
        self._reset_filters()
        self._refresh_workspace()
        self._log(f"{summary}. Source columns: {self.input_meta['account_column']}.")
        if skipped:
            self.view_tabs.set(VIEW_AUDIT)
            self._on_view_change(VIEW_AUDIT)

    def _save_template(self):
        path = filedialog.asksaveasfilename(
            title="Save a blank creator workbook", initialfile="KOL_Creators.xlsx",
            defaultextension=".xlsx", filetypes=[("Excel workbook", "*.xlsx")])
        if path:
            try:
                save_creator_template(path)
                self._log("Template saved. Fill in the Creators sheet, then choose Upload Excel.")
            except OSError as exc:
                messagebox.showerror("Cannot save template", str(exc), parent=self)

    def _on_upload(self) -> None:
        """Open file dialog, load creator Excel sheet, and show dark modal on ambiguity."""
        if self._busy():
            return
        path = filedialog.askopenfilename(filetypes=[("Excel files", "*.xlsx *.xls")])
        if not path:
            return
        try:
            try:
                _, df, meta = load_excel(path)
            except AmbiguousColumnError as e:
                samples = _extract_column_samples(path, e.columns)
                modal = ColumnMapperModal(self, os.path.basename(path), e.columns, samples)
                self.wait_window(modal)
                if not modal.result:
                    return
                _, df, meta = load_excel(path, modal.result)

            self.original_df, self.input_meta, self.original_path = df, meta, path
            self.report = Report([])
            self._live_report = None
            self._comparison = ""
            self.elapsed_seconds = 0.0
            self.scan_started_at = None
            self.pending_auto_resume = False
            self.file_label.configure(text=os.path.basename(path))
            self.upload_btn.configure(text="Replace")
            networks = {r.get("platform", IG) for r in meta["audit"] if r.get("username")}
            self.scope_menu.set("Both")
            if len(networks) > 1:
                self.scope_menu.pack(fill="x", padx=12, pady=(0, 10))
            else:
                self.scope_menu.pack_forget()
            self._choose_scope("Both")
        except Exception as e:
            self._log(f"Excel input error: {e}", level="ERR")
            messagebox.showerror("Excel Input", str(e))

    def _selected_dates(self) -> tuple[date, date]:
        # Variable traces fire before Tk updates the corresponding Entry text.
        start = _parse_scan_date(self.start_date.cget("textvariable").get(), "Start Date")
        end = _parse_scan_date(self.end_date.cget("textvariable").get(), "End Date")
        if start > end:
            raise ValueError("Start Date must be on or before End Date.")
        return start, end

    def _date_bounds(self) -> tuple[str, str]:
        """Always pass ISO dates to the scraper and its cache."""
        start, end = self._selected_dates()
        return start.isoformat(), end.isoformat()

    def _remember_date_range(self) -> None:
        """Save dates independently of brand edits and the visible report snapshot."""
        if self._date_save_timer is not None:
            self.after_cancel(self._date_save_timer)
            self._date_save_timer = None
        try:
            start, end = self._date_bounds()
        except ValueError:
            return
        selected = {"start": start, "end": end}
        if selected == self.config.get("last_date_range"):
            return
        if self.migration_notes:
            # Only the brand manager's Save may commit a pending migration.
            self.config["last_date_range"] = selected
            return
        path = Path(self.base_dir) / "config.json"
        try:
            current, notes = load_settings(path)
            if notes:
                raise ValueError("Review the restored settings on the next launch.")
            save_settings(path, {**current, "last_date_range": selected})
        except (OSError, ValueError, RecursionError) as exc:
            self._log(f"Could not remember the date range. {exc}", level="WARN")
            self.date_feedback.configure(text="Date range valid but could not be saved.", text_color=ACCENT_AMBER)
            return
        self.config["last_date_range"] = selected

    def _show_date_feedback(self, *trace_args) -> None:
        if self._date_save_timer is not None:
            self.after_cancel(self._date_save_timer)
            self._date_save_timer = None
        try:
            start, end = self._selected_dates()
        except ValueError as error:
            self.date_feedback.configure(text=str(error), text_color=ACCENT_AMBER)
            return
        count = (end - start).days + 1
        self.date_feedback.configure(
            text=f"{count:,} {'day' if count == 1 else 'days'} · Inclusive · UTC post dates", text_color=TEXT_SECONDARY
        )
        if trace_args:  # Skip initial rendering and wait for typing to settle.
            self._date_save_timer = self.after(700, self._remember_date_range)

    def _open_date_picker(self, *, edit_end: bool = False) -> None:
        if self._rules_locked():
            return
        # Let the calendar repair invalid typing without changing either field on Cancel.
        try:
            end = _parse_scan_date(self.end_date.get(), "End Date")
        except ValueError:
            end = date.today()
        try:
            start = _parse_scan_date(self.start_date.get(), "Start Date")
        except ValueError:
            start = end
        if start > end:
            start = end = start if edit_end else end
        picker = DateRangePicker(self, start, end, edit_end=edit_end)
        self.wait_window(picker)
        if picker.result:
            for field, value in zip((self.start_date, self.end_date), picker.result):
                field.cget("textvariable").set(value.isoformat())
            self._remember_date_range()

    def _on_pause_click(self) -> None:
        """Request graceful pause while scanning."""
        if self.is_scraping and not self.pause_requested:
            self.pause_requested = True
            self.is_scraping = False
            self._sync_action_controls()
            self._log("Pause requested; the current account will finish before scanning pauses.", level="WARN")

    def _on_resume_click(self) -> None:
        """Resume scanning from pending or paused rows."""
        if not self.is_scraping:
            self._start_scan()

    def _toggle_scan(self) -> None:
        """Primary action CTA: Start/Resume when idle, or request Pause when running."""
        if self.is_scraping:
            self._on_pause_click()
            return
        self._start_scan()

    def _start_scan(self) -> None:
        """Validate preconditions and start/resume background scraping."""
        if self._busy() or self.report.mode != LIVE or self.migration_notes:
            return
        if self.login_pending:
            return
        missing = self._missing_sessions()
        if missing:
            messagebox.showwarning("Login required", "Sign in to " + " and ".join(missing) + " before scanning.")
            return
        if not self.accounts:
            messagebox.showwarning("Accounts required", "Upload a workbook with Instagram or Facebook profiles first.")
            return
        if not self._has_pending_accounts():
            messagebox.showinfo("Scan complete", "All eligible accounts in this workbook are already processed.")
            return
        if not self.report.rules:
            try:
                start, end = self._date_bounds()
                rules = self._rules(self.config)
            except ValueError as exc:
                messagebox.showerror("Scan settings", str(exc))
                return
            if not any(g["enabled"] and any(t["enabled"] for t in g["terms"]) for g in rules.groups):
                messagebox.showwarning("Keywords required", "Enable at least one brand with an active keyword.")
                return
            self._remember_date_range()
            self.report.bind(rules, start, end)

        pending = [dict(row) for row in self.scan_log
                   if row.get("username") and row["status"].startswith("PENDING")]
        previous = {}
        for (name, _), record in self.report.observations.items():
            previous.setdefault(name, []).append(record)
        self.is_scraping = True
        self.pause_requested = False
        self.scan_started_at = time.monotonic()
        self._sync_action_controls()
        self._refresh_kpis()
        self._runtime_timer = self.after(1000, self._tick_runtime)
        threading.Thread(
            target=self._scan_worker,
            args=(self.report.start, self.report.end, self.report.rules, pending, previous, len(self.accounts),
                  self.speed_combo.get(), int(self.max_posts_combo.get())),
            kwargs={}, daemon=True,
        ).start()

    def _reapply_rules(self):
        if self._rules_locked() or not self.report.rules or self.migration_notes:
            return
        try:
            rules = self._rules(self.config)
        except ValueError as exc:
            messagebox.showerror("Brand rules", str(exc), parent=self)
            return
        self._start_local_job(self.report.reclassified, (rules,), reapply=True)

    def _reanalyse_saved(self):
        if self._rules_locked() or not self.accounts or not self.input_meta or self.migration_notes:
            return
        try:
            start, end = self._date_bounds()
            rules = self._rules(self.config)
        except ValueError as exc:
            messagebox.showerror("Review settings", str(exc), parent=self)
            return
        self._remember_date_range()
        args = (Path(self.session_dir) / "scan_cache", self._selected_inputs(), start, end, rules)
        self._start_local_job(saved_report, args, reapply=False)

    def _start_local_job(self, operation, args, *, reapply):
        """Small memory-only edits are immediate. Keep disk reads and larger jobs off Tk."""
        self.local_busy = True
        self._sync_action_controls()

        def run():
            try:
                return ("LOCAL_REPORT", operation(*args), reapply)
            except Exception as exc:
                return ("LOCAL_ERROR", str(exc))

        if reapply and len(self.report.observations) <= 100:
            self._finish_local(run())
        else:
            self.table_status_label.configure(text="Reapplying rules…" if reapply else "Reading saved posts…")
            threading.Thread(target=lambda: self.queue.put(run()), daemon=True).start()

    def _finish_local(self, message):
        self.local_busy = False
        if message[0] == "LOCAL_ERROR":
            self._refresh_workspace()
            messagebox.showerror("Report unchanged", message[1], parent=self)
            return
        _, report, reapply = message
        if reapply:
            old_posts, old_mentions = self.report.totals()
            posts, mentions = report.totals()
            self._comparison = (f"Reapplied rules   ·   Matched posts {old_posts} → {posts}   ·   "
                                f"Brand mentions {old_mentions} → {mentions}")
            self._log(self._comparison)
        else:
            if self.report.mode == LIVE:
                self._live_report = self.report
            self._comparison = ""
            self._log("Saved posts only. Historical coverage is unverified. See Scan Audit for missing "
                      "files, skipped records and zero matches.", level="WARN")
        self.report = report
        self._refresh_workspace()

    def _return_live(self):
        if self._live_report is None or self._busy():
            return
        self.report, self._live_report = self._live_report, None
        self._comparison = ""
        self._refresh_workspace()

    def _tick_runtime(self) -> None:
        """Update only the timer. Aggregates change at batch boundaries."""
        self._runtime_timer = None
        if not self.is_scraping or self.scan_started_at is None:
            return
        duration = self.elapsed_seconds + max(0.0, time.monotonic() - self.scan_started_at)
        self.kpi_widgets["runtime"]["value"].configure(text=format_duration(duration))
        self._runtime_timer = self.after(1000, self._tick_runtime)

    def _freeze_elapsed_time(self) -> None:
        """Accumulate elapsed scan runtime when pausing, finishing, or hitting auth expiry."""
        if self._runtime_timer is not None:
            self.after_cancel(self._runtime_timer)
            self._runtime_timer = None
        if self.scan_started_at is not None:
            self.elapsed_seconds += max(0.0, time.monotonic() - self.scan_started_at)
            self.scan_started_at = None

    def _scan_worker(self, start, end, rules, pending, previous, total, speed, max_posts) -> None:
        """Run one browser at a time. The report retains the original workbook row order."""
        delays = {"Fast": (1.0, 2.0), "Balanced": (2.0, 4.0), "Safe": (4.0, 7.0)}
        lo, hi = delays.get(speed, delays["Balanced"])
        cache = Path(self.session_dir) / "scan_cache"
        index = total - len(pending)
        with self.browser_lock:
            for network in NETWORKS:
                group = [item for item in pending if item.get("platform", IG) == network]
                if not group:
                    continue
                scraper = None
                try:
                    if not self.is_scraping:
                        self.queue.put(("PAUSED",))
                        return
                    scraper = self._collector(network, headless=True)
                    scraper.launch()
                    logged_in, _ = scraper.check_login()
                    if not logged_in:
                        self.queue.put(("LOGIN_EXPIRED", network))
                        return
                    self.queue.put(("LOG", f"{network} session active."))
                    for item in group:
                        if not self.is_scraping:
                            self.queue.put(("PAUSED",))
                            return
                        index += 1
                        name = item["username"]
                        self.queue.put(("LOG", f"Scanning {network} · {name} ({index}/{total})"))
                        scanned = scraper.scan_profile(
                            name, start, end, lo, hi,
                            should_stop=lambda: not self.is_scraping,
                            already_seen=set(item.get("seen_shortcodes", [])),
                            old_nonpinned_start=item.get("old_nonpinned_count", 0),
                            max_posts=max_posts,
                            **({"previous_posts": previous.get(account_key(item), [])} if network == FB else {}),
                        )
                        if network == FB and scanned.get("posts"):
                            try:
                                write_facebook_cache(cache, name, scanned["posts"], scanned.get("followers"))
                            except (ValueError, OSError) as exc:
                                self.queue.put(("LOG", f"Could not save Facebook posts for {name} "
                                                f"({type(exc).__name__}). Live results retained.", "WARN"))
                        state = scanned.get("status")
                        if state == "FAILED - Login Expired":
                            # Keep the interrupted account eligible, including on the last row.
                            scanned["status"] = "PENDING - Sign in again"
                        batch = prepare_batch(item, scanned, previous.get(account_key(item), []), rules, cache)
                        self.queue.put(("BATCH", batch))
                        if state == "PAUSED":
                            self.queue.put(("PAUSED",))
                            return
                        if state == "FAILED - Login Expired":
                            self.queue.put(("LOGIN_EXPIRED", network))
                            return
                        if index < total:
                            time.sleep(random.uniform(lo, hi))
                except Exception as exc:
                    self.queue.put(("LOG", f"{network} scan interrupted ({type(exc).__name__}). "
                                    "Check the browser and resume.", "ERR"))
                    self.queue.put(("PAUSED",))
                    return
                finally:
                    if scraper:
                        try:
                            scraper.close()
                        except Exception:
                            self.queue.put(("LOG", f"Could not close {network} browser cleanly.", "WARN"))
        self.queue.put(("DONE",))

    def _show_session_expired_modal(self, network):
        """Ask for a new session only on the platform that expired."""
        processed = sum(
            1 for row in self.scan_log if row.get("username") and not row.get("duplicate")
            and not str(row.get("status", "")).startswith("PENDING")
        )
        buffered = self.report.totals()[1]
        modal = SessionExpiredModal(self, processed, len(self.accounts), buffered, network)
        self.wait_window(modal)
        if modal.action == "relogin":
            self._on_login(network, auto_resume=True)

    def _finish_scan_feedback(self):
        """Open the affected row once on live completion when Facebook returned no posts."""
        feedback = facebook_scan_feedback(self.scan_log)
        if feedback.audit_index is not None:
            self.active_view = VIEW_AUDIT
            self.view_tabs.set(VIEW_AUDIT)
            self._reset_filters()
            # With filters cleared, the audit table follows the original workbook order.
            item = self.tree.get_children()[feedback.audit_index]
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.tree.see(item)
            self.tree.xview_moveto(0)
        if feedback.issues:
            self._log(feedback.notice, level="WARN")
        else:
            self._log("Scan finished. Check Scan Audit for any errors or limits.")

    def _check_queue(self) -> None:
        """Drain background worker messages on the Tk main thread."""
        dirty = False
        try:
            while True:
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "LOG":
                    lvl = msg[2] if len(msg) > 2 else None
                    self._log(msg[1], level=lvl)
                elif kind in ("LOCAL_REPORT", "LOCAL_ERROR"):
                    self._finish_local(msg)
                elif kind == "BATCH":
                    self.report.accept(msg[1])
                    audit = msg[1][0]
                    name = f"{audit.get('platform', IG)} · {audit['username']}"
                    self._log(f"{name} · {audit['status']} · {audit['unique_matched_posts']} matched posts, "
                              f"{audit['matches']} brand mentions.", level="MATCH" if audit["matches"] else None)
                    if audit.get("error"):
                        self._log(f"{name} · {audit['error']}", level="WARN")
                    dirty = True
                elif kind in ("PAUSED", "DONE", "LOGIN_EXPIRED"):
                    dirty = False
                    self.is_scraping = False
                    self.pause_requested = False
                    self._freeze_elapsed_time()
                    self.report.reconcile()
                    if kind == "LOGIN_EXPIRED":
                        self._sync_session_card(msg[1], "expired")
                    self._refresh_workspace()
                    if kind == "PAUSED":
                        self._log("Scan paused. Resume to continue with the same rules or export a snapshot.", level="WARN")
                    elif kind == "DONE":
                        self._finish_scan_feedback()
                    else:
                        self._log(f"{msg[1]} session expired. Sign in again to resume.", level="ERR")
                        self._show_session_expired_modal(msg[1])
                elif kind in ("LOGIN_SUCCESS", "SESSION_CHECK", "LOGIN_FAILED"):
                    network = msg[1]
                    if kind == "SESSION_CHECK" and (self.login_pending == network or self.sessions[network]):
                        continue
                    resume = kind == "LOGIN_SUCCESS" and self.pending_auto_resume
                    if kind != "SESSION_CHECK":
                        self.login_pending = None
                        self.pending_auto_resume = False
                    if kind == "LOGIN_FAILED":
                        self._sync_session_card(network, "disconnected")
                    else:
                        self._sync_session_card(network, "connected", msg[2])
                        self._log(f"{network} session active.")
                    self._sync_action_controls()
                    self._refresh_kpis()
                    if resume and self._has_pending_accounts():
                        self._start_scan()
        except queue.Empty:
            if dirty:
                self._refresh_kpis()
                self._refresh_table()
        finally:
            self.after(100, self._check_queue)

    def _on_export(self) -> None:
        """Export Brand Mentions, Brand Summary, and Scan Log to Excel."""
        if self._busy() or self.original_df is None or not self.original_path or not self.report.rules:
            return
        try:
            output = save_results(
                self.results,
                self.original_df,
                self.original_path,
                self.scan_log,
                self._report_names(),
                None,  # Metrics were resolved once when this snapshot was collected.
            )
            self._log(f"Exported report: {output}")
            messagebox.showinfo("Export complete", f"Excel report saved to:\n{output}")
        except Exception as e:
            self._log(f"Export error: {e}", level="ERR")
            messagebox.showerror("Export failed", str(e))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    offline = "--offline" in sys.argv
    while True:
        try:
            app = App(check_session_on_start=not offline)
            break
        except (ValueError, OSError, RecursionError) as exc:
            if not messagebox.askretrycancel(
                "Cannot load KOL Tracker settings",
                f"{exc}\n\nCheck {_default_base_dir() / 'config.json'}. Correct the problem or restore a dated "
                "config.pre-brand-groups-*.json backup as config.json. Retry after restoring, or cancel to quit.",
            ):
                sys.exit(1)
    if offline:
        app.after(300, lambda: app._startup(offline=True))
    app.mainloop()
