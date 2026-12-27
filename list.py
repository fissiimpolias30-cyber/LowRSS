#!/usr/bin/env python3
"""Выводит последние сохранённые статьи: дата, источник, заголовок, URL."""

from __future__ import annotations

import argparse
from datetime import datetime

import db
from config import DEFAULT_DB


def _display_date(value: str | None) -> str:
    if not value:
        return "дата неизвестна"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Последние сохранённые статьи")
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB),
        help=f"путь к базе SQLite (по умолчанию: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="сколько статей показать (по умолчанию: 20)",
    )
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit должен быть больше нуля")

    conn = db.connect(args.db)
    try:
        db.init_db(conn)
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(articles)").fetchall()
        }
        has_is_read = "is_read" in columns
        is_read_column = "a.is_read" if has_is_read else "0 AS is_read"
        rows = conn.execute(
            f"""
            SELECT
                a.published_at,
                a.fetched_at,
                s.name AS source_name,
                a.title,
                a.url,
                {is_read_column}
            FROM articles AS a
            JOIN sources AS s ON s.id = a.source_id
            ORDER BY COALESCE(a.published_at, a.fetched_at) DESC, a.id DESC
            LIMIT ?
            """,
            (args.limit,),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        print("Статей пока нет. Сначала запустите: python3 fetch.py")
        return 0

    print("ДАТА (UTC)\tИСТОЧНИК\tЗАГОЛОВОК\tURL")
    for row in rows:
        date = _display_date(row["published_at"] or row["fetched_at"])
        title = " ".join(str(row["title"]).split())
        if has_is_read and not int(row["is_read"] or 0):
            title = f"[NEW] {title}"
        print(f"{date}\t{row['source_name']}\t{title}\t{row['url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
