#!/usr/bin/env python3
"""Тесты адаптеров OpenNET.ru и Kod.ru на сохранённых HTML-фикстурах."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import adapters
from adapters import kodru, opennet

FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures"
OPENNET_URL = "https://www.opennet.ru/opennews/art.shtml?num=67002"
KODRU_URL = "https://kod.ru/iphone-18-18e-air-2-makety"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class OpenNetAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.html = read_fixture("opennet_article.html")

    def test_parse_article_extracts_text_images_reactions(self) -> None:
        result = opennet.parse_article(self.html, OPENNET_URL)

        self.assertIn("Проект VioletOS развивает открытую мобильную платформу", result["content_text"])
        self.assertIn("IPC-сообщения для взаимодействия между собой", result["content_text"])
        self.assertNotIn("Обсуждение", result["content_text"])
        self.assertEqual(
            result["image_urls"],
            [
                "https://www.opennet.ru/opennews/pics_base/CFD0C5CECEC5D4_1798014973.png",
                "https://www.opennet.ru/opennews/pics_base/second.png",
            ],
        )
        self.assertEqual(result["comments_count"], 3)
        self.assertEqual(
            json.loads(result["reactions_json"]),
            {"plus": 16, "minus": 8, "score": 8},
        )

    def test_parse_comments_extracts_authors_ratings_and_text(self) -> None:
        comments = opennet.parse_comments(self.html, OPENNET_URL)

        self.assertIsNotNone(comments)
        assert comments is not None
        self.assertEqual(len(comments), 3)
        first, second, third = comments
        self.assertEqual(first["id"], 1)
        self.assertEqual(first["author"], "ilnarildarovuch")
        self.assertEqual(first["published_at"], "2026-12-23T13:57:00+03:00")
        self.assertIn("написан с иронией", first["text"])
        self.assertEqual(first["rating"], {"plus": 28, "minus": 4, "score": 24})

        self.assertEqual(second["author"], "Аноним")
        self.assertEqual(second["text"], "Первая стадия принятия — отрицание.")
        self.assertEqual(second["rating"], {"plus": 7, "minus": 18, "score": -11})

        self.assertEqual(third["id"], 31)
        self.assertIsNone(third["rating"])
        self.assertIn("Это какой-то стёб", third["text"])
        self.assertNotIn("s_n_a2", third["text"])


class KodRuAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.html = read_fixture("kodru_article.html")

    def test_parse_article_extracts_text_and_ordered_images(self) -> None:
        result = kodru.parse_article(self.html, KODRU_URL)

        self.assertIn("Инсайдер Сонни Диксон", result["content_text"])
        self.assertIn("Макет — это муляж в натуральную величину", result["content_text"])
        # Текст карточки-букмарка и теги не входят в текст статьи.
        self.assertNotIn("Новые iPhone весной 2027 года", result["content_text"])
        self.assertNotIn("Теги:", result["content_text"])
        self.assertEqual(
            result["image_urls"],
            [
                "https://cdn.kod.ru/rs:fill/w:850/q:85/plain/https%3A%2F%2Fapi.kod.ru%2Fcontent%2Fimages%2F2026%2F12%2Fimage_02-127.png@webp",
                "https://cdn.kod.ru/rs:fill/w:850/q:85/plain/https%3A%2F%2Fapi.kod.ru%2Fcontent%2Fimages%2F2026%2F12%2Fimage_03-127.png@webp",
            ],
        )
        self.assertIsNone(result["comments_count"])
        self.assertEqual(json.loads(result["reactions_json"]), {})

    def test_parse_comments_returns_none_without_site_comments(self) -> None:
        self.assertIsNone(kodru.parse_comments(self.html, KODRU_URL))


class AdapterRegistryTest(unittest.TestCase):
    def test_get_adapter_by_hostname(self) -> None:
        self.assertIs(adapters.get_adapter(OPENNET_URL), opennet)
        self.assertIs(adapters.get_adapter(KODRU_URL), kodru)
        self.assertIs(
            adapters.get_adapter("https://example.test/news/1"), adapters.generic
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
