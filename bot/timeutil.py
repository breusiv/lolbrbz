from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]
MONTHS_NOM = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def now_ts() -> int:
    return int(time.time())


def tz_of(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise SystemExit(
            f"Не нашёл часовой пояс '{name}'.\n"
            "В Windows нет базы часовых поясов, нужен пакет tzdata. Выполните:\n"
            "  py -m pip install tzdata\n"
            "и запустите бота снова."
        ) from exc


def ts_to_dt(ts: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ts, tz=tz)


def day_start_ts(day: date, tz: ZoneInfo) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp())


def local_time_ts(day: date, minutes: int, tz: ZoneInfo) -> int:
    """Начало дня + minutes, посчитанное в локальной зоне (корректно и при переходе на летнее время)."""
    base = datetime(day.year, day.month, day.day, tzinfo=tz)
    return int((base + timedelta(minutes=minutes)).timestamp())


def today(tz: ZoneInfo) -> date:
    return datetime.now(tz).date()


def fmt_date(day: date) -> str:
    return f"{day.day} {MONTHS_GEN[day.month - 1]}"


def fmt_weekday(day: date) -> str:
    return WEEKDAYS[day.weekday()]


def fmt_day(day: date) -> str:
    """'8 декабря, вторник'"""
    return f"{fmt_date(day)}, {fmt_weekday(day)}"


def fmt_hm(ts: int, tz: ZoneInfo) -> str:
    return ts_to_dt(ts, tz).strftime("%H:%M")


def fmt_hm_range(start_ts: int, end_ts: int, tz: ZoneInfo) -> str:
    return f"{fmt_hm(start_ts, tz)}–{fmt_hm(end_ts, tz)}"


def fmt_ts(ts: int, tz: ZoneInfo) -> str:
    """'8 декабря, вторник, 14:00'"""
    return f"{fmt_day(ts_to_dt(ts, tz).date())}, {fmt_hm(ts, tz)}"


def fmt_day_button(day: date) -> str:
    return f"{day.day:02d}.{day.month:02d} {WEEKDAYS_SHORT[day.weekday()]}"


def money(cents: int) -> str:
    rub = cents / 100
    if rub == int(rub):
        return f"{int(rub):,}".replace(",", " ") + " ₽"
    return f"{rub:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def plural(n: int, one: str, few: str, many: str) -> str:
    """«1 визит», «2 визита», «5 визитов» — русские формы числительных."""
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def plural_visits(n: int) -> str:
    return plural(n, "визит", "визита", "визитов")
