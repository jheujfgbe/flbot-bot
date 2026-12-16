"""«🎓 Новичку»: с чего начать на каждой бирже — регистрация, как стать продавцом, что бесплатно,
что делает бот; галочки «✅ Сделал» и вход/анкета из той же карточки."""

from __future__ import annotations

import re
from types import SimpleNamespace  # noqa: TC003 — заглушки сообщений в тестах

from flbot.core import newbie
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import (
    BTN_START,
    guide_keyboard,
    main_menu,
    others_keyboard,
    sessions_keyboard,
    start_keyboard,
)
from tests.test_market_bot import market_app
from tests.test_tz_files import Click, Note, callbacks

GUIDES = {guide.key: guide for guide in newbie.MAIN_GUIDES}


async def test_the_button_is_in_the_menu_for_everyone_and_explained_in_the_help(tmp_path, monkeypatch):
    for owner, filled in ((False, False), (True, True)):
        texts = {
            button.text
            for row in main_menu(is_owner=owner, paused=False, persona_filled=filled).keyboard
            for button in row
        }
        assert BTN_START in texts
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    note = Note(1, "❓ Помощь")
    await app.cmd_help(note)
    assert "🎓 <b>Новичку</b>" in note.answers[0] and "регистрация, как стать продавцом" in note.answers[0]
    start = Note(1, "/start")
    await app.cmd_start(start)
    assert "🎓 — с чего начать на биржах" in start.answers[0]


def test_start_screen_shows_what_is_ready_and_the_plan():
    fresh = newbie.start_text(newbie.StartFacts())
    assert "❌" not in fresh and "⬜ 📝 Анкета" in fresh and "нет ни одного" in fresh
    assert "⬜ 📤 Отклики" in fresh and "Кворков на Kwork: 0" in fresh
    for number in ("1.", "2.", "3.", "4.", "5."):
        assert f"\n{number} <b>" in fresh
    assert "бесплатных: Kwork" in fresh and "Стань продавцом" in fresh
    ready = newbie.start_text(
        newbie.StartFacts(persona=True, logins=("kwork", "flru"), sendable=True, kworks=3, waiting=2)
    )
    assert "✅ 📝 Анкета" in ready and "✅ 🔐 Вход на биржи: Kwork · FL.ru" in ready
    assert "✅ 📤 Отклики" in ready and "Кворков на Kwork: 3 · ждут твоего «✅»: 2" in ready
    assert "❌" not in ready


def test_every_connected_exchange_has_a_full_card_with_free_and_paid_parts():
    for guide in newbie.MAIN_GUIDES:
        assert guide.register_url.startswith("https://") and guide.help_url.startswith("https://")
        assert guide.free and guide.paid and guide.after and len(guide.steps) >= 3
        text = newbie.guide_text(guide, logged=False, sendable=False, done=[])
        assert text.count("<b>") >= len(guide.steps) and "Бесплатно:" in text and "Платно:" in text
        assert "Дальше бот:" in text and newbie.CHECKED in text and "⚪ входа в боте нет" in text
        done = newbie.guide_text(guide, logged=True, sendable=guide.key == "kwork", done=[guide.steps[0].key])
        assert "✅ вход в боте есть" in done and "✅ 1. <b>" in done and "⬜ 2. <b>" in done
        if guide.key == "kwork":
            assert "отклики уходят кнопкой" in done


def test_rules_of_the_exchanges_are_in_the_cards():
    assert "30 коннектов" in newbie.guide_text(newbie.KWORK, logged=False, sendable=False, done=[])
    assert "Сбер ID" in newbie.guide_text(newbie.FLRU, logged=False, sendable=False, done=[])
    assert "селфи" in newbie.guide_text(newbie.MQL5, logged=False, sendable=False, done=[])
    assert "6 ставок в месяц" in newbie.guide_text(newbie.FREELANCER, logged=False, sendable=False, done=[])
    assert "1 290 ₽" in newbie.guide_text(newbie.WORKZILLA, logged=False, sendable=False, done=[])
    others = newbie.others_text()
    for title in (
        "YouDo",
        "Яндекс Услуги",
        "Профи.ру",
        "Freelance.ru",
        "Weblancer",
        "Telegram-каналы",
        "LaborX",
        "GoLance",
    ):
        assert title in others, title
    assert "Хабр Фриланс закрылся" in others


def test_keyboards_lead_to_cards_steps_and_bot_buttons():
    start = start_keyboard({"kwork"})
    data = callbacks(start)
    assert "nb:guide:kwork" in data and "nb:others" in data and "nb:login" in data and "nb:persona" in data
    assert "ast:market" in data
    assert any(
        button.text.startswith("✅ 🎓 Kwork") for row in start.inline_keyboard for button in row
    )
    card = guide_keyboard(newbie.KWORK, ["reg"])
    data = callbacks(card)
    assert "nb:tick:kwork:reg" in data and "nb:tick:kwork:profile" in data
    assert f"nb:tick:kwork:{newbie.KWORK.steps[-1].key}" in data and "nb:start" in data
    assert "ast:market" in data and "home:orders" in data and "ses:login:kwork" in data
    urls = [button.url for row in card.inline_keyboard for button in row if button.url]
    assert urls == [newbie.KWORK.register_url, newbie.KWORK.help_url]
    assert "ses:login:workzilla" in callbacks(guide_keyboard(newbie.WORKZILLA))
    links = [button.url for row in others_keyboard().inline_keyboard for button in row if button.url]
    assert links == [url for _title, _text, url, _price in newbie.OTHERS]
    assert "nb:start" in callbacks(others_keyboard())
    # панель бирж ведёт сюда же
    assert "nb:start" in callbacks(sessions_keyboard(bot_module.PLATFORMS, set()))


def test_next_step_is_the_first_unchecked_step_of_the_exchange():
    assert newbie.next_step(newbie.KWORK, []).key == "reg"
    assert newbie.next_step(newbie.KWORK, ["reg", "profile"]).key == "payout"
    assert newbie.next_step(newbie.KWORK, ["reg", "profile", "payout"]) is None  # дальше — шаги бота


async def test_screen_takes_readiness_from_the_bot_state(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    note = Note(1, BTN_START)
    await app.cmd_newbie(note)
    text = note.answers[0]
    # анкета заполнена и вход на Kwork есть (их готовит market_app), кворков на бирже — один
    assert "✅ 📝 Анкета" in text and "✅ 🔐 Вход на биржи: Kwork" in text
    assert "✅ 📤 Отклики на Kwork уходят кнопкой" in text and "Кворков на Kwork: 1" in text
    assert "✅ 🎓 Kwork" not in text  # в тексте — только в кнопках
    assert "nb:guide:kwork" in callbacks(note.sheets[0])


async def test_done_marks_are_kept_per_exchange_and_shown_as_ticks(tmp_path, monkeypatch):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    click = Click(1, "nb:guide:flru")
    await app.cb_newbie(click)
    assert "FL.ru — с нуля до продавца" in app.bot.sent[-1] and "⚪ входа в боте нет" in app.bot.sent[-1]
    click = Click(1, "nb:tick:flru:reg")
    await app.cb_newbie(click)
    assert click.answers == ["Отметил: сделал"]
    assert "✅ 1. <b>Зарегистрируйся</b>" in app.bot.sent[-1]
    assert await app.db.kv_get(f"{newbie.GUIDE_KV}:1", {}) == {"flru": ["reg"]}
    click = Click(1, "nb:tick:flru:reg")  # второе нажатие снимает отметку
    await app.cb_newbie(click)
    assert click.answers == ["Снял отметку"] and "⬜ 1. <b>Зарегистрируйся</b>" in app.bot.sent[-1]
    assert await app.db.kv_get(f"{newbie.GUIDE_KV}:1", {}) == {"flru": []}


async def test_buttons_of_the_screen_open_the_existing_panels(tmp_path, monkeypatch):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    click = Click(1, "nb:others")
    await app.cb_newbie(click)
    assert "Другие биржи" in app.bot.sent[-1] and any(b.url for b in app.bot.markups[-1].inline_keyboard[0])
    click = Click(1, "nb:login")
    await app.cb_newbie(click)
    assert "🌐 <b>Биржи и вход</b>" in app.bot.sent[-1]
    click = Click(1, "nb:persona")
    await app.cb_newbie(click)
    assert "📝 <b>Анкета исполнителя</b>" in app.bot.sent[-1]
    click = Click(1, "nb:start")
    await app.cb_newbie(click)
    assert "Новичку: с чего начать" in app.bot.sent[-1]


async def test_the_screen_edits_the_message_under_the_button_and_survives_a_deleted_one(
    tmp_path, monkeypatch
):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    edits: list[str] = []

    class OldMessage:
        """Сообщение, под которым нажата кнопка: карточка должна встать в него же."""

        chat = SimpleNamespace(id=1)

        async def edit_text(self, text, reply_markup=None):
            edits.append(text)

        async def answer(self, text, reply_markup=None):
            await app.bot.send_message(1, text, reply_markup=reply_markup)

    class DeletedMessage(OldMessage):
        async def edit_text(self, text, reply_markup=None):
            raise RuntimeError("message to edit not found")

    monkeypatch.setattr(bot_module, "Message", OldMessage)
    click = Click(1, "nb:guide:mql5")
    click.message = OldMessage()
    await app.cb_newbie(click)
    assert edits and "MQL5 — с нуля до продавца" in edits[0] and not app.bot.sent
    click.message = DeletedMessage()  # сообщение с кнопкой удалили — карточка придёт новым сообщением
    await app.cb_newbie(click)
    assert "MQL5 — с нуля до продавца" in app.bot.sent[-1]


async def test_a_card_that_no_longer_exists_is_told_and_the_screen_returns(tmp_path, monkeypatch):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    click = Click(1, "nb:guide:nosuch")
    await app.cb_newbie(click)
    assert click.answers and "устарела" in click.answers[0]
    assert not app.bot.sent


def test_no_exchange_rule_mentions_the_owner_or_personal_data():
    text = "".join(
        newbie.guide_text(guide, logged=False, sendable=False, done=[]) for guide in newbie.MAIN_GUIDES
    ) + newbie.others_text() + newbie.start_text(newbie.StartFacts())
    assert not re.search(r"\b8\d{10}\b|@\w+bot\b", text)
