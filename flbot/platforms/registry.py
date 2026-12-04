"""Реестр адаптеров бирж: собирает заказы и переживает падение отдельной биржи."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter
from flbot.platforms.flru import FlruAdapter
from flbot.platforms.freelancercom import FreelancerAdapter
from flbot.platforms.http_utils import HttpClient
from flbot.platforms.kwork import KworkAdapter
from flbot.platforms.mql5 import Mql5Adapter
from flbot.platforms.tg_channels import TelegramChannelsAdapter
from flbot.platforms.workzilla import WorkzillaAdapter
from flbot.platforms.zelenka import ZelenkaAdapter

MAX_BACKOFF = timedelta(minutes=60)


@dataclass
class PlatformStatus:
    adapter: PlatformAdapter
    failures: int = 0
    retry_at: datetime | None = None
    error: str | None = None
    last_count: int | None = None

    def available(self, now: datetime) -> bool:
        return self.retry_at is None or now >= self.retry_at

    def line(self, now: datetime) -> str:
        title = self.adapter.title
        if self.last_count == 0 and isinstance(self.adapter, TelegramChannelsAdapter):
            return f"· {title}: каналы не заданы (telegram_channels в config/settings.yaml)"
        if self.retry_at is not None and self.retry_at > now:
            wait = self.retry_at - now
            minutes = max(1, int(wait.total_seconds() // 60))
            return f"· {title}: пауза на {minutes} мин после ошибки — {self.error}"
        count = f"{self.last_count} заказов" if self.last_count is not None else "ещё не опрашивалась"
        return f"· {title}: {count}"


class Registry:
    def __init__(
        self,
        http: HttpClient,
        channels: list[str] | None = None,
        kwork_catalog: dict[int, int] | None = None,
        *,
        freelancer_pages: int = 3,
        mql5_pages: int = 2,
        workzilla_profile: Path | None = None,
        workzilla_token: str = "",
        zelenka_pages: int = 2,
    ) -> None:
        self.http = http
        self.statuses = {}
        workzilla = (
            [WorkzillaAdapter(http, workzilla_profile, workzilla_token)]
            if workzilla_profile is not None
            else []
        )
        for adapter in (
            FlruAdapter(http),
            KworkAdapter(http, kwork_catalog),
            TelegramChannelsAdapter(http, channels or []),
            Mql5Adapter(http, pages=mql5_pages),
            FreelancerAdapter(http, pages=freelancer_pages),
            ZelenkaAdapter(http, pages=zelenka_pages),
            *workzilla,
        ):
            self.statuses[adapter.id] = PlatformStatus(adapter)

    async def fetch_orders(self) -> list[Order]:
        """Заказы со всех бирж, которые сейчас в строю. Упавшая биржа получает паузу."""
        now = datetime.now(UTC)
        active = [status for status in self.statuses.values() if status.available(now)]
        results = await asyncio.gather(
            *(status.adapter.fetch_orders() for status in active), return_exceptions=True
        )
        orders: list[Order] = []
        for status, result in zip(active, results, strict=True):
            if isinstance(result, BaseException):
                status.failures += 1
                status.error = str(result)[:200]
                status.retry_at = now + min(timedelta(minutes=5 * 2 ** (status.failures - 1)), MAX_BACKOFF)
            else:
                status.failures = 0
                status.retry_at = None
                status.error = None
                status.last_count = len(result)
                orders.extend(result)
        return orders

    def report(self) -> str:
        now = datetime.now(UTC)
        return "\n".join(status.line(now) for status in self.statuses.values())
