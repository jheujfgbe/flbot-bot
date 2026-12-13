"""MQL5 Job Service: биржа заказов по трейдинг-роботам и индикаторам.

Разметка стабильная, читается обычным HTTP без входа. Карточка:
.job-item с заголовком, бюджетом в USD, описанием, числом заявок и датой.
Заказы в основном про MQL4/5, Python-автоматизацию — подходит исполнителю-разработчику.

Читается английская витрина (/en/job). Русская (/ru/job) отдаёт всем — гостю, вошедшему и просто
продавцу — только пять старых заказов и без страниц: с ней бот за три дня получил один заказ
(2026-12-13). Английская открыта полностью: 20 заказов на страницу, восемь страниц; названия и
описания в ней по-английски, отклик пишется на языке заказа.
"""

from __future__ import annotations

import html as html_mod
import re
from datetime import datetime

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter
from flbot.platforms.http_utils import HttpClient

JOB_URL = "https://www.mql5.com/en/job"
SITE = "https://www.mql5.com"

_BLOCK = re.compile(
    r'<div class="job-item">.*?'
    r'(?=<div class="job-item">|<div class="block-jobs-list__pagination)',
    re.S,
)
_LINK = re.compile(r'href="(?:https://www\.mql5\.com)?(/(?:ru|en)/job/(\d+))"[^>]*>([^<]+)')
_BUDGET = re.compile(
    r'<span class="budget">\s*(?P<lo>[\d\s]+)(?:\s*-\s*(?P<hi>[\d\s]+))?'
    r"(?:\s*<span>\s*(?P<cur>[A-Z]+)\s*</span>)?"
)
_DESC = re.compile(r'<div class="job-item__text">\s*(.*?)\s*</div>', re.S)
_OFFERS = re.compile(r"<strong>(\d+)</strong>\s*(?:Заявок|Applications)", re.I)
_DATE = re.compile(r'<time class="job-item__date" datetime="([^"]+)"')
_CATEGORY = re.compile(
    r'href="(?:https://www\.mql5\.com)?/(?:ru|en)/job/[a-z-]+"[^>]*>([^<]+)</a>\s*</span>'
)


def _strip(markup: str) -> str:
    return html_mod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", markup))).strip()


def page_url(base: str, number: int) -> str:
    """Адрес N-й страницы витрины: первая — без номера, дальше /page2, /page3…"""
    return base.rstrip("/") if number <= 1 else f"{base.rstrip('/')}/page{number}"


def parse_page(page: str) -> list[Order]:
    """Карточки витрины. «Personal job» — заказ для приглашённого исполнителя, ссылки на него нет:
    такие карточки пропускаются."""
    orders: list[Order] = []
    for block in _BLOCK.findall(page):
        link = _LINK.search(block)
        if not link:
            continue
        budget = _BUDGET.search(block)
        low = high = None
        currency = None
        if budget:
            currency = budget.group("cur") or "USD"
            low = float(budget.group("lo").replace(" ", ""))
            high = float(budget.group("hi").replace(" ", "")) if budget.group("hi") else low
        description = _DESC.search(block)
        published = None
        date = _DATE.search(block)
        if date:
            try:
                published = datetime.fromisoformat(date.group(1).replace("Z", "+00:00"))
            except ValueError:
                published = None
        category = _CATEGORY.search(block)
        offers = _OFFERS.search(block)
        orders.append(
            Order(
                platform=Mql5Adapter.id,
                external_id=link.group(2),
                title=_strip(link.group(3)),
                description=_strip(description.group(1)) if description else "",
                url=f"{SITE}{link.group(1)}",
                budget_min=low,
                budget_max=high,
                currency=currency,
                category=_strip(category.group(1)) if category else "",
                client_name="",
                published_at=published,
                free_to_reply=True,
                raw={"offers": int(offers.group(1))} if offers else {},
            )
        )
    return orders


class Mql5Adapter(PlatformAdapter):
    id = "mql5"
    title = "MQL5"

    def __init__(self, http: HttpClient, job_url: str = JOB_URL, pages: int = 2) -> None:
        super().__init__(http)
        self.job_url = job_url
        self.pages = max(1, pages)

    async def fetch_orders(self) -> list[Order]:
        orders: list[Order] = []
        seen: set[str] = set()
        for number in range(1, self.pages + 1):
            try:
                page_orders = parse_page(await self.http.get_text(page_url(self.job_url, number)))
            except Exception:  # noqa: BLE001 — одна страница не глушит остальные
                break  # следующие страницы без этой бесполезны
            for order in page_orders:
                if order.key not in seen:
                    seen.add(order.key)
                    orders.append(order)
        return orders
