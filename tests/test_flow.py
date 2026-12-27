from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot import repo, texts
from bot.config import Config
from bot.handlers import booking, common, master, my
from bot.services import booking as svc

from .base import DbTestCase, TZ, at

CLIENT_ID = 555
MASTER_ID = 999


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, dict]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.sent.append((chat_id, text, kwargs))

    async def send_photo(
        self, chat_id: int, photo: str, caption: str | None = None, **kwargs
    ) -> None:
        self.sent.append((chat_id, f"<photo:{photo}>", kwargs))

    async def send_invoice(self, **kwargs) -> None:
        self.sent.append((kwargs.get("chat_id"), "<invoice>", kwargs))

    async def forward_message(self, chat_id: int, from_chat_id: int, message_id: int) -> None:
        self.sent.append((chat_id, "<forward>", {}))

    def texts_to(self, chat_id: int) -> list[str]:
        return [text for target, text, _ in self.sent if target == chat_id]

    def photos_to(self, chat_id: int) -> list[str]:
        return [
            text.removeprefix("<photo:").removesuffix(">")
            for target, text, _ in self.sent
            if target == chat_id and text.startswith("<photo:")
        ]

    def markup_to(self, chat_id: int) -> list[object]:
        return [kwargs.get("reply_markup") for target, _, kwargs in self.sent if target == chat_id]


class FakeMessage:
    def __init__(self, bot: FakeBot, user_id: int) -> None:
        self.bot = bot
        self.message_id = 1
        self.from_user = SimpleNamespace(id=user_id, username=f"user{user_id}", first_name="Анна")
        self.chat = SimpleNamespace(id=user_id)
        self.text: str | None = None
        self.contact = None
        self.outbox: list[tuple[str, object]] = []

    async def answer(self, text: str, **kwargs):
        self.outbox.append((text, kwargs.get("reply_markup")))
        return self

    async def edit_text(self, text: str, **kwargs):
        self.outbox.append((text, kwargs.get("reply_markup")))
        return self

    async def edit_reply_markup(self, **kwargs):
        return True


class FakeCallback:
    def __init__(self, bot: FakeBot, data: str, user_id: int = CLIENT_ID) -> None:
        self.bot = bot
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, username=f"user{user_id}", first_name="Анна")
        self.message = FakeMessage(bot, user_id)
        self.answered: list[str | None] = []

    async def answer(self, text: str | None = None, **kwargs) -> None:
        self.answered.append(text)


class FlowTestCase(DbTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # тесты по умолчанию проверяют автоподтверждение; ручное включается в PendingFlowTests
        await repo.set_setting(self.db, "auto_confirm", "1")
        self.cfg = Config(
            bot_token="test",
            master_tg_id=MASTER_ID,
            master_name="Мария",
            master_address="Москва, студия 12",
            db_path=self.db.path,
        )
        self.bot = FakeBot()
        key = StorageKey(bot_id=1, chat_id=CLIENT_ID, user_id=CLIENT_ID)
        self.state = FSMContext(storage=MemoryStorage(), key=key)

    async def _make_booking(self, start: int) -> svc.Booking:
        booking_row = await svc.create_booking(
            self.db,
            tg_id=CLIENT_ID,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
            service=self.service,
            starts_at=start,
            comment=None,
            requires_approval=False,
        )
        # в живом боте согласие спрашивают в сценарии; для «постоянного клиента» считаем его данным
        user_id = await repo.get_user_id(self.db, CLIENT_ID)
        assert user_id is not None
        await repo.add_consent(self.db, user_id, repo.CONSENT_PERSONAL, "2026-12-08")
        return booking_row

    async def _make_booking_any_time(self, start: int) -> int:
        """Бронь мимо проверки «время уже прошло» — для тестов панели мастера.

        Тесты не должны зависеть от текущего часа: вечером слот «сегодня 10:00»
        уже в прошлом, и обычный create_booking его отклонит.
        """
        from bot.services.slots import slot_span

        client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT_ID,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
        )
        return await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=start,
            ends_at=start + slot_span(self.service.duration_min, self.service.buffer_min),
            status="confirmed",
            price_cents=self.service.price_cents,
            comment=None,
        )

    async def _go_to_confirm(self, start: int) -> None:
        """Проходит сценарий клиента до экрана подтверждения."""
        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        await booking.pick_slot(
            FakeCallback(self.bot, f"slot:{start}"), self.state, self.db, self.cfg, TZ
        )

        name_message = FakeMessage(self.bot, CLIENT_ID)
        name_message.text = "Анна"
        await booking.enter_name(name_message, self.state)

        phone_message = FakeMessage(self.bot, CLIENT_ID)
        phone_message.contact = SimpleNamespace(phone_number="+7 999 123-45-67")
        await booking.enter_phone(phone_message, self.state, self.db, self.cfg)

        await booking.accept_consent(FakeCallback(self.bot, "consent:yes"), self.state, self.db)
        await booking.skip_comment(
            FakeCallback(self.bot, "comment:skip"), self.state, self.db, self.cfg, TZ
        )
        await booking.pick_payment(
            FakeCallback(self.bot, "pay:cash"), self.state, self.db, self.cfg, TZ
        )


class PaymentFlowTests(FlowTestCase):
    async def test_payment_step_comes_after_comment(self):
        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        await booking.pick_slot(
            FakeCallback(self.bot, f"slot:{at(self.day, 600)}"),
            self.state,
            self.db,
            self.cfg,
            TZ,
        )
        name_message = FakeMessage(self.bot, CLIENT_ID)
        name_message.text = "Анна"
        await booking.enter_name(name_message, self.state)
        phone_message = FakeMessage(self.bot, CLIENT_ID)
        phone_message.contact = SimpleNamespace(phone_number="+7 999 123-45-67")
        await booking.enter_phone(phone_message, self.state, self.db, self.cfg)
        await booking.accept_consent(FakeCallback(self.bot, "consent:yes"), self.state, self.db)

        cb = FakeCallback(self.bot, "comment:skip")
        await booking.skip_comment(cb, self.state, self.db, self.cfg, TZ)

        self.assertIn("Как будете оплачивать", " ".join(text for text, _ in cb.message.outbox))
        self.assertEqual(await self.state.get_state(), booking.Book.payment.state)

    async def test_chosen_payment_is_saved_and_shown(self):
        await self._go_to_confirm(at(self.day, 600))
        await booking.pick_payment(
            FakeCallback(self.bot, "pay:transfer"), self.state, self.db, self.cfg, TZ
        )
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        assert row is not None
        self.assertEqual(row["payment_method"], "transfer")

        master_texts = " ".join(self.bot.texts_to(MASTER_ID))
        self.assertIn("Оплата: переводом", master_texts)


class BookingFlowTests(FlowTestCase):
    async def test_full_booking_flow(self):
        start = at(self.day, 600)
        await common.cmd_menu(FakeMessage(self.bot, CLIENT_ID), self.state, self.db, self.cfg)
        await self._go_to_confirm(start)
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        created = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(created)
        self.assertEqual(created["status"], "confirmed")
        self.assertEqual(created["starts_at"], start)

        master_texts = self.bot.texts_to(MASTER_ID)
        self.assertTrue(master_texts, "мастеру не ушло уведомление")
        self.assertIn("Новая запись", master_texts[0])

        client = await repo.get_client_by_tg(self.db, CLIENT_ID)
        assert client is not None
        self.assertEqual(client.phone, "+79991234567")

    async def test_confirm_by_text_yes(self):
        start = at(self.day, 600)
        await self._go_to_confirm(start)

        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "да"
        await booking.confirm_by_text(message, self.state, self.db, self.cfg, TZ)

        created = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(created)
        self.assertEqual(created["status"], "confirmed")

    async def test_returning_client_is_asked_name_and_phone_again(self):
        """Имя и телефон спрашиваем всегда — даже если клиент уже есть в базе."""
        await self._make_booking(at(self.day, 600))

        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        cb = FakeCallback(self.bot, f"slot:{at(self.day, 780)}")
        await booking.pick_slot(cb, self.state, self.db, self.cfg, TZ)

        self.assertIn("Как вас зовут", " ".join(text for text, _ in cb.message.outbox))
        self.assertEqual(await self.state.get_state(), booking.Book.name.state)

    async def test_name_and_phone_are_overwritten_on_rebooking(self):
        """UPSERT по telegram_id: тот же клиент, новые имя и телефон."""
        await self._make_booking(at(self.day, 600))
        first = await repo.get_client_by_tg(self.db, CLIENT_ID)
        assert first is not None

        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        await booking.pick_slot(
            FakeCallback(self.bot, f"slot:{at(self.day, 780)}"), self.state, self.db, self.cfg, TZ
        )

        name_message = FakeMessage(self.bot, CLIENT_ID)
        name_message.text = "Анна Петрова"
        await booking.enter_name(name_message, self.state)

        phone_message = FakeMessage(self.bot, CLIENT_ID)
        phone_message.contact = SimpleNamespace(phone_number="+7 999 000-11-22")
        await booking.enter_phone(phone_message, self.state, self.db, self.cfg)

        await booking.skip_comment(
            FakeCallback(self.bot, "comment:skip"), self.state, self.db, self.cfg, TZ
        )
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        client = await repo.get_client_by_tg(self.db, CLIENT_ID)
        assert client is not None
        self.assertEqual(client.id, first.id, "не должен появиться второй клиент")
        self.assertEqual(client.name, "Анна Петрова")
        self.assertEqual(client.phone, "+79990001122")

        total_clients = await self.db.scalar("SELECT COUNT(*) FROM clients")
        self.assertEqual(total_clients, 1)

    async def test_phone_is_not_lost_for_returning_client(self):
        """Регрессия: телефон не должен затираться пустым значением."""
        await self._make_booking(at(self.day, 600))

        await booking.start_booking(FakeCallback(self.bot, "menu:book"), self.state, self.db)
        await booking.pick_service(
            FakeCallback(self.bot, f"svc:{self.service.id}"), self.state, self.db, TZ
        )
        await booking.pick_day(
            FakeCallback(self.bot, f"day:{self.day.isoformat()}"), self.state, self.db, TZ
        )
        await booking.pick_slot(
            FakeCallback(self.bot, f"slot:{at(self.day, 780)}"), self.state, self.db, self.cfg, TZ
        )

        name_message = FakeMessage(self.bot, CLIENT_ID)
        name_message.text = "Анна"
        await booking.enter_name(name_message, self.state)

        phone_message = FakeMessage(self.bot, CLIENT_ID)
        phone_message.contact = SimpleNamespace(phone_number="+7 999 123-45-67")
        await booking.enter_phone(phone_message, self.state, self.db, self.cfg)

        await booking.skip_comment(
            FakeCallback(self.bot, "comment:skip"), self.state, self.db, self.cfg, TZ
        )
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )

        client = await repo.get_client_by_tg(self.db, CLIENT_ID)
        assert client is not None
        self.assertEqual(client.phone, "+79991234567")
        self.assertEqual(client.name, "Анна")

        master_texts = self.bot.texts_to(MASTER_ID)
        self.assertNotIn(", —", master_texts[-1])


class MyBookingsStatsTests(FlowTestCase):
    async def test_client_sees_his_stats(self):
        start = at(self.day, 600)
        booking_id = await self._make_booking_any_time(start)
        await master.cb_done(FakeCallback(self.bot, f"mk:done:{booking_id}", MASTER_ID), self.db, self.cfg, TZ)

        cb = FakeCallback(self.bot, "menu:my", CLIENT_ID)
        await my.my_bookings(cb, self.db, TZ)

        text = cb.message.outbox[-1][0]
        self.assertIn("Всего записей: 1", text)
        self.assertIn("визитов: 1", text)


class ConsentTests(FlowTestCase):
    async def test_consent_accepts_text_yes(self):
        """Клиент может написать «да» вместо нажатия кнопки."""
        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "да"
        await self.state.set_state(booking.Book.consent)

        await booking.accept_consent_text(message, self.state, self.db)

        user_id = await repo.get_user_id(self.db, CLIENT_ID)
        assert user_id is not None
        self.assertTrue(await repo.has_consent(self.db, user_id, repo.CONSENT_PERSONAL, "2026-12-08"))
        self.assertEqual(await self.state.get_state(), booking.Book.comment.state)

    async def test_consent_rejects_unrelated_text(self):
        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "а сколько стоит?"
        await self.state.set_state(booking.Book.consent)

        await booking.accept_consent_text(message, self.state, self.db)

        user_id = await repo.get_user_id(self.db, CLIENT_ID)
        self.assertIsNone(user_id)
        self.assertEqual(await self.state.get_state(), booking.Book.consent.state)


class CancelFlowTests(FlowTestCase):
    async def test_client_cancel_flow(self):
        created = await self._make_booking(at(self.day, 600))

        ask = FakeCallback(self.bot, f"cl:cancel:{created.id}", CLIENT_ID)
        await my.cancel_action(ask, self.db, self.cfg, TZ)
        # вопрос ещё ничего не отменяет
        still = await repo.get_booking(self.db, created.id)
        assert still is not None
        self.assertEqual(still.status, "confirmed")
        self.assertIn("Отменить запись", " ".join(text for text, _ in ask.message.outbox))

        await my.cancel_action(
            FakeCallback(self.bot, f"cl:cancel:yes:{created.id}", CLIENT_ID), self.db, self.cfg, TZ
        )

        row = await repo.get_booking(self.db, created.id)
        assert row is not None
        self.assertEqual(row.status, "cancelled_by_client")
        self.assertTrue(self.bot.texts_to(MASTER_ID))

        availability = await svc.availability(
            self.db, tz=TZ, service=self.service, days=30, step_min=30, min_lead_min=0
        )
        self.assertIn(at(self.day, 600), availability[self.day])

    async def test_cancel_yes_does_not_ask_again(self):
        """Регрессия: кнопка «Да» попадала в обработчик вопроса и спрашивала по кругу."""
        created = await self._make_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"cl:cancel:yes:{created.id}", CLIENT_ID)
        await my.cancel_action(cb, self.db, self.cfg, TZ)

        rendered = " ".join(text for text, _ in cb.message.outbox)
        self.assertNotIn("Отменить запись?", rendered)
        row = await repo.get_booking(self.db, created.id)
        assert row is not None
        self.assertEqual(row.status, "cancelled_by_client")


class MoveRequestFlowTests(FlowTestCase):
    """Перенос только по подтверждению мастера."""

    async def _request_move(self, booking_id: int, new_start: int):
        await self.state.update_data(
            move_id=booking_id, service_id=self.service.id, day=self.day.isoformat()
        )
        cb = FakeCallback(self.bot, f"mslot:{new_start}", CLIENT_ID)
        await my.move_confirm(cb, self.state, self.db, self.cfg, TZ)
        return cb

    async def _pending_request_id(self, booking_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT id FROM move_requests WHERE booking_id = ? AND status = 'pending'", (booking_id,)
        )
        assert row is not None
        return int(row["id"])

    async def test_request_does_not_move_and_master_is_asked(self):
        booking = await self._make_booking(at(self.day, 600))
        new_start = at(self.day, 780)

        cb = await self._request_move(booking.id, new_start)

        still = await repo.get_booking(self.db, booking.id)
        assert still is not None
        self.assertEqual(still.starts_at, at(self.day, 600), "время не меняется до подтверждения")
        self.assertIn("Запрос на перенос", " ".join(text for text, _ in cb.message.outbox))

        master_texts = self.bot.texts_to(MASTER_ID)
        self.assertTrue(any("Просьба о переносе" in text for text in master_texts))
        markup = self.bot.markup_to(MASTER_ID)[-1]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        request_id = await self._pending_request_id(booking.id)
        self.assertIn(f"mv:ok:{request_id}", callbacks)
        self.assertIn(f"mv:no:{request_id}", callbacks)

    async def test_master_approves_and_time_changes(self):
        booking = await self._make_booking(at(self.day, 600))
        new_start = at(self.day, 780)
        await self._request_move(booking.id, new_start)
        request_id = await self._pending_request_id(booking.id)

        cb = FakeCallback(self.bot, f"mv:ok:{request_id}", MASTER_ID)
        await master.cb_move_approve(cb, self.db, self.cfg, TZ)

        moved = await repo.get_booking(self.db, booking.id)
        assert moved is not None
        self.assertEqual(moved.starts_at, new_start)
        self.assertTrue(any("Перенос подтверждён" in text for text in self.bot.texts_to(CLIENT_ID)))

    async def test_master_declines_and_time_stays(self):
        booking = await self._make_booking(at(self.day, 600))
        await self._request_move(booking.id, at(self.day, 780))
        request_id = await self._pending_request_id(booking.id)

        cb = FakeCallback(self.bot, f"mv:no:{request_id}", MASTER_ID)
        await master.cb_move_decline(cb, self.db, self.cfg, TZ)

        kept = await repo.get_booking(self.db, booking.id)
        assert kept is not None
        self.assertEqual(kept.starts_at, at(self.day, 600))
        self.assertTrue(any("не смог подтвердить перенос" in text for text in self.bot.texts_to(CLIENT_ID)))

    async def test_processed_request_cannot_be_approved_twice(self):
        booking = await self._make_booking(at(self.day, 600))
        await self._request_move(booking.id, at(self.day, 780))
        request_id = await self._pending_request_id(booking.id)

        await master.cb_move_approve(
            FakeCallback(self.bot, f"mv:ok:{request_id}", MASTER_ID), self.db, self.cfg, TZ
        )
        again = FakeCallback(self.bot, f"mv:ok:{request_id}", MASTER_ID)
        await master.cb_move_approve(again, self.db, self.cfg, TZ)
        self.assertIn(texts.ALERT_MOVE_GONE, again.answered)


class PendingFlowTests(FlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await repo.set_setting(self.db, "auto_confirm", "0")

    async def _pending_booking(self, start: int):
        await self._go_to_confirm(start)
        await booking.confirm_booking(
            FakeCallback(self.bot, "book:confirm"), self.state, self.db, self.cfg, TZ
        )
        row = await self.db.fetchone("SELECT * FROM bookings ORDER BY id DESC LIMIT 1")
        self.assertIsNotNone(row)
        return row

    async def test_booking_is_pending_until_master_confirms(self):
        row = await self._pending_booking(at(self.day, 600))
        self.assertEqual(row["status"], "pending")

        client_texts = self.bot.texts_to(CLIENT_ID)
        self.assertTrue(any("Заявка отправлена" in text for text in client_texts))
        self.assertFalse(any("Записались" in text for text in client_texts))

        master_texts = self.bot.texts_to(MASTER_ID)
        self.assertTrue(any("Заявка на запись" in text for text in master_texts))
        markup = self.bot.markup_to(MASTER_ID)[0]
        callbacks = [
            button.callback_data
            for row_buttons in markup.inline_keyboard
            for button in row_buttons
        ]
        self.assertIn(f"mk:ok:{row['id']}", callbacks)
        self.assertIn(f"mk:no:{row['id']}", callbacks)

    async def test_master_confirms_and_client_is_told(self):
        row = await self._pending_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"mk:ok:{row['id']}", MASTER_ID)
        await master.cb_confirm(cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, row["id"])
        assert updated is not None
        self.assertEqual(updated.status, "confirmed")
        self.assertTrue(any("Запись подтверждена" in text for text in self.bot.texts_to(CLIENT_ID)))
        # карточка мастера перерисовывается, а не остаётся «ждёт подтверждения»
        rewritten = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn("Запись подтверждена", rewritten)
        self.assertNotIn("Ждёт подтверждения", rewritten)

    async def test_pending_request_opens_from_all_list(self):
        """Заявка из списка «Все записи» открывается с кнопками решения, а не с «Отменить»."""
        row = await self._pending_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"mk:view:{row['id']}", MASTER_ID)
        await master.cb_view(cb, self.db, self.cfg, TZ)

        markup = cb.message.outbox[-1][1]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn(f"mk:ok:{row['id']}", callbacks)
        self.assertIn(f"mk:no:{row['id']}", callbacks)

    async def test_master_can_cancel_after_confirming(self):
        """После ручного подтверждения карточка сохраняет кнопки — запись можно отменить, не открывая /today."""
        row = await self._pending_booking(at(self.day, 600))

        confirmed_cb = FakeCallback(self.bot, f"mk:ok:{row['id']}", MASTER_ID)
        await master.cb_confirm(confirmed_cb, self.db, self.cfg, TZ)

        markup = confirmed_cb.message.outbox[-1][1]
        callbacks = [
            button.callback_data for row_buttons in markup.inline_keyboard for button in row_buttons
        ]
        self.assertIn(f"mk:cancel:{row['id']}", callbacks)
        self.assertIn(f"mk:done:{row['id']}", callbacks)

        cancel_cb = FakeCallback(self.bot, f"mk:cancel:{row['id']}", MASTER_ID)
        await master.cb_cancel(cancel_cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, row["id"])
        assert updated is not None
        self.assertEqual(updated.status, "cancelled_by_master")
        self.assertTrue(
            any("мастеру пришлось отменить" in text for text in self.bot.texts_to(CLIENT_ID))
        )
        rewritten = " ".join(text for text, _ in cancel_cb.message.outbox)
        self.assertIn("Запись отменена", rewritten)

    async def test_start_and_menu_are_not_the_same(self):
        start_message = FakeMessage(self.bot, CLIENT_ID)
        await common.cmd_start(start_message, self.state, self.db, self.cfg)
        start_text, start_kb = start_message.outbox[-1]

        menu_message = FakeMessage(self.bot, CLIENT_ID)
        await common.cmd_menu(menu_message, self.state, self.db, self.cfg)
        menu_text, menu_kb = menu_message.outbox[-1]

        self.assertIn("Привет, Красотка", start_text)
        self.assertNotIn("Привет, Красотка", menu_text)
        self.assertNotEqual(start_text, menu_text)
        # кнопки одинаковые — отличается только текст
        self.assertEqual(
            [[button.text for button in row] for row in start_kb.inline_keyboard],
            [[button.text for button in row] for row in menu_kb.inline_keyboard],
        )

    async def test_master_rejects_and_client_is_offered_another_time(self):
        row = await self._pending_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"mk:no:{row['id']}", MASTER_ID)
        await master.cb_reject(cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, row["id"])
        assert updated is not None
        self.assertEqual(updated.status, "cancelled_by_master")
        self.assertTrue(
            any("не получилось" in text for text in self.bot.texts_to(CLIENT_ID))
        )
        rewritten = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn("Заявка отклонена", rewritten)

    async def test_unconfirmed_booking_expires_and_frees_slot(self):
        from bot.reminders import process_expired
        from bot.timeutil import now_ts

        row = await self._pending_booking(at(self.day, 600))
        await self.db.execute(
            "UPDATE bookings SET created_at = ? WHERE id = ?", (now_ts() - 7 * 3600, row["id"])
        )
        expired = await process_expired(self.db, self.bot, ttl_min=360, horizon_days=28)
        self.assertEqual(expired, 1)

        updated = await repo.get_booking(self.db, row["id"])
        assert updated is not None
        self.assertEqual(updated.status, "expired")
        availability = await svc.availability(
            self.db, tz=TZ, service=self.service, days=30, step_min=30, min_lead_min=0
        )
        self.assertIn(at(self.day, 600), availability[self.day])


class MasterFlowTests(FlowTestCase):
    async def test_top_clients_screen_lists_best_client(self):
        booking_id = await self._make_booking_any_time(at(date.today(), 600))
        await master.cb_done(FakeCallback(self.bot, f"mk:done:{booking_id}", MASTER_ID), self.db, self.cfg, TZ)

        cb = FakeCallback(self.bot, "mk:top", MASTER_ID)
        await master.cb_top(cb, self.db, self.cfg, TZ)

        text, markup = cb.message.outbox[-1]
        self.assertIn("Топ клиентов", text)
        self.assertIn("Анна", text)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertTrue(any(data.startswith("mk:client:") for data in callbacks))

    async def test_today_lists_booking(self):
        start = at(date.today(), 600)
        await self._make_booking_any_time(start)

        cb = FakeCallback(self.bot, "mk:today", MASTER_ID)
        await master.cb_today(cb, self.db, self.cfg, TZ)
        rendered = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn("Анна", rendered)

    async def test_mark_done_from_today(self):
        booking_id = await self._make_booking_any_time(at(date.today(), 600))
        cb = FakeCallback(self.bot, f"mk:done:{booking_id}", MASTER_ID)
        await master.cb_done(cb, self.db, self.cfg, TZ)

        row = await repo.get_booking(self.db, booking_id)
        assert row is not None
        self.assertEqual(row.status, "done")
        client = await repo.get_client(self.db, row.client_id)
        assert client is not None
        self.assertEqual(client.visits_count, 1)


class AllBookingsTests(FlowTestCase):
    """«Все записи»: отменить можно не только сегодняшнюю."""

    async def test_panel_has_all_bookings_button(self):
        from bot.keyboards import common as kb

        callbacks = [
            button.callback_data
            for row in kb.master_menu_kb().inline_keyboard
            for button in row
        ]
        self.assertIn("mk:all", callbacks)

    async def test_empty_list_is_explained(self):
        cb = FakeCallback(self.bot, "mk:all", MASTER_ID)
        await master.cb_all(cb, self.db, self.cfg, TZ)
        rendered = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn(texts.MASTER_ALL_EMPTY, rendered)

    async def test_future_booking_is_listed(self):
        created = await self._make_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, "mk:all", MASTER_ID)
        await master.cb_all(cb, self.db, self.cfg, TZ)

        callbacks = self._callbacks(cb)
        self.assertIn(f"mk:view:{created.id}", callbacks)

    async def test_any_booking_can_be_cancelled(self):
        """Полный путь: панель → все записи → карточка → отменить."""
        created = await self._make_booking(at(self.day, 600))

        await master.cb_all(FakeCallback(self.bot, "mk:all", MASTER_ID), self.db, self.cfg, TZ)

        view_cb = FakeCallback(self.bot, f"mk:view:{created.id}", MASTER_ID)
        await master.cb_view(view_cb, self.db, self.cfg, TZ)
        self.assertIn(f"mk:cancel:{created.id}", self._callbacks(view_cb))

        cancel_cb = FakeCallback(self.bot, f"mk:cancel:{created.id}", MASTER_ID)
        await master.cb_cancel(cancel_cb, self.db, self.cfg, TZ)

        updated = await repo.get_booking(self.db, created.id)
        assert updated is not None
        self.assertEqual(updated.status, "cancelled_by_master")
        self.assertTrue(
            any("мастеру пришлось отменить" in text for text in self.bot.texts_to(CLIENT_ID))
        )

    async def test_client_cannot_open_all_bookings(self):
        cb = FakeCallback(self.bot, "mk:all", CLIENT_ID)
        await master.cb_all(cb, self.db, self.cfg, TZ)
        self.assertEqual(cb.answered, [texts.NO_ACCESS])
        self.assertEqual(cb.message.outbox, [])

    async def test_unknown_booking_is_reported(self):
        cb = FakeCallback(self.bot, "mk:view:999", MASTER_ID)
        await master.cb_view(cb, self.db, self.cfg, TZ)
        rendered = " ".join(text for text, _ in cb.message.outbox)
        self.assertIn(texts.BOOKING_NOT_FOUND, rendered)

    @staticmethod
    def _callbacks(cb) -> list[str]:
        markup = cb.message.outbox[-1][1]
        return [
            button.callback_data for row in markup.inline_keyboard for button in row
        ]
