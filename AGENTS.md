# LowRSS — Инструкции для ИИ-агента

## Окружение и стек
- ОС: Debian 12, Python 3.11+ (системный; `.venv` опционален, если зависимости не стоят глобально).
- БД: SQLite (`news.db` в корне, исключена из git).
- Без новых внешних зависимостей: только stdlib, `requests` и `feedparser` (из `requirements.txt`). Веб-сервер — на `http.server.ThreadingHTTPServer`.

## Карта файлов
- `config.py` — настройки, User-Agent, лимиты, `ROBOTS_CACHE_TTL` (48ч), `NET_IFACE = "auto"`, порт `8765`, RSS-источники.
- `db.py` — схема SQLite (`sources`, `articles`, `robots_cache`, `fetch_log`), миграции, дедупликация.
- `fetch.py` — загрузка `robots.txt` (кэш + ретраи + fallback) и RSS, статистика, `--json`, средняя скорость.
- `adapters/` — `opennet.py`, `kodru.py`, `generic.py`, `dom.py`; контракт `parse_article` / `parse_comments`.
- `web.py` — HTTP-сервер и API: `/`, `/health`, `/article/<id>`, `/api/articles`, `/api/refresh`, `/api/status`, `/api/log`, `/api/netstat`, `/api/article/<id>/comments`.
- `list.py` — вывод статей в терминал.
- `static/style.css`, `static/app.js` — локальный фронтенд без CDN и внешних шрифтов.
- `test_fetch.py`, `test_web.py`, `test_adapters.py` — 27 тестов с моками сети и фикстурами в `tests/fixtures/`.

## Проверка после любых правок
- `python3 -m unittest -v test_fetch test_web test_adapters`
- `node --check static/app.js` (если менялся JS)

## Жёсткие запреты и экономия
- Не перечитывай `README.md` целиком, если задача не про документацию — обновляй только нужный раздел.
- Не трогай рабочий `news.db` в тестах — только временные БД / `tempfile`.
- Никаких реальных HTTP-запросов в юнит-тестах; картинки не скачивать без явного запроса.
- Не добавляй тяжёлые фреймворки (Flask/FastAPI/React) и внешние CDN.
- Отвечай кратко: суть изменений, диффы или команды, без пересказа файлов целиком.
