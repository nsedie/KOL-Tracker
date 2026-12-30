"""Local observation storage, frozen classification rules and independent report snapshots."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import hashlib
import json
import re

from brand_rules import GroupMatcher, active_context, active_profile
from reporting import account_key, facebook_cache_post, post_id, read_account_cache, resolve_observations


LIVE = "Live scan"
OFFLINE = "Saved posts · coverage unverified"


def rule_version(config: dict) -> str:
    """A short content fingerprint for the inputs to classification."""
    settings = {key: config[key] for key in ("brand_groups", "excluded_keywords", "two_wheeler_only")}
    if active_context(config):
        settings["context"] = active_context(config)
    data = json.dumps(settings, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:10]


class Rules:
    """One revision for a full scan, including every resumed batch."""

    def __init__(self, config: dict):
        self.version = rule_version(config)
        self.profile = active_profile(config)["name"] if "profiles" in config else ""
        self.groups = deepcopy(config["brand_groups"])
        self.exclusions = tuple(config["excluded_keywords"])
        self.vehicle_filter = config["two_wheeler_only"]
        self.matcher = GroupMatcher(self.groups, self.exclusions, self.vehicle_filter, active_context(config))
        self.names = list(self.matcher.names)

    def classify(self, record: dict) -> dict | None:
        decision = self.matcher.match(record)
        hits = decision["brand_matches"]
        if decision["car_only"] or decision["off_context"] or decision["excluded_terms"] or not hits:
            return None
        # Keep per-brand review notes off a rival's detail row on the same post.
        local = {flag for hit in hits for flag in hit.get("review_flags", [])}
        flags = [flag for flag in decision["review_flags"] if flag not in local]
        # Legacy fields are always parent names. Only brand_matches contains child terms.
        return {
            **record,
            "brand_matches": hits,
            "all_matched_keywords": [hit["brand_name"] for hit in hits],
            "review_flags": list(dict.fromkeys([*record.get("review_flags", []), *flags])),
        }


def input_rows(audit: list[dict]) -> list[dict]:
    """Keep every input and credit each handle once per platform."""
    rows = []
    seen = set()
    for original in audit:
        row = dict(original, platform=original.get("platform") or "Instagram")
        name = row.get("username")
        if name:
            name = account_key(name)
            row["username"] = name
            row["account_label"] = (row.get("account_label") or (row.get("source") or {}).get("Publication")
                                    or row.get("input") or name)
            key = account_key(row)
            if key in seen:
                row.update(status="SKIPPED - Duplicate account", duplicate=True, posts_scanned=0,
                           unique_matched_posts=0, matches=0,
                           error="Already included under the first row for this account.")
            seen.add(key)
        rows.append(row)
    return rows


def observed_post(item: dict, post: dict, followers) -> dict:
    """Attach the scanned account, independently of ownership on collaborative media."""
    return {
        **post, "platform": item.get("platform") or "Instagram",
        "username": item["username"], "account_url": item.get("url"),
        "input": item.get("input"), "source": item.get("source", {}),
        "account_label": item["account_label"], "followers": followers,
        "original_row": item["original_row"],
    }


def prepare_batch(item, scanned, previous, rules, cache_dir):
    """Run outside Tk. A resumed account replaces its previous, deduplicated batch."""
    records = [observed_post(item, p, scanned.get("followers")) for p in scanned.get("posts", [])]
    # Prefer freshly returned observations on resume. Retain items seen on earlier pages.
    handle = account_key(item)
    records.extend(r for r in previous if account_key(r) == handle)
    records = resolve_observations(records, cache_dir)
    hits = [hit for post in records if (hit := rules.classify(post)) is not None]
    audit = dict(item)
    status = scanned.get("status", "FAILED - Scan Error")
    if status == "PAUSED":
        status = "PENDING - Paused"
    audit.update(
        status=status, error=scanned.get("error", ""), posts_scanned=len(records),
        seen_shortcodes=scanned.get("seen_shortcodes", item.get("seen_shortcodes", [])),
        old_nonpinned_count=scanned.get("old_nonpinned_count", item.get("old_nonpinned_count", 0)),
    )
    _update_counts(audit, len(hits), sum(len(hit["brand_matches"]) for hit in hits))
    return audit, records, hits


def _update_counts(row, posts: int, mentions: int):
    row.update(unique_matched_posts=posts, matches=mentions)
    if re.fullmatch(r"SUCCESS(?: - \d+ matches)?", row.get("status", "")):
        row["status"] = f"SUCCESS - {mentions} matches"


@dataclass
class Report:
    audit: list[dict]
    mode: str = LIVE
    rules: Rules | None = None
    start: str = ""
    end: str = ""
    observations: dict[tuple[str, str], dict] = field(default_factory=dict)
    results: list[dict] = field(default_factory=list)

    def bind(self, rules: Rules, start: str, end: str) -> None:
        self.rules, self.start, self.end = rules, start, end
        for row in self.audit:
            row.update(report_mode=self.mode, rule_version=rules.version, rule_profile=rules.profile,
                       date_range=f"{start} to {end}")

    def accept(self, batch) -> None:
        """Commit a whole account to the visible snapshot on the UI thread."""
        audit, records, matches = batch
        handle = account_key(audit)
        row = next(r for r in self.audit if r["original_row"] == audit["original_row"] and account_key(r) == handle)
        if row.get("posts_scanned"):
            self.results = [r for r in self.results if account_key(r) != handle]
            self.observations = {k: r for k, r in self.observations.items() if k[0] != handle}
        row.update(audit)
        self.observations.update({(handle, r["post_id"]): r for r in records})
        self.results.extend(matches)

    def reconcile(self) -> None:
        """Resolve cross-creator metric discrepancies once at a live snapshot boundary."""
        if not self.observations:
            return
        records = resolve_observations(self.observations.values())
        # Identity resolution can discover that separate partial records share a media ID.
        observations = {(account_key(r), r["post_id"]): r for r in records}
        if observations.keys() != self.observations.keys():
            self.observations = observations
            refreshed = self.reclassified(self.rules)
            self.audit, self.results = refreshed.audit, refreshed.results
            return
        self.observations = observations
        for hit in self.results:
            record = self.observations[account_key(hit), hit["post_id"]]
            flags = list(dict.fromkeys([*record.get("review_flags", []), *hit["review_flags"]]))
            hit.update(record)
            hit["review_flags"] = flags

    def reclassified(self, rules: Rules) -> Report:
        """Build a new consistent projection without modifying the source report."""
        out = Report([dict(row) for row in self.audit], self.mode, observations=self.observations.copy())
        out.bind(rules, self.start, self.end)
        scanned, matched, credits = Counter(), Counter(), Counter()
        for record in out.observations.values():
            index = record["original_row"], account_key(record)
            scanned[index] += 1
            hit = rules.classify(record)
            if hit is not None:
                out.results.append(hit)
                matched[index] += 1
                credits[index] += len(hit["brand_matches"])
        for row in out.audit:
            if row.get("duplicate"):
                continue
            index = row["original_row"], account_key(row)
            row["posts_scanned"] = scanned[index]
            _update_counts(row, matched[index], credits[index])
        return out

    def totals(self) -> tuple[int, int]:
        posts, credits = set(), set()
        for hit in self.results:
            posts.add(hit["post_id"])
            credits.update((hit["post_id"], m["brand_id"]) for m in hit["brand_matches"])
        return len(posts), len(credits)


def _saved_posts(data, username, start, end, platform="Instagram"):
    """Validate individual collector records without trusting coverage bounds."""
    profile = data.get("profile", {})
    if not isinstance(profile, dict) or not isinstance(profile.get("username", ""), str):
        raise ValueError("Malformed profile")
    if account_key(profile.get("username") or username) != username:
        raise ValueError("Profile does not belong to the selected account")

    def valid_handle(value):
        return isinstance(value, str) and re.fullmatch(r"@?[A-Za-z0-9_.]{1,30}", value)

    def valid_fields(post):
        # InstagramMedia.to_dict() uses string lists. Reject nested objects
        # before deduplication, which combines handles across overlapping pages.
        for key in ("tagged_usernames", "coauthors"):
            values = post.get(key, [])
            if key == "tagged_usernames" and isinstance(values, str):
                values = [values]
            if not isinstance(values, list) or not all(valid_handle(v) for v in values):
                return False
        for key in ("username", "owner_username"):
            if post.get(key) not in (None, "") and not valid_handle(post[key]):
                return False
        for key in ("likes", "comments", "views", "reposts", "shares", "publish_timestamp"):
            if post.get(key) is not None and (type(post[key]) is not int or post[key] < 0):
                return False
        if any(key in post and type(post[key]) is not bool for key in ("likes_hidden", "pinned")):
            return False
        if not isinstance(post.get("caption"), (str, type(None))):
            return False
        if post.get("post_type") not in (None, "Post", "Carousel", "Video", "Reel"):
            return False
        pk, code, url = post.get("pk"), post.get("shortcode"), post.get("post_url")
        if pk not in (None, "") and (type(pk) not in (str, int) or not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", str(pk))):
            return False
        if code not in (None, "") and (not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", code)):
            return False
        if url not in (None, ""):
            if not isinstance(url, str):
                return False
            identity = post_id({"post_url": url})
            if not identity.startswith("sc:") or (code and identity != "sc:" + code):
                return False
        # Without a stable ID, retain each genuine observation separately.
        return any((pk, code, url, "caption" in post, post.get("tagged_usernames"), post.get("coauthors")))

    posts, rejected = [], Counter()
    for post in data["posts"]:
        if not isinstance(post, dict):
            rejected["malformed"] += 1
            continue
        day = post.get("publish_date")
        if day in (None, ""):
            rejected["undated"] += 1
            continue
        try:
            if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
                raise ValueError()
        except ValueError:
            rejected["invalid date"] += 1
            continue
        if day < start or day > end:
            rejected["outside range"] += 1
            continue
        if platform == "Facebook":
            try:
                posts.append(facebook_cache_post(post, username))
            except ValueError as exc:
                rejected[str(exc)] += 1
            continue
        if post.get("platform", "Instagram") != "Instagram" or not valid_fields(post):
            rejected["malformed"] += 1
            continue
        if post.get("publish_timestamp"):
            try:
                utc_day = datetime.fromtimestamp(post["publish_timestamp"], timezone.utc).date().isoformat()
            except (OSError, ValueError, OverflowError):
                utc_day = None
            if utc_day != day:
                rejected["inconsistent timestamp"] += 1
                continue
        owner = account_key(post.get("owner_username"))
        if account_key(post.get("username") or username) != username or (
            owner and owner != username and username not in map(account_key, post.get("coauthors", []))
        ):
            rejected["different account"] += 1
            continue
        # Keep only normalized media fields. Never accept cached classifications.
        allowed = ("shortcode", "pk", "post_url", "post_type", "publish_timestamp", "publish_date",
                   "caption", "tagged_usernames", "likes", "comments", "views", "reposts",
                   "shares", "likes_hidden", "owner_username", "coauthors", "pinned")
        posts.append({k: post[k] for k in allowed if k in post})
    return posts, rejected


def saved_report(cache_dir, audit: list[dict], start: str, end: str, rules: Rules) -> Report:
    """Read only selected v2 account files. No browser, API, coverage inference or writes."""
    if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end or start > end:
        raise ValueError("Select a valid date range before reading saved posts.")
    report = Report(input_rows(audit), OFFLINE)
    records = []
    for row in report.audit:
        handle = row.get("username")
        if not handle or row.get("duplicate"):
            continue
        try:
            data = read_account_cache(cache_dir, handle, row["platform"])
            posts, rejected = _saved_posts(data, handle, start, end, row["platform"])
            followers = (data.get("profile") or {}).get("followers")
            if type(followers) is not int or followers < 0:
                followers = None
            records.extend(observed_post(row, post, followers) for post in posts)
            details = ", ".join(f"{n} {reason}" for reason, n in rejected.items())
            status = "Stored posts" if posts else "No usable posts in range"
            if not data["posts"]:
                status = "No saved posts"
            row.update(status="OFFLINE - " + status, error=details)
        except FileNotFoundError:
            row.update(status="OFFLINE - Missing cache", error="No saved file for this account.")
        except (OSError, ValueError, RecursionError) as exc:
            row.update(status="OFFLINE - Unusable cache", error=str(exc))
    report.bind(rules, start, end)
    report.observations = {(account_key(p), p["post_id"]): p for p in resolve_observations(records)}
    return report.reclassified(rules)
