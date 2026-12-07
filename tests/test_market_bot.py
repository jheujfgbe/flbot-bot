"""Кнопки «🛒 Кворки»: придумать кворк и пример, поправить, заполнить форму, поставить после «✅»."""

from __future__ import annotations

from pathlib import Path

from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import Persona, save_persona
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.market.drafts import KworkDraft
from flbot.market.publisher import PublishResult
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_market import ANSWER, SAMPLE, Scripted
from tests.test_tz_files import TOKEN, Click, FakeBot, Note, callbacks

SETTINGS_PATH = ROOT / "config" / "settings.yaml"
PERSONA = Persona(
    name="Саня", skills=["телеграм боты на python", "парсеры сайтов"], tools=["python", "aiogram"]
)
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


async def market_app(tmp_path, monkeypatch, answers=None, *, login: bool = True):
    """Бот с базой во временной папке: владелец — чат 1, анкета заполнена, рисунки — без браузера."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    db = await Database.open(tmp_path / "bot.db")
    engine = Scripted(answers or [ANSWER])
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    config = load_config(SETTINGS_PATH)
    app = BotApp(Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain))
    app.bot = FakeBot()
    app.owner_id = 1
    await save_persona(db, 1, PERSONA)
    if login:
        await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": True})

    def picture(_draft, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(PNG)
        return target

    def pictures(work, folder: Path) -> list[Path]:
        return [picture(None, folder / f"{index}.png") for index in range(len(work.screens))]

    monkeypatch.setattr(bot_module.covers, "render_cover_sync", picture)
    monkeypatch.setattr(bot_module.art, "render_work_sync", pictures)
    return app, db, engine


def last_markup(app) -> list[str]:
    return next(callbacks(markup) for markup in reversed(app.bot.markups) if markup is not None)


async def stored_id(db, kind: str = "kwork_drafts") -> str:
    return next(iter(await db.kv_get(f"{kind}:1", {})))


async def invented(tmp_path, monkeypatch, answers=None) -> tuple:
    app, db, engine = await market_app(tmp_path, monkeypatch, answers)
    await app.cb_market(Click(1, "kw:new" if answers is None else "pf:new"))
    return app, db, engine


async def test_the_button_is_in_the_menu_and_the_help(tmp_path, monkeypatch):
    app, _db, _engine = await market_app(tmp_path, monkeypatch)
    texts = {button.text for row in app.menu(1).keyboard for button in row}
    assert "🛒 Кворки" in texts
    note = Note(1, "❓ Помощь")
    await app.cmd_help(note)
    assert "🛒 <b>Кворки</b>" in note.answers[0]


async def test_kwork_is_invented_from_the_questionnaire_and_shown_with_buttons(tmp_path, monkeypatch):
    app, db, engine = await invented(tmp_path, monkeypatch)
    assert engine.calls == 1 and "телеграм боты" in engine.prompts[0] and "Саня" in engine.prompts[0]
    caption = app.bot.photos[-1]
    assert f"«{ANSWER['title']}»" in caption and "2 500 ₽" in caption and "2 000 ₽" in caption
    data = last_markup(app)
    for prefix in ("kw:form:", "kw:price:", "kw:days:", "kw:more:", "kw:drop:"):
        assert any(item.startswith(prefix) for item in data), prefix
    assert "📝 <b>Описание</b>" in app.bot.sent[-1] and ANSWER["instruction"] in app.bot.sent[-1]
    saved = (await db.kv_get("kwork_drafts:1", {}))[await stored_id(db)]
    assert saved["draft"]["title"] == ANSWER["title"] and not saved.get("sent")
    assert not list((tmp_path / "workspace" / "market").iterdir())  # картинка отправлена — файл убран


async def test_without_a_questionnaire_nothing_is_invented(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    await save_persona(db, 1, Persona())
    await app.cb_market(Click(1, "kw:new"))
    await app.cb_market(Click(1, "pf:new"))
    assert engine.calls == 0
    assert "Сначала заполни анкету" in app.bot.sent[-1] and "кворк" in app.bot.sent[-2]
    assert "пример" in app.bot.sent[-1]


async def test_price_and_days_buttons_turn_and_are_saved(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)
    click = Click(1, f"kw:price:{item_id}")
    await app.cb_market(click)
    assert click.answers == ["Цена: теперь 3 000 ₽"]
    click = Click(1, f"kw:days:{item_id}")
    await app.cb_market(click)
    assert click.answers == ["Срок: теперь 4 дня"]
    draft = KworkDraft.from_dict((await db.kv_get("kwork_drafts:1", {}))[item_id]["draft"])
    assert draft.price == 3000 and draft.days == 4
    assert "3 000 ₽" in app.bot.photos[-1] and "4 дня" in app.bot.photos[-1]  # карточка обновилась


async def test_form_needs_kwork_login(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch, login=False)
    await app.cb_market(Click(1, "kw:new"))
    item_id = await stored_id(db)
    assert "noop" in last_markup(app) and not any(d.startswith("kw:form:") for d in last_markup(app))
    click = Click(1, f"kw:form:{item_id}")
    await app.cb_market(click)
    assert "Сначала передай вход" in click.answers[0] and engine.calls == 1


async def test_form_is_filled_and_waits_for_ready(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)
    shot = tmp_path / "form.png"
    shot.write_bytes(PNG)
    calls = []

    async def fake_prepare(sessions, chat_id, draft):
        calls.append(draft.title)
        return PublishResult(False, "Форма на Kwork заполнена", shot, (shot,), needs_confirm=True)

    monkeypatch.setattr(bot_module, "prepare_kwork", fake_prepare)
    photos = len(app.bot.photos)
    await app.cb_market(Click(1, f"kw:form:{item_id}"))
    assert calls == [ANSWER["title"]] and len(app.bot.photos) == photos + 2  # оба снимка
    assert last_markup(app) == [f"kw:go:{item_id}", "noop"]
    assert "Форма на Kwork заполнена" in app.bot.sent[-1]
    assert not (await db.kv_get("kwork_drafts:1", {}))[item_id].get("sent")


async def test_ready_button_puts_the_kwork_once(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)
    calls = []

    async def fake_publish(sessions, chat_id, draft):
        calls.append(draft.title)
        return PublishResult(True, "✅ Кворк поставлен: теперь он проходит модерацию Kwork.")

    monkeypatch.setattr(bot_module, "publish_kwork", fake_publish)
    await app.cb_market(Click(1, f"kw:go:{item_id}"))
    assert calls == [ANSWER["title"]]
    assert (await db.kv_get("kwork_drafts:1", {}))[item_id]["sent"]
    assert "Кворк поставлен" in app.bot.sent[-1]
    click = Click(1, f"kw:go:{item_id}")
    await app.cb_market(click)
    assert click.answers == ["Это уже поставлено на Kwork"] and calls == [ANSWER["title"]]


async def test_unconfirmed_publication_asks_the_person(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)

    async def fake_publish(sessions, chat_id, draft):
        return PublishResult(
            False,
            "Kwork не подтвердил создание кворка",
            unconfirmed=True,
            after_text="Спасибо! Кворк «Бот» успешно создан и отправлен на модерацию",
        )

    monkeypatch.setattr(bot_module, "publish_kwork", fake_publish)
    await app.cb_market(Click(1, f"kw:go:{item_id}"))
    assert last_markup(app) == [f"kw:yes:{item_id}", f"kw:no:{item_id}"]
    assert not (await db.kv_get("kwork_drafts:1", {}))[item_id].get("sent")
    await app.cb_market(Click(1, f"kw:yes:{item_id}"))
    assert (await db.kv_get("kwork_drafts:1", {}))[item_id]["sent"]
    assert await db.kv_get("kwork_success", "") == "Кворк «Бот» успешно создан"
    assert "Отметил" in app.bot.sent[-1]


async def test_other_variant_replaces_and_drop_removes(tmp_path, monkeypatch):
    app, db, engine = await invented(tmp_path, monkeypatch)
    first = await stored_id(db)
    await app.cb_market(Click(1, f"kw:more:{first}"))
    kept = await db.kv_get("kwork_drafts:1", {})
    assert first not in kept and len(kept) == 1  # старый убран, новый придуман
    assert ANSWER["title"] in engine.prompts[1]  # модель просили придумать заметно другое
    second = next(iter(kept))
    await app.cb_market(Click(1, f"kw:drop:{second}"))
    assert await db.kv_get("kwork_drafts:1", {}) == {}
    assert "Убрал" in app.bot.sent[-1]


async def test_stale_and_foreign_buttons_do_no_harm(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = next(iter(await db.kv_get("kwork_drafts:1", {})))
    click = Click(2, f"kw:form:{item_id}")  # чужой кворк
    await app.cb_market(click)
    assert "уже убрали" in click.answers[0]
    click = Click(1, "kw:form:00000000")
    await app.cb_market(click)
    assert "уже убрали" in click.answers[0]
    click = Click(1, "kw:what:00000000")
    await app.cb_market(click)
    assert click.answers == [None]


async def test_theme_by_text_and_the_panel(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "Кворков ждут решения: 0" in note.answers[0]
    assert {"kw:new", "kw:hint", "pf:new", "pf:hint"} <= set(callbacks(note.sheets[-1]))
    await app.cb_market(Click(1, "kw:hint"))
    assert "Напиши одним сообщением" in app.bot.sent[-1]
    assert engine.calls == 0
    await app.on_text(Note(1, "парсер цен для барбершопа"))
    assert engine.calls == 1 and "(парсер цен для барбершопа)" in engine.prompts[0]
    item_id = await stored_id(db)
    assert (await db.kv_get("kwork_drafts:1", {}))[item_id]["hint"] == "парсер цен для барбершопа"
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "Кворков ждут решения: 1" in note.answers[0] and f"kw:show:{item_id}" in callbacks(note.sheets[-1])


async def test_sample_is_drawn_and_put_after_confirm(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch, [SAMPLE])
    await app.cb_market(Click(1, "pf:new"))
    assert len(app.bot.photos) == 2 and SAMPLE["title"] in app.bot.photos[0] and app.bot.photos[1] is None
    item_id = await stored_id(db, "pf_drafts")
    assert f"pf:form:{item_id}" in last_markup(app)
    assert "🎬 <b>Кадры примера</b>" in app.bot.sent[-1] and "Записи по мастерам" in app.bot.sent[-1]
    calls = []

    async def fake_prepare(sessions, chat_id, work):
        calls.append(("форма", work.title))
        return PublishResult(False, "Форма примера заполнена", needs_confirm=True)

    async def fake_save(sessions, chat_id, work):
        calls.append(("сохранить", work.title))
        return PublishResult(True, "✅ Пример сохранён в портфолио.")

    monkeypatch.setattr(bot_module, "prepare_sample", fake_prepare)
    monkeypatch.setattr(bot_module, "save_sample", fake_save)
    await app.cb_market(Click(1, f"pf:form:{item_id}"))
    assert calls == [("форма", SAMPLE["title"])] and last_markup(app) == [f"pf:go:{item_id}", "noop"]
    await app.cb_market(Click(1, f"pf:go:{item_id}"))
    assert calls[-1] == ("сохранить", SAMPLE["title"])
    assert (await db.kv_get("pf_drafts:1", {}))[item_id]["sent"]
    assert engine.calls == 1
