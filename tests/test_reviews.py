from __future__ import annotations

from types import SimpleNamespace

from bot import repo, runtime, texts, views
from bot.handlers import master, reviews
from bot.handlers.reviews import ReviewFlow, VisitPhoto

from .base import TZ, at
from .test_flow import CLIENT_ID, MASTER_ID, FakeCallback, FakeMessage, FlowTestCase

STRANGER = 777_001


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class ReviewFlowTests(FlowTestCase):
    async def _finish_booking(self) -> tuple[int, FakeCallback]:
        booking = await self._make_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"mk:done:{booking.id}", MASTER_ID)
        await master.cb_done(cb, self.db, self.cfg, TZ)
        return booking.id, cb

    async def _rate(self, booking_id: int, rating: int = 5) -> FakeCallback:
        cb = FakeCallback(self.bot, f"rv:rate:{booking_id}:{rating}", CLIENT_ID)
        await reviews.cb_rate(cb, self.state, self.db)
        return cb

    async def test_done_prompts_review_and_shows_photo_buttons(self):
        booking_id, cb = await self._finish_booking()

        self.assertIn(texts.REVIEW_ASK, self.bot.texts_to(CLIENT_ID))
        rating_markup = self.bot.markup_to(CLIENT_ID)[-1]
        self.assertTrue(
            any(data.startswith(f"rv:rate:{booking_id}:") for data in callbacks(rating_markup))
        )

        photo_markup = cb.message.outbox[-1][1]
        self.assertIn(f"ph:before:{booking_id}", callbacks(photo_markup))
        self.assertIn(f"ph:after:{booking_id}", callbacks(photo_markup))

    async def test_rating_then_text_saves_review_and_notifies_master(self):
        booking_id, _ = await self._finish_booking()
        cb = await self._rate(booking_id, 5)

        self.assertEqual(await self.state.get_state(), ReviewFlow.comment.state)
        prompt, markup = cb.message.outbox[-1]
        self.assertIn(views.stars(5), prompt)
        self.assertIn(f"rv:skip:", callbacks(markup)[0])

        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "Всё очень понравилось"
        await reviews.on_review_text(message, self.state, self.db, self.cfg, TZ)

        review = await repo.get_review_by_booking(self.db, booking_id)
        assert review is not None
        self.assertEqual(review.rating, 5)
        self.assertEqual(review.text, "Всё очень понравилось")
        self.assertIsNone(await self.state.get_state())

        master_text = " ".join(self.bot.texts_to(MASTER_ID))
        self.assertIn("Всё очень понравилось", master_text)
        moderation = self.bot.markup_to(MASTER_ID)[-1]
        self.assertIn(f"rv:pub:{review.id}", callbacks(moderation))

    async def test_skip_keeps_rating_without_text(self):
        booking_id, _ = await self._finish_booking()
        await self._rate(booking_id, 4)

        cb = FakeCallback(self.bot, f"rv:skip:{1}", CLIENT_ID)
        review = await repo.get_review_by_booking(self.db, booking_id)
        assert review is not None
        cb.data = f"rv:skip:{review.id}"
        await reviews.cb_skip(cb, self.state, self.db, self.cfg, TZ)

        saved = await repo.get_review(self.db, review.id)
        assert saved is not None
        self.assertEqual(saved.rating, 4)
        self.assertIsNone(saved.text)
        self.assertIsNone(await self.state.get_state())
        self.assertTrue(self.bot.texts_to(MASTER_ID))

    async def test_second_rating_is_rejected(self):
        booking_id, _ = await self._finish_booking()
        await self._rate(booking_id, 5)

        again = FakeCallback(self.bot, f"rv:rate:{booking_id}:3", CLIENT_ID)
        await reviews.cb_rate(again, self.state, self.db)

        self.assertEqual(again.answered, [texts.REVIEW_ALREADY])

    async def test_foreign_client_cannot_rate(self):
        booking_id, _ = await self._finish_booking()

        cb = FakeCallback(self.bot, f"rv:rate:{booking_id}:5", STRANGER)
        await reviews.cb_rate(cb, self.state, self.db)

        self.assertEqual(cb.answered, [texts.REVIEW_NOT_FOUND])

    async def test_master_publishes_and_hides_review(self):
        booking_id, _ = await self._finish_booking()
        await self._rate(booking_id, 5)
        review = await repo.get_review_by_booking(self.db, booking_id)
        assert review is not None

        publish = FakeCallback(self.bot, f"rv:pub:{review.id}", MASTER_ID)
        await reviews.cb_review_publish(publish, self.db, self.cfg, TZ)

        published = await repo.get_review(self.db, review.id)
        assert published is not None
        self.assertEqual(published.approved, 1)
        self.assertIn(texts.REVIEW_CLIENT_PUBLISHED, self.bot.texts_to(CLIENT_ID))

        hide = FakeCallback(self.bot, f"rv:hide:{review.id}", MASTER_ID)
        await reviews.cb_review_hide(hide, self.db, self.cfg, TZ)

        hidden = await repo.get_review(self.db, review.id)
        assert hidden is not None
        self.assertEqual(hidden.approved, 0)

    async def test_public_reviews_show_only_approved(self):
        booking_id, _ = await self._finish_booking()
        await self._rate(booking_id, 5)
        message = FakeMessage(self.bot, CLIENT_ID)
        message.text = "Опубликованный отзыв"
        await reviews.on_review_text(message, self.state, self.db, self.cfg, TZ)
        review = await repo.get_review_by_booking(self.db, booking_id)
        assert review is not None
        await repo.set_review_approved(self.db, review.id, True)

        cb = FakeCallback(self.bot, "menu:reviews", CLIENT_ID)
        await reviews.cb_public_reviews(cb, self.db)

        shown, _ = cb.message.outbox[-1]
        self.assertIn("Опубликованный отзыв", shown)
        self.assertIn(views.stars(5), shown)


class ReviewPhotoTests(FlowTestCase):
    async def _finish_booking(self) -> int:
        booking = await self._make_booking(at(self.day, 600))
        cb = FakeCallback(self.bot, f"mk:done:{booking.id}", MASTER_ID)
        await master.cb_done(cb, self.db, self.cfg, TZ)
        return booking.id

    async def _save_photo(self, booking_id: int, kind: str, file_id: str) -> None:
        cb = FakeCallback(self.bot, f"ph:{kind}:{booking_id}", MASTER_ID)
        await (
            reviews.cb_photo_before(cb, self.state, self.db, self.cfg)
            if kind == "before"
            else reviews.cb_photo_after(cb, self.state, self.db, self.cfg)
        )
        message = FakeMessage(self.bot, MASTER_ID)
        message.photo = [SimpleNamespace(file_id=file_id)]
        await reviews.on_visit_photo(message, self.state, self.db, self.cfg)

    async def test_photo_is_saved_to_visit(self):
        booking_id = await self._finish_booking()
        await self._save_photo(booking_id, "before", "PH_BEFORE")

        visit = await repo.get_visit(self.db, booking_id)
        assert visit is not None
        self.assertEqual(visit["photo_before"], "PH_BEFORE")
        self.assertIsNone(await self.state.get_state())

    async def test_publish_without_consent_asks_client_first(self):
        booking_id = await self._finish_booking()
        await self._save_photo(booking_id, "before", "PH_BEFORE")

        cb = FakeCallback(self.bot, f"ph:publish:{booking_id}", MASTER_ID)
        await reviews.cb_photo_publish(cb, self.db, self.cfg, TZ)

        visit = await repo.get_visit(self.db, booking_id)
        assert visit is not None
        self.assertEqual(visit["photos_public"], 0)
        self.assertIn(
            texts.PHOTO_CONSENT_ASK.format(service=self.service.title),
            self.bot.texts_to(CLIENT_ID),
        )

    async def test_client_consent_then_publish_and_gallery(self):
        booking_id = await self._finish_booking()
        await self._save_photo(booking_id, "before", "PH_BEFORE")
        await self._save_photo(booking_id, "after", "PH_AFTER")

        yes = FakeCallback(self.bot, f"ph:yes:{booking_id}", CLIENT_ID)
        await reviews.cb_photo_consent_yes(yes, self.db, self.cfg)

        client = await repo.get_client_by_tg(self.db, CLIENT_ID)
        assert client is not None
        rt = await runtime.load(self.db)
        self.assertTrue(
            await repo.has_consent(
                self.db, client.user_id, repo.CONSENT_PHOTO, rt.consent_version
            )
        )
        self.assertTrue(
            any(
                texts.PHOTO_CONSENT_MASTER_YES.format(
                    name="Анна", service=self.service.title
                )
                in text
                for text in self.bot.texts_to(MASTER_ID)
            )
        )

        publish = FakeCallback(self.bot, f"ph:publish:{booking_id}", MASTER_ID)
        await reviews.cb_photo_publish(publish, self.db, self.cfg, TZ)

        visit = await repo.get_visit(self.db, booking_id)
        assert visit is not None
        self.assertEqual(visit["photos_public"], 1)

        gallery = FakeCallback(self.bot, "menu:portfolio", CLIENT_ID)
        await reviews.cb_portfolio(gallery, self.db)

        header, markup = gallery.message.outbox[-1]
        self.assertEqual(header, texts.WORKS_HEADER)
        self.assertIn(f"pf:album:{self.service.id}", callbacks(markup))

        album = FakeCallback(self.bot, f"pf:album:{self.service.id}", CLIENT_ID)
        await reviews.cb_album(album, self.db, TZ)

        self.assertEqual(self.bot.photos_to(CLIENT_ID), ["PH_BEFORE", "PH_AFTER"])
        album_header, _ = album.message.outbox[-1]
        self.assertEqual(
            album_header,
            texts.PORTFOLIO_ALBUM_HEADER.format(
                service=self.service.title, count=1
            ),
        )

    async def test_hide_removes_photo_from_gallery(self):
        booking_id = await self._finish_booking()
        await self._save_photo(booking_id, "before", "PH_BEFORE")
        yes = FakeCallback(self.bot, f"ph:yes:{booking_id}", CLIENT_ID)
        await reviews.cb_photo_consent_yes(yes, self.db, self.cfg)
        publish = FakeCallback(self.bot, f"ph:publish:{booking_id}", MASTER_ID)
        await reviews.cb_photo_publish(publish, self.db, self.cfg, TZ)

        hide = FakeCallback(self.bot, f"ph:hide:{booking_id}", MASTER_ID)
        await reviews.cb_photo_hide(hide, self.db, self.cfg, TZ)

        visit = await repo.get_visit(self.db, booking_id)
        assert visit is not None
        self.assertEqual(visit["photos_public"], 0)
        self.assertEqual(await repo.list_public_works(self.db), [])

    async def test_wrong_media_is_explained(self):
        booking_id = await self._finish_booking()
        cb = FakeCallback(self.bot, f"ph:before:{booking_id}", MASTER_ID)
        await reviews.cb_photo_before(cb, self.state, self.db, self.cfg)

        message = FakeMessage(self.bot, MASTER_ID)
        message.text = "не фото"
        await reviews.on_visit_photo_wrong(message)

        self.assertEqual(message.outbox[-1][0], texts.PHOTO_NEED_PHOTO)
        self.assertEqual(await self.state.get_state(), VisitPhoto.photo.state)
