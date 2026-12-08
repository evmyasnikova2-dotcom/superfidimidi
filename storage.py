"""
Хранилище состояния на SQLite.

Отвечает за:
  - дедупликацию подарков (чтобы не обработать один и тот же подарок дважды);
  - журнал операций (покупки, попытки апгрейда, ошибки) — requirement "сохранять
    историю операций";
  - runtime-настройки (режим, бюджет, dry_run, whitelist типов), которые можно
    менять командами бота и которые переживают перезапуск процесса —
    requirement "восстановление работы после перезапуска".

Используется только стандартная библиотека (sqlite3) — без лишних зависимостей.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass


SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_gifts (
    gift_id TEXT PRIMARY KEY,
    first_seen_ts REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'seen'  -- seen | bought | buy_failed | upgraded | upgrade_failed
);

CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    gift_id TEXT,
    action TEXT NOT NULL,      -- detected | buy_attempt | buy_ok | buy_fail | upgrade_attempt | upgrade_ok | upgrade_fail | error
    details TEXT               -- JSON
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS updates_offset (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    offset INTEGER NOT NULL
);
"""


@dataclass
class RuntimeSettings:
    dry_run: bool
    mode: str
    max_budget_stars: int
    gift_type_whitelist: set[str]
    auto_buy_enabled: bool
    auto_upgrade_enabled: bool


class Storage:
    def __init__(self, db_path: str):
        self._db_path = db_path
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------ #
    # Дедупликация подарков
    # ------------------------------------------------------------------ #

    def is_known(self, gift_id: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_gifts WHERE gift_id = ?", (gift_id,)
            ).fetchone()
            return row is not None

    def mark_seen(self, gift_id: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO seen_gifts (gift_id, first_seen_ts, status) VALUES (?, ?, 'seen')",
                (gift_id, time.time()),
            )
            conn.commit()

    def update_status(self, gift_id: str, status: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE seen_gifts SET status = ? WHERE gift_id = ?", (status, gift_id)
            )
            conn.commit()

    def get_status(self, gift_id: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT status FROM seen_gifts WHERE gift_id = ?", (gift_id,)
            ).fetchone()
            return row["status"] if row else None

    # ------------------------------------------------------------------ #
    # История операций
    # ------------------------------------------------------------------ #

    def log(self, action: str, gift_id: str | None = None, **details) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO history (ts, gift_id, action, details) VALUES (?, ?, ?, ?)",
                (time.time(), gift_id, action, json.dumps(details, ensure_ascii=False)),
            )
            conn.commit()

    def recent_history(self, limit: int = 20) -> list[sqlite3.Row]:
        with closing(self._connect()) as conn:
            return conn.execute(
                "SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()

    # ------------------------------------------------------------------ #
    # Runtime-настройки
    # ------------------------------------------------------------------ #

    def load_settings(self, defaults: RuntimeSettings) -> RuntimeSettings:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        stored = {row["key"]: row["value"] for row in rows}
        if not stored:
            self.save_settings(defaults)
            return defaults
        return RuntimeSettings(
            dry_run=stored.get("dry_run", str(defaults.dry_run)) == "True",
            mode=stored.get("mode", defaults.mode),
            max_budget_stars=int(stored.get("max_budget_stars", defaults.max_budget_stars)),
            gift_type_whitelist=set(
                json.loads(stored.get("gift_type_whitelist", json.dumps(list(defaults.gift_type_whitelist))))
            ),
            auto_buy_enabled=stored.get("auto_buy_enabled", str(defaults.auto_buy_enabled)) == "True",
            auto_upgrade_enabled=stored.get("auto_upgrade_enabled", str(defaults.auto_upgrade_enabled)) == "True",
        )

    def save_settings(self, settings: RuntimeSettings) -> None:
        kv = {
            "dry_run": str(settings.dry_run),
            "mode": settings.mode,
            "max_budget_stars": str(settings.max_budget_stars),
            "gift_type_whitelist": json.dumps(list(settings.gift_type_whitelist)),
            "auto_buy_enabled": str(settings.auto_buy_enabled),
            "auto_upgrade_enabled": str(settings.auto_upgrade_enabled),
        }
        with closing(self._connect()) as conn:
            for key, value in kv.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
            conn.commit()

    # ------------------------------------------------------------------ #
    # Офсет getUpdates (чтобы после перезапуска не читать одни и те же апдейты)
    # ------------------------------------------------------------------ #

    def get_updates_offset(self) -> int | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT offset FROM updates_offset WHERE id = 1").fetchone()
            return row["offset"] if row else None

    def save_updates_offset(self, offset: int) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO updates_offset (id, offset) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET offset = excluded.offset",
                (offset,),
            )
            conn.commit()
