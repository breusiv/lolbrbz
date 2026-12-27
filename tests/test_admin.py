from __future__ import annotations

import unittest
from pathlib import Path

from bot import texts
from bot.config import Config, parse_tg_ids
from bot.handlers import master
from bot.services import notify

from .base import TZ, at
from .test_flow import CLIENT_ID, MASTER_ID, FakeBot, FakeCallback, FakeMessage, FlowTestCase

SECOND_MASTER_ID = 777
OWNER_ONLY_ID = 371_728_389
BOOKING_MASTER_ID = 769_673_058


class ConfigParsingTests(unittest.TestCase):
    def test_single_id(self):
        self.assertEqual(parse_tg_ids("371728389"), (371728389,))

    def test_several_ids_with_any_separators(self):
        self.assertEqual(parse_tg_ids("111, 222 333;444\n555"), (111, 222, 333, 444, 555))

    def test_duplicates_and_garbage_are_dropped(self):
        self.assertEqual(parse_tg_ids("111, 111, abc, -5, 0, ,"), (111,))

    def test_empty_string(self):
        self.assertEqual(parse_tg_ids(""), ())

    def test_one_master_is_backward_compatible(self):
        cfg = Config(bot_token="t", master_tg_id=MASTER_ID)
        self.assertEqual(cfg.master_ids, (MASTER_ID,))
        self.assertTrue(cfg.is_master(MASTER_ID))
        self.assertFalse(cfg.is_master(CLIENT_ID))

    def test_owner_defaults_to_master(self):
        """Старый .env без OWNER_TG_ID: владельцем считается мастер."""
        cfg = Config(bot_token="t", master_tg_id=MASTER_ID)
        self.assertEqual(cfg.owner_ids, (MASTER_ID,))
        self.assertTrue(cfg.is_owner(MASTER_ID))

    def test_owner_and_master_are_different_roles(self):
        cfg = Config(
            bot_token="t",
            master_tg_id=BOOKING_MASTER_ID,
            master_ids=(BOOKING_MASTER_ID,),
            owner_ids=(OWNER_ONLY_ID, BOOKING_MASTER_ID),
        )
        self.assertTrue(cfg.is_owner(OWNER_ONLY_ID))
        self.assertFalse(cfg.is_master(OWNER_ONLY_ID))
        self.assertTrue(cfg.is_owner(BOOKING_MASTER_ID))
        self.assertTrue(cfg.is_master(BOOKING_MASTER_ID))

    def test_load_reads_owner_line(self):
        env = Path(".test-tmp") / "config" / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        try:
            env.write_text(
                "BOT_TOKEN=t\nMASTER_TG_ID=222\nOWNER_TG_ID=111, 222\n", encoding="utf-8"
            )
            cfg = Config.load(env)
        finally:
            env.unlink(missing_ok=True)
        self.assertEqual(cfg.master_ids, (222,))
        self.assertEqual(cfg.owner_ids, (111, 222))

    def test_several_masters(self):
        cfg = Config(bot_token="t", master_tg_id=MASTER_ID, master_ids=(MASTER_ID, SECOND_MASTER_ID))
        self.assertTrue(cfg.is_master(MASTER_ID))
        self.assertTrue(cfg.is_master(SECOND_MASTER_ID))
        self.assertFalse(cfg.is_master(CLIENT_ID))

    def test_load_reads_list_from_env_file(self):
        env = Path(".test-tmp") / "config" / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        try:
            env.write_text(
                "BOT_TOKEN=t\nMASTER_TG_ID=111, 222\nMASTER_NAME=Ксения\n", encoding="utf-8"
            )
            cfg = Config.load(env)
        finally:
            env.unlink(missing_ok=True)
        self.assertEqual(cfg.master_ids, (111, 222))
        self.assertEqual(cfg.master_tg_id, 111)
        self.assertEqual(cfg.master_name, "Ксения")

    def test_runtime_requires_at_least_one_master(self):
        with self.assertRaises(SystemExit):
            Config(bot_token="t", master_ids=()).require_runtime()

    def test_owner_alone_is_enough_to_start(self):
        """Хватает OWNER_TG_ID: владелец — тоже мастер."""
        Config(bot_token="t", master_ids=(), owner_ids=(111,)).require_runtime()


class BroadcastTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_to_every_master_once(self):
        bot = FakeBot()
        delivered = await notify.broadcast(bot, [1, 2, 1], "заявка")
        self.assertEqual(delivered, 2)
        self.assertEqual(bot.texts_to(1), ["заявка"])
        self.assertEqual(bot.texts_to(2), ["заявка"])


class MultiMasterFlowTests(FlowTestCase):
    """Второй человек в MASTER_TG_ID видит заявки и может их обрабатывать."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from bot import repo

        await repo.set_setting(self.db, "auto_confirm", "0")
        self.cfg = Config(
            bot_token="test",
            master_tg_id=MASTER_ID,
            master_ids=(MASTER_ID, SECOND_MASTER_ID),
            master_name="Мария",
            master_address="Москва, студия 12",
            db_path=self.db.path,
        )

    async def test_booking_card_reaches_both_masters(self):
        await self._go_to_confirm(at(self.day, 600))
        from bot.handlers import booking

        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "pending")
        for master_id in (MASTER_ID, SECOND_MASTER_ID):
            texts_to_master = self.bot.texts_to(master_id)
            self.assertTrue(
                any("Заявка на запись" in text for text in texts_to_master),
                f"мастеру {master_id} не пришла заявка",
            )

    async def test_second_master_confirms_booking(self):
        await self._go_to_confirm(at(self.day, 600))
        from bot.handlers import booking

        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )
        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        assert row is not None

        cb = FakeCallback(self.bot, f"mk:ok:{row['id']}", SECOND_MASTER_ID)
        await master.cb_confirm(cb, self.db, self.cfg, TZ)

        from bot import repo

        updated = await repo.get_booking(self.db, row["id"])
        assert updated is not None
        self.assertEqual(updated.status, "confirmed")

    async def test_stranger_has_no_access_to_panel(self):
        cb = FakeCallback(self.bot, "mk:today", CLIENT_ID)
        await master.cb_today(cb, self.db, self.cfg, TZ)

        self.assertEqual(cb.answered, [texts.NO_ACCESS])
        self.assertEqual(cb.message.outbox, [])

    async def test_id_command_is_gone(self):
        from bot.handlers import common

        self.assertFalse(hasattr(common, "cmd_id"), "/id убран из бота")
        self.assertFalse(hasattr(texts, "MY_ID"))


YET_ANOTHER_ID = 4242


class MastersManagementTests(FlowTestCase):
    """Мастеров добавляет только владелец (тот, кто прописан в .env)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # владелец — только MASTER_ID; остальные мастера добавляются через бота
        self.cfg = Config(
            bot_token="test",
            master_tg_id=MASTER_ID,
            master_name="Мария",
            master_address="Москва, студия 12",
            db_path=self.db.path,
        )

    async def _add_helper(self, tg_id: int = YET_ANOTHER_ID) -> None:
        from bot import repo

        await repo.add_master(self.db, tg_id, added_by=MASTER_ID)

    def _shared_message(self, user_id: int, author: int, name: str = "Иван"):
        from types import SimpleNamespace

        message = FakeMessage(self.bot, author)
        message.users_shared = SimpleNamespace(
            users=[
                SimpleNamespace(
                    user_id=user_id, first_name=name, last_name="", username=f"user{user_id}"
                )
            ]
        )
        return message

    async def _add_via_contacts(self, user_id: int, name: str) -> None:
        """Полный путь добавления: выбор человека → ввод имени."""
        message = self._shared_message(user_id, MASTER_ID, name="Подсказка")
        await master.on_users_shared(message, self.state, self.db, self.cfg)

        name_message = FakeMessage(self.bot, MASTER_ID)
        name_message.text = name
        await master.on_master_name(name_message, self.state, self.db, self.cfg)

    async def test_owner_adds_master_via_contacts(self):
        from bot import repo

        message = self._shared_message(YET_ANOTHER_ID, MASTER_ID)
        await master.on_users_shared(message, self.state, self.db, self.cfg)
        # имя спрашивается отдельным шагом, с подсказкой из Telegram
        prompt = " ".join(text for text, _ in message.outbox)
        self.assertIn("Как записать мастера", prompt)

        name_message = FakeMessage(self.bot, MASTER_ID)
        name_message.text = "Иван"
        await master.on_master_name(name_message, self.state, self.db, self.cfg)

        self.assertIn(YET_ANOTHER_ID, await repo.list_master_ids(self.db))
        row = await repo.get_master(self.db, YET_ANOTHER_ID)
        assert row is not None
        self.assertEqual(row["title"], "Иван")

    async def test_added_master_gets_greeting(self):
        await self._add_via_contacts(YET_ANOTHER_ID, "Иван")

        texts_to_master = self.bot.texts_to(YET_ANOTHER_ID)
        self.assertTrue(texts_to_master, "мастеру не пришло приветствие")
        self.assertIn("добавили мастером", texts_to_master[0])

    async def test_name_can_be_kept_from_telegram(self):
        from bot import repo

        message = self._shared_message(YET_ANOTHER_ID, MASTER_ID, name="Мария")
        await master.on_users_shared(message, self.state, self.db, self.cfg)

        keep = FakeCallback(self.bot, "mk:master:name:keep", MASTER_ID)
        await master.cb_master_name_keep(keep, self.state, self.db, self.cfg)

        row = await repo.get_master(self.db, YET_ANOTHER_ID)
        assert row is not None
        self.assertEqual(row["title"], "Мария")

    async def test_short_name_is_rejected(self):
        from bot import repo

        message = self._shared_message(YET_ANOTHER_ID, MASTER_ID)
        await master.on_users_shared(message, self.state, self.db, self.cfg)

        bad = FakeMessage(self.bot, MASTER_ID)
        bad.text = "Я"
        await master.on_master_name(bad, self.state, self.db, self.cfg)

        self.assertNotIn(YET_ANOTHER_ID, await repo.list_master_ids(self.db))
        self.assertIn(texts.MASTER_NAME_RETRY, [text for text, _ in bad.outbox])

    async def test_added_master_gets_access(self):
        from bot import access

        await self._add_helper()
        self.assertTrue(await access.is_master(self.db, self.cfg, YET_ANOTHER_ID))
        self.assertFalse(await access.is_master(self.db, self.cfg, 555_000))

    async def test_added_master_sees_panel(self):
        await self._add_helper()
        cb = FakeCallback(self.bot, "menu:master", YET_ANOTHER_ID)
        await master.cb_master(cb, self.db, self.cfg)
        rendered = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn(texts.MASTER_PANEL.split("\n")[0].replace("<b>", "").replace("</b>", ""), rendered)

    async def test_added_master_cannot_manage_masters(self):
        await self._add_helper()

        cb = FakeCallback(self.bot, "mk:masters", YET_ANOTHER_ID)
        await master.cb_masters(cb, self.db, self.cfg)
        self.assertEqual(cb.answered, [texts.NO_ACCESS_OWNER])
        self.assertEqual(cb.message.outbox, [])

    async def test_added_master_cannot_add_anyone(self):
        from bot import repo

        await self._add_helper()
        message = self._shared_message(777_000, YET_ANOTHER_ID)
        await master.on_users_shared(message, self.state, self.db, self.cfg)

        self.assertNotIn(777_000, await repo.list_master_ids(self.db))
        rendered = " ".join(text for text, _ in message.outbox)
        self.assertIn(texts.NO_ACCESS_OWNER, rendered)

    async def test_owner_can_be_named(self):
        """Владельцу тоже можно задать имя — в списке будет «Ксения», а не только ID."""
        from bot import access, repo

        cb = FakeCallback(self.bot, f"mk:master:rename:{MASTER_ID}", MASTER_ID)
        await master.cb_master_rename(cb, self.state, self.db, self.cfg)

        name_message = FakeMessage(self.bot, MASTER_ID)
        name_message.text = "Ксения"
        await master.on_master_name(name_message, self.state, self.db, self.cfg)

        row = await repo.get_master(self.db, MASTER_ID)
        assert row is not None
        self.assertEqual(row["title"], "Ксения")
        self.assertTrue(await access.is_master(self.db, self.cfg, MASTER_ID))

    async def test_owner_has_rename_but_no_delete_button(self):
        cb = FakeCallback(self.bot, "mk:masters", MASTER_ID)
        await master.cb_masters(cb, self.db, self.cfg)

        callbacks = [
            button.callback_data
            for row in cb.message.outbox[-1][1].inline_keyboard
            for button in row
        ]
        self.assertIn(f"mk:master:rename:{MASTER_ID}", callbacks)
        self.assertNotIn(f"mk:master:ask:{MASTER_ID}", callbacks)

    async def test_rename_existing_master(self):
        """У мастера, добавленного раньше без имени, можно задать имя."""
        from bot import repo

        await self._add_helper()
        cb = FakeCallback(self.bot, f"mk:master:rename:{YET_ANOTHER_ID}", MASTER_ID)
        await master.cb_master_rename(cb, self.state, self.db, self.cfg)

        prompt = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn("новое имя", prompt)

        name_message = FakeMessage(self.bot, MASTER_ID)
        name_message.text = "Пётр"
        await master.on_master_name(name_message, self.state, self.db, self.cfg)

        row = await repo.get_master(self.db, YET_ANOTHER_ID)
        assert row is not None
        self.assertEqual(row["title"], "Пётр")
        # переименование не должно слать приветствие повторно
        self.assertEqual(self.bot.texts_to(YET_ANOTHER_ID), [])

    async def test_added_master_cannot_delete_another_master(self):
        """Обычный мастер не может убрать другого мастера, даже зная его ID."""
        from bot import access, repo

        await self._add_helper(YET_ANOTHER_ID)
        await repo.add_master(self.db, 434_343, added_by=MASTER_ID)

        cb = FakeCallback(self.bot, f"mk:master:del:434343", YET_ANOTHER_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS_OWNER])
        self.assertTrue(await access.is_master(self.db, self.cfg, 434_343))
        self.assertEqual(cb.message.outbox, [], "карточка не должна перерисовываться")

    async def test_added_master_cannot_open_remove_dialog(self):
        from bot import repo

        await self._add_helper(YET_ANOTHER_ID)
        await repo.add_master(self.db, 434_343, added_by=MASTER_ID)

        cb = FakeCallback(self.bot, "mk:master:ask:434343", YET_ANOTHER_ID)
        await master.cb_master_ask(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS_OWNER])
        self.assertEqual(cb.message.outbox, [])

    async def test_added_master_cannot_restore_master(self):
        from bot import access, repo

        await self._add_helper(YET_ANOTHER_ID)
        await repo.block_master(self.db, 434_343, blocked_by=MASTER_ID)

        cb = FakeCallback(self.bot, "mk:master:restore:434343", YET_ANOTHER_ID)
        await master.cb_master_restore(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS_OWNER])
        self.assertFalse(await access.is_master(self.db, self.cfg, 434_343))

    async def test_owner_sees_masters_button_others_do_not(self):
        from bot.keyboards import common as kb

        with_button = [
            button.callback_data
            for row in kb.master_menu_kb(auto_confirm=False, show_owner_tools=True).inline_keyboard
            for button in row
        ]
        without_button = [
            button.callback_data
            for row in kb.master_menu_kb(auto_confirm=False, show_owner_tools=False).inline_keyboard
            for button in row
        ]
        self.assertIn("mk:masters", with_button)
        self.assertNotIn("mk:masters", without_button)
        self.assertIn("mk:toggle", with_button)
        self.assertNotIn("mk:toggle", without_button)

    async def test_only_owner_changes_auto_confirm(self):
        """Обычный мастер не может переключить режим подтверждения."""
        from bot import repo

        await self._add_helper()
        before = await repo.get_setting(self.db, "auto_confirm")

        cb = FakeCallback(self.bot, "mk:toggle", YET_ANOTHER_ID)
        await master.cb_toggle(cb, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS_SETTING])
        self.assertEqual(await repo.get_setting(self.db, "auto_confirm"), before)

    async def test_owner_changes_auto_confirm(self):
        from bot import repo

        before = await repo.get_setting(self.db, "auto_confirm")
        cb = FakeCallback(self.bot, "mk:toggle", MASTER_ID)
        await master.cb_toggle(cb, self.db, self.cfg)

        after = await repo.get_setting(self.db, "auto_confirm")
        self.assertNotEqual(before, after)

    async def test_owner_is_a_master_too(self):
        """Владелец одновременно и мастер: видит заявки и панель."""
        from bot import access

        self.assertTrue(await access.is_master(self.db, self.cfg, MASTER_ID))
        self.assertTrue(access.is_owner(self.cfg, MASTER_ID))

    async def test_removed_master_is_told(self):
        """Убранному мастеру приходит сообщение, что доступа больше нет."""
        from bot import access, repo

        await self._add_helper(YET_ANOTHER_ID)
        cb = FakeCallback(self.bot, f"mk:master:del:{YET_ANOTHER_ID}", MASTER_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        texts_to_master = self.bot.texts_to(YET_ANOTHER_ID)
        self.assertTrue(texts_to_master, "мастеру не пришло сообщение об удалении")
        self.assertIn("убрали из мастеров", texts_to_master[0])
        self.assertFalse(await access.is_master(self.db, self.cfg, YET_ANOTHER_ID))
        self.assertEqual(await repo.list_master_ids(self.db), [])

    async def test_owner_removes_master(self):
        from bot import access, repo

        await self._add_helper()
        cb = FakeCallback(self.bot, f"mk:master:del:{YET_ANOTHER_ID}", MASTER_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        self.assertNotIn(YET_ANOTHER_ID, await repo.list_master_ids(self.db))
        self.assertFalse(await access.is_master(self.db, self.cfg, YET_ANOTHER_ID))

    async def test_env_master_cannot_be_removed(self):
        cb = FakeCallback(self.bot, f"mk:master:del:{MASTER_ID}", MASTER_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)
        self.assertIn(texts.MASTER_REMOVE_ENV, cb.answered)

    async def test_booking_card_reaches_added_master(self):
        """Новый мастер сразу получает заявки, как и владелец."""
        await self._add_helper()
        await self._go_to_confirm(at(self.day, 600))
        from bot.handlers import booking

        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        sent_to_helper = self.bot.texts_to(YET_ANOTHER_ID)
        self.assertTrue(sent_to_helper, "добавленному мастеру не пришла заявка")
        self.assertTrue(any("Новая запись" in text or "Заявка" in text for text in sent_to_helper))


class EnvMasterRemovalTests(FlowTestCase):
    """Владелец может убрать даже мастера из .env — тот скрывается, файл не трогаем."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = Config(
            bot_token="test",
            master_tg_id=BOOKING_MASTER_ID,
            master_ids=(BOOKING_MASTER_ID,),
            owner_ids=(OWNER_ONLY_ID,),
            master_name="Ксения",
            master_address="Новочеркасск",
            db_path=self.db.path,
        )

    async def test_confirm_screen_is_shown_first(self):
        cb = FakeCallback(self.bot, f"mk:master:ask:{BOOKING_MASTER_ID}", OWNER_ONLY_ID)
        await master.cb_master_ask(cb, self.db, self.cfg)

        text, markup = cb.message.outbox[-1]
        self.assertIn(str(BOOKING_MASTER_ID), text)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn(f"mk:master:del:{BOOKING_MASTER_ID}", callbacks)

    async def test_env_master_is_removed_and_restored(self):
        from bot import access, repo

        self.assertTrue(await access.is_master(self.db, self.cfg, BOOKING_MASTER_ID))

        cb = FakeCallback(self.bot, f"mk:master:del:{BOOKING_MASTER_ID}", OWNER_ONLY_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        self.assertFalse(await access.is_master(self.db, self.cfg, BOOKING_MASTER_ID))
        self.assertIn(BOOKING_MASTER_ID, await repo.list_blocked_ids(self.db))

        text, markup = cb.message.outbox[-1]
        self.assertIn("скрыт", text)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn(f"mk:master:restore:{BOOKING_MASTER_ID}", callbacks)

        restore_cb = FakeCallback(self.bot, f"mk:master:restore:{BOOKING_MASTER_ID}", OWNER_ONLY_ID)
        await master.cb_master_restore(restore_cb, self.db, self.cfg)

        self.assertTrue(await access.is_master(self.db, self.cfg, BOOKING_MASTER_ID))
        self.assertEqual(await repo.list_blocked_ids(self.db), [])

    async def test_removed_env_master_is_told_and_can_be_restored(self):
        from bot import access

        cb = FakeCallback(self.bot, f"mk:master:del:{BOOKING_MASTER_ID}", OWNER_ONLY_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        self.assertIn("убрали из мастеров", " ".join(self.bot.texts_to(BOOKING_MASTER_ID)))
        self.assertFalse(await access.is_master(self.db, self.cfg, BOOKING_MASTER_ID))

    async def test_owner_cannot_be_removed(self):
        from bot import access

        cb = FakeCallback(self.bot, f"mk:master:del:{OWNER_ONLY_ID}", OWNER_ONLY_ID)
        await master.cb_master_remove(cb, self.db, self.cfg)

        self.assertIn(texts.MASTER_REMOVE_ENV, cb.answered)
        self.assertTrue(await access.is_master(self.db, self.cfg, OWNER_ONLY_ID))

    async def test_list_shows_owner_note_and_cross_for_master(self):
        cb = FakeCallback(self.bot, "mk:masters", OWNER_ONLY_ID)
        await master.cb_masters(cb, self.db, self.cfg)

        text, markup = cb.message.outbox[-1]
        self.assertIn("владелец", text)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn(f"mk:master:ask:{BOOKING_MASTER_ID}", callbacks)


class OwnerOnlyRoleTests(FlowTestCase):
    """Владелец, не указанный в MASTER_TG_ID: доступ у него всё равно полный."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = Config(
            bot_token="test",
            master_tg_id=BOOKING_MASTER_ID,
            master_ids=(BOOKING_MASTER_ID,),
            owner_ids=(OWNER_ONLY_ID, BOOKING_MASTER_ID),
            master_name="Ксения",
            master_address="Новочеркасск",
            db_path=self.db.path,
        )

    async def test_owner_has_master_rights(self):
        from bot import access

        self.assertTrue(access.is_owner(self.cfg, OWNER_ONLY_ID))
        self.assertTrue(await access.is_master(self.db, self.cfg, OWNER_ONLY_ID))
        self.assertTrue(await access.can_use_panel(self.db, self.cfg, OWNER_ONLY_ID))

    async def test_owner_gets_bookings_too(self):
        from bot import access

        self.assertIn(OWNER_ONLY_ID, await access.master_ids(self.db, self.cfg))

    async def test_owner_panel_has_everything(self):
        cb = FakeCallback(self.bot, "menu:master", OWNER_ONLY_ID)
        await master.cb_master(cb, self.db, self.cfg)

        text, markup = cb.message.outbox[-1]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        for expected in ("mk:today", "mk:all", "mk:top", "mk:masters", "crm:page:0", "mk:toggle"):
            self.assertIn(expected, callbacks)
        self.assertIn("Панель мастера", text)

    async def test_owner_can_open_bookings(self):
        await self._make_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, "mk:all", OWNER_ONLY_ID)
        await master.cb_all(cb, self.db, self.cfg, TZ)

        markup = cb.message.outbox[-1][1]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertTrue(any(data.startswith("mk:view:") for data in callbacks))

    async def test_owner_can_change_mode_and_add_masters(self):
        from bot import repo

        before = await repo.get_setting(self.db, "auto_confirm")
        await master.cb_toggle(
            FakeCallback(self.bot, "mk:toggle", OWNER_ONLY_ID), self.db, self.cfg
        )
        self.assertNotEqual(await repo.get_setting(self.db, "auto_confirm"), before)

        message = FakeMessage(self.bot, OWNER_ONLY_ID)
        message.users_shared = type(
            "Shared", (), {"users": [type("U", (), {"user_id": 900_500})()]}
        )()
        await master.on_users_shared(message, self.state, self.db, self.cfg)

        name_message = FakeMessage(self.bot, OWNER_ONLY_ID)
        name_message.text = "Помощница"
        await master.on_master_name(name_message, self.state, self.db, self.cfg)

        self.assertIn(900_500, await repo.list_master_ids(self.db))
        row = await repo.get_master(self.db, 900_500)
        assert row is not None
        self.assertEqual(row["title"], "Помощница")

    async def test_booking_master_still_works(self):
        """769673058 — и владелец, и мастер: у него доступ тоже полный."""
        cb = FakeCallback(self.bot, "menu:master", BOOKING_MASTER_ID)
        await master.cb_master(cb, self.db, self.cfg)
        _, markup = cb.message.outbox[-1]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        for expected in ("mk:today", "mk:all", "mk:top", "mk:masters", "crm:page:0", "mk:toggle"):
            self.assertIn(expected, callbacks)
