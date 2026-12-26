#!/usr/bin/env python3
"""Валидатор адаптеров LowRSS: живая и офлайн-проверка по контракту adapters/__init__.

Только stdlib + requests. Картинки не скачиваются. В live-режиме выполняется
один запрос статьи плюс проверка robots.txt через RobotsPolicy.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

import adapters  # noqa: E402
import db  # noqa: E402
import fetch as fetch_module  # noqa: E402
from config import USER_AGENT  # noqa: E402
from web import decode_html  # noqa: E402

LIVE_TIMEOUT = 25.0
MIN_CONTENT_CHARS = 100
SHORT_LINE_CHARS = 30
NAV_SHARE_THRESHOLD = 0.6

SOURCE_DOMAINS = {
    "opennet": "opennet.ru",
    "opennet.ru": "opennet.ru",
    "kod": "kod.ru",
    "kod.ru": "kod.ru",
    "overclockers": "overclockers.ru",
    "overclockers.ru": "overclockers.ru",
    "shazoo": "shazoo.ru",
    "shazoo.ru": "shazoo.ru",
}

COMMENT_REQUIRED = ("author", "text", "rating")


def _adapter_domain(domain: str | None, source_name: str | None) -> str | None:
    if domain:
        raw = domain.strip()
        host = urlparse(raw).hostname if "://" in raw else raw.split("/", 1)[0]
        return (host or raw).strip().lower() or None
    if source_name:
        key = source_name.strip().lower()
        if key in SOURCE_DOMAINS:
            return SOURCE_DOMAINS[key]
        if "." in key:
            return key
    return None


def _lookup_url(url: str | None, domain: str | None, source_name: str | None) -> str:
    host = _adapter_domain(domain, source_name)
    if host:
        return f"https://{host}/"
    if url:
        return url
    return "https://example.invalid/article"


def _result_url(url: str | None, domain: str | None, source_name: str | None) -> str:
    if url:
        return url
    return _lookup_url(None, domain, source_name)


def _issue(level: str, field: str, message: str) -> dict[str, str]:
    return {"level": level, "field": field, "message": message}


def _validate_image_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    parsed = urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _nav_garbage_ratio(text: str) -> float:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 4:
        return 0.0
    short = sum(1 for line in lines if len(line) <= SHORT_LINE_CHARS)
    return short / len(lines)


def _check_comments(parsed_comments: Any, issues: list[dict[str, str]]) -> int | None:
    if parsed_comments is None:
        issues.append(_issue("warn", "comments", "parse_comments вернул None при comments_count > 0"))
        return None
    if not isinstance(parsed_comments, list):
        issues.append(_issue("warn", "comments", "parse_comments вернул не список"))
        return None
    if not parsed_comments:
        issues.append(_issue("warn", "comments", "parse_comments вернул пустой список"))
        return 0

    valid = 0
    for index, item in enumerate(parsed_comments):
        if not isinstance(item, dict):
            issues.append(_issue("warn", "comments", f"комментарий #{index + 1}: не dict"))
            continue
        missing = [key for key in COMMENT_REQUIRED if key not in item]
        if "published_at" not in item and "date" not in item:
            missing.append("published_at")
        if missing:
            issues.append(
                _issue(
                    "warn",
                    "comments",
                    f"комментарий #{index + 1}: нет полей {', '.join(missing)}",
                )
            )
            continue
        valid += 1
    return valid


def validate_parsed(
    adapter: Any,
    html_text: str,
    article_url: str,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    issues: list[dict[str, str]] = []
    info: dict[str, Any] = {}

    try:
        parsed = adapter.parse_article(html_text, article_url)
    except Exception as exc:  # noqa: BLE001 - ошибка адаптера должна попасть в отчёт
        issues.append(_issue("fail", "parse_article", f"исключение: {exc}"))
        return issues, info

    if not isinstance(parsed, dict):
        issues.append(_issue("fail", "parse_article", "результат не dict"))
        return issues, info

    required = ("content_text", "image_urls", "comments_count", "reactions_json")
    missing = [key for key in required if key not in parsed]
    if missing:
        issues.append(
            _issue("fail", "parse_article", f"нет ключей: {', '.join(missing)}")
        )

    content_text = parsed.get("content_text")
    if not isinstance(content_text, str) or not content_text.strip():
        issues.append(_issue("fail", "content_text", "пустой или не строковый текст"))
        content_text = ""
    else:
        length = len(content_text)
        info["content_chars"] = length
        info["content_preview"] = content_text[:200].replace("\n", " ")
        if length <= MIN_CONTENT_CHARS:
            issues.append(
                _issue(
                    "warn",
                    "content_text",
                    f"короткий текст: {length} <= {MIN_CONTENT_CHARS} символов",
                )
            )
        ratio = _nav_garbage_ratio(content_text)
        if ratio >= NAV_SHARE_THRESHOLD:
            issues.append(
                _issue(
                    "warn",
                    "content_text",
                    f"похоже на навигационный мусор: доля коротких строк {ratio:.0%}",
                )
            )

    images = parsed.get("image_urls")
    if not isinstance(images, list):
        issues.append(_issue("fail", "image_urls", "image_urls не список"))
    else:
        invalid = [url for url in images if not _validate_image_url(url)]
        if invalid:
            sample = ", ".join(repr(url) for url in invalid[:3])
            issues.append(
                _issue(
                    "fail",
                    "image_urls",
                    f"невалидные http(s) URL: {len(invalid)} ({sample})",
                )
            )
        info["image_count"] = len(images)
        info["image_urls"] = [url for url in images if isinstance(url, str)][:20]

    comments_count = parsed.get("comments_count")
    if comments_count is not None:
        if isinstance(comments_count, bool) or not isinstance(comments_count, int):
            issues.append(
                _issue("fail", "comments_count", f"ожидается int или None, получено {type(comments_count).__name__}")
            )
            comments_count = None
        elif comments_count < 0:
            issues.append(_issue("fail", "comments_count", f"отрицательное значение: {comments_count}"))
    info["comments_count"] = comments_count

    reactions = parsed.get("reactions_json")
    if isinstance(reactions, dict):
        info["reactions"] = reactions
    elif isinstance(reactions, str):
        try:
            decoded = json.loads(reactions)
            info["reactions"] = decoded
            if not isinstance(decoded, dict):
                issues.append(_issue("warn", "reactions_json", "JSON-строка не объект"))
        except json.JSONDecodeError:
            issues.append(_issue("warn", "reactions_json", "невалидный JSON"))
            info["reactions"] = reactions[:200]
    else:
        issues.append(
            _issue(
                "fail",
                "reactions_json",
                f"ожидается dict или str, получено {type(reactions).__name__}",
            )
        )

    if isinstance(comments_count, int) and comments_count > 0:
        try:
            parsed_comments = adapter.parse_comments(html_text, article_url)
        except Exception as exc:  # noqa: BLE001
            issues.append(_issue("warn", "comments", f"parse_comments исключение: {exc}"))
        else:
            info["comments_parsed_count"] = _check_comments(parsed_comments, issues)

    return issues, info


def clean_html_for_fixture(html_text: str) -> str:
    cleaned = re.sub(
        r"(?is)<(script|style|noscript)\b[^>]*>.*?</\1\s*>", "", html_text
    )
    cleaned = re.sub(r"(?s)<!--.*?-->", "", cleaned)
    cleaned = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", cleaned)
    return cleaned.strip() + "\n"


def _save_fixture(path: str | None, html_text: str) -> str | None:
    if not path:
        return None
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(clean_html_for_fixture(html_text), encoding="utf-8")
    return str(target)


def _status_from_issues(issues: list[dict[str, str]]) -> tuple[str, int]:
    if any(item["level"] == "fail" for item in issues):
        return "FAIL", 2
    if any(item["level"] == "warn" for item in issues):
        return "WARN", 1
    return "PASS", 0


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    lookup = _lookup_url(args.url, args.domain, args.source_name)
    article_url = _result_url(args.url, args.domain, args.source_name)
    adapter = adapters.get_adapter(lookup)
    adapter_name = adapter.__name__.rsplit(".", 1)[-1]

    report: dict[str, Any] = {
        "ok": False,
        "status": "FAIL",
        "exit_code": 2,
        "mode": "offline" if args.html_file else "live",
        "url": article_url,
        "adapter": adapter_name,
        "robots": {"checked": False, "allowed": None, "error": None, "warning": None},
        "http": {"status": None, "requests": 0},
        "issues": [],
        "result": {},
        "saved_fixture": None,
    }
    issues: list[dict[str, str]] = []

    if args.html_file:
        try:
            html_text = Path(args.html_file).read_text(encoding="utf-8")
        except OSError as exc:
            issues.append(_issue("fail", "html-file", f"не удалось прочитать: {exc}"))
            html_text = None
    else:
        if not args.url:
            issues.append(_issue("fail", "url", "для live-проверки нужен --url"))
            html_text = None
        else:
            html_text = _live_fetch(args.url, report, issues)

    if html_text is not None:
        parse_issues, info = validate_parsed(adapter, html_text, article_url)
        issues.extend(parse_issues)
        report["result"] = info
        if args.save_fixture:
            try:
                report["saved_fixture"] = _save_fixture(args.save_fixture, html_text)
            except OSError as exc:
                issues.append(
                    _issue("warn", "save-fixture", f"не удалось сохранить: {exc}")
                )

    report["issues"] = issues
    report["status"], report["exit_code"] = _status_from_issues(issues)
    report["ok"] = report["status"] in ("PASS", "WARN")
    return report


def _live_fetch(
    url: str, report: dict[str, Any], issues: list[dict[str, str]]
) -> str | None:
    client = fetch_module.RateLimitedHttpClient(timeout=LIVE_TIMEOUT, min_interval=0.0)
    conn = db.connect(":memory:")
    try:
        db.init_db(conn)
        robots = fetch_module.RobotsPolicy(
            conn, client, retries=0, sleep=lambda _seconds: None
        )
        decision = robots.check("validate_adapter", url)
        report["robots"] = {
            "checked": True,
            "allowed": bool(decision.allowed),
            "error": decision.error,
            "warning": decision.warning,
        }
        if not decision.allowed:
            message = decision.error or "доступ запрещён robots.txt"
            issues.append(
                _issue(
                    "fail",
                    "robots",
                    f"{message}; доступ заблокирован, обход не выполняется",
                )
            )
            report["http"]["requests"] = client.requests_count
            return None

        try:
            response = client.get(url)
        except fetch_module.FetchError as exc:
            issues.append(_issue("fail", "http", f"сетевая ошибка: {exc}"))
            report["http"]["requests"] = client.requests_count
            return None

        report["http"] = {
            "status": response.status_code,
            "requests": client.requests_count,
        }
        if response.status_code != 200:
            hint = ""
            if response.status_code in (401, 403, 429):
                hint = "; доступ ограничен сайтом, обход не выполняется"
            elif response.status_code in (500, 502, 503, 504):
                hint = "; возможна защита/блокировка, повторов нет"
            issues.append(
                _issue(
                    "fail",
                    "http",
                    f"HTTP {response.status_code}{hint}",
                )
            )
            return None
        return decode_html(response.content, response.headers)
    finally:
        client.close()
        conn.close()


def format_human(report: Mapping[str, Any]) -> str:
    lines = [
        f"Режим: {report['mode']}",
        f"URL: {report['url']}",
        f"Адаптер: {report['adapter']}",
    ]
    robots = report.get("robots") or {}
    if robots.get("checked"):
        allowed = "да" if robots.get("allowed") else "нет"
        lines.append(f"robots.txt: разрешено={allowed}")
        if robots.get("error"):
            lines.append(f"  robots ошибка: {robots['error']}")
        if robots.get("warning"):
            lines.append(f"  robots предупреждение: {robots['warning']}")
    http = report.get("http") or {}
    if http.get("status") is not None:
        lines.append(
            f"HTTP: {http['status']}, запросов: {http.get('requests', 0)}"
        )
    result = report.get("result") or {}
    if result:
        lines.append(
            "Текст: {chars} симв., картинок: {images}, комментариев: {comments}".format(
                chars=result.get("content_chars", 0),
                images=result.get("image_count", 0),
                comments=result.get("comments_count"),
            )
        )
        if result.get("content_preview"):
            lines.append(f"  превью: {result['content_preview']}")
    if report.get("saved_fixture"):
        lines.append(f"Фикстура сохранена: {report['saved_fixture']}")
    issues = report.get("issues") or []
    if issues:
        lines.append("Замечания:")
        for item in issues:
            lines.append(f"  [{item['level'].upper()}] {item['field']}: {item['message']}")
    else:
        lines.append("Замечаний нет.")
    lines.append(f"ИТОГ: {report['status']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Проверка адаптера статьи LowRSS (PASS=0, WARN=1, FAIL=2)."
    )
    parser.add_argument("--url", help="URL статьи для live-проверки или выбора адаптера")
    parser.add_argument("--html-file", help="офлайн-проверка по локальной HTML-фикстуре")
    parser.add_argument("--source-name", help="имя источника для выбора адаптера")
    parser.add_argument("--domain", help="домен для выбора адаптера")
    parser.add_argument("--json", action="store_true", help="вывести отчёт в JSON")
    parser.add_argument(
        "--save-fixture",
        metavar="PATH",
        help="сохранить полученный/прочитанный HTML (без скриптов) для тестов",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.url and not args.html_file:
        parser.error("нужен --url или --html-file")
    report = build_report(args)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(format_human(report))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
