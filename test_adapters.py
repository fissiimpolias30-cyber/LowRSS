#!/usr/bin/env python3
"""Тесты адаптеров OpenNET.ru, Kod.ru, Overclockers.ru и Shazoo.ru на фикстурах."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import adapters
from adapters import kodru, opennet, overclockers, shazoo

FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures"
OPENNET_URL = "https://www.opennet.ru/opennews/art.shtml?num=67002"
KODRU_URL = "https://kod.ru/iphone-18-18e-air-2-makety"
OVERCLOCKERS_URL = (
    "https://overclockers.ru/world/show/143770/"
    "krupnyj-vetropark-verbnaya-ves-v-rostovskoj-oblasti-planirujut-"
    "zapustit-v-pervom-kvartale-2027-goda"
)
SHAZOO_URL = (
    "https://shazoo.ru/2026/12/26/196171/"
    "microsoft-perepisala-galereiu-fotografii-v-windows-11-s-pomoshhiu-ii-"
    "i-otkazalas-ot-nativnogo-interfeisa"
)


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
        content_html = result["content_html"]
        self.assertIn("<p>Проект VioletOS развивает", content_html)
        self.assertNotIn("<script", content_html.lower())
        self.assertNotIn("onclick", content_html.lower())

    def test_content_html_preserves_code_lists_tables_and_escapes_html(
        self,
    ) -> None:
        html = """
        <html><body><table><tr><td id="r_memo">
        <p>Вступление</p>
        <pre><code>line 1
    line 2 &lt;tag&gt;</code></pre>
        <ul><li>Пункт</li></ul>
        <table><tr><th>Колонка</th></tr><tr><td>Значение</td></tr></table>
        <blockquote>Цитата</blockquote>
        <p onclick="evil()">Опасный <span style="color:red">текст</span>
        <script>alert(1)</script><img src="x" onerror="alert(1)"></p>
        </td></tr></table></body></html>
        """
        result = opennet.parse_article(html, OPENNET_URL)
        content_html = result["content_html"]

        self.assertIn(
            "<pre><code>line 1\n    line 2 &lt;tag&gt;</code></pre>",
            content_html,
        )
        self.assertIn("<ul><li>Пункт</li></ul>", content_html)
        self.assertIn("<table>", content_html)
        self.assertIn("<th>Колонка</th>", content_html)
        self.assertIn("<td>Значение</td>", content_html)
        self.assertIn("<blockquote>Цитата</blockquote>", content_html)
        self.assertIn("<p>Опасный текст</p>", content_html)
        self.assertNotIn("alert(1)", content_html)
        self.assertNotIn("onclick", content_html.lower())
        self.assertNotIn("onerror", content_html.lower())
        self.assertNotIn("color:red", content_html)
        self.assertNotIn("<style", content_html.lower())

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

    def test_parse_comments_single_page_without_duplicates(self) -> None:
        # В разметке OpenNET нет пагинации: все комментарии приходят одним HTML.
        self.assertNotRegex(self.html, r"[?&]page=\d+")
        comments = opennet.parse_comments(self.html, OPENNET_URL)
        self.assertIsNotNone(comments)
        assert comments is not None
        ids = [comment["id"] for comment in comments]
        self.assertEqual(len(comments), 3)
        self.assertEqual(len(ids), len(set(ids)))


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
        content_html = result["content_html"]
        self.assertIn("<p>Инсайдер Сонни Диксон", content_html)
        self.assertIn("Макет — это муляж", content_html)
        self.assertNotIn("Новые iPhone весной 2027 года", content_html)
        self.assertNotIn("Теги:", content_html)
        self.assertNotIn("kg-bookmark", content_html)

    def test_content_html_sanitizes_script_and_styles(self) -> None:
        html = """
        <html><body><article>
          <div class="NewsDetail_content__test">
            <p style="color:red" onclick="evil()">Абзац</p>
            <pre><code>    indented()</code></pre>
            <script>alert(1)</script>
          </div>
        </article></body></html>
        """
        result = kodru.parse_article(html, KODRU_URL)
        content_html = result["content_html"]
        self.assertIn("<p>Абзац</p>", content_html)
        self.assertIn("<pre><code>    indented()</code></pre>", content_html)
        self.assertNotIn("onclick", content_html.lower())
        self.assertNotIn("style=", content_html.lower())
        self.assertNotIn("alert(1)", content_html)

    def test_parse_comments_returns_none_without_site_comments(self) -> None:
        self.assertIsNone(kodru.parse_comments(self.html, KODRU_URL))


class OverclockersAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.html = read_fixture("overclockers_article.html")

    def test_parse_article_extracts_body_without_site_navigation(self) -> None:
        result = overclockers.parse_article(self.html, OVERCLOCKERS_URL)

        self.assertIn(
            "Несмотря на совершенно справедливо неоднозначное отношение",
            result["content_text"],
        )
        self.assertIn("Вербная ВЭС", result["content_text"])
        self.assertNotIn("Регистрация", result["content_text"])
        self.assertNotIn("Файловый архив", result["content_text"])
        self.assertEqual(
            result["image_urls"],
            ["https://overclockers.ru/st/images/soft/2026/12/25/ves.jpg"],
        )
        self.assertEqual(result["comments_count"], 0)
        self.assertEqual(json.loads(result["reactions_json"]), {})

    def test_comments_url_and_parse_static_comments_page(self) -> None:
        self.assertEqual(
            overclockers.comments_url(self.html, OVERCLOCKERS_URL),
            "https://overclockers.ru/comments/read?type=1&materialId=143770",
        )
        comments_html = read_fixture("overclockers_comments.html")
        comments = overclockers.parse_comments(
            comments_html, "https://overclockers.ru/comments/read"
        )
        self.assertIsNotNone(comments)
        assert comments is not None
        # Удалённая системная запись без .oc-text пропускается.
        self.assertEqual(len(comments), 3)
        first, second, third = comments
        self.assertEqual(first["id"], 1053187)
        self.assertEqual(first["author"], "John Headon")
        self.assertEqual(first["published_at"], "2019-10-30T08:42:03.122Z")
        self.assertIn("Молодцы", first["text"])
        self.assertEqual(first["rating"], {"plus": 0, "minus": 0, "score": 0})
        self.assertEqual(second["author"], "Арчибальдо Урцайт")
        self.assertEqual(second["rating"], {"plus": 0, "minus": 14, "score": -14})
        self.assertEqual(third["author"], "D3v1L0rN")
        self.assertIn("Бэби", third["text"])
        self.assertEqual(third["rating"], {"plus": 2, "minus": 0, "score": 2})


class ShazooAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.html = read_fixture("shazoo_article.html")

    def test_parse_article_extracts_body_and_skips_related(self) -> None:
        result = shazoo.parse_article(self.html, SHAZOO_URL)

        self.assertIn("Microsoft рассказала", result["content_text"])
        self.assertIn("WinUI", result["content_text"])
        # Блок Related__entries не должен попадать в текст и картинки статьи.
        self.assertNotIn("Related", result["content_text"])
        self.assertEqual(
            result["image_urls"],
            [
                "https://cdn.shazoo.ru/c1024x654/896614_B0YrvPC_"
                "all-new-gallery-1024x654-1.jpg"
            ],
        )
        self.assertEqual(result["comments_count"], 0)
        self.assertEqual(json.loads(result["reactions_json"]), {})

    def test_comments_url_and_parse_open_thread_json(self) -> None:
        self.assertEqual(
            shazoo.comments_url(self.html, SHAZOO_URL),
            "https://shazoo.ru/api/threads/199612",
        )
        payload = read_fixture("shazoo_thread.json")
        comments = shazoo.parse_comments(
            payload, "https://shazoo.ru/api/threads/199612"
        )
        self.assertIsNotNone(comments)
        assert comments is not None
        self.assertEqual(len(comments), 3)
        first, second, third = comments
        self.assertEqual(first["id"], 3434518)
        self.assertEqual(first["author"], "Lovecraft")
        self.assertEqual(first["published_at"], "2026-12-26T17:52:22.000000Z")
        self.assertIn("паршивый интерфейс", first["text"])
        self.assertEqual(first["rating"], {"plus": 3, "minus": 0, "score": 3})
        self.assertEqual(second["author"], "Dagon")
        self.assertEqual(third["rating"], {"plus": 0, "minus": 1, "score": -1})
        # HTML статьи без JSON не ломает разбор, комментариев в нём нет.
        self.assertEqual(shazoo.parse_comments(self.html, SHAZOO_URL), [])


class AdapterRegistryTest(unittest.TestCase):
    def test_get_adapter_by_hostname(self) -> None:
        self.assertIs(adapters.get_adapter(OPENNET_URL), opennet)
        self.assertIs(adapters.get_adapter(KODRU_URL), kodru)
        self.assertIs(adapters.get_adapter(OVERCLOCKERS_URL), overclockers)
        self.assertIs(adapters.get_adapter(SHAZOO_URL), shazoo)
        self.assertIs(
            adapters.get_adapter(
                "https://www.igromania.ru/news/171006/unbeatable/"
            ),
            adapters.generic,
        )
        self.assertIs(
            adapters.get_adapter("https://example.test/news/1"), adapters.generic
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
