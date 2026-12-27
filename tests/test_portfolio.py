from __future__ import annotations

from bot import repo, texts
from bot.handlers import reviews

from .base import DbTestCase, TZ, at
from .test_flow import CLIENT_ID, FakeBot, FakeCallback

CLIENT_TG = 990_001


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class PortfolioTests(DbTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.services = await repo.list_services(self.db)
        self.bot = FakeBot()
        self.client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT_TG,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone=None,
        )

    async def _work(
        self,
        service,
        start: int,
        *,
        public: bool = True,
        before: str | None = "BEFORE",
        after: str | None = "AFTER",
    ) -> int:
        booking_id = await repo.create_booking_row(
            self.db,
            client_id=self.client_id,
            service_id=service.id,
            starts_at=start,
            ends_at=start + 3600,
            status="done",
            price_cents=service.price_cents,
            comment=None,
        )
        await repo.save_visit(self.db, booking_id, self.client_id, start, service.price_cents)
        if before:
            await repo.set_visit_photo(self.db, booking_id, "before", before)
        if after:
            await repo.set_visit_photo(self.db, booking_id, "after", after)
        await repo.set_visit_public(self.db, booking_id, public)
        return booking_id

    async def test_albums_group_by_service_and_skip_unpublished(self):
        first, second = self.services[0], self.services[1]
        await self._work(first, at(self.day, 600))
        await self._work(first, at(self.day, 780))
        await self._work(second, at(self.day, 960))
        await self._work(second, at(self.day, 1140), public=False)

        albums = await repo.list_public_work_albums(self.db)
        by_id = {row["service_id"]: row for row in albums}
        self.assertEqual(by_id[first.id]["works_count"], 2)
        self.assertEqual(by_id[second.id]["works_count"], 1)

    async def test_portfolio_shows_album_buttons(self):
        first, second = self.services[0], self.services[1]
        await self._work(first, at(self.day, 600))
        await self._work(second, at(self.day, 780))

        cb = FakeCallback(self.bot, "menu:portfolio", CLIENT_ID)
        await reviews.cb_portfolio(cb, self.db)

        text, markup = cb.message.outbox[-1]
        self.assertEqual(text, texts.WORKS_HEADER)
        self.assertIn(f"pf:album:{first.id}", callbacks(markup))
        self.assertIn(f"pf:album:{second.id}", callbacks(markup))

    async def test_album_sends_only_its_photos(self):
        first, second = self.services[0], self.services[1]
        await self._work(first, at(self.day, 600), before="F_BEFORE", after="F_AFTER")
        await self._work(second, at(self.day, 780), before="S_BEFORE", after="S_AFTER")

        cb = FakeCallback(self.bot, f"pf:album:{first.id}", CLIENT_ID)
        await reviews.cb_album(cb, self.db, TZ)

        self.assertEqual(self.bot.photos_to(CLIENT_ID), ["F_BEFORE", "F_AFTER"])
        header, _ = cb.message.outbox[-1]
        self.assertEqual(
            header,
            texts.PORTFOLIO_ALBUM_HEADER.format(service=first.title, count=1),
        )

    async def test_empty_portfolio_is_explained(self):
        cb = FakeCallback(self.bot, "menu:portfolio", CLIENT_ID)
        await reviews.cb_portfolio(cb, self.db)

        self.assertEqual(cb.message.outbox[-1][0], texts.WORKS_EMPTY)

    async def test_empty_album_is_explained(self):
        cb = FakeCallback(self.bot, f"pf:album:{self.services[0].id}", CLIENT_ID)
        await reviews.cb_album(cb, self.db, TZ)

        self.assertEqual(cb.message.outbox[-1][0], texts.PORTFOLIO_ALBUM_EMPTY)

    async def test_old_works_button_opens_portfolio(self):
        await self._work(self.services[0], at(self.day, 600))

        cb = FakeCallback(self.bot, "menu:works", CLIENT_ID)
        await reviews.cb_portfolio(cb, self.db)

        text, markup = cb.message.outbox[-1]
        self.assertEqual(text, texts.WORKS_HEADER)
        self.assertIn(f"pf:album:{self.services[0].id}", callbacks(markup))

    async def test_service_filter_limits_repo_results(self):
        first, second = self.services[0], self.services[1]
        await self._work(first, at(self.day, 600))
        await self._work(second, at(self.day, 780))

        works = await repo.list_public_works(self.db, service_id=first.id)

        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]["service_title"], first.title)
