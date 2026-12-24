#!/usr/bin/env python3
"""Минимальный локальный веб-интерфейс для чтения news.db.

Используется только стандартная библиотека Python: http.server, threading, subprocess.
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import db
from config import (
    BASE_DIR,
    DEFAULT_DB,
    WEB_FEED_LIMIT,
    WEB_FETCH_TIMEOUT,
    WEB_HOST,
    WEB_PORT,
)

STATIC_DIR = BASE_DIR / "static"
STATIC_FILES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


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
    ) -> None:
        self.db_path = Path(db_path)
        self.runner = runner or run_fetch_subprocess
        self._lock = threading.Lock()
        self._running = False
        self._started_at: str | None = None
        self._last_result: dict[str, Any] | None = None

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


_IMAGE_JSON_EMPTY = (None, "", "[]")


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


def article_to_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source": row["source_name"],
        "title": row["title"],
        "url": row["url"],
        "summary": row["summary"] or "",
        "published_at": row["published_at"],
        "display_date": format_display_date(row["published_at"] or row["fetched_at"]),
        "comments_count": row["comments_count"],
        "has_images": row["image_urls_json"] not in _IMAGE_JSON_EMPTY,
    }


def _safe_href(value: Any) -> str:
    url = str(value or "")
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    return "#"


def _card_html(article: dict[str, Any]) -> str:
    title = html.escape(str(article["title"]), quote=True)
    href = html.escape(_safe_href(article["url"]), quote=True)
    source = html.escape(str(article["source"]), quote=True)
    display_date = html.escape(str(article["display_date"]), quote=True)
    published_at = html.escape(str(article["published_at"] or ""), quote=True)
    comments = article["comments_count"]
    comments_label = "N/A" if comments is None else str(comments)

    summary_html = ""
    if article["summary"]:
        summary = html.escape(str(article["summary"]), quote=True)
        summary_html = f'\n        <p class="summary">{summary}</p>'

    return f"""      <article class="news-card" data-article-id="{int(article['id'])}">
        <div class="news-main">
          <div class="news-meta">
            <time datetime="{published_at}">{display_date}</time>
            <span class="source">{source}</span>
          </div>
          <h2 class="news-title"><a href="{href}" target="_blank" rel="noopener noreferrer">{title}</a></h2>{summary_html}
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


def render_index(articles: list[dict[str, Any]], status: dict[str, Any]) -> str:
    if articles:
        feed_html = "\n".join(_card_html(article) for article in articles)
    else:
        feed_html = '      <p class="empty">Статей пока нет. Нажмите «Обновить».</p>'

    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Новости — локальный агрегатор</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="/static/style.css">
  <script src="/static/app.js" defer></script>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1>Новости</h1>
        <p class="subtitle">Локальная лента из news.db</p>
      </div>
      <button id="refresh-btn" class="refresh-button" type="button">Обновить</button>
    </div>
  </header>

  <main class="container">
    <section class="status-panel" aria-live="polite">
      <p id="refresh-status" class="status-line">{html.escape(status_text(status))}</p>
      <p id="last-result" class="last-result">{html.escape(describe_last_result(status.get("last_result")))}</p>
    </section>

    <section id="feed" class="feed" aria-label="Лента новостей">
{feed_html}
    </section>
  </main>

  <footer class="footer">
    Данные: локальная SQLite-база news.db. Внешние CDN, шрифты и скрипты не используются.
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
    ) -> None:
        self.db_path = Path(db_path)
        self.quiet = quiet
        self.refresh = manager or RefreshManager(self.db_path, runner=runner)
        super().__init__(server_address, handler_class)


class NewsRequestHandler(BaseHTTPRequestHandler):
    server_version = "NewsAggregatorWeb/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        super().log_message(fmt, *args)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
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

    def _read_optional_body(self) -> None:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return
        try:
            length = int(raw_length)
        except ValueError:
            return
        if length > 0:
            self.rfile.read(min(length, 1_000_000))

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

    def _load_articles(self, limit: int) -> list[dict[str, Any]]:
        conn = db.connect(self.server.db_path)
        try:
            rows = db.get_articles(conn, limit)
        finally:
            conn.close()
        return [article_to_view(row) for row in rows]

    def _handle_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            articles = self._load_articles(WEB_FEED_LIMIT)
            status = self.server.refresh.status()
            body = render_index(articles, status).encode("utf-8")
            self._send_bytes(200, body, "text/html; charset=utf-8")
            return

        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/articles":
            limit = self._query_limit(parsed.query, default=WEB_FEED_LIMIT)
            if limit is None:
                self._send_json(400, {"error": "limit должен быть целым числом от 1 до 500"})
                return
            articles = self._load_articles(limit)
            self._send_json(200, {"articles": articles, "count": len(articles)})
            return

        if path == "/api/status":
            self._send_json(200, self.server.refresh.status())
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
            self._send_bytes(200, body, content_type)
            return

        self._send_not_found(path)

    def do_GET(self) -> None:
        self._handle_get()

    def do_HEAD(self) -> None:
        self._handle_get()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        self._read_optional_body()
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
) -> NewsHTTPServer:
    path = Path(db_path)
    conn = db.connect(path)
    try:
        db.init_db(conn)
    finally:
        conn.close()
    return NewsHTTPServer(
        (host, port),
        NewsRequestHandler,
        db_path=path,
        runner=runner,
        quiet=quiet,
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

    server = create_server(args.host, args.port, args.db)
    print(
        f"Веб-интерфейс: http://{args.host}:{args.port}/ (БД: {args.db})",
        flush=True,
    )
    print("Остановка: Ctrl+C", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка сервера.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
