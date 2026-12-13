"""Автоанкета: рабочая анкета есть у каждого — ответы человека плюс умения и инструменты самого бота.
Отклики, кворки и работы пишутся и тому, кто о себе ничего не рассказал; в базе остаются только
слова человека, а база бота подмешивается к ним при работе."""

from __future__ import annotations

from flbot.core.persona import BOT_SKILLS, Persona, load_persona, save_persona, working, working_persona
from flbot.core.pipeline import Processed
from flbot.db import Database
from flbot.market.drafts import TOOLS
from tests.test_bot_parts import GOOD_PARTS, _order
from tests.test_market import Scripted
from tests.test_market_bot import ByPrompt, market_app
from tests.test_seller import fake_reader
from tests.test_tz_files import Click, Note

PARSERS, SITES, DATA, TEXTS = (BOT_SKILLS[0][0], BOT_SKILLS[1][0], BOT_SKILLS[3][0], BOT_SKILLS[4][0])


def test_empty_answers_still_make_a_working_persona():
    own = Persona()
    assert not own.filled and own.as_text() == "(анкета не заполнена)"
    persona = working(own)
    assert persona.filled and persona.with_base and not own.with_base
    assert persona.skills == [skill for skill, _marks in BOT_SKILLS]
    assert persona.as_text().startswith(f"Умею: {PARSERS}") and "Имя:" not in persona.as_text()
    assert "Инструменты: Python (pandas, SQLite)" in persona.as_text()
    assert persona.short  # и без имени анкета не «пустая»


def test_what_the_person_said_comes_first_and_is_not_duplicated():
    own = Persona(
        name="Саня", skills=["парсеры сайтов на python", "делаю сайты на тильде"], tools=["python"]
    )
    persona = working(own)
    assert persona.skills[:2] == own.skills
    rest = persona.skills[2:]
    assert PARSERS not in rest and SITES not in rest  # про парсеры и сайты человек сказал сам
    assert DATA in rest and TEXTS in rest
    assert persona.tools[0] == "python" and "SQL" in persona.tools
    assert persona.tools.count("Python (pandas, SQLite)") == 0  # python уже назван
    assert persona.name == "Саня" and persona.cases == [] and persona.rates == ""
    assert persona.as_text().startswith(
        "Имя: Саня\nУмею: парсеры сайтов на python; делаю сайты на тильде;"
    )


def test_a_word_counts_only_from_its_start():
    """«git» есть в «Git», но не в «digital»: назвавший «digital-маркетинг» про Git не говорил."""
    assert "Git" in working(Persona(skills=["digital-маркетинг"])).tools
    told = working(Persona(tools=["Git", "Docker"]))
    assert told.tools[:2] == ["Git", "Docker"] and told.tools.count("Git") == 1  # своего не дублируем


def test_the_base_is_never_stored_as_the_persons_own_words():
    saved = working(Persona(skills=["переводы"])).model_dump(mode="json")
    assert "with_base" not in saved  # флаг рабочей анкеты в базу не пишется
    assert Persona.model_validate(saved).with_base is False


async def test_working_persona_adds_the_base_to_the_stored_answers(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        await save_persona(db, 1, Persona())
        assert not (await load_persona(db, 1)).filled
        assert (await working_persona(db, 1)).filled
    finally:
        await db.close()


async def test_the_bot_works_on_the_working_persona_and_keeps_the_answers_apart(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    try:
        await save_persona(db, 1, Persona())
        persona = await app.persona(1)
        assert persona.filled and PARSERS in persona.as_text()
        assert not (await app.own_persona(1)).filled and not app._personas[1]  # своя анкета пуста
        assert app.known_tools(5) == TOOLS  # стек бота — у каждого, а не только у владельца
    finally:
        await db.close()


async def test_without_a_story_kworks_are_made_on_the_bots_own_skills(tmp_path, monkeypatch):
    """«Он не заполняет кворки вообще»: без анкеты человека бот не придумывал ни одного."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    try:
        await save_persona(db, 1, Persona())
        await app.cb_market(Click(1, "kw:batch"))
        assert len(await db.kv_get("kwork_drafts:1", {})) == 5 and len(app.bot.photos) == 5
        assert "5 кворков ждут решения" in app.bot.sent[-1]
        assert PARSERS in engine.prompts[0]  # модели ушла рабочая анкета — с базой
        assert (await load_persona(db, 1)).skills == []  # а в базе — только слова человека
    finally:
        await db.close()


async def test_an_empty_exchange_gets_five_kworks_without_asking_for_a_story(tmp_path, monkeypatch):
    """«📥 Взять с Kwork» при пустом кабинете раньше звал рассказать о себе — теперь сразу делает кворки."""
    from flbot.telegram import bot as bot_module

    app, db, _engine = await market_app(tmp_path, monkeypatch)
    app.pipeline.chain.engines = [ByPrompt()]
    monkeypatch.setattr(bot_module, "read_seller_kworks", fake_reader([]))
    try:
        await save_persona(db, 1, Persona())
        await app.cb_persona(Click(1, "pers:kwork"))
        assert len(await db.kv_get("kwork_drafts:1", {})) == 5
        assert not any("расскажи о себе" in text for text in app.bot.sent)
    finally:
        await db.close()


async def test_a_reply_is_written_for_someone_who_told_nothing(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = Scripted([{**GOOD_PARTS, "fit": 8}])
    app.pipeline.chain.engines = [engine]
    try:
        await save_persona(db, 1, Persona())
        done = await app.draft_for(_order(), 1, await app.persona(1), redo=False)
        assert isinstance(done, Processed) and done.has_draft
        assert PARSERS in engine.prompts[0]
    finally:
        await db.close()


async def test_questions_save_only_the_persons_words_and_show_the_working_persona(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    try:
        await save_persona(db, 1, Persona())
        intro = Note(1, "")
        await app.cmd_persona(intro)
        assert "своя база" in intro.answers[0] and "без рассказа о тебе" in intro.answers[0]
        await app.cb_persona(Click(1, "pers:ask"))
        assert "1/6." in app.bot.sent[-1] and "Сейчас:" not in app.bot.sent[-1]  # база — не его ответ
        last = None
        for answer in ("Саня", "лендинги на тильде", ".", ".", ".", "."):
            last = Note(1, answer)
            await app.on_text(last)
        shown = last.answers[0]
        assert "Анкета сохранена" in shown and "Имя: Саня" in shown
        assert "Умею: лендинги на тильде;" in shown and PARSERS in shown and SITES not in shown
        stored = await load_persona(db, 1)
        assert stored.name == "Саня" and stored.skills == ["лендинги на тильде"] and stored.tools == []
        assert app._personas[1]  # своя анкета заполнена — в меню «📝 Анкета ✓»
    finally:
        await db.close()


async def test_drafts_no_longer_wait_for_a_questionnaire(tmp_path):
    """Раньше без имени и умений черновик не писался: «анкета не заполнена»."""
    from flbot.core.filters import FilterEngine, FilterRules
    from flbot.core.pipeline import Pipeline
    from tests.test_bot_parts import stub_chain

    pipeline = Pipeline(None, FilterEngine(FilterRules()), stub_chain({})[0])
    assert pipeline._draft_blocker(working(Persona())) is None
    assert "анкета не заполнена" in pipeline._draft_blocker(Persona())
