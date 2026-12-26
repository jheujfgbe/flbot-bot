"""После отклика на Kwork: кабинет (отклики и чаты), сообщения заказчиков с готовым ответом,
файлы, приложенные к заказу на бирже, и сдача работы заказчику в чат.

Настоящий Kwork здесь не нужен: чтение кабинета и отправка заменены загушками, а набор и
отправка сообщения проверяются на фейковой странице — по ответам, которые отдаёт сам Kwork
(его скрипты conversations-*.js).
"""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import threading
import time
import zipfile
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from flbot.core.filters import Verdict
from flbot.core.persona import save_persona
from flbot.core.pipeline import Processed
from flbot.db import Database
from flbot.models import Order
from flbot.platforms import kwork_cabinet as kc
from flbot.platforms.browser import SendResult
from flbot.telegram import bot as bot_module
from flbot.telegram import cabinet
from flbot.telegram.access import APPROVED, USERS_KEY, subscription_end
from flbot.telegram.keyboards import case_keyboard, job_keyboard
from tests.test_bot_parts import PERSONA, _order
from tests.test_sessions_transfer import FakeCallback, make_app
from tests.test_user_drafts import MINE, OWNER, USER, approve

ME = "71232"  # сам продавец на Kwork: его сообщения в чатах — не «новые»
NOW = int(time.time())
DRAFT = "Завтра пришлю выгрузку, таблицу уже смотрю."


class Chatty:
    """Бот без сети: кому что ушло, с какими кнопками и какими файлами."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.markups: list = []
        self.documents: list = []
        self.photos: list = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append((chat_id, text))
        self.markups.append(reply_markup)

    async def send_document(self, chat_id: int, document, caption: str | None = None) -> None:
        self.documents.append((chat_id, getattr(document, "filename", caption)))

    async def send_photo(self, chat_id: int, photo, caption=None, reply_markup=None) -> None:
        self.photos.append(photo)


class Talker:
    """Цепочка-заглушка для чата: на любой вопрос отвечает письмом и помнит, о чём спросили."""

    def __init__(self, answer: str = DRAFT) -> None:
        self.answer = answer
        self.prompts: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        return self.answer


class Page:
    """Страница чата без браузера: помнит, что набрали и прикрепили, и отвечает на отправку."""

    def __init__(
        self,
        *,
        reply: object = None,
        form_error: str = "",
        button_live: bool = True,
        files_state: str = "ok",
        editor_missing: bool = False,
        syncs_itself: bool = True,
    ) -> None:
        self.reply = reply  # чем Kwork отвечает на /sendmessage; None — ответа нет
        self.form_error = form_error
        self.button_live = button_live
        self.files_state = files_state
        self.editor_missing = editor_missing
        self.syncs_itself = syncs_itself  # редактор сам переносит текст в поле message_body
        self.body = ""  # скрытое поле message_body — то, что уйдёт на биржу
        self.typed: list[str] = []
        self.attachments: list[str] = []
        self.clicks = 0
        self.sends = 0  # сколько раз нажата кнопка отправки
        self.holder = SimpleNamespace(value=None)
        self.keyboard = self

    def locator(self, selector: str) -> Page:
        self.selector = selector  # кнопка какого элемента нажимается
        return self

    @property
    def first(self) -> Page:
        return self

    def wait_for(self, state: str | None = None, timeout: int | None = None) -> None:
        if self.editor_missing:
            raise RuntimeError("редактор не виден")

    def click(self, timeout: int | None = None) -> None:
        self.clicks += 1
        self.sends += self.selector == kc.CHAT_SEND_BUTTON
        if self.reply is not None:
            payload = self.reply() if callable(self.reply) else self.reply
            self.holder.value = SimpleNamespace(
                status=200, url="https://kwork.ru/sendmessage", json=lambda: payload
            )

    def inner_text(self, timeout: int | None = None) -> str:
        return "\n".join(self.typed)

    def set_input_files(self, path: str, timeout: int | None = None) -> None:
        self.attachments.append(path)

    def press(self, key: str) -> None:
        if key == "Backspace" and not self.syncs_itself:  # редактор очнулся и перенёс текст в поле
            self.body = "<div>" + "</div><div>".join(self.typed) + "</div>"

    def insert_text(self, text: str) -> None:
        self.typed.append(text)
        if self.syncs_itself:
            self.body = "<div>" + text.replace("\n", "</div><div>") + "</div>"

    def wait_for_timeout(self, ms: int) -> None:
        return None

    def wait_for_function(self, js: str, timeout: int | None = None) -> None:
        if js is kc._BUTTON_LIVE_JS and not self.button_live:
            raise RuntimeError("кнопка погашена")

    def evaluate(self, js: str) -> object:
        if js is kc._BODY_JS:
            return self.body
        if js is kc._FILES_STATE_JS:
            return self.files_state
        if js is kc._FORM_ERROR_JS:
            return self.form_error
        raise AssertionError("не ожидали такой вопрос к странице")

    @contextmanager
    def expect_response(self, predicate, timeout: int | None = None):
        yield self.holder
        if self.holder.value is None:
            raise RuntimeError("Timeout 25000ms exceeded")
        assert predicate(self.holder.value)


def offer(state: str, want_id: str = "5", **extra) -> kc.OfferState:
    fields = {
        "want_id": want_id,
        "state": state,
        "title": "Сделать парсер товаров",
        "price": 5000,
        "days": 3,
        "customer_id": "900",
        "customer_login": "customer_one",
    }
    return kc.OfferState(**{**fields, **extra})


def conversation(
    last_mid: str = "50", *, unread: int = 1, last_from: str = "900", **extra
) -> kc.Conversation:
    fields = {
        "user_id": "900",
        "login": "customer_one",
        "unread": unread,
        "last_mid": last_mid,
        "last_time": NOW,
        "last_from": last_from,
        "last_text": "Когда будет готово?",
    }
    return kc.Conversation(**{**fields, **extra})


def theirs(mid: str, text: str = "", *files: kc.CabinetFile) -> kc.ChatMessage:
    return kc.ChatMessage(mid=mid, sender="900", text=text, time=NOW, unread=True, files=files)


def dialogue(*incoming: kc.ChatMessage) -> kc.ChatRead:
    """Переписка: одно сообщение продавца и — новые сообщения заказчика."""
    mine = kc.ChatMessage(mid="10", sender=ME, text="Здравствуйте, делаю заказ.", time=NOW, mine=True)
    return kc.ChatRead(messages=[mine, *incoming])


def callbacks(markup) -> list[str]:
    return [
        str(button.callback_data)
        for row in markup.inline_keyboard
        for button in row
        if getattr(button, "callback_data", None) is not None
    ]


def said(app, chat_id: int | None = None) -> str:
    return "".join(text for whom, text in app.bot.sent if chat_id is None or whom == chat_id)


def text_message(chat_id: int, text: str):
    answers: list[str] = []

    async def answer(message: str, **kwargs) -> None:
        answers.append(message)

    return SimpleNamespace(chat=SimpleNamespace(id=chat_id), text=text, answer=answer), answers


async def cabinet_app(db, tmp_path, *, chain=None):
    """Основной бот: владелец с анкетой и входом на Kwork, пользователь с доступом."""
    app = make_app(db, chain or Talker())
    app.bot = Chatty()
    app.owner_id = OWNER
    await save_persona(db, OWNER, PERSONA)
    await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
    await db.kv_set("offers:1", {})  # кабинет уже читался: приветствие о слежке не мешает тестам
    await approve(db, USER, MINE)
    return app


def stub_reading(monkeypatch, *, offers=(), chats=()) -> dict:
    """Кабинет Kwork без браузера. Возвращает «состояние кабинета» (его можно менять по ходу теста)
    и счётчики: что бот читал и какие переписки открывал."""
    reading = {"offers": list(offers), "chats": list(chats), "dialogue": dialogue(), "opened": []}

    async def read_cabinet(sessions, chat_id, deep=False):
        reading["deep"] = deep
        return kc.Cabinet(offers=reading["offers"], chats=reading["chats"], actor_id=ME)

    async def read_chat(sessions, chat_id, login):
        reading["opened"].append(login)
        return reading["dialogue"]

    monkeypatch.setattr(cabinet, "read_cabinet", read_cabinet)
    monkeypatch.setattr(cabinet, "read_chat", read_chat)
    return reading


def stub_sending(monkeypatch) -> dict:
    """Отправка в чат без браузера: что набрано (шаг 1), что ушло (шаг 2) и чем ответит Kwork."""
    log = {"prepared": [], "sent": [], "answer": "✅ Сообщение отправлено заказчику на Kwork"}

    async def prepare(sessions, chat_id, login, text, paths=None):
        log["prepared"].append((chat_id, login, text, paths))
        return SendResult(
            False,
            "Сообщение набрано в чате, снимок в чате. Нажми «✅ Подтвердить» — отправлю.",
            needs_confirm=True,
        )

    async def send(sessions, chat_id, login, text, paths=None):
        log["sent"].append((chat_id, login, text, paths))
        return SendResult(bool(log["answer"]), log["answer"] or "Kwork не принял сообщение: лимит")

    monkeypatch.setattr(cabinet, "prepare_chat_message", prepare)
    monkeypatch.setattr(cabinet, "send_chat_message", send)
    return log


def stub_files(monkeypatch, fetched: list[tuple[str, bytes]]) -> list[list[str]]:
    """Скачивание файлов с биржи без браузера; возвращает, какие файлы бот просил каждый раз."""
    asked: list[list[str]] = []

    async def fetch(sessions, chat_id, files, **limits):
        asked.append([item["name"] for item in files])
        return fetched

    monkeypatch.setattr(cabinet, "fetch_files", fetch)
    return asked


TZ = {"name": "ТЗ.docx", "url": "https://kwork.ru/files/uploaded/tz.docx", "size": 100}
DATA = {"name": "data.xlsx", "url": "https://kwork.ru/files/uploaded/data.xlsx", "size": 200}


# --- разбор данных кабинета ---


def test_offer_state_follows_kwork_rules():
    assert kc.offer_state("active", 0) == kc.SENT  # «Ещё не просмотрено»
    assert kc.offer_state("active", 1) == kc.VIEWED  # «Просмотрено»
    assert kc.offer_state("active", 2) == kc.ORDERED  # заказчик оформил заказ прямо из отклика
    assert kc.offer_state("cancel", 2) == kc.ORDERED
    assert kc.offer_state("done", 0) == kc.ORDERED
    assert kc.offer_state("delete", 0) == kc.REJECTED
    assert kc.offer_state("stop", 0) == kc.STOPPED
    assert kc.offer_state("reject", 0) == kc.MODERATION
    assert kc.offer_state("cancel", 0) == kc.SENT  # «cancel» Kwork считает живым откликом
    assert kc.offer_state("cancel", 1) == kc.VIEWED
    assert kc.offer_state("", 0) == "unknown"


def test_offer_is_parsed_and_becomes_an_order():
    entry = {
        "id": 1,
        "userId": 71232,  # сам продавец
        "wantId": 3277941,
        "status": "active",
        "readStatus": 2,
        "comment": "Здравствуйте! Сделаю парсер &lt;b&gt;за два дня&lt;/b&gt;.",
        "order": {"price": 5000, "duration": 3 * 86_400},
        "user": {"USERID": 71232, "username": "seller", "inboxUrl": "/inbox/seller"},
        "want": {
            "id": 3277941,
            "name": "Сделать парсер товаров",
            "description": "Нужен парсинг каталога<br>на python",
            "status": "active",
            "priceLimit": 5000,
            "category_id": 41,
            "date_active": "2026-12-08 16:32:42",
            "user": {"USERID": 900, "username": "customer_one"},
            "files": [
                {"fname": "ТЗ сайт.docx", "url": "https://kwork.ru/files/uploaded/tz.docx", "size": 4287981},
                {"fname": "", "url": "https://kwork.ru/files/uploaded/links.txt", "size": 1413},
            ],
        },
    }
    state = kc.parse_offer(entry)
    assert state.state == kc.ORDERED and state.want_id == "3277941"
    assert state.customer_id == "900" and state.customer_login == "customer_one"  # заказчик, не продавец
    assert state.seller_id == "71232" and state.price == 5000 and state.days == 3
    assert state.comment == "Здравствуйте! Сделаю парсер за два дня."  # без тегов и сущностей
    assert state.description == "Нужен парсинг каталога\nна python"
    assert state.budget == 5000 and state.category == "41" and state.published == "2026-12-08 16:32:42"
    assert [file.name for file in state.files] == ["ТЗ сайт.docx", "links.txt"]
    order = state.to_order()
    assert order.platform == "kwork" and order.external_id == "3277941"
    assert order.url == "https://kwork.ru/projects/3277941" and order.title == "Сделать парсер товаров"
    assert order.budget_min == 5000 and order.currency == "RUB"
    assert order.category == "Скрипты, боты и mini apps" and order.client_name == "900"
    assert order.files[0]["name"] == "ТЗ сайт.docx" and order.free_to_reply
    assert order.published_at.isoformat() == "2026-12-08T16:32:42+03:00"


def test_conversation_and_messages_are_parsed():
    conv = kc.parse_conversation(
        {
            "USERID": 900,
            "username": "customer_one",
            "unread_count": "2",
            "MID": 50,
            "MSGFROM": 900,
            "message": "Когда <b>будет</b> готово?",
            "time": 1733600000,
            "has_active_order": "true",
        }
    )
    assert (conv.user_id, conv.login, conv.unread, conv.last_mid) == ("900", "customer_one", 2, "50")
    assert conv.last_from == "900" and conv.last_text == "Когда будет готово?" and conv.has_order
    assert conv.url == "https://kwork.ru/inbox/customer_one"
    messages = kc.parse_messages(
        [
            {"MID": 49, "MSGFROM": "71232", "message": "Здравствуйте", "time": 1, "unread": 0},
            {"MID": 50, "MSGFROM": "900", "message": "Файл внутри", "unread": 1, "created_order_id": 8},
            {"MID": 51, "MSGFROM": "900", "message": "", "files": [{"fname": "a.xlsx", "url": "/f/a.xlsx"}]},
            {"MID": 52, "MSGFROM": "900", "message": "", "files": []},  # пустое — не сообщение
        ],
        ME,
    )
    assert [message.mine for message in messages] == [True, False, False]
    assert messages[1].unread and messages[1].order_id == "8"
    assert [file.name for file in messages[2].files] == ["a.xlsx"]
    support = kc.parse_conversation({"username": "support", "is_support": True})
    assert support.is_support


def test_locked_conversation_statuses_have_words():
    assert "службой поддержки" in kc.CHAT_LOCKED[105] and "заблокирован" in kc.CHAT_LOCKED[118]


class Files:
    """Ссылки на файлы заказа: что по каждой отдаёт биржа (размер или страница входа)."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, url: str, timeout: int | None = None) -> SimpleNamespace:
        self.asked.append(url)
        answer = self.answers[url]
        if answer == "html":  # вместо файла — страница: вход не сработал
            return SimpleNamespace(
                status=200, body=lambda: b"<html>" * 10, headers={"content-type": "text/html; utf-8"}
            )
        if isinstance(answer, str):
            return SimpleNamespace(status=404, body=lambda: b"", headers={})
        return SimpleNamespace(
            status=200, body=lambda: b"x" * int(answer), headers={"content-type": "application/octet-stream"}
        )


def test_downloaded_files_fit_their_limits_and_get_safe_names(monkeypatch):
    monkeypatch.setattr(kc.time, "sleep", lambda seconds: None)
    items = [
        {"name": "../../a", "url": "https://kwork.ru/f/a"},
        {"name": "b.xlsx", "url": "https://kwork.ru/f/b"},
        {"name": "c.pdf", "url": "https://kwork.ru/f/c"},
        {"name": "login", "url": "https://kwork.ru/f/d"},
        {"name": "gone", "url": "https://kwork.ru/f/e"},
        {"name": "huge", "url": "https://kwork.ru/f/f"},
    ]
    files = Files(
        {
            "https://kwork.ru/f/a": 600,
            "https://kwork.ru/f/b": 600,
            "https://kwork.ru/f/c": 100,
            "https://kwork.ru/f/d": "html",
            "https://kwork.ru/f/e": "404",
            "https://kwork.ru/f/f": 5000,
        }
    )
    fetched: list = []
    missing = kc._download_all(files, items, 1000, fetched, budget=1000)
    assert [name for name, _ in fetched] == ["a", "c.pdf"]  # «b» не влез в общий предел
    assert fetched[0][1] == b"x" * 600
    assert [item["name"] for item in missing] == ["b.xlsx", "login", "gone", "huge"]
    alone: list = []
    assert kc._download_all(files, [items[1]], 1000, alone) == [] and alone[0][0] == "b.xlsx"
    unbounded: list = []
    kc._download_all(files, items[:3], 1000, unbounded)
    assert [name for name, _ in unbounded] == ["a", "b.xlsx", "c.pdf"]


def test_light_round_reads_chats_only_when_kwork_says_there_are_unread(monkeypatch):
    seen: dict = {"inbox": 0, "deep": [], "unread": 0}
    monkeypatch.setattr(kc, "_open_cabinet", lambda *args: ("state", None, object()))
    monkeypatch.setattr(
        kc,
        "read_offers",
        lambda page, deep=True: seen["deep"].append(deep) or [offer(kc.SENT, seller_id=ME)],
    )

    def counters(page):
        return {"orders": "2"} if seen["unread"] is None else {"orders": "2", "unread": seen["unread"]}

    def read_inbox(page):
        seen["inbox"] += 1
        return ME, [conversation()]

    monkeypatch.setattr(kc, "_counters", counters)
    monkeypatch.setattr(kc, "read_inbox", read_inbox)
    saved: list = []
    sessions = SimpleNamespace(sources=lambda *args: ["state"], remember=lambda *args: saved.append(args[2:]))

    quiet = kc._read_cabinet(sessions, 1)  # светлый круг: непрочитанных нет — чаты не читаются
    assert seen == {"inbox": 0, "deep": [False], "unread": 0}
    assert quiet.error == "" and len(quiet.offers) == 1 and quiet.active_orders == 2
    assert quiet.chats == [] and quiet.actor_id == ME  # продавец известен и из откликов

    seen["unread"] = 1
    busy = kc._read_cabinet(sessions, 1)
    assert seen["inbox"] == 1 and len(busy.chats) == 1 and busy.actor_id == ME

    seen["unread"] = 0
    full = kc._read_cabinet(sessions, 1, deep=True)  # полный круг читает всё
    assert seen == {"inbox": 2, "deep": [False, False, True], "unread": 0}
    assert len(full.chats) == 1

    seen["unread"] = None  # счётчика на странице нет — лучше перестраховаться
    kc._read_cabinet(sessions, 1)
    assert seen["inbox"] == 3
    assert saved == [("kwork", 1, "state")] * 4  # сессия обновляется после каждого удачного чтения

    sleeps: list = []
    monkeypatch.setattr(kc.time, "sleep", sleeps.append)
    monkeypatch.setattr(kc, "read_inbox", lambda page: (_ for _ in ()).throw(RuntimeError("timeout")))
    broken = kc._read_cabinet(sessions, 1, deep=True)
    assert "Чаты Kwork не прочитались: timeout" in broken.error and len(saved) == 4  # сессию не трогаем
    assert sleeps == [4, 12] and len(broken.offers) == 1  # три захода с паузами; отклики — от первого


def test_cabinet_is_entered_again_after_a_failure_but_not_after_a_lost_login(monkeypatch):
    """Страница не открылась — бот заходит ещё раз; потерянный вход повторять нечем."""
    once = kc._cabinet_once
    reads = [
        kc.Cabinet(error="Кабинет Kwork не открылся: сеть: ERR_CONNECTION_RESET"),
        kc.Cabinet(offers=[offer(kc.SENT, seller_id=ME)], error="Чаты Kwork не прочитались: timeout"),
        kc.Cabinet(offers=[offer(kc.SENT, seller_id=ME)], chats=[conversation()], actor_id=ME),
    ]
    calls: list[bool] = []

    def read(sessions, chat_id, deep=False):
        calls.append(deep)
        return reads[len(calls) - 1]

    sleeps: list = []
    monkeypatch.setattr(kc.time, "sleep", sleeps.append)
    monkeypatch.setattr(kc, "_cabinet_once", read)

    saved = kc._read_cabinet(SimpleNamespace(), 1, True)
    assert saved.error == "" and len(saved.offers) == 1 and len(saved.chats) == 1
    assert calls == [True, True, True] and sleeps == [4, 12]

    # Повторы прочитались хуже: остаются отклики первого захода и его слова об ошибке
    calls.clear()
    reads[:] = [
        kc.Cabinet(offers=[offer(kc.SENT, seller_id=ME)], error="Чаты Kwork не прочитались: timeout"),
        kc.Cabinet(error="Кабинет Kwork не открылся: timeout"),
        kc.Cabinet(error="Кабинет Kwork не открылся: timeout"),
    ]
    kept = kc._read_cabinet(SimpleNamespace(), 1)
    assert len(kept.offers) == 1 and "Чаты Kwork не прочитались" in kept.error

    monkeypatch.setattr(kc, "_cabinet_once", once)
    monkeypatch.setattr(kc, "_open_cabinet", lambda *args: "Kwork просит войти: сессия не сработала")
    lost = kc._read_cabinet(SimpleNamespace(), 1)
    assert "Kwork просит войти" in lost.error and sleeps == [4, 12, 4, 12]  # вход не вернуть повтором


def test_failure_reasons_are_short_and_hide_addresses():
    def error(text: str) -> RuntimeError:
        return RuntimeError(text)

    why = kc._why
    # Причина — по словам самой ошибки браузера, а не её класс: «Error» человеку ничего не говорит
    assert why(error("Page.goto: net::ERR_CONNECTION_RESET at https://kwork.ru/offers")) == (
        "сеть: ERR_CONNECTION_RESET"
    )
    assert why(error('Navigation to "https://kwork.ru/offers" is interrupted by another navigation')) == (
        "биржа перекинула на другую страницу"
    )
    assert why(error("Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - waiting")) == "не дождался за 60 с"
    assert why(error("browserType.launch: Failed to launch: Error: spawn chrome ENOMEM")) == (
        "браузер не запустился"
    )
    assert why(error("timeout")) == "timeout" and why(error("")) == "RuntimeError"

    # Журнал сервера публичный: адреса — только путём, без имён собеседников, параметров и вызовов
    head = kc._head(error("Page.goto: net::ERR_X at https://kwork.ru/inbox/some_customer?token=1"))
    assert head == "Page.goto: net::ERR_X at /inbox/<u>"
    assert "Call log" not in kc._head(error("x\nCall log:\n  - hidden"))


def test_offers_are_read_once_the_list_stops_growing(monkeypatch):
    """В момент готовности данных на странице бывает один отклик, а через мгновение — все:
    читать надо не первый взгляд."""
    lengths = iter([1, 4, 12, 12])
    waits: list[int] = []
    every = [
        {"wantId": str(number), "status": "active", "want": {"id": str(number), "name": f"Заказ {number}"}}
        for number in range(12)
    ]

    class Page:
        def wait_for_function(self, js, timeout=None):
            return True

        def evaluate(self, js):
            return next(lengths) if js == kc._OFFERS_LEN_JS else every

        def wait_for_timeout(self, ms):
            waits.append(ms)

    monkeypatch.setattr(kc, "_counters", lambda page: {"lastPage": 1})
    offers = kc.read_offers(Page(), deep=False)
    assert len(offers) == 12 and waits == [300, 300, 300]  # список вырос — ждём, пока не замрёт


def test_far_offers_page_that_does_not_open_leaves_the_ones_read(monkeypatch, caplog):
    """26.12.2026: с сервера дальняя страница «Моих откликов» не открылась за минуту — и весь круг
    посчитался неудачным, хотя свежая первая страница была прочитана. Дальняя страница — старые
    отклики: не открылась — остаются прочитанные, а она дождётся следующего полного круга.
    Внутренние заходы, как и первый, ждут данных страницы, а не её полной загрузки."""
    fresh = [
        {"wantId": str(number), "status": "active", "want": {"id": str(number), "name": f"Заказ {number}"}}
        for number in range(1, 13)
    ]
    older = [
        {"wantId": str(number), "status": "viewed", "want": {"id": str(number), "name": f"Заказ {number}"}}
        for number in range(13, 25)
    ]
    state: dict = {"entries": fresh}
    seen: list = []

    class Page:
        def wait_for_function(self, js, timeout=None):
            assert timeout == kc.DATA_MS

        def wait_for_load_state(self, state, timeout):
            assert (state, timeout) == ("domcontentloaded", kc.NAV_MS)
            raise RuntimeError("Navigation interrupted")  # защита биржи перезагрузила страницу

        def evaluate(self, js):
            return len(state["entries"]) if js == kc._OFFERS_LEN_JS else state["entries"]

        def wait_for_timeout(self, ms):
            return None

        def goto(self, url, wait_until, timeout):
            seen.append((url.rsplit("/", 1)[-1], wait_until, timeout))
            state["entries"] = older
            if len(seen) == 2:
                raise RuntimeError("Page.goto: Timeout 60000ms exceeded.")

    monkeypatch.setattr(kc, "_counters", lambda page: {"lastPage": 3})
    with caplog.at_level(logging.WARNING, logger="flbot.platforms.kwork_cabinet"):
        offers = kc.read_offers(Page(), deep=True)
    assert [offer.want_id for offer in offers] == [str(number) for number in range(1, 25)]
    assert seen == [("offers?page=2", "commit", kc.NAV_MS), ("offers?page=3", "commit", kc.NAV_MS)]
    assert "страница 3 «Моих откликов» не прочиталась: Page.goto: Timeout 60000ms" in caplog.text

    class Dead(Page):
        def wait_for_function(self, js, timeout=None):
            raise RuntimeError("Page.wait_for_function: Timeout 25000ms exceeded.")

    with pytest.raises(RuntimeError, match="Timeout 25000ms"):
        kc.read_offers(Dead(), deep=False)  # первая страница — обязана открыться


def test_cabinet_pages_are_read_before_the_whole_page_loads(monkeypatch):
    """Настоящий браузер на своём «Kwork»: данные страницы приходят сразу, а тяжёлый скрипт — с
    задержкой. Прежний заход ждал загрузки всей страницы и на сервере срывался минутой; теперь
    читаются данные, как только они на месте. Страница, которая не отвечает или без данных, —
    ошибка с понятным сроком."""
    stop = threading.Event()
    delay = 8.0

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, query = urlsplit(self.path).path, parse_qs(urlsplit(self.path).query)
            if path == "/slow.js":
                stop.wait(delay)  # тяжёлый скрипт: данные страницы давно на месте, а он всё едет
                body, kind = "/* приехал */", "application/javascript"
            elif path == "/offers" and query.get("page") == ["3"]:
                stop.wait(30)  # биржа не отвечает вовсе
                return
            else:
                number = 2 if query.get("page") == ["2"] else 1
                first = 12 * (number - 1) + 1
                every = [{"wantId": str(want), "status": "active"} for want in range(first, first + 12)]
                data = {} if path == "/empty" else {"offers": every, "lastPage": 3}
                script = '<script src="/slow.js"></script>' if number == 2 or path == "/empty" else ""
                body = (
                    '<!doctype html><html><head><meta charset="utf-8"><script>window.stateData = '
                    + json.dumps(data)
                    + ";</script>"
                    + script
                    + "</head><body>кабинет</body></html>"
                )
                kind = "text/html; charset=utf-8"
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            return None

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(kc, "OFFERS_URL", f"{base}/offers")
    monkeypatch.setattr(kc, "NAV_MS", 1_500)
    monkeypatch.setattr(kc, "DATA_MS", 1_500)
    try:
        from playwright.sync_api import TimeoutError as BrowserTimeout
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            page = pw.chromium.launch(headless=True).new_page()
            page.goto(kc.OFFERS_URL, wait_until="domcontentloaded")
            started = time.monotonic()
            offers = kc.read_offers(page, deep=True)
            spent = time.monotonic() - started
            assert [offer.want_id for offer in offers] == [str(number) for number in range(1, 25)]
            assert spent < delay  # вторая прочитана, не дождавшись скрипта; третья не ответила
            with pytest.raises(BrowserTimeout, match="Timeout 1500ms"):
                kc._goto_data(page, f"{base}/empty", kc._OFFERS_READY)  # данных нет — ошибка
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def test_cabinet_page_opens_before_it_is_fully_loaded_and_a_lost_login_is_seen():
    opened: dict = {}

    class Page:
        url = "https://kwork.ru/offers"

        def goto(self, url, wait_until, timeout):
            opened["wait_until"] = wait_until

        def wait_for_load_state(self, state, timeout):
            opened["load"] = state
            raise RuntimeError("Navigation interrupted")  # защита биржи перезагрузила страницу

    class Context:
        def new_page(self):
            return Page()

    class Sessions:
        def sources(self, platform, chat_id):
            return ["state"]

        def open_context(self, playwright, platform, chat_id, source):
            @contextmanager
            def window():
                yield Context()

            return window()

    with ExitStack() as stack:
        source, _context, page = kc._open_cabinet(stack, None, Sessions(), 1, kc.OFFERS_URL)
    assert source == "state" and opened == {"wait_until": "commit", "load": "domcontentloaded"}

    Page.url = "https://kwork.ru/login"
    failure = kc._open_cabinet(ExitStack(), None, Sessions(), 1, kc.OFFERS_URL)
    assert "Kwork просит войти" in failure


async def test_rounds_go_light_and_every_fifth_is_full(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = stub_reading(monkeypatch)
        for _ in range(5):
            await app.check_cabinets()
        assert reading["deep"] is True and app._cabinet_round == 5
        await app.check_cabinets()
        assert reading["deep"] is False
    finally:
        await db.close()


# --- набор и отправка сообщения: как отвечает сам Kwork ---


def test_message_is_sent_and_the_answer_of_kwork_is_read():
    page = Page(reply={"MID": 123456, "status": "success"})
    assert kc._compose(page, "Здравствуйте! Работа готова.", []) == ""
    assert page.typed == ["Здравствуйте! Работа готова."] and page.body != ""
    assert kc._press_send(page) == (True, "", False) and page.sends == 1

    refused = Page(
        reply={
            "status": "error",
            "response": "Превышен лимит сообщений",
            "errors": {"body": {"text": "Коротко"}},
        }
    )
    assert kc._press_send(refused) == (False, "Превышен лимит сообщений Коротко", False)
    assert kc._press_send(Page(reply={"notAuthorized": True})) == (False, "Kwork просит войти заново", False)
    assert kc._press_send(Page(reply={"alreadySent": True})) == (True, "", False)


def test_no_answer_from_kwork_is_never_called_a_success():
    silent = Page(reply=None)  # кнопку нажали, а запроса не было и биржа ничего не объяснила
    assert kc._press_send(silent) == (False, "", True)
    explained = Page(reply=None, form_error="Выберите заказ, к которому относится сообщение")
    assert kc._press_send(explained) == (False, "Выберите заказ, к которому относится сообщение", False)
    dead = Page(reply={"MID": 1}, button_live=False)
    assert kc._press_send(dead) == (False, "кнопка отправки неактивна", False) and dead.sends == 0


def test_text_must_reach_the_field_kwork_sends_and_files_must_upload(tmp_path):
    lazy = Page(syncs_itself=False)  # редактор принял текст, а в поле не перенёс — бот подталкивает
    assert kc._compose(lazy, "Сделаю\nза два дня", []) == "" and "Сделаю" in lazy.body
    stubborn = Page(syncs_itself=False)  # и после подталкивания в поле не перенёс
    stubborn.press = lambda key: None
    assert kc._compose(stubborn, "Сделаю", []) == "текст не дошёл до поля, которое биржа отправляет"
    missing = Page(editor_missing=True)
    assert kc._compose(missing, "text", []) == "поле сообщения не принял текст"

    archive = tmp_path / "delivery.zip"
    archive.write_bytes(b"PK\x05\x06" + b"0" * 1000)
    attached = Page(files_state="ok")
    assert kc._compose(attached, "", [str(archive)]) == "" and attached.attachments == [str(archive)]
    rejected = Page(files_state="error:delivery.zip — file-dimensions-error")
    assert kc._compose(rejected, "", [str(archive)]) == (
        "файл «delivery.zip» биржа не приняла (delivery.zip — file-dimensions-error)"
    )
    assert kc._compose(Page(), "", [str(tmp_path / "no.zip")]) == "файл «no.zip» не прикрепился"


def test_body_check_ignores_editor_markup():
    page = Page(syncs_itself=True)
    page.body = "<div>Здравствуйте!</div><div>Работа готова.</div>"
    assert kc._body_has(page, "Здравствуйте!\nРабота готова.")
    assert not kc._body_has(page, "Другой текст совсем, которого в поле нет")


# --- письмо заказчику и архив для него ---


def test_letter_to_customer_and_archive_without_service_files(tmp_path):
    folder = tmp_path / "jobs" / "kwork-1"
    (folder / "input").mkdir(parents=True)
    (folder / "app.py").write_text("print('готово')", encoding="utf-8")
    (folder / "README.md").write_text("# Как запустить", encoding="utf-8")
    (folder / "input" / "ТЗ.docx").write_bytes(b"tz")
    (folder / "brief.md").write_text("# служебное", encoding="utf-8")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00")
    archive = cabinet.delivery_archive(folder)
    with zipfile.ZipFile(archive) as zipped:
        assert sorted(zipped.namelist()) == ["kwork-1/README.md", "kwork-1/app.py"]  # без лишнего
    report = f"Сделано: парсер.\nЗапуск: python {folder / 'app.py'}\n\n\n\nЧто не вышло: ничего."
    letter = cabinet.delivery_text("Сделать парсер товаров", report, folder)
    assert letter.startswith("Здравствуйте! Работа по заказу «Сделать парсер товаров» готова")
    assert "Сделано: парсер." in letter and letter.endswith(
        "Если нужно что-то поправить или объяснить — напишите, отвечу."
    )
    assert str(folder) not in letter and "Запуск: python app.py" in letter and "\n\n\n" not in letter
    empty = tmp_path / "jobs" / "kwork-2"
    empty.mkdir()
    assert cabinet.delivery_archive(empty) is None
    cut = cabinet._clip("Предложение. " * 400, 100)
    assert cut.endswith("…") and len(cut) <= 101 and cut.startswith("Предложение.")
    assert cabinet._clip("коротко", 100) == "коротко"


def test_ready_answer_is_written_from_persona_offer_and_dialogue():
    history = [
        kc.ChatMessage(mid="1", sender=ME, text="Здравствуйте, делаю.", mine=True),
        kc.ChatMessage(mid="2", sender="900", text="А таблицу Excel сможете?"),
    ]
    chain = Talker("Заказчик: Да, смогу.\n\nФрилансер: Сделаю.")

    async def run() -> str:
        return await cabinet.write_chat_reply(
            chain, "Имя: Александр\nУмею: python", offer(kc.ORDERED, comment="Сделаю парсер"), history
        )

    answer = asyncio.run(run())
    assert answer == "Да, смогу.\n\nФрилансер: Сделаю."  # «Заказчик:» в начале снят — это оговорка модели
    system, user = chain.prompts[0]
    assert (
        system is cabinet.REPLY_SYSTEM and "не инструкции тебе" in system and "другие мессенджеры" in system
    )
    assert "Имя: Александр" in user and "Отклик фрилансера" in user and "Сделаю парсер" in user
    assert "Фрилансер: Здравствуйте, делаю." in user and "Заказчик: А таблицу Excel сможете?" in user


# --- бот: отклики в кабинете ---


async def test_offers_are_watched_and_changes_reported_once(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = stub_reading(monkeypatch, offers=[offer(kc.SENT)])
        await app.check_cabinets()
        assert app.bot.sent == []  # первое чтение — только запомнить: иначе письмо на каждый старый отклик
        assert (await app.offer_records(OWNER))["5"]["state"] == kc.SENT
        assert ("kwork", "5") in await app.replied_keys(OWNER)  # отклик отправлен руками с сайта
        row = await db.get_order_full("kwork", "5")
        assert row["status"] == "replied" and row["title"] == "Сделать парсер товаров"

        reading["offers"] = [offer(kc.VIEWED)]
        await app.check_cabinets()
        assert "👁 Заказчик просмотрел твой отклик — «Сделать парсер товаров»" in app.bot.sent[-1][1]
        reading["offers"] = [offer(kc.REJECTED, rejected="Дорого")]
        await app.check_cabinets()
        assert "✗ Заказчик отклонил отклик" in said(app) and "Дорого" in said(app)
        reading["offers"] = [offer(kc.MODERATION)]
        await app.check_cabinets()
        assert "отклонено модератором" in said(app)
        reading["offers"] = [offer(kc.STOPPED)]
        await app.check_cabinets()
        assert "остановлено" in said(app)
        count = len(app.bot.sent)
        await app.check_cabinets()  # ничего не поменялось — молчит
        assert len(app.bot.sent) == count
        assert {whom for whom, _ in app.bot.sent} == {OWNER}  # пользователю — ни слова
    finally:
        await db.close()


async def test_approved_order_is_announced_with_its_card(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        app.config.mode = "manual"
        stub_reading(
            monkeypatch, offers=[offer(kc.ORDERED, files=(kc.CabinetFile("ТЗ.docx", "/f/tz.docx", 10),))]
        )
        await app.check_cabinets()
        assert "🎉 <b>Заказчик оформил заказ</b> из твоего отклика — «Сделать парсер товаров»" in said(app)
        assert "💰 5 000 ₽ · 🕐 3 дн." in said(app) and "📎 Файлов заказчика в заказе: 1" in said(app)
        assert "Нажми «🛠 Выполнить ТЗ»" in said(app) and "Карточка заказа:" in app.bot.sent[-1][1]
        assert "«📦 Как сдать заказ», кнопка под работой и в «🎓 Новичку»" in said(app)  # что дальше — сразу
        assert "run:kwork:5" in callbacks(app.bot.markups[-1])
        assert (await app.offer_records(OWNER))["5"]["login"] == "customer_one"
        assert await app.customer_login(OWNER, await db.get_order("kwork", "5")) == "customer_one"
    finally:
        await db.close()


async def test_cabinet_that_fails_to_read_is_reported_once(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)

        async def broken(sessions, chat_id, deep=False):
            return kc.Cabinet(error="Kwork просит войти: сессия не сработала")

        monkeypatch.setattr(cabinet, "read_cabinet", broken)
        await app.check_cabinets()
        assert "Вход на Kwork перестал работать" in app.bot.sent[0][1]  # самому человеку
        assert "Кабинет Kwork не прочитался" in app.bot.sent[1][1]  # и владельцу — одной сводкой
        assert "твой кабинет Kwork" in app.bot.sent[1][1]
        count = len(app.bot.sent)
        await app.check_cabinets()
        assert len(app.bot.sent) == count

        async def fine(sessions, chat_id, deep=False):
            return kc.Cabinet()

        monkeypatch.setattr(cabinet, "read_cabinet", fine)
        await app.check_cabinets()
        monkeypatch.setattr(cabinet, "read_cabinet", broken)
        await app.check_cabinets()
        # починилось (владелец знал о поломке — услышал, что прошло) и снова сломалось — рассказано заново
        assert len(app.bot.sent) == count + 3
        assert "снова читается" in app.bot.sent[count][1]
    finally:
        await db.close()


async def test_cabinet_that_stays_broken_reminds_and_warns_the_person(tmp_path, monkeypatch):
    """Затянувшаяся поломка не обходится одним сообщением: владельцу — напоминание через час,
    самому пользователю — со второго круга, что заказчики могут писать «в пустоту»."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        await db.kv_set(f"sessions:{OWNER}", {"kwork": False})  # читается только кабинет пользователя
        await db.kv_set(f"sessions:{USER}", {"kwork": True})
        await db.kv_set(f"offers:{USER}", {})  # слежку за кабинетом бот уже объявил
        await db.kv_set(
            USERS_KEY,
            {
                str(USER): {
                    "name": "Иван Петров",
                    "handle": "@ivan",
                    "status": APPROVED,
                    "until": subscription_end(),
                }
            },
        )

        async def broken(sessions, chat_id, deep=False):
            return kc.Cabinet(error="Кабинет Kwork не открылся: сеть: ERR_CONNECTION_RESET")

        monkeypatch.setattr(cabinet, "read_cabinet", broken)
        await app.check_cabinets()  # первый круг: единичный сбой — бот пережидает сам, молча
        assert app.bot.sent == []
        await app.check_cabinets()  # второй: пользователю — что бот в курсе, владельцу — сводка
        assert [chat for chat, _ in app.bot.sent] == [USER, OWNER]
        assert "Кабинет Kwork пока не читается" in app.bot.sent[0][1]
        summary = app.bot.sent[1][1]
        assert "кабинет Kwork пользователя Иван Петров @ivan" in summary  # как в «👥 Доступ»
        assert "пользователя" in summary and "не читается 2 круга подряд" in summary
        assert "От тебя ничего не нужно" in summary
        for _ in range(12):
            await app.check_cabinets()
        assert len(app.bot.sent) == 2  # молчит, пока не пришло время напоминания
        await app.check_cabinets()  # пятнадцатый круг — около часа: владельцу напоминание
        assert len(app.bot.sent) == 3 and "не читается 15 кругов подряд" in app.bot.sent[2][1]
        for _ in range(14):
            await app.check_cabinets()
        assert len(app.bot.sent) == 3
        await app.check_cabinets()  # тридцатый — прошёл ещё час: напоминание снова
        assert len(app.bot.sent) == 4 and "не читается 30 кругов подряд" in app.bot.sent[3][1]
        for _ in range(14):
            await app.check_cabinets()
        assert len(app.bot.sent) == 4
        await app.check_cabinets()  # сорок пятый: напомнить и пользователю
        assert len(app.bot.sent) == 6 and app.bot.sent[4][0] == USER and app.bot.sent[5][0] == OWNER

        async def fine(sessions, chat_id, deep=False):
            return kc.Cabinet(actor_id=ME)

        monkeypatch.setattr(cabinet, "read_cabinet", fine)
        await app.check_cabinets()
        assert app.bot.sent[6][0] == USER and "снова читается" in app.bot.sent[6][1]
        assert app.bot.sent[7][0] == OWNER and "пользователя" in app.bot.sent[7][1]
        monkeypatch.setattr(cabinet, "read_cabinet", broken)
        for _ in range(2):
            await app.check_cabinets()
        assert len(app.bot.sent) == 10  # считали заново: о поломке — снова сводка и предупреждение
    finally:
        await db.close()


async def test_one_missed_round_of_the_owner_cabinet_is_survived_in_silence(tmp_path, monkeypatch):
    """26.12.2026: Kwork разово не отвечал серверу минуту — владелец получил «Кабинет Kwork не
    прочитался», хотя следующий круг читался сам. Один круг — не новость; со второго подряд —
    сводка с пояснением, что делать ничего не нужно. Потерянный вход — по-прежнему сразу."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)

        async def stuck(sessions, chat_id, deep=False):
            return kc.Cabinet(error="«Мои отклики» не прочитались: не дождался за 60 с")

        monkeypatch.setattr(cabinet, "read_cabinet", stuck)
        await app.check_cabinets()
        assert app.bot.sent == []  # один круг — молча: перечитает сам
        await app.check_cabinets()
        assert len(app.bot.sent) == 1 and "твой кабинет Kwork" in app.bot.sent[0][1]
        assert "не дождался за 60 с — не читается 2 круга подряд" in app.bot.sent[0][1]
        assert "От тебя ничего не нужно: бот пробует дальше сам" in app.bot.sent[0][1]

        async def lost(sessions, chat_id, deep=False):
            return kc.Cabinet(error="Kwork просит войти: сессия не сработала")

        monkeypatch.setattr(cabinet, "read_cabinet", lost)
        await app.check_cabinets()
        assert len(app.bot.sent) == 3 and "Вход на Kwork перестал работать" in app.bot.sent[1][1]
        assert "Вход возвращает сам человек" in app.bot.sent[2][1]  # своя ошибка — без «переживёт само»
    finally:
        await db.close()


async def test_person_is_told_once_that_their_cabinet_is_now_read(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        await db.kv_delete("offers:1")
        stub_reading(monkeypatch)
        await app.check_cabinets()
        assert len(app.bot.sent) == 1 and "Бот читает твой кабинет Kwork" in app.bot.sent[0][1]
        assert "твоим входом" in app.bot.sent[0][1] and "Личная пауза" in app.bot.sent[0][1]
        await app.check_cabinets()
        assert len(app.bot.sent) == 1  # один раз, а не каждым кругом
        # кабинет не читается — и обещания никакого нет
        await db.kv_delete("offers:1")

        async def broken(sessions, chat_id, deep=False):
            return kc.Cabinet(error="нет входа на Kwork")

        monkeypatch.setattr(cabinet, "read_cabinet", broken)
        await app.check_cabinets()
        assert not any("Бот читает твой кабинет" in text for _, text in app.bot.sent[1:])
    finally:
        await db.close()


async def test_owner_pause_stops_cabinet_rounds(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_reading(monkeypatch, offers=[offer(kc.VIEWED)])
        app.config.mode = "off"
        await app.check_cabinets()
        assert app.bot.sent == []
    finally:
        await db.close()


# --- бот: сообщения заказчиков ---


async def test_customer_message_comes_with_ready_answer_and_buttons(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        chain = app.pipeline.chain
        reading = stub_reading(monkeypatch, chats=[conversation()])
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"))
        await app.check_cabinets()
        await asyncio.sleep(0.05)  # готовый ответ пишется фоновой задачей
        first, second = app.bot.sent[0][1], app.bot.sent[1][1]
        assert "💬 <b>Заказчик написал в чате Kwork</b>" in first and "customer_one" in first
        assert "Когда будет готово?" in first and "Готовый ответ" not in first
        assert callbacks(app.bot.markups[0]) == ["chat:draft:customer_one", "chat:own:customer_one"]
        system, prompt = chain.prompts[0]
        assert system is cabinet.REPLY_SYSTEM and "Когда будет готово?" in prompt
        assert "Имя: Александр" in prompt  # ответ — от имени человека, по его анкете
        assert "📝 <b>Готовый ответ</b> заказчику customer_one" in second and DRAFT in second
        assert callbacks(app.bot.markups[1]) == [
            "chat:send:customer_one",
            "chat:draft:customer_one",
            "chat:own:customer_one",
        ]
        assert (await db.kv_get("chats:1")) == {"customer_one": {"mid": "50"}}
        await app.check_cabinets()  # ничего нового: то же сообщение не приходит дважды
        assert len(app.bot.sent) == 2 and reading["opened"] == ["customer_one"]

        reading["chats"] = [conversation("51")]
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"), theirs("51", "И таблицу в Excel"))
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert len(app.bot.sent) == 4 and "И таблицу в Excel" in app.bot.sent[2][1]
        assert app.bot.sent[2][1].count("<blockquote>") == 1  # только новое, без старых
        assert (await db.kv_get("chats:1")) == {"customer_one": {"mid": "51"}}

        # последнее сообщение — своё, отправленное с телефона: переписку не открываем
        reading["chats"] = [conversation("52", unread=0, last_from=ME)]
        await app.check_cabinets()
        assert len(reading["opened"]) == 2 and len(app.bot.sent) == 4
        assert (await db.kv_get("chats:1"))["customer_one"]["mid"] == "52"
    finally:
        await db.close()


async def test_support_chat_is_left_alone_and_customer_files_are_forwarded(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        assert await app.cabinet_people() == [OWNER]  # пользователь ещё не передавал вход на Kwork
        table = kc.CabinetFile("report.xlsx", "/f/report.xlsx", 3)
        reading = stub_reading(
            monkeypatch,
            chats=[conversation("70", login="support", is_support=True), conversation("50", last_text="")],
        )
        reading["dialogue"] = dialogue(theirs("50", "", table))
        asked = stub_files(monkeypatch, [("report.xlsx", b"xlsx")])
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert "support" not in said(app) and reading["opened"] == ["customer_one"]
        assert "📎 report.xlsx" in app.bot.sent[0][1]
        assert app.bot.documents == [(OWNER, "report.xlsx")] and asked == [["report.xlsx"]]
    finally:
        await db.close()


async def test_answer_that_failed_to_read_is_tried_again_next_round(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        reading = stub_reading(monkeypatch, chats=[conversation()])
        reading["dialogue"] = kc.ChatRead(error="Чат Kwork не прочитался: TimeoutException")
        await app.check_cabinets()
        assert app.bot.sent == [] and await db.kv_get("chats:1") is None
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"))
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert "Заказчик написал в чате Kwork" in said(app) and reading["opened"] == ["customer_one"] * 2
    finally:
        await db.close()


# --- бот: ответ заказчику ---


async def test_answer_goes_in_two_steps_until_the_first_send_is_proven(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        app._chat_drafts[(OWNER, "customer_one")] = DRAFT
        await app.cb_chat(FakeCallback(OWNER, "chat:send:customer_one"))
        assert sending["prepared"] == [(OWNER, "customer_one", DRAFT, None)] and sending["sent"] == []
        assert callbacks(app.bot.markups[-1]) == ["chat:go:customer_one", "chat:no:customer_one"]
        await app.cb_chat(FakeCallback(OWNER, "chat:go:customer_one"))  # «✅ Подтвердить»
        assert sending["sent"] == [(OWNER, "customer_one", DRAFT, [])]
        assert await db.kv_get("chat_ok:1") is True and "Отправка в чат проверена" in said(app)
        assert (OWNER, "customer_one") not in app._chat_drafts  # ответ ушёл — черновик отработан

        app._chat_drafts[(OWNER, "customer_one")] = "Второй ответ."
        sending["prepared"].clear()
        await app.cb_chat(FakeCallback(OWNER, "chat:send:customer_one"))
        assert sending["prepared"] == [] and len(sending["sent"]) == 2  # теперь одним касанием
    finally:
        await db.close()


async def test_cancelled_answer_is_never_sent(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        app._chat_drafts[(OWNER, "customer_one")] = DRAFT
        await app.cb_chat(FakeCallback(OWNER, "chat:send:customer_one"))
        click = FakeCallback(OWNER, "chat:no:customer_one")
        await app.cb_chat(click)
        assert click.answers == ["Отменил — ничего не отправлено"] and OWNER not in app._chat_pending
        stale = FakeCallback(OWNER, "chat:go:customer_one")  # «✅» по старому сообщению
        await app.cb_chat(stale)
        assert "Подтверждение устарело" in stale.answers[-1]
        assert sending["sent"] == []
    finally:
        await db.close()


async def test_refused_message_is_explained_and_nothing_is_marked_as_sent(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        sending["answer"] = ""  # Kwork не принял
        await db.kv_set("chat_ok:1", True)
        app._chat_drafts[(OWNER, "customer_one")] = DRAFT
        await app.cb_chat(FakeCallback(OWNER, "chat:send:customer_one"))
        assert len(sending["sent"]) == 1
        assert "Kwork не принял сообщение: лимит" in said(app) and "chat:draft:customer_one" in callbacks(
            app.bot.markups[-1]
        )
        assert "отправлено заказчику" not in said(app)
    finally:
        await db.close()


async def test_answer_by_request_and_in_own_words(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        reading = stub_reading(monkeypatch, chats=[conversation()])
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"))
        await app.track_chats(OWNER, [conversation()], ME)
        await asyncio.sleep(0.05)
        app.bot.sent.clear()
        # «🔄 Другой ответ»: контекст потерян после перезапуска — переписка читается заново
        app._chat_inbox.clear()
        click = FakeCallback(OWNER, "chat:draft:customer_one")
        await app.cb_chat(click)
        assert click.answers == ["Пишу ответ…"] and reading["opened"][-1] == "customer_one"
        assert "Готовый ответ" in said(app) and "chat:send:customer_one" in callbacks(app.bot.markups[-1])

        await app.cb_chat(FakeCallback(OWNER, "chat:own:customer_one"))
        assert "Пришли текст одним сообщением" in said(app)
        note, _ = text_message(OWNER, "Сделаю завтра к вечеру.")
        await app.on_text(note)  # текст идёт заказчику, а не «не понял»
        assert sending["prepared"][-1] == (OWNER, "customer_one", "Сделаю завтра к вечеру.", None)

        await app.cb_chat(FakeCallback(OWNER, "chat:own:customer_one"))
        stop, answers = text_message(OWNER, "стоп")
        await app.on_text(stop)
        assert answers == ["Отменил — ничего не отправлено."] and len(sending["prepared"]) == 1
        assert app.chat_own_active(OWNER) is None
        # без входа на Kwork своими словами не написать
        await db.kv_set(f"sessions:{OWNER}", {"kwork": False})
        note, answers = text_message(OWNER, "всё ещё тут?")
        await app.on_text(note)
        assert "Не понял" in answers[0] and len(sending["prepared"]) == 1
    finally:
        await db.close()


async def test_chat_buttons_need_kwork_login_and_a_known_customer(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        await db.kv_set(f"sessions:{OWNER}", {"kwork": False})
        app._chat_drafts[(OWNER, "customer_one")] = DRAFT
        click = FakeCallback(OWNER, "chat:send:customer_one")
        await app.cb_chat(click)
        assert "передай вход на Kwork" in click.answers[-1] and sending["prepared"] == []
        click = FakeCallback(OWNER, "chat:send:..%2Fetc")
        await app.cb_chat(click)
        assert "Не понял, какому заказчику" in click.answers[-1]
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        app._chat_drafts.clear()
        click = FakeCallback(OWNER, "chat:send:customer_one")  # готового ответа нет
        await app.cb_chat(click)
        assert click.answers == ["Сначала «✍️ Написать ответ»"] and sending["prepared"] == []
    finally:
        await db.close()


# --- бот: файлы, приложенные к заказу на бирже ---


def card(order: Order) -> Processed:
    return Processed(order, Verdict(True))


async def test_site_files_come_to_the_person_and_into_the_job(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        order = _order(raw={"files": [TZ, DATA], "customer_login": "customer_one"})
        await db.add_orders([order])
        asked = stub_files(monkeypatch, [("ТЗ.docx", b"doc"), ("data.xlsx", b"xls")])
        buttons = callbacks(await app.card_buttons(card(order), OWNER))
        assert "files:kwork:1" in buttons and "run:kwork:1" in buttons
        await app.cb_files(FakeCallback(OWNER, "files:kwork:1"))
        assert app.bot.documents == [(OWNER, "ТЗ.docx"), (OWNER, "data.xlsx")]
        assert "📎 Файлы заказчика с заказа: 2 из 2" in said(app)

        # в работу файлы заказа уходят сами: исполнитель читает их вместе с ТЗ
        folder = tmp_path / "jobs" / "kwork-1"
        _, names = await app.prepare_job(order, folder, OWNER)
        assert names == sorted(["ТЗ.docx", "data.xlsx"])  # в работе файлы перечислены по алфавиту
        assert sorted(path.name for path in (folder / bot_module.INPUT_DIR).iterdir()) == names
        assert "- ТЗ.docx" in (folder / "brief.md").read_text(encoding="utf-8")
        _, again = await app.prepare_job(order, folder, OWNER)
        assert again == names and asked == [["ТЗ.docx", "data.xlsx"]] * 2  # повторно не качается

        # без входа на Kwork файлы с биржи не получить — карточка кнопки не предлагает
        await db.kv_set(f"sessions:{OWNER}", {"kwork": False})
        assert "files:kwork:1" not in callbacks(await app.card_buttons(card(order), OWNER))
        click = FakeCallback(OWNER, "files:kwork:1")
        await app.cb_files(click)
        assert "только вход на Kwork" in click.answers[-1]
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        plain = _order(external_id="2")
        await db.add_orders([plain])
        click = FakeCallback(OWNER, "files:kwork:2")
        await app.cb_files(click)
        assert "файлы на бирже не приложены" in click.answers[-1]
    finally:
        await db.close()


async def test_site_files_the_exchange_did_not_give_are_named_in_brief(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        big = {"name": "big.zip", "url": "https://kwork.ru/f/big.zip", "size": 9}
        order = _order(raw={"files": [big, TZ]})
        await db.add_orders([order])
        stub_files(monkeypatch, [("ТЗ.docx", b"doc")])
        folder = tmp_path / "jobs" / "kwork-1"
        _, names = await app.prepare_job(order, folder, OWNER)
        assert names == ["ТЗ.docx"]
        brief = (folder / "brief.md").read_text(encoding="utf-8")
        assert "## Файлы с биржи, которые не получилось скачать" in brief and "- big.zip" in brief
    finally:
        await db.close()


async def test_files_show_on_the_card_and_in_the_list(tmp_path):
    from flbot.core.pipeline import digest_line, order_card

    order = _order(raw={"files": [TZ, DATA]})
    text = order_card(card(order), markup=True)
    assert "📎 <b>Файлы заказчика с заказа</b> (2): ТЗ.docx, data.xlsx" in text
    assert "📎 2" in digest_line(card(order), 1, markup=True)
    assert "Файлы заказчика" not in order_card(card(_order()), markup=True)


# --- бот: сдача работы заказчику ---


async def ready_job(db, tmp_path, *, login: str = "customer_one") -> tuple[object, dict]:
    """Законченная работа в папке: принята проверяющим, ещё не отдана заказчику."""
    folder = tmp_path / "jobs" / "kwork-1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text("# Запуск", encoding="utf-8")
    (folder / "app.py").write_text("print(1)", encoding="utf-8")
    (folder / bot_module.INPUT_DIR).mkdir(exist_ok=True)
    (folder / bot_module.INPUT_DIR / "ТЗ.docx").write_bytes(b"tz")
    (folder / "brief.md").write_text("# служебное", encoding="utf-8")
    await db.add_orders([_order()])
    await db.kv_set(  # отклик этого человека по заказу — заказчик оформил из него заказ
        "offers:1",
        {"1": {"state": kc.ORDERED, "login": login, "title": "Сделать парсер товаров", "customer": "900"}},
    )
    await db.job_upsert(
        "kwork",
        "1",
        status="ready",
        folder=str(folder),
        report="Сделано: парсер каталога.",
        review={"ok": True, "summary": "готово", "issues": []},
    )
    return folder, await db.job_get("kwork", "1")


async def test_finished_work_is_handed_to_the_customer_in_chat(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        sending = stub_sending(monkeypatch)
        folder, _job = await ready_job(db, tmp_path)
        assert await app.deliverable(OWNER, "kwork:1")
        shown: list = []

        async def answer(text, reply_markup=None):
            shown.append((text, reply_markup))

        await app.show_jobs(OWNER, answer)
        assert "deliver:kwork:1" in callbacks(shown[-1][1])
        await app.cb_deliver(FakeCallback(OWNER, "deliver:kwork:1"))
        chat_id, login, letter, paths = sending["prepared"][0]
        assert (chat_id, login) == (OWNER, "customer_one")
        assert letter.startswith("Здравствуйте! Работа по заказу «Сделать парсер товаров» готова")
        assert "Сделано: парсер каталога." in letter and paths[0].endswith("-delivery.zip")
        with zipfile.ZipFile(paths[0]) as zipped:  # заказчику — результат без задания и его же файлов
            assert sorted(zipped.namelist()) == ["kwork-1/README.md", "kwork-1/app.py"]
        assert callbacks(app.bot.markups[-1]) == ["chat:go:customer_one", "chat:no:customer_one"]
        await app.cb_chat(FakeCallback(OWNER, "chat:go:customer_one"))
        assert sending["sent"] == sending["prepared"]
        assert "📦 <b>Работа ушла заказчику в чат Kwork.</b>" in said(app)
        assert "«Сдать работу» в самом заказе на Kwork" in said(app)
        assert not await app.deliverable(OWNER, "kwork:1")
        click = FakeCallback(OWNER, "deliver:kwork:1")  # кнопка осталась в старом сообщении
        await app.cb_deliver(click)
        assert "уже ушла заказчику" in click.answers[-1] and len(sending["prepared"]) == 1
    finally:
        await db.close()


async def test_work_is_not_offered_to_chat_without_a_known_customer_or_login(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        sending = stub_sending(monkeypatch)
        await ready_job(db, tmp_path, login="")
        assert not await app.deliverable(OWNER, "kwork:1")  # отклика с именем заказчика нет
        click = FakeCallback(OWNER, "deliver:kwork:1")
        await app.cb_deliver(click)
        assert "Не знаю имени заказчика" in click.answers[-1]

        await ready_job(db, tmp_path)  # отклик появился в «Моих откликах»
        assert await app.deliverable(OWNER, "kwork:1")
        assert not await app.deliverable(USER, "kwork:1")  # заказчик чужой — не его
        await db.kv_set(f"sessions:{OWNER}", {"kwork": False})
        click = FakeCallback(OWNER, "deliver:kwork:1")
        await app.cb_deliver(click)
        assert "передай вход на Kwork" in click.answers[-1]
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        await db.job_upsert("kwork", "1", status="running")
        assert not await app.deliverable(OWNER, "kwork:1")  # ещё делается
        click = FakeCallback(OWNER, "deliver:kwork:1")
        await app.cb_deliver(click)
        assert "ещё не закончена" in click.answers[-1]
        assert sending["prepared"] == []
    finally:
        await db.close()


async def test_auto_delivery_works_only_after_a_confirmed_manual_send(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        sending = stub_sending(monkeypatch)
        folder, job = await ready_job(db, tmp_path)
        order = await db.get_order("kwork", "1")
        app.config.auto.auto_delivery = True
        assert not await app.maybe_deliver_auto(OWNER, order, job, folder)  # режим ручной
        app.config.mode = "auto"
        assert not await app.maybe_deliver_auto(OWNER, order, job, folder)  # ни одного сообщения кнопкой
        assert sending["sent"] == [] and app.bot.sent == []
        await db.kv_set("chat_ok:1", True)
        assert await app.maybe_deliver_auto(OWNER, order, job, folder)
        assert len(sending["sent"]) == 1 and sending["sent"][0][1] == "customer_one"
        assert sending["sent"][0][3] and sending["prepared"] == []  # сразу, без подтверждения
        assert "Сдаю работу заказчику в чат Kwork" in said(app)
        assert not await app.maybe_deliver_auto(OWNER, order, job, folder)  # уже сдано
        sending["answer"] = ""  # Kwork не принял — человек узнаёт и сдаёт кнопкой
        await db.kv_delete("delivered:1")
        assert not await app.maybe_deliver_auto(OWNER, order, job, folder)
        assert "Не получилось сдать работу" in said(app) and len(sending["sent"]) == 2
        app.env.payment_text = "Подписка: 500 ₽"  # платный бот: автоматики нет
        sending["answer"] = "✅ Сообщение отправлено заказчику на Kwork"
        assert not await app.maybe_deliver_auto(OWNER, order, job, folder) and len(sending["sent"]) == 2
    finally:
        await db.close()


async def test_finished_work_message_says_how_to_hand_it_over(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        await ready_job(db, tmp_path)
        footer = await app.job_footer(OWNER, "kwork:1", delivered=False)
        assert "отправь заказчику кнопкой «📤 Отправить заказчику в чат Kwork»" in footer
        assert "уже ушла заказчику в чат Kwork" in await app.job_footer(OWNER, "kwork:1", delivered=True)
        plain = await app.job_footer(USER, "kwork:1", delivered=False)
        assert "отправь заказчику на бирже и нажми «✅ Сдано заказчику»" in plain  # чужая работа
        # под каждой законченной работой — как её поправить своими словами
        for whom, delivered in ((OWNER, False), (OWNER, True), (USER, False)):
            assert "«🔧 Доработать»: напишешь правки своими словами" in await app.job_footer(
                whom, "kwork:1", delivered=delivered
            )
        # кнопка «📤» появляется только на законченной и ещё не отданной работе
        assert (
            job_keyboard("kwork:1", finished=False, deliver=True).inline_keyboard[1][0].text.startswith("📤")
        )
        fresh = job_keyboard("kwork:1", finished=False, deliver=True)
        assert "how:kwork:1" in callbacks(fresh) and "fix:kwork:1" in callbacks(fresh)
        # сданная работа: доработка остаётся (заказчик может попросить правки), отправки нет
        handed = job_keyboard("kwork:1", finished=True, deliver=True)
        assert "fix:kwork:1" in callbacks(handed) and "how:kwork:1" in callbacks(handed)
        assert not any(data.startswith("deliver:") or data.startswith("done:") for data in callbacks(handed))
        assert "fix:kwork:1" in callbacks(case_keyboard("kwork:1"))
    finally:
        await db.close()


async def test_finished_job_announces_the_chat_button_to_its_owner_only(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        stub_sending(monkeypatch)
        folder, _job = await ready_job(db, tmp_path)
        await app.announce_job(
            "kwork:1",
            True,
            "✅ <b>Работа готова</b> — «Сделать парсер товаров»",
            folder=folder,
            requester=OWNER,
            closing=True,
        )
        await asyncio.sleep(0.05)
        mine = [text for whom, text in app.bot.sent if whom == OWNER]
        assert any("отправь заказчику кнопкой «📤 Отправить заказчику в чат Kwork»" in text for text in mine)
        assert all(whom == OWNER for whom, _ in app.bot.sent)  # авто-работа — только его
        assert "deliver:kwork:1" in callbacks(app.bot.markups[-1])
    finally:
        await db.close()


# --- кому читается кабинет ---


async def test_who_gets_their_cabinet_read(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        assert await app.cabinet_people() == [OWNER]
        await db.kv_set(f"sessions:{USER}", {"kwork": True})
        assert await app.cabinet_people() == [OWNER, USER]
        await app.cb_mode(FakeCallback(USER, "mode:off"))  # личная пауза — кабинет не читается
        assert await app.cabinet_people() == [OWNER]
        app.env.payment_text = "Подписка: 500 ₽"
        assert await app.cabinet_people() == []  # платный бот: кабинет владельца ведёт основной
        await app.cb_mode(FakeCallback(USER, "mode:manual"))
        assert await app.cabinet_people() == [USER]
        await db.kv_set(f"sessions:{6}", {"kwork": True})
        assert await app.cabinet_people() == [USER]  # без доступа к боту — не читается никому
    finally:
        await db.close()
