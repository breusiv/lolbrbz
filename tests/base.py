from __future__ import annotations

import shutil
import unittest
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bot import bootstrap, repo
from bot.db.session import Database
from bot.services.slots import Window
from bot.timeutil import local_time_ts

TZ = ZoneInfo("Europe/Moscow")
TMP_ROOT = Path(".test-tmp")


def future_day(min_days: int = 3, weekday: int = 2) -> date:
    """Ближайшая среда не раньше min_days вперёд — чтобы не зависеть от дня запуска."""
    base = date.today() + timedelta(days=min_days)
    return base + timedelta(days=(weekday - base.weekday()) % 7)


def at(day: date, minutes: int) -> int:
    return local_time_ts(day, minutes, TZ)


class DbTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.dir = TMP_ROOT / self._testMethodName
        shutil.rmtree(self.dir, ignore_errors=True)
        self.db = Database(self.dir / "test.db")
        await self.db.connect()
        await bootstrap.seed(self.db)
        self.day = future_day()
        await repo.set_working_hours(self.db, self.day.weekday(), [Window(600, 1200)])
        self.service = (await repo.list_services(self.db))[0]

    async def asyncTearDown(self) -> None:
        await self.db.close()
        shutil.rmtree(self.dir, ignore_errors=True)
