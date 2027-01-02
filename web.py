#!/usr/bin/env python3
"""Минимальный локальный веб-интерфейс для чтения news.db.

Используется только стандартная библиотека Python: http.server, threading, subprocess.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import html
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, quote, urljoin, urlparse

import requests

import adapters
from adapters.dom import html_to_markdown, parse_html, sanitize_html, text_of
import db
import fetch as fetch_module
from config import (
    APP_VERSION,
    ARTICLE_REFRESH_TTL_DAYS,
    ARTICLE_RETENTION_DAYS,
    BACKUP_DIR,
    BACKUP_KEEP_COUNT,
    BASE_DIR,
    DEDUP_ENABLED,
    DEDUP_SIMILARITY_THRESHOLD,
    DEDUP_WINDOW_HOURS,
    DEFAULT_DB,
    FETCH_LOG_MAX_ENTRIES,
    IMAGE_CACHE_DIR,
    IMAGE_CACHE_MAX_MB,
    IMAGE_CACHE_TTL_DAYS,
    IMAGE_PROXY_URL,
    IMAGE_TIMEOUT,
    NET_IFACE,
    USER_AGENT,
    WEB_FEED_LIMIT,
    WEB_FETCH_TIMEOUT,
    WEB_HOST,
    WEB_PORT,
)

run_cleanup = db.run_cleanup

STATIC_DIR = BASE_DIR / "static"
ARTICLE_PATH_RE = re.compile(r"^/article/(\d+)/?$")
ARTICLE_COMMENTS_RE = re.compile(r"^/api/article/(\d+)/comments$")
ARTICLE_REFRESH_RE = re.compile(r"^/api/article/(\d+)/refresh$")
ARTICLE_EXPORT_RE = re.compile(r"^/api/article/(\d+)/export$")
IMAGE_PATH_RE = re.compile(r"^/api/image/(\d+)/(\d+)$")
SOURCE_PATH_RE = re.compile(r"^/api/sources/(\d+)$")
SOURCE_LIMIT_POST_RE = re.compile(r"^/api/sources/(\d+)/limit$")
LOWRSS_OPML_NS = "https://lowrss.local/ns"
MAX_ARTICLE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
CONTENT_TYPE_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}
EXT_BY_CONTENT_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/pjpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}
NETSTAT_PROC_PATH = Path("/proc/net/dev")
STATIC_FILES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/static/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/static/manifest.webmanifest": (
        "manifest.webmanifest",
        "application/manifest+json; charset=utf-8",
    ),
    "/manifest.webmanifest": (
        "manifest.webmanifest",
        "application/manifest+json; charset=utf-8",
    ),
}
THEME_STORAGE_KEY = "lowrss-theme"
FONT_SIZE_STORAGE_KEY = "lowrss-font-size"
FONT_SIZES = (14, 16, 18, 20)
_STATIC_VERSION = html.escape(APP_VERSION, quote=True)
STATIC_HEAD_HTML = (
    '  <link rel="manifest" href="/manifest.webmanifest">\n'
    '  <meta name="theme-color" content="#f3f4f6" '
    'media="(prefers-color-scheme: light)">\n'
    '  <meta name="theme-color" content="#0f172a" '
    'media="(prefers-color-scheme: dark)">'
)
FAVICON_LINK_HTML = (
    '  <link rel="icon" type="image/svg+xml" '
    f'href="/static/favicon.svg?v={_STATIC_VERSION}">'
)
STYLE_LINK_HTML = (
    f'  <link rel="stylesheet" href="/static/style.css?v={_STATIC_VERSION}">'
)
APP_SCRIPT_HTML = (
    f'  <script src="/static/app.js?v={_STATIC_VERSION}" defer></script>'
)
THEME_INIT_SCRIPT = f"""  <script>
    (function () {{
      var theme = "light";
      try {{
        var saved = window.localStorage.getItem("{THEME_STORAGE_KEY}");
        if (saved === "dark" || saved === "light") {{
          theme = saved;
        }} else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {{
          theme = "dark";
        }}
      }} catch (error) {{
        theme = "light";
      }}
      document.documentElement.setAttribute("data-theme", theme);
    }})();
  </script>"""
FONT_INIT_SCRIPT = f"""  <script>
    (function () {{
      var size = 16;
      try {{
        var saved = parseInt(window.localStorage.getItem("{FONT_SIZE_STORAGE_KEY}"), 10);
        if (saved === 14 || saved === 16 || saved === 18 || saved === 20) {{
          size = saved;
        }}
      }} catch (error) {{
        size = 16;
      }}
      document.documentElement.style.setProperty("--base-font-size", size + "px");
    }})();
  </script>"""
THEME_BUTTON_HTML = (
    '        <button id="theme-toggle" class="theme-toggle" type="button" '
    'aria-label="Переключить тему" title="Переключить тему">🌙</button>'
)
FONT_CONTROL_HTML = """        <div class="font-size-control" role="group" aria-label="Размер шрифта">
          <button class="font-size-button" type="button" data-font-step="-1" aria-label="Уменьшить размер шрифта" title="Уменьшить шрифт">A−</button>
          <span class="font-size-label" data-font-size-label aria-live="polite">16</span>
          <button class="font-size-button" type="button" data-font-step="1" aria-label="Увеличить размер шрифта" title="Увеличить шрифт">A+</button>
        </div>"""


def version_label() -> str:
    return f"LowRSS v{html.escape(APP_VERSION, quote=True)}"


def format_bytes(value: int) -> str:
    """Форматирует размер в байтах для страницы статистики."""
    number = max(0, int(value or 0))
    if number < 1024:
        return f"{number} Б"
    amount = float(number)
    for unit in ("КБ", "МБ", "ГБ"):
        amount /= 1024.0
        if amount < 1024.0:
            return f"{amount:.1f} {unit}"
    return f"{amount / 1024.0:.1f} ТБ"


def _resolve_backup_dir(backup_dir: str | Path | None = None) -> Path:
    if backup_dir is not None:
        path = Path(backup_dir)
    else:
        path = Path(BACKUP_DIR)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def collect_stats(
    db_path: str | Path,
    image_cache_dir: str | Path,
    last_result: Any = None,
    backup_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Собирает статистику для /stats и /api/stats, не падая без файлов/таблиц."""
    db_file = Path(db_path)
    articles_count = 0
    sources_count = 0
    unread_count = 0
    fetch_log_count = 0
    last_runs: list[dict[str, Any]] = []

    try:
        if db_file.exists():
            conn = db.connect(db_file)
            try:
                def scalar(sql: str) -> int:
                    try:
                        row = conn.execute(sql).fetchone()
                    except sqlite3.Error:
                        return 0
                    if row is None or row[0] is None:
                        return 0
                    return int(row[0])

                articles_count = scalar("SELECT COUNT(*) FROM articles")
                sources_count = scalar("SELECT COUNT(*) FROM sources")
                unread_count = scalar(
                    "SELECT COUNT(*) FROM articles "
                    "WHERE COALESCE(is_read, 0) = 0"
                )
                fetch_log_count = scalar("SELECT COUNT(*) FROM fetch_log")
                try:
                    rows = db.get_fetch_log(conn, 10)
                except sqlite3.Error:
                    rows = []
                last_runs = [
                    {
                        "created_at": row.get("created_at"),
                        "source": row.get("source"),
                        "stage": row.get("stage"),
                        "used_fallback_cache": row.get("used_fallback_cache"),
                        "error": row.get("error"),
                    }
                    for row in rows
                ]
            finally:
                conn.close()
    except (sqlite3.Error, OSError):
        pass

    try:
        db_size_bytes = int(os.path.getsize(db_file))
    except OSError:
        db_size_bytes = 0

    image_cache_files = 0
    image_cache_size_bytes = 0
    try:
        cache_path = Path(image_cache_dir)
        if cache_path.is_dir():
            for entry in cache_path.iterdir():
                try:
                    if not entry.is_file():
                        continue
                    image_cache_files += 1
                    image_cache_size_bytes += int(entry.stat().st_size)
                except OSError:
                    continue
    except OSError:
        pass

    backups_count = 0
    backups_size_bytes = 0
    last_backup_name: str | None = None
    try:
        backup_path = _resolve_backup_dir(backup_dir)
        if backup_path.is_dir():
            backup_files: list[tuple[str, int]] = []
            for entry in backup_path.glob("news-*.db"):
                try:
                    if not entry.is_file():
                        continue
                    size = int(entry.stat().st_size)
                except OSError:
                    continue
                backup_files.append((entry.name, size))
            backup_files.sort(key=lambda item: item[0])
            backups_count = len(backup_files)
            backups_size_bytes = sum(size for _name, size in backup_files)
            if backup_files:
                last_backup_name = backup_files[-1][0]
    except OSError:
        pass

    return {
        "version": APP_VERSION,
        "articles_count": articles_count,
        "sources_count": sources_count,
        "unread_count": unread_count,
        "db_size_bytes": db_size_bytes,
        "image_cache_files": image_cache_files,
        "image_cache_size_bytes": image_cache_size_bytes,
        "fetch_log_count": fetch_log_count,
        "backups_count": backups_count,
        "backups_size_bytes": backups_size_bytes,
        "last_backup_name": last_backup_name,
        "last_result": last_result,
        "last_runs": last_runs,
    }


class ServerLogger:
    """TTY-aware логгер: одна обновляемая строка статуса и события с новой строки."""

    def __init__(
        self,
        stream: Any = None,
        *,
        is_tty: bool | None = None,
        lock: threading.Lock | None = None,
    ) -> None:
        self.stream = stream if stream is not None else sys.stdout
        if is_tty is None:
            try:
                is_tty = bool(self.stream.isatty())
            except (AttributeError, OSError, ValueError):
                is_tty = False
        self.is_tty = bool(is_tty)
        self._lock = lock or threading.Lock()
        self._status_text: str | None = None

    def status(self, text: str) -> None:
        """Обновляет статус-строку на месте только при выводе в терминал."""
        if not self.is_tty:
            return
        with self._lock:
            self._status_text = text
            self.stream.write("\r\x1b[K" + text)
            self.stream.flush()

    def event(self, text: str) -> None:
        """Печатает событие с новой строки и возвращает статус-строку."""
        with self._lock:
            restore = self.is_tty and self._status_text is not None
            if restore:
                self.stream.write("\r\x1b[K")
            self.stream.write(text + "\n")
            if restore:
                self.stream.write("\r\x1b[K" + str(self._status_text))
            self.stream.flush()

    def clear_status(self) -> None:
        if not self.is_tty:
            return
        with self._lock:
            if self._status_text is not None:
                self.stream.write("\r\x1b[K")
                self._status_text = None
                self.stream.flush()


def format_netstat_status(
    data: Mapping[str, Any], now: datetime | None = None
) -> str:
    rx = float(data.get("rx_kib_s") or 0.0)
    tx = float(data.get("tx_kib_s") or 0.0)
    moment = now or datetime.now()
    return (
        f"Сеть: ↓ {rx:.1f} КБ/с ↑ {tx:.1f} КБ/с | "
        f"{moment.strftime('%H:%M:%S')}"
    )


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_fetch_subprocess(
    db_path: Path, *, timeout: float = WEB_FETCH_TIMEOUT
) -> dict[str, Any]:
    """Запускает fetch.py отдельным процессом и возвращает его JSON-результат."""
    command = [
        sys.executable,
        str(BASE_DIR / "fetch.py"),
        "--db",
        str(db_path),
        "--json",
    ]
    try:
        process = subprocess.run(
            command,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": f"fetch.py не завершился за {timeout:.0f} с",
            "returncode": None,
        }
    except OSError as exc:
        return {
            "ok": False,
            "error": f"не удалось запустить fetch.py: {exc}",
            "returncode": None,
        }

    stdout = process.stdout.strip()
    data: Any = None
    if stdout:
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            # На случай, если перед JSON что-то попало в stdout.
            for line in reversed(stdout.splitlines()):
                try:
                    data = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue

    if not isinstance(data, dict):
        detail = process.stderr.strip() or stdout or "пустой вывод"
        return {
            "ok": False,
            "error": f"fetch.py завершился с кодом {process.returncode}: {detail}",
            "returncode": process.returncode,
        }

    data["returncode"] = process.returncode
    data["ok"] = process.returncode == 0 and bool(data.get("ok", True))
    if process.stderr.strip():
        data["stderr"] = process.stderr.strip()[-2000:]
    return data


class RefreshManager:
    """Один фоновый запуск fetch.py одновременно; хранит статус для UI."""

    def __init__(
        self,
        db_path: Path,
        runner: Callable[[Path], dict[str, Any]] | None = None,
        *,
        logger: ServerLogger | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.runner = runner or run_fetch_subprocess
        self.logger = logger
        self._lock = threading.Lock()
        self._running = False
        self._started_at: str | None = None
        self._last_result: dict[str, Any] | None = None

    def _emit(self, text: str) -> None:
        if self.logger is not None:
            self.logger.event(text)

    def _log_result(self, record: Mapping[str, Any]) -> None:
        sources = record.get("sources")
        if isinstance(sources, list):
            for item in sources:
                if not isinstance(item, Mapping):
                    continue
                source = item.get("source", "?")
                if item.get("not_modified"):
                    self._emit(f"[RSS] {source}: 304 Not Modified")
                elif item.get("disabled"):
                    self._emit(f"[RSS] {source}: пропущен (fetch_limit=0)")
                elif item.get("ok"):
                    self._emit(
                        f"[RSS] {source}: получено {int(item.get('received', 0))}, "
                        f"новых {int(item.get('new', 0))}, "
                        f"пропущено {int(item.get('skipped', 0))}"
                    )
                    updated = int(item.get("updated", 0) or 0)
                    if updated:
                        self._emit(f"[RSS] {source}: обновлено {updated} записей")
                else:
                    self._emit(
                        f"[RSS] {source}: ошибка {item.get('error', '?')}"
                    )
        fallbacks = record.get("fallbacks")
        if isinstance(fallbacks, list):
            for item in fallbacks:
                if isinstance(item, Mapping):
                    self._emit(
                        f"[RSS] {item.get('source', '?')}: ошибка "
                        f"{item.get('error', '?')}"
                    )
        if record.get("ok"):
            duration = record.get("duration", 0)
            self._emit(
                "[REFRESH] POST /api/refresh: финиш — "
                f"новых {int(record.get('new', 0))}, "
                f"обновлено {int(record.get('updated', 0) or 0)}, "
                f"пропущено {int(record.get('skipped', 0))}, "
                f"{float(duration or 0):.2f} с"
            )
        else:
            error = record.get("error")
            if error:
                self._emit(
                    f"[REFRESH] POST /api/refresh: финиш — ошибка {error}"
                )
            else:
                self._emit(
                    "[REFRESH] POST /api/refresh: финиш — "
                    f"источников с ошибками: {int(record.get('feeds_failed', 0) or 0)}"
                )

    def _snapshot(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "started_at": self._started_at,
            "last_result": copy.deepcopy(self._last_result),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot()

    def start(self) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._started_at = utc_now_iso()
            started_at = self._started_at
            thread = threading.Thread(
                target=self._run,
                args=(started_at,),
                name="news-refresh",
                daemon=True,
            )
        thread.start()
        self._emit("[REFRESH] POST /api/refresh: старт")
        return True

    def _run(self, started_at: str) -> None:
        mono_started = time.monotonic()
        try:
            result = self.runner(self.db_path)
        except Exception as exc:  # noqa: BLE001 - ошибка должна попасть в статус UI
            result = {
                "ok": False,
                "error": f"ошибка запуска fetch.py: {exc}",
                "returncode": None,
            }
        if not isinstance(result, dict):
            result = {
                "ok": False,
                "error": "fetch.py вернул неожиданный результат",
                "returncode": None,
            }

        record = dict(result)
        record.setdefault("ok", False)
        record["started_at"] = started_at
        record["finished_at"] = utc_now_iso()
        if "duration" not in record:
            record["duration"] = round(time.monotonic() - mono_started, 3)

        with self._lock:
            self._last_result = record
            self._running = False
            self._started_at = None
        self._log_result(record)


class NetStatError(RuntimeError):
    """Не удалось прочитать /proc/net/dev или выбрать интерфейс."""


def parse_proc_net_dev(text: str, iface: str = "auto") -> dict[str, Any]:
    """Суммирует rx_bytes/tx_bytes из /proc/net/dev (без lo в режиме auto)."""
    interfaces: dict[str, dict[str, int]] = {}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, raw_fields = line.split(":", 1)
        name = name.strip()
        fields = raw_fields.split()
        if not name:
            continue
        if len(fields) < 16:
            raise NetStatError(f"строка интерфейса {name} неполная")
        try:
            rx_bytes = int(fields[0])
            tx_bytes = int(fields[8])
        except ValueError as exc:
            raise NetStatError(f"некорректные счётчики интерфейса {name}") from exc
        interfaces[name] = {"rx_bytes": rx_bytes, "tx_bytes": tx_bytes}

    if iface and iface != "auto":
        if iface not in interfaces:
            raise NetStatError(f"интерфейс {iface} не найден в /proc/net/dev")
        selected = {iface: interfaces[iface]}
    else:
        selected = {
            name: counters
            for name, counters in interfaces.items()
            if name != "lo"
        }
    if not selected:
        raise NetStatError("в /proc/net/dev нет подходящих интерфейсов")

    return {
        "interfaces": selected,
        "rx_bytes": sum(item["rx_bytes"] for item in selected.values()),
        "tx_bytes": sum(item["tx_bytes"] for item in selected.values()),
    }


class NetStatMonitor:
    """Хранит предыдущий замер /proc/net/dev и считает скорость за интервал."""

    def __init__(
        self,
        proc_path: str | Path = NETSTAT_PROC_PATH,
        iface: str = NET_IFACE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.proc_path = Path(proc_path)
        self.iface = iface
        self._clock = clock
        self._lock = threading.Lock()
        self._previous: tuple[float, int, int] | None = None

    def sample(self) -> dict[str, Any]:
        try:
            text = self.proc_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise NetStatError(f"не удалось прочитать {self.proc_path}: {exc}") from exc
        totals = parse_proc_net_dev(text, self.iface)
        now = self._clock()
        rx_bytes = int(totals["rx_bytes"])
        tx_bytes = int(totals["tx_bytes"])

        with self._lock:
            previous = self._previous
            self._previous = (now, rx_bytes, tx_bytes)

        rx_bps = 0.0
        tx_bps = 0.0
        if previous is not None:
            prev_time, prev_rx, prev_tx = previous
            elapsed = now - prev_time
            if elapsed > 0:
                rx_bps = max(0, rx_bytes - prev_rx) / elapsed
                tx_bps = max(0, tx_bytes - prev_tx) / elapsed

        return {
            "ok": True,
            "iface": self.iface,
            "rx_bps": round(rx_bps, 1),
            "tx_bps": round(tx_bps, 1),
            "rx_kib_s": round(rx_bps / 1024, 2),
            "tx_kib_s": round(tx_bps / 1024, 2),
            "rx_bytes": rx_bytes,
            "tx_bytes": tx_bytes,
            "interfaces": sorted(totals["interfaces"]),
        }


class ArticleNotFound(LookupError):
    """Статья с указанным id отсутствует в БД."""


class ArticleFetchError(RuntimeError):
    """Не удалось скачать или разобрать HTML статьи."""


class ArticleBlockedError(ArticleFetchError):
    """Источник запретил загрузку (403/429/robots.txt)."""


class ImageNotFound(LookupError):
    """Статья или изображение с указанным индексом не найдены."""


class ImageInvalid(ValueError):
    """URL изображения из статьи недопустим."""


class ImageError(RuntimeError):
    """Не удалось скачать или сохранить изображение."""


_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", re.I)
_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", re.I
)


def decode_html(content: bytes, headers: Mapping[str, str]) -> str:
    """Декодирует HTML с учётом charset из заголовка или <meta charset>."""
    charset = ""
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            match = _CHARSET_RE.search(str(value))
            if match:
                charset = match.group(1)
            break
    if not charset:
        match = _META_CHARSET_RE.search(content[:8192])
        if match:
            charset = match.group(1).decode("ascii", "ignore")
    charset = charset.strip().lower()
    aliases = {
        "koi8r": "koi8-r",
        "koi8u": "koi8-u",
        "windows-1251": "cp1251",
        "win-1251": "cp1251",
    }
    charset = aliases.get(charset, charset or "utf-8")
    try:
        return content.decode(charset)
    except (LookupError, UnicodeDecodeError):
        return content.decode("utf-8", errors="replace")


class ArticleService:
    """Скачивает HTML статьи по требованию, парсит адаптером и кэширует в БД."""

    def __init__(
        self,
        db_path: Path,
        *,
        client_factory: Callable[[], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        logger: ServerLogger | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.client_factory = client_factory
        self._sleep = sleep
        self.logger = logger

    def _emit(self, text: str) -> None:
        if self.logger is not None:
            self.logger.event(text)

    def get_row(self, article_id: int) -> dict[str, Any]:
        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        if row is None:
            raise ArticleNotFound(f"статья {article_id} не найдена")
        return row

    def _fetch_url(
        self,
        row: Mapping[str, Any],
        url: str,
        *,
        max_retries: int | None = None,
    ) -> tuple[str, int]:
        article_id = int(row["id"])
        if self.client_factory is not None:
            client = self.client_factory()
        else:
            client = fetch_module.RateLimitedHttpClient(sleep=self._sleep)
        try:
            session = getattr(client, "session", None)
            if session is not None:
                session.headers["Accept"] = (
                    "text/html,application/xhtml+xml,*/*;q=0.8"
                )
            conn = db.connect(self.db_path)
            try:
                robots = fetch_module.RobotsPolicy(conn, client, sleep=self._sleep)
                decision = robots.check(str(row["source_name"]), url)
            finally:
                conn.close()
            if not decision.allowed:
                message = decision.error or "доступ запрещён robots.txt"
                self._log_article_error(row, article_id, message)
                raise ArticleBlockedError(message)
            try:
                if max_retries is None:
                    response = fetch_module.request_with_retries(
                        client, url, sleep=self._sleep
                    )
                else:
                    response = fetch_module.request_with_retries(
                        client,
                        url,
                        max_retries=max_retries,
                        sleep=self._sleep,
                    )
            except fetch_module.FetchError as exc:
                message = str(exc)
                self._log_article_error(row, article_id, message)
                raise ArticleFetchError(message) from exc
            if response.status_code in (403, 429):
                message = f"HTTP {response.status_code}"
                self._log_article_error(row, article_id, message)
                raise ArticleBlockedError(message)
            if response.status_code != 200:
                message = f"HTTP {response.status_code}"
                self._log_article_error(row, article_id, message)
                raise ArticleFetchError(message)
            if len(response.content) > MAX_ARTICLE_BYTES:
                message = f"HTML статьи больше {MAX_ARTICLE_BYTES} байт"
                self._log_article_error(row, article_id, message)
                raise ArticleFetchError(message)
            return decode_html(response.content, response.headers), len(response.content)
        finally:
            client.close()

    def _fetch_html(
        self, row: Mapping[str, Any], *, max_retries: int | None = None
    ) -> tuple[str, int]:
        return self._fetch_url(
            row, str(row["url"]), max_retries=max_retries
        )

    def _save_article_error(
        self, row: Mapping[str, Any], message: str
    ) -> None:
        conn = db.connect(self.db_path)
        try:
            db.set_article_error(conn, int(row["id"]), message)
        finally:
            conn.close()

    def _log_article_error(
        self, row: Mapping[str, Any], article_id: int, message: str
    ) -> None:
        conn = db.connect(self.db_path)
        try:
            db.add_fetch_log(
                conn,
                created_at=utc_now_iso(),
                source=str(row.get("source_name") or f"article #{article_id}"),
                stage="article",
                error=f"#{article_id}: {message}",
                used_fallback_cache=False,
            )
        except Exception:  # noqa: BLE001 - лог не должен ломать ответ
            pass
        finally:
            conn.close()

    def _save_parsed_article(
        self, row: Mapping[str, Any], parsed: Mapping[str, Any]
    ) -> dict[str, Any]:
        article_id = int(row["id"])
        content_text = str(parsed.get("content_text") or "")
        content_html = str(parsed.get("content_html") or "")
        images = parsed.get("image_urls") or []
        existing_images = str(row.get("image_urls_json") or "[]")
        image_urls_json = (
            json.dumps(images, ensure_ascii=False)
            if isinstance(images, list) and images
            else existing_images
        )
        comments_count = parsed.get("comments_count")
        if not isinstance(comments_count, int) or isinstance(comments_count, bool):
            comments_count = None
        reactions = parsed.get("reactions_json")
        if not isinstance(reactions, str):
            reactions = json.dumps(reactions or {}, ensure_ascii=False)

        conn = db.connect(self.db_path)
        try:
            db.update_article_full(
                conn,
                article_id,
                content_text=content_text,
                content_html=content_html,
                image_urls_json=image_urls_json,
                comments_count=comments_count,
                reactions_json=reactions,
                article_fetched_at=utc_now_iso(),
            )
            updated = db.get_article(conn, article_id)
        finally:
            conn.close()
        if updated is None:
            raise ArticleNotFound(f"статья {article_id} не найдена")
        return updated

    def ensure_article(
        self, article_id: int
    ) -> tuple[dict[str, Any], str | None]:
        """Возвращает статью; при первом открытии скачивает и сохраняет HTML."""
        row = self.get_row(article_id)
        source = str(row.get("source_name") or "?")
        if row.get("article_fetched_at"):
            self._emit(f"[ARTICLE] {source} #{article_id}: из кэша")
            return row, None
        if row.get("article_error"):
            error = str(row["article_error"])
            self._emit(
                f"[ARTICLE] {source} #{article_id}: из кэша недоступности ({error})"
            )
            return row, error
        started = time.monotonic()
        try:
            html_text, downloaded_bytes = self._fetch_html(row)
        except ArticleBlockedError as exc:
            self._emit(f"[ARTICLE] {source} #{article_id}: ошибка {exc}")
            self._save_article_error(row, str(exc))
            return row, str(exc)
        except ArticleFetchError as exc:
            self._emit(f"[ARTICLE] {source} #{article_id}: ошибка {exc}")
            return row, str(exc)
        elapsed = time.monotonic() - started
        self._emit(
            f"[ARTICLE] {source} #{article_id}: скачано "
            f"{downloaded_bytes / 1024:.1f} КБ за {elapsed:.2f} с"
        )

        adapter = adapters.get_adapter(str(row["url"]))
        try:
            parsed = adapter.parse_article(html_text, str(row["url"]))
        except Exception as exc:  # noqa: BLE001 - ошибка парсера не должна ронять сервер
            self._emit(
                f"[ARTICLE] {source} #{article_id}: ошибка разбора статьи: {exc}"
            )
            return row, f"ошибка разбора статьи: {exc}"

        updated = self._save_parsed_article(row, parsed)
        return updated, None

    def refresh_article(self, article_id: int) -> dict[str, Any]:
        """Принудительно перекачивает HTML статьи и обновляет кэш в БД."""
        row = self.get_row(article_id)
        source = str(row.get("source_name") or "?")
        started = time.monotonic()
        try:
            html_text, downloaded_bytes = self._fetch_html(
                row, max_retries=0
            )
        except ArticleBlockedError as exc:
            self._emit(f"[ARTICLE] {source} #{article_id}: ошибка {exc}")
            self._save_article_error(row, str(exc))
            raise
        except ArticleFetchError as exc:
            self._emit(f"[ARTICLE] {source} #{article_id}: ошибка {exc}")
            raise
        adapter = adapters.get_adapter(str(row["url"]))
        try:
            parsed = adapter.parse_article(html_text, str(row["url"]))
        except Exception as exc:  # noqa: BLE001 - ошибка парсера не должна ронять сервер
            message = f"ошибка разбора статьи: {exc}"
            self._emit(f"[ARTICLE] {source} #{article_id}: {message}")
            self._log_article_error(row, article_id, message)
            raise ArticleFetchError(message) from exc
        updated = self._save_parsed_article(row, parsed)
        elapsed = time.monotonic() - started
        self._emit(
            f"[ARTICLE] {source} #{article_id}: обновлено "
            f"{downloaded_bytes / 1024:.1f} КБ за {elapsed:.2f} с"
        )
        return updated

    def load_comments(
        self, article_id: int, *, force: bool = False
    ) -> dict[str, Any]:
        row = self.get_row(article_id)
        source = str(row.get("source_name") or "?")
        if row.get("comments_fetched_at") and not force:
            comments = _json_list(row.get("comments_json"))
            self._emit(
                f"[COMMENTS] {source} #{article_id}: из кэша "
                f"({len(comments)} комментариев)"
            )
            return {
                "ok": True,
                "article_id": article_id,
                "comments": comments,
                "count": len(comments),
                "cached": True,
            }

        try:
            html_text, _downloaded_bytes = self._fetch_html(row)
        except ArticleFetchError as exc:
            self._emit(f"[COMMENTS] {source} #{article_id}: ошибка {exc}")
            raise
        adapter = adapters.get_adapter(str(row["url"]))
        comments_target: str | None = None
        comments_url_fn = getattr(adapter, "comments_url", None)
        if callable(comments_url_fn):
            try:
                comments_target = comments_url_fn(
                    html_text, str(row["url"])
                )
            except Exception:  # noqa: BLE001 - разбор ссылки не должен ломать
                comments_target = None
        comments_html = html_text
        comments_page_url = str(row["url"])
        if comments_target and comments_target != comments_page_url:
            try:
                comments_html, _ = self._fetch_url(row, str(comments_target))
            except ArticleFetchError as exc:
                self._emit(
                    f"[COMMENTS] {source} #{article_id}: ошибка {exc}"
                )
                raise
            comments_page_url = str(comments_target)
        try:
            parsed = adapter.parse_comments(comments_html, comments_page_url)
        except Exception as exc:  # noqa: BLE001
            self._emit(
                f"[COMMENTS] {source} #{article_id}: ошибка разбора: {exc}"
            )
            raise
        supported = parsed is not None
        comments = [
            item for item in (parsed or []) if isinstance(item, dict)
        ]
        conn = db.connect(self.db_path)
        try:
            count_update: int | None = None
            current_count = row.get("comments_count")
            if supported and (
                current_count is None
                or (isinstance(current_count, int) and current_count <= 0)
            ):
                count_update = len(comments)
            db.save_article_comments(
                conn,
                article_id,
                comments_json=json.dumps(comments, ensure_ascii=False),
                comments_fetched_at=utc_now_iso(),
                comments_count=count_update,
            )
        finally:
            conn.close()
        self._emit(
            f"[COMMENTS] {source} #{article_id}: "
            f"{'перезагружено' if force else 'загружено'} "
            f"{len(comments)} комментариев"
        )
        return {
            "ok": True,
            "article_id": article_id,
            "comments": comments,
            "count": len(comments),
            "cached": False,
            "supported": supported,
        }


def _json_list(value: Any) -> list[Any]:
    if not value:
        return []
    try:
        data = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _json_dict(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        data = json.loads(str(value))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _is_allowed_image_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _header_content_type(headers: Mapping[str, Any]) -> str:
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            return str(value).split(";", 1)[0].strip().lower()
    return ""


def _url_image_ext(url: str) -> str | None:
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in CONTENT_TYPE_BY_EXT else None


def fetch_image_response(
    url: str, *, timeout: float, user_agent: str
) -> fetch_module.HttpResponse:
    """Один HTTP-запрос за изображением с таймаутом и User-Agent из config."""
    try:
        response = requests.get(
            url,
            timeout=timeout,
            headers={
                "User-Agent": user_agent,
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
            },
        )
    except requests.RequestException as exc:
        raise ImageError(f"сетевая ошибка: {exc}") from exc
    return fetch_module.HttpResponse(
        response.url or url,
        response.status_code,
        response.content or b"",
        response.headers,
    )


class ImageService:
    """Отдаёт изображения статьи из дискового кэша или скачивает по клику."""

    def __init__(
        self,
        db_path: Path,
        *,
        cache_dir: str | Path | None = None,
        proxy_url: str | None = None,
        timeout: float | None = None,
        user_agent: str = USER_AGENT,
        fetcher: Callable[..., Any] | None = None,
        logger: ServerLogger | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if cache_dir is None:
            raw_cache_dir = Path(IMAGE_CACHE_DIR)
            if not raw_cache_dir.is_absolute():
                raw_cache_dir = BASE_DIR / raw_cache_dir
            self.cache_dir = raw_cache_dir
        else:
            self.cache_dir = Path(cache_dir)
        self.proxy_url = IMAGE_PROXY_URL if proxy_url is None else str(proxy_url)
        self.timeout = IMAGE_TIMEOUT if timeout is None else float(timeout)
        self.user_agent = user_agent
        self.fetcher = fetcher or fetch_image_response
        self.logger = logger

    def _emit(self, text: str) -> None:
        if self.logger is not None:
            self.logger.event(text)

    def _log_error(
        self, row: Mapping[str, Any], article_id: int, index: int, message: str
    ) -> None:
        conn = db.connect(self.db_path)
        try:
            db.add_fetch_log(
                conn,
                created_at=utc_now_iso(),
                source=str(row.get("source_name") or f"article #{article_id}"),
                stage="image",
                error=f"#{article_id} изображение {index}: {message}",
                used_fallback_cache=False,
            )
        except Exception:  # noqa: BLE001 - лог не должен ломать ответ
            pass
        finally:
            conn.close()

    def _resolve_image(
        self, article_id: int, index: int
    ) -> tuple[dict[str, Any], str]:
        conn = db.connect(self.db_path)
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        if row is None:
            raise ImageNotFound(f"статья {article_id} не найдена")
        images = [
            item
            for item in _json_list(row.get("image_urls_json"))
            if isinstance(item, str)
        ]
        if index < 1 or index > len(images):
            raise ImageNotFound(
                f"изображение {index} не найдено у статьи {article_id}"
            )
        url = images[index - 1]
        if not _is_allowed_image_url(url):
            message = f"недопустимый URL изображения: {url}"
            self._log_error(row, article_id, index, message)
            raise ImageInvalid(message)
        return row, url

    def _find_cached(self, url: str) -> tuple[Path | None, str | None]:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        if not self.cache_dir.is_dir():
            return None, None
        for path in sorted(self.cache_dir.glob(f"{digest}.*")):
            if not path.is_file():
                continue
            content_type = CONTENT_TYPE_BY_EXT.get(path.suffix.lower())
            if content_type is not None:
                return path, content_type
        return None, None

    def _store(self, url: str, ext: str, data: bytes) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_dir / f"{digest}{ext}"
        temp = self.cache_dir / f".{digest}.{threading.get_ident()}.tmp"
        try:
            temp.write_bytes(data)
            temp.replace(target)
        finally:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
        return target

    def _proxy_target(self, url: str) -> str:
        if "{" not in self.proxy_url:
            raise ImageError("IMAGE_PROXY_URL должен содержать {url}")
        try:
            return self.proxy_url.format(url=quote(url, safe=""))
        except (KeyError, IndexError, ValueError) as exc:
            raise ImageError(f"некорректный IMAGE_PROXY_URL: {exc}") from exc

    def _choose_type(self, url: str, headers: Mapping[str, Any]) -> tuple[str, str]:
        media_type = _header_content_type(headers)
        if media_type:
            if media_type == "image/svg+xml":
                raise ImageError("изображения SVG не поддерживаются")
            if not media_type.startswith("image/"):
                raise ImageError(f"ожидается изображение, получен {media_type}")
            ext = EXT_BY_CONTENT_TYPE.get(media_type)
            if ext is not None:
                return ext, CONTENT_TYPE_BY_EXT[ext]
            ext = _url_image_ext(url)
            if ext is not None:
                return ext, CONTENT_TYPE_BY_EXT[ext]
            raise ImageError(f"неподдерживаемый тип изображения: {media_type}")
        ext = _url_image_ext(url)
        if ext is not None:
            return ext, CONTENT_TYPE_BY_EXT[ext]
        raise ImageError("не удалось определить тип изображения")

    def _download_one(self, target: str, source_url: str) -> tuple[bytes, str, str]:
        try:
            response = self.fetcher(
                target, timeout=self.timeout, user_agent=self.user_agent
            )
        except Exception as exc:  # noqa: BLE001 - сеть/мок могут бросить что угодно
            raise ImageError(f"сетевая ошибка: {exc}") from exc
        status = int(getattr(response, "status_code", 0) or 0)
        if status != 200:
            raise ImageError(f"HTTP {status}" if status else "пустой HTTP-ответ")
        data = bytes(getattr(response, "content", b"") or b"")
        if not data:
            raise ImageError("пустой ответ")
        if len(data) > MAX_IMAGE_BYTES:
            raise ImageError(
                f"изображение больше {MAX_IMAGE_BYTES // (1024 * 1024)} МБ"
            )
        headers = getattr(response, "headers", None) or {}
        ext, content_type = self._choose_type(source_url, headers)
        return data, content_type, ext

    def _download(self, url: str) -> tuple[bytes, str, str]:
        candidates: list[tuple[str, str]] = []
        proxy_error = ""
        if self.proxy_url:
            try:
                candidates.append((self._proxy_target(url), "прокси"))
            except ImageError as exc:
                proxy_error = f"прокси: {exc}"
        if not any(target == url for target, _label in candidates):
            candidates.append((url, "напрямую"))

        errors: list[str] = []
        if proxy_error:
            errors.append(proxy_error)
        for target, label in candidates:
            try:
                data, content_type, ext = self._download_one(target, url)
                return data, content_type, ext
            except ImageError as exc:
                errors.append(f"{label}: {exc}")
        raise ImageError("; ".join(errors) or "не удалось скачать изображение")

    def get_image(self, article_id: int, index: int) -> tuple[bytes, str, bool]:
        row, url = self._resolve_image(article_id, index)
        source = str(row.get("source_name") or "?")
        cached_path, cached_type = self._find_cached(url)
        if cached_path is not None and cached_type is not None:
            try:
                data = cached_path.read_bytes()
                self._emit(f"[IMAGE] {source} #{article_id} [{index}]: из кэша")
                return data, cached_type, True
            except OSError:
                pass
        try:
            data, content_type, ext = self._download(url)
        except ImageError as exc:
            self._emit(f"[IMAGE] {source} #{article_id} [{index}]: ошибка {exc}")
            self._log_error(row, article_id, index, str(exc))
            raise
        try:
            self._store(url, ext, data)
        except OSError as exc:
            self._emit(
                f"[IMAGE] {source} #{article_id} [{index}]: "
                f"не удалось сохранить в кэш: {exc}"
            )
        self._emit(
            f"[IMAGE] {source} #{article_id} [{index}]: скачано "
            f"{len(data) / 1024:.1f} КБ"
        )
        return data, content_type, False


_IMAGE_JSON_EMPTY = (None, "", "[]")

FILTER_TRUE_VALUES = ("1", "true", "yes", "on")


def parse_article_query(
    query: str, *, default_limit: int = WEB_FEED_LIMIT, maximum_limit: int = 500
) -> tuple[dict[str, Any] | None, str | None]:
    """Разбирает общие query-параметры ленты: q, unread, source, limit, offset."""
    params = parse_qs(query, keep_blank_values=True)
    q = (params.get("q", [""])[0] or "").strip()
    if len(q) > db.MAX_FTS_QUERY_LENGTH:
        q = q[: db.MAX_FTS_QUERY_LENGTH].strip()
    unread = any(
        str(value).strip().lower() in FILTER_TRUE_VALUES
        for value in params.get("unread", [])
    )
    source_raw = (params.get("source", [""])[0] or "").strip()
    source_id: int | None = None
    if source_raw:
        try:
            source_id = int(source_raw)
        except ValueError:
            return None, "source должен быть целым положительным числом"
        if source_id < 1:
            return None, "source должен быть целым положительным числом"

    limit_raw = (params.get("limit", [str(default_limit)])[0] or "").strip()
    try:
        limit = int(limit_raw)
    except ValueError:
        return None, f"limit должен быть целым числом от 1 до {maximum_limit}"
    if limit < 1 or limit > maximum_limit:
        return None, f"limit должен быть целым числом от 1 до {maximum_limit}"

    offset_raw = (params.get("offset", ["0"])[0] or "0").strip()
    try:
        offset = int(offset_raw)
    except ValueError:
        return None, "offset должен быть целым неотрицательным числом"
    if offset < 0:
        return None, "offset должен быть целым неотрицательным числом"

    return {
        "q": q,
        "unread": unread,
        "source_id": source_id,
        "limit": limit,
        "offset": offset,
    }, None


def format_display_date(value: Any) -> str:
    if not value:
        return "дата неизвестна"
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def estimate_reading_time(text: Any) -> int | None:
    """Оценка времени чтения: ~180 слов/мин, минимум 1 минута."""
    if text is None:
        return None
    content = str(text).strip()
    if not content:
        return None
    words = len(content.split())
    if words == 0:
        return None
    return max(1, (words + 179) // 180)


def _article_content_metrics(row: Mapping[str, Any]) -> tuple[int | None, int]:
    text = str(row.get("content_text") or "").strip()
    if not text:
        raw_html = str(row.get("content_html") or "").strip()
        if raw_html:
            text = text_of(parse_html(raw_html)).strip()
    if not text:
        return None, 0
    return estimate_reading_time(text), len(text)


def _parse_bool_setting(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip() in ("0", "1"):
        return value.strip() == "1"
    return None


def load_behavior_settings(conn: Any) -> dict[str, Any]:
    auto_raw = db.get_setting(conn, "auto_refresh_sec", "0")
    try:
        auto_refresh = int(str(auto_raw).strip())
    except (TypeError, ValueError):
        auto_refresh = 0
    if not (auto_refresh == 0 or 60 <= auto_refresh <= 3600):
        auto_refresh = 0

    show = _parse_bool_setting(
        db.get_setting(conn, "show_reading_time", "0")
    )
    polite_raw = db.get_setting(conn, "polite_pause_sec", "0")
    try:
        polite_pause = int(str(polite_raw).strip())
    except (TypeError, ValueError):
        polite_pause = 0
    if not 0 <= polite_pause <= 10:
        polite_pause = 0

    fts = _parse_bool_setting(db.get_setting(conn, "fts_enabled", "1"))
    dedup_enabled = _parse_bool_setting(
        db.get_setting(conn, "dedup_enabled", str(DEDUP_ENABLED))
    )

    def int_option(key: str, default: int, maximum: int) -> int:
        raw = db.get_setting(conn, key, str(default))
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return default
        if value < 0 or value > maximum:
            return default
        return value

    def dedup_window_option() -> int:
        value = int_option(
            "dedup_window_hours", DEDUP_WINDOW_HOURS, 720
        )
        if value < 1:
            return DEDUP_WINDOW_HOURS
        return value

    def dedup_threshold_option() -> float:
        raw = db.get_setting(
            conn,
            "dedup_similarity_threshold",
            str(DEDUP_SIMILARITY_THRESHOLD),
        )
        try:
            value = float(str(raw).strip())
        except (TypeError, ValueError):
            return float(DEDUP_SIMILARITY_THRESHOLD)
        if not 0 < value <= 1:
            return float(DEDUP_SIMILARITY_THRESHOLD)
        return value

    return {
        "auto_refresh_sec": auto_refresh,
        "show_reading_time": bool(show) if show is not None else False,
        "polite_pause_sec": polite_pause,
        "fts_enabled": bool(fts) if fts is not None else True,
        "dedup_enabled": bool(dedup_enabled)
        if dedup_enabled is not None
        else True,
        "dedup_similarity_threshold": dedup_threshold_option(),
        "dedup_window_hours": dedup_window_option(),
        "article_retention_days": int_option(
            "article_retention_days", ARTICLE_RETENTION_DAYS, 3650
        ),
        "image_cache_ttl_days": int_option(
            "image_cache_ttl_days", IMAGE_CACHE_TTL_DAYS, 3650
        ),
        "image_cache_max_mb": int_option(
            "image_cache_max_mb", IMAGE_CACHE_MAX_MB, 1_000_000
        ),
        "fetch_log_max_entries": int_option(
            "fetch_log_max_entries", FETCH_LOG_MAX_ENTRIES, 1_000_000
        ),
    }


def article_to_view(
    row: dict[str, Any], *, include_content: bool = False
) -> dict[str, Any]:
    reading_time_min, text_length = _article_content_metrics(row)
    view = {
        "id": row["id"],
        "source": row["source_name"],
        "title": row["title"],
        "url": row["url"],
        "summary": row["summary"] or "",
        "published_at": row["published_at"],
        "display_date": format_display_date(row["published_at"] or row["fetched_at"]),
        "comments_count": row["comments_count"],
        "has_images": row["image_urls_json"] not in _IMAGE_JSON_EMPTY,
        "is_read": int(row.get("is_read") or 0),
        "read_at": row.get("read_at"),
        "duplicate_of_id": row.get("duplicate_of_id"),
        "duplicate_of_source": row.get("duplicate_of_source_name"),
        "reading_time_min": reading_time_min,
        "text_length": text_length,
    }
    if include_content:
        view["content_text"] = row.get("content_text") or ""
        view["content_html"] = row.get("content_html") or ""
    return view


def _safe_href(value: Any) -> str:
    url = str(value or "")
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    return "#"


def _absolute_http_url(base_url: str, value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    absolute = urljoin(base_url, raw) if base_url else raw
    parsed = urlparse(absolute)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return absolute
    return None


def _article_image_urls(row: Mapping[str, Any]) -> list[str]:
    base_url = str(row.get("url") or "")
    images: list[str] = []
    for item in _json_list(row.get("image_urls_json")):
        if not isinstance(item, str):
            continue
        absolute = _absolute_http_url(base_url, item)
        if absolute and absolute not in images:
            images.append(absolute)
    return images


def _article_plain_text(row: Mapping[str, Any]) -> str:
    content_text = str(row.get("content_text") or "").strip()
    if content_text:
        return content_text
    content_html = str(row.get("content_html") or "").strip()
    if content_html:
        plain = text_of(parse_html(content_html))
        if plain.strip():
            return plain
    return str(row.get("summary") or "").strip()


def _article_comments(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not row.get("comments_fetched_at") and not row.get("comments_json"):
        return []
    return [
        dict(item) for item in _json_list(row.get("comments_json"))
        if isinstance(item, Mapping)
    ]


def build_article_export(row: Mapping[str, Any]) -> dict[str, Any]:
    url = str(row.get("url") or "")
    return {
        "id": int(row["id"]),
        "source": row.get("source_name"),
        "url": url,
        "canonical_url": url,
        "title": row.get("title"),
        "published_at": row.get("published_at"),
        "fetched_at": row.get("fetched_at"),
        "is_read": int(row.get("is_read") or 0),
        "content_text": _article_plain_text(row),
        "image_urls": _article_image_urls(row),
        "comments_count": row.get("comments_count"),
        "reactions_json": _json_dict(row.get("reactions_json")),
        "comments": _article_comments(row),
    }


def build_article_markdown(row: Mapping[str, Any]) -> str:
    title = _json_ws(row.get("title")) or "Без заголовка"
    url = str(row.get("url") or "").strip()
    source = _json_ws(row.get("source_name"))
    date_label = format_display_date(row.get("published_at") or row.get("fetched_at"))
    reactions = _json_dict(row.get("reactions_json"))

    lines: list[str] = [f"# {title}", ""]
    if source:
        lines.append(f"- **Источник:** {source}")
    lines.append(f"- **Дата:** {date_label}")
    if url:
        lines.append(f"- **Оригинал:** [Оригинал]({url})")
    if reactions:
        plus = int(reactions.get("plus", 0) or 0)
        minus = int(reactions.get("minus", 0) or 0)
        score = int(reactions.get("score", plus - minus) or 0)
        lines.append(f"- **Оценки:** +{plus} / −{minus} (итог {score:+d})")

    content_html = str(row.get("content_html") or "").strip()
    body = html_to_markdown(content_html, url) if content_html else ""
    if not body:
        content_text = str(row.get("content_text") or "").strip()
        if content_text:
            body = content_text
    if not body:
        body = str(row.get("summary") or "").strip()
    if body:
        lines.extend(["", body])

    images = _article_image_urls(row)
    if images:
        lines.extend(["", "## Изображения", ""])
        for index, image in enumerate(images, start=1):
            lines.append(f"![Изображение {index}]({image})")

    comments = _article_comments(row)
    if comments:
        lines.extend(["", f"## Комментарии ({len(comments)})"])
        for comment in comments:
            author = _json_ws(comment.get("author")) or "Аноним"
            published = format_display_date(comment.get("published_at"))
            lines.extend(["", f"### {author} — {published}"])
            rating = comment.get("rating")
            if isinstance(rating, Mapping):
                plus = int(rating.get("plus", 0) or 0)
                minus = int(rating.get("minus", 0) or 0)
                score = int(rating.get("score", plus - minus) or 0)
                lines.append(f"Оценка: +{plus} / −{minus} (итог {score:+d})")
                lines.append("")
            text = str(comment.get("text") or "").strip()
            if text:
                lines.append(text)

    return "\n".join(lines).rstrip() + "\n"


def _json_ws(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def article_is_stale(
    row: Mapping[str, Any],
    *,
    now: datetime | None = None,
    ttl_days: int = ARTICLE_REFRESH_TTL_DAYS,
) -> bool:
    raw = row.get("article_fetched_at")
    if not raw:
        return False
    try:
        fetched = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    else:
        fetched = fetched.astimezone(timezone.utc)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment - fetched > timedelta(days=ttl_days)


def _export_links_html(article_id: int) -> str:
    base = f"/api/article/{int(article_id)}/export"
    return (
        '<span class="export-links">Экспорт ('
        f'<a class="export-link" href="{base}?format=json" '
        'target="_blank" rel="noopener noreferrer">JSON</a> / '
        f'<a class="export-link" href="{base}?format=markdown" '
        'target="_blank" rel="noopener noreferrer">Markdown</a>)</span>'
    )


def _article_export_actions_html(article_id: int) -> str:
    base = f"/api/article/{int(article_id)}/export"
    escaped_id = html.escape(str(int(article_id)), quote=True)
    return (
        '<span class="export-actions">'
        f'<a class="secondary-button export-download" '
        f'href="{base}?format=markdown&download=1">Скачать Markdown</a>'
        f'<a class="secondary-button export-download" '
        f'href="{base}?format=json&download=1">Скачать JSON</a>'
        f'<button id="copy-markdown-btn" class="secondary-button" type="button" '
        f'data-article-id="{escaped_id}">Копировать Markdown</button>'
        '<span id="copy-markdown-status" '
        'class="article-refresh-status" role="status"></span>'
        '</span>'
    )


def _card_html(
    article: dict[str, Any], *, show_reading_time: bool = False
) -> str:
    title = html.escape(str(article["title"]), quote=True)
    href = html.escape(_safe_href(article["url"]), quote=True)
    source = html.escape(str(article["source"]), quote=True)
    display_date = html.escape(str(article["display_date"]), quote=True)
    published_at = html.escape(str(article["published_at"] or ""), quote=True)
    comments = article["comments_count"]
    comments_label = "N/A" if comments is None else str(comments)

    reading_html = ""
    reading_time = article.get("reading_time_min")
    text_length = int(article.get("text_length") or 0)
    if show_reading_time and reading_time is not None and text_length > 0:
        reading_html = (
            '\n            <span class="reading-meta">'
            f"≈ {int(reading_time)} мин · {text_length} симв."
            "</span>"
        )

    summary_html = ""
    if article["summary"]:
        summary = html.escape(str(article["summary"]), quote=True)
        summary_html = f'\n        <p class="summary">{summary}</p>'

    is_read = bool(int(article.get("is_read") or 0))
    card_class = "news-card" if is_read else "news-card is-unread"
    new_badge = "" if is_read else '\n            <span class="badge-new">Новое</span>'
    duplicate_of = article.get("duplicate_of_id")
    duplicate_html = ""
    if duplicate_of is not None:
        duplicate_id = int(duplicate_of)
        duplicate_source = html.escape(
            str(article.get("duplicate_of_source") or "—"), quote=True
        )
        duplicate_html = (
            '\n          <p class="duplicate-note">Похоже на '
            f'<a href="/article/{duplicate_id}">#{duplicate_id}</a> '
            f"({duplicate_source})</p>"
        )

    return f"""      <article class="{card_class}" data-article-id="{int(article['id'])}">
        <div class="news-main">
          <div class="news-meta">
            <time datetime="{published_at}">{display_date}</time>
            <span class="source">{source}</span>{reading_html}{new_badge}
          </div>
          <div class="news-title-row">
            <h2 class="news-title"><a href="/article/{int(article['id'])}">{title}</a></h2>
            <a class="original-link" href="{href}" target="_blank" rel="noopener noreferrer">Оригинал ↗</a>
            {_export_links_html(int(article['id']))}
          </div>{duplicate_html}{summary_html}
          <div class="news-actions">
            <span class="comments-count">Комментарии: {html.escape(comments_label)}</span>
            <button type="button" class="comments-button" disabled title="Раздел комментариев появится позже">Комментарии</button>
          </div>
        </div>
        <div class="thumb-placeholder" aria-label="Место для будущих изображений">
          <span>Место для изображения</span>
        </div>
      </article>"""


def status_text(status: dict[str, Any]) -> str:
    if status.get("running"):
        return "Статус: идёт загрузка…"
    last = status.get("last_result")
    if not last:
        return "Статус: ожидание"
    return "Статус: готово" if last.get("ok") else "Статус: завершено с ошибками"


def describe_last_result(result: dict[str, Any] | None) -> str:
    if not result:
        return "Последний запуск: ещё не выполнялся в этом сеансе."
    if not isinstance(result.get("new"), (int, float)):
        return f"Последний запуск: ошибка — {result.get('error', 'неизвестная ошибка')}"

    parts = [
        f"Последний запуск: новых {int(result.get('new', 0))}, "
        f"обновлено {int(result.get('updated', 0) or 0)}, "
        f"пропущено {int(result.get('skipped', 0))}"
    ]
    failures = result.get("failures") or []
    if failures:
        details = []
        for failure in failures:
            if isinstance(failure, dict):
                details.append(
                    f"{failure.get('source', '?')} "
                    f"({failure.get('stage', '?')}: {failure.get('error', '?')})"
                )
            else:
                details.append(str(failure))
        parts.append("упали: " + "; ".join(details))
    else:
        parts.append("источники: без ошибок")

    fallbacks = result.get("fallbacks") or []
    if fallbacks:
        details = []
        for fallback in fallbacks:
            if isinstance(fallback, dict):
                details.append(
                    f"{fallback.get('source', '?')}: {fallback.get('error', '?')}"
                )
            else:
                details.append(str(fallback))
        parts.append("robots.txt из старого кэша: " + "; ".join(details))
    return "; ".join(parts) + "."


def _filters_html(
    filters: Mapping[str, Any], sources: list[Mapping[str, Any]]
) -> str:
    q = html.escape(str(filters.get("q") or ""), quote=True)
    unread_checked = " checked" if filters.get("unread") else ""
    selected_source = filters.get("source_id")
    options = ['<option value="">Все источники</option>']
    for row in sources:
        source_id = int(row["id"])
        selected = " selected" if selected_source == source_id else ""
        name = html.escape(str(row["name"]), quote=True)
        options.append(
            f'<option value="{source_id}"{selected}>{name}</option>'
        )
    return f"""    <form id="filter-form" class="filter-bar" method="get" action="/" role="search">
      <input id="search-input" class="search-input" type="search" name="q" value="{q}" placeholder="Поиск по статьям" aria-label="Поиск по статьям">
      <label class="filter-check"><input id="filter-unread" type="checkbox" name="unread" value="1"{unread_checked}> Только непрочитанные</label>
      <label class="filter-source">Источник:
        <select id="filter-source" name="source" aria-label="Источник">{''.join(options)}</select>
      </label>
      <button class="secondary-button filter-submit" type="submit">Найти</button>
    </form>"""


def _articles_signature(articles: list[dict[str, Any]]) -> str:
    items = [
        [
            article.get("id"),
            article.get("title"),
            article.get("summary") or "",
            article.get("display_date") or "",
            int(article.get("is_read") or 0),
            article.get("comments_count"),
            bool(article.get("has_images")),
            article.get("reading_time_min"),
            int(article.get("text_length") or 0),
            article.get("duplicate_of_id"),
            article.get("duplicate_of_source") or "",
        ]
        for article in articles
    ]
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def render_index(
    articles: list[dict[str, Any]],
    status: dict[str, Any],
    *,
    filters: Mapping[str, Any] | None = None,
    sources: list[Mapping[str, Any]] | None = None,
    show_reading_time: bool = False,
) -> str:
    filters = filters or {}
    if articles:
        feed_html = "\n".join(
            _card_html(article, show_reading_time=show_reading_time)
            for article in articles
        )
    else:
        feed_html = '      <p class="empty">Статей пока нет. Нажмите «Обновить».</p>'
    filters_html = _filters_html(filters, sources or [])
    feed_signature = html.escape(
        _articles_signature(articles), quote=True
    )

    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Новости — локальный агрегатор</title>
{STATIC_HEAD_HTML}
{FAVICON_LINK_HTML}
{THEME_INIT_SCRIPT}
{FONT_INIT_SCRIPT}
{STYLE_LINK_HTML}
{APP_SCRIPT_HTML}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1>Новости</h1>
        <p class="subtitle">Локальная лента из news.db</p>
      </div>
      <div class="topbar-actions">
        <span id="netstat" class="netstat" aria-live="off">Сеть: …</span>
        <a class="back-link" href="/settings">Настройки источников</a>
        <a class="back-link" href="/stats">Статистика</a>
        <a class="back-link" href="/help">Помощь</a>
{FONT_CONTROL_HTML}
{THEME_BUTTON_HTML}
        <button id="refresh-btn" class="refresh-button" type="button">Обновить</button>
      </div>
    </div>
{filters_html}
  </header>

  <main class="container">
    <section class="status-panel" aria-live="polite">
      <p id="refresh-status" class="status-line">{html.escape(status_text(status))}</p>
      <p id="last-result" class="last-result">{html.escape(describe_last_result(status.get("last_result")))}</p>
      <div class="status-actions">
        <button id="mark-all-read-btn" class="mark-all-button" type="button">Отметить все прочитанными</button>
      </div>
    </section>

    <section id="feed" class="feed" data-initial-signature="{feed_signature}" aria-label="Лента новостей">
{feed_html}
    </section>
  </main>

  <footer class="footer">
    Данные: локальная SQLite-база news.db. Внешние CDN, шрифты и скрипты не используются.<br>
    {version_label()}
  </footer>
</body>
</html>
"""


def source_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    fetch_limit = int(row["fetch_limit"])
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "rss_url": row["rss_url"],
        "site_url": row["site_url"],
        "fetch_limit": fetch_limit,
        "disabled": fetch_limit == 0,
        "etag": row["etag"],
        "last_modified": row["last_modified"],
    }


def _valid_http_url(value: str) -> bool:
    if not value or any(char.isspace() for char in value):
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in ("http", "https")
        and bool(parsed.netloc)
        and bool(parsed.hostname)
    )


def _default_site_url(rss_url: str) -> str:
    parsed = urlparse(rss_url)
    return f"{parsed.scheme}://{parsed.netloc}/"


def _parse_source_fetch_limit(
    value: Any, *, allow_string: bool = False
) -> tuple[int | None, str | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return 10, None
    if isinstance(value, bool):
        return None, "fetch_limit должен быть целым числом от 0 до 50"
    if isinstance(value, str):
        if not allow_string:
            return None, "fetch_limit должен быть целым числом от 0 до 50"
        try:
            value = int(value.strip())
        except ValueError:
            return None, "fetch_limit должен быть целым числом от 0 до 50"
    if not isinstance(value, int) or not 0 <= value <= 50:
        return None, "fetch_limit должен быть целым числом от 0 до 50"
    return value, None


def normalize_source_input(
    payload: Any, *, allow_string_limit: bool = False
) -> tuple[dict[str, Any] | None, str | None]:
    """Проверяет и нормализует поля источника для API и импорта."""
    if not isinstance(payload, Mapping):
        return None, "ожидается объект источника"
    name = str(payload.get("name") or "").strip()
    if not name:
        return None, "поле name обязательно"
    if len(name) > 200:
        return None, "name не должен быть длиннее 200 символов"

    rss_url = str(payload.get("rss_url") or "").strip()
    if not rss_url:
        return None, "поле rss_url обязательно"
    if not _valid_http_url(rss_url):
        return None, "rss_url должен быть корректным http/https URL"

    site_url = str(payload.get("site_url") or "").strip()
    if site_url:
        if not _valid_http_url(site_url):
            return None, "site_url должен быть корректным http/https URL"
    else:
        site_url = _default_site_url(rss_url)

    fetch_limit, error = _parse_source_fetch_limit(
        payload.get("fetch_limit"), allow_string=allow_string_limit
    )
    if error is not None or fetch_limit is None:
        return None, error or "некорректный fetch_limit"
    return {
        "name": name,
        "rss_url": rss_url,
        "site_url": site_url,
        "fetch_limit": fetch_limit,
    }, None


def _source_export_items(
    sources: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {
            "name": str(row["name"]),
            "rss_url": str(row["rss_url"]),
            "site_url": str(row["site_url"]),
            "fetch_limit": int(row["fetch_limit"]),
        }
        for row in sources
    ]


def build_sources_export_json(
    sources: list[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "version": 1,
        "exported_at": utc_now_iso(),
        "sources": _source_export_items(sources),
    }


def build_sources_export_opml(sources: list[Mapping[str, Any]]) -> bytes:
    ET.register_namespace("lowrss", LOWRSS_OPML_NS)
    root = ET.Element("opml", {"version": "2.0"})
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "LowRSS sources"
    body = ET.SubElement(root, "body")
    for item in _source_export_items(sources):
        ET.SubElement(
            body,
            "outline",
            {
                "type": "rss",
                "text": item["name"],
                "title": item["name"],
                "xmlUrl": item["rss_url"],
                "htmlUrl": item["site_url"],
                f"{{{LOWRSS_OPML_NS}}}fetchLimit": str(item["fetch_limit"]),
            },
        )
    ET.indent(root, space="  ")
    body_xml = ET.tostring(root, encoding="unicode")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n' + body_xml + "\n"
    ).encode("utf-8")


def _local_xml_name(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def parse_sources_import_json(
    payload: bytes,
) -> tuple[list[Any] | None, str | None]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "JSON должен быть в кодировке UTF-8"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"некорректный JSON: {exc}"
    if isinstance(data, dict) and isinstance(data.get("sources"), list):
        return list(data["sources"]), None
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict) and any(
        key in data for key in ("rss_url", "xmlUrl", "xml_url")
    ):
        return [data], None
    return None, "ожидается JSON-массив источников или объект с полем sources"


def parse_sources_import_opml(
    payload: bytes,
) -> tuple[list[Any] | None, str | None]:
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        return None, f"некорректный OPML/XML: {exc}"
    items: list[dict[str, Any]] = []
    for outline in root.iter():
        if _local_xml_name(outline.tag) != "outline":
            continue
        attrs = {
            _local_xml_name(key): str(value)
            for key, value in outline.attrib.items()
        }
        has_child_outline = any(
            _local_xml_name(child.tag) == "outline" for child in list(outline)
        )
        rss_url = (
            attrs.get("xmlurl")
            or attrs.get("xml_url")
            or attrs.get("rss_url")
            or attrs.get("rssurl")
            or ""
        )
        if not rss_url and has_child_outline:
            continue
        item: dict[str, Any] = {
            "name": attrs.get("text")
            or attrs.get("title")
            or attrs.get("name")
            or "",
            "rss_url": rss_url,
            "site_url": attrs.get("htmlurl")
            or attrs.get("html_url")
            or attrs.get("site_url")
            or attrs.get("siteurl")
            or "",
        }
        fetch_limit = attrs.get("fetchlimit") or attrs.get("fetch_limit")
        if fetch_limit is not None:
            item["fetch_limit"] = fetch_limit
        items.append(item)
    return items, None


def _detect_source_import_format(
    content_type: str,
    payload: bytes,
    filename: str | None = None,
) -> str | None:
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    lower_name = (filename or "").lower()
    if media_type in ("application/json", "text/json") or lower_name.endswith(
        ".json"
    ):
        return "json"
    if media_type in (
        "text/x-opml",
        "application/opml",
        "application/xml",
        "text/xml",
    ) or lower_name.endswith((".opml", ".xml")):
        return "opml"
    stripped = payload.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<"):
        return "opml"
    if stripped.startswith((b"{", b"[")):
        return "json"
    return None


def extract_multipart_file(
    content_type: str, body: bytes
) -> tuple[bytes | None, str | None, str | None, str | None]:
    """Достаёт файл из multipart/form-data: (payload, filename, type, error)."""
    if not re.search(r"boundary=", content_type or "", re.IGNORECASE):
        return None, None, None, "не удалось определить boundary multipart-запроса"
    header = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
    ).encode("latin-1", "replace")
    try:
        message = BytesParser(policy=email_policy).parsebytes(header + body)
    except Exception as exc:  # noqa: BLE001 - битый multipart не должен ронять сервер
        return None, None, None, f"некорректный multipart-запрос: {exc}"
    if not message.is_multipart():
        return None, None, None, "некорректный multipart-запрос"
    fallback: tuple[bytes, str | None, str] | None = None
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        part_payload = part.get_payload(decode=True)
        if part_payload is None:
            continue
        filename = part.get_filename()
        part_type = part.get_content_type()
        if filename:
            return part_payload, filename, part_type, None
        field_name = part.get_param("name", header="content-disposition")
        if field_name in ("file", "sources", "import", "opml", "json"):
            fallback = (part_payload, None, part_type)
        elif fallback is None:
            fallback = (part_payload, None, part_type)
    if fallback is not None:
        return fallback[0], fallback[1], fallback[2], None
    return None, None, None, "файл не найден в multipart-запросе"


def _normalize_import_item(item: Any) -> Any:
    """Поддерживает алиасы полей JSON-импорта (xmlUrl/htmlUrl/title)."""
    if not isinstance(item, Mapping):
        return item
    result = dict(item)
    alias_groups = (
        ("rss_url", ("xmlUrl", "xml_url", "rssUrl", "rssurl")),
        ("site_url", ("htmlUrl", "html_url", "siteUrl", "siteurl")),
        ("name", ("title", "text")),
        ("fetch_limit", ("fetchLimit", "fetchlimit", "lowrss:fetchLimit")),
    )
    for target, aliases in alias_groups:
        if result.get(target) not in (None, ""):
            continue
        for alias in aliases:
            if result.get(alias) not in (None, ""):
                result[target] = result[alias]
                break
    return result


def _source_settings_html(row: Mapping[str, Any]) -> str:
    source_id = int(row["id"])
    name = html.escape(str(row["name"]), quote=True)
    rss_url = html.escape(str(row["rss_url"]), quote=True)
    site_url = html.escape(str(row["site_url"]), quote=True)
    fetch_limit = int(row["fetch_limit"])
    disabled = fetch_limit == 0
    row_class = "source-limit-form is-disabled" if disabled else "source-limit-form"
    badge_hidden = "" if disabled else " hidden"
    return f"""      <form class="{row_class}" data-source-id="{source_id}">
        <div class="source-info">
          <div class="source-name-row">
            <strong class="source-name">{name}</strong>
            <span class="source-disabled-badge"{badge_hidden}>отключён</span>
          </div>
          <a class="source-url" href="{rss_url}" target="_blank" rel="noopener noreferrer">{rss_url}</a>
          <span class="source-site">Сайт: <a href="{site_url}" target="_blank" rel="noopener noreferrer">{site_url}</a></span>
        </div>
        <label class="source-limit-label">Записей на запуск:
          <input class="source-limit-input" type="number" name="fetch_limit" min="0" max="50" step="1" value="{fetch_limit}" required>
        </label>
        <button class="refresh-button" type="submit">Сохранить</button>
        <button class="delete-source-button" type="button" data-source-id="{source_id}" data-source-name="{name}">Удалить</button>
        <span class="source-limit-status" role="status"></span>
      </form>"""


def _settings_select_html(
    options: list[tuple[int, str]], current: int
) -> str:
    values = list(options)
    if all(value != current for value, _label in values):
        values.append((current, f"{current} сек"))
    return "".join(
        f'<option value="{value}"'
        f'{" selected" if value == current else ""}>{html.escape(label, quote=True)}</option>'
        for value, label in values
    )


def render_settings(
    sources: list[Mapping[str, Any]],
    behavior: Mapping[str, Any] | None = None,
) -> str:
    behavior = behavior or {}
    auto_refresh = int(behavior.get("auto_refresh_sec") or 0)
    show_reading = bool(behavior.get("show_reading_time"))
    polite_pause = int(behavior.get("polite_pause_sec") or 0)
    article_retention = int(
        behavior.get("article_retention_days", ARTICLE_RETENTION_DAYS) or 0
    )
    image_cache_ttl = int(
        behavior.get("image_cache_ttl_days", IMAGE_CACHE_TTL_DAYS) or 0
    )
    image_cache_max_mb = int(
        behavior.get("image_cache_max_mb", IMAGE_CACHE_MAX_MB) or 0
    )
    fetch_log_max = int(
        behavior.get("fetch_log_max_entries", FETCH_LOG_MAX_ENTRIES) or 0
    )
    dedup_enabled = bool(behavior.get("dedup_enabled", True))
    dedup_threshold = float(
        behavior.get(
            "dedup_similarity_threshold", DEDUP_SIMILARITY_THRESHOLD
        )
    )
    dedup_window = int(
        behavior.get("dedup_window_hours", DEDUP_WINDOW_HOURS)
    )
    dedup_checked = " checked" if dedup_enabled else ""
    auto_options = [(0, "Выкл"), (60, "1 мин"), (300, "5 мин"), (900, "15 мин")]
    pause_options = [(0, "0 с"), (1, "1 с"), (2, "2 с"), (3, "3 с"), (5, "5 с")]
    auto_select_html = _settings_select_html(auto_options, auto_refresh)
    pause_select_html = _settings_select_html(pause_options, polite_pause)
    reading_checked = " checked" if show_reading else ""

    rows_html = "\n".join(_source_settings_html(row) for row in sources)
    if not rows_html:
        rows_html = '<p class="empty">Источников пока нет.</p>'
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Настройки источников — Новости</title>
{STATIC_HEAD_HTML}
{FAVICON_LINK_HTML}
{THEME_INIT_SCRIPT}
{FONT_INIT_SCRIPT}
{STYLE_LINK_HTML}
{APP_SCRIPT_HTML}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1><a class="brand-link" href="/">Новости</a></h1>
        <p class="subtitle">Настройки источников</p>
      </div>
      <div class="topbar-actions">
        <span id="netstat" class="netstat" aria-live="off">Сеть: …</span>
        <a class="back-link" href="/">← К ленте</a>
        <a class="back-link" href="/stats">Статистика</a>
        <a class="back-link" href="/help">Помощь</a>
{FONT_CONTROL_HTML}
{THEME_BUTTON_HTML}
      </div>
    </div>
  </header>

  <main class="container">
    <section class="settings-panel" aria-label="Настройки источников">
      <h2 class="comments-title">Настройки источников</h2>
      <p class="settings-note">Лимит записей на источник: от 0 до 50. 0 — источник не опрашивается. Для проверки одного URL ставьте 1.</p>
      <div class="settings-list">
{rows_html}
      </div>
    </section>

    <section class="settings-panel" aria-label="Поведение">
      <h2 class="settings-section-title">Поведение</h2>
      <p class="settings-note">Автообновление ленты перечитывает локальную БД и не запускает загрузку источников.</p>
      <form id="behavior-settings-form" class="behavior-form">
        <label class="source-form-field">Автообновление ленты
          <select id="setting-auto-refresh" class="source-form-input" name="auto_refresh_sec">{auto_select_html}</select>
        </label>
        <label class="behavior-check">
          <input id="setting-show-reading-time" type="checkbox" name="show_reading_time"{reading_checked}> Показывать время чтения и размер текста в карточках
        </label>
        <label class="source-form-field">Пауза вежливости между источниками
          <select id="setting-polite-pause" class="source-form-input" name="polite_pause_sec">{pause_select_html}</select>
        </label>
        <div class="source-form-actions">
          <button class="refresh-button" type="submit">Сохранить</button>
          <span id="behavior-settings-status" class="source-limit-status" role="status"></span>
        </div>
      </form>
    </section>

    <section class="settings-panel" aria-label="Дедупликация похожих новостей">
      <h2 class="settings-section-title">Дедупликация похожих новостей</h2>
      <p class="settings-note">Похожие статьи не удаляются: у более поздней появляется пометка со ссылкой на оригинал.</p>
      <form id="dedup-settings-form" class="behavior-form">
        <label class="behavior-check">
          <input id="setting-dedup-enabled" type="checkbox" name="dedup_enabled"{dedup_checked}> Помечать похожие новости как дубликаты
        </label>
        <label class="source-form-field">Порог сходства (0–1)
          <input id="setting-dedup-threshold" class="source-form-input" type="number" name="dedup_similarity_threshold" min="0.01" max="1" step="0.01" value="{dedup_threshold:.2f}" required>
        </label>
        <label class="source-form-field">Окно сравнения, часов
          <input id="setting-dedup-window-hours" class="source-form-input" type="number" name="dedup_window_hours" min="1" max="720" step="1" value="{dedup_window}" required>
        </label>
        <div class="source-form-actions">
          <button class="refresh-button" type="submit">Сохранить</button>
          <span id="dedup-settings-status" class="source-limit-status" role="status"></span>
        </div>
      </form>
      <div class="source-form-actions">
        <button id="run-dedup-btn" class="secondary-button" type="button">Пересчитать дубликаты</button>
        <span id="dedup-status" class="source-limit-status" role="status"></span>
      </div>
    </section>

    <section class="settings-panel" aria-label="Данные и очистка">
      <h2 class="settings-section-title">Данные и очистка</h2>
      <p class="settings-note">0 — соответствующая очистка выключена. Статьи удаляются по дате публикации (если её нет — по дате загрузки).</p>
      <form id="cleanup-settings-form" class="behavior-form">
        <label class="source-form-field">Хранить статьи, дней
          <input id="setting-article-retention-days" class="source-form-input" type="number" name="article_retention_days" min="0" max="3650" step="1" value="{article_retention}" required>
        </label>
        <label class="source-form-field">Хранить кэш картинок, дней
          <input id="setting-image-cache-ttl-days" class="source-form-input" type="number" name="image_cache_ttl_days" min="0" max="3650" step="1" value="{image_cache_ttl}" required>
        </label>
        <label class="source-form-field">Максимум кэша картинок, МБ
          <input id="setting-image-cache-max-mb" class="source-form-input" type="number" name="image_cache_max_mb" min="0" max="1000000" step="1" value="{image_cache_max_mb}" required>
        </label>
        <label class="source-form-field">Записей fetch_log (0 — без ротации)
          <input id="setting-fetch-log-max-entries" class="source-form-input" type="number" name="fetch_log_max_entries" min="0" max="1000000" step="1" value="{fetch_log_max}" required>
        </label>
        <div class="source-form-actions">
          <button class="refresh-button" type="submit">Сохранить</button>
          <span id="cleanup-settings-status" class="source-limit-status" role="status"></span>
        </div>
      </form>
      <div class="source-form-actions">
        <button id="run-cleanup-btn" class="secondary-button" type="button">Выполнить очистку сейчас</button>
        <span id="cleanup-status" class="source-limit-status" role="status"></span>
      </div>
      <div class="source-form-actions">
        <button id="create-backup-btn" class="secondary-button" type="button">Создать резервную копию БД</button>
        <span id="backup-status" class="source-limit-status" role="status"></span>
      </div>
    </section>

    <section class="settings-panel" aria-label="Добавление источника">
      <h2 class="settings-section-title">Добавить источник</h2>
      <form id="add-source-form" class="source-add-form">
        <label class="source-form-field">Название
          <input class="source-form-input" type="text" name="name" maxlength="200" placeholder="Например, Example News" required>
        </label>
        <label class="source-form-field">RSS URL
          <input class="source-form-input" type="url" name="rss_url" placeholder="https://example.com/rss.xml" required>
        </label>
        <label class="source-form-field">URL сайта (необязательно)
          <input class="source-form-input" type="url" name="site_url" placeholder="https://example.com/">
        </label>
        <label class="source-form-field">Записей на запуск
          <input class="source-form-input source-limit-input" type="number" name="fetch_limit" min="0" max="50" step="1" value="10" required>
        </label>
        <div class="source-form-actions">
          <button class="refresh-button" type="submit">Добавить источник</button>
          <span id="add-source-status" class="source-limit-status" role="status"></span>
        </div>
      </form>
    </section>

    <section class="settings-panel" aria-label="Экспорт и импорт источников">
      <h2 class="settings-section-title">Экспорт и импорт</h2>
      <p class="settings-note">Экспорт списка источников: <a href="/api/sources/export?format=opml">OPML</a> · <a href="/api/sources/export?format=json">JSON</a>.</p>
      <form id="import-sources-form" class="source-import-form">
        <label class="source-form-field">Файл OPML или JSON
          <input id="import-sources-file" class="source-form-input" type="file" name="file" accept=".opml,.xml,.json,text/xml,application/xml,application/json,text/x-opml">
        </label>
        <button class="refresh-button" type="submit">Импортировать</button>
      </form>
      <div id="import-sources-report" class="import-report" role="status"></div>
    </section>
  </main>

  <footer class="footer">
    Изменения сохраняются в таблицу sources локальной SQLite-базы news.db.<br>
    {version_label()}
  </footer>
</body>
</html>
"""


def _render_last_runs_html(runs: list[Mapping[str, Any]]) -> str:
    if not runs:
        return '<p class="stats-empty">Записей в журнале пока нет.</p>'
    rows = []
    for run in runs:
        created_at = html.escape(str(run.get("created_at") or "—"), quote=True)
        source = html.escape(str(run.get("source") or "—"), quote=True)
        stage = html.escape(str(run.get("stage") or "—"), quote=True)
        fallback = "да" if int(run.get("used_fallback_cache") or 0) else "нет"
        error = html.escape(str(run.get("error") or ""), quote=True)
        rows.append(
            "          <tr>"
            f"<td>{created_at}</td>"
            f"<td>{source}</td>"
            f"<td>{stage}</td>"
            f"<td>{fallback}</td>"
            f"<td>{error}</td>"
            "</tr>"
        )
    rows_html = "\n".join(rows)
    return f"""      <div class="stats-table-wrap">
        <table class="stats-table">
          <thead>
            <tr><th>Время</th><th>Источник</th><th>Этап</th><th>Старый кэш</th><th>Ошибка</th></tr>
          </thead>
          <tbody>
{rows_html}
          </tbody>
        </table>
      </div>"""


def render_stats(stats: Mapping[str, Any]) -> str:
    articles_count = int(stats.get("articles_count") or 0)
    sources_count = int(stats.get("sources_count") or 0)
    unread_count = int(stats.get("unread_count") or 0)
    db_size_bytes = int(stats.get("db_size_bytes") or 0)
    image_cache_files = int(stats.get("image_cache_files") or 0)
    image_cache_size_bytes = int(stats.get("image_cache_size_bytes") or 0)
    fetch_log_count = int(stats.get("fetch_log_count") or 0)
    backups_count = int(stats.get("backups_count") or 0)
    backups_size_bytes = int(stats.get("backups_size_bytes") or 0)
    last_backup_name = html.escape(
        str(stats.get("last_backup_name") or "—"), quote=True
    )
    version = html.escape(str(stats.get("version") or APP_VERSION), quote=True)
    last_result_html = html.escape(
        describe_last_result(stats.get("last_result"))
    )
    last_runs = stats.get("last_runs")
    runs_html = _render_last_runs_html(
        [item for item in last_runs if isinstance(item, Mapping)]
        if isinstance(last_runs, list)
        else []
    )
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Статистика — Новости</title>
{STATIC_HEAD_HTML}
{FAVICON_LINK_HTML}
{THEME_INIT_SCRIPT}
{FONT_INIT_SCRIPT}
{STYLE_LINK_HTML}
{APP_SCRIPT_HTML}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1><a class="brand-link" href="/">Новости</a></h1>
        <p class="subtitle">Статистика</p>
      </div>
      <div class="topbar-actions">
        <span id="netstat" class="netstat" aria-live="off">Сеть: …</span>
        <a class="back-link" href="/">← К ленте</a>
        <a class="back-link" href="/settings">Настройки источников</a>
        <a class="back-link" href="/help">Помощь</a>
{FONT_CONTROL_HTML}
{THEME_BUTTON_HTML}
      </div>
    </div>
  </header>

  <main class="container">
    <section class="stats-panel" aria-label="Статистика">
      <h2 class="comments-title">Статистика</h2>
      <div class="stats-summary">
        <div class="stats-card">
          <p class="stats-card-label">Статей</p>
          <p class="stats-card-value">{articles_count}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Непрочитанных</p>
          <p class="stats-card-value">{unread_count}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Источников</p>
          <p class="stats-card-value">{sources_count}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Размер БД</p>
          <p class="stats-card-value" title="{db_size_bytes} Б">{format_bytes(db_size_bytes)}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Файлов в кэше картинок</p>
          <p class="stats-card-value">{image_cache_files}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Размер кэша картинок</p>
          <p class="stats-card-value" title="{image_cache_size_bytes} Б">{format_bytes(image_cache_size_bytes)}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Записей в fetch_log</p>
          <p class="stats-card-value">{fetch_log_count}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Резервных копий БД</p>
          <p class="stats-card-value">{backups_count}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Размер резервных копий</p>
          <p class="stats-card-value" title="{backups_size_bytes} Б">{format_bytes(backups_size_bytes)}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Последняя резервная копия</p>
          <p class="stats-card-value stats-card-value-small">{last_backup_name}</p>
        </div>
        <div class="stats-card">
          <p class="stats-card-label">Версия</p>
          <p class="stats-card-value">{version}</p>
        </div>
      </div>
      <p class="settings-note">Данные собраны из локальной базы news.db, кэша изображений и папки backups.</p>
    </section>

    <section class="stats-panel" aria-label="Последний запуск">
      <h2 class="settings-section-title">Последний запуск</h2>
      <p class="settings-note">{last_result_html}</p>
    </section>

    <section class="stats-panel" aria-label="Последние записи fetch_log">
      <h2 class="settings-section-title">Последние записи fetch_log</h2>
{runs_html}
    </section>
  </main>

  <footer class="footer">
    {version_label()}
  </footer>
</body>
</html>
"""


def render_help() -> str:
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Помощь — Новости</title>
{STATIC_HEAD_HTML}
{FAVICON_LINK_HTML}
{THEME_INIT_SCRIPT}
{FONT_INIT_SCRIPT}
{STYLE_LINK_HTML}
{APP_SCRIPT_HTML}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1><a class="brand-link" href="/">Новости</a></h1>
        <p class="subtitle">Помощь и клавиатурные сокращения</p>
      </div>
      <div class="topbar-actions">
        <span id="netstat" class="netstat" aria-live="off">Сеть: …</span>
        <a class="back-link" href="/">← К ленте</a>
        <a class="back-link" href="/settings">Настройки источников</a>
        <a class="back-link" href="/stats">Статистика</a>
{FONT_CONTROL_HTML}
{THEME_BUTTON_HTML}
      </div>
    </div>
  </header>

  <main class="container">
    <section class="help-panel" aria-label="Клавиатурные сокращения">
      <h2 class="comments-title">Клавиатурные сокращения</h2>
      <p class="settings-note">Сокращения не срабатывают, когда фокус находится в поле ввода, текстовом поле или редактируемом блоке. Модальную подсказку также можно открыть клавишей <kbd>?</kbd>.</p>
      <h3 class="settings-section-title">Лента (<code>/</code>)</h3>
      <table class="help-table">
        <thead><tr><th>Клавиша</th><th>Действие</th></tr></thead>
        <tbody>
          <tr><td><kbd>j</kbd></td><td>Выбрать следующую карточку</td></tr>
          <tr><td><kbd>k</kbd></td><td>Выбрать предыдущую карточку</td></tr>
          <tr><td><kbd>o</kbd> / <kbd>Enter</kbd></td><td>Открыть выбранную статью</td></tr>
          <tr><td><kbd>r</kbd></td><td>Запустить обновление ленты (запрос к источникам)</td></tr>
          <tr><td><kbd>?</kbd></td><td>Открыть или закрыть подсказку</td></tr>
        </tbody>
      </table>
      <h3 class="settings-section-title">Статья (<code>/article/&lt;id&gt;</code>)</h3>
      <table class="help-table">
        <thead><tr><th>Клавиша</th><th>Действие</th></tr></thead>
        <tbody>
          <tr><td><kbd>j</kbd></td><td>Перейти к следующему абзацу или секции</td></tr>
          <tr><td><kbd>k</kbd></td><td>Перейти к предыдущему абзацу или секции</td></tr>
          <tr><td><kbd>r</kbd></td><td>Обновить статью</td></tr>
          <tr><td><kbd>c</kbd></td><td>Перейти к комментариям</td></tr>
          <tr><td><kbd>?</kbd></td><td>Открыть или закрыть подсказку</td></tr>
        </tbody>
      </table>
      <p class="settings-note"><kbd>Esc</kbd> закрывает подсказку. Отметить одну статью прочитанной можно, открыв её.</p>
    </section>

    <section class="help-panel" aria-label="Основные страницы">
      <h2 class="comments-title">Основные страницы</h2>
      <ul class="help-pages">
        <li><a href="/"><code>/</code></a> — лента новостей с поиском, фильтром по источнику и непрочитанным.</li>
        <li><a href="/settings"><code>/settings</code></a> — настройки источников, поведение ленты, экспорт и импорт OPML/JSON.</li>
        <li><a href="/stats"><code>/stats</code></a> — статистика базы, кэша изображений и последних запусков.</li>
        <li><code>/article/&lt;id&gt;</code> — страница статьи: полный текст, изображения, комментарии и экспорт JSON/Markdown.</li>
        <li><code>/help</code> — эта страница с подсказками.</li>
      </ul>
    </section>
  </main>

  <footer class="footer">
    {version_label()}
  </footer>
</body>
</html>
"""


def _render_comment(comment: Mapping[str, Any]) -> str:
    author = html.escape(str(comment.get("author") or "Аноним"), quote=True)
    published = format_display_date(comment.get("published_at"))
    rating = comment.get("rating")
    rating_html = ""
    if isinstance(rating, Mapping):
        plus = int(rating.get("plus", 0) or 0)
        minus = int(rating.get("minus", 0) or 0)
        score = int(rating.get("score", plus - minus) or 0)
        rating_html = (
            f'<span class="comment-rating" title="+{plus} / −{minus}">'
            f"оценка: {score:+d}</span>"
        )
    paragraphs = [
        p.strip()
        for p in re.split(r"\n{2,}", str(comment.get("text") or ""))
        if p.strip()
    ]
    text_html = "\n".join(
        f"        <p>{html.escape(paragraph)}</p>" for paragraph in paragraphs
    ) or "        <p></p>"
    return f"""      <article class="comment">
        <div class="comment-head">
          <strong class="comment-author">{author}</strong>
          <time>{html.escape(published)}</time>
          {rating_html}
        </div>
        <div class="comment-text">
{text_html}
        </div>
      </article>"""


def _render_comments_block(row: Mapping[str, Any]) -> str:
    comments_count = row.get("comments_count")
    if comments_count is None:
        return '<p class="comments-na">Комментарии: N/A</p>'

    article_id = int(row["id"])
    title = (
        f'<h2 class="comments-title">Комментарии: {int(comments_count)}</h2>'
    )
    refresh_button = (
        f'<button id="refresh-comments-btn" class="load-comments-button secondary" '
        f'type="button" data-article-id="{article_id}" data-force="1">'
        f"Обновить комментарии</button>"
    )
    error_line = (
        '<p id="comments-error" class="comments-error" role="alert"></p>'
    )
    if row.get("comments_fetched_at"):
        comments = [
            item for item in _json_list(row.get("comments_json"))
            if isinstance(item, Mapping)
        ]
        if comments:
            items = "\n".join(_render_comment(item) for item in comments)
            return (
                f'{title}\n    <div class="comments-list">\n{items}\n    </div>\n'
                f"    {refresh_button}\n    {error_line}"
            )
        return (
            f'{title}\n    <p class="comments-empty">Комментариев пока нет.</p>\n'
            f"    {refresh_button}\n    {error_line}"
        )

    return (
        f'{title}\n'
        f'    <button id="load-comments-btn" class="load-comments-button" '
        f'type="button" data-article-id="{article_id}">Загрузить комментарии</button>\n'
        f"    {refresh_button}\n"
        f"    {error_line}"
    )


def _article_blocked_label(error: str) -> str | None:
    text = str(error or "").strip()
    if text in ("HTTP 403", "HTTP 429"):
        return text
    if "robots" in text.lower():
        return "robots.txt"
    return None


def render_article_page(
    row: Mapping[str, Any], error: str | None = None
) -> str:
    article_id = int(row["id"])
    title = html.escape(str(row.get("title") or "Без заголовка"), quote=True)
    source = html.escape(str(row.get("source_name") or ""), quote=True)
    display_date = html.escape(
        format_display_date(row.get("published_at") or row.get("fetched_at")),
        quote=True,
    )
    url = _safe_href(row.get("url"))
    href = html.escape(url, quote=True)

    content_text = str(row.get("content_text") or "")
    raw_content_html = str(row.get("content_html") or "")
    safe_content_html = (
        sanitize_html(raw_content_html, url)
        if raw_content_html.strip()
        else ""
    )
    if safe_content_html.strip():
        content_html = f"      {safe_content_html}"
    else:
        paragraphs = [
            p.strip()
            for p in re.split(r"\n{2,}", content_text)
            if p.strip()
        ]
        if paragraphs:
            content_html = "\n".join(
                f'      <p>{html.escape(paragraph)}</p>' for paragraph in paragraphs
            )
        else:
            summary = str(row.get("summary") or "").strip()
            content_html = (
                f'      <p>{html.escape(summary)}</p>'
                if summary
                else '      <p class="article-empty">Текст статьи не извлечён.</p>'
            )

    error_html = ""
    if error:
        blocked_label = _article_blocked_label(error)
        if blocked_label is not None:
            error_html = (
                '<p class="article-error" role="alert">'
                f"Полный текст недоступен ({html.escape(blocked_label)}). "
                "Показан анонс из RSS. "
                f'<a class="original-link" href="{href}" '
                'target="_blank" rel="noopener noreferrer">'
                "Открыть оригинал ↗</a></p>"
            )
        else:
            error_html = (
                '<p class="article-error" role="alert">'
                f"Не удалось загрузить полный текст: {html.escape(error)}. "
                "Показан сохранённый анонс.</p>"
            )

    reactions = _json_dict(row.get("reactions_json"))
    reactions_html = ""
    if reactions:
        plus = int(reactions.get("plus", 0) or 0)
        minus = int(reactions.get("minus", 0) or 0)
        score = int(reactions.get("score", plus - minus) or 0)
        reactions_html = (
            f'<span class="article-reactions" title="+{plus} / −{minus}">'
            f"Оценки: +{plus} / −{minus} (итог {score:+d})</span>"
        )

    images = [
        str(item) for item in _json_list(row.get("image_urls_json"))
        if isinstance(item, str)
    ]
    if images:
        placeholders = "\n".join(
            f'      <button type="button" class="article-image-placeholder" '
            f'data-article-id="{article_id}" data-image-index="{index}" '
            f'data-image-url="{html.escape(image, quote=True)}" '
            f'aria-label="Загрузить изображение {index}">'
            f"<span>Место для изображения {index}</span>"
            f"<small>{html.escape(image)}</small></button>"
            for index, image in enumerate(images, start=1)
        )
        images_html = (
            '    <section class="article-images" aria-label="Изображения статьи">\n'
            f"{placeholders}\n    </section>"
        )
    else:
        images_html = ""

    comments_html = _render_comments_block(row)
    loaded_note = (
        "Полный текст загружен и сохранён локально."
        if row.get("article_fetched_at")
        else "Полный текст ещё не загружался."
    )
    stale_note = (
        '<span class="article-stale-note">'
        "Данные могут быть устаревшими — обновить</span>"
        if article_is_stale(row)
        else ""
    )

    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} — Новости</title>
{STATIC_HEAD_HTML}
{FAVICON_LINK_HTML}
{THEME_INIT_SCRIPT}
{FONT_INIT_SCRIPT}
{STYLE_LINK_HTML}
{APP_SCRIPT_HTML}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1><a class="brand-link" href="/">Новости</a></h1>
        <p class="subtitle">{source}</p>
      </div>
      <div class="topbar-actions">
        <span id="netstat" class="netstat" aria-live="off">Сеть: …</span>
        <a class="back-link" href="/settings">Настройки источников</a>
        <a class="back-link" href="/stats">Статистика</a>
        <a class="back-link" href="/help">Помощь</a>
{FONT_CONTROL_HTML}
{THEME_BUTTON_HTML}
        <a class="back-link" href="/">← К ленте</a>
      </div>
    </div>
  </header>

  <main class="container">
    <article class="article-page" data-article-id="{article_id}">
      <h1 class="article-title">{title}</h1>
      <div class="news-meta">
        <time>{display_date}</time>
        <span class="source">{source}</span>
        {reactions_html}
      </div>
      <p class="article-original">
        <a class="original-link" href="{href}" target="_blank" rel="noopener noreferrer">Оригинал ↗</a>
        <a class="comments-link" href="#comments">К комментариям</a>
        {_export_links_html(article_id)}
        {_article_export_actions_html(article_id)}
        <button id="refresh-article-btn" class="secondary-button" type="button" data-article-id="{article_id}">Обновить статью</button>
        <span class="article-loaded-note">{loaded_note}</span>
        {stale_note}
        <span id="article-refresh-status" class="article-refresh-status" role="status"></span>
      </p>
      {error_html}
      <div class="article-content">
{content_html}
      </div>
{images_html}
    </article>

    <section id="comments" class="article-comments" aria-label="Комментарии">
    {comments_html}
    </section>
  </main>

  <footer class="footer">
    {version_label()}
  </footer>
</body>
</html>
"""


class NewsHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        db_path: Path,
        runner: Callable[[Path], dict[str, Any]] | None = None,
        manager: RefreshManager | None = None,
        quiet: bool = False,
        netstat: NetStatMonitor | None = None,
        articles: ArticleService | None = None,
        images: ImageService | None = None,
        logger: ServerLogger | None = None,
        backup_dir: str | Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.backup_dir = _resolve_backup_dir(backup_dir)
        self.quiet = quiet
        self.logger = logger or ServerLogger()
        self.refresh = manager or RefreshManager(
            self.db_path, runner=runner, logger=self.logger
        )
        self.netstat = netstat or NetStatMonitor()
        self.articles = articles or ArticleService(
            self.db_path, logger=self.logger
        )
        self.images = images or ImageService(
            self.db_path, logger=self.logger
        )
        super().__init__(server_address, handler_class)


class NewsRequestHandler(BaseHTTPRequestHandler):
    server_version = "NewsAggregatorWeb/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        message = fmt % args if args else fmt
        logger = getattr(self.server, "logger", None)
        if logger is not None:
            logger.event(f"[WEB] {message}")
        else:
            super().log_message(fmt, *args)

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        if getattr(self.server, "quiet", False):
            return
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 0
        path = urlparse(getattr(self, "path", "")).path
        if path == "/api/netstat" and 0 < status < 400:
            return
        method = getattr(self, "command", "?")
        logger = getattr(self.server, "logger", None)
        if logger is not None:
            logger.event(f"[WEB] {method} {path} {status}")
        else:
            super().log_request(code, size)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _send_not_found(self, path: str) -> None:
        if path.startswith("/api/"):
            self._send_json(404, {"error": "not found", "path": path})
        else:
            self._send_bytes(
                404,
                b"Not found\n",
                "text/plain; charset=utf-8",
            )

    def _read_optional_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return b""
        try:
            length = int(raw_length)
        except ValueError:
            return b""
        if length <= 0:
            return b""
        return self.rfile.read(min(length, 1_000_000))

    def _parse_fetch_limit(self, body: bytes) -> tuple[int | None, str | None]:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "ожидается JSON вида {\"fetch_limit\": 10}"
        if not isinstance(payload, dict) or "fetch_limit" not in payload:
            return None, "поле fetch_limit обязательно"
        value = payload["fetch_limit"]
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 50
        ):
            return None, "fetch_limit должен быть целым числом от 0 до 50"
        return value, None

    def _update_settings(self, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(
                400, {"error": "ожидается JSON-объект настроек"}
            )
            return
        if not isinstance(payload, dict):
            self._send_json(
                400, {"error": "ожидается JSON-объект настроек"}
            )
            return

        updates: dict[str, str] = {}
        if "auto_refresh_sec" in payload:
            value = payload["auto_refresh_sec"]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not (value == 0 or 60 <= value <= 3600)
            ):
                self._send_json(
                    400,
                    {
                        "error": "auto_refresh_sec должен быть 0 или целым числом от 60 до 3600"
                    },
                )
                return
            updates["auto_refresh_sec"] = str(value)
        if "show_reading_time" in payload:
            parsed = _parse_bool_setting(payload["show_reading_time"])
            if parsed is None:
                self._send_json(
                    400,
                    {
                        "error": "show_reading_time должен быть bool или \"0\"/\"1\""
                    },
                )
                return
            updates["show_reading_time"] = "1" if parsed else "0"
        if "polite_pause_sec" in payload:
            value = payload["polite_pause_sec"]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= 10
            ):
                self._send_json(
                    400,
                    {
                        "error": "polite_pause_sec должен быть целым числом от 0 до 10"
                    },
                )
                return
            updates["polite_pause_sec"] = str(value)
        if "fts_enabled" in payload:
            parsed = _parse_bool_setting(payload["fts_enabled"])
            if parsed is None:
                self._send_json(
                    400,
                    {
                        "error": "fts_enabled должен быть bool или \"0\"/\"1\""
                    },
                )
                return
            updates["fts_enabled"] = "1" if parsed else "0"
        if "dedup_enabled" in payload:
            parsed = _parse_bool_setting(payload["dedup_enabled"])
            if parsed is None:
                self._send_json(
                    400,
                    {
                        "error": "dedup_enabled должен быть bool или \"0\"/\"1\""
                    },
                )
                return
            updates["dedup_enabled"] = "1" if parsed else "0"
        if "dedup_window_hours" in payload:
            value = payload["dedup_window_hours"]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= 720
            ):
                self._send_json(
                    400,
                    {
                        "error": "dedup_window_hours должен быть целым числом от 1 до 720"
                    },
                )
                return
            updates["dedup_window_hours"] = str(value)
        if "dedup_similarity_threshold" in payload:
            value = payload["dedup_similarity_threshold"]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 < float(value) <= 1
            ):
                self._send_json(
                    400,
                    {
                        "error": "dedup_similarity_threshold должен быть числом от 0 до 1"
                    },
                )
                return
            updates["dedup_similarity_threshold"] = str(float(value))
        int_settings = (
            ("article_retention_days", 3650),
            ("image_cache_ttl_days", 3650),
            ("image_cache_max_mb", 1_000_000),
            ("fetch_log_max_entries", 1_000_000),
        )
        for key, maximum in int_settings:
            if key not in payload:
                continue
            value = payload[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= maximum
            ):
                self._send_json(
                    400,
                    {
                        "error": f"{key} должен быть целым числом от 0 до {maximum}"
                    },
                )
                return
            updates[key] = str(value)

        conn = db.connect(self.server.db_path)
        try:
            for key, value in updates.items():
                db.set_setting(conn, key, value)
            behavior = load_behavior_settings(conn)
        finally:
            conn.close()
        self._send_json(200, behavior)

    def _update_source_limit(self, source_id: int, body: bytes) -> None:
        fetch_limit, error = self._parse_fetch_limit(body)
        if error is not None or fetch_limit is None:
            self._send_json(400, {"error": error or "некорректный fetch_limit"})
            return
        conn = db.connect(self.server.db_path)
        try:
            updated = db.update_source_limit(conn, source_id, fetch_limit)
            row = db.get_source(conn, source_id) if updated else None
        finally:
            conn.close()
        if row is None:
            self._send_json(
                404, {"error": "source not found", "source_id": source_id}
            )
            return
        source = source_to_dict(row)
        self._send_json(
            200,
            {
                "ok": True,
                "source": source,
                "fetch_limit": source["fetch_limit"],
            },
        )

    def _handle_add_source(self, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(
                400,
                {"error": "ожидается JSON-объект источника"},
            )
            return
        data, error = normalize_source_input(payload)
        if error is not None or data is None:
            self._send_json(400, {"error": error or "некорректные данные источника"})
            return
        conn = db.connect(self.server.db_path)
        try:
            duplicate_message = "Источник с таким rss_url уже существует"
            if (
                db.get_source_by_rss_url(conn, str(data["rss_url"]))
                is not None
            ):
                self._send_json(
                    409,
                    {
                        "error": duplicate_message,
                        "message": duplicate_message,
                        "field": "rss_url",
                        "rss_url": data["rss_url"],
                    },
                )
                return
            try:
                row = db.create_source(
                    conn,
                    name=str(data["name"]),
                    rss_url=str(data["rss_url"]),
                    site_url=str(data["site_url"]),
                    fetch_limit=int(data["fetch_limit"]),
                )
            except sqlite3.IntegrityError:
                self._send_json(
                    409,
                    {
                        "error": duplicate_message,
                        "message": duplicate_message,
                        "field": "rss_url",
                        "rss_url": data["rss_url"],
                    },
                )
                return
            source = source_to_dict(row)
        finally:
            conn.close()
        self._send_json(201, {"ok": True, "source": source})

    def _handle_delete_source(self, source_id: int, query: str) -> None:
        params = parse_qs(query, keep_blank_values=True)
        confirmed = any(
            str(value).strip().lower() in FILTER_TRUE_VALUES
            for value in params.get("confirm", [])
        )
        if not confirmed:
            self._send_json(
                400,
                {
                    "error": "для удаления источника нужен параметр confirm=1",
                    "source_id": source_id,
                },
            )
            return
        conn = db.connect(self.server.db_path)
        try:
            row = db.get_source(conn, source_id)
            if row is None:
                self._send_json(
                    404, {"error": "source not found", "source_id": source_id}
                )
                return
            source = source_to_dict(row)
            removed = db.delete_source(conn, source_id)
        finally:
            conn.close()
        if removed is None:
            self._send_json(
                404, {"error": "source not found", "source_id": source_id}
            )
            return
        self._send_json(
            200,
            {
                "ok": True,
                "source_id": source_id,
                "source": source,
                "deleted": {
                    "articles": removed["articles"],
                    "fts_rows": removed["fts_rows"],
                    "robots_cache": removed["robots_cache"],
                },
            },
        )

    def _handle_export_sources(self, query: str) -> None:
        params = parse_qs(query, keep_blank_values=True)
        values = params.get("format", [])
        export_format = (
            values[0].strip().lower() if values and values[0].strip() else "json"
        )
        if export_format not in ("opml", "json"):
            self._send_json(
                400, {"error": "format должен быть opml или json"}
            )
            return
        conn = db.connect(self.server.db_path)
        try:
            sources = [dict(row) for row in db.get_sources(conn)]
        finally:
            conn.close()
        if export_format == "json":
            payload = build_sources_export_json(sources)
            body = (
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
            self._send_bytes(
                200,
                body,
                "application/json; charset=utf-8",
                extra_headers={
                    "Content-Disposition": 'attachment; filename="lowrss-sources.json"'
                },
            )
            return
        body = build_sources_export_opml(sources)
        self._send_bytes(
            200,
            body,
            "text/x-opml; charset=utf-8",
            extra_headers={
                "Content-Disposition": 'attachment; filename="lowrss-sources.opml"'
            },
        )

    def _handle_import_sources(
        self, content_type: str, body: bytes, query: str
    ) -> None:
        payload = body
        filename: str | None = None
        effective_type = content_type
        if content_type.lower().startswith("multipart/form-data"):
            (
                file_payload,
                filename,
                part_type,
                error,
            ) = extract_multipart_file(content_type, body)
            if error is not None or file_payload is None:
                self._send_json(
                    400, {"error": error or "файл не найден в запросе"}
                )
                return
            payload = file_payload
            effective_type = part_type or ""
        if not payload:
            self._send_json(400, {"error": "пустое тело импорта"})
            return

        params = parse_qs(query, keep_blank_values=True)
        values = params.get("format", [])
        import_format = (
            values[0].strip().lower() if values and values[0].strip() else ""
        )
        if import_format and import_format not in ("opml", "json"):
            self._send_json(
                400, {"error": "format должен быть opml или json"}
            )
            return
        if not import_format:
            import_format = (
                _detect_source_import_format(
                    effective_type, payload, filename
                )
                or ""
            )
        if import_format == "json":
            items, parse_error = parse_sources_import_json(payload)
        elif import_format == "opml":
            items, parse_error = parse_sources_import_opml(payload)
        else:
            self._send_json(
                400,
                {
                    "error": "не удалось определить формат импорта: "
                    "ожидается OPML или JSON"
                },
            )
            return
        if parse_error is not None or items is None:
            self._send_json(
                400, {"error": parse_error or "не удалось разобрать импорт"}
            )
            return

        added: list[dict[str, Any]] = []
        duplicates = 0
        errors: list[dict[str, Any]] = []
        seen_rss_urls: set[str] = set()
        conn = db.connect(self.server.db_path)
        try:
            for index, raw_item in enumerate(items, start=1):
                item = _normalize_import_item(raw_item)
                data, item_error = normalize_source_input(
                    item, allow_string_limit=True
                )
                if item_error is not None or data is None:
                    errors.append(
                        {
                            "index": index,
                            "error": item_error or "некорректные данные источника",
                        }
                    )
                    continue
                rss_url = str(data["rss_url"])
                if (
                    rss_url in seen_rss_urls
                    or db.get_source_by_rss_url(conn, rss_url) is not None
                ):
                    duplicates += 1
                    seen_rss_urls.add(rss_url)
                    continue
                try:
                    row = db.create_source(
                        conn,
                        name=str(data["name"]),
                        rss_url=rss_url,
                        site_url=str(data["site_url"]),
                        fetch_limit=int(data["fetch_limit"]),
                    )
                except sqlite3.IntegrityError:
                    duplicates += 1
                    seen_rss_urls.add(rss_url)
                    continue
                except Exception as exc:  # noqa: BLE001 - ошибка строки в отчёт
                    errors.append(
                        {
                            "index": index,
                            "rss_url": rss_url,
                            "error": str(exc),
                        }
                    )
                    continue
                seen_rss_urls.add(rss_url)
                added.append(source_to_dict(row))
        finally:
            conn.close()

        report = {
            "total": len(items),
            "added": len(added),
            "duplicates": duplicates,
            "skipped": duplicates,
            "errors": errors,
        }
        self._send_json(
            200,
            {
                "ok": True,
                **report,
                "report": report,
                "sources": added,
            },
        )

    def _query_limit(
        self, query: str, *, default: int, maximum: int = 500
    ) -> int | None:
        values = parse_qs(query).get("limit")
        if not values:
            return default
        try:
            limit = int(values[0])
        except (TypeError, ValueError):
            return None
        if limit < 1 or limit > maximum:
            return None
        return limit

    def _load_articles(
        self,
        limit: int,
        *,
        query: str = "",
        unread: bool = False,
        source_id: int | None = None,
        offset: int = 0,
        include_content: bool = False,
    ) -> list[dict[str, Any]]:
        conn = db.connect(self.server.db_path)
        try:
            rows = db.search_articles(
                conn,
                query=query,
                unread=unread,
                source_id=source_id,
                limit=limit,
                offset=offset,
            )
        finally:
            conn.close()
        return [
            article_to_view(row, include_content=include_content)
            for row in rows
        ]

    def _handle_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            filters, error = parse_article_query(parsed.query)
            if error is not None or filters is None:
                self._send_bytes(
                    400,
                    (error or "некорректные параметры").encode("utf-8"),
                    "text/plain; charset=utf-8",
                )
                return
            articles = self._load_articles(
                filters["limit"],
                query=filters["q"],
                unread=filters["unread"],
                source_id=filters["source_id"],
                offset=filters["offset"],
            )
            conn = db.connect(self.server.db_path)
            try:
                sources = [dict(row) for row in db.get_sources(conn)]
                behavior = load_behavior_settings(conn)
            finally:
                conn.close()
            status = self.server.refresh.status()
            body = render_index(
                articles,
                status,
                filters=filters,
                sources=sources,
                show_reading_time=bool(behavior["show_reading_time"]),
            ).encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/settings":
            conn = db.connect(self.server.db_path)
            try:
                sources = [dict(row) for row in db.get_sources(conn)]
                behavior = load_behavior_settings(conn)
            finally:
                conn.close()
            body = render_settings(sources, behavior).encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/stats":
            status = self.server.refresh.status()
            stats = collect_stats(
                self.server.db_path,
                self.server.images.cache_dir,
                status.get("last_result"),
                backup_dir=self.server.backup_dir,
            )
            body = render_stats(stats).encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/help":
            body = render_help().encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/api/stats":
            status = self.server.refresh.status()
            stats = collect_stats(
                self.server.db_path,
                self.server.images.cache_dir,
                status.get("last_result"),
                backup_dir=self.server.backup_dir,
            )
            self._send_json(200, stats)
            return

        if path == "/api/settings":
            conn = db.connect(self.server.db_path)
            try:
                behavior = load_behavior_settings(conn)
            finally:
                conn.close()
            self._send_json(200, behavior)
            return

        if path == "/api/sources":
            conn = db.connect(self.server.db_path)
            try:
                sources = [source_to_dict(row) for row in db.get_sources(conn)]
            finally:
                conn.close()
            self._send_json(200, {"sources": sources, "count": len(sources)})
            return

        if path == "/api/sources/export":
            self._handle_export_sources(parsed.query)
            return

        if path == "/health":
            self._send_json(200, {"status": "ok", "version": APP_VERSION})
            return

        if path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return

        image_match = IMAGE_PATH_RE.match(path)
        if image_match:
            article_id = int(image_match.group(1))
            index = int(image_match.group(2))
            if "url" in parse_qs(parsed.query, keep_blank_values=True):
                self._send_json(
                    400,
                    {
                        "error": "произвольные URL не принимаются: "
                        "используйте индекс изображения из статьи",
                        "article_id": article_id,
                        "index": index,
                    },
                )
                return
            try:
                data, content_type, cached = self.server.images.get_image(
                    article_id, index
                )
            except ImageNotFound as exc:
                self._send_json(
                    404,
                    {
                        "error": str(exc),
                        "article_id": article_id,
                        "index": index,
                    },
                )
                return
            except ImageInvalid as exc:
                self._send_json(
                    400,
                    {
                        "error": str(exc),
                        "article_id": article_id,
                        "index": index,
                    },
                )
                return
            except ImageError as exc:
                self._send_json(
                    502,
                    {
                        "error": str(exc),
                        "article_id": article_id,
                        "index": index,
                    },
                )
                return
            self._send_bytes(
                200,
                data,
                content_type,
                extra_headers={"X-Image-Cache": "HIT" if cached else "MISS"},
                cache_control="public, max-age=3600",
            )
            return

        if path == "/api/netstat":
            try:
                data = self.server.netstat.sample()
            except NetStatError as exc:
                self._send_json(503, {"error": str(exc)})
                return
            self.server.logger.status(format_netstat_status(data))
            self._send_json(200, data)
            return

        export_match = ARTICLE_EXPORT_RE.match(path)
        if export_match:
            article_id = int(export_match.group(1))
            export_params = parse_qs(parsed.query, keep_blank_values=True)
            format_values = export_params.get("format", [])
            export_format = (
                format_values[0].strip().lower() if format_values else "markdown"
            )
            if export_format not in ("json", "markdown"):
                self._send_json(
                    400,
                    {
                        "error": "format должен быть markdown или json",
                        "article_id": article_id,
                    },
                )
                return
            download_values = export_params.get("download", [])
            download = any(
                value.strip().lower() in ("1", "true", "yes", "on")
                for value in download_values
            )
            try:
                row = self.server.articles.get_row(article_id)
            except ArticleNotFound:
                self._send_json(
                    404, {"error": "not found", "article_id": article_id}
                )
                return
            if export_format == "json":
                payload = build_article_export(row)
                if download:
                    body = (
                        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8")
                    self._send_bytes(
                        200,
                        body,
                        "application/json; charset=utf-8",
                        extra_headers={
                            "Content-Disposition": (
                                f'attachment; filename="article-{article_id}.json"'
                            )
                        },
                    )
                else:
                    self._send_json(200, payload)
                return
            body = build_article_markdown(row).encode("utf-8")
            extra_headers = None
            if download:
                extra_headers = {
                    "Content-Disposition": (
                        f'attachment; filename="article-{article_id}.md"'
                    )
                }
            self._send_bytes(
                200,
                body,
                "text/markdown; charset=utf-8",
                extra_headers=extra_headers,
            )
            return

        article_match = ARTICLE_PATH_RE.match(path)
        if article_match:
            article_id = int(article_match.group(1))
            try:
                row, error = self.server.articles.ensure_article(article_id)
            except ArticleNotFound:
                self._send_not_found(path)
                return
            if not int(row.get("is_read") or 0):
                read_at = utc_now_iso()
                conn = db.connect(self.server.db_path)
                try:
                    updated = db.mark_article_read(conn, article_id, read_at)
                finally:
                    conn.close()
                if updated:
                    row = dict(row)
                    row["is_read"] = 1
                    row["read_at"] = read_at
            body = render_article_page(row, error).encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/api/articles":
            filters, error = parse_article_query(parsed.query)
            if error is not None or filters is None:
                self._send_json(400, {"error": error or "некорректные параметры"})
                return
            include_values = parse_qs(parsed.query).get("include_content", [])
            include_content = any(
                value.strip().lower() in ("1", "true", "yes", "on")
                for value in include_values
            )
            articles = self._load_articles(
                filters["limit"],
                query=filters["q"],
                unread=filters["unread"],
                source_id=filters["source_id"],
                offset=filters["offset"],
                include_content=include_content,
            )
            self._send_json(
                200,
                {
                    "articles": articles,
                    "count": len(articles),
                    "limit": filters["limit"],
                    "offset": filters["offset"],
                },
            )
            return

        if path == "/api/status":
            status = self.server.refresh.status()
            status["version"] = APP_VERSION
            self._send_json(200, status)
            return

        if path == "/api/log":
            limit = self._query_limit(parsed.query, default=50)
            if limit is None:
                self._send_json(400, {"error": "limit должен быть целым числом от 1 до 500"})
                return
            conn = db.connect(self.server.db_path)
            try:
                items = db.get_fetch_log(conn, limit)
            finally:
                conn.close()
            self._send_json(200, {"items": items, "count": len(items)})
            return

        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            file_path = STATIC_DIR / filename
            try:
                body = file_path.read_bytes()
            except OSError:
                self._send_not_found(path)
                return
            self._send_bytes(
                200,
                body,
                content_type,
                cache_control="public, max-age=3600",
            )
            return

        self._send_not_found(path)

    def do_GET(self) -> None:
        self._handle_get()

    def do_HEAD(self) -> None:
        self._handle_get()

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        body = self._read_optional_body()
        if parsed.path == "/api/settings":
            self._update_settings(body)
            return
        source_match = SOURCE_PATH_RE.match(parsed.path)
        if source_match:
            self._update_source_limit(int(source_match.group(1)), body)
            return
        self._send_not_found(parsed.path)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        source_match = SOURCE_PATH_RE.match(parsed.path)
        if source_match:
            self._handle_delete_source(
                int(source_match.group(1)), parsed.query
            )
            return
        self._send_not_found(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        body = self._read_optional_body()

        source_limit_match = SOURCE_LIMIT_POST_RE.match(parsed.path)
        if source_limit_match:
            self._update_source_limit(int(source_limit_match.group(1)), body)
            return

        if parsed.path == "/api/sources":
            self._handle_add_source(body)
            return

        if parsed.path == "/api/sources/import":
            self._handle_import_sources(
                self.headers.get("Content-Type", ""),
                body,
                parsed.query,
            )
            return

        comments_match = ARTICLE_COMMENTS_RE.match(parsed.path)
        if comments_match:
            article_id = int(comments_match.group(1))
            force_values = parse_qs(parsed.query).get("force", [])
            force = any(
                value.strip().lower() in ("1", "true", "yes", "on")
                for value in force_values
            )
            try:
                result = self.server.articles.load_comments(
                    article_id, force=force
                )
            except ArticleNotFound:
                self._send_json(
                    404, {"error": "not found", "article_id": article_id}
                )
                return
            except ArticleFetchError as exc:
                self._send_json(
                    502, {"error": str(exc), "article_id": article_id}
                )
                return
            self._send_json(200, result)
            return

        article_refresh_match = ARTICLE_REFRESH_RE.match(parsed.path)
        if article_refresh_match:
            article_id = int(article_refresh_match.group(1))
            try:
                updated = self.server.articles.refresh_article(article_id)
            except ArticleNotFound:
                self._send_json(
                    404, {"error": "not found", "article_id": article_id}
                )
                return
            except ArticleFetchError as exc:
                self._send_json(
                    502, {"error": str(exc), "article_id": article_id}
                )
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "article_id": article_id,
                    "article": article_to_view(updated),
                },
            )
            return

        if parsed.path == "/api/maintenance/backup":
            try:
                summary = db.backup_database(
                    self.server.backup_dir,
                    BACKUP_KEEP_COUNT,
                    db_path=self.server.db_path,
                )
            except (sqlite3.Error, OSError) as exc:
                self._send_json(
                    500,
                    {"ok": False, "error": f"не удалось создать резервную копию: {exc}"},
                )
                return
            message = (
                "[BACKUP] создан файл "
                f"{summary['filename']} ({summary['size_bytes']} Б), "
                f"удалено старых: {summary['deleted']}"
            )
            if self.server.logger is not None:
                self.server.logger.event(message)
            self._send_json(200, {"ok": True, **summary})
            return

        if parsed.path == "/api/maintenance/dedup":
            conn = db.connect(self.server.db_path)
            try:
                summary = db.recompute_duplicates(conn)
            finally:
                conn.close()
            message = (
                "[DEDUP] проверено статей: "
                f"{summary['checked']}, обновлено: {summary['updated']}"
            )
            if self.server.logger is not None:
                self.server.logger.event(message)
            self._send_json(200, {"ok": True, **summary})
            return

        if parsed.path == "/api/maintenance/cleanup":
            conn = db.connect(self.server.db_path)
            try:
                settings = load_behavior_settings(conn)
                summary = db.run_cleanup(
                    settings,
                    conn=conn,
                    image_cache_dir=self.server.images.cache_dir,
                )
            finally:
                conn.close()
            message = (
                "[CLEANUP] удалено статей: "
                f"{summary['articles_deleted']}, файлов кэша: "
                f"{summary['image_cache_files_deleted']} "
                f"({summary['bytes_freed']} Б), записей fetch_log: "
                f"{summary['fetch_log_deleted']}"
            )
            if self.server.logger is not None:
                self.server.logger.event(message)
            self._send_json(200, {"ok": True, **summary})
            return

        if parsed.path == "/api/articles/read-all":
            conn = db.connect(self.server.db_path)
            try:
                updated = db.mark_all_articles_read(conn, utc_now_iso())
            finally:
                conn.close()
            self._send_json(200, {"ok": True, "updated": updated})
            return

        if parsed.path != "/api/refresh":
            self._send_not_found(parsed.path)
            return

        started = self.server.refresh.start()
        payload = self.server.refresh.status()
        payload["started"] = started
        payload["message"] = (
            "Загрузка запущена в фоне" if started else "Загрузка уже идёт"
        )
        self._send_json(202 if started else 409, payload)


def create_server(
    host: str,
    port: int,
    db_path: str | Path,
    *,
    runner: Callable[[Path], dict[str, Any]] | None = None,
    quiet: bool = False,
    netstat: NetStatMonitor | None = None,
    article_client_factory: Callable[[], Any] | None = None,
    article_sleep: Callable[[float], None] = time.sleep,
    image_cache_dir: str | Path | None = None,
    image_proxy_url: str | None = None,
    image_timeout: float | None = None,
    image_fetcher: Callable[..., Any] | None = None,
    logger: ServerLogger | None = None,
    backup_dir: str | Path | None = None,
) -> NewsHTTPServer:
    path = Path(db_path)
    conn = db.connect(path)
    try:
        db.init_db(conn)
    finally:
        conn.close()
    server_logger = logger or ServerLogger()
    articles = ArticleService(
        path,
        client_factory=article_client_factory,
        sleep=article_sleep,
        logger=server_logger,
    )
    images = ImageService(
        path,
        cache_dir=image_cache_dir,
        proxy_url=image_proxy_url,
        timeout=image_timeout,
        fetcher=image_fetcher,
        logger=server_logger,
    )
    return NewsHTTPServer(
        (host, port),
        NewsRequestHandler,
        db_path=path,
        runner=runner,
        quiet=quiet,
        netstat=netstat,
        articles=articles,
        images=images,
        logger=server_logger,
        backup_dir=backup_dir,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Локальный веб-интерфейс новостей")
    parser.add_argument(
        "--host",
        default=WEB_HOST,
        help=f"адрес прослушивания (по умолчанию: {WEB_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=WEB_PORT,
        help=f"порт (по умолчанию: {WEB_PORT})",
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB),
        help=f"путь к базе SQLite (по умолчанию: {DEFAULT_DB})",
    )
    args = parser.parse_args(argv)

    conn = db.connect(args.db)
    try:
        db.init_db(conn)
        db.seed_sources(conn)
    finally:
        conn.close()

    logger = ServerLogger()
    server = create_server(args.host, args.port, args.db, logger=logger)
    logger.event(
        f"[SERVER] старт: http://{args.host}:{args.port}/ (БД: {args.db})"
    )
    logger.event("[SERVER] остановка: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        logger.clear_status()
        logger.event("[SERVER] остановлен")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
