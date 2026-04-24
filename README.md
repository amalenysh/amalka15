# VFS Visa Booking Bot

Автоматический бронировщик визовых слотов на VFS Global (Россия → Франция, Short Stay, Москва).

> **Внимание.** VFS Global запрещает автоматизацию в ToS. Бот — для личного использования, на свой риск. Не делитесь инстансом с другими и не используйте для перепродажи слотов.

## Что делает

1. Логинится в ваш аккаунт VFS, решая reCAPTCHA через 2captcha.
2. Держит сессию тёплой и поллит эндпоинт доступности слотов каждые ~25 секунд (с джиттером).
3. Как только появляется слот в заданных диапазонах дат — моментально запускает сценарий бронирования: выбирает дату, время, заполняет форму заявителя, решает капчу и подтверждает.
4. Шлёт уведомления в Telegram: старт, найденный слот, успех/ошибка бронирования.

## Требования

- Python 3.11+
- Аккаунт на [2captcha.com](https://2captcha.com) (пополнить хотя бы на $2)
- Telegram-бот (токен от @BotFather) и ваш chat_id
- (Опционально) резидентный прокси — снижает шанс временного бана IP Cloudflare

## Быстрый старт

```bash
# 1. Установка
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

# 2. Настройка секретов
cp .env.example .env
# Заполните VFS_EMAIL, VFS_PASSWORD, CAPTCHA_API_KEY, TELEGRAM_*

# 3. Данные заявителя
cp applicant.example.yaml applicant.yaml
# Заполните реальные данные (паспорт, ФИО, даты)

# 4. Проверка/настройка параметров
#    В config.yaml уже стоят:
#    - даты: 26–29 апреля и 3 мая – 5 июня 2026
#    - центр: Russia Visa Application Centre Moscow
#    - категория: Short stay

# 5. Discovery (один раз): найти endpoint доступности
python discover.py
# Откроется Chromium. Залогиньтесь вручную, дойдите до экрана выбора даты,
# вернитесь в терминал и нажмите Enter.
# Посмотрите state/xhr_log.jsonl — найдите запрос с датами (обычно /api/...availability или .../slot)
# Впишите путь в config.yaml → endpoints.availability

# 6. Запуск
python main.py
```

## Структура

```
├── main.py                  orchestrator (поллинг + бронь)
├── discover.py              помощник для поиска XHR-эндпоинта
├── config.yaml              цели, селекторы, endpoint
├── applicant.yaml           личные данные (в .gitignore)
├── .env                     секреты (в .gitignore)
└── bot/
    ├── config.py            pydantic-модели конфига
    ├── session.py           Playwright + login + cookies
    ├── poller.py            быстрый httpx-poll дат
    ├── booker.py            Playwright-сценарий бронирования
    ├── captcha.py           2captcha
    ├── notifier.py          Telegram
    └── storage.py           SQLite (poll_log, bookings)
```

## Как подкрутить при проблемах

**Логин не проходит:**
1. `HEADLESS=false` в `.env` → увидите реальный браузер.
2. Проверьте селекторы в `config.yaml` (`selectors.login_*`). Откройте DevTools → скопируйте актуальные.

**Даты не приходят (poll возвращает пусто):**
1. Убедитесь, что `endpoints.availability` не пустой (после `discover.py`).
2. Посмотрите `state/xhr_log.jsonl` — структура ответа может отличаться; подправьте `bot/poller.py:_extract_dates`.

**Капча не решается:**
1. Проверьте баланс на 2captcha.
2. Если VFS переключился на hCaptcha или Arkose — нужна правка `bot/captcha.py`.

**Selector timeouts при бронировании:**
- Уменьшите `HEADLESS=false`, запустите, посмотрите на какой странице зависло. Подправьте селекторы в `config.yaml` → `selectors`.

**Сессия разлогинивается:**
- Уменьшите `session.keepalive_minutes` в `config.yaml`.
- Увеличьте `session.relogin_after_minutes` = 60, если часто требует повторного логина.

## Логи

- SQLite: `state/bot.db` (таблицы `poll_log`, `bookings`).
- Скриншоты ошибок и успехов: `screenshots/`.
- XHR-дамп: `state/xhr_log.jsonl` (после discover.py).

## Предупреждения

- Не опускайте `poll.interval_seconds` ниже 15 — рискуете получить бан Cloudflare.
- Бот сделан под текущую структуру сайта VFS (апрель 2026). Любой редизайн требует ручной правки селекторов.
- Данные заявителя в `applicant.yaml` — в plain text. Если машина не ваша, зашифруйте диск или храните файл на внешнем носителе.
