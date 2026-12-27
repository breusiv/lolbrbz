from __future__ import annotations

import asyncio

from bot import repo
from bot.services import booking as svc
from bot.timeutil import tz_of

from .base import DbTestCase, at

TZ = tz_of("Europe/Moscow")


async def _book(db, service, start, tg_id=1, name="Аня"):
    return await svc.create_booking(
        db,
        tg_id=tg_id,
        username=f"user{tg_id}",
        first_name=name,
        name=name,
        phone="+79991234567",
        service=service,
        starts_at=start,
        comment=None,
        requires_approval=False,
    )


class CreateBookingTests(DbTestCase):
    async def test_creates_confirmed_booking_with_buffer(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual(booking.ends_at, start + (self.service.duration_min + self.service.buffer_min) * 60)
        self.assertEqual(booking.price_cents, self.service.price_cents)

    async def test_slot_disappears_from_availability(self):
        start = at(self.day, 600)
        await _book(self.db, self.service, start)
        slots = await svc.slots_for_day(
            self.db, tz=TZ, service=self.service, day=self.day, step_min=30, min_lead_min=0,
        )
        self.assertNotIn(start, slots)

    async def test_double_booking_same_slot_rejected(self):
        start = at(self.day, 600)
        await _book(self.db, self.service, start, tg_id=1)
        with self.assertRaises(svc.SlotTaken):
            await _book(self.db, self.service, start, tg_id=2)

    async def test_race_only_one_wins(self):
        start = at(self.day, 660)
        results = await asyncio.gather(
            *[_book(self.db, self.service, start, tg_id=tg) for tg in range(10, 14)],
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, Exception)]
        self.assertEqual(len(errors), 3)
        self.assertTrue(all(isinstance(e, svc.SlotTaken) for e in errors))
        self.assertEqual(await self.db.scalar("SELECT COUNT(*) FROM bookings"), 1)

    async def test_past_slot_rejected(self):
        with self.assertRaises(svc.BookingDenied):
            await _book(self.db, self.service, 1000)

    async def test_reminders_planned(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        rows = await self.db.fetchall(
            "SELECT kind, fire_at FROM reminders WHERE booking_id = ? ORDER BY fire_at", (booking.id,)
        )
        self.assertEqual([row["kind"] for row in rows], ["d1", "h2"])
        self.assertEqual(rows[0]["fire_at"], start - 86400)
        self.assertEqual(rows[1]["fire_at"], start - 7200)


class CancelTests(DbTestCase):
    async def test_client_can_cancel_early(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        cancelled = await svc.cancel_booking(
            self.db, booking_id=booking.id, by="client", cancel_hours=12, now=start - 13 * 3600
        )
        self.assertEqual(cancelled.status, "cancelled_by_client")

    async def test_client_can_cancel_late_with_penalty(self):
        """Поздняя отмена не запрещена: она снимает запись, но предоплата остаётся штрафом."""
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        cancelled = await svc.cancel_booking(
            self.db, booking_id=booking.id, by="client", cancel_hours=12, now=start - 3600
        )
        self.assertEqual(cancelled.status, "cancelled_by_client")

    async def test_master_can_cancel_anytime(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        cancelled = await svc.cancel_booking(
            self.db, booking_id=booking.id, by="master", cancel_hours=12, now=start - 60
        )
        self.assertEqual(cancelled.status, "cancelled_by_master")

    async def test_cancel_frees_slot_and_stops_reminders(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        await svc.cancel_booking(
            self.db, booking_id=booking.id, by="client", cancel_hours=12, now=start - 13 * 3600
        )
        slots = await svc.slots_for_day(
            self.db, tz=TZ, service=self.service, day=self.day,
            step_min=30, min_lead_min=0,
        )
        self.assertIn(start, slots)
        pending = await self.db.scalar(
            "SELECT COUNT(*) FROM reminders WHERE booking_id = ? AND cancelled = 0", (booking.id,)
        )
        self.assertEqual(pending, 0)

    async def test_double_cancel_rejected(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        await svc.cancel_booking(self.db, booking_id=booking.id, by="master", cancel_hours=12)
        with self.assertRaises(svc.BookingDenied):
            await svc.cancel_booking(self.db, booking_id=booking.id, by="master", cancel_hours=12)


class MoveTests(DbTestCase):
    async def test_request_does_not_change_time_until_approved(self):
        """Клиент просит перенос — запись остаётся на старом месте."""
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        new_start = at(self.day, 780)

        request_id = await svc.request_move(
            self.db, booking=booking, new_start=new_start, service=self.service
        )

        still = await repo.get_booking(self.db, booking.id)
        assert still is not None
        self.assertEqual(still.starts_at, start)

        request = await repo.get_move_request(self.db, request_id)
        assert request is not None
        self.assertEqual(request["status"], "pending")
        self.assertEqual(request["new_starts_at"], new_start)

    async def test_approval_updates_time(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        new_start = at(self.day, 780)
        request_id = await svc.request_move(
            self.db, booking=booking, new_start=new_start, service=self.service
        )

        moved, _ = await svc.approve_move(self.db, request_id=request_id)
        self.assertEqual(moved.id, booking.id, "запись та же, меняется только время")
        self.assertEqual(moved.starts_at, new_start)

        request = await repo.get_move_request(self.db, request_id)
        assert request is not None
        self.assertEqual(request["status"], "approved")
        pending = await self.db.scalar(
            "SELECT COUNT(*) FROM reminders WHERE booking_id = ? AND cancelled = 0", (booking.id,)
        )
        self.assertEqual(pending, 2, "напоминания должны пересоздаться на новое время")

    async def test_decline_keeps_old_time(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        request_id = await svc.request_move(
            self.db, booking=booking, new_start=at(self.day, 780), service=self.service
        )

        kept, _ = await svc.decline_move(self.db, request_id=request_id)
        self.assertEqual(kept.starts_at, start)

        request = await repo.get_move_request(self.db, request_id)
        assert request is not None
        self.assertEqual(request["status"], "declined")

    async def test_request_to_taken_slot_rejected(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start, tg_id=1)
        await _book(self.db, self.service, at(self.day, 780), tg_id=2)

        with self.assertRaises(svc.SlotTaken):
            await svc.request_move(
                self.db, booking=booking, new_start=at(self.day, 780), service=self.service
            )
        still = await repo.get_booking(self.db, booking.id)
        assert still is not None
        self.assertEqual(still.status, "confirmed")

    async def test_new_request_cancels_previous(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        first = await svc.request_move(
            self.db, booking=booking, new_start=at(self.day, 780), service=self.service
        )
        second = await svc.request_move(
            self.db, booking=booking, new_start=at(self.day, 840), service=self.service
        )

        old = await repo.get_move_request(self.db, first)
        assert old is not None
        self.assertEqual(old["status"], "cancelled")
        new = await repo.get_move_request(self.db, second)
        assert new is not None
        self.assertEqual(new["status"], "pending")

    async def test_double_approval_rejected(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        request_id = await svc.request_move(
            self.db, booking=booking, new_start=at(self.day, 780), service=self.service
        )
        await svc.approve_move(self.db, request_id=request_id)

        with self.assertRaises(svc.BookingDenied):
            await svc.approve_move(self.db, request_id=request_id)

    async def test_client_can_move_own_booking_only(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start, tg_id=1)
        foreign = await repo.get_booking_for_client(self.db, booking.id, tg_id=99)
        self.assertIsNone(foreign)


class VisitTests(DbTestCase):
    async def test_mark_done_updates_client_stats(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        await svc.mark_done(self.db, booking_id=booking.id)
        done = await repo.get_booking(self.db, booking.id)
        assert done is not None
        self.assertEqual(done.status, "done")
        client = await repo.get_client(self.db, booking.client_id)
        assert client is not None
        self.assertEqual(client.visits_count, 1)
        self.assertEqual(client.last_visit_at, start)

    async def test_no_show_counter(self):
        start = at(self.day, 600)
        booking = await _book(self.db, self.service, start)
        await svc.mark_no_show(self.db, booking_id=booking.id)
        client = await repo.get_client(self.db, booking.client_id)
        assert client is not None
        self.assertEqual(client.no_show_count, 1)
