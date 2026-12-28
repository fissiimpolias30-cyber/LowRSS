#!/usr/bin/env python3
"""Тесты MCP-сервера LowRSS без сети и без запуска web.py."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

import config
import db
import mcp_server


class MCPTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "mcp.db"
        conn = db.connect(self.db_path)
        try:
            db.init_db(conn)
            db.seed_sources(
                conn,
                [
                    {
                        "name": "Тест Источник",
                        "rss_url": "https://example.test/rss.xml",
                        "site_url": "https://example.test/",
                    }
                ],
            )
            self.assertTrue(
                db.insert_article(
                    conn,
                    {
                        "source_id": 1,
                        "guid": "mcp-article",
                        "url": "https://example.test/news/1",
                        "title": "Статья для MCP",
                        "summary": "Краткий анонс.",
                        "published_at": "2026-12-26T10:00:00+00:00",
                        "fetched_at": "2026-12-26T10:01:00+00:00",
                        "content_text": None,
                        "image_urls_json": '["https://example.test/image.png"]',
                        "comments_count": 1,
                        "reactions_json": "{}",
                    },
                )
            )
            self.article_id = int(
                conn.execute(
                    "SELECT id FROM articles WHERE guid = 'mcp-article'"
                ).fetchone()["id"]
            )
            db.update_article_full(
                conn,
                self.article_id,
                content_text="Основной текст статьи для проверки фактов.",
                content_html=(
                    "<p>Основной текст статьи для проверки фактов.</p>"
                    "<pre><code>print('ok')</code></pre>"
                ),
                image_urls_json='["https://example.test/image.png"]',
                comments_count=1,
                reactions_json="{}",
                article_fetched_at="2026-12-26T10:02:00+00:00",
            )
            db.save_article_comments(
                conn,
                self.article_id,
                comments_json=json.dumps(
                    [{"author": "Читатель", "text": "Полезный комментарий"}],
                    ensure_ascii=False,
                ),
                comments_fetched_at="2026-12-26T10:03:00+00:00",
                comments_count=1,
            )
        finally:
            conn.close()
        self.fetch_calls: list[Path] = []

        def fake_fetch(db_path: Path) -> dict[str, object]:
            self.fetch_calls.append(Path(db_path))
            return {"ok": True, "new": 2, "updated": 1, "skipped": 0}

        self.server = mcp_server.LowRSSMCPServer(
            self.db_path, fetch_runner=fake_fetch
        )

    def call(self, method: str, params: dict | None = None) -> dict:
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        )
        assert response is not None
        return response

    def test_initialize_and_tools_list(self) -> None:
        init = self.call(
            "initialize",
            {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}},
        )
        result = init["result"]
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "lowrss-mcp")
        self.assertEqual(result["serverInfo"]["version"], "0.7.0")

        listed = self.call("tools/list")["result"]["tools"]
        names = {tool["name"] for tool in listed}
        self.assertEqual(
            names,
            {
                "list_articles",
                "get_article",
                "export_article",
                "search_articles",
                "refresh",
            },
        )
        for tool in listed:
            self.assertIn("inputSchema", tool)
            self.assertIn("description", tool)

    def test_tools_call_export_markdown_and_json(self) -> None:
        markdown_response = self.call(
            "tools/call",
            {
                "name": "export_article",
                "arguments": {"id": self.article_id, "format": "markdown"},
            },
        )
        result = markdown_response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["type"], "text")
        markdown = result["content"][0]["text"]
        self.assertIn("# Статья для MCP", markdown)
        self.assertIn("Основной текст статьи для проверки фактов.", markdown)
        self.assertIn("https://example.test/image.png", markdown)
        self.assertIn("Полезный комментарий", markdown)

        json_response = self.call(
            "tools/call",
            {
                "name": "export_article",
                "arguments": {"id": self.article_id, "format": "json"},
            },
        )
        json_result = json_response["result"]
        self.assertFalse(json_result["isError"])
        payload = json.loads(json_result["content"][0]["text"])
        self.assertEqual(payload["id"], self.article_id)
        self.assertEqual(payload["canonical_url"], "https://example.test/news/1")
        self.assertEqual(payload["title"], "Статья для MCP")
        self.assertIn("Основной текст", payload["content_text"])
        self.assertEqual(payload["image_urls"], ["https://example.test/image.png"])
        self.assertEqual(payload["comments"][0]["text"], "Полезный комментарий")

    def test_tools_list_get_search_and_refresh(self) -> None:
        list_response = self.call(
            "tools/call",
            {
                "name": "list_articles",
                "arguments": {"q": "фактов", "limit": 5},
            },
        )
        listed = json.loads(list_response["result"]["content"][0]["text"])
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["articles"][0]["id"], self.article_id)

        search_response = self.call(
            "tools/call",
            {
                "name": "search_articles",
                "arguments": {"q": "Полезный", "limit": 5},
            },
        )
        found = json.loads(search_response["result"]["content"][0]["text"])
        self.assertEqual(found["count"], 1)

        get_response = self.call(
            "tools/call",
            {
                "name": "get_article",
                "arguments": {"id": self.article_id},
            },
        )
        article = json.loads(get_response["result"]["content"][0]["text"])
        self.assertEqual(article["guid"], "mcp-article")
        self.assertIn("content_html", article)

        missing = self.call(
            "tools/call",
            {"name": "get_article", "arguments": {"id": 9999}},
        )
        self.assertTrue(missing["result"]["isError"])

        refresh_response = self.call(
            "tools/call", {"name": "refresh", "arguments": {}}
        )
        summary = json.loads(refresh_response["result"]["content"][0]["text"])
        self.assertEqual(summary["new"], 2)
        self.assertEqual(self.fetch_calls, [self.db_path])

    def test_stdio_line_protocol_and_notifications(self) -> None:
        self.assertIsNone(
            self.server.handle(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )
        instream = io.StringIO(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/list",
                    "params": {},
                }
            )
            + "\n"
            + "not json\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "ping",
                    "params": {},
                }
            )
            + "\n"
        )
        outstream = io.StringIO()
        self.server.serve(instream, outstream)
        lines = [json.loads(line) for line in outstream.getvalue().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["id"], 7)
        self.assertIn("tools", lines[0]["result"])
        self.assertEqual(lines[1]["error"]["code"], -32700)
        self.assertEqual(lines[2]["result"], {})
        self.assertEqual(config.APP_VERSION, "0.7.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
