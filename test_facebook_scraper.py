"""Synthetic Facebook feed tests. No account, saved browser profile, or live requests."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from patchright.sync_api import Error as BrowserError, sync_playwright

from facebook_scraper import (
    FacebookScraper, _best_date, _count, _login_state, _parse_date, _reel_count, _reels_tab,
)


class FacebookParserTests(unittest.TestCase):
    def test_grid_counts_and_profile_routes(self):
        self.assertEqual(_reels_tab("example"), "https://www.facebook.com/example/reels/")
        self.assertEqual(_reels_tab("123"), "https://www.facebook.com/profile.php?id=123&sk=reels")
        self.assertFalse(_reels_tab("../wrong"))
        for badge, expected in (("0", 0), ("467", 467), ("1,125", 1125), ("3.7K", 3700),
                                ("1.1M", 1100000), ("2.4 B", 2400000000)):
            self.assertEqual(_reel_count({"badge": badge})[0], expected)
        self.assertEqual(_reel_count({"badge": "2.5K", "labels": ["2,528 views"]}), (2528, ""))
        self.assertEqual(_reel_count({"labels": ["3.2K plays"]}), (3200, "3.2K"))
        for text in ("", "12 comments", "4.3K likes", "2:12", "2 days ago", "View profile"):
            self.assertIsNone(_reel_count({"badge": text, "labels": [text]}))

    def test_view_lookup_skips_unrelated_accounts_and_known_counts(self):
        collector = FacebookScraper("unused", {})
        collector._context = Mock()
        unit = dict(username="example", post_type="Reel", post_url="https://www.facebook.com/reel/123/")
        rows = [dict(unit, views=0), dict(unit, views=25), dict(unit, username="other"),
                dict(unit, platform="Instagram"), dict(unit, post_id="fb:999"), dict(unit, post_type="Post")]
        self.assertEqual(collector.enrich_reel_views("example", rows), "")
        collector.enrich_reel_views("example", [unit], should_stop=lambda: True)
        collector._context.new_page.assert_not_called()
        self.assertEqual([r.get("views") for r in rows], [0, 25, None, None, None, None])

    def test_timestamps_utc_dates_and_human_labels(self):
        now = datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)
        for label in ("Wednesday, December 31, 2025 at 11:30 PM", "31 Dec 2025", "Dec 31",
                      "Yesterday at 11:30 pm", "1 h", "45 minutes ago", "2026-01-01T01:00:00+05:30",
                      "1767223800", 1767223800000):
            with self.subTest(label=label):
                self.assertEqual(_parse_date(label, now).day, date(2025, 12, 31))
        self.assertEqual(_parse_date("Just now", now).day, now.date())
        self.assertEqual(_parse_date("1w", now).day, date(2025, 12, 25))
        self.assertIsNone(_parse_date("30 February 2026", now))
        self.assertIsNone(_parse_date("3 comments", now))
        self.assertTrue(_parse_date("2d", now).approximate)
        full = _best_date(["2d", "December 30, 2025 at 12:00 AM"], now)
        self.assertFalse(full.approximate)
        self.assertEqual(full.timestamp, int(datetime(2025, 12, 30, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(_parse_date("Monday 21 December 2026 at 05:45", now).timestamp, 1797831900)
        self.assertEqual(_parse_date("13 December 2025 at 19:05 · Public", now).day, date(2025,12,13))
        self.assertEqual(_parse_date("2\u200bh", now).day, date(2025,12,31))

    def test_only_labelled_aggregate_counts_and_explicit_zero(self):
        labels = ["7.2K views", "23 comments", "All reactions: 1.5K", "0 shares"]
        self.assertEqual([_count(labels, k) for k in ("likes", "comments", "shares", "views")],
                         [1500, 23, 0, 7200])
        self.assertEqual(_count(["7.2K views", "7,243 views"], "views"), 7243)
        self.assertIsNone(_count(["Like", "Like: 3", "Love: 2", "100 comments"], "likes"))
        self.assertIsNone(_count(["Share"], "shares"))

    def test_highest_post_limit_is_not_cut_short_by_scrolling(self):
        def collector():
            scraper = FacebookScraper("unused", {})
            page = Mock(url="https://www.facebook.com/example/")
            page.goto.return_value.status = 200
            page.locator.return_value.all_inner_texts.return_value = []
            page.locator.return_value.evaluate_all.side_effect = lambda _js: [
                {"position": "", "index": 0, "pinned": False, "caption": "Post", "expand": False}]
            scraper._context = Mock()
            scraper._context.new_page.return_value = page
            return scraper

        stamp = SimpleNamespace(day=date(2025, 12, 15), timestamp=None, approximate=False)
        numbers = iter(range(1, 5000))
        with patch("facebook_scraper._failure", return_value=None), \
                patch("facebook_scraper._expanded", side_effect=lambda card, *_: card), \
                patch("facebook_scraper._post", side_effect=lambda _c, url, *_: dict(
                    post_url=url, publish_date="2025-12-15", publish_timestamp=None)), \
                patch("facebook_scraper._resolve_card", side_effect=lambda _p, _l, card, *_: (
                    card, (f"https://www.facebook.com/example/posts/{next(numbers)}/", None, stamp))):
            result = collector()._scan_feed("example", "2025-12-01", "2025-12-31", 0, 0, None, None, 0, 3000)
        self.assertEqual(len(result["posts"]), 3000)
        self.assertIn("Max Posts (3000)", result["error"])

        # One new Reel per scroll. The last one is far beyond the previous 200 scrolls.
        reel = dict(username="example", post_type="Reel", post_url="https://www.facebook.com/reel/900/")
        reels = iter(range(1, 5000))

        def tiles(_found, wanted):
            key = f"fb:{next(reels)}"
            for post in wanted.pop(key, []):
                post["views"] = 7
            return {key}

        with patch("facebook_scraper._failure", return_value=None), \
                patch("facebook_scraper._apply_reel_tiles", side_effect=tiles):
            self.assertEqual(collector().enrich_reel_views("example", [reel], max_posts=3000), "")
        self.assertEqual(reel["views"], 7)

    def test_close_login_and_pause_without_loading_any_page(self):
        collector = FacebookScraper("unused", {})
        collector._context = Mock()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            collector.wait_for_login(SimpleNamespace(is_closed=lambda: True))
        result = collector.scan_profile("example", "2025-12-01", "2026-01-01", should_stop=lambda: True)
        self.assertEqual(result["status"], "PAUSED")
        self.assertEqual(collector.scan_profile("../invalid", "2025-12-01", "2026-01-01")["status"],
                         "FAILED - Invalid input")
        collector._context.new_page.assert_not_called()


class FacebookDOMTests(unittest.TestCase):
    """Exercise the actual rendered DOM in a temporary, offline headless browser."""

    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True, args=[
                "--disable-background-networking", "--disable-component-update",
                "--host-resolver-rules=MAP * ~NOTFOUND",
            ])
        except BrowserError as exc:
            if "not found" in str(exc).lower() or "doesn't exist" in str(exc).lower():
                raise unittest.SkipTest("Local Chrome unavailable for offline DOM tests.") from exc
            raise
        cls.addClassCleanup(browser.close)
        cls.context = browser.new_context(offline=True, service_workers="block", timezone_id="UTC")
        cls.addClassCleanup(cls.context.close)

    def scan(self, html, **options):
        page = self.context.new_page()
        self.addCleanup(page.close)
        page.set_content(html)
        # Only the navigation boundary is mocked. The real page stays at about:blank.
        fixture = SimpleNamespace(
            goto=Mock(return_value=SimpleNamespace(status=200)), url="https://www.facebook.com/example/",
            locator=page.locator, evaluate=page.evaluate, wait_for_timeout=page.wait_for_timeout,
            close=page.close,
        )
        collector = FacebookScraper("unused", {})
        collector._context = SimpleNamespace(new_page=lambda: fixture)
        return collector.scan_profile("example", "2025-12-01", "2025-12-31", min_delay=0, max_delay=0, **options)

    def test_reels_grid_joins_visible_icon_badges_by_id_including_after_scroll(self):
        browser_page = self.context.new_page()
        self.addCleanup(browser_page.close)
        browser_page.set_content("""
        <main>
          <a href="/reel/"><svg></svg>99K</a>
          <a href="/reel/99/"><svg></svg>8.1K</a>
          <a href="/reel/10/?tracking=1"><svg></svg><span>2.5K</span></a>
          <a href="/reel/15/" aria-label="8 comments"><svg></svg>8</a>
          <a href="https://example.invalid/reel/17/"><svg></svg>6K</a>
          <a href="/reel/12/" hidden><svg></svg>2.2M</a>
          <a href="/reel/16/">42</a>
          <a href="/reel/18/" aria-label="4,692 plays"><svg></svg>4.7K</a>
          <div style="height:1700px"></div>
        </main>""")
        def evaluate(js):
            if "window.scrollBy" in js:
                browser_page.evaluate("""() => document.querySelector("main").insertAdjacentHTML(
                    'beforeend','<a href="/reel/12/"><svg></svg>0</a>')""")
                return None
            return browser_page.evaluate(js)
        fake = SimpleNamespace(
            url="https://www.facebook.com/example/reels/", goto=Mock(return_value=SimpleNamespace(status=200)),
            evaluate=evaluate, wait_for_timeout=Mock(), close=Mock(),
        )
        scraper = FacebookScraper("unused", {})
        scraper._context = SimpleNamespace(new_page=lambda: fake)
        posts = [dict(username="example", platform="Facebook", post_type="Reel",
                      post_url=f"https://www.facebook.com/reel/{i}/", views=None)
                 for i in (12, 10, 18, 15, 16, 17)]
        warning = scraper.enrich_reel_views("example", posts)
        self.assertIn("3 of 6", warning)
        self.assertEqual([p["views"] for p in posts], [0, 2500, 4692, None, None, None])
        self.assertIn("2.5K", posts[1]["review_flags"][0])
        fake.close.assert_called_once()

    def test_resumed_scan_collects_views_for_previous_and_new_reels(self):
        collector = FacebookScraper("unused", {})
        pages = []
        for route, html in [
            ("", """<article><h3><a href="/example/">Example</a></h3>
              <a href="/reel/51/" title="December 16, 2025">2d</a>
              <div data-ad-preview="message">New post</div></article>"""),
            ("reels/", """<main><a href="/reel/50/"><svg></svg>1.6K</a>
              <a href="/reel/51/"><svg></svg>252</a></main>"""),
        ]:
            page = self.context.new_page()
            self.addCleanup(page.close)
            page.set_content(html)
            pages.append(SimpleNamespace(
                goto=Mock(return_value=SimpleNamespace(status=200)),
                url="https://www.facebook.com/example/" + route, locator=page.locator,
                evaluate=page.evaluate, wait_for_timeout=Mock(), close=page.close,
            ))
        collector._context = SimpleNamespace(new_page=Mock(side_effect=pages))
        old = dict(username="example", platform="Facebook", post_type="Reel", views=None,
                   post_id="fb:50", post_url="https://www.facebook.com/reel/50/",
                   publish_date="2025-12-15", review_flags=[])
        result = collector.scan_profile("example", "2025-12-01", "2025-12-31", min_delay=0, max_delay=0,
                                        previous_posts=[old], already_seen={"fb:50"}, max_posts=2)
        self.assertEqual({p["post_id"]: p["views"] for p in result["posts"]}, {"fb:50": 1600, "fb:51": 252})
        self.assertEqual(pages[1].goto.call_args.args[0], "https://www.facebook.com/example/reels/")
        self.assertIsNone(old["views"])
        self.assertEqual(old["review_flags"], [])

    def test_expand_caption_reject_comments_ads_and_wrong_owner(self):
        html = """
        <a href="/example/followers/">15.4K followers</a>
        <div role="feed">
        <div role="article">
          <h2><a href="/example/">Example</a></h2>
          <a href="/example/posts/AbC?tracking=example" title="December 1, 2025 at 12:00 am">3w</a>
          <div data-ad-preview="message">MT15 <a href="/rider">Rider</a>
            <button onclick="this.outerHTML='vs R2'">See more</button></div>
          <span aria-label="All reactions: 1,205">Reactions</span><a>23 comments</a><span>4 shares</span>
          <div role="article"><span>900 views</span><div data-ad-preview="message">Rival</div></div>
        </div>
        <article><a href="/example/posts/AbC">December 2, 2025</a></article>
        <article><a href="/other/posts/No">December 2, 2025</a></article>
        <article><span>Sponsored</span><a href="/example/posts/Ad">December 2, 2025</a></article>
        <article><span aria-label="Shared with: Friends">Friends</span>
          <a href="/example/posts/Restricted">December 2, 2025</a>
          <div data-ad-preview="message">Restricted post</div></article>
        <article hidden><a href="/example/posts/Hidden">December 2, 2025</a></article>
        <article><a href="/example/posts/TooNew">January 1, 2026</a></article>
        <article><a href="/example/posts/TooOld">November 30, 2025</a></article>
        </div>"""
        result = self.scan(html)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["followers"], 15400)
        self.assertEqual(result["posts_scanned"], 1)
        post = result["posts"][0]
        self.assertEqual(post["post_id"], "fb:AbC")
        self.assertEqual(post["post_url"], "https://www.facebook.com/example/posts/AbC/")
        self.assertEqual(post["publish_date"], "2025-12-01")
        self.assertEqual(post["caption"].split(), ["MT15", "Rider", "vs", "R2"])
        self.assertEqual(post["tagged_usernames"], ["rider"])
        self.assertEqual((post["likes"], post["comments"], post["shares"], post["views"]), (1205, 23, 4, None))

    def test_positioned_page_post_with_hover_only_url_and_full_date(self):
        html = """
        <div role="main"><div aria-posinset="3">
          <h3><a href="/example">Example Page</a></h3>
          <a href="?ref=page" style="display:inline-block;width:30px;height:16px"
             onmouseenter="this.href='/example/posts/pfbidDemo?ref=page'; document.querySelector('aside').hidden=false"><svg></svg></a>
          <div data-ad-rendering-role="story_message">#honda QC3 electric scooter starts reaching dealerships. <div role="button">See less</div></div>
          <a href="/photo?fbid=432">Photo</a>
          <div>
            <div aria-label="See who reacted to this"></div>
            <div><div role="button">32</div></div>
            <div><div role="button" aria-label="3 comments">3</div></div>
            <div><div role="button" aria-label="1 share">1</div></div>
          </div>
          <div role="article" aria-label="Comment by Visitor">
            <div data-ad-preview="message">An unrelated comment about a rival</div>
          </div>
        </div></div>
        <aside role="tooltip" hidden>Thursday 18 December 2025 at 05:45</aside>
        """
        result = self.scan(html)
        self.assertEqual(result["posts_scanned"], 1)
        record = result["posts"][0]
        self.assertEqual(record["post_url"], "https://www.facebook.com/example/posts/pfbidDemo/")
        self.assertEqual(record["publish_date"], "2025-12-18")
        self.assertEqual((record["likes"], record["comments"], record["shares"]), (32, 3, 1))
        self.assertEqual(record["caption"], "#honda QC3 electric scooter starts reaching dealerships.")

    def test_page_has_numeric_author_and_descendant_timestamp(self):
        html = """
        <main><div aria-posinset="1">
          <h3><a href="/profile.php?id=12345">Example Page</a></h3>
          <a href="/example/posts/title/102"><span aria-label="Thursday 18 December 2025 at 07:15">3d</span></a>
          <div data-ad-rendering-role="story_message">Example</div>
        </div>
        <div aria-posinset="2">
          <h3><a href="/profile.php?id=456">Someone else</a></h3>
          <a href="/reel/987/">December 18, 2025</a>
          <div data-ad-rendering-role="story_message">Unattributed video</div>
        </div></main>
        """
        result = self.scan(html)
        self.assertEqual([p["post_id"] for p in result["posts"]], ["fb:102"])

    def test_deferred_date_is_retried_after_scroll(self):
        html = """
        <article><a id="delayed" href="/example/posts/Late"></a>
          <div data-ad-preview="message">Honda QC3</div>
        </article>
        <div style="height:1600px"></div>
        <script>
          window.onscroll = () => document.querySelector('#delayed').title = '18 December 2025 at 15:00';
        </script>"""
        result = self.scan(html)
        self.assertEqual(result["seen_shortcodes"], ["fb:Late"])
        self.assertEqual([p["publish_date"] for p in result["posts"]], ["2025-12-18"])
        self.assertNotIn("without readable dates", result["error"])

    def test_uncertain_post_details_and_nested_comment_articles(self):
        html = """
        <div role="feed">
          <div><a href="/example/posts/Visible">December 30, 2025</a>
            <div data-ad-preview="message">Visible</div>
            <div role="article" aria-label="Comment by Other">
              <div data-ad-preview="message">Comment</div><span>99 comments</span>
            </div>
          </div>
          <article><a href="/reel/1234/">December 1, 2025</a>
            <div data-ad-preview="message">No owner</div></article>
          <article><a href="/example/posts/Unknown">Link</a>
            <div data-ad-preview="message">No date</div></article>
        </div>"""
        result = self.scan(html)
        self.assertEqual([p["caption"] for p in result["posts"]], ["Visible"])
        self.assertIsNone(result["posts"][0]["comments"])
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIn("owner", result["error"])
        self.assertIn("dates", result["error"])

    def test_visible_login_markers_only_on_facebook(self):
        page = self.context.new_page()
        self.addCleanup(page.close)
        page.set_content('<div role="banner"><button aria-label="Account">Me</button></div>')
        fixture = SimpleNamespace(url="https://www.facebook.com/", evaluate=page.evaluate)
        self.assertEqual(_login_state(fixture), "active")
        fixture.url = "https://www.facebook.com/checkpoint/example/"
        self.assertEqual(_login_state(fixture), "expired")
        fixture.url = "https://example.invalid/"
        self.assertEqual(_login_state(fixture), "unknown")

    def test_hover_timestamp_media_kinds_scroll_and_resume(self):
        html = """
        <div role="feed">
        <article>
          <h3><a href="/example">Example</a></h3>
          <a href="/reel/12345/" onmouseenter="document.querySelector('[role=tooltip]').hidden=false">2h</a>
          <div data-ad-comet-preview="message">MT15</div><span>1.2M views</span>
        </article>
        <article><a href="/example/videos/CaseId/" aria-label="December 30, 2025">Video</a></article>
        <article><a href="/example/posts/caseid/"><abbr data-utime="1767223800">10m</abbr></a>
          <a href="/photo.php?fbid=1">Photo</a><a href="/photo.php?fbid=2">Photo</a></article>
        </div>
        <aside role="tooltip" hidden>Wednesday, December 31, 2025 at 11:50 PM</aside>
        <div style="height:1600px"></div>
        <script>
          window.onscroll = () => {
            const feed = document.querySelector('[role=feed]');
            if (feed.children.length === 3) feed.insertAdjacentHTML('beforeend',
              '<article><a href="/example/posts/Four"><time datetime="2025-12-28">28 Dec</time></a></article>');
          };
        </script>"""
        result = self.scan(html, max_posts=4)
        self.assertIn("Max Posts", result["error"])
        self.assertEqual([p["post_type"] for p in result["posts"]], ["Reel", "Carousel", "Video", "Post"])
        self.assertEqual(result["posts"][0]["views"], 1200000)
        self.assertIn("Facebook displays rounded Reel views (1.2M).", result["posts"][0]["review_flags"])
        self.assertEqual(result["posts"][0]["publish_date"], "2025-12-31")
        replay = self.scan(html, already_seen=set(result["seen_shortcodes"]))
        self.assertEqual(replay["posts"], [])

    def test_login_wall_and_empty_feed_are_not_success(self):
        wall = self.scan('<form action="/login"><input type="password"></form>')
        self.assertEqual(wall["status"], "FAILED - Login Expired")
        self.assertEqual(self.scan('<h2>Profile is locked</h2>')["status"], "FAILED - Private Account")
        result = self.scan('<div role="feed"></div>')
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIn("visibility", result["error"])


if __name__ == "__main__":
    unittest.main()
