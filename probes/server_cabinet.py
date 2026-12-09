"""Чем отвечает Kwork чтению кабинета с этой машины — диагноз без единой отправки.

    python -m probes.server_cabinet          # на сервере: после восстановления состояния
    python -m probes.server_cabinet --live   # на компьютере: вход владельца из ветки state

Открывает вход владельца так же, как бот, на нескольких страницах биржи — каталог, настройки,
«Мои отклики», «Чат» — и печатает, что из этого вышло: открылась ли страница, какой статус
ответа, её путь без параметров, на месте ли данные и как наполняется список откликов. Затем —
настоящий код бота целиком. В выводе только диагноз: без cookies, имён заказчиков и
идентификаторов. Ничего не отправляет и ничего не сохраняет. Журнал публичного репозитория
читают все — это здесь учтено.
"""

from __future__ import annotations

import asyncio
import platform
import re
import sys
import time
from contextlib import ExitStack, contextmanager
from urllib.parse import urlsplit

from flbot.config import ROOT, Env
from flbot.db import Database
from flbot.platforms import kwork_cabinet as kc
from flbot.platforms.browser import Sessions
from flbot.telegram.access import OWNER_KEY

# (что, адрес, когда данные на месте, личная ли страница: с неё — ни строчки текста)
PAGES = (
    (
        "каталог",
        "https://kwork.ru/projects?c=41",
        "() => !!(window.stateData && Array.isArray(window.stateData.wants))",
        False,
    ),
    ("настройки", "https://kwork.ru/settings", "() => !!window.stateData", True),
    ("«Мои отклики»", kc.OFFERS_URL, kc._OFFERS_READY, False),
    ("«Чат»", kc.INBOX_URL, "() => !!(window.stateData && window.stateData.pageName === 'inbox')", False),
)
# По каким словам узнаём страницу-заглушку: защита от ботов, отказ, просьба войти
MARKS = (
    "qrator",
    "доступ ограничен",
    "access denied",
    "has been restricted",
    "checking your browser",
    "проверка безопасности",
    "captcha",
    "капч",
    "робот",
    "too many requests",
    "слишком много",
    "заблокирован",
    "blocked",
    "подтвердите, что",
    "не робот",
    "service unavailable",
    "недоступн",
)


def mask(text: str) -> str:
    return re.sub(r"\d{4,}", "<n>", text)


def path_of(url: str) -> str:
    """Путь страницы без параметров и без имени собеседника."""
    path = urlsplit(url).path
    return re.sub(r"(inbox/).+", r"\1<u>", path)


def reason(exc: Exception) -> str:
    """Класс и первая строка текста ошибки браузера — без внутренних адресов и вызовов."""
    head = re.sub(r"\s+", " ", str(exc) or "").strip().split("Call log")[0].strip()
    head = re.sub(r"at https?://\S+", "", head)[:220]
    return f"{exc.__class__.__name__}: {mask(head)}" if head else exc.__class__.__name__


class ReadOnly(Sessions):
    """Входы читаются, но обновлённая сессия никуда не пишется."""

    def remember(self, context, page, platform: str, chat_id: int | None, source: str) -> None:
        self._source[self._key(platform, chat_id)] = source


class Live:
    """Вход владельца из сохранения состояния — как источник сессии для настоящего кода бота."""

    def __init__(self, session: dict) -> None:
        self.session = session

    def sources(self, platform: str, chat_id: int) -> list[str]:
        return ["state"]

    def remember(self, context, page, platform: str, chat_id: int, source: str) -> None:
        pass

    @contextmanager
    def open_context(self, playwright, platform: str, chat_id: int, source: str):
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                storage_state=self.session["state"],
                user_agent=self.session.get("user_agent") or None,
                viewport={"width": 1366, "height": 900},
                locale="ru-RU",
            )
            try:
                yield context
            finally:
                context.close()
        finally:
            browser.close()


def _offers(page) -> int:
    """Сколько откликов в данных страницы прямо сейчас; -1 — страница не ответила."""
    try:
        return int(page.evaluate(kc._OFFERS_LEN_JS))
    except Exception:  # noqa: BLE001 — страница перерисовывается
        return -1


def visit(sessions, chat_id: int, label: str, url: str, ready: str, *, wait_until: str) -> None:
    """Одна страница во свежем браузере — тем же способом, каким её открывает бот."""
    from playwright.sync_api import sync_playwright

    documents: list[tuple[int, str]] = []  # статусы ответов на запросы самих страниц
    started = time.monotonic()
    with sync_playwright() as playwright, ExitStack() as stack:
        try:
            context = stack.enter_context(
                sessions.open_context(playwright, "kwork", chat_id, sessions.sources("kwork", chat_id)[0])
            )
        except Exception as exc:  # noqa: BLE001
            print(f"{label} [{wait_until}]: вход не открылся — {reason(exc)}", flush=True)
            return
        page = context.new_page()
        page.on(
            "response",
            lambda response: (
                documents.append((response.status, path_of(response.url)))
                if response.request.resource_type == "document"
                else None
            ),
        )
        outcome = "открылась"
        try:
            page.goto(url, wait_until=wait_until, timeout=60_000)
        except Exception as exc:  # noqa: BLE001
            outcome = f"НЕ открылась — {reason(exc)}"
        try:  # даже после неудачного захода страница могла допрыгнуть куда надо сама
            page.wait_for_function(ready, timeout=40_000)
            data = "данные на месте"
        except Exception as exc:  # noqa: BLE001
            data = f"данных нет ({exc.__class__.__name__})"
        growth = [_offers(page)]  # сколько откликов в данных в момент готовности
        for pause in (300, 700):  # и через 0,3 и 1 с: список наполняется не одним махом
            page.wait_for_timeout(pause)
            growth.append(_offers(page))
        seconds = time.monotonic() - started
        state = page.evaluate(
            "() => ({ready: document.readyState, name: (window.stateData || {}).pageName || ''})"
        )
        print(
            f"{label} [{wait_until}]: {outcome} · {data} · {seconds:.1f} с · путь {path_of(page.url)}"
            f" · документ {documents} · страница «{state['ready']}» · pageName «{state['name']}»"
            f" · откликов в данных {' → '.join(map(str, growth))}",
            flush=True,
        )
        try:
            shown = (page.title() or "")[:80]
            marks = []
            body = (page.evaluate("() => document.body ? document.body.innerText : ''") or "").lower()
            marks = [mark for mark in MARKS if mark in body]
        except Exception:  # noqa: BLE001
            shown, marks = "", []
        print(f"    заголовок: «{mask(shown)}» · слова заглушки: {marks or '—'}", flush=True)


def under_load(sessions, chat_id: int, rounds: int = 10) -> None:
    """Как в работающем боте: кабинет читается, пока браузер без входа листает каталог биржи.

    Каждый круг — один заход без повторов (как бот читал бы без запасных попыток), чтобы увидеть,
    повторяется ли неудача из-за соседнего обхода.
    """
    import threading

    from playwright.sync_api import sync_playwright

    from flbot.platforms.browser_launch import launch_browser

    stop = threading.Event()
    notes: list[str] = []

    def scan() -> None:
        number = 0
        try:
            with sync_playwright() as playwright:
                page = launch_browser(playwright).new_page(
                    locale="ru-RU", viewport={"width": 1366, "height": 900}
                )
                while not stop.is_set():
                    page.goto(
                        f"https://kwork.ru/projects?c={(41, 11, 7, 5)[number % 4]}",
                        wait_until="domcontentloaded",
                        timeout=60_000,
                    )
                    page.wait_for_timeout(2_000)
                    number += 1
        except Exception as exc:  # noqa: BLE001
            notes.append(f"обход остановился после {number} страниц: {reason(exc)}")

    worker = threading.Thread(target=scan)
    worker.start()
    failed = 0
    try:
        for number in range(1, rounds + 1):
            started = time.monotonic()
            cabinet = kc._cabinet_once(sessions, chat_id, number % 3 == 0)
            failed += bool(cabinet.error)
            print(
                f"круг {number} ({'полный' if number % 3 == 0 else 'светлый'}): ошибка"
                f" «{mask(cabinet.error)}» · откликов {len(cabinet.offers)} · чатов {len(cabinet.chats)}"
                f" · {time.monotonic() - started:.0f} с",
                flush=True,
            )
            time.sleep(6)
    finally:
        stop.set()
        worker.join(90)
    print(f"под обходом каталога: из {rounds} чтений не удалось {failed} · {notes or 'обход не спотыкался'}")


def run(sessions, chat_id: int) -> None:
    print(f"машина: {platform.platform()} · Python {platform.python_version()}", flush=True)
    for label, url, ready, _ in PAGES:
        visit(sessions, chat_id, label, url, ready, wait_until="domcontentloaded")
    label, url, ready, _ = PAGES[2]
    visit(sessions, chat_id, label, url, ready, wait_until="commit")
    for deep in (False, True):
        started = time.monotonic()
        cabinet = kc._read_cabinet(sessions, chat_id, deep)
        print(
            f"настоящий код бота ({'полный' if deep else 'светлый'} круг): ошибка «{mask(cabinet.error)}»"
            f" · откликов {len(cabinet.offers)} · чатов {len(cabinet.chats)}"
            f" · {time.monotonic() - started:.0f} с",
            flush=True,
        )
    if "--load" in sys.argv:
        under_load(sessions, chat_id)


async def owner_id() -> int | None:
    db = await Database.open(ROOT / "data" / "flbot.db")
    try:
        return await db.kv_get(OWNER_KEY)
    finally:
        await db.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--live" in sys.argv:
        from probes.check_offer_form import live_session

        session = live_session()
        if session is None:
            raise SystemExit("в сохранении состояния нет входа на Kwork")
        run(Live(session), 1)
        return
    owner = asyncio.run(owner_id())
    if owner is None:
        raise SystemExit("в состоянии нет владельца")
    run(ReadOnly(Env().telegram_bot_token), int(owner))


if __name__ == "__main__":
    main()
