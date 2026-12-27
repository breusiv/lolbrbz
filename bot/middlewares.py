from __future__ import annotations

from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from .config import Config
from .db.session import Database


class ContextMiddleware(BaseMiddleware):
    """Кладёт в каждый хендлер базу, конфиг и таймзону — чтобы не тянуть их глобально."""

    def __init__(self, *, db: Database, cfg: Config, tz: ZoneInfo) -> None:
        self.db = db
        self.cfg = cfg
        self.tz = tz

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        data["db"] = self.db
        data["cfg"] = self.cfg
        data["tz"] = self.tz
        return await handler(event, data)
