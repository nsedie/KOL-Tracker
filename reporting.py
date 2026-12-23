"""Shared identities, metric snapshots and brand credits for the desktop and Excel."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from social_urls import facebook_post_id, facebook_profile_url, valid_facebook_url


_HANDLE = re.compile(r"[a-z0-9_.]{1,30}")
_CODE = re.compile(r"[A-Za-z0-9_-]+")
_POST_PATH = re.compile(r"/(?:[A-Za-z0-9_.]{1,30}/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?", re.I)
_PROFILE_PATH = re.compile(r"/[A-Za-z0-9_.]{1,30}/?")
_METRICS = ("likes", "comments", "views", "reposts", "shares")
_ROUNDED_VIEWS = "Facebook displays rounded Reel views ("


def _view_notes(record):
    return [s for s in record.get("review_flags") or [] if isinstance(s, str) and s.startswith(_ROUNDED_VIEWS)]


def account_key(username: object) -> str:
    """Internal account identity. Display and storage use the bare handle."""
    facebook = False
    if isinstance(username, Mapping):
        facebook = username.get("platform") == "Facebook"
        username = username.get("username")
    name = str(username or "").strip().lstrip("@").lower()
    return "fb:" + name if facebook and name else name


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
    if post.get("platform") == "Facebook":
        key = facebook_post_id(post.get("post_url") or post.get("url") or "")
        if key:
            return key
        known = str(post.get("post_id") or "")
        if known.startswith("fb:obs:"):
            return known
        code = known.removeprefix("fb:") or str(post.get("id") or post.get("shortcode") or post.get("pk") or "")
        if _CODE.fullmatch(code):
            return "fb:" + code
        post["post_id"] = "fb:obs:" + uuid4().hex
        return post["post_id"]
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
    if known and not known.startswith("fb:"):
        return known
    pk = _media_pk(post)
    if pk:
        return pk
    post["post_id"] = "obs:" + uuid4().hex
    return post["post_id"]


def _read_cache_file(path: Path, username: str, *, platform="Instagram", legacy: bool = False) -> dict:
    valid_handle = facebook_profile_url(username) if platform == "Facebook" else _HANDLE.fullmatch(username)
    if (not valid_handle or username in (".", "..") or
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
    if data.get("platform", "Instagram") != platform:
        raise ValueError("The cache belongs to a different platform")
    if legacy and "cache_version" not in data:
        return data
    if type(data.get("cache_version")) is not int or data["cache_version"] != 2:
        raise ValueError("Unsupported cache version (expected version 2)")
    profile = data.get("profile", {})
    if (not isinstance(profile, dict) or profile.get("platform", platform) != platform
            or (platform == "Facebook" and not profile.get("username"))
            or not isinstance(profile.get("username", ""), str)
            or (profile.get("username") and account_key(profile["username"]) != username)):
        raise ValueError("Invalid or mismatched account profile in cache")
    return data


def read_account_cache(cache_dir: str | Path, username: str, platform="Instagram") -> dict:
    """Read exactly one selected account's v2 cache. Callers validate individual posts."""
    handle = account_key(username)
    folder = Path(cache_dir)
    if platform == "Facebook":
        folder /= "facebook"
    elif platform != "Instagram":
        raise ValueError("Unsupported cache platform")
    return _read_cache_file(folder / (handle + ".json"), handle, platform=platform)


def facebook_cache_post(item: dict, handle: str) -> dict:
    """Validate a Facebook observation and retain only normalized collector fields."""
    if not isinstance(item, dict) or item.get("platform") != "Facebook":
        raise ValueError("malformed")
    if account_key(item.get("username", handle)) != handle:
        raise ValueError("different account")
    url = item.get("post_url")
    if not isinstance(url, str) or not valid_facebook_url(url):
        raise ValueError("malformed")
    key = facebook_post_id(url)
    if not key or item.get("post_id", key) != key:
        raise ValueError("malformed")
    day = item.get("publish_date")
    try:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError()
    except ValueError:
        raise ValueError("invalid date") from None
    for field in (*_METRICS, "publish_timestamp"):
        if item.get(field) is not None and (type(item[field]) is not int or item[field] < 0):
            raise ValueError("malformed")
    if item.get("publish_timestamp"):
        try:
            utc_day = datetime.fromtimestamp(item["publish_timestamp"], timezone.utc).date().isoformat()
        except (OSError, ValueError, OverflowError):
            utc_day = None
        if utc_day != day:
            raise ValueError("inconsistent timestamp")
    if (item.get("post_type", "Post") not in ("Post", "Carousel", "Video", "Reel")
            or not isinstance(item.get("caption"), (str, type(None)))
            or any(k in item and type(item[k]) is not bool for k in ("likes_hidden", "pinned"))):
        raise ValueError("malformed")
    for field in ("tagged_usernames", "coauthors", "review_flags"):
        values = item.get(field, [])
        if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
            raise ValueError("malformed")
    fields = ("post_url", "publish_date", "publish_timestamp", "caption", "tagged_usernames",
              "coauthors", "review_flags", "likes_hidden", "pinned", *_METRICS)
    post = {k: item[k] for k in fields if k in item}
    return dict(post, post_id=key, platform="Facebook", username=handle, post_type=item.get("post_type", "Post"))


def write_facebook_cache(cache_dir: str | Path, username: str, posts: Iterable[dict], followers=None) -> Path:
    """Merge dated Facebook posts atomically. Never replace unreadable or incompatible data."""
    handle = account_key(username)
    path = Path(cache_dir) / "facebook" / (handle + ".json")
    try:
        old = _read_cache_file(path, handle, platform="Facebook")
    except FileNotFoundError:
        old = {"profile": {}, "posts": []}
    stored = {}
    for item in old["posts"]:
        record = facebook_cache_post(item, handle)
        stored[record["post_id"]] = record
    incoming = []
    for post in posts:
        if not isinstance(post, dict):
            raise ValueError("Invalid Facebook record")
        incoming.append(facebook_cache_post({"platform": "Facebook", **post}, handle))
    for record in resolve_observations(incoming):
        key = record["post_id"]
        if key in stored:
            # A later scan supersedes old figures. Only use the old post for missing values.
            metrics, flags = _metric_snapshot([record], [stored[key]])
            if flags:
                record["review_flags"] = _merged_strings(record.get("review_flags"), flags)
            record.update(metrics)
        stored[key] = record
    if followers is None:
        followers = old["profile"].get("followers")
    if followers is not None and (type(followers) is not int or followers < 0):
        raise ValueError("Invalid Facebook follower count")
    payload = {
        "cache_version": 2, "platform": "Facebook",
        "profile": {"username": handle, "followers": followers},
        "posts": list(stored.values()),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with temp:
            json.dump(payload, temp, ensure_ascii=False, allow_nan=False)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return path


def _metric_records(cache_dir, handles: set[str], wanted: set[str], *, legacy: bool):
    """Use only selected profiles. Old callers may supply a separate flat cache folder."""
    folder = Path(cache_dir)
    for account in sorted(handles):
        platform = "Facebook" if account.startswith("fb:") else "Instagram"
        handle = account.removeprefix("fb:")
        try:
            data = read_account_cache(folder, handle, platform)
        except (OSError, ValueError):
            continue
        for item in data["posts"]:
            if platform == "Facebook":
                try:
                    record = facebook_cache_post(item, handle)
                except ValueError:
                    continue
                if record["post_id"] in wanted:
                    yield record
                continue
            if not isinstance(item, dict) or account_key(item.get("username") or handle) != handle:
                continue
            if item.get("platform", "Instagram") != "Instagram":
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
    if (legacy and not any(h.startswith("fb:") for h in handles)
            and folder.name.casefold() == "cache" and folder.is_dir()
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
    snapshot, disagreements, view_notes = {}, [], []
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
        if key == "views" and candidates:
            source = next(r for r in batch if _number(r.get("views")) == candidates[0])
            view_notes = _view_notes(source)
        if len(set(candidates)) > 1:
            disagreements.append(key)
    flags = [f"Conflicting metrics ({', '.join(disagreements)})"] if disagreements else []
    return snapshot, flags + view_notes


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
        if post.get("platform") == "Facebook":
            continue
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
        pair = (account_key(post), key)
        if pair not in unique:
            unique[pair] = dict(post, username=handle, post_id=key, platform=post.get("platform") or "Instagram")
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
        if key.startswith(("obs:", "fb:obs:")):
            flags = [*flags, "No stable media ID"]
        item.update(metrics)
        # The rounding label belongs to the selected view count, not to an
        # earlier observation of the same Reel on a resumed scan.
        prior = item.get("review_flags")
        if key.startswith("fb:") and prior:
            prior = [s for s in prior if isinstance(s, str) and not s.startswith(_ROUNDED_VIEWS)]
        item["review_flags"] = _merged_strings(prior, flags)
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
    """Visible likes (all reactions on Facebook) plus comments, excluding shares."""
    values = [post.get(k) for k in ("likes", "comments") if post.get(k) is not None]
    return sum(values) if values else None


def non_video(post: dict) -> bool:
    return (post.get("post_type") or post.get("type")) in ("Post", "Photo", "Carousel", "Image")


def _summarize(posts: list[dict], brands: list[str]) -> dict:
    counts = dict.fromkeys(brands, 0)
    seen, credited = set(), set()
    views, engagements = [], []
    reactions, shares = [], []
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
            if _view_notes(post):
                notes.add("Includes rounded Reel views")
        elif not non_video(post):
            notes.add("Missing views")
        if (subtotal := engagement(post)) is not None:
            engagements.append(subtotal)
        if post.get("platform") == "Facebook" and post.get("likes") is not None:
            reactions.append(post["likes"])
        if post.get("shares") is not None:
            shares.append(post["shares"])
        if post.get("likes") is None:
            field = "reactions" if post.get("platform") == "Facebook" else "likes"
            notes.add(("Hidden " if post.get("likes_hidden") else "Missing ") + field)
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
        "total_reactions": sum(reactions) if reactions else None,
        "total_shares": sum(shares) if shares else None,
        "metric_note": " · ".join(sorted(notes)),
    }


def account_summaries(posts: list[dict], scan_log: list[dict], brands: list[str]) -> list[dict]:
    """Per-account totals over resolved records, retaining creators with no credits."""
    accounts, grouped = {}, defaultdict(list)
    for row in [*(scan_log or []), *posts]:
        key = account_key(row)
        if key and not row.get("duplicate") and key not in accounts:
            handle = account_key(row.get("username"))
            accounts[key] = {
                "account": str(row.get("account_label") or row.get("input") or handle),
                "username": handle,
                "platform": row.get("platform") or "Instagram",
            }
    for post in posts:
        if brand_credits(post):
            grouped[account_key(post)].append(post)
    return [{**row, **_summarize(grouped[key], brands)} for key, row in accounts.items()]


def global_summary(posts: list[dict]) -> dict:
    """Collapse collaborations once for each media ID and once per media/brand."""
    matched = [p for p in posts if brand_credits(p)]
    brands = list(dict.fromkeys(m["brand_name"] for p in matched for m in brand_credits(p)))
    return _summarize(matched, brands)
