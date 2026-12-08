"""
Логика принятия решений: покупать ли подарок, пытаться ли его улучшить,
и как это отражать в уведомлениях и истории.

Три режима (как в ТЗ):
  - FIRST_NUMBER:
        "Приоритет максимально раннего доступного номера" физически нельзя
        реализовать как параметр API — NyxGram/Telegram не позволяют запросить
        конкретный номер коллекционного подарка, номер присваивается сервером
        автоматически в момент апгрейда. Единственный доступный рычаг —
        реагировать на новый подарок максимально быстро, чтобы оказаться
        в начале очереди апгрейдов. Поэтому в этом режиме бот ведёт себя как
        AUTO_BUY_UPGRADE, но с минимальным интервалом опроса и явной пометкой
        в уведомлениях, что это не гарантирует конкретный номер.
  - AUTO_BUY: купить подарок, апгрейд не запускается.
  - AUTO_BUY_UPGRADE: купить и попытаться сразу заплатить за апгрейд
    (параметр pay_for_upgrade у sendGift — см. комментарий в api_client.py).
"""

from __future__ import annotations

import logging

from .api_client import NyxGramAPIError, NyxGramClient
from .storage import RuntimeSettings, Storage

logger = logging.getLogger("nyxgram.engine")


class PurchaseEngine:
    def __init__(
        self,
        client: NyxGramClient,
        storage: Storage,
        owner_chat_id: int | None,
        notify,
    ):
        self._client = client
        self._storage = storage
        self._owner_chat_id = owner_chat_id
        self._notify = notify  # async def notify(text: str)

    async def handle_new_gift(self, gift: dict, settings: RuntimeSettings) -> None:
        gift_id = str(gift.get("id"))
        star_count = gift.get("star_count")
        upgrade_star_count = gift.get("upgrade_star_count")  # может отсутствовать
        gift_type = str(gift.get("gift_type", gift.get("sticker", {}).get("emoji", "")) or "")

        self._storage.log("detected", gift_id, star_count=star_count, gift_type=gift_type)
        await self._notify(
            f"🎁 Новый подарок обнаружен: id={gift_id}, цена={star_count}⭐"
            + (f", апгрейд ещё +{upgrade_star_count}⭐" if upgrade_star_count else "")
        )

        if settings.gift_type_whitelist and gift_type not in settings.gift_type_whitelist:
            self._storage.log("skip_whitelist", gift_id, gift_type=gift_type)
            logger.info("Подарок %s пропущен: тип %r не в whitelist", gift_id, gift_type)
            return

        if not settings.auto_buy_enabled:
            self._storage.log("skip_autobuy_disabled", gift_id)
            return

        want_upgrade = settings.mode in ("AUTO_BUY_UPGRADE", "FIRST_NUMBER") and settings.auto_upgrade_enabled

        total_cost = int(star_count or 0) + (int(upgrade_star_count or 0) if want_upgrade else 0)
        if total_cost > settings.max_budget_stars:
            msg = (
                f"⛔ Подарок {gift_id} пропущен: стоимость {total_cost}⭐ "
                f"превышает установленный бюджет {settings.max_budget_stars}⭐."
            )
            self._storage.log("skip_budget", gift_id, total_cost=total_cost, budget=settings.max_budget_stars)
            await self._notify(msg)
            return

        balance = None
        try:
            balance = await self._client.get_my_star_balance()
        except NyxGramAPIError as exc:
            await self._notify(f"⚠️ Не удалось проверить баланс звёзд перед покупкой {gift_id}: {exc.description}")

        if balance is not None and balance < total_cost:
            msg = f"⛔ Недостаточно звёзд для покупки {gift_id}: нужно {total_cost}⭐, на балансе {balance}⭐."
            self._storage.log("skip_insufficient_funds", gift_id, needed=total_cost, balance=balance)
            await self._notify(msg)
            return

        await self._buy_and_maybe_upgrade(gift_id, want_upgrade, total_cost, settings)

    async def _buy_and_maybe_upgrade(
        self, gift_id: str, want_upgrade: bool, total_cost: int, settings: RuntimeSettings
    ) -> None:
        if self._owner_chat_id is None:
            await self._notify(
                "⚠️ OWNER_CHAT_ID не настроен — не знаю, кому отправлять купленный подарок. "
                "Покупка отменена. Укажите OWNER_CHAT_ID в .env (см. README)."
            )
            return

        if settings.dry_run:
            action = "покупка + апгрейд" if want_upgrade else "покупка"
            await self._notify(
                f"🧪 СИМУЛЯЦИЯ (dry-run): {action} подарка {gift_id} за {total_cost}⭐ "
                f"НЕ выполнена по-настоящему. Чтобы бот покупал реально, выключите DRY_RUN в .env."
            )
            self._storage.update_status(gift_id, "dry_run_simulated")
            self._storage.log("dry_run", gift_id, would_cost=total_cost, want_upgrade=want_upgrade)
            return

        self._storage.log("buy_attempt", gift_id, want_upgrade=want_upgrade, cost=total_cost)
        try:
            result = await self._client.send_gift(
                chat_id=self._owner_chat_id,
                gift_id=gift_id,
                pay_for_upgrade=want_upgrade,
            )
        except NyxGramAPIError as exc:
            self._storage.update_status(gift_id, "buy_failed")
            self._storage.log("buy_fail", gift_id, error_code=exc.error_code, description=exc.description)
            await self._notify(f"❌ Покупка подарка {gift_id} не удалась: {exc.description}")
            return

        self._storage.update_status(gift_id, "bought")
        self._storage.log("buy_ok", gift_id, result=result)
        await self._notify(f"✅ Подарок {gift_id} куплен за {total_cost}⭐.")

        if not want_upgrade:
            return

        # Проверяем, действительно ли апгрейд произошёл (а не молча проигнорирован сервером).
        upgraded = self._result_indicates_upgrade(result)
        if upgraded is True:
            self._storage.update_status(gift_id, "upgraded")
            self._storage.log("upgrade_ok", gift_id, result=result)
            await self._notify(f"⭐️ Подарок {gift_id} успешно улучшен (уникальный экземпляр).")
        elif upgraded is False:
            self._storage.update_status(gift_id, "upgrade_failed")
            self._storage.log(
                "upgrade_fail", gift_id,
                reason="сервер принял pay_for_upgrade, но в ответе нет признаков апгрейда",
                result=result,
            )
            await self._notify(
                f"⚠️ Подарок {gift_id} куплен, но подтверждения апгрейда в ответе сервера НЕТ. "
                f"Возможно, NyxGram не поддерживает pay_for_upgrade на практике — "
                f"проверьте подарок вручную в приложении."
            )
        else:
            self._storage.log("upgrade_unknown", gift_id, result=result)
            await self._notify(
                f"ℹ️ Подарок {gift_id} куплен с запросом на апгрейд, но по ответу сервера "
                f"нельзя однозначно понять, применился ли апгрейд. Проверьте вручную."
            )

    @staticmethod
    def _result_indicates_upgrade(result) -> bool | None:
        """
        Пытаемся честно определить по ответу sendGift, применился ли апгрейд.
        Документация не описывает точную структуру ответа, поэтому если не можем
        понять — возвращаем None (а не выдумываем "да").
        """
        if isinstance(result, dict):
            for key in ("is_upgraded", "upgraded", "unique"):
                if key in result:
                    return bool(result[key])
            gift_obj = result.get("gift") if isinstance(result.get("gift"), dict) else None
            if gift_obj and "unique_gift" in gift_obj:
                return gift_obj["unique_gift"] is not None
        return None
