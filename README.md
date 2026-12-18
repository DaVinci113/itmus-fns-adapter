cd fns-adapter
uv sync                 # создаст .venv по pyproject.toml + uv.lock
cp .env.example .env    # впишите SOAP_ENDPOINT — адрес эмулятора из задания
uv run uvicorn app.main:app --port 8000# FNS NPD Adapter

Мини-сервис — адаптер между внутренним REST API и SOAP-сервисом ФНС (эмулятор):
привязка самозанятого (НП НПД) к партнёру, асинхронный поллинг статусов,
полный аудит обмена, строгие лимиты запросов с персистентной очередью.

## Стек

Python 3.10+ · FastAPI · SQLite (aiosqlite, **чистый SQL, без ORM**) · httpx ·
asyncio-воркер в процессе приложения. Тесты: pytest + anyio-плагин (идёт со
starlette) + `httpx.MockTransport` — без внешних моков-библиотек.

## Запуск

```bash
cd fns-adapter
uv sync                 # создаст .venv по pyproject.toml + uv.lock
cp .env.example .env    # впишите SOAP_ENDPOINT — адрес эмулятора из задания
uv run uvicorn app.main:app --port 8000
```

Docker: `docker compose up --build` (нужен заполненный `.env`).
Адрес эмулятора и ссылка на XSD в репозиторий не включены — только `.env`.

## API

| Метод | Путь | Описание |
|---|---|---|
| POST | `/api/users/bind` | `{full_name, phone, inn?, permissions[]}` → 201 + пользователь (PENDING). 409 — активная заявка/уже привязан. 422 — валидация |
| GET | `/api/users/{inn}` | Статус и данные: сначала по подтверждённому ИНН, затем по заявленному |
| GET | `/api/users/{inn}/audit` | Полная история обмена (raw XML) |

```bash
curl -X POST localhost:8000/api/users/bind -H 'Content-Type: application/json' \
  -d '{"full_name":"Иванов Иван Иванович","phone":"+79990000001","inn":"770123456703","permissions":["INCOME_LIST"]}'
curl localhost:8000/api/users/770123456703
```

ИНН валидируется по контрольным числам ФНС (10 или 12 цифр), телефон
нормализуется к `+7…`, права — по справочнику из 9 значений.

ИНН в POST — заявленный (`declared_inn`, опционален). Канонический `inn`
записывается только из `GetBindPartnerStatusResponse` после `COMPLETED`,
вместе с фактически подтверждёнными правами (без подмены запрошенными).

## Архитектура

Слои: `routers` (REST) → `service` (идемпотентность привязки) → `repositories`
(чистый SQL) → `db` (aiosqlite + SQL-миграции). Отдельно: `soap/` (envelopes,
parsing, client с аудитом), `limiter`, `worker` (state machine).

**Очередь обязательна и персистентна** — таблица `soap_queue` в SQLite:
переживает рестарт (`IN_FLIGHT → QUEUED` при старте), при превышении лимитов
задачи не отклоняются, а ждут `not_before`. Дедупликация — частичный
unique-индекс `(kind, user_id)` среди активных задач + unique-индекс
«одна активная заявка на телефон». Воркер один (asyncio-task в lifespan),
разбирает очередь последовательно; claim сделан условным UPDATE — безопасен
и при масштабировании на несколько воркеров (PostgreSQL).

**State machine:** `PENDING` → SendMessage(PostBindPartnerWithPhone) →
MessageId → поллинг GetMessage → `COMPLETED` → Id заявки → `IN_PROGRESS` →
статус-циклы → `COMPLETED` (ИНН + подтверждённые права) / `FAILED`.
Дедлайн заявки: 24 ч (`APPLICATION_TTL_SECONDS`) → `FAILED`.

**Важно про протокол (сверено живыми запросами к эмулятору):**
`GetBindPartnerStatusRequest` — не транспортная операция, а бизнес-метод
внутри `SendMessageRequest`; ответ приходит через `GetMessageRequest`
(`GetMessageResponse/Message/GetBindPartnerStatusResponse/Result`).
Поэтому в аудите `method_name` — транспортная операция, а бизнес-метод —
в колонке `business_method`. Бизнес-ошибки приходят как `SmzPlatformError`
(Code/Message) и обрабатываются как терминальный FAILED.

**Лимиты** (источник истины — OUTGOING-записи аудита, переживают рестарт):

| Лимит | Реализация |
|---|---|
| ≤ 1 запроса / 5 с суммарно на все исходящие запросы | глобальный шлюз `poll_gate_delay`, задача ждёт в очереди |
| ≤ 5 GetBindPartnerStatus / час на заявку | скользящее окно 3600 с + интервал ≥ 720 с (`status_cycle_delay`) |
| ретраи | до 3 после первой попытки, backoff 1→2→4 с, каждая отправка считается в лимитах |

**Аудит:** OUTGOING пишется до отправки (сетевой сбой тоже остаётся в логе),
INCOMING — после ответа, включая SOAP Fault (HTTP 500), не-200 и ошибки
парсинга. Хранится полный raw XML.

**Ошибки:** таймаут 30 с; сетевые/5xx/Fault — retryable; 4xx — терминально;
`ProcessingStatus=FAILED` и `SmzPlatformError` — терминально сразу.

**Переход на PostgreSQL:** SQL совместим (ON CONFLICT, частичные индексы,
без RETURNING); меняется драйвер (asyncpg) и диалектные мелочи в `db.py`/
миграциях, репозитории и бизнес-логика — нет.

## История обмена по пользователю (пример SQL)

```sql
SELECT a.id, a.created_at, a.direction, a.method_name, a.business_method,
       a.http_status, a.soap_status, a.error_text, a.payload
FROM soap_audit a
JOIN users u ON u.id = a.related_user_id
WHERE u.inn = '770123456703' OR u.declared_inn = '770123456703'
ORDER BY a.id;
```

## Тесты

```bash
make test    # pytest -q, ожидаемо 18 passed
```

Покрыто: happy path (8 записей аудита, ИНН/права), PROCESSING-циклы и
интервалы статус-поллинга, 409 при активной заявке и после COMPLETED,
повторная привязка после FAILED, сетевой сбой + ретрай, SOAP Fault ×4 →
FAILED, ProcessingStatus=FAILED, SmzPlatformError, HTTP 4xx, TTL-дедлайн,
подмена подтверждённых прав исключена (пустой список от ФНС сохраняется
как есть), юнит-тесты лимитеров и дедупликации очереди, интервалы между
отправками двух параллельных пользователей, контрольные числа ИНН.
SOAP мокается `httpx.MockTransport`, тайминги ускорены через `Settings`.

Смоук против реального эмулятора: `make run` + `python scripts/smoke.py`.

## Оценка трудозатрат

Ориентировочно 12–14 часов.
