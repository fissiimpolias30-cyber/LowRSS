#!/usr/bin/env python3
"""Smoke-тесты дедупликации и robots.txt без обращений к сети."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import db
from fetch import FetchError, RobotsPolicy, run_fetch

ROBOTS_URL = "https://example.test/robots.txt"
FEED_URL = "https://example.test/feed.xml"
ROBOTS_ALLOW = b"User-agent: *\nAllow: /\n"
TEST_SOURCES = [
    {
        "name": "Test Source",
        "rss_url": FEED_URL,
        "site_url": "https://example.test/",
    }
]


class FakeResponse:
    def __init__(
        self,
        url: str,
        status_code: int = 200,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.url = url
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


class FakeClient:
    """Минимальная замена RateLimitedHttpClient для тестов."""

    def __init__(
        self, routes: dict[str, tuple[int, bytes, dict[str, str]] | Exception]
    ) -> None:
        self.routes = routes
        self.calls: list[str] = []
        self.request_headers: list[dict[str, str]] = []
        self.bytes_downloaded = 0
        self.requests_count = 0

    def get(
        self,
        url: str,
        *,
        timeout: float | None = None,
        allow_redirects: bool = False,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append(url)
        self.request_headers.append(dict(headers or {}))
        route = self.routes.get(url, (404, b"", {}))
        if isinstance(route, Exception):
            raise route
        status, body, headers_out = route
        self.bytes_downloaded += len(body)
        self.requests_count += 1
        return FakeResponse(url, status, body, headers_out)

    def close(self) -> None:
        pass


def make_rss(entries: list[dict[str, str]]) -> bytes:
    items: list[str] = []
    for entry in entries:
        enclosure = ""
        if entry.get("enclosure"):
            enclosure = (
                f'<enclosure url="{escape(entry["enclosure"])}" '
                'type="image/png" length="0"/>'
            )
        items.append(
            "<item>"
            f"<title>{escape(entry['title'])}</title>"
            f"<link>{escape(entry['link'])}</link>"
            f'<guid isPermaLink="false">{escape(entry["guid"])}</guid>'
            f"<description>{escape(entry.get('summary', ''))}</description>"
            f"<pubDate>{escape(entry.get('pubDate', 'Thu, 24 Dec 2026 12:00:00 GMT'))}</pubDate>"
            f"{enclosure}"
            "</item>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        "<title>Test feed</title>"
        "<link>https://example.test/</link>"
        "<description>Test</description>"
        + "".join(items)
        + "</channel></rss>"
    )
    return xml.encode("utf-8")


def make_entry(index: int, **overrides: str) -> dict[str, str]:
    entry = {
        "title": f"Новость {index}",
        "link": f"https://example.test/news/{index}",
        "guid": f"guid-{index}",
        "summary": f"<p>Кратко <b>о новости {index}</b>.</p>",
    }
    entry.update(overrides)
    return entry


def iso_hours_ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(
        timespec="seconds"
    )


class FetchSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.connect(Path(self.tmp.name) / "test.db")
        self.addCleanup(self.conn.close)
        db.init_db(self.conn)
        db.seed_sources(self.conn, TEST_SOURCES)

    def fetch(
        self,
        entries: list[dict[str, str]],
        *,
        robots: bytes = ROBOTS_ALLOW,
        feed_headers: dict[str, str] | None = None,
        status: int = 200,
    ) -> tuple[Any, FakeClient]:
        headers = {"Content-Type": "application/rss+xml"}
        if feed_headers:
            headers.update(feed_headers)
        routes = {
            ROBOTS_URL: (200, robots, {"Content-Type": "text/plain"}),
            FEED_URL: (status, make_rss(entries), headers),
        }
        client = FakeClient(routes)
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(self.conn, client=client, verbose=False)
        return stats, client

    def test_dedup_similarity_and_duplicate_assignment_on_insert(self) -> None:
        self.assertGreaterEqual(
            db.text_similarity(
                "Apple представила новый iPhone 17",
                "Apple представила iPhone 17!",
            ),
            0.75,
        )
        self.assertLess(
            db.text_similarity(
                "Apple представила новый iPhone 17",
                "Курс доллара снизился на бирже",
            ),
            0.75,
        )
        self.assertEqual(db.text_similarity("", "Что-то"), 0.0)

        original = {
            "source_id": 1,
            "guid": "dedup-orig",
            "url": "https://example.test/news/dedup-orig",
            "title": "Компания Apple представила новый смартфон iPhone 17",
            "summary": "Гаджет поступит в продажу осенью.",
            "published_at": "2026-12-24T10:00:00+00:00",
            "fetched_at": "2026-12-24T10:00:00+00:00",
            "content_text": None,
            "image_urls_json": "[]",
            "comments_count": None,
            "reactions_json": "{}",
        }
        self.assertTrue(db.insert_article(self.conn, original))
        orig_id = int(
            self.conn.execute(
                "SELECT id FROM articles WHERE guid = 'dedup-orig'"
            ).fetchone()[0]
        )
        duplicate = {
            **original,
            "guid": "dedup-copy",
            "url": "https://example.test/news/dedup-copy",
            "title": "Apple представила новый смартфон iPhone 17!",
            "published_at": "2026-12-24T11:00:00+00:00",
            "fetched_at": "2026-12-24T11:00:00+00:00",
        }
        self.assertTrue(db.insert_article(self.conn, duplicate))
        second_id = int(
            self.conn.execute(
                "SELECT id FROM articles WHERE guid = 'dedup-copy'"
            ).fetchone()[0]
        )
        third = {
            **original,
            "guid": "dedup-third",
            "url": "https://example.test/news/dedup-third",
            "title": "Компания Apple представила смартфон iPhone 17",
            "published_at": "2026-12-24T12:00:00+00:00",
            "fetched_at": "2026-12-24T12:00:00+00:00",
        }
        self.assertTrue(db.insert_article(self.conn, third))
        third_id = int(
            self.conn.execute(
                "SELECT id FROM articles WHERE guid = 'dedup-third'"
            ).fetchone()[0]
        )
        rows = {
            int(row["id"]): row["duplicate_of_id"]
            for row in self.conn.execute(
                "SELECT id, duplicate_of_id FROM articles"
            ).fetchall()
        }
        self.assertIsNone(rows[orig_id])
        self.assertEqual(rows[second_id], orig_id)
        # Третий похожий материал ссылается на оригинал, а не на дубликат.
        self.assertEqual(rows[third_id], orig_id)

        db.set_setting(self.conn, "dedup_enabled", "0")
        disabled = {
            **original,
            "guid": "dedup-disabled",
            "url": "https://example.test/news/dedup-disabled",
            "published_at": "2026-12-24T13:00:00+00:00",
            "fetched_at": "2026-12-24T13:00:00+00:00",
        }
        self.assertTrue(db.insert_article(self.conn, disabled))
        disabled_value = self.conn.execute(
            "SELECT duplicate_of_id FROM articles WHERE guid = 'dedup-disabled'"
        ).fetchone()[0]
        self.assertIsNone(disabled_value)

    def test_second_run_skips_all_and_does_not_duplicate(self) -> None:
        entries = [make_entry(i) for i in range(1, 13)]
        entries[0]["summary"] = (
            "<p>Кратко <b>о новости 1</b>.</p>"
            '<img src="/img/one.jpg" alt="one">'
        )
        entries[0]["enclosure"] = "https://example.test/files/one-cover.png"

        first, first_client = self.fetch(entries)

        self.assertEqual((first.received, first.new, first.skipped), (10, 10, 0))
        self.assertEqual(first.feeds_ok, 1)
        self.assertEqual(first.feeds_failed, 0)
        self.assertEqual(first_client.calls[0], ROBOTS_URL)
        self.assertEqual(first_client.calls[1], FEED_URL)
        self.assertEqual(len(first_client.calls), 2)
        self.assertEqual(
            first.bytes_downloaded,
            len(ROBOTS_ALLOW) + len(make_rss(entries)),
        )

        rows = self.conn.execute(
            "SELECT * FROM articles ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 10)
        # Берутся только первые 10 записей RSS, 11-я и 12-я игнорируются.
        self.assertEqual([row["guid"] for row in rows], [f"guid-{i}" for i in range(1, 11)])
        first_row = rows[0]
        self.assertEqual(first_row["source_id"], 1)
        self.assertEqual(first_row["title"], "Новость 1")
        self.assertEqual(first_row["summary"], "Кратко о новости 1.")
        self.assertEqual(first_row["published_at"], "2026-12-24T12:00:00+00:00")
        self.assertIsNone(first_row["content_text"])
        self.assertIsNone(first_row["comments_count"])
        self.assertEqual(first_row["reactions_json"], "{}")
        self.assertEqual(
            json.loads(first_row["image_urls_json"]),
            [
                "https://example.test/img/one.jpg",
                "https://example.test/files/one-cover.png",
            ],
        )

        fetched_at_before = first_row["fetched_at"]
        second, second_client = self.fetch(entries)

        self.assertEqual((second.received, second.new, second.skipped), (10, 0, 10))
        self.assertEqual(second.feeds_ok, 1)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM articles").fetchone()[0], 10
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT fetched_at FROM articles WHERE guid = 'guid-1'"
            ).fetchone()[0],
            fetched_at_before,
        )
        # Повторный запуск взял robots.txt из свежего кэша и скачал только RSS.
        self.assertEqual(second_client.calls, [FEED_URL])
        self.assertEqual(second.bytes_downloaded, len(make_rss(entries)))
        self.assertFalse(
            any("/news/" in url for url in first_client.calls + second_client.calls)
        )
        cache_row = db.get_robots_cache(self.conn, ROBOTS_URL)
        self.assertIsNotNone(cache_row)

    def test_existing_article_metadata_updated_without_resetting_content(self) -> None:
        entries = [make_entry(i) for i in range(1, 4)]
        first, _ = self.fetch(entries)
        self.assertEqual(first.new, 3)

        self.conn.execute(
            """
            UPDATE articles
            SET content_text = ?, content_html = ?, comments_json = ?,
                comments_fetched_at = ?, article_fetched_at = ?,
                is_read = 1, read_at = ?
            WHERE guid = 'guid-1'
            """,
            (
                "Полный текст.",
                "<p>Полный текст.</p>",
                '[{"author": "Алиса", "text": "Комментарий"}]',
                "2026-12-25T10:00:00+00:00",
                "2026-12-25T10:05:00+00:00",
                "2026-12-25T10:06:00+00:00",
            ),
        )
        self.conn.commit()
        before = self.conn.execute(
            "SELECT fetched_at, metadata_updated_at FROM articles WHERE guid = 'guid-1'"
        ).fetchone()

        changed = [make_entry(i) for i in range(1, 4)]
        changed[0]["title"] = "Новость 1 (обновлено)"
        changed[0]["summary"] = "<p>Новое описание.</p>"
        changed[0]["pubDate"] = "Fri, 25 Dec 2026 13:00:00 GMT"
        changed[0]["enclosure"] = "https://example.test/files/new-cover.png"
        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss(changed),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        out = io.StringIO()
        with redirect_stdout(out):
            stats = run_fetch(self.conn, client=client, verbose=True)

        self.assertEqual((stats.received, stats.new, stats.updated, stats.skipped), (3, 0, 1, 2))
        self.assertIn("[RSS] Test Source: обновлено 1 записей", out.getvalue())
        self.assertEqual(stats.to_dict()["updated"], 1)

        row = self.conn.execute(
            "SELECT * FROM articles WHERE guid = 'guid-1'"
        ).fetchone()
        self.assertEqual(row["title"], "Новость 1 (обновлено)")
        self.assertEqual(row["summary"], "Новое описание.")
        self.assertEqual(row["published_at"], "2026-12-25T13:00:00+00:00")
        self.assertEqual(
            json.loads(row["image_urls_json"]),
            ["https://example.test/files/new-cover.png"],
        )
        self.assertEqual(row["fetched_at"], before["fetched_at"])
        self.assertIsNotNone(row["metadata_updated_at"])
        # Текст, комментарии и статус прочтения не сбрасываются.
        self.assertEqual(row["content_text"], "Полный текст.")
        self.assertEqual(row["content_html"], "<p>Полный текст.</p>")
        self.assertEqual(
            json.loads(row["comments_json"]),
            [{"author": "Алиса", "text": "Комментарий"}],
        )
        self.assertEqual(row["comments_fetched_at"], "2026-12-25T10:00:00+00:00")
        self.assertEqual(row["article_fetched_at"], "2026-12-25T10:05:00+00:00")
        self.assertEqual(row["is_read"], 1)
        self.assertEqual(row["read_at"], "2026-12-25T10:06:00+00:00")

        # Повторный запуск без изменений ничего не обновляет.
        second, _ = self.fetch(changed)
        self.assertEqual((second.new, second.updated, second.skipped), (0, 0, 3))

    def test_rss_network_error_is_retried_then_succeeds(self) -> None:
        class FlakyClient(FakeClient):
            def __init__(self, routes: dict[str, Any], failures: int) -> None:
                super().__init__(routes)
                self.failures = failures

            def get(self, url: str, **kwargs: Any) -> FakeResponse:
                if url == FEED_URL and self.failures > 0:
                    self.calls.append(url)
                    self.request_headers.append(dict(kwargs.get("headers") or {}))
                    self.failures -= 1
                    raise FetchError("сетевая ошибка: Read timed out")
                return super().get(url, **kwargs)

        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FlakyClient(routes, failures=2)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn,
                client=client,
                sleep=sleeps.append,
                verbose=False,
            )

        self.assertEqual(stats.new, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(
            client.calls, [ROBOTS_URL, FEED_URL, FEED_URL, FEED_URL]
        )
        self.assertEqual(sleeps, [3.0, 3.0])
        self.assertEqual(db.get_fetch_log(self.conn), [])

    def test_rss_network_error_retries_exhausted_are_logged(self) -> None:
        class AlwaysFailingClient(FakeClient):
            def get(self, url: str, **kwargs: Any) -> FakeResponse:
                if url == FEED_URL:
                    self.calls.append(url)
                    self.request_headers.append(dict(kwargs.get("headers") or {}))
                    raise FetchError("сетевая ошибка: Connection reset")
                return super().get(url, **kwargs)

        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = AlwaysFailingClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn,
                client=client,
                sleep=sleeps.append,
                verbose=False,
            )

        self.assertEqual(stats.new, 0)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(
            client.calls, [ROBOTS_URL, FEED_URL, FEED_URL, FEED_URL]
        )
        self.assertEqual(sleeps, [3.0, 3.0])
        self.assertEqual(stats.failures[0].stage, "rss")
        self.assertIn("Connection reset", stats.failures[0].error)
        self.assertIn("попыток: 3", stats.failures[0].error)
        log = db.get_fetch_log(self.conn)[0]
        self.assertEqual(log["stage"], "rss")
        self.assertIn("попыток: 3", log["error"])

    def test_avg_speed_is_present_in_json_result(self) -> None:
        entries = [make_entry(1)]
        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss(entries),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        ticks = iter([100.0, 102.0])
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn,
                client=client,
                clock=lambda: next(ticks),
                verbose=False,
            )

        expected_bytes = len(ROBOTS_ALLOW) + len(make_rss(entries))
        self.assertEqual(stats.bytes_downloaded, expected_bytes)
        data = stats.to_dict()
        self.assertEqual(data["duration"], 2.0)
        self.assertEqual(data["avg_speed_bytes_s"], round(expected_bytes / 2.0, 1))
        self.assertEqual(
            data["avg_speed_kib_s"], round(expected_bytes / 2.0 / 1024, 2)
        )

    def test_url_fallback_skips_changed_guid(self) -> None:
        first, _ = self.fetch([make_entry(i) for i in range(1, 11)])
        self.assertEqual(first.new, 10)

        second_entries = [make_entry(1, guid="changed-guid-for-1")]
        second_entries.extend(make_entry(i) for i in range(2, 10))
        second_entries.append(make_entry(11))
        second, _ = self.fetch(second_entries)

        self.assertEqual((second.received, second.new, second.skipped), (10, 1, 9))
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM articles").fetchone()[0], 11
        )
        same_url = self.conn.execute(
            "SELECT guid FROM articles WHERE url = 'https://example.test/news/1'"
        ).fetchall()
        self.assertEqual([row["guid"] for row in same_url], ["guid-1"])
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM articles WHERE guid = 'guid-10'"
            ).fetchone()[0],
            1,
        )

    def test_robots_disallow_blocks_feed_request(self) -> None:
        robots = b"User-agent: *\nDisallow: /feed.xml\n"
        stats, client = self.fetch([make_entry(1)], robots=robots)

        self.assertEqual(stats.received, 0)
        self.assertEqual(stats.new, 0)
        self.assertEqual(stats.feeds_ok, 0)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(client.calls, [ROBOTS_URL])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM articles").fetchone()[0], 0
        )

    def test_robots_404_allows_feed_request(self) -> None:
        # В routes нет ROBOTS_URL, поэтому FakeClient вернёт 404.
        routes = {
            FEED_URL: (200, make_rss([make_entry(1)]), {"Content-Type": "application/rss+xml"}),
        }
        client = FakeClient(routes)
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(self.conn, client=client, verbose=False)

        self.assertEqual(stats.new, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(client.calls, [ROBOTS_URL, FEED_URL])

    def test_robots_fresh_cache_is_used_without_network(self) -> None:
        robots_text = "User-agent: *\nDisallow: /private/\n"
        db.save_robots_cache(self.conn, ROBOTS_URL, robots_text, iso_hours_ago(1))
        client = FakeClient({})

        policy = RobotsPolicy(
            self.conn,
            client,
            ttl_seconds=48 * 60 * 60,
            sleep=lambda _delay: self.fail("свежий кэш не должен вызывать sleep"),
        )
        decision = policy.check("Test Source", FEED_URL)

        self.assertTrue(decision.allowed)
        self.assertFalse(decision.used_fallback_cache)
        self.assertEqual(client.calls, [])
        blocked = policy.check("Test Source", "https://example.test/private/news")
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.error, "доступ запрещён robots.txt")
        self.assertEqual(client.calls, [])
        self.assertEqual(db.get_fetch_log(self.conn), [])

    def test_stale_robots_cache_is_refetched_and_replaced(self) -> None:
        old_robots = b"User-agent: *\nDisallow: /feed.xml\n"
        new_robots = b"User-agent: *\nAllow: /\n"
        old_fetched_at = iso_hours_ago(49)
        db.save_robots_cache(
            self.conn, ROBOTS_URL, old_robots.decode(), old_fetched_at
        )
        routes = {
            ROBOTS_URL: (200, new_robots, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        # Старый кэш запрещал /feed.xml; после перезагрузки лента должна загрузиться.
        self.assertEqual(stats.new, 1)
        self.assertEqual(stats.feeds_ok, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(client.calls, [ROBOTS_URL, FEED_URL])
        self.assertEqual(sleeps, [])
        cache_row = db.get_robots_cache(self.conn, ROBOTS_URL)
        self.assertEqual(cache_row["content"], new_robots.decode())
        self.assertNotEqual(cache_row["fetched_at"], old_fetched_at)
        self.assertEqual(db.get_fetch_log(self.conn), [])

    def test_robots_network_error_uses_fallback_cache_and_logs(self) -> None:
        old_robots = "User-agent: *\nAllow: /\n"
        old_fetched_at = iso_hours_ago(49)
        db.save_robots_cache(self.conn, ROBOTS_URL, old_robots, old_fetched_at)
        routes = {
            ROBOTS_URL: (
                503,
                b"Service Unavailable",
                {"Content-Type": "text/plain"},
            ),
            FEED_URL: (
                200,
                make_rss([make_entry(1), make_entry(2)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        self.assertEqual(stats.new, 2)
        self.assertEqual(stats.feeds_ok, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(
            client.calls, [ROBOTS_URL, ROBOTS_URL, ROBOTS_URL, FEED_URL]
        )
        self.assertEqual(sleeps, [4.0, 4.0])
        self.assertEqual(len(stats.fallbacks), 1)
        self.assertIn("HTTP 503", stats.fallbacks[0].error)
        self.assertIn("попыток: 3", stats.fallbacks[0].error)

        # Старый кэш не перезаписан и продолжает использоваться.
        cache_row = db.get_robots_cache(self.conn, ROBOTS_URL)
        self.assertEqual(cache_row["content"], old_robots)
        self.assertEqual(cache_row["fetched_at"], old_fetched_at)

        log_rows = db.get_fetch_log(self.conn)
        self.assertEqual(len(log_rows), 1)
        log = log_rows[0]
        self.assertEqual(log["source"], "Test Source")
        self.assertEqual(log["stage"], "robots")
        self.assertEqual(log["used_fallback_cache"], 1)
        self.assertIn("HTTP 503", log["error"])
        self.assertIn("используется старый кэш", log["error"])
        self.assertTrue(log["created_at"].endswith("+00:00"))

    def test_invalid_robots_response_falls_back_to_old_cache(self) -> None:
        old_robots = "User-agent: *\nAllow: /\n"
        db.save_robots_cache(self.conn, ROBOTS_URL, old_robots, iso_hours_ago(50))
        routes = {
            ROBOTS_URL: (
                200,
                b"<html><body>temporary error page</body></html>",
                {"Content-Type": "text/html; charset=utf-8"},
            ),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        self.assertEqual(stats.new, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(client.calls.count(ROBOTS_URL), 3)
        self.assertEqual(sleeps, [4.0, 4.0])
        self.assertIn("невалидный ответ", stats.fallbacks[0].error)
        cache_row = db.get_robots_cache(self.conn, ROBOTS_URL)
        self.assertEqual(cache_row["content"], old_robots)
        log = db.get_fetch_log(self.conn)[0]
        self.assertEqual(log["used_fallback_cache"], 1)
        self.assertEqual(log["stage"], "robots")

    def test_missing_cache_failure_skips_only_broken_source(self) -> None:
        bad_feed = "https://bad.test/rss.xml"
        bad_robots = "https://bad.test/robots.txt"
        db.seed_sources(
            self.conn,
            [
                {
                    "name": "Bad Source",
                    "rss_url": bad_feed,
                    "site_url": "https://bad.test/",
                }
            ],
        )
        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
            bad_robots: (503, b"down", {"Content-Type": "text/plain"}),
        }
        client = FakeClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        self.assertEqual(stats.new, 1)
        self.assertEqual(stats.feeds_ok, 1)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(len(stats.failures), 1)
        self.assertEqual(stats.failures[0].source, "Bad Source")
        self.assertEqual(stats.failures[0].stage, "robots")
        self.assertNotIn(bad_feed, client.calls)
        self.assertEqual(sleeps, [4.0, 4.0])

        log_rows = db.get_fetch_log(self.conn)
        self.assertEqual(len(log_rows), 1)
        self.assertEqual(log_rows[0]["source"], "Bad Source")
        self.assertEqual(log_rows[0]["stage"], "robots")
        self.assertEqual(log_rows[0]["used_fallback_cache"], 0)
        self.assertIn("HTTP 503", log_rows[0]["error"])

    def test_robots_timeout_is_retried_then_fails_without_cache(self) -> None:
        client = FakeClient(
            {
                ROBOTS_URL: FetchError("сетевая ошибка: Read timed out"),
                FEED_URL: (
                    200,
                    make_rss([make_entry(1)]),
                    {"Content-Type": "application/rss+xml"},
                ),
            }
        )
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        self.assertEqual(stats.received, 0)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(client.calls, [ROBOTS_URL, ROBOTS_URL, ROBOTS_URL])
        self.assertEqual(sleeps, [4.0, 4.0])
        self.assertIn("Read timed out", stats.failures[0].error)
        log = db.get_fetch_log(self.conn)[0]
        self.assertEqual(log["stage"], "robots")
        self.assertEqual(log["used_fallback_cache"], 0)

    def test_rss_error_is_logged_with_stage_rss(self) -> None:
        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (500, b"Server Error", {"Content-Type": "text/plain"}),
        }
        client = FakeClient(routes)
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(self.conn, client=client, verbose=False)

        self.assertEqual(stats.received, 0)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(stats.failures[0].stage, "rss")
        self.assertIn("HTTP 500", stats.failures[0].error)
        log = db.get_fetch_log(self.conn)[0]
        self.assertEqual(log["source"], "Test Source")
        self.assertEqual(log["stage"], "rss")
        self.assertEqual(log["used_fallback_cache"], 0)
        self.assertIn("HTTP 500", log["error"])

    def test_polite_pause_between_sources_uses_settings(self) -> None:
        second = {
            "name": "Second Source",
            "rss_url": "https://second.test/feed.xml",
            "site_url": "https://second.test/",
        }
        db.seed_sources(self.conn, [second])
        db.set_setting(self.conn, "polite_pause_sec", "2")
        routes = {
            ROBOTS_URL: (200, ROBOTS_ALLOW, {"Content-Type": "text/plain"}),
            FEED_URL: (
                200,
                make_rss([make_entry(1)]),
                {"Content-Type": "application/rss+xml"},
            ),
            "https://second.test/robots.txt": (
                200,
                ROBOTS_ALLOW,
                {"Content-Type": "text/plain"},
            ),
            "https://second.test/feed.xml": (
                200,
                make_rss([make_entry(2)]),
                {"Content-Type": "application/rss+xml"},
            ),
        }
        client = FakeClient(routes)
        sleeps: list[float] = []
        with redirect_stdout(io.StringIO()):
            stats = run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )

        self.assertEqual(stats.new, 2)
        self.assertEqual(stats.feeds_ok, 2)
        self.assertEqual(sleeps, [2.0])

        db.set_setting(self.conn, "polite_pause_sec", "0")
        sleeps = []
        with redirect_stdout(io.StringIO()):
            run_fetch(
                self.conn, client=client, sleep=sleeps.append, verbose=False
            )
        self.assertEqual(sleeps, [])

    def test_conditional_get_saves_validators_and_handles_304(self) -> None:
        entries = [make_entry(i) for i in range(1, 4)]
        etag = '"feed-v1"'
        last_modified = "Thu, 24 Dec 2026 12:00:00 GMT"
        first, _ = self.fetch(
            entries,
            feed_headers={"ETag": etag, "Last-Modified": last_modified},
        )
        self.assertEqual(first.new, 3)

        source = self.conn.execute(
            "SELECT etag, last_modified FROM sources WHERE id = 1"
        ).fetchone()
        self.assertEqual(source["etag"], etag)
        self.assertEqual(source["last_modified"], last_modified)

        routes = {
            FEED_URL: (
                304,
                b"",
                {"ETag": etag, "Last-Modified": last_modified},
            ),
        }
        client = FakeClient(routes)
        out = io.StringIO()
        with redirect_stdout(out):
            stats = run_fetch(self.conn, client=client, verbose=True)

        self.assertIn("[RSS] Test Source: 304 Not Modified", out.getvalue())
        self.assertEqual(stats.received, 0)
        self.assertEqual(stats.new, 0)
        self.assertEqual(stats.skipped, 0)
        self.assertEqual(stats.feeds_ok, 1)
        self.assertEqual(stats.feeds_failed, 0)
        self.assertEqual(stats.not_modified, 1)
        self.assertEqual(client.calls, [FEED_URL])
        self.assertEqual(
            client.request_headers[0],
            {
                "If-None-Match": etag,
                "If-Modified-Since": last_modified,
            },
        )
        self.assertEqual(client.bytes_downloaded, 0)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM articles").fetchone()[0], 3
        )
        # После 304 валидаторы не затираются.
        source = self.conn.execute(
            "SELECT etag, last_modified FROM sources WHERE id = 1"
        ).fetchone()
        self.assertEqual(source["etag"], etag)
        self.assertEqual(source["last_modified"], last_modified)

    def test_conditional_get_updates_validators_on_200(self) -> None:
        first, _ = self.fetch(
            [make_entry(1)],
            feed_headers={
                "ETag": '"v1"',
                "Last-Modified": "Thu, 24 Dec 2026 12:00:00 GMT",
            },
        )
        self.assertEqual(first.new, 1)

        new_etag = '"v2"'
        new_last_modified = "Fri, 25 Dec 2026 09:30:00 GMT"
        second, client = self.fetch(
            [make_entry(1), make_entry(2)],
            feed_headers={
                "ETag": new_etag,
                "Last-Modified": new_last_modified,
            },
        )
        self.assertEqual(second.new, 1)
        self.assertEqual(
            client.request_headers[-1],
            {
                "If-None-Match": '"v1"',
                "If-Modified-Since": "Thu, 24 Dec 2026 12:00:00 GMT",
            },
        )
        source = self.conn.execute(
            "SELECT etag, last_modified FROM sources WHERE id = 1"
        ).fetchone()
        self.assertEqual(source["etag"], new_etag)
        self.assertEqual(source["last_modified"], new_last_modified)

    def test_feed_without_validators_works_as_before(self) -> None:
        first, _ = self.fetch([make_entry(1)])
        self.assertEqual(first.new, 1)
        source = self.conn.execute(
            "SELECT etag, last_modified FROM sources WHERE id = 1"
        ).fetchone()
        self.assertIsNone(source["etag"])
        self.assertIsNone(source["last_modified"])

        second, client = self.fetch([make_entry(2)])
        self.assertEqual(second.new, 1)
        self.assertEqual(client.request_headers[-1], {})
        self.assertEqual(second.bytes_downloaded, len(make_rss([make_entry(2)])))

    def test_source_fetch_limit_values(self) -> None:
        entries = [make_entry(i) for i in range(1, 61)]
        for limit in (0, 1, 10, 50):
            with self.subTest(limit=limit):
                self.conn.execute("DELETE FROM articles")
                self.conn.execute(
                    "UPDATE sources SET fetch_limit = ? WHERE id = 1", (limit,)
                )
                self.conn.commit()
                stats, client = self.fetch(entries)
                expected = min(limit, len(entries))
                self.assertEqual(stats.received, expected)
                self.assertEqual(stats.new, expected)
                if limit == 0:
                    self.assertEqual(client.calls, [])
                    self.assertTrue(stats.sources[0]["disabled"])
                else:
                    self.assertIn(FEED_URL, client.calls)
                guids = [
                    row["guid"]
                    for row in self.conn.execute(
                        "SELECT guid FROM articles ORDER BY id"
                    ).fetchall()
                ]
                self.assertEqual(
                    guids, [f"guid-{i}" for i in range(1, expected + 1)]
                )

    def test_source_limit_validation_and_defaults(self) -> None:
        row = self.conn.execute(
            "SELECT fetch_limit FROM sources WHERE id = 1"
        ).fetchone()
        self.assertEqual(row["fetch_limit"], 10)
        self.assertTrue(db.update_source_limit(self.conn, 1, 0))
        self.assertTrue(db.update_source_limit(self.conn, 1, 50))
        self.assertFalse(db.update_source_limit(self.conn, 999, 5))
        for bad in (-1, 51, 1.5, True, "10"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    db.update_source_limit(self.conn, 1, bad)  # type: ignore[arg-type]

    def test_new_sources_are_seeded_with_defaults(self) -> None:
        import config

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        conn = db.connect(Path(temp.name) / "sources.db")
        self.addCleanup(conn.close)
        db.init_db(conn)
        db.seed_sources(conn)
        rows = {row["rss_url"]: row for row in db.get_sources(conn)}
        self.assertIn("https://overclockers.ru/rss/news.rss", rows)
        self.assertIn("https://shazoo.ru/feed/rss", rows)
        self.assertIn("https://www.igromania.ru/rss/news.xml", rows)
        for url in (
            "https://overclockers.ru/rss/news.rss",
            "https://shazoo.ru/feed/rss",
            "https://www.igromania.ru/rss/news.xml",
        ):
            self.assertEqual(rows[url]["fetch_limit"], 10)
            self.assertIsNone(rows[url]["etag"])
            self.assertIsNone(rows[url]["last_modified"])
        config_urls = {source["rss_url"] for source in config.SOURCES}
        self.assertTrue(
            {
                "https://overclockers.ru/rss/news.rss",
                "https://shazoo.ru/feed/rss",
                "https://www.igromania.ru/rss/news.xml",
            }.issubset(config_urls)
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
