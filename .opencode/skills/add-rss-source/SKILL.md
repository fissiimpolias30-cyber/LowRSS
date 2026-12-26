# Добавление нового RSS-источника

Пошаговый чек-лист. Подробности запретов — в `AGENTS.md`.

1. Найдите официальный RSS/Atom URL. Проверьте HTTP 200, валидность XML (записи
   парсятся), доступность `robots.txt` для `USER_AGENT` из `config.py`. Не обходите
   403/Cloudflare и не подменяйте User-Agent.
2. Добавьте источник в `config.py` (`SOURCES`) и в `news.db` с `fetch_limit=1`
   для пробного запуска. Проверьте `python3 fetch.py --json`.
3. Возьмите один URL статьи из ленты. Проверьте адаптер:
   `python3 tools/validate_adapter.py --url "<URL статьи>" --save-fixture tests/fixtures/<site>_article.html`
   Для офлайна: `python3 tools/validate_adapter.py --html-file tests/fixtures/<site>_article.html --url "<URL статьи>"`.
   Коды: 0 = PASS, 1 = WARN, 2 = FAIL.
4. Если `generic` даёт FAIL/WARN или мусор в тексте/картинках — создайте адаптер
   `adapters/<site>.py` по `adapters/_template.py` на основе `adapters/dom.py`
   (при необходимости добавьте разбор комментариев `parse_comments`).
   Зарегистрируйте домен в `adapters/__init__.py:get_adapter` и перепроверьте
   валидатором (live и по сохранённой фикстуре).
5. Сохраните фикстуру в `tests/fixtures/` и добавьте тест в `test_adapters.py`
   (текст, картинки в порядке следования, комментарии/реакции).
6. Прогоните все тесты:
   `python3 -m unittest -v test_fetch test_web test_adapters test_validator`
   При правках JS — `node --check static/app.js`.
   Закоммитьте изменения; `news.db` и `__pycache__` не коммитить.
7. В отчёте укажите: RSS URL, статус `robots.txt`, тип адаптера (generic или
   свой), извлечённые поля (`content_text`, `image_urls`, `comments_count`,
   `reactions_json`) и ограничения (например, 403/блокировка статей).
