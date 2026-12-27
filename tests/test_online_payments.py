from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

from bot import repo, texts
from bot.config import Config
from bot.handlers import booking
from bot.handlers import payments as payment_handlers
from bot.services import payments as payment_service

from .base import TZ, at
from .test_flow import CLIENT_ID, MASTER_ID, FakeCallback, FakeMessage, FlowTestCase

PREPAY = 50_000


def online_config(db_path: Path) -> Config:
    return Config(
        bot_token="test",
        master_tg_id=MASTER_ID,
        master_name="Мария",
        master_address="Москва, студия 12",
        db_path=db_path,
        prepay_cents=PREPAY,
        prepay_phone="+71231231212",
        prepay_recipient="Ксения Валерьевна Р.",
        prepay_bank="Сбербанк",
        payment_provider_token="provider-token",
        payment_currency="RUB",
    )


class FakeQuery:
    def __init__(self, payload: str) -> None:
        self.invoice_payload = payload
        self.answers: list[tuple[bool, str | None]] = []

    async def answer(self, ok: bool, error_message: str | None = None) -> None:
        self.answers.append((ok, error_message))


class OnlinePaymentFlowTests(FlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = online_config(self.db.path)

    async def _to_prepay(self) -> FakeCallback:
        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        await booking.pick_slot(
            FakeCallback(self.bot, f"slot:{at(self.day, 600)}"),
            self.state,
            self.db,
            self.cfg,
            TZ,
        )
        name_message = FakeMessage(self.bot, CLIENT_ID)
        name_message.text = "Анна"
        await booking.enter_name(name_message, self.state)
        phone_message = FakeMessage(self.bot, CLIENT_ID)
        phone_message.contact = type("C", (), {"phone_number": "+7 999 123-45-67"})()
        await booking.enter_phone(phone_message, self.state, self.db, self.cfg)
        await booking.accept_consent(
            FakeCallback(self.bot, "consent:yes"), self.state, self.db
        )
        await booking.skip_comment(
            FakeCallback(self.bot, "comment:skip"), self.state, self.db, self.cfg, TZ
        )
        cb = FakeCallback(self.bot, "pay:cash")
        await booking.pick_payment(cb, self.state, self.db, self.cfg, TZ)
        return cb

    async def test_online_button_is_offered_when_token_is_set(self):
        cb = await self._to_prepay()

        text, markup = cb.message.outbox[-1]
        self.assertIn(texts.PREPAY_ONLINE_HINT, text)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("prepay:online", callbacks)
        self.assertIn("prepay:done", callbacks)

    async def test_online_choice_creates_booking_and_sends_invoice(self):
        await self._to_prepay()
        online = FakeCallback(self.bot, "prepay:online")
        await booking.prepay_online(online, self.state, self.db, self.cfg, TZ)

        summary = online.message.outbox[-1][0]
        self.assertIn(texts.SUMMARY_DEPOSIT_ONLINE.format(amount="500 ₽"), summary)
        self.assertEqual(await self.state.get_state(), booking.Book.confirm.state)

        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        assert row is not None
        self.assertEqual(row["deposit_status"], "awaiting")

        payment = await self.db.fetchone("SELECT * FROM payments ORDER BY id DESC LIMIT 1")
        assert payment is not None
        self.assertEqual(payment["method"], "telegram_payments")
        self.assertEqual(payment["status"], "pending")
        self.assertEqual(payment["amount_cents"], PREPAY)

        invoices = [item for item in self.bot.sent if item[1] == "<invoice>"]
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0][0], CLIENT_ID)
        self.assertEqual(invoices[0][2]["payload"], f"dep:{payment['id']}")

        callbacks = [
            button.callback_data
            for target, _, kwargs in self.bot.sent
            if target == CLIENT_ID and kwargs.get("reply_markup")
            for btn_row in kwargs["reply_markup"].inline_keyboard
            for button in btn_row
        ]
        self.assertIn(f"pay:online:{row['id']}", callbacks)

    async def test_manual_button_does_not_send_invoice(self):
        await self._to_prepay()
        manual = FakeCallback(self.bot, "prepay:done")
        await booking.prepay_done(manual, self.state, self.db, self.cfg, TZ)
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        self.assertEqual(
            [item for item in self.bot.sent if item[1] == "<invoice>"], []
        )


class OnlinePaymentConfirmTests(FlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = online_config(self.db.path)
        client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT_ID,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
        )
        self.booking_id = await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=at(self.day, 600),
            ends_at=at(self.day, 690),
            status="confirmed",
            price_cents=self.service.price_cents,
            comment=None,
            deposit_cents=PREPAY,
            deposit_status="awaiting",
        )

    async def test_pre_checkout_accepts_pending_and_rejects_unknown(self):
        payment_id = await repo.create_payment(
            self.db,
            booking_id=self.booking_id,
            amount_cents=PREPAY,
            method="telegram_payments",
        )

        good = FakeQuery(f"dep:{payment_id}")
        await payment_handlers.on_pre_checkout(good, self.db)
        self.assertEqual(good.answers, [(True, None)])

        bad = FakeQuery("dep:999999")
        await payment_handlers.on_pre_checkout(bad, self.db)
        self.assertEqual(bad.answers, [(False, texts.PAYMENT_EXPIRED)])

    async def test_successful_payment_marks_deposit_paid(self):
        payment_id = await repo.create_payment(
            self.db,
            booking_id=self.booking_id,
            amount_cents=PREPAY,
            method="telegram_payments",
        )
        message = FakeMessage(self.bot, CLIENT_ID)
        message.successful_payment = SimpleNamespace(
            invoice_payload=f"dep:{payment_id}",
            total_amount=PREPAY,
            telegram_payment_charge_id="tg-charge",
            provider_payment_charge_id="provider-charge",
        )

        await payment_handlers.on_successful_payment(
            message, self.db, self.cfg, TZ
        )

        updated = await repo.get_booking(self.db, self.booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "paid")

        payment = await repo.get_payment(self.db, payment_id)
        assert payment is not None
        self.assertEqual(payment["status"], "paid")
        self.assertIsNotNone(payment["paid_at"])
        self.assertIn("tg-charge", payment["note"])

        self.assertTrue(
            any(
                texts.DEPOSIT_CONFIRMED_CLIENT.format(rest="4 000 ₽") in text
                for text in self.bot.texts_to(CLIENT_ID)
            )
        )
        self.assertTrue(
            any(
                texts.TITLE_DEPOSIT_PAID in text
                for text in self.bot.texts_to(MASTER_ID)
            )
        )

    async def test_payment_with_wrong_amount_is_rejected(self):
        payment_id = await repo.create_payment(
            self.db,
            booking_id=self.booking_id,
            amount_cents=PREPAY,
            method="telegram_payments",
        )
        message = FakeMessage(self.bot, CLIENT_ID)
        message.successful_payment = SimpleNamespace(
            invoice_payload=f"dep:{payment_id}",
            total_amount=PREPAY - 100,
            telegram_payment_charge_id="tg-charge",
            provider_payment_charge_id="provider-charge",
        )

        await payment_handlers.on_successful_payment(
            message, self.db, self.cfg, TZ
        )

        updated = await repo.get_booking(self.db, self.booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "awaiting")
        payment = await repo.get_payment(self.db, payment_id)
        assert payment is not None
        self.assertEqual(payment["status"], "failed")

    async def test_late_payment_button_sends_invoice(self):
        cb = FakeCallback(self.bot, f"pay:online:{self.booking_id}", CLIENT_ID)
        await payment_handlers.cb_pay_online(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.PAYMENT_INVOICE_SENT])
        payment = await self.db.fetchone("SELECT * FROM payments ORDER BY id DESC LIMIT 1")
        assert payment is not None
        self.assertEqual(payment["booking_id"], self.booking_id)
        self.assertEqual(payment["status"], "pending")

    async def test_already_paid_does_not_create_invoice(self):
        await repo.set_deposit(self.db, self.booking_id, status="paid")

        cb = FakeCallback(self.bot, f"pay:online:{self.booking_id}", CLIENT_ID)
        await payment_handlers.cb_pay_online(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.PAYMENT_ALREADY_PAID])
        payment = await self.db.fetchone("SELECT * FROM payments ORDER BY id DESC LIMIT 1")
        self.assertIsNone(payment)

    async def test_without_provider_token_invoice_is_unavailable(self):
        cfg = Config(
            bot_token="test",
            master_tg_id=MASTER_ID,
            db_path=self.db.path,
            prepay_cents=PREPAY,
        )

        cb = FakeCallback(self.bot, f"pay:online:{self.booking_id}", CLIENT_ID)
        await payment_handlers.cb_pay_online(cb, self.db, cfg)

        self.assertEqual(cb.answered, [texts.PAYMENT_UNAVAILABLE])
        self.assertEqual(
            [item for item in self.bot.sent if item[1] == "<invoice>"], []
        )
