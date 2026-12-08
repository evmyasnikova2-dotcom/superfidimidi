"""
Загрузка и валидация конфигурации из переменных окружения / .env.

Только из этого файла остальной код узнаёт про токен, базовый URL и настройки
по умолчанию. Ничего не хардкодится в других модулях.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

VALID_MODES = ("FIRST_NUMBER", "AUTO_BUY", "AUTO_BUY_UPGRADE")


class ConfigError(RuntimeError):
    pass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "да")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть числом, получено: {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть целым числом, получено: {raw!r}") from exc


@dataclass
class Config:
    bot_token: str
    api_base_url: str
    owner_chat_id: int | None
    dry_run: bool
    mode: str
    max_budget_stars: int
    gift_type_whitelist: set[str] = field(default_factory=set)
    poll_interval_seconds: float = 1.5

    @classmethod
    def load(cls) -> "Config":
        token = os.getenv("BOT_TOKEN", "").strip()
        if not token:
            raise ConfigError(
                "BOT_TOKEN не задан. Создайте бота через @BotFather внутри NyxGram "
                "и впишите полученный токен в файл .env (переменная BOT_TOKEN)."
            )

        base_url = os.getenv("API_BASE_URL", "https://nyxgram.new.tg").strip().rstrip("/")

        owner_raw = os.getenv("OWNER_CHAT_ID", "").strip()
        owner_chat_id = int(owner_raw) if owner_raw else None

        mode = os.getenv("MODE", "AUTO_BUY").strip().upper()
        if mode not in VALID_MODES:
            raise ConfigError(
                f"MODE={mode!r} некорректен. Допустимые значения: {', '.join(VALID_MODES)}"
            )

        whitelist_raw = os.getenv("GIFT_TYPE_WHITELIST", "").strip()
        whitelist = {
            item.strip() for item in whitelist_raw.split(",") if item.strip()
        }

        return cls(
            bot_token=token,
            api_base_url=base_url,
            owner_chat_id=owner_chat_id,
            dry_run=_env_bool("DRY_RUN", True),
            mode=mode,
            max_budget_stars=_env_int("MAX_BUDGET_STARS", 1000),
            gift_type_whitelist=whitelist,
            poll_interval_seconds=_env_float("POLL_INTERVAL_SECONDS", 1.5),
        )
