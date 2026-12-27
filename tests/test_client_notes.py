from __future__ import annotations

from bot import repo, texts
from bot.handlers import client_notes, master
from bot.handlers.client_notes import ClientField

from .base import TZ
from .test_flow import CLIENT_ID, MASTER_ID, FakeCallback, FakeMessage, FlowTestCase

CLIENT_TG = 880_001


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class ClientNotesTests(FlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT_TG,
            username="anna",
            first_name="Анна",
            name="Анна Петрова",
            phone="+79991234567",
        )

    async def _open_hub(self, origin: str = "l0") -> FakeCallback:
        cb = FakeCallback(self.bot, f"cn:hub:{self.client_id}:{origin}", MASTER_ID)
        await client_notes.cb_hub(cb, self.state, self.db, self.cfg)
        return cb

    async def test_card_shows_notes_fields_and_button(self):
        await repo.update_client(
            self.db,
            self.client_id,
            skin_type="сухая",
            contraindications="аллергия на латекс",
            preferred_tags="нюд, стрелки",
            notes="просит не трогать брови",
        )

        cb = FakeCallback(self.bot, f"crm:card:{self.client_id}:0", MASTER_ID)
        await master.cb_client_contact(cb, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn("сухая", text)
        self.assertIn("аллергия на латекс", text)
        self.assertIn("нюд, стрелки", text)
        self.assertIn("просит не трогать брови", text)
        self.assertIn(f"cn:hub:{self.client_id}:l0", callbacks(markup))

    async def test_hub_shows_values_and_field_buttons(self):
        await repo.update_client(self.db, self.client_id, skin_type="комби")

        cb = await self._open_hub()

        text, markup = cb.message.outbox[-1]
        self.assertIn("комби", text)
        for field in ("skin", "contra", "tags", "notes"):
            self.assertIn(f"cn:f:{field}:{self.client_id}:l0", callbacks(markup))
        self.assertIn(f"cn:card:{self.client_id}:l0", callbacks(markup))

    async def test_edit_skin_type(self):
        await self._open_hub()
        cb = FakeCallback(self.bot, f"cn:f:skin:{self.client_id}:l0", MASTER_ID)
        await client_notes.cb_field(cb, self.state, self.db, self.cfg)

        self.assertEqual(await self.state.get_state(), ClientField.value.state)
        self.assertEqual(cb.message.outbox[-1][0], texts.CLIENT_ASK_SKIN)

        message = FakeMessage(self.bot, MASTER_ID)
        message.text = "жирная"
        await client_notes.on_field_value(message, self.state, self.db, self.cfg)

        client = await repo.get_client(self.db, self.client_id)
        assert client is not None
        self.assertEqual(client.skin_type, "жирная")
        self.assertIsNone(await self.state.get_state())
        shown = message.outbox[-1][0]
        self.assertIn(texts.CLIENT_FIELD_SAVED, shown)
        self.assertIn("жирная", shown)

    async def test_dash_clears_field(self):
        await repo.update_client(self.db, self.client_id, contraindications="латекс")
        await self._open_hub()
        cb = FakeCallback(
            self.bot, f"cn:f:contra:{self.client_id}:l0", MASTER_ID
        )
        await client_notes.cb_field(cb, self.state, self.db, self.cfg)

        message = FakeMessage(self.bot, MASTER_ID)
        message.text = "-"
        await client_notes.on_field_value(message, self.state, self.db, self.cfg)

        client = await repo.get_client(self.db, self.client_id)
        assert client is not None
        self.assertIsNone(client.contraindications)

    async def test_back_from_notes_returns_to_top_card(self):
        await repo.update_client(self.db, self.client_id, skin_type="норма")
        await self._open_hub("t")

        cb = FakeCallback(self.bot, f"cn:card:{self.client_id}:t", MASTER_ID)
        await client_notes.cb_card(cb, self.state, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn("Анна", text)
        self.assertIn("mk:top", callbacks(markup))
        self.assertIn(f"cn:hub:{self.client_id}:t", callbacks(markup))

    async def test_non_master_cannot_open_or_edit(self):
        cb = FakeCallback(self.bot, f"cn:hub:{self.client_id}:l0", CLIENT_ID)
        await client_notes.cb_hub(cb, self.state, self.db, self.cfg)

        self.assertEqual(cb.answered, [texts.NO_ACCESS])
        self.assertEqual(cb.message.outbox, [])

        await self.state.set_state(ClientField.value)
        await self.state.update_data(
            client_field="skin", client_id=self.client_id, client_origin="l0"
        )
        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "жирная"
        await client_notes.on_field_value(message, self.state, self.db, self.cfg)

        client = await repo.get_client(self.db, self.client_id)
        assert client is not None
        self.assertIsNone(client.skin_type)
        self.assertIsNone(await self.state.get_state())

    async def test_too_long_value_is_rejected(self):
        await self._open_hub()
        cb = FakeCallback(self.bot, f"cn:f:notes:{self.client_id}:l0", MASTER_ID)
        await client_notes.cb_field(cb, self.state, self.db, self.cfg)

        message = FakeMessage(self.bot, MASTER_ID)
        message.text = "а" * (client_notes.FIELD_LIMIT + 1)
        await client_notes.on_field_value(message, self.state, self.db, self.cfg)

        self.assertEqual(
            message.outbox[-1][0],
            texts.CLIENT_FIELD_TOO_LONG.format(limit=client_notes.FIELD_LIMIT),
        )
        self.assertEqual(await self.state.get_state(), ClientField.value.state)

    async def test_non_text_is_explained(self):
        message = FakeMessage(self.bot, MASTER_ID)
        await client_notes.on_field_wrong(message)

        self.assertEqual(message.outbox[-1][0], texts.CLIENT_FIELD_NEED_TEXT)
