from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery

from .. import access, repo, runtime, texts
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import booking as booking_service
from ..services import notify
from ..services.booking import BookingDenied, SlotTaken
from ..timeutil import fmt_day, money, now_ts
from ..ui import show
from ..views import fmt_when, master_card, move_request_card
from .booking import _show_days

router = Router(name="my")


class Move(StatesGroup):
    day = State()
    slot = State()


@router.callback_query(F.data == "menu:my")
async def my_bookings(cb: CallbackQuery, db: Database, tz: ZoneInfo) -> None:
    client = await repo.get_client_by_tg(db, cb.from_user.id)
    if client is None:
        await show(cb, texts.MY_BOOKINGS_EMPTY, kb.back_menu())
        return
    bookings = await repo.client_bookings(db, client.id, limit=15)
    stats = await repo.client_stats(db, client.id)
    moment = now_ts()
    upcoming = [b for b in bookings if b.is_active and b.starts_at >= moment]
    recent = [b for b in bookings if b.starts_at < moment][:3]
    shown = upcoming + recent
    from ..views import my_bookings_text

    await show(
        cb,
        my_bookings_text(shown, tz, stats),
        kb.my_bookings_kb(upcoming, tz) if upcoming else kb.back_menu(),
    )


@router.callback_query(F.data.startswith("cl:cancel:"))
async def cancel_action(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Один обработчик на оба шага: вопрос и подтверждение.

    Держать их в разных фильтрах опасно: "cl:cancel:yes:5" тоже начинается с "cl:cancel:",
    и тогда кнопка «Да» бесконечно переспрашивает.
    """
    parts = cb.data.split(":")
    booking_id = int(parts[-1])
    if len(parts) == 4 and parts[2] == "yes":
        await _cancel_confirmed(cb, booking_id, db, cfg, tz)
    else:
        await _cancel_ask(cb, booking_id, db, tz)


async def _cancel_ask(cb: CallbackQuery, booking_id: int, db: Database, tz: ZoneInfo) -> None:
    booking = await repo.get_booking_for_client(db, booking_id, cb.from_user.id)
    if booking is None:
        await show(cb, texts.NOTHING_TO_CANCEL, kb.back_menu())
        return
    if not booking.is_active:
        await show(cb, texts.ALREADY_CANCELLED, kb.back_menu())
        return

    rt = await runtime.load(db)
    now = now_ts()
    # Сравниваем «сейчас» со временем самого визита (unix-время, часовой пояс уже учтён).
    late = booking_service.is_late_cancel(
        starts_at=booking.starts_at, now=now, cancel_hours=rt.cancel_hours
    )
    hours_left = max(0, booking_service.seconds_before_start(booking.starts_at, now) // 3600)
    amount = money(booking.deposit_cents) if booking.deposit_cents else ""

    if late:
        template = (
            texts.CANCEL_LATE_WARNING_PREPAY
            if booking.deposit_penalty == 0 and booking.deposit_status == "paid"
            else texts.CANCEL_LATE_WARNING_PLAIN
        )
        await show(
            cb,
            template.format(
                cancel_hours=rt.cancel_hours, hours=hours_left, amount=amount
            ),
            kb.cancel_late_kb(booking.id),
        )
        return

    text = texts.CANCEL_CONFIRM.format(
        service=booking.service_title,
        when=fmt_day(_day(booking.starts_at, tz)),
    )
    if booking.deposit_status == "paid" and booking.deposit_cents:
        text += texts.CANCEL_CONFIRM_REFUND.format(amount=amount)
    await show(cb, text, kb.cancel_confirm_kb(booking.id))


async def _cancel_confirmed(
    cb: CallbackQuery, booking_id: int, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    booking = await repo.get_booking_for_client(db, booking_id, cb.from_user.id)
    if booking is None:
        await show(cb, texts.NOTHING_TO_CANCEL, kb.back_menu())
        return
    rt = await runtime.load(db)
    try:
        cancelled = await booking_service.cancel_booking(
            db, booking_id=booking.id, by="client", reason="client_request", cancel_hours=rt.cancel_hours
        )
    except BookingDenied:
        await show(cb, texts.ALREADY_CANCELLED, kb.back_menu())
        return
    text = texts.CANCELLED_OK
    if cancelled.deposit_refund_pending:
        text += texts.CANCELLED_DEPOSIT_REFUND
    elif cancelled.deposit_penalty:
        text += texts.CANCELLED_DEPOSIT_PENALTY
    await show(cb, text, kb.back_menu())
    await notify.broadcast(
        cb.bot,
        await access.master_ids(db, cfg),
        master_card(cancelled, tz, texts.TITLE_CLIENT_CANCELLED),
        reply_markup=kb.refund_kb(cancelled.id) if cancelled.deposit_refund_pending else None,
    )


# ---------- возврат предоплаты: подтверждение клиента (необязательное) ----------

@router.callback_query(F.data.startswith("dp:ack:"))
async def refund_ack(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    """Клиент подтверждает получение возврата.

    Возврат к этому моменту уже закрыт мастером: кнопка лишь отмечает, что деньги дошли.
    """
    booking = await repo.get_booking_for_client(db, int(cb.data.split(":")[-1]), cb.from_user.id)
    if booking is None:
        await cb.answer(texts.NO_ACCESS, show_alert=True)
        return
    if booking.deposit_status != "refunded":
        await cb.answer(texts.ALERT_REFUND_CLOSED, show_alert=True)
        return

    await repo.set_deposit(db, booking.id, refund_confirmed=1)
    await cb.answer(texts.REFUND_ACK_CLIENT)
    if cb.message is not None:
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001 — сообщение могло устареть
            pass
    await notify.broadcast(
        cb.bot,
        await access.master_ids(db, cfg),
        texts.REFUND_ACK_MASTER.format(amount=money(booking.deposit_cents)),
    )


# ---------- перенос ----------

@router.callback_query(F.data.startswith("cl:move:"))
async def move_start(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    booking = await repo.get_booking_for_client(db, int(cb.data.split(":")[-1]), cb.from_user.id)
    if booking is None or not booking.is_active:
        await show(cb, texts.NOTHING_TO_CANCEL, kb.back_menu())
        return
    service = await repo.get_service(db, booking.service_id)
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    await state.update_data(move_id=booking.id, service_id=service.id, offset=0)
    await state.set_state(Move.day)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=0)


@router.callback_query(Move.day, F.data.startswith("days:"))
async def move_page(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    offset = int(cb.data.split(":", 1)[1])
    await state.update_data(offset=offset)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=offset)


@router.callback_query(Move.day, F.data.startswith("day:"))
async def move_pick_day(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    day = date.fromisoformat(cb.data.split(":", 1)[1])
    rt = await runtime.load(db)
    slots = await booking_service.slots_for_day(
        db, tz=tz, service=service, day=day, step_min=rt.step_min, min_lead_min=rt.lead_min
    )
    if not slots:
        await _show_days(cb, db, rt, tz, service, offset=data.get("offset", 0))
        return
    await state.update_data(day=day.isoformat())
    await state.set_state(Move.slot)
    await show(
        cb,
        texts.MOVE_PICK_TIME.format(
            service=service.title,
            duration=service.duration_min,
            day=fmt_day(day),
        ),
        kb.slots_kb(slots, tz, prefix="mslot"),
    )


@router.callback_query(Move.slot, F.data == "back:days")
async def move_back(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    await state.set_state(Move.day)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=data.get("offset", 0))


@router.callback_query(Move.slot, F.data.startswith("mslot:"))
async def move_confirm(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    data = await state.get_data()
    booking = await repo.get_booking_for_client(db, data.get("move_id", 0), cb.from_user.id)
    service = await repo.get_service(db, data.get("service_id", 0))
    if booking is None or service is None:
        await state.clear()
        await show(cb, texts.NOTHING_TO_CANCEL, kb.back_menu())
        return
    starts_at = int(cb.data.split(":", 1)[1])
    try:
        request_id = await booking_service.request_move(
            db, booking=booking, new_start=starts_at, service=service
        )
    except SlotTaken:
        day = date.fromisoformat(data["day"])
        rt = await runtime.load(db)
        slots = await booking_service.slots_for_day(
            db, tz=tz, service=service, day=day, step_min=rt.step_min, min_lead_min=rt.lead_min
        )
        await show(cb, texts.MOVE_TAKEN, kb.slots_kb(slots, tz, prefix="mslot"))
        return
    except BookingDenied as exc:
        await state.clear()
        await show(cb, str(exc), kb.back_menu())
        return

    await state.clear()
    await show(
        cb,
        texts.MOVE_REQUESTED.format(
            when=fmt_when(starts_at, booking.duration_min, tz),
            old=fmt_when(booking.starts_at, booking.duration_min, tz),
        ),
        kb.back_menu(),
    )
    # Мастеру — карточка с просьбой и кнопками решения.
    await notify.broadcast(
        cb.bot,
        await access.master_ids(db, cfg),
        move_request_card(booking, starts_at, tz),
        reply_markup=kb.move_request_kb(request_id),
    )


def _day(ts: int, tz: ZoneInfo) -> date:
    from ..timeutil import ts_to_dt

    return ts_to_dt(ts, tz).date()
