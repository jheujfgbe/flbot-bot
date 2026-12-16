"""Счётчики за сутки и итоги — для вечерней сводки и цифр недели.

Хранятся одним значением в kv: счётчик за сегодня, закрывшиеся сутки (история) и всего с начала.
Граница суток — Москва: у владельца и пользователей бот живёт по московскому времени.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=3))  # день считаем по Москве: фиксированный сдвиг, без zoneinfo
# Что считаем: показано заказов · отправлено откликов · из них «Молнией» · выполнено работ
FIELDS = ("shown", "sent", "auto", "jobs")
KEEP_DAYS = 60
KEY = "stats"


def today() -> str:
    return datetime.now(TZ).strftime("%Y%m%d")


class Stats:
    def __init__(self, db) -> None:
        self.db = db
        # Счётчик читается и пишется в два шага. Список заказов и ушедший авто-отклик считаются
        # одновременно, и без очереди второй успевал прочитать счётчик до записи первого — один
        # из двух терялся (16.12.2026: авто-отклик ушёл, а в цифрах дня его не было).
        self._lock = asyncio.Lock()

    async def _rolled(self) -> dict:
        """Счётчики с закрытыми сутками: первый заход в новый день убирает вчерашние в историю."""
        data = await self.db.kv_get(KEY, {})
        if data.get("day") != today():
            if data.get("day"):
                counts = data.get("today", {})
                closed = {"day": data["day"], **{field: counts.get(field, 0) for field in FIELDS}}
                history = [item for item in data.get("history", []) if item.get("day") != data["day"]]
                history.append(closed)
                data["history"] = sorted(history, key=lambda item: item["day"])[-KEEP_DAYS:]
            data["day"], data["today"] = today(), {}
        return data

    async def bump(self, field: str, amount: int = 1) -> None:
        """Прибавить к счётчику за сегодня и к итогу."""
        if amount <= 0:
            return
        async with self._lock:
            data = await self._rolled()
            for part in ("today", "total"):
                counters = data.setdefault(part, {})
                counters[field] = counters.get(field, 0) + amount
            await self.db.kv_set(KEY, data)

    async def snapshot(self) -> dict:
        """Вчера, последние семь дней и всего — нули там, где счётчиков не было."""
        data = await self._rolled()
        history = {item.get("day"): item for item in data.get("history", [])}
        today_counts = data.get("today", {})
        now = datetime.now(TZ)
        week_days = [(now - timedelta(days=shift)).strftime("%Y%m%d") for shift in range(1, 8)]
        yesterday = history.get((now - timedelta(days=1)).strftime("%Y%m%d"), {})
        return {
            "today": {field: today_counts.get(field, 0) for field in FIELDS},
            "yesterday": {field: yesterday.get(field, 0) for field in FIELDS},
            "week": {
                field: today_counts.get(field, 0)
                + sum(history.get(day, {}).get(field, 0) for day in week_days)
                for field in FIELDS
            },
            "total": {field: data.get("total", {}).get(field, 0) for field in FIELDS},
        }
