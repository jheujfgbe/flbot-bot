"""Услуги, которые человек уже продаёт на Kwork: из их описаний собирается анкета, и придумыватель
кворков их не повторяет. Читается кабинет продавца — только чтение, ничего на бирже не меняется."""

from __future__ import annotations

import html
import json
import logging
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass

from flbot.platforms.browser import AUTH_LOST, HOWTO, SessionError, Sessions

log = logging.getLogger(__name__)

MANAGE_URL = "https://kwork.ru/manage_kworks"
EXISTING_KV = "kwork_existing"  # чат → названия услуг, которые уже стоят на бирже
PAGE_TIMEOUT_MS = 60_000
DATA_TIMEOUT_SEC = 20

# Кабинет продавца отдаёт список услуг внутри страницы (window.stateData.groups): «Активные»,
# «Остановленные»… — с описанием и условиями каждой. Достаточно прочитать, никуда не нажимая.
GROUPS_JS = (
    "() => JSON.stringify(window.stateData && window.stateData.groups ? window.stateData.groups : null)"
)


@dataclass(frozen=True)
class SellerKwork:
    """Одна услуга продавца — как её описал он сам."""

    title: str = ""
    description: str = ""
    instruction: str = ""
    price: int = 0
    days: int = 0
    volume: str = ""
    url: str = ""
    active: bool = True
    group: str = ""  # группа кабинета, в которой биржа показывает услугу


def _text(value: object, limit: int) -> str:
    """Из HTML-строки биржи — обычный текст: абзацы становятся переносами, теги убираются."""
    raw = html.unescape(str(value or ""))
    raw = re.sub(r"(?i)</p>\s*<p[^>]*>|<br\s*/?>", "\n", raw)
    raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)[:limit]


def _int(value: object) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def title_key(title: object) -> str:
    """Название услуги для сверки «тот же кворк или другой»: без регистра и лишних пробелов, по
    первым 80 знакам — кабинет показывает названия обрезанными."""
    return " ".join(str(title or "").casefold().split())[:80]


def _days(count: int) -> str:
    """«2 дня», «1 день», «5 дней» — согласование с числом."""
    if count % 10 == 1 and count % 100 != 11:
        return f"{count} день"
    few = count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}
    return f"{count} {'дня' if few else 'дней'}"


def parse_groups(raw: str | None) -> list[SellerKwork]:
    """Услуги продавца из ответа кабинета. Черновики — не услуги: кабинет держит их отдельной
    группой (в том числе те, что биржа сама сохраняет при каждом заполнении формы).

    Одна услуга встречается в нескольких группах кабинета — остаётся один раз, активная — как
    активная.
    """
    try:
        groups = json.loads(raw or "null") or {}
    except ValueError:
        return []
    kworks: dict[str, SellerKwork] = {}
    if not isinstance(groups, dict):
        return []

    def posts_of(group: object) -> list:
        return group.get("posts") or [] if isinstance(group, dict) else []

    drafts = {
        str(post.get("url") or "")
        for post in posts_of(groups.get("draft"))
        if isinstance(post, dict)
    }
    for name, group in groups.items():
        if name == "draft":
            continue
        for post in posts_of(group):
            if not isinstance(post, dict):
                continue
            title = _text(post.get("gtitle"), 120)
            url = str(post.get("url") or "")
            if not title or url in drafts or url.startswith("/new"):
                continue
            made = SellerKwork(
                title=title,
                description=_text(post.get("gdesc"), 2000),
                instruction=_text(post.get("ginst"), 1000),
                price=_int(post.get("price")),
                days=_int(post.get("days")),
                volume=_text(post.get("gwork"), 40),
                url=url,
                active=name == "active",
                group=name,
            )
            known = kworks.get(url)
            if known is None or (made.active and not known.active):
                kworks[url] = made
    return list(kworks.values())


def as_story(kworks: list[SellerKwork]) -> str:
    """Услуги — рассказом о себе: анкета собирается из них тем же путём, что из рассказа человека.
    Это слова самого продавца, поэтому в анкете не появится ничего выдуманного."""
    lines = ["Я продаю на бирже Kwork такие услуги. Описания писал сам:"]
    for number, kwork in enumerate(kworks, start=1):
        lines.append(f"\nУслуга {number}: «{kwork.title}»")
        if kwork.description:
            lines.append(f"Что делаю: {kwork.description}")
        if kwork.instruction:
            lines.append(f"Что нужно от заказчика: {kwork.instruction}")
        terms = [
            f"цена {kwork.price} ₽" if kwork.price else "",
            f"срок {_days(kwork.days)}" if kwork.days else "",
            f"объём: {kwork.volume}" if kwork.volume else "",
        ]
        if any(terms):
            lines.append("Условия: " + ", ".join(term for term in terms if term))
    return "\n".join(lines)


def read_seller_kworks(sessions: Sessions, chat_id: int) -> list[SellerKwork] | str:
    """Услуги продавца входом самого пользователя: список, или строку — почему не получилось.
    Синхронная: браузер живёт в своём потоке (см. бот — asyncio.to_thread)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        failure = f"нет входа на Kwork — {HOWTO}"
        for source in sessions.sources("kwork", chat_id):
            try:
                context = stack.enter_context(sessions.open_context(playwright, "kwork", chat_id, source))
                page = context.new_page()
                page.goto(MANAGE_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                raw, deadline = None, time.monotonic() + DATA_TIMEOUT_SEC
                while raw in (None, "null") and time.monotonic() < deadline:
                    if "/login" in page.url or "/register" in page.url:
                        raise SessionError(AUTH_LOST)
                    try:
                        raw = page.evaluate(GROUPS_JS)
                    except Exception:  # noqa: BLE001 — страница ещё грузится
                        raw = None
                    if raw in (None, "null"):
                        page.wait_for_timeout(1_000)
                if raw in (None, "null"):
                    return []  # кабинет открылся, но списка услуг не отдал — услуг нет
                sessions.remember(context, page, "kwork", chat_id, source)
                return parse_groups(raw)
            except SessionError as exc:
                failure = f"{exc}: сессия не сработала — {HOWTO}" if exc.args[0] == AUTH_LOST else str(exc)
            except Exception as exc:  # noqa: BLE001 — страница могла не открыться по многим причинам
                failure = (
                    f"Кабинет продавца на Kwork не открылся: {exc.__class__.__name__}. "
                    "Попробуй ещё раз."
                )
            stack.close()  # закрыть неудачный контекст и попробовать следующий источник
        return failure
