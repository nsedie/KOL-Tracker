"""Design tokens and workspace helpers for the KOL Tracker dashboard."""
from __future__ import annotations

import platform
from collections.abc import Mapping
from textwrap import shorten
from typing import NamedTuple

from reporting import (
    account_key, account_summaries, brand_credits, credit_detail, global_summary,
    non_video, resolve_observations,
)

# Figma `App Tokens` (`Dark` mode)
SURFACE_CANVAS = "#0F1115"
SURFACE_SIDEBAR = "#16181D"
SURFACE_CARD = "#1D2026"
SURFACE_CARD_ELEVATED = "#252932"
SURFACE_ROW_ALT = "#191C22"
SURFACE_TERMINAL = "#101216"

BORDER_SUBTLE = "#2B2F3A"
BORDER_STRONG = "#3A4050"
BORDER_INSTAGRAM = "#E1306C"

ACCENT_IG_PINK = "#E1306C"
ACCENT_IG_PINK_HOVER = "#C8235D"
ACCENT_IG_PURPLE = "#833AB4"
ACCENT_EMERALD = "#22C55E"
ACCENT_EMERALD_HOVER = "#16A34A"
ACCENT_EMERALD_SOFT = "#14291E"
ACCENT_AMBER = "#F59E0B"
ACCENT_AMBER_SOFT = "#2B2112"
ACCENT_CYAN = "#06B6D4"
ACCENT_CYAN_SOFT = "#0E2930"
ACCENT_BLUE = "#3B82F6"
ACCENT_BLUE_SOFT = "#132238"
ACCENT_ROSE = "#F43F5E"
ACCENT_ROSE_HOVER = "#E11D48"
ACCENT_ROSE_SOFT = "#2D141C"
ACCENT_ORANGE = "#F97316"
ACCENT_INDIGO = "#818CF8"

TEXT_PRIMARY = "#F4F5F7"
TEXT_SECONDARY = "#A1A7B5"
TEXT_MUTED = "#6B7280"

UI_FONT = "Segoe UI" if platform.system() == "Windows" else "Helvetica"
MONO_FONT = "Consolas" if platform.system() == "Windows" else "Courier"

BRAND_COLOR_MAP = {
    "yamaha": ACCENT_BLUE,
    "bajaj": ACCENT_EMERALD,
    "hero": ACCENT_CYAN,
    "honda": ACCENT_INDIGO,
    "ktm": ACCENT_ORANGE,
    "ktm india": ACCENT_ORANGE,
    "royal enfield": ACCENT_AMBER,
    "suzuki": ACCENT_ROSE,
    "tvs": TEXT_SECONDARY,
}
_FALLBACK_BRAND_COLORS = (
    ACCENT_BLUE,
    ACCENT_EMERALD,
    ACCENT_CYAN,
    ACCENT_INDIGO,
    ACCENT_ORANGE,
    ACCENT_AMBER,
    ACCENT_ROSE,
    ACCENT_IG_PINK,
)


def brand_color(name: str) -> str:
    """Return a consistent semantic accent hex color for a brand keyword."""
    cleaned = str(name or "").strip().casefold()
    if cleaned in BRAND_COLOR_MAP:
        return BRAND_COLOR_MAP[cleaned]
    return _FALLBACK_BRAND_COLORS[sum(ord(ch) for ch in cleaned) % len(_FALLBACK_BRAND_COLORS)]


def _to_int(value: object) -> int:
    """Best-effort integer conversion for formatted engagement/view numbers."""
    try:
        if value is None or value == "":
            return 0
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return 0


def format_compact(value: object) -> str:
    """Format large integer metrics compactly while keeping missing values readable."""
    if value is None or value == "":
        return "—"
    if isinstance(value, str) and not value.replace(",", "").replace(".", "").isdigit():
        return value
    num = _to_int(value)
    if num >= 1_000_000:
        return f"{num / 1_000_000:.1f}M"
    if num >= 10_000:
        return f"{num / 1_000:.1f}K"
    return f"{num:,}"


def format_duration(seconds: float) -> str:
    """Format elapsed seconds as `MMm SSs`."""
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}m {secs:02d}s"


def mention_display_rows(results: list[dict]) -> list[dict]:
    """Expand one creator/post into a row per parent brand with its own evidence."""
    rows = []
    for res in resolve_observations(results):
        for match in brand_credits(res):
            rows.append({
                "platform": res.get("platform", "Instagram"),
                "account": res.get("account_label") or res.get("input") or res.get("username") or "—",
                "username": res.get("username") or "",
                "post_id": res["post_id"],
                **credit_detail(res, match),
                "post_type": res.get("post_type") or res.get("type") or "—",
                "publish_date": res.get("publish_date") or "—",
                "likes": "Hidden" if res.get("likes_hidden") else res.get("likes"),
                "comments": res.get("comments"),
                "views": "N/A" if res.get("views") is None and non_video(res) else res.get("views"),
                "reposts": res.get("reposts"),
                "shares": res.get("shares"),
                "followers": res.get("followers"),
                "caption": res.get("caption") or "",
                "post_url": res.get("post_url") or res.get("url") or "",
            })
    return rows


def _in_scope(row, network, account):
    if network not in ("", "All platforms") and row.get("platform", "Instagram") != network:
        return False
    if not account or account == "All Accounts":
        return True
    key = account.casefold()
    if key.startswith("fb · "):
        return account_key(row) == "fb:" + key[5:]
    if key.startswith("@"):
        return account_key(row) == key[1:]
    return key in (str(row.get("username") or "").casefold(),
                   str(row.get("account") or row.get("account_label") or row.get("input") or "").casefold())


def filter_mentions(
    results: list[dict],
    search: str = "",
    brand: str = "All Brands",
    account: str = "All Accounts",
    post_type: str = "All Types",
    network: str = "All platforms",
) -> list[dict]:
    """Filter flattened mention rows by query, brand, creator username, and post type."""
    q = search.strip().casefold()
    b_filter = None if brand in ("", "All Brands") else brand.casefold()
    t_filter = None if post_type in ("", "All Types") else post_type.casefold()

    filtered = []
    for row in mention_display_rows(results):
        if b_filter and str(row["brand"]).casefold() != b_filter:
            continue
        if not _in_scope(row, network, account):
            continue
        if t_filter and str(row["post_type"]).casefold() != t_filter:
            continue
        if q:
            haystack = " ".join(
                str(row.get(k) or "") for k in (
                    "platform", "account", "username", "brand", "matched_terms", "observed",
                    "caption", "post_url", "context", "review_flag",
                )
            ).casefold()
            if q not in haystack:
                continue
        filtered.append(row)
    return filtered


def summarize_brand_matrix(
    results: list[dict],
    scan_log: list[dict],
    keywords: list[str],
    search: str = "",
    account: str = "All Accounts",
    matches_only: bool = False,
    network: str = "All platforms",
) -> list[dict]:
    """Aggregate brand mention counts, engagement, and views per creator account."""
    rows = account_summaries(resolve_observations(results), scan_log, keywords)
    q = search.strip().casefold()
    out = []
    for row in rows:
        if matches_only and row["total_mentions"] == 0:
            continue
        if not _in_scope(row, network, account):
            continue
        if q and not any(q in str(row.get(k, "")).casefold() for k in ("account", "username", "platform")):
            continue
        out.append(row)
    return out


def filter_audit_rows(
    scan_log: list[dict],
    search: str = "",
    account: str = "All Accounts",
    matches_only: bool = False,
    network: str = "All platforms",
) -> list[dict]:
    """Filter scan audit rows by search query, creator handle, and match presence."""
    q = search.strip().casefold()
    out = []
    for row in scan_log or []:
        uname = str(row.get("username") or "")
        label = str(row.get("account_label") or row.get("input") or "")
        matches = int(row.get("matches") or 0)
        if matches_only and matches == 0:
            continue
        if not _in_scope(row, network, account):
            continue
        if q:
            haystack = f"{row.get('platform', '')} {label} {uname} {row.get('status', '')} {row.get('error', '')} {row.get('url', '')}".casefold()
            if q not in haystack:
                continue
        out.append(row)
    return out


class FacebookFeedback(NamedTuple):
    notice: str = ""
    issues: str = ""
    audit_index: int | None = None


def facebook_scan_feedback(scan_log: list[dict]) -> FacebookFeedback:
    """Report what was collected, independently of brand rules and display filters."""
    posts = matches = partial = failed = checked = 0
    first_issue = None
    reason = ""
    for index, row in enumerate(scan_log or []):
        if row.get("platform") != "Facebook" or not row.get("username") or row.get("duplicate"):
            continue
        status = str(row.get("status") or "")
        if not status or status.startswith(("OFFLINE", "SKIPPED", "PENDING", "PAUSED")):
            continue
        checked += 1
        posts += int(row.get("posts_scanned") or 0)
        matches += int(row.get("matches") or 0)
        if status.startswith("SUCCESS") and not row.get("error"):
            continue
        if status.startswith("FAILED"):
            failed += 1
        else:
            partial += 1
        if first_issue is None:
            first_issue = index
            reason = row.get("error") or status.partition(" - ")[2]
            if not reason and status not in ("PARTIAL", "FAILED"):
                reason = status

    if not checked:
        return FacebookFeedback()
    counts = " · ".join(f"{n} {label}" for n, label in ((partial, "partial"), (failed, "failed")) if n)
    notice = f"Facebook visible feed · {posts:,} {'post' if posts == 1 else 'posts'} collected in range"
    if posts:
        notice += f" · {matches:,} {'match' if matches == 1 else 'matches'}"
    if counts:
        notice += f" · {counts}. See Scan Audit."
        if reason:
            notice += " " + shorten(str(reason), width=100, placeholder="…")
    return FacebookFeedback(notice, counts, first_issue if not posts else None)


def compute_kpis(
    accounts: list[dict],
    scan_log: list[dict],
    results: list[dict],
    elapsed_seconds: float,
    speed: str,
    max_posts: int | str,
    is_scraping: bool,
    observations=None,
) -> dict:
    """Count scanned creator/post pairs and deduplicate global post and brand totals."""
    total_accounts = len({account_key(a) for a in accounts if a.get("username") and not a.get("duplicate")})
    valid = [r for r in (scan_log or []) if r.get("username") and not r.get("duplicate")]
    offline = any(str(r.get("status", "")).startswith("OFFLINE") for r in valid)
    if offline:
        processed = len({account_key(r) for r in valid if r.get("posts_scanned")})
    else:
        processed = len({account_key(r) for r in valid if not str(r.get("status", "")).startswith("PENDING")})
    matched = [r for r in resolve_observations(results) if brand_credits(r)]
    summary = global_summary(matched)
    total_mentions = summary["total_mentions"]
    matched_posts = summary["unique_matched_posts"]
    # Legacy aggregate counters cannot prove the number of distinct pairs.
    if observations is None:
        posts_scraped = sum(int(row.get("posts_scanned") or 0) for row in valid)
    elif isinstance(observations, Mapping):
        posts_scraped = len(observations)  # Report.observations is keyed by account and post.
    else:
        posts_scraped = len(resolve_observations(observations))
    hit_rate = len(matched) * 100 / posts_scraped if observations is not None and posts_scraped else None

    progress = (processed / total_accounts) if total_accounts else 0.0
    pct = int(round(progress * 100))
    remaining = max(0, total_accounts - processed)
    facebook = FacebookFeedback() if offline else facebook_scan_feedback(scan_log)
    if total_accounts == 0:
        accounts_sub = "Awaiting workbook"
    elif offline:
        accounts_sub = "Coverage unverified"
    elif facebook.issues:
        accounts_sub = facebook.issues
    elif processed >= total_accounts:
        accounts_sub = "100% complete · Done"
    else:
        accounts_sub = f"{pct}% complete · {remaining} remaining"

    avg_posts = (posts_scraped / processed) if processed else 0.0
    posts_sub = f"Avg {avg_posts:.0f} posts / account" if processed else "Ready"

    rate = f"{hit_rate:.1f}%" if hit_rate is not None else "—"
    mentions_sub = f"{matched_posts:,} matched posts · {rate} hit rate"

    runtime_val = format_duration(elapsed_seconds) if (is_scraping or elapsed_seconds > 0) else "--"
    runtime_sub = f"{speed} · {max_posts} posts cap" if (is_scraping or total_accounts > 0) else "Idle"

    return {
        "accounts_value": f"{processed} / {total_accounts}",
        "accounts_sub": accounts_sub,
        "facebook_feedback": facebook,
        "progress": progress,
        "posts_value": f"{posts_scraped:,}",
        "posts_sub": posts_sub,
        "mentions_value": f"{total_mentions:,}",
        "mentions_sub": mentions_sub,
        "matched_posts": matched_posts,
        "matched_pairs": len(matched),
        "scanned_pairs": posts_scraped,
        "total_mentions": total_mentions,
        "hit_rate": hit_rate,
        "total_views": summary["total_views"],
        "total_engagement": summary["total_engagement"],
        "global_summary": summary,
        "runtime_value": runtime_val,
        "runtime_sub": runtime_sub,
    }
