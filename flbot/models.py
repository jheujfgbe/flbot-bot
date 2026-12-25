"""Доменные объекты бота."""

from __future__ import annotations

import math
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

# Какую цену называть в отклике: низ, середину или верх бюджета заказа. Уровень у каждого человека
# свой — кнопка «💰 Цена в отклике» в «🎛 Режим»; в письме и в форме на бирже стоит одна и та же сумма.
PRICE_LEVELS = ("min", "mid", "top")


def _round_price(value: float, width: float) -> float:
    """Середина диапазона круглым числом — шаг не крупнее двадцатой части диапазона, чтобы округление
    не свелось к одной из границ: 1 000–1 300 ₽ дают 1 150, а не 1 000 или 1 300."""
    for step in (1000, 100, 10):
        if width >= step * 20:
            return float(math.floor(value / step + 0.5) * step)
    return float(math.floor(value + 0.5))  # 32,5 $ → 33, а не 32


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

    def offer_price(self, level: str = "mid") -> float | None:
        """Какую цену назвать в отклике на этом уровне — всегда в пределах бюджета заказа.

        «min» — нижняя граница, «top» — верхняя, «mid» — середина диапазона круглым числом.
        До 25 декабря 2026 всегда шла нижняя граница: настоящие отклики показали, что цену выше
        бюджета заказчик не читает (3 800 ₽ на заказ за 3 000), но минимум он читает как демпинг —
        «он берёт минимальную цену», владелец 25 декабря. Теперь по умолчанию середина, а уровень
        каждый выбирает кнопкой «💰 Цена в отклике» в «🎛 Режим».
        """
        low, high = self.budget_min, self.budget_max
        if low is None:
            return float(high) if high is not None else None
        if level == "min" or high is None or high <= low:
            return float(low)
        if level == "top":
            return float(high)
        middle = _round_price((low + high) / 2, high - low)
        return float(min(max(middle, low), high))  # округление не должно вывести за бюджет


def _amount(value: float) -> str:
    return f"{value:_.0f}".replace("_", "\u00a0")
