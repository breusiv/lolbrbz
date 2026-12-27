from __future__ import annotations

import asyncio
import logging
from zoneinfo import ZoneInfo

from aiogram import Bot

from . import repo, texts
from .db.session import Database
from .keyboards import common as kb
from .services import notify
from .timeutil import fmt_hm, fmt_ts, now_ts, plural

log = logging.getLogger(__name__)

DAY = 86400
DEFAULT_REPEAT_WEEKS = 6


def _deadline_text(booking, tz: ZoneInfo, cancel_hours: int) -> str:
    return fmt_ts(booking.starts_at - cancel_hours * 3600, tz)


def reminder_text(
    kind: str,
    booking,
    tz: ZoneInfo,
    cancel_hours: int,
    address: str,
    *,
    weeks: int | None = None,
) -> str | None:
    if kind == "d1":
        return texts.REMIND_24.format(
            time=fmt_hm(booking.starts_at, tz),
            service=booking.service_title,
            deadline=_deadline_text(booking, tz, cancel_hours),
        )
    if kind == "h2":
        return texts.REMIND_2.format(time=fmt_hm(booking.starts_at, tz), address=address)
    if kind == "repeat":
        weeks = weeks or DEFAULT_REPEAT_WEEKS
        return texts.REPEAT_REMIND.format(
            weeks=weeks,
            weeks_word=plural(
                weeks, texts.REPEAT_WEEK_ONE, texts.REPEAT_WEEK_FEW, texts.REPEAT_WEEK_MANY
            ),
            service=booking.service_title,
        )
    return None


def _repeat_weeks(reminder, starts_at: int) -> int:
    """Сколько недель прошло по самой записи напоминания, а не по текущей настройке."""
    fire_at = int(reminder["fire_at"])
    return max(1, round((fire_at - starts_at) / (7 * DAY)))


async def process_due(db: Database, bot: Bot, *, tz: ZoneInfo, cancel_hours: int, address: str) -> int:
    """Отправляет созревшие напоминания. Возвращает количество обработанных."""
    sent = 0
    for reminder in await repo.due_reminders(db, now_ts()):
        booking = await repo.get_booking(db, reminder["booking_id"])
        if booking is None:
            await repo.mark_reminder_sent(db, reminder["id"])
            continue
        is_repeat = reminder["kind"] == "repeat"
        if is_repeat:
            if booking.status != "done":
                await repo.mark_reminder_sent(db, reminder["id"])
                continue
        elif not booking.is_active:
            await repo.mark_reminder_sent(db, reminder["id"])
            continue

        weeks = _repeat_weeks(reminder, booking.starts_at) if is_repeat else None
        text = reminder_text(
            reminder["kind"], booking, tz, cancel_hours, address, weeks=weeks
        )
        if text:
            kwargs = {"reply_markup": kb.repeat_kb()} if is_repeat else {}
            delivered = await notify.send(bot, booking.tg_id, text, **kwargs)
            if not delivered:
                log.info("reminder %s to %s not delivered", reminder["kind"], booking.tg_id)
        await repo.mark_reminder_sent(db, reminder["id"])
        sent += 1
    return sent


async def process_expired(db: Database, bot: Bot, *, ttl_min: int, horizon_days: int) -> int:
    """Снимает заявки, которые мастер так и не подтвердил, чтобы слот не висел вечно."""
    if ttl_min <= 0:
        return 0
    cutoff = now_ts() - ttl_min * 60
    rows = await db.fetchall(
        "SELECT id FROM bookings WHERE status = 'pending' AND created_at <= ?", (cutoff,)
    )
    expired = 0
    for row in rows:
        booking = await repo.get_booking(db, row["id"])
        if booking is None or booking.status != "pending":
            continue
        await repo.set_booking_status(
            db, booking.id, "expired", cancelled_at=now_ts(), cancel_reason="ttl"
        )
        await repo.cancel_reminders(db, booking.id)
        await notify.send(
            bot,
            booking.tg_id,
            texts.EXPIRED_CLIENT.format(days=horizon_days),
            reply_markup=kb.rebook_kb(),
        )
        expired += 1
    return expired


async def run_forever(
    db: Database,
    bot: Bot,
    *,
    tz: ZoneInfo,
    cancel_hours: int,
    address: str,
    pending_ttl_min: int = 360,
    horizon_days: int = 28,
    interval: int = 60,
) -> None:
    """Простой тикер вместо APScheduler: состояние живёт в БД, рестарт ничего не теряет."""
    while True:
        try:
            await process_due(db, bot, tz=tz, cancel_hours=cancel_hours, address=address)
            await process_expired(db, bot, ttl_min=pending_ttl_min, horizon_days=horizon_days)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — цикл не должен умирать из-за одной ошибки
            log.exception("reminder loop failed")
        await asyncio.sleep(interval)
