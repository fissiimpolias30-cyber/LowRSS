#!/usr/bin/env python3
"""Тесты локального веб-интерфейса: /, /api/articles, /api/refresh, /api/status."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import config
import db
import list as list_module
from fetch import FetchError, HttpResponse
from web import (
    NetStatMonitor,
    RefreshManager,
    ServerLogger,
    create_server,
    describe_last_result,
    estimate_reading_time,
    format_netstat_status,
    parse_proc_net_dev,
)

SOURCE_URL = "https://example.test/"
FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures"

PROC_NET_DEV_HEADER = (
    "Inter-|   Receive                                                |  Transmit\n"
    " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
)
PROC_NET_DEV_SAMPLE_1 = PROC_NET_DEV_HEADER + (
    "    lo: 999999 1 0 0 0 0 0 0 999999 1 0 0 0 0 0 0\n"
    "  eth0: 1000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n"
    " wlan0: 500 1 0 0 0 0 0 0 700 1 0 0 0 0 0 0\n"
)
PROC_NET_DEV_SAMPLE_2 = PROC_NET_DEV_HEADER + (
    "    lo: 999999 1 0 0 0 0 0 0 999999 1 0 0 0 0 0 0\n"
    "  eth0: 3048 1 0 0 0 0 0 0 4048 1 0 0 0 0 0 0\n"
    " wlan0: 500 1 0 0 0 0 0 0 700 1 0 0 0 0 0 0\n"
)


class FakeArticleClient:
    """Подменяет HTTP-клиент для загрузки HTML статей в тестах."""

    def __init__(
        self,
        routes: dict[
            str,
            tuple[int, bytes, dict[str, str]]
            | Exception
            | list[tuple[int, bytes, dict[str, str]] | Exception],
        ],
        calls: list[str],
    ) -> None:
        self.routes = routes
        self.calls = calls

    def get(self, url: str) -> HttpResponse:
        self.calls.append(url)
        route = self.routes.get(url)
        if route is None:
            return HttpResponse(url, 404, b"", {})
        if isinstance(route, list):
            outcome = route.pop(0) if len(route) > 1 else route[0]
        else:
            outcome = route
        if isinstance(outcome, Exception):
            raise outcome
        status, body, headers = outcome
        return HttpResponse(url, status, body, headers)

    def close(self) -> None:
        pass


class WebSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "web.db"

        conn = db.connect(self.db_path)
        try:
            db.init_db(conn)
            db.seed_sources(
                conn,
                [
                    {
                        "name": "Тест Источник",
                        "rss_url": "https://example.test/rss.xml",
                        "site_url": SOURCE_URL,
                    }
                ],
            )
            source_id = conn.execute("SELECT id FROM sources").fetchone()[0]
            fetched_at = "2026-12-25T00:00:00+00:00"
            articles = [
                {
                    "source_id": source_id,
                    "guid": "old-1",
                    "url": "https://example.test/news/old",
                    "title": "Старая новость",
                    "summary": "Краткое описание старой новости.",
                    "published_at": "2026-12-23T10:00:00+00:00",
                    "fetched_at": fetched_at,
                    "content_text": None,
                    "image_urls_json": '["https://example.test/old.jpg"]',
                    "comments_count": 5,
                    "reactions_json": "{}",
                },
                {
                    "source_id": source_id,
                    "guid": "new-1",
                    "url": "https://example.test/news/new?x=1&y=2",
                    "title": "Свежая <новость> & тест",
                    "summary": "",
                    "published_at": "2026-12-24T12:30:00+00:00",
                    "fetched_at": fetched_at,
                    "content_text": None,
                    "image_urls_json": "[]",
                    "comments_count": None,
                    "reactions_json": "{}",
                },
            ]
            for article in articles:
                self.assertTrue(db.insert_article(conn, article))
        finally:
            conn.close()

        self.runner_started = threading.Event()
        self.runner_release = threading.Event()
        self.runner_calls: list[Path] = []

        def fake_runner(db_path: Path) -> dict[str, Any]:
            self.runner_calls.append(Path(db_path))
            self.runner_started.set()
            if not self.runner_release.wait(timeout=5):
                return {"ok": False, "error": "fake runner timeout"}
            conn = db.connect(db_path)
            try:
                source_id = conn.execute("SELECT id FROM sources").fetchone()[0]
                db.insert_article(
                    conn,
                    {
                        "source_id": source_id,
                        "guid": "fresh-1",
                        "url": "https://example.test/news/fresh",
                        "title": "Новость после обновления",
                        "summary": "Добавлена фоновым fetch.",
                        "published_at": "2026-12-24T13:00:00+00:00",
                        "fetched_at": "2026-12-25T00:00:01+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            finally:
                conn.close()
            return {
                "ok": True,
                "received": 1,
                "new": 1,
                "skipped": 0,
                "bytes_downloaded": 100,
                "requests": 1,
                "duration": 0.01,
                "feeds_ok": 1,
                "feeds_failed": 0,
                "failures": [],
                "fallbacks": [],
            }

        self.fake_runner = fake_runner
        self.netstat_proc = Path(self.tmp.name) / "proc_net_dev"
        self.netstat_proc.write_text(PROC_NET_DEV_SAMPLE_1, encoding="utf-8")
        self.netstat_now = 100.0
        self.netstat = NetStatMonitor(
            self.netstat_proc,
            "auto",
            clock=lambda: self.netstat_now,
        )
        self.article_routes: dict[str, Any] = {}
        self.article_calls: list[str] = []
        self.article_sleeps: list[float] = []
        self.image_routes: dict[
            str, tuple[int, bytes, dict[str, str]] | Exception
        ] = {}
        self.image_calls: list[str] = []
        self.image_cache_dir = Path(self.tmp.name) / "image_cache"
        self.backup_dir = Path(self.tmp.name) / "backups"

        def fake_image_fetcher(
            url: str, *, timeout: float, user_agent: str
        ) -> HttpResponse:
            self.image_calls.append(url)
            route = self.image_routes.get(url)
            if route is None:
                return HttpResponse(url, 404, b"", {})
            if isinstance(route, Exception):
                raise route
            status_code, body, headers = route
            return HttpResponse(url, status_code, body, headers)

        self.fake_image_fetcher = fake_image_fetcher
        self.log_buffer = io.StringIO()
        self.logger = ServerLogger(
            self.log_buffer, is_tty=True, lock=threading.Lock()
        )
        self.server = create_server(
            "127.0.0.1",
            0,
            self.db_path,
            runner=fake_runner,
            quiet=True,
            netstat=self.netstat,
            article_client_factory=lambda: FakeArticleClient(
                self.article_routes, self.article_calls
            ),
            article_sleep=lambda delay: self.article_sleeps.append(delay),
            image_cache_dir=self.image_cache_dir,
            image_proxy_url="",
            image_fetcher=fake_image_fetcher,
            logger=self.logger,
            backup_dir=self.backup_dir,
        )
        self.port = self.server.server_port
        self.server_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.server_thread.start()

    def tearDown(self) -> None:
        self.runner_release.set()
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        *,
        port: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection(
            "127.0.0.1", port or self.port, timeout=5
        )
        try:
            request_headers = dict(headers or {})
            if body is not None:
                request_headers["Content-Length"] = str(len(body))
            connection.request(
                method, path, body=body, headers=request_headers
            )
            response = connection.getresponse()
            payload = response.read()
            response_headers = {k.lower(): v for k, v in response.getheaders()}
            return response.status, response_headers, payload
        finally:
            connection.close()

    def get_json(self, path: str) -> tuple[int, dict[str, Any]]:
        status, _headers, body = self.request("GET", path)
        return status, json.loads(body.decode("utf-8"))

    def test_index_returns_200_and_articles_from_db(self) -> None:
        status, headers, body = self.request("GET", "/")

        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        text = body.decode("utf-8")
        self.assertIn("Свежая &lt;новость&gt; &amp; тест", text)
        self.assertIn("Старая новость", text)
        # Сортировка по published_at DESC: свежая статья выше старой.
        self.assertLess(
            text.index("Свежая &lt;новость&gt; &amp; тест"),
            text.index("Старая новость"),
        )
        self.assertIn('target="_blank"', text)
        self.assertIn('rel="noopener noreferrer"', text)
        self.assertIn(
            'href="https://example.test/news/new?x=1&amp;y=2"', text
        )
        self.assertIn("Краткое описание старой новости.", text)
        self.assertEqual(text.count("<p class=\"summary\">"), 1)
        self.assertIn("Комментарии: 5", text)
        self.assertIn("Комментарии: N/A", text)
        self.assertIn('class="comments-button"', text)
        self.assertIn("Место для изображения", text)
        self.assertIn(f"LowRSS v{config.APP_VERSION}", text)
        self.assertNotIn("<img", text.lower())
        self.assertIn("Обновить", text)
        self.assertIn('id="refresh-btn"', text)
        self.assertIn('id="theme-toggle"', text)
        self.assertIn("lowrss-theme", text)
        self.assertIn("prefers-color-scheme", text)
        self.assertIn('/static/style.css', text)
        self.assertIn('/static/app.js', text)
        self.assertIn('href="/settings"', text)
        self.assertIn("Настройки источников", text)
        self.assertNotIn("cdn.", text.lower())
        self.assertNotIn("fonts.googleapis", text.lower())

    def test_settings_page_and_api_sources(self) -> None:
        status, headers, body = self.request("GET", "/settings")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        text = body.decode("utf-8")
        self.assertIn("Настройки источников", text)
        self.assertIn("Тест Источник", text)
        self.assertIn("Для проверки одного URL ставьте 1", text)
        self.assertIn('min="0" max="50"', text)
        self.assertIn('value="10"', text)
        self.assertIn("source-limit-form", text)
        self.assertIn("lowrss-theme", text)
        self.assertIn(f"LowRSS v{config.APP_VERSION}", text)

        status, data = self.get_json("/api/sources")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        source = data["sources"][0]
        self.assertEqual(source["name"], "Тест Источник")
        self.assertEqual(source["fetch_limit"], 10)
        self.assertIsNone(source["etag"])
        self.assertIsNone(source["last_modified"])

    def test_patch_and_post_source_limit_update(self) -> None:
        for value in (0, 1, 50):
            body = json.dumps({"fetch_limit": value}).encode("utf-8")
            status, _headers, raw = self.request(
                "PATCH", "/api/sources/1", body=body
            )
            payload = json.loads(raw.decode("utf-8"))
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["fetch_limit"], value)
            self.assertEqual(payload["source"]["fetch_limit"], value)
            conn = db.connect(self.db_path)
            try:
                row = db.get_source(conn, 1)
            finally:
                conn.close()
            assert row is not None
            self.assertEqual(row["fetch_limit"], value)

        status, _headers, raw = self.request(
            "POST",
            "/api/sources/1/limit",
            body=json.dumps({"fetch_limit": 7}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["fetch_limit"], 7)

    def test_source_limit_validation_and_404(self) -> None:
        bad_payloads = [
            b"",
            b"not json",
            b"{}",
            b'{"fetch_limit": -1}',
            b'{"fetch_limit": 51}',
            b'{"fetch_limit": "10"}',
            b'{"fetch_limit": true}',
            b'{"fetch_limit": 1.5}',
        ]
        for body in bad_payloads:
            with self.subTest(body=body):
                status, _headers, raw = self.request(
                    "PATCH", "/api/sources/1", body=body
                )
                self.assertEqual(status, 400)
                payload = json.loads(raw.decode("utf-8"))
                self.assertIn("error", payload)

        status, _headers, raw = self.request(
            "PATCH",
            "/api/sources/999",
            body=b'{"fetch_limit": 1}',
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "source not found")

    def test_create_source_validation_and_duplicate_conflict(self) -> None:
        payload = {
            "name": "  Новый источник  ",
            "rss_url": " https://new.example/rss.xml ",
        }
        status, _headers, raw = self.request(
            "POST",
            "/api/sources",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        source = data["source"]
        self.assertEqual(source["name"], "Новый источник")
        self.assertEqual(source["rss_url"], "https://new.example/rss.xml")
        self.assertEqual(source["site_url"], "https://new.example/")
        self.assertEqual(source["fetch_limit"], 10)
        self.assertFalse(source["disabled"])

        status, data = self.get_json("/api/sources")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)

        status, _headers, raw = self.request(
            "POST",
            "/api/sources",
            body=json.dumps(
                {
                    "name": "Выключенный",
                    "rss_url": "https://off.example/feed",
                    "site_url": "https://off.example/news",
                    "fetch_limit": 0,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)
        created = json.loads(raw.decode("utf-8"))["source"]
        self.assertEqual(created["fetch_limit"], 0)
        self.assertTrue(created["disabled"])
        self.assertEqual(created["site_url"], "https://off.example/news")

        status, _headers, raw = self.request(
            "POST",
            "/api/sources",
            body=json.dumps(
                {
                    "name": "Дубль",
                    "rss_url": "https://new.example/rss.xml",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 409)
        conflict = json.loads(raw.decode("utf-8"))
        self.assertIn("уже существует", conflict["error"])
        self.assertEqual(conflict["field"], "rss_url")

        bad_payloads = [
            b"",
            b"not json",
            json.dumps({"name": "", "rss_url": "https://a.example/rss"}).encode(),
            json.dumps({"name": "A"}).encode(),
            json.dumps({"name": "A", "rss_url": "ftp://a.example/rss"}).encode(),
            json.dumps({"name": "A", "rss_url": "javascript:alert(1)"}).encode(),
            json.dumps(
                {
                    "name": "A",
                    "rss_url": "https://a.example/rss",
                    "site_url": "not-a-url",
                }
            ).encode(),
            json.dumps(
                {
                    "name": "A",
                    "rss_url": "https://a.example/rss",
                    "fetch_limit": -1,
                }
            ).encode(),
            json.dumps(
                {
                    "name": "A",
                    "rss_url": "https://a.example/rss",
                    "fetch_limit": 51,
                }
            ).encode(),
            json.dumps(
                {
                    "name": "A",
                    "rss_url": "https://a.example/rss",
                    "fetch_limit": "10",
                }
            ).encode(),
            json.dumps(
                {
                    "name": "A",
                    "rss_url": "https://a.example/rss",
                    "fetch_limit": True,
                }
            ).encode(),
        ]
        for body in bad_payloads:
            with self.subTest(body=body):
                status, _headers, raw = self.request(
                    "POST",
                    "/api/sources",
                    body=body,
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(raw.decode("utf-8")))

        status, data = self.get_json("/api/sources")
        self.assertEqual(data["count"], 3)

    def test_settings_source_management_controls_and_disabled_badge(self) -> None:
        status, _headers, body = self.request("GET", "/settings")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('id="add-source-form"', text)
        self.assertIn('id="import-sources-form"', text)
        self.assertIn('/api/sources/export?format=opml', text)
        self.assertIn('/api/sources/export?format=json', text)
        self.assertIn("delete-source-button", text)
        self.assertIn('data-source-name="Тест Источник"', text)
        self.assertIn(
            '<span class="source-disabled-badge" hidden>отключён</span>',
            text,
        )
        self.assertIn("name=\"name\"", text)
        self.assertIn("name=\"rss_url\"", text)
        self.assertIn("name=\"site_url\"", text)

        status, _headers, raw = self.request(
            "PATCH",
            "/api/sources/1",
            body=b'{"fetch_limit": 0}',
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["fetch_limit"], 0)

        status, _headers, body = self.request("GET", "/settings")
        text = body.decode("utf-8")
        self.assertIn("source-limit-form is-disabled", text)
        self.assertIn(
            '<span class="source-disabled-badge">отключён</span>', text
        )

    def test_delete_source_removes_articles_fts_and_robots_cache(self) -> None:
        conn = db.connect(self.db_path)
        try:
            source_ids = [
                int(row["id"]) for row in db.get_sources(conn)
            ]
            self.assertEqual(len(source_ids), 1)
            source1_id = source_ids[0]
            source2_row = db.create_source(
                conn,
                name="Другой источник",
                rss_url="https://other.example/rss.xml",
                site_url="https://other.example/",
                fetch_limit=10,
            )
            source2_id = int(source2_row["id"])
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": source2_id,
                        "guid": "other-1",
                        "url": "https://other.example/news/1",
                        "title": "Другая новость",
                        "summary": "Описание другой новости.",
                        "published_at": "2026-12-24T14:00:00+00:00",
                        "fetched_at": "2026-12-25T00:00:00+00:00",
                        "content_text": "Текст другой новости.",
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            )
            source1_article_ids = [
                int(row["id"])
                for row in conn.execute(
                    "SELECT id FROM articles WHERE source_id = ?",
                    (source1_id,),
                ).fetchall()
            ]
            self.assertEqual(len(source1_article_ids), 2)
            other_article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE source_id = ?",
                    (source2_id,),
                ).fetchone()[0]
            )
            fetched_at = "2026-12-25T00:00:00+00:00"
            db.save_robots_cache(
                conn,
                "https://example.test/robots.txt",
                "User-agent: *\nAllow: /",
                fetched_at,
            )
            db.save_robots_cache(
                conn,
                "https://other.example/robots.txt",
                "User-agent: *\nAllow: /",
                fetched_at,
            )
        finally:
            conn.close()

        status, _headers, raw = self.request(
            "DELETE", f"/api/sources/{source1_id}"
        )
        self.assertEqual(status, 400)
        self.assertIn("confirm=1", json.loads(raw.decode("utf-8"))["error"])

        status, _headers, raw = self.request(
            "DELETE", "/api/sources/999?confirm=1"
        )
        self.assertEqual(status, 404)

        status, _headers, raw = self.request(
            "DELETE", f"/api/sources/{source1_id}?confirm=1"
        )
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["source_id"], source1_id)
        self.assertEqual(data["deleted"]["articles"], 2)
        self.assertEqual(data["deleted"]["fts_rows"], 2)
        self.assertEqual(data["deleted"]["robots_cache"], 1)

        conn = db.connect(self.db_path)
        try:
            self.assertIsNone(db.get_source(conn, source1_id))
            self.assertIsNotNone(db.get_source(conn, source2_id))
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM articles WHERE source_id = ?",
                    (source1_id,),
                ).fetchone()[0],
                0,
            )
            placeholders = ",".join("?" for _ in source1_article_ids)
            self.assertEqual(
                conn.execute(
                    f"SELECT COUNT(*) FROM articles_fts WHERE rowid IN ({placeholders})",
                    source1_article_ids,
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM articles_fts WHERE rowid = ?",
                    (other_article_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM articles WHERE source_id = ?",
                    (source2_id,),
                ).fetchone()[0],
                1,
            )
            robots_urls = {
                row["robots_url"]
                for row in conn.execute(
                    "SELECT robots_url FROM robots_cache"
                ).fetchall()
            }
            self.assertEqual(robots_urls, {"https://other.example/robots.txt"})
            self.assertEqual(
                [item["title"] for item in db.search_articles(conn, query="Старая")],
                [],
            )
            self.assertEqual(
                [item["title"] for item in db.search_articles(conn, query="Другая")],
                ["Другая новость"],
            )
        finally:
            conn.close()

    def test_export_sources_json_and_opml(self) -> None:
        status, _headers, _raw = self.request(
            "PATCH", "/api/sources/1", body=b'{"fetch_limit": 3}'
        )
        self.assertEqual(status, 200)
        status, _headers, raw = self.request(
            "POST",
            "/api/sources",
            body=json.dumps(
                {
                    "name": "Второй <источник>",
                    "rss_url": "https://second.example/feed",
                    "site_url": "https://second.example/news/",
                    "fetch_limit": 0,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)

        status, headers, raw = self.request(
            "GET", "/api/sources/export?format=json"
        )
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertIn("attachment", headers.get("content-disposition", ""))
        exported = json.loads(raw.decode("utf-8"))
        self.assertEqual(exported["version"], 1)
        self.assertEqual(len(exported["sources"]), 2)
        self.assertEqual(
            exported["sources"][0],
            {
                "name": "Тест Источник",
                "rss_url": "https://example.test/rss.xml",
                "site_url": SOURCE_URL,
                "fetch_limit": 3,
            },
        )
        self.assertEqual(
            exported["sources"][1]["name"], "Второй <источник>"
        )
        self.assertEqual(exported["sources"][1]["fetch_limit"], 0)

        status, headers, raw = self.request(
            "GET", "/api/sources/export?format=opml"
        )
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/x-opml"))
        self.assertIn("attachment", headers.get("content-disposition", ""))
        text = raw.decode("utf-8")
        self.assertIn("<opml", text)
        self.assertIn('xmlUrl="https://example.test/rss.xml"', text)
        self.assertIn('htmlUrl="https://second.example/news/"', text)
        self.assertIn('fetchLimit="3"', text)
        self.assertIn('fetchLimit="0"', text)
        self.assertIn("Второй &lt;источник&gt;", text)

        status, _headers, raw = self.request(
            "GET", "/api/sources/export?format=xml"
        )
        self.assertEqual(status, 400)
        self.assertIn("opml", json.loads(raw.decode("utf-8"))["error"])

    def test_import_sources_json_opml_and_multipart(self) -> None:
        json_payload = {
            "sources": [
                {
                    "name": "JSON Source",
                    "rss_url": "https://json.example/rss",
                    "fetch_limit": "5",
                },
                {
                    "name": "JSON Source 2",
                    "rss_url": "https://json.example/rss2",
                    "site_url": "https://json.example/news",
                    "fetch_limit": 0,
                },
                {
                    "name": "Дубль существующего",
                    "rss_url": "https://example.test/rss.xml",
                },
                {
                    "name": "Дубль в файле",
                    "rss_url": "https://json.example/rss",
                },
                {
                    "name": "Плохой URL",
                    "rss_url": "ftp://bad.example/rss",
                },
                {
                    "name": "Плохой лимит",
                    "rss_url": "https://bad-limit.example/rss",
                    "fetch_limit": 51,
                },
            ]
        }
        status, _headers, raw = self.request(
            "POST",
            "/api/sources/import",
            body=json.dumps(json_payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["added"], 2)
        self.assertEqual(data["duplicates"], 2)
        self.assertEqual(data["skipped"], 2)
        self.assertEqual(len(data["errors"]), 2)
        self.assertEqual(data["report"]["added"], 2)
        self.assertEqual(data["report"]["duplicates"], 2)
        self.assertEqual(
            sorted(item["error"] for item in data["errors"]),
            sorted(
                [
                    "rss_url должен быть корректным http/https URL",
                    "fetch_limit должен быть целым числом от 0 до 50",
                ]
            ),
        )
        self.assertEqual(
            [item["name"] for item in data["sources"]],
            ["JSON Source", "JSON Source 2"],
        )
        self.assertEqual(data["sources"][0]["fetch_limit"], 5)
        self.assertEqual(data["sources"][0]["site_url"], "https://json.example/")
        self.assertEqual(data["sources"][1]["fetch_limit"], 0)

        opml_text = """<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0" xmlns:lowrss="https://lowrss.local/ns">
  <head><title>Test</title></head>
  <body>
    <outline text="Папка">
      <outline text="OPML New" title="OPML New" type="rss" xmlUrl="https://opml.example/rss" htmlUrl="https://opml.example/" lowrss:fetchLimit="7"/>
      <outline text="OPML Dup" type="rss" xmlUrl="https://json.example/rss"/>
    </outline>
    <outline text="Broken"/>
  </body>
</opml>
"""
        status, _headers, raw = self.request(
            "POST",
            "/api/sources/import",
            body=opml_text.encode("utf-8"),
            headers={"Content-Type": "text/x-opml"},
        )
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["added"], 1)
        self.assertEqual(data["duplicates"], 1)
        self.assertEqual(len(data["errors"]), 1)
        self.assertIn("rss_url", data["errors"][0]["error"])
        self.assertEqual(data["sources"][0]["name"], "OPML New")
        self.assertEqual(data["sources"][0]["fetch_limit"], 7)

        boundary = "----LowRSSTestBoundary"
        file_content = json.dumps(
            [
                {
                    "name": "Multipart Source",
                    "rss_url": "https://multipart.example/feed",
                    "fetch_limit": 4,
                }
            ],
            ensure_ascii=False,
        ).encode("utf-8")
        multipart_body = (
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; '
                'filename="sources.json"\r\n'
                "Content-Type: application/json\r\n\r\n"
            ).encode("utf-8")
            + file_content
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        status, _headers, raw = self.request(
            "POST",
            "/api/sources/import",
            body=multipart_body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}"
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["added"], 1)
        self.assertEqual(data["duplicates"], 0)
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["sources"][0]["name"], "Multipart Source")
        self.assertEqual(data["sources"][0]["fetch_limit"], 4)

        status, data = self.get_json("/api/sources")
        self.assertEqual(data["count"], 5)
        by_rss = {item["rss_url"]: item for item in data["sources"]}
        self.assertEqual(
            by_rss["https://multipart.example/feed"]["fetch_limit"], 4
        )
        self.assertEqual(by_rss["https://opml.example/rss"]["fetch_limit"], 7)

        for content_type, bad_body in (
            ("application/json", b"{not json"),
            ("text/x-opml", b"<opml><body>"),
            ("application/octet-stream", b"plain text"),
        ):
            with self.subTest(content_type=content_type):
                status, _headers, raw = self.request(
                    "POST",
                    "/api/sources/import",
                    body=bad_body,
                    headers={"Content-Type": content_type},
                )
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(raw.decode("utf-8")))

        status, _headers, raw = self.request(
            "POST",
            "/api/sources/import",
            body=json.dumps(
                [
                    {
                        "name": "Alias Source",
                        "xmlUrl": "https://alias.example/rss",
                        "htmlUrl": "https://alias.example/",
                        "fetchLimit": "6",
                    }
                ]
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["added"], 1)
        self.assertEqual(data["sources"][0]["fetch_limit"], 6)

    def test_health_returns_200_and_ok_json(self) -> None:
        status, headers, body = self.request("GET", "/health")

        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertEqual(
            json.loads(body.decode("utf-8")),
            {"status": "ok", "version": config.APP_VERSION},
        )

    def test_parse_proc_net_dev_sums_interfaces_except_lo(self) -> None:
        parsed = parse_proc_net_dev(PROC_NET_DEV_SAMPLE_1, "auto")

        self.assertEqual(parsed["rx_bytes"], 1500)
        self.assertEqual(parsed["tx_bytes"], 2700)
        self.assertEqual(sorted(parsed["interfaces"]), ["eth0", "wlan0"])

    def test_api_netstat_returns_200_and_speed(self) -> None:
        status, first = self.get_json("/api/netstat")
        self.assertEqual(status, 200)
        self.assertEqual(first["rx_bytes"], 1500)
        self.assertEqual(first["tx_bytes"], 2700)
        self.assertIn("rx_bps", first)
        self.assertIn("tx_bps", first)
        self.assertIn("rx_kib_s", first)
        self.assertIn("tx_kib_s", first)

        self.netstat_proc.write_text(PROC_NET_DEV_SAMPLE_2, encoding="utf-8")
        self.netstat_now += 2.0
        status, second = self.get_json("/api/netstat")
        self.assertEqual(status, 200)
        self.assertEqual(second["rx_bps"], 1024.0)
        self.assertEqual(second["tx_bps"], 1024.0)
        self.assertEqual(second["rx_kib_s"], 1.0)
        self.assertEqual(second["tx_kib_s"], 1.0)

    def _insert_opennet_article(self) -> int:
        html = (FIXTURES / "opennet_article.html").read_bytes()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        self.article_routes[article_url] = (
            200,
            html,
            {"Content-Type": "text/html; charset=utf-8"},
        )
        conn = db.connect(self.db_path)
        try:
            db.save_robots_cache(
                conn,
                "https://www.opennet.ru/robots.txt",
                "User-agent: *\nAllow: /\n",
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": "opennet-test-article",
                        "url": article_url,
                        "title": "Статья OpenNET для теста",
                        "summary": "Краткий анонс.",
                        "published_at": "2026-12-23T10:12:00+00:00",
                        "fetched_at": "2026-12-25T00:00:00+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            )
            article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'opennet-test-article'"
                ).fetchone()[0]
            )
        finally:
            conn.close()
        return article_id

    def _insert_igromania_article(
        self, *, cache_robots: bool = True
    ) -> tuple[int, str]:
        article_url = "https://www.igromania.ru/news/171006/unbeatable/"
        conn = db.connect(self.db_path)
        try:
            if cache_robots:
                db.save_robots_cache(
                    conn,
                    "https://www.igromania.ru/robots.txt",
                    "User-agent: *\nAllow: /\n",
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                )
            db.insert_article(
                conn,
                {
                    "source_id": 1,
                    "guid": "igromania-test-article",
                    "url": article_url,
                    "title": "Статья Igromania для теста",
                    "summary": "Анонс Igromania из RSS.",
                    "published_at": "2026-12-26T15:00:00+00:00",
                    "fetched_at": "2026-12-26T15:05:00+00:00",
                    "content_text": None,
                    "image_urls_json": "[]",
                    "comments_count": None,
                    "reactions_json": "{}",
                },
            )
            article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'igromania-test-article'"
                ).fetchone()[0]
            )
        finally:
            conn.close()
        return article_id, article_url

    def test_igromania_403_shows_rss_summary_and_caches_unavailable(self) -> None:
        article_id, article_url = self._insert_igromania_article()
        self.article_routes[article_url] = (403, b"forbidden", {})

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn(
            "Полный текст недоступен (HTTP 403). Показан анонс из RSS.",
            text,
        )
        self.assertIn("Открыть оригинал ↗", text)
        self.assertIn("Анонс Igromania из RSS.", text)
        self.assertIn(f'href="{article_url}"', text)
        self.assertEqual(self.article_calls, [article_url])

        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        self.assertEqual(row["article_error"], "HTTP 403")
        self.assertIsNone(row["article_fetched_at"])

        # Повторное открытие берёт признак недоступности из БД, без сети.
        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertEqual(self.article_calls, [article_url])

        # Ручной refresh делает одну попытку и снова кэширует 403.
        status, _headers, _body = self.request(
            "POST", f"/api/article/{article_id}/refresh"
        )
        self.assertEqual(status, 502)
        self.assertEqual(self.article_calls, [article_url, article_url])

    def test_igromania_robots_block_does_not_request_article(self) -> None:
        article_id, article_url = self._insert_igromania_article(
            cache_robots=False
        )
        robots_url = "https://www.igromania.ru/robots.txt"
        self.article_routes[robots_url] = (
            200,
            b"User-agent: *\nDisallow: /\n",
            {"Content-Type": "text/plain"},
        )

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn(
            "Полный текст недоступен (robots.txt). Показан анонс из RSS.",
            text,
        )
        self.assertIn("Анонс Igromania из RSS.", text)
        self.assertNotIn(article_url, self.article_calls)
        self.assertEqual(self.article_calls, [robots_url])

        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertEqual(self.article_calls, [robots_url])

    def test_manual_article_refresh_uses_single_attempt(self) -> None:
        article_id, article_url = self._insert_igromania_article()
        self.article_routes[article_url] = [
            FetchError("сетевая ошибка: Read timed out"),
            (200, b"<html><body>ok</body></html>", {}),
        ]

        status, _headers, _body = self.request(
            "POST", f"/api/article/{article_id}/refresh"
        )
        self.assertEqual(status, 502)
        self.assertEqual(self.article_calls, [article_url])
        self.assertEqual(self.article_sleeps, [])

    def test_overclockers_comments_fetch_static_page(self) -> None:
        article_url = (
            "https://overclockers.ru/world/show/143770/"
            "krupnyj-vetropark-verbnaya-ves-v-rostovskoj-oblasti-"
            "planirujut-zapustit-v-pervom-kvartale-2027-goda"
        )
        comments_url = (
            "https://overclockers.ru/comments/read"
            "?type=1&materialId=143770"
        )
        article_id = self._insert_cached_article(
            guid="overclockers-comments-test",
            title="Статья Overclockers",
            content_text="Текст статьи.",
            content_html="<p>Текст статьи.</p>",
            url=article_url,
        )
        self.article_routes[article_url] = (
            200,
            (FIXTURES / "overclockers_article.html").read_bytes(),
            {"Content-Type": "text/html; charset=utf-8"},
        )
        self.article_routes[comments_url] = (
            200,
            (FIXTURES / "overclockers_comments.html").read_bytes(),
            {"Content-Type": "text/html; charset=utf-8"},
        )

        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments"
        )
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertFalse(payload["cached"])
        self.assertTrue(payload["supported"])
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["comments"][0]["author"], "John Headon")
        self.assertIn(comments_url, self.article_calls)

    def test_article_page_fetches_once_caches_and_loads_comments(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"

        status, headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        text = body.decode("utf-8")
        self.assertIn("Статья OpenNET для теста", text)
        self.assertIn("Проект VioletOS развивает открытую мобильную платформу", text)
        self.assertIn("Место для изображения 1", text)
        self.assertIn("Место для изображения 2", text)
        self.assertIn("Оригинал ↗", text)
        self.assertIn(f'href="{article_url}"', text)
        self.assertIn("Загрузить комментарии", text)
        self.assertIn('id="theme-toggle"', text)
        self.assertIn("lowrss-theme", text)
        self.assertIn(f"LowRSS v{config.APP_VERSION}", text)
        self.assertNotIn("<img", text.lower())
        self.assertEqual(self.article_calls, [article_url])

        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        self.assertIsNotNone(row["article_fetched_at"])
        self.assertIsNone(row["comments_fetched_at"])
        self.assertIn("Проект VioletOS", row["content_text"])
        self.assertEqual(len(json.loads(row["image_urls_json"])), 2)
        self.assertEqual(row["comments_count"], 3)
        self.assertEqual(
            json.loads(row["reactions_json"]),
            {"plus": 16, "minus": 8, "score": 8},
        )

        # Повторное открытие не скачивает HTML заново.
        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertEqual(self.article_calls, [article_url])

        # Комментарии догружаются по POST и кэшируются.
        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments"
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertFalse(payload["cached"])
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["comments"][0]["author"], "ilnarildarovuch")
        self.assertEqual(
            payload["comments"][0]["rating"],
            {"plus": 28, "minus": 4, "score": 24},
        )
        self.assertEqual(self.article_calls, [article_url, article_url])

        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments"
        )
        second_payload = json.loads(body.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertTrue(second_payload["cached"])
        self.assertEqual(second_payload["count"], 3)
        self.assertEqual(self.article_calls, [article_url, article_url])

        # После кэширования страница показывает комментарии без кнопки загрузки.
        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("Этот проект ведь был написан с иронией", text)
        self.assertNotIn("load-comments-btn", text)
        self.assertEqual(self.article_calls, [article_url, article_url])

    def test_article_refresh_updates_html_and_logs_updated(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn('id="refresh-article-btn"', page)
        self.assertIn("Обновить статью", page)
        self.assertIn('id="comments"', page)
        self.assertIn('href="#comments"', page)
        self.assertEqual(self.article_calls, [article_url])

        original_html = self.article_routes[article_url][1]
        assert isinstance(original_html, bytes)
        self.article_routes[article_url] = (
            200,
            original_html.replace(b"VioletOS", b"VioletOS-Updated"),
            {"Content-Type": "text/html; charset=utf-8"},
        )
        status, headers, body = self.request(
            "POST", f"/api/article/{article_id}/refresh"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["article_id"], article_id)
        self.assertEqual(self.article_calls, [article_url, article_url])

        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        self.assertIn("VioletOS-Updated", row["content_text"])
        self.assertEqual(row["comments_count"], 3)
        self.assertEqual(
            json.loads(row["reactions_json"]),
            {"plus": 16, "minus": 8, "score": 8},
        )
        log_text = self.log_buffer.getvalue()
        self.assertIn("[ARTICLE]", log_text)
        self.assertIn("обновлено", log_text)

    def test_article_refresh_error_returns_502_and_logs_fetch_log(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        self.article_routes[article_url] = (500, b"error", {})

        status, headers, body = self.request(
            "POST", f"/api/article/{article_id}/refresh"
        )
        self.assertEqual(status, 502)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("error", payload)

        conn = db.connect(self.db_path)
        try:
            rows = db.get_fetch_log(conn, 10)
        finally:
            conn.close()
        self.assertTrue(
            any(
                item["stage"] == "article"
                and f"#{article_id}" in str(item["error"])
                for item in rows
            )
        )

    def test_article_comments_force_reloads_cache(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)

        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments"
        )
        self.assertEqual(status, 200)
        first = json.loads(body.decode("utf-8"))
        self.assertFalse(first["cached"])
        self.assertEqual(first["comments"][0]["author"], "ilnarildarovuch")
        self.assertEqual(self.article_calls, [article_url, article_url])

        original_html = self.article_routes[article_url][1]
        assert isinstance(original_html, bytes)
        self.article_routes[article_url] = (
            200,
            original_html.replace(
                b"ilnarildarovuch", b"new_comment_author"
            ),
            {"Content-Type": "text/html; charset=utf-8"},
        )
        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments"
        )
        self.assertEqual(status, 200)
        cached = json.loads(body.decode("utf-8"))
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["comments"][0]["author"], "ilnarildarovuch")
        self.assertEqual(self.article_calls, [article_url, article_url])

        status, _headers, body = self.request(
            "POST", f"/api/article/{article_id}/comments?force=1"
        )
        self.assertEqual(status, 200)
        forced = json.loads(body.decode("utf-8"))
        self.assertFalse(forced["cached"])
        self.assertEqual(forced["comments"][0]["author"], "new_comment_author")
        self.assertEqual(
            self.article_calls, [article_url, article_url, article_url]
        )

        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        saved = json.loads(row["comments_json"])
        self.assertEqual(saved[0]["author"], "new_comment_author")

    def test_article_fetch_retries_network_error(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        html = (FIXTURES / "opennet_article.html").read_bytes()
        self.article_routes[article_url] = [
            FetchError("сетевая ошибка: Read timed out"),
            FetchError("сетевая ошибка: Read timed out"),
            (200, html, {"Content-Type": "text/html; charset=utf-8"}),
        ]

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertIn(
            "Проект VioletOS развивает открытую мобильную платформу",
            body.decode("utf-8"),
        )
        self.assertEqual(
            self.article_calls, [article_url, article_url, article_url]
        )
        self.assertEqual(self.article_sleeps, [3.0, 3.0])

    def test_article_fetch_network_error_logs_stage_article(self) -> None:
        article_id = self._insert_opennet_article()
        article_url = "https://www.opennet.ru/opennews/art.shtml?num=999999"
        self.article_routes[article_url] = FetchError(
            "сетевая ошибка: Connection reset"
        )

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        self.assertIn("Не удалось загрузить полный текст", body.decode("utf-8"))
        self.assertEqual(
            self.article_calls, [article_url, article_url, article_url]
        )
        self.assertEqual(self.article_sleeps, [3.0, 3.0])

        conn = db.connect(self.db_path)
        try:
            rows = db.get_fetch_log(conn, 10)
        finally:
            conn.close()
        self.assertTrue(
            any(
                item["stage"] == "article"
                and f"#{article_id}" in str(item["error"])
                and "попыток: 3" in str(item["error"])
                for item in rows
            )
        )

    def test_article_export_json(self) -> None:
        article_url = "https://example.test/news/export-json"
        article_id = self._insert_cached_article(
            guid="export-json",
            title="Статья для экспорта JSON",
            content_text="",
            content_html=(
                "<p>Текст <strong>статьи</strong>.</p>"
                '<img src="/img/pic.png" alt="Картинка">'
            ),
            url=article_url,
        )
        conn = db.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE articles
                    SET image_urls_json = ?, reactions_json = ?,
                        comments_count = ?, is_read = 1
                    WHERE id = ?
                    """,
                    (
                        json.dumps(["/img/pic.png"], ensure_ascii=False),
                        json.dumps(
                            {"plus": 5, "minus": 2, "score": 3},
                            ensure_ascii=False,
                        ),
                        2,
                        article_id,
                    ),
                )
            db.save_article_comments(
                conn,
                article_id,
                comments_json=json.dumps(
                    [
                        {
                            "author": "Алиса",
                            "text": "Первый комментарий",
                            "published_at": "2026-12-26T10:00:00+00:00",
                            "rating": {"plus": 1, "minus": 0, "score": 1},
                        }
                    ],
                    ensure_ascii=False,
                ),
                comments_fetched_at="2026-12-26T10:01:00+00:00",
                comments_count=2,
            )
        finally:
            conn.close()

        status, headers, body = self.request(
            "GET", f"/api/article/{article_id}/export?format=json"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["id"], article_id)
        self.assertEqual(data["source"], "Тест Источник")
        self.assertEqual(data["url"], article_url)
        self.assertEqual(data["canonical_url"], article_url)
        self.assertEqual(data["title"], "Статья для экспорта JSON")
        self.assertEqual(data["published_at"], "2026-12-26T09:00:00+00:00")
        self.assertEqual(data["fetched_at"], "2026-12-26T09:01:00+00:00")
        self.assertEqual(data["is_read"], 1)
        self.assertEqual(data["content_text"], "Текст статьи.")
        self.assertEqual(
            data["image_urls"], ["https://example.test/img/pic.png"]
        )
        self.assertEqual(data["comments_count"], 2)
        self.assertEqual(
            data["reactions_json"], {"plus": 5, "minus": 2, "score": 3}
        )
        self.assertEqual(len(data["comments"]), 1)
        self.assertEqual(data["comments"][0]["author"], "Алиса")
        self.assertEqual(
            data["comments"][0]["text"], "Первый комментарий"
        )

        self.assertEqual(self.article_calls, [])

        status, _headers, _body = self.request(
            "GET", f"/api/article/{article_id}/export?format=xml"
        )
        self.assertEqual(status, 400)
        status, _headers, _body = self.request(
            "GET", "/api/article/999999/export?format=json"
        )
        self.assertEqual(status, 404)

    def test_article_export_markdown(self) -> None:
        article_url = "https://example.test/news/export-md"
        rich_html = (
            "<h2>Подзаголовок</h2>"
            "<p>Вступление со <strong>смыслом</strong> и "
            '<a href="/other">ссылкой</a>.</p>'
            "<pre><code>def f(x):\n    return x &lt; 2</code></pre>"
            "<ul><li>Первый пункт</li><li>Второй пункт</li></ul>"
            "<ol><li>Шаг один</li></ol>"
            "<blockquote><p>Цитата из источника.</p></blockquote>"
            "<table><thead><tr><th>Схема</th><th>Значение</th></tr></thead>"
            "<tbody><tr><td>A</td><td>1</td></tr></tbody></table>"
            '<img src="/img/export.jpg" alt="Фото">'
            '<script>alert("xss")</script>'
        )
        article_id = self._insert_cached_article(
            guid="export-md",
            title="Статья для Markdown",
            content_text="Вступление со смыслом.",
            content_html=rich_html,
            url=article_url,
        )
        conn = db.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE articles
                    SET image_urls_json = ?, reactions_json = ?,
                        comments_count = 1
                    WHERE id = ?
                    """,
                    (
                        json.dumps(
                            ["/img/photo.jpg", "https://cdn.example.test/abs.png"],
                            ensure_ascii=False,
                        ),
                        json.dumps({"plus": 4, "minus": 1, "score": 3}),
                        article_id,
                    ),
                )
            db.save_article_comments(
                conn,
                article_id,
                comments_json=json.dumps(
                    [
                        {
                            "author": "Алиса",
                            "text": "Первый комментарий",
                            "published_at": "2026-12-26T10:00:00+00:00",
                        }
                    ],
                    ensure_ascii=False,
                ),
                comments_fetched_at="2026-12-26T10:01:00+00:00",
                comments_count=1,
            )
        finally:
            conn.close()

        status, headers, body = self.request(
            "GET", f"/api/article/{article_id}/export?format=markdown"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "text/markdown; charset=utf-8"
        )
        text = body.decode("utf-8")
        self.assertIn("# Статья для Markdown", text)
        self.assertIn("- **Источник:** Тест Источник", text)
        self.assertIn(f"- **Оригинал:** [Оригинал]({article_url})", text)
        self.assertIn("## Подзаголовок", text)
        self.assertIn("**смыслом**", text)
        self.assertIn("[ссылкой](https://example.test/other)", text)
        self.assertIn("```\ndef f(x):\n    return x < 2\n```", text)
        self.assertIn("- Первый пункт", text)
        self.assertIn("1. Шаг один", text)
        self.assertIn("> Цитата из источника.", text)
        self.assertIn("| Схема | Значение |", text)
        self.assertIn("| A | 1 |", text)
        self.assertIn("![Фото](https://example.test/img/export.jpg)", text)
        self.assertIn("## Изображения", text)
        self.assertIn(
            "![Изображение 1](https://example.test/img/photo.jpg)", text
        )
        self.assertIn(
            "![Изображение 2](https://cdn.example.test/abs.png)", text
        )
        self.assertIn("## Комментарии (1)", text)
        self.assertIn("### Алиса", text)
        self.assertIn("Первый комментарий", text)
        self.assertNotIn("alert(\"xss\")", text)
        self.assertNotIn("<p>", text)
        self.assertNotIn("<table>", text)
        self.assertEqual(self.article_calls, [])

    def test_article_export_download_and_copy_controls(self) -> None:
        article_id = self._insert_cached_article(
            guid="export-download",
            title="Скачиваемая статья",
            content_text="Текст для скачивания.",
            content_html="<p>Текст для скачивания.</p>",
            url="https://example.test/news/export-download",
        )
        status, headers, body = self.request(
            "GET",
            f"/api/article/{article_id}/export?format=markdown&download=1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/markdown; charset=utf-8")
        self.assertEqual(
            headers["content-disposition"],
            f'attachment; filename="article-{article_id}.md"',
        )
        self.assertIn("# Скачиваемая статья", body.decode("utf-8"))

        status, headers, body = self.request(
            "GET",
            f"/api/article/{article_id}/export?format=json&download=1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        self.assertEqual(
            headers["content-disposition"],
            f'attachment; filename="article-{article_id}.json"',
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["id"], article_id)
        self.assertEqual(payload["title"], "Скачиваемая статья")

        status, headers, _body = self.request(
            "GET", f"/api/article/{article_id}/export?format=markdown"
        )
        self.assertEqual(status, 200)
        self.assertNotIn("content-disposition", headers)

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("Скачать Markdown", text)
        self.assertIn("Скачать JSON", text)
        self.assertIn("Копировать Markdown", text)
        self.assertIn(
            f'/api/article/{article_id}/export?format=markdown&download=1',
            text,
        )
        self.assertIn(
            f'/api/article/{article_id}/export?format=json&download=1',
            text,
        )
        self.assertIn('id="copy-markdown-btn"', text)
        self.assertIn('id="copy-markdown-status"', text)

    def test_manifest_service_worker_pwa_meta_and_cache_busting(self) -> None:
        for manifest_path in (
            "/manifest.webmanifest",
            "/static/manifest.webmanifest",
        ):
            status, headers, body = self.request("GET", manifest_path)
            self.assertEqual(status, 200)
            self.assertTrue(
                headers["content-type"].startswith(
                    "application/manifest+json"
                )
            )
            manifest = json.loads(body.decode("utf-8"))
            self.assertEqual(manifest["name"], "LowRSS")
            self.assertEqual(manifest["short_name"], "LowRSS")
            self.assertEqual(manifest["start_url"], "/")
            self.assertEqual(manifest["display"], "standalone")
            self.assertIn("background_color", manifest)
            self.assertIn("theme_color", manifest)
            self.assertTrue(
                any(
                    icon.get("src", "").startswith("/static/favicon.svg")
                    for icon in manifest["icons"]
                )
            )

        status, headers, body = self.request("GET", "/static/sw.js")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/javascript"))
        sw_text = body.decode("utf-8")
        self.assertIn("caches", sw_text)
        self.assertIn("/api/", sw_text)
        self.assertIn("/article/", sw_text)
        self.assertIn("addEventListener(\"fetch\"", sw_text)

        article_id = self._insert_cached_article(
            guid="pwa-meta",
            title="Статья для PWA",
            content_text="Текст.",
            content_html="<p>Текст.</p>",
            url="https://example.test/news/pwa-meta",
        )
        version = config.APP_VERSION
        for path in (
            "/",
            "/settings",
            "/stats",
            "/help",
            f"/article/{article_id}",
        ):
            with self.subTest(path=path):
                status, _headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                text = body.decode("utf-8")
                self.assertIn(
                    '<link rel="manifest" href="/manifest.webmanifest">',
                    text,
                )
                self.assertIn('name="theme-color"', text)
                self.assertIn(f"/static/style.css?v={version}", text)
                self.assertIn(f"/static/app.js?v={version}", text)
                self.assertIn(f"/static/favicon.svg?v={version}", text)

    def test_app_js_shortcuts_pwa_and_clipboard_syntax(self) -> None:
        js_path = Path(__file__).resolve().parent / "static" / "app.js"
        js = js_path.read_text(encoding="utf-8")
        self.assertIn('"serviceWorker" in navigator', js)
        self.assertIn("isSecureContext", js)
        self.assertIn("navigator.clipboard", js)
        self.assertIn("writeText", js)
        self.assertIn('execCommand("copy")', js)
        self.assertIn("setupCopyMarkdownButton", js)
        self.assertIn("setupKeyboardShortcuts", js)
        self.assertIn('event.key === "?"', js)
        self.assertIn('key === "j"', js)
        self.assertIn('key === "k"', js)
        self.assertIn('key === "c"', js)
        node = shutil.which("node")
        if node:
            result = subprocess.run(
                [node, "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_index_and_article_export_links_and_stale_note(self) -> None:
        status, _headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        index_text = body.decode("utf-8")
        self.assertIn("Экспорт (", index_text)
        self.assertIn("/export?format=json", index_text)
        self.assertIn("/export?format=markdown", index_text)

        fresh_id = self._insert_cached_article(
            guid="fresh-export-links",
            title="Свежая статья",
            content_text="Текст.",
            content_html="<p>Текст.</p>",
            url="https://example.test/news/fresh-export-links",
        )
        status, _headers, body = self.request("GET", f"/article/{fresh_id}")
        self.assertEqual(status, 200)
        fresh_text = body.decode("utf-8")
        self.assertIn("Экспорт (", fresh_text)
        self.assertIn("/export?format=json", fresh_text)
        self.assertIn("/export?format=markdown", fresh_text)
        self.assertNotIn("Данные могут быть устаревшими", fresh_text)

        stale_id = self._insert_cached_article(
            guid="stale-article",
            title="Устаревшая статья",
            content_text="Текст.",
            content_html="<p>Текст.</p>",
            url="https://example.test/news/stale-article",
        )
        old_time = (
            datetime.now(timezone.utc) - timedelta(days=8)
        ).isoformat(timespec="seconds")
        conn = db.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE articles SET article_fetched_at = ? WHERE id = ?",
                    (old_time, stale_id),
                )
        finally:
            conn.close()
        status, _headers, body = self.request("GET", f"/article/{stale_id}")
        self.assertEqual(status, 200)
        stale_text = body.decode("utf-8")
        self.assertIn(
            "Данные могут быть устаревшими — обновить", stale_text
        )

    def test_article_and_comments_return_404_for_unknown_id(self) -> None:
        status, _headers, _body = self.request("GET", "/article/999999")
        self.assertEqual(status, 404)
        status, _headers, body = self.request(
            "POST", "/api/article/999999/comments"
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body.decode("utf-8"))["error"], "not found")

    def test_api_articles_returns_sorted_json(self) -> None:
        status, data = self.get_json("/api/articles")

        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)
        first, second = data["articles"]
        self.assertEqual(first["title"], "Свежая <новость> & тест")
        self.assertEqual(first["comments_count"], None)
        self.assertEqual(first["display_date"], "2026-12-24 12:30 UTC")
        self.assertEqual(second["title"], "Старая новость")
        self.assertEqual(second["comments_count"], 5)
        self.assertTrue(second["has_images"])

    def test_settings_get_set_and_default_fts_enabled(self) -> None:
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.get_setting(conn, "fts_enabled"), "1")
            self.assertEqual(db.get_setting(conn, "missing", "fallback"), "fallback")
            db.set_setting(conn, "future_option", "42")
            self.assertEqual(db.get_setting(conn, "future_option"), "42")
            db.set_setting(conn, "future_option", "43")
            self.assertEqual(db.get_setting(conn, "future_option"), "43")
        finally:
            conn.close()

    def test_settings_api_get_patch_validation_and_persistence(self) -> None:
        status, data = self.get_json("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(
            data,
            {
                "auto_refresh_sec": 0,
                "show_reading_time": False,
                "polite_pause_sec": 0,
                "fts_enabled": True,
                "dedup_enabled": True,
                "dedup_similarity_threshold": 0.75,
                "dedup_window_hours": 48,
                "article_retention_days": 0,
                "image_cache_ttl_days": 0,
                "image_cache_max_mb": 0,
                "fetch_log_max_entries": config.FETCH_LOG_MAX_ENTRIES,
            },
        )

        status, _headers, raw = self.request(
            "PATCH",
            "/api/settings",
            body=json.dumps(
                {
                    "auto_refresh_sec": 300,
                    "show_reading_time": "1",
                    "polite_pause_sec": 2,
                    "article_retention_days": 30,
                    "image_cache_ttl_days": 14,
                    "image_cache_max_mb": 256,
                    "fetch_log_max_entries": 500,
                    "unknown_option": 123,
                }
            ).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        updated = json.loads(raw.decode("utf-8"))
        self.assertEqual(updated["auto_refresh_sec"], 300)
        self.assertTrue(updated["show_reading_time"])
        self.assertEqual(updated["polite_pause_sec"], 2)
        self.assertEqual(updated["article_retention_days"], 30)
        self.assertEqual(updated["image_cache_ttl_days"], 14)
        self.assertEqual(updated["image_cache_max_mb"], 256)
        self.assertEqual(updated["fetch_log_max_entries"], 500)

        status, data = self.get_json("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["auto_refresh_sec"], 300)
        self.assertTrue(data["show_reading_time"])
        self.assertEqual(data["polite_pause_sec"], 2)
        self.assertEqual(data["article_retention_days"], 30)
        self.assertEqual(data["image_cache_ttl_days"], 14)
        self.assertEqual(data["image_cache_max_mb"], 256)
        self.assertEqual(data["fetch_log_max_entries"], 500)

        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.get_setting(conn, "auto_refresh_sec"), "300")
            self.assertEqual(db.get_setting(conn, "show_reading_time"), "1")
            self.assertEqual(db.get_setting(conn, "polite_pause_sec"), "2")
            self.assertEqual(db.get_setting(conn, "article_retention_days"), "30")
            self.assertEqual(db.get_setting(conn, "image_cache_ttl_days"), "14")
            self.assertEqual(db.get_setting(conn, "image_cache_max_mb"), "256")
            self.assertEqual(db.get_setting(conn, "fetch_log_max_entries"), "500")
        finally:
            conn.close()

        status, _headers, raw = self.request(
            "PATCH",
            "/api/settings",
            body=json.dumps(
                {
                    "auto_refresh_sec": 60,
                    "show_reading_time": False,
                    "polite_pause_sec": 10,
                    "fts_enabled": "0",
                }
            ).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        updated = json.loads(raw.decode("utf-8"))
        self.assertEqual(updated["auto_refresh_sec"], 60)
        self.assertFalse(updated["show_reading_time"])
        self.assertEqual(updated["polite_pause_sec"], 10)
        self.assertFalse(updated["fts_enabled"])

        bad_payloads = [
            b"",
            b"not json",
            b"[]",
            b'{"auto_refresh_sec": 30}',
            b'{"auto_refresh_sec": 3601}',
            b'{"auto_refresh_sec": true}',
            b'{"auto_refresh_sec": "60"}',
            b'{"show_reading_time": "yes"}',
            b'{"show_reading_time": 2}',
            b'{"polite_pause_sec": -1}',
            b'{"polite_pause_sec": 11}',
            b'{"polite_pause_sec": "2"}',
            b'{"polite_pause_sec": true}',
            b'{"fts_enabled": "on"}',
            b'{"article_retention_days": -1}',
            b'{"article_retention_days": 3651}',
            b'{"article_retention_days": "7"}',
            b'{"article_retention_days": true}',
            b'{"image_cache_ttl_days": -1}',
            b'{"image_cache_max_mb": -1}',
            b'{"fetch_log_max_entries": -1}',
            b'{"fetch_log_max_entries": 1.5}',
        ]
        for body in bad_payloads:
            with self.subTest(body=body):
                status, _headers, raw = self.request(
                    "PATCH", "/api/settings", body=body
                )
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(raw.decode("utf-8")))

        status, data = self.get_json("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["auto_refresh_sec"], 60)
        self.assertEqual(data["polite_pause_sec"], 10)

    def test_behavior_settings_page_renders_and_persists_values(self) -> None:
        status, _headers, body = self.request("GET", "/settings")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('id="behavior-settings-form"', text)
        self.assertIn('id="setting-auto-refresh"', text)
        self.assertIn('id="setting-show-reading-time"', text)
        self.assertIn('id="setting-polite-pause"', text)
        self.assertIn("Автообновление ленты", text)
        self.assertIn("Показывать время чтения и размер текста в карточках", text)
        self.assertIn("Пауза вежливости между источниками", text)
        self.assertIn('<option value="900">15 мин</option>', text)
        self.assertIn('<option value="5">5 с</option>', text)
        self.assertIn("Данные и очистка", text)
        self.assertIn('id="cleanup-settings-form"', text)
        self.assertIn('id="setting-article-retention-days"', text)
        self.assertIn('id="setting-image-cache-ttl-days"', text)
        self.assertIn('id="setting-image-cache-max-mb"', text)
        self.assertIn('id="setting-fetch-log-max-entries"', text)
        self.assertIn('id="run-cleanup-btn"', text)
        self.assertIn("Выполнить очистку сейчас", text)
        self.assertIn('id="dedup-settings-form"', text)
        self.assertIn('id="setting-dedup-enabled"', text)
        self.assertIn('id="setting-dedup-threshold"', text)
        self.assertIn('id="setting-dedup-window-hours"', text)
        self.assertIn('id="run-dedup-btn"', text)
        self.assertIn("Пересчитать дубликаты", text)
        self.assertIn('id="create-backup-btn"', text)
        self.assertIn("Создать резервную копию БД", text)

        status, _headers, _raw = self.request(
            "PATCH",
            "/api/settings",
            body=json.dumps(
                {
                    "auto_refresh_sec": 300,
                    "show_reading_time": "1",
                    "polite_pause_sec": 3,
                }
            ).encode("utf-8"),
        )
        self.assertEqual(status, 200)

        status, _headers, body = self.request("GET", "/settings")
        text = body.decode("utf-8")
        self.assertIn('<option value="300" selected>5 мин</option>', text)
        self.assertIn(
            'name="show_reading_time" checked>', text
        )
        self.assertIn(
            '<option value="3" selected>3 с</option>', text
        )

    def test_api_articles_reading_time_and_card_setting(self) -> None:
        self.assertIsNone(estimate_reading_time(None))
        self.assertIsNone(estimate_reading_time("   "))
        self.assertEqual(estimate_reading_time("короткий текст"), 1)
        long_text = " ".join(["слово"] * 360)
        self.assertEqual(estimate_reading_time(long_text), 2)

        long_id = self._insert_cached_article(
            guid="reading-long",
            title="Длинная статья для чтения",
            content_text=long_text,
            content_html="<p>Длинная статья для чтения</p>",
            url="https://example.test/news/reading-long",
        )
        html_id = self._insert_cached_article(
            guid="reading-html",
            title="HTML статья для чтения",
            content_text="",
            content_html="<p>Один два три</p>",
            url="https://example.test/news/reading-html",
        )

        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        by_title = {item["title"]: item for item in data["articles"]}
        old = by_title["Старая новость"]
        self.assertIsNone(old["reading_time_min"])
        self.assertEqual(old["text_length"], 0)
        long_item = by_title["Длинная статья для чтения"]
        self.assertEqual(long_item["id"], long_id)
        self.assertEqual(long_item["reading_time_min"], 2)
        self.assertEqual(long_item["text_length"], len(long_text))
        html_item = by_title["HTML статья для чтения"]
        self.assertEqual(html_item["id"], html_id)
        self.assertEqual(html_item["reading_time_min"], 1)
        self.assertEqual(html_item["text_length"], len("Один два три"))

        status, _headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertNotIn("reading-meta", text)
        self.assertNotIn("симв.", text)

        status, _headers, _raw = self.request(
            "PATCH",
            "/api/settings",
            body=b'{"show_reading_time": "1"}',
        )
        self.assertEqual(status, 200)
        status, _headers, body = self.request("GET", "/")
        text = body.decode("utf-8")
        self.assertIn("reading-meta", text)
        self.assertIn(f"≈ 2 мин · {len(long_text)} симв.", text)
        self.assertIn("≈ 1 мин · 12 симв.", text)

    def test_api_articles_omits_content_by_default_and_include_content(self) -> None:
        article_id = self._insert_cached_article(
            guid="content-trim",
            title="Статья с полным текстом",
            content_text="Полный текст статьи.",
            content_html="<p>Полный текст статьи.</p>",
            url="https://example.test/news/content-trim",
        )

        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        for item in data["articles"]:
            self.assertNotIn("content_text", item)
            self.assertNotIn("content_html", item)
            self.assertIn("reading_time_min", item)
            self.assertIn("text_length", item)
        item = next(
            row for row in data["articles"] if row["id"] == article_id
        )
        self.assertEqual(item["reading_time_min"], 1)
        self.assertEqual(item["text_length"], len("Полный текст статьи."))

        status, data = self.get_json("/api/articles?include_content=1")
        self.assertEqual(status, 200)
        item = next(
            row for row in data["articles"] if row["id"] == article_id
        )
        self.assertEqual(item["content_text"], "Полный текст статьи.")
        self.assertEqual(item["content_html"], "<p>Полный текст статьи.</p>")

    def test_help_page_lists_shortcuts_and_is_linked_from_pages(self) -> None:
        article_id = self._insert_cached_article(
            guid="help-article",
            title="Статья для справки",
            content_text="Текст.",
            content_html="<p>Текст.</p>",
            url="https://example.test/news/help-article",
        )
        status, headers, body = self.request("GET", "/help")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        text = body.decode("utf-8")
        self.assertIn("Клавиатурные сокращения", text)
        self.assertIn("<kbd>j</kbd>", text)
        self.assertIn("<kbd>k</kbd>", text)
        self.assertIn("<kbd>o</kbd>", text)
        self.assertIn("<kbd>Enter</kbd>", text)
        self.assertIn("<kbd>r</kbd>", text)
        self.assertIn("<kbd>c</kbd>", text)
        self.assertIn("<kbd>?</kbd>", text)
        self.assertIn("href=\"/settings\"", text)
        self.assertIn("href=\"/stats\"", text)
        self.assertIn("/article/&lt;id&gt;", text)

        for path in (
            "/",
            "/settings",
            "/stats",
            f"/article/{article_id}",
        ):
            with self.subTest(path=path):
                page_status, _page_headers, page_body = self.request("GET", path)
                self.assertEqual(page_status, 200)
                self.assertIn('href="/help"', page_body.decode("utf-8"))

    def test_fts_index_updates_on_insert_metadata_content_and_comments(self) -> None:
        conn = db.connect(self.db_path)
        try:
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": "fts-article",
                        "url": "https://example.test/news/fts",
                        "title": "Квантовый заголовок",
                        "summary": "Уникальный термин альфа",
                        "published_at": "2026-12-26T10:00:00+00:00",
                        "fetched_at": "2026-12-26T10:01:00+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            )
            article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'fts-article'"
                ).fetchone()["id"]
            )
            self.assertEqual(
                [row["id"] for row in db.search_articles(conn, query="Квантовый")],
                [article_id],
            )

            db.update_article_metadata(
                conn,
                article_id,
                title="Обновлённый заголовок",
                summary="Новый термин бета",
                published_at="2026-12-26T10:00:00+00:00",
                image_urls_json="[]",
                metadata_updated_at="2026-12-26T11:00:00+00:00",
            )
            self.assertEqual(
                db.search_articles(conn, query="Квантовый"), []
            )
            self.assertEqual(
                [row["id"] for row in db.search_articles(conn, query="заголовок")],
                [article_id],
            )
            self.assertEqual(
                [row["id"] for row in db.search_articles(conn, query="бета")],
                [article_id],
            )

            db.update_article_full(
                conn,
                article_id,
                content_text="Внутри текста есть слово гироскоп.",
                content_html="<p>Внутри текста есть слово гироскоп.</p>",
                image_urls_json="[]",
                comments_count=1,
                reactions_json="{}",
                article_fetched_at="2026-12-26T12:00:00+00:00",
            )
            self.assertEqual(
                [row["id"] for row in db.search_articles(conn, query="гироскоп")],
                [article_id],
            )

            db.save_article_comments(
                conn,
                article_id,
                comments_json=json.dumps(
                    [{"author": "Тестер", "text": "Комментарий про квазар"}],
                    ensure_ascii=False,
                ),
                comments_fetched_at="2026-12-26T12:05:00+00:00",
            )
            self.assertEqual(
                [row["id"] for row in db.search_articles(conn, query="квазар")],
                [article_id],
            )
        finally:
            conn.close()

    def test_init_db_backfills_fts_for_existing_articles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_fts.db"
            conn = db.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        rss_url TEXT NOT NULL,
                        site_url TEXT NOT NULL
                    );
                    CREATE TABLE articles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source_id INTEGER NOT NULL,
                        guid TEXT NOT NULL,
                        url TEXT NOT NULL,
                        title TEXT NOT NULL,
                        summary TEXT,
                        published_at TEXT,
                        fetched_at TEXT NOT NULL,
                        content_text TEXT,
                        image_urls_json TEXT NOT NULL DEFAULT '[]',
                        comments_count INTEGER,
                        reactions_json TEXT NOT NULL DEFAULT '{}'
                    );
                    INSERT INTO sources (id, name, rss_url, site_url)
                    VALUES (1, 'Legacy', 'https://legacy.test/rss', 'https://legacy.test/');
                    INSERT INTO articles (
                        source_id, guid, url, title, summary, fetched_at
                    ) VALUES (
                        1, 'legacy-fts', 'https://legacy.test/1',
                        'Наследие полнотекста', 'Старое описание',
                        '2026-12-25T00:00:00+00:00'
                    );
                    """
                )
                conn.commit()
                db.init_db(conn)
                rows = db.search_articles(conn, query="Наследие")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["guid"], "legacy-fts")
            finally:
                conn.close()

    def _insert_filter_fixture(self) -> None:
        conn = db.connect(self.db_path)
        try:
            db.seed_sources(
                conn,
                [
                    {
                        "name": "Второй Источник",
                        "rss_url": "https://second.test/rss.xml",
                        "site_url": "https://second.test/",
                    }
                ],
            )
            second_id = int(
                conn.execute(
                    "SELECT id FROM sources WHERE rss_url = ?",
                    ("https://second.test/rss.xml",),
                ).fetchone()["id"]
            )
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": second_id,
                        "guid": "second-1",
                        "url": "https://second.test/news/mars",
                        "title": "Космическая новость",
                        "summary": "Ракета летит к Марсу.",
                        "published_at": "2026-12-25T12:00:00+00:00",
                        "fetched_at": "2026-12-25T12:01:00+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            )
            old_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'old-1'"
                ).fetchone()["id"]
            )
            db.mark_article_read(conn, old_id, "2026-12-26T00:00:00+00:00")
        finally:
            conn.close()

    def test_api_articles_filters_and_fts_query(self) -> None:
        self._insert_filter_fixture()

        status, data = self.get_json("/api/articles?unread=1")
        self.assertEqual(status, 200)
        titles = {item["title"] for item in data["articles"]}
        self.assertNotIn("Старая новость", titles)
        self.assertIn("Свежая <новость> & тест", titles)
        self.assertIn("Космическая новость", titles)

        status, data = self.get_json("/api/articles?source=2")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["articles"][0]["title"], "Космическая новость")

        status, data = self.get_json("/api/articles?q=" + quote("Марсу"))
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["articles"][0]["title"], "Космическая новость")

        status, data = self.get_json(
            "/api/articles?q=" + quote("новость") + "&unread=1&source=1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["title"] for item in data["articles"]],
            ["Свежая <новость> & тест"],
        )

        status, data = self.get_json("/api/articles?limit=1&offset=1")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["offset"], 1)

        for raw_query in (
            '"OR" (test) * - : ^',
            "C++",
            "a" * 500,
            "***",
            "NEAR(",
        ):
            with self.subTest(raw_query=raw_query):
                status, data = self.get_json(
                    "/api/articles?q=" + quote(raw_query)
                )
                self.assertEqual(status, 200)
                self.assertIn("articles", data)

        self.assertEqual(self.get_json("/api/articles?source=bad")[0], 400)
        self.assertEqual(self.get_json("/api/articles?offset=-1")[0], 400)

    def test_index_filter_form_and_server_side_filters(self) -> None:
        self._insert_filter_fixture()
        status, _headers, body = self.request(
            "GET",
            "/?q=" + quote("Марсу") + "&unread=1&source=2",
        )
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('id="filter-form"', text)
        self.assertIn('name="q"', text)
        self.assertIn('value="Марсу"', text)
        self.assertIn("Только непрочитанные", text)
        self.assertIn("checked", text)
        self.assertIn('<option value="2" selected>', text)
        self.assertIn("Космическая новость", text)
        self.assertNotIn("Старая новость", text)
        self.assertNotIn("Свежая &lt;новость&gt;", text)

        status, _headers, body = self.request("GET", "/?unread=1&source=1")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("Свежая &lt;новость&gt; &amp; тест", text)
        self.assertNotIn("Старая новость", text)
        self.assertNotIn("Космическая новость", text)

    def test_refresh_runs_in_background_and_updates_status(self) -> None:
        status, _headers, body = self.request("POST", "/api/refresh")
        payload = json.loads(body.decode("utf-8"))

        self.assertEqual(status, 202)
        self.assertTrue(payload["started"])
        self.assertTrue(self.runner_started.wait(timeout=2))

        status, running_status = self.get_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(running_status["version"], config.APP_VERSION)
        self.assertTrue(running_status["running"])
        self.assertIsNotNone(running_status["started_at"])

        # Повторный POST во время работы не запускает второй fetch.py.
        status, _headers, body = self.request("POST", "/api/refresh")
        second_payload = json.loads(body.decode("utf-8"))
        self.assertEqual(status, 409)
        self.assertFalse(second_payload["started"])
        self.assertEqual(len(self.runner_calls), 1)

        self.runner_release.set()
        deadline = time.time() + 5
        final_status: dict[str, Any] = {}
        while time.time() < deadline:
            _status, final_status = self.get_json("/api/status")
            if not final_status["running"]:
                break
            time.sleep(0.02)

        self.assertFalse(final_status["running"])
        result = final_status["last_result"]
        self.assertIsNotNone(result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["new"], 1)
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(result["failures"], [])
        self.assertIn("started_at", result)
        self.assertIn("finished_at", result)
        self.assertEqual(self.runner_calls, [self.db_path])

        # После завершения фонового запуска /api/articles отдаёт уже 3 статьи.
        status, articles = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        self.assertEqual(articles["count"], 3)
        self.assertEqual(
            articles["articles"][0]["title"], "Новость после обновления"
        )

    def test_api_log_returns_problem_entries(self) -> None:
        conn = db.connect(self.db_path)
        try:
            db.add_fetch_log(
                conn,
                created_at="2026-12-25T00:00:00+00:00",
                source="Тест Источник",
                stage="robots",
                error="HTTP 503; используется старый кэш",
                used_fallback_cache=True,
            )
        finally:
            conn.close()

        status, data = self.get_json("/api/log")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(item["source"], "Тест Источник")
        self.assertEqual(item["stage"], "robots")
        self.assertEqual(item["used_fallback_cache"], 1)
        self.assertIn("HTTP 503", item["error"])

    def test_last_result_description_mentions_failures_and_fallbacks(self) -> None:
        text = describe_last_result(
            {
                "ok": False,
                "new": 3,
                "skipped": 17,
                "failures": [
                    {"source": "Kod.ru", "stage": "rss", "error": "HTTP 500"}
                ],
                "fallbacks": [
                    {"source": "OpenNET.ru", "error": "HTTP 503; старый кэш"}
                ],
            }
        )
        self.assertIn("новых 3", text)
        self.assertIn("пропущено 17", text)
        self.assertIn("Kod.ru (rss: HTTP 500)", text)
        self.assertIn("OpenNET.ru: HTTP 503; старый кэш", text)

    def test_server_logger_tty_status_and_event_formatting(self) -> None:
        buffer = io.StringIO()
        logger = ServerLogger(buffer, is_tty=True)
        status = format_netstat_status(
            {"rx_kib_s": 14.2, "tx_kib_s": 0.8},
            now=datetime(2026, 12, 26, 6, 5, 44),
        )
        self.assertEqual(status, "Сеть: ↓ 14.2 КБ/с ↑ 0.8 КБ/с | 06:05:44")

        logger.status(status)
        self.assertEqual(buffer.getvalue(), "\r\x1b[K" + status)

        logger.event("[ARTICLE] OpenNET.ru #1: из кэша")
        self.assertEqual(
            buffer.getvalue(),
            "\r\x1b[K"
            + status
            + "\r\x1b[K[ARTICLE] OpenNET.ru #1: из кэша\n\r\x1b[K"
            + status,
        )

    def test_server_logger_non_tty_is_silent_for_netstat(self) -> None:
        buffer = io.StringIO()
        logger = ServerLogger(buffer, is_tty=False)
        logger.status("Сеть: ↓ 1.0 КБ/с ↑ 0.0 КБ/с | 06:05:44")
        self.assertEqual(buffer.getvalue(), "")

        logger.event("[RSS] OpenNET.ru: получено 10, новых 2, пропущено 8")
        self.assertEqual(
            buffer.getvalue(),
            "[RSS] OpenNET.ru: получено 10, новых 2, пропущено 8\n",
        )
        self.assertNotIn("\x1b", buffer.getvalue())

    def test_netstat_requests_do_not_spam_log_lines(self) -> None:
        before = len(self.log_buffer.getvalue())
        for _ in range(2):
            status, _data = self.get_json("/api/netstat")
            self.assertEqual(status, 200)
        written = self.log_buffer.getvalue()[before:]
        self.assertNotIn("GET /api/netstat", written)
        self.assertNotIn("\n", written)
        self.assertIn("\r\x1b[KСеть: ↓", written)

    def test_refresh_logs_rss_sources_and_start_finish(self) -> None:
        buffer = io.StringIO()
        logger = ServerLogger(buffer, is_tty=False)

        def runner(_db_path: Path) -> dict[str, Any]:
            return {
                "ok": True,
                "new": 1,
                "skipped": 2,
                "duration": 0.5,
                "sources": [
                    {
                        "source": "OpenNET.ru",
                        "ok": True,
                        "received": 3,
                        "new": 1,
                        "skipped": 2,
                    },
                    {
                        "source": "Overclockers.ru",
                        "ok": True,
                        "not_modified": True,
                    },
                    {
                        "source": "Igromania.ru",
                        "ok": True,
                        "disabled": True,
                    },
                    {"source": "Kod.ru", "ok": False, "error": "HTTP 500"},
                ],
            }

        manager = RefreshManager(self.db_path, runner=runner, logger=logger)
        self.assertTrue(manager.start())
        deadline = time.time() + 2
        while time.time() < deadline:
            if "финиш" in buffer.getvalue() and not manager.status()["running"]:
                break
            time.sleep(0.01)
        self.assertFalse(manager.status()["running"])

        text = buffer.getvalue()
        self.assertIn("[REFRESH] POST /api/refresh: старт", text)
        self.assertIn(
            "[RSS] OpenNET.ru: получено 3, новых 1, пропущено 2", text
        )
        self.assertIn("[RSS] Overclockers.ru: 304 Not Modified", text)
        self.assertIn(
            "[RSS] Igromania.ru: пропущен (fetch_limit=0)", text
        )
        self.assertIn("[RSS] Kod.ru: ошибка HTTP 500", text)
        self.assertIn("[REFRESH] POST /api/refresh: финиш", text)

    def test_theme_css_defines_dark_palette_without_external_assets(self) -> None:
        status, headers, body = self.request("GET", "/static/style.css")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/css"))
        text = body.decode("utf-8")
        self.assertIn(":root", text)
        self.assertIn('[data-theme="dark"]', text)
        self.assertIn("color-scheme: dark", text)
        self.assertNotIn("https://", text)
        self.assertNotIn("@import", text)

    def _insert_cached_article(
        self,
        *,
        guid: str,
        title: str,
        content_text: str = "",
        content_html: str = "",
        url: str = "https://example.test/news/cached",
    ) -> int:
        conn = db.connect(self.db_path)
        try:
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": guid,
                        "url": url,
                        "title": title,
                        "summary": "Анонс.",
                        "published_at": "2026-12-26T09:00:00+00:00",
                        "fetched_at": "2026-12-26T09:01:00+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": 0,
                        "reactions_json": "{}",
                    },
                )
            )
            article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = ?", (guid,)
                ).fetchone()[0]
            )
            db.update_article_full(
                conn,
                article_id,
                content_text=content_text,
                content_html=content_html,
                image_urls_json="[]",
                comments_count=0,
                reactions_json="{}",
                article_fetched_at=datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
            )
        finally:
            conn.close()
        return article_id

    def test_api_articles_returns_is_read_and_index_shows_new_badge(self) -> None:
        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)
        for article in data["articles"]:
            self.assertEqual(article["is_read"], 0)
            self.assertIsNone(article["read_at"])

        status, _headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("news-card is-unread", text)
        self.assertIn('<span class="badge-new">Новое</span>', text)
        self.assertIn('id="mark-all-read-btn"', text)

    def test_open_article_marks_it_read_and_keeps_read_at(self) -> None:
        article_id = self._insert_cached_article(
            guid="cached-read",
            title="Статья для отметки прочтения",
            content_text="Текст статьи.",
            content_html="<p>Текст статьи.</p>",
            url="https://example.test/news/cached-read",
        )

        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)

        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        self.assertEqual(row["is_read"], 1)
        self.assertTrue(row["read_at"])
        first_read_at = row["read_at"]

        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        article = next(
            item for item in data["articles"] if item["id"] == article_id
        )
        self.assertEqual(article["is_read"], 1)
        self.assertEqual(article["read_at"], first_read_at)

        # Повторное открытие не перезаписывает время первого прочтения.
        conn = db.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE articles SET read_at = ? WHERE id = ?",
                    ("2026-01-01T00:00:00+00:00", article_id),
                )
        finally:
            conn.close()
        status, _headers, _body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        assert row is not None
        self.assertEqual(row["is_read"], 1)
        self.assertEqual(row["read_at"], "2026-01-01T00:00:00+00:00")

    def test_mark_all_read_api_clears_new_badges(self) -> None:
        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        self.assertTrue(all(item["is_read"] == 0 for item in data["articles"]))

        status, _headers, body = self.request(
            "POST", "/api/articles/read-all"
        )
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["updated"], 2)

        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        self.assertTrue(all(item["is_read"] == 1 for item in data["articles"]))
        self.assertTrue(all(item["read_at"] for item in data["articles"]))

        status, _headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertNotIn("news-card is-unread", text)
        self.assertNotIn('class="badge-new"', text)

        status, _headers, body = self.request(
            "POST", "/api/articles/read-all"
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["updated"], 0)

    def test_article_render_preserves_formatting_and_escapes_dangerous_html(
        self,
    ) -> None:
        rich_html = (
            "<p>Вступление со <strong>смыслом</strong>.</p>"
            "<pre><code>def f(x):\n    return x &lt; 2</code></pre>"
            "<ul><li>Первый пункт</li><li>Второй пункт</li></ul>"
            "<ol><li>Шаг один</li></ol>"
            "<blockquote><p>Цитата из источника.</p></blockquote>"
            "<table><thead><tr><th>Схема</th><th>Значение</th></tr></thead>"
            "<tbody><tr><td>A</td><td>1</td></tr></tbody></table>"
            '<script>alert("xss")</script>'
            '<p onclick="evil()">Видимый текст '
            '<img src="x" onerror="alert(1)">'
            '<span style="color:red">стиль</span>'
            '<a href="javascript:alert(1)">ссылка</a></p>'
        )
        article_id = self._insert_cached_article(
            guid="cached-rich",
            title="Статья с кодом и таблицей",
            content_text="Вступление со смыслом.",
            content_html=rich_html,
            url="https://example.test/news/cached-rich",
        )

        status, _headers, body = self.request("GET", f"/article/{article_id}")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")

        self.assertIn("<pre><code>def f(x):\n    return x &lt; 2</code></pre>", text)
        self.assertIn("<ul><li>Первый пункт</li><li>Второй пункт</li></ul>", text)
        self.assertIn("<ol><li>Шаг один</li></ol>", text)
        self.assertIn("<blockquote><p>Цитата из источника.</p></blockquote>", text)
        self.assertIn("<table>", text)
        self.assertIn("<th>Схема</th>", text)
        self.assertIn("<td>1</td>", text)
        self.assertIn("Видимый текст", text)
        self.assertIn("стиль", text)

        self.assertNotIn('alert("xss")', text)
        self.assertNotIn("onclick", text.lower())
        self.assertNotIn("onerror", text.lower())
        self.assertNotIn("javascript:", text.lower())
        self.assertNotIn("color:red", text)


    def _insert_image_article(self, images: list[str], *, guid: str) -> int:
        conn = db.connect(self.db_path)
        try:
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": guid,
                        "url": f"https://example.test/news/{guid}",
                        "title": f"Статья с картинками {guid}",
                        "summary": "Анонс.",
                        "published_at": "2026-12-26T09:00:00+00:00",
                        "fetched_at": "2026-12-26T09:01:00+00:00",
                        "content_text": None,
                        "image_urls_json": json.dumps(images, ensure_ascii=False),
                        "comments_count": 0,
                        "reactions_json": "{}",
                    },
                )
            )
            article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = ?", (guid,)
                ).fetchone()[0]
            )
        finally:
            conn.close()
        return article_id

    def test_api_image_serves_cached_file_without_network(self) -> None:
        image_url = "https://cdn.example.test/cached.png"
        article_id = self._insert_image_article([image_url], guid="img-cache")
        png_data = b"\x89PNG\r\n\x1a\ncached-image"
        digest = hashlib.sha256(image_url.encode("utf-8")).hexdigest()
        self.image_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.image_cache_dir / f"{digest}.png").write_bytes(png_data)

        status, headers, body = self.request(
            "GET", f"/api/image/{article_id}/1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, png_data)
        self.assertEqual(headers["content-type"], "image/png")
        self.assertEqual(headers["x-image-cache"], "HIT")
        self.assertEqual(
            headers["cache-control"], "public, max-age=3600"
        )
        self.assertEqual(self.image_calls, [])

        # Повторный клик тоже идёт из кэша без сетевого запроса.
        status, headers, body = self.request(
            "GET", f"/api/image/{article_id}/1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, png_data)
        self.assertEqual(self.image_calls, [])

    def test_api_image_downloads_saves_to_cache_and_reuses_it(self) -> None:
        image_url = "https://cdn.example.test/pic.png?w=800"
        article_id = self._insert_image_article([image_url], guid="img-download")
        png_data = b"\x89PNG\r\n\x1a\ndownloaded-image"
        self.image_routes[image_url] = (
            200,
            png_data,
            {"Content-Type": "image/png"},
        )

        status, headers, body = self.request(
            "GET", f"/api/image/{article_id}/1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, png_data)
        self.assertEqual(headers["content-type"], "image/png")
        self.assertEqual(headers["x-image-cache"], "MISS")
        self.assertEqual(self.image_calls, [image_url])
        digest = hashlib.sha256(image_url.encode("utf-8")).hexdigest()
        self.assertTrue((self.image_cache_dir / f"{digest}.png").is_file())

        status, headers, body = self.request(
            "GET", f"/api/image/{article_id}/1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, png_data)
        self.assertEqual(headers["x-image-cache"], "HIT")
        self.assertEqual(self.image_calls, [image_url])

    def test_api_image_proxy_and_fallback_to_direct(self) -> None:
        proxy_template = "https://proxy.test/img?url={url}&w=800"
        direct_url = "https://cdn.example.test/proxy.webp"
        fallback_url = "https://cdn.example.test/fallback.jpg"
        article_id = self._insert_image_article(
            [direct_url, fallback_url], guid="img-proxy"
        )
        proxy_target = proxy_template.format(url=quote(direct_url, safe=""))
        fallback_proxy_target = proxy_template.format(
            url=quote(fallback_url, safe="")
        )
        self.image_routes[proxy_target] = (
            200,
            b"RIFF-webp-data",
            {"Content-Type": "image/webp"},
        )
        self.image_routes[fallback_proxy_target] = (
            500,
            b"proxy error",
            {"Content-Type": "text/plain"},
        )
        self.image_routes[fallback_url] = (
            200,
            b"\xff\xd8\xffjpeg-data",
            {"Content-Type": "image/jpeg"},
        )

        proxy_server = create_server(
            "127.0.0.1",
            0,
            self.db_path,
            runner=self.fake_runner,
            quiet=True,
            netstat=self.netstat,
            image_cache_dir=Path(self.tmp.name) / "proxy_cache",
            image_proxy_url=proxy_template,
            image_fetcher=self.fake_image_fetcher,
            logger=self.logger,
        )
        proxy_port = proxy_server.server_port
        proxy_thread = threading.Thread(
            target=proxy_server.serve_forever, daemon=True
        )
        proxy_thread.start()
        try:
            status, headers, body = self.request(
                "GET", f"/api/image/{article_id}/1", port=proxy_port
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, b"RIFF-webp-data")
            self.assertEqual(headers["content-type"], "image/webp")
            self.assertEqual(self.image_calls, [proxy_target])
            digest = hashlib.sha256(direct_url.encode("utf-8")).hexdigest()
            self.assertTrue(
                (
                    Path(self.tmp.name) / "proxy_cache" / f"{digest}.webp"
                ).is_file()
            )

            self.image_calls.clear()
            status, headers, body = self.request(
                "GET", f"/api/image/{article_id}/2", port=proxy_port
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, b"\xff\xd8\xffjpeg-data")
            self.assertEqual(headers["content-type"], "image/jpeg")
            self.assertEqual(
                self.image_calls, [fallback_proxy_target, fallback_url]
            )
        finally:
            proxy_server.shutdown()
            proxy_server.server_close()
            proxy_thread.join(timeout=2)

    def test_api_image_error_returns_502_and_logs_image_stage(self) -> None:
        broken_url = "https://cdn.example.test/broken.png"
        article_id = self._insert_image_article(
            [broken_url], guid="img-broken"
        )
        self.image_routes[broken_url] = (
            503,
            b"unavailable",
            {"Content-Type": "text/plain"},
        )

        status, headers, body = self.request(
            "GET", f"/api/image/{article_id}/1"
        )
        self.assertEqual(status, 502)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("HTTP 503", payload["error"])
        self.assertEqual(self.image_calls, [broken_url])

        conn = db.connect(self.db_path)
        try:
            log_rows = db.get_fetch_log(conn)
        finally:
            conn.close()
        self.assertEqual(len(log_rows), 1)
        self.assertEqual(log_rows[0]["stage"], "image")
        self.assertIn("HTTP 503", log_rows[0]["error"])

    def test_api_image_rejects_foreign_url_and_invalid_index(self) -> None:
        image_url = "https://cdn.example.test/only.png"
        article_id = self._insert_image_article([image_url], guid="img-reject")

        status, _headers, body = self.request(
            "GET", f"/api/image/{article_id}/2"
        )
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(body.decode("utf-8")))

        status, _headers, _body = self.request(
            "GET", "/api/image/999999/1"
        )
        self.assertEqual(status, 404)

        # Произвольный URL через query-параметр не принимается.
        status, _headers, body = self.request(
            "GET",
            f"/api/image/{article_id}/1?url=https://evil.test/x.png",
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body.decode("utf-8")))
        self.assertEqual(self.image_calls, [])

        # Внутренние адреса из image_urls_json тоже блокируются (SSRF).
        ssrf_article_id = self._insert_image_article(
            ["http://127.0.0.1/secret.png"], guid="img-ssrf"
        )
        status, _headers, body = self.request(
            "GET", f"/api/image/{ssrf_article_id}/1"
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body.decode("utf-8")))
        self.assertEqual(self.image_calls, [])

    def test_favicon_returns_204(self) -> None:
        status, _headers, body = self.request("GET", "/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")

    def test_favicon_svg_and_global_controls(self) -> None:
        status, headers, body = self.request("GET", "/static/favicon.svg")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("image/svg+xml"))
        self.assertEqual(
            headers["cache-control"], "public, max-age=3600"
        )
        svg = body.decode("utf-8")
        self.assertIn("<svg", svg)
        self.assertNotIn("https://", svg)
        self.assertNotIn("http://", svg.replace("http://www.w3.org/2000/svg", ""))

        article_id = self._insert_cached_article(
            guid="controls-article",
            title="Статья для проверки шапки",
            content_text="Текст.",
            content_html="<p>Текст.</p>",
            url="https://example.test/news/controls-article",
        )
        for path in (
            "/",
            "/settings",
            "/stats",
            f"/article/{article_id}",
        ):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertTrue(headers["content-type"].startswith("text/html"))
                text = body.decode("utf-8")
                self.assertIn(
                    '<link rel="icon" type="image/svg+xml" '
                    f'href="/static/favicon.svg?v={config.APP_VERSION}">',
                    text,
                )
                self.assertIn("lowrss-font-size", text)
                self.assertIn("--base-font-size", text)
                self.assertIn('data-font-step="-1"', text)
                self.assertIn('data-font-step="1"', text)
                if path != "/stats":
                    self.assertIn('href="/stats"', text)
                self.assertIn("Статистика", text)

    def test_stats_page_and_api_stats(self) -> None:
        self.image_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.image_cache_dir / "one.png").write_bytes(b"12345")
        (self.image_cache_dir / "two.jpg").write_bytes(b"1234567")
        conn = db.connect(self.db_path)
        try:
            db.add_fetch_log(
                conn,
                created_at="2026-12-27T00:00:00+00:00",
                source="Тест Источник",
                stage="rss",
                error="HTTP 500",
                used_fallback_cache=True,
            )
            for index in range(11):
                db.add_fetch_log(
                    conn,
                    created_at=f"2026-12-27T00:01:{index:02d}+00:00",
                    source="Тест Источник",
                    stage="image",
                    error=f"ошибка {index}",
                )
        finally:
            conn.close()

        status, data = self.get_json("/api/stats")
        self.assertEqual(status, 200)
        for key in (
            "version",
            "articles_count",
            "sources_count",
            "unread_count",
            "db_size_bytes",
            "image_cache_files",
            "image_cache_size_bytes",
            "fetch_log_count",
            "last_result",
            "last_runs",
        ):
            self.assertIn(key, data)
        self.assertEqual(data["version"], config.APP_VERSION)
        self.assertEqual(data["articles_count"], 2)
        self.assertEqual(data["sources_count"], 1)
        self.assertEqual(data["unread_count"], 2)
        self.assertGreater(data["db_size_bytes"], 0)
        self.assertEqual(data["image_cache_files"], 2)
        self.assertEqual(data["image_cache_size_bytes"], 12)
        self.assertEqual(data["fetch_log_count"], 12)
        self.assertEqual(len(data["last_runs"]), 10)
        self.assertEqual(
            set(data["last_runs"][0].keys()),
            {
                "created_at",
                "source",
                "stage",
                "used_fallback_cache",
                "error",
            },
        )

        status, headers, body = self.request("GET", "/stats")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        text = body.decode("utf-8")
        self.assertIn("Статистика", text)
        self.assertIn("← К ленте", text)
        self.assertIn("Последние записи fetch_log", text)
        self.assertIn("ошибка 10", text)
        self.assertIn("12 Б", text)
        self.assertIn("Записей в fetch_log", text)
        self.assertIn(f"LowRSS v{config.APP_VERSION}", text)
        self.assertIn("lowrss-theme", text)

    def test_run_cleanup_removes_old_articles_fts_cache_and_fetch_log(self) -> None:
        now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        conn = db.connect(self.db_path)
        try:
            for index in range(5):
                db.add_fetch_log(
                    conn,
                    created_at=f"2026-12-30T00:00:0{index}+00:00",
                    source="Тест Источник",
                    stage="rss",
                    error=f"ошибка {index}",
                )
        finally:
            conn.close()

        self.image_cache_dir.mkdir(parents=True, exist_ok=True)
        old_file = self.image_cache_dir / "old.png"
        new_file = self.image_cache_dir / "new.png"
        old_file.write_bytes(b"0123456789")
        new_file.write_bytes(b"abc")
        old_ts = (now - timedelta(days=10)).timestamp()
        new_ts = (now - timedelta(days=1)).timestamp()
        os.utime(old_file, (old_ts, old_ts))
        os.utime(new_file, (new_ts, new_ts))

        summary = db.run_cleanup(
            {
                "article_retention_days": 6,
                "image_cache_ttl_days": 5,
                "image_cache_max_mb": 0,
                "fetch_log_max_entries": 2,
            },
            db_path=self.db_path,
            image_cache_dir=self.image_cache_dir,
            now=now,
        )
        self.assertEqual(summary["articles_deleted"], 1)
        self.assertEqual(summary["image_cache_files_deleted"], 1)
        self.assertEqual(summary["fetch_log_deleted"], 3)
        self.assertEqual(summary["bytes_freed"], 10)
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())

        conn = db.connect(self.db_path)
        try:
            titles = [
                row["title"]
                for row in conn.execute("SELECT title FROM articles").fetchall()
            ]
            self.assertNotIn("Старая новость", titles)
            self.assertIn("Свежая <новость> & тест", titles)
            self.assertEqual(
                [row["title"] for row in db.search_articles(conn, query="Старая")],
                [],
            )
            self.assertEqual(
                len(db.search_articles(conn, query="Свежая")), 1
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM fetch_log").fetchone()[0], 2
            )
            remaining_errors = [
                row["error"]
                for row in conn.execute(
                    "SELECT error FROM fetch_log ORDER BY id"
                ).fetchall()
            ]
            self.assertEqual(remaining_errors, ["ошибка 3", "ошибка 4"])
        finally:
            conn.close()

    def test_image_cache_max_mb_removes_oldest_files(self) -> None:
        cache_dir = Path(self.tmp.name) / "cache_limit"
        cache_dir.mkdir()
        now = 1_700_000_000.0
        files = []
        for index, size in enumerate((700_000, 700_000, 700_000)):
            path = cache_dir / f"file{index}.jpg"
            path.write_bytes(b"x" * size)
            mtime = now - (3 - index) * 10
            os.utime(path, (mtime, mtime))
            files.append(path)
        result = db.cleanup_image_cache(
            cache_dir, ttl_days=0, max_mb=1, now=now
        )
        self.assertEqual(result["files_deleted"], 2)
        self.assertEqual(result["bytes_freed"], 1_400_000)
        self.assertFalse(files[0].exists())
        self.assertFalse(files[1].exists())
        self.assertTrue(files[2].exists())

    def test_post_maintenance_cleanup_endpoint_returns_summary(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn = db.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE articles SET published_at = ?, fetched_at = ?",
                    (now_iso, now_iso),
                )
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": "cleanup-old",
                        "url": "https://example.test/news/cleanup-old",
                        "title": "Очень старая новость",
                        "summary": "Удалится очисткой.",
                        "published_at": "2000-01-01T00:00:00+00:00",
                        "fetched_at": "2000-01-01T00:00:00+00:00",
                        "content_text": None,
                        "image_urls_json": "[]",
                        "comments_count": None,
                        "reactions_json": "{}",
                    },
                )
            )
            for index in range(4):
                db.add_fetch_log(
                    conn,
                    created_at=f"2026-12-30T01:00:0{index}+00:00",
                    source="Тест Источник",
                    stage="rss",
                    error=f"запись {index}",
                )
        finally:
            conn.close()

        self.image_cache_dir.mkdir(parents=True, exist_ok=True)
        old_file = self.image_cache_dir / "old.jpg"
        new_file = self.image_cache_dir / "new.jpg"
        old_file.write_bytes(b"12345")
        new_file.write_bytes(b"123")
        old_ts = time.time() - 10 * 86400
        os.utime(old_file, (old_ts, old_ts))

        status, _headers, raw = self.request(
            "PATCH",
            "/api/settings",
            body=json.dumps(
                {
                    "article_retention_days": 1,
                    "image_cache_ttl_days": 5,
                    "image_cache_max_mb": 0,
                    "fetch_log_max_entries": 2,
                }
            ).encode("utf-8"),
        )
        self.assertEqual(status, 200)

        status, headers, raw = self.request(
            "POST", "/api/maintenance/cleanup"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        summary = json.loads(raw.decode("utf-8"))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["articles_deleted"], 1)
        self.assertEqual(summary["image_cache_files_deleted"], 1)
        self.assertEqual(summary["fetch_log_deleted"], 2)
        self.assertEqual(summary["bytes_freed"], 5)
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())
        self.assertIn("[CLEANUP]", self.log_buffer.getvalue())

        status, stats = self.get_json("/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["articles_count"], 2)
        self.assertEqual(stats["image_cache_files"], 1)
        self.assertEqual(stats["fetch_log_count"], 2)

    def test_backup_database_creates_and_rotates_copies(self) -> None:
        base = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        first = db.backup_database(
            self.backup_dir, 2, db_path=self.db_path, now=base
        )
        second = db.backup_database(
            self.backup_dir,
            2,
            db_path=self.db_path,
            now=base + timedelta(seconds=1),
        )
        third = db.backup_database(
            self.backup_dir,
            2,
            db_path=self.db_path,
            now=base + timedelta(seconds=2),
        )
        self.assertEqual(first["deleted"], 0)
        self.assertEqual(second["deleted"], 0)
        self.assertEqual(third["deleted"], 1)
        self.assertEqual(third["filename"], "news-20261230-120002.db")
        self.assertGreater(third["size_bytes"], 0)
        remaining = sorted(p.name for p in self.backup_dir.glob("news-*.db"))
        self.assertEqual(
            remaining,
            ["news-20261230-120001.db", "news-20261230-120002.db"],
        )
        copied = db.connect(self.backup_dir / third["filename"])
        try:
            copied_count = copied.execute(
                "SELECT COUNT(*) FROM articles"
            ).fetchone()[0]
        finally:
            copied.close()
        self.assertEqual(copied_count, 2)
        self.assertFalse((self.backup_dir / "not-a-backup.txt").exists())

    def test_post_maintenance_backup_and_stats_fields(self) -> None:
        status, stats = self.get_json("/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["backups_count"], 0)
        self.assertEqual(stats["backups_size_bytes"], 0)
        self.assertIsNone(stats["last_backup_name"])

        status, headers, raw = self.request(
            "POST", "/api/maintenance/backup"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        summary = json.loads(raw.decode("utf-8"))
        self.assertTrue(summary["ok"])
        self.assertTrue(summary["filename"].startswith("news-"))
        self.assertTrue(summary["filename"].endswith(".db"))
        self.assertGreater(summary["size_bytes"], 0)
        self.assertEqual(summary["deleted"], 0)
        backup_file = self.backup_dir / summary["filename"]
        self.assertTrue(backup_file.is_file())
        self.assertIn("[BACKUP]", self.log_buffer.getvalue())

        status, stats = self.get_json("/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["backups_count"], 1)
        self.assertEqual(stats["backups_size_bytes"], summary["size_bytes"])
        self.assertEqual(stats["last_backup_name"], summary["filename"])
        status, _headers, page = self.request("GET", "/stats")
        self.assertEqual(status, 200)
        text = page.decode("utf-8")
        self.assertIn("Резервных копий БД", text)
        self.assertIn(summary["filename"], text)

    def test_post_maintenance_dedup_and_duplicate_marker(self) -> None:
        conn = db.connect(self.db_path)
        try:
            base = {
                "source_id": 1,
                "guid": "dedup-web-orig",
                "url": "https://example.test/news/dedup-web-orig",
                "title": "Компания Apple представила новый смартфон iPhone 17",
                "summary": "Гаджет поступит в продажу осенью.",
                "published_at": "2026-12-24T10:00:00+00:00",
                "fetched_at": "2026-12-24T10:00:00+00:00",
                "content_text": None,
                "image_urls_json": "[]",
                "comments_count": None,
                "reactions_json": "{}",
            }
            self.assertTrue(db.insert_article(conn, base))
            copy = {
                **base,
                "guid": "dedup-web-copy",
                "url": "https://example.test/news/dedup-web-copy",
                "title": "Apple представила новый смартфон iPhone 17!",
                "published_at": "2026-12-24T11:00:00+00:00",
                "fetched_at": "2026-12-24T11:00:00+00:00",
            }
            self.assertTrue(db.insert_article(conn, copy))
            with conn:
                conn.execute("UPDATE articles SET duplicate_of_id = NULL")
            orig_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'dedup-web-orig'"
                ).fetchone()[0]
            )
            copy_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'dedup-web-copy'"
                ).fetchone()[0]
            )
        finally:
            conn.close()

        status, headers, raw = self.request(
            "POST", "/api/maintenance/dedup"
        )
        self.assertEqual(status, 200)
        summary = json.loads(raw.decode("utf-8"))
        self.assertTrue(summary["ok"])
        self.assertGreaterEqual(summary["checked"], 4)
        self.assertGreaterEqual(summary["updated"], 1)
        self.assertIn("[DEDUP]", self.log_buffer.getvalue())

        conn = db.connect(self.db_path)
        try:
            value = conn.execute(
                "SELECT duplicate_of_id FROM articles WHERE id = ?",
                (copy_id,),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(value, orig_id)

        status, data = self.get_json("/api/articles")
        self.assertEqual(status, 200)
        copy_view = next(
            article for article in data["articles"] if article["id"] == copy_id
        )
        self.assertEqual(copy_view["duplicate_of_id"], orig_id)
        self.assertEqual(copy_view["duplicate_of_source"], "Тест Источник")
        status, _headers, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        html_text = page.decode("utf-8")
        self.assertIn("Похоже на", html_text)
        self.assertIn(f'<a href="/article/{orig_id}">#{orig_id}</a>', html_text)

    def test_version_0_9_0_in_config_health_and_changelog(self) -> None:
        self.assertEqual(config.APP_VERSION, "0.9.0")
        status, payload = self.get_json("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["version"], "0.9.0")
        status, status_payload = self.get_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(status_payload["version"], "0.9.0")
        status, stats_payload = self.get_json("/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats_payload["version"], "0.9.0")
        changelog = (Path(__file__).resolve().parent / "CHANGELOG.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("## [0.9.0]", changelog)
        self.assertIn("## [0.8.0]", changelog)

    def test_static_and_json_cache_headers(self) -> None:
        for path in ("/static/style.css", "/static/app.js"):
            status, headers, _body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(
                headers["cache-control"], "public, max-age=3600"
            )
        status, headers, _body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        self.assertEqual(headers["cache-control"], "no-store")

    def test_list_marks_unread_articles_as_new(self) -> None:
        conn = db.connect(self.db_path)
        try:
            db.mark_all_articles_read(conn, "2026-12-27T00:00:00+00:00")
            fresh_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'old-1'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute(
                    "UPDATE articles SET is_read = 0, read_at = NULL WHERE id = ?",
                    (fresh_id,),
                )
        finally:
            conn.close()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = list_module.main(["--db", str(self.db_path), "--limit", "10"])
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("[NEW] Старая новость", text)
        self.assertNotIn("[NEW] Свежая", text)


class MigrationTest(unittest.TestCase):
    def test_init_db_adds_is_read_read_at_and_content_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.db"
            conn = db.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE articles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source_id INTEGER NOT NULL,
                        guid TEXT NOT NULL,
                        url TEXT NOT NULL,
                        title TEXT NOT NULL,
                        summary TEXT,
                        published_at TEXT,
                        fetched_at TEXT NOT NULL,
                        content_text TEXT,
                        image_urls_json TEXT NOT NULL DEFAULT '[]',
                        comments_count INTEGER,
                        reactions_json TEXT NOT NULL DEFAULT '{}'
                    );
                    INSERT INTO articles (
                        source_id, guid, url, title, fetched_at
                    ) VALUES (1, 'legacy', 'https://example.test/legacy',
                              'Старая', '2026-12-25T00:00:00+00:00');
                    """
                )
                conn.commit()
                db.init_db(conn)

                columns = {
                    row["name"]
                    for row in conn.execute(
                        "PRAGMA table_info(articles)"
                    ).fetchall()
                }
                self.assertIn("is_read", columns)
                self.assertIn("read_at", columns)
                self.assertIn("content_html", columns)
                self.assertIn("metadata_updated_at", columns)

                row = conn.execute(
                    "SELECT is_read, read_at, content_html, metadata_updated_at "
                    "FROM articles WHERE guid = 'legacy'"
                ).fetchone()
                assert row is not None
                self.assertEqual(row["is_read"], 0)
                self.assertIsNone(row["read_at"])
                self.assertIsNone(row["content_html"])
                self.assertIsNone(row["metadata_updated_at"])
            finally:
                conn.close()

    def test_init_db_migrates_fetch_log_for_image_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old_fetch_log.db"
            conn = db.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE fetch_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        source TEXT NOT NULL,
                        stage TEXT NOT NULL CHECK (stage IN ('robots', 'rss')),
                        error TEXT NOT NULL,
                        used_fallback_cache INTEGER NOT NULL DEFAULT 0
                            CHECK (used_fallback_cache IN (0, 1))
                    );
                    INSERT INTO fetch_log (
                        created_at, source, stage, error, used_fallback_cache
                    ) VALUES (
                        '2026-12-25T00:00:00+00:00', 'Old', 'rss', 'HTTP 500', 0
                    );
                    """
                )
                conn.commit()
                db.init_db(conn)
                db.add_fetch_log(
                    conn,
                    created_at="2026-12-27T00:00:00+00:00",
                    source="Img",
                    stage="image",
                    error="HTTP 404",
                )
                rows = db.get_fetch_log(conn)
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["stage"], "image")
                self.assertEqual(rows[1]["source"], "Old")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
