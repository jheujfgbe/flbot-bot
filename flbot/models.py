"""Доменные объекты бота."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

CURRENCY_SYMBOLS = {"RUB": "₽", "USD": "$", "EUR": "€", "BYN": "Br", "KZT": "₸"}

# Сколько рублей в единице валюты заказа — приблизительно. Порог бюджета в настройках один на все
# биржи и стоит в рублях, а Freelancer.com и MQL5 считают в долларах: пока бюджет сравнивали в
# валюте заказа, заказ за $50 не проходил порог «от 1 000 ₽», который рублёвый проходит легко
# (за три дня так срезало 1 293 заказа из 1 353 с Freelancer.com). Точность до процента не нужна —
# порог грубый; курсы — в декабре 2026, поправить здесь, если уйдут далеко.
RUB_RATES: dict[str, float] = {"RUB": 1.0, "USD": 80.0, "EUR": 90.0}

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

    def in_rub(self, amount: float | None) -> float | None:
        """Сумма в валюте заказа — в рублях по приблизительному курсу. None — суммы нет. Валюта
        неизвестна — считаем рублём: так её сравнивали и прежде, вслепую."""
        if amount is None:
            return None
        return amount * RUB_RATES.get((self.currency or "").upper(), 1.0)

    @property
    def budget_with_rub(self) -> str:
        """Бюджет, а для валютных заказов — ещё и примерно в рублях: так видно, о каких деньгах речь
        и стоит ли откликаться."""
        text = self.budget_text
        rate = RUB_RATES.get((self.currency or "").upper())
        # Сумма в десятки миллионов — не бюджет, а ошибка витрины: пересчитывать её бессмысленно.
        if not rate or rate == 1.0 or self.budget is None or self.budget > 10_000_000:
            return text
        low, high = self.in_rub(self.budget_min), self.in_rub(self.budget_max)
        if low is not None and high is not None and low != high:
            rubles = f"от {_amount(low)} до {_amount(high)}"
        else:
            rubles = _amount(self.in_rub(self.budget) or 0.0)
        return f"{text} · ≈ {rubles} ₽"

    @property
    def offer_price(self) -> float | None:
        """Какую цену назвать в отклике: нижнюю границу бюджета заказа — не выше его.

        Прежде цена ставилась чуть выше минимума («самая низкая выглядит как демпинг»). Настоящие
        отклики это опровергли: за четыре дня заказчики открыли 10 писем из 26 и не наняли ни разу,
        а в четырёх из девяти прочитанных цена стояла выше бюджета — 3 800 ₽ на заказ за 3 000.
        У исполнителя без отзывов заказчик сверяет цену с бюджетом первым делом.
        """
        low, high = self.budget_min, self.budget_max
        return float(low) if low is not None else high


def _amount(value: float) -> str:
    return f"{value:_.0f}".replace("_", "\u00a0")
