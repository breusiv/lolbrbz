from __future__ import annotations

from bot import repo
from bot.reminders import process_due, reminder_text
from bot.services import booking as svc

from .base import DbTestCase, TZ, at


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.sent.append((chat_id, text))


class ReminderTests(DbTestCase):
    async def _booking(self):
        return await svc.create_booking(
            self.db,
            tg_id=777,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=at(self.day, 600),
            comment=None,
            requires_approval=False,
        )

    async def test_due_reminders_sent_once(self):
        booking = await self._booking()
        await self.db.execute("UPDATE reminders SET fire_at = 1 WHERE booking_id = ?", (booking.id,))
        bot = FakeBot()
        sent = await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="Москва, студия 12")
        self.assertEqual(sent, 2)
        self.assertEqual(len(bot.sent), 2)
        self.assertIn(booking.service_title, bot.sent[0][1])
        self.assertEqual(bot.sent[0][0], 777)

        again = await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="Москва, студия 12")
        self.assertEqual(again, 0)

    async def test_cancelled_booking_is_not_reminded(self):
        booking = await self._booking()
        await repo.set_booking_status(self.db, booking.id, "cancelled_by_client")
        await self.db.execute("UPDATE reminders SET fire_at = 1 WHERE booking_id = ?", (booking.id,))
        bot = FakeBot()
        sent = await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="адрес")
        self.assertEqual(len(bot.sent), 0)
        self.assertEqual(sent, 0)

    async def test_reminder_text_mentions_deadline(self):
        booking = await self._booking()
        await self.db.execute("UPDATE reminders SET fire_at = 1 WHERE booking_id = ?", (booking.id,))
        bot = FakeBot()
        await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="адрес")
        texts_sent = [text for _, text in bot.sent]
        self.assertTrue(any("Завтра" in text for text in texts_sent))


class RepeatReminderTests(DbTestCase):
    """«Пора обновить» планируется после визита и приходит уже по статусу done."""

    async def _done_booking(self):
        booking = await svc.create_booking(
            self.db,
            tg_id=777,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=at(self.day, 600),
            comment=None,
            requires_approval=False,
        )
        await svc.mark_done(self.db, booking_id=booking.id)
        return booking

    async def test_done_schedules_repeat_in_six_weeks(self):
        booking = await self._done_booking()

        row = await self.db.fetchone(
            "SELECT * FROM reminders WHERE booking_id = ? AND kind = 'repeat'", (booking.id,)
        )
        assert row is not None
        self.assertEqual(row["fire_at"], at(self.day, 600) + 6 * 7 * 86400)
        self.assertEqual(row["cancelled"], 0)
        self.assertIsNone(row["sent_at"])

    async def test_repeat_text_shows_weeks_and_service(self):
        booking = await self._done_booking()

        text = reminder_text(
            "repeat", booking, TZ, cancel_hours=12, address="адрес", weeks=6
        )

        assert text is not None
        self.assertIn("6 недель", text)
        self.assertIn(booking.service_title, text)

    async def test_zero_weeks_disables_repeat(self):
        await repo.set_setting(self.db, "repeat_weeks", "0")
        booking = await self._done_booking()

        row = await self.db.fetchone(
            "SELECT * FROM reminders WHERE booking_id = ? AND kind = 'repeat'", (booking.id,)
        )
        self.assertIsNone(row)

    async def test_repeat_arrives_for_done_booking(self):
        booking = await self._done_booking()
        await self.db.execute(
            "UPDATE reminders SET fire_at = 1 WHERE booking_id = ? AND kind = 'repeat'",
            (booking.id,),
        )

        bot = FakeBot()
        sent = await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="адрес")

        self.assertEqual(sent, 1)
        self.assertEqual(bot.sent[0][0], 777)
        self.assertIn("с визита", bot.sent[0][1])
        self.assertIn(booking.service_title, bot.sent[0][1])
        row = await self.db.fetchone(
            "SELECT sent_at FROM reminders WHERE booking_id = ? AND kind = 'repeat'",
            (booking.id,),
        )
        assert row is not None
        self.assertIsNotNone(row["sent_at"])

    async def test_repeat_is_skipped_if_visit_is_not_done(self):
        booking = await self._booking_confirmed()
        await self.db.execute(
            "INSERT INTO reminders(booking_id, kind, fire_at) VALUES(?, 'repeat', 1)",
            (booking.id,),
        )

        bot = FakeBot()
        sent = await process_due(self.db, bot, tz=TZ, cancel_hours=12, address="адрес")

        self.assertEqual(sent, 0)
        self.assertEqual(bot.sent, [])

    async def _booking_confirmed(self):
        return await svc.create_booking(
            self.db,
            tg_id=777,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=at(self.day, 600),
            comment=None,
            requires_approval=False,
        )
