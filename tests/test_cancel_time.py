"""Расчёт «бесплатной» отмены: сравниваем «сейчас» со временем визита, а не создания."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from bot import repo, texts
from bot.config import Config
from bot.handlers import my
from bot.services import booking as svc
from bot.timeutil import local_time_ts

from .base import DbTestCase, TZ, at
from .test_flow import CLIENT_ID, MASTER_ID, FakeBot, FakeCallback, FlowTestCase


class LateCancelMathTests(DbTestCase):
    """Границы и часовой пояс: всё считается от starts_at."""

    def test_more_than_12h_is_free(self):
        start = 10_000_000
        self.assertFalse(
            svc.is_late_cancel(starts_at=start, now=start - 12 * 3600 - 60, cancel_hours=12)
        )

    def test_less_than_12h_is_late(self):
        start = 10_000_000
        self.assertTrue(
            svc.is_late_cancel(starts_at=start, now=start - 12 * 3600 + 60, cancel_hours=12)
        )

    def test_exactly_12h_is_free(self):
        """Ровно на границе — в пользу клиента."""
        start = 10_000_000
        self.assertFalse(
            svc.is_late_cancel(starts_at=start, now=start - 12 * 3600, cancel_hours=12)
        )

    def test_timezone_does_not_break_math(self):
        """Визит в 10:00 по Москве; «сейчас» — 21:00 и 23:00 предыдущего дня."""
        moscow = ZoneInfo("Europe/Moscow")
        day = date(2026, 12, 20)
        start = local_time_ts(day, 10 * 60, moscow)  # 10:00 MSK

        free_moment = int(datetime(2026, 12, 19, 21, 0, tzinfo=moscow).timestamp())  # 13 ч
        late_moment = int(datetime(2026, 12, 19, 23, 0, tzinfo=moscow).timestamp())  # 11 ч

        self.assertFalse(
            svc.is_late_cancel(starts_at=start, now=free_moment, cancel_hours=12)
        )
        self.assertTrue(svc.is_late_cancel(starts_at=start, now=late_moment, cancel_hours=12))


class FreeCancelFlowTests(FlowTestCase):
    """Клиент отменяет запись вскоре после оформления — и это бесплатно."""

    async def _booking(self, start: int, *, deposit_status: str = "paid") -> int:
        client_id = await repo.upsert_client(
            self.db, tg_id=CLIENT_ID, username="anna", first_name="Анна", name="Анна",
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
            deposit_cents=50_000,
            deposit_status=deposit_status,
        )

    async def test_free_cancel_asks_master_to_refund(self):
        start = at(self.day, 600)  # визит через несколько дней
        booking_id = await self._booking(start)

        ask = FakeCallback(self.bot, f"cl:cancel:{booking_id}", CLIENT_ID)
        await my.cancel_action(ask, self.db, self.cfg, TZ)
        text = ask.message.outbox[-1][0]
        self.assertIn("вернётся", text, "клиенту надо сказать про возврат предоплаты")

        done = FakeCallback(self.bot, f"cl:cancel:yes:{booking_id}", CLIENT_ID)
        await my.cancel_action(done, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.status, "cancelled_by_client")
        self.assertEqual(updated.deposit_refund_pending, 1)
        self.assertEqual(updated.deposit_penalty, 0)

        self.assertIn(texts.CANCELLED_DEPOSIT_REFUND, done.message.outbox[-1][0])
        markup = self.bot.markup_to(MASTER_ID)[-1]
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn(f"dp:refund:{booking_id}", callbacks, "мастеру нужна кнопка возврата")

    async def test_late_cancel_warns_but_allows(self):
        from bot.timeutil import now_ts

        start = now_ts() + 3 * 3600  # через 3 часа
        booking_id = await self._booking(start, deposit_status="awaiting")

        ask = FakeCallback(self.bot, f"cl:cancel:{booking_id}", CLIENT_ID)
        await my.cancel_action(ask, self.db, self.cfg, TZ)

        text = ask.message.outbox[-1][0]
        self.assertIn("меньше 12 ч", text)
        callbacks = [
            b.callback_data
            for row in ask.message.outbox[-1][1].inline_keyboard
            for b in row
        ]
        self.assertIn(f"cl:cancel:yes:{booking_id}", callbacks, "отменить всё равно можно")

        done = FakeCallback(self.bot, f"cl:cancel:yes:{booking_id}", CLIENT_ID)
        await my.cancel_action(done, self.db, self.cfg, TZ)
        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.status, "cancelled_by_client")

    async def test_late_cancel_with_paid_deposit_keeps_penalty(self):
        from bot.timeutil import now_ts

        start = now_ts() + 3 * 3600
        booking_id = await self._booking(start, deposit_status="paid")

        await my.cancel_action(
            FakeCallback(self.bot, f"cl:cancel:yes:{booking_id}", CLIENT_ID),
            self.db,
            self.cfg,
            TZ,
        )
        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_penalty, 1)
        self.assertEqual(updated.deposit_refund_pending, 0)
