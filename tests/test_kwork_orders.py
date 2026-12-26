"""«Мои заказы» продавца на Kwork — в Telegram: новый заказ, переход в работу, сдача и завершение.
Заказ, купленный через кворк, в «Моих откликах» не виден — список заказов бот читает тем же входом.

Строение карточки — по скрипту самой страницы заказов (orders_*.js, components/order-list/order-item);
строение ответа сверено 26.12.2026 на пустом списке входом владельца (только чтение).
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from flbot.db import Database
from flbot.platforms import kwork_cabinet as kc
from flbot.telegram import cabinet
from tests.test_cabinet import ME, cabinet_app, dialogue
from tests.test_sections import ordered, sections_app
from tests.test_sessions_transfer import FakeCallback, callbacks

ENTRY = {
    "id": 501234,
    "kworkId": 9001,
    "title": "Сделаю бота для записи клиентов",
    "status": "check",
    "inWork": False,
    "dataProvided": False,
    "displayPrice": "5 000 ₽",
    "timeLeftStr": "Осталось 2 дня",
    "orderButton": "Приступаю к работе",
    "orderButtonInactive": "",
    "isCustom": False,
    "user": {"login": "customer_one", "USERID": "900"},
    "time": 1_798_000_000,
}


def entry(order_id: int = 501234, **extra) -> dict:
    return {**ENTRY, "id": order_id, **extra}


class OrdersPage:
    """Открытая страница кабинета: отвечает на запрос списка заказов — как Kwork."""

    def __init__(self, lists: dict[str, list[dict]] | None = None, *, status: int = 200, success=True):
        self.lists = lists or {}
        self.status = status
        self.success = success
        self.asked: list[str] = []

    def evaluate(self, js: str, url: str) -> str:
        self.asked.append(url)
        tab = url.split("s=")[1].split("&")[0]
        data = {"success": self.success, "data": {"orderListData": self.lists.get(tab, [])}}
        return json.dumps({"status": self.status, "text": json.dumps(data)})


async def orders_round(monkeypatch, *, orders=(), closed=None, error="") -> dict:
    """Круг кабинета с заказами без браузера. Возвращает «состояние кабинета», которое можно менять."""
    reading: dict = {"orders": list(orders), "closed": closed or {}, "error": error, "found": {}}
    reading["closed_asked"] = 0

    async def read_cabinet(sessions, chat_id, deep=False):
        return kc.Cabinet(
            offers=[],
            chats=[],
            actor_id=ME,
            orders=[kc.parse_my_order(item, "active") for item in reading["orders"]],
            orders_closed=dict(reading["closed"]),
            orders_error=reading["error"],
        )

    async def read_chat(sessions, chat_id, login):
        return dialogue()

    async def read_closed(sessions, chat_id):
        reading["closed_asked"] = reading.get("closed_asked", 0) + 1
        return dict(reading["found"])

    monkeypatch.setattr(cabinet, "read_cabinet", read_cabinet)
    monkeypatch.setattr(cabinet, "read_chat", read_chat)
    monkeypatch.setattr(cabinet, "read_closed_orders", read_closed)
    return reading


# --- чтение списка ---


def test_order_card_is_parsed_from_the_list():
    order = kc.parse_my_order(entry(), "active")
    assert order.id == "501234" and order.title == "Сделаю бота для записи клиентов"
    assert order.status == "check" and order.tab == "active"
    assert not order.in_work and not order.data_provided and not order.is_custom
    assert order.price == 5000 and order.time_left == "Осталось 2 дня"
    assert order.button == "Приступаю к работе" and order.customer_login == "customer_one"
    assert order.kwork_id == "9001" and order.time == 1_798_000_000
    assert order.url == "https://kwork.ru/track?id=501234"
    # суммы нет, срока нет, кнопка погашена — карточка всё равно читается, без выдуманных значений
    bare = kc.parse_my_order({"id": "77", "orderButtonInactive": "Ожидает оплаты"}, "completed")
    assert bare.price is None and bare.time_left == "" and bare.button == ""
    assert bare.button_inactive == "Ожидает оплаты" and bare.tab == "completed" and bare.time == 0
    assert kc.parse_my_order({"title": "без номера"}, "active") is None
    assert kc.parse_my_order("не карточка", "active") is None
    assert kc._money(0) is None and kc._money("") is None and kc._money(3500) == 3500.0


def test_orders_list_is_read_from_the_open_cabinet_page():
    page = OrdersPage({"active": [entry()], "completed": [entry(501200, dataProvided=True)]})
    orders = kc.read_my_orders(page, ("active", "completed"))
    assert [order.id for order in orders] == ["501234", "501200"]
    assert [order.tab for order in orders] == ["active", "completed"]
    assert page.asked[0].startswith("/get_manage_orders?s=active&") and "limit=10" in page.asked[0]
    assert isinstance(kc.read_my_orders(OrdersPage(), ("active",)), list)
    # биржа не ответала или отказала — текст причины, а не пустой список
    assert isinstance(kc.read_my_orders(OrdersPage(status=500), ("active",)), str)
    assert isinstance(kc.read_my_orders(OrdersPage(success=False), ("active",)), str)
    assert "не прочитались" in kc.read_my_orders(object(), ("active",))


def test_cabinet_round_reads_orders_with_the_offers(monkeypatch):
    monkeypatch.setattr(kc, "_open_cabinet", lambda *args: ("state", None, object()))
    monkeypatch.setattr(kc, "read_offers", lambda page, deep=True: [])
    monkeypatch.setattr(kc, "_counters", lambda page: {"orders": "1", "unread": 0})
    monkeypatch.setattr(kc, "read_inbox", lambda page: (ME, []))
    tabs: list[tuple[str, ...]] = []

    def orders(page, wanted=("active",)):
        tabs.append(wanted)
        numbers = {"active": 1, "completed": 2, "cancelled": 3}
        return [kc.parse_my_order(entry(numbers[tab]), tab) for tab in wanted]

    monkeypatch.setattr(kc, "read_my_orders", orders)
    sessions = SimpleNamespace(sources=lambda *args: ["state"], remember=lambda *args: None)
    light = kc._read_cabinet(sessions, 1)
    assert [order.id for order in light.orders] == ["1"] and light.orders_closed == {}
    full = kc._read_cabinet(sessions, 1, deep=True)
    assert tabs == [(kc.ORDER_TABS[0],), kc.ORDER_TABS]
    assert [order.id for order in full.orders] == ["1"]
    assert full.orders_closed == {"2": "completed", "3": "cancelled"}
    # список не прочитался — кабинет в остальном прочитан, причина рядом
    monkeypatch.setattr(kc, "read_my_orders", lambda page, wanted: "«Мои заказы» Kwork не отдал список")
    broken = kc._read_cabinet(sessions, 1)
    assert broken.error == "" and broken.orders == []
    assert broken.orders_error == "«Мои заказы» Kwork не отдал список"


# --- заказы приходят в Telegram ---


async def test_new_order_comes_to_telegram_with_what_to_press(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = await orders_round(monkeypatch)
        await app.check_cabinets()  # первое чтение — молчаливое: прежние заказы не «новые»
        assert app.bot.sent == [] and await db.kv_get("korders:1") == {}

        reading["orders"] = [entry()]
        await app.check_cabinets()
        text = app.bot.sent[0][1]
        assert "🎉 <b>Новый заказ на Kwork</b> — «Сделаю бота для записи клиентов»" in text
        assert "💰 5 000 ₽ · 🕐 Осталось 2 дня" in text
        assert "На Kwork нажми «Приступаю к работе» в заказе." in text
        assert '<a href="https://kwork.ru/track?id=501234">🔗 Заказ на Kwork</a>' in text
        saved = await db.kv_get("korders:1")
        assert saved["501234"]["login"] == "customer_one" and saved["501234"]["since"] == 1_798_000_000
        assert saved["501234"]["title"] == "Сделаю бота для записи клиентов"

        reading["orders"] = [entry(inWork=True)]
        await app.check_cabinets()
        assert "🛠 <b>Заказ в работе</b> — «Сделаю бота для записи клиентов»" in app.bot.sent[-1][1]

        reading["orders"] = [entry(inWork=True, dataProvided=True)]
        await app.check_cabinets()
        assert "📦 <b>Работа сдана</b>" in app.bot.sent[-1][1]

        reading["orders"], reading["closed"] = [], {"501234": "completed"}
        await app.check_cabinets()
        done = app.bot.sent[-1][1]
        assert "✅ <b>Заказ выполнен</b> — «Сделаю бота для записи клиентов»" in done
        assert "балансе Kwork" in done
        assert (await db.kv_get("korders:1"))["501234"]["closed"] is True
        sent = len(app.bot.sent)
        await app.check_cabinets()  # закрытый заказ больше не тревожит
        assert len(app.bot.sent) == sent
    finally:
        await db.close()


async def test_order_that_left_the_active_list_is_looked_up_among_closed_ones(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = await orders_round(monkeypatch, orders=[entry()])
        await app.check_cabinets()
        assert "🛒 На Kwork у тебя 1 заказ в работе" in app.bot.sent[0][1]  # первое чтение — одним словом
        reading["orders"] = []  # ушёл из активных, а завершённые в этом круге не читались
        await app.check_cabinets()
        assert reading["closed_asked"] == 1 and len(app.bot.sent) == 1  # не нашёлся — молчит
        assert not (await db.kv_get("korders:1"))["501234"].get("closed")
        reading["found"] = {"501234": "cancelled"}
        await app.check_cabinets()
        assert "✗ <b>Заказ отменён</b> — «Сделаю бота для записи клиентов»" in app.bot.sent[-1][1]
        assert (await db.kv_get("korders:1"))["501234"]["tab"] == "cancelled"
    finally:
        await db.close()


async def test_orders_that_did_not_read_change_nothing(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = await orders_round(monkeypatch, orders=[entry()])
        await app.check_cabinets()
        sent = len(app.bot.sent)
        reading["orders"], reading["error"] = [], "«Мои заказы» Kwork не отдал список заказов"
        await app.check_cabinets()
        assert len(app.bot.sent) == sent and not reading["closed_asked"]
        assert not (await db.kv_get("korders:1"))["501234"].get("closed")
    finally:
        await db.close()


# --- разделы: заказ в работе и чат с его заказчиком ---


def noted(**extra) -> dict:
    return {
        "tab": "active",
        "in_work": False,
        "data_provided": False,
        "title": "Сделаю бота для записи клиентов",
        "login": "customer_one",
        "price": 5000.0,
        "since": 1_798_000_000.0,
        **extra,
    }


async def test_order_created_from_an_offer_is_not_announced_twice(tmp_path, monkeypatch):
    """Заказ из отклика бот уже объявил строкой отклика; в разделе он стоит одной карточкой — от отклика."""
    app, db, _engine = await sections_app(tmp_path, monkeypatch)
    try:
        reading = await orders_round(monkeypatch)
        await app.check_cabinets()
        await ordered(db, "3277941", "customer_one", since=time.time())  # «Заказ создан» в этом же круге
        reading["orders"] = [entry()]
        await app.check_cabinets()
        assert not any("Новый заказ на Kwork" in text for text in app.bot.sent)
        assert (await db.kv_get("korders:1"))["501234"]["want"] == "3277941"
        assert [item.key for item in await app.inwork_items(1)] == ["kwork:3277941"]
        assert await app.chat_logins(1) == ["customer_one"]
    finally:
        await db.close()


async def test_kwork_order_is_in_the_in_work_section_and_in_chats(tmp_path, monkeypatch):
    app, db, _engine = await sections_app(tmp_path, monkeypatch)
    try:
        await db.kv_set("korders:1", {"501234": noted()})
        items = await app.inwork_items(1)
        assert [item.key for item in items] == ["korder:501234"]
        text, markup = await app.inwork_card(1, items[0])
        assert "🛒 <b>Сделаю бота для записи клиентов</b>\n💰 5 000 ₽" in text
        assert "✋ Ждёт: на Kwork нажми «Приступаю к работе» в заказе" in text
        keys = [key for key in callbacks(markup) if key]
        assert "sec:talk:customer_one" in keys and "sec:close:korder:501234" in keys
        assert not any(key.startswith("run:") for key in keys)  # ТЗ по этому заказу бот не получал
        links = [
            button.url for row in markup.inline_keyboard for button in row if getattr(button, "url", None)
        ]
        assert links == ["https://kwork.ru/track?id=501234"]
        assert await app.chat_logins(1) == ["customer_one"]

        await db.kv_set("korders:1", {"501234": noted(in_work=True)})
        assert "🛠 Заказ в работе на Kwork" in (await app.inwork_card(1, items[0]))[0]
        await db.kv_set("korders:1", {"501234": noted(in_work=True, data_provided=True)})
        assert "📦 Работа сдана — заказчик проверяет её на Kwork" in (await app.inwork_card(1, items[0]))[0]

        await db.kv_set("korders:1", {"501234": noted()})
        click = FakeCallback(1, "sec:close:korder:501234")
        await app.cb_section(click)  # «✅ Заказ завершён»: из списка убрал, на Kwork он на своём месте
        assert (await db.kv_get("korders:1"))["501234"]["closed"] is True
        assert await app.inwork_items(1) == []
        assert await app.chat_logins(1) == ["customer_one"]  # чат с заказчиком остаётся, как у откликов
    finally:
        await db.close()
