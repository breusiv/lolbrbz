"""Скриншоты: чек возврата от мастера и подтверждение оплаты от клиента.

Один обработчик на фото и файлы — чтобы не было гонки роутеров: раньше
клиентский обработчик перехватывал скриншот мастера и отвечал «не нашёл записи».
Здесь сначала определяется роль отправителя, потом выбирается сценарий.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from .. import access, repo, texts
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import notify
from ..timeutil import money
from ..views import fmt_when

router = Router(name="screenshots")

REFUND_STATE_KEY = "refund_booking"


@router.message(F.photo | F.document)
async def on_screenshot(
    message: Message, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    """Единая точка: мастер присылает чек возврата, клиент — подтверждение оплаты."""
    if message.from_user is None:
        return
    if await access.is_master(db, cfg, message.from_user.id):
        await _refund_proof(message, state, db, tz)
    else:
        await _payment_proof(message, db, cfg, tz)


async def _refund_booking(message: Message, state: FSMContext, db: Database):
    """Ищем запись: сначала по состоянию, потом по отметке «ждём чек»."""
    data = await state.get_data()
    booking_id = int(data.get(REFUND_STATE_KEY) or 0)
    if booking_id:
        booking = await repo.get_booking(db, booking_id)
        if booking is not None:
            return booking

    row = await repo.latest_refund_awaiting_proof(db)
    if row is None:
        return None
    return await repo.get_booking(db, int(row["id"]))


async def _refund_proof(message: Message, state: FSMContext, db: Database, tz: ZoneInfo) -> None:
    """Мастер прислал чек: пересылаем клиенту и закрываем возврат."""
    booking = await _refund_booking(message, state, db)
    if booking is None:
        await state.clear()
        await message.answer(texts.REFUND_PRESS_BUTTON, reply_markup=kb.back_menu())
        return
    if booking.deposit_status == "refunded":
        await state.clear()
        await message.answer(texts.ALERT_REFUND_CLOSED, reply_markup=kb.back_menu())
        return

    amount = money(booking.deposit_cents)
    caption = texts.REFUND_CLIENT_HEADER.format(
        amount=amount, when=fmt_when(booking.starts_at, booking.duration_min, tz)
    )
    delivered = await notify.forward(message, booking.tg_id, caption)
    if delivered:
        await notify.send(
            message.bot,
            booking.tg_id,
            texts.REFUND_CLIENT_HINT,
            reply_markup=kb.refund_ack_kb(booking.id),
        )

    await repo.set_deposit(
        db, booking.id, status="refunded", refund_pending=0, awaiting_proof=0
    )
    await state.clear()
    await message.answer(
        texts.REFUND_CLOSED_MASTER if delivered else texts.REFUND_CLOSED_NO_DELIVERY,
        reply_markup=kb.back_menu(),
    )


async def _payment_proof(
    message: Message, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    """Клиент прислал скрин перевода — пересылаем мастерам и владельцам."""
    client = await repo.get_client_by_tg(db, message.from_user.id)
    row = await repo.latest_awaiting_deposit(db, client.id) if client else None
    if row is None:
        await message.answer(texts.PROOF_NO_BOOKING, reply_markup=kb.back_menu())
        return

    booking = await repo.get_booking(db, int(row["id"]))
    if booking is None:
        await message.answer(texts.PROOF_NO_BOOKING, reply_markup=kb.back_menu())
        return

    caption = texts.PROOF_CAPTION.format(
        name=booking.client_name or texts.CLIENT_NO_NAME,
        service=booking.service_title,
        when=fmt_when(booking.starts_at, booking.duration_min, tz),
    )
    delivered = 0
    for master_id in await access.master_ids(db, cfg):
        if await notify.forward(message, master_id, caption):
            delivered += 1

    await message.answer(
        texts.PROOF_SENT if delivered else texts.PROOF_FAILED, reply_markup=kb.back_menu()
    )
