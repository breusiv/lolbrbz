from __future__ import annotations

import unittest

from bot.services.slots import Interval, Window, generate_slots, is_slot_free, slot_span

from .base import TZ, at, future_day

DAY = future_day()


def slots(windows, busy, duration=45, buffer=15, step=30, not_before=0):
    return generate_slots(
        day=DAY,
        tz=TZ,
        windows=windows,
        busy=busy,
        duration_min=duration,
        buffer_min=buffer,
        step_min=step,
        not_before=not_before,
    )


class SlotTests(unittest.TestCase):
    def test_span_includes_buffer(self):
        self.assertEqual(slot_span(90, 15), 105 * 60)

    def test_grid_and_window_end(self):
        # окно 10:00–12:00, визит 90 + 15 = 105 мин: 10:00 подходит, 10:30 уже нет
        result = slots([Window(600, 720)], [], duration=90, buffer=15)
        self.assertEqual(result, [at(DAY, 600)])

    def test_exact_fit_is_allowed(self):
        # 10:00–11:30 окно, визит 60 + 30 буфер = 90 мин — ровно впритык
        result = slots([Window(600, 690)], [], duration=60, buffer=30)
        self.assertEqual(result, [at(DAY, 600)])

    def test_busy_blocks_overlaps_only(self):
        busy = [Interval(at(DAY, 630), at(DAY, 660))]  # 10:30–11:00
        result = slots([Window(600, 720)], busy, duration=45, buffer=15)
        self.assertEqual(result, [at(DAY, 660)])  # 11:00 единственный свободный

    def test_buffer_blocks_next_slot(self):
        busy = [Interval(at(DAY, 600), at(DAY, 660))]  # занято 10:00–11:00
        result = slots([Window(600, 720)], busy, duration=45, buffer=15)
        self.assertEqual(result, [at(DAY, 660)])

    def test_not_before_filters_past(self):
        result = slots([Window(600, 720)], [], duration=45, buffer=15, not_before=at(DAY, 630))
        self.assertEqual(result, [at(DAY, 630), at(DAY, 660)])

    def test_multiple_windows(self):
        result = slots([Window(600, 660), Window(780, 840)], [], duration=45, buffer=15)
        self.assertEqual(result, [at(DAY, 600), at(DAY, 780)])

    def test_is_slot_free(self):
        busy = [Interval(at(DAY, 600), at(DAY, 660))]
        self.assertFalse(
            is_slot_free(start=at(DAY, 600), duration_min=45, buffer_min=15, busy=busy)
        )
        self.assertTrue(
            is_slot_free(start=at(DAY, 660), duration_min=45, buffer_min=15, busy=busy)
        )

    def test_invalid_window_rejected(self):
        with self.assertRaises(ValueError):
            Window(700, 600)
