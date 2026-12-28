"""Адаптер статей и комментариев Overclockers.ru."""

from __future__ import annotations

import html as html_lib
import json
import re
from urllib.parse import urljoin

from .dom import Node, images_in, parse_html, render_safe_html, text_of

_COMMENTS_LINK_RE = re.compile(
    r'href="(/comments/read\?[^"]+)"', re.IGNORECASE
)
_COMMENTS_COUNT_RE = re.compile(
    r'data-comment-count="[^"]*"[^>]*>\s*(\d+)', re.IGNORECASE
)
_COMMENT_DATE_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\b"
)
_RATING_RE = re.compile(r"Рейтинг\s+([+-]?\d+)")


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


def _comments_count(html: str) -> int | None:
    match = _COMMENTS_COUNT_RE.search(html or "")
    return int(match.group(1)) if match else None


def comments_url(html: str, url: str) -> str | None:
    """Возвращает статическую HTML-страницу комментариев из <noscript>."""
    match = _COMMENTS_LINK_RE.search(html or "")
    if not match:
        return None
    return urljoin(url, html_lib.unescape(match.group(1)))


def parse_article(html: str, url: str) -> dict[str, object]:
    root = parse_html(html)
    node = _content_node(root)
    return {
        "content_text": text_of(node),
        "content_html": render_safe_html(node, url),
        "image_urls": images_in(node, url),
        "comments_count": _comments_count(html),
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def _comment_author(header: Node | None) -> str:
    if header is None:
        return ""
    for node in header.iter_nodes():
        if node is header:
            continue
        if node.tag not in ("a", "span"):
            continue
        if "oc-archive-author" in node.classes:
            continue
        author = text_of(node).strip()
        if author:
            return author
    return ""


def _parse_comment_rating(text: str) -> dict[str, int] | None:
    match = _RATING_RE.search(text or "")
    if not match:
        return None
    score = int(match.group(1))
    return {
        "plus": max(score, 0),
        "minus": max(-score, 0),
        "score": score,
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    """Парсит статическую страницу /comments/read без выполнения JS."""
    root = parse_html(html)
    comments: list[dict[str, object]] = []
    for article in root.find_all(tag="article", class_name="oc-comment"):
        text_node = article.find(tag="div", class_name="oc-text")
        text = text_of(text_node)
        if not text:
            # Системные/удалённые записи без текста пропускаем.
            continue
        comment_id: int | None = None
        raw_id = article.get("id")
        if raw_id.startswith("comment-"):
            try:
                comment_id = int(raw_id[len("comment-"):])
            except ValueError:
                comment_id = None
        header = article.find(tag="header")
        header_text = text_of(header)
        date_match = _COMMENT_DATE_RE.search(header_text)
        comments.append(
            {
                "id": comment_id,
                "author": _comment_author(header) or None,
                "published_at": date_match.group(1) if date_match else None,
                "text": text,
                "rating": _parse_comment_rating(text_of(article)),
            }
        )
    return comments
