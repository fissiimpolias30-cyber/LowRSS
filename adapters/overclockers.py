"""Адаптер статей Overclockers.ru (комментарии подгружаются скриптом)."""

from __future__ import annotations

import json

from .dom import Node, images_in, parse_html, render_safe_html, text_of


def _content_node(root: Node) -> Node | None:
    for node in root.find_all(tag="div"):
        if "nl-text" in node.classes and "material-content" in node.classes:
            return node
    node = root.find(tag="div", class_name="fr-view")
    if node is not None:
        return node
    for tag in ("article", "main", "body"):
        node = root.find(tag=tag)
        if node is not None:
            return node
    return None


def parse_article(html: str, url: str) -> dict[str, object]:
    root = parse_html(html)
    node = _content_node(root)
    return {
        "content_text": text_of(node),
        "content_html": render_safe_html(node, url),
        "image_urls": images_in(node, url),
        "comments_count": None,
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    # Обсуждение на странице подгружается отдельным запросом из JS.
    return None
