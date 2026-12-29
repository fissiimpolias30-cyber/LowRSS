# Changelog

Все заметные изменения LowRSS фиксируются в этом файле.

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/),
версии следуют [Semantic Versioning](https://semver.org/lang/ru/).

## [Unreleased]

## [0.9.0] - 2026-12-29

### Added
- Страница `/stats` и `GET /api/stats`: сводка по статьям, источникам,
  непрочитанным, размеру БД и кэша изображений, версии и последним записям
  `fetch_log` (до 10).
- SVG-фавикон `static/favicon.svg` (`GET /static/favicon.svg`,
  `GET /favicon.ico` → `204`).
- Управление размером шрифта (`A−`/`A+`, `lowrss-font-size` в `localStorage`,
  диапазон 14–20 px, CSS-переменная `--base-font-size`).
- Настройки поведения на `/settings` (`GET`/`PATCH /api/settings`):
  автообновление ленты (`auto_refresh_sec`), показ времени чтения
  (`show_reading_time`) и пауза вежливости между источниками
  (`polite_pause_sec`).
- Время чтения и размер текста в карточках ленты (`reading_time_min`,
  `text_length` в `/api/articles`).
- Клавиатурные сокращения в ленте и статье (`j`/`k`, `o`/`Enter`, `r`, `c`,
  `?`, `Esc`) с модальной подсказкой.
- Страница `/help` со списком сокращений и основных разделов.
- PWA без внешних зависимостей: `GET /manifest.webmanifest`
  (`name`/`short_name` LowRSS, `start_url: "/"`, `display: "standalone"`,
  иконка `static/favicon.svg`), `<link rel="manifest">` и
  `<meta name="theme-color">` на всех страницах, минимальный `static/sw.js`
  (кэш оболочки и статики, `/api/*` и `/article/*` — network-first без
  агрессивного кэширования) и регистрация service worker только в защищённом
  контексте (localhost/127.0.0.1 или HTTPS).
- Экспорт статьи в файл и буфер обмена: `download=1` у
  `/api/article/<id>/export` отдаёт `Content-Disposition: attachment;
  filename="article-<id>.md|json"`; на `/article/<id>` добавлены кнопки
  «Скачать Markdown», «Скачать JSON» и «Копировать Markdown» (Clipboard API
  с фолбэком `textarea` + `execCommand('copy')` и сообщением «Скопировано»).
- Cache-busting статики: ссылки на `style.css`, `app.js` и `favicon.svg`
  содержат `?v=<APP_VERSION>`.

### Changed
- `APP_VERSION = "0.9.0"`; README, AGENTS и тесты обновлены.

## [0.8.0] - 2026-12-29

### Added
- Управление источниками на `/settings`: добавление источника, изменение
  `fetch_limit` 0..50, удаление с подтверждением (`confirm=1`), импорт и экспорт
  списка в OPML/JSON (включая multipart-загрузку файла), бейдж «отключён» для
  `fetch_limit=0`, отчёты об импорте и конфликтах дублей.
- API источников: `POST /api/sources`, `DELETE /api/sources/<id>?confirm=1`,
  `GET /api/sources/export?format=opml|json`, `POST /api/sources/import`;
  удаление источника каскадно чистит его статьи, FTS-индекс и `robots_cache`.
- Адаптеры комментариев Overclockers.ru (статическая страница `/comments/read`) и
  Shazoo.ru (JSON `/api/threads/<id>`), поле `comments_count` в статьях этих
  источников; в `web.py` поддержан необязательный `comments_url(html, url)`.
- Кэширование недоступности полного текста (`articles.article_error`): для
  Igromania.ru (HTTP 403), 429 и запрета `robots.txt` показывается анонс из RSS
  и ссылка «Открыть оригинал ↗»; повторное открытие не делает сетевых запросов.

### Changed
- Igromania.ru работает в режиме RSS-only: RSS сохраняется, полный текст при
  блокировке не запрашивается и ограничение фиксируется в БД.
- Ручное обновление статьи (`POST /api/article/<id>/refresh`) делает одну попытку
  без ретраев.
- Проверена реальная разметка комментариев OpenNET.ru: пагинации (`?page=N`,
  отдельной кнопки «Загрузить ещё комментарии») нет — все комментарии приходят в
  HTML страницы статьи; загрузка оставлена одним запросом без дублей.
- `APP_VERSION = "0.8.0"`; README, AGENTS и тесты обновлены (добавлены проверки
  источников, комментариев Overclockers/Shazoo, блокировок Igromania, версии
  0.8.0).

## [0.7.0] - 2026-12-29

### Added
- Таблица `settings` (`key TEXT PRIMARY KEY, value TEXT NOT NULL`), хелперы
  `db.get_setting` / `db.set_setting` и флаг `fts_enabled` (по умолчанию `1`).
- Полнотекстовый поиск SQLite FTS5: виртуальная таблица `articles_fts` по
  `title`, `summary`, `content_text`, `comments_text`; индексация при вставке,
  обновлении метаданных/текста/комментариев и backfill при `init_db()`.
- Фильтры ленты `GET /api/articles?q=...&unread=1&source=<id>&limit=...&offset=...`:
  комбинируются, `q` идёт через `articles_fts MATCH` с экранированием токенов и
  ограничением длины; при выключенном `fts_enabled` — LIKE-фолбэк.
- Поле поиска, чекбокс «Только непрочитанные» и селект источника в шапке `/`;
  фильтры сохраняются в URL-query и учитываются в серверном рендере и JS.
- MCP-сервер `mcp_server.py` (stdio, JSON-RPC 2.0: `initialize`, `tools/list`,
  `tools/call`): инструменты `list_articles`, `get_article`, `export_article`,
  `search_articles`, `refresh`; только локальная БД/локальный `fetch.py`.
- Скилл `.opencode/skills/fact-check/SKILL.md` — чек-лист проверки статьи через
  `export_article` и формат отчёта.

### Changed
- `APP_VERSION = "0.7.0"`; README, AGENTS, CI и команды проверки обновлены
  (добавлены тесты `test_mcp.py`).

## [0.6.0] - 2026-12-27

### Added
- Политика обновления статей: метаданные существующей статьи (`title`, `summary`,
  `published_at`, `image_urls_json`) обновляются из RSS при изменении, не затрагивая
  `content_html`, `comments_json`, `content_text` и `is_read`; поле
  `metadata_updated_at` и миграция для старых баз. В лог пишется
  `[RSS] ...: обновлено N записей`, в статистике появилось поле `updated`.
- Ретраи сетевых ошибок для RSS и статей: `FETCH_MAX_RETRIES = 2` (до 3 попыток),
  `FETCH_RETRY_DELAY = 3.0`; окончательная ошибка пишется в `fetch_log`
  (`stage='rss'` / `stage='article'`) с числом попыток.
- `ARTICLE_REFRESH_TTL_DAYS = 7`: на `/article/<id>` показывается ненавязчивая пометка
  «Данные могут быть устаревшими — обновить», если `article_fetched_at` старше TTL;
  автоматическая фоновая загрузка не выполняется.
- Экспорт статьи для ИИ-агента: `GET /api/article/<id>/export?format=json|markdown`.
  JSON содержит метаданные, очищенный текст, абсолютные `image_urls`, реакции и
  загруженные комментарии; Markdown конвертирует `content_html` (заголовки, списки,
  таблицы, `<pre>`, цитаты, ссылки), добавляет абсолютные ссылки на изображения и
  блок комментариев. `Content-Type: text/markdown; charset=utf-8`.
- Маленькие ссылки «Экспорт (JSON / Markdown)» рядом с «Оригинал ↗» в ленте и на
  странице статьи (в серверном HTML и в `static/app.js`).

### Changed
- `APP_VERSION = "0.6.0"`; README и `AGENTS.md` актуализированы.
- `insert_article` заполняет `metadata_updated_at` временем первичной загрузки.
- Серверный лог и статус последнего запуска учитывают число обновлённых записей.

## [0.5.1] - 2026-12-27

### Added
- GitHub Actions CI (`.github/workflows/tests.yml`): тесты на Python 3.11 и `node --check static/app.js` для push/pull_request в `main`.
- Кнопка «Обновить статью» на `/article/<id>` и `POST /api/article/<id>/refresh`:
  принудительная перезагрузка HTML с обновлением текста, картинок, комментариев и реакций;
  при ошибке `502` и запись в `fetch_log` (`stage='article'`).
- Кнопка «Обновить комментарии» и `POST /api/article/<id>/comments?force=1`
  для перезагрузки кэша комментариев.
- Якорь `#comments` и плавный скролл к блоку комментариев.
- Восстановление позиции прокрутки ленты через `sessionStorage` при возврате из статьи.
- `[NEW]` у непрочитанных статей в выводе `list.py`.
- `Cache-Control: public, max-age=3600` для `/static/*` и `/api/image/<id>/<index>`.

### Changed
- `APP_VERSION = "0.5.1"`; README и `AGENTS.md` актуализированы.
- Миграция `fetch_log` разрешает `stage='article'`.

### Fixed
- JSON-ответы единообразно отдаются с `Content-Type: application/json; charset=utf-8`.

## [0.5.0] - 2026-12-27

### Added
- Ленивая загрузка изображений статьи по клику: `GET /api/image/<article_id>/<index>`,
  дисковый кэш `image_cache/` (sha256 URL + расширение по content-type/URL), плейсхолдеры
  стали кнопками с состояниями «Загрузка…», готовым `<img>` и сообщением об ошибке.
- Опциональный image-proxy: `IMAGE_PROXY_URL` (шаблон с `{url}`), `IMAGE_CACHE_DIR`,
  `IMAGE_TIMEOUT` в `config.py`; при сбое прокси — одна попытка напрямую.
- Ошибки загрузки изображений возвращают `502`/`400`/`404` с JSON и пишутся в `fetch_log`
  со `stage = 'image'`; миграция `fetch_log` для существующих баз.
- `GET /favicon.ico` отвечает `204`, убирая 404 из лога.
- `APP_VERSION = "0.5.0"`.

### Changed
- Статья не скачивает картинки при открытии — только по явному клику пользователя.
- `README.md` и `AGENTS.md` дополнены настройкой прокси, эндпоинтом и поведением кэша.

### Fixed
- Исправлены пути эндпоинтов в записи `0.3.0` (`/api/sources/<id>`, `/api/sources/<id>/limit`).
- Уточнена формулировка в `README.md` («на моей машине»).

## [0.4.1] - 2026-12-27

### Added
- `APP_VERSION = "0.4.1"` в `config.py`; `/health` и `/api/status` возвращают поле `version`.
- Подвал страниц `/`, `/settings`, `/article/<id>` выводит `LowRSS v0.4.1`.
- `CHANGELOG.md` с восстановленной историей `0.1.0`–`0.4.0`.
- Скилл `.opencode/skills/bump-version/SKILL.md` для аккуратного подъёма версий.

### Changed
- `README.md` актуализирован: стек, источники, запуск, эндпоинты, возможности, инструменты, тесты.
- `AGENTS.md` дополнен разделом «Версионирование и документация».
- `test_web.py` проверяет `version` в `/health` и `/api/status`, а также версию в подвале страниц.

## [0.4.0] - 2026-12-27

### Added
- Отметка статей прочитанными: поля `is_read`, `read_at`, бейджи «Новое» в ленте,
  кнопка «Отметить все прочитанными» и `POST /api/articles/read-all`.
- Безопасное форматирование HTML статьи (`content_html`): абзацы, списки, цитаты,
  таблицы, `code`/`pre`, санитизация опасных тегов и атрибутов (`adapters/dom.py`).
- Тесты адаптеров и веба для форматирования, read/unread и миграций БД.

### Changed
- Карточки ленты, страница статьи и `/api/articles` учитывают статус прочтения.
- CSS дополнен стилями для бейджей, таблиц, кода и цитат.

## [0.3.0] - 2026-12-27

### Added
- Источники Overclockers.ru, Shazoo.ru и Igromania.ru (всего 5 источников).
- Лимит записей на источник `fetch_limit` (0..50): хранение в БД, страница `/settings`,
  `PATCH /api/sources/<id>` и `POST /api/sources/<id>/limit`.
- Conditional GET для RSS: `If-None-Match` / `If-Modified-Since`, обработка `304 Not Modified`,
  сохранение `etag` и `last_modified`.
- TTY-aware логгер `ServerLogger`: обновляемая строка статуса сети и события с новой строки.
- Тёмная/светлая тема с сохранением выбора в `localStorage` (`lowrss-theme`).
- Валидатор адаптеров `tools/validate_adapter.py`, шаблон `adapters/_template.py`,
  скилл `.opencode/skills/add-rss-source/SKILL.md`, адаптеры Overclockers.ru и Shazoo.ru.

### Changed
- Веб-интерфейс и документация обновлены под новые источники, лимиты и темы.

## [0.2.0] - 2026-12-26

### Added
- Счётчик скорости сети: `NetStatMonitor`, `GET /api/netstat`, чтение `/proc/net/dev`,
  настройка `NET_IFACE` и средняя скорость запуска в итогах `fetch.py`.
- Адаптеры статей и комментариев OpenNET.ru, Kod.ru и generic (`adapters/`).
- Загрузка HTML статьи по требованию при открытии `/article/<id>` с кэшированием в БД,
  кэш комментариев `POST /api/article/<id>/comments`, реакции и комментарии OpenNET.
- Тесты адаптеров на HTML-фикстурах.

## [0.1.0] - 2026-12-25

### Added
- Первый MVP: загрузка RSS в SQLite, дедупликация по `guid` и URL, кэш `robots.txt`
  с TTL 48 часов, ретраи и fallback.
- Локальный веб-интерфейс `web.py` (`/`, `/api/articles`, `/api/refresh`, `/api/status`,
  `/api/log`) и терминальный просмотр `list.py`.
- Базовые тесты `test_fetch.py` и `test_web.py`.
