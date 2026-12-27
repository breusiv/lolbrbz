from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from .. import texts
from ..keyboards import common as kb

router = Router(name="fallback")


async def _midway_reply(message: Message, state: FSMContext) -> None:
    await message.answer(texts.MIDWAY, reply_markup=kb.back_menu())


@router.message(F.text)
async def unknown_text(message: Message, state: FSMContext) -> None:
    if await state.get_state():
        await _midway_reply(message, state)
        return
    await message.answer(texts.UNKNOWN, reply_markup=kb.back_menu())


@router.message()
async def unknown_any(message: Message, state: FSMContext) -> None:
    if await state.get_state():
        await _midway_reply(message, state)
        return
    await message.answer(texts.UNKNOWN, reply_markup=kb.back_menu())
