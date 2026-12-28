#!/usr/bin/env python3
"""MCP-сервер LowRSS: stdio JSON-RPC 2.0 и тонкие обёртки над локальной БД.

Не запускает собственный HTTP-сервер и не делает сетевых запросов (кроме
явного вызова инструмента refresh, который запускает fetch.py).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, TextIO

import db
from config import APP_VERSION, DEFAULT_DB, WEB_FETCH_TIMEOUT
from web import (
    article_to_view,
    build_article_export,
    build_article_markdown,
    run_fetch_subprocess,
)

SERVER_NAME = "lowrss-mcp"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
MAX_TOOL_LIMIT = 500
DEFAULT_TOOL_LIMIT = 20


class ToolError(ValueError):
    """Некорректные аргументы или отсутствие данных для tool-вызова."""


def _as_int(value: Any, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise ToolError(f"{name} должен быть целым числом")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{name} должен быть целым числом") from exc
    if number < minimum:
        raise ToolError(f"{name} должен быть не меньше {minimum}")
    return number


def _as_limit(value: Any, default: int = DEFAULT_TOOL_LIMIT) -> int:
    if value is None:
        return default
    limit = _as_int(value, "limit")
    if limit > MAX_TOOL_LIMIT:
        return MAX_TOOL_LIMIT
    return limit


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _json_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _tool_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_articles",
        "description": (
            "Список сохранённых статей из локальной news.db с фильтрами "
            "по непрочитанным, источнику и полнотекстовому запросу."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "unread": {
                    "type": "boolean",
                    "description": "Только непрочитанные статьи",
                },
                "source": {
                    "type": "integer",
                    "description": "ID источника из таблицы sources",
                },
                "q": {
                    "type": "string",
                    "description": "Полнотекстовый поиск (FTS5)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Максимум статей (1..500, по умолчанию 20)",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_article",
        "description": "Полная сохранённая запись статьи из БД по ID (без сети).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "ID статьи"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "export_article",
        "description": (
            "Экспорт статьи для чтения/проверки: Markdown (по умолчанию) "
            "или JSON (метаданные, текст, изображения, комментарии)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "ID статьи"},
                "format": {
                    "type": "string",
                    "enum": ["markdown", "json"],
                    "description": "Формат экспорта (по умолчанию markdown)",
                },
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_articles",
        "description": "Полнотекстовый поиск по статьям и загруженным комментариям.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Поисковый запрос"},
                "limit": {
                    "type": "integer",
                    "description": "Максимум статей (1..500, по умолчанию 20)",
                },
            },
            "required": ["q"],
            "additionalProperties": False,
        },
    },
    {
        "name": "refresh",
        "description": (
            "Запускает локальный fetch.py и возвращает сводку обновления RSS."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


class LowRSSMCPServer:
    """Обработчик JSON-RPC 2.0 для MCP поверх stdio."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB,
        *,
        fetch_runner: Any = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.fetch_runner = fetch_runner or run_fetch_subprocess

    def _connect(self):
        return db.connect(self.db_path)

    def _list_articles(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        unread = _as_bool(arguments.get("unread"))
        query = str(arguments.get("q") or "").strip()
        source_id: int | None = None
        if arguments.get("source") is not None and str(
            arguments.get("source")
        ).strip() != "":
            source_id = _as_int(arguments.get("source"), "source")
        limit = _as_limit(arguments.get("limit"))
        conn = self._connect()
        try:
            rows = db.search_articles(
                conn,
                query=query,
                unread=unread,
                source_id=source_id,
                limit=limit,
            )
        finally:
            conn.close()
        articles = [article_to_view(row) for row in rows]
        return _tool_result(
            _json_text({"articles": articles, "count": len(articles)})
        )

    def _search_articles(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("q") or "").strip()
        if not query:
            raise ToolError("q обязателен")
        limit = _as_limit(arguments.get("limit"))
        conn = self._connect()
        try:
            rows = db.search_articles(conn, query=query, limit=limit)
        finally:
            conn.close()
        articles = [article_to_view(row) for row in rows]
        return _tool_result(
            _json_text(
                {
                    "q": query,
                    "articles": articles,
                    "count": len(articles),
                }
            )
        )

    def _get_row(self, article_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = db.get_article(conn, article_id)
        finally:
            conn.close()
        if row is None:
            raise ToolError(f"статья {article_id} не найдена")
        return row

    def _get_article(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        article_id = _as_int(arguments.get("id"), "id")
        row = self._get_row(article_id)
        return _tool_result(_json_text(row))

    def _export_article(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        article_id = _as_int(arguments.get("id"), "id")
        export_format = str(arguments.get("format") or "markdown").strip().lower()
        if export_format not in ("markdown", "json"):
            raise ToolError("format должен быть markdown или json")
        row = self._get_row(article_id)
        if export_format == "json":
            return _tool_result(_json_text(build_article_export(row)))
        return _tool_result(build_article_markdown(row))

    def _refresh(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        del arguments
        result = self.fetch_runner(self.db_path)
        return _tool_result(_json_text(result))

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        handlers = {
            "list_articles": self._list_articles,
            "get_article": self._get_article,
            "export_article": self._export_article,
            "search_articles": self._search_articles,
            "refresh": self._refresh,
        }
        handler = handlers.get(name)
        if handler is None:
            raise KeyError(name)
        try:
            return handler(arguments)
        except ToolError as exc:
            return _tool_result(str(exc), is_error=True)

    def _initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        protocol = (
            str(requested)
            if isinstance(requested, str) and requested.strip()
            else DEFAULT_PROTOCOL_VERSION
        )
        return {
            "protocolVersion": protocol,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": APP_VERSION},
        }

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        method = message.get("method")
        has_id = "id" in message
        request_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "Invalid params"},
            }
        if not isinstance(method, str):
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        # Уведомления (без id) не требуют ответа.
        if not has_id:
            return None

        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    raise ValueError("tools/call: не указано имя инструмента")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    raise ValueError("tools/call: arguments должен быть объектом")
                try:
                    result = self.call_tool(tool_name, arguments)
                except KeyError:
                    return {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {
                            "code": -32602,
                            "message": f"Unknown tool: {tool_name}",
                        },
                    }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": -32601,
                        "message": f"Method not found: {method}",
                    },
                }
        except ValueError as exc:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # noqa: BLE001 - ошибка должна вернуться клиенту
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32603, "message": str(exc)},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def serve(self, instream: TextIO, outstream: TextIO) -> None:
        for raw_line in instream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            else:
                response = self.handle(message)
            if response is None:
                continue
            outstream.write(json.dumps(response, ensure_ascii=False) + "\n")
            outstream.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MCP-сервер LowRSS (stdio, JSON-RPC 2.0)"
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
    finally:
        conn.close()

    server = LowRSSMCPServer(args.db)
    try:
        server.serve(sys.stdin, sys.stdout)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
