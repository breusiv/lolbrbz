from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

log = logging.getLogger(__name__)


async def send(bot: Bot, chat_id: int, text: str, **kwargs) -> bool:
    """Единая точка отправки: не падает на 403/429 и не роняет цикл бота.

    Возвращает False, если пользователь недоступен (заблокировал бота, удалил аккаунт).
    """
    for attempt in range(2):
        try:
            await bot.send_message(chat_id, text, **kwargs)
            return True
        except TelegramRetryAfter as exc:
            if attempt == 0:
                await asyncio.sleep(exc.retry_after + 1)
                continue
            log.warning("rate limited twice for chat %s", chat_id)
            return False
        except TelegramForbiddenError:
            log.info("chat %s blocked the bot", chat_id)
            return False
        except TelegramBadRequest as exc:
            log.warning("bad request to chat %s: %s", chat_id, exc.message)
            return False
    return False


async def send_photo(
    bot: Bot, chat_id: int, photo: str, caption: str | None = None, **kwargs
) -> bool:
    """Фото по file_id: так же терпеливо, как send(), но для картинок."""
    for attempt in range(2):
        try:
            await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption, **kwargs)
            return True
        except TelegramRetryAfter as exc:
            if attempt == 0:
                await asyncio.sleep(exc.retry_after + 1)
                continue
            log.warning("rate limited twice for photo to chat %s", chat_id)
            return False
        except TelegramForbiddenError:
            log.info("chat %s blocked the bot", chat_id)
            return False
        except TelegramBadRequest as exc:
            log.warning("bad photo request to chat %s: %s", chat_id, exc.message)
            return False
    return False


async def broadcast(bot: Bot, chat_ids, text: str, **kwargs) -> int:
    """Шлёт одно и то же нескольким адресатам (например, всем мастерам).

    Дубликаты убирает, падение одного адресата не мешает остальным.
    Возвращает, скольким доставлено.
    """
    delivered = 0
    for chat_id in dict.fromkeys(chat_ids):
        if await send(bot, chat_id, text, **kwargs):
            delivered += 1
    return delivered


async def forward(message, chat_id: int, caption: str | None = None) -> bool:
    """Пересылает сообщение (например, скрин оплаты) одному адресату."""
    try:
        await message.bot.forward_message(
            chat_id=chat_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
        if caption:
            await message.bot.send_message(chat_id, caption)
        return True
    except TelegramForbiddenError:
        log.info("chat %s blocked the bot", chat_id)
        return False
    except Exception as exc:  # noqa: BLE001 — пересылка не должна ронять сценарий
        log.warning("не смог переслать сообщение в %s: %s", chat_id, exc)
        return False
