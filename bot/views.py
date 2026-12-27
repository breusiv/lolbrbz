"""Сборка карточек и списков.

Своих слов здесь нет: все фразы лежат в bot/texts.py. Этот файл решает,
из каких данных и в каком порядке собирается текст.
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from . import texts
from .repo import Booking, Client, Review, Service
from .timeutil import fmt_day, fmt_hm, fmt_ts, money, ts_to_dt
from .ui import esc


def fmt_when(starts_at: int, duration_min: int, tz: ZoneInfo) -> str:
    """'8 декабря, вторник, 14:00–15:30'"""
    day = ts_to_dt(starts_at, tz).date()
    return f"{fmt_day(day)}, {fmt_hm(starts_at, tz)}–{fmt_hm(starts_at + duration_min * 60, tz)}"


def service_line(service: Service) -> str:
    line = texts.SERVICE_LINE.format(
        title=service.title, duration=service.duration_min, price=service.price_label
    )
    if service.description:
        line += f"\n<i>{service.description}</i>"
    return line


def price_text(services: list[Service]) -> str:
    return texts.PRICE_HEADER + "\n\n".join(service_line(service) for service in services) + texts.PRICE_FOOTER


def booking_card(booking: Booking, tz: ZoneInfo, address: str) -> str:
    return texts.BOOKED.format(
        service=booking.service_title,
        when=fmt_when(booking.starts_at, booking.duration_min, tz),
        price=money(booking.price_cents),
        address=address,
    )


def booking_line(booking: Booking, tz: ZoneInfo) -> str:
    return texts.MY_BOOKING_LINE.format(
        when=fmt_when(booking.starts_at, booking.duration_min, tz),
        service=booking.service_title,
        price=money(booking.price_cents),
    )


def my_bookings_text(
    bookings: list[Booking], tz: ZoneInfo, stats: dict[str, Any] | None = None
) -> str:
    has_history = bool(stats and stats.get("total"))
    if not bookings and not has_history:
        return texts.MY_BOOKINGS_EMPTY

    parts = [texts.MY_BOOKINGS_HEADER]
    if has_history:
        assert stats is not None
        last = (
            fmt_ts(int(stats["last_visit_at"]), tz)
            if stats.get("last_visit_at")
            else texts.EMPTY_VALUE
        )
        parts.append(
            "\n"
            + texts.MY_STATS.format(
                total=stats["total"],
                visits=stats["visits"],
                last=last,
                spent=money(int(stats["spent_cents"])),
            )
        )
    for booking in bookings:
        parts.append(
            f"\n{booking_line(booking, tz)}\n"
            f"<i>{texts.STATUS_LABEL.get(booking.status, booking.status)}</i>"
        )
    return "\n".join(parts)


def top_clients_text(rows: list[Any], tz: ZoneInfo) -> str:
    """Топ клиентов по визитам для владельца."""
    if not rows:
        return texts.MASTER_TOP_EMPTY
    parts = [texts.MASTER_TOP_HEADER.strip()]
    for index, row in enumerate(rows, start=1):
        last = (
            fmt_ts(int(row["last_visit_at"]), tz)
            if row["last_visit_at"]
            else texts.EMPTY_VALUE
        )
        parts.append(
            texts.MASTER_TOP_LINE.format(
                index=index,
                name=row["name"] or texts.CLIENT_NO_NAME,
                visits=row["visits_count"],
                spent=money(int(row["spent_cents"] or 0)),
                last=last,
            )
        )
    return "\n".join(parts)


def stars(rating: int) -> str:
    """Пять звёзд с заполнением: ★★★☆☆."""
    rating = max(0, min(5, rating))
    return "★" * rating + "☆" * (5 - rating)


def _public_name(name: str | None) -> str:
    """В публичных отзывах — только имя, без фамилии и контактов."""
    clean = (name or "").strip()
    return clean.split()[0] if clean else texts.REVIEWS_ANON


def review_card(review: Review, tz: ZoneInfo, title: str | None = None) -> str:
    """Карточка отзыва для мастера: кто, что за визит, оценка и текст."""
    body = texts.REVIEW_MASTER_CARD.format(
        name=esc(review.client_name or texts.CLIENT_NO_NAME),
        service=review.service_title,
        when=fmt_when(review.starts_at, review.duration_min, tz),
        stars=stars(review.rating),
        text=esc(review.text, limit=500) or texts.REVIEW_MASTER_NO_TEXT,
    )
    if review.approved:
        body += texts.REVIEW_MASTER_CARD_PUBLISHED
    else:
        body += texts.REVIEW_MASTER_CARD_HIDDEN
    return f"<b>{title}</b>\n\n{body}" if title else body


def public_reviews_text(reviews: list[Review]) -> str:
    """Раздел «Отзывы» для клиентов: только одобренные мастером."""
    if not reviews:
        return texts.REVIEWS_EMPTY
    parts = [texts.REVIEWS_HEADER]
    for review in reviews:
        comment = f"\n{esc(review.text, limit=500)}" if review.text else ""
        parts.append(
            texts.REVIEWS_LINE.format(
                stars=stars(review.rating),
                name=esc(_public_name(review.client_name), limit=60),
                text=comment,
            )
        )
    return "\n\n".join(parts)


def reviews_list_text(reviews: list[Review]) -> str:
    """Список отзывов в панели мастера: статус и ссылка на карточку кнопкой."""
    if not reviews:
        return texts.MASTER_REVIEWS_EMPTY
    lines = [texts.MASTER_REVIEWS_HEADER, ""]
    for index, review in enumerate(reviews, start=1):
        lines.append(
            texts.MASTER_REVIEWS_LINE.format(
                index=index,
                stars=stars(review.rating),
                name=esc(review.client_name or texts.CLIENT_NO_NAME, limit=60),
                status=(
                    texts.REVIEW_STATUS_PUBLISHED
                    if review.approved
                    else texts.REVIEW_STATUS_PENDING
                ),
            )
        )
    return "\n".join(lines)


def master_card(booking: Booking, tz: ZoneInfo, title: str | None = None) -> str:
    username = f"@{booking.username}" if booking.username else texts.EMPTY_VALUE
    comment = booking.comment or texts.MASTER_NO_COMMENT
    body = texts.BOOKED_MASTER.format(
        name=booking.client_name or texts.CLIENT_NO_NAME,
        phone=booking.client_phone or texts.EMPTY_VALUE,
        service=booking.service_title,
        when=fmt_when(booking.starts_at, booking.duration_min, tz),
        price=money(booking.price_cents),
        payment=payment_label(booking.payment_method),
        comment=f"{username} · {comment}",
    )
    if booking.status == "pending":
        body += f"\n\n{texts.MASTER_WAITING}"
    body += deposit_block(booking)
    return f"<b>{title}</b>\n\n{body}" if title else body


def deposit_block(booking: Booking) -> str:
    """Строка про предоплату в карточке мастера."""
    if not booking.deposit_cents:
        return ""
    amount = money(booking.deposit_cents)
    if booking.deposit_penalty:
        return texts.MASTER_DEPOSIT_PENALTY.format(amount=amount)
    if booking.deposit_refund_pending:
        if booking.deposit_refund_awaiting_proof:
            return texts.MASTER_DEPOSIT_REFUND_NEED_PROOF.format(amount=amount)
        return texts.MASTER_DEPOSIT_REFUND_NEEDED.format(amount=amount)
    if booking.deposit_status == "refunded":
        note = (
            texts.MASTER_DEPOSIT_REFUND_CONFIRMED
            if booking.deposit_refund_confirmed
            else ""
        )
        return texts.MASTER_DEPOSIT_REFUNDED.format(amount=amount) + note
    if booking.deposit_status == "awaiting":
        return texts.MASTER_DEPOSIT_AWAITING.format(amount=amount)
    if booking.deposit_status == "paid":
        rest = max(0, booking.price_cents - booking.deposit_cents)
        return texts.MASTER_DEPOSIT_PAID.format(amount=amount, rest=money(rest))
    return ""


def payment_label(method: str | None) -> str:
    return texts.PAYMENT_LABELS.get(method or "cash", texts.PAYMENT_LABELS["cash"])


def move_request_card(
    booking: Booking, new_start: int, tz: ZoneInfo, title: str | None = None
) -> str:
    """Карточка запроса на перенос: было → просит."""
    body = texts.MOVE_REQUEST_CARD.format(
        name=booking.client_name or texts.CLIENT_NO_NAME,
        phone=booking.client_phone or texts.EMPTY_VALUE,
        service=booking.service_title,
        old=fmt_when(booking.starts_at, booking.duration_min, tz),
        new=fmt_when(new_start, booking.duration_min, tz),
    )
    return f"<b>{title}</b>\n\n{body}" if title else body


def _client_field(value: str | None, limit: int = 300) -> str:
    return esc(value, limit=limit) or texts.EMPTY_VALUE


def client_contact_text(client: Client, tz: ZoneInfo, spent_cents: int = 0) -> str:
    """Карточка клиента: контакты для связи плюс история из старой карточки."""
    return texts.CLIENTS_CARD.format(
        name=client.name or texts.CLIENT_NO_NAME,
        phone=client.phone or texts.EMPTY_VALUE,
        telegram=(
            f"@{client.username}" if client.username else texts.CLIENTS_CARD_NO_TG
        ),
        visits=client.visits_count,
        noshow=client.no_show_count,
        spent=money(spent_cents),
        last=fmt_ts(client.last_visit_at, tz) if client.last_visit_at else texts.EMPTY_VALUE,
        skin=_client_field(client.skin_type),
        contra=_client_field(client.contraindications),
        tags=_client_field(client.preferred_tags),
        notes=_client_field(client.notes, limit=500),
    )


def client_notes_text(client: Client) -> str:
    """Экран редактирования заметок: те же поля, но с кнопками."""
    return texts.CLIENT_NOTES_HUB.format(
        name=esc(client.name or texts.CLIENT_NO_NAME, limit=60),
        skin=_client_field(client.skin_type),
        contra=_client_field(client.contraindications),
        tags=_client_field(client.preferred_tags),
        notes=_client_field(client.notes, limit=500),
    )


def clients_list_text(clients: list[Client], *, offset: int, page_size: int, total: int) -> str:
    """Список клиентов с телефонами и ссылками на Telegram, постранично."""
    if not clients:
        return texts.CLIENTS_LIST_EMPTY

    parts = [texts.CLIENTS_LIST_HEADER, ""]
    for index, client in enumerate(clients, start=offset + 1):
        telegram = (
            texts.CLIENTS_LIST_TELEGRAM.format(telegram=f"@{client.username}")
            if client.username
            else ""
        )
        parts.append(
            texts.CLIENTS_LIST_LINE.format(
                index=index,
                name=client.name or texts.CLIENT_NO_NAME,
                phone=client.phone or texts.CLIENTS_LIST_NO_PHONE,
                telegram=telegram,
            )
        )

    pages = max(1, (total + page_size - 1) // page_size)
    page = offset // page_size + 1
    parts.append(texts.CLIENTS_PAGE_INFO.format(page=page, pages=pages, total=total))
    return "\n".join(parts)
