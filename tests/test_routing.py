from __future__ import annotations

import unittest
from datetime import datetime, timezone

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.types import Chat, Document, Message, PhotoSize, Update, User

from bot import repo, texts
from bot.config import Config
from bot.services import booking as svc

from .base import DbTestCase, TZ, at

MASTER = 900_900
CLIENT = 555_555

# Роутеры aiogram нельзя подключить к двум диспетчерам, поэтому собираем один
# на весь модуль, а базу и конфиг подкладываем через промежуточный слой.
_LIVE: dict[str, object] = {"db": None, "cfg": None}


class LiveContext(BaseMiddleware):
    async def __call__(self, handler, event, data):  # noqa: ANN001
        data["db"] = _LIVE["db"]
        data["cfg"] = _LIVE["cfg"]
        data["tz"] = TZ
        return await handler(event, data)


def _build_dispatcher() -> Dispatcher:
    from bot.main import routers

    dispatcher = Dispatcher()
    middleware = LiveContext()
    dispatcher.message.middleware(middleware)
    dispatcher.callback_query.middleware(middleware)
    for router in routers():
        dispatcher.include_router(router)
    return dispatcher


DP = _build_dispatcher()


class StubBot(Bot):
    """Бот без сети: запоминает методы, которые попытались вызвать."""

    def __init__(self) -> None:
        super().__init__("42:TEST")
        self.methods: list[object] = []

    async def __call__(self, method, request_timeout=None):  # noqa: ANN001
        self.methods.append(method)
        return True

    def sent_texts(self, chat_id: int) -> list[str]:
        return [
            m.text
            for m in self.methods
            if type(m).__name__ == "SendMessage" and m.chat_id == chat_id
        ]

    def forwarded_to(self) -> list[int]:
        return [
            m.chat_id for m in self.methods if type(m).__name__ == "ForwardMessage"
        ]


class ScreenshotRoutingTests(DbTestCase):
    """Настоящий диспетчер: проверяем, что скриншот попадает в нужный обработчик."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cfg = Config(
            bot_token="42:TEST",
            master_tg_id=MASTER,
            master_name="Ксения",
            master_address="Адрес",
            db_path=self.db.path,
            prepay_cents=50_000,
        )
        self.bot = StubBot()
        self.dp = DP
        _LIVE["db"] = self.db
        _LIVE["cfg"] = self.cfg
        # состояния живут в хранилище диспетчера — чистим перед каждым тестом
        await self.dp.fsm.get_context(
            bot=self.bot, chat_id=MASTER, user_id=MASTER
        ).clear()
        await self.dp.fsm.get_context(
            bot=self.bot, chat_id=CLIENT, user_id=CLIENT
        ).clear()

    async def asyncTearDown(self) -> None:
        _LIVE["db"] = None
        _LIVE["cfg"] = None
        await self.bot.session.close()
        await super().asyncTearDown()

    def _update(self, user_id: int, *, photo: bool = True, document: bool = False) -> Update:
        message = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Тест"),
            photo=(
                [PhotoSize(file_id="p1", file_unique_id="u1", width=100, height=100)]
                if photo
                else None
            ),
            document=(
                Document(file_id="d1", file_unique_id="u2") if document else None
            ),
        )
        return Update(update_id=1, message=message)

    async def _booking(self, *, deposit_status: str = "paid") -> int:
        client_id = await repo.upsert_client(
            self.db,
            tg_id=CLIENT,
            username="anna",
            first_name="Анна",
            name="Анна",
            phone="+79991234567",
        )
        return await repo.create_booking_row(
            self.db,
            client_id=client_id,
            service_id=self.service.id,
            starts_at=at(self.day, 600),
            ends_at=at(self.day, 690),
            status="confirmed",
            price_cents=self.service.price_cents,
            comment=None,
            deposit_cents=50_000,
            deposit_status=deposit_status,
        )

    async def test_master_photo_goes_to_refund_not_to_client_handler(self):
        """Регрессия: раньше бот отвечал «Не нашёл записи, где ждётся предоплата»."""
        await self.dp.feed_update(self.bot, self._update(MASTER))

        texts_to_master = " ".join(self.bot.sent_texts(MASTER))
        self.assertIn(texts.REFUND_PRESS_BUTTON, texts_to_master)
        self.assertNotIn(texts.PROOF_NO_BOOKING, texts_to_master)

    async def test_master_refund_photo_closes_refund(self):
        from bot.handlers.master import RefundProof

        booking_id = await self._booking()
        await svc.cancel_booking(
            self.db,
            booking_id=booking_id,
            by="client",
            cancel_hours=12,
            now=at(self.day, 600) - 48 * 3600,
        )
        await repo.set_deposit(self.db, booking_id, awaiting_proof=1)

        context = self.dp.fsm.get_context(bot=self.bot, chat_id=MASTER, user_id=MASTER)
        await context.set_state(RefundProof.proof)
        await context.update_data(refund_booking=booking_id)

        await self.dp.feed_update(self.bot, self._update(MASTER))

        self.assertIn(CLIENT, self.bot.forwarded_to(), "чек не ушёл клиенту")
        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "refunded")
        self.assertIn(texts.REFUND_CLOSED_MASTER, " ".join(self.bot.sent_texts(MASTER)))

    async def test_master_refund_document_is_accepted(self):
        booking_id = await self._booking()
        await svc.cancel_booking(
            self.db,
            booking_id=booking_id,
            by="client",
            cancel_hours=12,
            now=at(self.day, 600) - 48 * 3600,
        )
        await repo.set_deposit(self.db, booking_id, awaiting_proof=1)
        await self.dp.feed_update(self.bot, self._update(MASTER, photo=False, document=True))

        updated = await repo.get_booking(self.db, booking_id)
        assert updated is not None
        self.assertEqual(updated.deposit_status, "refunded")

    async def test_client_photo_goes_to_master(self):
        await self._booking(deposit_status="awaiting")
        await self.dp.feed_update(self.bot, self._update(CLIENT))

        self.assertIn(MASTER, self.bot.forwarded_to())
        self.assertIn(texts.PROOF_SENT, " ".join(self.bot.sent_texts(CLIENT)))

    async def test_master_photo_with_visit_state_is_saved_not_refunded(self):
        """Фото до/после перехватывается раньше чека возврата — по состоянию."""
        from bot.handlers.reviews import VisitPhoto

        booking_id = await self._booking(deposit_status="paid")
        await svc.mark_done(self.db, booking_id=booking_id)

        context = self.dp.fsm.get_context(bot=self.bot, chat_id=MASTER, user_id=MASTER)
        await context.set_state(VisitPhoto.photo)
        await context.update_data(photo_booking=booking_id, photo_kind="before")

        await self.dp.feed_update(self.bot, self._update(MASTER))

        visit = await repo.get_visit(self.db, booking_id)
        assert visit is not None
        self.assertEqual(visit["photo_before"], "p1")
        texts_to_master = " ".join(self.bot.sent_texts(MASTER))
        self.assertIn(texts.PHOTO_SAVED, texts_to_master)
        self.assertNotIn(texts.REFUND_PRESS_BUTTON, texts_to_master)

    async def test_client_photo_in_review_comment_is_not_payment_proof(self):
        from bot.handlers.reviews import ReviewFlow

        context = self.dp.fsm.get_context(bot=self.bot, chat_id=CLIENT, user_id=CLIENT)
        await context.set_state(ReviewFlow.comment)
        await context.update_data(review_id=1)

        await self.dp.feed_update(self.bot, self._update(CLIENT))

        texts_to_client = " ".join(self.bot.sent_texts(CLIENT))
        self.assertIn(texts.REVIEW_NEED_TEXT, texts_to_client)
        self.assertEqual(self.bot.forwarded_to(), [])
