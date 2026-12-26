# Мини-агрегатор RSS-новостей для Debian 12

Python 3.11 + SQLite. `fetch.py` берёт последние записи из RSS каждого источника
(лимит `sources.fetch_limit`, по умолчанию 10, диапазон 0..50; 0 — источник не
опрашивается) и сохраняет их в `news.db`. `web.py` отдаёт минимальный локальный
веб-интерфейс для чтения этой базы. На этапе загрузки RSS скачиваются только
`robots.txt` и сами ленты:
страница статьи загружается по требованию при открытии `/article/<id>` (один запрос,
с проверкой `robots.txt`) и кэшируется в БД; изображения не скачиваются.

## Файлы

```text
config.py             настройки, User-Agent, источники, TTL кэша robots.txt, параметры web
db.py                 схема SQLite, статьи, кэш robots.txt, журнал проблем
fetch.py              загрузка RSS, кэш/ретраи robots.txt, статистика, --json
list.py               вывод последних сохранённых статей в терминал
web.py                локальный HTTP-сервер и API (только стандартная библиотека)
adapters/             адаптеры статей и комментариев: opennet.py, kodru.py, generic.py
static/style.css      локальные стили, без CDN и внешних шрифтов
static/app.js         локальный JS: «Обновить», статус, сеть, лента, комментарии
tests/fixtures/       сохранённые HTML-страницы OpenNET.ru и Kod.ru для тестов парсеров
test_fetch.py         тесты загрузки, дедупликации, кэша robots.txt, fallback и скорости
test_web.py           тесты /, /health, /api/netstat, /article/<id>, комментариев и API
test_adapters.py      тесты парсеров OpenNET.ru и Kod.ru на фикстурах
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

Проверенные URL (2026-12-27, HTTP 200, RSS 2.0 / Atom 1.0):

| Источник | RSS URL | Примечание |
|---|---|---|
| OpenNET.ru | `https://www.opennet.ru/opennews/opennews_all_utf.rss` | Актуальная общая лента новостей в UTF-8; именно на неё ссылается сайт OpenNET.ru. 40 записей в ленте. |
| Kod.ru | `https://kod.ru/rss/` | 15 записей в ленте. |
| Overclockers.ru | `https://overclockers.ru/rss/news.rss` | Раздел «Новости» (ссылка с главной страницы). 20 записей; отдаёт `ETag` и `Last-Modified`, поддерживает 304. |
| Shazoo.ru | `https://shazoo.ru/feed/rss` | Atom-лента новостей. 20+ записей; без `ETag`/`Last-Modified`, 304 не поддерживается. |
| Igromania.ru | `https://www.igromania.ru/rss/news.xml` | Публичная лента новостей «Kanobu.ru: пульс». 30 записей; без `ETag`, 304 не поддерживается. |

Все пять источников разрешены для `User-Agent` агрегатора в `robots.txt`.

Лимит записей на источник хранится в `sources.fetch_limit` (0..50) и меняется в
веб-интерфейсе на странице `/settings` (блок «Настройки источников») или через API.
Для проверки одного URL рекомендуется ставить лимит `1` — агрегатор заберёт только
самую свежую запись. При повторных запусках `fetch.py` отправляет сохранённые
`If-None-Match` / `If-Modified-Since`; ответ `304 Not Modified` не перепарсивается
(в лог пишется `[RSS] <источник>: 304 Not Modified`, тело ответа не скачивается).
После ответа `200` сохранённые `etag` и `last_modified` обновляются; если сервер
валидаторы не присылает, лента обрабатывается как раньше.

## Веб-интерфейс

`python3 web.py` слушает `127.0.0.1:8765` по умолчанию. Страница `/` формируется на
сервере из `news.db` (поэтому список статей виден и без JavaScript) и содержит:

- статьи сверху вниз по `published_at DESC`;
- дату/время в UTC, источник, заголовок ведёт на локальную страницу `/article/<id>`,
  рядом ссылка «Оригинал ↗» на внешний URL (`target="_blank"`,
  `rel="noopener noreferrer"`), краткий текст, если `summary` не пуст;
- `Комментарии: N` или `Комментарии: N/A`, если `comments_count IS NULL`, и
  неактивную кнопку-заглушку «Комментарии» в ленте;
- зарезервированное место под будущие изображения (текстовый placeholder, тегов
  `<img>` нет);
- строку сети в шапке `Сеть: ↓ X КБ/с ↑ Y КБ/с` (опрос `/api/netstat` раз в 2 секунды;
  при ошибке — `Сеть: N/A`, лента продолжает работать);
- кнопку переключения светлой/тёмной темы в шапке обеих страниц (`data-theme` на
  `<html>`, выбор хранится в `localStorage` под ключом `lowrss-theme`, при первом
  входе учитывается `prefers-color-scheme`; inline-скрипт в `<head>` применяет тему
  до отрисовки CSS);
- кнопку «Обновить», панель статуса и ссылку «Настройки источников» на `/settings`.

Страница `/settings` показывает блок «Настройки источников»: для каждого источника
поле лимита записей `0..50`, кнопку «Сохранить» и подсказку: для проверки одного URL
ставьте `1`. Значение сохраняется через `PATCH /api/sources/<id>`.

Страница `/article/<id>` при первом открытии скачивает HTML статьи (1 запрос, таймаут,
User-Agent, проверка `robots.txt` через `RobotsPolicy`), парсит его адаптером по домену
и сохраняет `content_text`, `image_urls_json`, `comments_count`, `reactions_json` и
`article_fetched_at`. Повторное открытие берёт данные из БД без сетевого запроса.
Страница показывает заголовок, дату, текст, плейсхолдеры картинок в порядке следования,
ссылку «Оригинал ↗» и блок комментариев: при `comments_count IS NULL` — `N/A`, иначе
кнопку «Загрузить комментарии» (если комментарии ещё не загружены) или уже сохранённый
список. `POST /api/article/<id>/comments` скачивает HTML, вызывает `parse_comments()`
адаптера и кэширует `comments_json` / `comments_fetched_at`; повторный POST отвечает
из кэша. Картинки пока не скачиваются: сохраняются только URL, в разметке — placeholder
с `data-image-url` для будущей подгрузки по клику.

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
| GET | `/settings` | Страница «Настройки источников» (лимиты `fetch_limit` 0..50) |
| GET | `/health` | Проверка доступности сервера: `200` и `{"status": "ok"}` |
| GET | `/api/sources` | Список источников с `fetch_limit`, `etag`, `last_modified` |
| PATCH | `/api/sources/<id>` | Сохранить `{"fetch_limit": 0..50}`; `400` при невалидном значении, `404` для неизвестного id |
| POST | `/api/sources/<id>/limit` | То же, что `PATCH /api/sources/<id>` (алиас) |
| GET | `/article/<id>` | Локальная страница статьи (при первом открытии скачивает HTML) |
| POST | `/api/article/<id>/comments` | Загрузка/кэш комментариев; `200` JSON с `comments` |
| GET | `/api/netstat` | Текущая скорость сети: `rx_bps`, `tx_bps`, `rx_kib_s`, `tx_kib_s` |
| GET | `/api/articles?limit=N` | JSON со статьями, по умолчанию 100, `limit` от 1 до 500 |
| POST | `/api/refresh` | Запуск `fetch.py` в фоне: `202` — запущен, `409` — уже идёт |
| GET | `/api/status` | `{running, started_at, last_result}`; в `last_result` есть `new`, `skipped`, `failures`, `fallbacks`, `avg_speed_bytes_s`, `avg_speed_kib_s` и др. |
| GET | `/api/log?limit=N` | Последние записи `fetch_log` (по умолчанию 50) |
| GET | `/static/style.css`, `/static/app.js` | Локальные статика и скрипт |

`last_result` хранится в памяти процесса `web.py` и сбрасывается при перезапуске
сервера; история проблем при этом остаётся в таблице `fetch_log`.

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
    reactions_json   TEXT NOT NULL DEFAULT '{}',
    comments_json    TEXT,
    article_fetched_at  TEXT,
    comments_fetched_at TEXT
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
- `content_text` — `NULL` до первого открытия `/article/<id>`, затем текст статьи,
  извлечённый адаптером.
- `image_urls_json` — URL изображений: из RSS (`<img>`, `enclosure`, `media:*`), а после
  загрузки статьи — из HTML статьи в порядке следования; сами картинки не скачиваются.
- `comments_count` — из `slash:comments` RSS, а после загрузки статьи может быть
  уточнено адаптером (например, OpenNET показывает число сообщений в HTML).
- `reactions_json` — `{}` из RSS; для OpenNET после загрузки статьи — оценки материала
  `{plus, minus, score}` из HTML.
- `comments_json`, `comments_fetched_at` — кэш комментариев и время их загрузки.
- `article_fetched_at` — время загрузки полного текста статьи (`NULL` — ещё не загружен).

## Адаптеры статей

Код в `adapters/` использует только стандартную библиотеку. Контракт модуля-адаптера:

```python
parse_article(html, url) -> {
    "content_text": str,
    "image_urls": list[str],      # в порядке следования, абсолютные URL
    "comments_count": int | None,
    "reactions_json": str,        # JSON-строка, как в БД
}
parse_comments(html, url) -> list[dict] | None  # None — комментарии не поддерживаются
```

Выбор адаптера — по домену URL (`adapters.get_adapter(url)`), для остальных источников
работает `generic.py` (текст и картинки из `<article>`/`<main>`/`<body>`).

| Сайт | Селекторы | Что извлекается |
|---|---|---|
| OpenNET.ru | `#r_memo` — текст статьи и `<img src>`; `#vt_1_<id>` / `span[title^="всего:"]` — оценки; `b Обсуждение` + ссылка `(N)` — число комментариев; `table[id^="msgshow_"]`, `td.chdr`, `a.nick`, `td.ctxt` — комментарии | `content_text`, `image_urls` в порядке следования, `comments_count`, `reactions_json` (`plus`/`minus`/`score`); комментарии: автор, время (MSK, `+03:00`), текст, оценка комментария (`rating`) |
| Kod.ru | `div[class^="NewsDetail_content__"]` — текст и `<img>`; карточки `figure.kg-bookmark-card` исключаются | `content_text`, `image_urls` в порядке следования; `comments_count` — `None` (на сайте комментарии вынесены в Telegram, `parse_comments` возвращает `None`), `reactions_json` — `{}` |
| Overclockers.ru | `div.nl-text.material-content` (fallback `div.fr-view`) — текст и `<img>` | `content_text`, `image_urls` только из тела статьи; `comments_count` — `None` (комментарии подгружаются JS), `parse_comments` возвращает `None`, `reactions_json` — `{}` |
| Shazoo.ru | `section.Entry__content` — текст и `<img>`; блоки `Related__entries`/`Related__entry` исключаются | `content_text`, `image_urls` без виджетов похожих материалов; `comments_count` — `None`, `parse_comments` возвращает `None`, `reactions_json` — `{}` |
| Igromania.ru | `generic.py` | Страницы статей с этого окружения отдают HTTP 403 (проверка на реальной статье недоступна); RSS-лента доступна и сохраняется. |

## Счётчик скорости сети

`GET /api/netstat` читает `/proc/net/dev` (только стандартная библиотека), суммирует
`rx_bytes`/`tx_bytes` по всем интерфейсам кроме `lo` (либо по `NET_IFACE` из `config.py`,
по умолчанию `"auto"`), хранит предыдущий замер в памяти процесса и возвращает
`rx_bps`, `tx_bps`, `rx_kib_s`, `tx_kib_s` (первый замер после старта — нули).
`fetch.py` дополнительно пишет в итоговый JSON и `last_result` среднюю скорость
запуска: `avg_speed_bytes_s` и `avg_speed_kib_s`.

## Лог сервера

`web.py` выводит события через `ServerLogger` с общим `threading.Lock`:

- если `stdout` — терминал, `/api/netstat` обновляет одну строку на месте
  (`\r\x1b[KСеть: ↓ 14.2 КБ/с ↑ 0.8 КБ/с | 06:05:44`) без перевода строки; перед
  важным событием строка очищается, событие печатается с новой строки, затем
  статус-строка возвращается;
- если `stdout` не TTY, строка сети не выводится вовсе;
- отдельные `GET /api/netstat 200` в лог не попадают; обычные запросы пишутся
  компактно (`[WEB] GET / 200`), ошибки 4xx/5xx не теряются;
- события имеют префиксы `[RSS]`, `[ARTICLE]`, `[COMMENTS]`, `[REFRESH]`,
  `[SERVER]`, например: `[RSS] OpenNET.ru: получено 10, новых 2, пропущено 8`,
  `[ARTICLE] OpenNET.ru #12: скачано 45.3 КБ за 0.42 с`,
  `[COMMENTS] OpenNET.ru #12: загружено 3 комментариев`.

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
python3 -m unittest -v test_fetch test_web test_adapters
```

`test_fetch.py` проверяет: лимиты источника 0/1/10/50, conditional GET (отправку
`If-None-Match`/`If-Modified-Since`, 304 без перепарсинга, обновление `etag` и
`last_modified` при 200), новые источники и значения по умолчанию, повторный запуск без
дублей, fallback по URL, robots.txt (запрет, 404), свежий кэш без сетевого запроса,
перезагрузку устаревшего кэша, fallback на старый кэш при HTTP 503/HTML-ответе/таймауте
с паузой 4 секунды, запись в `fetch_log` с `used_fallback_cache = 1`, пропуск только
сломанного источника без кэша. Все HTTP-ответы в этих тестах поддельные, реальная сеть
не используется.

`test_web.py` поднимает настоящий `ThreadingHTTPServer` на `127.0.0.1:0` с временной БД,
подменённым фоновым runner, тестовым `/proc/net/dev` и фейковым HTTP-клиентом для статей:
проверяет `GET /` → 200 и статьи из БД в нужном порядке, `GET /health` → 200,
парсер `/proc/net/dev` и `GET /api/netstat` → 200, `GET /article/<id>` → 200 с загрузкой
и кэшированием статьи, `POST /api/article/<id>/comments` (загрузка и повторный ответ из
кэша), 404 для неизвестной статьи, `GET /api/articles`, `POST /api/refresh` → 202,
статус `running`, повторный POST → 409, завершение фоновой задачи, обновление списка
после неё, `GET /api/log`, форматирование TTY-статуса и событий логгера, отсутствие
спама `/api/netstat` в логе, кнопку темы и тёмную палитру CSS.

`test_adapters.py` проверяет адаптеры OpenNET.ru, Kod.ru, Overclockers.ru и Shazoo.ru
на HTML-фикстурах из `tests/fixtures/`: текст статьи, порядок картинок, число
комментариев, оценки статьи и комментариев OpenNET, отсутствие комментариев у Kod.ru,
очистку от навигации/блоков похожих материалов у Overclockers.ru и Shazoo.ru.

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

- В RSS нет комментариев и реакций, поэтому до открытия статьи `comments_count` у записей
  `NULL`, а `reactions_json` — `{}`. После загрузки страницы OpenNET число комментариев
  и оценки материала уточняются из HTML; у Kod.ru комментариев на сайте нет (только
  ссылка на Telegram), поэтому там `Комментарии: N/A`.
- У OpenNET.ru в RSS нет изображений (`[]`); у Kod.ru сохранены только URL картинок
  из RSS. После открытия статьи URL картинок берутся из HTML в порядке следования,
  но сами изображения не скачиваются — в интерфейсе только placeholder.
- Комментарии OpenNET загружаются по кнопке отдельным запросом HTML (повторно), после
  чего кэшируются в БД; при большом числе комментариев страница получается тяжёлой.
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
