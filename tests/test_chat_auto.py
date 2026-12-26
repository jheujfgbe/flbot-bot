"""«Авто-ответы в чате»: заказчик написал первым — бот сам отправляет ему готовый ответ в чат Kwork.
Переключатель выключен у всех; со ссылкой, телефоном или переходом в другой мессенджер ответ не
ушёл бы сам, две неудачи подряд выключают переключатель.
"""

from __future__ import annotations

import asyncio
import time

from flbot.config import AutoConfig
from flbot.db import Database
from flbot.telegram import bot as bot_module
from flbot.telegram import cabinet
from flbot.telegram.keyboards import mode_keyboard
from tests.test_cabinet import (
    DRAFT,
    ME,
    Chatty,
    Talker,
    cabinet_app,
    callbacks,
    conversation,
    dialogue,
    said,
    stub_reading,
    stub_sending,
    theirs,
)
from tests.test_sessions_transfer import FakeCallback, make_app
from tests.test_user_drafts import OWNER

LINK = "Сделаю за два дня. По деталям напишите мне в телеграм."


async def switch_on(app, chat_id: int) -> None:
    auto = await app.person_auto(chat_id)
    auto.auto_chat = True
    await app.save_person_auto(chat_id, auto)


async def fresh(tmp_path, monkeypatch, *, chats=(), answer: str = DRAFT):
    db = await Database.open(tmp_path / "bot.db")
    app = await cabinet_app(db, tmp_path, chain=Talker(answer))
    reading = stub_reading(monkeypatch, chats=list(chats))
    reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"))
    sending = stub_sending(monkeypatch)
    return db, app, reading, sending


def test_switch_is_off_by_default_and_sits_in_the_mode_panel():
    assert AutoConfig().auto_chat is False
    keys = callbacks(mode_keyboard("manual", AutoConfig()))
    assert "cfg:auto_chat" in keys and "cfg:price" in keys
    shown = [button.text for row in mode_keyboard("manual", AutoConfig()).inline_keyboard for button in row]
    assert "💬 Авто-ответы в чате: выкл" in shown


async def test_switch_is_personal_and_needs_no_auto_mode(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = OWNER
        app.bot = Chatty()
        click = FakeCallback(OWNER, "cfg:auto_chat")
        await app.cb_auto(click)  # владелец: ручной режим, а переключатель всё равно работает
        assert app.config.auto.auto_chat is True
        assert "Авто-ответы в чате включены" in click.answers[-1]
        assert "режиме «Авто»" not in click.answers[-1] and "риск блокировки" in click.answers[-1]
        assert "Авто-ответы в чате" in await app.mode_text(OWNER)
        off = FakeCallback(OWNER, "cfg:auto_chat")
        await app.cb_auto(off)
        assert app.config.auto.auto_chat is False and "выключено" in off.answers[-1]
    finally:
        await db.close()


def test_answer_with_contact_or_link_is_left_to_the_person():
    blocked = [
        "Сделаю. Напишите мне в телеграм.",
        "Мой WhatsApp: +7 999 123-45-67, там быстрее.",
        "Звоните 89000000000.",
        "Почта для файлов: worker@example.com.",
        "Подробности на www.example.com/offer.",
        "Файл лежит по ссылке https://example.com/tz.docx.",
        "Пишите в t.me/worker или @worker_bot.",
        "Заказ: " + "Очень длинный ответ. " * 120,
    ]
    for text in blocked:
        assert cabinet.chat_auto_blocked(text), text
    for text in [
        "Сделаю за два дня, цена — как в отклике: 8 000 ₽.",
        "Да, прикрепите ТЗ здесь: https://kwork.ru/inbox/customer_one — посмотрю сегодня.",
        "Пересылку заявок сделаю в Telegram-бот, как в задании.",
        "Заказ №3273791 начну после оформления.",
        "Хорошо, пришлите файлы в чат.",
        "Да, срок — три дня.",
    ]:
        assert cabinet.chat_auto_blocked(text) == "", text


async def test_customer_who_wrote_last_gets_the_answer_without_a_button(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await switch_on(app, OWNER)
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert sending["sent"] == [(OWNER, "customer_one", DRAFT, None)]
        first, second = app.bot.sent[0][1], app.bot.sent[1][1]
        assert "Заказчик написал в чате Kwork" in first
        assert "💬 <b>Авто-ответ уходит заказчику</b> customer_one" in second and DRAFT in second
        assert "Готовый ответ" not in said(app) and "Сам не отправил" not in said(app)
        assert await db.kv_get("chat_ok:1") is True  # первое же сообщение доказало отправку
        assert await app.waiting_of(OWNER) == {}  # заказчик получил ответ — напоминать не о чем
        assert (OWNER, "customer_one") not in app._chat_drafts
        assert await db.kv_get("chats:1") == {"customer_one": {"mid": "50"}}
        await app.check_cabinets()  # того же сообщения второй ответ не будет
        assert len(sending["sent"]) == 1
    finally:
        await db.close()


async def test_switch_off_by_default_leaves_the_answer_to_the_person(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert sending["sent"] == [] and sending["prepared"] == []
        assert "📝 <b>Готовый ответ</b> заказчику customer_one" in app.bot.sent[1][1]
    finally:
        await db.close()


async def test_answer_with_a_link_is_shown_not_sent(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(
        tmp_path, monkeypatch, chats=[conversation()], answer=LINK
    )
    try:
        await switch_on(app, OWNER)
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert sending["sent"] == []
        shown = app.bot.sent[1][1]
        assert "Готовый ответ" in shown and LINK in shown
        assert "🤖 Сам не отправил: в тексте «в телеграм» — ссылка или контакт" in shown
        assert "chat:send:customer_one" in callbacks(app.bot.markups[1])
    finally:
        await db.close()


async def test_old_message_on_the_first_read_is_not_answered_by_the_bot(tmp_path, monkeypatch):
    """Первое чтение приносит и вчерашнее, уже прочитанное: человек мог ответить на самом Kwork."""
    db, app, reading, sending = await fresh(
        tmp_path, monkeypatch, chats=[conversation(unread=0, last_from=ME)]
    )
    try:
        await switch_on(app, OWNER)
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert sending["sent"] == [] and "Готовый ответ" in said(app)
    finally:
        await db.close()


async def test_person_who_took_the_chat_answers_himself(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await switch_on(app, OWNER)
        app._chat_own[OWNER] = ("customer_one", time.time())  # нажал «✍️ Своими слова» и пишет
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert sending["sent"] == []
        assert "ты уже отвечаешь этому заказчику" in app.bot.sent[1][1]
    finally:
        await db.close()


async def test_two_answers_that_did_not_go_turn_the_switch_off(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await switch_on(app, OWNER)
        sending["answer"] = ""  # Kwork не принимает сообщения
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert len(sending["sent"]) == 1 and "Kwork не принял сообщение" in said(app)
        assert (await app.person_auto(OWNER)).auto_chat is True  # одна неудача — не повод
        assert "chat:send:customer_one" in callbacks(app.bot.markups[-1])  # ответ остался под кнопкой

        reading["chats"] = [conversation("51")]
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"), theirs("51", "Ау?"))
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert len(sending["sent"]) == 2
        assert (await app.person_auto(OWNER)).auto_chat is False
        assert "Авто-ответы в чате выключил" in said(app)

        reading["chats"] = [conversation("52")]
        reading["dialogue"] = dialogue(theirs("50", "Когда будет готово?"), theirs("52", "Ну?"))
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        assert len(sending["sent"]) == 2 and "Готовый ответ" in app.bot.sent[-1][1]
    finally:
        await db.close()


async def test_login_lost_while_answering_leaves_the_answer_to_the_person(tmp_path, monkeypatch):
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await switch_on(app, OWNER)

        async def no_login(platform: str, chat_id: int) -> bool:
            return False

        monkeypatch.setattr(app, "can_send", no_login)
        await app.chat_auto_go(OWNER, "customer_one", DRAFT, mid="50")
        assert sending["sent"] == []
        shown = app.bot.sent[-1][1]
        assert "Готовый ответ" in shown and "входа на Kwork нет" in shown
        assert "chat:send:customer_one" in callbacks(app.bot.markups[-1])
        assert (await app.person_auto(OWNER)).auto_chat is True  # это не неудача отправки
    finally:
        await db.close()


async def test_own_answer_does_not_turn_into_a_waiting_reminder(tmp_path, monkeypatch):
    """Список чатов читается до отправки и всё ещё показывает заказчика последним: ответ бота —
    тоже ответ, напоминания «ждёт ответа» быть не должно."""
    db, app, reading, sending = await fresh(tmp_path, monkeypatch, chats=[conversation()])
    try:
        await switch_on(app, OWNER)
        await app.check_cabinets()
        await asyncio.sleep(0.05)
        await app.track_chats(OWNER, [conversation()], ME)  # список ещё не узнал об ответе бота
        assert sending["sent"] and await app.waiting_of(OWNER) == {}
        await app.remind_waiting(OWNER)
        assert "ждёт ответа" not in said(app)
    finally:
        await db.close()


def test_switch_name_is_known_to_the_bot():
    assert bot_module.AUTO_SWITCHES["auto_chat"] == "Авто-ответы в чате"
    assert "Авто-ответы в чате включены" in bot_module.AUTO_ON["auto_chat"]
    assert "auto_chat" in bot_module.ANY_MODE
