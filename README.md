# Мини-агрегатор RSS-новостей для Debian 12

Python 3.11 + SQLite. `fetch.py` берёт последние 10 записей из RSS каждого источника
и сохраняет их в `news.db`. `web.py` отдаёт минимальный локальный веб-интерфейс для
чтения этой базы. На этапе загрузки скачиваются только `robots.txt` и сами RSS-ленты:
страницы статей и изображения не запрашиваются.

## Файлы

```text
config.py             настройки, User-Agent, источники, TTL кэша robots.txt, параметры web
db.py                 схема SQLite, статьи, кэш robots.txt, журнал проблем
fetch.py              загрузка RSS, кэш/ретраи robots.txt, статистика, --json
list.py               вывод последних сохранённых статей в терминал
web.py                локальный HTTP-сервер и API (только стандартная библиотека)
static/style.css      локальные стили, без CDN и внешних шрифтов
static/app.js         локальный JS: кнопка «Обновить», опрос статуса, перерисовка ленты
test_fetch.py         тесты загрузки, дедупликации, кэша robots.txt и fallback
test_web.py           тесты /, /health, /api/articles, /api/refresh, /api/status, /api/log
requirements.txt      зафиксированные версии requests и feedparser
.gitignore            исключает БД, логи, .venv, __pycache__ и будущий кэш картинок
news.db               создаётся/обновляется запуском fetch.py или web.py
README.md
```

Веб-интерфейс не требует Flask/FastAPI: используется `http.server.ThreadingHTTPServer`
из стандартной библиотеки, поэтому `requirements.txt` не изменился.

## Установка и запуск

На Debian 12 системный Python защищён PEP 668, поэтому зависимости рекомендуется ставить
в виртуальное окружение `.venv`:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip sqlite3
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Если зависимости (`requests`, `feedparser`) уже установлены в системе, виртуальное
окружение можно не создавать и запускать скрипты напрямую системным `python3`.

```bash
# Загрузка новостей из RSS в news.db
python3 fetch.py

# Терминальный список статей
python3 list.py --limit 20

# Веб-интерфейс: http://127.0.0.1:8765/
python3 web.py

# Если нужен доступ с других машин (без аутентификации!)
python3 web.py --host 0.0.0.0 --port 8765
```

`fetch.py`, `list.py` и `web.py` принимают `--db /путь/к/файлу.db`; по умолчанию это
`news.db` рядом со скриптами. `web.py` принимает `--host` и `--port`; порт по умолчанию —
`8765` (чтобы не пересекаться с llama.cpp на `8080` и другими локальными сервисами).

## Источники

Стартовые источники лежат в `config.py`. При каждом запуске `fetch.py` вызывает
`db.seed_sources()`: отсутствующие источники добавляются в таблицу `sources`, после
чего скрипт читает источники уже из БД. Поэтому в `sources` можно добавлять и свои
записи. Изменение `rss_url` уже существующего источника в `config.py` не перезаписывает
строку в БД.

Проверенные URL (2026-12-25, HTTP 200, RSS 2.0):

| Источник | RSS URL | Примечание |
|---|---|---|
| OpenNET.ru | `https://www.opennet.ru/opennews/opennews_all_utf.rss` | Актуальная общая лента новостей в UTF-8; именно на неё ссылается сайт OpenNET.ru. 40 записей в ленте. |
| Kod.ru | `https://kod.ru/rss/` | 15 записей в ленте. |

## Веб-интерфейс

`python3 web.py` слушает `127.0.0.1:8765` по умолчанию. Страница `/` формируется на
сервере из `news.db` (поэтому список статей виден и без JavaScript) и содержит:

- статьи сверху вниз по `published_at DESC`;
- дату/время в UTC, источник, заголовок-ссылку (`target="_blank"`,
  `rel="noopener noreferrer"`), краткий текст, если `summary` не пуст;
- `Комментарии: N` или `Комментарии: N/A`, если `comments_count IS NULL`, и
  неактивную кнопку-заглушку «Комментарии»;
- зарезервированное место под будущие изображения (текстовый placeholder, тегов
  `<img>` нет);
- кнопку «Обновить» и панель статуса.

Кнопка «Обновить» отправляет `POST /api/refresh`. Сервер запускает
`python3 fetch.py --db <db> --json` в отдельном процессе в фоновом потоке и сразу
отвечает `202`, не блокируя страницу. Пока задача выполняется, интерфейс опрашивает
`/api/status`, показывает «Статус: идёт загрузка…», а после завершения заново получает
`/api/articles` и перерисовывает ленту. Повторный `POST /api/refresh` во время
загрузки возвращает `409` и не запускает второй процесс.

### Эндпоинты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/` | HTML-лента из БД (до 100 последних статей) |
| GET | `/health` | Проверка доступности сервера: `200` и `{"status": "ok"}` |
| GET | `/api/articles?limit=N` | JSON со статьями, по умолчанию 100, `limit` от 1 до 500 |
| POST | `/api/refresh` | Запуск `fetch.py` в фоне: `202` — запущен, `409` — уже идёт |
| GET | `/api/status` | `{running, started_at, last_result}`; в `last_result` есть `new`, `skipped`, `failures`, `fallbacks` и др. |
| GET | `/api/log?limit=N` | Последние записи `fetch_log` (по умолчанию 50) |
| GET | `/static/style.css`, `/static/app.js` | Локальные статика и скрипт |

`last_result` хранится в памяти процесса `web.py` и сбрасывается при перезапуске
сервера; история проблем при этом остаётся в таблице `fetch_log`.

## Схема БД

```sql
CREATE TABLE sources (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL,
    rss_url  TEXT NOT NULL,
    site_url TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_sources_rss_url ON sources (rss_url);

CREATE TABLE articles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id        INTEGER NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
    guid             TEXT NOT NULL,
    url              TEXT NOT NULL,
    title            TEXT NOT NULL,
    summary          TEXT,
    published_at     TEXT,
    fetched_at       TEXT NOT NULL,
    content_text     TEXT,
    image_urls_json  TEXT NOT NULL DEFAULT '[]',
    comments_count   INTEGER,
    reactions_json   TEXT NOT NULL DEFAULT '{}'
);

-- Основная дедупликация.
CREATE UNIQUE INDEX ux_articles_source_guid ON articles (source_id, guid);
-- Fallback-дедупликация по URL.
CREATE UNIQUE INDEX ux_articles_url ON articles (url);
CREATE INDEX ix_articles_published_at ON articles (published_at DESC);

-- Постоянный кэш robots.txt (TTL 48 часов по умолчанию, ROBOTS_CACHE_TTL в config.py).
CREATE TABLE robots_cache (
    robots_url  TEXT PRIMARY KEY,
    content     TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);

-- Журнал проблем: источник, этап, ошибка и признак использования старого кэша.
CREATE TABLE fetch_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at          TEXT NOT NULL,
    source              TEXT NOT NULL,
    stage               TEXT NOT NULL CHECK (stage IN ('robots', 'rss')),
    error               TEXT NOT NULL,
    used_fallback_cache INTEGER NOT NULL DEFAULT 0
                            CHECK (used_fallback_cache IN (0, 1))
);
CREATE INDEX ix_fetch_log_created_at ON fetch_log (created_at DESC);
```

Перед вставкой `fetch.py` проверяет наличие записи по условию
`(source_id = ? AND guid = ?) OR url = ?`. Если запись уже есть, она пропускается:
`INSERT` не выполняется, страница статьи не запрашивается. Уникальные индексы
дополнительно страхуют от дублей, в том числе при гонке параллельных запусков.
Если в RSS нет `guid`, в качестве него используется ссылка на статью.
URL уникален в пределах всей таблицы, поэтому одинаковая ссылка из двух источников
не будет сохранена дважды.

## Что и как сохраняется

- `guid` — `id`/`guid` записи RSS, иначе URL.
- `url`, `title`, `summary` — из RSS; HTML из `summary`/`description` очищается до текста.
- `published_at` — UTC в ISO 8601 (`2026-12-24T15:03:38+00:00`).
- `fetched_at` — UTC-время запуска в ISO 8601.
- `content_text` — всегда `NULL`: полный текст статьи не скачивается.
- `image_urls_json` — URL изображений, извлечённые из RSS (`<img>`, `enclosure`,
  `media:*`), без скачивания самих картинок.
- `comments_count` — из `slash:comments`, если он есть в RSS, иначе `NULL`.
- `reactions_json` — `{}`: в проверенных лентах реакции не передаются.

## Сетевые ограничения

- `User-Agent`: `NewsAggregator/1.0 (Debian 12; Python 3; +https://example.invalid/news-aggregator)`.
- Таймаут одного HTTP-запроса: 20 секунд.
- Не более 1 запроса в секунду на один хост (с учётом `robots.txt`, редиректов и RSS);
  лимит работает по времени начала запросов.
- Редиректы обрабатываются вручную (до 5 переходов), каждый переход проходит через
  тот же лимит частоты.
- `feedparser` разбирает байты ответа, поэтому кодировка ленты определяется по XML.

## Кэш robots.txt, ретраи и fallback

Параметры в `config.py`:

```python
ROBOTS_CACHE_TTL = 48 * 60 * 60   # 48 часов
ROBOTS_FETCH_RETRIES = 2          # 2 повтора после первой попытки
ROBOTS_RETRY_DELAY = 4.0          # пауза 4 секунды между попытками
ROBOTS_MAX_BYTES = 512 * 1024
```

Алгоритм `RobotsPolicy` в `fetch.py`:

1. `robots.txt` ищется в таблице `robots_cache` по полному URL.
2. Если запись есть, её содержимое валидно и `fetched_at` моложе 48 часов — используется
   кэш, сетевой запрос к `/robots.txt` не делается.
3. Если кэша нет, он старше TTL или содержимое кэша невалидно — выполняются до 3 попыток
   скачать `robots.txt` (первая + 2 повтора) с паузой 4 секунды. Каждый запрос проходит
   через общий лимит 1 запрос/сек на хост.
4. Успешный ответ проверяется (размер, Content-Type, UTF-8, отсутствие HTML, наличие
   директив) и сохраняется в `robots_cache` с новым `fetched_at`.
5. Если все попытки не удались, но старая валидная кэшированная версия есть — она
   используется, а в `fetch_log` пишется предупреждение с `used_fallback_cache = 1`.
   UI показывает это в поле `fallbacks` результата последнего запуска.
6. Если старого кэша нет (или он невалиден) — источник пропускается, остальные
   обрабатываются; в `fetch_log` пишется ошибка с `stage = 'robots'` и
   `used_fallback_cache = 0`.
7. HTTP 404/410 и прочие 4xx (кроме 401/403/429) считаются отсутствием ограничений:
   в кэш сохраняется пустой robots.txt. HTTP 401/403/429, 5xx, таймауты, сетевые ошибки
   и невалидный ответ запускают ретраи.

### Где смотреть лог проблем

```bash
sqlite3 -header -column news.db \
  "SELECT created_at, source, stage, used_fallback_cache, error
   FROM fetch_log ORDER BY id DESC LIMIT 20;"
```

Также доступен `GET http://127.0.0.1:8765/api/log` и `python3 fetch.py` — при проблемах
`fetch.py` печатает их в терминал и возвращает код 1, если хотя бы один источник упал.
Записи `fetch_log` не удаляются автоматически.

## Проверка

```bash
python3 test_fetch.py     # 11 тестов
python3 test_web.py       # 6 тестов
# или всё сразу:
python3 -m unittest -v test_fetch test_web
```

`test_fetch.py` проверяет: лимит 10 записей, повторный запуск без дублей, fallback по
URL, robots.txt (запрет, 404), свежий кэш без сетевого запроса, перезагрузку устаревшего
кэша, fallback на старый кэш при HTTP 503/HTML-ответе/таймауте с паузой 4 секунды,
запись в `fetch_log` с `used_fallback_cache = 1`, пропуск только сломанного источника
без кэша. Все HTTP-ответы в этих тестах поддельные, реальная сеть не используется.

`test_web.py` поднимает настоящий `ThreadingHTTPServer` на `127.0.0.1:0` с временной БД
и подменённым фоновым runner: проверяет `GET /` → 200 и статьи из БД в нужном порядке,
`GET /health` → 200 и `{"status": "ok"}`, `GET /api/articles`, `POST /api/refresh` → 202,
статус `running`, повторный POST → 409, завершение фоновой задачи, обновление списка
после неё и `GET /api/log`.

Ручная проверка на реальной базе:

```bash
sqlite3 news.db "SELECT count(*) FROM articles;"
python3 fetch.py
sqlite3 news.db "SELECT count(*) FROM articles;"
```

При неизменившихся лентах второй запуск выведет `новых 0` и `пропущено 20`, а число
строк останется равным 20.

## Контрольные запуски

- Исходное первичное наполнение (до кэша robots): 20 новых статей, 157 538 байт,
  4 HTTP-запроса, 33.44 с; повторный запуск — 0 новых, 20 пропущено, 20.59 с.
- После добавления кэша: `python3 fetch.py` — 0 новых, 20 пропущено, 157 538 байт,
  4 запроса (robots.txt скачан и сохранён в `robots_cache`), 8.86 с.
- Фоновый `POST /api/refresh` через `web.py` при свежем кэше: 0 новых, 20 пропущено,
  155 524 байт (49 726 + 105 798), 2 HTTP-запроса (только RSS), 7.358 с.
- `robots_cache` после этого содержит 2 строки: OpenNET.ru — 800 байт,
  Kod.ru — 1 214 байт; `fetch_log` пуст, так как проблем не было.
- Временная метка `fetched_at` кэша при попадании не меняется; при устаревании/ошибке
  поведение проверено тестами `test_fetch.py` (см. выше).

## AI Disclosure

Проект разработан с использованием ИИ-агента (OpenCode / DeepSeek). Весь код проверен
и протестирован человеком.

## Известные ограничения

- В RSS нет комментариев и реакций, поэтому `comments_count` у всех записей `NULL`,
  а `reactions_json` — `{}`. Кнопка «Комментарии» — неактивная заглушка.
- У OpenNET.ru в RSS нет изображений (`[]`); у Kod.ru сохранены только URL картинок
  из RSS. В веб-интерфейсе изображения пока не выводятся, только placeholder.
- Существующие записи не обновляются: если RSS позже изменит заголовок или описание
  у того же `guid`/URL, строка в БД останется прежней.
- Повторных попыток при ошибке RSS нет: источник пропускается, причина пишется в
  `fetch_log` (`stage = 'rss'`), остальные источники продолжают обрабатываться.
- `last_result` веб-интерфейса живёт в памяти процесса и обнуляется при перезапуске
  `web.py`; история проблем остаётся в `fetch_log`.
- При `--host 0.0.0.0` у веб-интерфейса нет аутентификации: не публикуйте его в
  недоверенную сеть.
- Валидация robots.txt ориентирована на обычный UTF-8 `text/plain`; экзотические
  кодировки и расширения, не поддержанные `urllib.robotparser`, могут привести к
  fallback или пропуску источника (это безопасное поведение fail closed).
