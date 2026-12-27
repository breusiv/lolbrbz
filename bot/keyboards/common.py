"""Сборка клавиатур.

Своих текстов здесь нет: все надписи лежат в bot/texts.py (константы BTN_*).
Когда хочется поменять слово на кнопке — правится texts.py, а не этот файл.
"""

from __future__ import annotations

from datetime import date

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestUsers,
    ReplyKeyboardMarkup,
)

from .. import texts
from ..repo import Booking, Service
from ..timeutil import WEEKDAYS_SHORT, fmt_day_button, fmt_hm, ts_to_dt


def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows
        ]
    )


def main_menu(is_master: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [(texts.BTN_BOOK, "menu:book")],
        [(texts.BTN_PRICE, "menu:price")],
        [(texts.BTN_MY, "menu:my")],
        [(texts.BTN_PREP, "menu:prep")],
        [(texts.BTN_REVIEWS, "menu:reviews")],
        [(texts.BTN_WORKS, "menu:portfolio")],
        [(texts.BTN_NEWS, "menu:news")],
    ]
    if is_master:
        rows.append([(texts.BTN_MASTER, "menu:master")])
    return _kb(rows)


def back_menu() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_BACK, "menu:start")]])


def portfolio_kb(albums: list) -> InlineKeyboardMarkup:
    """Альбомы портфолио: по кнопке на каждую услугу с опубликованными работами."""
    rows = [
        [
            (
                texts.BTN_PORTFOLIO_ALBUM.format(
                    service=row["service_title"], count=row["works_count"]
                ),
                f"pf:album:{row['service_id']}",
            )
        ]
        for row in albums
    ]
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def portfolio_album_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [(texts.BTN_BACK_TO_PORTFOLIO, "menu:portfolio")],
            [(texts.BTN_BACK, "menu:start")],
        ]
    )


def services_kb(services: list[Service]) -> InlineKeyboardMarkup:
    rows = [
        [
            (
                texts.BTN_SERVICE.format(
                    title=service.title,
                    duration=service.duration_min,
                    price=service.price_label,
                ),
                f"svc:{service.id}",
            )
        ]
        for service in services
    ]
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def days_kb(days: list[tuple[date, int]], *, offset: int, has_more: bool) -> InlineKeyboardMarkup:
    """days: (дата, сколько свободных окон). Пустые дни не показываем."""
    free = [(day, count) for day, count in days if count > 0]
    rows: list[list[tuple[str, str]]] = []
    for day, count in free:
        label = texts.BTN_DAY.format(
            date=f"{day.day:02d}.{day.month:02d}",
            weekday=WEEKDAYS_SHORT[day.weekday()],
            count=count,
        )
        rows.append([(label, f"day:{day.isoformat()}")])
    if not rows:
        rows.append([(texts.BTN_NO_SLOTS, "noop")])
    nav: list[tuple[str, str]] = []
    if has_more:
        nav.append((texts.BTN_MORE_DAYS, f"days:{offset}"))
    nav.append((texts.BTN_BACK, "menu:start"))
    rows.append(nav)
    return _kb(rows)


def slots_kb(slots: list[int], tz, *, prefix: str) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    chunk: list[tuple[str, str]] = []
    for slot in slots:
        chunk.append((fmt_hm(slot, tz), f"{prefix}:{slot}"))
        if len(chunk) == 3:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([(texts.BTN_BACK_DAY, "back:days"), (texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def consent_kb() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_CONSENT_YES, "consent:yes")], [(texts.BTN_BACK, "menu:start")]])


def comment_kb() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_SKIP, "comment:skip")], [(texts.BTN_BACK, "menu:start")]])


def confirm_kb() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_CONFIRM, "book:confirm")], [(texts.BTN_BACK, "menu:start")]])


def payment_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [(texts.BTN_PAY_CASH, "pay:cash"), (texts.BTN_PAY_TRANSFER, "pay:transfer")],
            [(texts.BTN_BACK, "menu:start")],
        ]
    )


def move_request_kb(request_id: int) -> InlineKeyboardMarkup:
    """Кнопки мастера на запросе о переносе."""
    return _kb(
        [
            [(texts.BTN_MOVE_APPROVE, f"mv:ok:{request_id}")],
            [(texts.BTN_MOVE_DECLINE, f"mv:no:{request_id}")],
        ]
    )


def booking_actions_kb(booking_id: int, offer_online: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    if offer_online:
        rows.append([(texts.BTN_PAY_ONLINE, f"pay:online:{booking_id}")])
    rows.append([(texts.BTN_MOVE, f"cl:move:{booking_id}")])
    rows.append([(texts.BTN_CANCEL, f"cl:cancel:{booking_id}")])
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def cancel_confirm_kb(booking_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [(texts.BTN_CANCEL_YES, f"cl:cancel:yes:{booking_id}")],
            [(texts.BTN_KEEP, "menu:my")],
        ]
    )


def cancel_late_kb(booking_id: int) -> InlineKeyboardMarkup:
    """Поздняя отмена: предупреждаем о штрафе, но не запрещаем."""
    return _kb(
        [
            [(texts.BTN_CANCEL_ANYWAY, f"cl:cancel:yes:{booking_id}")],
            [(texts.BTN_KEEP, "menu:my")],
        ]
    )


def my_bookings_kb(bookings: list[Booking], tz) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for booking in bookings:
        if not booking.is_active:
            continue
        label = texts.BTN_MY_BOOKING.format(
            time=fmt_hm(booking.starts_at, tz), service=booking.service_title
        )
        if len(label) > 55:
            label = label[:52] + "…"
        rows.append(
            [
                (label, f"cl:move:{booking.id}"),
                (texts.BTN_CANCEL_SHORT, f"cl:cancel:{booking.id}"),
            ]
        )
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def _deposit_row(booking_id: int) -> list[tuple[str, str]]:
    """Кнопки подтверждения предоплаты."""
    return [
        (texts.BTN_DEPOSIT_OK, f"dp:ok:{booking_id}"),
        (texts.BTN_DEPOSIT_NO, f"dp:no:{booking_id}"),
    ]


def refund_kb(booking_id: int, with_back: bool = False) -> InlineKeyboardMarkup:
    """Кнопка для мастера: он вернул деньги, дальше нужен чек."""
    rows = [[(texts.BTN_REFUND_SENT, f"dp:refund:{booking_id}")]]
    if with_back:
        rows.append([(texts.BTN_BACK_TO_LIST, "mk:all")])
    return _kb(rows)


def refund_ack_kb(booking_id: int) -> InlineKeyboardMarkup:
    """Необязательное подтверждение получения возврата клиентом."""
    return _kb([[(texts.BTN_REFUND_ACK, f"dp:ack:{booking_id}")]])


def master_booking_kb(
    booking_id: int, with_back: bool = False, deposit_awaiting: bool = False
) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = [
        [
            (texts.BTN_DONE, f"mk:done:{booking_id}"),
            (texts.BTN_NOSHOW, f"mk:noshow:{booking_id}"),
        ],
        [(texts.BTN_CANCEL_BOOKING, f"mk:cancel:{booking_id}")],
    ]
    if deposit_awaiting:
        rows.insert(0, _deposit_row(booking_id))
    if with_back:
        rows.append([(texts.BTN_BACK_TO_LIST, "mk:all")])
    return _kb(rows)


def master_pending_kb(
    booking_id: int, with_back: bool = False, deposit_awaiting: bool = False
) -> InlineKeyboardMarkup:
    """Кнопки для заявки, которая ждёт решения мастера."""
    rows: list[list[tuple[str, str]]] = [
        [
            (texts.BTN_ACCEPT, f"mk:ok:{booking_id}"),
            (texts.BTN_REJECT, f"mk:no:{booking_id}"),
        ],
    ]
    if deposit_awaiting:
        rows.insert(0, _deposit_row(booking_id))
    if with_back:
        rows.append([(texts.BTN_BACK_TO_LIST, "mk:all")])
    return _kb(rows)


def prepay_kb(online: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    if online:
        rows.append([(texts.BTN_PAY_ONLINE, "prepay:online")])
    rows.append([(texts.BTN_PREPAY_DONE, "prepay:done")])
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def back_to_list() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_BACK_TO_LIST, "mk:all")]])


def master_list_kb(bookings: list[Booking], tz) -> InlineKeyboardMarkup:
    """Список ближайших записей: нажатие открывает карточку, а не отменяет сразу."""
    rows: list[list[tuple[str, str]]] = []
    for booking in bookings:
        moment = ts_to_dt(booking.starts_at, tz)
        mark = texts.MASTER_ALL_PENDING_MARK if booking.status == "pending" else ""
        label = texts.BTN_ALL_BOOKING.format(
            date=fmt_day_button(moment.date()),
            time=fmt_hm(booking.starts_at, tz),
            name=booking.client_name or texts.CLIENT_NO_NAME,
            mark=mark,
        )
        if len(label) > 60:
            label = label[:57] + "…"
        rows.append([(label, f"mk:view:{booking.id}")])
    rows.append([(texts.BTN_BACK, "menu:master")])
    return _kb(rows)


def rebook_kb() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_REBOOK, "menu:book")], [(texts.BTN_BACK, "menu:start")]])


def repeat_kb() -> InlineKeyboardMarkup:
    """Напоминание «пора обновить»: сразу предлагаем записаться снова."""
    return _kb([[(texts.BTN_BOOK_AGAIN, "menu:book")], [(texts.BTN_BACK, "menu:start")]])


def master_menu_kb(
    auto_confirm: bool = False,
    show_owner_tools: bool = True,
    show_bookings: bool = True,
) -> InlineKeyboardMarkup:
    """show_owner_tools: «Мастера» и переключатель — владельцу; show_bookings — мастеру."""
    toggle = texts.BTN_TOGGLE_OFF if auto_confirm else texts.BTN_TOGGLE_ON
    rows: list[list[tuple[str, str]]] = []
    if show_bookings:
        rows.append([(texts.BTN_TODAY, "mk:today")])
        rows.append([(texts.BTN_ALL, "mk:all")])
        rows.append([(texts.BTN_TOP, "mk:top")])
        rows.append([(texts.BTN_REVIEWS, "mk:reviews")])
    if show_owner_tools:
        rows.append([(texts.BTN_MASTERS, "mk:masters")])
        rows.append([(texts.BTN_CLIENTS_LIST, "crm:page:0")])
        rows.append([(texts.BTN_BROADCAST, "mk:broadcast")])
        rows.append([(toggle, "mk:toggle")])
    rows.append([(texts.BTN_BACK, "menu:start")])
    return _kb(rows)


def masters_kb(
    entries: list[tuple[int, str, bool]], restorable: list[int]
) -> InlineKeyboardMarkup:
    """Для мастера: ✏️ переименовать, ✕ убрать (если can_delete); ↺ возвращает скрытого."""
    rows: list[list[tuple[str, str]]] = []
    for tg_id, label, can_delete in entries:
        row = [(texts.BTN_MASTER_RENAME.format(label=label), f"mk:master:rename:{tg_id}")]
        if can_delete:
            row.append((texts.BTN_MASTER_DELETE_LABEL.format(label=label), f"mk:master:ask:{tg_id}"))
        rows.append(row)
    for tg_id in restorable:
        rows.append([(texts.BTN_MASTER_RESTORE.format(tg_id=tg_id), f"mk:master:restore:{tg_id}")])
    rows.append([(texts.BTN_MASTERS_ADD, "mk:master:add")])
    rows.append([(texts.BTN_BACK, "menu:master")])
    return _kb(rows)


def master_remove_confirm_kb(tg_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [(texts.BTN_MASTER_DELETE_YES, f"mk:master:del:{tg_id}")],
            [(texts.BTN_MASTER_CANCEL, "mk:masters")],
        ]
    )


def pick_user_kb() -> ReplyKeyboardMarkup:
    """Системная кнопка выбора человека из контактов Telegram — без всяких /id."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=texts.BTN_PICK_USER,
                    request_users=KeyboardButtonRequestUsers(
                        request_id=1,
                        user_is_bot=False,
                        max_quantity=1,
                        request_name=True,
                        request_username=True,
                    ),
                )
            ]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def master_name_kb(suggested: str = "") -> InlineKeyboardMarkup:
    """Подтвердить имя из Telegram или отказаться."""
    rows: list[list[tuple[str, str]]] = []
    if suggested:
        rows.append([(texts.BTN_MASTER_NAME_KEEP.format(name=suggested), "mk:master:name:keep")])
    rows.append([(texts.BTN_MASTER_CANCEL, "mk:master:name:cancel")])
    return _kb(rows)


def clients_page_kb(
    clients: list, *, offset: int, page_size: int, total: int
) -> InlineKeyboardMarkup:
    """Номерные кнопки открывают карточку клиента, снизу — навигация по страницам."""
    rows: list[list[tuple[str, str]]] = []
    chunk: list[tuple[str, str]] = []
    for index, client in enumerate(clients, start=offset + 1):
        chunk.append((str(index), f"crm:card:{client.id}:{offset}"))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)

    nav: list[tuple[str, str]] = []
    if offset > 0:
        nav.append((texts.BTN_CLIENTS_PREV, f"crm:page:{max(0, offset - page_size)}"))
    if offset + page_size < total:
        nav.append((texts.BTN_CLIENTS_NEXT, f"crm:page:{offset + page_size}"))
    if nav:
        rows.append(nav)

    rows.append([(texts.BTN_BACK, "menu:master")])
    return _kb(rows)


def client_contact_kb(client, *, offset: int = 0) -> InlineKeyboardMarkup:
    """Карточка клиента: ссылка на личный чат, заметки и возврат к списку."""
    rows: list[list[InlineKeyboardButton]] = []
    if client.username:
        rows.append(
            [
                InlineKeyboardButton(
                    text=texts.BTN_CLIENTS_WRITE, url=f"https://t.me/{client.username}"
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=texts.BTN_CLIENT_NOTES,
                callback_data=f"cn:hub:{client.id}:l{offset}",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=texts.BTN_CLIENTS_BACK, callback_data=f"crm:page:{offset}"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def client_top_kb(client) -> InlineKeyboardMarkup:
    """Карточка из «Топа»: заметки и возврат в топ."""
    return _kb(
        [
            [(texts.BTN_CLIENT_NOTES, f"cn:hub:{client.id}:t")],
            [(texts.BTN_BACK_TO_TOP, "mk:top")],
        ]
    )


def client_notes_kb(client, origin: str) -> InlineKeyboardMarkup:
    """Экран заметок: по кнопке на каждое поле."""
    return _kb(
        [
            [(texts.BTN_FIELD_SKIN, f"cn:f:skin:{client.id}:{origin}")],
            [(texts.BTN_FIELD_CONTRA, f"cn:f:contra:{client.id}:{origin}")],
            [(texts.BTN_FIELD_TAGS, f"cn:f:tags:{client.id}:{origin}")],
            [(texts.BTN_FIELD_NOTES, f"cn:f:notes:{client.id}:{origin}")],
            [(texts.BTN_CLIENT_FIELD_BACK, f"cn:card:{client.id}:{origin}")],
        ]
    )


def client_field_cancel_kb(client_id: int, origin: str) -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_MASTER_CANCEL, f"cn:hub:{client_id}:{origin}")]])


def back_to_top() -> InlineKeyboardMarkup:
    """Возврат из карточки клиента к списку «Топ клиентов»."""
    return _kb([[(texts.BTN_BACK_TO_TOP, "mk:top")]])


def top_clients_kb(rows: list) -> InlineKeyboardMarkup:
    """Кнопки топа: нажатие открывает карточку клиента."""
    buttons = [
        [
            (
                texts.BTN_TOP_CLIENT.format(
                    name=row["name"] or texts.CLIENT_NO_NAME, visits=row["visits_count"]
                ),
                f"mk:client:{row['client_id']}",
            )
        ]
        for row in rows
    ]
    buttons.append([(texts.BTN_BACK, "menu:master")])
    return _kb(buttons)


def news_kb(subscribed: bool) -> InlineKeyboardMarkup:
    if subscribed:
        return _kb([[(texts.BTN_UNSUBSCRIBE, "news:off")], [(texts.BTN_BACK, "menu:start")]])
    return _kb([[(texts.BTN_SUBSCRIBE, "news:on")], [(texts.BTN_BACK, "menu:start")]])


def broadcast_cancel_kb() -> InlineKeyboardMarkup:
    """Пока ждём текст рассылки: можно передумать и вернуться в панель."""
    return _kb([[(texts.BTN_MASTER_CANCEL, "bc:cancel")]])


def broadcast_preview_kb(count: int) -> InlineKeyboardMarkup:
    """Подтверждение перед отправкой: видно, скольким уйдёт сообщение."""
    return _kb(
        [
            [(texts.BTN_BROADCAST_SEND.format(count=count), "bc:send")],
            [(texts.BTN_MASTER_CANCEL, "bc:cancel")],
        ]
    )


def review_rating_kb(booking_id: int) -> InlineKeyboardMarkup:
    """Оценка визита: одна строка из пяти кнопок."""
    return _kb([[(str(rating), f"rv:rate:{booking_id}:{rating}") for rating in range(1, 6)]])


def review_skip_kb(review_id: int) -> InlineKeyboardMarkup:
    """Клиент может не писать текст — оценка уже сохранена."""
    return _kb([[(texts.BTN_SKIP, f"rv:skip:{review_id}")]])


def review_moderation_kb(
    review_id: int, approved: bool, with_back: bool = True
) -> InlineKeyboardMarkup:
    """Публикация отзыва: одобренный можно скрыть, новый — опубликовать."""
    rows: list[list[tuple[str, str]]] = []
    if approved:
        rows.append([(texts.BTN_REVIEW_HIDE, f"rv:hide:{review_id}")])
    else:
        rows.append([(texts.BTN_REVIEW_PUBLISH, f"rv:pub:{review_id}")])
        rows.append([(texts.BTN_REVIEW_HIDE, f"rv:hide:{review_id}")])
    if with_back:
        rows.append([(texts.BTN_BACK_TO_REVIEWS, "mk:reviews")])
    return _kb(rows)


def master_reviews_kb(reviews: list) -> InlineKeyboardMarkup:
    """Кнопки к отзывам в списке мастера."""
    rows: list[list[tuple[str, str]]] = []
    for index, review in enumerate(reviews, start=1):
        rows.append(
            [(texts.BTN_REVIEW_VIEW.format(index=index), f"rv:view:{review.id}")]
        )
    rows.append([(texts.BTN_BACK, "menu:master")])
    return _kb(rows)


def back_to_reviews() -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_BACK_TO_REVIEWS, "mk:reviews")]])


def visit_photos_kb(
    booking_id: int, *, has_before: bool, has_after: bool, public: bool
) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = [
        [
            (texts.BTN_PHOTO_BEFORE, f"ph:before:{booking_id}"),
            (texts.BTN_PHOTO_AFTER, f"ph:after:{booking_id}"),
        ]
    ]
    if has_before or has_after:
        if public:
            rows.append([(texts.BTN_PHOTO_HIDE, f"ph:hide:{booking_id}")])
        else:
            rows.append([(texts.BTN_PHOTO_PUBLISH, f"ph:publish:{booking_id}")])
    rows.append([(texts.BTN_BACK, "menu:master")])
    return _kb(rows)


def photo_consent_kb(booking_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [(texts.BTN_PHOTO_CONSENT_YES, f"ph:yes:{booking_id}")],
            [(texts.BTN_PHOTO_CONSENT_NO, f"ph:no:{booking_id}")],
        ]
    )


def photo_publish_kb(booking_id: int) -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_PHOTO_PUBLISH, f"ph:publish:{booking_id}")]])
