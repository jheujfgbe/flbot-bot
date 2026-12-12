"""Чем отвечает биржа чтению с этой машины — диагноз без единой отправки.

    python -m probes.server_cabinet             # на сервере: после восстановления состояния
    python -m probes.server_cabinet --live      # на компьютере: входы владельца из ветки state
    python -m probes.server_cabinet --workzilla # только Workzilla, без кабинета Kwork
    python -m probes.server_cabinet --flru      # только FL.ru: чем отвечает лента заказов

Kwork: открывает вход владельца так же, как бот, на нескольких страницах биржи — каталог,
настройки, «Мои отклики», «Чат» — и печатает, что из этого вышло: открылась ли страница, какой
статус ответа, её путь без параметров, на месте ли данные и как наполняется список откликов.
Затем — настоящий код бота целиком. Workzilla: страница заданий по шагам (карточки витрины,
данные React, ошибки страницы) и настоящий код адаптера. FL.ru: лента заказов без входа —
обычным запросом и браузером, с заголовками и первыми словами отказа. В выводе только диагноз:
без cookies, имён заказчиков и идентификаторов. Ничего не отправляет и ничего не сохраняет.
Журнал публичного репозитория читают все — это здесь учтено.
"""

from __future__ import annotations

import asyncio
import platform
import re
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from urllib.parse import urlsplit

from flbot.config import ROOT, Env
from flbot.db import Database
from flbot.platforms import kwork_cabinet as kc
from flbot.platforms import session_store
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


def run(
    sessions,
    chat_id: int,
    workzilla: tuple[dict | None, int | None, str] | None = None,
    flru: bool = False,
) -> None:
    print(f"машина: {platform.platform()} · Python {platform.python_version()}", flush=True)
    if flru:
        flru_report()
    # только FL.ru: без кабинета Kwork и без Workzilla — проба занимает полминуты
    flru_alone = flru and "--workzilla" not in sys.argv and "--load" not in sys.argv
    if "--workzilla" not in sys.argv and not flru_alone:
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
    if "--load" in sys.argv and "--workzilla" not in sys.argv:
        under_load(sessions, chat_id)
    if workzilla is not None and not flru_alone:
        workzilla_report(*workzilla)
        if "--load" in sys.argv:
            asyncio.run(registry_rounds(*workzilla))


FLRU_FEEDS = ("https://www.fl.ru/rss/all.xml", "https://fl.ru/rss/all.xml")
FLRU_CATALOG = "https://www.fl.ru/projects/"
GUARDS = ("ddos", "qrator", "cloudflare", "akamai", "stormwall", "регион", "стран", "ip-адрес")
# Заголовки отказа, которые стоит показать: служба и кэш. Cookie и адреса — нет.
SAFE_HEADERS = ("server", "via", "x-powered-by", "cf-ray", "x-cache", "cache-control", "retry-after")


def _shape(status: int, headers, body: bytes) -> str:
    """Статус, тип, размер и число заказов в ответе — и ничего из самого ответа."""
    text = body.decode("utf-8", errors="replace")
    kind = headers.get("content-type", "?")
    return f"{status} · {kind} · {len(body)} байт · заказов {text.count('<item>')}"


def _refused(status: int, headers, body: bytes) -> str:
    """Чем биржа объяснила отказ: заголовки без cookie и начало текста — без адресов и цифр.
    Страница защиты может назвать причину или службу, которая не пускает."""
    shown = {name: headers[name] for name in SAFE_HEADERS if name in headers}
    text = body.decode("utf-8", errors="replace")
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\d{1,3}(?:\.\d{1,3}){3}", "<ip>", text)  # адрес машины — не для журнала
    text = re.sub(r"\d+", "<n>", re.sub(r"\s+", " ", text)).strip()
    lower = text.lower()
    return (
        f"    заголовки {shown or '—'} · слова защиты: {[word for word in GUARDS if word in lower] or '—'}"
        f" · статус {status} · текст: «{text[:240]}»"
    )


def flru_report() -> None:
    """Чем отвечает FL.ru чтению с этой машины. Лента заказов читается без входа, и бот читает
    её обычным запросом. Дома и, как правило, на сервере это 200, но сервер получал и 403 —
    здесь та же лента открывается всеми способами, какими бот мог бы её читать (обычный запрос,
    запрос из браузера, страница в браузере и она же после перезагрузки), чтобы было видно,
    что именно не пускает и какой запасной путь работает. Только чтение, без входа: печатаются
    статусы и размеры, а из отказа — заголовки и первые слова его текста."""
    import httpx
    from playwright.sync_api import sync_playwright

    from flbot.platforms.browser_launch import launch_browser
    from flbot.platforms.http_utils import BROWSER_UA

    print(f"\nFL.ru: машина ходит в сеть из {_country()}", flush=True)
    plain = httpx.Client(headers={"User-Agent": BROWSER_UA}, follow_redirects=True, timeout=45)
    for url in (*FLRU_FEEDS, FLRU_CATALOG):
        started = time.monotonic()
        try:
            answer = plain.get(url)
        except Exception as exc:  # noqa: BLE001
            print(f"обычный запрос {url}: не ответил — {exc.__class__.__name__}", flush=True)
            continue
        print(
            f"обычный запрос {url}: {_shape(answer.status_code, answer.headers, answer.content)}"
            f" · {time.monotonic() - started:.1f} с",
            flush=True,
        )
        if answer.status_code != 200:
            print(_refused(answer.status_code, answer.headers, answer.content), flush=True)
    feed = FLRU_FEEDS[0]
    with sync_playwright() as playwright, closing(launch_browser(playwright)) as browser:
        context = browser.new_context(locale="ru-RU", viewport={"width": 1366, "height": 900})
        started = time.monotonic()
        try:
            answer = context.request.get(feed, timeout=60_000)
            print(
                f"запрос из браузера: {_shape(answer.status, answer.headers, answer.body())}"
                f" · {time.monotonic() - started:.1f} с",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"запрос из браузера: не ответил — {reason(exc)}", flush=True)
        page = context.new_page()
        for label in ("страница в браузере", "страница второй раз (cookie с первой уже стоят)"):
            started = time.monotonic()
            try:
                response = page.goto(feed, wait_until="domcontentloaded", timeout=60_000)
                status, headers, body = response.status, response.headers, response.body()
                print(
                    f"{label}: {_shape(status, headers, body)} · путь {path_of(page.url)}"
                    f" · {time.monotonic() - started:.1f} с",
                    flush=True,
                )
                if status != 200:
                    print(_refused(status, headers, body), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"{label}: не открылась — {reason(exc)}", flush=True)
            page.wait_for_timeout(5_000)


def _country() -> str:
    """Из какой страны машина ходит в сеть — двумя буквами; сам адрес не печатается."""
    import httpx

    try:
        answer = httpx.get("https://ipinfo.io/country", timeout=20)
    except Exception as exc:  # noqa: BLE001
        return f"страны, которой не узнать ({exc.__class__.__name__})"
    code = answer.text.strip()
    return code if re.fullmatch(r"[A-Z]{2}", code) else f"неизвестной страны (код {answer.status_code})"


async def registry_rounds(session: dict | None, owner: int | None, token: str, rounds: int = 3) -> None:
    """Как в работающем боте: один обход всех бирж сразу — каталог Kwork одним браузером,
    страница заданий Workzilla другим, в тот же момент. Одиночный заход может удаваться,
    а под соседним обходом — нет."""
    from collections import Counter

    from flbot.config import load_config
    from flbot.platforms.http_utils import HttpClient
    from flbot.platforms.registry import Registry

    config = load_config(ROOT / "config" / "settings.yaml")
    key = token or Env().session_key
    registry = Registry(
        HttpClient(),
        config.telegram_channels,
        config.kwork.categories,
        kwork_quick=config.kwork.quick,
        freelancer_pages=config.freelancer_pages,
        mql5_pages=config.mql5_pages,
        workzilla_profile=ROOT / "workspace" / "profiles" / "workzilla",
        workzilla_token=key,
    )
    registry.set_owner(owner)
    saved = session_store.read
    if session is not None:
        session_store.read = (
            lambda platform, chat_id=None, secret="": session
            if platform == "workzilla"
            else saved(platform, chat_id, secret)
        )
    try:
        for number in range(1, rounds + 1):
            started = time.monotonic()
            orders = await registry.fetch_orders()
            counts = dict(sorted(Counter(order.platform for order in orders).items()))
            errors = {
                status.adapter.title: mask(str(status.error))
                for status in registry.statuses.values()
                if status.error
            }
            print(
                f"обход всех бирж {number}: {time.monotonic() - started:.0f} с · заказов {counts}",
                flush=True,
            )
            print(f"    ошибки: {errors or '—'}", flush=True)
            await asyncio.sleep(5)
    finally:
        session_store.read = saved


WORKZILLA_STATE_JS = r"""
() => ({
    cards: document.querySelectorAll('.subscription-landing-open-order').length,
    react: Array.from(document.querySelectorAll('body *'))
        .filter((el) => Object.keys(el).some((key) => key.startsWith('__reactFiber$'))).length,
    ready: document.readyState,
})
"""


def workzilla_report(session: dict | None, owner: int | None, token: str) -> None:
    """Чем отвечает Workzilla чтению с этой машины: страница заданий — тем же путём, каким её
    открывает бот, по шагам, затем настоящий код адаптера. Только чтение, без нажатий:
    дома страница читается, а с сервера нет — здесь видно, что именно видит сервер."""
    from playwright.sync_api import sync_playwright

    from flbot.platforms import session_store, workzilla
    from flbot.platforms.base import PlatformError
    from flbot.platforms.browser_launch import browser_channel, session_window
    from flbot.platforms.http_utils import HttpClient

    engine = browser_channel() or "встроенный Chromium"
    print(f"\nWorkzilla: браузер {engine} · вход владельца {'есть' if session else 'НЕТ'}", flush=True)
    if session is None:
        return
    errors: list[str] = []
    failed: list[str] = []
    with sync_playwright() as playwright, session_window(playwright, session) as context:
        page = context.new_page()
        page.on(
            "pageerror",
            lambda exc: errors.append(mask(str(exc).splitlines()[0])[:120]) if len(errors) < 5 else None,
        )
        page.on(
            "response",
            lambda response: failed.append(f"{response.status} {path_of(response.url)}")
            if response.status >= 400 and len(failed) < 8
            else None,
        )
        started = time.monotonic()
        try:
            page.goto(workzilla.SHOWCASE, wait_until="domcontentloaded", timeout=60_000)
            outcome = "открылась"
        except Exception as exc:  # noqa: BLE001
            outcome = f"НЕ открылась — {reason(exc)}"
        first: dict[str, str] = {}
        seen = {"cards": 0, "react": 0, "ready": ""}
        rows = 0
        for _ in range(90):  # до 45 секунд: карточки приходят позже разметки
            try:
                seen = page.evaluate(WORKZILLA_STATE_JS)
                rows = len(page.evaluate(workzilla._JS_EXTRACT))
            except Exception as exc:  # noqa: BLE001 — страница перерисовывается или ушла
                seen, rows = {"cards": -1, "react": -1, "ready": "?"}, -1
                if len(errors) < 5:
                    errors.append(f"чтение страницы: {exc.__class__.__name__}")
            for name, value in (("карточки", seen["cards"]), ("строки", rows)):
                if value > 0 and name not in first:
                    first[name] = f"{time.monotonic() - started:.1f} с"
            if rows:
                break
            page.wait_for_timeout(500)
        try:
            title = mask((page.title() or "")[:80])
            body = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        except Exception:  # noqa: BLE001
            title, body = "", ""
        marks = [mark for mark in MARKS if mark in body.lower()]
        start = re.sub(r"\d[\d\s]*\d", "<n>", re.sub(r"\s+", " ", body))[:170]
        on_login = workzilla.LOGIN_PART in page.url
        print(
            f"страница заданий: {outcome} · путь {path_of(page.url)} · на странице входа: {on_login}"
            f" · {time.monotonic() - started:.0f} с",
            flush=True,
        )
        print(
            f"    карточек {seen['cards']} · элементов React {seen['react']} · строк чтения {rows}"
            f" · появились: {first or 'ничего'} · документ «{seen['ready']}»",
            flush=True,
        )
        print(f"    заголовок: «{title}» · слова заглушки: {marks or '—'}", flush=True)
        print(f"    начало текста: «{start}»", flush=True)
        print(f"    ошибки страницы: {errors or '—'} · ответы 400+: {failed or '—'}", flush=True)
    saved = session_store.read
    session_store.read = lambda platform, *_: session if platform == "workzilla" else saved(platform, *_)
    try:
        adapter = workzilla.WorkzillaAdapter(
            HttpClient(), ROOT / "workspace" / "profiles" / "workzilla", token
        )
        adapter.owner_id = owner
        started = time.monotonic()
        try:
            orders = asyncio.run(adapter.fetch_orders())
            print(
                f"настоящий код бота: заказов {len(orders)} · {time.monotonic() - started:.0f} с"
                f" · пояснение «{mask(adapter.remark)}»",
                flush=True,
            )
        except PlatformError as exc:
            print(f"настоящий код бота: ошибка «{mask(str(exc))}»", flush=True)
    finally:
        session_store.read = saved


async def owner_id() -> int | None:
    db = await Database.open(ROOT / "data" / "flbot.db")
    try:
        return await db.kv_get(OWNER_KEY)
    finally:
        await db.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    flru = "--flru" in sys.argv
    if flru and "--workzilla" not in sys.argv and "--load" not in sys.argv:
        run(Live({}), 1, None, flru=True)  # лента FL.ru читается без входа — состояние не нужно
        return
    if "--live" in sys.argv:
        from probes.check_offer_form import _token, live_session

        session = live_session("workzilla")
        if session is None:
            raise SystemExit("в сохранении состояния нет входа владельца на Workzilla")
        run(Live(session), 1, (session, None, _token()), flru=flru)
        return
    owner = asyncio.run(owner_id())
    if owner is None:
        raise SystemExit("в состоянии нет владельца")
    token = Env().session_key
    run(
        ReadOnly(Env().telegram_bot_token),
        int(owner),
        (session_store.read("workzilla", int(owner), token), int(owner), token),
        flru=flru,
    )


if __name__ == "__main__":
    main()
