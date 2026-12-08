"""
Точка сборки: создаёт все компоненты и запускает два параллельных цикла:
  1) обработка команд пользователя (long polling getUpdates);
  2) мониторинг и автопокупка/апгрейд подарков.

Требование "восстановление работы после перезапуска": офсет getUpdates и
runtime-настройки хранятся в SQLite (storage.py) и подхватываются при старте;
уже виденные подарки тоже не обрабатываются повторно после рестарта.
"""

from __future__ import annotations

# Позволяет запускать main.py как из корня проекта, так и напрямую
# через путь bot/main.py в панели хостинга.
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "bot"


import asyncio
import logging
import signal

import aiohttp

from .api_client import NyxGramAPIError, NyxGramClient
from .commands import CommandRouter
from .config import Config, ConfigError
from .gift_monitor import GiftMonitor
from .notifier import Notifier
from .purchase_engine import PurchaseEngine
from .storage import RuntimeSettings, Storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("nyxgram.main")


async def updates_loop(client: NyxGramClient, storage: Storage, router: CommandRouter, stop_event: asyncio.Event):
    offset = storage.get_updates_offset()
    logger.info("Цикл команд запущен (offset=%s)", offset)
    while not stop_event.is_set():
        try:
            updates = await client.get_updates(offset, timeout=25)
        except NyxGramAPIError as exc:
            logger.error("Ошибка getUpdates: %s", exc)
            await asyncio.sleep(3)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            storage.save_updates_offset(offset)
            try:
                await router.handle_update(update)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка при обработке апдейта %r", update)


async def run() -> None:
    try:
        config = Config.load()
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}")
        return

    storage = Storage(db_path="nyxgram_bot.sqlite3")

    defaults = RuntimeSettings(
        dry_run=config.dry_run,
        mode=config.mode,
        max_budget_stars=config.max_budget_stars,
        gift_type_whitelist=config.gift_type_whitelist,
        auto_buy_enabled=True,
        auto_upgrade_enabled=True,
    )
    settings = storage.load_settings(defaults)

    async with aiohttp.ClientSession() as session:
        client = NyxGramClient(config.bot_token, config.api_base_url, session)

        try:
            me = await client.get_me()
        except NyxGramAPIError as exc:
            print(
                f"Не удалось подключиться к NyxGram API (getMe): {exc}\n"
                f"Проверьте BOT_TOKEN и API_BASE_URL в .env."
            )
            return
        logger.info("Бот авторизован как: %s", me)

        try:
            await client.set_my_commands(
                [
                    {"command": "start", "description": "Запуск / показать chat_id"},
                    {"command": "status", "description": "Текущие настройки и баланс"},
                    {"command": "mode", "description": "Выбрать режим работы"},
                    {"command": "autobuy", "description": "on|off — автопокупка"},
                    {"command": "autoupgrade", "description": "on|off — автоапгрейд"},
                    {"command": "dryrun", "description": "on|off — тестовый режим"},
                    {"command": "budget", "description": "Установить бюджет на покупку"},
                    {"command": "whitelist", "description": "Фильтр типов подарков"},
                    {"command": "balance", "description": "Баланс звёзд"},
                    {"command": "history", "description": "Последние операции"},
                    {"command": "help", "description": "Список команд"},
                ]
            )
        except NyxGramAPIError as exc:
            logger.warning("Не удалось установить список команд (не критично): %s", exc)

        notifier = Notifier(client, config.owner_chat_id)
        engine = PurchaseEngine(client, storage, config.owner_chat_id, notifier.notify)
        monitor = GiftMonitor(
            client, storage, engine,
            poll_interval_seconds=config.poll_interval_seconds,
            get_settings=lambda: settings,
            notify=notifier.notify,
        )
        router = CommandRouter(client, storage, config.owner_chat_id, settings)

        if config.owner_chat_id is None:
            logger.warning(
                "OWNER_CHAT_ID не задан. Напишите боту /start в NyxGram, чтобы узнать chat_id, "
                "затем впишите его в .env и перезапустите бота — без этого бот не сможет "
                "ни покупать подарки, ни присылать уведомления."
            )

        await notifier.notify(
            f"🤖 Бот запущен. Режим: {settings.mode}. "
            f"Dry-run: {'да' if settings.dry_run else 'НЕТ — реальные покупки включены'}."
        )

        stop_event = asyncio.Event()

        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass  # Windows не поддерживает add_signal_handler для некоторых сигналов

        monitor_task = asyncio.create_task(monitor.run())
        updates_task = asyncio.create_task(updates_loop(client, storage, router, stop_event))

        await stop_event.wait()
        logger.info("Останавливаюсь...")
        monitor.stop()
        updates_task.cancel()
        await asyncio.gather(monitor_task, updates_task, return_exceptions=True)


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
