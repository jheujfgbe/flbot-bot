"""Доступ к боту: владелец, заявки, подписка, одобренные и заблокированные пользователи."""

from __future__ import annotations

import calendar
import time
from datetime import datetime, timedelta, timezone

from aiogram import BaseMiddleware

OWNER_KEY = "owner_chat_id"
USERS_KEY = "users"
PENDING = "pending"
APPROVED = "approved"
BLOCKED = "blocked"
PROMPT_COOLDOWN = 60  # секунд между повторными просьбами запросить доступ

SUBSCRIPTION_MONTHS = 1  # сколько месяцев добавляет одна оплата
REMIND_BEFORE = 3 * 24 * 3600  # за столько секунд до конца подписки напомнить о продлении
TZ = timezone(timedelta(hours=3))  # день считаем по Москве: подписка гаснет в конце суток
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
MONTHS_SHORT = "янв фев мар апр май июн июл авг сен окт ноя дек".split()
RENEW = "renew"  # подписчик сообщил об оплате продления — ждёт решения владельца


def subscription_end(start: float | None = None, months: int = SUBSCRIPTION_MONTHS) -> float:
    """Конец оплаченного срока — последняя секунда суток через N месяцев (31 января → 28 февраля)."""
    moment = datetime.fromtimestamp(time.time() if start is None else start, TZ)
    month = moment.month - 1 + months
    year, month = moment.year + month // 12, month % 12 + 1
    paid_through = datetime(year, month, min(moment.day, calendar.monthrange(year, month)[1]), tzinfo=TZ)
    return (paid_through + timedelta(days=1)).timestamp() - 1


def extended_until(previous: float | None, now: float | None = None) -> float:
    """Окончание после новой оплаты: оплаченное время не сгорает — месяц добавляется к более
    поздней из двух дат: прежнего конца подписки и текущего момента."""
    moment = time.time() if now is None else now
    return subscription_end(max(previous or 0, moment))


def until_text(until: float) -> str:
    """День, до которого действует подписка: «6 января 2027» (год — только если не текущий)."""
    day = datetime.fromtimestamp(until, TZ)
    year = f" {day.year}" if day.year != datetime.now(TZ).year else ""
    return f"{day.day} {MONTHS[day.month - 1]}{year}"


def until_short(until: float) -> str:
    day = datetime.fromtimestamp(until, TZ)
    return f"{day.day} {MONTHS_SHORT[day.month - 1]}"


def subscribed(info: dict | None, now: float | None = None) -> bool:
    """Доступ открыт, и оплаченный срок (если он есть) ещё не кончился."""
    if (info or {}).get("status") != APPROVED:
        return False
    until = (info or {}).get("until")
    return until is None or until >= (time.time() if now is None else now)


def days_left(until: float, now: float | None = None) -> int:
    """Сколько суток осталось у подписки — для напоминания."""
    moment = datetime.fromtimestamp(time.time() if now is None else now, TZ)
    end = datetime.fromtimestamp(until, TZ)
    return max(0, (end.date() - moment.date()).days)


def plural_days(count: int) -> str:
    """«3 дня», «1 день», «5 дней» — согласование с числом."""
    if count % 10 == 1 and count % 100 != 11:
        return "день"
    return "дня" if count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14} else "дней"


class AccessGuard(BaseMiddleware):
    """Первый написавший — владелец. Остальные работают только после его одобрения: по заявке
    или, когда задана цена подписки (PAYMENT_TEXT), после оплаты — «Я оплатил» владелец
    подтверждает сам, сверившись с поступлением, и доступ открывается на месяц."""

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
        info = users.get(str(chat_id)) or {}
        status = info.get("status")
        if subscribed(info):
            return await handler(event, data)
        if status == BLOCKED:
            await app.say(chat_id, "🚫 Доступ к боту закрыт владельцем.")
            return
        if status == PENDING:
            await app.say(chat_id, "⏳ Заявка уже у владельца — ждите ответа.")
            return
        offer = app.access_offer(chat_id)
        if status == APPROVED:  # подписка кончилась, пока бот молчал
            if info.get(RENEW):
                await app.say(chat_id, "⏳ Продление на проверке у владельца — дождись сообщения.")
                return
            if time.monotonic() - self._prompted.get(chat_id, 0) < PROMPT_COOLDOWN:
                return
            self._prompted[chat_id] = time.monotonic()
            await app.say(
                chat_id,
                "⏳ <b>Подписка закончилась</b> — заказы и отклики приостановлены. Продли её, "
                "и бот продолжит работать.\n\n" + offer,
                reply_markup=request_access_keyboard(chat_id, paid=True),
            )
            return
        if time.monotonic() - self._prompted.get(chat_id, 0) < PROMPT_COOLDOWN:
            return
        self._prompted[chat_id] = time.monotonic()
        await app.say(
            chat_id,
            offer
            or (
                "🔒 Это личный бот: он работает только для тех, кому владелец открыл доступ.\n"
                "Нажмите кнопку ниже — владельцу придёт заявка."
            ),
            reply_markup=request_access_keyboard(chat_id, paid=bool(offer)),
        )


async def access_info(db, user_id: int | str) -> dict:
    """Запись о пользователе в списке доступа; {} — его там нет."""
    return (await db.kv_get(USERS_KEY, {})).get(str(user_id)) or {}


async def request_access(db, user_id: int, name: str, handle: str = "") -> str | None:
    """Заявка: новичок просит доступ, подписчик — продление. None — заявка уже рассматривается.

    Подписчик, оплативший продление, не теряет доступ, пока владелец сверяется с поступлением:
    статус остаётся approved, ставится пометка renew.
    """
    users = await db.kv_get(USERS_KEY, {})
    info = users.get(str(user_id)) or {}
    if info.get("status") == PENDING or info.get(RENEW):
        return None
    if info.get("status") == APPROVED:
        info.update({"name": name, "handle": handle, RENEW: True})
        kind = "renew"
    else:
        info = {"name": name, "handle": handle, "status": PENDING}
        kind = "request"
    users[str(user_id)] = info
    await db.kv_set(USERS_KEY, users)
    return kind


async def decide_access(
    db, user_id: str, action: str, *, paid: bool = False, now: float | None = None
) -> dict | None:
    """Решение владельца. Возвращает запись о пользователе; {} — он убран из списка;
    None — такого пользователя нет или действие неизвестно.

    approve при paid=True открывает или продлевает подписку; deny по заявке на продление
    снимает только пометку renew — отказом нельзя отобрать уже оплаченное.
    """
    users = await db.kv_get(USERS_KEY, {})
    info = users.get(user_id)
    if info is None:
        return None
    if action == "deny":
        paid_still = info.get("status") == APPROVED and (info.get(RENEW) or subscribed(info, now))
        if paid_still:  # и от кнопки «Отказать» из старого сообщения подписчик не пропадёт
            info.pop(RENEW, None)
        else:
            users.pop(user_id, None)
            info = {}
    elif action in {"approve", "block"}:
        if action == "approve":
            info["status"] = APPROVED
            if paid:
                info["until"] = extended_until(info.get("until"), now)
            for flag in (RENEW, "reminded", "expired"):
                info.pop(flag, None)
        else:
            info["status"] = BLOCKED
            info.pop(RENEW, None)
    else:
        return None
    await db.kv_set(USERS_KEY, users)
    return info


async def approved_ids(db, now: float | None = None) -> list[int]:
    """Кому уходят дайджесты: доступ открыт, и подписка не кончилась."""
    users = await db.kv_get(USERS_KEY, {})
    return [int(key) for key, info in users.items() if subscribed(info, now)]


async def due_subscriptions(db, now: float | None = None) -> list[tuple[int, str, dict]]:
    """О ком пора сказать: («remind», подписка кончается) и («expire», кончилась).
    Помечает записи сразу и сохраняет — после перезапуска сообщение не уйдёт вторым разом."""
    now = time.time() if now is None else now
    users = await db.kv_get(USERS_KEY, {})
    due = []
    changed = False
    for key, info in users.items():
        info = info or {}
        until = info.get("until")
        if until is None or info.get("status") != APPROVED:
            continue
        if not subscribed(info, now):
            if not info.get("expired"):
                info["expired"] = True
                due.append((int(key), "expire", info))
                changed = True
        elif not info.get("reminded") and not info.get(RENEW) and until - now <= REMIND_BEFORE:
            info["reminded"] = True
            due.append((int(key), "remind", info))
            changed = True
    if changed:
        await db.kv_set(USERS_KEY, users)
    return due
