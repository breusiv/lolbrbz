from __future__ import annotations

import logging
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, ReplyKeyboardRemove

log = logging.getLogger(__name__)


async def show(cb: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Меняет текущее сообщение, а если Telegram не даёт (например, оно слишком старое) — шлёт новое."""
    try:
        await cb.answer()
    except TelegramBadRequest:
        pass  # уже ответили на этот callback — второй ответ Telegram не принимает
    message = cb.message
    if message is None:
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        await message.answer(text, reply_markup=markup)


async def answer_with_inline(message: Message, text: str, markup: InlineKeyboardMarkup) -> Message:
    """Убирает reply-клавиатуру (кнопку «отправить контакт») и вешает inline-кнопки.

    В Telegram нельзя одним сообщением и убрать reply-клавиатуру, и повесить inline,
    поэтому сначала отвечаем с ReplyKeyboardRemove, потом меняем разметку. Если Telegram
    не дал поменять разметку — присылаем кнопки отдельным сообщением, но без них не оставляем.
    """
    sent = await message.answer(text, reply_markup=ReplyKeyboardRemove())
    try:
        await sent.edit_reply_markup(reply_markup=markup)
    except TelegramBadRequest as exc:
        log.warning("не смог прикрепить кнопки к сообщению: %s", exc.message)
        return await message.answer("Выберите вариант ниже:", reply_markup=markup)
    return sent


def esc(text: str | None, limit: int = 300) -> str:
    """HTML-безопасный пользовательский текст."""
    if not text:
        return ""
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return safe[:limit]


def digits(phone: str | None) -> str:
    return "".join(ch for ch in (phone or "") if ch.isdigit())


def normalize_phone(raw: str) -> str | None:
    value = digits(raw)
    if len(value) == 11 and value.startswith("8"):
        value = "7" + value[1:]
    if len(value) == 10:
        value = "7" + value
    if len(value) != 11 or not value.startswith("7"):
        return None
    return f"+{value}"


def mention(booking: Any) -> str:
    return f"@{booking.username}" if booking.username else booking.client_name or "клиент"
