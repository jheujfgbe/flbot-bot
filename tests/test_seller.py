"""Анкета из кабинета продавца на Kwork: описания кворков человека — его собственные слова; черновики
кабинета услугами не считаются; придумыватель кворков не повторяет то, что уже стоит на бирже."""

from __future__ import annotations

import json

from flbot.core.persona import load_persona
from flbot.engine.base import EngineBusy
from flbot.engine.chain import PATIENT_STEP
from flbot.market import seller
from flbot.market.seller import SellerKwork, as_story, parse_groups
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import persona_keyboard
from tests.test_market import Scripted
from tests.test_market_bot import ByPrompt, market_app
from tests.test_model_patience import quick_waits
from tests.test_tz_files import Click, Note

RAW = json.dumps(
    {
        "active": {
            "title": "Активные",
            "count": 2,
            "posts": [
                {
                    "PID": 1,
                    "gtitle": "Боты для соц сетей",
                    "gdesc": (
                        "&lt;p&gt;Создаю ботов для Telegram и ВКонтакте под ключ."
                        "&lt;/p&gt;&lt;p&gt;&lt;/p&gt;"
                    ),
                    "ginst": "&lt;p&gt;Опишите задачу и сценарий.&lt;/p&gt;",
                    "price": 2500,
                    "days": 2,
                    "gwork": "1 бот",
                    "url": "/script-programming/1/boty",
                },
                {
                    "PID": 2,
                    "gtitle": "Создание сайтов",
                    "gdesc": "",
                    "price": 3500,
                    "days": 1,
                    "url": "/website-development/2/sites",
                },
            ],
        },
        "feated": {
            "title": "Остановленные",
            "count": 1,
            "posts": [
                {
                    "PID": 3,
                    "gtitle": "Вертикальный контент",
                    "gdesc": "&lt;p&gt;Смонтирую видео.&lt;/p&gt;",
                    "price": 2000,
                    "days": 5,
                    "url": "/animation/3/video",
                }
            ],
        },
        "draft": {
            "title": "Черновики",
            "count": 2,
            "posts": [
                {"PID": 4, "gtitle": "Сделаю бота", "gdesc": "", "url": "/script-programming/4/sdelayu-bota"},
                {"PID": 5, "gtitle": "Черновик 2", "gdesc": "", "url": "/script-programming/5/chernovik-2"},
            ],
        },
        "all": {
            "title": "Все",
            "count": 3,
            "posts": [
                {
                    "PID": 1,
                    "gtitle": "Боты для соц сетей",
                    "gdesc": "",
                    "price": 2500,
                    "days": 2,
                    "url": "/script-programming/1/boty",
                },
                {
                    "PID": 4,
                    "gtitle": "Сделаю бота",
                    "gdesc": "",
                    "url": "/script-programming/4/sdelayu-bota",
                },
            ],
        },
    },
    ensure_ascii=False,
)

KWORKS = [
    SellerKwork(
        title="Боты для соц сетей",
        description="Создаю ботов для Telegram и ВКонтакте под ключ: приём заявок, рассылки.",
        instruction="Опишите задачу и сценарий.",
        price=2500,
        days=2,
        volume="1 бот",
        url="/script-programming/1/boty",
        active=True,
        group="active",
    ),
    SellerKwork(
        title="Вертикальный контент",
        description="Смонтирую видео.",
        url="/animation/3/video",
        active=False,
        group="feated",
    ),
]
ANSWER = {  # как настоящая модель: только то, что есть в описаниях кворков
    "name": "Александр",  # в кворках имени нет — не должно попасть в анкету
    "skills": ["создание ботов", "мобильные приложения"],  # второго в кворках нет — не попадёт
    "tools": ["telegram"],
    "cases": [],
    "rates": "от 2500",  # цена кворка
    "hours": "4 часа в день",  # этого числа в кворках нет — не попадёт
}


def fake_reader(answer):
    """Вместо кабинета продавца — готовый ответ; помнит, для кого читали."""
    calls: list[int] = []

    def read(sessions, chat_id):
        calls.append(chat_id)
        return answer

    read.calls = calls
    return read


def test_cabinet_is_parsed_without_drafts_and_duplicates():
    kworks = parse_groups(RAW)
    assert [kwork.title for kwork in kworks] == [
        "Боты для соц сетей",
        "Создание сайтов",
        "Вертикальный контент",
    ]
    first = kworks[0]
    assert first.active and first.price == 2500 and first.days == 2 and first.volume == "1 бот"
    assert first.description == "Создаю ботов для Telegram и ВКонтакте под ключ."  # без тегов
    assert kworks[2].active is False and kworks[2].group == "feated"
    assert parse_groups("null") == [] and parse_groups("не json") == [] and parse_groups("[1]") == []


def test_services_become_a_story_in_the_sellers_own_words():
    story = as_story(parse_groups(RAW))
    assert story.startswith("Я продаю на бирже Kwork такие услуги. Описания писал сам:")
    assert "Услуга 1: «Боты для соц сетей»" in story
    assert "Что делаю: Создаю ботов для Telegram и ВКонтакте под ключ." in story
    assert "Что нужно от заказчика: Опишите задачу и сценарий." in story
    assert "Условия: цена 2500 ₽, срок 2 дня, объём: 1 бот" in story
    assert "срок 1 день" in story and "срок 5 дней" in story
    assert "Сделаю бота" not in story and "Черновик" not in story and "<p>" not in story


async def test_the_button_is_in_the_questionnaire(tmp_path, monkeypatch):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    note = Note(1, "📝 Анкета")
    await app.cmd_persona(note)
    data = [button.callback_data for row in persona_keyboard().inline_keyboard for button in row]
    assert data == ["pers:ask", "pers:kwork"]
    assert "«📥 Взять с Kwork»" in note.answers[0]


async def test_questionnaire_is_collected_from_the_sellers_kworks(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    reader = fake_reader(KWORKS)
    monkeypatch.setattr(bot_module, "read_seller_kworks", reader)
    story_engine = Scripted([ANSWER])
    app.pipeline.chain.engines = [story_engine]
    before = (await load_persona(db, 1)).as_text()

    await app.cb_persona(Click(1, "pers:kwork"))

    assert reader.calls == [1] and story_engine.calls == 1
    shown = app.bot.sent[-1]
    assert "Прочитал твои кворки на Kwork" in shown and "их 2" in shown
    assert "Вот что получилось из описаний твоих кворков" in shown
    assert "Имя: Саня" in shown and "создание ботов" in shown and "телеграм" in shown.lower()
    for invented in ("Александр", "мобильные приложения", "4 часа в день"):  # выдуманного не добавляется
        assert invented not in shown
    assert "как тебя зовут" not in shown  # имя в анкете уже было
    assert "Создаю ботов для Telegram и ВКонтакте" in story_engine.prompts[0]
    assert "Смонтирую видео" in story_engine.prompts[0]  # остановленный кворк — тоже его слова
    assert (await load_persona(db, 1)).as_text() == before  # анкета не сохранилась сама
    assert await db.kv_get(f"{seller.EXISTING_KV}:1") == ["Боты для соц сетей", "Вертикальный контент"]
    data = [button.callback_data for row in app.bot.markups[-1].inline_keyboard for button in row]
    assert data == ["pers:save", "pers:ask"]

    await app.cb_persona(Click(1, "pers:save"))  # сохраняет только кнопка человека
    saved = await load_persona(db, 1)
    assert saved.name == "Саня" and saved.skills[-1] == "создание ботов" and "telegram" in saved.tools


async def test_name_is_asked_by_one_message_when_the_questionnaire_is_empty(tmp_path, monkeypatch):
    from flbot.core.persona import Persona, save_persona

    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await save_persona(db, 1, Persona())
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader(KWORKS))
    app.pipeline.chain.engines = [Scripted([ANSWER])]

    await app.cb_persona(Click(1, "pers:kwork"))
    assert "как тебя зовут" in app.bot.sent[-1]
    assert not (await load_persona(db, 1)).filled

    note = Note(1, "Александр")
    await app.on_text(note)
    assert "Имя: Александр" in note.answers[0] and "создание ботов" in note.answers[0]
    assert "как тебя зовут" not in note.answers[0]
    assert not (await load_persona(db, 1)).filled  # и теперь — только после «✅ Всё верно»
    note = Note(1, "это уже не имя")  # режим имени погашен: текст не попадает в анкету
    await app.on_text(note)
    assert "Не понял" in note.answers[0]
    await app.cb_persona(Click(1, "pers:save"))
    saved = await load_persona(db, 1)
    assert saved.name == "Александр" and saved.skills == ["создание ботов"]


async def test_without_login_or_when_the_cabinet_fails_the_person_hears_why(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch, login=False)
    click = Click(1, "pers:kwork")
    await app.cb_persona(click)
    assert "Сначала передай вход" in click.answers[0] and engine.calls == 0

    await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": True})
    failure = "Кабинет продавца на Kwork не открылся: TimeoutError. Попробуй ещё раз."
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader(failure))
    await app.cb_persona(Click(1, "pers:kwork"))
    assert app.bot.sent[-1] == failure and engine.calls == 0


async def test_no_kworks_on_kwork_and_the_bot_makes_them_itself(tmp_path, monkeypatch):
    """Кворков на бирже нет — бот больше не отсылает человека к анкете, а делает пять кворков сам."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader([]))
    await db.kv_set(f"{seller.EXISTING_KV}:1", [])  # на бирже нет ни одной услуги
    before = (await load_persona(db, 1)).as_text()

    await app.cb_persona(Click(1, "pers:kwork"))

    drafts = await db.kv_get("kwork_drafts:1", {})
    assert len(drafts) == bot_module.KWORK_BATCH == 5
    assert app.bot.sent[0] == bot_module.KWORKS_ANNOUNCE and len(app.bot.photos) == 5
    assert "Готово: 5 кворков ждут решения" in app.bot.sent[-1]
    assert len(set(engine.kwork_hints)) == 5  # каждый на свою идею, а не пять копий
    assert all(bot_module.KWORK_STARTER_LINE in photo for photo in app.bot.photos)  # первые — для старта
    assert "Заказчику 1 500 ₽" in app.bot.photos[-1] and "срок: 1 день" in app.bot.photos[-1]
    assert (await load_persona(db, 1)).as_text() == before  # анкету бот не трогал


async def test_an_empty_read_does_not_erase_the_services_remembered_earlier(tmp_path, monkeypatch):
    """Кабинет мог прочитаться пустым из-за медленной страницы — прежние услуги остаются в памяти,
    и придуманные кворки их не повторяют."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader([]))
    await db.kv_set(f"{seller.EXISTING_KV}:1", ["Боты для соц сетей"])

    await app.cb_persona(Click(1, "pers:kwork"))

    assert len(await db.kv_get("kwork_drafts:1", {})) == 5  # кворки бот всё равно делает сам
    assert await db.kv_get(f"{seller.EXISTING_KV}:1") == ["Боты для соц сетей"]
    asked = [prompt for prompt in engine.prompts if "Придумай один кворк" in prompt]
    assert len(asked) == 5 and all("— Боты для соц сетей" in prompt for prompt in asked)


async def test_persona_from_kwork_waits_out_the_overloaded_model(tmp_path, monkeypatch):
    pauses = quick_waits(monkeypatch)
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader(KWORKS))
    app.pipeline.chain.engines = [Scripted([EngineBusy("перегрузка"), ANSWER])]

    await app.cb_persona(Click(1, "pers:kwork"))

    assert pauses == [PATIENT_STEP] and app.bot.sent[:-1] == [bot_module.MODEL_WAITING]
    assert "Прочитал твои кворки на Kwork" in app.bot.sent[-1]  # «нажми позже» не прозвучало


class StoryThenKworks(ByPrompt):
    """Как настоящая модель: на рассказ о себе — анкета, дальше — идеи и кворки."""

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        if system.startswith("Ты помогаешь фрилансеру заполнить анкету"):
            self.calls += 1
            self.prompts.append(user)
            return json.dumps(STORY_ANSWER, ensure_ascii=False)
        return await super().complete(system, user, timeout_sec=timeout_sec)


STORY_ANSWER = {
    "name": "Саня",
    "skills": ["боты на python", "парсеры сайтов"],
    "tools": ["python"],
    "cases": [],
    "rates": "от 3000 за заказ",
    "hours": "4 часа в день",
}


async def test_without_a_questionnaire_the_bot_asks_for_a_story_and_then_makes_kworks_itself(
    tmp_path, monkeypatch
):
    from flbot.core.persona import Persona, save_persona

    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await save_persona(db, 1, Persona())
    engine = StoryThenKworks()
    app.pipeline.chain.engines = [engine]
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader([]))

    await app.cb_persona(Click(1, "pers:kwork"))
    shown = app.bot.sent[-1]
    assert "нет кворков — сделаю их сам" in shown and "расскажи о себе" in shown
    assert engine.calls == 0 and 1 in app._kworks_wanted  # без анкеты кворки не придумываются

    story = "Меня зовут Саня. Умею боты на python и парсеры сайтов. Хочу от 3000 за заказ, 4 часа в день."
    note = Note(1, story)
    await app.on_text(note)
    assert "Вот что получилось из рассказа" in note.answers[0]
    assert not (await db.kv_get("kwork_drafts:1", {}))  # анкета ещё не сохранена — кворков нет

    await app.cb_persona(Click(1, "pers:save"))  # «✅ Всё верно»
    assert len(await db.kv_get("kwork_drafts:1", {})) == 5  # обещанные кворки сделались сами
    assert any(bot_module.KWORKS_GOING in text for text in app.bot.sent)
    assert "5 кворков ждут решения" in app.bot.sent[-1]
    assert not app._kworks_wanted


async def test_saying_stop_cancels_the_kworks_the_bot_promised(tmp_path, monkeypatch):
    from flbot.core.persona import Persona, save_persona

    app, db, engine = await market_app(tmp_path, monkeypatch)
    await save_persona(db, 1, Persona())
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader([]))
    await app.cb_persona(Click(1, "pers:kwork"))
    assert 1 in app._kworks_wanted

    note = Note(1, "стоп")
    await app.on_text(note)
    assert "Анкета не изменена" in note.answers[0] and 1 not in app._kworks_wanted
    assert engine.calls == 0


async def test_new_kworks_do_not_repeat_what_is_already_on_the_exchange(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    await db.kv_set(f"{seller.EXISTING_KV}:1", ["Боты для соц сетей"])
    await app.cb_market(Click(1, "kw:new"))
    assert "Эти услуги у него уже есть" in engine.prompts[0]
    assert "— Боты для соц сетей" in engine.prompts[0]
