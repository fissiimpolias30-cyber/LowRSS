"""Минимальный каркас адаптера статьи и комментариев LowRSS.

Скопируйте в adapters/<site>.py, зарегистрируйте в adapters/__init__.py и
проверьте: python3 tools/validate_adapter.py --url <URL статьи>
"""

from __future__ import annotations

import json

from .dom import Node, images_in, parse_html, render_safe_html, text_of


def _article_node(root: Node) -> Node | None:
    """Найдите узел с основным текстом статьи (используйте dom.Node.find*)."""
    # Пример: root.find(tag="article") или root.find(tag="div", class_name="content")
    return root.find(tag="article")


def parse_article(html: str, url: str) -> dict[str, object]:
    """Вернуть ровно эти ключи:

    content_text: str — очищенный текст статьи (без навигации и скриптов),
        желательно длиннее 100 символов.
    content_html: str — безопасный HTML с базовой структурой (p, pre/code,
        ul/ol/li, blockquote, table); опционально, но рекомендуется.
    image_urls: list[str] — абсолютные http(s) URL картинок в порядке следования.
    comments_count: int | None — число комментариев или None, если неизвестно.
    reactions_json: str — JSON-объект реакций, например "{}".
    """
    root = parse_html(html)
    node = _article_node(root)
    return {
        "content_text": text_of(node),
        "content_html": render_safe_html(node, url),
        "image_urls": images_in(node, url),
        "comments_count": None,
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    """Вернуть список словарей или None, если локальные комментарии не поддержаны.

    Каждый элемент: {"author": str, "text": str, "published_at": ISO-строка,
    "rating": dict | None} (можно добавить "id").
    """
    return None
