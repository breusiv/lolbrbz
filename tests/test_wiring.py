from __future__ import annotations

import unittest

try:
    import aiogram  # noqa: F401

    HAS_AIOGRAM = True
except ImportError:  # pragma: no cover
    HAS_AIOGRAM = False


@unittest.skipUnless(HAS_AIOGRAM, "aiogram не установлен: pip install -r requirements.txt")
class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_modules_import(self):
        import bot.bootstrap  # noqa: F401
        import bot.config  # noqa: F401
        import bot.reminders  # noqa: F401
        import bot.views  # noqa: F401
        from bot.handlers import booking, common, fallback, master, my, screenshots  # noqa: F401

    async def test_dispatcher_assembles(self):
        """Роутеры собраны в правильном порядке (сам Dispatcher живёт в test_routing)."""
        from bot.main import routers

        routers_list = routers()
        names = [router.name for router in routers_list]
        self.assertEqual(names[-1], "fallback", "fallback должен быть последним")
        self.assertIn("screenshots", names)

        messages = sum(len(router.message.handlers) for router in routers_list)
        callbacks = sum(len(router.callback_query.handlers) for router in routers_list)
        self.assertGreaterEqual(messages, 4)
        self.assertGreaterEqual(callbacks, 10)

    async def test_screenshots_router_goes_before_booking(self):
        """Регрессия: фото мастера перехватывал клиентский обработчик из booking."""
        from bot.main import routers

        names = [router.name for router in routers()]
        self.assertLess(
            names.index("screenshots"), names.index("booking"), "скриншоты должны идти раньше"
        )

    async def test_booking_router_has_no_photo_handler(self):
        """Скрины ловит только общий обработчик — иначе он снова перехватит чек мастера."""
        from bot.handlers import booking, master, screenshots

        self.assertFalse(hasattr(booking, "payment_proof"))
        self.assertFalse(hasattr(master, "on_refund_proof"))
        self.assertTrue(hasattr(screenshots, "on_screenshot"))

    async def test_main_builds_without_network(self):
        """main() без токена должен падать предсказуемо, а не из-за ошибки импорта."""
        from bot.config import Config

        cfg = Config(bot_token="", master_tg_id=0)
        with self.assertRaises(SystemExit):
            cfg.require_runtime()
