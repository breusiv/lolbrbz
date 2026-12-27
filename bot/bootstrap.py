from __future__ import annotations

from .db.session import Database

# Типовой прайс визажиста. Правится в БД или через /admin — код при этом не трогаем.
DEFAULT_SERVICES: list[tuple[str, str, int, int, int, str | None]] = [
    ("day_makeup", "Дневной макияж", 90, 15, 450_000, "Естественный образ на день, стойкие текстуры"),
    ("evening_makeup", "Вечерний макияж", 90, 15, 550_000, "Выразительные глаза, стойкость на весь вечер"),
    ("express", "Экспресс-макияж", 45, 10, 300_000, "Когда нужно быстро и по делу"),
    ("photo", "Макияж для фотосессии", 90, 15, 600_000, "Под свет и камеру, с учётом ракурсов"),
    ("wedding", "Свадебный макияж", 120, 15, 900_000, "Включает репетицию образа и стойкость на 12+ часов"),
    ("brows", "Брови: коррекция и окрашивание", 45, 10, 250_000, None),
    ("lesson", "Урок макияжа для себя", 120, 15, 700_000, "Разбираем вашу косметичку и собираем 2–3 образа"),
]

DEFAULT_WINDOWS = {0: (600, 1200), 1: (600, 1200), 2: (600, 1200), 3: (600, 1200), 4: (600, 1200), 5: (600, 1200)}

DEFAULT_SETTINGS: dict[str, str] = {
    # 0 — каждая заявка ждёт подтверждения мастера; 1 — записывать сразу
    "auto_confirm": "0",
    "cancel_hours": "12",
    "slot_step_min": "30",
    "horizon_days": "28",
    "min_lead_min": "120",
    "pending_ttl_min": "360",
    "max_bookings_day": "0",
    "repeat_weeks": "6",
    "consent_version": "2026-12-08",
}


async def seed(db: Database) -> None:
    """Идемпотентная инициализация: услуги, рабочие часы, настройки по умолчанию."""
    if not await db.scalar("SELECT COUNT(*) FROM services"):
        for order, (code, title, duration, buffer, price, description) in enumerate(DEFAULT_SERVICES):
            await db.execute(
                """INSERT INTO services(code, title, duration_min, buffer_min, price_cents, description, sort_order)
                        VALUES(?, ?, ?, ?, ?, ?, ?)""",
                (code, title, duration, buffer, price, description, order),
            )

    if not await db.scalar("SELECT COUNT(*) FROM working_hours"):
        for weekday, (start, end) in DEFAULT_WINDOWS.items():
            await db.execute(
                "INSERT INTO working_hours(weekday, start_min, end_min) VALUES(?, ?, ?)",
                (weekday, start, end),
            )

    for key, value in DEFAULT_SETTINGS.items():
        await db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value))
