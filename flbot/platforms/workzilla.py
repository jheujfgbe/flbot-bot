"""Workzilla — биржа заказов, лента заданий видна только вошедшим.

Чтение идёт с входом пользователя из файла сессии (программа входа → файл в чат бота),
а пока файла нет — через профиль браузера на компьютере. Разметку ленты я ещё не видел
вживую: адаптер перебирает несколько селекторов карточек и, если ни один не сработал,
снимает скриншот и отключается с понятной ошибкой — по снимку селекторы подстроятся.
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from flbot.models import Order
from flbot.platforms import session_store
from flbot.platforms.base import PlatformAdapter, PlatformError
from flbot.platforms.browser import HOWTO, ON_WINDOWS, SCREENSHOTS
from flbot.platforms.browser_launch import launch_profile_viewport, session_window
from flbot.platforms.http_utils import HttpClient

TASKS_URL = "https://workzilla.com/tasks"

# Кандидаты селекторов карточки задания — при первой проверке с входом выбирается рабочий.
CARD_SELECTORS = (
    "[data-testid='task-card']",
    "[class*='task-card']",
    "a[href*='/task/']",
    "article",
)
_JS_EXTRACT = """
() => {
    const pick = (root, selector) => root.querySelector(selector);
    const text = (element) => element ? element.textContent.replace(/\\s+/g, ' ').trim() : '';
    const cards = Array.from(document.querySelectorAll(
        "[data-testid='task-card'], [class*='task-card'], a[href*='/task/'], article"
    ));
    return cards.slice(0, 40).map(card => {
        const link = card.matches('a') ? card : (pick(card, 'a[href*="/task/"]') || pick(card, 'a'));
        const price = text(pick(card, "[class*='price'], [class*='cost'], [class*='budget']"));
        const category = text(pick(card, "[class*='category'], [class*='section']"));
        return {
            href: link ? link.getAttribute('href') : null,
            title: text(link && link.firstChild ? link : pick(card, 'h2, h3, [class*="title"]')),
            description: text(card).slice(0, 600),
            price,
            category,
        };
    });
}
"""
_AMOUNT = re.compile(r"(\d[\d\s\xa0]*)\s*(?:₽|руб)", re.I)


def _amount(text: str) -> float | None:
    match = _AMOUNT.search(text or "")
    return float(match.group(1).replace("\xa0", "").replace(" ", "")) if match else None


def parse_card(row: dict) -> Order | None:
    href = row.get("href") or ""
    match = re.search(r"/task/(\w+)", href)
    title = (row.get("title") or "").strip()
    if not match or not title:
        return None
    external_id = match.group(1)
    if not re.fullmatch(r"\d+", external_id):
        external_id = str(abs(hash(href)) % 10**9)
    return Order(
        platform=WorkzillaAdapter.id,
        external_id=external_id,
        title=title[:200],
        description=(row.get("description") or "").strip(),
        url=f"https://workzilla.com/task/{match.group(1)}",
        budget_min=_amount(row.get("price")),
        budget_max=_amount(row.get("price")),
        currency="RUB" if _amount(row.get("price")) else None,
        category=(row.get("category") or "")[:60],
        published_at=datetime.now(UTC),
        # На Workzilla отклик платный, но фильтр «только бесплатные» пропускает None:
        # решает владелец — если отклики не нужны, выключи биржу в filters.platforms.
        free_to_reply=None,
    )


class WorkzillaAdapter(PlatformAdapter):
    id: ClassVar[str] = "workzilla"
    title: ClassVar[str] = "Workzilla"

    def __init__(self, http: HttpClient, profile_dir: Path, token: str = "") -> None:
        super().__init__(http)
        self.profile_dir = profile_dir
        self.token = token  # им открываются файлы сессий пользователей
        self.owner_id: int | None = None  # чьим входом читается лента: только владельца бота

    async def fetch_orders(self) -> list[Order]:
        rows = await asyncio.to_thread(self._fetch_sync)
        orders = [parse_card(row) for row in rows]
        return [order for order in orders if order is not None]

    @contextmanager
    def _context(self, playwright):
        """Лента видна вошедшим: берём вход самого владельца бота, а нет его — профиль
        компьютера (только Windows: профиль на сервер не переносится).

        Входом пользователя его не читаем: лента у вошедшего личная, и чужой аккаунт бот
        открывает только для дел этого человека — отклика, чатов, кабинета.
        """
        session = session_store.read(self.id, self.owner_id, self.token)
        if session is not None:
            with session_window(playwright, session) as context:
                yield context
            return
        if not ON_WINDOWS:
            raise PlatformError(f"входа нет — лента заданий видна только вошедшим: {HOWTO}")
        context = launch_profile_viewport(playwright, self.profile_dir)
        try:
            yield context
        finally:
            context.close()

    def _fetch_sync(self) -> list[dict]:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright, self._context(playwright) as context:
            page = context.new_page()
            try:
                page.goto(TASKS_URL, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(5_000)
                if "work-zilla.com" in page.url or "/login" in page.url:
                    raise PlatformError("входа нет — лента заданий видна только вошедшим")
                for selector in CARD_SELECTORS:
                    count = page.locator(selector).count()
                    if count:
                        rows = page.evaluate(_JS_EXTRACT)
                        if rows:
                            return rows
                shot = SCREENSHOTS / f"workzilla-unparsed-{int(time.time())}.png"
                SCREENSHOTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(shot), full_page=True)
                raise PlatformError(
                    f"лента загрузилась, но карточки не узнаны (снимок: {shot.name}) — "
                    "нужна подстройка селекторов после первого входа"
                )
            except PlatformError:
                raise
            except Exception as exc:  # noqa: BLE001 — наверх один тип ошибки
                raise PlatformError(f"страница не открылась ({exc.__class__.__name__})") from exc
