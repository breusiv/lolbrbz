from __future__ import annotations

from bot import texts
from bot.config import Config
from bot.handlers import master

from .base import DbTestCase, TZ, at
from .test_flow import FakeBot, FakeCallback

OWNER_ID = 500_500
MASTER_ID = 700_700

PAGE_SIZE = master.CLIENTS_PAGE_SIZE


class ClientsListTests(DbTestCase):
    """Раздел «Список клиентов» — только для владельца, с пагинацией."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = Config(
            bot_token="test",
            master_tg_id=MASTER_ID,
            master_ids=(MASTER_ID,),
            owner_ids=(OWNER_ID,),
            master_name="Ксения",
            master_address="Адрес",
            db_path=self.db.path,
        )
        self.bot = FakeBot()

    async def _make_client(
        self, tg_id: int, name: str, phone: str | None, username: str | None
    ) -> int:
        from bot import repo

        return await repo.upsert_client(
            self.db, tg_id=tg_id, username=username, first_name=name, name=name, phone=phone
        )

    async def test_owner_sees_list_button_regular_master_does_not(self):
        from bot.keyboards import common as kb

        owner_callbacks = [
            button.callback_data
            for row in kb.master_menu_kb(show_owner_tools=True).inline_keyboard
            for button in row
        ]
        master_callbacks = [
            button.callback_data
            for row in kb.master_menu_kb(show_owner_tools=False).inline_keyboard
            for button in row
        ]
        self.assertIn("crm:page:0", owner_callbacks)
        self.assertNotIn("crm:page:0", master_callbacks)

    async def test_first_page_shows_five_to_ten_clients(self):
        for index in range(10):
            await self._make_client(1000 + index, f"Клиент {index}", "+79990000000", None)

        cb = FakeCallback(self.bot, "crm:page:0", OWNER_ID)
        await master.cb_clients_page(cb, self.db, self.cfg)

        text, markup = cb.message.outbox[-1]
        self.assertIn(texts.CLIENTS_LIST_HEADER.replace("<b>", "").replace("</b>", ""), text)
        self.assertIn("Страница 1 из 2", text)
        self.assertIn(f"всего 10", text)

        shown = sum(1 for row in markup.inline_keyboard for b in row if b.callback_data.startswith("crm:card:"))
        self.assertEqual(shown, PAGE_SIZE, "на странице должно быть 8 клиентов")

        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn(f"crm:page:{PAGE_SIZE}", callbacks, "должна быть кнопка «Ещё»")
        self.assertNotIn("crm:page:0", callbacks, "на первой странице нет «Назад»")

    async def test_second_page_has_remaining_and_back(self):
        for index in range(10):
            await self._make_client(2000 + index, f"Клиент {index}", "+79990000000", None)

        cb = FakeCallback(self.bot, f"crm:page:{PAGE_SIZE}", OWNER_ID)
        await master.cb_clients_page(cb, self.db, self.cfg)

        text, markup = cb.message.outbox[-1]
        self.assertIn("Страница 2 из 2", text)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("crm:page:0", callbacks, "должна быть кнопка «Назад»")

    async def test_list_shows_phone_and_telegram(self):
        await self._make_client(3001, "Анна", "+79991234567", "anna")
        await self._make_client(3002, "Мария", None, None)

        cb = FakeCallback(self.bot, "crm:page:0", OWNER_ID)
        await master.cb_clients_page(cb, self.db, self.cfg)

        text = cb.message.outbox[-1][0]
        self.assertIn("Анна", text)
        self.assertIn("+79991234567", text)
        self.assertIn("@anna", text)
        self.assertIn(texts.CLIENTS_LIST_NO_PHONE, text)

    async def test_client_card_has_write_button(self):
        client_id = await self._make_client(4001, "Анна", "+79991234567", "anna")

        cb = FakeCallback(self.bot, f"crm:card:{client_id}:0", OWNER_ID)
        await master.cb_client_contact(cb, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn("Анна", text)
        self.assertIn("+79991234567", text)
        self.assertIn("@anna", text)

        buttons = [button for row in markup.inline_keyboard for button in row]
        self.assertEqual(buttons[0].text, texts.BTN_CLIENTS_WRITE)
        self.assertEqual(buttons[0].url, "https://t.me/anna")
        self.assertIn("crm:page:0", [b.callback_data for b in buttons if b.callback_data])

    async def test_client_without_telegram_has_no_write_button(self):
        client_id = await self._make_client(4002, "Мария", "+79990000000", None)

        cb = FakeCallback(self.bot, f"crm:card:{client_id}:0", OWNER_ID)
        await master.cb_client_contact(cb, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn(texts.CLIENTS_CARD_NO_TG, text)
        urls = [b.url for row in markup.inline_keyboard for b in row if b.url]
        self.assertEqual(urls, [])

    async def test_regular_master_has_no_access(self):
        for data in ("crm:page:0", "crm:card:1:0"):
            cb = FakeCallback(self.bot, data, MASTER_ID)
            if data.startswith("crm:page"):
                await master.cb_clients_page(cb, self.db, self.cfg)
            else:
                await master.cb_client_contact(cb, self.db, self.cfg, TZ)
            self.assertEqual(cb.answered, [texts.NO_ACCESS_CLIENTS], data)
            self.assertEqual(cb.message.outbox, [], data)

    async def test_empty_list_is_explained(self):
        cb = FakeCallback(self.bot, "crm:page:0", OWNER_ID)
        await master.cb_clients_page(cb, self.db, self.cfg)
        self.assertIn(texts.CLIENTS_LIST_EMPTY, cb.message.outbox[-1][0])

    async def test_old_clients_button_redirects_owner_to_list(self):
        """Кнопку «Клиенты» убрали, но старая кнопка в истории должна вести в список."""
        await self._make_client(5001, "Анна", "+79991234567", "anna")

        cb = FakeCallback(self.bot, "mk:clients", OWNER_ID)
        await master.cb_clients_legacy(cb, self.db, self.cfg)

        text = cb.message.outbox[-1][0]
        self.assertIn(texts.CLIENTS_LIST_HEADER.replace("<b>", "").replace("</b>", ""), text)
        self.assertIn("Анна", text)

    async def test_old_clients_button_denied_for_regular_master(self):
        cb = FakeCallback(self.bot, "mk:clients", MASTER_ID)
        await master.cb_clients_legacy(cb, self.db, self.cfg)
        self.assertEqual(cb.answered, [texts.NO_ACCESS_CLIENTS])

    async def test_panel_has_no_clients_button(self):
        from bot.keyboards import common as kb

        callbacks = [
            button.callback_data
            for row in kb.master_menu_kb(show_owner_tools=True).inline_keyboard
            for button in row
        ]
        self.assertNotIn("mk:clients", callbacks)
        self.assertIn("mk:top", callbacks)
        self.assertIn("crm:page:0", callbacks)

    async def test_top_client_card_keeps_history_and_goes_back_to_top(self):
        """Карточка из «Топа» — та же, что в списке: контакты + история + возврат в топ."""
        from bot import repo

        client_id = await self._make_client(6001, "Анна", "+79991234567", "anna")
        await repo.update_client(self.db, client_id, notes="аллергия на тональный крем")
        booking_id = await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=at(self.day, 600),
            ends_at=at(self.day, 690),
            status="done",
            price_cents=450_000,
            comment=None,
        )
        await repo.save_visit(self.db, booking_id, client_id, at(self.day, 600), 450_000)

        cb = FakeCallback(self.bot, f"mk:client:{client_id}", MASTER_ID)
        await master.cb_client(cb, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn("Анна", text)
        self.assertIn("+79991234567", text)
        self.assertIn("@anna", text)
        self.assertIn("4 500 ₽", text)
        self.assertIn("аллергия", text)

        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("mk:top", callbacks)
