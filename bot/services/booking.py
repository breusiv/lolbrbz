from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from .. import repo
from ..db.session import Database
from ..repo import Booking, Service
from ..timeutil import day_start_ts, now_ts, today
from .slots import Interval, generate_slots, is_slot_free, slot_span

DAY = 86400


class SlotTaken(Exception):
    """Слот заняли между показом и подтверждением."""


class BookingDenied(Exception):
    """Действие запрещено правилами (поздняя отмена, чужая бронь и т.п.)."""


def reminder_times(starts_at: int, now: int) -> dict[str, int]:
    """Когда напоминать. Прошедшие моменты не планируем."""
    planned: dict[str, int] = {}
    for kind, offset in (("d1", DAY), ("h2", 2 * 3600)):
        fire_at = starts_at - offset
        if fire_at > now + 600:
            planned[kind] = fire_at
    return planned


async def availability(
    db: Database,
    *,
    tz: ZoneInfo,
    service: Service,
    days: int,
    step_min: int,
    min_lead_min: int,
    now: int | None = None,
) -> dict[date, list[int]]:
    """Свободные старты по дням начиная с сегодня, на `days` дней вперёд."""
    now = now if now is not None else now_ts()
    first = today(tz)
    result: dict[date, list[int]] = {}
    windows = await repo.list_windows(db)
    horizon_end = day_start_ts(first + timedelta(days=days), tz)
    busy = await repo.busy_intervals(db, now, horizon_end)
    not_before = now + min_lead_min * 60
    for offset in range(days):
        day = first + timedelta(days=offset)
        day_windows = windows.get(day.weekday(), [])
        slots = generate_slots(
            day=day,
            tz=tz,
            windows=day_windows,
            busy=busy,
            duration_min=service.duration_min,
            buffer_min=service.buffer_min,
            step_min=step_min,
            not_before=not_before,
        )
        result[day] = slots
    return result


async def slots_for_day(
    db: Database,
    *,
    tz: ZoneInfo,
    service: Service,
    day: date,
    step_min: int,
    min_lead_min: int,
    now: int | None = None,
) -> list[int]:
    now = now if now is not None else now_ts()
    windows = await repo.list_windows(db)
    day_start = day_start_ts(day, tz)
    busy = await repo.busy_intervals(db, day_start, day_start + DAY)
    return generate_slots(
        day=day,
        tz=tz,
        windows=windows.get(day.weekday(), []),
        busy=busy,
        duration_min=service.duration_min,
        buffer_min=service.buffer_min,
        step_min=step_min,
        not_before=now + min_lead_min * 60,
    )


async def create_booking(
    db: Database,
    *,
    tg_id: int,
    username: str | None,
    first_name: str | None,
    name: str,
    phone: str | None,
    service: Service,
    starts_at: int,
    comment: str | None,
    requires_approval: bool,
    payment_method: str = "cash",
    deposit_cents: int = 0,
    deposit_status: str = "none",
) -> Booking:
    """Создаёт бронь в одной транзакции. Гонку ловит повторная проверка занятости."""
    span = slot_span(service.duration_min, service.buffer_min)
    ends_at = starts_at + span
    now = now_ts()
    if starts_at <= now:
        raise BookingDenied("Это время уже прошло")

    async with db.transaction() as tx:
        busy = await repo.busy_intervals(tx, starts_at, ends_at)
        if not is_slot_free(
            start=starts_at,
            duration_min=service.duration_min,
            buffer_min=service.buffer_min,
            busy=busy,
            not_before=now,
        ):
            raise SlotTaken()

        user_id = await repo.upsert_user(tx, tg_id, username, first_name)
        # UPSERT по telegram_id: запись всегда обновляет имя и телефон клиента.
        client_id = await repo.upsert_client(
            tx,
            tg_id=tg_id,
            username=username,
            first_name=first_name,
            name=name,
            phone=phone,
        )

        status = "confirmed" if not requires_approval else "pending"
        booking_id = await repo.create_booking_row(
            tx,
            client_id=client_id,
            service_id=service.id,
            starts_at=starts_at,
            ends_at=ends_at,
            status=status,
            price_cents=service.price_cents,
            comment=comment,
            payment_method=payment_method,
            deposit_cents=deposit_cents,
            deposit_status=deposit_status,
        )
        await repo.plan_reminders(tx, booking_id, starts_at, reminder_times(starts_at, now))
        await repo.log_event(
            tx, user_id, "booking_created", {"booking_id": booking_id, "starts_at": starts_at}
        )

    booking = await repo.get_booking(db, booking_id)
    assert booking is not None
    return booking


def seconds_before_start(starts_at: int, now: int) -> int:
    """Сколько секунд осталось до визита (может быть отрицательным, если время прошло)."""
    return starts_at - now


def is_late_cancel(*, starts_at: int, now: int, cancel_hours: int) -> bool:
    """Поздняя отмена: до визита МЕНЬШЕ cancel_hours.

    Сравниваем два момента времени (unix-время в UTC), поэтому часовой пояс
    на результат не влияет: он уже учтён при сохранении starts_at.
    Ровно на границе (12 ч ровно) считаем бесплатной — в пользу клиента.
    """
    return seconds_before_start(starts_at, now) < cancel_hours * 3600


async def cancel_booking(
    db: Database,
    *,
    booking_id: int,
    by: str,
    reason: str | None = None,
    cancel_hours: int,
    now: int | None = None,
) -> Booking:
    now = now if now is not None else now_ts()
    booking = await repo.get_booking(db, booking_id)
    if booking is None:
        raise BookingDenied("Запись не найдена")
    if not booking.is_active:
        raise BookingDenied("Запись уже неактивна")

    # Поздняя отмена не запрещена, но предоплата остаётся у мастера как штраф.
    # Всё считается от времени САМОГО ВИЗИТА, а не от момента создания записи.
    late = is_late_cancel(starts_at=booking.starts_at, now=now, cancel_hours=cancel_hours)
    deposit_kept = late and booking.deposit_status == "paid"

    async with db.transaction() as tx:
        await repo.set_booking_status(
            tx,
            booking_id,
            "cancelled_by_client" if by == "client" else "cancelled_by_master",
            cancelled_at=now,
            cancel_reason=reason,
        )
        if booking.deposit_cents:
            if deposit_kept:
                await repo.set_deposit(tx, booking_id, penalty=1)
            elif booking.deposit_status == "paid":
                # Деньги у мастера: возврат закрывает он сам — с чеком клиенту.
                await repo.set_deposit(tx, booking_id, refund_pending=1)
            elif booking.deposit_status == "awaiting":
                # Оплату так и не подтвердили — возвращать нечего.
                await repo.set_deposit(tx, booking_id, status="none")
        await repo.cancel_reminders(tx, booking_id)
        await repo.log_event(
            tx,
            None,
            "booking_cancelled",
            {
                "booking_id": booking_id,
                "by": by,
                "reason": reason,
                "deposit_kept": deposit_kept,
            },
        )
    updated = await repo.get_booking(db, booking_id)
    assert updated is not None
    return updated


async def request_move(
    db: Database,
    *,
    booking: Booking,
    new_start: int,
    service: Service,
    now: int | None = None,
) -> int:
    """Клиент просит другое время. Запись пока не меняется — ждём решения мастера.

    Возвращает id запроса. Если слот уже занят — SlotTaken, старое время остаётся.
    """
    now = now if now is not None else now_ts()
    span = slot_span(service.duration_min, service.buffer_min)
    new_end = new_start + span
    if new_start <= now:
        raise BookingDenied("Это время уже прошло")
    if not booking.is_active:
        raise BookingDenied("Запись уже неактивна")

    async with db.transaction() as tx:
        if await repo.has_conflict(tx, booking_id=booking.id, starts_at=new_start, ends_at=new_end):
            raise SlotTaken()
        request_id = await repo.create_move_request(
            tx, booking_id=booking.id, new_starts_at=new_start, new_ends_at=new_end
        )
        await repo.log_event(
            tx,
            None,
            "move_requested",
            {"booking_id": booking.id, "request_id": request_id, "starts_at": new_start},
        )
    return request_id


async def approve_move(
    db: Database, *, request_id: int, decided_by: int | None = None, now: int | None = None
) -> tuple[Booking, int]:
    """Мастер подтвердил перенос: время записи обновляется, напоминания пересоздаются."""
    now = now if now is not None else now_ts()
    request = await repo.get_move_request(db, request_id)
    if request is None or request["status"] != "pending":
        raise BookingDenied("Запрос уже обработан")
    booking = await repo.get_booking(db, request["booking_id"])
    if booking is None or not booking.is_active:
        raise BookingDenied("Запись уже неактивна")

    new_start = int(request["new_starts_at"])
    new_end = int(request["new_ends_at"])
    if new_start <= now:
        raise BookingDenied("Это время уже прошло")

    async with db.transaction() as tx:
        if await repo.has_conflict(tx, booking_id=booking.id, starts_at=new_start, ends_at=new_end):
            raise SlotTaken()
        await repo.update_booking_time(tx, booking.id, new_start, new_end)
        await repo.cancel_reminders(tx, booking.id)
        await repo.plan_reminders(tx, booking.id, new_start, reminder_times(new_start, now))
        await repo.set_move_request_status(tx, request_id, "approved", decided_by=decided_by)
        await repo.log_event(
            tx, None, "move_approved", {"booking_id": booking.id, "request_id": request_id}
        )

    updated = await repo.get_booking(db, booking.id)
    assert updated is not None
    return updated, request_id


async def decline_move(
    db: Database, *, request_id: int, decided_by: int | None = None
) -> tuple[Booking, int]:
    """Мастер отказал: время остаётся прежним."""
    request = await repo.get_move_request(db, request_id)
    if request is None or request["status"] != "pending":
        raise BookingDenied("Запрос уже обработан")
    booking = await repo.get_booking(db, request["booking_id"])
    if booking is None:
        raise BookingDenied("Запись не найдена")

    async with db.transaction() as tx:
        await repo.set_move_request_status(tx, request_id, "declined", decided_by=decided_by)
        await repo.log_event(
            tx, None, "move_declined", {"booking_id": booking.id, "request_id": request_id}
        )
    return booking, request_id


async def mark_done(db: Database, *, booking_id: int) -> Booking:
    booking = await repo.get_booking(db, booking_id)
    if booking is None:
        raise BookingDenied("Запись не найдена")
    now = now_ts()
    repeat_weeks = await repo.get_setting_int(db, "repeat_weeks", 6)
    async with db.transaction() as tx:
        await repo.set_booking_status(tx, booking_id, "done")
        await repo.save_visit(tx, booking_id, booking.client_id, booking.starts_at, booking.price_cents)
        await repo.register_visit(tx, booking.client_id, booking.starts_at)
        await repo.cancel_reminders(tx, booking_id)
        # «Пора обновить»: после визита, через N недель. 0 — не планировать.
        repeat_at = booking.starts_at + repeat_weeks * 7 * DAY
        if repeat_weeks > 0 and repeat_at > now:
            await repo.plan_reminders(tx, booking_id, booking.starts_at, {"repeat": repeat_at})
        await repo.log_event(tx, None, "visit_done", {"booking_id": booking_id})
    updated = await repo.get_booking(db, booking_id)
    assert updated is not None
    return updated


async def mark_no_show(db: Database, *, booking_id: int) -> Booking:
    booking = await repo.get_booking(db, booking_id)
    if booking is None:
        raise BookingDenied("Запись не найдена")
    async with db.transaction() as tx:
        await repo.set_booking_status(tx, booking_id, "no_show")
        await repo.register_no_show(tx, booking.client_id)
        await repo.cancel_reminders(tx, booking_id)
        await repo.log_event(tx, None, "visit_no_show", {"booking_id": booking_id})
    updated = await repo.get_booking(db, booking_id)
    assert updated is not None
    return updated


async def client_can_cancel(booking: Booking, *, cancel_hours: int, now: int | None = None) -> bool:
    now = now if now is not None else now_ts()
    return booking.is_active and now <= booking.starts_at - cancel_hours * 3600


def busy_from_bookings(bookings: list[Booking]) -> list[Interval]:
    return [Interval(booking.starts_at, booking.ends_at) for booking in bookings]
