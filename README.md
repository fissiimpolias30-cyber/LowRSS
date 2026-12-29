# LowRSS — мини-агрегатор RSS-новостей для Debian 12

## Обзор

LowRSS — локальный агрегатор RSS/Atom-новостей. `fetch.py` забирает последние
записи из лент источников (лимит `sources.fetch_limit`, по умолчанию 10, диапазон
0..50; 0 — источник не опрашивается) и складывает их в SQLite `news.db`. `web.py`
отдаёт локальный веб-интерфейс для чтения базы. При загрузке RSS скачиваются только
`robots.txt` и сами ленты; HTML статьи загружается по требованию при открытии
`/article/<id>` (с проверкой `robots.txt`) и кэшируется в БД; изображения скачиваются
только по клику на плейсхолдер и кэшируются на диске в `image_cache/`.

Текущая версия — **LowRSS v0.9.0** (`APP_VERSION` в `config.py`); она отображается в
подвале страниц `/`, `/settings`, `/stats`, `/help`, `/article/<id>` и возвращается в
`/health`, `/api/status` и `/api/stats`. CI (`.github/workflows/tests.yml`) гоняет
тесты и проверку JS на push и pull request в `main` (Python 3.11).

## Стек

- Debian 12, Python 3.11+ (системный или `.venv`).
- Только stdlib + `requests` и `feedparser` (см. `requirements.txt`): SQLite (`sqlite3`),
  `http.server.ThreadingHTTPServer`, `urllib.robotparser`, `html.parser`.
- Без Flask/FastAPI, тяжёлых фреймворков, CDN и внешних шрифтов.
- HTML-фикстуры и тесты на `unittest`.

## Файлы

```text
config.py             APP_VERSION, настройки, User-Agent, источники, TTL кэша robots.txt,
                      ARTICLE_REFRESH_TTL_DAYS, FETCH_MAX_RETRIES / FETCH_RETRY_DELAY,
                      параметры web, IMAGE_PROXY_URL / IMAGE_CACHE_DIR / IMAGE_TIMEOUT
db.py                 схема SQLite, статьи, settings, FTS5-поиск, кэш robots.txt, журнал, миграции
fetch.py              загрузка RSS, conditional GET, обновление метаданных, ретраи,
                      кэш/ретраи robots.txt, статистика, --json
list.py               вывод последних сохранённых статей в терминал
web.py                локальный HTTP-сервер, страницы и API (только стандартная библиотека),
                      управление источниками, фильтры ленты и экспорт статей
mcp_server.py         MCP-сервер stdio (JSON-RPC 2.0): list/get/export/search/refresh
adapters/             адаптеры статей и комментариев: opennet.py, kodru.py, overclockers.py,
                      shazoo.py, generic.py, dom.py, _template.py
static/style.css      локальные стили, светлая/тёмная тема, без CDN и внешних шрифтов
static/app.js         локальный JS: обновление, статус, сеть, лента, картинки по клику,
                      комментарии, тема, шрифт, шорткаты, буфер обмена, service worker
static/favicon.svg    SVG-фавикон
static/manifest.webmanifest  PWA-манифест (LowRSS, standalone, иконка)
static/sw.js          service worker: кэш оболочки/статики, сеть для /api и /article
image_cache/          дисковый кэш скачанных изображений (создаётся по клику, исключена из git)
tools/validate_adapter.py  валидатор адаптеров (PASS=0 / WARN=1 / FAIL=2)
tests/fixtures/       сохранённые HTML-страницы источников для тестов парсеров
test_fetch.py         тесты загрузки, дедупликации, conditional GET, кэша robots.txt, fallback
test_web.py           тесты страниц, /health, /api/*, логгера, темы, read/unread, форматирования
test_adapters.py      тесты парсеров OpenNET.ru, Kod.ru, Overclockers.ru, Shazoo.ru
test_validator.py     тесты tools/validate_adapter.py
test_mcp.py           тесты MCP-сервера (stdio/JSON-RPC, tools/call) без сети
CHANGELOG.md          история версий (Keep a Changelog)
README.md             этот файл
AGENTS.md             инструкции для ИИ-агента (стек, карта файлов, версионирование)
.opencode/skills/     скиллы add-rss-source, bump-version и fact-check
requirements.txt      зафиксированные версии requests и feedparser
news.db               создаётся/обновляется запуском fetch.py или web.py (исключена из git)
```

## Установка и запуск

На Debian 12 системный Python защищён PEP 668, поэтому зависимости рекомендуется
ставить в виртуальное окружение `.venv`:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip sqlite3
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Если `requests` и `feedparser` уже установлены в системе, `.venv` можно не создавать
и запускать скрипты напрямую системным `python3`.

```bash
# Загрузка новостей из RSS в news.db
python3 fetch.py

# Терминальный список статей
python3 list.py --limit 20

# Веб-интерфейс: http://127.0.0.1:8765/
python3 web.py

# Доступ с других машин (без аутентификации!)
python3 web.py --host 0.0.0.0 --port 8765
```

`fetch.py`, `list.py` и `web.py` принимают `--db /путь/к/файлу.db`; по умолчанию это
`news.db` рядом со скриптами. `web.py` также принимает `--host` и `--port` (по умолчанию
`127.0.0.1:8765`, чтобы не конфликтовать с llama.cpp на `8080` и другими сервисами).

## Источники

Стартовые источники лежат в `config.py` (`SOURCES`). При запуске `fetch.py` вызывает
`db.seed_sources()`: отсутствующие источники добавляются в `sources`, затем скрипт
читает источники из БД. Изменение `rss_url` существующего источника в `config.py`
не перезаписывает строку в БД.

Проверенные URL (2026-12-27, HTTP 200, RSS 2.0 / Atom 1.0):

| Источник | RSS URL | Статус и примечание |
|---|---|---|
| OpenNET.ru | `https://www.opennet.ru/opennews/opennews_all_utf.rss` | Работает. Общая лента новостей в UTF-8, 40 записей. Свой адаптер статей и комментариев; комментарии приходят одним HTML без пагинации. |
| Kod.ru | `https://kod.ru/rss/` | Работает. 15 записей. Свой адаптер статьи; комментариев на сайте нет (Telegram). |
| Overclockers.ru | `https://overclockers.ru/rss/news.rss` | Работает. 20 записей; отдаёт `ETag`/`Last-Modified`, поддерживает 304. Свой адаптер статьи и комментариев (статическая `/comments/read`). |
| Shazoo.ru | `https://shazoo.ru/feed/rss` | Работает. Atom, 20+ записей; без `ETag`/`Last-Modified`. Свой адаптер статьи и комментариев (JSON `/api/threads/<id>`). |
| Igromania.ru | `https://www.igromania.ru/rss/news.xml` | RSS-only: RSS работает (30 записей), HTML статей отдаёт HTTP 403; показывается анонс из RSS, ограничение кэшируется в БД. |

Все пять источников разрешены для `User-Agent` агрегатора в `robots.txt`.

Лимит `sources.fetch_limit` (0..50) меняется на странице `/settings` или через API.
Для проверки одного URL ставьте `1`. Повторные запуски `fetch.py` отправляют сохранённые
`If-None-Match` / `If-Modified-Since`; ответ `304 Not Modified` не перепарсивается.
После `200` сохранённые `etag` и `last_modified` обновляются.

## Возможности

- Дедупликация статей по `(source_id, guid)` и fallback по `url` (уникальные индексы).
- Обновление RSS-метаданных существующей статьи (`title`, `summary`, `published_at`,
  `image_urls_json`) без сброса `content_html`, `comments_json` и `is_read`;
  `metadata_updated_at` фиксирует время последнего обновления.
- Ретраи сетевых ошибок RSS и статей: `FETCH_MAX_RETRIES = 2` (до 3 попыток) с паузой
  `FETCH_RETRY_DELAY = 3.0`, окончательная ошибка пишется в `fetch_log`.
- Лимит записей на запуск на источник: `fetch_limit` 0..50, 0 — пропуск источника.
- Conditional GET для RSS (ETag/Last-Modified/304).
- Кэш `robots.txt` в SQLite (TTL 48ч), до 3 попыток с паузой 4с, fallback на старый
  валидный кэш, журнал проблем в `fetch_log`.
- TTY-aware логгер `ServerLogger`: строка сети обновляется на месте в терминале,
  события печатаются с новой строки; в не-TTY сети не спамит.
- Счётчик скорости сети `/api/netstat` (чтение `/proc/net/dev`, интерфейс `auto`/`NET_IFACE`).
- Светлая/тёмная тема (`data-theme`, `lowrss-theme` в `localStorage`, `prefers-color-scheme`)
  и управление размером шрифта (`A−`/`A+`, 14–20 px, `lowrss-font-size` в `localStorage`).
- Настройки поведения на `/settings` (`GET`/`PATCH /api/settings`): автообновление
  ленты, показ времени чтения и размера текста в карточках, пауза вежливости между
  источниками, а также «Данные и очистка»: `article_retention_days` (0..3650),
  `image_cache_ttl_days` (0..3650), `image_cache_max_mb` (0..1000000),
  `fetch_log_max_entries` (0..1000000) и кнопка «Выполнить очистку сейчас».
- Клавиатурные сокращения (`j`/`k`, `o`/`Enter`, `r`, `c`, `?`, `Esc`) с модальной
  подсказкой и страница `/help`.
- Страница `/stats` и `GET /api/stats`: статьи, источники, непрочитанные, размер БД и
  кэша изображений, число записей `fetch_log`, версия и последние записи `fetch_log`.
- PWA: `GET /manifest.webmanifest`, `<link rel="manifest">` и `<meta name="theme-color">`,
  `static/sw.js` (кэширует оболочку и статику, `/api/*` и `/article/*` — network-first
  без агрессивного кэширования); регистрация SW только для localhost/127.0.0.1 или HTTPS.
- Cache-busting статики: `style.css`, `app.js` и `favicon.svg` подключаются с `?v=<APP_VERSION>`.
- Бейджи «Новое», статус прочтения (`is_read`, `read_at`), кнопка «Отметить все прочитанными».
- Безопасное форматирование HTML статьи `content_html` (абзацы, списки, цитаты, таблицы,
  `code`/`pre`) с санитизацией опасных тегов/атрибутов через `adapters/dom.py`.
- Комментарии и реакции: загрузка по кнопке и кэширование (`comments_json`,
  `comments_fetched_at`), оценки OpenNET (`plus`/`minus`/`score`). Поддержаны
  OpenNET (все комментарии в HTML статьи, без пагинации), Overclockers.ru
  (`comments_url` → статическая `/comments/read`) и Shazoo.ru (`comments_url` →
  JSON `/api/threads/<id>`).
- Управление источниками на `/settings`: добавление, изменение лимита `fetch_limit`,
  удаление с подтверждением (`confirm=1`), экспорт/импорт OPML и JSON, бейдж
  «отключён» при `fetch_limit=0`; удаление каскадно очищает статьи, FTS и `robots_cache`.
- Недоступность полного текста (HTTP 403/429, запрет `robots.txt`) кэшируется в
  `articles.article_error`: показывается анонс из RSS и ссылка на оригинал, повторное
  открытие не обращается к сайту (Igromania.ru работает в режиме RSS-only).
- Изображения статьи: ленивая загрузка по клику через `/api/image/<id>/<index>`,
  дисковый кэш `image_cache/` (sha256 URL + расширение), опциональный `IMAGE_PROXY_URL`,
  понятные ошибки `502`/`400`/`404` и запись в `fetch_log` (`stage='image'`).
- Локальная статика без CDN, внешних шрифтов и скриптов; `GET /favicon.ico` → `204`;
  `/static/*` и `/api/image/*` кэшируются с `Cache-Control: public, max-age=3600`.
- Восстановление прокрутки ленты (`sessionStorage`) при возврате из статьи; в `list.py`
  непрочитанные статьи помечаются `[NEW]`.
- Экспорт статьи для ИИ-агента: `GET /api/article/<id>/export?format=json|markdown`
  (метаданные, очищенный текст, абсолютные URL картинок, реакции, загруженные
  комментарии; Markdown-конвертация HTML); ссылки «Экспорт (JSON / Markdown)» в ленте
  и на странице статьи. На `/article/<id>` есть кнопки «Скачать Markdown», «Скачать JSON»
  (`download=1` → `Content-Disposition: attachment; filename="article-<id>.md|json"`) и
  «Копировать Markdown» (Clipboard API с фолбэком через `textarea` + `execCommand`).
- Пометка «Данные могут быть устаревшими — обновить» на `/article/<id>`, если
  `article_fetched_at` старше `ARTICLE_REFRESH_TTL_DAYS` (по умолчанию 7 дней);
  автообновления в фоне нет.
- Таблица `settings` с флагом `fts_enabled` (по умолчанию `1`) и хелперами
  `db.get_setting` / `db.set_setting` — задел под будущие опции.
- Полнотекстовый поиск FTS5 (`articles_fts` по `title`, `summary`, `content_text`,
  `comments_text`): индекс обновляется при вставке/метаданных/тексте/комментариях и
  досоздаётся при `init_db()` для существующих статей.
- Фильтры ленты в `/` и `GET /api/articles`: поиск `q`, `unread=1`, `source=<id>`,
  `limit`, `offset`; фильтры комбинируются и хранятся в URL-query.
- MCP-сервер `mcp_server.py` (stdio, JSON-RPC 2.0) для локальных ИИ-клиентов:
  `list_articles`, `get_article`, `export_article`, `search_articles`, `refresh`.

## Веб-интерфейс

`python3 web.py` слушает `127.0.0.1:8765`. Страница `/` формируется на сервере из
`news.db` (работает и без JavaScript):

- статьи сверху вниз по `published_at DESC`;
- дата/время в UTC, источник, заголовок ведёт на `/article/<id>`, ссылка «Оригинал ↗»
  (`target="_blank"`, `rel="noopener noreferrer"`), ссылка «Экспорт (JSON / Markdown)»,
  краткий текст из `summary`;
- `Комментарии: N` или `N/A`, неактивная кнопка-заглушка «Комментарии» в ленте;
- бейдж «Новое» и метка непрочитанной карточки; кнопка «Отметить все прочитанными»;
- строка сети в шапке (`/api/netstat` опрос раз в 2 секунды, при ошибке `Сеть: N/A`);
- кнопка переключения темы, «Обновить», ссылка «Настройки источников» на `/settings`;
- форма фильтров в шапке: поле поиска, чекбокс «Только непрочитанные», селект
  источника; состояние сохраняется в URL-query (`?q=&unread=1&source=`);
- подвал с `LowRSS v0.9.0`; в шапке — управление шрифтом, тема, ссылки на `/stats` и `/help`.

Страница `/settings` показывает блок «Настройки источников»: для каждого источника поле
лимита `0..50`, кнопку «Сохранить», бейдж «отключён» при `fetch_limit=0` и кнопку
удаления с подтверждением, а также формы добавления источника и импорта OPML/JSON,
ссылки экспорта OPML/JSON и подсказку ставить `1` для проверки одного URL.
Сохранение идёт через `PATCH /api/sources/<id>`, добавление — `POST /api/sources`,
удаление — `DELETE /api/sources/<id>?confirm=1`, импорт — `POST /api/sources/import`.

Страница `/article/<id>` при первом открытии скачивает HTML статьи (1 запрос, таймаут,
User-Agent, проверка `robots.txt`), парсит адаптером по домену и сохраняет `content_text`,
`content_html`, `image_urls_json`, `comments_count`, `reactions_json`, `article_fetched_at`.
Повторное открытие берёт данные из БД без сетевого запроса. Если `article_fetched_at`
старше `ARTICLE_REFRESH_TTL_DAYS` (по умолчанию 7 дней), рядом показывается пометка
«Данные могут быть устаревшими — обновить»; фоновая загрузка не запускается.
При открытии статья отмечается
прочитанной (первый `read_at` сохраняется). Показываются заголовок, дата, текст,
placeholder-картинки, «Оригинал ↗», «Экспорт (JSON / Markdown)» и блок комментариев: `N/A` при `comments_count IS NULL`,
кнопка «Загрузить комментарии» или уже сохранённый список. `POST /api/article/<id>/comments`
скачивает HTML, вызывает `parse_comments()` и кэширует `comments_json` / `comments_fetched_at`;
если у адаптера есть `comments_url()`, отдельно скачивается страница/JSON комментариев
(Overclockers.ru, Shazoo.ru). У OpenNET.ru все комментарии приходят в HTML статьи —
пагинации нет, дополнительных запросов и объединения страниц не требуется.
`POST /api/article/<id>/comments?force=1` перекачивает комментарии мимо кэша (кнопка
«Обновить комментарии»). Кнопка «Обновить статью» вызывает `POST /api/article/<id>/refresh`,
принудительно перекачивает HTML (одна попытка, без ретраев) и обновляет
текст/картинки/комментарии/реакции, пишет `[ARTICLE] ...: обновлено`; при ошибке
возвращает `502` и пишет запись в `fetch_log` (`stage='article'`). Если сайт ответил
403/429 или запретил `robots.txt`, причина кэшируется в `article_error`, показывается
сохранённый анонс из RSS и ссылка «Открыть оригинал ↗». Ссылка «К комментариям» и
якорь `#comments` плавно прокручивают к блоку.
Картинки показываются как кликабельные кнопки-плейсхолдеры (`data-image-index`).
Клик запрашивает `GET /api/image/<id>/<index>`, показывает «Загрузка…», затем подменяет
плейсхолдер на `<img>`; при ошибке выводит сообщение, не ломая страницу.
Массовой предзагрузки нет.

Сервер берёт URL только из `image_urls_json` конкретной статьи по индексу (произвольные
URL и query `?url=` отклоняются, внутренние/loopback-адреса блокируются). Кэш —
`image_cache/<sha256(url)><ext>`: готовый файл отдаётся с диска без сети. При промахе —
один запрос с `IMAGE_TIMEOUT` и `USER_AGENT`; если задан `IMAGE_PROXY_URL` (например,
`https://wsrv.nl/?url={url}&w=800&output=webp&q=75`), URL подставляется через
`urlencode`/`quote`, а при ошибке прокси делается одна попытка напрямую. По умолчанию
`IMAGE_PROXY_URL = ""` (прокси выключен). Ошибки скачивания возвращают `502` JSON и
пишутся в `fetch_log` (`stage='image'`).

Кнопка «Обновить» отправляет `POST /api/refresh`: сервер запускает
`python3 fetch.py --db <db> --json` отдельным процессом в фоновом потоке и сразу отвечает
`202`. Интерфейс опрашивает `/api/status`, показывает «Статус: идёт загрузка…», затем
перезагружает `/api/articles`. Повторный `POST /api/refresh` во время загрузки — `409`.

### Эндпоинты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/` | HTML-лента из БД (до 100 последних статей) |
| GET | `/health` | Проверка доступности: `200`, `{"status": "ok", "version": "0.9.0"}` |
| GET | `/favicon.ico` | `204 No Content` (без 404 в логе) |
| GET | `/settings` | Страница «Настройки источников» и «Поведение» (лимиты `fetch_limit` 0..50) |
| GET | `/stats` | Страница статистики (БД, кэш картинок, последние записи `fetch_log`) |
| GET | `/api/stats` | JSON статистики с полем `version` |
| GET | `/help` | Справка: клавиатурные сокращения и основные страницы |
| GET | `/article/<id>` | Локальная страница статьи (при первом открытии скачивает HTML) |
| GET | `/api/articles?q=&unread=1&source=<id>&limit=N&offset=M` | JSON со статьями; фильтры комбинируются, `limit` 1..500 (по умолчанию 100), `offset` ≥ 0; при `q` — FTS5 `MATCH` с экранированием |
| POST | `/api/refresh` | Запуск `fetch.py` в фоне: `202` — запущен, `409` — уже идёт |
| GET | `/api/status` | `{running, started_at, last_result, version}` |
| GET | `/api/log?limit=N` | Последние записи `fetch_log` (по умолчанию 50) |
| GET | `/api/netstat` | Скорость сети: `rx_bps`, `tx_bps`, `rx_kib_s`, `tx_kib_s` |
| GET | `/api/sources` | Список источников с `fetch_limit`, `etag`, `last_modified` |
| POST | `/api/sources` | Добавить источник `{name, rss_url, site_url?, fetch_limit?}`; `201`, дубль `rss_url` — `409` |
| PATCH | `/api/sources/<id>` | Сохранить `{"fetch_limit": 0..50}`; `400` при ошибке, `404` для неизвестного id |
| POST | `/api/sources/<id>/limit` | То же, что `PATCH /api/sources/<id>` (алиас) |
| DELETE | `/api/sources/<id>?confirm=1` | Удалить источник с каскадной очисткой статей, FTS и `robots_cache`; без `confirm=1` — `400` |
| GET | `/api/sources/export?format=opml\|json` | Экспорт источников (по умолчанию JSON) с `Content-Disposition: attachment` |
| POST | `/api/sources/import?format=opml\|json` | Импорт OPML/JSON (raw или multipart-файл); отчёт `added`/`duplicates`/`skipped`/`errors` |
| POST | `/api/article/<id>/comments` | Загрузка/кэш комментариев; `?force=1` — перезагрузка; `200` JSON с `comments` |
| POST | `/api/article/<id>/refresh` | Принудительно перекачать HTML статьи; `200` JSON, при ошибке `502` + `fetch_log` |
| GET | `/api/article/<id>/export?format=json\|markdown[&download=1]` | Экспорт статьи для ИИ-агента; по умолчанию `markdown`, ошибка формата — `400`; `download=1` добавляет `Content-Disposition: attachment; filename="article-<id>.md\|json"` |
| GET | `/api/settings` | Настройки поведения: `auto_refresh_sec`, `show_reading_time`, `polite_pause_sec`, `fts_enabled`, `article_retention_days`, `image_cache_ttl_days`, `image_cache_max_mb`, `fetch_log_max_entries` |
| PATCH | `/api/settings` | Изменить настройки поведения и очистки (валидация значений, `400` при ошибке) |
| POST | `/api/maintenance/cleanup` | Запустить очистку статей/кэша картинок/`fetch_log`; `200` JSON-сводка `articles_deleted`, `image_cache_files_deleted`, `fetch_log_deleted`, `bytes_freed` |
| GET | `/api/image/<id>/<index>` | Изображение статьи из кэша или загрузка по клику; `404`/`400`/`502` JSON при ошибках |
| POST | `/api/articles/read-all` | Отметить все статьи прочитанными |
| GET | `/static/style.css`, `/static/app.js`, `/static/favicon.svg` | Локальная статика (в HTML подключается с `?v=<APP_VERSION>`) |
| GET | `/manifest.webmanifest` | PWA-манифест (`name`/`short_name` LowRSS, `standalone`, иконка SVG) |
| GET | `/static/sw.js` | Service worker для офлайн-оболочки и статики |

`last_result` хранится в памяти процесса `web.py` и сбрасывается при перезапуске;
история проблем остаётся в `fetch_log`.

Экспорт `GET /api/article/<id>/export?format=json` возвращает JSON с полями `id`,
`source`, `url`, `canonical_url`, `title`, `published_at`, `fetched_at`, `is_read`,
`content_text` (при отсутствии берётся plain text из `content_html`), `image_urls`
(абсолютные URL), `comments_count`, `reactions_json` (объект реакций) и `comments`
(загруженные комментарии; иначе `[]`). `format=markdown` отдаёт `text/markdown;
charset=utf-8`: заголовок, источник, дату, ссылку «Оригинал», текст из `content_html`
(код в ```, списки, таблицы, цитаты, ссылки), абсолютные ссылки на изображения и блок
комментариев. Экспорт не скачивает картинки и HTML статьи, не меняет `is_read`.
Пример:

```bash
curl -s "http://127.0.0.1:8765/api/article/1/export?format=json" | python3 -m json.tool
curl -s "http://127.0.0.1:8765/api/article/1/export?format=markdown"
```

## MCP-сервер

`mcp_server.py` — локальный MCP-сервер поверх stdio (JSON-RPC 2.0: `initialize`,
`ping`, `tools/list`, `tools/call`; уведомления без `id` не требуют ответа).
Он не поднимает второй HTTP-сервер и не делает сетевых запросов: читает ту же
SQLite `news.db` через `db.py`/`web.py`, а инструмент `refresh` запускает
`fetch.py` отдельным процессом и возвращает JSON-сводку.

```bash
python3 mcp_server.py                 # по умолчанию news.db рядом со скриптами
python3 mcp_server.py --db /путь/news.db
```

Пример конфига для MCP-клиента (stdio, JSON):

```json
{
  "mcpServers": {
    "lowrss": {
      "command": "python3",
      "args": ["/путь/к/LowRSS/mcp_server.py", "--db", "/путь/к/LowRSS/news.db"]
    }
  }
}
```

Инструменты:

| Инструмент | Аргументы | Назначение |
|---|---|---|
| `list_articles` | `unread?`, `source?`, `q?`, `limit?` | Статьи с фильтрами (JSON) |
| `get_article` | `id` | Полная запись статьи из БД (без сети) |
| `export_article` | `id`, `format? = markdown\|json` | Экспорт для чтения/fact-check |
| `search_articles` | `q`, `limit?` | FTS5-поиск по статьям и комментариям |
| `refresh` | — | Запуск `fetch.py` и сводка обновления |

Каждый `tools/call` возвращает MCP-результат `{"content": [{"type": "text",
"text": ...}], "isError": false}`; ошибки аргументов/отсутствующая статья — с
`isError: true`. Таймаут `refresh` — `WEB_FETCH_TIMEOUT` (300 с).

## Схема БД


```sql
CREATE TABLE sources (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    rss_url       TEXT NOT NULL,
    site_url      TEXT NOT NULL,
    fetch_limit   INTEGER NOT NULL DEFAULT 10
                  CHECK (fetch_limit BETWEEN 0 AND 50),
    etag          TEXT,
    last_modified TEXT
);
CREATE UNIQUE INDEX ux_sources_rss_url ON sources (rss_url);

CREATE TABLE articles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id           INTEGER NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
    guid                TEXT NOT NULL,
    url                 TEXT NOT NULL,
    title               TEXT NOT NULL,
    summary             TEXT,
    published_at        TEXT,
    fetched_at          TEXT NOT NULL,
    content_text        TEXT,
    content_html        TEXT,
    image_urls_json     TEXT NOT NULL DEFAULT '[]',
    comments_count      INTEGER,
    reactions_json      TEXT NOT NULL DEFAULT '{}',
    comments_json       TEXT,
    article_fetched_at  TEXT,
    article_error       TEXT,
    comments_fetched_at TEXT,
    metadata_updated_at TEXT,
    is_read             INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
    read_at             TEXT
);
CREATE UNIQUE INDEX ux_articles_source_guid ON articles (source_id, guid);
CREATE UNIQUE INDEX ux_articles_url ON articles (url);
CREATE INDEX ix_articles_published_at ON articles (published_at DESC);

CREATE TABLE robots_cache (
    robots_url TEXT PRIMARY KEY,
    content    TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE fetch_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at          TEXT NOT NULL,
    source              TEXT NOT NULL,
    stage               TEXT NOT NULL CHECK (stage IN ('robots', 'rss', 'image', 'article')),
    error               TEXT NOT NULL,
    used_fallback_cache INTEGER NOT NULL DEFAULT 0
                            CHECK (used_fallback_cache IN (0, 1))
);
CREATE INDEX ix_fetch_log_created_at ON fetch_log (created_at DESC);

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE VIRTUAL TABLE articles_fts USING fts5(
    title, summary, content_text, comments_text
);
```

## Адаптеры статей

Код в `adapters/` использует только стандартную библиотеку. Контракт адаптера:

```python
parse_article(html, url) -> {
    "content_text": str,
    "content_html": str,          # безопасный HTML для отображения
    "image_urls": list[str],      # абсолютные URL в порядке следования
    "comments_count": int | None,
    "reactions_json": str,        # JSON-строка, как в БД
}
parse_comments(html, url) -> list[dict] | None  # None — комментарии не поддерживаются
comments_url(html, url) -> str | None          # опционально: отдельная страница/JSON комментариев
```

Выбор адаптера — по домену URL (`adapters.get_adapter(url)`), для остальных источников
работает `generic.py`. Существующие адаптеры: `opennet.py`, `kodru.py`,
`overclockers.py`, `shazoo.py`; шаблон нового — `adapters/_template.py`.
`comments_url()` реализован у `overclockers.py` (статическая `/comments/read`) и
`shazoo.py` (JSON `/api/threads/<id>`); у `opennet.py` комментарии уже в HTML статьи.

## Счётчик скорости сети

`GET /api/netstat` читает `/proc/net/dev`, суммирует `rx_bytes`/`tx_bytes` по всем
интерфейсам кроме `lo` (или по `NET_IFACE` из `config.py`, по умолчанию `"auto"`),
хранит предыдущий замер в памяти и возвращает `rx_bps`, `tx_bps`, `rx_kib_s`, `tx_kib_s`
(первый замер после старта — нули). `fetch.py` также пишет среднюю скорость запуска
`avg_speed_bytes_s` / `avg_speed_kib_s`.

## Лог сервера

`web.py` пишет события через `ServerLogger` с общим `threading.Lock`:

- если `stdout` — терминал, `/api/netstat` обновляет одну строку статуса на месте;
  перед событием строка очищается, событие печатается с новой строки, затем строка
  статуса возвращается;
- если `stdout` не TTY, строка сети не выводится;
- отдельные `GET /api/netstat 200` в лог не попадают; обычные запросы пишутся компактно
  (`[WEB] GET / 200`);
- события имеют префиксы `[RSS]`, `[ARTICLE]`, `[COMMENTS]`, `[IMAGE]`, `[REFRESH]`, `[SERVER]`.

## Сетевые ограничения и robots.txt

- `User-Agent`: `NewsAggregator/1.0 (Debian 12; Python 3; +https://example.invalid/news-aggregator)`.
- Таймаут одного HTTP-запроса: 20 секунд; не более 1 запроса в секунду на хост.
- Ретраи RSS и статей: `FETCH_MAX_RETRIES = 2` (до 3 попыток) с паузой
  `FETCH_RETRY_DELAY = 3.0` при сетевых ошибках; окончательная ошибка пишется в
  `fetch_log` (`stage='rss'` или `stage='article'`) с числом попыток.
- Политика устаревания: `ARTICLE_REFRESH_TTL_DAYS = 7` для `article_fetched_at`.
- Редиректы обрабатываются вручную (до 5 переходов), каждый проходит лимит частоты.
- `RobotsPolicy`: кэш `robots.txt` в `robots_cache` (TTL 48ч, `ROBOTS_CACHE_TTL`),
  до 3 попыток с паузой 4с (`ROBOTS_FETCH_RETRIES`, `ROBOTS_RETRY_DELAY`), проверка
  размера (`ROBOTS_MAX_BYTES`), fallback на старый валидный кэш с записью в `fetch_log`
  (`used_fallback_cache = 1`). HTTP 404/410 и прочие 4xx (кроме 401/403/429) считаются
  отсутствием ограничений; 401/403/429, 5xx, таймауты и невалидный ответ — ретраи.
- При блокировке (403/Cloudflare) обход не выполняется, ограничение фиксируется в README
  и в отчётах.

Лог проблем также доступен в SQLite:

```bash
sqlite3 -header -column news.db \
  "SELECT created_at, source, stage, used_fallback_cache, error
   FROM fetch_log ORDER BY id DESC LIMIT 20;"
```

## Инструменты

- `python3 list.py --limit 20` — последние статьи в терминале (непрочитанные с `[NEW]`).
- `python3 tools/validate_adapter.py --url "<URL статьи>"` — проверка адаптера на живой
  странице; `--html-file tests/fixtures/<site>_article.html` — офлайн; коды выхода:
  0 = PASS, 1 = WARN, 2 = FAIL.
- Скилл `.opencode/skills/add-rss-source/SKILL.md` — чек-лист добавления нового источника
  (проверка RSS/robots, адаптер, фикстура, тест, документация).
- Скилл `.opencode/skills/bump-version/SKILL.md` — чек-лист подъёма версии
  (`APP_VERSION`, `CHANGELOG.md`, README/AGENTS, тесты, коммит и тег).
- Скилл `.opencode/skills/fact-check/SKILL.md` — чек-лист проверки статьи через
  `export_article` (заголовок, дата, canonical_url, цитаты, изображения, отчёт).

## Проверка

```bash
python3 -m unittest -v test_fetch test_web test_adapters test_validator test_mcp
node --check static/app.js
```

Сейчас это **112 тестов**. `test_fetch.py` проверяет лимиты 0/1/10/50, conditional GET
(`If-None-Match`/`If-Modified-Since`, 304 без перепарсинга, обновление `etag`/`last_modified`),
дедупликацию, обновление RSS-метаданных без сброса текста/комментариев/`is_read`,
ретраи сетевых ошибок RSS, robots.txt (запрет, 404), свежий кэш, ретраи и fallback
на старый кэш, запись в `fetch_log`. `test_web.py` поднимает настоящий
`ThreadingHTTPServer` на `127.0.0.1:0` с временной БД, фейковым runner и HTTP-клиентом:
`/`, `/settings` (включая добавление, импорт/экспорт, удаление источников и бейдж
«отключён»), `/health` (с `version`), `/api/status` (с `version`),
`/article/<id>`, комментарии OpenNET/Overclockers (включая `?force=1`), обновление статьи
(`POST /api/article/<id>/refresh`, `502` + `fetch_log`), ретраи загрузки статьи,
блокировку Igromania (`403`/`robots.txt` → RSS-анонс и кэширование недоступности),
экспорт JSON/Markdown (`/api/article/<id>/export`), скачивание (`download=1` с
`Content-Disposition`) и кнопки копирования, пометку устаревания,
`/api/articles`, `/api/refresh` (202/409), `/api/log`, `/api/netstat`, read/unread,
`/api/articles/read-all`, санитизацию HTML, TTY-логгер, тему, `/api/image/<id>/<index>`
(кэш без сети, загрузка, прокси/fallback, `502` + `fetch_log` `stage='image'`, запрет
чужих/внутренних URL), `Cache-Control`, `/favicon.ico` (204), `/stats` и `/api/stats`,
`/help`, PWA-манифест и `/static/sw.js`, `?v=` у статики, `[NEW]` в `list.py`,
версию `0.9.0`, настройки `settings`, FTS-индекс (вставка/метаданные/текст/комментарии,
backfill), фильтры `?q=&unread=1&source=`, экранирование спецсимволов FTS, форму
фильтров в `/` и миграцию `fetch_log`/`metadata_updated_at`.
`test_adapters.py` проверяет парсеры на фикстурах, включая одностраничные комментарии
OpenNET без дублей и комментарии Overclockers/Shazoo. `test_validator.py` проверяет
валидатор адаптеров. `test_mcp.py` проверяет `initialize`, `tools/list`, `tools/call`
(`export_article` markdown/json, `list_articles`, `search_articles`, `get_article`,
`refresh` с подменой раннера) и stdio-протокол без сети. Реальная сеть в тестах не
используется.

## AI Disclosure

Проект разработан с использованием ИИ-агента (OpenCode / DeepSeek). Весь код проверен
и протестирован человеком.

## Лицензия

MIT. См. [LICENSE](LICENSE).

## Известные ограничения

- У Igromania.ru HTML статей отдаёт HTTP 403 на моей машине — источник работает в
  режиме RSS-only: RSS сохраняется, показывается анонс, ограничение кэшируется.
- В RSS нет комментариев и реакций: до открытия статьи `comments_count` может быть `NULL`,
  `reactions_json` — `{}`. После загрузки OpenNET уточняет число комментариев и оценки.
- У Kod.ru комментариев на сайте нет (Telegram); OpenNET/Overclockers/Shazoo парсятся
  по кнопке «Загрузить комментарии» (у OpenNET все комментарии в одном HTML без
  пагинации, у Overclockers — статическая `/comments/read`, у Shazoo — JSON `/api/threads/<id>`).
- Изображения скачиваются только по клику на плейсхолдер; SVG не поддерживается,
  а при повторном клике файл берётся из `image_cache/` без сети.
- Метаданные существующих статей обновляются из RSS, но полный текст/комментарии
  остаются кэшированными до ручного обновления или истечения `ARTICLE_REFRESH_TTL_DAYS`.
- При 304 Not Modified от RSS метаданные не перепроверяются (лента не изменилась);
  при ошибке RSS/статьи делается до 3 попыток, затем источник/статья пропускается
  с записью в `fetch_log`.
- `last_result` живёт в памяти процесса `web.py` и обнуляется при перезапуске.
- При `--host 0.0.0.0` у веб-интерфейса нет аутентификации — не публикуйте в недоверенную сеть.
- Валидация `robots.txt` ориентирована на обычный UTF-8 `text/plain`; экзотические
  кодировки и расширения могут привести к fallback или пропуску источника (fail closed).
