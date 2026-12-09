"""Доменные объекты бота."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

CURRENCY_SYMBOLS = {"RUB": "₽", "USD": "$", "EUR": "€", "BYN": "Br", "KZT": "₸"}

# Сколько времени заказ считается живым после того, как биржа показывала его в последний раз.
# Биржи убирают из выдачи закрытые заказы и те, где нашли исполнителя; круг скана идёт 4–5 минут,
# часа хватает с запасом на перезапуск бота и одну-две неудачные загрузки каталога.
LIVE_WINDOW_SEC = 60 * 60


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
    # Когда заказ в последний раз видели в выдаче биржи. fetched_at — первое знакомство, это —
    # свежесть: заказ пропал из выдачи — значит, закрыт или исполнителя нашли.
    seen_at: datetime | None = None
    is_vacancy: bool = False
    # None — адаптер не знает; иначе — бесплатен ли отклик для аккаунта без платного статуса.
    free_to_reply: bool | None = None
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)

    def gone(self, seen_ok: datetime | None) -> bool:
        """Биржа перестала показывать заказ — откликаться поздно.

        seen_ok — когда биржу в последний раз удалось прочитать; None — не читалась, и тогда
        «давно не видели» ничего не значит.
        """
        if self.seen_at is None or seen_ok is None:
            return False
        last = self.seen_at if self.seen_at.tzinfo else self.seen_at.replace(tzinfo=UTC)
        return (seen_ok - last).total_seconds() > LIVE_WINDOW_SEC

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.external_id}"

    @property
    def text(self) -> str:
        """Весь текст заказа — по нему работают фильтры."""
        return f"{self.title}\n{self.description}"

    @property
    def files(self) -> list[dict]:
        """Файлы, приложенные к заказу на бирже: [{name, url, size}]."""
        return [item for item in (self.raw.get("files") or []) if isinstance(item, dict)]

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

    @property
    def offer_price(self) -> float | None:
        """Какую цену назвать в отклике: чуть выше желаемой заказчиком, но не выше нижней трети диапазона.

        Самая низкая цена выглядит как демпинг, а у верхней трети шансов меньше. Надбавка — до 15%
        диапазона и не больше четверти желаемой цены, округлена до красивого числа.
        """
        low, high = self.budget_min, self.budget_max
        if low is None:
            return high
        if high is None or high <= low:
            return low
        step = 100 if high < 10_000 else 500 if high < 100_000 else 1000
        bump = min((high - low) * 0.15, low * 0.25)
        return float(min(high, low + math.ceil(bump / step) * step))


def _amount(value: float) -> str:
    return f"{value:_.0f}".replace("_", "\u00a0")
