"""Freelancer.com: мировая биржа, читается без входа.

Карточки — .JobSearchCard-item: заголовок-ссылка /projects/<категория>/<slug>,
описание, бюджет в USD, число заявок и «N days left» (сколько ещё принимаются заявки).
Заказы на английском; отклик пишется на языке заказа. Отправка — только руками,
поэтому бот лишь готовит текст.
"""

from __future__ import annotations

import html as html_mod
import re

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter
from flbot.platforms.http_utils import HttpClient

JOBS_URL = "https://www.freelancer.com/jobs"

_BLOCK = re.compile(
    r'<div class="JobSearchCard-item[ "]?.*?'
    r'(?=<div class="JobSearchCard-item[ "]|<div id="project-list-bottom|$)',
    re.S,
)
_LINK = re.compile(r'href="(/projects/[a-z0-9-]+/([a-z0-9-]+))"[^>]*>\s*(.*?)\s*</a>', re.S)
_DESC = re.compile(r'<p class="JobSearchCard-primary-description">(.*?)</p>', re.S)
_BUDGET = re.compile(r"\$\s*(?P<lo>[\d,]+)(?:\s*-\s*\$\s*(?P<hi>[\d,]+))?")
_OFFERS = re.compile(r"(?P<n>\d+)\s+(?:bids|entries|proposals)", re.I)
_LEFT = re.compile(r"(?P<n>\d+)\s+days? left", re.I)


def _strip(markup: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>|</li>", "\n", markup, flags=re.I)
    return html_mod.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _money(raw: str) -> float | None:
    return float(raw.replace(",", "")) if raw else None


def parse_page(page: str) -> list[Order]:
    orders: list[Order] = []
    for match in _BLOCK.finditer(page):
        block = match.group(0)
        link = _LINK.search(block)
        if not link:
            continue
        description = _DESC.search(block)
        budget = _BUDGET.search(block)
        low = _money(budget.group("lo")) if budget else None
        high = _money(budget.group("hi")) if budget and budget.group("hi") else low
        offers = _OFFERS.search(block)
        left = _LEFT.search(block)
        # «N days left» — сколько ещё принимаются заявки, а не возраст заказа: новый проект открыт
        # семь дней. Даты публикации в списке нет — живость заказа покажет его присутствие в выдаче.
        meta = {
            key: int(found.group("n"))
            for key, found in (("offers", offers), ("days_left", left))
            if found
        }
        orders.append(
            Order(
                platform=FreelancerAdapter.id,
                external_id=link.group(2),
                title=_strip(link.group(3))[:200],
                description=_strip(description.group(1)) if description else "",
                url=f"https://www.freelancer.com{link.group(1)}",
                budget_min=low,
                budget_max=high,
                currency="USD" if low is not None else None,
                category=link.group(1).split("/")[2],
                client_name="",
                free_to_reply=True,
                raw=meta,
            )
        )
    return orders


class FreelancerAdapter(PlatformAdapter):
    id = "freelancer"
    title = "Freelancer.com"

    def __init__(self, http: HttpClient, jobs_url: str = JOBS_URL, pages: int = 3) -> None:
        super().__init__(http)
        self.jobs_url = jobs_url
        self.pages = max(1, pages)

    async def fetch_orders(self) -> list[Order]:
        orders: list[Order] = []
        seen: set[str] = set()
        for number in range(1, self.pages + 1):
            url = self.jobs_url if number == 1 else f"{self.jobs_url}/{number}"
            try:
                page_orders = parse_page(await self.http.get_text(url))
            except Exception:  # noqa: BLE001 — одна страница не глушит остальные
                break  # следующие страницы без первой бесполезны
            for order in page_orders:
                if order.key not in seen:
                    seen.add(order.key)
                    orders.append(order)
        return orders
