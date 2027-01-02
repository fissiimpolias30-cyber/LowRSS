"""Настройки агрегатора и список стартовых RSS-источников."""

from pathlib import Path

APP_VERSION = "0.9.0"

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB = BASE_DIR / "news.db"

# URL проверены 2026-12-27: отвечают HTTP 200 и отдают корректный RSS/Atom.
# OpenNET.ru сам ссылается на opennews_all_utf.rss как на общую ленту новостей.
SOURCES = [
    {
        "name": "OpenNET.ru",
        "rss_url": "https://www.opennet.ru/opennews/opennews_all_utf.rss",
        "site_url": "https://www.opennet.ru/",
    },
    {
        "name": "Kod.ru",
        "rss_url": "https://kod.ru/rss/",
        "site_url": "https://kod.ru/",
    },
    {
        "name": "Overclockers.ru",
        "rss_url": "https://overclockers.ru/rss/news.rss",
        "site_url": "https://overclockers.ru/",
    },
    {
        "name": "Shazoo.ru",
        "rss_url": "https://shazoo.ru/feed/rss",
        "site_url": "https://shazoo.ru/",
    },
    {
        "name": "Igromania.ru",
        "rss_url": "https://www.igromania.ru/rss/news.xml",
        "site_url": "https://www.igromania.ru/",
    },
]

USER_AGENT = (
    "NewsAggregator/1.0 (Debian 12; Python 3; "
    "+https://example.invalid/news-aggregator)"
)
HTTP_TIMEOUT = 20.0
ITEMS_PER_FEED = 10
MIN_DOMAIN_INTERVAL = 1.0

# Политика обновления сохранённых статей: через сколько дней article_fetched_at
# считается устаревшим (на странице статьи показывается пометка).
ARTICLE_REFRESH_TTL_DAYS = 7
# Сетевые ретраи для RSS и статей: повторные попытки после первой и пауза между ними.
FETCH_MAX_RETRIES = 2
FETCH_RETRY_DELAY = 3.0

# Retention статей и очистка кэша/журнала (0 — выключено).
# Статьи старше N дней удаляются по published_at (если пусто — по fetched_at).
ARTICLE_RETENTION_DAYS = 0
# Файлы кэша картинок старше N дней по mtime удаляются.
IMAGE_CACHE_TTL_DAYS = 0
# Максимальный размер кэша картинок в МБ; лишние файлы удаляются с конца по mtime.
IMAGE_CACHE_MAX_MB = 0
# Сколько последних записей fetch_log оставлять (0 — без ротации).
FETCH_LOG_MAX_ENTRIES = 1000

# Кэш robots.txt в SQLite: 48 часов по умолчанию.
ROBOTS_CACHE_TTL = 48 * 60 * 60
# Две повторные попытки после первой (всего до 3 запросов) с паузой 4 секунды.
ROBOTS_FETCH_RETRIES = 2
ROBOTS_RETRY_DELAY = 4.0
ROBOTS_MAX_BYTES = 512 * 1024

# Локальный веб-интерфейс.
WEB_HOST = "127.0.0.1"
# 8765, чтобы не конфликтовать с llama.cpp (8080) и другими локальными сервисами.
WEB_PORT = 8765
WEB_FEED_LIMIT = 100
WEB_FETCH_TIMEOUT = 300.0
# Интерфейс для счётчика сети в /api/netstat: "auto" — все, кроме lo.
NET_IFACE = "auto"

# Изображения статей: ленивая загрузка по клику и локальный дисковый кэш.
# Шаблон с {url}; по умолчанию выключен — картинки качаются напрямую с сайта.
IMAGE_PROXY_URL = ""
IMAGE_CACHE_DIR = "image_cache"
IMAGE_TIMEOUT = 20

# Резервные копии БД (VACUUM INTO) и ротация старых файлов.
BACKUP_DIR = "backups"
BACKUP_KEEP_COUNT = 5

# Дедупликация похожих новостей по заголовку и анонсу.
DEDUP_WINDOW_HOURS = 48
DEDUP_SIMILARITY_THRESHOLD = 0.75
DEDUP_ENABLED = "1"
