from __future__ import annotations

from bot import repo, views
from bot.texts import MY_BOOKINGS_EMPTY
from bot.timeutil import money

from .base import DbTestCase, TZ, at

CLIENT_TG = 555


class ClientUpsertTests(DbTestCase):
    async def _upsert(self, name: str, phone: str | None) -> int:
        return await repo.upsert_client(
            self.db,
            tg_id=CLIENT_TG,
            username="anna",
            first_name="Анна",
            name=name,
            phone=phone,
        )

    async def test_new_client_is_created(self):
        client_id = await self._upsert("Анна", "+79991234567")
        client = await repo.get_client(self.db, client_id)
        assert client is not None
        self.assertEqual(client.name, "Анна")
        self.assertEqual(client.phone, "+79991234567")

    async def test_existing_client_is_updated_in_place(self):
        first = await self._upsert("Анна", "+79991234567")
        second = await self._upsert("Анна Петрова", "+79990001122")

        self.assertEqual(first, second, "тот же telegram_id — тот же client_id")
        client = await repo.get_client(self.db, first)
        assert client is not None
        self.assertEqual(client.name, "Анна Петрова")
        self.assertEqual(client.phone, "+79990001122")
        self.assertEqual(await self.db.scalar("SELECT COUNT(*) FROM clients"), 1)


class ClientStatsTests(DbTestCase):
    async def _client_and_booking(self, tg_id: int, start: int, status: str) -> tuple[int, int]:
        client_id = await repo.upsert_client(
            self.db,
            tg_id=tg_id,
            username=f"user{tg_id}",
            first_name="Клиент",
            name=f"Клиент {tg_id}",
            phone="+79991234567",
        )
        booking_id = await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=start,
            ends_at=start + 3600,
            status=status,
            price_cents=self.service.price_cents,
            comment=None,
        )
        return client_id, booking_id

    async def test_stats_count_bookings_visits_and_money(self):
        client_id, _ = await self._client_and_booking(CLIENT_TG, at(self.day, 600), "done")
        await self._client_and_booking(CLIENT_TG, at(self.day, 780), "cancelled_by_client")

        stats = await repo.client_stats(self.db, client_id)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["visits"], 1)
        self.assertEqual(stats["spent_cents"], self.service.price_cents)
        self.assertEqual(stats["last_visit_at"], at(self.day, 600))

    async def test_stats_are_zero_without_bookings(self):
        client_id = await repo.upsert_client(
            self.db, tg_id=CLIENT_TG, username=None, first_name="Анна", name="Анна", phone=None
        )
        stats = await repo.client_stats(self.db, client_id)
        self.assertEqual(stats["total"], 0)
        self.assertEqual(stats["visits"], 0)
        self.assertIsNone(stats["last_visit_at"])
        self.assertEqual(stats["spent_cents"], 0)

    async def test_top_clients_are_ordered_by_visits(self):
        popular, _ = await self._client_and_booking(111, at(self.day, 600), "done")
        rare, _ = await self._client_and_booking(222, at(self.day, 780), "done")
        await repo.register_visit(self.db, popular, at(self.day, 600))
        await repo.register_visit(self.db, popular, at(self.day, 600))
        await repo.register_visit(self.db, rare, at(self.day, 780))

        rows = await repo.top_clients(self.db, limit=10)
        self.assertEqual([row["client_id"] for row in rows], [popular, rare])
        self.assertEqual(rows[0]["visits_count"], 2)

    async def test_top_clients_skips_clients_without_visits(self):
        await self._client_and_booking(CLIENT_TG, at(self.day, 600), "confirmed")
        self.assertEqual(await repo.top_clients(self.db, limit=10), [])


class StatsViewTests(DbTestCase):
    async def test_client_listing_shows_stats(self):
        stats = {"total": 3, "visits": 2, "last_visit_at": at(self.day, 600), "spent_cents": 900_000}
        text = views.my_bookings_text([], TZ, stats)

        self.assertIn("Всего записей: 3", text)
        self.assertIn("визитов: 2", text)
        self.assertIn(money(900_000), text)

    async def test_client_listing_without_stats_stays_empty(self):
        self.assertEqual(views.my_bookings_text([], TZ), MY_BOOKINGS_EMPTY)

    async def test_top_clients_text(self):
        await repo.upsert_client(
            self.db, tg_id=CLIENT_TG, username=None, first_name="Анна", name="Анна", phone=None
        )
        client = await repo.get_client_by_tg(self.db, CLIENT_TG)
        assert client is not None
        await self.db.execute(
            "UPDATE clients SET visits_count = 4, last_visit_at = ? WHERE id = ?",
            (at(self.day, 600), client.id),
        )
        await repo.create_booking_row(
            self.db,
            client_id=client.id,
            service_id=self.service.id,
            starts_at=at(self.day, 600),
            ends_at=at(self.day, 690),
            status="done",
            price_cents=450_000,
            comment=None,
        )

        rows = await repo.top_clients(self.db, limit=5)
        text = views.top_clients_text(rows, TZ)
        self.assertIn("Топ клиентов", text)
        self.assertIn("Анна", text)
        self.assertIn("4 виз.", text)
        self.assertIn(money(450_000), text)

    async def test_empty_top_is_explained(self):
        self.assertIn("Пока нет завершённых визитов", views.top_clients_text([], TZ))
