"""Read visible Facebook Page/profile feed cards in a dedicated Chrome profile.

No session export, private web API, HTML state extraction or cache I/O. The app
owns the saved-post cache. A feed can be ranked, incomplete or localized.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import random
import re
import time
from urllib.parse import parse_qs, urlsplit

from patchright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright

from social_urls import (
    canonical_facebook_post_url, facebook_post_id, facebook_profile_url, normalize_facebook_account,
)


_HOME = "https://www.facebook.com/"
_UTC = timezone.utc


@dataclass(frozen=True)
class _Stamp:
    day: date
    timestamp: int | None = None
    approximate: bool = False


def _parse_date(value, now: datetime) -> _Stamp | None:
    """Facebook is displayed in UTC. Never invent midnight for a date-only label."""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", str(value or ""))
    text = " ".join(text.split()).strip(" ·•").casefold()
    text = re.sub(r"\s*[·•]\s*(?:shared with:?\s*)?public$", "", text)
    if not text or len(text) > 100:
        return None
    if re.fullmatch(r"\d{10}|\d{13}", text):
        seconds = int(text[:10])
        return _Stamp(datetime.fromtimestamp(seconds, _UTC).date(), seconds)
    if re.match(r"^\d{4}-\d\d-\d\d", text):
        try:
            instant = datetime.fromisoformat(text.upper())
        except ValueError:
            return None
        instant = instant.astimezone(_UTC) if instant.tzinfo else instant.replace(tzinfo=_UTC)
        return _Stamp(instant.date(), int(instant.timestamp()) if len(text) > 10 else None)
    if text in ("just now", "now", "a moment ago", "a few seconds ago"):
        return _Stamp(now.date(), approximate=True)
    age = re.fullmatch(r"(\d{1,4})\s*(s(?:ec(?:ond)?s?)?|m(?:in(?:ute)?s?)?|h(?:rs?|ours?)?|d(?:ays?)?|w(?:ks?|eeks?)?)(?: ago)?", text)
    if age:
        seconds = int(age[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[age[2][0]]
        return _Stamp((now - timedelta(seconds=seconds)).date(), approximate=True)

    # Visible tooltips include the weekday, year and time. Timeline labels can
    # omit the year, in which case the latest past occurrence is only an estimate.
    text = re.sub(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?(?:,\s*|\s+)", "", text)
    text = re.sub(r"\s+(?:utc|gmt)$", "", text)
    text = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", text)
    clock = re.search(r"(?: at |,? )(\d{1,2}):(\d{2})\s*(am|pm)?$", text)
    if clock:
        hour, minute, ampm = int(clock[1]), int(clock[2]), clock[3]
        if minute > 59 or hour > 23 or (ampm and not 1 <= hour <= 12):
            return None
        if ampm:
            hour = hour % 12 + 12 * (ampm == "pm")
        text = text[:clock.start()]
    inferred = False
    if text in ("today", "yesterday"):
        day = now.date() - timedelta(days=int(text == "yesterday"))
    else:
        text = text.replace(",", "").replace("sept ", "sep ")
        if not re.fullmatch(r"(?:\d{1,2} [a-z]{3,9}|[a-z]{3,9} \d{1,2})(?: \d{4})?", text):
            return None
        inferred = not re.search(r" \d{4}$", text)
        for fmt in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
            try:
                day = datetime.strptime(f"{text} {now.year}" if inferred else text, fmt).date()
                if inferred and day > now.date():
                    day = day.replace(year=now.year - 1)
                break
            except ValueError:
                continue
        else:
            return None
    if not clock or inferred:
        return _Stamp(day, approximate=inferred)
    instant = datetime(day.year, day.month, day.day, hour, minute, tzinfo=_UTC)
    return _Stamp(day, int(instant.timestamp()))


def _best_date(values, now):
    stamps = [stamp for value in values if (stamp := _parse_date(value, now))]
    return min(stamps, key=lambda s: (s.approximate, s.timestamp is None), default=None)


_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[kmb])?"
_LABELS = {
    "likes": r"(?:all reactions|reactions?|people reacted|likes)",
    "comments": r"comments?",
    "shares": r"shares?",
    "views": r"(?:video )?(?:views?|plays?)",
    "followers": r"followers?",
}


def _count_reading(labels, metric):
    """Return the number and any abbreviated label, preferring a full count."""
    kind = _LABELS[metric]
    pattern = rf"\b({_NUMBER})\s+{kind}\b|\b{kind}\s*[:·]?\s*({_NUMBER})\b"
    approximate = None
    for label in labels:
        text = " ".join(label.casefold().split())
        hit = re.search(pattern, text)
        if not hit:
            continue
        raw = hit[1] or hit[2]
        if len(raw) > 22:
            continue
        digits = raw.replace(" ", "").replace(",", "")
        factor = {"k": 1000, "m": 1_000_000, "b": 1_000_000_000}.get(digits[-1])
        if factor:
            approximate = round(float(digits[:-1]) * factor), raw.upper()
        elif digits.isdigit():
            return int(digits), ""
    return approximate


def _count(labels, metric):
    """Extract a labelled total only. An absent counter is unknown, never zero."""
    reading = _count_reading(labels, metric)
    return reading[0] if reading else None


# A profile's Reels grid displays the play count beside a play icon, often
# with no "views" text at all. Keep the badge and its own link together.
_REEL_TILES = r"""() => {
    const main = document.querySelector('[role="main"],main') || document;
    const rows = [];
    for (const a of main.querySelectorAll('a[href*="/reel/"],a[href*="/reels/"],a[href*="/videos/"]')) {
        if (!a.getClientRects().length || a.closest('[hidden],[aria-hidden="true"],[role="article"],article')
            || getComputedStyle(a).visibility === "hidden") continue;
        const labels = [];
        const elements = [a, ...a.querySelectorAll('[aria-label],[title]')];
        for (const el of elements) {
            if (!el.getClientRects().length || el.closest('[aria-hidden="true"],[hidden]')) continue;
            for (const key of ['aria-label','title']) {
                const label = el.getAttribute(key);
                if (label && label.length <= 120 && /\b(views?|plays?)\b/i.test(label)) labels.push(label);
            }
        }
        const text = a.innerText.trim();
        if (text.length <= 80 && /\b(views?|plays?)\b/i.test(text)) labels.push(text);
        const icon = a.querySelector('svg, i[role="img"], img[alt*="view" i], img[alt*="play" i]');
        const other = elements.some(el => /like|reaction|share|comment|follower/i.test(
            (el.getAttribute('aria-label')||'')+' '+(el.getAttribute('title')||'')));
        const badge = icon && !other && text.length < 25 ? text : '';
        rows.push({href:a.getAttribute('href'),labels,badge});
    }
    return rows;
}"""


def _reel_count(tile):
    """Prefer explicitly labelled, full counts to rounded thumbnail badges."""
    labels = list(tile.get("labels", []))
    badge = " ".join(tile.get("badge", "").casefold().split())
    if re.fullmatch(_NUMBER, badge):
        labels.insert(0, badge + " views")
    return _count_reading(labels, "views")


def _record_views(post, reading):
    post["views"] = reading[0] if reading else None
    if reading and reading[1] and post["post_type"] == "Reel":
        note = f"Facebook displays rounded Reel views ({reading[1]})."
        post["review_flags"] = list(dict.fromkeys([*post.get("review_flags", []), note]))


def _reels_tab(name):
    profile = facebook_profile_url(name)
    if not profile:
        return ""
    return profile + ("&sk=reels" if "?" in profile else "reels/")


def _apply_reel_tiles(tiles, wanted):
    """Join on the canonical, case-sensitive Facebook ID, never by grid order."""
    visited = set()
    for tile in tiles:
        key = facebook_post_id(tile["href"])
        if not key:
            continue
        visited.add(key)
        if key not in wanted:
            continue
        reading = _reel_count(tile)
        if reading is None:
            continue
        for post in wanted.pop(key):
            _record_views(post, reading)
    return visited


# Scope every lookup to one rendered feed item. Never use the whole article
# text as a caption, since that would attribute comments and controls to authors.
_CARD = (
    'article, [role="article"], [data-pagelet^="FeedUnit_"], '
    '[data-testid="fbfeed_story"], [role="feed"] > div, '
    '[role="main"] div[aria-posinset], main div[aria-posinset]'
)
_MESSAGE = (
    '[data-ad-rendering-role="story_message"], '
    '[data-ad-preview="message"], [data-ad-comet-preview="message"], '
    '[data-testid="post_message"], [data-testid="post-message"], .userContent'
)
_READ_CARD = r"""(card, index) => {
    const visible = el => el.getClientRects().length && !el.closest('[hidden], [aria-hidden="true"]')
        && getComputedStyle(el).visibility !== 'hidden';
    const article = 'article,[role="article"]';
    const comment = el => /^(comment|reply) by /i.test(el.getAttribute('aria-label') || '');
    if (!visible(card) || card.parentElement.closest(article) || comment(card)) return null;
    if (!card.matches(article) && !card.hasAttribute('aria-posinset')
        && card.querySelector('div[aria-posinset]')) return null;
    const inside = el => {
        const parent = el.closest(article);
        return (!parent || parent === card) && visible(el);
    };
    const all = selector => [...card.querySelectorAll(selector)].filter(inside);
    const message = all('MESSAGE_SELECTOR')[0];
    if (!message && !card.matches(article) &&
        [...card.querySelectorAll(article)].some(el => !comment(el))) return null;
    const before = el => !message || (!message.contains(el) &&
        Boolean(el.compareDocumentPosition(message) & Node.DOCUMENT_POSITION_FOLLOWING));
    const labels = el => [el.getAttribute('datetime'), el.getAttribute('data-utime'),
        el.getAttribute('title'), el.getAttribute('aria-label'), el.innerText]
        .filter(s => s && s.length <= 120);
    const anchors = [...card.querySelectorAll("a[href]")];
    const links = [], authors = [], tags = [];
    for (const [i, el] of anchors.entries()) {
        if (!inside(el)) continue;
        const href = el.getAttribute("href");
        if (message && message.contains(el)) { tags.push(href); continue; }
        const author = !!el.closest('strong,h2,h3,h4,h5,[role="heading"]');
        if (before(el) && author) authors.push(href);
        if (/[?&](?:comment_id|reply_comment_id)=/.test(href)) continue;
        const dates = labels(el).concat([...el.querySelectorAll('time,abbr,[aria-label],[title]')]
            .filter(inside).flatMap(labels));
        // On Page timelines the date anchor initially points to the profile.
        // Its public permalink and full time appear when the user hovers.
        const timeLink = before(el) && !author &&
            (authors.length > 0 || (!el.querySelector('img,svg') && !!(el.innerText.trim() || dates.length)));
        links.push({href, i, dates, header: before(el), timeLink});
    }
    const times = all('time, abbr[data-utime], abbr[title]').filter(before).flatMap(labels);
    const header = all('span, a, [aria-label], [title]').filter(before).flatMap(labels).map(s => s.trim());
    const restricted = /^(?:shared with:?\s*)?(?:friends(?: except.*| of friends)?|specific friends|only me|custom|private)$/i;
    if (header.some(s => restricted.test(s) || /^(sponsored|suggested for you)$/i.test(s)))
        return null;
    const metrics = new Set();
    for (const el of all('span,a,button,[role="button"],[aria-label]')) {
        if (message && (message.contains(el) || el.contains(message))) continue;
        if (el.querySelector(article)) continue;
        for (const label of labels(el)) {
            if (/\d/.test(label) && /reaction|reacted|comments?|shares?|views?|plays?|likes\b/i.test(label))
                metrics.add(label);
        }
    }
    // Some Page layouts put the reaction count in its own unlabelled button
    // beside the reaction icons. Never infer a count from an arbitrary number.
    for (const label of all('[aria-label*="who reacted" i]')) {
        let group = label;
        for (let i = 0; group && group !== card && i < 4; i++, group = group.parentElement) {
            const totals = [...group.querySelectorAll('[role="button"],button')].filter(el =>
                inside(el) && !/comment|share|view|play/i.test(el.getAttribute('aria-label') || '') &&
                /^[\d.,]+\s*[kmb]?$/i.test(el.innerText.trim()));
            if (totals.length === 1) metrics.add('All reactions: ' + totals[0].innerText.trim());
            if (totals.length) break;
        }
    }
    const expand = message && [...message.querySelectorAll('[role="button"], button')].some(el =>
        inside(el) && el.innerText.trim().toLowerCase() === "see more" && !el.closest('a,form'));
    const caption = message ? message.innerText : "";
    const less = message && [...message.querySelectorAll('[role="button"], button')].some(el =>
        inside(el) && el.innerText.trim().toLowerCase() === "see less");
    return {index, position: card.getAttribute("aria-posinset"),
        caption: expand ? caption.replace(/\s*See more\s*$/i, "")
            : less ? caption.replace(/\s*See less\s*$/i, "") : caption,
        tags, authors, times, links, expand: Boolean(expand), metrics: [...metrics],
        pinned: header.some(s => /^pinned(?: post)?$/i.test(s)),
        video: all('video').length > 0};
}""".replace("MESSAGE_SELECTOR", _MESSAGE)
_READ_FEED = "cards => cards.map(" + _READ_CARD + ").filter(Boolean)"


def _owner(link):
    parts = urlsplit(link)
    path = parts.path.strip("/").lower().split("/")
    if len(path) >= 3 and path[1] in ("posts", "photos", "videos", "reel", "reels"):
        return path[0]
    return parse_qs(parts.query).get("id", [""])[0].lower()


def _permalink(card, aliases, now):
    """Favor the timestamp permalink over attached media or shared links."""
    authors = [name for href in card["authors"] if (name := normalize_facebook_account(href)[0])]
    numeric_author = authors and authors[0] not in aliases and authors[0].isdigit()
    if authors and authors[0] not in aliases and not numeric_author:
        return None
    if not authors:
        authors = [name for link in card["links"] if link["header"]
                   and (name := normalize_facebook_account(link["href"])[0]) in aliases]
    candidates = []
    for link in card["links"]:
        url = canonical_facebook_post_url(link["href"])
        if not url:
            continue
        stamp = _best_date(link["dates"], now)
        owner = _owner(url)
        if numeric_author and owner not in aliases:
            continue
        if owner and owner not in aliases and not (owner.isdigit() and authors):
            continue
        if not (authors or owner in aliases):
            continue  # Do not credit an unowned, possibly suggested post.
        rank = (link["header"], bool(stamp), "/posts/" in url or "story_fbid=" in url)
        candidates.append((rank, url, link, stamp))
    if not candidates:
        return None
    _, url, link, stamp = max(candidates, key=lambda item: item[0])
    fallback = _best_date(card["times"], now)
    if not stamp or (stamp.approximate and fallback):
        stamp = fallback
    return url, link["i"], stamp


def _post(card, url, stamp, name):
    paths = [urlsplit(link["href"]).path.lower() for link in card["links"]
             if canonical_facebook_post_url(link["href"])]
    if any(re.search(r"/reels?/", path) for path in paths):
        kind = "Reel"
    elif card["video"] or any(re.search(r"/(?:videos/|watch/?$|video\.php)", path) for path in paths):
        kind = "Video"
    elif len({facebook_post_id(link["href"]) for link in card["links"] if "/photo" in link["href"]}) > 1:
        kind = "Carousel"
    else:
        kind = "Post"
    tags = [tag for href in card["tags"] if (tag := normalize_facebook_account(href)[0]) and tag != name]
    flags = []
    if stamp.approximate:
        flags.append("Facebook date estimated from the displayed label.")
    if card["expand"]:
        flags.append("Facebook caption may be truncated.")
    if not card["caption"].strip():
        flags.append("No readable Facebook caption.")
    post = {
        "platform": "Facebook", "username": name, "post_id": facebook_post_id(url), "post_url": url,
        "publish_date": stamp.day.isoformat(), "publish_timestamp": stamp.timestamp,
        "post_type": kind, "caption": card["caption"].strip(), "tagged_usernames": list(dict.fromkeys(tags)),
        "pinned": card["pinned"], "review_flags": flags, "reposts": None,
        **{key: _count(card["metrics"], key) for key in ("likes", "comments", "shares")},
    }
    _record_views(post, _count_reading(card["metrics"], "views"))
    return post


def _login_state(page):
    """Use only navigation and visible page controls, never credentials or cookies."""
    parts = urlsplit(page.url)
    if parts.hostname not in {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"}:
        return "unknown"
    if re.match(r"^/(?:login|checkpoint|recover|two_step_verification|auth_platform)(?:[/.]|$)", parts.path):
        return "expired"
    return page.evaluate("""() => {
        const visible = selector => [...document.querySelectorAll(selector)].some(el =>
            el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
        if (visible('input[type="password"],form[action*="/login"],[role="dialog"] a[href*="/login"]'))
            return "expired";
        if (visible('[role="banner"] [aria-label="Account"], [aria-label="Your profile"],'
            + '[role="banner"] [aria-label^="Notifications"], a[href="/me/"], a[href*="/logout.php"]'))
            return "active";
        return "unknown";
    }""")


def _failure(page):
    if _login_state(page) == "expired":
        return "FAILED - Login Expired", "Log in to Facebook again."
    # Restrict status checks to page-level notices, not words in a post.
    notice = page.evaluate("""() => [...document.querySelectorAll('h1,h2,[role="alert"],[role="dialog"]')]
        .filter(el => el.getClientRects().length && !el.closest('article,[role="article"]'))
        .map(el => el.innerText.substring(0, 240)).join(' ')""").casefold().replace("’", "'")
    if any(s in notice for s in ("log in to facebook", "log into facebook")):
        return "FAILED - Login Expired", "Log in to Facebook again."
    if any(s in notice for s in ("temporarily blocked", "we limit how often", "try again later")):
        return "FAILED - Rate Limited", "Facebook limited access. Stop and try later."
    if any(s in notice for s in ("content isn't available", "page isn't available", "page not found")):
        return "FAILED - Account Not Found", "Facebook Page or profile is unavailable."
    if any(s in notice for s in ("profile is locked", "locked their profile", "private profile")):
        return "FAILED - Private Account", "Facebook profile is restricted."
    return None


def _resolve_card(page, locator, card, aliases, now, seen):
    """Read the timestamp link after hover, before falling back to an attachment.

    Keep the link, caption and timestamp on the same post even when the feed
    replaces elements during a scroll. Never click a post to resolve its URL.
    """
    identity = _permalink(card, aliases, now)
    if identity:
        url, idx, stamp = identity
        header = any(link["i"] == idx and link["header"] for link in card["links"])
        if header and (facebook_post_id(url) in seen or (stamp and not stamp.approximate)):
            return card, identity
    candidates = []
    for link in card["links"]:
        href = link["href"]
        if link["timeLink"] and (canonical_facebook_post_url(href)
                                 or normalize_facebook_account(href)[0] in aliases
                                 or not href or href.startswith(("?", "#"))):
            candidates.append(link)
    tips = page.locator('[role="tooltip"]:visible')
    for link in candidates[:2]:
        try:
            anchor = locator.locator("a[href]").nth(link["i"])
            previous = set(tips.all_inner_texts())
            anchor.hover(timeout=1300)
            url, stamp = "", None
            for _ in range(7):
                page.wait_for_timeout(140)
                href, title, label = anchor.evaluate(
                    "a => [a.getAttribute('href'), a.title, a.getAttribute('aria-label')]", timeout=500)
                url = canonical_facebook_post_url(href)
                if not url:
                    continue
                stamp = _best_date([title, label, *set(tips.all_inner_texts()).difference(previous)], now)
                if (stamp and not stamp.approximate) or facebook_post_id(url) in seen:
                    break
            if not url:
                continue
            fresh = locator.evaluate(_READ_CARD, card["index"], timeout=650)
            if not fresh or fresh["caption"] != card["caption"]:
                continue
            updated = _permalink(fresh, aliases, now)
            if updated and updated[0] == url and updated[1] == link["i"]:
                return fresh, (url, link["i"], stamp or updated[2])
        except BrowserError:
            continue  # The feed may have recycled the card while hovering.
    return card, identity


def _expanded(card, locator, url, aliases, now):
    """Only expand a caption's own unlinked See more button, never shared links."""
    if not card["expand"]:
        return card
    try:
        message = locator.locator(_MESSAGE).first
        button = message.locator('[role="button"],button').filter(has_text=re.compile(r"^\s*See more\s*$", re.I)).first
        if not button.evaluate("el => !el.closest('a, form')", timeout=600):
            return card
        button.click(timeout=1800)
        for _ in range(6):
            locator.page.wait_for_timeout(180)
            fresh = locator.evaluate(_READ_CARD, card["index"], timeout=600)
            if not fresh or fresh["expand"]:
                continue
            identity = _permalink(fresh, aliases, now)
            # The pointer left the date link, so a dynamic placeholder may
            # already be back. Re-resolve before trusting the expanded caption.
            if not identity or identity[0] != url:
                fresh, identity = _resolve_card(locator.page, locator, fresh, aliases, now, set())
            if identity and identity[0] == url and len(fresh["caption"]) >= len(card["caption"].rstrip("… ")):
                return fresh
            break
    except BrowserError:
        pass
    return card


class FacebookScraper:
    """Synchronous, single-worker collector using only the caller's Facebook profile."""

    def __init__(self, session_dir, config, headless=True, on_log=None):
        self.session_dir = session_dir
        self.config = config
        self.headless = headless
        self.on_log = on_log or (lambda _: None)
        self._playwright = None
        self._context = None

    def launch(self):
        self._playwright = sync_playwright().start()
        try:
            self._context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=self.session_dir, channel=self.config.get("browser", {}).get("channel", "chrome"),
                headless=self.headless, locale="en-US", timezone_id="UTC",
                viewport={"width": 1280, "height": 900},
            )
            self._context.set_default_timeout(4000)
        except Exception:
            self.close()
            raise

    def close(self):
        try:
            if self._context:
                self._context.close()
        finally:
            self._context = None
            if self._playwright:
                self._playwright.stop()
                self._playwright = None

    def open_login_page(self):
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(_HOME, wait_until="domcontentloaded", timeout=30000)
        return page

    def wait_for_login(self, page, check_interval=2.0):
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if page.is_closed():
                raise RuntimeError("Facebook sign-in window closed. Please try again.")
            try:
                if _login_state(page) == "active":
                    return "Facebook"
            except BrowserError:
                if page.is_closed():
                    raise RuntimeError("Facebook sign-in window closed.") from None
            page.wait_for_timeout(int(check_interval * 1000))
        raise RuntimeError("Facebook sign-in timed out. Please try again.")

    def check_login(self):
        page = self.open_login_page()
        for _ in range(20):
            state = _login_state(page)
            if state != "unknown":
                return (True, "Facebook") if state == "active" else (False, "")
            page.wait_for_timeout(400)
        return False, ""

    def enrich_reel_views(self, username, posts, *, should_stop=None, max_posts=500):
        """Fill unknown view counts from the visible Reels grid, without opening individual videos."""
        name = username.strip().lstrip("@").lower()
        target = _reels_tab(name)
        stop = should_stop or (lambda: False)
        wanted = {}
        for post in posts:
            if (post.get("post_type") != "Reel" or post.get("views") is not None
                    or post.get("platform", "Facebook") != "Facebook"
                    or post.get("username", name).casefold() != name):
                continue
            key = facebook_post_id(post.get("post_url"))
            if key and post.get("post_id", key) == key:
                wanted.setdefault(key, []).append(post)
        if not wanted or not target or stop():
            return ""
        total = len(wanted)
        self.on_log(f"{name} · Looking up views for {total} Facebook Reels.")
        page = None
        reason = ""
        visited = set()
        try:
            page = self._context.new_page()
            response = page.goto(target, wait_until="domcontentloaded", timeout=30000)
            if response and response.status >= 400:
                return f"Facebook Reels tab unavailable (HTTP {response.status})."
            stale = 0
            # Facebook loads another group of thumbnails near the bottom. Stop
            # on exhaustion even when a previously visible Reel is now missing.
            for _ in range(max_posts + 6):
                if stop():
                    break
                failure = _failure(page)
                if failure:
                    reason = failure[1]
                    break
                landed = normalize_facebook_account(page.url)[0]
                if not landed or (landed != name and name.isdigit() == landed.isdigit()):
                    reason = "The Reels tab redirected away from the selected profile."
                    break
                before = len(visited), len(wanted)
                visited.update(_apply_reel_tiles(page.evaluate(_REEL_TILES), wanted))
                if not wanted or len(visited) >= max_posts:
                    break
                stale = stale + 1 if (len(visited), len(wanted)) == before else 0
                if stale >= 5:
                    break
                page.evaluate("window.scrollBy(0, Math.max(500, window.innerHeight * 0.9))")
                for _ in range(5):
                    if stop():
                        break
                    page.wait_for_timeout(220)
        except BrowserError:
            reason = "The Facebook Reels tab did not finish loading."
        finally:
            if page:
                try:
                    page.close()
                except BrowserError:
                    pass
            self.on_log(f"{name} · Found views for {total - len(wanted)} of {total} requested Reels.")
        if wanted and not stop():
            return f"Views unavailable for {len(wanted)} of {total} requested Reels. {reason}".strip()
        return ""

    def scan_profile(self, username, start_date, end_date, min_delay=1.8, max_delay=3.5,
                     should_stop=None, already_seen=None, old_nonpinned_start=0, max_posts=500,
                     previous_posts=()):
        """Collect the feed, then fill missing Reel views from the profile's Reels tab."""
        result = self._scan_feed(username, start_date, end_date, min_delay, max_delay,
                                 should_stop, already_seen, old_nonpinned_start, max_posts)
        if result["status"] not in ("SUCCESS", "PARTIAL"):
            return result
        posts = result["posts"]
        current = {p["post_id"] for p in posts}
        # A pause can occur after the feed pass but before all tiles are read.
        # Keep the UI's previous snapshot immutable while finishing those Reels.
        for post in previous_posts:
            if (post.get("platform") == "Facebook" and post.get("username") == result["username"]
                    and post.get("post_type") == "Reel" and post.get("views") is None
                    and post.get("post_id") not in current
                    and start_date <= post.get("publish_date", "") <= end_date):
                posts.append(dict(post))
        warning = self.enrich_reel_views(username, posts, should_stop=should_stop, max_posts=max_posts)
        result["posts_scanned"] = len(posts)
        if should_stop and should_stop():
            result["status"] = "PAUSED"
        elif warning:
            result["error"] = f"{result['error']} {warning}".strip()
            result["status"] = "PARTIAL"
        return result

    def _scan_feed(self, username, start_date, end_date, min_delay, max_delay,
                   should_stop, already_seen, old_nonpinned_start, max_posts):
        """Collect rendered, dated posts only. Resume replays the feed to known IDs."""
        name = username.strip().lstrip("@").lower()
        target = facebook_profile_url(name)
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        stop = should_stop or (lambda: False)
        seen = set(already_seen or ())
        old = old_nonpinned_start
        posts = []
        warnings = []
        undated = set()
        result = {"platform": "Facebook", "username": name, "followers": None, "posts": posts,
                  "cache_hit": False, "coverage_verified": False}

        def finish(status, reason=""):
            if undated:
                warnings.append(f"Skipped {len(undated)} posts without readable dates.")
            if reason:
                warnings.append(reason)
            if warnings and status == "SUCCESS":
                status = "PARTIAL"
            posts.sort(key=lambda p: (p["publish_date"], p["publish_timestamp"] or 0), reverse=True)
            result.update(status=status, error=" ".join(dict.fromkeys(warnings)), posts_scanned=len(posts),
                          seen_shortcodes=sorted(seen), old_nonpinned_count=old)
            self.on_log(f"{name} · {status} · {len(posts)} in range. "
                        f"Visible feed only, coverage unverified. {result['error']}".rstrip())
            return result

        if not self._context:
            return finish("FAILED - Not Initialized")
        if not target or start > end:
            return finish("FAILED - Invalid input", "Check the Facebook profile and dates.")
        if stop():
            return finish("PAUSED")
        page = None
        try:
            page = self._context.new_page()
            response = page.goto(target, wait_until="domcontentloaded", timeout=30000)
            if response and response.status == 429:
                return finish("FAILED - Rate Limited", "Facebook limited access. Try later.")
            if response and response.status in (404, 410):
                return finish("FAILED - Account Not Found", "Facebook Page or profile unavailable.")
            cards = page.locator(_CARD)
            encountered = set()
            stale = 0
            # A scroll shows about one post, so the allowance follows the chosen limit.
            # A feed that stops loading still ends the scan after four idle scrolls.
            for cycle in range(max_posts * 2 + 12):
                if stop():
                    return finish("PAUSED")
                failure = _failure(page)
                if failure:
                    return finish(*failure)
                landed = normalize_facebook_account(page.url)[0]
                if not landed or (landed != name and name.isdigit() == landed.isdigit()):
                    return finish("FAILED - Account Not Found", "Redirected away from the selected profile.")
                aliases = {name, landed}
                if result["followers"] is None:
                    labels = page.locator('a[href*="/followers"]:visible').all_inner_texts()
                    result["followers"] = _count(labels, "followers")
                before = (len(encountered), len(seen))
                now = datetime.now(_UTC)
                for card in cards.evaluate_all(_READ_FEED):
                    if stop():
                        return finish("PAUSED")
                    position = card.get("position") or ""
                    if position.isdigit():
                        locator = page.locator(f'div[aria-posinset="{position}"]').first
                    else:
                        locator = cards.nth(card["index"])
                    card, identity = _resolve_card(page, locator, card, aliases, now, seen)
                    if not identity:
                        if card["caption"]:
                            warnings.append("Skipped cards without a verified owner or permalink.")
                        continue
                    url, _, stamp = identity
                    post_id = facebook_post_id(url)
                    encountered.add(post_id)
                    if post_id in seen:
                        continue
                    if len(seen) >= max_posts:
                        return finish("PARTIAL", f"Reached Max Posts ({max_posts}).")
                    if stop():
                        return finish("PAUSED")
                    if not stamp:
                        undated.add(post_id)
                        continue
                    undated.discard(post_id)
                    seen.add(post_id)
                    if stamp.approximate:
                        warnings.append("Some dates were estimated from displayed times.")
                    if not card["pinned"]:
                        old = old + 1 if stamp.day < start and not stamp.approximate else 0
                    if start <= stamp.day <= end:
                        card = _expanded(card, locator, url, aliases, now)
                        if card["expand"]:
                            warnings.append("Some captions may be truncated.")
                        if not card["caption"].strip():
                            warnings.append("Some posts had no readable caption.")
                        posts.append(_post(card, url, stamp, name))
                if old >= 8:
                    return finish("SUCCESS")
                if len(seen) >= max_posts:
                    return finish("PARTIAL", f"Reached Max Posts ({max_posts}).")
                stale = stale + 1 if (len(encountered), len(seen)) == before else 0
                if stale >= 4:
                    if not encountered:
                        return finish("PARTIAL", "No attributable feed posts found. Check visibility and page layout.")
                    return finish("PARTIAL", "Feed stopped loading before the requested start date.")
                if cycle % 5 == 0:
                    self.on_log(f"{name} · {len(seen)} posts checked, {len(posts)} in range.")
                page.evaluate("window.scrollBy(0, window.innerHeight * 0.9)")
                delay = random.uniform(min_delay, max_delay)
                while delay > 0 and not stop():
                    page.wait_for_timeout(min(250, round(delay * 1000)))
                    delay -= 0.25
            return finish("PARTIAL", "Reached the feed scrolling limit.")
        except BrowserTimeout:
            return finish("PARTIAL" if posts else "FAILED - Timeout", "Facebook did not finish loading.")
        except BrowserError:
            return finish("PARTIAL" if posts else "FAILED - Scan Error", "Facebook browser session interrupted.")
        finally:
            if page:
                try:
                    page.close()
                except BrowserError:
                    pass
