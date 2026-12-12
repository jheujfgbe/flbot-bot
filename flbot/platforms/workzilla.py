"""Workzilla — биржа заказов: лента заданий и кабинет исполнителя видны только вошедшим.

Кабинет — на поддомене client.work-zilla.com: адрес на workzilla.com уводит на рекламную
главную, где заданий нет. Чтение идёт с входом владельца из файла сессии (программа входа →
файл в чат бота), а пока файла нет — через профиль браузера на компьютере.

Разметку кабинета я видел только снаружи, без входа: адаптер ищет на странице ссылки на
задания и снимает текст вокруг каждой — заголовок, описание, цену. Ни одной ссылки не нашёл —
делает снимок и отключается с понятной ошибкой: по снимку разметку подстроят после первого
входа.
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

CABINET = "https://client.work-zilla.com"
FEED_URLS = (f"{CABINET}/freelancer", f"{CABINET}/")  # страница исполнителя; запас — главная кабинета
LOGIN_PART = "/account/login"  # сюда уводит каждого, кто ещё не вошёл
TASK_LINK = re.compile(r"/(?:order|task)s?/(\d+)")  # ссылка на задание в кабинете
_JS_EXTRACT = r"""
() => {
    const text = (el) => el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    const price = (box) => {
        const own = box.querySelector(
            "[class*='price'], [class*='cost'], [class*='budget'], [class*='amount']");
        if (own) return text(own);
        const hit = text(box).match(/\d[\d\s\u00a0]*\s*(?:₽|руб)/i);
        return hit ? hit[0] : '';
    };
    const links = Array.from(document.querySelectorAll('a[href]'))
        .filter(a => /\/(?:order|task)s?\/\d+/.test(a.getAttribute('href') || ''));
    const rows = [];
    const seen = new Set();
    for (const a of links.slice(0, 80)) {
        const href = a.getAttribute('href');
        if (seen.has(href)) continue;
        seen.add(href);
        let box = a;  // поднимаемся, пока вокруг ссылки не появится цена или длинный текст
        for (let i = 0; i < 8 && box.parentElement; i++) {
            box = box.parentElement;
            const inner = text(box);
            if (/[₽$€]|руб/i.test(inner) || inner.length > 200) break;
        }
        const scope = a.closest('article, li, tr, [class*="card"], [class*="order"], [class*="task"]');
        const head = (scope || box).querySelector('h1, h2, h3, h4, [class*="title"], [class*="name"]');
        rows.push({
            href,
            title: text(head) || text(a),
            description: text(box).slice(0, 700),
            price: price(box),
            category: '',
        });
    }
    return rows;
}
"""
_AMOUNT = re.compile(r"(\d[\d\s\xa0]*)\s*(?:₽|руб)", re.I)


def _amount(text: str) -> float | None:
    match = _AMOUNT.search(text or "")
    return float(match.group(1).replace("\xa0", "").replace(" ", "")) if match else None


def parse_card(row: dict) -> Order | None:
    href = row.get("href") or ""
    match = TASK_LINK.search(href)
    title = (row.get("title") or "").strip()
    if not match or not title:
        return None
    return Order(
        platform=WorkzillaAdapter.id,
        external_id=match.group(1),
        title=title[:200],
        description=(row.get("description") or "").strip(),
        url=href if href.startswith("http") else f"{CABINET}{href}",
        budget_min=_amount(row.get("price")),
        budget_max=_amount(row.get("price")),
        currency="RUB" if _amount(row.get("price")) else None,
        category=(row.get("category") or "")[:60],
        published_at=datetime.now(UTC),
        # На Workzilla отклик платный (подписка), но фильтр «только бесплатные» пропускает None:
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
                for url in FEED_URLS:
                    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    page.wait_for_timeout(5_000)
                    if LOGIN_PART in page.url:
                        raise PlatformError("входа нет — лента заданий видна только вошедшим")
                    rows = page.evaluate(_JS_EXTRACT)
                    if rows:
                        return rows
                shot = SCREENSHOTS / f"workzilla-unparsed-{int(time.time())}.png"
                SCREENSHOTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(shot), full_page=True)
                raise PlatformError(
                    f"кабинет открылся, но заданий на странице не нашлось (снимок: {shot.name}) — "
                    "разметку ленты подстрою по снимку после первого входа"
                )
            except PlatformError:
                raise
            except Exception as exc:  # noqa: BLE001 — наверх один тип ошибки
                raise PlatformError(f"страница не открылась ({exc.__class__.__name__})") from exc
