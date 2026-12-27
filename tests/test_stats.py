from __future__ import annotations

from bot import repo
from bot.services import booking as svc
from bot.stats import collect, format_report
from bot.timeutil import now_ts

from .base import DbTestCase, at


class StatsTests(DbTestCase):
    async def test_empty_database_report(self):
        stats = collect(self.db.conn)
        self.assertEqual(stats["users_total"], 0)
        report = format_report(stats)
        self.assertIn("Заявки: 0", report)
        self.assertIn("Записей пока нет", report)

    async def test_counts_users_bookings_and_revenue(self):
        await svc.create_booking(
            self.db,
            tg_id=555,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=at(self.day, 600),
            comment=None,
            requires_approval=False,
        )
        row = await self.db.fetchone("SELECT id FROM bookings ORDER BY id DESC LIMIT 1")
        assert row is not None
        await svc.mark_done(self.db, booking_id=row["id"])

        stats = collect(self.db.conn, now=now_ts())
        self.assertEqual(stats["users_total"], 1)
        self.assertEqual(stats["users_new_7"], 1)
        self.assertEqual(stats["clients_with_booking"], 1)
        self.assertEqual(stats["by_status"].get("done"), 1)
        self.assertGreater(stats["revenue_cents"], 0)

        report = format_report(stats)
        self.assertIn("1 из 1 (100%)", report)
        self.assertIn("состоялось 1", report)
        self.assertIn("₽", report)

    async def test_new_users_window_ignores_old_rows(self):
        user_id = await repo.upsert_user(self.db, 777, "old", "Старый")
        await self.db.execute(
            "UPDATE users SET created_at = ? WHERE id = ?", (now_ts() - 40 * 86400, user_id)
        )
        stats = collect(self.db.conn)
        self.assertEqual(stats["users_total"], 1)
        self.assertEqual(stats["users_new_7"], 0)
        self.assertEqual(stats["users_new_30"], 0)
