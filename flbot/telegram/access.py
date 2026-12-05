"""Доступ к боту: владелец, заявки, одобренные и заблокированные пользователи."""

from __future__ import annotations

import time

from aiogram import BaseMiddleware

OWNER_KEY = "owner_chat_id"
USERS_KEY = "users"
PENDING = "pending"
APPROVED = "approved"
BLOCKED = "blocked"
PROMPT_COOLDOWN = 60  # секунд между повторными просьбами запросить доступ


class AccessGuard(BaseMiddleware):
    """Первый написавший — владелец. Остальные работают только после его одобрения: по заявке
    или, когда задана цена входа (PAYMENT_TEXT), после оплаты — заявку «Я оплатил» владелец
    подтверждает сам, сверившись с поступлением."""

    def __init__(self, app) -> None:
        self.app = app
        self._prompted: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        from flbot.telegram.keyboards import request_access_keyboard

        user = event.from_user
        app = self.app
        if user is None or user.is_bot:
            return
        if app.owner_id is None:
            app.owner_id = user.id
            await app.db.kv_set(OWNER_KEY, user.id)
            await app.on_owner_set()
        if user.id == app.owner_id:
            return await handler(event, data)
        chat_id = user.id
        # Кнопку «Запросить доступ» пропускаем к обработчику: без неё заявку не оставить.
        if getattr(event, "data", None) and str(event.data).startswith("req:"):
            return await handler(event, data)
        users = await app.db.kv_get(USERS_KEY, {})
        status = (users.get(str(chat_id)) or {}).get("status")
        if status == APPROVED:
            return await handler(event, data)
        if status == BLOCKED:
            await app.say(chat_id, "🚫 Доступ к боту закрыт владельцем.")
            return
        if status == PENDING:
            await app.say(chat_id, "⏳ Заявка уже у владельца — ждите ответа.")
            return
        if time.monotonic() - self._prompted.get(chat_id, 0) < PROMPT_COOLDOWN:
            return
        self._prompted[chat_id] = time.monotonic()
        offer = app.access_offer(chat_id)
        await app.say(
            chat_id,
            offer
            or (
                "🔒 Это личный бот: он работает только для тех, кому владелец открыл доступ.\n"
                "Нажмите кнопку ниже — владельцу придёт заявка."
            ),
            reply_markup=request_access_keyboard(chat_id, paid=bool(offer)),
        )


async def request_access(db, user_id: int, name: str) -> bool:
    """Заявка на доступ. False — если она уже подана или доступ уже открыт."""
    users = await db.kv_get(USERS_KEY, {})
    if (users.get(str(user_id)) or {}).get("status") in {PENDING, APPROVED}:
        return False
    users[str(user_id)] = {"name": name, "status": PENDING}
    await db.kv_set(USERS_KEY, users)
    return True


async def decide_access(db, user_id: str, action: str) -> str | None:
    """Решение владельца: approve — пустить, block — закрыть доступ, deny — убрать из списка."""
    users = await db.kv_get(USERS_KEY, {})
    info = users.get(user_id)
    if info is None:
        return None
    if action == "deny":
        users.pop(user_id, None)
        status = None
    elif action in {"approve", "block"}:
        status = APPROVED if action == "approve" else BLOCKED
        info["status"] = status
    else:
        return None
    await db.kv_set(USERS_KEY, users)
    return status


async def approved_ids(db) -> list[int]:
    users = await db.kv_get(USERS_KEY, {})
    return [int(key) for key, info in users.items() if (info or {}).get("status") == APPROVED]
