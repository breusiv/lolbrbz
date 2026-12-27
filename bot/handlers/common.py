from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import access, repo, runtime, texts, views
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..ui import show

router = Router(name="common")


def _with_cancel_rule(text: str, cancel_hours: int) -> str:
    """Добавляет правило отмены. Пустая CANCEL_RULE — правила не будет."""
    rule = texts.CANCEL_RULE.strip()
    if not rule:
        return text
    return f"{text}\n{rule.format(cancel_hours=cancel_hours)}"


def start_text(cfg: Config, cancel_hours: int) -> str:
    """Приветствие /start: только текст из texts.START, без адреса и правил."""
    return texts.START


def menu_text(cfg: Config, cancel_hours: int) -> str:
    text = texts.MENU.format(address=cfg.master_address or texts.ADDRESS_FALLBACK)
    return _with_cancel_rule(text, cancel_hours)


async def send_menu(
    message: Message,
    *,
    db: Database,
    cfg: Config,
    rt: runtime.Runtime,
    edit: bool = False,
    welcome: bool = True,
) -> None:
    markup = kb.main_menu(await access.can_use_panel(db, cfg, message.chat.id))
    text = start_text(cfg, rt.cancel_hours) if welcome else menu_text(cfg, rt.cancel_hours)
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except Exception:  # noqa: BLE001 — сообщение могло быть без текста
            pass
    await message.answer(text, reply_markup=markup)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    assert message.from_user is not None
    await repo.upsert_user(
        db, message.from_user.id, message.from_user.username, message.from_user.first_name
    )
    rt = await runtime.load(db)
    await send_menu(message, db=db, cfg=cfg, rt=rt)


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    """/start — знакомство с приветствием, /menu — просто меню, без повторного рассказа."""
    await state.clear()
    rt = await runtime.load(db)
    await send_menu(message, db=db, cfg=cfg, rt=rt, welcome=False)


@router.callback_query(F.data == "menu:start")
async def cb_menu(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    rt = await runtime.load(db)
    await show(
        cb,
        menu_text(cfg, rt.cancel_hours),
        kb.main_menu(await access.can_use_panel(db, cfg, cb.from_user.id)),
    )


@router.callback_query(F.data == "menu:price")
async def cb_price(cb: CallbackQuery, db: Database) -> None:
    services = await repo.list_services(db)
    await show(cb, views.price_text(services), kb.back_menu())


@router.callback_query(F.data == "menu:prep")
async def cb_prep(cb: CallbackQuery, cfg: Config) -> None:
    await show(
        cb,
        texts.PREP.format(address=cfg.master_address or texts.ADDRESS_FALLBACK),
        kb.back_menu(),
    )


@router.callback_query(F.data == "menu:news")
async def cb_news(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    rt = await runtime.load(db)
    user_id = await repo.get_user_id(db, cb.from_user.id)
    subscribed = False
    if user_id is not None:
        subscribed = await repo.has_consent(db, user_id, repo.CONSENT_MARKETING, rt.consent_version)
    text = texts.NEWS_SUBSCRIBED if subscribed else texts.NEWS_INTRO
    await show(cb, text, kb.news_kb(subscribed))


@router.callback_query(F.data == "news:on")
async def cb_news_on(cb: CallbackQuery, db: Database) -> None:
    rt = await runtime.load(db)
    user_id = await repo.get_user_id(db, cb.from_user.id)
    if user_id is not None:
        await repo.add_consent(db, user_id, repo.CONSENT_MARKETING, rt.consent_version)
    await show(cb, texts.SUBSCRIPTION_ON, kb.back_menu())


@router.callback_query(F.data == "news:off")
async def cb_news_off(cb: CallbackQuery, db: Database) -> None:
    user_id = await repo.get_user_id(db, cb.from_user.id)
    if user_id is not None:
        await repo.revoke_consent(db, user_id, repo.CONSENT_MARKETING)
    await show(cb, texts.SUBSCRIPTION_OFF, kb.back_menu())


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery) -> None:
    await cb.answer()
