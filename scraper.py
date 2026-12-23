import os
import json
import re
import time
import random
import logging
import urllib.parse
from datetime import date, datetime, timezone
from typing import Any, Optional, Callable, Tuple, Dict, Set

from patchright.sync_api import sync_playwright, Playwright, BrowserContext, Page, Error as PlaywrightError

from instagram_api import (
    InstagramAPIError,
    InstagramWebAPIClient,
    estimate_timestamp_from_pk,
    is_ad_or_injected,
    item_belongs_to_user,
    normalize_media_item,
)

logger = logging.getLogger(__name__)

CACHE_VERSION = 2

_IGNORED_GRAPHQL_QUERIES = {
    "PolarisFeedTimelineRootV2Query",
    "PolarisClipsAdsPoolQuery",
    "PolarisProfileSuggestedUsersWithPreloadableQuery",
    "PolarisProfileSuggestedUsersWithLazyQueryQuery",
    "PolarisStoriesV3TrayContainerQuery",
    "IGDChatTabsJewelOffMsysQuery",
    "IGDOmniPickerNullStateListQuery",
    "IGDBadgeCountOffMsysQuery",
    "QuickPromotionSupportIGSchemaBatchFetchQuery",
}


class IgScraper:
    """Core scraper module for the IG Metrics Extractor with reverse-engineered API client."""

    def __init__(self, session_dir: str, config: dict, headless: bool = True, on_log: Optional[Callable[[str], None]] = None):
        """
        Initialize the scraper.

        Args:
            session_dir: absolute path to user_data directory for persistent browser profile
            config: the parsed config.json dict
            headless: whether to run headless
            on_log: optional callback for log messages
        """
        self.session_dir = session_dir
        self.config = config
        self.headless = headless
        self.on_log = on_log
        self._playwright: Optional[Playwright] = None
        self._context: Optional[BrowserContext] = None
        # Cache for reels view counts: { username: { shortcode: view_count } }
        self._reels_cache: Dict[str, Dict[str, Optional[int]]] = {}
        # Cache for followers count: { username: follower_count }
        self._followers_cache: Dict[str, Optional[int]] = {}
        self._response_payloads: list[Any] = []
        self._discovered_doc_ids: Dict[str, str] = {}
        self._api_client: Optional[InstagramWebAPIClient] = None
        self._api_page: Optional[Page] = None
        # Track the logged in user's own handle so we never attribute posts to them
        self.logged_in_username: Optional[str] = None

    def _log(self, message: str) -> None:
        """Helper to log messages using callback and logger."""
        logger.info(message)
        if self.on_log:
            self.on_log(message)

    def launch(self) -> None:
        """Start Playwright and create persistent context."""
        self._log("Launching Playwright...")
        self._playwright = sync_playwright().start()
        channel = self.config.get('browser', {}).get('channel', 'chrome')
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=self.session_dir,
            channel=channel,
            headless=self.headless,
            viewport={'width': 1280, 'height': 900},
            no_viewport=False,
            args=['--disable-blink-features=AutomationControlled'],
        )

        # Route abort heavy video & font media for speed
        def _route_filter(route):
            url = route.request.url.lower()
            req_type = route.request.resource_type
            if req_type in ['media', 'font'] or any(ext in url for ext in ['.mp4', '.webm', '.ogg', '.mov', '.woff', '.woff2']):
                try:
                    route.abort()
                except Exception:
                    pass
            else:
                try:
                    route.continue_()
                except Exception:
                    pass

        self._context.route('**/*', _route_filter)

        # Keep the first default page alive
        default_pages = self._context.pages
        for page in default_pages[1:]:
            try:
                page.close()
            except Exception:
                pass

    def close(self) -> None:
        """Close context and stop playwright safely."""
        self._log("Closing Playwright...")
        self._api_page = None
        self._api_client = None
        try:
            if self._context:
                self._context.close()
        except Exception as e:
            self._log(f"Error closing context: {e}")
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception as e:
            self._log(f"Error stopping playwright: {e}")
        self._context = None
        self._playwright = None
        time.sleep(1)

    def _refresh_saved_auth(self) -> None:
        """Persist fresh browser cookies to auth.json when session is active."""
        if not self._context:
            return
        try:
            auth_path = os.path.join(self.session_dir, 'auth.json')
            self._context.storage_state(path=auth_path)
        except Exception:
            pass

    def check_login(self) -> Tuple[bool, str]:
        """
        Check if we have a valid Instagram session.

        Returns:
            Tuple of (is_logged_in, username)
        """
        if not self._context:
            return False, ''

        cookies = self._context.cookies('https://www.instagram.com')
        session_cookie = next((c for c in cookies if c['name'] == 'sessionid' and c['value']), None)

        if not session_cookie:
            return False, ''

        self._log("Session cookie found, verifying login...")
        page = self._get_or_create_page()
        created_new = page.url == 'about:blank' or page.url == ''
        try:
            page.goto('https://www.instagram.com/', wait_until='domcontentloaded')
            page.wait_for_timeout(1500)
            if '/accounts/login' in (page.url or ''):
                return False, ''

            self._refresh_saved_auth()
            if self._api_client is None:
                self._init_api_client_from_page(page)

            username = 'Logged In'
            # Check sidebar navigation for the logged-in user's profile link
            profile_selectors = ['a:has-text("Profile")', 'img[alt*="profile picture"]', 'a[href*="/"]:has(img)']
            for sel in profile_selectors:
                try:
                    loc = page.locator(sel).first
                    if loc.count() > 0:
                        if sel.startswith('img'):
                            loc = loc.locator('xpath=ancestor::a[1]')
                        h = loc.get_attribute('href') or ''
                        m = re.search(r'^/([A-Za-z0-9_.]+)/$', h)
                        if m and m.group(1).lower() not in ['explore', 'reels', 'direct', 'stories', 'accounts']:
                            self.logged_in_username = m.group(1).lower()
                            username = m.group(1)
                            break
                except Exception:
                    pass

            if username == 'Logged In':
                try:
                    alt_text = page.locator('img[data-testid="user-avatar"]').get_attribute('alt')
                    if alt_text:
                        if alt_text.endswith("'s profile picture"):
                            username = alt_text.replace("'s profile picture", "")
                        else:
                            username = alt_text
                        self.logged_in_username = username.strip().lstrip('@').lower()
                except Exception:
                    pass

            return True, username
        finally:
            if created_new or len(self._context.pages) > 1:
                try:
                    page.close()
                except Exception:
                    pass

    def _get_or_create_page(self) -> Page:
        """Safely get a usable page: try new_page first, fall back to reusing existing."""
        try:
            page = self._context.new_page()
        except Exception:
            if self._context.pages:
                page = self._context.pages[-1]
            else:
                raise RuntimeError("Cannot create or find any browser page")
        try:
            page.on("request", self._capture_api_request)
            page.on("response", self._capture_api_response)
        except Exception:
            pass
        return page

    def _capture_api_request(self, request) -> None:
        """Capture live GraphQL doc_id mappings so rotated queries self-heal automatically."""
        url = (getattr(request, "url", "") or "").lower()
        if "instagram.com/api/graphql" not in url or getattr(request, "method", "") != "POST":
            return
        try:
            post_data = request.post_data or ""
            if "doc_id=" not in post_data or "fb_api_req_friendly_name=" not in post_data:
                return
            parsed = urllib.parse.parse_qs(post_data)
            friendly = (parsed.get("fb_api_req_friendly_name") or [""])[0]
            doc_id = (parsed.get("doc_id") or [""])[0]
            if friendly and doc_id:
                self._discovered_doc_ids[friendly] = doc_id
                if self._api_client is not None:
                    self._api_client.update_doc_ids({friendly: doc_id})
        except Exception:
            pass

    def _capture_api_response(self, response) -> None:
        """Keep Instagram JSON API/GraphQL responses available for post/profile parsing."""
        url = (getattr(response, "url", "") or "").lower()
        if "instagram.com" not in url or not any(token in url for token in ("graphql", "api/v1", "web_profile_info", "feed/user")):
            return
        try:
            req = getattr(response, "request", None)
            if req is not None:
                friendly = (req.headers or {}).get("x-fb-friendly-name", "")
                if not friendly and req.post_data:
                    friendly = urllib.parse.parse_qs(req.post_data).get("fb_api_req_friendly_name", [""])[0]
                if friendly in _IGNORED_GRAPHQL_QUERIES:
                    return
            payload = response.json()
            if isinstance(payload, (dict, list)):
                if isinstance(payload, dict):
                    data = payload.get("data") or {}
                    if isinstance(data, dict) and (
                        "xdt_api__v1__feed__timeline__connection" in data
                        or "xdt_injected_reels_units" in data
                    ):
                        return
                self._response_payloads.append(payload)
                if len(self._response_payloads) > 200:
                    self._response_payloads = self._response_payloads[-120:]
        except Exception:
            pass

    def _make_browser_fetcher(self) -> Callable[[str, str, dict[str, str], Optional[str]], tuple[int, str]]:
        """Build a synchronous browser-context fetch bridge for TLS-sensitive fallback requests."""
        def _fetcher(path: str, method: str, headers: dict[str, str], body: Optional[str]) -> tuple[int, str]:
            page = self._ensure_api_page()
            clean_headers = {
                k: v for k, v in headers.items()
                if k.lower() not in (
                    "user-agent", "origin", "referer", "cookie", "content-length",
                    "host", "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site",
                )
            }
            res = page.evaluate(
                """async ({path, method, headers, body}) => {
                    const opts = { method, headers, credentials: 'include' };
                    if (body !== null && body !== undefined && method !== 'GET') {
                        opts.body = body;
                    }
                    const r = await fetch(path, opts);
                    return { status: r.status, text: await r.text() };
                }""",
                {"path": path, "method": method, "headers": clean_headers, "body": body},
            )
            return int(res.get("status") or 0), str(res.get("text") or "")

        return _fetcher

    def _ensure_api_page(self) -> Page:
        """Keep one lightweight Instagram page available for token extraction and fetch fallback."""
        if self._api_page is not None:
            try:
                if not self._api_page.is_closed() and "instagram.com" in (self._api_page.url or ""):
                    return self._api_page
            except Exception:
                self._api_page = None
        if not self._context:
            raise RuntimeError("Context not launched")
        page = self._get_or_create_page()
        page.goto(
            "https://www.instagram.com/",
            wait_until="domcontentloaded",
            timeout=self.config.get("timing", {}).get("page_load_timeout", 30000),
        )
        page.wait_for_timeout(1200)
        self._api_page = page
        return page

    def _init_api_client_from_page(self, page: Page) -> InstagramWebAPIClient:
        """Initialize or refresh the reverse-engineered API client from live browser state."""
        cookies = self._context.cookies("https://www.instagram.com") if self._context else []
        user_agents = self.config.get("browser", {}).get("user_agents") or []
        ua = user_agents[0] if user_agents else None
        if self._api_client is None:
            self._api_client = InstagramWebAPIClient(
                cookies=cookies,
                **({"user_agent": ua} if ua else {}),
                doc_ids=self._discovered_doc_ids,
                browser_fetch=self._make_browser_fetcher(),
            )
        else:
            self._api_client.load_cookies(cookies)
            self._api_client.update_doc_ids(self._discovered_doc_ids)
            self._api_client.set_browser_fetcher(self._make_browser_fetcher())
        try:
            self._api_client.extract_tokens_from_html(page.content())
        except Exception:
            pass
        return self._api_client

    def _ensure_api_client(self) -> InstagramWebAPIClient:
        """Ensure an authenticated, token-populated InstagramWebAPIClient is ready."""
        if self._api_client is not None and self._api_client.fb_dtsg and self._api_client.lsd:
            cookies = self._context.cookies("https://www.instagram.com") if self._context else []
            self._api_client.load_cookies(cookies)
            self._api_client.update_doc_ids(self._discovered_doc_ids)
            return self._api_client
        page = self._ensure_api_page()
        return self._init_api_client_from_page(page)

    def open_login_page(self) -> Page:
        """Open and return the login page."""
        if not self._context:
            raise RuntimeError("Context not launched")

        page = None
        if self._context.pages:
            page = self._context.pages[0]
        else:
            page = self._context.new_page()

        page.goto('https://www.instagram.com/accounts/login/', wait_until='domcontentloaded')
        return page

    def wait_for_login(self, page: Page, check_interval: float = 2.0) -> str:
        """Release the browser lock when a user closes the sign-in window."""
        self._log("Waiting for login...")
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if page.is_closed():
                raise RuntimeError("Instagram sign-in window closed.")
            time.sleep(check_interval)

            try:
                url = page.url
                cookies = self._context.cookies('https://www.instagram.com')
                session_cookie = next((c for c in cookies if c['name'] == 'sessionid' and c['value']), None)

                if '/login/' not in url and 'instagram.com' in url and session_cookie:
                    self._log("Login detected!")
                    auth_path = os.path.join(self.session_dir, 'auth.json')
                    self._context.storage_state(path=auth_path)

                    username = 'Logged In'
                    try:
                        alt_text = page.locator('img[data-testid="user-avatar"]').get_attribute('alt')
                        if alt_text:
                            if alt_text.endswith("'s profile picture"):
                                username = alt_text.replace("'s profile picture", "")
                            else:
                                username = alt_text
                    except Exception:
                        pass

                    try:
                        page.close()
                    except Exception:
                        pass

                    return username
            except PlaywrightError as e:
                self._log(f"Error checking login state: {e}")
        raise RuntimeError("Instagram sign-in timed out.")

    def _parse_kmb(self, text: str) -> Optional[int]:
        """Parse abbreviated numbers like 1.5M, 10K, 12,345."""
        if not text:
            return None

        text = text.strip().replace(',', '')
        match = re.search(r'([\d.]+)\s*([KkMmBb])?', text)
        if not match:
            return None

        num_str = match.group(1)
        suffix = match.group(2)

        try:
            num = float(num_str)
            if suffix:
                suffix = suffix.upper()
                if suffix == 'K':
                    num *= 1000
                elif suffix == 'M':
                    num *= 1000000
                elif suffix == 'B':
                    num *= 1000000000
            return int(num)
        except ValueError:
            return None

    def _is_valid_author(self, name: Optional[str]) -> bool:
        """Check if candidate username is valid and not the logged-in user or system word."""
        if not name or not isinstance(name, str):
            return False
        clean = name.strip().lstrip('@').lower()
        if not clean:
            return False
        if self.logged_in_username and clean == self.logged_in_username.lower():
            return False
        system_words = {
            'instagram', 'threads', 'explore', 'direct', 'reels', 'stories',
            'accounts', 'about', 'help', 'privacy', 'terms', 'home', 'settings',
            'legal', 'press', 'jobs', 'developer', 'api', 'contact', 'logged in'
        }
        if clean in system_words:
            return False

        # Instagram usernames only contain a-z, 0-9, _, and .
        return bool(re.match(r'^[a-z0-9_.]+$', clean))

    def _extract_username(self, page: Page, meta_desc: Optional[str] = None, media_obj: Optional[dict] = None) -> Optional[str]:
        """Robust multi-source username extractor that never returns the logged-in user."""
        # 1. Check media_obj from JSON
        if media_obj:
            owner = media_obj.get('owner')
            if isinstance(owner, dict) and self._is_valid_author(owner.get('username')):
                return owner['username']
            user = media_obj.get('user')
            if isinstance(user, dict) and self._is_valid_author(user.get('username')):
                return user['username']

        # 2. Check meta og:description: "13 likes, 0 comments - username on September 6, 2026: ..."
        if meta_desc:
            m = re.search(r'-\s*(?:@?([A-Za-z0-9_.]+))\s+on\s+', meta_desc)
            if m and self._is_valid_author(m.group(1)):
                return m.group(1)

        # 3. Check meta og:title
        try:
            title_content = page.locator('meta[property="og:title"]').get_attribute('content')
            if title_content:
                m = re.search(r'@([A-Za-z0-9_.]+)', title_content)
                if m and self._is_valid_author(m.group(1)):
                    return m.group(1)
                m = re.search(r'^([^:\n\r]+?)\s+on\s+Instagram', title_content)
                if m and self._is_valid_author(m.group(1)):
                    return m.group(1).strip()
        except Exception:
            pass

        # 4. Check DOM author links STRICTLY inside post containers (never search sidebar/nav)
        try:
            post_header_locators = [
                'article header a[href^="/"]',
                'div[role="main"] header a[href^="/"]',
                'div[role="dialog"] header a[href^="/"]',
                'main header a[href^="/"]'
            ]
            for sel in post_header_locators:
                links = page.locator(sel).all()
                for a in links:
                    href = a.get_attribute('href') or ''
                    m = re.search(r'^/([A-Za-z0-9_.]+)/(?:reels/)?$', href)
                    if m and self._is_valid_author(m.group(1)):
                        return m.group(1)
        except Exception:
            pass

        # 5. Generic fallback for profile pic or username links (Crucial for Reels viewer)
        try:
            # Profile picture links
            for a in page.locator('a:has(img[alt*="profile picture"])').all():
                href = a.get_attribute('href') or ''
                m = re.search(r'^/([A-Za-z0-9_.]+)/(?:reels/)?$', href)
                if m and self._is_valid_author(m.group(1)):
                    return m.group(1)
            # General links where href matches inner text
            for a in page.locator('a[href^="/"]').all():
                href = a.get_attribute('href') or ''
                m = re.search(r'^/([A-Za-z0-9_.]+)/(?:reels/)?$', href)
                if m:
                    candidate = m.group(1)
                    if self._is_valid_author(candidate):
                        text = a.inner_text().strip()
                        # Allow matches like "@username" or "username"
                        if candidate.lower() in text.lower().replace('@', ''):
                            return candidate
        except Exception:
            pass

        return None

    def _extract_reposts(self, page: Page, media_obj: Optional[dict] = None) -> Optional[int]:
        """Extract reposts count from DOM or JSON (never confusing Shares/Sends with Reposts)."""
        if media_obj:
            for k in ['repost_count', 'media_repost_count']:
                if k in media_obj and media_obj[k] is not None:
                    return media_obj[k]
            if 'media_repost_count' in media_obj and media_obj['media_repost_count'] is None and not media_obj.get('share_count_disabled'):
                return 0

        try:
            repost_svg = page.locator('svg[aria-label="Repost"]').first
            if repost_svg.count() > 0:
                # 1. Try following-sibling button
                try:
                    btn = repost_svg.locator('xpath=ancestor::*[@role="button"][1]')
                    if btn.count() > 0:
                        nxt = btn.locator('xpath=following-sibling::*[1]')
                        if nxt.count() > 0:
                            val = self._parse_kmb(nxt.inner_text().strip())
                            if val is not None:
                                return val
                except Exception:
                    pass

                # 2. Try parent text
                p2 = repost_svg.locator('xpath=../..')
                if p2.count() > 0:
                    val = self._parse_kmb(p2.inner_text().strip())
                    if val is not None:
                        return val
        except Exception:
            pass

        return None

    def _extract_followers_from_profile(self, username: str, page: Page) -> Optional[int]:
        """Extract followers count from a user's profile page. Uses caching."""
        if not username:
            return None

        # Return cached value if available
        if username in self._followers_cache:
            return self._followers_cache[username]

        try:
            # If the page is already on this user's profile, use it; otherwise navigate
            current_url = page.url or ''
            if f'instagram.com/{username}' not in current_url:
                page.goto(f'https://www.instagram.com/{username}/', wait_until='domcontentloaded', timeout=12000)
                page.wait_for_timeout(1000)

            # Layer 1: Exact user object in captured API payloads or embedded JSON scripts
            for payload in reversed(self._response_payloads):
                for obj in self._walk_dicts(payload):
                    u = obj.get('username')
                    if u and str(u).lower() == username.lower() and ('follower_count' in obj or 'edge_followed_by' in obj):
                        val = obj.get('follower_count')
                        if val is None and isinstance(obj.get('edge_followed_by'), dict):
                            val = obj['edge_followed_by'].get('count')
                        if val is not None:
                            self._followers_cache[username] = int(val)
                            return int(val)

            try:
                scripts = page.locator('script[type="application/json"]').all()
                for script in scripts:
                    try:
                        text = script.inner_text()
                        if not text or 'follower' not in text.lower():
                            continue
                        data = json.loads(text)
                        for obj in self._walk_dicts(data):
                            u = obj.get('username')
                            if u and str(u).lower() == username.lower() and ('follower_count' in obj or 'edge_followed_by' in obj):
                                val = obj.get('follower_count')
                                if val is None and isinstance(obj.get('edge_followed_by'), dict):
                                    val = obj['edge_followed_by'].get('count')
                                if val is not None:
                                    self._followers_cache[username] = int(val)
                                    return int(val)
                    except (json.JSONDecodeError, Exception):
                        continue
            except Exception:
                pass

            # Layer 2: DOM - Exact number from title attribute
            try:
                # Instagram profile: <a href="#">... <span title="9,532,435">9.5M</span> ... followers</a>
                fol_span = page.locator('a:has-text("followers") span[title], span:has-text("followers") span[title]').first
                if fol_span.count() > 0:
                    title_val = fol_span.get_attribute('title')
                    if title_val:
                        val = self._parse_kmb(title_val)
                        if val is not None:
                            self._followers_cache[username] = val
                            return val

                # Fallback to the text of the element containing followers (e.g., 9.5M)
                fol_a = page.locator('a:has-text("followers")').first
                if fol_a.count() == 0:
                    fol_a = page.locator('span:has-text("followers")').first

                if fol_a.count() > 0:
                    text = fol_a.inner_text().strip()
                    m = re.search(r'([\d,.]+[KkMmBb]?)\s*followers', text, re.IGNORECASE)
                    if m:
                        val = self._parse_kmb(m.group(1))
                        if val is not None:
                            self._followers_cache[username] = val
                            return val
            except Exception:
                pass

            # Layer 3: Meta description (WARNING: IG often rounds these, e.g. 9.5M -> 10M)
            try:
                meta = page.locator('meta[property="og:description"]').get_attribute('content')
                if meta:
                    m = re.search(r'([\d,.]+[KkMmBb]?)\s+[Ff]ollowers', meta)
                    if m:
                        val = self._parse_kmb(m.group(1))
                        if val is not None:
                            self._followers_cache[username] = val
                            return val
            except Exception:
                pass

        except Exception as e:
            self._log(f"Could not extract followers for @{username}: {e}")

        self._followers_cache[username] = None
        return None

    def _recursive_follower_search(self, obj: Any, max_depth: int = 15) -> Optional[int]:
        """Recursively search JSON for follower count keys."""
        if max_depth <= 0:
            return None
        if isinstance(obj, dict):
            # edge_followed_by.count (older format)
            efb = obj.get('edge_followed_by')
            if isinstance(efb, dict) and 'count' in efb:
                return efb['count']
            # follower_count (newer format)
            fc = obj.get('follower_count')
            if fc is not None and isinstance(fc, (int, float)):
                return int(fc)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    r = self._recursive_follower_search(v, max_depth - 1)
                    if r is not None:
                        return r
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    r = self._recursive_follower_search(item, max_depth - 1)
                    if r is not None:
                        return r
        return None

    def _walk_dicts(self, obj: Any, max_depth: int = 18):
        if max_depth <= 0:
            return
        if isinstance(obj, dict):
            yield obj
            for value in obj.values():
                if isinstance(value, (dict, list)):
                    yield from self._walk_dicts(value, max_depth - 1)
        elif isinstance(obj, list):
            for value in obj:
                if isinstance(value, (dict, list)):
                    yield from self._walk_dicts(value, max_depth - 1)

    def _media_from_page(self, page: Page, shortcode: str) -> dict:
        """Find the media object for one shortcode in Instagram's embedded JSON."""
        for data in reversed(self._response_payloads):
            for obj in self._walk_dicts(data):
                if (obj.get("shortcode") == shortcode or obj.get("code") == shortcode) and (
                    "taken_at" in obj or "taken_at_timestamp" in obj or "like_count" in obj
                ):
                    return obj
        for script in page.locator('script[type="application/json"]').all():
            try:
                raw = script.inner_text()
                data = json.loads(raw) if raw else None
            except Exception:
                continue
            for obj in self._walk_dicts(data):
                if (obj.get("shortcode") == shortcode or obj.get("code") == shortcode) and (
                    "taken_at" in obj or "taken_at_timestamp" in obj or "like_count" in obj
                ):
                    return obj
        return {}

    def _profile_details(self, page: Page, username: str) -> dict:
        details = {"username": username, "full_name": username, "followers": None, "is_private": False, "user_id": None}
        payloads = list(reversed(self._response_payloads))
        for script in page.locator('script[type="application/json"]').all():
            try:
                raw = script.inner_text()
                data = json.loads(raw) if raw else None
            except Exception:
                continue
            if data is not None:
                payloads.append(data)
        for data in payloads:
            for obj in self._walk_dicts(data):
                u = obj.get("username")
                if u and str(u).lower() == username.lower() and ("follower_count" in obj or "edge_followed_by" in obj):
                    details["full_name"] = obj.get("full_name") or username
                    fc = obj.get("follower_count")
                    if fc is None and isinstance(obj.get("edge_followed_by"), dict):
                        fc = obj["edge_followed_by"].get("count")
                    details["followers"] = int(fc) if fc is not None else self._recursive_follower_search(obj)
                    details["is_private"] = bool(obj.get("is_private"))
                    uid = obj.get("pk") or obj.get("id")
                    if uid:
                        details["user_id"] = str(uid)
                    if obj.get("media_count") is not None:
                        details["media_count"] = obj.get("media_count")
                    return details
        try:
            meta = page.locator('meta[property="og:title"]').get_attribute("content") or ""
            if meta:
                details["full_name"] = re.sub(r"\s*\(@[^)]*\).*", "", meta).replace(" • Instagram photos and videos", "").strip() or username
        except Exception:
            pass
        details["followers"] = self._extract_followers_from_profile(username, page)
        return details

    def _post_from_detail(self, page: Page, username: str, shortcode: str, pinned_hint: bool = False) -> dict:
        media = self._media_from_page(page, shortcode)
        normalized = normalize_media_item(media, username) if media else None
        if normalized is not None:
            d = normalized.to_dict()
            d["pinned"] = pinned_hint or d["pinned"]
            d["publish_datetime"] = (
                datetime.fromtimestamp(d["publish_timestamp"], timezone.utc).isoformat()
                if d.get("publish_timestamp") else None
            )
            return d

        caption = ""
        try:
            time_el = page.locator("article time[datetime], time[datetime]").first
            iso = time_el.get_attribute("datetime") if time_el.count() else None
        except Exception:
            iso = None
        if not caption:
            try:
                desc = page.locator('meta[property="og:description"]').get_attribute("content") or ""
                # OG descriptions include counts and author before the actual caption.
                m = re.search(r"on [^:]+:\s*(.*)$", desc, re.S)
                if m:
                    caption = m.group(1).strip()
            except Exception:
                pass
        extracted, _ = self._extract_from_json(page)
        post_type = "Reel" if "/reel/" in (page.url or "") or "/reels/" in (page.url or "") else "Post"
        return {
            "shortcode": shortcode,
            "post_url": f"https://www.instagram.com/p/{shortcode}/",
            "publish_datetime": iso,
            "caption": caption,
            "tagged_usernames": [],
            "likes": extracted.get("likes") if extracted else None,
            "comments": extracted.get("comments") if extracted else None,
            "views": extracted.get("views") if extracted else None,
            "reposts": extracted.get("reposts") if extracted else None,
            "post_type": post_type,
            "pinned": pinned_hint,
        }

    def _api_media_item(self, item: dict, username: str, user_id: Optional[str] = None) -> Optional[dict]:
        """Normalize a raw Instagram GraphQL or REST media payload into a post dict."""
        media = normalize_media_item(item, username, target_user_id=user_id)
        return media.to_dict() if media is not None else None

    def _sleep_interruptible(self, seconds: float, should_stop: Optional[Callable[[], bool]]) -> bool:
        """Sleep up to `seconds` while returning True immediately if pause/stop was requested."""
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if should_stop and should_stop():
                return True
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))
        return bool(should_stop and should_stop())

    def _refresh_doc_ids_from_profile(self, username: str) -> None:
        """Navigate once via Playwright to capture fresh GraphQL doc_ids when Meta rotates them."""
        if not self._context:
            return
        page = self._get_or_create_page()
        try:
            timeout = self.config.get("timing", {}).get("page_load_timeout", 30000)
            page.goto(f"https://www.instagram.com/{username}/", wait_until="domcontentloaded", timeout=timeout)
            page.wait_for_timeout(1500)
            content = page.content()
            if (
                "Sorry, this page isn't available" in content
                or "PolarisErrorRoot" in content
                or "This profile is private" in content
                or "This account is private" in content
            ):
                return
            self._init_api_client_from_page(page)
            page.goto(f"https://www.instagram.com/{username}/reels/", wait_until="domcontentloaded", timeout=timeout)
            page.wait_for_timeout(1500)
        except Exception:
            pass
        finally:
            if len(self._context.pages) > 1:
                try:
                    page.close()
                except Exception:
                    pass

    def _inspect_profile_via_browser(self, username: str) -> dict:
        """Fallback profile status & metadata lookup via Playwright for empty, private, or missing accounts."""
        page = self._get_or_create_page()
        timeout = self.config.get("timing", {}).get("page_load_timeout", 30000)
        try:
            self._response_payloads.clear()
            resp = page.goto(f"https://www.instagram.com/{username}/", wait_until="domcontentloaded", timeout=timeout)
            page.wait_for_timeout(1800)
            if resp and resp.status in (404, 410):
                return {"status": "FAILED - Account Not Found", "error": f"HTTP {resp.status}"}
            if "/accounts/login" in (page.url or ""):
                return {"status": "FAILED - Login Expired", "error": "Instagram session expired"}
            content = page.content()
            if (
                "Sorry, this page isn't available" in content
                or "Sorry, this page isn&#039;t available" in content
                or "PolarisErrorRoot" in content
            ):
                return {"status": "FAILED - Account Not Found", "error": "Account not found or unavailable"}
            if "This Account is Private" in content or "This account is private" in content or "This profile is private" in content:
                profile = self._profile_details(page, username)
                return {"status": "FAILED - Private Account", "error": "Account is private", "profile": profile}
            if "Try again later" in content or "Please wait a few minutes" in content:
                return {"status": "RATE_LIMITED", "error": "Rate limit message on profile page"}
            profile = self._profile_details(page, username)
            if profile.get("is_private"):
                return {"status": "FAILED - Private Account", "error": "Account is private", "profile": profile}
            return {"status": "SUCCESS", "profile": profile}
        finally:
            if self._context and len(self._context.pages) > 1:
                try:
                    page.close()
                except Exception:
                    pass

    def scan_profile(self, username: str, start_date: str, end_date: str,
                     min_delay: float = 1.8, max_delay: float = 3.5,
                     should_stop: Optional[Callable[[], bool]] = None,
                     already_seen: Optional[Set[str]] = None,
                     old_nonpinned_start: int = 0, max_posts: int = 500) -> dict:
        """Scan profile Posts and Reels via reverse-engineered GraphQL/REST APIs, retaining posts in the date window."""
        if not self._context:
            return {"status": "FAILED - Not Initialized", "posts": [], "posts_scanned": 0}
        username = username.lstrip("@").lower()
        start_d, end_d = date.fromisoformat(start_date), date.fromisoformat(end_date)
        start_ts = int(datetime.combine(start_d, datetime.min.time(), timezone.utc).timestamp())
        end_ts = int(datetime.combine(end_d, datetime.max.time(), timezone.utc).timestamp())

        result = {
            "username": username,
            "full_name": username,
            "followers": None,
            "posts": [],
            "posts_scanned": 0,
            "status": "SUCCESS",
            "error": "",
        }
        cache_dir = os.path.join(self.session_dir, "scan_cache")
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{username}.json")
        cached = {"cache_version": 0, "posts": [], "profile": {}, "coverage_start": "9999-12-31", "coverage_end": "0001-01-01"}
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                loaded_cache = json.load(f)
                if isinstance(loaded_cache, dict):
                    cached.update(loaded_cache)
        except (OSError, ValueError):
            pass

        is_v2_cache = cached.get("cache_version") == CACHE_VERSION
        cached_posts = (
            {p["shortcode"]: p for p in cached.get("posts", []) if isinstance(p, dict) and p.get("shortcode")}
            if is_v2_cache else {}
        )
        if is_v2_cache and cached.get("profile"):
            result.update(cached["profile"])

        # Consult v2 cache only when the requested date window is genuinely covered
        if (
            is_v2_cache
            and (cached_posts or (cached.get("profile") or {}).get("media_count") == 0)
            and start_date >= cached.get("coverage_start", "9999-12-31")
            and end_date <= cached.get("coverage_end", "0001-01-01")
        ):
            selected = [p for p in cached_posts.values() if p.get("publish_date") and start_date <= p["publish_date"] <= end_date]
            selected.sort(key=lambda p: p.get("publish_timestamp", 0), reverse=True)
            result.update(posts=selected, posts_scanned=len(selected), cache_hit=True, seen_shortcodes=list(cached_posts))
            self._log(f"@{username}: loaded {len(selected)} date-range posts from v2 cache")
            return result

        rate_limit_sleep = float(self.config.get("timing", {}).get("rate_limit_sleep", 120))
        polite_lo = max(0.15, min(min_delay, max_delay) * 0.25)
        polite_hi = max(0.35, min(max(min_delay, max_delay) * 0.45, 1.4))

        posts_by_code: Dict[str, dict] = {}
        seen: Set[str] = set()
        user_id: Optional[str] = None
        old_nonpinned = 0
        reached_start_date = False
        oldest_nonpinned_date: Optional[str] = None
        paused = False
        doc_refreshed = False

        try:
            api = self._ensure_api_client()
            self._log(f"@{username}: fetching posts via GraphQL API...")

            # 1. Paginate Posts grid via PolarisProfilePostsQuery -> PolarisProfilePostsTabContentQuery_connection
            cursor: Optional[str] = None
            has_next = True
            while has_next:
                if should_stop and should_stop():
                    paused = True
                    break
                try:
                    nodes, page_info = api.get_profile_posts_page(username, after=cursor, count=24)
                except InstagramAPIError as err:
                    if err.kind == "login_expired":
                        result.update(status="FAILED - Login Expired", error=str(err))
                        return result
                    if err.kind == "rate_limit":
                        self._log(f"Instagram rate limit on @{username}; waiting {int(rate_limit_sleep)}s...")
                        if self._sleep_interruptible(rate_limit_sleep, should_stop):
                            paused = True
                            break
                        continue
                    if err.kind == "graphql_error" and not doc_refreshed:
                        if "1357005" in str(err) or "field_exception" in str(err):
                            nodes, page_info = [], {}
                        else:
                            doc_refreshed = True
                            self._log(f"@{username}: refreshing GraphQL doc_id / checking account status...")
                            self._refresh_doc_ids_from_profile(username)
                            api = self._ensure_api_client()
                            try:
                                nodes, page_info = api.get_profile_posts_page(username, after=cursor, count=24)
                            except InstagramAPIError:
                                nodes, page_info = [], {}
                    else:
                        raise

                if not nodes:
                    if cursor is None:
                        has_next = False
                    break

                if not user_id:
                    user_id = api.extract_user_id_from_nodes(nodes, username)

                hit_cap = False
                hit_cutoff = False
                for raw_node in nodes:
                    post = self._api_media_item(raw_node, username, user_id=user_id)
                    if not post:
                        continue
                    code = post["shortcode"]
                    if code in seen:
                        continue
                    seen.add(code)
                    posts_by_code[code] = post
                    cached_posts[code] = post

                    ts = post.get("publish_timestamp", 0)
                    pub_date = post.get("publish_date") or ""
                    if ts:
                        if ts < start_ts:
                            if not post.get("pinned"):
                                old_nonpinned += 1
                                if pub_date and (oldest_nonpinned_date is None or pub_date < oldest_nonpinned_date):
                                    oldest_nonpinned_date = pub_date
                                if old_nonpinned >= 6:
                                    reached_start_date = True
                                    hit_cutoff = True
                                    break
                        else:
                            if not post.get("pinned"):
                                old_nonpinned = 0
                                if pub_date and (oldest_nonpinned_date is None or pub_date < oldest_nonpinned_date):
                                    oldest_nonpinned_date = pub_date

                    if len(seen) >= max_posts:
                        result["error"] = f"Stopped at configured Max Posts cap ({max_posts})"
                        self._log(f"@{username}: reached Max Posts cap ({max_posts})")
                        hit_cap = True
                        break

                if len(seen) and len(seen) % 48 == 0:
                    in_win = sum(1 for p in posts_by_code.values() if p.get("publish_date") and start_date <= p["publish_date"] <= end_date)
                    self._log(f"@{username}: fetched {len(seen)} posts via API; {in_win} in date range")

                if hit_cap or hit_cutoff:
                    break
                has_next = bool(page_info.get("has_next_page") and page_info.get("end_cursor"))
                cursor = page_info.get("end_cursor")
                if not has_next:
                    reached_start_date = True
                    break
                if self._sleep_interruptible(random.uniform(polite_lo, polite_hi), should_stop):
                    paused = True
                    break

            if paused:
                in_win_posts = [p for p in posts_by_code.values() if p.get("publish_date") and start_date <= p["publish_date"] <= end_date]
                result.update(
                    status="PAUSED",
                    posts=in_win_posts,
                    posts_scanned=len(in_win_posts),
                    seen_shortcodes=list(seen),
                    old_nonpinned_count=old_nonpinned,
                )
                return result

            # 2. Fetch exact profile metadata (or inspect empty/private/missing account via browser)
            profile_dict: Optional[dict] = None
            if user_id:
                try:
                    prof = api.get_profile_by_id(user_id, username_hint=username)
                    if prof is not None:
                        profile_dict = prof.to_dict()
                except InstagramAPIError as err:
                    if err.kind == "login_expired":
                        result.update(status="FAILED - Login Expired", error=str(err))
                        return result
                    self._log(f"@{username}: profile GraphQL warning: {err}")

            if profile_dict is None:
                inspected = self._inspect_profile_via_browser(username)
                if inspected.get("status") == "RATE_LIMITED":
                    self._log(f"Instagram rate limit while checking @{username}; waiting {int(rate_limit_sleep)}s")
                    if self._sleep_interruptible(rate_limit_sleep, should_stop):
                        result.update(status="PAUSED", seen_shortcodes=list(seen), old_nonpinned_count=old_nonpinned)
                        return result
                    inspected = self._inspect_profile_via_browser(username)
                if inspected.get("status", "").startswith("FAILED"):
                    if inspected.get("profile"):
                        result.update({k: v for k, v in inspected["profile"].items() if v is not None})
                    result.update(status=inspected["status"], error=inspected.get("error", ""))
                    return result
                profile_dict = inspected.get("profile") or {"username": username, "full_name": username, "followers": None}
                if not user_id and profile_dict.get("user_id"):
                    user_id = str(profile_dict["user_id"])

            result.update({k: v for k, v in profile_dict.items() if k in ("username", "full_name", "followers", "is_private", "media_count", "user_id")})
            cached["profile"] = {
                "username": username,
                "full_name": result.get("full_name") or username,
                "followers": result.get("followers"),
                "media_count": profile_dict.get("media_count"),
            }
            if profile_dict.get("is_private"):
                result.update(status="FAILED - Private Account", error="Account is private")
                return result
            if not posts_by_code and profile_dict.get("media_count") == 0:
                reached_start_date = True

            # 3. Fetch Reels tab via GraphQL API to capture exact `play_count` views & Reels-only items
            if user_id and (posts_by_code or profile_dict.get("media_count") != 0):
                self._log(f"@{username}: fetching Reels play counts via GraphQL API...")
                reels_cursor: Optional[str] = None
                reels_has_next = True
                reels_seen: Set[str] = set()
                old_reels = 0
                reels_limit = max(max_posts, 250)

                while reels_has_next and len(reels_seen) < reels_limit:
                    if should_stop and should_stop():
                        paused = True
                        break
                    try:
                        reel_items, r_page_info = api.get_profile_reels_page(
                            user_id, after=reels_cursor, page_size=12, username_hint=username
                        )
                    except InstagramAPIError as err:
                        if err.kind == "login_expired":
                            result.update(status="FAILED - Login Expired", error=str(err))
                            return result
                        if err.kind == "rate_limit":
                            self._log(f"Instagram rate limit on @{username} reels; waiting {int(rate_limit_sleep)}s...")
                            if self._sleep_interruptible(rate_limit_sleep, should_stop):
                                paused = True
                                break
                            continue
                        self._log(f"@{username}: reels GraphQL error: {err}")
                        break

                    if not reel_items:
                        break

                    stop_reels = False
                    for r_item in reel_items:
                        if is_ad_or_injected(r_item):
                            continue
                        if (r_item.get("user") or r_item.get("owner") or r_item.get("coauthor_producers")) and not item_belongs_to_user(r_item, username):
                            continue
                        r_code = r_item.get("code") or r_item.get("shortcode")
                        if not r_code or r_code in reels_seen:
                            continue
                        reels_seen.add(r_code)
                        r_norm = self._api_media_item(r_item, username, user_id=user_id)
                        if not r_norm:
                            continue

                        if r_code in posts_by_code:
                            existing = posts_by_code[r_code]
                            if r_norm.get("views") is not None:
                                existing["views"] = r_norm["views"]
                            if existing.get("likes") is None and r_norm.get("likes") is not None and not existing.get("likes_hidden"):
                                existing["likes"] = r_norm["likes"]
                            if existing.get("comments") is None and r_norm.get("comments") is not None:
                                existing["comments"] = r_norm["comments"]
                            cached_posts[r_code] = existing
                            item_ts = existing.get("publish_timestamp", 0)
                            is_reel_pinned = existing.get("pinned", False) or r_norm.get("pinned", False)
                        else:
                            # Reels-only item (not in main Posts grid): estimate timestamp from snowflake PK
                            pk = r_norm.get("pk")
                            est_ts = estimate_timestamp_from_pk(pk)
                            item_ts = est_ts
                            is_reel_pinned = r_norm.get("pinned", False)
                            if pk and est_ts and (start_ts - 2 * 86400) <= est_ts <= (end_ts + 2 * 86400):
                                try:
                                    detail = api.get_media_info(str(pk))
                                    if detail:
                                        full_norm = self._api_media_item(detail, username, user_id=user_id)
                                        if full_norm:
                                            if full_norm.get("views") is None and r_norm.get("views") is not None:
                                                full_norm["views"] = r_norm["views"]
                                            posts_by_code[r_code] = full_norm
                                            cached_posts[r_code] = full_norm
                                            seen.add(r_code)
                                            item_ts = full_norm.get("publish_timestamp", est_ts)
                                except InstagramAPIError:
                                    pass

                        if item_ts and item_ts < (start_ts - 3 * 86400) and not is_reel_pinned:
                            old_reels += 1
                            if old_reels >= 8:
                                stop_reels = True
                                break
                        elif not is_reel_pinned:
                            old_reels = 0

                    if stop_reels:
                        break
                    reels_has_next = bool(r_page_info.get("has_next_page") and r_page_info.get("end_cursor"))
                    reels_cursor = r_page_info.get("end_cursor")
                    if not reels_has_next:
                        break
                    if self._sleep_interruptible(random.uniform(polite_lo, polite_hi), should_stop):
                        paused = True
                        break

            if paused:
                in_win_posts = [p for p in posts_by_code.values() if p.get("publish_date") and start_date <= p["publish_date"] <= end_date]
                result.update(
                    status="PAUSED",
                    posts=in_win_posts,
                    posts_scanned=len(in_win_posts),
                    seen_shortcodes=list(seen),
                    old_nonpinned_count=old_nonpinned,
                )
                return result

            # 4. Backfill any in-range Reel/Video still missing views via /api/v1/media/{pk}/info/
            missing_views = [
                p for p in posts_by_code.values()
                if p.get("publish_date") and start_date <= p["publish_date"] <= end_date
                and p.get("post_type") in ("Reel", "Video")
                and p.get("views") is None
                and p.get("pk")
            ]
            if missing_views:
                self._log(f"@{username}: resolving {len(missing_views)} remaining video view counts via media info API...")
            for p in missing_views[:60]:
                if should_stop and should_stop():
                    break
                try:
                    detail = api.get_media_info(str(p["pk"]))
                    if detail:
                        dn = self._api_media_item(detail, username, user_id=user_id)
                        if dn:
                            if dn.get("views") is not None:
                                p["views"] = dn["views"]
                            if p.get("reposts") is None and dn.get("reposts") is not None:
                                p["reposts"] = dn["reposts"]
                            cached_posts[p["shortcode"]] = p
                except InstagramAPIError as err:
                    if err.kind == "rate_limit":
                        break
                time.sleep(random.uniform(0.15, 0.35))

            selected = [
                p for p in posts_by_code.values()
                if p.get("publish_date") and start_date <= p["publish_date"] <= end_date
            ]
            selected.sort(key=lambda p: p.get("publish_timestamp", 0), reverse=True)
            result["posts"] = selected
            result["posts_scanned"] = len(selected)

            # 5. Persist v2 cache with accurate coverage bounds (never poisoned by pinned posts or early caps)
            cached["cache_version"] = CACHE_VERSION
            cached["posts"] = list(cached_posts.values())
            if reached_start_date:
                cached["coverage_start"] = min(cached.get("coverage_start", "9999-12-31"), start_date)
                cached["coverage_end"] = max(cached.get("coverage_end", "0001-01-01"), min(end_date, date.today().isoformat()))
            elif oldest_nonpinned_date:
                cached["coverage_start"] = min(cached.get("coverage_start", "9999-12-31"), max(start_date, oldest_nonpinned_date))
                cached["coverage_end"] = max(cached.get("coverage_end", "0001-01-01"), min(end_date, date.today().isoformat()))
            try:
                temp_path = cache_path + ".tmp"
                with open(temp_path, "w", encoding="utf-8") as f:
                    json.dump(cached, f, ensure_ascii=False)
                os.replace(temp_path, cache_path)
            except OSError as e:
                self._log(f"Could not write local post cache: {e}")

            result["seen_shortcodes"] = list(seen)
            result["old_nonpinned_count"] = old_nonpinned
            result["cache_hit"] = False
            reels_in_win = sum(1 for p in selected if p.get("post_type") in ("Reel", "Video"))
            reels_with_views = sum(1 for p in selected if p.get("post_type") in ("Reel", "Video") and p.get("views") is not None)
            self._log(
                f"@{username}: scanned {len(seen)} API posts ({result['posts_scanned']} in date range"
                + (f", {reels_with_views}/{reels_in_win} reels with views" if reels_in_win else "")
                + ")"
            )
            return result
        except Exception as e:
            msg = str(e)
            status = "FAILED - Login Expired" if "login" in msg.lower() else "FAILED - Scan Error"
            self._log(f"@{username}: scan failed: {type(e).__name__}: {msg}")
            result.update(status=status, error=msg)
            return result

    def _get_reel_views_from_profile(self, username: str, shortcode: str, page: Page) -> Optional[int]:
        """Fetch views for a reel from the user's /reels/ grid with deep scrolling and caching."""
        if not username or not shortcode:
            return None

        # Check in-memory cache first
        if username in self._reels_cache and shortcode in self._reels_cache[username]:
            return self._reels_cache[username][shortcode]

        try:
            self._log(f"Fetching Reels grid for @{username} to locate view count for {shortcode}...")
            profile_reels_url = f"https://www.instagram.com/{username}/reels/"
            page.goto(profile_reels_url, wait_until='domcontentloaded', timeout=15000)
            page.wait_for_timeout(1500)

            if username not in self._reels_cache:
                self._reels_cache[username] = {}

            # Helper to harvest all visible reel cards
            def harvest_reels():
                links = page.locator("a[href*='/reel/'], a[href*='/p/']").all()
                for l in links:
                    try:
                        href = l.get_attribute('href') or ''
                        sm = re.search(r'/(?:reel|p)/([A-Za-z0-9_-]+)', href)
                        if sm:
                            sc = sm.group(1)
                            raw_text = l.inner_text().strip()
                            v = self._parse_kmb(raw_text)
                            if v is not None:
                                self._reels_cache[username][sc] = v
                    except Exception:
                        pass

            harvest_reels()

            # If found immediately, return it
            if shortcode in self._reels_cache[username]:
                return self._reels_cache[username][shortcode]

            # Helper for robust deep scrolling
            def deep_scroll(max_scrolls=80):
                prev_count = len(self._reels_cache[username])
                stagnant_count = 0
                for s_idx in range(max_scrolls):
                    page.mouse.wheel(0, 4000)
                    page.wait_for_timeout(1000)

                    # If stagnant, try scrolling up a bit then down to re-trigger lazy load
                    if stagnant_count > 1:
                        page.mouse.wheel(0, -1000)
                        page.wait_for_timeout(500)
                        page.mouse.wheel(0, 4000)
                        page.wait_for_timeout(1500)

                    harvest_reels()
                    if shortcode in self._reels_cache[username]:
                        return True

                    curr_count = len(self._reels_cache[username])
                    if curr_count == prev_count:
                        stagnant_count += 1
                        if stagnant_count >= 4:
                            break
                    else:
                        stagnant_count = 0
                    prev_count = curr_count
                return False

            # Execute deep scroll on /reels/ grid
            if deep_scroll(max_scrolls=80):
                return self._reels_cache[username][shortcode]

            # If still not found on /reels/, check the main Posts grid (some video posts appear only under Posts tab)
            if shortcode not in self._reels_cache[username]:
                self._log(f"Checking main Posts grid for @{username}...")
                page.goto(f"https://www.instagram.com/{username}/", wait_until='domcontentloaded', timeout=12000)
                page.wait_for_timeout(1500)
                harvest_reels()
                if shortcode in self._reels_cache[username]:
                    return self._reels_cache[username][shortcode]

                # Deep scroll on main Posts grid too, just in case
                if deep_scroll(max_scrolls=50):
                    return self._reels_cache[username][shortcode]

        except Exception as e:
            self._log(f"Could not load profile reels for @{username}: {e}")

        return self._reels_cache.get(username, {}).get(shortcode)

    def _recursive_json_search(self, obj: Any, target_keys: Set[str], max_depth: int = 15) -> dict:
        """Recursively search a JSON object for any of the target keys."""
        results = {}
        if max_depth <= 0:
            return results

        if isinstance(obj, dict):
            if any(k in obj for k in target_keys):
                results['__media_obj__'] = obj
                return results

            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    sub_results = self._recursive_json_search(v, target_keys, max_depth - 1)
                    if sub_results:
                        return sub_results
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    sub_results = self._recursive_json_search(item, target_keys, max_depth - 1)
                    if sub_results:
                        return sub_results

        return results

    def _extract_from_json(self, page: Page) -> Tuple[Optional[dict], Optional[dict]]:
        """Layer 1 - Parse embedded JSON blobs. Returns (metrics_dict, media_obj)."""
        selectors = self.config.get('selectors', {})
        json_scripts_selector = selectors.get('json_scripts', 'script[type="application/json"]')
        known_paths = self.config.get('json_paths', [])

        try:
            scripts = page.locator(json_scripts_selector).all()
            target_keys = {'like_count', 'edge_media_preview_like'}

            for script in scripts:
                try:
                    inner_text = script.inner_text()
                    if not inner_text:
                        continue

                    data = json.loads(inner_text)
                    media_obj = self._navigate_json_paths(data, known_paths)

                    if not media_obj:
                        results = self._recursive_json_search(data, target_keys)
                        if '__media_obj__' in results:
                            media_obj = results['__media_obj__']

                    if media_obj:
                        if media_obj.get('like_and_view_counts_disabled'):
                            likes = None
                        else:
                            likes = media_obj.get('like_count')
                            if likes is None:
                                likes = media_obj.get('edge_media_preview_like', {}).get('count')

                        comments = media_obj.get('comment_count')
                        if comments is None:
                            comments = media_obj.get('edge_media_to_parent_comment', {}).get('count')

                        views = (
                            media_obj.get('play_count')
                            if media_obj.get('play_count') is not None else (
                                media_obj.get('ig_play_count')
                                if media_obj.get('ig_play_count') is not None else (
                                    media_obj.get('video_play_count')
                                    if media_obj.get('video_play_count') is not None else (
                                        media_obj.get('video_view_count')
                                        if media_obj.get('video_view_count') is not None else media_obj.get('view_count')
                                    )
                                )
                            )
                        )

                        reposts = media_obj.get('repost_count')
                        if reposts is None:
                            reposts = media_obj.get('media_repost_count')
                        if reposts is None and 'media_repost_count' in media_obj and not media_obj.get('share_count_disabled'):
                            reposts = 0
                        if reposts is None and 'media_repost_count' not in media_obj:
                            reposts = media_obj.get('reshare_count')

                        if likes is not None or comments is not None or views is not None:
                            return {
                                'likes': likes,
                                'comments': comments,
                                'views': views,
                                'reposts': reposts
                            }, media_obj
                except json.JSONDecodeError:
                    continue
                except Exception:
                    pass
        except Exception:
            pass

        return None, None

    def _navigate_json_paths(self, data: Any, paths: list) -> Optional[dict]:
        """Try to navigate known JSON paths to find the media object."""
        for path in paths:
            try:
                obj = data
                parts = path.split('.')
                for part in parts:
                    if isinstance(obj, dict):
                        obj = obj.get(part)
                    elif isinstance(obj, list) and part.isdigit():
                        obj = obj[int(part)]
                    else:
                        obj = None
                        break

                if obj is None:
                    continue

                if isinstance(obj, list) and len(obj) > 0:
                    obj = obj[0]

                if isinstance(obj, dict) and ('like_count' in obj or 'edge_media_preview_like' in obj):
                    return obj
            except Exception:
                continue
        return None

    def _extract_from_meta(self, page: Page) -> Tuple[Optional[dict], Optional[str]]:
        """Layer 2 - Parse OG meta tags. Returns (metrics_dict, meta_desc)."""
        selectors = self.config.get('selectors', {})
        meta_og_desc = selectors.get('meta_og_description', 'meta[property="og:description"]')

        try:
            content = page.locator(meta_og_desc).get_attribute('content')
            if not content:
                return None, None

            regexes = self.config.get('regex', {})
            likes_pattern = regexes.get('meta_likes', r'([\d,]+[KkMmBb]?)\s+likes?')
            comments_pattern = regexes.get('meta_comments', r'([\d,]+[KkMmBb]?)\s+comments?')

            likes = None
            comments = None

            likes_match = re.search(likes_pattern, content)
            if likes_match:
                likes = self._parse_kmb(likes_match.group(1))

            comments_match = re.search(comments_pattern, content)
            if comments_match:
                comments = self._parse_kmb(comments_match.group(1))

            if likes is not None or comments is not None:
                return {
                    'likes': likes,
                    'comments': comments,
                }, content

            return None, content
        except Exception:
            return None, None

    def _extract_from_dom(self, page: Page) -> Optional[dict]:
        """Layer 3 - Scrape from visible DOM buttons/spans."""
        selectors = self.config.get('selectors', {})
        likes_link = selectors.get('likes_link', 'a[href$="liked_by/"] span')
        views_span = selectors.get('views_span', 'span:has-text("views")')
        plays_span = selectors.get('plays_span', 'span:has-text("plays")')

        likes = None
        comments = None
        views = None

        try:
            # Check Like button span
            like_svg = page.locator('svg[aria-label="Like"]').first
            if like_svg.count() > 0:
                nxt = like_svg.locator('xpath=ancestor::*[@role="button" or self::span][1]/following-sibling::*[1]')
                if nxt.count() > 0:
                    likes = self._parse_kmb(nxt.inner_text().strip())

            if likes is None:
                loc = page.locator(likes_link).first
                if loc.count() > 0:
                    likes = self._parse_kmb(loc.inner_text())
        except Exception:
            pass

        try:
            # Check Comment button span
            comment_svg = page.locator('svg[aria-label="Comment"]').first
            if comment_svg.count() > 0:
                nxt = comment_svg.locator('xpath=ancestor::*[@role="button" or self::span][1]/following-sibling::*[1]')
                if nxt.count() > 0:
                    comments = self._parse_kmb(nxt.inner_text().strip())
                if comments is None:
                    p2 = comment_svg.locator('xpath=../..')
                    if p2.count() > 0:
                        comments = self._parse_kmb(p2.inner_text().strip())
        except Exception:
            pass

        try:
            loc = page.locator(views_span).first
            if loc.count() > 0:
                views = self._parse_kmb(loc.inner_text())
            else:
                loc = page.locator(plays_span).first
                if loc.count() > 0:
                    views = self._parse_kmb(loc.inner_text())
        except Exception:
            pass

        if likes is not None or comments is not None or views is not None:
            return {
                'likes': likes,
                'comments': comments,
                'views': views
            }

        return None

    def scrape_single_url(self, url: str) -> dict:
        """Full scraping pipeline for one URL."""
        if not self._context:
            return {'url': url, 'status': 'FAILED - Not Initialized'}

        # 1. Extract shortcode
        shortcode_pattern = self.config.get('regex', {}).get('shortcode', r'instagram\.com\/(?:p|reel|tv|reels)\/([A-Za-z0-9_-]+)')
        shortcode_match = re.search(shortcode_pattern, url)
        shortcode = shortcode_match.group(1) if shortcode_match else ''

        # 2. Determine type
        media_type = 'Reel' if '/reel/' in url or '/reels/' in url else 'Post'

        result = {
            'url': url,
            'shortcode': shortcode,
            'type': media_type,
            'username': None,
            'likes': None,
            'comments': None,
            'reposts': None,
            'views': None,
            'followers': None,
            'status': 'FAILED - Unknown'
        }

        # 3. Create/Reuse page
        page = self._get_or_create_page()

        try:
            timing = self.config.get('timing', {})
            page_load_timeout = timing.get('page_load_timeout', 30000)
            page_wait_min = timing.get('page_wait_min', 800)
            page_wait_max = timing.get('page_wait_max', 1500)

            # 4. Navigate
            try:
                resp = page.goto(url, wait_until='domcontentloaded', timeout=page_load_timeout)
                if resp and resp.status == 429:
                    self._log(f"HTTP 429 Rate Limited on {url}. Sleeping 60s...")
                    time.sleep(60)
                    page.goto(url, wait_until='domcontentloaded', timeout=page_load_timeout)
                elif resp and resp.status in [404, 410]:
                    result['status'] = 'FAILED - Deleted/Private'
                    return result
            except PlaywrightError as e:
                err_str = str(e)
                if 'ERR_HTTP_RESPONSE_CODE_FAILURE' in err_str or '429' in err_str:
                    try:
                        content = page.content()
                        if '429' in content or 'Too Many Requests' in content:
                            self._log("Rate limited (429) detected. Sleeping 60s...")
                            time.sleep(60)
                            try:
                                page.goto(url, wait_until='domcontentloaded', timeout=page_load_timeout)
                            except Exception:
                                result['status'] = 'FAILED - Rate Limited (429)'
                                return result
                    except Exception:
                        pass
                    result['status'] = 'FAILED - Deleted/Private'
                    return result
                self._log(f"Navigation error: {e}")

            page.wait_for_timeout(random.randint(page_wait_min, page_wait_max))

            # 5. Check deleted/private
            selectors = self.config.get('selectors', {})
            deleted_sel = selectors.get('deleted_page', 'text="Sorry, this page isn\'t available."')
            try:
                content = page.content()
                if (
                    page.locator(deleted_sel).count() > 0
                    or "Sorry, this page isn't available" in content
                    or "This profile is private" in content
                    or "This account is private" in content
                ):
                    result['status'] = 'FAILED - Deleted/Private'
                    return result
            except Exception:
                pass

            # 6. Check login wall
            login_sel = selectors.get('login_wall_text', 'text="Log in to Instagram"')
            try:
                if page.locator(login_sel).count() > 2 and page.locator('text=likes').count() == 0:
                    result['status'] = 'FAILED - Login Expired'
                    return result
            except Exception:
                pass

            # 7. Check rate limit in page text
            rate_limit_text = selectors.get('rate_limit_text', 'Please wait a few minutes before you try again.')
            try:
                content = page.content()
                if rate_limit_text in content:
                    rate_limit_sleep = timing.get('rate_limit_sleep', 120)
                    self._log(f"Rate limit detected in page text. Sleeping for {rate_limit_sleep}s...")
                    time.sleep(rate_limit_sleep)
                    page.goto(url, wait_until='domcontentloaded', timeout=page_load_timeout)
                    page.wait_for_timeout(random.randint(page_wait_min, page_wait_max))
            except Exception:
                pass

            # 8. Multi-layer extraction
            media_obj = None
            meta_desc = None

            # Layer 1: JSON
            json_data, media_obj = self._extract_from_json(page)
            if json_data:
                result.update({k: v for k, v in json_data.items() if v is not None})

            # Layer 2: Meta
            meta_data, meta_desc = self._extract_from_meta(page)
            if meta_data:
                for k, v in meta_data.items():
                    if result.get(k) is None and v is not None:
                        result[k] = v

            # Layer 3: DOM
            dom_data = self._extract_from_dom(page)
            if dom_data:
                for k, v in dom_data.items():
                    if result.get(k) is None and v is not None:
                        result[k] = v

            # 9. Reposts extraction
            if result.get('reposts') is None:
                result['reposts'] = self._extract_reposts(page, media_obj)

            # 10. Username extraction (multi-source)
            result['username'] = self._extract_username(page, meta_desc, media_obj)

            # 11. Reel views extraction via API or user's /reels/ profile tab
            if media_type == 'Reel' and result.get('views') is None:
                pk = (media_obj or {}).get('pk') or (media_obj or {}).get('id')
                if pk:
                    try:
                        api = self._ensure_api_client()
                        detail = api.get_media_info(str(pk))
                        if detail and detail.get('play_count') is not None:
                            result['views'] = detail['play_count']
                    except Exception:
                        pass
                if result.get('views') is None and result.get('username'):
                    views = self._get_reel_views_from_profile(result['username'], shortcode, page)
                    if views is not None:
                        result['views'] = views

            # 11b. Followers extraction from user's profile page
            if result.get('username') and result.get('followers') is None:
                result['followers'] = self._extract_followers_from_profile(result['username'], page)

            # Check overall status
            if result.get('likes') is not None or result.get('comments') is not None or result.get('views') is not None or result.get('reposts') is not None:
                result['status'] = 'SUCCESS'
                return result

            # 12. Retry once if nothing was found
            self._log(f"Metrics not found on first pass for {url}. Retrying...")
            try:
                page.wait_for_timeout(2000)
                meta_data, meta_desc = self._extract_from_meta(page)
                if meta_data:
                    result.update({k: v for k, v in meta_data.items() if v is not None})
                result['username'] = self._extract_username(page, meta_desc, media_obj)
                if media_type == 'Reel' and result.get('views') is None and result.get('username'):
                    result['views'] = self._get_reel_views_from_profile(result['username'], shortcode, page)
                if result.get('username') and result.get('followers') is None:
                    result['followers'] = self._extract_followers_from_profile(result['username'], page)

                if result.get('likes') is not None or result.get('comments') is not None or result.get('views') is not None or result.get('reposts') is not None:
                    result['status'] = 'SUCCESS (Retry)'
                    return result
            except Exception:
                pass

            result['status'] = 'FAILED - No Metrics Found'

        except Exception as e:
            self._log(f"Error scraping {url}: {e}")
            result['status'] = f'FAILED - Error: {e}'
        finally:
            # Close page if more than 1 tab open
            if self._context and len(self._context.pages) > 1:
                try:
                    page.close()
                except Exception:
                    pass

        return result
