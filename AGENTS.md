# LowRSS — Инструкции для ИИ-агента

## Окружение и стек
- Debian 12, Python 3.11+ (системный; `.venv` опционален).
- SQLite `news.db` в корне (исключена из git).
- Без новых зависимостей: stdlib + `requests`, `feedparser`. Веб — `http.server.ThreadingHTTPServer`.

## Карта файлов
- `config.py` — настройки, User-Agent, `ROBOTS_CACHE_TTL` (48ч), `NET_IFACE="auto"`, порт `8765`.
- `db.py` — таблицы `sources` (вкл. `fetch_limit` 0..50, `etag`, `last_modified`), `articles`, `robots_cache`, `fetch_log`; миграции.
- `fetch.py` — RSS с conditional GET (`If-None-Match`/`If-Modified-Since`, обработка 304), `fetch_limit=0` пропускает источник, статистика, `--json`.
- `adapters/` — `opennet.py`, `kodru.py`, `overclockers.py`, `shazoo.py`, `generic.py`, `dom.py`, `_template.py`.
- `web.py` — `/`, `/health`, `/settings`, `/article/<id>`, `/api/*` (articles, refresh, status, log, netstat, sources, comments).
- `static/style.css`, `static/app.js` — локальный UI, тёмная/светлая тема, счётчик сети.
- `tools/validate_adapter.py` — валидатор адаптеров (CLI, PASS=0/WARN=1/FAIL=2).
- `tests/fixtures/` — HTML-фикстуры; `test_fetch.py`, `test_web.py`, `test_adapters.py`, `test_validator.py`.
- [.opencode/skills/add-rss-source/SKILL.md](.opencode/skills/add-rss-source/SKILL.md) — скилл добавления нового источника; запуск `python3 tools/validate_adapter.py --url <URL> --json`.

## Проверка
- `python3 -m unittest -v test_fetch test_web test_adapters test_validator`
- `python3 tools/validate_adapter.py --url <URL статьи>` (или `--html-file <фикстура>`)
- `node --check static/app.js` (при правках JS)

## Запреты и экономия
- Не перечитывай `README.md` целиком без необходимости.
- В тестах — только временные БД и моки/фикстуры, без реальной сети.
- Не обходи `robots.txt` и 403/Cloudflare; при блокировке фиксируй ограничение.
- Не качать картинки без явного запроса; никаких тяжёлых фреймворков/CDN.
- Отвечать кратко: суть, диффы, команды.
