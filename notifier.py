"""Простая отправка уведомлений владельцу бота + дублирование в лог на случай,
если OWNER_CHAT_ID ещё не настроен (чтобы ничего не терялось молча)."""

from __future__ import annotations

import logging

from .api_client import NyxGramAPIError, NyxGramClient

logger = logging.getLogger("nyxgram.notify")


class Notifier:
    def __init__(self, client: NyxGramClient, owner_chat_id: int | None):
        self._client = client
        self._owner_chat_id = owner_chat_id

    async def notify(self, text: str) -> None:
        logger.info("УВЕДОМЛЕНИЕ: %s", text)
        if self._owner_chat_id is None:
            return
        try:
            await self._client.send_message(self._owner_chat_id, text)
        except NyxGramAPIError as exc:
            logger.error("Не удалось отправить уведомление владельцу: %s", exc)
