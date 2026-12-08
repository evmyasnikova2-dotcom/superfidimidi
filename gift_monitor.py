"""
Цикл мониторинга: опрашивает getAvailableGifts с минимальным интервалом,
определяет новые (ещё не виденные) подарки и передаёт их в PurchaseEngine.

Требование "не допускать повторной обработки одного и того же подарка"
реализовано через Storage.is_known/mark_seen (SQLite, переживает рестарт).
"""

from __future__ import annotations

import asyncio
import logging

from .api_client import NyxGramAPIError, NyxGramClient
from .purchase_engine import PurchaseEngine
from .storage import Storage

logger = logging.getLogger("nyxgram.monitor")


class GiftMonitor:
    def __init__(
        self,
        client: NyxGramClient,
        storage: Storage,
        engine: PurchaseEngine,
        poll_interval_seconds: float,
        get_settings,  # callable -> RuntimeSettings (актуальные настройки на момент вызова)
        notify,
    ):
        self._client = client
        self._storage = storage
        self._engine = engine
        self._poll_interval = poll_interval_seconds
        self._get_settings = get_settings
        self._notify = notify
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True

    async def run(self) -> None:
        logger.info("Монитор подарков запущен, интервал опроса: %.2fс", self._poll_interval)
        consecutive_errors = 0
        while not self._stopped:
            loop_started = asyncio.get_event_loop().time()
            try:
                gifts = await self._client.get_available_gifts()
                consecutive_errors = 0
            except NyxGramAPIError as exc:
                consecutive_errors += 1
                logger.error("Ошибка getAvailableGifts: %s", exc)
                self._storage.log("error", action_detail="get_available_gifts_failed", description=exc.description)
                if consecutive_errors in (1, 5, 20):  # не спамим уведомлениями при повторяющейся ошибке
                    await self._notify(f"⚠️ Ошибка при опросе подарков: {exc.description}")
                await asyncio.sleep(min(self._poll_interval * consecutive_errors, 30))
                continue

            settings = self._get_settings()
            new_gifts = [g for g in gifts if not self._storage.is_known(str(g.get("id")))]

            for gift in new_gifts:
                gift_id = str(gift.get("id"))
                self._storage.mark_seen(gift_id)
                try:
                    await self._engine.handle_new_gift(gift, settings)
                except Exception:  # noqa: BLE001 - не даём одному сбою убить весь цикл мониторинга
                    logger.exception("Необработанная ошибка при обработке подарка %s", gift_id)
                    self._storage.log("error", gift_id, action_detail="handle_new_gift_exception")
                    await self._notify(f"⚠️ Внутренняя ошибка при обработке подарка {gift_id}, см. логи.")

            elapsed = asyncio.get_event_loop().time() - loop_started
            sleep_for = max(0.0, self._poll_interval - elapsed)
            await asyncio.sleep(sleep_for)
