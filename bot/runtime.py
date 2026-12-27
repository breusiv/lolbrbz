from __future__ import annotations

from dataclasses import dataclass

from . import repo
from .db.session import Database

DEFAULTS = {
    "slot_step_min": 30,
    "min_lead_min": 120,
    "horizon_days": 28,
    "cancel_hours": 12,
    "auto_confirm": True,
    "consent_version": "2026-12-08",
    "pending_ttl_min": 360,
}


@dataclass(frozen=True)
class Runtime:
    """Бизнес-настройки, которые мастер может менять без деплоя."""

    step_min: int
    lead_min: int
    horizon_days: int
    cancel_hours: int
    auto_confirm: bool
    consent_version: str
    pending_ttl_min: int


def _int(raw: str | None, default: int) -> int:
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


async def load(db: Database) -> Runtime:
    values = await repo.all_settings(db)
    return Runtime(
        step_min=_int(values.get("slot_step_min"), DEFAULTS["slot_step_min"]),
        lead_min=_int(values.get("min_lead_min"), DEFAULTS["min_lead_min"]),
        horizon_days=_int(values.get("horizon_days"), DEFAULTS["horizon_days"]),
        cancel_hours=_int(values.get("cancel_hours"), DEFAULTS["cancel_hours"]),
        auto_confirm=_bool(values.get("auto_confirm"), DEFAULTS["auto_confirm"]),
        consent_version=values.get("consent_version") or DEFAULTS["consent_version"],
        pending_ttl_min=_int(values.get("pending_ttl_min"), DEFAULTS["pending_ttl_min"]),
    )
