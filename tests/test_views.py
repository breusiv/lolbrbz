from __future__ import annotations

from bot import repo, views
from bot.keyboards import common as kb
from bot.services import booking as svc
from bot.timeutil import tz_of

from .base import DbTestCase, TZ, at


class ViewTests(DbTestCase):
    async def _booking(self):
        return await svc.create_booking(
            self.db,
            tg_id=555,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=at(self.day, 600),
            comment="образ под фотосессию",
            requires_approval=False,
        )

    async def test_booking_texts_render(self):
        booking = await self._booking()
        card = views.booking_card(booking, TZ, "Москва, студия 12")
        self.assertIn(self.service.title, card)
        self.assertIn("Москва", card)

        master = views.master_card(booking, TZ)
        self.assertIn("Анна", master)
        self.assertIn("фотосессию", master)

        listing = views.my_bookings_text([booking], TZ)
        self.assertIn("Ваши записи", listing)

    async def test_price_text(self):
        services = await repo.list_services(self.db)
        text = views.price_text(services)
        self.assertIn("Дневной макияж", text)

    async def test_keyboards_build(self):
        booking = await self._booking()
        services = await repo.list_services(self.db)
        markups = [
            kb.main_menu(),
            kb.main_menu(is_master=True),
            kb.back_menu(),
            kb.services_kb(services),
            kb.days_kb([(self.day, 3)], offset=14, has_more=True),
            kb.slots_kb([at(self.day, 600)], TZ, prefix="slot"),
            kb.consent_kb(),
            kb.comment_kb(),
            kb.confirm_kb(),
            kb.booking_actions_kb(booking.id),
            kb.cancel_confirm_kb(booking.id),
            kb.my_bookings_kb([booking], TZ),
            kb.master_booking_kb(booking.id),
            kb.master_menu_kb(),
            kb.news_kb(True),
            kb.news_kb(False),
        ]
        for markup in markups:
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertLessEqual(
                        len(button.callback_data.encode("utf-8")), 64, button.callback_data
                    )

    async def test_booking_card_contains_price(self):
        booking = await self._booking()
        card = views.booking_card(booking, TZ, "адрес")
        self.assertIn("₽", card)

    async def test_days_screen_builds_from_real_availability(self):
        """Регрессия: экран выбора дня падал, потому что в кнопки уходил список слотов вместо их числа."""
        from datetime import date, timedelta

        from bot.handlers.booking import days_page
        from bot.runtime import load
        from bot.services import booking as svc

        rt = await load(self.db)
        availability = await svc.availability(
            self.db,
            tz=TZ,
            service=self.service,
            days=rt.horizon_days,
            step_min=rt.step_min,
            min_lead_min=rt.lead_min,
        )
        self.assertTrue(availability)

        page, next_offset, has_more = days_page(availability, 0)
        self.assertEqual(len(page), min(14, len(availability)))
        for day, count in page:
            self.assertIsInstance(count, int)
        markup = kb.days_kb(page, offset=next_offset, has_more=has_more)
        self.assertTrue(markup.inline_keyboard)

        availability[date.today() + timedelta(days=60)] = []
        page, _, _ = days_page(availability, 14)
        self.assertTrue(page)
