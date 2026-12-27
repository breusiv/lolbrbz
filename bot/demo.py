"""Показать свободные окна без Telegram — быстрая проверка, что расписание считается верно.

Запуск: python -m bot.demo
"""
from __future__ import annotations

import asyncio
import sys

from . import bootstrap, repo, runtime
from .config import Config
from .db.session import Database
from .services import booking as svc
from .timeutil import fmt_day, fmt_hm, tz_of


async def main() -> None:
    # Консоль Windows по умолчанию в cp1251 — «₽» в ней не кодируется.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = Config.load()
    tz = tz_of(cfg.tz)
    db = Database(cfg.db_path)
    await db.connect()
    await bootstrap.seed(db)
    rt = await runtime.load(db)

    services = await repo.list_services(db)
    if not services:
        print("Нет услуг — база пустая.")
        return

    print(f"Услуги ({len(services)}):")
    for service in services:
        print(f"  #{service.id} {service.title} · {service.duration_min} мин · {service.price_label}")

    service = services[0]
    print(f"\nСвободные окна на «{service.title}» (7 дней):")
    availability = await svc.availability(
        db,
        tz=tz,
        service=service,
        days=7,
        step_min=rt.step_min,
        min_lead_min=rt.lead_min,
    )
    empty = True
    for day, slots in availability.items():
        if not slots:
            continue
        empty = False
        print(f"  {fmt_day(day)}: " + ", ".join(fmt_hm(slot, tz) for slot in slots))
    if empty:
        print("  — пусто. Проверьте рабочие часы: они лежат в таблице working_hours.")

    total = await db.scalar("SELECT COUNT(*) FROM bookings")
    print(f"\nЗаписей в базе: {total}")
    print(f"База: {db.path}")
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
