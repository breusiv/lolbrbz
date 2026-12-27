"""Онлайн-оплата предоплаты: счёт Telegram Payments и подтверждение оплаты."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery

from .. import access, repo, texts, views
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import notify, payments
from ..timeutil import money

router = Router(name="payments")


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery, db: Database) -> None:
    if await payments.check_invoice(db, query.invoice_payload):
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message=texts.PAYMENT_EXPIRED)


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    paid = message.successful_payment
    if paid is None:
        return
    booking, fresh = await payments.confirm_payment(
        db,
        payload=paid.invoice_payload,
        total_amount=paid.total_amount,
        charge_id=paid.telegram_payment_charge_id,
        provider_charge_id=paid.provider_payment_charge_id,
    )
    if booking is None:
        await message.answer(texts.PAYMENT_UNKNOWN)
        return
    if not fresh:
        return

    rest = max(0, booking.price_cents - booking.deposit_cents)
    await notify.send(
        message.bot,
        booking.tg_id,
        texts.DEPOSIT_CONFIRMED_CLIENT.format(rest=money(rest)),
        reply_markup=kb.booking_actions_kb(booking.id),
    )
    markup = (
        kb.master_pending_kb(booking.id)
        if booking.status == "pending"
        else kb.master_booking_kb(booking.id)
    )
    await notify.broadcast(
        message.bot,
        await access.master_ids(db, cfg),
        views.master_card(booking, tz, texts.TITLE_DEPOSIT_PAID),
        reply_markup=markup,
    )


@router.callback_query(F.data.startswith("pay:online:"))
async def cb_pay_online(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not cfg.online_payments:
        await cb.answer(texts.PAYMENT_UNAVAILABLE, show_alert=True)
        return
    booking = await repo.get_booking_for_client(
        db, int(cb.data.split(":")[-1]), cb.from_user.id
    )
    if booking is None:
        await cb.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    if not booking.is_active:
        await cb.answer(texts.ALERT_INACTIVE, show_alert=True)
        return
    if not booking.deposit_cents:
        await cb.answer(texts.PAYMENT_NO_DEPOSIT, show_alert=True)
        return
    if booking.deposit_status == "paid":
        await cb.answer(texts.PAYMENT_ALREADY_PAID, show_alert=True)
        return

    sent = await payments.send_invoice(cb.bot, db, cfg, booking, cb.from_user.id)
    if sent:
        await cb.answer(texts.PAYMENT_INVOICE_SENT)
    else:
        await cb.answer(texts.PAYMENT_ONLINE_FAILED, show_alert=True)
