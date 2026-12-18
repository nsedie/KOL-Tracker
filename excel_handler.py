"""Excel input parsing and structured brand mention exports."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from reporting import (
    account_key, account_summaries, brand_credits, credit_detail, engagement,
    non_video, resolve_observations, valid_instagram_url,
)


class AmbiguousColumnError(ValueError):
    def __init__(self, columns: list[str]):
        self.columns = columns
        super().__init__(f"Choose the Instagram account column from: {', '.join(columns)}")


def normalize_account(value: object) -> tuple[str | None, str]:
    """Return (username, canonical profile URL); non-Instagram values return (None, reason)."""
    if value is None or pd.isna(value):
        return None, "Empty account"
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None, "Empty account"
    if re.search(r"(?:facebook\.com|fb\.com|fb\.watch)", text, re.I):
        return None, "Facebook URL"
    if text.startswith("@"): text = text[1:]
    if re.match(r"^(?:https?://)?(?:www\.)?instagram\.com(?:/|$)", text, re.I):
        parsed = urlparse(text if "://" in text else "https://" + text)
        parts = [p for p in parsed.path.split("/") if p]
        if not parts or parts[0].lower() in {"p", "reel", "reels", "tv", "explore", "accounts", "stories"}:
            return None, "Not an Instagram profile URL"
        text = parts[0]
    elif "://" in text or "/" in text:
        return None, "Non-Instagram link"
    username = text.strip().lstrip("@").strip()
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", username):
        return None, "Invalid Instagram handle"
    username = username.lower()
    return username, f"https://www.instagram.com/{username}/"


def _detect_account_column(df: pd.DataFrame) -> str:
    ignored = re.compile(r"^(?:platform|publication|brand(?: name)?|creator name|channel|views|likes|comments|shares)$", re.I)
    named = [str(c) for c in df.columns if not ignored.match(str(c).strip()) and re.search(r"instagram|account|profile|username|handle|link|url", str(c), re.I)]
    candidates = []
    for col in df.columns:
        if ignored.match(str(col).strip()): continue
        if df[col].dropna().empty: continue
        vals = [normalize_account(v)[0] is not None for v in df[col].dropna().head(100)]
        ratio = sum(vals) / len(vals) if vals else 0
        if ratio >= 0.5 or (str(col) in named and ratio > 0):
            candidates.append(str(col))
    priority = [c for c in candidates if c in named]
    selected = priority or candidates
    if len(selected) == 1: return selected[0]
    if not selected: raise ValueError("No Instagram account/profile column found in this workbook.")
    raise AmbiguousColumnError(selected)


def load_excel(path: str, account_column: str | None = None) -> tuple[list[dict], pd.DataFrame, dict]:
    """Load profile inputs, retaining source fields and skipped rows for the scan audit."""
    df = pd.read_excel(path)
    if df.empty: raise ValueError("The selected Excel sheet has no data rows.")
    account_column = account_column or _detect_account_column(df)
    if account_column not in df.columns: raise ValueError(f"Column not found: {account_column}")
    accounts, audit = [], []
    for idx, row in df.iterrows():
        value = row.get(account_column)
        username, normalized_url = normalize_account(value)
        item = {"original_row": idx, "input": value, "username": username, "url": normalized_url,
                "source": {str(k): (None if pd.isna(v) else v) for k, v in row.items()}}
        if username:
            accounts.append(item)
            audit.append({**item, "status": "PENDING", "posts_scanned": 0, "error": ""})
        else:
            audit.append({**item, "status": f"SKIPPED - {normalized_url}", "posts_scanned": 0, "error": normalized_url})
    return accounts, df, {"account_column": account_column, "audit": audit,
                          "skipped_facebook": sum("Facebook" in a["status"] for a in audit),
                          "skipped_non_ig": sum(a["status"].startswith("SKIPPED") and "Facebook" not in a["status"] for a in audit)}


def _account_label(item: dict) -> str:
    src = item.get("source") or {}
    return str(src.get("Publication") or src.get("Account Name") or src.get("Creator Name") or item.get("input") or item.get("username") or "")


_DETAIL = [
    "Account Name / Input", "IG Username", "Account URL", "Followers", "Matched Keyword",
    "All Matched Keywords", "Post Type", "Post Date", "Post URL", "Likes", "Comments", "Views",
    "Reposts", "Match Context", "Caption",
]
_EVIDENCE = [
    "Brand", "Matched Terms", "Match Sources", "All Matched Brands", "Post ID", "Review Flag",
    "Observed Text", "Match Evidence", "Unique Post", "Unique Brand Mention",
    "Views Counted Once", "Engagement Counted Once",
]
_UNAVAILABLE = "Unavailable in Instagram response"
_NON_VIDEO = "N/A - non-video post"
_NON_ADDITIVE = "For reference on each brand and creator row. This value repeats on shared posts."
_DETAIL_NOTES = {
    "Matched Keyword": "Reporting brand for this row. See Matched Terms for the actual keyword hits.",
    "All Matched Keywords": "All credited brand names on this observation, in reporting order.",
    "Match Evidence": "Configured term → observed wording [source]. Only this brand's evidence is shown.",
    "Unique Post": "Sum this column for distinct matched posts across all brands and creators.",
    "Unique Brand Mention": "Sum this column for distinct post and brand pairs across creators.",
    "Views Counted Once": "Sum for global views. Each post is counted on its first row only.",
    "Engagement Counted Once": "Sum for global engagement. Includes known likes and comments only.",
    **{name: _NON_ADDITIVE for name in ("Likes", "Comments", "Views", "Reposts")},
}


def _extras(original_df):
    # Keep the original export's field selection, including custom workbook columns.
    # Disambiguate new reserved names without losing the corresponding input data.
    excluded = {"Sr no", "Brand Name", "Platform", "Publication", "Link", "Shares"}
    reserved = set(_DETAIL + _EVIDENCE)
    columns = {}
    for column in original_df.columns:
        key = str(column)
        if key in excluded:
            continue
        header = key
        while header in reserved:
            header = "Source " + header
        reserved.add(header)
        columns[key] = header
    return columns


def _detail_rows(posts, original_df, brands, extra_keys):
    credited_posts, credited_brands = set(), set()
    order = {name: i for i, name in enumerate(brands)}
    for post in posts:
        src = post.get("source")
        if not src and post.get("original_row") in original_df.index:
            src = {str(k): v for k, v in original_df.loc[post["original_row"]].items()}
        src = src or {}
        label = post.get("account_label") or _account_label(dict(post, source=src))
        key = post["post_id"]
        credits = sorted(brand_credits(post), key=lambda m: order.get(m["brand_name"], len(order)))
        all_brands = ", ".join(m["brand_name"] for m in credits)
        likes = "Hidden by author" if post.get("likes_hidden") else post.get("likes")
        views = post.get("views")
        if views is None and non_video(post):
            views = _NON_VIDEO
        for match in credits:
            detail = credit_detail(post, match)
            first = key not in credited_posts
            credit = (key, match.get("brand_id") or detail["brand"])
            first_credit = credit not in credited_brands
            credited_posts.add(key)
            credited_brands.add(credit)
            yield [
                label, post["username"], post.get("account_url"), post.get("followers"),
                detail["brand"], all_brands, post.get("post_type") or post.get("type"),
                post.get("publish_date"), post.get("post_url") or post.get("url"),
                likes if likes is not None else _UNAVAILABLE,
                post["comments"] if post["comments"] is not None else _UNAVAILABLE,
                views if views is not None else _UNAVAILABLE,
                post["reposts"] if post["reposts"] is not None else _UNAVAILABLE,
                detail["context"], post.get("caption"), *(src.get(k) for k in extra_keys),
                detail["brand"], detail["matched_terms"], detail["match_sources"], all_brands,
                key, detail["review_flag"], detail["observed"], detail["evidence"],
                int(first), int(first_credit), views if first else 0, engagement(post) if first else 0,
            ]


def _hit_rate(audit):
    """Only current snapshots guarantee deduplicated observation counts."""
    if audit.get("unique_matched_posts") is not None and audit.get("posts_scanned"):
        return audit["unique_matched_posts"] / audit["posts_scanned"]
    return None


def _summary_rows(summaries, brands, audit):
    lookup = {account_key(a.get("username")): a for a in audit if not a.get("duplicate")}
    for row in summaries:
        source = lookup.get(row["username"], {})
        yield [
            row["account"], row["username"], *(row["counts"][brand] for brand in brands),
            row["total_mentions"], row["total_engagement"], row["total_views"],
            row["unique_matched_posts"], row["metric_note"], _hit_rate(source),
        ]


def _audit_rows(audit, summaries):
    lookup = {r["username"]: r for r in summaries}
    for row in audit:
        summary = {} if row.get("duplicate") else lookup.get(account_key(row.get("username")), {})
        yield [
            row.get("account_label") or row.get("input"), row.get("username"), row.get("url"),
            row.get("status"), row.get("posts_scanned", 0),
            summary.get("total_mentions", row.get("matches", 0)), row.get("error", ""),
            summary.get("unique_matched_posts", 0), row.get("report_mode"), row.get("rule_version"),
            row.get("date_range"), _hit_rate(row),
        ]


def _write_sheet(workbook, title, headers, rows, notes=None):
    ws = workbook.create_sheet(title)
    widths = [12] * len(headers)
    link_columns = {i for i, h in enumerate(headers, 1)
                    if title != "Brand Summary" and h in ("Account URL", "Post URL")}
    rate_column = len(headers) if headers[-1] == "Hit Rate" else None

    def write_row(index, values):
        for column, value in enumerate(values, 1):
            if isinstance(value, str):
                # openpyxl infers formulas from '=' and Excel errors from strings like '#N/A'.
                # Force literal text for every user-controlled string, including headers.
                value = ILLEGAL_CHARACTERS_RE.sub("", value)
            elif pd.isna(value):
                value = None
            cell = ws.cell(index, column, value)
            if isinstance(value, str):
                cell.data_type = "s"
                if index > 1 and column in link_columns and valid_instagram_url(value):
                    cell.hyperlink = value
                    cell.style = "Hyperlink"
            if column == rate_column and index > 1:
                cell.number_format = "0.0%"
            if index <= 200:
                widths[column - 1] = min(55, max(widths[column - 1], len(str(value or "")) + 2))

    write_row(1, headers)
    for index, values in enumerate(rows, 2):
        write_row(index, values)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell, width in zip(ws[1], widths):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F538D")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(cell.column)].width = width
        if notes and cell.value in notes:
            cell.comment = Comment(notes[cell.value], "IG Brand Mention Tracker")


def save_results(results: list[dict], original_df: pd.DataFrame, original_path: str,
                 scan_log: list[dict] | None = None, keywords: list[str] | None = None,
                 cache_dir: str | None = None) -> str:
    """Export a frozen report. Legacy keyword headers contain only parent brands."""
    audit = scan_log or []
    posts = resolve_observations(
        results, cache_dir, legacy_cache=all("brand_matches" not in r for r in results)
    )
    credited = list(dict.fromkeys(m["brand_name"] for post in posts for m in brand_credits(post)))
    brands = list(dict.fromkeys(keywords if keywords is not None else credited))
    if set(credited).difference(brands):
        raise ValueError("The results and reporting brands belong to different rule versions.")
    summaries = account_summaries(posts, audit, brands)
    extras = _extras(original_df)

    workbook = Workbook()
    workbook.remove(workbook.active)
    _write_sheet(workbook, "Brand Mentions", [*_DETAIL, *extras.values(), *_EVIDENCE],
                 _detail_rows(posts, original_df, brands, extras), _DETAIL_NOTES)
    _write_sheet(workbook, "Brand Summary", [
        "Account", "IG Username", *brands, "Total Mentions", "Total Engagement (Likes+Comments)",
        "Total Views", "Unique Matched Posts", "Metric Notes", "Hit Rate",
    ], _summary_rows(summaries, brands, audit), {
        "Total Mentions": "Per-creator brand credits. A shared post can count for more than one creator.",
        "Total Engagement (Likes+Comments)": "Sum of available likes and comments per matched post. See Metric Notes for gaps.",
        "Total Views": "Sum of available views per matched post. A blank means no known values.",
        "Hit Rate": "Matched creator/post pairs divided by scanned creator/post pairs. Blank if unavailable.",
    })
    _write_sheet(workbook, "Scan Log", [
        "Account Name / Input", "IG Username", "Account URL", "Status", "Posts Scanned in Date Range",
        "Matches", "Error Details", "Unique Matched Posts", "Report Mode", "Rule Version",
        "Date Range", "Hit Rate",
    ], _audit_rows(audit, summaries), {"Matches": "Total brand credits for this account."})

    # Exclusive creation also protects two exports made in the same second.
    folder = Path(original_path).absolute().parent
    stem = f"IG_Brand_Mentions_{datetime.now():%Y-%m-%d_%H-%M-%S}"
    suffix = 0
    while True:
        path = folder / (stem + (f"_{suffix}" if suffix else "") + ".xlsx")
        try:
            stream = path.open("xb")
            break
        except FileExistsError:
            suffix += 1
    with stream:
        workbook.save(stream)
    return str(path)
