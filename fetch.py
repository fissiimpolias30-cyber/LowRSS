#!/usr/bin/env python3
"""Загружает последние 10 записей каждого RSS в SQLite (без скачивания статей)."""

from __future__ import annotations

import argparse
import calendar
import html
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Mapping
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import feedparser
import requests

import db
from config import (
    DEFAULT_DB,
    FETCH_MAX_RETRIES,
    FETCH_RETRY_DELAY,
    HTTP_TIMEOUT,
    ITEMS_PER_FEED,
    MIN_DOMAIN_INTERVAL,
    ROBOTS_CACHE_TTL,
    ROBOTS_FETCH_RETRIES,
    ROBOTS_MAX_BYTES,
    ROBOTS_RETRY_DELAY,
    USER_AGENT,
)

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
_WHITESPACE_RE = re.compile(r"\s+")
_IMAGE_EXT_RE = re.compile(r"\.(?:avif|bmp|gif|jpe?g|png|svg|webp)(?:$|[?#])", re.I)
_BLOCK_TAGS = {
    "address", "article", "blockquote", "br", "div", "figcaption", "figure",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "p", "section", "table",
    "td", "th", "tr", "ul", "ol",
}


class FetchError(RuntimeError):
    """Ошибка загрузки или разбора RSS."""


@dataclass
class HttpResponse:
    url: str
    status_code: int
    content: bytes
    headers: Mapping[str, str]


class RateLimitedHttpClient:
    """HTTP-клиент с таймаутом, ручными редиректами и лимитом на домен."""

    def __init__(
        self,
        *,
        user_agent: str = USER_AGENT,
        timeout: float = HTTP_TIMEOUT,
        min_interval: float = MIN_DOMAIN_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout = timeout
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last_request: dict[str, float] = {}
        self.bytes_downloaded = 0
        self.requests_count = 0
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": (
                    "application/rss+xml, application/atom+xml, application/xml, "
                    "text/xml, text/plain, */*;q=0.8"
                ),
            }
        )

    def _throttle(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        if not host:
            raise FetchError(f"не удалось определить домен в URL: {url}")
        now = self._clock()
        last = self._last_request.get(host)
        if last is not None:
            target = last + self.min_interval
            while now < target:
                self._sleep(target - now)
                now = self._clock()
        self._last_request[host] = now

    def get(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> HttpResponse:
        current = url
        request_headers = dict(headers) if headers else None
        for _ in range(MAX_REDIRECTS + 1):
            self._throttle(current)
            try:
                response = self.session.get(
                    current,
                    timeout=self.timeout,
                    allow_redirects=False,
                    headers=request_headers,
                )
            except requests.RequestException as exc:
                raise FetchError(f"сетевая ошибка: {exc}") from exc

            body = response.content or b""
            self.bytes_downloaded += len(body)
            self.requests_count += 1

            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("Location")
                if not location:
                    raise FetchError(f"HTTP {response.status_code} без заголовка Location")
                current = urljoin(current, location)
                continue

            return HttpResponse(current, response.status_code, body, response.headers)

        raise FetchError(f"слишком много перенаправлений (> {MAX_REDIRECTS})")

    def close(self) -> None:
        self.session.close()


def request_with_retries(
    client: Any,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_retries: int | None = None,
    retry_delay: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> HttpResponse:
    """GET с повторными попытками при сетевых ошибках (без долбёжки)."""
    retries = FETCH_MAX_RETRIES if max_retries is None else max(0, int(max_retries))
    delay = FETCH_RETRY_DELAY if retry_delay is None else float(retry_delay)
    attempts = retries + 1
    last_error: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            if headers:
                return client.get(url, headers=headers)
            return client.get(url)
        except (FetchError, OSError, requests.RequestException) as exc:
            last_error = exc
    if last_error is None:
        last_error = FetchError("сетевая ошибка")
    raise FetchError(f"{last_error}; попыток: {attempts}") from last_error


class RobotsInvalidResponse(ValueError):
    """Ответ или содержимое кэша не похоже на корректный robots.txt."""


class RobotsFetchError(RuntimeError):
    """Не удалось получить пригодный robots.txt после всех попыток."""


_ROBOTS_DIRECTIVES = {
    "user-agent", "disallow", "allow", "crawl-delay", "request-rate",
    "sitemap", "host", "clean-param",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _header_value(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value)
    return ""


def parse_robots_text(text: str, *, robots_url: str = "") -> RobotFileParser:
    """Проверяет базовую структуру robots.txt и возвращает парсер."""
    lines = text.splitlines()
    meaningful = 0
    recognized = 0
    for line_number, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        without_comment = raw_line.split("#", 1)[0].strip()
        if not without_comment:
            continue
        meaningful += 1
        if ":" not in without_comment:
            raise RobotsInvalidResponse(
                f"строка {line_number}: ожидается директива вида Name: value"
            )
        key = without_comment.split(":", 1)[0].strip().lower()
        if not key:
            raise RobotsInvalidResponse(f"строка {line_number}: пустое имя директивы")
        if key in _ROBOTS_DIRECTIVES:
            recognized += 1

    if meaningful and recognized == 0:
        raise RobotsInvalidResponse("в файле нет известных директив robots.txt")

    parser = RobotFileParser()
    if robots_url:
        parser.set_url(robots_url)
    parser.parse(lines)
    return parser


def validate_robots_response(
    content: bytes, headers: Mapping[str, str], *, robots_url: str = ""
) -> str:
    """Возвращает текст корректного ответа robots.txt или бросает исключение."""
    if len(content) > ROBOTS_MAX_BYTES:
        raise RobotsInvalidResponse(
            f"ответ больше {ROBOTS_MAX_BYTES} байт ({len(content)})"
        )
    content_type = _header_value(headers, "Content-Type")
    content_type = content_type.split(";", 1)[0].strip().lower()
    if content_type in ("text/html", "application/xhtml+xml"):
        raise RobotsInvalidResponse(f"Content-Type {content_type} вместо текста")
    if b"\x00" in content:
        raise RobotsInvalidResponse("бинарное содержимое с NUL-байтами")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RobotsInvalidResponse("содержимое не в UTF-8") from exc
    beginning = text.lstrip().lower()
    if beginning.startswith("<!doctype html") or beginning.startswith("<html"):
        raise RobotsInvalidResponse("вместо robots.txt получен HTML")
    parse_robots_text(text, robots_url=robots_url)
    return text


@dataclass
class RobotsDecision:
    allowed: bool
    error: str | None = None
    warning: str | None = None
    used_fallback_cache: bool = False


@dataclass
class _RobotsRules:
    parser: RobotFileParser | None
    error: str | None = None
    warning: str | None = None
    used_fallback_cache: bool = False


class RobotsPolicy:
    """Постоянный кэш robots.txt в SQLite с TTL, ретраями и fallback."""

    def __init__(
        self,
        conn: Any,
        client: Any,
        *,
        user_agent: str = USER_AGENT,
        ttl_seconds: float = ROBOTS_CACHE_TTL,
        retries: int = ROBOTS_FETCH_RETRIES,
        retry_delay: float = ROBOTS_RETRY_DELAY,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.conn = conn
        self.client = client
        self.user_agent = user_agent
        self.ttl_seconds = ttl_seconds
        self.retries = max(0, int(retries))
        self.retry_delay = retry_delay
        self._sleep = sleep
        self._now = now
        self._loaded: dict[str, _RobotsRules] = {}

    def _now_iso(self) -> str:
        return _iso_utc(self._now())

    def _cache_age_seconds(self, fetched_at: str) -> float | None:
        try:
            fetched = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        age = (self._now().astimezone(timezone.utc) - fetched.astimezone(timezone.utc)).total_seconds()
        return max(0.0, age)

    def _log_problem(self, source_name: str, error: str, *, used_fallback: bool) -> None:
        try:
            db.add_fetch_log(
                self.conn,
                created_at=self._now_iso(),
                source=source_name,
                stage="robots",
                error=error,
                used_fallback_cache=used_fallback,
            )
        except Exception:
            # Проблема с записью в лог не должна ронять обход остальных источников.
            pass

    def _download_robots_once(self, robots_url: str) -> str:
        try:
            response = self.client.get(robots_url)
        except FetchError as exc:
            raise RobotsFetchError(str(exc)) from exc

        status = response.status_code
        if 200 <= status < 300:
            try:
                return validate_robots_response(
                    response.content, response.headers, robots_url=robots_url
                )
            except RobotsInvalidResponse as exc:
                raise RobotsFetchError(f"невалидный ответ: {exc}") from exc
        if status in (401, 403, 429) or status >= 500:
            raise RobotsFetchError(f"HTTP {status}")
        if 400 <= status < 500:
            # 404/410 и прочие 4xx: robots.txt отсутствует, ограничений нет.
            # Пустой файл тоже кэшируем, чтобы не дёргать сайт каждый запуск.
            return ""
        raise RobotsFetchError(f"неожиданный HTTP {status}")

    def _download_robots(self, robots_url: str) -> str:
        attempts = self.retries + 1
        last_error = "неизвестная ошибка"
        for attempt in range(attempts):
            if attempt:
                self._sleep(self.retry_delay)
            try:
                return self._download_robots_once(robots_url)
            except RobotsFetchError as exc:
                last_error = str(exc)
        raise RobotsFetchError(f"{last_error}; попыток: {attempts}")

    def _load_origin(self, source_name: str, origin: str) -> _RobotsRules:
        robots_url = urljoin(origin, "/robots.txt")
        cached_row = db.get_robots_cache(self.conn, robots_url)
        cached_parser: RobotFileParser | None = None
        cached_at: str | None = None
        cache_invalid_reason: str | None = None

        if cached_row is not None:
            cached_at = str(cached_row["fetched_at"])
            try:
                cached_parser = parse_robots_text(
                    str(cached_row["content"]), robots_url=robots_url
                )
            except RobotsInvalidResponse as exc:
                cache_invalid_reason = str(exc)
            else:
                age = self._cache_age_seconds(cached_at)
                if age is not None and age < self.ttl_seconds:
                    return _RobotsRules(parser=cached_parser)

        # Кэша нет, он устарел или повреждён — пробуем скачать заново.
        try:
            fresh_text = self._download_robots(robots_url)
        except RobotsFetchError as exc:
            if cached_parser is not None:
                warning = (
                    f"не удалось обновить robots.txt ({exc}); "
                    f"используется старый кэш от {cached_at}"
                )
                self._log_problem(source_name, warning, used_fallback=True)
                return _RobotsRules(
                    parser=cached_parser,
                    warning=warning,
                    used_fallback_cache=True,
                )
            error = f"не удалось получить robots.txt ({exc})"
            if cache_invalid_reason:
                error += f"; старый кэш невалиден: {cache_invalid_reason}"
            return _RobotsRules(parser=None, error=error)

        parser = parse_robots_text(fresh_text, robots_url=robots_url)
        db.save_robots_cache(
            self.conn,
            robots_url,
            fresh_text,
            self._now_iso(),
        )
        return _RobotsRules(parser=parser)

    def check(self, source_name: str, url: str) -> RobotsDecision:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        rules = self._loaded.get(origin)
        if rules is None:
            rules = self._load_origin(source_name, origin)
            self._loaded[origin] = rules

        if rules.parser is None:
            return RobotsDecision(
                allowed=False,
                error=rules.error or "не удалось получить robots.txt",
                warning=rules.warning,
                used_fallback_cache=rules.used_fallback_cache,
            )
        if not rules.parser.can_fetch(self.user_agent, url):
            return RobotsDecision(
                allowed=False,
                error="доступ запрещён robots.txt",
                warning=rules.warning,
                used_fallback_cache=rules.used_fallback_cache,
            )
        return RobotsDecision(
            allowed=True,
            warning=rules.warning,
            used_fallback_cache=rules.used_fallback_cache,
        )


class _HtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.images: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip_depth += 1
        elif tag == "img":
            src = dict(attrs).get("src")
            if src:
                self.images.append(src)
        if tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style") and self._skip_depth:
            self._skip_depth -= 1
        if tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def _normalize_text(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def html_to_text_and_images(value: Any) -> tuple[str, list[str]]:
    """Возвращает очищенный текст HTML-фрагмента и найденные в нём src картинок."""
    if not value:
        return "", []
    raw = str(value)
    parser = _HtmlExtractor()
    try:
        parser.feed(raw)
        parser.close()
        text = parser.text()
    except Exception:
        # Крайне маловероятный сбой парсера: хотя бы грубо вырезаем теги.
        text = re.sub(r"<[^>]+>", " ", raw)
        images: list[str] = []
        return _normalize_text(html.unescape(text)), images
    return _normalize_text(html.unescape(text)), parser.images


def _is_image_link(href: str | None, mime: str = "", medium: str = "") -> bool:
    if not href:
        return False
    if medium.lower() == "image" or mime.lower().startswith("image/"):
        return True
    return bool(_IMAGE_EXT_RE.search(urlparse(href).path))


def _collect_image_urls(
    entry: Mapping[str, Any],
    *,
    base_url: str,
    html_images: list[str],
) -> list[str]:
    # Для <img src> расширение не обязательно: это уже изображение по контексту.
    candidates: list[tuple[str, str, str]] = [
        (src, "", "image") for src in html_images
    ]

    for enclosure in entry.get("enclosures") or []:
        if isinstance(enclosure, Mapping):
            candidates.append(
                (
                    enclosure.get("href") or enclosure.get("url") or "",
                    str(enclosure.get("type") or ""),
                    "",
                )
            )

    for key, is_media in (("media_content", True), ("media_thumbnail", True)):
        for item in entry.get(key) or []:
            if isinstance(item, Mapping):
                candidates.append(
                    (
                        item.get("url") or "",
                        str(item.get("type") or ""),
                        str(item.get("medium") or "") if is_media else "image",
                    )
                )

    for link in entry.get("links") or []:
        if isinstance(link, Mapping) and link.get("rel") == "enclosure":
            candidates.append(
                (link.get("href") or "", str(link.get("type") or ""), "")
            )

    result: list[str] = []
    for href, mime, medium in candidates:
        href = html.unescape(str(href)).strip()
        if not href or not _is_image_link(href, mime, medium):
            continue
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme in ("http", "https") and absolute not in result:
            result.append(absolute)
    return result


def _entry_published_at(entry: Mapping[str, Any]) -> str | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if not parsed:
            continue
        try:
            timestamp = calendar.timegm(parsed)
            return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(
                timespec="seconds"
            )
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _parse_count(value: Any) -> int | None:
    try:
        count = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return count if count >= 0 else None


def parse_entry(
    source: Mapping[str, Any],
    entry: Mapping[str, Any],
    *,
    fetched_at: str,
    feed_url: str,
) -> dict[str, Any] | None:
    """Преобразует запись RSS в строку articles. None — запись непригодна."""
    raw_link = str(entry.get("link") or "").strip()
    if not raw_link:
        return None
    url = urljoin(feed_url, html.unescape(raw_link))
    parsed_url = urlparse(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        return None

    raw_guid = entry.get("id") or entry.get("guid") or url
    guid = _normalize_text(html.unescape(str(raw_guid))) or url

    raw_title = entry.get("title") or url
    title, _ = html_to_text_and_images(raw_title)
    title = title or url

    raw_summary = entry.get("summary") or entry.get("description") or ""
    summary, image_urls = html_to_text_and_images(raw_summary)

    content_texts: list[str] = []
    for content in entry.get("content") or []:
        if not isinstance(content, Mapping):
            continue
        text, images = html_to_text_and_images(content.get("value") or "")
        if text:
            content_texts.append(text)
        image_urls.extend(images)

    if not summary and content_texts:
        summary = " ".join(content_texts)

    return {
        "source_id": source["id"],
        "guid": guid,
        "url": url,
        "title": title,
        "summary": summary,
        "published_at": _entry_published_at(entry),
        "fetched_at": fetched_at,
        # Полный текст статьи на этом этапе не скачивается.
        "content_text": None,
        "image_urls_json": json.dumps(
            _collect_image_urls(entry, base_url=url, html_images=image_urls),
            ensure_ascii=False,
        ),
        "comments_count": _parse_count(entry.get("slash_comments")),
        # В проверенных RSS-лентах реакции не передаются.
        "reactions_json": "{}",
    }


@dataclass
class SourceFailure:
    source: str
    stage: str
    error: str


@dataclass
class RobotsFallback:
    source: str
    error: str


@dataclass
class RunStats:
    received: int = 0
    new: int = 0
    updated: int = 0
    skipped: int = 0
    bytes_downloaded: int = 0
    requests: int = 0
    duration: float = 0.0
    feeds_ok: int = 0
    feeds_failed: int = 0
    not_modified: int = 0
    failures: list[SourceFailure] = field(default_factory=list)
    fallbacks: list[RobotsFallback] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    avg_speed_bytes_s: float = 0.0
    avg_speed_kib_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.feeds_failed == 0,
            "received": self.received,
            "new": self.new,
            "updated": self.updated,
            "skipped": self.skipped,
            "bytes_downloaded": self.bytes_downloaded,
            "requests": self.requests,
            "duration": round(self.duration, 3),
            "avg_speed_bytes_s": round(self.avg_speed_bytes_s, 1),
            "avg_speed_kib_s": round(self.avg_speed_kib_s, 2),
            "feeds_ok": self.feeds_ok,
            "feeds_failed": self.feeds_failed,
            "not_modified": self.not_modified,
            "failures": [asdict(failure) for failure in self.failures],
            "fallbacks": [asdict(fallback) for fallback in self.fallbacks],
            "sources": list(self.sources),
        }


def _format_int(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _log_issue(
    conn: Any,
    *,
    source: str,
    stage: str,
    error: str,
    used_fallback_cache: bool = False,
) -> None:
    try:
        db.add_fetch_log(
            conn,
            created_at=_iso_utc(_utc_now()),
            source=source,
            stage=stage,
            error=error,
            used_fallback_cache=used_fallback_cache,
        )
    except Exception:
        # Сбой журналирования не должен прерывать обход источников.
        pass


def _metadata_changed(existing: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    for field in ("title", "summary", "published_at"):
        if (existing.get(field) or "") != (item.get(field) or ""):
            return True
    old_images = str(existing.get("image_urls_json") or "[]")
    new_images = str(item.get("image_urls_json") or "[]")
    if old_images == new_images:
        return False
    try:
        return json.loads(old_images) != json.loads(new_images)
    except (TypeError, ValueError):
        return True


def _fetch_source(
    conn: Any,
    client: Any,
    robots: RobotsPolicy,
    source: Mapping[str, Any],
    *,
    fetched_at: str,
    items_per_feed: int,
    stats: RunStats,
    verbose: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    name = source["name"]
    feed_url = source["rss_url"]
    raw_limit = source.get("fetch_limit")
    try:
        source_limit = int(raw_limit) if raw_limit is not None else items_per_feed
    except (TypeError, ValueError):
        source_limit = items_per_feed
    source_limit = max(0, min(50, source_limit))

    if source_limit == 0:
        stats.sources.append(
            {
                "source": name,
                "ok": True,
                "disabled": True,
                "received": 0,
                "new": 0,
                "updated": 0,
                "skipped": 0,
            }
        )
        if verbose:
            print(f"[RSS] {name}: пропущен (fetch_limit=0)")
        return

    def fail(stage: str, message: str, used_fallback: bool = False) -> None:
        stats.feeds_failed += 1
        stats.failures.append(SourceFailure(source=name, stage=stage, error=message))
        stats.sources.append(
            {
                "source": name,
                "ok": False,
                "stage": stage,
                "error": message,
                "used_fallback_cache": used_fallback,
            }
        )
        _log_issue(
            conn,
            source=name,
            stage=stage,
            error=message,
            used_fallback_cache=used_fallback,
        )
        if verbose:
            print(f"[RSS] {name}: ошибка {message}")

    decision = robots.check(name, feed_url)
    if decision.warning:
        stats.fallbacks.append(RobotsFallback(source=name, error=decision.warning))
        if verbose:
            print(f"[RSS] {name}: ошибка {decision.warning}")
    if not decision.allowed:
        fail(
            "robots",
            decision.error or "доступ запрещён robots.txt",
            decision.used_fallback_cache,
        )
        return

    request_headers: dict[str, str] = {}
    if source.get("etag"):
        request_headers["If-None-Match"] = str(source["etag"])
    if source.get("last_modified"):
        request_headers["If-Modified-Since"] = str(source["last_modified"])

    try:
        response = request_with_retries(
            client,
            feed_url,
            headers=request_headers or None,
            sleep=sleep,
        )
    except Exception as exc:
        fail("rss", str(exc), decision.used_fallback_cache)
        return

    if response.status_code == 304:
        stats.feeds_ok += 1
        stats.not_modified += 1
        stats.sources.append(
            {
                "source": name,
                "ok": True,
                "not_modified": True,
                "received": 0,
                "new": 0,
                "updated": 0,
                "skipped": 0,
            }
        )
        if verbose:
            print(f"[RSS] {name}: 304 Not Modified")
        return

    if response.status_code != 200:
        fail("rss", f"HTTP {response.status_code}", decision.used_fallback_cache)
        return

    try:
        parsed = feedparser.parse(response.content)
        if parsed.bozo and not parsed.entries:
            raise FetchError(f"не удалось разобрать RSS: {parsed.get('bozo_exception')}")
        new_etag = _header_value(response.headers, "ETag") or None
        new_last_modified = (
            _header_value(response.headers, "Last-Modified") or None
        )
        db.update_source_conditional(
            conn,
            int(source["id"]),
            etag=new_etag,
            last_modified=new_last_modified,
        )
    except Exception as exc:
        fail("rss", str(exc), decision.used_fallback_cache)
        return

    entries = list(parsed.entries[:source_limit])
    received = len(entries)
    new = 0
    updated = 0
    skipped = 0

    for entry in entries:
        try:
            item = parse_entry(
                source,
                entry,
                fetched_at=fetched_at,
                feed_url=response.url or feed_url,
            )
        except Exception as exc:
            item = None
            _log_issue(
                conn,
                source=name,
                stage="rss",
                error=f"пропущена некорректная запись RSS: {exc}",
                used_fallback_cache=decision.used_fallback_cache,
            )
            if verbose:
                print(f"[RSS] {name}: ошибка пропущена некорректная запись RSS ({exc})")

        if item is None:
            skipped += 1
            continue

        # Существующие записи не скачивают страницу: обновляем только RSS-метаданные.
        existing = db.get_article_by_identity(
            conn, item["source_id"], item["guid"], item["url"]
        )
        if existing is not None:
            if _metadata_changed(existing, item):
                db.update_article_metadata(
                    conn,
                    int(existing["id"]),
                    title=item["title"],
                    summary=item["summary"],
                    published_at=item["published_at"],
                    image_urls_json=item["image_urls_json"],
                    metadata_updated_at=fetched_at,
                )
                updated += 1
            else:
                skipped += 1
            continue

        if db.insert_article(conn, item):
            new += 1
        else:
            # Гонка с параллельным запуском или дубль внутри ленты.
            skipped += 1

    stats.received += received
    stats.new += new
    stats.updated += updated
    stats.skipped += skipped
    stats.feeds_ok += 1
    stats.sources.append(
        {
            "source": name,
            "ok": True,
            "received": received,
            "new": new,
            "updated": updated,
            "skipped": skipped,
        }
    )
    if verbose:
        print(
            f"[RSS] {name}: получено {received}, новых {new}, пропущено {skipped}, "
            f"RSS {_format_int(len(response.content))} Б"
        )
        if updated:
            print(f"[RSS] {name}: обновлено {updated} записей")


def _polite_pause_seconds(conn: Any) -> int:
    raw = db.get_setting(conn, "polite_pause_sec", "0")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    if 0 <= value <= 10:
        return value
    return 0


def run_fetch(
    conn: Any,
    *,
    client: Any | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    verbose: bool = True,
    items_per_feed: int = ITEMS_PER_FEED,
) -> RunStats:
    """Обходит источники из БД и возвращает статистику запуска."""
    started = clock()
    stats = RunStats()
    own_client = client is None
    if own_client:
        client = RateLimitedHttpClient(clock=clock, sleep=sleep)

    robots = RobotsPolicy(conn, client, sleep=sleep)
    fetched_at = _iso_utc(_utc_now())
    polite_pause = _polite_pause_seconds(conn)

    try:
        rows = list(db.get_sources(conn))
        for index, row in enumerate(rows):
            _fetch_source(
                conn,
                client,
                robots,
                dict(row),
                fetched_at=fetched_at,
                items_per_feed=items_per_feed,
                stats=stats,
                verbose=verbose,
                sleep=sleep,
            )
            if polite_pause > 0 and index < len(rows) - 1:
                sleep(polite_pause)
        stats.bytes_downloaded = client.bytes_downloaded
        stats.requests = client.requests_count
    finally:
        if own_client:
            client.close()

    stats.duration = clock() - started
    if stats.duration > 0:
        stats.avg_speed_bytes_s = stats.bytes_downloaded / stats.duration
        stats.avg_speed_kib_s = stats.avg_speed_bytes_s / 1024
    if verbose:
        print(
            f"Итого: получено {stats.received}, новых {stats.new}, "
            f"обновлено {stats.updated}, пропущено {stats.skipped}, скачано "
            f"{_format_int(stats.bytes_downloaded)} байт "
            f"({stats.bytes_downloaded / 1024:.1f} КиБ), "
            f"HTTP-запросов {stats.requests}, время {stats.duration:.2f} с, "
            f"средняя скорость {stats.avg_speed_kib_s:.1f} КиБ/с"
        )
        if stats.fallbacks:
            print(f"Использован старый кэш robots.txt: {len(stats.fallbacks)}")
        if stats.feeds_failed:
            print(f"Проблемных источников: {stats.feeds_failed}")
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Загружает последние 10 записей RSS каждого источника в news.db"
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB),
        help=f"путь к базе SQLite (по умолчанию: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="вывести итог запуска одной JSON-строкой (для веб-интерфейса)",
    )
    args = parser.parse_args(argv)

    conn = db.connect(args.db)
    try:
        db.init_db(conn)
        db.seed_sources(conn)
        stats = run_fetch(conn, verbose=not args.json)
        try:
            cleanup = db.run_cleanup(None, conn=conn)
        except Exception as exc:  # noqa: BLE001 - очистка не должна ронять fetch
            cleanup = None
            if not args.json:
                print(f"[CLEANUP] ошибка: {exc}")
        if cleanup and not args.json and any(
            cleanup.get(key)
            for key in (
                "articles_deleted",
                "image_cache_files_deleted",
                "fetch_log_deleted",
            )
        ):
            print(
                "[CLEANUP] удалено статей: "
                f"{cleanup['articles_deleted']}, файлов кэша: "
                f"{cleanup['image_cache_files_deleted']} "
                f"({cleanup['bytes_freed']} Б), записей fetch_log: "
                f"{cleanup['fetch_log_deleted']}"
            )
    finally:
        conn.close()

    if args.json:
        print(json.dumps(stats.to_dict(), ensure_ascii=False))
    return 1 if stats.feeds_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
