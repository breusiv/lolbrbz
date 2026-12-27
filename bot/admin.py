"""Правка прайса, рабочих часов и настроек без SQL.

    py -m bot.admin                          — что сейчас в базе
    py -m bot.admin price day_makeup 4500    — цена в рублях
    py -m bot.admin duration day_makeup 90   — длительность в минутах
    py -m bot.admin rename day_makeup "Дневной макияж"
    py -m bot.admin add glitter 4500 60 Блёстки на праздник   — новая услуга
    py -m bot.admin hide day_makeup          — убрать из прайса (unhide — вернуть)
    py -m bot.admin hours пн 09:00-18:00     — рабочие часы дня
    py -m bot.admin hours сб 10:00-14:00,15:00-18:00
    py -m bot.admin hours вс -               — выходной
    py -m bot.admin set cancel_hours 24      — настройка
    py -m bot.admin off 2026-12-31 10:00 16:00 отпуск
"""

from __future__ import annotations

import asyncio
import re
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from . import repo
from .config import Config
from .db.session import Database
from .services.slots import Window
from .timeutil import WEEKDAYS, WEEKDAYS_SHORT, local_time_ts, money, now_ts, tz_of

HELP = __doc__

# Настройки, которые можно менять этой командой: ключ -> (тип, что это)
SETTINGS_HELP: dict[str, tuple[str, str]] = {
    "auto_confirm": ("bool", "1 — записывать сразу, 0 — каждая заявка ждёт подтверждения"),
    "cancel_hours": ("int", "за сколько часов до визита клиент ещё может отменить сам"),
    "slot_step_min": ("int", "шаг сетки свободных окон, минуты"),
    "horizon_days": ("int", "на сколько дней вперёд открыта запись"),
    "min_lead_min": ("int", "за сколько минут до визита запись ещё возможна"),
    "pending_ttl_min": ("int", "сколько минут заявка ждёт подтверждения, потом снимается"),
    "max_bookings_day": ("int", "лимит записей в день, 0 — без лимита"),
    "repeat_weeks": ("int", "через сколько недель после визита предложить записаться снова, 0 — не напоминать"),
}

# Эти настройки фоновый цикл напоминаний читает один раз при старте.
RESTART_HINT = ("cancel_hours", "pending_ttl_min", "horizon_days")

WEEKDAY_ALIASES = {
    "пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6,
    "понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3,
    "пятница": 4, "суббота": 5, "воскресенье": 6,
}


class AdminError(Exception):
    """Ошибка ввода: показываем текст пользователю без трейсбека."""


# ---------- разбор аргументов ----------

def parse_weekday(raw: str) -> int:
    text = raw.strip().lower()
    if text.isdigit():
        value = int(text)
        if 0 <= value <= 6:
            return value
        raise AdminError("День недели — от 0 (пн) до 6 (вс).")
    if text in WEEKDAY_ALIASES:
        return WEEKDAY_ALIASES[text]
    raise AdminError(f"Не понял день недели «{raw}». Примеры: пн, ср, или 0–6.")


def parse_hours(raw: str) -> list[Window]:
    """«09:00-18:00», «09:00-13:00,14:00-18:00» или «-» для выходного."""
    text = raw.strip().replace(" ", "").replace("—", "-").replace("–", "-")
    if text in ("-", "выходной", "нет"):
        return []
    windows: list[Window] = []
    for chunk in text.split(","):
        if not chunk:
            continue
        start_text, sep, end_text = chunk.partition("-")
        if not sep:
            raise AdminError(f"Окно «{chunk}» — нужен формат 09:00-18:00.")
        start_minute, end_minute = _minutes(start_text), _minutes(end_text)
        if start_minute >= end_minute:
            raise AdminError(f"Окно «{chunk}»: начало должно быть раньше конца.")
        windows.append(Window(start_minute, end_minute))
    if not windows:
        raise AdminError("Пустые часы. Выходной обозначается как «-».")
    return windows


def _minutes(value: str) -> int:
    hours_text, sep, minutes_text = value.partition(":")
    if not sep:
        raise AdminError(f"Время «{value}» — нужен формат 09:00.")
    try:
        hours, minutes = int(hours_text), int(minutes_text)
    except ValueError as exc:
        raise AdminError(f"Время «{value}» — нужен формат 09:00.") from exc
    total = hours * 60 + minutes
    if not 0 <= total <= 24 * 60:
        raise AdminError(f"Время «{value}» вне суток.")
    return total


def fmt_minutes(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def parse_money(raw: str) -> int:
    """«4500», «4 500 ₽», «4500,50» -> копейки."""
    text = raw.replace("₽", "").replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise AdminError(f"Не понял цену «{raw}». Пример: 4500 или 4500,50.") from exc
    if value < 0:
        raise AdminError("Цена не может быть отрицательной.")
    return int((value * 100).to_integral_value())


def parse_int(raw: str, *, what: str, minimum: int = 0) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise AdminError(f"{what}: нужно целое число, а не «{raw}».") from exc
    if value < minimum:
        raise AdminError(f"{what}: минимум {minimum}.")
    return value


def parse_bool(raw: str) -> bool:
    text = raw.strip().lower()
    if text in ("1", "да", "on", "true", "вкл", "yes"):
        return True
    if text in ("0", "нет", "off", "false", "выкл", "no"):
        return False
    raise AdminError(f"Не понял «{raw}»: пишите 1 или 0.")


# ---------- показ ----------

async def report(db: Database, tz: ZoneInfo) -> str:
    lines = ["Услуги"]
    rows = await db.fetchall("SELECT * FROM services ORDER BY sort_order, id")
    if not rows:
        lines.append("  пусто")
    for row in rows:
        mark = "" if row["is_active"] else "  (скрыта)"
        lines.append(f"  {row['code']:<16} {row['title']}{mark}")
        lines.append(
            f"  {'':<16} {row['duration_min']} мин · {money(row['price_cents'])}"
            f" · буфер {row['buffer_min']} мин"
        )

    lines.append("")
    lines.append("Рабочие часы")
    windows = await repo.list_windows(db)
    for weekday in range(7):
        label = f"{WEEKDAYS_SHORT[weekday]} ({WEEKDAYS[weekday]})"
        day_windows = windows.get(weekday, [])
        if not day_windows:
            lines.append(f"  {label:<26} выходной")
        else:
            text = ", ".join(
                f"{fmt_minutes(w.start_min)}-{fmt_minutes(w.end_min)}" for w in day_windows
            )
            lines.append(f"  {label:<26} {text}")

    lines.append("")
    lines.append("Настройки")
    values = await repo.all_settings(db)
    for key, (_, hint) in SETTINGS_HELP.items():
        lines.append(f"  {key:<18} {values.get(key, '—'):<5} {hint}")

    breaks = await db.fetchall(
        "SELECT starts_at, ends_at, reason FROM time_off WHERE ends_at > ? ORDER BY starts_at",
        (now_ts(),),
    )
    if breaks:
        lines.append("")
        lines.append("Ближайшие перерывы")
        for row in breaks:
            start = datetime.fromtimestamp(row["starts_at"], tz).strftime("%d.%m %H:%M")
            end = datetime.fromtimestamp(row["ends_at"], tz).strftime("%d.%m %H:%M")
            lines.append(f"  {start} — {end}  {row['reason'] or ''}".rstrip())
    return "\n".join(lines)


async def find_service(db: Database, key: str) -> Any:
    if key.isdigit():
        row = await db.fetchone("SELECT * FROM services WHERE id = ?", (int(key),))
        if row is not None:
            return row
    row = await db.fetchone("SELECT * FROM services WHERE code = ?", (key,))
    if row is None:
        codes = ", ".join(s.code for s in await repo.list_services(db, active_only=False))
        raise AdminError(f"Услуга «{key}» не найдена. Доступные: {codes}")
    return row


# ---------- команды ----------

async def apply(db: Database, argv: list[str], *, tz: ZoneInfo | None = None) -> str:
    tz = tz or tz_of(Config.load().tz)
    if not argv:
        return await report(db, tz)
    command = argv[0].lower()
    args = argv[1:]

    if command in ("show", "list"):
        return await report(db, tz)

    if command in ("help", "-h", "--help"):
        return HELP_TEXT()

    if command == "price":
        _need(args, 1, "price <код услуги> <цена в рублях>")
        service = await find_service(db, args[0])
        if len(args) < 2:
            return (
                f"{service['title']}: {money(service['price_cents'])} · "
                f"{service['duration_min']} мин · буфер {service['buffer_min']} мин"
            )
        cents = parse_money(args[1])
        await db.execute("UPDATE services SET price_cents = ? WHERE id = ?", (cents, service["id"]))
        return f"{service['title']}: цена теперь {money(cents)}"

    if command == "duration":
        _need(args, 2, "duration <код услуги> <минуты>")
        service = await find_service(db, args[0])
        minutes = parse_int(args[1], what="Длительность", minimum=5)
        await db.execute("UPDATE services SET duration_min = ? WHERE id = ?", (minutes, service["id"]))
        return f"{service['title']}: длительность теперь {minutes} мин"

    if command == "buffer":
        _need(args, 2, "buffer <код услуги> <минуты>")
        service = await find_service(db, args[0])
        minutes = parse_int(args[1], what="Буфер", minimum=0)
        await db.execute("UPDATE services SET buffer_min = ? WHERE id = ?", (minutes, service["id"]))
        return f"{service['title']}: буфер теперь {minutes} мин"

    if command == "add":
        if len(args) < 4:
            raise AdminError(
                "add <код> <цена> <минуты> <название>\n"
                "Например: add glitter 4500 60 Блёстки на праздник"
            )
        code = args[0].strip().lower()
        if not re.fullmatch(r"[a-z0-9_]+", code):
            raise AdminError(
                f"Код «{code}» — это латиница, цифры и подчёркивание, например glitter."
            )
        if await db.fetchone("SELECT id FROM services WHERE code = ?", (code,)):
            raise AdminError(f"Код «{code}» уже занят — выберите другой.")
        cents = parse_money(args[1])
        minutes = parse_int(args[2], what="Длительность", minimum=5)
        title = " ".join(args[3:]).strip()
        if not title:
            raise AdminError("Название не может быть пустым.")
        order = int(await db.scalar("SELECT coalesce(max(sort_order), 0) + 1 FROM services") or 1)
        await db.execute(
            """INSERT INTO services(code, title, duration_min, buffer_min, price_cents, sort_order)
                    VALUES(?, ?, ?, ?, ?, ?)""",
            (code, title, minutes, 10, cents, order),
        )
        return (
            f"Услуга добавлена: {title} · {minutes} мин · {money(cents)}"
            f"\nКод для правок: {code}. Буфер сейчас 10 мин — меняется командой buffer."
        )

    if command == "rename":
        _need(args, 2, 'rename <код услуги> "Новое название"')
        service = await find_service(db, args[0])
        title = " ".join(args[1:]).strip()
        if not title:
            raise AdminError("Название не может быть пустым.")
        await db.execute("UPDATE services SET title = ? WHERE id = ?", (title, service["id"]))
        return f"Услуга переименована: {title}"

    if command == "hide":
        _need(args, 1, "hide <код услуги>")
        service = await find_service(db, args[0])
        await db.execute("UPDATE services SET is_active = 0 WHERE id = ?", (service["id"],))
        return f"{service['title']}: убрана из прайса"

    if command == "unhide":
        _need(args, 1, "unhide <код услуги>")
        service = await find_service(db, args[0])
        await db.execute("UPDATE services SET is_active = 1 WHERE id = ?", (service["id"],))
        return f"{service['title']}: снова в прайсе"

    if command == "hours":
        _need(args, 2, "hours <день> <09:00-18:00 | ->")
        weekday = parse_weekday(args[0])
        windows = parse_hours(args[1])
        await repo.set_working_hours(db, weekday, windows)
        if not windows:
            return f"{WEEKDAYS[weekday]}: выходной"
        text = ", ".join(f"{fmt_minutes(w.start_min)}-{fmt_minutes(w.end_min)}" for w in windows)
        return f"{WEEKDAYS[weekday]}: {text}"

    if command == "set":
        _need(args, 2, "set <настройка> <значение>")
        key = args[0]
        if key not in SETTINGS_HELP:
            raise AdminError(
                f"Настройка «{key}» не поддерживается. Можно: {', '.join(SETTINGS_HELP)}"
            )
        kind = SETTINGS_HELP[key][0]
        if kind == "bool":
            value = 1 if parse_bool(args[1]) else 0
        else:
            value = parse_int(args[1], what=key, minimum=0)
        await repo.set_setting(db, key, value)
        hint = " (подхватится после перезапуска бота)" if key in RESTART_HINT else ""
        return f"{key} = {value}{hint}"

    if command == "off":
        if len(args) < 3:
            raise AdminError("off <дата ГГГГ-ММ-ДД> <с ЧЧ:ММ> <до ЧЧ:ММ> [причина]")
        day = _parse_day(args[0])
        start_minute = _minutes(args[1])
        end_minute = _minutes(args[2])
        if end_minute <= start_minute:
            raise AdminError("Конец перерыва должен быть позже начала.")
        reason = " ".join(args[3:]) or "перерыв"
        await db.execute(
            "INSERT INTO time_off(starts_at, ends_at, reason) VALUES(?, ?, ?)",
            (local_time_ts(day, start_minute, tz), local_time_ts(day, end_minute, tz), reason),
        )
        return f"Перерыв добавлен: {args[0]} {args[1]}–{args[2]} ({reason})"

    raise AdminError(f"Не знаю команду «{command}». Смотрите: py -m bot.admin help")


def HELP_TEXT() -> str:
    lines = [HELP.strip(), "", "Настройки, которые можно менять через set:"]
    for key, (_, hint) in SETTINGS_HELP.items():
        lines.append(f"  {key:<18} {hint}")
    return "\n".join(lines)


def _parse_day(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise AdminError(f"Дата «{raw}» — нужен формат 2026-12-31.") from exc


def _need(args: list[str], count: int, usage: str) -> None:
    if len(args) < count:
        raise AdminError(f"Не хватает аргументов. Как надо: {usage}")


async def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = Config.load()
    db = Database(cfg.db_path)
    await db.connect()
    try:
        print(await apply(db, argv, tz=tz_of(cfg.tz)))
    except AdminError as exc:
        print(f"Ошибка: {exc}")
        return 2
    finally:
        await db.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(asyncio.run(main()))
