-- Схема БД для Telegram-бота записи (визаж-мастер). SQLite 3.35+.
-- Время везде хранится как unix-время в UTC (INTEGER), отображение — в tz мастера.
-- Выполнять из миграции 001_init.sql: PRAGMA-строки вынести в код инициализации.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------- Пользователи и согласия ----------

CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,
    tg_id       INTEGER NOT NULL UNIQUE,
    username    TEXT,
    first_name  TEXT,
    role        TEXT    NOT NULL DEFAULT 'client' CHECK (role IN ('client', 'master')),
    is_blocked  INTEGER NOT NULL DEFAULT 0,          -- бот получил 403 от Telegram
    created_at  INTEGER NOT NULL
);

-- Согласие на обработку ПДн / маркетинг / фото. Версия текста согласия — обязательна:
-- при изменении текста старое согласие не считается действительным.
CREATE TABLE IF NOT EXISTS consents (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT    NOT NULL CHECK (kind IN ('personal_data', 'marketing', 'photo')),
    version     TEXT    NOT NULL,
    accepted_at INTEGER NOT NULL,
    revoked_at  INTEGER,
    UNIQUE (user_id, kind, version)
);

-- ---------- Клиентская база (CRM) ----------

CREATE TABLE IF NOT EXISTS clients (
    id                INTEGER PRIMARY KEY,
    user_id           INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    name              TEXT,
    phone             TEXT,                          -- только после согласия personal_data
    skin_type         TEXT,                          -- сухая/жирная/комби/норма/чувствительная
    contraindications TEXT,                          -- аллергии, раздражения: текст клиента
    preferred_tags    TEXT,                          -- через запятую: "нюд, стрелки, без тона"
    source            TEXT,                          -- откуда узнал(а)
    notes             TEXT,                          -- приватные заметки мастера, клиенту не видны
    no_show_count     INTEGER NOT NULL DEFAULT 0,
    visits_count      INTEGER NOT NULL DEFAULT 0,
    first_visit_at    INTEGER,
    last_visit_at     INTEGER,
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clients_last_visit ON clients(last_visit_at);

-- ---------- Услуги и расписание ----------

CREATE TABLE IF NOT EXISTS services (
    id            INTEGER PRIMARY KEY,
    code          TEXT    NOT NULL UNIQUE,           -- для callback_data: "makeup_day"
    title         TEXT    NOT NULL,
    description   TEXT,
    duration_min  INTEGER NOT NULL CHECK (duration_min > 0),
    buffer_min    INTEGER NOT NULL DEFAULT 15,       -- уборка/перерыв между клиентами
    price_cents   INTEGER NOT NULL,                  -- в копейках, чтобы не ловить float
    deposit_cents INTEGER NOT NULL DEFAULT 0,        -- 0 = без предоплаты
    is_active     INTEGER NOT NULL DEFAULT 1,
    sort_order    INTEGER NOT NULL DEFAULT 0
);

-- Рабочие окна по дням недели: 0=Пн ... 6=Вс. Можно несколько окон в день.
CREATE TABLE IF NOT EXISTS working_hours (
    id        INTEGER PRIMARY KEY,
    weekday   INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1440),  -- минуты от полуночи
    end_min   INTEGER NOT NULL CHECK (end_min BETWEEN 1 AND 1440),
    is_active INTEGER NOT NULL DEFAULT 1,
    CHECK (end_min > start_min)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_working_hours_uniq
    ON working_hours(weekday, start_min, end_min) WHERE is_active = 1;

-- Отпуск, личные дела, больничный: брони в эти интервалы не создаются.
CREATE TABLE IF NOT EXISTS time_off (
    id         INTEGER PRIMARY KEY,
    starts_at  INTEGER NOT NULL,
    ends_at    INTEGER NOT NULL,
    reason     TEXT,
    CHECK (ends_at > starts_at)
);

CREATE INDEX IF NOT EXISTS idx_time_off_range ON time_off(starts_at, ends_at);

-- ---------- Брони ----------

CREATE TABLE IF NOT EXISTS bookings (
    id               INTEGER PRIMARY KEY,
    client_id        INTEGER NOT NULL REFERENCES clients(id),
    service_id       INTEGER NOT NULL REFERENCES services(id),
    starts_at        INTEGER NOT NULL,               -- UTC
    ends_at          INTEGER NOT NULL,               -- UTC, включает buffer
    status           TEXT    NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'confirmed', 'done', 'no_show',
                                       'cancelled_by_client', 'cancelled_by_master',
                                       'expired')),
    price_cents      INTEGER NOT NULL,
    payment_method   TEXT    NOT NULL DEFAULT 'cash'
                     CHECK (payment_method IN ('cash', 'transfer')),
    deposit_cents    INTEGER NOT NULL DEFAULT 0,      -- размер предоплаты в копейках
    deposit_status   TEXT    NOT NULL DEFAULT 'none'
                     CHECK (deposit_status IN ('none', 'awaiting', 'paid', 'refunded', 'waived')),
    deposit_penalty  INTEGER NOT NULL DEFAULT 0,      -- 1: предоплата удержана как штраф
    deposit_refund_pending INTEGER NOT NULL DEFAULT 0,        -- 1: нужно вернуть клиенту
    deposit_refund_awaiting_proof INTEGER NOT NULL DEFAULT 0, -- 1: мастер нажал «Я вернул», ждём чек
    deposit_refund_confirmed INTEGER NOT NULL DEFAULT 0,      -- 1: клиент подтвердил получение
    comment          TEXT,                           -- пожелания клиента
    rescheduled_from INTEGER REFERENCES bookings(id),
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL,
    confirmed_at     INTEGER,
    cancelled_at     INTEGER,
    cancel_reason    TEXT,
    CHECK (ends_at > starts_at)
);

-- Защита от двойного бронирования одного и того же старта (гонки).
-- Пересечения по длительности проверяются в транзакции, см. services/slots.py.
CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_active_slot
    ON bookings(starts_at) WHERE status IN ('pending', 'confirmed');

CREATE INDEX IF NOT EXISTS idx_bookings_range ON bookings(starts_at, ends_at);
CREATE INDEX IF NOT EXISTS idx_bookings_client ON bookings(client_id, starts_at DESC);

-- ---------- Запросы на перенос ----------
-- Клиент просит другое время: запись не меняется, пока мастер не подтвердит.

CREATE TABLE IF NOT EXISTS move_requests (
    id            INTEGER PRIMARY KEY,
    booking_id    INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    new_starts_at INTEGER NOT NULL,
    new_ends_at   INTEGER NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'approved', 'declined', 'cancelled')),
    created_at    INTEGER NOT NULL,
    decided_at    INTEGER,
    decided_by    INTEGER,
    CHECK (new_ends_at > new_starts_at)
);

CREATE INDEX IF NOT EXISTS idx_move_requests_booking
    ON move_requests(booking_id, status);

-- ---------- Напоминания ----------

CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    kind       TEXT    NOT NULL CHECK (kind IN ('d1', 'h2', 'review', 'repeat')),
    fire_at    INTEGER NOT NULL,                      -- UTC
    sent_at    INTEGER,
    cancelled  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (booking_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_reminders_pending ON reminders(fire_at) WHERE sent_at IS NULL;

-- ---------- Визиты, отзывы, оплаты ----------

CREATE TABLE IF NOT EXISTS visits (
    id           INTEGER PRIMARY KEY,
    booking_id   INTEGER NOT NULL UNIQUE REFERENCES bookings(id),
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    completed_at INTEGER NOT NULL,
    amount_cents INTEGER,
    notes        TEXT,
    photo_before TEXT,                                -- file_id из Telegram, не сам файл
    photo_after  TEXT,
    photos_public INTEGER NOT NULL DEFAULT 0,         -- 1: показывать в «Работах» (нужно согласие photo)
    is_first     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reviews (
    id         INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL UNIQUE REFERENCES bookings(id),
    client_id  INTEGER NOT NULL REFERENCES clients(id),
    rating     INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    text       TEXT,
    approved   INTEGER NOT NULL DEFAULT 0,            -- мастер одобрил публикацию
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY,
    booking_id   INTEGER NOT NULL REFERENCES bookings(id),
    amount_cents INTEGER NOT NULL,
    method       TEXT    NOT NULL DEFAULT 'manual'
                 CHECK (method IN ('manual', 'sbp', 'telegram_payments', 'cash')),
    status       TEXT    NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'paid', 'refunded', 'failed')),
    paid_at      INTEGER,
    note         TEXT,
    created_at   INTEGER NOT NULL
);

-- ---------- Настройки и лог событий ----------

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Ключи settings (значения по умолчанию):
--   auto_confirm       = 1        -- 1: бронь сразу confirmed, 0: ждёт подтверждения
--   cancel_hours       = 12       -- за сколько часов клиент может отменить сам
--   slot_step_min      = 30
--   horizon_days       = 28       -- на сколько дней вперёд показываем слоты
--   min_lead_min       = 120      -- насколько раньше «сейчас» нельзя записаться
--   pending_ttl_min    = 360      -- сколько ждёт pending до автоотмены (если auto_confirm=0)
--   max_bookings_day   = 0        -- 0 = без лимита
--   consent_version    = 2026-12-08
-- Таймзона, имя мастера и адрес живут в .env (BOT_* переменные), а не в этой таблице.

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER REFERENCES users(id),
    name       TEXT    NOT NULL,                      -- booking_created, booking_cancelled, ...
    payload    TEXT,                                  -- JSON
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_name_time ON events(name, created_at);

-- ---------- Мастера ----------
-- Кто видит заявки. Первый мастер задаётся в .env (MASTER_TG_ID) — его нельзя
-- убрать из бота, только правкой файла. Остальных добавляют из панели мастера.

CREATE TABLE IF NOT EXISTS masters (
    tg_id    INTEGER PRIMARY KEY,
    title    TEXT,                                     -- имя, как его видит владелец в списке
    added_by INTEGER,                                  -- кто добавил
    added_at INTEGER NOT NULL
);

-- Мастера из .env, которых владелец убрал прямо в боте: файл не трогаем,
-- просто временно не считаем их мастерами (можно вернуть кнопкой).
CREATE TABLE IF NOT EXISTS master_blocks (
    tg_id      INTEGER PRIMARY KEY,
    blocked_by INTEGER,
    blocked_at INTEGER NOT NULL
);
