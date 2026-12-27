from __future__ import annotations

import unittest
from pathlib import Path

from bot import repo, texts
from bot.config import Config
from bot.handlers import booking, master
from bot.services import booking as svc
from bot.timeutil import now_ts
from bot.views import master_card

from .base import DbTestCase, TZ, at
from .test_flow import (
    CLIENT_ID,
    MASTER_ID,
    FakeCallback,
    FakeMessage,
    FlowTestCase,
)

PREPAY = 50_000  # 500 ₽


def prepay_config(db_path: Path) -> Config:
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
    )


class PrepayConfigTests(unittest.TestCase):
    def test_amount_parsed_from_rubles(self):
        env = Path(".test-tmp") / "config" / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        try:
            env.write_text(
                "BOT_TOKEN=t\nMASTER_TG_ID=1\nPREPAY_AMOUNT=500\n"
                "PREPAY_PHONE=+71231231212\nPREPAY_RECIPIENT=Ксения Валерьевна Р.\n",
                encoding="utf-8",
            )
            cfg = Config.load(env)
        finally:
            env.unlink(missing_ok=True)

        self.assertEqual(cfg.prepay_cents, PREPAY)
        self.assertEqual(cfg.prepay_phone, "+71231231212")
        self.assertEqual(cfg.prepay_recipient, "Ксения Валерьевна Р.")

    def test_empty_amount_disables_prepay(self):
        cfg = Config(bot_token="t", master_tg_id=1)
        self.assertEqual(cfg.prepay_cents, 0)


class PrepayFlowTests(FlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = prepay_config(self.db.path)

    async def _to_payment(self) -> FakeCallback:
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
        await booking.accept_consent(FakeCallback(self.bot, "consent:yes"), self.state, self.db)
        await booking.skip_comment(
            FakeCallback(self.bot, "comment:skip"), self.state, self.db, self.cfg, TZ
        )
        cb = FakeCallback(self.bot, "pay:cash")
        await booking.pick_payment(cb, self.state, self.db, self.cfg, TZ)
        return cb

    async def test_prepay_screen_shows_requisites_and_rule(self):
        cb = await self._to_payment()

        text = cb.message.outbox[-1][0]
        self.assertIn("500 ₽", text)
        self.assertIn("+71231231212", text)
        self.assertIn("Ксения Валерьевна Р.", text)
        self.assertIn("не возвращается", text)
        self.assertIn("перенос", text)
        self.assertEqual(await self.state.get_state(), booking.Book.prepay.state)

    async def test_booking_is_saved_with_awaiting_deposit(self):
        await self._to_payment()
        summary_cb = FakeCallback(self.bot, "prepay:done")
        await booking.prepay_done(summary_cb, self.state, self.db, self.cfg, TZ)
        rendered = " ".join(text for text, _ in summary_cb.message.outbox)
        self.assertIn("Предоплата: 500 ₽", rendered)

        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        assert row is not None
        self.assertEqual(row["deposit_cents"], PREPAY)
        self.assertEqual(row["deposit_status"], "awaiting")

        master_texts = " ".join(self.bot.texts_to(MASTER_ID))
        self.assertIn("Предоплата 500 ₽", master_texts)

        markup = self.bot.markup_to(MASTER_ID)[-1]
        callbacks = [button.callback_data for row_ in markup.inline_keyboard for button in row_]
        self.assertIn(f"dp:ok:{row['id']}", callbacks)
        self.assertIn(f"dp:no:{row['id']}", callbacks)


class DepositRulesTests(FlowTestCase):
    async def _booking(self, *, start: int, deposit_status: str = "paid") -> int:
        client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT_ID,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
        )
        return await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=start,
            ends_at=start + 5400,
            status="confirmed",
            price_cents=self.service.price_cents,
            comment=None,
            deposit_cents=PREPAY,
            deposit_status=deposit_status,
        )

    async def test_master_confirms_deposit(self):
        booking_id = await self._booking(start=at(self.day, 600), deposit_status="awaiting")
        cb = FakeCallback(self.bot, f"dp:ok:{booking_id}", MASTER_ID)
        await master.cb_deposit_ok(cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "paid")
        self.assertTrue(
            any("Предоплата получена" in text for text in self.bot.texts_to(CLIENT_ID))
        )

    async def test_master_marks_deposit_missing(self):
        booking_id = await self._booking(start=at(self.day, 600), deposit_status="awaiting")
        cb = FakeCallback(self.bot, f"dp:no:{booking_id}", MASTER_ID)
        await master.cb_deposit_no(cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "none")
        self.assertTrue(any("Не вижу перевод" in text for text in self.bot.texts_to(CLIENT_ID)))

    async def test_early_cancel_requests_refund(self):
        """Ранняя отмена не пишет «деньги возвращены»: мастер сам возвращает и присылает чек."""
        start = at(self.day, 600)
        booking_id = await self._booking(start=start)
        cancelled = await svc.cancel_booking(
            self.db,
            booking_id=booking_id,
            by="client",
            cancel_hours=12,
            now=start - 48 * 3600,
        )
        self.assertEqual(cancelled.deposit_status, "paid")
        self.assertEqual(cancelled.deposit_refund_pending, 1)
        self.assertEqual(cancelled.deposit_penalty, 0)
        self.assertIn("верните клиенту", master_card(cancelled, TZ))

    async def test_master_returns_money_with_proof(self):
        """«Я вернул» → бот просит чек → чек уходит клиенту → возврат закрыт."""
        from bot.handlers import screenshots
        from bot.texts import REFUND_ASK_PROOF

        start = at(self.day, 600)
        booking_id = await self._booking(start=start)
        await svc.cancel_booking(
            self.db, booking_id=booking_id, by="client", cancel_hours=12, now=start - 48 * 3600
        )

        cb = FakeCallback(self.bot, f"dp:refund:{booking_id}", MASTER_ID)
        await master.cb_refund_start(cb, self.state, self.db, self.cfg)
        self.assertIn(REFUND_ASK_PROOF, " ".join(text for text, _ in cb.message.outbox))

        proof = FakeMessage(self.bot, MASTER_ID)
        proof.photo = [object()]
        await screenshots.on_screenshot(proof, self.state, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "refunded")
        self.assertEqual(updated.deposit_refund_pending, 0)
        self.assertEqual(updated.deposit_refund_awaiting_proof, 0)

        client_texts = self.bot.texts_to(CLIENT_ID)
        self.assertTrue(any("<forward>" in text for text in client_texts), "чек не ушёл клиенту")
        self.assertTrue(any("Возврат предоплаты" in text for text in client_texts))

    async def test_refund_proof_works_without_state(self):
        """Состояние могло потеряться (перезапуск): ищем запись по отметке «ждём чек»."""
        from bot.handlers import screenshots

        start = at(self.day, 600)
        booking_id = await self._booking(start=start)
        await svc.cancel_booking(
            self.db, booking_id=booking_id, by="client", cancel_hours=12, now=start - 48 * 3600
        )
        await master.cb_refund_start(
            FakeCallback(self.bot, f"dp:refund:{booking_id}", MASTER_ID), self.state, self.db, self.cfg
        )
        await self.state.clear()

        proof = FakeMessage(self.bot, MASTER_ID)
        proof.document = object()
        await screenshots.on_screenshot(proof, self.state, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "refunded")

    async def test_client_payment_screenshot_goes_to_master(self):
        """Клиентский скрин оплаты по-прежнему уходит мастеру, а не в возврат."""
        from bot.handlers import screenshots

        await self._booking(start=at(self.day, 600), deposit_status="awaiting")
        proof = FakeMessage(self.bot, CLIENT_ID)
        proof.photo = [object()]
        await screenshots.on_screenshot(proof, self.state, self.db, self.cfg, TZ)

        self.assertIn(texts.PROOF_SENT, [text for text, _ in proof.outbox])
        self.assertTrue(any("<forward>" in text for text in self.bot.texts_to(MASTER_ID)))

    async def test_master_screenshot_without_refund_gets_hint(self):
        from bot.handlers import screenshots

        await self.state.clear()
        proof = FakeMessage(self.bot, MASTER_ID)
        proof.photo = [object()]
        await screenshots.on_screenshot(proof, self.state, self.db, self.cfg, TZ)

        self.assertIn(texts.REFUND_PRESS_BUTTON, [text for text, _ in proof.outbox])

    async def test_client_ack_only_confirms_receipt(self):
        """Кнопка клиента не закрывает возврат: только отмечает получение."""
        from bot.handlers import my

        start = at(self.day, 600)
        booking_id = await self._booking(start=start)
        await svc.cancel_booking(
            self.db, booking_id=booking_id, by="client", cancel_hours=12, now=start - 48 * 3600
        )

        early = FakeCallback(self.bot, f"dp:ack:{booking_id}", CLIENT_ID)
        await my.refund_ack(early, self.db, self.cfg)
        still = await repo.get_booking(self.db, booking_id)
        assert still is not None
        self.assertEqual(still.deposit_status, "paid", "клиент не может закрыть возврат")
        self.assertEqual(still.deposit_refund_confirmed, 0)

        await repo.set_deposit(self.db, booking_id, status="refunded", refund_pending=0)
        ack = FakeCallback(self.bot, f"dp:ack:{booking_id}", CLIENT_ID)
        await my.refund_ack(ack, self.db, self.cfg)

        closed = await repo.get_booking(self.db, booking_id)
        assert closed is not None
        self.assertEqual(closed.deposit_refund_confirmed, 1)
        self.assertTrue(any("подтвердил получение" in text for text in self.bot.texts_to(MASTER_ID)))

    async def test_late_cancel_keeps_deposit_as_penalty(self):
        start = now_ts() + 3600  # меньше бесплатного срока
        booking_id = await self._booking(start=start)
        await svc.cancel_booking(
            self.db, booking_id=booking_id, by="master", cancel_hours=12
        )
        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "paid")
        self.assertEqual(updated.deposit_penalty, 1)

    async def test_move_keeps_deposit(self):
        start = at(self.day, 600)
        booking_id = await self._booking(start=start)
        booking = await repo.get_booking(self.db, booking_id)
        assert booking is not None

        request_id = await svc.request_move(
            self.db, booking=booking, new_start=at(self.day, 780), service=self.service
        )
        moved, _ = await svc.approve_move(self.db, request_id=request_id)

        self.assertEqual(moved.id, booking_id)
        self.assertEqual(moved.deposit_cents, PREPAY)
        self.assertEqual(moved.deposit_status, "paid")

    async def test_unpaid_awaiting_cancel_is_not_penalty(self):
        """Клиент сказал «оплатил», но мастер не подтвердил — штрафовать нечего."""
        start = now_ts() + 3600
        booking_id = await self._booking(start=start, deposit_status="awaiting")
        await svc.cancel_booking(
            self.db, booking_id=booking_id, by="master", cancel_hours=12
        )
        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_penalty, 0)
