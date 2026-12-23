"""Offline parsing for supported public Facebook and Instagram destinations."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlsplit


_FB = "https://www.facebook.com"
_FB_HOSTS = {
    "facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com",
    "mobile.facebook.com", "web.facebook.com", "fb.com", "www.fb.com",
}
_IG_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
_UNSAFE = re.compile(r"[\s\\\x00-\x1f\x7f]|%(?:00|0a|0d)", re.I)
_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
_RESERVED = {
    "about", "ads", "business", "checkpoint", "connect", "dialog", "events", "explore", "feed",
    "friends", "gaming", "groups", "help", "home", "l.php", "login", "logout", "marketplace",
    "messages", "notifications", "pages", "people", "permalink", "photo", "photos", "plugins",
    "policies", "posts", "privacy", "profile", "public", "recover", "reel", "reels", "search",
    "settings", "share", "sharer", "stories", "story", "video", "videos", "watch",
}
_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
_NUMERIC = re.compile(r"[0-9]{1,100}")
_LABEL = r"(?:[\w.'-]|%[0-9a-fA-F]{2})+"
_PAGE_TABS = {"posts", "reels", "videos", "photos", "about"}


def _parts(url, *, allow_short=False):
    if not isinstance(url, str) or not url or _UNSAFE.search(url):
        return None
    if allow_short and "://" not in url:
        if url.startswith("/") and not url.startswith("//"):
            url = _FB + url
        else:
            url = "https://" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if (re.search(r"//|%(?:2e|2f|5c)", parts.path, re.I)
            or any(segment in (".", "..") for segment in parts.path.split("/"))):
        return None
    return parts


def platform_from_url(value) -> str | None:
    """Recognize supported hosts, including invalid profile routes for audit routing."""
    text = str(value).strip()
    if text.startswith("/"):
        return None
    parts = _parts(text, allow_short=True)
    if parts:
        host = parts.netloc.lower()
        if host in _FB_HOSTS or host == "fb.watch":
            return "Facebook"
        if host in _IG_HOSTS:
            return "Instagram"
    return None


def _slug(value: str) -> bool:
    return bool(_SLUG.fullmatch(value) and value not in _RESERVED
                and ".." not in value and not value.endswith((".", ".php")))


def facebook_profile_url(username) -> str:
    """Build a canonical link for a page name or numeric profile ID."""
    value = str(username).strip().removeprefix("@").lower() if username is not None else ""
    if not _slug(value):
        return ""
    return f"{_FB}/profile.php?id={value}" if _NUMERIC.fullmatch(value) else f"{_FB}/{value}/"


def _single(query, key: str) -> str:
    values = query.get(key, [])
    return values[0] if len(values) == 1 else ""


def _profile(parts) -> str:
    """Accept only profile routes, never a nested media or redirect route."""
    if not parts or parts.netloc.lower() not in _FB_HOSTS:
        return ""
    path = parts.path.strip("/").lower()
    query = parse_qs(parts.query, keep_blank_values=True)
    if any(k in query for k in ("story_fbid", "fbid", "v")):
        return ""
    if path == "profile.php":
        profile = _single(query, "id")
        return profile if _NUMERIC.fullmatch(profile) else ""
    # Recognize a Page's navigation tabs only at the end. A permalink with
    # an additional media ID must never be imported as its owner's profile.
    parent, _, tab = path.rpartition("/")
    if parent and tab in _PAGE_TABS:
        path = parent
    legacy = re.fullmatch(rf"(?:(?:people|pages)/{_LABEL}/|p/{_LABEL}-)([0-9]{{1,100}})", path)
    if legacy:
        return legacy[1]
    return path if _slug(path) else ""


def normalize_facebook_account(value) -> tuple[str | None, str]:
    if value is None or isinstance(value, bool):
        return None, "Empty account"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if not text or text.casefold() == "nan":
        return None, "Empty account"
    if text.lower().startswith("profile.php?"):
        text = "/" + text
    if "://" in text or "/" in text or platform_from_url(text):
        username = _profile(_parts(text, allow_short=True))
        if not username:
            return None, "Not a Facebook page or profile URL"
    else:
        username = text.removeprefix("@").lower()
        if not _slug(username):
            return None, "Invalid Facebook page or profile name"
    url = facebook_profile_url(username)
    return (username, url) if url else (None, "Invalid Facebook page or profile name")


def _media(parts) -> tuple[str, str]:
    """Return the case-sensitive media ID and the route without tracking parameters."""
    if not parts or parts.netloc.lower() not in _FB_HOSTS:
        return "", ""
    path = parts.path.strip("/")
    route = path.lower()
    query = parse_qs(parts.query, keep_blank_values=True)
    if route in ("permalink.php", "story.php", "profile.php", "photo", "photo.php", "watch", "video.php"):
        key = ("v" if route in ("watch", "video.php") else
               "fbid" if route in ("photo", "photo.php") else "story_fbid")
        media = _single(query, key)
        if _ID.fullmatch(media):
            params = {key: media}
            if key == "story_fbid" and "id" in query:
                owner = _single(query, "id")
                if not _slug(owner.lower()):
                    return "", ""
                params["id"] = owner
            return media, f"{_FB}/{route}?{urlencode(params)}"
        return "", ""
    # A post, photo or video can have a title or album before the media ID.
    segments = path.split("/")
    actions = ("posts", "videos", "reel", "reels", "photos")
    if segments[0].lower() not in actions and _slug(segments[0].lower()):
        segments = segments[1:]
    if len(segments) not in (2, 3) or segments[0].lower() not in actions or not _ID.fullmatch(segments[-1]):
        return "", ""
    if len(segments) == 3:
        if segments[0].lower() not in ("photos", "videos", "posts") or not re.fullmatch(_LABEL, segments[1]):
            return "", ""
        if segments[0].lower() == "posts" and not re.fullmatch(r"(?:pfbid[A-Za-z0-9_-]+|[0-9]+)", segments[-1]):
            return "", ""
    return segments[-1], f"{_FB}/{path}/"


def facebook_post_id(url) -> str:
    """One ID across permalink, video, reel, photo and post variants."""
    media, _ = _media(_parts(url, allow_short=True))
    return "fb:" + media if media else ""


def canonical_facebook_post_url(value) -> str:
    return _media(_parts(value, allow_short=True))[1]


def valid_facebook_url(url) -> bool:
    parts = _parts(url)
    return bool(_profile(parts) or _media(parts)[0])


def valid_social_url(url) -> bool:
    """Hyperlinks must be absolute HTTP(S) links on exact supported hosts."""
    parts = _parts(url)
    if not parts:
        return False
    if parts.netloc.lower() in _IG_HOSTS:
        from reporting import valid_instagram_url
        return valid_instagram_url(url)
    return bool(_profile(parts) or _media(parts)[0])
