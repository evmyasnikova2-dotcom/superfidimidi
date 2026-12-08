"""
Тонкая асинхронная обёртка над NyxGram Bot API.

ВАЖНО: здесь реализованы ТОЛЬКО методы, перечисленные в предоставленной
документации NyxGram Bot API (таблица "Поддерживаемые методы"):
  - getMe
  - getUpdates
  - setMyCommands
  - sendMessage
  - editMessageText
  - answerCallbackQuery
  - getMyStarBalance
  - getAvailableGifts
  - sendGift

Никакие другие методы (в частности — отдельного метода "upgradeGift" в
документации НЕТ) здесь не используются и не выдумываются.

Отдельное примечание про апгрейд подарка:
Документация утверждает, что NyxGram "повторяет официальный Telegram Bot API:
те же методы, параметры и ответы". В официальном Telegram Bot API отдельного
метода для улучшения (upgrade) подарка не существует — вместо этого у метода
sendGift есть необязательный параметр pay_for_upgrade (bool): если передать
True, бот дополнительно оплачивает апгрейд подарка в уникальный экземпляр
прямо в момент отправки. Эта обёртка пробует передавать этот параметр ровно
по той же логике, но это ПРЕДПОЛОЖЕНИЕ, основанное на заявленной (а не
подробно расписанной построчно) идентичности параметров — сам PDF с
документацией параметры конкретных методов не перечисляет. Если сервер
ответит ошибкой на этот параметр, модуль purchase_engine обязан честно
сообщить об этом, а не притворяться, что апгрейд прошёл.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger("nyxgram.api")


class NyxGramAPIError(RuntimeError):
    """Сервер вернул {"ok": false, ...}."""

    def __init__(self, method: str, error_code: int | None, description: str | None):
        self.method = method
        self.error_code = error_code
        self.description = description
        super().__init__(f"{method} -> error_code={error_code} description={description!r}")


@dataclass
class RateLimited(Exception):
    retry_after: float


class NyxGramClient:
    def __init__(self, bot_token: str, base_url: str, session: aiohttp.ClientSession):
        self._token = bot_token
        self._base_url = base_url.rstrip("/")
        self._session = session

    def _url(self, method: str) -> str:
        return f"{self._base_url}/bot{self._token}/{method}"

    async def _call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        payload = payload or {}
        url = self._url(method)
        try:
            async with self._session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status == 429:
                    body = await resp.json(content_type=None)
                    retry_after = float((body or {}).get("parameters", {}).get("retry_after", 2))
                    raise RateLimited(retry_after=retry_after)
                body = await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            raise NyxGramAPIError(method, None, f"сетевая ошибка: {exc}") from exc

        if not body or not body.get("ok"):
            raise NyxGramAPIError(
                method,
                (body or {}).get("error_code"),
                (body or {}).get("description"),
            )
        return body["result"]

    async def call_with_retry(
        self, method: str, payload: dict[str, Any] | None = None, max_retries: int = 5
    ) -> Any:
        attempt = 0
        while True:
            try:
                return await self._call(method, payload)
            except RateLimited as rl:
                attempt += 1
                if attempt > max_retries:
                    raise NyxGramAPIError(method, 429, "превышено число повторов после 429") from rl
                logger.warning("429 от %s, жду %.1f сек (попытка %d)", method, rl.retry_after, attempt)
                await asyncio.sleep(rl.retry_after)

    # ------------------------------------------------------------------ #
    # Методы бота
    # ------------------------------------------------------------------ #

    async def get_me(self) -> dict:
        return await self.call_with_retry("getMe")

    async def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        return await self.call_with_retry("getUpdates", payload, max_retries=2)

    async def set_my_commands(self, commands: list[dict]) -> bool:
        return await self.call_with_retry("setMyCommands", {"commands": commands})

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict | None = None,
        parse_mode: str | None = None,
    ) -> dict:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        return await self.call_with_retry("sendMessage", payload)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None
    ) -> dict:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self.call_with_retry("editMessageText", payload)

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> bool:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text
        return await self.call_with_retry("answerCallbackQuery", payload)

    async def get_my_star_balance(self) -> int | None:
        """
        Документация перечисляет getMyStarBalance среди поддерживаемых методов,
        но не описывает точную форму ответа. Пробуем несколько разумных ключей;
        если формат окажется другим — вернём None, а не выдуманное число.
        """
        result = await self.call_with_retry("getMyStarBalance")
        if isinstance(result, (int, float)):
            return int(result)
        if isinstance(result, dict):
            for key in ("star_count", "amount", "balance", "stars"):
                if key in result:
                    return int(result[key])
        logger.warning("Неожиданный формат ответа getMyStarBalance: %r", result)
        return None

    async def get_available_gifts(self) -> list[dict]:
        result = await self.call_with_retry("getAvailableGifts")
        if isinstance(result, dict) and "gifts" in result:
            return result["gifts"]
        if isinstance(result, list):
            return result
        logger.warning("Неожиданный формат ответа getAvailableGifts: %r", result)
        return []

    async def send_gift(
        self,
        chat_id: int,
        gift_id: str,
        pay_for_upgrade: bool = False,
        text: str | None = None,
    ) -> dict:
        payload: dict[str, Any] = {"chat_id": chat_id, "gift_id": gift_id}
        if pay_for_upgrade:
            payload["pay_for_upgrade"] = True
        if text:
            payload["text"] = text
        return await self.call_with_retry("sendGift", payload)
