"""
Обработка команд и inline-кнопок через getUpdates (long polling).

Поддерживаемые команды (как того требует раздел "Интерфейс" в ТЗ):
  /start         — приветствие, показывает ваш chat_id (нужен для OWNER_CHAT_ID)
  /status        — текущие настройки + баланс звёзд
  /mode          — выбрать режим (кнопки): FIRST_NUMBER / AUTO_BUY / AUTO_BUY_UPGRADE
  /autobuy on|off
  /autoupgrade on|off
  /dryrun on|off
  /budget <число>
  /whitelist <id1,id2,...|clear>
  /balance
  /history [N]
  /help

Если OWNER_CHAT_ID уже настроен — команды, меняющие настройки, принимаются
только из этого чата (простая защита от постороннего управления ботом).
"""

from __future__ import annotations

import logging

from .api_client import NyxGramAPIError, NyxGramClient
from .storage import RuntimeSettings, Storage

logger = logging.getLogger("nyxgram.commands")

HELP_TEXT = (
    "Команды:\n"
    "/status — текущие настройки и баланс\n"
    "/mode — выбрать режим работы\n"
    "/autobuy on|off — включить/выключить автопокупку\n"
    "/autoupgrade on|off — включить/выключить автоапгрейд\n"
    "/dryrun on|off — тестовый режим без реальных покупок\n"
    "/budget <число> — максимальный бюджет на одну покупку (в звёздах)\n"
    "/whitelist <id1,id2,...|clear> — фильтр по типам подарков\n"
    "/balance — баланс звёзд\n"
    "/history [N] — последние N операций (по умолчанию 10)\n"
    "/help — это сообщение"
)

MODE_KEYBOARD = {
    "inline_keyboard": [
        [{"text": "FIRST NUMBER", "callback_data": "mode:FIRST_NUMBER"}],
        [{"text": "AUTO BUY", "callback_data": "mode:AUTO_BUY"}],
        [{"text": "AUTO BUY + UPGRADE", "callback_data": "mode:AUTO_BUY_UPGRADE"}],
    ]
}


class CommandRouter:
    def __init__(
        self,
        client: NyxGramClient,
        storage: Storage,
        owner_chat_id: int | None,
        settings: RuntimeSettings,
    ):
        self._client = client
        self._storage = storage
        self._owner_chat_id = owner_chat_id
        self.settings = settings  # мутируемый объект текущих настроек, читается монитором

    def _authorized(self, chat_id: int) -> bool:
        return self._owner_chat_id is None or chat_id == self._owner_chat_id

    async def handle_update(self, update: dict) -> None:
        if "callback_query" in update:
            await self._handle_callback(update["callback_query"])
            return
        message = update.get("message")
        if not message or "text" not in message:
            return
        chat_id = message["chat"]["id"]
        text = message["text"].strip()

        if text.startswith("/start"):
            await self._client.send_message(
                chat_id,
                f"Бот запущен. Ваш chat_id: {chat_id}\n"
                f"Если ещё не сделали — впишите его в .env как OWNER_CHAT_ID и перезапустите бота.\n\n"
                + HELP_TEXT,
            )
            return

        if not self._authorized(chat_id):
            await self._client.send_message(chat_id, "Этот бот настроен на другого владельца.")
            return

        await self._dispatch(chat_id, text)

    async def _dispatch(self, chat_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/help":
            await self._client.send_message(chat_id, HELP_TEXT)

        elif cmd == "/status":
            await self._client.send_message(chat_id, await self._status_text())

        elif cmd == "/mode":
            await self._client.send_message(chat_id, "Выберите режим:", reply_markup=MODE_KEYBOARD)

        elif cmd == "/autobuy":
            await self._toggle(chat_id, "auto_buy_enabled", arg, "Автопокупка")

        elif cmd == "/autoupgrade":
            await self._toggle(chat_id, "auto_upgrade_enabled", arg, "Автоапгрейд")

        elif cmd == "/dryrun":
            await self._toggle(chat_id, "dry_run", arg, "Тестовый режим (dry-run)")

        elif cmd == "/budget":
            await self._set_budget(chat_id, arg)

        elif cmd == "/whitelist":
            await self._set_whitelist(chat_id, arg)

        elif cmd == "/balance":
            await self._send_balance(chat_id)

        elif cmd == "/history":
            n = int(arg) if arg.isdigit() else 10
            await self._send_history(chat_id, n)

        else:
            await self._client.send_message(chat_id, "Неизвестная команда. /help — список команд.")

    async def _status_text(self) -> str:
        s = self.settings
        wl = ", ".join(sorted(s.gift_type_whitelist)) or "(любые)"
        return (
            "Текущие настройки:\n"
            f"Режим: {s.mode}\n"
            f"Автопокупка: {'вкл' if s.auto_buy_enabled else 'выкл'}\n"
            f"Автоапгрейд: {'вкл' if s.auto_upgrade_enabled else 'выкл'}\n"
            f"Dry-run (тест): {'вкл' if s.dry_run else 'выкл'}\n"
            f"Бюджет на покупку: {s.max_budget_stars}⭐\n"
            f"Фильтр типов: {wl}"
        )

    async def _toggle(self, chat_id: int, field: str, arg: str, label: str) -> None:
        if arg not in ("on", "off"):
            await self._client.send_message(chat_id, f"Использование: {label} -> on|off")
            return
        setattr(self.settings, field, arg == "on")
        self._storage.save_settings(self.settings)
        await self._client.send_message(chat_id, f"{label}: {'включено' if arg == 'on' else 'выключено'}")

    async def _set_budget(self, chat_id: int, arg: str) -> None:
        if not arg.isdigit():
            await self._client.send_message(chat_id, "Использование: /budget <целое число звёзд>")
            return
        self.settings.max_budget_stars = int(arg)
        self._storage.save_settings(self.settings)
        await self._client.send_message(chat_id, f"Бюджет на покупку установлен: {arg}⭐")

    async def _set_whitelist(self, chat_id: int, arg: str) -> None:
        if arg.strip().lower() == "clear" or arg == "":
            self.settings.gift_type_whitelist = set()
        else:
            self.settings.gift_type_whitelist = {x.strip() for x in arg.split(",") if x.strip()}
        self._storage.save_settings(self.settings)
        await self._client.send_message(chat_id, await self._status_text())

    async def _send_balance(self, chat_id: int) -> None:
        try:
            balance = await self._client.get_my_star_balance()
        except NyxGramAPIError as exc:
            await self._client.send_message(chat_id, f"Не удалось получить баланс: {exc.description}")
            return
        if balance is None:
            await self._client.send_message(
                chat_id,
                "Сервер ответил на getMyStarBalance в формате, который бот не распознал. "
                "Проверьте баланс в приложении NyxGram напрямую.",
            )
        else:
            await self._client.send_message(chat_id, f"Баланс: {balance}⭐")

    async def _send_history(self, chat_id: int, n: int) -> None:
        rows = self._storage.recent_history(n)
        if not rows:
            await self._client.send_message(chat_id, "История пуста.")
            return
        lines = []
        for row in rows:
            import datetime

            ts = datetime.datetime.fromtimestamp(row["ts"]).strftime("%Y-%m-%d %H:%M:%S")
            gift = row["gift_id"] or "-"
            lines.append(f"{ts} | {row['action']} | gift={gift}")
        await self._client.send_message(chat_id, "\n".join(lines))

    async def _handle_callback(self, callback: dict) -> None:
        chat_id = callback["message"]["chat"]["id"]
        message_id = callback["message"]["message_id"]
        data = callback.get("data", "")
        callback_id = callback["id"]

        if not self._authorized(chat_id):
            await self._client.answer_callback_query(callback_id, "Нет доступа.")
            return

        if data.startswith("mode:"):
            new_mode = data.split(":", 1)[1]
            self.settings.mode = new_mode
            self._storage.save_settings(self.settings)
            await self._client.answer_callback_query(callback_id, f"Режим: {new_mode}")
            await self._client.edit_message_text(
                chat_id, message_id, f"Режим установлен: {new_mode}", reply_markup=MODE_KEYBOARD
            )
        else:
            await self._client.answer_callback_query(callback_id)
