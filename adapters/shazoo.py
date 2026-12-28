"""Адаптер статей и комментариев Shazoo.ru."""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from .dom import Node, images_in, parse_html, render_safe_html, text_of

_THREAD_RE = re.compile(r"thread-(\d+)")
_COMMENTS_COUNT_RE = re.compile(
    r"(\d+)\s+комментари(?:ев|я|й)", re.IGNORECASE
)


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


def _comments_count(html: str) -> int | None:
    match = _COMMENTS_COUNT_RE.search(html or "")
    return int(match.group(1)) if match else None


def comments_url(html: str, url: str) -> str | None:
    """Открытый JSON треда (`GET /api/threads/<id>`) без авторизации."""
    match = _THREAD_RE.search(html or "")
    if not match:
        return None
    return urljoin(url, f"/api/threads/{match.group(1)}")


def parse_article(html: str, url: str) -> dict[str, object]:
    root = parse_html(html)
    node = _content_node(root)
    return {
        "content_text": text_of(node, skip=_is_related),
        "content_html": render_safe_html(node, url, skip=_is_related),
        "image_urls": images_in(node, url, skip=_is_related),
        "comments_count": _comments_count(html),
        "reactions_json": json.dumps({}, ensure_ascii=False),
    }


def parse_comments(html: str, url: str) -> list[dict[str, object]] | None:
    """Парсит JSON ответа /api/threads/<id> (поле data.comments)."""
    try:
        payload = json.loads(html)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    raw_comments = data.get("comments")
    if not isinstance(raw_comments, list):
        return []
    comments: list[dict[str, object]] = []
    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        user = item.get("user")
        author = user.get("name") if isinstance(user, dict) else None
        text = str(item.get("content") or "").strip()
        if not text:
            continue
        votes = item.get("votes_count")
        rating: dict[str, int] | None = None
        if isinstance(votes, (int, float)) and not isinstance(votes, bool):
            score = int(votes)
            rating = {
                "plus": max(score, 0),
                "minus": max(-score, 0),
                "score": score,
            }
        comments.append(
            {
                "id": item.get("id"),
                "author": author or "Аноним",
                "published_at": item.get("created_at"),
                "text": text,
                "rating": rating,
            }
        )
    return comments
