"""Заметки о клиенте: тип кожи, противопоказания, пожелания и приватные заметки.

Экран открывается из карточки клиента — и в «Списке клиентов», и в «Топе».
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import access, repo, texts, views
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..ui import show

router = Router(name="client_notes")

FIELD_LIMIT = 500

# callback-ключ -> (колонка в clients, вопрос)
FIELDS = {
    "skin": ("skin_type", texts.CLIENT_ASK_SKIN),
    "contra": ("contraindications", texts.CLIENT_ASK_CONTRA),
    "tags": ("preferred_tags", texts.CLIENT_ASK_TAGS),
    "notes": ("notes", texts.CLIENT_ASK_NOTES),
}


class ClientField(StatesGroup):
    value = State()


async def _guard(cb: CallbackQuery, db: Database, cfg: Config) -> bool:
    return await access.is_master(db, cfg, cb.from_user.id)


async def _deny(cb: CallbackQuery) -> None:
    await cb.answer(texts.NO_ACCESS, show_alert=True)


def _card_markup(client, origin: str):
    if origin == "t" or not origin.startswith("l"):
        return kb.client_top_kb(client)
    return kb.client_contact_kb(client, offset=int(origin[1:] or 0))


@router.callback_query(F.data.startswith("cn:hub:"))
async def cb_hub(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    if not await _guard(cb, db, cfg):
        await _deny(cb)
        return
    parts = cb.data.split(":")
    client_id = int(parts[2])
    origin = parts[3]
    client = await repo.get_client(db, client_id)
    if client is None:
        await show(cb, texts.CLIENT_NOT_FOUND, kb.back_menu())
        return
    await state.clear()
    await show(cb, views.client_notes_text(client), kb.client_notes_kb(client, origin))


@router.callback_query(F.data.startswith("cn:f:"))
async def cb_field(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config
) -> None:
    if not await _guard(cb, db, cfg):
        await _deny(cb)
        return
    parts = cb.data.split(":")
    field = parts[2]
    client_id = int(parts[3])
    origin = parts[4]
    if field not in FIELDS:
        await cb.answer(texts.UNKNOWN, show_alert=True)
        return
    client = await repo.get_client(db, client_id)
    if client is None:
        await show(cb, texts.CLIENT_NOT_FOUND, kb.back_menu())
        return

    await state.set_state(ClientField.value)
    await state.update_data(
        client_field=field, client_id=client_id, client_origin=origin
    )
    await show(cb, FIELDS[field][1], kb.client_field_cancel_kb(client_id, origin))


@router.callback_query(F.data.startswith("cn:card:"))
async def cb_card(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await _guard(cb, db, cfg):
        await _deny(cb)
        return
    await state.clear()
    parts = cb.data.split(":")
    client_id = int(parts[2])
    origin = parts[3]
    client = await repo.get_client(db, client_id)
    if client is None:
        await show(cb, texts.CLIENT_NOT_FOUND, kb.back_menu())
        return
    spent = await repo.client_spent(db, client_id)
    await show(
        cb, views.client_contact_text(client, tz, spent), _card_markup(client, origin)
    )


@router.message(ClientField.value, F.text)
async def on_field_value(
    message: Message, state: FSMContext, db: Database, cfg: Config
) -> None:
    if message.from_user is None or not await access.is_master(
        db, cfg, message.from_user.id
    ):
        await state.clear()
        await message.answer(texts.NO_ACCESS, reply_markup=kb.back_menu())
        return

    data = await state.get_data()
    field = data.get("client_field")
    client_id = int(data.get("client_id") or 0)
    origin = str(data.get("client_origin") or "t")
    if field not in FIELDS or not client_id:
        await state.clear()
        await message.answer(texts.DATA_LOST, reply_markup=kb.back_menu())
        return

    client = await repo.get_client(db, client_id)
    if client is None:
        await state.clear()
        await message.answer(texts.CLIENT_NOT_FOUND, reply_markup=kb.back_menu())
        return

    raw = (message.text or "").strip()
    if raw in ("-", "—", "–"):
        value = None
    elif len(raw) > FIELD_LIMIT:
        await message.answer(
            texts.CLIENT_FIELD_TOO_LONG.format(limit=FIELD_LIMIT),
            reply_markup=kb.client_field_cancel_kb(client_id, origin),
        )
        return
    else:
        value = raw

    column = FIELDS[field][0]
    await repo.update_client(db, client_id, **{column: value})
    await state.clear()
    client = await repo.get_client(db, client_id)
    assert client is not None
    await message.answer(
        texts.CLIENT_FIELD_SAVED + "\n\n" + views.client_notes_text(client),
        reply_markup=kb.client_notes_kb(client, origin),
    )


@router.message(ClientField.value)
async def on_field_wrong(message: Message) -> None:
    await message.answer(texts.CLIENT_FIELD_NEED_TEXT)
