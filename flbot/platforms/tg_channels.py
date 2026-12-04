"""Telegram-каналы с заказами: публичные каналы читаются через t.me/s/<канал>.

Без входа и без Telegram API: страница канала — обычный HTML с постами.
В каналах вперемешку идут заказы, статьи и штатные вакансии, поэтому пост считается
заказом только если выглядит как заказ.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import ClassVar

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter
from flbot.platforms.http_utils import HttpClient

_POST_START = re.compile(r'<div class="tgme_widget_message [^"]*"[^>]*data-post="(?P<post>[^"]+)"')
_TEXT = re.compile(
    r'<div class="tgme_widget_message_text[^"]*"[^>]*>(?P<text>.*?)'
    r"(?=<div class=\"tgme_widget_message_(?:footer|photo_wrap|video|document|poll|link_preview))",
    re.S,
)
_TIME = re.compile(r'<time[^>]*datetime="(?P<dt>[^"]+)"')
_AMOUNT = re.compile(r"(\d[\d\s\xa0]*)\s*(?:₽|руб\.?|€|\$|usd)", re.I)

# Признаки того, что пост — разовый заказ, а не статья или вакансия.
_ORDER_MARKS = (
    r"бюджет",
    r"дедлайн",
    r"\bзаказ\b",
    r"задач[ауи]:",
    r"нуж\w+ (кто|исполнител|помощь|помощник|сделать|настроить|разработ|написа|собрать|специалис|дизайнер|программ)",  # noqa: E501 — длинная регулярка/формула
    r"ищ\w+ (исполнител|программист|разработчик|дизайнер|кто|помощь)",
    r"требуется",
    r"пишите в лс",
    r"в личк[уе]",
    r"стучитесь",
    r"жд[её]м (отклик|предложени)",
    r"откликни\w*",
)
# Признаки штатной работы: зарплата в месяц, график, оформление.
_VACANCY_MARKS = (
    r"зарплат",
    r"в месяц",
    r"график",
    r"оформлени",
    r"трудоустройств",
    r"в штат",
    r"полный день",
    r"5/2|2/2|6/1",
    r"офи[сц]н",
)


def _strip_tags(markup: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", markup, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def looks_like_order(text: str) -> bool:
    lowered = re.sub(r"\s+", " ", text.lower())
    if re.search(r"\d[\d\s]*\s*(₽|руб)", lowered) and any(
        re.search(mark, lowered) for mark in ("нуж", "ищ", "задач", "заказ", "пишит|писать|стуч")
    ):
        return True
    return sum(bool(re.search(mark, lowered)) for mark in _ORDER_MARKS) >= 2


def is_vacancy_post(text: str) -> bool:
    lowered = text.lower()
    return sum(bool(re.search(mark, lowered)) for mark in _VACANCY_MARKS) >= 2


def parse_channel(page: str, channel: str) -> list[Order]:
    orders: list[Order] = []
    starts = list(_POST_START.finditer(page))
    for index, start in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(page)
        block = page[start.start() : end]
        text_match = _TEXT.search(block)
        post = start.group("post")
        if not text_match or len(post) > 40:
            continue
        text = _strip_tags(text_match.group("text"))
        if len(text) < 40 or not looks_like_order(text):
            continue
        time_match = _TIME.search(block)
        try:
            published = datetime.fromisoformat(time_match.group("dt")) if time_match else datetime.now(UTC)
        except ValueError:
            published = datetime.now(UTC)
        amount = _AMOUNT.search(text)
        budget = float(amount.group(1).replace("\xa0", "").replace(" ", "")) if amount else None
        orders.append(
            Order(
                platform=TelegramChannelsAdapter.id,
                external_id=post.replace("/", "-"),
                title=text.split("\n")[0][:120],
                description=text,
                url=f"https://t.me/{post}",
                budget_min=budget,
                budget_max=budget,
                currency="RUB" if budget is not None else None,
                client_name=f"@{channel}",
                published_at=published,
                is_vacancy=is_vacancy_post(text),
                free_to_reply=True,
            )
        )
    return orders


class TelegramChannelsAdapter(PlatformAdapter):
    """Один адаптер читает список каналов; каналы задаются в settings.yaml."""

    id: ClassVar[str] = "tg"
    title: ClassVar[str] = "Telegram-каналы"
    MAX_AGE_HOURS = 72

    def __init__(self, http: HttpClient, channels: list[str]) -> None:
        super().__init__(http)
        self.channels = [channel.lstrip("@") for channel in channels]

    async def fetch_orders(self) -> list[Order]:
        if not self.channels:
            return []
        orders: list[Order] = []
        errors: list[str] = []
        for channel in self.channels:
            try:
                page = await self.http.get_text(f"https://t.me/s/{channel}")
            except Exception as exc:  # noqa: BLE001 — один канал не должен глушить остальные
                errors.append(f"@{channel}: {exc}")
                continue
            orders.extend(parse_channel(page, channel))
        if errors and not orders:
            raise RuntimeError("; ".join(errors))
        now = datetime.now(UTC)
        age_limit = self.MAX_AGE_HOURS * 3600
        return [
            order
            for order in orders
            if order.published_at is None or (now - order.published_at).total_seconds() <= age_limit
        ]
