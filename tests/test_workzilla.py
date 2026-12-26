"""Workzilla: аккаунт без подписки видит витрину заданий — отклик по ним закрыт. Витрину бот
не выдаёт за заказы, а объясняет в статусе; список со ссылками (с подпиской) — читает."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from flbot.core.pipeline import PLATFORM_TITLES, Processed, Verdict, order_card
from flbot.platforms import http_utils, workzilla
from flbot.platforms.base import NoSession, PlatformError
from flbot.platforms.http_utils import FetchError, HttpClient
from flbot.platforms.registry import NO_SESSION_RETRY, PlatformStatus, Registry, failure_of, refusal_of
from flbot.platforms.workzilla import SHOWCASE, SHOWCASE_NOTE, SIMPLE, WorkzillaAdapter, parse_card

NO_LOGIN = "входа нет — лента заданий видна только вошедшим"

# Страница заданий как её рисует биржа без подписки: карточка — кнопка без ссылки, заказ —
# в React над ней. Названия выдуманные, номера — из головы.
_HEAD = """<!doctype html><html><body>
<div class="subscription-landing-open-orders">
<div class="subscription-landing-open-orders__header">
<span class="subscription-landing-open-orders__header-text-1">Сейчас размещено</span>
<span class="subscription-landing-open-orders__header-text-2">1464 задания</span>
</div>
<div class="subscription-landing-open-orders__orders-list">
"""
_TAIL = """</div>
<a class="subscription-landing-open-orders__next-button">Показать еще</a>
</div>
<script>
const ORDERS = [
  {id: 311, subject: 'Рекламный текст для магазина', price: 400},
  {id: 42, subject: 'Сделать аналитику по интернет-магазину', price: 4250},
  {id: 970, subject: 'Настроить рекламный кабинет', price: 1000},
  null,
  {id: 42, subject: 'Сделать аналитику по интернет-магазину', price: 4250},
];
const cards = [...document.querySelectorAll('.subscription-landing-open-order')];
cards.forEach((card, index) => {
  const order = ORDERS[index];
  if (!order) return;
  card['__reactFiber$demo'] = {
    memoizedProps: {className: 'subscription-landing-open-order', onClick() {}, children: []},
    return: {memoizedProps: {order, scrollToNecessarySteps() {}}, return: {memoizedProps: {}}},
  };
});
</script>
</body></html>"""


def _card(title: str) -> str:
    return f"""<div class="subscription-landing-open-order">
<div class="subscription-landing-open-order__header">
<div class="subscription-landing-open-order__title">{title}</div>
<div class="subscription-landing-open-order__price-value">400</div>
</div>
<div class="subscription-landing-open-order__body">Описание задания на карточке</div>
</div>
"""


SHOWCASE_PAGE = (
    _HEAD
    + _card("Рекламный текст для магазина")
    + _card("Сделать аналитику по интернет-магазину")
    + _card("Настроить рекламный кабинет")
    + _card("Карточка без данных заказа")
    + _card("Сделать аналитику по интернет-магазину")
    + _TAIL
)

# Та же страница с подпиской: обычный список со ссылками на задания.
LINKED_PAGE = """<!doctype html><html><body><main class="order-list">
<article><h3 class="order-title">Собрать таблицу по 275 строкам</h3>
<p>Нужен Excel: собрать данные в одну таблицу, посчитать суммы по месяцам и сделать сводку.</p>
<div class="order-price">1 500 ₽</div><a href="/orders/55601">Откликнуться</a></article>
<article><h3 class="order-title">Написать пять статей</h3>
<p>Темы пришлю, объём — по 3 000 знаков, без воды, с проверкой на уникальность.</p>
<div class="order-price">5 000 ₽</div><a href="https://client.work-zilla.com/orders/55602">Откликнуться</a>
</article>
</main></body></html>"""


class FakePage:
    """Страница биржи без браузера: что вернёт сценарий чтения и куда уведёт адрес."""

    def __init__(self, pages: dict[str, list] | None = None, *, lands_on: str = "", leaves_later=""):
        self.pages = pages or {}
        self.lands_on = lands_on  # куда биржа уводит адрес сразу
        self.leaves_later = leaves_later  # а сюда — скриптом, когда страница уже собралась
        self.url = ""
        self.now = 0.0  # часы страницы: пауза страницы двигает их, а не тест
        self.visited: list[str] = []
        self.shots: list[str] = []
        self.reads: list[str] = []

    def goto(self, url, **_options) -> None:
        self.visited.append(url)
        self.url = self.lands_on or url

    def evaluate(self, _script):
        self.reads.append(self.url)
        if self.leaves_later:  # биржа увела на вход скриптом, когда страница уже собралась
            self.url, self.leaves_later = self.leaves_later, ""
        return list(self.pages.get(self.url, []))

    def wait_for_timeout(self, ms) -> None:
        self.now += ms / 1000

    def screenshot(self, path, **_options) -> None:
        self.shots.append(path)


def _patched(adapter, context, monkeypatch, *, shots) -> WorkzillaAdapter:
    monkeypatch.setattr(adapter, "_context", context)
    monkeypatch.setattr(workzilla, "SCREENSHOTS", shots)
    monkeypatch.setattr(workzilla, "PAGE_WAIT_MS", 600)
    return adapter


def _fake_adapter(page: FakePage, tmp_path, monkeypatch) -> WorkzillaAdapter:
    monkeypatch.setattr(workzilla, "CLOCK", lambda: page.now)
    return _patched(
        WorkzillaAdapter(HttpClient(), tmp_path / "profile"),
        _context_of(page),
        monkeypatch,
        shots=tmp_path / "shots",
    )


def _context_of(page: FakePage):
    @contextmanager
    def context(_playwright):
        yield SimpleNamespace(new_page=lambda: page)

    return context


def test_card_with_a_link_is_read_and_its_reply_price_is_left_to_the_owner():
    order = parse_card(
        {
            "href": "/task/12345",
            "title": "Настроить рекламную кампанию",
            "description": "Нужен специалист по Яндекс Директ",
            "price": "1 500 ₽",
            "category": "Реклама",
        }
    )
    assert order is not None
    assert order.external_id == "12345"
    assert order.budget_min == 1500
    assert order.url == "https://client.work-zilla.com/task/12345"  # ссылка в кабинете — относительная
    assert order.free_to_reply is None  # решает фильтр «только бесплатные отклики»
    assert order.published_at is None  # даты публикации у списка нет
    assert parse_card({"href": "/tasks", "title": "не задача"}) is None
    assert parse_card({"href": "/order/98765", "title": ""}) is None  # без заголовка карточка не считается
    absolute = parse_card({"href": "https://client.work-zilla.com/order/98765", "title": "Собрать таблицу"})
    assert absolute is not None and absolute.external_id == "98765"


def test_every_exchange_has_a_readable_name_on_the_card():
    assert PLATFORM_TITLES["workzilla"] == "Workzilla" and PLATFORM_TITLES["zelenka"] == "Zelenka.work"


CARDS = [{"id": "311"}, {"id": "42"}, {"id": "970"}]
LINKS = [
    {"href": "/orders/55601", "title": "Собрать таблицу", "price": "1 500 ₽"},
    {
        "href": "https://client.work-zilla.com/orders/55602",
        "title": "Написать пять статей",
        "price": "5 000 ₽",
    },
]


async def test_showcase_is_not_given_out_as_orders_and_explains_itself(tmp_path, monkeypatch):
    page = FakePage({SHOWCASE: CARDS, SIMPLE: []})
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    assert await adapter.fetch_orders() == []  # откликнуться по витрине нельзя — заказов нет
    assert adapter.remark == SHOWCASE_NOTE.format(count=3)
    assert page.visited == [SHOWCASE, SIMPLE]  # после витрины смотрим раздел «Без подписки»
    assert page.shots == []  # витрина — не поломка, снимок не нужен


async def test_showcase_does_not_open_the_exchange_every_round(tmp_path, monkeypatch):
    """Подписку не покупали — страница та же: биржу лишний раз не открываем, а через полчаса
    смотрим снова."""
    page = FakePage({SHOWCASE: CARDS, SIMPLE: []})
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    await adapter.fetch_orders()
    assert await adapter.fetch_orders() == [] and adapter.remark
    assert len(page.visited) == 2  # второй круг — без захода на биржу
    page.now += workzilla.SHOWCASE_AGAIN_SEC + 1
    assert await adapter.fetch_orders() == []
    assert len(page.visited) == 4  # полчаса прошли — снова посмотрели


async def test_orders_with_links_are_brought_even_beside_a_showcase(tmp_path, monkeypatch):
    """Раздел «Без подписки» открыл задания: несутся они, витрина не мешает."""
    page = FakePage({SHOWCASE: CARDS, SIMPLE: LINKS})
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    orders = await adapter.fetch_orders()
    assert [order.external_id for order in orders] == ["55601", "55602"]
    assert orders[0].budget_min == 1500
    assert adapter.remark == "" and len(page.visited) == 2


async def test_page_without_orders_says_so_with_a_screenshot(tmp_path, monkeypatch):
    page = FakePage({SHOWCASE: [], SIMPLE: []})
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    with pytest.raises(PlatformError, match="заданий на странице не нашлось.*снимок: workzilla-unparsed.png"):
        await adapter.fetch_orders()
    assert page.visited == [SHOWCASE, SIMPLE]
    # имя снимка постоянное: текст ошибки от раза к разу тот же — одна тревога на запуск
    assert page.shots and Path(page.shots[0]).name == "workzilla-unparsed.png"
    # второй адрес ждём меньше: первый уже показал, что вход жив; на обоих ждали до конца
    assert [workzilla.wait_budget(0), workzilla.wait_budget(1)] == [600, 300]
    assert page.now == pytest.approx(1.5)  # на обоих ждали до конца; срок округляется вверх до паузы
    assert page.reads == [SHOWCASE] * 3 + [SIMPLE] * 2
    assert adapter.remark == ""


async def test_no_login_at_all_is_not_a_failure(tmp_path, monkeypatch):
    """Платному боту вход на Workzilla не передавали: читать нечего, но это не сбой — без пауз
    и без инструкции «как войти» в каждой строке статуса."""
    monkeypatch.setattr(workzilla, "ON_WINDOWS", False)
    monkeypatch.setattr(workzilla.session_store, "read", lambda *_args: None)
    adapter = WorkzillaAdapter(HttpClient(), tmp_path / "profile")
    with pytest.raises(NoSession, match="^входа нет — лента заданий видна только вошедшим$") as caught:
        await adapter.fetch_orders()
    assert isinstance(caught.value, PlatformError)


async def test_away_to_login_is_reported_at_once(tmp_path, monkeypatch):
    login = "https://client.work-zilla.com/account/login?ReturnUrl=%2Ffreelancer"
    page = FakePage({SHOWCASE: CARDS}, lands_on=login)
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    with pytest.raises(PlatformError, match="входа нет"):
        await adapter.fetch_orders()
    assert page.reads == [] and page.now == 0  # на странице входа ждать заданий нечего


async def test_login_that_comes_up_later_is_seen_too(tmp_path, monkeypatch):
    """Биржа может увести на вход скриптом, когда страница уже открылась: пустой список тогда
    не значит, что заданий нет."""
    page = FakePage({SHOWCASE: []}, leaves_later="https://client.work-zilla.com/account/login")
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    with pytest.raises(PlatformError, match="входа нет"):
        await adapter.fetch_orders()
    assert page.shots == [] and page.visited == [SHOWCASE]


async def test_cards_that_arrive_later_are_waited_for(tmp_path, monkeypatch):
    """Страница собралась раньше данных биржи: пустой первый взгляд не значит, что заданий нет."""
    page = FakePage()
    answers = iter([[], [], CARDS, CARDS, [], []])
    monkeypatch.setattr(page, "evaluate", lambda _script: next(answers))
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    assert await adapter.fetch_orders() == []
    assert adapter.remark == SHOWCASE_NOTE.format(count=3) and page.shots == []
    assert page.now == pytest.approx(2.5)  # ждали карточки, перечитали список, коротко — второй адрес


async def test_a_list_that_is_still_growing_is_reread(tmp_path, monkeypatch):
    """Карточки приходят списком, когда страница получит данные биржи: через секунду список
    перечитываем — первый раз он мог успеть отрисоваться наполовину."""
    page = FakePage()
    answers = iter([LINKS[:1], LINKS])
    monkeypatch.setattr(page, "evaluate", lambda _script: next(answers))
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    orders = await adapter.fetch_orders()
    assert [order.external_id for order in orders] == ["55601", "55602"]  # взяли выросший список
    assert page.visited == [SHOWCASE]  # второй адрес не нужен: задания уже найдены


async def test_a_list_that_shrank_keeps_the_first_read(tmp_path, monkeypatch):
    page = FakePage()
    answers = iter([LINKS, LINKS[:1]])
    monkeypatch.setattr(page, "evaluate", lambda _script: next(answers))
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    assert len(await adapter.fetch_orders()) == 2


async def test_a_broken_page_is_one_type_of_error(tmp_path, monkeypatch):
    page = FakePage({SHOWCASE: []})
    monkeypatch.setattr(page, "goto", broken)
    adapter = _fake_adapter(page, tmp_path, monkeypatch)
    with pytest.raises(PlatformError, match="страница не открылась"):
        await adapter.fetch_orders()


def broken(*_args, **_options) -> None:
    raise OSError("сеть пропала")


def test_status_line_explains_a_showcase():
    adapter = SimpleNamespace(title="Workzilla", remark="")
    status = PlatformStatus(adapter, last_count=0)
    now = datetime.now(UTC)
    assert status.line(now) == "· Workzilla: 0 заказов"
    adapter.remark = SHOWCASE_NOTE.format(count=45)
    assert status.line(now) == f"· Workzilla: 0 заказов — {adapter.remark}"
    assert "— " not in PlatformStatus(SimpleNamespace(title="Kwork"), last_count=3).line(now)


def test_the_log_names_a_failure_without_its_secrets():
    """Журнал открыт всем: чужая ошибка — только класс (в её тексте бывает адрес с ключом),
    у HTTP-ответа — ещё код, а слова PlatformError — наши собственные, идут целиком."""
    request = httpx.Request("GET", "https://example.test/rss")
    response = httpx.Response(403, request=request)
    http_error = httpx.HTTPStatusError(
        "403 — https://example.test/rss?key=секрет", request=request, response=response
    )
    assert failure_of(http_error) == "HTTPStatusError HTTP 403"
    # «HTTP 403 — адрес ленты»: адрес не показываем, код — показываем
    refused = FetchError("HTTP 403 — https://example.test/rss?key=секрет")
    assert failure_of(refused) == "FetchError HTTP 403"
    assert failure_of(FetchError("ReadTimeout — https://example.test/rss")) == "FetchError"
    assert failure_of(OSError("секрет в адресе запроса")) == "OSError"
    words = "Kwork: каталог не загрузился (категория 14, стр. 1: TimeoutError)"
    assert failure_of(PlatformError(words)) == words
    assert failure_of(PlatformError("а" * 300)) == "а" * 160


async def test_no_login_at_all_is_quiet(tmp_path, monkeypatch, caplog):
    """Платному боту вход на Workzilla никто не передавал. Это не сбой: в журнале — ни строки,
    в статусе — спокойная строка вместо «паузы после ошибки», а раз в полчаса биржа
    проверяет, не появился ли вход. Появился — строка становится обычной."""
    monkeypatch.setattr(workzilla, "ON_WINDOWS", False)  # на сервере профиля компьютера нет
    monkeypatch.setattr(workzilla.session_store, "read", lambda *_args: None)
    registry = Registry(HttpClient(), workzilla_profile=tmp_path / "profile")
    for status in registry.statuses.values():  # прочие биржи в тесте молчат — без сети
        if status is not registry.statuses["workzilla"]:
            monkeypatch.setattr(status.adapter, "fetch_orders", empty_fetch)
    with caplog.at_level(logging.WARNING, logger="flbot.platforms.registry"):
        assert await registry.fetch_orders() == []
    assert "Workzilla" not in caplog.text
    status = registry.statuses["workzilla"]
    assert (status.error, status.failures, status.missing) == (None, 0, NO_LOGIN)
    now = datetime.now(UTC)
    assert status.line(now) == f"· Workzilla: {NO_LOGIN}"
    assert not status.available(now) and status.available(now + NO_SESSION_RETRY)

    monkeypatch.setattr(workzilla, "ON_WINDOWS", True)  # вход появился
    monkeypatch.setattr(WorkzillaAdapter, "fetch_orders", lambda _self: orders_fetch())
    status.retry_at = now - timedelta(seconds=1)  # …и прошла пауза, через которую биржа проверяется
    assert len(await registry.fetch_orders()) == 2
    assert (status.error, status.missing) == (None, None)
    assert status.line(now) == "· Workzilla: 2 заказов"


async def orders_fetch():
    return [SimpleNamespace(), SimpleNamespace()]


async def test_a_failed_exchange_leaves_a_trace_without_its_words(tmp_path, monkeypatch, caplog):
    """Почему биржа замолчала, видно в журнале — но без её текста: он уходит человеку
    в статус, а журнал открыт всем."""
    registry = Registry(HttpClient(), workzilla_profile=tmp_path / "profile")
    for status in registry.statuses.values():  # прочие биржи в тесте молчат — без сети
        monkeypatch.setattr(status.adapter, "fetch_orders", empty_fetch)
    monkeypatch.setattr(registry.statuses["kwork"].adapter, "fetch_orders", broken_fetch)
    with caplog.at_level(logging.WARNING, logger="flbot.platforms.registry"):
        assert await registry.fetch_orders() == []
    assert "Kwork не прочиталась: OSError" in caplog.text
    assert "секрет в адресе запроса" not in caplog.text
    assert registry.statuses["kwork"].error == "секрет в адресе запроса"  # владельцу — целиком


async def test_exchange_refusal_is_waited_out_quietly(tmp_path, monkeypatch):
    """Биржа ответила отказом (HTTP 403): это не поломка — бот молча перечитывает, в статусе —
    спокойная строка без адреса ленты. Тревога владельцу — только с третьего отказа подряд:
    сколько уже длится и когда следующая попытка. Отдала — серия неудач забыта."""
    registry = Registry(HttpClient(), workzilla_profile=tmp_path / "profile")
    for status in registry.statuses.values():  # прочие биржи в тесте молчат — без сети
        monkeypatch.setattr(status.adapter, "fetch_orders", empty_fetch)
    flru = registry.statuses["flru"]
    monkeypatch.setattr(flru.adapter, "fetch_orders", refused_fetch)

    assert await registry.fetch_orders() == []
    assert (flru.error, flru.refused, flru.failures) == (REFUSED, "403", 1)
    assert flru.failing_since is not None and not flru.long_refusal()
    now = datetime.now(UTC)
    assert flru.line(now) == "· FL.ru: биржа сейчас не отдаёт заказы (HTTP 403) — прочитаю снова через 5 мин"
    assert refusal_of(FetchError("HTTP 404 — https://example.test/rss")) is None  # «не найдено» — не отказ
    assert refusal_of(FetchError("ReadTimeout — https://example.test/rss")) is None

    for expected in (2, 3):
        flru.retry_at = now - timedelta(seconds=1)  # пауза после отказа прошла
        assert await registry.fetch_orders() == []
        assert flru.failures == expected
    assert flru.long_refusal()
    flru.failing_since, flru.retry_at = now, now + timedelta(minutes=20)
    assert flru.refusal_text(now + timedelta(minutes=15)) == (
        "биржа не отдаёт заказы (HTTP 403) уже 15 мин — попробую ещё раз через 5 мин. Это ответ самой биржи."
    )

    monkeypatch.setattr(flru.adapter, "fetch_orders", orders_fetch)
    flru.retry_at = now - timedelta(seconds=1)
    assert len(await registry.fetch_orders()) == 2
    assert (flru.error, flru.refused, flru.failures, flru.failing_since) == (None, None, 0, None)
    assert flru.line(now) == "· FL.ru: 2 заказов"


REFUSED = "HTTP 403 — https://www.fl.ru/rss/all.xml"


async def refused_fetch():
    raise FetchError(REFUSED)


async def test_brief_refusal_is_retried_and_logged_by_site_name(monkeypatch, caplog):
    """Один отказ биржи — страница берётся повтором, без ошибки наверх; в журнал — только имя
    сайта, без адреса с параметрами. «Не найдено» (404) повторять нечего — одна попытка."""
    http = HttpClient()
    url = "https://example.test/rss/all.xml?key=секрет"
    request = httpx.Request("GET", url)
    refused, given = httpx.Response(403, request=request), httpx.Response(200, text="<rss/>", request=request)
    answers = iter([refused, given])
    asked: list[str] = []

    async def get(address: str):
        asked.append(address)
        return next(answers)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(http._client, "get", get)
    monkeypatch.setattr(http_utils.asyncio, "sleep", no_sleep)
    try:
        with caplog.at_level(logging.INFO, logger="flbot.platforms.http_utils"):
            assert await http.get_text(url) == "<rss/>"
        assert len(asked) == 2
        assert "повтором отдалась: example.test" in caplog.text and "секрет" not in caplog.text

        answers = iter([httpx.Response(404, request=request)])
        with pytest.raises(FetchError, match="HTTP 404"):
            await http.get_text(url)
        assert len(asked) == 3
    finally:
        await http.aclose()


async def empty_fetch():
    return []


async def broken_fetch():
    raise OSError("секрет в адресе запроса")


def _real(monkeypatch, tmp_path, html: str):
    """Настоящий браузер на снимке разметки биржи: первый адрес — снимок, второй — пустая страница."""
    from flbot.platforms.browser_launch import launch_browser

    first, second = tmp_path / "feed.html", tmp_path / "simple.html"
    first.write_text(html, encoding="utf-8")
    second.write_text("<!doctype html><html><body>пусто</body></html>", encoding="utf-8")
    monkeypatch.setattr(workzilla, "FEED_URLS", (first.as_uri(), second.as_uri()))

    @contextmanager
    def context(playwright):
        browser = launch_browser(playwright)
        try:
            yield browser.new_context(viewport={"width": 1366, "height": 900})
        finally:
            browser.close()

    return _patched(
        WorkzillaAdapter(HttpClient(), tmp_path / "profile"),
        context,
        monkeypatch,
        shots=tmp_path / "shots",
    )


async def test_real_showcase_is_counted_and_not_given_out_as_orders(tmp_path, monkeypatch):
    adapter = _real(monkeypatch, tmp_path, SHOWCASE_PAGE)
    assert await adapter.fetch_orders() == []
    # карточка без данных заказа пропущена, повтор — один раз
    assert adapter.remark == SHOWCASE_NOTE.format(count=3)


async def test_real_list_with_links_is_read(tmp_path, monkeypatch):
    adapter = _real(monkeypatch, tmp_path, LINKED_PAGE)
    orders = await adapter.fetch_orders()
    assert [(order.external_id, order.budget_min) for order in orders] == [("55601", 1500), ("55602", 5000)]
    assert orders[1].url == "https://client.work-zilla.com/orders/55602"
    assert adapter.remark == ""


def test_a_linked_order_card_is_readable():
    order = parse_card({**LINKS[0], "href": "https://client.work-zilla.com/orders/55601"})
    card = order_card(Processed(order, Verdict(True))).replace("\xa0", " ")
    assert card.startswith(
        "Собрать таблицу\n🌐 Workzilla · 💰 1 500 ₽\nhttps://client.work-zilla.com/orders/55601"
    )
