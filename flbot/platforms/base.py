"""Общий контракт адаптеров бирж.

Адаптер обязан уметь читать заказы. Отправка отклика и переписка — по возможности:
если биржа их не поддерживает, бот присылает готовый текст отклика для ручной вставки.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from flbot.models import Order
from flbot.platforms.http_utils import HttpClient


class PlatformError(Exception):
    """Биржа не отдала заказы: сеть, капча, изменившаяся разметка."""


class NoSession(PlatformError):
    """Входа на биржу у этого аккаунта нет вовсе — не сбой: читать нечем, тревожить не о чем.

    Биржа лишь изредка проверяет, не появился ли вход, и пишет об этом в строку статуса."""


class PlatformAdapter(ABC):
    id: ClassVar[str]
    title: ClassVar[str]
    can_reply: ClassVar[bool] = False
    # Биржа умеет быстрый обход: только самое новое — чтобы замечать заказы через минуту-две,
    # а не ждать полного обхода. Остальные биржи читаются только полным обходом.
    quick: ClassVar[bool] = False

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    @abstractmethod
    async def fetch_orders(self) -> list[Order]:
        """Возвращает заказы, которые биржа показывает прямо сейчас."""
