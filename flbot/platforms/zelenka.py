"""Zelenka.work — биржа микрозаданий (регистрации, отзывы, соцсети).

Публичный JSON-API без входа: backend.zelenka.work/api/v1/tasks?page=N.
Большинство заданий — накрутки и регистрации: такие режет стоп-лист конвейера,
адаптер просто отдаёт всё в общий поток — решают фильтры и модель.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

import httpx

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter, PlatformError
from flbot.platforms.http_utils import BROWSER_UA, HttpClient

API = "https://backend.zelenka.work/api/v1/tasks"
HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "application/json",
    "Origin": "https://zelenka.work",
    "Referer": "https://zelenka.work/",
}


def _amount(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_task(item: dict) -> Order | None:
    """Запись фида → заказ. None, если задание скрыто или без номера."""
    task_id = str(item.get("task_id") or "")
    if not task_id:
        return None
    status = (item.get("status") or {}).get("value")
    if status and status != "enabled":
        return None
    task_type = item.get("type") or {}
    created = item.get("created_at")
    try:
        published = datetime.fromisoformat(created) if created else None
    except ValueError:
        published = None
    award = _amount(item.get("executor_award"))
    return Order(
        platform=ZelenkaAdapter.id,
        external_id=task_id,
        title=str(item.get("title") or "")[:200],
        description=str(item.get("description") or "").strip(),
        url=f"https://zelenka.work/tasks/{task_id}",
        budget_min=award,
        budget_max=award,
        currency="RUB" if award is not None else None,
        category=str(task_type.get("name") or ""),
        published_at=published.astimezone(UTC) if published and published.tzinfo else published,
        free_to_reply=True,
        raw={"minutes_to_complete": (item.get("time_to_complete") or {}).get("minutes")},
    )


class ZelenkaAdapter(PlatformAdapter):
    id: ClassVar[str] = "zelenka"
    title: ClassVar[str] = "Zelenka.work"

    def __init__(self, http: HttpClient, pages: int = 2) -> None:
        super().__init__(http)
        self.pages = max(1, pages)

    async def fetch_orders(self) -> list[Order]:
        orders: list[Order] = []
        seen: set[str] = set()
        client = self.http._client  # заголовки Origin/Referer — часть контракта API биржи
        for number in range(1, self.pages + 1):
            try:
                response = await client.get(API if number == 1 else f"{API}?page={number}", headers=HEADERS)
            except httpx.HTTPError as exc:
                raise PlatformError(f"Zelenka: фид не ответил ({exc.__class__.__name__})") from exc
            if response.status_code != 200:
                raise PlatformError(f"Zelenka: HTTP {response.status_code}")
            try:
                payload = response.json()["data"]["items"]
            except (ValueError, KeyError) as exc:
                raise PlatformError("Zelenka: ответ не похож на фид заданий") from exc
            for item in payload:
                order = parse_task(item)
                if order is not None and order.key not in seen:
                    seen.add(order.key)
                    orders.append(order)
        return orders
