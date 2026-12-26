"""Адаптеры статей и комментариев по домену источника.

Единый контракт модуля-адаптера:
    parse_article(html: str, url: str) -> dict
        {"content_text": str, "content_html": str (опционально),
         "image_urls": list[str], "comments_count": int | None,
         "reactions_json": str}
    parse_comments(html: str, url: str) -> list[dict] | None
        None означает, что сайт не поддерживает локальные комментарии.
"""

from __future__ import annotations

from types import ModuleType
from urllib.parse import urlparse

from . import generic, kodru, opennet, overclockers, shazoo


def get_adapter(url: str) -> ModuleType:
    host = (urlparse(url).hostname or "").lower()
    if host == "opennet.ru" or host.endswith(".opennet.ru"):
        return opennet
    if host == "kod.ru" or host.endswith(".kod.ru"):
        return kodru
    if host == "overclockers.ru" or host.endswith(".overclockers.ru"):
        return overclockers
    if host == "shazoo.ru" or host.endswith(".shazoo.ru"):
        return shazoo
    return generic


__all__ = [
    "generic",
    "kodru",
    "opennet",
    "overclockers",
    "shazoo",
    "get_adapter",
]
