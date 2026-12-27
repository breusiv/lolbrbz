from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from .services.slots import Interval, Window
from .timeutil import now_ts

CONSENT_PERSONAL = "personal_data"
CONSENT_MARKETING = "marketing"
CONSENT_PHOTO = "photo"

ACTIVE_STATUSES = ("pending", "confirmed")


class Conn(Protocol):
    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int: ...
    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Any: ...
    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[Any]: ...


@dataclass(frozen=True)
class Service:
    id: int
    code: str
    title: str
    description: str | None
    duration_min: int
    buffer_min: int
    price_cents: int
    deposit_cents: int

    @property
    def price_label(self) -> str:
        from .timeutil import money

        return money(self.price_cents)


@dataclass(frozen=True)
class Client:
    id: int
    user_id: int
    tg_id: int
    username: str | None
    name: str
    phone: str | None
    skin_type: str | None
    contraindications: str | None
    preferred_tags: str | None
    notes: str | None
    visits_count: int
    no_show_count: int
    last_visit_at: int | None


@dataclass(frozen=True)
class Booking:
    id: int
    client_id: int
    service_id: int
    starts_at: int
    ends_at: int
    status: str
    price_cents: int
    comment: str | None
    service_title: str
    duration_min: int
    buffer_min: int
    client_name: str
    client_phone: str | None
    tg_id: int
    username: str | None
    payment_method: str = "cash"
    deposit_cents: int = 0
    deposit_status: str = "none"
    deposit_penalty: int = 0
    deposit_refund_pending: int = 0
    deposit_refund_awaiting_proof: int = 0
    deposit_refund_confirmed: int = 0
    rescheduled_from: int | None = None
    cancel_reason: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


@dataclass(frozen=True)
class Review:
    id: int
    booking_id: int
    client_id: int
    rating: int
    text: str | None
    approved: int
    created_at: int
    client_name: str
    service_title: str
    starts_at: int
    duration_min: int
    tg_id: int
    username: str | None


def _service(row: Any) -> Service:
    return Service(
        id=row["id"],
        code=row["code"],
        title=row["title"],
        description=row["description"],
        duration_min=row["duration_min"],
        buffer_min=row["buffer_min"],
        price_cents=row["price_cents"],
        deposit_cents=row["deposit_cents"],
    )


def _flag(row: Any, name: str) -> int:
    """0/1 из необязательной колонки: старые базы могут её ещё не знать."""
    keys = row.keys()
    return int(row[name]) if name in keys and row[name] else 0


def _booking(row: Any) -> Booking:
    return Booking(
        id=row["id"],
        client_id=row["client_id"],
        service_id=row["service_id"],
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        status=row["status"],
        price_cents=row["price_cents"],
        comment=row["comment"],
        service_title=row["service_title"],
        duration_min=row["duration_min"],
        buffer_min=row["buffer_min"],
        client_name=row["client_name"] or "",
        client_phone=row["client_phone"],
        tg_id=row["tg_id"],
        username=row["username"],
        payment_method=row["payment_method"] if "payment_method" in row.keys() else "cash",
        deposit_cents=row["deposit_cents"] or 0,
        deposit_status=row["deposit_status"] or "none",
        deposit_penalty=(
            row["deposit_penalty"] if "deposit_penalty" in row.keys() else 0
        )
        or 0,
        deposit_refund_pending=_flag(row, "deposit_refund_pending"),
        deposit_refund_awaiting_proof=_flag(row, "deposit_refund_awaiting_proof"),
        deposit_refund_confirmed=_flag(row, "deposit_refund_confirmed"),
        rescheduled_from=row["rescheduled_from"],
        cancel_reason=row["cancel_reason"],
    )


_BOOKING_SELECT = """
    SELECT b.*, s.title AS service_title, s.duration_min, s.buffer_min,
           c.name AS client_name, c.phone AS client_phone,
           u.tg_id AS tg_id, u.username AS username
      FROM bookings b
      JOIN services s ON s.id = b.service_id
      JOIN clients  c ON c.id = b.client_id
      JOIN users    u ON u.id = c.user_id
"""

_REVIEW_SELECT = """
    SELECT r.*, c.name AS client_name, s.title AS service_title,
           s.duration_min, b.starts_at, u.tg_id AS tg_id, u.username AS username
      FROM reviews r
      JOIN clients  c ON c.id = r.client_id
      JOIN users    u ON u.id = c.user_id
      JOIN bookings b ON b.id = r.booking_id
      JOIN services s ON s.id = b.service_id
"""


def _review(row: Any) -> Review:
    return Review(
        id=row["id"],
        booking_id=row["booking_id"],
        client_id=row["client_id"],
        rating=row["rating"],
        text=row["text"],
        approved=row["approved"],
        created_at=row["created_at"],
        client_name=row["client_name"] or "",
        service_title=row["service_title"],
        starts_at=row["starts_at"],
        duration_min=row["duration_min"],
        tg_id=row["tg_id"],
        username=row["username"],
    )


# ---------------- настройки ----------------

async def get_setting(conn: Conn, key: str, default: str | None = None) -> str | None:
    row = await conn.fetchone("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


async def get_setting_int(conn: Conn, key: str, default: int) -> int:
    raw = await get_setting(conn, key)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


async def get_setting_bool(conn: Conn, key: str, default: bool) -> bool:
    raw = await get_setting(conn, key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


async def all_settings(conn: Conn) -> dict[str, str]:
    rows = await conn.fetchall("SELECT key, value FROM settings")
    return {row["key"]: row["value"] for row in rows}


async def set_setting(conn: Conn, key: str, value: Any) -> None:
    await conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


# ---------------- пользователи и клиенты ----------------

async def upsert_user(conn: Conn, tg_id: int, username: str | None, first_name: str | None) -> int:
    await conn.execute(
        """INSERT INTO users(tg_id, username, first_name, created_at)
                VALUES(?, ?, ?, ?)
           ON CONFLICT(tg_id) DO UPDATE SET username = excluded.username,
                                            first_name = excluded.first_name""",
        (tg_id, username, first_name, now_ts()),
    )
    return int(await _scalar(conn, "SELECT id FROM users WHERE tg_id = ?", (tg_id,)))


async def _scalar(conn: Conn, sql: str, params: Sequence[Any] = ()) -> Any:
    row = await conn.fetchone(sql, params)
    return row[0] if row else None


async def get_user_id(conn: Conn, tg_id: int) -> int | None:
    return await _scalar(conn, "SELECT id FROM users WHERE tg_id = ?", (tg_id,))


def _client(row: Any) -> Client:
    return Client(
        id=row["id"],
        user_id=row["user_id"],
        tg_id=row["tg_id"],
        username=row["username"],
        name=row["name"] or "",
        phone=row["phone"],
        skin_type=row["skin_type"],
        contraindications=row["contraindications"],
        preferred_tags=row["preferred_tags"],
        notes=row["notes"],
        visits_count=row["visits_count"],
        no_show_count=row["no_show_count"],
        last_visit_at=row["last_visit_at"],
    )


async def get_client_by_tg(conn: Conn, tg_id: int) -> Client | None:
    row = await conn.fetchone(
        """SELECT c.*, u.tg_id AS tg_id, u.username AS username
             FROM clients c JOIN users u ON u.id = c.user_id
            WHERE u.tg_id = ?""",
        (tg_id,),
    )
    return _client(row) if row else None


async def get_client(conn: Conn, client_id: int) -> Client | None:
    row = await conn.fetchone(
        """SELECT c.*, u.tg_id AS tg_id, u.username AS username
             FROM clients c JOIN users u ON u.id = c.user_id
            WHERE c.id = ?""",
        (client_id,),
    )
    return _client(row) if row else None


async def client_spent(conn: Conn, client_id: int) -> int:
    return int(
        await _scalar(conn, "SELECT COALESCE(SUM(amount_cents), 0) FROM visits WHERE client_id = ?", (client_id,))
        or 0
    )


async def count_clients(conn: Conn) -> int:
    return int(await _scalar(conn, "SELECT COUNT(*) FROM clients") or 0)


async def list_clients_page(conn: Conn, *, offset: int, limit: int) -> list[Client]:
    """Страница списка клиентов для владельца: сначала недавние, потом остальные."""
    rows = await conn.fetchall(
        """SELECT c.*, u.tg_id AS tg_id, u.username AS username
             FROM clients c JOIN users u ON u.id = c.user_id
            ORDER BY COALESCE(c.last_visit_at, 0) DESC, c.id DESC
            LIMIT ? OFFSET ?""",
        (limit, offset),
    )
    return [_client(row) for row in rows]


async def client_stats(conn: Conn, client_id: int) -> dict[str, Any]:
    """Статистика клиента: всего записей, визитов, когда был последний, сколько оставил."""
    row = await conn.fetchone(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END), 0) AS visits,
                  MAX(CASE WHEN status = 'done' THEN starts_at END) AS last_visit_at,
                  COALESCE(SUM(CASE WHEN status = 'done' THEN price_cents ELSE 0 END), 0) AS spent_cents
             FROM bookings WHERE client_id = ?""",
        (client_id,),
    )
    if row is None:
        return {"total": 0, "visits": 0, "last_visit_at": None, "spent_cents": 0}
    return {
        "total": int(row["total"] or 0),
        "visits": int(row["visits"] or 0),
        "last_visit_at": row["last_visit_at"],
        "spent_cents": int(row["spent_cents"] or 0),
    }


async def top_clients(conn: Conn, limit: int = 10) -> list[Any]:
    """Топ клиентов по числу визитов — для панели владельца."""
    return list(
        await conn.fetchall(
            """SELECT c.id AS client_id, c.name, c.visits_count, c.no_show_count,
                      c.last_visit_at, u.tg_id,
                      COALESCE(SUM(CASE WHEN b.status = 'done' THEN b.price_cents ELSE 0 END), 0)
                          AS spent_cents
                 FROM clients c
                 JOIN users u ON u.id = c.user_id
                 LEFT JOIN bookings b ON b.client_id = c.id
                WHERE c.visits_count > 0
                GROUP BY c.id
                ORDER BY c.visits_count DESC, c.last_visit_at DESC
                LIMIT ?""",
            (limit,),
        )
    )


async def upsert_client(
    conn: Conn,
    *,
    tg_id: int,
    username: str | None,
    first_name: str | None,
    name: str,
    phone: str | None,
) -> int:
    """Клиент по telegram_id: нашли — перезаписываем имя и телефон, нет — заводим.

    Имя и телефон всегда приходят из сценария записи, поэтому клиент может сам
    поправить устаревшие данные, просто записавшись заново.
    """
    user_id = await upsert_user(conn, tg_id, username, first_name)
    row = await conn.fetchone("SELECT id FROM clients WHERE user_id = ?", (user_id,))
    if row is None:
        return await create_client(conn, user_id, name, phone)
    client_id = int(row["id"])
    await update_client(conn, client_id, name=name, phone=phone)
    return client_id


async def create_client(conn: Conn, user_id: int, name: str, phone: str | None) -> int:
    ts = now_ts()
    return int(
        await conn.execute(
            """INSERT INTO clients(user_id, name, phone, created_at, updated_at)
                    VALUES(?, ?, ?, ?, ?)""",
            (user_id, name, phone, ts, ts),
        )
    )


CLIENT_UPDATABLE = {"name", "phone", "skin_type", "contraindications", "preferred_tags", "source", "notes"}


async def update_client(conn: Conn, client_id: int, **fields: Any) -> None:
    clean = {key: value for key, value in fields.items() if key in CLIENT_UPDATABLE}
    if not clean:
        return
    assignments = ", ".join(f"{key} = ?" for key in clean)
    await conn.execute(
        f"UPDATE clients SET {assignments}, updated_at = ? WHERE id = ?",
        (*clean.values(), now_ts(), client_id),
    )


async def register_visit(conn: Conn, client_id: int, when: int) -> None:
    await conn.execute(
        """UPDATE clients SET visits_count = visits_count + 1,
                              last_visit_at = ?,
                              first_visit_at = COALESCE(first_visit_at, ?),
                              updated_at = ?
            WHERE id = ?""",
        (when, when, now_ts(), client_id),
    )


async def register_no_show(conn: Conn, client_id: int) -> None:
    await conn.execute(
        "UPDATE clients SET no_show_count = no_show_count + 1, updated_at = ? WHERE id = ?",
        (now_ts(), client_id),
    )


# ---------------- согласия ----------------

async def add_consent(conn: Conn, user_id: int, kind: str, version: str) -> None:
    await conn.execute(
        """INSERT OR IGNORE INTO consents(user_id, kind, version, accepted_at)
                VALUES(?, ?, ?, ?)""",
        (user_id, kind, version, now_ts()),
    )


async def has_consent(conn: Conn, user_id: int, kind: str, version: str) -> bool:
    row = await conn.fetchone(
        "SELECT 1 FROM consents WHERE user_id = ? AND kind = ? AND version = ? AND revoked_at IS NULL",
        (user_id, kind, version),
    )
    return row is not None


async def revoke_consent(conn: Conn, user_id: int, kind: str) -> None:
    await conn.execute(
        "UPDATE consents SET revoked_at = ? WHERE user_id = ? AND kind = ? AND revoked_at IS NULL",
        (now_ts(), user_id, kind),
    )


async def list_marketing_subscribers(conn: Conn, version: str) -> list[int]:
    """Telegram ID тех, кто подписан на новости и не заблокировал бота.

    Берём только действующее согласие текущей версии: при смене текста согласия
    старое перестаёт считаться действительным (см. schema.sql).
    """
    rows = await conn.fetchall(
        """SELECT u.tg_id
             FROM users u
             JOIN consents c ON c.user_id = u.id
            WHERE c.kind = ? AND c.version = ? AND c.revoked_at IS NULL
              AND u.is_blocked = 0
            ORDER BY u.tg_id""",
        (CONSENT_MARKETING, version),
    )
    return [int(row["tg_id"]) for row in rows]


# ---------------- мастера ----------------

async def list_masters(conn: Conn) -> list[Any]:
    return list(await conn.fetchall("SELECT * FROM masters ORDER BY added_at, tg_id"))


async def list_master_ids(conn: Conn) -> list[int]:
    rows = await conn.fetchall("SELECT tg_id FROM masters ORDER BY added_at, tg_id")
    return [int(row["tg_id"]) for row in rows]


async def add_master(conn: Conn, tg_id: int, *, title: str | None = None, added_by: int | None = None) -> None:
    await conn.execute(
        """INSERT INTO masters(tg_id, title, added_by, added_at) VALUES(?, ?, ?, ?)
           ON CONFLICT(tg_id) DO UPDATE SET title = coalesce(excluded.title, masters.title)""",
        (tg_id, title, added_by, now_ts()),
    )


async def get_master(conn: Conn, tg_id: int) -> Any:
    return await conn.fetchone("SELECT * FROM masters WHERE tg_id = ?", (tg_id,))


async def set_master_title(conn: Conn, tg_id: int, title: str) -> None:
    await conn.execute("UPDATE masters SET title = ? WHERE tg_id = ?", (title, tg_id))


async def remove_master(conn: Conn, tg_id: int) -> None:
    await conn.execute("DELETE FROM masters WHERE tg_id = ?", (tg_id,))


async def block_master(conn: Conn, tg_id: int, *, blocked_by: int | None = None) -> None:
    """Убирает мастера из .env, не трогая файл: идемпотентно и обратимо."""
    await conn.execute(
        """INSERT INTO master_blocks(tg_id, blocked_by, blocked_at) VALUES(?, ?, ?)
           ON CONFLICT(tg_id) DO NOTHING""",
        (tg_id, blocked_by, now_ts()),
    )


async def unblock_master(conn: Conn, tg_id: int) -> None:
    await conn.execute("DELETE FROM master_blocks WHERE tg_id = ?", (tg_id,))


async def list_blocked_ids(conn: Conn) -> list[int]:
    rows = await conn.fetchall("SELECT tg_id FROM master_blocks ORDER BY blocked_at")
    return [int(row["tg_id"]) for row in rows]


# ---------------- услуги и расписание ----------------

async def list_services(conn: Conn, active_only: bool = True) -> list[Service]:
    sql = "SELECT * FROM services"
    if active_only:
        sql += " WHERE is_active = 1"
    sql += " ORDER BY sort_order, id"
    return [_service(row) for row in await conn.fetchall(sql)]


async def get_service(conn: Conn, service_id: int) -> Service | None:
    row = await conn.fetchone("SELECT * FROM services WHERE id = ?", (service_id,))
    return _service(row) if row else None


async def list_windows(conn: Conn) -> dict[int, list[Window]]:
    rows = await conn.fetchall(
        """SELECT weekday, start_min, end_min FROM working_hours
            WHERE is_active = 1 ORDER BY weekday, start_min"""
    )
    result: dict[int, list[Window]] = {}
    for row in rows:
        result.setdefault(row["weekday"], []).append(Window(row["start_min"], row["end_min"]))
    return result


async def busy_intervals(conn: Conn, start_ts: int, end_ts: int) -> list[Interval]:
    rows = await conn.fetchall(
        """SELECT starts_at, ends_at FROM bookings
            WHERE status IN ('pending', 'confirmed') AND starts_at < ? AND ends_at > ?
           UNION ALL
           SELECT starts_at, ends_at FROM time_off
            WHERE starts_at < ? AND ends_at > ?""",
        (end_ts, start_ts, end_ts, start_ts),
    )
    return [Interval(row["starts_at"], row["ends_at"]) for row in rows]


async def set_working_hours(conn: Conn, weekday: int, windows: list[Window]) -> None:
    await conn.execute("DELETE FROM working_hours WHERE weekday = ?", (weekday,))
    for window in windows:
        await conn.execute(
            "INSERT INTO working_hours(weekday, start_min, end_min) VALUES(?, ?, ?)",
            (weekday, window.start_min, window.end_min),
        )


# ---------------- брони ----------------

async def get_booking(conn: Conn, booking_id: int) -> Booking | None:
    row = await conn.fetchone(_BOOKING_SELECT + " WHERE b.id = ?", (booking_id,))
    return _booking(row) if row else None


async def get_booking_for_client(conn: Conn, booking_id: int, tg_id: int) -> Booking | None:
    row = await conn.fetchone(_BOOKING_SELECT + " WHERE b.id = ? AND u.tg_id = ?", (booking_id, tg_id))
    return _booking(row) if row else None


async def client_bookings(conn: Conn, client_id: int, limit: int = 20) -> list[Booking]:
    rows = await conn.fetchall(
        _BOOKING_SELECT + " WHERE b.client_id = ? ORDER BY b.starts_at DESC LIMIT ?",
        (client_id, limit),
    )
    return [_booking(row) for row in rows]


async def client_future_bookings(conn: Conn, client_id: int, from_ts: int) -> list[Booking]:
    rows = await conn.fetchall(
        _BOOKING_SELECT
        + """ WHERE b.client_id = ? AND b.starts_at >= ? AND b.status IN ('pending', 'confirmed')
              ORDER BY b.starts_at""",
        (client_id, from_ts),
    )
    return [_booking(row) for row in rows]


async def bookings_between(conn: Conn, start_ts: int, end_ts: int) -> list[Booking]:
    rows = await conn.fetchall(
        _BOOKING_SELECT + " WHERE b.starts_at >= ? AND b.starts_at < ? ORDER BY b.starts_at",
        (start_ts, end_ts),
    )
    return [_booking(row) for row in rows]


async def active_booking_by_start(conn: Conn, starts_at: int) -> Booking | None:
    row = await conn.fetchone(
        _BOOKING_SELECT + " WHERE b.starts_at = ? AND b.status IN ('pending', 'confirmed')",
        (starts_at,),
    )
    return _booking(row) if row else None


async def create_booking_row(
    conn: Conn,
    *,
    client_id: int,
    service_id: int,
    starts_at: int,
    ends_at: int,
    status: str,
    price_cents: int,
    comment: str | None,
    payment_method: str = "cash",
    deposit_cents: int = 0,
    deposit_status: str = "none",
    rescheduled_from: int | None = None,
) -> int:
    ts = now_ts()
    return int(
        await conn.execute(
            """INSERT INTO bookings(client_id, service_id, starts_at, ends_at, status,
                                    price_cents, payment_method, deposit_cents, deposit_status,
                                    comment, rescheduled_from, created_at, updated_at, confirmed_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                client_id,
                service_id,
                starts_at,
                ends_at,
                status,
                price_cents,
                payment_method,
                deposit_cents,
                deposit_status,
                comment,
                rescheduled_from,
                ts,
                ts,
                ts if status == "confirmed" else None,
            ),
        )
    )


async def update_booking_time(conn: Conn, booking_id: int, starts_at: int, ends_at: int) -> None:
    """Перенос, подтверждённый мастером: время меняется у той же записи."""
    await conn.execute(
        "UPDATE bookings SET starts_at = ?, ends_at = ?, updated_at = ? WHERE id = ?",
        (starts_at, ends_at, now_ts(), booking_id),
    )


async def has_conflict(conn: Conn, *, booking_id: int, starts_at: int, ends_at: int) -> bool:
    """Занят ли слот другой активной записью или перерывом (свою запись не считаем)."""
    row = await conn.fetchone(
        """SELECT 1 FROM bookings
            WHERE status IN ('pending', 'confirmed') AND id != ?
              AND starts_at < ? AND ends_at > ?
           UNION ALL
           SELECT 1 FROM time_off WHERE starts_at < ? AND ends_at > ?
           LIMIT 1""",
        (booking_id, ends_at, starts_at, ends_at, starts_at),
    )
    return row is not None


async def set_deposit(
    conn: Conn,
    booking_id: int,
    *,
    status: str | None = None,
    penalty: int | None = None,
    refund_pending: int | None = None,
    awaiting_proof: int | None = None,
    refund_confirmed: int | None = None,
) -> None:
    """Меняет состояние предоплаты: подтверждена, возвращена, удержана как штраф."""
    fields: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("deposit_status", status),
        ("deposit_penalty", penalty),
        ("deposit_refund_pending", refund_pending),
        ("deposit_refund_awaiting_proof", awaiting_proof),
        ("deposit_refund_confirmed", refund_confirmed),
    ):
        if value is not None:
            fields.append(f"{column} = ?")
            params.append(value)
    if not fields:
        return
    fields.append("updated_at = ?")
    params.extend([now_ts(), booking_id])
    await conn.execute(f"UPDATE bookings SET {', '.join(fields)} WHERE id = ?", tuple(params))


async def latest_awaiting_deposit(conn: Conn, client_id: int) -> Any:
    """Активная запись клиента, где предоплата ждёт подтверждения (для скринов перевода)."""
    return await conn.fetchone(
        """SELECT b.* FROM bookings b
            WHERE b.client_id = ? AND b.deposit_status = 'awaiting'
              AND b.status IN ('pending', 'confirmed')
            ORDER BY b.starts_at DESC LIMIT 1""",
        (client_id,),
    )


async def latest_refund_awaiting_proof(conn: Conn) -> Any:
    """Запись, по которой мастер нажал «Я вернул» и бот ждёт чек."""
    return await conn.fetchone(
        """SELECT id FROM bookings
            WHERE deposit_refund_awaiting_proof = 1 AND deposit_status != 'refunded'
            ORDER BY updated_at DESC, id DESC LIMIT 1"""
    )


# ---------------- запросы на перенос ----------------

async def create_move_request(
    conn: Conn, *, booking_id: int, new_starts_at: int, new_ends_at: int
) -> int:
    """Новый запрос отменяет предыдущий незакрытый по этой же записи."""
    await conn.execute(
        "UPDATE move_requests SET status = 'cancelled', decided_at = ? WHERE booking_id = ? AND status = 'pending'",
        (now_ts(), booking_id),
    )
    return int(
        await conn.execute(
            """INSERT INTO move_requests(booking_id, new_starts_at, new_ends_at, created_at)
                    VALUES(?, ?, ?, ?)""",
            (booking_id, new_starts_at, new_ends_at, now_ts()),
        )
    )


async def get_move_request(conn: Conn, request_id: int) -> Any:
    return await conn.fetchone("SELECT * FROM move_requests WHERE id = ?", (request_id,))


async def pending_move_for_booking(conn: Conn, booking_id: int) -> Any:
    return await conn.fetchone(
        "SELECT * FROM move_requests WHERE booking_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
        (booking_id,),
    )


async def set_move_request_status(
    conn: Conn, request_id: int, status: str, *, decided_by: int | None = None
) -> None:
    await conn.execute(
        "UPDATE move_requests SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
        (status, now_ts(), decided_by, request_id),
    )


async def set_booking_status(
    conn: Conn,
    booking_id: int,
    status: str,
    *,
    cancelled_at: int | None = None,
    cancel_reason: str | None = None,
    confirmed_at: int | None = None,
) -> None:
    await conn.execute(
        """UPDATE bookings SET status = ?, updated_at = ?,
                              cancelled_at = COALESCE(?, cancelled_at),
                              cancel_reason = COALESCE(?, cancel_reason),
                              confirmed_at = COALESCE(?, confirmed_at)
            WHERE id = ?""",
        (status, now_ts(), cancelled_at, cancel_reason, confirmed_at, booking_id),
    )


async def save_visit(
    conn: Conn, booking_id: int, client_id: int, completed_at: int, amount_cents: int
) -> None:
    await conn.execute(
        """INSERT OR IGNORE INTO visits(booking_id, client_id, completed_at, amount_cents)
                VALUES(?, ?, ?, ?)""",
        (booking_id, client_id, completed_at, amount_cents),
    )


async def get_visit(conn: Conn, booking_id: int) -> Any:
    return await conn.fetchone("SELECT * FROM visits WHERE booking_id = ?", (booking_id,))


async def set_visit_photo(conn: Conn, booking_id: int, kind: str, file_id: str) -> None:
    """kind: 'before' или 'after'. Колонку выбираем по белому списку, не из ввода."""
    column = "photo_before" if kind == "before" else "photo_after"
    await conn.execute(f"UPDATE visits SET {column} = ? WHERE booking_id = ?", (file_id, booking_id))


async def set_visit_public(conn: Conn, booking_id: int, public: bool) -> None:
    await conn.execute(
        "UPDATE visits SET photos_public = ? WHERE booking_id = ?",
        (1 if public else 0, booking_id),
    )


async def list_public_works(
    conn: Conn, limit: int = 10, *, service_id: int | None = None
) -> list[Any]:
    """Работы для гостей: только визиты с фото и отметкой «можно показывать»."""
    sql = """SELECT v.*, b.starts_at, s.title AS service_title
               FROM visits v
               JOIN bookings b ON b.id = v.booking_id
               JOIN services s ON s.id = b.service_id
              WHERE v.photos_public = 1
                AND (v.photo_before IS NOT NULL OR v.photo_after IS NOT NULL)"""
    params: list[Any] = []
    if service_id is not None:
        sql += " AND s.id = ?"
        params.append(service_id)
    sql += " ORDER BY v.completed_at DESC, v.id DESC LIMIT ?"
    params.append(limit)
    return list(await conn.fetchall(sql, tuple(params)))


async def count_public_works(conn: Conn, *, service_id: int) -> int:
    return int(
        await _scalar(
            conn,
            """SELECT COUNT(*)
                 FROM visits v
                 JOIN bookings b ON b.id = v.booking_id
                WHERE v.photos_public = 1
                  AND (v.photo_before IS NOT NULL OR v.photo_after IS NOT NULL)
                  AND b.service_id = ?""",
            (service_id,),
        )
        or 0
    )


async def list_public_work_albums(conn: Conn, limit: int = 20) -> list[Any]:
    """Альбомы портфолио: сколько опубликованных работ у каждой услуги."""
    return list(
        await conn.fetchall(
            """SELECT s.id AS service_id, s.title AS service_title,
                      COUNT(*) AS works_count, MAX(v.completed_at) AS last_at
                 FROM visits v
                 JOIN bookings b ON b.id = v.booking_id
                 JOIN services s ON s.id = b.service_id
                WHERE v.photos_public = 1
                  AND (v.photo_before IS NOT NULL OR v.photo_after IS NOT NULL)
                GROUP BY s.id, s.title
                ORDER BY last_at DESC, s.id
                LIMIT ?""",
            (limit,),
        )
    )


# ---------------- отзывы ----------------

async def create_review(
    conn: Conn, *, booking_id: int, client_id: int, rating: int
) -> int:
    return int(
        await conn.execute(
            """INSERT INTO reviews(booking_id, client_id, rating, created_at)
                    VALUES(?, ?, ?, ?)""",
            (booking_id, client_id, rating, now_ts()),
        )
    )


async def get_review(conn: Conn, review_id: int) -> Review | None:
    row = await conn.fetchone(_REVIEW_SELECT + " WHERE r.id = ?", (review_id,))
    return _review(row) if row else None


async def get_review_by_booking(conn: Conn, booking_id: int) -> Review | None:
    row = await conn.fetchone(_REVIEW_SELECT + " WHERE r.booking_id = ?", (booking_id,))
    return _review(row) if row else None


async def set_review_text(conn: Conn, review_id: int, text: str | None) -> None:
    await conn.execute("UPDATE reviews SET text = ? WHERE id = ?", (text, review_id))


async def set_review_approved(conn: Conn, review_id: int, approved: bool) -> None:
    await conn.execute(
        "UPDATE reviews SET approved = ? WHERE id = ?", (1 if approved else 0, review_id)
    )


async def list_reviews(
    conn: Conn, *, approved_only: bool = False, limit: int = 20
) -> list[Review]:
    where = " WHERE r.approved = 1" if approved_only else ""
    rows = await conn.fetchall(
        _REVIEW_SELECT + where + " ORDER BY r.created_at DESC, r.id DESC LIMIT ?",
        (limit,),
    )
    return [_review(row) for row in rows]


# ---------------- платежи ----------------

async def create_payment(
    conn: Conn,
    *,
    booking_id: int,
    amount_cents: int,
    method: str,
    status: str = "pending",
    note: str | None = None,
) -> int:
    return int(
        await conn.execute(
            """INSERT INTO payments(booking_id, amount_cents, method, status, note, created_at)
                    VALUES(?, ?, ?, ?, ?, ?)""",
            (booking_id, amount_cents, method, status, note, now_ts()),
        )
    )


async def get_payment(conn: Conn, payment_id: int) -> Any:
    return await conn.fetchone("SELECT * FROM payments WHERE id = ?", (payment_id,))


async def set_payment_status(
    conn: Conn,
    payment_id: int,
    status: str,
    *,
    paid_at: int | None = None,
    note: str | None = None,
) -> None:
    fields = ["status = ?"]
    params: list[Any] = [status]
    if paid_at is not None:
        fields.append("paid_at = ?")
        params.append(paid_at)
    if note is not None:
        fields.append("note = ?")
        params.append(note)
    params.append(payment_id)
    await conn.execute(f"UPDATE payments SET {', '.join(fields)} WHERE id = ?", tuple(params))


async def cancel_pending_payments(conn: Conn, booking_id: int, *, keep_id: int) -> None:
    """После успешной оплаты закрываем другие незавершённые счета по этой записи."""
    await conn.execute(
        """UPDATE payments SET status = 'failed'
            WHERE booking_id = ? AND status = 'pending' AND id != ?""",
        (booking_id, keep_id),
    )


# ---------------- напоминания ----------------

async def plan_reminders(conn: Conn, booking_id: int, starts_at: int, kinds: dict[str, int]) -> None:
    """kinds: {'d1': fire_at, 'h2': fire_at}.

    Если напоминание уже есть (например, после переноса), обновляем время и снимаем
    отметку об отмене — иначе UNIQUE не даст создать его заново.
    """
    for kind, fire_at in kinds.items():
        await conn.execute(
            """INSERT INTO reminders(booking_id, kind, fire_at) VALUES(?, ?, ?)
               ON CONFLICT(booking_id, kind) DO UPDATE SET
                   fire_at = excluded.fire_at,
                   cancelled = 0,
                   sent_at = NULL""",
            (booking_id, kind, fire_at),
        )


async def cancel_reminders(conn: Conn, booking_id: int) -> None:
    await conn.execute(
        "UPDATE reminders SET cancelled = 1 WHERE booking_id = ? AND sent_at IS NULL",
        (booking_id,),
    )


async def due_reminders(conn: Conn, now: int) -> list[Any]:
    """Созревшие напоминания: обычные — для активных, repeat — для состоявшихся."""
    return await conn.fetchall(
        """SELECT r.*, b.starts_at, b.status AS booking_status
             FROM reminders r JOIN bookings b ON b.id = r.booking_id
            WHERE r.sent_at IS NULL AND r.cancelled = 0
              AND r.fire_at <= ?
              AND (
                    (r.kind = 'repeat' AND b.status = 'done')
                 OR (r.kind != 'repeat' AND b.status IN ('pending', 'confirmed'))
              )
            ORDER BY r.fire_at""",
        (now,),
    )


async def mark_reminder_sent(conn: Conn, reminder_id: int) -> None:
    await conn.execute("UPDATE reminders SET sent_at = ? WHERE id = ?", (now_ts(), reminder_id))


# ---------------- журнал ----------------

async def log_event(conn: Conn, user_id: int | None, name: str, payload: dict[str, Any] | None = None) -> None:
    await conn.execute(
        "INSERT INTO events(user_id, name, payload, created_at) VALUES(?, ?, ?, ?)",
        (user_id, name, json.dumps(payload, ensure_ascii=False) if payload else None, now_ts()),
    )
