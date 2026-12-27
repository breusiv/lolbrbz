from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import Any

from .config import Config
from .timeutil import money, now_ts, plural

STATUS_LABELS = {
    "pending": "ждут подтверждения",
    "confirmed": "подтверждено",
    "done": "состоялось",
    "no_show": "не пришёл",
    "cancelled_by_client": "отменил клиент",
    "cancelled_by_master": "отменил мастер",
    "expired": "сгорело без ответа",
}

ACTIVE = ("pending", "confirmed")
ATTENDED = ("done",)


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Только чтение: можно смотреть статистику, не останавливая бота."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def collect(conn: sqlite3.Connection, now: int | None = None) -> dict[str, Any]:
    now = now or now_ts()
    week_ago = now - 7 * 86400
    month_ago = now - 30 * 86400

    def scalar(sql: str, params: tuple = ()) -> int:
        row = conn.execute(sql, params).fetchone()
        return int(row[0] or 0) if row else 0

    users_total = scalar("SELECT count(*) FROM users")
    users_new_7 = scalar("SELECT count(*) FROM users WHERE created_at >= ?", (week_ago,))
    users_new_30 = scalar("SELECT count(*) FROM users WHERE created_at >= ?", (month_ago,))

    by_status = {
        row["status"]: int(row["n"])
        for row in conn.execute("SELECT status, count(*) AS n FROM bookings GROUP BY status")
    }
    clients_with_booking = scalar("SELECT count(DISTINCT client_id) FROM bookings")
    attended = sum(by_status.get(status, 0) for status in ATTENDED)
    revenue = scalar("SELECT sum(price_cents) FROM bookings WHERE status = 'done'")
    upcoming = scalar(
        "SELECT count(*) FROM bookings WHERE status IN ('pending', 'confirmed') AND starts_at >= ?",
        (now,),
    )

    return {
        "users_total": users_total,
        "users_new_7": users_new_7,
        "users_new_30": users_new_30,
        "by_status": by_status,
        "clients_with_booking": clients_with_booking,
        "attended": attended,
        "revenue_cents": revenue,
        "upcoming": upcoming,
    }


def format_report(stats: dict[str, Any]) -> str:
    lines = [
        "Статистика бота",
        "",
        f"Люди: всего {stats['users_total']} · новых за 7 дней {stats['users_new_7']} "
        f"· за 30 дней {stats['users_new_30']}",
    ]

    total_users = stats["users_total"]
    with_booking = stats["clients_with_booking"]
    if total_users:
        share = round(with_booking * 100 / total_users)
        lines.append(f"Дошли до записи: {with_booking} из {total_users} ({share}%)")
    else:
        lines.append("Записей пока нет — сначала пригласите людей по ссылке на бота.")

    by_status = stats["by_status"]
    if by_status:
        parts = [
            f"{label} {by_status[status]}"
            for status, label in STATUS_LABELS.items()
            if by_status.get(status)
        ]
        lines.append("Заявки: " + " · ".join(parts))
    else:
        lines.append("Заявки: 0")

    lines.append(
        f"Впереди: {stats['upcoming']} "
        f"{plural(stats['upcoming'], 'активная запись', 'активные записи', 'активных записей')}"
    )
    lines.append(f"Выручка по состоявшимся визитам: {money(stats['revenue_cents'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    cfg = Config.load()
    path = Path(cfg.db_path)
    if not path.exists():
        print(f"База не найдена: {path}\nБот ещё не запускался — статистики нет.")
        return
    conn = _connect_readonly(path)
    try:
        report = format_report(collect(conn))
    finally:
        conn.close()
    print(report)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
