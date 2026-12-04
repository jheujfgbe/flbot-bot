"""Доменные объекты бота."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

CURRENCY_SYMBOLS = {"RUB": "₽", "USD": "$", "EUR": "€", "BYN": "Br", "KZT": "₸"}


class Order(BaseModel):
    """Заказ с биржи в едином для всех адаптеров виде."""

    platform: str
    external_id: str
    title: str
    description: str = ""
    url: str = ""
    budget_min: float | None = None
    budget_max: float | None = None
    currency: str | None = None
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    client_name: str = ""
    published_at: datetime | None = None
    # Когда заказ впервые увидели: у Kwork нет даты публикации, сортируем по этому времени.
    fetched_at: datetime | None = None
    is_vacancy: bool = False
    # None — адаптер не знает; иначе — бесплатен ли отклик для аккаунта без платного статуса.
    free_to_reply: bool | None = None
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.external_id}"

    @property
    def text(self) -> str:
        """Весь текст заказа — по нему работают фильтры."""
        return f"{self.title}\n{self.description}"

    @property
    def budget(self) -> float | None:
        """Верхняя граница бюджета, а если её нет — нижняя."""
        return self.budget_max if self.budget_max is not None else self.budget_min

    @property
    def budget_text(self) -> str:
        symbol = CURRENCY_SYMBOLS.get(self.currency or "", "")
        if self.budget_min is not None and self.budget_max is not None and self.budget_min != self.budget_max:
            value = f"от {_amount(self.budget_min)} до {_amount(self.budget_max)}"
        elif self.budget is not None:
            value = _amount(self.budget)
        else:
            return "бюджет не указан"
        return f"{value} {symbol}".strip()


def _amount(value: float) -> str:
    return f"{value:_.0f}".replace("_", "\u00a0")
