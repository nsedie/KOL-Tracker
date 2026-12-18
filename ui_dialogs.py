"""Dark-mode dialogs for the tracker."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import customtkinter as ctk
from ui_theme import (
    ACCENT_AMBER,
    ACCENT_AMBER_SOFT,
    ACCENT_CYAN,
    ACCENT_CYAN_SOFT,
    ACCENT_IG_PINK,
    ACCENT_IG_PINK_HOVER,
    ACCENT_ROSE,
    ACCENT_ROSE_SOFT,
    BORDER_INSTAGRAM,
    BORDER_STRONG,
    BORDER_SUBTLE,
    MONO_FONT,
    SURFACE_CARD,
    SURFACE_CARD_ELEVATED,
    SURFACE_SIDEBAR,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    UI_FONT,
)


def _center_modal(win: ctk.CTkToplevel, parent: ctk.Misc, width: int, height: int) -> None:
    """Center a modal dialog cleanly over its parent window."""
    win.update_idletasks()
    px = parent.winfo_rootx()
    py = parent.winfo_rooty()
    scale = win._get_window_scaling()
    x = px + max(0, parent.winfo_width() - round(width * scale)) // 2
    y = py + max(0, parent.winfo_height() - round(height * scale)) // 2
    win.geometry(f"{width}x{height}+{x}+{y}")


def date_presets(today: date) -> dict[str, tuple[date, date]]:
    """Inclusive scan windows, with partial months and years ending today."""
    yesterday = today - timedelta(days=1)
    first = today.replace(day=1)
    previous = first - timedelta(days=1)
    return {
        "Today": (today, today),
        "Yesterday": (yesterday, yesterday),
        "Last 7 days": (today - timedelta(days=6), today),
        "Last 30 days": (today - timedelta(days=29), today),
        "Last 90 days": (today - timedelta(days=89), today),
        "This month": (first, today),
        "Last month": (previous.replace(day=1), previous),
        "This year": (first.replace(month=1), today),
    }


class DateRangePicker(ctk.CTkToplevel):
    """Edit a local copy of the scan window until the user applies it."""

    def __init__(self, parent, start: date, end: date, *, edit_end: bool = False):
        super().__init__(parent, fg_color=SURFACE_CARD)
        self.title("Choose scan dates")
        self.transient(parent)
        self.resizable(False, False)
        self.result: tuple[date, date] | None = None
        self.start, self.end = start, end
        self.today = date.today()

        bounds = ctk.CTkFrame(self, fg_color="transparent")
        bounds.pack(fill="x", padx=16, pady=(16, 12))
        self.bound_buttons = []
        for is_end in (False, True):
            button = ctk.CTkButton(
                bounds, height=36, border_width=1, hover_color=BORDER_STRONG,
                font=(UI_FONT, 13, "bold"), command=lambda end=is_end: self._edit(end),
            )
            button.pack(side="left", expand=True, fill="x", padx=(8 if is_end else 0, 0))
            self.bound_buttons.append(button)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16)
        shortcuts = ctk.CTkFrame(body, fg_color=SURFACE_SIDEBAR)
        shortcuts.pack(side="left", fill="y", padx=(0, 16))
        for name, span in date_presets(self.today).items():
            ctk.CTkButton(
                shortcuts, text=name, width=106, height=28, anchor="w", font=(UI_FONT, 12),
                fg_color="transparent", text_color=TEXT_PRIMARY, hover_color=BORDER_STRONG,
                command=lambda dates=span: self._preset(dates),
            ).pack(expand=True, padx=4, pady=1)

        grid = ctk.CTkFrame(body, fg_color="transparent")
        grid.pack(side="left", expand=True, fill="both")
        grid.grid_columnconfigure(tuple(range(7)), weight=1, uniform="days")
        nav = ctk.CTkFrame(grid, fg_color="transparent")
        nav.grid(row=0, column=0, columnspan=7, sticky="ew", pady=(0, 6))
        for step, symbol, side in ((-1, "‹", "left"), (1, "›", "right")):
            ctk.CTkButton(
                nav, text=symbol, width=30, height=28, font=(UI_FONT, 19),
                fg_color=SURFACE_CARD_ELEVATED, hover_color=BORDER_STRONG,
                command=lambda n=step: self._move_month(n),
            ).pack(side=side)
        menu_style = dict(
            fg_color=SURFACE_CARD_ELEVATED, button_color=SURFACE_CARD_ELEVATED,
            button_hover_color=BORDER_STRONG, dynamic_resizing=False,
            font=(UI_FONT, 12, "bold"), command=self._jump,
        )
        self.months = list(calendar.month_name)[1:]
        self.month_menu = ctk.CTkOptionMenu(nav, width=116, values=self.months, **menu_style)
        self.month_menu.pack(side="left", expand=True)
        self.year_menu = ctk.CTkOptionMenu(nav, width=82, **menu_style)
        self.year_menu.pack(side="left", expand=True)
        for col, name in enumerate(calendar.day_abbr):
            ctk.CTkLabel(grid, text=name, height=22, font=(UI_FONT, 11), text_color=TEXT_SECONDARY).grid(
                row=1, column=col
            )
        self.days = []
        for i in range(42):
            button = ctk.CTkButton(
                grid, text="", width=40, height=32, font=(UI_FONT, 12),
                corner_radius=6, hover_color=BORDER_STRONG,
            )
            button.grid(row=2 + i // 7, column=i % 7, sticky="ew", padx=1, pady=1)
            self.days.append(button)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(12, 16))
        self.duration = ctk.CTkLabel(footer, text="", text_color=TEXT_SECONDARY, font=(UI_FONT, 12))
        self.duration.pack(side="left")
        ctk.CTkButton(
            footer, text="Apply dates", width=108, height=32, font=(UI_FONT, 12, "bold"),
            fg_color=ACCENT_IG_PINK, hover_color=ACCENT_IG_PINK_HOVER, command=self._apply,
        ).pack(side="right")
        ctk.CTkButton(
            footer, text="Cancel", width=72, height=32, fg_color="transparent",
            hover_color=BORDER_STRONG, command=self.destroy,
        ).pack(side="right", padx=8)
        self._edit(edit_end)
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<Return>", lambda _: self._apply())
        self.bind("<Prior>", lambda _: self._move_month(-1))
        self.bind("<Next>", lambda _: self._move_month(1))
        _center_modal(self, parent, 480, 400)
        self.grab_set()
        self.focus_set()

    def _edit(self, edit_end: bool) -> None:
        self.edit_end = edit_end
        self._show_month(self.end if edit_end else self.start)

    def _preset(self, dates: tuple[date, date]) -> None:
        self.start, self.end = dates
        self.edit_end = False
        self._show_month(self.end)

    def _select(self, day: date) -> None:
        # Keep the window valid even if a new start falls after the old end.
        if self.edit_end:
            self.start, self.end = min(self.start, day), day
        else:
            self.start, self.end = day, max(self.end, day)
        self.edit_end = not self.edit_end
        self._show_month(day)

    def _move_month(self, delta: int) -> None:
        year, month = divmod(self.month.year * 12 + self.month.month - 1 + delta, 12)
        if date.min.year <= year <= date.max.year:
            self._show_month(date(year, month + 1, 1))

    def _jump(self, _value: str) -> None:
        self._show_month(date(int(self.year_menu.get()), self.months.index(self.month_menu.get()) + 1, 1))

    def _show_month(self, day: date) -> None:
        self.month = day.replace(day=1)
        self.month_menu.set(self.months[day.month - 1])
        years = {self.start.year, self.end.year, day.year, *range(2010, self.today.year + 1)}
        self.year_menu.configure(values=[str(y) for y in sorted(years, reverse=True)])
        self.year_menu.set(str(day.year))
        for i, (label, value) in enumerate((("Start", self.start), ("End", self.end))):
            active = i == self.edit_end
            self.bound_buttons[i].configure(
                text=f"{label}    {value:%d %b %Y}",
                fg_color=ACCENT_CYAN_SOFT if active else SURFACE_SIDEBAR,
                border_color=ACCENT_CYAN if active else BORDER_STRONG,
                text_color=ACCENT_CYAN if active else TEXT_PRIMARY,
            )
        count = (self.end - self.start).days + 1
        self.duration.configure(text=f"{count:,} {'day' if count == 1 else 'days'} · inclusive · UTC")

        offset, length = calendar.monthrange(day.year, day.month)
        for i, button in enumerate(self.days):
            number = i - offset + 1
            if not 1 <= number <= length:
                button.configure(text="", state="disabled", fg_color="transparent", border_width=0, command=None)
                continue
            current = day.replace(day=number)
            endpoint = current in (self.start, self.end)
            in_range = self.start < current < self.end
            button.configure(
                text=str(number), state="normal", command=lambda d=current: self._select(d),
                fg_color=ACCENT_IG_PINK if endpoint else ACCENT_CYAN_SOFT if in_range else "transparent",
                text_color=ACCENT_CYAN if in_range else TEXT_PRIMARY,
                border_width=int(current == self.today), border_color=ACCENT_CYAN,
            )

    def _apply(self) -> None:
        self.result = self.start, self.end
        self.destroy()


class ColumnMapperModal(ctk.CTkToplevel):
    """Dark modal picker shown when `load_excel` encounters `AmbiguousColumnError`."""

    def __init__(self, parent: ctk.Misc, filename: str, columns: list[str], samples: dict[str, str] | None = None):
        super().__init__(parent, fg_color=SURFACE_CARD)
        self.result: str | None = None
        self.columns = columns
        self.samples = samples or {}
        self.selected = ctk.StringVar(value=columns[0] if columns else "")
        self.option_frames: dict[str, ctk.CTkFrame] = {}

        self.title("Select Instagram Column")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        outer = ctk.CTkFrame(
            self,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_STRONG,
            corner_radius=12,
        )
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        header = ctk.CTkFrame(outer, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(18, 6))
        ctk.CTkLabel(
            header,
            text="Select Instagram Column",
            font=(UI_FONT, 16, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        badge = ctk.CTkFrame(
            header,
            fg_color=ACCENT_AMBER_SOFT,
            border_width=1,
            border_color=ACCENT_AMBER,
            corner_radius=6,
        )
        badge.pack(side="right")
        ctk.CTkLabel(
            badge,
            text="AmbiguousColumnError",
            font=(MONO_FONT, 10, "bold"),
            text_color=ACCENT_AMBER,
        ).pack(padx=8, pady=2)

        ctk.CTkLabel(
            outer,
            text=f"Multiple candidate columns found in {filename}. Choose which column holds Instagram handles or profile URLs:",
            font=(UI_FONT, 12),
            text_color=TEXT_SECONDARY,
            wraplength=430,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=20, pady=(0, 12))

        list_wrap = ctk.CTkScrollableFrame(
            outer,
            fg_color="transparent",
            height=min(200, max(96, len(columns) * 48)),
        )
        list_wrap.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        for col in columns:
            card = ctk.CTkFrame(
                list_wrap,
                fg_color=SURFACE_SIDEBAR,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=8,
            )
            card.pack(fill="x", pady=4, padx=4)
            rb = ctk.CTkRadioButton(
                card,
                text=col,
                value=col,
                variable=self.selected,
                command=self._sync_selection_borders,
                font=(UI_FONT, 12, "bold"),
                text_color=TEXT_PRIMARY,
                fg_color=ACCENT_IG_PINK,
                hover_color=ACCENT_IG_PINK_HOVER,
                border_color=BORDER_STRONG,
            )
            rb.pack(side="left", padx=12, pady=10)
            preview = self.samples.get(col, "")
            if preview:
                ctk.CTkLabel(
                    card,
                    text=preview,
                    font=(MONO_FONT, 11),
                    text_color=TEXT_MUTED,
                    anchor="e",
                ).pack(side="right", padx=12)
            card.bind("<Button-1>", lambda _e, c=col: self._choose(c))
            self.option_frames[col] = card

        self._sync_selection_borders()

        ctk.CTkFrame(outer, fg_color=BORDER_SUBTLE, height=1).pack(fill="x", padx=20, pady=(2, 12))
        footer = ctk.CTkFrame(outer, fg_color="transparent")
        footer.pack(fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(
            footer,
            text="Apply Mapping",
            width=126,
            height=34,
            fg_color=ACCENT_IG_PINK,
            hover_color=ACCENT_IG_PINK_HOVER,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 12, "bold"),
            command=self._on_apply,
        ).pack(side="right")
        ctk.CTkButton(
            footer,
            text="Cancel",
            width=86,
            height=34,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 12),
            command=self._on_cancel,
        ).pack(side="right", padx=(0, 8))

        height = min(430, 225 + min(4, len(columns)) * 52)
        _center_modal(self, parent, 480, height)
        self.bind("<Return>", lambda _e: self._on_apply())
        self.bind("<Escape>", lambda _e: self._on_cancel())

    def _choose(self, col: str) -> None:
        self.selected.set(col)
        self._sync_selection_borders()

    def _sync_selection_borders(self) -> None:
        current = self.selected.get()
        for col, frame in self.option_frames.items():
            frame.configure(border_color=BORDER_INSTAGRAM if col == current else BORDER_SUBTLE)

    def _on_apply(self) -> None:
        self.result = self.selected.get().strip() or None
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()


class SessionExpiredModal(ctk.CTkToplevel):
    """Dark recovery modal shown when Instagram expires mid-scan (`LOGIN_EXPIRED`)."""

    def __init__(self, parent: ctk.Misc, processed: int, total: int, buffered_mentions: int):
        super().__init__(parent, fg_color=SURFACE_CARD)
        self.action: str = "stop"

        self.title("Instagram Session Expired")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_stop)

        outer = ctk.CTkFrame(
            self,
            fg_color=SURFACE_CARD,
            border_width=1,
            border_color=BORDER_INSTAGRAM,
            corner_radius=12,
        )
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        header = ctk.CTkFrame(outer, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(18, 6))
        ctk.CTkLabel(
            header,
            text="Instagram Session Expired",
            font=(UI_FONT, 16, "bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        badge = ctk.CTkFrame(
            header,
            fg_color=ACCENT_ROSE_SOFT,
            border_width=1,
            border_color=ACCENT_ROSE,
            corner_radius=6,
        )
        badge.pack(side="right")
        ctk.CTkLabel(
            badge,
            text="LOGIN_EXPIRED",
            font=(MONO_FONT, 10, "bold"),
            text_color=ACCENT_ROSE,
        ).pack(padx=8, pady=2)

        ctk.CTkLabel(
            outer,
            text="Your Instagram browser session expired mid-scan. Completed mentions remain buffered safely for export or resumption.",
            font=(UI_FONT, 12),
            text_color=TEXT_SECONDARY,
            wraplength=430,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=20, pady=(0, 12))

        for label, value in (
            ("Scan checkpoint", f"{processed} / {total} accounts"),
            ("Buffered mentions", f"{buffered_mentions:,} saved in memory"),
        ):
            row = ctk.CTkFrame(
                outer,
                fg_color=SURFACE_SIDEBAR,
                border_width=1,
                border_color=BORDER_SUBTLE,
                corner_radius=8,
            )
            row.pack(fill="x", padx=20, pady=4)
            ctk.CTkLabel(row, text=label, font=(UI_FONT, 12), text_color=TEXT_SECONDARY).pack(side="left", padx=12, pady=9)
            ctk.CTkLabel(row, text=value, font=(MONO_FONT, 12, "bold"), text_color=TEXT_PRIMARY).pack(side="right", padx=12, pady=9)

        ctk.CTkFrame(outer, fg_color=BORDER_SUBTLE, height=1).pack(fill="x", padx=20, pady=(12, 12))
        footer = ctk.CTkFrame(outer, fg_color="transparent")
        footer.pack(fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(
            footer,
            text="Re-login & Resume",
            width=148,
            height=34,
            fg_color=ACCENT_IG_PINK,
            hover_color=ACCENT_IG_PINK_HOVER,
            text_color=TEXT_PRIMARY,
            font=(UI_FONT, 12, "bold"),
            command=self._on_relogin,
        ).pack(side="right")
        ctk.CTkButton(
            footer,
            text="Save & Stop",
            width=102,
            height=34,
            fg_color=SURFACE_CARD_ELEVATED,
            hover_color=BORDER_STRONG,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_SECONDARY,
            font=(UI_FONT, 12),
            command=self._on_stop,
        ).pack(side="right", padx=(0, 8))

        _center_modal(self, parent, 480, 290)
        self.bind("<Escape>", lambda _e: self._on_stop())

    def _on_relogin(self) -> None:
        self.action = "relogin"
        self.destroy()

    def _on_stop(self) -> None:
        self.action = "stop"
        self.destroy()
