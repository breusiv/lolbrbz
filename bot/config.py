from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def parse_tg_ids(raw: str) -> tuple[int, ...]:
    """Разбирает список Telegram ID: «111, 222 333» или «111;222». Мусор молча пропускает."""
    ids: list[int] = []
    for chunk in raw.replace(";", ",").replace(" ", ",").replace("\n", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            value = int(chunk)
        except ValueError:
            continue
        if value > 0 and value not in ids:
            ids.append(value)
    return tuple(ids)


def _rub_to_cents(raw: str) -> int:
    """«500» или «500,50» из .env -> копейки. Пусто или мусор -> 0 (предоплата выключена)."""
    text = raw.replace("₽", "").replace(" ", "").replace(",", ".").strip()
    if not text:
        return 0
    try:
        return max(0, int(round(float(text) * 100)))
    except ValueError:
        return 0


def _read_env_file(path: Path) -> dict[str, str]:
    """Минимальный парсер .env: KEY=VALUE, комментарии с #, кавычки не обязательны."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Config:
    bot_token: str = ""
    master_tg_id: int = 0
    master_ids: tuple[int, ...] = ()
    owner_ids: tuple[int, ...] = ()
    master_name: str = "Мастер"
    master_address: str = ""
    db_path: Path = Path("data/bot.db")
    tz: str = "Europe/Moscow"
    prepay_cents: int = 0
    prepay_phone: str = ""
    prepay_recipient: str = ""
    prepay_bank: str = "Сбербанк"
    payment_provider_token: str = ""
    payment_currency: str = "RUB"

    def __post_init__(self) -> None:
        """Держит поля согласованными, чтобы старый код и старые .env не ломались."""
        ids = tuple(self.master_ids)
        if not ids and self.master_tg_id:
            ids = (self.master_tg_id,)
        if not self.master_ids:
            object.__setattr__(self, "master_ids", ids)
        if not self.master_tg_id and ids:
            object.__setattr__(self, "master_tg_id", ids[0])
        # Не задан OWNER_TG_ID — владельцем считается мастер (прежнее поведение).
        if not self.owner_ids:
            object.__setattr__(self, "owner_ids", ids)

    def is_master(self, tg_id: int) -> bool:
        """Доступ к заявкам и расписанию. Мастеров может быть несколько."""
        return tg_id in self.master_ids

    def is_owner(self, tg_id: int) -> bool:
        """Владелец: настройки, режим подтверждения, список мастеров. Заявки — не обязательно."""
        return tg_id in self.owner_ids

    @property
    def online_payments(self) -> bool:
        """Онлайн-оплата включается только при наличии токена провайдера."""
        return bool(self.payment_provider_token)

    @classmethod
    def load(cls, env_file: str | Path = ".env") -> "Config":
        file_values = _read_env_file(Path(env_file))

        def get(key: str) -> str | None:
            return os.getenv(key) or file_values.get(key)

        master_ids = parse_tg_ids(get("MASTER_TG_ID") or "")
        owner_ids = parse_tg_ids(get("OWNER_TG_ID") or "")
        return cls(
            bot_token=(get("BOT_TOKEN") or "").strip(),
            master_tg_id=master_ids[0] if master_ids else 0,
            master_ids=master_ids,
            owner_ids=owner_ids,
            master_name=get("MASTER_NAME") or "Мастер",
            master_address=get("MASTER_ADDRESS") or "",
            db_path=Path(get("DB_PATH") or "data/bot.db"),
            tz=get("TZ") or "Europe/Moscow",
            prepay_cents=_rub_to_cents(get("PREPAY_AMOUNT") or ""),
            prepay_phone=(get("PREPAY_PHONE") or "").strip(),
            prepay_recipient=(get("PREPAY_RECIPIENT") or "").strip(),
            prepay_bank=(get("PREPAY_BANK") or "Сбербанк").strip(),
            payment_provider_token=(get("PAYMENT_PROVIDER_TOKEN") or "").strip(),
            payment_currency=(get("PAYMENT_CURRENCY") or "RUB").strip().upper(),
        )

    def require_runtime(self) -> None:
        # Владелец тоже мастер, поэтому достаточно любой из двух строк.
        members = self.master_ids or self.owner_ids
        missing = [
            name
            for name, value in (
                ("BOT_TOKEN", self.bot_token),
                ("MASTER_TG_ID (или OWNER_TG_ID)", members),
            )
            if not value
        ]
        if missing:
            raise SystemExit(f"Не заданы переменные окружения: {', '.join(missing)}. Смотри .env.example")
