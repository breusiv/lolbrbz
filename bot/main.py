from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, ErrorEvent

from . import bootstrap, reminders, runtime, texts, texts_watch
from .config import Config
from .db.session import Database
from .handlers import (
    booking,
    client_notes,
    common,
    fallback,
    master,
    my,
    payments,
    reviews,
    screenshots,
)
from .middlewares import ContextMiddleware
from .timeutil import tz_of

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description=texts.CMD_START),
    BotCommand(command="menu", description=texts.CMD_MENU),
]


def routers():
    """Порядок важен: fallback регистрируется последним.

    Скриншоты идут раньше остальных: один обработчик решает, чек это от мастера
    или подтверждение оплаты от клиента.
    """
    return [
        common.router,
        reviews.router,
        client_notes.router,
        payments.router,
        screenshots.router,
        booking.router,
        my.router,
        master.router,
        fallback.router,
    ]


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.load()
    cfg.require_runtime()
    tz = tz_of(cfg.tz)

    db = Database(cfg.db_path)
    await db.connect()
    await bootstrap.seed(db)
    rt = await runtime.load(db)
    log.info("db=%s tz=%s auto_confirm=%s", cfg.db_path, cfg.tz, rt.auto_confirm)

    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    middleware = ContextMiddleware(db=db, cfg=cfg, tz=tz)
    dp.message.middleware(middleware)
    dp.callback_query.middleware(middleware)

    for router in routers():
        dp.include_router(router)

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        log.exception("update failed", exc_info=event.exception)
        return True

    reminder_task = asyncio.create_task(
        reminders.run_forever(
            db,
            bot,
            tz=tz,
            cancel_hours=rt.cancel_hours,
            address=cfg.master_address,
            pending_ttl_min=rt.pending_ttl_min,
            horizon_days=rt.horizon_days,
        )
    )
    # texts.py можно править на ходу: изменения подхватятся в пределах пары секунд.
    texts_task = asyncio.create_task(texts_watch.for_texts(texts).run())
    log.info("texts.py: правки подхватываются без перезапуска")

    try:
        # Список команд — украшение: сеть может моргнуть, и без него бот обязан подняться.
        try:
            await bot.set_my_commands(COMMANDS)
        except Exception as exc:  # noqa: BLE001
            log.warning("не смог опубликовать список команд: %s", exc)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        for task in (reminder_task, texts_task):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await bot.session.close()
        await db.close()


def run() -> None:
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен")
