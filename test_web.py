#!/usr/bin/env python3
"""Тесты локального веб-интерфейса: /, /api/articles, /api/refresh, /api/status."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import db
from web import create_server, describe_last_result

SOURCE_URL = "https://example.test/"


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
        self.server = create_server(
            "127.0.0.1",
            0,
            self.db_path,
            runner=fake_runner,
            quiet=True,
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
        self, method: str, path: str, body: bytes | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {}
            if body is not None:
                headers["Content-Length"] = str(len(body))
            connection.request(method, path, body=body, headers=headers)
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
        self.assertNotIn("<img", text.lower())
        self.assertIn("Обновить", text)
        self.assertIn('id="refresh-btn"', text)
        self.assertIn('/static/style.css', text)
        self.assertIn('/static/app.js', text)
        self.assertNotIn("cdn.", text.lower())
        self.assertNotIn("fonts.googleapis", text.lower())

    def test_health_returns_200_and_ok_json(self) -> None:
        status, headers, body = self.request("GET", "/health")

        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertEqual(json.loads(body.decode("utf-8")), {"status": "ok"})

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

    def test_refresh_runs_in_background_and_updates_status(self) -> None:
        status, _headers, body = self.request("POST", "/api/refresh")
        payload = json.loads(body.decode("utf-8"))

        self.assertEqual(status, 202)
        self.assertTrue(payload["started"])
        self.assertTrue(self.runner_started.wait(timeout=2))

        status, running_status = self.get_json("/api/status")
        self.assertEqual(status, 200)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
