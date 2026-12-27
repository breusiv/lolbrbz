"""Отзывы клиентов и фото «до/после».

Клиент ставит оценку после визита и может добавить текст. Мастер решает,
публиковать ли отзыв, добавляет фото к визиту и открывает их в разделе «Работы»
только после согласия клиента на публикацию.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import access, repo, runtime, texts, views
from ..config import Config
from ..db.session import Database
from ..keyboards import common as kb
from ..services import notify
from ..timeutil import fmt_day, ts_to_dt
from ..ui import show

router = Router(name="reviews")

REVIEW_TEXT_LIMIT = 500
REVIEWS_LIMIT = 10
WORKS_LIMIT = 10


class ReviewFlow(StatesGroup):
    comment = State()


class VisitPhoto(StatesGroup):
    photo = State()


async def _rewrite(cb: CallbackQuery, text: str, markup=None) -> None:
    """Перерисовывает карточку; если сообщение уже нельзя менять — хотя бы кнопки."""
    message = cb.message
    if message is None:
        return
    await _rewrite_message(message, text, markup)


async def _rewrite_message(message: Message, text: str, markup=None) -> None:
    try:
        await message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001 — старое сообщение могло не иметь текста
        try:
            await message.edit_reply_markup(reply_markup=markup)
        except Exception:  # noqa: BLE001
            pass


async def _deny_master(cb: CallbackQuery) -> None:
    await cb.answer(texts.NO_ACCESS, show_alert=True)


# ---------- клиент: оценка и текст ----------


@router.callback_query(F.data.startswith("rv:rate:"))
async def cb_rate(
    cb: CallbackQuery, state: FSMContext, db: Database
) -> None:
    parts = cb.data.split(":")
    booking_id = int(parts[2])
    rating = int(parts[3])
    booking = await repo.get_booking_for_client(db, booking_id, cb.from_user.id)
    if booking is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    if booking.status != "done":
        await cb.answer(texts.REVIEW_BOOKING_NOT_DONE, show_alert=True)
        return
    if await repo.get_review_by_booking(db, booking.id) is not None:
        await cb.answer(texts.REVIEW_ALREADY, show_alert=True)
        return

    review_id = await repo.create_review(
        db, booking_id=booking.id, client_id=booking.client_id, rating=rating
    )
    await state.set_state(ReviewFlow.comment)
    await state.update_data(review_id=review_id)
    await show(
        cb,
        texts.REVIEW_RATING_ASK.format(stars=views.stars(rating)),
        kb.review_skip_kb(review_id),
    )


@router.message(ReviewFlow.comment, F.text)
async def on_review_text(
    message: Message, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    data = await state.get_data()
    review_id = int(data.get("review_id") or 0)
    review = await repo.get_review(db, review_id) if review_id else None
    client = await repo.get_client_by_tg(db, message.from_user.id) if message.from_user else None
    if review is None or client is None or review.client_id != client.id:
        await state.clear()
        await message.answer(texts.DATA_LOST, reply_markup=kb.back_menu())
        return

    text = (message.text or "").strip()
    if len(text) > REVIEW_TEXT_LIMIT:
        await message.answer(
            texts.REVIEW_COMMENT_TOO_LONG.format(limit=REVIEW_TEXT_LIMIT),
            reply_markup=kb.review_skip_kb(review_id),
        )
        return

    await repo.set_review_text(db, review_id, text or None)
    await state.clear()
    await message.answer(texts.REVIEW_THANKS, reply_markup=kb.back_menu())
    await _notify_masters_new_review(message.bot, db, cfg, review_id, tz)


@router.message(ReviewFlow.comment, F.photo | F.document)
async def on_review_wrong_media(message: Message) -> None:
    await message.answer(texts.REVIEW_NEED_TEXT)


@router.callback_query(F.data.startswith("rv:skip:"))
async def cb_skip(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    review_id = int(cb.data.split(":")[-1])
    data = await state.get_data()
    if int(data.get("review_id") or 0) != review_id:
        await cb.answer(texts.REVIEW_ALREADY, show_alert=True)
        return
    review = await repo.get_review(db, review_id)
    client = await repo.get_client_by_tg(db, cb.from_user.id)
    if review is None or client is None or review.client_id != client.id:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return

    await state.clear()
    await show(cb, texts.REVIEW_THANKS, kb.back_menu())
    await _notify_masters_new_review(cb.bot, db, cfg, review_id, tz)


async def _notify_masters_new_review(
    bot, db: Database, cfg: Config, review_id: int, tz: ZoneInfo
) -> None:
    review = await repo.get_review(db, review_id)
    if review is None:
        return
    await notify.broadcast(
        bot,
        await access.master_ids(db, cfg),
        views.review_card(review, tz, texts.TITLE_REVIEW_NEW),
        reply_markup=kb.review_moderation_kb(review.id, approved=False),
    )


# ---------- мастер: модерация отзывов ----------


@router.callback_query(F.data.startswith("rv:pub:"))
async def cb_review_publish(
    cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    review_id = int(cb.data.split(":")[-1])
    review = await repo.get_review(db, review_id)
    if review is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    if review.approved:
        await cb.answer(texts.ALERT_REVIEW_ALREADY_PUBLISHED, show_alert=True)
        return

    await repo.set_review_approved(db, review_id, True)
    updated = await repo.get_review(db, review_id)
    assert updated is not None
    await cb.answer(texts.ALERT_REVIEW_PUBLISHED)
    await _rewrite(
        cb,
        views.review_card(updated, tz, texts.TITLE_REVIEW_PUBLISHED),
        kb.review_moderation_kb(review_id, approved=True),
    )
    await notify.send(cb.bot, updated.tg_id, texts.REVIEW_CLIENT_PUBLISHED)


@router.callback_query(F.data.startswith("rv:hide:"))
async def cb_review_hide(
    cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    review_id = int(cb.data.split(":")[-1])
    review = await repo.get_review(db, review_id)
    if review is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    if not review.approved:
        await cb.answer(texts.ALERT_REVIEW_ALREADY_HIDDEN, show_alert=True)
        return

    await repo.set_review_approved(db, review_id, False)
    updated = await repo.get_review(db, review_id)
    assert updated is not None
    await cb.answer(texts.ALERT_REVIEW_HIDDEN)
    await _rewrite(
        cb,
        views.review_card(updated, tz, texts.TITLE_REVIEW_HIDDEN),
        kb.review_moderation_kb(review_id, approved=False),
    )


@router.callback_query(F.data == "mk:reviews")
async def cb_reviews(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    reviews = await repo.list_reviews(db, limit=REVIEWS_LIMIT)
    await show(cb, views.reviews_list_text(reviews), kb.master_reviews_kb(reviews))


@router.callback_query(F.data.startswith("rv:view:"))
async def cb_review_view(
    cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    review = await repo.get_review(db, int(cb.data.split(":")[-1]))
    if review is None:
        await show(cb, texts.REVIEW_NOT_FOUND, kb.back_to_reviews())
        return
    await show(
        cb,
        views.review_card(review, tz),
        kb.review_moderation_kb(review.id, approved=bool(review.approved)),
    )


# ---------- клиент: публичные отзывы и работы ----------


@router.callback_query(F.data == "menu:reviews")
async def cb_public_reviews(cb: CallbackQuery, db: Database) -> None:
    reviews = await repo.list_reviews(db, approved_only=True, limit=REVIEWS_LIMIT)
    await show(cb, views.public_reviews_text(reviews), kb.back_menu())


@router.callback_query(F.data.in_({"menu:portfolio", "menu:works"}))
async def cb_portfolio(cb: CallbackQuery, db: Database) -> None:
    """Портфолио: альбомы по услугам. menu:works — старая кнопка из истории чата."""
    albums = await repo.list_public_work_albums(db)
    if not albums:
        await show(cb, texts.WORKS_EMPTY, kb.back_menu())
        return
    await show(cb, texts.WORKS_HEADER, kb.portfolio_kb(albums))


@router.callback_query(F.data.startswith("pf:album:"))
async def cb_album(cb: CallbackQuery, db: Database, tz: ZoneInfo) -> None:
    service_id = int(cb.data.split(":")[-1])
    works = await repo.list_public_works(db, limit=WORKS_LIMIT, service_id=service_id)
    if not works:
        await show(cb, texts.PORTFOLIO_ALBUM_EMPTY, kb.portfolio_album_kb())
        return
    await cb.answer()
    message = cb.message
    if message is None:
        return
    service = works[0]["service_title"]
    total = await repo.count_public_works(db, service_id=service_id)
    header = texts.PORTFOLIO_ALBUM_HEADER.format(service=service, count=total)
    if total > len(works):
        header += texts.PORTFOLIO_ALBUM_MORE.format(shown=len(works), total=total)
    await _rewrite_message(message, header, kb.portfolio_album_kb())
    for work in works:
        date = fmt_day(ts_to_dt(int(work["starts_at"]), tz).date())
        if work["photo_before"]:
            await notify.send_photo(
                cb.bot,
                message.chat.id,
                work["photo_before"],
                caption=texts.WORK_PHOTO_BEFORE.format(service=service, date=date),
            )
        if work["photo_after"]:
            await notify.send_photo(
                cb.bot,
                message.chat.id,
                work["photo_after"],
                caption=texts.WORK_PHOTO_AFTER.format(service=service, date=date),
            )


# ---------- мастер: фото до/после ----------


@router.callback_query(F.data.startswith("ph:before:"))
async def cb_photo_before(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config
) -> None:
    await _start_photo(cb, state, db, cfg, kind="before")


@router.callback_query(F.data.startswith("ph:after:"))
async def cb_photo_after(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config
) -> None:
    await _start_photo(cb, state, db, cfg, kind="after")


async def _start_photo(
    cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config, *, kind: str
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    booking_id = int(cb.data.split(":")[-1])
    booking = await repo.get_booking(db, booking_id)
    if booking is None or booking.status != "done":
        await cb.answer(texts.PHOTO_BOOKING_NOT_DONE, show_alert=True)
        return
    if await repo.get_visit(db, booking_id) is None:
        await cb.answer(texts.PHOTO_BOOKING_NOT_DONE, show_alert=True)
        return

    await state.set_state(VisitPhoto.photo)
    await state.update_data(photo_booking=booking_id, photo_kind=kind)
    await cb.answer()
    if cb.message is not None:
        prompt = texts.PHOTO_ASK_BEFORE if kind == "before" else texts.PHOTO_ASK_AFTER
        await cb.message.answer(prompt)


@router.message(VisitPhoto.photo, F.photo)
async def on_visit_photo(
    message: Message, state: FSMContext, db: Database, cfg: Config
) -> None:
    if message.from_user is None or not await access.is_master(db, cfg, message.from_user.id):
        await state.clear()
        await message.answer(texts.NO_ACCESS, reply_markup=kb.back_menu())
        return
    data = await state.get_data()
    booking_id = int(data.get("photo_booking") or 0)
    kind = data.get("photo_kind")
    if kind not in ("before", "after") or not booking_id:
        await state.clear()
        await message.answer(texts.DATA_LOST, reply_markup=kb.back_menu())
        return

    booking = await repo.get_booking(db, booking_id)
    visit = await repo.get_visit(db, booking_id)
    if booking is None or booking.status != "done" or visit is None:
        await state.clear()
        await message.answer(texts.PHOTO_BOOKING_NOT_DONE, reply_markup=kb.back_menu())
        return

    await repo.set_visit_photo(db, booking_id, kind, message.photo[-1].file_id)
    await state.clear()
    visit = await repo.get_visit(db, booking_id)
    assert visit is not None
    await message.answer(
        texts.PHOTO_SAVED,
        reply_markup=kb.visit_photos_kb(
            booking_id,
            has_before=bool(visit["photo_before"]),
            has_after=bool(visit["photo_after"]),
            public=bool(visit["photos_public"]),
        ),
    )


@router.message(VisitPhoto.photo)
async def on_visit_photo_wrong(message: Message) -> None:
    await message.answer(texts.PHOTO_NEED_PHOTO)


@router.callback_query(F.data.startswith("ph:publish:"))
async def cb_photo_publish(
    cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    booking_id = int(cb.data.split(":")[-1])
    booking = await repo.get_booking(db, booking_id)
    visit = await repo.get_visit(db, booking_id)
    if booking is None or booking.status != "done" or visit is None:
        await cb.answer(texts.PHOTO_BOOKING_NOT_DONE, show_alert=True)
        return
    if not (visit["photo_before"] or visit["photo_after"]):
        await cb.answer(texts.PHOTO_PUBLISH_NO_PHOTO, show_alert=True)
        return

    client = await repo.get_client(db, booking.client_id)
    if client is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    rt = await runtime.load(db)
    if not await repo.has_consent(
        db, client.user_id, repo.CONSENT_PHOTO, rt.consent_version
    ):
        await notify.send(
            cb.bot,
            booking.tg_id,
            texts.PHOTO_CONSENT_ASK.format(service=booking.service_title),
            reply_markup=kb.photo_consent_kb(booking.id),
        )
        await cb.answer(texts.ALERT_PHOTO_NO_CONSENT, show_alert=True)
        return

    await repo.set_visit_public(db, booking_id, True)
    await cb.answer(texts.ALERT_PHOTO_PUBLISHED)
    await _refresh_visit_card(cb, db, booking_id, tz)


@router.callback_query(F.data.startswith("ph:hide:"))
async def cb_photo_hide(
    cb: CallbackQuery, db: Database, cfg: Config, tz: ZoneInfo
) -> None:
    if not await access.is_master(db, cfg, cb.from_user.id):
        await _deny_master(cb)
        return
    booking_id = int(cb.data.split(":")[-1])
    if await repo.get_visit(db, booking_id) is None:
        await cb.answer(texts.PHOTO_BOOKING_NOT_DONE, show_alert=True)
        return
    await repo.set_visit_public(db, booking_id, False)
    await cb.answer(texts.ALERT_PHOTO_HIDDEN)
    await _refresh_visit_card(cb, db, booking_id, tz)


async def _refresh_visit_card(
    cb: CallbackQuery, db: Database, booking_id: int, tz: ZoneInfo
) -> None:
    booking = await repo.get_booking(db, booking_id)
    visit = await repo.get_visit(db, booking_id)
    if booking is None or visit is None or cb.message is None:
        return
    await _rewrite(
        cb,
        views.master_card(booking, tz, texts.TITLE_DONE),
        kb.visit_photos_kb(
            booking_id,
            has_before=bool(visit["photo_before"]),
            has_after=bool(visit["photo_after"]),
            public=bool(visit["photos_public"]),
        ),
    )


# ---------- клиент: согласие на публикацию фото ----------


@router.callback_query(F.data.startswith("ph:yes:"))
async def cb_photo_consent_yes(
    cb: CallbackQuery, db: Database, cfg: Config
) -> None:
    booking = await repo.get_booking_for_client(
        db, int(cb.data.split(":")[-1]), cb.from_user.id
    )
    if booking is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    client = await repo.get_client(db, booking.client_id)
    if client is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    rt = await runtime.load(db)
    await repo.add_consent(db, client.user_id, repo.CONSENT_PHOTO, rt.consent_version)
    await show(cb, texts.PHOTO_CONSENT_YES_CLIENT, kb.back_menu())
    await notify.broadcast(
        cb.bot,
        await access.master_ids(db, cfg),
        texts.PHOTO_CONSENT_MASTER_YES.format(
            name=booking.client_name or texts.CLIENT_NO_NAME,
            service=booking.service_title,
        ),
        reply_markup=kb.photo_publish_kb(booking.id),
    )


@router.callback_query(F.data.startswith("ph:no:"))
async def cb_photo_consent_no(
    cb: CallbackQuery, db: Database, cfg: Config
) -> None:
    booking = await repo.get_booking_for_client(
        db, int(cb.data.split(":")[-1]), cb.from_user.id
    )
    if booking is None:
        await cb.answer(texts.REVIEW_NOT_FOUND, show_alert=True)
        return
    await show(cb, texts.PHOTO_CONSENT_NO_CLIENT, kb.back_menu())
    await notify.broadcast(
        cb.bot,
        await access.master_ids(db, cfg),
        texts.PHOTO_CONSENT_MASTER_NO.format(
            name=booking.client_name or texts.CLIENT_NO_NAME,
            service=booking.service_title,
        ),
    )
