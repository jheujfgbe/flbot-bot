"""Workzilla — биржа заказов за платной подпиской исполнителя.

Кабинет — на поддомене client.work-zilla.com: адрес на workzilla.com уводит на рекламную
главную, где заданий нет. Чтение идёт с входом владельца из файла сессии (программа входа →
файл в чат бота, или вход с телефона), а пока файла нет — через профиль браузера на компьютере.

Аккаунт без подписки видит не список заданий, а витрину: «Сейчас размещено N заданий» и
карточки-примеры. Карточка — кнопка без ссылки: нажатие листает к покупке подписки, своего
адреса у задания нет; отклик и чат с заказчиком тоже закрыты. Такие задания бот в список
не приносит — откликнуться по ним нельзя, — а пишет причину в строку статуса и раз в
полчаса смотрит, не появилась ли подписка. С подпиской страница становится обычным списком
со ссылками на задания — вот их адаптер и читает.

Карточки витрины узнают по данным заказа, которые React держит над карточкой: так витрина
отличается и от пустой страницы, и от разметки, которую биржа поменяла.
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar

from flbot.models import Order
from flbot.platforms import session_store
from flbot.platforms.base import NoSession, PlatformAdapter, PlatformError
from flbot.platforms.browser import ON_WINDOWS, SCREENSHOTS
from flbot.platforms.browser_launch import launch_profile_viewport, session_window
from flbot.platforms.http_utils import HttpClient

CABINET = "https://client.work-zilla.com"
SHOWCASE = f"{CABINET}/freelancer"  # страница заданий: без подписки — витрина
SIMPLE = f"{CABINET}/simple-orders"  # «Без подписки»: недорогие задания, если биржа их открывает
FEED_URLS = (SHOWCASE, SIMPLE)
LOGIN_PART = "/account/login"  # сюда уводит каждого, кто ещё не вошёл
TASK_LINK = re.compile(r"/(?:order|task)s?/(\d+)")  # ссылка на задание в кабинете
PAGE_WAIT_MS = 20_000  # сколько ждать задания на первой странице: она собирается скриптом
POLL_MS = 500  # пауза между чтениями, пока страница не покажет задания
RECHECK_MS = 1_000  # пауза перед повторным чтением списка: карточки могли ещё подгрузиться
SHOWCASE_NOTE = (
    "без платной подписки биржи откликнуться нельзя: сейчас на витрине {count} заданий, "
    "а отклик и чат с заказчиком открывает только подписка — оформишь, заказы пойдут сами"
)
SHOWCASE_AGAIN_SEC = 30 * 60  # подписку не покупали — страницу не перечитываем каждый круг
CLOCK = time.monotonic  # часы адаптера: тесты их переводят


def wait_budget(place: int) -> int:
    """Сколько миллисекунд ждать задания на странице по счёту: первая открывается дольше всех,
    на остальных хватает половины — вход на ней уже подтвердился."""
    return PAGE_WAIT_MS if place == 0 else PAGE_WAIT_MS // 2

_JS_EXTRACT = r"""
() => {
    const text = (el) => el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    const orderOf = (card) => {
        // Заказ лежит в React над карточкой: поднимаемся, пока в свойствах не появится order
        const key = Object.keys(card).find((name) => name.startsWith('__reactFiber$'));
        let fiber = key ? card[key] : null;
        for (let i = 0; fiber && i < 12; i++, fiber = fiber.return) {
            const props = fiber.memoizedProps;
            if (props && typeof props === 'object' && props.order && typeof props.order === 'object') {
                return props.order;
            }
        }
        return null;
    };
    const cards = [];
    const seen = new Set();
    for (const card of Array.from(document.querySelectorAll('.subscription-landing-open-order'))
            .slice(0, 80)) {
        const order = orderOf(card);
        const id = order ? String(order.id || '') : '';
        if (id && !seen.has(id)) {
            seen.add(id);
            cards.push({id});
        }
    }
    if (cards.length) return cards;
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
    const used = new Set();
    for (const a of links.slice(0, 80)) {
        const href = a.getAttribute('href');
        if (used.has(href)) continue;
        used.add(href);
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
    budget = _amount(row.get("price"))
    return Order(
        platform=WorkzillaAdapter.id,
        external_id=match.group(1),
        title=title[:200],
        description=(row.get("description") or "").strip(),
        url=href if href.startswith("http") else f"{CABINET}{href}",
        budget_min=budget,
        budget_max=budget,
        currency="RUB" if budget is not None else None,
        category=(row.get("category") or "")[:60],
        # Даты публикации у списка нет: заказы стоят по времени, когда бот их увидел.
        published_at=None,
        # Ссылка на задание — значит, страница не витрина и подписка у аккаунта, скорее всего, есть:
        # платен ли теперь отклик, решает владелец фильтром «только бесплатные отклики».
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
        self.remark = ""  # пояснение к строке статуса: почему биржа не приносит заказы
        self._showcase_seen = 0.0  # когда в последний раз видели витрину (monotonic)

    async def fetch_orders(self) -> list[Order]:
        if self.remark and CLOCK() - self._showcase_seen < SHOWCASE_AGAIN_SEC:
            return []  # без подписки страница та же — биржу лишний раз не открываем
        rows, shown = await asyncio.to_thread(self._fetch_sync)
        if not rows and shown:
            # Витрина: задания на ней показывают всем, а откликнуться можно только по подписке.
            self._showcase_seen = CLOCK()
            self.remark = SHOWCASE_NOTE.format(count=shown)
            return []
        self.remark = ""
        parsed = [parse_card(row) for row in rows]
        return [order for order in parsed if order is not None]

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
            # Входа на биржу этому аккаунту не передавали: это не сбой — читать нечем.
            raise NoSession("входа нет — лента заданий видна только вошедшим")
        context = launch_profile_viewport(playwright, self.profile_dir)
        try:
            yield context
        finally:
            context.close()

    def _fetch_sync(self) -> tuple[list[dict], int]:
        """(строки заданий, сколько заданий на витрине). Витринные карточки — не задания:
        отклик по ним закрыт, поэтому они только считаются."""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright, self._context(playwright) as context:
            page = context.new_page()
            try:
                shown = 0
                for place, url in enumerate(FEED_URLS):
                    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    if LOGIN_PART in page.url:
                        raise PlatformError("входа нет — лента заданий видна только вошедшим")
                    rows = self._rows(page, wait_budget(place))
                    if LOGIN_PART in page.url:  # биржа могла увести на вход скриптом, не сразу
                        raise PlatformError("входа нет — лента заданий видна только вошедшим")
                    if any("id" in row for row in rows):
                        shown = max(shown, len(rows))
                        continue  # витрина: смотрим следующий адрес
                    if rows:
                        return rows, shown
                if shown:
                    return [], shown
                # Имя снимка постоянное: текст ошибки не меняется от раза к разу, и владелец
                # получает одну тревогу на запуск, а не по одной в час.
                shot = SCREENSHOTS / "workzilla-unparsed.png"
                SCREENSHOTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(shot), full_page=True)
                raise PlatformError(
                    f"кабинет открылся, но заданий на странице не нашлось (снимок: {shot.name}) — "
                    "похоже, биржа поменяла страницу заданий"
                )
            except PlatformError:
                raise
            except Exception as exc:  # noqa: BLE001 — наверх один тип ошибки
                raise PlatformError(f"страница не открылась ({exc.__class__.__name__})") from exc

    def _rows(self, page, wait_ms: int) -> list[dict]:
        """Строки заданий. Страница собирается скриптом, и данные биржи приходят позже
        разметки: перечитываем, пока задания не найдутся или не выйдет срок. Нашли — ещё раз
        через секунду: список мог успеть вырасти."""
        deadline = CLOCK() + wait_ms / 1000
        rows = page.evaluate(_JS_EXTRACT)
        while not rows and LOGIN_PART not in page.url and CLOCK() < deadline:
            page.wait_for_timeout(POLL_MS)
            rows = page.evaluate(_JS_EXTRACT)
        if rows:
            page.wait_for_timeout(RECHECK_MS)
            fresh = page.evaluate(_JS_EXTRACT)
            if len(fresh) >= len(rows):
                rows = fresh
        return rows

