from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from ..timeutil import local_time_ts

SECONDS_PER_MIN = 60


@dataclass(frozen=True)
class Window:
    """Рабочее окно в минутах от полуночи, локальное время."""

    start_min: int
    end_min: int

    def __post_init__(self) -> None:
        if not 0 <= self.start_min < self.end_min <= 24 * 60:
            raise ValueError(f"Некорректное окно: {self.start_min}–{self.end_min}")


@dataclass(frozen=True)
class Interval:
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise ValueError(f"Некорректный интервал: {self.start}–{self.end}")


def overlaps(start: int, end: int, busy: list[Interval] | tuple[Interval, ...]) -> bool:
    return any(start < item.end and end > item.start for item in busy)


def slot_span(duration_min: int, buffer_min: int) -> int:
    """Сколько секунд занимает визит вместе с буфером на уборку."""
    return (duration_min + buffer_min) * SECONDS_PER_MIN


def generate_slots(
    *,
    day: date,
    tz: ZoneInfo,
    windows: list[Window],
    busy: list[Interval],
    duration_min: int,
    buffer_min: int,
    step_min: int,
    not_before: int,
) -> list[int]:
    """Свободные старты на один день, отсортированные по возрастанию.

    not_before — минимальный допустимый старт (обычно now + минимальный запас),
    чтобы не предлагать время, на которое уже нельзя успеть.
    """
    span = slot_span(duration_min, buffer_min)
    step = step_min * SECONDS_PER_MIN
    result: list[int] = []
    for window in windows:
        start = local_time_ts(day, window.start_min, tz)
        end = local_time_ts(day, window.end_min, tz)
        current = start
        while current + span <= end:
            if current >= not_before and not overlaps(current, current + span, busy):
                result.append(current)
            current += step
    return sorted(set(result))


def is_slot_free(
    *,
    start: int,
    duration_min: int,
    buffer_min: int,
    busy: list[Interval],
    not_before: int = 0,
) -> bool:
    span = slot_span(duration_min, buffer_min)
    return start >= not_before and not overlaps(start, start + span, busy)
