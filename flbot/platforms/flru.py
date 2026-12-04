"""FL.ru: публичная RSS-лента заказов, читается без входа.

Бесплатный аккаунт может откликаться только на заказы с пометкой «для всех» и на вакансии,
поэтому адаптер сразу проставляет free_to_reply по заголовку.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import ClassVar

import feedparser

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter
from flbot.platforms.http_utils import HttpClient

FEED_URL = "https://www.fl.ru/rss/all.xml"
_ID = re.compile(r"/(\d+)/")
# Хвост заголовка вида «(Бюджет: 3 000 ₽, для всех)», «(для всех)» или «(Бюджет: 600 ₽)».
_TITLE_SUFFIX = re.compile(r"\s*\((?:(?:Бюджет:\s*([\d\s]+)\s*₽?)\s*,?\s*)?(для всех)?\)\s*$")


def parse_feed(xml: str) -> list[Order]:
    feed = feedparser.parse(xml)
    if feed.get("bozo") and not feed.entries:
        raise ValueError(f"FL.ru отдал не RSS: {feed.get('bozo_exception')}")
    orders = []
    for entry in feed.entries:
        link = html.unescape(entry.get("link", ""))
        match = _ID.search(link)
        if not match:
            continue
        title, budget, free_for_all = _split_title(html.unescape(entry.get("title", "")))
        is_vacancy = "/vacancy" in link
        category = entry.get("category", "") or ""
        orders.append(
            Order(
                platform=FlruAdapter.id,
                external_id=match.group(1),
                title=title,
                description=_plain_text(entry.get("description", "")),
                url=link,
                budget_min=budget,
                budget_max=budget,
                currency="RUB" if budget is not None else None,
                category=category,
                tags=[part.strip() for part in category.split("/") if part.strip()],
                published_at=_published(entry),
                is_vacancy=is_vacancy,
                free_to_reply=bool(free_for_all) or is_vacancy,
            )
        )
    return orders


def _split_title(raw: str) -> tuple[str, float | None, bool]:
    match = _TITLE_SUFFIX.search(raw.strip())
    if not match:
        return raw.strip(), None, False
    budget = match.group(1)
    amount = float(budget.replace(" ", "").replace("\xa0", "")) if budget else None
    return raw[: match.start()].strip(), amount, bool(match.group(2))


def _published(entry) -> datetime | None:
    parsed = entry.get("published_parsed")
    return datetime(*parsed[:6], tzinfo=UTC) if parsed else None


def _plain_text(markup: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", markup, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class FlruAdapter(PlatformAdapter):
    id: ClassVar[str] = "flru"
    title: ClassVar[str] = "FL.ru"

    def __init__(self, http: HttpClient, feed_url: str = FEED_URL) -> None:
        super().__init__(http)
        self.feed_url = feed_url

    async def fetch_orders(self) -> list[Order]:
        return parse_feed(await self.http.get_text(self.feed_url))
