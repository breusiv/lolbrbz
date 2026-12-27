"""Онлайн-оплата предоплаты через Telegram Payments (карта / СБП у провайдера).

Ручной сценарий «Я оплатил + скрин» остаётся: онлайн включается только когда
в .env задан PAYMENT_PROVIDER_TOKEN от платёжного провайдера.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.types import LabeledPrice

from .. import repo, texts
from ..config import Config
from ..db.session import Database
from ..repo import Booking
from ..timeutil import now_ts

log = logging.getLogger(__name__)

PAYLOAD_PREFIX = "dep:"


def parse_payload(payload: str | None) -> int | None:
    if not payload or not payload.startswith(PAYLOAD_PREFIX):
        return None
    try:
        value = int(payload[len(PAYLOAD_PREFIX) :])
    except ValueError:
        return None
    return value or None


async def send_invoice(
    bot: Bot, db: Database, cfg: Config, booking: Booking, chat_id: int
) -> bool:
    """Создаёт платёжную запись и отправляет счёт. False — счёт не ушёл."""
    if not cfg.online_payments or booking.deposit_cents <= 0:
        return False
    if booking.deposit_status == "paid":
        return False

    payment_id = await repo.create_payment(
        db,
        booking_id=booking.id,
        amount_cents=booking.deposit_cents,
        method="telegram_payments",
        note="deposit",
    )
    try:
        await bot.send_invoice(
            chat_id=chat_id,
            title=texts.PAYMENT_INVOICE_TITLE.format(service=booking.service_title)[:32],
            description=texts.PAYMENT_INVOICE_DESCRIPTION,
            payload=f"{PAYLOAD_PREFIX}{payment_id}",
            provider_token=cfg.payment_provider_token,
            currency=cfg.payment_currency,
            prices=[
                LabeledPrice(
                    label=texts.PAYMENT_INVOICE_LABEL, amount=booking.deposit_cents
                )
            ],
            start_parameter=f"dep{booking.id}",
        )
        return True
    except Exception as exc:  # noqa: BLE001 — провайдер может ответить чем угодно
        log.warning("не смог выставить счёт по записи %s: %s", booking.id, exc)
        await repo.set_payment_status(
            db, payment_id, "failed", note="invoice failed"
        )
        return False


async def check_invoice(db: Database, payload: str | None) -> bool:
    """Перед оплатой Telegram спрашивает, всё ли ещё актуально."""
    payment_id = parse_payload(payload)
    if payment_id is None:
        return False
    payment = await repo.get_payment(db, payment_id)
    if payment is None or payment["status"] != "pending":
        return False
    booking = await repo.get_booking(db, int(payment["booking_id"]))
    return bool(
        booking
        and booking.is_active
        and booking.deposit_status != "paid"
        and booking.deposit_cents == int(payment["amount_cents"])
    )


async def confirm_payment(
    db: Database,
    *,
    payload: str | None,
    total_amount: int,
    charge_id: str | None,
    provider_charge_id: str | None,
) -> tuple[Booking | None, bool]:
    """Отмечает платёж и предоплату. Возвращает (запись, впервые_ли_оплачен)."""
    payment_id = parse_payload(payload)
    if payment_id is None:
        return None, False
    payment = await repo.get_payment(db, payment_id)
    if payment is None:
        return None, False
    booking = await repo.get_booking(db, int(payment["booking_id"]))
    if booking is None:
        return None, False
    if payment["status"] == "paid":
        return booking, False
    if int(payment["amount_cents"]) != int(total_amount):
        log.warning(
            "сумма оплаты не совпала: счёт %s, пришло %s",
            payment["amount_cents"],
            total_amount,
        )
        await repo.set_payment_status(db, payment_id, "failed", note="amount mismatch")
        return None, False

    note = f"telegram:{charge_id or ''} provider:{provider_charge_id or ''}"
    async with db.transaction() as tx:
        await repo.set_payment_status(
            tx, payment_id, "paid", paid_at=now_ts(), note=note
        )
        await repo.cancel_pending_payments(tx, booking.id, keep_id=payment_id)
        await repo.set_deposit(tx, booking.id, status="paid", penalty=0)
        await repo.log_event(
            tx,
            None,
            "deposit_paid",
            {
                "booking_id": booking.id,
                "payment_id": payment_id,
                "amount": total_amount,
            },
        )

    updated = await repo.get_booking(db, booking.id)
    assert updated is not None
    return updated, True
