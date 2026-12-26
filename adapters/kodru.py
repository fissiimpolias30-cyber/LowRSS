"""Адаптер статей Kod.ru (комментарии на сайте не встроены, только Telegram-ссылка)."""

from __future__ import annotations

import json

from .dom import Node, images_in, parse_html, render_safe_html, text_of


def _is_bookmark_card(node: Node) -> bool:
    return "kg-bookmark-card" in node.classes


def _content_node(root: Node) -> Node | None:
    for node in root.find_all(tag="div"):
        if any(name.startswith("NewsDetail_content__") for name in node.classes):
            return node
    article = root.find(tag="article")
    if article is not None:
        return article
    return root.find(tag="body")


def parse_article(html: str, url: str) -> dict[str, object]:
    root = parse_html(html)
    node = _content_node(root)
    return {
        "content_text": text_of(node, skip=_is_bookmark_card),
        "content_html": render_safe_html(
            node, url, skip=_is_bookmark_card
        ),
        "image_urls": images_in(node, url, skip=_is_bookmark_card),
        "comments_count": None,
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    # На Kod.ru комментарии вынесены в Telegram, HTML-блока комментариев нет.
    return None
