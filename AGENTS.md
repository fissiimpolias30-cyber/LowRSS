# LowRSS — Инструкции для ИИ-агента

## Окружение и стек
- Debian 12, Python 3.11+ (системный; `.venv` опционален).
- SQLite `news.db` в корне (исключена из git).
- Без новых зависимостей: stdlib + `requests`, `feedparser`. Веб — `http.server.ThreadingHTTPServer`.

## Карта файлов
- `config.py` — `APP_VERSION`, настройки, User-Agent, `ROBOTS_CACHE_TTL` (48ч), `ARTICLE_REFRESH_TTL_DAYS=7`, `ARTICLE_RETENTION_DAYS=0`, `IMAGE_CACHE_TTL_DAYS=0`, `IMAGE_CACHE_MAX_MB=0`, `FETCH_LOG_MAX_ENTRIES=1000`, `FETCH_MAX_RETRIES=2`, `FETCH_RETRY_DELAY=3.0`, `NET_IFACE="auto"`, порт `8765`, `IMAGE_PROXY_URL=""`, `IMAGE_CACHE_DIR="image_cache"`, `IMAGE_TIMEOUT=20`.
- `db.py` — таблицы `sources` (вкл. `fetch_limit` 0..50, `etag`, `last_modified`; CRUD, каскадное удаление статей/FTS/`robots_cache`), `articles` (вкл. `metadata_updated_at`, `article_fetched_at`, `article_error`, `comments_json`, `content_html`, `is_read`), `robots_cache`, `fetch_log` (stage `robots`/`rss`/`image`/`article`), `settings` (`key`/`value`, флаг `fts_enabled`=1, `get_setting`/`set_setting`); FTS5 `articles_fts` (`title`, `summary`, `content_text`, `comments_text`) с обновлением при вставке/метаданных/тексте/комментариях и backfill в `init_db`; экранирование FTS-запроса, миграции; очистка `delete_old_articles` (по `published_at`, иначе `fetched_at`), `rotate_fetch_log`, `cleanup_image_cache` и `run_cleanup`.
- `fetch.py` — RSS с conditional GET (`If-None-Match`/`If-Modified-Since`, обработка 304), обновление RSS-метаданных существующих статей (`title`/`summary`/`published_at`/`image_urls_json`) без сброса `content_html`/`comments_json`/`is_read`, ретраи сетевых ошибок RSS (`request_with_retries`, лог `[RSS] ...: обновлено N записей`), `fetch_limit=0` пропускает источник, статистика (`new`/`updated`/`skipped`), `--json`; в конце `main` автоочистка `db.run_cleanup` по настройкам БД.
- `adapters/` — `opennet.py` (статьи + комментарии одним HTML, пагинации нет), `kodru.py`, `overclockers.py` (статья + `comments_url` на `/comments/read`), `shazoo.py` (статья + `comments_url` на `/api/threads/<id>`), `generic.py`, `dom.py`, `_template.py`.
- `web.py` — `/` (форма фильтров в шапке: `q`, `unread=1`, `source`, состояние в URL-query), `/health`, `/settings` (управление источниками: добавление, лимит, удаление с `confirm=1`, импорт/экспорт OPML/JSON, бейдж «отключён»; настройки поведения `GET`/`PATCH /api/settings`), `/stats` + `/api/stats` (статьи, источники, непрочитанные, размер БД/кэша, версия, последние `fetch_log`), `/help` (сокращения и страницы), `/article/<id>` (якорь `#comments`, кнопки обновления статьи/комментариев, пометка устаревания по `ARTICLE_REFRESH_TTL_DAYS`, ссылки «Экспорт (JSON / Markdown)», кнопки «Скачать Markdown/JSON» (`download=1`) и «Копировать Markdown», кэш недоступности `article_error` с RSS-анонсом для 403/429/`robots.txt`), `/favicon.ico` (204), `/manifest.webmanifest` и `/static/manifest.webmanifest` (PWA), `/api/*` (articles с `?q=&unread=1&source=&limit=&offset=`, refresh, status, log, netstat, sources GET/POST/PATCH/DELETE, `/api/sources/export?format=opml|json`, `/api/sources/import`, comments + `?force=1`, article/<id>/refresh, article/<id>/export?format=json|markdown + `download=1` с `Content-Disposition: attachment; filename="article-<id>.md|json"`, image/<id>/<index>, `POST /api/maintenance/cleanup` со сводкой и логом `[CLEANUP]`); `ArticleService` ретраит сетевые ошибки статей (`FETCH_MAX_RETRIES`/`FETCH_RETRY_DELAY`), ручной refresh — одна попытка, ошибки пишет в `fetch_log` (`stage='article'`); `ImageService` кэширует картинки в `image_cache/` (sha256 URL + расширение), опционально через `IMAGE_PROXY_URL`, ошибки пишет в `fetch_log` (`stage='image'`); экспорт Markdown использует `adapters/dom.py` (`html_to_markdown`); `/health`, `/api/status` и `/api/stats` отдают `version`; подвал страниц показывает `LowRSS vX.Y.Z`; `/static/*` и `/api/image/*` отдают `Cache-Control: public, max-age=3600`; ссылки на `style.css`, `app.js`, `favicon.svg` в шаблонах содержат `?v={APP_VERSION}`.
- `static/style.css`, `static/app.js`, `static/favicon.svg`, `static/manifest.webmanifest`, `static/sw.js` — локальный UI: тёмная/светлая тема, размер шрифта, счётчик сети, форма фильтров (URL-query и запросы `/api/articles` с фильтрами), управление источниками и поведением на `/settings`, ленивая загрузка картинок по клику (плейсхолдер-кнопка → «Загрузка…» → `<img>`), плавный скролл к комментариям, восстановление scrollY ленты через `sessionStorage`, клавиатурные сокращения (`j`/`k`, `o`/`Enter`, `r`, `c`, `?`, `Esc`), копирование Markdown в буфер (Clipboard API + фолбэк), PWA (манифест, meta theme-color, регистрация SW только для localhost/127.0.0.1 или HTTPS; SW кэширует оболочку/статику, `/api/*` и `/article/*` — network-first).
- `mcp_server.py` — MCP-сервер stdio (JSON-RPC 2.0: initialize, ping, tools/list, tools/call): `list_articles`, `get_article`, `export_article`, `search_articles`, `refresh`; читает локальную БД и запускает `fetch.py`, без своего HTTP-сервера и сети наружу.
- `list.py` — терминальный список статей, непрочитанные помечаются `[NEW]`.
- `.github/workflows/tests.yml` — CI: unittest и `node --check static/app.js` (Python 3.11).
- `tools/validate_adapter.py` — валидатор адаптеров (CLI, PASS=0/WARN=1/FAIL=2).
- `tests/fixtures/` — HTML/JSON-фикстуры; `test_fetch.py`, `test_web.py` (страницы, API источников, комментарии, блокировки, PWA/манифест/SW, экспорт `download=1`, cache-busting, JS-хуки, версия), `test_adapters.py` (OpenNET/Kod.ru/Overclockers/Shazoo), `test_validator.py`, `test_mcp.py`.
- `CHANGELOG.md` — история версий (Keep a Changelog); обновляется при каждом заметном коммите.
- `README.md` — обзор, запуск, эндпоинты, возможности, тесты.
- [.opencode/skills/add-rss-source/SKILL.md](.opencode/skills/add-rss-source/SKILL.md) — скилл добавления нового источника; запуск `python3 tools/validate_adapter.py --url <URL> --json`.
- [.opencode/skills/bump-version/SKILL.md](.opencode/skills/bump-version/SKILL.md) — скилл подъёма версии и записи в CHANGELOG.
- [.opencode/skills/fact-check/SKILL.md](.opencode/skills/fact-check/SKILL.md) — скилл fact-check статьи через `export_article` (заголовок, дата, canonical_url, цитаты, ссылки на изображения, отчёт).

## Версионирование и документация
- Правило SemVer:
  - **patch** (`0.x.y`) — багфиксы, документация, мелкие правки;
  - **minor** (`0.x.0`) — новая фича/источник/эндпоинт;
  - **major** (`1.0.0`) — ломающие изменения.
- При любом заметном изменении: поднять `APP_VERSION` в `config.py`, добавить запись в `CHANGELOG.md`;
  при изменении эндпоинтов/поведения — обновить `README.md` и карту файлов в этом файле.
- `/health` и `/api/status` отдают версию приложения (`version`).
- Не делать гигантских скачков версий без необходимости.
- Команда скилла: `.opencode/skills/bump-version/SKILL.md`.
- Теги: аннотированные `git tag -a vX.Y.Z -m "..."`.

## Лицензия
- Проект распространяется под MIT (файл `LICENSE`).
- Новые зависимости и копируемый код должны быть совместимы с MIT (`requests` — Apache-2.0, `feedparser` — BSD-2-Clause — совместимы).
- Не добавлять код/ассеты с несовместимыми или неизвестными лицензиями.

## Проверка
- `python3 -m unittest -v test_fetch test_web test_adapters test_validator test_mcp`
- `python3 tools/validate_adapter.py --url <URL статьи>` (или `--html-file <фикстура>`)
- `node --check static/app.js` (при правках JS)

## Git-правила
- Не делать `commit --amend` и `tag -f` для уже запушенных коммитов без явной просьбы.
- Если force-push всё же нужен — обновлять и ветку, и тег, затем проверять `git ls-remote`.

## Запреты и экономия
- Не перечитывай `README.md` целиком без необходимости.
- В тестах — только временные БД и моки/фикстуры, без реальной сети.
- Не обходи `robots.txt` и 403/Cloudflare; при блокировке фиксируй ограничение.
- Не качать картинки без явного запроса; никаких тяжёлых фреймворков/CDN.
- Отвечать кратко: суть, диффы, команды.
