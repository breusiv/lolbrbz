"""Кто считается мастером и кто владельцем.

Роли вложены: владелец умеет всё, что умеет мастер, плюс управляет мастерами
и режимом подтверждения.

Мастера — это:
  • .env → MASTER_TG_ID — постоянные мастера, их нельзя убрать из бота;
  • .env → OWNER_TG_ID — владельцы (они же мастера по определению);
  • таблица masters — те, кого владелец добавил кнопкой в панели.

Владельцы задаются в .env. Если OWNER_TG_ID не задан, владельцем считается мастер —
так работали прежние установки.
"""

from __future__ import annotations

from . import repo
from .config import Config
from .db.session import Database


async def master_ids(db: Database, cfg: Config) -> tuple[int, ...]:
    """Все, кто видит заявки: мастера из .env, владельцы и добавленные через бота.

    Мастера из .env можно убрать прямо в боте — они попадают в master_blocks.
    Владельцев скрыть нельзя: они управляют ботом, иначе можно остаться без доступа.
    """
    ids = list(cfg.master_ids)
    for tg_id in cfg.owner_ids:
        if tg_id not in ids:
            ids.append(tg_id)
    for tg_id in await repo.list_master_ids(db):
        if tg_id not in ids:
            ids.append(tg_id)

    blocked = set(await repo.list_blocked_ids(db))
    return tuple(tg_id for tg_id in ids if tg_id not in blocked or cfg.is_owner(tg_id))


async def is_master(db: Database, cfg: Config, tg_id: int) -> bool:
    """Мастер или владелец — оба видят заявки и расписание."""
    return tg_id in await master_ids(db, cfg)


def is_owner(cfg: Config, tg_id: int) -> bool:
    """Владелец: дополнительно список мастеров и режим подтверждения."""
    return cfg.is_owner(tg_id)


async def can_use_panel(db: Database, cfg: Config, tg_id: int) -> bool:
    """Панель открывается и мастеру, и владельцу — состав кнопок разный."""
    return await is_master(db, cfg, tg_id)


def is_env_master(cfg: Config, tg_id: int) -> bool:
    """Мастер из .env: убрать его из бота нельзя, только правкой файла."""
    return cfg.is_master(tg_id)
