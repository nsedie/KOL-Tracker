"""Export a profile's keywords to Excel and read them back without touching saved settings."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import re

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from brand_rules import (
    TERM_KINDS, _fold, context_key, new_group, new_term, parse_context, term_key, validate_groups,
)

KEYWORDS, EXCLUDED, CONTEXT = "Keywords", "Excluded Keywords", "Context Words"
_COLUMNS = ("Brand", "Keyword", "Matching", "Status", "Brand Status")
_ON, _OFF = {"on", "yes", "true", "1", "active", "enabled"}, {"off", "no", "false", "0", "inactive", "disabled"}


@dataclass
class KeywordFile:
    """Rows from a workbook. None means the sheet was absent, so that part stays as it is."""
    terms: list | None = None  # (brand, keyword or "", kind, enabled, brand enabled or None)
    excluded: list | None = None
    context: list | None = None
    skipped: list = field(default_factory=list)


@dataclass
class ImportPlan:
    settings: dict
    added: int
    unchanged: int
    removed: int
    skipped: list


def _brand_key(name: str) -> str:
    return " ".join(_fold(name).split())


def export_name(profile: str, day: date) -> str:
    safe = re.sub(r'[<>:"/\\|?*]+', " ", profile).strip(" .")
    return f"{' '.join(safe.split()) or 'Profile'} Keywords {day:%Y-%m-%d}.xlsx"


def write_keywords(path, settings: dict) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    rows = []
    for group in settings["brand_groups"]:
        brand = "On" if group["enabled"] else "Off"
        rows += [(group["name"], t["text"], t.get("kind", "auto").capitalize(), "On" if t["enabled"] else "Off", brand)
                 for t in group["terms"]] or [(group["name"], "", "", "", brand)]
    sheets = ((KEYWORDS, _COLUMNS, rows, (26, 44, 14, 10, 14)),
              (EXCLUDED, ("Excluded Keyword",), [(w,) for w in settings["excluded_keywords"]], (44,)),
              (CONTEXT, ("Context Word",), [(w,) for w in settings["context_keywords"]], (44,)))
    for title, headers, values, widths in sheets:
        ws = workbook.create_sheet(title)
        for index, row in enumerate((headers, *values), 1):
            for column, value in enumerate(row, 1):
                cell = ws.cell(index, column, value or None)
                if value:
                    cell.data_type = "s"  # Never let a keyword become a formula.
                cell.number_format = "@"
        for cell, width in zip(ws[1], widths):
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F538D")
            cell.alignment = Alignment(vertical="center")
            # Text format also covers new rows, where Excel would otherwise
            # treat entries such as "-power bank" or "@handle" as formulas.
            ws.column_dimensions[cell.column_letter].width = width
            ws.column_dimensions[cell.column_letter].number_format = "@"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        if title == KEYWORDS:
            for column, options in (("C", [k.capitalize() for k in TERM_KINDS]), ("D", ["On", "Off"]), ("E", ["On", "Off"])):
                choice = DataValidation(type="list", formula1=f'"{",".join(options)}"', allow_blank=True)
                ws.add_data_validation(choice)
                choice.add(f"{column}2:{column}20000")
    workbook.save(path)


def _text(cell) -> str:
    value = cell.value
    if value is None:
        return ""
    if cell.data_type == "e":
        raise ValueError(f"Excel shows an error ({value})")
    if isinstance(value, (date, datetime)):
        raise ValueError("Excel changed it to a date. Format the cell as Text and enter it again")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _parts(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,\r\n\t]+", text) if part.strip()]


def _switch(text: str, default):
    if not text:
        return default
    if text.casefold() in _ON | _OFF:
        return text.casefold() in _ON
    raise ValueError(f"“{text}” is not On or Off")


def _headers(ws) -> dict[str, int]:
    found = {}
    for index, cell in enumerate(next(ws.iter_rows(min_row=1, max_row=1), ())):
        if isinstance(cell.value, str):
            found.setdefault(" ".join(cell.value.split()).casefold(), index)
    return found


def read_keywords(path) -> KeywordFile:
    """Read an exported workbook, or any sheet with Brand and Keyword columns."""
    try:
        workbook = load_workbook(path, data_only=True)
    except PermissionError:
        raise
    except Exception as error:  # openpyxl raises several unrelated types for damaged files.
        raise ValueError("This file could not be read as an Excel .xlsx workbook.") from error
    try:
        sheets = {ws.title.strip().casefold(): ws for ws in workbook.worksheets}
        out = KeywordFile()
        main = sheets.get(KEYWORDS.casefold()) or next(
            (ws for ws in workbook.worksheets if {"brand", "keyword"} <= _headers(ws).keys()), None)
        if main is not None:
            columns = _headers(main)
            if not {"brand", "keyword"} <= columns.keys():
                raise ValueError("The Keywords sheet needs Brand and Keyword columns in its first row.")
            out.terms = []
            for number, row in enumerate(main.iter_rows(min_row=2), 2):
                def value(name):
                    return _text(row[columns[name]]) if name in columns else ""
                try:
                    brand, keyword = value("brand"), value("keyword")
                    if not brand and not keyword:
                        continue
                    if not brand:
                        raise ValueError(f"“{keyword}” has no brand")
                    kind = value("matching").casefold() or "auto"
                    if kind not in TERM_KINDS:
                        raise ValueError(f"“{kind}” is not a matching type")
                    state, brand_state = _switch(value("status"), True), _switch(value("brand status"), None)
                    for text in _parts(keyword) or [""]:
                        out.terms.append((brand, text, kind, state, brand_state))
                except ValueError as error:
                    out.skipped.append(f"{main.title}, row {number}: {error}.")
        for title, name in ((EXCLUDED, "excluded"), (CONTEXT, "context")):
            ws = sheets.get(title.casefold())
            if ws is None or ws is main:
                continue
            values = []
            for number, row in enumerate(ws.iter_rows(min_row=2, max_col=1), 2):
                try:
                    for text in _parts(_text(row[0])):
                        if name == "context":
                            context_key(text)
                        values.append(text)
                except ValueError as error:
                    out.skipped.append(f"{title}, row {number}: {error}.")
            setattr(out, name, values)
        if out.terms is None and out.excluded is None and out.context is None:
            raise ValueError("No keywords found. Use a sheet with Brand and Keyword columns, "
                             "or export a profile to get the right layout.")
        return out
    finally:
        workbook.close()


def _merge(current: list, incoming: list, key, replace: bool) -> tuple[list, int, int, int]:
    old = {key(value): value for value in current}
    new = {}
    for value in incoming:
        new.setdefault(key(value), value)
    shared = len(old.keys() & new.keys())
    merged = list(new.values()) if replace else [*current, *(v for k, v in new.items() if k not in old)]
    return merged, len(new) - shared, shared, len(old) - shared if replace else 0


def plan_import(cfg: dict, data: KeywordFile, *, replace: bool) -> ImportPlan:
    """Work out new settings for the active profile. Neither input is changed."""
    skipped = list(data.skipped)
    added = unchanged = removed = 0
    result = dict(cfg)
    if data.terms is not None:
        before = {term_key(t["text"]): (group, t) for group in cfg["brand_groups"] for t in group["terms"]}
        saved = {_brand_key(g["name"]): g for g in cfg["brand_groups"]}
        groups = {} if replace else {k: {**g, "terms": list(g["terms"])} for k, g in saved.items()}
        owners = {} if replace else {k: group["name"] for k, (group, _) in before.items()}
        for brand, text, kind, enabled, brand_enabled in data.terms:
            key = _brand_key(brand)
            try:
                if key not in groups:
                    # Keep IDs, so an unchanged import is also an unchanged rule version.
                    base = saved.get(key) or new_group(brand)
                    groups[key] = {**base, "name": brand, "terms": [],
                                   "enabled": True if brand_enabled is None else brand_enabled}
                if not text:
                    continue
                term = new_term(text, kind)
            except ValueError as error:
                skipped.append(f"{brand}: {error}")
                continue
            identity = term_key(text)
            if identity in owners:
                if owners[identity] != groups[key]["name"]:
                    skipped.append(f"“{text}” under {brand} already belongs to {owners[identity]}.")
                elif not replace and identity in before:
                    unchanged += 1
                continue
            owners[identity] = groups[key]["name"]
            if identity in before:
                term = {**before[identity][1], "text": text, "kind": kind, "enabled": enabled}
                unchanged += 1
            else:
                term["enabled"] = enabled
                added += 1
            groups[key]["terms"].append(term)
        removed += sum(k not in owners for k in before)
        result["brand_groups"] = list(groups.values())
        validate_groups(result["brand_groups"])
    for field_name, values, key in (("excluded_keywords", data.excluded, str.casefold),
                                    ("context_keywords", data.context, context_key)):
        if values is not None:
            result[field_name], *counts = _merge(cfg[field_name], values, key, replace)
            added, unchanged, removed = (a + b for a, b in zip((added, unchanged, removed), counts))
    if data.context is not None:
        parse_context("\n".join(result["context_keywords"]))  # At least one word must count.
        # Same rule as the editor: a first list turns the filter on, an empty one turns it off.
        result["context_only"] = bool(result["context_keywords"]) and (cfg["context_only"] or not cfg["context_keywords"])
    return ImportPlan(result, added, unchanged, removed, skipped)
