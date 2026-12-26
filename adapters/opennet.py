"""Адаптер статей и комментариев OpenNET.ru."""

from __future__ import annotations

import json
import re

from .dom import Node, images_in, parse_html, render_safe_html, text_of

_VOTES_RE = re.compile(r"([+-]?\d+)\s*/\s*([+-]?\d+)")
_DISCUSSION_COUNT_RE = re.compile(
    r"Обсуждение\s*</b>\s*<a[^>]*>\s*\((\d+)\)", re.IGNORECASE | re.DOTALL
)
_DATETIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}),\s*(\d{1,2})/(\d{1,2})/(\d{4})"
)


def _article_node(root: Node) -> Node | None:
    node = root.find(predicate=lambda n: n.get("id") == "r_memo")
    if node is not None:
        return node
    return root.find(tag="td", class_name="chtext")


def _parse_votes(value: str) -> dict[str, int] | None:
    match = _VOTES_RE.search(value or "")
    if not match:
        return None
    plus = abs(int(match.group(1)))
    minus = abs(int(match.group(2)))
    return {"plus": plus, "minus": minus, "score": plus - minus}


def _article_reactions(root: Node) -> dict[str, object]:
    for node in root.find_all(tag="span"):
        node_id = node.get("id")
        if not node_id.startswith("vt_1_"):
            continue
        for candidate in node.iter_nodes():
            if "всего" not in candidate.get("title"):
                continue
            votes = _parse_votes(candidate.get("title"))
            if votes is not None:
                return votes
    return {}


def _comments_count(root: Node, html: str) -> int | None:
    match = _DISCUSSION_COUNT_RE.search(html)
    if match:
        return int(match.group(1))
    blocks = root.find_all(tag="table", id_prefix="msgshow_")
    if blocks:
        return len(blocks)
    return None


def parse_article(html: str, url: str) -> dict[str, object]:
    root = parse_html(html)
    node = _article_node(root)
    return {
        "content_text": text_of(node),
        "content_html": render_safe_html(node, url),
        "image_urls": images_in(node, url),
        "comments_count": _comments_count(root, html),
        "reactions_json": json.dumps(_article_reactions(root), ensure_ascii=False),
    }


def _parse_comment_datetime(header_text: str) -> str | None:
    match = _DATETIME_RE.search(header_text)
    if not match:
        return None
    hour, minute, day, month, year = (int(group) for group in match.groups())
    return (
        f"{year:04d}-{month:02d}-{day:02d}T"
        f"{hour:02d}:{minute:02d}:00+03:00"
    )


def _parse_comment_table(table: Node) -> dict[str, object] | None:
    table_id = table.get("id")
    comment_id: int | None = None
    if table_id.startswith("msgshow_"):
        try:
            comment_id = int(table_id[len("msgshow_"):])
        except ValueError:
            comment_id = None

    header = table.find(tag="td", class_name="chdr")
    header_text = text_of(header)
    author_node = table.find(tag="a", class_name="nick")
    author = text_of(author_node) or None

    rating: dict[str, int] | None = None
    for node in table.find_all(tag="span"):
        if "всего" in node.get("title"):
            rating = _parse_votes(node.get("title"))
            if rating is not None:
                break

    text_node = table.find(tag="td", class_name="ctxt")
    text = text_of(text_node)
    if not text and author is None:
        return None
    return {
        "id": comment_id,
        "author": author,
        "published_at": _parse_comment_datetime(header_text),
        "text": text,
        "rating": rating,
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    root = parse_html(html)
    tables = root.find_all(tag="table", id_prefix="msgshow_")
    comments: list[dict[str, object]] = []
    for table in tables:
        # Вложенные таблицы-ответы обрабатываются отдельно, берём только свои td.
        if any(
            parent is not table and parent.get("id").startswith("msgshow_")
            for parent in _ancestors(table)
        ):
            continue
        parsed = _parse_comment_table(table)
        if parsed is not None:
            comments.append(parsed)
    return comments


def _ancestors(node: Node):
    parent = node.parent
    while parent is not None:
        yield parent
        parent = parent.parent
