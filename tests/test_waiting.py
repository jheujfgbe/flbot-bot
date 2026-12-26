"""Заказчик написал в чат и ждёт ответа — бот об этом помнит: строка и кнопка на «🏠 Главное»,
напоминание через три часа (не чаще раза в двенадцать), снятие — отправкой, ответом на самом Kwork
или кнопкой «✅ Уже ответил». 25 декабря 2026: на 33 отклика в чат написал один заказчик, и ответ ему
так и не ушёл — бот принёс сообщение с готовым ответом и молчал."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from flbot.db import Database
from flbot.telegram import cabinet
from tests.test_cabinet import (
    DRAFT,
    ME,
    NOW,
    OWNER,
    cabinet_app,
    callbacks,
    conversation,
    dialogue,
    said,
    stub_reading,
    stub_sending,
    theirs,
)
from tests.test_sessions_transfer import FakeCallback

LOGIN = "customer_one"


def home_ask(chat_id: int) -> tuple:
    """Сообщение «/home» и список ответов на него парами (текст, клавиатура)."""
    shown: list[tuple] = []

    async def answer(message: str, **kwargs) -> None:
        shown.append((message, kwargs.get("reply_markup")))

    message = SimpleNamespace(chat=SimpleNamespace(id=chat_id), text="/home", answer=answer)
    return message, shown


async def waited(db, hours: float, *, reminded: float = 0) -> None:
    """Заказчик ждёт столько часов; reminded — сколько часов назад напоминали (0 — не напоминали)."""
    now = time.time()
    note = cabinet._fresh_wait(now - hours * 3600, "50")
    note["reminded"] = now - reminded * 3600 if reminded else 0
    await db.kv_set(f"{cabinet.WAITING_KV}:{OWNER}", {LOGIN: note})


def test_how_long_the_customer_waited_is_said_in_words():
    assert cabinet._ago(5 * 60) == "несколько минут"
    assert cabinet._ago(40 * 60) == "полчаса"
    assert cabinet._ago(3 * 3600 + 120) == "3 часа"
    assert cabinet._ago(5 * 3600) == "5 часов" and cabinet._ago(21 * 3600) == "21 час"
    assert cabinet._ago(26 * 3600) == "1 день" and cabinet._ago(2 * 86400 + 3600) == "2 дня"
    assert cabinet._ago(5 * 86400) == "5 дней"
    assert cabinet._ago(-300) == "несколько минут"  # часы биржи ушли вперёд — не пугаем


async def test_waiting_customer_is_on_the_home_screen_until_the_answer_goes(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        sending = stub_sending(monkeypatch)
        reading = stub_reading(monkeypatch, chats=[conversation()])
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"))
        await app.track_chats(OWNER, [conversation()], ME)
        await asyncio.sleep(0.05)  # готовый ответ пишется следом
        assert list(await app.waiting_of(OWNER)) == [LOGIN]
        text, _muted = await app.home_text(OWNER)
        assert "💬 Ждут ответа заказчики: 1 заказ" in text
        ask, shown = home_ask(OWNER)
        await app.cmd_home(ask)
        labels = [button.text for row in shown[0][1].inline_keyboard for button in row]
        assert "💬 Чат с заказчиком · 1 ждёт" in labels  # раздел чатов — всегда на месте, с числом
        assert "home:waiting" not in callbacks(shown[0][1]) and "home:chats" in callbacks(shown[0][1])
        await app.cb_home(FakeCallback(OWNER, "home:waiting"))  # прежняя кнопка ведёт в раздел чатов
        assert app.bot.sent[-2][1] == "💬 <b>Чат с заказчиком</b> — 1 переписка, ждут ответа: 1"
        card, markup = app.bot.sent[-1][1], app.bot.markups[-1]
        assert "Ждёт ответа</b> — уже несколько минут" in card and LOGIN in card
        assert callbacks(markup) == [f"chat:draft:{LOGIN}", f"chat:own:{LOGIN}", f"chat:done:{LOGIN}"]
        # список чатов в светлом круге не читался — ждущий никуда не делся
        await app.track_chats(OWNER, [], ME)
        assert list(await app.waiting_of(OWNER)) == [LOGIN]
        # ответ ушёл кнопкой (отправка одним касанием — уже проверена) — ждать больше некого
        await db.kv_set("chat_ok:1", True)
        app._chat_drafts[(OWNER, LOGIN)] = DRAFT
        await app.cb_chat(FakeCallback(OWNER, f"chat:send:{LOGIN}"))
        assert len(sending["sent"]) == 1
        assert await app.waiting_of(OWNER) == {} and await app.waiting_all(OWNER) == {}
        text, _muted = await app.home_text(OWNER)
        assert "Ждут ответа" not in text
        ask, shown = home_ask(OWNER)
        await app.cmd_home(ask)
        labels = [button.text for row in shown[0][1].inline_keyboard for button in row]
        assert "💬 Чат с заказчиком" in labels and "ждёт" not in "".join(labels)
    finally:
        await db.close()


async def test_who_wrote_before_the_bot_remembered_is_taken_from_the_chat_list(tmp_path, monkeypatch):
    """Один заказчик написал ещё до обновления, ответ не ушёл — его видно прямо в списке чатов:
    последнее сообщение в переписке его, и временем его же сообщения."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_sending(monkeypatch)
        old = conversation(last_time=NOW - 30 * 3600, unread=0)  # непрочитанного нет: только список
        stub_reading(monkeypatch, chats=[old])
        await app.track_chats(OWNER, [old], ME)
        note = (await app.waiting_of(OWNER))[LOGIN]
        assert note["at"] == NOW - 30 * 3600 and note["mid"] == "50"
        await app.show_waiting(OWNER, None)
        assert "уже 1 день" in app.bot.sent[-1][1]
        # в списке не сказано, кто писал последним, — запись не трогается
        unknown = conversation("55", last_from="", unread=0)
        await app.track_chats(OWNER, [unknown], ME)
        assert list(await app.waiting_of(OWNER)) == [LOGIN]
    finally:
        await db.close()


async def test_answer_given_on_kwork_itself_ends_the_waiting(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_sending(monkeypatch)
        stub_reading(monkeypatch, chats=[conversation()])
        await app.track_chats(OWNER, [conversation()], ME)
        assert list(await app.waiting_of(OWNER)) == [LOGIN]
        still_theirs = conversation("55")  # заказчик написал ещё — всё ещё ждёт
        await app.track_chats(OWNER, [still_theirs], ME)
        assert (await app.waiting_of(OWNER))[LOGIN]["mid"] == "55"
        answered = conversation("60", unread=0, last_from=ME)  # ответили с сайта, минуя бота
        await app.track_chats(OWNER, [answered], ME)
        assert await app.waiting_all(OWNER) == {}
        # чаты службы поддержки и модерации не в счёт
        support = conversation("70", last_from="901", is_support=True)
        object.__setattr__(support, "login", "kwork_support")
        await app.track_chats(OWNER, [support], ME)
        assert await app.waiting_of(OWNER) == {}
    finally:
        await db.close()


async def test_reminder_after_three_hours_not_often_than_every_twelve(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_sending(monkeypatch)
        stub_reading(monkeypatch, chats=[conversation()])
        await app.track_chats(OWNER, [conversation()], ME)
        await asyncio.sleep(0.05)
        app.bot.sent.clear()
        app.bot.markups.clear()

        async def no_connects(chat_id):
            return None

        monkeypatch.setattr(app, "refresh_connects", no_connects)
        await app.check_cabinets()  # круг по кабинетам — здесь и напоминают
        assert app.bot.sent == []  # сообщение только что пришло — о паузе в ответе не говорят
        await waited(db, 3.5)
        await app.check_cabinets()
        assert "Заказчик ждёт ответа" in said(app) and "3 часа" in said(app)
        assert callbacks(app.bot.markups[-1]) == [
            f"chat:draft:{LOGIN}",
            f"chat:own:{LOGIN}",
            f"chat:done:{LOGIN}",
        ]
        reminded_at = (await app.waiting_all(OWNER))[LOGIN]["reminded"]
        assert abs(reminded_at - time.time()) < 5  # о напоминании записано
        app.bot.sent.clear()
        app.bot.markups.clear()
        await waited(db, 8.5, reminded=5)  # прошло ещё пять часов — всё ещё молчит
        await app.check_cabinets()
        assert app.bot.sent == []  # не чаще раза в двенадцать часов
        # не ушло (чат недоступен) — напомнит в следующем круге, а не через двенадцать часов
        await waited(db, 16.5, reminded=13)  # прошлый раз напоминали 13 часов назад
        kept_reminded = (await app.waiting_all(OWNER))[LOGIN]["reminded"]
        real_say = app.say

        async def lost(chat_id, text, reply_markup=None):
            return False

        monkeypatch.setattr(app, "say", lost)
        await app.check_cabinets()
        assert (await app.waiting_all(OWNER))[LOGIN]["reminded"] == kept_reminded  # не записано
        monkeypatch.setattr(app, "say", real_say)
        await app.check_cabinets()
        assert "16 часов" in said(app)
        # «✅ Уже ответил» — ответ дан не через бота: напоминание больше не придёт
        click = FakeCallback(OWNER, f"chat:done:{LOGIN}")
        await app.cb_chat(click)
        assert await app.waiting_of(OWNER) == {} and click.answers == ["Понял — больше не напоминаю"]
        app.bot.sent.clear()
        await app.check_cabinets()  # список чатов всё ещё показывает его сообщение последним
        assert app.bot.sent == []
        await app.cb_home(FakeCallback(OWNER, "home:chats"))  # в разделе чатов он больше не ждёт
        assert app.bot.sent[-2][1] == "💬 <b>Чат с заказчиком</b> — 1 переписка"
        assert app.bot.sent[-1][1].endswith("💬 Переписка есть — его последнее сообщение ответа не ждёт.")
        text, _muted = await app.home_text(OWNER)
        assert "Ждут ответа" not in text
    finally:
        await db.close()


async def test_after_already_answered_a_new_message_waits_again(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_sending(monkeypatch)
        reading = stub_reading(monkeypatch, chats=[conversation()])
        await app.track_chats(OWNER, [conversation()], ME)
        await app.cb_chat(FakeCallback(OWNER, f"chat:done:{LOGIN}"))
        assert await app.waiting_of(OWNER) == {}
        again = conversation("80")  # заказчик написал новое
        reading["dialogue"] = dialogue(theirs("80", "Ну что там?"))
        await app.track_chats(OWNER, [again], ME)
        await asyncio.sleep(0.05)
        assert (await app.waiting_of(OWNER))[LOGIN]["mid"] == "80"
        assert "Ну что там?" in said(app)
    finally:
        await db.close()


async def test_the_one_who_waited_longest_is_shown_first(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await cabinet_app(db, tmp_path)
        stub_sending(monkeypatch)
        older = conversation("70", last_from="901", last_time=NOW - 7200)
        object.__setattr__(older, "login", "customer_two")  # frozen dataclass: другой заказчик
        object.__setattr__(older, "user_id", "901")
        stub_reading(monkeypatch, chats=[conversation(), older])
        await app.track_chats(OWNER, [conversation(), older], ME)
        await asyncio.sleep(0.05)
        assert sorted(await app.waiting_of(OWNER)) == [LOGIN, "customer_two"]
        text, _muted = await app.home_text(OWNER)
        assert "💬 Ждут ответа заказчики: 2 заказа" in text
        app.bot.sent.clear()
        await app.show_waiting(OWNER, None)
        assert [text.split("\n")[-1] for _chat, text in app.bot.sent] == [
            "👤 customer_two",
            f"👤 {LOGIN}",
        ]
        assert "2 часа" in app.bot.sent[0][1]
    finally:
        await db.close()
