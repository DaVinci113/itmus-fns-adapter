CREATE TABLE IF NOT EXISTS users (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name             TEXT NOT NULL,
    phone                 TEXT NOT NULL,
    declared_inn          TEXT,                          -- ИНН, заявленный клиентом в REST
    inn                   TEXT,                          -- ИНН, подтверждённый ФНС (из SOAP)
    status                TEXT NOT NULL DEFAULT 'PENDING'
                          CHECK (status IN ('PENDING','IN_PROGRESS','COMPLETED','FAILED')),
    requested_permissions TEXT NOT NULL,                 -- JSON-массив
    confirmed_permissions TEXT,                          -- JSON-массив из SOAP
    message_id            TEXT,                          -- MessageId транспортной заявки на привязку
    application_id        TEXT,                          -- Id заявки из PostBindPartnerWithPhoneResponse
    status_message_id     TEXT,                          -- MessageId последнего статус-запроса
    error_text            TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    deadline_at           TEXT NOT NULL,                 -- created_at + TTL
    completed_at          TEXT,
    considered_at         TEXT                           -- дата рассмотрения заявки из SOAP
);

-- одна активная заявка на телефон (защита от дублей на уровне БД)
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_active_phone
    ON users(phone) WHERE status IN ('PENDING','IN_PROGRESS');
CREATE INDEX IF NOT EXISTS ix_users_inn          ON users(inn);
CREATE INDEX IF NOT EXISTS ix_users_declared_inn ON users(declared_inn);
CREATE INDEX IF NOT EXISTS ix_users_phone        ON users(phone);

CREATE TABLE IF NOT EXISTS soap_audit (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    direction          TEXT NOT NULL CHECK (direction IN ('OUTGOING','INCOMING')),
    method_name        TEXT NOT NULL,                    -- транспортная операция: SendMessageRequest / GetMessageRequest
    business_method    TEXT,                             -- вложенный бизнес-метод: PostBindPartnerWithPhoneRequest / GetBindPartnerStatusRequest / ...
    payload            TEXT NOT NULL,                    -- полный raw XML как есть
    related_user_id    INTEGER REFERENCES users(id),
    related_message_id TEXT,                             -- MessageId / Id заявки
    http_status        INTEGER,
    soap_status        TEXT,                             -- ProcessingStatus / Result / FAULT
    error_text         TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_user   ON soap_audit(related_user_id, id);
CREATE INDEX IF NOT EXISTS ix_audit_msg    ON soap_audit(related_message_id);
CREATE INDEX IF NOT EXISTS ix_audit_method ON soap_audit(direction, method_name, created_at);

CREATE TABLE IF NOT EXISTS soap_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    kind        TEXT NOT NULL CHECK (kind IN ('SEND_BIND','POLL_MESSAGE','SEND_STATUS','POLL_STATUS')),
    status      TEXT NOT NULL DEFAULT 'QUEUED'
                CHECK (status IN ('QUEUED','IN_FLIGHT','DONE','FAILED','CANCELLED')),
    dedup_key   TEXT NOT NULL,                           -- kind:user_id
    attempts    INTEGER NOT NULL DEFAULT 0,
    not_before  TEXT NOT NULL,                           -- раньше этого времени не отправлять (лимиты/backoff)
    last_error  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
-- не более одной активной задачи каждого типа на пользователя
CREATE UNIQUE INDEX IF NOT EXISTS ux_queue_active_dedup
    ON soap_queue(dedup_key) WHERE status IN ('QUEUED','IN_FLIGHT');
CREATE INDEX IF NOT EXISTS ix_queue_ready ON soap_queue(status, not_before);
