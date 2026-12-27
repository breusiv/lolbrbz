from __future__ import annotations

import unittest

from bot import repo
from bot.admin import AdminError, apply, parse_hours, parse_money, parse_weekday, report
from bot.services.slots import Window

from .base import DbTestCase, TZ


class ParsingTests(unittest.TestCase):
    def test_weekday_names_and_numbers(self):
        self.assertEqual(parse_weekday("пн"), 0)
        self.assertEqual(parse_weekday("Вс"), 6)
        self.assertEqual(parse_weekday("3"), 3)
        with self.assertRaises(AdminError):
            parse_weekday("7")
        with self.assertRaises(AdminError):
            parse_weekday("среда-после-обеда")

    def test_hours_single_and_split(self):
        self.assertEqual(parse_hours("09:00-18:00"), [Window(540, 1080)])
        self.assertEqual(
            parse_hours("09:00-13:00, 14:00-18:00"), [Window(540, 780), Window(840, 1080)]
        )

    def test_hours_day_off(self):
        self.assertEqual(parse_hours("-"), [])

    def test_hours_validation(self):
        with self.assertRaises(AdminError):
            parse_hours("18:00-09:00")
        with self.assertRaises(AdminError):
            parse_hours("09.00-18.00")
        with self.assertRaises(AdminError):
            parse_hours("9-18")

    def test_money(self):
        self.assertEqual(parse_money("4500"), 450_000)
        self.assertEqual(parse_money("4 500 ₽"), 450_000)
        self.assertEqual(parse_money("4500,50"), 450_050)
        with self.assertRaises(AdminError):
            parse_money("дорого")


class AdminCommandTests(DbTestCase):
    async def test_price_is_saved_in_cents(self):
        message = await apply(self.db, ["price", "day_makeup", "5 000"], tz=TZ)
        self.assertIn("5 000 ₽", message)
        row = await self.db.fetchone("SELECT price_cents FROM services WHERE code = 'day_makeup'")
        assert row is not None
        self.assertEqual(row["price_cents"], 500_000)

    async def test_price_without_value_shows_current(self):
        message = await apply(self.db, ["price", "day_makeup"], tz=TZ)
        self.assertIn("Дневной макияж", message)
        self.assertIn("4 500 ₽", message)
        self.assertIn("90 мин", message)

    async def test_duration_and_rename(self):
        await apply(self.db, ["duration", "express", "60"], tz=TZ)
        await apply(self.db, ["rename", "express", "Быстрый макияж"], tz=TZ)
        row = await self.db.fetchone(
            "SELECT duration_min, title FROM services WHERE code = 'express'"
        )
        assert row is not None
        self.assertEqual(row["duration_min"], 60)
        self.assertEqual(row["title"], "Быстрый макияж")

    async def test_hide_and_unhide(self):
        await apply(self.db, ["hide", "brows"], tz=TZ)
        self.assertNotIn("brows", [s.code for s in await repo.list_services(self.db)])
        await apply(self.db, ["unhide", "brows"], tz=TZ)
        self.assertIn("brows", [s.code for s in await repo.list_services(self.db)])

    async def test_add_service(self):
        message = await apply(
            self.db, ["add", "glitter", "4500", "60", "Блёстки", "на", "праздник"], tz=TZ
        )
        self.assertIn("Блёстки на праздник", message)

        row = await self.db.fetchone(
            "SELECT title, duration_min, price_cents, is_active FROM services WHERE code = 'glitter'"
        )
        assert row is not None
        self.assertEqual(row["title"], "Блёстки на праздник")
        self.assertEqual(row["duration_min"], 60)
        self.assertEqual(row["price_cents"], 450_000)
        self.assertEqual(row["is_active"], 1)
        self.assertIn("glitter", [s.code for s in await repo.list_services(self.db)])

    async def test_add_rejects_duplicate_code(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["add", "express", "1000", "30", "Дубль"], tz=TZ)

    async def test_add_rejects_bad_code(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["add", "блеск", "1000", "30", "Блеск"], tz=TZ)

    async def test_add_requires_all_arguments(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["add", "glitter", "4500"], tz=TZ)

    async def test_hours_replace_day(self):
        await apply(self.db, ["hours", "пн", "10:00-14:00"], tz=TZ)
        windows = await repo.list_windows(self.db)
        self.assertEqual(windows[0], [Window(600, 840)])

    async def test_hours_can_make_day_off(self):
        await apply(self.db, ["hours", "вс", "-"], tz=TZ)
        windows = await repo.list_windows(self.db)
        self.assertEqual(windows.get(6, []), [])

    async def test_set_setting(self):
        message = await apply(self.db, ["set", "cancel_hours", "24"], tz=TZ)
        self.assertIn("cancel_hours = 24", message)
        self.assertEqual(await repo.get_setting(self.db, "cancel_hours"), "24")

    async def test_set_bool_setting(self):
        await apply(self.db, ["set", "auto_confirm", "да"], tz=TZ)
        self.assertEqual(await repo.get_setting(self.db, "auto_confirm"), "1")

    async def test_unknown_setting_is_rejected(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["set", "что_нибудь", "1"], tz=TZ)

    async def test_unknown_command_is_rejected(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["удали_всё"], tz=TZ)

    async def test_time_off_is_added(self):
        message = await apply(self.db, ["off", "2026-12-31", "10:00", "16:00", "отпуск"], tz=TZ)
        self.assertIn("отпуск", message)
        row = await self.db.fetchone("SELECT reason FROM time_off ORDER BY id DESC LIMIT 1")
        assert row is not None
        self.assertEqual(row["reason"], "отпуск")

    async def test_bad_date_is_rejected(self):
        with self.assertRaises(AdminError):
            await apply(self.db, ["off", "31.12.2026", "10:00", "16:00"], tz=TZ)

    async def test_report_shows_current_state(self):
        text = await report(self.db, TZ)
        self.assertIn("day_makeup", text)
        self.assertIn("Дневной макияж", text)
        self.assertIn("4 500 ₽", text)
        self.assertIn("Рабочие часы", text)
        self.assertIn("auto_confirm", text)
