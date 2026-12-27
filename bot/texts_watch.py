"""Перечитывание texts.py на ходу: правки применяются без перезапуска бота.

Как это работает: модуль texts не кэширует значения в других местах, все
обращаются к нему через `texts.ИМЯ`. Поэтому достаточно вызвать
importlib.reload(texts) — и следующие сообщения уйдут уже с новым текстом.
Файл проверяется на изменение раз в пару секунд (обычный stat, дешево).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from pathlib import Path
from types import ModuleType

log = logging.getLogger(__name__)


class TextsWatcher:
    def __init__(self, module: ModuleType, path: Path) -> None:
        self.module = module
        self.path = Path(path)
        self._mtime = self._read_mtime()

    def _read_mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    def reload_if_changed(self) -> bool:
        """Возвращает True, если файл изменился и был успешно перечитан."""
        mtime = self._read_mtime()
        if mtime == self._mtime:
            return False
        self._mtime = mtime
        try:
            importlib.reload(self.module)
        except Exception:  # noqa: BLE001 — сломанный файл не должен ронять бота
            log.exception(
                "%s не перечитан (ошибка в файле) — работаю на прежних текстах", self.path.name
            )
            return False
        log.info("%s перечитан: правки текстов применены", self.path.name)
        return True

    async def run(self, interval: float = 2.0) -> None:
        while True:
            await asyncio.sleep(interval)
            self.reload_if_changed()


def for_texts(module: ModuleType) -> TextsWatcher:
    return TextsWatcher(module, Path(module.__file__))
