"""Схема SQLite и общие операции с базой news.db."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import urlparse

from config import (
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
    SOURCES,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    rss_url       TEXT NOT NULL,
    site_url      TEXT NOT NULL,
    fetch_limit   INTEGER NOT NULL DEFAULT 10
                  CHECK (fetch_limit BETWEEN 0 AND 50),
    etag          TEXT,
    last_modified TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sources_rss_url
    ON sources (rss_url);

CREATE TABLE IF NOT EXISTS articles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id        INTEGER NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
    guid             TEXT NOT NULL,
    url              TEXT NOT NULL,
    title            TEXT NOT NULL,
    summary          TEXT,
    published_at     TEXT,
    fetched_at       TEXT NOT NULL,
    content_text     TEXT,
    content_html     TEXT,
    image_urls_json  TEXT NOT NULL DEFAULT '[]',
    comments_count   INTEGER,
    reactions_json   TEXT NOT NULL DEFAULT '{}',
    comments_json    TEXT,
    article_fetched_at  TEXT,
    article_error       TEXT,
    comments_fetched_at TEXT,
    metadata_updated_at TEXT,
    is_read          INTEGER NOT NULL DEFAULT 0,
    read_at          TEXT,
    duplicate_of_id  INTEGER
);

-- Основной ключ дедупликации: (source_id, guid).
CREATE UNIQUE INDEX IF NOT EXISTS ux_articles_source_guid
    ON articles (source_id, guid);

-- Fallback-дедупликация по URL (URL считается уникальным между источниками).
CREATE UNIQUE INDEX IF NOT EXISTS ux_articles_url
    ON articles (url);

CREATE INDEX IF NOT EXISTS ix_articles_published_at
    ON articles (published_at DESC);

CREATE TABLE IF NOT EXISTS robots_cache (
    robots_url  TEXT PRIMARY KEY,
    content     TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fetch_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at          TEXT NOT NULL,
    source              TEXT NOT NULL,
    stage               TEXT NOT NULL CHECK (stage IN ('robots', 'rss', 'image', 'article')),
    error               TEXT NOT NULL,
    used_fallback_cache INTEGER NOT NULL DEFAULT 0
                            CHECK (used_fallback_cache IN (0, 1))
);

CREATE INDEX IF NOT EXISTS ix_fetch_log_created_at
    ON fetch_log (created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Полнотекстовый поиск FTS5; rowid совпадает с articles.id.
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    title,
    summary,
    content_text,
    comments_text,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

_FETCH_LOG_TABLE_SQL = """
CREATE TABLE fetch_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at          TEXT NOT NULL,
    source              TEXT NOT NULL,
    stage               TEXT NOT NULL CHECK (stage IN ('robots', 'rss', 'image', 'article')),
    error               TEXT NOT NULL,
    used_fallback_cache INTEGER NOT NULL DEFAULT 0
                            CHECK (used_fallback_cache IN (0, 1))
)
"""


def connect(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    # timeout/busy_timeout нужны, чтобы веб-интерфейс мог читать БД во время fetch.
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


_ARTICLE_MIGRATION_COLUMNS = (
    ("comments_json", "TEXT"),
    ("article_fetched_at", "TEXT"),
    ("article_error", "TEXT"),
    ("comments_fetched_at", "TEXT"),
    ("metadata_updated_at", "TEXT"),
    ("content_html", "TEXT"),
    ("is_read", "INTEGER NOT NULL DEFAULT 0"),
    ("read_at", "TEXT"),
    ("duplicate_of_id", "INTEGER"),
)

_SOURCE_MIGRATION_COLUMNS = (
    (
        "fetch_limit",
        "INTEGER NOT NULL DEFAULT 10 CHECK (fetch_limit BETWEEN 0 AND 50)",
    ),
    ("etag", "TEXT"),
    ("last_modified", "TEXT"),
)


def get_setting(
    conn: sqlite3.Connection, key: str, default: str | None = None
) -> str | None:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return default
    return str(row["value"])


def set_setting(conn: sqlite3.Connection, key: str, value: object) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (str(key), str(value)),
        )


def _comments_text(comments_json: object) -> str:
    """Извлекает текст комментариев из comments_json для FTS-индекса."""
    if not comments_json:
        return ""
    try:
        data = json.loads(str(comments_json))
    except (TypeError, ValueError):
        return ""
    parts: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in ("text", "comment", "content") and isinstance(item, str):
                    parts.append(item)
                else:
                    walk(item)

    walk(data)
    return "\n".join(part for part in parts if part)


def _reindex_article(conn: sqlite3.Connection, article_id: int) -> None:
    """Пересобирает строку articles_fts для одной статьи (без commit)."""
    row = conn.execute(
        """
        SELECT title, summary, content_text, comments_json
        FROM articles
        WHERE id = ?
        """,
        (article_id,),
    ).fetchone()
    conn.execute("DELETE FROM articles_fts WHERE rowid = ?", (article_id,))
    if row is None:
        return
    conn.execute(
        """
        INSERT INTO articles_fts (
            rowid, title, summary, content_text, comments_text
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            article_id,
            str(row["title"] or ""),
            str(row["summary"] or ""),
            str(row["content_text"] or ""),
            _comments_text(row["comments_json"]),
        ),
    )


def _backfill_fts(conn: sqlite3.Connection) -> None:
    """Досоздаёт FTS-индекс для статей, которых ещё нет в articles_fts."""
    rows = conn.execute(
        """
        SELECT id FROM articles
        WHERE id NOT IN (SELECT rowid FROM articles_fts)
        """
    ).fetchall()
    for row in rows:
        _reindex_article(conn, int(row["id"]))


MAX_FTS_QUERY_LENGTH = 200


def build_fts_query(raw: object) -> str:
    """Безопасно превращает пользовательский запрос в FTS5 MATCH-выражение."""
    text = re.sub(r"[\x00-\x1f]+", " ", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip()[:MAX_FTS_QUERY_LENGTH]
    # Кавычки убираем, а каждый токен заключаем в кавычки: операторы FTS5
    # (OR/AND/NOT/NEAR, *, -, :, скобки) становятся обычным текстом.
    text = text.replace('"', " ")
    tokens = [token for token in text.split() if token]
    return " ".join(f'"{token}"' for token in tokens)


def _fts_enabled(conn: sqlite3.Connection) -> bool:
    value = get_setting(conn, "fts_enabled", "1")
    return str(value or "1").strip().lower() not in ("0", "false", "no", "off")


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Миграция уже существующих баз, созданных до появления новых полей.
    article_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(articles)").fetchall()
    }
    for name, column_type in _ARTICLE_MIGRATION_COLUMNS:
        if name not in article_columns:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {name} {column_type}")
    source_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(sources)").fetchall()
    }
    for name, column_type in _SOURCE_MIGRATION_COLUMNS:
        if name not in source_columns:
            conn.execute(f"ALTER TABLE sources ADD COLUMN {name} {column_type}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_articles_duplicate_of_id "
        "ON articles (duplicate_of_id)"
    )
    _migrate_fetch_log_stage(conn)
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('fts_enabled', '1')"
    )
    conn.executemany(
        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
        (
            ("dedup_enabled", str(DEDUP_ENABLED)),
            (
                "dedup_similarity_threshold",
                str(DEDUP_SIMILARITY_THRESHOLD),
            ),
            ("dedup_window_hours", str(DEDUP_WINDOW_HOURS)),
        ),
    )
    _backfill_fts(conn)
    conn.commit()


def _migrate_fetch_log_stage(conn: sqlite3.Connection) -> None:
    """Пересоздаёт fetch_log старой схемы, разрешая stage='image' и 'article'."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'fetch_log'"
    ).fetchone()
    if row is None:
        return
    table_sql = str(row["sql"] or "")
    if all(stage in table_sql for stage in ("'robots'", "'rss'", "'image'", "'article'")):
        return
    conn.execute("ALTER TABLE fetch_log RENAME TO fetch_log_old")
    conn.execute(_FETCH_LOG_TABLE_SQL)
    conn.execute(
        """
        INSERT INTO fetch_log (
            id, created_at, source, stage, error, used_fallback_cache
        )
        SELECT id, created_at, source, stage, error, used_fallback_cache
        FROM fetch_log_old
        """
    )
    conn.execute("DROP TABLE fetch_log_old")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_fetch_log_created_at "
        "ON fetch_log (created_at DESC)"
    )


def seed_sources(
    conn: sqlite3.Connection,
    sources: Iterable[Mapping[str, str]] = SOURCES,
) -> None:
    """Добавляет стартовые источники, не меняя уже существующие записи."""
    with conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO sources (name, rss_url, site_url)
            VALUES (:name, :rss_url, :site_url)
            """,
            list(sources),
        )


def get_sources(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, name, rss_url, site_url, fetch_limit, etag, last_modified
        FROM sources
        ORDER BY id
        """
    ).fetchall()


def get_source(conn: sqlite3.Connection, source_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, name, rss_url, site_url, fetch_limit, etag, last_modified
        FROM sources
        WHERE id = ?
        """,
        (source_id,),
    ).fetchone()


def get_source_by_rss_url(
    conn: sqlite3.Connection, rss_url: str
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, name, rss_url, site_url, fetch_limit, etag, last_modified
        FROM sources
        WHERE rss_url = ?
        """,
        (rss_url,),
    ).fetchone()


def create_source(
    conn: sqlite3.Connection,
    *,
    name: str,
    rss_url: str,
    site_url: str,
    fetch_limit: int = 10,
) -> sqlite3.Row:
    """Создаёт источник. При дубле rss_url поднимает sqlite3.IntegrityError."""
    if (
        isinstance(fetch_limit, bool)
        or not isinstance(fetch_limit, int)
        or not 0 <= fetch_limit <= 50
    ):
        raise ValueError("fetch_limit должен быть целым числом от 0 до 50")
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO sources (name, rss_url, site_url, fetch_limit)
            VALUES (?, ?, ?, ?)
            """,
            (name, rss_url, site_url, fetch_limit),
        )
        row = conn.execute(
            """
            SELECT id, name, rss_url, site_url, fetch_limit, etag, last_modified
            FROM sources
            WHERE id = ?
            """,
            (int(cursor.lastrowid),),
        ).fetchone()
    if row is None:
        raise sqlite3.IntegrityError("источник не создан")
    return row


def _url_host(value: object) -> str:
    try:
        return (urlparse(str(value or "")).hostname or "").lower()
    except ValueError:
        return ""


def delete_source(
    conn: sqlite3.Connection, source_id: int
) -> dict[str, int] | None:
    """Удаляет источник, его статьи и строки FTS. None — источник не найден.

    Записи robots_cache удаляются только для хостов, которые больше не
    используются оставшимися источниками.
    """
    source = get_source(conn, source_id)
    if source is None:
        return None
    with conn:
        article_ids = [
            int(row["id"])
            for row in conn.execute(
                "SELECT id FROM articles WHERE source_id = ?", (source_id,)
            ).fetchall()
        ]
        fts_deleted = 0
        for article_id in article_ids:
            existed = (
                conn.execute(
                    "SELECT 1 FROM articles_fts WHERE rowid = ?", (article_id,)
                ).fetchone()
                is not None
            )
            conn.execute(
                "DELETE FROM articles_fts WHERE rowid = ?", (article_id,)
            )
            if existed:
                fts_deleted += 1
        cursor = conn.execute(
            "DELETE FROM articles WHERE source_id = ?", (source_id,)
        )
        articles_deleted = max(0, int(cursor.rowcount or 0))
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))

        removed_hosts = {
            _url_host(source["rss_url"]),
            _url_host(source["site_url"]),
        }
        removed_hosts.discard("")
        remaining_hosts: set[str] = set()
        for row in conn.execute(
            "SELECT rss_url, site_url FROM sources"
        ).fetchall():
            remaining_hosts.add(_url_host(row["rss_url"]))
            remaining_hosts.add(_url_host(row["site_url"]))
        remaining_hosts.discard("")
        stale_hosts = removed_hosts - remaining_hosts

        robots_deleted = 0
        if stale_hosts:
            for row in conn.execute(
                "SELECT robots_url FROM robots_cache"
            ).fetchall():
                robots_url = str(row["robots_url"])
                if _url_host(robots_url) in stale_hosts:
                    cursor = conn.execute(
                        "DELETE FROM robots_cache WHERE robots_url = ?",
                        (robots_url,),
                    )
                    robots_deleted += max(0, int(cursor.rowcount or 0))
    return {
        "articles": articles_deleted,
        "fts_rows": fts_deleted,
        "robots_cache": robots_deleted,
    }


def update_source_limit(
    conn: sqlite3.Connection, source_id: int, fetch_limit: int
) -> bool:
    """Обновляет лимит записей источника (0..50). False — источник не найден."""
    if (
        isinstance(fetch_limit, bool)
        or not isinstance(fetch_limit, int)
        or not 0 <= fetch_limit <= 50
    ):
        raise ValueError("fetch_limit должен быть целым числом от 0 до 50")
    with conn:
        cursor = conn.execute(
            "UPDATE sources SET fetch_limit = ? WHERE id = ?",
            (fetch_limit, source_id),
        )
    return cursor.rowcount > 0


def update_source_conditional(
    conn: sqlite3.Connection,
    source_id: int,
    *,
    etag: str | None,
    last_modified: str | None,
) -> bool:
    """Сохраняет валидаторы conditional GET после ответа 200."""
    with conn:
        cursor = conn.execute(
            """
            UPDATE sources
            SET etag = ?, last_modified = ?
            WHERE id = ?
            """,
            (etag, last_modified, source_id),
        )
    return cursor.rowcount > 0


def article_exists(
    conn: sqlite3.Connection, source_id: int, guid: str, url: str
) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM articles
        WHERE (source_id = ? AND guid = ?) OR url = ?
        LIMIT 1
        """,
        (source_id, guid, url),
    ).fetchone()
    return row is not None


def get_article_by_identity(
    conn: sqlite3.Connection, source_id: int, guid: str, url: str
) -> dict[str, object] | None:
    """Находит существующую статью по (source_id, guid) или fallback-URL."""
    row = conn.execute(
        """
        SELECT
            id, source_id, guid, url, title, summary, published_at,
            fetched_at, image_urls_json, metadata_updated_at
        FROM articles
        WHERE (source_id = ? AND guid = ?) OR url = ?
        ORDER BY CASE WHEN source_id = ? AND guid = ? THEN 0 ELSE 1 END, id
        LIMIT 1
        """,
        (source_id, guid, url, source_id, guid),
    ).fetchone()
    return dict(row) if row is not None else None


_DEDUP_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)
_DEDUP_STOPWORDS = frozenset(
    """
    и в во не что он на я с со как а то все она так его но да ты к у же вы за
    бы по только ее мне было вот от меня еще нет о из ему теперь когда даже ну
    вдруг ли если уже или ни быть был него до вас нибудь опять уж вам ведь там
    потом себя ничего ей может они тут где есть надо ней для мы тебя их чем
    была сам чтоб без будто чего раз тоже себе под будет ж тогда кто этот того
    потому этого какой совсем ним здесь этом один почти мой тем чтобы нее
    сейчас были куда зачем всех никогда можно при наконец два об другой хоть
    после над больше тот через эти нас про всего них какая много разве три эту
    моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя такой им
    более всегда конечно всю между это как так та также это
    the and for with that this from are was were will have has had not but you
    your they their about into over after before more than then when what which
    who how can could would should its his her our out all any its
    """.split()
)


def normalize_dedup_text(value: object) -> str:
    """Нижний регистр, пунктуация и лишние пробелы убираются."""
    text = str(value or "").casefold()
    text = _DEDUP_PUNCT_RE.sub(" ", text)
    return " ".join(text.split())


def dedup_tokens(value: object) -> set[str]:
    """Значимые токены текста без стоп-слов и однобуквенных слов."""
    tokens: set[str] = set()
    for token in normalize_dedup_text(value).split():
        if token in _DEDUP_STOPWORDS:
            continue
        if len(token) == 1 and not token.isdigit():
            continue
        tokens.add(token)
    return tokens


def text_similarity(left: object, right: object) -> float:
    """Сходство двух текстов через Jaccard по множествам токенов."""
    left_tokens = dedup_tokens(left)
    right_tokens = dedup_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    union = left_tokens | right_tokens
    if not union:
        return 0.0
    return len(left_tokens & right_tokens) / len(union)


# Удобный алиас для тестов и внешних вызовов.
title_similarity = text_similarity


def _dedup_settings(conn: sqlite3.Connection) -> dict[str, object]:
    raw_enabled = get_setting(conn, "dedup_enabled", str(DEDUP_ENABLED))
    enabled = str(raw_enabled or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    raw_window = get_setting(
        conn, "dedup_window_hours", str(DEDUP_WINDOW_HOURS)
    )
    try:
        window_hours = int(str(raw_window).strip())
    except (TypeError, ValueError):
        window_hours = DEDUP_WINDOW_HOURS
    if window_hours < 1:
        window_hours = DEDUP_WINDOW_HOURS
    raw_threshold = get_setting(
        conn,
        "dedup_similarity_threshold",
        str(DEDUP_SIMILARITY_THRESHOLD),
    )
    try:
        threshold = float(str(raw_threshold).strip())
    except (TypeError, ValueError):
        threshold = DEDUP_SIMILARITY_THRESHOLD
    if not 0 < threshold <= 1:
        threshold = DEDUP_SIMILARITY_THRESHOLD
    return {
        "enabled": enabled,
        "window_hours": window_hours,
        "threshold": threshold,
    }


def _parse_effective_time(row: object) -> datetime | None:
    try:
        published = row["published_at"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        published = None
    try:
        fetched = row["fetched_at"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        fetched = None
    raw = published or fetched
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _article_dedup_score(
    title_a: object,
    summary_a: object,
    title_b: object,
    summary_b: object,
) -> float:
    title_score = text_similarity(title_a, title_b)
    combined_a = f"{title_a or ''} {summary_a or ''}".strip()
    combined_b = f"{title_b or ''} {summary_b or ''}".strip()
    combined_score = text_similarity(combined_a, combined_b)
    return max(title_score, combined_score)


def _assign_duplicate_uncommitted(
    conn: sqlite3.Connection, article_id: int
) -> int | None:
    """Проставляет duplicate_of_id по более ранней похожей статье (без commit)."""
    settings = _dedup_settings(conn)
    if not settings["enabled"]:
        return None
    row = conn.execute(
        """
        SELECT id, title, summary, published_at, fetched_at, duplicate_of_id
        FROM articles
        WHERE id = ?
        """,
        (article_id,),
    ).fetchone()
    if row is None:
        return None
    current_time = _parse_effective_time(row)
    if current_time is None:
        return None
    window = timedelta(hours=int(settings["window_hours"]))
    threshold = float(settings["threshold"])
    rows = conn.execute(
        """
        SELECT id, title, summary, published_at, fetched_at
        FROM articles
        WHERE id != ? AND duplicate_of_id IS NULL
        """,
        (article_id,),
    ).fetchall()
    best_id: int | None = None
    best_score = 0.0
    for candidate in rows:
        candidate_time = _parse_effective_time(candidate)
        if candidate_time is None or candidate_time > current_time:
            continue
        if current_time - candidate_time > window:
            continue
        candidate_id = int(candidate["id"])
        if candidate_time == current_time and candidate_id >= article_id:
            continue
        score = _article_dedup_score(
            row["title"],
            row["summary"],
            candidate["title"],
            candidate["summary"],
        )
        if score < threshold:
            continue
        if score > best_score or (
            score == best_score and (best_id is None or candidate_id < best_id)
        ):
            best_score = score
            best_id = candidate_id
    conn.execute(
        "UPDATE articles SET duplicate_of_id = ? WHERE id = ?",
        (best_id, article_id),
    )
    return best_id


def recompute_duplicates(
    conn: sqlite3.Connection,
    *,
    window_hours: int | None = None,
    threshold: float | None = None,
    enabled: bool | None = None,
) -> dict[str, object]:
    """Пересчитывает duplicate_of_id по всей БД за окно DEDUP_WINDOW_HOURS."""
    settings = _dedup_settings(conn)
    use_enabled = bool(settings["enabled"]) if enabled is None else bool(enabled)
    if not use_enabled:
        return {"updated": 0, "checked": 0, "enabled": False}
    use_window = (
        int(settings["window_hours"]) if window_hours is None else int(window_hours)
    )
    use_threshold = (
        float(settings["threshold"]) if threshold is None else float(threshold)
    )
    window = timedelta(hours=max(1, use_window))
    rows = conn.execute(
        """
        SELECT id, title, summary, published_at, fetched_at, duplicate_of_id
        FROM articles
        ORDER BY COALESCE(NULLIF(TRIM(published_at), ''), fetched_at) ASC, id ASC
        """
    ).fetchall()
    canonical: list[dict[str, object]] = []
    updates: list[tuple[int | None, int]] = []
    checked = 0
    updated = 0
    for row in rows:
        checked += 1
        current_id = int(row["id"])
        current_time = _parse_effective_time(row)
        best_id: int | None = None
        best_score = 0.0
        if current_time is not None:
            for candidate in canonical:
                candidate_time = candidate["time"]
                assert isinstance(candidate_time, datetime)
                if current_time - candidate_time > window:
                    continue
                score = _article_dedup_score(
                    row["title"],
                    row["summary"],
                    candidate["title"],
                    candidate["summary"],
                )
                if score < use_threshold:
                    continue
                candidate_id = int(candidate["id"])
                if score > best_score or (
                    score == best_score
                    and (best_id is None or candidate_id < best_id)
                ):
                    best_score = score
                    best_id = candidate_id
        old_value = (
            int(row["duplicate_of_id"])
            if row["duplicate_of_id"] is not None
            else None
        )
        if old_value != best_id:
            updated += 1
            updates.append((best_id, current_id))
        if best_id is None and current_time is not None:
            canonical.append(
                {
                    "id": current_id,
                    "title": row["title"],
                    "summary": row["summary"],
                    "time": current_time,
                }
            )
    if updates:
        with conn:
            conn.executemany(
                "UPDATE articles SET duplicate_of_id = ? WHERE id = ?",
                updates,
            )
    return {
        "updated": updated,
        "checked": checked,
        "enabled": True,
    }


def insert_article(conn: sqlite3.Connection, article: Mapping[str, object]) -> bool:
    """Вставляет статью. False означает, что сработал уникальный индекс."""
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO articles (
                    source_id, guid, url, title, summary, published_at,
                    fetched_at, metadata_updated_at, content_text,
                    image_urls_json, comments_count, reactions_json
                ) VALUES (
                    :source_id, :guid, :url, :title, :summary, :published_at,
                    :fetched_at, :fetched_at, :content_text,
                    :image_urls_json, :comments_count, :reactions_json
                )
                """,
                article,
            )
            article_id = int(cursor.lastrowid)
            _reindex_article(conn, article_id)
            _assign_duplicate_uncommitted(conn, article_id)
        return True
    except sqlite3.IntegrityError:
        return False


def update_article_metadata(
    conn: sqlite3.Connection,
    article_id: int,
    *,
    title: str,
    summary: str | None,
    published_at: str | None,
    image_urls_json: str,
    metadata_updated_at: str,
) -> None:
    """Обновляет только RSS-метаданные, не трогая текст, комментарии и is_read."""
    with conn:
        conn.execute(
            """
            UPDATE articles
            SET title = ?,
                summary = ?,
                published_at = ?,
                image_urls_json = ?,
                metadata_updated_at = ?
            WHERE id = ?
            """,
            (
                title,
                summary,
                published_at,
                image_urls_json,
                metadata_updated_at,
                article_id,
            ),
        )
        _reindex_article(conn, article_id)
        _assign_duplicate_uncommitted(conn, article_id)


def get_robots_cache(
    conn: sqlite3.Connection, robots_url: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT robots_url, content, fetched_at FROM robots_cache WHERE robots_url = ?",
        (robots_url,),
    ).fetchone()


def save_robots_cache(
    conn: sqlite3.Connection,
    robots_url: str,
    content: str,
    fetched_at: str,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO robots_cache (robots_url, content, fetched_at)
            VALUES (?, ?, ?)
            ON CONFLICT (robots_url) DO UPDATE SET
                content = excluded.content,
                fetched_at = excluded.fetched_at
            """,
            (robots_url, content, fetched_at),
        )


def add_fetch_log(
    conn: sqlite3.Connection,
    *,
    created_at: str,
    source: str,
    stage: str,
    error: str,
    used_fallback_cache: bool = False,
) -> int:
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO fetch_log (
                created_at, source, stage, error, used_fallback_cache
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (created_at, source, stage, error, int(bool(used_fallback_cache))),
        )
    return int(cursor.lastrowid)


def get_fetch_log(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, object]]:
    rows = conn.execute(
        """
        SELECT id, created_at, source, stage, error, used_fallback_cache
        FROM fetch_log
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def _chunks(values: list[int], size: int = 500) -> Iterable[list[int]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def delete_old_articles(
    conn: sqlite3.Connection,
    retention_days: int,
    *,
    now: datetime | None = None,
) -> int:
    """Удаляет статьи старше N дней и синхронно чистит articles_fts.

    Возраст считается по published_at; если он пустой/не задан — по fetched_at.
    """
    if retention_days <= 0:
        return 0
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = (moment - timedelta(days=int(retention_days))).isoformat(
        timespec="seconds"
    )
    rows = conn.execute(
        """
        SELECT id FROM articles
        WHERE julianday(COALESCE(NULLIF(TRIM(published_at), ''), fetched_at))
              < julianday(?)
        """,
        (cutoff,),
    ).fetchall()
    ids = [int(row[0]) for row in rows]
    if not ids:
        return 0
    with conn:
        for chunk in _chunks(ids):
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"DELETE FROM articles_fts WHERE rowid IN ({placeholders})",
                chunk,
            )
            conn.execute(
                f"DELETE FROM articles WHERE id IN ({placeholders})",
                chunk,
            )
    return len(ids)


def rotate_fetch_log(conn: sqlite3.Connection, max_entries: int) -> int:
    """Оставляет только последние max_entries записей fetch_log (по id)."""
    if max_entries <= 0:
        return 0
    with conn:
        cursor = conn.execute(
            """
            DELETE FROM fetch_log
            WHERE id NOT IN (
                SELECT id FROM fetch_log ORDER BY id DESC LIMIT ?
            )
            """,
            (int(max_entries),),
        )
    return max(int(cursor.rowcount or 0), 0)


def backup_database(
    backup_dir: str | Path = BACKUP_DIR,
    keep_count: int = BACKUP_KEEP_COUNT,
    *,
    db_path: str | Path = DEFAULT_DB,
    now: datetime | None = None,
) -> dict[str, object]:
    """Создаёт резервную копию через VACUUM INTO и удаляет старые копии."""
    directory = Path(backup_dir)
    if not directory.is_absolute():
        directory = BASE_DIR / directory
    directory.mkdir(parents=True, exist_ok=True)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    target = directory / f"news-{moment.strftime('%Y%m%d-%H%M%S')}.db"
    # Если копия за эту секунду уже есть, сдвигаем метку на следующую секунду.
    while target.exists():
        moment = moment + timedelta(seconds=1)
        target = directory / f"news-{moment.strftime('%Y%m%d-%H%M%S')}.db"

    conn = connect(db_path)
    try:
        if conn.in_transaction:
            conn.commit()
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()

    size_bytes = target.stat().st_size
    try:
        keep = int(keep_count)
    except (TypeError, ValueError):
        keep = BACKUP_KEEP_COUNT
    keep = max(1, keep)
    backups = sorted(
        (
            entry
            for entry in directory.glob("news-*.db")
            if entry.is_file()
        ),
        key=lambda entry: entry.name,
        reverse=True,
    )
    deleted = 0
    for old_backup in backups[keep:]:
        try:
            old_backup.unlink()
        except OSError:
            continue
        deleted += 1
    return {
        "filename": target.name,
        "name": target.name,
        "size_bytes": size_bytes,
        "deleted": deleted,
    }


def cleanup_image_cache(
    cache_dir: str | Path,
    *,
    ttl_days: int = 0,
    max_mb: int = 0,
    now: datetime | float | None = None,
) -> dict[str, int]:
    """Удаляет устаревшие/лишние файлы кэша картинок.

    Сначала удаляются файлы старше ttl_days по mtime, затем при превышении
    лимита max_mb — самые старые файлы по mtime. Каталоги, исчезнувшие и
    нечитаемые файлы пропускаются без ошибок.
    """
    result = {"files_deleted": 0, "bytes_freed": 0}
    if ttl_days <= 0 and max_mb <= 0:
        return result
    path = Path(cache_dir)
    if not path.is_dir():
        return result
    if now is None:
        now_ts = time.time()
    elif isinstance(now, datetime):
        now_ts = now.timestamp()
    else:
        now_ts = float(now)

    entries: list[tuple[Path, float, int]] = []
    try:
        iterator = path.iterdir()
    except OSError:
        return result
    for entry in iterator:
        try:
            if not entry.is_file():
                continue
            stat_result = entry.stat()
            entries.append(
                (entry, float(stat_result.st_mtime), int(stat_result.st_size))
            )
        except OSError:
            continue

    remaining: list[tuple[Path, float, int]] = []
    ttl_cutoff = now_ts - ttl_days * 86400 if ttl_days > 0 else None
    for entry, mtime, size in entries:
        if ttl_cutoff is not None and mtime < ttl_cutoff:
            try:
                entry.unlink()
            except OSError:
                remaining.append((entry, mtime, size))
                continue
            result["files_deleted"] += 1
            result["bytes_freed"] += size
        else:
            remaining.append((entry, mtime, size))

    if max_mb > 0:
        limit_bytes = int(max_mb) * 1024 * 1024
        total = sum(size for _entry, _mtime, size in remaining)
        if total > limit_bytes:
            remaining.sort(key=lambda item: (item[1], item[0].name))
            for entry, _mtime, size in remaining:
                if total <= limit_bytes:
                    break
                try:
                    entry.unlink()
                except OSError:
                    continue
                total -= size
                result["files_deleted"] += 1
                result["bytes_freed"] += size
    return result


def _cleanup_int(
    settings: Mapping[str, object], key: str, default: int
) -> int:
    value = settings.get(key, default)
    if isinstance(value, bool):
        return default
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if number > 0 else 0


def run_cleanup(
    settings: Mapping[str, object] | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    db_path: str | Path = DEFAULT_DB,
    image_cache_dir: str | Path | None = None,
    now: datetime | float | None = None,
) -> dict[str, int]:
    """Выполняет очистку статей, кэша картинок и fetch_log по настройкам.

    settings — отображение с ключами article_retention_days,
    image_cache_ttl_days, image_cache_max_mb, fetch_log_max_entries.
    Если settings=None, значения читаются из таблицы settings (с дефолтами).
    """
    if settings is None:
        settings = {}
        if conn is not None:
            settings = {
                "article_retention_days": get_setting(
                    conn,
                    "article_retention_days",
                    str(ARTICLE_RETENTION_DAYS),
                ),
                "image_cache_ttl_days": get_setting(
                    conn,
                    "image_cache_ttl_days",
                    str(IMAGE_CACHE_TTL_DAYS),
                ),
                "image_cache_max_mb": get_setting(
                    conn,
                    "image_cache_max_mb",
                    str(IMAGE_CACHE_MAX_MB),
                ),
                "fetch_log_max_entries": get_setting(
                    conn,
                    "fetch_log_max_entries",
                    str(FETCH_LOG_MAX_ENTRIES),
                ),
            }

    retention_days = _cleanup_int(
        settings, "article_retention_days", ARTICLE_RETENTION_DAYS
    )
    ttl_days = _cleanup_int(settings, "image_cache_ttl_days", IMAGE_CACHE_TTL_DAYS)
    max_mb = _cleanup_int(settings, "image_cache_max_mb", IMAGE_CACHE_MAX_MB)
    max_log = _cleanup_int(
        settings, "fetch_log_max_entries", FETCH_LOG_MAX_ENTRIES
    )

    if image_cache_dir is None:
        raw_dir = settings.get("image_cache_dir")
        if raw_dir:
            cache_dir = Path(str(raw_dir))
        else:
            cache_dir = Path(IMAGE_CACHE_DIR)
            if not cache_dir.is_absolute():
                cache_dir = BASE_DIR / cache_dir
    else:
        cache_dir = Path(image_cache_dir)

    summary = {
        "articles_deleted": 0,
        "image_cache_files_deleted": 0,
        "fetch_log_deleted": 0,
        "bytes_freed": 0,
    }

    cache_result = cleanup_image_cache(
        cache_dir, ttl_days=ttl_days, max_mb=max_mb, now=now
    )
    summary["image_cache_files_deleted"] = cache_result["files_deleted"]
    summary["bytes_freed"] = cache_result["bytes_freed"]

    own_conn = False
    if conn is None:
        path = Path(db_path)
        if path.exists():
            conn = connect(path)
            own_conn = True
    if conn is None:
        return summary
    if isinstance(now, datetime):
        cleanup_now = now
    elif isinstance(now, (int, float)):
        cleanup_now = datetime.fromtimestamp(now, tz=timezone.utc)
    else:
        cleanup_now = None
    try:
        summary["articles_deleted"] = delete_old_articles(
            conn, retention_days, now=cleanup_now
        )
        summary["fetch_log_deleted"] = rotate_fetch_log(conn, max_log)
    finally:
        if own_conn:
            conn.close()
    return summary


def get_articles(
    conn: sqlite3.Connection, limit: int = 100
) -> list[dict[str, object]]:
    rows = conn.execute(
        """
        SELECT
            a.id,
            a.guid,
            a.url,
            a.title,
            a.summary,
            a.published_at,
            a.fetched_at,
            a.image_urls_json,
            a.comments_count,
            a.reactions_json,
            a.is_read,
            a.read_at,
            a.duplicate_of_id,
            s.name AS source_name,
            s.site_url AS source_site_url,
            orig_src.name AS duplicate_of_source_name
        FROM articles AS a
        JOIN sources AS s ON s.id = a.source_id
        LEFT JOIN articles AS orig ON orig.id = a.duplicate_of_id
        LEFT JOIN sources AS orig_src ON orig_src.id = orig.source_id
        ORDER BY a.published_at DESC, a.id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def search_articles(
    conn: sqlite3.Connection,
    *,
    query: str = "",
    unread: bool = False,
    source_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, object]]:
    """Статьи с комбинируемыми фильтрами поиска/прочтения/источника."""
    base_select = """
        SELECT
            a.id,
            a.guid,
            a.url,
            a.title,
            a.summary,
            a.published_at,
            a.fetched_at,
            a.content_text,
            a.content_html,
            a.image_urls_json,
            a.comments_count,
            a.reactions_json,
            a.is_read,
            a.read_at,
            a.duplicate_of_id,
            s.name AS source_name,
            s.site_url AS source_site_url,
            orig_src.name AS duplicate_of_source_name
        FROM articles AS a
        JOIN sources AS s ON s.id = a.source_id
        LEFT JOIN articles AS orig ON orig.id = a.duplicate_of_id
        LEFT JOIN sources AS orig_src ON orig_src.id = orig.source_id
    """
    joins: list[str] = []
    where: list[str] = []
    params: list[object] = []
    raw_query = str(query or "").strip()
    if raw_query:
        if _fts_enabled(conn):
            match = build_fts_query(raw_query)
            if not match:
                return []
            joins.append(
                "JOIN articles_fts ON articles_fts.rowid = a.id"
            )
            where.append("articles_fts MATCH ?")
            params.append(match)
        else:
            where.append(
                "("
                "COALESCE(a.title, '') LIKE ? ESCAPE '\\' OR "
                "COALESCE(a.summary, '') LIKE ? ESCAPE '\\' OR "
                "COALESCE(a.content_text, '') LIKE ? ESCAPE '\\'"
                ")"
            )
            escaped = (
                raw_query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            params.extend([pattern, pattern, pattern])
    if unread:
        where.append("a.is_read = 0")
    if source_id is not None:
        where.append("a.source_id = ?")
        params.append(int(source_id))
    sql = base_select + " " + " ".join(joins)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY a.published_at DESC, a.id DESC LIMIT ? OFFSET ?"
    params.extend([int(limit), int(offset)])
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def get_article(conn: sqlite3.Connection, article_id: int) -> dict[str, object] | None:
    row = conn.execute(
        """
        SELECT
            a.id,
            a.source_id,
            a.guid,
            a.url,
            a.title,
            a.summary,
            a.published_at,
            a.fetched_at,
            a.metadata_updated_at,
            a.content_text,
            a.content_html,
            a.image_urls_json,
            a.comments_count,
            a.reactions_json,
            a.comments_json,
            a.article_fetched_at,
            a.article_error,
            a.comments_fetched_at,
            a.is_read,
            a.read_at,
            a.duplicate_of_id,
            s.name AS source_name,
            s.site_url AS source_site_url,
            orig_src.name AS duplicate_of_source_name
        FROM articles AS a
        JOIN sources AS s ON s.id = a.source_id
        LEFT JOIN articles AS orig ON orig.id = a.duplicate_of_id
        LEFT JOIN sources AS orig_src ON orig_src.id = orig.source_id
        WHERE a.id = ?
        """,
        (article_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def update_article_full(
    conn: sqlite3.Connection,
    article_id: int,
    *,
    content_text: str,
    image_urls_json: str,
    comments_count: int | None,
    reactions_json: str,
    article_fetched_at: str,
    content_html: str = "",
) -> None:
    """Сохраняет полный текст статьи, картинки и метаданные после парсинга."""
    with conn:
        conn.execute(
            """
            UPDATE articles
            SET content_text = ?,
                content_html = ?,
                image_urls_json = ?,
                comments_count = COALESCE(?, comments_count),
                reactions_json = ?,
                article_fetched_at = ?,
                article_error = NULL
            WHERE id = ?
            """,
            (
                content_text,
                content_html,
                image_urls_json,
                comments_count,
                reactions_json,
                article_fetched_at,
                article_id,
            ),
        )
        _reindex_article(conn, article_id)


def set_article_error(
    conn: sqlite3.Connection, article_id: int, error: str | None
) -> None:
    """Кэширует причину недоступности полного текста (например, HTTP 403)."""
    with conn:
        conn.execute(
            "UPDATE articles SET article_error = ? WHERE id = ?",
            (error, article_id),
        )


def mark_article_read(
    conn: sqlite3.Connection, article_id: int, read_at: str
) -> bool:
    """Отмечает статью прочитанной; уже прочитанную и read_at не меняет."""
    with conn:
        cursor = conn.execute(
            """
            UPDATE articles
            SET is_read = 1, read_at = ?
            WHERE id = ? AND is_read = 0
            """,
            (read_at, article_id),
        )
    return cursor.rowcount > 0


def mark_all_articles_read(conn: sqlite3.Connection, read_at: str) -> int:
    """Отмечает все непрочитанные статьи прочитанными, возвращает количество."""
    with conn:
        cursor = conn.execute(
            """
            UPDATE articles
            SET is_read = 1, read_at = ?
            WHERE is_read = 0
            """,
            (read_at,),
        )
    return int(cursor.rowcount)


def save_article_comments(
    conn: sqlite3.Connection,
    article_id: int,
    *,
    comments_json: str,
    comments_fetched_at: str,
    comments_count: int | None = None,
) -> None:
    """Кэширует комментарии статьи; comments_fetched_at отмечает факт загрузки."""
    with conn:
        conn.execute(
            """
            UPDATE articles
            SET comments_json = ?,
                comments_fetched_at = ?,
                comments_count = COALESCE(?, comments_count)
            WHERE id = ?
            """,
            (comments_json, comments_fetched_at, comments_count, article_id),
        )
        _reindex_article(conn, article_id)
