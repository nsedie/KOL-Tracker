"""Excel input parsing and structured brand mention exports."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from reporting import (
    account_key, account_summaries, brand_credits, credit_detail, engagement,
    non_video, resolve_observations,
)
from social_urls import normalize_facebook_account, platform_from_url, valid_social_url


def save_creator_template(path):
    """Create a blank, two-platform workbook. Only the first tab is imported."""
    book = Workbook()
    data = book.active
    data.title = "Creators"
    data.append(["Publication", "Instagram", "Facebook"])
    data.sheet_view.showGridLines = False
    data.freeze_panes = "A2"
    data.sheet_properties.pageSetUpPr.fitToPage = True
    data.sheet_properties.tabColor = "336CD7"
    for col, width, color, tip in (
        ("A", 32, "20304B", "Optional display name for the creator or publication."),
        ("B", 47, "AD285D", "Instagram username or profile link. Leave blank if not applicable."),
        ("C", 55, "2557B5", "Facebook Page or profile link. Paste long numeric IDs as links."),
    ):
        data.column_dimensions[col].width = width
        cell = data[col + "1"]
        cell.fill = PatternFill("solid", fgColor=color)
        cell.font = Font(name="Calibri", size=12, bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center", indent=1)
        cell.comment = Comment(tip, "KOL Tracker")
        for row in range(2, 102):
            value = data[col + str(row)]
            value.number_format = "@"
            value.fill = PatternFill("solid", fgColor="EFF4FB" if row % 2 == 0 else "F9FBFD")
    data.row_dimensions[1].height = 28
    help_sheet = book.create_sheet("Instructions")
    help_sheet.sheet_view.showGridLines = False
    help_sheet.column_dimensions["A"].width = 26
    help_sheet.column_dimensions["B"].width = 87
    for title, body in (
        ("KOL Tracker", "Instagram and Facebook creator list"),
        ("1. Creators", "Enter one creator per row on the Creators tab. Keep the column names in row 1."),
        ("2. Publication", "Optional name to show in the tracker and report."),
        ("3. Instagram", "Enter a username such as @demo_rides or a full Instagram profile link."),
        ("4. Facebook", "Use a Page or profile URL, for example https://www.facebook.com/demo.rides/"),
        ("5. Missing account", "Leave either platform blank if the creator uses only one. Each account is scanned separately."),
        ("6. Run a scan", "Save the workbook. In KOL Tracker, choose Upload Excel, sign in, set your dates and select Start Scan."),
        ("Privacy", "Keep passwords and other sensitive information out of this workbook. Extra columns may appear in reports."),
    ):
        help_sheet.append([title, body])
        row = help_sheet.max_row
        help_sheet.row_dimensions[row].height = 40
        for cell in help_sheet[row]:
            cell.font = Font(bold=row == 1 or cell.column == 1, color="FFFFFF" if row == 1 else "20304B")
            cell.fill = PatternFill("solid", fgColor="20304B" if row == 1 else "EFF4FB" if row % 2 == 0 else "FFFFFF")
            cell.alignment = Alignment(wrap_text=True, vertical="center", indent=1)
    book.save(path)


class AmbiguousColumnError(ValueError):
    def __init__(self, columns: list[str]):
        self.columns = columns
        super().__init__(f"Choose an account column from {', '.join(columns)}.")


def normalize_account(value: object) -> tuple[str | None, str]:
    """Return (username, canonical profile URL); non-Instagram values return (None, reason)."""
    if value is None or pd.isna(value):
        return None, "Empty account"
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None, "Empty account"
    platform = platform_from_url(text)
    if platform == "Facebook":
        return None, "Facebook URL"
    if platform == "Instagram":
        path = urlsplit(text if "://" in text else "https://" + text).path.strip("/")
        path = re.sub(r"/(?:reels|tagged|guides|channel)$", "", path, flags=re.I)
        if not path or "/" in path or path.lower() in {
            "p", "reel", "reels", "tv", "explore", "accounts", "stories", "direct", "share",
        }:
            return None, "Not an Instagram profile URL"
        text = path
    elif "://" in text or "/" in text or text.lower().startswith("www."):
        return None, "Non-Instagram link"
    username = text.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", username) or ".." in username or username.startswith(".") or username.endswith("."):
        return None, "Invalid Instagram handle"
    username = username.lower()
    return username, f"https://www.instagram.com/{username}/"


_PLATFORMS = {"instagram": "Instagram", "insta": "Instagram", "ig": "Instagram",
              "facebook": "Facebook", "fb": "Facebook"}


def _column_platform(name: str) -> str | None:
    words = re.findall(r"[a-z]+", name.lower())
    hints = {_PLATFORMS[word] for word in words if word in _PLATFORMS}
    if len(hints) == 1:
        return next(iter(hints))
    match = re.fullmatch(r"(facebook|fb|instagram|ig)(?:link|url|username|page|id|profile|handle)", name.lower())
    return _PLATFORMS[match[1]] if match else None


def _detect_account_columns(df: pd.DataFrame) -> list[str]:
    ignored = re.compile(r"^(?:platform|publication|brand(?: name)?|creator name|channel)$|"
                         r"\b(?:followers|views|likes|comments|shares|reactions|engagement|reach)\b", re.I)
    named, candidates, priority = [], [], []
    for col in df.columns:
        header = str(col).strip()
        if ignored.search(header.replace("_", " ")):
            continue
        hint = _column_platform(header)
        if hint or re.search(r"account|profile|username|handle|link|url", header, re.I):
            named.append(col)
        sample = df[col].dropna().head(100)
        if sample.empty:
            continue
        valid = 0
        for value in sample:
            platform = platform_from_url(value) or hint
            normalize = normalize_facebook_account if platform == "Facebook" else normalize_account
            valid += normalize(value)[0] is not None
        if valid and col in named:
            priority.append(col)
        elif valid / len(sample) >= 0.5:
            candidates.append(col)

    # A pair of dedicated IG/FB columns is intentional. Two alternatives for
    # the same platform still need the existing column mapping dialog.
    dedicated = [col for col in named if _column_platform(col)]
    if len(dedicated) == 2 and len({_column_platform(col) for col in dedicated}) == 2:
        return dedicated
    selected = priority or named or candidates
    if len(selected) == 1:
        return selected
    if not selected:
        raise ValueError("No Instagram or Facebook account column found in this workbook.")
    raise AmbiguousColumnError(selected)


def _profile(value, column_hint, platform_cell):
    """Explicit platform declarations take precedence. Flag contradictory URLs."""
    label = str(platform_cell or "").strip().casefold()
    detected = platform_from_url(value)
    platform = column_hint or _PLATFORMS.get(label) or detected or "Instagram"
    if not column_hint and label and label not in _PLATFORMS:
        return platform, None, f"Unsupported platform “{platform_cell}”"
    if detected and detected != platform:
        return platform, None, f"{detected} URL in {platform} field"
    normalize = normalize_facebook_account if platform == "Facebook" else normalize_account
    return platform, *normalize(value)


def _native_links(path, df, columns):
    """Read stored targets on the selected columns only. Never open a link or evaluate a formula."""
    links = {}
    if Path(path).suffix.lower() != ".xlsx":
        return links
    # pandas reads cached cell values. Normal openpyxl mode exposes the native
    # hyperlink behind a display name, which its read-only mode omits.
    workbook = load_workbook(path, data_only=False, keep_links=False)
    try:
        sheet = workbook.worksheets[0]
        for col in columns:
            position = df.columns.get_loc(col) + 1
            for index in df.index:
                cell = sheet.cell(row=index + 2, column=position)
                if cell.data_type == "f":
                    links[index, col] = (None, "Formula cell. Paste a profile URL or insert an Excel hyperlink.")
                elif cell.hyperlink:
                    target = cell.hyperlink.target
                    if not isinstance(target, str) or not re.match(r"^https?://", target, re.I) or not platform_from_url(target):
                        links[index, col] = (None, "Unsupported hyperlink. Use an Instagram or Facebook profile URL.")
                    else:
                        links[index, col] = (target, "")
    finally:
        workbook.close()
    return links


def load_excel(path: str, account_column: str | None = None) -> tuple[list[dict], pd.DataFrame, dict]:
    """Load mixed account rows or paired platform columns, preserving source indices."""
    df = pd.read_excel(path, dtype=object)
    if df.empty: raise ValueError("The selected Excel sheet has no data rows.")
    df.columns = [str(c) for c in df.columns]
    columns = [account_column] if account_column else _detect_account_columns(df)
    if any(col not in df.columns for col in columns):
        raise ValueError(f"Column not found: {account_column}")
    platform_col = next((c for c in df.columns if c.strip().casefold() == "platform"), None)
    links = _native_links(path, df, columns)
    accounts, audit = [], []
    for idx, row in df.iterrows():
        source = {k: (None if pd.isna(v) else v) for k, v in row.items()}
        # Leave blank alternatives alone, but retain a fully empty input as a skipped row.
        populated = [col for col in columns if (idx, col) in links or
                     (source[col] is not None and str(source[col]).strip())]
        for col in populated or columns[:1]:
            value = source[col]
            target, error = links.get((idx, col), (value, ""))
            platform, username, url = _profile(target, _column_platform(col), source.get(platform_col))
            if error:
                username, url = None, error
            item = {"original_row": idx, "source_column": col, "input": value, "platform": platform,
                    "username": username, "url": url if username else "", "source": source}
            if username:
                accounts.append(item)
            audit.append({**item, "status": "PENDING" if username else f"SKIPPED - {url}",
                          "posts_scanned": 0, "error": "" if username else url})
    skipped = [a for a in audit if not a["username"]]
    skipped_fb = sum(a["platform"] == "Facebook" or "Facebook URL" in a["error"] for a in skipped)
    return accounts, df, {
        "account_column": " + ".join(columns), "account_columns": columns, "audit": audit,
        "instagram_count": sum(a["platform"] == "Instagram" for a in accounts),
        "facebook_count": sum(a["platform"] == "Facebook" for a in accounts),
        "skipped_count": len(skipped), "skipped_facebook": skipped_fb, "skipped_non_ig": len(skipped) - skipped_fb,
    }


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
    "Platform", "Reactions", "Shares", "Reactions Counted Once", "Shares Counted Once",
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
    "Engagement Counted Once": "Sum for global engagement. Includes Instagram likes or Facebook reactions plus comments.",
    "Reactions Counted Once": "Total Facebook reactions counted once per post.",
    "Shares Counted Once": "Shares counted once per post, separate from Instagram reposts.",
    "Reactions": "All Facebook reactions, including likes. " + _NON_ADDITIVE,
    **{name: _NON_ADDITIVE for name in ("Likes", "Comments", "Views", "Reposts", "Shares")},
}


def _extras(original_df):
    # Keep the original export's field selection, including custom workbook columns.
    # Disambiguate new reserved names without losing the corresponding input data.
    excluded = {"Sr no", "Brand Name", "Platform", "Publication", "Link", "Shares"}
    reserved = set(_DETAIL + _EVIDENCE + ["Username"])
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
        platform = post.get("platform") or "Instagram"
        facebook = platform == "Facebook"
        missing = "Unavailable in Facebook response" if facebook else _UNAVAILABLE
        credits = sorted(brand_credits(post), key=lambda m: order.get(m["brand_name"], len(order)))
        all_brands = ", ".join(m["brand_name"] for m in credits)
        likes = "Hidden by author" if post.get("likes_hidden") else post.get("likes")
        reactions = likes if likes is not None else missing
        shares = post.get("shares")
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
                None if facebook else reactions,
                post["comments"] if post["comments"] is not None else missing,
                views if views is not None else missing,
                None if facebook else (post["reposts"] if post["reposts"] is not None else missing),
                detail["context"], post.get("caption"), *(src.get(k) for k in extra_keys),
                detail["brand"], detail["matched_terms"], detail["match_sources"], all_brands,
                key, detail["review_flag"], detail["observed"], detail["evidence"],
                int(first), int(first_credit), views if first else 0, engagement(post) if first else 0,
                platform, reactions if facebook else None,
                shares if shares is not None else (missing if facebook else None),
                (post.get("likes") if first else 0) if facebook else None, shares if first else 0,
            ]


def _hit_rate(audit):
    """Only current snapshots guarantee deduplicated observation counts."""
    if audit.get("unique_matched_posts") is not None and audit.get("posts_scanned"):
        return audit["unique_matched_posts"] / audit["posts_scanned"]
    return None


def _summary_rows(summaries, brands, audit, platform_columns):
    lookup = {account_key(a): a for a in audit if not a.get("duplicate")}
    for row in summaries:
        source = lookup.get(account_key(row), {})
        extra = {"Platform": row.get("platform") or "Instagram",
                 "Total Reactions": row.get("total_reactions"), "Total Shares": row.get("total_shares")}
        yield [
            row["account"], row["username"], *(row["counts"][brand] for brand in brands),
            row["total_mentions"], row["total_engagement"], row["total_views"],
            row["unique_matched_posts"], row["metric_note"], *(extra[col] for col in platform_columns),
            _hit_rate(source),
        ]


def _audit_rows(audit, summaries):
    lookup = {account_key(r): r for r in summaries}
    for row in audit:
        summary = {} if row.get("duplicate") else lookup.get(account_key(row), {})
        yield [
            row.get("account_label") or row.get("input"), row.get("username"), row.get("url"),
            row.get("status"), row.get("posts_scanned", 0),
            summary.get("total_mentions", row.get("matches", 0)), row.get("error", ""),
            summary.get("unique_matched_posts", 0), row.get("report_mode"), row.get("rule_version"),
            row.get("date_range"), row.get("platform") or "Instagram", row.get("source_column"),
            row.get("rule_profile"), _hit_rate(row),
        ]


def _write_sheet(workbook, title, headers, rows, notes=None):
    ws = workbook.create_sheet(title)
    # Keep the established Instagram format. In social reports the platform is
    # part of the account identity, so keep it visible beside the account name.
    social = len(headers) > 1 and headers[1] == "Username" and "Platform" in headers
    if social:
        platform_index = headers.index("Platform")

        def with_platform(values):
            return [values[0], values[platform_index], *values[1:platform_index], *values[platform_index + 1:]]

        headers = with_platform(headers)
        rows = map(with_platform, rows)
    widths = [12] * len(headers)
    link_columns = {i for i, h in enumerate(headers, 1)
                    if title != "Brand Summary" and h in ("Account URL", "Post URL")}
    platform_column = headers.index("Platform") if link_columns else None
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
                if (index > 1 and column in link_columns and valid_social_url(value)
                        and platform_from_url(value) == values[platform_column]):
                    cell.hyperlink = value
                    cell.style = "Hyperlink"
            if column == rate_column and index > 1:
                cell.number_format = "0.0%"
            if social and index > 1 and column == 2 and value in ("Facebook", "Instagram"):
                fb = value == "Facebook"
                cell.font = Font(bold=True, color="2456A8" if fb else "98214C")
                cell.fill = PatternFill("solid", fgColor="EAF2FF" if fb else "FDECF3")
            if index <= 200:
                widths[column - 1] = min(55, max(widths[column - 1], len(str(value or "")) + 2))

    write_row(1, headers)
    for index, values in enumerate(rows, 2):
        write_row(index, values)
    ws.freeze_panes = "C2" if social else "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell, width in zip(ws[1], widths):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F538D")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(cell.column)].width = min(width, 30) if social and cell.column == 1 else width
        if notes and cell.value in notes:
            cell.comment = Comment(notes[cell.value], "KOL Tracker")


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
    facebook = any(row.get("platform") == "Facebook" for row in [*audit, *posts])
    username_header = "Username" if facebook else "IG Username"
    engagement_header = "Total Engagement (Likes/Reactions+Comments)" if facebook else "Total Engagement (Likes+Comments)"
    # Preserve the original summary column offsets for legacy Instagram-only
    # callers. Current uploads provide source_column on every audit record.
    platform_columns = ["Platform"] if facebook or any(r.get("source_column") for r in audit) else []
    if facebook:
        platform_columns += ["Total Reactions", "Total Shares"]

    workbook = Workbook()
    workbook.remove(workbook.active)
    _write_sheet(workbook, "Brand Mentions", [_DETAIL[0], username_header, *_DETAIL[2:], *extras.values(), *_EVIDENCE],
                 _detail_rows(posts, original_df, brands, extras), _DETAIL_NOTES)
    _write_sheet(workbook, "Brand Summary", [
        "Account", username_header, *brands, "Total Mentions", engagement_header,
        "Total Views", "Unique Matched Posts", "Metric Notes", *platform_columns, "Hit Rate",
    ], _summary_rows(summaries, brands, audit, platform_columns), {
        "Total Mentions": "Per-creator brand credits. A shared post can count for more than one creator.",
        engagement_header: "Instagram likes or Facebook reactions plus comments per matched post. Shares excluded.",
        "Total Reactions": "Available Facebook reactions, counted once per matched post for this account.",
        "Total Shares": "Available shares, counted separately from reposts and engagement.",
        "Total Views": "Sum of available views per matched post. A blank means no known values.",
        "Hit Rate": "Matched creator/post pairs divided by scanned creator/post pairs. Blank if unavailable.",
    })
    _write_sheet(workbook, "Scan Log", [
        "Account Name / Input", username_header, "Account URL", "Status", "Posts Scanned in Date Range",
        "Matches", "Error Details", "Unique Matched Posts", "Report Mode", "Rule Version",
        "Date Range", "Platform", "Source Column", "Industry Profile", "Hit Rate",
    ], _audit_rows(audit, summaries), {"Matches": "Total brand credits for this account."})

    # Exclusive creation also protects two exports made in the same second.
    folder = Path(original_path).absolute().parent
    stem = f"{'Social' if facebook else 'IG'}_Brand_Mentions_{datetime.now():%Y-%m-%d_%H-%M-%S}"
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
