"""Shared identities, metric snapshots and brand credits for the desktop and Excel."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


_HANDLE = re.compile(r"[a-z0-9_.]{1,30}")
_CODE = re.compile(r"[A-Za-z0-9_-]+")
_POST_PATH = re.compile(r"/(?:[A-Za-z0-9_.]{1,30}/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?", re.I)
_PROFILE_PATH = re.compile(r"/[A-Za-z0-9_.]{1,30}/?")
_METRICS = ("likes", "comments", "views", "reposts")


def account_key(username: object) -> str:
    return str(username or "").strip().lstrip("@").lower()


def _instagram_path(url: str) -> str:
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("https", "http") or parts.netloc.lower() not in (
        "instagram.com", "www.instagram.com", "m.instagram.com",
    ):
        return ""
    return "" if any(p in {".", ".."} for p in parts.path.split("/")) else parts.path


def valid_instagram_url(url: str) -> bool:
    """Only link absolute Instagram profile and media URLs on the expected hosts."""
    path = _instagram_path(url)
    return bool(_POST_PATH.fullmatch(path) or _PROFILE_PATH.fullmatch(path))


def _media_pk(post: dict) -> str:
    for key in ("pk", "media_id", "id"):
        value = str(post.get(key) or "").split("_", 1)[0]
        if value.isascii() and value.isdigit():
            return "pk:" + value
    return ""


def post_id(post: dict) -> str:
    """Prefer the case-sensitive shortcode so URL-only records join full records.

    Keep anonymous observations separate, even if their captions agree. Attach an
    opaque ID once, so the same observation keeps its identity on reclassification.
    """
    code = str(post.get("shortcode") or post.get("code") or "").strip()
    if _CODE.fullmatch(code):
        return "sc:" + code
    url = str(post.get("post_url") or post.get("url") or "").strip()
    if url.startswith("/"):
        url = "https://www.instagram.com" + url
    elif "://" not in url:
        url = "https://" + url
    found = _POST_PATH.fullmatch(_instagram_path(url))
    if found:
        return "sc:" + found[1]
    known = str(post.get("post_id") or "")
    if known:
        return known
    pk = _media_pk(post)
    if pk:
        return pk
    post["post_id"] = "obs:" + uuid4().hex
    return post["post_id"]


def _read_cache_file(path: Path, username: str, *, legacy: bool = False) -> dict:
    if (not _HANDLE.fullmatch(username) or username in (".", "..") or
            re.fullmatch(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", username)):
        raise ValueError("Invalid account filename")
    # A cache read must never follow a profile or a file link out of the chosen directory.
    if (path.parent.name.casefold() == "user_data" or path.is_symlink()
            or path.parent.resolve() != path.parent.absolute()):
        raise ValueError("Unsafe cache path")
    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Unreadable cache JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("posts"), list):
        raise ValueError("Invalid cache structure")
    if legacy and "cache_version" not in data:
        return data
    if type(data.get("cache_version")) is not int or data["cache_version"] != 2:
        raise ValueError("Unsupported cache version (expected version 2)")
    profile = data.get("profile", {})
    if not isinstance(profile, dict) or (
        profile.get("username") and account_key(profile["username"]) != username
    ):
        raise ValueError("Invalid or mismatched account profile in cache")
    return data


def read_account_cache(cache_dir: str | Path, username: str) -> dict:
    """Read exactly one selected account's v2 cache. Callers validate individual posts."""
    handle = account_key(username)
    return _read_cache_file(Path(cache_dir) / (handle + ".json"), handle)


def _metric_records(cache_dir, handles: set[str], wanted: set[str], *, legacy: bool):
    """Use only selected profiles. Old callers may supply a separate flat cache folder."""
    folder = Path(cache_dir)
    for handle in sorted(handles):
        try:
            data = read_account_cache(folder, handle)
        except (OSError, ValueError):
            continue
        for item in data["posts"]:
            if not isinstance(item, dict) or account_key(item.get("username") or handle) != handle:
                continue
            if type(item.get("likes_hidden", False)) is not bool or any(
                item.get(k) is not None and (type(item[k]) is not int or item[k] < 0)
                for k in _METRICS
            ):
                continue
            if post_id(item) in wanted:
                yield item

    # Backwards compatibility for standalone unversioned shortcode caches. The
    # application's scan_cache, browser profile and grouped reports never use this.
    if (legacy and folder.name.casefold() == "cache" and folder.is_dir()
            and folder.resolve() == folder.absolute()
            and not {"user_data", "scan_cache"}.intersection(p.casefold() for p in folder.parts)):
        for path in sorted(folder.glob("*.json")):
            try:
                data = _read_cache_file(path, path.stem.lower(), legacy=True)
            except (OSError, ValueError):
                continue
            if "cache_version" not in data:
                for item in data["posts"]:
                    if isinstance(item, dict) and post_id(item) in wanted:
                        yield item


def _number(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value.replace(",", "")) if isinstance(value, str) else int(value)
        return number if number >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _metric_snapshot(records: list[dict], fallback: list[dict]) -> tuple[dict, list[str]]:
    """Use the first observation, filling missing values in order, then use cache.

    Explicitly hidden likes on any current observation override every numeric
    candidate. A stale cache may never hide or replace visible current counts.
    """
    snapshot, disagreements = {}, []
    for key in _METRICS:
        candidates = []
        for batch in (records, fallback):
            candidates = [_number(r.get(key)) for r in batch]
            candidates = [v for v in candidates if v is not None]
            if key == "likes":
                hidden = any(r.get("likes_hidden") is True for r in batch)
                snapshot["likes_hidden"] = hidden
                if hidden:
                    if any(not r.get("likes_hidden") and _number(r.get(key)) is not None for r in batch):
                        disagreements.append(key)
                    candidates = []
                    break
            if candidates:
                break
        snapshot[key] = candidates[0] if candidates else None
        if len(set(candidates)) > 1:
            disagreements.append(key)
    flags = [f"Conflicting metrics ({', '.join(disagreements)})"] if disagreements else []
    return snapshot, flags


def _merged_strings(first, second) -> list[str]:
    """Combine tag lists in discovery order. Some adapters provide username objects."""
    values = {}
    for group in (first, second):
        for raw in group if isinstance(group, (list, tuple)) else [group]:
            value = raw.get("username") if isinstance(raw, dict) else raw
            if isinstance(value, str) and value:
                values[value] = None
    return list(values)


def resolve_observations(records: Iterable[dict], cache_dir=None, *, legacy_cache=False) -> list[dict]:
    """Coalesce account/post pairs and share one metric snapshot across collaborators."""
    posts = list(records.values() if isinstance(records, Mapping) else records)
    aliases = defaultdict(set)
    for post in posts:
        pk = _media_pk(post)
        if pk and (key := post_id(post)).startswith("sc:"):
            aliases[pk].add(key)

    by_post = defaultdict(list)
    unique = {}
    for post in posts:
        handle = account_key(post.get("username"))
        key = post_id(post)
        if key in aliases and len(aliases[key]) == 1:
            key = next(iter(aliases[key]))
        by_post[key].append(post)
        pair = (handle, key)
        if pair not in unique:
            unique[pair] = dict(post, username=handle, post_id=key)
        else:
            current = unique[pair]
            for field in ("caption", "post_url", "post_type", "publish_date", "followers", "shortcode", "pk"):
                if current.get(field) in ("", None) and post.get(field) not in ("", None):
                    current[field] = post[field]
            for field in ("tagged_usernames", "coauthors", "review_flags"):
                if post.get(field):
                    current[field] = _merged_strings(current.get(field), post[field])

    fallback = defaultdict(list)
    if cache_dir and unique:
        handles = {pair[0] for pair in unique}
        for cached in _metric_records(cache_dir, handles, set(by_post), legacy=legacy_cache):
            fallback[post_id(cached)].append(cached)
    snapshots = {key: _metric_snapshot(items, fallback[key]) for key, items in by_post.items()}
    for (_, key), item in unique.items():
        metrics, flags = snapshots[key]
        if key.startswith("obs:"):
            flags = [*flags, "No stable media ID"]
        item.update(metrics)
        item["review_flags"] = _merged_strings(item.get("review_flags"), flags)
    return list(unique.values())


def brand_credits(post: dict) -> list[dict]:
    """The only adapter for old reports. Legacy keyword fields always denote brands."""
    matches = post.get("brand_matches")
    if matches is None:
        names = post.get("all_matched_keywords") or [post.get("matched_keyword")]
        matches = [{"brand_id": name, "brand_name": name, "matched_terms": [name],
                    "match_context": post.get("match_context") or "Caption"} for name in names if name]
    unique = {}
    for match in matches:
        if match.get("brand_name"):
            unique.setdefault(match.get("brand_id") or match["brand_name"], match)
    return list(unique.values())


def credit_detail(post: dict, match: dict) -> dict:
    """Preserve the mapping from each configured spelling to observed text and source."""
    evidence = match.get("evidence") or []
    sources = list(dict.fromkeys(e["source"] for e in evidence if e.get("source")))
    observed = list(dict.fromkeys(e["observed"] for e in evidence if e.get("observed")))
    context = match.get("match_context") or ", ".join(sources) or "Caption"
    flags = list(dict.fromkeys([*(post.get("review_flags") or []), *(match.get("review_flags") or [])]))
    return {
        "brand": match["brand_name"],
        "matched_terms": ", ".join(dict.fromkeys(match.get("matched_terms") or [])),
        "context": context,
        "match_sources": ", ".join(sources) or context,
        "observed": ", ".join(observed),
        "evidence": "\n".join(dict.fromkeys(
            f"{e.get('term', '')} → {e.get('observed', '')} [{e.get('source', '')}]" for e in evidence
        )),
        "review_flag": " · ".join(flags),
    }


def engagement(post: dict) -> int | None:
    """Subtotal of visible likes and comments. Both absent means unavailable."""
    values = [post.get(k) for k in ("likes", "comments") if post.get(k) is not None]
    return sum(values) if values else None


def non_video(post: dict) -> bool:
    return (post.get("post_type") or post.get("type")) in ("Post", "Photo", "Carousel", "Image")


def _summarize(posts: list[dict], brands: list[str]) -> dict:
    counts = dict.fromkeys(brands, 0)
    seen, credited = set(), set()
    views, engagements = [], []
    notes = set()
    for post in posts:
        key = post["post_id"]
        for match in brand_credits(post):
            brand = match["brand_name"]
            credit = (key, match.get("brand_id") or brand)
            if credit not in credited and brand in counts:
                counts[brand] += 1
                credited.add(credit)
        if key in seen:
            continue
        seen.add(key)
        if post.get("views") is not None:
            views.append(post["views"])
        elif not non_video(post):
            notes.add("Missing views")
        if (subtotal := engagement(post)) is not None:
            engagements.append(subtotal)
        if post.get("likes") is None:
            notes.add("Hidden likes" if post.get("likes_hidden") else "Missing likes")
        if post.get("comments") is None:
            notes.add("Missing comments")
        if any("Conflicting metrics" in s for s in post.get("review_flags", [])):
            notes.add("Conflicting metrics")
    if posts and not views and "Missing views" not in notes:
        notes.add("Non-video posts only")
    return {
        "counts": counts,
        "total_mentions": sum(counts.values()),
        "unique_matched_posts": len(seen),
        "total_engagement": sum(engagements) if engagements or not posts else None,
        "total_views": sum(views) if views or not posts else None,
        "metric_note": " · ".join(sorted(notes)),
    }


def account_summaries(posts: list[dict], scan_log: list[dict], brands: list[str]) -> list[dict]:
    """Per-account totals over resolved records, retaining creators with no credits."""
    labels, grouped = {}, defaultdict(list)
    for row in [*(scan_log or []), *posts]:
        handle = account_key(row.get("username"))
        if handle and not row.get("duplicate"):
            labels.setdefault(handle, str(row.get("account_label") or row.get("input") or handle))
    for post in posts:
        if brand_credits(post):
            grouped[post["username"]].append(post)
    return [dict(account=label, username=handle, **_summarize(grouped[handle], brands))
            for handle, label in labels.items()]


def global_summary(posts: list[dict]) -> dict:
    """Collapse collaborations once for each media ID and once per media/brand."""
    matched = [p for p in posts if brand_credits(p)]
    brands = list(dict.fromkeys(m["brand_name"] for p in matched for m in brand_credits(p)))
    return _summarize(matched, brands)
