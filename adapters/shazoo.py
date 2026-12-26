"""Адаптер статей Shazoo.ru (блок Related__entries исключается из текста)."""

from __future__ import annotations

import json

from .dom import Node, images_in, parse_html, render_safe_html, text_of


def _is_related(node: Node) -> bool:
    return any(
        name.startswith("Related__entries") or name.startswith("Related__entry")
        for name in node.classes
    )


def _content_node(root: Node) -> Node | None:
    node = root.find(tag="section", class_name="Entry__content")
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
        "content_text": text_of(node, skip=_is_related),
        "content_html": render_safe_html(node, url, skip=_is_related),
        "image_urls": images_in(node, url, skip=_is_related),
        "comments_count": None,
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    # Комментарии статьи на странице не выделены в стабильный блок.
    return None
