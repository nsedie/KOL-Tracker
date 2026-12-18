"""Reverse-engineered Instagram Web GraphQL and REST API client.

Derived from HAR network traffic captures of authenticated Instagram web sessions.
Supports direct HTTP calls via `requests.Session` (using browser cookies and
Relay/CSRF/LSD tokens) with an optional browser-context `fetch` fallback when
edge protections reject direct TLS clients.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import requests

logger = logging.getLogger(__name__)

# Instagram web app constants observed in HAR captures
IG_APP_ID = "936619743392459"
IG_ASBD_ID = "359341"
IG_SNOWFLAKE_EPOCH_MS = 1314220021721
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Verified Relay GraphQL doc_ids from live HAR captures (can be updated dynamically)
DEFAULT_DOC_IDS: dict[str, str] = {
    "PolarisProfilePageContentQuery": "29609640381972919",
    "PolarisProfilePostsQuery": "29911767465181002",
    "PolarisProfilePostsTabContentQuery_connection": "39818828461098125",
    "PolarisProfileReelsTabContentQuery": "30033462306341888",
    "PolarisProfileReelsTabContentQuery_connection": "29174105612283268",
}

POSTS_RELAY_INTERNAL_VARS: dict[str, bool] = {
    "__relay_internal__pv__PolarisMultiCaptionCarouselEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisSEOIsCrawlerrelayprovider": False,
    "__relay_internal__pv__PolarisProductTagIndicatorEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisThreadsStyleCommentsEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisReelsRecoDebugOverlayEnabledrelayprovider": False,
}

PROFILE_RELAY_INTERNAL_VARS: dict[str, bool] = {
    "__relay_internal__pv__PolarisCannesGuardianExperienceEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisCASB976ProfileEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisProfileInformTreatmentBannerEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisWebSchoolsEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisProfileRingsGradientEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisDSA16EntrypointEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisRepostsConsumptionEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": True,
}

REELS_RELAY_INTERNAL_VARS: dict[str, bool] = {
    "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": True,
}


class InstagramAPIError(RuntimeError):
    """Raised on Instagram API failures (rate limit, auth expiry, or GraphQL errors)."""

    def __init__(self, message: str, *, kind: str = "api_error", status_code: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


@dataclass
class InstagramProfile:
    """Normalized Instagram user profile metadata."""

    username: str
    user_id: Optional[str] = None
    full_name: str = ""
    followers: Optional[int] = None
    is_private: bool = False
    media_count: Optional[int] = None
    exists: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "user_id": self.user_id,
            "full_name": self.full_name or self.username,
            "followers": self.followers,
            "is_private": self.is_private,
            "media_count": self.media_count,
        }


@dataclass
class InstagramMedia:
    """Normalized Instagram post/reel/carousel/video item."""

    shortcode: str
    post_url: str
    publish_timestamp: int
    publish_date: str
    caption: str
    tagged_usernames: list[str] = field(default_factory=list)
    likes: Optional[int] = None
    comments: Optional[int] = None
    views: Optional[int] = None
    reposts: Optional[int] = None
    shares: Optional[int] = None
    post_type: str = "Post"
    pinned: bool = False
    username: str = ""
    pk: Optional[str] = None
    owner_username: str = ""
    coauthors: list[str] = field(default_factory=list)
    likes_hidden: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "shortcode": self.shortcode,
            "pk": self.pk,
            "post_url": self.post_url,
            "publish_timestamp": self.publish_timestamp,
            "publish_date": self.publish_date,
            "caption": self.caption,
            "tagged_usernames": self.tagged_usernames,
            "likes": self.likes,
            "comments": self.comments,
            "views": self.views,
            "reposts": self.reposts,
            "shares": self.shares,
            "post_type": self.post_type,
            "pinned": self.pinned,
            "username": self.username,
            "owner_username": self.owner_username,
            "coauthors": self.coauthors,
            "likes_hidden": self.likes_hidden,
        }


def estimate_timestamp_from_pk(pk: Any) -> int:
    """Estimate Unix seconds from an Instagram numeric snowflake media ID."""
    if pk is None:
        return 0
    raw = str(pk).split("_", 1)[0].strip()
    if not raw.isdigit():
        return 0
    try:
        ms = (int(raw) >> 23) + IG_SNOWFLAKE_EPOCH_MS
        return max(0, int(ms // 1000))
    except Exception:
        return 0


def _first_non_none(*values: Any) -> Optional[int]:
    """Return the first integer-convertible non-None metric, preserving 0."""
    for val in values:
        if isinstance(val, dict):
            val = val.get("count") if "count" in val else val.get("value")
        if val is None or isinstance(val, bool):
            continue
        try:
            return int(val)
        except (TypeError, ValueError):
            continue
    return None


def _extract_usernames_from_usertags(source: Any) -> list[str]:
    """Extract tagged usernames from an IG usertags dict/list."""
    if not source:
        return []
    entries = source.get("in", []) if isinstance(source, dict) else (source if isinstance(source, list) else [])
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        user = entry.get("user")
        if isinstance(user, dict) and user.get("username"):
            found.append(str(user["username"]).strip().lstrip("@"))
    return found


def is_ad_or_injected(item: dict[str, Any], envelope: Optional[dict[str, Any]] = None) -> bool:
    """Return True if a media payload represents an ad or injected feed unit."""
    if not isinstance(item, dict):
        return True
    if envelope and isinstance(envelope, dict):
        if envelope.get("ad") or envelope.get("ad_id") or envelope.get("injected"):
            return True
    if item.get("product_type") == "ad" or item.get("ad_id") or item.get("ad"):
        return True
    inv = item.get("inventory_source")
    if isinstance(inv, str) and "ad" in inv.lower():
        return True
    return False


def item_belongs_to_user(item: dict[str, Any], target_username: str) -> bool:
    """Verify the media item is authored or co-authored by target_username."""
    target = target_username.strip().lstrip("@").casefold()
    if not target:
        return True
    for key in ("user", "owner"):
        obj = item.get(key)
        if isinstance(obj, dict):
            uname = str(obj.get("username") or "").strip().lstrip("@").casefold()
            if uname == target:
                return True
    for co in item.get("coauthor_producers") or item.get("collaborators") or item.get("coauthors") or []:
        if isinstance(co, dict):
            uname = str(co.get("username") or "").strip().lstrip("@").casefold()
            if uname == target:
                return True
    return False


def normalize_media_item(
    item: dict[str, Any],
    username: str,
    target_user_id: Optional[str] = None,
) -> Optional[InstagramMedia]:
    """Convert a raw Instagram GraphQL or REST media object into an InstagramMedia."""
    if not isinstance(item, dict):
        return None
    if is_ad_or_injected(item):
        return None

    code = item.get("code") or item.get("shortcode")
    if not code:
        return None

    owner_obj = item.get("user") or item.get("owner") or {}
    owner_username = str(owner_obj.get("username") or "").strip().lstrip("@") if isinstance(owner_obj, dict) else ""

    coauthors: list[str] = []
    for co in item.get("coauthor_producers") or item.get("collaborators") or item.get("coauthors") or []:
        if isinstance(co, dict) and co.get("username"):
            coauthors.append(str(co["username"]).strip().lstrip("@"))

    # If author metadata is present, enforce ownership/co-authorship to prevent feed leakage
    if owner_username or coauthors:
        if not item_belongs_to_user(item, username):
            return None

    pk_raw = item.get("pk") or item.get("id")
    pk = str(pk_raw).split("_", 1)[0] if pk_raw is not None else None

    taken = item.get("taken_at") or item.get("taken_at_timestamp") or 0
    try:
        taken = int(taken)
    except (TypeError, ValueError):
        taken = 0
    if not taken and pk:
        taken = estimate_timestamp_from_pk(pk)

    caption_obj = item.get("caption")
    if isinstance(caption_obj, dict):
        caption = str(caption_obj.get("text") or "")
    elif isinstance(caption_obj, str):
        caption = caption_obj
    else:
        caption = ""
    if not caption:
        edge_cap = ((item.get("edge_media_to_caption") or {}).get("edges") or [])
        if edge_cap and isinstance(edge_cap[0], dict):
            caption = str(((edge_cap[0].get("node") or {}).get("text")) or "")

    # Collect tags across top-level usertags, carousel slides, and co-authors (excluding target handle)
    target_lower = username.strip().lstrip("@").casefold()
    raw_tags: list[str] = []
    raw_tags.extend(_extract_usernames_from_usertags(item.get("usertags")))
    for cm in item.get("carousel_media") or []:
        if isinstance(cm, dict):
            raw_tags.extend(_extract_usernames_from_usertags(cm.get("usertags")))
    raw_tags.extend(coauthors)

    tagged_usernames: list[str] = []
    seen_tags: set[str] = set()
    for tag in raw_tags:
        clean = tag.strip().lstrip("@")
        low = clean.casefold()
        if not clean or low == target_lower or low in seen_tags:
            continue
        if re.fullmatch(r"[A-Za-z0-9_.]+", clean):
            seen_tags.add(low)
            tagged_usernames.append(clean)

    media_type = item.get("media_type")
    product_type = str(item.get("product_type") or "").lower()
    is_video = bool(item.get("is_video"))
    if product_type == "clips":
        post_type = "Reel"
    elif media_type == 8 or product_type == "carousel_container" or item.get("carousel_media_count"):
        post_type = "Carousel"
    elif media_type == 2 or is_video:
        post_type = "Video" if product_type in ("feed", "igtv") else "Reel"
    else:
        post_type = "Post"

    likes_hidden = bool(item.get("like_and_view_counts_disabled"))
    if likes_hidden:
        # Instagram returns a masked sentinel integer (e.g., 3) when likes are hidden.
        likes = None
    else:
        likes = _first_non_none(
            item.get("like_count"),
            item.get("edge_media_preview_like"),
            item.get("edge_liked_by"),
        )

    comments = _first_non_none(
        item.get("comment_count"),
        item.get("edge_media_to_parent_comment"),
        item.get("edge_media_preview_comment"),
    )

    views = _first_non_none(
        item.get("play_count"),
        item.get("ig_play_count"),
        item.get("video_play_count"),
        item.get("video_view_count"),
        item.get("view_count"),
    )

    # Distinguish true Reposts (media_repost_count / repost_count) from Shares/Sends (reshare_count).
    reposts = _first_non_none(
        item.get("repost_count"),
        item.get("media_repost_count"),
    )
    if reposts is None and "media_repost_count" in item and not item.get("share_count_disabled"):
        # GraphQL/REST explicitly includes `media_repost_count: null` when a post has 0 reposts.
        reposts = 0
    if reposts is None and "media_repost_count" not in item and "repost_count" not in item:
        # Legacy/partial schema fallback (e.g., unit-test mocks without media_repost_count)
        reposts = _first_non_none(item.get("reshare_count"), item.get("share_count"))

    shares = _first_non_none(item.get("reshare_count"), item.get("share_count"))

    pin_ids = (item.get("timeline_pinned_user_ids") or []) + (item.get("clips_tab_pinned_user_ids") or [])
    if target_user_id:
        pinned = str(target_user_id) in [str(x) for x in pin_ids] or bool(item.get("is_pinned"))
    else:
        pinned = bool(pin_ids) or bool(item.get("is_pinned"))

    pub_date = datetime.fromtimestamp(taken, timezone.utc).strftime("%Y-%m-%d") if taken else ""
    url_seg = "reel" if post_type == "Reel" else "p"
    post_url = f"https://www.instagram.com/{url_seg}/{code}/" if post_type == "Reel" else f"https://www.instagram.com/p/{code}/"

    return InstagramMedia(
        shortcode=str(code),
        pk=pk,
        post_url=post_url,
        publish_timestamp=taken,
        publish_date=pub_date,
        caption=caption,
        tagged_usernames=tagged_usernames,
        likes=likes,
        comments=comments,
        views=views,
        reposts=reposts,
        shares=shares,
        post_type=post_type,
        pinned=pinned,
        username=username.lstrip("@").lower(),
        owner_username=owner_username,
        coauthors=coauthors,
        likes_hidden=likes_hidden,
    )


class InstagramWebAPIClient:
    """Direct HTTP client for Instagram Web's internal GraphQL and REST APIs."""

    BASE_URL = "https://www.instagram.com"

    def __init__(
        self,
        cookies: Optional[list[dict[str, Any]]] = None,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: int = 25,
        doc_ids: Optional[dict[str, str]] = None,
        browser_fetch: Optional[Callable[[str, str, dict[str, str], Optional[str]], tuple[int, str]]] = None,
    ):
        self.timeout = timeout
        self.user_agent = user_agent
        self.doc_ids = {**DEFAULT_DOC_IDS, **(doc_ids or {})}
        self._browser_fetch = browser_fetch

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
            "X-IG-App-ID": IG_APP_ID,
            "X-ASBD-ID": IG_ASBD_ID,
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        })

        self.av: str = ""
        self.csrf_token: str = ""
        self.fb_dtsg: str = ""
        self.lsd: str = ""
        self.rev: str = "1056540918"
        self.jazoest: str = ""

        if cookies:
            self.load_cookies(cookies)

    def set_browser_fetcher(
        self,
        fetcher: Optional[Callable[[str, str, dict[str, str], Optional[str]], tuple[int, str]]],
    ) -> None:
        """Attach an optional browser-context fetch fallback `(url, method, headers, body) -> (status, text)`."""
        self._browser_fetch = fetcher

    def load_cookies(self, cookies: list[dict[str, Any]]) -> None:
        """Load Playwright/storage_state cookies into the `requests.Session`."""
        for c in cookies:
            domain = c.get("domain", "")
            if "instagram.com" not in domain:
                continue
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            self.session.cookies.set(name, value, domain=domain, path=c.get("path", "/"))
            if name == "csrftoken":
                self.csrf_token = str(value)
                self.session.headers["X-CSRFToken"] = self.csrf_token
            elif name == "ds_user_id":
                self.av = str(value)

    def update_tokens(
        self,
        *,
        fb_dtsg: str = "",
        lsd: str = "",
        rev: str = "",
        csrf_token: str = "",
        av: str = "",
    ) -> None:
        """Update Relay/CSRF tokens extracted from an authenticated Instagram page."""
        if fb_dtsg:
            self.fb_dtsg = fb_dtsg
            self.jazoest = "2" + "".join(str(ord(ch)) for ch in fb_dtsg)
        if lsd:
            self.lsd = lsd
        if rev:
            self.rev = rev
        if csrf_token:
            self.csrf_token = csrf_token
            self.session.headers["X-CSRFToken"] = csrf_token
        if av:
            self.av = av

    def update_doc_ids(self, mapping: dict[str, str]) -> None:
        """Merge newly observed GraphQL `doc_id`s from browser traffic."""
        for friendly, doc_id in mapping.items():
            if friendly and doc_id:
                self.doc_ids[friendly] = str(doc_id)

    def extract_tokens_from_html(self, html: str) -> bool:
        """Parse `fb_dtsg`, `lsd`, and `client_revision` from Instagram page HTML."""
        if not html:
            return False
        m_dtsg = re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"', html) or re.search(
            r'"dtsg":\{"token":"([^"]+)"', html
        )
        m_lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', html)
        m_rev = re.search(r'"client_revision":(\d+)', html) or re.search(r'"__spin_r":(\d+)', html)
        fb_dtsg = m_dtsg.group(1) if m_dtsg else ""
        lsd = m_lsd.group(1) if m_lsd else ""
        rev = m_rev.group(1) if m_rev else ""
        if fb_dtsg or lsd:
            self.update_tokens(fb_dtsg=fb_dtsg, lsd=lsd, rev=rev)
        return bool(self.fb_dtsg and self.lsd)

    def refresh_tokens(self) -> bool:
        """Fetch Instagram homepage HTML via `requests` to populate Relay tokens."""
        resp = self.session.get(
            f"{self.BASE_URL}/",
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
            },
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise InstagramAPIError("HTTP 429 rate limit refreshing tokens", kind="rate_limit", status_code=429)
        if "/accounts/login" in resp.url:
            raise InstagramAPIError("Instagram session expired", kind="login_expired", status_code=resp.status_code)
        return self.extract_tokens_from_html(resp.text)

    def _ensure_tokens(self) -> None:
        if not self.fb_dtsg or not self.lsd:
            self.refresh_tokens()

    @staticmethod
    def _decode_json_text(text: str) -> Any:
        cleaned = (text or "").lstrip()
        if cleaned.startswith("for (;;);"):
            cleaned = cleaned[len("for (;;);"):]
        return json.loads(cleaned)

    def graphql_query(
        self,
        friendly_name: str,
        variables: dict[str, Any],
        referer: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute an authenticated Instagram Relay GraphQL query."""
        self._ensure_tokens()
        doc_id = self.doc_ids.get(friendly_name)
        if not doc_id:
            raise InstagramAPIError(f"Unknown GraphQL query: {friendly_name}", kind="unknown_query")

        payload = {
            "av": self.av,
            "__d": "www",
            "__user": "0",
            "__a": "1",
            "__req": "1",
            "dpr": "1",
            "__ccg": "EXCELLENT",
            "__rev": self.rev,
            "__comet_req": "7",
            "fb_dtsg": self.fb_dtsg,
            "jazoest": self.jazoest,
            "lsd": self.lsd,
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": friendly_name,
            "server_timestamps": "true",
            "variables": json.dumps(variables, separators=(",", ":")),
            "doc_id": str(doc_id),
        }
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-IG-App-ID": IG_APP_ID,
            "X-ASBD-ID": IG_ASBD_ID,
            "X-CSRFToken": self.csrf_token,
            "X-FB-LSD": self.lsd,
            "X-FB-Friendly-Name": friendly_name,
            "Referer": referer or f"{self.BASE_URL}/",
        }

        status = 0
        raw_text = ""
        try:
            resp = self.session.post(
                f"{self.BASE_URL}/api/graphql",
                headers=headers,
                data=payload,
                timeout=self.timeout,
            )
            status = resp.status_code
            raw_text = resp.text
        except requests.RequestException as exc:
            if not self._browser_fetch:
                raise InstagramAPIError(f"Network error on {friendly_name}: {exc}", kind="network") from exc

        # Fall back to browser-context fetch if direct HTTP hit HTML/login redirect or 429/403
        needs_browser_fallback = (
            status in (0, 403, 429)
            or raw_text.lstrip().startswith("<")
            or not raw_text.strip()
        )
        if needs_browser_fallback and self._browser_fetch:
            import urllib.parse

            status, raw_text = self._browser_fetch(
                "/api/graphql",
                "POST",
                headers,
                urllib.parse.urlencode(payload),
            )

        if status == 429:
            raise InstagramAPIError(f"Rate limited (429) on {friendly_name}", kind="rate_limit", status_code=429)
        if raw_text.lstrip().startswith("<"):
            if "/accounts/login" in raw_text or "not-logged-in" in raw_text:
                raise InstagramAPIError("Instagram session expired", kind="login_expired", status_code=status)
            raise InstagramAPIError(
                f"Unexpected HTML response (HTTP {status}) on {friendly_name}",
                kind="html_response",
                status_code=status,
            )
        try:
            data = self._decode_json_text(raw_text)
        except ValueError as exc:
            raise InstagramAPIError(
                f"Invalid JSON from {friendly_name} (HTTP {status})",
                kind="invalid_json",
                status_code=status,
            ) from exc

        if isinstance(data, dict) and data.get("errors"):
            errors = data["errors"]
            msg = str(errors[0].get("message") or errors[0].get("summary") or "GraphQL error") if errors else "GraphQL error"
            code = errors[0].get("code") if errors else None
            if data.get("data") is None:
                raise InstagramAPIError(
                    f"GraphQL error {code}: {msg}",
                    kind="graphql_error",
                    status_code=status,
                )
        return data

    def rest_get(self, path: str, referer: Optional[str] = None) -> dict[str, Any]:
        """Execute an authenticated GET request to an Instagram `/api/v1/...` endpoint."""
        url = path if path.startswith("http") else f"{self.BASE_URL}{path}"
        headers = {
            "X-IG-App-ID": IG_APP_ID,
            "X-ASBD-ID": IG_ASBD_ID,
            "X-CSRFToken": self.csrf_token,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": referer or f"{self.BASE_URL}/",
        }
        status = 0
        raw_text = ""
        try:
            resp = self.session.get(url, headers=headers, timeout=self.timeout)
            status = resp.status_code
            raw_text = resp.text
        except requests.RequestException as exc:
            if not self._browser_fetch:
                raise InstagramAPIError(f"Network error on {path}: {exc}", kind="network") from exc

        if (status in (0, 403, 429) or raw_text.lstrip().startswith("<") or not raw_text.strip()) and self._browser_fetch:
            rel_path = url.replace(self.BASE_URL, "")
            status, raw_text = self._browser_fetch(rel_path, "GET", headers, None)

        if status == 429:
            raise InstagramAPIError(f"Rate limited (429) on {path}", kind="rate_limit", status_code=429)
        if status in (404, 410):
            raise InstagramAPIError(f"Not found (HTTP {status}) on {path}", kind="not_found", status_code=status)
        if raw_text.lstrip().startswith("<"):
            if "not-logged-in" in raw_text or "/accounts/login" in raw_text:
                raise InstagramAPIError("Instagram session expired", kind="login_expired", status_code=status)
            raise InstagramAPIError(f"Unexpected HTML response on {path}", kind="html_response", status_code=status)
        try:
            return self._decode_json_text(raw_text)
        except ValueError as exc:
            raise InstagramAPIError(f"Invalid JSON from {path} (HTTP {status})", kind="invalid_json", status_code=status) from exc

    def get_profile_posts_page(
        self,
        username: str,
        after: Optional[str] = None,
        count: int = 24,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Fetch one page of a user's timeline posts grid via GraphQL."""
        uname = username.strip().lstrip("@").lower()
        base_data = {
            "count": 12,
            "include_reel_media_seen_timestamp": True,
            "include_relationship_info": True,
            "latest_besties_reel_media": True,
            "latest_reel_media": True,
        }
        if after:
            friendly = "PolarisProfilePostsTabContentQuery_connection"
            variables = {
                "after": after,
                "before": None,
                "data": base_data,
                "first": count,
                "include_multi_captions": True,
                "last": None,
                "username": uname,
                **POSTS_RELAY_INTERNAL_VARS,
            }
        else:
            friendly = "PolarisProfilePostsQuery"
            variables = {
                "data": base_data,
                "username": uname,
                **POSTS_RELAY_INTERNAL_VARS,
            }
        data = self.graphql_query(friendly, variables, referer=f"{self.BASE_URL}/{uname}/")
        conn = (data.get("data") or {}).get("xdt_api__v1__feed__user_timeline_graphql_connection") or {}
        edges = conn.get("edges") or []
        nodes = [ed.get("node") for ed in edges if isinstance(ed, dict) and isinstance(ed.get("node"), dict)]
        page_info = conn.get("page_info") or {}
        return nodes, page_info

    def get_profile_by_id(self, user_id: str, username_hint: str = "") -> Optional[InstagramProfile]:
        """Fetch exact profile metadata (`follower_count`, `is_private`, `full_name`) by user ID."""
        variables = {
            "enable_integrity_filters": True,
            "id": str(user_id),
            **PROFILE_RELAY_INTERNAL_VARS,
        }
        referer = f"{self.BASE_URL}/{username_hint}/" if username_hint else f"{self.BASE_URL}/"
        data = self.graphql_query("PolarisProfilePageContentQuery", variables, referer=referer)
        user = (data.get("data") or {}).get("user")
        if not isinstance(user, dict):
            return None
        followers = _first_non_none(user.get("follower_count"), user.get("edge_followed_by"))
        return InstagramProfile(
            username=str(user.get("username") or username_hint).lower(),
            user_id=str(user.get("pk") or user.get("id") or user_id),
            full_name=str(user.get("full_name") or user.get("username") or username_hint),
            followers=followers,
            is_private=bool(user.get("is_private")),
            media_count=_first_non_none(user.get("media_count")),
            exists=True,
        )

    def get_profile_reels_page(
        self,
        user_id: str,
        after: Optional[str] = None,
        page_size: int = 12,
        username_hint: str = "",
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Fetch one page of a user's Reels tab (which includes `play_count` view counts)."""
        base_data = {
            "include_feed_video": True,
            "page_size": page_size,
            "target_user_id": str(user_id),
        }
        if after:
            friendly = "PolarisProfileReelsTabContentQuery_connection"
            variables = {
                "after": after,
                "data": base_data,
                "first": page_size,
                "id": str(user_id),
                **REELS_RELAY_INTERNAL_VARS,
            }
        else:
            friendly = "PolarisProfileReelsTabContentQuery"
            variables = {
                "data": base_data,
                "user_id": str(user_id),
                **REELS_RELAY_INTERNAL_VARS,
            }
        referer = f"{self.BASE_URL}/{username_hint}/reels/" if username_hint else f"{self.BASE_URL}/"
        data = self.graphql_query(friendly, variables, referer=referer)
        clips_conn = (((data.get("data") or {}).get("fetch__XDTUserDict") or {}).get("clips_connection")) or {}
        edges = clips_conn.get("edges") or []
        items = []
        for ed in edges:
            if not isinstance(ed, dict):
                continue
            node = ed.get("node") or {}
            media = node.get("media") if isinstance(node.get("media"), dict) else node
            if isinstance(media, dict):
                items.append(media)
        page_info = clips_conn.get("page_info") or {}
        return items, page_info

    def get_media_info(self, media_pk: str) -> Optional[dict[str, Any]]:
        """Fetch full media details (`/api/v1/media/{pk}/info/`) including `taken_at`, `caption`, and `play_count`."""
        clean_pk = str(media_pk).split("_", 1)[0].strip()
        if not clean_pk.isdigit():
            return None
        data = self.rest_get(f"/api/v1/media/{clean_pk}/info/")
        items = data.get("items") or []
        return items[0] if items and isinstance(items[0], dict) else None

    @staticmethod
    def extract_user_id_from_nodes(nodes: list[dict[str, Any]], username: str) -> Optional[str]:
        """Resolve the target user's numeric ID from posts grid nodes (accounting for collabs)."""
        target = username.strip().lstrip("@").casefold()
        for node in nodes:
            for key in ("user", "owner"):
                u = node.get(key)
                if isinstance(u, dict) and str(u.get("username") or "").casefold() == target:
                    uid = u.get("pk") or u.get("id")
                    if uid:
                        return str(uid)
            for co in node.get("coauthor_producers") or []:
                if isinstance(co, dict) and str(co.get("username") or "").casefold() == target:
                    uid = co.get("pk") or co.get("id")
                    if uid:
                        return str(uid)
        return None
