"""Анкета из свободного рассказа: в неё попадает только сказанное, а сохраняет её сам человек."""

from __future__ import annotations

from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import Persona, load_persona
from flbot.core.persona_story import merge_story, persona_from_story, story_missing
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.base import EngineBusy
from flbot.engine.chain import PATIENT_STEP, PATIENT_WAIT_SEC
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_bot_parts import _order, stub_chain
from tests.test_model_patience import SomedayEngine, quick_waits
from tests.test_tz_files import TOKEN, Click, FakeBot, Note, callbacks

SETTINGS_PATH = ROOT / "config" / "settings.yaml"
STORY = (
    "Меня зовут Саня. Делаю телеграм ботов на python, писал бота для магазина заказов и бота записи "
    "в барбершоп. Работаю в VS Code, библиотека aiogram. Хочу от 3000 за заказ, могу 5 часов в день."
)
# Модель «достроила» правдоподобное: Flutter, Docker и сайт для автосервиса в рассказе не звучали.
ANSWER = {
    "name": "Саня",
    "skills": ["телеграм боты на python", "мобильные приложения на Flutter"],
    "tools": ["python", "aiogram", "VS Code", "Docker"],
    "cases": ["бот для магазина заказов", "сайт для автосервиса"],
    "rates": "от 3000 за заказ",
    "hours": "5 часов в день",
}


def test_only_what_the_person_said_reaches_the_questionnaire():
    persona = merge_story(STORY, ANSWER, Persona())
    assert persona.name == "Саня" and persona.filled
    assert persona.skills == ["телеграм боты на python"]
    assert persona.tools == ["python", "aiogram", "VS Code"]
    assert persona.cases == ["бот для магазина заказов"]
    assert persona.rates == "от 3000 за заказ" and persona.hours == "5 часов в день"


def test_prices_and_hours_cannot_be_made_up():
    persona = merge_story(STORY, {"rates": "от 5000 за заказ", "hours": "8 часов в день"}, Persona())
    assert persona.rates == "" and persona.hours == ""
    assert merge_story("ни слова о цене", {"rates": "1000", "name": "—"}, Persona()).rates == ""
    # короткое имя — как есть из рассказа; такого не было — не берём
    assert merge_story("Меня зовут Ян", {"name": "Ян"}, Persona()).name == "Ян"
    assert merge_story("Меня зовут Ян", {"name": "Яна"}, Persona()).name == ""


def test_fields_the_person_did_not_mention_keep_their_old_values():
    current = Persona(name="Саня", skills=["телеграм боты на python"], rates="от 2000")
    persona = merge_story(
        "Ещё делаю парсеры сайтов на python, на фрилансе с 2020 года",
        {"skills": ["парсеры сайтов на python"], "cases": ["парсер цен конкурсов"]},
        current,
    )
    assert persona.name == "Саня" and persona.rates == "от 2000"
    assert persona.skills == ["телеграм боты на python", "парсеры сайтов на python"]
    assert persona.cases == []  # по описанию умения работой не становится


def test_what_is_still_missing_is_named():
    empty = Persona(name="Саня", skills=["боты"])
    assert story_missing(empty) == [
        "реальные работы (это главный аргумент в отклике)",
        "инструменты: языки, фреймворки, программы",
        "ставку",
        "сколько часов в день есть на заказы",
    ]
    full = Persona(name="Саня", skills=["боты"], cases=["работа"], tools=["python"], rates="1000", hours="2")
    assert story_missing(full) == []


async def make(tmp_path, monkeypatch, answer: object):
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    db = await Database.open(tmp_path / "bot.db")
    chain, engine = stub_chain(answer)
    config = load_config(SETTINGS_PATH)
    app = BotApp(Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain))
    app.bot = FakeBot()
    app.owner_id = 1
    return app, db, engine


async def test_story_becomes_a_questionnaire_only_after_the_person_approves(tmp_path, monkeypatch):
    app, db, _ = await make(tmp_path, monkeypatch, ANSWER)
    try:
        intro = Note(1, "")
        await app.cmd_persona(intro)
        shown = intro.answers[0]
        # Своя анкета пуста, но работать бот может и на своей базе — об этом сказано прямо
        assert "О себе ты ещё ничего не рассказал" in shown and "своя база" in shown
        assert "своими словами" in shown and "Не хватает" in shown
        assert callbacks(intro.sheets[0]) == [
            "pers:ask", "pers:kwork", "pers:profile", "pers:safety"
        ] and app.story_active(1)
        assert not (await load_persona(db, 1)).filled  # ничего не сохранено, пока человек не сказал «верно»

        note = Note(1, STORY)
        await app.on_text(note)
        assert "Вот что получилось из рассказа" in note.answers[0] and "Саня" in note.answers[0]
        assert "Flutter" not in note.answers[0] and "Docker" not in note.answers[0]
        assert "бот для магазина заказов" in note.answers[0]
        assert callbacks(note.sheets[0]) == ["pers:save", "pers:ask"]
        assert not app.story_active(1) and not (await load_persona(db, 1)).filled

        click = Click(1, "pers:save")
        await app.cb_persona(click)
        persona = await load_persona(db, 1)
        assert persona.name == "Саня" and "Анкета сохранена" in app.bot.sent[-1]
        assert app._personas[1] and app.bot.markups[-1] is not None  # с панелью кнопок
    finally:
        await db.close()


async def test_questions_after_the_story_show_its_answers_as_current(tmp_path, monkeypatch):
    app, db, _ = await make(tmp_path, monkeypatch, ANSWER)
    try:
        await app.cmd_persona(Note(1, ""))
        await app.on_text(Note(1, STORY))
        await app.cb_persona(Click(1, "pers:ask"))
        assert "1/6." in app.bot.sent[-1] and "Сейчас: Саня" in app.bot.sent[-1]
        await app.on_text(Note(1, "."))  # имя из рассказа верное — оставляем одной точкой
        assert "2/6." in app.bot.sent[-1] and "Сейчас: телеграм боты на python" in app.bot.sent[-1]
        stray = Note(1, "привет")
        await app.on_text(stray)
        assert "3/6." in app.bot.sent[-1]  # в режиме вопросов текст — ответ, а не «не понял»
        await app.on_text(Note(1, "стоп"))
        assert 1 not in app.wizard and not (await load_persona(db, 1)).filled  # «стоп» — без сохранения
    finally:
        await db.close()


async def test_short_story_is_asked_to_be_longer_and_busy_model_keeps_the_mode(tmp_path, monkeypatch):
    pauses = quick_waits(monkeypatch)
    app, db, engine = await make(tmp_path, monkeypatch, ANSWER)
    try:
        await app.cmd_persona(Note(1, ""))
        short = Note(1, "Саня, боты")
        await app.on_text(short)
        assert "слишком коротко" in short.answers[0] and app.story_active(1)

        # перегрузка затянулась: пять минут ожидания — и рассказ никуда не делся
        engine.answer = EngineBusy("сервис модели перегружен")
        busy = Note(1, STORY)
        await app.on_text(busy)
        assert "перегружена" in busy.answers[0] and app.story_active(1)
        assert sum(pauses) == PATIENT_WAIT_SEC and app.bot.sent.count(bot_module.MODEL_WAITING) == 1

        # модель перегружена один раз: бот пережидает сам — рассказ присылать заново не нужно
        app.pipeline.chain.engines = [SomedayEngine(1, ANSWER)]
        told = Note(1, STORY)
        await app.on_text(told)
        assert "Вот что получилось" in told.answers[0] and not app.story_active(1)  # рассказ принят
        assert sum(pauses) == PATIENT_WAIT_SEC + PATIENT_STEP
        assert app.bot.sent.count(bot_module.MODEL_WAITING) == 2  # по одному сообщению на каждый рассказ
    finally:
        await db.close()


async def test_a_delivered_job_can_be_added_to_the_questionnaire_as_a_real_work(tmp_path, monkeypatch):
    app, db, _ = await make(tmp_path, monkeypatch, ANSWER)
    try:
        await db.add_orders([_order()])
        await db.job_upsert(
            "kwork",
            "1",
            status="done",
            review={"ok": True, "summary": "Скрипт и README на месте", "issues": []},
        )
        click = Click(1, "pers:add:kwork:1")
        await app.cb_persona(click)
        assert (await load_persona(db, 1)).cases == ["«Сделать парсер товаров»: Скрипт и README на месте"]
        assert click.answers == ["Добавил в анкету"]
        again = Click(1, "pers:add:kwork:1")
        await app.cb_persona(again)
        assert "уже в анкете" in again.answers[0]
        missing = Click(1, "pers:add:kwork:9")
        await app.cb_persona(missing)
        assert "не найдена" in missing.answers[0]
    finally:
        await db.close()


async def test_model_answer_that_is_not_json_is_reported_and_nothing_is_saved(tmp_path, monkeypatch):
    app, db, _ = await make(tmp_path, monkeypatch, "просто текст без json")
    try:
        await app.cmd_persona(Note(1, ""))
        note = Note(1, STORY)
        await app.on_text(note)
        assert "не по формату" in note.answers[0] and app.story_active(1)
        assert not (await load_persona(db, 1)).filled
        assert await persona_from_story(app.pipeline.chain, STORY, Persona()) is None
    finally:
        await db.close()
