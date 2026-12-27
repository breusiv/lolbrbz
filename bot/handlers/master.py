from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove

from .. import access, repo, runtime, texts
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import booking as booking_service
from ..services import notify
from ..services.booking import BookingDenied, SlotTaken
from ..timeutil import day_start_ts, fmt_day, fmt_hm, money, now_ts, today, ts_to_dt
from ..ui import show
from ..views import (
    client_contact_text,
    clients_list_text,
    fmt_when,
    master_card,
    top_clients_text,
)

router = Router(name="master")

DAY = 86400
LIST_DAYS = 60  # на сколько дней вперёд показываем список записей
LIST_LIMIT = 20  # сколько кнопок выводим: экран должен оставаться читаемым
BROADCAST_LIMIT = 4000  # Telegram принимает до 4096 символов в одном сообщении


async def _guard(cb: CallbackQuery, cfg: Config, db: Database) -> bool:
    """Мастер — тот, кто в .env или в таблице masters (добавлен из панели)."""
    return await access.is_master(db, cfg, cb.from_user.id)


async def _deny(cb: CallbackQuery) -> None:
    await cb.answer(texts.NO_ACCESS, show_alert=True)


async def _panel(db: Database, cfg: Config, tg_id: int) -> tuple[str, object]:
    rt = await runtime.load(db)
    owner = access.is_owner(cfg, tg_id)
    is_master = await access.is_master(db, cfg, tg_id)

    if is_master:
        hint = texts.MASTER_HINT_MANUAL if not rt.auto_confirm else texts.MASTER_HINT_AUTO
        text = texts.MASTER_PANEL.format(hint=hint)
        if not owner:
            # У обычного мастера переключателя нет: режим задаёт владелец.
            text += texts.MASTER_PANEL_OWNER_NOTE
    else:
        text = texts.NO_ACCESS

    return text, kb.master_menu_kb(
        rt.auto_confirm, show_bookings=is_master, show_owner_tools=owner
    )


async def _deny_owner(cb: CallbackQuery) -> None:
    """Ответ на попытку управлять мастерами без прав владельца."""
    await cb.answer(texts.NO_ACCESS_OWNER, show_alert=True)


@router.message(Command("master"))
async def cmd_master(message: Message, db: Database, cfg: Config) -> None:
    if message.from_user is None or not await access.can_use_panel(db, cfg, message.from_user.id):
        await message.answer(texts.NO_ACCESS)
        return
    text, markup = await _panel(db, cfg, message.from_user.id)
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data == "menu:master")
async def cb_master(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not await access.can_use_panel(db, cfg, cb.from_user.id):
        await _deny(cb)
        return
    text, markup = await _panel(db, cfg, cb.from_user.id)
    await show(cb, text, markup)


@router.callback_query(F.data == "mk:toggle")
async def cb_toggle(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_SETTING, show_alert=True)
        return
    rt = await runtime.load(db)
    await repo.set_setting(db, "auto_confirm", "1" if not rt.auto_confirm else "0")
    text, markup = await _panel(db, cfg, cb.from_user.id)
    await show(cb, text, markup)


@router.callback_query(F.data == "mk:today")
async def cb_today(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    await cb.answer()
    start = day_start_ts(today(tz), tz)
    bookings = await repo.bookings_between(db, start, start + DAY)
    active = [booking for booking in bookings if booking.is_active]
    if not active:
        await show(cb, texts.MASTER_TODAY_EMPTY, kb.master_menu_kb((await runtime.load(db)).auto_confirm))
        return

    total = sum(booking.price_cents for booking in active if booking.status == "confirmed")
    lines = [texts.MASTER_TODAY_HEADER.format(day=fmt_day(today(tz)))]
    for booking in active:
        mark = texts.MASTER_TODAY_PENDING_MARK if booking.status == "pending" else ""
        lines.append(
            texts.MASTER_TODAY_LINE.format(
                time=fmt_hm(booking.starts_at, tz),
                name=booking.client_name or texts.CLIENT_NO_NAME,
                service=booking.service_title,
                price=money(booking.price_cents),
                mark=mark,
            )
        )
    lines.append(texts.MASTER_TODAY_TOTAL.format(count=len(active), sum=money(total)))
    await show(cb, "\n".join(lines), kb.master_menu_kb((await runtime.load(db)).auto_confirm))

    assert cb.message is not None
    for booking in active:
        awaiting = booking.deposit_status == "awaiting"
        markup = (
            kb.master_pending_kb(booking.id, deposit_awaiting=awaiting)
            if booking.status == "pending"
            else kb.master_booking_kb(booking.id, deposit_awaiting=awaiting)
        )
        await cb.message.answer(master_card(booking, tz), reply_markup=markup)


# ---------- все записи: отмена любой, не только сегодняшней ----------

@router.callback_query(F.data == "mk:all")
async def cb_all(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Список ближайших записей. Кнопка открывает карточку, а не отменяет сразу."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    await cb.answer()
    now = now_ts()
    bookings = await repo.bookings_between(db, now, now + LIST_DAYS * DAY)
    active = [booking for booking in bookings if booking.is_active]
    if not active:
        await show(cb, texts.MASTER_ALL_EMPTY, kb.master_menu_kb((await runtime.load(db)).auto_confirm))
        return

    shown = active[:LIST_LIMIT]
    text = texts.MASTER_ALL_HEADER
    if len(active) > len(shown):
        text += texts.MASTER_ALL_MORE.format(shown=len(shown), total=len(active))
    await show(cb, text, kb.master_list_kb(shown, tz))


@router.callback_query(F.data.startswith("mk:view:"))
async def cb_view(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None:
        await show(cb, texts.BOOKING_NOT_FOUND, kb.back_to_list())
        return
    await show(cb, master_card(booking, tz), _manage_kb(booking))


def _manage_kb(booking) -> object:
    """Кнопки карточки: у заявки — подтверждение, у активной записи — визит и отмена."""
    if booking.deposit_refund_pending:
        return kb.refund_kb(booking.id, with_back=True)
    awaiting = booking.deposit_status == "awaiting"
    if booking.status == "pending":
        return kb.master_pending_kb(booking.id, with_back=True, deposit_awaiting=awaiting)
    if booking.is_active:
        return kb.master_booking_kb(booking.id, with_back=True, deposit_awaiting=awaiting)
    return kb.back_to_list()


# ---------- мастера: кто ещё видит заявки ----------

class MasterAdd(StatesGroup):
    name = State()


async def _titles(db: Database) -> dict[int, str]:
    """Имена мастеров, которые владелец задал при добавлении."""
    return {
        int(row["tg_id"]): (row["title"] or "") for row in await repo.list_masters(db)
    }


@router.callback_query(F.data == "mk:masters")
async def cb_masters(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    await _show_masters(cb, db, cfg)


async def _show_masters(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    text, markup = await _masters_view(db, cfg)
    await show(cb, text, markup)


async def _send_masters_list(message: Message, db: Database, cfg: Config) -> None:
    text, markup = await _masters_view(db, cfg)
    await message.answer(text, reply_markup=markup)


async def _masters_view(db: Database, cfg: Config) -> tuple[str, object]:
    blocked = await repo.list_blocked_ids(db)
    masters = await access.master_ids(db, cfg)
    titles = await _titles(db)

    lines = [texts.MASTER_LIST_HEADER]
    entries: list[tuple[int, str, bool]] = []
    for tg_id in masters:
        name = titles.get(tg_id, "")
        label = name or str(tg_id)
        is_owner = access.is_owner(cfg, tg_id)
        if is_owner:
            template = texts.MASTER_LIST_LINE_OWNER_NAME if name else texts.MASTER_LIST_LINE_OWNER
            lines.append(
                template.format(name=name, tg_id=tg_id) if name else template.format(tg_id=tg_id)
            )
            entries.append((tg_id, label, False))
        elif access.is_env_master(cfg, tg_id):
            template = texts.MASTER_LIST_LINE_ENV_NAME if name else texts.MASTER_LIST_LINE_ENV
            lines.append(
                template.format(name=name, tg_id=tg_id) if name else template.format(tg_id=tg_id)
            )
            entries.append((tg_id, label, True))
        elif name:
            lines.append(texts.MASTER_LIST_LINE_NAME.format(name=name, tg_id=tg_id))
            entries.append((tg_id, label, True))
        else:
            lines.append(texts.MASTER_LIST_LINE.format(tg_id=tg_id))
            entries.append((tg_id, label, True))

    # Скрытые мастера: их не видно в списке выше, но вернуть можно.
    restorable = [tg_id for tg_id in blocked if not access.is_owner(cfg, tg_id)]
    for tg_id in restorable:
        name = titles.get(tg_id, "")
        template = texts.MASTER_LIST_BLOCKED_NAME if name else texts.MASTER_LIST_BLOCKED
        lines.append(
            template.format(name=name, tg_id=tg_id) if name else template.format(tg_id=tg_id)
        )

    if len(lines) == 1:
        lines.append(texts.MASTER_LIST_EMPTY)
    return "\n".join(lines), kb.masters_kb(entries, restorable)


@router.callback_query(F.data == "mk:master:add")
async def cb_master_add(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    await cb.answer()
    assert cb.message is not None
    await cb.message.answer(texts.MASTER_ADD_HINT, reply_markup=kb.pick_user_kb())


def _shared_name(shared) -> str:
    """Имя из Telegram: «Имя Фамилия», а если пусто — @username."""
    parts = [
        (getattr(shared, "first_name", None) or "").strip(),
        (getattr(shared, "last_name", None) or "").strip(),
    ]
    name = " ".join(part for part in parts if part).strip()
    if name:
        return name[:60]
    username = (getattr(shared, "username", None) or "").strip()
    return f"@{username}"[:60] if username else ""


@router.message(F.users_shared)
async def on_users_shared(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    """Владелец выбрал человека — спрашиваем имя, под которым его видно в списке."""
    if message.from_user is None or not access.is_owner(cfg, message.from_user.id):
        await message.answer(texts.NO_ACCESS_OWNER, reply_markup=ReplyKeyboardRemove())
        return

    users = list(message.users_shared.users)
    if not users:
        await message.answer(texts.MASTER_ADD_NOTHING, reply_markup=ReplyKeyboardRemove())
        return

    shared = users[0]
    tg_id = int(shared.user_id)
    known = set(await access.master_ids(db, cfg))
    if tg_id in known:
        await message.answer(
            texts.MASTER_ALREADY_MASTER.format(ids=tg_id), reply_markup=ReplyKeyboardRemove()
        )
        text, markup = await _panel(db, cfg, message.from_user.id)
        await message.answer(text, reply_markup=markup)
        return

    suggested = _shared_name(shared)
    await state.set_state(MasterAdd.name)
    await state.update_data(master_tg=tg_id, master_suggested=suggested)
    prompt = (
        texts.MASTER_ASK_NAME.format(sample=suggested)
        if suggested
        else texts.MASTER_ASK_NAME_PLAIN
    )
    await message.answer(prompt, reply_markup=kb.master_name_kb(suggested))


async def _save_master(
    bot, db: Database, cfg: Config, *, tg_id: int, name: str, added_by: int
) -> str:
    """Заводит мастера и пишет ему приветствие. Возвращает ответ владельцу."""
    await repo.add_master(db, tg_id, title=name, added_by=added_by)
    await repo.unblock_master(db, tg_id)
    delivered = await notify.send(bot, tg_id, texts.MASTER_GREETING)
    text = texts.MASTER_NAME_SAVED.format(name=name, tg_id=tg_id)
    if not delivered:
        text += texts.MASTER_GREETING_FAILED
    return text


@router.callback_query(F.data.startswith("mk:master:rename:"))
async def cb_master_rename(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    # Имя можно задать и владельцу: тогда в списке будет «Ксения», а не только ID.
    tg_id = int(cb.data.split(":")[-1])
    row = await repo.get_master(db, tg_id)
    current = (row["title"] or "").strip() if row else ""
    await state.set_state(MasterAdd.name)
    await state.update_data(master_tg=tg_id, master_rename=True, master_suggested=current)
    await cb.answer()
    assert cb.message is not None
    await cb.message.answer(
        texts.MASTER_RENAME_ASK.format(tg_id=tg_id), reply_markup=kb.master_name_kb(current)
    )


async def _apply_name(
    bot, db: Database, cfg: Config, state_data: dict, *, name: str, by: int
) -> str:
    """Сохраняет имя: для нового мастера — с приветствием, для существующего — просто переименование."""
    tg_id = int(state_data.get("master_tg", 0))
    if not tg_id:
        return texts.DATA_LOST
    if state_data.get("master_rename"):
        await repo.add_master(db, tg_id, title=name, added_by=by)
        return texts.MASTER_RENAMED.format(name=name, tg_id=tg_id)
    return await _save_master(bot, db, cfg, tg_id=tg_id, name=name, added_by=by)


@router.message(MasterAdd.name, F.text)
async def on_master_name(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    if message.from_user is None or not access.is_owner(cfg, message.from_user.id):
        await message.answer(texts.NO_ACCESS_OWNER)
        return
    name = (message.text or "").strip()
    if not 2 <= len(name) <= 60:
        await message.answer(texts.MASTER_NAME_RETRY)
        return

    data = await state.get_data()
    await state.clear()
    text = await _apply_name(
        message.bot, db, cfg, data, name=name, by=message.from_user.id
    )
    await message.answer(text)
    if data.get("master_rename"):
        await _send_masters_list(message, db, cfg)
        return
    panel_text, markup = await _panel(db, cfg, message.from_user.id)
    await message.answer(panel_text, reply_markup=markup)


@router.callback_query(F.data == "mk:master:name:keep")
async def cb_master_name_keep(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    """Оставить имя, которое Telegram подставил сам."""
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    data = await state.get_data()
    name = (data.get("master_suggested") or "").strip()
    await state.clear()
    if not name:
        await cb.answer()
        await show(cb, texts.DATA_LOST, kb.back_to_list())
        return

    await cb.answer()
    text = await _apply_name(cb.bot, db, cfg, data, name=name, by=cb.from_user.id)
    await show(cb, text, kb.back_to_list())


@router.callback_query(F.data == "mk:master:name:cancel")
async def cb_master_name_cancel(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    await state.clear()
    await cb.answer()
    await _show_masters(cb, db, cfg)


@router.callback_query(F.data.startswith("mk:master:ask:"))
async def cb_master_ask(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    """Спрашиваем подтверждение, прежде чем убирать доступ."""
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    tg_id = int(cb.data.split(":")[-1])
    if access.is_owner(cfg, tg_id):
        await cb.answer(texts.MASTER_REMOVE_ENV, show_alert=True)
        return
    await show(
        cb, texts.MASTER_REMOVE_CONFIRM.format(tg_id=tg_id), kb.master_remove_confirm_kb(tg_id)
    )


@router.callback_query(F.data.startswith("mk:master:del:"))
async def cb_master_remove(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    tg_id = int(cb.data.split(":")[-1])
    if access.is_owner(cfg, tg_id):
        await cb.answer(texts.MASTER_REMOVE_ENV, show_alert=True)
        return
    # Из базы — удаляем запись; из .env — скрываем, файл не трогаем (можно вернуть).
    await repo.remove_master(db, tg_id)
    if access.is_env_master(cfg, tg_id):
        await repo.block_master(db, tg_id, blocked_by=cb.from_user.id)
    # Сообщаем человеку, что доступа больше нет.
    reached = await notify.send(cb.bot, tg_id, texts.MASTER_BYE)
    await cb.answer(texts.MASTER_REMOVED_ALERT if reached else texts.MASTER_REMOVED_NO_REPLY)
    await _show_masters(cb, db, cfg)


@router.callback_query(F.data.startswith("mk:master:restore:"))
async def cb_master_restore(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await _deny_owner(cb)
        return
    tg_id = int(cb.data.split(":")[-1])
    await repo.unblock_master(db, tg_id)
    await cb.answer(texts.MASTER_RESTORED_ALERT)
    await _show_masters(cb, db, cfg)


# ---------- рассылка подписчикам ----------

class Broadcast(StatesGroup):
    text = State()


@router.callback_query(F.data == "mk:broadcast")
async def cb_broadcast(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    """Владелец пишет текст, бот показывает предпросмотр и отправляет после подтверждения."""
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_BROADCAST, show_alert=True)
        return
    rt = await runtime.load(db)
    subscribers = await repo.list_marketing_subscribers(db, rt.consent_version)
    if not subscribers:
        await state.clear()
        await show(cb, texts.BROADCAST_NO_SUBSCRIBERS, kb.back_menu())
        return
    await state.set_state(Broadcast.text)
    await state.update_data(broadcast_text=None)
    await show(
        cb,
        texts.BROADCAST_INTRO.format(count=len(subscribers)),
        kb.broadcast_cancel_kb(),
    )


@router.message(Broadcast.text, F.text)
async def on_broadcast_text(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    if message.from_user is None or not access.is_owner(cfg, message.from_user.id):
        await state.clear()
        await message.answer(texts.NO_ACCESS_BROADCAST, reply_markup=kb.back_menu())
        return
    raw = (message.text or "").strip()
    if not raw:
        await message.answer(texts.BROADCAST_EMPTY, reply_markup=kb.broadcast_cancel_kb())
        return
    if len(raw) > BROADCAST_LIMIT:
        await message.answer(
            texts.BROADCAST_TOO_LONG.format(limit=BROADCAST_LIMIT),
            reply_markup=kb.broadcast_cancel_kb(),
        )
        return
    rt = await runtime.load(db)
    subscribers = await repo.list_marketing_subscribers(db, rt.consent_version)
    if not subscribers:
        await state.clear()
        await message.answer(texts.BROADCAST_NO_SUBSCRIBERS, reply_markup=kb.back_menu())
        return
    await state.update_data(broadcast_text=raw)
    # Показываем ровно то, что получат подписчики: без разметки и без экранирования.
    await message.answer(raw, parse_mode=None)
    await message.answer(
        texts.BROADCAST_PREVIEW.format(count=len(subscribers)),
        reply_markup=kb.broadcast_preview_kb(len(subscribers)),
    )


@router.callback_query(F.data == "bc:send")
async def cb_broadcast_send(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config
) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_BROADCAST, show_alert=True)
        return
    data = await state.get_data()
    raw = (data.get("broadcast_text") or "").strip()
    if not raw:
        await state.clear()
        await show(cb, texts.DATA_LOST, kb.back_menu())
        return
    # Чистим состояние сразу: повторное нажатие «Отправить» не должно слать дважды.
    await state.clear()
    rt = await runtime.load(db)
    subscribers = await repo.list_marketing_subscribers(db, rt.consent_version)
    await cb.answer(texts.ALERT_BROADCAST_STARTED)
    delivered = await notify.broadcast(cb.bot, subscribers, raw, parse_mode=None)
    await repo.log_event(
        db,
        None,
        "broadcast",
        {"subscribers": len(subscribers), "delivered": delivered, "text": raw[:500]},
    )
    await show(
        cb,
        texts.BROADCAST_DONE.format(delivered=delivered, total=len(subscribers)),
        kb.master_menu_kb(rt.auto_confirm),
    )


@router.callback_query(F.data == "bc:cancel")
async def cb_broadcast_cancel(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config
) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_BROADCAST, show_alert=True)
        return
    await state.clear()
    text, markup = await _panel(db, cfg, cb.from_user.id)
    await show(cb, text, markup)


# ---------- запросы на перенос ----------

@router.callback_query(F.data.startswith("mv:ok:"))
async def cb_move_approve(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Мастер подтвердил перенос: время записи обновляется, клиент получает уведомление."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    request_id = int(cb.data.split(":")[-1])
    try:
        moved, _ = await booking_service.approve_move(
            db, request_id=request_id, decided_by=cb.from_user.id
        )
    except SlotTaken:
        await cb.answer(texts.ALERT_MOVE_TAKEN, show_alert=True)
        return
    except BookingDenied:
        await cb.answer(texts.ALERT_MOVE_GONE, show_alert=True)
        return

    await cb.answer(texts.ALERT_MOVE_DONE)
    await _rewrite_card(cb, master_card(moved, tz, texts.TITLE_MOVE_APPROVED))
    await notify.send(
        cb.bot,
        moved.tg_id,
        texts.MOVE_APPROVED_CLIENT.format(
            service=moved.service_title,
            when=fmt_when(moved.starts_at, moved.duration_min, tz),
        ),
        reply_markup=kb.booking_actions_kb(moved.id),
    )


@router.callback_query(F.data.startswith("mv:no:"))
async def cb_move_decline(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Мастер отклонил перенос: время остаётся прежним."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    request_id = int(cb.data.split(":")[-1])
    try:
        booking, _ = await booking_service.decline_move(
            db, request_id=request_id, decided_by=cb.from_user.id
        )
    except BookingDenied:
        await cb.answer(texts.ALERT_MOVE_GONE, show_alert=True)
        return

    await cb.answer(texts.ALERT_MOVE_DECLINED)
    await _rewrite_card(cb, master_card(booking, tz, texts.TITLE_MOVE_DECLINED))
    await notify.send(
        cb.bot,
        booking.tg_id,
        texts.MOVE_DECLINED_CLIENT.format(
            when=fmt_when(booking.starts_at, booking.duration_min, tz)
        ),
        reply_markup=kb.booking_actions_kb(booking.id),
    )


# ---------- предоплата ----------

@router.callback_query(F.data.startswith("dp:ok:"))
async def cb_deposit_ok(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Мастер или владелец подтвердил поступление предоплаты."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or not booking.deposit_cents:
        await cb.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    if booking.deposit_status != "awaiting":
        await cb.answer(texts.ALERT_ALREADY_HANDLED, show_alert=True)
        return

    await repo.set_deposit(db, booking.id, status="paid", penalty=0)
    paid = await repo.get_booking(db, booking.id)
    assert paid is not None
    await cb.answer(texts.ALERT_DEPOSIT_OK)

    rest = max(0, paid.price_cents - paid.deposit_cents)
    await notify.send(
        cb.bot,
        paid.tg_id,
        texts.DEPOSIT_CONFIRMED_CLIENT.format(rest=money(rest)),
        reply_markup=kb.booking_actions_kb(paid.id),
    )
    markup = (
        kb.master_pending_kb(paid.id)
        if paid.status == "pending"
        else kb.master_booking_kb(paid.id)
    )
    await _rewrite_card(cb, master_card(paid, tz, texts.TITLE_CONFIRMED), markup)


@router.callback_query(F.data.startswith("dp:no:"))
async def cb_deposit_no(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Оплата не нашлась: снимаем отметку и просим клиента разобраться."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or not booking.deposit_cents:
        await cb.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    if booking.deposit_status != "awaiting":
        await cb.answer(texts.ALERT_ALREADY_HANDLED, show_alert=True)
        return

    await repo.set_deposit(db, booking.id, status="none")
    missed = await repo.get_booking(db, booking.id)
    assert missed is not None
    await cb.answer(texts.ALERT_DEPOSIT_NO)

    await notify.send(cb.bot, missed.tg_id, texts.DEPOSIT_NOT_FOUND_CLIENT)
    await _rewrite_card(cb, master_card(missed, tz), _manage_kb(missed))


# ---------- возврат предоплаты: закрывает только мастер, с чеком ----------

class RefundProof(StatesGroup):
    proof = State()


@router.callback_query(F.data.startswith("dp:refund:"))
async def cb_refund_start(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    """Мастер нажал «Я вернул» — теперь обязан прислать чек."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or not booking.deposit_cents:
        await cb.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    if booking.deposit_status == "refunded":
        await cb.answer(texts.ALERT_REFUND_CLOSED, show_alert=True)
        return
    if not booking.deposit_refund_pending:
        await cb.answer(texts.ALERT_REFUND_FIRST, show_alert=True)
        return

    await repo.set_deposit(db, booking.id, awaiting_proof=1)
    await state.set_state(RefundProof.proof)
    await state.update_data(refund_booking=booking.id)
    await cb.answer()
    if cb.message is not None:
        await cb.message.answer(texts.REFUND_ASK_PROOF)


@router.message(RefundProof.proof)
async def on_refund_proof_wrong(message: Message) -> None:
    """Пришёл текст вместо чека — просим фото или файл.

    Сами фото и документы ловит общий обработчик в handlers/screenshots.py.
    """
    await message.answer(texts.REFUND_NEED_PHOTO)


# ---------- подтверждение заявок ----------

async def _rewrite_card(cb: CallbackQuery, text: str, markup=None) -> None:
    """Перерисовывает карточку с новым текстом и кнопками.

    Если сообщение уже нельзя менять (старое, без текста) — хотя бы убираем разметку,
    чтобы карточка не осталась с кнопками от предыдущего состояния.
    """
    message = cb.message
    if message is None:
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001 — старое сообщение могло не иметь текста
        try:
            await message.edit_reply_markup(reply_markup=markup)
        except Exception:  # noqa: BLE001
            pass


@router.callback_query(F.data.startswith("mk:ok:"))
async def cb_confirm(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or booking.status != "pending":
        await cb.answer(texts.ALERT_ALREADY_HANDLED, show_alert=True)
        return
    await repo.set_booking_status(db, booking.id, "confirmed", confirmed_at=now_ts())
    confirmed = await repo.get_booking(db, booking.id)
    assert confirmed is not None
    await cb.answer(texts.ALERT_CONFIRMED)
    # Кнопки остаются: после подтверждения мастеру всё ещё нужно отметить визит или отменить запись.
    await _rewrite_card(
        cb,
        master_card(confirmed, tz, texts.TITLE_CONFIRMED),
        kb.master_booking_kb(
            confirmed.id, deposit_awaiting=confirmed.deposit_status == "awaiting"
        ),
    )
    await notify.send(
        cb.bot,
        confirmed.tg_id,
        texts.CONFIRMED_CLIENT.format(
            service=confirmed.service_title,
            when=_when(confirmed, tz),
            price=money(confirmed.price_cents),
            address=cfg.master_address or texts.ADDRESS_FALLBACK,
        ),
        reply_markup=kb.booking_actions_kb(confirmed.id),
    )


@router.callback_query(F.data.startswith("mk:no:"))
async def cb_reject(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or booking.status != "pending":
        await cb.answer(texts.ALERT_ALREADY_HANDLED, show_alert=True)
        return
    rt = await runtime.load(db)
    await booking_service.cancel_booking(
        db, booking_id=booking.id, by="master", reason="rejected", cancel_hours=0
    )
    rejected = await repo.get_booking(db, booking.id)
    assert rejected is not None
    await cb.answer(texts.ALERT_REJECTED)
    await _rewrite_card(cb, master_card(rejected, tz, texts.TITLE_REJECTED))
    await notify.send(
        cb.bot,
        booking.tg_id,
        texts.REJECTED_CLIENT.format(days=rt.horizon_days),
        reply_markup=kb.rebook_kb(),
    )


# ---------- визиты ----------

@router.callback_query(F.data.startswith("mk:done:"))
async def cb_done(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or booking.status == "pending":
        await cb.answer(texts.ALERT_CONFIRM_FIRST, show_alert=True)
        return
    done = await booking_service.mark_done(db, booking_id=booking.id)
    visit = await repo.get_visit(db, done.id)
    await cb.answer(texts.DONE_MARKED)
    await _rewrite_card(
        cb,
        master_card(done, tz, texts.TITLE_DONE),
        kb.visit_photos_kb(
            done.id,
            has_before=bool(visit and visit["photo_before"]),
            has_after=bool(visit and visit["photo_after"]),
            public=bool(visit and visit["photos_public"]),
        ),
    )
    await notify.send(
        cb.bot,
        booking.tg_id,
        texts.CLIENT_THANKS.format(
            service=booking.service_title, date=_date(booking.starts_at, tz)
        ),
    )
    if await repo.get_review_by_booking(db, done.id) is None:
        await notify.send(
            cb.bot,
            booking.tg_id,
            texts.REVIEW_ASK,
            reply_markup=kb.review_rating_kb(done.id),
        )


@router.callback_query(F.data.startswith("mk:noshow:"))
async def cb_noshow(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or booking.status == "pending":
        await cb.answer(texts.ALERT_CONFIRM_FIRST, show_alert=True)
        return
    missed = await booking_service.mark_no_show(db, booking_id=booking.id)
    await cb.answer(texts.NOSHOW_MARKED)
    await _rewrite_card(cb, master_card(missed, tz, texts.TITLE_NOSHOW))


@router.callback_query(F.data.startswith("mk:cancel:"))
async def cb_cancel(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    booking = await repo.get_booking(db, int(cb.data.split(":")[-1]))
    if booking is None or not booking.is_active:
        await cb.answer(texts.ALERT_INACTIVE, show_alert=True)
        return
    rt = await runtime.load(db)
    # cancel_hours задаёт правило: отмена ближе бесплатного срока — предоплата как штраф.
    updated = await booking_service.cancel_booking(
        db, booking_id=booking.id, by="master", reason="master_request", cancel_hours=rt.cancel_hours
    )
    await cb.answer(texts.MASTER_CANCELLED)
    await _rewrite_card(
        cb,
        master_card(updated, tz, texts.TITLE_CANCELLED),
        kb.refund_kb(updated.id) if updated.deposit_refund_pending else None,
    )
    client_text = (
        texts.CLIENT_MASTER_CANCELLED_PENALTY
        if updated.deposit_penalty
        else texts.CLIENT_MASTER_CANCELLED
    )
    await notify.send(
        cb.bot,
        updated.tg_id,
        client_text.format(
            service=updated.service_title, date=_date(updated.starts_at, tz)
        ),
    )


# ---------- список клиентов для владельца: телефоны и ссылки на Telegram ----------

CLIENTS_PAGE_SIZE = 8


@router.callback_query(F.data.startswith("crm:page:"))
async def cb_clients_page(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_CLIENTS, show_alert=True)
        return
    offset = max(0, int(cb.data.split(":")[-1]))
    await _show_clients(cb, db, cfg, offset)


async def _show_clients(cb: CallbackQuery, db: Database, cfg: Config, offset: int) -> None:
    total = await repo.count_clients(db)
    clients = await repo.list_clients_page(db, offset=offset, limit=CLIENTS_PAGE_SIZE)
    if not clients:
        text, markup = await _panel(db, cfg, cb.from_user.id)
        await show(cb, texts.CLIENTS_LIST_EMPTY, markup)
        return
    await show(
        cb,
        clients_list_text(clients, offset=offset, page_size=CLIENTS_PAGE_SIZE, total=total),
        kb.clients_page_kb(clients, offset=offset, page_size=CLIENTS_PAGE_SIZE, total=total),
    )


@router.callback_query(F.data.startswith("crm:card:"))
async def cb_client_contact(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_CLIENTS, show_alert=True)
        return
    parts = cb.data.split(":")
    client = await repo.get_client(db, int(parts[2]))
    offset = int(parts[3]) if len(parts) > 3 else 0
    if client is None:
        await show(cb, texts.CLIENT_NOT_FOUND, kb.back_to_list())
        return
    spent = await repo.client_spent(db, client.id)
    await show(
        cb, client_contact_text(client, tz, spent), kb.client_contact_kb(client, offset=offset)
    )


# ---------- клиенты ----------

@router.callback_query(F.data == "mk:clients")
async def cb_clients_legacy(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    """Старая кнопка «Клиенты» из истории чата: ведём в «Список клиентов»."""
    if not access.is_owner(cfg, cb.from_user.id):
        await cb.answer(texts.NO_ACCESS_CLIENTS, show_alert=True)
        return
    await _show_clients(cb, db, cfg, 0)


@router.callback_query(F.data == "mk:top")
async def cb_top(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Топ клиентов по числу визитов."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    rows = await repo.top_clients(db, limit=10)
    await show(cb, top_clients_text(rows, tz), kb.top_clients_kb(rows))


@router.callback_query(F.data.startswith("mk:client:"))
async def cb_client(cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo) -> None:
    """Карточка клиента из «Топа»: контакты и история, возврат обратно в топ."""
    if not await _guard(cb, cfg, db):
        await _deny(cb)
        return
    client = await repo.get_client(db, int(cb.data.split(":")[-1]))
    if client is None:
        await show(cb, texts.CLIENT_NOT_FOUND, kb.back_menu())
        return
    spent = await repo.client_spent(db, client.id)
    await show(cb, client_contact_text(client, tz, spent), kb.client_top_kb(client))


# ---------- мелочи ----------

def _when(booking, tz: ZoneInfo) -> str:
    from ..views import fmt_when

    return fmt_when(booking.starts_at, booking.duration_min, tz)


def _date(ts: int, tz: ZoneInfo) -> str:
    return fmt_day(ts_to_dt(ts, tz).date())
