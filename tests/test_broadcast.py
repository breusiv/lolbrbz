from __future__ import annotations

from bot import repo, texts
from bot.handlers import master
from bot.handlers.master import Broadcast
from bot.keyboards import common as kb

from .base import DbTestCase
from .test_flow import CLIENT_ID, MASTER_ID, FakeCallback, FakeMessage, FlowTestCase

CURRENT = "2026-12-08"
OLD = "2025-01-01"
ALICE = 1001
BOB = 1002
STRANGER = 1003


class MarketingSubscribersRepoTests(DbTestCase):
    async def _subscribe(
        self,
        tg_id: int,
        *,
        version: str = CURRENT,
        revoked: bool = False,
        blocked: bool = False,
    ) -> None:
        user_id = await repo.upsert_user(self.db, tg_id, None, "Клиент")
        await repo.add_consent(self.db, user_id, repo.CONSENT_MARKETING, version)
        if revoked:
            await repo.revoke_consent(self.db, user_id, repo.CONSENT_MARKETING)
        if blocked:
            await self.db.execute("UPDATE users SET is_blocked = 1 WHERE id = ?", (user_id,))

    async def test_lists_only_current_active_consent(self):
        await self._subscribe(ALICE)
        await self._subscribe(BOB)
        await self._subscribe(STRANGER, version=OLD)
        await self._subscribe(STRANGER + 1, revoked=True)
        await self._subscribe(STRANGER + 2, blocked=True)

        self.assertEqual(await repo.list_marketing_subscribers(self.db, CURRENT), [ALICE, BOB])
        self.assertEqual(await repo.list_marketing_subscribers(self.db, OLD), [STRANGER])

    async def test_empty_without_subscribers(self):
        self.assertEqual(await repo.list_marketing_subscribers(self.db, CURRENT), [])


class BroadcastFlowTests(FlowTestCase):
    async def _subscribe(
        self,
        tg_id: int,
        *,
        version: str = CURRENT,
        revoked: bool = False,
        blocked: bool = False,
    ) -> None:
        user_id = await repo.upsert_user(self.db, tg_id, None, "Клиент")
        await repo.add_consent(self.db, user_id, repo.CONSENT_MARKETING, version)
        if revoked:
            await repo.revoke_consent(self.db, user_id, repo.CONSENT_MARKETING)
        if blocked:
            await self.db.execute("UPDATE users SET is_blocked = 1 WHERE id = ?", (user_id,))

    async def _open(self) -> FakeCallback:
        cb = FakeCallback(self.bot, "mk:broadcast", MASTER_ID)
        await master.cb_broadcast(cb, self.state, self.db, self.cfg)
        return cb

    async def _send_text(self, text: str, user_id: int = MASTER_ID) -> FakeMessage:
        message = FakeMessage(self.bot, user_id)
        message.text = text
        await master.on_broadcast_text(message, self.state, self.db, self.cfg)
        return message

    def test_owner_panel_has_broadcast_but_master_does_not(self):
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
        self.assertIn("mk:broadcast", owner_callbacks)
        self.assertNotIn("mk:broadcast", master_callbacks)

    async def test_non_owner_cannot_open_broadcast(self):
        await self._subscribe(ALICE)
        cb = FakeCallback(self.bot, "mk:broadcast", CLIENT_ID)
        await master.cb_broadcast(cb, self.state, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS_BROADCAST])
        self.assertEqual(cb.message.outbox, [])
        self.assertIsNone(await self.state.get_state())

    async def test_no_subscribers_is_explained(self):
        cb = await self._open()

        text, _ = cb.message.outbox[-1]
        self.assertEqual(text, texts.BROADCAST_NO_SUBSCRIBERS)
        self.assertIsNone(await self.state.get_state())

    async def test_owner_gets_text_prompt_and_state(self):
        await self._subscribe(ALICE)
        await self._subscribe(BOB)
        cb = await self._open()

        text, markup = cb.message.outbox[-1]
        self.assertIn("2", text)
        self.assertEqual(await self.state.get_state(), Broadcast.text.state)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("bc:cancel", callbacks)

    async def test_preview_shows_text_but_sends_nothing(self):
        await self._subscribe(ALICE)
        await self._open()

        message = await self._send_text("Акция: скидка на будни")

        self.assertEqual(message.outbox[0], ("Акция: скидка на будни", None))
        preview, markup = message.outbox[-1]
        self.assertIn(texts.BROADCAST_PREVIEW.format(count=1), preview)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("bc:send", callbacks)
        self.assertIn("bc:cancel", callbacks)
        self.assertEqual(self.bot.texts_to(ALICE), [])

    async def test_confirm_sends_only_to_current_subscribers(self):
        await self._subscribe(ALICE)
        await self._subscribe(BOB)
        await self._subscribe(STRANGER, version=OLD)
        await self._open()
        await self._send_text("Свободное окно завтра")

        cb = FakeCallback(self.bot, "bc:send", MASTER_ID)
        await master.cb_broadcast_send(cb, self.state, self.db, self.cfg)

        self.assertEqual(self.bot.texts_to(ALICE), ["Свободное окно завтра"])
        self.assertEqual(self.bot.texts_to(BOB), ["Свободное окно завтра"])
        self.assertEqual(self.bot.texts_to(STRANGER), [])
        self.assertIsNone(await self.state.get_state())

        report, _ = cb.message.outbox[-1]
        self.assertEqual(
            report, texts.BROADCAST_DONE.format(delivered=2, total=2)
        )
        event = await self.db.fetchone("SELECT * FROM events WHERE name = 'broadcast'")
        assert event is not None
        self.assertIn('"delivered": 2', event["payload"])

    async def test_cancel_sends_nothing_and_returns_to_panel(self):
        await self._subscribe(ALICE)
        await self._open()
        await self._send_text("Не отправлять")

        cb = FakeCallback(self.bot, "bc:cancel", MASTER_ID)
        await master.cb_broadcast_cancel(cb, self.state, self.db, self.cfg)

        self.assertEqual(self.bot.texts_to(ALICE), [])
        self.assertIsNone(await self.state.get_state())
        shown, markup = cb.message.outbox[-1]
        self.assertIn("Панель мастера", shown)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("mk:broadcast", callbacks)

    async def test_empty_text_is_rejected(self):
        await self._subscribe(ALICE)
        await self._open()

        message = await self._send_text("   ")

        self.assertEqual(message.outbox[-1][0], texts.BROADCAST_EMPTY)
        self.assertEqual(await self.state.get_state(), Broadcast.text.state)

    async def test_too_long_text_is_rejected(self):
        await self._subscribe(ALICE)
        await self._open()

        message = await self._send_text("а" * 4001)

        self.assertEqual(
            message.outbox[-1][0], texts.BROADCAST_TOO_LONG.format(limit=master.BROADCAST_LIMIT)
        )
        self.assertEqual(await self.state.get_state(), Broadcast.text.state)

    async def test_stranger_text_does_not_become_broadcast(self):
        await self._subscribe(ALICE)
        await self._open()
        await self.state.update_data(broadcast_text="чужой текст")

        message = await self._send_text("взлом", user_id=CLIENT_ID)

        self.assertEqual(message.outbox[-1][0], texts.NO_ACCESS_BROADCAST)
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.bot.texts_to(ALICE), [])
