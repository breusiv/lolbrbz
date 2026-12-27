from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup

from .. import access, repo, runtime, texts, views
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import booking as booking_service
from ..services import notify, payments
from ..services.booking import BookingDenied, SlotTaken
from ..timeutil import fmt_day, fmt_ts, money
from ..ui import answer_with_inline, esc, normalize_phone, show

router = Router(name="booking")

PAGE_DAYS = 14

def phone_keyboard() -> ReplyKeyboardMarkup:
    """Собирается при каждом показе: правки PHONE_BUTTON подхватываются сразу."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=texts.PHONE_BUTTON, request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


class Book(StatesGroup):
    service = State()
    day = State()
    slot = State()
    name = State()
    phone = State()
    consent = State()
    comment = State()
    payment = State()
    prepay = State()
    confirm = State()


# ---------- выбор услуги, дня, времени ----------

@router.callback_query(F.data == "menu:book")
async def start_booking(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    services = await repo.list_services(db)
    if not services:
        await show(cb, texts.NO_SERVICES, kb.back_menu())
        return
    await state.set_state(Book.service)
    await show(cb, texts.PICK_SERVICE_HEADER, kb.services_kb(services))


@router.callback_query(Book.service, F.data.startswith("svc:"))
async def pick_service(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    service = await repo.get_service(db, int(cb.data.split(":", 1)[1]))
    if service is None:
        await show(cb, texts.SERVICE_NOT_FOUND, kb.back_menu())
        return
    await state.update_data(service_id=service.id, offset=0)
    await state.set_state(Book.day)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=0)


@router.callback_query(Book.day, F.data.startswith("days:"))
async def page_days(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    offset = int(cb.data.split(":", 1)[1])
    await state.update_data(offset=offset)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=offset)


@router.callback_query(Book.day, F.data.startswith("day:"))
async def pick_day(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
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
    await state.set_state(Book.slot)
    await show(
        cb,
        texts.PICK_TIME_HEADER.format(
            service=esc(service.title),
            duration=service.duration_min,
            day=fmt_day(day),
        ),
        kb.slots_kb(slots, tz, prefix="slot"),
    )


@router.callback_query(Book.slot, F.data == "back:days")
async def back_to_days(cb: CallbackQuery, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    await state.set_state(Book.day)
    rt = await runtime.load(db)
    await _show_days(cb, db, rt, tz, service, offset=data.get("offset", 0))


@router.callback_query(Book.slot, F.data.startswith("slot:"))
async def pick_slot(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    data = await state.get_data()
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None or not data.get("day"):
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return

    rt = await runtime.load(db)
    day = date.fromisoformat(data["day"])
    starts_at = int(cb.data.split(":", 1)[1])
    slots = await booking_service.slots_for_day(
        db, tz=tz, service=service, day=day, step_min=rt.step_min, min_lead_min=rt.lead_min
    )
    if starts_at not in slots:
        await show(cb, texts.MOVE_TAKEN, kb.slots_kb(slots, tz, prefix="slot"))
        return

    await state.update_data(slot_ts=starts_at)
    # Имя и телефон спрашиваем всегда: так клиент может поправить устаревшие данные,
    # а в базе не остаётся пустых или чужих значений.
    await state.set_state(Book.name)
    await show(cb, texts.ASK_NAME, kb.back_menu())


# ---------- контактные данные ----------

@router.message(Book.name)
async def enter_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not 2 <= len(name) <= 60:
        await message.answer(texts.ASK_NAME_RETRY)
        return
    await state.update_data(name=name)
    await state.set_state(Book.phone)
    await message.answer(texts.ASK_PHONE, reply_markup=phone_keyboard())


@router.message(Book.phone)
async def enter_phone(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    raw = message.contact.phone_number if message.contact else (message.text or "")
    phone = normalize_phone(raw)
    if phone is None:
        await message.answer(texts.PHONE_RETRY, reply_markup=phone_keyboard())
        return
    await state.update_data(phone=phone)

    rt = await runtime.load(db)
    user_id = await repo.get_user_id(db, message.from_user.id)
    has_personal = bool(user_id) and await repo.has_consent(
        db, user_id, repo.CONSENT_PERSONAL, rt.consent_version
    )
    if has_personal:
        # Согласие уже дано раньше — сразу к пожеланиям.
        await state.set_state(Book.comment)
        await answer_with_inline(message, texts.ASK_COMMENT, kb.comment_kb())
    else:
        await state.set_state(Book.consent)
        await answer_with_inline(message, texts.CONSENT.format(master=cfg.master_name), kb.consent_kb())


async def _grant_consent(db: Database, user) -> None:
    """Пишет согласие. Заодно заводит пользователя, если его ещё нет в базе."""
    rt = await runtime.load(db)
    user_id = await repo.upsert_user(
        db, user.id, getattr(user, "username", None), getattr(user, "first_name", None)
    )
    await repo.add_consent(db, user_id, repo.CONSENT_PERSONAL, rt.consent_version)


@router.callback_query(Book.consent, F.data == "consent:yes")
async def accept_consent(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await _grant_consent(db, cb.from_user)
    await state.set_state(Book.comment)
    await show(cb, texts.ASK_COMMENT, kb.comment_kb())


@router.message(Book.consent, F.text)
async def accept_consent_text(message: Message, state: FSMContext, db: Database) -> None:
    """Кто-то набирает «да» руками вместо нажатия кнопки — это нормально, принимаем."""
    word = (message.text or "").strip().lower().rstrip(".!")
    if word not in texts.AGREE_WORDS:
        await message.answer(texts.CONSENT_REQUIRED, reply_markup=kb.consent_kb())
        return
    await _grant_consent(db, message.from_user)
    await state.set_state(Book.comment)
    await message.answer(texts.ASK_COMMENT, reply_markup=kb.comment_kb())


@router.message(Book.comment)
async def enter_comment(message: Message, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    await state.update_data(comment=(message.text or "").strip()[:300] or None)
    await state.set_state(Book.payment)
    await message.answer(texts.PAYMENT_ASK, reply_markup=kb.payment_kb())


@router.callback_query(Book.comment, F.data == "comment:skip")
async def skip_comment(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    await state.update_data(comment=None)
    await state.set_state(Book.payment)
    await show(cb, texts.PAYMENT_ASK, kb.payment_kb())


@router.callback_query(Book.payment, F.data.startswith("pay:"))
async def pick_payment(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    method = cb.data.split(":", 1)[1]
    if method not in texts.PAYMENT_LABELS:
        await show(cb, texts.UNKNOWN, kb.back_menu())
        return
    await state.update_data(payment=method)

    rt = await runtime.load(db)
    if cfg.prepay_cents > 0:
        # Сначала показываем реквизиты и правило, потом проверка записи.
        text = texts.PREPAY_ASK.format(
            amount=money(cfg.prepay_cents),
            bank=cfg.prepay_bank or texts.ADDRESS_FALLBACK,
            phone=cfg.prepay_phone or texts.ADDRESS_FALLBACK,
            recipient=cfg.prepay_recipient or texts.ADDRESS_FALLBACK,
            rule=texts.PREPAY_RULE.format(cancel_hours=rt.cancel_hours),
        )
        if cfg.online_payments:
            text += texts.PREPAY_ONLINE_HINT
        await state.set_state(Book.prepay)
        await show(cb, text, kb.prepay_kb(online=cfg.online_payments))
        return

    text, markup = await _summary(db, cfg, tz, await state.get_data())
    await state.set_state(Book.confirm)
    await show(cb, text, markup)


@router.callback_query(Book.prepay, F.data == "prepay:done")
async def prepay_done(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    await state.update_data(prepay_paid=True, prepay_online=False)
    text, markup = await _summary(db, cfg, tz, await state.get_data())
    await state.set_state(Book.confirm)
    await show(cb, text, markup)
    assert cb.message is not None
    await cb.message.answer(texts.PREPAY_THANKS)


@router.callback_query(Book.prepay, F.data == "prepay:online")
async def prepay_online(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not cfg.online_payments:
        await cb.answer(texts.PAYMENT_UNAVAILABLE, show_alert=True)
        return
    # Оплата ещё не прошла: запись создастся со статусом «ждёт оплаты».
    await state.update_data(prepay_paid=True, prepay_online=True)
    text, markup = await _summary(db, cfg, tz, await state.get_data())
    await state.set_state(Book.confirm)
    await show(cb, text, markup)


# ---------- создание ----------

async def _create(db: Database, *, user, data: dict, cfg: Config, tz: ZoneInfo):
    """Создаёт бронь из данных FSM: (booking, None) либо (None, текст ошибки)."""
    service = await repo.get_service(db, data.get("service_id", 0))
    starts_at = data.get("slot_ts")
    if service is None or not starts_at:
        return None, texts.NO_DATA
    rt = await runtime.load(db)
    # Имя и телефон всегда вводятся в сценарии — берём именно их.
    name = data.get("name") or getattr(user, "first_name", None) or texts.DEFAULT_CLIENT_NAME
    phone = data.get("phone")
    try:
        created = await booking_service.create_booking(
            db,
            tg_id=user.id,
            username=getattr(user, "username", None),
            first_name=getattr(user, "first_name", None),
            name=name,
            phone=phone,
            payment_method=data.get("payment") or "cash",
            deposit_cents=cfg.prepay_cents,
            deposit_status="awaiting" if cfg.prepay_cents and data.get("prepay_paid") else "none",
            service=service,
            starts_at=starts_at,
            comment=data.get("comment"),
            requires_approval=not rt.auto_confirm,
        )
    except SlotTaken:
        return None, texts.MOVE_TAKEN
    except BookingDenied as exc:
        return None, str(exc)
    return created, None


async def _send_booked(
    bot,
    chat_id: int,
    created,
    cfg: Config,
    tz: ZoneInfo,
    masters: tuple[int, ...],
    *,
    offer_online: bool = False,
) -> None:
    if created.status == "pending":
        text = texts.PENDING_CLIENT.format(
            service=created.service_title,
            when=_when(created, tz),
            price=money(created.price_cents),
        )
        master_markup = kb.master_pending_kb(
            created.id, deposit_awaiting=created.deposit_status == "awaiting"
        )
        master_title = texts.TITLE_PENDING_NEW
    else:
        text = texts.BOOKED.format(
            service=created.service_title,
            when=_when(created, tz),
            price=money(created.price_cents),
            address=cfg.master_address or texts.ADDRESS_FALLBACK,
        )
        master_markup = kb.master_booking_kb(
            created.id, deposit_awaiting=created.deposit_status == "awaiting"
        )
        master_title = texts.TITLE_NEW_BOOKING

    if created.deposit_cents:
        note = (
            texts.PREPAY_ONLINE_PENDING
            if offer_online
            else texts.PREPAY_CLIENT_NOTE
        )
        text += note.format(amount=money(created.deposit_cents))

    await notify.send(
        bot,
        chat_id,
        text,
        reply_markup=kb.booking_actions_kb(created.id, offer_online=offer_online),
    )
    await notify.broadcast(
        bot,
        masters,
        master_card_text(created, tz, master_title),
        reply_markup=master_markup,
    )


@router.callback_query(Book.confirm, F.data == "book:confirm")
async def confirm_booking(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    data = await state.get_data()
    created, error = await _create(db, user=cb.from_user, data=data, cfg=cfg, tz=tz)
    if created is None:
        if error == texts.MOVE_TAKEN:
            await _show_slots_again(cb, db, tz, data)
            return
        await state.clear()
        await show(cb, error or texts.ERROR, kb.back_menu())
        return

    online = bool(data.get("prepay_online")) and cfg.online_payments
    await state.clear()
    await cb.answer(texts.ALERT_BOOKED)
    assert cb.message is not None
    await _send_booked(
        cb.bot,
        cb.message.chat.id,
        created,
        cfg,
        tz,
        await access.master_ids(db, cfg),
        offer_online=online,
    )
    if online and created.deposit_cents:
        sent = await payments.send_invoice(cb.bot, db, cfg, created, created.tg_id)
        if not sent:
            await notify.send(cb.bot, created.tg_id, texts.PAYMENT_ONLINE_FAILED)


@router.message(Book.confirm, F.text)
async def confirm_by_text(
    message: Message, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    """«да» вместо кнопки — записываем, «нет» — выходим."""
    word = (message.text or "").strip().lower().rstrip(".!")
    if word in texts.CANCEL_WORDS:
        await state.clear()
        await message.answer(texts.NOTHING_BOOKED, reply_markup=kb.main_menu())
        return
    if word not in texts.AGREE_WORDS:
        await message.answer(texts.CONFIRM_HINT, reply_markup=kb.confirm_kb())
        return

    data = await state.get_data()
    created, error = await _create(db, user=message.from_user, data=data, cfg=cfg, tz=tz)
    if created is None:
        await state.clear()
        await message.answer(error or texts.ERROR, reply_markup=kb.back_menu())
        return

    online = bool(data.get("prepay_online")) and cfg.online_payments
    await state.clear()
    await _send_booked(
        message.bot,
        message.chat.id,
        created,
        cfg,
        tz,
        await access.master_ids(db, cfg),
        offer_online=online,
    )
    if online and created.deposit_cents:
        sent = await payments.send_invoice(message.bot, db, cfg, created, created.tg_id)
        if not sent:
            await notify.send(message.bot, created.tg_id, texts.PAYMENT_ONLINE_FAILED)


# ---------- вспомогательное ----------

async def _show_slots_again(cb: CallbackQuery, db: Database, tz: ZoneInfo, data: dict) -> None:
    rt = await runtime.load(db)
    service = await repo.get_service(db, data.get("service_id", 0))
    if service is None or not data.get("day"):
        await show(cb, texts.MOVE_TAKEN, kb.back_menu())
        return
    slots = await booking_service.slots_for_day(
        db,
        tz=tz,
        service=service,
        day=date.fromisoformat(data["day"]),
        step_min=rt.step_min,
        min_lead_min=rt.lead_min,
    )
    await show(cb, texts.MOVE_TAKEN, kb.slots_kb(slots, tz, prefix="slot"))


def _when(booking, tz: ZoneInfo) -> str:
    from ..views import fmt_when

    return fmt_when(booking.starts_at, booking.duration_min, tz)


def master_card_text(booking, tz: ZoneInfo, title: str | None = None) -> str:
    from ..views import master_card

    return master_card(booking, tz, title or texts.TITLE_NEW_BOOKING)


async def _summary(db: Database, cfg: Config, tz: ZoneInfo, data: dict) -> tuple[str, object]:
    service = await repo.get_service(db, data.get("service_id", 0))
    starts_at = data.get("slot_ts")
    if service is None or not starts_at:
        return texts.DATA_LOST, kb.back_menu()
    rt = await runtime.load(db)
    deadline = fmt_ts(starts_at - rt.cancel_hours * 3600, tz)
    lines = [
        texts.SUMMARY_HEADER.strip(),
        texts.SUMMARY_SERVICE.format(
            service=esc(service.title), duration=service.duration_min
        ),
        texts.SUMMARY_WHEN.format(when=fmt_ts(starts_at, tz)),
        texts.SUMMARY_WHERE.format(address=esc(cfg.master_address or texts.ADDRESS_FALLBACK)),
        texts.SUMMARY_PRICE.format(price=money(service.price_cents)),
        texts.SUMMARY_PAYMENT.format(payment=views.payment_label(data.get("payment"))),
        texts.SUMMARY_CANCEL.format(deadline=deadline),
    ]
    if cfg.prepay_cents:
        template = (
            texts.SUMMARY_DEPOSIT_ONLINE
            if data.get("prepay_online")
            else texts.SUMMARY_DEPOSIT
        )
        lines.append(template.format(amount=money(cfg.prepay_cents)))
    comment = data.get("comment")
    if comment:
        lines.append(texts.SUMMARY_COMMENT.format(comment=esc(comment)))
    lines.append("")
    lines.append(texts.SUMMARY_ASK)
    return "\n".join(lines), kb.confirm_kb()


def days_page(
    availability: dict[date, list[int]], offset: int
) -> tuple[list[tuple[date, int]], int, bool]:
    """Кусок списка дней для экрана: ([(день, сколько окон)], следующий_offset, есть_ли_ещё)."""
    days = list(availability.items())
    chunk = days[offset : offset + PAGE_DAYS]
    page = [(day, len(slots)) for day, slots in chunk]
    next_offset = offset + PAGE_DAYS
    return page, next_offset, len(days) > next_offset


async def _show_days(
    cb: CallbackQuery, db: Database, rt: runtime.Runtime, tz: ZoneInfo, service, *, offset: int
) -> None:
    availability = await booking_service.availability(
        db,
        tz=tz,
        service=service,
        days=rt.horizon_days,
        step_min=rt.step_min,
        min_lead_min=rt.lead_min,
    )
    page, next_offset, has_more = days_page(availability, offset)
    text = texts.PICK_DAY_HEADER.format(
        service=esc(service.title),
        duration=service.duration_min,
        price=service.price_label,
    )
    await show(cb, text, kb.days_kb(page, offset=next_offset, has_more=has_more))
